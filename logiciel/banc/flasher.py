"""Téléversement du firmware dans l'UNO, sans IDE Arduino.

Parle directement au chargeur d'amorçage de l'UNO (protocole STK500 v1). Le chargeur
est protégé en écriture : un téléversement raté ne peut pas rendre la carte inutilisable,
il suffit de recommencer.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Callable, Protocol

import serial

PAGE_SIZE = 128
MAX_IMAGE_SIZE = 30720  # compatible avec les anciens chargeurs de 2 ko des cartes clones
# L'UNO officielle dialogue à 115200 bauds, beaucoup de clones à 57600
BAUD_RATES = (115200, 57600)
SIGNATURES = {bytes((0x1E, 0x95, 0x0F)): "ATmega328P", bytes((0x1E, 0x95, 0x14)): "ATmega328"}

STK_OK = 0x10
STK_INSYNC = 0x14
CRC_EOP = 0x20
SYNC_ATTEMPTS = 12


class FlashError(Exception):
    """Échec expliqué à l'utilisateur."""


class Transport(Protocol):
    dtr: bool
    rts: bool

    def write(self, data: bytes) -> int: ...
    def read(self, size: int) -> bytes: ...
    def reset_input_buffer(self) -> None: ...
    def close(self) -> None: ...


def firmware_hex_path() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "firmware" / "BancPuissance_UNO.hex"
    return Path(__file__).resolve().parents[2] / "firmware" / "BancPuissance_UNO.hex"


def parse_intel_hex(text: str) -> bytes:
    """Image binaire d'un fichier Intel HEX, somme de contrôle de chaque ligne vérifiée."""
    image = bytearray()
    finished = False
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            if not line.startswith(":"):
                raise ValueError
            record = bytes.fromhex(line[1:])
            count, address, kind = record[0], (record[1] << 8) | record[2], record[3]
            if len(record) != count + 5 or sum(record) & 0xFF:
                raise ValueError
        except (ValueError, IndexError):
            raise FlashError(f"Fichier firmware abîmé (ligne {number}).") from None
        if kind == 0x00:
            end = address + count
            if end > len(image):
                image.extend(b"\xFF" * (end - len(image)))
            image[address:end] = record[4:4 + count]
        elif kind == 0x01:
            finished = True
            break
        elif kind in (0x02, 0x04) and any(record[4:4 + count]):
            raise FlashError("Fichier firmware inattendu : adresse hors de la mémoire de l'UNO.")
    if not finished or not image:
        raise FlashError("Fichier firmware incomplet.")
    if len(image) > MAX_IMAGE_SIZE:
        raise FlashError("Firmware trop gros pour l'UNO.")
    return bytes(image)


def open_port(device: str, baud: int) -> Transport:
    return serial.serial_for_url(device, baud, timeout=0.25, write_timeout=2.0)


class _Bootloader:
    def __init__(self, port: Transport) -> None:
        self.port = port

    def _exchange(self, command: bytes, reply_size: int = 0) -> bytes:
        self.port.write(command + bytes((CRC_EOP,)))
        return self._read_reply(reply_size)

    def _read_reply(self, reply_size: int) -> bytes:
        expected = reply_size + 2
        reply = b""
        deadline = time.monotonic() + 1.0
        while len(reply) < expected and time.monotonic() < deadline:
            reply += self.port.read(expected - len(reply))
        if len(reply) != expected or reply[0] != STK_INSYNC or reply[-1] != STK_OK:
            raise FlashError("Le chargeur de l'UNO a cessé de répondre.")
        return reply[1:-1]

    def sync(self) -> bool:
        """Redémarre la carte et attend le chargeur, actif une seconde après le reset."""
        port = self.port
        port.dtr = False
        port.rts = False
        time.sleep(0.25)
        port.dtr = True
        port.rts = True
        time.sleep(0.05)
        port.reset_input_buffer()
        for _ in range(SYNC_ATTEMPTS):
            port.write(bytes((0x30, CRC_EOP)))
            reply = port.read(2)
            if reply == bytes((STK_INSYNC, STK_OK)):
                port.reset_input_buffer()
                return True
            port.reset_input_buffer()
        return False

    def signature(self) -> bytes:
        return self._exchange(b"\x75", 3)

    def enter_programming(self) -> None:
        self._exchange(b"\x50")

    def leave_programming(self) -> None:
        self._exchange(b"\x51")

    def _load_address(self, byte_address: int) -> None:
        word = byte_address // 2
        self._exchange(bytes((0x55, word & 0xFF, word >> 8)))

    def write_page(self, byte_address: int, page: bytes) -> None:
        self._load_address(byte_address)
        self._exchange(bytes((0x64, len(page) >> 8, len(page) & 0xFF, 0x46)) + page)

    def read_page(self, byte_address: int, size: int) -> bytes:
        self._load_address(byte_address)
        return self._exchange(bytes((0x74, size >> 8, size & 0xFF, 0x46)), size)


def flash_image(device: str, image: bytes, progress: Callable[[int, str], None] = lambda _p, _t: None,
                opener: Callable[[str, int], Transport] | None = None) -> str:
    """Écrit puis relit l'image. Renvoie le nom du microcontrôleur, lève FlashError sinon."""
    opener = opener or open_port
    padded = image + b"\xFF" * (-len(image) % PAGE_SIZE)
    pages = [(address, padded[address:address + PAGE_SIZE]) for address in range(0, len(padded), PAGE_SIZE)]

    for baud in BAUD_RATES:
        progress(0, f"Recherche du chargeur à {baud} bauds...")
        try:
            port = opener(device, baud)
        except (serial.SerialException, OSError) as exc:
            raise FlashError(f"Impossible d'ouvrir {device}. Un autre programme l'utilise peut-être "
                             f"(moniteur série de l'IDE Arduino ?).\n\n{exc}") from None
        try:
            loader = _Bootloader(port)
            if not loader.sync():
                continue
            signature = loader.signature()
            chip = SIGNATURES.get(signature)
            if chip is None:
                raise FlashError(f"Cette carte n'est pas une UNO : signature {signature.hex().upper()}.")
            loader.enter_programming()
            total = len(pages)
            for index, (address, page) in enumerate(pages):
                loader.write_page(address, page)
                progress(5 + 60 * (index + 1) // total, "Écriture...")
            for index, (address, page) in enumerate(pages):
                if loader.read_page(address, len(page)) != page:
                    raise FlashError(f"Relecture différente à l'adresse {address} : recommencez, "
                                     "avec un autre câble USB si cela persiste.")
                progress(65 + 35 * (index + 1) // total, "Vérification...")
            loader.leave_programming()
            return chip
        except (serial.SerialException, OSError) as exc:
            raise FlashError(f"La liaison avec l'UNO a été perdue.\n\n{exc}") from None
        finally:
            port.close()

    raise FlashError(f"Aucune carte Arduino UNO ne répond sur {device}. Vérifiez le port choisi et le câble USB "
                     "(certains câbles ne transportent que le courant).")
