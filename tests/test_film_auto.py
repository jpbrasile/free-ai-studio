"""Le film automatique (03/10/2026) : d'un texte simple au film fini, par les routes du Studio."""
import importlib
import json
from pathlib import Path

import pytest

# Le défaut que le juge écrit pour une lumière qui dérive (video_h3.defaut_de_lumiere, jalon 0 du 05/10).
HALO = "L'image s'éclaircit de 42 % en cours de plan (de 49 à 69) : halo ou lumière qui bave, la prise a dérapé."


@pytest.fixture
def fa(sandbox):
    return importlib.import_module("film_auto")


class FauxStudio:
    """Les routes du Studio, simulées ; garde l'ordre des appels."""

    def __init__(self, verdicts_maitre=("ok",), refus_regles=False, verdicts_clips=()):
        self.appels, self.jobs, self.n = [], {}, 0
        self.verdicts_maitre, self.refus_regles = list(verdicts_maitre), refus_regles
        self.verdicts_clips = list(verdicts_clips)
        self.sans_coupe = set()   # les maîtres que le Studio refuse de déplier
        self.fiches = []          # les fiches déjà faites

    def job(self, statut="succeeded"):
        self.n += 1
        jid = "%032x" % self.n
        self.jobs[jid] = {"id": jid, "status": statut}
        return dict(self.jobs[jid])

    def __call__(self, methode, chemin, corps=None):
        self.appels.append((methode, chemin, json.loads(json.dumps(corps))))
        if methode == "GET" and chemin.startswith("/jobs/"):
            return 200, self.jobs[chemin.split("/")[-1]]
        if methode == "GET" and chemin == "/video-h3/fiches":
            return 200, {"fiches": list(self.fiches), "angles": []}
        if chemin == "/video-h3/fiches":
            return 200, {"id": "f%011d" % len(self.appels)}
        if chemin.startswith("/video-h3/fiches/"):
            return 200, {}
        if chemin == "/video-h3/scenario/decouper":
            return 200, dict({"plans": [{"image_paroles": "Plan %d." % k, "enchainement": "suite" if k else "coupe"}
                                        for k in range(4)]}, **getattr(self, "decoupe_en_plus", {}))
        if chemin == "/video-h3/plan":   # FILM AUTO v2 : un plan, un travail seul
            suite = corps["plans"][corps["k"] - 1].get("enchainement") == "suite" and corps["k"] > 1
            anglais = getattr(self, "plans_anglais", None) if corps["k"] == 1 else None   # W4
            return 200, {"job": self.job()["id"], "plan": corps["k"], "suite": suite,
                         **({"depart": self.depart_plan} if getattr(self, "depart_plan", None) else {}),
                         **({"plans_anglais": anglais, "anglais": {"noms": {"la lanterne": "the lantern"}}}
                            if anglais else {})}
        if chemin == "/video-h3/maitre":
            if self.refus_regles and not corps.get("forcer"):
                return 409, {"detail": "Règle 2 : la lumière change."}
            return 200, self.job()
        if chemin.endswith("/juger"):
            if self.verdicts_maitre and "deplier" not in " ".join(c for _m, c, _x in self.appels):
                v = self.verdicts_maitre.pop(0)
                if isinstance(v, dict):   # un verdict complet
                    return 200, v
                return 200, {"verdict": v, "defauts": [] if v == "ok" else [{"quoi": "deux fillettes"}]}
            v = self.verdicts_clips.pop(0) if self.verdicts_clips else "ok"
            if isinstance(v, dict):   # un verdict complet (instants, causes)
                return 200, v
            if v == "halo":
                return 200, {"verdict": "defaut", "defauts": [{"quoi": HALO}]}
            return 200, {"verdict": v, "defauts": [] if v == "ok" else [{"quoi": "geste manquant"}]}
        if chemin.endswith("/deplier"):
            if chemin.split("/")[-2] in self.sans_coupe:
                return 409, {"detail": "Le clip maître n'a pas fait la coupe du plan 2 : rejouez-le avant de le déplier."}
            if corps.get("plans"):
                return 200, {"clips": [self.job()["id"]], "cles": [[62, 123]], "plans": corps["plans"]}
            # un film repris à « deplier » n'a pas tourné son maître ici
            maitre = next((x for _m, c, x in reversed(self.appels) if c == "/video-h3/maitre"), {"plans": []})
            n = max(2, len(maitre["plans"]))
            return 200, {"clips": [self.job()["id"] for _k in range(n)], "cles": [[0, 60], [62, 123]]}
        if chemin == "/video-h3/finaliser":
            # Comme le Studio : le film 4K est un autre travail, nommé par la finalisation.
            film, fin = self.job()["id"], self.job()
            self.jobs[fin["id"]]["finalisation"] = {"film": film}
            return 200, fin
        if chemin in ("/chanson/creer", "/video-h3/montage", "/video-h3/musique"):
            return 200, self.job()
        return 404, {"detail": "route inconnue " + chemin}


def chat(consigne):
    if "characters" in consigne:
        return '{"personnages": [{"nom": "Oscar", "description": "un vieux gardien de phare", "genre": "personne"}]}'
    return "gentle orchestral score, strings and celesta, slow tempo, hopeful"


def chat_sf(consigne):
    if "characters" in consigne:
        return ('{"personnages": [{"nom": "Leila", "description": "une adolescente", "genre": "personne"},'
                ' {"nom": "Pixel", "description": "un petit robot rond", "genre": "animal"}]}')
    if "sequences" in consigne:
        n = int(consigne.split("exactly ")[1].split()[0])
        return json.dumps({"sequences": ["Leila trouve une capsule." if k == 0 else "Leila et Pixel montent. %d" % k
                                         for k in range(n)]})
    return "ambient synth score"


