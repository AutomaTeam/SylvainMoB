"""Non-régressions des défauts trouvés en attaquant le logiciel avec des données hostiles."""
import random
import re
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_bootloader import FakeBootloader

from banc import FIRMWARE_VERSION, flasher
from banc.config import Config
from banc.diagnostics import autotest_verdict, firmware_is_outdated, health_report
from banc.flasher import FlashError, firmware_hex_path, flash_image, parse_intel_hex
from banc.link import Link
from banc.processing import analyse_run, live_values, pulse_rate, repair_roller_pulses, result_from_table
from banc.protocol import EventStore, LinkStats, StreamParser, WRAP_US
from banc.simulator import SimFaults, VirtualArduino, VirtualBench, simulate_run
from banc.storage import SavedRun, export_xlsx, load_run, save_excel_beside, save_to_library, write_csv


def sim_config(**overrides) -> Config:
    """Réglages du rouleau du simulateur (200 mm, 0,37 kg·m²), indépendants des valeurs par défaut."""
    values = {"roller_diameter_mm": 200.0, "roller_inertia": 0.37}
    values.update(overrides)
    return Config(**values)

ROOT = Path(__file__).resolve().parents[2]


def make_parser():
    store = EventStore()
    return store, StreamParser(store)


# --- Décodeur -----------------------------------------------------------------

@pytest.mark.parametrize("line", ["#CFG,x,y", "#CFG,1", "#READY", "#", "#OK", "#PONG", "#OK,RST,x"])
def test_ligne_de_service_abimee_ne_leve_jamais(line):
    _, parser = make_parser()
    parser.parse_line(line)


def test_octets_aleatoires_ne_levent_jamais():
    for seed in range(100):
        rnd = random.Random(seed)
        _, parser = make_parser()
        parser.feed(bytes(rnd.randrange(256) for _ in range(rnd.randint(0, 2000))))


def test_redemarrage_sans_ready_ne_verrouille_pas_le_decodeur():
    """Le #READY a pu être perdu : les lignes suivantes doivent quand même être acceptées."""
    store, parser = make_parser()
    for i in range(30):
        parser.parse_line(f"B,{100_000_000 + i * 10_000}")
    for i in range(30):
        parser.parse_line(f"B,{1_000 + i * 10_000}")
    b = store.tail(100)[0]
    assert parser.stats.resets == 1
    assert parser.stats.corrupted == 1, "seule la première ligne, encore suspecte, est écartée"
    assert len(b) == 59
    assert np.all(np.diff(b) > 0), "la chronologie reste croissante"


def test_une_ligne_aberrante_isolee_n_est_pas_un_redemarrage():
    store, parser = make_parser()
    parser.parse_line("B,1000000")
    parser.parse_line("B,90000000")
    parser.parse_line("B,1010000")
    assert parser.stats.corrupted == 1
    assert parser.stats.resets == 0
    assert store.tail(10)[0].tolist() == [1000000, 1010000]


def test_ligne_alteree_plausible_garde_les_impulsions_triees():
    store, parser = make_parser()
    for i in range(20):
        parser.parse_line(f"B,{1_000_000 + i * 10_000}")
    parser.parse_line("B,2500000")  # chiffre altéré : 1,3 s d'avance, sous le seuil de rejet
    for i in range(20, 40):
        parser.parse_line(f"B,{1_000_000 + i * 10_000}")
    assert np.all(np.diff(store.tail(100)[0]) > 0)


def test_horodatage_au_dela_de_32_bits_refuse():
    store, parser = make_parser()
    parser.parse_line("B,1000")
    parser.parse_line("B,9999999999")
    assert parser.stats.corrupted == 1
    assert len(store.tail(10)[0]) == 1


def test_flot_sans_fin_de_ligne_ne_fait_pas_grossir_la_memoire():
    _, parser = make_parser()
    for _ in range(100):
        parser.feed(b"x" * 1000)
    assert len(parser._buffer) <= 4096


