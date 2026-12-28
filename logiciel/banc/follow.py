"""Le rouleau suit-il le moteur ? Correction de la vitesse par le régime.

Embrayage collé, la roue entraîne le rouleau : le rapport entre le régime et la vitesse du rouleau
reste constant (transmission fixe) ou change doucement (variateur). Le rouleau est lourd : sa vitesse
ne peut ni sauter ni revenir d'un coup. Quand elle le fait alors que le régime reste régulier et que le
rapport est le même avant et après, c'est le capteur du rouleau qui se trompe, et le régime dit à quelle
vitesse il tournait vraiment.

Ce qui n'est PAS corrigé : un patinage (le régime s'emballe, le rouleau reste régulier), un défaut du
signal bougie (c'est le régime qui saute), et un écart dont on ne voit pas la fin.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.interpolate import CubicHermiteSpline
from scipy.ndimage import median_filter, uniform_filter1d

SIDE_S = 0.35  # durée, de chaque côté du défaut, où le rouleau doit suivre le régime
SIDE_MIN = 5  # et nombre de mesures minimal sur cette durée
STEADY = 0.05  # variation du rapport admise pendant cette durée
JUMP = 0.12  # écart de vitesse qui ne peut pas être une vraie variation du rouleau
SAME_RATIO = 0.06  # rapport retrouvé après le défaut
MAX_DRIFT = 0.8  # variateur ou embrayage qui colle : variation du rapport par seconde encore admise
MAX_CHANGE = 0.3  # et variation totale pendant le défaut, bien en dessous d'une impulsion sur deux perdue
MAX_DEFECT_S = 5.0
EDGE_S = 0.15  # le saut doit se faire en moins de ce temps
SPARK_GAP_S = 0.25  # sans étincelle plus longtemps, le régime ne prouve plus rien
STEP_S = 0.02


@dataclass
class CorrectedZone:
    start: float
    end: float
    measured: float  # vitesse mesurée au pire moment du défaut, en rad/s (0 : aucun signal)
    expected: float  # vitesse déduite du régime au même moment


class _Engine:
    """Régime lissé juste ce qu'il faut pour servir de référence."""

    def __init__(self, tm: np.ndarray, rpm: np.ndarray) -> None:
        self.t = tm
        values = median_filter(rpm, size=7, mode="nearest")
        self.log = np.log(uniform_filter1d(values, size=5, mode="nearest"))

    def at(self, t):
        return np.interp(t, self.t, self.log)

    def regular(self, start: float, end: float) -> bool:
        """Étincelles sans trou, et régime sans saut, sur tout l'intervalle."""
        inside = self.t[(self.t > start) & (self.t < end)]
        if np.diff(np.r_[start, inside, end]).max() > SPARK_GAP_S:
            return False
        grid = np.arange(start, end + STEP_S, STEP_S)
        values = self.at(grid)
        lag = max(int(round(0.1 / STEP_S)), 1)
        return len(values) <= lag or float(np.abs(values[lag:] - values[:-lag]).max()) < JUMP


def _following(ratio: np.ndarray, t: np.ndarray, indexes: np.ndarray, at: float,
               drifting: bool) -> tuple[float, float] | None:
    """(rapport à l'instant at, variation par seconde) si le rouleau suit le régime, sinon None."""
    if len(indexes) < SIDE_MIN or np.ptp(t[indexes]) < 0.6 * SIDE_S:
        return None
    values = ratio[indexes]
    slope = 0.0
    if drifting:
        slope = float(np.polyfit(t[indexes] - at, values, 1)[0])
        if abs(slope) > MAX_DRIFT:
            return None
        if abs(slope) < 0.08:
            slope = 0.0  # bruit de mesure : le rapport est constant
        values = values - slope * (t[indexes] - at)
    low, high = np.percentile(values, [10, 90])
    return (float(np.median(values)), slope) if high - low < STEADY else None


def _side(t: np.ndarray, i: int, direction: int) -> np.ndarray:
    """Mesures voisines de i (comprise), vers le passé (-1) ou le futur (+1)."""
    if direction < 0:
        first = min(int(np.searchsorted(t, t[i] - SIDE_S)), i - SIDE_MIN + 1)
        return np.arange(max(first, 0), i + 1)
    last = max(int(np.searchsorted(t, t[i] + SIDE_S, side="right")), i + SIDE_MIN)
    return np.arange(i, min(last, len(t)))


