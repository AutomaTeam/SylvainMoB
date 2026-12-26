"""Mode démo : deux séances de réglage simulées, pour montrer le logiciel « après une vingtaine de tirs ».

Tout se passe dans un dossier à part (%TEMP%\\BancPuissance_DEMO) : le vrai historique
(Documents\\BancPuissance\\tirs) et les vrais réglages ne sont jamais touchés.
"""
from __future__ import annotations

import os
import random
import shutil
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from . import config, simulator
from .config import Config, save_config
from .processing import analyse_run
from .storage import SavedRun, attach_engine_data, save_to_library

FOLDER = Path(tempfile.gettempdir()) / "BancPuissance_DEMO"

ORIGINE = {"carburetor": "Gurtner 12", "main_jet": "70", "needle": "clip 3", "rollers": "3 × 6 g",
           "torque_spring": "origine", "clutch": "ressorts origine", "exhaust": "origine",
           "spark_plug": "B7HS 0,5 mm", "tyre": "2,2 bar"}


def with_(**changes) -> dict:
    return {**ORIGINE, **changes}


# (jours avant aujourd'hui, heure, fiche, régime du variateur, puissance moteur relative, nombre de tirs, notes)
# Variateur : trop bas avec 6 g, bien calé avec 5 g, trop haut avec 4,5 g. Gicleur : 72 donne un peu plus.
SEANCES = [
    (3, "10:00", ORIGINE, 5200, 1.00, 3, "DÉMO · origine, moteur chaud"),
    (3, "10:40", with_(rollers="3 × 5 g"), 6400, 1.00, 3, "DÉMO · galets plus légers"),
    (3, "11:20", with_(rollers="3 × 4,5 g"), 7400, 1.00, 3, "DÉMO · encore plus légers"),
    (3, "12:00", with_(rollers="3 × 5 g"), 6400, 1.00, 1, "DÉMO · retour aux 5 g"),
    (0, "14:00", with_(rollers="3 × 5 g"), 6400, 1.00, 3, "DÉMO · référence du jour"),
    (0, "14:45", with_(rollers="3 × 5 g", main_jet="72"), 6400, 1.035, 3, "DÉMO · gicleur 72, bougie chocolat"),
    (0, "15:30", with_(rollers="3 × 5 g", main_jet="75"), 6400, 0.985, 3, "DÉMO · gicleur 75, bougie noire"),
]
# Richesse à pleine charge selon le gicleur principal (AFR ajoutés, positif = plus pauvre)
JET_LEAN = {"70": 0.45, "72": -0.3, "75": -1.25}
# Fiche préparée pour le prochain essai
MONTE = with_(rollers="3 × 5 g", main_jet="72", torque_spring="renforcé +10 %")


# À changer quand le contenu de la démo change : une démo d'une version précédente est alors refaite
DEMO_VERSION = "2.8"
MARKER = "version_demo.txt"


def enter(folder: Path = FOLDER, fresh: bool = False) -> None:
    """Redirige tous les fichiers du logiciel vers le dossier de démo."""
    marker = folder / MARKER
    try:
        stale = folder.exists() and marker.read_text(encoding="utf-8").strip() != DEMO_VERSION
    except OSError:
        stale = True
    if (fresh or stale) and folder.exists():
        shutil.rmtree(folder, ignore_errors=True)
    config.DEMO_DIR = folder
    folder.mkdir(parents=True, exist_ok=True)
    marker.write_text(DEMO_VERSION, encoding="utf-8")


def needs_runs() -> bool:
    return not any(config.library_dir().glob("*.json"))


def run_count(seances=SEANCES) -> int:
    return sum(s[5] for s in seances)


def generate(seances=SEANCES, progress=None) -> int:
    """Enregistre les tirs de démo dans l'historique ; progress(n) est appelé après chaque tir."""
    # Le banc de démo a les capteurs moteur du firmware 2.3 : thermocouple et sonde lambda (Spartan)
    cfg = Config(transmission="variateur", installation={"engine_temp_sensor": "max6675", "lambda_sensor": "spartan"})
    rng = random.Random(2026)
    base_torque = simulator.engine_torque
    today = datetime.now().replace(second=0, microsecond=0)
    count = 0
    for days, hour, setup, variator, strength, runs, notes in seances:
        h, m = (int(x) for x in hour.split(":"))
        start = (today - timedelta(days=days)).replace(hour=h, minute=m)
        for i in range(runs):
            # Dispersion d'un vrai banc : moteur un peu plus ou moins chaud, embrayage et variateur à ± 1 %
            k = strength * rng.gauss(1.0, 0.006)
            simulator.engine_torque = lambda rpm, throttle, k=k: base_torque(rpm, throttle) * k
            try:
                b, r, truth = simulator.simulate_run(
                    inertia=cfg.total_inertia, radius_m=cfg.roller_radius_m, seed=rng.randrange(10**6),
                    clutch_rpm=rng.gauss(3300, 40), variator_rpm=rng.gauss(variator, 50),
                    faults=simulator.SimFaults(missed_roller=0.01, false_roller=0.05, misfire=0.004))
            finally:
                simulator.engine_torque = base_torque
            when = start + timedelta(minutes=6 * i)
            # Gicleur 70 un peu pauvre en haut, 72 bien, 75 trop riche : comme les notes des séances
            lean = JET_LEAN.get(setup.get("main_jet", ""), 0.0)
            lambda_us, lambda_raw = simulator.simulate_lambda(truth, lean_offset=lean, seed=rng.randrange(10**6))
            temp_start = rng.gauss(104.0, 2.0)
            run = SavedRun(path=None, name=f"tir_dyno_{when:%Y-%m-%d_%H%M}", date=when.strftime("%d/%m/%Y %H:%M"),
                           notes=notes, t_b_us=b.tolist(), t_r_us=r.tolist(), setup=dict(setup),
                           lambda_us=lambda_us, lambda_raw=lambda_raw,
                           engine_temp=[round(temp_start, 1), round(temp_start + rng.gauss(14.0, 1.5), 1)])
            result = analyse_run(b, r, cfg)
            attach_engine_data(result, run, cfg)
            path = save_to_library(run, result, cfg)
            # L'historique se trie par date de fichier : celle du tir
            os.utime(path, (when.timestamp(), when.timestamp()))
            count += 1
            if progress:
                progress(count)
    cfg.current_setup = MONTE
    save_config(cfg)
    return count
