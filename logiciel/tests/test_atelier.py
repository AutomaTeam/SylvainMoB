"""Apprentissage du bruit du banc, sons, relecture d'un paquet d'aide, rapport de séance, sauvegarde."""
import json
import sys
import wave
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from banc.backup import read_backup_config, restore_backup, write_backup
from banc.bundle_replay import read_bundle, replay_stream, report
from banc.config import Config
from banc.health import DEFAULT_LIMITS, LEARN_MIN_WINDOWS, HealthMonitor, learn_baseline, limits
from banc.journal import build_journal
from banc.processing import analyse_run
from banc.protocol import EventStore, StreamParser
from banc.session_report import export_session_pdf
from banc.simulator import SimFaults, VirtualArduino, VirtualBench, simulate_run
from banc.sounds import SOUNDS, Sounds, samples, write_wav
from banc.storage import SavedRun, save_to_library
from banc.support import build_bundle, recent_stream

# --- Une séance simulée surveillée, réutilisée par plusieurs tests --------------------------


def monitored_session(faults=None, seconds=40, seed=1):
    cfg = Config()
    bench = VirtualBench(inertia=cfg.total_inertia, radius_m=cfg.roller_radius_m,
                         pulses_per_rev=cfg.pulses_per_rev, faults=faults or SimFaults(), seed=seed)
    arduino = VirtualArduino(bench)
    store = EventStore()
    parser = StreamParser(store)
    monitor = HealthMonitor()
    clock = 0.0
    bench.reconnect_engine()
    arduino.play_script([(2.0, 0), (6.0, 0.6), (4.0, 0.2), (6.0, 0.8), (4.0, 0), (20.0, 0.5)])
    for _ in range(round(seconds / 0.05)):
        arduino.advance(0.05)
        for line in arduino.read_lines():
            parser.parse_line(line)
        clock += 0.05
        monitor.update(store, parser.stats, cfg, clock, True)
    return cfg, store, parser, monitor


# --- Apprentissage du bruit normal -----------------------------------------------------------


def test_pas_assez_de_mesures():
    assert not learn_baseline([{"roller_short": 0.01}] * (LEARN_MIN_WINDOWS - 1), "d").ok


def test_seuil_releve_sur_un_banc_plus_bruite():
    windows = [{"roller_short": 0.06, "spark_short": 0.01, "coincidence": 0.1}] * 8
    result = learn_baseline(windows, "04/12/2026")
    assert result.ok and "impulsions rouleau en trop" in result.message
    cfg = Config(health_baseline=result.baseline)
    assert limits(cfg)["roller_short"] == pytest.approx(0.09)
    assert limits(cfg)["spark_short"] == DEFAULT_LIMITS["spark_short"]  # jamais abaissé


def test_bruit_anormal_plafonne_et_signale():
    windows = [{"coincidence": 0.9, "roller_short": 0.5}] * 8
    result = learn_baseline(windows, "d")
    assert "trop fort pour être normal" in result.message
    current = limits(Config(health_baseline=result.baseline))
    assert current["coincidence"] == 0.8 and current["roller_short"] == pytest.approx(0.125)


def test_seuils_abimes_ignores():
    cfg = Config.from_dict({"health_baseline": {"limits": {"roller_short": "x", "coincidence": 99}}})
    assert limits(cfg)["roller_short"] == DEFAULT_LIMITS["roller_short"]
    assert limits(cfg)["coincidence"] == 0.8
    assert Config.from_dict({"health_baseline": "abîmé"}).health_baseline == {}


def test_la_surveillance_garde_les_fenetres_moteur_en_marche():
    _, _, _, monitor = monitored_session()
    assert len(monitor.samples) >= LEARN_MIN_WINDOWS
    assert any("roller_short" in s for s in monitor.samples)
    assert learn_baseline(list(monitor.samples), "d").ok


# --- Sons --------------------------------------------------------------------------------------


def test_sons_synthetises(tmp_path):
    for name, notes in SOUNDS.items():
        path = write_wav(tmp_path / f"{name}.wav", notes)
        with wave.open(str(path)) as wav:
            assert wav.getframerate() == 22_050 and wav.getnframes() > 1000
    assert max(abs(int.from_bytes(samples([(440, 0.05)])[i:i + 2], "little", signed=True))
               for i in range(0, 2000, 2)) < 32767


def test_sons_muets_et_desactives(tmp_path):
    sounds = Sounds(tmp_path)
    sounds.silent = True
    sounds.play("depart")
    sounds.play("inconnu")
    sounds.enabled = False
    sounds.play("fin")
    assert sounds.played == ["depart"]


# --- Relecture d'un paquet d'aide --------------------------------------------------------------


