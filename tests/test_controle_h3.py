"""Contrôle mécanique d'une demande H3 (sandbox-manager/controle_h3.py), sur de vraies demandes enregistrées.

Base Ref2VA : les trois invites du groupe 1 du tour v15d (fixtures/invites_tour_v15d.json, copiées du tour.json
de l'atelier, telles que tour360_chaine les a envoyées). Base à image clé : le texte du maître du film d151
(fixtures/maitre_d151.json, rendu par video_h3.texte_maitre). Chaque règle : la base passe, une retouche
d'un mot la fait échouer.
"""
import json
import re
import sys
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures"
TOUR = json.loads((FIXTURES / "invites_tour_v15d.json").read_text(encoding="utf-8"))
MAITRE = json.loads((FIXTURES / "maitre_d151.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def c():
    sys.path.insert(0, str(RACINE / "sandbox-manager"))
    try:
        import controle_h3
        return controle_h3
    finally:
        sys.path.remove(str(RACINE / "sandbox-manager"))


def _images(texte):
    return max([int(n) for n in re.findall(r"<Picture (\d+)>", texte)] or [0])


def ref(c, texte, images=None, longueur=124, sons=0):
    g = c.video_h3.graphe("references", texte, longueur, 11, _images(texte) if images is None else images,
                          nb_sons=sons)
    return {"graphe": g}


def maitre(c, texte=None, images=1):
    m = c.video_h3.texte_maitre(MAITRE["plans"])
    mode = {0: "texte", 1: "premiere", 2: "premiere_derniere"}[images]
    return {"graphe": c.video_h3.graphe(mode, m["texte"] if texte is None else texte, m["longueur"], 11, images)}


def regles(fautes):
    return [f["regle"] for f in fautes]


def _un(fautes, regle, morceau):
    assert any(f["regle"] == regle and morceau in f["quoi"] for f in fautes), fautes


BASE = TOUR["invites"][0]


# --- Les vraies demandes ---------------------------------------------------------------------------------------

def test_les_deux_premieres_invites_du_tour_passent(c):
    for inv in TOUR["invites"][:2]:
        assert c.controler(ref(c, inv), tour=True) == []


def test_la_troisieme_invite_du_tour_dit_des_degres(c):
    """Vraie faute : « after the camera has turned about 60 degrees » dans la définition de <Picture 1> ; une
    caméra en degrés, même dans une définition (dsh3-14, 08/10, §4 et §2)."""
    fautes = c.controler(ref(c, TOUR["invites"][2]), tour=True)
    assert regles(fautes) == ["§4"] and fautes[0]["niveau"] == "faute"
    assert "tour360._invite_clip" in fautes[0]["quoi"]


def test_le_maitre_d151_n_a_que_l_ecart_connu_de_mise_en_page(c):
    """Le texte du maître n'a pas la mise en page de base-en (§2) : dit, non bloquant, jusqu'à la décision du
    propriétaire."""
    fautes = c.controler(maitre(c), noms=[f["nom"] for f in MAITRE["fiches"]])
    assert regles(fautes) == ["§2", "§2"]
    assert {f["niveau"] for f in fautes} == {"ecart_connu"} and c.bloquantes(fautes) == []


BASE_EN = ("For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully "
           "referenced.\n\nintegrated_multimodal_description: [Shot 1] Live-action, cinematic, a wide shot frames "
           "the keeper from <Picture 1>.\n\noverall_soundscape: Waves break softly below.\n\nnon_diegetic_music: N/A")


def test_mise_en_page_base_en(c):
    assert c.controler(maitre(c, BASE_EN)) == []
    sans_ligne = BASE_EN.replace("referenced.\n\n", "referenced.\n")
    _un(c.controler(maitre(c, sans_ligne)), "§2", "ligne d'alignement")
    desordre = BASE_EN.replace("overall_soundscape:", "@@").replace("non_diegetic_music:", "overall_soundscape:")
    _un(c.controler(maitre(c, desordre.replace("@@", "non_diegetic_music:"))), "§2", "champs de base-en")
    # T2VA : pas d'image, pas de ligne d'alignement
    assert c.controler(maitre(c, BASE_EN.split("\n\n", 1)[1].replace("<Picture 1>", "the sea"), images=0)) == []


def test_chaque_faute_a_un_niveau(c):
    fautes = c.controler(ref(c, BASE.replace("N/A", "Soft lute music."), images=10), tour=True)
    assert fautes and all(f["niveau"] in ("faute", "ecart_connu") for f in fautes)
    franches = [f for f in fautes if f["niveau"] == "faute"]
    assert c.fautes_franches(fautes) == franches
    assert c.bloquantes(fautes) == [f for f in franches if f["cle"] in c.REGLES_BLOQUANTES]
    assert c.a_brancher(fautes) == [f for f in franches if f["cle"] not in c.REGLES_BLOQUANTES]


def test_chaque_regle_est_bloquante_ou_a_brancher(c):
    """Propriétaire, 09/10 : le blocage s'allume règle par règle, une ligne de REGLES_BLOQUANTES chacune. Toute clé
    écrite par le contrôle est dans l'un des deux ensembles, jamais les deux."""
    cles = set(re.findall(r'cle="(\w+)"', (RACINE / "sandbox-manager" / "controle_h3.py").read_text(encoding="utf-8")))
    assert cles and cles == set(c.REGLES_BLOQUANTES) | set(c.REGLES_A_BRANCHER)
    assert not set(c.REGLES_BLOQUANTES) & set(c.REGLES_A_BRANCHER)
    # les règles encore vues dans les demandes récentes (rejeu W2) attendent leur cause corrigée
    assert {"degres", "sujet_decrit", "retention", "sans_carte"} <= set(c.REGLES_A_BRANCHER)
    # vivantes sur des chemins réels (film d'histoire courte, mode Références à la main) : leur cause d'abord
    assert {"mots", "sections"} <= set(c.REGLES_A_BRANCHER)
    # vivantes sur un plan réel jugé « ok » (dsh3-14, a)
    assert {"nom", "fond_continu"} <= set(c.REGLES_A_BRANCHER)
    # produites par le générateur lui-même (revue b de dsh3-14) ; keep_moving : rien n'empêche le chat de l'écrire
    # (revue W2, 5)
    assert {"prefixe_tache", "plans", "is_A", "son_phrases", "keep_moving"} <= set(c.REGLES_A_BRANCHER)
    # celles que le générateur ne produit pas bloquent d'emblée ; locuteurs, resserrée sur la numérotation par film
    # (propriétaire, 09/10), ne refuse qu'un (Sx) qu'aucune personne du clip n'a
    assert {"longueur", "repliques", "locuteurs"} <= c.REGLES_BLOQUANTES


def test_depend_de_video_h3_repliques(c):
    """controle_h3 se sert du nom PRIVÉ video_h3._REPLIQUE_D : s'il disparaît, ce test le dit."""
    assert hasattr(c.video_h3, "_REPLIQUE_D"), (
        "video_h3._REPLIQUE_D a disparu : controle_h3._hors_repliques et _repliques en dépendent ; "
        "les faire pointer vers le nouveau nom")
    assert c.video_h3._REPLIQUE_D.split("a <d>[French] b</d> c") == ["a ", "<d>[French] b</d>", " c"]
    assert hasattr(c.video_h3, "_motif_nom"), "video_h3._motif_nom a disparu : controle_h3.controler en dépend"


def test_un_graphe_de_groupe_est_lu_clip_par_clip(c):
    g = {}
    for k, inv in enumerate(TOUR["invites"][:2]):
        for cle, nd in ref(c, inv)["graphe"].items():
            g["%d%s" % (k, cle)] = nd
    assert c.controler({"graphe": g, "latent_avant": ""}) == []
    g["110"]["inputs"]["prompt"] = g["110"]["inputs"]["prompt"].replace("N/A", "Soft lute music.")
    _un(c.controler({"graphe": g, "latent_avant": ""}), "§5", "clip 110 : non_diegetic_music")


# --- §1 : le mode et ses étiquettes -----------------------------------------------------------------------------

def test_pas_de_noeud_h3(c):
    _un(c.controler({"graphe": {"1": {"class_type": "UNETLoader", "inputs": {}}}}), "§1", "aucun nœud")


def test_invite_vide(c):
    _un(c.controler(maitre(c, "  ")), "§1", "invite vide")


def test_sujet_hors_du_ref2va(c):
    assert "§1" not in regles(c.controler(maitre(c, "[Shot 1] The shot begins from <Picture 1>.")))
    _un(c.controler(maitre(c, "[Shot 1] <Subject 1> walks.")), "§1", "<Subject 1> hors du Ref2VA")


def test_image_cle_absente(c):
    assert c.bloquantes(c.controler(maitre(c, "[Shot 1] From <Picture 1> to <Picture 2>.", images=2))) == []
    _un(c.controler(maitre(c, "[Shot 1] From <Picture 1> to <Picture 2>.", images=1)), "§1", "<Picture 2>")


# --- §3 bis : 9 images au plus ----------------------------------------------------------------------------------

def test_neuf_images_au_plus(c):
    assert "§3 bis" not in regles(c.controler(ref(c, BASE, images=9)))
    _un(c.controler(ref(c, BASE, images=10)), "§3 bis", "10 images")


# --- §3 : les six sections et leurs étiquettes ------------------------------------------------------------------

def test_section_absente(c):
    _un(c.controler(ref(c, BASE.replace("retention_analysis:", "retention:"))), "§3", "absente(s) : retention_analysis")


def test_sections_dans_le_desordre(c):
    s = BASE.replace("summary:", "@@").replace("retention_analysis:", "summary:").replace("@@", "retention_analysis:")
    _un(c.controler(ref(c, s)), "§3", "désordre")


def test_etiquette_non_definie(c):
    s = BASE.replace("only the flames and the people move.", "only the flames and <Subject 9> move.")
    _un(c.controler(ref(c, s, images=9)), "§3", "<Subject 9> utilisée sans définition")


def test_sujet_defini_jamais_decrit(c):
    s = BASE.replace("<Subject 5>, a heavy dark oak chest, stands", "a heavy dark oak chest stands")
    s = s.replace("As the camera turns, <Subject 5> drifts", "As the camera turns, the chest drifts")
    _un(c.controler(ref(c, s)), "§3", "<Subject 5> définie mais absente de detailed_description")


def test_une_fiche_declaree_absente_du_plan_est_dite_sans_bloquer(c):
    """video_h3 écrit « <Subject N>: … » sans « (appears in [Shot 1]) » pour une fiche que le plan ne nomme pas
    (W2, 09/10, règle restreinte) : ni sa ligne de garde ni la description ne sont des fautes ; un écart connu
    le dit (le gardien du phare, nommé autrement par le plan, s'y voit encore)."""
    s = BASE.replace("<Subject 5>, a heavy dark oak chest, stands", "a heavy dark oak chest stands")
    s = s.replace("As the camera turns, <Subject 5> drifts", "As the camera turns, the chest drifts")
    s = s.replace("<Subject 5> (appears in [Shot 1]): fully_preserved", "<Subject 5>: fully_preserved")
    fautes = c.controler(ref(c, s))
    assert c.bloquantes(fautes) == [], fautes
    _un(fautes, "§3", "<Subject 5> déclarée absente du plan")
    assert [f["niveau"] for f in fautes] == [c.ECART_CONNU]


def test_image_citee_sans_entree(c):
    _un(c.controler(ref(c, BASE, images=8)), "§3", "<Picture 9> mais 8 Picture")


def test_article_en_majuscule(c):
    s = BASE.replace("<Subject 5> is a heavy", "<Subject 5> is A heavy")
    _un(c.controler(ref(c, s)), "§3", "<Subject 5> is A")


def test_prefixe_de_tache(c):
    s = BASE.replace("[keyframe completion + reference generation]", "[keyframe generation]")
    _un(c.controler(ref(c, s)), "§3", "préfixe de tâche")


def test_marqueur_de_retention(c):
    s = BASE.replace("<Subject 5> (appears in [Shot 1]): fully_preserved", "<Subject 5> (appears in [Shot 1]): kept")
    _un(c.controler(ref(c, s)), "§3", "<Subject 5> doit avoir une ligne")


def test_marqueur_de_son(c):
    s = BASE.replace("<Subject 7> is a large", "<Audio 1> is the voice profile.\n<Subject 7> is a large")
    s = s.replace("<Subject 7> (appears", "<Audio 1> (voice): fully_preserved - x.\n<Subject 7> (appears")
    _un(c.controler(ref(c, s, sons=1)), "§3", "<Audio 1> doit avoir une ligne et un marqueur parmi fully_copy")
    s = s.replace("<Audio 1> (voice): fully_preserved", "<Audio 1> (voice): fully_copy")
    assert "<Audio 1>" not in json.dumps(c.controler(ref(c, s, sons=1)), ensure_ascii=False)


def test_longueur_de_la_description(c):
    s = BASE.replace("The whole shot is one continuous take;", "The whole shot is one continuous take; " + "slowly " * 200)
    _un(c.controler(ref(c, s)), "§3", "detailed_description de")


def test_les_gens_bougent_sans_marcher(c):
    fin = "while the flames keep moving and the people walk slowly through the room with natural steps."
    assert fin in BASE
    _un(c.controler(ref(c, BASE.replace(fin, "while the people keep moving."))), "§3", "without walking")
    assert c.controler(ref(c, BASE.replace(fin, "while the people keep moving, without walking."))) == []
    # à brancher (revue W2, 5) : le chat peut l'écrire de lui-même dans un plan de foule
    _dite_non_bloquante(c, c.controler(ref(c, BASE.replace(fin, "while the people keep moving."))), "keep_moving")


def test_parenthese_de_retention_facultative_pour_un_sujet_absent_seulement(c):
    """Revue W2, 4 : video_h3 omet « (appears in [Shot 1]) » pour une fiche que le plan ne nomme pas ; un sujet
    présent dans detailed_description garde sa parenthèse."""
    ligne = "<Subject 5> (appears in [Shot 1]): fully_preserved"
    tete, desc = BASE.split("detailed_description:", 1)
    assert ligne in tete and "<Subject 5>" in desc
    _un(c.controler(ref(c, BASE.replace(ligne, "<Subject 5>: fully_preserved"))), "§3", "<Subject 5> doit avoir une ligne")
    # le même sujet absent de detailed_description : la ligne sans parenthèse est lue
    absent = tete.replace(ligne, "<Subject 5>: fully_preserved") + "detailed_description:" + desc.replace(
        "<Subject 5>", "the chest")
    assert not [f for f in c.controler(ref(c, absent)) if f["cle"] == "retention"]


# --- Revue (b) de dsh3-14, 09/10 : ce que le générateur produit lui-même ne bloque pas ----------------------------

def _dite_non_bloquante(c, fautes, cle):
    assert cle in c.REGLES_A_BRANCHER and any(f["cle"] == cle for f in fautes), fautes
    assert c.bloquantes(fautes) == [], c.bloquantes(fautes)


def test_le_prefixe_audio_reference_du_studio_est_dit_sans_bloquer(c):
    """video_h3.sujets_des_fiches écrit « audio reference » dès qu'une voix ou le son du lieu part."""
    assert '["audio reference"] if voix_dites or son_lieu' in (RACINE / "sandbox-manager" / "video_h3.py").read_text(
        encoding="utf-8")
    s = BASE.replace("[keyframe completion + reference generation]",
                     "[keyframe completion + reference generation + audio reference]")
    _dite_non_bloquante(c, c.controler(ref(c, s)), "prefixe_tache")


def test_le_shot_1_cite_dans_un_tour_a_gros_plan_est_dit_sans_bloquer(c):
    """tour360._invite_clip, coupe vers un gros plan, une personne qui n'était pas dans le clip d'avant : « In [Shot 1]
    <Subject N> … » vient après l'ouverture [Shot 1] et avant [Shot 2]."""
    assert '"In [Shot 1] %s %s, standing still' in (RACINE / "sandbox-manager" / "tour360.py").read_text(
        encoding="utf-8")
    groupe = TOUR["invites"][1]
    s = groupe.replace("The person already in view slows down",
                       "In [Shot 1] <Subject 2> slows down, standing still. The person already in view slows down")
    _dite_non_bloquante(c, c.controler(ref(c, s, images=3)), "plans")


def test_une_piece_du_chat_en_majuscule_est_dite_sans_bloquer(c):
    """tour360._invite_clip écrit « <Subject 1> is %s » avec la pièce rendue par le chat, sans _minuscule."""
    s = BASE.replace("<Subject 1> is the great hall", "<Subject 1> is The great hall")
    _dite_non_bloquante(c, c.controler(ref(c, s)), "is_A")


def test_l_ambiance_d_un_maitre_de_cinq_plans_est_dite_sans_bloquer(c):
    """video_h3.texte_maitre fait une phrase par ambiance de plan : cinq ambiances, cinq phrases."""
    plans = [dict(p, ambiance=a) for p, a in zip(MAITRE["plans"] * 5, ("Crickets chirping", "Waves crash",
                                                                       "Wind blows", "A door creaks", "Rain falls"))]
    son = c.video_h3.texte_maitre(plans)["ambiance"]
    s = BASE.replace("Log fires crackle softly in the hearths; the quiet echo of a large stone hall.", son)
    _dite_non_bloquante(c, c.controler(ref(c, s)), "son_phrases")


def test_aucun_nom_de_fiche(c):
    assert c.controler(ref(c, BASE), noms=["Leila"]) == []
    s = BASE.replace("there is only one <Subject 2>", "there is only one Leila")
    _un(c.controler(ref(c, s), noms=["Leila"]), "§3", "« Leila »")
    # dans une réplique, le nom est dit mot pour mot : pas une faute
    s = BASE.replace("the lips stay closed;", "<Subject 2> (S1) says, <d>[French] Leila !</d>;")
    assert "§3" not in regles(c.controler(ref(c, s), noms=["Leila"]))


def test_un_nom_se_cherche_en_mot_entier(c):
    s = BASE.replace("there is only one <Subject 2>", "there is only one leopard")     # même nombre de mots
    assert c.controler(ref(c, s), noms=["Leo"]) == []
    _un(c.controler(ref(c, s.replace("leopard", "Leo")), noms=["Leo"]), "§3", "« Leo »")
    # accents facultatifs, comme video_h3._motif_nom : « Lea » pour « Léa »
    _un(c.controler(ref(c, s.replace("leopard", "Lea")), noms=["Léa"]), "§3", "« Léa »")


# --- §3 bis : chaque élément nommé a sa carte (skill, 06/10 ; idée 5 de Director-Studio) -----------------------

def test_un_element_nomme_sans_carte_est_une_faute(c):
    assert "bench" in BASE
    # le banc a une image (sa carte) : rien à redire
    assert c.controler(ref(c, BASE), elements=[{"nom": "the bench", "image": True}]) == []
    # sans image : faute, le nom cherché sans son article
    f = c.controler(ref(c, BASE), elements=[{"nom": "a bench", "image": False}])
    _un(f, "§3 bis", "« bench » nommé sans carte")
    # pas encore branchée (point 5 à sa cause d'abord) : une faute dite, non bloquante
    assert c.fautes_franches(f) and c.a_brancher(f) and not c.bloquantes(f)
    # un nom seul vaut « sans image » ; un élément que le texte ne nomme pas n'est pas une faute
    _un(c.controler(ref(c, BASE), elements=["bench"]), "§3 bis", "« bench »")
    assert c.controler(ref(c, BASE), elements=["bookshelf"]) == []
    # pas un mot dans un autre (« benchmark » n'est pas « bench ») et hors des répliques
    assert c.controler(ref(c, BASE.replace("bench", "benchmark")), elements=["bench"]) == []
    # en base-en (images clés), un objet se nomme en mots : la règle ne vaut qu'en Ref2VA (skill §1)
    assert "§3 bis" not in regles(c.controler(maitre(c), elements=["lantern"]))


# Cas connu mauvais (revue 09/10, N1) : l'ancien _ARTICLE finissait par \s* et mangeait le début d'un nom sans
# article (« lantern » -> « ntern », « Laura » -> « ura », « desk » -> « k »).
@pytest.mark.parametrize("nom, mot", [("lantern", "lantern"), ("Laura", "Laura"), ("desk", "desk"),
                                      ("Atom", "Atom"), ("l'épée", "épée"), ("the lantern", "lantern"),
                                      ("an oak desk", "oak desk")])
def test_un_nom_sans_article_garde_ses_lettres(c, nom, mot):
    s = BASE.replace("there is only one <Subject 2>", "there is only one %s" % mot)
    _un(c.controler(ref(c, s), elements=[{"nom": nom, "image": False}]), "§3 bis", "« %s » nommé sans carte" % mot)


def test_atom_n_est_pas_tom(c):
    s = BASE.replace("there is only one <Subject 2>", "there is only one Tom")
    assert "§3 bis" not in regles(c.controler(ref(c, s), elements=["Atom"]))
    s = BASE.replace("there is only one <Subject 2>", "there is only one Atom")
    assert "§3 bis" not in regles(c.controler(ref(c, s), elements=["Tom"]))


def test_une_etiquette_n_est_pas_un_element(c):
    """Un élément « a picture » ou « subject » sans carte ne se trouve pas dans <Picture 2> / <Subject 1>, qui
    restent dans le texte ; dit en mots (« a picture on the wall »), il est une faute."""
    assert "<Picture 2>" in BASE and "<Subject 1>" in BASE and not re.search(r"(?<!<)\bpicture\b", BASE, re.I)
    assert "§3 bis" not in regles(c.controler(ref(c, BASE), elements=["a picture", "subject"]))
    s = BASE.replace("there is only one <Subject 2>", "there is only one picture")
    _un(c.controler(ref(c, s), elements=["a picture"]), "§3 bis", "« picture » nommé sans carte")


def test_un_element_se_cherche_comme_un_nom(c):
    """N3 : accents facultatifs (video_h3._motif_nom, comme le correctif 8) et pluriel simple -s / -es."""
    s = BASE.replace("there is only one <Subject 2>", "there is only one epee")
    _un(c.controler(ref(c, s), elements=["épée"]), "§3 bis", "« épée »")
    for pluriel, nom in (("lanterns", "lantern"), ("boxes", "box")):
        s = BASE.replace("there is only one <Subject 2>", "there are two %s" % pluriel)
        _un(c.controler(ref(c, s), elements=[nom]), "§3 bis", "« %s » nommé sans carte" % nom)


def test_un_element_sans_debut_n_est_pas_suppose_visible(c):
    """N3 : sans `debut`, rien ne dit qu'il est sur l'image de départ : il lui faut une carte."""
    plan = {"elements": [{"nom": "a lantern"}, {"nom": "a desk", "debut": "  "},
                         {"nom": "a chair", "debut": "by the window"}]}
    assert [e["image"] for e in c.elements_du_plan(plan)] == [False, False, True]


def test_elements_du_plan_d151(c):
    """d151, plan 1 : la lanterne, hors champ au début et sans fiche, n'a aucune image ; le gardien a sa fiche ;
    l'escalier est sur l'image de départ."""
    plan = MAITRE["plans"][0]
    els = c.elements_du_plan(plan, [f["nom"] for f in MAITRE["fiches"]])
    assert [(e["nom"], e["image"]) for e in els] == [
        ("le vieux gardien de phare", True), ("a lantern", False), ("the spiral staircase", True)]
    # sans image de départ, seul ce qui a sa fiche a une image
    assert [e["image"] for e in c.elements_du_plan(plan, [f["nom"] for f in MAITRE["fiches"]], depart=False)] == [
        True, False, False]


# --- §2 : les plans datés ---------------------------------------------------------------------------------------

DEUX = "[Shot 1] A wide shot from <Picture 1>. [Shot 2] At 00:03.500, the camera cuts to a close-up."


def test_plans_dates_et_croissants(c):
    assert c.bloquantes(c.controler(maitre(c, DEUX))) == []
    _un(c.controler(maitre(c, DEUX.replace("[Shot 2] At 00:03.500,", "[Shot 2]"))), "§2", "sans « At")
    _un(c.controler(maitre(c, DEUX.replace("[Shot 1]", "[Shot 1] At 00:01.000,"))), "§2", "[Shot 1] porte une date")
    _un(c.controler(maitre(c, DEUX + " [Shot 3] At 00:02.000, back.")), "§2", "pas après le plan d'avant")
    _un(c.controler(maitre(c, DEUX.replace("[Shot 2]", "[Shot 3]"))), "§2", "[Shot 3] vient en 2e position")


# --- §4 : la caméra ---------------------------------------------------------------------------------------------

def test_camera_sans_degres(c):
    s = BASE.replace("The camera pans right with large amplitude at slow speed,", "The camera pans 60° right,")
    _un(c.controler(ref(c, s)), "§4", "degrés")
    s = BASE.replace("at slow speed,", "at slow speed without moving forward,")
    _un(c.controler(ref(c, s)), "§4", "without moving forward")


# --- §5 : répliques, son, musique, durée ------------------------------------------------------------------------

def test_fond_sonore_continu(c):
    s = BASE.replace("Log fires crackle softly in the hearths;", "A quiet room tone;")
    _un(c.controler(ref(c, s)), "§5", "room tone")


def test_fond_sonore_trop_long(c):
    son = "Log fires crackle softly in the hearths; the quiet echo of a large stone hall."
    _un(c.controler(ref(c, BASE.replace(son, "Fire crackles. " * 5))), "§5", "en 5 phrases")


def test_musique_dans_un_tour(c):
    s = BASE.replace("non_diegetic_music:\nN/A", "non_diegetic_music:\nSoft lute music.")
    assert "§5" not in regles(c.controler(ref(c, s), tour=False))
    _un(c.controler(ref(c, s), tour=True), "§5", "non_diegetic_music doit rester N/A")


def test_repliques(c):
    bon = BASE.replace("the lips stay closed;", "<Subject 2> (S1) says, <d>[English] Here.</d>;")
    assert c.controler(ref(c, bon)) == []
    _un(c.controler(ref(c, bon.replace("</d>", ""))), "§5", "<d> et </d>")
    _un(c.controler(ref(c, bon.replace("[English] ", ""))), "§5", "sans [Langue]")
    _un(c.controler(ref(c, bon.replace("(S1)", "(S2)"))), "§5", "S1 à S1 sans trou")
    # sans nombre de personnes (invite à la main, tour) : S1, S2… sans trou, et le trou bloque
    trou = c.controler(ref(c, bon.replace("(S1)", "(S2)")))
    assert [f["cle"] for f in trou] == ["locuteurs"] and c.bloquantes(trou) == trou
    assert {f["cle"] for f in c.controler(ref(c, bon.replace("[English] ", "")))} == {"repliques"}


def test_locuteurs_numerotes_par_film(c):
    """Propriétaire, 09/10 : video_h3.balises_paroles donne à chaque personne le même (Sx) dans tous les plans ; un
    clip à deux personnes où seule la seconde parle porte (S2) seul. Seul un (Sx) au-delà des personnes du clip bloque."""
    bon = BASE.replace("the lips stay closed;", "<Subject 2> (S1) says, <d>[English] Here.</d>;")
    assert c.controler(ref(c, bon.replace("(S1)", "(S2)")), personnes=2) == []
    trop = c.controler(ref(c, bon.replace("(S1)", "(S3)")), personnes=2)
    assert [f["cle"] for f in trop] == ["locuteurs"] and c.bloquantes(trop) == trop
    _un(trop, "§5", "S3 : le film n'a que 2 personne(s)")
    assert [f["cle"] for f in c.controler(ref(c, bon), personnes=0)] == ["locuteurs"]


def test_duree_sur_la_grille(c):
    assert c.controler(ref(c, BASE, longueur=141)) == []
    _un(c.controler(ref(c, BASE, longueur=125)), "§5", "grille du modèle")


def test_apercu_du_tour_hors_grille_est_un_ecart_connu(c):
    for n in c.tour360_chaine.APERCU["longueurs"]:
        f = c.controler(ref(c, BASE, longueur=n))
        assert c.bloquantes(f), n                                # sans le drapeau : faute
        f = c.controler(ref(c, BASE, longueur=n), apercu=True)
        assert f and not c.bloquantes(f) and "APERCU" in f[0]["quoi"], (n, f)
    # le drapeau n'excuse que la longueur : une longueur sur la grille ne dit rien
    assert c.controler(ref(c, BASE, longueur=141), apercu=True) == []
    # N2 : il n'excuse que les longueurs d'APERCU ; 125, hors grille et hors aperçu, reste une faute
    assert 125 not in c.tour360_chaine.APERCU["longueurs"]
    _un(c.bloquantes(c.controler(ref(c, BASE, longueur=125), apercu=True)), "§5", "grille du modèle")



# --- Point 5 (dsh3-14, 09/10) : les objets à qui il faut une carte -----------------------------------------------

def test_objets_requis_lanterne_en_main_et_capsule_hors_champ(c):
    """Q1 : nommé dans le texte, sans fiche, pas à l'image au début (elements_du_plan). d151 : la lanterne hors champ
    au plan 1 en demande une, tenue en main au plan 2 non. La capsule de 07de22 et de 661320, plan 1, hors champ au
    début (film vivant, lu le 09/10 ; la fixture ne garde pas les débuts) : requise, une fois son nom unifié
    (étape 0) ; avant, son nom n'était pas celui du texte et rien ne la trouvait."""
    nuit = json.loads((FIXTURES / "films_nuit_0810.json").read_text(encoding="utf-8"))
    d151 = next(f for i, f in nuit.items() if i.startswith("d151"))
    fiches = [f["nom"] for f in d151["fiches"]]
    assert c.objets_requis(d151["plans"], fiches) == [(1, "a lantern")]
    assert c.objets_requis(d151["plans"][1:], fiches) == []
    auto = json.loads((FIXTURES / "films_auto_plans.json").read_text(encoding="utf-8"))["films"]
    for prefixe, capsule in (("07de22", "the capsule"), ("661320", "the silver capsule")):
        f = auto[next(i for i in auto if i.startswith(prefixe))]
        fiches = [x["nom"] for x in f["fiches"]]
        plans = [dict(p, elements=[dict(e, debut="off-frame") if "capsule" in e["nom"] else e
                                   for e in p.get("elements") or []]) for p in f["plans"]]
        assert not any(k == 1 and "capsule" in n for k, n in c.objets_requis(plans, fiches))
        unifies, _u, _r = c.video_h3.unifier_noms_d_objets(plans, fiches)
        assert (1, capsule) in c.objets_requis(unifies, fiches)


def test_un_objet_seulement_dans_une_replique_ou_une_fiche_n_est_pas_requis(c):
    plan = {"image_paroles": "Medium shot. Leila says « Where is the key? » and the pixel robot nods.",
            "elements": [{"nom": "the key", "debut": "off-frame"}, {"nom": "Pixel", "debut": "off-frame"}]}
    assert c.objets_requis([plan], ["Pixel"]) == []
    assert c.objets_requis([dict(plan, image_paroles="Medium shot. Leila finds the key.")], ["Pixel"]) == [
        (1, "the key")]


# --- I3 (dsh3-14, 10/10) : doublons d'objet des clips à image de départ, à brancher -------------------------------

# Le maître du film c2cff (984f186d), début de sa description : la lampe a sa ligne de mise en place, puis la phrase
# du plan la replace (« …and the white dome pendant lamp in the foreground on the right, unlit »).
C2CFF = ("[Shot 1] Live-action, cinematic. The shot begins from <Picture 1>, preserving its people, their appearance, "
         "the setting and the composition: Medium shot. At night as night falls over the sea. The elderly man with "
         "white beard shown in <Picture 1> : on the wooden spiral staircase shown in <Picture 1> on the left, "
         "standing facing right, holding the dark bronze candle lantern shown in <Picture 1> in his left hand, held "
         "upright by its handle, lit with a flame inside. The dark bronze candle lantern : in his left hand, held "
         "upright by its handle, lit with a flame inside. The white dome pendant lamp shown in <Picture 1> : in the "
         "foreground on the right, unlit. Medium shot. The camera follows the moving subject in a tracking shot "
         "with small amplitude at slow speed. The elderly man with white beard holds the dark bronze candle lantern "
         "in his left hand, with the white dome pendant lamp in the foreground on the right, unlit.")
# Le clip 3e1c3042 (maître 7b0ec7ce) : « Close-up. » au milieu du plan, sans coupe ni verbe de caméra.
CAPSULE = ("[Shot 1] Wide shot, night, starry garden. The camera follows the moving subject in a tracking shot. The "
           "girl with light brown hair shown in <Picture 1> stands centre background facing camera, a closed silver "
           "capsule in foreground. She walks forward, stops facing it. Close-up. She grips the lid, opens it, rests "
           "her hand by her side.")


def _base_en(desc):
    return BASE_EN.replace(BASE_EN.split("integrated_multimodal_description: ")[1].split("\n\n")[0], desc)


def _cles(fautes, cle):
    return [f for f in fautes if f["cle"] == cle]


def test_i3_objet_replace_apres_sa_mise_en_place(c):
    fautes = c.controler(maitre(c, _base_en(C2CFF)))
    vues = _cles(fautes, "objet_redecrit")
    assert len(vues) == 1 and "white dome pendant lamp" in vues[0]["quoi"] and "1 fois" in vues[0]["quoi"]
    assert vues[0]["niveau"] == "faute" and vues[0] in c.a_brancher(fautes) and not c.bloquantes(fautes)
    # le nom seul, sans place (« holding the dark bronze candle lantern in his left hand ») ne compte pas ;
    # « it » et « the same … » non plus
    sans = C2CFF.replace("with the white dome pendant lamp in the foreground on the right, unlit", "near it")
    assert _cles(c.controler(maitre(c, _base_en(sans))), "objet_redecrit") == []
    meme = C2CFF.replace("with the white dome pendant lamp in", "with the same lamp in")
    assert _cles(c.controler(maitre(c, _base_en(meme))), "objet_redecrit") == []


def test_i3_objet_replace_apres_une_coupe_datee_passe(c):
    """Un nouveau plan se décrit : replacer l'objet après « [Shot 2] At … » est la règle."""
    coupe = C2CFF.replace(" Medium shot. The camera follows", " [Shot 2] At 00:02.583, the camera cuts to a new "
                          "shot. Medium shot. The camera follows")
    assert _cles(c.controler(maitre(c, _base_en(coupe))), "objet_redecrit") == []


def test_i3_objet_redecrit_seulement_avec_une_image_cle(c):
    """Ni en T2VA (pas d'image de départ) ni en Ref2VA (les objets y sont des <Subject N>)."""
    t2va = _base_en(C2CFF).split("\n\n", 1)[1].replace("<Picture 1>", "the sea")
    assert _cles(c.controler(maitre(c, t2va, images=0)), "objet_redecrit") == []


def test_i3_une_personne_n_est_pas_un_objet(c):
    """« The elderly man with white beard shown in <Picture 1> », replacé ensuite : la règle des personnes est
    ailleurs (PERSONNAGE_FAUX, juge)."""
    texte = C2CFF + " The elderly man with white beard stands in the foreground on the left."
    assert all("man" not in f["quoi"] for f in _cles(c.controler(maitre(c, _base_en(texte))), "objet_redecrit"))


def test_i3_taille_de_plan_sans_coupe(c):
    fautes = c.controler(maitre(c, _base_en(CAPSULE)))
    vues = _cles(fautes, "taille_sans_coupe")
    assert len(vues) == 1 and "Close-up" in vues[0]["quoi"] and vues[0] in c.a_brancher(fautes)
    # un verbe de caméra qui change la taille, ou une coupe datée : rien à redire
    pousse = CAPSULE.replace("Close-up.", "The camera pushes in. Close-up.")
    assert _cles(c.controler(maitre(c, _base_en(pousse))), "taille_sans_coupe") == []
    coupe = CAPSULE.replace("Close-up.", "[Shot 2] At 00:02.500, the camera cuts to a new shot. Close-up.")
    assert _cles(c.controler(maitre(c, _base_en(coupe))), "taille_sans_coupe") == []
    # la même taille redite (« Medium shot. … Medium shot. » des maîtres d'aujourd'hui) : rien à redire
    assert _cles(c.controler(maitre(c, _base_en(C2CFF))), "taille_sans_coupe") == []
    # un verbe de caméra qui ne change pas la taille (« tilts up ») ne la justifie pas
    penche = CAPSULE.replace("Close-up.", "The camera tilts up. Close-up.")
    assert len(_cles(c.controler(maitre(c, _base_en(penche))), "taille_sans_coupe")) == 1
