"""Tests de la fiche réglage, de la comparaison avant/après et des conseils de réglage."""
import numpy as np
import pytest

from banc.config import Config
from banc.processing import analyse_run
from banc.setup_sheet import (Sample, acceleration_time, acceleration_window, clean_setup, compare_groups,
                              compare_values, group_samples, pooled_spread_pct, setup_changes, setup_key,
                              setup_summary)
from banc.simulator import SimFaults, simulate_run
from banc.storage import SavedRun, export_xlsx, load_run, save_to_library
from banc.tuning import analyse_tuning, find_plateaus


def sim_config(**overrides) -> Config:
    values = {"roller_diameter_mm": 200.0, "roller_inertia": 0.37}
    values.update(overrides)
    return Config(**values)


def advise(transmission="auto", cfg=None, **simulation):
    b, r, _ = simulate_run(**simulation)
    cfg = cfg or sim_config()
    cfg.transmission = transmission
    result = analyse_run(b, r, cfg)
    return result, analyse_tuning(result, cfg)


def titles(report, level=None):
    return [a.title for a in report.advice if level is None or a.level == level]


# --- Fiche réglage -------------------------------------------------------------

def test_fiche_nettoyee_et_comparee_sans_tenir_compte_de_l_ecriture():
    setup = {"main_jet": " 70 ", "rollers": "3 × 4,5 g", "inconnu": "x", "exhaust": "  "}
    assert clean_setup(setup) == {"main_jet": "70", "rollers": "3 × 4,5 g"}
    assert setup_key(setup) == setup_key({"rollers": "3 x 4.5 G", "main_jet": "70"})
    assert setup_key(setup) != setup_key({"main_jet": "72", "rollers": "3 × 4,5 g"})
    assert setup_summary(setup) == "Gicleur 70 · Galets 3 × 4,5 g"
    assert setup_summary({}) == "Réglage non renseigné"


def test_changements_entre_deux_fiches():
    before = {"main_jet": "70", "exhaust": "origine"}
    assert setup_changes(before, {"main_jet": "72", "exhaust": "Origine"}) == ["Gicleur principal : 70 → 72"]
    assert setup_changes(before, {"main_jet": "70"}) == ["Pot d'échappement : origine → —"]


def test_fiche_enregistree_avec_le_tir_et_dans_le_classeur(tmp_path):
    from openpyxl import load_workbook

    b, r, _ = simulate_run()
    cfg = sim_config()
    result = analyse_run(b, r, cfg)
    run = SavedRun(path=None, name="tir_dyno_2026-11-02_1000", date="", t_b_us=b.tolist(), t_r_us=r.tolist(),
                   setup={"main_jet": "70", "rollers": " 3 × 5 g"})
    path = save_to_library(run, result, cfg, tmp_path)
    assert load_run(path).setup == {"main_jet": "70", "rollers": "3 × 5 g"}

    workbook = load_workbook(export_xlsx(tmp_path / "t.xlsx", run, result, cfg))
    summary = {row[0]: row[1] for row in workbook["Résumé"].iter_rows(values_only=True)}
    assert summary["Gicleur principal"] == "70"
    assert workbook["Conseils"].max_row >= 2


def test_ancien_tir_sans_fiche_reste_lisible(tmp_path):
    b, r, _ = simulate_run()
    cfg = sim_config()
    path = save_to_library(SavedRun(path=None, name="ancien", date="", t_b_us=b.tolist(), t_r_us=r.tolist()),
                           None, cfg, tmp_path)
    text = path.read_text(encoding="utf-8").replace('"setup": {}, ', "")
    path.write_text(text, encoding="utf-8")
    assert load_run(path).setup == {}


# --- Comparaison avant/après ---------------------------------------------------

def test_ecart_dans_la_dispersion_n_est_pas_un_gain():
    reference = np.array([2.00, 2.06, 1.95])
    verdict = compare_values(reference, np.array([2.03, 1.98, 2.07]))
    assert verdict.status == "incertain"


