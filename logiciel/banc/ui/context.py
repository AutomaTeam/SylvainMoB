"""État partagé entre les pages : réglages, liaison, tir en cours d'affichage."""
from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from ..config import Config, app_data_dir, load_config, save_config
from ..health import HealthMonitor
from ..link import Link
from ..processing import RunRecorder, RunResult
from ..setup_sheet import clean_setup
from ..sounds import Sounds
from .. import storage
from ..storage import (SavedRun, attach_engine_data, read_table_file, run_stem, save_csv_to_desktop, save_excel_beside,
                       save_to_library)


class AppContext(QObject):
    config_changed = Signal()
    run_opened = Signal()
    library_changed = Signal()
    navigate = Signal(str)
    link_changed = Signal()
    toast = Signal(str)
    health_changed = Signal()  # alertes de la surveillance du montage
    wiring_changed = Signal()  # carte ou câblage annoncés par le firmware
    show_alerts = Signal()  # ouvrir le détail des alertes (page Dépannage)

    def __init__(self) -> None:
        super().__init__()
        self.cfg: Config = load_config()
        self.link = Link()
        self.recorder = RunRecorder()
        self.run: SavedRun | None = None
        self.result: RunResult | None = None
        self.source_name = ""
        self.calibrating = False  # pendant un étalonnage, le départ automatique d'un tir est suspendu
        self.health = HealthMonitor()
        self.sounds = Sounds(app_data_dir() / "sons")
        self._library: list[SavedRun] | None = None
        self.library_changed.connect(self._invalidate_library)

    def _invalidate_library(self) -> None:
        self._library = None

    def has_real_run(self) -> bool:
        """Un vrai tir (pas simulé) est-il dans l'historique ? Mémorisé jusqu'au prochain changement."""
        return any(not run.simulated for run in self.library_runs())

    def beep(self, name: str) -> None:
        self.sounds.enabled = self.cfg.sounds_enabled
        self.sounds.play(name)

    def open_alerts(self) -> None:
        self.navigate.emit("troubleshoot")
        self.show_alerts.emit()

    def library_runs(self) -> list[SavedRun]:
        """Instantané partagé en lecture seule jusqu'au signal library_changed."""
        if self._library is None:
            try:
                self._library = storage.list_library()
            except OSError:
                logging.exception("Lecture de l'historique impossible")
                return []
        return self._library.copy()

    def save_config(self) -> None:
        try:
            save_config(self.cfg)
        except OSError as exc:
            logging.exception("Réglages non enregistrés")
            self.toast.emit(f"Réglages non enregistrés : {exc}")
        self.config_changed.emit()

    def open_run(self, run: SavedRun, result: RunResult | None = None) -> None:
        self.run = run
        self.result = result or run.analyse()
        self.source_name = run.name
        self.run_opened.emit()

    def set_favorite(self, path: str | Path, favorite: bool) -> None:
        """Lève OSError ou ValueError si le fichier du tir ne peut pas être modifié."""
        storage.set_favorite(Path(path), favorite)
        if self.run is not None and self.run.path is not None and Path(self.run.path) == Path(path):
            self.run.favorite = favorite
        self.library_changed.emit()

    def open_table_file(self, path: str | Path) -> None:
        """Relit un fichier CSV ou Excel. Lève ValueError s'il n'est pas exploitable."""
        self.result = read_table_file(Path(path), self.cfg)
        self.run = None
        self.source_name = Path(path).name
        self.run_opened.emit()

    def store_finished_run(self, t_b, t_r, result: RunResult | None, simulated: bool, notes: str, link_lost: int,
                           resets_us: list[int], cfg: Config | None = None, lambda_us=(), lambda_raw=(),
                           engine_temp: list | None = None) -> tuple[SavedRun, str]:
        """Conserve le tir : impulsions brutes d'abord, puis CSV et classeur.

        Renvoie le tir et un message. Une erreur sur un fichier ne doit jamais faire perdre
        les autres, ni le tir qui reste ouvert dans le logiciel.
        """
        now = datetime.now()
        run = SavedRun(path=None, name=run_stem(now), date=now.strftime("%d/%m/%Y %H:%M"), notes=notes,
                       simulated=simulated, t_b_us=[int(x) for x in t_b], t_r_us=[int(x) for x in t_r],
                       link_lost=link_lost, resets_us=resets_us, setup=clean_setup(self.cfg.current_setup),
                       lambda_us=[int(x) for x in lambda_us], lambda_raw=[int(x) for x in lambda_raw],
                       engine_temp=list(engine_temp or []))
        cfg = cfg or self.cfg
        if result is not None:
            attach_engine_data(result, run, cfg)
        problems = []
        try:
            save_to_library(run, result, cfg)
        except OSError as exc:
            logging.exception("Bibliothèque des tirs inaccessible")
            problems.append(f"historique ({exc})")
        saved_name = ""
        if result is not None:
            try:
                csv_path = save_csv_to_desktop(run.name, result, cfg)
                saved_name = csv_path.name
                if cfg.also_xlsx:
                    save_excel_beside(csv_path, run, result, cfg)
            except OSError as exc:
                logging.exception("Écriture du CSV ou du classeur impossible")
                problems.append(f"fichiers sur le Bureau ({exc})")
        self.library_changed.emit()
        if problems:
            return run, "Attention, écriture impossible : " + ", ".join(problems)
        return run, f"Tir enregistré : {saved_name}" if saved_name else "Impulsions du tir enregistrées dans l'historique"
