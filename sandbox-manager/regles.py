"""Les règles numérotées du Studio vidéo, et leur contrôle plan par plan.

Demande du propriétaire, 30/09/2026, après l'audit des deux films de la nuit : « add a
reviewer that say for each clip that rule n° 1 to xx are followed », puis « the hard
code is to do all the post processing from the user initial prompt in english ».

L'audit (PLAN.md) avait trouvé que le Studio VOYAIT la plupart des défauts (relecteur,
comparaison des visages, juge) sans que rien n'agisse : le tournage partait quand même.
Ici, chaque règle a un numéro, une étape, et un contrôle. Le rapport dit, pour chaque
plan : suivie (True), non suivie (False, avec la raison), sans objet ou illisible (None).

Étapes : « texte » (le code, avant tout), « depart » (l'image de départ, vue par le
modèle qui voit, gratuit), « clip » (le plan tourné : planche et écoute, gratuit).
"""
import json
import re

import montage
import video_h3

REGLES = (
    (0, "texte", "Tout le travail part de l'histoire traduite en anglais ; seules les répliques gardent leur langue."),
    (1, "texte", "Chaque personnage ou objet présent au début du plan est nommé dans le texte du plan."),
    (2, "texte", "Aucune remarque bloquante du relecteur ne reste sur le plan."),
    (3, "texte", "Deux personnages ne partent pas du même endroit du cadre."),
    (4, "texte", "Chaque personnage qui parle a sa fiche, avec un profil voix dans la langue de ses répliques, "
                 "et sa voix part avec le plan."),
    (5, "texte", "Rien n'est créé deux fois : ce qui est déjà à l'image au début du plan (posé au début, ou sur "
                 "la dernière image du plan d'avant pour une suite) n'y entre pas, n'y apparaît pas et repart "
                 "de là où il était."),
    (6, "depart", "Chaque personnage et chaque objet présent au début apparaît une fois, et une seule, "
                  "sur l'image de départ."),
    (7, "depart", "Sur l'image de départ, le visage de chaque personnage ressemble à sa fiche."),
    (8, "depart", "Ni texte, ni bulle, ni légende ajoutés sur l'image de départ."),
    (9, "clip", "Chaque réplique est entendue comme elle est écrite, et rien d'autre n'est dit."),
    (10, "clip", "Aucun personnage ni objet n'apparaît en double dans le plan tourné."),
    (11, "clip", "Les personnages restent ceux de leurs fiches pendant tout le plan."),
    (12, "clip", "La fin du plan montre ce que le tableau des éléments annonce en « fin »."),
    # 01/10, propriétaire : « simply say the start and the end pose and leave H3 free to execute ».
    (13, "texte", "Un personnage qui change de place : le texte dit d'où il part et où il s'arrête, jamais le "
                  "trajet (côté par où il entre, passage devant, derrière ou à côté de quelqu'un, traversée "
                  "du cadre) ; le modèle vidéo choisit le chemin."),
    # 01/10, propriétaire : « tyler parle et leila ne se retourne pas vers lui […] on généralise comment ? »
    (14, "texte", "Quand un personnage parle à un autre qui est dans le plan, le texte dit ce que fait celui "
                  "qui écoute juste après la réplique (il regarde, se tourne, répond), ou qu'il ne réagit pas."),
    # 02/10, film 4, plan 2 : une suite partie d'un gros plan a sauté en plan moyen au bout de 0,8 s.
    (15, "clip", "Aucune coupe franche dans le plan tourné : le cadre bouge, il ne saute pas."),
    # 02/10, film 4, plan 5 : la coupe donnait la photo à la main gauche de Leila, le texte à la droite.
    (16, "depart", "Sur l'image de départ, chaque main tient ce que le tableau des éléments lui donne."),
    # 03/10, film 4 : la fontaine changeait de jets, de vasques et de statue d'un plan à l'autre.
    (17, "clip", "Le décor du plan est celui de la fiche du décor : chaque élément fixe visible garde sa forme, "
                 "son nombre de parties et sa place."),
    # 04/10, film 5, plan 2 : « Wide shot. … Medium shot. Leila crouches… » dans un seul plan ; H3 y coupe
    # sans [Shot N] (guide de MiniMax, base, 4.2 : une coupe est un [Shot N] à son heure ; un simple
    # changement de distance passe par un mouvement de caméra). Propriétaire : « conform to h3 syntax ».
    (18, "texte", "Un plan n'a qu'un cadrage : un autre cadrage (plan large, moyen, gros plan…) est un autre "
                  "plan."),
)
NUMEROS = {etape: [n for n, e, _ in REGLES if e == etape] for etape in ("texte", "depart", "clip")}
# Les règles qui arrêtent le tournage (avant tout sou) : texte et image de départ.
AVANT_TOURNAGE = NUMEROS["texte"] + NUMEROS["depart"]

# « the », « le », « l' »… : un nom se retrouve dans le texte sans son article.
_ARTICLES = {"the", "a", "an", "le", "la", "les", "l", "un", "une", "des", "du", "de",
             # Le compte que la consigne du découpage fait écrire (« the only ball ») : le
             # 30/09, « the only bulletin board » était dit absent d'un texte qui le nommait.
             "only", "single", "seul", "seule"}
_PROFONDEURS = (("foreground", "foreground"), ("background", "background"), ("midground", "middle"),
                ("middle ground", "middle"), ("middle distance", "middle"))
_COTES = (("left", "left"), ("right", "right"), ("centre", "centre"), ("center", "centre"), ("middle", "centre"))


def resultat(ok, pourquoi: str = "") -> dict:
    return {"ok": ok, "pourquoi": " ".join(str(pourquoi or "").split())[:300]}


def present_au_debut(e: dict) -> bool:
    debut = video_h3._norme_replique(e.get("debut", ""))
    if debut in {video_h3._norme_replique(x) for x in video_h3._SANS_DEPART}:
        return False
    return not video_h3.hors_champ(debut)


def mots_du_nom(nom: str) -> list:
    return [m for m in video_h3._mots(nom) if m not in _ARTICLES]


def nomme_dans(nom: str, texte: str) -> bool:
    """Tous les mots du nom (sans article) sont dans le texte, au singulier ou au pluriel
    (03/10 : « glass butterflies » contre « a glass butterfly »)."""
    mots, dans = mots_du_nom(nom), set(video_h3._mots(texte))
    return bool(mots) and all(video_h3.formes_du_mot(m) & dans for m in mots)


# Ce qui dit une direction sans dire une place : « facing right », « left hand »…
# Revue du 30/09 : « foreground, centre, facing right » était lu (foreground, right).
_PAS_UNE_PLACE = re.compile(
    r"\b(?:facing|looking|turned|turning|pointing|leaning|glancing|gazing|seen from the|profile facing)"
    r"(?: to| towards| toward)?(?: the)? (?:left|right|centre|center|camera|forward|away)\b"
    r"|\b(?:left|right) (?:hand|hands|arm|arms|foot|feet|leg|legs|shoulder|shoulders|side of \w+ body|eye|ear)\b")


def position(debut: str):
    """(profondeur, côté) lus au début d'un élément ; None s'il en manque un. Le premier
    mot de place l'emporte (la place est écrite en tête : « foreground, left, … »)."""
    t = _PAS_UNE_PLACE.sub(" ", " ".join(video_h3._mots(debut)))
    trouve = lambda paires, texte: min(((m.start(), v) for k, v in paires
                                        for m in re.finditer(r"\b%s\b" % k, texte)), default=(0, None))[1]
    profondeur = trouve(_PROFONDEURS, t)
    # Le côté se lit après la profondeur : « middle ground » n'est pas un côté.
    cote = trouve(_COTES, re.sub(r"\bmiddle (ground|distance)\b", " ", t))
    return (profondeur, cote) if profondeur and cote else None


def en_francais(plan: dict, noms=()) -> list:
    """Les cases du plan où il reste du français hors des répliques (règle 0). `noms` : les noms des fiches du film,
    gardés tels quels (J4, film 09cbb68b, 11/10 : « le vieux gardien de phare » dans la case « the lantern »)."""
    cases = [("le texte", plan.get("image_paroles", "")), ("l'ambiance", plan.get("ambiance", ""))]
    for e in plan.get("elements") or []:
        cases.append(("« %s »" % e.get("nom", ""), " ".join(str(e.get(k, "")) for k in video_h3.TABLEAU_CHAMPS)))
    return [ou for ou, t in cases if video_h3.reste_du_francais(t, noms)]


def _cle(nom: str) -> str:
    return " ".join(mots_du_nom(nom))


def _hors_champ(etat: str) -> bool:
    return not present_au_debut({"debut": etat})


# --- Règle 4 : qui parle, et avec quelle voix ---------------------------------------

# Un verbe de parole juste après un nom sans fiche : « Tom says », « Tom asks ».
_PAROLE = re.compile(r"^\W*(?:\w+\W+){0,3}?(?:says?|said|asks?|asked|shouts?|shouted|answers?|answered|replies|"
                     r"replied|calls?|called|whispers?|whispered|cries|cried|exclaims?|exclaimed|responds?|"
                     r"responded|adds?|added|tells?|told|murmurs?|yells?|yelled|dit|demande|répond|crie)\b", re.I)


