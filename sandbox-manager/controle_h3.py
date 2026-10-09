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

Pas encore branché : ni app.py ni video_h3.py ne l'appellent.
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
# La phrase en degrés écrite par tour360._invite_clip (définition des clés de fin et de la vue de fin).
_DEGRES_TOUR = re.compile(r"after the camera has turned about \d+ degrees")


def _faute(fautes, regle, quoi, clip=None, niveau=FAUTE):
    fautes.append({"regle": regle, "quoi": quoi if clip is None else "clip %s : %s" % (clip, quoi),
                   "niveau": niveau})


def bloquantes(fautes) -> list:
    return [f for f in fautes if f.get("niveau") == FAUTE]


def _base_en(fautes, texte, images, clip):
    """§2 : ligne d'alignement (si une image clé), une ligne vide, puis les trois champs dans l'ordre."""
    lignes = texte.strip().split("\n")
    if images:
        if not _ALIGNEMENT.match(lignes[0]) or len(lignes) < 2 or lignes[1].strip():
            _faute(fautes, "§2", "pas de ligne d'alignement de base-en suivie d'une ligne vide", clip, ECART_CONNU)
    vus = [m.group(1) for m in re.finditer(r"^(%s):" % "|".join(CHAMPS_BASE), texte, re.M)]
    if vus != list(CHAMPS_BASE):
        _faute(fautes, "§2", "champs de base-en %s au lieu de %s" % (vus or "absents", ", ".join(CHAMPS_BASE)),
               clip, ECART_CONNU)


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
            _faute(fautes, "§2", "[Shot %d] vient en %de position" % (n, k), clip)
        if n == 1 and m.group(2):
            _faute(fautes, "§2", "[Shot 1] porte une date", clip)
        if n > 1:
            if not m.group(2):
                _faute(fautes, "§2", "[Shot %d] sans « At mm:ss.sss »" % n, clip)
                continue
            t = int(m.group(3)) * 60 + float(m.group(4))
            if avant is not None and t <= avant:
                _faute(fautes, "§2", "[Shot %d] à %.3f s, pas après le plan d'avant" % (n, t), clip)
            avant = t


def _repliques(fautes, texte, clip):
    """§5 : <d>[Langue] …</d> fermées, locuteurs S1, S2… sans trou."""
    if texte.count("<d>") != texte.count("</d>"):
        _faute(fautes, "§5", "<d> et </d> en nombre différent", clip)
    for m in video_h3._REPLIQUE_D.finditer(texte):
        if not re.match(r"<d>\s*\[[^\]]+\]", m.group(1)):
            _faute(fautes, "§5", "réplique sans [Langue] : %s" % m.group(1)[:60], clip)
    ids = sorted({int(s.strip()[1:]) for m in _LOCUTEUR.finditer(texte) for s in m.group(1).split(",")})
    if ids and ids != list(range(1, len(ids) + 1)):
        _faute(fautes, "§5", "identifiants de locuteur %s : attendu S1 à S%d sans trou"
               % (", ".join("S%d" % i for i in ids), len(ids)), clip)


def _references(fautes, texte, entrees, tour, clip):
    """§3 : les six sections du Ref2VA et leurs étiquettes."""
    s, ordre = _sections(texte)
    manque = [n for n in SECTIONS if n not in s]
    if manque:
        _faute(fautes, "§3", "section(s) absente(s) : %s" % ", ".join(manque), clip)
    if [n for n in ordre if n in SECTIONS] != [n for n in SECTIONS if n in ordre]:
        _faute(fautes, "§3", "sections dans le désordre : %s" % ", ".join(ordre), clip)
    defs = s.get("subject_definitions", "")
    reste = "\n".join(v for k, v in s.items() if k != "subject_definitions")
    definies = {(m.group(1), int(m.group(2))) for m in _ETIQUETTE.finditer(defs)}
    propres = {(m.group(1), int(m.group(2))) for m in re.finditer(r"^<(\w+) (\d+)> is\b", defs, re.M)}
    for kind, n in sorted({(m.group(1), int(m.group(2))) for m in _ETIQUETTE.finditer(reste)} - definies):
        _faute(fautes, "§3", "<%s %d> utilisée sans définition" % (kind, n), clip)
    for kind, n in sorted(e for e in propres if e[0] == "Subject"):
        if "<Subject %d>" % n not in s.get("detailed_description", ""):
            _faute(fautes, "§3", "<Subject %d> définie mais absente de detailed_description" % n, clip)
    for kind, n in sorted(definies | {(m.group(1), int(m.group(2))) for m in _ETIQUETTE.finditer(reste)}):
        if kind in entrees and n > entrees[kind]:
            _faute(fautes, "§3", "<%s %d> mais %d %s reçue(s) par le nœud" % (kind, n, entrees[kind], kind), clip)
    for m in re.finditer(r"^<Subject (\d+)> is (A|An|The) ", defs, re.M):
        _faute(fautes, "§3", "<Subject %s> is %s : article en minuscule après « is »" % m.groups(), clip)
    resume = s.get("summary", "")
    tete = re.match(r"\[([^\]]+)\]", resume)
    if "summary" in s and (not tete or any(t.strip() not in TACHES for t in tete.group(1).split("+"))):
        _faute(fautes, "§3", "summary sans préfixe de tâche du guide : %s" % resume[:60], clip)
    garde = s.get("retention_analysis", "")
    for kind, n in sorted(propres):
        lignes = re.findall(r"^<%s %d> \([^)]*\): (\w+)" % (kind, n), garde, re.M)
        permis = MARQUEURS_SON if kind == "Audio" else MARQUEURS_IMAGE
        if len(lignes) != 1 or lignes[0] not in permis:
            _faute(fautes, "§3", "retention_analysis : <%s %d> doit avoir une ligne et un marqueur parmi %s"
                   % (kind, n, ", ".join(permis)), clip)
    desc = s.get("detailed_description", "")
    mots = len(_hors_repliques(desc).split())
    if desc and not MOTS_MIN <= mots <= MOTS_MAX:
        _faute(fautes, "§3", "detailed_description de %d mots (%d à %d)" % (mots, MOTS_MIN, MOTS_MAX), clip)
    if re.search(r"the people keep moving(?![^.;]*without walking)", desc, re.I):
        _faute(fautes, "§3", "« the people keep moving » sans « without walking »", clip)
    son = s.get("overall_soundscape", "")
    if "overall_soundscape" in s:
        if son != "N/A" and tour360.FOND_CONTINU.search(son):
            _faute(fautes, "§5", "overall_soundscape demande un fond continu : « %s »"
                   % tour360.FOND_CONTINU.search(son).group(0), clip)
        phrases = [p for p in re.split(r"(?<=[.!?])\s+", son) if p.strip()]
        if son != "N/A" and not 1 <= len(phrases) <= PHRASES_SON_MAX:
            _faute(fautes, "§5", "overall_soundscape en %d phrases (1 à %d)" % (len(phrases), PHRASES_SON_MAX),
                   clip)
    if tour and "non_diegetic_music" in s and s["non_diegetic_music"] != "N/A":
        _faute(fautes, "§5", "non_diegetic_music doit rester N/A dans un tour", clip)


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
            _faute(fautes, "§3 bis", "« %s » nommé sans carte ni image dans ce clip : H3 l'invente" % mot, clip)


