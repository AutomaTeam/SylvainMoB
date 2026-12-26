"""Capteurs moteur facultatifs : température (thermocouple K et module MAX6675) et richesse (sonde lambda).

Le firmware 2.3 envoie :
- « #TEMP,<mot de 16 bits en hexadécimal> » toutes les 500 ms, ou « #TEMP,absent » si le module ne répond pas ;
- « L,<micros>,<somme de 8 lectures de A0> » toutes les 50 ms, une fois la mesure activée par « SET LA 1 ».

Une sonde lambda large bande ne se branche jamais directement sur l'UNO : son contrôleur (Spartan, AEM, LC-2...)
la chauffe et la régule, puis sort une tension 0-5 V proportionnelle au rapport air/essence (AFR). La droite
tension -> AFR dépend du contrôleur et de son paramétrage : celle choisie ici est à vérifier dans sa notice.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

STOICH_AFR = 14.7  # essence ; le mélange deux-temps à 2 % d'huile en reste très proche
ADC_SAMPLES = 8
ADC_SUM_MAX = ADC_SAMPLES * 1023
LAMBDA_PERIOD_S = 0.05
VOLT_MARGIN = 0.05  # au-delà de la droite du contrôleur : sonde en chauffe, en défaut ou fil débranché

TEMP_SENSORS = {"aucun": "Aucun", "max6675": "Thermocouple K et module MAX6675 (D8, D9, D10)"}
LAMBDA_SENSORS = {
    "aucun": "Aucune",
    "spartan": "14Point7 Spartan 2 : 0-5 V = 10-20 AFR",
    "aem": "AEM X-Series : 0,5-4,5 V = 8,5-18 AFR",
    "lc2": "Innovate LC-2 : 0-5 V = 7,35-22,39 AFR",
    "autre": "Autre contrôleur : droite à saisir",
}
# (tension basse, AFR correspondant, tension haute, AFR correspondant), réglages d'usine des notices
LAMBDA_LINES = {"spartan": (0.0, 10.0, 5.0, 20.0), "aem": (0.5, 8.5, 4.5, 18.0), "lc2": (0.0, 7.35, 5.0, 22.39)}

# Température de culasse (thermocouple sous la bougie)
COLD_C = 80.0  # en dessous, le moteur n'est pas chaud : tir non représentatif
HOT_C = 230.0  # au-dessus, laisser refroidir au ralenti avant de tirer
SAME_TEMP_C = 10.0  # écart toléré avec les tirs précédents pour qu'ils se comparent

# Richesse à pleine charge d'un deux-temps de mobylette (AFR)
LEAN_DANGER_AFR = 13.8  # plus pauvre : risque de serrage
LEAN_WARN_AFR = 13.3
RICH_AFR = 11.5  # plus riche : le moteur perd de la puissance et encrasse
RPM_BIN = 500.0
SPEED_BIN = 5.0
MIN_ZONE_SAMPLES = 5


def _fr(value: float, decimals: int) -> str:
    return f"{value:,.{decimals}f}".replace(",", " ").replace(".", ",")


# --- Température -------------------------------------------------------------------------------


def decode_max6675(word: str) -> tuple[str, float | None]:
    """(état, température en °C) d'un mot du MAX6675. État : "present" ou "ouvert" (thermocouple débranché)."""
    raw = int(word, 16)
    if not 0 <= raw <= 0xFFFF or raw & 0x8000:
        raise ValueError("mot du MAX6675 impossible")  # le bit 15 vaut toujours 0
    if raw & 0x4:
        return "ouvert", None
    return "present", (raw >> 3) * 0.25


def encode_max6675(temp_c: float | None) -> str:
    """Mot que le module enverrait (None : thermocouple débranché). Sert au simulateur et aux tests."""
    if temp_c is None:
        return "0004"
    return f"{(round(min(max(temp_c, 0.0), 1023.75) / 0.25) << 3) & 0x7FF8:04X}"


def temperature_check(temp_c: float | None, previous: list[float]) -> tuple[str, str] | None:
    """(niveau, texte) pour le feu vert avant tir, ou None sans thermocouple."""
    if temp_c is None:
        return None
    now = f"{_fr(temp_c, 0)} °C"
    if temp_c < COLD_C:
        return "warn", f"Moteur froid ({now}) : chauffez-le avant de tirer"
    if temp_c > HOT_C:
        return "warn", f"Moteur très chaud ({now}) : laissez-le redescendre au ralenti"
    if previous:
        reference = float(np.median(previous[-3:]))
        gap = temp_c - reference
        if abs(gap) > SAME_TEMP_C:
            word = "plus chaud" if gap > 0 else "plus froid"
            return "warn", (f"Moteur {word} que pour les tirs précédents ({now} contre {_fr(reference, 0)} °C) : "
                            f"{'attendez au ralenti' if gap > 0 else 'faites-le chauffer'}")
        return "ok", f"Moteur à {now}, comme les tirs précédents"
    return "ok", f"Moteur chaud ({now})"


