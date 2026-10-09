"""Le contrat d'une étape (sandbox-manager/flux.py), avec des fonctions et des juges factices."""
import sys
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def f():
    sys.path.insert(0, str(RACINE / "sandbox-manager"))
    try:
        import flux
        import tour360  # noqa: F401  flux l'importe à l'usage : le charger tant que le chemin est posé
        return flux
    finally:
        sys.path.remove(str(RACINE / "sandbox-manager"))


class Journal(list):
    def __call__(self, quoi, **champs):
        self.append(dict(champs, quoi=quoi))

    def quoi(self):
        return [e["quoi"] for e in self]


def _etape(f, juge=None, appels=None, **kw):
    appels = appels if appels is not None else []

    def fonction(entrees):
        appels.append(entrees["essai"])
        return {"gros_plan.png": b"png-%d" % entrees["essai"], "rapport": {"essai": entrees["essai"]}}
    return f.Etape("gros_plan", ("source", "texte"), ("gros_plan.png", "rapport"), fonction, juge=juge, **kw)


def _entrees(tmp_path, octets=b"pano"):
    source = tmp_path / "source.png"
    source.write_bytes(octets)
    return {"source": source, "texte": "a close-up"}


def test_accepte_ecrit_les_sorties(f, tmp_path):
    noter = Journal()
    sorties = f.executer(_etape(f), _entrees(tmp_path), tmp_path / "d", noter)
    assert sorties["gros_plan.png"].read_bytes() == b"png-1" and sorties["rapport"] == {"essai": 1}
    assert noter.quoi() == ["essai"] and noter[0]["verdict"] == "ok"


def test_saute_si_la_cle_n_a_pas_change(f, tmp_path):
    appels, entrees = [], _entrees(tmp_path)
    f.executer(_etape(f, appels=appels), entrees, tmp_path / "d", Journal())
    noter = Journal()
    sorties = f.executer(_etape(f, appels=appels), entrees, tmp_path / "d", noter)
    assert appels == [1] and noter.quoi() == ["saute"]
    assert sorties["gros_plan.png"].read_bytes() == b"png-1" and sorties["rapport"] == {"essai": 1}


def test_sans_saut_rejoue_meme_cle_et_reecrit_sa_fiche(f, tmp_path):
    """W4 (le tour) : un seul saut, celui de tour.json ; `sauter=False` rejoue un résultat de même clé, et l'écrit
    encore (sorties et fiche), si bien qu'un appel suivant avec le saut le trouve."""
    appels, entrees, d = [], _entrees(tmp_path), tmp_path / "d"
    f.executer(_etape(f, appels=appels), entrees, d, Journal(), sauter=False)
    noter = Journal()
    sorties = f.executer(_etape(f, appels=appels), entrees, d, noter, sauter=False)
    assert appels == [1, 1] and noter.quoi() == ["essai"]
    assert sorties["gros_plan.png"].read_bytes() == b"png-1" and (d / "gros_plan.etape.json").is_file()
    noter = Journal()
    f.executer(_etape(f, appels=appels), entrees, d, noter)
    assert appels == [1, 1] and noter.quoi() == ["saute"]


def test_rejoue_si_une_entree_change(f, tmp_path):
    appels = []
    f.executer(_etape(f, appels=appels), _entrees(tmp_path), tmp_path / "d", Journal())
    noter = Journal()
    f.executer(_etape(f, appels=appels), _entrees(tmp_path, b"autre pano"), tmp_path / "d", noter)
    assert appels == [1, 1] and noter.quoi() == ["essai"]
    # un réglage ou une version change aussi la clé
    f.executer(_etape(f, appels=appels, version=2), _entrees(tmp_path, b"autre pano"), tmp_path / "d", Journal())
    assert appels == [1, 1, 1]


def test_rejoue_si_une_sortie_a_disparu(f, tmp_path):
    appels, entrees = [], _entrees(tmp_path)
    f.executer(_etape(f, appels=appels), entrees, tmp_path / "d", Journal())
    (tmp_path / "d" / "gros_plan.png").unlink()
    f.executer(_etape(f, appels=appels), entrees, tmp_path / "d", Journal())
    assert appels == [1, 1]


