"""Les règles numérotées du Studio vidéo (30/09), rejouées sur les défauts de l'audit.

Demande du propriétaire : « add a reviewer that say for each clip that rule n° 1 to xx are
followed ». Chaque test part d'un défaut VU dans les deux films du 30/09 (PLAN.md, audit)
et vérifie que la règle le signale.
"""
import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def r(sandbox):
    return sandbox.regles


def el(nom, debut, fin="", mouvement="none"):
    return {"nom": nom, "debut": debut, "mouvement": mouvement, "fin": fin or debut}


LEILA = {"id": "l1", "nom": "Leila", "genre": "personne", "description": "girl", "voix": None}
MARC = {"id": "m1", "nom": "Marc", "genre": "personne", "description": "boy", "voix": None}
KITE = {"id": "k1", "nom": "yellow kite", "genre": "objet", "description": "kite", "voix": None}


def test_les_regles_sont_numerotees_par_etape(r):
    assert [n for n, _, _ in r.REGLES] == list(range(19))
    assert r.NUMEROS == {"texte": [0, 1, 2, 3, 4, 5, 13, 14, 18], "depart": [6, 7, 8, 16], "clip": [9, 10, 11, 12, 15, 17]}
    assert r.AVANT_TOURNAGE == [0, 1, 2, 3, 4, 5, 13, 14, 18, 6, 7, 8, 16]


def test_une_sequence_jointe_garde_son_premier_cadrage_seulement(r):
    """Film 5 relancé, 04/10 : une séquence (plusieurs plans du découpage joints) disait « wide shot »
    puis « close-up » ; la règle 18 la refusait à chaque fois."""
    t = r.video_h3.un_seul_cadrage("Wide shot, night. Leila walks to the capsule. Close-up. She grips the lid. "
                                   "Medium shot of Leila smiling. Wide shot, hill. She says <d>Close-up now!</d>")
    assert t == ("Wide shot, night. Leila walks to the capsule. She grips the lid. Leila smiling. "
                 "Wide shot, hill. She says <d>Close-up now!</d>"), t
    assert r.regle_un_cadrage({"image_paroles": t})["ok"]


def test_un_plan_n_a_qu_un_cadrage(r):
    """Film 5, 04/10, plan 2 : « Wide shot. … Medium shot. » dans un seul plan, sans [Shot N]."""
    deux = r.regle_un_cadrage({"image_paroles": "Wide shot. Leila walks to the capsule. Medium shot. Leila crouches."})
    assert deux["ok"] is False and "wide shot" in deux["pourquoi"] and "medium shot" in deux["pourquoi"]
    assert r.regle_un_cadrage({"image_paroles": "Wide shot. Leila says « Medium shot, please. »"})["ok"] is True


def _ecoute(r, texte, elements=None):
    plan = {"image_paroles": texte, "ambiance": "", "enchainement": "coupe",
            "elements": elements if elements is not None else
            [el("Leila", "foreground, centre"), el("Marc", "off-frame", "foreground, right", "walks in and stops")]}
    return r.regles_texte([plan], {"ok": True, "problemes": []}, [LEILA, MARC])[0][14]


def test_regle_14_qui_ecoute_reagit(r):
    """Campus, plan 1, 01/10, quatre graines : Tyler parle, Leila garde les yeux sur la carte.
    Le texte ne disait rien d'elle après la réplique."""
    x = _ecoute(r, "In a medium shot, Leila stands at the centre holding the map. Marc walks in, stops at "
                   "the right, facing left towards Leila, and says, amused: « Hey, are you lost? »")
    assert x["ok"] is False and "Leila" in x["pourquoi"] and "Marc" in x["pourquoi"]


@pytest.mark.parametrize("apres", [
    "Leila looks up from the map and turns her head towards him.",
    "Leila keeps reading without looking at him.",
    "Leila answers: « A little. »",
])
def test_regle_14_la_reaction_ou_l_absence_voulue_passent(r, apres):
    x = _ecoute(r, "Leila stands at the centre holding the map. Marc walks in, stops at the right, facing "
                   "Leila, and says: « Hey, are you lost? » " + apres)
    assert x["ok"] is True, x


def test_regle_14_ne_s_applique_qu_a_un_dialogue_entre_presents(r):
    seul = _ecoute(r, "Leila looks at the map and says: « Where am I? »", [el("Leila", "foreground, centre")])
    assert seul["ok"] is None
    sans = _ecoute(r, "Leila looks at the map. Marc walks in and stops at the right.")
    assert sans["ok"] is None


@pytest.mark.parametrize("texte", [
    # Campus, plan 1, 01/10 : la phrase même qui a fait traverser puis tourner Tyler.
    "Tyler walks in from off-frame at the left, stops in the foreground at the right, facing left.",
    "Tyler comes in from the right and stops beside Leila.",
    "Marc walks past Leila and stops at the left.",
    "Lea passes in front of James, then sits down.",
    "Marc crosses the frame and stops at the bench.",
])
def test_regle_13_le_trajet_d_un_personnage_n_est_pas_ecrit(r, texte):
    """Propriétaire, 01/10 : « simply say the start and the end pose and leave H3 free to execute »."""
    plan = {"image_paroles": texte, "ambiance": "", "enchainement": "coupe", "elements": []}
    x = r.regles_texte([plan], {"ok": True, "problemes": []}, [LEILA, MARC])[0]
    assert x[13]["ok"] is False and "Trajet" in x[13]["pourquoi"]


