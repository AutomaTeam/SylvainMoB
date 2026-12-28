"""Bilan de santé de la chaîne de mesure, à partir des compteurs du firmware."""
from __future__ import annotations

from dataclasses import dataclass

from . import FIRMWARE_VERSION
from .ardyno import firmware_knows_ardyno, pin_text
from .config import Config
from .installation import Installation
from .protocol import LinkStats

# Fréquences envoyées par la commande d'autotest du logiciel
AUTOTEST_COMMAND = "TEST 1000 100"
AUTOTEST_STOP = "TEST 0 0"
AUTOTEST_HZ_B = 100.0
AUTOTEST_HZ_R = 10.0


@dataclass
class Health:
    level: str  # "ok", "warn" ou "error"
    title: str
    detail: str = ""


def _rejection_ratio(rejected: int, accepted: int) -> float:
    total = rejected + accepted
    return rejected / total if total >= 20 else 0.0


def firmware_is_outdated(stats: LinkStats) -> bool:
    return bool(stats.firmware) and stats.firmware not in (FIRMWARE_VERSION, "simulateur")


def _for_wiring(report: list[Health], ardyno: bool) -> list[Health]:
    return [Health(h.level, pin_text(h.title, ardyno), pin_text(h.detail, ardyno)) for h in report]


def ardyno_needs_firmware(stats: LinkStats, inst: Installation) -> bool:
    """Le plan annonce l'ardyno, mais le firmware connecté attend encore le câblage classique."""
    return (inst.ardyno and bool(stats.firmware) and stats.firmware != "simulateur"
            and not firmware_knows_ardyno(stats.firmware))


def autotest_verdict(rate_b: float, rate_r: float, ardyno: bool = False) -> list[Health]:
    """Résultat de l'autotest : D5 doit arriver sur l'entrée bougie et D6 sur l'entrée rouleau."""
    return _for_wiring(_autotest_verdict(rate_b, rate_r), ardyno)


def _autotest_verdict(rate_b: float, rate_r: float) -> list[Health]:
    b_ok = abs(rate_b - AUTOTEST_HZ_B) <= 5.0
    r_ok = abs(rate_r - AUTOTEST_HZ_R) <= 1.0
    if b_ok and r_ok:
        return [Health("ok", "Autotest réussi : l'acquisition et la liaison fonctionnent",
                       f"D2 reçoit {rate_b:.0f} Hz et D3 {rate_r:.0f} Hz, comme prévu.")]
    if abs(rate_b - AUTOTEST_HZ_R) <= 1.0 and abs(rate_r - AUTOTEST_HZ_B) <= 5.0:
        return [Health("error", "Autotest : les deux fils sont croisés",
                       "Il faut relier D5 à D2 et D6 à D3.")]
    report = []
    if not b_ok:
        report.append(Health("error", f"Autotest : D2 reçoit {rate_b:.0f} Hz au lieu de 100 Hz",
                             "Vérifier le fil entre D5 et D2, et débrancher le montage bougie."))
    if not r_ok:
        report.append(Health("error", f"Autotest : D3 reçoit {rate_r:.0f} Hz au lieu de 10 Hz",
                             "Vérifier le fil entre D6 et D3, et débrancher le capteur."))
    return report


def health_report(stats: LinkStats, rate_b: float, rate_r: float, cfg: Config,
                  check_signals: bool = True) -> list[Health]:
    """rate_b et rate_r : impulsions par seconde mesurées sur les dernières secondes."""
    inst = Installation.from_dict(cfg.installation)
    report = _for_wiring(_health_report(stats, rate_b, rate_r, cfg, check_signals, inst.ardyno), inst.ardyno)
    if ardyno_needs_firmware(stats, inst):
        report.insert(0, Health("error", f"Firmware {stats.firmware} : il ne connaît pas la carte ardyno",
                                "Régime et vitesse y arrivent sur les entrées échangées. Téléversez la version "
                                f"{FIRMWARE_VERSION} (page Câblage)."))
    if stats.board:
        if stats.wiring_forced:
            detail = "Câblage imposé par le plan de montage (page Câblage)."
        elif stats.wiring == "ARDYNO" and stats.wiring_evidence < 2:
            detail = ("Reconnue à D3, tenue à 0 V par la carte. Si vous n'avez pas d'ardyno, éloignez l'aimant du "
                      "capteur ou choisissez le câblage classique page Câblage.")
        elif stats.wiring == "ARDYNO":
            detail = "Reconnue automatiquement."
        else:
            detail = "Aucune carte ardyno reconnue : câblage classique."
        report.insert(0, Health("ok", stats.board_label, detail))
    return report


