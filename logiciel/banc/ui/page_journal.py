"""Journal de réglage : les réglages essayés pendant une séance, le meilleur, et l'essai suivant."""
from __future__ import annotations

import logging
import os
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from ..journal import Journal, build_journal, run_datetime, sessions
from ..storage import SavedRun
from ..tuning import ADVICE_LEVELS
from . import theme
from .context import AppContext
from .page_analysis import ADVICE_COLORS
from .page_compare import VERDICT_COLORS, mean_text
from .recompute import count_text, recompute_runs, stale_runs
from .setup_dialog import SetupDialog
from .widgets import Banner, Plot, PlotCard, card, chip, fr_number, page_header

ALL_DAYS = "tout"


class JournalPage(QWidget):
    def __init__(self, ctx: AppContext, compare_callback) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self.compare_callback = compare_callback
        self._cache: dict[str, object] = {}
        self._stale: list[SavedRun] = []
        self._items: list[tuple[Plot, object]] = []
        self._runs: list[SavedRun] = []
        self._source_chosen = False
        self._dirty = True
        self.journal = Journal()

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(10)
        header, _, _ = page_header("Journal de réglage",
                                   "Les réglages essayés pendant la séance, dans l'ordre, et ce qu'ils ont donné.")
        self.source = QComboBox()
        self.source.addItem("Tirs réels", False)
        self.source.addItem("Tirs simulés", True)
        self.source.activated.connect(self._source_activated)
        header.addWidget(self.source)
        self.session = QComboBox()
        self.session.setMinimumWidth(190)
        self.session.activated.connect(lambda _index: self.refresh())
        header.addWidget(self.session)
        self.setup_button = QPushButton("Fiche réglage...")
        self.setup_button.setToolTip("Ce qui est monté sur la mobylette pour les prochains tirs.")
        self.setup_button.clicked.connect(self.edit_setup)
        header.addWidget(self.setup_button)
        self.compare_button = QPushButton("Comparer ces tirs")
        self.compare_button.setToolTip("Ouvre les tirs de la séance dans la page Comparaison, groupés par réglage.")
        self.compare_button.clicked.connect(self.compare_session)
        header.addWidget(self.compare_button)
        self.pdf_button = QPushButton("Rapport PDF")
        self.pdf_button.setToolTip("Toute la séance en un PDF sur le Bureau : réglages essayés, meilleur réglage, "
                                   "courbes superposées, tirs un par un.")
        self.pdf_button.clicked.connect(self.export_session)
        header.addWidget(self.pdf_button)
        root.addLayout(header)

        self.banner = Banner("", "Recalculer avec le banc actuel")
        self.banner.clicked.connect(self.recompute_stale)
        self.banner.hide()
        root.addWidget(self.banner)

        top = QHBoxLayout()
        top.setSpacing(12)
        best_frame, best_layout = card("Meilleur réglage")
        self.best_title = QLabel("")
        self.best_title.setWordWrap(True)
        self.best_title.setStyleSheet(f"color: {theme.BRASS}; font-size: 12pt; font-weight: 600;")
        best_layout.addWidget(self.best_title)
        self.best_detail = QLabel("")
        self.best_detail.setObjectName("Muted")
        self.best_detail.setWordWrap(True)
        best_layout.addWidget(self.best_detail)
        best_layout.addStretch(1)
        top.addWidget(best_frame, 1)
        next_frame, next_layout = card("Prochain essai")
        self.next_body = QVBoxLayout()
        self.next_body.setSpacing(8)
        next_layout.addLayout(self.next_body)
        next_layout.addStretch(1)
        top.addWidget(next_frame, 1)
        root.addLayout(top)

        self.power_plot = Plot("Tir de la séance", "Puissance max (ch)", theme.POWER)
        self.accel_plot = Plot("Tir de la séance", "Temps (s)", theme.SPEED)
        self.accel_plot.setXLink(self.power_plot)
        self.accel_card = PlotCard("Accélération", self.accel_plot)
        plots = QHBoxLayout()
        plots.setSpacing(12)
        plots.addWidget(PlotCard("Puissance maxi, tir par tir", self.power_plot), 1)
        plots.addWidget(self.accel_card, 1)
        root.addLayout(plots, 2)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Réglage", "Changé", "Tirs", "Puissance max", "Accélération", "Bilan"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.setShowGrid(False)
        head = self.table.horizontalHeader()
        head.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        head.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        head.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setMinimumHeight(140)
        root.addWidget(self.table, 1)
        self.note = QLabel("")
        self.note.setObjectName("Faint")
        self.note.setWordWrap(True)
        root.addWidget(self.note)

        ctx.library_changed.connect(self._invalidate)
        ctx.config_changed.connect(self._invalidate)

    # --- Mise à jour paresseuse : seulement quand la page est affichée -----------

    def _invalidate(self) -> None:
        self._dirty = True
        if self.isVisible():
            self.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._dirty:
            self.refresh()

    def _source_activated(self, _index: int) -> None:
        self._source_chosen = True
        self.refresh()

    def _fill_choices(self) -> list[SavedRun]:
        """Tirs réels ou simulés, puis la séance (un jour) choisie ; renvoie les tirs retenus."""
        runs = self.ctx.library_runs()
        if not self._source_chosen:
            # Par défaut les tirs réels ; les tirs simulés seulement s'il n'y a encore qu'eux
            simulated = bool(runs) and all(run.simulated for run in runs)
            self.source.setCurrentIndex(1 if simulated else 0)
        simulated = bool(self.source.currentData())
        runs = [run for run in runs if run.simulated == simulated]

        previous = self.session.currentData()
        newest_was_shown = self.session.currentIndex() <= 0
        self.session.clear()
        days = sessions(runs)
        for day, count in days:
            self.session.addItem(f"Séance du {day:%d/%m/%Y} · {count} tir{'s' if count > 1 else ''}", day)
        if len(days) > 1:
            self.session.addItem(f"Toutes les séances · {len(runs)} tirs", ALL_DAYS)
        if not days:
            self.session.addItem("Aucune séance", None)
        index = self.session.findData(previous) if previous is not None else -1
        # Un nouveau jour de tirs prend la place du plus récent s'il était affiché
        self.session.setCurrentIndex(0 if newest_was_shown or index < 0 else index)
        chosen = self.session.currentData()
        if chosen is None:
            return []
        if chosen == ALL_DAYS:
            return runs
        return [run for run in runs if run_datetime(run).date() == chosen]

    def _analysed(self, run: SavedRun):
        try:
            key = f"{run.path}|{run.path.stat().st_mtime}"
        except (AttributeError, OSError):
            return None
        if key not in self._cache:
            try:
                self._cache[key] = run.analyse()
            except Exception:
                logging.exception("Tir %s impossible à recalculer", run.name)
                self._cache[key] = None
        return self._cache[key]

    def refresh(self) -> None:
        self._dirty = False
        self._runs = self._fill_choices()
        entries = [(run, result) for run in self._runs if (result := self._analysed(run)) is not None]
        self.journal = journal = build_journal(entries, self.ctx.cfg.current_setup, self.ctx.cfg.transmission)
        self.compare_button.setEnabled(bool(journal.runs))
        self.pdf_button.setEnabled(bool(journal.runs))
        messages = list(journal.warnings)
        self._stale = stale_runs(self.ctx, [entry.run for entry in journal.runs])
        if self._stale and not any("même rouleau" in text for text in messages):
            messages.append(f"{count_text(len(self._stale))} de cette séance "
                            f"{'ont' if len(self._stale) > 1 else 'a'} été calculé{'s' if len(self._stale) > 1 else ''} "
                            "avec d'autres réglages du banc que les réglages actuels.")
        self.banner.label.setText(" ".join(messages))
        self.banner.button.setVisible(bool(self._stale))
        self.banner.setVisible(bool(messages))

        if journal.best is not None or journal.runs:
            self.best_title.setText(journal.best_title)
            self.best_title.setToolTip(journal.steps[journal.best].label if journal.best is not None else "")
            self.best_detail.setText(journal.best_detail)
        else:
            self.best_title.setText("Aucun tir")
            self.best_detail.setText("Les tirs enregistrés apparaîtront ici, groupés par fiche réglage.")
        self._show_next_steps()
        self._show_plots()
        self._show_table()

    def _show_next_steps(self) -> None:
        while self.next_body.count():
            item = self.next_body.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                layout = item.layout()
                while layout.count():
                    child = layout.takeAt(0)
                    if child.widget():
                        child.widget().deleteLater()
        for advice in self.journal.next_steps:
            head = QHBoxLayout()
            head.addWidget(chip(ADVICE_LEVELS[advice.level], ADVICE_COLORS[advice.level]))
            title = QLabel(advice.title)
            title.setStyleSheet("font-weight: 600;")
            title.setWordWrap(True)
            head.addWidget(title, 1)
            self.next_body.addLayout(head)
            detail = QLabel(advice.detail)
            detail.setObjectName("Muted")
            detail.setWordWrap(True)
            self.next_body.addWidget(detail)

    def _show_plots(self) -> None:
        for plot, item in self._items:
            plot.getPlotItem().removeItem(item)
        self._items.clear()
        journal = self.journal
        window = journal.window
        self.accel_card.findChild(QLabel, "CardTitle").setText(
            f"Accélération de {fr_number(window[0], 0)} à {fr_number(window[1], 0)} km/h" if window
            else "Accélération")
        for plot, metric in ((self.power_plot, "power"), (self.accel_plot, "accel")):
            points = [(e.number, e.result.peak_power if metric == "power" else e.accel_s, e.step)
                      for e in journal.runs]
            points = [p for p in points if p[1] is not None]
            if not points:
                continue
            # Fil chronologique discret, puis un point par tir à la couleur de son réglage
            line = plot.curve(theme.FAINT, 1.0)
            line.setData([p[0] for p in points], [p[1] for p in points])
            self._items.append((plot, line))
            scatter = pg.ScatterPlotItem(
                x=[p[0] for p in points], y=[p[1] for p in points], size=10, pen=pg.mkPen(theme.PANEL, width=1),
                brush=[pg.mkBrush(theme.RUN_COLORS[p[2] % len(theme.RUN_COLORS)]) for p in points])
            plot.getPlotItem().addItem(scatter)
            self._items.append((plot, scatter))
            values = [p[1] for p in points]
            low, high = min(values), max(values)
            margin = max((high - low) * 0.25, abs(high) * 0.03, 1e-3)
            plot.getPlotItem().getViewBox().setRange(xRange=(0.5, len(journal.runs) + 0.5),
                                                      yRange=(low - margin, high + margin), padding=0)

    def _show_table(self) -> None:
        journal = self.journal
        window = journal.window
        self.table.setHorizontalHeaderItem(4, QTableWidgetItem(
            f"{fr_number(window[0], 0)} → {fr_number(window[1], 0)} km/h" if window else "Accélération"))
        self.table.setRowCount(len(journal.steps))
        for row, step in enumerate(journal.steps):
            marks = (" ★ meilleur" if row == journal.best else "") + (" · monté" if row == journal.current else "")
            name = QTableWidgetItem(f"● {step.number}. {step.short}{marks}")
            name.setForeground(theme.qcolor(theme.RUN_COLORS[row % len(theme.RUN_COLORS)]))
            name.setToolTip(step.label)
            self.table.setItem(row, 0, name)
            if step.parent is None:
                changed = QTableWidgetItem("départ")
                changed.setForeground(theme.qcolor(theme.FAINT))
            else:
                changed = QTableWidgetItem(f"depuis {step.parent + 1} : " + " ; ".join(step.changes))
                changed.setToolTip("\n".join(step.changes))
            self.table.setItem(row, 1, changed)
            self.table.setItem(row, 2, QTableWidgetItem(str(step.group.n)))
            self.table.setItem(row, 3, QTableWidgetItem(mean_text(step.group.values("peak_power"), "ch")))
            self.table.setItem(row, 4, QTableWidgetItem(mean_text(step.group.values("accel_s"), "s")))
            if step.parent is None:
                verdict = QTableWidgetItem("référence")
                verdict.setForeground(theme.qcolor(theme.FAINT))
            else:
                verdict = QTableWidgetItem(step.verdict)
                verdict.setForeground(theme.qcolor(VERDICT_COLORS.get(step.status, theme.FAINT)))
                verdict.setToolTip("\n".join(v.text for v in (step.power, step.accel) if v))
            self.table.setItem(row, 5, verdict)
        self.note.setText("Chaque réglage est comparé à celui d'où l'on vient (« depuis N »). Le meilleur se juge sur "
                          "le temps d'accélération quand il est mesuré, sinon sur la puissance maxi, et seulement "
                          "parmi les réglages qui ont au moins 2 tirs." if journal.steps else "")

    # --- Actions -------------------------------------------------------------------

    def export_session(self, path: Path | None = None) -> Path | None:
        """Rapport PDF de la séance affichée, sur le Bureau. Renvoie son chemin."""
        from ..config import desktop_dir
        from ..session_report import export_session_pdf

        chosen = self.session.currentData()
        day = f"séance du {chosen:%d/%m/%Y}" if hasattr(chosen, "strftime") else "toutes les séances"
        if path is None:
            stamp = f"{chosen:%Y-%m-%d}" if hasattr(chosen, "strftime") else "toutes"
            path = desktop_dir() / f"seance_{stamp}{'_simulee' if self.source.currentData() else ''}.pdf"
        try:
            export_session_pdf(path, self.journal, self.ctx.cfg.vehicle_name, day, bool(self.source.currentData()))
        except OSError as exc:
            QMessageBox.warning(self, "Rapport de séance", f"Écriture impossible :\n{exc}")
            return None
        self.ctx.toast.emit(f"Rapport de séance enregistré sur le Bureau : {path.name}")
        if os.name == "nt" and not getattr(self, "no_open", False):
            os.startfile(path)
        return path

    def edit_setup(self) -> None:
        dialog = SetupDialog(self.ctx.cfg.current_setup, self)
        if dialog.exec():
            self.ctx.cfg.current_setup = dialog.setup()
            self.ctx.save_config()

    def recompute_stale(self) -> None:
        recompute_runs(self, self.ctx, self._stale)

    def compare_session(self) -> None:
        self.compare_callback([str(entry.run.path) for entry in self.journal.runs])
        self.ctx.navigate.emit("compare")
