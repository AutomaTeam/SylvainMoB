"""Pistes de réglage tirées d'un tir : embrayage, variateur, allumage, forme de la courbe.

Le banc mesure le régime et la vitesse du rouleau ; la richesse seulement avec une sonde lambda
(banc.engine_sensors). Les conseils restent des pistes à vérifier un par un, jamais des certitudes. Ils se fondent
sur la forme du régime en fonction de la vitesse pendant la montée en vitesse :

- un palier (régime tenu pendant que la vitesse monte) vient soit de l'embrayage qui
  patine, soit du variateur qui s'allonge ;
- une montée proportionnelle (régime ∝ vitesse) est un rapport fixe : embrayage collé,
  variateur en position courte ou en bout de course.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .config import Config
from .engine_sensors import (
    LEAN_DANGER_AFR,
    LEAN_WARN_AFR,
    RICH_AFR,
    STOICH_AFR,
    Richness,
    afr_text,
    richness,
)
from .processing import RunResult

ADVICE_LEVELS = {"ok": "Bien", "piste": "Piste", "attention": "Attention", "info": "Info"}
TRANSMISSIONS = {"auto": "Détection automatique", "variateur": "Variateur", "fixe": "Rapport fixe (mono-vitesse)"}

# Palier : régime tenu à ± 3 % pendant que la vitesse gagne au moins 10 % de son maximum
PLATEAU_TOLERANCE = 0.03
PLATEAU_MIN_GAIN = 0.10
# Deux paliers qui se suivent à moins de 8 % : le régime monte doucement pendant que l'embrayage colle
PLATEAU_MERGE = 0.08
# Régime du variateur jugé bien placé à ± 7 % du régime de puissance maxi
VARIATOR_BAND = 0.07


def _fr(value: float, decimals: int) -> str:
    return f"{value:,.{decimals}f}".replace(",", " ").replace(".", ",")


@dataclass
class Advice:
    topic: str  # Mesure, Embrayage, Variateur, Allumage, Courbe, Méthode
    level: str  # "ok", "piste", "attention", "info"
    title: str
    detail: str


@dataclass
class Plateau:
    rpm: float
    v_start: float
    v_end: float
    t_start: float
    t_end: float


@dataclass
class TuningReport:
    transmission: str = "fixe"
    detected: bool = False
    clutch: Plateau | None = None
    clutch_short: bool = False  # pas de palier : régime pris au décollage du rouleau
    variator: Plateau | None = None
    advice: list[Advice] = field(default_factory=list)


def _climb(result: RunResult) -> np.ndarray:
    """Indices de la montée en vitesse : du décollage du rouleau à la vitesse maxi de la zone."""
    t, speed = result.t, result.speed_kmh
    in_zone = np.where((t >= result.zone[0]) & (t <= result.zone[1]))[0]
    if len(in_zone) < 5:
        return np.zeros(0, dtype=int)
    top = int(in_zone[np.argmax(speed[in_zone])])
    # Le décollage peut précéder un peu la zone d'accélération franche. Avant la première
    # impulsion rouleau, la vitesse lissée est extrapolée à plat : elle ne compte pas.
    first_measure = float(result.raw_speed_t[0]) if len(result.raw_speed_t) else float(t[0])
    start = top
    while start > 0 and speed[start - 1] > 3.0 and speed[start - 1] < speed[start] \
            and t[start - 1] >= first_measure:
        start -= 1
    climb = np.arange(start, top + 1)
    return climb[result.rpm[climb] > 0]


def find_plateaus(rpm: np.ndarray, speed: np.ndarray, t: np.ndarray, v_max: float) -> list[Plateau]:
    plateaus = []
    i, n = 0, len(rpm)
    min_gain = max(PLATEAU_MIN_GAIN * v_max, 3.0)
    while i < n - 2:
        # Régime tenu : tout le palier reste à ± 3 % de son milieu
        j, low, high = i, float(rpm[i]), float(rpm[i])
        while j + 1 < n:
            low, high = min(low, float(rpm[j + 1])), max(high, float(rpm[j + 1]))
            if high - low > PLATEAU_TOLERANCE * (high + low):
                break
            j += 1
        if j > i and speed[j] - speed[i] >= min_gain:
            plateau = Plateau(float(np.median(rpm[i: j + 1])), float(speed[i]), float(speed[j]),
                              float(t[i]), float(t[j]))
            previous = plateaus[-1] if plateaus else None
            # Un même palier coupé en deux par une ondulation ou une lente montée du régime
            if previous and abs(plateau.rpm - previous.rpm) <= PLATEAU_MERGE * previous.rpm \
                    and plateau.v_start - previous.v_end <= 0.05 * v_max:
                weight = previous.v_end - previous.v_start
                gain = plateau.v_end - plateau.v_start
                previous.rpm = (previous.rpm * weight + plateau.rpm * gain) / (weight + gain)
                previous.v_end, previous.t_end = plateau.v_end, plateau.t_end
            else:
                plateaus.append(plateau)
            i = j + 1
        else:
            i += 1
    return plateaus


def _has_short_ratio(rpm: np.ndarray, speed: np.ndarray, before: float, v_max: float) -> bool:
    """Montée de régime avec la vitesse avant un palier : variateur en position courte.

    Elle se produit rouleau déjà lancé. Au décollage, une impulsion parasite fait aussi
    monter le régime sur quelques km/h : c'est l'embrayage qui colle, pas un rapport court.
    """
    mask = (speed < before) & (speed >= 0.12 * v_max)
    if mask.sum() < 3:
        return False
    r, s = rpm[mask], speed[mask]
    return bool(r[-1] > 1.2 * r[0] and s[-1] - s[0] >= 0.08 * v_max)


def _engine_peak(result: RunResult) -> tuple[float, bool]:
    """Régime de puissance maxi et s'il a bien été dépassé pendant le tir."""
    x, power = result.curve_x, result.curve_power
    peak = result.peak_power_x
    beyond = x > peak * 1.05
    return peak, bool(beyond.any() and power[beyond].min() < 0.97 * result.peak_power)


