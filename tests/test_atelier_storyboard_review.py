"""storyboard_review à blanc (scripts/atelier/rejouer_storyboard_review.py) : classement issues / avertissements,
demande refaite comme au dépliage, développement par un FAUX chat (aucun appel réel), compte des appels."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[1]
ACCEPTE = "x" * 400


@pytest.fixture(scope="module")
def sr():
    spec = importlib.util.spec_from_file_location("rejouer_storyboard_review", RACINE / "scripts" / "atelier" /
                                                  "rejouer_storyboard_review.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def modules(sr):
    sys.path.insert(0, str(RACINE / "sandbox-manager"))
    try:
        import controle_h3
        import video_h3
        return video_h3, controle_h3
    finally:
        sys.path.remove(str(RACINE / "sandbox-manager"))


def _faute(cle, niveau="faute", regle="§3"):
    return {"regle": regle, "quoi": cle, "niveau": niveau, "cle": cle}


def test_le_dernier_verdict_du_clip_de_chaque_plan(sr):
    juge = {"journal": [
        {"le": 3, "etape": "clip_rejoue", "plan": 1, "verdict": "ok"},
        {"le": 1, "etape": "clip", "plan": 1, "verdict": "defaut"},
        {"le": 2, "etape": "clip", "plan": 2, "verdict": "defaut"},
        {"le": 4, "etape": "maitre", "verdict": "ok"},
        {"le": 5, "etape": "deplier", "clips": ["a"]}]}
    assert sr.verdicts_du_juge(juge) == {1: "ok", 2: "defaut"}


def test_le_film_vivant_complete_un_plan_au_meme_texte_seulement(sr):
    film = {"fiches": [{"nom": "Oscar"}],
            "plans": [{"image_paroles": "A", "elements": [{"nom": "x"}]}, {"image_paroles": "B"}]}
    vivant = {"fiches": [{"id": "abc", "nom": "Oscar"}],
              "plans": [{"image_paroles": "A", "elements": [{"nom": "x", "debut": "on the table"}], "camera": "c"},
                        {"image_paroles": "B changé"}]}
    plans, fiches = sr.completer(film, vivant)
    assert plans[0]["complet"] and plans[0]["elements"][0]["debut"] == "on the table" and plans[0]["camera"] == "c"
    assert not plans[1]["complet"] and plans[1]["image_paroles"] == "B"
    assert fiches == [{"id": "abc", "nom": "Oscar"}]
    assert sr.completer(film, None)[1] == [{"nom": "Oscar"}]          # sans vivant : les noms seuls


def test_issues_bloquantes_et_sans_carte_le_reste_en_avertissement(sr, modules):
    """Le jeu bloquant est celui du module reçu (ici figé : le vrai bouge encore avec W2)."""
    _video, vrai = modules
    controle = type("Controle", (), {"FAUTE": vrai.FAUTE, "ECART_CONNU": vrai.ECART_CONNU,
                                     "REGLES_BLOQUANTES": frozenset({"nom", "longueur"})})
    fautes = [_faute("nom"), _faute("sans_carte", regle="§3 bis"), _faute("mots"),
              _faute("longueur", niveau=vrai.ECART_CONNU)]
    c = sr.classer(fautes, controle)
    assert [f["cle"] for f in c["issues"]] == ["nom", "sans_carte"]
    # « nom » partirait en 409 ; « sans_carte » n'est une issue que pour storyboard_review
    assert [f["bloque"] for f in c["issues"]] == [True, False]
    assert "bloque" not in fautes[0]                                   # les fautes reçues ne sont pas touchées
    # une règle bloquante en écart connu (l'aperçu du tour) reste un avertissement
    assert [f["cle"] for f in c["warnings"]] == ["mots", "longueur"]


class FauxVideo:
    """Ce que payload_du_plan et developper lisent de video_h3, sans fiche sur le disque."""
    PERSONNE_D_AUTRE = "Nobody else."
    LONGUEUR_PAR_DEFAUT = 124
    IMAGES_PAR_SECONDE = 24
    MODES = {"references": {"images_max": 9}}

    def __init__(self, photos=3, fiches=None):
        self.photos, self.fiches, self.vus = photos, fiches or {}, []

    def nomme_la_fiche(self, plan, nom):
        return nom in plan.get("image_paroles", "")

    def photos_avec_depart(self, ids):
        return self.photos, False

    def fiche_lire(self, fid):
        if fid not in self.fiches:
            raise ValueError("Fiche inconnue.")
        return self.fiches[fid]

    def fiche_est_objet(self, fiche):
        return fiche.get("genre") in ("objet", "pose", "decor")

    def noms_des_elements(self, plan):
        return [e["nom"] for e in plan.get("elements") or ()]

    def consigne_developpe(self, plan, noms, duree, objets=()):
        self.vus.append(("consigne", list(noms), list(objets)))
        return "develop: " + plan["image_paroles"]

    def lire_developpe(self, reponse, original, noms, elements=()):
        self.vus.append(("lire", list(noms), list(elements)))
        if reponse != ACCEPTE:
            raise ValueError("Texte développé de 1 mots")
        return reponse


def test_la_demande_comme_au_depliage(sr):
    v = FauxVideo()
    plans = [{"image_paroles": "Oscar walks."}, {"image_paroles": "The sea.", "enchainement": "suite"},
             {"image_paroles": "Oscar sits.", "enchainement": "coupe"}]
    fiches = [{"id": "f1", "nom": "Oscar"}]
    p0 = sr.payload_du_plan(plans, 0, "Oscar walks.", fiches, "IMG", "768p", v)
    assert p0["mode"] == "premiere_derniere" and p0["images"] == ["IMG", "IMG"]      # le plan d'après est une suite
    p2 = sr.payload_du_plan(plans, 2, "Oscar sits.", fiches, "IMG", "768p", v)
    assert p2["mode"] == "references" and p2["fiches"] == ["f1"] and p2["depart_reference"] == "IMG"
    assert p2["image_paroles"].endswith("Nobody else.") and p2["longueur"] == 124
    p1 = sr.payload_du_plan(plans, 1, "The sea.", fiches, "IMG", "768p", v)
    assert p1["mode"] == "premiere"                                                   # aucune fiche nommée
    assert sr.payload_du_plan(plans, 2, "Oscar sits.", fiches, "IMG", "768p", FauxVideo(photos=9))["mode"] == "premiere"
    assert sr.payload_du_plan(plans, 2, "Oscar sits.", [{"nom": "Oscar"}], "IMG", "768p", v)["mode"] == "premiere"


def _chat(reponses, vus):
    def chat(consigne):
        vus.append(consigne)
        r = reponses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    return chat


def test_developper_un_appel_puis_une_seconde_demande_qui_dit_pourquoi(sr):
    vus = []
    assert sr.developper({"image_paroles": "Oscar walks."}, [{"nom": "Oscar"}], _chat([ACCEPTE], vus),
                         FauxVideo()) == (ACCEPTE, "1 mots", 1)
    assert vus == ["develop: Oscar walks."]
    vus = []
    texte, note, appels = sr.developper({"image_paroles": "Oscar walks."}, [], _chat(["court", ACCEPTE], vus),
                                        FauxVideo())
    assert appels == 2 and texte == ACCEPTE and "previous answer was refused: Texte développé" in vus[1]
    vus = []
    texte, note, appels = sr.developper({"image_paroles": "Oscar walks."}, [], _chat([OSError("hors ligne")] * 2, vus),
                                        FauxVideo())
    assert (texte, appels) == ("Oscar walks.", 2) and note.startswith("texte d'origine : hors ligne")
    vus = []
    assert sr.developper({"image_paroles": "O"}, [], _chat(["court", ACCEPTE], vus), FauxVideo(), essais=1)[2] == 1


def test_developper_passe_objets_et_elements_comme_le_depliage_w2b(sr):
    # comme app._developper_plan (W2b) : fiches lues par leur identifiant, personnes / objets séparés, seules celles
    # nommées en mot entier ; les noms du tableau `elements` vont à lire_developpe, présents dans l'original ou non
    v = FauxVideo(fiches={"f1": {"nom": "Oscar"}, "f2": {"nom": "the large lantern", "genre": "objet"},
                          "f3": {"nom": "Leila"}, "f4": {"nom": "the boat", "genre": "decor"}})
    plan = {"image_paroles": "Oscar lights the large lantern; Oscarine waves.",
            "elements": [{"nom": "Oscar"}, {"nom": "the large lantern"}, {"nom": "the spiral staircase"}]}
    fiches = [{"id": "f1", "nom": "Oscar"}, {"id": "f2", "nom": "x"}, {"id": "f3", "nom": "Leila"},
              {"id": "f4", "nom": "the boat"}, {"id": "perdue", "nom": "Oscarine"}]
    assert sr.developper(plan, fiches, _chat([ACCEPTE], []), v)[0] == ACCEPTE
    assert v.vus == [("consigne", ["Oscar"], ["the large lantern"]),
                     ("lire", ["Oscar", "the large lantern"],
                      ["Oscar", "the large lantern", "the spiral staircase"])]
    assert sr.noms_et_objets([{"nom": "Oscar"}, {"nom": "the boat", "genre": "objet"}],
                             "Oscar rows the boat.", v) == (["Oscar"], ["the boat"])   # fixture seule : telle quelle


class FauxControle:
    FAUTE, ECART_CONNU = "faute", "ecart_connu"
    REGLES_BLOQUANTES = frozenset({"nom"})

    def __init__(self, par_texte):
        self.par_texte = par_texte

    def elements_du_plan(self, plan, noms):
        return []

    def controler(self, demande, noms, elements=()):
        return list(self.par_texte.get(demande["texte"].split(" Nobody")[0], []))


class FauxVideoPreparer(FauxVideo):
    DEFINITIONS = {"480p": (64, 36), "768p": (64, 36)}

    def preparer(self, payload):
        if "refuse" in payload["image_paroles"]:
            raise ValueError("Texte illisible.")
        return {"demande": {"texte": payload["image_paroles"]}}


def test_un_plan_accepte_par_le_juge_avec_une_issue_est_un_faux_blocage(sr):
    film = {"fiches": [{"nom": "Oscar"}],
            "plans": [{"image_paroles": "Oscar walks."}, {"image_paroles": "The lantern."},
                      {"image_paroles": "refuse"}]}
    juge = {"titre": "Le phare", "statut": "fini", "reglages": {"definition": "768p"},
            "journal": [{"le": 1, "etape": "clip", "plan": 1, "verdict": "ok"},
                        {"le": 2, "etape": "clip", "plan": 2, "verdict": "defaut"}]}
    controle = FauxControle({"Oscar walks.": [_faute("sans_carte", regle="§3 bis"), _faute("mots")],
                             "The lantern.": [_faute("nom")]})
    r = sr.relire_film("065bc9", film, juge, None, (FauxVideoPreparer(), controle))
    assert [(x["plan"], x["juge"], len(x["issues"]), len(x["warnings"])) for x in r["plans"]] == [
        (1, "ok", 1, 1), (2, "defaut", 1, 0), (3, "non tourné", 0, 0)]
    assert r["bloquerait_si_la_regle_bloquait"] == [1] and "faux_blocages" not in r
    assert r["issues"] == 2 and r["warnings"] == 1 and r["appels"] == 0
    # plan 1 : son issue (sans_carte) ne bloque pas aujourd'hui ; plan 2 (« nom ») bloquerait, mais le juge l'a refusé
    assert r["faux_blocages_actuels"] == []
    assert r["plans"][2]["refuse_par_preparer"] == "Texte illisible."
    texte = sr.texte_du_rapport([r], sr.appels_estimes({"065bc9": film}, 0))
    assert "bloquerait si la règle bloquait : [1], dont bloqués aujourd'hui (jeu actuel) : aucun" in texte
    assert "faux blocages" not in texte
    assert "ISSUE   §3 bis" in texte and "fixture seule" in texte
    assert "bloquerait aujourd'hui : non (sans_carte hors du jeu bloquant actuel)" in texte
    assert "bloquerait aujourd'hui : OUI (nom dans REGLES_BLOQUANTES)\n" in texte + "\n"
    # un rapport JSON d'avant le renommage (clé « faux_blocages ») se relit encore
    ancien = {k: v for k, v in r.items() if k != "bloquerait_si_la_regle_bloquait"}
    ancien["faux_blocages"] = [1]
    assert "bloquerait si la règle bloquait : [1]," in sr.texte_du_rapport([ancien], sr.appels_estimes({}, 0))


def test_un_plan_accepte_qui_bloquerait_aujourd_hui(sr):
    film = {"plans": [{"image_paroles": "Oscar walks."}]}
    juge = {"journal": [{"le": 1, "etape": "clip", "plan": 1, "verdict": "ok"}]}
    r = sr.relire_film("f", film, juge, None, (FauxVideoPreparer(), FauxControle({"Oscar walks.": [_faute("nom")]})))
    assert r["bloquerait_si_la_regle_bloquait"] == r["faux_blocages_actuels"] == [1]
    assert "-> FAUX BLOCAGE (plan accepté par le juge)" in sr.texte_du_rapport([r], sr.appels_estimes({"f": film}, 0))


def test_le_budget_d_appels_n_est_jamais_depasse(sr):
    film = {"plans": [{"image_paroles": "A"}, {"image_paroles": "B"}, {"image_paroles": "C"}]}
    vus = []
    budget = [3]
    r = sr.relire_film("f", film, {}, None, (FauxVideoPreparer(), FauxControle({})),
                       chat=_chat(["court"] * 10, vus), budget=budget)
    assert r["appels"] == 3 == len(vus) and budget == [0]
    assert [("developpe" in x) for x in r["plans"]] == [True, True, False]       # le 3e plan part tel quel


def test_appels_estimes_sur_les_16_films(sr):
    films = json.loads(sr.PLANS.read_text(encoding="utf-8"))["films"]
    assert len(films) == 16
    n = sum(len(f["plans"]) for f in films.values())
    assert sr.appels_estimes(films, 0) == {"plans": n, "au_moins": 0, "au_plus": 0}
    assert sr.appels_estimes(films, 1000) == {"plans": n, "au_moins": n, "au_plus": 2 * n}
    assert sr.appels_estimes(films, 10) == {"plans": n, "au_moins": 10, "au_plus": 10}     # le budget borne
    # --seulement-ok : les plans dont le dernier clip a été accepté par le juge
    juges = json.loads(sr.JUGES.read_text(encoding="utf-8"))
    ok = sum(1 for fid, f in films.items() for k in range(len(f["plans"]))
             if sr.verdicts_du_juge(juges[fid]).get(k + 1) == "ok")
    assert sr.appels_estimes(films, 28, juges) == {"plans": ok, "au_moins": min(ok, 28), "au_plus": min(2 * ok, 28)}


def test_noms_perdus_ou_remplaces_par_le_developpement(sr):
    plan = {"image_paroles": "Oscar turns the switch on the large lantern near the spiral staircase.",
            "elements": [{"nom": "Oscar"}, {"nom": "the large lantern"}, {"nom": "the spiral staircase"},
                         {"nom": "the small red fishing boat"}]}
    dev = "Oscar reaches for the lantern. He turns it on; the lamp glows. The spiral staircases stay dark."
    assert sr.noms_perdus(plan, ["Oscar"], dev) == {"perdus": [], "remplaces": [("large lantern", "lantern")]}
    # un vrai synonyme ne se voit que comme perdu ; un nom absent de l'original (le bateau) n'est jamais réclamé
    dev = "He reaches for the lamp near the stairs."
    assert sr.noms_perdus(plan, ["Oscar"], dev) == {"perdus": ["Oscar", "large lantern", "spiral staircase"],
                                                     "remplaces": []}
    assert sr.noms_perdus(plan, ["Oscar"], plan["image_paroles"]) == {"perdus": [], "remplaces": []}


def test_la_ligne_des_noms_dans_le_rapport_seulement_si_developpe(sr):
    film = {"fiches": [{"nom": "Oscar"}], "plans": [{"image_paroles": "Oscar lights the large lantern.",
                                                     "elements": [{"nom": "the large lantern"}]}]}
    sans = sr.relire_film("f", film, {}, None, (FauxVideoPreparer(), FauxControle({})))
    assert "noms" not in sans["plans"][0] and "texte_developpe" not in sans["plans"][0]
    vus = []
    dev = "He lights the lamp. " + ACCEPTE                     # nom de fiche perdu, objet remplacé par un synonyme
    v = FauxVideoPreparer()
    v.lire_developpe = lambda reponse, original, noms, elements=(): reponse
    r = sr.relire_film("f", film, {}, None, (v, FauxControle({})), chat=_chat([dev], vus), budget=[2])
    assert r["plans"][0]["noms"] == {"perdus": ["Oscar", "large lantern"], "remplaces": []}
    assert r["plans"][0]["texte_developpe"] == dev            # le texte développé, gardé dans le JSON
    assert "noms perdus : Oscar, large lantern ; remplacés (tête gardée) : aucun" in sr.texte_du_rapport(
        [r], sr.appels_estimes({"f": film}, 2))
    # développement refusé deux fois : le JSON garde le texte d'origine, celui qui part
    r = sr.relire_film("f", film, {}, None, (FauxVideoPreparer(), FauxControle({})),
                       chat=_chat(["court", "court"], []), budget=[2])
    assert r["plans"][0]["texte_developpe"] == "Oscar lights the large lantern."
    assert r["plans"][0]["developpe"].startswith("texte d'origine")


def test_seulement_ok_ne_relit_que_les_plans_acceptes(sr):
    film = {"plans": [{"image_paroles": "A"}, {"image_paroles": "B"}]}
    juge = {"journal": [{"le": 1, "etape": "clip", "plan": 2, "verdict": "ok"}]}
    vus = []
    r = sr.relire_film("f", film, juge, None, (FauxVideoPreparer(), FauxControle({})),
                       chat=_chat([ACCEPTE], vus), budget=[2], seulement_ok=True)
    assert [x["plan"] for x in r["plans"]] == [2] and r["appels"] == 1 == len(vus)


def test_estimer_et_developper_sans_cle_ne_lancent_rien(sr, capsys, monkeypatch):
    assert sr.main(["--estimer", "--developper", "5"]) == 0
    assert json.loads(capsys.readouterr().out)["au_plus"] == 5        # borné par le budget
    monkeypatch.delenv("FREE_TIER_MANAGER_KEY", raising=False)
    monkeypatch.setattr(sr, "chat_du_routeur", lambda consigne: pytest.fail("appel au chat"))
    assert sr.main(["--developper", "5"]) == 2
    assert "rien n'est lancé" in capsys.readouterr().out


def test_un_vrai_film_de_la_fixture_se_relit_sans_appel(sr, modules):
    """Le vrai preparer et le vrai controle_h3, sur le premier film à plans de la fixture, sans film vivant."""
    films = json.loads(sr.PLANS.read_text(encoding="utf-8"))["films"]
    juges = json.loads(sr.JUGES.read_text(encoding="utf-8"))
    fid = next(f for f in films if films[f]["plans"])
    r = sr.relire_film(fid, films[fid], juges[fid], None, modules)
    assert r["appels"] == 0 and len(r["plans"]) == len(films[fid]["plans"])
    for x in r["plans"]:
        assert x.get("mode") == "premiere" or x.get("refuse_par_preparer") or x.get("mode") == "premiere_derniere"
        assert all(f["niveau"] in ("faute", "ecart_connu") for f in x["issues"] + x["warnings"])