def qui_parle(texte: str, personnes: list, autres=()) -> list:
    """[(réplique, rang dans `personnes` ou None, nom sans fiche ou None)].

    `personnes` : les noms des fiches de PERSONNES, seuls locuteurs possibles, comme
    dans attribuer_repliques, qui fait le texte envoyé : le premier d'entre eux nommé
    dans la phrase de la réplique, sinon le dernier nommé avant. `autres` : les noms du
    tableau sans fiche de personne ; un de ceux-là suivi d'un verbe de parole dans la
    phrase (« Tom says ») est un locuteur sans fiche, donc une faute. Revue du 30/09 :
    les fiches et le tableau comptés ensemble faisaient dire « Leila n'a pas de fiche »
    à une réplique que Leila dit bien, et un objet nommé en tête de phrase parlait."""
    texte = str(texte or "")
    vues = list(video_h3._PAROLES.finditer(texte))
    dedans = [(m.start(), m.end()) for m in vues]

    def places(noms):
        return sorted((m.start(), m.end(), k) for k, nom in enumerate(noms) if str(nom).strip()
                      for m in re.finditer(video_h3._motif_nom(nom), texte, re.I)
                      if not any(a <= m.start() < b for a, b in dedans))
    les_personnes, les_autres = places(personnes), places(autres)
    sortie, fin_precedente = [], 0
    for m in vues:
        avant = texte[fin_precedente:m.start()]
        debut_phrase = fin_precedente + max(avant.rfind(c) for c in ".!?;\n") + 1
        dans_la_phrase = [k for a, _, k in les_personnes if debut_phrase <= a < m.start()]
        plus_tot = [k for a, _, k in les_personnes if a < debut_phrase]
        sans_fiche = [autres[k] for a, b, k in les_autres
                      if debut_phrase <= a < m.start() and _PAROLE.search(texte[b:m.start()])]
        replique = next(g for g in m.groups() if g).strip()
        if dans_la_phrase:
            sortie.append((replique, dans_la_phrase[0], None))
        elif sans_fiche:
            sortie.append((replique, None, sans_fiche[0]))
        else:
            sortie.append((replique, plus_tot[-1] if plus_tot else None, None))
        fin_precedente = m.end()
    return sortie


def regle_voix(plan: dict, fiches: list, langues: dict, langue: str, envoyees=None) -> dict:
    """Règle 4. `fiches` : les fiches du scénario (dicts du Studio : id, nom, genre, voix) ;
    `langues` : {fiche : langue de ses répliques} ; `langue` : celle par défaut ;
    `envoyees` : les fiches dont la voix part VRAIMENT avec ce plan (mode et place
    comptés par l'appelant ; None : toutes, un plan « suite » n'en emporte aucune).
    Décision du propriétaire, 30/09 : « all speaker is created with a profile before
    hand including its voice in the appropriate language : to be hard coded in studio »."""
    texte = plan.get("image_paroles", "") + " " + plan.get("ambiance", "")
    parlants = [f for f in fiches if f.get("genre", "personne") == "personne"]
    connus = {_cle(f["nom"]) for f in fiches}
    autres = [e["nom"] for e in plan.get("elements") or [] if _cle(e["nom"]) not in connus]
    dites = qui_parle(texte, [f["nom"] for f in parlants], autres)
    if not dites:
        return resultat(None, "Pas de réplique dans ce plan.")
    if envoyees is None:
        envoyees = {f["id"] for f in fiches}
    fautes, locuteurs, paires = [], [], []
    for replique, k, sans_fiche in dites:
        court = "« %s »" % (replique[:40] + ("…" if len(replique) > 40 else ""))
        if sans_fiche:
            fautes.append(court + " : %s n'a pas de fiche de personne" % sans_fiche)
            continue
        if k is None:
            fautes.append(court + " : aucun personnage de fiche n'est nommé pour la dire")
            continue
        f = parlants[k]
        voulue, _ = video_h3.langue_de_replique(replique, (langues or {}).get(f["id"]) or langue)
        voix = f.get("voix") or {}
        # La voix d'origine, et les mêmes clonées dans d'autres langues (30/09).
        en = [voix.get("langue")] + list(f.get("voix_langues") or {}) if voix else []
        if not voix:
            fautes.append(court + " : la fiche de %s n'a pas de voix" % f["nom"])
        elif not voix.get("langue"):
            fautes.append(court + " : la langue de la voix de %s n'est pas notée (reposez la voix)" % f["nom"])
        elif voulue not in en:
            fautes.append(court + " : %s parle %s, sa voix est en %s (créez-la en %s depuis sa fiche)" % (
                f["nom"], video_h3.LANGUES_PAROLES.get(voulue, voulue),
                " et en ".join(video_h3.LANGUES_PAROLES.get(l, l) for l in en),
                video_h3.LANGUES_PAROLES.get(voulue, voulue)))
        elif f["id"] not in envoyees:
            fautes.append(court + " : la voix de %s ne part pas avec ce plan%s" % (
                f["nom"], " (plan « suite » parti de la dernière image seule)"
                if plan.get("enchainement") == "suite" else ""))
        if f["id"] not in locuteurs:
            locuteurs.append(f["id"])
        if (f["id"], voulue) not in paires:
            paires.append((f["id"], voulue))
    # Audit du 30/09 : « Ils volent ! » dit par un Marc inventé, d'un timbre inconnu, dans
    # une suite partie sans fiche. Depuis, une suite garde ses fiches quand elles tiennent
    # avec la dernière image ; l'appelant dit lesquelles partent (`envoyees`).
    if len(locuteurs) > video_h3.VOIX_PAR_PLAN:
        fautes.append("%d personnages parlent, %d voix au plus partent avec un plan" % (
            len(locuteurs), video_h3.VOIX_PAR_PLAN))
    elif len(paires) > video_h3.VOIX_PAR_PLAN:
        fautes.append("%d voix (une par personnage et par langue), %d au plus partent avec un plan" % (
            len(paires), video_h3.VOIX_PAR_PLAN))
    return resultat(not fautes, " ; ".join(fautes) + ("." if fautes else ""))


# --- Règle 5 : rien n'est créé deux fois --------------------------------------------

# Ce qui fait ENTRER un élément dans le cadre : dit d'un élément déjà là, le modèle
# le dessine une seconde fois (librairie, 30/09 : Léa « enters » alors que la
# première image la montrait déjà ; deux Léa sur l'image de départ). La revue du 30/09
# a trouvé « walks into the room », « comes back », « reappears », « runs in », « is
# back », et le sujet dit par un pronom (« She enters »).
# « back » seul ne compte qu'après come : « walks back to the centre » est un déplacement
# dans le cadre (film parc2, 30/09 : faux « Marc est déjà à l'image et le plan le fait entrer »).
_ENTREE = re.compile(
    r"\b(?:enters?|entering|entered|re-?enters?|(?:walks?|walking|walked|runs?|running|ran|rushes|rushing|"
    r"rushed|hurries|hurrying|hurried|steps?|stepping|stepped|comes?|coming|came|bursts?|slips?|strolls?|"
    r"wanders?|marches|marching|dashes|dashing|skips?|skipping|jogs?|jogging) (?:back )?(?:in|into)\b|"
    r"(?:comes?|coming|came) back\b|"
    r"(?:re)?appears?|(?:re)?appearing|(?:re)?appeared|returns?|returning|returned|is back|are back|"
    r"comes? into (?:view|frame|the frame|shot)|into (?:view|frame|the frame|shot)|pops? up|popping up|"
    r"emerges?|emerging|emerged|arrives? (?:in|into) (?:the )?(?:frame|shot|view|scene|room|shop|park))",
    re.I)
_PRONOMS = re.compile(r"\b(he|she|they|it|his|her|him|their)\b", re.I)


def _phrases(texte: str) -> list:
    """Les phrases du texte, répliques retirées (un mot d'une réplique n'est pas une action)."""
    return [p for p in re.split(r"[.;!?\n]", video_h3._PAROLES.sub(" ", str(texte or ""))) if p.strip()]


SANS_NOM = "?"   # une entrée dont le sujet n'est dit que par un pronom, sans nom avant


def entrants(texte: str, noms: list) -> set:
    """Les noms (de `noms`) que le texte fait entrer : le nom qui précède le verbe
    d'entrée dans sa phrase ; sans nom, un pronom renvoie au dernier nommé avant ; sans
    nom avant du tout, SANS_NOM (« She enters » : qui ?)."""
    sortie, dernier = set(), None
    for phrase in _phrases(texte):
        cites = sorted((m.start(), nom) for nom in noms if str(nom).strip()
                       for m in re.finditer(video_h3._motif_nom(nom), phrase, re.I))
        # Les mots d'un nom sans accent ni article : « the red ball » cité « the ball » ne compte pas.
        if not cites:
            cites = [(0, nom) for nom in noms if nomme_dans(nom, phrase)]
        for m in _ENTREE.finditer(phrase):
            avant = [nom for a, nom in cites if a < m.start()]
            if avant:
                sortie.add(avant[-1])
            elif _PRONOMS.search(phrase[:m.start()]):
                sortie.add(dernier or SANS_NOM)
        if cites:
            dernier = cites[-1][1]
    return sortie


def _entre(nom: str, texte: str) -> bool:
    return nom in entrants(texte, [nom])


_AUTRE_SUJET = re.compile(r"(?:a|an|the|another|some|one|each|every)\b", re.I)


def mouvement_fait_entrer(nom: str, mouvement: str) -> bool:
    """Le mouvement de l'élément `nom` le fait entrer. Sujet sous-entendu : l'élément lui-même,
    sauf si la proposition en nomme un autre avant le verbe. 03/10, « Le jardin de verre » :
    « a breeze enters through the open window » (mouvement des arbres de cristal) et « a single
    glass butterfly comes back » (mouvement de Mila) refusaient le tournage."""
    for proposition in re.split(r"[,;]|\bthen\b", str(mouvement or "")):
        m = _ENTREE.search(proposition)
        if not m:
            continue
        avant = proposition[:m.start()].strip()
        if avant and not nomme_dans(nom, avant) and not _PRONOMS.fullmatch(avant) \
                and _AUTRE_SUJET.match(avant):
            continue   # « a breeze enters » : un autre entre, pas l'élément
        return True
    return False