def test_journal_lit_uniquement_les_nouvelles_lignes_meme_identiques():
    _, parser = make_parser()
    parser.parse_line("#PONG")
    lines, seen = parser.log_since(0)
    assert lines == ["#PONG"]
    parser.parse_line("#PONG")
    lines, seen = parser.log_since(seen)
    assert lines == ["#PONG"], "deux réponses identiques doivent apparaître toutes les deux"
    assert parser.log_since(seen)[0] == []


def test_ping_indique_la_version():
    _, parser = make_parser()
    parser.parse_line("#PONG,2.1")
    assert parser.stats.firmware == "2.1"


def test_le_thread_de_lecture_survit_a_une_exception(monkeypatch):
    link = Link()
    link.connect_simulator(sim_config())
    try:
        original = link.parser.parse_line
        calls = {"n": 0}

        def boom(line):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("panne simulée")
            original(line)

        monkeypatch.setattr(link.parser, "parse_line", boom)
        import time
        time.sleep(0.8)
        assert calls["n"] > 1
        assert link._thread.is_alive()
    finally:
        link.disconnect()


# --- Calculs ------------------------------------------------------------------

@pytest.mark.parametrize("b,r", [
    ([1000], []), ([], [1000]), ([], [1000, 2000]), ([], [1000, 2000, 3000]),
    ([], [1000, 1000, 2000, 2000, 3000, 3000, 4000, 4000, 5000]),
    ([1000, 1000, 1000, 2000, 3000, 3000], []),
    ([5000, 1000, 3000, 2000, 9000, 7000], [9000, 1000, 5000, 3000, 7000, 2000, 11000, 13000]),
    ([], [0, 10_000, 20_000, 3_600_000_000, 3_600_010_000, 3_600_020_000]),
    ([-5000, -3000, -1000], [-4000, -2000, 0, 2000, 4000]),
    ([], [i * 2_400_000 for i in range(12)]),
    ([], [i * 100 for i in range(3000)]),
])
@pytest.mark.parametrize("pulses", [1, 4, 60])
def test_series_pathologiques(b, r, pulses):
    result = analyse_run(b, r, sim_config(pulses_per_rev=pulses))
    for values in (result.rpm, result.speed_kmh, result.power_ch, result.torque_engine):
        assert np.all(np.isfinite(values))


def test_fuzz_analyse_toujours_finie():
    rng = np.random.default_rng(3)
    for seed in range(150):
        rnd = random.Random(seed)
        n_b, n_r = rnd.randint(1, 300), rnd.randint(1, 300)
        scale = 10 ** rnd.uniform(2, 7)
        b = np.cumsum(rng.exponential(scale, n_b)).astype(np.int64)
        r = np.cumsum(rng.exponential(scale, n_r)).astype(np.int64)
        cfg = sim_config(pulses_per_rev=rnd.choice([1, 2, 4, 12]), smoothing_s=rnd.choice([0.1, 0.5, 2.0]),
                     losses_enabled=rnd.random() < 0.3, atmos_enabled=rnd.random() < 0.3)
        result = analyse_run(b, r, cfg)
        assert np.all(np.isfinite(result.power_ch)) and np.all(np.isfinite(result.curve_power))
        live_values(b[-80:], r[-80:], int(max(b[-1], r[-1])), cfg)


def test_long_tir_reste_rapide():
    """L'analyse tourne dans l'interface : un long tir ne doit pas la figer."""
    import time
    faults = SimFaults(missed_roller=0.05, false_roller=0.5, misfire=0.02)
    b, r, _ = simulate_run(seed=1, faults=faults, pulses_per_rev=12, idle_s=2, wot_s=40, coast_s=40)
    start = time.perf_counter()
    analyse_run(b, r, sim_config(pulses_per_rev=12))
    assert time.perf_counter() - start < 1.0


def test_derniere_periode_ecartee_plutot_qu_inventee():
    t = np.arange(40) * 0.04
    repair = repair_roller_pulses(np.delete(t, 38))  # avant-dernière impulsion perdue
    assert repair.inserted_count == 0
    assert np.all(np.diff(repair.times) < 0.05)
    assert len(repair.times) == 38


