"""Point d'entrée du logiciel Banc de Puissance."""
import faulthandler
import logging
import os
import platform
import sys
import threading
import time
import traceback
from pathlib import Path

os.environ.setdefault("PYQTGRAPH_QT_LIB", "PySide6")
# numpy et scipy réservent sinon de la mémoire pour chaque cœur du processeur (plus de 1,5 Go sur 24 cœurs),
# sans rien accélérer ici. À régler avant leur import.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from banc import APP_NAME, APP_VERSION, link
from banc.config import app_data_dir
from banc.ui import theme
from banc.ui.main_window import MainWindow


_crash_file = None  # gardé ouvert tant que le logiciel tourne


def write_trace(text: str) -> None:
    """Étapes de la connexion, écrites aussitôt : la dernière ligne dit où un plantage a eu lieu."""
    try:
        _crash_file.write(f"{time.strftime('%H:%M:%S')} {text}\n")
    except (OSError, ValueError):
        pass


def install_error_log() -> None:
    """Sans console, une erreur serait invisible : elle part dans un journal, et l'utilisateur est prévenu."""
    log_path = app_data_dir() / "erreurs.log"
    logging.basicConfig(filename=log_path, level=logging.WARNING, encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(threadName)s : %(message)s")
    # Un plantage brutal (hors Python) ne laisse aucune trace dans erreurs.log : celle-ci dit où il a eu lieu
    global _crash_file
    try:
        _crash_file = open(app_data_dir() / "plantage.log", "a", encoding="utf-8", buffering=1)
        _crash_file.write(f"--- démarrage {time.strftime('%d/%m/%Y %H:%M:%S')}, version {APP_VERSION}, "
                          f"{platform.platform()}\n")
        faulthandler.enable(_crash_file)
        link.trace = write_trace
    except (OSError, RuntimeError):
        logging.exception("Journal des plantages indisponible")
    showing = [False]

    def show_message() -> None:
        if showing[0]:
            return
        showing[0] = True
        QMessageBox.warning(None, APP_NAME, "Une erreur inattendue s'est produite, le logiciel continue de "
                                            f"fonctionner.\n\nLes détails sont dans :\n{log_path}")
        showing[0] = False

    def on_exception(exc_type, exc, tb) -> None:
        logging.error("Erreur non prévue", exc_info=(exc_type, exc, tb))
        QTimer.singleShot(0, show_message)

    sys.excepthook = on_exception
    threading.excepthook = lambda args: logging.error(
        "Erreur dans un thread", exc_info=(args.exc_type, args.exc_value, args.exc_traceback))


def self_test(app: QApplication, folder: Path) -> int:
    """--autotest <dossier> : vérifie toute la chaîne sans matériel, sans toucher aux tirs."""
    from PySide6.QtCore import Qt

    from banc.config import Config
    from banc.processing import analyse_run
    from banc.flasher import firmware_hex_path, parse_intel_hex
    from banc.report import export_pdf
    from banc.simulator import SimFaults, simulate_run
    import numpy as np

    from banc.journal import build_journal
    from banc.setup_sheet import compare_values
    from banc.storage import SavedRun, export_xlsx, read_table_file, write_csv
    from banc.tuning import analyse_tuning

    folder.mkdir(parents=True, exist_ok=True)
    report = folder / "autotest.txt"
    try:
        # Le rouleau du simulateur (200 mm, 0,37 kg·m²), indépendant des valeurs par défaut du logiciel
        cfg = Config(roller_diameter_mm=200.0, roller_inertia=0.37)
        if not parse_intel_hex(firmware_hex_path().read_text(encoding="ascii")):
            raise RuntimeError("firmware absent")
        t_b, t_r, truth = simulate_run(faults=SimFaults(missed_roller=0.04, false_roller=0.2, misfire=0.01))
        result = analyse_run(t_b, t_r, cfg)
        true_peak = float(truth["power_ch"].max())
        if abs(result.peak_power - true_peak) / true_peak > 0.1:
            raise RuntimeError(f"puissance {result.peak_power:.2f} ch, attendue {true_peak:.2f} ch")
        run = SavedRun(path=None, name="autotest", date="", simulated=True,
                       t_b_us=t_b.tolist(), t_r_us=t_r.tolist())
        export_pdf(folder / "autotest.pdf", run, result, cfg)
        reread = read_table_file(export_xlsx(folder / "autotest.xlsx", run, result, cfg), cfg)
        write_csv(folder / "autotest.csv", result)
        if len(reread.t) != cfg.n_eval:
            raise RuntimeError("relecture Excel incorrecte")
        # Conseils et test statistique de la comparaison : scipy.stats doit être dans l'exécutable
        if not analyse_tuning(result, cfg).advice:
            raise RuntimeError("aucun conseil de réglage")
        if compare_values(np.array([2.0, 2.02, 1.99]), np.array([2.2, 2.21, 2.19])).status != "gain":
            raise RuntimeError("comparaison avant/après incorrecte")
        if len(build_journal([(run, result)], {}).steps) != 1:
            raise RuntimeError("journal de réglage incorrect")

        window = MainWindow()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        window.show()
        window.ctx.link.connect_simulator(cfg)
        window.ctx.open_run(run, result)
        end = time.monotonic() + 1.5
        while time.monotonic() < end:
            app.processEvents()
        window.go_to("analysis")
        app.processEvents()
        window.grab().save(str(folder / "autotest.png"))
        if not window.ctx.link.stats.firmware:
            raise RuntimeError("simulateur muet")
        window.close()
        report.write_text(f"OK {result.peak_power:.2f} ch\n", encoding="utf-8")
        return 0
    except Exception:
        report.write_text("ECHEC\n" + traceback.format_exc(), encoding="utf-8")
        return 1


def start_demo(app: QApplication) -> None:
    """--demo : ouvre le logiciel sur un faux historique, dans un dossier à part (--refaire le régénère)."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QProgressDialog

    from banc import demo

    demo.enter(fresh="--refaire" in sys.argv)
    if not demo.needs_runs():
        return
    total = demo.run_count()
    dialog = QProgressDialog("Préparation de la démo : enregistrement de tirs simulés...", "", 0, total)
    dialog.setWindowTitle(APP_NAME)
    dialog.setCancelButton(None)
    dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
    dialog.setMinimumDuration(0)
    dialog.show()
    app.processEvents()

    def progress(count: int) -> None:
        dialog.setValue(count)
        app.processEvents()

    demo.generate(progress=progress)
    dialog.close()


def replay_bundle(args: list[str]) -> int:
    """--paquet <aide.zip> [rapport.txt] : rejoue un paquet d'aide et écrit le rapport à côté (sans fenêtre)."""
    from banc.bundle_replay import read_bundle, report

    source = Path(args[0])
    target = Path(args[1]) if len(args) > 1 else source.with_suffix(".relecture.txt")
    try:
        text = report(read_bundle(source))
    except (OSError, ValueError) as exc:
        text = f"Relecture impossible : {exc}\n"
        target.write_text(text, encoding="utf-8")
        return 1
    target.write_text(text, encoding="utf-8")
    return 0


def main() -> int:
    if len(sys.argv) >= 3 and sys.argv[1] == "--paquet":
        return replay_bundle(sys.argv[2:])
    if os.name == "nt":
        # Pour que Windows affiche l'icône du logiciel dans la barre des tâches
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("BancPuissance.Mobylette.2")
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    demo_mode = "--demo" in sys.argv
    app.setFont(theme.ui_font(10))
    app.setStyleSheet(theme.stylesheet())
    if demo_mode:
        start_demo(app)
    install_error_log()
    if len(sys.argv) == 3 and sys.argv[1] == "--autotest":
        return self_test(app, Path(sys.argv[2]))
    window = MainWindow()
    if demo_mode:
        window.setWindowTitle(f"{APP_NAME} — DÉMO (faux historique, aucun vrai tir)")
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