def test_paquet_avec_flux_rejoue(tmp_path):
    cfg, store, parser, monitor = monitored_session(SimFaults(spark_noise_roller=0.4))
    stream = recent_stream(store, list(monitor.windows))
    assert stream["duration_s"] > 30 and stream["windows"]
    t_b, t_r, _ = simulate_run(seed=3)
    run = SavedRun(path=None, name="tir_dyno_2026-12-04_1000", date="04/12/2026 10:00", simulated=True,
                   t_b_us=t_b.tolist(), t_r_us=t_r.tolist(), config=cfg.to_dict())
    run_path = save_to_library(run, analyse_run(t_b, t_r, cfg), cfg, tmp_path / "tirs")
    bundle_path = build_bundle(tmp_path / "aide.zip", cfg, stats=parser.stats, connected=True, runs=[run_path],
                               stream=stream, log_path=tmp_path / "absent.log")
    bundle = read_bundle(bundle_path)
    assert bundle.stream and len(bundle.runs) == 1
    windows = replay_stream(bundle.stream, bundle.cfg)
    assert any("fausses impulsions rouleau" in p for w in windows for p in w.problems)
    text = report(bundle)
    assert "Grandeurs par fenêtre" in text and "tir_dyno_2026-12-04_1000" in text
    assert "Ce qu'un apprentissage sur ce flux donnerait" in text


def test_paquet_ancien_sans_flux_et_faux_paquet(tmp_path):
    old = build_bundle(tmp_path / "vieux.zip", Config(), log_path=tmp_path / "absent.log")
    assert "Pas de flux brut" in report(read_bundle(old))
    fake = tmp_path / "autre.zip"
    with zipfile.ZipFile(fake, "w") as archive:
        archive.writestr("x.txt", "x")
    with pytest.raises(ValueError):
        read_bundle(fake)


# --- Rapport de séance -------------------------------------------------------------------------


def test_rapport_de_seance_pdf(tmp_path):
    cfg = Config(roller_diameter_mm=200.0, roller_inertia=0.37)
    start = datetime(2026, 11, 8, 14, 0)
    entries = []
    for i, (setup, variator) in enumerate([({"rollers": "6 g"}, 5200)] * 3 + [({"rollers": "5 g"}, 6500)] * 3):
        b, r, _ = simulate_run(variator_rpm=variator, seed=i)
        when = start + timedelta(minutes=3 * i)
        run = SavedRun(path=None, name=f"tir_dyno_{when:%Y-%m-%d_%H%M}", date=when.strftime("%d/%m/%Y %H:%M"),
                       simulated=True, t_b_us=b.tolist(), t_r_us=r.tolist(), config=cfg.to_dict(), setup=setup,
                       notes="essai" if i == 0 else "")
        entries.append((run, analyse_run(b, r, cfg)))
    journal = build_journal(entries, {"rollers": "5 g"})
    path = export_session_pdf(tmp_path / "seance.pdf", journal, "Mobylette", "séance du 08/11/2026", True)
    data = path.read_bytes()
    assert data.startswith(b"%PDF") and data.count(b"/Type /Page") >= 3


def test_rapport_de_seance_vide(tmp_path):
    path = export_session_pdf(tmp_path / "vide.pdf", build_journal([], None), "Mobylette", "aucune")
    assert path.read_bytes().startswith(b"%PDF")


# --- Sauvegarde complète -----------------------------------------------------------------------


def test_sauvegarde_et_restauration(tmp_path):
    library = tmp_path / "tirs"
    library.mkdir()
    for name in ("a.json", "b.json"):
        (library / name).write_text(json.dumps({"name": name}), encoding="utf-8")
    cfg = Config(vehicle_name="Peugeot 103", pulses_per_rev=4)
    path, count = write_backup(tmp_path / "sauvegarde.zip", cfg, library)
    assert count == 2
    restored_cfg, n = read_backup_config(path)
    assert restored_cfg.vehicle_name == "Peugeot 103" and n == 2

    other = tmp_path / "autre_pc"
    other.mkdir()
    (other / "a.json").write_text("garde", encoding="utf-8")
    result = restore_backup(path, other)
    assert (result.added, result.skipped) == (1, 1)
    assert (other / "a.json").read_text(encoding="utf-8") == "garde"  # jamais écrasé
    assert result.cfg.pulses_per_rev == 4


def test_restauration_refuse_un_autre_zip(tmp_path):
    fake = tmp_path / "x.zip"
    with zipfile.ZipFile(fake, "w") as archive:
        archive.writestr("reglages.json", "{}")
    with pytest.raises(ValueError):
        read_backup_config(fake)


def test_restauration_sans_chemin_venu_du_zip(tmp_path):
    path = tmp_path / "piege.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("sauvegarde_banc.txt", "x")
        archive.writestr("reglages.json", "{}")
        archive.writestr("tirs/../../evade.json", "{}")
    library = tmp_path / "lib"
    restore_backup(path, library)
    assert (library / "evade.json").exists() and not (tmp_path / "evade.json").exists()
