"""Plan de montage : ce qui est réellement câblé sur le banc.

Le plan décrit le montage tel qu'il est (capteurs, résistances, alimentations, masses).
À partir de lui, ce module :
- calcule les tensions réellement vues par l'Arduino sur D2 et D3 ;
- signale les erreurs de montage (masses, niveaux logiques, alimentation, anti-rebond) ;
- analyse les impulsions reçues pour reconnaître les pannes typiques ;
- classe les causes probables d'une panne en fonction du plan.

Tout ici est sans interface, pour être testé seul.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, fields, replace

import numpy as np

from . import ardyno as shield_data
from .ardyno import pin_text
from .config import Config
from .engine_sensors import LAMBDA_SENSORS as _LAMBDA_SENSORS
from .engine_sensors import TEMP_SENSORS as _TEMP_SENSORS

# Entrées de l'ATmega328P alimenté en 5 V (fiche technique)
VCC = 5.0
INTERNAL_PULLUP_OHM = 35_000.0  # INPUT_PULLUP : 20 à 50 kΩ
VIH = 3.0  # niveau haut garanti : 0,6 × Vcc
VIL = 1.5  # niveau bas garanti : 0,3 × Vcc
V_ABS_MAX = 5.5
# Optocoupleur PC817 et transistor de commande
LED_VF = 1.2
VCE_SAT = 0.2
PC817_CTR_MIN = 0.5  # 50 % au pire, selon le classement du composant
PC817_LED_MAX_MA = 50.0


@dataclass(frozen=True)
class SensorModel:
    label: str
    kind: str  # "npn" (collecteur ouvert), "pnp" ou "contact"
    v_min: float
    v_max: float
    range_mm: float  # portée annoncée
    target: str  # ce qu'il détecte
    wires: str
    max_hz: float  # fréquence de commutation maximale annoncée
    note: str = ""


ROLLER_SENSORS: dict[str, SensorModel] = {
    "njk5002c": SensorModel("NJK-5002C (effet Hall, NPN)", "npn", 6, 36, 10, "un aimant",
                            "marron +V · bleu GND · noir signal", 1000,
                            "Certains NJK-5002C ont une résistance de rappel interne vers leur +V : mesurer le fil "
                            "noir à vide avant de le relier à l'UNO."),
    "lj12a3": SensorModel("LJ12A3-4-Z/BX (inductif, NPN)", "npn", 6, 36, 4, "une pièce en acier",
                          "marron +V · bleu GND · noir signal", 500,
                          "Il voit l'acier, pas les aimants : une tête de vis sur le flasque du rouleau suffit."),
    "lj18a3pnp": SensorModel("LJ18A3-8-Z/BY (inductif, PNP)", "pnp", 6, 36, 8, "une pièce en acier",
                             "marron +V · bleu GND · noir signal", 500,
                             "Sortie PNP : le fil noir monte à la tension d'alimentation quand il détecte."),
    "a3144": SensorModel("A3144 (puce Hall nue)", "npn", 4.5, 24, 5, "le pôle sud d'un aimant",
                         "patte 1 +V · patte 2 GND · patte 3 signal (face marquée vers soi)", 10000,
                         "Il ne réagit qu'à un pôle : retourner l'aimant s'il ne détecte rien."),
    "ils": SensorModel("ILS (interrupteur à lame souple)", "contact", 0, 200, 8, "un aimant",
                       "deux fils : signal et GND", 200,
                       "Le contact rebondit : garder au moins 1 ms d'anti-rebond."),
}

SPARK_PICKUPS = {
    "pince": "Pince sur le fil de bougie",
    "primaire": "Fil primaire de la bobine",
}
SPARK_SUPPLIES = {
    "uno": "5 V de l'UNO (partagé, n'isole rien)",
    "pile": "Pile 9 V + régulateur 78L05 (isolée)",
    "b0505s": "Convertisseur isolé B0505S (isolé)",
}
ROLLER_SUPPLIES = {
    "secteur": "Alimentation secteur 12 V",
    "batterie": "Batterie séparée",
    "moto": "Circuit électrique de la mobylette",
    "uno": "5 V de l'UNO",
}
PULLUP_TARGETS = {"vs": "vers le + du capteur", "5v": "vers le 5 V de l'UNO"}
CABLES = {
    "simple": "Fils simples",
    "torsade": "Paire torsadée",
    "blinde1": "Blindé, tresse à la masse côté UNO seulement",
    "blinde2": "Blindé, tresse reliée aux deux bouts",
}
ENGINES = {"2t": ("Deux-temps (1 étincelle par tour)", 1.0),
           "4t": ("Quatre-temps (1 étincelle tous les 2 tours)", 0.5),
           "4t_perdue": ("Quatre-temps à étincelle perdue (1 par tour)", 1.0)}
AIR_SENSORS = {"aucun": "Aucun", "module5v": "Module avec régulateur (accepte 5 V)",
               "module3v3": "Module 3,3 V seulement (sans régulateur)"}
AIR_VCC = {"3v3": "3,3 V de l'UNO", "5v": "5 V de l'UNO"}
TEMP_SENSORS = _TEMP_SENSORS
LAMBDA_SENSORS = _LAMBDA_SENSORS
SHIELDS = {"auto": "Détection automatique", "ardyno": "Carte ardyno", "aucun": "Câblage classique, sans carte"}
ARDYNO_INPUTS = {"cap": "Pince (bornier Cap Engine RPM)", "hall": "Capteur Hall (bornier Hall Engine RPM)"}


@dataclass
class Installation:
    """Le montage tel qu'il est câblé. Les valeurs de résistance sont en ohms, 0 = absente."""

    # Carte enfichée sur l'UNO. shield_seen : ce que le firmware a reconnu en dernier, utilisé en mode « auto »
    shield: str = "auto"
    shield_seen: bool = False
    ardyno_input: str = "cap"

    # Étage bougie
    spark_pickup: str = "pince"
    spark_pin: str = "D2"
    opto_used: bool = True
    opto_pinout_pdf: bool = False  # broches 3 et 4 câblées selon les numéros du schéma du PDF
    r1_ohm: float = 10_000.0
    r3_ohm: float = 1_000.0
    zener_v: float = 4.7
    r2_ohm: float = 330.0
    r4_ohm: float = 2_200.0
    spark_supply: str = "uno"
    spark_gnd_tied: bool = True  # masse de l'étage bougie reliée au GND de l'UNO

    # Étage rouleau
    roller_sensor: str = "njk5002c"
    roller_supply: str = "secteur"
    roller_supply_v: float = 12.0
    pullup_ohm: float = 1_000.0
    pullup_to: str = "vs"
    divider_top_ohm: float = 3_300.0
    divider_bottom_ohm: float = 2_200.0
    gap_mm: float = 3.0

    # Masses et parasites
    roller_gnd_tied: bool = True  # − de l'alimentation du capteur relié au GND de l'UNO
    star_ground: bool = True  # toutes les masses se rejoignent en un seul point
    roller_cable: str = "simple"
    cable_near_ht: bool = False
    uno_distance_cm: float = 50.0
    plug_resistive: bool = True
    pc_on_mains: bool = False
    usb_ferrite: bool = False

    # Moteur et banc (le nombre d'aimants et les étincelles par tour vivent dans la configuration)
    engine: str = "2t"
    idle_rpm: float = 1800.0
    engine_max_rpm: float = 10_000.0
    bench_max_kmh: float = 70.0

    # Capteur d'air facultatif
    air_sensor: str = "aucun"
    air_vcc: str = "3v3"

    # Capteurs moteur facultatifs (firmware 2.3) : température de culasse et sonde lambda large bande
    engine_temp_sensor: str = "aucun"
    lambda_sensor: str = "aucun"
    # Droite du contrôleur de sonde quand il n'est pas dans la liste : deux points tension -> AFR
    lambda_v_low: float = 0.0
    lambda_afr_low: float = 10.0
    lambda_v_high: float = 5.0
    lambda_afr_high: float = 20.0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict | None) -> Installation:
        if not isinstance(data, dict):
            return cls()
        default = cls()
        values = {}
        for f in fields(cls):
            if f.name not in data:
                continue
            value, reference = data[f.name], getattr(default, f.name)
            try:
                if isinstance(reference, bool):
                    values[f.name] = bool(value)
                elif isinstance(reference, float):
                    values[f.name] = float(value)
                else:
                    values[f.name] = str(value)
            except (TypeError, ValueError):
                continue
        inst = cls(**values)
        # Un choix inconnu (fichier ancien ou modifié à la main) revient à la valeur par défaut
        for name, choices in (("shield", SHIELDS), ("ardyno_input", ARDYNO_INPUTS), ("spark_pickup", SPARK_PICKUPS), ("spark_supply", SPARK_SUPPLIES),
                              ("roller_sensor", ROLLER_SENSORS), ("roller_supply", ROLLER_SUPPLIES),
                              ("pullup_to", PULLUP_TARGETS), ("roller_cable", CABLES), ("engine", ENGINES),
                              ("air_sensor", AIR_SENSORS), ("air_vcc", AIR_VCC),
                              ("engine_temp_sensor", TEMP_SENSORS), ("lambda_sensor", LAMBDA_SENSORS)):
            if getattr(inst, name) not in choices:
                setattr(inst, name, getattr(default, name))
        if inst.spark_pin not in ("D2", "D3"):
            inst.spark_pin = "D2"
        return inst

    @property
    def sensor(self) -> SensorModel:
        return ROLLER_SENSORS[self.roller_sensor]

    @property
    def sensor_voltage(self) -> float:
        return VCC if self.roller_supply == "uno" else self.roller_supply_v

    @property
    def spark_isolated(self) -> bool:
        return self.spark_supply != "uno"

    @property
    def ardyno(self) -> bool:
        """La carte ardyno est-elle en place, d'après le choix ou la détection ?"""
        return self.shield == "ardyno" or (self.shield == "auto" and self.shield_seen)

    def effective(self) -> Installation:
        """Le montage électrique réel : l'ardyno remplace l'étage bougie, le rappel et le pont diviseur."""
        if not self.ardyno:
            return self
        return replace(self, spark_pickup="pince", spark_pin="D2", spark_supply="uno", spark_gnd_tied=True,
                       opto_pinout_pdf=False, pullup_ohm=shield_data.PULLUP_OHM, pullup_to="5v",
                       divider_top_ohm=0.0, divider_bottom_ohm=0.0)


