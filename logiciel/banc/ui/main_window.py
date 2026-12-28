"""Fenêtre principale : navigation, boucle de rafraîchissement et messages."""
from __future__ import annotations

import time

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractSpinBox, QApplication, QButtonGroup, QComboBox, QDialog, QFrame, QHBoxLayout,
                               QLabel, QLineEdit, QMainWindow, QPlainTextEdit, QPushButton, QScrollArea,
                               QStackedWidget, QVBoxLayout, QWidget)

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
    ("library", "Historique"),
    ("compare", "Comparaison"),
    ("journal", "Journal de réglage"),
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
        self.analysis.overlay.clicked.connect(self.overlay_current)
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
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self.toast.hide)

        self._tick_count = 0
        self._alert_keys: set[str] = set()
        self._wiring_state: tuple = ()
        self.timer = QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(self._tick)
        self.timer.start()

        # Limité à cette fenêtre et au tableau de bord : pas question de lancer un tir depuis
        # une boîte de dialogue, ni de priver les autres pages de la barre d'espace.
        self.space_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Space), self)
        self.space_shortcut.setAutoRepeat(False)
        QShortcut(QKeySequence("F9"), self).activated.connect(self.dashboard.reset_live)
        self.usb_shortcut = QShortcut(QKeySequence("F8"), self)
        self.usb_shortcut.setAutoRepeat(False)
        self.usb_shortcut.activated.connect(self.dashboard.usb_run)
        self.space_shortcut.activated.connect(self.dashboard.toggle_run)
        # Beaucoup de boutons USB envoient Entrée : elle commande le tir, sauf là où elle sert à autre chose
        self.enter_shortcuts = [QShortcut(QKeySequence(key), self) for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)]
        for shortcut in self.enter_shortcuts:
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(self.dashboard.usb_run)
        QApplication.instance().focusChanged.connect(self._update_enter)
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
        layout.addSpacing(4)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: dict[str, QPushButton] = {}
        for key, label in NAV:
            button = QPushButton(f"  {label}")
            button.setObjectName("Nav")
            button.setToolTip(label)
            button.setAccessibleName(label)
            button.setCheckable(True)
            button.setIconSize(QSize(20, 20))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, target=key: self.go_to(target))
            self.nav_group.addButton(button)
            self.nav_buttons[key] = button
            layout.addWidget(button)
        layout.addStretch(1)

        self.help_button = QPushButton("Guide rapide · F1")
        self.help_button.setAccessibleName("Guide rapide")
        self.help_button.setToolTip("Guide rapide (F1)")
        self.help_button.clicked.connect(self.show_guide)
        layout.addWidget(self.help_button)
        QShortcut(QKeySequence("F1"), self).activated.connect(self.show_guide)
        QShortcut(QKeySequence("Alt+Home"), self).activated.connect(lambda: self.go_to("dashboard"))
        self.status_label = QLabel("Non connecté")
        self.status_label.setObjectName("Faint")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        return sidebar

    def resizeEvent(self, event) -> None:
        self._apply_sidebar_mode(self.width() < COMPACT_BELOW_WIDTH)
        small = self.height() < 590
        for button in self.nav_buttons.values():
            button.setStyleSheet("padding: 5px 10px;" if small else "")
        super().resizeEvent(event)

    def _apply_sidebar_mode(self, compact: bool) -> None:
        """Sur un écran étroit, la barre latérale ne garde que les icônes."""
        self.sidebar.setFixedWidth(64 if compact else 214)
        self.help_button.setText("?" if compact else "Guide rapide · F1")
        self.help_button.setStyleSheet("padding: 5px;" if compact else "")
        self.brand_names.setVisible(not compact)
        self.status_label.setVisible(not compact)
        for key, label in NAV:
            self.nav_buttons[key].setText("" if compact else f"  {label}")

    def show_guide(self) -> None:
        if self.ctx.recorder.state != RunRecorder.IDLE:
            self.show_toast("Guide disponible après la fin du tir ou l’annulation de l’armement.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Guide rapide")
        layout = QVBoxLayout(dialog)
        layout.setSpacing(10)
        layout.setContentsMargins(20, 16, 20, 16)
        for key, title, detail in (
            ("dashboard", "Essayer sans Arduino", "Activez le simulateur puis cliquez sur « Jouer un tir complet ». "
             "L’analyse s’ouvre automatiquement. Le tir est marqué comme simulé dans l’historique."),
            ("wiring", "Préparer le banc", "Décrivez le câblage et installez le firmware. Sur le tableau de bord, "
             "choisissez le port USB et cliquez sur Connecter."),
            ("troubleshoot", "Vérifier le montage", "Suivez la vérification guidée, puis terminez la mise en service "
             "et l’étalonnage indiqués sur le tableau de bord avant le premier tir réel."),
            ("library", "Retrouver et comparer", "Filtrez les tirs par origine. Double-cliquez sur une ligne pour "
             "l’analyser ou sélectionnez plusieurs lignes avec Ctrl pour les comparer."),
        ):
            button = QPushButton(title)
            button.clicked.connect(lambda checked=False, target=key: (dialog.accept(), self.go_to(target)))
            layout.addWidget(button)
            label = QLabel(detail)
            label.setWordWrap(True)
            label.setFixedWidth(460)
            layout.addWidget(label)
        layout.addWidget(QLabel("Alt + Début   Tableau de bord      ·      F11   Plein écran      ·      Échap   Fermer"))
        dialog.exec()
        dialog.deleteLater()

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

    def _update_enter(self, *_args) -> None:
        """Entrée ne commande le tir que si un appui agirait, et jamais pendant une saisie."""
        focus = self.focusWidget()
        typing = (isinstance(focus, (QLineEdit, QPlainTextEdit, QAbstractSpinBox)) or
                  (isinstance(focus, QComboBox) and focus.isEditable()))
        enabled = not typing and self.dashboard.can_usb_run()
        for shortcut in self.enter_shortcuts:
            if shortcut.isEnabled() != enabled:
                shortcut.setEnabled(enabled)

    def _tick(self) -> None:
        self.dashboard.tick()
        self._update_enter()
        self._tick_count += 1
        if self._tick_count % 6 == 0:
            link = self.ctx.link
            cfg = self.ctx.cfg
            link.sync_blanking(cfg)
            link.sync_lambda(cfg)
            link.sync_wiring(cfg)
            self._follow_wiring(link)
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

    def _follow_wiring(self, link) -> None:
        """La carte reconnue par le firmware passe dans le plan, sauf pendant un tir."""
        stats = link.stats
        state = (link.connected, stats.board, stats.wiring, stats.wiring_forced)
        if state == self._wiring_state or self.ctx.recorder.state == RunRecorder.RECORDING:
            return
        self._wiring_state = state
        seen = link.adopt_wiring(self.ctx.cfg)
        if seen is not None:
            self.ctx.save_config()
            self.ctx.toast.emit(f"{stats.board_label} reconnue : rouleau sur D2, moteur sur D3" if seen else
                                "Câblage classique reconnu : bougie sur D2, rouleau sur D3")
        self.ctx.wiring_changed.emit()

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
        if self.status_label.text() != text:
            self.status_label.setText(text)
        style = f"color: {color};" if color else ""
        if self.status_label.styleSheet() != style:
            self.status_label.setStyleSheet(style)
        self.nav_buttons["troubleshoot"].setToolTip(
            "Dépannage : " + alerts[0].issue.title if alerts else "Dépannage")

    def overlay_current(self) -> None:
        run = self.ctx.run
        if run and run.path:
            self.compare.select_runs([str(run.path)])
            self.go_to("compare")

    def closeEvent(self, event) -> None:
        # Fermer la fenêtre en plein tir ne doit pas le faire perdre
        if self.ctx.recorder.state == RunRecorder.RECORDING:
            self.dashboard.finish_run(navigate=False)
        self.timer.stop()
        if self.dashboard.big is not None:
            self.dashboard.big.close()
        self.ctx.link.disconnect()
        super().closeEvent(event)
