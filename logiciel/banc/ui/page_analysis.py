"""Analyse d'un tir : 2 graphiques, 4 graphiques, anomalies et données."""
from __future__ import annotations

import html
import logging
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QMenu,
                               QMessageBox, QPushButton, QScrollArea, QSlider, QStackedWidget, QTableWidget,
                               QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

from ..config import Config, desktop_dir
from ..engine_sensors import LEAN_DANGER_AFR, RICH_AFR, afr_text, richness
from ..processing import change_zone
from ..setup_sheet import setup_summary
from ..report import export_images, export_pdf
from ..storage import (CSV_HEADER, crop_run, bench_changed, current_bench, export_xlsx, load_run, save_to_library,
                       table_rows, write_csv)
from ..health import run_issues
from ..installation import Installation, causes_for
from ..tuning import ADVICE_LEVELS, TRANSMISSIONS, Advice, analyse_tuning, richness_note
from . import theme
from .context import AppContext
from .setup_dialog import SetupDialog
from .time_plots import TimePlots, TimeSeries, corrected_bands
from .widgets import Banner, Plot, PlotCard, StatCard, card, chip, fr_number, page_header

SEVERITY = {"error": ("Erreur", theme.ERROR), "warn": ("Attention", theme.WARN), "info": ("Info", theme.MUTED)}
QUALITY_COLORS = {"Bonne": theme.OK, "Moyenne": theme.WARN, "Faible": theme.ERROR}
ADVICE_COLORS = {"ok": theme.OK, "piste": theme.WARN, "attention": theme.ERROR, "info": theme.MUTED}
ADVICE_TAB = 4
RICHNESS_TAB = 5


def _span(color: str, text: str) -> str:
    return f'<span style="color:{color}">{text}</span>'


class RunPicker(QComboBox):
    """Menu des tirs enregistrés. La molette n'y fait rien : elle ouvrirait un autre tir par mégarde."""

    def wheelEvent(self, event) -> None:
        event.ignore()


class AnalysisPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self._anomaly_lines: list[tuple[pg.PlotWidget, pg.InfiniteLine]] = []
        self._corrected_bands: list[pg.LinearRegionItem] = []
        self._loading = False
        self._table_filled = False
        self._advice_filled = False

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(10)

        header, self.title_label, self.subtitle = page_header("Analyse du tir", "Aucun tir ouvert")
        self.sim_chip = chip("SIMULATION", theme.BRASS)
        self.sim_chip.hide()
        header.addWidget(self.sim_chip)
        self.roller_chip = chip("Rouleau non confirmé", theme.WARN)
        self.roller_chip.setToolTip("Calculé avec des dimensions de rouleau non vérifiées : "
                                    "les valeurs absolues restent indicatives.")
        self.roller_chip.hide()
        header.addWidget(self.roller_chip)
        self.run_picker = RunPicker()
        self.run_picker.setPlaceholderText("Ouvrir un tir...")
        self.run_picker.setToolTip("Ouvrir un tir enregistré. Les favoris sont en tête de liste.")
        self.run_picker.setFixedWidth(250)
        self.run_picker.setMaxVisibleItems(20)
        self.run_picker.view().setMinimumWidth(420)
        self.run_picker.activated.connect(self._pick_run)
        header.addWidget(self.run_picker)
        self.favorite_button = QPushButton("☆")
        self.favorite_button.setFixedWidth(42)
        self.favorite_button.clicked.connect(self.toggle_favorite)
        header.addWidget(self.favorite_button)
        open_button = QPushButton("Relire un fichier...")
        open_button.setToolTip("Ouvrir un CSV ou un classeur Excel enregistré par le banc.")
        open_button.clicked.connect(self.open_file)
        header.addWidget(open_button)
        self.export_button = QPushButton("Exporter")
        self.export_button.setProperty("kind", "primary")
        menu = QMenu(self)
        menu.addAction("Classeur Excel (.xlsx)", self.export_excel)
        menu.addAction("Rapport PDF", self.export_report)
        menu.addAction("Fichier CSV", self.export_csv)
        menu.addAction("Images des graphiques (.png)", self.export_png)
        self.export_button.setMenu(menu)
        header.addWidget(self.export_button)
        root.addLayout(header)

        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        empty = QWidget()
        empty_layout = QVBoxLayout(empty)
        empty_layout.addStretch(1)
        message = QLabel("Aucun tir à afficher.\nLancez un tir depuis le tableau de bord, ouvrez-en un "
                         "depuis l'historique, ou relisez un fichier.")
        message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        message.setObjectName("Muted")
        empty_layout.addWidget(message)
        empty_layout.addStretch(1)
        self.stack.addWidget(empty)

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.stack.addWidget(content)

        self.recompute_banner = Banner("Ce tir a été calculé avec d'autres réglages du banc que les réglages actuels.",
                                       "Recalculer avec les réglages actuels")
        self.recompute_banner.clicked.connect(self.recompute_with_current)
        self.recompute_banner.hide()
        layout.addWidget(self.recompute_banner)

        cards = QHBoxLayout()
        cards.setSpacing(10)
        self.card_power = StatCard("Puissance max", theme.POWER)
        self.card_torque = StatCard("Couple moteur max", theme.TORQUE)
        self.card_speed = StatCard("Vitesse max", theme.SPEED)
        self.card_rpm = StatCard("Régime max", theme.RPM)
        self.card_quality = StatCard("Qualité de la mesure", theme.OK)
        for widget in (self.card_power, self.card_torque, self.card_speed, self.card_rpm, self.card_quality):
            cards.addWidget(widget, 1)
        layout.addLayout(cards)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setUsesScrollButtons(False)
        self.tabs.tabBar().setExpanding(False)
        layout.addWidget(self.tabs, 1)
        self.tabs.addTab(self._build_two_graphs(), "2 graphiques")
        self.tabs.addTab(self._build_four_graphs(), "4 graphiques")
        self.tabs.addTab(self._build_anomalies(), "Anomalies")
        self.tabs.addTab(self._build_data(), "Données")
        self.tabs.addTab(self._build_advice(), "Conseils de réglage")
        self.tabs.addTab(self._build_richness(), "Richesse")
        self.tabs.currentChanged.connect(self._tab_changed)

        corner = QWidget()
        corner_layout = QHBoxLayout(corner)
        corner_layout.setContentsMargins(0, 0, 0, 4)
        corner_layout.setSpacing(8)
        self.raw_check = QCheckBox("Points bruts")
        self.raw_check.setToolTip("Superposer les mesures avant lissage.")
        self.raw_check.toggled.connect(self._toggle_raw)
        corner_layout.addWidget(self.raw_check)
        corner_layout.addSpacing(10)
        corner_layout.addWidget(QLabel("Lissage"))
        self.smooth_slider = QSlider(Qt.Orientation.Horizontal)
        self.smooth_slider.setRange(1, 30)
        self.smooth_slider.setFixedWidth(140)
        self.smooth_slider.setToolTip("Plus la fenêtre est longue, plus les courbes sont calmes, "
                                      "mais plus les variations rapides sont gommées.")
        self.smooth_slider.valueChanged.connect(self._smoothing_moved)
        corner_layout.addWidget(self.smooth_slider)
        self.smooth_value = QLabel("0,50 s")
        self.smooth_value.setObjectName("Readout")
        self.smooth_value.setFixedWidth(48)
        corner_layout.addWidget(self.smooth_value)
        self.tabs.setCornerWidget(corner)
        layout.addWidget(self._build_tools())

        self._smooth_timer = QTimer(self)
        self._smooth_timer.setSingleShot(True)
        self._smooth_timer.setInterval(180)
        self._smooth_timer.timeout.connect(self._apply_smoothing)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(600)
        self._save_timer.timeout.connect(self._save_run)

        ctx.run_opened.connect(self._smooth_timer.stop)
        ctx.run_opened.connect(self._save_timer.stop)
        ctx.run_opened.connect(self.show_current)
        ctx.config_changed.connect(self._update_recompute_banner)
        ctx.library_changed.connect(self._fill_picker)
        ctx.run_opened.connect(self._fill_picker)
        self._fill_picker()

    # --- Construction des onglets ---------------------------------------------

    def _build_two_graphs(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(10)

        self.time_plot = Plot("Temps (s)", "Régime (tr/min)", theme.RPM, "Vitesse (km/h)", theme.SPEED)
        self.curve_rpm = self.time_plot.curve(theme.RPM)
        self.curve_speed = self.time_plot.curve(theme.SPEED, second=True)
        self.raw_rpm_points = pg.ScatterPlotItem(size=2.5, pen=None, brush=theme.qcolor(theme.RPM, 90))
        self.raw_speed_points = pg.ScatterPlotItem(size=4, pen=None, brush=theme.qcolor(theme.SPEED, 150))
        self.time_plot.getPlotItem().addItem(self.raw_rpm_points)
        self.time_plot.view2.addItem(self.raw_speed_points)
        self.raw_rpm_points.hide()
        self.raw_speed_points.hide()
        self.zone_region = pg.LinearRegionItem(brush=theme.qcolor(theme.BRASS, 26), hoverBrush=theme.qcolor(theme.BRASS, 46),
                                               pen=pg.mkPen(theme.BRASS, width=1.5),
                                               hoverPen=pg.mkPen(theme.BRASS, width=2.5))
        self.zone_region.setZValue(-5)
        self.zone_region.setToolTip("Zone de tir : faites glisser ses bords pour choisir la phase analysée.")
        for edge in self.zone_region.lines:
            edge.setPen(pg.mkPen(theme.BRASS, width=1.5))
            edge.setHoverPen(pg.mkPen(theme.BRASS, width=3))
        self.time_plot.getPlotItem().addItem(self.zone_region)
        self.zone_region.sigRegionChangeFinished.connect(self._zone_moved)
        self.time_plot.hovered.connect(self._hover_time)
        self.time_card = PlotCard("Régime et vitesse en fonction du temps", self.time_plot)
        layout.addWidget(self.time_card, 1)

        self.curve_plot = Plot("Régime moteur (tr/min)", "Couple moteur (N·m)", theme.TORQUE, "Puissance (ch)", theme.POWER)
        self.curve_torque = self.curve_plot.curve(theme.TORQUE, 2.4)
        self.curve_power = self.curve_plot.curve(theme.POWER, 2.4, second=True)
        self.peak_torque_point = pg.ScatterPlotItem(size=9, pen=pg.mkPen(theme.PANEL, width=1.5), brush=theme.TORQUE)
        self.peak_power_point = pg.ScatterPlotItem(size=9, pen=pg.mkPen(theme.PANEL, width=1.5), brush=theme.POWER)
        self.curve_plot.getPlotItem().addItem(self.peak_torque_point)
        self.curve_plot.view2.addItem(self.peak_power_point)
        self.curve_plot.hovered.connect(self._hover_curve)
        self.curve_card = PlotCard("Couple et puissance en fonction du régime moteur", self.curve_plot)
        layout.addWidget(self.curve_card, 1)
        return page

    def _build_tools(self) -> QWidget:
        """Zoom et découpe, sous les 2 graphiques comme sous les 4 graphiques."""
        self.tools = QWidget()
        tools = QHBoxLayout(self.tools)
        tools.setContentsMargins(0, 0, 0, 0)
        tools.addWidget(QLabel("Molette pour zoomer · double-clic pour réinitialiser"))
        tools.addStretch()
        self.zoom = QPushButton("Zoom sur la zone")
        self.zoom.clicked.connect(self._zoom_on_zone)
        self.crop = QPushButton("Garder la zone en copie")
        self.crop.setToolTip("Déplacez les deux bords de la zone dorée puis conservez les impulsions sélectionnées.")
        self.crop.clicked.connect(self.crop_selected)
        self.overlay = QPushButton("Superposer…")
        for button in (self.zoom, self.crop, self.overlay):
            tools.addWidget(button)
        return self.tools

    def _build_four_graphs(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        frame, frame_layout = card()
        frame_layout.setSpacing(2)
        header = QHBoxLayout()
        title = QLabel("Performances en fonction du temps")
        title.setObjectName("CardTitle")
        self.four_readout = QLabel("Les lignes rouges signalent les anomalies détectées.")
        self.four_readout.setObjectName("Readout")
        self.four_readout.setTextFormat(Qt.TextFormat.RichText)
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.four_readout)
        frame_layout.addLayout(header)

        self.four = TimePlots(zone_tip="Zone de tir : faites glisser ses bords pour choisir la phase analysée.")
        self.four.hovered.connect(self._hover_four)
        # Passe par la zone des 2 graphiques, qui recalcule le tir
        self.four.zone_changed.connect(lambda low, high: self.zone_region.setRegion((low, high)))
        self.four_plots = self.four.plots
        frame_layout.addWidget(self.four, 1)
        layout.addWidget(frame, 1)
        return page

    def _build_richness(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        frame, frame_layout = card()
        self.richness_label = QLabel("")
        self.richness_label.setTextFormat(Qt.TextFormat.RichText)
        self.richness_label.setWordWrap(True)
        frame_layout.addWidget(self.richness_label)
        self.richness_plot = Plot("Régime moteur (tr/min)", "Richesse (AFR)", theme.BRASS)
        self.richness_time_plot = Plot("Temps (s)", "AFR", theme.BRASS)
        for plot in (self.richness_plot, self.richness_time_plot):
            item = plot.getPlotItem()
            band = pg.LinearRegionItem((12.5, 13.3), orientation="horizontal", movable=False,
                                       brush=pg.mkBrush(46, 139, 87, 45), pen=pg.mkPen(None))
            item.addItem(band, ignoreBounds=True)
            for value, color in ((LEAN_DANGER_AFR, theme.ERROR), (RICH_AFR, theme.WARN)):
                item.addItem(pg.InfiniteLine(value, angle=0, movable=False,
                                             pen=pg.mkPen(color, width=1, style=Qt.PenStyle.DashLine)),
                             ignoreBounds=True)
        self.richness_points = pg.ScatterPlotItem(size=4, pen=pg.mkPen(None), brush=pg.mkBrush(theme.FAINT))
        self.richness_plot.getPlotItem().addItem(self.richness_points)
        self.richness_curve = self.richness_plot.curve(theme.BRASS, 2.4)
        self.richness_time_curve = self.richness_time_plot.curve(theme.BRASS, 1.4)
        self.richness_zone = pg.LinearRegionItem((0, 0), movable=False, brush=pg.mkBrush(255, 255, 255, 14),
                                                 pen=pg.mkPen(None))
        self.richness_time_plot.getPlotItem().addItem(self.richness_zone, ignoreBounds=True)
        frame_layout.addWidget(self.richness_plot, 3)
        frame_layout.addWidget(self.richness_time_plot, 2)
        legend = QLabel("Bande verte : 12,5 à 13,3 AFR, la cible d'un deux-temps à pleine charge. Tirets rouges : "
                        "trop pauvre (risque de serrage). Tirets orange : trop riche. Zone claire : zone de mesure.")
        legend.setObjectName("Faint")
        legend.setWordWrap(True)
        frame_layout.addWidget(legend)
        layout.addWidget(frame, 1)
        return page

    def _draw_richness(self) -> None:
        r = self.ctx.result
        has = bool(len(r.lambda_t))
        self.tabs.setTabVisible(RICHNESS_TAB, has)
        if not has:
            return
        rich = richness(r)
        valid = np.isfinite(r.lambda_afr)
        self.richness_time_curve.setData(r.lambda_t[valid], r.lambda_afr[valid])
        self.richness_zone.setRegion(r.zone)
        in_zone = valid & (r.lambda_t >= r.zone[0]) & (r.lambda_t <= r.zone[1])
        xs = r.speed_kmh if r.curve_is_speed else r.rpm
        if in_zone.any() and len(r.t):
            self.richness_points.setData(np.interp(r.lambda_t[in_zone], r.t, xs), r.lambda_afr[in_zone])
        else:
            self.richness_points.setData([], [])
        self.richness_curve.setData(rich.x, rich.afr)
        self.richness_plot.getPlotItem().setLabel(
            "bottom", "Vitesse (km/h)" if r.curve_is_speed else "Régime moteur (tr/min)", color=theme.MUTED)
        for plot in (self.richness_plot, self.richness_time_plot):
            plot.getPlotItem().getViewBox().setYRange(10.0, 17.0, padding=0)
        if rich.samples < 5:
            text = ("<b>Pas assez de mesures valables en zone de mesure.</b> Contrôleur en chauffe, sortie hors de sa "
                    "droite ou fil de A0 débranché ?")
        else:
            unit = "km/h" if rich.x_is_speed else "tr/min"
            color = theme.ERROR if rich.leanest > LEAN_DANGER_AFR else theme.WARN if rich.richest < RICH_AFR else theme.OK
            text = (f'<span style="color:{color}"><b>{html.escape(afr_text(rich.zone_afr))}</b></span> en moyenne '
                    f"pendant la zone de mesure · le plus pauvre {html.escape(afr_text(rich.leanest))} vers "
                    f"{fr_number(rich.leanest_x, 0)} {unit} · le plus riche {fr_number(rich.richest, 1)} AFR")
        if rich.invalid:
            text += f"<br>{rich.invalid} mesure(s) hors de la droite du contrôleur écartée(s)."
        self.richness_label.setText(text)

    def _build_anomalies(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(10)
        self.quality_text = QLabel("")
        self.quality_text.setWordWrap(True)
        self.quality_text.setTextFormat(Qt.TextFormat.RichText)
        quality_frame, quality_layout = card("Bilan de la mesure")
        quality_layout.addWidget(self.quality_text)
        layout.addWidget(quality_frame)
        self.anomaly_table = QTableWidget(0, 3)
        self.anomaly_table.setHorizontalHeaderLabels(["Temps", "Niveau", "Description"])
        self.anomaly_table.verticalHeader().hide()
        self.anomaly_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.anomaly_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.anomaly_table.setShowGrid(False)
        header = self.anomaly_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.anomaly_table.cellDoubleClicked.connect(self._jump_to_anomaly)
        layout.addWidget(self.anomaly_table, 1)
        return page

    def _build_data(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        self.data_table = QTableWidget(0, len(CSV_HEADER))
        self.data_table.setHorizontalHeaderLabels(CSV_HEADER)
        self.data_table.verticalHeader().hide()
        self.data_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.data_table.setAlternatingRowColors(True)
        self.data_table.setShowGrid(False)
        self.data_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.data_table)
        return page

    def _build_advice(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(8)
        top = QHBoxLayout()
        self.setup_text = QLabel("")
        self.setup_text.setWordWrap(True)
        self.setup_text.setTextFormat(Qt.TextFormat.RichText)
        top.addWidget(self.setup_text, 1)
        self.setup_button = QPushButton("Modifier la fiche...")
        self.setup_button.setProperty("kind", "ghost")
        self.setup_button.clicked.connect(self.edit_setup)
        top.addWidget(self.setup_button)
        layout.addLayout(top)
        self.transmission_text = QLabel("")
        self.transmission_text.setObjectName("Muted")
        self.transmission_text.setWordWrap(True)
        layout.addWidget(self.transmission_text)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        holder = QWidget()
        self.advice_layout = QVBoxLayout(holder)
        self.advice_layout.setContentsMargins(0, 0, 6, 0)
        self.advice_layout.setSpacing(8)
        self.advice_layout.addStretch(1)
        area.setWidget(holder)
        layout.addWidget(area, 1)
        return page

    # --- Affichage ------------------------------------------------------------

    def _run_config(self) -> Config:
        run = self.ctx.run
        if not (run and run.config):
            return self.ctx.cfg
        cfg = Config.from_dict(run.config)
        # La transmission décrit la mobylette, pas le calcul : celle des réglages actuels vaut pour tous les tirs
        cfg.transmission = self.ctx.cfg.transmission
        return cfg

    def show_current(self) -> None:
        ctx = self.ctx
        result = ctx.result
        if result is None:
            self.stack.setCurrentIndex(0)
            return
        self.stack.setCurrentIndex(1)
        run = ctx.run
        self.title_label.setText(ctx.source_name)
        if run:
            subtitle = f"{run.date}"
            if run.notes:
                subtitle += f"  ·  {run.notes}"
            used = run.config or {}
            if used.get("atmos_source") == "capteur":
                subtitle += (f"  ·  air {fr_number(used['atmos_temp_c'], 1)} °C, "
                             f"{fr_number(used['atmos_pressure_hpa'], 0)} hPa")
            temps = [value for value in run.engine_temp if value is not None]
            if temps:
                subtitle += f"  ·  moteur {' → '.join(f'{fr_number(v, 0)}' for v in temps)} °C"
        else:
            subtitle = "Fichier relu : seules les colonnes traitées sont disponibles"
        self.subtitle.setText(subtitle)
        self.sim_chip.setVisible(bool(run and run.simulated))
        self.roller_chip.setVisible(bool(result.has_raw and not self._run_config().roller_confirmed))

        self._loading = True
        cfg = self._run_config()
        self.smooth_slider.setValue(int(round(cfg.smoothing_s * 10)))
        self.smooth_value.setText(f"{fr_number(cfg.smoothing_s, 2)} s")
        self.smooth_slider.setEnabled(result.has_raw)
        self.crop.setEnabled(bool(run and run.path and result.has_raw))
        self.zoom.setEnabled(result.has_raw)
        self.overlay.setEnabled(bool(run and run.path))
        self.raw_check.setEnabled(result.has_raw)
        self._loading = False

        self._table_filled = False
        self._advice_filled = False
        self._draw_time_series()
        self._draw_curve()
        self._draw_cards()
        self._draw_anomalies()
        self._draw_richness()
        if self.tabs.currentIndex() == 3:
            self._fill_data()
        if self.tabs.currentIndex() == ADVICE_TAB:
            self._fill_advice()
        self._update_recompute_banner()

    def _draw_time_series(self) -> None:
        r = self.ctx.result
        self.curve_rpm.setData(r.t, r.rpm)
        self.curve_speed.setData(r.t, r.speed_kmh)
        self.raw_rpm_points.setData(r.raw_rpm_t, np.clip(r.raw_rpm, 0, 20000))
        self.raw_speed_points.setData(r.raw_speed_t, r.raw_speed)
        self.zone_region.blockSignals(True)
        self.zone_region.setBounds((float(r.t[0]), float(r.t[-1])))
        self.zone_region.setRegion(r.zone)
        self.zone_region.blockSignals(False)
        self.time_plot.getPlotItem().getViewBox().setXRange(float(r.t[0]), float(r.t[-1]), padding=0.01)
        self.time_plot.getPlotItem().getViewBox().setYRange(0, max(float(r.rpm.max()) * 1.08, 1000), padding=0)
        self.time_plot.fit_y2_from_zero(max(float(r.speed_kmh.max()), 1.0))

        for band in self._corrected_bands:
            self.time_plot.getPlotItem().removeItem(band)
        self._corrected_bands = corrected_bands(self.time_plot, r)
        legend = _span(theme.CORRECTED, "Zone violette : vitesse déduite du régime") if r.corrected else ""
        self.time_card.readout.setText(legend)
        self.four_readout.setText("Les lignes rouges signalent les anomalies détectées."
                                  + (f" &nbsp; {legend}" if legend else ""))

        self.four.set_runs([TimeSeries(r)])
        self.four.set_zone(r.zone)

        for plot, line in self._anomaly_lines:
            plot.getPlotItem().removeItem(line)
        self._anomaly_lines.clear()
        marks = [a.t for a in r.anomalies if a.severity != "info" and a.t > 0][:60]
        for t_value in marks:
            for plot in self.four_plots:
                line = pg.InfiniteLine(pos=t_value, angle=90, pen=pg.mkPen(theme.qcolor(theme.ERROR, 130), width=1))
                plot.getPlotItem().addItem(line, ignoreBounds=True)
                self._anomaly_lines.append((plot, line))

    def _draw_curve(self) -> None:
        r = self.ctx.result
        self.curve_torque.setData(r.curve_x, r.curve_torque)
        self.curve_power.setData(r.curve_x, r.curve_power)
        is_speed = r.curve_is_speed
        self.curve_plot.getPlotItem().setLabel("bottom", "Vitesse (km/h)" if is_speed else "Régime moteur (tr/min)",
                                               color=theme.MUTED)
        self.curve_card.findChild(QLabel, "CardTitle").setText(
            "Puissance en fonction de la vitesse (pas de signal bougie)" if is_speed
            else "Couple et puissance en fonction du régime moteur")
        if len(r.curve_x):
            self.peak_torque_point.setData([r.peak_torque_x], [r.peak_torque])
            self.peak_power_point.setData([r.peak_power_x], [r.peak_power])
            view = self.curve_plot.getPlotItem().getViewBox()
            view.setXRange(float(r.curve_x.min()), float(r.curve_x.max()), padding=0.02)
            view.setYRange(0, max(float(r.curve_torque.max()) * 1.15, 0.1), padding=0)
            self.curve_plot.fit_y2_from_zero(max(float(r.curve_power.max()) * 1.07, 0.1))
        else:
            self.peak_torque_point.setData([], [])
            self.peak_power_point.setData([], [])

    def _draw_cards(self) -> None:
        r = self.ctx.result
        unit = "km/h" if r.curve_is_speed else "tr/min"
        self.card_power.set(f"{fr_number(r.peak_power, 2)} ch", f"à {fr_number(r.peak_power_x, 0)} {unit}")
        self.card_torque.set(f"{fr_number(r.peak_torque, 2)} N·m", f"à {fr_number(r.peak_torque_x, 0)} {unit}")
        self.card_speed.set(f"{fr_number(r.max_speed, 1)} km/h", f"zone {fr_number(r.zone[0], 1)} à {fr_number(r.zone[1], 1)} s")
        self.card_rpm.set(f"{fr_number(r.max_rpm, 0)} tr/min", f"{r.pulses_b} étincelles, {r.pulses_r} impulsions rouleau")
        color = QUALITY_COLORS.get(r.quality_label, theme.MUTED)
        sub = f"{r.quality} / 100" if r.has_raw else "fichier relu"
        self.card_quality.set(r.quality_label, sub, color)

    def _draw_anomalies(self) -> None:
        r = self.ctx.result
        table = self.anomaly_table
        table.setRowCount(len(r.anomalies))
        for row, anomaly in enumerate(r.anomalies):
            label, color = SEVERITY[anomaly.severity]
            time_item = QTableWidgetItem(f"{fr_number(anomaly.t, 2)} s")
            time_item.setData(Qt.ItemDataRole.UserRole, anomaly.t)
            level_item = QTableWidgetItem(label)
            level_item.setForeground(theme.qcolor(color))
            table.setItem(row, 0, time_item)
            table.setItem(row, 1, level_item)
            table.setItem(row, 2, QTableWidgetItem(anomaly.message))
        count = len(r.anomalies)
        self.tabs.setTabText(2, f"Anomalies ({count})" if count else "Anomalies")

        lines = []
        if r.has_raw:
            lines.append(f"<b>Rouleau :</b> {r.pulses_r} impulsions reçues, {r.inserted} manquée(s) reconstituée(s), "
                         f"{r.removed} parasite(s) supprimée(s), {r.pulses_in_zone} dans la zone de tir.")
            lines.append(f"<b>Allumage :</b> {r.pulses_b} étincelles, {r.misfires} raté(s) corrigé(s).")
            lines.append(f"<b>Écart à la courbe lissée :</b> {fr_number(r.residual_pct, 2)} %.")
            if r.corrected:
                total = sum(zone.end - zone.start for zone in r.corrected)
                lines.append(f"<b>Vitesse corrigée par le régime :</b> {len(r.corrected)} zone(s), "
                             f"{fr_number(total, 2)} s en tout, en violet sur les graphiques.")
            if r.loss_torque:
                lines.append(f"<b>Pertes estimées en roue libre :</b> {fr_number(r.loss_torque[0], 2)} N·m + "
                             f"{fr_number(r.loss_torque[1], 4)} N·m par rad/s au rouleau.")
        reasons = "".join(f"<br>• {reason}" for reason in r.quality_reasons)
        if reasons:
            lines.append(f"<b>Ce qui limite la qualité :</b>{reasons}")
        elif r.has_raw:
            lines.append(f'<span style="color:{theme.OK}">Rien de particulier à signaler sur cette mesure.</span>')
        self.quality_text.setText("<br>".join(lines))

    def _fill_data(self) -> None:
        if self._table_filled or self.ctx.result is None:
            return
        rows = table_rows(self.ctx.result)
        self.data_table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            for j, value in enumerate(row):
                item = QTableWidgetItem(str(value))
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.data_table.setItem(i, j, item)
        self._table_filled = True

    # --- Interactions ---------------------------------------------------------

    def _tab_changed(self, index: int) -> None:
        self.tools.setVisible(index <= 1)
        if index == 3:
            self._fill_data()
        elif index == ADVICE_TAB and not self._advice_filled:
            self._fill_advice()

    def _fill_advice(self) -> None:
        """Pistes de réglage du tir affiché, recalculées si la zone de tir change."""
        result, run = self.ctx.result, self.ctx.run
        if result is None:
            return
        if run is not None:
            self.setup_text.setText(f"<b>Fiche réglage :</b> {html.escape(setup_summary(run.setup))}")
        else:
            self.setup_text.setText("<b>Fiche réglage :</b> inconnue pour un fichier relu")
        self.setup_button.setEnabled(run is not None and run.path is not None)
        report = analyse_tuning(result, self._run_config())
        name = TRANSMISSIONS.get(report.transmission, report.transmission).lower()
        self.transmission_text.setText(
            f"Transmission : {name}{' (détectée)' if report.detected else ''}. {richness_note(result)}, puis à "
            "confirmer par la page Comparaison.")
        while self.advice_layout.count() > 1:
            item = self.advice_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                # Masquée et détachée tout de suite : deleteLater seul la laisserait affichée un instant
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        for index, advice in enumerate(self._montage_advice() + report.advice):
            frame, frame_layout = card()
            head = QHBoxLayout()
            head.addWidget(chip(ADVICE_LEVELS[advice.level], ADVICE_COLORS[advice.level]))
            topic = QLabel(advice.topic)
            topic.setObjectName("Faint")
            head.addWidget(topic)
            title = QLabel(f"<b>{advice.title}</b>")
            head.addWidget(title, 1)
            frame_layout.addLayout(head)
            detail = QLabel(advice.detail)
            detail.setWordWrap(True)
            frame_layout.addWidget(detail)
            self.advice_layout.insertWidget(index, frame)
        self._advice_filled = True

    def _montage_advice(self) -> list[Advice]:
        """Ce que les impulsions brutes du tir disent du montage, avant tout conseil de réglage."""
        run = self.ctx.run
        if run is None or not run.t_r_us:
            return []
        cfg = self._run_config()
        inst = Installation.from_dict(self.ctx.cfg.installation)
        advice = []
        for issue in run_issues(run.t_b_us, run.t_r_us, cfg, len(run.resets_us), run.link_lost):
            detail = issue.detail
            causes = causes_for(issue.problem, inst, cfg)[:2] if issue.problem else []
            if causes:
                detail += " Cause la plus probable d'après votre plan de montage : " + causes[0].text
                detail += " (détail et autres causes : page Dépannage)."
            advice.append(Advice("Montage", "attention" if issue.level == "error" else "piste", issue.title, detail))
        return advice

    def edit_setup(self) -> None:
        run = self.ctx.run
        if run is None or run.path is None:
            return
        dialog = SetupDialog(run.setup, self, f"Fiche du tir {run.name.replace('tir_dyno_', '')}")
        if dialog.exec():
            run.setup = dialog.setup()
            self._save_run()
            self._fill_advice()

    def _toggle_raw(self, shown: bool) -> None:
        self.raw_rpm_points.setVisible(shown)
        self.raw_speed_points.setVisible(shown)
        self.four.set_raw_visible(shown)

    def _zoom_on_zone(self) -> None:
        low, high = self.zone_region.getRegion()
        self.time_plot.setXRange(low, high, padding=0.02)
        self.four.zoom(low, high)

    def _fill_picker(self) -> None:
        """Les tirs enregistrés, favoris d'abord, puis du plus récent au plus ancien."""
        runs = self.ctx.library_runs()
        favorites = [run for run in runs if run.favorite]
        others = [run for run in runs if not run.favorite]
        picker = self.run_picker
        picker.blockSignals(True)
        picker.clear()
        for run in favorites + others:
            if favorites and others and run is others[0]:
                picker.insertSeparator(picker.count())
            text = f"{'★ ' if run.favorite else ''}{run.name.replace('tir_dyno_', '')}"
            text += f"  ·  {fr_number(run.summary.get('peak_power', 0), 2)} ch"
            if run.simulated:
                text += "  (simulé)"
            if run.notes:
                text += f"  ·  {run.notes[:30]}"
            picker.addItem(text, str(run.path))
            picker.setItemData(picker.count() - 1, f"{run.date}  {run.notes}".strip(), Qt.ItemDataRole.ToolTipRole)
        current = self.ctx.run
        saved = current is not None and current.path is not None
        picker.setCurrentIndex(picker.findData(str(current.path)) if saved else -1)
        picker.setEnabled(bool(runs))
        picker.blockSignals(False)
        favorite = saved and current.favorite
        self.favorite_button.setText("★" if favorite else "☆")
        self.favorite_button.setStyleSheet(f"color: {theme.BRASS}; font-size: 13pt; padding: 0;" if favorite
                                           else "font-size: 13pt; padding: 0;")
        self.favorite_button.setToolTip("Retirer des favoris" if favorite else "Mettre ce tir en favori")
        self.favorite_button.setEnabled(saved)

    def _pick_run(self, index: int) -> None:
        path = self.run_picker.itemData(index)
        run = self.ctx.run
        if not path or (run is not None and str(run.path) == path):
            return
        # Une zone ou un lissage tout juste modifié doit être enregistré avant de changer de tir
        if self._smooth_timer.isActive():
            self._smooth_timer.stop()
            self._apply_smoothing()
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._save_run()
        try:
            self.ctx.open_run(load_run(Path(path)))
        except Exception as exc:
            logging.exception("Tir %s illisible", path)
            QMessageBox.warning(self, "Tir illisible", f"Ce tir n'a pas pu être recalculé.\n\n{exc}")
            self._fill_picker()

    def toggle_favorite(self) -> None:
        run = self.ctx.run
        if run is None or run.path is None:
            return
        try:
            self.ctx.set_favorite(run.path, not run.favorite)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Favori non enregistré", str(exc))

    def crop_selected(self) -> None:
        run = self.ctx.run
        if not run or not run.path:
            return
        try:
            self._save_timer.stop()
            self._smooth_timer.stop()
            copy = crop_run(run, *self.zone_region.getRegion())
            cfg = Config.from_dict(run.config)
            result = copy.analyse(cfg)
            save_to_library(copy, result, cfg, run.path.parent)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Découpe impossible", str(exc))
            return
        self.ctx.library_changed.emit()
        self.ctx.open_run(copy, result)
        self.ctx.toast.emit("Extrait enregistré · tir original conservé")

    def _zone_moved(self) -> None:
        if self.ctx.result is None or self._loading:
            return
        change_zone(self.ctx.result, self.zone_region.getRegion(), self._run_config())
        self.four.set_zone(self.ctx.result.zone)
        self._draw_richness()
        self._draw_curve()
        self._draw_cards()
        self._draw_anomalies()
        self._advice_filled = False
        if self.tabs.currentIndex() == ADVICE_TAB:
            self._fill_advice()
        self._save_timer.start()

    def _smoothing_moved(self, value: int) -> None:
        if self._loading:
            return
        self.smooth_value.setText(f"{fr_number(value / 10.0, 2)} s")
        self._smooth_timer.start()

    def _apply_smoothing(self) -> None:
        run = self.ctx.run
        if run is None:
            return
        cfg = self._run_config()
        cfg.smoothing_s = self.smooth_slider.value() / 10.0
        run.config = cfg.to_dict()
        self.ctx.result = run.analyse(cfg)
        self.show_current()
        self._save_timer.start()

    def _save_run(self) -> None:
        run = self.ctx.run
        if run is not None and run.path is not None and self.ctx.result is not None:
            try:
                save_to_library(run, self.ctx.result, self._run_config(), run.path.parent)
            except OSError as exc:
                self.ctx.toast.emit(f"Enregistrement impossible : {exc}")
                return
            self.ctx.library_changed.emit()

    def _update_recompute_banner(self) -> None:
        run = self.ctx.run
        if run is None or not run.config or self.ctx.result is None:
            self.recompute_banner.hide()
            return
        self.recompute_banner.setVisible(bench_changed(run.config, self.ctx.cfg))

    def recompute_with_current(self) -> None:
        run = self.ctx.run
        if run is None:
            return
        cfg = current_bench(run.config, self.ctx.cfg)
        run.config = cfg.to_dict()
        self.ctx.result = run.analyse(cfg)
        self.show_current()
        self._save_run()

    def _value_at(self, x: float, xs: np.ndarray, ys: np.ndarray) -> float:
        return float(np.interp(x, xs, ys)) if len(xs) else 0.0

    def _hover_time(self, x: float) -> None:
        r = self.ctx.result
        if r is None:
            return
        self.time_card.readout.setText(
            f"{fr_number(x, 2)} s &nbsp; {_span(theme.RPM, fr_number(self._value_at(x, r.t, r.rpm), 0) + ' tr/min')} &nbsp; "
            f"{_span(theme.SPEED, fr_number(self._value_at(x, r.t, r.speed_kmh), 1) + ' km/h')}")

    def _hover_curve(self, x: float) -> None:
        r = self.ctx.result
        if r is None or not len(r.curve_x):
            return
        unit = "km/h" if r.curve_is_speed else "tr/min"
        self.curve_card.readout.setText(
            f"{fr_number(x, 0)} {unit} &nbsp; "
            f"{_span(theme.TORQUE, fr_number(self._value_at(x, r.curve_x, r.curve_torque), 2) + ' N·m')} &nbsp; "
            f"{_span(theme.POWER, fr_number(self._value_at(x, r.curve_x, r.curve_power), 2) + ' ch')}")

    def _hover_four(self, x: float) -> None:
        r = self.ctx.result
        if r is None:
            return
        self.four_readout.setText(
            f"{fr_number(x, 2)} s &nbsp; "
            f"{_span(theme.SPEED, fr_number(self._value_at(x, r.t, r.speed_kmh), 1) + ' km/h')} &nbsp; "
            f"{_span(theme.RPM, fr_number(self._value_at(x, r.t, r.rpm), 0) + ' tr/min')} &nbsp; "
            f"{_span(theme.TORQUE, fr_number(self._value_at(x, r.t, r.torque_engine), 2) + ' N·m')} &nbsp; "
            f"{_span(theme.POWER, fr_number(self._value_at(x, r.t, r.power_ch), 2) + ' ch')}")

    def _jump_to_anomaly(self, row: int, _column: int) -> None:
        item = self.anomaly_table.item(row, 0)
        t_value = item.data(Qt.ItemDataRole.UserRole)
        self.tabs.setCurrentIndex(1)
        self.four_plots[0].getPlotItem().getViewBox().setXRange(max(t_value - 1.5, 0.0), t_value + 1.5, padding=0)

    # --- Fichiers -------------------------------------------------------------

    def open_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Relire un tir", str(desktop_dir()),
                                              "Tirs (*.csv *.xlsx);;Tous les fichiers (*)")
        if not path:
            return
        try:
            self.ctx.open_table_file(path)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Fichier illisible", f"{Path(path).name} n'a pas pu être relu.\n\n{exc}")

    def _ask_save(self, title: str, suffix: str, description: str) -> Path | None:
        if self.ctx.result is None:
            return None
        stem = Path(self.ctx.source_name).stem or "tir_dyno"
        path, _ = QFileDialog.getSaveFileName(self, title, str(desktop_dir() / f"{stem}{suffix}"),
                                              f"{description} (*{suffix})")
        return Path(path) if path else None

    def _export(self, action, path: Path) -> None:
        try:
            action()
        except OSError as exc:
            QMessageBox.warning(self, "Export impossible",
                                f"Le fichier n'a pas pu être écrit. Est-il ouvert dans un autre programme ?\n\n{exc}")
            return
        self.ctx.toast.emit(f"Exporté : {path.name}")

    def export_excel(self) -> None:
        path = self._ask_save("Exporter vers Excel", ".xlsx", "Classeur Excel")
        if path:
            self._export(lambda: export_xlsx(path, self.ctx.run, self.ctx.result, self._run_config()), path)

    def export_report(self) -> None:
        path = self._ask_save("Exporter le rapport", ".pdf", "Rapport PDF")
        if path:
            self._export(lambda: export_pdf(path, self.ctx.run, self.ctx.result, self._run_config()), path)

    def export_csv(self) -> None:
        path = self._ask_save("Exporter en CSV", ".csv", "Fichier CSV")
        if path:
            self._export(lambda: write_csv(path, self.ctx.result), path)

    def export_png(self) -> None:
        path = self._ask_save("Exporter les images", ".png", "Image PNG")
        if path:
            title = f"Analyse des performances : {self.ctx.source_name}"
            if self.ctx.run and self.ctx.run.simulated:
                title += " (SIMULATION)"
            self._export(lambda: export_images(path.with_suffix(""), self.ctx.result, title), path)
