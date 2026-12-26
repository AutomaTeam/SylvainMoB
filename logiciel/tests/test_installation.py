"""Plan de montage, contrôles électriques et vérification guidée sur des pannes simulées."""
import numpy as np
import pytest

from banc.config import Config
from banc.installation import (
    PRESET_MAGNETS,
    PRESETS,
    Installation,
    apply_fix,
    causes_for,
    check_plan,
    d2_low_voltage,
    d3_levels,
    expected_values,
    ground_plan,
    looks_like_mains,
    preset,
    recommended_blanking_r,
    spark_coincidence,
)
from banc.protocol import EventStore, StreamParser
from banc.simulator import SimFaults, VirtualArduino, VirtualBench
from banc.troubleshoot import (
    STEPS,
    TREES,
    Counters,
    Measurement,
    evaluate,
    evaluate_link,
    evaluate_plan,
    instruction_text,
    node_text,
)


def errors(inst, cfg=None):
    return [f.title for f in check_plan(inst, cfg or Config()) if f.level == "error"]


# --- Calculs électriques ---------------------------------------------------------

def test_niveaux_d3_du_montage_conseille():
    # 12 V, rappel 1 kΩ, pont 3,3 / 2,2 kΩ et rappel interne de 35 kΩ : 4,1 V au repos, 0,26 V actif
    rest, active = d3_levels(Installation())
    assert rest == pytest.approx(4.10, abs=0.03)
    assert active == pytest.approx(0.26, abs=0.03)


def test_pc817_avec_r4_330_ohms_ne_descend_pas_assez_au_gain_minimal():
    assert d2_low_voltage(Installation(r4_ohm=330.0)) > 1.5
    assert d2_low_voltage(Installation(r4_ohm=2200.0)) < 0.5


def test_montage_conseille_et_isole_sans_erreur():
    assert errors(preset("conseille")) == []
    assert errors(preset("isole")) == []


def test_schema_du_pdf_signale_ses_deux_erreurs():
    titles = errors(preset("pdf"))
    assert any("pin 3" in t for t in titles)
    assert any("PC817" in t for t in titles)


def test_pas_de_rappel_sur_un_npn_derriere_un_pont():
    assert any("lit toujours 0" in t for t in errors(Installation(pullup_ohm=0.0)))


def test_12_volts_sans_pont_diviseur():
    assert any("plus que les 5 V" in t for t in errors(Installation(divider_top_ohm=0.0, divider_bottom_ohm=0.0)))


def test_capteur_pnp_avec_rappel_vers_le_plus():
    titles = errors(Installation(roller_sensor="lj18a3pnp"))
    assert any("PNP" in t for t in titles)
    assert errors(Installation(roller_sensor="lj18a3pnp", pullup_ohm=0.0)) == []


def test_njk_sur_le_5_volts_de_l_uno():
    inst = Installation(roller_supply="uno", pullup_to="5v", divider_top_ohm=0.0, divider_bottom_ohm=0.0)
    assert any("sous-alimenté" in t for t in errors(inst))


def test_masses():
    assert any("non reliée" in t for t in errors(Installation(roller_gnd_tied=False)))
    # Alimentation isolée mais masse reliée à l'UNO : l'isolation est court-circuitée
    assert any("isolée" in t for t in errors(Installation(spark_supply="pile", spark_gnd_tied=True)))
    plan = ground_plan(Installation(spark_supply="b0505s", spark_gnd_tied=False))
    assert len(plan) == 2 and "ne pas relier" in plan[1][0]


def test_quatre_aimants_imposent_un_anti_rebond_plus_court():
    cfg = Config(pulses_per_rev=4)
    inst = Installation()
    finding = next(f for f in check_plan(inst, cfg) if f.fix == "blanking_r")
    assert finding.level == "error"
    apply_fix("blanking_r", inst, cfg)
    assert cfg.blanking_rouleau_us == recommended_blanking_r(inst, cfg)
    assert cfg.speed_limit_kmh() > inst.bench_max_kmh
    assert not any(f.fix == "blanking_r" for f in check_plan(inst, cfg))


def test_moteur_quatre_temps_et_reglage_d_etincelles():
    cfg = Config()
    inst = Installation(engine="4t")
    assert any(f.fix == "sparks" for f in check_plan(inst, cfg))
    apply_fix("sparks", inst, cfg)
    assert cfg.sparks_per_rev == 0.5


