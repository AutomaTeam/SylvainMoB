"""Enregistrement et relecture des tirs : CSV, Excel et bibliothèque d'impulsions brutes."""
from __future__ import annotations

import csv
import json
import os
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from .config import Config, desktop_dir, library_dir
from .engine_sensors import lambda_line, lambda_series, richness, run_origin_us
from .installation import Installation
from .processing import RunResult, analyse_run, result_from_table
from .setup_sheet import clean_setup, setup_rows
from .tuning import ADVICE_LEVELS, analyse_tuning

CSV_HEADER = ["Temps (s)", "RPM Moteur", "Vitesse (km/h)", "Couple Moteur (Nm)", "Puissance (ch)"]


@dataclass
class SavedRun:
    """Un tir : impulsions brutes et réglages, d'où tout peut être recalculé."""
    path: Path | None
    name: str
    date: str
    notes: str = ""
    simulated: bool = False
    t_b_us: list[int] = field(default_factory=list)
    t_r_us: list[int] = field(default_factory=list)
    resets_us: list[int] = field(default_factory=list)
    link_lost: int = 0
    config: dict = field(default_factory=dict)
    zone: tuple[float, float] | None = None
    summary: dict = field(default_factory=dict)
    setup: dict = field(default_factory=dict)  # fiche réglage de la mobylette au moment du tir
    # Capteurs moteur facultatifs (firmware 2.3) : sommes brutes de A0 et température au début et à la fin
    lambda_us: list[int] = field(default_factory=list)
    lambda_raw: list[int] = field(default_factory=list)
    engine_temp: list = field(default_factory=list)  # [début, fin] en °C, None si non mesurée
    favorite: bool = False

    def analyse(self, cfg: Config | None = None) -> RunResult:
        used = cfg or Config.from_dict(self.config)
        result = analyse_run(self.t_b_us, self.t_r_us, used, zone=self.zone,
                             link_lost=self.link_lost, resets_us=self.resets_us)
        attach_engine_data(result, self, used)
        return result

    @property
    def temp_start(self) -> float | None:
        return self.engine_temp[0] if self.engine_temp else None


def crop_run(run: SavedRun, start: float, end: float) -> SavedRun:
    """Conserve une plage continue, sans raccorder deux vitesses disjointes."""
    origin = run_origin_us(run.t_b_us, run.t_r_us)
    if origin is None or end <= start:
        raise ValueError("Sélectionnez une plage sur le graphique temporel.")
    lo, hi = origin + round(start * 1e6), origin + round(end * 1e6)
    roller = [t for t in run.t_r_us if lo <= t <= hi]
    if len(set(roller)) < Config.from_dict(run.config).pulses_per_rev + 3:
        raise ValueError("Zone trop courte pour calculer la vitesse et la puissance.")
    samples = [(t, v) for t, v in zip(run.lambda_us, run.lambda_raw) if lo <= t <= hi]
    return replace(run, path=None, name=run_stem(), zone=None, summary={},
                   notes=f"Extrait de {run.name} ({start:.3f}–{end:.3f} s) · {run.notes}",
                   t_r_us=roller, t_b_us=[t for t in run.t_b_us if lo <= t <= hi],
                   resets_us=[t for t in run.resets_us if lo <= t <= hi],
                   lambda_us=[t for t, _ in samples], lambda_raw=[v for _, v in samples],
                   engine_temp=[], favorite=False)


def attach_engine_data(result: RunResult, run: SavedRun, cfg: Config) -> None:
    """Richesse et température du tir, rangées dans son résultat.

    La droite tension -> AFR est celle du plan de montage du calcul : la corriger puis recalculer le tir
    corrige ses richesses, puisque les mesures brutes de A0 sont gardées."""
    origin = run_origin_us(run.t_b_us, run.t_r_us)
    if origin is not None:
        result.lambda_t, result.lambda_afr = lambda_series(
            run.lambda_us, run.lambda_raw, lambda_line(Installation.from_dict(cfg.installation)), origin)
    if run.engine_temp and any(value is not None for value in run.engine_temp):
        result.engine_temp = (run.engine_temp[0], run.engine_temp[-1])