def test_regle_13_le_depart_et_l_arrivee_seuls_passent(r):
    """Le départ et l'arrivée, sans chemin ; le trajet d'un objet (PHYSIQUE l'exige) et
    une réplique qui dit « left » ne comptent pas. Le trajet dans le tableau, si."""
    plan = {"image_paroles": "Tyler walks in and stops in the foreground at the right, facing left towards "
                             "Leila. The only ball rolls from the left and stops against the wall. "
                             "Leila says: « I came from the left side of campus. »",
            "ambiance": "", "enchainement": "coupe",
            "elements": [el("Tyler", "off-frame", "foreground, right, facing left", "walks in and stops")]}
    x = r.regles_texte([plan], {"ok": True, "problemes": []}, [LEILA, MARC])[0]
    assert x[13]["ok"] is True, x[13]
    plan["elements"] = [el("Tyler", "off-frame", "foreground, right", "walks in from the left, stops")]
    x = r.regles_texte([plan], {"ok": True, "problemes": []}, [LEILA, MARC])[0]
    assert x[13]["ok"] is False and "from the left" in x[13]["pourquoi"]


def test_regle_1_un_present_absent_du_texte(r):
    """Parc, plan 1 : Marc au tableau, absent du texte, absent de l'image."""
    plan = {"image_paroles": "Leila holds the yellow kite.", "ambiance": "", "enchainement": "coupe",
            "elements": [el("Leila", "foreground, centre"), el("Marc", "background, left"),
                         el("the yellow kite", "held by Leila")]}
    x = r.regles_texte([plan], {"ok": True, "problemes": []}, [LEILA, MARC, KITE])[0]
    assert x[1]["ok"] is False and "Marc" in x[1]["pourquoi"] and "kite" not in x[1]["pourquoi"]


def test_regle_0_le_francais_qui_reste(r):
    plan = {"image_paroles": "La petite librairie est dans le fond, avec une étagère.", "ambiance": "",
            "enchainement": "coupe", "elements": []}
    x = r.regles_texte([plan], {"ok": True, "problemes": []}, [])[0]
    assert x[0]["ok"] is False and x[1]["ok"] is None


def test_regle_2_une_remarque_bloquante_restee(r):
    """Parc, plan 2 : la remarque bloquante et la correction ratée, tournées quand même."""
    plans = [{"image_paroles": "A.", "ambiance": "", "enchainement": "coupe", "elements": []}] * 2
    x = r.regles_texte(plans, {"ok": False, "problemes": [{"plan": 2, "quoi": "deux actions"}]}, [])
    assert x[0][2]["ok"] is True and x[1][2] == {"ok": False, "pourquoi": "deux actions"}
    assert r.regles_texte(plans, {"ok": None}, [])[0][2]["ok"] is None


def test_regle_3_deux_personnages_au_meme_endroit(r):
    """Librairie, plan 3 : James et Léa tous deux « foreground, left »."""
    lea = dict(LEILA, id="lea", nom="Léa")
    james = dict(MARC, id="ja", nom="James")
    plan = {"image_paroles": "James and Léa stand.", "ambiance": "", "enchainement": "coupe",
            "elements": [el("James", "in the foreground, left, standing"), el("Léa", "in the foreground, left")]}
    x = r.regles_texte([plan], {"ok": True, "problemes": []}, [lea, james])[0]
    assert x[3]["ok"] is False and "James et Léa" in x[3]["pourquoi"]
    plan["elements"][1] = el("Léa", "in the background, right")
    assert r.regles_texte([plan], {"ok": True, "problemes": []}, [lea, james])[0][3]["ok"] is True


