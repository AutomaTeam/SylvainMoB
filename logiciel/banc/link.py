"""Liaison avec l'Arduino : vrai port série ou simulateur, dans un thread dédié."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

import serial
from serial.tools import list_ports

from .config import Config
from .engine_sensors import lambda_line
from .installation import Installation
from .protocol import EventStore, StreamParser
from .simulator import SimFaults, VirtualArduino, VirtualBench

BAUD = 115200
BOOT_TIMEOUT_S = 4.0  # l'UNO redémarre à l'ouverture du port (contrairement au Yún)
ARDUINO_VIDS = {0x2341, 0x2A03, 0x1A86, 0x0403, 0x10C4}


@dataclass
class PortInfo:
    device: str
    description: str
    is_arduino: bool

    @property
    def label(self) -> str:
        return f"{self.device} : {self.description}"


def available_ports() -> list[PortInfo]:
    ports = []
    for port in list_ports.comports():
        is_arduino = port.vid in ARDUINO_VIDS or "arduino" in (port.description or "").lower()
        description = (port.description or "port série").replace(f"({port.device})", "").strip()
        ports.append(PortInfo(port.device, description, is_arduino))
    ports.sort(key=lambda p: (not p.is_arduino, p.device))
    return ports


def firmware_has_engine_sensors(version: str) -> bool:
    """Température et sonde lambda : firmware 2.3 et suivants (le simulateur les a toujours)."""
    if version == "simulateur":
        return True
    try:
        major, minor = (int(part) for part in version.split(".")[:2])
    except ValueError:
        return False
    return (major, minor) >= (2, 3)


class Link:
    """Lit le flux dans un thread et le range dans le EventStore."""

    def __init__(self) -> None:
        self.store = EventStore()
        self.parser = StreamParser(self.store)
        self.connected = False
        self.simulated = False
        self.error = ""
        self.warning = ""
        self.virtual: VirtualArduino | None = None
        self._serial: serial.Serial | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._write_lock = threading.Lock()
        self._last_blanking_sync = 0.0
        self._last_lambda_sync = 0.0

    @property
    def stats(self):
        return self.parser.stats

    def _reset_state(self) -> None:
        self.store.clear()
        self.parser = StreamParser(self.store)
        self.error = ""
        self.warning = ""
        self._stop.clear()

    def connect_serial(self, device: str, cfg: Config) -> None:
        """Ouvre le port. Lève serial.SerialException si l'ouverture échoue."""
        self.disconnect()
        self._reset_state()
        self._serial = serial.serial_for_url(device, BAUD, timeout=0.05)
        self.simulated = False
        self.connected = True
        self._thread = threading.Thread(target=self._read_serial, name="lecture-serie", daemon=True)
        self._thread.start()
        threading.Thread(target=self._handshake, args=(cfg,), name="demarrage-uno", daemon=True).start()

    def _handshake(self, cfg: Config) -> None:
        if not self.parser.ready.wait(BOOT_TIMEOUT_S):
            # Port déjà actif ou reset absent : on interroge directement
            self.send("PING")
            if not self.parser.pong.wait(1.5):
                if self.connected:
                    self.warning = ("L'Arduino ne répond pas. Vérifiez le port choisi, et que le firmware est "
                                    "téléversé : la page Câblage permet de le faire en un clic.")
                return
        self.apply_blanking(cfg)
        self.send("RST")
        self.sync_lambda(cfg, force=True)

    def apply_blanking(self, cfg: Config) -> None:
        self.send(f"SET BB {int(cfg.blanking_bougie_us)}")
        self.send(f"SET BR {int(cfg.blanking_rouleau_us)}")

    def sync_blanking(self, cfg: Config) -> bool:
        """Renvoie les anti-rebonds si l'Arduino n'a pas les bons.

        Après un redémarrage (parasites d'allumage), le firmware repart sur ses valeurs par défaut :
        sans ce renvoi, une vitesse ou un régime plafonnerait sans prévenir.
        """
        stats = self.stats
        if not self.connected or not stats.blanking_b:
            return False
        if (stats.blanking_b, stats.blanking_r) == (int(cfg.blanking_bougie_us), int(cfg.blanking_rouleau_us)):
            return False
        now = time.monotonic()
        if now - self._last_blanking_sync < 2.0:
            return False
        self._last_blanking_sync = now
        self.apply_blanking(cfg)
        return True

    def sync_lambda(self, cfg: Config, force: bool = False) -> bool:
        """Active la mesure de A0 si le plan décrit une sonde lambda, et la coupe sinon.

        Le firmware démarre sonde coupée : après un redémarrage de l'UNO, la demande est refaite.
        Un firmware antérieur à 2.3 ne connaît pas la commande : rien n'est envoyé."""
        stats = self.stats
        if not self.connected or not firmware_has_engine_sensors(stats.firmware):
            return False
        wanted = lambda_line(Installation.from_dict(cfg.installation)) is not None
        if stats.lambda_on is not None and stats.lambda_on == wanted:
            return False
        if stats.lambda_on is None and not wanted and not force:
            return False
        now = time.monotonic()
        if not force and now - self._last_lambda_sync < 2.0:
            return False
        self._last_lambda_sync = now
        self.send(f"SET LA {1 if wanted else 0}")
        return True

    def connect_simulator(self, cfg: Config, faults: SimFaults | None = None) -> None:
        self.disconnect()
        self._reset_state()
        bench = VirtualBench(inertia=cfg.total_inertia, radius_m=max(cfg.roller_radius_m, 0.01),
                             pulses_per_rev=cfg.pulses_per_rev, sparks_per_rev=cfg.sparks_per_rev,
                             faults=faults or SimFaults())
        self.virtual = VirtualArduino(bench)
        inst = Installation.from_dict(cfg.installation)
        self.virtual.lambda_line = lambda_line(inst) or self.virtual.lambda_line
        # Le banc virtuel a les capteurs que le plan décrit, comme un vrai UNO 2.3 qui répond « absent » sinon
        self.virtual.thermocouple = inst.engine_temp_sensor != "aucun"
        self.simulated = True
        self.connected = True
        self._thread = threading.Thread(target=self._read_simulator, name="simulateur", daemon=True)
        self._thread.start()
        self.apply_blanking(cfg)
        self.send("RST")
        self.sync_lambda(cfg, force=True)

    def disconnect(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._thread = None
        if self._serial is not None:
            try:
                self._serial.close()
            except serial.SerialException:
                pass
            self._serial = None
        self.virtual = None
        self.connected = False
        self.simulated = False

    def send(self, text: str) -> None:
        with self._write_lock:
            self.parser.add_log(f"> {text}")
            if self.virtual is not None:
                self.virtual.write_line(text)
            elif self._serial is not None:
                try:
                    self._serial.write((text + "\n").encode("ascii"))
                except (serial.SerialException, OSError) as exc:
                    self.error = str(exc)

    def _read_serial(self) -> None:
        port = self._serial
        while not self._stop.is_set():
            try:
                data = port.read(port.in_waiting or 1)
            except (serial.SerialException, OSError) as exc:
                self.error = f"Liaison perdue : {exc}"
                self.connected = False
                return
            if data:
                self._parse_safely(self.parser.feed, data)

    def _parse_safely(self, parse, data) -> None:
        """Quoi qu'il arrive sur la ligne, le thread de lecture doit survivre."""
        try:
            parse(data)
        except Exception:
            logging.exception("Erreur de décodage du flux série")

    def _read_simulator(self) -> None:
        last = time.perf_counter()
        while not self._stop.is_set():
            time.sleep(0.01)
            now = time.perf_counter()
            elapsed, last = min(now - last, 0.1), now
            virtual = self.virtual
            if virtual is None:
                return
            with self._write_lock:
                virtual.advance(elapsed)
                lines = virtual.read_lines()
            for line in lines:
                self._parse_safely(self.parser.parse_line, line)
