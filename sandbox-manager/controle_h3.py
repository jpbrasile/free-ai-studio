"""Le contrôle mécanique d'une demande H3, AVANT l'envoi : ce qu'un programme vérifie sans modèle.

Demande du propriétaire (08/10, idées de Director-Studio, rien copié) : refuser une invite mal formée avant de
louer une carte, au lieu de le lire dans le clip. Les règles viennent du skill h3-syntaxe (dsh3,
.claude/skills/h3-syntaxe/SKILL.md) ; chaque faute porte le paragraphe du skill (« §3 ») et ce qui ne va pas.
Ce qui demande un modèle ou une image (une liste de ce qui n'est pas là, une personne décrite comme un meuble,
une action qui la place ailleurs) n'est pas ici.

Une règle déjà vérifiée ailleurs est appelée, pas recopiée : video_h3.lire_longueur_plan (la grille 17k+5),
video_h3.MODES (les nœuds), video_h3._REPLIQUE_D (les répliques), video_h3._motif_nom (un nom, mot entier),
video_h3.hors_champ, tour360.IMAGES_MAX (9 images), tour360.FOND_CONTINU (le son qui devient un ton continu),
tour360_chaine.APERCU (les longueurs d'aperçu).

Dépendance à des noms PRIVÉS : video_h3._REPLIQUE_D et video_h3._motif_nom. S'ils sont renommés ou retirés, ce
module casse à l'appel ; test_controle_h3.test_depend_de_video_h3_repliques le dit en clair.

Chaque faute a un `niveau` : "faute" (bloquante une fois branché) ou "ecart_connu" (dite, non bloquante :
un écart du Studio au skill, en attente d'une décision du propriétaire). `bloquantes(fautes)` garde les premières.
Écart connu (08/10) : le texte à image clé du Studio (video_h3.texte_maitre…) n'a pas la mise en page de base-en
(§2) ; la changer change ce que reçoit H3, à essayer sur un film.

Branché (09/10) : app._controle_h3, au départ de chaque clip H3 (_travail_h3) et de chaque groupe de tour. Une
faute d'une règle de REGLES_BLOQUANTES refuse le départ (409) ; les autres sont dites dans la fiche du travail et
au journal du serveur.
"""
import re

import tour360
import tour360_chaine
import video_h3

SECTIONS = ("subject_definitions", "summary", "retention_analysis", "detailed_description", "overall_soundscape",
            "non_diegetic_music")
TACHES = ("keyframe completion", "reference generation", "video continuation")
MARQUEURS_IMAGE = ("fully_preserved", "partially_preserved", "attribute_transfer", "weak_reference")
MARQUEURS_SON = ("fully_copy", "partially_copy", "reference", "weak_reference")
MOTS_MIN, MOTS_MAX = 350, 500
PHRASES_SON_MAX = 4

NOEUD_REFS = video_h3.MODES["references"]["noeud"]
NOEUDS_H3 = {m["noeud"] for m in video_h3.MODES.values()}
_ETIQUETTE = re.compile(r"<(Subject|Picture|Audio|Video) (\d+)>")
_SECTION = re.compile(r"^(%s):[ \t]*" % "|".join(SECTIONS), re.M)
_PLAN = re.compile(r"\[Shot (\d+)\]( At (\d+):(\d+(?:\.\d+)?))?")
_LOCUTEUR = re.compile(r"\((S\d+(?:,\s*S\d+)*)\)")


FAUTE, ECART_CONNU = "faute", "ecart_connu"
CHAMPS_BASE = ("integrated_multimodal_description", "overall_soundscape", "non_diegetic_music")
_ALIGNEMENT = re.compile(r"^(For the target video, at 0\.00 seconds|How the reference pictures align with the "
                         r"target video)")
# La phrase en degrés qu'écrivait tour360._invite_clip avant W2 (09/10) : un tour.json d'avant peut encore la porter.
_DEGRES_TOUR = re.compile(r"after the camera has turned about \d+ degrees")


