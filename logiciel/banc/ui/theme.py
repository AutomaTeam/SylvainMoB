"""Thème visuel : tableau de bord d'atelier, graphite et laiton."""
from __future__ import annotations

import tempfile
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

BG = "#0E1012"
PANEL = "#16191D"
RAISED = "#1E2227"
HOVER = "#262B31"
LINE = "#2B3037"
TEXT = "#ECEAE4"
MUTED = "#98A0AB"
FAINT = "#7F8793"  # contraste de 4,6:1 sur les panneaux : reste lisible en atelier
BRASS = "#E8C468"
BRASS_DARK = "#2A2517"

# Couleurs des courbes, reprises des graphiques du cahier des charges
RPM = "#EF5A52"
SPEED = "#4FA3E3"
TORQUE = "#F0883E"
POWER = "#43C17A"
CORRECTED = "#B48CF2"  # vitesse déduite du régime

OK = "#43C17A"
WARN = "#E8C468"
ERROR = "#EF5A52"

RUN_COLORS = ["#E8C468", "#4FA3E3", "#43C17A", "#EF5A52", "#B48EF0", "#F0883E", "#5FD0C5", "#E67FB0"]

FONT_UI = "Segoe UI"
FONT_NUM = "Bahnschrift"


def num_font(size: float, bold: bool = False) -> QFont:
    font = QFont(FONT_NUM)
    font.setPointSizeF(size)
    font.setBold(bold)
    font.setStyleHint(QFont.StyleHint.SansSerif)
    return font


def ui_font(size: float, bold: bool = False) -> QFont:
    font = QFont(FONT_UI)
    font.setPointSizeF(size)
    font.setBold(bold)
    return font


ICONS = {
    "dashboard": '<path d="M4 17a9 9 0 1 1 16 0"/><path d="M12 14l4-5"/><circle cx="12" cy="14" r="1.4"/>',
    "analysis": '<path d="M4 4v16h16"/><path d="M7 15c3-1 4-7 7-7s3 4 6 4"/>',
    "journal": '<rect x="5" y="3" width="14" height="18" rx="2"/><path d="M9 8h6M9 12h6"/>'
               '<path d="M9 16l1.5 1.5L14 14"/>',
    "compare": '<path d="M4 4v16h16"/><path d="M7 16c3-1 4-8 7-8s3 2 6 2"/><path d="M7 18c4-1 5-4 8-4s3 0 5 0"/>',
    "library": '<path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4.5" cy="6" r="1"/><circle cx="4.5" cy="12" r="1"/>'
               '<circle cx="4.5" cy="18" r="1"/>',
    "diagnostics": '<path d="M3 12h4l3-7 4 14 3-7h4"/>',
    "wiring": '<path d="M9 3v6M15 3v6M6 9h12v3a6 6 0 0 1-12 0zM12 18v3"/>',
    "troubleshoot": '<path d="M14.5 5.5a4 4 0 0 0-5 5L4 16l4 4 5.5-5.5a4 4 0 0 0 5-5l-2.6 2.6-2.4-.6-.6-2.4z"/>',
    "settings": '<path d="M4 7h9M18 7h2M4 17h2M11 17h9"/><circle cx="15.5" cy="7" r="2.5"/><circle cx="8.5" cy="17" r="2.5"/>',
}


def svg_pixmap(body: str, color: str, size: int, stroke: float = 1.7) -> QPixmap:
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{color}" '
           f'stroke-width="{stroke}" stroke-linecap="round" stroke-linejoin="round">{body}</svg>')
    renderer = QSvgRenderer(QByteArray(svg.encode()))
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.setDevicePixelRatio(2.0)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    return pixmap


def nav_icon(name: str, active: bool = False) -> QIcon:
    return QIcon(svg_pixmap(ICONS[name], BRASS if active else MUTED, 20))


def app_icon() -> QIcon:
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(logo_pixmap(size))
    return icon


LOGO_BODY = ('<circle cx="12" cy="12" r="11" fill="#16191D" stroke="#E8C468" stroke-width="1.4"/>'
             '<path d="M5.6 16.6a8 8 0 1 1 12.8 0" stroke="#E8C468" stroke-width="1.5"/>'
             '<path d="M12 13l4.6-5.2" stroke="#EF5A52" stroke-width="1.8"/>'
             '<circle cx="12" cy="13" r="1.5" fill="#ECEAE4" stroke="none"/>')


