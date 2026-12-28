"""Rapport PDF et images, avec les graphiques du cahier des charges (matplotlib)."""
from __future__ import annotations

import textwrap
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.ticker import FuncFormatter

from .config import Config
from .processing import RunResult
from .setup_sheet import setup_lines
from .storage import SavedRun
from .tuning import ADVICE_LEVELS, TRANSMISSIONS, analyse_tuning, richness_note

RPM_COLOR = "#D63B36"
SPEED_COLOR = "#1F77B4"
TORQUE_COLOR = "#E8751A"
POWER_COLOR = "#2CA02C"
ZONE_COLOR = "#E8C468"
INK = "#20242A"
MUTED = "#6B7280"
ADVICE_COLORS = {"ok": "#2E8B57", "piste": "#B7791F", "attention": "#C0392B", "info": MUTED}


def _fr(value: float, decimals: int) -> str:
    return f"{value:.{decimals}f}".replace(".", ",")


_COMMA_AXIS = FuncFormatter(lambda value, _position: f"{value:g}".replace(".", ","))


def _comma_axes(ax) -> None:
    ax.xaxis.set_major_formatter(_COMMA_AXIS)
    ax.yaxis.set_major_formatter(_COMMA_AXIS)


def _style(ax, grid=True) -> None:
    ax.grid(grid, color="#D9DCE1", linewidth=0.6, linestyle="--")
    ax.tick_params(labelsize=8, colors=INK)
    ax.spines["top"].set_visible(False)
    _comma_axes(ax)


def _mark_corrected(ax, result: RunResult) -> None:
    for i, found in enumerate(result.corrected):
        ax.axvspan(found.start, found.end, color="#8E5BD6", alpha=0.22,
                   label="Vitesse déduite du régime" if i == 0 else None)


def _x_label(result: RunResult) -> str:
    return "Vitesse (km/h)" if result.curve_is_speed else "Régime moteur (tr/min)"


def figure_two_graphs(result: RunResult, title: str, width=8.27, height=7.0):
    """Graphe 1 : régime et vitesse / temps. Graphe 2 : couple et puissance / régime."""
    fig, (top, bottom) = plt.subplots(2, 1, figsize=(width, height))
    fig.suptitle(title, fontsize=12, fontweight="bold", color=INK)

    top.set_title("Régime et vitesse en fonction du temps", fontsize=9.5, fontweight="bold")
    top.plot(result.t, result.rpm, color=RPM_COLOR, linewidth=1.5, label="Régime moteur (tr/min)")
    top.axvspan(result.zone[0], result.zone[1], color=ZONE_COLOR, alpha=0.18, label="Zone de tir")
    _mark_corrected(top, result)
    top.set_xlabel("Temps (s)", fontsize=8.5)
    top.set_ylabel("Régime moteur (tr/min)", color=RPM_COLOR, fontsize=8.5)
    _style(top)
    right = top.twinx()
    right.plot(result.t, result.speed_kmh, color=SPEED_COLOR, linewidth=1.5, label="Vitesse (km/h)")
    right.set_ylabel("Vitesse (km/h)", color=SPEED_COLOR, fontsize=8.5)
    right.tick_params(labelsize=8)
    right.spines["top"].set_visible(False)
    _comma_axes(right)
    lines = top.get_legend_handles_labels()
    extra = right.get_legend_handles_labels()
    top.legend(lines[0] + extra[0], lines[1] + extra[1], fontsize=7.5, loc="upper left", framealpha=0.9)

    bottom.set_title("Puissance en fonction de la vitesse" if result.curve_is_speed
                     else "Couple et puissance en fonction du régime moteur", fontsize=9.5, fontweight="bold")
    bottom.plot(result.curve_x, result.curve_torque, color=TORQUE_COLOR, linewidth=1.8, label="Couple moteur (N·m)")
    bottom.set_xlabel(_x_label(result), fontsize=8.5)
    bottom.set_ylabel("Couple moteur (N·m)", color=TORQUE_COLOR, fontsize=8.5)
    bottom.set_ylim(bottom=0)
    _style(bottom)
    right2 = bottom.twinx()
    right2.plot(result.curve_x, result.curve_power, color=POWER_COLOR, linewidth=1.8, label="Puissance (ch)")
    right2.set_ylabel("Puissance (ch)", color=POWER_COLOR, fontsize=8.5)
    right2.set_ylim(bottom=0)
    right2.tick_params(labelsize=8)
    right2.spines["top"].set_visible(False)
    _comma_axes(right2)
    if len(result.curve_x):
        right2.plot([result.peak_power_x], [result.peak_power], "o", color=POWER_COLOR, markersize=5)
        right2.annotate(f"{_fr(result.peak_power, 2)} ch", (result.peak_power_x, result.peak_power),
                        textcoords="offset points", xytext=(6, 6), fontsize=8, color=POWER_COLOR)
        bottom.plot([result.peak_torque_x], [result.peak_torque], "o", color=TORQUE_COLOR, markersize=5)
        bottom.annotate(f"{_fr(result.peak_torque, 2)} N·m", (result.peak_torque_x, result.peak_torque),
                        textcoords="offset points", xytext=(6, -12), fontsize=8, color=TORQUE_COLOR)
    lines = bottom.get_legend_handles_labels()
    extra = right2.get_legend_handles_labels()
    bottom.legend(lines[0] + extra[0], lines[1] + extra[1], fontsize=7.5, loc="lower center", framealpha=0.9)
    fig.tight_layout(rect=(0, 0, 1, 0.97))
    return fig


