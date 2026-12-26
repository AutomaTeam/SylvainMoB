"""Fiche réglage de la mobylette et comparaison avant/après entre réglages.

Chaque tir garde la fiche du moment (gicleur, galets, pot...). Les tirs faits avec
la même fiche forment un groupe ; un écart entre deux groupes n'est annoncé comme
réel que s'il dépasse nettement la dispersion des tirs à l'intérieur des groupes.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy import stats

from .processing import RunResult

# (clé, libellé, libellé court, exemple)
SETUP_FIELDS = [
    ("carburetor", "Carburateur", "Carbu", "Gurtner 12"),
    ("main_jet", "Gicleur principal", "Gicleur", "70"),
    ("needle", "Aiguille / position du clip", "Aiguille", "clip 3"),
    ("rollers", "Galets du variateur", "Galets", "3 × 4,5 g"),
    ("torque_spring", "Ressort de poussée", "Ressort", "origine"),
    ("clutch", "Embrayage / masselottes", "Embrayage", "ressorts origine"),
    ("final_drive", "Pignon / couronne / poulie", "Transmission", "10 × 38"),
    ("exhaust", "Pot d'échappement", "Pot", "origine"),
    ("spark_plug", "Bougie", "Bougie", "B7HS 0,5 mm"),
    ("ignition", "Avance à l'allumage", "Avance", "origine"),
    ("tyre", "Pression du pneu", "Pneu", "2,2 bar"),
]
FIELD_KEYS = [key for key, *_ in SETUP_FIELDS]
LABELS = {key: label for key, label, _, _ in SETUP_FIELDS}
SHORT = {key: short for key, _, short, _ in SETUP_FIELDS}

# En dessous, un écart n'a pas d'intérêt pratique même s'il est statistiquement réel
NEGLIGIBLE_PCT = 1.0
MIN_RUNS = 2
ADVISED_RUNS = 3


def clean_setup(setup: dict | None) -> dict[str, str]:
    """Garde les champs connus et non vides, sans espaces superflus."""
    setup = setup or {}
    return {key: " ".join(str(setup[key]).split()) for key in FIELD_KEYS if str(setup.get(key, "")).strip()}


def _normalized(value: str) -> str:
    return " ".join(value.lower().replace(",", ".").replace("×", "x").split())


def setup_key(setup: dict | None) -> tuple:
    """Deux fiches qui ne diffèrent que par la casse ou « 4,5 » / « 4.5 » sont la même."""
    return tuple((key, _normalized(value)) for key, value in clean_setup(setup).items())


def setup_summary(setup: dict | None, max_length: int | None = None) -> str:
    parts = [f"{SHORT[key]} {value}" for key, value in clean_setup(setup).items() if key != "tyre"]
    text = " · ".join(parts) if parts else "Réglage non renseigné"
    if max_length and len(text) > max_length:
        text = text[: max_length - 1].rstrip() + "…"
    return text


def setup_rows(setup: dict | None) -> list[tuple[str, str]]:
    return [(LABELS[key], value) for key, value in clean_setup(setup).items()]


def setup_lines(setup: dict | None) -> list[str]:
    return [f"{label} : {value}" for label, value in setup_rows(setup)]


def setup_changes(before: dict | None, after: dict | None) -> list[str]:
    """Ce qui a changé d'une fiche à l'autre, dans l'ordre de la fiche."""
    a, b = clean_setup(before), clean_setup(after)
    changes = []
    for key in FIELD_KEYS:
        old, new = a.get(key, ""), b.get(key, "")
        if _normalized(old) != _normalized(new):
            changes.append(f"{LABELS[key]} : {old or '—'} → {new or '—'}")
    return changes


def setup_difference(base: dict | None, setup: dict | None) -> str:
    """Ce qui distingue une fiche d'une autre, en court : « Gicleur 72 · Galets 3 × 5 g »."""
    a, b = clean_setup(base), clean_setup(setup)
    parts = [f"{SHORT[key]} {b.get(key) or '—'}" for key in FIELD_KEYS
             if _normalized(a.get(key, "")) != _normalized(b.get(key, ""))]
    return " · ".join(parts)


