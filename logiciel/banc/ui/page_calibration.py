"""Étalonnage de l'inertie du rouleau par masse tombante."""
from __future__ import annotations

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton,
                               QTableWidget, QTableWidgetItem, QVBoxLayout)

from ..processing import DropResult, RunRecorder, inertia_from_drop
from . import theme
from .context import AppContext
from .page_settings import _double
from .widgets import fr_number

SIMULATED_DROP_HEIGHT_M = 1.5
TARGET_DROPS = 3
GOOD_SPREAD_PCT = 3.0

INSTRUCTIONS = (
    "<b>1.</b> Retirer la mobylette du rouleau.<br>"
    "<b>2.</b> Enrouler une ficelle sur l'axe du rouleau, y accrocher une masse connue (5 à 10 kg, pesée) "
    "à environ 1,5 m du sol. L'axe vaut mieux que le rouleau : plus de tours, donc plus de mesures.<br>"
    "<b>3.</b> Cliquer sur <b>Démarrer un lâcher</b>, lâcher la masse sans élan, laisser le rouleau ralentir "
    "seul une dizaine de secondes, puis cliquer sur <b>Terminer</b>. Une fois la masse au sol, la ficelle "
    "doit pendre librement.<br>"
    "<b>4.</b> Recommencer trois fois : le logiciel fait la moyenne et vérifie que les lâchers concordent."
)


