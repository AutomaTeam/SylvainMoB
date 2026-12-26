"""Surveillance du montage en direct, contrôle des tirs, mise en service et paquet d'aide."""
import json
import sys
import zipfile
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from banc import FIRMWARE_VERSION
from banc.commissioning import check_record, milestones, next_milestone
from banc.config import Config
from banc.health import HealthMonitor, issue_key, live_issues, run_issues, strict_mains
from banc.installation import Installation
from banc.protocol import EventStore, LinkStats, StreamParser
from banc.simulator import SimFaults, VirtualArduino, VirtualBench, simulate_run
from banc.support import build_bundle, bundle_name, plan_text
from banc.troubleshoot import Issue, Measurement

# --- Une séance complète sur le simulateur, surveillée comme dans le logiciel ---------------


def session(faults=None, seed=1, cfg=None, phases=("arret", "main", "ralenti", "tir", "gaz", "arret")):
    """Joue une séance et renvoie {phase: titres des alertes apparues pendant cette phase}."""
    cfg = cfg or Config()
    bench = VirtualBench(inertia=cfg.total_inertia, radius_m=cfg.roller_radius_m, pulses_per_rev=cfg.pulses_per_rev,
                         faults=faults or SimFaults(), seed=seed)
    arduino = VirtualArduino(bench)
    store = EventStore()
    parser = StreamParser(store)
    arduino.write_line(f"SET BB {cfg.blanking_bougie_us}")
    arduino.write_line(f"SET BR {cfg.blanking_rouleau_us}")
    monitor = HealthMonitor()
    clock = [0.0]
    seen: dict[str, set[str]] = {}

    def run(seconds, label):
        for _ in range(round(seconds / 0.05)):
            arduino.advance(0.05)
            for line in arduino.read_lines():
                parser.parse_line(line)
            clock[0] += 0.05
            monitor.update(store, parser.stats, cfg, clock[0], True)
            for alert in monitor.active:
                seen.setdefault(label, set()).add(alert.issue.problem)

    actions = {
        "arret": (lambda: bench.stop_engine(), 10),
        "main": (lambda: bench.hand_spin(5, 1.0), 8),
        "ralenti": (lambda: bench.reconnect_engine(), 12),
        "tir": (lambda: arduino.play_run(idle_s=1.5, wot_s=6.5, coast_s=3.5), 14),
        "gaz": (lambda: arduino.play_script([(0.3, 0), (2.5, 0.9), (1.5, 0), (2.5, 1.0), (3, 0)]), 12),
    }
    for phase in phases:
        action, seconds = actions[phase]
        action()
        run(seconds, phase)
    return seen


def all_problems(seen):
    return set().union(*seen.values()) if seen else set()


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_montage_sain_aucune_alerte(seed):
    assert session(seed=seed) == {}


@pytest.mark.parametrize("faults, expected", [
    (SimFaults(double_spark=0.5), "spark_doubles"),
    (SimFaults(spark_noise_roller=0.4), "noise_engine"),
    (SimFaults(missed_roller=0.35), "roller_missing"),
    (SimFaults(hum_r_hz=50.0), "mains_d3"),
    (SimFaults(hum_b_hz=50.0), "mains_d2"),
    (SimFaults(resets_per_min=20.0), "resets"),
])
def test_chaque_panne_est_reconnue(faults, expected):
    for seed in (1, 2):
        assert expected in all_problems(session(faults, seed)), (expected, seed)


def test_aimant_mal_vu_ne_passe_pas_pour_des_impulsions_en_trop():
    for seed in (1, 2, 3):
        problems = all_problems(session(SimFaults(missed_roller=0.35), seed))
        assert "roller_extra" not in problems


def test_parasites_ne_passent_pas_pour_un_plafond():
    """Un parasite coupé à la durée de l'anti-rebond n'est pas une vitesse au plafond."""
    for seed in (1, 2):
        seen = session(SimFaults(spark_noise_roller=0.4), seed)
        titles_fix = all_problems(seen)
        assert "noise_engine" in titles_fix
        assert "roller_missing" not in titles_fix