def test_le_juge_refuse_puis_accepte(f, tmp_path):
    noter = Journal()
    juge = lambda s: None if s["rapport"]["essai"] == 2 else "Ce n'est pas un gros plan."  # noqa: E731
    sorties = f.executer(_etape(f, juge=juge), _entrees(tmp_path), tmp_path / "d", noter)
    assert sorties["gros_plan.png"].read_bytes() == b"png-2"
    assert [(e["essai"], e["verdict"]) for e in noter] == [(1, "refus"), (2, "ok")]


def test_arret_sans_progres(f, tmp_path):
    appels, noter = [], Journal()
    juge = lambda s: "Un double de la personne apparaît, image %d." % s["rapport"]["essai"]  # noqa: E731
    with pytest.raises(f.Arret):
        f.executer(_etape(f, juge=juge, appels=appels, essais=5), _entrees(tmp_path), tmp_path / "d", noter)
    # même famille (doublon) deux fois de suite : le 3e essai n'est pas payé
    assert appels == [1, 2] and noter.quoi() == ["essai", "essai", "sans_progres"]
    assert not (tmp_path / "d" / ("gros_plan" + f.SUFFIXE)).exists()


def test_refus_differents_vont_jusqu_au_bout(f, tmp_path):
    appels = []
    raisons = {1: "Un double de la personne.", 2: "La personne se téléporte.", 3: "Halo : l'image s'éclaircit."}
    with pytest.raises(f.Arret, match="éclaircit"):
        f.executer(_etape(f, juge=lambda s: raisons[s["rapport"]["essai"]], appels=appels), _entrees(tmp_path),
                   tmp_path / "d", Journal())
    assert appels == [1, 2, 3]


def test_une_erreur_de_la_fonction_est_un_refus(f, tmp_path):
    noter = Journal()

    def fonction(entrees):
        if entrees["essai"] == 1:
            raise ValueError("Qwen n'a rendu aucun gros plan.")
        return {"gros_plan.png": b"png", "rapport": {}}
    etape = f.Etape("gros_plan", ("source", "texte"), ("gros_plan.png", "rapport"), fonction)
    f.executer(etape, _entrees(tmp_path), tmp_path / "d", noter)
    assert [e["verdict"] for e in noter] == ["refus", "ok"]


def _etape_erreurs(f, suite, appels):
    """Une étape dont l'essai n lève ValueError(texte) si suite[n] commence par « ! », sinon est refusée par le
    juge avec suite[n] comme raison."""
    def fonction(entrees):
        n = entrees["essai"]
        appels.append(n)
        if suite[n].startswith("!"):
            raise ValueError(suite[n][1:])
        return {"gros_plan.png": b"png", "rapport": {"essai": n}}
    return f.Etape("gros_plan", ("source", "texte"), ("gros_plan.png", "rapport"), fonction,
                   juge=lambda s: suite[s["rapport"]["essai"]], essais=len(suite))


def test_erreurs_sautees_comme_le_tour(f, tmp_path):
    """W4 (dsh3-14, 09/10) : dans le tour, une ValueError du générateur est sautée, jamais comptée comme refus
    (tour360 1532, 1633, 1673). Deux pannes identiques ne l'arrêtent pas ; par défaut, elles l'arrêtent."""
    suite = {1: "!Qwen n'a rendu aucun gros plan.", 2: "!Qwen n'a rendu aucun gros plan.",
             3: "!Qwen n'a rendu aucun gros plan."}
    appels, noter = [], Journal()
    with pytest.raises(f.Arret, match="Qwen n'a rendu aucun gros plan"):
        f.executer(_etape_erreurs(f, suite, appels), _entrees(tmp_path), tmp_path / "d", noter,
                   arret=f.arret_motif_exact, erreurs_comme_refus=False)
    assert appels == [1, 2, 3] and noter.quoi() == ["essai"] * 3
    assert [e["verdict"] for e in noter] == ["erreur"] * 3
    appels = []
    with pytest.raises(f.Arret):
        f.executer(_etape_erreurs(f, suite, appels), _entrees(tmp_path), tmp_path / "d2", Journal(),
                   arret=f.arret_motif_exact)
    assert appels == [1, 2]                                   # défaut : deux refus identiques, le 3e n'est pas payé


