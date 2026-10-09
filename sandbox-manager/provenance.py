"""La provenance d'un clip : de quoi il est fait, en empreintes, écrite à côté de lui.

Idée prise à Director-Studio (08/10, idées seulement, rien copié) : chaque clip garde son graphe ComfyUI,
le texte de son invite, l'empreinte de chaque fichier d'entrée et ses réglages, plus une clé qui les résume.
Deux clips de même clé ont été faits des mêmes choses.

La clé suit la convention de QFlow (dsh3/qflow/qflow/cache.py, `cle`, et hashing.py) sans l'importer :
JSON canonique (clés triées, sans espace, UTF-8), sha256, et chaque partie hachée à part avant la clé.

Pas encore branché : ni app.py ni video_h3.py ne l'appellent.
"""
import hashlib
import json
import os
import time

import tour360_chaine
import video_h3

VERSION = 1
SUFFIXE = ".provenance.json"


def canonique(obj) -> bytes:
    """JSON sans espace, clés triées, UTF-8 : deux objets égaux donnent les mêmes octets (comme QFlow)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def empreinte(obj) -> str:
    return hashlib.sha256(canonique(obj)).hexdigest()


def empreinte_fichier(chemin) -> str:
    h = hashlib.sha256()
    with open(chemin, "rb") as f:
        for bloc in iter(lambda: f.read(1 << 20), b""):
            h.update(bloc)
    return h.hexdigest()


def empreinte_octets(octets: bytes) -> str:
    """La même empreinte qu'empreinte_fichier d'un fichier fait de ces octets (une image reçue en base64)."""
    return hashlib.sha256(octets).hexdigest()


def _est_sha256(valeur) -> bool:
    return isinstance(valeur, str) and len(valeur) == 64 and all(c in "0123456789abcdef" for c in valeur)


def cle_etape(nom, entrees: dict, reglages: dict, version) -> str:
    """La clé d'une étape : `entrees` va de nom à empreinte. Comme `cache.cle` de QFlow, les entrées et les
    réglages sont hachés à part, puis la clé hache le tout."""
    return empreinte({"etape": nom, "entrees": empreinte(entrees), "reglages": empreinte(reglages),
                      "version": version})


def fiche_provenance(graphe_comfy: dict, texte_invite: str, entrees: dict, reglages: dict,
                     empreintes: dict = None, latent_sortie: str = None) -> dict:
    """{graphe, invite, entrees{nom: sha256}, reglages, cle, cree_le[, latent_sortie]}. `entrees` va de nom à
    chemin ; `empreintes` de nom à sha256 déjà calculé (empreinte_octets d'une image reçue en base64) : les deux se
    mêlent dans `entrees`, et la fiche est celle qu'auraient donnée des fichiers des mêmes octets. Un nom dans les
    deux, ou une empreinte qui n'est pas un sha256 hexadécimal minuscule : ValueError.
    `cree_le` (secondes depuis 1970) sert à verifier_suite ; il n'entre pas dans la clé. `latent_sortie` (le latent
    gardé d'un groupe de tour) non plus : comme `sortie`, c'est un produit, pas une entrée."""
    empreintes = empreintes or {}
    for nom, valeur in empreintes.items():
        if nom in entrees:
            raise ValueError("entrée %r donnée deux fois (chemin et empreinte)" % nom)
        if not _est_sha256(valeur):
            raise ValueError("empreinte de %r : pas un sha256 hexadécimal minuscule (%r)" % (nom, valeur))
    sha = {nom: empreinte_fichier(chemin) for nom, chemin in entrees.items()}
    sha.update(empreintes)
    cle = cle_etape("clip_h3", sha, {"graphe": empreinte(graphe_comfy), "invite": texte_invite,
                                     "reglages": reglages}, VERSION)
    fiche = {"graphe": graphe_comfy, "invite": texte_invite, "entrees": sha, "reglages": reglages,
             "cle": cle, "cree_le": time.time()}
    if latent_sortie is not None:
        fiche["latent_sortie"] = latent_sortie
    return fiche


def chemin_fiche(clip) -> str:
    return str(clip) + SUFFIXE


def ecrire_fiche(clip, fiche: dict) -> str:
    """Écrit la fiche à côté du clip (fichier temporaire puis remplacement : jamais une fiche à moitié).
    Si le clip existe, `sortie` = son empreinte, hors de la clé : un clip accepté se rejoue depuis sa fiche,
    et une suite prouve qu'elle part de lui."""
    if os.path.isfile(clip):
        fiche = dict(fiche, sortie=empreinte_fichier(clip))
    chemin = chemin_fiche(clip)
    tmp = chemin + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(fiche, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, chemin)
    return chemin


def lire_fiche(clip):
    try:
        with open(chemin_fiche(clip), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _date(clip, fiche):
    if fiche and isinstance(fiche.get("cree_le"), (int, float)):
        return fiche["cree_le"]
    try:
        return os.path.getmtime(clip)
    except OSError:
        return None


def _longueurs_du_groupe(longueurs) -> list:
    """Un groupe de tour 360° se juge clip par clip, jamais sur son total : 124 + 119 (n - 1) images, ou 119 n après
    un latent, tombe hors de video_h3.LONGUEURS (481 pour 4 clips, 238 pour 2 après un latent). Chaque clip a l'une
    des longueurs d'un clip de tour (tour360_chaine : LONGUEUR_1, LONGUEUR_SUITE, ou celles de l'aperçu)."""
    permises = {tour360_chaine.LONGUEUR_1, tour360_chaine.LONGUEUR_SUITE, *tour360_chaine.APERCU["longueurs"]}
    if not isinstance(longueurs, list) or not longueurs:
        return ["la fiche du groupe source ne dit pas le nombre d'images de ses clips"]
    return ["nombre d'images du clip %d du groupe source : hors des longueurs d'un clip de tour (%r)" % (i, n)
            for i, n in enumerate(longueurs, 1) if n not in permises]


def verifier_suite(source, cible) -> list:
    """Une suite (`cible`) peut-elle reprendre `source` ? Liste des fautes ; vide = oui.
    - la source a une fiche lisible ;
    - elle est antérieure à la cible (fiche de la cible, sinon date du fichier ; cible absente = maintenant) ;
    - son nombre d'images (`reglages.longueur`) est sur la grille 17k+5 du modèle : la règle est
      video_h3.lire_longueur_plan (LONGUEURS), appelée ici, pas recopiée (la grille part de 124 images, bien
      plus que les video_h3.RACCORD_IMAGES du raccord : pas d'autre contrôle de nombre) ;
    - si la cible a une fiche, son entrée « source » porte la `sortie` de la source (elle part bien d'elle) ;
      une fiche de source sans `sortie` (ancienne) est dite telle, rien n'est deviné.
    Règle de branchement (dsh3-14, 08/10) : la fiche d'une suite DOIT lister le clip source lui-même parmi ses
    entrées, sous « source », à côté de raccord.mp4 (fait de ses dernières images, donc d'une autre empreinte) :
    sans lui, rien ne prouve d'où elle part.
    Groupe de tour 360° (09/10) : une cible dont les entrées ont `latent_avant` part du latent gardé de la source ;
    il se compare à `latent_sortie` de la fiche source (absent : dit tel), à la place de la règle « source ». Une
    source `reglages.groupe` se juge sur `reglages.longueurs`, clip par clip (_longueurs_du_groupe)."""
    fautes = []
    fiche = lire_fiche(source)
    if fiche is None:
        return ["la source n'a pas de fiche de provenance (%s)" % chemin_fiche(source)]
    fiche_cible = lire_fiche(cible)
    latent_avant = ((fiche_cible or {}).get("entrees") or {}).get("latent_avant")
    if latent_avant:
        # un groupe de tour 360° part du LATENT gardé du groupe précédent, pas de son mp4 (tour360_chaine)
        if not fiche.get("latent_sortie"):
            fautes.append("la fiche de la source n'a pas de latent_sortie : départ de la cible (latent_avant) non vérifié")
        elif latent_avant != fiche["latent_sortie"]:
            fautes.append("la cible ne part pas du latent de cette source")
    elif fiche_cible is not None:
        if not fiche.get("sortie"):
            fautes.append("la fiche de la source n'a pas de sortie (ancienne fiche) : départ de la cible non vérifié")
        elif (fiche_cible.get("entrees") or {}).get("source") != fiche["sortie"]:
            # sous « source » précisément : la même empreinte sous un autre nom ne dit pas que c'est la source
            fautes.append("la cible ne part pas de cette source")
    avant = _date(source, fiche)
    apres = _date(cible, fiche_cible)
    if apres is None:
        apres = time.time()
    if avant is None or avant >= apres:
        fautes.append("la source n'est pas antérieure à la cible")
    reglages = fiche.get("reglages") or {}
    if reglages.get("groupe") is True:
        fautes.extend(_longueurs_du_groupe(reglages.get("longueurs")))
        return fautes
    n = reglages.get("longueur")
    try:
        n = video_h3.lire_longueur_plan(n)
    except ValueError as exc:
        fautes.append("nombre d'images de la source : %s (%r)" % (exc, n))
    else:
        if n is None:
            fautes.append("la fiche de la source ne dit pas son nombre d'images")
    return fautes
