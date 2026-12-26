"""Tests du moteur de calcul, sur un banc virtuel dont on connaît la vérité physique."""
import numpy as np
import pytest

from banc import FIRMWARE_VERSION
from banc.config import Config, cylinder_inertia
from banc.diagnostics import health_report
from banc.processing import (LiveValues, RunRecorder, analyse_run, din_factor, live_values, process_rpm,
                             repair_roller_pulses, rpm_on_grid)
from banc.protocol import EventStore, LinkStats, StreamParser, WRAP_US
from banc.simulator import SimFaults, VirtualArduino, VirtualBench, simulate_run


def sim_config(**overrides) -> Config:
    """Réglages du rouleau du simulateur (200 mm, 0,37 kg·m²), indépendants des valeurs par défaut."""
    values = {"roller_diameter_mm": 200.0, "roller_inertia": 0.37}
    values.update(overrides)
    return Config(**values)


def true_peak(truth, b_end=None):
    return float(truth["power_ch"].max())


def aligned(result, truth, key, b, r):
    """Vérité physique sur la grille du résultat : t=0 y est la première impulsion."""
    first_event = (min(x[0] for x in (b, r) if len(x)) - 1_000_000) / 1e6
    return np.interp(result.t + first_event, truth["t"], truth[key])


def wot_mask(result, truth):
    t = result.t
    return (t > truth["idle_s"] + 1.0) & (t < truth["idle_s"] + truth["wot_s"] - 0.5)


def test_formules_du_cahier_des_charges():
    """J·α·ω sur un cas calculé à la main : accélération constante."""
    cfg = sim_config(roller_inertia=0.5, roller_diameter_mm=200.0, n_eval=200, smoothing_s=0.5)
    alpha = 20.0
    # Impulsions d'un rouleau à accélération constante depuis 30 rad/s
    angle = np.arange(1, 120) * 2 * np.pi
    w0 = 30.0
    times = (-w0 + np.sqrt(w0**2 + 2 * alpha * angle)) / alpha
    t_r = (times * 1e6).astype(np.int64)
    t_b = np.arange(t_r[0], t_r[-1], 10000)  # 6000 tr/min constants

    r = analyse_run(t_b, t_r, cfg)
    mid = (r.t > r.t[-1] * 0.2) & (r.t < r.t[-1] * 0.8)
    assert np.median(r.alpha[mid]) == pytest.approx(alpha, rel=0.02)
    # C = J·α
    assert np.median(r.torque_roller[mid]) == pytest.approx(0.5 * alpha, rel=0.02)
    # P = C·ω en watts, puis conversion en chevaux
    assert np.all(np.abs(r.power_w[mid] - r.torque_roller[mid] * r.omega[mid]) < 1e-6)
    assert np.all(np.abs(r.power_ch[mid] - r.power_w[mid] / 735.499) < 1e-9)
    # C_moteur = P / ω_moteur
    w_engine = 6000 * 2 * np.pi / 60
    assert np.median(r.torque_engine[mid]) == pytest.approx(np.median(r.power_w[mid]) / w_engine, rel=0.01)
    # Vitesse en km/h : ω·R·3,6
    assert np.median(r.speed_kmh[mid]) == pytest.approx(np.median(r.omega[mid]) * 0.1 * 3.6, rel=1e-6)
    assert len(r.t) == 200


def test_grille_de_400_points_par_defaut():
    assert sim_config().n_eval == 400
    b, r, _ = simulate_run()
    assert len(analyse_run(b, r, sim_config()).t) == 400


def test_puissance_retrouvee_sur_tir_propre():
    cfg = sim_config()
    b, r, truth = simulate_run()
    res = analyse_run(b, r, cfg)
    peak = true_peak(truth)
    assert res.peak_power == pytest.approx(peak, rel=0.10), (res.peak_power, peak)
    # La vitesse ne doit pas s'écarter de la vérité
    speed_truth = aligned(res, truth, "speed", b, r)
    mask = wot_mask(res, truth)
    assert np.max(np.abs(res.speed_kmh[mask] - speed_truth[mask])) < 0.3
    rpm_truth = aligned(res, truth, "rpm", b, r)
    assert np.median(np.abs(res.rpm[mask] - rpm_truth[mask])) < 30
    assert res.quality_label in ("Bonne", "Moyenne")