def test_une_erreur_sautee_ne_remet_pas_la_garde_a_zero(f, tmp_path):
    """Comme `refus` du tour : une panne entre deux refus identiques n'y entre pas ; le second refus arrête."""
    suite = {1: "pas un gros plan : le cadre est trop large", 2: "!panne", 3: "pas un gros plan : trop large",
             4: "pas un gros plan"}
    appels, noter = [], Journal()
    with pytest.raises(f.Arret, match="pas un gros plan"):
        f.executer(_etape_erreurs(f, suite, appels), _entrees(tmp_path), tmp_path / "d", noter,
                   arret=f.arret_motif_exact, erreurs_comme_refus=False, garder_refus=True)
    assert appels == [1, 2, 3] and noter.quoi() == ["essai", "essai", "essai", "sans_progres"]
    assert [e["verdict"] for e in noter if e["quoi"] == "essai"] == ["refus", "erreur", "refus"]
    # rien n'est gardé pour l'essai en panne : il n'a rien rendu
    assert sorted(p.name for p in (tmp_path / "d").glob("*_refuse_*")) == ["gros_plan_refuse_1.png",
                                                                          "gros_plan_refuse_3.png"]


def test_controle_attend_apres_un_essai_accepte(f, tmp_path):
    entrees = _entrees(tmp_path)
    with pytest.raises(f.Attente) as exc:
        f.executer(_etape(f), entrees, tmp_path / "d", Journal(), controle=True)
    assert exc.value.args == ("gros_plan",)
    # le résultat est écrit : relancé, l'étape est sautée et rend ses sorties
    noter = Journal()
    assert f.executer(_etape(f), entrees, tmp_path / "d", noter, controle=True)["rapport"] == {"essai": 1}
    assert noter.quoi() == ["saute"]


def test_attente_et_arret_sont_ceux_de_tour360(f):
    import tour360
    assert f.Attente is tour360.Attente and f.Arret is tour360.Arret


def test_noter_a_chaque_essai(f, tmp_path):
    noter = Journal()
    raisons = {1: "Un double de la personne.", 2: "La personne se téléporte.", 3: "Halo : l'image s'éclaircit."}
    with pytest.raises(f.Arret):
        f.executer(_etape(f, juge=lambda s: raisons[s["rapport"]["essai"]], essais=3), _entrees(tmp_path),
                   tmp_path / "d", noter)
    essais = [e for e in noter if e["quoi"] == "essai"]
    assert [e["essai"] for e in essais] == [1, 2, 3] and all(e["cle"] == essais[0]["cle"] for e in essais)


def test_entree_manquante_ou_sortie_manquante(f, tmp_path):
    with pytest.raises(KeyError):
        f.executer(_etape(f), {"texte": "x"}, tmp_path / "d", Journal())
    etape = f.Etape("x", ("a",), ("b",), lambda e: {})
    with pytest.raises(TypeError):
        f.executer(etape, {"a": 1}, tmp_path / "d", Journal())


# --- règle d'arrêt et images refusées (09/10) -------------------------------------------------------------------

# deux gabarits de tour360.verdict_gros_plan : la même famille `action`, deux fautes différentes
PAS_GROS_PLAN = "ce n'est pas un gros plan"
TETE_COUPEE = "la tête n'est pas entière : the top of the head is cut off"


def _juge_suite(raisons):
    return lambda s: raisons[s["rapport"]["essai"] - 1]


def test_motif_exact_ne_s_arrete_pas_sur_deux_gabarits_differents(f, tmp_path):
    # le faux arrêt prévu par la mesure : les familles arrêtent, le motif exact non
    appels = []
    juge = _juge_suite([PAS_GROS_PLAN, TETE_COUPEE, None])
    sorties = f.executer(_etape(f, juge=juge, appels=appels), _entrees(tmp_path), tmp_path / "d", Journal(),
                         arret=f.arret_motif_exact)
    assert appels == [1, 2, 3] and sorties["rapport"] == {"essai": 3}
    appels2 = []
    with pytest.raises(f.Arret):
        f.executer(_etape(f, juge=juge, appels=appels2), _entrees(tmp_path), tmp_path / "e", Journal())
    assert appels2 == [1, 2]


def test_motif_exact_s_arrete_sur_le_meme_gabarit(f, tmp_path):
    appels, noter = [], Journal()
    juge = _juge_suite([TETE_COUPEE, "la tête n'est pas entière : the chin is missing", None])
    with pytest.raises(f.Arret):
        f.executer(_etape(f, juge=juge, appels=appels), _entrees(tmp_path), tmp_path / "d", noter,
                   arret=f.arret_motif_exact)
    assert appels == [1, 2] and noter.quoi()[-1] == "sans_progres"


