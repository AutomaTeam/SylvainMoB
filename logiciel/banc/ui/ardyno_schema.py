"""Schéma de câblage de la carte ardyno enfichée sur l'UNO."""
from __future__ import annotations

import html

from ..installation import Installation, d3_levels, ohms_text, volts
from . import theme

# Position des repères numérotés, par composant du plan (mêmes clés que le schéma classique)
ANCHORS = {
    "pickup": (40, 120), "d2": (850, 214), "sensor": (40, 372), "supply12": (40, 560), "gnd_roller": (392, 482),
    "gnd_star": (392, 508), "d3": (850, 394), "uno": (1060, 100), "usb": (1060, 126), "air": (1060, 470),
    "temperature": (1060, 500), "lambda": (1060, 530),
}
PCB, PCB_EDGE, PCB_TEXT, PCB_MUTED = "#10302F", "#3E8E89", "#D8F2F0", "#7FBFBA"


def ardyno_svg(inst: Installation, markers: dict[str, list[tuple[int, str]]] | None = None, grounds: bool = False,
               ground_color: str = "#5FD0C5") -> str:
    t = theme
    gnd = ground_color if grounds else t.MUTED
    gnd_width = 2.6 if grounds else 1.6

    def text(x, y, value, size=13, color=t.TEXT, anchor="start", weight="400"):
        return (f'<text x="{x}" y="{y}" font-family="Segoe UI" font-size="{size}" fill="{color}" '
                f'text-anchor="{anchor}" font-weight="{weight}">{html.escape(str(value))}</text>')

    def wire(path, color=t.TEXT, width=1.8, dashed=False):
        dash = ' stroke-dasharray="7 5"' if dashed else ""
        return f'<path d="{path}" stroke="{color}" stroke-width="{width}" fill="none"{dash}/>'

    def terminal(y, title, names, used):
        """Bornier à vis à trois bornes, sur le bord gauche de la carte."""
        edge = PCB_EDGE if used else t.FAINT
        out = [f'<rect x="420" y="{y}" width="46" height="96" rx="4" fill="#1F6B45" stroke="{edge}" '
               f'stroke-width="1.6" opacity="{1 if used else 0.35}"/>',
               text(478, y + 14, title, 13, PCB_TEXT if used else PCB_MUTED, weight="600")]
        for index, name in enumerate(names):
            cy = y + 18 + 30 * index
            out.append(f'<circle cx="443" cy="{cy}" r="9" fill="{t.RAISED}" stroke="{edge}" stroke-width="1.4"/>')
            out.append(text(443, cy + 4.5, name, 12.5, t.TEXT, "middle", "700"))
        return "".join(out)

    cap = inst.ardyno_input == "cap"
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1120 640">']
    parts.append(f'<rect x="420" y="50" width="380" height="560" rx="12" fill="{PCB}" stroke="{PCB_EDGE}" '
                 'stroke-width="2"/>')
    parts.append(text(610, 82, "Carte ardyno", 18, "#BEE9E6", "middle", "600"))
    parts.append(text(610, 102, "enfichée sur l'UNO, LED bleue allumée", 12, PCB_MUTED, "middle"))
    parts.append(f'<rect x="880" y="50" width="210" height="560" rx="10" fill="{PCB}" stroke="{PCB_EDGE}" '
                 'stroke-width="2"/>')
    parts.append(text(985, 84, "Arduino UNO", 17, "#BEE9E6", "middle", "600"))
    parts.append(text(985, 104, "R3 ou R4 Minima", 12, PCB_MUTED, "middle"))
    parts.append(text(985, 120, "USB vers le PC", 12, PCB_MUTED, "middle"))

    # Moteur
    parts.append(text(30, 90, "Moteur", 16, t.RPM, weight="600"))
    parts.append(terminal(140, "Cap Engine RPM", ("S", "", "−"), cap))
    parts.append(terminal(258, "Hall Engine RPM", ("S", "+", "−"), not cap))
    if cap:
        parts.append(f'<path d="M96 158 a32 32 0 1 1 -22 -30" stroke="{t.RPM}" stroke-width="3" fill="none"/>')
        parts.append(text(64, 214, "Pince sur le fil", 12, t.MUTED, "middle"))
        parts.append(text(64, 230, "de bougie", 12, t.MUTED, "middle"))
        parts.append(wire("M104 158 H434", t.RPM))
        parts.append(text(150, 150, "signal", 11.5, t.MUTED))
        parts.append(wire("M150 218 H434", gnd, gnd_width) + text(160, 236, "masse du moteur", 11.5, t.MUTED))
    else:
        parts.append(f'<rect x="60" y="268" width="150" height="72" rx="6" fill="{t.RAISED}" stroke="{t.MUTED}"/>')
        parts.append(text(135, 300, "Capteur Hall", 13, anchor="middle", weight="600"))
        parts.append(text(135, 318, "du moteur", 12, t.MUTED, "middle"))
        parts.append(wire("M210 276 H434", t.RPM) + wire("M210 306 H434", t.BRASS)
                     + wire("M210 336 H434", gnd, gnd_width))
    spark_y = 158 if cap else 276
    parts.append(wire(f"M466 {spark_y} H590 V200 H620", t.RPM))
    parts.append(f'<rect x="620" y="176" width="96" height="58" rx="5" fill="{t.RAISED}" stroke="{t.MUTED}"/>')
    parts.append(text(668, 200, "555", 14, anchor="middle", weight="600"))
    parts.append(text(668, 220, "créneau 2 ms", 11.5, t.MUTED, "middle"))
    parts.append(wire("M716 205 H874", t.RPM))

    # Rouleau
    sensor = inst.sensor
    name, _, kind = sensor.label.partition(" (")
    external = inst.roller_supply != "uno"
    bad = sensor.kind == "pnp"
    parts.append(text(30, 356, "Rouleau", 16, t.SPEED, weight="600"))
    parts.append(terminal(392, "Roller RPM", ("+", "S", "−"), True))
    parts.append(f'<rect x="60" y="386" width="190" height="112" rx="6" fill="{t.RAISED}" '
                 f'stroke="{t.ERROR if bad else t.MUTED}" stroke-width="1.4"/>')
    parts.append(text(155, 410, name, 13, anchor="middle", weight="600"))
    parts.append(text(155, 427, kind.rstrip(")"), 11.5, t.ERROR if bad else t.MUTED, "middle"))
    for index, line in enumerate(part.strip() for part in sensor.wires.split("·")):
        parts.append(text(155, 446 + 14 * index, line[:32], 11, t.MUTED, "middle"))
    parts.append(text(155, 516, f"à {inst.gap_mm:g} mm, portée {sensor.range_mm:g} mm".replace(".", ","), 11.5,
                      t.MUTED, "middle"))
    parts.append(wire("M250 440 H434", t.SPEED) + text(290, 434, "signal", 11.5, t.MUTED))
    if external:
        parts.append(f'<rect x="60" y="544" width="190" height="44" rx="6" fill="{t.RAISED}" stroke="{t.BRASS}"/>')
        parts.append(text(155, 571, f"Alimentation {inst.roller_supply_v:g} V".replace(".", ","), 13, t.BRASS,
                          "middle"))
        parts.append(wire("M60 566 H34 V410 H60", t.BRASS))
        parts.append(text(290, 402, "borne + libre", 11.5, t.WARN))
        parts.append(wire("M250 566 H330 V470", gnd, gnd_width))
    elif sensor.kind != "contact":
        parts.append(wire("M250 410 H434", t.BRASS) + text(290, 404, "5 V de l'UNO", 11.5, t.MUTED))
    if inst.roller_gnd_tied or not external:
        parts.append(wire("M250 470 H434", gnd, gnd_width) + text(290, 488, "masse", 11.5, t.MUTED))
    else:
        parts.append(wire("M250 470 H434", t.ERROR, gnd_width, True) + text(270, 488, "masse à relier", 12, t.ERROR))
    parts.append(wire("M466 440 H874 V385", t.SPEED))
    parts.append(f'<circle cx="668" cy="440" r="3.2" fill="{t.TEXT}"/>' + wire("M668 440 V424 M668 378 V362"))
    parts.append(f'<rect x="659" y="378" width="18" height="46" fill="{t.RAISED}" stroke="{t.MUTED}"/>')
    parts.append(text(684, 398, ohms_text(inst.effective().pullup_ohm), 12.5, t.BRASS))
    parts.append(text(684, 414, "sur la carte", 11.5, PCB_MUTED) + text(668, 354, "+5 V", 12, t.BRASS, "middle"))
    rest, active = d3_levels(inst)
    parts.append(text(610, 468, f"D2 : {volts(rest)} au repos, {volts(active)} capteur actif", 12,
                      t.ERROR if bad else PCB_TEXT, "middle"))
    parts.append(text(700, 252, "D3 : 0 V au repos,", 12, PCB_TEXT, "middle"))
    parts.append(text(700, 268, "5 V pendant 2 ms par étincelle", 12, PCB_TEXT, "middle"))
    parts.append(text(610, 560, "Rien à ajouter : ni PC817, ni pont diviseur", 12, PCB_MUTED, "middle"))

    # UNO
    for label, y, color in (("D3  moteur", 205, t.RPM), ("D2  rouleau", 385, t.SPEED), ("GND", 578, gnd)):
        parts.append(f'<rect x="874" y="{y - 7}" width="14" height="14" fill="#1B4744" stroke="{color}"/>')
        parts.append(text(898, y + 5, label, 13.5, PCB_TEXT, weight="600"))
    parts.append(wire("M800 578 H874", gnd, gnd_width))
    parts.append(text(985, 290, "Autotest : D5 → D3 et D6 → D2", 12, PCB_MUTED, "middle"))
    on = "#BEE9E6"
    temp_on, lambda_on = inst.engine_temp_sensor != "aucun", inst.lambda_sensor != "aucun"
    air_on = inst.air_sensor != "aucun"
    parts.append(text(985, 474, "Capteur d'air : A4 SDA, A5 SCL" if air_on else "A4, A5 : capteur d'air", 12,
                      on if air_on else PCB_MUTED, "middle"))
    parts.append(text(985, 504, "MAX6675 : CS D8, SCK D9, SO D10" if temp_on else "D8 à D10 : thermocouple", 12,
                      on if temp_on else PCB_MUTED, "middle"))
    parts.append(text(985, 534, "Sonde lambda : sortie sur A0" if lambda_on else "A0 : sonde lambda", 12,
                      on if lambda_on else PCB_MUTED, "middle"))

    for anchor, items in (markers or {}).items():
        x, y = ANCHORS.get(anchor, ANCHORS["uno"])
        for index, (number, level) in enumerate(items):
            cx = x + index * 24
            parts.append(f'<circle cx="{cx}" cy="{y}" r="11" fill="{t.ERROR if level == "error" else t.WARN}" '
                         f'stroke="{t.BG}" stroke-width="2"/>')
            parts.append(text(cx, y + 4.5, number, 12.5, "#17140A", "middle", "700"))
    parts.append("</svg>")
    return "".join(parts)