# Ce qui définit le rouleau : des tirs calculés avec des valeurs différentes ne se comparent pas
ROLLER_FIELDS = ("roller_inertia", "extra_inertia", "roller_diameter_mm", "pulses_per_rev")
# Réglages du banc qui changent le calcul d'un tir
BENCH_FIELDS = ROLLER_FIELDS + ("sparks_per_rev", "atmos_enabled", "losses_enabled", "rpm_min", "rpm_max",
                                "misfire_drop_rpm")


def roller_of(config: dict) -> tuple:
    return tuple(config.get(name) for name in ROLLER_FIELDS)


def current_bench(run_config: dict, current: Config) -> Config:
    """Les réglages actuels du banc pour recalculer un tir, sans ce qui appartient au tir lui-même :
    son lissage et l'air que le capteur a mesuré ce jour-là."""
    used = Config.from_dict(run_config)
    cfg = Config.from_dict(current.to_dict())
    cfg.smoothing_s = used.smoothing_s
    if used.atmos_source == "capteur":
        cfg.atmos_temp_c, cfg.atmos_pressure_hpa = used.atmos_temp_c, used.atmos_pressure_hpa
        cfg.atmos_source = "capteur"
    return cfg


def bench_changed(run_config: dict, current: Config) -> bool:
    """Le tir a-t-il été calculé avec d'autres réglages du banc que les réglages actuels ?"""
    used = Config.from_dict(run_config)
    target = current_bench(run_config, current)
    names = BENCH_FIELDS + (("atmos_temp_c", "atmos_pressure_hpa") if target.atmos_enabled else ())
    return any(getattr(used, name) != getattr(target, name) for name in names)


def recompute_run(run: SavedRun, current: Config) -> RunResult:
    """Recalcule un tir de l'historique depuis ses impulsions brutes, et l'enregistre."""
    cfg = current_bench(run.config, current)
    result = run.analyse(cfg)
    save_to_library(run, result, cfg, run.path.parent if run.path else None)
    return result


def run_stem(now: datetime | None = None) -> str:
    return f"tir_dyno_{(now or datetime.now()).strftime('%Y-%m-%d_%H%M')}"


def _free_path(folder: Path, stem: str, suffix: str) -> Path:
    """Deux tirs dans la même minute ne doivent pas s'écraser."""
    path = folder / f"{stem}{suffix}"
    index = 2
    while path.exists():
        path = folder / f"{stem}_{index}{suffix}"
        index += 1
    return path


def _summary(result: RunResult) -> dict:
    rich = richness(result)
    extra = {"afr": round(rich.zone_afr, 2)} if rich is not None and rich.samples else {}
    if result.engine_temp and result.engine_temp[0] is not None:
        extra["temp_start"] = round(result.engine_temp[0], 1)
    return extra | {
        "peak_power": round(result.peak_power, 3),
        "peak_power_x": round(result.peak_power_x, 1),
        "peak_torque": round(result.peak_torque, 3),
        "peak_torque_x": round(result.peak_torque_x, 1),
        "max_speed": round(result.max_speed, 2),
        "max_rpm": round(result.max_rpm, 0),
        "quality": result.quality_label,
        "x_is_speed": result.curve_is_speed,
    }


