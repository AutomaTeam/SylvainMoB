"""Affichage des zones corrigées par le régime, sans matériel. Argument facultatif : dossier de captures."""
import sys
from pathlib import Path

import numpy as np
from ui_walkthrough import MainWindow, QApplication, pump

from PySide6.QtGui import QFontDatabase

from banc.config import Config
from banc.processing import RunRecorder
from banc.report import export_pdf
from banc.simulator import simulate_run
from banc.storage import SavedRun, save_to_library
from banc.ui import theme


def main() -> None:
    shots = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    app = QApplication.instance() or QApplication([])
    for font in ("segoeui.ttf", "segoeuib.ttf", "seguisb.ttf", "consola.ttf"):
        QFontDatabase.addApplicationFont(rf"C:\Windows\Fonts\{font}")
    app.setFont(theme.ui_font(10))
    app.setStyleSheet(theme.stylesheet())
    window = MainWindow()
    window.resize(1440, 900)
    window.show()
    cfg = Config(roller_diameter_mm=200.0, roller_inertia=0.37)
    sparks, roller, _ = simulate_run(seed=1)
    index = np.flatnonzero((roller > 6_000_000) & (roller < 7_000_000))
    runs = {}
    for name, pulses in (("Capteur décroché", np.delete(roller, index[::2])), ("Sain", roller)):
        run = SavedRun(None, name, "28/12", simulated=True, t_b_us=sparks.tolist(), t_r_us=pulses.tolist(),
                       config=cfg.to_dict())
        result = run.analyse(cfg)
        run.path = save_to_library(run, result, cfg)
        runs[name] = (run, result)
    window.ctx.library_changed.emit()
    analysis = window.analysis
    window.go_to("analysis")
    window.ctx.open_run(*runs["Capteur décroché"])
    pump(app, .3)
    assert len(analysis._corrected_bands) == 1 and "déduite du régime" in analysis.time_card.readout.text()
    analysis.raw_check.setChecked(True)
    pump(app, .3)
    if shots:
        shots.mkdir(parents=True, exist_ok=True)
        window.grab().save(str(shots / "corrige_2.png"))
    analysis.tabs.setCurrentIndex(1)
    pump(app, .3)
    if shots:
        window.grab().save(str(shots / "corrige_4.png"))
        export_pdf(shots / "corrige.pdf", *runs["Capteur décroché"], cfg)
    analysis.raw_check.setChecked(False)
    window.ctx.open_run(*runs["Sain"])
    pump(app, .3)
    assert not analysis._corrected_bands and "violette" not in analysis.four_readout.text()

    settings = window.settings
    assert settings.follow.isChecked()

    # Réinitialiser pendant un tir : tout à zéro, liaison gardée, mesures conservées
    dash, ctx = window.dashboard, window.ctx
    window.go_to("dashboard")
    assert not dash.reset_button.isEnabled()
    dash.toggle_simulator()
    dash.toggle_arm()
    dash.reset_button.click()
    assert ctx.recorder.state == RunRecorder.IDLE and ctx.link.connected
    before = len(ctx.library_runs())
    dash.throttle.setValue(100)
    dash.toggle_run()
    pump(app, 4)
    assert dash.live.rpm > 0 and dash.live.speed_kmh > 0
    dash.throttle.setValue(0)
    dash.reset_button.click()
    assert dash.live.rpm == 0 and dash.live.speed_kmh == 0 and ctx.recorder.state == RunRecorder.IDLE
    assert len(ctx.library_runs()) == before + 1 and ctx.link.connected
    pump(app, 1)
    assert dash.live.rpm > 0, "le moteur virtuel tourne encore : les cadrans doivent repartir"
    if shots:
        window.grab().save(str(shots / "tableau.png"))
    dash.toggle_simulator()
    window.close()
    print("OK")


if __name__ == "__main__":
    main()
