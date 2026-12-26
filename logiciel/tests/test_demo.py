"""Tests du mode démo : faux historique dans un dossier à part, jamais dans les vrais tirs."""
from banc import config, demo
from banc.journal import build_journal
from banc.storage import list_library, load_run


def test_demo_dans_son_dossier_et_journal_lisible(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DEMO_DIR", None)
    real = config.library_dir()
    demo.enter(tmp_path / "demo")
    for folder in (config.library_dir(), config.app_data_dir(), config.desktop_dir()):
        assert folder.is_relative_to(tmp_path / "demo")
    assert demo.needs_runs()

    seances = [s[:5] + (2,) + s[6:] for s in demo.SEANCES[4:6]]
    calls = []
    assert demo.generate(seances, progress=calls.append) == 4 == demo.run_count(seances)
    assert calls == [1, 2, 3, 4] and not demo.needs_runs()
    assert config.load_config().current_setup == demo.MONTE

    runs = list_library()
    assert len(runs) == 4 and all(r.notes.startswith("DÉMO") and not r.simulated for r in runs)
    entries = [(run, run.analyse()) for run in map(load_run, (r.path for r in runs))]
    journal = build_journal(entries, demo.MONTE)
    assert [s.short for s in journal.steps] == ["réglage de départ", "Gicleur 72"]

    demo.enter(tmp_path / "demo", fresh=True)
    assert demo.needs_runs()
    monkeypatch.setattr(config, "DEMO_DIR", None)
    assert config.library_dir() == real


def test_demo_d_une_ancienne_version_refaite(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DEMO_DIR", None)
    folder = tmp_path / "demo"
    (folder / "documents" / "BancPuissance" / "tirs").mkdir(parents=True)
    (folder / "documents" / "BancPuissance" / "tirs" / "vieux.json").write_text("{}", encoding="utf-8")
    demo.enter(folder)  # pas de marque de version : démo d'avant 2.8, refaite
    assert demo.needs_runs() and (folder / demo.MARKER).read_text(encoding="utf-8") == demo.DEMO_VERSION
    demo.generate([s[:5] + (1,) + s[6:] for s in demo.SEANCES[5:6]])
    run = list_library()[0]
    assert run.lambda_raw and run.engine_temp and run.analyse().lambda_t.size
    demo.enter(folder)  # même version : gardée
    assert not demo.needs_runs()
    monkeypatch.setattr(config, "DEMO_DIR", None)