def test_regle_4_chaque_locuteur_a_sa_voix_dans_sa_langue(r):
    """Décision du 30/09 : « all speaker is created with a profile before hand including
    its voice in the appropriate language ». Aucune fiche des deux films n'avait de voix."""
    plan = {"image_paroles": "Leila looks up. Marc points and says : « Il vole ! »", "ambiance": "",
            "enchainement": "coupe", "elements": []}
    regle = lambda fiches, langues=None: r.regle_voix(plan, fiches, langues or {}, "French")
    x = regle([LEILA, MARC])
    assert x["ok"] is False and "Marc n'a pas de voix" in x["pourquoi"]
    marc = dict(MARC, voix={"source": "generee", "duree_s": 5.0})
    assert "n'est pas notée" in regle([LEILA, marc])["pourquoi"]
    marc["voix"]["langue"] = "English"
    x = regle([LEILA, marc])
    assert x["ok"] is False and "Marc parle français, sa voix est en anglais" in x["pourquoi"]
    assert regle([LEILA, marc], {"m1": "English"})["ok"] is True
    marc["voix"]["langue"] = "French"
    assert regle([LEILA, marc]) == {"ok": True, "pourquoi": ""}
    # La marque de langue d'une réplique l'emporte.
    plan["image_paroles"] = "Marc says : « [English] It flies! »"
    assert "parle anglais" in regle([LEILA, marc])["pourquoi"]
    # Personne de nommé, ou un nom sans fiche.
    plan["image_paroles"] = "« Il vole ! »"
    assert "aucun personnage de fiche n'est nommé" in regle([LEILA, marc])["pourquoi"]
    plan.update(image_paroles="Tom says : « Il vole ! »", elements=[el("Tom", "left")])
    assert "Tom n'a pas de fiche de personne" in regle([LEILA, marc])["pourquoi"]
    # Revue du 30/09 : un nom du tableau sans verbe de parole ne vole pas la réplique.
    plan.update(image_paroles="The yellow kite dips. Marc shouts « Il vole ! »",
                elements=[el("the yellow kite", "sky"), el("Marc", "left")])
    assert regle([LEILA, marc, KITE])["ok"] is True
    # La voix qui ne part pas avec ce plan (mode première image, ou au-delà de trois).
    plan["image_paroles"] = "Marc says : « Il vole ! »"
    assert "ne part pas avec ce plan" in r.regle_voix(plan, [LEILA, marc], {}, "French", envoyees=set())["pourquoi"]
    assert r.regle_voix(plan, [LEILA, marc], {}, "French", envoyees={"m1"})["ok"] is True
    # Pas de réplique : sans objet.
    plan["image_paroles"] = "Leila runs."
    assert regle([LEILA])["ok"] is None


def test_regle_4_une_suite_sans_fiche_part_sans_voix(r):
    """Parc, plan 3 : « Ils volent ! » dans une suite, dit d'un timbre inventé. Depuis le
    30/09, une suite garde ses fiches et ses voix quand elles tiennent avec la dernière
    image ; sinon (envoyees vide) la faute reste."""
    marc = dict(MARC, voix={"source": "generee", "duree_s": 5.0, "langue": "French"})
    plan = {"image_paroles": "Marc says : « Il vole ! »", "ambiance": "", "enchainement": "suite", "elements": []}
    x = r.regle_voix(plan, [marc], {}, "French", envoyees=set())
    assert x["ok"] is False and "ne part pas avec ce plan (plan « suite »" in x["pourquoi"]
    assert r.regle_voix(plan, [marc], {}, "French", envoyees={"m1"})["ok"] is True


def test_qui_parle_suit_la_regle_d_attribution(r):
    t = "Léa smiles. James turns to Léa and says « Of course. » She answers « Merci. »"
    assert r.qui_parle(t, ["Léa", "James"]) == [("Of course.", 1, None), ("Merci.", 0, None)]
    assert r.qui_parle("« Hi. »", ["Léa"]) == [("Hi.", None, None)]
    assert r.qui_parle("Lea says « Hi. »", ["Léa"]) == [("Hi.", 0, None)]
    assert r.qui_parle("Tom asks « Hi? »", ["Léa"], ["Tom"]) == [("Hi?", None, "Tom")]


def test_position_ignore_le_regard_et_la_main(r):
    """Revue du 30/09 : « facing left » ou « right hand » n'est pas une place du cadre."""
    assert r.position("in the foreground, right, facing left") == ("foreground", "right")
    assert r.position("background, centre, kite in her left hand") == ("background", "centre")


def test_regle_5_rien_n_est_cree_deux_fois(r):
    """Présent au début ET « enters » : le modèle le dessine deux fois (Léa, librairie)."""
    plan = {"image_paroles": "Léa enters through the door and stops.", "ambiance": "", "enchainement": "coupe",
            "elements": [el("Léa", "in the foreground, left")]}
    x = r.regle_deux_fois([plan], 1)
    assert x["ok"] is False and "Léa est déjà à l'image au début" in x["pourquoi"]
    plan["elements"] = [el("Léa", "off-frame", "in the foreground, left")]
    assert r.regle_deux_fois([plan], 1)["ok"] is True
    # Le mot d'une réplique n'est pas une action.
    plan.update(image_paroles="Léa says « It appears now. »", elements=[el("Léa", "in the foreground, left")])
    assert r.regle_deux_fois([plan], 1)["ok"] is True


@pytest.mark.parametrize("texte", ["Léa walks into the room.", "Léa comes back to the counter.",
                                   "Léa reappears behind the shelf.", "Léa runs in.", "Léa is back.",
                                   "James waits. She enters the shop."])
def test_regle_5_les_entrees_que_la_revue_a_trouvees(r, texte):
    """Revue du 30/09 : seules « enters » et « walks in » étaient lues ; le pronom échappait."""
    plan = {"image_paroles": texte, "ambiance": "", "enchainement": "suite",
            "elements": [el("Léa", "in the foreground, left"), el("James", "background, right")]}
    x = r.regle_deux_fois([plan], 1)
    assert x["ok"] is False and ("Léa" in x["pourquoi"] or "James" in x["pourquoi"])