def logo_pixmap(size: int) -> QPixmap:
    return svg_pixmap(LOGO_BODY, BRASS, size)


def _write_indicator_assets() -> dict[str, str]:
    folder = Path(tempfile.gettempdir()) / "banc_puissance_theme"
    folder.mkdir(exist_ok=True)
    files = {
        "chevron": f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 12 12"><path d="M3 4.5l3 3 3-3" fill="none" '
                   f'stroke="{MUTED}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>',
        "check": f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 14 14"><path d="M3 7.2l2.7 2.7L11 4.4" fill="none" '
                 f'stroke="{BG}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    }
    paths = {}
    for name, content in files.items():
        path = folder / f"{name}.svg"
        path.write_text(content, encoding="utf-8")
        paths[name] = path.as_posix()
    return paths


def stylesheet() -> str:
    assets = _write_indicator_assets()
    return f"""
    * {{ font-family: "{FONT_UI}"; color: {TEXT}; }}
    QMainWindow, QDialog {{ background: {BG}; }}
    QWidget#Page, QWidget#ScrollBody {{ background: {BG}; }}
    QToolTip {{ background: {RAISED}; color: {TEXT}; border: 1px solid {LINE}; padding: 4px; }}

    QFrame#Sidebar {{ background: {PANEL}; border-right: 1px solid {LINE}; }}
    QLabel#AppName {{ font-family: "{FONT_NUM}"; font-size: 15pt; font-weight: 600; }}
    QLabel#AppSub {{ color: {FAINT}; font-size: 8.5pt; }}
    QPushButton#Nav {{
        background: transparent; border: none; border-radius: 7px; padding: 9px 12px;
        text-align: left; color: {MUTED}; font-size: 10.5pt;
    }}
    QPushButton#Nav:hover {{ background: {RAISED}; color: {TEXT}; }}
    QPushButton#Nav:checked {{ background: {BRASS_DARK}; color: {BRASS}; font-weight: 600; }}

    QLabel#PageTitle {{ font-family: "{FONT_NUM}"; font-size: 20pt; font-weight: 600; }}
    QLabel#PageSub {{ color: {MUTED}; font-size: 10pt; }}
    QLabel#CardTitle {{ font-family: "{FONT_NUM}"; font-size: 11.5pt; font-weight: 600; }}
    QLabel#Muted {{ color: {MUTED}; }}
    QLabel#Faint {{ color: {FAINT}; font-size: 9pt; }}
    QLabel#Readout {{ color: {MUTED}; font-family: "{FONT_NUM}"; font-size: 10pt; }}

    QFrame#Card {{ background: {PANEL}; border: 1px solid {LINE}; border-radius: 10px; }}
    QFrame#Banner {{ background: {BRASS_DARK}; border: 1px solid #54492A; border-radius: 8px; }}
    QFrame#BannerError {{ background: #2B1716; border: 1px solid #63302D; border-radius: 8px; }}

    QPushButton {{
        background: {RAISED}; border: 1px solid {LINE}; border-radius: 7px;
        padding: 7px 14px; font-size: 10pt;
    }}
    QPushButton:hover {{ background: {HOVER}; border-color: #3A4048; }}
    QPushButton:pressed {{ background: {LINE}; }}
    QPushButton:disabled {{ color: {FAINT}; background: {PANEL}; }}
    QPushButton[kind="primary"] {{ background: {BRASS}; color: #17140A; border: none; font-weight: 700; }}
    QPushButton[kind="primary"]:hover {{ background: #F2D27E; }}
    QPushButton[kind="primary"]:disabled {{ background: {RAISED}; color: {FAINT}; }}
    QPushButton[kind="danger"] {{ background: {RPM}; color: #190A09; border: none; font-weight: 700; }}
    QPushButton[kind="danger"]:hover {{ background: #F5736C; }}
    QPushButton[kind="ghost"] {{ background: transparent; border: 1px solid {LINE}; }}
    QPushButton[kind="ghost"]:hover {{ background: {RAISED}; }}
    QPushButton::menu-indicator {{ image: none; width: 0; }}

    QLineEdit, QComboBox, QAbstractSpinBox, QPlainTextEdit {{
        background: {RAISED}; border: 1px solid {LINE}; border-radius: 6px; padding: 5px 8px;
        selection-background-color: {BRASS}; selection-color: #17140A;
    }}
    QLineEdit:focus, QComboBox:focus, QAbstractSpinBox:focus, QPlainTextEdit:focus {{ border-color: {BRASS}; }}
    QAbstractSpinBox QLineEdit {{ background: transparent; border: none; padding: 0; }}
    QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{ width: 0; border: none; }}
    QComboBox::drop-down {{ border: none; width: 22px; }}
    QComboBox::down-arrow {{ image: url("{assets['chevron']}"); width: 12px; height: 12px; }}
    QComboBox QAbstractItemView {{
        background: {RAISED}; border: 1px solid {LINE}; selection-background-color: {HOVER};
        selection-color: {TEXT}; outline: none;
    }}
    QMenu {{ background: {RAISED}; border: 1px solid {LINE}; padding: 4px; }}
    QMenu::item {{ padding: 6px 22px; border-radius: 4px; }}
    QMenu::item:selected {{ background: {HOVER}; }}

    QCheckBox {{ spacing: 8px; }}
    QCheckBox::indicator, QListWidget::indicator {{
        width: 16px; height: 16px; border-radius: 4px; border: 1px solid #454C55; background: {RAISED};
    }}
    QCheckBox::indicator:checked, QListWidget::indicator:checked {{
        background: {BRASS}; border-color: {BRASS}; image: url("{assets['check']}");
    }}

    QProgressBar {{
        background: {RAISED}; border: 1px solid {LINE}; border-radius: 6px; text-align: center; height: 18px;
    }}
    QProgressBar::chunk {{ background: {BRASS}; border-radius: 5px; }}

    QSlider::groove:horizontal {{ height: 4px; background: {LINE}; border-radius: 2px; }}
    QSlider::sub-page:horizontal {{ background: {BRASS}; border-radius: 2px; }}
    QSlider::handle:horizontal {{ width: 16px; height: 16px; margin: -6px 0; border-radius: 8px; background: {TEXT}; }}

    QTabBar {{ background: transparent; qproperty-drawBase: 0; }}
    QTabWidget::pane {{ border: none; }}
    QTabBar::tab {{
        background: transparent; color: {MUTED}; padding: 8px 16px; margin-right: 2px;
        border-bottom: 2px solid transparent; font-size: 10.5pt;
    }}
    QTabBar::tab:hover {{ color: {TEXT}; }}
    QTabBar::tab:selected {{ color: {BRASS}; border-bottom: 2px solid {BRASS}; font-weight: 600; }}

    QTableWidget, QListWidget {{
        background: {PANEL}; border: 1px solid {LINE}; border-radius: 8px; gridline-color: {LINE};
        selection-background-color: {HOVER}; selection-color: {TEXT}; outline: none;
        alternate-background-color: #191C20;
    }}
    QTableWidget::item, QListWidget::item {{ padding: 5px 6px; }}
    QTableWidget::item:selected, QListWidget::item:selected {{ background: {HOVER}; color: {TEXT}; }}
    QHeaderView::section {{
        background: {RAISED}; color: {MUTED}; border: none; border-bottom: 1px solid {LINE};
        padding: 7px 8px; font-weight: 600;
    }}
    QTableCornerButton::section {{ background: {RAISED}; border: none; }}

    QScrollArea {{ background: transparent; border: none; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
    QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; }}
    QScrollBar::handle {{ background: #3A4048; border-radius: 4px; min-height: 28px; min-width: 28px; }}
    QScrollBar::handle:hover {{ background: #4A515B; }}
    QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
        background: none; border: none; width: 0; height: 0;
    }}
    """


def qcolor(value: str, alpha: int | None = None) -> QColor:
    color = QColor(value)
    if alpha is not None:
        color.setAlpha(alpha)
    return color
