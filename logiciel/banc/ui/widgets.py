"""Composants visuels : cadrans, cartes de valeurs, témoins et graphiques."""
from __future__ import annotations

import math

import pyqtgraph as pg
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap, QPolygonF, QRadialGradient
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from . import theme

pg.setConfigOptions(antialias=True, background=theme.PANEL, foreground=theme.MUTED)

START_ANGLE = 225.0
SWEEP = 270.0


def nice_scale(maximum: float, label_div: float = 1.0) -> tuple[int, int]:
    """(graduations, décimales) pour que le cadran porte des nombres ronds."""
    for count in (8, 6, 5, 4):
        step = maximum / count / label_div
        magnitude = 10.0 ** math.floor(math.log10(step)) if step > 0 else 1.0
        if any(abs(step / magnitude - base) < 1e-9 for base in (1.0, 2.0, 2.5, 5.0)):
            return count, 0 if abs(step - round(step)) < 1e-9 else 1
    return 6, 1


class Gauge(QWidget):
    """Cadran à aiguille, avec zone rouge et repère de la valeur maximale."""

    def __init__(self, title: str, unit: str, maximum: float, color: str, decimals: int = 0,
                 red_from: float | None = None, label_div: float = 1.0, parent=None) -> None:
        super().__init__(parent)
        self.title = title
        self.unit = unit
        self.color = color
        self.decimals = decimals
        self.label_div = label_div
        self.configure(maximum, red_from)
        self.target = 0.0
        self.value = 0.0
        self.peak = 0.0
        self._background: QPixmap | None = None
        self.setMinimumSize(125, 125)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def configure(self, maximum: float, red_from: float | None = None) -> None:
        self.maximum = maximum
        self.red_from = red_from
        self.major, self.label_decimals = nice_scale(maximum, self.label_div)
        self._background = None
        self.update()

    def set_value(self, value: float) -> None:
        self.target = max(value, 0.0)
        self.peak = max(self.peak, self.target)

    def reset_peak(self) -> None:
        self.peak = 0.0
        self.update()

    def animate(self) -> None:
        if abs(self.target - self.value) < self.maximum * 0.0005:
            if self.value != self.target:
                self.value = self.target
                self.update()
            return
        self.value += (self.target - self.value) * 0.35
        self.update()

    def resizeEvent(self, event) -> None:
        self._background = None
        super().resizeEvent(event)

    def _geometry(self) -> tuple[float, float, float]:
        """Centre et rayon du cadran, sous la bande réservée au titre."""
        title_height = self._title_height()
        side = min(self.width(), self.height() - title_height)
        return self.width() / 2.0, title_height + (self.height() - title_height) / 2.0, side / 2.0 - 3.0

    def _title_height(self) -> float:
        return max(self.height() * 0.085, 20.0)

    def _render_background(self) -> QPixmap:
        ratio = self.devicePixelRatioF()
        pixmap = QPixmap(int(self.width() * ratio), int(self.height() * ratio))
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(Qt.GlobalColor.transparent)
        p = QPainter(pixmap)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx, cy, r = self._geometry()

        gradient = QRadialGradient(QPointF(cx, cy - r * 0.25), r * 1.25)
        gradient.setColorAt(0.0, QColor("#22262C"))
        gradient.setColorAt(1.0, QColor("#111316"))
        p.setPen(QPen(QColor(theme.LINE), 1.2))
        p.setBrush(gradient)
        p.drawEllipse(QPointF(cx, cy), r, r)

        arc_r = r * 0.86
        arc_rect = QRectF(cx - arc_r, cy - arc_r, arc_r * 2, arc_r * 2)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor("#2E333A"), max(r * 0.045, 3.0), Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
        p.drawArc(arc_rect, int(START_ANGLE * 16), int(-SWEEP * 16))
        if self.red_from is not None and self.red_from < self.maximum:
            start = START_ANGLE - SWEEP * self.red_from / self.maximum
            span = -SWEEP * (1.0 - self.red_from / self.maximum)
            p.setPen(QPen(theme.qcolor(theme.ERROR, 170), max(r * 0.045, 3.0), Qt.PenStyle.SolidLine,
                          Qt.PenCapStyle.FlatCap))
            p.drawArc(arc_rect, int(start * 16), int(span * 16))

        label_font = theme.num_font(max(r * 0.078, 7.5))
        p.setFont(label_font)
        minors = 5
        for i in range(self.major * minors + 1):
            fraction = i / (self.major * minors)
            angle = math.radians(START_ANGLE - SWEEP * fraction)
            is_major = i % minors == 0
            inner = r * (0.72 if is_major else 0.76)
            outer = r * 0.80
            p.setPen(QPen(QColor(theme.TEXT if is_major else theme.FAINT), 1.7 if is_major else 1.0))
            p.drawLine(QPointF(cx + inner * math.cos(angle), cy - inner * math.sin(angle)),
                       QPointF(cx + outer * math.cos(angle), cy - outer * math.sin(angle)))
            if is_major:
                value = self.maximum * fraction / self.label_div
                text = f"{value:.{self.label_decimals}f}"
                label_r = r * 0.60
                x, y = cx + label_r * math.cos(angle), cy - label_r * math.sin(angle)
                p.setPen(QColor(theme.MUTED))
                p.drawText(QRectF(x - 24, y - 11, 48, 22), Qt.AlignmentFlag.AlignCenter, text)

        p.setPen(QColor(theme.TEXT))
        p.setFont(theme.num_font(max(r * 0.075, 10.0)))
        title_height = self._title_height()
        p.drawText(QRectF(0, cy - r - title_height - 1, self.width(), title_height), Qt.AlignmentFlag.AlignCenter,
                   self.title)
        p.end()
        return pixmap

    def paintEvent(self, event) -> None:
        if self._background is None:
            self._background = self._render_background()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.drawPixmap(0, 0, self._background)
        cx, cy, r = self._geometry()

        fraction = min(self.value / self.maximum, 1.0) if self.maximum else 0.0
        arc_r = r * 0.86
        arc_rect = QRectF(cx - arc_r, cy - arc_r, arc_r * 2, arc_r * 2)
        in_red = self.red_from is not None and self.value >= self.red_from
        p.setPen(QPen(QColor(theme.ERROR if in_red else self.color), max(r * 0.045, 3.0),
                      Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
        p.drawArc(arc_rect, int(START_ANGLE * 16), int(-SWEEP * fraction * 16))

        if self.peak > 0:
            peak_fraction = min(self.peak / self.maximum, 1.0)
            angle = math.radians(START_ANGLE - SWEEP * peak_fraction)
            p.setPen(QPen(QColor(theme.BRASS), 2.4))
            p.drawLine(QPointF(cx + r * 0.82 * math.cos(angle), cy - r * 0.82 * math.sin(angle)),
                       QPointF(cx + r * 0.92 * math.cos(angle), cy - r * 0.92 * math.sin(angle)))

        p.save()
        p.translate(cx, cy)
        p.rotate(-(START_ANGLE - SWEEP * fraction))
        needle = QPolygonF([QPointF(-r * 0.10, -r * 0.018), QPointF(r * 0.76, -r * 0.004),
                            QPointF(r * 0.76, r * 0.004), QPointF(-r * 0.10, r * 0.018)])
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.TEXT))
        p.drawPolygon(needle)
        p.restore()
        p.setBrush(QColor("#2A2F36"))
        p.setPen(QPen(QColor(theme.TEXT), 1.2))
        p.drawEllipse(QPointF(cx, cy), r * 0.055, r * 0.055)

        p.setPen(QColor(theme.TEXT))
        p.setFont(theme.num_font(max(r * 0.20, 11.0), bold=True))
        p.drawText(QRectF(cx - r * 0.55, cy + r * 0.28, r * 1.1, r * 0.30), Qt.AlignmentFlag.AlignCenter,
                   fr_number(self.value, self.decimals))
        p.setPen(QColor(theme.MUTED))
        p.setFont(theme.ui_font(max(r * 0.075, 7.5)))
        p.drawText(QRectF(cx - r * 0.5, cy + r * 0.56, r, r * 0.15), Qt.AlignmentFlag.AlignCenter, self.unit)
        if self.peak > 0:
            p.setPen(QColor(theme.BRASS))
            p.setFont(theme.num_font(max(r * 0.07, 7.5)))
            p.drawText(QRectF(cx - r * 0.5, cy + r * 0.70, r, r * 0.15), Qt.AlignmentFlag.AlignCenter,
                       f"max {fr_number(self.peak, self.decimals)}")
        p.end()


