"""Comparaison de plusieurs tirs : avant/après un réglage."""
from __future__ import annotations

import html
import logging
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QListWidget, QListWidgetItem,
                               QMessageBox, QPushButton, QSlider, QTableWidget, QTableWidgetItem, QTabWidget,
                               QVBoxLayout, QWidget)

from ..config import Config, desktop_dir
from ..journal import weather_warning
from ..processing import RunResult
from ..setup_sheet import (Sample, acceleration_time, acceleration_window, compare_groups, group_samples,
                           overall_verdict, pooled_spread_pct, setup_difference, setup_summary, spread_pct)
from ..storage import SavedRun, crop_run, read_table_file, roller_of, save_to_library
from . import theme
from .context import AppContext
from .recompute import recompute_runs, stale_runs
from .time_plots import TimePlots, TimeSeries
from .widgets import Banner, Plot, PlotCard, card, fr_number, page_header

VERDICT_COLORS = {"gain": theme.OK, "perte": theme.ERROR, "contraste": theme.WARN, "pas_assez": theme.WARN,
                  "incertain": theme.MUTED}
CURVES_HINT = "Survolez les courbes · molette pour zoomer · double-clic pour réinitialiser"


def mean_text(values, unit: str) -> str:
    """Moyenne, et dispersion seulement quand il y a de quoi la calculer."""
    if not len(values):
        return "-"
    text = f"{fr_number(values.mean(), 2)} {unit}"
    return text + (f" ± {fr_number(spread_pct(values), 1)} %" if len(values) >= 2 else "")


