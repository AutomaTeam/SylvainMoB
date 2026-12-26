"""Capteur d'air facultatif BME280 ou BMP280 : conversion des mesures brutes.

Le firmware transmet tel quel ce que le capteur fournit (coefficients d'étalonnage et
mesures brutes) : la compensation Bosch, en virgule flottante, est faite ici, ce qui
garde le firmware petit. Seules température et pression servent : la correction
DIN 70020 n'utilise pas l'humidité.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

_CALIBRATION_FORMAT = "<HhhHhhhhhhhh"  # registres 0x88 à 0x9F : T1 à T3, P1 à P9


@dataclass(frozen=True)
class AirCalibration:
    t: tuple[int, int, int]
    p: tuple[int, int, int, int, int, int, int, int, int]


# Exemple de la fiche technique Bosch : doit donner 25,08 °C et 1006,53 hPa
DATASHEET_EXAMPLE = AirCalibration((27504, 26435, -1000), (36477, -10685, 3024, 2855, 140, -7, 15500, -14600, 6000))
DATASHEET_ADC_T = 519888
DATASHEET_ADC_P = 415148


def parse_calibration(text_hex: str) -> AirCalibration:
    raw = bytes.fromhex(text_hex)
    if len(raw) != 24:
        raise ValueError("coefficients du capteur d'air incomplets")
    values = struct.unpack(_CALIBRATION_FORMAT, raw)
    return AirCalibration(values[:3], values[3:])


def encode_calibration(calibration: AirCalibration) -> str:
    return struct.pack(_CALIBRATION_FORMAT, *calibration.t, *calibration.p).hex().upper()


def encode_reading(adc_t: int, adc_p: int) -> str:
    """Registres 0xF7 à 0xFC tels que le capteur les envoie : pression puis température, sur 20 bits."""
    def three_bytes(value: int) -> bytes:
        return bytes(((value >> 12) & 0xFF, (value >> 4) & 0xFF, (value & 0x0F) << 4))
    return (three_bytes(adc_p) + three_bytes(adc_t)).hex().upper()


def compensate(calibration: AirCalibration, reading_hex: str) -> tuple[float, float]:
    """(température en °C, pression en hPa), formules de la fiche technique Bosch."""
    raw = bytes.fromhex(reading_hex)
    if len(raw) != 6:
        raise ValueError("mesure du capteur d'air incomplète")
    adc_p = (raw[0] << 12) | (raw[1] << 4) | (raw[2] >> 4)
    adc_t = (raw[3] << 12) | (raw[4] << 4) | (raw[5] >> 4)
    t1, t2, t3 = calibration.t
    p1, p2, p3, p4, p5, p6, p7, p8, p9 = calibration.p

    var1 = (adc_t / 16384.0 - t1 / 1024.0) * t2
    var2 = (adc_t / 131072.0 - t1 / 8192.0) ** 2 * t3
    t_fine = var1 + var2
    temperature = t_fine / 5120.0

    var1 = t_fine / 2.0 - 64000.0
    var2 = var1 * var1 * p6 / 32768.0
    var2 = var2 + var1 * p5 * 2.0
    var2 = var2 / 4.0 + p4 * 65536.0
    var1 = (p3 * var1 * var1 / 524288.0 + p2 * var1) / 524288.0
    var1 = (1.0 + var1 / 32768.0) * p1
    if var1 == 0.0:
        raise ValueError("coefficients du capteur d'air invalides")
    pressure = 1048576.0 - adc_p
    pressure = (pressure - var2 / 4096.0) * 6250.0 / var1
    var1 = p9 * pressure * pressure / 2147483648.0
    var2 = pressure * p8 / 32768.0
    pressure = pressure + (var1 + var2 + p7) / 16.0
    return temperature, pressure / 100.0