def _health_report(stats: LinkStats, rate_b: float, rate_r: float, cfg: Config, check_signals: bool,
                   ardyno: bool) -> list[Health]:
    report: list[Health] = []

    if firmware_is_outdated(stats):
        report.append(Health("warn", f"Firmware {stats.firmware} : ce logiciel fournit la version {FIRMWARE_VERSION}",
                             "Le téléverser depuis la page Câblage."))
    elif stats.firmware:
        report.append(Health("ok", f"Firmware détecté (version {stats.firmware})"))
    else:
        report.append(Health("warn", "Firmware pas encore identifié",
                             "L'UNO redémarre à l'ouverture du port : compter 2 secondes."))

    if not check_signals:
        pass
    elif rate_b > 0:
        rpm = rate_b * 60.0 / max(cfg.sparks_per_rev, 0.1)
        report.append(Health("ok", f"Signal bougie présent sur D2 : {rate_b:.0f} Hz, soit {rpm:.0f} tr/min"))
    else:
        report.append(Health("warn", "Aucun signal bougie sur D2",
                             "Moteur à l'arrêt ? Sinon, vérifier "
                             + ("la pince et le bornier Cap Engine RPM." if ardyno else
                                "la pince, le 2N2222 et le PC817.")))

    if not check_signals:
        pass
    elif rate_r > 0:
        speed = rate_r / max(cfg.pulses_per_rev, 1) * 3.14159 * cfg.roller_diameter_mm / 1000.0 * 3.6
        report.append(Health("ok", f"Signal rouleau présent sur D3 : {rate_r:.1f} Hz, soit {speed:.1f} km/h"
                             .replace(".", ",")))
    else:
        report.append(Health("warn", "Aucun signal rouleau sur D3",
                             "Rouleau à l'arrêt ? Sinon, vérifier "
                             + ("le bornier Roller RPM" if ardyno else "l'alimentation 12 V du capteur")
                             + " et la distance à l'aimant (quelques mm)."))

    ratio_r = _rejection_ratio(stats.rejected_r, stats.sent_r)
    if check_signals and rate_b == 0 and rate_r > 60:
        report.append(Health("error", "Les fils D2 et D3 semblent inversés",
                             "Signal rapide sur D3 et rien sur D2 : la bougie doit arriver sur D2, le rouleau sur D3."
                             + ("" if firmware_knows_ardyno(stats.firmware) or stats.firmware == "simulateur" else
                                f" Avec une carte ardyno, téléversez le firmware {FIRMWARE_VERSION}, qui la reconnaît.")))
    elif ratio_r > 0.3:
        report.append(Health("warn", f"{ratio_r * 100:.0f} % des fronts rejetés sur D3",
                             "Parasites d'allumage probables : blinder le câble du capteur et l'éloigner "
                             "du fil de bougie."))

    ratio_b = _rejection_ratio(stats.rejected_b, stats.sent_b)
    if ratio_b > 0.5:
        report.append(Health("warn", f"{ratio_b * 100:.0f} % des fronts rejetés sur D2",
                             "Rebonds ou parasites sur le signal bougie. L'anti-rebond les filtre, mais "
                             "un signal plus propre est préférable."))

    if rate_r and stats.blanking_r and rate_r > 0.9e6 / stats.blanking_r:
        report.append(Health("error", "Anti-rebond rouleau atteint",
                             "Des impulsions réelles sont coupées : réduire l'anti-rebond dans les réglages."))
    if rate_b and stats.blanking_b and rate_b > 0.9e6 / stats.blanking_b:
        report.append(Health("error", "Anti-rebond bougie atteint",
                             "Des étincelles réelles sont coupées : réduire l'anti-rebond dans les réglages."))

    if stats.lost_buffer:
        report.append(Health("error", f"{stats.lost_buffer} impulsions perdues dans le tampon de l'Arduino",
                             "La liaison série n'arrive pas à suivre : trop de parasites ?"))
    if stats.lost_link:
        report.append(Health("error", f"{stats.lost_link} lignes perdues sur la liaison USB",
                             "Câble USB trop près de l'allumage, ou PC surchargé."))
    if stats.corrupted:
        report.append(Health("warn", f"{stats.corrupted} lignes illisibles reçues",
                             "Quelques-unes au branchement sont normales. Sinon, suspecter des parasites sur l'USB."))
    if stats.resets:
        report.append(Health("error", f"L'Arduino a redémarré {stats.resets} fois",
                             "Parasites d'allumage ou alimentation : éloigner l'UNO, ajouter des ferrites, "
                             "isoler vraiment l'étage bougie (voir Câblage)."))
    air = stats.fresh_air()
    if air is not None:
        report.append(Health("ok", f"Capteur d'air : {air[0]:.1f} °C, {air[1]:.0f} hPa".replace(".", ",")))
    elif stats.air_status == "absent":
        report.append(Health("info", "Pas de capteur d'air (facultatif)",
                             "La correction DIN utilise alors les valeurs saisies dans les réglages."))
    if stats.status_seen and not (stats.lost_buffer or stats.lost_link or stats.resets):
        report.append(Health("ok", "Aucune perte de données sur la liaison"))
    return report
