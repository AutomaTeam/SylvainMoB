"""Journal de réglage : les réglages essayés pendant une séance, dans l'ordre, et ce qu'ils ont donné.

Chaque fiche réglage forme une étape. Une étape se compare à celle d'où l'on vient,
c'est-à-dire le réglage du tir qui précède son premier tir : après un retour en arrière
(A, puis B, puis A, puis C), C se compare bien à A. Le meilleur réglage se juge sur le
temps d'accélération quand il est connu, sinon sur la puissance maxi.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime

import numpy as np

from .config import Config
from .processing import RunResult
from .setup_sheet import (
    ADVISED_RUNS,
    MIN_RUNS,
    Group,
    Sample,
    Verdict,
    acceleration_time,
    acceleration_window,
    clean_setup,
    compare_values,
    group_samples,
    overall_verdict,
    setup_changes,
    setup_difference,
    setup_key,
)
from .storage import SavedRun, roller_of
from .tuning import Advice, analyse_tuning


def _fr(value: float, decimals: int) -> str:
    return f"{value:.{decimals}f}".replace(".", ",")


def run_datetime(run: SavedRun) -> datetime:
    """Date du tir : celle enregistrée, sinon celle du nom de fichier, sinon celle du fichier."""
    try:
        return datetime.strptime(run.date, "%d/%m/%Y %H:%M")
    except (TypeError, ValueError):
        pass
    match = re.search(r"(\d{4}-\d{2}-\d{2}_\d{4})", run.name)
    if match:
        return datetime.strptime(match.group(1), "%Y-%m-%d_%H%M")
    try:
        return datetime.fromtimestamp(run.path.stat().st_mtime)
    except (AttributeError, OSError):
        return datetime.min


def _order_key(run: SavedRun) -> tuple:
    """Deux tirs de la même minute s'appellent …_1430 puis …_1430_2 : le suffixe départage."""
    match = re.search(r"_\d{4}_(\d+)$", run.name)
    return run_datetime(run), int(match.group(1)) if match else 1


def weather_warning(runs: list[SavedRun]) -> str | None:
    """D'un jour à l'autre, l'air seul fait varier la puissance autant qu'un réglage (10 °C : 1,7 % ; 25 hPa : 2,5 %)."""
    days = {run_datetime(run).date() for run in runs}
    if len(days) < 2:
        return None
    configs = [Config.from_dict(run.config) for run in runs]
    sensor = all(cfg.atmos_source == "capteur" for cfg in configs)
    # Valeurs saisies à la main jamais changées : la correction ne corrige rien
    typed = len({(cfg.atmos_temp_c, cfg.atmos_pressure_hpa) for cfg in configs}) > 1
    if all(cfg.atmos_enabled for cfg in configs) and (sensor or typed):
        return None
    text = (f"Ces tirs viennent de {len(days)} jours différents : la température et la pression de l'air changent "
            "la puissance de 2 à 3 %, autant qu'un réglage.")
    if sensor:
        return text + (" Le capteur d'air les a mesurées : cochez la correction atmosphérique dans Réglages, "
                       "puis recalculez les tirs.")
    return text + " Comparez plutôt des tirs du même jour, ou refaites un tir de référence au début de chaque séance."


def sessions(runs: list[SavedRun]) -> list[tuple[date, int]]:
    """Les jours où des tirs ont été faits, du plus récent au plus ancien, avec leur nombre."""
    counts: dict[date, int] = {}
    for run in runs:
        day = run_datetime(run).date()
        counts[day] = counts.get(day, 0) + 1
    return sorted(counts.items(), reverse=True)


@dataclass
class JournalRun:
    run: SavedRun
    result: RunResult
    number: int = 0  # rang dans la séance, à partir de 1
    accel_s: float | None = None
    step: int = 0


@dataclass
class Step:
    """Un réglage essayé pendant la séance."""
    number: int
    group: Group
    runs: list[JournalRun]
    parent: int | None = None  # étape d'où l'on vient
    changes: list[str] = field(default_factory=list)
    power: Verdict | None = None
    accel: Verdict | None = None
    verdict: str = ""
    status: str = ""  # "gain", "perte", "contraste", "incertain", "pas_assez", ""

    @property
    def setup(self) -> dict:
        return self.group.setup

    @property
    def label(self) -> str:
        return self.group.label

    short: str = ""  # ce qui le distingue du premier réglage de la séance


