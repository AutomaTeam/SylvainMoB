"""Grand affichage : les chiffres en très gros, lisibles depuis la selle à plusieurs mètres de l'écran."""
from __future__ import annotations

import html

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QGridLayout, QLabel, QVBoxLayout, QWidget

from . import theme
from .widgets import fr_number

COLORS = {"ok": theme.OK, "info": theme.MUTED, "todo": theme.BRASS, "warn": theme.WARN, "error": theme.ERROR}


class BigDisplay(QWidget):
    """Fenêtre à part, en plein écran sur un second moniteur ou à la place de la fenêtre principale."""

    closed = Signal()
    toggle_run = Signal()

    def __init__(self) -> None:
        super().__init__(None, Qt.WindowType.Window)
        self.setWindowTitle("Banc de puissance : grand affichage")
        self.setWindowIcon(theme.app_icon())
        self.setStyleSheet(f"background: #0B0C0E; color: {theme.TEXT};")
        root = QVBoxLayout(self)
        root.setContentsMargins(30, 20, 30, 20)
        root.setSpacing(6)

        self.state = QLabel("")
        self.state.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.state.setTextFormat(Qt.TextFormat.RichText)
        root.addWidget(self.state)

        grid = QGridLayout()
        grid.setSpacing(10)
        self.values: dict[str, QLabel] = {}
        for column, (key, title, unit, color) in enumerate((("rpm", "Régime", "tr/min", theme.RPM),
                                                            ("speed", "Vitesse", "km/h", theme.SPEED),
                                                            ("power", "Puissance", "ch", theme.POWER))):
            head = QLabel(f'<span style="color:{color}">{title}</span> '
                          f'<span style="color:{theme.MUTED}">{unit}</span>')
            head.setAlignment(Qt.AlignmentFlag.AlignCenter)
            head.setTextFormat(Qt.TextFormat.RichText)
            value = QLabel("0")
            value.setAlignment(Qt.AlignmentFlag.AlignCenter)
            value.setStyleSheet(f"color: {color};")
            self.values[key] = value
            grid.addWidget(head, 0, column)
            grid.addWidget(value, 1, column)
            grid.setColumnStretch(column, 1)
        root.addLayout(grid, 1)

        # Température et richesse, seulement avec les capteurs moteur
        self.engine = QLabel("")
        self.engine.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.engine.setTextFormat(Qt.TextFormat.RichText)
        self.engine.hide()
        root.addWidget(self.engine)

        self.ready = QLabel("")
        self.ready.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.ready.setTextFormat(Qt.TextFormat.RichText)
        self.ready.setWordWrap(True)
        root.addWidget(self.ready)
        hint = QLabel("Échap : fermer · Espace, Entrée ou F8 : démarrer ou arrêter le tir · F11 : plein écran")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setStyleSheet(f"color: {theme.FAINT};")
        root.addWidget(hint)

        QShortcut(QKeySequence(Qt.Key.Key_Escape), self).activated.connect(self.close)
        for key in (Qt.Key.Key_Space, Qt.Key.Key_F8, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(self.toggle_run.emit)
        QShortcut(QKeySequence(Qt.Key.Key_F11), self).activated.connect(
            lambda: self.showNormal() if self.isFullScreen() else self.showFullScreen())
        self.resize(1200, 700)

    def resizeEvent(self, event) -> None:
        # Les chiffres suivent la taille de la fenêtre
        size = max(28, min(self.width() // 9, int(self.height() / 3.2)))
        for label in self.values.values():
            label.setFont(theme.num_font(size * 0.75, bold=True))
        self.state.setFont(theme.num_font(max(16, size * 0.3), bold=True))
        self.ready.setFont(theme.num_font(max(12, size * 0.18)))
        self.engine.setFont(theme.num_font(max(14, size * 0.26), bold=True))
        super().resizeEvent(event)

    def update_values(self, rpm: float, speed: float, power: float, state: str, state_color: str,
                      checks=None, engine: tuple[str, str, str] = ("", "", "")) -> None:
        self.values["rpm"].setText(fr_number(rpm, 0))
        self.values["speed"].setText(fr_number(speed, 1))
        self.values["power"].setText(fr_number(power, 2))
        self.state.setText(f'<span style="color:{state_color}">{html.escape(state)}</span>')
        temp_text, afr, afr_color = engine
        parts = []
        if temp_text:
            parts.append(f'<span style="color:{theme.MUTED}">Moteur</span> {html.escape(temp_text)}')
        if afr:
            parts.append(f'<span style="color:{theme.MUTED}">Richesse</span> '
                         f'<span style="color:{afr_color if afr_color != theme.MUTED else theme.TEXT}">'
                         f"{html.escape(afr)}</span>")
        self.engine.setVisible(bool(parts))
        self.engine.setText(" &nbsp;&nbsp;·&nbsp;&nbsp; ".join(parts))
        lines = []
        for check in checks or []:
            if check.level != "ok":
                lines.append(f'<span style="color:{COLORS[check.level]}">{html.escape(check.text)}</span>')
        self.ready.setText(" &nbsp;·&nbsp; ".join(lines) if lines else
                           f'<span style="color:{theme.OK}">Feu vert pour le tir</span>')

    def closeEvent(self, event) -> None:
        self.closed.emit()
        super().closeEvent(event)