def test_plafond_reel_de_la_vitesse():
    cfg = Config(pulses_per_rev=4)  # 4 aimants avec l'anti-rebond prévu pour 1 : la vitesse plafonne
    seen = session(cfg=cfg, phases=("ralenti", "tir"))
    assert "roller_missing" in all_problems(seen)


def test_moteur_stable_a_3000_tr_min_n_est_pas_le_secteur():
    rng = np.random.default_rng(1)
    periods = 20_000 * (1 + rng.normal(0, 0.01, 200))  # 50 Hz, 1 % de dispersion d'un vrai moteur
    assert strict_mains(np.cumsum(periods).astype(np.int64)) == 0.0
    quartz = np.cumsum(np.full(200, 20_000.0) + rng.normal(0, 10, 200)).astype(np.int64)
    assert strict_mains(quartz) == 50.0


def test_autotest_ne_declenche_rien():
    t_b = np.arange(0, 4_000_000, 10_000, dtype=np.int64)
    t_r = np.arange(0, 4_000_000, 100_000, dtype=np.int64)
    m = Measurement(4.0, t_b, t_r)
    assert live_issues(m, Installation(), Config()) == []


def test_cle_d_alerte_stable():
    a = Issue("error", "L'Arduino a redémarré 2 fois", problem="resets")
    b = Issue("error", "L'Arduino a redémarré", problem="resets")
    c = Issue("error", "Impulsions rouleau en trop (27 % des périodes)", problem="roller_extra")
    d = Issue("error", "Impulsions rouleau en trop (9 % des périodes)", problem="roller_extra")
    assert issue_key(a) == issue_key(b)
    assert issue_key(c) == issue_key(d)
    assert issue_key(a) != issue_key(c)


def test_confirmation_maintien_et_ignorer():
    monitor = HealthMonitor()
    noise = Issue("error", "Impulsions rouleau en trop (20 % des périodes)", problem="roller_extra")
    assert not monitor.feed([noise], 0.0) and not monitor.active  # une seule fenêtre : pas encore
    monitor.feed([noise], 4.0)
    assert len(monitor.active) == 1
    monitor.feed([], 20.0)
    assert len(monitor.active) == 1  # maintenue 30 s
    monitor.feed([], 40.0)
    assert not monitor.active
    reset = Issue("error", "L'Arduino a redémarré", problem="resets")
    monitor.feed([reset], 50.0)
    assert len(monitor.active) == 1  # immédiate
    monitor.mute(monitor.active[0].key)
    monitor.feed([reset], 54.0)
    assert not monitor.active


def test_coupure_usb_survit_a_la_deconnexion():
    monitor = HealthMonitor()
    store, stats, cfg = EventStore(), LinkStats(), Config()
    monitor.update(store, stats, cfg, 0.0, True)
    monitor.note_link_drop(1.0)
    monitor.update(store, stats, cfg, 1.1, False)
    assert [a.issue.problem for a in monitor.active] == ["link_loss"]
    monitor.note_link_drop(5.0)
    assert len(monitor.active) == 1 and "2 fois" in monitor.active[0].issue.title


# --- Contrôle du montage sur un tir enregistré --------------------------------------------


def test_tir_sain_rien_a_signaler():
    t_b, t_r, _ = simulate_run(seed=2)
    assert run_issues(t_b, t_r, Config()) == []


def test_tir_parasite_et_redemarrages():
    t_b, t_r, _ = simulate_run(seed=2, faults=SimFaults(spark_noise_roller=0.3))
    issues = run_issues(t_b, t_r, Config(), resets=2, link_lost=5)
    problems = [i.problem for i in issues]
    assert "noise_engine" in problems and "resets" in problems and "link_loss" in problems


def test_tir_aimant_mal_vu():
    t_b, t_r, _ = simulate_run(seed=2, faults=SimFaults(missed_roller=0.2))
    problems = [i.problem for i in run_issues(t_b, t_r, Config())]
    assert "roller_missing" in problems and "roller_extra" not in problems


# --- Mise en service ----------------------------------------------------------------------