PRESETS: dict[str, tuple[str, dict]] = {
    "ardyno": ("Carte ardyno sur UNO R3 ou R4", {"shield": "ardyno"}),
    "conseille": ("Montage conseillé (schéma corrigé)", {}),
    "pdf": ("Schéma du cahier des charges, tel quel", {
        "spark_pin": "D3", "opto_pinout_pdf": True, "r4_ohm": 330.0, "r1_ohm": 100_000.0}),
    "isole": ("Montage isolé, résistant aux parasites", {
        "spark_supply": "b0505s", "spark_gnd_tied": False, "roller_cable": "blinde1", "usb_ferrite": True}),
    "simple5v": ("Montage simple sans 12 V (A3144 et 4 aimants)", {
        "roller_sensor": "a3144", "roller_supply": "uno", "roller_supply_v": 5.0, "pullup_ohm": 10_000.0,
        "pullup_to": "5v", "divider_top_ohm": 0.0, "divider_bottom_ohm": 0.0, "gap_mm": 2.0}),
}
PRESET_MAGNETS = {"simple5v": 4}


def preset(key: str) -> Installation:
    return Installation(**PRESETS[key][1])


# --- Calculs électriques --------------------------------------------------------


def ohms_text(value: float) -> str:
    if value <= 0:
        return "absente"
    if value >= 1_000_000:
        return f"{value / 1e6:g} MΩ".replace(".", ",")
    if value >= 1000:
        return f"{value / 1000:g} kΩ".replace(".", ",")
    return f"{value:g} Ω".replace(".", ",")


def volts(value: float) -> str:
    return f"{value:.1f} V".replace(".", ",")


def _g(ohms: float) -> float:
    return 1.0 / ohms if ohms > 0 else 0.0


def d3_voltage(inst: Installation, sensor_active: bool) -> float:
    """Tension sur D3, capteur actif ou au repos, résistance de rappel interne comprise.

    Nœud S : sortie du capteur, rappelée vers le + par la résistance de rappel.
    Nœud D : la broche D3, reliée à S par la résistance haute du pont, à la masse par la basse.
    """
    inst = inst.effective()
    vs = inst.sensor_voltage
    v_pu = vs if inst.pullup_to == "vs" else VCC
    g_pu, g_t, g_b, g_int = _g(inst.pullup_ohm), _g(inst.divider_top_ohm), _g(inst.divider_bottom_ohm), \
        _g(INTERNAL_PULLUP_OHM)
    kind = inst.sensor.kind
    g_pu_eff = g_pu
    driven: float | None = None  # tension imposée par le capteur, None s'il laisse sa sortie libre
    if sensor_active:
        driven = max(vs - 1.0, 0.0) if kind == "pnp" else (VCE_SAT if kind == "npn" else 0.0)

    if inst.divider_top_ohm <= 0:  # sortie reliée directement à D3
        if driven is not None:
            return driven
        return (g_pu_eff * v_pu + g_int * VCC) / (g_pu_eff + g_b + g_int)
    if driven is not None:
        return (g_t * driven + g_int * VCC) / (g_t + g_b + g_int)
    if g_pu_eff + g_t == 0:
        return VCC
    a = g_pu_eff * v_pu / (g_pu_eff + g_t)
    b = g_t / (g_pu_eff + g_t)
    return (g_t * a + VCC * g_int) / (g_t * (1.0 - b) + g_b + g_int)


def d3_levels(inst: Installation) -> tuple[float, float]:
    """(niveau au repos, niveau quand le capteur détecte). L'interruption se déclenche sur le front descendant."""
    rest = d3_voltage(inst, False)
    active = d3_voltage(inst, True)
    return rest, active


def led_current_ma(inst: Installation) -> float:
    if inst.r2_ohm <= 0:
        return float("inf")
    return max(VCC - LED_VF - VCE_SAT, 0.0) / inst.r2_ohm * 1000.0


def d2_low_voltage(inst: Installation, ctr: float = PC817_CTR_MIN) -> float:
    """Niveau bas obtenu sur D2 quand le PC817 conduit, au gain donné."""
    available = led_current_ma(inst) * ctr / 1000.0
    g_pull = _g(inst.r4_ohm) + _g(INTERNAL_PULLUP_OHM)
    needed = (VCC - VCE_SAT) * g_pull
    if available >= needed:
        return VCE_SAT
    return VCC - available / g_pull


def recommended_blanking_b(inst: Installation, cfg: Config) -> int:
    """Anti-rebond bougie : 60 % de la période d'étincelle au régime maximal, borné à [500, 6000] µs."""
    period = 60e6 / max(inst.engine_max_rpm * 1.15 * cfg.sparks_per_rev, 1.0)
    return int(min(max(round(period * 0.6, -2), 500), 6000))


def recommended_blanking_r(inst: Installation, cfg: Config) -> int:
    """Anti-rebond rouleau : la moitié de la période d'impulsion à la vitesse maximale du banc."""
    v = max(inst.bench_max_kmh * 1.15, 5.0) / 3.6
    rate = v / (math.pi * cfg.roller_diameter_mm / 1000.0) * max(cfg.pulses_per_rev, 1)
    floor = 1500 if inst.sensor.kind == "contact" else 300
    return int(min(max(round(0.5e6 / rate, -2), floor), 20000))


def max_roller_hz(inst: Installation, cfg: Config) -> float:
    v = inst.bench_max_kmh / 3.6
    return v / (math.pi * cfg.roller_diameter_mm / 1000.0) * max(cfg.pulses_per_rev, 1)


