"""Le film automatique : d'un texte simple à un film fini (03/10/2026).

Demande du propriétaire, 03/10 au soir : « nos idées doivent être implantées dans studio et
aller jusqu'à un film haute résolution compressé avec musique », « il part d'un texte simple et
tout se déroule automatiquement », « modal que pour la musique sinon en local ».

Un fil enchaîne les routes du Studio, comme la page les appellerait, sans rien retoucher :
  1. les personnages de l'histoire (chat du Studio) → une fiche chacun, portrait de face et
     planche faits par l'image du Studio (les attributs viennent des images, jamais du texte) ;
  2. le découpage en plans (/video-h3/scenario/decouper) ;
  3. la musique, lancée tout de suite, instrumentale, chez Modal (/chanson/creer) ;
  4. le clip maître, toute l'histoire en 15 s (/video-h3/maitre), jugé ; rejoué tant que le
     juge voit un défaut, ESSAIS_MAITRE fois au plus, le moins fautif gardé ;
  5. chaque plan déplié entre ses deux images du maître (/video-h3/maitre/{id}/deplier) ;
  6. le montage, l'agrandissement 4K sur la carte d'ici (/video-h3/finaliser, compressé en AV1
     par le Studio), puis la musique dessous (/video-h3/musique).
Chaque étape écrit l'état (fichier JSON) : la page, et le propriétaire au réveil, le lisent.
`appel(methode, chemin, corps)` rend (code, dict) ; `chat(consigne)` rend le texte du chat.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

import provenance
import sans_progres

ESSAIS_MAITRE = 3
ESSAIS_PLAN = 2          # un plan déplié que le juge refuse est retourné une fois ; le moins fautif reste
PERSONNAGES_MAX = 2
PLANS_MAX = 8            # 15 s de maître : au-delà, des plans de moins de 2 s
DEFINITION = "768p"      # les plans dépliés
# Le maître est un story-board : 480p. Mesuré le 03/10 (ffmpeg, scene > 0,3) : en 768p, 1 coupe
# franche sur 8 demandées (quatre maîtres « Le phare ») — H3 fond les plans l'un dans l'autre, et le
# fondu montre Oscar deux fois ; en 480p, 6 sur 6 (« Le jardin de verre » 5/5, essai à blanc 1/1).
DEFINITION_MAITRE = "480p"
ATTENTE_PAS_S = 15
ATTENTE_MAX_S = 4 * 3600
HISTOIRE_MAX = 2000
# L'essai à blanc (propriétaire, 03/10 : « un dry run deux clips de 2 s end to end (mvp) pour
# valider ») : deux plans, le maître le plus court de la grille (124 images, 5,2 s : H3 ne fait
# pas moins), 480p, un seul essai du maître ; toutes les étapes, jusqu'à la 4K et la musique.
REGLAGES = {"plans_max": PLANS_MAX, "longueur_maitre": 362, "definition": DEFINITION,
            "definition_maitre": DEFINITION_MAITRE, "essais_maitre": ESSAIS_MAITRE}
REGLAGES_ESSAI = {"plans_max": 2, "longueur_maitre": 124, "definition": "480p", "definition_maitre": "480p",
                  "essais_maitre": 1}
# FILM AUTO v2 (propriétaire, 12/10) : le maître sort du film automatique ; un clip par plan (/video-h3/plan), une
# action par clip de 124 images. `chemin` « maitre » reste possible ; un état sans `chemin` est un film du maître.
CHEMINS = ("plans", "maitre")
# Où le film tourne ses clips H3 et ses images de départ Qwen (propriétaire, 13/10 : « fais plutôt le film sur Modal ») :
# `reglages["ou"]`, « maison » par défaut ; un état sans la clé (d'avant le 13/10) tourne ici. La chanson reste chez Modal.
OUS = ("maison", "modal")
LONGUEUR_PLAN = 124
REGLAGES_PLANS = {"plans_max": PLANS_MAX, "definition": DEFINITION, "longueur_plan": LONGUEUR_PLAN}
# W1 (dsh3-14, 12/10) : trois plans à l'essai, marcher / monter / allumer la lampe. Journal du film 8348c1b1 (480p,
# carte d'ici, sans rejeu) : plan 1 10,3 min après le découpage (dessins du départ compris), plan 2 7,6 min ; trois
# plans ≈ 26 min, plus 7 à 10 min par rejeu.
REGLAGES_PLANS_ESSAI = {"plans_max": 3, "definition": "480p", "longueur_plan": LONGUEUR_PLAN}
# Ce que la route du découpage laisse au journal du film des plans (W2 / W6, (b), (c) ; dsh3-14, 12/10), une ligne
# chacun : jamais bloquant.
JOURNAL_DU_DECOUPAGE = ("coupe_molle", "coupe_convertie", "pose_de_suite", "ambiance_interdite",
                        "replique_apres_arret", "plan_sans_action", "niveau_de_depart", "redemande_sens",
                        "niveau_rendu", "niveau_corrige", "niveau_retabli")
# Le film en séquences (04/10, propriétaire : « un autre film de science-fiction avec Leila de 2 mn
# (15 s par clip) »). L'histoire est coupée en séquences de 15 s ; le maître joue les N séquences
# en 15 s (un plan chacune, en 768p), puis chaque séquence est dépliée en un clip de 15 s
# à vitesse normale, depuis sa première image dans le maître.
# Propriétaire, 04/10 : « la bonne solution pour avoir un film consistant était d'en faire 1 où tout
# le scénario se joue en 15 s ; on en extrait les images des 8 clips à vitesse normale ». Film 1 à 3
# du « Robot perdu » tournaient chaque séquence seule, d'une image de départ à elle : rien ne tenait
# le décor ni les personnages d'une séquence à l'autre.
# Le clip ne reçoit que son image de départ : un personnage absent de cette image n'a que son nom.
# « Le robot perdu », essai à blanc, 04/10 : Pixel, encore dans sa capsule au départ, est sorti en
# « tête cubique jaune pixélisée » (son nom pris au mot). Chaque séquence montre donc ses personnages
# dès sa première image ; une apparition se fait à la coupe entre deux séquences.
SEQUENCE_S = 15
SEQUENCES_MAX = 8
LONGUEUR_SEQUENCE = 362   # 15,1 s, le plus long clip de la grille H3

CONSIGNE_PERSONNAGES = (
    "Here is a short film story. List its characters who appear on screen (people, animals, robots...), at most %d, "
    "the main one first. For each, give the name used in the story and a visual description for a portrait "
    "artist: age, face, hair, build, clothes; one sentence, in French. Answer with JSON only: "
    "{\"personnages\": [{\"nom\": \"...\", \"description\": \"...\", \"genre\": \"personne\" or \"animal\"}]}"
    "\n\nStory:\n%s")
CONSIGNE_SEQUENCES = (
    "Here is a short film story. Split it into exactly %d consecutive sequences of 15 seconds each, in story "
    "order, covering the whole story. Each sequence is one or two sentences in French describing only what "
    "is seen (actions, places, light), with 2 or 3 visible actions at most, and names each character it shows "
    "by the name used in the story. Every character a sequence shows is already visible, in plain view, at its "
    "very first moment: nobody arrives, emerges, wakes up inside something or is discovered during a sequence; "
    "such a reveal happens at the cut between two sequences, the next one opening on the revealed character. "
    "Each sequence opens by naming its place and its time of day or light, as the story sets them "
    "(\"Dans le jardin, la nuit, ...\"), so that it reads alone; it never changes them unless the story does. "
    "Each character and each object keeps the exact name the story gives it, every time, never a synonym, a "
    "description or another name. "
    "No dialogue. Answer with JSON only: {\"sequences\": [\"...\", \"...\"]}"
    "\n\nStory:\n%s")
# « Le robot perdu », film 4, 04/10 : chaque séquence est découpée seule ; « Pixel flotte dans les
# airs » sans « la nuit » est sorti « in the evening sun », la colline « in the afternoon sun » —
# le moment de l'histoire perdu d'une séquence à l'autre. Chaque séquence le dit donc elle-même.
# Le même film : les 8 séquences jointes faisaient une invite de maître de 4 254 caractères (4 000 au
# plus pour H3) ; le Studio y ajoute environ 180 caractères par plan (coupe datée, caméra). Chaque
# texte de séquence tient donc dans sa part de TEXTES_MAITRE_MAX, condensé par le chat sans perdre
# d'action (le clip déplié joue ce même texte pendant 15 s).
TEXTES_MAITRE_MAX = 2200
# Film 5 relancé, 04/10 : la syntaxe H3 (champs, étiquettes à la place des noms) a porté l'invite du
# maître à 4 102 caractères. Ce que le Studio ajoute dépend des étiquettes : au refus, le film condense
# ses plans d'autant que l'invite dépasse, et redemande.
INVITE_MAX = 7000   # video_h3.INVITE_MAX (05/10 : la limite de MiniMax, 4 000 avant)
INVITE_MARGE = 150
_TROP_LONGUE = re.compile(r"Invite trop longue : (\d+) caract")
DEPART_REDEMANDES = 2
_DEPART_REFUSE = re.compile(r"plan 1, r[eè]gle (?:\d+ : [^;]*image de d[ée]part|(?:6|7|8|16) :)", re.IGNORECASE)
_REGLE = re.compile(r"plan (\d+), r[eè]gle (\d+) :([^;]*)", re.IGNORECASE)
_COMPTE = re.compile(r"Compt[ée] : (\d+)", re.IGNORECASE)


def regles_refusees(detail) -> frozenset:
    """{(plan, règle, compte)} d'un refus « Règles non suivies : … » ; compte = le nombre après « Compté : », sinon
    None. Les mots du Studio changent d'une demande à l'autre : seuls ces trois-là comptent (eb171285 : 2 → 1)."""
    return frozenset((int(p), int(r), int(m.group(1)) if (m := _COMPTE.search(t)) else None)
                     for p, r, t in _REGLE.findall(str(detail or "")))


def avec_departs(plans: list, rendu) -> list:
    """Les plans avec les images de départ que le Studio a déjà faites et jointes à son refus (409, `departs`) :
    « tourner quand même » les reprend au lieu d'en redessiner (film d151, 08/10 : 3 départs de plus chez Modal)."""
    detail = (rendu or {}).get("detail")
    departs = detail.get("departs") if isinstance(detail, dict) else None
    if not isinstance(departs, dict):
        return plans
    return [dict(p, **departs[str(k)]) if isinstance(departs.get(str(k)), dict) else p
            for k, p in enumerate(plans, 1)]


# Règle 6 sur l'image de départ du maître : « plan 1, règle 6 : Compté : a lantern ×0. » (d151, 08/10 : la lanterne
# absente du départ, le gardien l'a prise hors champ dans le clip).
_COMPTE_REGLE_6 = re.compile(r"plan 1, r[eè]gle 6 : Compt[ée] : (.*?)\.(?:['\"]|\s*;|\s*$)", re.IGNORECASE)


# Un nombre dit par le plan (« two lamps », « a pair of », « 3 lanterns ») : l'objet n'y est pas seul, un compte ×2
# n'est pas un doublon. Un nom au pluriel (« lamps », pas « glass », « compass », « iris ») non plus ; « lens »,
# « canvas », « atlas » sont au singulier (revue dsh3-14, 10/10).
_PLUSIEURS = re.compile(r"\b(?:two|three|four|five|six|seven|eight|nine|ten|several|many|some|pair|pairs|both|"
                        r"couple|row|rows|group|set|stack|\d+)\b", re.IGNORECASE)
_SINGULIERS_EN_S = frozenset({"lens", "canvas", "atlas"})


def _pluriel(nom: str) -> bool:
    dernier = (nom.split() or [""])[-1].casefold()
    return len(dernier) > 2 and dernier[-1] == "s" and dernier[-2] not in "siu" and dernier not in _SINGULIERS_EN_S


