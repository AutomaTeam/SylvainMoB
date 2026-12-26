"""Historique des tirs enregistrés."""
from __future__ import annotations

import logging
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QHBoxLayout, QHeaderView, QLineEdit, QMessageBox, QPushButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from ..config import Config, library_dir
from ..setup_sheet import setup_summary
from ..storage import SavedRun, list_library, load_run, save_to_library
from . import theme
from .context import AppContext
from .recompute import count_text, recompute_runs, stale_runs
from .setup_dialog import SetupDialog
from .widgets import Banner, fr_number, page_header

QUALITY_COLORS = {"Bonne": theme.OK, "Moyenne": theme.WARN, "Faible": theme.ERROR}


class LibraryPage(QWidget):
    def __init__(self, ctx: AppContext, compare_callback) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self.compare_callback = compare_callback
        self.runs: list[SavedRun] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(10)
        header, _, self.subtitle = page_header("Historique", "")
        self.search = QLineEdit()
        self.search.setPlaceholderText("Rechercher : notes, gicleur, galets...")
        self.search.setFixedWidth(240)
        self.search.textChanged.connect(self._fill)
        header.addWidget(self.search)
        folder = QPushButton("Ouvrir le dossier")
        folder.setProperty("kind", "ghost")
        folder.clicked.connect(lambda: os.startfile(library_dir()) if os.name == "nt" else None)
        header.addWidget(folder)
        root.addLayout(header)

        self.stale_banner = Banner("", "Tout recalculer")
        self.stale_banner.clicked.connect(lambda: recompute_runs(self, self.ctx, stale_runs(self.ctx, self.runs)))
        self.stale_banner.hide()
        root.addWidget(self.stale_banner)

        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels(["Tir", "Date", "Puissance", "Couple", "Vitesse", "Régime", "Qualité",
                                              "Réglage", "Notes"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(False)
        head = self.table.horizontalHeader()
        head.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        head.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
        head.setSectionResizeMode(8, QHeaderView.ResizeMode.Stretch)
        self.table.cellDoubleClicked.connect(lambda row, _c: self.open_selected())
        self.table.itemSelectionChanged.connect(self._update_buttons)
        root.addWidget(self.table, 1)

        actions = QHBoxLayout()
        self.open_button = QPushButton("Ouvrir")
        self.open_button.setProperty("kind", "primary")
        self.open_button.clicked.connect(self.open_selected)
        self.compare_button = QPushButton("Comparer la sélection")
        self.compare_button.clicked.connect(self.compare_selected)
        self.notes_button = QPushButton("Fiche réglage et notes...")
        self.notes_button.setToolTip("Corriger la fiche réglage d'un tir, par exemple si elle a été oubliée "
                                     "avant le tir.")
        self.notes_button.clicked.connect(self.edit_sheet)
        self.delete_button = QPushButton("Supprimer")
        self.delete_button.clicked.connect(self.delete_selected)
        for button in (self.open_button, self.compare_button, self.notes_button):
            actions.addWidget(button)
        actions.addStretch(1)
        actions.addWidget(self.delete_button)
        root.addLayout(actions)

        ctx.library_changed.connect(self.reload)
        ctx.config_changed.connect(self._update_stale_banner)
        self.reload()

    def reload(self) -> None:
        self.runs = list_library()
        count = len(self.runs)
        self.subtitle.setText(f"{count} tir{'s' if count > 1 else ''} enregistré{'s' if count > 1 else ''}, "
                              "toujours recalculables depuis les impulsions brutes")
        self._fill()
        self._update_stale_banner()

    def _update_stale_banner(self) -> None:
        stale = stale_runs(self.ctx, self.runs)
        count = len(stale)
        self.stale_banner.label.setText(
            f"{count_text(count)} {'ont' if count > 1 else 'a'} été calculé{'s' if count > 1 else ''} avec d'autres "
            "réglages du banc que les réglages actuels (rouleau, corrections...) : leurs puissances ne se comparent "
            "pas aux tirs récents.")
        self.stale_banner.setVisible(count > 0)

    def _fill(self) -> None:
        query = self.search.text().strip().lower()
        shown = [r for r in self.runs if not query or query in r.notes.lower() or query in r.name.lower()
                 or query in setup_summary(r.setup).lower()]
        self.table.setRowCount(len(shown))
        for row, run in enumerate(shown):
            summary = run.summary
            name = run.name.replace("tir_dyno_", "") + ("  (simulé)" if run.simulated else "")
            values = [name, run.date,
                      f"{fr_number(summary.get('peak_power', 0), 2)} ch",
                      f"{fr_number(summary.get('peak_torque', 0), 2)} N·m",
                      f"{fr_number(summary.get('max_speed', 0), 1)} km/h",
                      f"{fr_number(summary.get('max_rpm', 0), 0)} tr/min",
                      summary.get("quality", ""), setup_summary(run.setup) if run.setup else "", run.notes]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setData(Qt.ItemDataRole.UserRole, str(run.path))
                self.table.setItem(row, column, item)
            # La fiche complète ne tient pas dans la colonne
            self.table.item(row, 7).setToolTip(setup_summary(run.setup) if run.setup else "")
            self.table.item(row, 2).setForeground(theme.qcolor(theme.POWER))
            self.table.item(row, 3).setForeground(theme.qcolor(theme.TORQUE))
            self.table.item(row, 6).setForeground(theme.qcolor(QUALITY_COLORS.get(summary.get("quality"), theme.MUTED)))
            if run.simulated:
                self.table.item(row, 0).setForeground(theme.qcolor(theme.BRASS))
        self._update_buttons()

    def _selected_paths(self) -> list[str]:
        rows = sorted({index.row() for index in self.table.selectedIndexes()})
        return [self.table.item(row, 0).data(Qt.ItemDataRole.UserRole) for row in rows]

    def _update_buttons(self) -> None:
        count = len(self._selected_paths())
        self.open_button.setEnabled(count == 1)
        self.notes_button.setEnabled(count == 1)
        self.compare_button.setEnabled(count >= 1)
        self.delete_button.setEnabled(count >= 1)

    def open_selected(self) -> None:
        paths = self._selected_paths()
        if not paths:
            return
        try:
            self.ctx.open_run(load_run(paths[0]))
        except Exception as exc:
            logging.exception("Tir %s illisible", paths[0])
            QMessageBox.warning(self, "Tir illisible", f"Ce tir n'a pas pu être recalculé.\n\n{exc}")
            return
        self.ctx.navigate.emit("analysis")

    def compare_selected(self) -> None:
        self.compare_callback(self._selected_paths())
        self.ctx.navigate.emit("compare")

    def edit_sheet(self) -> None:
        paths = self._selected_paths()
        if len(paths) != 1:
            return
        try:
            run = load_run(paths[0])
        except Exception as exc:
            logging.exception("Tir %s illisible", paths[0])
            QMessageBox.warning(self, "Tir illisible", f"Ce tir n'a pas pu être lu.\n\n{exc}")
            return
        dialog = SetupDialog(run.setup, self, f"Fiche du tir {run.name.replace('tir_dyno_', '')}", notes=run.notes)
        if dialog.exec():
            run.setup, run.notes = dialog.setup(), dialog.notes()
            try:
                save_to_library(run, run.analyse(), Config.from_dict(run.config), run.path.parent)
            except Exception as exc:
                logging.exception("Fiche du tir %s non enregistrée", paths[0])
                QMessageBox.warning(self, "Fiche non enregistrée", f"La fiche n'a pas pu être enregistrée.\n\n{exc}")
                return
            if self.ctx.run is not None and self.ctx.run.path == run.path:
                self.ctx.run.setup, self.ctx.run.notes = run.setup, run.notes
                self.ctx.run_opened.emit()
            self.ctx.library_changed.emit()

    def delete_selected(self) -> None:
        paths = self._selected_paths()
        if not paths:
            return
        count = len(paths)
        answer = QMessageBox.question(self, "Supprimer", f"Supprimer définitivement {count} tir{'s' if count > 1 else ''} "
                                      "de l'historique ?\n\nLes CSV déjà enregistrés sur le Bureau ne sont pas touchés.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        for path in paths:
            try:
                os.remove(path)
            except OSError as exc:
                QMessageBox.warning(self, "Suppression impossible", str(exc))
        self.ctx.library_changed.emit()
