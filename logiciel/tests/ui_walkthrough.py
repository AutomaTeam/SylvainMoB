"""Parcours complet de l'interface sur le simulateur, avec captures d'écran.

Usage : python tests/ui_walkthrough.py <dossier_captures>
Les données utilisateur sont redirigées vers un dossier temporaire.
"""
import os
import sys
import tempfile
import time
import traceback
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PYQTGRAPH_QT_LIB", "PySide6")

sandbox = Path(tempfile.mkdtemp(prefix="banc_ui_"))
os.environ["APPDATA"] = str(sandbox / "appdata")

import banc.config as config_module

config_module.documents_dir = lambda: sandbox / "documents"
config_module.desktop_dir = lambda: sandbox / "bureau"

import banc.storage as storage_module
import banc.ui.page_analysis as analysis_module
import banc.ui.page_settings as settings_module

storage_module.desktop_dir = config_module.desktop_dir
storage_module.library_dir = config_module.library_dir
analysis_module.desktop_dir = config_module.desktop_dir
settings_module.desktop_dir = config_module.desktop_dir

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication

from banc.commissioning import milestones
from banc.plan_history import snapshot
from banc.processing import RunRecorder
from banc.ui import theme
from banc.ui.main_window import MainWindow
from banc.link import PortInfo
from banc.ui import page_compare, page_library, page_wiring

sys.path.insert(0, str(Path(__file__).resolve().parent))

page_compare.list_library = lambda folder=None: storage_module.list_library(config_module.library_dir())
page_library.list_library = lambda folder=None: storage_module.list_library(config_module.library_dir())
page_library.library_dir = config_module.library_dir


def pump(app, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)