def analyse_tuning(result: RunResult, cfg: Config) -> TuningReport:
    report = TuningReport()
    advice = report.advice

    if not result.has_raw:
        advice.append(Advice("Mesure", "info", "Fichier relu : conseils limités",
                             "Sans les impulsions brutes, l'embrayage et le variateur ne peuvent pas être analysés. "
                             "Ouvrez plutôt le tir depuis l'historique."))
        _curve_advice(result, report)
        _method_advice(advice)
        return report
    if result.quality_label == "Faible":
        advice.append(Advice("Mesure", "attention", "Mesure trop peu fiable pour régler",
                             "Corrigez d'abord la mesure (voir l'onglet Anomalies et la page Diagnostic), puis "
                             "refaites le tir : un conseil tiré d'une mauvaise mesure ferait fausse route."))
        _method_advice(advice)
        return report
    _richness_advice(result, advice)
    if result.curve_is_speed or result.pulses_b < 3:
        advice.append(Advice("Mesure", "attention", "Pas de signal bougie",
                             "Sans le régime moteur, impossible de juger l'embrayage, le variateur ou les ratés. "
                             "Branchez le capteur sur le fil de bougie (page Câblage)."))
        _method_advice(advice)
        return report

    climb = _climb(result)
    if len(climb) < 8:
        advice.append(Advice("Mesure", "attention", "Montée en vitesse trop courte",
                             "Le tir est trop court pour analyser la transmission : gardez les gaz en grand "
                             "jusqu'à ce que la vitesse ne monte plus."))
        _misfire_advice(result, report)
        _method_advice(advice)
        return report

    rpm, speed, t = result.rpm[climb], result.speed_kmh[climb], result.t[climb]
    v_max = float(speed.max())
    plateaus = find_plateaus(rpm, speed, t, v_max)

    transmission = cfg.transmission if cfg.transmission in ("variateur", "fixe") else ""
    if not transmission:
        report.detected = True
        variator_seen = len(plateaus) >= 2 or any(
            _has_short_ratio(rpm, speed, p.v_start, v_max) for p in plateaus)
        transmission = "variateur" if variator_seen else "fixe"
    report.transmission = transmission

    if transmission == "variateur":
        if len(plateaus) >= 2:
            report.clutch, report.variator = plateaus[0], max(plateaus[1:], key=lambda p: p.v_end - p.v_start)
        elif plateaus:
            report.variator = plateaus[0]
            if not _has_short_ratio(rpm, speed, plateaus[0].v_start, v_max):
                report.clutch = plateaus[0]  # embrayage et variateur confondus : un seul palier
    elif plateaus:
        report.clutch = plateaus[0]
    if report.clutch is None:
        # Patinage trop court pour former un palier : le régime au décollage du rouleau en tient lieu
        take_off = min(3, len(rpm))
        report.clutch = Plateau(float(np.median(rpm[:take_off])), float(speed[0]), float(speed[take_off - 1]),
                                float(t[0]), float(t[take_off - 1]))
        report.clutch_short = True

    if report.detected:
        name = "un variateur" if transmission == "variateur" else "une transmission à rapport fixe"
        advice.append(Advice("Mesure", "info", f"Transmission : {name} (détecté)",
                             "Détection d'après la forme du régime en fonction de la vitesse. Si c'est faux, "
                             "précisez la transmission dans Réglages > Moteur : les conseils en dépendent."))

    _clutch_advice(result, report, v_max)
    if transmission == "variateur":
        _variator_advice(result, report, rpm, speed, v_max)
    _misfire_advice(result, report)
    if transmission == "fixe":
        _curve_advice(result, report)
    _method_advice(advice)
    return report


