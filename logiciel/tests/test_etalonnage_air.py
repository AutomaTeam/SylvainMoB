"""Étalonnage de l'inertie par masse tombante, et capteur d'air BME280 / BMP280."""
import time

import numpy as np
import pytest

from banc.air import (DATASHEET_ADC_P, DATASHEET_ADC_T, DATASHEET_EXAMPLE, compensate, encode_calibration,
                      encode_reading, parse_calibration)
from banc.config import Config
from banc.diagnostics import health_report
from banc.processing import inertia_from_drop
from banc.protocol import EventStore, LinkStats, StreamParser
from banc.simulator import SimFaults, VirtualArduino, VirtualBench, simulate_drop


# --- Masse tombante ----------------------------------------------------------

@pytest.mark.parametrize("inertia", [0.2, 0.37, 0.9])
def test_inertie_retrouvee_frottements_compris(inertia):
    """Le simulateur frotte (0,25 N·m + 0,002 N·m par rad/s) : la roue libre doit le compenser."""
    t_r = simulate_drop(inertia=inertia, mass_kg=8.0, radius_m=0.015, height_m=1.5)
    result = inertia_from_drop(t_r, 1, 8.0, 30.0)
    assert result.inertia == pytest.approx(inertia, rel=0.03), result
    assert result.friction_nm == pytest.approx(0.25 + 0.002 * 20, abs=0.08)
    assert result.warning == ""


def test_sans_compensation_des_frottements_l_erreur_serait_grande():
    """Garde-fou : prouve que la déduction des frottements sert vraiment."""
    t_r = simulate_drop(inertia=0.37, mass_kg=8.0, radius_m=0.015, height_m=1.5)
    result = inertia_from_drop(t_r, 1, 8.0, 30.0)
    naive = 8.0 * 0.015 * (9.81 - result.alpha_up * 0.015) / result.alpha_up
    assert naive > 0.37 * 1.1
    assert abs(result.inertia - 0.37) < abs(naive - 0.37) / 3


def test_quatre_aimants_et_defauts_de_capteur():
    faults = SimFaults(missed_roller=0.04, false_roller=0.2)
    t_r = simulate_drop(inertia=0.37, mass_kg=8.0, radius_m=0.015, pulses_per_rev=4, faults=faults, seed=4)
    assert inertia_from_drop(t_r, 4, 8.0, 30.0).inertia == pytest.approx(0.37, rel=0.04)


def test_lachers_repetes_concordants():
    values = [inertia_from_drop(simulate_drop(inertia=0.5, mass_kg=6.0, seed=seed), 1, 6.0, 30.0).inertia
              for seed in range(5)]
    assert np.std(values) / np.mean(values) < 0.02


@pytest.mark.parametrize("seed", range(8))
def test_rouleau_encore_lance_au_depart_du_lacher(seed):
    """Démarrer pendant que le rouleau ralentit encore : ce ralentissement n'est pas la chute."""
    import random

    bench = VirtualBench()
    bench.rng = random.Random(seed)
    bench.engine_connected = bench.running = False
    bench.omega = 40.0 + 5.0 * seed
    stamps = []

    def run(seconds):
        for _ in range(int(seconds / 0.0005)):
            stamps.extend(stamp for kind, stamp in bench.step(0.0005) if kind == "R")

    run(0.1 + 0.1 * seed)
    bench.start_drop(20.0, 0.03, 1.5)
    run(5.0)
    assert inertia_from_drop(stamps, 1, 20.0, 60.0).inertia == pytest.approx(bench.inertia, rel=0.03)


def test_ficelle_sur_le_rouleau_trop_peu_de_tours():
    # Rouleau de 200 mm et chute de 1,5 m : à peine plus de 2 tours
    t_r = simulate_drop(inertia=0.37, mass_kg=8.0, radius_m=0.1, height_m=1.5, coast_s=3.0)
    with pytest.raises(ValueError, match="Trop peu"):
        inertia_from_drop(t_r, 1, 8.0, 200.0)


def test_sans_roue_libre_avertit():
    t_r = simulate_drop(inertia=0.37, mass_kg=8.0, radius_m=0.015, coast_s=0.3)
    result = inertia_from_drop(t_r, 1, 8.0, 30.0)
    assert "roue libre" in result.warning
    assert result.inertia > 0.37  # surestimée, comme annoncé