def test_regle_5_revenir_dans_le_cadre_n_est_pas_entrer(r):
    """Film parc2, 30/09 : « walks back to the middle ground » est un déplacement."""
    plan = {"image_paroles": "Marc picks up the kite, walks back to the middle ground, centre, and stops.",
            "ambiance": "", "enchainement": "suite",
            "elements": [el("Marc", "background, right"), el("the kite", "on the grass")]}
    assert r.regle_deux_fois([plan], 1)["ok"] is True
    plan["image_paroles"] = "Marc walks back into the shop."
    assert r.regle_deux_fois([plan], 1)["ok"] is False


def test_regle_5_un_second_exemplaire_et_une_entree_sans_nom(r):
    plan = {"image_paroles": "A second Léa walks up.", "ambiance": "", "enchainement": "coupe",
            "elements": [el("Léa", "in the foreground, left")]}
    assert "un second Léa" in r.regle_deux_fois([plan], 1)["pourquoi"]
    plan["image_paroles"] = "She enters the shop."
    assert "par un pronom" in r.regle_deux_fois([plan], 1)["pourquoi"]


def test_regle_5_une_action_refaite_au_plan_suivant(r):
    """Revue du 30/09 : le cerf-volant retombe une seconde fois, coupe ou suite."""
    p1 = {"image_paroles": "The kite falls.", "enchainement": "coupe",
          "elements": [el("kite", "sky", "on the grass", "falls down to the grass")]}
    for enchainement in ("coupe", "suite"):
        p2 = {"image_paroles": "The kite falls.", "enchainement": enchainement,
              "elements": [el("kite", "on the grass", "on the grass", "falls down onto the grass")]}
        assert "kite refait au plan 2 le mouvement du plan 1" in r.regle_deux_fois([p1, p2], 2)["pourquoi"]
    p2["elements"][0]["mouvement"] = "is picked up by Marc"
    assert r.regle_deux_fois([p1, p2], 2)["ok"] is True


def test_hors_champ_est_une_seule_regle(sandbox):
    """Revue du 30/09 : « out of frame » comptait présent pour une règle, absent pour l'autre."""
    v = sandbox.video_h3
    assert v.hors_champ("off-frame") and v.hors_champ("out of frame") and v.hors_champ("not yet visible")
    assert not v.hors_champ("in the foreground, left")


def test_regle_5_une_suite_repart_de_la_derniere_image_du_plan_d_avant(r):
    """Une suite part de la dernière image : ce qui y est ne s'y recrée pas."""
    avant = {"image_paroles": "x", "enchainement": "coupe",
             "elements": [el("Marc", "background, left", "foreground, centre, standing"),
                          el("the kite", "held", "off-frame at the top"),
                          el("Leila", "background, right")]}
    suite = {"image_paroles": "Marc waves. Leila walks in from the left.", "enchainement": "suite",
             "elements": [el("Marc", "background, left, standing"), el("Leila", "off-frame")]}
    x = r.regle_deux_fois([avant, suite], 2)
    assert x["ok"] is False
    assert "Marc finit le plan d'avant foreground, centre et repart background, left" in x["pourquoi"]
    assert "Leila est déjà sur la dernière image du plan d'avant, pas hors champ" in x["pourquoi"]
    assert "kite" not in x["pourquoi"]   # parti hors champ : il peut revenir
    suite["elements"] = [el("Marc", "foreground, centre")]
    assert "Leila est sur la dernière image du plan d'avant mais absent du tableau" in \
        r.regle_deux_fois([avant, suite], 2)["pourquoi"]
    suite["elements"] = [el("Marc", "foreground, centre"), el("Leila", "background, right")]
    suite["image_paroles"] = "Marc waves. Leila smiles."
    assert r.regle_deux_fois([avant, suite], 2) == {"ok": True, "pourquoi": ""}
    # Une coupe peut tout reposer : pas de contrôle contre le plan d'avant.
    suite.update(enchainement="coupe", elements=[el("Marc", "background, left")])
    assert r.regle_deux_fois([avant, suite], 2)["ok"] is True