def fr_number(value: float, decimals: int) -> str:
    text = f"{value:,.{decimals}f}"
    return text.replace(",", " ").replace(".", ",")


class Led(QWidget):
    """Témoin qui s'allume à chaque impulsion reçue et s'éteint progressivement."""

    def __init__(self, color: str, parent=None) -> None:
        super().__init__(parent)
        self.color = color
        self.level = 0.0
        self.setFixedSize(14, 14)

    def flash(self) -> None:
        self.level = 1.0
        self.update()

    def decay(self) -> None:
        if self.level > 0.0:
            self.level = max(self.level - 0.12, 0.0)
            self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(theme.LINE), 1))
        color = QColor(self.color)
        off = QColor("#2A2F36")
        mixed = QColor(
            int(off.red() + (color.red() - off.red()) * self.level),
            int(off.green() + (color.green() - off.green()) * self.level),
            int(off.blue() + (color.blue() - off.blue()) * self.level),
        )
        p.setBrush(mixed)
        p.drawEllipse(QRectF(2, 2, 10, 10))
        p.end()


def card(title: str | None = None) -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName("Card")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(14, 12, 14, 12)
    layout.setSpacing(8)
    if title:
        label = QLabel(title)
        label.setObjectName("CardTitle")
        layout.addWidget(label)
    return frame, layout