def test_rien_enregistre_ou_saisie_absurde():
    with pytest.raises(ValueError):
        inertia_from_drop(np.zeros(0, dtype=np.int64), 1, 5.0, 30.0)
    with pytest.raises(ValueError):
        inertia_from_drop(simulate_drop(), 1, 0.0, 30.0)


def test_pendant_la_chute_le_moteur_simule_est_debranche():
    bench = VirtualBench(seed=1)
    bench.start_drop(5.0, 0.015)
    kinds = {kind for _ in range(12000) for kind, _stamp in bench.step(0.0005)}
    assert kinds == {"R"}, "aucune étincelle : la mobylette n'est pas sur le rouleau"
    bench.reconnect_engine()
    assert bench.engine_connected and bench.running


# --- Capteur d'air -------------------------------------------------------------

def test_compensation_exemple_de_la_fiche_bosch():
    temperature, pressure = compensate(DATASHEET_EXAMPLE, encode_reading(DATASHEET_ADC_T, DATASHEET_ADC_P))
    assert temperature == pytest.approx(25.08, abs=0.01)
    assert pressure == pytest.approx(1006.5327, abs=0.01)


def test_aller_retour_des_coefficients():
    assert parse_calibration(encode_calibration(DATASHEET_EXAMPLE)) == DATASHEET_EXAMPLE
    with pytest.raises(ValueError):
        parse_calibration("00")
    with pytest.raises(ValueError):
        compensate(DATASHEET_EXAMPLE, "0011")


def make_parser():
    store = EventStore()
    return StreamParser(store)


def test_decodeur_capteur_d_air():
    parser = make_parser()
    parser.parse_line("#READY,BancPuissance_UNO,2.2,115200")
    parser.parse_line(f"#AIRCAL,{encode_calibration(DATASHEET_EXAMPLE)}")
    parser.parse_line(f"#AIR,{encode_reading(DATASHEET_ADC_T, DATASHEET_ADC_P)}")
    air = parser.stats.fresh_air()
    assert air is not None and air[0] == pytest.approx(25.08, abs=0.01)
    assert parser.stats.air_status == "present"
    # Les mesures toutes les 2 s n'encombrent pas le terminal, les coefficients si
    lines, _ = parser.log_since(0)
    assert not any(line.startswith("#AIR,") for line in lines)
    assert any(line.startswith("#AIRCAL,") for line in lines)


def test_mesure_d_air_trop_ancienne_ignoree():
    stats = LinkStats(air_temp_c=20.0, air_pressure_hpa=1000.0, air_updated=time.monotonic() - 60)
    assert stats.fresh_air() is None


def test_mesure_d_air_avant_les_coefficients_ou_aberrante():
    parser = make_parser()
    parser.parse_line(f"#AIR,{encode_reading(DATASHEET_ADC_T, DATASHEET_ADC_P)}")
    assert parser.stats.fresh_air() is None
    parser.parse_line(f"#AIRCAL,{encode_calibration(DATASHEET_EXAMPLE)}")
    parser.parse_line("#AIR,FFFFFFFFFFFF")  # bus I2C débranché : que des 1
    assert parser.stats.fresh_air() is None
    parser.parse_line("#AIR,zz")
    assert parser.stats.corrupted == 2


def test_capteur_absent_et_redemarrage():
    parser = make_parser()
    parser.parse_line(f"#AIRCAL,{encode_calibration(DATASHEET_EXAMPLE)}")
    parser.parse_line(f"#AIR,{encode_reading(DATASHEET_ADC_T, DATASHEET_ADC_P)}")
    parser.parse_line("#READY,BancPuissance_UNO,2.2,115200")
    assert parser.stats.fresh_air() is None, "après un redémarrage, l'ancienne mesure ne vaut plus"
    parser.parse_line("#AIR,absent")
    assert parser.stats.air_status == "absent"
    report = health_report(parser.stats, 0.0, 0.0, Config(), check_signals=False)
    assert any("Pas de capteur d'air" in h.title and h.level == "info" for h in report)


def test_le_simulateur_a_un_capteur_d_air():
    arduino = VirtualArduino(VirtualBench(seed=1))
    parser = make_parser()
    arduino.advance(0.1)
    for line in arduino.read_lines():
        parser.parse_line(line)
    air = parser.stats.fresh_air()
    assert air is not None and air[1] == pytest.approx(1006.53, abs=0.01)
    report = health_report(parser.stats, 0.0, 0.0, Config(), check_signals=False)
    assert any("Capteur d'air : 25,1 °C" in h.title for h in report)