def expected_values(inst: Installation, cfg: Config) -> dict:
    """Valeurs du montage, pour les textes de l'assistant (« vous devez lire environ 4,1 V »)."""
    rest, active = d3_levels(inst)
    idle_hz = inst.idle_rpm * cfg.sparks_per_rev / 60.0
    inst = inst.effective()
    return {
        "d3_rest": volts(rest), "d3_active": volts(active),
        "d2_rest": volts(0.0 if inst.ardyno else VCC),
        "d2_low": volts(0.0 if inst.ardyno else d2_low_voltage(inst)),
        "led_ma": f"{led_current_ma(inst):.0f} mA",
        "sensor": inst.sensor.label, "sensor_v": volts(inst.sensor_voltage),
        "sensor_min": f"{inst.sensor.v_min:g} V", "sensor_range": f"{inst.sensor.range_mm:g} mm",
        "sensor_target": inst.sensor.target, "sensor_wires": inst.sensor.wires,
        "gap": f"{inst.gap_mm:g} mm".replace(".", ","),
        "magnets": str(cfg.pulses_per_rev), "five_turns": str(5 * cfg.pulses_per_rev),
        "r1": ohms_text(inst.r1_ohm), "r2": ohms_text(inst.r2_ohm), "r3": ohms_text(inst.r3_ohm),
        "r4": ohms_text(inst.r4_ohm), "pullup": ohms_text(inst.pullup_ohm),
        "div_top": ohms_text(inst.divider_top_ohm), "div_bottom": ohms_text(inst.divider_bottom_ohm),
        "idle_rpm": f"{inst.idle_rpm:.0f}", "idle_hz": f"{idle_hz:.0f}",
        "spark_supply": SPARK_SUPPLIES[inst.spark_supply], "roller_supply": ROLLER_SUPPLIES[inst.roller_supply],
        "blank_b": str(cfg.blanking_bougie_us), "blank_r": str(cfg.blanking_rouleau_us),
        "rec_blank_b": str(recommended_blanking_b(inst, cfg)), "rec_blank_r": str(recommended_blanking_r(inst, cfg)),
        "speed_limit": f"{cfg.speed_limit_kmh():.0f}", "rpm_limit": f"{cfg.rpm_limit():.0f}",
        "spr": f"{cfg.sparks_per_rev:g}".replace(".", ","),
        "diameter": f"{cfg.roller_diameter_mm:g} mm".replace(".", ","),
    }


# --- Contrôle du plan -----------------------------------------------------------


@dataclass
class Finding:
    level: str  # "error", "warn", "info" ou "ok"
    title: str
    detail: str = ""
    anchor: str = ""  # composant du schéma concerné
    fix: str = ""  # correction que le logiciel sait appliquer seul
    fix_label: str = ""
    topic: str = ""  # "bougie", "rouleau", "masses", "parasites", "reglages", "air"


LEVEL_ORDER = {"error": 0, "warn": 1, "info": 2, "ok": 3}


def _spark_checks(inst: Installation, out: list[Finding]) -> None:
    add = out.append
    if inst.spark_pin == "D3":
        add(Finding("error", "Signal bougie sur la pin 3 : il doit arriver sur D2",
                    "Le schéma page 3 du PDF l'envoie sur la pin 3, le texte page 4 et le firmware sur D2. "
                    "Échanger les deux fils de signal : bougie sur D2, rouleau sur D3.", "d2", topic="bougie"))
    if inst.opto_used and inst.opto_pinout_pdf:
        add(Finding("error", "PC817 : broches 3 et 4 inversées",
                    "Sur un PC817 réel, la broche 4 est le collecteur (vers D2 et R4) et la 3 l'émetteur (vers la "
                    "masse). Câblé selon les numéros du schéma, le signal est faible ou absent.", "opto",
                    topic="bougie"))
    led = led_current_ma(inst)
    if inst.opto_used:
        if inst.r2_ohm <= 0 or led > PC817_LED_MAX_MA:
            add(Finding("error", f"R2 = {ohms_text(inst.r2_ohm)} : la LED du PC817 va griller",
                        f"Elle recevrait {led:.0f} mA pour 50 mA au maximum. Prendre 330 Ω (11 mA).", "r2",
                        topic="bougie"))
        elif led < 3.0:
            add(Finding("warn", f"R2 = {ohms_text(inst.r2_ohm)} : LED du PC817 trop peu alimentée",
                        f"{led:.1f} mA seulement : la sortie risque de ne pas basculer. Prendre 330 à 680 Ω."
                        .replace(".", ","), "r2", topic="bougie"))
        worst = d2_low_voltage(inst, PC817_CTR_MIN)
        typical = d2_low_voltage(inst, 1.0)
        if typical > VIL:
            add(Finding("error", f"R4 = {ohms_text(inst.r4_ohm)} : D2 ne descend jamais assez bas",
                        f"Même avec un bon PC817, D2 ne descendrait qu'à {volts(typical)}, au-dessus du seuil de "
                        f"{volts(VIL)} : aucune étincelle comptée. Prendre R4 = 2,2 kΩ.", "r4", topic="bougie"))
        elif worst > VIL:
            add(Finding("warn", f"R4 = {ohms_text(inst.r4_ohm)} : trop faible pour un PC817 de gain minimal",
                        f"Avec {led:.0f} mA dans la LED et un gain de 50 %, D2 ne descend qu'à {volts(worst)} "
                        f"(seuil {volts(VIL)}). Prendre R4 = 2,2 kΩ.", "r4", topic="bougie"))
        if inst.r4_ohm <= 0:
            add(Finding("info", "R4 absente : seule la résistance interne de l'UNO rappelle D2",
                        "Ça fonctionne, mais 35 kΩ captent plus facilement les parasites. 2,2 kΩ vers le 5 V de "
                        "l'UNO rendent le signal plus net.", "r4", topic="parasites"))
        elif inst.r4_ohm > 22_000:
            add(Finding("warn", f"R4 = {ohms_text(inst.r4_ohm)} : signal lent et sensible aux parasites",
                        "Prendre 2,2 kΩ.", "r4", topic="parasites"))
    else:
        add(Finding("warn", "Sans optocoupleur, l'allumage est relié directement à l'UNO",
                    "Les surtensions de la pince peuvent redémarrer ou abîmer l'UNO. Le PC817 coûte quelques "
                    "centimes : il est fortement conseillé.", "opto", topic="parasites"))

    if inst.spark_pickup == "primaire":
        if inst.r1_ohm < 47_000:
            add(Finding("error", f"R1 = {ohms_text(inst.r1_ohm)} : trop faible sur le fil primaire",
                        "Le primaire de bobine monte à plusieurs centaines de volts. Prendre au moins 47 kΩ, "
                        "en 1/2 W.", "r1", topic="bougie"))
        if inst.zener_v <= 0:
            add(Finding("error", "Zener absente sur le fil primaire",
                        "Sans elle, les pointes de tension détruisent le 2N2222. Ajouter une Zener de 4,7 V.",
                        "zener", topic="bougie"))
        if not inst.spark_isolated:
            add(Finding("warn", "Fil primaire relié à l'étage bougie, alimenté par l'UNO",
                        "La masse moteur et celle de l'UNO se rejoignent : alimenter l'étage bougie par une pile ou "
                        "un B0505S.", "iso_supply", topic="masses"))
    else:
        if inst.r1_ohm < 4_700:
            add(Finding("warn", f"R1 = {ohms_text(inst.r1_ohm)} : faible pour une pince",
                        "Le transistor capte alors aussi les parasites. Commencer à 10 kΩ.", "r1", topic="bougie"))
        elif inst.r1_ohm > 220_000:
            add(Finding("warn", f"R1 = {ohms_text(inst.r1_ohm)} : signal de pince trop affaibli",
                        "Le transistor risque de ne jamais conduire. Commencer à 10 kΩ, monter à 100 kΩ seulement "
                        "si des étincelles sont comptées en double.", "r1", topic="bougie"))
        elif inst.r1_ohm > 47_000:
            add(Finding("info", f"R1 = {ohms_text(inst.r1_ohm)} : réglage peu sensible",
                        "Le schéma indique 100 kΩ, le texte 10 kΩ. Si le régime reste à zéro moteur tournant, "
                        "descendre à 10 kΩ.", "r1", topic="bougie"))
        if inst.zener_v <= 0:
            add(Finding("warn", "Zener absente",
                        "Elle limite les pointes de la pince. Sans elle, le 2N2222 peut claquer.", "zener",
                        topic="bougie"))
    if inst.zener_v > 6.2:
        add(Finding("warn", f"Zener de {volts(inst.zener_v)} : trop haute",
                    "Elle ne protège plus la base du transistor. Prendre 4,7 V.", "zener", topic="bougie"))
    if inst.r3_ohm <= 0:
        add(Finding("warn", "R3 absente : la base du 2N2222 n'est pas protégée",
                    "Prendre 1 kΩ.", "r3", topic="bougie"))
    elif inst.r3_ohm > 10_000:
        add(Finding("warn", f"R3 = {ohms_text(inst.r3_ohm)} : courant de base trop faible",
                    "Le transistor ne conduit pas franchement. Prendre 1 kΩ.", "r3", topic="bougie"))


