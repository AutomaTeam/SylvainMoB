"""Tests des fichiers : CSV du cahier des charges, Excel, bibliothèque, rapport PDF."""
import csv

import pytest

from banc.config import Config
from banc.processing import analyse_run, change_zone
from banc.report import export_images, export_pdf
from banc.simulator import simulate_run
from banc.storage import (CSV_HEADER, SavedRun, export_xlsx, list_library, load_run, read_table_file,
                          save_to_library, write_csv)


def sim_config(**overrides) -> Config:
    """Réglages du rouleau du simulateur (200 mm, 0,37 kg·m²), indépendants des valeurs par défaut."""
    values = {"roller_diameter_mm": 200.0, "roller_inertia": 0.37}
    values.update(overrides)
    return Config(**values)


@pytest.fixture(scope="module")
def tir():
    b, r, _ = simulate_run()
    return b, r, analyse_run(b, r, sim_config())


def make_run(b, r, name="tir_dyno_2026-11-01_1200"):
    return SavedRun(path=None, name=name, date="01/11/2026 12:00", notes="Pot d'origine", simulated=True,
                    t_b_us=b.tolist(), t_r_us=r.tolist())


def test_csv_au_format_du_cahier_des_charges(tmp_path, tir):
    _, _, result = tir
    path = write_csv(tmp_path / "t.csv", result)
    rows = list(csv.reader(open(path, encoding="utf-8")))
    assert rows[0] == ["Temps (s)", "RPM Moteur", "Vitesse (km/h)", "Couple Moteur (Nm)", "Puissance (ch)"]
    assert rows[0] == CSV_HEADER
    assert len(rows) == 401
    assert float(rows[1][0]) == 0.0


def test_relecture_csv_et_csv_excel_francais(tmp_path, tir):
    _, _, result = tir
    path = write_csv(tmp_path / "t.csv", result)
    relu = read_table_file(path, sim_config())
    assert relu.peak_power == pytest.approx(result.peak_power, rel=0.08)
    assert not relu.has_raw

    # Le même fichier réenregistré par un Excel français : « ; » et virgule décimale
    excel = tmp_path / "excel.csv"
    excel.write_text("\n".join(l.replace(",", ";").replace(".", ",") for l in path.read_text(encoding="utf-8").splitlines()),
                     encoding="utf-8-sig")
    relu2 = read_table_file(excel, sim_config())
    assert len(relu2.t) == 400
    assert relu2.max_rpm == pytest.approx(result.max_rpm, abs=1)


def test_relecture_de_l_exemple_du_pdf(tmp_path):
    example = tmp_path / "exemple.csv"
    example.write_text("Temps (s),RPM Moteur,Vitesse (km/h),Couple Moteur (Nm),Puissance (ch)\n"
                       "0.0,2772.6,3.06,0.0,0.0\n0.0496,2648.9,3.06,0.0,0.0\n0.0992,2729.2,3.06,0.0,0.0\n"
                       "0.1489,2859.3,3.06,0.0,0.0\n0.1985,3018.7,3.06,0.0,0.0\n0.2481,3045.0,3.06,0.0,0.0\n"
                       "0.2977,3004.8,3.06,0.01,0.01\n0.3473,3122.8,3.06,0.04,0.02\n0.3969,3227.9,3.06,0.08,0.04\n",
                       encoding="utf-8")
    result = read_table_file(example, sim_config())
    assert result.max_rpm == pytest.approx(3227.9)
    assert len(result.t) == 9


def test_fichier_incorrect_refuse(tmp_path):
    bad = tmp_path / "bad.csv"
    bad.write_text("a,b,c\n1,2,3\n", encoding="utf-8")
    with pytest.raises(ValueError):
        read_table_file(bad, sim_config())


def test_excel_aller_retour(tmp_path, tir):
    b, r, result = tir
    path = export_xlsx(tmp_path / "t.xlsx", make_run(b, r), result, sim_config())
    relu = read_table_file(path, sim_config())
    assert len(relu.t) == 400
    assert relu.max_rpm == pytest.approx(result.max_rpm, abs=1)


def test_bibliotheque_aller_retour_sans_ecrasement(tmp_path, tir):
    b, r, result = tir
    cfg = sim_config(smoothing_s=0.7)
    first = make_run(b, r)
    second = make_run(b, r)
    path1 = save_to_library(first, result, cfg, tmp_path)
    path2 = save_to_library(second, result, cfg, tmp_path)
    assert path1 != path2, "deux tirs dans la même minute ne doivent pas s'écraser"
    assert path2.stem.endswith("_2")

    loaded = load_run(path1)
    assert loaded.simulated and loaded.notes == "Pot d'origine"
    assert loaded.config["smoothing_s"] == 0.7
    assert len(loaded.t_b_us) == len(b)
    again = loaded.analyse()
    assert again.peak_power == pytest.approx(result.peak_power, rel=0.05)

    (tmp_path / "abime.json").write_text("{pas du json", encoding="utf-8")
    assert len(list_library(tmp_path)) == 2


def test_zone_manuelle_conservee(tmp_path, tir):
    b, r, _ = tir
    cfg = sim_config()
    result = analyse_run(b, r, cfg)
    change_zone(result, (4.0, 6.0), cfg)
    run = make_run(b, r)
    path = save_to_library(run, result, cfg, tmp_path)
    assert load_run(path).analyse().zone == (4.0, 6.0)


def test_rapport_pdf_et_images(tmp_path, tir):
    b, r, result = tir
    pdf = export_pdf(tmp_path / "r.pdf", make_run(b, r), result, sim_config())
    assert pdf.stat().st_size > 5000
    assert pdf.read_bytes().startswith(b"%PDF")
    images = export_images(tmp_path / "img", result, "Essai")
    assert len(images) == 2 and all(p.stat().st_size > 5000 for p in images)