def test_impulsion_perdue_au_tout_debut_du_tir():
    t = (-20 + np.sqrt(400 + 2 * 40 * np.arange(1, 70) * 2 * np.pi)) / 40
    repair = repair_roller_pulses(np.delete(t, 2))
    assert repair.inserted_count == 1
    assert np.max(np.abs(repair.times - t)) < 0.03


def test_fichier_relu_avec_temps_dupliques():
    t = [0.0, 0.05, 0.05, 0.1, 0.15, 0.2, 0.25, 0.3]
    result = result_from_table(t, [3000.0] * 8, [10.0] * 8, [1.0] * 8, [1.0] * 8, sim_config())
    assert len(result.t) == 7
    assert np.all(np.isfinite(result.alpha))


def test_pulse_rate():
    times = np.arange(0, 2_000_000, 10_000)
    assert pulse_rate(times, 2_000_000) == pytest.approx(100.0, rel=0.02)
    assert pulse_rate(times, 9_000_000) == 0.0
    assert pulse_rate(np.zeros(0), 0) == 0.0


# --- Fichiers -----------------------------------------------------------------

def test_tir_sans_resultat_garde_ses_impulsions(tmp_path):
    """Même si le calcul échoue, les impulsions brutes doivent survivre."""
    b, r, _ = simulate_run()
    run = SavedRun(path=None, name="tir", date="", t_b_us=b.tolist(), t_r_us=r.tolist())
    path = save_to_library(run, None, sim_config(), tmp_path)
    loaded = load_run(path)
    assert len(loaded.t_r_us) == len(r)
    assert loaded.summary == {}
    assert loaded.analyse().peak_power > 1.0


def test_classeur_a_cote_du_csv_sans_ecrasement(tmp_path):
    b, r, _ = simulate_run()
    result = analyse_run(b, r, sim_config())
    run = SavedRun(path=None, name="tir", date="")
    csv_path = write_csv(tmp_path / "tir_dyno.csv", result)
    first = save_excel_beside(csv_path, run, result, sim_config())
    second = save_excel_beside(csv_path, run, result, sim_config())
    assert first.name == "tir_dyno.xlsx"
    assert second.name == "tir_dyno_2.xlsx"


# --- Diagnostic ---------------------------------------------------------------

def test_verdict_autotest():
    assert autotest_verdict(100.0, 10.0)[0].level == "ok"
    crossed = autotest_verdict(10.0, 100.0)
    assert "croisés" in crossed[0].title
    missing = autotest_verdict(0.0, 10.0)
    assert len(missing) == 1 and "D2" in missing[0].title
    assert len(autotest_verdict(0.0, 0.0)) == 2


def test_autotest_du_simulateur_de_bout_en_bout():
    bench = VirtualBench(seed=2)
    arduino = VirtualArduino(bench)
    store, parser = make_parser()
    arduino.write_line("TEST 1000 100")
    for _ in range(40):
        arduino.advance(0.05)
        for line in arduino.read_lines():
            parser.parse_line(line)
    now = store.latest_us
    b, r = store.tail(400)
    assert pulse_rate(b, now) == pytest.approx(100.0, abs=5.0)
    assert pulse_rate(r, now) == pytest.approx(10.0, abs=1.0)
    assert autotest_verdict(pulse_rate(b, now), pulse_rate(r, now))[0].level == "ok"


def test_firmware_perime_signale():
    assert firmware_is_outdated(LinkStats(firmware="1.0"))
    assert not firmware_is_outdated(LinkStats(firmware=FIRMWARE_VERSION))
    assert not firmware_is_outdated(LinkStats(firmware="simulateur"))
    assert not firmware_is_outdated(LinkStats(firmware=""))
    report = health_report(LinkStats(firmware="1.0"), 0.0, 0.0, sim_config(), check_signals=False)
    assert report[0].level == "warn" and "Câblage" in report[0].detail
    assert len(report) == 1


# --- Téléversement ------------------------------------------------------------

@pytest.fixture
def image():
    return bytes(range(256)) * 2 + b"\x01\x02\x03"


def test_televersement_complet(image):
    loader = FakeBootloader()
    chip = flash_image("COM9", image, opener=lambda _device, baud: loader.open(baud))
    assert chip == "ATmega328P"
    assert loader.flash[:len(image)] == image
    assert loader.pages_written == 5  # 515 octets : 5 pages de 128
    assert loader.flash[len(image):640] == b"\xFF" * (640 - len(image))
    assert loader.left_programming


