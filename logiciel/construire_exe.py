"""Construit le logiciel autonome (../BancPuissance/BancPuissance.exe) avec PyInstaller."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FIRMWARE = ROOT.parent / "firmware" / "BancPuissance_UNO"
BUILD = ROOT / "build"
ICON = BUILD / "icone.ico"

# Modules lourds inutiles ici : le logiciel n'emploie que QtCore, QtGui, QtWidgets, QtSvg
EXCLUDES = ["tkinter", "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtPdf", "pytest",
            "IPython", "PyQt5", "PyQt6", "PySide2", "pyqtgraph.opengl", "OpenGL", "pyqtgraph.examples"]


def make_icon() -> None:
    from PySide6.QtWidgets import QApplication

    from banc.ui import theme

    BUILD.mkdir(exist_ok=True)
    app = QApplication.instance() or QApplication([])
    theme.logo_pixmap(256).toImage().save(str(ICON), "ICO")
    del app


def main() -> int:
    sys.path.insert(0, str(ROOT))
    make_icon()
    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed",
        "--name", "BancPuissance", "--icon", str(ICON),
        "--distpath", str(ROOT.parent), "--workpath", str(BUILD / "pyinstaller"), "--specpath", str(BUILD),
        "--add-data", f"{FIRMWARE};firmware/BancPuissance_UNO",
        "--add-data", f"{FIRMWARE.parent / 'BancPuissance_UNO.hex'};firmware",
        "--hidden-import", "scipy.special._cdflib",
    ]
    for name in EXCLUDES:
        command += ["--exclude-module", name]
    command.append(str(ROOT / "main.py"))
    return subprocess.call(command, cwd=ROOT)


if __name__ == "__main__":
    sys.exit(main())
