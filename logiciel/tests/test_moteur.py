"""Capteurs moteur du firmware 2.3 : température (MAX6675) et sonde lambda large bande sur A0."""
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from banc import simulator
from banc.bundle_replay import read_bundle, report
from banc.config import Config
from banc.engine_sensors import (
    LAMBDA_LINES,
    Richness,
    afr_from_volts,
    decode_max6675,
    encode_max6675,
    lambda_line,
    richness,
    sum_from_volts,
    temperature_check,
    volts_from_sum,
)
from banc.installation import Installation, check_plan
from banc.journal import build_journal, heat_drift
from banc.link import Link, firmware_has_engine_sensors
from banc.plan_history import changes, snapshot, wiring_keys
from banc.processing import analyse_run
from banc.protocol import EventStore, StreamParser
from banc.readiness import readiness
from banc.storage import SavedRun, attach_engine_data, load_run, save_to_library
from banc.support import build_bundle, recent_stream
from banc.tuning import analyse_tuning, richness_advice

SENSORS = {"engine_temp_sensor": "max6675", "lambda_sensor": "spartan"}


def parser():
    store = EventStore()
    return store, StreamParser(store)


# --- Température ------------------------------------------------------------------------------


def test_mot_max6675():
    assert decode_max6675("0AA8") == ("present", 85.25)  # le mot de la fiche technique du harnais simavr
    assert decode_max6675("0004") == ("ouvert", None)
    with pytest.raises(ValueError):
        decode_max6675("8000")  # bit 15 toujours à 0
    for value in (0.0, 21.5, 104.25, 512.0):
        assert decode_max6675(encode_max6675(value)) == ("present", value)


def test_lignes_temperature():
    _, p = parser()
    p.parse_line("#TEMP,absent")
    assert p.stats.engine_temp_status == "absent" and p.stats.fresh_engine_temp() is None
    p.parse_line("#TEMP,0AA8")
    assert p.stats.engine_temp_status == "present" and p.stats.fresh_engine_temp() == 85.25
    p.parse_line("#TEMP,0004")
    p.parse_line("#TEMP,0004")
    assert p.stats.engine_temp_status == "ouvert" and p.stats.engine_temp_c is None
    log, _ = p.log_since(0)
    assert log.count("#TEMP,absent") == 1 and sum("débranché" in line for line in log) == 1
    assert not any(line == "#TEMP,0AA8" for line in log)  # pas de quoi remplir le terminal
    p.parse_line("#TEMP,zz")
    assert p.stats.corrupted == 1


def test_feu_vert_avec_la_temperature():
    assert temperature_check(None, []) is None
    assert temperature_check(60.0, [])[0] == "warn" and "froid" in temperature_check(60.0, [])[1]
    assert "très chaud" in temperature_check(250.0, [])[1]
    assert temperature_check(110.0, [105.0, 108.0]) == ("ok", "Moteur à 110 °C, comme les tirs précédents")
    level, text = temperature_check(130.0, [105.0, 106.0, 104.0])
    assert level == "warn" and "plus chaud" in text and "attendez" in text
    checks = readiness(True, True, [], 2000.0, 10.0, Config(), engine_temp_c=106.0, previous_temps=[105.0])
    rest = [c for c in checks if c.key == "rest"]
    assert len(rest) == 1 and rest[0].level == "ok"  # la température remplace le décompte de 90 s
    checks = readiness(True, True, [], 2000.0, 10.0, Config())
    assert [c.level for c in checks if c.key == "rest"] == ["warn"]


# --- Sonde lambda -----------------------------------------------------------------------------


def test_droites_des_controleurs():
    assert afr_from_volts(2.5, LAMBDA_LINES["spartan"])[0] == pytest.approx(15.0)
    assert afr_from_volts([0.5, 4.5], LAMBDA_LINES["aem"]) == pytest.approx([8.5, 18.0])
    assert afr_from_volts(5.0, LAMBDA_LINES["lc2"])[0] == pytest.approx(22.39)
    assert np.isnan(afr_from_volts(0.2, LAMBDA_LINES["aem"])[0])  # sous 0,5 V : sonde pas prête
    assert volts_from_sum(sum_from_volts(3.3)) == pytest.approx(3.3, abs=0.001)
    assert lambda_line(Installation()) is None
    custom = Installation(lambda_sensor="autre", lambda_v_low=1.0, lambda_afr_low=9.0, lambda_v_high=4.0,
                          lambda_afr_high=19.0)
    assert lambda_line(custom) == (1.0, 9.0, 4.0, 19.0)