def figure_four_graphs(result: RunResult, title: str, width=8.27, height=7.0):
    """Les quatre grandeurs en fonction du temps, pour repérer les anomalies."""
    fig, axes = plt.subplots(4, 1, figsize=(width, height), sharex=True)
    fig.suptitle(title, fontsize=12, fontweight="bold", color=INK)
    series = [
        (result.speed_kmh, SPEED_COLOR, "Vitesse (km/h)"),
        (result.rpm, RPM_COLOR, "Régime (tr/min)"),
        (result.torque_engine, TORQUE_COLOR, "Couple (N·m)"),
        (result.power_ch, POWER_COLOR, "Puissance (ch)"),
    ]
    for ax, (values, color, label) in zip(axes, series):
        ax.plot(result.t, values, color=color, linewidth=1.3)
        ax.set_ylabel(label, fontsize=8, color=color)
        ax.axvspan(result.zone[0], result.zone[1], color=ZONE_COLOR, alpha=0.15)
        if values is not result.rpm:
            _mark_corrected(ax, result)
        for anomaly in result.anomalies:
            if anomaly.severity != "info" and anomaly.t > 0:
                ax.axvline(anomaly.t, color="#C0392B", linewidth=0.7, alpha=0.6)
        _style(ax)
    axes[-1].set_xlabel("Temps (s)", fontsize=8.5)
    fig.tight_layout(rect=(0, 0, 1, 0.97))
    return fig


def export_images(path_stem: Path, result: RunResult, title: str) -> list[Path]:
    paths = []
    for suffix, builder in (("_2_graphiques", figure_two_graphs), ("_4_graphiques", figure_four_graphs)):
        fig = builder(result, title, width=11, height=7.5)
        path = Path(f"{path_stem}{suffix}.png")
        fig.savefig(path, dpi=160)
        plt.close(fig)
        paths.append(path)
    return paths


def _summary_page(pdf: PdfPages, run: SavedRun | None, result: RunResult, cfg: Config) -> None:
    fig = plt.figure(figsize=(8.27, 11.69))
    fig.text(0.08, 0.94, "Banc de puissance : rapport de tir", fontsize=18, fontweight="bold", color=INK)
    name = run.name if run else "Fichier relu"
    date = run.date if run else ""
    fig.text(0.08, 0.915, f"{cfg.vehicle_name}   ·   {name}   ·   {date}", fontsize=10, color=MUTED)
    y = 0.885
    if run and run.simulated:
        fig.text(0.08, y, "DONNÉES SIMULÉES : ce tir ne provient pas d'une mesure réelle.",
                 fontsize=10.5, fontweight="bold", color="#C0392B")
        y -= 0.025
    if not cfg.roller_confirmed and result.has_raw:
        fig.text(0.08, y, "Paramètres du rouleau non confirmés : les valeurs absolues restent indicatives.",
                 fontsize=10, fontweight="bold", color="#B7791F")
        y -= 0.025

    unit = "km/h" if result.curve_is_speed else "tr/min"
    cards = [
        ("Puissance max", f"{_fr(result.peak_power, 2)} ch", f"à {result.peak_power_x:.0f} {unit}", POWER_COLOR),
        ("Couple moteur max", f"{_fr(result.peak_torque, 2)} N·m", f"à {result.peak_torque_x:.0f} {unit}", TORQUE_COLOR),
        ("Vitesse max", f"{_fr(result.max_speed, 1)} km/h", "", SPEED_COLOR),
        ("Régime max", f"{result.max_rpm:.0f} tr/min", "", RPM_COLOR),
    ]
    for i, (label, value, sub, color) in enumerate(cards):
        x = 0.08 + i * 0.215
        fig.text(x, y - 0.03, label, fontsize=9, color=MUTED)
        fig.text(x, y - 0.058, value, fontsize=14, fontweight="bold", color=color)
        fig.text(x, y - 0.078, sub, fontsize=8.5, color=MUTED)
    y -= 0.12

    fig.text(0.08, y, "Qualité de la mesure", fontsize=11, fontweight="bold", color=INK)
    y -= 0.022
    fig.text(0.08, y, f"{result.quality_label} ({result.quality} / 100)" if result.has_raw else result.quality_label,
             fontsize=10, color=INK)
    for reason in result.quality_reasons[:5]:
        y -= 0.019
        fig.text(0.095, y, f"• {reason}", fontsize=9, color=MUTED)
    y -= 0.035

    # Un fichier relu n'a pas été calculé ici : ces réglages ne seraient pas les siens
    fig.text(0.08, y, "Réglages utilisés" if result.has_raw else "Réglages inconnus (fichier relu)",
             fontsize=11, fontweight="bold", color=INK)
    settings = [] if not result.has_raw else [
        f"Inertie totale : {_fr(cfg.total_inertia, 4)} kg·m²   ·   Diamètre rouleau : {cfg.roller_diameter_mm:.0f} mm",
        f"Impulsions par tour de rouleau : {cfg.pulses_per_rev}   ·   Étincelles par tour moteur : {cfg.sparks_per_rev:g}",
        f"Lissage : {_fr(cfg.smoothing_s, 2)} s   ·   Grille : {cfg.n_eval} points   ·   "
        f"Zone de tir : {_fr(result.zone[0], 2)} à {_fr(result.zone[1], 2)} s",
        f"Correction DIN : {'oui, facteur ' + _fr(result.atmos_factor, 3) if cfg.atmos_enabled else 'non'}   ·   "
        f"Compensation des pertes : {'oui' if cfg.losses_enabled and result.loss_torque else 'non'}",
        f"Air : {_fr(cfg.atmos_temp_c, 1)} °C, {_fr(cfg.atmos_pressure_hpa, 0)} hPa "
        f"({'mesurés par le capteur' if cfg.atmos_source == 'capteur' else 'saisis dans les réglages'})",
    ]
    for line in settings:
        y -= 0.021
        fig.text(0.095, y, line, fontsize=9, color=INK)
    y -= 0.035

    fig.text(0.08, y, f"Anomalies ({len(result.anomalies)})", fontsize=11, fontweight="bold", color=INK)
    if not result.anomalies:
        y -= 0.021
        fig.text(0.095, y, "Aucune anomalie détectée.", fontsize=9, color=MUTED)
    shown = result.anomalies[:18]
    for anomaly in shown:
        y -= 0.019
        color = {"error": "#C0392B", "warn": "#B7791F"}.get(anomaly.severity, MUTED)
        fig.text(0.095, y, f"t = {_fr(anomaly.t, 2):>6} s   {anomaly.message}", fontsize=8.3, color=color)
    if len(result.anomalies) > len(shown):
        y -= 0.019
        fig.text(0.095, y, f"... et {len(result.anomalies) - len(shown)} autres.", fontsize=8.3, color=MUTED)

    if run and run.notes:
        fig.text(0.08, 0.06, f"Notes : {run.notes}", fontsize=9, color=INK, wrap=True, parse_math=False)
    pdf.savefig(fig)
    plt.close(fig)