def _meme_mouvement(a: str, b: str, nom: str = "") -> bool:
    """Deux mouvements qui disent la même action (mots pleins en commun, 70 % au moins). Les mots d'arrêt et de
    posture ne comptent pas (spec F, dsh3-14, 09/10 : film 7358, « walks to the spiral staircase and stops
    standing » puis « climbs the spiral staircase and stops standing at the top » se lisaient comme une redite),
    ni le nom de l'élément ni son orientation (film 4cf19f25 : « Oscar walks to… facing right » puis « Oscar
    climbs… facing right »)."""
    vides = {"none", "the", "a", "an", "and", "then", "his", "her", "their", "its", "with", "to", "of",
             "on", "in", "at", "by", "from", "into", "onto", "up", "down", "it", "him", "them",
             "stops", "stop", "standing", "stands", "still", "remains", "pauses", "waits",
             "facing", "left", "right"} | set(video_h3._mots(nom))
    ma = {m for m in video_h3._mots(a) if m not in vides and len(m) > 2}
    mb = {m for m in video_h3._mots(b) if m not in vides and len(m) > 2}
    if not ma or not mb:
        return False
    # deux verbes de tête différents, deux actions (revue du 09/10 : « walks to the old spiral staircase » puis
    # « climbs the old spiral staircase » passaient à 0,75 par un adjectif commun)
    va, vb = _verbe(a, nom), _verbe(b, nom)
    if va and vb and va != vb:
        return False
    # « falls down » deux fois : un seul mot plein, mais le même.
    return ma == mb or (len(ma) >= 2 and len(mb) >= 2 and len(ma & mb) / min(len(ma), len(mb)) >= 0.7)


_AVANT_VERBE = {"the", "a", "an", "his", "her", "their", "its", "right", "left", "hand", "hands", "then", "slowly",
                "gently", "quickly", "softly", "still", "both", "fingers", "is", "are", "being", "gets"}


def _verbe(mouvement: str, nom: str = "") -> str:
    """Le verbe de tête d'un mouvement, sans l'élément ni sa main (« Oscar climbs… », « his right hand lifts… »,
    « is lifted… ») et sans sa terminaison (climbs, climbed, climbing : climb) ; "" s'il n'y en a pas."""
    du_nom = set(video_h3._mots(nom))
    for m in video_h3._mots(mouvement):
        if m in du_nom or m in _AVANT_VERBE or m == "s":
            continue
        return re.sub(r"(?:ing|ed|es|s)$", "", m) if len(m) > 4 else m
    return ""


# Un objet porté (revue du 09/10, mouvements réels : « moves up with his hand », « moves with a character »,
# « is lifted … by Leila's right hand », « lowered by Leila's right hand », « stays in his hand ») suit qui le
# porte : il ne refait rien. Les mouvements d'une personne (« lifts the flashlight … with her right hand ») restent.
_PORTE = re.compile(r"^\s*(?:moves?|goes|rises|travels)\b(?:\s+\w+){0,3}?\s+with\b"
                    r"|\b(?:stays?|remains?|rests?|is\s+held|held|kept)\s+(?:still\s+)?in\s+"
                    r"(?:\w+'s|his|her|their|its)\s+(?:\w+\s+)?hands?\b"
                    r"|\b(?:carried|lifted|lowered|raised|held|moved|brought|tilted)\b[^.;]*?\bby\s+"
                    r"(?:\w+'s|his|her|their)\s+(?:\w+\s+)?hands?\b|\bcarried\b", re.I)


def mouvements_refaits(plans: list) -> list:
    """[(numéro du plan, nom, mouvement)] : dans une suite, un élément nommé qui refait le mouvement du plan d'avant
    (même comparaison que la règle 5 ; spec F, dsh3-14, 09/10, film eb1712 : la montée du plan 1 redite mot pour
    mot au plan 2). Seulement les suites : après une coupe, un geste repris ailleurs n'est pas un rejeu. Un objet
    porté (« moves with <quelqu'un> ») ne compte pas."""
    fautes = []
    for k in range(2, len(plans) + 1):
        if plans[k - 1].get("enchainement") != "suite":
            continue
        avant = {_cle(e["nom"]): e for e in plans[k - 2].get("elements") or [] if isinstance(e, dict) and e.get("nom")}
        for e in plans[k - 1].get("elements") or []:
            if not isinstance(e, dict) or not e.get("nom"):
                continue
            p, ici = avant.get(_cle(e["nom"])), str(e.get("mouvement") or "")
            if p and not _PORTE.search(ici) and _meme_mouvement(p.get("mouvement", ""), ici, e["nom"]):
                fautes.append((k, e["nom"], ici))
    return fautes


def raison_mouvements_refaits(fautes: list, anglais: bool = False) -> str:
    if anglais:
        return " ".join("In shot %d, \"%s\" does again the movement of shot %d (\"%s\"): each shot moves the story "
                        "on, and a character never does again the movement of the previous shot."
                        % (k, n, k - 1, m[:80]) for k, n, m in fautes)
    return "Le découpage fait refaire un mouvement (%s) : réessayez." % "; ".join(
        "plan %d : %s refait le mouvement du plan %d" % (k, n, k - 1) for k, n, _ in fautes)


# G4 (dsh3-14, 10/10, film c2cff) : « climbs spiral staircase and stops in the middle ground in the center », départ
# déjà haut dans l'escalier : H3 l'a fait descendre pour rejoindre le sol. Une montée ou une descente sur un appui
# (escalier, marches, échelle, pente) écrit sa hauteur de début et de fin, dans le sens du mouvement.
_MONTE = re.compile(r"\b(?:climb(?:s|ed|ing)?|ascend(?:s|ed|ing)?|(?:go(?:es)?|going|went|walks?|walking|runs?|"
                    r"running|steps?|stepping|heads?|heading|hurries|makes (?:his|her|their|its) way) up)\b", re.I)
_DESCEND = re.compile(r"\b(?:descend(?:s|ed|ing)?|(?:go(?:es)?|going|went|comes?|coming|came|walks?|walking|runs?|"
                      r"running|steps?|stepping|heads?|heading|hurries|makes (?:his|her|their|its) way) down)\b", re.I)
_APPUI = re.compile(r"\b(?:stairs?|staircase|stairway|steps|ladder|slope|hillside|ramp)\b", re.I)
_EN_HAUT = re.compile(r"\b(?:at|on|near|reach(?:es|ing)?) the (?:very )?top\b|\bon(?:to)? the (?:upper |top )?landing\b"
                      r"|\btop step\b|\bupper (?:steps|floor|landing)\b|\bat the summit\b", re.I)
_EN_BAS = re.compile(r"\bat the (?:foot|bottom|base)\b|\bon the ground(?: floor)?\b|\b(?:bottom|lowest) step\b"
                     r"|\bon the floor\b", re.I)
_AU_SOL = re.compile(r"\bin the cent(?:er|re)\b|\bmiddle ground\b", re.I)


def _hauteur(texte) -> str:
    t = str(texte or "")
    return "haut" if _EN_HAUT.search(t) else "bas" if _EN_BAS.search(t) else ""


def hauteurs_a_revoir(plans: list) -> list:
    """[(numéro du plan, nom, sens, faute, début, fin)] : un élément qui monte ou descend un appui (son
    mouvement) sans écrire sa hauteur de début et de fin dans le sens du mouvement. Fin lue dans `fin`, sinon dans
    le mouvement après son verbe (« climbs … and stops standing at the top ») ; une fin « in the center / middle
    ground » sans hauteur est le sol. faute « contraire » = une hauteur écrite à contre-sens (bloquante) ;
    « absente » = une hauteur non écrite (dite au journal, jamais bloquante)."""
    fautes = []
    for k, p in enumerate(plans, 1):
        for e in p.get("elements") or []:
            if not isinstance(e, dict) or not e.get("nom"):
                continue
            mvt = str(e.get("mouvement") or "")
            monte, descend = _MONTE.search(mvt), _DESCEND.search(mvt)
            # les deux dans un plan (monte puis redescend) : pas de sens principal à juger
            if bool(monte) == bool(descend) or not _APPUI.search(mvt):
                continue
            verbe, sens = (monte, "monte") if monte else (descend, "descend")
            debut = _hauteur(e.get("debut"))
            fin = (_hauteur(e.get("fin")) or _hauteur(mvt[verbe.end():])
                   or ("bas" if _AU_SOL.search(str(e.get("fin") or "")) else ""))
            depart, arrivee = ("bas", "haut") if sens == "monte" else ("haut", "bas")
            if (debut and debut != depart) or (fin and fin != arrivee):
                fautes.append((k, e["nom"], sens, "contraire", debut, fin))
            elif not debut or not fin:
                fautes.append((k, e["nom"], sens, "absente", debut, fin))
    return fautes


def raison_hauteurs(fautes: list, anglais: bool = False) -> str:
    if anglais:
        return " ".join(
            ("In shot %d, \"%s\" %s but its %s: a climb starts at the foot of the stairs (its debut) and ends at the "
             "top of them or on the landing (its fin), a descent the reverse; an end only \"in the center\" or \"in "
             "the middle ground\" is the floor."
             % (k, n, "climbs" if s == "monte" else "goes down",
                "end is lower than its start" if s == "monte" else "end is higher than its start")
             if f == "contraire" else
             "In shot %d, \"%s\" %s without saying at what height it starts and ends: write \"at the foot of …\" or "
             "\"at the top of …\" / \"on the landing\" in its debut and its fin."
             % (k, n, "climbs" if s == "monte" else "goes down")) for k, n, s, f, _d, _f in fautes)
    return "Le découpage fait monter ou descendre à contre-sens (%s) : réessayez." % "; ".join(
        "plan %d : %s %s, début %s, fin %s" % (k, n, s, d or "?", fi or "?") for k, n, s, _f, d, fi in fautes)