def test_plan_avec_capteurs_moteur():
    inst = Installation.from_dict({**SENSORS, "lambda_sensor": "inconnue"})
    assert inst.lambda_sensor == "aucun" and inst.engine_temp_sensor == "max6675"
    titles = [f.title for f in check_plan(Installation.from_dict(SENSORS), Config())]
    assert any("MAX6675" in t for t in titles) and any("A0" in t for t in titles)
    broken = Installation(lambda_sensor="autre", lambda_v_low=4.0, lambda_v_high=1.0)
    assert lambda_line(broken) is None
    assert any(f.level == "error" and "impossible" in f.title for f in check_plan(broken, Config()))
    # La vérification guidée ne teste pas ces capteurs : en ajouter un ne demande pas de la refaire
    assert "lambda_sensor" not in wiring_keys()
    before = snapshot(Config())
    after = snapshot(Config(installation=SENSORS))
    assert "Sonde lambda : Aucune → 14Point7 Spartan 2" in changes(before, after)


def test_lignes_lambda():
    store, p = parser()
    p.parse_line("#READY,BancPuissance_UNO,2.3,115200")
    assert p.stats.lambda_on is False
    p.parse_line("#OK,LA,1")
    assert p.stats.lambda_on is True
    for i in range(10):
        p.parse_line(f"L,{1_000_000 + i * 50_000},{4092}")
    p.parse_line("L,2000000,9999")  # au-delà de 8 × 1023 : ligne abîmée
    t, raw = store.lambda_window(0, 10**9)
    assert len(t) == 10 and set(raw.tolist()) == {4092}
    assert p.stats.received_l == 10 and p.stats.fresh_lambda() == 4092 and p.stats.corrupted == 1
    p.parse_line("#READY,BancPuissance_UNO,2.3,115200")  # redémarrage : le firmware repart sonde coupée
    assert p.stats.lambda_on is False


def test_simulateur_et_liaison():
    assert firmware_has_engine_sensors("2.3") and firmware_has_engine_sensors("simulateur")
    assert not firmware_has_engine_sensors("2.2") and not firmware_has_engine_sensors("?")
    arduino = simulator.VirtualArduino(simulator.VirtualBench())
    arduino.write_line("SET LA 1")
    arduino.advance(1.0)
    lines = arduino.read_lines()
    assert "#OK,LA,1" in lines and 18 <= sum(line.startswith("L,") for line in lines) <= 22
    assert any(line.startswith("#TEMP,") for line in lines)

    link = Link()
    cfg = Config(installation=SENSORS)
    link.connect_simulator(cfg)
    try:
        deadline = time.monotonic() + 3.0
        while not link.stats.firmware and time.monotonic() < deadline:
            time.sleep(0.02)
        link.sync_lambda(cfg)
        while ((link.stats.received_l < 5 or link.stats.fresh_engine_temp() is None)
               and time.monotonic() < deadline):
            time.sleep(0.02)
        assert link.stats.lambda_on and link.stats.received_l >= 5
        assert link.stats.fresh_engine_temp() is not None
        assert not link.sync_lambda(cfg)  # déjà active : rien à renvoyer
        link.virtual._reboot()
        while link.stats.lambda_on and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(0.05)
        assert link.sync_lambda(cfg, force=True)  # après un redémarrage, la demande est refaite
    finally:
        link.disconnect()


def lambda_run(lean: float, seed: int = 3, temps=(104.0, 118.0)):
    cfg = Config(installation=SENSORS)
    b, r, truth = simulator.simulate_run(variator_rpm=6400, seed=seed)
    lambda_us, lambda_raw = simulator.simulate_lambda(truth, lean_offset=lean, seed=seed)
    run = SavedRun(path=None, name="tir_dyno_2026-12-04_1000", date="04/12/2026 10:00", simulated=True,
                   t_b_us=b.tolist(), t_r_us=r.tolist(), lambda_us=lambda_us, lambda_raw=lambda_raw,
                   engine_temp=list(temps), config=cfg.to_dict())
    return cfg, run