def save_to_library(run: SavedRun, result: RunResult | None, cfg: Config, folder: Path | None = None) -> Path:
    """Sans résultat, les impulsions brutes sont tout de même conservées : rien n'est perdu."""
    folder = folder or library_dir()
    folder.mkdir(parents=True, exist_ok=True)
    run.config = cfg.to_dict()
    if result is not None:
        run.summary = _summary(result)
        run.zone = result.zone
    if run.path is None:
        run.path = _free_path(folder, run.name, ".json")
        run.name = run.path.stem
    payload = {
        "version": 1,
        "name": run.name,
        "date": run.date,
        "notes": run.notes,
        "setup": clean_setup(run.setup),
        "simulated": run.simulated,
        "summary": run.summary,
        "zone": list(run.zone) if run.zone else None,
        "config": run.config,
        "link_lost": run.link_lost,
        "resets_us": [int(x) for x in run.resets_us],
        "t_b_us": [int(x) for x in run.t_b_us],
        "t_r_us": [int(x) for x in run.t_r_us],
    }
    if run.favorite:
        payload["favorite"] = True
    if run.lambda_us:
        payload["lambda_us"] = [int(x) for x in run.lambda_us]
        payload["lambda_raw"] = [int(x) for x in run.lambda_raw]
    if run.engine_temp:
        payload["engine_temp"] = [None if v is None else round(float(v), 2) for v in run.engine_temp]
    temporary = run.path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    temporary.replace(run.path)
    return run.path