def test_ecart_net_est_un_gain_et_une_perte_dans_l_autre_sens():
    reference = np.array([2.00, 2.02, 1.99])
    assert compare_values(reference, np.array([2.20, 2.21, 2.19])).status == "gain"
    assert compare_values(reference, np.array([1.80, 1.82, 1.79])).status == "perte"
    # Pour un temps d'accélération, plus court est meilleur
    assert compare_values(reference, np.array([1.80, 1.82, 1.79]), higher_is_better=False).status == "gain"


def test_un_seul_tir_ne_permet_pas_de_conclure():
    verdict = compare_values(np.array([2.0, 2.01, 1.99]), np.array([2.5]))
    assert verdict.status == "pas_assez"
    assert verdict.delta_pct == pytest.approx(25.0, abs=0.5)


def test_groupes_par_fiche_et_alerte_si_deux_changements():
    a, b, c = {"main_jet": "70"}, {"main_jet": "72"}, {"main_jet": "72", "exhaust": "détente"}
    samples = [Sample("1", a, 2.00, 4.0), Sample("2", a, 2.02, 4.1), Sample("3", b, 2.30, 3.6),
               Sample("4", b, 2.31, 3.5), Sample("5", a, 2.01, 4.05), Sample("6", c, 2.4, 3.4)]
    groups = group_samples(samples)
    assert [g.n for g in groups] == [3, 2, 1]
    rows = compare_groups(groups)
    assert rows[1].changes == ["Gicleur principal : 70 → 72"]
    assert rows[1].power.status == "gain" and rows[1].accel.status == "gain"
    assert any("2 réglages changés" in w for w in rows[2].warnings)
    assert rows[2].power.status == "pas_assez"
    assert pooled_spread_pct(groups) == pytest.approx(0.6, abs=0.4)


def test_temps_d_acceleration_plus_court_avec_un_meilleur_variateur():
    cfg = sim_config()
    good = analyse_run(*simulate_run(variator_rpm=6700)[:2], cfg)
    low = analyse_run(*simulate_run(variator_rpm=5000)[:2], cfg)
    window = acceleration_window([good, low])
    assert window is not None and window[0] >= 10.0 and window[1] >= window[0] + 25.0
    assert acceleration_time(good, *window) < acceleration_time(low, *window)
    assert acceleration_time(good, 10.0, 500.0) is None


def test_acceleration_ne_part_pas_de_la_vitesse_extrapolee():
    """Avant la première impulsion rouleau, la vitesse lissée est plate : elle ne doit pas servir de départ."""
    cfg = sim_config()
    clean = analyse_run(*simulate_run()[:2], cfg)
    faulty = analyse_run(*simulate_run(faults=SimFaults(missed_roller=0.04, false_roller=0.2))[:2], cfg)
    window = acceleration_window([clean, faulty])
    times = [acceleration_time(r, *window) for r in (clean, faulty)]
    assert None not in times
    assert times[0] == pytest.approx(times[1], rel=0.03), "les défauts réparés ne doivent pas changer le chrono"


# --- Conseils ------------------------------------------------------------------

def test_palier_coupe_par_une_ondulation_reste_un_seul_palier():
    speed = np.linspace(5, 60, 60)
    rpm = np.r_[np.full(20, 5000.0), np.full(3, 5160.0), np.full(17, 5000.0), np.linspace(5000, 9000, 20)]
    plateaus = find_plateaus(rpm, speed, np.arange(60) * 0.1, 60.0)
    assert len(plateaus) == 1
    assert plateaus[0].rpm == pytest.approx(5000, abs=60)


def test_rapport_fixe_avec_embrayage_bien_place():
    _, report = advise()
    assert report.transmission == "fixe" and report.detected
    assert report.clutch.rpm == pytest.approx(5000, rel=0.03)
    assert any(t.startswith("Embrayage bien placé") for t in titles(report, "ok"))


@pytest.mark.parametrize("seed", [2, 6, 8])
def test_parasite_au_decollage_ne_fait_pas_croire_a_un_variateur(seed):
    """Ces tirages placent une impulsion parasite au décollage : le patinage semblait coupé en deux paliers."""
    faults = SimFaults(missed_roller=0.04, false_roller=0.2, misfire=0.01)
    # Rouleau réel du banc : 125 mm, valeurs par défaut des réglages
    _, fixed = advise(cfg=Config(), inertia=0.0568, radius_m=0.0625, faults=faults, seed=seed)
    assert fixed.transmission == "fixe"
    _, variator = advise(cfg=Config(), inertia=0.0568, radius_m=0.0625, faults=faults, seed=seed,
                         variator_rpm=6700)
    assert variator.transmission == "variateur"


