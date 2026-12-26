"""Sauvegarde complète : réglages, plan de montage et tous les tirs, dans un seul zip.

Pour changer de PC ou se protéger d'une panne. La restauration ajoute les tirs absents sans jamais
écraser un tir déjà présent, et rend les réglages de la sauvegarde.
"""
from __future__ import annotations

import json
import shutil
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import APP_VERSION
from .config import Config

MARKER = "sauvegarde_banc.txt"


def backup_name(now: datetime | None = None) -> str:
    return f"sauvegarde_banc_{(now or datetime.now()).strftime('%Y-%m-%d_%H%M')}.zip"


def write_backup(dest: Path, cfg: Config, library: Path) -> tuple[Path, int]:
    """Écrit la sauvegarde ; renvoie son chemin et le nombre de tirs sauvegardés."""
    runs = sorted(library.glob("*.json")) if library.exists() else []
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(MARKER, f"Sauvegarde du banc de puissance, logiciel {APP_VERSION}\n"
                                 f"Faite le {datetime.now():%d/%m/%Y à %H:%M}, {len(runs)} tirs.\n"
                                 "À restaurer depuis Réglages > Sauvegarde > Restaurer.\n")
        archive.writestr("reglages.json", json.dumps(cfg.to_dict(), indent=2, ensure_ascii=False))
        for run in runs:
            archive.write(run, f"tirs/{run.name}")
    return dest, len(runs)


@dataclass
class Restored:
    cfg: Config
    added: int
    skipped: int  # déjà présents, gardés tels quels


def read_backup_config(path: Path) -> tuple[Config, int]:
    """Réglages et nombre de tirs d'une sauvegarde. Lève ValueError si ce n'en est pas une."""
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if MARKER not in names or "reglages.json" not in names:
                raise ValueError("ce fichier n'est pas une sauvegarde du banc")
            cfg = Config.from_dict(json.loads(archive.read("reglages.json").decode("utf-8")))
    except (OSError, zipfile.BadZipFile, json.JSONDecodeError, TypeError) as exc:
        raise ValueError(f"sauvegarde illisible : {exc}") from exc
    return cfg, sum(1 for n in names if n.startswith("tirs/") and n.endswith(".json"))


def restore_backup(path: Path, library: Path) -> Restored:
    cfg, _ = read_backup_config(path)
    library.mkdir(parents=True, exist_ok=True)
    added = skipped = 0
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            if not (name.startswith("tirs/") and name.endswith(".json")):
                continue
            target = library / Path(name).name  # le nom seul : jamais de chemin venu du zip
            if target.exists():
                skipped += 1
                continue
            with archive.open(name) as source, open(target, "wb") as out:
                shutil.copyfileobj(source, out)
            added += 1
    return Restored(cfg, added, skipped)