def test_televersement_carte_clone_a_57600_bauds(image):
    loader = FakeBootloader(baud=57600)
    flash_image("COM9", image, opener=lambda _device, baud: loader.open(baud))
    assert loader.opened_bauds == [115200, 57600]
    assert loader.flash[:len(image)] == image


def test_televersement_aucune_carte(image):
    loader = FakeBootloader(baud=9600)
    with pytest.raises(FlashError, match="ne répond"):
        flash_image("COM9", image, opener=lambda _device, baud: loader.open(baud))


def test_televersement_mauvaise_carte(image):
    loader = FakeBootloader(signature=bytes((0x1E, 0x98, 0x01)))
    with pytest.raises(FlashError, match="pas une UNO"):
        flash_image("COM9", image, opener=lambda _device, baud: loader.open(baud))
    assert loader.pages_written == 0, "rien ne doit être écrit sur une autre carte"


def test_televersement_relecture_fausse_detectee(image):
    loader = FakeBootloader(corrupt_read=True)
    with pytest.raises(FlashError, match="Relecture"):
        flash_image("COM9", image, opener=lambda _device, baud: loader.open(baud))
    assert not loader.left_programming


def test_televersement_carte_debranchee_en_route(image):
    loader = FakeBootloader(silent_after_pages=2)
    with pytest.raises(FlashError, match="cessé de répondre"):
        flash_image("COM9", image, opener=lambda _device, baud: loader.open(baud))


def test_televersement_port_occupe(image):
    import serial

    def refuse(_device, _baud):
        raise serial.SerialException("accès refusé")

    with pytest.raises(FlashError, match="Impossible d'ouvrir"):
        flash_image("COM9", image, opener=refuse)


def test_port_toujours_refermé(image):
    loader = FakeBootloader()
    ports = []

    def opener(_device, baud):
        ports.append(loader.open(baud))
        return ports[-1]

    flash_image("COM9", image, opener=opener)
    assert all(port.closed for port in ports)


def test_lecture_hex():
    # Exemples construits à la main, sommes de contrôle comprises
    assert parse_intel_hex(":0400000001020304F2\n:00000001FF\n") == b"\x01\x02\x03\x04"
    # Un trou avant l'adresse de départ est comblé par 0xFF, la valeur d'une mémoire effacée
    assert parse_intel_hex(":0200020001FFFC\n:00000001FF\n") == b"\xFF\xFF\x01\xFF"
    for broken in (":0400000001020304F3\n:00000001FF\n", ":0400000001020304F2\n", "pas un fichier\n", "", ":04\n"):
        with pytest.raises(FlashError):
            parse_intel_hex(broken)


def test_firmware_fourni_a_jour_et_valide():
    """Le .hex livré doit correspondre au croquis et à la version attendue par le logiciel."""
    source = (ROOT / "firmware/BancPuissance_UNO/BancPuissance_UNO.ino").read_text(encoding="utf-8")
    version = re.search(r'#define FIRMWARE_VERSION "([^"]+)"', source).group(1)
    assert version == FIRMWARE_VERSION
    image = parse_intel_hex(firmware_hex_path().read_text(encoding="ascii"))
    assert 2000 < len(image) < flasher.MAX_IMAGE_SIZE
    assert b"#READY,BancPuissance_UNO," in image
    assert b"#PONG," in image
    assert FIRMWARE_VERSION.encode() in image
    # Le hex doit être plus récent que le croquis
    assert firmware_hex_path().stat().st_mtime >= (ROOT / "firmware/BancPuissance_UNO/BancPuissance_UNO.ino").stat().st_mtime
    assert image[:2] != b"\xFF\xFF"
    assert WRAP_US == 1 << 32


def test_classeur_excel_fichier_relu_sans_tir(tmp_path):
    b, r, _ = simulate_run()
    result = analyse_run(b, r, sim_config())
    assert export_xlsx(tmp_path / "t.xlsx", None, result, sim_config()).exists()