def test_plan_relu_avec_valeurs_inconnues():
    inst = Installation.from_dict({"roller_sensor": "inconnu", "r1_ohm": "abc", "opto_used": 0, "gap_mm": "4"})
    assert inst.roller_sensor == "njk5002c" and inst.r1_ohm == 10_000.0
    assert inst.opto_used is False and inst.gap_mm == 4.0
    assert Installation.from_dict(Installation(gap_mm=7.0).to_dict()).gap_mm == 7.0
    assert Config.from_dict({"installation": "pas un dict"}).installation == {}


def test_causes_classees_selon_le_plan():
    # Sur le schéma du PDF, l'inversion du PC817 doit passer devant la pince
    top = causes_for("no_spark", preset("pdf"), Config())[0]
    assert "D3" in top.text or "PC817" in top.text
    top = causes_for("resets", Installation(spark_supply="pile", spark_gnd_tied=True), Config())[0]
    assert "isolation" in top.text


@pytest.mark.parametrize("key", list(PRESETS))
def test_tous_les_textes_se_remplissent(key):
    inst = preset(key)
    cfg = Config(pulses_per_rev=PRESET_MAGNETS.get(key, 1))
    for step in STEPS:
        assert "{" not in instruction_text(step, inst, cfg)
    for tree in TREES.values():
        for node in tree.nodes.values():
            assert "{" not in node_text(node.text, inst, cfg)
    for problem in ("no_spark", "spark_doubles", "spark_missing", "no_roller", "roller_missing", "roller_extra",
                    "noise_engine", "resets", "link_loss", "mains_d2", "mains_d3", "idle_double", "idle_half",
                    "air_missing", "d3_high", "d3_low", "d2_low"):
        assert causes_for(problem, inst, cfg)
    assert expected_values(inst, cfg)["five_turns"] == str(5 * cfg.pulses_per_rev)


def test_arbres_de_depannage_complets():
    for key, tree in TREES.items():
        assert tree.start in tree.nodes, key
        for name, node in tree.nodes.items():
            if node.problem:
                assert causes_for(node.problem, Installation(), Config()), (key, name)
            if not node.options:
                continue
            for _, target in node.options:
                if target.startswith("arbre:"):
                    assert target[6:] in TREES, (key, name)
                else:
                    assert target in tree.nodes, (key, name, target)
        # Chaque nœud est atteignable depuis le départ
        seen, todo = set(), [tree.start]
        while todo:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            todo += [t for _, t in tree.nodes[name].options if not t.startswith("arbre:")]
        assert seen == set(tree.nodes), (key, set(tree.nodes) - seen)


# --- Signatures dans les impulsions ------------------------------------------

def test_ronflement_secteur_reconnu():
    t = np.arange(200) * 20_000 + np.random.default_rng(1).integers(0, 8, 200)
    assert looks_like_mains(t) == 50.0
    assert looks_like_mains(np.cumsum(np.random.default_rng(2).uniform(15_000, 25_000, 200))) == 0.0


def test_coincidence_avec_les_etincelles():
    t_b = np.arange(0, 5_000_000, 33_000)
    noisy = t_b[::3] + 20
    random = np.sort(np.random.default_rng(3).integers(0, 5_000_000, 60))
    assert spark_coincidence(t_b, noisy) > 0.9
    assert spark_coincidence(t_b, random) < 0.2


# --- Vérification guidée sur le simulateur -------------------------------------

def measure(cfg, scenario, seconds, faults=None, settle=1.0, seed=3):
    bench = VirtualBench(inertia=cfg.total_inertia, radius_m=cfg.roller_radius_m, pulses_per_rev=cfg.pulses_per_rev,
                         faults=faults or SimFaults(), seed=seed)
    arduino = VirtualArduino(bench)
    store = EventStore()
    parser = StreamParser(store)
    arduino.write_line(f"SET BB {cfg.blanking_bougie_us}")
    arduino.write_line(f"SET BR {cfg.blanking_rouleau_us}")

    def run(duration):
        for _ in range(round(duration / 0.05)):
            arduino.advance(0.05)
            for line in arduino.read_lines():
                parser.parse_line(line)

    scenario(arduino)
    run(settle)
    before, start = Counters.of(parser.stats), store.latest_us
    run(seconds)
    t_b, t_r = store.window(start + 1, store.latest_us)
    return Measurement.between(t_b, t_r, seconds, before, Counters.of(parser.stats))


