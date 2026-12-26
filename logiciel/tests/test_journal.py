"""Tests du journal de réglage : étapes d'une séance, meilleur réglage, prochain essai."""
from datetime import date, datetime, timedelta

from banc.config import Config
from banc.journal import build_journal, run_datetime, sessions
from banc.processing import analyse_run
from banc.simulator import simulate_run
from banc.storage import SavedRun

CFG = Config(roller_diameter_mm=200.0, roller_inertia=0.37)
START = datetime(2026, 11, 8, 14, 0)
LOW = {"rollers": "3 × 6 g"}       # variateur trop bas
GOOD = {"rollers": "3 × 5 g"}      # galets plus légers : variateur au bon régime
WORSE = {"rollers": "3 × 5 g", "exhaust": "origine bouché"}


def shot(setup: dict, minute: int, variator_rpm: float, seed: int, suffix: str = "") -> tuple[SavedRun, object]:
    b, r, _ = simulate_run(variator_rpm=variator_rpm, seed=seed)
    when = START + timedelta(minutes=minute)
    run = SavedRun(path=None, name=f"tir_dyno_{when:%Y-%m-%d_%H%M}{suffix}", date=when.strftime("%d/%m/%Y %H:%M"),
                   simulated=True, t_b_us=b.tolist(), t_r_us=r.tolist(), config=CFG.to_dict(), setup=dict(setup))
    return run, analyse_run(b, r, CFG)


def series(setup, first_minute, variator_rpm, count=3, seed=0):
    return [shot(setup, first_minute + i, variator_rpm, seed + i) for i in range(count)]


def titles(journal):
    return [a.title for a in journal.next_steps]


def test_date_du_tir_lue_dans_la_fiche_ou_le_nom():
    run = SavedRun(path=None, name="tir_dyno_2026-11-08_1430_2", date="")
    assert run_datetime(run) == datetime(2026, 11, 8, 14, 30)
    run.date = "09/11/2026 08:05"
    assert run_datetime(run) == datetime(2026, 11, 9, 8, 5)
    runs = [SavedRun(path=None, name="a", date="08/11/2026 10:00"), SavedRun(path=None, name="b", date="09/11/2026 10:00"),
            SavedRun(path=None, name="c", date="09/11/2026 11:00")]
    assert sessions(runs) == [(date(2026, 11, 9), 2), (date(2026, 11, 8), 1)]


def test_seance_vide():
    journal = build_journal([], {})
    assert "Fiche réglage vide" in titles(journal) and "Aucun tir dans cette séance" in titles(journal)


def test_premier_reglage_puis_changement_qui_paie():
    entries = series(LOW, 0, 5000) + series(GOOD, 10, 6700, seed=10)
    # Ordre de la liste sans importance : le journal trie par date
    journal = build_journal(list(reversed(entries)), GOOD, transmission="variateur")
    assert [s.group.n for s in journal.steps] == [3, 3]
    assert [e.number for e in journal.runs] == list(range(1, 7))
    second = journal.steps[1]
    assert second.parent == 0 and second.changes == ["Galets du variateur : 3 × 6 g → 3 × 5 g"]
    assert second.accel.status == "gain" and second.status == "gain"
    assert journal.best == 1 and journal.best_metric == "accel_s"
    assert "Démontré" in journal.best_detail and "Depuis le réglage de départ" in journal.best_detail
    assert journal.current == 1
    assert titles(journal)[0] == "Ce changement paie : gardez-le"


def test_retour_en_arriere_compare_au_bon_reglage():
    entries = series(LOW, 0, 5000) + series(GOOD, 10, 6700, seed=10) + series(LOW, 20, 5000, 1, seed=20) \
        + series(WORSE, 30, 6700, seed=30)
    journal = build_journal(entries, WORSE)
    assert [s.group.n for s in journal.steps] == [4, 3, 3]
    # Le pot a été changé en partant du réglage 1 remonté juste avant : 2 changements par rapport à lui
    assert journal.steps[2].parent == 0
    assert len(journal.steps[2].changes) == 2


def test_tirs_encore_a_faire_et_pas_de_conseil_avant():
    journal = build_journal(series(GOOD, 10, 6700, count=2), GOOD)
    assert titles(journal) == ["Encore 1 tir avec ce réglage"]
    assert journal.best == 0 and "seul réglage" in journal.best_detail


def test_reference_puis_piste_tiree_du_dernier_tir():
    journal = build_journal(series(LOW, 0, 5000), LOW, transmission="variateur")
    assert titles(journal)[0] == "Référence établie"
    assert any(t == "Piste suivante : le variateur passe trop bas" for t in titles(journal))


def test_nouveau_reglage_qui_change_deux_choses_signale():
    journal = build_journal(series(GOOD, 10, 6700), {"rollers": "3 × 4,5 g", "main_jet": "72"})
    assert journal.current is None
    assert titles(journal) == ["2 réglages changés à la fois"]
    journal = build_journal(series(GOOD, 10, 6700), {"rollers": "3 × 4,5 g"})
    assert titles(journal) == ["Nouveau réglage prêt à essayer"]


def test_changement_qui_fait_perdre():
    entries = series(GOOD, 0, 6700) + series(LOW, 10, 5000, seed=10)
    journal = build_journal(entries, LOW, transmission="variateur")
    assert journal.steps[1].status == "perte"
    assert titles(journal)[0] == "Moins bon : revenez au réglage 1"
    assert journal.best == 0


def test_rouleaux_differents_signales():
    entries = series(GOOD, 0, 6700, count=2)
    entries[1][0].config = {**CFG.to_dict(), "roller_inertia": 0.5}
    assert build_journal(entries, GOOD).warnings


def test_reglages_nommes_par_ce_qui_les_distingue_du_depart():
    entries = series(LOW, 0, 5000) + series({**GOOD, "main_jet": "72"}, 10, 6700, seed=10)
    journal = build_journal(entries, GOOD)
    assert [s.short for s in journal.steps] == ["réglage de départ", "Gicleur 72 · Galets 3 × 5 g"]