# SENS (dsh3-5f, 13/10, film 21768bbb, plan 1 de 29a18653) : « Large lamp : at the summit in the background » dans
# l'image de départ d'un plan où le gardien monte, et rien ne disait « en bas ». Qwen a dessiné la chambre de la
# lanterne, au sommet (vitrage, mer à hauteur d'œil, trémie de l'escalier qui descend) : 3 clips sur 3, il descend
# ou reste au sol. Dans un plan où un élément monte, ce qui est au sommet n'est pas visible au début (« off-frame »)
# et le début de celui qui monte dit le niveau bas en clair ; l'inverse pour une descente.
_SOMMET = re.compile(r"\b(?:at|on|near) the (?:very )?(?:top|summit)\b|\btop of the (?:tower|lighthouse|stairs|"
                     r"staircase|steps|ladder)\b|\bupper (?:floor|level|landing)\b|\blantern room\b", re.I)
_FOND = re.compile(r"\b(?:at|on) the (?:foot|bottom|base) of the (?:tower|lighthouse|stairs|staircase|steps|ladder)\b"
                   r"|\bon the ground floor\b|\bat ground level\b", re.I)
# Le niveau bas d'une montée : celui de G4, plus une des premières marches (« on the 3rd step », départ d'une suite).
_NIVEAU_BAS = re.compile(_EN_BAS.pattern + r"|\bground (?:floor|level)\b|\bbottom of the\b"
                         r"|\b(?:1st|2nd|3rd|first|second|third|lower|lowest) steps?\b", re.I)
_NIVEAU_HAUT = re.compile(_EN_HAUT.pattern + r"|\btop of the\b|\bupper (?:floor|level)\b", re.I)


def _sens(e: dict) -> str:
    """« monte », « descend » ou "" : le sens de G4 (verbe et appui dans le mouvement), sinon une fin plus haute
    (ou plus basse) que le début."""
    mvt = str(e.get("mouvement") or "")
    monte, descend = _MONTE.search(mvt), _DESCEND.search(mvt)
    if bool(monte) != bool(descend) and _APPUI.search(mvt):
        return "monte" if monte else "descend"
    hauteurs = (_hauteur(e.get("debut")), _hauteur(e.get("fin")))
    return {("bas", "haut"): "monte", ("haut", "bas"): "descend"}.get(hauteurs, "")


def niveaux_de_depart(plans: list) -> list:
    """[(numéro du plan, nom, sens, faute, qui monte ou descend / son appui)] dans un plan où des éléments montent (ou
    descendent), tous dans le même sens : faute « visible » = un autre élément placé au sommet (au fond pour une
    descente) dès le début, au lieu de « off-frame » ; faute « niveau » = dans une coupe, le début de celui qui monte
    ne dit pas le niveau bas (le haut pour une descente). Un élément hors champ au début n'est pas lu."""
    fautes = []
    for k, p in enumerate(plans, 1):
        elements = [e for e in p.get("elements") or [] if isinstance(e, dict) and e.get("nom")]
        bougent = [(e, _sens(e)) for e in elements]
        bougent = [(e, s) for e, s in bougent if s]
        if not bougent or len({s for _, s in bougent}) > 1:
            continue
        sens = bougent[0][1]
        loin, niveau = (_SOMMET, _NIVEAU_BAS) if sens == "monte" else (_FOND, _NIVEAU_HAUT)
        qui = bougent[0][0]["nom"]
        # une suite ne replace personne (skill h3-syntaxe) : son départ est la dernière image du plan d'avant
        for e, _ in ([] if p.get("enchainement") == "suite" else bougent):
            debut = str(e.get("debut") or "")
            # un objet porté suit qui le porte : son début dit sa prise, pas un niveau
            if debut and not video_h3.hors_champ(debut) and not _PORTE.search(str(e.get("mouvement") or "")) \
                    and not _PORTE.search(debut) and not niveau.search(debut):
                appui = _APPUI.search(str(e.get("mouvement") or ""))
                fautes.append((k, e["nom"], sens, "niveau", appui.group(0).lower() if appui else "stairs"))
        for e in elements:
            debut = str(e.get("debut") or "")
            # l'appui lui-même (« spiral staircase … rising to the upper landing », film f077d8e6) va du bas au haut
            if any(e is b for b, _ in bougent) or not debut or video_h3.hors_champ(debut) or _APPUI.search(e["nom"]):
                continue
            if loin.search(debut):
                fautes.append((k, e["nom"], sens, "visible", qui))
    return fautes


def phrase_de_niveau(plan: dict) -> str:
    """La phrase du niveau pour l'image de départ (SENS, (3)) d'un plan où un élément présent au début monte (ou
    descend) un appui : l'appui s'élève au-dessus de lui, son sommet hors de l'image ; dit « at the bottom » si son
    début ne dit pas déjà un niveau et que le plan n'est pas une suite. "" sinon."""
    elements = [e for e in plan.get("elements") or [] if isinstance(e, dict) and e.get("nom")]
    sens = {_sens(e) for e in elements} - {""}
    if len(sens) != 1:
        return ""
    monte = sens == {"monte"}
    for e in elements:
        mvt, debut = str(e.get("mouvement") or ""), str(e.get("debut") or "")
        appui = _APPUI.search(mvt)
        if _sens(e) and appui and debut and not video_h3.hors_champ(debut):
            a, n = appui.group(0).lower(), e["nom"]
            # une suite part de l'image d'avant : on n'y redit pas le niveau, on dit seulement où va l'appui
            if plan.get("enchainement") == "suite" or (_NIVEAU_BAS if monte else _NIVEAU_HAUT).search(debut):
                return ("The %s rises above %s; its top is out of view." if monte else
                        "The %s goes down below %s; its bottom is out of view.") % (a, n)
            return ("%s is at the bottom, on the ground level; the %s rises above, its top out of view." if monte else
                    "%s is at the top, on the upper landing; the %s goes down below, its bottom out of view.") % (n, a)
    return ""


def raison_niveaux_de_depart(fautes: list) -> str:
    phrases = []
    for k, n, s, f, qui in fautes:
        haut, bas = ("top", "bottom") if s == "monte" else ("bottom", "top")
        verbe = "climbs" if s == "monte" else "goes down"
        if f == "visible":
            phrases.append(
                "In shot %d, \"%s\" %s, so the %s is not in view when the shot starts: \"%s\", placed at the %s, has "
                "\"debut\": \"off-frame\" (the start image shows the %s level only)." % (k, qui, verbe, haut, n, haut, bas))
        else:
            exemple = ("at the bottom of the tower, on the ground floor, the %s rising above" if s == "monte" else
                       "at the top of the tower, on the upper landing, the %s going down below") % qui
            phrases.append("In shot %d, \"%s\" %s: its \"debut\" first says plainly at what level it starts, at the %s "
                           "(for example \"%s\")." % (k, n, verbe, bas, exemple))
    return " ".join(phrases)


# W2 / W6 (dsh3-14, 12/10, film 8348c1b1, chemin « plans ») : le plan 2, une « coupe » en plan moyen après un plan
# moyen, au même lieu (« at night under a starry sky »), re-plaçait le gardien (« at the foot … facing left ») ; son
# départ redessiné vers cette pose a fait un petit saut de cadre. Une coupe franche change de deux tailles au moins
# (dans cet ordre), d'angle, ou de lieu ; sinon l'action qui continue est une « suite ».
TAILLES_DE_PLAN = (("extreme close-up",), ("close-up",), ("medium close-up",), ("medium shot",),
                   ("medium long shot", "full shot"), ("long shot", "wide shot"), ("extreme wide shot",))
_AUTRE_ANGLE = re.compile(r"\b(?:from (?:behind|above|below|the side|the other side|a low angle|a high angle)|"
                          r"low[- ]angle|high[- ]angle|over[- ]the[- ]shoulder|bird'?s[- ]eye|top[- ]down|side view|"
                          r"reverse angle|point of view|pov)\b", re.I)
_MOTS_VIDES = {"a", "an", "the", "at", "in", "on", "of", "under", "with", "and", "by", "from", "its"}
# Revue dsh3-14 : un saut de temps dit en tête est un autre moment, donc une coupe franche.
_AUTRE_MOMENT = re.compile(r"\b(?:the (?:next|following) (?:morning|day|evening|night)|(?:that|this) (?:morning|"
                           r"evening|night)|(?:moments?|minutes?|hours?|days?|years?) later|later|meanwhile|"
                           r"(?:the )?next morning)\b", re.I)


def _angles(phrase: str) -> set:
    return {" ".join(m.group(0).lower().replace("-", " ").split()) for m in _AUTRE_ANGLE.finditer(phrase)}


def _taille(texte: str):
    valeur = video_h3.valeur_de_plan(texte)
    return next((k for k, noms in enumerate(TAILLES_DE_PLAN) if valeur in noms), None)


def _lieu_en_tete(texte: str) -> set:
    """Les mots du lieu et de l'heure en tête du plan (« Medium shot, at night under a starry sky: … » : avant les
    deux-points ; sans eux, la première phrase), sans le cadrage ni les mots vides."""
    tete = re.split(r"[.!?\n]", video_h3._PAROLES.sub(" ", str(texte or "")))[0].split(":")[0]
    tete = video_h3._VALEUR_DE_PLAN.sub(" ", tete)
    return {m for m in video_h3._mots(tete) if m not in _MOTS_VIDES}


def coupes_molles(plans: list) -> list:
    """[(numéro du plan, cadrage d'avant, cadrage)] : une « coupe » k>1 qui ne change ni de deux tailles de plan
    (TAILLES_DE_PLAN), ni d'angle (première phrase ; le même angle qu'au plan d'avant n'en est pas un autre), ni de
    moment (_AUTRE_MOMENT), ni de lieu (mots de tête en commun à moitié ou plus)."""
    fautes = []
    for k in range(2, len(plans) + 1):
        avant, plan = plans[k - 2], plans[k - 1]
        if plan.get("enchainement") == "suite":
            continue
        texte, texte_avant = str(plan.get("image_paroles") or ""), str(avant.get("image_paroles") or "")
        t, t_avant = _taille(texte), _taille(texte_avant)
        if t is None or t_avant is None or abs(t - t_avant) >= 2:
            continue
        tete, tete_avant = re.split(r"[.!?\n]", texte)[0], re.split(r"[.!?\n]", texte_avant)[0]
        if _angles(tete) - _angles(tete_avant) or _AUTRE_MOMENT.search(tete):
            continue
        lieu, lieu_avant = _lieu_en_tete(texte), _lieu_en_tete(texte_avant)
        if lieu and lieu_avant and len(lieu & lieu_avant) * 2 < len(lieu | lieu_avant):
            continue
        fautes.append((k, video_h3.valeur_de_plan(texte_avant), video_h3.valeur_de_plan(texte)))
    return fautes


