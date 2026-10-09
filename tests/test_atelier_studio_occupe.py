"""scripts/atelier/studio_occupe.py : la vérification avant départ de la file, sans docker (lecture injectée)."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def so():
    spec = importlib.util.spec_from_file_location("studio_occupe", RACINE / "scripts" / "atelier" / "studio_occupe.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    REEL["mesurer_charge"] = module.mesurer_charge
    return module


REEL = {}
CALME = (3.0, "")


@pytest.fixture(autouse=True)
def _machine_calme(so, monkeypatch):
    """Les essais du Studio ne mesurent pas la vraie machine (partagée, souvent chargée) : charge calme injectée."""
    monkeypatch.setattr(so, "mesurer_charge", lambda: CALME)


def _etat(genre="film", ident="f1", statut="en cours", etape="clips", age_s=60, etape_a_valider=""):
    return {"type": genre, "id": ident, "statut": statut, "etape": etape, "etape_a_valider": etape_a_valider,
            "age_s": age_s}


def test_film_en_cours_occupe(so, capsys):
    assert so.main(lambda: [_etat(ident="eb1712859bf8"), _etat(ident="vieux", statut="fini")]) == so.OCCUPE == 3
    assert capsys.readouterr().out.strip() == "occupé : film eb1712859bf8 etape clips"


def test_tour_en_cours_occupe(so, capsys):
    assert so.main(lambda: [_etat("tour", "a0818aac", etape="troncons")]) == 3
    assert "tour a0818aac etape troncons" in capsys.readouterr().out


def test_rien_en_cours_libre(so, capsys):
    assert so.main(lambda: [_etat(statut="fini"), _etat("tour", statut="arrete")]) == 0
    assert capsys.readouterr().out.strip() == "libre"
    assert so.main(lambda: []) == 0


def test_a_attente_du_proprietaire_ne_bloque_pas(so, capsys):
    # ce qu'écrit tour360.Tour.derouler sur une Attente : plan_a_valider, ou etape_a_valider + le nom de l'étape
    attentes = [_etat("tour", "t1", statut="plan_a_valider"),
                _etat("tour", "t2", statut="etape_a_valider", etape_a_valider="panorama")]
    assert so.main(lambda: attentes) == 0
    assert capsys.readouterr().out.strip() == "libre"
    # par prudence : "en cours" mais une étape à valider notée = la main au propriétaire
    assert so.main(lambda: [_etat("tour", "t3", etape_a_valider="cartes")]) == 0
    # le code du Studio écrit bien ces deux noms
    sys.path.insert(0, str(RACINE / "sandbox-manager"))
    import tour360
    assert set(so.ATTENTES) == {tour360.A_VALIDER, tour360.ETAPE_A_VALIDER}


def test_b_orphelin_signale_sans_bloquer(so, capsys):
    vieux = so.ORPHELIN_S + 1
    assert so.main(lambda: [_etat(ident="mort", age_s=vieux)]) == 0
    assert capsys.readouterr().out.strip() == "libre ; orphelin ? film mort (3 h sans écriture)"
    # un orphelin n'efface pas un vrai travail en cours, et reste dit
    assert so.main(lambda: [_etat(ident="mort", age_s=vieux), _etat("tour", "vif")]) == 3
    ligne = capsys.readouterr().out
    assert "tour vif" in ligne and "orphelin ? film mort" in ligne


def test_c_studio_injoignable_dit_tel_quel(so, capsys):
    def panne():
        raise RuntimeError("Error response from daemon: No such container")
    assert so.main(panne) == 0
    sortie = capsys.readouterr().out
    assert sortie.startswith("Studio injoignable : rien ne tourne là-bas") and "No such container" in sortie


def test_c_docker_absent_ou_muet(so, monkeypatch):
    def absent(*a, **k):
        raise FileNotFoundError("docker")
    monkeypatch.setattr(so.subprocess, "run", absent)
    with pytest.raises(RuntimeError):
        so.lire_docker()

    def muet(*a, **k):
        raise subprocess.TimeoutExpired("docker", so.DELAI_S)
    monkeypatch.setattr(so.subprocess, "run", muet)
    with pytest.raises(RuntimeError):
        so.lire_docker()

    monkeypatch.setattr(so.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "pas de conteneur"))
    with pytest.raises(RuntimeError, match="pas de conteneur"):
        so.lire_docker()


def test_la_lecture_dans_le_conteneur(so, tmp_path, monkeypatch):
    """Le script envoyé au conteneur, exécuté ici sur une fausse arborescence /config."""
    films = tmp_path / "h3-films-auto"
    films.mkdir()
    (films / "f1.json").write_text(json.dumps({"id": "f1", "statut": "en cours", "etape": "maitre"}), "utf-8")
    (films / "f1.tmp").write_text("{pas fini", "utf-8")                # l'écriture provisoire de Film.ecrire
    (films / "casse.json").write_text("{", "utf-8")
    tour = tmp_path / "h3-fiches" / "18ad8a9383f2" / "tour360" / ("a" * 32)
    tour.mkdir(parents=True)
    (tour / "tour.json").write_text(json.dumps({"id": "a" * 32, "statut": "etape_a_valider",
                                                "etape_a_valider": "plan"}), "utf-8")
    r = subprocess.run([sys.executable, "-"], input=so._LECTURE, capture_output=True, text=True,
                       env={"FREE_AI_CONFIG_DIR": str(tmp_path), "SYSTEMROOT": "C:\\Windows"})
    assert r.returncode == 0, r.stderr
    etats = json.loads(r.stdout)
    assert [(e["type"], e["id"], e["statut"]) for e in etats] == [("film", "f1", "en cours"),
                                                                    ("tour", "a" * 32, "etape_a_valider")]
    assert etats[1]["etape_a_valider"] == "plan" and all(0 <= e["age_s"] < 60 for e in etats)
    assert so.bilan(etats) == (3, "occupé : film f1 etape maitre")
    # et par lire_docker, docker remplacé par ce même interpréteur
    vrai, vus = subprocess.run, []

    def faux_docker(cmd, **k):
        vus.append(cmd)
        return vrai([sys.executable, "-"], **dict(k, env={"FREE_AI_CONFIG_DIR": str(tmp_path),
                                                          "SYSTEMROOT": "C:\\Windows"}))
    monkeypatch.setattr(so.subprocess, "run", faux_docker)
    assert [e["id"] for e in so.lire_docker()] == ["f1", "a" * 32]
    assert vus == [["docker", "exec", "-i", so.CONTENEUR, "python", "-"]]


# --- charge de la machine (09/10, décision 1) : jamais un vrai brûleur de CPU, une charge injectée ou un faux psutil


def _lire_interdit():
    raise AssertionError("machine chargée : le Studio n'a pas à être interrogé")


def test_charge_haute_attend_avec_la_raison(so, capsys):
    assert so.main(_lire_interdit, charge=lambda: (72.5, "com.docker.backend.exe (9.0 cœurs)")) == so.OCCUPE
    ligne = capsys.readouterr().out.strip()
    assert ligne.startswith("occupé : machine chargée, CPU 72 % en moyenne sur 20 s (seuil 25 %")
    assert ligne.endswith("en tête com.docker.backend.exe (9.0 cœurs)")
    assert "\n" not in ligne                            # une ligne : la file la recopie telle quelle


def test_charge_calme_laisse_partir(so, capsys):
    assert so.main(lambda: [], charge=lambda: (so.SEUIL_PCT - 0.1, "")) == so.LIBRE
    assert capsys.readouterr().out.strip() == "libre"
    # au seuil exactement : libre ; au-dessus : occupé
    assert so.main(lambda: [], charge=lambda: (so.SEUIL_PCT, "")) == so.LIBRE
    assert so.main(_lire_interdit, charge=lambda: (so.SEUIL_PCT + 0.1, "x")) == so.OCCUPE


def test_charge_illisible_ferme_par_defaut(so, capsys):
    def compteur_absent():
        raise RuntimeError("compteur indisponible")
    assert so.main(_lire_interdit, charge=compteur_absent) == so.OCCUPE
    assert capsys.readouterr().out.strip() == "occupé : charge de la machine illisible, on attend (compteur indisponible)"
    # une panne d'une autre sorte (valeur absurde) aussi : jamais rc 1, que la file laisserait partir
    assert so.main(_lire_interdit, charge=lambda: None) == so.OCCUPE
    assert "illisible" in capsys.readouterr().out


class _Proc:
    class _T:
        def __init__(self, c):
            self.user, self.system = c, 0.0

    def __init__(self, pid, nom, cpus):
        self.pid, self.info, self._cpus = pid, {"name": nom}, list(cpus)

    def cpu_times(self):
        return self._T(self._cpus.pop(0))


class _FauxPsutil:
    Error = Exception

    def __init__(self, pct, procs=()):
        self.pct, self.procs, self.appels = pct, procs, 0

    def cpu_percent(self, interval=None):
        self.appels += 1
        if isinstance(self.pct, Exception):
            raise self.pct
        return self.pct

    def process_iter(self, attrs):
        return list(self.procs)


def test_mesurer_charge_faux_psutil(so, monkeypatch):
    dormi = []
    monkeypatch.setattr(so.time, "sleep", dormi.append)
    monkeypatch.setattr(so.time, "time", iter([0.0, 3.0]).__next__)
    procs = [_Proc(0, "System Idle Process", [0, 30]), _Proc(4, "com.docker.backend.exe", [100, 127]),
             _Proc(8, "MsMpEng.exe", [10, 19])]
    faux = _FauxPsutil(74.8, procs)
    monkeypatch.setitem(sys.modules, "psutil", faux)
    pct, tete = REEL["mesurer_charge"]()
    assert (pct, tete) == (74.8, "com.docker.backend.exe (9.0 cœurs)")      # l'inactivité (pid 0) n'est pas en tête
    assert dormi == [so.FENETRE_S, so.TETE_S] and faux.appels == 2       # amorce + fin de fenêtre : une moyenne
    # calme : ni fenêtre courte ni balayage des processus
    dormi.clear()
    monkeypatch.setitem(sys.modules, "psutil", _FauxPsutil(4.0, procs))
    assert REEL["mesurer_charge"]() == (4.0, "") and dormi == [so.FENETRE_S]


def test_mesurer_charge_en_panne(so, monkeypatch):
    monkeypatch.setattr(so.time, "sleep", lambda s: None)
    monkeypatch.setitem(sys.modules, "psutil", _FauxPsutil(OSError("compteur indisponible")))
    with pytest.raises(RuntimeError, match="OSError: compteur indisponible"):
        REEL["mesurer_charge"]()
    monkeypatch.setitem(sys.modules, "psutil", None)                     # psutil absent : ImportError
    with pytest.raises(RuntimeError, match="ModuleNotFoundError|ImportError"):
        REEL["mesurer_charge"]()
    # par main, sans injection : la mesure par défaut en panne retient le travail
    monkeypatch.setattr(so, "mesurer_charge", REEL["mesurer_charge"])
    assert so.main(_lire_interdit) == so.OCCUPE
