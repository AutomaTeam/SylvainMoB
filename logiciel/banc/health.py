"""Surveillance du montage en continu, et contrôle du montage sur un tir enregistré.

La vérification guidée mesure le banc dans des états connus (moteur arrêté, ralenti...). Ici, l'état
n'est pas connu : on le devine à partir des signaux, et l'on ne retient que les signatures qui ne
trompent pas, confirmées sur plusieurs fenêtres pour ne pas crier au loup sur un coup de kick.
"""
from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass

import numpy as np

from .config import Config
from .diagnostics import AUTOTEST_HZ_B, AUTOTEST_HZ_R
from .installation import Installation, period_stats, spark_coincidence
from .protocol import EventStore, LinkStats
from .troubleshoot import Counters, Issue, Measurement, at_ceiling, cut_by_blanking, issues_for_wiring

WINDOW_S = 4.0  # durée d'une fenêtre d'analyse
HITS_NEEDED = 2  # une alerte doit se retrouver dans 2 des 3 dernières fenêtres
HOLD_S = 30.0  # puis elle reste affichée tant qu'elle s'est vue dans les 30 dernières secondes
WARMUP_S = 6.0  # rien n'est jugé juste après la connexion (l'UNO redémarre)
IMMEDIATE = {"resets", "link_loss"}  # un seul redémarrage suffit à prévenir

LEVEL_RANK = {"error": 0, "warn": 1, "info": 2}

# Seuils des signatures qui dépendent du bruit propre à chaque banc. Réglés sur des pannes simulées :
# l'apprentissage (learn_baseline) les relève sur un banc réel au bruit normal plus élevé, sans jamais
# dépasser LIMIT_CAP fois la valeur d'origine, pour qu'un vrai défaut reste signalé.
DEFAULT_LIMITS = {
    "spark_short": 0.05,  # étincelles comptées en double
    "spark_long": 0.08,  # étincelles manquées
    "coincidence": 0.5,  # impulsions rouleau au même instant qu'une étincelle
    "roller_short": 0.05,  # impulsions rouleau en trop
    "roller_long": 0.05,  # passages d'aimant manqués
    "rejected_r": 0.3,  # fronts rouleau filtrés par le firmware
}
LIMIT_LABELS = {
    "spark_short": "étincelles en double", "spark_long": "étincelles manquées",
    "coincidence": "impulsions rouleau au moment des étincelles", "roller_short": "impulsions rouleau en trop",
    "roller_long": "passages d'aimant manqués", "rejected_r": "fronts rouleau filtrés",
}
LIMIT_CAP = 2.5
# Les fractions qui approchent de 100 % ont leur propre plafond : au-delà, l'alerte ne pourrait plus sonner
MAX_LIMITS = {"coincidence": 0.8, "rejected_r": 0.6}
LEARN_MARGIN = 1.5  # le seuil appris laisse 50 % de marge au-dessus du pire bruit normal observé
LEARN_MIN_WINDOWS = 5  # 20 secondes de moteur en marche au minimum
LEARN_KEEP = 45  # trois minutes de fenêtres gardées pour l'apprentissage


def max_limit(key: str) -> float:
    return MAX_LIMITS.get(key, DEFAULT_LIMITS[key] * LIMIT_CAP)


def limits(cfg: Config) -> dict[str, float]:
    """Seuils en vigueur : ceux d'origine, relevés par l'apprentissage s'il a eu lieu."""
    learned = (cfg.health_baseline or {}).get("limits", {})
    out = dict(DEFAULT_LIMITS)
    for key, default in DEFAULT_LIMITS.items():
        try:
            value = float(learned.get(key, default))
        except (TypeError, ValueError):
            continue
        out[key] = min(max(value, default), max_limit(key))
    return out