@dataclass
class Journal:
    runs: list[JournalRun] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    window: tuple[float, float] | None = None
    best: int | None = None
    best_metric: str = ""  # "accel_s" ou "peak_power"
    best_title: str = ""
    best_detail: str = ""
    current: int | None = None  # étape du réglage monté en ce moment
    next_steps: list[Advice] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def build_journal(entries: list[tuple[SavedRun, RunResult]], current_setup: dict | None,
                  transmission: str = "auto") -> Journal:
    journal = Journal()
    entries = sorted(((run, result) for run, result in entries if result.has_raw and len(result.curve_x)),
                     key=lambda entry: _order_key(entry[0]))
    if not entries:
        _next_without_runs(journal, clean_setup(current_setup))
        return journal

    if len({roller_of(run.config) for run, _ in entries}) > 1:
        journal.warnings.append("Les tirs de cette séance n'ont pas tous été calculés avec le même rouleau : leurs "
                                "puissances ne se comparent pas. Recalculez-les avec les réglages actuels.")
    weather = weather_warning([run for run, _ in entries])
    if weather:
        journal.warnings.append(weather)

    journal.window = acceleration_window([result for _, result in entries])
    for number, (run, result) in enumerate(entries, start=1):
        accel = acceleration_time(result, *journal.window) if journal.window else None
        journal.runs.append(JournalRun(run, result, number, accel))

    samples = [Sample(str(entry.number), entry.run.setup, entry.result.peak_power, entry.accel_s)
               for entry in journal.runs]
    groups = group_samples(samples)
    index_of = {setup_key(group.setup): i for i, group in enumerate(groups)}
    for entry in journal.runs:
        entry.step = index_of[setup_key(entry.run.setup)]
    for i, group in enumerate(groups):
        journal.steps.append(Step(i + 1, group, [entry for entry in journal.runs if entry.step == i]))

    for step in journal.steps:
        step.short = setup_difference(journal.steps[0].setup, step.setup) or "réglage de départ"
    for step in journal.steps[1:]:
        first = step.runs[0].number
        step.parent = journal.runs[first - 2].step  # le tir juste avant le premier tir de ce réglage
        parent = journal.steps[step.parent]
        step.changes = setup_changes(parent.setup, step.setup)
        step.power = compare_values(parent.group.values("peak_power"), step.group.values("peak_power"), True)
        step.accel = compare_values(parent.group.values("accel_s"), step.group.values("accel_s"), False)
        step.verdict, step.status = overall_verdict(step.power, step.accel)

    drift = heat_drift(journal)
    if drift:
        journal.warnings.append(drift)

    key = setup_key(current_setup)
    journal.current = next((i for i, step in enumerate(journal.steps) if setup_key(step.setup) == key), None)
    _find_best(journal)
    _next_steps(journal, clean_setup(current_setup), transmission)
    return journal


DRIFT_MIN_RUNS = 3
DRIFT_MIN_PCT = 2.0  # au-delà de la dispersion habituelle de trois tirs identiques
DRIFT_MIN_R2 = 0.8


def heat_drift(journal: Journal) -> str | None:
    """Une puissance qui baisse (ou monte) à chaque tir d'un même réglage : la température du moteur bouge.

    Elle fausse le verdict entre deux réglages autant qu'un vrai changement : le réglage essayé en dernier
    paraît moins bon s'il a été tiré moteur plus chaud."""
    worst: tuple[float, Step, np.ndarray] | None = None
    for step in journal.steps:
        if len(step.runs) < DRIFT_MIN_RUNS:
            continue
        power = np.array([entry.result.peak_power for entry in step.runs], dtype=float)
        if not np.all(np.isfinite(power)) or power.mean() <= 0:
            continue
        x = np.arange(len(power), dtype=float)
        slope, intercept = np.polyfit(x, power, 1)
        fitted = slope * x + intercept
        spread = float(((power - power.mean()) ** 2).sum())
        r2 = 1.0 - float(((power - fitted) ** 2).sum()) / spread if spread > 0 else 0.0
        change_pct = slope * (len(power) - 1) / power.mean() * 100.0
        if abs(change_pct) >= DRIFT_MIN_PCT and r2 >= DRIFT_MIN_R2 and (worst is None or abs(change_pct) > abs(worst[0])):
            worst = (change_pct, step, power)
    if worst is None:
        return None
    change_pct, step, power = worst
    values = f"{_fr(power[0], 2)} → {_fr(power[-1], 2)} ch sur {len(power)} tirs"
    temps = [entry.run.temp_start for entry in step.runs if entry.run.temp_start is not None]
    measured = (f" Le thermocouple confirme : {_fr(temps[0], 0)} → {_fr(temps[-1], 0)} °C au départ des tirs."
                if len(temps) >= 2 and abs(temps[-1] - temps[0]) >= 5 else "")
    if change_pct < 0:
        wait = ("jusqu'à retrouver la même température au départ (le tableau de bord la compare)" if temps
                else "au moins 90 secondes entre deux tirs (le tableau de bord décompte ce repos)")
        return (f"Le moteur semble chauffer d'un tir à l'autre : avec le réglage {step.number}, la puissance baisse "
                f"à chaque tir ({values}, {_fr(change_pct, 1)} %).{measured} Laissez-le au ralenti {wait} : sinon "
                "le réglage essayé en dernier paraît moins bon qu'il n'est.")
    return (f"La puissance monte à chaque tir avec le réglage {step.number} ({values}, +{_fr(change_pct, 1)} %) : "
            f"le moteur n'était sans doute pas encore chaud au début.{measured} Faites un ou deux tirs de chauffe "
            "sans les compter (supprimez-les de l'historique) avant les tirs de référence.")


