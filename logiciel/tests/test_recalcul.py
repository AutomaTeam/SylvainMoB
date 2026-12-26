"""Tests du recalcul groupé (nouvelle inertie...) et de l'avertissement météo entre jours différents."""
from datetime import datetime, timedelta

import pytest

from banc.config import Config
from banc.journal import build_journal, weather_warning
from banc.processing import analyse_run
from banc.simulator import simulate_run
from banc.storage import SavedRun, bench_changed, current_bench, load_run, recompute_run, save_to_library

OLD = Config(roller_diameter_mm=200.0, roller_inertia=0.37)


def saved(tmp_path, cfg=OLD, when=datetime(2026, 11, 8, 14, 0), seed=0, **config_changes):
    b, r, _ = simulate_run(seed=seed)
    cfg = Config.from_dict({**cfg.to_dict(), **config_changes})
    run = SavedRun(path=None, name=f"tir_dyno_{when:%Y-%m-%d_%H%M}", date=when.strftime("%d/%m/%Y %H:%M"),
                   t_b_us=b.tolist(), t_r_us=r.tolist(), setup={"main_jet": "70"})
    save_to_library(run, analyse_run(b, r, cfg), cfg, tmp_path)
    return run


def test_nouvelle_inertie_recalcule_le_tir_et_l_enregistre(tmp_path):
    run = saved(tmp_path)
    before = run.summary["peak_power"]
    measured = Config(roller_diameter_mm=200.0, roller_inertia=0.74)
    assert bench_changed(run.config, measured)
    result = recompute_run(run, measured)
    assert result.peak_power == pytest.approx(2 * before, rel=0.01)
    reread = load_run(run.path)
    assert reread.config["roller_inertia"] == 0.74 and reread.summary["peak_power"] == pytest.approx(2 * before, rel=0.01)
    assert reread.setup == {"main_jet": "70"} and len(reread.t_r_us) == len(run.t_r_us)
    assert not bench_changed(reread.config, measured)


def test_le_recalcul_garde_l_air_du_jour_et_le_lissage(tmp_path):
    run = saved(tmp_path, atmos_source="capteur", atmos_temp_c=8.0, atmos_pressure_hpa=995.0, smoothing_s=0.8)
    today = Config(roller_diameter_mm=200.0, roller_inertia=0.37, atmos_enabled=True, atmos_temp_c=25.0,
                   atmos_pressure_hpa=1020.0)
    cfg = current_bench(run.config, today)
    assert (cfg.atmos_temp_c, cfg.atmos_pressure_hpa, cfg.smoothing_s, cfg.atmos_enabled) == (8.0, 995.0, 0.8, True)
    # Une température saisie à la main sans correction ne change rien au calcul
    assert not bench_changed(saved(tmp_path, seed=1).config, Config.from_dict({**OLD.to_dict(), "atmos_temp_c": 30.0}))


def test_meteo_entre_deux_jours(tmp_path):
    day1, day2 = datetime(2026, 11, 8, 14, 0), datetime(2026, 11, 9, 14, 0)
    same_day = [saved(tmp_path, when=day1), saved(tmp_path, when=day1 + timedelta(minutes=5), seed=1)]
    assert weather_warning(same_day) is None
    two_days = [saved(tmp_path, when=day1), saved(tmp_path, when=day2, seed=1)]
    assert "tir de référence" in weather_warning(two_days)
    # Mêmes valeurs saisies les deux jours : la correction ne corrige rien
    typed_once = [saved(tmp_path, when=d, atmos_enabled=True) for d in (day1, day2)]
    assert weather_warning(typed_once) is not None
    sensor = [saved(tmp_path, when=d, atmos_source="capteur", atmos_temp_c=t) for d, t in ((day1, 8.0), (day2, 18.0))]
    assert "cochez la correction" in weather_warning(sensor)
    corrected = [saved(tmp_path, when=d, atmos_enabled=True, atmos_source="capteur", atmos_temp_c=t)
                 for d, t in ((day1, 8.0), (day2, 18.0))]
    assert weather_warning(corrected) is None
    entries = [(run, run.analyse()) for run in two_days]
    assert any("jours différents" in text for text in build_journal(entries, {}).warnings)
