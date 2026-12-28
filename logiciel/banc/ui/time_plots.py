"""Les 4 graphiques en fonction du temps, communs aux pages Analyse et Comparaison."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QGridLayout, QWidget

from ..processing import RunResult
from . import theme
from .widgets import Plot

SPECS = (("Vitesse (km/h)", theme.SPEED, "speed_kmh"), ("Régime (tr/min)", theme.RPM, "rpm"),
         ("Couple (N·m)", theme.TORQUE, "torque_engine"), ("Puissance (ch)", theme.POWER, "power_ch"))


def corrected_bands(plot: Plot, result: RunResult, offset: float = 0.0) -> list[pg.LinearRegionItem]:
    """Colore les moments où la vitesse du rouleau a été déduite du régime."""
    bands = []
    for found in result.corrected:
        band = pg.LinearRegionItem((found.start - offset, found.end - offset), movable=False,
                                   brush=theme.qcolor(theme.CORRECTED, 60), pen=pg.mkPen(theme.CORRECTED, width=1))
        band.setZValue(-4)
        pg.InfLineLabel(band.lines[0], "corrigé", position=0.06, anchors=[(0, 0.5), (0, 0.5)], color=theme.CORRECTED)
        plot.getPlotItem().addItem(band, ignoreBounds=True)
        bands.append(band)
    return bands


@dataclass
class TimeSeries:
    result: RunResult
    color: str | None = None  # None : chaque graphique garde sa couleur
    offset: float = 0.0  # instant du tir affiché à t = 0


class TimePlots(QWidget):
    """Vitesse, régime, couple et puissance, avec la zone dorée et les points bruts."""

    hovered = Signal(float)
    left = Signal()
    zone_changed = Signal(float, float)

    def __init__(self, columns: int = 1, zone_tip: str = "", parent=None) -> None:
        super().__init__(parent)
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2 if columns == 1 else 8)
        self.plots: list[Plot] = []
        self.regions: list[pg.LinearRegionItem] = []
        self._items: list[tuple[Plot, object]] = []
        self._raw_items: list[pg.ScatterPlotItem] = []
        self._raw_shown = False
        for index, (label, color, _) in enumerate(SPECS):
            bottom = index >= len(SPECS) - columns
            plot = Plot("Temps (s)" if bottom else "", label, color)
            plot.hovered.connect(self._hover)
            plot.left.connect(self._leave)
            if index:
                plot.setXLink(self.plots[0])
            if not bottom:
                axis = plot.getPlotItem().getAxis("bottom")
                axis.setStyle(showValues=False)
                axis.setHeight(8)
            region = pg.LinearRegionItem(brush=theme.qcolor(theme.BRASS, 20), hoverBrush=theme.qcolor(theme.BRASS, 36))
            region.setZValue(-5)
            region.setToolTip(zone_tip)
            for edge in region.lines:
                edge.setPen(pg.mkPen(theme.BRASS, width=1.5))
                edge.setHoverPen(pg.mkPen(theme.BRASS, width=3))
            region.sigRegionChanged.connect(self._region_moving)
            region.sigRegionChangeFinished.connect(self._region_moved)
            plot.getPlotItem().addItem(region, ignoreBounds=True)
            self.plots.append(plot)
            self.regions.append(region)
            layout.addWidget(plot, index // columns, index % columns)

    def set_runs(self, series: list[TimeSeries], keep_view: bool = False) -> None:
        for plot, item in self._items:
            plot.getPlotItem().removeItem(item)
        self._items.clear()
        self._raw_items.clear()
        for region in self.regions:
            region.setVisible(bool(series))
        for index, (plot, (_, own_color, attribute)) in enumerate(zip(self.plots, SPECS, strict=True)):
            top = 0.0
            for one in series:
                result, color = one.result, one.color or own_color
                values = getattr(result, attribute)
                curve = plot.curve(color, 1.8)
                curve.setData(result.t - one.offset, values)
                self._items.append((plot, curve))
                if attribute != "rpm":  # le régime, lui, est mesuré
                    self._items.extend((plot, band) for band in corrected_bands(plot, result, one.offset))
                top = max(top, float(values.max()) if len(values) else 0.0)
                if index < 2:
                    raw_t, raw = ((result.raw_speed_t, result.raw_speed) if index == 0
                                  else (result.raw_rpm_t, np.clip(result.raw_rpm, 0, 20000)))
                    points = pg.ScatterPlotItem(size=4 if index == 0 else 2.5, pen=None,
                                                brush=theme.qcolor(color, 150 if index == 0 else 90))
                    points.setData(raw_t - one.offset, raw)
                    points.setVisible(self._raw_shown)
                    plot.getPlotItem().addItem(points)
                    self._items.append((plot, points))
                    self._raw_items.append(points)
            plot.getPlotItem().getViewBox().setYRange(0, max(top * 1.1, 0.1), padding=0)
        if not series:
            return
        low = min(float(one.result.t[0]) - one.offset for one in series)
        high = max(float(one.result.t[-1]) - one.offset for one in series)
        for region in self.regions:
            region.blockSignals(True)
            region.setBounds((low, high))
            region.blockSignals(False)
        if not keep_view:
            self.zoom(low, high)

    def zone(self) -> tuple[float, float]:
        low, high = self.regions[0].getRegion()
        return float(low), float(high)

    def set_zone(self, zone: tuple[float, float]) -> None:
        """Déplace la zone sans prévenir la page : c'est elle qui le demande."""
        for region in self.regions:
            region.blockSignals(True)
            region.setRegion(zone)
            region.blockSignals(False)

    def zoom(self, low: float, high: float) -> None:
        self.plots[0].getPlotItem().getViewBox().setXRange(low, high, padding=0.01)

    def set_raw_visible(self, shown: bool) -> None:
        self._raw_shown = shown
        for points in self._raw_items:
            points.setVisible(shown)

    def set_x_label(self, text: str) -> None:
        for plot in self.plots:
            if plot.getPlotItem().getAxis("bottom").style["showValues"]:
                plot.getPlotItem().setLabel("bottom", text, color=theme.MUTED)

    def hide_cursor(self) -> None:
        for plot in self.plots:
            plot.cursor.hide()

    def _region_moving(self, moved: pg.LinearRegionItem) -> None:
        for region in self.regions:
            if region is not moved:
                region.blockSignals(True)
                region.setRegion(moved.getRegion())
                region.blockSignals(False)

    def _region_moved(self, moved: pg.LinearRegionItem) -> None:
        self._region_moving(moved)
        self.zone_changed.emit(*self.zone())

    def _hover(self, x: float) -> None:
        for plot in self.plots:
            plot.show_cursor(x)
        self.hovered.emit(x)

    def _leave(self) -> None:
        self.hide_cursor()
        self.left.emit()
