"""Historique du plan, revérification après modification, alertes désactivées, feu vert et dérive thermique."""
import sys
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from banc.commissioning import check_record, milestones
from banc.config import Config
from banc.health import HealthMonitor, issue_key
from banc.installation import Installation
from banc.journal import build_journal
from banc.plan_history import (
    PlanHistory,
    changes,
    changes_since_check,
    restore,
    snapshot,
)
from banc.processing import analyse_run
from banc.protocol import EventStore, LinkStats
from banc.readiness import REST_S, overall, readiness
from banc.simulator import simulate_run
from banc.storage import SavedRun
from banc.support import build_bundle
from banc.troubleshoot import Issue

# --- Annuler / rétablir ---------------------------------------------------------------------


def test_annuler_retablir():
    history = PlanHistory()
    a, b, c = {"r4_ohm": 330.0}, {"r4_ohm": 2200.0}, {"r4_ohm": 4700.0}
    history.push(a, "r4_ohm", 0.0)
    history.push(b, "gap_mm", 10.0)
    assert history.undo(c) == b
    assert history.undo(b) == a
    assert history.undo(a) is None and not history.can_undo
    assert history.redo(a) == b and history.redo(b) == c
    assert not history.can_redo


def test_crans_successifs_d_un_meme_champ_fusionnes():
    history = PlanHistory()
    for i, t in enumerate((0.0, 0.3, 0.6, 0.9)):
        history.push({"gap_mm": 3.0 + i}, "gap_mm", t)
    assert len(history.undo_stack) == 1 and history.undo_stack[0] == {"gap_mm": 3.0}
    history.push({"gap_mm": 9.0}, "gap_mm", 5.0)  # plus tard : nouvelle étape
    assert len(history.undo_stack) == 2


def test_une_nouvelle_modification_efface_le_retablir():
    history = PlanHistory()
    history.push({"x": 1}, "a", 0.0)
    history.undo({"x": 2})
    assert history.can_redo
    history.push({"x": 1}, "b", 10.0)
    assert not history.can_redo


def test_instantane_et_restauration():
    cfg = Config(pulses_per_rev=4, blanking_rouleau_us=2000)
    cfg.installation = Installation(r4_ohm=330.0).to_dict()
    state = snapshot(cfg)
    other = Config()
    restore(other, state)
    assert other.pulses_per_rev == 4 and other.blanking_rouleau_us == 2000
    assert Installation.from_dict(other.installation).r4_ohm == 330.0


def test_changements_en_clair():
    before = snapshot(Config())
    after = dict(before, r4_ohm=330.0, roller_gnd_tied=False, pulses_per_rev=4, roller_sensor="a3144")
    text = changes(after, before)
    assert "R4 : 330 Ω → 2,2 kΩ" in text
    assert "Masse du capteur reliée à l'UNO : non → oui" in text
    assert "Aimants sur le rouleau : 4 → 1" in text
    assert any(t.startswith("Capteur rouleau : A3144 → NJK-5002C") for t in text)


# --- Revérifier après une modification du plan -----------------------------------------------


class _Ok:
    level = "ok"
    issues = ()


def _verified(cfg: Config) -> None:
    keys = ["plan", "liaison"]
    cfg.plan_reviewed = True
    cfg.firmware_seen = "2.2"
    cfg.last_check = check_record({k: _Ok() for k in keys}, False, "03/12/2026 10:00", keys,
                                  {k: k for k in keys}, snapshot(cfg))


def _check_step(cfg: Config):
    return next(s for s in milestones(cfg, False) if s.key == "check")


def test_plan_modifie_apres_verification_redemande_une_verification():
    cfg = Config()
    _verified(cfg)
    assert _check_step(cfg).done
    cfg.installation = Installation(gap_mm=6.0).to_dict()
    step = _check_step(cfg)
    assert not step.done and "Distance capteur - aimant : 3 mm → 6 mm" in step.detail
    cfg.installation = Installation().to_dict()  # revenu au plan vérifié
    assert _check_step(cfg).done


def test_aimants_changes_redemandent_une_verification_mais_pas_l_anti_rebond():
    cfg = Config()
    _verified(cfg)
    cfg.blanking_rouleau_us = 3000
    assert _check_step(cfg).done
    cfg.pulses_per_rev = 4
    assert not _check_step(cfg).done


def test_ancien_bilan_sans_plan_reste_valide():
    cfg = Config(last_check={"passed": True, "simulated": False, "date": "x"})
    cfg.installation = Installation(gap_mm=6.0).to_dict()
    assert changes_since_check(cfg) is None
    assert _check_step(cfg).done


