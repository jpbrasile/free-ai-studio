"""La garde « sans progrès », généralisée : arrêter de payer un essai qui sera refusé pour la même raison.

Aujourd'hui, deux gardes à part : tour360.meme_refus (le gros plan : deux fois la même raison, mot pour mot) et
film_auto, au maître seulement (`routage` : les mêmes `quoi` du juge, mot pour mot). Le juge se répète rarement
mot pour mot (« Oscar ne monte pas l'escalier en colimaçon, il marche au sol à côté » puis « Oscar ne monte pas les
marches de l'escalier… ») : ici on compare la FAMILLE de chaque faute (doublon, téléportation, apparence…), sans
ses chiffres (images, secondes, graines), et l'ensemble des fautes d'un verdict.

Une tentative : {objet, verdict ("ok" ou autre), defauts | causes | raison, entree?}. `objet` dit ce qui est
rejoué (un plan, une image de départ, un gros plan) ; `entree` est l'empreinte de ce qui a été envoyé, au mieux
provenance.cle_etape. Une entrée changée remet le compte à zéro seulement si les deux tentatives la portent :
sans `entree`, rien ne dit qu'elle a changé.

Pas encore branché : ni app.py, ni film_auto.py, ni tour360.py ne l'appellent.
"""
import re
import unicodedata

# Par priorité : la première famille qui va l'emporte (« doubles géants et transparents » : fantôme, pas doublon).
FAMILLES = (
    ("replique", r"aucune replique ecrite"),
    ("coupe_manquante", r"n'a pas fait la coupe"),
    ("apparence", r"conforme|ne correspond pas|ne respecte pas l'image|image de reference|\bau lieu du? (vieux|robot)"),
    ("fantome", r"surimpression|transparen|translucide|fantom|double exposition|incrust|superposition"),
    ("doublon", r"\bdouble\b|dedoubl|deux (exemplaires|occurrences)|\bclone|second(e)? \w+( \w+)? identique|"
                r"(second|troisieme) (robot|couvercle|personnage)|seconde capsule|en deux exemplaires"),
    # avant « saut » : « Saut brutal de cadrage et de décor » est une coupe (d3e2bf, plan 1) ; « Changement brusque
    # de plan et saut de position » aussi (d151, plan 2)
    ("coupe_imprevue", r"\bcoupe\b|coupure|changement (\w+ )?de plan|\bcut\b|de cadrage"),
    ("saut", r"teleport|saute|saut brutal|change(nt)? (brusquement|continuellement) de position|en boucle|"
             r"recommence|repete sa"),
    ("lumiere", r"s'eclaircit|halo|lumiere qui bave"),
    ("apparition", r"apparai\w* (soudain|brusque)|apparition"),
    ("disparition", r"dispar"),
    # l'état d'un objet, avant « action » : « La lanterne est allumée au lieu d'être éteinte » et « … allumée alors
    # que la consigne stipule qu'elle doit être éteinte » sont la même faute (d151, plan 2)
    ("etat", r"allum|etein|endormi|eveille"),
    ("action",r"\bne \w+ pas\b|\bn'\w+ (pas|jamais)\b|au lieu d|deja "),
)
_FAMILLES = [(nom, re.compile(motif)) for nom, motif in FAMILLES]
_CHIFFRES = re.compile(r"\d+(?:[.,:]\d+)*\s*(?:%|s\b)?")
_VIDES = {"image", "images", "plan", "graine", "seconde", "secondes", "entre", "dans", "avec", "pour", "sans", "elle",
          "il", "est", "sont", "une", "des", "les", "la", "le", "de", "du", "et", "au", "aux", "en", "puis", "qui",
          "que", "sur", "a", "l", "d", "un", "s", "se", "pas", "ne"}


def _plat(texte) -> str:
    t = unicodedata.normalize("NFKD", str(texte or "").casefold())
    return "".join(c for c in t if not unicodedata.combining(c)).replace("’", "'")


def normaliser(raison) -> str:
    """Une clé comparable pour UNE faute : « famille:<nom> » si une famille la reconnaît, sinon ses mots pleins
    (tronqués à 5 lettres, triés), sans chiffres. Le détail après « : » est retiré par tour360.motif_refus."""
    import tour360          # à l'usage : tour360 pourra importer ce module sans boucle
    motif = _CHIFFRES.sub(" ", _plat(tour360.motif_refus(raison)))
    # la famille se cherche dans le motif, puis dans la phrase entière : « Personnage : le vieux gardien … est
    # présent en double » n'a que « Personnage » avant les deux-points (d151)
    for texte in (motif, _CHIFFRES.sub(" ", _plat(raison))):
        for nom, m in _FAMILLES:
            if m.search(texte):
                return "famille:" + nom
    mots =sorted({w[:5] for w in re.findall(r"[a-z]+", motif) if w not in _VIDES and len(w) > 2})
    return "mots:" + " ".join(mots)


def cle_tentative(t: dict) -> frozenset:
    """L'ensemble des fautes d'un verdict : `defauts` (texte ou {quoi}), sinon `causes`, sinon `raison`."""
    if t.get("verdict") == "ok":
        return frozenset()
    for champ in ("defauts", "causes"):
        liste = t.get(champ)
        if liste:
            return frozenset(normaliser(d.get("quoi") if isinstance(d, dict) else d) for d in liste)
    return frozenset([normaliser(t["raison"])]) if t.get("raison") else frozenset()


def garde(tentatives: list, n: int = 2):
    """None, ou la raison d'arrêter : sur l'objet de la dernière tentative, ses n dernières tentatives sont refusées
    avec le même ensemble de fautes, et aucune n'a d'entrée différente de la précédente."""
    if not tentatives or n < 1:
        return None
    objet = tentatives[-1].get("objet")
    suite = [t for t in tentatives if t.get("objet") == objet][-n:]
    if len(suite) < n:
        return None
    cles = [cle_tentative(t) for t in suite]
    if not cles[0] or any(c != cles[0] for c in cles):
        return None
    for a, b in zip(suite, suite[1:]):
        if a.get("entree") and b.get("entree") and a["entree"] != b["entree"]:
            return None
    return "même refus %d fois de suite sur %s, sans changement d'entrée : %s" % (
        n, objet, ", ".join(sorted(cles[0])))