def _plan_en_veut_un(nom: str, element: dict, texte: str) -> bool:
    """Le plan veut UN seul `nom` : nom au singulier, aucun nombre dans son nom, son début, ni juste devant lui
    dans le texte (trois mots)."""
    if _pluriel(nom) or _PLUSIEURS.search(nom) or _PLUSIEURS.search(str(element.get("debut") or "")):
        return False
    for m in re.finditer(re.escape(nom), texte, re.IGNORECASE):
        if _PLUSIEURS.search(" ".join(texte[:m.start()].split()[-3:])):
            return False
    return True


def objets_absents_du_depart(detail, plan: dict, fiches: list) -> list:
    """[(objet, raison)] : les objets nommés du plan 1 que la règle 6 a comptés ×0 sur l'image de départ, ou ×2 et
    plus quand le plan n'en veut qu'un (doublon, film c2cff du 10/10 : « large lamp ×2 », la 2ᵉ lampe héritée par
    tous les clips) ; une personne de fiche n'en est pas (elle se juge par les règles 7 et 16). La raison dit au
    dessin suivant ce que le texte du plan en dit."""
    m = _COMPTE_REGLE_6.search(str(detail or ""))
    if not m:
        return []
    elements = {str(e.get("nom") or "").casefold(): e for e in plan.get("elements") or [] if isinstance(e, dict)}
    personnes = {str(f.get("nom") or "").casefold() for f in fiches or []}
    texte = str(plan.get("image_paroles") or "")
    sortie = []
    for compte in m.group(1).split(", "):
        nom, _, n = compte.strip().rpartition(" ×")
        element = elements.get(nom.casefold())
        if element is None or nom.casefold() in personnes or not n.isdigit():
            continue
        if n != "0" and (int(n) < 2 or not _plan_en_veut_un(nom, element, texte)):
            continue
        morceau = next((x.strip() for x in re.split(r"[;:.]", texte) if nom.casefold() in x.casefold()), "")
        if n == "0":
            raison = ("%s is missing from the image: it must be there as the shot says: \"%s\"" % (nom, morceau)
                      if morceau else "%s is missing from the image." % nom)
        else:
            # Le début de l'élément, pas la phrase : celle du plan 1 dépasse souvent 300 signes et l'objet y est
            # à la fin (c2cff : « …and large lamp in the foreground on the right, unlit »).
            debut = str(element.get("debut") or "").strip()
            raison = ("%s appears %s times in the image: there must be only one, as the shot says: \"%s %s\""
                      % (nom, n, nom, debut) if debut
                      else "%s appears %s times in the image: there must be only one." % (nom, n))
        sortie.append((nom, raison[:300]))
    return sortie


CONSIGNE_CONDENSER = (
    "Shorten this film shot description to at most %d characters. Keep the shot size, the light, every "
    "character with where they stand and face, and every action in order; drop repetitions and adjectives "
    "that change nothing on screen. %sEnglish. Answer with the shortened text only.\n\n%s")
CONDENSER_ESSAIS = 2


def condenser(chat, texte: str, cible: int, noms=(), elements=()) -> str:
    """Le texte condensé par le chat (CONSIGNE_CONDENSER), "" s'il est vide ou perd un nom, deux demandes au plus.
    Revue W2b : les noms des fiches restent en français ; sans règle ni contrôle, la condensation rendait « le vieux
    gardien de phare » en « the old keeper ». Une fiche `noms` se cherche par motif_fiche ; un élément `elements`
    comme dans lire_developpe (element_perdu : « the lantern » rendu « a lantern » ou « lanterns » est gardé ; exigé
    mot pour mot, il arrêtait le film au maître trop long, revue 2)."""
    from video_h3 import REGLE_NOMS_EXACTS, _nom_perdu, _noms_gardes, element_perdu
    gardes = _noms_gardes(list(noms) + list(elements))
    regle = ("The characters and objects are named %s; %s. " % (", ".join("« %s »" % n for n in gardes),
                                                               REGLE_NOMS_EXACTS)) if gardes else ""
    for _ in range(CONDENSER_ESSAIS):
        court = " ".join(str(chat(CONSIGNE_CONDENSER % (cible, regle, texte)) or "").split()).strip('"')
        if court and not _nom_perdu(texte, court, noms) and not element_perdu(texte, court, elements):
            return court
    return ""
# La caméra (04/10, propriétaire : « la caméra doit être mise en œuvre aussi ») : le découpage laisse la
# caméra au Studio (le menu de la page), et le film automatique n'en choisissait aucune — « The camera
# holds a static shot » dans chaque plan. Le chat en choisit une par plan, dans le menu du Studio.
CONSIGNE_CAMERA = (
    "Here are the shots of a short film, in order. Choose ONE camera movement for each shot, as a "
    "cinematographer would, to tell the story: the camera moves in most shots; \"fixe\" (static) only for "
    "a shot that needs stillness, never twice in a row. Follow a character who walks or flies (\"suit\"), "
    "push in on a discovery or an emotion (\"avance\"), tilt up to the sky (\"bascule_haut\"), pull out "
    "or rise to reveal a place (\"recule\", \"monte\"), arc around a meeting (\"arc\"). Keep the faces as "
    "they are: amplitude \"petite\" or \"\" (normal), never \"grande\" when a face is in close-up. "
    "Allowed movements: %s. Allowed amplitudes: \"petite\", \"\", \"grande\". Allowed speeds: \"lente\", "
    "\"\", \"rapide\". Answer with JSON only: {\"cameras\": [{\"mouvement\": \"...\", \"amplitude\": \"...\", "
    "\"vitesse\": \"...\"}]}, one per shot, in order.\n\nShots:\n%s")
CAMERA_SECOURS = {"mouvement": "avance", "amplitude": "petite", "vitesse": "lente"}
# Le fond sonore (05/10, propriétaire : « ok fais 1 + 2 ») : chaque clip H3 réinvente son ambiance ; au
# montage, un même lieu garde un même fond sous ses coupes. Le chat dit quels plans partagent un lieu.
CONSIGNE_LIEUX = (
    "Here are the shots of a short film, in order. Give each shot the label of its place: the SAME label for "
    "shots in the same place (same room, street, garden...), even far apart in the film, a new label for a "
    "new place. Labels are short lowercase words (a-z, 0-9, -). Answer with JSON only: "
    "{\"lieux\": [\"...\", \"...\"]}, one per shot, in order.\n\nShots:\n%s")
# W3 (dsh3-14, 12/10, film 8348c1b1) : « dans le phare », mais chaque plan disait « at night under a starry sky » et
# l'escalier est sorti dehors. La même demande des lieux dit aussi, d'après l'histoire, quels lieux sont à l'intérieur.
CONSIGNE_DEDANS = (
    "\n\nThe story of the film:\n%s\n\nIn the same JSON object, under \"dedans\", give each label whose place is "
    "INDOORS in the story (a room, a tower, a cellar, a cabin...) with a few English words that say it, starting "
    "with \"inside\": {\"dedans\": {\"lighthouse\": \"inside the lighthouse tower\"}}. A place outdoors is not in "
    "\"dedans\".")
CONSIGNE_MUSIQUE = (
    "Here is a short film story. Write the style of an instrumental film score for it, in English, in at most "
    "25 words: genre, instruments, tempo, mood. No vocals. Answer with the style only.\n\nStory:\n%s")


def lire_personnages(reponse: str) -> list:
    t = str(reponse or "")
    debut, fin = t.find("{"), t.rfind("}")
    try:
        d = json.loads(t[debut:fin + 1]) if debut >= 0 else None
    except ValueError:
        d = None
    gens = (d or {}).get("personnages") if isinstance(d, dict) else None
    if not isinstance(gens, list):
        raise ValueError("Les personnages de l'histoire n'ont pas pu être lus.")
    propres = []
    for g in gens[:PERSONNAGES_MAX]:
        if not isinstance(g, dict):
            continue
        nom = " ".join(str(g.get("nom") or "").split())[:60]
        description = " ".join(str(g.get("description") or "").split())[:800]
        if nom and description:
            # Le Studio n'a pas de fiche « animal » (personne, objet, pose, décor) : un personnage à
            # l'écran est une « personne », comme Zib le Martien. 04/10, robot Pixel classé « animal »
            # par le chat → 400, le film arrêté à sa première étape.
            propres.append({"nom": nom, "description": description, "genre": "personne"})
    if not propres:
        raise ValueError("L'histoire n'a aucun personnage lisible.")
    return propres


def lire_sequences(reponse: str, nombre: int) -> list:
    t = str(reponse or "")
    debut, fin = t.find("{"), t.rfind("}")
    try:
        d = json.loads(t[debut:fin + 1]) if debut >= 0 else None
    except ValueError:
        d = None
    brutes = (d or {}).get("sequences") if isinstance(d, dict) else None
    textes = [" ".join(str(s or "").split())[:600] for s in brutes] if isinstance(brutes, list) else []
    textes = [s for s in textes if s]
    if len(textes) != nombre:
        raise ValueError("L'histoire devait tenir en %d séquences, le chat en a rendu %d." % (nombre, len(textes)))
    return textes


def fiche_du_nom(fiches: list, nom: str):
    """La fiche déjà faite qui porte ce nom : la plus complète (angles), puis la plus récente.
    04/10, « un autre film avec Leila » : Leila a sa fiche (4 angles) depuis le 28/09 ; en refaire
    une changerait son visage. Et « Le phare » avait laissé sept Oscar, un par film. Lot 12 (b) : la clé de
    fiche_creer (casse, article en tête, espaces), qui refuse sinon le nom (409) : « the Oscar » reprend « Oscar »."""
    from video_h3 import cle_de_fiche
    cle = cle_de_fiche(nom)
    memes = [f for f in fiches or [] if isinstance(f, dict) and f.get("id") and cle_de_fiche(f.get("nom")) == cle]
    return max(memes, key=lambda f: (len(f.get("angles") or []), str(f.get("cree_le") or ""))) if memes else None


def _un_cadrage(texte: str) -> str:
    """Une séquence est UN plan du maître : un seul cadrage (règle 18, video_h3.un_seul_cadrage)."""
    from video_h3 import un_seul_cadrage
    return un_seul_cadrage(texte)


def lire_cameras(reponse: str, nombre: int) -> list:
    """Une caméra du menu du Studio par plan ; un choix illisible ou hors menu devient CAMERA_SECOURS
    (une petite avancée lente), jamais la caméra fixe par défaut."""
    from video_h3 import lire_camera   # le menu et ses contrôles sont ceux de la page
    t = str(reponse or "")
    debut, fin = t.find("{"), t.rfind("}")
    try:
        d = json.loads(t[debut:fin + 1]) if debut >= 0 else None
    except ValueError:
        d = None
    brutes = (d or {}).get("cameras") if isinstance(d, dict) else None
    brutes = brutes if isinstance(brutes, list) else []
    cameras = []
    for k in range(nombre):
        try:
            c = lire_camera(brutes[k] if k < len(brutes) and isinstance(brutes[k], dict) else None)
        except ValueError:
            c = None
        deux_fixes = c and c["mouvement"] == "fixe" and cameras and cameras[-1]["mouvement"] == "fixe"
        if k >= len(brutes) or not c or c["mouvement"] == "auto" or deux_fixes:
            c = dict(CAMERA_SECOURS)   # absent, illisible, au choix du modèle, ou fixe deux fois de suite
        cameras.append(c)
    return cameras


def lire_lieux(reponse: str, nombre: int):
    """Une étiquette de lieu par plan, ou None si la réponse ne les donne pas toutes : sans lieux sûrs,
    le montage garde le son de chaque clip (mettre le fond d'un lieu sous un autre serait pire)."""
    t = str(reponse or "")
    debut, fin = t.find("{"), t.rfind("}")
    try:
        d = json.loads(t[debut:fin + 1]) if debut >= 0 else None
    except ValueError:
        d = None
    brutes = (d or {}).get("lieux") if isinstance(d, dict) else None
    if not isinstance(brutes, list) or len(brutes) != nombre:
        return None
    lieux = [re.sub(r"[^a-z0-9-]+", "-", str(x).lower()).strip("-")[:40] for x in brutes]
    return lieux if all(lieux) else None


