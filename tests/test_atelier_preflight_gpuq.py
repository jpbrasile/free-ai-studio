"""scripts/atelier/preflight_gpuq.py : le preflight des seuls tests GPU (charge de la machine, puis le Studio).

Jamais un vrai brûleur de CPU ni la vraie machine (partagée, souvent chargée) : une charge injectée ou un faux psutil
sur une fausse horloge."""
import importlib.util
import sys
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[1]
ATELIER = RACINE / "scripts" / "atelier"


def _charger(nom):
    spec = importlib.util.spec_from_file_location(nom, ATELIER / (nom + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def pg():
    return _charger("preflight_gpuq")


@pytest.fixture(scope="module")
def so():
    return _charger("studio_occupe")


CALME = (3.0, "")


def _cpu(pg, pct=CALME[0]):
    """La fin de ligne d'un départ : la charge qui l'a laissé partir (la file la garde dans l'état du travail)."""
    return " ; CPU %.0f %% sur %.0f s (seuil %.0f %%)" % (pct, pg.FENETRE_S, pg.SEUIL_PCT)


def _etat(genre="film", ident="f1", statut="en cours", etape="clips", age_s=60, etape_a_valider=""):
    return {"type": genre, "id": ident, "statut": statut, "etape": etape, "etape_a_valider": etape_a_valider,
            "age_s": age_s}


def _lire_interdit():
    raise AssertionError("machine chargée : le Studio n'a pas à être interrogé")


# --- portée : studio_occupe garde son sens, la porte de charge n'est que dans preflight_gpuq


def test_studio_occupe_ne_mesure_pas_la_charge(so):
    assert not hasattr(so, "mesurer_charge") and not hasattr(so, "SEUIL_PCT")
    with pytest.raises(TypeError):
        so.main(lambda: [], charge=lambda: (99.0, "x"))           # pas de porte de charge à lui passer


def test_machine_calme_meme_verdict_que_studio_occupe(pg, so, capsys):
    """Calme, le verdict du Studio est celui de studio_occupe.main, mot pour mot, suivi de la charge du départ."""
    vieux = so.ORPHELIN_S + 1

    def injoignable():
        raise RuntimeError("Error response from daemon: No such container")
    cas = [lambda: [_etat(ident="eb1712859bf8"), _etat(ident="vieux", statut="fini")],
           lambda: [_etat("tour", "a0818aac", etape="troncons")],
           lambda: [],
           lambda: [_etat("tour", "t1", statut="plan_a_valider"),
                    _etat("tour", "t2", statut="etape_a_valider", etape_a_valider="panorama")],
           lambda: [_etat(ident="mort", age_s=vieux)],
           lambda: [_etat(ident="mort", age_s=vieux), _etat("tour", "vif")],
           injoignable]
    for lire in cas:
        rc_so = so.main(lire)
        ligne_so = capsys.readouterr().out.strip()
        assert pg.main(lire, charge=lambda: CALME) == rc_so
        assert capsys.readouterr().out.strip() == ligne_so + _cpu(pg)


# --- la porte de charge


def test_charge_haute_attend_avec_la_raison(pg, capsys):
    assert pg.main(_lire_interdit, charge=lambda: (72.5, "com.docker.backend.exe (9.0 cœurs)")) == pg.OCCUPE == 3
    ligne = capsys.readouterr().out.strip()
    assert ligne.startswith("occupé : machine chargée, CPU 72 % en moyenne sur 20 s (seuil 25 %")
    assert ligne.endswith("en tête com.docker.backend.exe (9.0 cœurs)")
    assert "\n" not in ligne                            # une ligne : la file la recopie telle quelle


def test_charge_calme_laisse_partir(pg, capsys):
    assert pg.main(lambda: [], charge=lambda: (pg.SEUIL_PCT - 1, "")) == pg.LIBRE
    assert capsys.readouterr().out.strip() == "libre" + _cpu(pg, pg.SEUIL_PCT - 1)   # la charge du départ est dite
    # au seuil exactement : libre ; au-dessus : occupé
    assert pg.main(lambda: [], charge=lambda: (pg.SEUIL_PCT, "")) == pg.LIBRE
    assert pg.main(_lire_interdit, charge=lambda: (pg.SEUIL_PCT + 0.1, "x")) == pg.OCCUPE


def test_charge_illisible_ferme_par_defaut(pg, capsys):
    def compteur_absent():
        raise RuntimeError("compteur indisponible")
    assert pg.main(_lire_interdit, charge=compteur_absent) == pg.OCCUPE
    assert capsys.readouterr().out.strip() == "occupé : charge de la machine illisible, on attend (compteur indisponible)"
    # une panne d'une autre sorte (valeur absurde) aussi : jamais rc 1, que la file laisserait partir
    assert pg.main(_lire_interdit, charge=lambda: None) == pg.OCCUPE
    assert "illisible" in capsys.readouterr().out
    # revue LOW 1 : NaN et négatif ne passent pas pour du calme (nan > seuil est faux)
    for absurde in (float("nan"), -1.0, 101.0, float("inf")):
        assert pg.main(_lire_interdit, charge=lambda: (absurde, "")) == pg.OCCUPE
        assert "illisible" in capsys.readouterr().out


class _Horloge:
    """Fausse horloge : time.monotonic et time.sleep du module, rien n'attend vraiment."""

    def __init__(self):
        self.t, self.dormi = 1000.0, []

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.dormi.append(s)
        self.t += s


class _Proc:
    class _T:
        def __init__(self, c):
            self.user, self.system = c, 0.0

    def __init__(self, horloge, pid, nom, cpus, cout=0.5):
        self.h, self.pid, self.nom, self._cpus, self.cout = horloge, pid, nom, list(cpus), cout

    def cpu_times(self):
        self.h.t += self.cout                               # un relevé coûte du temps, comme le vrai (~4 ms)
        return self._T(self._cpus.pop(0) if len(self._cpus) > 1 else self._cpus[0])

    def name(self):
        return self.nom


class _FauxPsutil:
    Error = Exception

    def __init__(self, horloge, pct, procs=(), lent=0.0):
        self.h, self.pct, self.procs, self.lent = horloge, pct, list(procs), lent
        self.appels, self.balayages, self.noms = 0, 0, []

    def cpu_percent(self, interval=None):
        self.appels += 1
        if self.appels == 2:
            self.h.t += self.lent                           # un compteur qui traîne (LOW 7 : la mesure trop lente)
        if isinstance(self.pct, Exception):
            raise self.pct
        return self.pct

    def process_iter(self, *attrs):
        assert not attrs                                    # MEDIUM 1 : temps CPU seuls, aucun nom dans les relevés
        self.balayages += 1
        return iter(self.procs)

    def Process(self, pid):
        self.noms.append(pid)
        return next(p for p in self.procs if p.pid == pid)


def _machine(monkeypatch, pg, pct, cout=0.5, n_autres=0, lent=0.0):
    h = _Horloge()
    procs = [_Proc(h, 0, "System Idle Process", [0, 400], cout), _Proc(h, 4, "com.docker.backend.exe", [100, 280], cout),
             _Proc(h, 8, "MsMpEng.exe", [10, 50], cout)]
    procs += [_Proc(h, 100 + i, "p%d" % i, [0, 0], cout) for i in range(n_autres)]
    faux = _FauxPsutil(h, pct, procs, lent)
    monkeypatch.setattr(pg, "time", h)
    monkeypatch.setitem(sys.modules, "psutil", faux)
    return h, faux


def test_mesurer_charge_chargee_un_seul_nom(pg, monkeypatch):
    h, faux = _machine(monkeypatch, pg, 74.8)
    pct, tete = pg.mesurer_charge()
    # 2 relevés de 0,5 s (le pid 0 est sauté avant) pris DANS la fenêtre : la pause la complète à 20 s ; milieu à
    # milieu = 20 s ; 180 s CPU
    assert (pct, tete) == (74.8, "com.docker.backend.exe (9.0 cœurs)")      # l'inactivité (pid 0) n'est pas en tête
    assert h.dormi == [pg.FENETRE_S - 1.0] and faux.appels == 2           # amorce + fin de fenêtre : une moyenne
    assert faux.balayages == 2 and faux.noms == [4]                       # un nom, celui de la tête, rien d'autre
    assert h.t - 1000.0 == pg.FENETRE_S + 1.0                             # chargé : fenêtre + un relevé


def test_mesurer_charge_calme_coute_la_fenetre(pg, monkeypatch):
    h, faux = _machine(monkeypatch, pg, 4.0)
    assert pg.mesurer_charge() == (4.0, "")
    assert faux.balayages == 1 and faux.noms == [] and h.t - 1000.0 == pg.FENETRE_S   # calme : 20 s, pas plus


def test_mesurer_charge_duree_bornee(pg, monkeypatch):
    """MEDIUM 1 : 1000 processus à 0,1 s le relevé (100 s par balayage) ; la mesure reste bornée."""
    h, faux = _machine(monkeypatch, pg, 74.8, cout=0.1, n_autres=1000)
    pct, tete = pg.mesurer_charge()
    assert pct == 74.8 and tete                                           # relevés coupés, la charge est dite
    assert h.t - 1000.0 <= pg.FENETRE_S + pg.BALAYAGE_MAX_S + 0.2 <= pg.MESURE_MAX_S
    h, faux = _machine(monkeypatch, pg, 4.0, cout=0.1, n_autres=1000)
    assert pg.mesurer_charge() == (4.0, "") and h.t - 1000.0 <= pg.FENETRE_S + 0.2


def test_mesurer_charge_trop_lente_attend(pg, monkeypatch, capsys):
    """LOW 7 : une mesure qui dépasse MESURE_MAX_S dit illisible, et main attend (jamais le délai de la file)."""
    _machine(monkeypatch, pg, 4.0, lent=pg.MESURE_MAX_S)
    with pytest.raises(RuntimeError, match="trop lente"):
        pg.mesurer_charge()
    _machine(monkeypatch, pg, 4.0, lent=pg.MESURE_MAX_S)
    assert pg.main(_lire_interdit) == pg.OCCUPE
    sortie = capsys.readouterr().out
    assert "illisible" in sortie and "trop lente" in sortie


def test_mesurer_charge_valeur_absurde(pg, monkeypatch):
    for absurde in (float("nan"), -0.5):
        _machine(monkeypatch, pg, absurde)
        with pytest.raises(RuntimeError, match="valeur absurde"):
            pg.mesurer_charge()


def test_main_par_le_vrai_chemin_psutil(pg, monkeypatch, capsys):
    """LOW 8 : main sans injection, mesurer_charge réel, psutil remplacé."""
    _machine(monkeypatch, pg, 74.8)
    assert pg.main(_lire_interdit) == pg.OCCUPE
    assert capsys.readouterr().out.strip().endswith("en tête com.docker.backend.exe (9.0 cœurs)")
    _machine(monkeypatch, pg, 4.0)
    assert pg.main(lambda: []) == pg.LIBRE
    assert capsys.readouterr().out.strip() == "libre" + _cpu(pg, 4.0)


def test_mesurer_charge_en_panne(pg, monkeypatch):
    _machine(monkeypatch, pg, OSError("compteur indisponible"))
    with pytest.raises(RuntimeError, match="OSError: compteur indisponible"):
        pg.mesurer_charge()
    monkeypatch.setitem(sys.modules, "psutil", None)                     # psutil absent : ImportError
    with pytest.raises(RuntimeError, match="ModuleNotFoundError|ImportError"):
        pg.mesurer_charge()
    # par main, sans injection : la mesure par défaut en panne retient le travail
    assert pg.main(_lire_interdit) == pg.OCCUPE