def window_metrics(m: Measurement) -> dict[str, float]:
    """Les grandeurs comparées aux seuils, pour une fenêtre moteur en marche."""
    out: dict[str, float] = {}
    state = bench_state(m)
    if state not in ("ralenti", "charge"):
        return out
    if m.n_b >= 40:
        sparks = period_stats(m.t_b)
        out["spark_short"], out["spark_long"] = sparks.short_ratio, sparks.long_ratio
    out["coincidence"] = _coincidence(m)
    total_r = m.n_r + m.rejected_r
    if total_r >= 30:
        out["rejected_r"] = m.rejected_r / total_r
    if state == "charge" and m.n_r >= 40:
        roller = period_stats(m.t_r)
        out["roller_short"], out["roller_long"] = roller.short_ratio, roller.long_ratio
    return out


@dataclass
class Learning:
    ok: bool
    message: str
    baseline: dict


def learn_baseline(samples: list[dict[str, float]], date: str) -> Learning:
    """Seuils appris sur des fenêtres d'un banc que l'on sait sain (vérification réussie)."""
    if len(samples) < LEARN_MIN_WINDOWS:
        return Learning(False, f"Pas assez de mesures moteur en marche : {len(samples)} fenêtres de 4 s sur "
                        f"{LEARN_MIN_WINDOWS} nécessaires. Faites tourner le moteur au ralenti puis entraînez le "
                        "rouleau, puis recommencez.", {})
    learned: dict[str, float] = {}
    changes: list[str] = []
    refused: list[str] = []
    for key, default in DEFAULT_LIMITS.items():
        values = [s[key] for s in samples if key in s]
        if len(values) < 3:
            continue
        worst = float(np.percentile(values, 90))
        wanted = worst * LEARN_MARGIN
        if wanted <= default:
            continue
        if wanted > max_limit(key):
            refused.append(f"{LIMIT_LABELS[key]} ({worst * 100:.0f} %)")
            wanted = max_limit(key)
        learned[key] = round(wanted, 4)
        changes.append(f"{LIMIT_LABELS[key]} : {default * 100:.0f} % → {wanted * 100:.0f} %")
    roller = sum("roller_short" in s for s in samples)
    baseline = {"date": date, "windows": len(samples), "limits": learned}
    if refused:
        text = ("Bruit trop fort pour être normal sur : " + ", ".join(refused) + ". Le seuil est relevé au "
                "maximum autorisé, mais ce montage a sans doute un défaut : voyez les causes dans le Dépannage.")
    elif changes:
        text = "Seuils adaptés à votre banc : " + " ; ".join(changes) + "."
    else:
        text = "Votre banc est moins bruité que les seuils d'origine : ils sont gardés tels quels."
    if not roller:
        text += (" Le rouleau n'a pas été entraîné pendant l'apprentissage : ses seuils n'ont pas été appris. "
                 "Recommencez en faisant tourner le rouleau.")
    return Learning(True, text, baseline)


def strict_mains(times_us: np.ndarray) -> float:
    """Le secteur, avec des critères plus sévères que pour la vérification guidée.

    Moteur tournant, un régime stable à 3000 tr/min donne aussi 50 étincelles par seconde ; mais un
    moteur n'a jamais la régularité d'un quartz : le secteur ne varie que de quelques millièmes.
    """
    stats = period_stats(times_us)
    if stats.count < 60 or stats.cv > 0.004 or stats.median_ms <= 0:
        return 0.0
    freq = 1000.0 / stats.median_ms
    for mains in (50.0, 100.0, 60.0, 120.0):
        if abs(freq - mains) <= mains * 0.006:
            return mains
    return 0.0


def _is_autotest(m: Measurement) -> bool:
    return abs(m.rate_b - AUTOTEST_HZ_B) <= 3.0 and abs(m.rate_r - AUTOTEST_HZ_R) <= 0.6


def _coincidence(m: Measurement) -> float:
    return spark_coincidence(m.t_b, m.t_r) if m.n_b >= 20 and m.n_r >= 5 else 0.0


