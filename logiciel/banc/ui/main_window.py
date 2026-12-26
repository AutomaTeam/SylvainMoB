"""Fenêtre principale : navigation, boucle de rafraîchissement et messages."""
from __future__ import annotations

import time

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel, QMainWindow, QPushButton,
                               QScrollArea, QStackedWidget, QVBoxLayout, QWidget)

from .. import APP_NAME, APP_VERSION
from . import theme
from .context import AppContext
from .page_analysis import AnalysisPage
from .page_compare import ComparePage
from .page_dashboard import DashboardPage
from .page_diagnostics import DiagnosticsPage
from .page_journal import JournalPage
from .page_library import LibraryPage
from .page_settings import SettingsPage
from .page_troubleshoot import TroubleshootPage
from .page_wiring import WiringPage
from ..processing import RunRecorder

COMPACT_BELOW_WIDTH = 1150

NAV = [
    ("dashboard", "Tableau de bord"),
    ("analysis", "Analyse du tir"),
    ("journal", "Journal de réglage"),
    ("compare", "Comparaison"),
    ("library", "Historique"),
    ("diagnostics", "Diagnostic"),
    ("troubleshoot", "Dépannage"),
    ("wiring", "Câblage"),
    ("settings", "Réglages"),
]


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.ctx = AppContext()
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(theme.app_icon())
        # Jamais plus grand que l'écran : un portable d'atelier fait souvent 1366 x 768
        available = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1440, int(available.width() * 0.96)), min(900, int(available.height() * 0.94)))
        self.setMinimumSize(980, 500)

        central = QWidget()
        self.setCentralWidget(central)
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._build_sidebar())

        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        self.stack = QStackedWidget()
        column.addWidget(self.stack, 1)
        self.toast = QLabel("")
        self.toast.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.toast.setStyleSheet(f"background: {theme.BRASS_DARK}; color: {theme.BRASS}; padding: 6px;")
        self.toast.hide()
        column.addWidget(self.toast)
        layout.addLayout(column, 1)

        self.dashboard = DashboardPage(self.ctx)
        self.analysis = AnalysisPage(self.ctx)
        self.compare = ComparePage(self.ctx)
        self.journal = JournalPage(self.ctx, self.compare.select_runs)
        self.library = LibraryPage(self.ctx, self.compare.select_runs)
        self.diagnostics = DiagnosticsPage(self.ctx)
        self.troubleshoot = TroubleshootPage(self.ctx)
        self.wiring = WiringPage(self.ctx)
        self.settings = SettingsPage(self.ctx)
        self.pages = {"dashboard": self.dashboard, "analysis": self.analysis, "journal": self.journal,
                      "compare": self.compare,
                      "library": self.library, "diagnostics": self.diagnostics, "troubleshoot": self.troubleshoot,
                      "wiring": self.wiring,
                      "settings": self.settings}
        # Chaque page défile si la fenêtre est plus petite que ce qu'elle exige
        self.scrolls: dict[str, QScrollArea] = {}
        for key, page in self.pages.items():
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setWidget(page)
            self.scrolls[key] = area
            self.stack.addWidget(area)

        self.ctx.navigate.connect(self.go_to)
        self.ctx.toast.connect(self.show_toast)
        self.go_to("dashboard")

        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self.toast.hide)

        self._tick_count = 0
        self._alert_keys: set[str] = set()
        self.timer = QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(self._tick)
        self.timer.start()

        # Limité à cette fenêtre et au tableau de bord : pas question de lancer un tir depuis
        # une boîte de dialogue, ni de priver les autres pages de la barre d'espace.
        self.space_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Space), self)
        self.space_shortcut.activated.connect(self.dashboard.toggle_run)
        self.go_to("dashboard")
        full = QShortcut(QKeySequence(Qt.Key.Key_F11), self)
        full.activated.connect(lambda: self.showNormal() if self.isFullScreen() else self.showFullScreen())

    def _build_sidebar(self) -> QFrame:
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(214)
        self.sidebar = sidebar
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(12, 16, 12, 14)
        layout.setSpacing(3)

        brand = QHBoxLayout()
        brand.setSpacing(9)
        logo = QLabel()
        logo.setPixmap(theme.logo_pixmap(36))
        logo.setFixedSize(36, 36)
        names_box = QWidget()
        names = QVBoxLayout(names_box)
        names.setContentsMargins(0, 0, 0, 0)
        names.setSpacing(0)
        self.brand_names = names_box
        name = QLabel("Banc de Puissance")
        name.setObjectName("AppName")
        name.setStyleSheet("font-size: 12pt;")
        sub = QLabel(f"Mobylette · Arduino UNO · v{APP_VERSION}")
        sub.setObjectName("AppSub")
        sub.setStyleSheet("font-size: 7.5pt;")
        names.addWidget(name)
        names.addWidget(sub)
        brand.addWidget(logo)
        brand.addWidget(names_box)
        brand.addStretch(1)
        layout.addLayout(brand)
        layout.addSpacing(18)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: dict[str, QPushButton] = {}
        for key, label in NAV:
            button = QPushButton(f"  {label}")
            button.setObjectName("Nav")
            button.setToolTip(label)
            button.setCheckable(True)
            button.setIconSize(QSize(20, 20))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, target=key: self.go_to(target))
            self.nav_group.addButton(button)
            self.nav_buttons[key] = button
            layout.addWidget(button)
        layout.addStretch(1)

        self.status_label = QLabel("Non connecté")
        self.status_label.setObjectName("Faint")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        return sidebar

    def resizeEvent(self, event) -> None:
        self._apply_sidebar_mode(self.width() < COMPACT_BELOW_WIDTH)
        super().resizeEvent(event)

    def _apply_sidebar_mode(self, compact: bool) -> None:
        """Sur un écran étroit, la barre latérale ne garde que les icônes."""
        self.sidebar.setFixedWidth(64 if compact else 214)
        self.brand_names.setVisible(not compact)
        self.status_label.setVisible(not compact)
        for key, label in NAV:
            self.nav_buttons[key].setText("" if compact else f"  {label}")

    def current_page(self) -> QWidget:
        return self.stack.currentWidget().widget()

    def go_to(self, key: str) -> None:
        self.stack.setCurrentWidget(self.scrolls[key])
        if hasattr(self, "space_shortcut"):
            self.space_shortcut.setEnabled(key == "dashboard")
        for name, button in self.nav_buttons.items():
            active = name == key
            button.setChecked(active)
            button.setIcon(theme.nav_icon(name, active))

    def show_toast(self, message: str) -> None:
        self.toast.setText(message)
        self.toast.show()
        self._toast_timer.start(5000)

    def _tick(self) -> None:
        self.dashboard.tick()
        self._tick_count += 1
        if self._tick_count % 6 == 0:
            link = self.ctx.link
            cfg = self.ctx.cfg
            link.sync_blanking(cfg)
            link.sync_lambda(cfg)
            if link.connected and not link.simulated and link.stats.firmware and cfg.firmware_seen != link.stats.firmware:
                cfg.firmware_seen = link.stats.firmware
                self.ctx.save_config()
            paused = self.ctx.calibrating or self.troubleshoot.busy or self.diagnostics.autotest_running
            if self.ctx.health.update(link.store, link.stats, cfg, time.monotonic(), link.connected, paused):
                self.ctx.health_changed.emit()
                errors = {a.key for a in self.ctx.health.active if a.issue.level == "error"}
                if errors - self._alert_keys:
                    self.ctx.beep("alerte")
                self._alert_keys = errors
            self._update_status(link)
            if self.current_page() is self.diagnostics:
                self.diagnostics.tick()
            # Une mesure de la vérification guidée continue même si l'on change de page
            if self.current_page() is self.troubleshoot or self.troubleshoot.busy:
                self.troubleshoot.tick()

    def _update_status(self, link) -> None:
        if link.connected:
            text = "Simulateur actif" if link.simulated else f"UNO connecté\n{link.stats.received_b + link.stats.received_r} impulsions"
        else:
            text = "Non connecté"
        alerts = self.ctx.health.active
        color = ""
        if alerts:
            errors = sum(a.issue.level == "error" for a in alerts)
            text += f"\n⚠ {len(alerts)} alerte{'s' if len(alerts) > 1 else ''} montage"
            color = theme.ERROR if errors else theme.WARN
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color: {color};" if color else "")
        self.nav_buttons["troubleshoot"].setToolTip(
            "Dépannage : " + alerts[0].issue.title if alerts else "Dépannage")

    def closeEvent(self, event) -> None:
        # Fermer la fenêtre en plein tir ne doit pas le faire perdre
        if self.ctx.recorder.state == RunRecorder.RECORDING:
            self.dashboard.finish_run(navigate=False)
        self.timer.stop()
        if self.dashboard.big is not None:
            self.dashboard.big.close()
        self.ctx.link.disconnect()
        super().closeEvent(event)