def test_regles_6_a_8_l_image_de_depart(r):
    """Parc, plan 1 : Marc absent, deux cerfs-volants ; bulles de mon script du 30/09."""
    plan = {"elements": [el("Leila", "foreground, centre"), el("Marc", "background, left"),
                         el("the yellow kite", "held by Leila"), el("Tom", "off-frame")]}
    att = r.attendus_du_depart(plan, [("Leila", "girl", "personne"), ("yellow kite", "kite", "objet")])
    assert [a["nom"] for a in att] == ["Leila", "Marc", "the yellow kite"]
    assert att[0]["personne"] and not att[1]["personne"] and att[2]["description"] == "kite"
    consigne = r.consigne_presence(att)
    assert "each exactly once" in consigne and "2. Marc, expected: background, left." in consigne
    presence = r.lire_presence('ok {"comptes": [1, 0, 2], "texte_ajoute": true, "remarque": "x"}', 3)
    x = r.regles_depart(att, presence, {"Leila": "faible"})
    assert x[6] == {"ok": False, "pourquoi": "Compté : Marc ×0, the yellow kite ×2."}
    assert x[7]["ok"] is False and x[8]["ok"] is False
    x = r.regles_depart(att, None, {"Leila": None})
    assert x[6]["ok"] is None and x[7]["ok"] is None
    # 02/10 : un visage trop petit ne se juge pas ; un autre visage faible reste une faute.
    x = r.regles_depart(att, presence, {"Leila": "trop petit"})
    assert x[7]["ok"] is None and "trop petit" in x[7]["pourquoi"]
    assert r.regles_depart(att, presence, {"Leila": "trop petit", "Marc": "faible"})[7]["ok"] is False
    assert r.regles_depart(att, presence, {"Leila": "forte"})[7]["ok"] is True
    with pytest.raises(ValueError):
        r.lire_presence('{"comptes": [1], "texte_ajoute": false}', 3)
    assert set(r.sans_depart({"enchainement": "suite"})) == {6, 7, 8, 16}
    assert x[16]["ok"] is None  # aucune main dite par le tableau : non jugé


def test_regle_16_les_mains(r):
    """02/10, film 4, plan 5 : la photo dans la main gauche de Leila, le texte la donnait à la droite.
    Une main cachée ne se juge pas (banc du 02/10 : au hasard) ; une faute l'emporte sur un non-jugé."""
    assert r.regle_mains(None)["ok"] is None
    assert r.regle_mains({"Leila": (True, "")}) == {"ok": True, "pourquoi": ""}
    x = r.regle_mains({"Leila": (False, "la photo est dans la main gauche"), "Tyler": (None, "main cachée")})
    assert x["ok"] is False and "Leila : la photo est dans la main gauche" in x["pourquoi"]
    x = r.regle_mains({"Leila": (True, ""), "Tyler": (None, "main cachée")})
    assert x["ok"] is None and "Tyler (main cachée)" in x["pourquoi"]
    att = r.attendus_du_depart({"elements": [el("Leila", "foreground, centre")]}, [])
    presence = r.lire_presence('{"comptes": [1], "texte_ajoute": false}', 1)
    x = r.regles_depart(att, presence, {"Leila": "forte"}, mains={"Leila": (False, "")})
    assert x[6]["ok"] is True and x[16]["ok"] is False and "main contraire au tableau" in x[16]["pourquoi"]


def test_regle_6_une_silhouette_que_le_texte_ne_nomme_pas_est_une_faute(r):
    """03/10, « Le phare » : une silhouette floue au fond de l'image de départ, comptée par
    personne, est devenue un second Oscar dans le clip maître."""
    att = r.attendus_du_depart({"elements": [el("Oscar", "foreground, left")]}, [("Oscar", "old man", "personne")])
    assert "autres_personnes" in r.consigne_presence(att) and "silhouette" in r.consigne_presence(att)
    presence = r.lire_presence('{"comptes": [1], "autres_personnes": 1, "texte_ajoute": false}', 1)
    x = r.regles_depart(att, presence, {"Oscar": "forte"})
    assert x[6] == {"ok": False, "pourquoi": "Compté : 1 personne(s) que le texte ne nomme pas."}
    # Une réponse sans le compte (ancien juge) ne dit pas de faute.
    assert r.lire_presence('{"comptes": [1], "texte_ajoute": false}', 1)["autres_personnes"] == 0
    assert r.lire_presence('{"comptes": [1], "autres_personnes": "?", "texte_ajoute": false}', 1)[
        "autres_personnes"] == 0


def test_l_age_d_un_personnage_ne_part_pas_aux_juges_d_image(r):
    """02/10, Leila : « adolescente de 15 ans » à côté de l'image, et Gemini refusait tout
    (PROHIBITED_CONTENT) ; sans le chiffre, le même contrôle répondait."""
    v = r.video_h3
    leila = "adolescente de 15 ans, cheveux châtain clair, sweat jaune"
    assert v.sans_age(leila) == "adolescente, cheveux châtain clair, sweat jaune"
    assert v.sans_age("a 15-year-old girl in a yellow hoodie") == "a girl in a yellow hoodie"
    assert v.sans_age("a girl aged 15, 15 years old") == "a girl,"
    assert v.sans_age("âgée de 9 ans") == ""
    assert v.sans_age("deux antennes, une ceinture bleue") == "deux antennes, une ceinture bleue"
    att = r.attendus_du_depart({"elements": [el("Leila", "foreground, left")]}, [("Leila", leila, "personne")])
    consigne = r.consigne_presence(att)
    assert "15" not in consigne and "Leila (adolescente, cheveux châtain clair" in consigne
    assert "15" not in v.consigne_jugement(["Leila"], "Leila, a 15-year-old girl, looks up.")
    # Ailleurs, la fiche garde son âge.
    assert att[0]["description"] == leila