def bench_state(m: Measurement) -> str:
    """« autotest », « arret », « ralenti » (moteur seul) ou « charge » (moteur et rouleau)."""
    if _is_autotest(m):
        return "autotest"
    engine = m.n_b >= 20 and not strict_mains(m.t_b)
    # Des impulsions rouleau calquées sur les étincelles ne prouvent pas que la roue tourne
    rolling = m.n_r >= 8 and not strict_mains(m.t_r) and _coincidence(m) <= 0.5
    if not engine:
        return "arret"
    return "charge" if rolling else "ralenti"


def live_issues(m: Measurement, inst: Installation, cfg: Config) -> list[Issue]:
    """Ce qui ne va pas dans une fenêtre de mesure, avec les broches du câblage en place."""
    return issues_for_wiring(_live_issues(m, inst, cfg), inst)


def _live_issues(m: Measurement, inst: Installation, cfg: Config) -> list[Issue]:
    """Ce qui ne va pas dans une fenêtre de mesure prise en fonctionnement normal."""
    issues: list[Issue] = []
    state = bench_state(m)
    if state == "autotest":
        return issues
    engine = state != "arret"
    limit = limits(cfg)

    for times, pin, problem in ((m.t_b, "D2", "mains_d2"), (m.t_r, "D3", "mains_d3")):
        hum = strict_mains(times)
        if hum:
            issues.append(Issue("error", f"Ronflement du secteur ({hum:.0f} Hz) sur {pin}",
                                f"Des impulsions d'une régularité parfaite à {hum:.0f} Hz : l'entrée {pin} flotte et "
                                "recopie le secteur. Un fil de signal ou une masse est débranché.", problem))

    if engine and m.n_b >= 40:
        sparks = period_stats(m.t_b)
        if sparks.short_ratio > limit["spark_short"]:
            issues.append(Issue("error", f"Étincelles comptées en double ({sparks.short_ratio * 100:.0f} % des "
                                "périodes)", "Le régime affiché est faux : la pince capte les oscillations qui "
                                "suivent l'étincelle.", "spark_doubles",
                                "blanking_b" if cfg.blanking_bougie_us < 1500 else "",
                                "Allonger l'anti-rebond bougie"))
        elif sparks.long_ratio > limit["spark_long"]:
            issues.append(Issue("warn", f"Étincelles manquées ({sparks.long_ratio * 100:.0f} % des périodes)",
                                "Ratés d'allumage, ou pince qui ne voit pas toutes les étincelles.", "spark_missing"))
        spark_ceiling = cut_by_blanking(m.t_b, m.rejected_b, cfg.blanking_bougie_us)
        if spark_ceiling and sparks.short_ratio <= limit["spark_short"]:
            issues.append(Issue("error", f"Le régime touche le plafond de l'anti-rebond ({cfg.rpm_limit():.0f} "
                                "tr/min)", "Au-delà, de vraies étincelles sont coupées et le régime plafonne.",
                                "spark_missing", "blanking_b", "Appliquer l'anti-rebond conseillé"))

    coincidence = _coincidence(m)
    if engine and coincidence > limit["coincidence"]:
        issues.append(Issue("error", "Les étincelles créent de fausses impulsions rouleau",
                            f"{coincidence * 100:.0f} % des impulsions sur D3 tombent au même instant qu'une "
                            "étincelle : ce sont des parasites d'allumage, la vitesse et la puissance sont fausses.",
                            "noise_engine"))
    elif state == "charge" and m.n_r >= 40:
        roller = period_stats(m.t_r)
        ceiling = cut_by_blanking(m.t_r, m.rejected_r, cfg.blanking_rouleau_us)
        # Beaucoup de passages manqués faussent la médiane locale : les périodes normales semblent alors courtes
        extra_is_artefact = roller.long_ratio > 1.5 * roller.short_ratio and coincidence <= 0.2
        if roller.short_ratio > limit["roller_short"] and not extra_is_artefact:
            noisy = coincidence > 0.2
            issues.append(Issue("error" if roller.short_ratio > 2 * limit["roller_short"] else "warn",
                                f"Impulsions rouleau en trop ({roller.short_ratio * 100:.0f} % des périodes)",
                                "Elles tombent au moment des étincelles : parasites d'allumage." if noisy else
                                "Des périodes anormalement courtes : la vitesse et la puissance auront des pics.",
                                "noise_engine" if noisy else "roller_extra"))
        if roller.long_ratio > limit["roller_long"] and not ceiling:
            # Un parasite déclenche l'anti-rebond, qui masque alors le vrai passage d'aimant suivant
            masked = coincidence > 0.2 or (m.n_r + m.rejected_r and m.rejected_r / (m.n_r + m.rejected_r) > 0.2)
            issues.append(Issue("error" if roller.long_ratio > 2 * limit["roller_long"] else "warn",
                                f"Impulsions rouleau manquées ({roller.long_ratio * 100:.0f} % des périodes)",
                                "Des parasites sur D3 déclenchent l'anti-rebond, qui masque alors de vrais passages "
                                "d'aimant." if masked else
                                "Des passages d'aimant ne sont pas vus : le logiciel les reconstitue, mais la mesure "
                                "perd en précision.", "noise_engine" if masked else "roller_missing"))
        if ceiling:
            issues.append(Issue("error", f"La vitesse touche le plafond de l'anti-rebond ({cfg.speed_limit_kmh():.0f} "
                                "km/h)", "Au-delà, de vraies impulsions sont coupées : la vitesse affichée plafonne, voire "
                                "tombe de moitié.",
                                "roller_missing", "blanking_r", "Appliquer l'anti-rebond conseillé"))

    roller_cut = state == "charge" and cut_by_blanking(m.t_r, m.rejected_r, cfg.blanking_rouleau_us)
    if engine and not roller_cut:
        total_r = m.n_r + m.rejected_r
        if total_r >= 30 and m.rejected_r / total_r > limit["rejected_r"]:
            issues.append(Issue("warn", f"{m.rejected_r / total_r * 100:.0f} % des fronts rouleau filtrés",
                                "Beaucoup de parasites sur D3 : le firmware les élimine encore, mais la marge est "
                                "faible.", "noise_engine"))

    if m.resets:
        issues.append(Issue("error", "L'Arduino a redémarré" + (f" {m.resets} fois" if m.resets > 1 else ""),
                            "Moteur tournant, ce sont presque toujours des parasites d'allumage qui passent par "
                            "l'alimentation ou les masses." if engine else
                            "Moteur arrêté : alimentation USB, câble ou faux contact.",
                            "resets" if engine else "link_loss"))
    if m.lost:
        issues.append(Issue("error", f"{m.lost} impulsions perdues entre l'Arduino et le PC",
                            "Le tampon de l'UNO a débordé ou la liaison USB a perdu des lignes.", "link_loss"))
    return issues


