"""Signaux sonores : sur la mobylette, on n'a pas les yeux sur l'écran.

Les sons sont des bips synthétisés une fois pour toutes dans des fichiers WAV, joués sans bloquer
par winsound (Windows). Ailleurs, un simple bip du système.
"""
from __future__ import annotations

import logging
import math
import struct
import sys
import wave
from pathlib import Path

RATE = 22_050
# Suite de (fréquence en Hz, durée en s) ; une fréquence nulle est un silence
SOUNDS: dict[str, list[tuple[float, float]]] = {
    "arme": [(880, 0.12)],
    "depart": [(660, 0.10), (0, 0.04), (990, 0.16)],
    "fin": [(990, 0.12), (0, 0.03), (740, 0.12), (0, 0.03), (520, 0.22)],
    "repos": [(1320, 0.08), (0, 0.08), (1320, 0.08), (0, 0.08), (1320, 0.08)],
    "alerte": [(330, 0.25), (0, 0.08), (330, 0.25)],
}
LABELS = {"arme": "départ automatique armé", "depart": "début du tir", "fin": "fin du tir",
          "repos": "repos du moteur terminé", "alerte": "nouvelle alerte de montage"}


def samples(notes: list[tuple[float, float]], volume: float = 0.5) -> bytes:
    """Échantillons 16 bits, avec une attaque et une extinction de 5 ms pour éviter les claquements."""
    out = bytearray()
    fade = int(RATE * 0.005)
    for freq, duration in notes:
        count = int(RATE * duration)
        for i in range(count):
            envelope = min(1.0, i / fade, (count - 1 - i) / fade) if fade else 1.0
            value = math.sin(2 * math.pi * freq * i / RATE) * volume * envelope if freq else 0.0
            out += struct.pack("<h", int(value * 32767))
    return bytes(out)


def write_wav(path: Path, notes: list[tuple[float, float]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(RATE)
        wav.writeframes(samples(notes))
    return path


class Sounds:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.enabled = True
        self.silent = False  # enregistre sans jouer : tests et parcours automatique
        self.played: list[str] = []  # pour les tests et le parcours de l'interface

    def path(self, name: str) -> Path:
        path = self.folder / f"{name}.wav"
        if not path.exists():
            write_wav(path, SOUNDS[name])
        return path

    def play(self, name: str) -> None:
        if not self.enabled or name not in SOUNDS:
            return
        self.played.append(name)
        if self.silent:
            return
        try:
            if sys.platform == "win32":
                import winsound

                winsound.PlaySound(str(self.path(name)),
                                   winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
            else:
                from PySide6.QtWidgets import QApplication

                QApplication.beep()
        except Exception:  # un son raté ne doit jamais gêner un tir
            logging.getLogger(__name__).exception("Son impossible à jouer")
