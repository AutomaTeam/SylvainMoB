"""Assistant de dépannage : vérification guidée du montage et arbres de questions par symptôme.

La vérification guidée fait passer le banc par des états connus (au repos, rouleau tourné à la
main, ralenti, coups de gaz) et compare ce que l'Arduino reçoit à ce que le plan de montage
prévoit. Chaque écart est relié à ses causes probables, classées d'après le plan.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np

from . import FIRMWARE_VERSION
from . import ardyno as shield_data
from .ardyno import pin_text
from .config import Config
from .diagnostics import (
    AUTOTEST_HZ_B,
    AUTOTEST_HZ_R,
    ardyno_needs_firmware,
    autotest_verdict,
    firmware_is_outdated,
)
from .installation import (
    Cause,
    Installation,
    PeriodStats,
    causes_for,
    check_plan,
    expected_values,
    looks_like_mains,
    period_stats,
    spark_coincidence,
)
from .protocol import LinkStats

HAND_TURNS = 5


# --- Mesure sur une fenêtre de temps ----------------------------------------------


@dataclass
class Counters:
    """Compteurs du firmware et de la liaison à un instant donné."""

    rejected_b: int = 0
    rejected_r: int = 0
    resets: int = 0
    lost_buffer: int = 0
    lost_link: int = 0
    corrupted: int = 0

    @classmethod
    def of(cls, stats: LinkStats) -> Counters:
        return cls(stats.rejected_b, stats.rejected_r, stats.resets, stats.lost_buffer, stats.lost_link,
                   stats.corrupted)


@dataclass
class Measurement:
    duration_s: float
    t_b: np.ndarray
    t_r: np.ndarray
    rejected_b: int = 0
    rejected_r: int = 0
    resets: int = 0
    lost: int = 0
    corrupted: int = 0

    @classmethod
    def between(cls, t_b, t_r, duration_s: float, before: Counters, after: Counters) -> Measurement:
        # Après un redémarrage, les compteurs du firmware repartent de zéro : un écart négatif ne veut rien dire
        resets = max(after.resets - before.resets, 0)

        def delta(a: int, b: int) -> int:
            return b if resets else max(b - a, 0)

        return cls(duration_s, np.asarray(t_b, dtype=np.int64), np.asarray(t_r, dtype=np.int64),
                   delta(before.rejected_b, after.rejected_b), delta(before.rejected_r, after.rejected_r), resets,
                   delta(before.lost_buffer, after.lost_buffer) + delta(before.lost_link, after.lost_link),
                   max(after.corrupted - before.corrupted, 0))

    @property
    def n_b(self) -> int:
        return len(self.t_b)

    @property
    def n_r(self) -> int:
        return len(self.t_r)

    @property
    def rate_b(self) -> float:
        return self.n_b / self.duration_s if self.duration_s > 0 else 0.0

    @property
    def rate_r(self) -> float:
        return self.n_r / self.duration_s if self.duration_s > 0 else 0.0


# --- Résultat d'une étape -------------------------------------------------------


@dataclass
class Issue:
    level: str  # "error", "warn" ou "info"
    title: str
    detail: str = ""
    problem: str = ""  # clé de banc.installation.causes_for
    fix: str = ""  # correction de réglage applicable d'un clic
    fix_label: str = ""


@dataclass
class StepResult:
    level: str  # "ok", "warn" ou "error"
    summary: str
    issues: list[Issue] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.level != "error"


def _result(issues: list[Issue], ok_text: str) -> StepResult:
    if any(i.level == "error" for i in issues):
        first = next(i for i in issues if i.level == "error")
        return StepResult("error", first.title, issues)
    if any(i.level == "warn" for i in issues):
        first = next(i for i in issues if i.level == "warn")
        return StepResult("warn", first.title, issues)
    return StepResult("ok", ok_text, issues)


def causes_of(issue: Issue, inst: Installation, cfg: Config, count: int = 4) -> list[Cause]:
    if not issue.problem:
        return []
    return causes_for(issue.problem, inst, cfg)[:count]


def _common_issues(m: Measurement, issues: list[Issue], engine: bool) -> None:
    if m.resets:
        issues.append(Issue("error", f"L'Arduino a redémarré {m.resets} fois pendant la mesure",
                            "Moteur tournant, ce sont presque toujours des parasites d'allumage qui passent par "
                            "l'alimentation ou les masses." if engine else
                            "Moteur arrêté : alimentation USB, câble ou faux contact.",
                            "resets" if engine else "link_loss"))
    if m.lost:
        issues.append(Issue("error", f"{m.lost} impulsions perdues entre l'Arduino et le PC",
                            "Le tampon de l'UNO a débordé ou la liaison USB a perdu des lignes.", "link_loss"))


# --- Les étapes -----------------------------------------------------------------


@dataclass(frozen=True)
class Step:
    key: str
    title: str
    instruction: str  # texte à trous rempli avec expected_values
    duration_s: float = 0.0  # 0 : contrôle immédiat, sans mesure
    settle_s: float = 0.0  # attente avant de commencer à mesurer
    manual_end: bool = False  # l'utilisateur dit quand c'est fini
    sim: str = ""  # scénario joué par le simulateur pendant l'étape


STEPS: list[Step] = [
    Step("plan", "Plan de montage",
         "Le logiciel relit le plan de montage décrit dans la page <b>Câblage</b>. S'il ne correspond pas à votre "
         "banc, corrigez-le d'abord : tout ce qui suit s'y réfère."),
    Step("link", "Liaison avec l'Arduino",
         "Branchez l'UNO en USB, choisissez son port dans le <b>Tableau de bord</b> et cliquez sur "
         "<b>Connecter</b>. Le simulateur convient aussi pour découvrir l'assistant."),
    Step("autotest", "Autotest de l'Arduino",
         "Débranchez les fils de signal de D2 et D3, puis reliez avec deux fils <b>D5 à D2</b> et <b>D6 à D3</b>. "
         "L'UNO va se générer lui-même 100 Hz et 10 Hz : on vérifie l'Arduino et la liaison sans aucun capteur.",
         duration_s=3.0, settle_s=1.0, sim="autotest"),
    Step("rest", "Au repos",
         "Retirez les deux fils d'autotest et rebranchez les capteurs sur D2 et D3. <b>Moteur arrêté, rouleau "
         "immobile</b>, aimant loin du capteur. Il ne doit arriver aucune impulsion.",
         duration_s=5.0, settle_s=1.0, sim="stop"),
    Step("hand", "Rouleau tourné à la main",
         f"Faites un repère à la craie sur le rouleau, puis tournez-le à la main, lentement, de <b>{HAND_TURNS} tours "
         "exactement</b>. Avec {magnets} aimant(s), le logiciel doit compter <b>{five_turns} impulsions</b>. "
         "Cliquez sur <b>Terminé</b> une fois les tours faits.",
         duration_s=45.0, manual_end=True, sim="hand"),
    Step("idle", "Moteur au ralenti",
         "Démarrez le moteur et laissez-le <b>au ralenti</b>, la roue arrière immobile sur le rouleau (embrayage "
         "décollé). Ralenti prévu dans le plan : environ {idle_rpm} tr/min, soit {idle_hz} étincelles par seconde.",
         duration_s=8.0, settle_s=1.5, sim="idle"),
    Step("rev", "Coups de gaz, rouleau entraîné",
         "Donnez quelques <b>coups de gaz progressifs</b> pour entraîner le rouleau, sans dépasser la mi-vitesse. "
         "On vérifie que le rouleau reste propre quand l'allumage travaille. Cliquez sur <b>Terminé</b> quand "
         "c'est fait.",
         duration_s=20.0, settle_s=0.5, manual_end=True, sim="rev"),
]
STEP_KEYS = [s.key for s in STEPS]


def step_by_key(key: str) -> Step:
    return STEPS[STEP_KEYS.index(key)]


def instruction_text(step: Step, inst: Installation, cfg: Config) -> str:
    text = step.instruction
    if inst.ardyno:
        text = shield_data.STEP_TEXTS.get(step.key) or pin_text(text, True)
    return text.format(**expected_values(inst, cfg))


def issues_for_wiring(issues: list[Issue], inst: Installation) -> list[Issue]:
    """Les textes sont écrits pour le câblage classique : l'ardyno échange D2 et D3 et n'a pas de R1 à régler."""
    if not inst.ardyno:
        return issues
    return [replace(i, title=pin_text(i.title, True), detail=pin_text(i.detail, True).replace(" (R1 plus forte)", ""))
            for i in issues]


def evaluate_plan(inst: Installation, cfg: Config) -> StepResult:
    findings = check_plan(inst, cfg)
    issues = [Issue(f.level, f.title, f.detail, fix=f.fix, fix_label=f.fix_label)
              for f in findings if f.level in ("error", "warn")]
    errors = sum(1 for f in findings if f.level == "error")
    warns = sum(1 for f in findings if f.level == "warn")
    if errors:
        return StepResult("error", f"Le plan contient {errors} erreur(s) de montage à corriger d'abord", issues)
    if warns:
        return StepResult("warn", f"Plan correct, {warns} point(s) à surveiller", issues)
    return StepResult("ok", "Plan de montage sans erreur", issues)


def evaluate_link(connected: bool, simulated: bool, stats: LinkStats, warning: str = "",
                  inst: Installation | None = None) -> StepResult:
    if not connected:
        return StepResult("error", "Arduino non connecté", [Issue(
            "error", "Arduino non connecté",
            "Connectez-le depuis le Tableau de bord. S'il n'apparaît pas dans la liste des ports, suivez le "
            "dépannage « Le PC ne trouve pas l'Arduino ».")])
    if warning:
        return StepResult("error", "L'Arduino ne répond pas", [Issue("error", "L'Arduino ne répond pas", warning)])
    if not stats.firmware:
        return StepResult("warn", "Firmware pas encore identifié", [Issue(
            "warn", "Firmware pas encore identifié", "L'UNO redémarre à l'ouverture du port : patienter 2 secondes "
            "puis recommencer l'étape.")])
    if inst is not None and ardyno_needs_firmware(stats, inst):
        title = f"Firmware {stats.firmware} : il ne connaît pas la carte ardyno"
        return StepResult("error", title, [Issue(
            "error", title, f"Téléverser la version {FIRMWARE_VERSION} depuis la page Câblage : régime et vitesse "
            "arrivent sinon sur les entrées échangées.")])
    if firmware_is_outdated(stats):
        return StepResult("warn", f"Firmware {stats.firmware} : ce logiciel fournit la {FIRMWARE_VERSION}", [Issue(
            "warn", f"Firmware {stats.firmware} : ce logiciel fournit la {FIRMWARE_VERSION}",
            "Le téléverser depuis la page Câblage.")])
    return StepResult("ok", "Simulateur connecté" if simulated else f"{stats.board_label} connecté, firmware {stats.firmware}")


def evaluate_autotest(m: Measurement) -> StepResult:
    verdict = autotest_verdict(m.rate_b, m.rate_r)
    issues = [Issue(v.level, v.title, v.detail) for v in verdict if v.level != "ok"]
    if m.n_b == 0 and m.n_r == 0:
        issues = [Issue("error", "Aucun signal reçu",
                        "Les fils D5-D2 et D6-D3 sont-ils en place ? Si oui, retéléverser le firmware.")]
    _common_issues(m, issues, engine=False)
    return _result(issues, f"Autotest réussi : {m.rate_b:.0f} Hz sur D2 et {m.rate_r:.0f} Hz sur D3")


def _mains_issue(times: np.ndarray, pin: str) -> Issue | None:
    hum = looks_like_mains(times)
    if not hum:
        return None
    return Issue("error", f"Ronflement du secteur ({hum:.0f} Hz) sur {pin}",
                 f"Des impulsions parfaitement régulières à {hum:.0f} Hz : l'entrée {pin} flotte et recopie le "
                 "secteur. Un fil ou une masse est débranché.", "mains_d2" if pin == "D2" else "mains_d3")


def evaluate_rest(m: Measurement, inst: Installation, cfg: Config) -> StepResult:
    issues: list[Issue] = []
    if m.n_b >= 3:
        if m.rate_b >= 0.6 * AUTOTEST_HZ_B and abs(m.rate_b - AUTOTEST_HZ_B) < 5:
            issues.append(Issue("error", "Le fil d'autotest D5-D2 est encore branché", "Le retirer."))
        else:
            issues.append(_mains_issue(m.t_b, "D2") or Issue(
                "error", f"{m.n_b} impulsions sur D2 moteur arrêté",
                "Rien ne devrait arriver. Entrée D2 mal rappelée au 5 V ou parasites.", "mains_d2"))
    if m.n_r >= 3:
        if abs(m.rate_r - AUTOTEST_HZ_R) < 1:
            issues.append(Issue("error", "Le fil d'autotest D6-D3 est encore branché", "Le retirer."))
        else:
            issues.append(_mains_issue(m.t_r, "D3") or Issue(
                "error", f"{m.n_r} impulsions sur D3 rouleau immobile",
                "Le rouleau a-t-il bougé ? Sinon le capteur oscille : aimant juste à la limite de détection, "
                "sortie sans résistance de rappel ou masse non reliée.", "mains_d3"))
    elif 0 < m.n_r < 3:
        issues.append(Issue("info", f"{m.n_r} impulsion(s) isolée(s) sur D3",
                            "Rouleau qui a légèrement bougé ? Sans gravité si cela ne se répète pas."))
    _common_issues(m, issues, engine=False)
    return _result(issues, "Aucune impulsion parasite au repos")


def evaluate_hand(m: Measurement, inst: Installation, cfg: Config, turns: int = HAND_TURNS) -> StepResult:
    expected = turns * max(cfg.pulses_per_rev, 1)
    got = m.n_r
    issues: list[Issue] = []
    if got == 0 and m.n_b >= max(expected - 1, 2):
        issues.append(Issue("error", f"Les impulsions du rouleau arrivent sur D2 ({m.n_b} reçues)",
                            "Les fils de signal sont échangés : rouleau sur D3, bougie sur D2.", "no_roller"))
    elif got == 0:
        issues.append(Issue("error", "Aucune impulsion rouleau", "Le capteur ne voit rien passer, ou son signal "
                            "n'arrive pas jusqu'à D3.", "no_roller"))
    elif got < expected - 1:
        issues.append(Issue("error", f"{got} impulsions pour {expected} attendues : des passages sont manqués",
                            "Le capteur ne détecte pas chaque passage.", "roller_missing"))
    elif got > expected + 1:
        stats = period_stats(m.t_r)
        if cfg.pulses_per_rev > 1 and got % turns == 0 and got // turns != cfg.pulses_per_rev:
            detail = (f"Exactement {got // turns} par tour : y a-t-il {got // turns} aimants et non "
                      f"{cfg.pulses_per_rev} ? Corriger alors le plan.")
        else:
            detail = ("Des impulsions en trop : rebonds ou passage compté plusieurs fois"
                      + (" (périodes très courtes relevées)." if stats.short_ratio > 0.05 else "."))
        issues.append(Issue("error", f"{got} impulsions pour {expected} attendues : il y en a trop", detail,
                            "roller_extra"))
    elif got != expected:
        issues.append(Issue("info", f"{got} impulsions pour {expected} attendues",
                            "À un près : normal si le dernier tour n'était pas tout à fait complet."))
    if m.rejected_r > max(2, got // 2):
        issues.append(Issue("info", f"{m.rejected_r} fronts filtrés par l'anti-rebond rouleau",
                            "Le signal rebondit au passage de l'aimant, mais le firmware le nettoie."))
    _common_issues(m, issues, engine=False)
    return _result(issues, f"{got} impulsions pour {turns} tours : le capteur rouleau compte juste")


def _spark_issues(m: Measurement, cfg: Config, issues: list[Issue]) -> PeriodStats:
    stats = period_stats(m.t_b)
    if stats.short_ratio > 0.05:
        issues.append(Issue("error", f"Étincelles comptées en double ({stats.short_ratio * 100:.0f} % des périodes)",
                            "Des impulsions arrivent juste après l'étincelle : oscillations captées par la pince.",
                            "spark_doubles", "blanking_b" if cfg.blanking_bougie_us < 1500 else "",
                            "Allonger l'anti-rebond bougie"))
    if stats.long_ratio > 0.05:
        issues.append(Issue("warn", f"Étincelles manquées ({stats.long_ratio * 100:.0f} % des périodes)",
                            "Des trous dans le signal bougie : la pince ne détecte pas toutes les étincelles.",
                            "spark_missing"))
    total = m.n_b + m.rejected_b
    if total >= 20 and m.rejected_b / total > 0.5:
        issues.append(Issue("info", f"{m.rejected_b / total * 100:.0f} % des fronts bougie filtrés",
                            "L'anti-rebond élimine des rebonds : il fait son travail, mais un signal plus net "
                            "(R1 plus forte) serait préférable."))
    return stats



def evaluate_idle(m: Measurement, inst: Installation, cfg: Config) -> StepResult:
    issues: list[Issue] = []
    if m.n_b < 5:
        if m.n_r >= 20 and not looks_like_mains(m.t_r):
            issues.append(Issue("error", "Rien sur D2, mais un signal rapide sur D3",
                                "Les fils sont échangés : bougie sur D2, rouleau sur D3.", "no_spark"))
        else:
            issues.append(Issue("error", "Aucune étincelle détectée, moteur tournant",
                                "Le signal de la pince n'arrive pas jusqu'à D2.", "no_spark"))
        _common_issues(m, issues, engine=True)
        return _result(issues, "")
    rpm = m.rate_b * 60.0 / max(cfg.sparks_per_rev, 0.1)
    ratio = rpm / max(inst.idle_rpm, 1.0)
    _spark_issues(m, cfg, issues)
    doubles = any(i.problem == "spark_doubles" for i in issues)
    if 1.6 <= ratio <= 2.6 and not doubles:
        issues.append(Issue("warn", f"Ralenti mesuré à {rpm:.0f} tr/min : environ le double du prévu",
                            f"Plan : {inst.idle_rpm:.0f} tr/min. Si le moteur ralentit vraiment à cette valeur, "
                            "corriger le ralenti prévu dans le plan.", "idle_double"))
    elif 0.35 <= ratio <= 0.62:
        issues.append(Issue("warn", f"Ralenti mesuré à {rpm:.0f} tr/min : environ la moitié du prévu",
                            f"Plan : {inst.idle_rpm:.0f} tr/min.", "idle_half"))
    elif ratio > 2.6 or ratio < 0.35:
        issues.append(Issue("warn", f"Ralenti mesuré à {rpm:.0f} tr/min, loin des {inst.idle_rpm:.0f} prévus",
                            "Vérifier le ralenti prévu dans le plan et le réglage d'étincelles par tour."))

    if m.n_r >= 3:
        coincidence = spark_coincidence(m.t_b, m.t_r)
        if coincidence > 0.5:
            issues.append(Issue("error", "Chaque étincelle crée une fausse impulsion rouleau",
                                f"{m.n_r} impulsions sur D3 alors que la roue est immobile, toutes au même instant "
                                "qu'une étincelle : parasites d'allumage.", "noise_engine"))
        elif looks_like_mains(m.t_r):
            issues.append(_mains_issue(m.t_r, "D3"))
        else:
            issues.append(Issue("warn", f"{m.n_r} impulsions rouleau au ralenti",
                                "La roue tourne-t-elle (embrayage qui lèche) ? Sinon, parasites.", "roller_extra"))
    if m.rejected_r >= 5:
        issues.append(Issue("warn", f"{m.rejected_r} parasites filtrés sur D3 moteur au ralenti",
                            "Le firmware les élimine, mais à haut régime certains passeront.", "noise_engine"))
    _common_issues(m, issues, engine=True)
    return _result(issues, f"Ralenti à {rpm:.0f} tr/min, signal bougie propre, rouleau silencieux")


def at_ceiling(times: np.ndarray, blanking_us: float) -> bool:
    """Au moins 3 périodes à moins de 15 % au-dessus de l'anti-rebond, cohérentes avec leurs voisines.

    Un parasite qui suit une vraie impulsion est lui aussi coupé à la durée de l'anti-rebond, mais sa
    période est bien plus courte que celles qui l'entourent : ce n'est pas un plafond de vitesse.
    """
    periods = np.diff(np.asarray(times, dtype=np.float64))
    periods = periods[periods > 0]
    if len(periods) < 3:
        return False
    pad = np.pad(periods, 4, mode="edge")
    local = np.median(np.lib.stride_tricks.sliding_window_view(pad, 9), axis=1)
    near = (periods <= blanking_us * 1.15) & (periods >= 0.75 * local)
    return int(np.sum(near)) >= 3


_at_ceiling = at_ceiling


def cut_by_blanking(times: np.ndarray, rejected: int, blanking_us: float) -> bool:
    """L'anti-rebond coupe de vraies impulsions : plafond atteint, ou largement dépassé.

    Au-delà du double de la limite, une impulsion sur deux est rejetée et les périodes gardées
    s'éloignent de l'anti-rebond : on le reconnaît à beaucoup de rejets avec des périodes encore
    courtes. Des parasites, eux, sont rejetés entre des périodes bien plus longues.
    """
    if at_ceiling(times, blanking_us):
        return True
    periods = np.diff(np.asarray(times, dtype=np.float64))
    periods = periods[periods > 0]
    total = len(times) + rejected
    return (len(periods) >= 10 and total >= 20 and rejected / total > 0.25
            and float(np.median(periods)) < 2.5 * blanking_us)


def evaluate_rev(m: Measurement, inst: Installation, cfg: Config) -> StepResult:
    issues: list[Issue] = []
    if m.n_b < 5:
        issues.append(Issue("error", "Aucune étincelle détectée", "Le signal bougie n'arrive pas.", "no_spark"))
    if m.n_r < 5:
        issues.append(Issue("error", "Le rouleau n'a presque rien compté",
                            "Le rouleau a-t-il tourné ? Si oui, son signal n'arrive pas.", "no_roller"))
    if issues:
        _common_issues(m, issues, engine=True)
        return _result(issues, "")
    _spark_issues(m, cfg, issues)
    roller = period_stats(m.t_r)
    coincidence = spark_coincidence(m.t_b, m.t_r)
    if roller.short_ratio > 0.03:
        noisy = coincidence > 0.2
        issues.append(Issue("error" if roller.short_ratio > 0.08 else "warn",
                            f"Impulsions rouleau en trop ({roller.short_ratio * 100:.0f} % des périodes)",
                            "Elles tombent au moment des étincelles : parasites d'allumage." if noisy else
                            "Des périodes anormalement courtes : impulsions parasites.",
                            "noise_engine" if noisy else "roller_extra"))
    ceiling_r = cut_by_blanking(m.t_r, m.rejected_r, cfg.blanking_rouleau_us)
    if roller.long_ratio > 0.03 and not ceiling_r:
        issues.append(Issue("error" if roller.long_ratio > 0.08 else "warn",
                            f"Impulsions rouleau manquées ({roller.long_ratio * 100:.0f} % des périodes)",
                            "Des passages d'aimant ne sont pas vus.", "roller_missing"))
    # Des périodes collées à l'anti-rebond : il coupe de vraies impulsions, ce ne sont pas des parasites
    if ceiling_r:
        issues.append(Issue("error", f"La vitesse touche le plafond de l'anti-rebond ({cfg.speed_limit_kmh():.0f} "
                            "km/h)", "Au-delà, de vraies impulsions sont coupées : la vitesse affichée plafonne, voire "
                                "tombe de moitié.",
                            "roller_missing", "blanking_r", "Appliquer l'anti-rebond conseillé"))
    if not any(i.problem == "spark_doubles" for i in issues) and cut_by_blanking(m.t_b, m.rejected_b,
                                                                                  cfg.blanking_bougie_us):
        issues.append(Issue("error", f"Le régime touche le plafond de l'anti-rebond ({cfg.rpm_limit():.0f} tr/min)",
                            "Au-delà, de vraies étincelles sont coupées.", "spark_missing",
                            "blanking_b", "Appliquer l'anti-rebond conseillé"))
    total_r = m.n_r + m.rejected_r
    if not ceiling_r and total_r >= 20 and m.rejected_r / total_r > 0.3:
        issues.append(Issue("warn", f"{m.rejected_r / total_r * 100:.0f} % des fronts rouleau filtrés",
                            "Beaucoup de parasites sur D3 : le firmware les élimine, mais la marge est faible.",
                            "noise_engine"))
    _common_issues(m, issues, engine=True)
    return _result(issues, "Rouleau et allumage propres moteur en charge : le banc est prêt pour un tir")


def evaluate(step: Step, m: Measurement | None, inst: Installation, cfg: Config) -> StepResult:
    result = _evaluate(step, m, inst, cfg)
    return replace(result, summary=pin_text(result.summary, inst.ardyno), issues=issues_for_wiring(result.issues, inst))


def _evaluate(step: Step, m: Measurement | None, inst: Installation, cfg: Config) -> StepResult:
    if step.key == "autotest":
        return evaluate_autotest(m)
    if step.key == "rest":
        return evaluate_rest(m, inst, cfg)
    if step.key == "hand":
        return evaluate_hand(m, inst, cfg)
    if step.key == "idle":
        return evaluate_idle(m, inst, cfg)
    if step.key == "rev":
        return evaluate_rev(m, inst, cfg)
    raise KeyError(step.key)


# --- Dépannage par symptôme -----------------------------------------------------


@dataclass(frozen=True)
class Node:
    text: str
    options: tuple[tuple[str, str], ...] = ()  # (réponse, nœud suivant ou "arbre:<clé>")
    problem: str = ""  # conclusion : causes classées d'après le plan
    hint: str = ""  # mesure en direct à afficher : "connected", "d2", "d3"


@dataclass(frozen=True)
class Tree:
    title: str
    start: str
    nodes: dict[str, Node]


YES, NO = "Oui", "Non"

TREES: dict[str, Tree] = {
    "no_rpm": Tree("Pas de régime, moteur tournant", "connected", {
        "connected": Node("L'UNO est-il connecté (« UNO connecté » en bas de la barre de gauche) ?",
                          ((YES, "autotest"), (NO, "arbre:no_link")), hint="connected"),
        "autotest": Node("Page <b>Diagnostic</b>, reliez D5 à D2 et lancez l'autotest. D2 reçoit-il 100 Hz ?",
                         ((YES, "led"), (NO, "end_uno"))),
        "end_uno": Node("L'entrée D2 de l'UNO ou le fil d'autotest est en cause. Vérifier que rien d'autre n'est "
                        "branché sur D2 pendant l'autotest, puis retéléverser le firmware depuis la page Câblage. "
                        "Si l'autotest échoue toujours, la broche D2 de l'UNO est sans doute abîmée."),
        "led": Node("Retirez le fil d'autotest et rebranchez la pince. Moteur tournant, le compteur "
                    "<b>D3</b> de la page Diagnostic augmente-t-il au rythme du moteur ?",
                    ((YES, "end_swap"), (NO, "d2_rest"), ("Je ne sais pas", "d2_rest")), hint="d3"),
        "end_swap": Node("Le signal bougie arrive sur D3 : les fils de signal sont échangés. Bougie sur D2, rouleau "
                         "sur D3 (le schéma page 3 du PDF indique à tort la pin 3).", problem="no_spark"),
        "d2_rest": Node("Moteur arrêté, mesurez au multimètre la tension entre <b>D2 et GND</b>. Que lisez-vous ?",
                        (("Environ 5 V", "supply"), ("0 V ou presque", "end_d2_low"), ("Autre chose", "end_d2_mid"))),
        "end_d2_low": Node("D2 est collée à la masse en permanence : le phototransistor du PC817 conduit toujours, "
                           "ou il est monté à l'envers (broches 3 et 4). Débrancher le fil D2 : si la tension remonte "
                           "à 5 V sur l'UNO, c'est le montage.", problem="d2_low"),
        "end_d2_mid": Node("Tension intermédiaire : R4 trop faible, ou PC817 qui conduit à moitié (LED alimentée en "
                           "permanence par un 2N2222 qui fuit ou monté à l'envers).", problem="no_spark"),
        "supply": Node("Mesurez l'alimentation de l'étage bougie ({spark_supply}) entre son + et sa masse. Lisez-vous "
                       "environ 5 V ?", ((YES, "inject"), (NO, "end_supply"))),
        "end_supply": Node("L'étage bougie n'est pas alimenté : pile vide, régulateur mal orienté, fil coupé. Sans "
                           "alimentation, la LED du PC817 ne peut pas s'allumer."),
        "inject": Node("Débranchez la pince. Avec un fil, touchez brièvement l'entrée de R1 avec le + 5 V de l'étage "
                       "bougie. Le compteur D2 augmente-t-il à chaque contact ?", ((YES, "end_pickup"),
                                                                                (NO, "end_stage")), hint="d2"),
        "end_pickup": Node("Le circuit fonctionne : c'est la pince qui ne capte pas assez. La serrer contre le fil "
                           "de bougie, faire 2 ou 3 tours de fil autour, ou baisser R1 (actuellement {r1}).",
                           problem="no_spark"),
        "end_stage": Node("Le problème est entre R1 et D2 : transistor, PC817 ou R2. Vérifier l'orientation de chaque "
                          "composant.", problem="no_spark"),
    }),
    "rpm_wrong": Tree("Régime faux ou instable", "kind", {
        "kind": Node("Qu'observez-vous sur le régime ?",
                     (("Environ le double de la réalité", "end_double"), ("Environ la moitié", "end_half"),
                      ("Il saute, avec des pics", "short"), ("Je ne sais pas", "end_unknown"))),
        "end_double": Node("Régime doublé.", problem="idle_double"),
        "end_half": Node("Régime divisé par deux.", problem="idle_half"),
        "end_unknown": Node("Lancez la <b>vérification guidée</b> : l'étape « Moteur au ralenti » mesure le ralenti "
                            "et le compare au plan."),
        "short": Node("Page <b>Diagnostic</b>, graphique « Période entre étincelles » : voyez-vous des points "
                      "tombés près de zéro ?", ((YES, "end_doubles"), (NO, "long")), hint="d2"),
        "end_doubles": Node("Des étincelles sont comptées en double.", problem="spark_doubles"),
        "long": Node("Voyez-vous des points à environ deux fois la valeur normale ?",
                     ((YES, "end_missing"), (NO, "end_real"))),
        "end_missing": Node("Des étincelles ne sont pas vues.", problem="spark_missing"),
        "end_real": Node("Le signal est propre : le régime varie vraiment. Carburation, prise d'air, allumage ou "
                         "embrayage qui patine : voir les conseils de la page Analyse."),
    }),
    "no_speed": Tree("Pas de vitesse rouleau", "autotest", {
        "autotest": Node("Page <b>Diagnostic</b>, reliez D6 à D3 et lancez l'autotest. D3 reçoit-il 10 Hz ?",
                         ((YES, "rest"), (NO, "end_uno"))),
        "end_uno": Node("L'entrée D3 de l'UNO ou le fil d'autotest est en cause. Retéléverser le firmware depuis la "
                        "page Câblage ; si l'autotest échoue toujours, la broche D3 est sans doute abîmée."),
        "rest": Node("Rouleau immobile, aimant loin du capteur, mesurez entre <b>D3 et GND</b>. Le calcul du plan "
                     "donne {d3_rest}. Que lisez-vous ?",
                     (("Environ cette valeur", "active"), ("0 V ou presque", "end_low"),
                      ("Plus de 5 V", "end_high"), ("Autre chose", "end_other"))),
        "end_low": Node("D3 est tirée à la masse en permanence : capteur qui détecte tout le temps (aimant ou pièce "
                        "métallique trop proche), capteur « normalement fermé », ou pont diviseur mal câblé.",
                        problem="d3_low"),
        "end_high": Node("<b>Débranchez D3 tout de suite</b> : plus de 5 V abîment l'UNO. Pont diviseur absent ou "
                         "mal câblé, ou capteur avec une résistance de rappel interne vers son +V.",
                         problem="d3_high"),
        "end_other": Node("La tension mesurée ne correspond pas au plan : vérifier les valeurs des résistances "
                          "(rappel {pullup}, pont {div_top} / {div_bottom}) et la masse commune.", problem="no_roller"),
        "active": Node("Amenez maintenant l'aimant devant le capteur en tournant le rouleau. La tension descend-elle "
                       "vers {d3_active} (la LED du capteur s'allume, s'il en a une) ?",
                       ((YES, "end_wire"), (NO, "supply")), hint="d3"),
        "end_wire": Node("Le capteur fonctionne et la tension bouge : le signal se perd entre le capteur et D3, ou "
                         "le front est trop lent. Vérifier le fil D3 et la masse commune.", problem="no_roller"),
        "supply": Node("Mesurez l'alimentation du capteur entre ses fils + et GND ({sensor_wires}). Lisez-vous "
                       "{sensor_v} ?", ((YES, "end_gap"), (NO, "end_supply"))),
        "end_gap": Node("Le capteur est alimenté mais ne voit rien : distance, cible ou orientation.",
                        problem="no_roller"),
        "end_supply": Node("Le capteur n'est pas alimenté : alimentation éteinte, fil coupé, ou − de l'alimentation "
                           "non relié. Il lui faut au moins {sensor_min}."),
    }),
    "speed_spikes": Tree("La vitesse saute, pics de puissance", "engine", {
        "engine": Node("Les sauts apparaissent-ils seulement moteur tournant ?",
                       ((YES, "end_noise"), (NO, "hand"), ("Je ne sais pas", "hand"))),
        "end_noise": Node("Ce sont des parasites d'allumage captés par le circuit du rouleau.",
                          problem="noise_engine"),
        "hand": Node("Moteur arrêté, tournez le rouleau à la main. Page <b>Diagnostic</b>, « Période du rouleau » : "
                     "que voyez-vous ?", (("Des trous (périodes doublées)", "end_missing"),
                                          ("Des pics vers zéro (périodes courtes)", "end_extra"),
                                          ("Rien d'anormal", "end_fine")), hint="d3"),
        "end_missing": Node("Des passages d'aimant sont manqués.", problem="roller_missing"),
        "end_extra": Node("Des impulsions en trop arrivent.", problem="roller_extra"),
        "end_fine": Node("Le capteur est propre à basse vitesse. Lancez la <b>vérification guidée</b> jusqu'à "
                         "l'étape « Coups de gaz » : elle vérifie aussi le plafond de l'anti-rebond."),
    }),
    "resets": Tree("L'Arduino redémarre ou se déconnecte", "engine", {
        "engine": Node("Cela arrive-t-il aussi moteur arrêté ?", ((NO, "end_ignition"), (YES, "usb"))),
        "end_ignition": Node("Seulement moteur tournant : les parasites d'allumage passent par l'alimentation ou les "
                             "masses.", problem="resets"),
        "usb": Node("Le câble USB est-il court (moins de 2 m), bien enfoncé, sans rallonge ni hub ?",
                    ((YES, "end_power"), (NO, "end_cable"))),
        "end_cable": Node("Remplacer le câble par un câble court et de bonne qualité, branché directement sur le PC."),
        "end_power": Node("Port USB qui coupe : désactiver la mise en veille USB de Windows (Gestionnaire de "
                          "périphériques, concentrateur USB, gestion de l'alimentation), essayer un autre port. "
                          "Vérifier aussi qu'aucun fil du montage ne touche une broche de l'UNO.",
                          problem="link_loss"),
    }),
    "no_link": Tree("Le PC ne trouve pas l'Arduino", "listed", {
        "listed": Node("Branchez l'UNO. Apparaît-il dans la liste des ports du <b>Tableau de bord</b> ?",
                       ((YES, "flash"), (NO, "led"))),
        "led": Node("La LED « ON » de l'UNO est-elle allumée ?", ((YES, "end_driver"), (NO, "end_dead"))),
        "end_driver": Node("Windows ne reconnaît pas la carte. Les UNO compatibles à puce CH340 demandent leur pilote "
                           "(chercher « pilote CH340 »). Essayer aussi un autre câble : certains ne font que "
                           "la charge."),
        "end_dead": Node("La carte n'est pas alimentée : câble ou port USB défectueux. Essayer un autre câble et un "
                         "autre port."),
        "flash": Node("Le téléversement du firmware (page <b>Câblage</b>) réussit-il ?",
                      ((YES, "end_connect"), (NO, "end_flash"))),
        "end_connect": Node("Le firmware est en place : choisir ce port dans le Tableau de bord et cliquer sur "
                            "Connecter. Fermer l'IDE Arduino ou tout moniteur série qui garderait le port."),
        "end_flash": Node("Port occupé par un autre logiciel (IDE Arduino, moniteur série), carte qui n'est pas une "
                          "UNO, ou rien ne doit être branché sur D0 et D1 pendant le téléversement."),
    }),
    "power_wrong": Tree("La puissance paraît fausse", "inertia", {
        "inertia": Node("Avez-vous mesuré l'inertie du rouleau par masse tombante (page <b>Réglages</b>) ?",
                        ((YES, "speed"), (NO, "end_inertia"))),
        "end_inertia": Node("C'est le point le plus important : une erreur de 10 % sur l'inertie donne 10 % d'erreur "
                            "sur la puissance. Faire la mesure par masse tombante, puis recalculer les tirs."),
        "speed": Node("La vitesse affichée correspond-elle à un GPS ou au compteur de la mobylette ?",
                      ((YES, "rpm"), (NO, "end_speed"))),
        "end_speed": Node("Diamètre du rouleau ({diameter}) ou nombre d'aimants ({magnets}) faux. Vérification "
                          "simple : 5 tours à la main doivent donner {five_turns} impulsions (vérification guidée).",
                          problem="roller_missing"),
        "rpm": Node("Le régime correspond-il à un compte-tours ?", ((YES, "end_fine"), (NO, "arbre:rpm_wrong"))),
        "end_fine": Node("Les mesures de base sont cohérentes. Restent : la correction de l'air (page Réglages), un "
                         "pneu sous-gonflé qui glisse sur le rouleau, ou un tir trop court pour stabiliser la "
                         "mesure."),
    }),
    "air": Tree("Capteur d'air non détecté", "kind", {
        "kind": Node("Votre module est-il un BME280 ou un BMP280 ?", ((YES, "end_wiring"), (NO, "end_model"))),
        "end_model": Node("Seuls le BME280 et le BMP280 sont pris en charge (BMP180, BME680 ou DHT22 ne le sont pas). "
                          "Sans capteur, la correction DIN utilise les valeurs saisies dans les réglages."),
        "end_wiring": Node("Le capteur est compatible : le câblage est en cause.", problem="air_missing"),
    }),
}


def _ardyno_trees() -> dict[str, Tree]:
    trees = {}
    for key, tree in TREES.items():
        special = shield_data.TREE_NODES.get(key)
        nodes = ({name: Node(text, options, problem, hint) for name, (text, options, problem, hint) in special.items()}
                 if special else {name: replace(n, text=pin_text(n.text, True)) for name, n in tree.nodes.items()})
        trees[key] = Tree(tree.title, tree.start, nodes)
    return trees


ARDYNO_TREES = _ardyno_trees()


def trees_for(inst: Installation) -> dict[str, Tree]:
    return ARDYNO_TREES if inst.ardyno else TREES


def node_text(text: str, inst: Installation, cfg: Config) -> str:
    return text.format(**expected_values(inst, cfg))
