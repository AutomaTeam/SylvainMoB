"""Relecture d'un paquet d'aide : rejouer ce que le logiciel a vu sur le banc de quelqu'un d'autre.

Le flux brut des deux dernières minutes repasse fenêtre par fenêtre dans la surveillance en direct, avec
les réglages du banc d'origine ; les tirs sont recalculés et leur montage contrôlé. On voit ainsi quelle
mesure a déclenché quelle alerte, et à quel point chaque grandeur s'approche de son seuil : de quoi régler
les seuils sur de vraies mesures.
"""
from __future__ import annotations

import json
import tempfile
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .config import Config
from .health import (DEFAULT_LIMITS, LIMIT_LABELS, WINDOW_S, bench_state, learn_baseline, limits, live_issues,
                     run_issues, window_metrics)
from .engine_sensors import afr_from_volts, afr_text, lambda_line, richness, volts_from_sum
from .installation import Installation
from .storage import SavedRun, load_run
from .troubleshoot import Measurement

STATE_LABELS = {"autotest": "autotest", "arret": "moteur arrêté", "ralenti": "ralenti", "charge": "en charge"}


@dataclass
class Bundle:
    cfg: Config
    summary: str = ""
    stream: dict | None = None
    runs: list[SavedRun] = field(default_factory=list)
    terminal: str = ""


def read_bundle(path: Path) -> Bundle:
    """Lève ValueError si le fichier n'est pas un paquet d'aide."""
    try:
        archive = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as exc:
        raise ValueError(f"fichier illisible : {exc}") from exc
    with archive:
        names = set(archive.namelist())
        if "reglages.json" not in names:
            raise ValueError("ce zip n'est pas un paquet d'aide du banc (reglages.json absent)")
        cfg = Config.from_dict(json.loads(archive.read("reglages.json").decode("utf-8")))
        bundle = Bundle(cfg)
        if "LISEZMOI.txt" in names:
            bundle.summary = archive.read("LISEZMOI.txt").decode("utf-8", errors="replace")
        if "terminal.txt" in names:
            bundle.terminal = archive.read("terminal.txt").decode("utf-8", errors="replace")
        if "flux.json" in names:
            bundle.stream = json.loads(archive.read("flux.json").decode("utf-8"))
        with tempfile.TemporaryDirectory() as folder:
            for name in sorted(n for n in names if n.startswith("tirs/") and n.endswith(".json")):
                target = Path(folder) / Path(name).name
                target.write_bytes(archive.read(name))
                try:
                    bundle.runs.append(load_run(target))
                except (ValueError, KeyError, json.JSONDecodeError):
                    continue
    return bundle


@dataclass
class WindowReplay:
    start_s: float
    state: str
    metrics: dict[str, float]
    problems: list[str]


def replay_stream(stream: dict, cfg: Config) -> list[WindowReplay]:
    t_b = np.asarray(stream.get("t_b", []), dtype=np.int64)
    t_r = np.asarray(stream.get("t_r", []), dtype=np.int64)
    windows = stream.get("windows") or []
    if not windows:
        # Paquet sans fenêtres de la surveillance : découpage régulier, sans les compteurs du firmware
        duration = float(stream.get("duration_s", 0.0))
        step = int(WINDOW_S * 1e6)
        windows = [{"start_us": s, "end_us": s + step} for s in range(0, int(duration * 1e6) - step + 1, step)]
    inst = Installation.from_dict(cfg.installation)
    out = []
    for window in windows:
        start, end = int(window["start_us"]), int(window["end_us"])
        if end <= start:
            continue
        m = Measurement((end - start) / 1e6, t_b[(t_b > start) & (t_b <= end)], t_r[(t_r > start) & (t_r <= end)],
                        int(window.get("rejected_b", 0)), int(window.get("rejected_r", 0)),
                        int(window.get("resets", 0)), int(window.get("lost", 0)))
        out.append(WindowReplay(start / 1e6, bench_state(m), window_metrics(m),
                                [issue.title for issue in live_issues(m, inst, cfg)]))
    return out


def lambda_lines(stream: dict, cfg: Config) -> list[str]:
    """Ce que la sonde lambda a donné pendant l'extrait : de quoi voir une sonde en chauffe ou mal paramétrée."""
    raw = np.asarray(stream.get("raw_l", []), dtype=float)
    if not len(raw):
        return []
    volts = volts_from_sum(raw)
    out = ["", (f"Sonde lambda : {len(raw)} mesures, A0 de {volts.min():.2f} à {volts.max():.2f} V "
                f"(médiane {np.median(volts):.2f} V)")]
    line = lambda_line(Installation.from_dict(cfg.installation))
    if line is None:
        out.append("  Mais le plan de montage ne décrit pas de sonde : rien n'est converti.")
        return out
    afr = afr_from_volts(volts, line)
    valid = afr[np.isfinite(afr)]
    out.append(f"  {len(raw) - len(valid)} mesures hors de la droite du contrôleur"
               + (f" ; AFR de {valid.min():.1f} à {valid.max():.1f}, médiane {afr_text(float(np.median(valid)))}"
                  if len(valid) else ""))
    return out