def _roller_checks(inst: Installation, cfg: Config, out: list[Finding]) -> None:
    add = out.append
    sensor = inst.sensor
    vs = inst.sensor_voltage
    if sensor.kind != "contact":
        if vs < sensor.v_min:
            add(Finding("error", f"{sensor.label.split(' (')[0]} sous-alimenté : {volts(vs)}",
                        f"Il lui faut au moins {sensor.v_min:g} V. "
                        + ("L'USB de l'UNO ne suffit pas : prévoir une alimentation 12 V." if vs <= VCC else ""),
                        "supply12", topic="rouleau"))
        elif vs > sensor.v_max:
            add(Finding("error", f"{sensor.label.split(' (')[0]} suralimenté : {volts(vs)}",
                        f"{sensor.v_max:g} V au maximum.", "supply12", topic="rouleau"))
    if inst.roller_supply == "moto":
        add(Finding("warn", "Capteur alimenté par la mobylette",
                    "La masse de l'allumage et du régulateur arrive alors dans l'UNO, avec tous ses parasites. "
                    "Beaucoup de mobylettes n'ont d'ailleurs ni batterie ni 12 V stable. Préférer une "
                    "alimentation secteur ou une batterie séparée.", "supply12", topic="masses"))

    if sensor.kind == "pnp" and inst.pullup_ohm > 0:
        add(Finding("error", "Résistance de rappel vers le + avec un capteur PNP",
                    "Un PNP pousse le signal vers le +, il faut au contraire une résistance vers la masse "
                    "(la basse du pont suffit). Retirer la résistance de rappel.", "pullup", topic="rouleau"))
    if sensor.kind == "pnp" and inst.divider_bottom_ohm <= 0:
        add(Finding("error", "Capteur PNP sans résistance vers la masse",
                    "Au repos, sa sortie flotte : la résistance interne de l'UNO la maintient haute et aucun "
                    "front n'est vu. Ajouter un pont diviseur.", "divider", topic="rouleau"))

    rest, active = d3_levels(inst)
    high, low = (active, rest) if sensor.kind == "pnp" else (rest, active)
    if high > V_ABS_MAX:
        current = (high - V_ABS_MAX) / max(inst.divider_top_ohm + inst.pullup_ohm, 1.0) * 1000
        add(Finding("error", f"{volts(high)} sur D3 : plus que les 5 V de l'UNO",
                    f"La broche est forcée par ses diodes de protection (environ {current:.0f} mA). "
                    + ("Ajouter un pont diviseur (3,3 kΩ / 2,2 kΩ pour 12 V)." if inst.divider_top_ohm <= 0
                       else "Revoir le pont diviseur : la résistance basse est trop forte."),
                    "divider", topic="rouleau"))
    elif high > VCC + 0.05:
        add(Finding("warn", f"{volts(high)} sur D3 : un peu plus que 5 V",
                    "Réduire la résistance basse du pont pour rester sous 5 V.", "divider", topic="rouleau"))
    elif high < VIH:
        missing_pullup = sensor.kind != "pnp" and inst.pullup_ohm <= 0 and inst.divider_top_ohm > 0
        add(Finding("error", f"Niveau haut de {volts(high)} sur D3 : l'UNO lit toujours 0",
                    ("Sortie à collecteur ouvert sans résistance de rappel : rien ne la remonte à travers le pont. "
                     "Ajouter 1 kΩ vers le + du capteur." if missing_pullup else
                     f"Il faut au moins {volts(VIH)}. Revoir le pont diviseur : la résistance basse est trop "
                     "faible pour cette tension d'alimentation."),
                    "pullup" if missing_pullup else "divider", topic="rouleau"))
    elif high < VIH + 0.4:
        add(Finding("warn", f"Niveau haut de {volts(high)} sur D3 : marge faible",
                    f"Le seuil garanti est {volts(VIH)} : le moindre parasite ou une alimentation un peu basse "
                    "fera perdre des impulsions.", "divider", topic="rouleau"))
    if low > VIL:
        add(Finding("error", f"Niveau bas de {volts(low)} sur D3 : l'UNO lit toujours 1",
                    f"Il faut descendre sous {volts(VIL)}. Résistance basse du pont absente ou capteur PNP "
                    "mal câblé.", "divider", topic="rouleau"))
    if sensor.kind == "npn" and inst.pullup_ohm > 0 and inst.pullup_to == "vs":
        power = vs ** 2 / inst.pullup_ohm
        if power > 0.25:
            add(Finding("warn", f"Résistance de rappel de {ohms_text(inst.pullup_ohm)} : {power:.2f} W dissipés"
                        .replace(".", ","),
                        "Elle chauffe : prendre 1 kΩ ou une résistance de 1/2 W.", "pullup", topic="rouleau"))
    if sensor.kind == "npn" and inst.pullup_ohm <= 0 and inst.divider_top_ohm <= 0:
        add(Finding("info", "Pas de résistance de rappel : celle de l'UNO (35 kΩ) fait le travail",
                    "Ça fonctionne avec une sortie NPN, mais le signal capte davantage les parasites. Ajouter "
                    "4,7 kΩ vers le 5 V de l'UNO.", "pullup", topic="parasites"))

    if inst.gap_mm > sensor.range_mm:
        add(Finding("error", f"Capteur à {inst.gap_mm:g} mm : au-delà de sa portée ({sensor.range_mm:g} mm)"
                    .replace(".", ","),
                    f"Il ne verra pas {sensor.target}. Le rapprocher à 2 ou 3 mm.", "sensor", topic="rouleau"))
    elif inst.gap_mm > 0.7 * sensor.range_mm:
        add(Finding("warn", f"Capteur à {inst.gap_mm:g} mm : à la limite de sa portée".replace(".", ","),
                    "À haute vitesse ou avec un léger voile du rouleau, des passages seront manqués. "
                    "Viser 2 à 3 mm.", "sensor", topic="rouleau"))

    rate = max_roller_hz(inst, cfg)
    if rate > sensor.max_hz:
        add(Finding("error", f"Capteur trop lent : {rate:.0f} impulsions/s à {inst.bench_max_kmh:.0f} km/h",
                    f"Il commute au plus {sensor.max_hz:g} fois par seconde. Moins d'aimants ou un autre capteur.",
                    "sensor", topic="rouleau"))
    if cfg.pulses_per_rev == 1:
        add(Finding("info", "1 seul aimant : peu de points de mesure",
                    "Un tir ne donne que 40 à 80 points. Avec 4 aimants répartis, 4 fois plus, et le logiciel "
                    "calcule sur un tour complet : leur espacement n'a pas besoin d'être parfait.", "sensor",
                    topic="rouleau"))
    if sensor.kind == "contact" and cfg.blanking_rouleau_us < 1000:
        add(Finding("warn", "ILS avec moins de 1 ms d'anti-rebond",
                    "Chaque passage d'aimant sera compté plusieurs fois.", "sensor", "blanking_r",
                    "Appliquer l'anti-rebond conseillé", topic="reglages"))