def _find_best(journal: Journal) -> None:
    eligible = [i for i, step in enumerate(journal.steps) if step.group.n >= MIN_RUNS]
    if not eligible:
        journal.best_title = "Pas encore de meilleur réglage"
        journal.best_detail = (f"Il faut au moins {MIN_RUNS} tirs avec un même réglage (idéalement {ADVISED_RUNS}) "
                               "pour pouvoir le juger.")
        return
    with_accel = all(len(journal.steps[i].group.values("accel_s")) >= MIN_RUNS for i in eligible)
    metric = "accel_s" if with_accel else "peak_power"
    journal.best_metric = metric

    def score(i: int) -> float:
        mean = float(journal.steps[i].group.values(metric).mean())
        return -mean if metric == "accel_s" else mean

    ranked = sorted(eligible, key=score, reverse=True)
    best = journal.best = ranked[0]
    step = journal.steps[best]
    journal.best_title = f"Réglage {step.number} : {step.short}"
    power = step.group.values("peak_power").mean()
    details = [f"{_fr(power, 2)} ch de puissance maxi en moyenne"]
    if metric == "accel_s":
        v1, v2 = journal.window
        details.append(f"{_fr(step.group.values('accel_s').mean(), 2)} s de {v1:.0f} à {v2:.0f} km/h")
    text = " et ".join(details) + f" sur {step.group.n} tirs."
    if len(ranked) == 1:
        text += " C'est pour l'instant le seul réglage avec assez de tirs pour être jugé."
    else:
        runner = journal.steps[ranked[1]]
        verdict = compare_values(runner.group.values(metric), step.group.values(metric), metric == "peak_power")
        if verdict is None:
            gap = ""
        elif metric == "accel_s":
            gap = f"{_fr(abs(verdict.delta_pct), 1)} % {'plus rapide' if verdict.delta_pct <= 0 else 'plus lent'}"
        else:
            gap = f"{'+' if verdict.delta_pct >= 0 else ''}{_fr(verdict.delta_pct, 1)} % de puissance"
        if verdict and verdict.status == "gain":
            text += f" Démontré : meilleur que le réglage {runner.number} ({gap})."
        else:
            gap = f" ({gap})" if gap else ""
            text += (f" En tête, mais son écart avec le réglage {runner.number}{gap} reste dans la dispersion des "
                     "mesures : pas encore démontré.")
    first = journal.steps[0]
    if best != 0 and first.group.n:
        gain = (power / first.group.values("peak_power").mean() - 1.0) * 100.0
        text += f" Depuis le réglage de départ : {'+' if gain >= 0 else ''}{_fr(gain, 1)} % de puissance"
        if metric == "accel_s" and len(first.group.values("accel_s")):
            faster = (1.0 - step.group.values("accel_s").mean() / first.group.values("accel_s").mean()) * 100.0
            text += f", accélération {_fr(abs(faster), 1)} % plus {'rapide' if faster >= 0 else 'lente'}"
        text += "."
    journal.best_detail = text


def _next_without_runs(journal: Journal, current: dict) -> None:
    if not current:
        journal.next_steps.append(_empty_sheet())
    journal.next_steps.append(Advice("Séance", "info", "Aucun tir dans cette séance",
                                     f"Notez le réglage monté, puis faites {ADVISED_RUNS} tirs moteur chaud : ils "
                                     "serviront de référence."))