def test_decrochages_du_cahier_des_charges_ne_creent_plus_de_pics():
    """Le défaut de la page 8 : le signal rouleau décroche, puis pics de 36 ch et 100 N·m."""
    cfg = sim_config()
    b, r, truth = simulate_run(seed=3)
    # On enlève des suites d'impulsions, comme les décrochages observés sur le banc
    t = (r - r[0]) / 1e6
    drops = np.zeros(len(r), dtype=bool)
    for when in (4.5, 6.0, 7.5):
        i = int(np.searchsorted(t, when))
        drops[i: i + 5] = True
    r_damaged = r[~drops]

    res = analyse_run(b, r_damaged, cfg)
    peak = true_peak(truth)
    assert res.inserted >= 10
    assert res.peak_power == pytest.approx(peak, rel=0.15), (res.peak_power, peak)
    assert res.peak_power < 5.0, "le pic aberrant de puissance doit avoir disparu"
    assert res.peak_torque < 10.0, "le pic aberrant de couple doit avoir disparu"
    assert res.power_ch.max() < peak * 1.3, "aucun point isolé ne doit dépasser la vérité"
    assert any(a.kind == "rouleau_manquant" for a in res.anomalies)
    speed_truth = aligned(res, truth, "speed", b, r)
    mask = wot_mask(res, truth)
    assert np.max(np.abs(res.speed_kmh[mask] - speed_truth[mask])) < 1.5


def test_defauts_aleatoires_tous_ensemble():
    cfg = sim_config()
    faults = SimFaults(missed_roller=0.05, false_roller=0.3, misfire=0.02)
    b, r, truth = simulate_run(faults=faults, seed=7)
    res = analyse_run(b, r, cfg)
    peak = true_peak(truth)
    assert res.peak_power == pytest.approx(peak, rel=0.2), (res.peak_power, peak)
    assert res.misfires > 5


@pytest.mark.parametrize("faults,pulses,limit_pct", [
    (SimFaults(missed_roller=0.04, false_roller=0.2, misfire=0.01), 1, 8.0),
    (SimFaults(missed_roller=0.10, false_roller=0.5, misfire=0.03), 1, 15.0),
    (SimFaults(missed_roller=0.04, false_roller=0.2, misfire=0.01), 4, 2.0),
])
def test_erreur_de_puissance_bornee_sur_de_nombreux_tirs(faults, pulses, limit_pct):
    """Les défauts sont aléatoires : un seul tir réussi ne prouve rien."""
    cfg = sim_config(pulses_per_rev=pulses)
    errors = []
    for seed in range(40):
        b, r, truth = simulate_run(seed=seed, faults=faults, pulses_per_rev=pulses)
        peak = true_peak(truth)
        errors.append(abs(analyse_run(b, r, cfg).peak_power - peak) / peak * 100.0)
    assert max(errors) < limit_pct, f"erreur maximale {max(errors):.1f} %"


def test_parasite_a_la_toute_fin_du_tir():
    # Une impulsion parasite juste avant la dernière ne doit pas déclencher de cascade
    t = np.arange(80) * 0.04
    repair = repair_roller_pulses(np.sort(np.r_[t, t[-1] - 0.03]))
    assert len(repair.removed_at) == 1 and repair.inserted_count == 0
    assert np.max(np.abs(repair.times - t)) < 1e-9


def test_parasite_juste_apres_le_demarrage():
    t = (-30 + np.sqrt(900 + 2 * 40 * np.arange(1, 70) * 2 * np.pi)) / 40
    noisy = np.sort(np.r_[t, t[1] + 0.004])
    repair = repair_roller_pulses(noisy)
    assert len(repair.removed_at) == 1 and repair.inserted_count == 0
    assert len(repair.times) == len(t)


def test_ralentissement_jusqu_a_l_arret_puis_redemarrage_rapide():
    """Un vrai freinage suivi d'une relance : aucune impulsion à inventer."""
    periods = [0.05] * 12 + [0.06, 0.08, 0.12, 0.2, 0.4, 0.9, 0.4, 0.2, 0.12, 0.08, 0.06] + [0.05] * 12
    repair = repair_roller_pulses(np.cumsum(periods))
    assert repair.inserted_count == 0
    assert repair.removed_at == []