def test_tir_avec_richesse_enregistre_et_relu(tmp_path):
    cfg, run = lambda_run(-0.3)
    result = run.analyse(cfg)
    rich = richness(result)
    assert rich.samples > 50 and 12.4 < rich.zone_afr < 13.0 and rich.leanest < 13.3
    path = save_to_library(run, result, cfg, tmp_path)
    again = load_run(path)
    assert again.lambda_raw == run.lambda_raw and again.engine_temp == [104.0, 118.0]
    assert again.summary["afr"] == pytest.approx(rich.zone_afr, abs=0.01) and again.summary["temp_start"] == 104.0
    reread = again.analyse()
    assert reread.engine_temp == (104.0, 118.0) and richness(reread).zone_afr == pytest.approx(rich.zone_afr)
    # Une autre droite dans le plan change les AFR au recalcul : les mesures brutes sont gardées
    aem = Config(installation={**SENSORS, "lambda_sensor": "aem"})
    assert richness(again.analyse(aem)).zone_afr != pytest.approx(rich.zone_afr)


def test_tir_sans_sonde():
    b, r, _ = simulator.simulate_run(seed=2)
    result = analyse_run(b, r, Config())
    attach_engine_data(result, SavedRun(path=None, name="x", date="", t_b_us=b.tolist(), t_r_us=r.tolist()), Config())
    assert richness(result) is None and result.engine_temp is None
    assert not [a for a in analyse_tuning(result, Config()).advice if a.topic == "Carburation"]


@pytest.mark.parametrize("lean, level, word", [(0.45, "attention", "pauvre"), (-0.3, "ok", "correcte"),
                                               (-1.25, "piste", "riche")])
def test_conseils_de_carburation(lean, level, word):
    cfg, run = lambda_run(lean)
    advice = [a for a in analyse_tuning(run.analyse(cfg), cfg).advice if a.topic == "Carburation"]
    assert advice[0].level == level and word in advice[0].title.lower()
    assert advice[-1].title.startswith("Sonde lambda : des repères")


def test_sonde_muette_pendant_le_tir():
    empty = Richness(np.zeros(0), np.zeros(0), False, float("nan"), float("nan"), 0.0, float("nan"), 2, 40)
    advice = richness_advice(empty)
    assert len(advice) == 1 and "pas assez de mesures" in advice[0].title


# --- Séance, paquet d'aide ---------------------------------------------------------------------


def test_derive_thermique_confirmee_par_le_thermocouple(monkeypatch):
    cfg = Config(roller_diameter_mm=200.0, roller_inertia=0.37)
    base = simulator.engine_torque
    entries = []
    start = datetime(2026, 12, 4, 10, 0)
    for i, (k, temp) in enumerate(((1.0, 100.0), (0.97, 112.0), (0.94, 124.0))):
        monkeypatch.setattr(simulator, "engine_torque", lambda rpm, throttle, k=k: base(rpm, throttle) * k)
        b, r, _ = simulator.simulate_run(variator_rpm=6400, seed=1)
        when = start + timedelta(minutes=3 * i)
        run = SavedRun(path=None, name=f"t{i}", date=when.strftime("%d/%m/%Y %H:%M"), t_b_us=b.tolist(),
                       t_r_us=r.tolist(), config=cfg.to_dict(), setup={"rollers": "5 g"}, engine_temp=[temp, temp + 12])
        entries.append((run, analyse_run(b, r, cfg)))
    text = heat_drift(build_journal(entries, {"rollers": "5 g"}))
    assert "100 → 124 °C" in text and "même température" in text


def test_paquet_avec_sonde_lambda(tmp_path):
    cfg = Config(installation=SENSORS)
    bench = simulator.VirtualBench(inertia=cfg.total_inertia, radius_m=cfg.roller_radius_m)
    arduino = simulator.VirtualArduino(bench)
    store = EventStore()
    p = StreamParser(store)
    arduino.write_line("SET LA 1")
    arduino.play_run(idle_s=1.0, wot_s=4.0, coast_s=3.0)
    for _ in range(160):
        arduino.advance(0.05)
        for line in arduino.read_lines():
            p.parse_line(line)
    stream = recent_stream(store)
    assert len(stream["raw_l"]) > 100 and len(stream["t_l"]) == len(stream["raw_l"])
    _, run = lambda_run(0.45)
    run_path = save_to_library(run, None, cfg, tmp_path / "tirs")
    bundle = build_bundle(tmp_path / "aide.zip", cfg, stats=p.stats, connected=True, simulated=True, stream=stream,
                          runs=[run_path], log_path=tmp_path / "absent.log")
    text = report(read_bundle(bundle))
    assert "Sonde lambda :" in text and "hors de la droite" in text
    assert "richesse :" in text and "moteur : 104 °C → 118 °C" in text
    assert "thermocouple : present" in read_bundle(bundle).summary