# --- Alertes désactivées sur ce banc ----------------------------------------------------------


def test_alerte_desactivee_ne_revient_pas_apres_reconnexion():
    noise = Issue("error", "Impulsions rouleau en trop (20 % des périodes)", problem="roller_extra")
    cfg = Config(muted_alerts=[issue_key(noise)])
    monitor = HealthMonitor()
    monitor.update(EventStore(), LinkStats(), cfg, 0.0, True)
    monitor.feed([noise], 0.0)
    monitor.feed([noise], 4.0)
    assert monitor.alerts and not monitor.active
    monitor.reset()  # reconnexion : « Ignorer » s'oublie, pas « Ne plus signaler »
    monitor.feed([noise], 10.0)
    monitor.feed([noise], 14.0)
    assert not monitor.active


def test_reglage_des_alertes_desactivees_relu_proprement():
    assert Config.from_dict({"muted_alerts": "abîmé"}).muted_alerts == []
    assert Config.from_dict({"muted_alerts": ["a|b|c", 3]}).muted_alerts == ["a|b|c"]


def test_paquet_d_aide_cite_les_alertes_desactivees(tmp_path):
    cfg = Config(muted_alerts=["roller_extra||Impulsions rouleau en trop des périodes"])
    path = build_bundle(tmp_path / "aide.zip", cfg, log_path=tmp_path / "absent.log")
    with zipfile.ZipFile(path) as archive:
        assert "Impulsions rouleau en trop" in archive.read("LISEZMOI.txt").decode("utf-8")


# --- Feu vert avant le tir --------------------------------------------------------------------


def _ready_cfg() -> Config:
    return Config(roller_confirmed=True, inertia_measured=True)


def test_feu_vert():
    checks = readiness(True, False, [], 1800.0, REST_S + 5, _ready_cfg())
    assert overall(checks) == "ok"


def test_pas_connecte():
    assert overall(readiness(False, False, [], 0.0, None, _ready_cfg())) == "error"


def test_moteur_arrete_et_repos_insuffisant():
    checks = {c.key: c for c in readiness(True, False, [], 0.0, 30.0, _ready_cfg())}
    assert checks["engine"].level == "todo"
    assert checks["rest"].level == "warn" and "1:00" in checks["rest"].text


def test_alerte_de_montage_et_mesure_indicative():
    alert = Issue("error", "Les étincelles créent de fausses impulsions rouleau", problem="noise_engine")
    checks = readiness(True, False, [alert], 1800.0, None, Config())
    assert overall(checks) == "error"
    keys = {c.key: c.level for c in checks}
    assert keys["montage"] == "error" and keys["measure"] == "warn" and keys["rest"] == "info"
    # Au simulateur, la mesure du rouleau n'a pas de sens
    assert "measure" not in {c.key for c in readiness(True, True, [], 1800.0, None, Config())}


# --- Dérive thermique dans le journal ---------------------------------------------------------

CFG = Config(roller_diameter_mm=200.0, roller_inertia=0.37)
START = datetime(2026, 11, 8, 14, 0)


def _runs(powers, setup=None):
    entries = []
    for i, power in enumerate(powers):
        b, r, _ = simulate_run(seed=i)
        when = START + timedelta(minutes=2 * i)
        run = SavedRun(path=None, name=f"tir_dyno_{when:%Y-%m-%d_%H%M}", date=when.strftime("%d/%m/%Y %H:%M"),
                       simulated=True, t_b_us=b.tolist(), t_r_us=r.tolist(), config=CFG.to_dict(),
                       setup=dict(setup or {"rollers": "3 × 6 g"}))
        result = analyse_run(b, r, CFG)
        result.peak_power = power
        entries.append((run, result))
    return entries


def _drift(journal):
    return [w for w in journal.warnings if "chauffe" in w or "pas encore chaud" in w]


def test_moteur_qui_chauffe_signale():
    journal = build_journal(_runs([3.10, 3.04, 2.99, 2.95]), {"rollers": "3 × 6 g"})
    drift = _drift(journal)
    assert drift and "baisse" in drift[0] and "90 secondes" in drift[0]


def test_moteur_froid_au_debut_signale():
    journal = build_journal(_runs([2.90, 2.97, 3.03]), {"rollers": "3 × 6 g"})
    assert _drift(journal) and "chauffe" in _drift(journal)[0]


def test_dispersion_normale_sans_alerte():
    journal = build_journal(_runs([3.02, 2.98, 3.03, 2.99]), {"rollers": "3 × 6 g"})
    assert not _drift(journal)