def richness_advice(rich: Richness | None) -> list[Advice]:
    """Conseils de carburation tirés de la sonde lambda, en zone de mesure (gaz en grand).

    Repères d'un deux-temps de mobylette à pleine charge : 12,5 à 13,3 AFR. Plus pauvre que 13,8, le
    piston chauffe et peut serrer ; plus riche que 11,5, le moteur perd de la puissance et s'encrasse."""
    if rich is None:
        return []
    unit = "km/h" if rich.x_is_speed else "tr/min"
    where = f"vers {_fr(rich.leanest_x, 0)} {unit}"
    if rich.samples < 5:
        return [Advice("Carburation", "info", "Sonde lambda : pas assez de mesures pendant le tir",
                       "La sonde n'a presque rien donné de valable en zone de mesure : contrôleur encore en chauffe, "
                       "sortie hors de sa droite, ou fil de A0 débranché. Vérifiez sa diode et sa notice.")]
    out = []
    if rich.leanest > LEAN_DANGER_AFR:
        out.append(Advice("Carburation", "attention", f"Mélange pauvre à pleine charge : {afr_text(rich.leanest)}",
                          f"Le plus pauvre {where}. Au-delà de {_fr(LEAN_DANGER_AFR, 1)} AFR en grand, un deux-temps "
                          "chauffe et peut serrer. Arrêtez les tirs en grand, montez un gicleur principal plus gros "
                          "d'un cran (et vérifiez prise d'air, joint de pipe et filtre) avant de recommencer."))
    elif rich.leanest > LEAN_WARN_AFR:
        out.append(Advice("Carburation", "piste", f"Un peu pauvre {where} : {afr_text(rich.leanest)}",
                          "Encore acceptable, mais sans marge : un jour plus froid ou un filtre neuf l'appauvrit "
                          "encore. Un gicleur plus gros d'un cran donne de la sécurité, souvent sans perte."))
    if rich.richest < RICH_AFR:
        out.append(Advice("Carburation", "piste", f"Mélange trop riche : {afr_text(rich.richest)}",
                          f"En dessous de {_fr(RICH_AFR, 1)} AFR, le moteur « bafouille », perd de la puissance et "
                          "encrasse la bougie. Essayez un gicleur plus petit d'un cran, un tir à la fois, en "
                          "surveillant le côté pauvre."))
    if not out and rich.zone_afr < 12.5:
        out.append(Advice("Carburation", "piste", f"Plutôt riche : {afr_text(rich.zone_afr)} en moyenne",
                          "Une marge de sécurité contre le serrage, mais un peu de puissance laissée en route. Un "
                          "gicleur plus petit d'un cran peut en regagner : un tir à la fois, en surveillant que le "
                          f"plus pauvre reste sous {_fr(LEAN_WARN_AFR, 1)} AFR."))
    if not out:
        out.append(Advice("Carburation", "ok", f"Richesse correcte : {afr_text(rich.zone_afr)} en moyenne",
                          f"De {_fr(rich.richest, 1)} à {_fr(rich.leanest, 1)} AFR en zone de mesure : dans la "
                          f"fourchette d'un deux-temps à pleine charge (12,5 à 13,3 AFR, λ {_fr(12.5 / STOICH_AFR, 2)} "
                          f"à {_fr(13.3 / STOICH_AFR, 2)}). Gardez ce gicleur comme référence."))
    out.append(Advice("Carburation", "info", "Sonde lambda : des repères, pas des certitudes",
                      "Les valeurs dépendent de la droite tension - AFR choisie page Câblage : vérifiez-la dans la "
                      "notice du contrôleur. Sonde à 50 cm au plus de la sortie du cylindre, sans prise d'air au "
                      "pot ; un pot trop court fausse la lecture vers le pauvre."))
    return out