def report(bundle: Bundle) -> str:
    cfg = bundle.cfg
    lines = ["RELECTURE D'UN PAQUET D'AIDE", "=" * 28, ""]
    current = limits(cfg)
    lines.append("Seuils de la surveillance sur ce banc"
                 + (f" (appris le {cfg.health_baseline.get('date', '?')})" if cfg.health_baseline else
                    " (valeurs d'origine)") + " :")
    for key, value in current.items():
        lines.append(f"  {LIMIT_LABELS[key]} : {value * 100:.0f} %"
                     + (f" (origine {DEFAULT_LIMITS[key] * 100:.0f} %)" if value > DEFAULT_LIMITS[key] else ""))
    if cfg.muted_alerts:
        lines.append("Alertes désactivées : " + " ; ".join(k.split("|")[-1] for k in cfg.muted_alerts))
    lines.append("")

    if bundle.stream:
        replays = replay_stream(bundle.stream, cfg)
        lines += [f"Flux brut : {bundle.stream.get('duration_s', 0):.0f} s, {len(bundle.stream.get('t_b', []))} "
                  f"impulsions bougie, {len(bundle.stream.get('t_r', []))} impulsions rouleau, {len(replays)} fenêtres", ""]
        states = Counter(STATE_LABELS.get(r.state, r.state) for r in replays)
        lines.append("États du banc : " + ", ".join(f"{name} {count}" for name, count in states.most_common()))
        problems = Counter(p for r in replays for p in r.problems)
        lines.append("")
        lines.append("Signatures trouvées (nombre de fenêtres) :" if problems else
                     "Aucune signature de défaut dans ce flux.")
        for title, count in problems.most_common():
            lines.append(f"  {count:3d}  {title}")
        lines += ["", "Grandeurs par fenêtre, en % (seuil entre crochets) :"]
        keys = list(DEFAULT_LIMITS)
        lines.append("  début  état          " + "  ".join(f"{k[:12]:>12}" for k in keys))
        lines.append("                        " + "  ".join(f"[{current[k] * 100:>5.1f} %]".rjust(12) for k in keys))
        for r in replays:
            values = "  ".join((f"{r.metrics[k] * 100:12.1f}" + ("!" if r.metrics[k] > current[k] else " "))[:13]
                               if k in r.metrics else f"{'-':>12} " for k in keys)
            lines.append(f"  {r.start_s:5.0f}s {STATE_LABELS.get(r.state, r.state):<13} {values}")
        learned = learn_baseline([r.metrics for r in replays if r.metrics], "relecture")
        lines += ["", "Ce qu'un apprentissage sur ce flux donnerait : " + learned.message]
        lines += lambda_lines(bundle.stream, cfg)
    else:
        lines.append("Pas de flux brut dans ce paquet (logiciel antérieur à 2.8, ou Arduino non connecté).")

    lines += ["", f"Tirs du paquet : {len(bundle.runs)}"]
    for run in bundle.runs:
        run_cfg = Config.from_dict(run.config) if run.config else cfg
        try:
            result = run.analyse(run_cfg)
        except Exception as exc:  # un tir illisible ne doit pas empêcher de lire les autres
            lines.append(f"  {run.name} : calcul impossible ({exc})")
            continue
        lines.append(f"  {run.name} ({run.date}{', simulé' if run.simulated else ''}) : "
                     f"{result.peak_power:.2f} ch, qualité {result.quality_label.lower()}, "
                     f"{len(run.t_b_us)} étincelles, {len(run.t_r_us)} impulsions rouleau")
        if result.engine_temp:
            lines.append("      moteur : " + " → ".join("?" if v is None else f"{v:.0f} °C" for v in result.engine_temp))
        rich = richness(result)
        if rich is not None:
            lines.append(f"      richesse : {afr_text(rich.zone_afr)} en zone, le plus pauvre {rich.leanest:.1f} AFR"
                         if rich.samples >= 5 else "      richesse : pas assez de mesures valables en zone")
        for reason in result.quality_reasons:
            lines.append(f"      qualité : {reason}")
        for issue in run_issues(run.t_b_us, run.t_r_us, run_cfg, len(run.resets_us), run.link_lost):
            lines.append(f"      montage : {issue.title}")
    if bundle.summary:
        lines += ["", "-" * 40, "Résumé écrit par le logiciel d'origine :", "", bundle.summary]
    return "\n".join(lines) + "\n"
