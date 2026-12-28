"""Historique du plan de montage : annuler, rétablir, et ce qui a changé depuis la dernière vérification.

Un instantané du plan, c'est le montage décrit page Câblage plus les réglages qui le suivent
(aimants, étincelles par tour, anti-rebonds). Tout ici est sans interface, pour être testé seul.
"""
from __future__ import annotations

from .config import Config
from .installation import (
    AIR_SENSORS,
    AIR_VCC,
    ARDYNO_INPUTS,
    CABLES,
    ENGINES,
    LAMBDA_SENSORS,
    TEMP_SENSORS,
    PULLUP_TARGETS,
    ROLLER_SENSORS,
    ROLLER_SUPPLIES,
    SHIELDS,
    SPARK_PICKUPS,
    SPARK_SUPPLIES,
    Installation,
    ohms_text,
)

# Réglages qui accompagnent le plan : la page Câblage les modifie avec lui
PLAN_SETTINGS = ("pulses_per_rev", "sparks_per_rev", "blanking_bougie_us", "blanking_rouleau_us")
# Ce qu'une vérification guidée a validé : le câblage, pas les anti-rebonds qu'elle a pu faire corriger
CHECKED_SETTINGS = ("pulses_per_rev", "sparks_per_rev")
HISTORY_LIMIT = 100
ENGINE_SENSOR_KEYS = ("engine_temp_sensor", "lambda_sensor", "lambda_v_low", "lambda_afr_low", "lambda_v_high",
                      "lambda_afr_high")
MERGE_WITHIN_S = 1.5  # les crans successifs d'un même champ ne font qu'une étape d'annulation

LABELS = {
    "shield": "Carte utilisée", "shield_seen": "Carte ardyno détectée", "ardyno_input": "Capteur moteur de l'ardyno",
    "spark_pickup": "Capteur d'allumage", "spark_pin": "Fil bougie relié à", "opto_used": "PC817",
    "opto_pinout_pdf": "Broches du PC817 selon le PDF", "r1_ohm": "R1", "r3_ohm": "R3", "zener_v": "Zener",
    "r2_ohm": "R2", "r4_ohm": "R4", "spark_supply": "Alimentation de l'étage bougie",
    "spark_gnd_tied": "Masse de l'étage bougie reliée à l'UNO", "roller_sensor": "Capteur rouleau",
    "roller_supply": "Alimentation du capteur", "roller_supply_v": "Tension du capteur",
    "pullup_ohm": "Résistance de rappel", "pullup_to": "Rappel relié", "divider_top_ohm": "Pont, résistance en série",
    "divider_bottom_ohm": "Pont, résistance vers GND", "gap_mm": "Distance capteur - aimant",
    "roller_gnd_tied": "Masse du capteur reliée à l'UNO", "star_ground": "Masses en étoile",
    "roller_cable": "Câble du capteur", "cable_near_ht": "Câble près du fil de bougie",
    "uno_distance_cm": "Distance UNO - bougie", "plug_resistive": "Bougie antiparasite",
    "pc_on_mains": "PC sur le secteur", "usb_ferrite": "Ferrite USB", "engine": "Moteur",
    "idle_rpm": "Ralenti attendu", "engine_max_rpm": "Régime maximal", "bench_max_kmh": "Vitesse maximale",
    "air_sensor": "Capteur d'air", "air_vcc": "Alimentation du capteur d'air",
    "engine_temp_sensor": "Température moteur", "lambda_sensor": "Sonde lambda",
    "lambda_v_low": "Sonde lambda, tension basse", "lambda_afr_low": "Sonde lambda, AFR bas",
    "lambda_v_high": "Sonde lambda, tension haute", "lambda_afr_high": "Sonde lambda, AFR haut",
    "pulses_per_rev": "Aimants sur le rouleau", "sparks_per_rev": "Étincelles par tour",
    "blanking_bougie_us": "Anti-rebond bougie", "blanking_rouleau_us": "Anti-rebond rouleau",
}
CHOICES = {
    "shield": SHIELDS, "ardyno_input": ARDYNO_INPUTS,
    "spark_pickup": SPARK_PICKUPS, "spark_supply": SPARK_SUPPLIES, "roller_supply": ROLLER_SUPPLIES,
    "pullup_to": PULLUP_TARGETS, "roller_cable": CABLES, "air_sensor": AIR_SENSORS, "air_vcc": AIR_VCC,
    "engine_temp_sensor": TEMP_SENSORS, "lambda_sensor": {k: v.split(" :")[0] for k, v in LAMBDA_SENSORS.items()},
    "roller_sensor": {key: sensor.label.split(" (")[0] for key, sensor in ROLLER_SENSORS.items()},
    "engine": {key: label.split(" (")[0] for key, (label, _) in ENGINES.items()},
}
UNITS = {"zener_v": " V", "roller_supply_v": " V", "gap_mm": " mm", "uno_distance_cm": " cm", "idle_rpm": " tr/min",
         "engine_max_rpm": " tr/min", "bench_max_kmh": " km/h", "blanking_bougie_us": " µs",
         "blanking_rouleau_us": " µs", "lambda_v_low": " V", "lambda_v_high": " V"}