def lire_dedans(reponse: str, lieux) -> dict:
    """{étiquette : « inside … »} pour les lieux d'intérieur (W3), seulement des étiquettes de `lieux` ; une phrase
    qui ne commence pas par « inside », trop longue ou avec un mot-outil français est laissée de côté ({} si rien ne
    tient)."""
    from video_h3 import _MOTS_FRANCAIS
    t = str(reponse or "")
    debut, fin = t.find("{"), t.rfind("}")
    try:
        d = json.loads(t[debut:fin + 1]) if debut >= 0 else None
    except ValueError:
        d = None
    brutes = d.get("dedans") if isinstance(d, dict) else None
    if not isinstance(brutes, dict) or not lieux:
        return {}
    dedans = {}
    for cle, phrase in brutes.items():
        cle = re.sub(r"[^a-z0-9-]+", "-", str(cle).lower()).strip("-")[:40]
        phrase = " ".join(str(phrase or "").split()).rstrip(".,;:")
        phrase = phrase[:1].lower() + phrase[1:]
        if (cle in lieux and re.fullmatch(r"inside(?: [A-Za-z'-]+){1,7}", phrase)
                and not _MOTS_FRANCAIS.search(phrase)):
            dedans[cle] = phrase
    return dedans


# « at night under a starry sky » : le ciel d'un plan d'intérieur ; son lieu le remplace.
_SOUS_LE_CIEL = re.compile(r",?\s*\b(?:under|beneath) (?:a|the) (?:[a-z-]+ ){0,3}sky\b", re.I)
# Revue dsh3-14 : un lieu déjà dit dans la première phrase, dedans (« inside the tower », pas « inside his pocket »)
# ou dehors (le plan n'est pas dans le lieu d'intérieur que la passe des lieux lui donne : on n'y touche pas).
_DEJA_DEDANS = re.compile(r"\binside (?:the|a|an) \w", re.I)
_DEHORS = re.compile(r"\b(?:outside|outdoors?|exterior|in the open air|on the (?:quay|pier|dock|jetty|rocks?|beach|"
                     r"shore|cliffs?|deck)|quay(?:side)?|in the (?:garden|street|yard|courtyard))\b", re.I)


def dire_le_dedans(plans: list, lieux, dedans: dict) -> tuple:
    """(plans, numéros changés) : le texte de chaque plan d'un lieu d'intérieur dit ce lieu (W3) ; « under a starry
    sky » y devient ce lieu, sinon le lieu suit le cadrage de la première phrase. Un texte dont la première phrase dit
    déjà « inside the/a <lieu> », ou un dehors (_DEHORS), reste tel quel."""
    from video_h3 import _VALEUR_DE_PLAN
    sortie, changes = [], []
    for k, p in enumerate(plans):
        phrase = dedans.get(lieux[k]) if lieux and k < len(lieux) else None
        texte = str(p.get("image_paroles") or "")
        tete = re.split(r"[.!?\n]", texte)[0]
        if not phrase or _DEJA_DEDANS.search(tete) or _DEHORS.search(tete):
            sortie.append(p)
            continue
        nouveau, n = _SOUS_LE_CIEL.subn(" " + phrase, texte, count=1)
        if not n:
            m = _VALEUR_DE_PLAN.search(re.split(r"[.!?\n]", texte)[0])
            reste = texte[m.end():] if m else ""
            nouveau = (texte[:m.end()] + ", " + phrase + ("" if re.match(r"[,.:;!?]", reste) else ",") + reste) if m \
                else phrase[:1].upper() + phrase[1:] + ". " + texte
        sortie.append(dict(p, image_paroles=nouveau))
        changes.append(k + 1)
    return sortie, changes


def lire_style(reponse: str) -> str:
    style = " ".join(str(reponse or "").replace("\"", "").split())[:300]
    if not style:
        raise ValueError("Le style de la musique n'a pas pu être lu.")
    return style


class Arret(Exception):
    """Une étape impossible : le film s'arrête là, et l'état dit pourquoi."""


ARRET_DEMANDE = "arrêté à la demande"


def drapeau_arret(dossier, fid: str) -> Path:
    """Fichier posé par la route /arreter, à côté de l'état (le fil réécrit l'état de sa mémoire : un drapeau
    dedans serait écrasé)."""
    return Path(dossier) / (fid + ".arret")