def correct_with_engine(t: np.ndarray, omega: np.ndarray, rpm_t: np.ndarray, rpm: np.ndarray,
                        drifting: bool = False, holes=()) -> tuple[np.ndarray, np.ndarray, list[CorrectedZone]]:
    """Remplace les mesures fausses du rouleau par la vitesse que donne le régime.

    t, omega : vitesse du rouleau ; rpm_t, rpm : régime valide, moteur tournant seulement.
    drifting : le rapport peut changer doucement (variateur). holes : coupures (début, fin) que la
    réparation a comblées d'impulsions régulières, donc d'une vitesse plate ; le régime fait mieux.
    Renvoie les mesures corrigées et les zones concernées.
    """
    invented = np.zeros(len(t), dtype=bool)
    for low, high in holes:
        invented |= (t > low) & (t < high)
    if invented.any():
        fixed_t, fixed_omega, zones = correct_with_engine(t[~invented], omega[~invented], rpm_t, rpm, drifting)
        # Une coupure que le régime n'explique pas garde sa réparation d'origine
        back = invented & ~np.any([(t >= z.start) & (t <= z.end) for z in zones] or [np.zeros(len(t), bool)], axis=0)
        all_t, all_omega = np.r_[fixed_t, t[back]], np.r_[fixed_omega, omega[back]]
        order = np.argsort(all_t, kind="stable")
        return all_t[order], all_omega[order], zones
    if len(t) < 2 * SIDE_MIN or len(rpm_t) < 10:
        return t, omega, []
    engine = _Engine(rpm_t, rpm)
    log_omega = np.log(np.maximum(omega, 1e-6))
    ratio = engine.at(t) - log_omega

    zones: list[CorrectedZone] = []
    keep = np.ones(len(t), dtype=bool)
    new_t: list[np.ndarray] = []
    new_omega: list[np.ndarray] = []
    i = SIDE_MIN - 1
    while i < len(t) - SIDE_MIN:
        # Cherche une dernière mesure saine, juste avant un saut de vitesse ou un trou de signal
        near = min(int(np.searchsorted(t, t[i] + EDGE_S, side="right")), len(t) - 1)
        ahead = np.arange(i + 1, max(near, i + 1) + 1)
        hole = t[i + 1] - t[i] > max(4.0 * (t[i] - t[i - 1]), SPARK_GAP_S)
        if not hole and (abs(ratio[i + 1] - ratio[i]) < STEADY
                         or np.abs(log_omega[ahead] - log_omega[i]).max() < JUMP):
            i += 1
            continue
        before = _following(ratio, t, _side(t, i, -1), t[i], drifting)
        if before is None or abs(ratio[i] - before[0]) > STEADY:
            i += 1
            continue
        end = _find_return(t, ratio, log_omega, engine, i, before, drifting, hole)
        if end is None:
            i += 1
            continue
        j, after = end
        grid = np.arange(t[i] + STEP_S, t[j] - STEP_S / 2.0, STEP_S)
        bridge = CubicHermiteSpline([t[i], t[j]], [before[0], after[0]], [before[1], after[1]])
        wanted = np.exp(engine.at(grid) - bridge(grid))
        inside = np.arange(i + 1, j)
        if len(inside):
            expected = np.exp(engine.at(t[inside]) - bridge(t[inside]))
            worst = int(np.argmax(np.abs(np.log(omega[inside] / expected))))
            measured, target = float(omega[inside][worst]), float(expected[worst])
        else:
            measured, target = 0.0, float(wanted[len(wanted) // 2])
        zones.append(CorrectedZone(float(t[i]), float(t[j]), measured, target))
        keep[inside] = False
        new_t.append(grid)
        new_omega.append(wanted)
        i = j
    if not zones:
        return t, omega, []
    all_t = np.concatenate([t[keep], *new_t])
    all_omega = np.concatenate([omega[keep], *new_omega])
    order = np.argsort(all_t, kind="stable")
    return all_t[order], all_omega[order], zones


def _find_return(t, ratio, log_omega, engine: _Engine, i: int, before: tuple[float, float],
                 drifting: bool, hole: bool) -> tuple[int, tuple[float, float]] | None:
    """Première mesure où le rouleau suit de nouveau le régime, avec le même rapport qu'avant."""
    for j in range(i + 1, len(t) - SIDE_MIN + 1):
        if t[j] - t[i] > MAX_DEFECT_S:
            return None
        # Un rapport qui changeait déjà a pu continuer à changer pendant le défaut
        same = min(SAME_RATIO + 1.5 * abs(before[1]) * (t[j] - t[i]), MAX_CHANGE)
        if abs(ratio[j] - before[0]) > same:
            continue
        after = _following(ratio, t, _side(t, j, 1), t[j], drifting)
        if after is None or abs(after[0] - before[0]) > same or abs(ratio[j] - after[0]) > STEADY:
            continue
        if not engine.regular(float(t[i]), float(t[j])):
            return None
        if j == i + 1:
            return (j, after) if hole else None
        # Le retour aussi doit être un saut : un rouleau freiné puis relancé revient doucement
        first = max(min(int(np.searchsorted(t, t[j] - EDGE_S)), j - 1), i)
        sudden = np.abs(log_omega[np.arange(first, j)] - log_omega[j]).max() >= JUMP
        return (j, after) if sudden or t[j] - t[j - 1] > SPARK_GAP_S else None
    return None