# Les règles qui BLOQUENT le départ (409), une par ligne (propriétaire, 09/10, par dsh3-14) : une règle propre sur
# les demandes au format actuel (rejeu W2 des 246 demandes enregistrées, 09/10) bloque d'emblée ; une règle encore
# vue dans les demandes récentes ne bloque qu'une fois sa cause corrigée ET prouvée par un test et un rejeu. Une
# faute d'une règle hors de cet ensemble est dite (journal, fiche du travail), jamais bloquante (`a_brancher`).
# Revue de chaque règle contre le générateur (dsh3-14, b, 09/10) : une règle ne bloque que si rien dans le Studio
# ne la produit. Exclues par le code : longueur (video_h3.preparer refuse hors grille), noeud_h3 (video_h3.graphe),
# invite_vide (preparer refuse une invite vide), images_max (preparer et tour360_chaine refusent au-delà de 9),
# musique_tour (le tour écrit toujours N/A). Les autres ne viennent que d'un balisage H3 tapé tel quel par la
# personne (<d>, <Subject 5>) : le Studio ne l'écrit jamais.
REGLES_BLOQUANTES = frozenset({
    "longueur",                 # longueur hors de la grille (l'aperçu du tour reste un écart connu)
    "noeud_h3", "invite_vide", "images_max", "musique_tour",
    "etiquette_hors_ref2va", "etiquette_non_definie", "etiquettes_entrees", "repliques",
    "locuteurs",                # resserrée : un (Sx) qu'aucune personne du clip n'a (numérotation par film)
})
# À brancher, chacune après sa cause corrigée, son test et son rejeu (la passer alors dans REGLES_BLOQUANTES) ;
# "base_en" n'a que des écarts connus (§2, décision du propriétaire en attente).
REGLES_A_BRANCHER = {
    "degres": "tour360._invite_clip sans degrés (09/10) ; rejeu d'un tour à faire",
    "sujet_decrit": "l'alias de la traduction (gardien du phare, FRICTIONS l.148)",
    "retention": "l'alias de la traduction (gardien du phare, FRICTIONS l.148)",
    "sans_carte": "cause corrigée par le point 5 (objets_requis : carte faite avant le clip maître, sinon 409 "
                  "blocked_reasons), en attente du rejeu",
    # propres sur les demandes enregistrées, mais vivantes sur des chemins réels (suite des tests, 09/10) :
    "mots": "rien ne garantit 350-500 mots : un film d'histoire courte (textes de plan de 38 à 59 mots, "
            "test_un_scenario_se_tourne_plan_par_plan_et_se_recolle) ; cause : le générateur écrit 350-500 ou le "
            "Studio redemande au chat avant l'envoi",
    "sections": "le mode Références à la main n'écrit pas les six sections "
                "(test_en_mode_references_le_clip_part_traduit) ; cause : ce mode écrit les six sections",
    # vivantes sur un plan réel jugé « ok » (rejeu de dsh3-97, test_un_plan_reel_deplie_part_et_note_sa_faute) :
    "nom": "un plan en premiere / premiere_derniere dont la fiche n'a pas d'étiquette (refusée par le juge, « son "
           "nom reste ») envoie le nom (14a099 plan 1, « Oscar ») ; cause : le nom devient l'étiquette ou une "
           "description",
    "fond_continu": "l'ambiance du découpage va telle quelle dans overall_soundscape (661320 plan 4, « soft "
                    "electronic hum ») ; cause : l'ambiance s'écrit sans fond continu, ou le découpage réécrit le "
                    "bourdonnement",
    "keep_moving": "le chat écrit detailed_description (découpage, développement, traduction) et rien ne l'empêche "
                   "d'écrire « the people keep moving » : un plan de foule du film automatique serait refusé ; "
                   "cause : une ligne de consigne (revue W2, 5)",
    # produites par le générateur lui-même (revue b, 09/10) :
    "prefixe_tache": "video_h3.sujets_des_fiches écrit « audio reference » dès qu'une voix ou le son du lieu part, "
                     "absent de TACHES ; cause : le guide l'admet (TACHES) ou le générateur ne l'écrit plus",
    "plans": "tour360._invite_clip écrit « In [Shot 1] » au milieu du texte d'un tour à gros plan, compté comme un "
             "plan ; cause : la règle ne compte que les en-têtes de plan, ou le tour l'écrit autrement",
    "is_A": "tour360._invite_clip écrit « <Subject 1> is %s » avec la pièce du chat telle quelle (« The Great "
            "Hall ») ; cause : la pièce passe en minuscule (tour360._minuscule)",
    "son_phrases": "video_h3.texte_maitre fait une phrase par ambiance de plan : un maître de 5 plans et plus "
                   "dépasse 4 phrases ; cause : l'ambiance du maître se résume en 1 à 4 phrases",
    # I3 (dsh3-14, 10/10) : doublons d'objet des clips à image de départ (I0 de dsh3-06 ; analyse dsh3-97) ;
    # un facteur de risque, pas une cause prouvée (360111cc, même invite que ce70c0d5, sans doublon)
    "objet_redecrit": "video_h3.texte_maitre écrit la ligne de mise en place de chaque élément PUIS la phrase du "
                      "plan qui le replace (c2cff : « …and the white dome pendant lamp in the foreground… ») ; "
                      "cause : une seule mise en place, ensuite « it » / « the same X »",
    "taille_sans_coupe": "les textes courts des anciens maîtres (7b0ec7ce, 8e0af988) écrivent « Close-up. » dans le "
                         "plan ; cause : une coupe datée ([Shot N] At …) ou un verbe de caméra",
    "base_en": "écart connu seulement (§2)",
}