def _ground_checks(inst: Installation, out: list[Finding]) -> None:
    add = out.append
    if not inst.roller_gnd_tied and inst.roller_supply != "uno":
        add(Finding("error", "Masse du capteur rouleau non reliée au GND de l'UNO",
                    "Sans masse commune, la tension du signal n'a pas de référence : rien ou des impulsions "
                    "fantômes. Relier le − de l'alimentation du capteur (fil bleu) au GND de l'UNO.", "gnd_roller",
                    topic="masses"))
    if inst.spark_isolated and inst.spark_gnd_tied:
        add(Finding("error", "Masse de l'étage bougie reliée à celle de l'UNO, malgré l'alimentation isolée",
                    "Le fil de masse court-circuite l'isolation : l'optocoupleur ne protège plus rien. Ne relier à "
                    "l'UNO que le côté sortie du PC817 (broches 3 et 4).", "gnd_spark", topic="masses"))
    if not inst.spark_isolated and not inst.spark_gnd_tied:
        add(Finding("error", "Étage bougie sans masse",
                    "Il est alimenté par l'UNO : sa masse (émetteur du 2N2222, Zener) doit aller au GND de l'UNO.",
                    "gnd_spark", topic="masses"))
    if not inst.spark_isolated:
        add(Finding("warn", "L'optocoupleur n'isole rien dans ce montage",
                    "Ses deux côtés partagent le 5 V et la masse de l'UNO. Si l'UNO redémarre ou se déconnecte "
                    "moteur tournant, alimenter l'étage bougie séparément : pile 9 V + 78L05, ou B0505S.",
                    "iso_supply", topic="parasites"))
    if not inst.star_ground:
        add(Finding("warn", "Masses reliées en chaîne ou en boucle",
                    "Le courant de l'une passe dans le fil de l'autre et décale les niveaux. Ramener chaque masse "
                    "par son propre fil jusqu'au GND de l'UNO (montage en étoile).", "gnd_star", topic="masses"))
    if inst.roller_cable == "blinde2":
        add(Finding("warn", "Tresse du câble blindé reliée aux deux bouts",
                    "Elle forme une boucle de masse qui capte les parasites au lieu de les arrêter. Ne la relier "
                    "qu'au GND de l'UNO.", "gnd_roller", topic="masses"))
    if inst.pc_on_mains:
        add(Finding("info", "PC branché sur le secteur",
                    "Le chargeur relie la masse USB à la terre : boucle de masse possible avec l'alimentation 12 V. "
                    "En cas de redémarrages ou de lignes perdues, essayer le PC sur batterie.", "usb",
                    topic="masses"))


def _noise_checks(inst: Installation, out: list[Finding]) -> None:
    add = out.append
    if inst.cable_near_ht and inst.roller_cable in ("simple", "torsade"):
        add(Finding("warn", "Câble du capteur rouleau près du fil de bougie",
                    "Chaque étincelle peut y induire une fausse impulsion. L'éloigner d'au moins 20 cm ou prendre "
                    "un câble blindé (tresse côté UNO).", "sensor", topic="parasites"))
    if not inst.plug_resistive:
        add(Finding("warn", "Bougie sans résistance et sans antiparasite",
                    "Elle rayonne beaucoup plus. Une bougie « R » ou un antiparasite de 5 kΩ réduit fortement "
                    "les redémarrages et les fausses impulsions.", "pickup", topic="parasites"))
    if inst.uno_distance_cm < 30:
        add(Finding("warn", f"UNO à {inst.uno_distance_cm:.0f} cm de l'allumage",
                    "Le placer à au moins 50 cm de la bougie et de la bobine.", "uno", topic="parasites"))
    if not inst.usb_ferrite and (not inst.spark_isolated or inst.pc_on_mains):
        add(Finding("info", "Pas de ferrite sur le câble USB",
                    "Une ferrite clipsable près de l'UNO est une protection simple contre les déconnexions.", "usb",
                    topic="parasites"))


def _settings_checks(inst: Installation, cfg: Config, out: list[Finding]) -> None:
    add = out.append
    _, sparks = ENGINES[inst.engine]
    if abs(cfg.sparks_per_rev - sparks) > 1e-6:
        add(Finding("warn", f"Réglage « {cfg.sparks_per_rev:g} étincelle(s) par tour » différent du moteur choisi"
                    .replace(".", ","),
                    f"{ENGINES[inst.engine][0]} : le régime affiché serait faux.", "pickup", "sparks",
                    f"Passer à {sparks:g} étincelle par tour".replace(".", ","), topic="reglages"))
    speed_limit = cfg.speed_limit_kmh()
    if speed_limit < inst.bench_max_kmh:
        add(Finding("error", f"L'anti-rebond rouleau coupe les impulsions au-delà de {speed_limit:.0f} km/h",
                    f"Avec {cfg.pulses_per_rev} aimant(s) et {cfg.blanking_rouleau_us} µs, la vitesse plafonne "
                    f"sous les {inst.bench_max_kmh:.0f} km/h prévus. Conseillé : "
                    f"{recommended_blanking_r(inst, cfg)} µs.", "d3", "blanking_r",
                    "Appliquer l'anti-rebond conseillé", topic="reglages"))
    rpm_limit = cfg.rpm_limit()
    if rpm_limit < inst.engine_max_rpm * 1.1:
        add(Finding("error", f"L'anti-rebond bougie coupe les étincelles au-delà de {rpm_limit:.0f} tr/min",
                    f"Le moteur doit monter à {inst.engine_max_rpm:.0f} tr/min. Conseillé : "
                    f"{recommended_blanking_b(inst, cfg)} µs.", "d2", "blanking_b",
                    "Appliquer l'anti-rebond conseillé", topic="reglages"))
    if inst.sensor.kind == "contact" and recommended_blanking_r(inst, cfg) > 0.6e6 / max(max_roller_hz(inst, cfg), 1):
        add(Finding("warn", "ILS trop lent pour cette vitesse",
                    "Le rebond du contact demande plus d'anti-rebond que la vitesse n'en permet. Moins d'aimants "
                    "ou un capteur à effet Hall.", "sensor", topic="rouleau"))


def _air_checks(inst: Installation, out: list[Finding]) -> None:
    if inst.air_sensor == "module3v3" and inst.air_vcc == "5v":
        out.append(Finding("error", "Capteur d'air 3,3 V branché sur le 5 V",
                           "Un module sans régulateur ne supporte pas 5 V. Le brancher sur la broche 3,3 V de l'UNO.",
                           "air", topic="air"))


def _engine_sensor_checks(inst: Installation, out: list[Finding]) -> None:
    if inst.engine_temp_sensor == "max6675":
        out.append(Finding("info", "Thermocouple : module MAX6675 sur D8, D9 et D10",
                           "VCC au 5 V, GND au GND de l'UNO, CS sur D8, SCK (CLK) sur D9, SO (DO) sur D10. Le "
                           "thermocouple K se serre sous la bougie (rondelle) ; son câble s'éloigne du fil de bougie.",
                           "temperature", topic="moteur"))
    if inst.lambda_sensor == "aucun":
        return
    if inst.lambda_sensor == "autre":
        if inst.lambda_v_high <= inst.lambda_v_low:
            out.append(Finding("error", "Droite de la sonde lambda impossible",
                               "La tension haute doit dépasser la tension basse : reprenez les deux points de la "
                               "notice du contrôleur (tension et AFR correspondant).", "lambda", topic="moteur"))
            return
        if inst.lambda_v_high > 5.0 or inst.lambda_v_low < 0.0:
            out.append(Finding("warn", "Tension de sonde hors de 0-5 V",
                               "A0 ne mesure que de 0 à 5 V, et une tension au-delà de 5,5 V abîme l'UNO. "
                               "Paramétrez la sortie du contrôleur en 0-5 V.", "lambda", topic="moteur"))
    out.append(Finding("info", "Sonde lambda : sortie du contrôleur sur A0",
                       "Sortie analogique du contrôleur sur A0, et sa masse signal (pas la masse de chauffe de la "
                       "sonde) au GND de l'UNO : sinon l'AFR lu est décalé. La correspondance tension - AFR est à "
                       "vérifier dans la notice du contrôleur.", "lambda", topic="moteur"))


# Composants du montage classique que l'ardyno remplace
_REPLACED_BY_ARDYNO = {"pullup", "divider", "iso_supply", "gnd_spark", "opto", "r1", "r2", "r3", "r4", "zener",
                       "transistor"}


