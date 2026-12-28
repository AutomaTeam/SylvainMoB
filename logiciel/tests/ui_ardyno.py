"""Parcours de l'interface avec une UNO R4 Minima + ardyno simulée sur un port en boucle.

    python tests/ui_ardyno.py [dossier des captures]
"""
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ui_walkthrough import MainWindow, QApplication  # noqa: E402  (réglages et bibliothèque temporaires)

from PySide6.QtGui import QFontDatabase  # noqa: E402

from banc.ui import theme  # noqa: E402


def main(folder: str = "") -> None:
    app = QApplication([])
    for font in ("segoeui.ttf", "segoeuib.ttf", "seguisb.ttf", "consola.ttf"):  # l'affichage « offscreen » n'en a pas
        QFontDatabase.addApplicationFont(rf"C:\Windows\Fonts\{font}")
    app.setFont(theme.ui_font(10))
    app.setStyleSheet(theme.stylesheet())
    window = MainWindow()
    window.resize(1500, 1000)
    window.show()
    ctx = window.ctx
    ctx.sounds.silent = True

    def pump(seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)

    def shot(name):
        pump(0.1)
        if folder:
            Path(folder).mkdir(parents=True, exist_ok=True)
            window.grab().save(str(Path(folder) / f"{name}.png"))

    def visible(key):
        return not window.wiring.widgets[key].isHidden()

    window.go_to("wiring")
    assert visible("r1_ohm") and window.wiring.tabs.isTabVisible(1)
    labels = [label.text() for label, _ in window.dashboard.pin_labels]
    assert labels == ["D2 Bougie", "D3 Rouleau"]

    ctx.link.connect_serial("loop://", ctx.cfg)
    ctx.link_changed.emit()
    port = ctx.link._serial
    port.write(b"#READY,BancPuissance_UNO,2.4,115200\r\n#CFG,2000,8000\r\n#HW,R4M,ARDYNO,AUTO,1\r\n")
    pump(1.5)
    assert window.wiring.inst.ardyno and not window.wiring.tabs.isTabVisible(1)
    assert not visible("divider_top_ohm") and visible("ardyno_input")
    assert "R4 Minima + carte ardyno" in window.wiring.levels_label.text()
    assert "R4 Minima + carte ardyno" in window.dashboard._subtitle_text()
    assert [label.text() for label, _ in window.dashboard.pin_labels] == ["D3 Bougie", "D2 Rouleau"]
    assert "(D3)" in window.diagnostics.card_b.label.text() and "(D2)" in window.diagnostics.card_r.label.text()
    shot("ardyno_auto")

    index = window.wiring.widgets["roller_supply"].findData("uno")
    window.wiring.widgets["roller_supply"].setCurrentIndex(index)
    window.wiring.widgets["roller_sensor"].setCurrentIndex(window.wiring.widgets["roller_sensor"].findData("a3144"))
    window.wiring.tabs.setCurrentIndex(2)
    shot("ardyno_5v")

    window.go_to("diagnostics")
    pump(0.5)
    assert "R4 Minima" in window.diagnostics.health.text()
    shot("ardyno_diagnostic")
    window.go_to("troubleshoot")
    window.troubleshoot.open_tree("no_rpm")
    window.troubleshoot._choose("power")
    assert "LED bleue" in window.troubleshoot.tree_text.text()

    # Retour au câblage classique, une question propre à l'ardyno étant ouverte
    window.wiring.widgets["shield"].setCurrentIndex(window.wiring.widgets["shield"].findData("aucun"))
    pump(0.5)
    assert not window.wiring.inst.ardyno and visible("r1_ohm")
    assert window.troubleshoot.node_key == "connected"
    assert any("SET WI 0" in line for line in ctx.link.parser.log_since(0)[0])
    window.wiring.undo()
    assert window.wiring.inst.ardyno
    ctx.link.disconnect()
    window.close()
    print("OK")


if __name__ == "__main__":
    main(*sys.argv[1:2])
