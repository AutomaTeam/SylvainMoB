"""Carte ardyno (2STROKESTUFFING) enfichée sur l'UNO : ce qui change par rapport au câblage classique.

D'après le schéma publié de la carte :
- bornier Roller RPM (+ / S / −) : S arrive sur D2, rappelé au 5 V par 1 kΩ. Un capteur Hall NPN le tire à
  la masse au passage de l'aimant ;
- Cap Engine RPM (pince capacitive) ou Hall Engine RPM : un 555 en fait un créneau de 2 ms sur D3, qui reste
  à 0 V entre deux étincelles.
Les deux entrées sont donc échangées par rapport au câblage classique (bougie sur D2, rouleau sur D3).

Les textes du logiciel sont écrits pour le câblage classique ; pin_text() échange D2 et D3 pour l'ardyno.
Module sans interface ni dépendance interne.
"""
from __future__ import annotations

import re

PULLUP_OHM = 1_000.0  # rappel du bornier Roller RPM au 5 V, sur la carte
PULSE_MS = 2.0  # durée du créneau du 555 : 1,1 × 18 kΩ × 100 nF

BOARDS = {"R3": "Arduino UNO R3", "R4M": "Arduino UNO R4 Minima", "R4W": "Arduino UNO R4 WiFi", "R4": "Arduino UNO R4"}
WIRINGS = ("ARDYNO", "CLASSIC")

_PIN = re.compile(r"\bD([23])\b")


def pin_text(text: str, ardyno: bool) -> str:
    """Le même texte, avec D2 et D3 échangés si la carte ardyno est en place."""
    if not ardyno:
        return text
    return _PIN.sub(lambda m: "D3" if m.group(1) == "2" else "D2", text)


def firmware_knows_ardyno(version: str) -> bool:
    """Détection de la carte : firmware 2.4 et suivants."""
    try:
        major, minor = (int(part) for part in version.split(".")[:2])
    except ValueError:
        return False
    return (major, minor) >= (2, 4)