def _empty_sheet() -> Advice:
    return Advice("Séance", "attention", "Fiche réglage vide",
                  "Remplissez la fiche (bouton « Fiche réglage... ») avant de tirer : sans elle, le journal ne "
                  "peut pas séparer les réglages essayés.")


def _next_steps(journal: Journal, current: dict, transmission: str) -> None:
    advice = journal.next_steps
    if not current:
        advice.append(_empty_sheet())
    last_step = journal.steps[journal.runs[-1].step]

    if journal.current is None:
        # Nouveau réglage préparé, pas encore tiré : il doit ne changer qu'une chose
        reference = journal.steps[journal.best] if journal.best is not None else last_step
        changes = setup_changes(reference.setup, current)
        where = f"le réglage {reference.number}" + (" (le meilleur)" if journal.best is not None else "")
        if len(changes) > 1:
            advice.append(Advice("Séance", "attention", f"{len(changes)} réglages changés à la fois",
                                 f"Par rapport à {where} : {' ; '.join(changes)}. Impossible de savoir lequel jouera : "
                                 "changez une seule chose à la fois."))
        elif changes:
            advice.append(Advice("Séance", "info", "Nouveau réglage prêt à essayer",
                                 f"Par rapport à {where} : {changes[0]}. Faites {ADVISED_RUNS} tirs, moteur chaud."))
        return

    step = journal.steps[journal.current]
    missing = ADVISED_RUNS - step.group.n
    if missing > 0:
        trend = ""
        if step.parent is not None and step.status in ("gain", "perte"):
            trend = (f" Tendance pour l'instant : {'meilleur' if step.status == 'gain' else 'moins bon'} que le "
                     f"réglage {journal.steps[step.parent].number}, à confirmer.")
        advice.append(Advice("Séance", "info", f"Encore {missing} tir{'s' if missing > 1 else ''} avec ce réglage",
                             f"{ADVISED_RUNS} tirs par réglage permettent de séparer l'effet du réglage de la "
                             f"dispersion de la mesure. Ne changez rien avant.{trend}"))
        return

    base = step
    if step.parent is None:
        advice.append(Advice("Séance", "ok", "Référence établie",
                             f"{step.group.n} tirs avec le réglage de départ. Changez une seule chose, notez-la dans "
                             "la fiche, puis refaites 3 tirs."))
    else:
        parent = journal.steps[step.parent]
        if step.status == "gain":
            advice.append(Advice("Séance", "ok", "Ce changement paie : gardez-le",
                                 f"Mieux que le réglage {parent.number} ({'; '.join(step.changes)}). Partez de ce "
                                 "réglage pour l'essai suivant."))
        elif step.status == "perte":
            back = journal.steps[journal.best] if journal.best not in (None, journal.current) else parent
            base = back
            advice.append(Advice("Séance", "attention", f"Moins bon : revenez au réglage {back.number}",
                                 f"{back.label}. Le changement essayé ({'; '.join(step.changes)}) a fait perdre. "
                                 "Essayez plutôt dans l'autre sens, ou un autre réglage."))
        elif step.status == "pas_assez":
            advice.append(Advice("Séance", "info", f"Le réglage {parent.number} n'a pas assez de tirs",
                                 f"Impossible de juger le changement sans au moins {MIN_RUNS} tirs de chaque côté. "
                                 f"Revenez au réglage {parent.number} pour compléter, ou gardez celui-ci comme "
                                 "nouvelle référence."))
        else:
            advice.append(Advice("Séance", "info", "Pas de différence démontrée",
                                 f"Par rapport au réglage {parent.number}, l'écart reste dans la dispersion des tirs. "
                                 "Gardez le réglage le plus simple, ou essayez un pas plus grand dans le même sens."))

    # Piste suivante, d'après le dernier tir du réglage dont on repart
    entry = base.runs[-1]
    cfg = Config.from_dict(entry.run.config)
    cfg.transmission = transmission
    pistes = [a for a in analyse_tuning(entry.result, cfg).advice if a.level == "piste"]
    for piste in pistes[:2]:
        advice.append(Advice(piste.topic, "piste", f"Piste suivante : {piste.title[0].lower()}{piste.title[1:]}",
                             piste.detail))
    if not pistes:
        advice.append(Advice("Séance", "info", "Pas de piste évidente sur le dernier tir",
                             "L'embrayage et le variateur semblent bien placés. Pour gagner encore, essayez la "
                             "carburation (du plus riche vers le plus pauvre, en lisant la bougie) ou l'échappement."))