class ComparePage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self._cache: dict[str, object] = {}
        self._curves: list[tuple[Plot, object]] = []
        # Fichiers relus (CSV ou Excel), par exemple ceux de l'ancien programme V11
        self._files: dict[str, tuple[SavedRun, RunResult]] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(10)
        header, _, _ = page_header("Comparaison", "Cochez les tirs à superposer : le premier coché sert de référence.")
        add = QPushButton("Ajouter un fichier...")
        add.setToolTip("Comparer aussi des CSV ou classeurs Excel, y compris ceux de l'ancien programme.")
        add.clicked.connect(self.choose_files)
        header.addWidget(add)
        clear = QPushButton("Tout décocher")
        clear.setProperty("kind", "ghost")
        clear.clicked.connect(self.clear_selection)
        header.addWidget(clear)
        root.addLayout(header)

        self.mix_banner = Banner("", "Recalculer avec le banc actuel")
        self.mix_banner.clicked.connect(lambda: recompute_runs(self, self.ctx, self._stale))
        self._stale: list[SavedRun] = []
        self.mix_banner.hide()
        root.addWidget(self.mix_banner)

        body = QHBoxLayout()
        body.setSpacing(12)
        root.addLayout(body, 1)

        list_frame, list_layout = card("Tirs enregistrés")
        list_frame.setFixedWidth(300)
        self.run_list = QListWidget()
        self.run_list.setStyleSheet("QListWidget { border: none; }")
        self.run_list.itemChanged.connect(self._selection_changed)
        list_layout.addWidget(self.run_list)
        body.addWidget(list_frame)

        right = QVBoxLayout()
        right.setSpacing(12)
        body.addLayout(right, 1)

        self.power_plot = Plot("Régime moteur (tr/min)", "Puissance (ch)", theme.POWER)
        self.torque_plot = Plot("Régime moteur (tr/min)", "Couple moteur (N·m)", theme.TORQUE)
        self.torque_plot.setXLink(self.power_plot)
        curves_page = QWidget()
        plots = QHBoxLayout(curves_page)
        plots.setContentsMargins(0, 8, 0, 0)
        plots.setSpacing(12)
        plots.addWidget(PlotCard("Puissance", self.power_plot), 1)
        plots.addWidget(PlotCard("Couple moteur", self.torque_plot), 1)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setExpanding(False)
        self.tabs.addTab(curves_page, "Puissance et couple")
        self.tabs.addTab(self._build_four_graphs(), "4 graphiques")
        self.tabs.setCornerWidget(self._build_smoothing())
        self.tabs.currentChanged.connect(lambda _index: self._clear_details())
        right.addWidget(self.tabs, 3)

        self.details = QLabel(CURVES_HINT)
        self.details.setWordWrap(True)
        right.addWidget(self.details)
        for plot in (self.power_plot, self.torque_plot):
            plot.hovered.connect(self._details_at)
            plot.left.connect(self._clear_details)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["Tir", "Puissance max", "Écart", "Au régime", "Couple max", "Écart", "Vitesse max"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.setShowGrid(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setMaximumHeight(170)
        right.addWidget(self.table, 1)

        # Avant / après : les tirs regroupés par fiche réglage, comparés au premier réglage coché
        self.groups_frame, groups_layout = card("Avant / après, par fiche réglage")
        self.groups_table = QTableWidget(0, 7)
        self.groups_table.setHorizontalHeaderLabels(["Réglage", "Tirs", "Puissance max", "Écart", "Accélération",
                                                     "Écart", "Verdict"])
        self.groups_table.verticalHeader().hide()
        self.groups_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.groups_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.groups_table.setShowGrid(False)
        head = self.groups_table.horizontalHeader()
        head.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        head.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.groups_table.setMaximumHeight(150)
        groups_layout.addWidget(self.groups_table)
        self.groups_text = QLabel("")
        self.groups_text.setWordWrap(True)
        self.groups_text.setTextFormat(Qt.TextFormat.RichText)
        groups_layout.addWidget(self.groups_text)
        self.groups_frame.hide()
        right.addWidget(self.groups_frame)
        self.repeat_label = QLabel("")
        self.repeat_label.setWordWrap(True)
        self.repeat_label.setTextFormat(Qt.TextFormat.RichText)
        self.repeat_label.hide()
        right.addWidget(self.repeat_label)

        self._selected: list[str] = []
        self._rows: list[tuple] = []
        self._time_rows: list[tuple] = []  # (chemin, tir, résultat, couleur, décalage)
        self._time_view: tuple | None = None
        self._smoothing: float | None = None  # None : chaque tir garde son propre lissage
        ctx.library_changed.connect(self.reload)
        self.reload()

    def _build_four_graphs(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(6)
        frame, frame_layout = card()
        self.four = TimePlots(columns=2, zone_tip="Faites glisser les bords pour choisir la partie à garder.")
        self.four.hovered.connect(self._time_details_at)
        self.four.left.connect(self._clear_details)
        frame_layout.addWidget(self.four)
        layout.addWidget(frame, 1)
        tools = QHBoxLayout()
        self.align_check = QCheckBox("Caler les départs")
        self.align_check.setToolTip("Superpose les tirs au début de leur accélération, placé à 0 s.")
        self.align_check.setChecked(True)
        self.align_check.toggled.connect(lambda _on: self._redraw())
        tools.addWidget(self.align_check)
        tools.addStretch(1)
        self.zoom = QPushButton("Zoom sur la zone")
        self.zoom.clicked.connect(lambda: self.four.zoom(*self.four.zone()))
        self.crop = QPushButton("Garder la zone en copie")
        self.crop.setToolTip("Découpe tous les tirs cochés entre les deux bords de la zone dorée. "
                             "Les tirs originaux sont conservés.")
        self.crop.clicked.connect(self.crop_selected)
        tools.addWidget(self.zoom)
        tools.addWidget(self.crop)
        layout.addLayout(tools)
        return page

    def _build_smoothing(self) -> QWidget:
        corner = QWidget()
        layout = QHBoxLayout(corner)
        layout.setContentsMargins(0, 0, 0, 4)
        layout.setSpacing(8)
        self.raw_check = QCheckBox("Points bruts")
        self.raw_check.setToolTip("Superposer les mesures de vitesse et de régime avant lissage (4 graphiques).")
        self.raw_check.toggled.connect(self._toggle_raw)
        layout.addWidget(self.raw_check)
        layout.addSpacing(10)
        layout.addWidget(QLabel("Lissage"))
        self.smooth_slider = QSlider(Qt.Orientation.Horizontal)
        self.smooth_slider.setRange(1, 30)
        self.smooth_slider.setFixedWidth(140)
        self.smooth_slider.setToolTip("Même lissage pour tous les tirs cochés, sur cette page seulement : "
                                      "les tirs enregistrés ne changent pas.")
        self.smooth_slider.valueChanged.connect(self._smoothing_moved)
        layout.addWidget(self.smooth_slider)
        self.smooth_value = QLabel("0,50 s")
        self.smooth_value.setObjectName("Readout")
        self.smooth_value.setFixedWidth(48)
        layout.addWidget(self.smooth_value)
        self.smooth_reset = QPushButton("D'origine")
        self.smooth_reset.setProperty("kind", "ghost")
        self.smooth_reset.setToolTip("Revenir au lissage enregistré avec chaque tir.")
        self.smooth_reset.clicked.connect(self._reset_smoothing)
        layout.addWidget(self.smooth_reset)
        self._smooth_timer = QTimer(self)
        self._smooth_timer.setSingleShot(True)
        self._smooth_timer.setInterval(180)
        self._smooth_timer.timeout.connect(self._apply_smoothing)
        return corner

    def _toggle_raw(self, shown: bool) -> None:
        self.four.set_raw_visible(shown)
        if shown:
            self.tabs.setCurrentIndex(1)  # les mesures brutes n'existent qu'en fonction du temps

    def _smoothing_moved(self, value: int) -> None:
        self.smooth_value.setText(f"{fr_number(value / 10.0, 2)} s")
        self._smooth_timer.start()

    def _apply_smoothing(self) -> None:
        self._smooth_timer.stop()
        self._smoothing = self.smooth_slider.value() / 10.0
        self._redraw()

    def _reset_smoothing(self) -> None:
        self._smooth_timer.stop()
        self._smoothing = None
        self._redraw()

    def _run_config(self, run: SavedRun) -> Config:
        cfg = Config.from_dict(run.config)
        if self._smoothing is not None:
            cfg.smoothing_s = self._smoothing
        return cfg

    def _show_smoothing(self) -> None:
        """Le curseur suit les tirs cochés tant qu'aucun lissage commun n'a été choisi."""
        values = [self._run_config(run).smoothing_s for _, run, result, _, _ in self._time_rows if result.has_raw]
        for widget in (self.smooth_slider, self.raw_check, self.crop):
            widget.setEnabled(bool(values))
        self.zoom.setEnabled(bool(self._time_rows))
        self.smooth_reset.setEnabled(self._smoothing is not None)
        if values and not self._smooth_timer.isActive():
            self.smooth_slider.blockSignals(True)
            self.smooth_slider.setValue(round(values[0] * 10))
            self.smooth_slider.blockSignals(False)
            self.smooth_value.setText(f"{fr_number(values[0], 2)} s" if len(set(values)) == 1 else "mixte")

    def _draw_time(self, rows: list[tuple]) -> None:
        aligned = self.align_check.isChecked()
        self._time_rows = [(path, run, result, color, result.zone[0] if aligned else 0.0)
                           for path, run, result, color in rows if len(result.t)]
        view = (aligned, tuple(row[0] for row in self._time_rows))
        # Changer le lissage ne doit perdre ni le zoom ni la zone choisie
        same = view == self._time_view
        self._time_view = view
        self.four.set_x_label("Temps depuis le départ (s)" if aligned else "Temps (s)")
        self.four.set_runs([TimeSeries(result, color, offset) for _, _, result, color, offset in self._time_rows], same)
        if self._time_rows and not same:
            self.four.set_zone((min(r.zone[0] - offset for _, _, r, _, offset in self._time_rows),
                                max(r.zone[1] - offset for _, _, r, _, offset in self._time_rows)))
        self._show_smoothing()

    def _time_details_at(self, x: float) -> None:
        values = []
        for _, run, r, color, offset in self._time_rows:
            t = x + offset
            if r.t[0] <= t <= r.t[-1]:
                speed, rpm, torque, power = (float(np.interp(t, r.t, ys)) for ys in
                                             (r.speed_kmh, r.rpm, r.torque_engine, r.power_ch))
                values.append(f'<span style="color:{color}">{html.escape(run.name.removeprefix("tir_dyno_"))}'
                              f" · {fr_number(speed, 1)} km/h · {fr_number(rpm, 0)} tr/min · {fr_number(torque, 2)} N·m"
                              f" · {fr_number(power, 2)} ch</span>")
        self.details.setText(f"{fr_number(x, 2)} s &nbsp; " + " &nbsp; ".join(values))

    def crop_selected(self) -> None:
        """Découpe tous les tirs cochés sur la même zone ; les copies remplacent les originaux dans la sélection."""
        if self._smooth_timer.isActive():
            self._apply_smoothing()
        low, high = self.four.zone()
        ready = []
        for path, run, result, _, offset in self._time_rows:
            if not result.has_raw:
                continue  # un fichier relu n'a pas d'impulsions à découper
            try:
                copy = crop_run(run, max(low + offset, 0.0), min(high + offset, float(result.t[-1])))
                cfg = self._run_config(run)
                ready.append((path, run, copy, copy.analyse(cfg), cfg))
            except ValueError as exc:
                QMessageBox.warning(self, "Découpe impossible", f"{run.name} : {exc}\n\nAucun tir n'a été découpé.")
                return
        if not ready:
            return
        replaced = {}
        try:
            for path, run, copy, result, cfg in ready:
                replaced[path] = str(save_to_library(copy, result, cfg, run.path.parent))
        except OSError as exc:
            QMessageBox.warning(self, "Découpe incomplète", str(exc))
        if not replaced:
            return
        self._selected = [replaced.get(path, path) for path in self._selected]
        self.ctx.library_changed.emit()
        count = len(replaced)
        self.ctx.toast.emit(f"{count} extrait{'s' if count > 1 else ''} enregistré{'s' if count > 1 else ''} · "
                            "tirs originaux conservés")

    def reload(self) -> None:
        self.run_list.blockSignals(True)
        self.run_list.clear()
        runs = self.ctx.library_runs()
        known = {str(run.path) for run in runs} | set(self._files)
        self._selected = [path for path in self._selected if path in known]
        self._cache = {key: value for key, value in self._cache.items() if key.split("|")[0] in known}
        self._runs = {str(run.path): run for run in runs}
        for run in runs:
            power = run.summary.get("peak_power", 0)
            mark = "  (simulé)" if run.simulated else ""
            star = "★ " if run.favorite else ""
            text = f"{star}{run.name.replace('tir_dyno_', '')}{mark}\n{fr_number(power, 2)} ch"
            if run.notes:
                text += f"  ·  {run.notes[:30]}"
            if run.setup:
                text += f"\n{setup_summary(run.setup, 42)}"
            item = QListWidgetItem(text)
            item.setToolTip(setup_summary(run.setup))
            item.setData(Qt.ItemDataRole.UserRole, str(run.path))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if str(run.path) in self._selected else Qt.CheckState.Unchecked)
            self.run_list.addItem(item)
        for key, (run, result) in self._files.items():
            item = QListWidgetItem(f"{run.name}  (fichier)\n{fr_number(result.peak_power, 2)} ch")
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if key in self._selected else Qt.CheckState.Unchecked)
            item.setForeground(theme.qcolor(theme.MUTED))
            self.run_list.addItem(item)
        self.run_list.blockSignals(False)
        self._redraw()

    def clear_selection(self) -> None:
        self._selected.clear()
        self._smooth_timer.stop()
        self._smoothing = None
        self.reload()

    def select_runs(self, paths: list[str]) -> None:
        self._selected = list(paths)
        self.reload()

    def choose_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Ajouter des tirs à comparer", str(desktop_dir()),
                                                "Tirs (*.csv *.xlsx);;Tous les fichiers (*)")
        if paths:
            self.add_files(paths)

    def add_files(self, paths: list[str]) -> None:
        errors = []
        for raw in paths:
            path = Path(raw)
            try:
                result = read_table_file(path, self.ctx.cfg)
            except (ValueError, OSError) as exc:
                errors.append(f"{path.name} : {exc}")
                continue
            key = f"fichier:{path}"
            self._files[key] = (SavedRun(path=None, name=path.stem, date=""), result)
            if key not in self._selected:
                self._selected.append(key)
        if errors:
            QMessageBox.warning(self, "Fichier illisible", "\n\n".join(errors))
        self.reload()

    def _selection_changed(self, item: QListWidgetItem) -> None:
        path = item.data(Qt.ItemDataRole.UserRole)
        if item.checkState() == Qt.CheckState.Checked:
            if path not in self._selected:
                self._selected.append(path)
        elif path in self._selected:
            self._selected.remove(path)
        self._redraw()

    def _analysed(self, run: SavedRun):
        key = f"{run.path}|{run.path.stat().st_mtime}|{self._smoothing}"
        if key not in self._cache:
            if len(self._cache) >= 60:  # chaque lissage essayé ajoute une entrée par tir
                self._cache.clear()
            self._cache[key] = run.analyse(self._run_config(run))
        return self._cache[key]

    def _clear_details(self):
        for plot in (self.power_plot, self.torque_plot):
            plot.cursor.hide()
        if getattr(self, "_incompatible", False) and self.tabs.currentIndex() == 0:
            self.details.setText("Axes incompatibles. Sélectionnez uniquement des tirs en km/h ou uniquement des tirs "
                                 "en tr/min.")
            return
        self.details.setText(CURVES_HINT)

    def _details_at(self, x):
        if not self._rows:
            return
        for plot in (self.power_plot, self.torque_plot):
            plot.show_cursor(x)
        values = []
        for run, r, color in self._rows:
            if len(r.curve_x) and r.curve_x[0] <= x <= r.curve_x[-1]:
                power = np.interp(x, r.curve_x, r.curve_power)
                torque = np.interp(x, r.curve_x, r.curve_torque)
                values.append(f'<span style="color:{color}">{html.escape(run.name.removeprefix("tir_dyno_"))}'
                              f' · {fr_number(power, 2)} ch · {fr_number(torque, 2)} N·m</span>')
        self.details.setText(f"{fr_number(x, 1)} {self._unit} &nbsp; " + " &nbsp; ".join(values))

    def _redraw(self) -> None:
        for plot, curve in self._curves:
            plot.getPlotItem().removeItem(curve)
        self._curves.clear()

        rows, time_rows = [], []
        for index, path in enumerate(self._selected):
            if path in self._files:
                run, result = self._files[path]
            else:
                run = self._runs.get(path)
                if run is None:
                    continue
                try:
                    result = self._analysed(run)
                except Exception:
                    logging.exception("Tir %s impossible à recalculer", run.name)
                    continue
            color = theme.RUN_COLORS[index % len(theme.RUN_COLORS)]
            rows.append((run, result, color))
            time_rows.append((path, run, result, color))
        self._draw_time(time_rows)

        self._incompatible = len({r.curve_is_speed for _, r, _ in rows}) > 1
        self._clear_details()
        self._rows = rows
        self._unit = "km/h" if rows and rows[0][1].curve_is_speed else "tr/min"
        for plot in (self.power_plot, self.torque_plot):
            plot.setLabel("bottom", "Vitesse (km/h)" if self._unit == "km/h" else "Régime moteur (tr/min)")
        if self._incompatible:
            self._rows = []
            rows = []
        for run, result, color in rows:
            for plot, values in ((self.power_plot, result.curve_power), (self.torque_plot, result.curve_torque)):
                curve = plot.curve(color, 2.2)
                curve.setData(result.curve_x, values)
                self._curves.append((plot, curve))

        for plot in (self.power_plot, self.torque_plot):
            plot.fit()
        if rows:
            # L'axe part de zéro : un écart de quelques pour cent ne doit pas paraître énorme
            self.power_plot.getPlotItem().getViewBox().setYRange(
                0, max(max(float(r.curve_power.max()) if len(r.curve_x) else 0.0 for _, r, _ in rows), 0.1) * 1.1, padding=0)
            self.torque_plot.getPlotItem().getViewBox().setYRange(
                0, max(max(float(r.curve_torque.max()) if len(r.curve_x) else 0.0 for _, r, _ in rows), 0.1) * 1.1, padding=0)

        self._warn_if_not_comparable([row[0] for row in rows], [row[1].has_raw for row in rows])

        self.table.setRowCount(len(rows))
        reference = rows[0][1] if rows else None
        for row, (run, result, color) in enumerate(rows):
            unit = "km/h" if result.curve_is_speed else "tr/min"
            mark = " (simulé)" if run.simulated else " (fichier)" if not result.has_raw else ""
            name = QTableWidgetItem("● " + run.name.replace("tir_dyno_", "") + mark)
            name.setForeground(theme.qcolor(color))
            self.table.setItem(row, 0, name)
            self.table.setItem(row, 1, QTableWidgetItem(f"{fr_number(result.peak_power, 2)} ch"))
            self.table.setItem(row, 2, self._delta_item(result.peak_power, reference.peak_power, row))
            self.table.setItem(row, 3, QTableWidgetItem(f"{fr_number(result.peak_power_x, 0)} {unit}"))
            self.table.setItem(row, 4, QTableWidgetItem(f"{fr_number(result.peak_torque, 2)} N·m"))
            self.table.setItem(row, 5, self._delta_item(result.peak_torque, reference.peak_torque, row))
            self.table.setItem(row, 6, QTableWidgetItem(f"{fr_number(result.max_speed, 1)} km/h"))
        groups = self._show_groups(rows)
        self._show_repeatability(rows, groups)

    def _show_groups(self, rows) -> list:
        """Regroupe les tirs du logiciel par fiche réglage et compare chaque fiche à la première."""
        measured = [(run, result) for run, result, _ in rows if result.has_raw and len(result.curve_x)]
        window = acceleration_window([result for _, result in measured])
        samples = [Sample(run.name, run.setup, result.peak_power,
                          acceleration_time(result, *window) if window else None) for run, result in measured]
        groups = group_samples(samples)
        if len(groups) < 2:
            self.groups_frame.hide()
            return groups
        self.groups_frame.show()
        accel_name = f"{fr_number(window[0], 0)} → {fr_number(window[1], 0)} km/h" if window else "Accélération"
        self.groups_table.setHorizontalHeaderItem(4, QTableWidgetItem(accel_name))
        comparisons = compare_groups(groups)
        self.groups_table.setRowCount(len(comparisons))
        notes = []
        for row, comparison in enumerate(comparisons):
            group = comparison.group
            power, accel = group.values("peak_power"), group.values("accel_s")
            # Le réglage de référence en entier, les autres par ce qui les en distingue
            short = setup_difference(comparisons[0].group.setup, group.setup)
            name = QTableWidgetItem(f"Référence : {group.label}" if row == 0 else short or group.label)
            name.setToolTip(group.label)
            self.groups_table.setItem(row, 0, name)
            self.groups_table.setItem(row, 1, QTableWidgetItem(str(group.n)))
            self.groups_table.setItem(row, 2, QTableWidgetItem(mean_text(power, "ch")))
            self.groups_table.setItem(row, 4, QTableWidgetItem(mean_text(accel, "s")))
            for column, verdict in ((3, comparison.power), (5, comparison.accel)):
                self.groups_table.setItem(row, column, self._verdict_item(verdict, row))
            text, color = self._overall(comparison, row)
            item = QTableWidgetItem(text)
            item.setForeground(theme.qcolor(color))
            item.setToolTip("\n".join(v.text for v in (comparison.power, comparison.accel) if v))
            self.groups_table.setItem(row, 6, item)
            lines = []
            if comparison.changes:
                lines.append("changé : " + html.escape(" ; ".join(comparison.changes)) + ".")
            lines += comparison.warnings
            if lines:
                label = "Référence" if row == 0 else f"Réglage {row + 1}"
                notes.append(f"<b>{label}</b> : " + " ".join(lines))
        window_text = f"de {fr_number(window[0], 0)} à {fr_number(window[1], 0)} km/h" if window \
            else "d'une vitesse à l'autre"
        notes.append(f'<span style="color:{theme.FAINT}">Accélération : temps pour passer {window_text}, '
                     "plus court c'est mieux ; c'est la meilleure mesure pour l'embrayage et le variateur. Un écart "
                     "n'est déclaré réel que s'il dépasse nettement la dispersion des tirs d'un même réglage "
                     "(test de Welch à 5 %).</span>")
        self.groups_text.setText("<br>".join(notes))
        return groups

    @staticmethod
    def _verdict_item(verdict, row: int) -> QTableWidgetItem:
        if row == 0 or verdict is None:
            item = QTableWidgetItem("référence" if row == 0 else "-")
            item.setForeground(theme.qcolor(theme.FAINT))
            return item
        item = QTableWidgetItem(f"{verdict.delta_pct:+.1f} %".replace(".", ","))
        color = {"gain": theme.OK, "perte": theme.ERROR}.get(verdict.status, theme.MUTED)
        item.setForeground(theme.qcolor(color))
        item.setToolTip(verdict.text)
        return item

    @staticmethod
    def _overall(comparison, row: int) -> tuple[str, str]:
        """Verdict d'ensemble sur la puissance et l'accélération."""
        if row == 0:
            return "référence", theme.FAINT
        text, status = overall_verdict(comparison.power, comparison.accel)
        return text, VERDICT_COLORS.get(status, theme.FAINT)

    def _show_repeatability(self, rows, groups) -> None:
        """Dispersion des tirs : en dessous, un écart entre deux réglages n'est pas mesurable."""
        results = [result for _, result, _ in rows if len(result.curve_x)]
        # Fichiers relus et tirs du logiciel ne se comparent pas : une moyenne commune n'aurait pas de sens
        if len(results) < 2 or len({r.has_raw for r in results}) > 1:
            self.repeat_label.hide()
            return
        if len(groups) >= 2:
            # Plusieurs réglages : seule la dispersion à réglage constant dit ce que vaut la mesure
            pooled = pooled_spread_pct(groups)
            if pooled is None:
                self.repeat_label.setText(
                    f'<span style="color:{theme.WARN}"><b>Aucun réglage n\'a deux tirs ou plus.</b></span> '
                    "Impossible de savoir si les écarts viennent du réglage ou de la dispersion de la mesure : "
                    "faites 3 tirs par réglage.")
            else:
                color = theme.OK if pooled < 2.0 else theme.WARN if pooled < 5.0 else theme.ERROR
                self.repeat_label.setText(
                    f'<span style="color:{color}"><b>Dispersion à réglage constant : ± {fr_number(pooled, 1)} %</b>'
                    f"</span> sur la puissance max ({len(results)} tirs, {len(groups)} réglages).")
            self.repeat_label.show()
            return
        power = np.array([r.peak_power for r in results])
        torque = np.array([r.peak_torque for r in results])
        spread = float(power.std(ddof=1) / power.mean() * 100.0) if power.mean() else 0.0
        torque_spread = float(torque.std(ddof=1) / torque.mean() * 100.0) if torque.mean() else 0.0
        threshold = max(2.0 * spread, 0.5)
        if spread < 2.0:
            color, verdict = theme.OK, "Répétabilité bonne"
        elif spread < 5.0:
            color, verdict = theme.WARN, "Répétabilité moyenne : vérifiez le maintien de la mobylette et la pression du pneu"
        else:
            color, verdict = theme.ERROR, "Répétabilité faible : cherchez la cause avant de comparer des réglages"
        self.repeat_label.setText(
            f'<span style="color:{color}"><b>{verdict}.</b></span> Sur {len(results)} tirs : puissance max '
            f"{fr_number(power.mean(), 2)} ch ± {fr_number(spread, 1)} %, couple max {fr_number(torque.mean(), 2)} N·m "
            f"± {fr_number(torque_spread, 1)} %. Un écart entre deux réglages n'est significatif qu'au-delà "
            f"d'environ {fr_number(threshold, 1)} %.")
        self.repeat_label.show()

        # Courbe moyenne, sur la plage commune à tous les tirs
        if len({r.curve_is_speed for r in results}) == 1:
            low = max(float(r.curve_x.min()) for r in results)
            high = min(float(r.curve_x.max()) for r in results)
            if high > low:
                grid = np.linspace(low, high, 80)
                for plot, attribute in ((self.power_plot, "curve_power"), (self.torque_plot, "curve_torque")):
                    mean = np.mean([np.interp(grid, r.curve_x, getattr(r, attribute)) for r in results], axis=0)
                    curve = plot.curve(theme.TEXT, 1.6, name="Moyenne")
                    curve.setPen(pg.mkPen(theme.TEXT, width=1.6, style=Qt.PenStyle.DashLine))
                    curve.setData(grid, mean)
                    self._curves.append((plot, curve))

    def _warn_if_not_comparable(self, runs: list[SavedRun], has_raw: list[bool]) -> None:
        """Comparer des tirs calculés avec des rouleaux différents n'aurait aucun sens."""
        messages = []
        saved = [run for run, raw in zip(runs, has_raw, strict=True) if raw]
        rollers = {roller_of(run.config) for run in saved}
        if any(has_raw) and not all(has_raw):
            messages.append("Les fichiers relus gardent l'inertie de leur calcul d'origine (l'ancien programme V11 "
                            "utilisait J = 4,0 kg·m²) : comparez-les entre eux, pas avec les tirs du logiciel.")
        if len(rollers) > 1:
            messages.append("Ces tirs n'ont pas été calculés avec le même rouleau : leurs puissances ne se comparent "
                            "pas. Recalculez-les avec les réglages actuels.")
        # L'origine d'un fichier relu est inconnue : seuls les tirs du logiciel disent s'ils sont simulés
        if len({run.simulated for run, raw in zip(runs, has_raw, strict=True) if raw}) > 1:
            messages.append("La sélection mêle des tirs réels et des tirs simulés.")
        weather = weather_warning(saved)
        if weather:
            messages.append(weather)
        self._stale = stale_runs(self.ctx, saved)
        self.mix_banner.label.setText(" ".join(messages))
        self.mix_banner.button.setVisible(bool(self._stale))
        self.mix_banner.setVisible(bool(messages))

    @staticmethod
    def _delta_item(value: float, reference: float, row: int) -> QTableWidgetItem:
        if row == 0:
            item = QTableWidgetItem("référence")
            item.setForeground(theme.qcolor(theme.FAINT))
            return item
        percent = (value - reference) / reference * 100.0 if reference else 0.0
        item = QTableWidgetItem(f"{percent:+.1f} %".replace(".", ","))
        item.setForeground(theme.qcolor(theme.OK if percent >= 0 else theme.ERROR))
        return item