def _ardyno_plan(inst: Installation, cfg: Config) -> list[Finding]:
    plan = inst.effective()
    out: list[Finding] = []
    _roller_checks(plan, cfg, out)
    _ground_checks(plan, out)
    _noise_checks(plan, out)
    _settings_checks(plan, cfg, out)
    out = [f for f in out if f.anchor not in _REPLACED_BY_ARDYNO]
    sensor = plan.sensor
    if sensor.kind == "pnp":
        out.append(Finding("error", "Capteur PNP : incompatible avec l'ardyno",
                           "La borne S est rappelée au 5 V par la carte : il faut une sortie NPN, qui la tire à la "
                           "masse. Un PNP y enverrait sa tension d'alimentation.", "sensor", topic="rouleau"))
    elif sensor.kind == "npn" and plan.sensor_voltage > VCC:
        out.append(Finding("warn", f"Capteur alimenté en {f'{plan.sensor_voltage:g}'.replace('.', ',')} V à côté de l'ardyno",
                           "Ne reliez au bornier Roller RPM que le signal (S) et la masse (−), jamais ce + sur la "
                           "borne +, qui est le 5 V de l'UNO. Mesurez d'abord la sortie du capteur seule : certains "
                           "la rappellent à leur +V. Si le capteur est branché sur la borne +, choisissez « 5 V de "
                           "l'UNO » dans l'onglet Rouleau.", "supply12", topic="rouleau"))
    out.append(Finding("info", "Carte ardyno : rouleau sur D3, moteur sur D2",
                       "Bornier Roller RPM pour le capteur du rouleau, "
                       + ("Cap Engine RPM pour la pince du fil de bougie" if inst.ardyno_input == "cap" else
                          "Hall Engine RPM pour le capteur du moteur")
                       + ". La carte porte déjà les résistances et la mise en forme du signal : ni PC817, ni pont "
                         "diviseur à ajouter.", "uno", topic="reglages"))
    return out


def check_plan(inst: Installation, cfg: Config) -> list[Finding]:
    """Tous les problèmes visibles sur le plan, les plus graves d'abord."""
    if inst.ardyno:
        out = _ardyno_plan(inst, cfg)
        for finding in out:
            finding.title, finding.detail = pin_text(finding.title, True), pin_text(finding.detail, True)
        _air_checks(inst, out)
        _engine_sensor_checks(inst, out)
        out.sort(key=lambda f: LEVEL_ORDER[f.level])
        return out
    out: list[Finding] = []
    _spark_checks(inst, out)
    _roller_checks(inst, cfg, out)
    _ground_checks(inst, out)
    _noise_checks(inst, out)
    _settings_checks(inst, cfg, out)
    _air_checks(inst, out)
    _engine_sensor_checks(inst, out)
    out.sort(key=lambda f: LEVEL_ORDER[f.level])
    return out


def apply_fix(key: str, inst: Installation, cfg: Config) -> str:
    """Applique une correction de réglage proposée par check_plan. Renvoie le message à afficher."""
    if key == "blanking_r":
        cfg.blanking_rouleau_us = recommended_blanking_r(inst, cfg)
        return f"Anti-rebond rouleau réglé à {cfg.blanking_rouleau_us} µs"
    if key == "blanking_b":
        cfg.blanking_bougie_us = recommended_blanking_b(inst, cfg)
        return f"Anti-rebond bougie réglé à {cfg.blanking_bougie_us} µs"
    if key == "sparks":
        cfg.sparks_per_rev = ENGINES[inst.engine][1]
        return f"Réglé à {cfg.sparks_per_rev:g} étincelle par tour".replace(".", ",")
    raise KeyError(key)


def ground_plan(inst: Installation) -> list[tuple[str, list[str]]]:
    """Quelles masses relier ensemble, en clair : [(nom du point de masse, [ce qui doit y arriver])]."""
    if inst.ardyno:
        members = ["GND de l'UNO, relié par l'ardyno aux bornes − de ses borniers",
                   f"GND du capteur du rouleau ({inst.sensor.wires.split('·')[1].strip()}) sur la borne − de Roller RPM"
                   if "·" in inst.sensor.wires else "fil de masse du capteur sur la borne − de Roller RPM"]
        if inst.roller_supply != "uno":
            members.append("− de l'alimentation du capteur, sur cette même borne −")
        members.append("masse du moteur sur la borne − de Cap Engine RPM" if inst.ardyno_input == "cap" else
                       "GND du capteur du moteur sur la borne − de Hall Engine RPM")
        if inst.roller_cable == "blinde1":
            members.append("tresse du câble blindé (de ce côté seulement)")
        if inst.air_sensor != "aucun":
            members.append("GND du capteur d'air")
        return [("Masse de l'UNO et de l'ardyno", members)]
    main = ["GND de l'UNO (point central)"]
    uno_side = ["émetteur du PC817 (broche 3)"] if inst.opto_used else []
    spark_side = ["émetteur du 2N2222", "anode de la Zener", "retour de la pince"]
    if inst.roller_supply == "uno":
        roller_side = [f"GND du capteur ({inst.sensor.wires.split('·')[1].strip()})"]
    else:
        supply = ROLLER_SUPPLIES[inst.roller_supply]
        roller_side = [f"− de l'alimentation du capteur ({supply[0].lower() + supply[1:]})",
                       f"GND du capteur ({inst.sensor.wires.split('·')[1].strip()})"
                       if "·" in inst.sensor.wires else "fil de masse du capteur"]
    if inst.divider_bottom_ohm > 0:
        roller_side.append("résistance basse du pont diviseur")
    if inst.roller_cable == "blinde1":
        roller_side.append("tresse du câble blindé (de ce côté seulement)")
    if inst.air_sensor != "aucun":
        roller_side.append("GND du capteur d'air")
    groups = [("Masse de l'UNO", main + uno_side + roller_side)]
    if inst.spark_isolated:
        supply = "− de la pile et GND du 78L05" if inst.spark_supply == "pile" else "GND de sortie du B0505S"
        groups.append(("Masse isolée de l'étage bougie (ne pas relier à l'UNO)", [supply] + spark_side))
    else:
        groups[0][1].extend(spark_side)
    return groups


# --- Analyse des impulsions reçues ---------------------------------------------


@dataclass
class PeriodStats:
    count: int = 0
    rate_hz: float = 0.0
    median_ms: float = 0.0
    short_ratio: float = 0.0  # périodes anormalement courtes : impulsions en trop
    long_ratio: float = 0.0  # périodes anormalement longues : impulsions manquées
    cv: float = 0.0  # irrégularité relative, anomalies exclues


def period_stats(times_us: np.ndarray) -> PeriodStats:
    t = np.asarray(times_us, dtype=np.float64)
    if len(t) < 6:
        return PeriodStats(count=len(t))
    d = np.diff(t)
    d = d[d > 0]
    if len(d) < 5:
        return PeriodStats(count=len(t))
    # Médiane glissante sur 9 périodes : suit une accélération sans se laisser tromper par un défaut isolé
    pad = np.pad(d, 4, mode="edge")
    local = np.median(np.lib.stride_tricks.sliding_window_view(pad, 9), axis=1)
    short = d < 0.6 * local
    long = d > 1.6 * local
    normal = ~(short | long)
    ratio = d[normal] / local[normal] if normal.any() else np.array([1.0])
    span_s = (t[-1] - t[0]) / 1e6
    return PeriodStats(count=len(t), rate_hz=(len(t) - 1) / span_s if span_s > 0 else 0.0,
                       median_ms=float(np.median(d)) / 1000.0, short_ratio=float(short.mean()),
                       long_ratio=float(long.mean()), cv=float(np.std(ratio)))


def looks_like_mains(times_us: np.ndarray) -> float:
    """Fréquence du secteur (50 ou 100 Hz) si les impulsions en ont la régularité, sinon 0."""
    stats = period_stats(times_us)
    if stats.count < 40 or stats.cv > 0.03 or stats.median_ms <= 0:
        return 0.0
    freq = 1000.0 / stats.median_ms
    for mains in (50.0, 100.0, 60.0, 120.0):
        if abs(freq - mains) <= mains * 0.015:
            return mains
    return 0.0


def spark_coincidence(t_b: np.ndarray, t_r: np.ndarray, window_us: float = 150.0) -> float:
    """Part des impulsions rouleau tombées au même instant qu'une étincelle : la signature d'un parasite."""
    t_b = np.asarray(t_b, dtype=np.int64)
    t_r = np.asarray(t_r, dtype=np.int64)
    if len(t_b) < 5 or len(t_r) < 5:
        return 0.0
    index = np.clip(np.searchsorted(t_b, t_r), 1, len(t_b) - 1)
    nearest = np.minimum(np.abs(t_r - t_b[index - 1]), np.abs(t_b[index] - t_r))
    # Ce qui tomberait par hasard dans la fenêtre, à retrancher
    chance = min(2 * window_us * len(t_b) / max(t_b[-1] - t_b[0], 1), 1.0)
    observed = float(np.mean(nearest <= window_us))
    return max(0.0, (observed - chance) / max(1.0 - chance, 1e-6))