def _faute(fautes, regle, quoi, clip=None, niveau=FAUTE, cle=""):
    fautes.append({"regle": regle, "quoi": quoi if clip is None else "clip %s : %s" % (clip, quoi),
                   "niveau": niveau, "cle": cle})


def fautes_franches(fautes) -> list:
    """Les fautes (pas les écarts connus), bloquantes ou non."""
    return [f for f in fautes if f.get("niveau") == FAUTE]


def bloquantes(fautes) -> list:
    """Les fautes dont la règle bloque (REGLES_BLOQUANTES)."""
    return [f for f in fautes_franches(fautes) if f.get("cle") in REGLES_BLOQUANTES]


def a_brancher(fautes) -> list:
    """Les fautes d'une règle pas encore branchée : dites, non bloquantes."""
    return [f for f in fautes_franches(fautes) if f.get("cle") not in REGLES_BLOQUANTES]


def _base_en(fautes, texte, images, clip):
    """§2 : ligne d'alignement (si une image clé), une ligne vide, puis les trois champs dans l'ordre."""
    lignes = texte.strip().split("\n")
    if images:
        if not _ALIGNEMENT.match(lignes[0]) or len(lignes) < 2 or lignes[1].strip():
            _faute(fautes, "§2", "pas de ligne d'alignement de base-en suivie d'une ligne vide", clip, ECART_CONNU, cle="base_en")
    vus = [m.group(1) for m in re.finditer(r"^(%s):" % "|".join(CHAMPS_BASE), texte, re.M)]
    if vus != list(CHAMPS_BASE):
        _faute(fautes, "§2", "champs de base-en %s au lieu de %s" % (vus or "absents", ", ".join(CHAMPS_BASE)),
               clip, ECART_CONNU, cle="base_en")


def _hors_repliques(texte):
    return "".join(video_h3._REPLIQUE_D.split(texte)[0::2])


def _sections(texte):
    """{nom: contenu} et l'ordre où elles viennent."""
    reperes = list(_SECTION.finditer(texte))
    contenu = {}
    for k, m in enumerate(reperes):
        fin = reperes[k + 1].start() if k + 1 < len(reperes) else len(texte)
        contenu[m.group(1)] = texte[m.end():fin].strip()
    return contenu, [m.group(1) for m in reperes]


def _entrees(noeud):
    """Combien d'images, de sons et de vidéos le nœud reçoit."""
    e = noeud.get("inputs") or {}
    compte = lambda prefixe: sum(1 for k in e if k.startswith(prefixe))  # noqa: E731
    if noeud.get("class_type") == NOEUD_REFS:
        return {"Picture": compte("ref_images."), "Audio": compte("ref_audios."), "Video": compte("ref_videos.")}
    return {"Picture": int("first_frame" in e) + int("last_frame" in e), "Audio": 0, "Video": 0}


def _plans(fautes, texte, clip):
    """§2 : [Shot 1] sans date, puis [Shot N] At mm:ss.sss, numéros et dates croissants."""
    avant = None
    for k, m in enumerate(_PLAN.finditer(texte), 1):
        n = int(m.group(1))
        if n != k:
            _faute(fautes, "§2", "[Shot %d] vient en %de position" % (n, k), clip, cle="plans")
        if n == 1 and m.group(2):
            _faute(fautes, "§2", "[Shot 1] porte une date", clip, cle="plans")
        if n > 1:
            if not m.group(2):
                _faute(fautes, "§2", "[Shot %d] sans « At mm:ss.sss »" % n, clip, cle="plans")
                continue
            t = int(m.group(3)) * 60 + float(m.group(4))
            if avant is not None and t <= avant:
                _faute(fautes, "§2", "[Shot %d] à %.3f s, pas après le plan d'avant" % (n, t), clip, cle="plans")
            avant = t