def test_aucune_fausse_reparation_au_demarrage_du_rouleau():
    """Un rouleau qui démarre a des périodes qui raccourcissent vite : ce n'est pas un défaut."""
    b, r, _ = simulate_run(seed=5)
    repair = repair_roller_pulses((r - r[0]) / 1e6)
    assert repair.inserted_count == 0
    assert repair.removed_at == []


def test_arret_et_redemarrage_ne_sont_pas_repares():
    # 20 tours à 10 tr/s, un arrêt de 8 s, puis 20 tours
    first = np.arange(20) * 0.1
    second = first[-1] + 8.0 + np.arange(20) * 0.1
    repair = repair_roller_pulses(np.r_[first, second])
    assert repair.inserted_count == 0


def test_impulsion_parasite_supprimee():
    t = np.arange(60) * 0.05
    t_noisy = np.sort(np.r_[t, [1.012, 2.033]])
    repair = repair_roller_pulses(t_noisy)
    assert len(repair.removed_at) == 2
    assert len(repair.times) == 60


def test_impulsion_manquee_reconstruite_exactement():
    t = np.arange(60) * 0.05
    repair = repair_roller_pulses(np.delete(t, [20, 40, 41, 42]))
    assert repair.inserted_count == 4
    assert np.max(np.abs(repair.times - t)) < 1e-9


def test_plusieurs_aimants_vitesse_exacte():
    cfg = sim_config(pulses_per_rev=4)
    b, r, truth = simulate_run(pulses_per_rev=4, seed=2)
    res = analyse_run(b, r, cfg)
    speed_truth = aligned(res, truth, "speed", b, r)
    mask = wot_mask(res, truth)
    assert np.max(np.abs(res.speed_kmh[mask] - speed_truth[mask])) < 0.3
    assert res.peak_power == pytest.approx(true_peak(truth), rel=0.1)


def test_filtrage_regime_plage_et_rates():
    cfg = sim_config()
    # 6000 tr/min, avec une étincelle absente et des parasites à 20000 tr/min
    t = np.arange(500) * 0.01
    t = np.delete(t, 200)
    t = np.sort(np.r_[t, [3.003]])
    rpm = process_rpm(t, cfg)
    assert len(rpm.misfire_times) >= 1
    assert len(rpm.out_of_range_times) >= 1
    grid = np.linspace(0.5, 4.5, 200)
    assert np.max(np.abs(rpm_on_grid(rpm, grid, 0.5) - 6000)) < 30
    # Vraie décélération : ne doit pas être effacée comme un raté
    slow = np.cumsum(np.r_[np.full(50, 0.01), np.full(50, 0.02)])
    decel = process_rpm(slow, cfg)
    assert decel.misfire_times == []
    assert decel.instant[decel.valid][-1] == pytest.approx(3000, rel=0.01)


def test_sans_signal_bougie():
    cfg = sim_config()
    _, r, truth = simulate_run()
    res = analyse_run(np.zeros(0, dtype=np.int64), r, cfg)
    assert res.curve_is_speed
    assert res.peak_power == pytest.approx(true_peak(truth), rel=0.15)
    assert any(a.kind == "bougie_absente" for a in res.anomalies)
    assert np.all(res.torque_engine == 0)


def test_sans_signal_rouleau():
    b, _, _ = simulate_run()
    res = analyse_run(b, np.zeros(0, dtype=np.int64), sim_config())
    assert res.peak_power == 0
    assert res.max_rpm > 5000
    assert any(a.kind == "rouleau_absent" for a in res.anomalies)


def test_aucune_impulsion():
    with pytest.raises(ValueError):
        analyse_run(np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64), sim_config())


def test_invraisemblable_signale():
    b, r, _ = simulate_run()
    res = analyse_run(b, r, sim_config(roller_inertia=5.0))
    assert any(a.kind == "invraisemblable" for a in res.anomalies)
    assert res.quality_label != "Bonne"