def test_regles_9_a_12_le_plan_tourne(r):
    plan = {"elements": [el("Marc", "left", "foreground, centre, clapping")]}
    consigne = r.consigne_regles_clip(["Marc"], plan)
    assert "Image 2 is a contact sheet" in consigne and "Marc: foreground, centre, clapping." in consigne
    assert "walks in or appears a second time" in consigne
    x = r.lire_regles_clip('{"regles": [{"n": 10, "ok": false, "pourquoi": "deux Marc"}, {"n": 11, "ok": true}]}')
    assert x[10] == {"ok": False, "pourquoi": "deux Marc"} and x[11]["ok"] is True and x[12]["ok"] is None
    assert all(v["ok"] is None for v in r.lire_regles_clip("rien").values())
    assert r.regle_paroles({"attendu": "Il vole", "entendu": "Ils volent", "ok": False})["ok"] is False
    assert r.regle_paroles({"attendu": ""})["ok"] is None
    rapport = [{"plan": 1, "regles": r.en_liste({9: r.resultat(True), 10: r.resultat(False, "deux Marc")})}]
    assert rapport[0]["regles"][1]["regle"].startswith("Aucun personnage")
    assert r.non_suivies(rapport) == [(1, 10, "deux Marc")] and r.non_suivies(rapport, [9]) == []


def test_regle_5_un_autre_sujet_qui_entre_dans_le_mouvement(r):
    """03/10, « Le jardin de verre » : « a breeze enters » (mouvement des arbres) et « a single
    glass butterfly comes back » (mouvement de Mila) refusaient le tournage."""
    arbres = {"image_paroles": "Wide shot: crystal trees fill the room.", "ambiance": "", "enchainement": "coupe",
              "elements": [el("crystal trees", "filling the room", "gone",
                              "a breeze enters through the open window, the crystal trees crack into shards")]}
    assert r.regle_deux_fois([arbres], 1)["ok"] is True
    mila = {"image_paroles": "Mila stands at the window.", "ambiance": "", "enchainement": "coupe",
            "elements": [el("Mila", "in front of the window, right", "same",
                            "watches the butterflies, a single glass butterfly comes back, lands on her hand")]}
    assert r.regle_deux_fois([mila], 1)["ok"] is True
    # Sans autre sujet, le mouvement est celui de l'élément : « comes back into the room » compte.
    mila["elements"][0]["mouvement"] = "turns away, then comes back into the room"
    assert r.regle_deux_fois([mila], 1)["ok"] is False
    assert r.mouvement_fait_entrer("Mila", "Mila re-enters the room")
    assert r.mouvement_fait_entrer("Mila", "she enters")


def test_ce_qui_nait_pendant_le_plan_part_hors_champ_et_le_pluriel_compte(r):
    """03/10, « Le jardin de verre » : la pousse « emerging » au début, les papillons nés des
    éclats « at the centre », « glass butterflies » contre « a glass butterfly », et la fenêtre
    du tableau absente du texte : refus 409 (règles 1 et 5)."""
    v = r.video_h3
    assert r.nomme_dans("glass butterflies", "each shard becomes a glass butterfly")
    assert r.nomme_dans("the crystal tree", "crystal trees fill the room") and not r.nomme_dans("tree", "a bee")
    pousse = {"image_paroles": "Close-up: a transparent crystal sprout emerges from the soil and grows.",
              "ambiance": "", "enchainement": "coupe",
              "elements": [el("a pot of soil", "at the centre", "at the centre", "none"),
                           el("a transparent crystal sprout", "emerging from a pot of soil at the centre",
                              "at the centre, grown", "pierces the soil, grows upwards"),
                           el("a large window", "in the background at the left", "same", "none")]}
    (p,) = v.verifier_plans([pousse])
    assert [e["debut"] for e in p["elements"]] == ["at the centre", "off-frame", "in the background at the left"]
    assert r.regle_deux_fois([p], 1)["ok"] is True
    # L'élément immobile que le texte ne nommait pas y est ajouté avec sa place (règle 1).
    assert p["image_paroles"] == ("Close-up: a transparent crystal sprout emerges from the soil and grows. "
                                  "A pot of soil : at the centre. A large window : in the background at the left.")
    # Après la première phrase, jamais après la réplique.
    assert v.fixes_nommes("Medium shot in a room. Mila says « Pousse. »", [el("a window", "at the left")]) == (
        "Medium shot in a room. A window : at the left. Mila says « Pousse. »")
    papillons = {"image_paroles": "Wide shot: the crystal trees split into shards, each shard becomes a glass butterfly.",
                 "ambiance": "", "enchainement": "coupe",
                 "elements": [el("the crystal trees", "at the centre", "gone",
                                 "split into shards, and each shard transforms into a glass butterfly"),
                              el("glass butterflies", "at the centre", "flying", "beat their wings")]}
    (p,) = v.verifier_plans([papillons])
    assert p["elements"][1]["debut"] == "off-frame" and p["elements"][0]["debut"] == "at the centre"