# Causes propres à la carte, à la place de celles du montage à transistor et optocoupleur : (texte, poids, repère).
# Les pannes absentes d'ici gardent les causes générales.
CAUSES: dict[str, list[tuple[str, float, str]]] = {
    "no_spark": [
        ("La pince ne capte pas assez : la serrer sur le fil de bougie, son fil sur la borne S de Cap Engine RPM.",
         8, "pickup"),
        ("Fil de la pince sur la mauvaise borne : S pour le signal, − pour la masse, rien au milieu.", 6, "pickup"),
        ("Masse du moteur absente : relier la borne − de Cap Engine RPM à la masse du moteur.", 4, "gnd_roller"),
        ("Carte ardyno mal enfoncée sur l'UNO, ou LED bleue éteinte : la carte n'est pas alimentée.", 4, "uno"),
        ("555 mal enfoncé dans son support, ou à l'envers.", 3, "uno"),
    ],
    "spark_doubles": [
        ("La pince capte trop : l'éloigner un peu du fil de bougie ou réduire sa surface de contact.", 6, "pickup"),
        ("Anti-rebond bougie trop court ({blank_b} µs) : {rec_blank_b} µs conseillés.", 5, "d2"),
        ("Fil de la pince trop près d'un autre câble d'allumage.", 3, "pickup"),
        ("Allumage à double étincelle : vérifier le réglage d'étincelles par tour.", 2, "pickup"),
    ],
    "spark_missing": [
        ("Pince à la limite de détection : la serrer davantage sur le fil de bougie.", 6, "pickup"),
        ("Anti-rebond bougie trop long ({blank_b} µs) : il coupe les vraies étincelles au-delà de {rpm_limit} "
         "tr/min.", 3, "d2"),
        ("Vrais ratés d'allumage (bougie, carburation) : ils se voient aussi à l'oreille.", 2, ""),
    ],
    "no_roller": [
        ("Capteur trop loin : {gap} pour une portée de {sensor_range}. Il doit voir {sensor_target}.", 6, "sensor"),
        ("Fils du capteur sur les mauvaises bornes de Roller RPM : + alimentation, S signal, − masse "
         "({sensor_wires}).", 6, "sensor"),
        ("Le bornier Roller RPM ne fournit que 5 V : un capteur 6-36 V demande sa propre alimentation, son − relié "
         "à la borne −.", 5, "supply12"),
        ("Le capteur doit être un NPN normalement ouvert : un PNP ne tire pas la borne S à la masse.", 4, "sensor"),
        ("Aimant présenté par le mauvais pôle : le retourner.", 3, "sensor"),
    ],
    "resets": [
        ("Bougie sans résistance : monter une bougie « R » ou un antiparasite.", 6, "pickup"),
        ("Ajouter une ferrite sur le câble USB, près de l'UNO.", 5, "usb"),
        ("UNO et ardyno trop près de l'allumage : les éloigner d'au moins 50 cm.", 4, "uno"),
        ("PC sur secteur : boucle de masse par la terre, essayer sur batterie.", 3, "usb"),
        ("Carte ardyno mal enfoncée : faux contact sur le 5 V ou la masse.", 3, "uno"),
    ],
    "noise_engine": [
        ("Parasites d'allumage captés par le câble du capteur rouleau : l'éloigner du fil de bougie, le blinder.", 6,
         "sensor"),
        ("Bougie sans résistance ni antiparasite.", 5, "pickup"),
        ("UNO et ardyno trop près de l'allumage : les éloigner d'au moins 50 cm.", 4, "uno"),
    ],
    "mains_d2": [
        ("Pince débranchée du fil de bougie : son fil fait antenne et capte le secteur.", 6, "pickup"),
        ("Alimentation ou chargeur PC qui injecte du 50 Hz par la masse : essayer sur batterie.", 3, "usb"),
    ],
    "mains_d3": [
        ("Masse du capteur non reliée à la borne − de Roller RPM.", 6, "gnd_roller"),
        ("Fil S du capteur débranché, ou carte ardyno mal enfoncée sur l'UNO.", 5, "sensor"),
        ("PC sur secteur : essayer sur batterie.", 3, "usb"),
    ],
    "idle_half": [
        ("Réglage d'étincelles par tour : {spr}. Un deux-temps ou une étincelle perdue se règle à 1.", 5, "pickup"),
        ("Une étincelle sur deux manquée : pince trop lâche sur le fil de bougie.", 5, "pickup"),
    ],
    "d2_low": [
        ("C'est le niveau normal au repos : le 555 tient D3 à 0 V et ne monte que 2 ms par étincelle.", 8, ""),
        ("Si rien n'arrive moteur tournant : pince mal serrée, ou 555 mal enfoncé dans son support.", 5, "pickup"),
    ],
    "d3_high": [
        ("Capteur avec une résistance de rappel interne vers son +V : mesurer sa sortie seule, débranchée de la "
         "carte.", 8, "sensor"),
        ("Fil +V du capteur relié par erreur à la borne S.", 6, "sensor"),
        ("Capteur PNP : il monte à sa tension d'alimentation quand il détecte.", 5, "sensor"),
    ],
    "d3_low": [
        ("Le capteur détecte en permanence : {sensor_target} arrêté juste devant.", 6, "sensor"),
        ("Capteur « normalement fermé » (NF) au lieu de « normalement ouvert » (NO).", 5, "sensor"),
        ("Fil S en contact avec la borne −.", 4, "sensor"),
    ],
}