class Film:
    def __init__(self, etat: dict, dossier: Path, appel: Callable, chat: Callable,
                 dormir: Callable = time.sleep):
        self.etat, self.dossier, self._appel, self.chat, self.dormir = etat, dossier, appel, chat, dormir

    def verifier_arret(self):
        if drapeau_arret(self.dossier, self.etat["id"]).exists():
            raise Arret(ARRET_DEMANDE)

    def appel(self, methode: str, chemin: str, corps=None):
        """Avant chaque nouveau travail (tout ce qui n'est pas une lecture), le drapeau d'arrêt ; le travail en cours
        n'est jamais tué."""
        if methode != "GET":
            self.verifier_arret()
        return self._appel(methode, chemin, corps)

    # --- l'état, écrit à chaque pas ---
    def ecrire(self):
        chemin = self.dossier / (self.etat["id"] + ".json")
        chemin.parent.mkdir(parents=True, exist_ok=True)
        provisoire = chemin.with_suffix(".tmp")
        provisoire.write_text(json.dumps(self.etat, ensure_ascii=False, indent=1), encoding="utf-8")
        provisoire.replace(chemin)

    def ou(self) -> str:
        return (self.etat.get("reglages") or {}).get("ou") or "maison"

    def noter(self, etape: str, **quoi):
        self.etat["etape"] = etape
        self.etat["journal"].append(dict({"le": round(time.time()), "etape": etape}, **quoi))
        self.ecrire()

    def route(self, methode: str, chemin: str, corps=None, attendu=(200,)) -> dict:
        code, rendu = self.appel(methode, chemin, corps)
        if code not in attendu:
            detail = rendu.get("detail") if isinstance(rendu, dict) else rendu
            raise Arret("%s %s : %s %s" % (methode, chemin, code, str(detail)[:600]))
        return rendu

    def route_rendue(self, code: int, rendu, chemin: str) -> dict:
        """Comme `route`, pour un POST déjà appelé."""
        if code != 200:
            detail = rendu.get("detail") if isinstance(rendu, dict) else rendu
            raise Arret("POST %s : %s %s" % (chemin, code, str(detail)[:600]))
        return rendu

    def attendre(self, jid: str) -> dict:
        """Le travail fini (réussi ou non) ; Arret s'il dépasse ATTENTE_MAX_S."""
        debut = time.time()
        while True:
            job = self.route("GET", "/jobs/" + jid)
            if job.get("status") not in ("queued", "running"):
                return job
            if time.time() - debut > ATTENTE_MAX_S:
                raise Arret("Le travail %s n'a pas fini en %d s." % (jid, ATTENTE_MAX_S))
            self.dormir(ATTENTE_PAS_S)

    def reussi(self, jid: str, quoi: str) -> dict:
        job = self.attendre(jid)
        if job.get("status") != "succeeded":
            raise Arret("%s a échoué : %s" % (quoi, str(job.get("error") or job.get("status"))[:600]))
        return job

    # --- les étapes ---
    def personnages(self):
        gens = lire_personnages(self.chat(CONSIGNE_PERSONNAGES % (PERSONNAGES_MAX, self.etat["histoire"])))
        existantes = self.route("GET", "/video-h3/fiches")
        existantes = existantes.get("fiches") if isinstance(existantes, dict) else None
        fiches = []
        for g in gens:
            deja = fiche_du_nom(existantes if isinstance(existantes, list) else [], g["nom"])
            if deja:
                fiches.append({"id": deja["id"], "nom": deja.get("nom") or g["nom"],
                               "description": deja.get("description") or g["description"], "reprise": True})
                continue
            f = self.route("POST", "/video-h3/fiches", g)
            # `ou` exigé depuis le 20/10 (lot A) ; la carte d'ici par défaut (lot 3 : l'image Gemini rend 402), le
            # routeur au choix (`reglages["ou_fiches"]`), sans repli de l'un sur l'autre
            ou = (self.etat.get("reglages") or {}).get("ou_fiches") or "maison"
            self.route("POST", "/video-h3/fiches/%s/images/face" % f["id"], {"ou": ou})
            self.route("POST", "/video-h3/fiches/%s/planche" % f["id"], {"ou": ou})
            fiches.append({"id": f["id"], "nom": g["nom"], "description": g["description"]})
        self.etat["fiches"] = fiches
        self.noter("personnages", fiches=[f["id"] for f in fiches])

    def _decoupage_studio(self, texte: str, fiches: list) -> dict:
        """Le découpage du Studio ; son 502 dit « réessayez » (le chat a inventé une réplique : « Le
        robot perdu », film 5, séquence 5, « Look at the stars. ») — deux nouvelles demandes."""
        corps = {"scenario": texte, "fiches": [f["id"] for f in fiches]}
        if self.chemin() == "plans":   # V2 : « coupe » par défaut entre les plans tournés seuls
            corps["chemin"] = "plans"
        for _ in range(0 if self.etat.get("essai") else 2):   # essai (08/10, itération MVP) : une seule demande
            code, rendu = self.appel("POST", "/video-h3/scenario/decouper", corps)
            if code != 502:
                return self._noms_du_decoupage(self.route_rendue(code, rendu, "/video-h3/scenario/decouper"))
            self.noter("decoupage_reessaye", erreur=str((rendu or {}).get("detail"))[:300], **_refus_du_decoupage(rendu))
        code, rendu = self.appel("POST", "/video-h3/scenario/decouper", corps)
        if code == 502:
            # dsh3-14, 12/10, film 99866da7 : arrêté sur « refait le mouvement » sans les réponses ; le refus garde
            # la raison, la redemande et les plans refusés (bornés par la route).
            self.noter("decoupage_refuse", raison=str((rendu or {}).get("detail") if isinstance(rendu, dict)
                                                      else rendu)[:600], **_refus_du_decoupage(rendu))
        return self._noms_du_decoupage(self.route_rendue(code, rendu, "/video-h3/scenario/decouper"))

    def _noms_du_decoupage(self, d) -> dict:
        """Point 5, étape 0 : ce que le découpage dit des noms d'objets (noms_unifies, noms_restants) et de sa
        redemande, gardé pour la ligne « decoupage » du journal (une séquence après l'autre)."""
        if isinstance(d, dict):
            vus = self.__dict__.setdefault("_noms_decoupages", [])
            vus.append({c: d[c] for c in ("noms_unifies", "noms_restants", "redemande", "hauteur_absente")
                        + JOURNAL_DU_DECOUPAGE if d.get(c)})
        return d

    def _ligne_noms(self) -> dict:
        vus = self.__dict__.pop("_noms_decoupages", [])
        unifies = {a: n for v in vus for a, n in (v.get("noms_unifies") or {}).items()}
        restants = [r for v in vus for r in v.get("noms_restants") or []]
        # W6 (dsh3-14, 12/10) : la redemande en entier ; coupée à 500 caractères, celle de f83ffddc perdait la raison
        # de la coupe molle.
        redemandes = [str(v["redemande"]) for v in vus if v.get("redemande")]
        # G4 (10/10) : une montée ou une descente sans hauteur écrite, après la redemande ; dite, jamais bloquante
        hauteurs = [h for v in vus for h in v.get("hauteur_absente") or []]
        # W2 / W6 (12/10) : une coupe sans changement franc (convertie en suite ou gardée), une suite qui re-pose son
        # départ, une ambiance interdite, une réplique dite après l'arrêt ; après la redemande
        restes = {quoi: [x for v in vus for x in v.get(quoi) or []] for quoi in JOURNAL_DU_DECOUPAGE}
        return dict(**({"noms_unifies": unifies} if unifies else {}), **({"noms_restants": restants} if restants else {}),
                    **({"redemande": redemandes} if redemandes else {}),
                    **({"hauteur_absente": hauteurs} if hauteurs else {}),
                    **{quoi: x for quoi, x in restes.items() if x})

    def _decouper(self, texte: str, fiches: list) -> list:
        d = self._decoupage_studio(texte, fiches)
        plans = d.get("plans") or []
        if not plans:
            raise Arret("Le découpage n'a rendu aucun plan.")
        r = self.etat["reglages"]
        if r["plans_max"] < PLANS_MAX:
            plans = plans[:r["plans_max"]]   # l'essai à blanc : les premiers plans seulement
        elif len(plans) > PLANS_MAX:
            raise Arret("Le découpage a rendu %d plans : %d au plus tiennent dans un clip maître de 15 s."
                        % (len(plans), PLANS_MAX))
        return self._avec_cameras(plans)

    def _avec_cameras(self, plans: list) -> list:
        from video_h3 import CAMERA_MOUVEMENTS
        permis = ", ".join('"%s"' % m for m in CAMERA_MOUVEMENTS if m not in ("auto", "tremble"))
        liste = "\n".join("%d. %s" % (k + 1, p.get("image_paroles") or "") for k, p in enumerate(plans))
        cameras = lire_cameras(self.chat(CONSIGNE_CAMERA % (permis, liste)), len(plans))
        return [dict(p, camera=c) for p, c in zip(plans, cameras)]

    def decoupage(self):
        if self.etat["reglages"].get("sequences", 1) > 1:
            self.etat["plans"] = self._avec_cameras([self._plan_de_sequence(k, s)
                                                     for k, s in enumerate(self.etat["sequences"])])
            # Point 5 (revue dsh3-14, 09/10) : chaque séquence est découpée seule ; un objet nommé autrement d'une
            # séquence à l'autre (07de22 : la capsule) n'a un seul nom qu'une fois le film assemblé.
            from video_h3 import unifier_noms_d_objets
            self.etat["plans"], unifies, restants = unifier_noms_d_objets(
                self.etat["plans"], [f.get("nom") for f in self.etat["fiches"]])
            self._noms_du_decoupage({"noms_unifies": unifies, "noms_restants": restants})
        else:
            self.etat["plans"] = self._decouper(self.etat["histoire"], self.etat["fiches"])
        ligne = self._ligne_noms()
        hauteurs = ligne.pop("hauteur_absente", None)
        if hauteurs:
            self.noter("hauteur_absente", elements=hauteurs)
        for quoi in JOURNAL_DU_DECOUPAGE:
            restes = ligne.pop(quoi, None)
            if restes:
                self.noter(quoi, plans=restes)
        self.noter("decoupage", plans=len(self.etat["plans"]), **ligne)
        self._lieux()
        self._fiches_lieux()

    def _fiches_lieux(self):
        """1 bis (dsh3-5c, 15/10) : dans le film des plans, la fiche de chaque lieu, une plaque Qwen faite d'après ses
        plans (/video-h3/lieu), que le départ de chaque coupe de ce lieu reçoit (_corps_plan). Banc du 14/10 : sans
        elle, le départ du plan 1 du phare est sorti dehors. Une route en échec ou sans fiche : « lieu_absent », et
        le film continue sans lieu, comme avant."""
        lieux = self.etat.get("lieux")
        if self.chemin() != "plans" or not lieux:
            return
        dedans, fiches = self.etat.get("dedans") or {}, {}
        plans = self.etat.get("plans") or []
        for etiquette in dict.fromkeys(lieux):
            corps = {"plans": [p for p, x in zip(plans, lieux) if x == etiquette], "ou": self.ou(),
                     **({"dedans": dedans[etiquette]} if dedans.get(etiquette) else {})}
            code, rendu = self.appel("POST", "/video-h3/lieu", corps)
            fid = rendu.get("fiche") if code == 200 and isinstance(rendu, dict) else None
            deja = rendu.get("deja") if code == 200 and isinstance(rendu, dict) else None
            if not fid and isinstance(deja, dict) and deja.get("id"):
                # Lot 12 (b) : la fiche de ce lieu existe déjà (2e passage du même film) ; reprise, jamais absente.
                fiches[etiquette] = deja["id"]
                self.noter("lieu_repris", lieu=etiquette, fiche=deja["id"], nom=deja.get("nom"))
                continue
            if not fid:
                pourquoi = rendu.get("pourquoi") or rendu.get("detail") if isinstance(rendu, dict) else rendu
                self.noter("lieu_absent", lieu=etiquette, code=code, pourquoi=str(pourquoi)[:300])
                continue
            fiches[etiquette] = fid
            self.noter("lieu", lieu=etiquette, fiche=fid, nom=rendu.get("nom"),
                       **({"plaques": rendu["plaques"]} if rendu.get("plaques") else {}),
                       **({"juge_muet": True} if rendu.get("juge_muet") else {}))
        self.etat["fiches_lieux"] = fiches

    def _lieux(self):
        """Le lieu de chaque plan, une fois après le découpage (J1 d, dsh3-14, 11/10) : le maître et les plans
        dépliés n'étiquettent pas un nom de fiche pris dans un lieu (« lantern » dans « lantern room », film
        09cbb68b), le montage y pose son fond. Chat en panne ou réponse incomplète : « lieux_absents », None, et
        le film continue sans cette protection (ni 502 ni nouvel essai)."""
        plans = self.etat.get("plans") or []
        liste = "\n".join("%d. %s" % (k + 1, p.get("image_paroles") or "") for k, p in enumerate(plans))
        lieux, erreur, reponse = None, "", ""
        # W3 : le film des plans demande aussi ses lieux d'intérieur, d'après l'histoire (même appel)
        plans_seuls = self.chemin() == "plans"
        consigne = CONSIGNE_LIEUX % liste + (CONSIGNE_DEDANS % self.etat.get("histoire", "") if plans_seuls else "")
        try:
            reponse = self.chat(consigne)
            lieux = lire_lieux(reponse, len(plans))
        except Exception as exc:   # noqa: BLE001 -- le chat lève HTTPException (429, 502, 503)
            erreur = str(getattr(exc, "detail", exc))[:200]
        self.etat["lieux"] = lieux
        if not lieux:
            self.noter("lieux_absents", **({"erreur": erreur} if erreur else {}))
        elif plans_seuls:
            dedans = lire_dedans(reponse, lieux)
            self.etat["dedans"] = dedans   # 1 bis : la plaque et le départ de chaque lieu d'intérieur le disent
            self.etat["plans"], changes = dire_le_dedans(plans, lieux, dedans)
            if dedans:
                self.noter("dedans", lieux=dedans, plans=changes)

    def _avec_lieux(self, corps: dict) -> dict:
        return dict(corps, lieux=self.etat["lieux"]) if self.etat.get("lieux") else corps

    def _plan_de_sequence(self, k: int, s: dict) -> dict:
        """Une séquence = un plan du maître, déplié en un clip de 15 s. Le découpage du Studio la
        traduit et en retire la tenue ; ses plans sont joints en un seul texte, que le clip déplié
        joue à vitesse normale. Entre deux séquences, une coupe (« Le robot perdu », film 2 : une
        suite demandée, H3 coupe ou fond quand même, et le fondu dédouble Leila)."""
        texte = s["texte"]
        d = self._decoupage_studio(texte, self._fiches_de(texte))
        plans = d.get("plans") or []
        if not plans:
            raise Arret("Le découpage de la séquence %d n'a rendu aucun plan." % (k + 1))
        joint = _un_cadrage(" ".join(" ".join(str(p.get("image_paroles") or "").split()) for p in plans))
        part = TEXTES_MAITRE_MAX // self.etat["reglages"]["sequences"]
        # Le chat vise à peu près (film 5, séquence 6 : 280 caractères deux fois pour 275) : on lui
        # demande les 4/5 de la part.
        for _ in range(3):
            if len(joint) <= part:
                break
            court = condenser(self.chat, joint, part * 4 // 5, *self._noms_a_garder(plans))
            if court:
                joint = _un_cadrage(court)
        if len(joint) > part:
            raise Arret("Séquence %d : texte de %d caractères, %d au plus pour tenir dans le maître."
                        % (k + 1, len(joint), part))
        self.noter("sequence_texte", sequence=k + 1, caracteres=len(joint))
        return dict(plans[0], image_paroles=joint, enchainement="coupe",
                    longueur=self.etat["reglages"]["longueur_plan"])

    def musique_lancee(self):
        style = lire_style(self.chat(CONSIGNE_MUSIQUE % self.etat["histoire"]))
        # La chanson du Studio dure « jusqu'à 1, 2 ou 3 minutes » : la plus courte qui couvre le film.
        secondes = self.etat["reglages"].get("sequences", 1) * SEQUENCE_S
        duree = "1" if secondes <= 60 else "2" if secondes <= 120 else "3"
        job = self.route("POST", "/chanson/creer", {"style": style, "lora": True, "duree": duree, "ou": "modal",
                                                    "titre": self.etat["titre"] + " (musique)"})
        self.etat["musique"] = {"job": job["id"], "style": style}
        self.noter("musique_lancee", job=job["id"])

    def _commun(self, fiches: list = None) -> dict:
        ids = [f["id"] for f in (fiches or self.etat["fiches"])]
        return {"fiches": ids} if len(ids) > 1 else {"fiche": ids[0]}

    def _noms_a_garder(self, plans: list) -> tuple:
        """(noms des fiches du film, noms des éléments de ces plans), que la condensation garde."""
        from video_h3 import noms_des_elements
        return [f["nom"] for f in self.etat.get("fiches") or []], [n for p in plans for n in noms_des_elements(p)]

    def _fiches_de(self, texte: str) -> list:
        """Les personnages qu'une séquence nomme ; tous si elle n'en nomme aucun. Une fiche donnée au
        maître sans que la séquence la montre ferait entrer le personnage dans l'image de départ."""
        bas = texte.casefold()
        nommes = [f for f in self.etat["fiches"] if f["nom"].casefold() in bas]
        return nommes or list(self.etat["fiches"])

    def maitre(self):
        self.etat["maitres"] = self._tourner_maitre(self.etat["plans"], self.etat["fiches"])
        self.etat["maitre"] = min(self.etat["maitres"], key=lambda e: (e["verdict"] != "ok", len(e["defauts"])))
        self.ecrire()

    def _tourner_maitre(self, plans: list, fiches: list, **marque) -> list:
        """Le clip en plans, jugé ; rejoué tant que le juge voit un défaut (essais_maitre au plus)."""
        essais = []
        r = self.etat["reglages"]
        for k in range(r["essais_maitre"]):
            # Chaque essai repart sans forcer : le Studio refait l'image de départ à chaque appel, et
            # un tournage forcé tournait une image que les règles n'avaient jamais vue.
            forcer = False
            corps = self._avec_lieux(dict(self._commun(fiches), plans=plans, ou=self.ou(),
                                          definition=r.get("definition_maitre") or r["definition"],
                                          longueur_maitre=r["longueur_maitre"], forcer=forcer))
            code, rendu = self._poster_maitre(corps, marque)
            plans = corps["plans"]
            # Film 5 relancé, 04/10 : « l'image de départ montre une rue asphaltée en ville et non un
            # jardin » — noté, puis tourné quand même. Une image de départ refusée est redemandée.
            # Essai (08/10, itération MVP : 24 min pour 2 clips) : notées, jamais redemandées ; le tournage forcé suit.
            if self.etat.get("essai") and code == 409 and _DEPART_REFUSE.search(str((rendu or {}).get("detail"))):
                self.noter("maitre_depart_regles_ignorees", refus=str((rendu or {}).get("detail"))[:1500], **marque)
                # Sauf un objet nommé absent du départ (règle 6, ×0) : redessiné UNE fois avec la raison, sur la
                # carte d'ici, avant de tourner (dsh3-14, 08/10, d151 : la lanterne prise hors champ dans le clip).
                # Un doublon de même (×2 d'un objet que le plan veut seul ; c2cff, 10/10 : deux lampes).
                absents = objets_absents_du_depart((rendu or {}).get("detail"), plans[0], fiches)
                if absents:
                    self.noter("maitre_depart_redessine", objets=[o for o, _r in absents], **marque)
                    corps["plans"] = [dict(plans[0], a_eviter_depart=[r for _o, r in absents])] + plans[1:]
                    code, rendu = self._poster_maitre(corps, marque)
                    plans = corps["plans"]
            avant = None
            for _ in range(0 if self.etat.get("essai") else DEPART_REDEMANDES):
                if code != 409 or not _DEPART_REFUSE.search(str((rendu or {}).get("detail"))):
                    break
                self.noter("maitre_depart_refuse", refus=str((rendu or {}).get("detail"))[:1500], **marque)
                regles = regles_refusees((rendu or {}).get("detail"))
                if regles and regles == avant:
                    self.noter("meme_refus", depart=True, regles=sorted(map(list, regles), key=str), **marque)
                    break
                avant = regles
                code, rendu = self._poster_maitre(corps, marque)
                plans = corps["plans"]
            if code == 409 and (rendu or {}).get("blocked_reasons"):
                # Point 5 (dsh3-14, 09/10) : un objet requis sans carte ; « tourner quand même » n'en fait pas.
                self.noter("maitre_bloque", refus=str(rendu.get("detail"))[:1500],
                           blocked_reasons=rendu["blocked_reasons"], **marque)
                raise Arret("POST /video-h3/maitre : 409 %s" % str(rendu.get("detail"))[:600])
            if code == 409 and not forcer:
                # Une règle d'avant tournage refusée : notée, puis « tourner quand même », comme la page
                # le propose ; la règle de la voix n'a jamais de passe-droit (le Studio refuse encore).
                self.noter("maitre_regles", refus=str((rendu or {}).get("detail"))[:1500], **marque)
                forcer = corps["forcer"] = True
                corps["plans"] = avec_departs(corps["plans"], rendu)
                code, rendu = self._poster_maitre(corps, marque)
                # condensés : l'essai suivant repart d'eux (film 5 relancé, 04/10), sans les départs repris (il
                # redessine le sien ; les plans du film n'en portent jamais). `a_eviter_depart` (objet absent du
                # départ, redessiné plus haut) reste, comme au chemin sans forcer : le départ redessiné de l'essai
                # suivant garde la raison (revue du 09/10)
                plans = [{c: v for c, v in p.items() if c not in ("image_depart", "description_depart")}
                         for p in corps["plans"]]
            if code != 200:
                raise Arret("POST /video-h3/maitre : %s %s" % (code, str((rendu or {}).get("detail"))[:600]))
            self.reussi(rendu["id"], "Le clip maître")
            verdict = self.route("POST", "/video-h3/jobs/%s/juger" % rendu["id"], {})
            defauts = verdict.get("defauts") or []
            essais.append({"job": rendu["id"], "verdict": verdict.get("verdict"), "defauts": defauts})
            tent = self.etat.setdefault("tentatives_maitre", [])
            tent.append({"objet": "maitre" + ("" if not marque else " " + json.dumps(marque, sort_keys=True)),
                         "verdict": verdict.get("verdict"), "defauts": [d.get("quoi") for d in defauts],
                         "entree": provenance.empreinte({
                             "plans": [{c: v for c, v in p.items() if c not in ("image_depart", "description_depart")}
                                       for p in corps["plans"]],
                             "commun": self._commun(fiches), "definition": corps["definition"],
                             "longueur_maitre": r["longueur_maitre"], "essai": bool(self.etat.get("essai"))})})
            self.noter("maitre", essai=k + 1, job=rendu["id"], verdict=verdict.get("verdict"),
                       defauts=[d.get("quoi") for d in defauts], **marque)
            if verdict.get("verdict") == "ok":
                break
            if r.get("routage") and sans_progres.garde(tent):
                self.noter("meme_refus", maitre=True, defauts=[d.get("quoi") for d in defauts], **marque)
                break
        return essais

    def _poster_maitre(self, corps: dict, marque: Optional[dict] = None) -> tuple:
        """POST /video-h3/maitre ; une invite trop longue pour H3 fait condenser les plans (_raccourcir),
        deux fois au plus. `corps["plans"]` reçoit les plans condensés. Chaque dessin de l'image de départ que le
        Studio rend (refus 409 ou travail) va au journal du film (G2, dsh3-14, 10/10)."""
        code, rendu = self._appel_maitre(corps, marque)
        for _ in range(2):
            trop = _TROP_LONGUE.search(str((rendu or {}).get("detail"))) if code == 400 else None
            if not trop:
                break
            corps["plans"] = self._raccourcir(corps["plans"], int(trop.group(1)))
            code, rendu = self._appel_maitre(corps, marque)
        return code, rendu

    def _appel_maitre(self, corps: dict, marque: Optional[dict]) -> tuple:
        code, rendu = self.appel("POST", "/video-h3/maitre", corps)
        source = (rendu or {}).get("detail") if code == 409 else (rendu or {}).get("video")
        dessins = source.get("dessins_depart") if isinstance(source, dict) else None
        if dessins:
            self.noter("maitre_depart_dessins", code=code, dessins=dessins, **(marque or {}))
            graves = [x for x in dessins if isinstance(x, dict) and x.get("depart_grave")]
            if graves:   # J5 (11/10) : aucun dessin sans faute grave ; le moins grave est parti
                self.noter("depart_grave", dessins=graves, **(marque or {}))
        collisions = source.get("collisions_fiches") if isinstance(source, dict) else None
        if collisions:   # J2 (11/10) : deux fiches d'objet pour un même nom ; la plus ancienne a servi
            self.noter("fiches_collision", collisions=collisions, **(marque or {}))
        return code, rendu

    def _raccourcir(self, plans: list, longueur: int) -> list:
        """Les textes des plans condensés d'autant que l'invite du maître dépasse INVITE_MAX, chacun à
        proportion de sa longueur ; gardés dans l'état (les clips dépliés jouent ces mêmes textes)."""
        exces = longueur - INVITE_MAX + INVITE_MARGE
        total = sum(len(p.get("image_paroles") or "") for p in plans) or 1
        nouveaux = []
        for p in plans:
            texte = str(p.get("image_paroles") or "")
            cible = max(len(texte) // 2, len(texte) - -(-exces * len(texte) // total))   # la moitié au plus par tour
            court = condenser(self.chat, texte, cible, *self._noms_a_garder([p]))
            court = _un_cadrage(court) if court else ""
            nouveaux.append(dict(p, image_paroles=court if court and len(court) < len(texte) else texte))
        if self.etat.get("plans") == plans:
            self.etat["plans"] = nouveaux
        self.noter("maitre_raccourci", invite=longueur,
                   caracteres=sum(len(p["image_paroles"]) for p in nouveaux))
        return nouveaux

    def sequences(self):
        n = self.etat["reglages"]["sequences"]
        erreur = ""
        for _ in range(2):   # le chat peut rendre une séquence de trop ou de moins : une seconde demande
            try:
                textes = lire_sequences(self.chat(CONSIGNE_SEQUENCES % (n, self.etat["histoire"])), n)
                break
            except ValueError as exc:
                erreur = str(exc)
        else:
            raise Arret(erreur)
        self.etat["sequences"] = [{"texte": t} for t in textes]
        self.noter("sequences", nombre=n)

    def deplier(self):
        # Film « Le phare », 03/10 : le maître le moins fautif n'avait pas fait deux coupes, et le
        # Studio refusait de le déplier ; les autres essais le pouvaient. Du moins fautif au plus
        # fautif, le premier qui se déplie. Le clip maître choisi par le propriétaire passe devant.
        choisi = self.etat.get("maitre_choisi")
        candidats = sorted(self.etat.get("maitres") or [self.etat["maitre"]],
                           key=lambda e: (e["job"] != choisi, e["verdict"] != "ok", len(e["defauts"])))
        refus = []
        for m in candidats:
            code, d = self.appel("POST", "/video-h3/maitre/%s/deplier" % m["job"],
                                 self._avec_lieux({"definition": self.etat["reglages"]["definition"], "ou": self.ou(),
                                                   "forcer": m["verdict"] != "ok", "retoucher": True}))
            if code == 200:
                break
            detail = str((d or {}).get("detail") if isinstance(d, dict) else d)[:600]
            if code != 409:
                raise Arret("POST /video-h3/maitre/%s/deplier : %s %s" % (m["job"], code, detail))
            refus.append(detail)
            self.noter("maitre_non_depliable", job=m["job"], refus=detail,
                       **({"blocked_reasons": d["blocked_reasons"]} if isinstance(d, dict) and d.get("blocked_reasons")
                          else {}))
        else:
            raise Arret("Aucun clip maître ne se déplie : " + " | ".join(refus))
        self.etat["maitre"] = m
        self.etat["clips"] = [{"job": j} for j in d["clips"]]
        # un plan qui repart de la dernière image du précédent (clés partagées, comme le Studio : suite_apres)
        cles = d.get("cles") or []
        for k, c in enumerate(self.etat["clips"]):
            if 0 < k < len(cles) and cles[k][0] == cles[k - 1][1]:
                c["suite"] = True
        self.noter("deplier", clips=d["clips"], cles=d.get("cles"), retouches=d.get("retouches"),
                   departs=d.get("departs"), continus=d.get("continus"),
                   **({"deja_en_vue": d["deja_en_vue"]} if d.get("deja_en_vue") else {}),
                   **({"cartes_manquantes": d["cartes_manquantes"]} if d.get("cartes_manquantes") else {}))
        if self.etat["reglages"].get("routage"):
            self._deplies_par_cause(m, d.get("retouches") or {})
            return
        for k, c in enumerate(self.etat["clips"]):
            c.update(self._juge(c["job"]), essais=1)
            self.noter("clip", plan=k + 1, job=c["job"], verdict=c["verdict"], defauts=c["defauts"])
            # Essai à blanc du 03/10 : les deux plans refusés (geste manquant) étaient gardés tels quels.
            # Audit du 04/10 : le rejeu repartait sans rien savoir du refus ; les fautes vues dans les
            # essais de ce plan vont à la retouche de son image de départ (`remarques`).
            # Une lumière qui dérive (jalon 0, 05/10) est une prise ratée : le rejeu, avec sa graine neuve,
            # suffit ; l'image de départ n'a pas à être retouchée pour elle.
            from video_h3 import DERIVE_DE_LUMIERE
            vues = [d for d in c["defauts"] or [] if not DERIVE_DE_LUMIERE.match(str(d or ""))]
            while c["verdict"] != "ok" and c["essais"] < ESSAIS_PLAN:
                r = self.route("POST", "/video-h3/maitre/%s/deplier" % m["job"],
                               self._avec_lieux({"definition": self.etat["reglages"]["definition"], "ou": self.ou(),
                                                 "forcer": m["verdict"] != "ok", "plans": [k + 1], "retoucher": True,
                                                 "remarques": {str(k + 1): vues}}))
                autre = dict(self._juge(r["clips"][0]), job=r["clips"][0])
                vues += [d for d in autre["defauts"] or [] if d not in vues and not DERIVE_DE_LUMIERE.match(str(d))]
                c["essais"] += 1
                self.noter("clip_rejoue", plan=k + 1, job=autre["job"], verdict=autre["verdict"],
                           defauts=autre["defauts"])
                if (autre["verdict"] != "ok", len(autre["defauts"])) < (True, len(c["defauts"])):
                    c.update(job=autre["job"], verdict=autre["verdict"], defauts=autre["defauts"])
                self.ecrire()

    def _deplies_par_cause(self, m: dict, retouches: dict = None):
        """Les plans dépliés jugés, puis rejoués selon la cause de chaque faute (`routage`, 08/10) : « texte » →
        le texte du plan réécrit (`corrections`) ; « image » (ou sans cause, comme avant) → la retouche de son
        image de départ (`remarques`) ; « video » → une graine neuve seule. Un plan dont toutes les fautes tiennent
        dans son début est gardé, coupé au montage (coupe_utile), sans rejeu. La même raison de refus deux fois
        de suite arrête ses rejeux (« meme_refus »). Une faute de personnage d'un plan parti de l'image du maître, quand
        le maître avait déjà la même, vient du maître (« cause_amont ») : notée, et le plan n'est pas rejoué pour elle
        seule. Une faute de personnage dite « video » qui survit à un rejeu passe « image » au rejeu suivant. Une faute
        de sens (« Sens : », spec H, 10/10) d'un plan quand le maître avait la sienne vient aussi du maître, sans
        condition de retouche : les clés du déplié portent le mouvement du maître."""
        maitre_faux = any(_personnage_faux(x.get("quoi") if isinstance(x, dict) else x) for x in m.get("defauts") or [])
        from video_h3 import SENS_FAUX
        maitre_sens = any(SENS_FAUX.match(str((x.get("quoi") if isinstance(x, dict) else x) or ""))
                          for x in m.get("defauts") or [])
        for k, c in enumerate(self.etat["clips"]):
            c.update(self._juge(c["job"]), essais=1)
            c.update(coupe_utile(c, suite=c.get("suite")))
            # le premier essai, repris au contrôle des raccords s'il raccorde mieux (_raccords)
            c["origine"] = {x: c[x] for x in ("job", "verdict", "defauts", "details")}
            self.noter("clip", plan=k + 1, job=c["job"], verdict=c["verdict"], defauts=c["defauts"],
                       **({"coupe_s": c["coupe_s"]} if c.get("coupe_s") else {}))
            self._identite_vers_image(k, c["details"])
            faux = [d["quoi"] for d in c["details"] if _personnage_faux(d.get("quoi"))]
            if not (maitre_faux and "image du maître" in str((retouches or {}).get(str(k + 1)) or "")):
                faux = []
            sens = [d["quoi"] for d in c["details"] if SENS_FAUX.match(d.get("quoi") or "")] if maitre_sens else []
            if faux or sens:
                c["cause_amont"] = "maitre"
                self.noter("cause_amont", plan=k + 1, cause_amont="maitre", defauts=faux + sens)
                if len(faux) + len(sens) == len(c["details"]):
                    continue   # réparer le maître est un autre chantier ; la graine seule n'y changera rien
            remarques, corrections = route_fautes(c["details"])
            tent = self.etat.setdefault("tentatives_deplier", [])
            reclasses = []

            def entree(k=k):
                # (texte du plan, definition, forcer, route) : le texte d'un plan déplié est fixé par (maître, numéro) ;
                # la route ne change qu'avec un reclassement. SANS remarques ni corrections : le 1er rejeu en a
                # toujours que le clip n'avait pas, et la garde ne comparerait jamais le clip à son rejeu (W4)
                return provenance.empreinte({"maitre": m["job"], "plan": k + 1,
                                             "definition": self.etat["reglages"]["definition"],
                                             "forcer": m["verdict"] != "ok", "route": sorted(reclasses)})
            tent.append({"objet": "plan %d" % (k + 1), "verdict": c["verdict"], "defauts": list(c["defauts"]),
                         "entree": entree()})
            vues_video = [x for x in c["details"] if x.get("cause") == "video"]
            while c["verdict"] != "ok" and not c.get("coupe_s") and c["essais"] < ESSAIS_PLAN:
                corps = {"definition": self.etat["reglages"]["definition"], "ou": self.ou(),
                         "forcer": m["verdict"] != "ok", "plans": [k + 1], "retoucher": True,
                         "remarques": {str(k + 1): remarques}}
                if corrections:
                    corps["corrections"] = {str(k + 1): corrections}
                r = self.route("POST", "/video-h3/maitre/%s/deplier" % m["job"], self._avec_lieux(corps))
                autre = dict(self._juge(r["clips"][0]), job=r["clips"][0])
                autre.update(coupe_utile(autre, suite=c.get("suite")))
                self._identite_vers_image(k, autre["details"])
                for d in autre["details"]:
                    if d.get("cause") == "video" and _personnage_faux(d.get("quoi")) and any(
                            x.get("cause") == "video" and _personnage_faux(x.get("quoi")) for x in vues_video):
                        d["cause"] = "image"
                        self.noter("cause_reclassee", plan=k + 1, quoi=d["quoi"], cause="image")
                        reclasses.append(d["quoi"])
                vues_video = [x for x in autre["details"] if x.get("cause") == "video"]
                plus_r, plus_c = route_fautes(autre["details"])
                remarques += [d for d in plus_r if d not in remarques]
                corrections += [d for d in plus_c if d not in corrections]
                c["essais"] += 1
                tent.append({"objet": "plan %d" % (k + 1), "verdict": autre["verdict"],
                             "defauts": list(autre["defauts"]), "entree": entree()})
                self.noter("clip_rejoue", plan=k + 1, job=autre["job"], verdict=autre["verdict"],
                           defauts=autre["defauts"], causes=sorted({d.get("cause", "") for d in autre["details"]}),
                           **({"coupe_s": autre["coupe_s"]} if autre.get("coupe_s") else {}))
                if _rang(autre) < _rang(c):
                    c.update({x: autre[x] for x in ("job", "verdict", "defauts", "details", "coupe_s")})
                if autre["verdict"] != "ok" and not autre.get("coupe_s") and sans_progres.garde(tent):
                    self.noter("meme_refus", plan=k + 1, defauts=autre["defauts"])
                    break
                self.ecrire()

    # --- le chemin « plans » (FILM AUTO v2, 12/10) : un clip par plan, sans maître ---
    def chemin(self) -> str:
        return self.etat.get("chemin") or "maitre"   # un état d'avant le 12/10 est un film du maître

    def plans(self):
        """Chaque plan tourné seul (/video-h3/plan), dans l'ordre, jugé, et rejoué seul selon la cause de ses fautes
        avant que le suivant parte : une suite part donc toujours du clip gardé de son plan d'avant (un rejeu du plan k
        refait la suite k+1, qui n'est tournée qu'après lui). Un film repris garde les clips déjà gardés."""
        plans = self.etat["plans"]
        clips = self.etat.setdefault("clips", [])
        for k in range(len(clips), len(plans)):
            clips.append(self._clip_du_plan(k, clips[k - 1]["job"] if k else None))
            self.ecrire()

    def _corps_plan(self, k: int, precedent: Optional[str], remarques=(), corrections=()) -> dict:
        r = self.etat["reglages"]
        corps = dict(self._commun(), plans=self.etat["plans"], k=k + 1, ou=self.ou(), definition=r["definition"],
                     longueur=r.get("longueur_plan") or LONGUEUR_PLAN, essai=bool(self.etat.get("essai")))
        if precedent:
            corps["precedent"] = precedent
        if remarques:
            corps["remarques"] = list(remarques)
        if corrections:
            corps["corrections"] = list(corrections)
        # 1 bis : la plaque et le lieu d'intérieur du plan k (_fiches_lieux)
        lieux = self.etat.get("lieux") or []
        etiquette = lieux[k] if k < len(lieux) else None
        if (self.etat.get("fiches_lieux") or {}).get(etiquette):
            corps["lieu"] = self.etat["fiches_lieux"][etiquette]
        if (self.etat.get("dedans") or {}).get(etiquette):
            corps["dedans"] = self.etat["dedans"][etiquette]
        return self._avec_lieux(corps)

    def _tourner_plan(self, k: int, precedent: Optional[str], remarques=(), corrections=()) -> dict:
        """POST /video-h3/plan, puis le juge du clip ; ce que le départ garde de fautes graves va au journal."""
        d = self.route("POST", "/video-h3/plan", self._corps_plan(k, precedent, remarques, corrections))
        if d.get("plans_anglais"):   # W4 : des noms restés en français, traduits avant de tourner ; le film les garde
            self.etat["plans"] = d["plans_anglais"]
            self.noter("plans_en_anglais", plan=k + 1, **(d.get("anglais") or {}))
        depart = d.get("depart") or {}
        if depart.get("depart_grave"):   # J5 : aucun dessin sans faute grave, le moins grave est parti
            self.noter("depart_grave", plan=k + 1, job=d["job"], depart=depart)
        if d.get("collisions_fiches"):   # J2 : deux fiches d'objet pour un même nom ; la plus ancienne a servi
            self.noter("fiches_collision", plan=k + 1, collisions=d["collisions_fiches"])
        c = dict(self._juge(d["job"]), job=d["job"])
        c.update(coupe_utile(c, suite=bool(d.get("suite"))))
        if depart:
            c["depart"] = depart
        return c

    def _clip_du_plan(self, k: int, precedent: Optional[str]) -> dict:
        """Le clip du plan k, jugé, rejoué ESSAIS_PLAN fois au plus selon la cause de ses fautes, comme les plans
        dépliés (`_deplies_par_cause`) : « image » → un nouveau départ, qui évite ces fautes (`remarques`) ; « texte » →
        le texte du plan réécrit (`corrections`) ; « video » → une graine neuve seule. Gardé coupé si toutes ses
        fautes tiennent dans son début ; la même raison de refus deux fois de suite arrête ses rejeux (« meme_refus »)."""
        suite = bool(k and self.etat["plans"][k].get("enchainement") == "suite")
        c = dict(self._tourner_plan(k, precedent), essais=1, suite=suite)
        self.noter("clip", plan=k + 1, job=c["job"], verdict=c["verdict"], defauts=c["defauts"],
                   **({"coupe_s": c["coupe_s"]} if c.get("coupe_s") else {}),
                   **({"depart": c["depart"]} if c.get("depart") else {}))
        self._identite_vers_image(k, c["details"])
        remarques, corrections = route_fautes(c["details"])
        tent = self.etat.setdefault("tentatives_plans", [])
        # Revue dsh3-14 : un film arrêté pendant les rejeux de ce plan les a gardés ; repris, le plan repart de zéro
        # et seule cette série d'essais compte pour « meme_refus » (l'historique reste dans l'état).
        debut = len(tent)
        reclasses = []

        def entree():
            # comme `_deplies_par_cause` : sans remarques ni corrections, que le 1er rejeu a toujours en plus (W4)
            return provenance.empreinte({"film": self.etat["id"], "plan": k + 1, "precedent": precedent,
                                         "definition": self.etat["reglages"]["definition"],
                                         "route": sorted(reclasses)})
        tent.append({"objet": "plan %d" % (k + 1), "verdict": c["verdict"], "defauts": list(c["defauts"]),
                     "entree": entree()})
        vues_video = [x for x in c["details"] if x.get("cause") == "video"]
        while c["verdict"] != "ok" and not c.get("coupe_s") and c["essais"] < ESSAIS_PLAN:
            autre = self._tourner_plan(k, precedent, remarques, corrections)
            self._identite_vers_image(k, autre["details"])
            for d in autre["details"]:
                if d.get("cause") == "video" and _personnage_faux(d.get("quoi")) and any(
                        _personnage_faux(x.get("quoi")) for x in vues_video):
                    d["cause"] = "image"
                    self.noter("cause_reclassee", plan=k + 1, quoi=d["quoi"], cause="image")
                    reclasses.append(d["quoi"])
            vues_video = [x for x in autre["details"] if x.get("cause") == "video"]
            plus_r, plus_c = route_fautes(autre["details"])
            remarques += [d for d in plus_r if d not in remarques]
            corrections += [d for d in plus_c if d not in corrections]
            c["essais"] += 1
            tent.append({"objet": "plan %d" % (k + 1), "verdict": autre["verdict"],
                         "defauts": list(autre["defauts"]), "entree": entree()})
            self.noter("clip_rejoue", plan=k + 1, job=autre["job"], verdict=autre["verdict"],
                       defauts=autre["defauts"], causes=sorted({d.get("cause", "") for d in autre["details"]}),
                       **({"coupe_s": autre["coupe_s"]} if autre.get("coupe_s") else {}))
            if _rang(autre) < _rang(c):
                c.update({x: autre.get(x) for x in ("job", "verdict", "defauts", "details", "coupe_s", "depart")})
            if autre["verdict"] != "ok" and not autre.get("coupe_s") and sans_progres.garde(tent[debut:]):
                self.noter("meme_refus", plan=k + 1, defauts=autre["defauts"])
                break
            self.ecrire()
        return c

    def _identite_vers_image(self, k: int, details: list):
        """Une faute de personnage (autre personne, double, en trop, absente) dite « texte » par le juge passe « image »
        quand le plan nomme une fiche de personnage (video_h3.nomme_la_fiche) : le texte ne peut pas mieux dire qui est
        là, la retouche du départ le peut (spec D1 de dsh3-14, 08/10). Sans fiche nommée, « texte » reste."""
        from video_h3 import nomme_la_fiche
        plans = self.etat.get("plans") or []
        plan = plans[k] if k < len(plans) else None
        if not plan or not any(nomme_la_fiche(plan, f.get("nom")) for f in self.etat.get("fiches") or []
                               if isinstance(f, dict) and f.get("genre") not in ("objet", "pose", "decor")):
            return
        for d in details:
            if d.get("cause") == "texte" and _personnage_faux(d.get("quoi")):
                d["cause"] = "image"
                self.noter("cause_identite", plan=k + 1, quoi=d["quoi"], cause="image")

    def _juge(self, jid: str) -> dict:
        """`defauts` : ce que le juge a vu (journal, montage) ; `details` : chaque faute avec son instant et sa
        cause, pour décider de la suite (_route_fautes, coupe_utile)."""
        self.reussi(jid, "Un plan déplié")
        verdict = self.route("POST", "/video-h3/jobs/%s/juger" % jid, {})
        details = [{k: x[k] for k in ("t_s", "fin_s", "pas", "quoi", "cause") if k in x} for x in verdict.get("defauts") or []
                   if isinstance(x, dict)]
        return {"verdict": verdict.get("verdict"), "defauts": [x.get("quoi") for x in details], "details": details}

    def _ecart_raccord(self, avant: str, apres: str):
        code, r = self.appel("POST", "/video-h3/raccord", {"avant": avant, "apres": apres})
        return float(r["ecart"]) if code == 200 and isinstance(r, dict) and "ecart" in r else None

    def _raccords(self):
        """Chaque suite (plan qui repart de la dernière image du précédent) vérifiée avant le montage, la source avant
        la cible (dsh3-14, 08/10, idée Director : transitions) : « raccord » sous RACCORD_SEUIL, « raccord_casse »
        au-dessus. Une jonction cassée reprend le premier essai d'un plan rejoué quand il raccorde, sauf s'il avait
        une faute d'identité (« raccord_origine »). Une mesure impossible est dite, sans arrêter le film."""
        # Limite (dsh3-14, 08/10) : changer le plan k-1 pour réparer la jonction (k-1, k) peut casser (k-2, k-1), déjà
        # vérifiée ; sans effet sur un film de 2 plans, à revoir au-delà.
        clips = self.etat["clips"]
        for k in range(1, len(clips)):
            if not clips[k].get("suite"):
                continue
            a, b = clips[k - 1], clips[k]
            ecart = self._ecart_raccord(a["job"], b["job"])
            if ecart is None:
                self.noter("raccord_non_mesure", plan=k + 1)
                continue
            if ecart <= RACCORD_SEUIL:
                self.noter("raccord", plan=k + 1, ecart=ecart)
                continue
            self.noter("raccord_casse", plan=k + 1, ecart=ecart, avant=a["job"], apres=b["job"])
            choix = []
            for x in (a, b):
                o = x.get("origine")
                choix.append([x] + ([o] if o and o["job"] != x["job"] and not any(
                    _personnage_faux(q) for q in o.get("defauts") or []) else []))
            essais = [(ea, eb) for ea in choix[0] for eb in choix[1] if (ea, eb) != (a, b)]
            mesures = [(e, ea, eb) for ea, eb in essais
                       for e in [self._ecart_raccord(ea["job"], eb["job"])] if e is not None and e <= RACCORD_SEUIL]
            if mesures:
                e, ea, eb = min(mesures, key=lambda t: t[0])
                for x, pris in ((a, ea), (b, eb)):
                    if pris is not x:
                        x.update({y: pris[y] for y in ("job", "verdict", "defauts", "details")}, coupe_s=0.0)
                self.noter("raccord_origine", plan=k + 1, ecart=e, avant=a["job"], apres=b["job"])
        self.ecrire()

    def montage(self):
        # « Le robot perdu », 04/10 : H3 a fait parler Leila dans un plan sans réplique, et ce clip restait
        # le moins fautif. Propriétaire : couper le son seulement des clips où le juge a entendu des paroles.
        from video_h3 import PAROLES_EN_TROP
        muets = [c["job"] for c in self.etat["clips"]
                 if any(PAROLES_EN_TROP.match(str(d or "")) for d in c.get("defauts") or [])]
        if self.etat["reglages"].get("routage") or self.chemin() == "plans":
            self._raccords()
        # un plan dont toutes les fautes tiennent dans son début, gardé coupé (`routage`, coupe_utile)
        coupes = {c["job"]: c["coupe_s"] for c in self.etat["clips"] if c.get("coupe_s")}
        plans = self.etat.get("plans") or []
        lieux = None
        if "lieux" in self.etat:
            # calculés après le découpage (_lieux) ; None = déjà absents, pas de nouvel appel
            lieux = self.etat["lieux"] if len(plans) == len(self.etat["clips"]) else None
        elif len(plans) == len(self.etat["clips"]):   # un état d'avant le 11/10 : comme avant
            liste = "\n".join("%d. %s" % (k + 1, p.get("image_paroles") or "") for k, p in enumerate(plans))
            # Un chat en panne (quota, délai) ne doit pas arrêter le film au montage (relecture du 05/10) :
            # sans lieux, chaque clip garde son son, comme avant le fond continu.
            try:
                lieux = lire_lieux(self.chat(CONSIGNE_LIEUX % liste), len(plans))
            except Exception as exc:   # noqa: BLE001 -- le chat lève HTTPException (429, 502, 503)
                self.noter("lieux_sans_chat", erreur=str(getattr(exc, "detail", exc))[:200])
        film = self.route("POST", "/video-h3/montage", dict({"clips": [c["job"] for c in self.etat["clips"]],
                                                             "scenario": self.etat["titre"]},
                                                            **({"muets": muets} if muets else {}),
                                                            **({"coupes": coupes} if coupes else {}),
                                                            **({"lieux": lieux} if lieux else {})))
        job = self.reussi(film["id"], "Le montage")
        self.etat["film_monte"] = film["id"]
        self.noter("montage", job=film["id"], muets=muets, lieux=lieux, **({"coupes": coupes} if coupes else {}),
                   fond=(job.get("video") or {}).get("fond"))

    def agrandir(self):
        fin = self.route("POST", "/video-h3/finaliser", {"job": self.etat["film_monte"], "echelle": "4k",
                                                         "ou": self.ou()})
        job = self.reussi(fin["id"], "L'agrandissement 4K")
        # Le film 4K est un travail à part, que la finalisation nomme (essai à blanc du 03/10 : la
        # finalisation elle-même n'a pas de fichier, et la musique disait « ce film n'est plus là »).
        film = (job.get("finalisation") or {}).get("film")
        if not film:
            raise Arret("La finalisation a réussi sans nommer son film.")
        self.etat["film_4k"] = film
        self.noter("agrandir", job=fin["id"], film=film)

    def musique(self):
        chanson = self.reussi(self.etat["musique"]["job"], "La musique")
        film = self.route("POST", "/video-h3/musique", {"film": self.etat["film_4k"], "chanson": chanson["id"],
                                                        "volume": 0.35})
        self.reussi(film["id"], "La pose de la musique")
        self.etat["film"] = film["id"]
        self.noter("musique", job=film["id"])

    ETAPES = ("personnages", "decoupage", "musique_lancee", "maitre", "deplier", "montage", "agrandir", "musique")
    ETAPES_SEQUENCES = ("personnages", "sequences", "decoupage", "musique_lancee", "maitre", "deplier", "montage",
                        "agrandir", "musique")
    ETAPES_PLANS = ("personnages", "decoupage", "musique_lancee", "plans", "montage", "agrandir", "musique")

    # Essai (08/10, itération MVP) : le film monté en 480p est le résultat ; ni 4K ni musique (5 min de 4K « maison »
    # pour un film d'essai de 2 clips, et un travail Modal pour la musique).
    SANS_ESSAI = ("musique_lancee", "agrandir", "musique")

    def etapes(self) -> tuple:
        if self.chemin() == "plans":
            etapes = self.ETAPES_PLANS
        else:
            etapes = self.ETAPES_SEQUENCES if self.etat["reglages"].get("sequences", 1) > 1 else self.ETAPES
        return tuple(e for e in etapes if e not in self.SANS_ESSAI) if self.etat.get("essai") else etapes

    def derouler(self):
        """Chaque étape une fois, dans l'ordre ; une étape déjà faite (reprise) est sautée."""
        try:
            if self.etat.get("essai") and not any(j.get("etape") == "agrandir_saute" for j in self.etat["journal"]):
                self.noter("agrandir_saute", raison="essai : ni 4K ni musique, le film monté est le résultat")
            for etape in self.etapes():
                if etape in self.etat["faites"]:
                    continue
                self.verifier_arret()
                getattr(self, etape)()
                self.etat["faites"].append(etape)
                self.ecrire()
            if self.etat.get("essai"):
                self.etat["film"] = self.etat.get("film_monte")
            self.etat["statut"] = "fini"
        except Arret as exc:
            self.etat.update(statut="arrete", erreur=str(exc))
        except Exception as exc:  # noqa: BLE001 -- l'état dit la panne, le fil ne meurt pas muet
            self.etat.update(statut="arrete", erreur="%s : %s" % (type(exc).__name__, str(exc)[:600]))
        self.noter(self.etat["statut"])


def _hors_instant(quoi: str) -> bool:
    """Une faute de tout le clip : paroles en trop, lumière qui dérive, personnage faux ou en double (08/10)."""
    return bool(_paroles_ou_lumiere(quoi) or _personnage_faux(quoi))


def _paroles_ou_lumiere(quoi) -> bool:
    from video_h3 import DERIVE_DE_LUMIERE, PAROLES_EN_TROP
    return bool(DERIVE_DE_LUMIERE.match(str(quoi or "")) or PAROLES_EN_TROP.match(str(quoi or "")))


def _personnage_faux(quoi) -> bool:
    from video_h3 import PERSONNAGE_FAUX
    return bool(PERSONNAGE_FAUX.search(str(quoi or "")))


# Écart de raccord (montage.ecart_de_raccord, 0-255) d'une suite, mesuré le 08/10 sur les 4 jonctions suite des films
# enregistrés : intactes 1,61 et 1,73 (eb1712, plan 1 d'origine et rejoué ; pas ordinaire 1,9-2,3) ; cassées 14,27 et
# 14,51 (« Le robot perdu », plans 7-8 : image de départ du plan 8 retouchée), 14,0 et 17,9 (eb1712 coupé de 0,25 et
# 0,5 s). Seuil entre les deux, PROVISOIRE : deux films seulement.
RACCORD_SEUIL = 8.0


def coupe_utile(jugement: dict, suite: bool = False) -> dict:
    """{"coupe_s": s} : la plus petite coupe du début (video_h3.COUPES) qui retire toutes les fautes du plan ; 0 sinon.
    La coupe va jusqu'à la fin que le juge donne à chaque faute (`fin_s`, sa dernière image), plus un pas : la faute
    peut durer jusqu'à l'image jugée suivante (dsh3-14, 08/10). Sans fin dite, pas de coupe : le juge cite une faute qui
    dure tout le plan une seule fois, à sa première image (film eb1712859bf8 : « jeune femme au lieu du gardien » à
    0 s, coupée 0,5 s et montée). Une faute de tout le clip (paroles, lumière, personnage faux ou en double), sans fin ou
    sans pas n'est pas coupable. Une faute de fin n'est pas traitée : le montage ne coupe que le début. Une suite
    (`suite` : le plan repart de la dernière image du précédent) n'est jamais coupée : la coupe casse le raccord (film
    eb1712, « glitch vers 5 s » : écart 17,9 à la jonction coupée de 0,5 s, 1,6 sans coupe)."""
    from video_h3 import COUPES
    details = jugement.get("details") or []
    if suite or jugement.get("verdict") == "ok" or not details or any(
            "fin_s" not in d or not d.get("pas") or _hors_instant(d.get("quoi")) for d in details):
        return {"coupe_s": 0.0}
    fin = round(max(float(d["fin_s"]) + float(d["pas"]) for d in details), 3)
    return {"coupe_s": next((s for s in COUPES[1:] if s >= fin), 0.0)}


def route_fautes(details: list) -> tuple:
    """(remarques, corrections) : les fautes pour la retouche de l'image de départ (cause « image », ou sans cause
    comme avant le 08/10 ; jamais une lumière qui dérive), et celles pour la réécriture du texte du plan (« texte »).
    Une faute « video » ne va nulle part : le rejeu, avec sa graine neuve, suffit."""
    from video_h3 import DERIVE_DE_LUMIERE
    remarques = [d["quoi"] for d in details if d.get("cause") in (None, "image")
                 and d.get("quoi") and not DERIVE_DE_LUMIERE.match(str(d["quoi"]))]
    corrections = [d["quoi"] for d in details if d.get("cause") == "texte" and d.get("quoi")]
    return remarques, corrections


def _rang(c: dict) -> tuple:
    """Bon d'abord, puis gardé coupé, puis le moins fautif."""
    return (0 if c["verdict"] == "ok" else 1 if c.get("coupe_s") else 2), len(c["defauts"])


# Itération MVP (08/10) : repartir d'une étape d'un film déjà fait (le maître de eb1712 pour régler le routage :
# ni découpage, ni image de départ, ni maître, environ 5 min au lieu de 15).
ETAPES_DEPART = ("decoupage", "maitre", "deplier", "plans", "montage")
# Ce que chaque étape écrit dans l'état ; ce qui suit l'étape de départ est retiré de la copie.
_PRODUITS = {"personnages": ("fiches",), "sequences": ("sequences",), "decoupage": ("plans", "lieux", "dedans", "fiches_lieux"),
             "musique_lancee": ("musique",), "maitre": ("maitres", "maitre", "maitre_choisi", "tentatives_maitre"),
             "deplier": ("clips", "tentatives_deplier"), "plans": ("clips", "tentatives_plans"),
             "montage": ("film_monte",), "agrandir": ("film_4k",), "musique": ("film",)}


def refaire_depuis(etat: dict, etapes: list, depuis: str):
    """Un film repris depuis `depuis` (route /reprendre) : cette étape et les suivantes ne sont plus faites. Dans le
    film des plans, ce qu'elles ont écrit est aussi retiré (revue dsh3-14, 12/10) : Film.plans repart de
    len(clips) et n'aurait rien tourné. Le film du maître garde ses clips (« Le robot perdu », 04/10 : le montage
    refait sur les plans dépliés gardés)."""
    n = list(etapes).index(depuis)
    etat["faites"] = [e for e in etat.get("faites", []) if e in etapes and list(etapes).index(e) < n]
    if etat.get("chemin") == "plans":
        for e in list(etapes)[n:]:
            for cle in _PRODUITS.get(e, ()):
                etat.pop(cle, None)


def _refus_du_decoupage(rendu) -> dict:
    """La redemande et les plans d'un 502 du découpage (app._DecoupageRefuse), pour le journal ; {} s'il n'y en a
    pas (502 de lecture, ou d'avant ce correctif)."""
    if not isinstance(rendu, dict):
        return {}
    return {c: rendu[c] for c in ("redemande", "plans") if rendu.get(c)}


def reprendre_de(source: dict, etape: str, routage=None, ou=None) -> dict:
    """Un nouveau film qui copie l'état de `source` jusqu'avant `etape` (étapes faites, journal, fiches, plans,
    maître…) ; Film.derouler ne joue que ce qui suit, par `faites`. `routage` None garde celui de la source ; `ou`
    None garde celui de la source (maison sans lui), sinon le change (changer_ou)."""
    ordre = Film.ETAPES_PLANS if source.get("chemin") == "plans" else Film.ETAPES_SEQUENCES
    if ou is not None:
        _lire_ou(ou)
    if etape not in ETAPES_DEPART or etape not in ordre:
        raise ValueError("Étape de départ inconnue : %s." % ", ".join(e for e in ETAPES_DEPART if e in ordre))
    avant = [e for e in ordre[:ordre.index(etape)] if e in Film(source, None, None, None).etapes()]
    if not all(e in (source.get("faites") or []) for e in avant):
        raise ValueError("Le film %s n'a pas fait les étapes d'avant « %s »." % (source.get("id"), etape))
    etat = json.loads(json.dumps(source))
    for e in ordre[ordre.index(etape):]:
        for k in _PRODUITS.get(e, ()):
            etat.pop(k, None)
    reglages = dict(etat.get("reglages") or {})
    if routage is not None:
        reglages.pop("routage", None)
        if routage:
            reglages["routage"] = True
    etat.update(id=uuid.uuid4().hex, cree_le=round(time.time()), statut="en cours", etape="", erreur="",
                faites=avant, reglages=reglages, repris_de={"film": source.get("id"), "etape": etape})
    # Chaque ligne copiée dit de quel film elle vient (spec D2, dsh3-14, 08/10) : rien n'est retiré, journal_replie
    # les plie en une ligne. Repris d'un film lui-même repris : la ligne garde son film d'origine (revue du 09/10).
    etat["journal"] = [dict({"herite": source.get("id")}, **e) if isinstance(e, dict) else e
                       for e in etat.get("journal") or []] + [
        {"le": round(time.time()), "etape": "repris", "film": source.get("id"), "depuis": etape,
         "message": "repris de %s à %s" % (source.get("id"), etape)}]
    if ou is not None:
        changer_ou(etat, ou)
    return etat


def journal_replie(journal: list) -> list:
    """Le journal à lire : les lignes copiées d'un même film source (`herite`) en une seule,
    {"replie": True, "herite": id, "etapes": n, "texte": "journal de <id> (n étapes)"} ; la suite telle quelle, à
    partir de la ligne « repris »."""
    lu, plis = [], []
    for e in journal or []:
        source = e.get("herite") if isinstance(e, dict) else None
        if source and plis and lu[-1] is plis[-1] and plis[-1]["herite"] == source:
            plis[-1]["etapes"] += 1
        elif source:
            plis.append({"replie": True, "herite": source, "etapes": 1})
            lu.append(plis[-1])
        else:
            lu.append(e)
    for p in plis:
        p["texte"] = "journal de %s (%d étape%s)" % (p["herite"], p["etapes"], "s" if p["etapes"] > 1 else "")
    return lu


def nouvel_etat(histoire: str, titre: str = "", essai: bool = False, duree_s=0, routage: bool = False,
                chemin: str = "maitre", ou="maison") -> dict:
    """`duree_s` au-delà de 15 s : le film en séquences de 15 s (2 min = 8 séquences, le plus long).
    À l'essai à blanc, deux séquences courtes en 480p. `routage` : chaque faute d'un plan déplié traitée selon
    sa cause, un plan fautif seulement dans son début gardé coupé, une même raison de refus deux fois de suite
    arrête les rejeux (Film.deplier, 08/10). `chemin` « plans » (FILM AUTO v2) : un clip par plan, sans maître ni
    séquences ; la route du Studio le donne par défaut aux films neufs, « maitre » reste le défaut ici (les états et
    les essais d'avant le 12/10)."""
    if chemin not in CHEMINS:
        raise ValueError("Chemin du film inconnu : %s." % " ou ".join(CHEMINS))
    histoire = str(histoire or "").strip()
    if not histoire:
        raise ValueError("Écrivez l'histoire du film.")
    if len(histoire) > HISTOIRE_MAX:
        raise ValueError("Histoire trop longue (%d caractères au plus)." % HISTOIRE_MAX)
    try:
        duree_s = float(duree_s or 0)
    except (TypeError, ValueError):
        raise ValueError("Durée du film illisible (en secondes).") from None
    if duree_s < 0 or duree_s > SEQUENCES_MAX * SEQUENCE_S:
        raise ValueError("Le film dure %d s au plus (%d séquences de %d s)."
                         % (SEQUENCES_MAX * SEQUENCE_S, SEQUENCES_MAX, SEQUENCE_S))
    titre = " ".join(str(titre or "").split())[:80] or re.split(r"[.!?\n]", histoire)[0][:60]
    if chemin == "plans":
        if duree_s > SEQUENCE_S:
            raise ValueError("Le film en séquences de %d s passe par le maître (chemin « maitre »)." % SEQUENCE_S)
        return {"id": uuid.uuid4().hex, "cree_le": round(time.time()), "histoire": histoire, "titre": titre,
                "statut": "en cours", "etape": "", "faites": [], "journal": [], "erreur": "",
                "essai": bool(essai), "chemin": "plans",
                "reglages": dict(REGLAGES_PLANS_ESSAI if essai else REGLAGES_PLANS, ou=_lire_ou(ou))}
    reglages = dict(REGLAGES_ESSAI if essai else REGLAGES)
    sequences = -(-int(duree_s) // SEQUENCE_S) if duree_s > SEQUENCE_S else 1
    if sequences > 1:
        reglages["sequences"] = min(sequences, 2) if essai else sequences
        # Chaque séquence déplie en 15 s ; à l'essai à blanc, le clip court de la grille.
        reglages["longueur_plan"] = REGLAGES_ESSAI["longueur_maitre"] if essai else LONGUEUR_SEQUENCE
        if not essai:
            # Propriétaire, 04/10 : « on fait le maître à la définition maximale pour avoir des images
            # de qualité » — chaque clip part d'une image du maître. Les coupes y tiennent : « Le robot
            # perdu », films 1 et 2, maîtres 768p en mode Première image, 7 coupes franches sur 7.
            reglages["definition_maitre"] = DEFINITION
    if routage:
        reglages["routage"] = True
    return {"id": uuid.uuid4().hex, "cree_le": round(time.time()), "histoire": histoire, "titre": titre,
            "statut": "en cours", "etape": "", "faites": [], "journal": [], "erreur": "",
            "essai": bool(essai), "reglages": dict(reglages, ou=_lire_ou(ou))}


def _lire_ou(ou) -> str:
    ou = str(ou or "maison")
    if ou not in OUS:
        raise ValueError("Où tourner le film : %s." % " ou ".join(OUS))
    return ou


def changer_ou(etat: dict, ou) -> None:
    """Le film tourne désormais `ou` (une reprise peut le changer) ; un changement va au journal (« ou_change »)."""
    vers = _lire_ou(ou)
    reglages = etat.setdefault("reglages", {})
    de = reglages.get("ou") or "maison"
    reglages["ou"] = vers
    if de != vers:
        etat.setdefault("journal", []).append({"le": round(time.time()), "etape": "ou_change", "de": de, "vers": vers})