def main(out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    errors = []

    def hook(*exc):
        errors.append(exc)
        traceback.print_exception(*exc)

    sys.excepthook = hook

    app = QApplication(sys.argv)
    app.setFont(theme.ui_font(10))
    app.setStyleSheet(theme.stylesheet())
    window = MainWindow()
    window.resize(1440, 900)
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    window.show()
    pump(app, 0.4)

    def shot(name):
        pump(app, 0.25)
        window.grab().save(str(out / f"{name}.png"))

    ctx = window.ctx
    dash = window.dashboard
    ctx.sounds.silent = True  # les bips sont notés, pas joués

    shot("01_accueil")
    QTimer.singleShot(100, lambda: app.activeModalWidget().reject())
    window.show_guide()
    assert window.current_page() is dash
    for key in ("wiring", "troubleshoot", "settings", "diagnostics", "library", "compare", "analysis"):
        window.go_to(key)
        shot(f"02_vide_{key}")

    window.go_to("dashboard")
    dash.toggle_simulator()
    assert ctx.link.connected and ctx.link.simulated
    pump(app, 0.6)

    def play(faults=False, notes=""):
        dash.faults_check.setChecked(faults)
        dash.notes_edit.setText(notes)
        dash.play_simulated_run()
        assert ctx.recorder.state == RunRecorder.ARMED
        started = time.monotonic()
        mid_shot = False
        while time.monotonic() - started < 25:
            pump(app, 0.05)
            if not mid_shot and ctx.recorder.state == RunRecorder.RECORDING and dash.live.speed_kmh > 30:
                mid_shot = True
                if not notes.startswith("Avec"):
                    shot("03_tir_en_cours")
            if mid_shot and ctx.recorder.state == RunRecorder.IDLE:
                break
        assert mid_shot, "le tir automatique ne s'est pas déclenché"
        assert ctx.recorder.state == RunRecorder.IDLE, "le tir automatique ne s'est pas arrêté"
        pump(app, 0.3)

    # Fiche réglage : recopiée dans chaque tir, compteur de tirs par réglage
    ctx.cfg.current_setup = {"main_jet": "70", "exhaust": "origine"}
    ctx.save_config()
    pump(app, 0.1)
    assert "Gicleur 70" in dash.setup_label.text() and "1er sur 3" in dash.setup_label.text(), dash.setup_label.text()

    play(False, "Pot d'origine")
    first = ctx.result
    assert ctx.run.setup == {"main_jet": "70", "exhaust": "origine"}
    assert "2e sur 3" in dash.setup_label.text(), dash.setup_label.text()
    print(f"tir 1 : {first.peak_power:.2f} ch à {first.peak_power_x:.0f} tr/min, qualité {first.quality_label}")
    assert window.current_page() is window.analysis
    assert {"arme", "depart", "fin"} <= set(ctx.sounds.played), ctx.sounds.played
    # Feu vert : juste après un tir, le moteur doit se reposer avant le suivant
    pump(app, 0.6)
    assert "Repos du moteur" in dash.ready_label.text(), dash.ready_label.text()
    window.go_to("dashboard")
    pump(app, 0.3)
    shot("03b_feu_vert")
    window.go_to("analysis")
    assert ctx.run.config["atmos_source"] == "capteur", "les conditions du capteur d'air doivent être retenues"
    assert abs(ctx.run.config["atmos_temp_c"] - 25.08) < 0.05
    assert dash.air_row.isVisibleTo(dash)
    excel = list((sandbox / "bureau").glob("tir_dyno_*.xlsx"))
    assert len(excel) == 1, "un classeur doit accompagner le CSV de chaque tir"
    assert 1.3 < first.peak_power < 3.0, first.peak_power
    desktop_files = list((sandbox / "bureau").glob("tir_dyno_*.csv"))
    assert len(desktop_files) == 1, desktop_files

    analysis = window.analysis
    shot("04_analyse_2_graphiques")
    analysis.raw_check.setChecked(True)
    shot("05_analyse_points_bruts")
    analysis.raw_check.setChecked(False)
    analysis.tabs.setCurrentIndex(1)
    shot("06_analyse_4_graphiques")
    analysis.tabs.setCurrentIndex(2)
    shot("07_analyse_anomalies")
    analysis.tabs.setCurrentIndex(3)
    shot("08_analyse_donnees")
    assert analysis.data_table.rowCount() == 400
    analysis.tabs.setCurrentIndex(4)
    shot("08b_analyse_conseils")
    assert analysis.advice_layout.count() >= 3, "au moins un conseil et la méthode"
    assert "Gicleur 70" in analysis.setup_text.text()
    assert "rapport fixe" in analysis.transmission_text.text(), analysis.transmission_text.text()
    analysis.tabs.setCurrentIndex(0)

    # Déplacement manuel de la zone de tir
    before = first.peak_power
    zone = first.zone
    shift = (zone[1] - zone[0]) / 2.0
    analysis.zone_region.setRegion((zone[0] + shift, zone[1]))
    pump(app, 0.2)
    assert abs(ctx.result.zone[0] - (zone[0] + shift)) < 0.01
    analysis.zone_region.setRegion(zone)
    pump(app, 0.2)

    # Lissage : recalcul depuis les impulsions brutes
    analysis.smooth_slider.setValue(12)
    pump(app, 0.5)
    assert ctx.run.config["smoothing_s"] == 1.2
    analysis.smooth_slider.setValue(5)
    pump(app, 0.5)

    # Second tir, avec les défauts du cahier des charges
    window.go_to("dashboard")
    pump(app, 0.3)
    play(True, "Avec décrochages")
    second = ctx.result
    print(f"tir 2 : {second.peak_power:.2f} ch, {second.inserted} impulsions reconstituées, "
          f"{second.removed} parasites, qualité {second.quality_label}")
    assert second.inserted + second.removed > 0
    assert abs(second.peak_power - first.peak_power) / first.peak_power < 0.1, \
        "les décrochages ne doivent plus fausser la puissance"
    analysis.tabs.setCurrentIndex(1)
    shot("09_tir_defauts_4_graphiques")
    analysis.tabs.setCurrentIndex(2)
    shot("10_tir_defauts_anomalies")
    analysis.tabs.setCurrentIndex(4)
    assert "rapport fixe" in analysis.transmission_text.text(), "les parasites ne doivent pas faire croire à un variateur"
    pump(app, 0.2)
    shot("10b_tir_defauts_conseils")
    analysis.tabs.setCurrentIndex(0)

    # Exports directs (sans boîte de dialogue)
    exports = sandbox / "exports"
    exports.mkdir()
    from banc.report import export_pdf
    from banc.storage import export_xlsx, write_csv
    export_pdf(out / "rapport.pdf", ctx.run, ctx.result, ctx.cfg)
    export_xlsx(exports / "r.xlsx", ctx.run, ctx.result, ctx.cfg)
    export_xlsx(out / "classeur.xlsx", ctx.run, ctx.result, ctx.cfg)
    write_csv(exports / "r.csv", ctx.result)
    ctx.open_table_file(exports / "r.xlsx")
    pump(app, 0.2)
    shot("11_fichier_relu")
    assert ctx.run is None and not ctx.result.has_raw
    analysis.zone_region.setRegion((1.0, 6.0))
    pump(app, 0.2)
    assert ctx.result.quality_label == "n/d"

    # Historique et comparaison
    window.go_to("library")
    pump(app, 0.2)
    assert window.library.table.rowCount() == 2
    window.library.table.selectAll()
    pump(app, 0.1)
    shot("12_historique")
    window.library.compare_selected()
    pump(app, 0.4)
    assert window.current_page() is window.compare
    assert not window.compare.mix_banner.isVisibleTo(window.compare)
    assert "Répétabilité bonne" in window.compare.repeat_label.text(), window.compare.repeat_label.text()
    assert window.compare.table.rowCount() == 2
    shot("13_comparaison")
    # Un fichier produit par l'ancien programme V11, mêlé aux tirs du logiciel
    window.compare.add_files([str(Path(__file__).resolve().parent / "donnees" / "tir_format_V11_simule.csv")])
    pump(app, 0.3)
    assert window.compare.table.rowCount() == 3
    assert "V11" in window.compare.mix_banner.label.text()
    assert "simulés" not in window.compare.mix_banner.label.text()
    assert not window.compare.repeat_label.isVisibleTo(window.compare), "pas de moyenne entre fichiers et tirs"
    shot("13b_comparaison_fichier_V11")
    assert not window.compare.groups_frame.isVisibleTo(window.compare), "une seule fiche : pas d'avant/après"

    # Avant / après : le second tir reçoit une autre fiche, comme corrigée depuis l'historique
    runs = storage_module.list_library(config_module.library_dir())
    changed = next(run for run in runs if run.notes == "Avec décrochages")
    changed.setup = {"main_jet": "72", "exhaust": "origine"}
    storage_module.save_to_library(changed, changed.analyse(), ctx.cfg.__class__.from_dict(changed.config),
                                   changed.path.parent)
    ctx.library_changed.emit()
    window.compare.select_runs([str(run.path) for run in reversed(runs)])
    pump(app, 0.4)
    compare = window.compare
    assert compare.groups_frame.isVisibleTo(compare)
    assert compare.groups_table.rowCount() == 2
    assert compare.groups_table.item(1, 6).text() == "Pas assez de tirs", compare.groups_table.item(1, 6).text()
    assert compare.groups_table.item(0, 4).text().endswith(" s"), "chrono d'accélération de la référence"
    assert "Gicleur principal : 70 → 72" in compare.groups_text.text(), compare.groups_text.text()
    assert "Aucun réglage" in compare.repeat_label.text(), compare.repeat_label.text()
    shot("13c_comparaison_avant_apres")
    window.go_to("library")
    pump(app, 0.2)
    assert any("Gicleur 72" in (window.library.table.item(row, 7).text() or "")
               for row in range(window.library.table.rowCount()))
    library = window.library
    library.table.selectRow(0)
    library.source.setCurrentIndex(1)
    assert not library.delete_button.isEnabled()
    assert library.table.rowCount() == sum(not r.simulated for r in library.runs)
    library.source.setCurrentIndex(2)
    assert library.table.rowCount() == sum(r.simulated for r in library.runs)
    library.source.setCurrentIndex(0)
    window.library.search.setText("gicleur 72")
    pump(app, 0.1)
    assert window.library.table.rowCount() == 1
    window.library.search.setText("")

    # Journal de réglage : les deux fiches de la séance, dans l'ordre
    window.go_to("journal")
    pump(app, 0.4)
    page = window.journal
    assert page.source.currentData() is True, "seulement des tirs simulés : ils sont affichés"
    assert page.table.rowCount() == 2, page.table.rowCount()
    assert "monté" in page.table.item(0, 0).text() and "depuis 1" in page.table.item(1, 1).text()
    assert "Gicleur principal" in page.table.item(1, 1).text(), page.table.item(1, 1).text()
    assert page.best_title.text() == "Pas encore de meilleur réglage", page.best_title.text()
    assert [a.title for a in page.journal.next_steps] == ["Encore 2 tirs avec ce réglage"]
    shot("13d_journal")
    page.compare_button.click()
    pump(app, 0.4)
    assert window.current_page() is window.compare and window.compare.groups_table.rowCount() == 2

    # Diagnostic en direct
    window.go_to("diagnostics")
    pump(app, 1.0)
    window.diagnostics.command.setText("ping")
    window.diagnostics.send_command()
    pump(app, 0.5)
    shot("14_diagnostic")
    assert "#PONG" in window.diagnostics.terminal.toPlainText()

    # Autotest guidé, de la commande jusqu'au verdict
    window.diagnostics.toggle_test()
    pump(app, 0.5)
    assert "en cours" in window.diagnostics.health.text()
    pump(app, 3.0)
    assert "Autotest réussi" in window.diagnostics.health.text(), window.diagnostics.health.text()
    shot("14b_autotest")
    window.diagnostics.toggle_test()
    pump(app, 2.5)

    # Étalonnage de l'inertie par masse tombante, sur le simulateur
    from banc.ui.page_calibration import CalibrationDialog
    # Le tir précédent injectait des pertes aléatoires. Étalonner sur un signal propre.
    dash.faults_check.setChecked(False)
    truth = ctx.link.virtual.bench.inertia
    calibration = CalibrationDialog(ctx, window)
    calibration.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    calibration.show()
    calibration.mass.setValue(20.0)
    calibration.diameter.setValue(60.0)
    for _ in range(2):
        calibration.toggle()
        assert ctx.calibrating
        pump(app, 5.0)
        calibration.toggle()
        pump(app, 0.2)
    assert not ctx.calibrating and ctx.link.virtual.bench.engine_connected
    assert len(calibration.results) == 2, calibration.status.text()
    measured = calibration.mean_inertia()
    print(f"étalonnage : {measured:.4f} kg·m² mesuré, {truth:.4f} kg·m² en réalité")
    assert abs(measured - truth) / truth < 0.05
    calibration.grab().save(str(out / "14c_etalonnage.png"))
    calibration.reject()

    # Une ligne de service corrompue ne doit plus tuer le thread de lecture
    before = ctx.link.stats.lines
    ctx.link.parser.parse_line("#CFG,x,y")
    pump(app, 0.4)
    assert ctx.link.stats.lines > before + 1

    # Barre d'espace : limitée au tableau de bord
    assert not window.space_shortcut.isEnabled()

    # Réglages : changement du rouleau, puis recalcul du tir ouvert
    window.go_to("settings")
    pump(app, 0.2)
    settings = window.settings
    settings.diameter.setValue(250.0)
    settings.use_computed()
    settings.confirmed.setChecked(True)
    pump(app, 0.2)
    shot("15_reglages")
    assert ctx.cfg.roller_confirmed and ctx.cfg.roller_diameter_mm == 250.0
    assert dash._next_milestone is None or dash._next_milestone.key != "roller"
    assert abs(ctx.cfg.roller_inertia - settings._computed_inertia) < 1e-3

    window.go_to("wiring")
    shot("16_cablage")
    # Plan de montage : un modèle fautif fait apparaître ses erreurs, 4 aimants réajustent l'anti-rebond
    wiring = window.wiring
    wiring.apply_preset("pdf")
    pump(app, 0.2)
    assert sum(f.level == "error" for f in wiring.findings) >= 2
    # Annuler / rétablir le changement de modèle
    wiring.undo()
    assert wiring.inst.spark_pin == "D2" and ctx.cfg.installation["spark_pin"] == "D2"
    wiring.redo()
    assert wiring.inst.spark_pin == "D3" and wiring.widgets["spark_pin"].currentData() == "D3"
    wiring.grounds_check.setChecked(True)
    shot("16b_cablage_pdf")
    wiring.apply_preset("conseille")
    wiring.widgets["cfg:pulses_per_rev"].setValue(4)
    pump(app, 0.2)
    assert ctx.cfg.speed_limit_kmh() > wiring.inst.bench_max_kmh
    assert settings.pulses.value() == 4
    wiring.widgets["cfg:pulses_per_rev"].setValue(1)
    pump(app, 0.2)
    # Plan modifié après une vérification réussie : il faut la refaire, ou revenir au plan vérifié
    saved_check = dict(ctx.cfg.last_check)
    ctx.cfg.last_check = {"passed": True, "simulated": False, "date": "03/12/2026 10:00", "summary": "montage validé",
                          "plan": snapshot(ctx.cfg)}
    ctx.save_config()
    assert not wiring.since_check.isVisibleTo(wiring)
    wiring.widgets["gap_mm"].setValue(7.0)
    pump(app, 0.2)
    assert wiring.since_check.isVisibleTo(wiring) and "Distance capteur" in wiring.since_label.text()
    assert next(s for s in milestones(ctx.cfg, False) if s.key == "check").title == "Revérifier le montage modifié"
    shot("16d_cablage_modifie_depuis_verification")
    wiring.revert_to_checked()
    pump(app, 0.2)
    assert not wiring.since_check.isVisibleTo(wiring) and wiring.inst.gap_mm == 3.0
    ctx.cfg.last_check = saved_check
    ctx.save_config()
    # Dépannage : une étape de la vérification guidée et un arbre de questions
    troubleshoot = window.troubleshoot
    window.go_to("troubleshoot")
    troubleshoot.start_wizard()
    troubleshoot.run_step()
    assert "plan" in troubleshoot.results
    troubleshoot.open_tree("no_rpm")
    troubleshoot._choose("arbre:no_link")
    assert troubleshoot.tree_key == "no_link"
    shot("16c_depannage")

    # Surveillance en direct : une panne simulée déclenche une alerte sur le Tableau de bord
    assert ctx.link.simulated
    troubleshoot.sim_combo.setCurrentIndex(troubleshoot.sim_combo.findData("bruit"))
    ctx.link.virtual.bench.reconnect_engine()
    window.go_to("dashboard")
    end = time.monotonic() + 30
    while not any(a.issue.problem == "noise_engine" for a in ctx.health.active) and time.monotonic() < end:
        pump(app, 0.2)
    problems = {a.issue.problem for a in ctx.health.active}
    print(f"surveillance : {sorted(problems)}")
    assert "noise_engine" in problems, problems
    assert dash.health_banner.isVisibleTo(dash)
    shot("21_alerte_tableau_de_bord")
    ctx.open_alerts()
    pump(app, 0.3)
    assert troubleshoot.stack.currentIndex() == 3 and troubleshoot.alerts_box.count() >= 1
    shot("21b_alertes_en_direct")
    window.go_to("diagnostics")
    pump(app, 0.4)
    window.diagnostics.tick()
    assert "Montage :" in window.diagnostics.health.text()
    # Mise en service et paquet d'aide
    window.go_to("troubleshoot")
    troubleshoot.stack.setCurrentIndex(0)
    troubleshoot.refresh_milestones()
    pump(app, 0.2)
    shot("21c_mise_en_service")
    bundle = troubleshoot.write_support_bundle()
    with zipfile.ZipFile(bundle) as archive:
        assert {"LISEZMOI.txt", "plan_de_montage.txt", "schema.svg", "reglages.json"} <= set(archive.namelist())
        assert "fausses impulsions" in archive.read("LISEZMOI.txt").decode("utf-8")
    # Ne plus signaler : l'alerte disparaît et ne revient pas après reconnexion
    noise = next(a for a in ctx.health.active if a.issue.problem == "noise_engine")
    ctx.open_alerts()
    troubleshoot._mute_forever(noise.key)
    pump(app, 0.3)
    assert noise.key in ctx.cfg.muted_alerts
    assert not any(a.key == noise.key for a in ctx.health.active)
    ctx.health.reset()
    assert noise.key in ctx.health.always_muted
    troubleshoot._refresh_alerts()
    shot("21d_alerte_desactivee")
    troubleshoot.unmute_all()
    assert not ctx.cfg.muted_alerts
    troubleshoot.sim_combo.setCurrentIndex(troubleshoot.sim_combo.findData("aucune"))
    ctx.health.reset()
    ctx.health_changed.emit()

    # Ouvre un ancien tir : le bandeau propose le recalcul avec le nouveau rouleau
    window.library.reload()
    window.library.table.selectRow(0)
    window.library.open_selected()
    pump(app, 0.3)
    assert analysis.recompute_banner.isVisibleTo(analysis)
    old_peak = ctx.result.peak_power
    analysis.recompute_with_current()
    pump(app, 0.3)
    assert not analysis.recompute_banner.isVisibleTo(analysis)
    assert ctx.result.peak_power != old_peak
    shot("17_recalcule")

    # Les autres tirs gardent l'ancien rouleau : l'historique, le journal et les Réglages proposent de tout recalculer
    window.go_to("library")
    pump(app, 0.2)
    stale = len(window.library.runs) - 1
    assert stale > 0 and window.library.stale_banner.isVisibleTo(window.library)
    assert window.library.stale_banner.label.text().startswith(f"{stale} tir")
    window.go_to("journal")
    pump(app, 0.3)
    assert window.journal.banner.button.isVisibleTo(window.journal)
    asked = []
    original_question = settings_module.QMessageBox.question
    settings_module.QMessageBox.question = lambda *a, **k: asked.append(a[2]) or settings_module.QMessageBox.StandardButton.Yes
    settings.offer_recompute()
    settings_module.QMessageBox.question = original_question
    pump(app, 0.3)
    assert asked and asked[0].startswith(f"{stale} tir"), asked
    assert not window.library.stale_banner.isVisibleTo(window.library)
    assert not window.journal.banner.isVisibleTo(window.journal) or not window.journal.banner.button.isVisibleTo(window.journal)
    shot("17b_journal_recalcule")

    # Téléversement du firmware, sur un chargeur simulé
    from banc import flasher
    from banc.ui.page_wiring import FlashDialog
    from fake_bootloader import FakeBootloader
    fake = FakeBootloader()
    original_open = flasher.open_port
    original_ports = page_wiring.available_ports
    flasher.open_port = lambda device, baud: fake.open(baud)
    page_wiring.available_ports = lambda: [PortInfo("COM9", "Arduino Uno", True)]
    window.go_to("wiring")
    dialog = FlashDialog(ctx, window)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    dialog.show()
    pump(app, 0.2)
    dialog.grab().save(str(out / "18_televersement_avant.png"))
    dialog.start()
    assert not ctx.link.connected, "le téléversement doit libérer le port"
    end = time.monotonic() + 15
    while dialog.running and time.monotonic() < end:
        pump(app, 0.05)
    dialog.grab().save(str(out / "19_televersement_fin.png"))
    assert "installé et vérifié" in dialog.status.text(), dialog.status.text()
    image = flasher.parse_intel_hex(flasher.firmware_hex_path().read_text(encoding="ascii"))
    assert fake.flash[:len(image)] == image
    dialog.close()
    flasher.open_port = original_open
    page_wiring.available_ports = original_ports

    # Coupure USB : le logiciel se reconnecte tout seul et le signale comme un défaut de montage
    from banc.ui import page_dashboard
    original_dash_ports = page_dashboard.available_ports
    page_dashboard.available_ports = lambda: [PortInfo("loop://", "boucle de test", True)]
    ctx.cfg.last_port = "loop://"
    window.go_to("dashboard")
    dash.refresh_ports()
    dash.toggle_connection()
    pump(app, 0.3)
    assert ctx.link.connected and not ctx.link.simulated
    ctx.link.error = "Liaison perdue : coupure de test"
    ctx.link.connected = False
    pump(app, 0.4)
    assert dash._reconnect is not None
    shot("22_reconnexion")
    end = time.monotonic() + 8
    while not ctx.link.connected and time.monotonic() < end:
        pump(app, 0.1)
    assert ctx.link.connected, "reconnexion automatique attendue"
    assert any(a.issue.problem == "link_loss" for a in ctx.health.active)
    dash.toggle_connection()
    pump(app, 0.2)
    page_dashboard.available_ports = original_dash_ports
    ctx.health.reset()
    ctx.health_changed.emit()

    # Capteurs moteur (firmware 2.3) : thermocouple et sonde lambda décrits dans le plan de montage
    ctx.cfg.installation = {**ctx.cfg.installation, "engine_temp_sensor": "max6675", "lambda_sensor": "spartan"}
    ctx.save_config()
    window.go_to("dashboard")
    dash.toggle_simulator()
    assert ctx.link.simulated
    end = time.monotonic() + 10
    while not (dash.temp_row.isVisibleTo(dash) and dash.afr_row.isVisibleTo(dash)) and time.monotonic() < end:
        pump(app, 0.2)
    assert "°C" in dash.temp_value.text() and "AFR" in dash.afr_value.text(), (dash.temp_value.text(),
                                                                              dash.afr_value.text())
    shot("23_capteurs_moteur")
    dash.open_big_display()
    pump(app, 0.4)
    assert dash.big.engine.isVisible() and "AFR" in dash.big.engine.text()
    dash.big.grab().save(str(out / "23b_grand_affichage_capteurs.png"))
    dash.big.close()
    play(False, "Avec sonde lambda et thermocouple")
    assert len(ctx.result.lambda_t) > 50 and ctx.result.engine_temp, "richesse et température du tir"
    assert ctx.run.lambda_raw and ctx.run.engine_temp
    analysis.tabs.setCurrentIndex(analysis_module.RICHNESS_TAB)
    assert analysis.tabs.isTabVisible(analysis_module.RICHNESS_TAB)
    shot("24_analyse_richesse")
    assert "AFR" in analysis.richness_label.text(), analysis.richness_label.text()
    analysis.tabs.setCurrentIndex(analysis_module.ADVICE_TAB)
    pump(app, 0.2)
    shot("24b_conseils_carburation")
    window.go_to("dashboard")
    pump(app, 0.8)
    assert any(c.key == "rest" and "Moteur" in c.text for c in dash.last_checks), [c.text for c in dash.last_checks]
    # Paquet d'aide relu, avec le flux de la sonde
    bundle_lambda = troubleshoot.write_support_bundle()
    replay = troubleshoot.open_bundle_replay(str(bundle_lambda))
    assert "Grandeurs par fenêtre" in replay and "Sonde lambda :" in replay, replay[:400]
    pump(app, 0.2)
    troubleshoot.replay_dialog.grab().save(str(out / "25_relecture_paquet.png"))
    troubleshoot.replay_dialog.close()
    # Apprendre le bruit normal du banc
    ctx.open_alerts()
    pump(app, 0.2)
    assert troubleshoot.learn_noise(confirm=False)
    shot("25b_apprentissage")
    troubleshoot.forget_noise()
    # Rapport de séance en PDF, puis sauvegarde complète et restauration
    window.go_to("journal")
    pump(app, 0.3)
    window.journal.no_open = True
    pdf = window.journal.export_session()
    assert pdf and pdf.read_bytes().startswith(b"%PDF")
    window.go_to("settings")
    backup = window.settings.make_backup()
    vehicle = ctx.cfg.vehicle_name
    ctx.cfg.vehicle_name = "Autre mobylette"
    message = window.settings.restore_backup(str(backup), confirm=False)
    assert ctx.cfg.vehicle_name == vehicle and "restaurée" in message, message
    assert ctx.cfg.installation.get("lambda_sensor") == "spartan"
    window.go_to("dashboard")
    dash.toggle_simulator()
    pump(app, 0.2)
    assert not ctx.link.connected

    # Petits écrans : tout doit rester utilisable, sans déborder
    window.go_to("dashboard")
    dash.toggle_simulator()
    pump(app, 0.4)
    for width, height in ((1366, 768), (1093, 560), (980, 500)):
        window.resize(width, height)
        pump(app, 0.2)
        assert (window.width(), window.height()) == (width, height), (window.width(), window.height())
        for key in ("dashboard", "analysis", "diagnostics", "wiring", "troubleshoot"):
            window.go_to(key)
            shot(f"20_{width}_{key}")
    window.resize(1440, 900)
    window.go_to("dashboard")
    pump(app, 0.2)
    assert dash.history_card.isVisible()

    # Fermer en plein tir ne doit pas faire perdre le tir
    count = len(storage_module.list_library(config_module.library_dir()))
    dash.throttle.setValue(100)
    dash.toggle_run()
    assert ctx.recorder.state == RunRecorder.RECORDING
    pump(app, 2.5)
    window.close()
    pump(app, 0.2)
    assert not ctx.link.connected
    assert len(storage_module.list_library(config_module.library_dir())) == count + 1, "le tir en cours doit être gardé"

    if errors:
        print(f"ECHEC : {len(errors)} exception(s) dans l'interface")
        return 1
    print(f"OK : parcours complet sans exception. Captures dans {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