def _repliques(fautes, texte, clip, personnes=None):
    """§5 : <d>[Langue] …</d> fermées ; locuteurs. Numérotation PAR FILM (propriétaire, 09/10) :
    video_h3.balises_paroles donne à chaque personne le même (Sx) dans tous les plans, un clip où seul le second
    parle porte (S2) seul. `personnes` : combien de personnes compte le film (W2c), sinon le clip (ses fiches de
    personne) ; un (Sx) au-delà n'est celui de personne. Sans ce nombre (invite écrite à la main, tour), S1, S2… sans
    trou."""
    if texte.count("<d>") != texte.count("</d>"):
        _faute(fautes, "§5", "<d> et </d> en nombre différent", clip, cle="repliques")
    for m in video_h3._REPLIQUE_D.finditer(texte):
        if not re.match(r"<d>\s*\[[^\]]+\]", m.group(1)):
            _faute(fautes, "§5", "réplique sans [Langue] : %s" % m.group(1)[:60], clip, cle="repliques")
    ids = sorted({int(s.strip()[1:]) for m in _LOCUTEUR.finditer(texte) for s in m.group(1).split(",")})
    if ids and personnes is not None:
        if ids[-1] > personnes or ids[0] < 1:
            _faute(fautes, "§5", "identifiant de locuteur S%d : le film n'a que %d personne(s)" % (ids[-1], personnes),
                   clip, cle="locuteurs")
    elif ids and ids != list(range(1, len(ids) + 1)):
        _faute(fautes, "§5", "identifiants de locuteur %s : attendu S1 à S%d sans trou"
               % (", ".join("S%d" % i for i in ids), len(ids)), clip, cle="locuteurs")


