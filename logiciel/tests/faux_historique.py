r"""Faux historique de démo (banc/demo.py), lancé depuis les sources, avec captures d'écran.

Tout se passe dans un dossier à part (%TEMP%\BancPuissance_DEMO) : le vrai historique
(Documents\BancPuissance\tirs) et les vrais réglages ne sont jamais touchés.
L'exécutable fait la même chose avec : BancPuissance.exe --demo

Usage :
    python tests/faux_historique.py                 ouvre le logiciel sur le faux historique
    python tests/faux_historique.py --captures DIR  enregistre une capture de chaque page, puis quitte
    python tests/faux_historique.py --refaire       efface et régénère les tirs
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("PYQTGRAPH_QT_LIB", "PySide6")

from banc import demo  # noqa: E402
from banc.config import library_dir  # noqa: E402

import banc.ui.page_analysis as analysis_module  # noqa: E402


def main() -> int:
    demo.enter(fresh="--refaire" in sys.argv)
    if demo.needs_runs():
        print(demo.generate(), "tirs de démo dans", library_dir())

    from PySide6.QtWidgets import QApplication

    from banc.ui import theme
    from banc.ui.main_window import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName("Banc de Puissance (DÉMO)")
    app.setFont(theme.ui_font(10))
    app.setStyleSheet(theme.stylesheet())
    window = MainWindow()
    window.setWindowTitle("Banc de Puissance — DÉMO (faux historique, aucun vrai tir)")
    if "--captures" in sys.argv:
        out = Path(sys.argv[sys.argv.index("--captures") + 1])
        out.mkdir(parents=True, exist_ok=True)
        window.resize(1440, 900)
        window.show()
        newest = window.ctx.library_runs()[0]
        window.ctx.open_run(newest)

        def pump(seconds):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                app.processEvents()

        for key in ("dashboard", "journal", "library", "analysis"):
            window.go_to(key)
            pump(0.6)
            window.grab().save(str(out / f"test_{key}.png"))
        window.analysis.tabs.setCurrentIndex(analysis_module.ADVICE_TAB)
        pump(0.4)
        window.grab().save(str(out / "test_conseils.png"))
        window.journal.compare_session()
        pump(0.8)
        window.grab().save(str(out / "test_comparaison.png"))
        window.close()
        return 0
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