def raison_coupes_molles(fautes: list) -> str:
    return " ".join(
        "Shot %d is a \"coupe\" from a %s to a %s in the same place: a cut changes the framing clearly, by two sizes "
        "at least (wide shot to close-up) or to another angle, or goes to another place or time; when the same "
        "character goes on with the action in the same place, the shot is a \"suite\"." % (k, a, b)
        for k, a, b in fautes)


# Revue dsh3-14 : ni « is/are » (« the cup that is on the right »), ni « sits down / stands up », qui sont des actions.
_POSE = re.compile(r"\b(?:stands?|standing|sits?|sitting|lies|lying|kneels?|kneeling|waits?|waiting)\b"
                   r"(?!\s+(?:up|down)\b)", re.I)
_PLACE_OU_FACE = re.compile(r"\bfacing\b|\b(?:fore|back|middle )ground\b|\b(?:on|at|to) the (?:left|right)\b|"
                            r"\b(?:at|in) the cent(?:er|re)\b|\bat the (?:foot|bottom|base|top)\b", re.I)
_ARRIVEE = re.compile(r"\b(?:stops?|stopping|ends?|until|then|reach(?:es|ing)?|arrives?|arriving)\b", re.I)


def poses_de_suite(plans: list) -> list:
    """[(numéro du plan, phrase)] : une « suite » dont le texte pose une place ou une orientation de départ (W6) ;
    elle part de la dernière image du plan d'avant, où chacun est déjà (skill h3-syntaxe : « déjà dans l'image,
    garde sa place »). Une phrase d'arrivée (« stops, standing and facing the camera ») n'est pas un départ, ni un
    état dit après un « ; » (« climbs the stairs; at the top he stands facing the sea », revue dsh3-14) : seule la
    première proposition de la phrase est lue."""
    fautes = []
    for k in range(2, len(plans) + 1):
        if plans[k - 1].get("enchainement") != "suite":
            continue
        texte = video_h3._PAROLES.sub(" ", str(plans[k - 1].get("image_paroles") or ""))
        for phrase in (p for p in re.split(r"[.!?\n]", texte) if p.strip()):
            debut = phrase.split(";")[0]
            if _POSE.search(debut) and _PLACE_OU_FACE.search(debut) and not _ARRIVEE.search(debut):
                fautes.append((k, " ".join(phrase.split())))
                break
    return fautes


def raison_poses_de_suite(fautes: list) -> str:
    return " ".join(
        "Shot %d is a \"suite\": it starts from the last image of shot %d, where everyone already is; its text gives "
        "only the action from there, never a starting place or a facing (\"%s\")." % (k, k - 1, p[:120])
        for k, p in fautes)


# W6, filet (dsh3-14, 12/10, film f83ffddc) : la coupe molle restée après la redemande devient une suite quand rien ne
# s'y oppose. Rejeu sur les 22 films enregistrés : 12 coupes molles ; (b) et 8348 se convertissent proprement, les
# autres tombent sur une garde (pose sans verbe, plan qui n'est qu'une pose, « She » en tête, autre personne, départ
# ailleurs que la fin du plan d'avant).
_PRONOM_EN_TETE = re.compile(r"\s*(?:he|she|it|they|him|her|his|its|them|their)\b", re.I)


_REPLIQUE = re.compile(r"«|<d>|\"")
# Revue W7, 1 (dsh3-14) : « …, upright, and raises the lantern » ; « then sets it down » : une action dans une phrase de
# pose. Un verbe conjugué après « and » ou « then » (pas un participe : « facing right and smiling » reste une pose).
_ACTION_EN_PLUS = re.compile(r"\b(?:and|then)\s+(?:then\s+)?(?!\w+ing\b)[a-z]+s\b", re.I)
# Après « ; », une proposition de décor a pour sujet un groupe nominal (« l'escalier en colimaçon starts… ») ; « then
# sets it down », « he… » ou un nom de fiche sont une action.
_DECOR_SUJET = re.compile(r"\s*(?:the|a|an|le|la|les|l['’]|un|une)\b", re.I)


def _phrases_entieres(texte: str) -> list:
    """Les phrases avec leur ponctuation, sans couper dans une réplique « … » ou "…" (revue W7, 4)."""
    morceaux, cour, dans, droits = [], "", 0, False
    for c in texte:
        cour += c
        if c == "«":
            dans += 1
        elif c == "»":
            dans = max(0, dans - 1)
        elif c == "\"":
            droits = not droits
        elif c in ".!?\n" and not dans and not droits:
            morceaux.append(cour)
            cour = ""
    if cour.strip():
        morceaux.append(cour)
    return morceaux


def _pose(phrase: str) -> bool:
    debut = video_h3._PAROLES.sub(" ", phrase).split(";")[0]
    return bool(_POSE.search(debut) and _PLACE_OU_FACE.search(debut) and not _ARRIVEE.search(debut))


def _pose_pure(phrase: str, personnes: set) -> bool:
    """Une phrase de pose qu'on peut retirer sans perdre d'action : sa première proposition n'a pas d'action en plus
    (« and raises… »), et chaque proposition après « ; » ne décrit que le décor (« l'escalier … rises to the top »,
    8348) : ni personne (fiche ou pronom), ni action en plus."""
    props = video_h3._PAROLES.sub(" ", phrase).split(";")
    if _ACTION_EN_PLUS.search(props[0]):
        return False
    for p in props[1:]:
        if not _DECOR_SUJET.match(p) or any(n in p.lower() for n in personnes):
            return False
    return True


def _mots_pleins(texte: str) -> set:
    return {m for m in video_h3._mots(texte or "") if m not in _MOTS_VIDES}


def _texte_de_suite(texte: str, personnes: set = frozenset()):
    """(texte sans ses phrases de pose, phrases retirées) ou (None, garde) : la phrase de tête (cadrage, lieu) reste,
    réduite à ce qui précède « : » quand la pose y est ; une phrase de pose qui porte une réplique, ou une action en
    plus de la pose, ne part jamais."""
    garde, retire = [], []
    for i, p in enumerate(_phrases_entieres(texte)):
        if not _pose(p):
            garde.append(p.strip())
            continue
        corps = p.split(":", 1)[1] if i == 0 and ":" in p else p
        if _REPLIQUE.search(p):
            return None, "replique"
        if not _pose_pure(corps, personnes):
            return None, "pose_avec_action"
        if i == 0:
            if ":" not in p:
                return None, "tete_melee"
            garde.append(p.split(":", 1)[0].rstrip() + ".")
            retire.append(corps.strip())
        else:
            retire.append(p.strip())
    if not retire:
        return None, "rien_a_retirer"
    return " ".join(g for g in garde if g), retire


def depart_ailleurs(plan: dict, avant: dict, personnes) -> bool:
    """Une personne (fiche) du plan dont le « debut » partage moins de la moitié de ses mots pleins avec sa « fin » au
    plan d'avant : elle part d'ailleurs que là où elle finissait."""
    personnes = {str(n).lower() for n in personnes or () if n}
    fins = {str(e.get("nom")).lower(): e.get("fin") for e in avant.get("elements") or [] if e.get("nom")}
    for e in plan.get("elements") or []:
        nom = str(e.get("nom")).lower()
        if nom in personnes and fins.get(nom) and e.get("debut"):
            d, f = _mots_pleins(e["debut"]), _mots_pleins(fins[nom])
            if len(d & f) * 2 < len(d | f):
                return True
    return False


def repliques_apres_arret(plans: list) -> list:
    """[(numéro du plan, phrase)] : une réplique dite après l'arrêt de l'action de sa phrase (« … stops standing on
    the middle landing, facing right, and speaks: « … » », film f83ffddc, alors que l'histoire la dit en montant) ;
    au journal du film seulement, la consigne demande la réplique DANS l'action (REPLIQUE_DANS_L_ACTION)."""
    fautes = []
    for k, p in enumerate(plans or [], 1):
        for phrase in _phrases_entieres(str((p or {}).get("image_paroles") or "")):
            avant = _REPLIQUE.split(phrase, maxsplit=1)
            if len(avant) == 2 and re.search(r"\bstop(?:s|ped|ping)?\b", avant[0], re.I):
                fautes.append((k, " ".join(phrase.split())))
                break
    return fautes


_CADRAGE_SEUL = re.compile(r"^\W*(?:[\w-]+\s+){0,4}shot\W*$", re.I)
# Une action listée après une virgule (d3e2bf9a, plan 1 : « stands center…, facing up, tilts down, turns left,
# smiles ») ; pas un participe (« facing right, holding a lantern »), ni un déterminant ou un état (« its handle »).
_ACTION_APRES_VIRGULE = re.compile(r",\s*(?!(?:its|his|this|is|was|as|has|us|always|towards)\b)(?!\w+ing\b)[a-z]+s\b",
                                   re.I)