def _richness_advice(result: RunResult, advice: list[Advice]) -> None:
    advice.extend(richness_advice(richness(result)))


def _clutch_advice(result: RunResult, report: TuningReport, v_max: float) -> None:
    advice = report.advice
    clutch = report.clutch
    if clutch is None:
        return
    merged = report.variator is clutch
    peak, _ = _engine_peak(result)
    torque_peak = result.peak_torque_x
    if report.clutch_short:
        detail = f"Le rouleau décolle vers {_fr(clutch.rpm, 0)} tr/min, avec un patinage bref."
    else:
        detail = f"L'embrayage patine vers {_fr(clutch.rpm, 0)} tr/min jusqu'à {clutch.v_end:.0f} km/h."
    detail += f" Couple maxi mesuré vers {_fr(torque_peak, 0)} tr/min, puissance maxi vers {_fr(peak, 0)} tr/min."
    if merged:
        detail += " Sur ce tir, l'embrayage et le variateur tiennent le même régime."
    # Moteur jamais mesuré sous le régime de patinage : son vrai maximum peut être plus bas
    unseen_below = not report.clutch_short and not merged and peak <= 1.05 * clutch.rpm
    if clutch.rpm < 0.8 * torque_peak:
        advice.append(Advice("Embrayage", "piste", "L'embrayage colle trop tôt",
                             detail + " Le moteur décolle sous son couple maxi et peine au démarrage. Piste : "
                             "ressorts de masselottes plus durs (ou masselottes plus légères) pour embrayer plus haut."))
    elif clutch.rpm > 1.02 * peak:
        advice.append(Advice("Embrayage", "piste", "L'embrayage colle trop tard",
                             detail + " Il patine au-delà de la puissance maxi : chaleur, usure des garnitures et "
                             "énergie perdue. Piste : ressorts de masselottes plus souples."))
    elif unseen_below:
        advice.append(Advice("Embrayage", "piste", "L'embrayage colle peut-être trop tard",
                             detail + f" Le moteur n'a jamais tourné en charge sous {_fr(clutch.rpm, 0)} tr/min : sa "
                             "puissance maxi est peut-être plus bas, et l'embrayage patinerait alors au-delà. "
                             "Essai : ressorts de masselottes un peu plus souples, puis comparer le temps "
                             "d'accélération."))
    else:
        advice.append(Advice("Embrayage", "ok", f"Embrayage bien placé ({_fr(clutch.rpm, 0)} tr/min)",
                             detail + " Le moteur décolle entre son couple et sa puissance maxi."))
    if clutch.v_end > 0.6 * v_max and not merged and not report.clutch_short:
        advice.append(Advice("Embrayage", "attention", "Patinage très long",
                             f"L'embrayage patine encore à {clutch.v_end:.0f} km/h ({clutch.v_end / v_max * 100:.0f} % de "
                             "la vitesse maxi) : garnitures usées ou glacées, cloche ovalisée, ou rapport trop long."))