def acceleration_time(result: RunResult, v1: float, v2: float) -> float | None:
    """Temps pour passer de v1 à v2 km/h pendant la montée en vitesse.

    Sur un banc à inertie, c'est la mesure la plus directe du réglage d'un variateur
    ou d'un embrayage : tout ce qui fait gagner du temps ici fait gagner sur la route.
    """
    if not result.has_raw or len(result.t) < 3 or len(result.raw_speed_t) < 2:
        return None
    # Avant la première impulsion rouleau, la vitesse lissée n'est qu'une extrapolation : le
    # chrono part au plus tôt de cette impulsion, même si la vitesse y est à peine sous v1.
    t0 = float(result.raw_speed_t[0])
    measured = result.t > t0
    t = np.r_[t0, result.t[measured]]
    s = np.r_[float(np.interp(t0, result.t, result.speed_kmh)), result.speed_kmh[measured]]
    top = int(np.argmax(s))
    if s[top] < v2:
        return None
    below = np.where(s[: top + 1] < v1)[0]
    if not len(below):
        return None
    i = int(below[-1])
    j = i + int(np.argmax(s[i: top + 1] >= v2))

    def crossing(k: int, v: float) -> float:
        return float(np.interp(v, [s[k], s[k + 1]], [t[k], t[k + 1]])) if s[k + 1] != s[k] else float(t[k])

    t1 = crossing(i, v1)
    t2 = crossing(j - 1, v2) if j > i else float(t[j])
    return t2 - t1 if t2 > t1 else None


def acceleration_window(results: list[RunResult]) -> tuple[float, float] | None:
    """Plage de vitesse mesurée par tous les tirs, arrondie à 5 km/h.

    Le départ est au-dessus de la plus basse vitesse mesurable : avec un seul aimant,
    le rouleau doit déjà tourner un peu pour qu'une période soit connue.
    """
    usable = [r for r in results if r.has_raw and len(r.speed_kmh) and len(r.raw_speed)]
    if not usable:
        return None
    tops = [float(r.speed_kmh.max()) for r in usable]
    slowest = max(float(np.interp(r.raw_speed_t[0], r.t, r.speed_kmh)) for r in usable)
    v1 = max(10.0, float(np.floor(slowest / 5.0) + 1.0) * 5.0)
    v2 = float(np.floor(0.9 * min(tops) / 5.0) * 5.0)
    return (v1, v2) if v2 >= v1 + 10.0 else None


@dataclass
class Sample:
    """Un tir vu par la comparaison."""
    name: str
    setup: dict
    peak_power: float
    accel_s: float | None = None


@dataclass
class Group:
    setup: dict
    samples: list[Sample] = field(default_factory=list)

    @property
    def label(self) -> str:
        return setup_summary(self.setup)

    @property
    def n(self) -> int:
        return len(self.samples)

    def values(self, metric: str) -> np.ndarray:
        raw = [getattr(s, metric) for s in self.samples]
        return np.array([v for v in raw if v is not None], dtype=float)


def group_samples(samples: list[Sample]) -> list[Group]:
    """Regroupe par fiche identique, dans l'ordre où les fiches apparaissent."""
    groups: dict[tuple, Group] = {}
    for sample in samples:
        groups.setdefault(setup_key(sample.setup), Group(clean_setup(sample.setup))).samples.append(sample)
    return list(groups.values())


def spread_pct(values: np.ndarray) -> float:
    """Écart-type relatif des tirs d'un même réglage, en %."""
    if len(values) < 2 or not values.mean():
        return 0.0
    return float(values.std(ddof=1) / abs(values.mean()) * 100.0)


@dataclass
class Verdict:
    delta_pct: float
    status: str  # "gain", "perte", "equivalent", "incertain", "pas_assez"
    text: str
    p_value: float | None = None


