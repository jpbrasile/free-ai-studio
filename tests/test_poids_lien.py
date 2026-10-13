"""Les poids derrière un lien de dossier (12/10/2026).

Pour libérer C:, `poids/diffusion_models` est devenu une jonction vers D:, que la machine H3 voit comme un lien de
dossier. `rglob` ne le suivait pas : /health rendait la liste sans fl2va, et le Studio répondait 409 « il manque …
fl2va » avec le fichier lisible (film 3b3ecd8b).
"""

from __future__ import annotations

import os

import pytest

from conftest import charger


@pytest.fixture
def poids(tmp_path, monkeypatch):
    monkeypatch.setenv("SANDBOX_WORKER_KEY", "cle-worker-de-test")
    module = charger("sandbox-worker")
    dossier, ailleurs = tmp_path / "poids", tmp_path / "d" / "diffusion_models"
    (dossier / "vae").mkdir(parents=True)
    ailleurs.mkdir(parents=True)
    (dossier / "vae" / "video.safetensors").write_bytes(b"v" * 7)
    (ailleurs / "fl2va.safetensors").write_bytes(b"f" * 11)
    try:
        os.symlink(ailleurs, dossier / "diffusion_models", target_is_directory=True)
    except OSError as exc:   # Windows sans le droit de créer un lien
        pytest.skip("lien de dossier impossible ici : %s" % exc)
    monkeypatch.setattr(module, "POIDS", str(dossier))
    return module


def test_les_poids_derriere_un_lien_de_dossier_sont_listes(poids):
    assert poids.fichiers_presents() == {"vae/video.safetensors": 7, "diffusion_models/fl2va.safetensors": 11}


def test_les_poids_derriere_un_lien_de_dossier_comptent_dans_le_total(poids, monkeypatch):
    monkeypatch.setattr(poids, "POIDS_OCTETS", 18)
    assert poids.poids_complets() is True