def _variator_advice(result: RunResult, report: TuningReport, rpm: np.ndarray, speed: np.ndarray,
                     v_max: float) -> None:
    advice = report.advice
    variator = report.variator
    if variator is None:
        advice.append(Advice("Variateur", "info", "Passage du variateur non repéré",
                             "Le régime ne se stabilise jamais pendant la montée en vitesse. Vérifiez que le tir "
                             "va jusqu'à la vitesse maxi, gaz en grand."))
        return
    peak, peak_passed = _engine_peak(result)
    inside = (result.t >= variator.t_start) & (result.t <= variator.t_end)
    held = float(np.mean(result.power_ch[inside])) if inside.any() else 0.0
    share = held / result.peak_power if result.peak_power else 0.0
    detail = (f"Le variateur tient {_fr(variator.rpm, 0)} tr/min de {variator.v_start:.0f} à {variator.v_end:.0f} km/h, "
              f"avec {_fr(held, 2)} ch en moyenne ({share * 100:.0f} % de la puissance maxi, "
              f"atteinte vers {_fr(peak, 0)} tr/min).")
    lighter = "galets plus légers (0,5 à 1 g de moins au total) ou ressort de poussée plus dur"
    heavier = "galets plus lourds (0,5 à 1 g de plus au total) ou ressort de poussée plus souple"
    if variator.rpm < (1.0 - VARIATOR_BAND) * peak:
        advice.append(Advice("Variateur", "piste", "Le variateur passe trop bas",
                             detail + f" Il fait travailler le moteur sous son régime de puissance. Piste : {lighter}."))
    elif variator.rpm > (1.0 + VARIATOR_BAND) * peak and peak_passed:
        advice.append(Advice("Variateur", "piste", "Le variateur passe trop haut",
                             detail + f" Le moteur tourne au-delà de sa puissance maxi. Piste : {heavier}."))
    elif not peak_passed and variator.rpm >= (1.0 - VARIATOR_BAND) * peak:
        advice.append(Advice("Variateur", "piste", "Puissance maxi au régime du variateur",
                             detail + " Le moteur n'a pas tourné nettement plus haut : impossible de savoir s'il "
                             f"donnerait plus au-dessus. Essai à faire : {lighter}, 3 tirs, puis comparer le temps "
                             "d'accélération dans la page Comparaison."))
    else:
        advice.append(Advice("Variateur", "ok", f"Variateur bien calé ({_fr(variator.rpm, 0)} tr/min)",
                             detail + " Le moteur reste près de sa puissance maxi pendant le passage."))

    after = speed > variator.v_end
    if after.sum() >= 3 and rpm[after][-1] > 1.08 * variator.rpm:
        advice.append(Advice("Variateur", "info", f"Bout de course atteint à {variator.v_end:.0f} km/h",
                             "Au-delà, le régime remonte avec la vitesse : le variateur est entièrement ouvert. "
                             "Une démultiplication finale plus longue donnerait plus de vitesse, au prix des reprises "
                             "(à juger sur route : le rouleau ne freine pas comme le vent)."))
    drop = rpm[(speed >= variator.v_start) & (speed <= variator.v_end)]
    if len(drop) >= 4 and drop[-1] < drop[0] * (1.0 - PLATEAU_TOLERANCE):
        advice.append(Advice("Variateur", "piste", "Le régime baisse pendant le passage",
                             "Le variateur s'allonge plus vite que le moteur ne suit. Piste : galets plus légers "
                             "ou ressort de poussée plus dur."))


