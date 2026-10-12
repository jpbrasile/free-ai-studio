"""Le chemin de la caméra d'un tour 360° et ses tronçons H3 épinglés, enchaînés par le latent (PLAN 21.6, étape 4
et « Tronçons »). C'est la recette de l'atelier du 06/10 (`scripts/decor360/latent_chaine.py`, tour v3 de 30 s,
« plus de saccades, tout est ok » et « le saut à 17/18 s a disparu », propriétaire) :

- des clips de 5 s ; dans un groupe (4 clips au plus), le 1er part de sa clé épinglée, les suivants du latent du
  précédent (MiniMaxH3MotionContext, 22 images de contexte) ; chaque clip finit sur sa clé épinglée (-1) ;
- une vue EXACTE du panorama épinglée tous les 7,5° (sans elles, H3 invente le chemin, dépasse et revient) ;
- chaque groupe repart d'une clé : la dérive ne s'accumule pas.

Les vues (clés et épingles) sont découpées dans le panorama SUR LA MACHINE de calcul, qui a numpy et Pillow (le
Studio n'en a pas) ; les clips d'un groupe y sont recollés en un seul `video.mp4`.

Caméra (propriétaire, 06/10 : « pour la caméra une liste défilante pour les options ; la durée de 30 s est un
paramètre réglable ») : tour complet à droite ou à gauche, demi-tour, quart de tour, aller-retour sur un angle
choisi. La durée fixe le nombre de clips (5 s chacun), donc la vitesse.
"""
import base64
import json
import math

import video_h3

DUREE_CLIP_S = 5
DUREE_DEFAUT_S = 30
DUREE_MIN_S, DUREE_MAX_S = 10, 120
ECART_PIN = 7.5                    # une vue exacte épinglée tous les 7,5°
PAS_MIN, PAS_MAX = 5.0, 90.0       # degrés par clip de 5 s ; 60 mesuré (tour v3), au-delà de 90 rien de mesuré
PAR_GROUPE_MAX = 4                 # au-delà de ~4 raccords la texture se dégrade (video_h3.PLANS_MAX)
LONGUEUR_1, LONGUEUR_SUITE, CONTEXTE = 124, 141, 22
DEFINITION = "768p"
# aperçu d'évaluation (propriétaire, 08/10 : « a 2s clip that accelerate the 5s at very low resolution ») : mêmes
# clés et mêmes épingles, chaque clip en 2 s au lieu de 5 (la caméra va 2,5 fois plus vite), en 448 × 256
APERCU = {"longueurs": (49, 48 + CONTEXTE), "taille": (448, 256)}
GROUPE_MAISON_S = 1800             # mesuré : groupe de 3 clips en 803,7 s sur la 4090 (tour v3, 06/10)
GROUPE_MODAL_S = 2400

CAMERAS = {
    "tour_droite": {"titre": "Tour complet vers la droite", "angle": 360.0},
    "tour_gauche": {"titre": "Tour complet vers la gauche", "angle": -360.0},
    "demi_tour": {"titre": "Demi-tour vers la droite", "angle": 180.0},
    "quart_de_tour": {"titre": "Quart de tour vers la droite", "angle": 90.0},
    "aller_retour": {"titre": "Aller-retour lent (angle choisi)", "angle": None},
}
CAMERA_DEFAUT = {"camera": "tour_droite", "duree_s": DUREE_DEFAUT_S, "cap_depart": 0.0, "angle": 90.0}


def lire_camera(reglages) -> dict:
    """{camera, duree_s, cap_depart, angle (aller-retour : signé, négatif = vers la gauche)} ; ValueError sinon."""
    if reglages in (None, ""):
        reglages = {}
    if not isinstance(reglages, dict) or set(reglages) - set(CAMERA_DEFAUT):
        raise ValueError("Caméra : camera, duree_s, cap_depart, angle.")
    r = dict(CAMERA_DEFAUT, **reglages)
    if r["camera"] not in CAMERAS:
        raise ValueError("Caméra inconnue : %s." % " ; ".join(c["titre"] for c in CAMERAS.values()))
    try:
        r["duree_s"], r["cap_depart"], r["angle"] = int(r["duree_s"]), float(r["cap_depart"]), float(r["angle"])
    except (TypeError, ValueError):
        raise ValueError("Durée, cap ou angle illisible.") from None
    if not DUREE_MIN_S <= r["duree_s"] <= DUREE_MAX_S:
        raise ValueError("Durée du tour : de %d à %d s." % (DUREE_MIN_S, DUREE_MAX_S))
    if r["camera"] == "aller_retour" and not 15 <= abs(r["angle"]) <= 180:
        raise ValueError("Angle de l'aller-retour : de 15 à 180 degrés (négatif : vers la gauche).")
    r["cap_depart"] = (r["cap_depart"] + 180.0) % 360.0 - 180.0
    chemin(r)                                   # trop vite ou trop lent : refusé ici, avant tout calcul
    return r