def test_motif_exact_garde_les_chiffres(f):
    t = [{"objet": "x", "verdict": "refus", "raison": "l'image a changé 78° de la pièce", "entree": "a"},
         {"objet": "x", "verdict": "refus", "raison": "l'image a changé 80° de la pièce", "entree": "a"}]
    assert f.arret_motif_exact(t) is None
    assert f.arret_motif_exact(t[:1] + [dict(t[1], raison=t[0]["raison"])])
    # une autre entrée ou un essai accepté entre les deux : rien
    assert f.arret_motif_exact([t[0], dict(t[0], entree="b")]) is None
    assert f.arret_motif_exact([t[0], dict(t[0], verdict="ok"), t[0]]) is None


def test_garder_refus(f, tmp_path):
    juge = _juge_suite([PAS_GROS_PLAN, TETE_COUPEE, None])
    f.executer(_etape(f, juge=juge), _entrees(tmp_path), tmp_path / "d", Journal(), arret=f.arret_motif_exact,
               garder_refus=True)
    d = tmp_path / "d"
    assert (d / "gros_plan_refuse_1.png").read_bytes() == b"png-1"
    assert (d / "gros_plan_refuse_2.png").read_bytes() == b"png-2"
    assert not (d / "gros_plan_refuse_3.png").exists() and (d / "gros_plan.png").read_bytes() == b"png-3"
    # les valeurs (le rapport) ne s'écrivent pas
    assert sorted(p.name for p in d.iterdir()) == [
        "gros_plan.etape.json", "gros_plan.png", "gros_plan_refuse_1.png", "gros_plan_refuse_2.png"]


def test_sans_garder_refus_rien_d_ecrit(f, tmp_path):
    juge = _juge_suite([PAS_GROS_PLAN, TETE_COUPEE, None])
    f.executer(_etape(f, juge=juge), _entrees(tmp_path), tmp_path / "d", Journal(), arret=f.arret_motif_exact)
    assert not list((tmp_path / "d").glob("*_refuse_*"))


# --- revue indépendante du 09/10 -----------------------------------------------------------------------------------

def test_une_sortie_reecrite_apres_la_fiche_n_est_pas_sautee(f, tmp_path):
    """Revue 1 : un arrêt brutal entre l'écriture d'une sortie et celle de la fiche laissait l'ancienne fiche
    (même clé) pointer vers un fichier neuf ou coupé. L'empreinte de chaque sortie est dans la fiche."""
    appels, entrees = [], _entrees(tmp_path)
    f.executer(_etape(f, appels=appels), entrees, tmp_path / "d", Journal())
    fiche = (tmp_path / "d" / ("gros_plan" + f.SUFFIXE)).read_text(encoding="utf-8")
    assert '"sha256"' in fiche
    (tmp_path / "d" / "gros_plan.png").write_bytes(b"png-a-moitie")     # l'arrêt brutal, simulé
    noter = Journal()
    f.executer(_etape(f, appels=appels), entrees, tmp_path / "d", noter)
    assert appels == [1, 1] and noter.quoi() == ["essai"]
    assert not list((tmp_path / "d").glob("*.tmp"))


def test_une_entree_fichier_declaree_se_hache_par_son_contenu(f, tmp_path):
    """Revue 2 : un chemin en str se hachait comme un texte. Déclaré dans `fichiers`, str ou Path : son contenu."""
    source = tmp_path / "source.png"
    source.write_bytes(b"pano")
    sans = f.Etape("x", ("source",), ("y",), lambda e: {"y": 1})
    avec = f.Etape("x", ("source",), ("y",), lambda e: {"y": 1}, fichiers=("source",))
    cle_str, cle_path = f.cle(avec, {"source": str(source)}), f.cle(avec, {"source": source})
    assert cle_str == cle_path
    assert f.cle(sans, {"source": str(source)}) != cle_path            # non déclaré : le texte du chemin
    source.write_bytes(b"autre pano")
    assert f.cle(avec, {"source": str(source)}) != cle_str             # le contenu a changé : autre clé