STOP = lambda a: a.bench.stop_engine()
IDLE = lambda a: a.bench.reconnect_engine()
HAND = lambda a: a.bench.hand_spin(5, 1.0)
REV = lambda a: a.play_script([(0.3, 0.0), (2.5, 0.9), (1.5, 0.0), (2.5, 1.0), (2.0, 0.0)])
STEP = {s.key: s for s in STEPS}


def check(key, m, inst=None, cfg=None):
    return evaluate(STEP[key], m, inst or Installation(), cfg or Config())


def problems(result):
    return {i.problem for i in result.issues}


def test_parcours_sans_panne():
    cfg = Config()
    assert evaluate_plan(Installation(), cfg).passed
    assert check("rest", measure(cfg, STOP, 4)).level == "ok"
    assert check("hand", measure(cfg, HAND, 7, settle=0.0)).level == "ok"
    idle = check("idle", measure(cfg, IDLE, 5))
    assert idle.level == "ok", idle.issues
    rev = check("rev", measure(cfg, REV, 8, settle=0.0))
    assert rev.level == "ok", rev.issues


def test_parcours_avec_quatre_aimants():
    cfg = Config(pulses_per_rev=4)
    apply_fix("blanking_r", Installation(), cfg)
    result = check("hand", measure(cfg, HAND, 7, settle=0.0), cfg=cfg)
    assert result.level == "ok", result.issues


def test_autotest_simule():
    cfg = Config()
    m = measure(cfg, lambda a: (a.bench.stop_engine(), a.write_line("TEST 1000 100")), 3)
    assert check("autotest", m).level == "ok"


def test_ronflement_au_repos():
    result = check("rest", measure(Config(), STOP, 4, SimFaults(hum_r_hz=50.0)))
    assert result.level == "error" and "mains_d3" in problems(result)


def test_aimant_manque_a_la_main():
    result = check("hand", measure(Config(pulses_per_rev=4), HAND, 7, SimFaults(missed_roller=0.5), settle=0.0),
                   cfg=Config(pulses_per_rev=4, blanking_rouleau_us=2000))
    assert result.level == "error" and "roller_missing" in problems(result)


def test_rien_sur_le_rouleau():
    result = check("hand", measure(Config(), HAND, 7, SimFaults(missed_roller=1.0), settle=0.0))
    assert "no_roller" in problems(result)


def test_pas_d_etincelle():
    result = check("idle", measure(Config(), IDLE, 5, SimFaults(misfire=1.0)))
    assert result.level == "error" and "no_spark" in problems(result)


def test_etincelles_doublees():
    cfg = Config(blanking_bougie_us=300)
    result = check("idle", measure(cfg, IDLE, 5, SimFaults(double_spark=0.5)), cfg=cfg)
    assert "spark_doubles" in problems(result)


def test_parasites_d_allumage_sur_le_rouleau():
    result = check("idle", measure(Config(), IDLE, 5, SimFaults(spark_noise_roller=0.6)))
    assert result.level == "error" and "noise_engine" in problems(result)


def test_parasites_pendant_les_coups_de_gaz():
    result = check("rev", measure(Config(), REV, 8, SimFaults(spark_noise_roller=0.3), settle=0.0))
    assert result.level == "error"
    assert problems(result) & {"noise_engine", "roller_extra"}


def test_redemarrages_moteur_tournant():
    result = check("idle", measure(Config(), IDLE, 8, SimFaults(resets_per_min=30.0), seed=5))
    assert "resets" in problems(result)


def test_plafond_d_anti_rebond_pendant_le_tir():
    cfg = Config(pulses_per_rev=4)  # anti-rebond de 8 ms laissé tel quel : plafond à 44 km/h
    result = check("rev", measure(cfg, REV, 8, settle=0.0), cfg=cfg)
    assert any(i.fix == "blanking_r" for i in result.issues)


def test_liaison():
    from banc.protocol import LinkStats
    assert not evaluate_link(False, False, LinkStats()).passed
    assert evaluate_link(True, True, LinkStats(firmware="simulateur")).level == "ok"
    assert evaluate_link(True, False, LinkStats(firmware="1.0")).level == "warn"