def test_embrayage_trop_tot_ou_trop_tard():
    _, early = advise(clutch_rpm=2000)
    assert "L'embrayage colle trop tôt" in titles(early, "piste")
    _, late = advise(clutch_rpm=5500)
    assert "L'embrayage colle peut-être trop tard" in titles(late, "piste")
    assert "Patinage très long" in titles(late, "attention")


def test_variateur_detecte_et_bien_cale():
    _, report = advise(variator_rpm=6700)
    assert report.transmission == "variateur" and report.detected
    assert report.variator.rpm == pytest.approx(6700, rel=0.02)
    assert any(t.startswith("Variateur bien calé") for t in titles(report, "ok"))


def test_variateur_trop_haut_ou_trop_bas():
    _, high = advise(variator_rpm=8000)
    assert "Le variateur passe trop haut" in titles(high, "piste")
    assert "plus lourds" in next(a.detail for a in high.advice if a.title == "Le variateur passe trop haut")
    # Variateur et embrayage au même régime : impossible à distinguer sans l'indication de l'utilisateur
    _, low = advise("variateur", variator_rpm=5000)
    assert "Le variateur passe trop bas" in titles(low, "piste")
    assert "plus légers" in next(a.detail for a in low.advice if a.title == "Le variateur passe trop bas")


def test_rates_gaz_ouverts_signales_et_pas_ceux_de_la_deceleration():
    _, clean = advise()
    assert not [a for a in clean.advice if a.topic == "Allumage"]
    _, faulty = advise(faults=SimFaults(misfire=0.03))
    assert [a for a in faulty.advice if a.topic == "Allumage"]


def test_pas_de_conseil_sur_une_mesure_faible_ou_sans_bougie():
    result, _ = advise()
    result.quality_label = "Faible"
    report = analyse_tuning(result, sim_config())
    assert titles(report, "attention") == ["Mesure trop peu fiable pour régler"]
    assert not [a for a in report.advice if a.topic in ("Embrayage", "Variateur")]

    b, r, _ = simulate_run()
    no_spark = analyse_run([], r, sim_config())
    assert "Pas de signal bougie" in titles(analyse_tuning(no_spark, sim_config()))


def test_conseils_toujours_accompagnes_de_la_methode():
    _, report = advise(variator_rpm=6700)
    assert report.advice[-1].topic == "Méthode"
    assert "riche" in report.advice[-1].detail


def test_texte_saisi_reste_du_texte_dans_le_classeur(tmp_path):
    from openpyxl import load_workbook

    b, r, _ = simulate_run()
    cfg = sim_config()
    result = analyse_run(b, r, cfg)
    run = SavedRun(path=None, name="t", date="", t_b_us=b.tolist(), t_r_us=r.tolist(), notes="=pareil",
                   setup={"main_jet": "=70"})
    workbook = load_workbook(export_xlsx(tmp_path / "t.xlsx", run, result, cfg))
    summary = {row[0].value: row[1] for row in workbook["Résumé"].iter_rows()}
    assert summary["Gicleur principal"].value == "=70" and summary["Gicleur principal"].data_type == "s"
    assert summary["Notes"].data_type == "s"


def test_fiche_abimee_dans_la_configuration_ignoree():
    assert Config.from_dict({"current_setup": None, "transmission": "fixe"}).current_setup == {}
    assert Config.from_dict({"current_setup": {"main_jet": "70"}}).current_setup == {"main_jet": "70"}


def test_chrono_qui_part_juste_au_dessus_de_la_premiere_vitesse_mesuree():
    """Première impulsion à 14,5 km/h, chrono à partir de 15 : le point de grille suivant est déjà au-dessus."""
    result = analyse_run(*simulate_run()[:2], sim_config())
    first = float(np.interp(result.raw_speed_t[0], result.t, result.speed_kmh))
    assert acceleration_time(result, first + 0.05, first + 30.0) is not None
