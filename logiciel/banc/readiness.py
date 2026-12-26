"""Feu vert avant un tir : tout ce qui rend un tir inutile ou incomparable, vérifié d'un coup d'œil.

Rien n'est bloquant : le tir reste possible, mais le tableau de bord dit ce qui le rendrait douteux.
"""
from __future__ import annotations

from dataclasses import dataclass

from .config import Config
from .engine_sensors import temperature_check
from .troubleshoot import Issue

REST_S = 90.0  # entre deux tirs, pour que le moteur retrouve la même température
ENGINE_RUNNING_RPM = 300.0
LEVEL_RANK = {"error": 0, "warn": 1, "todo": 2, "info": 3, "ok": 4}


@dataclass
class Check:
    key: str
    level: str  # "ok", "info", "todo" (à faire avant le tir), "warn", "error"
    text: str


def readiness(connected: bool, simulated: bool, alerts: list[Issue], rpm: float, since_last_run_s: float | None,
              cfg: Config, engine_temp_c: float | None = None, previous_temps=()) -> list[Check]:
    """Avec un thermocouple, la température du moteur remplace le décompte du repos entre deux tirs."""
    checks: list[Check] = []
    if not connected:
        return [Check("link", "error", "Arduino non connecté")]
    checks.append(Check("link", "ok", "Simulateur" if simulated else "UNO connecté"))

    errors = [a for a in alerts if a.level == "error"]
    if errors:
        checks.append(Check("montage", "error", f"Montage : {errors[0].title}"))
    elif alerts:
        checks.append(Check("montage", "warn", f"Montage : {alerts[0].title}"))
    else:
        checks.append(Check("montage", "ok", "Montage sans alerte"))

    if rpm < ENGINE_RUNNING_RPM:
        checks.append(Check("engine", "todo", "Moteur arrêté : démarrez-le"))
    else:
        checks.append(Check("engine", "ok", f"Moteur tourne ({rpm:.0f} tr/min)"))

    temperature = temperature_check(engine_temp_c, [t for t in previous_temps if t is not None])
    if temperature is not None:
        checks.append(Check("rest", *temperature))
    elif since_last_run_s is None:
        checks.append(Check("rest", "info", "Premier tir : moteur bien chaud ?"))
    elif since_last_run_s < REST_S:
        left = int(REST_S - since_last_run_s + 0.999)
        checks.append(Check("rest", "warn", f"Repos du moteur : encore {left // 60}:{left % 60:02d}"))
    else:
        checks.append(Check("rest", "ok", "Repos depuis le dernier tir"))

    if not simulated and not (cfg.roller_confirmed and cfg.inertia_measured):
        checks.append(Check("measure", "warn", "Puissance indicative : rouleau ou inertie à mesurer"))
    return checks


def overall(checks: list[Check]) -> str:
    return min((c.level for c in checks), key=lambda level: LEVEL_RANK[level], default="ok")