def test_correction_din():
    assert din_factor(20.0, 1013.0) == pytest.approx(1.0)
    assert din_factor(30.0, 950.0) > 1.0
    b, r, _ = simulate_run()
    base = analyse_run(b, r, sim_config())
    hot = analyse_run(b, r, sim_config(atmos_enabled=True, atmos_temp_c=30.0, atmos_pressure_hpa=950.0))
    assert hot.peak_power == pytest.approx(base.peak_power * din_factor(30.0, 950.0), rel=0.01)


def test_pertes_estimees_en_roue_libre():
    b, r, _ = simulate_run()
    base = analyse_run(b, r, sim_config())
    assert base.loss_torque is not None
    a, b_coef = base.loss_torque
    # Le simulateur applique 0,25 + 0,002·ω. La roue libre couvre une plage de vitesse
    # étroite : seul le couple total est bien déterminé, pas a et b séparément.
    for omega in (120.0, 150.0):
        assert a + b_coef * omega == pytest.approx(0.25 + 0.002 * omega, rel=0.25)
    corrected = analyse_run(*simulate_run()[:2], sim_config(losses_enabled=True))
    assert corrected.peak_power > base.peak_power


def test_inertie_cylindre():
    # Cylindre plein : J = 1/2 m R²
    j = cylinder_inertia(0.2, 0.0, 0.3, 7850.0)
    m = 7850.0 * np.pi * 0.1**2 * 0.3
    assert j == pytest.approx(0.5 * m * 0.1**2)


# --- Protocole ---------------------------------------------------------------

def make_parser():
    store = EventStore()
    return store, StreamParser(store)


def test_parser_lignes_du_cahier_des_charges():
    store, parser = make_parser()
    parser.feed(b"#READY,BancPuissance_UNO,2.0,115200\r\nB,12345678\r\nR,12345890\r\n")
    b, r = store.tail(10)
    assert b.tolist() == [12345678]
    assert r.tolist() == [12345890]
    assert parser.stats.firmware == "2.0"
    assert parser.ready.is_set()


def test_parser_ligne_coupee_entre_deux_lectures():
    store, parser = make_parser()
    parser.feed(b"B,1000")
    assert store.tail(10)[0].tolist() == []
    parser.feed(b"00\r\n")
    assert store.tail(10)[0].tolist() == [100000]


def test_parser_rebouclage_32_bits():
    store, parser = make_parser()
    start = WRAP_US - 20_000
    lines = [f"B,{(start + i * 10_000) % WRAP_US}" for i in range(5)]
    parser.feed(("\n".join(lines) + "\n").encode())
    b = store.tail(10)[0]
    assert np.all(np.diff(b) == 10_000)
    assert b[-1] > WRAP_US


def test_parser_retard_entre_canaux_au_rebouclage():
    store, parser = make_parser()
    parser.feed(f"B,{WRAP_US - 4}\nB,{8}\nR,{WRAP_US - 8}\nB,{20}\n".encode())
    b, r = store.tail(10)
    assert b.tolist() == [WRAP_US - 4, WRAP_US + 8, WRAP_US + 20]
    assert r.tolist() == [WRAP_US - 8]


def test_parser_lignes_corrompues():
    store, parser = make_parser()
    parser.feed(b"B,1000\nB,12x45\nZZZ\nB,4000000000\nB,2000\n")
    assert store.tail(10)[0].tolist() == [1000, 2000]
    assert parser.stats.corrupted == 3


def test_parser_detecte_pertes_liaison():
    store, parser = make_parser()
    parser.feed(b"#READY,BancPuissance_UNO,2.0,115200\nB,100\nB,200\nS,300,3,0,0,0,0,1\n")
    assert parser.stats.lost_link == 1


def test_parser_redemarrage_arduino():
    store, parser = make_parser()
    parser.feed(b"#READY,BancPuissance_UNO,2.0,115200\nB,5000000\n#READY,BancPuissance_UNO,2.0,115200\nB,1000\n")
    b = store.tail(10)[0]
    assert parser.stats.resets == 1
    assert b[1] > b[0], "la chronologie doit rester croissante après le redémarrage"


