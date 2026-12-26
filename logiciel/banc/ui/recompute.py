"""Recalcul groupé des tirs de l'historique avec les réglages actuels du banc (après une mesure d'inertie...)."""
from __future__ import annotations

import logging

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog, QWidget

from ..storage import SavedRun, bench_changed, recompute_run
from .context import AppContext


def stale_runs(ctx: AppContext, runs: list[SavedRun]) -> list[SavedRun]:
    """Les tirs à impulsions brutes calculés avec d'autres réglages du banc que les réglages actuels."""
    return [run for run in runs if run.path is not None and run.t_r_us and bench_changed(run.config, ctx.cfg)]


def count_text(count: int) -> str:
    return f"{count} tir{'s' if count > 1 else ''}"


def recompute_runs(parent: QWidget, ctx: AppContext, runs: list[SavedRun]) -> int:
    """Recalcule les tirs depuis leurs impulsions brutes ; renvoie le nombre de tirs recalculés."""
    if not runs:
        return 0
    dialog = QProgressDialog("Recalcul des tirs avec les réglages actuels du banc...", "", 0, len(runs), parent)
    dialog.setWindowTitle("Recalcul")
    dialog.setCancelButton(None)
    dialog.setWindowModality(Qt.WindowModality.WindowModal)
    dialog.setMinimumDuration(300)
    done, failed = 0, []
    for index, run in enumerate(runs, start=1):
        try:
            recompute_run(run, ctx.cfg)
            done += 1
            if ctx.run is not None and ctx.run.path == run.path:
                ctx.open_run(run)
        except Exception:
            logging.exception("Tir %s impossible à recalculer", run.name)
            failed.append(run.name.replace("tir_dyno_", ""))
        dialog.setValue(index)
        QApplication.processEvents()
    dialog.close()
    ctx.library_changed.emit()
    if failed:
        QMessageBox.warning(parent, "Recalcul incomplet", f"{count_text(len(failed))} n'ont pas pu être recalculés :\n"
                            + "\n".join(failed[:10]))
    else:
        ctx.toast.emit(f"{count_text(done)} recalculé{'s' if done > 1 else ''} avec les réglages actuels du banc")
    return done