class CalibrationDialog(QDialog):
    def __init__(self, ctx: AppContext, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.results: list[DropResult] = []
        self.start_us: int | None = None
        self.measured: float | None = None
        self.setWindowTitle("Mesurer l'inertie du rouleau")
        self.setMinimumWidth(640)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        intro = QLabel(INSTRUCTIONS)
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(intro)

        form = QFormLayout()
        form.setHorizontalSpacing(16)
        self.mass = _double(0.1, 100.0, 3, "kg")
        self.mass.setValue(5.0)
        self.diameter = _double(1.0, 1000.0, 1, "mm")
        self.diameter.setValue(ctx.cfg.shaft_diameter_mm or 30.0)
        self.diameter.setToolTip("Diamètre sur lequel la ficelle est enroulée, mesuré au milieu de son épaisseur.")
        form.addRow("Masse accrochée", self.mass)
        form.addRow("Diamètre d'enroulement de la ficelle", self.diameter)
        layout.addLayout(form)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Lâcher", "Inertie", "Accélération", "Ralentissement", "Frottement",
                                              "Mesures"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setMinimumHeight(140)
        layout.addWidget(self.table)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        buttons = QHBoxLayout()
        self.go_button = QPushButton("Démarrer un lâcher")
        self.go_button.setProperty("kind", "primary")
        self.go_button.clicked.connect(self.toggle)
        clear = QPushButton("Effacer")
        clear.setProperty("kind", "ghost")
        clear.clicked.connect(self.clear)
        self.use_button = QPushButton("Utiliser cette inertie")
        self.use_button.setEnabled(False)
        self.use_button.clicked.connect(self.use)
        close = QPushButton("Fermer")
        close.clicked.connect(self.reject)
        buttons.addWidget(self.go_button)
        buttons.addWidget(clear)
        buttons.addStretch(1)
        buttons.addWidget(self.use_button)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self._refresh()

    @property
    def recording(self) -> bool:
        return self.start_us is not None

    def toggle(self) -> None:
        if self.recording:
            self.finish()
        else:
            self.start()

    def start(self) -> None:
        ctx = self.ctx
        if not ctx.link.connected:
            QMessageBox.information(self, "Pas de connexion", "Connectez d'abord l'UNO depuis le tableau de bord, "
                                                              "ou le simulateur pour essayer.")
            return
        if ctx.recorder.state == RunRecorder.RECORDING:
            QMessageBox.information(self, "Tir en cours", "Arrêtez d'abord le tir en cours.")
            return
        ctx.recorder.cancel()
        ctx.calibrating = True
        self.start_us = int(ctx.link.store.latest_us)
        virtual = ctx.link.virtual
        if virtual is not None:
            virtual.bench.start_drop(self.mass.value(), self.diameter.value() / 2000.0, SIMULATED_DROP_HEIGHT_M)
        self.mass.setEnabled(False)
        self.diameter.setEnabled(False)
        self.go_button.setText("Terminer ce lâcher")
        self._set_status("Lâchez la masse. Quand le rouleau a ralenti une dizaine de secondes, cliquez sur Terminer.",
                         theme.BRASS)

    def finish(self) -> None:
        ctx = self.ctx
        _, t_r = ctx.link.store.window(self.start_us, int(ctx.link.store.latest_us))
        self._stop_recording()
        try:
            result = inertia_from_drop(t_r, ctx.cfg.pulses_per_rev, self.mass.value(), self.diameter.value())
        except ValueError as exc:
            self._set_status(str(exc), theme.ERROR)
            return
        self.results.append(result)
        self._refresh()
        if result.warning:
            self._set_status(result.warning, theme.WARN)

    def _stop_recording(self) -> None:
        self.start_us = None
        self.ctx.calibrating = False
        virtual = self.ctx.link.virtual
        if virtual is not None:
            virtual.bench.reconnect_engine()
        self.mass.setEnabled(True)
        self.diameter.setEnabled(True)
        self.go_button.setText("Démarrer un lâcher")

    def clear(self) -> None:
        self.results.clear()
        self._refresh()

    def mean_inertia(self) -> float | None:
        return float(np.mean([r.inertia for r in self.results])) if self.results else None

    def spread_pct(self) -> float | None:
        if len(self.results) < 2:
            return None
        values = np.array([r.inertia for r in self.results])
        return float(values.std(ddof=1) / values.mean() * 100.0)

    def _refresh(self) -> None:
        self.table.setRowCount(len(self.results))
        for row, r in enumerate(self.results):
            cells = [str(row + 1), f"{fr_number(r.inertia, 4)} kg·m²", f"{fr_number(r.alpha_up, 2)} rad/s²",
                     f"{fr_number(r.alpha_down, 3)} rad/s²", f"{fr_number(r.friction_nm, 3)} N·m",
                     f"{r.points_up} + {r.points_down}"]
            for column, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(row, column, item)

        mean = self.mean_inertia()
        self.use_button.setEnabled(mean is not None)
        if mean is None:
            self._set_status("Aucun lâcher pour le moment.", theme.MUTED)
            return
        spread = self.spread_pct()
        if spread is None:
            self._set_status(f"Inertie : {fr_number(mean, 4)} kg·m². Faites encore {TARGET_DROPS - 1} lâchers pour "
                             "vérifier qu'ils concordent.", theme.BRASS)
        elif spread > GOOD_SPREAD_PCT:
            self._set_status(f"Inertie moyenne : {fr_number(mean, 4)} kg·m², mais les lâchers diffèrent de "
                             f"{fr_number(spread, 1)} %. Refaites-en un ou deux, sans élan au départ.", theme.WARN)
        else:
            remaining = max(TARGET_DROPS - len(self.results), 0)
            more = f" Encore {remaining} lâcher conseillé." if remaining else ""
            self._set_status(f"Inertie moyenne : {fr_number(mean, 4)} kg·m², lâchers concordants à "
                             f"{fr_number(spread, 1)} % près.{more}", theme.OK)

    def _set_status(self, text: str, color: str) -> None:
        self.status.setText(text)
        self.status.setStyleSheet(f"color: {color};")

    def use(self) -> None:
        self.measured = self.mean_inertia()
        if self.measured:
            QMessageBox.information(
                self, "Inertie mesurée",
                f"L'inertie mesurée ({fr_number(self.measured, 4)} kg·m²) remplace celle des réglages.\n\n"
                "Elle comprend tout ce qui tourne avec le rouleau. La roue arrière de la mobylette n'y est pas : "
                "si vous l'estimez, indiquez-la dans « Inertie additionnelle ».")
            self.accept()

    def reject(self) -> None:
        if self.recording:
            self._stop_recording()
        super().reject()