def _references(fautes, texte, entrees, tour, clip):
    """§3 : les six sections du Ref2VA et leurs étiquettes."""
    s, ordre = _sections(texte)
    manque = [n for n in SECTIONS if n not in s]
    if manque:
        _faute(fautes, "§3", "section(s) absente(s) : %s" % ", ".join(manque), clip, cle="sections")
    if [n for n in ordre if n in SECTIONS] != [n for n in SECTIONS if n in ordre]:
        _faute(fautes, "§3", "sections dans le désordre : %s" % ", ".join(ordre), clip, cle="sections")
    defs = s.get("subject_definitions", "")
    reste = "\n".join(v for k, v in s.items() if k != "subject_definitions")
    definies = {(m.group(1), int(m.group(2))) for m in _ETIQUETTE.finditer(defs)}
    propres = {(m.group(1), int(m.group(2))) for m in re.finditer(r"^<(\w+) (\d+)> is\b", defs, re.M)}
    for kind, n in sorted({(m.group(1), int(m.group(2))) for m in _ETIQUETTE.finditer(reste)} - definies):
        _faute(fautes, "§3", "<%s %d> utilisée sans définition" % (kind, n), clip, cle="etiquette_non_definie")
    garde = s.get("retention_analysis", "")
    for kind, n in sorted(e for e in propres if e[0] == "Subject"):
        if "<Subject %d>" % n in s.get("detailed_description", ""):
            continue
        # « <Subject N>: … » sans « (appears in [Shot 1]) » : une fiche que le plan ne nomme pas, voulu par
        # video_h3 (toutes les fiches partent avec chaque plan) ; dite, non bloquante. Rejeu du 09/10 : les 4 cas
        # sont le gardien du phare, que le plan nomme « the old lighthouse keeper » (FRICTIONS l.148, l'alias).
        if re.search(r"^<Subject %d>: " % n, garde, re.M):
            _faute(fautes, "§3", "<Subject %d> déclarée absente du plan (sans « appears in ») et absente de "
                   "detailed_description" % n, clip, ECART_CONNU, cle="sujet_decrit")
        else:
            _faute(fautes, "§3", "<Subject %d> définie mais absente de detailed_description" % n, clip, cle="sujet_decrit")
    for kind, n in sorted(definies | {(m.group(1), int(m.group(2))) for m in _ETIQUETTE.finditer(reste)}):
        if kind in entrees and n > entrees[kind]:
            _faute(fautes, "§3", "<%s %d> mais %d %s reçue(s) par le nœud" % (kind, n, entrees[kind], kind), clip, cle="etiquettes_entrees")
    for m in re.finditer(r"^<Subject (\d+)> is (A|An|The) ", defs, re.M):
        _faute(fautes, "§3", "<Subject %s> is %s : article en minuscule après « is »" % m.groups(), clip, cle="is_A")
    resume = s.get("summary", "")
    tete = re.match(r"\[([^\]]+)\]", resume)
    if "summary" in s and (not tete or any(t.strip() not in TACHES for t in tete.group(1).split("+"))):
        _faute(fautes, "§3", "summary sans préfixe de tâche du guide : %s" % resume[:60], clip, cle="prefixe_tache")
    for kind, n in sorted(propres):
        # la parenthèse (« (appears in [Shot 1]) ») n'est facultative que pour un sujet absent de detailed_description :
        # video_h3 l'omet pour une fiche que le plan ne nomme pas ; un sujet décrit la garde (revue W2, 4)
        absent = kind == "Subject" and "<Subject %d>" % n not in s.get("detailed_description", "")
        lignes = re.findall(r"^<%s %d>%s: (\w+)" % (kind, n, r"(?: \([^)]*\))?" if absent else r" \([^)]*\)"),
                            garde, re.M)
        permis = MARQUEURS_SON if kind == "Audio" else MARQUEURS_IMAGE
        if len(lignes) != 1 or lignes[0] not in permis:
            _faute(fautes, "§3", "retention_analysis : <%s %d> doit avoir une ligne et un marqueur parmi %s"
                   % (kind, n, ", ".join(permis)), clip, cle="retention")
    desc = s.get("detailed_description", "")
    mots = len(_hors_repliques(desc).split())
    if desc and not MOTS_MIN <= mots <= MOTS_MAX:
        _faute(fautes, "§3", "detailed_description de %d mots (%d à %d)" % (mots, MOTS_MIN, MOTS_MAX), clip, cle="mots")
    if re.search(r"the people keep moving(?![^.;]*without walking)", desc, re.I):
        _faute(fautes, "§3", "« the people keep moving » sans « without walking »", clip, cle="keep_moving")
    son = s.get("overall_soundscape", "")
    if "overall_soundscape" in s:
        if son != "N/A" and tour360.FOND_CONTINU.search(son):
            _faute(fautes, "§5", "overall_soundscape demande un fond continu : « %s »"
                   % tour360.FOND_CONTINU.search(son).group(0), clip, cle="fond_continu")
        phrases = [p for p in re.split(r"(?<=[.!?])\s+", son) if p.strip()]
        if son != "N/A" and not 1 <= len(phrases) <= PHRASES_SON_MAX:
            _faute(fautes, "§5", "overall_soundscape en %d phrases (1 à %d)" % (len(phrases), PHRASES_SON_MAX),
                   clip, cle="son_phrases")
    if tour and "non_diegetic_music" in s and s["non_diegetic_music"] != "N/A":
        _faute(fautes, "§5", "non_diegetic_music doit rester N/A dans un tour", clip, cle="musique_tour")


# Un article en mot entier suivi d'une espace, ou l' collé : « lantern », « Laura », « Atom » gardent leurs lettres.
_ARTICLE = re.compile(r"^(?:(?:the|an?|les?|la|une?|des)\s+|l['’]\s*)", re.I)
_FIN_MOT = r"(?!\w)"


def elements_du_plan(plan: dict, fiches=(), depart: bool = True) -> list:
    """[{nom, image}] pour `controler(…, elements=)` depuis le tableau d'un plan du découpage : `image` si une fiche
    porte son nom (`fiches` : noms), ou si l'image de départ le montre (`depart`, et un `debut` dit et pas hors
    champ). Sans `debut`, rien ne dit qu'il est dans l'image de départ : il lui faut une carte."""
    a_fiche = {str(f).casefold() for f in fiches}
    sortie = []
    for e in plan.get("elements") or []:
        nom = " ".join(str((e or {}).get("nom") or "").split()) if isinstance(e, dict) else ""
        if nom:
            debut = str(e.get("debut") or "").strip()
            sortie.append({"nom": nom, "image": nom.casefold() in a_fiche
                           or bool(depart and debut and not video_h3.hors_champ(debut))})
    return sortie


