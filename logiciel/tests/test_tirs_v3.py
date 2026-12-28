"""Contrôles de la chaîne de mesure, sur des signaux de fréquence connue."""
import os

import numpy as np
import pytest

from banc.config import Config
from banc.processing import analyse_run, live_values
from banc.protocol import EventStore, StreamParser
from banc.simulator import SimFaults, simulate_run
from banc.storage import SavedRun, crop_run, load_run, save_to_library, set_favorite


@pytest.mark.parametrize("magnets", [1, 2, 4])
def test_constant_speed_between_first_and_last_pulse(magnets):
    cfg = Config(roller_diameter_mm=200, pulses_per_rev=magnets)
    # 10 tours/s, avec 1 seconde de moteur seul à chaque extrémité.
    roller = np.arange(1_000_000, 3_000_001, 100_000 // magnets)
    result = analyse_run(np.arange(0, 4_000_001, 10000), roller, cfg)
    inside = (result.t >= 1) & (result.t <= 3)
    speed = np.pi * .2 * 10 * 3.6
    assert np.allclose(result.speed_kmh[inside], speed)
    assert not result.speed_kmh[~inside].any()
    assert result.power_ch.max() < 1e-6
    live = live_values(np.array([]), roller, roller[-1], cfg)
    assert live.speed_kmh == pytest.approx(speed)


def test_no_turn_across_gap_or_edge_noise():
    first = np.arange(0, 2_000_001, 100000)
    second = first + 6_000_000
    pulses = np.r_[-500, first, second, second[-1] + 500]
    r = analyse_run([], pulses, Config(roller_diameter_mm=200))
    assert r.removed == 2
    assert r.max_speed == pytest.approx(np.pi * .2 * 10 * 3.6)
    assert not r.speed_kmh[(r.t > 2.01) & (r.t < 6)].any()
    assert r.power_ch.max() < 1e-6
    assert live_values(np.array([]), np.r_[first, second[0]], second[0], Config()).speed_kmh == 0


def test_crop_keeps_original_and_synchronized_channels(tmp_path):
    cfg = Config()
    run = SavedRun(None, "original", "01/01", simulated=True, t_b_us=list(range(100, 3000000, 10000)),
                   t_r_us=list(range(100, 3000000, 50000)), lambda_us=[1, 500100, 1000100, 2500000],
                   lambda_raw=[1, 2, 3, 4], resets_us=[200, 1500100], engine_temp=[65, 80])
    path = save_to_library(run, run.analyse(), cfg, tmp_path)
    raw = path.read_bytes()
    copy = crop_run(run, .5, 2)
    new = save_to_library(copy, copy.analyse(), cfg, tmp_path)
    assert path != new and path.read_bytes() == raw
    saved = load_run(new)
    assert saved.simulated and saved.t_b_us[0] == saved.t_r_us[0] == 500100
    assert saved.t_r_us[-1] == 2000100
    assert saved.lambda_raw == [2, 3] and saved.resets_us == [1500100]
    assert not saved.engine_temp
    with pytest.raises(ValueError):
        crop_run(run, 0, .01)


def test_usb_button_is_distinct_from_measurements():
    parser = StreamParser(EventStore())
    for line in ("#BUTTON", "B,10001", "R,10003", "#BUTTON", "#BUTTON,noise"):
        parser.parse_line(line)
    assert parser.stats.button_presses == 2
    assert parser.stats.received_b == parser.stats.received_r == 1


@pytest.mark.parametrize("noise", ["rien", "deux", "rares", "denses", "secteur"])
def test_rpm_is_zero_once_engine_stopped(noise):
    """Moteur coupé : ni palier, ni régime inventé par les parasites du fil bougie."""
    b, r, _ = simulate_run()
    stop = 11_000_000
    rng = np.random.default_rng(1)
    extra = {"rien": [], "deux": [stop + 2_000_000, stop + 2_020_000],
             "rares": stop + 100_000 + rng.integers(0, 4_500_000, 22),
             "denses": stop + 100_000 + rng.integers(0, 4_500_000, 90),
             "secteur": np.arange(stop + 700_000, stop + 4_500_000, 10_000)}[noise]
    cfg = Config(roller_diameter_mm=200, roller_inertia=.37)
    result = analyse_run(np.sort(np.r_[b[b < stop], np.asarray(extra, dtype=np.int64)]), r, cfg)
    reference = analyse_run(b, r, cfg)
    end = (stop - min(b[0], r[0])) / 1e6
    assert not result.rpm[result.t > end + .05].any()
    before = result.t < end - .5
    assert np.allclose(result.rpm[before], np.interp(result.t[before], reference.t, reference.rpm), rtol=.02)


def test_rpm_kept_while_engine_slows_down_or_idles():
    # 6000 tr/min, puis ralentissement régulier jusqu'à 700 tr/min, puis plus rien
    rpm = np.r_[np.full(300, 6000.), np.linspace(6000, 700, 120)]
    sparks = np.cumsum(60e6 / rpm).astype(np.int64)
    roller = np.arange(sparks[0], sparks[-1] + 3_000_000, 100_000)
    result = analyse_run(sparks, roller, Config())
    end = (sparks[-1] - sparks[0]) / 1e6
    assert (result.rpm[result.t < end - .3] > 700).all()
    assert not result.rpm[result.t > end + .05].any()
    # Au ralenti jusqu'au bout de l'enregistrement, le régime reste affiché
    b, r, _ = simulate_run(faults=SimFaults(misfire=.03, double_spark=.2))
    assert (analyse_run(b, r, Config()).rpm > 1000).all()


def test_favorite_keeps_date_and_pulses(tmp_path):
    cfg = Config()
    run = SavedRun(None, "essai", "01/01", t_r_us=list(range(100, 3000000, 50000)))
    path = save_to_library(run, run.analyse(), cfg, tmp_path)
    os.utime(path, (1_000_000_000, 1_000_000_000))
    set_favorite(path, True)
    saved = load_run(path)
    assert saved.favorite and saved.t_r_us == run.t_r_us and path.stat().st_mtime == 1_000_000_000
    assert load_run(save_to_library(saved, None, cfg, tmp_path)).favorite
    assert not crop_run(saved, .5, 2).favorite
    set_favorite(path, False)
    assert not load_run(path).favorite