class _Result:
    def __init__(self, level):
        self.level = level
        self.issues = [Issue(level, "souci")] if level != "ok" else []


def test_mise_en_service_dans_l_ordre():
    cfg = Config()
    assert next_milestone(milestones(cfg, False)).key == "plan"
    cfg.plan_reviewed = True
    assert next_milestone(milestones(cfg, False)).key == "firmware"
    cfg.firmware_seen = "1.0"
    step = next_milestone(milestones(cfg, False))
    assert step.key == "firmware" and step.level == "error"
    cfg.firmware_seen = FIRMWARE_VERSION
    assert next_milestone(milestones(cfg, False)).key == "check"
    cfg.last_check = {"passed": True, "simulated": True, "date": "x"}
    step = next_milestone(milestones(cfg, False))
    assert step.key == "check" and "simulateur" in step.detail
    cfg.last_check = {"passed": True, "simulated": False, "date": "x"}
    assert next_milestone(milestones(cfg, False)).key == "roller"
    cfg.roller_confirmed = True
    assert next_milestone(milestones(cfg, False)).key == "inertia"
    cfg.inertia_measured = True
    assert next_milestone(milestones(cfg, False)).key == "first_run"
    assert next_milestone(milestones(cfg, True)) is None


def test_plan_avec_erreur_bloque_la_mise_en_service():
    cfg = Config(plan_reviewed=True)
    inst = Installation(roller_gnd_tied=False)
    cfg.installation = inst.to_dict()
    step = next_milestone(milestones(cfg, False))
    assert step.key == "plan" and step.level == "error"


def test_bilan_de_verification():
    keys = ["a", "b", "c"]
    titles = {"a": "A", "b": "B", "c": "C"}
    ok = check_record({k: _Result("ok") for k in keys}, False, "d", keys, titles)
    assert ok["passed"] and ok["summary"] == "montage validé"
    bad = check_record({"a": _Result("ok"), "b": _Result("error")}, False, "d", keys, titles)
    assert not bad["passed"] and "B" in bad["summary"] and bad["issues"]["b"] == ["souci"]
    partial = check_record({"a": _Result("ok"), "b": _Result("warn")}, False, "d", keys, titles)
    assert not partial["passed"] and "C" in partial["summary"]


def test_reglages_relus_avec_les_nouveaux_champs():
    cfg = Config.from_dict({"plan_reviewed": True, "last_check": "abîmé", "inertia_measured": True})
    assert cfg.plan_reviewed and cfg.inertia_measured and cfg.last_check == {}


# --- Paquet d'aide ------------------------------------------------------------------------


def test_paquet_d_aide(tmp_path):
    cfg = Config(plan_reviewed=True, last_check={"date": "01/12/2026", "summary": "montage validé", "passed": True,
                                                  "steps": {"plan": "ok"}, "issues": {"plan": []}})
    run = tmp_path / "tir.json"
    run.write_text("{}", encoding="utf-8")
    log = tmp_path / "erreurs.log"
    log.write_text("x" * 400_000, encoding="utf-8")
    stats = LinkStats(firmware="2.2", received_b=10, resets=1)
    alert = Issue("error", "Les étincelles créent de fausses impulsions rouleau", "détail", "noise_engine")
    path = build_bundle(tmp_path / bundle_name(), cfg, stats=stats, connected=True, alerts=[alert],
                        terminal=["#READY", "> PING"], runs=[run, tmp_path / "absent.json"],
                        schematic_svg="<svg/>", log_path=log)
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        assert {"LISEZMOI.txt", "plan_de_montage.txt", "reglages.json", "schema.svg", "terminal.txt",
                "erreurs.log", "tirs/tir.json"} <= names
        summary = archive.read("LISEZMOI.txt").decode("utf-8")
        assert "fausses impulsions" in summary and "montage validé" in summary and "redémarrages : 1" in summary
        assert json.loads(archive.read("reglages.json"))["plan_reviewed"] is True
        assert len(archive.read("erreurs.log")) <= 300_000
    assert "Contrôle du plan" in plan_text(cfg)
