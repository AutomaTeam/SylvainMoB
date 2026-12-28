"""Tableau de bord : connexion, cadrans en direct et commande du tir."""
from __future__ import annotations

from collections import deque
import html
import logging
import time

import numpy as np
import serial
from PySide6.QtCore import QEventLoop, Qt
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from .. import FIRMWARE_VERSION
from ..ardyno import pin_text
from .. import config as config_module
from ..commissioning import milestones, next_milestone
from ..config import Config
from ..diagnostics import ardyno_needs_firmware, firmware_is_outdated
from ..link import available_ports
from ..engine_sensors import LEAN_DANGER_AFR, STOICH_AFR, afr_from_volts, lambda_line, volts_from_sum
from ..installation import Installation
from ..processing import LiveValues, RunRecorder, analyse_run, live_values, pulse_rate
from ..readiness import overall, readiness
from ..setup_sheet import ADVISED_RUNS, setup_key, setup_summary
from ..simulator import SimFaults
from . import theme
from .context import AppContext
from .big_display import BigDisplay
from .setup_dialog import SetupDialog
from .widgets import (
    Banner,
    Gauge,
    Led,
    Plot,
    PlotCard,
    StatCard,
    card,
    chip,
    fr_number,
    page_header,
    set_chip,
)

HISTORY_S = 30.0
RECONNECT_FOR_S = 180.0  # après une coupure USB, durée pendant laquelle on retente la connexion
RECONNECT_EVERY_S = 2.0
DEMO_FAULTS = SimFaults(missed_roller=0.04, false_roller=0.2, misfire=0.01)


class DashboardPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self.live = LiveValues()
        self._opening = False  # port en cours d'ouverture
        self._history: deque[tuple[float, float, float, float]] = deque()
        self._last_counts = (0, 0)
        self._last_history_at = 0.0
        self._lost_at_start = 0
        self._resets_at_start = 0
        self._ports: list[str] = []
        self._reconnect: tuple[str, float] | None = None  # (port, retenté jusqu'à)
        self._next_try = 0.0
        self._last_run_end: float | None = None  # time.monotonic() à la fin du dernier tir de la séance
        self._temp_at_start: float | None = None
        self._session_temps: list[float] = []  # température du moteur au départ des tirs de la séance
        self._ready_at = 0.0
        self._resting = False
        self.last_checks = []
        self.big: BigDisplay | None = None  # grand affichage, créé à la demande

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(10)

        header, _, self.subtitle = page_header("Tableau de bord", "Non connecté")
        self.port_combo = QComboBox()
        self.port_combo.setMinimumWidth(170)
        self.refresh_button = QPushButton("Actualiser")
        self.refresh_button.setProperty("kind", "ghost")
        self.refresh_button.clicked.connect(self.refresh_ports)
        self.connect_button = QPushButton("Connecter")
        self.connect_button.setProperty("kind", "primary")
        self.connect_button.clicked.connect(self.toggle_connection)
        self.sim_button = QPushButton("Simulateur")
        self.sim_button.setToolTip("Essayer le logiciel sans Arduino : les données sont simulées.")
        self.sim_button.clicked.connect(self.toggle_simulator)
        for widget in (self.port_combo, self.refresh_button, self.connect_button, self.sim_button):
            header.addWidget(widget)
        root.addLayout(header)

        # Mise en service : toujours la prochaine étape, jusqu'au premier vrai tir
        self.config_banner = Banner("", "Continuer")
        self.config_banner.label.setTextFormat(Qt.TextFormat.RichText)
        self.config_banner.clicked.connect(self._open_next_milestone)
        self._next_milestone = None
        root.addWidget(self.config_banner)
        # Surveillance du montage : ce qui cloche en ce moment
        self.health_banner = Banner("", "Que faire ?", error=True)
        self.health_banner.label.setTextFormat(Qt.TextFormat.RichText)
        self.health_banner.clicked.connect(ctx.open_alerts)
        self.health_banner.hide()
        root.addWidget(self.health_banner)
        ctx.health_changed.connect(self.refresh_health)
        ctx.library_changed.connect(self.refresh_milestone)
        self.link_banner = Banner("", "Voir le diagnostic", error=True)
        self.link_banner.clicked.connect(lambda: ctx.navigate.emit("diagnostics"))
        self.link_banner.hide()
        root.addWidget(self.link_banner)

        body = QHBoxLayout()
        body.setSpacing(12)
        root.addLayout(body, 1)

        left = QVBoxLayout()
        left.setSpacing(12)
        body.addLayout(left, 1)

        gauges_frame, gauges_layout = card()
        grid = QGridLayout()
        grid.setSpacing(4)
        cfg = ctx.cfg
        self.gauge_rpm = Gauge("Régime moteur", "tr/min", cfg.gauge_rpm_max, theme.RPM,
                               red_from=cfg.gauge_rpm_red, label_div=1000.0)
        self.gauge_speed = Gauge("Vitesse rouleau", "km/h", cfg.gauge_speed_max, theme.SPEED, decimals=1)
        self.gauge_power = Gauge("Puissance", "ch", cfg.gauge_power_max, theme.POWER, decimals=2)
        self.gauge_torque = Gauge("Couple moteur", "N·m", cfg.gauge_torque_max, theme.TORQUE, decimals=2)
        self.gauges = (self.gauge_rpm, self.gauge_speed, self.gauge_power, self.gauge_torque)
        grid.addWidget(self.gauge_rpm, 0, 0, 2, 2)
        grid.addWidget(self.gauge_speed, 0, 2, 2, 2)
        grid.addWidget(self.gauge_power, 0, 4)
        grid.addWidget(self.gauge_torque, 1, 4)
        for column, stretch in enumerate((2, 2, 2, 2, 2)):
            grid.setColumnStretch(column, stretch)
        gauges_layout.addLayout(grid)
        left.addWidget(gauges_frame, 5)

        self.history_plot = Plot(x_label="", y_label="tr/min", y_color=theme.RPM, y2_label="km/h · ch×10",
                                 y2_color=theme.SPEED)
        self.history_rpm = self.history_plot.curve(theme.RPM, 1.8)
        self.history_speed = self.history_plot.curve(theme.SPEED, 1.8, second=True)
        self.history_power = self.history_plot.curve(theme.POWER, 1.8, second=True)
        self.history_plot.getPlotItem().getAxis("bottom").setTickSpacing(5, 1)
        self.history_card = PlotCard(f"Les {HISTORY_S:.0f} dernières secondes", self.history_plot)
        self.history_card.readout.setText(f'<span style="color:{theme.RPM}">Régime</span> &nbsp; '
                                     f'<span style="color:{theme.SPEED}">Vitesse</span> &nbsp; '
                                     f'<span style="color:{theme.POWER}">Puissance×10</span>')
        left.addWidget(self.history_card, 3)

        # La colonne de droite défile si l'écran est trop bas pour tout afficher
        side_body = QWidget()
        side_body.setObjectName("ScrollBody")
        side = QVBoxLayout(side_body)
        side.setContentsMargins(0, 0, 0, 0)
        side.setSpacing(12)
        self.side_area = side_area = QScrollArea()
        side_area.setWidgetResizable(True)
        side_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        side_area.setFixedWidth(304)
        side_area.setWidget(side_body)
        body.addWidget(side_area)
        side_widget_width = 292

        signals_frame, signals_layout = card("Capteurs")
        signals_frame.setFixedWidth(side_widget_width)
        self.pin_labels: list[tuple[QLabel, str]] = []
        for name, attr_led, attr_rate, color in (("D2 Bougie", "led_b", "rate_b", theme.RPM),
                                                 ("D3 Rouleau", "led_r", "rate_r", theme.SPEED)):
            row = QHBoxLayout()
            led = Led(color)
            setattr(self, attr_led, led)
            label = QLabel(name)
            self.pin_labels.append((label, name))
            rate = QLabel("0 Hz")
            rate.setFont(theme.num_font(10.5))
            rate.setStyleSheet(f"color: {theme.MUTED};")
            setattr(self, attr_rate, rate)
            row.addWidget(led)
            row.addWidget(label)
            row.addStretch(1)
            row.addWidget(rate)
            signals_layout.addLayout(row)
        self.air_row = QWidget()
        air_layout = QHBoxLayout(self.air_row)
        air_layout.setContentsMargins(20, 0, 0, 0)
        air_layout.addWidget(QLabel("Air"))
        air_layout.addStretch(1)
        self.air_value = QLabel("")
        self.air_value.setFont(theme.num_font(10.5))
        self.air_value.setStyleSheet(f"color: {theme.MUTED};")
        air_layout.addWidget(self.air_value)
        self.air_row.hide()
        signals_layout.addWidget(self.air_row)
        # Capteurs moteur du firmware 2.3, affichés seulement quand ils parlent
        for attr, name in (("temp", "Moteur"), ("afr", "Richesse")):
            row_widget = QWidget()
            row_layout = QHBoxLayout(row_widget)
            row_layout.setContentsMargins(20, 0, 0, 0)
            row_layout.addWidget(QLabel(name))
            row_layout.addStretch(1)
            value = QLabel("")
            value.setFont(theme.num_font(10.5))
            value.setStyleSheet(f"color: {theme.MUTED};")
            row_layout.addWidget(value)
            row_widget.hide()
            signals_layout.addWidget(row_widget)
            setattr(self, f"{attr}_row", row_widget)
            setattr(self, f"{attr}_value", value)
        side.addWidget(signals_frame)

        run_frame, run_layout = card("Tir")
        run_frame.setFixedWidth(side_widget_width)
        self.state_chip = chip("Non connecté", theme.FAINT)
        self.timer_label = QLabel("00:00,0")
        self.timer_label.setFont(theme.num_font(30, bold=True))
        self.timer_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        state_row = QHBoxLayout()
        state_row.addStretch(1)
        state_row.addWidget(self.state_chip)
        state_row.addStretch(1)
        run_layout.addLayout(state_row)
        run_layout.addWidget(self.timer_label)
        self._button_count = 0
        self._ignore_before_us = 0  # impulsions antérieures à une remise à zéro
        self.run_button = QPushButton("DÉMARRER LE TIR")
        self.run_button.setProperty("kind", "primary")
        self.run_button.setMinimumHeight(46)
        self.run_button.setToolTip("Espace, bouton USB (Entrée ou F8) ou poussoir R4 sur D4")
        self.run_button.clicked.connect(self.toggle_run)
        run_layout.addWidget(self.run_button)
        self.arm_button = QPushButton("Armer le départ automatique")
        self.arm_button.setToolTip("Le tir démarre seul quand le rouleau accélère et s'arrête quand il ralentit.")
        self.arm_button.clicked.connect(self.toggle_arm)
        run_layout.addWidget(self.arm_button)
        self.reset_button = QPushButton("Réinitialiser")
        self.reset_button.setProperty("kind", "ghost")
        self.reset_button.setEnabled(False)
        self.reset_button.setToolTip("Remet les cadrans, le chronomètre et l'armement à zéro, sans se déconnecter (F9).\n"
                                     "Un tir en cours est arrêté et gardé dans l'historique s'il contient des mesures.")
        self.reset_button.clicked.connect(self.reset_live)
        run_layout.addWidget(self.reset_button)
        # Feu vert avant le tir : ce qui rendrait le tir douteux ou incomparable
        self.ready_label = QLabel("")
        self.ready_label.setWordWrap(True)
        self.ready_label.setTextFormat(Qt.TextFormat.RichText)
        self.ready_label.setToolTip("Rien n'empêche de tirer, mais un tir fait moteur froid, trop tôt après le "
                                    "précédent ou avec une alerte de montage ne se compare pas aux autres.")
        run_layout.addWidget(self.ready_label)
        self.big_button = QPushButton("Grand affichage")
        self.big_button.setProperty("kind", "ghost")
        self.big_button.setToolTip("Régime, vitesse et puissance en très gros, lisibles depuis la selle. "
                                   "Idéal sur un second écran ou une télé.")
        self.big_button.clicked.connect(self.open_big_display)
        run_layout.addWidget(self.big_button)
        self.notes_edit = QLineEdit()
        self.notes_edit.returnPressed.connect(self._note_done)
        self.notes_edit.setPlaceholderText("Notes du tir : gicleur, pot, réglage...")
        run_layout.addWidget(self.notes_edit)
        self.setup_label = QLabel("")
        self.setup_label.setObjectName("Muted")
        self.setup_label.setWordWrap(True)
        self.setup_label.setTextFormat(Qt.TextFormat.RichText)
        run_layout.addWidget(self.setup_label)
        self.setup_button = QPushButton("Fiche réglage...")
        self.setup_button.setProperty("kind", "ghost")
        self.setup_button.setToolTip("Ce qui est monté sur la mobylette : gicleur, galets, pot... "
                                     "Chaque tir garde cette fiche pour la comparaison avant/après.")
        self.setup_button.clicked.connect(self.edit_setup)
        run_layout.addWidget(self.setup_button)
        side.addWidget(run_frame)

        self.last_frame, last_layout = card("Dernier tir")
        self.last_frame.setFixedWidth(side_widget_width)
        self.last_power = StatCard("Puissance max", theme.POWER)
        self.last_power.setStyleSheet("QFrame#Card { border: none; background: transparent; }")
        self.last_power.layout().setContentsMargins(0, 0, 0, 0)
        self.last_power.hide()
        last_layout.addWidget(self.last_power)
        self.last_detail = QLabel("Aucun tir pour le moment.")
        self.last_detail.setObjectName("Muted")
        self.last_detail.setWordWrap(True)
        last_layout.addWidget(self.last_detail)
        self.last_open = QPushButton("Voir l'analyse")
        self.last_open.clicked.connect(lambda: ctx.navigate.emit("analysis"))
        self.last_open.setEnabled(False)
        last_layout.addWidget(self.last_open)
        side.addWidget(self.last_frame)

        self.sim_frame, sim_layout = card("Simulateur")
        self.sim_frame.setFixedWidth(side_widget_width)
        self.sim_run_button = QPushButton("Jouer un tir complet")
        self.sim_run_button.setProperty("kind", "primary")
        self.sim_run_button.clicked.connect(self.play_simulated_run)
        sim_layout.addWidget(self.sim_run_button)
        throttle_row = QHBoxLayout()
        throttle_row.addWidget(QLabel("Gaz"))
        self.throttle = QSlider(Qt.Orientation.Horizontal)
        self.throttle.setRange(0, 100)
        self.throttle.valueChanged.connect(self._throttle_changed)
        throttle_row.addWidget(self.throttle, 1)
        sim_layout.addLayout(throttle_row)
        self.faults_check = QCheckBox("Injecter décrochages et parasites")
        self.faults_check.setToolTip("Reproduit les défauts analysés page 8 du cahier des charges.")
        self.faults_check.toggled.connect(self._faults_toggled)
        sim_layout.addWidget(self.faults_check)
        self.sim_frame.hide()
        side.insertWidget(0, self.sim_frame)
        side.addStretch(1)

        self.refresh_ports()
        self.config_applied()
        ctx.config_changed.connect(self.config_applied)
        ctx.config_changed.connect(self.refresh_setup)
        ctx.config_changed.connect(self._refresh_pins)
        self._refresh_pins()
        ctx.library_changed.connect(self.refresh_setup)
        self.refresh_setup()
        ctx.link_changed.connect(self._after_link_change)
        ctx.link_changed.connect(self.refresh_setup)

    def config_applied(self) -> None:
        cfg = self.ctx.cfg
        self.refresh_milestone()
        self.gauge_rpm.configure(cfg.gauge_rpm_max, cfg.gauge_rpm_red)
        self.gauge_speed.configure(cfg.gauge_speed_max)
        self.gauge_power.configure(cfg.gauge_power_max)
        self.gauge_torque.configure(cfg.gauge_torque_max)

    def refresh_milestone(self) -> None:
        steps = milestones(self.ctx.cfg, self.ctx.has_real_run())
        self._next_milestone = step = next_milestone(steps)
        # En démo, le faux historique n'a pas besoin de mise en service
        if step is None or config_module.DEMO_DIR is not None or self.ctx.link.simulated:
            self.config_banner.hide()
            return
        done = sum(s.done for s in steps)
        color = theme.ERROR if step.level == "error" else theme.BRASS
        self.config_banner.label.setText(
            f'<span style="color:{color}"><b>Mise en service {done}/{len(steps)} · {html.escape(step.title)}</b> : '
            f"{html.escape(step.detail)}</span>")
        if self.config_banner.button is not None:
            self.config_banner.button.setText(step.action)
        self.config_banner.show()

    def _open_next_milestone(self) -> None:
        if self._next_milestone is not None:
            self.ctx.navigate.emit(self._next_milestone.target)

    def refresh_health(self) -> None:
        alerts = self.ctx.health.active
        if not alerts:
            self.health_banner.hide()
            return
        top = alerts[0].issue
        color = theme.ERROR if top.level == "error" else theme.WARN
        more = f" (+{len(alerts) - 1} autre{'s' if len(alerts) > 2 else ''})" if len(alerts) > 1 else ""
        self.health_banner.label.setText(
            f'<span style="color:{color}"><b>Montage : {html.escape(top.title)}</b>{more}<br>'
            f'<span style="color:{theme.MUTED}">{html.escape(top.detail)}</span></span>')
        self.health_banner.show()

    def _refresh_pins(self) -> None:
        ardyno = Installation.from_dict(self.ctx.cfg.installation).ardyno
        for label, name in self.pin_labels:
            label.setText(pin_text(name, ardyno))

    def refresh_ports(self) -> None:
        current = self.port_combo.currentData() or self.ctx.cfg.last_port
        self.port_combo.clear()
        for port in available_ports():
            self.port_combo.addItem(port.label, port.device)
        if self.port_combo.count() == 0:
            self.port_combo.addItem("Aucun port : brancher l'UNO", None)
        index = self.port_combo.findData(current)
        if index >= 0:
            self.port_combo.setCurrentIndex(index)

    def toggle_connection(self) -> None:
        link = self.ctx.link
        if self._busy_recording():
            return
        self._reconnect = None
        if link.connected and not link.simulated:
            link.disconnect()
            self._after_link_change()
            return
        device = self.port_combo.currentData()
        if not device:
            self.refresh_ports()
            device = self.port_combo.currentData()
            if not device:
                QMessageBox.information(self, "Aucun port série",
                                        "Aucun Arduino détecté. Branchez l'UNO en USB, puis cliquez sur "
                                        "Actualiser. Le bouton Simulateur permet d'essayer le logiciel sans matériel.")
                return
        try:
            self._open_port(device)
        except (serial.SerialException, OSError) as exc:
            QMessageBox.warning(self, "Connexion impossible",
                                f"Impossible d'ouvrir {device}.\n\nLe moniteur série de l'IDE Arduino est peut-être "
                                f"encore ouvert : un port ne peut servir qu'à un seul programme à la fois.\n\n{exc}")
            return
        self.ctx.cfg.last_port = device
        self.ctx.save_config()
        self._after_link_change()

    def _open_port(self, device: str) -> None:
        """Ouvre le port en gardant la fenêtre vivante ; les clics attendent que ce soit fini."""
        self._opening = True
        self.connect_button.setText("Connexion…")
        try:
            self.ctx.link.connect_serial(device, self.ctx.cfg, lambda: QApplication.processEvents(
                QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents))
        finally:
            self._opening = False
            self.connect_button.setText("Connecter")

    def toggle_simulator(self) -> None:
        link = self.ctx.link
        if self._busy_recording():
            return
        self._reconnect = None
        if link.connected and link.simulated:
            link.disconnect()
        else:
            link.connect_simulator(self.ctx.cfg, DEMO_FAULTS if self.faults_check.isChecked() else None)
        self._after_link_change()

    def _busy_recording(self) -> bool:
        if self.ctx.recorder.state == RunRecorder.RECORDING:
            QMessageBox.information(self, "Tir en cours", "Arrêtez d'abord le tir en cours.")
            return True
        return False

    def _after_link_change(self) -> None:
        link = self.ctx.link
        self._button_count = link.stats.button_presses
        self.ctx.recorder.cancel()
        self._ignore_before_us = 0
        self._history.clear()
        self._last_counts = (0, 0)
        for gauge in self.gauges:
            gauge.reset_peak()
            gauge.set_value(0.0)
        self.sim_frame.setVisible(link.connected and link.simulated)
        self.side_area.verticalScrollBar().setValue(0)
        self.refresh_milestone()
        for curve in (self.history_rpm, self.history_speed, self.history_power):
            curve.clear()
        self.rate_b.setText("—")
        self.rate_r.setText("—")
        self.air_row.hide()
        self.temp_row.hide()
        self.afr_row.hide()
        self.throttle.setValue(0)
        self.connect_button.setText("Déconnecter" if link.connected and not link.simulated else "Connecter")
        self.connect_button.setProperty("kind", "ghost" if link.connected and not link.simulated else "primary")
        self.connect_button.style().unpolish(self.connect_button)
        self.connect_button.style().polish(self.connect_button)
        self.sim_button.setText("Arrêter le simulateur" if link.simulated else "Simulateur")
        self.connect_button.setEnabled(not link.simulated)
        self.port_combo.setEnabled(not link.connected)
        self.refresh_button.setEnabled(not link.connected)
        self.live = LiveValues()
        self._update_run_controls()
        self.refresh_readiness(force=True)

    def _throttle_changed(self, value: int) -> None:
        virtual = self.ctx.link.virtual
        if virtual is not None:
            virtual.bench.throttle = value / 100.0

    def _faults_toggled(self, enabled: bool) -> None:
        virtual = self.ctx.link.virtual
        if virtual is not None:
            virtual.bench.faults = DEMO_FAULTS if enabled else SimFaults()

    def play_simulated_run(self) -> None:
        virtual = self.ctx.link.virtual
        if virtual is None or self.ctx.recorder.state != RunRecorder.IDLE:
            return
        virtual.bench.omega = 0.0
        virtual.play_run(idle_s=1.5, wot_s=6.5, coast_s=3.5)
        if self.ctx.recorder.state == RunRecorder.IDLE:
            self.ctx.recorder.arm()
            self.ctx.beep("arme")
        self._update_run_controls()

    def can_usb_run(self) -> bool:
        return (self.ctx.recorder.state == RunRecorder.RECORDING or
                (self.isVisible() and not self.ctx.calibrating) or
                (self.big is not None and self.big.isVisible()))

    def usb_run(self):
        if self.can_usb_run():
            self.toggle_run()

    def _note_done(self) -> None:
        """Entrée valide la note et sort du champ, pour que le bouton USB commande de nouveau le tir."""
        self.run_button.setFocus()
        self.ctx.toast.emit("Note validée. Entrée commande de nouveau le tir.")

    def toggle_run(self) -> None:
        recorder = self.ctx.recorder
        link = self.ctx.link
        if recorder.state == RunRecorder.RECORDING:
            self.finish_run()
        elif link.connected:
            self._begin_recording(self._now_us())
        self._update_run_controls()

    def reset_live(self) -> None:
        """Tout à zéro en un clic, liaison conservée. Aucune mesure déjà faite n'est perdue."""
        link, recorder = self.ctx.link, self.ctx.recorder
        if not link.connected or self.ctx.calibrating:
            return
        now_us = self._now_us()
        if recorder.state == RunRecorder.RECORDING:
            _, t_r = link.store.window(recorder.start_us, now_us)
            if len(t_r) >= 10:
                self.finish_run(navigate=False)
        recorder.cancel()
        self._ignore_before_us = now_us
        self.live = LiveValues()
        self._history.clear()
        for curve in (self.history_rpm, self.history_speed, self.history_power):
            curve.clear()
        for gauge in self.gauges:
            gauge.reset_peak()
            gauge.set_value(0.0)
        self.timer_label.setText("00:00,0")
        self._update_run_controls()
        self.refresh_readiness(force=True)

    def toggle_arm(self) -> None:
        recorder = self.ctx.recorder
        if recorder.state == RunRecorder.ARMED:
            recorder.cancel()
        elif recorder.state == RunRecorder.IDLE and self.ctx.link.connected:
            recorder.arm()
            self.ctx.beep("arme")
        self._update_run_controls()

    def _begin_recording(self, now_us: int) -> None:
        recorder = self.ctx.recorder
        if recorder.state != RunRecorder.RECORDING:
            recorder.start(now_us, self.ctx.cfg)
        # En tir automatique, l'enregistreur est déjà passé en tir : le bip part dans les deux cas
        self.ctx.beep("depart")
        self._temp_at_start = self.ctx.link.stats.fresh_engine_temp()
        self._lost_at_start = self.ctx.link.stats.lost_link
        self._resets_at_start = self.ctx.link.stats.resets
        for gauge in self.gauges:
            gauge.reset_peak()

    def finish_run(self, navigate: bool = True) -> None:
        ctx = self.ctx
        recorder = ctx.recorder
        link = ctx.link
        now_us = self._now_us()
        start_us = recorder.start_us
        recorder.finish()
        ctx.beep("fin")
        t_b, t_r = link.store.window(start_us, now_us)
        lost = max(link.stats.lost_link - self._lost_at_start, 0)
        resets = [t for t in link.parser.reset_times_us if start_us <= t <= now_us]
        if len(t_r) < 3 and len(t_b) < 3:
            QMessageBox.warning(self, "Tir inexploitable",
                                "Presque aucune impulsion reçue pendant le tir : rien à analyser. "
                                "La page Diagnostic aide à vérifier les capteurs.")
            return
        # Avec un capteur d'air, la correction DIN utilise les conditions du moment
        cfg_used = Config.from_dict(ctx.cfg.to_dict())
        air = link.stats.fresh_air()
        if ctx.cfg.atmos_from_sensor and air is not None:
            cfg_used.atmos_temp_c, cfg_used.atmos_pressure_hpa = round(air[0], 2), round(air[1], 1)
            cfg_used.atmos_source = "capteur"
        else:
            cfg_used.atmos_source = "manuel"
        try:
            result = analyse_run(t_b, t_r, cfg_used, link_lost=lost, resets_us=resets)
        except Exception:
            # Les impulsions restent précieuses : elles permettront de refaire le calcul
            logging.exception("Échec du calcul d'un tir")
            result = None
        lambda_us, lambda_raw = link.store.lambda_window(start_us, now_us)
        temps = [self._temp_at_start, link.stats.fresh_engine_temp()]
        if any(value is not None for value in temps):
            self._session_temps.append(temps[0] if temps[0] is not None else temps[1])
        run, message = ctx.store_finished_run(t_b, t_r, result, link.simulated, self.notes_edit.text().strip(),
                                              lost, resets, cfg_used, lambda_us, lambda_raw,
                                              temps if any(v is not None for v in temps) else None)
        ctx.toast.emit(message)
        if result is None:
            QMessageBox.warning(self, "Calcul impossible",
                                "Ce tir n'a pas pu être calculé, mais ses impulsions brutes sont conservées dans "
                                "l'historique.")
            return
        self._last_run_end = time.monotonic()
        ctx.open_run(run, result)
        self._show_last_run(result)
        if navigate:
            ctx.navigate.emit("analysis")

    def edit_setup(self) -> None:
        dialog = SetupDialog(self.ctx.cfg.current_setup, self)
        if dialog.exec():
            self.ctx.cfg.current_setup = dialog.setup()
            self.ctx.save_config()

    def refresh_setup(self) -> None:
        """Réglage monté et nombre de tirs déjà faits avec lui : 3 par réglage pour pouvoir conclure."""
        setup = self.ctx.cfg.current_setup
        key = setup_key(setup)
        # Les tirs simulés ne comptent que pendant une séance au simulateur
        simulated = self.ctx.link.connected and self.ctx.link.simulated
        done = sum(1 for run in self.ctx.library_runs() if setup_key(run.setup) == key and run.simulated == simulated)
        text = f"<b>Réglage :</b> {html.escape(setup_summary(setup, 80))}<br>"
        if done >= ADVISED_RUNS:
            text += f'<span style="color:{theme.OK}">{done} tirs avec ce réglage : vous pouvez en changer.</span>'
        else:
            text += f"Prochain tir : {done + 1}{'er' if done == 0 else 'e'} sur {ADVISED_RUNS} avec ce réglage."
        self.setup_label.setText(text)

    def _show_last_run(self, result) -> None:
        unit = "km/h" if result.curve_is_speed else "tr/min"
        self.last_power.set(f"{fr_number(result.peak_power, 2)} ch",
                            f"à {fr_number(result.peak_power_x, 0)} {unit}")
        self.last_power.show()
        self.last_detail.setText(f"Couple {fr_number(result.peak_torque, 2)} N·m  ·  "
                                 f"{fr_number(result.max_speed, 1)} km/h  ·  Qualité {result.quality_label.lower()}")
        self.last_open.setEnabled(True)

    def _now_us(self) -> int:
        return int(self.ctx.link.store.latest_us)

    def _update_run_controls(self) -> None:
        link = self.ctx.link
        state = self.ctx.recorder.state
        recording = state == RunRecorder.RECORDING
        self.sim_run_button.setEnabled(link.simulated and state == RunRecorder.IDLE)
        self.sim_button.setEnabled(not recording and (not link.connected or link.simulated))
        self.run_button.setEnabled(link.connected)
        self.run_button.setText("ARRÊTER LE TIR" if recording else "DÉMARRER LE TIR")
        self.run_button.setProperty("kind", "danger" if recording else "primary")
        self.run_button.style().unpolish(self.run_button)
        self.run_button.style().polish(self.run_button)
        self.arm_button.setEnabled(link.connected and not recording)
        self.reset_button.setEnabled(link.connected)
        self.arm_button.setText("Annuler l'armement" if state == RunRecorder.ARMED else "Armer le départ automatique")
        if not link.connected:
            set_chip(self.state_chip, "Non connecté", theme.FAINT)
            self.timer_label.setText("00:00,0")
        elif recording:
            self.side_area.ensureWidgetVisible(self.run_button)
            set_chip(self.state_chip, "Enregistrement", theme.ERROR)
        elif state == RunRecorder.ARMED:
            set_chip(self.state_chip, "Armé : en attente d'accélération", theme.BRASS)
        else:
            set_chip(self.state_chip, "Prêt", theme.OK)

    def open_big_display(self) -> None:
        if self.big is None:
            self.big = BigDisplay()
            self.big.toggle_run.connect(self.toggle_run)
        self.big.show()
        self.big.raise_()
        self.big.activateWindow()
        self._update_big()

    def _update_big(self) -> None:
        if self.big is None or not self.big.isVisible():
            return
        link, recorder = self.ctx.link, self.ctx.recorder
        if not link.connected:
            state, color = "Non connecté", theme.FAINT
        elif recorder.state == RunRecorder.RECORDING:
            state, color = f"● TIR EN COURS  {self.timer_label.text()}", theme.ERROR
        elif recorder.state == RunRecorder.ARMED:
            state, color = "ARMÉ : gaz à fond quand vous voulez", theme.BRASS
        else:
            state, color = "Prêt", theme.OK
        self.big.update_values(self.live.rpm, self.live.speed_kmh, self.live.power_ch, state, color,
                               self.last_checks if recorder.state != RunRecorder.RECORDING else [],
                               self.engine_sensor_texts())

    def engine_sensor_texts(self) -> tuple[str, str, str]:
        """(température, richesse, couleur de la richesse) en direct ; textes vides sans capteur."""
        stats = self.ctx.link.stats
        temperature = stats.fresh_engine_temp()
        if temperature is not None:
            temp_text = f"{fr_number(temperature, 0)} °C"
        elif stats.engine_temp_status == "ouvert":
            temp_text = "thermocouple débranché"
        else:
            temp_text = ""
        afr_text, color = "", theme.MUTED
        raw = stats.fresh_lambda()
        line = lambda_line(Installation.from_dict(self.ctx.cfg.installation))
        if raw is not None and line is not None:
            afr = float(afr_from_volts(volts_from_sum(raw), line)[0])
            if np.isfinite(afr):
                afr_text = f"{fr_number(afr, 1)} AFR · λ {fr_number(afr / STOICH_AFR, 2)}"
                if self.live.rpm > 4000 and afr > LEAN_DANGER_AFR:
                    color = theme.ERROR
            else:
                afr_text = "hors plage (sonde en chauffe ?)"
        return temp_text, afr_text, color

    def _show_engine_sensors(self) -> None:
        temp_text, afr, color = self.engine_sensor_texts()
        self.temp_row.setVisible(bool(temp_text))
        self.temp_value.setText(temp_text)
        self.afr_row.setVisible(bool(afr))
        self.afr_value.setText(afr)
        style = f"color: {color};"
        if self.afr_value.styleSheet() != style:
            self.afr_value.setStyleSheet(style)

    def readiness_checks(self):
        link = self.ctx.link
        since = None if self._last_run_end is None else time.monotonic() - self._last_run_end
        alerts = [a.issue for a in self.ctx.health.active]
        return readiness(link.connected, link.simulated, alerts, self.live.rpm if link.connected else 0.0, since,
                         self.ctx.cfg, link.stats.fresh_engine_temp() if link.connected else None,
                         self._session_temps)

    def refresh_readiness(self, force: bool = False) -> None:
        """Deux fois par seconde : le compte à rebours du repos n'a pas besoin de plus."""
        now = time.monotonic()
        if not force and now - self._ready_at < 0.5:
            return
        self._ready_at = now
        if self.ctx.recorder.state == RunRecorder.RECORDING or not self.ctx.link.connected:
            self.ready_label.hide()
            return
        checks = self.readiness_checks()
        resting = any(c.key == "rest" and c.level == "warn" for c in checks)
        if self._resting and not resting:
            self.ctx.beep("repos")
        self._resting = resting
        self.last_checks = checks
        colors = {"ok": theme.OK, "info": theme.MUTED, "todo": theme.BRASS, "warn": theme.WARN, "error": theme.ERROR}
        marks = {"ok": "✓", "info": "•", "todo": "○", "warn": "!", "error": "✕"}
        level = overall(checks)
        title = {"ok": "Feu vert pour le tir", "info": "Prêt pour le tir", "todo": "Avant le tir",
                 "warn": "Tir possible, mais...", "error": "Tir déconseillé"}[level]
        lines = [f'<span style="color:{colors[level]};font-weight:600">{title}</span>']
        for check in checks:
            if check.level == "ok" and level != "ok":
                continue  # seulement ce qui reste à voir, sauf quand tout est bon
            lines.append(f'<span style="color:{colors[check.level]}">{marks[check.level]}</span>&nbsp; '
                         f"{html.escape(check.text)}")
        self.ready_label.setText("<br>".join(lines))
        self.ready_label.show()

    def _subtitle_text(self) -> str:
        link = self.ctx.link
        if not link.connected:
            return link.error or "Non connecté"
        if link.simulated:
            return "Simulation · données fictives"
        firmware = link.stats.firmware
        if firmware:
            return f"{link.stats.board_label} connecté  ·  firmware {firmware}"
        return "Connexion : l'UNO redémarre..."

    def tick(self) -> None:
        if self._opening:
            return
        link = self.ctx.link
        count = link.stats.button_presses
        if count != self._button_count:
            self._button_count = count
            if link.connected:
                self.usb_run()
        subtitle = self._subtitle_text()
        if self.subtitle.text() != subtitle:
            self.subtitle.setText(subtitle)
            self.subtitle.setStyleSheet(f"color: {theme.BRASS};" if link.simulated else "")

        if self._reconnect is not None and not link.connected:
            self._try_reconnect()
        message = link.error or link.warning
        if self._reconnect is not None and not link.connected:
            message = (f"Liaison USB perdue : reconnexion automatique à {self._reconnect[0]} en cours. Si elle ne "
                       "revient pas, débranchez et rebranchez le câble USB de l'UNO.")
        if not message and link.connected and firmware_is_outdated(link.stats):
            message = (f"L'UNO contient le firmware {link.stats.firmware}, ce logiciel fournit la version "
                       f"{FIRMWARE_VERSION} : téléversez-la depuis la page Câblage (R3) ou avec Arduino IDE (R4).")
            if ardyno_needs_firmware(link.stats, Installation.from_dict(self.ctx.cfg.installation)):
                message += " Sans elle, la carte ardyno donne un régime et une vitesse faux."
        if self.link_banner.label.text() != message:
            self.link_banner.label.setText(message)
            self.link_banner.setVisible(bool(message))
        if link.error and not link.connected:
            self._connection_lost()

        # La page peut être masquée pendant un tir : l'enregistrement continue, pas l'affichage
        visible = self.isVisible()
        if visible:
            for led in (self.led_b, self.led_r):
                led.decay()
            for gauge in self.gauges:
                gauge.animate()
        if not link.connected:
            return

        stats = link.stats
        if stats.received_b != self._last_counts[0]:
            self.led_b.flash()
        if stats.received_r != self._last_counts[1]:
            self.led_r.flash()
        self._last_counts = (stats.received_b, stats.received_r)

        t_b, t_r = link.store.tail(80)
        now_us = self._now_us()
        if self._ignore_before_us:
            t_b, t_r = t_b[t_b > self._ignore_before_us], t_r[t_r > self._ignore_before_us]
        self.live = live_values(t_b, t_r, now_us, self.ctx.cfg)
        self.gauge_rpm.set_value(self.live.rpm)
        self.gauge_speed.set_value(self.live.speed_kmh)
        self.gauge_power.set_value(self.live.power_ch)
        self.gauge_torque.set_value(self.live.torque_nm)
        self.rate_b.setText(f"{fr_number(pulse_rate(t_b, now_us, 1.5), 0)} Hz")
        self.rate_r.setText(f"{fr_number(pulse_rate(t_r, now_us, 1.5), 1)} Hz")
        air = link.stats.fresh_air()
        self.air_row.setVisible(air is not None)
        if air is not None:
            self.air_value.setText(f"{fr_number(air[0], 1)} °C · {fr_number(air[1], 0)} hPa")
        self._show_engine_sensors()

        recorder = self.ctx.recorder
        event = None if self.ctx.calibrating else recorder.update(self.live, now_us, self.ctx.cfg)
        if event == "start":
            self._begin_recording(now_us)
            self._update_run_controls()
        elif event == "stop":
            self.finish_run()
            self._update_run_controls()
        self.refresh_readiness()
        if recorder.state == RunRecorder.RECORDING:
            elapsed = max((now_us - recorder.start_us) / 1e6, 0.0)
            minutes, seconds = divmod(elapsed, 60.0)
            self.timer_label.setText(f"{int(minutes):02d}:{seconds:04.1f}".replace(".", ","))
        self._update_big()

        now = time.monotonic()
        if now - self._last_history_at >= 0.1:
            self._last_history_at = now
            self._history.append((now_us / 1e6, self.live.rpm, self.live.speed_kmh, self.live.power_ch * 10.0))
            cutoff = now_us / 1e6 - HISTORY_S
            while self._history and self._history[0][0] < cutoff:
                self._history.popleft()
            if not (visible and self.history_card.isVisible()):
                return
            data = np.array(self._history)
            x = data[:, 0] - now_us / 1e6
            self.history_rpm.setData(x, data[:, 1])
            self.history_speed.setData(x, data[:, 2])
            self.history_power.setData(x, data[:, 3])
            view = self.history_plot.getPlotItem().getViewBox()
            view.setXRange(-HISTORY_S, 0, padding=0)
            view.setYRange(0, max(float(data[:, 1].max()) * 1.1, 3000), padding=0)
            self.history_plot.fit_y2_from_zero(max(float(data[:, 2:].max()), 10.0))

    def resizeEvent(self, event) -> None:
        # Sur un petit écran, les cadrans passent avant l'historique
        self.history_card.setVisible(self.height() >= 600)
        super().resizeEvent(event)

    def _connection_lost(self) -> None:
        if self.ctx.recorder.state == RunRecorder.RECORDING:
            self.finish_run()
        if not self.port_combo.isEnabled():
            link = self.ctx.link
            real = not link.simulated
            link.disconnect()
            self._after_link_change()
            device = self.ctx.cfg.last_port
            if real and device:
                now = time.monotonic()
                self._reconnect = (device, now + RECONNECT_FOR_S)
                self._next_try = now + 1.0
                self.ctx.health.note_link_drop(now)
                self.ctx.health_changed.emit()

    def _try_reconnect(self) -> None:
        """Après une coupure (souvent des parasites), le port réapparaît : on s'y reconnecte tout seul."""
        device, until = self._reconnect
        now = time.monotonic()
        if now > until:
            self._reconnect = None
            return
        if now < self._next_try:
            return
        self._next_try = now + RECONNECT_EVERY_S
        if device not in {port.device for port in available_ports()}:
            return
        try:
            self._open_port(device)
        except (serial.SerialException, OSError):
            return
        self._reconnect = None
        self.refresh_ports()
        self._after_link_change()
        self.ctx.toast.emit(f"Liaison avec l'UNO rétablie sur {device}")