# --- Richesse ----------------------------------------------------------------------------------


def lambda_line(inst) -> tuple[float, float, float, float] | None:
    """Droite tension -> AFR du contrôleur décrit dans le plan de montage, None sans sonde."""
    if inst.lambda_sensor == "aucun":
        return None
    if inst.lambda_sensor == "autre":
        line = (inst.lambda_v_low, inst.lambda_afr_low, inst.lambda_v_high, inst.lambda_afr_high)
        return line if line[2] > line[0] else None
    return LAMBDA_LINES.get(inst.lambda_sensor)


def volts_from_sum(total) -> np.ndarray | float:
    return np.asarray(total, dtype=float) / ADC_SAMPLES * 5.0 / 1023.0


def sum_from_volts(volts: float) -> int:
    return round(min(max(volts, 0.0), 5.0) * 1023.0 / 5.0 * ADC_SAMPLES)


def afr_from_volts(volts, line) -> np.ndarray:
    """AFR de chaque tension ; NaN hors de la droite du contrôleur (sonde pas prête ou fil débranché)."""
    v = np.atleast_1d(np.asarray(volts, dtype=float))
    v0, a0, v1, a1 = line
    afr = a0 + (v - v0) * (a1 - a0) / (v1 - v0)
    afr[(v < v0 - VOLT_MARGIN) | (v > v1 + VOLT_MARGIN)] = np.nan
    return afr


def afr_text(afr: float) -> str:
    return f"{_fr(afr, 1)} AFR (λ {_fr(afr / STOICH_AFR, 2)})"


def run_origin_us(t_b_us, t_r_us) -> int | None:
    """L'instant zéro d'un tir, le même que celui de processing.analyse_run."""
    first = [int(min(a)) for a in (t_b_us, t_r_us) if len(a)]
    return min(first) if first else None


def lambda_series(lambda_us, lambda_raw, line, origin_us: int) -> tuple[np.ndarray, np.ndarray]:
    """(temps en s depuis le début du tir, AFR) ; vides sans sonde ou sans mesure."""
    if line is None or not len(lambda_us) or len(lambda_us) != len(lambda_raw):
        return np.zeros(0), np.zeros(0)
    t = (np.asarray(lambda_us, dtype=np.int64) - origin_us) / 1e6
    return t, afr_from_volts(volts_from_sum(lambda_raw), line)


@dataclass
class Richness:
    x: np.ndarray  # centre de chaque tranche de régime (ou de vitesse)
    afr: np.ndarray  # AFR médian de chaque tranche
    x_is_speed: bool
    zone_afr: float  # AFR médian dans la zone de mesure (gaz en grand)
    leanest: float  # tranche la plus pauvre
    leanest_x: float
    richest: float
    samples: int  # mesures valides dans la zone
    invalid: int  # mesures hors de la droite du contrôleur, sur tout le tir


def richness(result) -> Richness | None:
    """La richesse pendant la zone de mesure, tranche par tranche de régime. None sans sonde."""
    t, afr = result.lambda_t, result.lambda_afr
    if not len(t):
        return None
    valid = np.isfinite(afr)
    start, end = result.zone
    in_zone = valid & (t >= start) & (t <= end)
    x_is_speed = result.curve_is_speed
    xs = result.speed_kmh if x_is_speed else result.rpm
    if in_zone.sum() < MIN_ZONE_SAMPLES or not len(result.t):
        return Richness(np.zeros(0), np.zeros(0), x_is_speed, float("nan"), float("nan"), 0.0, float("nan"),
                        int(in_zone.sum()), int((~valid).sum()))
    x = np.interp(t[in_zone], result.t, xs)
    values = afr[in_zone]
    size = SPEED_BIN if x_is_speed else RPM_BIN
    bins = np.floor(x / size).astype(int)
    centers, medians = [], []
    for b in np.unique(bins):
        chosen = values[bins == b]
        if len(chosen) >= 2:
            centers.append((b + 0.5) * size)
            medians.append(float(np.median(chosen)))
    centers_a, medians_a = np.array(centers), np.array(medians)
    if len(medians_a):
        lean_i = int(np.argmax(medians_a))
        leanest, leanest_x, richest = float(medians_a[lean_i]), float(centers_a[lean_i]), float(medians_a.min())
    else:
        leanest = richest = float(np.median(values))
        leanest_x = float(np.median(x))
    return Richness(centers_a, medians_a, x_is_speed, float(np.median(values)), leanest, leanest_x, richest,
                    int(in_zone.sum()), int((~valid).sum()))