YES, NO = "Oui", "Non"
# Arbres de questions remplacés : {arbre: {nœud: (texte, options, panne, mesure en direct)}}
TREE_NODES: dict[str, dict[str, tuple[str, tuple[tuple[str, str], ...], str, str]]] = {
    "no_rpm": {
        "connected": ("L'UNO est-il connecté (« UNO connecté » en bas de la barre de gauche) ?",
                      ((YES, "power"), (NO, "arbre:no_link")), "", "connected"),
        "power": ("La <b>LED bleue</b> de la carte ardyno est-elle allumée ?",
                  ((YES, "wiring"), (NO, "end_power")), "", ""),
        "end_power": ("La carte n'est pas alimentée : l'enfoncer à fond sur l'UNO, toutes les broches en face de "
                      "leur connecteur.", (), "", ""),
        "wiring": ("Page <b>Câblage</b>, « Carte utilisée » indique-t-elle l'ardyno ?",
                   ((YES, "clamp"), (NO, "end_wiring")), "", ""),
        "end_wiring": ("Choisir « Carte ardyno » page Câblage. Si le logiciel réclame le firmware 2.4, téléversez-le "
                       "d'abord : les versions précédentes attendent la bougie sur l'autre entrée.", (), "", ""),
        "clamp": ("La pince est-elle serrée sur le fil de bougie, son fil sur la borne <b>S</b> de Cap Engine RPM et "
                  "la masse du moteur sur la borne <b>−</b> ?", ((YES, "touch"), (NO, "end_clamp")), "", "d2"),
        "end_clamp": ("Refaire ce branchement, puis redémarrer le moteur.", (), "no_spark", ""),
        "touch": ("Moteur tournant, le compteur <b>D3</b> de la page Diagnostic augmente-t-il ?",
                  ((YES, "end_setting"), (NO, "end_stage")), "", "d2"),
        "end_setting": ("Le signal arrive : vérifier le réglage d'étincelles par tour et l'anti-rebond bougie, page "
                        "Réglages.", (), "spark_missing", ""),
        "end_stage": ("Rien ne sort du 555 : pince, 555 ou transistor de la carte.", (), "no_spark", ""),
    },
    "no_speed": {
        "autotest": ("La <b>LED bleue</b> de la carte ardyno est-elle allumée ?",
                     ((YES, "rest"), (NO, "end_power")), "", ""),
        "end_power": ("La carte n'est pas alimentée : l'enfoncer à fond sur l'UNO.", (), "", ""),
        "rest": ("Rouleau immobile, aimant loin du capteur, mesurez entre les bornes <b>S et −</b> de Roller RPM. "
                 "Il faut environ {d3_rest}. Que lisez-vous ?",
                 (("Environ cette valeur", "active"), ("0 V ou presque", "end_low"), ("Plus de 5 V", "end_high")),
                 "", ""),
        "end_low": ("La borne S est tirée à la masse en permanence.", (), "d3_low", ""),
        "end_high": ("<b>Débranchez le fil S tout de suite</b> : plus de 5 V abîment l'UNO.", (), "d3_high", ""),
        "active": ("Amenez l'aimant devant le capteur en tournant le rouleau. La tension descend-elle vers "
                   "{d3_active} ?", ((YES, "end_wire"), (NO, "end_gap")), "", "d3"),
        "end_wire": ("Le capteur fonctionne : le signal se perd entre la carte et l'UNO. Vérifier que l'ardyno est "
                     "bien enfoncée, et page Câblage que la carte utilisée est l'ardyno.", (), "", ""),
        "end_gap": ("Le capteur ne voit rien : alimentation, distance, aimant ou type de capteur.", (),
                    "no_roller", ""),
    },
}

STEP_TEXTS = {
    "autotest": "Débranchez les fils des borniers <b>Roller RPM</b> et <b>Cap Engine RPM</b>, puis reliez avec deux "
                "fils <b>D5 à D3</b> et <b>D6 à D2</b>. L'UNO va se générer lui-même 100 Hz et 10 Hz. Si la carte "
                "ardyno cache ces broches, passez cette étape : les suivantes contrôlent les vrais signaux.",
    "rest": "Retirez les fils d'autotest et rebranchez les capteurs sur les borniers de l'ardyno. <b>Moteur arrêté, "
            "rouleau immobile</b>, aimant loin du capteur. Il ne doit arriver aucune impulsion.",
}
