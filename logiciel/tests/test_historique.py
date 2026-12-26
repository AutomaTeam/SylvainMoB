"""Compatibilité avec l'ancien programme du banc (dossier historique)."""
from pathlib import Path

import numpy as np
import pytest

from banc.config import Config
from banc.storage import read_table_file

DONNEES = Path(__file__).resolve().parent / "donnees"


def test_relit_un_fichier_produit_par_progr_v11():
    """Ce fichier a été écrit par le vrai code de Progr_V11.py, à partir d'un tir simulé."""
    result = read_table_file(DONNEES / "tir_format_V11_simule.csv", Config())
    assert len(result.t) == 300  # V11 calcule sur 300 points, le PDF en demande 400
    assert not result.has_raw
    assert 8000 < result.max_rpm < 11000
    assert result.peak_power == pytest.approx(2.2, rel=0.1)
    assert np.all(np.diff(result.t) > 0)


def test_valeurs_par_defaut_coherentes():
    """Le diamètre vient de V11 ; l'inertie par défaut est celle de la géométrie par défaut."""
    cfg = Config()
    assert cfg.roller_diameter_mm == 125.0
    assert cfg.roller_inertia == pytest.approx(cfg.computed_inertia()[0], rel=0.01)
    assert not cfg.roller_confirmed


def test_l_inertie_de_v11_est_physiquement_douteuse():
    """J = 4,0 kg·m² sur un rouleau de 125 mm demanderait un cylindre d'acier plein de plus de 20 m."""
    cfg = Config(roller_diameter_mm=125.0, roller_inertia=0.0, shaft_diameter_mm=0.0, shaft_length_mm=0.0,
                 roller_length_mm=1000.0)
    per_meter = cfg.computed_inertia()[0]
    assert 4.0 / per_meter > 20.0