def _load_payload(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_run(path: Path) -> SavedRun:
    data = _load_payload(path)
    zone = data.get("zone")
    return SavedRun(path=Path(path), name=data.get("name", Path(path).stem), date=data.get("date", ""),
                    notes=data.get("notes", ""), simulated=bool(data.get("simulated")),
                    t_b_us=data.get("t_b_us", []), t_r_us=data.get("t_r_us", []),
                    resets_us=data.get("resets_us", []), link_lost=int(data.get("link_lost", 0)),
                    config=data.get("config", {}), zone=tuple(zone) if zone else None,
                    summary=data.get("summary", {}), setup=clean_setup(data.get("setup")),
                    lambda_us=list(data.get("lambda_us", [])), lambda_raw=list(data.get("lambda_raw", [])),
                    engine_temp=_temps(data.get("engine_temp")), favorite=data.get("favorite") is True)


def set_favorite(path: Path, favorite: bool) -> None:
    """Marque un tir sans toucher au reste, ni à sa date : l'historique est trié par date de fichier."""
    path = Path(path)
    data = _load_payload(path)
    data["favorite"] = bool(favorite)
    stat = path.stat()
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.utime(temporary, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    temporary.replace(path)


def _temps(value) -> list:
    if not isinstance(value, list):
        return []
    return [float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None for v in value[:2]]


def list_library(folder: Path | None = None) -> list[SavedRun]:
    """Les tirs du plus récent au plus ancien ; un fichier abîmé est simplement ignoré."""
    folder = folder or library_dir()
    runs = []
    for path in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            runs.append(load_run(path))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return runs


def table_rows(result: RunResult) -> list[list[float]]:
    return [[round(float(t), 4), round(float(rpm), 1), round(float(v), 2), round(float(c), 2), round(float(p), 2)]
            for t, rpm, v, c, p in zip(result.t, result.rpm, result.speed_kmh, result.torque_engine, result.power_ch)]


def write_csv(path: Path, result: RunResult) -> Path:
    """Colonnes et format du cahier des charges."""
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(CSV_HEADER)
        writer.writerows(table_rows(result))
    return path


def save_csv_to_desktop(stem: str, result: RunResult, cfg: Config) -> Path:
    """tir_dyno_YYYY-MM-DD_HHMM.csv sur le Bureau, comme demandé dans le cahier des charges."""
    folder = Path(cfg.csv_dir) if cfg.csv_dir else desktop_dir()
    folder.mkdir(parents=True, exist_ok=True)
    return write_csv(_free_path(folder, stem, ".csv"), result)


def save_excel_beside(csv_path: Path, run: SavedRun, result: RunResult, cfg: Config) -> Path:
    """Classeur à côté du CSV : un CSV à virgules s'ouvre sur une seule colonne dans un Excel français."""
    return export_xlsx(_free_path(csv_path.parent, csv_path.stem, ".xlsx"), run, result, cfg)


def _column_index(header: list[str]) -> dict[str, int] | None:
    keys = {"t": ("temps", "time"), "rpm": ("rpm", "régime", "regime"), "v": ("vitesse", "speed"),
            "c": ("couple", "torque"), "p": ("puissance", "power")}
    found: dict[str, int] = {}
    for index, title in enumerate(header):
        lowered = str(title).strip().lower()
        for key, words in keys.items():
            if key not in found and any(word in lowered for word in words):
                found[key] = index
    return found if len(found) == 5 else None


def _to_float(value) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    return float(str(value).strip().replace(",", "."))


def _rows_to_result(rows: list[list], cfg: Config) -> RunResult:
    if not rows:
        raise ValueError("Le fichier est vide.")
    columns = _column_index(rows[0])
    if columns is None:
        raise ValueError("Colonnes attendues : Temps, RPM Moteur, Vitesse, Couple Moteur, Puissance.")
    values: dict[str, list[float]] = {key: [] for key in columns}
    for row in rows[1:]:
        try:
            parsed = {key: _to_float(row[index]) for key, index in columns.items()}
        except (ValueError, IndexError, TypeError):
            continue
        for key, value in parsed.items():
            values[key].append(value)
    if len(values["t"]) < 2:
        raise ValueError("Le fichier ne contient pas de mesures lisibles.")
    return result_from_table(values["t"], values["rpm"], values["v"], values["c"], values["p"], cfg)


def read_table_file(path: Path, cfg: Config) -> RunResult:
    """Relit un tir exporté, y compris un CSV ouvert et réenregistré par Excel (« ; »)."""
    path = Path(path)
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook
        workbook = load_workbook(path, read_only=True, data_only=True)
        sheet = workbook["Mesures"] if "Mesures" in workbook.sheetnames else workbook.worksheets[0]
        rows = [list(row) for row in sheet.iter_rows(values_only=True)]
        workbook.close()
    else:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        first = text.split("\n", 1)[0]
        delimiter = ";" if ";" in first else "\t" if "\t" in first else ","
        rows = list(csv.reader(text.splitlines(), delimiter=delimiter))
    return _rows_to_result(rows, cfg)


def _dual_axis_chart(title: str, x_title: str, sheet, x_column: int, last_row: int, left: tuple, right: tuple,
                     x_min: float, x_max: float):
    """Graphique Excel à deux axes verticaux. left et right : (colonne, titre, couleur)."""
    from openpyxl.chart import Reference, ScatterChart, Series

    def plot(spec: tuple) -> ScatterChart:
        column, axis_title, color = spec
        chart = ScatterChart()
        chart.scatterStyle = "lineMarker"
        x_values = Reference(sheet, min_col=x_column, min_row=2, max_row=last_row)
        series = Series(Reference(sheet, min_col=column, min_row=1, max_row=last_row), x_values, title_from_data=True)
        series.marker.symbol = "none"
        series.smooth = False
        series.graphicalProperties.line.solidFill = color
        series.graphicalProperties.line.width = 19050
        chart.series.append(series)
        chart.y_axis.title = axis_title
        chart.y_axis.title.overlay = False
        chart.y_axis.delete = False
        chart.y_axis.scaling.min = 0
        return chart

    chart = plot(left)
    chart.title = title
    chart.title.overlay = False
    chart.height, chart.width = 8.5, 19
    chart.legend.position = "b"
    chart.legend.overlay = False
    chart.x_axis.title = x_title
    chart.x_axis.title.overlay = False
    chart.x_axis.delete = False
    chart.x_axis.number_format = "0"
    chart.x_axis.majorGridlines = None
    chart.x_axis.scaling.min = x_min
    chart.x_axis.scaling.max = x_max

    second = plot(right)
    second.y_axis.axId = 200
    second.y_axis.crosses = "max"
    second.y_axis.majorGridlines = None
    chart += second
    return chart


def export_xlsx(path: Path, run: SavedRun | None, result: RunResult, cfg: Config) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Mesures"
    sheet.append(CSV_HEADER)
    for row in table_rows(result):
        sheet.append(row)
    header_fill = PatternFill("solid", fgColor="1F2329")
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center")
    for letter, width in zip("ABCDE", (11, 13, 15, 20, 15)):
        sheet.column_dimensions[letter].width = width
    sheet.freeze_panes = "A2"

    summary = workbook.create_sheet("Résumé", 0)
    x_unit = "km/h" if result.curve_is_speed else "tr/min"
    info = [
        ("Tir", run.name if run else "Fichier relu"),
        ("Date", run.date if run else ""),
        ("Données", "SIMULATION" if run and run.simulated else "Mesures"),
        ("Notes", run.notes if run else ""),
        *setup_rows(run.setup if run else None),
        ("", ""),
        ("Puissance maximale (ch)", round(result.peak_power, 2)),
        (f"à ({x_unit})", round(result.peak_power_x)),
        ("Couple moteur maximal (N·m)", round(result.peak_torque, 2)),
        (f"à ({x_unit})", round(result.peak_torque_x)),
        ("Vitesse maximale (km/h)", round(result.max_speed, 1)),
        ("Régime maximal (tr/min)", round(result.max_rpm)),
        ("Qualité de la mesure", result.quality_label),
        ("", ""),
        ("Inertie totale (kg·m²)", cfg.total_inertia),
        ("Diamètre rouleau (mm)", cfg.roller_diameter_mm),
        ("Dimensions du rouleau vérifiées", "oui" if cfg.roller_confirmed else "NON : valeurs indicatives"),
        ("Impulsions par tour de rouleau", cfg.pulses_per_rev),
        ("Fenêtre de lissage (s)", cfg.smoothing_s),
    ]
    for label, value in info:
        summary.append([label, value])
        if isinstance(value, str) and value.startswith("="):
            summary.cell(summary.max_row, 2).data_type = "s"
    summary.column_dimensions["A"].width = 34
    summary.column_dimensions["B"].width = 26
    for row in summary.iter_rows(min_col=1, max_col=1):
        row[0].font = Font(bold=True)

    last_row = len(result.t) + 1
    summary.add_chart(_dual_axis_chart(
        "Régime et vitesse en fonction du temps", "Temps (s)", sheet, 1, last_row,
        (2, "Régime (tr/min)", "EF5A52"), (3, "Vitesse (km/h)", "2F7FC1"),
        0.0, float(result.t[-1])), "D1")

    if len(result.curve_x):
        curves = workbook.create_sheet("Courbes")
        curves.append([f"Régime ({x_unit})", "Couple (N·m)", "Puissance (ch)"])
        for x, p, c in zip(result.curve_x, result.curve_power, result.curve_torque, strict=True):
            curves.append([float(x), round(float(c), 3), round(float(p), 3)])
        step = 5.0 if result.curve_is_speed else 500.0
        x_min = float(result.curve_x.min()) // step * step
        x_max = (float(result.curve_x.max()) // step + 1.0) * step
        summary.add_chart(_dual_axis_chart(
            "Couple et puissance", f"Régime ({x_unit})", curves, 1, len(result.curve_x) + 1,
            (2, "Couple (N·m)", "E8751A"), (3, "Puissance (ch)", "2CA02C"), x_min, x_max), "D19")

    advice_sheet = workbook.create_sheet("Conseils")
    advice_sheet.append(["Sujet", "Niveau", "Conseil", "Détail"])
    for cell in advice_sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = header_fill
    for item in analyse_tuning(result, cfg).advice:
        advice_sheet.append([item.topic, ADVICE_LEVELS[item.level], item.title, item.detail])
    for letter, width in zip("ABCD", (12, 11, 44, 110)):
        advice_sheet.column_dimensions[letter].width = width
    for row in advice_sheet.iter_rows(min_row=2):
        row[3].alignment = Alignment(wrap_text=True, vertical="top")

    workbook.save(path)
    return path