def issue_key(issue: Issue) -> str:
    """Identifiant stable d'une alerte : le titre change avec les nombres, pas la nature du défaut."""
    words = re.sub(r"[0-9][0-9 ,.%]*|\(.*?\)|\bfois\b", "", issue.title)
    return f"{issue.problem}|{issue.fix}|{' '.join(words.split())}"


@dataclass
class Alert:
    key: str
    issue: Issue
    first_seen: float
    last_seen: float
    hits: int = 1


class HealthMonitor:
    """Analyse le flux par fenêtres de WINDOW_S secondes et tient la liste des alertes en cours."""

    def __init__(self) -> None:
        self.drops = 0
        self.samples: deque[dict[str, float]] = deque(maxlen=LEARN_KEEP)  # fenêtres moteur en marche
        # Les dernières fenêtres analysées, avec les compteurs du firmware : repris dans le paquet d'aide
        self.windows: deque[dict] = deque(maxlen=LEARN_KEEP)
        # Désactivées pour de bon sur ce banc (Config.muted_alerts) : survivent aux reconnexions
        self.always_muted: set[str] = set()
        self.reset()

    def reset(self) -> None:
        self.alerts: dict[str, Alert] = {}
        self.muted: set[str] = set()
        self._restart_windows()
        self.revision = 0  # change à chaque modification de la liste, pour rafraîchir l'affichage

    def _restart_windows(self) -> None:
        self._recent: list[set[str]] = []
        self._window_end_us = 0
        self._counters: Counters | None = None
        self._connected_at: float | None = None
        self.state = "arret"

    def note_link_drop(self, now_s: float) -> None:
        """La liaison USB a été coupée : l'alerte survit à la reconnexion automatique."""
        self.drops += 1
        issue = Issue("error", "La liaison USB avec l'UNO a été coupée"
                      + (f" ({self.drops} fois)" if self.drops > 1 else ""),
                      "Câble USB, port du PC, ou parasites d'allumage qui font décrocher l'USB de l'UNO. Le logiciel "
                      "se reconnecte tout seul, mais un tir en cours est interrompu.", "link_loss")
        key = issue_key(issue)
        self.alerts[key] = Alert(key, issue, now_s, now_s, self.drops)
        self.revision += 1

    def reset_learning_windows(self) -> None:
        self.samples.clear()

    def mute(self, key: str) -> None:
        self.muted.add(key)
        if self.alerts.pop(key, None) is not None:
            self.revision += 1

    @property
    def active(self) -> list[Alert]:
        alerts = [a for k, a in self.alerts.items() if k not in self.muted and k not in self.always_muted]
        return sorted(alerts, key=lambda a: (LEVEL_RANK.get(a.issue.level, 3), -a.last_seen))

    def update(self, store: EventStore, stats: LinkStats, cfg: Config, now_s: float, connected: bool,
               paused: bool = False) -> bool:
        """À appeler souvent ; n'analyse qu'une fois par fenêtre. Renvoie True si les alertes ont changé."""
        muted = set(cfg.muted_alerts)
        if muted != self.always_muted:
            self.always_muted = muted
            self.revision += 1
        if not connected:
            if self._connected_at is not None:
                # Les redémarrages et coupures restent affichés : ils expliquent la déconnexion
                self.alerts = {k: a for k, a in self.alerts.items() if a.issue.problem in IMMEDIATE}
                self._restart_windows()
                self.revision += 1
                return True
            return self._expire(now_s)
        if self._connected_at is None:
            self._connected_at = now_s
        latest = int(store.latest_us)
        if self._window_end_us == 0 or latest < self._window_end_us - 1:
            # Première fenêtre, ou horloge repartie à zéro (redémarrage de l'UNO)
            self._window_end_us = latest
            self._counters = Counters.of(stats)
            return self._expire(now_s)
        if latest - self._window_end_us < WINDOW_S * 1e6:
            return self._expire(now_s)
        start, end = self._window_end_us, latest
        self._window_end_us = latest
        before, after = self._counters or Counters.of(stats), Counters.of(stats)
        self._counters = after
        if paused or now_s - self._connected_at < WARMUP_S:
            self._recent.clear()
            return self._expire(now_s)
        t_b, t_r = store.window(start + 1, end)
        measurement = Measurement.between(t_b, t_r, (end - start) / 1e6, before, after)
        self.state = bench_state(measurement)
        self.windows.append({"start_us": int(start), "end_us": int(end), "rejected_b": measurement.rejected_b,
                             "rejected_r": measurement.rejected_r, "resets": measurement.resets,
                             "lost": measurement.lost, "state": self.state})
        metrics = window_metrics(measurement)
        if metrics and not measurement.resets:
            self.samples.append(metrics)
        return self.feed(live_issues(measurement, Installation.from_dict(cfg.installation), cfg), now_s)

    def feed(self, issues: list[Issue], now_s: float) -> bool:
        """Retient les alertes confirmées. Séparé de update pour les tests."""
        found = {issue_key(i): i for i in issues}
        self._recent.append(set(found))
        self._recent = self._recent[-3:]
        changed = False
        for key, issue in found.items():
            hits = sum(key in seen for seen in self._recent)
            alert = self.alerts.get(key)
            if alert is not None:
                changed = changed or alert.issue.title != issue.title
                alert.issue, alert.last_seen, alert.hits = issue, now_s, alert.hits + 1
            elif hits >= HITS_NEEDED or issue.problem in IMMEDIATE:
                self.alerts[key] = Alert(key, issue, now_s, now_s, hits)
                changed = True
        if changed:
            self.revision += 1
        return self._expire(now_s) or changed

    def _expire(self, now_s: float) -> bool:
        stale = [k for k, a in self.alerts.items() if now_s - a.last_seen > HOLD_S]
        for key in stale:
            del self.alerts[key]
        if stale:
            self.revision += 1
        return bool(stale)


