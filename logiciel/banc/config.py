"""Configuration du banc et emplacements des fichiers."""
from __future__ import annotations

import ctypes
import json
import math
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

# Mode démo : tous les fichiers (tirs, réglages, CSV) vont dans ce dossier à part, jamais dans les vrais
DEMO_DIR: Path | None = None

MATERIALS = {"Acier": 7850.0, "Inox": 8000.0, "Fonte": 7200.0, "Aluminium": 2700.0}


def cylinder_mass(d_ext_m: float, d_int_m: float, length_m: float, density: float) -> float:
    return density * math.pi / 4.0 * (d_ext_m**2 - d_int_m**2) * length_m


def cylinder_inertia(d_ext_m: float, d_int_m: float, length_m: float, density: float) -> float:
    """Inertie d'un cylindre plein ou creux autour de son axe : J = m/8 (D² + d²)."""
    mass = cylinder_mass(d_ext_m, d_int_m, length_m, density)
    return mass / 8.0 * (d_ext_m**2 + d_int_m**2)


@dataclass
class Config:
    # Rouleau. Le diamètre vient de l'ancien programme du banc (Progr_V11.py). La longueur
    # et l'inertie restent des exemples, à mesurer : l'interface le signale tant que
    # roller_confirmed reste à False.
    roller_diameter_mm: float = 125.0
    roller_inner_diameter_mm: float = 0.0
    roller_length_mm: float = 300.0
    roller_material: str = "Acier"
    shaft_diameter_mm: float = 30.0
    shaft_length_mm: float = 450.0
    roller_inertia: float = 0.0568  # celle de la géométrie par défaut : acier plein de 125 x 300 mm et son axe
    extra_inertia: float = 0.0
    roller_confirmed: bool = False
    pulses_per_rev: int = 1

    # Moteur
    sparks_per_rev: float = 1.0
    transmission: str = "auto"  # "auto", "variateur" ou "fixe" : oriente les conseils de réglage
    gauge_rpm_max: int = 12000
    gauge_rpm_red: int = 9000
    gauge_speed_max: int = 80
    gauge_power_max: float = 6.0
    gauge_torque_max: float = 8.0

    # Traitement (valeurs du cahier des charges)
    rpm_min: float = 600.0
    rpm_max: float = 15000.0
    misfire_drop_rpm: float = 300.0
    follow_engine: bool = True  # vitesse du rouleau corrigée par le régime quand le capteur décroche (banc.follow)
    n_eval: int = 400
    smoothing_s: float = 0.5
    rpm_bin: float = 100.0
    max_plausible_power_ch: float = 15.0
    max_plausible_torque_nm: float = 25.0

    # Corrections (désactivées : formules brutes du cahier des charges)
    atmos_enabled: bool = False
    atmos_temp_c: float = 20.0
    atmos_pressure_hpa: float = 1013.0
    losses_enabled: bool = False
    atmos_from_sensor: bool = True
    atmos_source: str = "manuel"  # "capteur" quand les valeurs viennent du capteur d'air

    # Firmware
    blanking_bougie_us: int = 2000
    blanking_rouleau_us: int = 8000

    # Tir automatique
    auto_start_kmh: float = 8.0
    auto_stop_coast_s: float = 3.0
    preroll_s: float = 1.0
    max_run_s: float = 90.0

    # Divers
    vehicle_name: str = "Mobylette"
    csv_dir: str = ""
    also_xlsx: bool = True
    sounds_enabled: bool = True  # bips d'armement, de début et de fin de tir, de fin de repos, d'alerte
    last_port: str = ""
    # Fiche réglage en cours de la mobylette, recopiée dans chaque tir
    current_setup: dict = field(default_factory=dict)
    # Plan de montage (banc.installation.Installation), modifiable depuis la page Câblage
    installation: dict = field(default_factory=dict)
    # Mise en service (banc.commissioning)
    plan_reviewed: bool = False  # l'utilisateur a décrit son montage sur la page Câblage
    firmware_seen: str = ""  # dernière version de firmware annoncée par un vrai UNO
    inertia_measured: bool = False  # inertie mesurée par masse tombante
    last_check: dict = field(default_factory=dict)  # bilan de la dernière vérification guidée
    # Alertes de la surveillance que l'utilisateur ne veut plus voir sur ce banc (banc.health.issue_key)
    muted_alerts: list = field(default_factory=list)
    # Seuils de la surveillance appris sur ce banc (banc.health.learn_baseline)
    health_baseline: dict = field(default_factory=dict)

    @property
    def total_inertia(self) -> float:
        return self.roller_inertia + self.extra_inertia

    @property
    def roller_radius_m(self) -> float:
        return self.roller_diameter_mm / 2000.0

    def computed_inertia(self) -> tuple[float, float]:
        """(inertie, masse) du rouleau et de son axe, depuis la géométrie."""
        density = MATERIALS.get(self.roller_material, MATERIALS["Acier"])
        d_ext = self.roller_diameter_mm / 1000.0
        d_int = self.roller_inner_diameter_mm / 1000.0
        length = self.roller_length_mm / 1000.0
        d_shaft = self.shaft_diameter_mm / 1000.0
        l_shaft = self.shaft_length_mm / 1000.0
        inertia = cylinder_inertia(d_ext, d_int, length, density)
        mass = cylinder_mass(d_ext, d_int, length, density)
        inertia += cylinder_inertia(d_shaft, 0.0, l_shaft, MATERIALS["Acier"])
        mass += cylinder_mass(d_shaft, 0.0, l_shaft, MATERIALS["Acier"])
        return inertia, mass

    def speed_limit_kmh(self) -> float:
        """Vitesse à partir de laquelle l'anti-rebond rouleau coupe des impulsions."""
        max_pulses_per_s = 1e6 / max(self.blanking_rouleau_us, 1)
        rev_per_s = max_pulses_per_s / max(self.pulses_per_rev, 1)
        return rev_per_s * math.pi * self.roller_diameter_mm / 1000.0 * 3.6

    def rpm_limit(self) -> float:
        """Régime à partir duquel l'anti-rebond bougie coupe des étincelles."""
        return 60e6 / max(self.blanking_bougie_us, 1) / max(self.sparks_per_rev, 0.1)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> Config:
        known = {f.name: f.type for f in fields(cls)}
        values = {k: v for k, v in data.items() if k in known}
        for name in ("current_setup", "installation", "last_check", "health_baseline"):
            if not isinstance(values.get(name, {}), dict):
                del values[name]
        muted = values.get("muted_alerts", [])
        if not isinstance(muted, list):
            del values["muted_alerts"]
        else:
            values["muted_alerts"] = [str(key) for key in muted if isinstance(key, str)]
        return cls(**values)