def _repartir(n: int) -> list:
    """n clips en groupes de 4 au plus, de tailles égales à un près (6 -> 3 + 3, 5 -> 3 + 2)."""
    g = math.ceil(n / PAR_GROUPE_MAX)
    return [n // g + (1 if i < n % g else 0) for i in range(g)]


def chemin(reglages: dict) -> list:
    """Les groupes de clips : [[{a, b, arret}, ...], ...] ; a, b = caps (degrés) de départ et d'arrivée du clip.
    `arret` : le clip finit une branche (fin du tour, ou demi-tour d'un aller-retour) et ralentit sur sa clé."""
    r = reglages
    n = max(2, round(r["duree_s"] / DUREE_CLIP_S))
    angle = CAMERAS[r["camera"]]["angle"]
    if angle is None:                           # aller-retour : deux branches, demi-tour à une jointure de groupe
        n += n % 2
        branches = [(r["cap_depart"], r["angle"], n // 2), (r["cap_depart"] + r["angle"], -r["angle"], n // 2)]
    else:
        branches = [(r["cap_depart"], angle, n)]
    groupes = []
    for depart, total, clips in branches:
        pas = total / clips
        if abs(pas) > PAS_MAX:
            raise ValueError("Trop rapide : %.0f degrés par clip de 5 s (%d au plus) ; allongez la durée."
                             % (abs(pas), PAS_MAX))
        if abs(pas) < PAS_MIN:
            raise ValueError("Trop lent : %.1f degrés par clip de 5 s (%d au moins) ; raccourcissez la durée."
                             % (abs(pas), PAS_MIN))
        k = 0
        for taille in _repartir(clips):
            groupes.append([{"a": round(depart + pas * (k + j), 3), "b": round(depart + pas * (k + j + 1), 3),
                             "arret": k + j == clips - 1} for j in range(taille)])
            k += taille
    return groupes


def dans(cap: float, a0: float, a1: float) -> bool:
    """Le cap tombe-t-il dans le secteur [a0, a1] (degrés, a1 >= a0, à 360 près) ?"""
    return (cap - a0) % 360.0 <= a1 - a0


def epingles(clip: dict, suite: bool, zones=(), longueurs=(LONGUEUR_1, LONGUEUR_SUITE)) -> dict:
    """{image du clip: cap} des vues exactes entre ses deux clés. Clip de tête : 124 images, image f = f / 123 du
    chemin ; clip enchaîné : 141 images dont 22 de contexte, rendue r = f - 22 -> (r + 1) / 119 du chemin
    (`longueurs` : celles de l'aperçu, APERCU).
    `zones` : [(a0, a1, ecart)] secteurs (caps dont le champ voit quelque chose qui bouge) où une vue exacte
    figerait ce qui bouge : ecart None ou 0 = aucune épingle (un personnage absent du panorama : épinglée, la pièce
    vide l'efface ; peint, ou un feu : épinglés, ils restent figés comme une photo — château, 07/10, même à une
    épingle tous les 22,5°) ; sinon une épingle tous les `ecart` degrés au lieu de ECART_PIN."""
    a, b = clip["a"], clip["b"]
    m = max(1, round(abs(b - a) / ECART_PIN))
    t, r = longueurs[0] - 1, longueurs[1] - CONTEXTE
    coupe = clip.get("coupe_h3")
    if coupe:
        # coupé par H3 (tour360.placer_coupes) : rien avant la coupe (la caméra s'y arrête, sur la place d'un
        # personnage) ni pendant son gros plan ; au retour (`retour`), le pan repart du cadre `vers` jusqu'à la clé
        v, part = coupe["vers"], coupe.get("retour", coupe["part"])
        m = max(1, round(abs(b - v) / ECART_PIN))
        us = [part + (1 - part) * j / m for j in range(1, m)]
        tout = {(round(t * u) if not suite else CONTEXTE + round(r * u) - 1): (j, v + (b - v) * (u - part) / (1 - part))
                for j, u in enumerate(us, 1)}
    elif not suite:
        tout = {round(t * j / m): (j, a + (b - a) * round(t * j / m) / t) for j in range(1, m)}
    else:
        tout = {CONTEXTE + round(r * j / m) - 1: (j, a + (b - a) * round(r * j / m) / r) for j in range(1, m)}
    garde = {}
    for f, (j, cap) in tout.items():
        ecarts = [e for a0, a1, e in zones if dans(cap, a0, a1)]
        if any(not e for e in ecarts):
            continue
        if ecarts:
            pas = max(1, round(max(ecarts) / ECART_PIN))
            # le compte part du départ absolu du tour : les épingles restantes tombent aux mêmes caps d'un clip à
            # l'autre
            if round(cap / ECART_PIN) % pas:
                continue
        garde[f] = cap
    return garde


TRANSITOIRE = 4          # images retirées de chaque côté de la coupe de H3 (le fondu qu'il y laisse)


def image_depart(clip: dict, suite: bool, longueurs=(LONGUEUR_1, LONGUEUR_SUITE)):
    """(image du clip, cap) de l'image épinglée au retour sur le plan large après une coupe de H3 (`coupe_h3` avec
    `depart`) : la première gardée après le transitoire, sur le pan qui repart de `vers` vers la clé d'arrivée (même
    compte qu'`epingles`) ; None sans elle."""
    coupe = clip.get("coupe_h3") or {}
    if not coupe.get("depart"):
        return None
    t, r = longueurs[0] - 1, longueurs[1] - CONTEXTE
    part = coupe.get("retour", coupe["part"])
    debut, fin = (round(t * part), t) if not suite else (CONTEXTE + round(r * part) - 1, CONTEXTE + r - 1)
    f = debut + TRANSITOIRE
    return f, coupe["vers"] + (clip["b"] - coupe["vers"]) * (f - debut) / (fin - debut)


def image_gros_plan(clip: dict, suite: bool, longueurs=(LONGUEUR_1, LONGUEUR_SUITE)):
    """L'image du clip où s'épingle le gros plan du personnage (`coupe_h3` avec `retour`), après le transitoire de
    la première coupe ; None sans gros plan. Comptée depuis `t_s`, le temps que l'invite donne à la coupe."""
    coupe = clip.get("coupe_h3") or {}
    if "retour" not in coupe:
        return None
    return round(coupe["t_s"] * video_h3.IMAGES_PAR_SECONDE) + TRANSITOIRE


_PROPRES = {"10", "12", "13", "14", "15", "16", "17", "18"}


def demande_groupe(clips: list, invites: list, sujets: list, cartes_png: dict, pano_png: bytes, fx: float,
                   graine: int, delai_s: int, zones=(), ref_image_size: str = "match", apercu: bool = False,
                   latent_avant: bytes = None, garder_latent: bool = False, depart_png: bytes = None,
                   gros_plan_png: bytes = None) -> dict:
    """La demande d'un groupe pour le script H3 du Studio : un seul graphe, ses images (cartes), et les vues à
    découper du panorama sur la machine ({nom: cap}). `sujets[i]` : noms des images du clip i (cartes, photos d'un
    personnage), dans l'ordre de ses <Picture N> après les clés. `zones` : voir `epingles`. Un clip dont la clé
    d'arrivée tombe dans une zone sans épingle (`fin` faux) n'a pas d'épingle de fin ; sa clé d'arrivée reste en
    référence si `vue_fin` (personnage peint dans le panorama : la vue le montre à sa place).
    `ref_image_size` : « match » (références réduites à la surface de la vidéo) ou « max » (2048 px de petit côté :
    l'identité la plus fidèle, plusieurs fois plus lent ; nœud MiniMaxH3ReferenceToVideo). `apercu` : APERCU.
    `latent_avant` : le latent gardé du dernier clip du groupe précédent (`garder_latent` de son travail) ; le
    premier clip le prolonge comme un clip de suite (skill h3-syntaxe : enchaîner par le latent, pas d'épingle à
    l'image 0). Coupés sans latent, deux groupes repartaient à pleine vitesse : à-coup à chaque jointure (v9, 08/10)."""
    if not 1 <= len(clips) <= PAR_GROUPE_MAX or not len(clips) == len(invites) == len(sujets):
        raise ValueError("Groupe de clips illisible.")
    longueurs = APERCU["longueurs"] if apercu else (LONGUEUR_1, LONGUEUR_SUITE)
    g, images, vues, vues_depart = {}, {}, {}, {}
    classes = {"MiniMaxH3ReferenceToVideo", "MiniMaxH3AddGuide"}
    precedent = None
    if latent_avant:
        g["40"] = video_h3._n("MiniMaxH3MotionContextLoadLatent", {"latent_path": LATENT_AVANT, "clip_index": 1})
        precedent = "40"
    for i, clip in enumerate(clips):
        p, suite = ("", bool(latent_avant)) if i == 0 else ("bcd"[i - 1], True)
        fin = clip.get("fin", True)
        if not suite and not clip.get("debut", True):
            raise ValueError("Le premier clip d'un groupe part de sa clé épinglée.")
        # `vue_fin` : la vue exacte d'arrivée en référence seulement, sans épingle (rien ne fige ce qui bouge) ; sans
        # elle, un clip sans épingle n'avait aucune image des murs qu'il découvre (château, 07/10)
        cles = ([] if suite else [clip["a"]]) + ([clip["b"]] if fin or clip.get("vue_fin") else [])
        if len(cles) + len(sujets[i]) > 9:
            raise ValueError("Plus de 9 images pour un clip.")
        g2 = video_h3.graphe("references", invites[i], longueurs[1] if suite else longueurs[0], graine,
                             len(cles) + len(sujets[i]), DEFINITION)
        g2["10"]["inputs"]["ref_image_size"] = ref_image_size
        if apercu:
            g2["10"]["inputs"].update(zip(("width", "height"), APERCU["taille"]))
        propres = {k for k in g2 if k in _PROPRES or k.startswith("6")}

        def renomme(v, p=p, propres=propres):
            return [p + v[0], v[1]] if isinstance(v, list) and len(v) == 2 and v[0] in propres else v
        for k, nd in g2.items():
            if k in propres:
                nd = json.loads(json.dumps(nd))
                nd["inputs"] = {a: renomme(v) for a, v in nd["inputs"].items()}
                if nd["class_type"] == "LoadImage":
                    nd["inputs"]["image"] = p + "_" + nd["inputs"]["image"]
                g[p + k] = nd
            elif i == 0:
                g[k] = nd
        noms = [p + "_ref_%d.png" % j for j in range(len(cles) + len(sujets[i]))]
        for nom, cap in zip(noms, cles):
            vues[nom] = cap
        for nom, carte in zip(noms[len(cles):], sujets[i]):
            images[nom] = base64.b64encode(cartes_png[carte]).decode()

        def guide(nom, depart, image, frame, p=p):
            g[nom] = video_h3._n("MiniMaxH3AddGuide", {"positive": [depart, 0], "vae": ["4", 0],
                                                      "latent": [p + "10", 1], "image": image, "frame_idx": frame})
            return nom
        tete = p + "10"
        if not suite:
            tete = guide("11", tete, ["60", 0], 0)
        pins = epingles(clip, suite, zones, longueurs)
        depart = image_depart(clip, suite, longueurs) if depart_png else None
        if depart:
            # l'image d'après la coupe, personnage compris (tour360.Tour._peindre_arret) : la vue exacte de son
            # panorama, découpée sur la machine comme les autres (le Studio n'a pas NumPy)
            pins.pop(depart[0], None)
            nom = p + "_depart.png"
            vues_depart[nom] = depart[1]
            g[p + "v0"] = video_h3._n("LoadImage", {"image": nom})
            tete = guide(p + "e0", tete, [p + "v0", 0], depart[0])
        f_gros = image_gros_plan(clip, suite, longueurs) if gros_plan_png else None
        if f_gros is not None:
            # le gros plan du personnage (tour360.Tour._gros_plan), épinglé après la première coupe : sans image,
            # H3 lissait la coupe en pan continu (v13c, 08/10) ; épinglée, il coupe (v14b)
            pins.pop(f_gros, None)
            nom = p + "_gros_plan.png"
            images[nom] = base64.b64encode(gros_plan_png).decode()
            g[p + "vg"] = video_h3._n("LoadImage", {"image": nom})
            tete = guide(p + "eg", tete, [p + "vg", 0], f_gros)
        for j, (f, cap) in enumerate(sorted(pins.items()), 1):
            vues[p + "_pin_%d.png" % j] = cap
            g[p + "v%d" % j] = video_h3._n("LoadImage", {"image": p + "_pin_%d.png" % j})
            tete = guide(p + "e%d" % j, tete, [p + "v%d" % j, 0], f)
        if fin:
            tete = guide(p + "19", tete, [p + ("60" if suite else "61"), 0], -1)
        if suite:
            g[p + "31"] = video_h3._n("MiniMaxH3MotionContext", {
                "conditioning": [tete, 0], "vae": ["4", 0], "latent": [p + "10", 1],
                "context_length": video_h3.CONTEXTE_IMAGES, "audio_context_length": video_h3.CONTEXTE_SON,
                "context_latent": [precedent, 0]})
            tete = p + "31"
            g[p + "32"] = video_h3._n("MiniMaxH3MotionContextTrim", {
                "images": [p + "15", 0], "audio": [p + "16", 0], "trim_frames": [p + "31", 1],
                "fps": float(video_h3.IMAGES_PAR_SECONDE)})
            g[p + "17"]["inputs"].update({"images": [p + "32", 0], "audio": [p + "32", 1]})
            classes |= {"MiniMaxH3MotionContext", "MiniMaxH3MotionContextTrim"}
        g[p + "13"]["inputs"]["conditioning"] = [tete, 0]
        g[p + "18"]["inputs"]["filename_prefix"] = "h3/clip_%d" % (i + 1)
        precedent = p + "14"
    if garder_latent:
        g["41"] = video_h3._n("MiniMaxH3MotionContextSaveLatent", {
            "latent": [precedent, 0], "filename_prefix": "h3_context/clip", "clip_index": 1})
    classes |= {nd["class_type"] for nd in g.values()}
    suite_1 = bool(latent_avant)
    return {"mode": "references", "graphe": g, "classes": sorted(classes), "images": images, "sons": {},
            "latent_avant": base64.b64encode(latent_avant).decode() if latent_avant else "",
            "garder_latent": bool(garder_latent),
            "fichiers": list(video_h3.fichiers_du_mode("references")), "base_poids": video_h3.POINT_DE_MONTAGE,
            "comfy": video_h3.DOSSIER_COMFY, "comfy_version": video_h3.COMFY_VERSION, "coupe_s": 0.0,
            "delai_s": delai_s, "longueur": (longueurs[1] - CONTEXTE if suite_1 else longueurs[0])
                                             + (len(clips) - 1) * (longueurs[1] - CONTEXTE),
            "graine": graine,
            # pour la fiche de provenance du groupe (W3) : une invite et un nombre d'images par clip, dans l'ordre
            "invites": list(invites),
            "longueurs": [longueurs[1] if i or suite_1 else longueurs[0] for i in range(len(clips))],
            "vues": {"pano": base64.b64encode(pano_png).decode(), "fx": fx, "l": 1344, "h": 768, "caps": vues,
                     **({"depart": base64.b64encode(depart_png).decode(), "caps_depart": vues_depart}
                        if vues_depart else {})},
            "assembler": True}


# Avant l'écriture des images dans ComfyUI : les vues exactes du panorama (même échantillonnage que
# tour360_pano.vue, qui a fait les clés du tour) ; `depart` : celles du panorama où le personnage est peint là où il
# s'arrête (image d'après une coupe).
_VUES = r'''
if D.get("vues"):
    import io
    import math as _m
    import numpy as np
    from PIL import Image

    def _lire(cle):
        return np.asarray(Image.open(io.BytesIO(base64.b64decode(D["vues"][cle]))).convert("RGB")).astype(np.float32)

    def _vue(cap, _p, fx=D["vues"]["fx"], l=D["vues"]["l"], h=D["vues"]["h"]):
        hp, lp = _p.shape[:2]
        x, y = np.meshgrid((np.arange(l) - l / 2 + 0.5) / fx, (np.arange(h) - h / 2 + 0.5) / fx)
        c, s = _m.cos(_m.radians(cap)), _m.sin(_m.radians(cap))
        X, Z = x * c + s, -x * s + c
        u = (np.arctan2(X, Z) / (2 * np.pi) + 0.5) * lp - 0.5
        v = np.clip((0.5 - np.arctan2(-y, np.hypot(X, Z)) / np.pi) * hp - 0.5, 0, hp - 1.001)
        u0, v0 = np.floor(u).astype(int), np.floor(v).astype(int)
        du, dv = (u - u0)[..., None], (v - v0)[..., None]
        u1, u0, v1 = (u0 + 1) % lp, u0 % lp, np.clip(v0 + 1, 0, hp - 1)
        r = (_p[v0, u0] * (1 - du) + _p[v0, u1] * du) * (1 - dv) + (_p[v1, u0] * (1 - du) + _p[v1, u1] * du) * dv
        return r.clip(0, 255).astype(np.uint8)

    for _cle, _caps in (("pano", "caps"), ("depart", "caps_depart")):
        if not D["vues"].get(_caps):
            continue
        _p = _lire(_cle)
        for _nom, _cap in D["vues"][_caps].items():
            _t = io.BytesIO()
            Image.fromarray(_vue(_cap, _p)).save(_t, format="PNG")
            D["images"][_nom] = base64.b64encode(_t.getvalue()).decode()
        del _p
'''

# Les clips du groupe, recollés tels quels (même graphe, même codec) en un seul film.
_ASSEMBLER = r'''if D.get("assembler"):
    Path("/tmp/clips.txt").write_text("".join("file '%s'\n" % c for c in clips))
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", "/tmp/clips.txt",
                        "-c", "copy", str(OUT / "video.mp4")], capture_output=True, text=True)
    if r.returncode:
        echouer(9, "COUPE_ECHOUEE", r.stderr)
else:
    shutil.copyfile(clips[-1], OUT / "video.mp4")
if D.get("garder_latent"):
    _l = sorted(Path("/tmp/sortie/h3_context").glob("clip_*.safetensors"))
    if _l:
        shutil.copyfile(_l[-1], OUT / LATENT_FICHIER)
    elif D.get("latent_facultatif"):
        # un plan de film (video_h3.garder_latent_relais) : réussi quand même, sa suite partira par le raccord
        print("LATENT_NON_GARDE", file=sys.stderr)
    else:
        echouer(9, "LATENT_NON_GARDE", "Le latent du dernier clip n'a pas été écrit : le groupe suivant ne peut pas "
                "le prolonger.")'''

# Le latent du groupe précédent, dans le dossier de sortie de ComfyUI (le nœud de chargement n'en lit pas d'autre),
# après qu'il a été vidé.
_LATENT = r'''if D.get("latent_avant"):
    Path("/tmp/sortie", LATENT_AVANT).parent.mkdir(parents=True, exist_ok=True)
    Path("/tmp/sortie", LATENT_AVANT).write_bytes(base64.b64decode(D["latent_avant"]))
'''

LATENT_FICHIER = "contexte_latent.safetensors"      # artefact du travail d'un groupe suivi d'un groupe lié
LATENT_AVANT = "h3_context_avant/groupe.safetensors"
_ANCRE_VUES = '(COMFY / "input").mkdir(exist_ok=True)\n'
_ANCRE_FIN = 'else:\n    shutil.copyfile(clips[-1], OUT / "video.mp4")'
_ANCRE_SORTIE = 'shutil.rmtree("/tmp/sortie", ignore_errors=True)\n'


def relaye(script: str) -> bool:
    """Le script vient de construire_script (il écrit ou rend un latent) : la machine louée a besoin du nœud
    Motion-Context (app.run_video_h3, plan de film relayé par le latent, V3)."""
    return ("LATENT_FICHIER, LATENT_AVANT = %r, %r\n" % (LATENT_FICHIER, LATENT_AVANT)) in script


def construire_script(demande: dict) -> str:
    script = video_h3.construire_script(demande)
    if script.count(_ANCRE_VUES) != 1 or script.count(_ANCRE_FIN) != 1 or script.count(_ANCRE_SORTIE) != 1:
        raise RuntimeError("Le script H3 du Studio a changé : tour360_chaine.construire_script à revoir.")
    script = script.replace(_ANCRE_VUES, _VUES + _ANCRE_VUES)
    noms = "LATENT_FICHIER, LATENT_AVANT = %r, %r\n" % (LATENT_FICHIER, LATENT_AVANT)
    script = script.replace(_ANCRE_SORTIE, _ANCRE_SORTIE + noms + _LATENT)
    # « if D["coupe_s"] > 0: … else: copie du dernier clip » -> « … elif assembler … »
    return script.replace(_ANCRE_FIN, "el" + _ASSEMBLER)