def plans_sans_action(plans: list, personnes) -> list:
    """[(numéro du plan, texte)] : un plan qui nomme une personne (fiche) et dont le texte, tête (cadrage, lieu, avant
    « : »), répliques et poses écartées, n'a plus aucune action (dsh3-14, 13/10, film 32108e4a, plan 3 : « stands on
    the landing, facing the large lamp. », « il allume la grande lampe » de l'histoire perdu à la redemande). Une pose
    (« stands/sits… ») ne compte pas, sauf avec une action en plus (« and lights… ») ; toute autre proposition compte."""
    personnes = {str(n).lower() for n in personnes or () if n}
    fautes = []
    for k, p in enumerate(plans or [], 1):
        texte = str((p or {}).get("image_paroles") or "")
        if not any(n in texte.lower() for n in personnes):
            continue
        action = False
        for i, phrase in enumerate(_phrases_entieres(texte)):
            if i == 0 and ":" in phrase:
                phrase = phrase.split(":", 1)[1]
            for prop in video_h3._REPLIQUE_OU_BALISE.sub(" ", phrase).split(";"):
                if not re.search(r"[a-z]", prop, re.I) or _CADRAGE_SEUL.match(prop):
                    continue
                if not _POSE.search(prop) or _ACTION_EN_PLUS.search(prop) or _ACTION_APRES_VIRGULE.search(prop):
                    action = True
        if not action:
            fautes.append((k, " ".join(texte.split())))
    return fautes


def raison_plans_sans_action(fautes: list, histoire: str) -> str:
    return " ".join(
        "Shot %d has no action left (\"%s\"): each shot moves the story on with an explicit action, and the story says "
        "\"%s\"." % (k, t[:120], " ".join(str(histoire or "").split())[:300]) for k, t in fautes)


def convertir_coupes_molles(plans: list, personnes) -> tuple:
    """(plans, converties, gardees) : chaque coupe molle (coupes_molles) devient une « suite » si, à la fois, la tête
    dit le même lieu et le même moment que le plan d'avant, ses personnes (fiches) et tous ses éléments étaient au plan
    d'avant, chacune part d'où elle finissait (au moins la moitié des mots du « debut » et de la « fin » d'avant en
    commun), aucune phrase de pose retirée ne porte de réplique ni d'action en plus (revue W7), et le reste nomme une
    personne, sans pronom en tête du corps.
    Ses phrases de pose partent et le « debut » des éléments du plan d'avant devient leur « fin » d'avant (règle 5 :
    la suite part de cette image). converties : [{"plan", "retire"}] ; gardees : [{"plan", "garde"}]."""
    personnes = {str(n).lower() for n in personnes or () if n}
    plans = [dict(p) for p in plans]
    converties, gardees = [], []
    for k, _, _ in coupes_molles(plans):
        plan, avant = plans[k - 1], plans[k - 2]
        texte = str(plan.get("image_paroles") or "")
        fins = {str(e.get("nom")).lower(): e.get("fin") for e in avant.get("elements") or [] if e.get("nom")}
        siens = [e for e in plan.get("elements") or [] if str(e.get("nom")).lower() in personnes]

        def garde(raison):
            gardees.append({"plan": k, "garde": raison})

        if _lieu_en_tete(texte) != _lieu_en_tete(str(avant.get("image_paroles") or "")):
            garde("autre_lieu")
            continue
        if not siens or any(str(e["nom"]).lower() not in fins for e in siens):
            garde("autre_personne")
            continue
        # Revue W7, 2 : un élément (objet, décor) que le plan d'avant n'avait pas ; une suite n'en hérite pas.
        if any(str(e.get("nom")).lower() not in fins for e in plan.get("elements") or []):
            garde("element_nouveau")
            continue
        if depart_ailleurs(plan, avant, personnes):
            garde("depart_ailleurs")
            continue
        neuf, retire = _texte_de_suite(texte, personnes)
        if neuf is None:
            garde(retire)
            continue
        corps = "".join(_phrases_entieres(neuf)[1:])
        if _PRONOM_EN_TETE.match(corps):
            garde("pronom_en_tete")
            continue
        if not corps.strip() or not any(e["nom"].lower() in corps.lower() for e in siens):
            garde("sans_action")
            continue
        essai = dict(plan, enchainement="suite", image_paroles=neuf, elements=[
            dict(e, debut=fins[str(e.get("nom")).lower()]) if fins.get(str(e.get("nom")).lower()) else e
            for e in plan.get("elements") or []])
        if any(f[0] == k for f in poses_de_suite(plans[:k - 1] + [essai])):
            garde("pose_restante")
            continue
        plans[k - 1] = essai
        converties.append({"plan": k, "retire": retire})
    return plans, converties, gardees


def regle_deux_fois(plans: list, k: int) -> dict:
    """Règle 5 pour le plan k (compté de 1). Trois sources de doublon, lues dans le tableau :
    un élément présent au début que le texte (ou son mouvement) fait entrer ; pour une
    suite, un élément sur la dernière image du plan d'avant qui manque au tableau, part
    hors champ ou change de place ; et, pour tout plan, un mouvement déjà fait au plan
    d'avant (revue du 30/09 : le cerf-volant qui retombe une seconde fois)."""
    plan = plans[k - 1]
    elements = plan.get("elements") or []
    if not elements:
        return resultat(None, "Plan sans tableau des éléments.")
    fautes = []
    noms = [e["nom"] for e in elements]
    entres = entrants(plan.get("image_paroles", ""), noms)
    for e in elements:
        if present_au_debut(e) and (e["nom"] in entres or mouvement_fait_entrer(e["nom"], e.get("mouvement", ""))):
            fautes.append("%s est déjà à l'image au début, et le plan le fait entrer" % e["nom"])
        # « A second Lea », « another kite » : le texte demande lui-même un double.
        motif = r"\b(?:a second|another|a copy of|a double of|two|both)\s+" + video_h3._motif_nom(e["nom"])
        if re.search(motif, video_h3._PAROLES.sub(" ", plan.get("image_paroles", "")), re.I):
            fautes.append("le texte demande un second %s" % e["nom"])
    if SANS_NOM in entres:
        fautes.append("le texte fait entrer quelqu'un par un pronom, sans le nommer : nommez qui entre")
    avant = plans[k - 2].get("elements") or [] if k > 1 else []
    precedents = {_cle(e["nom"]): e for e in avant}
    for e in elements:
        p = precedents.get(_cle(e["nom"]))
        if p and _meme_mouvement(p.get("mouvement", ""), e.get("mouvement", ""), e["nom"]):
            fautes.append("%s refait au plan %d le mouvement du plan %d (« %s »)"
                          % (e["nom"], k, k - 1, str(e.get("mouvement", ""))[:60]))
    if plan.get("enchainement") == "suite" and k > 1:
        ici = {_cle(e["nom"]): e for e in elements}
        for a in avant:
            fin = str(a.get("fin", ""))
            if _hors_champ(fin):
                continue
            e = ici.get(_cle(a["nom"]))
            if e is None:
                fautes.append("%s est sur la dernière image du plan d'avant mais absent du tableau" % a["nom"])
                continue
            if not present_au_debut(e):
                fautes.append("%s est déjà sur la dernière image du plan d'avant, pas hors champ" % e["nom"])
                continue
            p_fin, p_debut = position(fin), position(e.get("debut", ""))
            if p_fin and p_debut and p_fin != p_debut:
                fautes.append("%s finit le plan d'avant %s, %s et repart %s, %s" % (e["nom"], *p_fin, *p_debut))
    fautes = list(dict.fromkeys(fautes))
    return resultat(not fautes, " ; ".join(fautes) + ("." if fautes else ""))


# Règle 13. Les verbes de marche seulement : un objet (« the ball rolls from the left »)
# garde son trajet, que PHYSIQUE exige.
_MARCHE = (r"(?:walks?|walking|walked|runs?|running|ran|steps?|stepping|stepped|strolls?|strolling|comes?|"
           r"coming|came|enters?|entering|entered|jogs?|jogging|hurries|hurrying|hurried|rushes|rushing|"
           r"rushed|approaches|approaching|approached|moves?|moving|moved)")
_TRAJET = re.compile(
    r"\b%s\b[^.;]*?\bfrom\b[^.;]{0,30}?\b(?:left|right)\b|"
    r"\b(?:pass(?:es|ing|ed)?|%s|cross(?:es|ing|ed)?|cuts?|cutting)\s+(?:right\s+|just\s+|slowly\s+)?"
    r"(?:in front of|behind|past|across)\b|"
    r"\bcross(?:es|ing|ed)?\s+(?:the\s+)?(?:frame|shot|screen)\b" % (_MARCHE, _MARCHE), re.I)


def regle_trajet(plan: dict) -> dict:
    """Règle 13 : le trajet d'un personnage n'est pas écrit, ni dans le texte du plan
    (répliques retirées), ni dans les mouvements du tableau."""
    sources = _phrases(plan.get("image_paroles", "")) + [
        str(e.get("mouvement", "")) for e in plan.get("elements") or [] if isinstance(e, dict)]
    trouves = list(dict.fromkeys(m.group(0).strip() for s in sources for m in _TRAJET.finditer(s)))
    return resultat(not trouves, ("Trajet écrit : « %s ». Dites seulement d'où le personnage part et où il "
                                  "s'arrête." % "», « ".join(trouves)) if trouves else "")


# Règle 14. Le 01/10, plan 1 du film campus, quatre graines sur la 4090 : Tyler dit « Hey,
# are you lost? » et Leila garde les yeux sur la carte. Le texte ne disait rien d'elle
# après la réplique : H3 fait ce qui est écrit, et la laisse dans sa pose.
def _qui_parle(dans: list, avant: str):
    """Le sujet de la phrase qui porte la réplique : le premier personnage nommé depuis le
    dernier point (« Marc walks in, facing Leila, and says: » → Marc) ; sinon le dernier
    nommé avant. None si personne."""
    def premier(nom, mots):
        cles = set(mots_du_nom(nom))
        return min((i for i, m in enumerate(mots) if m in cles), default=None)
    phrase = video_h3._mots(re.split(r"[.;!?]", avant)[-1])
    vus = {nom: premier(nom, phrase) for nom in dans}
    vus = {n: i for n, i in vus.items() if i is not None}
    if vus:
        return min(vus, key=vus.get)
    mots = video_h3._mots(avant)
    derniers = {nom: max((i for i, m in enumerate(mots) if m in set(mots_du_nom(nom))), default=-1)
                for nom in dans}
    qui = max(derniers, key=derniers.get)
    return qui if derniers[qui] >= 0 else None


