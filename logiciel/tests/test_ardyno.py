"""Carte ardyno sur UNO R3 ou R4 : détection, broches échangées, plan, causes et questions."""
import re
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QByteArray
from PySide6.QtSvg import QSvgRenderer

from banc import ardyno, link as link_module
from banc.ardyno import firmware_knows_ardyno, pin_text
from banc.config import Config
from banc.diagnostics import autotest_verdict, health_report
from banc.installation import (
    ROLLER_SENSORS,
    Installation,
    causes_for,
    check_plan,
    d3_levels,
    expected_values,
    ground_plan,
    preset,
)
from banc.link import Link, available_ports
from banc.plan_history import changes_since_check, snapshot
from banc.protocol import EventStore, LinkStats, StreamParser
from banc.troubleshoot import (
    STEPS,
    TREES,
    Measurement,
    evaluate,
    evaluate_link,
    instruction_text,
    node_text,
    step_by_key,
    trees_for,
)
from banc.ui.ardyno_schema import ANCHORS as ARDYNO_ANCHORS
from banc.ui.page_wiring import ANCHORS, wiring_svg

FIVE_VOLTS = {"shield": "ardyno", "roller_supply": "uno", "roller_sensor": "a3144"}
CLASSIC_PARTS = re.compile(r"PC817|2N2222|optocoupleur|\bR[1-4]\b(?! )|pont diviseur", re.I)


def parsed(*lines):
    parser = StreamParser(EventStore())
    for line in lines:
        parser.parse_line(line)
    return parser


