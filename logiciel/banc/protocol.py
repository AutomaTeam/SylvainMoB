"""Décodage du flux série de l'Arduino et stockage des impulsions."""
from __future__ import annotations

import bisect
import re
import threading
import time
from collections import deque
from dataclasses import dataclass

import numpy as np

from .ardyno import BOARDS, WIRINGS
from .air import AirCalibration, compensate, parse_calibration
from .engine_sensors import ADC_SUM_MAX, decode_max6675

WRAP_US = 1 << 32  # micros() reboucle toutes les 71,6 minutes
# Le firmware émet au moins une ligne S toutes les 500 ms : deux lignes consécutives
# ne peuvent pas être plus éloignées que cela, sauf parasite ou redémarrage.
MAX_JUMP_US = 2_000_000
MAX_PENDING_BYTES = 4096

_EVENT_RE = re.compile(r"^([BR]),(\d{1,10})$")
_LAMBDA_RE = re.compile(r"^L,(\d{1,10}),(\d{1,4})$")
_STATUS_RE = re.compile(r"^S,(\d{1,10}),(\d+),(\d+),(\d+),(\d+),(\d+),(\d+)$")


@dataclass
class LinkStats:
    lines: int = 0
    button_presses: int = 0
    corrupted: int = 0
    received_b: int = 0
    received_r: int = 0
    # Compteurs annoncés par le firmware dans les lignes S
    sent_b: int = 0
    sent_r: int = 0
    rejected_b: int = 0
    rejected_r: int = 0
    lost_buffer: int = 0
    max_buffer: int = 0
    resets: int = 0
    firmware: str = ""
    blanking_b: int = 0
    blanking_r: int = 0
    status_seen: bool = False
    air_status: str = ""  # "present", "absent" ou "" tant que l'Arduino n'a rien dit
    air_temp_c: float | None = None
    air_pressure_hpa: float | None = None
    air_updated: float = 0.0
    # Thermocouple du moteur : "present", "ouvert" (thermocouple débranché du module), "absent" ou ""
    engine_temp_status: str = ""
    engine_temp_c: float | None = None
    engine_temp_updated: float = 0.0
    # Sonde lambda : None tant que l'Arduino n'a rien dit, puis l'état annoncé par #OK,LA
    lambda_on: bool | None = None
    received_l: int = 0
    # Carte et câblage reconnus par le firmware 2.4 (#HW) ; vides avec un firmware plus ancien
    board: str = ""
    wiring: str = ""  # "ARDYNO" ou "CLASSIC"
    wiring_forced: bool | None = None
    wiring_evidence: int = 0  # 2 : confirmé par A0, 1 : D3 seule
    lambda_raw: int | None = None
    lambda_updated: float = 0.0

    def fresh_engine_temp(self, max_age_s: float = 5.0) -> float | None:
        if self.engine_temp_c is None or time.monotonic() - self.engine_temp_updated > max_age_s:
            return None
        return self.engine_temp_c

    def fresh_lambda(self, max_age_s: float = 1.0) -> int | None:
        """Dernière somme brute de A0 reçue, si elle est récente."""
        if self.lambda_raw is None or time.monotonic() - self.lambda_updated > max_age_s:
            return None
        return self.lambda_raw

    def fresh_air(self, max_age_s: float = 15.0) -> tuple[float, float] | None:
        """Dernière mesure du capteur d'air, si elle est récente."""
        if self.air_temp_c is None or time.monotonic() - self.air_updated > max_age_s:
            return None
        return self.air_temp_c, self.air_pressure_hpa

    @property
    def board_label(self) -> str:
        """« Arduino UNO R4 Minima + carte ardyno », ou « Arduino UNO » si le firmware ne le dit pas."""
        return BOARDS.get(self.board, "Arduino UNO") + (" + carte ardyno" if self.wiring == "ARDYNO" else "")

    @property
    def lost_link(self) -> int:
        """Lignes émises par l'Arduino mais jamais reçues par le PC."""
        if not self.status_seen:
            return 0
        return max(0, self.sent_b - self.received_b) + max(0, self.sent_r - self.received_r)