def regle_ecoute(plan: dict, personnes: set) -> dict:
    """Règle 14 : après chaque réplique, le texte dit ce que fait chaque autre personnage
    du plan (il regarde, se tourne, répond… ou ne réagit pas, si c'est voulu). Celui qui
    parle est le sujet de la phrase qui porte la réplique."""
    texte = str(plan.get("image_paroles", ""))
    repliques = list(video_h3._PAROLES.finditer(texte))
    dans = list(dict.fromkeys(e["nom"] for e in plan.get("elements") or []
                              if isinstance(e, dict) and e.get("nom") and _cle(e["nom"]) in personnes))
    if not repliques or len(dans) < 2:
        return resultat(None, "Pas de réplique adressée à un autre personnage du plan.")
    # Qui a déjà parlé dans le plan est dans l'échange : sa réplique était sa réaction.
    fautes, parle = [], set()
    for m in repliques:
        avant = video_h3._PAROLES.sub(". ", texte[:m.start()])   # une réplique clôt la phrase
        apres = video_h3._PAROLES.sub(" ", texte[m.end():])
        qui = _qui_parle(dans, avant)
        if qui is None:
            return resultat(None, "Qui dit « %s » n'est pas nommé avant la réplique." % m.group(0)[:60])
        muets = [nom for nom in dans if nom != qui and nom not in parle and not nomme_dans(nom, apres)]
        parle.add(qui)
        if muets:
            fautes.append("après %s (%s), rien n'est dit de %s" % (m.group(0)[:60], qui, ", ".join(muets)))
    fautes = list(dict.fromkeys(fautes))
    # Pas « ou qu'il ne réagit pas » : le 01/10, la correction a pris cette sortie
    # (« Leila does not react ») et le défaut restait. Ne pas réagir, écrit, passe la règle.
    return resultat(not fautes, ("Réaction de qui écoute non écrite : " + " ; ".join(fautes) + ". Dites ce "
                                 "qu'il fait juste après la réplique, comme l'histoire le veut (il lève les "
                                 "yeux, se tourne vers celui qui parle, répond…).") if fautes else "")


def regles_texte(plans: list, continuite: dict, fiches: list, langues=None, langue=video_h3.LANGUE_PAROLES,
                 envoyees=None) -> list:
    """Règles 0 à 5, 13 et 14, par le code seul. `fiches` : les fiches du scénario (id, nom, genre, voix) ;
    `envoyees` : pour chaque plan, les fiches dont la voix part avec lui (None : toutes)."""
    personnes = {_cle(f["nom"]) for f in fiches or [] if f.get("genre", "personne") == "personne"}
    problemes = {}
    for p in (continuite or {}).get("problemes") or []:
        problemes.setdefault(p.get("plan"), []).append(p.get("quoi", ""))
    lisible = (continuite or {}).get("ok") is not None
    rapport = []
    for k, plan in enumerate(plans, 1):
        r = {}
        restes = en_francais(plan, [f["nom"] for f in fiches or [] if f.get("nom")])
        r[0] = resultat(not restes, ("Reste du français dans " + ", ".join(restes) + ".") if restes else "")
        presents = [e for e in plan.get("elements") or [] if present_au_debut(e)]
        if not plan.get("elements"):
            r[1] = resultat(None, "Plan sans tableau des éléments.")
        else:
            absents = [e["nom"] for e in presents if not nomme_dans(e["nom"], plan.get("image_paroles", ""))]
            r[1] = resultat(not absents, ("Présents au début mais absents du texte : " + ", ".join(absents) + ".")
                            if absents else "")
        if not lisible:
            r[2] = resultat(None, "La relecture n'a pas pu être lue.")
        else:
            r[2] = resultat(not problemes.get(k), " ; ".join(problemes.get(k) or []))
        places = {}
        for e in presents:
            if _cle(e["nom"]) in personnes:
                pos = position(e["debut"])
                if pos:
                    places.setdefault(pos, []).append(e["nom"])
        ensemble = [noms for noms in places.values() if len(noms) > 1]
        if not personnes or not plan.get("elements"):
            r[3] = resultat(None, "Pas de personnage de fiche à placer.")
        else:
            r[3] = resultat(not ensemble, " ; ".join(" et ".join(n) + " partent du même endroit" for n in ensemble))
        r[4] = regle_voix(plan, fiches or [], langues or {}, langue, (envoyees or [None] * len(plans))[k - 1])
        r[5] = regle_deux_fois(plans, k)
        r[13] = regle_trajet(plan)
        r[14] = regle_ecoute(plan, personnes)
        r[18] = regle_un_cadrage(plan)
        rapport.append(r)
    return rapport


def regle_un_cadrage(plan: dict) -> dict:
    """Règle 18 : une seule valeur de plan dans le texte du plan (répliques retirées)."""
    texte = video_h3.sans_repliques(plan.get("image_paroles", ""))
    valeurs = list(dict.fromkeys(m.group(1).lower() for m in video_h3._VALEUR_DE_PLAN.finditer(texte)))
    return resultat(len(valeurs) < 2, ("Deux cadrages dans un même plan : « %s ». Gardez le premier et faites "
                                       "du suivant un autre plan, ou rapprochez la caméra par un mouvement."
                                       % "», « ".join(valeurs)) if len(valeurs) > 1 else "")


# --- Règles 6 à 8 : l'image de départ, vue par le modèle qui voit -------------------

def attendus_du_depart(plan: dict, fiches: list) -> list:
    """Ce qui doit être sur l'image de départ : les éléments présents au début.
    `fiches` : [(nom, description, genre)] ; la description d'une fiche aide à reconnaître."""
    par_nom = {_cle(n): (d, g) for n, d, g in fiches or []}
    attendus = []
    for e in plan.get("elements") or []:
        if not present_au_debut(e):
            continue
        description, genre = par_nom.get(_cle(e["nom"]), ("", ""))
        attendus.append({"nom": e["nom"], "ou": e["debut"], "description": description,
                         "personne": genre == "personne"})
    return attendus


def absents_du_depart(plan: dict, fiches: list) -> list:
    """Ce qui NE doit PAS être sur l'image de départ : les éléments hors champ au début
    (revue du 30/09 : Marc déjà dessiné alors qu'il devait entrer plus tard, puis entré
    une seconde fois). Même forme qu'attendus_du_depart."""
    par_nom = {_cle(n): (d, g) for n, d, g in fiches or []}
    return [{"nom": e["nom"], "ou": e["debut"], "description": par_nom.get(_cle(e["nom"]), ("", ""))[0],
             "personne": par_nom.get(_cle(e["nom"]), ("", ""))[1] == "personne"}
            for e in plan.get("elements") or [] if not present_au_debut(e)]


def consigne_presence(attendus: list, absents=()) -> str:
    tous = list(attendus) + list(absents)
    # Sans l'âge : à côté d'une image, Gemini refuse une mineure dont l'âge est écrit (video_h3.sans_age).
    liste = " ".join("%d. %s%s, expected: %s." % (i + 1, a["nom"], (" (" + video_h3.sans_age(a["description"]) + ")")
                                                  if video_h3.sans_age(a["description"])
                                                  else "", a["ou"] if i < len(attendus) else "NOT in the image yet")
                     for i, a in enumerate(tous))
    attendu = ("Items 1 to %d are expected each exactly once; items %d to %d must NOT be visible yet (count "
               "0 when absent). " % (len(attendus), len(attendus) + 1, len(tous))) if absents else \
        "Expected in it, each exactly once. "
    return ("This image is the FIRST FRAME of a video shot. Items: " + liste + " " + attendu +
            "For each numbered item, count how many times it appears in the image (0 if absent, 2 or more if "
            "the same person or the same object is shown twice). Then say whether a speech bubble, a caption, "
            "subtitles or any text was ADDED over the picture (text that belongs to the scene, like a sign or "
            "a book cover, does not count). Count also the OTHER people visible who are none of the items "
            "(passers-by, extras, a blurred figure or silhouette in the background), 0 if none. Answer with "
            "JSON only: {\"comptes\": [one integer per item, in order], \"autres_personnes\": integer, "
            "\"texte_ajoute\": true or false, \"remarque\": \"in French, what is wrong, empty if "
            "nothing\"}.")


def lire_presence(reponse: str, nombre: int) -> dict:
    """`nombre` : attendus ET absents, dans l'ordre de consigne_presence."""
    t = str(reponse or "")
    debut, fin = t.find("{"), t.rfind("}")
    try:
        d = json.loads(t[debut:fin + 1]) if debut >= 0 else None
        comptes = [int(x) for x in d["comptes"]]
    except (ValueError, TypeError, KeyError):
        raise ValueError("Le contrôle de l'image de départ n'a pas pu être lu.")
    if len(comptes) != nombre or not isinstance(d.get("texte_ajoute"), bool):
        raise ValueError("Le contrôle de l'image de départ n'a pas pu être lu.")
    try:   # absent d'une réponse : personne en trop n'a été vu
        autres = max(0, int(d.get("autres_personnes") or 0))
    except (ValueError, TypeError):
        autres = 0
    return {"comptes": comptes, "texte_ajoute": d["texte_ajoute"], "autres_personnes": autres,
            "remarque": " ".join(str(d.get("remarque") or "").split())[:300]}


