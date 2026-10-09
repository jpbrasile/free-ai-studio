"""Garde « sans progrès » (sandbox-manager/sans_progres.py) et son rejeu sur les 16 films jugés (fixture)."""
import importlib.util
import sys
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).parent / "fixtures" / "films_auto_juges.json"


@pytest.fixture(scope="module")
def s():
    sys.path.insert(0, str(RACINE / "sandbox-manager"))
    try:
        import sans_progres
        import tour360  # noqa: F401  sans_progres l'importe à l'usage : le charger tant que le chemin est posé
        return sans_progres
    finally:
        sys.path.remove(str(RACINE / "sandbox-manager"))


@pytest.fixture(scope="module")
def rejeu(s):
    spec = importlib.util.spec_from_file_location("rejouer_sans_progres",
                                                  RACINE / "scripts" / "atelier" / "rejouer_sans_progres.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


# --- normaliser ------------------------------------------------------------------------------------------------

def test_l_exemple_de_la_spec(s):
    assert s.normaliser("La lanterne est allumée… (image 54)") == s.normaliser("lanterne allumée, image 61")


def test_sans_chiffres_ni_detail(s):
    a = s.normaliser("Oscar saute brusquement du côté droit vers le côté gauche du cadre entre les images 4 et 5.")
    b = s.normaliser("Oscar saute brusquement vers la droite au lieu d'avancer progressivement.")
    assert a == b == "famille:saut"
    # le détail après « : » (tour360.motif_refus) ne compte pas
    assert s.normaliser("Aucune réplique écrite ; le clip dit : « Oh no. ».") == \
        s.normaliser("Aucune réplique écrite ; le clip dit : « Hello everyone ».")


def test_deux_phrases_du_juge_pour_la_meme_faute(s):
    """Film 2f0f62, plan 1 : le juge ne se répète pas mot pour mot."""
    assert s.normaliser("Oscar ne monte pas l'escalier en colimaçon, il marche au sol à côté.") == \
        s.normaliser("Oscar ne monte pas les marches de l'escalier en colimaçon, il marche au sol à côté pour "
                     "rejoindre la lanterne.") == "famille:action"


@pytest.mark.parametrize("phrase, famille", [
    ("Un double de Leila apparaît en arrière-plan et persiste sur plusieurs images.", "doublon"),
    ("Apparition en surimpression de doubles géants et transparents de Leila et Pixel au premier plan.", "fantome"),
    ("Saut brutal de cadrage et de décor : passage instantané d'un plan large à un plan rapproché.", "coupe_imprevue"),
    ("Le clip maître n'a pas fait la coupe du plan 8 : rejouez-le avant de le déplier.", "coupe_manquante"),
    ("L'apparence de Pixel n'est pas conforme à l'image de référence : un cube jaune.", "apparence"),
    ("L'image s'éclaircit de 30 % en cours de plan (de 28 à 37) : halo.", "lumiere"),
])
def test_familles(s, phrase, famille):
    assert s.normaliser(phrase) == "famille:" + famille


def test_familles_differentes(s):
    assert s.normaliser("Un double de Leila apparaît.") != s.normaliser("Leila se téléporte vers la droite.")


# --- cle_tentative ---------------------------------------------------------------------------------------------

def test_cle_d_un_verdict(s):
    assert s.cle_tentative({"verdict": "ok", "defauts": []}) == frozenset()
    assert s.cle_tentative({"verdict": "defaut", "defauts": [{"quoi": "Un double de Leila."}, "Leila se téléporte."]}) \
        == {"famille:doublon", "famille:saut"}
    assert s.cle_tentative({"verdict": "defaut", "causes": ["video"]}) == {"mots:video"}
    assert s.cle_tentative({"verdict": "defaut", "raison": "ce n'est pas un gros plan"}) == \
        s.cle_tentative({"verdict": "defaut", "raison": "ce n'est pas un gros plan"})


# --- garde -----------------------------------------------------------------------------------------------------

DOUBLE = {"objet": "plan 2", "verdict": "defaut", "defauts": ["Un double de Leila apparaît à droite."]}
DOUBLE_BIS = {"objet": "plan 2", "verdict": "defaut", "defauts": ["Leila apparaît dédoublée, image 12."]}
SAUT = {"objet": "plan 2", "verdict": "defaut", "defauts": ["Leila se téléporte."]}


def test_meme_refus_deux_fois(s):
    raison = s.garde([DOUBLE, DOUBLE_BIS])
    assert raison and "plan 2" in raison and "famille:doublon" in raison


def test_refus_differents(s):
    assert s.garde([DOUBLE, SAUT]) is None


def test_un_seul_refus_ou_n_plus_grand(s):
    assert s.garde([DOUBLE]) is None
    assert s.garde([DOUBLE, DOUBLE_BIS], n=3) is None
    assert s.garde([DOUBLE, DOUBLE_BIS, DOUBLE], n=3)


def test_un_essai_accepte_entre_deux(s):
    assert s.garde([DOUBLE, dict(DOUBLE, verdict="ok", defauts=[]), DOUBLE_BIS]) is None


def test_entree_changee_remet_a_zero(s):
    assert s.garde([dict(DOUBLE, entree="a"), dict(DOUBLE_BIS, entree="b")]) is None
    assert s.garde([dict(DOUBLE, entree="a"), dict(DOUBLE_BIS, entree="a")])
    # sans empreinte d'un côté, rien ne dit qu'elle a changé
    assert s.garde([DOUBLE, dict(DOUBLE_BIS, entree="b")])


def test_le_meme_objet_seulement(s):
    autre = dict(DOUBLE, objet="plan 3")
    assert s.garde([DOUBLE, autre]) is None
    assert s.garde([DOUBLE, autre, DOUBLE_BIS])


def test_vide(s):
    assert s.garde([]) is None


# --- rejeu sur les 16 films jugés ------------------------------------------------------------------------------

def test_rejeu_sans_faux_arret(rejeu):
    import json
    films = json.loads(FIXTURE.read_text(encoding="utf-8"))
    lignes = rejeu.rejouer(films, 2)
    assert sorted((x["film"], x["objet"]) for x in lignes) == [
        ("2f0f62", "maitre 1 (tour 0)"), ("2f0f62", "plan 1 (dépliage 1)"), ("2f0f62", "plan 3 (dépliage 1)"),
        ("51dc4f", "plan 1 (dépliage 1)"), ("d3e2bf", "maitre 1 (tour 0)")]
    assert sum(x["epargnes"] for x in lignes) == 2 and not any(x["faux_arret"] for x in lignes)
    # n = 1 arrêterait dès le premier refus : 5 faux arrêts (des plans acceptés au rejeu)
    assert sum(x["faux_arret"] for x in rejeu.rejouer(films, 1)) == 5


# --- rejeu sur les films de la nuit du 08/10 (films repris : journaux hérités) ---------------------------------

NUIT = RACINE / "tests" / "fixtures" / "films_nuit_0810.json"


def _films_nuit(chemin=NUIT):
    """La fixture est obligatoire : absente, le rejeu échoue en le disant (jamais sauté en silence)."""
    import json
    if not chemin.exists():
        raise FileNotFoundError("fixture obligatoire absente : %s" % chemin)
    return json.loads(chemin.read_text(encoding="utf-8"))


def test_rejeu_nuit(rejeu):
    films = _films_nuit()
    lignes = rejeu.rejouer(films, 2)
    assert [(x["film"], x["objet"]) for x in lignes] == [("5ee36e", "plan 1 (dépliage 5)")]
    assert not any(x["faux_arret"] for x in lignes)
    assert sum(x["faux_arret"] for x in rejeu.rejouer(films, 1)) == 1


def test_fixture_de_la_nuit_absente_echoue(tmp_path):
    with pytest.raises(FileNotFoundError, match="fixture obligatoire absente"):
        _films_nuit(tmp_path / "films_nuit_0810.json")


def test_sans_doublons_compte_un_essai_herite_une_fois(rejeu):
    essai = {"etape": "clip", "plan": 1, "job": "j1", "verdict": "defaut", "defauts": ["Un double."]}
    films = {"parent": {"journal": [essai]},
             "repris": {"journal": [essai, {"etape": "repris"}, dict(essai, job="j2")]}}
    propres = rejeu.sans_doublons(films)
    assert [e["etape"] for e in propres["repris"]["journal"]] == ["deja_vu", "repris", "clip"]
    assert len(rejeu.tentatives(propres["parent"])) == 1 and len(rejeu.tentatives(propres["repris"])) == 1


def test_tours(rejeu):
    clip = {"etape": "clip", "plan": 2, "verdict": "defaut", "defauts": ["Un double."]}
    maitre = {"etape": "maitre", "verdict": "defaut", "defauts": ["Un double."]}
    film = {"journal": [maitre, clip, {"etape": "deplier"}, clip, {"etape": "decoupage"}, maitre]}
    assert [t["objet"] for t in rejeu.tentatives(film)] == [
        "maitre 1 (tour 0)", "plan 2 (dépliage 0)", "plan 2 (dépliage 1)", "maitre 1 (tour 1)"]


@pytest.mark.parametrize("phrase, famille", [
    ("La lanterne est allumée au lieu d'être éteinte.", "etat"),
    ("La lanterne est allumée alors que la consigne stipule qu'elle doit être éteinte.", "etat"),
    ("Changement brusque de plan et saut de position.", "coupe_imprevue"),
    # la famille n'est que dans le détail après les deux-points : repli sur la phrase entière
    ("Personnage : le vieux gardien est présent en double.", "doublon"),
])
def test_familles_de_la_nuit(s, phrase, famille):
    assert s.normaliser(phrase) == "famille:" + famille
