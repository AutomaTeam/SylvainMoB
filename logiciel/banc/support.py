"""Paquet de dépannage : tout ce qu'il faut à quelqu'un qui aide à distance, dans un seul zip."""
from __future__ import annotations

import json
import platform
import zipfile
from datetime import datetime
from pathlib import Path

from . import APP_VERSION, FIRMWARE_VERSION
from .commissioning import milestones
from .config import Config, app_data_dir
from .installation import Installation, check_plan, expected_values, ground_plan
from .protocol import LinkStats
from .troubleshoot import Issue

LOG_TAIL_BYTES = 300_000
RUNS_KEPT = 3


def bundle_name(now: datetime | None = None) -> str:
    return f"aide_banc_{(now or datetime.now()).strftime('%Y-%m-%d_%H%M')}.zip"


def plan_text(cfg: Config) -> str:
    inst = Installation.from_dict(cfg.installation)
    lines = ["PLAN DE MONTAGE", "=" * 15, ""]
    for key, value in inst.to_dict().items():
        lines.append(f"{key} = {value}")
    lines += ["", "Contrôle du plan", "-" * 16]
    findings = check_plan(inst, cfg)
    for finding in findings:
        lines.append(f"[{finding.level}] {finding.title}")
        if finding.detail:
            lines.append(f"    {finding.detail}")
    if not findings:
        lines.append("Rien à signaler.")
    lines += ["", "Valeurs attendues", "-" * 17]
    for key, value in expected_values(inst, cfg).items():
        lines.append(f"{key} = {value}")
    lines += ["", "Masses", "-" * 6]
    for net, members in ground_plan(inst):
        lines.append(f"{net} : " + ", ".join(members))
    return "\n".join(lines) + "\n"


def summary_text(cfg: Config, stats: LinkStats | None, connected: bool, simulated: bool, alerts: list[Issue],
                 has_real_run: bool, now: datetime | None = None) -> str:
    now = now or datetime.now()
    lines = ["PAQUET DE DÉPANNAGE DU BANC DE PUISSANCE", "=" * 40, "",
             f"Créé le {now.strftime('%d/%m/%Y à %H:%M')}",
             f"Logiciel {APP_VERSION}, firmware fourni {FIRMWARE_VERSION}",
             f"Windows : {platform.platform()}", ""]
    if connected:
        lines.append("Liaison : SIMULATEUR" if simulated else "Liaison : UNO connecté")
    else:
        lines.append("Liaison : non connecté")
    if stats is not None and connected:
        inst = Installation.from_dict(cfg.installation)
        spark, roller = ("D3", "D2") if inst.ardyno else ("D2", "D3")
        lines += [f"  carte : {stats.board_label}"
                  + (f" (câblage {stats.wiring}, {'imposé' if stats.wiring_forced else 'détecté'}, indice "
                     f"{stats.wiring_evidence})" if stats.wiring else " (modèle non annoncé par le firmware)"),
                  f"  firmware annoncé : {stats.firmware or 'pas encore'}",
                  f"  impulsions reçues : bougie {spark} {stats.received_b}, rouleau {roller} {stats.received_r}",
                  f"  fronts rejetés : bougie {spark} {stats.rejected_b}, rouleau {roller} {stats.rejected_r}",
                  f"  pertes : tampon {stats.lost_buffer}, USB {stats.lost_link}, lignes illisibles {stats.corrupted}",
                  f"  redémarrages : {stats.resets}",
                  f"  anti-rebonds dans l'UNO : bougie {stats.blanking_b} µs, rouleau {stats.blanking_r} µs"]
        temperature = stats.fresh_engine_temp()
        lines.append(f"  thermocouple : {stats.engine_temp_status or 'rien reçu'}"
                     + (f", {temperature:.1f} °C" if temperature is not None else ""))
        lambda_state = {None: "état inconnu", True: "activée", False: "coupée"}[stats.lambda_on]
        lines.append(f"  sonde lambda : {lambda_state}, {stats.received_l} mesures reçues"
                     + (f", dernière somme A0 {stats.lambda_raw}" if stats.lambda_raw is not None else ""))
    lines += ["", "Alertes de la surveillance en direct", "-" * 36]
    if alerts:
        for issue in alerts:
            lines.append(f"[{issue.level}] {issue.title}")
            if issue.detail:
                lines.append(f"    {issue.detail}")
    else:
        lines.append("Aucune.")
    if cfg.muted_alerts:
        lines += ["", "Alertes désactivées sur ce banc (« Ne plus signaler »)"]
        lines += [f"  {key.split('|')[-1] or key}" for key in cfg.muted_alerts]
    lines += ["", "Mise en service", "-" * 15]
    for step in milestones(cfg, has_real_run):
        lines.append(f"[{'fait' if step.done else 'à faire'}] {step.title} : {step.detail}")
    check = cfg.last_check
    lines += ["", "Dernière vérification guidée", "-" * 28]
    if check:
        lines.append(f"{check.get('date', '?')}{' (simulateur)' if check.get('simulated') else ''} : "
                     f"{check.get('summary', '?')}")
        for key, level in check.get("steps", {}).items():
            lines.append(f"  {key} : {level}")
            for title in check.get("issues", {}).get(key, []):
                lines.append(f"      - {title}")
    else:
        lines.append("Jamais faite.")
    lines += ["", "Contenu du paquet", "-" * 17,
              "LISEZMOI.txt : ce résumé",
              "plan_de_montage.txt et schema.svg : le montage décrit dans la page Câblage",
              "reglages.json : tous les réglages du logiciel",
              "terminal.txt : les derniers échanges avec l'Arduino",
              ("flux.json : les deux dernières minutes d'impulsions brutes (et de sonde lambda), rejouables "
               "(BancPuissance.exe --paquet)"),
              "erreurs.log et plantage.log : les journaux d'erreurs du logiciel (s'ils existent)",
              f"tirs/ : les {RUNS_KEPT} derniers tirs, impulsions brutes comprises"]
    return "\n".join(lines) + "\n"