def regle_mains(mains) -> dict:
    """Règle 16. `mains` : {nom : (ok True | False | None, pourquoi)} des personnages dont le
    tableau dit les mains ; None (non jugé) pour une main cachée ou une lecture ratée."""
    if not mains:
        return resultat(None, "Le tableau ne dit les mains d'aucun personnage présent au début.")
    fautes = ["%s : %s" % (n, p or "main contraire au tableau") for n, (ok, p) in mains.items() if ok is False]
    if fautes:
        return resultat(False, " ; ".join(fautes) + ".")
    inconnus = [n for n, (ok, _) in mains.items() if ok is None]
    if inconnus:
        return resultat(None, "Mains non jugées : %s." % " ; ".join(
            "%s (%s)" % (n, mains[n][1]) if mains[n][1] else n for n in inconnus))
    return resultat(True, "")


def regles_depart(attendus: list, presence, ressemblances: dict, absents=(), mains=None) -> dict:
    """Règles 6 à 8 et 16. `presence` : lire_presence(), ou None si illisible ;
    `ressemblances` : {nom : "forte" | "moyenne" | "faible" | None} ;
    `absents` : les éléments hors champ au début, comptés après les attendus ;
    `mains` : voir regle_mains."""
    r = {16: regle_mains(mains)}
    if presence is None:
        r[6] = resultat(None, "Le contrôle de l'image n'a pas pu être lu.")
        r[8] = resultat(None, "Le contrôle de l'image n'a pas pu être lu.")
    else:
        comptes = presence["comptes"]
        faux = ["%s ×%d" % (a["nom"], c) for a, c in zip(attendus, comptes) if c != 1]
        faux += ["%s ×%d (doit être hors champ)" % (a["nom"], c)
                 for a, c in zip(absents, comptes[len(attendus):]) if c != 0]
        # 03/10, « Le phare » : la silhouette floue au fond devient un double dans le plan tourné.
        if presence.get("autres_personnes"):
            faux.append("%d personne(s) que le texte ne nomme pas" % presence["autres_personnes"])
        r[6] = resultat(not faux, ("Compté : " + ", ".join(faux) + ".") if faux else "")
        r[8] = resultat(not presence["texte_ajoute"], "Texte ou bulle ajouté sur l'image."
                        if presence["texte_ajoute"] else "")
    if not ressemblances:
        r[7] = resultat(None, "Aucun personnage de fiche au début du plan.")
    elif any(v is None for v in ressemblances.values()):
        r[7] = resultat(None, "Une comparaison de visage n'a pas pu être lue.")
    else:
        faibles = [n for n, v in ressemblances.items() if v == "faible"]
        petits = [n for n, v in ressemblances.items() if v == video_h3.TROP_PETIT]
        if petits and not faibles:   # 02/10 : un plan large ne se juge pas sur un visage de 100 px
            r[7] = resultat(None, "Visage trop petit pour juger la ressemblance : " + ", ".join(petits) + ".")
        else:
            r[7] = resultat(not faibles, ("Ressemblance faible : " + ", ".join(faibles) + ".") if faibles else "")
    return r


def sans_depart(plan: dict) -> dict:
    """Règles 6 à 8 d'un plan sans image de départ : sans objet, et pourquoi."""
    pourquoi = ("Plan « suite » : il part de la dernière image du plan d'avant." if plan.get("enchainement") == "suite"
                else "Pas d'image de départ : le plan part des photos des fiches.")
    return {n: resultat(None, pourquoi) for n in NUMEROS["depart"]}


# --- Règles 10 à 12 : le plan tourné, sur sa planche --------------------------------

def consigne_regles_clip(noms: list, plan: dict) -> str:
    refs = " ".join("Image %d shows %s, a reference picture." % (k + 1, n) for k, n in enumerate(noms))
    fins = " ".join("%s: %s." % (e["nom"], e["fin"]) for e in plan.get("elements") or [] if e.get("fin"))
    regle12 = ("Rule 12: the LAST frames show what the shot must end on: " + fins) if fins else \
        "Rule 12: not applicable (answer ok true)."
    return (refs + " Image %d is a contact sheet of ONE video shot, one frame every 0.5 s, numbered from 1, "
            "read left to right then top to bottom; black cells after the end are empty. Check these rules "
            "one by one. Rule 10: no person and no object is shown twice at the same time in any frame, and "
            "no person or object already in the first frame walks in or appears a second time later. "
            "Rule 11: the characters keep the faces, hair and clothes of their reference pictures in every "
            "frame. " % (len(noms) + 1) + regle12 + " Answer in French, JSON only: {\"regles\": [{\"n\": 10, "
            "\"ok\": true or false, \"pourquoi\": \"what breaks the rule, empty if followed\"}, {\"n\": 11, ...}, "
            "{\"n\": 12, ...}]}.")


def lire_regles_clip(reponse: str) -> dict:
    t = str(reponse or "")
    debut, fin = t.find("{"), t.rfind("}")
    try:
        d = json.loads(t[debut:fin + 1]) if debut >= 0 else None
        vus = {int(x["n"]): x for x in d["regles"]}
    except (ValueError, TypeError, KeyError, AttributeError):
        return {n: resultat(None, "Le contrôle du plan n'a pas pu être lu.") for n in (10, 11, 12)}
    r = {}
    for n in (10, 11, 12):
        x = vus.get(n)
        r[n] = (resultat(x["ok"], "" if x["ok"] else x.get("pourquoi", "")) if x and isinstance(x.get("ok"), bool)
                else resultat(None, "Règle sans réponse lisible."))
    return r


def regle_paroles(paroles) -> dict:
    """Règle 9, depuis l'écoute du juge (video_h3.comparer_paroles)."""
    if not isinstance(paroles, dict) or paroles.get("erreur"):
        return resultat(None, "L'écoute n'a pas pu se faire.")
    if not paroles.get("attendu"):
        # 30/09 : un plan sans réplique où le clip parle quand même est une faute.
        if paroles.get("ok") is False:
            return resultat(False, "Aucune réplique écrite, et le clip parle : « %s »." % paroles.get("entendu", ""))
        if paroles.get("doute"):
            return resultat(None, "Aucune réplique écrite ; voix possible : à vérifier à l'oreille.")
        return resultat(None, "Pas de réplique dans ce plan.")
    if paroles.get("en_trop"):
        m = paroles["en_trop"][0]
        return resultat(False, "Paroles non écrites, %.1f-%.1f s : « %s »." % (m["de_s"], m["a_s"], m["entendu"]))
    if paroles.get("ok") is None:
        return resultat(None, "Écoute douteuse : à vérifier à l'oreille.")
    return resultat(bool(paroles["ok"]), "" if paroles["ok"] else "Entendu : « %s »." % paroles.get("entendu", ""))


def regle_sans_coupe(ecarts, ips: float, raccord: bool = False) -> dict:
    """Règle 15, depuis les écarts entre images voisines du plan (montage.ecarts_d_images).

    `raccord` : les écarts commencent par la DERNIÈRE image du plan d'avant (une suite).
    02/10, film 4, plan 6 prise 2 : la suite ouvrait sur un gros plan de la photo après
    un plan large (écart 62,7 au raccord, 16 fois la médiane) ; la règle ne mesurait que
    l'intérieur du plan et disait « ok »."""
    if not ecarts:
        return resultat(None, "Les images du plan n'ont pas pu être lues.")
    sauts = montage.sauts_d_image(ecarts)
    if sauts:
        k, x = sauts[0]
        if raccord and k == 0:
            return resultat(False, "Coupe franche au raccord avec le plan d'avant (écart %.1f) : la suite "
                                   "devait le continuer sans coupe." % x)
        k -= 1 if raccord else 0
        return resultat(False, "Coupe franche dans le plan à %.1f s (images %d → %d, écart %.1f) : le cadre saute "
                               "au lieu de bouger." % ((k + 1) / ips, k, k + 1, x))
    return resultat(True)


def consigne_decor_constant(nombre: int) -> str:
    """Règle 17 : image 1, la vue vide de la fiche du décor ; images 2 à `nombre` + 1,
    des images du plan tourné (début, milieu, fin)."""
    return ("Image 1 is the reference picture of a place, shown empty. Images 2 to %d are frames of one video "
            "shot that must take place in this same place. Compare the FIXED elements of the place (fountains, "
            "statues, buildings, doors, windows, steps, benches, lamps, trees, ground) that are visible both in "
            "image 1 and in a frame: does any of them have a different shape, a different number of parts (tiers, "
            "basins, water jets, columns, windows), a different material or colour, or a different place relative "
            "to the others? Ignore people, animals, vehicles and anything held; ignore light, framing, camera "
            "angle and distance; ignore elements hidden or out of frame. Answer in French, JSON only: "
            "{\"ok\": true if every visible fixed element matches, false otherwise, \"differences\": [\"element: "
            "what differs\", ...]}." % (nombre + 1))


def lire_decor_constant(reponse: str) -> dict:
    """Règle 17, depuis la réponse du juge."""
    t = str(reponse or "")
    debut, fin = t.find("{"), t.rfind("}")
    try:
        d = json.loads(t[debut:fin + 1]) if debut >= 0 else None
    except ValueError:
        d = None
    if not isinstance(d, dict) or not isinstance(d.get("ok"), bool):
        return resultat(None, "Le contrôle du décor n'a pas pu être lu.")
    ecarts = [" ".join(str(x).split()) for x in d.get("differences") or [] if str(x).strip()]
    if d["ok"]:
        return resultat(True)
    if not ecarts:
        return resultat(None, "Décor jugé différent, sans dire en quoi.")
    return resultat(False, "Le décor change : " + " ; ".join(ecarts[:4]) + ".")


def en_liste(r: dict) -> list:
    """{n: résultat} → [{n, regle, ok, pourquoi}], dans l'ordre des numéros."""
    textes = {n: t for n, _, t in REGLES}
    return [dict({"n": n, "regle": textes[n]}, **r[n]) for n in sorted(r)]


def non_suivies(rapport: list, numeros=None) -> list:
    """[(plan, n, pourquoi)] des règles non suivies (False), dans `numeros` si donné."""
    return [(p["plan"], x["n"], x["pourquoi"]) for p in rapport for x in p["regles"]
            if x["ok"] is False and (numeros is None or x["n"] in numeros)]