def _misfire_advice(result: RunResult, report: TuningReport) -> None:
    """Ratés gaz ouverts seulement : en décélération, un deux-temps qui pétarade est normal."""
    zone = result.zone
    times = np.array([a.t for a in result.anomalies if a.kind == "rate" and zone[0] <= a.t <= zone[1]])
    sparks = result.raw_rpm[(result.raw_rpm_t >= zone[0]) & (result.raw_rpm_t <= zone[1])]
    if len(times) < 3 or len(sparks) < 20:
        return
    # Il y a plus d'étincelles à haut régime : on compare la part des ratés à la part des étincelles
    threshold = 0.85 * float(np.max(result.rpm[(result.t >= zone[0]) & (result.t <= zone[1])]))
    high_misfires = float(np.mean(np.interp(times, result.t, result.rpm) > threshold))
    high_sparks = max(float(np.mean(sparks > threshold)), 0.02)
    count = len(times)
    if high_misfires >= 0.5 and high_misfires >= 2.0 * high_sparks:
        report.advice.append(Advice("Allumage", "piste", f"{count} ratés, surtout en haut du régime",
                                    "Pistes, de la plus simple à la plus longue : bougie (état, écartement, indice "
                                    "thermique), antiparasite et fil de bougie, bobine ou rupteur. Un moteur trop riche "
                                    "en haut « bafouille » aussi : bougie noire et humide."))
    else:
        report.advice.append(Advice("Allumage", "piste", f"{count} ratés gaz ouverts, répartis sur le tir",
                                    "Pistes : connexions et masse de l'allumage, antiparasite, rupteur (vis platinées) "
                                    "et avance. Vérifiez aussi que ce ne sont pas des parasites du capteur : la page "
                                    "Diagnostic montre la qualité du signal bougie."))


def _curve_advice(result: RunResult, report: TuningReport) -> None:
    """Forme de la courbe de puissance en fonction du régime (rapport fixe ou fichier relu)."""
    x, power = result.curve_x, result.curve_power
    if result.curve_is_speed or len(x) < 8 or not result.peak_power:
        return
    advice = report.advice
    peak_index = int(np.argmax(power))
    if peak_index >= len(x) - 2:
        advice.append(Advice("Courbe", "piste", "La puissance monte encore en fin de tir",
                             f"Le maximum est atteint au régime le plus haut mesuré ({_fr(x[-1], 0)} tr/min) : le moteur "
                             "est peut-être bridé (bride d'échappement ou d'admission, limiteur) ou le tir s'arrête "
                             "trop tôt."))
    # Trou : la puissance repasse nettement sous la ligne tirée entre ses deux voisins plus forts
    for i in range(2, peak_index - 1):
        left, right = power[: i].max(), power[i + 1: peak_index + 1].max()
        if power[i] < 0.9 * min(left, right) and power[i] == power[max(i - 2, 0): i + 3].min():
            advice.append(Advice("Courbe", "piste", f"Trou de puissance vers {_fr(x[i], 0)} tr/min",
                                 "Souvent la carburation (position du clip d'aiguille, puits d'aiguille), une prise "
                                 "d'air à l'admission ou une boîte à air trop fermée. Changez un seul réglage et "
                                 "comparez."))
            break
    if peak_index < len(x) - 2:
        fall = power[-1] / result.peak_power
        span = (x[-1] - x[peak_index]) / max(x[peak_index], 1.0)
        if fall < 0.6 and span < 0.15:
            advice.append(Advice("Courbe", "info", "La puissance chute vite après le pic",
                                 "Comportement normal d'un pot de détente. Sinon, si la bougie est noire, la "
                                 "carburation est peut-être trop riche en haut ; si elle est blanche, trop pauvre : "
                                 "danger de serrage."))


def _method_advice(advice: list[Advice]) -> None:
    measured = any(item.topic == "Carburation" for item in advice)
    advice.append(Advice("Méthode", "info", "Avant de toucher à la carburation",
                         ("La sonde lambda guide, mais partez" if measured else "Le banc ne mesure pas la richesse "
                          "sans sonde lambda. Partez") + " toujours du plus riche et appauvrissez par petits pas, en "
                         "lisant la bougie après chaque essai : un deux-temps trop pauvre peut serrer. Un seul "
                         "changement à la fois, 3 tirs par réglage, moteur chaud, même pression de pneu."))


def richness_note(result: RunResult) -> str:
    """La phrase d'en-tête des pistes de réglage, selon que le tir a une sonde lambda ou non."""
    if len(result.lambda_t):
        return "La richesse vient de la sonde lambda : ce sont des pistes à vérifier une à une"
    return "Le banc ne mesure pas la richesse sans sonde lambda : ce sont des pistes à vérifier une à une"