D7358 = json.loads((FIXTURES / "decoupage_7358.json").read_text(encoding="utf-8"))
EB1712 = json.loads((FIXTURES / "decoupage_eb1712.json").read_text(encoding="utf-8"))


def test_spec_f_le_plan_2_d_eb1712_refait_la_montee_celui_de_7358_la_continue(r):
    """dsh3-14, 09/10 (spec F) : eb1712, plan 2 (suite) = la montée du plan 1 mot pour mot, refusé ; 7358, « walks to
    the spiral staircase and stops standing » puis « climbs the spiral staircase and stops standing at the top » :
    le même personnage, un autre mouvement, accepté (les mots d'arrêt et de posture ne comptent plus)."""
    (k, nom, mouvement), = r.mouvements_refaits(EB1712["plans"])
    assert (k, nom) == (2, "a character") and mouvement.startswith("climbs the steps and stops")
    assert r.mouvements_refaits(D7358["plans"]) == []
    assert "refait au plan 2" not in (r.regle_deux_fois(D7358["plans"], 2)["pourquoi"] or "")
    assert "a character refait au plan 2" in r.regle_deux_fois(EB1712["plans"], 2)["pourquoi"]
    assert "does again the movement of shot 1" in r.raison_mouvements_refaits([(k, nom, mouvement)], anglais=True)
    assert "plan 2 : a character refait le mouvement du plan 1" in r.raison_mouvements_refaits([(k, nom, mouvement)])


def test_spec_f_une_suite_qui_continue_un_objet_porte_et_une_coupe_passent(r):
    monte = {"image_paroles": "x", "enchainement": "coupe",
             "elements": [el("Leila", "at the foot of the stairs", "on the stairs", "climbs the spiral staircase"),
                          el("the lantern", "in her right hand", mouvement="moves with Leila")]}
    suite = {"image_paroles": "x", "enchainement": "suite",
             "elements": [el("Leila", "on the stairs", "at the top", "keeps climbing"),
                          el("the lantern", "in her right hand", mouvement="moves with Leila")]}
    assert r.mouvements_refaits([monte, suite]) == []
    # La même montée redite dans une suite : refusée ; la lanterne portée deux fois, jamais.
    suite["elements"][0]["mouvement"] = "climbs the spiral staircase"
    assert r.mouvements_refaits([monte, suite]) == [(2, "Leila", "climbs the spiral staircase")]
    # Après une coupe, un geste repris (Leila tourne la tête, film d3e2, plans 4 et 5) n'est pas un rejeu.
    coupe = dict(suite, enchainement="coupe")
    assert r.mouvements_refaits([monte, coupe]) == []
    plans = json.loads(json.dumps(EB1712["plans"]))
    plans[1]["enchainement"] = "coupe"
    assert r.mouvements_refaits(plans) == []


def test_spec_f_ni_le_nom_ni_l_orientation_ne_font_une_redite(r):
    """Film 4cf19f25 (plans 1 et 2, mouvements tels qu'enregistrés) : Oscar marche jusqu'à l'escalier, puis le monte ;
    son nom et « facing right » dans les deux mouvements les rendaient pareils (5/7, dsh3-14, 09/10)."""
    p1 = {"image_paroles": "x", "enchainement": "coupe", "elements": [el(
        "Oscar", "in the foreground on the left", mouvement="Oscar walks to the spiral staircase in the background, "
                                                              "stops, stands facing right.")]}
    p2 = {"image_paroles": "x", "enchainement": "suite", "elements": [el(
        "Oscar", "in the background on the right", mouvement="Oscar climbs the spiral staircase, reaches the top, "
        "stands facing right, raises his right hand, presses the switch of the large lantern downward with his right "
        "index finger, then lowers his right arm to his side.")]}
    assert r.mouvements_refaits([p1, p2]) == []
    assert "refait au plan 2" not in (r.regle_deux_fois([p1, p2], 2)["pourquoi"] or "")
    # Le même mouvement redit, nom et orientation compris : toujours refusé.
    p2["elements"][0]["mouvement"] = p1["elements"][0]["mouvement"]
    assert [k for k, _, _ in r.mouvements_refaits([p1, p2])] == [2]


def test_spec_f_un_objet_porte_dit_autrement_n_est_pas_une_redite(r):
    # revue du 09/10 : mouvements réels d'objets portés (fixtures d151, b2faa, films copiés) ; deux suites de suite
    for porte in ("moves up with his hand", "moves with a character", "stays in his right hand",
                  "lowered by Leila's right hand", "The flashlight is lifted upward toward the sky by Leila's right hand",
                  "is carried up the stairs"):
        plans = [{"image_paroles": "x", "enchainement": "coupe" if k == 0 else "suite",
                  "elements": [el("the lantern", "in his right hand", mouvement=porte)]} for k in range(2)]
        assert r.mouvements_refaits(plans) == [], porte
    # ce que fait une personne avec sa main reste un mouvement à elle : redit, refusé
    geste = "Leila lifts the flashlight upward toward the sky with her right hand"
    plans = [{"image_paroles": "x", "enchainement": "coupe" if k == 0 else "suite",
              "elements": [el("Leila", "in the foreground", mouvement=geste)]} for k in range(2)]
    assert [k for k, _, _ in r.mouvements_refaits(plans)] == [2]