def test_la_fonction_ne_recoit_que_ce_qui_est_dans_la_cle(f, tmp_path):
    """Revue 3 : les entrées déclarées, `essai` et `reglages`, rien d'autre."""
    recu = []
    etape = f.Etape("x", ("a",), ("y",), lambda e: recu.append(dict(e)) or {"y": 1})
    f.executer(etape, {"a": 1, "intrus": 2}, tmp_path / "d", Journal(), reglages={"mode": "references"})
    assert recu == [{"a": 1, "essai": 1, "reglages": {"mode": "references"}}]
    with pytest.raises(KeyError):
        f.cle(f.Etape("x", ("essai",), ("y",), lambda e: {}), {"essai": 1})


def test_flux_s_importe_sans_tour360(f):
    """Revue 9 : tour360 s'importe à l'usage, dans flux et sans_progres : le brancher dans tour360 ne boucle pas."""
    import subprocess
    code = ("import sys; sys.path.insert(0, %r); import flux; assert 'tour360' not in sys.modules, 'tour360'; "
            "flux.Arret; assert 'tour360' in sys.modules" % str(RACINE / "sandbox-manager"))
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-800:]


def test_un_verdict_vide_est_un_refus(f, tmp_path):
    """Revue 10 : « » n'est pas « bon »."""
    noter = Journal()
    with pytest.raises(f.Arret, match="refus sans raison"):
        f.executer(_etape(f, juge=lambda s: "  "), _entrees(tmp_path), tmp_path / "d", noter)
    assert [e["raison"] for e in noter if e["quoi"] == "essai"] == ["refus sans raison"] * 2


def test_empreinte_des_photos(f, tmp_path):
    assert f.empreinte_entree([b"a", b"b"]) != f.empreinte_entree([b"b", b"a"])
    assert f.empreinte_entree([b"a", b"b"]) == f.empreinte_entree((b"a", b"b"))
    (tmp_path / "x").write_bytes(b"a")
    assert f.empreinte_entree(tmp_path / "x") == f.empreinte_entree(b"a")


def test_l_essai_n_entre_pas_dans_la_cle(f, tmp_path):
    entrees = _entrees(tmp_path)
    assert f.cle(_etape(f), entrees) == f.cle(_etape(f), dict(entrees, essai=7))
    assert f.cle(_etape(f), entrees) != f.cle(_etape(f), entrees, {"mode": "references"})


def test_un_os_replace_refuse_ne_laisse_ni_ok_ni_temporaire(f, tmp_path, monkeypatch):
    """N4 : os.replace refusé (PermissionError, fichier ouvert sous Windows) : pas de ligne « ok » au journal, et
    aucun fichier temporaire laissé dans le dossier."""
    def refuse(a, b):
        raise PermissionError("fichier ouvert")
    monkeypatch.setattr(f.os, "replace", refuse)
    noter, dossier = Journal(), tmp_path / "d"
    with pytest.raises(PermissionError):
        f.executer(_etape(f), _entrees(tmp_path), dossier, noter)
    assert not any(e.get("verdict") == "ok" for e in noter)
    assert list(dossier.iterdir()) == []


def test_une_sortie_hors_json_echoue_avant_ok_et_avant_tout_fichier(f, tmp_path):
    """N8 : une valeur de sortie qui ne se met pas en JSON (un Path) échoue avant tout fichier et avant « ok »."""
    def fonction(entrees):
        return {"gros_plan.png": b"png", "rapport": tmp_path / "x.png"}
    etape = f.Etape("gros_plan", ("source", "texte"), ("gros_plan.png", "rapport"), fonction)
    noter, dossier = Journal(), tmp_path / "d"
    with pytest.raises(TypeError):
        f.executer(etape, _entrees(tmp_path), dossier, noter)
    assert not any(e.get("verdict") == "ok" for e in noter)
    assert not dossier.exists() or list(dossier.iterdir()) == []


def test_un_fichier_hors_des_entrees_est_refuse_a_la_construction(f):
    """N7 : un nom de `fichiers` absent de `entrees` : ValueError dès la construction de l'Etape."""
    with pytest.raises(ValueError, match="fichiers hors des entrées photo"):
        f.Etape("gros_plan", ("source",), ("x.png",), lambda e: {}, fichiers=("photo",))
    f.Etape("gros_plan", ("source",), ("x.png",), lambda e: {}, fichiers=("source",))
