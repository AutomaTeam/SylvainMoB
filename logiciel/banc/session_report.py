"""Rapport de séance : toute la journée de réglage en un PDF, à garder ou à montrer."""
from __future__ import annotations

import textwrap
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages

from .engine_sensors import LEAN_DANGER_AFR, richness
from .journal import Journal, run_datetime
from .report import ADVICE_COLORS, INK, MUTED, POWER_COLOR, SPEED_COLOR, _fr, _style
from .setup_sheet import spread_pct
from .tuning import ADVICE_LEVELS

STEP_COLORS = ["#1F77B4", "#D62728", "#2CA02C", "#9467BD", "#FF7F0E", "#17BECF", "#8C564B", "#E377C2",
               "#7F7F7F", "#BCBD22"]
STATUS_TEXT = {"gain": "meilleur", "perte": "moins bon", "contraste": "contrasté", "incertain": "pas de différence",
               "pas_assez": "pas assez de tirs", "": ""}


def _color(step_index: int) -> str:
    return STEP_COLORS[step_index % len(STEP_COLORS)]


def _text_block(fig, x: float, y: float, text: str, width: int, size: float = 8.8, color: str = INK,
                step: float = 0.016) -> float:
    for line in textwrap.wrap(text, width) or [""]:
        fig.text(x, y, line, fontsize=size, color=color, parse_math=False)
        y -= step
    return y


def _summary_page(pdf: PdfPages, journal: Journal, vehicle: str, day: str, simulated: bool) -> None:
    fig = plt.figure(figsize=(8.27, 11.69))
    fig.text(0.08, 0.94, "Banc de puissance : rapport de séance", fontsize=18, fontweight="bold", color=INK)
    fig.text(0.08, 0.915, f"{vehicle}   ·   {day}   ·   {len(journal.runs)} tirs, {len(journal.steps)} réglages",
             fontsize=10, color=MUTED)
    y = 0.885
    if simulated:
        fig.text(0.08, y, "DONNÉES SIMULÉES : ces tirs ne proviennent pas d'une mesure réelle.", fontsize=10.5,
                 fontweight="bold", color="#C0392B")
        y -= 0.025

    fig.text(0.08, y, "Meilleur réglage", fontsize=11, fontweight="bold", color=INK)
    y -= 0.022
    fig.text(0.08, y, journal.best_title or "—", fontsize=10.5, fontweight="bold", color="#B7791F",
             parse_math=False)
    y = _text_block(fig, 0.08, y - 0.02, journal.best_detail, 100, color=INK) - 0.015

    if journal.warnings:
        fig.text(0.08, y, "À savoir", fontsize=11, fontweight="bold", color=INK)
        y -= 0.022
        for warning in journal.warnings:
            y = _text_block(fig, 0.095, y, f"• {warning}", 100, color="#B7791F") - 0.004
        y -= 0.012

    fig.text(0.08, y, "Réglages essayés, dans l'ordre", fontsize=11, fontweight="bold", color=INK)
    y -= 0.024
    headers = [(0.08, "N°"), (0.12, "Réglage"), (0.52, "Tirs"), (0.58, "Puissance max"), (0.74, "Accélération"),
               (0.87, "Bilan")]
    for x, text in headers:
        fig.text(x, y, text, fontsize=8.2, fontweight="bold", color=MUTED)
    window = f" ({journal.window[0]:.0f}-{journal.window[1]:.0f} km/h)" if journal.window else ""
    for index, step in enumerate(journal.steps):
        y -= 0.02
        if y < 0.30:
            fig.text(0.12, y, f"... et {len(journal.steps) - index} autres réglages.", fontsize=8.2, color=MUTED)
            break
        power = step.group.values("peak_power")
        accel = step.group.values("accel_s")
        best = " ★" if journal.best == index else ""
        fig.text(0.08, y, f"{step.number}{best}", fontsize=8.6, fontweight="bold", color=_color(index))
        fig.text(0.12, y, textwrap.shorten(step.short, 62, placeholder="..."), fontsize=8.4, color=INK,
                 parse_math=False)
        fig.text(0.52, y, str(step.group.n), fontsize=8.4, color=INK)
        if len(power):
            spread = f" ± {_fr(spread_pct(power), 1)} %" if len(power) > 1 else ""
            fig.text(0.58, y, f"{_fr(power.mean(), 2)} ch{spread}", fontsize=8.4, color=INK)
        if len(accel):
            fig.text(0.74, y, f"{_fr(accel.mean(), 2)} s", fontsize=8.4, color=INK)
        fig.text(0.87, y, STATUS_TEXT.get(step.status, step.status), fontsize=8.4,
                 color={"gain": "#2E8B57", "perte": "#C0392B"}.get(step.status, MUTED))
    if window:
        y -= 0.018
        fig.text(0.58, y, f"Accélération mesurée{window}", fontsize=7.5, color=MUTED)
    y -= 0.04

    fig.text(0.08, y, "Prochain essai", fontsize=11, fontweight="bold", color=INK)
    for advice in journal.next_steps:
        wrapped = textwrap.wrap(advice.detail, 92)
        if y - 0.03 - 0.015 * len(wrapped) < 0.05:
            break
        y -= 0.03
        fig.text(0.08, y, ADVICE_LEVELS.get(advice.level, advice.level), fontsize=8.3, fontweight="bold",
                 color=ADVICE_COLORS.get(advice.level, MUTED))
        fig.text(0.2, y, advice.title, fontsize=9.3, fontweight="bold", color=INK, parse_math=False)
        for line in wrapped:
            y -= 0.015
            fig.text(0.2, y, line, fontsize=8.1, color=INK, parse_math=False)
    pdf.savefig(fig)
    plt.close(fig)


