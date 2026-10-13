"""La sonde de la carte cote hote (scripts/sonde-carte.ps1), executee pour de vrai avec -UneFois.

Cas reel du 13/10 a 11:52 : le julia.exe de v72-c2-not-graded, travail de la file h3r qui ne declare que `julia`,
etait compte locataire ; le clip du plan 1 (film 29a18653) attendait une carte a 0 Mio. Un processus surveille qui
descend d'un executant de la file dont le travail ne declare pas `gpu`, et que nvidia-smi ne liste pas parmi les
calculs, va dans `ignores` ; hors file, liste par nvidia-smi ou travail illisible : locataire, le cote prudent.
Ici, le processus surveille est un python.exe enfant de ce processus de test, qui joue l'executant.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="la sonde Windows")


def _releve(tmp_path, travail: dict | None, calcul_enfant: bool) -> tuple[dict, int]:
    file = tmp_path / "encours"
    file.mkdir()
    if travail is not None:
        (file / "t.json").write_text(json.dumps({**travail, "pid_executant": os.getpid()}, indent=1),
                                     encoding="utf-8")
    (file / "casse.json").write_text("{pas du json", encoding="utf-8")
    enfant = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        # Un faux nvidia-smi, devant le vrai dans le PATH : il liste l'enfant parmi les calculs, ou personne.
        faux = tmp_path / "bin"
        faux.mkdir()
        (faux / "nvidia-smi.cmd").write_text("@echo off\r\n" + ("echo %d\r\n" % enfant.pid if calcul_enfant else ""),
                                             encoding="ascii")
        env = {**os.environ, "PATH": str(faux) + os.pathsep + os.environ.get("PATH", "")}
        sortie = tmp_path / "releve.json"
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                            str(RACINE / "scripts" / "sonde-carte.ps1"), "-UneFois", "-Noms",
                            Path(sys.executable).name, "-DossierFile", str(file), "-Sortie", str(sortie)],
                           capture_output=True, text=True, timeout=180, env=env)
        assert r.returncode == 0, r.stdout + r.stderr
        return json.loads(sortie.read_text(encoding="utf-8-sig")), enfant.pid
    finally:
        enfant.kill()
        enfant.wait()


def test_un_descendant_d_un_travail_sans_gpu_est_ignore_pas_locataire(tmp_path):
    releve, pid = _releve(tmp_path, {"id": "v72-c2-not-graded", "ressources": ["julia"]}, calcul_enfant=False)
    assert {"nom": Path(sys.executable).name, "pid": pid, "travail": "v72-c2-not-graded"} in releve["ignores"]
    assert pid not in [loc["pid"] for loc in releve["locataires"]]
    # Ce processus-ci (l'executant) ne descend pas de lui-meme : il reste locataire.
    assert os.getpid() in [loc["pid"] for loc in releve["locataires"]]
    assert [i["pid"] for i in releve["ignores"]] == [pid]


@pytest.mark.parametrize("travail, calcul", [
    ({"id": "t", "ressources": ["gpu", "julia"]}, False),  # le travail declare la carte
    ({"id": "t", "ressources": ["julia"]}, True),          # nvidia-smi le voit calculer
    ({"id": "t"}, False),                                  # travail sans ressources : illisible
    (None, False),                                         # hors file
])
def test_un_descendant_qui_peut_tenir_la_carte_reste_locataire(tmp_path, travail, calcul):
    releve, pid = _releve(tmp_path, travail, calcul_enfant=calcul)
    assert pid in [loc["pid"] for loc in releve["locataires"]]
    assert releve["ignores"] == []