def objets_requis(plans: list, fiches=()) -> list:
    """[(plan 1…, nom)] : les éléments à qui il faut une carte avant le clip (point 5, dsh3-14, 09/10, Q1) : nommés
    dans le texte de leur plan hors des répliques, sans fiche (ni par son nom exact, video_h3.motif_fiche), et pas à
    l'image au début (elements_du_plan, appelé tel quel). d151 : la lanterne hors champ au plan 1 en demande une,
    tenue en main au plan 2 non. `fiches` : leurs noms. Spec I (propriétaire, 10/10) : un objet à l'image au début
    ne part pas avec une carte (le dépliage la retire, video_h3.objets_deja_en_vue) ; n'en demander une qu'à ceux qui
    entrent pendant le plan (hors champ au début), ou dont rien ne dit où ils sont (sans `debut`)."""
    sortie = []
    for k, p in enumerate(plans or [], 1):
        if not isinstance(p, dict):
            continue
        libre = _ETIQUETTE.sub(" ", _hors_repliques(video_h3.sans_paroles(str(p.get("image_paroles") or ""))))
        for e in elements_du_plan(p, fiches):
            if e["image"] or video_h3._est_nom_de_fiche(e["nom"], fiches):
                continue
            mot = _ARTICLE.sub("", e["nom"]).strip()
            if mot and re.search(_motif_element(mot), libre, re.I) and (k, e["nom"]) not in sortie:
                sortie.append((k, e["nom"]))
    return sortie


def _motif_element(mot: str) -> str:
    """Le nom d'un élément en mot entier, accents facultatifs (video_h3._motif_nom), pluriel simple -s / -es."""
    motif = video_h3._motif_nom(mot)
    if not motif.endswith(_FIN_MOT):
        raise RuntimeError("video_h3._motif_nom a changé de forme : %r" % motif)
    return motif[:-len(_FIN_MOT)] + r"(?:e?s)?" + _FIN_MOT


def _sans_carte(fautes, texte, elements, clip):
    """Skill h3-syntaxe (06/10) : chaque élément nommé dans l'invite d'un clip a sa carte dans les références de CE
    clip ; nommé sans image, H3 l'invente (bibliothèque vide du tour Leila, lanterne allumée de d151). `elements` :
    [{nom, image}] (ou des noms : sans image) ; le nom se cherche sans son article, hors des répliques.
    Limite connue : un nom d'élément en français ne se trouve pas dans une invite en anglais (« lanterne » contre
    « lantern ») ; le vrai correctif est la traduction qui garde les noms des fiches (dsh3-06)."""
    # les étiquettes ôtées : un élément « a picture » ou « subject » ne se trouve pas dans <Picture 2> / <Subject 1>
    libre = _ETIQUETTE.sub(" ", _hors_repliques(texte))
    for e in elements:
        e = e if isinstance(e, dict) else {"nom": e, "image": False}
        mot = _ARTICLE.sub("", " ".join(str(e.get("nom") or "").split())).strip()
        if mot and not e.get("image") and re.search(_motif_element(mot), libre, re.I):
            _faute(fautes, "§3 bis", "« %s » nommé sans carte ni image dans ce clip : H3 l'invente" % mot, clip, cle="sans_carte")


# I3 (c1) : un objet de l'image de départ, présenté (« the X shown in <Picture 1> » ou sa ligne « The X : … »), puis
# replacé dans le cadre par un nouveau groupe nominal (« …and the X in the foreground on the right »). Le nom seul,
# sans place (« holding the X in his left hand »), « it » et « the same X » ne comptent pas. Mots d'un nom : pas
# d'article ni de préposition ; une personne (« man with white beard ») n'y entre donc pas, un objet « with » non
# plus (limite).
_MOT_NOM = r"(?!(?:the|a|an|of|at|on|in|and|with|to|by|from|into|its|his|her|their)\b)[a-z][\w-]*"
_PRESENTE = re.compile(r"\b(?:the\s+)+(%s(?:\s+%s){0,5}?)(?:\s+shown in <Picture 1>|\s+:\s)" % (_MOT_NOM, _MOT_NOM),
                       re.I)
_PERSONNE = re.compile(r"^(?:man|woman|girl|boy|child|person|keeper|lady|gentleman|robot|people)$", re.I)
_DANS_LE_CADRE = re.compile(r"\b(?:fore|back)ground\b|\bmiddle ground\b|\b(?:in|on|at) the (?:left|right|cent(?:er|re))"
                            r"\b|\b(?:rests?|resting|lies|lying|stands?|standing|sits?|sitting|hangs?|hanging|placed|"
                            r"positioned)\b", re.I)