def controler(demande: dict, noms=(), tour=None, elements=(), apercu=False) -> list:
    """[{regle: "§x", quoi, niveau}] ; liste vide = rien à redire. `noms` : les noms des fiches (aucun ne va à H3) ;
    `tour` : None = deviné (une demande de tour360_chaine porte `latent_avant`) ; `elements` : [{nom, image}] du
    clip (`elements_du_plan`), en Ref2VA chacun nommé sans image est une faute ; `apercu` : un aperçu du tour, dont
    les longueurs (tour360_chaine.APERCU) sont hors de la grille 17k+5 : écart connu pour CES longueurs seulement,
    toute autre longueur hors grille reste une faute."""
    if tour is None:
        tour = "latent_avant" in demande
    fautes = []
    noeuds = [(k, nd) for k, nd in sorted((demande.get("graphe") or {}).items())
              if isinstance(nd, dict) and nd.get("class_type") in NOEUDS_H3]
    if not noeuds:
        _faute(fautes, "§1", "aucun nœud H3 dans le graphe")
    for k, nd in noeuds:
        e = nd.get("inputs") or {}
        texte = str(e.get("prompt") or "")
        clip = k if len(noeuds) > 1 else None
        entrees = _entrees(nd)
        if not texte.strip():
            _faute(fautes, "§1", "invite vide", clip)
            continue
        if nd["class_type"] == NOEUD_REFS:
            if entrees["Picture"] > tour360.IMAGES_MAX:
                _faute(fautes, "§3 bis", "%d images (%d au plus, clés comprises)"
                       % (entrees["Picture"], tour360.IMAGES_MAX), clip)
            _references(fautes, texte, entrees, tour, clip)
            _sans_carte(fautes, texte, elements, clip)
        else:
            for kind, n in sorted({(m.group(1), int(m.group(2))) for m in _ETIQUETTE.finditer(texte)}):
                if kind != "Picture" or n > entrees["Picture"]:
                    _faute(fautes, "§1", "<%s %d> hors du Ref2VA (%d image(s) clé)"
                           % (kind, n, entrees["Picture"]), clip)
            _base_en(fautes, texte, entrees["Picture"], clip)
        # Les plans se comptent dans la description (« appears in [Shot 1] », « (from [Shot 1]) » ailleurs) :
        # detailed_description en Ref2VA, integrated_multimodal_description en base-en, sinon tout le texte.
        if nd["class_type"] == NOEUD_REFS:
            _plans(fautes, _sections(texte)[0].get("detailed_description", ""), clip)
        else:
            m = re.search(r"^integrated_multimodal_description:(.*?)(?=^overall_soundscape:|^non_diegetic_music:|\Z)",
                          texte, re.M | re.S)
            _plans(fautes, m.group(1) if m else texte, clip)
        _repliques(fautes, texte, clip)
        libre = _hors_repliques(texte)
        for nom in noms:
            # mot entier, accents facultatifs (video_h3._motif_nom) : « Leo » n'est pas dans « leopard »
            if nom and re.search(video_h3._motif_nom(str(nom)), libre, re.I):
                _faute(fautes, "§3", "le nom « %s » va jusqu'à H3" % nom, clip)
        if re.search(r"\bdegrees?\b|°|without moving forward", texte, re.I):
            _faute(fautes, "§4", "caméra en degrés ou « without moving forward », pas dans la tournure du guide"
                   + (" (phrase de tour360._invite_clip)" if _DEGRES_TOUR.search(texte) else ""), clip)
        if "length" in e:
            try:
                video_h3.lire_longueur_plan(e["length"])
            except ValueError as exc:
                # seules les longueurs d'aperçu sont excusées ; toute autre longueur hors grille reste une faute
                if apercu and str(e["length"]).strip() in {str(n) for n in tour360_chaine.APERCU["longueurs"]}:
                    _faute(fautes, "§5", "aperçu du tour hors de la grille (tour360_chaine.APERCU %s) : %s (%r images)"
                           % (tour360_chaine.APERCU["longueurs"], exc, e["length"]), clip, ECART_CONNU)
                else:
                    _faute(fautes, "§5", "%s (%r images)" % (exc, e["length"]), clip)
    return fautes