def compare_values(reference: np.ndarray, other: np.ndarray, higher_is_better: bool = True) -> Verdict | None:
    """Écart d'un réglage sur la référence, et s'il dépasse la dispersion des mesures.

    Test de Welch (variances différentes) au seuil de 5 % : avec 3 tirs de chaque
    côté, il faut un écart d'environ trois fois la dispersion pour conclure.
    """
    if not len(reference) or not len(other) or not reference.mean():
        return None
    delta = float((other.mean() - reference.mean()) / abs(reference.mean()) * 100.0)
    improves = delta > 0 if higher_is_better else delta < 0
    if len(reference) < MIN_RUNS or len(other) < MIN_RUNS:
        return Verdict(delta, "pas_assez",
                       f"Pas de conclusion : il faut au moins {MIN_RUNS} tirs par réglage "
                       f"(idéalement {ADVISED_RUNS}) pour séparer l'effet du réglage de la dispersion.")
    if reference.std() == 0.0 and other.std() == 0.0:
        p_value = 0.0 if abs(delta) > 0.05 else 1.0
    else:
        p_value = float(stats.ttest_ind(other, reference, equal_var=False).pvalue)
    if p_value >= 0.05:
        return Verdict(delta, "incertain",
                       "Dans la dispersion des mesures : pas de différence démontrée. "
                       "Refaire des tirs, ou considérer les deux réglages comme équivalents.", p_value)
    if abs(delta) < NEGLIGIBLE_PCT:
        return Verdict(delta, "equivalent",
                       f"Différence réelle mais inférieure à {NEGLIGIBLE_PCT:.0f} % : sans intérêt pratique.", p_value)
    if improves:
        return Verdict(delta, "gain", "Amélioration réelle : ce réglage est meilleur.", p_value)
    return Verdict(delta, "perte", "Dégradation réelle : revenir au réglage de référence.", p_value)


def overall_verdict(power: Verdict | None, accel: Verdict | None) -> tuple[str, str]:
    """Verdict d'ensemble sur la puissance et l'accélération : texte et état."""
    statuses = [v.status for v in (accel, power) if v]
    if not statuses:
        return "-", ""
    if "pas_assez" in statuses:
        return "Pas assez de tirs", "pas_assez"
    if "gain" in statuses and "perte" not in statuses:
        return "Meilleur : à garder", "gain"
    if "perte" in statuses and "gain" not in statuses:
        return "Moins bon : revenir", "perte"
    if "gain" in statuses:
        return "Contrasté : voir le détail", "contraste"
    return "Pas de différence démontrée", "incertain"


@dataclass
class GroupComparison:
    group: Group
    power: Verdict | None
    accel: Verdict | None
    changes: list[str]
    warnings: list[str]


def compare_groups(groups: list[Group]) -> list[GroupComparison]:
    """Chaque groupe comparé au premier, qui sert de référence."""
    if not groups:
        return []
    reference = groups[0]
    rows = []
    for index, group in enumerate(groups):
        warnings = []
        if group.n < ADVISED_RUNS:
            warnings.append(f"{group.n} tir{'s' if group.n > 1 else ''} seulement : {ADVISED_RUNS} sont conseillés.")
        if index == 0:
            rows.append(GroupComparison(group, None, None, [], warnings))
            continue
        changes = setup_changes(reference.setup, group.setup)
        if len(changes) > 1:
            warnings.append(f"{len(changes)} réglages changés en même temps : impossible de savoir lequel a joué. "
                            "Changer une seule chose à la fois.")
        rows.append(GroupComparison(
            group,
            compare_values(reference.values("peak_power"), group.values("peak_power"), higher_is_better=True),
            compare_values(reference.values("accel_s"), group.values("accel_s"), higher_is_better=False),
            changes, warnings))
    return rows


def pooled_spread_pct(groups: list[Group], metric: str = "peak_power") -> float | None:
    """Dispersion à réglage constant, toutes fiches confondues (écarts au sein de chaque groupe)."""
    residuals, total = [], 0
    for group in groups:
        values = group.values(metric)
        if len(values) >= 2 and values.mean():
            residuals.extend(((values - values.mean()) / abs(values.mean()) * 100.0).tolist())
            total += len(values) - 1
    if total < 1:
        return None
    return float(np.sqrt(np.sum(np.square(residuals)) / total))
