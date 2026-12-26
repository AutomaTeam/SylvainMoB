"""Arduino et mobylette virtuels : essayer le logiciel sans matériel.

Le simulateur produit exactement les lignes du firmware (B, R, S, #READY...), et
tout ce qu'il génère traverse la même chaîne que les vraies mesures. Les tirs
enregistrés ainsi sont marqués comme simulés.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

import numpy as np

from .air import (
    DATASHEET_ADC_P,
    DATASHEET_ADC_T,
    DATASHEET_EXAMPLE,
    encode_calibration,
    encode_reading,
)
from .engine_sensors import LAMBDA_LINES, encode_max6675, sum_from_volts

CLUTCH_RPM = 3200.0
IDLE_RPM = 1500.0
WHEEL_RADIUS_M = 0.30
CRANK_TO_WHEEL = 20.0
TRANSMISSION_EFF = 0.85
# Variateur : plage de rapports autour du rapport fixe, de la position courte à la longue
VARIATOR_SHORT = 1.6
VARIATOR_LONG = 0.65

_RPM_TABLE = [1000, 2000, 3000, 4000, 5000, 6000, 7000, 8000, 9000, 10000]
_TORQUE_TABLE = [1.0, 1.8, 2.5, 3.0, 3.2, 3.1, 2.7, 2.0, 1.1, 0.3]


def engine_torque(rpm: float, throttle: float) -> float:
    return float(np.interp(rpm, _RPM_TABLE, _TORQUE_TABLE)) * throttle


@dataclass
class SimFaults:
    missed_roller: float = 0.0  # probabilité de perdre une impulsion rouleau
    false_roller: float = 0.0  # probabilité d'une impulsion parasite par seconde
    misfire: float = 0.0  # probabilité d'une étincelle absente
    # Défauts de montage, pour essayer l'assistant de dépannage sans matériel
    double_spark: float = 0.0  # probabilité qu'une étincelle soit suivie d'un écho 0,4 à 3 ms plus tard
    spark_noise_roller: float = 0.0  # probabilité qu'une étincelle induise une fausse impulsion rouleau
    hum_b_hz: float = 0.0  # ronflement secteur sur D2 (entrée en l'air), 0 = aucun
    hum_r_hz: float = 0.0  # ronflement secteur sur D3
    resets_per_min: float = 0.0  # redémarrages de l'UNO, moteur tournant


@dataclass
class VirtualBench:
    """Modèle physique : moteur, embrayage centrifuge, transmission et rouleau."""

    inertia: float = 0.37
    radius_m: float = 0.10
    pulses_per_rev: int = 1
    sparks_per_rev: float = 1.0
    faults: SimFaults = field(default_factory=SimFaults)
    start_us: int = 1_000_000
    seed: int | None = None
    clutch_rpm: float = CLUTCH_RPM
    # Régime que le variateur cherche à tenir ; 0 pour une transmission à rapport fixe
    variator_rpm: float = 0.0

    def __post_init__(self) -> None:
        self.rng = random.Random(self.seed)
        self.throttle = 0.0
        self.omega = 0.0
        self.engine_rpm = IDLE_RPM
        self.time_us = float(self.start_us)
        self._roller_angle = 0.0
        self._crank_angle = 0.0
        self.power_w = 0.0
        self.alpha = 0.0
        self.running = True
        # Étalonnage : mobylette retirée, une masse déroule une ficelle autour de l'axe
        self.engine_connected = True
        self._drop: list[float] | None = None
        self._hand_turns = 0.0  # tours restants à faire tourner le rouleau à la main
        self._hand_omega = 0.0
        self._hum_phase = {"B": 0.0, "R": 0.0}

    def start_drop(self, mass_kg: float, radius_m: float, height_m: float = 1.5) -> None:
        self.engine_connected = False
        self.running = False
        self.throttle = 0.0
        self.omega = 0.0
        self.engine_rpm = 0.0
        self._drop = [mass_kg, radius_m, height_m]

    @property
    def dropping(self) -> bool:
        return self._drop is not None

    def reconnect_engine(self) -> None:
        self._drop = None
        self._hand_turns = 0.0
        self.engine_connected = True
        self.running = True
        self.engine_rpm = IDLE_RPM

    def stop_engine(self) -> None:
        """Moteur coupé, rouleau libre : il finit de ralentir."""
        self.engine_connected = False
        self.running = False
        self.throttle = 0.0
        self.engine_rpm = 0.0

    def hand_spin(self, turns: float, turns_per_s: float = 1.0) -> None:
        """Moteur coupé, quelqu'un fait tourner le rouleau à la main, à vitesse à peu près régulière."""
        self.stop_engine()
        self._drop = None
        self._hand_turns = turns
        self._hand_omega = 2.0 * math.pi * turns_per_s

    @property
    def hand_spinning(self) -> bool:
        return self._hand_turns > 0.0

    def _step_free(self, dt: float) -> list[tuple[str, int]]:
        """Rouleau seul : il tourne sous l'effet de la masse, puis ralentit en roue libre."""
        inertia, drive = self.inertia, 0.0
        if self._hand_turns > 0.0:
            self.omega = self._hand_omega
            self._hand_turns -= self.omega / (2.0 * math.pi) * dt
            if self._hand_turns <= 0.0:
                self._hand_turns = 0.0
                self.omega = 0.0
            self.time_us += dt * 1e6
            return self._roller_events(dt) + self._hum_events(dt)
        if self._drop is not None:
            mass, radius, _ = self._drop
            drive = mass * 9.81 * radius
            inertia += mass * radius ** 2
        loss = (0.25 + 0.002 * self.omega) if self.omega > 0.01 else 0.0
        self.alpha = (drive - loss) / inertia if (self.omega > 0.01 or drive > loss) else 0.0
        self.omega = max(self.omega + self.alpha * dt, 0.0)
        if self._drop is not None:
            self._drop[2] -= self.omega * self._drop[1] * dt
            if self._drop[2] <= 0.0:
                self._drop = None
        self.power_w = 0.0
        self.time_us += dt * 1e6
        return self._roller_events(dt) + self._hum_events(dt)

    def _hum_events(self, dt: float) -> list[tuple[str, int]]:
        """Une entrée en l'air recopie le 50 Hz du secteur : une impulsion par période, très régulière."""
        events: list[tuple[str, int]] = []
        for kind, hz in (("B", self.faults.hum_b_hz), ("R", self.faults.hum_r_hz)):
            if hz <= 0:
                continue
            self._hum_phase[kind] += hz * dt
            if self._hum_phase[kind] >= 1.0:
                self._hum_phase[kind] -= 1.0
                events.append((kind, self._emit_time(self._hum_phase[kind] / hz * 1e6)))
        return events

    def _roller_events(self, dt: float) -> list[tuple[str, int]]:
        events: list[tuple[str, int]] = []
        increment = self.omega / (2.0 * math.pi) * dt * self.pulses_per_rev
        self._roller_angle += increment
        while self._roller_angle >= 1.0:
            self._roller_angle -= 1.0
            if self.rng.random() >= self.faults.missed_roller:
                events.append(("R", self._emit_time(self._roller_angle / increment * dt * 1e6)))
        if self.faults.false_roller and self.rng.random() < self.faults.false_roller * dt:
            events.append(("R", self._emit_time()))
        return events

    def _ratio(self) -> float:
        """Tours de vilebrequin par tour de rouleau, embrayage collé.

        Le variateur reste court jusqu'au régime visé, le tient en s'allongeant,
        puis arrive en bout de course et laisse le régime remonter.
        """
        fixed = CRANK_TO_WHEEL * self.radius_m / WHEEL_RADIUS_M
        if not self.variator_rpm:
            return fixed
        wanted = self.variator_rpm * 2.0 * math.pi / 60.0 / max(self.omega, 1e-6)
        return min(max(wanted, fixed * VARIATOR_LONG), fixed * VARIATOR_SHORT)

    def _emit_time(self, before_us: float = 0.0) -> int:
        # micros() sur UNO : résolution 4 µs, plus la latence de l'interruption
        jitter = self.rng.uniform(0.0, 6.0)
        return (int(self.time_us - before_us + jitter) // 4 * 4) & 0xFFFFFFFF

    def step(self, dt: float) -> list[tuple[str, int]]:
        """Avance le modèle de dt secondes et renvoie les impulsions produites."""
        if not self.engine_connected:
            return self._step_free(dt)
        ratio = self._ratio()
        locked_rpm = self.omega * ratio * 60.0 / (2.0 * math.pi)
        stall_rpm = IDLE_RPM + (self.clutch_rpm + 1800.0 - IDLE_RPM) * self.throttle

        if locked_rpm >= stall_rpm:
            self.engine_rpm = locked_rpm
            drive = engine_torque(locked_rpm, self.throttle) * ratio * TRANSMISSION_EFF
        else:
            self.engine_rpm += (stall_rpm - self.engine_rpm) * min(dt / 0.25, 1.0)
            # Embrayage qui patine : couple transmis proportionnel à l'engagement
            engagement = max(0.0, (self.engine_rpm - self.clutch_rpm) / 1800.0)
            drive = engine_torque(self.engine_rpm, self.throttle) * ratio * TRANSMISSION_EFF * engagement

        loss = (0.25 + 0.002 * self.omega) if self.omega > 0.01 else 0.0
        self.alpha = (drive - loss) / self.inertia
        if self.omega <= 0.0 and self.alpha < 0.0:
            self.alpha = 0.0
        self.omega = max(self.omega + self.alpha * dt, 0.0)
        self.power_w = max(drive - loss, 0.0) * self.omega
        self.time_us += dt * 1e6

        # L'instant exact du passage est retrouvé à l'intérieur du pas de calcul
        events: list[tuple[str, int]] = []
        if self.running:
            increment = self.engine_rpm / 60.0 * dt * self.sparks_per_rev
            self._crank_angle += increment
            while self._crank_angle >= 1.0:
                self._crank_angle -= 1.0
                if self.rng.random() >= self.faults.misfire:
                    before = self._crank_angle / increment * dt * 1e6
                    stamp = self._emit_time(before)
                    events.append(("B", stamp))
                    if self.faults.double_spark and self.rng.random() < self.faults.double_spark:
                        echo = self.rng.uniform(400.0, 3000.0)
                        events.append(("B", (stamp + int(echo) // 4 * 4) & 0xFFFFFFFF))
                    if self.faults.spark_noise_roller and self.rng.random() < self.faults.spark_noise_roller:
                        events.append(("R", (stamp + self.rng.randrange(0, 60, 4)) & 0xFFFFFFFF))

        events.extend(self._roller_events(dt))
        events.extend(self._hum_events(dt))
        return events


class VirtualArduino:
    """Se comporte comme le port série de l'UNO : lignes en sortie, commandes en entrée."""

    def __init__(self, bench: VirtualBench, status_period_s: float = 0.5) -> None:
        self.bench = bench
        self.status_period_s = status_period_s
        self.blanking = {"B": 2000, "R": 8000}
        self.last_accept = {"B": -(1 << 40), "R": -(1 << 40)}
        self.sent = {"B": 0, "R": 0}
        self.rejected = {"B": 0, "R": 0}
        # Le simulateur a un capteur d'air, avec les valeurs d'exemple de la fiche Bosch
        self._output: list[str] = ["#READY,BancPuissance_UNO,simulateur,115200",
                                   f"#CFG,{self.blanking['B']},{self.blanking['R']}",
                                   f"#AIRCAL,{encode_calibration(DATASHEET_EXAMPLE)}"]
        self._next_air = 0.0
        self._next_status = status_period_s
        self._elapsed = 0.0
        # Autotest : période en µs de chaque canal, comme les fils D5-D2 et D6-D3 du vrai UNO
        self._test_period = {"B": 0.0, "R": 0.0}
        self._test_next = {"B": 0.0, "R": 0.0}
        # Scénario de tir automatique : liste de (durée restante, gaz)
        self._script: list[tuple[float, float]] = []
        # Capteurs moteur du firmware 2.3 : thermocouple sous la bougie et sonde lambda derrière son contrôleur
        self.thermocouple = True
        self.engine_temp_c = 95.0
        self.lambda_on = False
        self.lambda_line = LAMBDA_LINES["spartan"]
        self.afr = 14.0
        self._next_temp = 0.5
        self._next_lambda = 0.0

    def play_run(self, idle_s: float = 2.0, wot_s: float = 7.0, coast_s: float = 6.0) -> None:
        self._script = [(idle_s, 0.0), (wot_s, 1.0), (coast_s, 0.0)]

    def play_script(self, segments: list[tuple[float, float]]) -> None:
        """Suite de (durée en s, ouverture des gaz de 0 à 1)."""
        self.bench.reconnect_engine()
        self._script = list(segments)

    @property
    def script_active(self) -> bool:
        return bool(self._script)

    def advance(self, dt: float, step: float = 0.0005) -> None:
        bench = self.bench
        steps = max(int(round(dt / step)), 1)
        for _ in range(steps):
            if self._script:
                remaining, throttle = self._script[0]
                bench.throttle = throttle
                remaining -= step
                if remaining <= 0:
                    self._script.pop(0)
                    if not self._script:
                        bench.throttle = 0.0
                else:
                    self._script[0] = (remaining, throttle)
            events = bench.step(step)
            if any(self._test_period.values()):
                events = self._test_events()
            if (bench.faults.resets_per_min and bench.running and bench.engine_rpm > 0
                    and bench.rng.random() < bench.faults.resets_per_min / 60.0 * step):
                self._reboot()
                continue
            for kind, stamp in events:
                delta = stamp - self.last_accept[kind]
                if 0 <= (delta & 0xFFFFFFFF) < self.blanking[kind]:
                    self.rejected[kind] += 1
                    continue
                self.last_accept[kind] = stamp
                self.sent[kind] += 1
                self._output.append(f"{kind},{stamp}")
            self._elapsed += step
            self._engine_sensors(step)
            if self._elapsed >= self._next_air:
                self._next_air += 2.0
                self._output.append(f"#AIR,{encode_reading(DATASHEET_ADC_T, DATASHEET_ADC_P)}")
            if self._elapsed >= self._next_status:
                self._next_status += self.status_period_s
                stamp = int(bench.time_us) & 0xFFFFFFFF
                self._output.append(
                    f"S,{stamp},{self.sent['B']},{self.sent['R']},"
                    f"{self.rejected['B']},{self.rejected['R']},0,3")

    def target_afr(self) -> float:
        """Richesse du moteur virtuel : correcte à pleine charge, un peu pauvre en haut, très pauvre au lâcher."""
        bench = self.bench
        if not bench.running:
            return 20.0
        if bench.throttle >= 0.5:
            return 12.6 + 0.9 * min(max((bench.engine_rpm - 5000.0) / 4000.0, 0.0), 1.0)
        if bench.throttle > 0.05:
            return 13.6
        return 16.0 if bench.engine_rpm > 4000.0 else 14.2

    def _engine_sensors(self, step: float) -> None:
        bench = self.bench
        ambient = 100.0 if bench.running else 25.0
        self.engine_temp_c += step * (0.0008 * bench.power_w - 0.01 * (self.engine_temp_c - ambient))
        self.afr += (self.target_afr() - self.afr) * min(step / 0.1, 1.0)  # gaz d'échappement jusqu'à la sonde
        if self._elapsed >= self._next_temp:
            self._next_temp += 0.5
            if self.thermocouple:
                self._output.append(f"#TEMP,{encode_max6675(self.engine_temp_c)}")
            else:
                self._output.append("#TEMP,absent")
        if self.lambda_on and self._elapsed >= self._next_lambda:
            self._next_lambda = self._elapsed + 0.05
            v0, a0, v1, a1 = self.lambda_line
            measured = self.afr + bench.rng.gauss(0.0, 0.12)
            volts = v0 + (measured - a0) * (v1 - v0) / (a1 - a0)
            stamp = int(bench.time_us) & 0xFFFFFFFF
            self._output.append(f"L,{stamp},{sum_from_volts(volts)}")

    def _reboot(self) -> None:
        """Redémarrage de l'UNO : horloge et compteurs repartent de zéro, réglages par défaut."""
        self.bench.time_us = 4000.0
        self.blanking = {"B": 2000, "R": 8000}
        self.last_accept = {"B": -(1 << 40), "R": -(1 << 40)}
        self.sent = {"B": 0, "R": 0}
        self.rejected = {"B": 0, "R": 0}
        self._test_period = {"B": 0.0, "R": 0.0}
        self.lambda_on = False
        self._output.append("#READY,BancPuissance_UNO,simulateur,115200")
        self._output.append(f"#CFG,{self.blanking['B']},{self.blanking['R']}")

    def _test_events(self) -> list[tuple[str, int]]:
        events = []
        now = self.bench.time_us
        for kind, period in self._test_period.items():
            if period and now >= self._test_next[kind]:
                self._test_next[kind] = max(self._test_next[kind] + period, now)
                events.append((kind, (int(now) // 4 * 4) & 0xFFFFFFFF))
        return events

    def read_lines(self) -> list[str]:
        lines, self._output = self._output, []
        return lines

    def write_line(self, text: str) -> None:
        parts = text.split()
        if text == "PING":
            self._output.append("#PONG,simulateur")
        elif text == "GET":
            self._output.append(f"#CFG,{self.blanking['B']},{self.blanking['R']}")
            self._output.append(f"#AIRCAL,{encode_calibration(DATASHEET_EXAMPLE)}")
        elif text == "RST":
            self.sent = {"B": 0, "R": 0}
            self.rejected = {"B": 0, "R": 0}
            self._output.append("#OK,RST")
        elif len(parts) == 3 and parts[0] == "SET" and parts[1] in ("BB", "BR"):
            value = int(parts[2])
            if 100 <= value <= 60000:
                self.blanking["B" if parts[1] == "BB" else "R"] = value
                self._output.append(f"#CFG,{self.blanking['B']},{self.blanking['R']}")
            else:
                self._output.append(f"#ERR,{parts[1]}")
        elif len(parts) == 3 and parts[0] == "SET" and parts[1] == "LA" and parts[2] in ("0", "1"):
            self.lambda_on = parts[2] == "1"
            self._next_lambda = self._elapsed
            self._output.append(f"#OK,LA,{parts[2]}")
        elif len(parts) == 3 and parts[0] == "TEST":
            for kind, tenth_hz in zip("BR", parts[1:], strict=True):
                self._test_period[kind] = 1e7 / int(tenth_hz) if int(tenth_hz) > 0 else 0.0
                self._test_next[kind] = self.bench.time_us
            self._output.append("#OK,TEST")
        else:
            self._output.append("#ERR,CMD")


def simulate_run(inertia=0.37, radius_m=0.10, pulses_per_rev=1, faults: SimFaults | None = None,
                 seed=1, start_us=1_000_000, idle_s=2.0, wot_s=7.0, coast_s=6.0,
                 clutch_rpm=CLUTCH_RPM, variator_rpm=0.0):
    """Tir complet hors temps réel. Renvoie (bougie, rouleau, vérité physique)."""
    bench = VirtualBench(inertia=inertia, radius_m=radius_m, pulses_per_rev=pulses_per_rev,
                         faults=faults or SimFaults(), start_us=start_us, seed=seed,
                         clutch_rpm=clutch_rpm, variator_rpm=variator_rpm)
    b: list[int] = []
    r: list[int] = []
    truth_t: list[float] = []
    truth_rpm: list[float] = []
    truth_power: list[float] = []
    truth_speed: list[float] = []
    dt = 0.0005
    total = idle_s + wot_s + coast_s
    wrap = 0
    last = start_us
    for i in range(int(total / dt)):
        now = i * dt
        bench.throttle = 1.0 if idle_s <= now < idle_s + wot_s else 0.0
        events = bench.step(dt)
        for kind, stamp in events:
            if stamp < last - (1 << 31):
                wrap += 1 << 32
            last = stamp
            (b if kind == "B" else r).append(stamp + wrap)
        if i % 20 == 0:
            truth_t.append(now)
            truth_rpm.append(bench.engine_rpm)
            truth_power.append(bench.power_w / 735.499)
            truth_speed.append(bench.omega * radius_m * 3.6)
    truth = {"t": np.array(truth_t), "rpm": np.array(truth_rpm), "power_ch": np.array(truth_power),
             "speed": np.array(truth_speed), "idle_s": idle_s, "wot_s": wot_s}
    return np.array(b, dtype=np.int64), np.array(r, dtype=np.int64), truth


def simulate_lambda(truth: dict, start_us: int = 1_000_000, line=LAMBDA_LINES["spartan"], lean_offset: float = 0.0,
                    seed: int = 1) -> tuple[list[int], list[int]]:
    """Mesures de sonde lambda d'un tir de simulate_run : (micros, sommes de A0), une toutes les 50 ms.

    lean_offset décale la richesse à pleine charge : positif plus pauvre (gicleur trop petit)."""
    rng = random.Random(seed)
    t, rpm = truth["t"], truth["rpm"]
    idle_s, wot_s = truth["idle_s"], truth["wot_s"]
    v0, a0, v1, a1 = line
    afr = 14.2
    stamps, sums = [], []
    for now in np.arange(0.0, float(t[-1]), 0.05):
        engine = float(np.interp(now, t, rpm))
        if idle_s <= now < idle_s + wot_s:
            target = 12.6 + lean_offset + 0.9 * min(max((engine - 5000.0) / 4000.0, 0.0), 1.0)
        else:
            target = 16.0 if engine > 4000.0 else 14.2
        afr += (target - afr) * 0.4
        measured = afr + rng.gauss(0.0, 0.12)
        stamps.append(int(start_us + now * 1e6) // 4 * 4)
        sums.append(sum_from_volts(v0 + (measured - a0) * (v1 - v0) / (a1 - a0)))
    return stamps, sums


def simulate_drop(inertia=0.37, mass_kg=5.0, radius_m=0.015, height_m=1.5, pulses_per_rev=1, coast_s=8.0,
                  faults: SimFaults | None = None, seed=1, start_us=1_000_000) -> np.ndarray:
    """Étalonnage hors temps réel : une masse tombe puis le rouleau ralentit. Renvoie les impulsions rouleau."""
    bench = VirtualBench(inertia=inertia, pulses_per_rev=pulses_per_rev, faults=faults or SimFaults(),
                         start_us=start_us, seed=seed)
    bench.start_drop(mass_kg, radius_m, height_m)
    dt = 0.0005
    pulses: list[int] = []
    elapsed = 0.0
    coast_left = coast_s
    while coast_left > 0.0 and elapsed < 120.0:
        pulses.extend(stamp for kind, stamp in bench.step(dt) if kind == "R")
        elapsed += dt
        if not bench.dropping:
            coast_left -= dt
    return np.array(pulses, dtype=np.int64)