class StatCard(QFrame):
    """Valeur clé : libellé, grand nombre coloré, précision en dessous."""

    def __init__(self, label: str, color: str, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.color = color
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(1)
        self.label = QLabel(label)
        self.label.setObjectName("Muted")
        self.value = QLabel("-")
        self.value.setFont(theme.num_font(21, bold=True))
        self.value.setStyleSheet(f"color: {color};")
        self.sub = QLabel(" ")
        self.sub.setObjectName("Faint")
        layout.addWidget(self.label)
        layout.addWidget(self.value)
        layout.addWidget(self.sub)

    def set(self, value: str, sub: str = " ", color: str | None = None) -> None:
        self.value.setText(value)
        self.sub.setText(sub or " ")
        if color:
            self.value.setStyleSheet(f"color: {color};")


class Banner(QFrame):
    """Bandeau d'avertissement avec une action facultative."""

    clicked = Signal()

    def __init__(self, text: str = "", action: str | None = None, error: bool = False, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("BannerError" if error else "Banner")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 8, 10, 8)
        self.label = QLabel(text)
        self.label.setWordWrap(True)
        self.label.setStyleSheet(f"color: {theme.ERROR if error else theme.BRASS};")
        layout.addWidget(self.label, 1)
        self.button: QPushButton | None = None
        if action:
            self.button = QPushButton(action)
            self.button.setProperty("kind", "ghost")
            self.button.clicked.connect(self.clicked)
            layout.addWidget(self.button)


def chip(text: str, color: str) -> QLabel:
    label = QLabel(text)
    set_chip(label, text, color)
    return label


def set_chip(label: QLabel, text: str, color: str) -> None:
    label.setText(text)
    rgb = theme.qcolor(color)
    label.setStyleSheet(f"color: {color}; background: rgba({rgb.red()},{rgb.green()},{rgb.blue()},28); "
                        f"border: 1px solid rgba({rgb.red()},{rgb.green()},{rgb.blue()},90); border-radius: 10px; "
                        f"padding: 2px 10px; font-weight: 600; font-size: 9pt;")


def page_header(title: str, subtitle: str = "") -> tuple[QHBoxLayout, QLabel, QLabel]:
    row = QHBoxLayout()
    column = QVBoxLayout()
    column.setSpacing(0)
    title_label = QLabel(title)
    title_label.setObjectName("PageTitle")
    sub_label = QLabel(subtitle)
    sub_label.setObjectName("PageSub")
    column.addWidget(title_label)
    column.addWidget(sub_label)
    row.addLayout(column)
    row.addStretch(1)
    return row, title_label, sub_label


class FrenchAxis(pg.AxisItem):
    """Axe avec virgule décimale."""

    def tickStrings(self, values, scale, spacing):
        return [text.replace(".", ",") for text in super().tickStrings(values, scale, spacing)]


def _style_axis(axis: pg.AxisItem, color: str | None = None) -> None:
    axis.setPen(pg.mkPen(theme.LINE))
    axis.setTextPen(pg.mkPen(color or theme.MUTED))
    axis.setTickFont(theme.num_font(8.5))


def line_pen(color: str, width: float = 2.0) -> pg.QtGui.QPen:
    return pg.mkPen(color=color, width=width)


class Plot(pg.PlotWidget):
    """Graphique à un ou deux axes verticaux, avec curseur qui suit la souris."""

    hovered = Signal(float)
    left = Signal()

    def __init__(self, x_label: str = "", y_label: str = "", y_color: str | None = None,
                 y2_label: str | None = None, y2_color: str | None = None, parent=None) -> None:
        sides = ("left", "bottom", "right") if y2_label else ("left", "bottom")
        axes = {side: FrenchAxis(side) for side in sides}
        super().__init__(parent=parent, axisItems=axes)
        self.setMinimumHeight(70)
        item = self.getPlotItem()
        item.hideButtons()
        item.setMenuEnabled(False)
        item.showGrid(x=True, y=True, alpha=0.13)
        item.setMouseEnabled(x=True, y=False)
        item.getViewBox().setDefaultPadding(0.02)
        self.setBackground(theme.PANEL)
        for side in ("left", "bottom"):
            _style_axis(item.getAxis(side))
        if x_label:
            item.setLabel("bottom", x_label, color=theme.MUTED)
        if y_label:
            item.setLabel("left", y_label, color=y_color or theme.MUTED)
            _style_axis(item.getAxis("left"), y_color)
        item.getAxis("left").setWidth(52)

        self.view2: pg.ViewBox | None = None
        if y2_label:
            self.view2 = pg.ViewBox()
            item.showAxis("right")
            axis = item.getAxis("right")
            item.scene().addItem(self.view2)
            axis.linkToView(self.view2)
            self.view2.setXLink(item)
            self.view2.setMouseEnabled(x=False, y=False)
            self.view2.setDefaultPadding(0.02)
            item.setLabel("right", y2_label, color=y2_color or theme.MUTED)
            _style_axis(axis, y2_color)
            axis.setWidth(52)
            item.getViewBox().sigResized.connect(self._sync_views)
            self._sync_views()

        self.cursor = pg.InfiniteLine(angle=90, movable=False, pen=pg.mkPen(theme.FAINT, width=1))
        self.cursor.hide()
        item.addItem(self.cursor, ignoreBounds=True)
        self.scene().sigMouseMoved.connect(self._mouse_moved)
        self.scene().sigMouseClicked.connect(self._mouse_clicked)

    def sizeHint(self) -> QSize:
        return QSize(300, 150)

    def _sync_views(self) -> None:
        self.view2.setGeometry(self.getPlotItem().getViewBox().sceneBoundingRect())
        self.view2.linkedViewChanged(self.getPlotItem().getViewBox(), self.view2.XAxis)

    def _mouse_moved(self, position) -> None:
        view = self.getPlotItem().getViewBox()
        if view.sceneBoundingRect().contains(position):
            x = view.mapSceneToView(position).x()
            self.show_cursor(x)
            self.hovered.emit(x)

    def _mouse_clicked(self, event) -> None:
        if event.double():
            self.fit()

    def show_cursor(self, x: float) -> None:
        self.cursor.setPos(x)
        self.cursor.show()

    def leaveEvent(self, event) -> None:
        self.cursor.hide()
        self.left.emit()
        super().leaveEvent(event)

    def curve(self, color: str, width: float = 2.0, second: bool = False, **kwargs) -> pg.PlotDataItem:
        curve = pg.PlotDataItem(pen=line_pen(color, width), **kwargs)
        (self.view2 if second else self.getPlotItem()).addItem(curve)
        return curve

    def fit(self) -> None:
        self.getPlotItem().getViewBox().autoRange()
        if self.view2 is not None:
            self.view2.enableAutoRange(axis=pg.ViewBox.YAxis)
            self.view2.autoRange()

    def fit_y2_from_zero(self, maximum: float) -> None:
        if self.view2 is not None:
            self.view2.setYRange(0, max(maximum, 1e-3) * 1.08, padding=0)


class PlotCard(QFrame):
    """Graphique dans sa carte, avec titre et lecture des valeurs sous le curseur."""

    def __init__(self, title: str, plot: Plot, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.plot = plot
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 8)
        layout.setSpacing(4)
        header = QHBoxLayout()
        self.title = label = QLabel(title)
        label.setObjectName("CardTitle")
        self.readout = QLabel("")
        self.readout.setObjectName("Readout")
        self.readout.setTextFormat(Qt.TextFormat.RichText)
        header.addWidget(label)
        header.addStretch(1)
        header.addWidget(self.readout)
        layout.addLayout(header)
        layout.addWidget(plot, 1)
