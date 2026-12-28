"""Montage et câblage : plan de montage modifiable, schéma qui s'y adapte et contrôle du montage."""
from __future__ import annotations

import html
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QByteArray, QObject, QSize, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtSvgWidgets import QSvgWidget
from PySide6.QtWidgets import (
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import FIRMWARE_VERSION, flasher
from ..installation import (
    AIR_SENSORS,
    AIR_VCC,
    ARDYNO_INPUTS,
    LAMBDA_SENSORS,
    TEMP_SENSORS,
    CABLES,
    ENGINES,
    PRESET_MAGNETS,
    PRESETS,
    PULLUP_TARGETS,
    ROLLER_SENSORS,
    ROLLER_SUPPLIES,
    SHIELDS,
    SPARK_PICKUPS,
    SPARK_SUPPLIES,
    Finding,
    Installation,
    apply_fix,
    check_plan,
    d3_levels,
    ground_plan,
    ohms_text,
    preset,
    volts,
)
from ..link import available_ports
from ..plan_history import PlanHistory, changes, changes_since_check, restore, snapshot
from ..processing import RunRecorder
from . import theme
from .ardyno_schema import ardyno_svg
from .context import AppContext
from .page_settings import _double, _integer, _NoWheelCombo
from .widgets import card, page_header, set_chip


def firmware_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "firmware" / "BancPuissance_UNO"
    return Path(__file__).resolve().parents[3] / "firmware" / "BancPuissance_UNO"


class _FlashSignals(QObject):
    progress = Signal(int, str)
    finished = Signal(bool, str)


class FlashDialog(QDialog):
    """Téléverse le firmware fourni avec le logiciel, dans un thread pour garder la fenêtre vivante."""

    def __init__(self, ctx: AppContext, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.running = False
        self.setWindowTitle("Téléverser le firmware")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        intro = QLabel(f"Installe le firmware {FIRMWARE_VERSION} sur UNO R3 uniquement. Pour la R4 Minima, ouvrir BancPuissance_UNO.ino dans Arduino IDE. "
                       "Les capteurs peuvent rester branchés.")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.port_combo = QComboBox()
        self.ports = {port.device: port for port in available_ports()}
        for port in self.ports.values():
            self.port_combo.addItem(port.label, port.device)
        layout.addWidget(self.port_combo)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        layout.addWidget(self.bar)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setObjectName("Muted")
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.close_button = QPushButton("Fermer")
        self.close_button.clicked.connect(self.accept)
        self.start_button = QPushButton("Téléverser")
        self.start_button.setProperty("kind", "primary")
        self.start_button.clicked.connect(self.start)
        buttons.addWidget(self.close_button)
        buttons.addWidget(self.start_button)
        layout.addLayout(buttons)

        self.signals = _FlashSignals(self)
        self.signals.progress.connect(self._on_progress)
        self.signals.finished.connect(self._on_finished)
        if self.port_combo.count() == 0:
            self.status.setText("Aucun port série : branchez l'UNO en USB, puis rouvrez cette fenêtre.")
            self.start_button.setEnabled(False)
        self.port_combo.currentIndexChanged.connect(self._port_changed)
        self._port_changed()

    def _port_changed(self, *_args) -> None:
        """La R4 est reconnue à son identifiant USB : ce téléversement-ci ne marche que sur une R3."""
        port = self.ports.get(self.port_combo.currentData())
        if port is None:
            return
        self.start_button.setEnabled(not port.is_r4)
        self.status.setText("Carte R4 reconnue : ouvrez BancPuissance_UNO.ino (bouton « Sources ») dans Arduino IDE, "
                            "choisissez votre carte R4 et son port, puis téléversez." if port.is_r4 else "")

    def start(self) -> None:
        if self.ctx.recorder.state == RunRecorder.RECORDING:
            QMessageBox.information(self, "Tir en cours", "Arrêtez d'abord le tir en cours.")
            return
        # Le port ne peut servir qu'à un seul usage à la fois
        if self.ctx.link.connected:
            self.ctx.link.disconnect()
            self.ctx.link_changed.emit()
        self.running = True
        self.start_button.setEnabled(False)
        self.close_button.setEnabled(False)
        self.port_combo.setEnabled(False)
        device = self.port_combo.currentData()
        threading.Thread(target=self._work, args=(device,), name="televersement", daemon=True).start()

    def _work(self, device: str) -> None:
        try:
            image = flasher.parse_intel_hex(flasher.firmware_hex_path().read_text(encoding="ascii"))
            chip = flasher.flash_image(device, image, self.signals.progress.emit)
            self.signals.finished.emit(True, f"Firmware {FIRMWARE_VERSION} installé et vérifié ({chip}). "
                                             "Vous pouvez vous connecter depuis le tableau de bord.")
        except flasher.FlashError as exc:
            self.signals.finished.emit(False, str(exc))
        except Exception as exc:
            logging.exception("Échec du téléversement")
            self.signals.finished.emit(False, f"Erreur inattendue : {exc}")

    def _on_progress(self, percent: int, text: str) -> None:
        self.bar.setValue(percent)
        self.status.setText(text)

    def _on_finished(self, success: bool, message: str) -> None:
        self.running = False
        self.status.setText(message)
        self.status.setStyleSheet(f"color: {theme.OK if success else theme.ERROR};")
        self.close_button.setEnabled(True)
        self.port_combo.setEnabled(True)
        self.start_button.setEnabled(not success)
        if success:
            self.bar.setValue(100)

    def reject(self) -> None:
        if not self.running:
            super().reject()


# --- Schéma ---------------------------------------------------------------------

UNO_GROUND = "#5FD0C5"
SUPPLY_SHORT = {"secteur": "secteur", "batterie": "batterie", "moto": "mobylette", "uno": "UNO"}
ISOLATED_GROUND = "#B48EF0"

# Position des repères numérotés sur le schéma, par composant
ANCHORS = {
    "pickup": (40, 222), "r1": (175, 232), "r3": (325, 232), "zener": (226, 342), "transistor": (462, 236),
    "opto": (605, 104), "r2": (474, 77), "r4": (752, 93), "iso_supply": (255, 22), "gnd_spark": (640, 430),
    "d2": (846, 240), "d3": (846, 440), "uno": (1060, 170), "usb": (1060, 104), "air": (1060, 420),
    "temperature": (1060, 200), "lambda": (1060, 222),
    "sensor": (40, 512), "supply12": (210, 490), "pullup": (332, 506), "divider": (425, 548),
    "gnd_roller": (700, 630), "gnd_star": (1060, 524),
}


def wiring_svg(inst: Installation | None = None, markers: dict[str, list[tuple[int, str]]] | None = None,
               grounds: bool = False) -> str:
    """Schéma de câblage du montage décrit : valeurs, variantes et repères des problèmes."""
    inst = inst or Installation()
    markers = markers or {}
    if inst.ardyno:
        return ardyno_svg(inst, markers, grounds, UNO_GROUND)
    t = theme
    uno_net = UNO_GROUND if grounds else t.MUTED
    iso_net = ISOLATED_GROUND if grounds else t.MUTED
    spark_net = iso_net if inst.spark_isolated else uno_net
    gnd_width = 2.6 if grounds else 1.6
    wire = f'stroke="{t.TEXT}" stroke-width="1.6" fill="none"'
    box = f'fill="{t.RAISED}" stroke="{t.MUTED}" stroke-width="1.4"'
    missing_box = f'fill="none" stroke="{t.FAINT}" stroke-width="1.2" stroke-dasharray="4 3"'

    def ground(color: str, dashed: bool = False) -> str:
        dash = ' stroke-dasharray="7 5"' if dashed else ""
        return f'stroke="{color}" stroke-width="{gnd_width}" fill="none"{dash}'

    def text(x, y, value, size=13, color=t.TEXT, anchor="start", weight="400"):
        return (f'<text x="{x}" y="{y}" font-family="Segoe UI" font-size="{size}" fill="{color}" '
                f'text-anchor="{anchor}" font-weight="{weight}">{html.escape(str(value))}</text>')

    def resistor(x, y, name, ohms, vertical=False):
        value = ohms_text(ohms)
        value_color = t.FAINT if ohms <= 0 else t.BRASS
        style = missing_box if ohms <= 0 else box
        if vertical:
            return (f'<rect x="{x - 9}" y="{y}" width="18" height="46" {style}/>'
                    + text(x + 15, y + 19, name, 12.5) + text(x + 15, y + 35, value, 12.5, value_color))
        return (f'<rect x="{x}" y="{y - 9}" width="50" height="18" {style}/>'
                + text(x + 25, y - 15, name, 12.5, anchor="middle")
                + text(x + 25, y + 26, value, 12.5, value_color, "middle"))

    def dot(x, y, color=t.TEXT):
        return f'<circle cx="{x}" cy="{y}" r="3.2" fill="{color}"/>'

    def cross(x, y):
        return (f'<path d="M{x - 7} {y - 7} L{x + 7} {y + 7} M{x + 7} {y - 7} L{x - 7} {y + 7}" '
                f'stroke="{t.ERROR}" stroke-width="2.6"/>')

    parts = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1120 640">']

    # UNO
    parts.append('<rect x="880" y="70" width="210" height="500" rx="10" fill="#10302F" stroke="#3E8E89" stroke-width="2"/>')
    parts.append(text(985, 104, "Arduino UNO", 17, "#BEE9E6", "middle", "600"))
    parts.append(text(985, 124, "USB vers le PC", 12, "#7FBFBA", "middle"))
    for label, y in (("+5V", 170), ("D2 (INT0)", 262), ("D3 (INT1)", 462), ("GND", 524)):
        parts.append(f'<rect x="874" y="{y - 7}" width="14" height="14" fill="#1B4744" stroke="#3E8E89"/>')
        parts.append(text(898, y + 5, label, 13.5, "#D8F2F0", weight="600"))
    parts.append(text(985, 340, "D5 → D2 et D6 → D3", 12, "#7FBFBA", "middle"))
    parts.append(text(985, 356, "pour l'autotest", 12, "#7FBFBA", "middle"))
    if inst.air_sensor == "aucun":
        parts.append(text(985, 400, "A4 SDA · A5 SCL :", 12, "#7FBFBA", "middle"))
        parts.append(text(985, 416, "capteur d'air facultatif", 12, "#7FBFBA", "middle"))
    else:
        parts.append(text(985, 400, "Capteur d'air : SDA A4, SCL A5", 12, "#BEE9E6", "middle"))
        parts.append(text(985, 416, f"alimenté en {AIR_VCC[inst.air_vcc].split(' de ')[0]}", 12,
                          "#7FBFBA", "middle"))

    temp_on, lambda_on = inst.engine_temp_sensor != "aucun", inst.lambda_sensor != "aucun"
    parts.append(text(985, 205, "MAX6675 : CS D8, SCK D9, SO D10" if temp_on else "D8 à D10 : thermocouple",
                      12, "#BEE9E6" if temp_on else "#7FBFBA", "middle"))
    parts.append(text(985, 221, "Sonde lambda : sortie sur A0" if lambda_on else "A0 : sonde lambda",
                      12, "#BEE9E6" if lambda_on else "#7FBFBA", "middle"))

    # Étage bougie
    parts.append(text(30, 40, "Étage bougie", 16, t.RPM, weight="600"))
    parts.append(f'<path d="M78 262 a32 32 0 1 1 -22 -30" stroke="{t.RPM}" stroke-width="3" fill="none"/>')
    first, second = (("Pince sur le", "fil de bougie") if inst.spark_pickup == "pince"
                     else ("Fil primaire", "de la bobine"))
    parts.append(text(62, 318, first, 12, t.MUTED, "middle"))
    parts.append(text(62, 334, second, 12, t.MUTED, "middle"))
    parts.append(f'<path d="M90 262 H150" {wire}/>')
    parts.append(resistor(150, 262, "R1", inst.r1_ohm))
    parts.append(f'<path d="M200 262 H300" {wire}/>' + dot(250, 262))
    parts.append(resistor(300, 262, "R3", inst.r3_ohm))
    parts.append(f'<path d="M350 262 H402" {wire}/>')

    # Zener
    parts.append(f'<path d="M250 262 V330" {wire}/>')
    zener_style = (f'stroke="{t.TEXT}" stroke-width="1.6" fill="{t.RAISED}"' if inst.zener_v > 0
                   else f'stroke="{t.FAINT}" stroke-width="1.2" fill="none" stroke-dasharray="3 3"')
    parts.append(f'<path d="M238 330 L262 330 M250 330 L238 354 L262 354 Z" {zener_style}/>')
    parts.append(f'<path d="M250 354 V430" {wire}/>')
    parts.append(text(270, 340, "Zener", 12.5))
    parts.append(text(270, 356, volts(inst.zener_v) if inst.zener_v > 0 else "absente", 12.5,
                      t.BRASS if inst.zener_v > 0 else t.FAINT))

    # Transistor NPN
    parts.append(f'<circle cx="420" cy="262" r="28" fill="{t.RAISED}" stroke="{t.MUTED}" stroke-width="1.4"/>')
    parts.append(f'<path d="M402 244 V280" stroke="{t.TEXT}" stroke-width="2.6"/>')
    parts.append(f'<path d="M402 254 L432 236" {wire}/>')
    parts.append(f'<path d="M402 270 L432 288" {wire}/>')
    parts.append(f'<path d="M432 288 L422 287 L427 279 Z" fill="{t.TEXT}"/>')
    parts.append(text(424, 312, "2N2222", 12.5, anchor="end"))
    parts.append(f'<path d="M432 236 V190 H530" {wire}/>')
    parts.append(f'<path d="M432 288 V430" {wire}/>')

    # Masse de l'étage bougie, et son lien éventuel avec celle de l'UNO
    parts.append(f'<path d="M90 276 H110 V430 H560" {ground(spark_net)}/>')
    parts.append(dot(250, 430) + dot(432, 430))
    parts.append(text(115, 450, "Masse isolée de l'étage bougie" if inst.spark_isolated
                      else "Masse de l'étage bougie", 12, t.MUTED))
    if inst.spark_gnd_tied and inst.spark_isolated:
        parts.append(f'<path d="M560 430 H730" {ground(t.ERROR, dashed=True)}/>' + cross(645, 430))
        parts.append(text(575, 418, "Ce fil court-circuite l'isolation", 12, t.ERROR))
    elif inst.spark_gnd_tied:
        parts.append(f'<path d="M560 430 H730" {ground(uno_net)}/>' + dot(730, 430, uno_net))
        parts.append(text(575, 418, "Reliée au GND de l'UNO", 12, t.MUTED))
    elif not inst.spark_isolated:
        parts.append(f'<path d="M560 430 H730" {ground(t.ERROR, dashed=True)}/>' + cross(645, 430))
        parts.append(text(575, 418, "Masse manquante : à relier au GND", 12, t.ERROR))
    else:
        parts.append(text(575, 418, "Non reliée à l'UNO : correct", 12, t.OK))

    # Optocoupleur
    opto_box = box if inst.opto_used else missing_box
    parts.append(f'<rect x="530" y="120" width="150" height="100" rx="5" {opto_box}/>')
    parts.append(text(605, 238, "PC817" if inst.opto_used else "Pas d'optocoupleur", 13, anchor="middle",
                      weight="600"))
    if inst.opto_used:
        parts.append(f'<path d="M565 145 V160 M553 160 H577 L565 178 Z M553 178 H577 M565 178 V190" stroke="{t.TEXT}" stroke-width="1.5" fill="none"/>')
        parts.append(f'<path d="M586 160 l10 6 M586 172 l10 6" stroke="{t.BRASS}" stroke-width="1.5"/>')
        parts.append(f'<path d="M620 150 V190 M620 160 L650 145 M620 180 L650 195" stroke="{t.TEXT}" stroke-width="1.6" fill="none"/>')
        parts.append(f'<path d="M650 195 L642 193 L646 186 Z" fill="{t.TEXT}"/>')
        parts.append(text(540, 142, "1", 12, t.MUTED) + text(540, 202, "2", 12, t.MUTED))
        if inst.opto_pinout_pdf:
            parts.append(text(664, 140, "3", 12, t.ERROR, weight="700") + text(664, 190, "4", 12, t.ERROR, weight="700"))
            parts.append(text(605, 254, "3 et 4 inversées", 12, t.ERROR, "middle", "600"))
        else:
            parts.append(text(664, 140, "4", 12, t.BRASS, weight="700") + text(664, 190, "3", 12, t.BRASS, weight="700"))
    parts.append(f'<path d="M530 145 H565 M530 190 H565" {wire}/>')
    parts.append(f'<path d="M650 145 H680 M650 195 H680" {wire}/>')

    # Alimentation de la LED
    parts.append(f'<path d="M500 145 H530" {wire}/>')
    parts.append(f'<path d="M500 145 V100" {wire}/>')
    parts.append(resistor(500, 54, "R2", inst.r2_ohm, vertical=True))
    parts.append(f'<path d="M500 54 V30" {wire}/>')
    supply_label = {"uno": "+5 V de l'UNO (n'isole rien)", "pile": "+5 V isolé : pile 9 V + 78L05",
                    "b0505s": "+5 V isolé : convertisseur B0505S"}[inst.spark_supply]
    parts.append(text(470, 22, supply_label, 12.5, t.BRASS if inst.spark_isolated else t.WARN, "end"))
    parts.append(f'<path d="M470 30 H530" stroke="{t.MUTED}" stroke-width="1.6" fill="none"/>')

    # Sortie vers D2
    parts.append(f'<path d="M680 145 H780 V262 H874" {wire}/>' + dot(780, 145))
    parts.append(f'<path d="M780 145 V116" {wire}/>')
    parts.append(resistor(780, 70, "R4", inst.r4_ohm, vertical=True))
    parts.append(f'<path d="M780 70 V50 H850 V170 H874" {wire}/>')
    parts.append(f'<path d="M680 195 H730 V524 H874" {ground(uno_net)}/>')
    if inst.spark_pin == "D3":
        parts.append(text(870, 284, "Votre signal est sur la pin 3 :", 12.5, t.ERROR, "end", "600"))
        parts.append(text(870, 300, "le déplacer sur D2", 12.5, t.ERROR, "end", "600"))
    else:
        parts.append(text(870, 284, "D2, pas la pin 3", 12.5, t.FAINT, "end"))

    # Légende des masses
    if grounds:
        parts.append(f'<path d="M480 336 H520" stroke="{UNO_GROUND}" stroke-width="3"/>')
        parts.append(text(528, 341, "Masse de l'UNO", 12, UNO_GROUND))
        if inst.spark_isolated:
            parts.append(f'<path d="M480 358 H520" stroke="{ISOLATED_GROUND}" stroke-width="3"/>')
            parts.append(text(528, 363, "Masse isolée, à garder séparée", 12, ISOLATED_GROUND))

    # Étage rouleau
    sensor = inst.sensor
    name, _, kind = sensor.label.partition(" (")
    parts.append(text(30, 500, "Étage rouleau", 16, t.SPEED, weight="600"))
    parts.append(f'<rect x="60" y="520" width="150" height="96" rx="6" {box}/>')
    parts.append(text(135, 544, name, 14 if len(name) < 13 else 11.5, anchor="middle", weight="600"))
    parts.append(text(135, 562, kind.rstrip(")"), 11.5, t.MUTED, "middle"))
    for index, line in enumerate(part.strip() for part in sensor.wires.split("·")):
        parts.append(text(135, 580 + 13 * index, line[:28], 10.5, t.MUTED, "middle"))
    parts.append(text(135, 634, f"à {inst.gap_mm:g} mm, portée {sensor.range_mm:g} mm".replace(".", ","), 11,
                      t.MUTED, "middle"))
    parts.append(f'<path d="M210 545 H300" {wire}/>')
    parts.append(f'<path d="M245 545 V518" {wire}/>' + dot(245, 545))
    parts.append(f'<circle cx="245" cy="513" r="5" fill="none" stroke="{t.BRASS}" stroke-width="1.6"/>')
    supply_text = ("+5 V de l'UNO" if inst.roller_supply == "uno" else
                   f"+{inst.roller_supply_v:g} V {SUPPLY_SHORT[inst.roller_supply]}")
    parts.append(text(286, 500, supply_text.replace(".", ","), 12, t.BRASS, "end"))

    # Résistance de rappel
    parts.append(f'<path d="M300 545 V540" {wire}/>')
    pullup_style = box if inst.pullup_ohm > 0 else missing_box
    parts.append(f'<rect x="291" y="494" width="18" height="46" {pullup_style}/>')
    parts.append(text(318, 515, ohms_text(inst.pullup_ohm), 12.5, t.BRASS if inst.pullup_ohm > 0 else t.FAINT))
    if inst.pullup_ohm > 0 and inst.pullup_to == "5v":
        parts.append(text(318, 531, "vers le 5 V UNO", 11, t.MUTED))
    parts.append(f'<path d="M300 494 V470 H372 V575" {wire}/>' + dot(372, 575))

    # Signal et pont diviseur
    shielded = inst.roller_cable.startswith("blinde")
    if shielded:
        bad_shield = inst.roller_cable == "blinde2"
        parts.append(f'<rect x="216" y="565" width="148" height="20" rx="10" fill="none" '
                     f'stroke="{t.ERROR if bad_shield else t.FAINT}" stroke-width="1.2" stroke-dasharray="5 3"/>')
        parts.append(text(290, 600, "tresse aux 2 bouts" if bad_shield else "blindé, tresse côté UNO", 10.5,
                          t.ERROR if bad_shield else t.FAINT, "middle"))
    parts.append(f'<path d="M210 575 H400" {wire}/>')
    if inst.divider_top_ohm > 0:
        parts.append(resistor(400, 575, "Pont haut", inst.divider_top_ohm))
    else:
        parts.append(f'<path d="M400 575 H450" {wire}/>' + text(425, 560, "liaison directe", 11.5, t.FAINT,
                                                                   "middle"))
    parts.append(f'<path d="M450 575 H660 V462 H874" {wire}/>')
    rest, active = d3_levels(inst)
    parts.append(text(390, 522, f"D3 : {volts(rest)} au repos, {volts(active)} capteur actif", 11.5,
                      t.ERROR if max(rest, active) > 5.5 or max(rest, active) < 3.0 or min(rest, active) > 1.5
                      else t.MUTED))
    if inst.divider_bottom_ohm > 0:
        parts.append(dot(560, 575) + f'<path d="M560 575 V586" {wire}/>')
        parts.append(f'<rect x="551" y="586" width="18" height="30" {box}/>')
        parts.append(text(576, 605, ohms_text(inst.divider_bottom_ohm), 12.5))
        parts.append(f'<path d="M560 616 V630 H840 V524 H874" {ground(uno_net)}/>')
    else:
        parts.append(f'<path d="M560 630 H840 V524 H874" {ground(uno_net)}/>')

    # Masse du capteur
    if inst.roller_gnd_tied or inst.roller_supply == "uno":
        parts.append(f'<path d="M210 600 H225 V630 H560" {ground(uno_net)}/>')
        parts.append(text(578, 622, "Masse commune avec l'alimentation" if inst.roller_supply != "uno"
                          else "Masse du capteur sur le GND de l'UNO", 12, t.MUTED))
    else:
        parts.append(f'<path d="M210 600 H225 V630 H500" {ground(t.MUTED)}/>')
        parts.append(f'<path d="M500 630 H560" {ground(t.ERROR, dashed=True)}/>' + cross(530, 630))
        parts.append(text(578, 622, "Masse du capteur non reliée", 12, t.ERROR, weight="600"))

    # Repères numérotés des problèmes
    for anchor, items in markers.items():
        x, y = ANCHORS.get(anchor, ANCHORS["uno"])
        for index, (number, level) in enumerate(items):
            color = t.ERROR if level == "error" else t.WARN
            cx = x + index * 24
            parts.append(f'<circle cx="{cx}" cy="{y}" r="11" fill="{color}" stroke="{t.BG}" stroke-width="2"/>')
            parts.append(text(cx, y + 4.5, number, 12.5, "#17140A", "middle", "700"))
    parts.append('</svg>')
    return "".join(parts)


def number_findings(findings: list[Finding]) -> tuple[list[int | None], dict[str, list[tuple[int, str]]]]:
    """Un numéro par erreur ou avertissement situé sur le schéma, et les repères à y dessiner."""
    numbers: list[int | None] = []
    markers: dict[str, list[tuple[int, str]]] = {}
    count = 0
    for finding in findings:
        if finding.level in ("error", "warn") and finding.anchor in ANCHORS:
            count += 1
            numbers.append(count)
            markers.setdefault(finding.anchor, []).append((count, finding.level))
        else:
            numbers.append(None)
    return numbers, markers


# --- Éditeur du plan ------------------------------------------------------------

E12 = [0, 100, 220, 330, 470, 680, 1000, 1500, 2200, 3300, 4700, 6800, 10_000, 22_000, 33_000, 47_000, 68_000,
       100_000, 220_000, 470_000]


def parse_ohms(text: str) -> float | None:
    """« 2,2k », « 2.2 kΩ », « 330 », « absente » : la valeur en ohms, ou None si illisible."""
    value = text.strip().lower().replace(",", ".").replace("ω", "").replace("ohms", "").replace("ohm", "")
    value = value.replace(" ", "")
    if value in ("", "0", "absente", "aucune", "-"):
        return 0.0
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([km]?)(\d*)", value)
    if not match:
        return None
    number, unit, tail = match.groups()
    if tail and unit:  # notation 4k7
        number = f"{number}.{tail}"
    elif tail:
        return None
    factor = {"": 1.0, "k": 1e3, "m": 1e6}[unit]
    result = float(number) * factor
    return result if result <= 10e6 else None


class OhmsBox(_NoWheelCombo):
    """Valeur de résistance : liste des valeurs courantes, ou saisie libre (« 3,9k »)."""

    changed = Signal(float)

    def __init__(self) -> None:
        super().__init__()
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.setFixedWidth(120)
        for value in E12:
            self.addItem(ohms_text(value), float(value))
        self._value = 0.0
        self.activated.connect(self._commit)
        self.lineEdit().editingFinished.connect(self._commit)

    def value(self) -> float:
        return self._value

    def set_value(self, value: float) -> None:
        self._value = float(value)
        self.blockSignals(True)
        self.setEditText(ohms_text(value))
        self.blockSignals(False)

    def _commit(self, *_args) -> None:
        parsed = parse_ohms(self.currentText())
        if parsed is None:
            self.set_value(self._value)
            return
        if parsed != self._value:
            self._value = parsed
            self.changed.emit(parsed)
        self.set_value(parsed)


@dataclass
class FieldSpec:
    key: str  # attribut du plan, ou « cfg: » suivi d'un réglage
    label: str
    kind: str  # "choice", "bool", "ohms", "number", "int"
    choices: dict | None = None
    minimum: float = 0.0
    maximum: float = 0.0
    decimals: int = 0
    suffix: str = ""
    tip: str = ""
    visible: Callable[[Installation], bool] | None = None


def _engine_labels() -> dict:
    return {key: label for key, (label, _) in ENGINES.items()}


def _classic(inst: Installation) -> bool:
    """Champs du montage à transistor et optocoupleur, sans objet avec la carte ardyno."""
    return not inst.ardyno


SECTIONS: list[tuple[str, list[FieldSpec]]] = [
    ("Carte", [
        FieldSpec("shield", "Carte utilisée", "choice", SHIELDS,
                  tip="En automatique, le firmware 2.4 reconnaît la carte ardyno à la connexion et choisit les "
                      "bonnes entrées. Imposez le choix si la détection se trompe."),
        FieldSpec("ardyno_input", "Signal du moteur", "choice", ARDYNO_INPUTS, visible=lambda i: i.ardyno),
    ]),
    ("Bougie", [
        FieldSpec("spark_pickup", "Capteur d'allumage", "choice", SPARK_PICKUPS, visible=_classic),
        FieldSpec("spark_pin", "Signal relié à", "choice", {"D2": "D2 (correct)", "D3": "Pin 3, comme le schéma du PDF"},
                  visible=_classic),
        FieldSpec("opto_used", "Optocoupleur PC817 présent", "bool", visible=_classic),
        FieldSpec("opto_pinout_pdf", "Broches 3 et 4 câblées selon les numéros du PDF", "bool",
                  tip="Le schéma du PDF inverse le collecteur (4) et l'émetteur (3).", visible=lambda i: _classic(i) and i.opto_used),
        FieldSpec("r1_ohm", "R1, en série avec la pince", "ohms", visible=_classic),
        FieldSpec("zener_v", "Zener (0 si absente)", "number", minimum=0, maximum=24, decimals=1, suffix="V",
                  visible=_classic),
        FieldSpec("r3_ohm", "R3, base du 2N2222", "ohms", visible=_classic),
        FieldSpec("r2_ohm", "R2, LED du PC817", "ohms", visible=lambda i: _classic(i) and i.opto_used),
        FieldSpec("r4_ohm", "R4, rappel de D2 au 5 V", "ohms", visible=lambda i: _classic(i) and i.opto_used),
        FieldSpec("spark_supply", "Alimentation de l'étage", "choice", SPARK_SUPPLIES, visible=_classic),
        FieldSpec("spark_gnd_tied", "Masse de l'étage reliée au GND de l'UNO", "bool",
                  tip="À cocher avec le 5 V de l'UNO, à décocher avec une alimentation isolée.",
                  visible=_classic),
    ]),
    ("Rouleau", [
        FieldSpec("roller_sensor", "Capteur", "choice", {k: s.label for k, s in ROLLER_SENSORS.items()}),
        FieldSpec("roller_supply", "Alimentation du capteur", "choice", ROLLER_SUPPLIES),
        FieldSpec("roller_supply_v", "Tension d'alimentation", "number", minimum=3, maximum=48, decimals=1,
                  suffix="V", visible=lambda i: i.roller_supply != "uno"),
        FieldSpec("pullup_ohm", "Résistance de rappel", "ohms",
                  tip="Entre la sortie du capteur et le +. 0 si absente.", visible=_classic),
        FieldSpec("pullup_to", "Rappel relié", "choice", PULLUP_TARGETS,
                  visible=lambda i: _classic(i) and i.pullup_ohm > 0),
        FieldSpec("divider_top_ohm", "Pont : résistance en série", "ohms",
                  tip="Entre le capteur et D3. 0 pour une liaison directe.", visible=_classic),
        FieldSpec("divider_bottom_ohm", "Pont : résistance vers GND", "ohms", tip="De D3 à la masse. 0 si absente.",
                  visible=_classic),
        FieldSpec("cfg:pulses_per_rev", "Aimants (ou cibles) sur le rouleau", "int", minimum=1, maximum=60),
        FieldSpec("gap_mm", "Distance capteur - aimant", "number", minimum=0, maximum=50, decimals=1, suffix="mm"),
    ]),
    ("Masses", [
        FieldSpec("roller_gnd_tied", "− de l'alimentation du capteur relié au GND de l'UNO", "bool",
                  visible=lambda i: i.roller_supply != "uno"),
        FieldSpec("star_ground", "Masses en étoile : chacune revient par son fil au GND de l'UNO", "bool"),
        FieldSpec("roller_cable", "Câble du capteur rouleau", "choice", CABLES),
        FieldSpec("cable_near_ht", "Ce câble passe près du fil de bougie", "bool"),
        FieldSpec("uno_distance_cm", "Distance UNO - bougie", "number", minimum=0, maximum=1000, suffix="cm"),
        FieldSpec("plug_resistive", "Bougie à résistance (R) ou antiparasite", "bool"),
        FieldSpec("pc_on_mains", "PC branché sur le secteur pendant les tirs", "bool"),
        FieldSpec("usb_ferrite", "Ferrite sur le câble USB", "bool"),
    ]),
    ("Moteur", [
        FieldSpec("engine", "Moteur", "choice", _engine_labels()),
        FieldSpec("idle_rpm", "Ralenti attendu", "number", minimum=300, maximum=6000, suffix="tr/min"),
        FieldSpec("engine_max_rpm", "Régime maximal", "number", minimum=2000, maximum=25000, suffix="tr/min"),
        FieldSpec("bench_max_kmh", "Vitesse maximale sur le banc", "number", minimum=5, maximum=250, suffix="km/h"),
        FieldSpec("air_sensor", "Capteur d'air", "choice", AIR_SENSORS),
        FieldSpec("air_vcc", "Capteur d'air alimenté par", "choice", AIR_VCC,
                  visible=lambda i: i.air_sensor != "aucun"),
        FieldSpec("engine_temp_sensor", "Température moteur", "choice", TEMP_SENSORS,
                  tip="Thermocouple K sous la bougie, lu par un module MAX6675 (firmware 2.3)."),
        FieldSpec("lambda_sensor", "Sonde lambda large bande", "choice", LAMBDA_SENSORS,
                  tip="La sortie 0-5 V du contrôleur de sonde sur A0 (firmware 2.3). Vérifiez la droite "
                      "tension - AFR dans sa notice."),
        FieldSpec("lambda_v_low", "Point bas : tension", "number", minimum=0, maximum=5, decimals=2, suffix="V",
                  visible=lambda i: i.lambda_sensor == "autre"),
        FieldSpec("lambda_afr_low", "Point bas : AFR", "number", minimum=5, maximum=30, decimals=2,
                  visible=lambda i: i.lambda_sensor == "autre"),
        FieldSpec("lambda_v_high", "Point haut : tension", "number", minimum=0, maximum=5, decimals=2, suffix="V",
                  visible=lambda i: i.lambda_sensor == "autre"),
        FieldSpec("lambda_afr_high", "Point haut : AFR", "number", minimum=5, maximum=30, decimals=2,
                  visible=lambda i: i.lambda_sensor == "autre"),
    ]),
]

# Un changement de ces champs peut rendre les anti-rebonds inadaptés : ils sont alors réajustés tout seuls
ADAPTS_BLANKING = {"cfg:pulses_per_rev", "bench_max_kmh", "engine_max_rpm", "engine", "roller_sensor"}
# Un modèle remplace le câblage, pas ce qui décrit la mobylette et le banc
KEPT_BY_PRESET = ("shield_seen", "ardyno_input", "engine", "idle_rpm", "engine_max_rpm", "bench_max_kmh", "air_sensor", "air_vcc", "engine_temp_sensor",
                  "lambda_sensor", "lambda_v_low", "lambda_afr_low", "lambda_v_high", "lambda_afr_high", "uno_distance_cm",
                  "plug_resistive", "pc_on_mains")

LEVEL_COLORS = {"error": theme.ERROR, "warn": theme.WARN, "info": theme.SPEED, "ok": theme.OK}


class WiringPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self.inst = Installation.from_dict(ctx.cfg.installation)
        self._loading = False
        self._saving = False
        self.findings: list[Finding] = []
        self.history = PlanHistory()

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 16, 22, 16)
        root.setSpacing(10)
        header, _, _ = page_header("Montage et câblage",
                                   "Décrivez votre montage : le schéma et les contrôles s'adaptent tout seuls.")
        self.preset_combo = _NoWheelCombo()
        self.preset_combo.addItem("Partir d'un modèle...", "")
        for key, (label, _) in PRESETS.items():
            self.preset_combo.addItem(label, key)
        self.preset_combo.setToolTip("Remplace le câblage décrit par un montage type, à ajuster ensuite.")
        self.preset_combo.activated.connect(self._choose_preset)
        folder = QPushButton("Sources · UNO R4 / R3")
        folder.setProperty("kind", "ghost")
        folder.setToolTip("UNO R4 Minima : ouvrez le .ino avec Arduino IDE et sélectionnez UNO R4 Minima.")
        folder.clicked.connect(self._open_firmware)
        header.addWidget(folder)
        flash = QPushButton("Téléverser · UNO R3")
        flash.clicked.connect(self.open_flash_dialog)
        header.addWidget(flash)
        root.addLayout(header)

        # Bilan en une ligne et accès à la vérification guidée
        summary = QHBoxLayout()
        summary.setSpacing(8)
        self.chip_errors = QLabel()
        self.chip_warns = QLabel()
        summary.addWidget(self.chip_errors)
        summary.addWidget(self.chip_warns)
        self.summary_text = QLabel("")
        self.summary_text.setObjectName("Muted")
        self.summary_text.setWordWrap(True)
        summary.addWidget(self.summary_text, 1)
        guided = QPushButton("Vérification guidée du montage")
        guided.setProperty("kind", "primary")
        guided.setToolTip("Contrôle pas à pas avec mesures réelles : autotest, rouleau à la main, ralenti, gaz.")
        guided.clicked.connect(lambda: ctx.navigate.emit("troubleshoot"))
        summary.addWidget(guided)
        root.addLayout(summary)

        # Côte à côte sur un grand écran, l'un sous l'autre sur un petit
        body = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        body.setSpacing(12)
        self.body = body
        root.addLayout(body, 1)

        # Colonne de gauche : le plan
        editor_frame, editor_layout = card(None)
        self.editor_frame = editor_frame
        editor_frame.setFixedWidth(430)
        editor_head = QHBoxLayout()
        editor_title = QLabel("Mon montage")
        editor_title.setObjectName("CardTitle")
        editor_head.addWidget(editor_title)
        editor_head.addStretch(1)
        self.undo_button = QPushButton("Annuler")
        self.undo_button.setToolTip("Annuler la dernière modification du plan (Ctrl+Z)")
        self.redo_button = QPushButton("Rétablir")
        self.redo_button.setToolTip("Rétablir (Ctrl+Y)")
        for button, slot in ((self.undo_button, self.undo), (self.redo_button, self.redo)):
            button.setProperty("kind", "ghost")
            button.clicked.connect(slot)
            editor_head.addWidget(button)
        for keys, slot in (("Ctrl+Z", self.undo), ("Ctrl+Y", self.redo), ("Ctrl+Shift+Z", self.redo)):
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(slot)
        editor_head.addWidget(self.preset_combo)
        editor_layout.addLayout(editor_head)
        self.tabs = QTabWidget()
        self.widgets: dict[str, QWidget] = {}
        self.forms: dict[str, QFormLayout] = {}
        self.specs: dict[str, FieldSpec] = {}
        for title, specs in SECTIONS:
            page = QWidget()
            form = QFormLayout(page)
            form.setContentsMargins(2, 10, 2, 2)
            form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
            form.setHorizontalSpacing(12)
            form.setVerticalSpacing(8)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.FieldsStayAtSizeHint)
            form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
            for spec in specs:
                widget = self._make_widget(spec)
                self.widgets[spec.key] = widget
                self.forms[spec.key] = form
                self.specs[spec.key] = spec
                if spec.tip:
                    widget.setToolTip(spec.tip)
                if spec.kind == "bool":
                    form.addRow(widget)
                else:
                    label = QLabel(spec.label)
                    label.setWordWrap(True)
                    form.addRow(label, widget)
            self.tabs.addTab(page, title)
        editor_layout.addWidget(self.tabs)
        self.levels_label = QLabel("")
        self.levels_label.setObjectName("Faint")
        self.levels_label.setWordWrap(True)
        self.levels_label.setTextFormat(Qt.TextFormat.RichText)
        editor_layout.addWidget(self.levels_label)
        self.reviewed_check = QCheckBox("Ce plan décrit mon montage réel")
        self.reviewed_check.setToolTip("Cochée d'elle-même dès que vous modifiez le plan. L'assistant de dépannage "
                                       "classe les causes d'après ce plan : il doit être fidèle.")
        self.reviewed_check.setChecked(self.ctx.cfg.plan_reviewed)
        self.reviewed_check.toggled.connect(self._reviewed_toggled)
        editor_layout.addWidget(self.reviewed_check)
        # Ce qui a changé depuis la dernière vérification guidée réussie
        self.since_check = QWidget()
        since_layout = QHBoxLayout(self.since_check)
        since_layout.setContentsMargins(0, 0, 0, 0)
        self.since_label = QLabel("")
        self.since_label.setWordWrap(True)
        self.since_label.setTextFormat(Qt.TextFormat.RichText)
        since_layout.addWidget(self.since_label, 1)
        self.back_to_checked = QPushButton("Revenir au plan vérifié")
        self.back_to_checked.setProperty("kind", "ghost")
        self.back_to_checked.setToolTip("Remet le plan tel qu'il était lors de la dernière vérification réussie.")
        self.back_to_checked.clicked.connect(self.revert_to_checked)
        since_layout.addWidget(self.back_to_checked, 0, Qt.AlignmentFlag.AlignTop)
        self.since_check.hide()
        editor_layout.addWidget(self.since_check)
        editor_layout.addStretch(1)
        body.addWidget(editor_frame, 0)

        # Colonne de droite : schéma, contrôle, masses
        right = QVBoxLayout()
        right.setSpacing(12)
        body.addLayout(right, 1)

        schema_frame, schema_layout = card(None)
        schema_head = QHBoxLayout()
        title = QLabel("Schéma de votre montage")
        title.setObjectName("CardTitle")
        schema_head.addWidget(title)
        schema_head.addStretch(1)
        self.grounds_check = QCheckBox("Surligner les masses")
        self.grounds_check.toggled.connect(self._refresh_schema)
        schema_head.addWidget(self.grounds_check)
        schema_layout.addLayout(schema_head)
        self.svg = _AspectSvg(wiring_svg(self.inst), 1120, 640)
        schema_layout.addWidget(self.svg)
        right.addWidget(schema_frame)

        lower = QHBoxLayout()
        lower.setSpacing(12)
        right.addLayout(lower)
        checks_frame, checks_layout = card("Contrôle du montage")
        self.checks_box = QVBoxLayout()
        self.checks_box.setSpacing(8)
        checks_layout.addLayout(self.checks_box)
        checks_layout.addStretch(1)
        lower.addWidget(checks_frame, 3)

        grounds_frame, grounds_layout = card("Où relier les masses")
        self.grounds_label = QLabel("")
        self.grounds_label.setWordWrap(True)
        self.grounds_label.setTextFormat(Qt.TextFormat.RichText)
        self.grounds_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        grounds_layout.addWidget(self.grounds_label)
        grounds_layout.addStretch(1)
        lower.addWidget(grounds_frame, 2)

        self._load_widgets()
        self.refresh()
        ctx.config_changed.connect(self._external_change)
        ctx.link_changed.connect(self.refresh)
        ctx.wiring_changed.connect(self.refresh)

    def resizeEvent(self, event) -> None:
        narrow = self.width() < 1240
        direction = QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight
        if self.body.direction() != direction:
            self.body.setDirection(direction)
            if narrow:
                self.editor_frame.setMinimumWidth(0)
                self.editor_frame.setMaximumWidth(16_777_215)
            else:
                self.editor_frame.setFixedWidth(430)
        super().resizeEvent(event)

    # --- Champs -------------------------------------------------------------------

    def _make_widget(self, spec: FieldSpec) -> QWidget:
        if spec.kind == "choice":
            widget = _NoWheelCombo()
            for key, label in spec.choices.items():
                widget.addItem(label, key)
            widget.setFixedWidth(230)
            widget.currentIndexChanged.connect(lambda _i, s=spec, w=widget: self._changed(s, w.currentData()))
        elif spec.kind == "bool":
            widget = QCheckBox(spec.label)
            widget.toggled.connect(lambda value, s=spec: self._changed(s, bool(value)))
        elif spec.kind == "ohms":
            widget = OhmsBox()
            widget.changed.connect(lambda value, s=spec: self._changed(s, value))
        elif spec.kind == "int":
            widget = _integer(int(spec.minimum), int(spec.maximum), spec.suffix)
            widget.valueChanged.connect(lambda value, s=spec: self._changed(s, int(value)))
        else:
            widget = _double(spec.minimum, spec.maximum, spec.decimals, spec.suffix, 130)
            widget.valueChanged.connect(lambda value, s=spec: self._changed(s, float(value)))
        return widget

    def _value_of(self, key: str):
        if key.startswith("cfg:"):
            return getattr(self.ctx.cfg, key[4:])
        return getattr(self.inst, key)

    def _load_widgets(self) -> None:
        self._loading = True
        try:
            for key, widget in self.widgets.items():
                value = self._value_of(key)
                if isinstance(widget, OhmsBox):
                    widget.set_value(value)
                elif isinstance(widget, QComboBox):
                    widget.setCurrentIndex(max(widget.findData(value), 0))
                elif isinstance(widget, QCheckBox):
                    widget.setChecked(bool(value))
                else:
                    widget.setValue(value)
        finally:
            self._loading = False

    def _state(self) -> dict:
        self.ctx.cfg.installation = self.inst.to_dict()
        return snapshot(self.ctx.cfg)

    def _remember(self, key: str = "") -> None:
        self.history.push(self._state(), key, time.monotonic())

    def _changed(self, spec: FieldSpec, value) -> None:
        if self._loading:
            return
        self._remember(spec.key)
        cfg = self.ctx.cfg
        if spec.key.startswith("cfg:"):
            setattr(cfg, spec.key[4:], value)
        else:
            setattr(self.inst, spec.key, value)
        if spec.key == "engine":
            cfg.sparks_per_rev = ENGINES[value][1]
        messages = self._adapt_settings() if spec.key in ADAPTS_BLANKING else []
        self._save()
        self.refresh()
        if messages:
            self.ctx.toast.emit("Réglage adapté au montage : " + " ; ".join(messages))

    def _adapt_settings(self) -> list[str]:
        """Les anti-rebonds suivent le montage : nombre d'aimants, vitesse et régime maximaux."""
        messages = []
        for finding in check_plan(self.inst, self.ctx.cfg):
            if finding.fix in ("blanking_r", "blanking_b") and finding.level == "error":
                messages.append(apply_fix(finding.fix, self.inst, self.ctx.cfg))
        return messages

    def _reviewed_toggled(self, checked: bool) -> None:
        if self._loading:
            return
        self.ctx.cfg.plan_reviewed = bool(checked)
        self._save()

    def _save(self) -> None:
        cfg = self.ctx.cfg
        cfg.installation = self.inst.to_dict()
        if not cfg.plan_reviewed and self.sender() is not self.reviewed_check:
            # Modifier le plan, c'est décrire son montage
            cfg.plan_reviewed = True
            self._loading = True
            self.reviewed_check.setChecked(True)
            self._loading = False
        self._saving = True
        try:
            self.ctx.save_config()
        finally:
            self._saving = False

    def _external_change(self) -> None:
        """Les Réglages ont pu changer le nombre d'aimants ou les étincelles par tour."""
        if self._saving:
            return
        self.inst = Installation.from_dict(self.ctx.cfg.installation)
        self._load_widgets()
        self._loading = True
        self.reviewed_check.setChecked(self.ctx.cfg.plan_reviewed)
        self._loading = False
        self.refresh()

    def _choose_preset(self, index: int) -> None:
        key = self.preset_combo.itemData(index)
        self.preset_combo.setCurrentIndex(0)
        if not key:
            return
        answer = QMessageBox.question(self, "Partir d'un modèle",
                                      f"Remplacer le câblage décrit par « {PRESETS[key][0]} » ?\n\n"
                                      "Le moteur, la vitesse maximale et le capteur d'air sont conservés.")
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.apply_preset(key)

    def apply_preset(self, key: str) -> None:
        self._remember()
        fresh = preset(key)
        for name in KEPT_BY_PRESET:
            setattr(fresh, name, getattr(self.inst, name))
        self.inst = fresh
        if key in PRESET_MAGNETS:
            self.ctx.cfg.pulses_per_rev = PRESET_MAGNETS[key]
        messages = self._adapt_settings()
        self._save()
        self._load_widgets()
        self.refresh()
        self.ctx.toast.emit(f"Modèle appliqué : {PRESETS[key][0]}" + (" ; " + " ; ".join(messages) if messages else ""))

    def undo(self) -> None:
        current = self._state()
        state = self.history.undo(current)
        if state is not None:
            self._set_state(state, "Annulé", current)

    def redo(self) -> None:
        current = self._state()
        state = self.history.redo(current)
        if state is not None:
            self._set_state(state, "Rétabli", current)

    def revert_to_checked(self) -> None:
        plan = (self.ctx.cfg.last_check or {}).get("plan")
        if not plan:
            return
        self._remember()
        current = self._state()
        state = dict(current)
        state.update({k: v for k, v in plan.items() if k in current})
        self._set_state(state, "Plan vérifié remis", current)

    def _set_state(self, state: dict, verb: str, before: dict) -> None:
        restore(self.ctx.cfg, state)
        self.inst = Installation.from_dict(self.ctx.cfg.installation)
        self._save()
        self._load_widgets()
        self.refresh()
        done = changes(before, state)
        self.ctx.toast.emit(f"{verb} : " + (" ; ".join(done[:3]) + (" ..." if len(done) > 3 else "")
                                            if done else "aucun changement"))

    # --- Affichage ---------------------------------------------------------------

    def refresh(self) -> None:
        for key, spec in self.specs.items():
            if spec.visible is not None:
                self.forms[key].setRowVisible(self.widgets[key], spec.visible(self.inst))
        ardyno = self.inst.ardyno
        self.tabs.setTabVisible(1, not ardyno)  # l'ardyno remplace tout l'étage bougie
        self.findings = check_plan(self.inst, self.ctx.cfg)
        errors = sum(f.level == "error" for f in self.findings)
        warns = sum(f.level == "warn" for f in self.findings)
        set_chip(self.chip_errors, f"{errors} erreur{'s' if errors > 1 else ''}", theme.ERROR if errors else theme.OK)
        set_chip(self.chip_warns, f"{warns} à surveiller", theme.WARN if warns else theme.OK)
        if errors:
            self.summary_text.setText("Corrigez les erreurs (numéros rouges sur le schéma) avant le premier essai.")
        elif warns:
            self.summary_text.setText("Le montage peut fonctionner. Les points jaunes expliquent les pannes possibles.")
        else:
            self.summary_text.setText("Montage cohérent. Lancez la vérification guidée pour le confirmer en vrai.")
        rest, active = d3_levels(self.inst)
        self.levels_label.setText(
            f"{self._shield_text()}<br>Calculé pour ce montage : {'D2' if ardyno else 'D3'} à <b>{volts(rest)}</b> au repos et <b>{volts(active)}</b> quand le capteur "
            f"détecte (l'UNO lit 1 au-dessus de 3,0 V, 0 sous 1,5 V). Anti-rebonds : bougie "
            f"{self.ctx.cfg.blanking_bougie_us} µs, rouleau {self.ctx.cfg.blanking_rouleau_us} µs, soit "
            f"{self.ctx.cfg.speed_limit_kmh():.0f} km/h au plus.")
        self._refresh_schema()
        self._refresh_checks()
        self._refresh_grounds()
        self._refresh_history()

    def _shield_text(self) -> str:
        """Ce que le firmware a reconnu, en une phrase."""
        link, stats = self.ctx.link, self.ctx.link.stats
        real = link.connected and not link.simulated
        if real and stats.board:
            how = "imposé par ce plan" if stats.wiring_forced else "reconnu automatiquement"
            return f"Carte connectée : <b>{html.escape(stats.board_label)}</b>, câblage {how}."
        if real and stats.firmware:
            return (f'<span style="color:{theme.WARN}">Le firmware {html.escape(stats.firmware)} ne sait pas reconnaître '
                    f"la carte : téléversez la version {FIRMWARE_VERSION}.</span>")
        if self.inst.shield == "auto":
            return ("Dernière carte reconnue : <b>ardyno</b>." if self.inst.shield_seen else
                    "La carte ardyno sera reconnue à la connexion de l'UNO.")
        return "Carte choisie à la main."

    def _refresh_history(self) -> None:
        self.undo_button.setEnabled(self.history.can_undo)
        self.redo_button.setEnabled(self.history.can_redo)
        changed = changes_since_check(self.ctx.cfg)
        if not changed:
            self.since_check.hide()
            return
        date = self.ctx.cfg.last_check.get("date", "?")
        items = "".join(f"<li>{html.escape(c)}</li>" for c in changed[:6])
        more = f"<li>et {len(changed) - 6} autre(s)</li>" if len(changed) > 6 else ""
        self.since_label.setText(
            f'<span style="color:{theme.WARN}"><b>Modifié depuis la vérification du {html.escape(date)}</b></span>'
            f'<ul style="margin-top:2px;margin-left:-22px">{items}{more}</ul>'
            f'<span style="color:{theme.MUTED}">Refaites la vérification guidée pour confirmer en vrai.</span>')
        self.since_check.show()

    def _refresh_schema(self) -> None:
        _, markers = number_findings(self.findings)
        self.svg.set_svg(wiring_svg(self.inst, markers, self.grounds_check.isChecked()))

    def _refresh_checks(self) -> None:
        while self.checks_box.count():
            item = self.checks_box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                # Masqué et détaché tout de suite : deleteLater seul le laisserait affiché jusqu'au retour
                # dans la boucle d'événements
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        numbers, _ = number_findings(self.findings)
        if not self.findings:
            ok = QLabel(f'<span style="color:{theme.OK}">●</span> &nbsp;Rien à signaler sur ce plan.')
            ok.setTextFormat(Qt.TextFormat.RichText)
            self.checks_box.addWidget(ok)
            return
        for finding, number in zip(self.findings, numbers, strict=True):
            row = QWidget()
            layout = QGridLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setHorizontalSpacing(8)
            color = LEVEL_COLORS[finding.level]
            badge = QLabel(str(number) if number else "●")
            badge.setFixedWidth(22)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignTop)
            if number:
                badge.setStyleSheet(f"background: {color}; color: #17140A; border-radius: 10px; font-weight: 700;"
                                    "padding: 1px 0;")
            else:
                badge.setStyleSheet(f"color: {color};")
            label = QLabel(f"<b>{html.escape(finding.title)}</b><br>"
                           f'<span style="color:{theme.MUTED}">{html.escape(finding.detail)}</span>')
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.RichText)
            layout.addWidget(badge, 0, 0, Qt.AlignmentFlag.AlignTop)
            layout.addWidget(label, 0, 1)
            layout.setColumnStretch(1, 1)
            if finding.fix:
                button = QPushButton(finding.fix_label or "Corriger")
                button.clicked.connect(lambda _c=False, key=finding.fix: self.apply_setting_fix(key))
                layout.addWidget(button, 0, 2, Qt.AlignmentFlag.AlignTop)
            self.checks_box.addWidget(row)

    def apply_setting_fix(self, key: str) -> None:
        self._remember()
        message = apply_fix(key, self.inst, self.ctx.cfg)
        self._save()
        self.refresh()
        self.ctx.toast.emit(message)

    def _refresh_grounds(self) -> None:
        lines = []
        for index, (title, members) in enumerate(ground_plan(self.inst)):
            color = UNO_GROUND if index == 0 else ISOLATED_GROUND
            items = "".join(f"<li>{html.escape(m)}</li>" for m in members)
            lines.append(f'<span style="color:{color};font-weight:600">{html.escape(title)}</span>'
                         f'<ul style="margin-top:2px;margin-left:-22px">{items}</ul>')
        lines.append(f'<span style="color:{theme.FAINT}">Chaque masse revient par son propre fil au point central, '
                     "sans passer par une autre.</span>")
        self.grounds_label.setText("".join(lines))

    def open_flash_dialog(self) -> None:
        FlashDialog(self.ctx, self).exec()

    def _open_firmware(self) -> None:
        if os.name == "nt":
            os.startfile(firmware_dir())


class _AspectSvg(QWidget):
    """Affiche le schéma en gardant ses proportions."""

    def __init__(self, svg: str, width: int, height: int) -> None:
        super().__init__()
        self.ratio = height / width
        self.widget = QSvgWidget(self)
        self.set_svg(svg)

    def set_svg(self, svg: str) -> None:
        self.widget.load(QByteArray(svg.encode("utf-8")))

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return int(min(width, 1120) * self.ratio)

    def sizeHint(self) -> QSize:
        return QSize(1000, int(1000 * self.ratio))

    def minimumSizeHint(self) -> QSize:
        return QSize(500, int(500 * self.ratio))

    def resizeEvent(self, event) -> None:
        width = min(self.width(), int(self.height() / self.ratio))
        height = int(width * self.ratio)
        self.widget.setGeometry((self.width() - width) // 2, (self.height() - height) // 2, width, height)
        super().resizeEvent(event)