# I3 (c2) : une taille de plan en tête de phrase, autre que celle d'avant, dans le même [Shot N], sans verbe de
# caméra qui change la taille dans la phrase d'avant ou d'après : H3 recadre d'un coup et redessine l'objet.
_TAILLES = ("extreme close-up", "medium close-up", "close-up", "medium-wide shot", "medium wide shot",
            "extreme wide shot", "medium shot", "wide shot", "long shot", "full shot", "establishing shot")
_TAILLE = re.compile(r"(?:^|(?<=[.:!?])\s+)(%s)\b" % "|".join(re.escape(t) for t in _TAILLES), re.I)
_CAMERA_TAILLE = re.compile(r"\bcamera\s+(?:\w+\s+){0,2}?(?:push(?:es)?\s+in|pull(?:s)?\s+(?:out|back)|"
                            r"zoom(?:s)?\s+(?:in|out)|doll(?:y|ies)\s+(?:in|out)|moves?\s+(?:in|closer)|"
                            r"tracks?\s+in)|\bcuts? to\b", re.I)


def _description(texte, refs):
    """La description où vivent les plans : detailed_description (Ref2VA), integrated_multimodal_description."""
    if refs:
        return _sections(texte)[0].get("detailed_description", "")
    m = re.search(r"^integrated_multimodal_description:(.*?)(?=^overall_soundscape:|^non_diegetic_music:|\Z)",
                  texte, re.M | re.S)
    return m.group(1) if m else texte


def _objet_redecrit(fautes, desc, clip):
    """I3 (c1), clip base-en à image clé : chaque objet présenté une fois, replacé ensuite DANS LE MÊME [Shot N] = une
    faute par objet. Après une coupe datée, le replacer est la règle (un nouveau plan se décrit)."""
    coupes = [m.start() for m in _PLAN.finditer(desc)][1:] + [len(desc)]
    vus = {}
    for m in _PRESENTE.finditer(desc):
        mots = m.group(1).lower().split()
        if _PERSONNE.match(mots[-1]) or tuple(mots) in vus:
            continue
        vus[tuple(mots)] = m.end()
    for mots, apres in vus.items():
        tete, qualites = mots[-1], mots[:-1]
        # au moins un qualificatif du nom (deux lampes ont la même tête), sauf un nom d'un seul mot
        motif = (r"\b(?<!same )(?:(?:%s)\s+)+%s\b" % ("|".join(map(re.escape, qualites)), re.escape(tete))
                 if qualites else r"\b(?<!same )%s\b" % re.escape(tete))
        plan = desc[apres:next(c for c in coupes if c >= apres)]
        n = 0
        for r in re.finditer(motif, plan, re.I):
            fenetre = re.split(r"[.;,]", plan[r.end():], maxsplit=1)[0]
            n += bool(_DANS_LE_CADRE.search(fenetre))
        if n:
            _faute(fautes, "§2", "« %s » présenté sur l'image de départ puis replacé %d fois dans le cadre par un "
                   "nouveau groupe nominal, au lieu de « it » ou « the same %s » : H3 peut en faire un second"
                   % (" ".join(mots), n, tete), clip, cle="objet_redecrit")


def _taille_sans_coupe(fautes, desc, clip):
    """I3 (c2) : une taille de plan nouvelle dans le même [Shot N], sans coupe datée ni verbe de caméra."""
    bornes = [m.start() for m in _PLAN.finditer(desc)] + [len(desc)]
    for a, b in zip([0] + bornes[:-1], bornes):
        phrases = [p for p in re.split(r"(?<=[.:!?])\s+", desc[a:b]) if p.strip()]
        avant = None
        for i, p in enumerate(phrases):
            m = _TAILLE.match(re.sub(r"^\[Shot \d+\][^A-Za-z]*(?:At [\d:.]+,?\s*)?", "", p.strip()))
            if not m:
                continue
            taille = m.group(1).lower().replace("medium wide", "medium-wide")
            if avant is not None and taille != avant and not _CAMERA_TAILLE.search(" ".join(phrases[max(i - 1, 0):i + 2])):
                _faute(fautes, "§2", "« %s » après « %s » dans le même plan, sans coupe datée ni verbe de caméra : "
                       "H3 recadre d'un coup" % (m.group(1), avant), clip, cle="taille_sans_coupe")
            avant = taille