# --- Contrôle du montage sur un tir enregistré ------------------------------------------


def run_issues(t_b, t_r, cfg: Config, resets: int = 0, link_lost: int = 0) -> list[Issue]:
    """Ce que les impulsions brutes d'un tir disent du montage, en plus des anomalies de mesure."""
    t_b = np.asarray(t_b, dtype=np.int64)
    t_r = np.asarray(t_r, dtype=np.int64)
    issues: list[Issue] = []
    if len(t_r) >= 40:
        roller = period_stats(t_r)
        coincidence = spark_coincidence(t_b, t_r) if len(t_b) >= 20 else 0.0
        extra_is_artefact = roller.long_ratio > 1.5 * roller.short_ratio and coincidence <= 0.2
        if roller.short_ratio > 0.02 and not extra_is_artefact:
            noisy = coincidence > 0.2
            issues.append(Issue("error" if roller.short_ratio > 0.08 else "warn",
                                f"Impulsions rouleau en trop sur {roller.short_ratio * 100:.0f} % des périodes",
                                ("Elles tombent au même instant qu'une étincelle : ce sont des parasites d'allumage "
                                 "qui arrivent sur D3.") if noisy else
                                "Des périodes anormalement courtes : rebonds du capteur ou parasites.",
                                "noise_engine" if noisy else "roller_extra"))
        if roller.long_ratio > 0.02 and not at_ceiling(t_r, cfg.blanking_rouleau_us):
            issues.append(Issue("error" if roller.long_ratio > 0.08 else "warn",
                                f"Passages d'aimant manqués sur {roller.long_ratio * 100:.0f} % des périodes",
                                "Le logiciel les reconstitue, mais c'est le signe d'un aimant trop loin du capteur ou "
                                "d'un signal trop faible.", "roller_missing"))
        if at_ceiling(t_r, cfg.blanking_rouleau_us):
            issues.append(Issue("error", f"La vitesse a touché le plafond de l'anti-rebond "
                                f"({cfg.speed_limit_kmh():.0f} km/h)",
                                "Des impulsions réelles ont été coupées : la fin de la courbe est fausse.",
                                "roller_missing", "blanking_r", "Appliquer l'anti-rebond conseillé"))
    if len(t_b) >= 40:
        sparks = period_stats(t_b)
        if sparks.short_ratio > 0.03:
            issues.append(Issue("error", f"Étincelles comptées en double sur {sparks.short_ratio * 100:.0f} % des "
                                "périodes", "Le régime de ce tir est faux par endroits.", "spark_doubles"))
        if at_ceiling(t_b, cfg.blanking_bougie_us) and sparks.short_ratio <= 0.03:
            issues.append(Issue("error", f"Le régime a touché le plafond de l'anti-rebond ({cfg.rpm_limit():.0f} "
                                "tr/min)", "Des étincelles réelles ont été coupées.", "spark_missing",
                                "blanking_b", "Appliquer l'anti-rebond conseillé"))
    if resets:
        issues.append(Issue("error", f"L'Arduino a redémarré {resets} fois pendant le tir",
                            "Parasites d'allumage sur l'alimentation ou les masses : le tir est coupé à chaque fois.",
                            "resets"))
    if link_lost:
        issues.append(Issue("warn", f"{link_lost} lignes perdues sur la liaison USB pendant le tir",
                            "Câble USB, rallonge ou port du PC.", "link_loss"))
    return issues