def test_chaine_complete_simulateur_vers_calculs():
    """Du port série virtuel au résultat, en passant par le vrai décodeur."""
    bench = VirtualBench(seed=11, start_us=(1 << 32) - 3_000_000)  # rebouclage en plein tir
    arduino = VirtualArduino(bench)
    store, parser = make_parser()
    arduino.play_run()
    for _ in range(int(15.0 / 0.05)):
        arduino.advance(0.05)
        for line in arduino.read_lines():
            parser.parse_line(line)
    assert parser.stats.lost_link == 0
    assert parser.stats.corrupted == 0
    b, r = store.tail(100000)
    assert np.all(np.diff(b) > 0) and np.all(np.diff(r) > 0)
    res = analyse_run(b, r, sim_config())
    assert 1.2 < res.peak_power < 3.2
    live = live_values(b, r, int(store.latest_us), sim_config())
    assert live.speed_kmh >= 0


def test_tir_automatique_demarre_et_s_arrete():
    cfg = sim_config(auto_start_kmh=8.0, auto_stop_coast_s=3.0, preroll_s=1.0)
    recorder = RunRecorder()
    recorder.arm()
    assert recorder.update(LiveValues(speed_kmh=5.0, alpha=30.0), 1_000_000, cfg) is None
    assert recorder.update(LiveValues(speed_kmh=20.0, alpha=-1.0), 1_100_000, cfg) is None
    assert recorder.update(LiveValues(speed_kmh=9.0, alpha=30.0), 2_000_000, cfg) == "start"
    assert recorder.state == RunRecorder.RECORDING
    assert recorder.start_us == 1_000_000, "le temps conservé avant le départ doit être repris"
    # Un relâchement bref de la poignée ne coupe pas le tir
    assert recorder.update(LiveValues(speed_kmh=30.0, alpha=-1.0), 3_000_000, cfg) is None
    assert recorder.update(LiveValues(speed_kmh=30.0, alpha=-1.0), 5_000_000, cfg) is None
    assert recorder.update(LiveValues(speed_kmh=31.0, alpha=10.0), 5_500_000, cfg) is None
    # Trois secondes de décélération continue terminent le tir, même à vitesse encore élevée
    assert recorder.update(LiveValues(speed_kmh=55.0, alpha=-1.0), 6_000_000, cfg) is None
    assert recorder.update(LiveValues(speed_kmh=54.0, alpha=-1.0), 9_000_000, cfg) == "stop"


def test_tir_manuel_jamais_arrete_automatiquement():
    cfg = sim_config(max_run_s=60.0)
    recorder = RunRecorder()
    recorder.start(10_000_000, cfg)
    assert recorder.update(LiveValues(speed_kmh=1.0, alpha=-5.0), 20_000_000, cfg) is None
    assert recorder.update(LiveValues(speed_kmh=1.0, alpha=-5.0), 40_000_000, cfg) is None
    assert recorder.update(LiveValues(), 80_000_000, cfg) == "stop", "durée maximale atteinte"


def test_diagnostic_detecte_les_problemes():
    cfg = sim_config()
    stats = LinkStats(firmware="2.0", status_seen=True, sent_r=500, rejected_r=500, blanking_r=8000)
    titles = " | ".join(h.title for h in health_report(stats, 0.0, 80.0, cfg))
    assert "inversés" in titles
    bad = LinkStats(firmware="2.0", status_seen=True, resets=2, lost_buffer=3, sent_b=10, received_b=8)
    report = health_report(bad, 50.0, 10.0, cfg)
    errors = [h.title for h in report if h.level == "error"]
    assert len(errors) == 3
    good = LinkStats(firmware=FIRMWARE_VERSION, status_seen=True, sent_b=10, received_b=10)
    assert all(h.level == "ok" for h in health_report(good, 50.0, 10.0, cfg))
    assert any("6000" not in h.title and "3000 tr/min" in h.title for h in health_report(good, 50.0, 10.0, cfg))


def test_anti_rebond_limite_le_regime_comme_annonce():
    cfg = sim_config()
    assert cfg.rpm_limit() == pytest.approx(30000)
    assert cfg.speed_limit_kmh() > 200
    assert sim_config(pulses_per_rev=12).speed_limit_kmh() < 30