# --- Causes probables -----------------------------------------------------------


@dataclass
class Cause:
    text: str
    weight: float
    anchor: str = ""


def causes_for(problem: str, inst: Installation, cfg: Config) -> list[Cause]:
    """Les causes possibles d'une panne, les plus probables d'après le plan en premier."""
    if inst.ardyno:
        return _ardyno_causes(problem, inst, cfg)
    return _classic_causes(problem, inst, cfg)


def _ardyno_causes(problem: str, inst: Installation, cfg: Config) -> list[Cause]:
    if problem not in shield_data.CAUSES:
        causes = _classic_causes(problem, inst.effective(), cfg)
        return [Cause(pin_text(c.text, True), c.weight, c.anchor) for c in causes
                if c.anchor not in _REPLACED_BY_ARDYNO]
    ev = expected_values(inst, cfg)
    levels = {f.anchor: f.level for f in check_plan(inst, cfg) if f.level in ("error", "warn")}
    bonus = {"error": 6, "warn": 3}
    causes = [Cause(text.format(**ev), weight + bonus.get(levels.get(anchor, ""), 0), anchor)
              for text, weight, anchor in shield_data.CAUSES[problem]]
    return sorted(causes, key=lambda c: -c.weight)


def _classic_causes(problem: str, inst: Installation, cfg: Config) -> list[Cause]:
    findings = check_plan(inst, cfg)
    plan = {f.anchor for f in findings if f.level in ("error", "warn")}
    errors = {f.anchor for f in findings if f.level == "error"}
    sensor = inst.sensor
    ev = expected_values(inst, cfg)
    causes: list[Cause] = []

    def add(text: str, weight: float, anchor: str = "") -> None:
        if anchor in errors:
            weight += 6
        elif anchor in plan:
            weight += 3
        causes.append(Cause(text, weight, anchor))

    if problem == "no_spark":
        if inst.spark_pin == "D3":
            add("Le signal bougie arrive sur D3 au lieu de D2 : échanger les deux fils de signal.", 10, "d2")
        if inst.opto_used and inst.opto_pinout_pdf:
            add("Broches 3 et 4 du PC817 inversées (numéros du PDF) : 4 vers D2, 3 vers la masse.", 10, "opto")
        if inst.spark_supply == "pile":
            add("Pile 9 V vide, ou 78L05 mal orienté : mesurer 5 V entre sa sortie et sa masse.", 6, "iso_supply")
        elif inst.spark_supply == "b0505s":
            add("B0505S non alimenté ou à l'envers : mesurer 5 V en sortie.", 6, "iso_supply")
        add(f"La pince ne capte pas assez : la serrer sur le fil de bougie, faire 2 ou 3 tours de fil, ou baisser "
            f"R1 (actuellement {ev['r1']}).", 5 + (2 if inst.r1_ohm > 47_000 else 0), "r1")
        add(f"R4 trop faible pour le PC817 (actuellement {ev['r4']}) : prendre 2,2 kΩ.", 2, "r4")
        add(f"LED du PC817 pas assez alimentée : R2 = {ev['r2']}, soit {ev['led_ma']}.", 2, "r2")
        add("2N2222 monté à l'envers : sur le boîtier plat face à soi, émetteur à gauche, base au milieu.", 3,
            "transistor")
        if not inst.spark_isolated or inst.spark_gnd_tied:
            add("Masse de l'étage bougie mal reliée : émetteur du 2N2222 et Zener au même GND.", 2, "gnd_spark")
        add("Faux contact sur la plaque d'essai ou soudure sèche : appuyer sur chaque composant en regardant "
            "le compteur D2.", 2)
    elif problem == "spark_doubles":
        add(f"La pince capte trop : augmenter R1 (actuellement {ev['r1']}, essayer 47 puis 100 kΩ) ou faire un "
            "tour de fil en moins.", 6, "r1")
        add(f"Anti-rebond bougie trop court ({ev['blank_b']} µs) : {ev['rec_blank_b']} µs conseillés.", 5, "d2")
        if not inst.plug_resistive:
            add("Bougie sans résistance : les oscillations après l'étincelle comptent comme des étincelles.", 5,
                "pickup")
        if inst.engine == "4t_perdue" or inst.engine == "2t":
            add("Allumage à double étincelle ou étincelle perdue : vérifier le réglage d'étincelles par tour.", 2,
                "pickup")
        add("Fil de la pince trop près d'un autre câble d'allumage (bobine, masse moteur).", 2, "pickup")
    elif problem == "spark_missing":
        add(f"Pince à la limite de détection : la rapprocher, ajouter un tour de fil ou baisser R1 ({ev['r1']}).",
            6, "r1")
        add(f"R4 trop faible pour ce PC817 ({ev['r4']}) : le niveau bas n'est pas toujours atteint.", 3, "r4")
        add(f"Anti-rebond bougie trop long ({ev['blank_b']} µs) : il coupe les vraies étincelles au-delà de "
            f"{ev['rpm_limit']} tr/min.", 2, "d2")
        add("Vrais ratés d'allumage (bougie, carburation) : ils se voient aussi à l'oreille.", 2)
    elif problem == "no_roller":
        if inst.spark_pin == "D3":
            add("Fils D2 et D3 échangés : le rouleau doit arriver sur D3.", 10, "d3")
        if not inst.roller_gnd_tied and inst.roller_supply != "uno":
            add("Masse du capteur non reliée au GND de l'UNO.", 10, "gnd_roller")
        if inst.sensor_voltage < sensor.v_min and sensor.kind != "contact":
            add(f"Capteur sous-alimenté ({ev['sensor_v']} pour {ev['sensor_min']} minimum).", 10, "supply12")
        add(f"Capteur trop loin : {ev['gap']} pour une portée de {ev['sensor_range']}. Il doit voir "
            f"{ev['sensor_target']}.", 5 + (4 if inst.gap_mm > sensor.range_mm else 0), "sensor")
        if inst.roller_supply != "uno":
            add(f"Alimentation du capteur absente : mesurer {ev['sensor_v']} entre ses fils + et GND.", 4,
                "supply12")
        add(f"Niveaux sur D3 hors des seuils : au repos {ev['d3_rest']}, capteur actif {ev['d3_active']} (calcul).",
            3, "divider")
        if sensor.kind == "npn" and inst.pullup_ohm <= 0:
            add("Sortie NPN sans résistance de rappel vers le +.", 4, "pullup")
        if inst.roller_sensor == "a3144":
            add("Aimant présenté par le mauvais pôle : l'A3144 ne voit que le sud. Retourner l'aimant.", 4,
                "sensor")
        add(f"Fils du capteur intervertis : {ev['sensor_wires']}.", 3, "sensor")
    elif problem == "roller_missing":
        add(f"Capteur trop loin de {ev['sensor_target']} ({ev['gap']}, portée {ev['sensor_range']}) : viser 2 à 3 mm.",
            6 + (3 if inst.gap_mm > 0.7 * sensor.range_mm else 0), "sensor")
        add(f"Anti-rebond rouleau trop long ({ev['blank_r']} µs, plafond {ev['speed_limit']} km/h) : "
            f"{ev['rec_blank_r']} µs conseillés.", 4, "d3")
        add(f"Niveau haut trop juste sur D3 ({ev['d3_rest']} calculés, 3,0 V nécessaires).", 3, "divider")
        if cfg.pulses_per_rev > 1:
            add(f"Un des {cfg.pulses_per_rev} aimants plus enfoncé ou retourné que les autres.", 4, "sensor")
        add("Rouleau voilé ou support du capteur qui vibre.", 2, "sensor")
    elif problem == "roller_extra":
        if inst.cable_near_ht:
            add("Câble du capteur près du fil de bougie : chaque étincelle y induit une impulsion.", 7, "sensor")
        if inst.roller_cable in ("simple", "torsade"):
            add("Câble non blindé : prendre un câble blindé, tresse au GND de l'UNO seulement.", 4, "sensor")
        elif inst.roller_cable == "blinde2":
            add("Tresse reliée aux deux bouts : boucle de masse. La déconnecter côté capteur.", 6, "gnd_roller")
        if not inst.star_ground:
            add("Masses en chaîne : ramener chaque masse séparément au GND de l'UNO.", 5, "gnd_star")
        if not inst.plug_resistive:
            add("Bougie sans résistance : elle rayonne fortement.", 5, "pickup")
        if inst.roller_supply == "moto":
            add("Capteur alimenté par la mobylette : la masse moteur amène les parasites jusqu'à l'UNO.", 6,
                "supply12")
        if sensor.kind == "contact":
            add(f"Rebonds de l'ILS : anti-rebond rouleau d'au moins 1500 µs (actuellement {ev['blank_r']}).", 6,
                "sensor")
        if inst.pullup_ohm <= 0 and sensor.kind != "pnp":
            add("Rappel par la seule résistance interne de l'UNO : trop faible, ajouter 4,7 kΩ.", 4, "pullup")
        add("Deux pièces métalliques ou aimants vus par le capteur au lieu d'un.", 2, "sensor")
    elif problem == "noise_engine":
        add("Parasites d'allumage captés par le câble du capteur rouleau.", 5 + (3 if inst.cable_near_ht else 0),
            "sensor")
        if not inst.plug_resistive:
            add("Bougie sans résistance ni antiparasite.", 6, "pickup")
        if not inst.star_ground:
            add("Masses en chaîne ou en boucle.", 5, "gnd_star")
        if inst.roller_supply == "moto":
            add("Capteur alimenté par la mobylette.", 6, "supply12")
        if not inst.spark_isolated:
            add("Étage bougie non isolé : les parasites de la pince arrivent sur le 5 V de l'UNO.", 4, "iso_supply")
        add("UNO trop près de l'allumage : l'éloigner d'au moins 50 cm.", 2 + (3 if inst.uno_distance_cm < 30 else 0),
            "uno")
    elif problem == "resets":
        if not inst.spark_isolated:
            add("Étage bougie alimenté par l'UNO : alimenter séparément (pile 9 V + 78L05, ou B0505S).", 7,
                "iso_supply")
        elif inst.spark_gnd_tied:
            add("Masse de l'étage bougie reliée à l'UNO : elle court-circuite l'isolation.", 9, "gnd_spark")
        if not inst.plug_resistive:
            add("Bougie sans résistance : monter une bougie « R » ou un antiparasite.", 6, "pickup")
        if not inst.usb_ferrite:
            add("Ajouter une ferrite sur le câble USB, près de l'UNO.", 4, "usb")
        if inst.pc_on_mains:
            add("PC sur secteur : boucle de masse par la terre, essayer sur batterie.", 4, "usb")
        if inst.roller_supply == "moto":
            add("Capteur alimenté par la mobylette.", 5, "supply12")
        add("UNO trop près de l'allumage, ou câble USB qui longe le moteur.",
            2 + (3 if inst.uno_distance_cm < 30 else 0), "uno")
        add("Câble USB trop long ou de mauvaise qualité : en prendre un court et blindé.", 2, "usb")
    elif problem == "link_loss":
        add("Câble USB perturbé : le raccourcir, l'éloigner du moteur, ajouter une ferrite.", 5, "usb")
        if inst.pc_on_mains:
            add("PC sur secteur : essayer sur batterie.", 3, "usb")
        add("PC surchargé : fermer les autres logiciels pendant les tirs.", 2)
        add("Trop d'impulsions parasites : le tampon de l'UNO déborde (voir le compteur de pertes).", 2)
    elif problem == "mains_d2":
        add("Entrée D2 en l'air : fil débranché entre le PC817 et D2, ou R4 absente.", 6, "r4")
        if inst.spark_isolated and not inst.spark_gnd_tied:
            add("Côté sortie du PC817 (broche 3) non relié au GND de l'UNO.", 6, "gnd_spark")
        add("Alimentation secteur ou chargeur PC qui injecte du 50 Hz par la masse.", 3, "usb")
    elif problem == "mains_d3":
        if not inst.roller_gnd_tied and inst.roller_supply != "uno":
            add("Masse du capteur non reliée au GND de l'UNO : le signal flotte et capte le secteur.", 10,
                "gnd_roller")
        add("Fil de signal du capteur débranché : D3 est en l'air.", 6, "d3")
        if inst.roller_supply == "secteur":
            add("Alimentation 12 V à découpage qui fuit vers la masse : relier son − au GND de l'UNO.", 4,
                "supply12")
        if inst.pc_on_mains:
            add("PC sur secteur : essayer sur batterie.", 3, "usb")
    elif problem == "idle_double":
        add(f"Réglage d'étincelles par tour : {ev['spr']}. Un quatre-temps à 1 étincelle tous les 2 tours se règle "
            "à 0,5.", 5, "pickup")
        add("Chaque étincelle comptée deux fois : voir « étincelles en double ».", 5, "r1")
    elif problem == "idle_half":
        add(f"Réglage d'étincelles par tour : {ev['spr']}. Un deux-temps ou une étincelle perdue se règle à 1.",
            5, "pickup")
        add("Une étincelle sur deux manquée : pince trop loin ou R1 trop forte.", 5, "r1")
    elif problem == "d3_high":
        if inst.divider_top_ohm <= 0 or inst.divider_bottom_ohm <= 0:
            add("Pont diviseur incomplet : pour 12 V, 3,3 kΩ en série et 2,2 kΩ de D3 à la masse.", 9, "divider")
        add(f"Résistance basse du pont ({ev['div_bottom']}) débranchée ou coupée : la mesurer hors circuit.", 6,
            "divider")
        if inst.roller_sensor == "njk5002c":
            add("NJK-5002C avec résistance de rappel interne vers son +V : mesurer son fil noir seul, capteur "
                "alimenté et débranché du montage.", 6, "sensor")
        if sensor.kind == "pnp":
            add(f"Sortie PNP : elle monte à {ev['sensor_v']} quand le capteur détecte.", 6, "sensor")
        if inst.pullup_ohm > 0 and inst.pullup_to == "vs":
            add("Résistance de rappel reliée à D3 au lieu de la sortie du capteur, avant le pont.", 4, "pullup")
        add("Fil +V du capteur relié par erreur à D3.", 3, "sensor")
    elif problem == "d3_low":
        if sensor.kind == "npn" and inst.pullup_ohm <= 0 and inst.divider_top_ohm > 0:
            add("Sortie NPN sans résistance de rappel : rien ne remonte la tension à travers le pont.", 8, "pullup")
        add(f"Le capteur détecte en permanence : {ev['sensor_target']} arrêté juste devant, ou support métallique "
            "trop proche.", 6, "sensor")
        add("Capteur « normalement fermé » (NF) au lieu de « normalement ouvert » (NO) : sa sortie reste active "
            "au repos.", 5, "sensor")
        add(f"Résistance basse du pont trop faible ou court-circuit vers la masse (prévue : {ev['div_bottom']}).", 4,
            "divider")
        add("Capteur non alimenté : certains tirent alors leur sortie vers la masse.", 3, "supply12")
    elif problem == "d2_low":
        if inst.opto_used and inst.opto_pinout_pdf:
            add("Broches 3 et 4 du PC817 inversées (numéros du PDF) : 4 vers D2, 3 vers la masse.", 10, "opto")
        add("2N2222 qui conduit en permanence : collecteur et émetteur inversés, ou base reliée au + par erreur.", 5,
            "transistor")
        add("R2 court-circuitée ou LED du PC817 alimentée en permanence.", 3, "r2")
        add("Court-circuit entre D2 et GND sur la plaque d'essai.", 3, "d2")
    elif problem == "air_missing":
        add("SDA sur A4 et SCL sur A5 : vérifier qu'ils ne sont pas inversés.", 6, "air")
        add("Alimentation du capteur : 3,3 V pour un module nu, 5 V pour un module avec régulateur.", 4, "air")
        add("Adresse : seules 0x76 et 0x77 sont cherchées (broche SDO du module).", 3, "air")
        add("Module BMP180 ou BME680 : non pris en charge, il faut un BME280 ou un BMP280.", 3, "air")
    else:
        raise KeyError(problem)
    causes.sort(key=lambda c: -c.weight)
    return causes
