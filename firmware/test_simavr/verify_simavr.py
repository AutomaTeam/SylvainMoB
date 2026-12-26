"""Verifie la sortie serie du firmware execute dans simavr (voir src/harness.cpp)."""
import re
import sys

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def main(path):
    text = ANSI.sub("", open(path, encoding="latin-1").read())
    # simavr affiche les CR/LF de Serial.println sous la forme ".."
    lines = [line.strip().rstrip(".") for line in text.replace("\r", "").split("\n")]
    lines = [line for line in lines if line]

    sections = {"debut": []}
    current = "debut"
    for line in lines:
        if line.startswith("#STEP,"):
            current = line.split(",")[1]
            sections[current] = []
        else:
            sections[current].append(line)

    def events(name, kind):
        return [int(l.split(",")[1]) for l in sections[name] if l.startswith(kind + ",")]

    failures = []

    def check(label, ok, detail=""):
        print(f"{'OK ' if ok else 'ECHEC'} {label} {detail}")
        if not ok:
            failures.append(label)

    check("banniere #READY", any(l.startswith("#READY,BancPuissance_UNO,") for l in sections["debut"]))
    check("config initiale 2000/8000", "#CFG,2000,8000" in sections["debut"])

    check("capteur d'air absent signale", "#AIR,absent" in sections["debut"])
    check("thermocouple absent signale", "#TEMP,absent" in sections["debut"])

    b = events("cadence", "B")
    r = events("cadence", "R")
    check("25 impulsions bougie", len(b) == 25, f"({len(b)})")
    check("5 impulsions rouleau", len(r) == 5, f"({len(r)})")
    check("timestamps alignes sur 4 us", all(t % 4 == 0 for t in b + r))
    check("timestamps croissants", b == sorted(b) and r == sorted(r))
    periods = [y - x for x, y in zip(b, b[1:])]
    # Le harnais cadence ses impulsions sur millis() : 20 ms a +/- 1 ms
    check("periode bougie coherente", periods and 19000 <= min(periods) and max(periods) <= 21500,
          f"(min {min(periods)} us, max {max(periods)} us)")

    check("anti-rebond : 1 seule etincelle gardee", len(events("blanking", "B")) == 1,
          f"({len(events('blanking', 'B'))})")
    check("parasite D3 rejete", len(events("parasite", "R")) == 0, f"({len(events('parasite', 'R'))})")

    cmd = sections["commandes"]
    check("PING -> #PONG,version", any(l.startswith("#PONG,") for l in cmd))
    check("SET BB accepte", "#CFG,150,8000" in cmd)
    check("SET BR hors limites refuse", "#ERR,BR" in cmd)
    check("SET BR accepte", "#CFG,150,150" in cmd)
    check("commande inconnue refusee", "#ERR,CMD" in cmd)

    saved = len(events("saturation", "B")) + len(events("vidange", "B"))
    status = [l for l in sections["vidange"] if l.startswith("S,")]
    fields = status[-2].split(",")
    lost = int(fields[6])
    check("saturation : impulsions perdues comptees", lost > 0, f"(perdues {lost}, recues {saved})")
    check("saturation : recues + perdues = 300", saved + lost == 300, f"({saved}+{lost})")
    check("saturation : tampon plein signale", int(fields[7]) == 255, f"(max {fields[7]})")

    total_b = sum(len(events(name, "B")) for name in sections)
    check("compteur bougie = lignes emises", int(fields[2]) == total_b, f"({fields[2]} / {total_b})")

    reset = status[-1].split(",")
    check("RST remet les compteurs a zero", reset[2:7] == ["0"] * 5, str(reset[2:7]))
    last = "lambda_off" if "lambda_off" in sections else "autotest"
    check("fin d'execution atteinte", "#DONE" in sections[last])

    counts = [l for l in sections["autotest"] if l.startswith("#COUNT,")]
    autotest = [int(x) for x in counts[0].split(",")[1:]] if counts else [0, 0]
    check("autotest : ~100 impulsions sur D5 en 1 s", 95 <= autotest[0] <= 105, f"({autotest[0]})")
    check("autotest : ~10 impulsions sur D6 en 1 s", 9 <= autotest[1] <= 11, f"({autotest[1]})")

    check("D5 et D6 en haute impedance hors autotest", "#IDLE,0" in sections["autotest"])

    temp = sections.get("temperature", [])
    values = [l for l in temp if l.startswith("#TEMP,") and l != "#TEMP,absent"]
    check("thermocouple lu : mot 0AA8 (85,25 degres)", len(values) >= 2 and all(l == "#TEMP,0AA8" for l in values),
          f"({values[:3]})")
    check("thermocouple debranche signale", bool(temp) and temp[-1] == "#TEMP,absent")

    lam = sections.get("lambda", [])
    check("SET LA 1 accepte", "#OK,LA,1" in lam)
    samples = [l.split(",") for l in lam if l.startswith("L,")]
    check("lambda : ~20 mesures en 1 s", 17 <= len(samples) <= 22, f"({len(samples)})")
    check("lambda : format L,temps,somme 0-8184",
          bool(samples) and all(len(f) == 3 and f[1].isdigit() and f[2].isdigit() and int(f[2]) <= 8184
                                for f in samples))
    times = [int(f[1]) for f in samples]
    check("lambda : temps croissants", times == sorted(times))
    check("SET LA 0 accepte", "#OK,LA,0" in lam)
    check("lambda arretee", not [l for l in sections.get("lambda_off", []) if l.startswith("L,")])

    print(f"\n{len(failures)} echec(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