def _advice_page(pdf: PdfPages, run: SavedRun | None, result: RunResult, cfg: Config) -> None:
    """Fiche réglage du tir et pistes de réglage tirées de la mesure."""
    fig = plt.figure(figsize=(8.27, 11.69))
    fig.text(0.08, 0.94, "Réglage de la mobylette", fontsize=18, fontweight="bold", color=INK)
    y = 0.905
    fig.text(0.08, y, "Fiche réglage du tir", fontsize=11, fontweight="bold", color=INK)
    lines = setup_lines(run.setup if run else None) or ["Non renseignée."]
    for line in lines:
        y -= 0.02
        fig.text(0.095, y, line, fontsize=9, color=INK if run and run.setup else MUTED, parse_math=False)
    y -= 0.04

    report = analyse_tuning(result, cfg)
    fig.text(0.08, y, "Pistes de réglage", fontsize=11, fontweight="bold", color=INK)
    y -= 0.018
    fig.text(0.08, y, f"Transmission : {TRANSMISSIONS.get(report.transmission, report.transmission).lower()}"
             f"{' (détectée)' if report.detected else ''}. {richness_note(result)}.", fontsize=8.5, color=MUTED)
    for item in report.advice:
        wrapped = textwrap.wrap(item.detail, 92)
        if y - 0.024 - 0.0155 * len(wrapped) < 0.05:
            break
        y -= 0.03
        fig.text(0.08, y, f"{ADVICE_LEVELS[item.level]} · {item.topic}", fontsize=8.5, fontweight="bold",
                 color=ADVICE_COLORS[item.level])
        fig.text(0.26, y, item.title, fontsize=9.5, fontweight="bold", color=INK)
        for line in wrapped:
            y -= 0.0155
            fig.text(0.26, y, line, fontsize=8.2, color=INK)
    pdf.savefig(fig)
    plt.close(fig)


def export_pdf(path: Path, run: SavedRun | None, result: RunResult, cfg: Config) -> Path:
    title = f"Analyse des performances : {run.name if run else 'fichier relu'}"
    if run and run.simulated:
        title += " (SIMULATION)"
    with PdfPages(path) as pdf:
        _summary_page(pdf, run, result, cfg)
        _advice_page(pdf, run, result, cfg)
        for builder in (figure_two_graphs, figure_four_graphs):
            fig = builder(result, title, width=8.27, height=9.0)
            pdf.savefig(fig)
            plt.close(fig)
    return path