def _windows_folder(csidl: int) -> Path | None:
    if os.name != "nt":
        return None
    buffer = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buffer) == 0:
        return Path(buffer.value)
    return None


def _demo_folder(name: str) -> Path:
    path = DEMO_DIR / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def desktop_dir() -> Path:
    """Le Bureau réel, y compris quand OneDrive le redirige."""
    if DEMO_DIR:
        return _demo_folder("bureau")
    return _windows_folder(0x0010) or Path.home() / "Desktop"


def documents_dir() -> Path:
    if DEMO_DIR:
        return _demo_folder("documents")
    return _windows_folder(0x0005) or Path.home() / "Documents"


def app_data_dir() -> Path:
    if DEMO_DIR:
        return _demo_folder("reglages")
    base = os.environ.get("APPDATA")
    path = Path(base) / "BancPuissance" if base else Path.home() / ".banc_puissance"
    path.mkdir(parents=True, exist_ok=True)
    return path


def library_dir() -> Path:
    path = documents_dir() / "BancPuissance" / "tirs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def config_path() -> Path:
    return app_data_dir() / "config.json"


def load_config() -> Config:
    path = config_path()
    if path.exists():
        try:
            return Config.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            pass
    return Config()


def save_config(cfg: Config) -> None:
    config_path().write_text(json.dumps(cfg.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