def controler(demande: dict, noms=(), tour=None, elements=(), apercu=False, personnes=None) -> list:
    """[{regle: "§x", quoi, niveau}] ; liste vide = rien à redire. `noms` : les noms des fiches (aucun ne va à H3) ;
    `tour` : None = deviné (une demande de tour360_chaine porte `latent_avant`) ; `elements` : [{nom, image}] du
    clip (`elements_du_plan`), en Ref2VA chacun nommé sans image est une faute ; `apercu` : un aperçu du tour, dont
    les longueurs (tour360_chaine.APERCU) sont hors de la grille 17k+5 : écart connu pour CES longueurs seulement,
    toute autre longueur hors grille reste une faute. `personnes` : le nombre de fiches de personne du clip (les
    locuteurs sont numérotés par film, _repliques) ; None = S1, S2… sans trou."""
    if tour is None:
        tour = "latent_avant" in demande
    fautes = []
    noeuds = [(k, nd) for k, nd in sorted((demande.get("graphe") or {}).items())
              if isinstance(nd, dict) and nd.get("class_type") in NOEUDS_H3]
    if not noeuds:
        _faute(fautes, "§1", "aucun nœud H3 dans le graphe", cle="noeud_h3")
    for k, nd in noeuds:
        e = nd.get("inputs") or {}
        texte = str(e.get("prompt") or "")
        clip = k if len(noeuds) > 1 else None
        entrees = _entrees(nd)
        if not texte.strip():
            _faute(fautes, "§1", "invite vide", clip, cle="invite_vide")
            continue
        if nd["class_type"] == NOEUD_REFS:
            if entrees["Picture"] > tour360.IMAGES_MAX:
                _faute(fautes, "§3 bis", "%d images (%d au plus, clés comprises)"
                       % (entrees["Picture"], tour360.IMAGES_MAX), clip, cle="images_max")
            _references(fautes, texte, entrees, tour, clip)
            _sans_carte(fautes, texte, elements, clip)
        else:
            for kind, n in sorted({(m.group(1), int(m.group(2))) for m in _ETIQUETTE.finditer(texte)}):
                if kind != "Picture" or n > entrees["Picture"]:
                    _faute(fautes, "§1", "<%s %d> hors du Ref2VA (%d image(s) clé)"
                           % (kind, n, entrees["Picture"]), clip, cle="etiquette_hors_ref2va")
            _base_en(fautes, texte, entrees["Picture"], clip)
        # Les plans se comptent dans la description (« appears in [Shot 1] », « (from [Shot 1]) » ailleurs) :
        # detailed_description en Ref2VA, integrated_multimodal_description en base-en, sinon tout le texte.
        desc = _description(texte, nd["class_type"] == NOEUD_REFS)
        _plans(fautes, desc, clip)
        _taille_sans_coupe(fautes, desc, clip)
        if nd["class_type"] != NOEUD_REFS and entrees["Picture"]:
            _objet_redecrit(fautes, desc, clip)
        _repliques(fautes, texte, clip, personnes)
        libre = _hors_repliques(texte)
        for nom in noms:
            # mot entier, accents facultatifs (video_h3._motif_nom) : « Leo » n'est pas dans « leopard »
            if nom and re.search(video_h3._motif_nom(str(nom)), libre, re.I):
                _faute(fautes, "§3", "le nom « %s » va jusqu'à H3" % nom, clip, cle="nom")
        if re.search(r"\bdegrees?\b|°|without moving forward", texte, re.I):
            _faute(fautes, "§4", "caméra en degrés ou « without moving forward », pas dans la tournure du guide"
                   + (" (phrase de tour360._invite_clip d'avant le 09/10)" if _DEGRES_TOUR.search(texte) else ""),
                   clip, cle="degres")
        if "length" in e:
            try:
                video_h3.lire_longueur_plan(e["length"])
            except ValueError as exc:
                # seules les longueurs d'aperçu sont excusées ; toute autre longueur hors grille reste une faute
                if apercu and str(e["length"]).strip() in {str(n) for n in tour360_chaine.APERCU["longueurs"]}:
                    _faute(fautes, "§5", "aperçu du tour hors de la grille (tour360_chaine.APERCU %s) : %s (%r images)"
                           % (tour360_chaine.APERCU["longueurs"], exc, e["length"]), clip, ECART_CONNU, cle="longueur")
                else:
                    _faute(fautes, "§5", "%s (%r images)" % (exc, e["length"]), clip, cle="longueur")
    return fautes
