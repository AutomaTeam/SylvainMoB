"""À l'arrêt, les cadrans reviennent à zéro et le tir automatique se termine."""
import numpy as np
import pytest

from banc.config import Config
from banc.processing import LiveValues, RunRecorder, live_values

NONE = np.zeros(0, dtype=np.int64)
CFG = Config()


def test_old_sparks_do_not_freeze_the_dial():
    engine = np.arange(0, 5_000_001, 12_000)  # 5000 tr/min, coupé à 5 s
    assert live_values(engine[-80:], NONE, 5_000_000, CFG).rpm == pytest.approx(5000)
    stray = np.r_[engine, 5_400_000, 5_800_000, 6_200_000, 6_600_000]
    assert live_values(stray[-80:], NONE, 6_650_000, CFG).rpm == 0


def test_random_noise_is_not_an_engine():
    rng = np.random.default_rng(4)
    wrong = 0
    for _ in range(200):
        noise = np.cumsum(rng.exponential(15_000, 80) + 2_000).astype(np.int64)
        wrong += live_values(noise, NONE, int(noise[-1]) + 1000, CFG).rpm > 0
    assert wrong <= 6


def test_mains_hum_is_not_an_engine():
    hum = np.arange(0, 1_600_000, 20_000) + np.arange(80) % 2 * 4
    assert live_values(hum, NONE, int(hum[-1]), CFG).rpm == 0


@pytest.mark.parametrize("rpm", [900, 1500, 3000, 6000])
@pytest.mark.parametrize("fault", ["sain", "manquées", "doublées"])
def test_real_idling_engine_is_still_shown(rpm, fault):
    rng = np.random.default_rng(rpm)
    sparks = np.cumsum(60e6 / rpm * (1 + rng.normal(0, 0.02, 80)))
    if fault == "manquées":
        sparks = sparks[rng.random(80) > 0.1]
    elif fault == "doublées":
        sparks = np.sort(np.r_[sparks, sparks[rng.random(80) < 0.2] + 2500])
    sparks = sparks[-80:].astype(np.int64)
    assert live_values(sparks, NONE, int(sparks[-1]) + 1000, CFG).rpm == pytest.approx(rpm, rel=0.15)


def recording():
    recorder = RunRecorder()
    recorder.arm()
    assert recorder.update(LiveValues(speed_kmh=9, alpha=20), 1_000_000, CFG) == "start"
    return recorder


def test_auto_run_ends_when_the_roller_is_braked():
    recorder = recording()
    recorder.update(LiveValues(speed_kmh=50, alpha=20), 5_000_000, CFG)
    recorder.update(LiveValues(speed_kmh=30, alpha=-50), 5_500_000, CFG)
    # Le moteur peut encore paraître tourner : seul le rouleau compte
    answers = [recorder.update(LiveValues(rpm=3000), t, CFG) for t in range(6_000_000, 8_000_000, 100_000)]
    assert "stop" in answers


def test_auto_run_survives_a_short_dropout():
    recorder = recording()
    recorder.update(LiveValues(speed_kmh=50, alpha=20), 5_000_000, CFG)
    for t in (5_100_000, 5_500_000):
        assert recorder.update(LiveValues(), t, CFG) is None
    assert recorder.update(LiveValues(speed_kmh=50, alpha=20), 5_800_000, CFG) is None
    assert recorder.update(LiveValues(), 6_300_000, CFG) is None


def test_a_stuck_board_is_a_lost_link_not_a_frozen_window():
    import serial

    from banc.link import Link

    class Stuck:
        def write(self, _):
            raise serial.SerialTimeoutException("Write timeout")

    link = Link()
    link._serial, link.connected = Stuck(), True
    link.send("PING")
    assert not link.connected and "Liaison perdue" in link.error
    link.send("PING")  # plus rien n'est tenté sur une liaison perdue
