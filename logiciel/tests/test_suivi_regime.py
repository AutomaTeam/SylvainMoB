"""La vitesse du rouleau doit suivre le régime : ce qui est corrigé, et ce qui ne doit surtout pas l'être."""
import numpy as np
import pytest

from banc.config import Config
from banc.processing import analyse_run
from banc.simulator import simulate_run


def bench(**changes) -> Config:
    return Config(**{"roller_diameter_mm": 200.0, "roller_inertia": 0.37, **changes})


def seconds(pulses):
    return (pulses - 1_000_000) / 1e6


def lose(roller, start, end, how):
    index = np.flatnonzero((seconds(roller) > start) & (seconds(roller) < end))
    return np.delete(roller, index if how == "tout" else index[::2])


def speed_error(result, truth, sparks, roller):
    shift = (1_000_000 - min(sparks[0], roller[0])) / 1e6
    inside = (result.t > 4.2) & (result.t < 9.0)
    return np.abs(result.speed_kmh - np.interp(result.t, truth["t"] + shift, truth["speed"]))[inside].max()


def pulses_from(speed_hz, times):
    """Instants (µs) où l'intégrale d'une fréquence franchit un entier."""
    turns = np.cumsum(speed_hz) * (times[1] - times[0])
    return (np.interp(np.arange(1, int(turns[-1])), turns, times) * 1e6).astype(np.int64) + 1_000_000


@pytest.mark.parametrize("variator", [0, 6000])
@pytest.mark.parametrize("start, end, how", [(5, 6, "tout"), (6, 8.8, "tout"), (5, 6, "moitié"), (6, 8.8, "moitié")])
def test_lost_roller_signal_is_rebuilt_and_reported(start, end, how, variator):
    sparks, roller, truth = simulate_run(seed=1, variator_rpm=variator)
    damaged = lose(roller, start, end, how)
    result = analyse_run(sparks, damaged, bench())
    assert len(result.corrected) == 1
    zone = result.corrected[0]
    shift = (1_000_000 - min(sparks[0], roller[0])) / 1e6
    # Tant que des impulsions perdues restent isolées, la réparation habituelle suffit : la zone commence après
    assert start + shift - 0.2 < zone.start < start + shift + 0.8
    assert zone.end == pytest.approx(end + shift, abs=0.2)
    assert speed_error(result, truth, sparks, damaged) < 2.0
    assert result.peak_power == pytest.approx(truth["power_ch"].max(), rel=0.12)
    message = next(a for a in result.anomalies if a.kind == "rouleau_corrige")
    assert message.t == zone.start and "régime" in message.message
    # La note ne baisse que si la correction touche la zone de tir
    lowered = any("déduite du régime" in reason for reason in result.quality_reasons)
    assert lowered == (zone.start < result.zone[1])
    assert not any(a.kind == "rouleau_coupure" for a in result.anomalies)


def test_option_off_keeps_the_measured_speed():
    sparks, roller, truth = simulate_run(seed=1)
    damaged = lose(roller, 5, 6, "moitié")
    result = analyse_run(sparks, damaged, bench(follow_engine=False))
    assert not result.corrected and speed_error(result, truth, sparks, damaged) > 15


@pytest.mark.parametrize("magnets", [1, 4])
@pytest.mark.parametrize("variator", [0, 6000])
def test_healthy_run_is_untouched(magnets, variator):
    sparks, roller, _ = simulate_run(seed=3, pulses_per_rev=magnets, variator_rpm=variator)
    with_it = analyse_run(sparks, roller, bench(pulses_per_rev=magnets))
    without = analyse_run(sparks, roller, bench(pulses_per_rev=magnets, follow_engine=False))
    assert not with_it.corrected and np.array_equal(with_it.speed_kmh, without.speed_kmh)


T = np.arange(0.0, 10.0, 1e-4)
BUMP = (T > 4.0) & (T < 5.0)


def run_shapes(rpm, roller_hz):
    return analyse_run(pulses_from(rpm / 60.0, T), pulses_from(roller_hz, T), bench())


def test_slipping_is_not_hidden():
    """Le régime s'emballe, le rouleau reste régulier : vrai patinage."""
    roller = np.full_like(T, 15.0)
    assert not run_shapes(np.where(BUMP, 8000.0, 5000.0), roller).corrected


def test_wrong_spark_signal_does_not_change_the_speed():
    """Une étincelle sur deux perdue : c'est le régime qui a tort."""
    assert not run_shapes(np.where(BUMP, 2500.0, 5000.0), np.full_like(T, 15.0)).corrected


def test_braked_roller_is_real():
    """Rouleau freiné puis relancé, moteur débrayé : variation progressive, donc vraie."""
    dip = 15.0 - 8.0 * np.clip(1.0 - np.abs(T - 5.0) / 1.5, 0.0, 1.0)
    assert not run_shapes(np.full_like(T, 5000.0), dip).corrected


def test_signal_lost_until_the_end_is_not_invented():
    sparks, roller, _ = simulate_run(seed=1)
    result = analyse_run(sparks, roller[seconds(roller) < 6.0], bench())
    assert not result.corrected and not result.speed_kmh[result.t > 6.5].any()


def test_cut_with_engine_stopped_stays_a_cut():
    sparks, roller, _ = simulate_run(seed=1)
    quiet = lambda p: p[(seconds(p) < 5.0) | (seconds(p) > 8.0)]  # noqa: E731
    result = analyse_run(quiet(sparks), quiet(roller), bench())
    assert not result.corrected and any(a.kind == "rouleau_coupure" for a in result.anomalies)