def _curves_page(pdf: PdfPages, journal: Journal) -> None:
    fig, (top, bottom) = plt.subplots(2, 1, figsize=(8.27, 11.0))
    fig.suptitle("Courbes de la séance", fontsize=13, fontweight="bold", color=INK)
    speed_axis = any(entry.result.curve_is_speed for entry in journal.runs)
    seen: set[int] = set()
    for entry in journal.runs:
        result = entry.result
        if not len(result.curve_x):
            continue
        label = None
        if entry.step not in seen:
            seen.add(entry.step)
            label = f"Réglage {journal.steps[entry.step].number}"
        top.plot(result.curve_x, result.curve_power, color=_color(entry.step), linewidth=1.1, alpha=0.85,
                 label=label)
    top.set_title("Puissance de chaque tir, couleur par réglage", fontsize=9.5, fontweight="bold")
    top.set_xlabel("Vitesse (km/h)" if speed_axis else "Régime moteur (tr/min)", fontsize=8.5)
    top.set_ylabel("Puissance (ch)", color=POWER_COLOR, fontsize=8.5)
    top.set_ylim(bottom=0)
    _style(top)
    if seen:
        top.legend(fontsize=7.5, loc="lower center", ncol=min(len(seen), 5), framealpha=0.9)

    numbers = [entry.number for entry in journal.runs]
    powers = [entry.result.peak_power for entry in journal.runs]
    bottom.plot(numbers, powers, color="#B0B5BD", linewidth=0.8, zorder=1)
    for entry in journal.runs:
        bottom.scatter([entry.number], [entry.result.peak_power], color=_color(entry.step), s=28, zorder=2)
    bottom.set_title("Puissance maxi, tir par tir, dans l'ordre de la séance", fontsize=9.5, fontweight="bold")
    bottom.set_xlabel("Tir de la séance", fontsize=8.5)
    bottom.set_ylabel("Puissance max (ch)", color=POWER_COLOR, fontsize=8.5)
    _style(bottom)
    accel = [(entry.number, entry.accel_s) for entry in journal.runs if entry.accel_s]
    if accel:
        right = bottom.twinx()
        right.plot([a[0] for a in accel], [a[1] for a in accel], "s--", color=SPEED_COLOR, markersize=3.5,
                   linewidth=0.8, alpha=0.8)
        right.set_ylabel("Accélération (s)", color=SPEED_COLOR, fontsize=8.5)
        right.tick_params(labelsize=8)
        right.spines["top"].set_visible(False)
    fig.tight_layout(rect=(0, 0, 1, 0.97))
    pdf.savefig(fig)
    plt.close(fig)


def _runs_page(pdf: PdfPages, journal: Journal) -> None:
    rows_per_page = 40
    for page_start in range(0, len(journal.runs), rows_per_page):
        fig = plt.figure(figsize=(8.27, 11.69))
        fig.text(0.08, 0.94, "Les tirs de la séance", fontsize=14, fontweight="bold", color=INK)
        y = 0.905
        for x, text in ((0.08, "Tir"), (0.13, "Heure"), (0.22, "Réglage"), (0.32, "Puissance"),
                        (0.45, "Accél."), (0.54, "Qualité"), (0.64, "Moteur"), (0.72, "AFR"), (0.79, "Notes")):
            fig.text(x, y, text, fontsize=8.2, fontweight="bold", color=MUTED)
        for entry in journal.runs[page_start:page_start + rows_per_page]:
            y -= 0.02
            when = run_datetime(entry.run)
            fig.text(0.08, y, str(entry.number), fontsize=8.3, color=INK)
            fig.text(0.13, y, when.strftime("%H:%M") if when.year > 1 else "", fontsize=8.3, color=INK)
            fig.text(0.22, y, str(journal.steps[entry.step].number), fontsize=8.3, fontweight="bold",
                     color=_color(entry.step))
            fig.text(0.32, y, f"{_fr(entry.result.peak_power, 2)} ch", fontsize=8.3, color=INK)
            fig.text(0.45, y, f"{_fr(entry.accel_s, 2)} s" if entry.accel_s else "", fontsize=8.3, color=INK)
            fig.text(0.54, y, entry.result.quality_label.lower(), fontsize=8.3, color=INK)
            temp = entry.run.temp_start
            fig.text(0.64, y, f"{_fr(temp, 0)} °C" if temp is not None else "", fontsize=8.3, color=INK)
            rich = richness(entry.result)
            if rich is not None and rich.samples >= 5:
                fig.text(0.72, y, _fr(rich.zone_afr, 1), fontsize=8.3,
                         color="#C0392B" if rich.leanest > LEAN_DANGER_AFR else INK)
            fig.text(0.79, y, textwrap.shorten(entry.run.notes or "", 30, placeholder="..."), fontsize=8.0,
                     color=MUTED, parse_math=False)
        pdf.savefig(fig)
        plt.close(fig)


def export_session_pdf(path: Path, journal: Journal, vehicle: str, day: str, simulated: bool = False) -> Path:
    with PdfPages(path) as pdf:
        _summary_page(pdf, journal, vehicle, day, simulated)
        if journal.runs:
            _curves_page(pdf, journal)
            _runs_page(pdf, journal)
    return path