def snapshot(cfg: Config) -> dict:
    """Le plan et ses réglages, sous une forme comparable et enregistrable."""
    data = Installation.from_dict(cfg.installation).to_dict()
    for name in PLAN_SETTINGS:
        data[name] = getattr(cfg, name)
    return data


def restore(cfg: Config, state: dict) -> None:
    cfg.installation = Installation.from_dict(state).to_dict()
    for name in PLAN_SETTINGS:
        if name in state:
            setattr(cfg, name, type(getattr(cfg, name))(state[name]))


def _value_text(key: str, value) -> str:
    if isinstance(value, bool):
        return "oui" if value else "non"
    if key in CHOICES:
        return str(CHOICES[key].get(value, value))
    if key.endswith("_ohm"):
        return ohms_text(float(value)) if value else "absente"
    if isinstance(value, float):
        text = f"{value:.{2 if key.startswith('lambda_') else 1}f}".rstrip("0").rstrip(".").replace(".", ",")
    else:
        text = str(value)
    if key == "zener_v" and not value:
        return "absente"
    return text + UNITS.get(key, "")


def _same(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return abs(float(a) - float(b)) < 1e-9
    return a == b


def changes(before: dict, after: dict, keys=None) -> list[str]:
    """Les différences, en clair : « R4 : 330 Ω → 2,2 kΩ »."""
    keys = keys if keys is not None else list(LABELS)
    out = []
    for key in keys:
        if key not in before or key not in after or _same(before[key], after[key]):
            continue
        out.append(f"{LABELS.get(key, key)} : {_value_text(key, before[key])} → {_value_text(key, after[key])}")
    return out


def wiring_keys() -> list[str]:
    """Ce qu'une vérification guidée valide : tout le plan, aimants et étincelles par tour compris.

    Les capteurs moteur facultatifs n'en font pas partie : la vérification ne les teste pas."""
    return [key for key in Installation().to_dict() if key not in ENGINE_SENSOR_KEYS] + list(CHECKED_SETTINGS)


def changes_since_check(cfg: Config) -> list[str] | None:
    """Les changements du plan depuis la dernière vérification réussie ; None si elle n'a pas gardé le plan."""
    plan = (cfg.last_check or {}).get("plan")
    if not isinstance(plan, dict) or not plan:
        return None
    before = snapshot(Config())
    before.update(Installation.from_dict(plan).to_dict())
    for name in CHECKED_SETTINGS:
        if name in plan:
            before[name] = plan[name]
    return changes(before, snapshot(cfg), wiring_keys())


class PlanHistory:
    """Pile d'annulation du plan. push() avant chaque modification, avec l'état d'avant."""

    def __init__(self) -> None:
        self.undo_stack: list[dict] = []
        self.redo_stack: list[dict] = []
        self._last_key = ""
        self._last_at = -1e9

    def push(self, state: dict, key: str = "", now_s: float = 0.0) -> None:
        # Les crans d'une même case (flèches d'un champ numérique) ne font qu'une étape
        merge = key and key == self._last_key and now_s - self._last_at < MERGE_WITHIN_S and self.undo_stack
        self._last_key, self._last_at = key, now_s
        self.redo_stack.clear()
        if merge:
            return
        if self.undo_stack and self.undo_stack[-1] == state:
            return
        self.undo_stack.append(dict(state))
        del self.undo_stack[:-HISTORY_LIMIT]

    def undo(self, current: dict) -> dict | None:
        if not self.undo_stack:
            return None
        self.redo_stack.append(dict(current))
        self._last_key = ""
        return self.undo_stack.pop()

    def redo(self, current: dict) -> dict | None:
        if not self.redo_stack:
            return None
        self.undo_stack.append(dict(current))
        self._last_key = ""
        return self.redo_stack.pop()

    @property
    def can_undo(self) -> bool:
        return bool(self.undo_stack)

    @property
    def can_redo(self) -> bool:
        return bool(self.redo_stack)