def test_un_film_de_2_minutes_joue_ses_8_sequences_dans_un_maitre_puis_les_deplie_en_15_s(fa, tmp_path):
    """04/10, propriétaire : « un autre film de science fiction avec Leila de 2 mn (15 s par clip) » ;
    « la bonne solution pour avoir un film consistant était d'en faire 1 où tout le scénario se joue
    en 15 s ; on en extrait les images des 8 clips à vitesse normale »."""
    studio = FauxStudio()
    studio.fiches = [{"id": "c978c4e9daaa", "nom": "Leila", "angles": ["face", "trois_quarts", "pied", "profil"],
                      "cree_le": "2026-09-28 16:31:50", "description": "adolescente de 15 ans"},
                     {"id": "aaaaaaaaaaaa", "nom": "leila", "angles": ["face"], "cree_le": "2026-10-01 10:00:00"}]
    etat = fa.nouvel_etat("Leila trouve un robot tombé du ciel et l'aide à rentrer.", duree_s=120)
    fa.Film(etat, tmp_path, studio, chat_sf, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert etat["faites"] == list(fa.Film.ETAPES_SEQUENCES)
    # Leila garde sa fiche (la plus complète) ; Pixel, nouveau, en reçoit une.
    assert etat["fiches"][0]["id"] == "c978c4e9daaa"
    assert [c for m, c, _x in studio.appels if c == "/video-h3/fiches" and m == "POST"] == ["/video-h3/fiches"]
    # Le chat dit « animal » pour le robot ; le Studio n'a que des fiches « personne » pour un personnage.
    assert next(x for m, c, x in studio.appels if c == "/video-h3/fiches" and m == "POST")["genre"] == "personne"
    # Chaque séquence découpée seule (la séquence 1 ne nomme que Leila : Pixel n'y est pas donné).
    decoupes = [x for m, c, x in studio.appels if c == "/video-h3/scenario/decouper"]
    assert len(decoupes) == 8 and decoupes[0]["fiches"] == ["c978c4e9daaa"] and len(decoupes[1]["fiches"]) == 2
    # Un seul maître : les 8 séquences en 15 s, à la définition maximale (768p), un plan par séquence, coupe entre elles.
    maitres = [x for m, c, x in studio.appels if c == "/video-h3/maitre"]
    assert len(maitres) == 1 and maitres[0]["definition"] == "768p" and maitres[0]["longueur_maitre"] == 362
    plans = maitres[0]["plans"]
    assert len(plans) == 8 and {p["enchainement"] for p in plans} == {"coupe"}
    assert {p["longueur"] for p in plans} == {362}
    assert plans[0]["image_paroles"] == "Plan 0. Plan 1. Plan 2. Plan 3."   # la séquence entière
    # Puis chaque séquence dépliée à vitesse normale, en 768p ; le montage prend les 8 clips.
    deplie = next(x for m, c, x in studio.appels if c.endswith("/deplier"))
    assert deplie["definition"] == "768p"
    montage = next(x for m, c, x in studio.appels if c == "/video-h3/montage")
    assert len(montage["clips"]) == 8 and montage["clips"] == [c["job"] for c in etat["clips"]]
    assert next(x for m, c, x in studio.appels if c == "/chanson/creer")["duree"] == "2"


def test_la_condensation_garde_le_nom_des_fiches(fa):
    """Revue W2b, 1 : la condensation donne la règle des noms ; un texte qui perd une fiche est redemandé une fois,
    puis le texte n'est pas condensé ("")."""
    texte = "Le vieux gardien de phare climbs the stairs of the lighthouse with a brass lantern, slowly."
    consignes = []

    def perd(consigne):
        consignes.append(consigne)
        return "The old keeper climbs."
    assert fa.condenser(perd, texte, 40, ["le vieux gardien de phare", "a brass lantern"]) == ""
    assert len(consignes) == fa.CONDENSER_ESSAIS == 2
    assert "named « le vieux gardien de phare », « a brass lantern »;" in consignes[0]
    reponses = iter(["The old keeper climbs.", "Le vieux gardien de phare climbs."])
    assert fa.condenser(lambda c: next(reponses), texte, 40, ["le vieux gardien de phare"]) == \
        "Le vieux gardien de phare climbs."
    assert "exact name the story gives it" in fa.CONSIGNE_SEQUENCES
    # Revue 2 : un élément se garde comme dans lire_developpe (article, casse, pluriel libres) ; une fiche, non.
    lanterne = "Leila climbs the stairs of the lighthouse and lifts the lantern above her head, slowly."
    for court in ("Leila climbs and lifts a lantern.", "Leila climbs and lifts her Lanterns."):
        assert fa.condenser(lambda c, court=court: court, lanterne, 40, ["Leila"], ["the lantern"]) == court
    consignes = []

    def sans_lanterne(consigne):
        consignes.append(consigne)
        return "Leila climbs and lifts a lamp."
    assert fa.condenser(sans_lanterne, lanterne, 40, ["Leila"], ["the lantern"]) == "" and len(consignes) == 2
    assert "named « Leila », « the lantern »;" in consignes[0]
    reponses = iter(["The girl climbs and lifts a lantern.", "Leila climbs and lifts a lantern."])
    assert fa.condenser(lambda c: next(reponses), lanterne, 40, ["Leila"], ["the lantern"]) == \
        "Leila climbs and lifts a lantern."


def test_une_sequence_trop_longue_pour_le_maitre_est_condensee_par_le_chat(fa, tmp_path):
    """« Le robot perdu », film 4 : 8 séquences jointes, invite du maître de 4 254 caractères (4 000 au plus)."""
    class Bavard(FauxStudio):
        def __call__(self, methode, chemin, corps=None):
            if chemin == "/video-h3/scenario/decouper":
                self.appels.append((methode, chemin, corps))
                return 200, {"plans": [{"image_paroles": "Wide shot at night, Leila walks. " * 8}, {"image_paroles": "x " * 50}]}
            return super().__call__(methode, chemin, corps)
    condenses = []

    def chat_court(consigne):
        if consigne.startswith("Shorten"):
            condenses.append(int(consigne.split("at most ")[1].split()[0]))
            return "Wide shot at night: Leila walks uphill."
        return chat_sf(consigne)
    studio = Bavard()
    etat = fa.nouvel_etat("Leila trouve un robot.", duree_s=120)
    fa.Film(etat, tmp_path, studio, chat_court, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert condenses == [fa.TEXTES_MAITRE_MAX // 8 * 4 // 5] * 8
    assert {p["image_paroles"] for p in etat["plans"]} == {"Wide shot at night: Leila walks uphill."}
    # Le chat qui ne condense pas : le film s'arrête et dit pourquoi, plutôt qu'un maître refusé.
    etat = fa.nouvel_etat("Leila trouve un robot.", duree_s=120)
    def chat_tetu(consigne):   # rend le texte tel quel
        return consigne.split("\n\n", 1)[1] if consigne.startswith("Shorten") else chat_sf(consigne)
    fa.Film(etat, tmp_path, Bavard(), chat_tetu, dormir=lambda s: None).derouler()
    assert etat["statut"] == "arrete" and "au plus pour tenir dans le maître" in etat["erreur"]
    assert "time of day" in fa.CONSIGNE_SEQUENCES


def test_une_image_de_depart_refusee_est_redemandee_sans_forcer(fa, tmp_path):
    """Film 5 relancé, 04/10 : « l'image de départ montre une rue asphaltée en ville et non un jardin »,
    noté puis tourné quand même ; le Studio refait l'image à chaque appel."""
    class DepartFaux(FauxStudio):
        refus = 1

        def __call__(self, methode, chemin, corps=None):
            if chemin == "/video-h3/maitre" and not corps.get("forcer") and self.refus:
                self.refus -= 1
                self.appels.append((methode, chemin, json.loads(json.dumps(corps))))
                return 409, {"detail": "Règles non suivies : plan 1, règle 2 : L'image de départ montre une rue "
                                       "asphaltée en ville et non un jardin. ; plan 3, règle 2 : saut spatial."}
            return super().__call__(methode, chemin, corps)
    studio = DepartFaux()
    etat = fa.nouvel_etat("Leila trouve un robot.", duree_s=120)
    fa.Film(etat, tmp_path, studio, chat_sf, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    maitres = [x for m, c, x in studio.appels if c == "/video-h3/maitre"]
    assert [x["forcer"] for x in maitres] == [False, False]   # redemandé, pas forcé
    assert [j["etape"] for j in etat["journal"]].count("maitre_depart_refuse") == 1


def test_une_sequence_jointe_n_a_qu_un_cadrage(fa, tmp_path):
    """Film 5 relancé, 04/10 : la règle 18 refusait chaque séquence (« wide shot » puis « close-up »)."""
    class DeuxCadrages(FauxStudio):
        def __call__(self, methode, chemin, corps=None):
            if chemin == "/video-h3/scenario/decouper":
                self.appels.append((methode, chemin, corps))
                return 200, {"plans": [{"image_paroles": "Wide shot, night. Leila walks."},
                                       {"image_paroles": "Close-up. She opens the capsule."}]}
            return super().__call__(methode, chemin, corps)
    studio = DeuxCadrages()
    etat = fa.nouvel_etat("Leila trouve un robot.", duree_s=120)
    fa.Film(etat, tmp_path, studio, chat_sf, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    plans = next(x for m, c, x in studio.appels if c == "/video-h3/maitre")["plans"]
    assert {p["image_paroles"] for p in plans} == {"Wide shot, night. Leila walks. She opens the capsule."}


def test_une_invite_de_maitre_trop_longue_fait_condenser_les_plans_et_redemander(fa, tmp_path):
    """Film 5 relancé, 04/10 : avec la syntaxe H3, l'invite du maître a fait 4 102 caractères (limite d'alors : 4 000)."""
    class Long(FauxStudio):
        def __call__(self, methode, chemin, corps=None):
            if (chemin == "/video-h3/maitre" and "Court" not in corps["plans"][0]["image_paroles"]
                    and (corps.get("forcer") or not self.refus_regles)):
                self.appels.append((methode, chemin, json.loads(json.dumps(corps))))
                return 400, {"detail": "Invite trop longue : 7102 caractères, 7 000 au plus. Raccourcissez le texte du plan."}
            return super().__call__(methode, chemin, corps)
    cibles = []

    def chat_court(consigne):
        if consigne.startswith("Shorten") and "Plan 0." in consigne:
            cibles.append(int(consigne.split("at most ")[1].split()[0]))
            return "Court"
        return chat_sf(consigne)
    studio = Long()
    etat = fa.nouvel_etat("Leila trouve un robot.", duree_s=120)
    fa.Film(etat, tmp_path, studio, chat_court, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    maitres = [x for m, c, x in studio.appels if c == "/video-h3/maitre"]
    assert len(maitres) == 2 and {p["image_paroles"] for p in maitres[1]["plans"]} == {"Court"}
    assert {p["image_paroles"] for p in etat["plans"]} == {"Court"}   # les clips dépliés jouent le même texte
    longueur = len("Plan 0. Plan 1. Plan 2. Plan 3.")
    assert cibles == [max(longueur // 2, longueur - -(-(7102 - fa.INVITE_MAX + fa.INVITE_MARGE) // 8))] * 8
    assert any(j["etape"] == "maitre_raccourci" for j in etat["journal"])
    # Règles refusées puis tournage forcé, maître rejoué : l'essai suivant repart des plans condensés.
    cibles.clear()
    studio = Long(verdicts_maitre=("defaut", "ok"), refus_regles=True)
    etat = fa.nouvel_etat("Leila trouve un robot.", duree_s=120)
    fa.Film(etat, tmp_path, studio, chat_court, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert len(cibles) == 8 and [j["etape"] for j in etat["journal"]].count("maitre_raccourci") == 1


def test_un_decoupage_que_le_studio_dit_a_reessayer_est_redemande(fa, tmp_path):
    """« Le robot perdu », film 5 : 502 « Le découpage a inventé ou changé une réplique : réessayez »."""
    class Inventif(FauxStudio):
        def __init__(self, ratés):
            super().__init__()
            self.rates = ratés

        def __call__(self, methode, chemin, corps=None):
            if chemin == "/video-h3/scenario/decouper" and self.rates:
                self.rates -= 1
                self.appels.append((methode, chemin, corps))
                return 502, {"detail": "Le découpage a inventé ou changé une réplique : réessayez."}
            return super().__call__(methode, chemin, corps)
    etat = fa.nouvel_etat("Leila trouve un robot.", duree_s=30)
    fa.Film(etat, tmp_path, Inventif(2), chat_sf, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert [j["etape"] for j in etat["journal"]].count("decoupage_reessaye") == 2
    etat = fa.nouvel_etat("Leila trouve un robot.", duree_s=30)
    fa.Film(etat, tmp_path, Inventif(3), chat_sf, dormir=lambda s: None).derouler()
    assert etat["statut"] == "arrete" and "502" in etat["erreur"]


def test_la_duree_du_film_est_bornee_et_l_essai_a_deux_sequences(fa):
    assert "sequences" not in fa.nouvel_etat("Oscar allume le phare.", duree_s=15)["reglages"]
    essai = fa.nouvel_etat("Oscar allume le phare.", essai=True, duree_s=120)["reglages"]
    assert essai["sequences"] == 2 and essai["definition_maitre"] == "480p" and essai["longueur_plan"] == 124
    assert fa.nouvel_etat("Oscar allume le phare.", duree_s=120)["reglages"]["definition_maitre"] == "768p"
    with pytest.raises(ValueError):
        fa.nouvel_etat("Oscar allume le phare.", duree_s=121)
    with pytest.raises(ValueError):
        fa.lire_sequences('{"sequences": ["a", "b"]}', 3)
    # « Le robot perdu », 04/10 : un personnage absent de l'image de départ n'a que son nom.
    assert "visible, in plain view, at its very first moment" in fa.CONSIGNE_SEQUENCES


def test_chaque_plan_recoit_une_camera_du_menu_jamais_fixe_par_defaut(fa, tmp_path):
    """04/10, propriétaire : « la caméra doit être mise en œuvre aussi » (tout était « static shot »)."""
    cams = fa.lire_cameras('{"cameras": [{"mouvement": "suit", "amplitude": "", "vitesse": "lente"},'
                           ' {"mouvement": "fixe"}, {"mouvement": "fixe"}, {"mouvement": "envol"}]}', 5)
    assert [c["mouvement"] for c in cams] == ["suit", "fixe", "avance", "avance", "avance"]
    assert cams[0]["vitesse"] == "lente" and cams[2] == fa.CAMERA_SECOURS
    assert fa.lire_cameras("pas de json", 2) == [fa.CAMERA_SECOURS] * 2

    def chat_camera(consigne):
        if "camera movement" in consigne:
            assert '"bascule_haut"' in consigne and '"auto"' not in consigne
            return '{"cameras": [{"mouvement": "bascule_haut", "amplitude": "petite", "vitesse": "lente"}]}'
        return chat(consigne)
    studio = FauxStudio()
    etat = fa.nouvel_etat("Oscar allume le phare.")
    fa.Film(etat, tmp_path, studio, chat_camera, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    maitre = next(x for m, c, x in studio.appels if c == "/video-h3/maitre")
    assert maitre["plans"][0]["camera"]["mouvement"] == "bascule_haut"
    assert maitre["plans"][1]["camera"] == fa.CAMERA_SECOURS


def test_le_montage_donne_le_lieu_de_chaque_plan(fa, tmp_path):
    """05/10 : un même lieu garde un même fond sous ses coupes ; le chat dit quels plans le partagent.
    Une réponse illisible ou incomplète : pas de lieux, chaque clip garde son son."""
    assert fa.lire_lieux('{"lieux": ["Jardin", "jardin", "Rue sombre"]}', 3) == ["jardin", "jardin", "rue-sombre"]
    assert fa.lire_lieux('{"lieux": ["jardin"]}', 2) is None
    assert fa.lire_lieux("pas de json", 1) is None
    assert fa.lire_lieux('{"lieux": ["jardin", "!!"]}', 2) is None

    def chat_lieux(consigne):
        if "label of its place" in consigne:
            return '{"lieux": ["phare", "phare"]}'
        return chat(consigne)
    studio = FauxStudio()
    etat = fa.nouvel_etat("Oscar allume le phare. Un bateau rentre au port.", essai=True)
    fa.Film(etat, tmp_path, studio, chat_lieux, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    montage = next(x for m, c, x in studio.appels if c == "/video-h3/montage")
    assert montage["lieux"] == ["phare", "phare"]
    assert next(j for j in etat["journal"] if j["etape"] == "montage")["lieux"] == ["phare", "phare"]


def test_un_chat_en_panne_au_montage_n_arrete_pas_le_film(fa, tmp_path):
    """Relecture du 05/10 : le chat lève (quota, délai) ; le film se monte sans lieux, comme avant."""
    def chat_en_panne(consigne):
        if "label of its place" in consigne:
            raise RuntimeError("429 quota")
        return chat(consigne)
    studio = FauxStudio()
    etat = fa.nouvel_etat("Oscar allume le phare. Un bateau rentre au port.", essai=True)
    fa.Film(etat, tmp_path, studio, chat_en_panne, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert "lieux" not in next(x for m, c, x in studio.appels if c == "/video-h3/montage")
    # J1 d (11/10) : les lieux sont demandés après le découpage ; la panne y est notée, le montage ne redemande pas
    assert any(j["etape"] == "lieux_absents" and "429" in j["erreur"] for j in etat["journal"])
    assert etat["lieux"] is None


def _chat_compte_lieux(reponse):
    appels = []

    def chat_lieux(consigne):
        if "label of its place" in consigne:
            appels.append(consigne)
            return reponse
        return chat(consigne)
    return chat_lieux, appels


def test_les_lieux_se_calculent_une_fois_apres_le_decoupage_et_partent_au_maitre_et_au_depliage(fa, tmp_path):
    """J1 d (dsh3-14, 11/10) : un seul appel, etat["lieux"] ; /maitre et /deplier les reçoivent, le montage aussi."""
    chat_lieux, appels = _chat_compte_lieux('{"lieux": ["lantern-room", "lantern-room", "quay", "quay"]}')
    studio = FauxStudio()
    etat = fa.nouvel_etat("Oscar allume le phare. Un bateau rentre au port.")
    fa.Film(etat, tmp_path, studio, chat_lieux, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert len(appels) == 1 and etat["lieux"] == ["lantern-room", "lantern-room", "quay", "quay"]
    assert next(x for m, c, x in studio.appels if c == "/video-h3/maitre")["lieux"] == etat["lieux"]
    assert all(x["lieux"] == etat["lieux"] for m, c, x in studio.appels if c.endswith("/deplier"))
    assert next(x for m, c, x in studio.appels if c == "/video-h3/montage")["lieux"] == etat["lieux"]


def test_une_reponse_incomplete_des_lieux_est_notee_et_le_film_continue_sans(fa, tmp_path):
    chat_lieux, appels = _chat_compte_lieux('{"lieux": ["phare"]}')
    studio = FauxStudio()
    etat = fa.nouvel_etat("Oscar allume le phare. Un bateau rentre au port.", essai=True)
    fa.Film(etat, tmp_path, studio, chat_lieux, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert len(appels) == 1 and etat["lieux"] is None
    assert any(j["etape"] == "lieux_absents" for j in etat["journal"])
    assert all("lieux" not in x for m, c, x in studio.appels if c in ("/video-h3/maitre", "/video-h3/montage"))


def test_un_etat_d_avant_les_lieux_les_demande_au_montage_comme_avant(fa, tmp_path):
    """Un film d'avant le 11/10 repris au montage : pas de clé « lieux », un appel au montage, comme avant."""
    chat_lieux, appels = _chat_compte_lieux('{"lieux": ["phare", "phare"]}')
    studio = FauxStudio()
    etat = fa.nouvel_etat("Oscar allume le phare.", essai=True)
    fa.Film(etat, tmp_path, studio, chat_lieux, dormir=lambda s: None).derouler()
    source = json.loads(json.dumps(etat))
    source.pop("lieux")
    repris = fa.reprendre_de(source, "montage")
    assert "lieux" not in repris
    appels.clear()
    studio2 = FauxStudio()
    studio2.jobs = studio.jobs
    fa.Film(repris, tmp_path, studio2, chat_lieux, dormir=lambda s: None).derouler()
    assert repris["statut"] == "fini", repris["erreur"]
    assert len(appels) == 1
    assert next(x for m, c, x in studio2.appels if c == "/video-h3/montage")["lieux"] == ["phare", "phare"]


def test_une_reprise_au_decoupage_recalcule_les_lieux_au_maitre_les_garde(fa, tmp_path):
    chat_lieux, appels = _chat_compte_lieux('{"lieux": ["phare", "phare"]}')
    studio = FauxStudio()
    etat = fa.nouvel_etat("Oscar allume le phare.", essai=True)
    fa.Film(etat, tmp_path, studio, chat_lieux, dormir=lambda s: None).derouler()
    assert etat["lieux"] == ["phare", "phare"]
    assert "lieux" not in fa.reprendre_de(etat, "decoupage")
    assert fa.reprendre_de(etat, "maitre")["lieux"] == ["phare", "phare"]
    assert fa.reprendre_de(etat, "deplier")["lieux"] == ["phare", "phare"]


def test_lot3_les_images_de_fiche_du_film_auto_passent_par_maison_par_defaut(fa, tmp_path):
    """Lot 3 (20/10) : l'image Gemini n'est pas gratuite (402) ; le film auto demande les images de fiche à la carte
    d'ici (« maison ») par défaut, le routeur reste au choix (`reglages["ou_fiches"]`), sans repli."""
    for reglage, attendu in ((None, "maison"), ("routeur", "routeur")):
        studio = FauxStudio()
        etat = fa.nouvel_etat("Oscar allume le phare. Un bateau rentre au port.", essai=True)
        if reglage:
            etat["reglages"]["ou_fiches"] = reglage
        fa.Film(etat, tmp_path / attendu, studio, chat, dormir=lambda s: None).derouler()
        assert etat["statut"] == "fini", etat["erreur"]
        corps = [x for m, c, x in studio.appels if m == "POST" and c.endswith(("/images/face", "/planche"))]
        assert corps == [{"ou": attendu}, {"ou": attendu}]


def test_l_essai_a_blanc_va_du_texte_au_film_par_les_routes_du_studio(fa, tmp_path):
    studio = FauxStudio()
    etat = fa.nouvel_etat("Oscar allume le phare. Un bateau rentre au port.", essai=True)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    routes = [c for m, c, _x in studio.appels if m == "POST"]
    assert routes[:4] == ["/video-h3/fiches", "/video-h3/fiches/f00000000002/images/face",
                          "/video-h3/fiches/f00000000002/planche", "/video-h3/scenario/decouper"]
    corps = dict((c, x) for m, c, x in studio.appels if m == "POST")
    # Essai à blanc : deux plans, maître de 124 images en 480p, sur la carte d'ici.
    assert len(corps["/video-h3/maitre"]["plans"]) == 2
    assert corps["/video-h3/maitre"]["longueur_maitre"] == 124 and corps["/video-h3/maitre"]["ou"] == "maison"
    # Itération MVP (08/10) : ni 4K ni musique ; le film monté est le résultat.
    assert not {"/chanson/creer", "/video-h3/finaliser", "/video-h3/musique"} & set(routes)
    assert etat["film"] == etat["film_monte"] and "film_4k" not in etat
    assert etat["faites"] == [e for e in fa.Film.ETAPES if e not in fa.Film.SANS_ESSAI]
    assert [j["etape"] for j in etat["journal"]].count("agrandir_saute") == 1
    assert json.loads((tmp_path / (etat["id"] + ".json")).read_text(encoding="utf-8"))["statut"] == "fini"


def test_le_maitre_fautif_est_rejoue_et_le_moins_fautif_deplie(fa, tmp_path):
    studio = FauxStudio(verdicts_maitre=("defaut", "defaut", "defaut"), refus_regles=True)
    etat = fa.nouvel_etat("Oscar allume le phare.")
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    maitres = [x for m, c, x in studio.appels if c == "/video-h3/maitre"]
    # Refus des règles : noté, puis « tourner quand même » ; trois essais, aucun « ok ».
    # Chaque essai repart sans forcer (04/10 : son image de départ est vérifiée).
    assert [x["forcer"] for x in maitres] == [False, True] * 3
    assert len(etat["maitres"]) == 3 and any(j["etape"] == "maitre_regles" for j in etat["journal"])
    deplier = next(x for m, c, x in studio.appels if c.endswith("/deplier"))
    assert deplier["forcer"] is True and deplier["definition"] == "768p"
    # Le maître en 480p (ses coupes franches), les plans dépliés en 768p.
    assert {x["definition"] for x in maitres} == {"480p"}


def test_une_etape_impossible_arrete_le_film_et_dit_pourquoi(fa, tmp_path):
    studio = FauxStudio()
    etat = fa.nouvel_etat("Oscar allume le phare.")

    def sans_montage(methode, chemin, corps=None):
        if chemin == "/video-h3/montage":
            return 404, {"detail": "Un des clips n'est plus sur ce Studio."}
        return studio(methode, chemin, corps)
    fa.Film(etat, tmp_path, sans_montage, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "arrete" and "Un des clips" in etat["erreur"]
    assert "deplier" in etat["faites"] and "montage" not in etat["faites"]
    # Reprise : les étapes faites ne sont pas refaites.
    avant = len(studio.appels)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini"
    assert not any(c == "/video-h3/maitre" for _m, c, _x in studio.appels[avant:])


def test_un_plan_refuse_par_le_juge_est_retourne_et_le_meilleur_garde(fa, tmp_path):
    # Plan 1 ok ; plan 2 refusé, retourné seul, et le second essai passe.
    studio = FauxStudio(verdicts_clips=("ok", "defaut", "ok"))
    etat = fa.nouvel_etat("Oscar allume le phare.", essai=True)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    depliers = [x for m, c, x in studio.appels if c.endswith("/deplier")]
    assert [x.get("plans") for x in depliers] == [None, [2]]
    # Le rejeu sait ce que le juge a vu dans l'essai refusé (audit du 04/10).
    assert depliers[1]["remarques"] == {"2": ["geste manquant"]} and "remarques" not in depliers[0]
    rejoue = next(j for j in etat["journal"] if j["etape"] == "clip_rejoue")
    assert etat["clips"][1]["job"] == rejoue["job"] and etat["clips"][1]["verdict"] == "ok"
    montage = next(x for m, c, x in studio.appels if c == "/video-h3/montage")
    assert montage["clips"] == [c["job"] for c in etat["clips"]]


def test_un_plan_en_halo_est_rejoue_sans_retoucher_son_depart(fa, tmp_path):
    """Jalon 0, 05/10 : le clip 4 de Leila s'éclaircit en halo (graine 104), la graine 204 le tient. Le juge
    le refuse, le plan est rejoué (graine neuve), et le halo ne va pas à la retouche de l'image de départ."""
    studio = FauxStudio(verdicts_clips=("ok", "halo", "ok"))
    etat = fa.nouvel_etat("Oscar allume le phare.", essai=True)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    depliers = [x for m, c, x in studio.appels if c.endswith("/deplier")]
    assert [x.get("plans") for x in depliers] == [None, [2]]
    assert depliers[1]["remarques"] == {"2": []} and "graine" not in depliers[1]
    assert etat["clips"][1]["verdict"] == "ok"


def test_un_plan_toujours_refuse_garde_le_moins_fautif(fa, tmp_path):
    studio = FauxStudio(verdicts_clips=("defaut", "defaut", "ok"))
    etat = fa.nouvel_etat("Oscar allume le phare.", essai=True)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    premier = etat["clips"][0]
    assert premier["essais"] == fa.ESSAIS_PLAN and premier["verdict"] == "defaut"


def test_le_son_des_clips_ou_le_juge_entend_des_paroles_est_coupe_au_montage(fa, tmp_path):
    """« Le robot perdu », 04/10 : H3 a fait parler Leila dans un plan sans réplique ; propriétaire :
    couper le son seulement des clips où le juge a entendu des paroles."""
    studio = FauxStudio()
    parlants = []

    def studio_parlant(methode, chemin, corps=None):
        code, rendu = studio(methode, chemin, corps)
        deplie = any(c.endswith("/deplier") for _m, c, _x in studio.appels)
        if chemin.endswith("/juger") and deplie and not parlants:
            parlants.append(chemin.split("/")[-2])
            rendu = {"verdict": "defaut", "defauts": [{"quoi": "Aucune réplique écrite ; le clip dit : « Bonjour »."}]}
        return code, rendu
    etat = fa.nouvel_etat("Oscar allume le phare.", essai=True)
    fa.Film(etat, tmp_path, studio_parlant, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    montage = next(x for m, c, x in studio.appels if c == "/video-h3/montage")
    # Le clip parlant a été retourné ; le second essai, juste, le remplace : rien n'est coupé.
    assert parlants and parlants[0] not in montage["clips"] and "muets" not in montage
    # Gardé (aucun autre essai), son son est coupé.
    etat["clips"][0].update(job=parlants[0], verdict="defaut",
                            defauts=["Aucune réplique écrite ; le clip dit : « Bonjour »."])
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).montage()
    montage = [x for m, c, x in studio.appels if c == "/video-h3/montage"][-1]
    assert montage["muets"] == [parlants[0]]


def test_le_maitre_choisi_par_le_proprietaire_est_deplie_le_premier(fa, tmp_path):
    """« Le robot perdu », 04/10, propriétaire : « prends l'essai 2 si égalité »."""
    studio = FauxStudio(verdicts_maitre=("defaut", "defaut", "defaut"))
    etat = fa.nouvel_etat("Oscar allume le phare.")
    film = fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None)
    for etape in fa.Film.ETAPES[:fa.Film.ETAPES.index("maitre") + 1]:
        getattr(film, etape)()
        etat["faites"].append(etape)
    deuxieme = etat["maitres"][1]["job"]
    etat["maitre_choisi"] = deuxieme
    film.derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    deplies = [c for m, c, x in studio.appels if c.endswith("/deplier")]
    assert deplies == ["/video-h3/maitre/%s/deplier" % deuxieme] and etat["maitre"]["job"] == deuxieme


def test_un_maitre_qui_ne_se_deplie_pas_laisse_la_place_au_suivant(fa, tmp_path):
    """Film « Le phare », 03/10 : le moins fautif des trois maîtres n'avait pas fait deux coupes."""
    studio = FauxStudio(verdicts_maitre=("defaut", "defaut", "defaut"))
    etat = fa.nouvel_etat("Oscar allume le phare.")
    film = fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None)
    film.deplier_vrai = film.deplier

    def deplier():
        studio.sans_coupe.add(etat["maitres"][0]["job"])
        film.deplier_vrai()
    film.deplier = deplier
    film.derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert etat["maitre"]["job"] == etat["maitres"][1]["job"]
    assert any(j["etape"] == "maitre_non_depliable" for j in etat["journal"])
    # Aucun ne se déplie : le film s'arrête et dit pourquoi.
    studio = FauxStudio(verdicts_maitre=("defaut", "defaut", "defaut"))
    etat = fa.nouvel_etat("Oscar allume le phare.")
    film = fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None)
    film.deplier_vrai = film.deplier

    def aucun():
        studio.sans_coupe.update(m["job"] for m in etat["maitres"])
        film.deplier_vrai()
    film.deplier = aucun
    film.derouler()
    assert etat["statut"] == "arrete" and "Aucun clip maître ne se déplie" in etat["erreur"]


def _verdict(*fautes, pas=0.125):
    """Un verdict « defaut » du juge, vu au pas du second regard : (t_s, quoi, cause) par faute, vue sur sa seule
    image (fin = t_s), ou (t_s, fin_s, quoi, cause), fin_s None quand le juge n'a pas dit sa fin."""
    defauts = []
    for f in fautes:
        t, fin, q, c = f if len(f) == 4 else (f[0], f[0], f[1], f[2])
        defauts.append(dict({"t_s": t, "pas": pas, "quoi": q, "cause": c}, **({"fin_s": fin} if fin is not None else {})))
    return {"verdict": "defaut", "defauts": defauts}


# Le plan 2 du film eb1712859bf8 (08/10) : faux de bout en bout, cité une fois, à sa première image.
FEMME = "Le personnage dans la vidéo est une jeune femme brune au lieu du vieux gardien de phare barbu fourni en référence."


def test_coupe_utile_ne_coupe_que_jusqu_a_la_fin_dite_de_chaque_faute(fa):
    """dsh3-14, 08/10 : la coupe va jusqu'à la fin que le juge donne à la faute, plus un pas ; sans fin, rien."""
    def juge(*fautes, pas=0.125):
        return dict(_verdict(*fautes, pas=pas), details=_verdict(*fautes, pas=pas)["defauts"])
    assert fa.coupe_utile(juge((0.0, "saut", "video"), pas=0.5)) == {"coupe_s": 0.5}
    assert fa.coupe_utile(juge((0.5, "saut", "video"), pas=0.5)) == {"coupe_s": 0.0}
    assert fa.coupe_utile(juge((0.0, 0.125, "saut", "video"))) == {"coupe_s": 0.25}   # images 1 à 2
    assert fa.coupe_utile(juge((0.0, "saut", "video"), (0.25, "flou", "image"))) == {"coupe_s": 0.5}
    # sans fin dite : le juge cite une faute de tout le plan à sa première image
    assert fa.coupe_utile(juge((0.0, None, "saut", "video"))) == {"coupe_s": 0.0}
    # une faute de personnage (faux, en double) n'est jamais coupable, même avec sa fin
    assert fa.coupe_utile(juge((0.0, "Personnage : deux gardiens à la fois", "video"))) == {"coupe_s": 0.0}
    assert fa.coupe_utile(juge((0.0, FEMME, "video"), pas=0.5)) == {"coupe_s": 0.0}
    # une faute de tout le clip, sans instant, sans pas, ou un verdict « ok » : rien à couper
    assert fa.coupe_utile(juge((0.0, HALO, "video"))) == {"coupe_s": 0.0}
    assert fa.coupe_utile({"verdict": "defaut", "details": [{"quoi": "saut", "pas": 0.125}]}) == {"coupe_s": 0.0}
    assert fa.coupe_utile({"verdict": "defaut", "details": [{"t_s": 0.0, "fin_s": 0.0, "quoi": "saut"}]}) == \
        {"coupe_s": 0.0}
    assert fa.coupe_utile({"verdict": "ok", "details": []}) == {"coupe_s": 0.0}


def test_routage_le_plan_2_du_film_du_phare_n_est_plus_garde_coupe(fa, tmp_path):
    """Film eb1712859bf8, 08/10 : le plan 2, une jeune femme au lieu du gardien, coupé 0,5 s et monté."""
    studio = FauxStudio(verdicts_clips=("ok", {"verdict": "defaut", "defauts": [
        {"t_s": 0.0, "pas": 0.5, "quoi": FEMME, "cause": "video"}]}, "ok"))
    etat = fa.nouvel_etat("Oscar allume le phare.", essai=True, routage=True)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert not etat["clips"][1].get("coupe_s")
    assert [x.get("plans") for m, c, x in studio.appels if c.endswith("/deplier")] == [None, [2]]
    assert "coupes" not in next(x for m, c, x in studio.appels if c == "/video-h3/montage")


def test_route_fautes_selon_la_cause(fa):
    details = [{"quoi": "geste manquant", "cause": "texte"}, {"quoi": "deux fillettes", "cause": "image"},
               {"quoi": "sans cause"}, {"quoi": "main fondue", "cause": "video"}, {"quoi": HALO, "cause": "image"}]
    assert fa.route_fautes(details) == (["deux fillettes", "sans cause"], ["geste manquant"])


def test_routage_un_plan_fautif_dans_son_debut_est_garde_coupe_sans_rejeu(fa, tmp_path):
    studio = FauxStudio(verdicts_clips=("ok", _verdict((0.25, "saut d'image", "video"))))   # 0,25 + 0,125
    etat = fa.nouvel_etat("Oscar allume le phare.", essai=True, routage=True)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert [x.get("plans") for m, c, x in studio.appels if c.endswith("/deplier")] == [None]
    assert etat["clips"][1]["coupe_s"] == 0.5
    montage = next(x for m, c, x in studio.appels if c == "/video-h3/montage")
    assert montage["coupes"] == {etat["clips"][1]["job"]: 0.5}


def test_routage_texte_va_aux_corrections_image_aux_remarques_video_nulle_part(fa, tmp_path):
    studio = FauxStudio(verdicts_clips=(
        _verdict((2.0, "geste manquant", "texte"), (3.0, "deux fillettes", "image"), (4.0, "main fondue", "video")),
        "ok", "ok"))
    etat = fa.nouvel_etat("Oscar allume le phare.", essai=True, routage=True)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    rejeu = [x for m, c, x in studio.appels if c.endswith("/deplier")][1]
    assert rejeu["plans"] == [1] and rejeu["remarques"] == {"1": ["deux fillettes"]}
    assert rejeu["corrections"] == {"1": ["geste manquant"]}
    assert etat["clips"][0]["verdict"] == "ok"


def test_routage_une_faute_video_seule_rejoue_sans_remarque_ni_correction(fa, tmp_path):
    studio = FauxStudio(verdicts_clips=(_verdict((3.0, "main fondue", "video")), "ok", "ok"))
    etat = fa.nouvel_etat("Oscar allume le phare.", essai=True, routage=True)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    rejeu = [x for m, c, x in studio.appels if c.endswith("/deplier")][1]
    assert rejeu["remarques"] == {"1": []} and "corrections" not in rejeu


def test_routage_la_meme_raison_deux_fois_arrete_les_rejeux(fa, tmp_path, monkeypatch):
    monkeypatch.setattr(fa, "ESSAIS_PLAN", 3)   # à 2 essais (le réglage du 08/10), la garde ne change rien
    meme = _verdict((3.0, "main fondue", "video"))
    studio = FauxStudio(verdicts_clips=(meme, meme, meme, "ok"))
    etat = fa.nouvel_etat("Oscar allume le phare.", essai=True, routage=True)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert etat["clips"][0]["essais"] == 2 < fa.ESSAIS_PLAN
    assert any(j["etape"] == "meme_refus" and j.get("plan") == 1 for j in etat["journal"])


def test_routage_le_maitre_refuse_deux_fois_pour_la_meme_raison_n_est_plus_rejoue(fa, tmp_path):
    studio = FauxStudio(verdicts_maitre=("defaut", "defaut", "defaut"))
    etat = fa.nouvel_etat("Oscar allume le phare.", routage=True)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert len(etat["maitres"]) == 2
    assert any(j["etape"] == "meme_refus" and j.get("maitre") for j in etat["journal"])
    # sans routage, rien ne change : trois essais
    studio = FauxStudio(verdicts_maitre=("defaut", "defaut", "defaut"))
    etat = fa.nouvel_etat("Oscar allume le phare.")
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert len(etat["maitres"]) == 3


def test_routage_une_faute_de_personnage_qui_survit_a_un_rejeu_video_passe_image(fa, tmp_path, monkeypatch):
    """dsh3-14, 08/10 (film eb1712859bf8, plan 1) : la graine neuve n'a rien changé à la jeune femme."""
    monkeypatch.setattr(fa, "ESSAIS_PLAN", 3)
    faux = {"verdict": "defaut", "defauts": [{"t_s": 0.0, "pas": 0.5, "quoi": FEMME, "cause": "video"}]}
    studio = FauxStudio(verdicts_clips=(faux, faux, "ok", "ok"))
    etat = fa.nouvel_etat("Oscar allume le phare.", essai=True, routage=True)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    rejeux = [x for m, c, x in studio.appels if c.endswith("/deplier")][1:]
    # 1er rejeu : « video », graine neuve seule ; elle survit : au 2e, elle va à la retouche de l'image de départ
    assert rejeux[0]["remarques"] == {"1": []} and rejeux[1]["remarques"] == {"1": [FEMME]}
    assert any(j["etape"] == "cause_reclassee" and j["plan"] == 1 for j in etat["journal"])


def test_routage_une_faute_de_personnage_venue_du_maitre_est_dite_sans_rejeu(fa, tmp_path):
    """dsh3-14, 08/10 (film eb1712859bf8) : le maître avait déjà la jeune femme ; les plans partent de son image
    (« aucun personnage nommé : image du maître ») : rejouer le plan n'y change rien."""
    maitre = {"verdict": "defaut", "defauts": [{"t_s": 1.0, "quoi": "Le personnage présent est une jeune femme au "
                                                                  "lieu du vieux gardien."}]}
    faux = {"verdict": "defaut", "defauts": [{"t_s": 0.0, "pas": 0.5, "quoi": FEMME, "cause": "video"}]}
    base = FauxStudio(verdicts_maitre=(maitre,), verdicts_clips=(faux, "ok"))

    def studio(methode, chemin, corps=None):
        code, rendu = base(methode, chemin, corps)
        if chemin.endswith("/deplier") and code == 200:
            rendu = dict(rendu, retouches={"1": "aucun personnage nommé : image du maître",
                                           "2": "aucun personnage nommé : image du maître"})
        return code, rendu
    etat = fa.nouvel_etat("Oscar allume le phare.", essai=True, routage=True)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert [x.get("plans") for m, c, x in base.appels if c.endswith("/deplier")] == [None]   # aucun rejeu
    amont = [j for j in etat["journal"] if j["etape"] == "cause_amont"]
    assert [(j["plan"], j["cause_amont"]) for j in amont] == [(1, "maitre")] and etat["clips"][0]["cause_amont"]


SENS_MAITRE = "Sens : le gardien descend l'escalier au lieu de monter."
SENS_CLIP = "Sens : le gardien descend les marches au lieu de les monter, de l'image 1 à la dernière."


@pytest.mark.parametrize("maitre_sens, rejeux", [(True, 0), (False, 1)])
def test_routage_une_faute_de_sens_venue_du_maitre_est_dite_sans_rejeu(fa, tmp_path, maitre_sens, rejeux):
    """Spec H (dsh3-97, 10/10), film c2cff : le maître descend au lieu de monter, le clip déplié aussi (ses clés sont
    celles du maître). Le maître avait la faute : « cause_amont » maître, sans condition de retouche, aucun rejeu.
    Le maître sans faute de sens : le rejeu vidéo comme avant."""
    maitre = {"verdict": "defaut", "defauts": [{"t_s": 1.0, "quoi": SENS_MAITRE if maitre_sens else
                                                "La lanterne change de main."}]}
    faux = {"verdict": "defaut", "defauts": [{"t_s": 0.0, "pas": 0.5, "quoi": SENS_CLIP, "cause": "video"}]}
    studio = FauxStudio(verdicts_maitre=(maitre,), verdicts_clips=(faux, "ok", "ok"))
    etat = fa.nouvel_etat("Oscar monte au phare.", essai=True, routage=True)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert len([x for m, c, x in studio.appels if c.endswith("/deplier")]) - 1 == rejeux
    amont = [j for j in etat["journal"] if j["etape"] == "cause_amont"]
    assert [(j["plan"], j["cause_amont"], j["defauts"]) for j in amont] == (
        [(1, "maitre", [SENS_CLIP])] if maitre_sens else [])
    assert not fa._personnage_faux(SENS_CLIP) and not fa._personnage_faux(SENS_MAITRE)
    assert fa._personnage_faux("Personnage : une jeune femme au lieu du gardien.")


# Les films auto enregistrés du Studio (/config/h3-films-auto) et le jugement de chacun de leurs travaux, tels quels
# (08/10, demande du propriétaire : vérifier le juge et le routage sur les journaux réels, sans carte).
# Écarts de raccord mesurés le 08/10 sur les vidéos de ces travaux (montage.ecart_de_raccord : dernière image du plan
# k, première du plan k+1, gris 160x90), par les 8 premiers caractères des deux travaux.
RACCORDS_MESURES = {("05169655", "cf58ee8a"): 1.73, ("9c1d99ed", "cf58ee8a"): 1.61,
                    ("269a5e37", "68635c34"): 14.27, ("8cefb447", "68635c34"): 14.51}
FILMS_JUGES = json.loads((Path(__file__).parent / "fixtures" / "films_auto_juges.json").read_text(encoding="utf-8"))


def rejouer_routage(fa, tmp_path, fid, film=None, plans_du_film=None, jugements=None, deplies=None):
    """Film._deplies_par_cause sur un film enregistré : chaque jugement est celui du travail réel ; un rejeu que le
    film n'a pas fait reçoit le dernier jugement réel de son plan (H3 refait la même chose). `plans_du_film` :
    {"plans", "fiches"} mis dans l'état ; `jugements` remplace ceux de la fixture ; `deplies` reçoit le corps de
    chaque demande de rejeu."""
    f = FILMS_JUGES[fid]
    j = {e["etape"]: e for e in f["journal"] if e["etape"] in ("maitre", "deplier")}
    plans = {}
    for e in f["journal"]:
        if e["etape"] in ("clip", "clip_rejoue"):
            plans.setdefault(e["plan"], []).append(e["job"])
    jugements, faits, n = dict(jugements or f["jugements"]), {k: 0 for k in plans}, [0]

    def studio(methode, chemin, corps=None):
        if methode == "GET":
            return 200, {"id": chemin.split("/")[-1], "status": "succeeded"}
        if chemin == "/video-h3/raccord":
            cle = (corps["avant"][:8], corps["apres"][:8])
            return (200, {"ecart": RACCORDS_MESURES[cle]}) if cle in RACCORDS_MESURES else (404, {"detail": "?"})
        if chemin.endswith("/juger"):
            return 200, jugements[chemin.split("/")[-2]]
        if chemin.endswith("/deplier"):
            if deplies is not None:
                deplies.append(corps)
            k = corps["plans"][0]
            faits[k] += 1
            reels = plans[k]
            if faits[k] < len(reels):
                return 200, {"clips": [reels[faits[k]]]}
            n[0] += 1
            jid = "rejeu%027d" % n[0]
            jugements[jid] = jugements[reels[-1]]
            return 200, {"clips": [jid]}
        return 404, {"detail": chemin}
    etat = fa.nouvel_etat("Rejeu du film %s." % fid, essai=True, routage=True)
    etat.update(plans_du_film or {})
    etat["clips"] = [{"job": plans[k][0]} for k in sorted(plans)]
    cles = j["deplier"].get("cles") or []
    for k, c in enumerate(etat["clips"]):
        if 0 < k < len(cles) and cles[k][0] == cles[k - 1][1]:
            c["suite"] = True
    m = {"job": j["maitre"]["job"], "verdict": j["maitre"]["verdict"],
         "defauts": jugements[j["maitre"]["job"]]["defauts"]}
    film = film or fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None)
    film._deplies_par_cause(m, j["deplier"].get("retouches") or {})
    film._raccords()
    return etat


def test_le_film_du_phare_rejoue_sur_son_journal_reel(fa, tmp_path):
    """Film eb1712859bf8 (08/10, 24 min pour 2 clips) : le maître montrait déjà une jeune femme en double au lieu
    du gardien, les plans partaient de son image (aucun personnage nommé), et le plan 2, faux de bout en bout, était
    gardé coupé de 0,5 s."""
    etat = rejouer_routage(fa, tmp_path, "eb1712859bf84052914f5f6d9fe0cc67")
    un, deux = etat["clips"]
    assert not deux.get("coupe_s") and not un.get("coupe_s")
    assert [(e["plan"], e["cause_amont"]) for e in etat["journal"] if e["etape"] == "cause_amont"] == \
        [(1, "maitre"), (2, "maitre")]
    # plan 1 (personnage + téléportation + halo) rejoué une fois, texte réécrit pour la téléportation ; la jeune
    # femme y survit à la graine neuve : reclassée « image », pour la retouche du rejeu suivant
    rejeux = [e for e in etat["journal"] if e["etape"] == "clip_rejoue"]
    assert [e["plan"] for e in rejeux] == [1]
    assert [e["plan"] for e in etat["journal"] if e["etape"] == "cause_reclassee"] == [1]
    # plan 2 : la seule faute vient du maître ; pas de rejeu pour rien
    assert deux["essais"] == 1
    # « glitch vers 5 s » : le plan 2 est une suite (clés (0, 62), (62, 123)), jamais coupé ; son raccord est vérifié
    assert deux["suite"] and not un.get("suite")
    assert [(e["plan"], e["ecart"]) for e in etat["journal"] if e["etape"].startswith("raccord")] == [
        (2, RACCORDS_MESURES[(un["job"][:8], "cf58ee8a")])]
    assert [e["etape"] for e in etat["journal"] if e["etape"].startswith("raccord")] == ["raccord"]


def test_le_raccord_casse_du_robot_perdu_est_dit_avant_le_montage(fa, tmp_path):
    """« Le robot perdu » (d3e2bf9a299d), plans 7-8 : l'image de départ du plan 8 retouchée (le robot déplacé), écart
    14,27 à la jonction ; aucun premier essai ne raccorde mieux : dit, et gardé."""
    etat = rejouer_routage(fa, tmp_path, "d3e2bf9a299d464bb02f72a558ff43db")
    casses = [e for e in etat["journal"] if e["etape"] == "raccord_casse"]
    assert [(e["plan"], e["ecart"]) for e in casses] == [(8, RACCORDS_MESURES[(etat["clips"][6]["job"][:8], "68635c34")])]
    assert "raccord_origine" not in [e["etape"] for e in etat["journal"]]


# Les fiches et les plans des 16 films de FILMS_JUGES, lus au Studio le 08/10 (5 films arrêtés avant le découpage).
FILMS_PLANS = json.loads((Path(__file__).parent / "fixtures" / "films_auto_plans.json").read_text(encoding="utf-8"))["films"]


def test_sur_les_16_films_juges_aucune_faute_de_personnage_n_etait_dite_texte(fa, tmp_path):
    """Spec D1 (dsh3-14, 08/10), mesurée sur les jugements réels : 35 fautes de personnage, toutes « video » (32 dans
    un plan qui nomme une fiche) ; la règle ne change aucun verdict enregistré."""
    nomme_la_fiche = importlib.import_module("video_h3").nomme_la_fiche
    vues, changees = {}, []
    for fid, f in FILMS_JUGES.items():
        etat = fa.nouvel_etat("Rejeu du film %s." % fid, essai=True)
        etat.update(FILMS_PLANS[fid] or {})
        film = fa.Film(etat, tmp_path, None, chat, dormir=lambda s: None)
        n_clip = 0
        for e in f["journal"]:
            n_clip += e["etape"] == "clip"
            if e["etape"] not in ("clip", "clip_rejoue") or e["job"] not in f["jugements"]:
                continue
            k = e.get("plan") or n_clip   # avant le 08/10, les clips dans l'ordre des plans
            details = [dict(x) for x in f["jugements"][e["job"]]["defauts"] if isinstance(x, dict)]
            avant = [x.get("cause") for x in details]
            film._identite_vers_image(k - 1, details)
            changees += [(fid, k, x["quoi"]) for x, c in zip(details, avant) if x.get("cause") != c]
            plans = etat.get("plans") or []
            plan = plans[k - 1] if k <= len(plans) else None
            for x in details:
                if fa._personnage_faux(x.get("quoi")):
                    cle = (x.get("cause"), plan is not None and any(nomme_la_fiche(plan, g["nom"])
                                                                    for g in etat.get("fiches") or []))
                    vues[cle] = vues.get(cle, 0) + 1
    assert changees == []
    assert vues == {("video", True): 32, ("video", False): 3}


# Le seul cas réel vu (dsh3-14) : film 5167994355d0, repris d'eb1712, rejeu du plan 1 (73868265), la jeune femme au
# lieu du gardien dite « texte » ; le texte disait « A character », la fiche n'y était pas nommée.
JUGE_5167 = json.loads((Path(__file__).parent / "fixtures" / "juge_personnage_texte_5167.json").read_text(encoding="utf-8"))


def test_le_cas_reel_de_5167_reste_texte_et_passe_image_une_fois_la_fiche_nommee(fa, tmp_path):
    def causes(plans):
        etat = dict(fa.nouvel_etat("Rejeu du film 5167.", essai=True), plans=plans, fiches=JUGE_5167["fiches"])
        details = [dict(x) for x in JUGE_5167["jugement"]["defauts"]]
        fa.Film(etat, tmp_path, None, chat, dormir=lambda s: None)._identite_vers_image(JUGE_5167["plan"] - 1, details)
        return [x["cause"] for x in details], [e["etape"] for e in etat["journal"]]
    assert causes(JUGE_5167["plans"]) == (["texte", "video", "video"], [])   # « A character » : le texte en cause
    nomme = json.loads(json.dumps(JUGE_5167["plans"]).replace("A character", "Le vieux gardien de phare"))
    assert causes(nomme) == (["image", "video", "video"], ["cause_identite"])


def _eb1712_personnage_texte():
    """Les jugements réels d'eb1712, la jeune femme au lieu du gardien du plan 1 dite « texte » (le cas de la spec)."""
    jugements = json.loads(json.dumps(FILMS_JUGES["eb1712859bf84052914f5f6d9fe0cc67"]["jugements"]))
    for jid in ("05169655", "9c1d99ed"):
        for x in next(v for k, v in jugements.items() if k.startswith(jid))["defauts"]:
            if "au lieu du vieux gardien" in x["quoi"]:
                x["cause"] = "texte"
    return jugements


def test_une_faute_de_personnage_dite_texte_va_a_la_retouche_quand_le_plan_nomme_la_fiche(fa, tmp_path):
    fid = "eb1712859bf84052914f5f6d9fe0cc67"
    nomme = json.loads(json.dumps(FILMS_PLANS[fid], ensure_ascii=False).replace(
        "A character", "Le vieux gardien de phare").replace("a character", "le vieux gardien de phare"))
    deplies = []
    etat = rejouer_routage(fa, tmp_path, fid, plans_du_film=nomme, jugements=_eb1712_personnage_texte(),
                           deplies=deplies)
    identite = [e for e in etat["journal"] if e["etape"] == "cause_identite"]
    assert [(e["plan"], e["cause"]) for e in identite] == [(1, "image")] * 2   # le premier jugement, puis le rejeu
    femme = identite[0]["quoi"]
    assert femme in deplies[0]["remarques"]["1"] and femme not in str(deplies[0].get("corrections"))
    # le maître l'avait déjà : la cause amont reste dite, et le plan 2 n'est pas rejoué pour elle seule
    assert [(e["plan"], e["cause_amont"]) for e in etat["journal"] if e["etape"] == "cause_amont"] == \
        [(1, "maitre"), (2, "maitre")]


def test_sans_la_fiche_nommee_la_faute_de_personnage_reste_texte(fa, tmp_path):
    """eb1712 tel qu'il était (« A character » dans le texte) : le texte est bien en cause, il est réécrit."""
    fid = "eb1712859bf84052914f5f6d9fe0cc67"
    deplies = []
    etat = rejouer_routage(fa, tmp_path, fid, plans_du_film=FILMS_PLANS[fid], jugements=_eb1712_personnage_texte(),
                           deplies=deplies)
    assert "cause_identite" not in [e["etape"] for e in etat["journal"]]
    assert any("au lieu du vieux gardien" in q for q in deplies[0]["corrections"]["1"])


def test_aucun_film_enregistre_n_est_coupe_sans_la_fin_de_ses_fautes(fa, tmp_path):
    """Les jugements enregistrés avant le 08/10 ne disent pas la fin d'une faute : rien n'y est coupable, et le
    routage (route_fautes, _rang) les lit tous."""
    vus = 0
    for fid, f in FILMS_JUGES.items():
        for jid, ju in f["jugements"].items():
            details = [{k: x[k] for k in ("t_s", "fin_s", "pas", "quoi", "cause") if k in x} for x in ju["defauts"]]
            c = {"verdict": ju["verdict"], "defauts": [x.get("quoi") for x in details], "details": details}
            assert fa.coupe_utile(c) == {"coupe_s": 0.0}, (fid, jid)
            fa.route_fautes(details)
            fa._rang(dict(c, coupe_s=0.0))
            vus += 1
    assert vus >= 90


def test_hors_essai_le_film_a_toujours_sa_4k_et_sa_musique(fa, tmp_path):
    studio = FauxStudio()
    etat = fa.nouvel_etat("Oscar allume le phare. Un bateau rentre au port.")
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    corps = dict((c, x) for m, c, x in studio.appels if m == "POST")
    assert corps["/chanson/creer"]["ou"] == "modal" and corps["/chanson/creer"]["lora"] is True
    assert corps["/video-h3/finaliser"] == {"job": etat["film_monte"], "echelle": "4k", "ou": "maison"}
    assert corps["/video-h3/musique"]["film"] == etat["film_4k"] and etat["film"] != etat["film_monte"]
    assert studio.jobs[etat["film_4k"]].get("finalisation") is None   # le film, pas la finalisation
    assert etat["faites"] == list(fa.Film.ETAPES)
    assert "agrandir_saute" not in [j["etape"] for j in etat["journal"]]


def test_l_essai_ne_redemande_ni_le_decoupage_ni_l_image_de_depart(fa, tmp_path):
    """Itération MVP (08/10, 24 min pour 2 clips) : un 502 du découpage arrête l'essai ; les règles de l'image de
    départ du maître sont notées et le tournage forcé suit, sans redemande."""
    class Rate(FauxStudio):
        def __call__(self, methode, chemin, corps=None):
            if chemin == "/video-h3/scenario/decouper":
                self.appels.append((methode, chemin, corps))
                return 502, {"detail": "Le découpage a inventé ou changé une réplique : réessayez."}
            return super().__call__(methode, chemin, corps)
    studio = Rate()
    etat = fa.nouvel_etat("Oscar allume le phare.", essai=True)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "arrete" and "502" in etat["erreur"]
    assert [c for m, c, _x in studio.appels].count("/video-h3/scenario/decouper") == 1

    class Depart(FauxStudio):
        def __call__(self, methode, chemin, corps=None):
            if chemin == "/video-h3/maitre" and not corps.get("forcer"):
                self.appels.append((methode, chemin, json.loads(json.dumps(corps))))
                return 409, {"detail": "Règles non suivies : plan 1, règle 2 : L'image de départ montre une rue."}
            return super().__call__(methode, chemin, corps)
    studio = Depart()
    etat = fa.nouvel_etat("Oscar allume le phare.", essai=True)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert [x["forcer"] for m, c, x in studio.appels if c == "/video-h3/maitre"] == [False, True]
    etapes = [j["etape"] for j in etat["journal"]]
    assert etapes.count("maitre_depart_regles_ignorees") == 1 and "maitre_depart_refuse" not in etapes


def test_un_film_repris_d_une_etape_ne_refait_pas_l_avant(fa, tmp_path):
    """Itération MVP (08/10) : repartir du maître de eb1712 pour régler le routage, sans découpage ni maître."""
    source = fa.nouvel_etat("Oscar allume le phare. Un bateau rentre au port.", essai=True)
    fa.Film(source, tmp_path, FauxStudio(), chat, dormir=lambda s: None).derouler()
    assert source["statut"] == "fini", source["erreur"]
    avant = json.dumps(source, sort_keys=True)

    etat = fa.reprendre_de(source, "maitre", routage=True)
    assert json.dumps(source, sort_keys=True) == avant   # la source est intacte
    assert etat["id"] != source["id"] and etat["repris_de"] == {"film": source["id"], "etape": "maitre"}
    assert etat["faites"] == ["personnages", "decoupage"] and etat["reglages"]["routage"] is True
    assert not {"maitres", "clips", "film_monte", "film"} & set(etat) and etat["plans"] == source["plans"]
    studio = FauxStudio()
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    routes = [c for m, c, _x in studio.appels if m == "POST"]
    assert "/video-h3/scenario/decouper" not in routes and "/video-h3/fiches" not in routes
    assert routes.count("/video-h3/maitre") == 1
    assert [j["etape"] for j in etat["journal"]].count("repris") == 1

    etat = fa.reprendre_de(source, "deplier")
    assert "routage" not in etat["reglages"] and etat["maitre"] == source["maitre"]
    studio = FauxStudio()
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    routes = [c for m, c, _x in studio.appels if m == "POST"]
    assert "/video-h3/maitre" not in routes and any(c.endswith("/deplier") for c in routes)

    with pytest.raises(ValueError, match="inconnue"):
        fa.reprendre_de(source, "agrandir")
    with pytest.raises(ValueError, match="étapes d'avant"):
        fa.reprendre_de(dict(source, faites=["personnages"]), "deplier")


# L'état réel du film b2faa (08/10, pendant son dépliage) : 40 lignes, dont trois « repris » d'anciens films.
B2FAA = json.loads((Path(__file__).parent / "fixtures" / "film_b2faa.json").read_text(encoding="utf-8"))["film"]


def test_un_film_repris_de_b2faa_plie_le_journal_copie_en_une_ligne(fa):
    """Spec D2 (dsh3-14, 08/10) : chaque ligne copiée porte `herite`, rien n'est retiré du JSON, et le journal à lire
    commence par « journal de b2faa… (40 étapes) », puis la ligne « repris » du nouveau film."""
    source = json.loads(json.dumps(B2FAA))
    etat = fa.reprendre_de(source, "decoupage")
    assert source == B2FAA   # la source est intacte
    copie, neuf = etat["journal"][:-1], etat["journal"][-1]
    assert len(copie) == len(B2FAA["journal"]) == 40
    assert all(e["herite"] == B2FAA["id"] for e in copie)
    assert [{k: v for k, v in e.items() if k != "herite"} for e in copie] == B2FAA["journal"]
    assert neuf["etape"] == "repris" and "herite" not in neuf
    lu = fa.journal_replie(etat["journal"])
    assert lu[0] == {"replie": True, "herite": B2FAA["id"], "etapes": 40,
                     "texte": "journal de %s (40 étapes)" % B2FAA["id"]}
    assert lu[1:] == [neuf]
    # Repris une seconde fois : chaque ligne garde son film d'origine (revue du 09/10) — les 40 de b2faa, puis la
    # ligne « repris » du film d'avant ; une ligne qui n'est pas un objet est gardée telle quelle.
    encore = fa.reprendre_de(dict(etat, faites=["personnages"], journal=etat["journal"] + ["ligne brute"]),
                             "decoupage")
    lu = fa.journal_replie(encore["journal"])
    assert [x.get("texte") or x["etape"] if isinstance(x, dict) else x for x in lu] == [
        "journal de %s (40 étapes)" % B2FAA["id"], "journal de %s (1 étape)" % etat["id"], "ligne brute", "repris"]
    # Un journal sans copie se lit tel quel ; un film d'avant le 08/10 aussi (b2faa n'a aucun `herite`).
    assert fa.journal_replie(B2FAA["journal"]) == B2FAA["journal"]
    assert fa.journal_replie([]) == []


def test_une_suite_n_est_jamais_coupee(fa):
    """Film eb1712, « glitch vers 5 s » : la coupe du début d'une suite retire le mouvement qui raccorde."""
    v = _verdict((0.0, 0.125, "Un éclair blanc.", "video"))
    c = dict(v, details=v["defauts"])
    assert fa.coupe_utile(c)["coupe_s"] > 0
    assert fa.coupe_utile(c, suite=True) == {"coupe_s": 0.0}


def _film_raccords(fa, tmp_path, ecarts, origine_a=None):
    """Deux plans, le second une suite, le premier rejoué ; `ecarts` : {(avant, apres) : écart}."""
    def studio(methode, chemin, corps=None):
        return 200, {"ecart": ecarts[(corps["avant"], corps["apres"])]}
    etat = fa.nouvel_etat("Oscar monte.", essai=True, routage=True)
    o = origine_a or {"job": "a1", "verdict": "defaut", "defauts": ["Un éclair."], "details": []}
    etat["clips"] = [{"job": "a2", "verdict": "defaut", "defauts": ["Un éclair."], "details": [], "origine": o},
                     {"job": "b1", "suite": True, "verdict": "ok", "defauts": [], "details": [],
                      "origine": {"job": "b1", "verdict": "ok", "defauts": [], "details": []}}]
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None)._raccords()
    return etat


def test_une_jonction_cassee_reprend_le_premier_essai_qui_raccorde(fa, tmp_path):
    etat = _film_raccords(fa, tmp_path, {("a2", "b1"): 14.3, ("a1", "b1"): 1.7})
    assert [e["etape"] for e in etat["journal"] if e["etape"].startswith("raccord")] == ["raccord_casse",
                                                                                         "raccord_origine"]
    assert [c["job"] for c in etat["clips"]] == ["a1", "b1"]
    # un premier essai avec une faute d'identité n'est jamais repris : la jonction reste cassée, et dite
    faux = {"job": "a1", "verdict": "defaut", "defauts": ["Personnage : une jeune femme au lieu du gardien."],
            "details": []}
    etat = _film_raccords(fa, tmp_path, {("a2", "b1"): 14.3, ("a1", "b1"): 1.7}, origine_a=faux)
    assert [e["etape"] for e in etat["journal"] if e["etape"].startswith("raccord")] == ["raccord_casse"]
    assert [c["job"] for c in etat["clips"]] == ["a2", "b1"]
    # sous le seuil : vérifié, rien ne change
    etat = _film_raccords(fa, tmp_path, {("a2", "b1"): 1.6})
    assert [(e["etape"], e["ecart"]) for e in etat["journal"] if e["etape"].startswith("raccord")] == [("raccord", 1.6)]


def test_les_fiches_d_une_sequence_se_trouvent_sans_la_casse(fa):
    """08/10, eb1712 : le découpage nomme désormais la fiche ; le maître ne reçoit que les fiches nommées."""
    gardien, autre = {"id": "a", "nom": "le vieux gardien de phare"}, {"id": "b", "nom": "Mila"}
    film = type("F", (), {"etat": {"fiches": [gardien, autre]}})()
    assert fa.Film._fiches_de(film, "Medium shot. Le vieux gardien de phare climbs the steps.") == [gardien]
    # aucune nommée (« A character ») : toutes, comme avant
    assert fa.Film._fiches_de(film, "Medium shot. A character climbs the steps.") == [gardien, autre]


def test_le_film_auto_decoupe_par_la_route_qui_exige_le_nom_des_fiches(fa, tmp_path):
    """08/10, eb1712 : le contrôle du nom vit dans /video-h3/scenario/decouper ; le film y passe, fiches comprises,
    et son refus (« ne nomme pas les personnages de leurs fiches ») arrête un essai en le disant."""
    refus = ("Le découpage ne nomme pas les personnages de leurs fiches (plan 1 : « A character » au lieu de "
             "« le vieux gardien de phare ») : réessayez.")

    class Anonyme(FauxStudio):
        def __call__(self, methode, chemin, corps=None):
            if chemin == "/video-h3/scenario/decouper":
                self.appels.append((methode, chemin, corps))
                return 502, {"detail": refus}
            return super().__call__(methode, chemin, corps)
    studio = Anonyme()
    etat = fa.nouvel_etat("Leila trouve un robot.", essai=True, duree_s=30)
    fa.Film(etat, tmp_path, studio, chat_sf, dormir=lambda s: None).derouler()
    decoupes = [x for m, c, x in studio.appels if c == "/video-h3/scenario/decouper"]
    # chaque séquence reçoit les fiches qu'elle nomme
    assert len(decoupes) == 1 and decoupes[0]["fiches"] and set(decoupes[0]["fiches"]) <= {f["id"] for f in etat["fiches"]}
    assert etat["statut"] == "arrete" and "ne nomme pas les personnages" in etat["erreur"]
    # Hors essai : deux demandes de plus, chacune notée avec la raison.
    etat = fa.nouvel_etat("Leila trouve un robot.", duree_s=30)
    fa.Film(etat, tmp_path, Anonyme(), chat_sf, dormir=lambda s: None).derouler()
    assert [j.get("erreur", "")[:40] for j in etat["journal"] if j["etape"] == "decoupage_reessaye"] == [refus[:40]] * 2


def test_un_decoupage_refuse_garde_au_journal_sa_raison_sa_redemande_et_ses_plans(fa, tmp_path):
    """dsh3-14, 12/10, film 99866da7 : arrêté sur « refait le mouvement » sans les réponses du chat, diagnostic
    impossible. Le 502 du découpage (raison, redemande, plans bornés par la route) part au journal avant l'arrêt."""
    refus = "Le découpage fait refaire un mouvement (plan 3 : Le vieux gardien refait le mouvement du plan 2) : réessayez."
    plans = [{"enchainement": "coupe", "elements": [{"nom": "Le vieux gardien", "mouvement": "climbs the stairs"}]},
             {"enchainement": "suite", "elements": [{"nom": "Le vieux gardien", "mouvement": "climbs the stairs"}]}]

    class Refait(FauxStudio):
        def __call__(self, methode, chemin, corps=None):
            if chemin == "/video-h3/scenario/decouper":
                self.appels.append((methode, chemin, corps))
                return 502, {"detail": refus, "redemande": "In shot 2, ... does again the movement", "plans": plans}
            return super().__call__(methode, chemin, corps)
    etat = fa.nouvel_etat("Leila trouve un robot.", essai=True, duree_s=30)
    fa.Film(etat, tmp_path, Refait(), chat_sf, dormir=lambda s: None).derouler()
    assert etat["statut"] == "arrete" and "refait le mouvement" in etat["erreur"]
    ligne, = [j for j in etat["journal"] if j["etape"] == "decoupage_refuse"]
    assert ligne["raison"] == refus and "does again the movement" in ligne["redemande"] and ligne["plans"] == plans
    # Hors essai, chaque nouvelle demande garde aussi la sienne ; un 502 sans plans (lecture) n'ajoute rien.
    etat = fa.nouvel_etat("Leila trouve un robot.", duree_s=30)
    fa.Film(etat, tmp_path, Refait(), chat_sf, dormir=lambda s: None).derouler()
    assert [bool(j.get("plans")) for j in etat["journal"] if j["etape"] in ("decoupage_reessaye", "decoupage_refuse")] \
        == [True, True, True]
    assert fa._refus_du_decoupage({"detail": "illisible"}) == {} and fa._refus_du_decoupage("texte") == {}


def test_tourner_quand_meme_reprend_les_images_de_depart_du_refus(fa, tmp_path):
    """Film d151, 08/10 : le 409 des règles jetait les images de départ ; le POST forcé en redessinait 3 chez
    Modal. Il reprend celles que le refus joint ; l'essai suivant redessine la sienne (il repart sans forcer)."""
    depart = {"image_depart": "a" * 24, "description_depart": "un escalier de phare"}

    class Refus(FauxStudio):
        def __call__(self, methode, chemin, corps=None):
            if chemin == "/video-h3/maitre" and not corps.get("forcer"):
                self.appels.append((methode, chemin, json.loads(json.dumps(corps))))
                return 409, {"detail": {"message": "Règles non suivies : plan 1, règle 6 : Compté : a lantern ×0.",
                                        "regles": [], "passe_droit": True, "departs": {"1": depart}}}
            return super().__call__(methode, chemin, corps)
    studio = Refus(verdicts_maitre=("defaut", "ok"))
    etat = fa.nouvel_etat("Oscar allume le phare.")
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    maitres = [x for m, c, x in studio.appels if c == "/video-h3/maitre"]
    # hors essai : le départ refusé est d'abord redemandé (DEPART_REDEMANDES), puis forcé avec le dernier départ
    forces = [x for x in maitres if x["forcer"]]
    assert len(forces) == 2 and all(x["plans"][0]["image_depart"] == "a" * 24 for x in forces)
    assert all("image_depart" not in p for x in maitres if not x["forcer"] for p in x["plans"])
    assert fa.avec_departs([{"image_paroles": "x"}], {"detail": "texte"}) == [{"image_paroles": "x"}]


def test_un_film_arrete_a_la_demande_finit_son_travail_puis_se_reprend(fa, tmp_path):
    """dsh3-14, 08/10 : d151 tournait Qwen chez Modal sans moyen de l'arrêter. Le drapeau posé par /arreter
    est lu avant chaque nouveau travail : le maître lancé finit seul, rien d'autre ne part."""
    etat = fa.nouvel_etat("Oscar allume le phare.")

    class Arrete(FauxStudio):
        def __call__(self, methode, chemin, corps=None):
            rendu = super().__call__(methode, chemin, corps)
            if chemin == "/video-h3/maitre":
                fa.drapeau_arret(tmp_path, etat["id"]).touch()   # demandé pendant que le maître tourne
            return rendu
    studio = Arrete()
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "arrete" and etat["erreur"] == fa.ARRET_DEMANDE
    assert "maitre" not in etat["faites"] and "decoupage" in etat["faites"]
    apres = [(m, c) for m, c, _x in studio.appels[[c for _m, c, _x in studio.appels].index("/video-h3/maitre") + 1:]]
    assert all(m == "GET" for m, _c in apres), apres   # ni juge ni dépliage après la demande
    # Reprise (la route efface le drapeau) : le film repart de « maitre » et finit.
    fa.drapeau_arret(tmp_path, etat["id"]).unlink()
    etat.update(statut="en cours", erreur="")
    fa.Film(etat, tmp_path, FauxStudio(), chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]


def test_le_drapeau_d_arret_se_lit_aussi_entre_deux_etapes(fa, tmp_path):
    etat = fa.nouvel_etat("Oscar allume le phare.")
    fa.drapeau_arret(tmp_path, etat["id"]).touch()
    studio = FauxStudio()
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "arrete" and etat["erreur"] == fa.ARRET_DEMANDE
    assert etat["faites"] == [] and not studio.appels


REGLE6_D151 = json.loads((Path(__file__).parent / "fixtures" / "regle6_d151.json").read_text(encoding="utf-8"))


def test_un_objet_compte_absent_du_depart_se_redessine_avec_sa_raison(fa):
    """d151 (08/10) : « plan 1, règle 6 : Compté : a lantern ×0 » ignoré en essai ; la lanterne absente du départ,
    le gardien l'a prise hors champ dans le clip. Le refus réel, le plan 1 réel."""
    absents = fa.objets_absents_du_depart(REGLE6_D151["detail"], REGLE6_D151["plan"], REGLE6_D151["fiches"])
    assert [o for o, _r in absents] == ["a lantern"]
    assert "holding a lantern in his left hand" in absents[0][1] and absents[0][1].startswith("a lantern is missing")
    # Le même texte vu par str() (le film lit le détail tel que le Studio le rend) ; une personne de fiche, un
    # nom hors du tableau et « personne(s) que le texte ne nomme pas » n'en sont pas. « a lantern ×2 » en est
    # (G1, 10/10) : le plan n'en tient qu'une, c'est un doublon.
    detail = {"message": "Règles non suivies : plan 1, règle 6 : Compté : le vieux gardien de phare ×0, a lantern ×2, "
                         "a boat ×0, 1 personne(s) que le texte ne nomme pas. ; plan 2, règle 6 : Compté : a lantern ×0."}
    doublons = fa.objets_absents_du_depart(detail, REGLE6_D151["plan"], REGLE6_D151["fiches"])
    assert [o for o, _r in doublons] == ["a lantern"]
    assert doublons[0][1].startswith("a lantern appears 2 times in the image: there must be only one")
    assert fa.objets_absents_du_depart({"message": "plan 1, règle 7 : faible."}, REGLE6_D151["plan"], []) == []
    un = {"message": "Règles non suivies : plan 1, règle 6 : Compté : a lantern ×1."}
    assert fa.objets_absents_du_depart(un, REGLE6_D151["plan"], REGLE6_D151["fiches"]) == []


REGLE6_C2CFF = json.loads((Path(__file__).parent / "fixtures" / "regle6_c2cff.json").read_text(encoding="utf-8"))


def test_un_objet_en_double_sur_le_depart_se_redessine_comme_un_absent(fa):
    """G1 (dsh3-14, 10/10), film c2cff : « plan 1, règle 6 : Compté : large lamp ×2 » forcé en essai ; la 2ᵉ lampe
    du départ est passée dans le maître et les deux clips. Le refus réel, le plan 1 réel : même redessin qu'un ×0,
    la raison dit qu'il n'en faut qu'une, et où."""
    doublons = fa.objets_absents_du_depart(REGLE6_C2CFF["detail"], REGLE6_C2CFF["plan"], REGLE6_C2CFF["fiches"])
    assert doublons == [("large lamp", "large lamp appears 2 times in the image: there must be only one, as the shot "
                                       "says: \"large lamp in the foreground on the right, unlit\"")]


@pytest.mark.parametrize("texte, debut, nom", [
    ("and two large lamps in the foreground, unlit.", "in the foreground, unlit", "large lamp"),
    ("and large lamp in the foreground, unlit.", "two of them in the foreground, unlit", "large lamp"),
    ("and large lamps in the foreground, unlit.", "in the foreground, unlit", "large lamps"),
    ("and a pair of large lamp on the wall.", "on the wall", "large lamp"),
    ("and three brass lenses on the table.", "on the table", "brass lenses"),
])
def test_un_plan_qui_nomme_plusieurs_lampes_ne_redessine_pas_leur_compte(fa, texte, debut, nom):
    """Contre-cas G1 : le plan en veut plusieurs (nombre devant le nom, dans son début, ou nom au pluriel) : ×2
    n'est pas un doublon, pas de redessin."""
    plan = dict(REGLE6_C2CFF["plan"], image_paroles="Medium shot. A keeper stands, " + texte,
                elements=[dict(REGLE6_C2CFF["plan"]["elements"][3], nom=nom, debut=debut)])
    detail = {"message": "Règles non suivies : plan 1, règle 6 : Compté : %s ×2." % nom}
    assert fa.objets_absents_du_depart(detail, plan, REGLE6_C2CFF["fiches"]) == []


@pytest.mark.parametrize("nom", ["brass lens", "painted canvas", "old atlas", "compass", "glass", "iris"])
def test_un_nom_singulier_en_s_est_un_doublon_a_deux(fa, nom):
    """Revue dsh3-14 (10/10) : « lens », « canvas », « compass » ne sont pas des pluriels ; ×2 = doublon."""
    plan = dict(REGLE6_C2CFF["plan"], image_paroles="Medium shot. A keeper stands, and %s on the table." % nom,
                elements=[dict(REGLE6_C2CFF["plan"]["elements"][3], nom=nom, debut="on the table")])
    detail = {"message": "Règles non suivies : plan 1, règle 6 : Compté : %s ×2." % nom}
    assert [o for o, _r in fa.objets_absents_du_depart(detail, plan, REGLE6_C2CFF["fiches"])] == [nom]


@pytest.mark.parametrize("source, objet, raison", [
    (REGLE6_D151, "a lantern", "a lantern is missing"),
    (REGLE6_C2CFF, "large lamp", "large lamp appears 2 times in the image: there must be only one"),
])
def test_en_essai_le_depart_sans_l_objet_est_redessine_une_fois_puis_tourne(fa, tmp_path, source, objet, raison):
    """dsh3-14, 08/10 : en essai, les règles restent indicatives, sauf un objet nommé ×0 sur le départ : UN dessin
    de plus avec la raison, puis « tourner quand même » s'il manque encore. G1 (10/10) : un doublon de même."""
    plan = dict(source["plan"], enchainement="coupe")

    class Lanterne(FauxStudio):
        def __call__(self, methode, chemin, corps=None):
            if chemin == "/video-h3/scenario/decouper":
                self.appels.append((methode, chemin, corps))
                return 200, {"plans": [plan, dict(plan, enchainement="suite")]}
            if chemin == "/video-h3/maitre" and not corps.get("forcer"):
                self.appels.append((methode, chemin, json.loads(json.dumps(corps))))
                return 409, {"detail": source["detail"]}
            return super().__call__(methode, chemin, corps)
    studio = Lanterne()
    studio.fiches = [dict(source["fiches"][0], angles=["face"], cree_le="2026-10-08 18:00:00")]
    etat = fa.nouvel_etat("Le vieux gardien de phare monte l'escalier avec une lanterne.", essai=True)

    def chat_gardien(consigne):
        if "characters" in consigne:
            return ('{"personnages": [{"nom": "le vieux gardien de phare", "description": "un vieil homme",'
                    ' "genre": "personne"}]}')
        return chat(consigne)
    fa.Film(etat, tmp_path, studio, chat_gardien, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    maitres = [x for m, c, x in studio.appels if c == "/video-h3/maitre"]
    assert [x["forcer"] for x in maitres] == [False, False, True]
    assert "a_eviter_depart" not in maitres[0]["plans"][0]
    assert maitres[1]["plans"][0]["a_eviter_depart"][0].startswith(raison)
    etapes = [j["etape"] for j in etat["journal"]]
    assert etapes.count("maitre_depart_redessine") == 1
    assert next(j for j in etat["journal"] if j["etape"] == "maitre_depart_redessine")["objets"] == [objet]


def test_chaque_dessin_du_depart_va_au_journal_du_film(fa, tmp_path):
    """G2 (dsh3-14, 10/10) : c2cff, 3 dessins du départ chez comfy et aucun au journal du film. Ceux que le Studio
    joint au refus 409 comme au travail lancé (`video`) sont notés, numéro, image et fautes ; aucun : rien."""
    un = [{"plan": 1, "n": 1, "image": "d1", "fautes": ["large lamp ×2"], "garde": False},
          {"plan": 1, "n": 2, "image": "d2", "fautes": [], "garde": True}]

    class Dessins(FauxStudio):
        def __call__(self, methode, chemin, corps=None):
            if chemin == "/video-h3/maitre":
                self.appels.append((methode, chemin, json.loads(json.dumps(corps))))
                if not corps.get("forcer"):
                    return 409, {"detail": {"message": "Règle 2 : la lumière change.", "dessins_depart": un}}
                return 200, dict(self.job(), video={"dessins_depart": []})
            return super().__call__(methode, chemin, corps)
    etat = fa.nouvel_etat("Oscar allume le phare.")
    fa.Film(etat, tmp_path, Dessins(), chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    notes = [j for j in etat["journal"] if j["etape"] == "maitre_depart_dessins"]
    assert [(j["code"], j["dessins"]) for j in notes] == [(409, un)]

    class Lance(FauxStudio):
        def __call__(self, methode, chemin, corps=None):
            if chemin == "/video-h3/maitre":
                self.appels.append((methode, chemin, json.loads(json.dumps(corps))))
                return 200, dict(self.job(), video={"dessins_depart": un[1:]})
            return super().__call__(methode, chemin, corps)
    etat = fa.nouvel_etat("Oscar allume le phare.")
    fa.Film(etat, tmp_path, Lance(), chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert [(j["code"], j["dessins"]) for j in etat["journal"] if j["etape"] == "maitre_depart_dessins"] == [
        (200, un[1:])]



def test_la_ligne_decoupage_du_journal_dit_les_noms_d_objets(fa, tmp_path):
    """Point 5, étape 0 : noms_unifies, noms_restants et la redemande du Studio vont sur la ligne « decoupage »."""
    class Unifiant(FauxStudio):
        def __call__(self, methode, chemin, corps=None):
            code, rendu = super().__call__(methode, chemin, corps)
            if chemin == "/video-h3/scenario/decouper":
                rendu = dict(rendu, noms_unifies={"the open capsule": "the capsule"},
                             noms_restants=["« huge spaceship » : nom gardé"], redemande="one object is named …")
            return code, rendu
    etat = fa.nouvel_etat("Leila trouve un robot.", duree_s=30)
    fa.Film(etat, tmp_path, Unifiant(), chat_sf, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    ligne = next(j for j in etat["journal"] if j["etape"] == "decoupage")
    assert ligne["noms_unifies"] == {"the open capsule": "the capsule"}
    assert ligne["noms_restants"] and all(r == "« huge spaceship » : nom gardé" for r in ligne["noms_restants"])
    assert ligne["redemande"] and ligne["redemande"][0] == "one object is named …"
    # sans rien à dire, la ligne reste comme avant
    etat = fa.nouvel_etat("Leila trouve un robot.", duree_s=30)
    fa.Film(etat, tmp_path, FauxStudio(), chat_sf, dormir=lambda s: None).derouler()
    ligne = next(j for j in etat["journal"] if j["etape"] == "decoupage")
    assert not {"noms_unifies", "noms_restants", "redemande"} & set(ligne)
    assert "hauteur_absente" not in [j["etape"] for j in etat["journal"]]


def test_une_hauteur_absente_du_decoupage_a_sa_ligne_au_journal(fa, tmp_path):
    """G4 (dsh3-14, 10/10) : une montée sans hauteur écrite, restée après la redemande du Studio, va au journal du
    film (« hauteur_absente »), à brancher plus tard ; le film continue."""
    absente = [{"plan": 1, "nom": "le vieux gardien de phare", "sens": "monte", "debut": "", "fin": "haut"}]

    class Absente(FauxStudio):
        def __call__(self, methode, chemin, corps=None):
            code, rendu = super().__call__(methode, chemin, corps)
            if chemin == "/video-h3/scenario/decouper":
                rendu = dict(rendu, hauteur_absente=absente)
            return code, rendu
    etat = fa.nouvel_etat("Oscar monte au phare.")
    fa.Film(etat, tmp_path, Absente(), chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    etapes = [j["etape"] for j in etat["journal"]]
    assert etapes.index("hauteur_absente") == etapes.index("decoupage") - 1
    assert next(j for j in etat["journal"] if j["etape"] == "hauteur_absente")["elements"] == absente
    assert "hauteur_absente" not in next(j for j in etat["journal"] if j["etape"] == "decoupage")



def test_un_film_a_8_sequences_donne_un_seul_nom_a_l_objet(fa, tmp_path):
    """Revue dsh3-14 (09/10) : chaque séquence est découpée seule (07de22, 4c3434, 661320, d3e2bf) ; la capsule
    nommée autrement d'une séquence à l'autre a un seul nom une fois le film assemblé, dit sur la ligne « decoupage »."""
    class DeuxNoms(FauxStudio):
        def __call__(self, methode, chemin, corps=None):
            if chemin == "/video-h3/scenario/decouper":
                self.appels.append((methode, chemin, corps))
                k = sum(1 for _m, c, _x in self.appels if c == chemin)
                nom, texte = (("the small silver capsule", "Leila holds the small silver capsule.") if k % 2 else
                              ("the capsule", "Leila opens the capsule."))
                return 200, {"plans": [{"image_paroles": texte, "elements": [{"nom": nom}]}]}
            return super().__call__(methode, chemin, corps)
    etat = fa.nouvel_etat("Leila trouve une capsule.", duree_s=120)
    fa.Film(etat, tmp_path, DeuxNoms(), chat_sf, dormir=lambda s: None).derouler()
    assert etat["reglages"]["sequences"] == 8
    assert {e["nom"] for p in etat["plans"] for e in p.get("elements") or []} == {"the capsule"}
    ligne = next(j for j in etat["journal"] if j["etape"] == "decoupage")
    assert ligne["noms_unifies"] == {"the small silver capsule": "the capsule"}


def test_un_objet_sans_carte_arrete_le_film_et_le_journal_garde_la_liste(fa, tmp_path):
    """Point 5 (dsh3-14, 09/10, Q2) : le 409 lisible du maître (blocked_reasons) ; « tourner quand même » ne fait
    pas de carte : le film s'arrête, sa ligne du journal garde la liste."""
    raisons = [{"plan": 1, "element": "a lantern", "raison": "pas de place pour sa carte parmi les 9 images de H3"}]

    class SansCarte(FauxStudio):
        def __call__(self, methode, chemin, corps=None):
            if chemin == "/video-h3/maitre":
                self.appels.append((methode, chemin, corps))
                return 409, {"detail": "Objets sans carte, que H3 inventerait : plan 1, « a lantern ».",
                             "blocked_reasons": raisons}
            return super().__call__(methode, chemin, corps)
    studio = SansCarte()
    etat = fa.nouvel_etat("Leila trouve un robot.", duree_s=30)
    fa.Film(etat, tmp_path, studio, chat_sf, dormir=lambda s: None).derouler()
    assert etat["statut"] == "arrete" and "Objets sans carte" in etat["erreur"]
    ligne = next(j for j in etat["journal"] if j["etape"] == "maitre_bloque")
    assert ligne["blocked_reasons"] == raisons
    assert [c for _m, c, _x in studio.appels].count("/video-h3/maitre") == 1   # jamais forcé


def test_une_carte_manquante_d_un_maitre_d_avant_va_au_journal(fa, tmp_path):
    """dsh3-14 (09/10) : un maître d'avant le point 5 se déplie ; la carte manquante est sur la ligne « deplier »."""
    manquantes = [{"plan": 1, "element": "a lantern", "raison": "pas de carte : le clip maître a été tourné sans elle"}]

    class Ancien(FauxStudio):
        def __call__(self, methode, chemin, corps=None):
            code, rendu = super().__call__(methode, chemin, corps)
            if chemin.endswith("/deplier") and code == 200:
                rendu = dict(rendu, cartes_manquantes=manquantes)
            return code, rendu
    etat = fa.nouvel_etat("Leila trouve un robot.", duree_s=30)
    fa.Film(etat, tmp_path, Ancien(), chat_sf, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert all(j["cartes_manquantes"] == manquantes for j in etat["journal"] if j["etape"] == "deplier")
    assert any(j["etape"] == "deplier" for j in etat["journal"])


def test_un_depliage_bloque_garde_la_liste_dans_le_journal(fa, tmp_path):
    raisons = [{"plan": 2, "element": "a lantern", "raison": "pas de carte : le clip maître a été tourné sans elle"}]

    class SansCarte(FauxStudio):
        def __call__(self, methode, chemin, corps=None):
            if chemin.endswith("/deplier"):
                self.appels.append((methode, chemin, corps))
                return 409, {"detail": "Objets sans carte, que H3 inventerait : plan 2, « a lantern ».",
                             "blocked_reasons": raisons}
            return super().__call__(methode, chemin, corps)
    etat = fa.nouvel_etat("Leila trouve un robot.", duree_s=30)
    fa.Film(etat, tmp_path, SansCarte(), chat_sf, dormir=lambda s: None).derouler()
    assert etat["statut"] == "arrete"
    lignes = [j for j in etat["journal"] if j["etape"] == "maitre_non_depliable"]
    assert lignes and all(j["blocked_reasons"] == raisons for j in lignes)


# --- W4 (09/10) : sans_progres.garde dans film_auto ----------------------------------------------------------------
# Décisions de dsh3-14 (après revue 3a / 3b) :
# - la garde (familles) remplace le contrôle du maître (~565) et celui des rejeux de clip (~731) ;
# - aucune garde après le 502 du découpage (~391) : test_un_decoupage_que_le_studio_dit_a_reessayer_est_redemande
#   reste vert tel quel ;
# - après la redemande de l'image de départ (~531) : arrêt seulement si l'ensemble EXACT {plan, règle, compte} du
#   refus se répète sans changement (pas les familles : elles rangent tout refus du Studio en « action ») ;
# - rejeux de clip : 51679943 plan 1, le 2e refus de même famille arrête, aucun 3e essai payé. Cela demande que la
#   clé du rejeu N'INCLUE PAS remarques / corrections (ni leur texte, ni leurs familles : voir W4_PREPARATION.md 3b,
#   corrigé) : le 1er rejeu a toujours des remarques que le clip n'avait pas, donc une autre entrée ;
# - la clé exclut l'image de départ du maître ; l'historique des refus est gardé dans l'état du film (une reprise le
#   garde ; reprendre_de l'efface pour les étapes refaites) ; le mode essai va dans reglages, aucun appel de plus.
# ROUGES sur a775d13 sauf les gardes (dites « garde » : vertes aujourd'hui, à garder vertes).

W4_DOUBLE_1 = {"verdict": "defaut", "defauts": [{"quoi": "Leila est présente en double exemplaire côte à côte."}]}
W4_DOUBLE_2 = {"verdict": "defaut", "defauts": [{"quoi": "Deux Leila identiques au centre, dédoublée."}]}


def test_w4_le_maitre_refuse_deux_fois_de_la_meme_famille_n_est_plus_rejoue(fa, tmp_path):
    """Rouge : deux refus du maître, mots différents, même famille (doublon) : la garde arrête au 2e essai ; le
    contrôle d'aujourd'hui (texte mot pour mot) en fait 3."""
    studio = FauxStudio(verdicts_maitre=(W4_DOUBLE_1, W4_DOUBLE_2, W4_DOUBLE_1))
    etat = fa.nouvel_etat("Oscar allume le phare.", routage=True)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert len(etat["maitres"]) == 2
    assert any(j["etape"] == "meme_refus" and j.get("maitre") for j in etat["journal"])


def test_w4_un_clip_rejoue_refuse_de_la_meme_famille_n_est_plus_rejoue(fa, tmp_path, monkeypatch):
    """Rouge : faute « video » (ni remarque ni correction), deux fois la même famille (saut) en d'autres mots :
    arrêt après le 1er rejeu ; aujourd'hui, 3 essais."""
    monkeypatch.setattr(fa, "ESSAIS_PLAN", 3)
    a = _verdict((3.0, "La lanterne saute brusquement de la table au sol.", "video"))
    b = _verdict((3.0, "La lanterne se téléporte d'un bout à l'autre de la table.", "video"))
    studio = FauxStudio(verdicts_clips=(a, b, a, "ok"))
    etat = fa.nouvel_etat("Oscar allume le phare.", essai=True, routage=True)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert etat["clips"][0]["essais"] == 2
    assert any(j["etape"] == "meme_refus" and j.get("plan") == 1 for j in etat["journal"])


# 51679943, plan 1 (08/10, routage) : le juge redit la même faute de personnage en d'autres mots après la correction.
W4_5167_CLIP = _verdict(
    (3.0, "Personnage : le personnage apparaissant dans la scène est une jeune femme au lieu du vieux gardien de "
          "phare de l'image de référence.", "texte"),
    (3.0, "L'image s'éclaircit de 33 % en cours de plan (de 28 à 37) : halo ou lumière qui bave, la prise a dérapé.",
     "video"))
W4_5167_REJEU = _verdict(
    (3.0, "Personnage : le personnage montré est une jeune femme au lieu du vieux gardien de phare de l'image de "
          "référence.", "texte"),
    (3.0, "L'image s'éclaircit de 30 % en cours de plan (de 28 à 37) : halo ou lumière qui bave, la prise a dérapé.",
     "video"))


def test_w4_51679943_la_meme_faute_redite_apres_correction_arrete_les_rejeux(fa, tmp_path, monkeypatch):
    """Rouge : la correction (cause « texte ») n'a rien changé, le juge redit la faute en d'autres mots (familles
    {apparence, lumiere} les deux fois) : arrêt après le 1er rejeu, aucun 3e essai. Aujourd'hui : 3 essais. Le
    rejeu a bien reçu sa correction (rien n'est retiré du rejeu, seule la clé l'ignore)."""
    monkeypatch.setattr(fa, "ESSAIS_PLAN", 3)
    studio = FauxStudio(verdicts_clips=(W4_5167_CLIP, W4_5167_REJEU, W4_5167_CLIP, "ok"))
    etat = fa.nouvel_etat("Oscar allume le phare.", essai=True, routage=True)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    rejeux = [x for m, c, x in studio.appels if c.endswith("/deplier") and x.get("plans") == [1]]
    assert len(rejeux) == 1 and rejeux[0]["corrections"]["1"]
    assert etat["clips"][0]["essais"] == 2
    assert any(j["etape"] == "meme_refus" and j.get("plan") == 1 for j in etat["journal"])


def _w4_depart(fa, tmp_path, details):
    details = iter(details)

    class Depart(FauxStudio):
        def __call__(self, methode, chemin, corps=None):
            if chemin == "/video-h3/maitre" and not corps.get("forcer"):
                self.appels.append((methode, chemin, json.loads(json.dumps(corps))))
                return 409, {"detail": next(details)}
            return super().__call__(methode, chemin, corps)
    studio = Depart()
    etat = fa.nouvel_etat("Oscar allume le phare.")
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    return [x["forcer"] for m, c, x in studio.appels if c == "/video-h3/maitre"]


def test_w4_la_redemande_de_depart_s_arrete_quand_le_meme_refus_se_repete(fa, tmp_path):
    """Rouge : les mêmes règles, les mêmes comptes, redites en d'autres mots : {(1, 6, 2), (2, 2)} deux fois ; la
    garde ne fait pas la 2e redemande et tourne en forçant. Aujourd'hui : 3 demandes sans forcer."""
    meme = ["Règles non suivies : plan 1, règle 6 : Compté : 2 personne(s) que le texte ne nomme pas. ; plan 2, "
            "règle 2 : Le plan répète l'action du plan 1.",
            "Règles non suivies : plan 1, règle 6 : Compté : 2 personne(s) que le texte ne nomme pas. ; plan 2, "
            "règle 2 : Le plan 2 refait le même geste que le plan 1.",
            "Règles non suivies : plan 1, règle 6 : Compté : 2 personne(s) que le texte ne nomme pas."]
    assert _w4_depart(fa, tmp_path, meme) == [False, False, True]


def test_w4_garde_eb171285_la_redemande_de_depart_qui_progresse_n_est_pas_coupee(fa, tmp_path):
    """Garde (vert aujourd'hui) : eb171285, 08/10. Règle 6 du plan 1 : 2 personnes, puis 1, puis plus rien (la 3e
    demande n'est plus un refus de départ : tournée en forçant pour les règles du plan 2). Le compte change :
    aucun arrêt, les 3 demandes sont faites."""
    eb1712 = ["Règles non suivies : plan 1, règle 6 : Compté : 2 personne(s) que le texte ne nomme pas. ; plan 2, "
              "règle 2 : Le plan 2 répète exactement le même contenu et la même action que le plan 1.",
              "Règles non suivies : plan 1, règle 6 : Compté : 1 personne(s) que le texte ne nomme pas. ; plan 2, "
              "règle 2 : Le plan 2 répète exactement l'action de monter les marches déjà montrée dans le plan 1.",
              "Règles non suivies : plan 2, règle 2 : Le plan répète à l'identique l'action et la position du plan "
              "précédent. ; plan 2, règle 5 : a character refait au plan 2 le mouvement du plan 1."]
    assert _w4_depart(fa, tmp_path, eb1712) == [False, False, False, True]


def test_w4_une_reprise_garde_l_historique_des_refus_du_maitre(fa, tmp_path):
    """Rouge : 1er essai du maître refusé (doublon), puis le Studio tombe (500) : arrêt. À la reprise, le premier
    refus de la même famille et de même entrée suffit à arrêter : l'historique est dans l'état du film."""
    class Tombe(FauxStudio):
        tombe = True

        def __call__(self, methode, chemin, corps=None):
            if chemin == "/video-h3/maitre" and self.tombe and any(
                    c.endswith("/juger") for _m, c, _x in self.appels):
                self.appels.append((methode, chemin, corps))
                return 500, {"detail": "Studio indisponible"}
            return super().__call__(methode, chemin, corps)
    studio = Tombe(verdicts_maitre=(W4_DOUBLE_1, W4_DOUBLE_2, W4_DOUBLE_2, W4_DOUBLE_2))
    etat = fa.nouvel_etat("Oscar allume le phare.", routage=True)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "arrete" and "500" in etat["erreur"]
    etat = json.loads(json.dumps(etat))                         # relu depuis le disque, comme une reprise
    studio.tombe, avant = False, len(studio.appels)
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert [c for m, c, _x in studio.appels[avant:]].count("/video-h3/maitre") == 1


def test_w4_garde_un_film_repris_n_herite_pas_des_refus_de_sa_source(fa, tmp_path):
    """Garde (vert aujourd'hui) : reprendre_de efface l'historique des étapes refaites. La source a eu deux refus
    du maître de même famille ; repris depuis « maitre », le nouveau film refait ses 3 essais comme un neuf."""
    source = fa.nouvel_etat("Oscar allume le phare.", routage=True)
    fa.Film(source, tmp_path, FauxStudio(verdicts_maitre=(W4_DOUBLE_1, W4_DOUBLE_2, W4_DOUBLE_1)), chat,
            dormir=lambda s: None).derouler()
    assert source["statut"] == "fini", source["erreur"]
    etat = fa.reprendre_de(source, "maitre")
    studio = FauxStudio(verdicts_maitre=(W4_DOUBLE_1, {"verdict": "ok", "defauts": []}))
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert [c for m, c, _x in studio.appels].count("/video-h3/maitre") == 2


# --- FILM AUTO v2 (12/10) : le chemin « plans », un clip par plan, sans maître ---

def test_un_film_des_plans_tourne_chaque_plan_seul_dans_l_ordre_sans_maitre(fa, tmp_path):
    """V1 : personnages → découpage → plans (k = 1, 2 par /video-h3/plan, chacun jugé) → montage ; ni maître, ni
    dépliage ; la suite part du clip gardé du plan d'avant ; à l'essai, ni musique ni 4K."""
    studio = FauxStudio()
    etat = fa.nouvel_etat("Oscar monte au phare.", essai=True, chemin="plans")
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert etat["faites"] == ["personnages", "decoupage", "plans", "montage"]
    routes = [c for _m, c, _x in studio.appels]
    assert not {"/video-h3/maitre", "/chanson/creer", "/video-h3/finaliser"} & set(routes)
    assert not any(c.endswith("/deplier") for c in routes)
    # V2 : le découpage du film des plans met « coupe » par défaut
    assert {x.get("chemin") for _m, c, x in studio.appels if c == "/video-h3/scenario/decouper"} == {"plans"}
    plans = [x for _m, c, x in studio.appels if c == "/video-h3/plan"]
    assert [p["k"] for p in plans] == [1, 2, 3]   # W1 : trois plans à l'essai
    assert {(p["ou"], p["definition"], p["longueur"], p["essai"]) for p in plans} == {("maison", "480p", 124, True)}
    assert "precedent" not in plans[0] and plans[1]["precedent"] == etat["clips"][0]["job"]
    # chaque clip jugé juste après avoir été tourné, avant que le suivant parte
    juges = [k for k, c in enumerate(routes) if c.endswith("/juger")]
    tournes = [k for k, c in enumerate(routes) if c == "/video-h3/plan"]
    assert tournes[0] < juges[0] < tournes[1] < juges[1]
    assert [c["suite"] for c in etat["clips"]] == [False, True, True]
    montage = next(x for _m, c, x in studio.appels if c == "/video-h3/montage")
    assert montage["clips"] == [c["job"] for c in etat["clips"]]


def test_un_etat_d_avant_le_12_10_reste_un_film_du_maitre(fa, tmp_path):
    """Un état sans `chemin` est un film du maître ; « plans » n'est une étape de reprise que d'un film des plans."""
    ancien = fa.nouvel_etat("Oscar monte au phare.", essai=True)
    ancien.pop("chemin", None)
    film = fa.Film(ancien, tmp_path, FauxStudio(), chat, dormir=lambda s: None)
    assert film.chemin() == "maitre" and "plans" not in film.etapes() and "maitre" in film.etapes()
    ancien.update(statut="fini", faites=list(film.etapes()), plans=[{"image_paroles": "Plan 0."}])
    with pytest.raises(ValueError):
        fa.reprendre_de(ancien, "plans")
    neuf = fa.nouvel_etat("Oscar monte au phare.", essai=True, chemin="plans")
    neuf.update(statut="fini", faites=list(fa.Film(neuf, tmp_path, FauxStudio(), chat).etapes()),
                plans=[{"image_paroles": "Plan 0."}], clips=[{"job": "a" * 32}])
    repris = fa.reprendre_de(neuf, "plans")
    assert repris["chemin"] == "plans" and "clips" not in repris and "plans" not in repris["faites"]
    with pytest.raises(ValueError):
        fa.reprendre_de(neuf, "maitre")
    with pytest.raises(ValueError):
        fa.nouvel_etat("Oscar monte au phare.", chemin="autre")
    with pytest.raises(ValueError):
        fa.nouvel_etat("Oscar monte au phare.", chemin="plans", duree_s=60)


def test_un_plan_refuse_est_rejoue_seul_et_sa_suite_part_du_clip_garde(fa, tmp_path):
    """V1 : le plan 1 fautif (une faute d'image, une de texte) est rejoué par /video-h3/plan k=1 avec ses remarques
    et ses corrections ; la suite k=2 n'est tournée qu'ensuite, depuis le clip rejoué (gardé : il est bon)."""
    fautif = {"verdict": "defaut", "defauts": [{"quoi": "deux fillettes", "cause": "image"},
                                              {"quoi": "geste manquant", "cause": "texte"}]}
    studio = FauxStudio(verdicts_maitre=(), verdicts_clips=[fautif, "ok", "ok", "ok"])
    etat = fa.nouvel_etat("Oscar monte au phare.", essai=True, chemin="plans")
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    plans = [x for _m, c, x in studio.appels if c == "/video-h3/plan"]
    assert [p["k"] for p in plans] == [1, 1, 2, 3]   # W1 : le plan 3 suit
    assert "remarques" not in plans[0] and plans[1]["remarques"] == ["deux fillettes"]
    assert plans[1]["corrections"] == ["geste manquant"]
    rejoue = next(e for e in etat["journal"] if e["etape"] == "clip_rejoue")
    assert etat["clips"][0]["job"] == rejoue["job"] and etat["clips"][0]["verdict"] == "ok"
    assert plans[2]["precedent"] == rejoue["job"]
    assert [t["objet"] for t in etat["tentatives_plans"]] == ["plan 1", "plan 1", "plan 2", "plan 3"]


def test_un_plan_repris_ne_compte_pas_les_essais_d_avant_l_arret(fa, tmp_path):
    """Revue dsh3-14, 5 : un film arrêté pendant les rejeux du plan 1 a gardé ses essais ; repris, seule la nouvelle
    série compte pour « meme_refus » (sans_progres.garde sur tent[debut:]) et l'historique reste. Garde-fou : la
    fenêtre de garde (2 essais) ne voit déjà que la série en cours après un rejeu ; ce test ne peut pas être rouge
    avant le correctif, il fixe le comportement."""
    fautif = {"verdict": "defaut", "defauts": [{"quoi": "geste manquant", "cause": "video"}]}
    studio = FauxStudio(verdicts_maitre=(), verdicts_clips=[fautif, "ok", "ok", "ok"])
    etat = fa.nouvel_etat("Oscar monte au phare.", essai=True, chemin="plans")
    entree = fa.provenance.empreinte({"film": etat["id"], "plan": 1, "precedent": None,
                                      "definition": etat["reglages"]["definition"], "route": []})
    etat["tentatives_plans"] = [{"objet": "plan 1", "verdict": "defaut", "defauts": ["geste manquant"],
                                 "entree": entree} for _ in range(2)]
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert not [e for e in etat["journal"] if e["etape"] == "meme_refus"]
    assert [p["k"] for _m, c, p in studio.appels if c == "/video-h3/plan"] == [1, 1, 2, 3]
    assert etat["clips"][0]["verdict"] == "ok"
    assert len(etat["tentatives_plans"]) == 2 + 2 + 2   # l'historique d'avant l'arrêt reste


# --- SPEC W (dsh3-14, 12/10) ---

def _corps_ou(studio) -> dict:
    """{route: {ou des corps}} des appels qui disent où tourner (la chanson à part). Les images de fiche ont leur
    propre `ou`, le moteur d'image (routeur, 20/10, lot A) : pas un lieu de calcul, laissées de côté."""
    vus = {}
    for _m, c, x in studio.appels:
        if isinstance(x, dict) and "ou" in x and not c.startswith("/video-h3/fiches/"):
            route = "deplier" if c.endswith("/deplier") else c
            vus.setdefault(route, set()).add(x["ou"])
    return vus


def test_le_film_tourne_ici_par_defaut_et_un_ancien_etat_aussi(fa, tmp_path):
    """Propriétaire, 13/10 : `reglages["ou"]`, « maison » par défaut ; un état sans la clé tourne ici."""
    etat = fa.nouvel_etat("Oscar monte au phare.", essai=True, chemin="plans")
    assert etat["reglages"]["ou"] == "maison"
    etat["reglages"].pop("ou")
    studio = FauxStudio(verdicts_maitre=(), verdicts_clips=[{"verdict": "defaut", "defauts": [
        {"quoi": "geste manquant", "cause": "video"}]}, "ok", "ok", "ok"])
    film = fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None)
    assert film.ou() == "maison"
    film.derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert _corps_ou(studio) == {"/video-h3/plan": {"maison"}}
    for mauvais in ("lune", "Modal"):
        with pytest.raises(ValueError):
            fa.nouvel_etat("Oscar monte au phare.", chemin="plans", ou=mauvais)
        with pytest.raises(ValueError):
            fa.reprendre_de(dict(etat, statut="fini"), "plans", ou=mauvais)


def test_une_reprise_qui_passe_a_modal_tourne_tout_chez_modal(fa, tmp_path):
    """Le film 29a18653 (13/10) repris aux plans sur Modal : son découpage gardé, chaque /video-h3/plan (rejeu
    compris) dit ou=modal, et le journal dit le changement."""
    source = fa.nouvel_etat("Oscar monte au phare.", essai=True, chemin="plans")
    fa.Film(source, tmp_path, FauxStudio(), chat, dormir=lambda s: None).derouler()
    assert source["statut"] == "fini", source["erreur"]
    etat = fa.reprendre_de(source, "plans", ou="modal")
    assert etat["plans"] == source["plans"] and etat["reglages"]["ou"] == "modal"
    assert {k: v for k, v in etat["journal"][-1].items() if k != "le"} == {"etape": "ou_change", "de": "maison",
                                                                           "vers": "modal"}
    assert not [e for e in fa.reprendre_de(source, "plans", ou="maison")["journal"] if e["etape"] == "ou_change"]
    fautif = {"verdict": "defaut", "defauts": [{"quoi": "deux fillettes", "cause": "image"}]}
    studio = FauxStudio(verdicts_maitre=(), verdicts_clips=[fautif, "ok", "ok", "ok"])
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert [x["k"] for _m, c, x in studio.appels if c == "/video-h3/plan"] == [1, 1, 2, 3]
    assert _corps_ou(studio) == {"/video-h3/plan": {"modal"}}


def test_le_film_du_maitre_sur_modal_y_tourne_tout_sauf_rien(fa, tmp_path):
    """Maître, dépliage, rejeux et 4K disent ou=modal ; la chanson reste chez Modal comme avant."""
    etat = fa.nouvel_etat("Oscar allume le phare.", ou="modal")
    studio = FauxStudio()
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    vus = _corps_ou(studio)
    assert {"/video-h3/maitre", "deplier", "/video-h3/finaliser", "/chanson/creer"} <= set(vus)
    assert set().union(*vus.values()) == {"modal"}


def test_w1_l_essai_du_film_des_plans_tourne_trois_plans(fa):
    """W1 : marcher / monter / allumer la lampe."""
    assert fa.REGLAGES_PLANS_ESSAI["plans_max"] == 3
    assert fa.nouvel_etat("Oscar monte au phare.", essai=True, chemin="plans")["reglages"]["plans_max"] == 3


DEDANS_8348 = '{"lieux": ["phare", "phare"], "dedans": {"phare": "inside the lighthouse tower"}}'
TEXTES_8348 = ["Medium shot, at night under a starry sky: le vieux gardien de phare walks to the stairs.",
               "Medium shot, at night under a starry sky: le vieux gardien de phare climbs the stairs."]


def test_w3_les_lieux_d_interieur_se_lisent(fa):
    assert fa.lire_dedans(DEDANS_8348, ["phare", "phare"]) == {"phare": "inside the lighthouse tower"}
    assert fa.lire_dedans('{"lieux": ["phare"], "dedans": {"Phare": "Inside the lighthouse tower."}}',
                          ["phare"]) == {"phare": "inside the lighthouse tower"}
    for mauvais in ('{"dedans": {"quai": "inside the harbour"}}',            # pas un lieu du film
                    '{"dedans": {"phare": "in the lighthouse"}}',            # ne dit pas « inside »
                    '{"dedans": {"phare": "inside the tower of the old lighthouse by the sea at night"}}',
                    '{"dedans": {"phare": "inside la tour du phare"}}', '{"lieux": ["phare"]}', "pas de json"):
        assert fa.lire_dedans(mauvais, ["phare"]) == {}


def test_w3_le_texte_de_chaque_plan_d_interieur_dit_le_lieu(fa):
    """W3, plans de 8348 : « under a starry sky » devient le lieu ; sans ciel, le lieu suit le cadrage ; un texte qui
    dit déjà « inside », ou un lieu dehors, ne change pas."""
    plans = [{"image_paroles": t} for t in TEXTES_8348]
    rendus, changes = fa.dire_le_dedans(plans, ["phare", "phare"], {"phare": "inside the lighthouse tower"})
    assert changes == [1, 2]
    assert [p["image_paroles"] for p in rendus] == [
        "Medium shot, at night inside the lighthouse tower: le vieux gardien de phare walks to the stairs.",
        "Medium shot, at night inside the lighthouse tower: le vieux gardien de phare climbs the stairs."]
    sans_ciel = [{"image_paroles": "Close-up of the lamp. Oscar lights it."},
                 {"image_paroles": "Wide shot, inside the lantern room: Oscar waits."},
                 {"image_paroles": "Wide shot, at dawn on the quay: a boat comes in."}]
    rendus, changes = fa.dire_le_dedans(sans_ciel, ["lanterne", "lanterne", "quai"],
                                        {"lanterne": "inside the lantern room"})
    assert changes == [1]
    assert rendus[0]["image_paroles"] == "Close-up, inside the lantern room, of the lamp. Oscar lights it."
    assert rendus[1:] == sans_ciel[1:]


def test_w3_un_film_des_plans_dit_ses_lieux_d_interieur_dans_chaque_plan(fa, tmp_path):
    """W3 : la passe des lieux du film des plans reçoit l'histoire et rend les lieux d'intérieur (un seul appel) ;
    chaque plan part au Studio avec son lieu, et le journal le dit. Le film du maître ne le demande pas."""
    vues = []

    def chat_lieux(consigne):
        if "label of its place" in consigne:
            vues.append(consigne)
            return '{"lieux": ["phare", "phare", "phare"], "dedans": {"phare": "inside the lighthouse tower"}}'
        return chat(consigne)
    studio = FauxStudio()
    etat = fa.nouvel_etat("Oscar monte au phare.", essai=True, chemin="plans")
    fa.Film(etat, tmp_path, studio, chat_lieux, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert len(vues) == 1 and "Oscar monte au phare." in vues[0] and "\"dedans\"" in vues[0]
    plans = [x for _m, c, x in studio.appels if c == "/video-h3/plan"]
    assert all(p["image_paroles"].startswith("Inside the lighthouse tower. ") for p in plans[-1]["plans"])
    ligne = next(j for j in etat["journal"] if j["etape"] == "dedans")
    assert ligne["lieux"] == {"phare": "inside the lighthouse tower"} and ligne["plans"] == [1, 2, 3]
    vues.clear()
    etat = fa.nouvel_etat("Oscar monte au phare.", essai=True, chemin="maitre")
    fa.Film(etat, tmp_path, FauxStudio(), chat_lieux, dormir=lambda s: None).derouler()
    assert "\"dedans\"" not in vues[0] and not [j for j in etat["journal"] if j["etape"] == "dedans"]


def test_w4_le_film_garde_les_plans_que_le_studio_rend_en_anglais(fa, tmp_path):
    """W4 : /video-h3/plan rend `plans_anglais` ; le film les garde, le plan suivant part avec eux, le journal le dit."""
    studio = FauxStudio()
    anglais = [{"image_paroles": "Plan %d in English." % k, "enchainement": "suite" if k else "coupe"} for k in range(3)]
    studio.plans_anglais = anglais
    etat = fa.nouvel_etat("Oscar monte au phare.", essai=True, chemin="plans")
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    plans = [x for _m, c, x in studio.appels if c == "/video-h3/plan"]
    assert plans[1]["plans"] == anglais and etat["plans"] == anglais
    ligne = next(j for j in etat["journal"] if j["etape"] == "plans_en_anglais")
    assert ligne["plan"] == 1 and ligne["noms"] == {"la lanterne": "the lantern"}


def test_w6_le_journal_du_film_dit_la_coupe_molle_et_la_pose_de_suite(fa, tmp_path):
    studio = FauxStudio()
    studio.decoupe_en_plus = {"coupe_molle": [{"plan": 2, "avant": "medium shot", "cadrage": "medium shot"}],
                              "pose_de_suite": [{"plan": 3, "phrase": "Oscar stands at the foot, facing left"}]}
    etat = fa.nouvel_etat("Oscar monte au phare.", essai=True, chemin="plans")
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    lignes = {j["etape"]: j for j in etat["journal"]}
    assert lignes["coupe_molle"]["plans"] == studio.decoupe_en_plus["coupe_molle"]
    assert lignes["pose_de_suite"]["plans"] == studio.decoupe_en_plus["pose_de_suite"]


def test_w6_le_journal_dit_la_coupe_convertie_l_ambiance_la_replique_et_la_redemande_entiere(fa, tmp_path):
    """W6 filet, (b), (c) : une ligne chacun ; la redemande n'est plus coupée à 500 caractères (f83ffddc y perdait la
    raison de la coupe molle)."""
    studio = FauxStudio()
    longue = "Shot 2 is a \"coupe\" … " * 40
    studio.decoupe_en_plus = {"coupe_convertie": [{"plan": 2, "retire": ["Oscar stands at the foot, facing left."]}],
                              "ambiance_interdite": [{"plan": 1, "mots": ["howls"]}],
                              "replique_apres_arret": [{"plan": 1, "phrase": "Oscar stops and speaks: « Allons. »"}],
                              "redemande": longue}
    etat = fa.nouvel_etat("Oscar monte au phare.", essai=True, chemin="plans")
    fa.Film(etat, tmp_path, studio, chat, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    lignes = {j["etape"]: j for j in etat["journal"]}
    for quoi in ("coupe_convertie", "ambiance_interdite", "replique_apres_arret"):
        assert lignes[quoi]["plans"] == studio.decoupe_en_plus[quoi]
    assert lignes["decoupage"]["redemande"] == [longue] and len(longue) > 500


def test_w3_revue_un_plan_dehors_ou_deja_dedans_n_est_pas_prefixe(fa):
    """Revue dsh3-14, 7 : un texte qui dit un dehors (outside, quay, on the rocks…) n'est pas touché ; « inside »
    ne compte que s'il dit « inside the/a <lieu> » dans la première phrase (« inside his pocket » ne compte pas)."""
    dedans = {"phare": "inside the lighthouse tower"}
    dehors = [{"image_paroles": "Wide shot, at dusk on the rocks below the lighthouse: the keeper looks up."},
              {"image_paroles": "Medium shot, outside the door at night: the keeper knocks."},
              {"image_paroles": "Long shot of the quay at dawn: a boat comes in."},
              {"image_paroles": "Medium shot, at night inside a small round room: the keeper waits."}]
    rendus, changes = fa.dire_le_dedans(dehors, ["phare"] * 4, dedans)
    assert changes == [] and rendus == dehors
    poche = [{"image_paroles": "Close-up of his hand. The keeper puts the key inside his pocket."}]
    rendus, changes = fa.dire_le_dedans(poche, ["phare"], dedans)
    assert changes == [1]
    assert rendus[0]["image_paroles"] == ("Close-up, inside the lighthouse tower, of his hand. The keeper puts the "
                                          "key inside his pocket.")


class StudioDesLieux(FauxStudio):
    """/video-h3/lieu : une plaque pour un lieu d'intérieur, aucune pour un dehors (comme un refus du juge)."""

    def __call__(self, methode, chemin, corps=None):
        if chemin != "/video-h3/lieu":
            return super().__call__(methode, chemin, corps)
        self.appels.append((methode, chemin, json.loads(json.dumps(corps))))
        if not corps.get("dedans"):
            return 200, {"fiche": None, "pourquoi": "plaque refusée 2 fois par le juge : the sky shows"}
        return 200, {"fiche": "d00000000001", "nom": "the lighthouse tower", "plaques": [[]]}


def test_1bis_une_fiche_par_lieu_et_le_lieu_dans_le_corps_du_plan(fa, tmp_path):
    """1 bis (dsh3-5c, 15/10) : après les lieux, une plaque par étiquette, d'après ses plans ; chaque plan part avec la
    plaque et le dedans de son lieu ; un lieu sans plaque va au journal et ses plans partent sans lieu. Sans la route
    (404), le film finit comme avant ; le film du maître ne la demande pas."""
    def chat_lieux(consigne):
        if "label of its place" in consigne:
            return '{"lieux": ["phare", "quai", "phare"], "dedans": {"phare": "inside the lighthouse tower"}}'
        return chat(consigne)
    studio = StudioDesLieux()
    etat = fa.nouvel_etat("Oscar monte au phare.", essai=True, chemin="plans")
    fa.Film(etat, tmp_path, studio, chat_lieux, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    lieux = [x for _m, c, x in studio.appels if c == "/video-h3/lieu"]
    assert [len(x["plans"]) for x in lieux] == [2, 1] and all(x["ou"] == "maison" for x in lieux)
    assert lieux[0]["dedans"] == "inside the lighthouse tower" and "dedans" not in lieux[1]
    assert lieux[0]["plans"][0]["image_paroles"].startswith("Inside the lighthouse tower. ")
    assert etat["fiches_lieux"] == {"phare": "d00000000001"} and etat["dedans"] == {"phare": "inside the lighthouse tower"}
    lignes = {j["etape"]: j for j in etat["journal"]}
    assert lignes["lieu"]["lieu"] == "phare" and lignes["lieu"]["fiche"] == "d00000000001"
    assert lignes["lieu_absent"]["lieu"] == "quai" and "the sky shows" in lignes["lieu_absent"]["pourquoi"]
    plans = [x for _m, c, x in studio.appels if c == "/video-h3/plan"]
    assert [(p.get("lieu"), p.get("dedans")) for p in plans] == [
        ("d00000000001", "inside the lighthouse tower"), (None, None), ("d00000000001", "inside the lighthouse tower")]
    studio = FauxStudio()   # pas de route : 404, le film continue sans lieu
    etat = fa.nouvel_etat("Oscar monte au phare.", essai=True, chemin="plans")
    fa.Film(etat, tmp_path, studio, chat_lieux, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert [j["code"] for j in etat["journal"] if j["etape"] == "lieu_absent"] == [404, 404]
    assert not any("lieu" in x for _m, c, x in studio.appels if c == "/video-h3/plan")
    studio = StudioDesLieux()
    etat = fa.nouvel_etat("Oscar monte au phare.", essai=True, chemin="maitre")
    fa.Film(etat, tmp_path, studio, chat_lieux, dormir=lambda s: None).derouler()
    assert not [c for _m, c, _x in studio.appels if c == "/video-h3/lieu"]


class StudioDuRejeu(StudioDesLieux):
    """Lot 12 (b) : 2e passage du même film, la fiche de l'intérieur existe ; /lieu la rend dans `deja` sans dessiner."""

    def __call__(self, methode, chemin, corps=None):
        if chemin != "/video-h3/lieu" or not corps.get("dedans"):
            return super().__call__(methode, chemin, corps)
        self.appels.append((methode, chemin, json.loads(json.dumps(corps))))
        return 200, {"fiche": None, "pourquoi": "une fiche porte déjà ce nom : « the lighthouse tower interior » "
                                                "(d00000000001)",
                     "deja": {"id": "d00000000001", "nom": "the lighthouse tower interior"}}


def test_lot12b_au_rejeu_d_un_film_le_lieu_d_interieur_est_repris(fa, tmp_path):
    """Lot 12 (b) (dsh3-4a, 21/10) : fiche_creer refuse un nom déjà pris ; au 2e passage d'un film, le lieu d'intérieur
    est repris (« lieu_repris »), jamais absent : sans lui, le départ du plan 1 du phare sortait dehors (14/10)."""
    def chat_lieux(consigne):
        if "label of its place" in consigne:
            return '{"lieux": ["phare", "quai", "phare"], "dedans": {"phare": "inside the lighthouse tower"}}'
        return chat(consigne)
    studio = StudioDuRejeu()
    etat = fa.nouvel_etat("Oscar monte au phare.", essai=True, chemin="plans")
    fa.Film(etat, tmp_path, studio, chat_lieux, dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert etat["fiches_lieux"] == {"phare": "d00000000001"}
    lignes = {j["etape"]: j for j in etat["journal"]}
    assert lignes["lieu_repris"]["lieu"] == "phare" and lignes["lieu_repris"]["fiche"] == "d00000000001"
    assert lignes["lieu_repris"]["nom"] == "the lighthouse tower interior"
    assert [j["lieu"] for j in etat["journal"] if j["etape"] == "lieu_absent"] == ["quai"]
    plans = [x for _m, c, x in studio.appels if c == "/video-h3/plan"]
    assert [p.get("lieu") for p in plans] == ["d00000000001", None, "d00000000001"]


def test_lot12b_un_personnage_se_reprend_avec_la_cle_de_fiche_creer(fa):
    """« the Oscar » reprend « Oscar » : la même clé que fiche_creer (casse, article en tête, espaces), sinon le
    Studio rendrait 409 et le film s'arrêterait."""
    import video_h3
    fiches = [{"id": "a1", "nom": "Oscar"}, {"id": "b2", "nom": "The  Lighthouse Keeper"}]
    assert fa.fiche_du_nom(fiches, "the  OSCAR")["id"] == "a1"
    assert fa.fiche_du_nom(fiches, "lighthouse keeper")["id"] == "b2"
    assert fa.fiche_du_nom(fiches, "Oscar's dog") is None
    assert video_h3.cle_de_fiche("the  OSCAR") == video_h3.cle_de_fiche("Oscar")