def wait_for(condition, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


def test_echange_des_broches_dans_les_textes():
    assert pin_text("D5 à D2 et D6 à D3, D20", True) == "D5 à D3 et D6 à D2, D20"
    assert pin_text("D2 et D3", False) == "D2 et D3"


@pytest.mark.parametrize("version, known", [("2.3", False), ("2.4", True), ("3.0", True), ("simulateur", False), ("?", False)])
def test_version_qui_connait_l_ardyno(version, known):
    assert firmware_knows_ardyno(version) is known


def test_annonce_de_la_carte():
    parser = parsed("#READY,BancPuissance_UNO,2.4,115200", "#CFG,2000,8000", "#HW,R4M,ARDYNO,AUTO,1")
    stats = parser.stats
    assert (stats.board, stats.wiring, stats.wiring_forced, stats.wiring_evidence) == ("R4M", "ARDYNO", False, 1)
    assert stats.board_label == "Arduino UNO R4 Minima + carte ardyno"
    parser.parse_line("#READY,BancPuissance_UNO,2.3,115200")  # autre firmware : plus rien d'annoncé
    assert stats.board == "" and stats.wiring_forced is None and stats.board_label == "Arduino UNO"


@pytest.mark.parametrize("line", ["#HW,R9,ARDYNO,AUTO,1", "#HW,R4M,AUTRE,AUTO,1", "#HW,R4M,ARDYNO", "#HW,R4M,ARDYNO,AUTO,x"])
def test_annonce_alteree_ignoree(line):
    stats = parsed(line).stats
    assert stats.corrupted == 1 and stats.board == "" and stats.wiring == ""


def test_detection_par_l_usb(monkeypatch):
    def port(device, vid, pid, description):
        return SimpleNamespace(device=device, vid=vid, pid=pid, description=description)

    monkeypatch.setattr(link_module.list_ports, "comports", lambda: [
        port("COM1", None, None, "Port de communication"), port("COM7", 0x2341, 0x0069, "Périphérique série USB (COM7)"),
        port("COM8", 0x1A86, 0x7523, "USB-SERIAL CH340 (COM8)")])
    ports = available_ports()
    assert ports[0].device == "COM7" and ports[0].is_r4 and ports[0].label == "COM7 : Arduino UNO R4 Minima"
    assert not ports[1].is_r4 and "CH340" in ports[1].label


def test_connexion_reconnait_et_adopte_l_ardyno():
    cfg, link = Config(), Link()
    link.connect_serial("loop://", cfg)
    try:
        link._serial.write(b"#READY,BancPuissance_UNO,2.4,115200\r\n")
        assert wait_for(lambda: "> SET WI A" in link.parser.log_since(0)[0])
        link._serial.write(b"#HW,R4M,ARDYNO,AUTO,1\r\n")
        assert wait_for(lambda: link.stats.wiring == "ARDYNO")
        assert not link.sync_wiring(cfg), "déjà en automatique : rien à redemander"
        assert link.adopt_wiring(cfg) is True
        assert Installation.from_dict(cfg.installation).ardyno
        assert link.adopt_wiring(cfg) is None
        # L'utilisateur impose le câblage classique : la demande part, et la détection ne le contredit plus
        cfg.installation["shield"] = "aucun"
        link._last_wiring_sync = 0.0
        assert link.sync_wiring(cfg)
        assert "> SET WI 0" in link.parser.log_since(0)[0]
        assert link.adopt_wiring(cfg) is None and not Installation.from_dict(cfg.installation).ardyno
    finally:
        link.disconnect()


def test_ancien_firmware_pas_de_commande_inconnue():
    cfg, link = Config(), Link()
    link.connect_serial("loop://", cfg)
    try:
        link._serial.write(b"#READY,BancPuissance_UNO,2.3,115200\r\n")
        assert wait_for(lambda: "> RST" in link.parser.log_since(0)[0])
        assert not any("SET WI" in line for line in link.parser.log_since(0)[0])
    finally:
        link.disconnect()


def test_plan_existant_inchange_sans_ardyno():
    assert not Installation.from_dict({"r4_ohm": 330.0}).ardyno
    assert Installation(shield="auto", shield_seen=True).ardyno
    assert not Installation(shield="aucun", shield_seen=True).ardyno


def test_plan_ardyno_en_5_volts_sans_erreur():
    inst = Installation(**FIVE_VOLTS)
    findings = check_plan(inst, Config())
    assert not [f for f in findings if f.level in ("error", "warn") and f.anchor != "d3"], findings
    assert any("rouleau sur D2, moteur sur D3" in f.title for f in findings)
    assert d3_levels(inst) == pytest.approx((5.0, 0.2))


def test_plan_ardyno_capteurs():
    pnp = Installation(shield="ardyno", roller_sensor="lj18a3pnp")
    assert any(f.level == "error" and "PNP" in f.title for f in check_plan(pnp, Config()))
    external = check_plan(preset("ardyno"), Config())
    assert any("à côté de l'ardyno" in f.title for f in external)
    assert not any(f.level == "error" for f in external)


@pytest.mark.parametrize("sensor", list(ROLLER_SENSORS))
def test_ardyno_ne_parle_jamais_du_montage_classique(sensor):
    inst, cfg = Installation(shield="ardyno", roller_sensor=sensor), Config()
    texts = [f"{f.title} {f.detail}" for f in check_plan(inst, cfg) if not f.title.startswith("Carte ardyno")]
    for problem in ("no_spark", "spark_doubles", "spark_missing", "no_roller", "roller_missing", "roller_extra",
                    "noise_engine", "resets", "link_loss", "mains_d2", "mains_d3", "idle_double", "idle_half",
                    "d3_high", "d3_low", "d2_low", "air_missing"):
        causes = causes_for(problem, inst, cfg)
        assert causes, problem
        assert [c.weight for c in causes] == sorted((c.weight for c in causes), reverse=True)
        texts += [c.text for c in causes]
    texts += [m for _, members in ground_plan(inst) for m in members]
    for tree in trees_for(inst).values():
        texts += [node_text(n.text, inst, cfg) for n in tree.nodes.values()]
    bad = [t for t in texts if CLASSIC_PARTS.search(t)]
    assert not bad, bad


def test_questions_ardyno_completes():
    trees = trees_for(Installation(shield="ardyno"))
    assert trees.keys() == TREES.keys()
    assert trees_for(Installation()) is TREES
    for key, tree in trees.items():
        reached, todo = set(), [tree.start]
        while todo:
            name = todo.pop()
            if name in reached:
                continue
            reached.add(name)
            for _, target in tree.nodes[name].options:
                if target.startswith("arbre:"):
                    assert target[6:] in trees
                else:
                    todo.append(target)
        assert reached == set(tree.nodes), key


def test_etapes_et_verdicts_avec_les_bonnes_broches():
    inst, cfg = Installation(**FIVE_VOLTS), Config()
    for step in STEPS:
        assert "{" not in instruction_text(step, inst, cfg)
    assert "D5 à D3" in instruction_text(step_by_key("autotest"), inst, cfg)
    assert "D5 à D2" in instruction_text(step_by_key("autotest"), Installation(), cfg)
    assert "D3 reçoit 0 Hz" in autotest_verdict(0.0, 10.0, True)[0].title
    empty = Measurement(5.0, [], [])
    assert "D2" in evaluate(step_by_key("hand"), empty, inst, cfg).issues[0].detail
    assert "D3" in evaluate(step_by_key("hand"), empty, Installation(), cfg).issues[0].detail
    assert expected_values(inst, cfg)["d3_rest"] == "5,0 V"


def test_firmware_trop_ancien_pour_l_ardyno():
    cfg = Config(installation=Installation(shield="ardyno").to_dict())
    old = LinkStats(firmware="2.3")
    assert health_report(old, 0.0, 0.0, cfg)[0].level == "error"
    assert evaluate_link(True, False, old, "", Installation(shield="ardyno")).level == "error"
    assert evaluate_link(True, False, old, "", Installation()).level == "warn"
    good = LinkStats(firmware="2.4", board="R4M", wiring="ARDYNO", wiring_forced=False, wiring_evidence=1)
    report = health_report(good, 100.0, 5.0, cfg)
    assert "R4 Minima + carte ardyno" in report[0].title
    assert any("bougie présent sur D3" in h.title for h in report)
    assert any("rouleau présent sur D2" in h.title for h in report)


def test_changement_de_carte_signale_depuis_la_verification():
    cfg = Config()
    cfg.last_check = {"passed": True, "date": "1", "plan": snapshot(cfg)}
    assert changes_since_check(cfg) == []
    cfg.installation = Installation(shield_seen=True).to_dict()
    assert changes_since_check(cfg) == ["Carte ardyno détectée : non → oui"]


@pytest.mark.parametrize("extra", [{}, FIVE_VOLTS, {"ardyno_input": "hall"}, {"roller_gnd_tied": False},
                                   {"roller_sensor": "ils", "roller_supply": "uno"}])
def test_schema_ardyno(extra):
    inst = Installation(**{"shield": "ardyno", **extra})
    markers = {anchor: [(1, "error"), (2, "warn")] for anchor in ARDYNO_ANCHORS}
    svg = wiring_svg(inst, markers, True)
    assert QSvgRenderer(QByteArray(svg.encode())).isValid()
    assert "Roller RPM" in svg and "PC817 :" not in svg
    # Tout repère du plan doit exister sur les deux schémas
    for finding in check_plan(inst, Config(blanking_rouleau_us=60000, blanking_bougie_us=60000)):
        if finding.level in ("error", "warn") and finding.anchor in ANCHORS:
            assert finding.anchor in ARDYNO_ANCHORS, finding


def test_constantes_du_croquis():
    from pathlib import Path
    source = (Path(__file__).resolve().parents[2] / "firmware/BancPuissance_UNO/BancPuissance_UNO.ino").read_text(encoding="utf-8")
    for board in ardyno.BOARDS:
        assert f"#HW,{board}," in source
    for wiring in ardyno.WIRINGS:
        assert f'F("{wiring},")' in source