STREAM_S = 120.0


def recent_stream(store, windows: list[dict] | None = None, seconds: float = STREAM_S) -> dict | None:
    """Les dernières impulsions brutes, en µs depuis le début de l'extrait, et les fenêtres de la surveillance."""
    end = int(store.latest_us)
    if end <= 0:
        return None
    start = max(end - int(seconds * 1e6), 0)
    t_b, t_r = store.window(start, end)
    t_l, raw_l = store.lambda_window(start, end)
    return {"origin_us": start, "duration_s": (end - start) / 1e6,
            "t_b": (t_b - start).tolist(), "t_r": (t_r - start).tolist(),
            "t_l": (t_l - start).tolist(), "raw_l": raw_l.tolist(),
            "windows": [dict(w, start_us=w["start_us"] - start, end_us=w["end_us"] - start)
                        for w in (windows or []) if w["start_us"] >= start]}


def build_bundle(dest: Path, cfg: Config, *, stats: LinkStats | None = None, connected: bool = False,
                 simulated: bool = False, alerts: list[Issue] | None = None, terminal: list[str] | None = None,
                 runs: list[Path] | None = None, has_real_run: bool = False, schematic_svg: str = "",
                 log_path: Path | None = None, stream: dict | None = None) -> Path:
    """Écrit le zip et renvoie son chemin. Un élément illisible est sauté, jamais bloquant."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    log_path = log_path or app_data_dir() / "erreurs.log"
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("LISEZMOI.txt", summary_text(cfg, stats, connected, simulated, alerts or [], has_real_run))
        archive.writestr("plan_de_montage.txt", plan_text(cfg))
        archive.writestr("reglages.json", json.dumps(cfg.to_dict(), indent=2, ensure_ascii=False))
        if schematic_svg:
            archive.writestr("schema.svg", schematic_svg)
        archive.writestr("terminal.txt", "\n".join(terminal or []) + "\n")
        if stream:
            archive.writestr("flux.json", json.dumps(stream))
        for name, path in (("erreurs.log", log_path), ("plantage.log", log_path.with_name("plantage.log"))):
            try:
                if path.exists():
                    archive.writestr(name, path.read_bytes()[-LOG_TAIL_BYTES:])
            except OSError:
                pass
        for path in (runs or [])[:RUNS_KEPT]:
            try:
                archive.write(path, f"tirs/{path.name}")
            except OSError:
                continue
    return dest