class EventStore:
    """Horodatages absolus (µs, 64 bits) partagés entre le thread série et l'interface."""

    MAX_EVENTS = 2_000_000

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._b: list[int] = []
        self._r: list[int] = []
        self._l_t: list[int] = []
        self._l_v: list[int] = []
        self.latest_us = 0

    def add(self, kind: str, time_us: int) -> None:
        with self._lock:
            target = self._b if kind == "B" else self._r
            if target and time_us < target[-1]:
                # Rare : une ligne altérée a placé l'horloge un peu en avance
                bisect.insort(target, time_us)
            else:
                target.append(time_us)
            if len(target) > self.MAX_EVENTS:
                del target[: self.MAX_EVENTS // 2]
            if time_us > self.latest_us:
                self.latest_us = time_us

    def add_lambda(self, time_us: int, raw: int) -> None:
        with self._lock:
            if self._l_t and time_us < self._l_t[-1]:
                return  # mesure en retard : sans intérêt pour une courbe
            self._l_t.append(time_us)
            self._l_v.append(raw)
            if len(self._l_t) > self.MAX_EVENTS:
                del self._l_t[: self.MAX_EVENTS // 2]
                del self._l_v[: self.MAX_EVENTS // 2]
            if time_us > self.latest_us:
                self.latest_us = time_us

    def lambda_window(self, start_us: int, end_us: int) -> tuple[np.ndarray, np.ndarray]:
        with self._lock:
            t = np.asarray(self._l_t, dtype=np.int64)
            v = np.asarray(self._l_v, dtype=np.int64)
        keep = (t >= start_us) & (t <= end_us)
        return t[keep], v[keep]

    def touch(self, time_us: int) -> None:
        with self._lock:
            if time_us > self.latest_us:
                self.latest_us = time_us

    def clear(self) -> None:
        with self._lock:
            self._b.clear()
            self._r.clear()
            self._l_t.clear()
            self._l_v.clear()
            self.latest_us = 0

    def tail(self, count: int) -> tuple[np.ndarray, np.ndarray]:
        with self._lock:
            return np.asarray(self._b[-count:], dtype=np.int64), np.asarray(self._r[-count:], dtype=np.int64)

    def window(self, start_us: int, end_us: int) -> tuple[np.ndarray, np.ndarray]:
        with self._lock:
            b = np.asarray(self._b, dtype=np.int64)
            r = np.asarray(self._r, dtype=np.int64)
        return b[(b >= start_us) & (b <= end_us)], r[(r >= start_us) & (r <= end_us)]


def _signed_delta(raw: int, reference: int) -> int:
    """Écart entre deux horodatages 32 bits, en tenant compte du rebouclage."""
    delta = (raw - reference) & (WRAP_US - 1)
    return delta - WRAP_US if delta >= WRAP_US // 2 else delta


class StreamParser:
    """Transforme les lignes reçues en événements, en gérant le rebouclage de micros()."""

    def __init__(self, store: EventStore, log_size: int = 500) -> None:
        self.store = store
        self.stats = LinkStats()
        self.ready = threading.Event()
        self.pong = threading.Event()
        self.reset_times_us: list[int] = []
        self._log: deque[str] = deque(maxlen=log_size)
        self._log_lock = threading.Lock()
        self.log_total = 0
        self._offset = 0
        self._last_raw: int | None = None
        self._suspect_raw: int | None = None
        self._buffer = b""
        self.air_calibration: AirCalibration | None = None

    def add_log(self, line: str) -> None:
        with self._log_lock:
            self._log.append(line)
            self.log_total += 1

    def log_since(self, seen: int) -> tuple[list[str], int]:
        """Les lignes du journal ajoutées depuis `seen`, et le nouveau total."""
        with self._log_lock:
            fresh = max(self.log_total - seen, 0)
            lines = list(self._log)[-fresh:] if fresh else []
            return lines, self.log_total

    def feed(self, data: bytes) -> None:
        self._buffer += data
        *lines, self._buffer = self._buffer.split(b"\n")
        if len(self._buffer) > MAX_PENDING_BYTES:
            # Mauvaise vitesse ou mauvais programme : jamais de fin de ligne
            self._buffer = b""
            self.stats.corrupted += 1
        for raw in lines:
            self.parse_line(raw.decode("ascii", errors="replace").strip())

    def _note_reset(self) -> None:
        """L'horloge de l'Arduino est repartie de zéro : on garde une chronologie continue."""
        self.stats.resets += 1
        self.reset_times_us.append(self.store.latest_us)
        self._offset = self.store.latest_us + 1_000_000
        self._last_raw = None
        self._suspect_raw = None

    def _absolute(self, raw: int) -> int | None:
        """Temps absolu d'un horodatage 32 bits, ou None s'il est incohérent."""
        if raw >= WRAP_US:
            return None
        if self._last_raw is None:
            self._last_raw = raw
            return self._offset + raw
        delta = _signed_delta(raw, self._last_raw)
        if abs(delta) > MAX_JUMP_US:
            # Une seule ligne aberrante est un parasite. Deux lignes qui se suivent et
            # s'accordent signifient que l'Arduino a redémarré sans qu'on reçoive #READY.
            if self._suspect_raw is not None and abs(_signed_delta(raw, self._suspect_raw)) <= MAX_JUMP_US:
                self._note_reset()
                self._last_raw = raw
                return self._offset + raw
            self._suspect_raw = raw
            return None
        self._suspect_raw = None
        if raw < self._last_raw and delta > 0:
            self._offset += WRAP_US
        if delta > 0:
            self._last_raw = raw
        elif raw > self._last_raw:
            return self._offset - WRAP_US + raw  # retard à cheval sur le rebouclage
        return self._offset + raw

    def parse_line(self, line: str) -> None:
        if not line:
            return
        stats = self.stats
        stats.lines += 1

        match = _EVENT_RE.match(line)
        if match:
            time_us = self._absolute(int(match.group(2)))
            if time_us is None:
                stats.corrupted += 1
                return
            kind = match.group(1)
            self.store.add(kind, time_us)
            if kind == "B":
                stats.received_b += 1
            else:
                stats.received_r += 1
            return

        match = _LAMBDA_RE.match(line)
        if match:
            time_us = self._absolute(int(match.group(1)))
            raw = int(match.group(2))
            if time_us is None or raw > ADC_SUM_MAX:
                stats.corrupted += 1
                return
            self.store.add_lambda(time_us, raw)
            stats.received_l += 1
            stats.lambda_raw, stats.lambda_updated = raw, time.monotonic()
            stats.lambda_on = True
            return

        match = _STATUS_RE.match(line)
        if match:
            uptime, sent_b, sent_r, rej_b, rej_r, lost, max_use = map(int, match.groups())
            time_us = self._absolute(uptime)
            if time_us is None:
                stats.corrupted += 1
                return
            self.store.touch(time_us)
            stats.sent_b, stats.sent_r = sent_b, sent_r
            stats.rejected_b, stats.rejected_r = rej_b, rej_r
            stats.lost_buffer, stats.max_buffer = lost, max_use
            stats.status_seen = True
            return

        if line.startswith("#"):
            # Les mesures d'air et de température arrivent sans cesse : inutile d'encombrer le terminal
            if not line.startswith(("#AIR,", "#TEMP,")) or line in ("#AIR,absent", "#TEMP,absent"):
                self.add_log(line)
            try:
                self._parse_service(line)
            except (ValueError, IndexError):
                stats.corrupted += 1
            return

        stats.corrupted += 1
        self.add_log(f"? {line[:60]}")

    def _parse_service(self, line: str) -> None:
        stats = self.stats
        parts = line[1:].split(",")
        tag = parts[0]
        if line == "#BUTTON":
            stats.button_presses += 1
        elif tag == "READY":
            if self._last_raw is not None:
                self._note_reset()
            stats.firmware = parts[2] if len(parts) > 2 else "?"
            self.air_calibration = None
            stats.air_status = ""
            stats.air_temp_c = stats.air_pressure_hpa = None
            stats.engine_temp_status, stats.engine_temp_c = "", None
            stats.board = stats.wiring = ""
            stats.wiring_forced, stats.wiring_evidence = None, 0
            stats.lambda_on = False  # le firmware démarre sonde lambda coupée
            self._reset_received()
            self.ready.set()
        elif tag == "PONG":
            if len(parts) > 1 and not stats.firmware:
                stats.firmware = parts[1]
            self.pong.set()
        elif tag == "AIRCAL" and len(parts) == 2:
            self.air_calibration = parse_calibration(parts[1])
            stats.air_status = "present"
        elif tag == "AIR" and len(parts) == 2:
            if parts[1] == "absent":
                stats.air_status = "absent"
            elif self.air_calibration is not None:
                temperature, pressure = compensate(self.air_calibration, parts[1])
                if not (-40.0 <= temperature <= 85.0 and 300.0 <= pressure <= 1100.0):
                    raise ValueError("mesure d'air hors plage")
                stats.air_temp_c, stats.air_pressure_hpa = temperature, pressure
                stats.air_updated = time.monotonic()
        elif tag == "TEMP" and len(parts) == 2:
            if parts[1] == "absent":
                stats.engine_temp_status, stats.engine_temp_c = "absent", None
            else:
                status, temperature = decode_max6675(parts[1])
                if status == "ouvert" and stats.engine_temp_status != "ouvert":
                    self.add_log(line + "  (thermocouple débranché du module)")
                stats.engine_temp_status, stats.engine_temp_c = status, temperature
                stats.engine_temp_updated = time.monotonic()
        elif tag == "OK" and len(parts) == 3 and parts[1] == "LA":
            stats.lambda_on = parts[2] == "1"
        elif tag == "HW":
            _, board, wiring, choice, evidence = parts
            if board not in BOARDS or wiring not in WIRINGS or choice not in ("AUTO", "FORCE"):
                raise ValueError("ligne #HW illisible")
            stats.wiring_evidence = int(evidence)
            stats.board, stats.wiring, stats.wiring_forced = board, wiring, choice == "FORCE"
        elif tag == "CFG" and len(parts) == 3:
            stats.blanking_b, stats.blanking_r = int(parts[1]), int(parts[2])
        elif tag == "OK" and len(parts) > 1 and parts[1] == "RST":
            self._reset_received()

    def _reset_received(self) -> None:
        stats = self.stats
        stats.received_b = stats.received_r = 0
        stats.sent_b = stats.sent_r = 0
        stats.rejected_b = stats.rejected_r = 0
        stats.lost_buffer = stats.max_buffer = 0
        stats.status_seen = False
