"""Diagnostic : compteurs du firmware, bilan de santé, signaux bruts et terminal série."""
from __future__ import annotations

import time

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout,
                               QWidget)

from ..ardyno import pin_text
from ..diagnostics import AUTOTEST_COMMAND, AUTOTEST_STOP, Health, autotest_verdict, health_report
from ..installation import Installation
from ..processing import pulse_rate
from ..protocol import LinkStats
from . import theme
from .context import AppContext
from .widgets import Plot, PlotCard, StatCard, card, fr_number, page_header

LEVEL_COLORS = {"ok": theme.OK, "info": theme.MUTED, "warn": theme.WARN, "error": theme.ERROR}


class DiagnosticsPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self._log_seen = 0
        self._log_parser = None
        self._test_started: float | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(10)
        header, _, self.subtitle = page_header("Diagnostic", "Pour vérifier la chaîne de mesure avant un tir.")
        self.test_button = QPushButton("Lancer l'autotest")
        self.test_button.clicked.connect(self.toggle_test)
        self.reset_button = QPushButton("Remettre les compteurs à zéro")
        self.reset_button.setProperty("kind", "ghost")
        self.reset_button.clicked.connect(lambda: ctx.link.send("RST"))
        helper = QPushButton("Assistant de dépannage")
        helper.setProperty("kind", "ghost")
        helper.setToolTip("Vérification guidée du montage, et recherche de panne par questions.")
        helper.clicked.connect(lambda: ctx.navigate.emit("troubleshoot"))
        header.addWidget(helper)
        header.addWidget(self.reset_button)
        header.addWidget(self.test_button)
        root.addLayout(header)

        self.counters = QGridLayout()
        self.counters.setSpacing(10)
        self.card_b = StatCard("Étincelles reçues (D2)", theme.RPM)
        self.card_r = StatCard("Impulsions reçues (D3)", theme.SPEED)
        self.card_rejected = StatCard("Fronts rejetés", theme.BRASS)
        self.card_lost = StatCard("Pertes de données", theme.OK)
        self.card_buffer = StatCard("Tampon de l'UNO", theme.TEXT)
        self.card_resets = StatCard("Redémarrages", theme.OK)
        self.counter_cards = (self.card_b, self.card_r, self.card_rejected, self.card_lost,
                              self.card_buffer, self.card_resets)
        self._counter_columns = 0
        self._arrange_counters(6)
        root.addLayout(self.counters)

        middle = QHBoxLayout()
        middle.setSpacing(12)
        root.addLayout(middle, 3)

        health_frame, health_layout = card("Bilan")
        health_frame.setFixedWidth(390)
        self.health = QLabel("")
        self.health.setTextFormat(Qt.TextFormat.RichText)
        self.health.setWordWrap(True)
        self.health.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        health_layout.addWidget(self.health, 1)
        middle.addWidget(health_frame)

        plots = QVBoxLayout()
        plots.setSpacing(12)
        self.plot_b = Plot("", "Période (ms)", theme.RPM)
        self.curve_b = self.plot_b.curve(theme.RPM, 1.4, symbol="o", symbolSize=3, symbolPen=None,
                                         symbolBrush=theme.RPM)
        self.plot_r = Plot("Dernières impulsions", "Période (ms)", theme.SPEED)
        self.curve_r = self.plot_r.curve(theme.SPEED, 1.4, symbol="o", symbolSize=4, symbolPen=None,
                                         symbolBrush=theme.SPEED)
        plot_b = PlotCard("Période entre étincelles (D2)", self.plot_b)
        plot_r = PlotCard("Période du rouleau (D3) : un trou ici est une impulsion perdue", self.plot_r)
        plots.addWidget(plot_b, 1)
        plots.addWidget(plot_r, 1)
        self.pin_labels = [(label, label.text()) for label in (self.card_b.label, self.card_r.label, plot_b.title,
                                                               plot_r.title)]
        ctx.config_changed.connect(self._refresh_pins)
        self._refresh_pins()
        middle.addLayout(plots, 1)

        terminal_frame, terminal_layout = card("Terminal série")
        self.terminal = QPlainTextEdit()
        self.terminal.setReadOnly(True)
        self.terminal.setMaximumBlockCount(500)
        self.terminal.setMinimumHeight(60)
        self.terminal.setStyleSheet(f'background: {theme.BG}; font-family: "Consolas"; font-size: 9.5pt;')
        terminal_layout.addWidget(self.terminal, 1)
        input_row = QHBoxLayout()
        self.command = QLineEdit()
        self.command.setPlaceholderText("PING, GET, RST, SET BB 2000, SET BR 8000, TEST 1000 100")
        self.command.returnPressed.connect(self.send_command)
        send = QPushButton("Envoyer")
        send.clicked.connect(self.send_command)
        input_row.addWidget(self.command, 1)
        input_row.addWidget(send)
        terminal_layout.addLayout(input_row)
        root.addWidget(terminal_frame, 2)

    def _arrange_counters(self, columns: int) -> None:
        if columns == self._counter_columns:
            return
        self._counter_columns = columns
        for index, widget in enumerate(self.counter_cards):
            self.counters.addWidget(widget, index // columns, index % columns)

    def resizeEvent(self, event) -> None:
        # Sur un écran étroit, les compteurs passent sur deux rangées
        self._arrange_counters(3 if self.width() < 1060 else 6)
        super().resizeEvent(event)

    def send_command(self) -> None:
        text = self.command.text().strip().upper()
        if text and self.ctx.link.connected:
            self.ctx.link.send(text)
            self.command.clear()

    @property
    def ardyno(self) -> bool:
        return Installation.from_dict(self.ctx.cfg.installation).ardyno

    def _refresh_pins(self) -> None:
        ardyno = self.ardyno
        for label, text in self.pin_labels:
            label.setText(pin_text(text, ardyno))
        self.test_button.setToolTip(pin_text("Relier D5 à D2 et D6 à D3 avec deux fils : l'UNO se génère alors un "
                                             "signal de 6000 tr/min et de 10 Hz.", ardyno))

    @property
    def autotest_running(self) -> bool:
        return self._test_started is not None

    def toggle_test(self) -> None:
        link = self.ctx.link
        if not link.connected:
            return
        self._test_started = None if self._test_started is not None else time.monotonic()
        running = self._test_started is not None
        link.send(AUTOTEST_COMMAND if running else AUTOTEST_STOP)
        self.test_button.setText("Arrêter l'autotest" if running else "Lancer l'autotest")

    def tick(self) -> None:
        link = self.ctx.link
        stats: LinkStats = link.stats if link.connected else LinkStats()
        self.test_button.setEnabled(link.connected)
        self.reset_button.setEnabled(link.connected)
        if not link.connected and self._test_started is not None:
            self._test_started = None
            self.test_button.setText("Lancer l'autotest")

        t_b, t_r = link.store.tail(240) if link.connected else (np.zeros(0), np.zeros(0))
        now = link.store.latest_us
        rate_b = pulse_rate(t_b, now)
        rate_r = pulse_rate(t_r, now)
        self.card_b.set(f"{stats.received_b:,}".replace(",", " "), f"{fr_number(rate_b, 0)} Hz")
        self.card_r.set(f"{stats.received_r:,}".replace(",", " "), f"{fr_number(rate_r, 1)} Hz")
        self.card_rejected.set(f"{stats.rejected_b + stats.rejected_r:,}".replace(",", " "),
                               f"Bougie : {stats.rejected_b}  ·  Rouleau : {stats.rejected_r}")
        lost = stats.lost_buffer + stats.lost_link
        self.card_lost.set(str(lost), f"Tampon : {stats.lost_buffer}  ·  USB : {stats.lost_link}",
                           theme.ERROR if lost else theme.OK)
        self.card_buffer.set(f"{stats.max_buffer} / 255", "remplissage maximal")
        self.card_resets.set(str(stats.resets), f"{stats.corrupted} lignes illisibles",
                             theme.ERROR if stats.resets else theme.OK)

        if link.connected:
            testing = self._test_started is not None
            items = health_report(stats, rate_b, rate_r, self.ctx.cfg, check_signals=not testing)
            if testing:
                if time.monotonic() - self._test_started < 2.5:
                    verdict = [Health("warn", "Autotest en cours...", pin_text("D5 doit être relié à D2, et D6 à D3.", self.ardyno))]
                else:
                    verdict = autotest_verdict(rate_b, rate_r, self.ardyno)
                items = verdict + items
            # La surveillance du montage voit ce qu'un instantané ne voit pas (parasites, redémarrages...)
            alerts = [Health(a.issue.level, "Montage : " + a.issue.title, a.issue.detail)
                      for a in self.ctx.health.active]
            items = alerts + items
            lines = []
            for item in items:
                color = LEVEL_COLORS[item.level]
                line = f'<span style="color:{color}">●</span> &nbsp;{item.title}'
                if item.detail:
                    line += f'<br><span style="color:{theme.MUTED};font-size:9pt">&nbsp;&nbsp;&nbsp;&nbsp;{item.detail}</span>'
                lines.append(line)
            self.health.setText("<br>".join(lines))
        else:
            self.health.setText(f'<span style="color:{theme.MUTED}">Connectez l\'UNO depuis le tableau de bord.</span>')

        self._draw_periods(self.plot_b, self.curve_b, t_b)
        self._draw_periods(self.plot_r, self.curve_r, t_r)
        self._update_terminal()

    @staticmethod
    def _draw_periods(plot: Plot, curve, times: np.ndarray) -> None:
        if len(times) < 2:
            curve.setData([], [])
            return
        periods = np.diff(times) / 1000.0
        curve.setData(np.arange(len(periods)) - len(periods), periods)
        # L'axe part de zéro : la gigue de 4 µs de micros() ne doit pas ressembler à un défaut
        plot.getPlotItem().getViewBox().setYRange(0, float(periods.max()) * 1.1, padding=0)

    def _update_terminal(self) -> None:
        parser = self.ctx.link.parser
        if parser is not self._log_parser:
            self._log_parser = parser
            self._log_seen = 0
        lines, self._log_seen = parser.log_since(self._log_seen)
        for line in lines:
            self.terminal.appendPlainText(line)