def test_spec_f_deux_verbes_de_tete_differents_ne_sont_pas_une_redite(r):
    # revue du 09/10 : 7358 passait à 0,67 sous 0,70 ; un adjectif commun (« old ») le faisait refuser à 0,75
    p1 = {"image_paroles": "x", "enchainement": "coupe",
          "elements": [el("Leila", "in the foreground", mouvement="walks to the old spiral staircase and stops standing")]}
    p2 = {"image_paroles": "x", "enchainement": "suite",
          "elements": [el("Leila", "at the foot", mouvement="climbs the old spiral staircase and stops standing at the "
                                                             "top")]}
    assert r.mouvements_refaits([p1, p2]) == []
    assert r._verbe("Oscar climbs the stairs", "Oscar") == r._verbe("climbing the stairs") == "climb"
    assert r._verbe("his right hand lifts the cup") == "lift" and r._verbe("is lowered by her hand") == "lower"
    # eb1712 : le même verbe (« climbs ») redit, toujours refusé
    assert [k for k, _, _ in r.mouvements_refaits(EB1712["plans"])] == [2]


HAUTEURS = json.loads((FIXTURES / "hauteurs_g4.json").read_text(encoding="utf-8"))


def test_g4_une_montee_qui_finit_au_sol_est_a_contre_sens(r):
    """G4 (dsh3-14, 10/10), film c2cff, plan 1 réel : « climbs spiral staircase and stops in the middle ground in the
    center », départ déjà haut ; le maître l'a fait descendre. Une fin « center / middle ground » sans hauteur est
    le sol : contre-sens, bloquant. Même faute sur 5ee36e62 plan 2 (« climbs three steps », fin au centre)."""
    assert r.hauteurs_a_revoir([HAUTEURS["c2cff661_p1"]]) == [
        (1, "le vieux gardien de phare", "monte", "contraire", "", "bas")]
    assert [h[3] for h in r.hauteurs_a_revoir([HAUTEURS["5ee36e62_p2"]])] == ["contraire"]
    raison = r.raison_hauteurs(r.hauteurs_a_revoir([HAUTEURS["c2cff661_p1"]]), anglais=True)
    assert "climbs but its end is lower than its start" in raison and "at the foot of the stairs" in raison
    assert "contre-sens" in r.raison_hauteurs(r.hauteurs_a_revoir([HAUTEURS["c2cff661_p1"]]))


@pytest.mark.parametrize("cle", ["4c343455_p1", "4c343455_p6", "66132025_p7", "11dc4851_p1", "51dc4f20_p1"])
def test_g4_les_vaisseaux_et_les_montees_ecrites_passent(r, cle):
    """Contre-cas réels : trois vaisseaux qui descendent du ciel (aucun appui : ni escalier, ni échelle, ni pente)
    et deux montées écrites du pied au palier ou au sommet."""
    assert r.hauteurs_a_revoir([HAUTEURS[cle]]) == []


def test_g4_la_fin_se_lit_aussi_dans_le_mouvement_et_une_hauteur_absente_n_est_que_dite(r):
    """7358 plan 2 : « climbs the spiral staircase and stops standing at the top », fin « in the background on the
    right » : la fin (haut) se lit dans le mouvement ; le début n'a pas de hauteur : « absente », pas bloquante.
    eb1712 plan 1 : ni l'une ni l'autre."""
    assert r.hauteurs_a_revoir([HAUTEURS["7358e2f4_p2"]]) == [
        (1, "le vieux gardien de phare", "monte", "absente", "", "haut")]
    assert r.hauteurs_a_revoir([HAUTEURS["eb171285_p1"]]) == [(1, "a character", "monte", "absente", "", "")]
    # La descente, le sens inverse ; monter puis redescendre dans un plan : pas de sens principal, rien.
    descente = {"elements": [el("Leila", "at the top of the stairs", "at the foot of the stairs",
                                "goes down the stairs")]}
    assert r.hauteurs_a_revoir([descente]) == []
    descente["elements"][0]["fin"] = "on the upper landing"
    assert [h[3] for h in r.hauteurs_a_revoir([descente])] == ["contraire"]
    aller_retour = {"elements": [el("Leila", "at the foot of the stairs", mouvement="climbs the stairs, then comes "
                                                                                     "down again")]}
    assert r.hauteurs_a_revoir([aller_retour]) == []
    # Une marche sans verbe vertical, même près d'un escalier : rien.
    marche = {"elements": [el("Leila", "on the left", "in the center", "walks to the stairs and stops")]}
    assert r.hauteurs_a_revoir([marche]) == []
