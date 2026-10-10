"""Le tour 360° d'un décor, fait seul (propriétaire, 06/10 : « adapt studio to automate that »).

La recette d'atelier de docs/DECOR_360.md (étape 7), sans main, depuis une fiche « décor » :
  consigne   le chat regarde la photo du décor et écrit la consigne du panorama (ce que la photo ne montre pas) ;
  panorama   une carte louée (tour360_pano.py) : MoGe-3 mesure la pièce, la boîte guide Qwen-Image 2.1 + Union,
             SeedVR2, la photo recollée ; les images clés du tour découpées dans ce SEUL panorama, tous les PAS degrés ;
  cartes     les cartes d'identité des éléments : le chat voit les images clés et nomme chaque élément (meuble,
             ouverture, mur nu) avec sa place dans chaque vue ; l'azimut en est tiré ;
  troncons   (PLAN 21.6 étape 4, recette du tour v3 de l'atelier, tour360_chaine) le chemin de la caméra choisi
             (tour, demi-tour, quart de tour, aller-retour ; durée réglable) en clips de 5 s, Ref2VA : chaque élément
             croisé est un <Subject N> défini par sa carte ; une vue exacte du panorama épinglée tous les 7,5° ; les
             clips d'un groupe (4 au plus) enchaînés par le latent, un travail H3 par groupe ;
  montage    les groupes bout à bout, un même fond sonore (`lieux`) ;
  finition   (PLAN 21.6 étape 5, atelier du 06/10 : « plus de saccades, tout est ok ») la 4K d'abord
             (/video-h3/finaliser), la musique (/chanson/creer puis /video-h3/musique), puis 60 images/s à pas
             réguliers (/video-h3/fluidifier, mouvement mesuré sur le montage d'avant la 4K : une 4K efface la
             texture d'un mur nu), puis l'AV1 (/video-h3/compresser). Chaque morceau est optionnel ; la musique
             qui échoue n'arrête pas le tour (le film reste sans musique, l'état le dit).
Chaque étape écrit l'état ; une reprise saute les étapes faites (comme film_auto).

PLAN 21.6 étapes 1 à 3 (06/10) : entre la consigne et le panorama,
  mesure     MoGe-3 seul (tour360_pano, mode « mesure ») : la pièce, la caméra, les points ; ici si le tour est
             « ici », chez Modal sinon ;
  plan       le chat propose le plan au sol (plan_piece : ce que la photo montre, par cadres mesurés ; le reste,
             imaginé) ; le tour ATTEND (statut « plan_a_valider ») : le client le retouche en écrivant
             (retoucher_plan), puis le valide (valider_plan) ; le panorama ne part qu'après (seule la mesure,
             gratuite ici, coûte une L4 de quelques minutes chez Modal quand le tour n'est pas « ici ») ;
puis le panorama dessine la maquette PAR PARTIES du plan, et les cartes en sont calculées (le chat n'a écrit que
les descriptions).
"""
import base64
import hashlib
import json
import math
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import Callable

import agrandir
import flux
import plan_piece
import retouche_qwen as rq
import tour360_chaine as chaine
import tour360_composite as tc      # NumPy et Pillow seuls à l'import (requirements.txt, 08/10) ; torch là-bas
import video_h3

GPU = "A100-80GB"         # celle de l'atelier (maquette4_modal) : Qwen 2.1 + Union à 2048×1024, puis SeedVR2
MEMOIRE_MB = 65536
COEURS = 8.0
DUREE_MAX_S = 2400
PAQUETS = video_h3.PAQUETS_POIDS
PAS_PERMIS = (30, 45)     # 45 : 8 tronçons ; 30 : 12, plus sûr sur un mur nu (06/10, tronçon 6 : une pièce inventée)
PAS = 45                  # écart des images clés que le chat regarde pour les cartes (pas celui des clips)
GRAINE = 11
RESOLUTION = 1440         # -> latent 2048×1024 pour l'image 2:1
MOGE_DEPOT = "git+https://github.com/microsoft/MoGe.git@74fbce054ebed49800de42d0ad0e83495065719a"
MOGE_MODELE = "Ruicheng/moge-3-vitl"
# La mesure seule (PLAN 21.6 étape 1, MoGe-3 : ~20 s et 2,5 Go de carte, 05/10) : ici, la carte de cet ordinateur
# lit les poids sur /poids (le bac à sable n'a pas Internet) ; chez Modal, une L4 suffit.
MOGE_MAISON = "/poids/moge-3-vitl/model.pt"
GPU_MESURE = "L4"
MEMOIRE_MESURE_MB = 16384
COEURS_MESURE = 4.0
DUREE_MESURE_S = 900
# Le décor exact (M15, tour360_composite) : Mask R-CNN veut torch, absent de l'image du Studio. Ici, la carte de cet
# ordinateur par sa file ; chez Modal, l'image de la mesure (déjà construite) sur une L4. 08/10, atelier : 159 images
# en 244 s sur 32 cœurs, tout sur le processeur ; un tour de 30 s (720 images) en ferait ~18 min, d'où une heure.
GPU_COMPOSITE = GPU_MESURE
# 720 images de H3 en octets : 2,2 Go ; les masques du personnage en float32 : 3 Go, deux fois au pic (calcul)
MEMOIRE_COMPOSITE_MB = 32768
COEURS_COMPOSITE = 4.0
DUREE_COMPOSITE_S = 3600
T8 = ("https://github.com/T8mars/Comfyui-Qwen-Image-2.1-Fun-Controlnet-Union-T8",
      "01f084ccde2f2a262529b6e7b5504df9ea36a0b7")
UNION = ("Qwen-Image-2.1-Fun-Controlnet-Union-ComfyUI.safetensors", "t8star/Qwen-Image-2.1-Fun-Controlnet-Union-Comfy",
         "199bd863c41b5401e3c9bbc2b1bd4b62f468229c")
ATTENTE_PAS_S = 15
ATTENTE_MAX_S = 3 * 3600
CARTES_MAX = 24
# La finition (PLAN 21.6 étape 5). La musique : YuE2 + LoRA instrumentale chez Modal (~0,04 $ mesuré le 06/10).
FINITION_DEFAUT = {"4k": True, "musique": "instrumental ambient, soft piano and warm strings, slow tempo",
                   "fluide": True, "compresser": True}
APERCU_FINITION = {"4k": False, "musique": "", "fluide": False}   # un aperçu (tour360_chaine.APERCU) : rien après
MUSIQUE_VOLUME = 0.6
MUSIQUE_FONDU_S = 1.5
DESCRIPTION_MAX = 220

# Une image clé : 1344 × 768 (tour360_pano.VUE_L/VUE_H) ; sa focale est dans geometrie.json (fx_vue).
VUE_L, VUE_H = 1344, 768


def commandes() -> tuple:
    """ComfyUI (celui de H3), le nœud Union de T8 à son commit, MoGe à son commit."""
    dossier = video_h3.DOSSIER_COMFY + "/custom_nodes/union_t8"
    return video_h3.COMMANDES + (f"git clone {T8[0]} {dossier}", f"cd {dossier} && git checkout {T8[1]}",
                                 f"pip install {MOGE_DEPOT}")


# --- Les graphes ComfyUI ------------------------------------------------------------------------------------------

def graphe_union(entree: str, masque: str, aretes: str, consigne: str, graine: int) -> dict:
    """Qwen-Image 2.1 + Union, contrôle Lineart sur les arêtes de la boîte, repeint sous le masque."""
    g = rq.graphe("plaque.png", [], consigne, graine)
    g["4"] = {"class_type": "QwenImage21UnionLoader", "inputs": {"union_model": UNION[0]}}
    g["20"] = {"class_type": "LoadImage", "inputs": {"image": entree}}
    g["21"] = {"class_type": "LoadImageMask", "inputs": {"image": masque, "channel": "red"}}
    g["60"] = {"class_type": "LoadImage", "inputs": {"image": aretes}}
    g["70"] = {"class_type": "QwenImage21UnionApply",
               "inputs": {"control_mode": "Lineart", "strength": 1.0, "start_percent": 0.0, "end_percent": 1.0,
                          "model": ["1", 0], "union_patch": ["4", 0], "vae": ["3", 0], "control_image": ["60", 0],
                          "inpaint_image": ["20", 0], "mask": ["21", 0]}}
    g["13"] = {"class_type": "QwenImage21UnionLatentFromImage", "inputs": {"resolution": RESOLUTION,
                                                                           "image": ["20", 0]}}
    g["41"]["inputs"].update({"model": ["70", 0], "latent_image": ["13", 0]})
    return g


def graphe_agrandi() -> dict:
    """SeedVR2 ×2 sur une image (le graphe vidéo d'agrandir.py, une image répétée en lot)."""
    s = agrandir.graphe("x.mp4", "x2", "agrandi")
    s["1"] = {"class_type": "LoadImage", "inputs": {"image": "a_agrandir.png"}}
    s["2"] = {"class_type": "RepeatImageBatch", "inputs": {"image": ["1", 0], "amount": agrandir.MULTIPLE}}
    s["3"]["inputs"]["input"] = ["2", 0]
    del s["14"], s["15"]
    s["16"] = {"class_type": "ImageFromBatch", "inputs": {"image": ["13", 0], "batch_index": 0, "length": 1}}
    s["43"] = {"class_type": "SaveImage", "inputs": {"images": ["16", 0], "filename_prefix": "agrandi"}}
    return s


def demande_mesure(photo: bytes, maison: bool = False) -> dict:
    """La mesure seule : MoGe -> geometrie.json (avec les retraits des bords) et grille.json."""
    return {"mode": "mesure", "poids": [], "photo": base64.b64encode(photo).decode(),
            "moge": MOGE_MAISON if maison else MOGE_MODELE, "pas": PAS, "delai_s": DUREE_MESURE_S - 60}


def construire_mesure(photo: bytes, maison: bool = False) -> str:
    source = Path(__file__).with_name("tour360_pano.py").read_text(encoding="utf-8")
    return video_h3._emballer(source + "\n\nprincipal()\n", demande_mesure(photo, maison))


def construire_incrustation(mode: str, pano: bytes, cap: float, fx: float, image: bytes = None,
                            peint: bytes = None) -> str:
    """Le personnage peint dans le panorama (07/10) : « vue » découpe la vue au cap du personnage ; « coller »
    recolle dans le panorama ce que l'image du Studio y a ajouté (tour360_pano.coller), toute la zone `peint` (PNG,
    blanc = peint) quand le peintre en a reçu une. NumPy seul, sans poids."""
    source = Path(__file__).with_name("tour360_pano.py").read_text(encoding="utf-8")
    d = {"mode": mode, "poids": [], "pano": base64.b64encode(pano).decode(), "cap": float(cap), "fx": float(fx),
         "delai_s": DUREE_MESURE_S - 60}
    if image is not None:
        d["image"] = base64.b64encode(image).decode()
    if peint is not None:
        d["peint"] = base64.b64encode(peint).decode()
    return video_h3._emballer(source + "\n\nprincipal()\n", d)


def demande(photo: bytes, consigne: str, graine: int = GRAINE, pas: int = PAS, geo=None, scene=None,
            cartes=None) -> dict:
    graphes = {"graphe_dessin": graphe_union("maquette.png", "masque.png", "aretes.png", consigne, graine),
               "graphe_couture": graphe_union("tourne.png", "bande.png", "aretes_tourne.png", consigne, graine),
               "graphe_agrandi": graphe_agrandi()}
    classes = sorted({n["class_type"] for g in graphes.values() for n in g.values()})
    return dict(graphes, poids=[
        {"depot": rq.HF, "revision": rq.HF_REVISION, "fichiers": list(rq.FICHIERS), "base": rq.DOSSIER_POIDS},
        {"depot": UNION[1], "revision": UNION[2], "fichiers": [UNION[0]], "base": rq.DOSSIER_POIDS + "/controlnet"},
        {"depot": agrandir.HF, "revision": agrandir.HF_REVISION, "fichiers": list(agrandir.FICHIERS),
         "base": agrandir.DOSSIER_POIDS}],
        **({"photo": base64.b64encode(photo).decode()} if photo else {}), moge=MOGE_MODELE, pas=int(pas), comfy=video_h3.DOSSIER_COMFY,
        base_qwen=rq.DOSSIER_POIDS, base_seedvr=agrandir.DOSSIER_POIDS, classes=classes,
        delai_s=DUREE_MAX_S - 60, **({"geo": geo} if geo else {}), **({"scene": scene} if scene else {}),
        **({"cartes": cartes} if cartes else {}))


def construire_script(photo: bytes, consigne: str, graine: int = GRAINE, pas: int = PAS, geo=None, scene=None,
                      cartes=None) -> str:
    source = Path(__file__).with_name("tour360_pano.py").read_text(encoding="utf-8")
    return video_h3._emballer(source + "\n\nprincipal()\n",
                              demande(photo, consigne, graine, pas, geo, scene, cartes))


def phrase_d_echec(stderr: str) -> str:
    s = stderr or ""
    for mot, phrase in (
            ("POIDS_ABSENTS", "Les poids (Qwen-Image 2.1, Union, SeedVR2) n'ont pas pu être posés sur le disque Modal."),
            ("NOEUD_ABSENT", "Ce ComfyUI n'a pas les nœuds Qwen-Image 2.1 Union."),
            ("GRAPHE_REFUSE", "ComfyUI a refusé un graphe du panorama."),
            ("COMFY_ARRETE", "ComfyUI s'est arrêté pendant le panorama (mémoire ?)."),
            ("CALCUL_ECHOUE", "Le panorama n'a pas pu être dessiné."),
            ("DELAI", "Le panorama n'était pas fini avant le délai."),
            ("PIECE_ILLISIBLE", "La photo du décor ne montre pas assez de sol pour mesurer la pièce."),
            ("RIEN_AJOUTE", "L'image du Studio n'a rien ajouté à la vue : le personnage n'est pas dans le panorama.")):
        if mot in s:
            return phrase
    return tc.phrase_d_echec(s)     # le recollage du gros plan : Mask R-CNN ou torch absents


# --- Ce que le chat écrit, et comment on le lit -------------------------------------------------------------------

# Le son d'ambiance (07/10, château) : H3 rend « room tone », « quiet sound », un silence demandé, en un ton continu
# (saillance 52 dB, un ton pur > 30 dB) ; une ou deux sources douces et concrètes (« Log fires crackle softly in the
# hearths ») donnent un son propre (27-32 dB). Ce qui demande un fond continu est retiré de la phrase du chat.
AMBIANCE_DEMANDE = ("<one sentence: one or two soft, concrete sounds heard in this place, e.g. a fire crackling "
                    "softly, a faint breeze, distant birds; never a hum, a drone or a room tone; no music, no voice>")
AMBIANCE_DEFAUT = "A faint breeze stirs softly in the distance."
FOND_CONTINU = re.compile(r"room tone|\bhum|\bdrone|\bbuzz|\bwhine|\bring(s|ing)?\b|\bsilen(ce|t)|quiet sound|"
                          r"\btone\b|\bno (sound|music)", re.I)


def ambiance_propre(texte: str) -> str:
    """La phrase d'ambiance sans ses morceaux qui demandent un fond continu (coupée aux « ; », « , » et « . »)."""
    morceaux = [m.strip() for m in re.split(r"[;,.]", texte or "") if m.strip()]
    gardes = [m for m in morceaux if not FOND_CONTINU.search(m)]
    if not gardes:
        return AMBIANCE_DEFAUT
    t = "; ".join(gardes)
    return t[0].upper() + t[1:] + "."

CONSIGNE_DESSIN = (
    "The attached photo shows a place (a film set), described by its owner as: « %s ». A 360° panorama of this place, "
    "seen from the same spot, will be painted around the photo. Answer with JSON only, in English: "
    '{"piece": "<the place in 2 to 4 words, with its article, e.g. the living room>", '
    '"panorama": "<3 to 5 sentences: what surrounds the camera on the left, on the right and BEHIND it, which the '
    'photo does not show; keep to what the description and the photo imply; the room is closed, no other room>", '
    '"ambiance": "' + AMBIANCE_DEMANDE + '"}')

CONSIGNE_CARTES = (
    "These %d images are the views of a slow 360° turn on the spot, %d degrees apart, in order, turning right; the "
    "last one is followed by the first. List the KEY ELEMENTS of the place: each piece of furniture, each opening "
    "(window, glass wall, door, doorway) and each long bare wall. Give the SAME element once, even when several "
    "views show it. Answer with JSON only: a list of at most %d objects "
    '{"nom": "<short id, lowercase>", "description": "<one English sentence describing it so that a video model '
    'redraws it exactly: material, colour, shape, where it stands>", "vues": [{"vue": <view number from 1>, '
    '"x0": <left edge, 0-1000>, "x1": <right edge, 0-1000>}]}. x is measured across the width of each view.')
# un lieu sans photo (PLAN 21.6 étape 6) : la même consigne, d'après le texte seul
CONSIGNE_DESSIN_TEXTE = (
    "A place is described by its owner as: « %s » (it will be built as a film set; name the place itself, not the "
    "set). A 360° panorama of this place will be painted, seen "
    "from one spot inside it. Answer with JSON only, in English: "
    '{"piece": "<the place in 2 to 4 words, with its article, e.g. the great hall>", '
    '"panorama": "<3 to 5 sentences: what surrounds the camera in front, on the left, on the right and behind; keep '
    'to what the description implies>", '
    '"ambiance": "' + AMBIANCE_DEMANDE + '"}')



# les cartes découpées dans le panorama peint, relues avant le tour : une cheminée du plan peinte en armoire passait
# jusqu'à la vidéo (château, 07/10)
CONSIGNE_CONTROLE_CARTES = (
    "Each image below is cut from a painted panorama to show ONE element of a room, given here in the same order: %s. "
    "For each image, say whether the element is really there (a fireplace painted as a cupboard, or a bare wall where "
    'a door should be, is NOT there). Answer with JSON only: a list of %d objects {"present": true or false, '
    '"vu": "<what the image actually shows, a few words>"}, in the same order.')


def consigne_controle_cartes(cartes: list) -> str:
    return CONSIGNE_CONTROLE_CARTES % ("; ".join("image %d: %s" % (k + 1, _phrase(c["description"], 200))
                                                 for k, c in enumerate(cartes)), len(cartes))


MARGE_ELEMENT = 0.15        # le masque d'un élément repeint : son étendue + 15 % de chaque côté


def boite_element(carte: dict, cap: float, fx: float, l: int = VUE_L, h: int = VUE_H) -> tuple:
    """Le rectangle (x0, y0, x1, y1, pixels) de l'élément `carte` (caps a0..a1, sites bas..haut) dans la vue de cap
    `cap`, élargi de MARGE_ELEMENT : le masque de sa peinture par Qwen."""
    xa = l / 2 + fx * math.tan(math.radians(carte["a0"] - cap))
    xb = l / 2 + fx * math.tan(math.radians(carte["a1"] - cap))
    ya = h / 2 - fx * math.tan(math.radians(carte["haut"]))
    yb = h / 2 - fx * math.tan(math.radians(carte["bas"]))
    dx, dy = MARGE_ELEMENT * (xb - xa), MARGE_ELEMENT * (yb - ya)
    return (round(max(0, xa - dx)), round(max(0, ya - dy)), round(min(l, xb + dx)), round(min(h, yb + dy)))


def texte_element_qwen(description: str, vu: str) -> str:
    """La consigne de Qwen pour un élément du plan absent du panorama : remplacer ce qu'on y voit (dit par le
    contrôle des cartes) par l'élément ; « peindre l'élément » seul gardait la moitié du buffet (château, 07/10)."""
    d = _phrase(description, 300)
    d = d[:1].lower() + d[1:]
    vu = _phrase(vu, 120)
    debut = ("In <image1>, replace %s inside the masked area by %s" % (vu[:1].lower() + vu[1:], d) if vu else
             "In <image1>, inside the masked area, paint %s" % d)
    return (debut + ", filling the masked area; nothing else remains there. Same light, perspective and style as the "
            "rest of the room; keep everything outside the masked area unchanged.")


def lire_controle_cartes(reponse: str, cartes: list) -> list:
    """Les cartes absentes de leur image : [{nom, vu}] ; ValueError si la réponse ne couvre pas chaque carte."""
    try:
        d = _json_de(reponse)
    except ValueError as exc:
        raise ValueError("Contrôle des cartes illisible : %s" % exc) from exc
    if not isinstance(d, list) or len(d) != len(cartes) or not all(isinstance(x, dict) for x in d):
        raise ValueError("Contrôle des cartes illisible : %d réponses pour %d cartes."
                         % (len(d) if isinstance(d, list) else 0, len(cartes)))
    return [{"nom": c["nom"], "vu": _phrase(x.get("vu"), 120)} for c, x in zip(cartes, d) if x.get("present") is False]


def _json_de(reponse: str):
    texte = str(reponse or "")
    m = re.search(r"```(?:json)?\s*(.*?)```", texte, re.S)
    if m:
        texte = m.group(1)
    debut = min([i for i in (texte.find("{"), texte.find("[")) if i >= 0], default=-1)
    if debut < 0:
        raise ValueError("Le chat n'a pas rendu de JSON.")
    fin = max(texte.rfind("}"), texte.rfind("]"))
    return json.loads(texte[debut:fin + 1])


def _phrase(x, n=DESCRIPTION_MAX) -> str:
    return " ".join(str(x or "").split())[:n].rstrip(" .")


def lire_consigne(reponse: str) -> dict:
    try:
        d = _json_de(reponse)
    except ValueError as exc:
        raise ValueError("Consigne du panorama illisible : %s" % exc) from exc
    if not isinstance(d, dict) or not _phrase(d.get("panorama")):
        raise ValueError("Consigne du panorama illisible : pas de « panorama ».")
    return {"piece": _phrase(d.get("piece"), 60) or "the room", "panorama": _phrase(d.get("panorama"), 1200),
            "ambiance": ambiance_propre(_phrase(d.get("ambiance"), 200))}


def texte_dessin(consigne: dict) -> str:
    return ("An equirectangular 360 panorama of %s of <image1>, seen from the same spot, following the box layout "
            "exactly. %s." % (consigne["piece"], consigne["panorama"]))


def azimut(cap: float, x: float, fx: float) -> float:
    """L'azimut (degrés, 0 = la photo, positif à droite) d'une colonne x (0-1000) de la vue prise au cap `cap`."""
    return cap + math.degrees(math.atan((x / 1000.0 - 0.5) * VUE_L / fx))


def _ecart(a: float, b: float) -> float:
    return (a - b + 180.0) % 360.0 - 180.0


def lire_cartes(reponse: str, caps: list, fx: float) -> list:
    """Les cartes : {nom, description, a0, a1 (azimuts, a1 >= a0), vue, x0, x1} ; la vue est celle où l'élément est
    le plus au centre (sa découpe)."""
    try:
        liste = _json_de(reponse)
    except ValueError as exc:
        raise ValueError("Cartes illisibles : %s" % exc) from exc
    if isinstance(liste, dict):
        liste = liste.get("elements") or liste.get("cartes") or []
    cartes, noms = [], set()
    for e in liste if isinstance(liste, list) else []:
        if not isinstance(e, dict):
            continue
        description = _phrase(e.get("description"))
        nom = re.sub(r"[^a-z0-9]+", "_", _phrase(e.get("nom"), 40).lower()).strip("_") or "element"
        vues = []
        for v in e.get("vues") or []:
            try:
                k, x0, x1 = int(v["vue"]) - 1, float(v["x0"]), float(v["x1"])
            except (KeyError, TypeError, ValueError):
                continue
            if 0 <= k < len(caps) and 0 <= min(x0, x1) and max(x0, x1) <= 1000 and abs(x1 - x0) >= 5:
                vues.append((k, min(x0, x1), max(x0, x1)))
        if not description or not vues:
            continue
        k, x0, x1 = min(vues, key=lambda v: abs((v[1] + v[2]) / 2 - 500))
        a0, a1 = azimut(caps[k], x0, fx), azimut(caps[k], x1, fx)
        # Les autres vues l'élargissent (un mur long n'est entier dans aucune).
        for j, y0, y1 in vues:
            b0 = a0 + _ecart(azimut(caps[j], y0, fx), a0)
            b1 = a0 + _ecart(azimut(caps[j], y1, fx), a0)
            a0, a1 = min(a0, b0), max(a1, b1)
        while nom in noms:
            nom += "_2"
        noms.add(nom)
        cartes.append({"nom": nom, "description": description, "a0": round(a0, 1), "a1": round(min(a1, a0 + 359), 1),
                       "vue": k, "x0": x0, "x1": x1})
        if len(cartes) >= CARTES_MAX:
            break
    if not cartes:
        raise ValueError("Cartes illisibles : aucun élément avec sa place.")
    return cartes


def visibles(cartes: list, cap: float, demi: float) -> list:
    """Les cartes dont l'étendue croise [cap - demi, cap + demi], dans l'ordre de la gauche vers la droite."""
    vues = []
    for c in cartes:
        a0 = cap + _ecart(c["a0"], cap)
        a1 = a0 + (c["a1"] - c["a0"])
        if a0 <= cap + demi and a1 >= cap - demi:
            vues.append((a0, c))
    return [c for _, c in sorted(vues, key=lambda v: v[0])]




def place(carte: dict, cap: float, demi: float) -> str:
    """Où l'élément tombe dans le cadre du cap `cap`."""
    milieu = max(-demi, min(demi, _ecart((carte["a0"] + carte["a1"]) / 2, cap)))
    return "at the left of the frame" if milieu < -demi / 3 else (
        "at the right of the frame" if milieu > demi / 3 else "in the centre of the frame")


# Les invites d'un tour s'écrivent une fois et se relisent (reprise, route du groupe) : un tour écrit avant un
# correctif gardait l'ancien texte (07/10, château : le geste muet n'arrivait pas, le groupe rejoué était l'octet
# près le clip v3). Écrites par un autre code que celui-ci, elles se réécrivent avant de partir.
SIGNATURE_INVITES = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16]

IMAGES_MAX = 9                    # H3 Ref2VA : 9 images au plus par clip (clés comprises)

# Ce qui bouge de soi-même (07/10, propriétaire : « the fire in the castle is fixed ») : nommé tel quel, il reste
# figé (« furniture stay perfectly still », vue exacte épinglée tous les 7,5°). La phrase dit son mouvement ; les
# épingles s'espacent dans son secteur (Tour._zones).
VIVANTS = (
    (re.compile(r"\b(fire|flames?|blazing|burning|embers|candles?|torch(es)?|bonfire|campfire|hearth fire)\b", re.I),
     "its flames flicker and dance, throwing a moving warm glow"),
    (re.compile(r"\b(fountain|waterfall|running water|aquarium|waves|stream|river)\b", re.I),
     "its water ripples and flows"),
)


# Seul ce qui bouge en grand espace ses épingles : une torche ou une bougie dite « flicker » reste épinglée à 7,5°
# (château, 07/10 : les torches du mur espaçaient les épingles sur 150° du tour, et H3 y a inventé une seconde
# Leila assise devant un feu de sol).
GRANDS_VIVANTS = re.compile(r"\b(fireplace|hearth|bonfire|campfire|log fire|brazier|fountain|waterfall|"
                            r"running water|aquarium|waves|stream|river)\b", re.I)
# aucune épingle dans le secteur d'un personnage peint, d'un feu ou d'une eau (7,5° ailleurs) : à 22,5°, Leila et
# le feu du château restaient figés comme des photos (propriétaire, 07/10 : « leila and the fire are frozen as
# images ») ; sans épingle, le latent tient le chemin (Leila assise au fauteuil, 06/10, bougeait)
ECART_VIVANT = 0.0
MARGE_ZONE = 5.0                  # degrés ajoutés au demi-champ autour de ce qui bouge (skill h3-syntaxe)
# le sens de la marche d'un personnage (`marche` de sa carte), dit par rapport à la caméra
MARCHE_SENS = "in the same direction as the camera turns"
MARCHE_CONTRE = "against the direction the camera turns"
# le geste peint là où elle s'arrête, pour l'image épinglée au retour sur le plan large après le gros plan
ACTION_ARRET = "standing still for a moment, pausing in the middle of a slow walk"
LARGEUR_PERSONNE = 5.0            # demi-largeur (degrés) du corps d'une personne debout à 2-3 m (0,25 m / 2,5 m)
DEMI_AJOUT_MAX = 30.0             # garde-fou : au-delà, la peinture a changé la pièce (le chat juge en deçà)
ESSAIS_PEINTURE = 3

def sans_nom(texte: str, nom: str) -> str:
    """Le texte d'une fiche sans le prénom du personnage (07/10, propriétaire : « leila shall not be named in the
    prompt sent ») : un prénom n'est pas visible, H3 et l'image le prennent pour un sujet de plus."""
    if not nom:
        return texte
    t = re.sub(r"\b%s\b\s*,?\s*" % re.escape(nom), "", texte or "", flags=re.I).strip(" ,;")
    return t or texte


def _minuscule(texte: str) -> str:
    """« <Subject 3> is a large tapestry », pas « is A large » : l'article de tête d'une description en minuscule."""
    return re.sub(r"^(A|An|The)\b", lambda m: m.group(1).lower(), texte or "")


CONSIGNE_PERSONNAGE = (
    "A person will appear in a slow 360° camera turn filmed in %s. The elements of the place "
    "are listed below as name: description. Choose where the character stands (the name of ONE element, near which "
    "the character is clearly visible, not hidden behind it), what the character quietly does there for the whole "
    "turn: one short phrase, a small continuous gesture with an object held in the hands, done right where the "
    "character stands, without walking and without naming any other element of the place; the gesture makes NO "
    "sound: no liquid, no pouring, no glass, cup, metal, tool or tableware, nothing that clinks, taps or rings "
    "(e.g. \"slowly turning the pages of a book\" or \"winding a ribbon around her fingers\"; choose your own; never "
    "a still pose such as \"warming her hands\"), and the clothing the character wears that fits "
    "this place and its era (garments and colours, top to shoes, a few words in English). Answer with JSON only: "
    '{"pres_de": "<element name>", "action": "<what the character does>", "tenue": "<clothing>"}.\n%s')


# Un geste qui fait du bruit (07/10, château : « pouring wine from a jug into a goblet », exemple recopié par le
# chat) : H3 en fait un ton continu sur tout le clip (saillance 55 dB, −37 dBFS) ; « turning the pages of a book »,
# le reste de l'invite identique : 27 dB, −52 dBFS, le crépitement du feu seul.
GESTE_BRUYANT = re.compile(r"\b(pour\w*|wine|water|liquid|drink\w*|sip\w*|goblet|glass\w*|cups?|mugs?|jugs?|"
                           r"pitchers?|bottles?|kettles?|pots?|plates?|bowls?|cutlery|knife|knives|spoons?|forks?|"
                           r"tools?|hammer\w*|bells?|coins?|keys?|chains?|clink\w*|tap(s|ping)?|knock\w*|ring(s|ing)?)\b", re.I)
GESTE_DEFAUT = "slowly turning the pages of a book held in the hands"
# une pose, pas un geste (07/10 : « warming her hands by the fire », choisi avant la consigne du geste et gardé dans
# l'état du tour, a donné une figure figée)
GESTE_FIGE = re.compile(r"^\s*(warming|resting|sitting|standing|waiting|looking|watching|gazing|leaning|posing|"
                        r"staring|listening)\b", re.I)


def geste_silencieux(action: str) -> str:
    """Le geste du personnage, remplacé par un geste muet et continu s'il nomme un liquide, de la vaisselle ou du
    métal, ou s'il n'est qu'une pose."""
    return GESTE_DEFAUT if not action or GESTE_BRUYANT.search(action) or GESTE_FIGE.search(action) else action


def consigne_personnage(piece: str, cartes: list) -> str:
    """Ni nom ni description de la fiche : « adolescente de 15 ans » + « tenue » faisait refuser la question par le
    filtre du chat (château de Leila, 07/10) ; la tenue se choisit d'après le lieu."""
    elements = "\n".join("%s: %s" % (c["nom"], _phrase(c["description"], 160)) for c in cartes)
    return CONSIGNE_PERSONNAGE % (piece, elements)


def texte_personnage_pano(piece: str, action: str, tenue: str) -> str:
    """La demande à l'image du Studio : le personnage ajouté à la vue du panorama (images jointes après la vue :
    son portrait de face, sa photo en pied dans la tenue), rien d'autre ne change (tour360_pano.coller ne reprend
    que ce qui a changé). L'élément près duquel il se tient n'est PAS décrit : la vue le montre déjà, et décrit, il
    est peint une seconde fois (château, 07/10 : une cheminée ajoutée à côté de l'armoire)."""
    return ("Ajoute à cette photo de %s une seule personne : la personne des photos jointes (visage et coiffure "
            "du portrait, tenue de la photo en pied : %s), %s, devant ce qui est au milieu de l'image. En entier "
            "de la tête aux pieds, à la taille réelle d'une personne à cette distance, éclairée par la lumière de "
            "la pièce, avec son ombre. N'ajoute, n'enlève et ne déplace aucun objet ni meuble : même cadrage, "
            "mêmes murs, mêmes meubles, même lumière, aucun texte ; seule la personne est nouvelle."
            % (piece, tenue, geste_silencieux(action)))


# Le personnage peint par Qwen-Image 2.1 sous un masque (07/10, château : l'image du Studio l'avait mis derrière le
# bout de la table, 2,4 m de haut, l'ourlet flottant devant ; Qwen sous le masque de son volume, à sa place du plan,
# l'a posé debout devant la table à sa taille, le reste de la vue gardé, 55 s sur la carte d'ici).
TAILLE_PERSONNE = 1.8             # m, du sol au haut de la tête (coiffe comprise)
LARGEUR_CORPS = 0.7               # m, carré au sol autour de sa place
MARGE_MASQUE = (25, 20, 30)       # px autour du volume : côtés, haut, bas (l'ombre au sol)
# part de sa hauteur (px) laissée libre au-dessus de la tête, au moins. Qwen remplit la hauteur du masque : à 0,25
# la même personne, même place, faisait 283 px puis 315 px d'une image à l'autre (château, 08/10) ; recadré
# (retouche_qwen.recadrage) il ne coupe plus la tête, et la peint ~8 % plus grande que TAILLE_PERSONNE
MARGE_TETE = 0.12


def boite_personne(point: dict, hauteur_camera: float, fx: float, l: int = VUE_L, h: int = VUE_H) -> tuple:
    """(x0, y0, x1, y1) : le rectangle de la vue (cap = celui du personnage, horizontale) qui contient son volume
    debout à sa place du plan (`point` {x, z}, caméra à l'origine, à `hauteur_camera` m du sol), marges comprises.
    Le personnage est au milieu de la vue : seule sa distance compte."""
    d = math.hypot(float(point["x"]), float(point["z"]))
    if d < 0.3:
        raise ValueError("Le personnage est sur la caméra.")
    xs, ys = [], []
    for sx in (-1, 1):
        for sz in (-1, 1):
            # le carré au sol vu de côté : sa profondeur rapproche son bord avant
            p = d + sz * LARGEUR_CORPS / 2
            for y in (hauteur_camera, hauteur_camera - TAILLE_PERSONNE):      # pieds, tête (y vers le bas)
                xs.append(l / 2 + fx * sx * LARGEUR_CORPS / 2 / p)
                ys.append(h / 2 + fx * y / p)
    mc, mh, mb = MARGE_MASQUE
    # au-dessus de la tête, une part de sa taille : Qwen la peint un peu plus grande que prévu ; assez pour ne pas
    # couper la tête, pas plus (sa taille changerait d'une peinture à l'autre)
    mh = max(mh, MARGE_TETE * (max(ys) - min(ys)))
    return (max(0, round(min(xs) - mc)), max(0, round(min(ys) - mh)), min(l, round(max(xs) + mc)),
            min(h, round(max(ys) + mb)))


def texte_personnage_qwen(action: str, tenue: str, n_photos: int) -> str:
    """La consigne de Qwen : <image1> = la vue exacte, <image2>… = les photos du personnage dans sa tenue ; sous le
    masque, le personnage entier à sa taille. Pas de nom, pas de meuble décrit (il serait peint une seconde fois)."""
    photos = ", ".join("<image%d>" % i for i in range(2, 2 + n_photos))
    return ("The person of %s (the same face, the same hair or headwear, the same clothing: %s). In <image1>, this "
            "person stands on the floor in the middle of the picture, in front of what is there, the whole body "
            "visible from the feet to the top of the head, at the real height of an adult at this distance, %s, "
            "lit by the light of the room, with a soft shadow on the floor. Everything else in <image1> stays exactly "
            "as it is: the same furniture, walls, light, camera and framing; only the person is new; a realistic "
            "photograph." % (photos, tenue, geste_silencieux(action)))


CONSIGNE_PEINTURE = (
    "Photos of the same room from the same viewpoint: the first before, the second after a person was added; when "
    "there are four, the third and fourth are close-ups of the same place, before and after. "
    "Compare them. Answer with JSON only: "
    '{"personnes": <number of people that appear after but not before>, '
    '"autre": "<any object or piece of furniture added, removed, moved or reshaped, or a fire or light that went '
    'out, other than the person, what she holds or wears, and her shadow; empty string if none>", '
    '"fusion": "<any furniture or object that shows through the added person, cuts into her body or clothing, or '
    'stands where she stands; empty string if none>", '
    '"entiere": "<any part of the added person that is missing, cut off or transparent (head, face, hands, feet); '
    'empty string if she is whole from the top of the head to the feet>"}')


def texte_gros_plan(action: str, tenue: str, n_photos: int) -> str:
    """La consigne du gros plan d'une coupe : <image1> = la vue recadrée sur la personne là où elle se tient,
    <image2>… = ses photos dans sa tenue. Pas de nom ; la pièce floue derrière, sans rien y ajouter."""
    photos = ", ".join("<image%d>" % i for i in range(2, 2 + n_photos))
    # « replace … inside the masked area … nothing else remains there » (skill h3-syntaxe §3 bis) : « the person in
    # <image1>, the same person as in <image2> » sans masque a donné deux fois elle, aux deux essais de v15 (08/10)
    return ("Replace the blurred person inside the masked area of <image1> by a sharp close-up of the same person as "
            "in %s (the same face, the same hair or headwear, the same clothing: %s), seen from the same direction "
            "at eye level, framed from the chest up: the face, the shoulders and the hands fill the masked area, "
            "%s; nothing else remains there. Outside the masked area, <image1> stays as it is: the same room, softly "
            "out of focus. A realistic photograph, no text." % (photos, tenue, geste_silencieux(action)))


def texte_gros_plan_refs(action: str, tenue: str, n_photos: int) -> str:
    """La consigne du gros plan fait sans masque (`gros_plan` "references") : <image1> = la pièce vide au même
    cadre, floue ; <image2>… = ses photos (visage de face, de trois-quarts, puis en pied pour la tenue). Pas de nom."""
    # sous un masque haut et étroit, Qwen peint une personne entière : v15b et v15c (08/10), six essais tête-hanches.
    # Le rôle de chaque photo dit (comme roles_personne pour H3) : la photo en pied, au même rang que les visages,
    # serait l'indice « personne entière »
    visages = " and ".join("<image%d>" % i for i in range(2, 2 + min(n_photos, 2)))
    tenue_vue = ("; the clothing as in <image%d>, of which only the upper part shows, since the frame stays chest-up"
                 % (1 + n_photos) if n_photos > 2 else "")
    return ("A sharp chest-up close-up photograph of a single person: the face, framed by the headwear, as in %s%s "
            "(the same face, the same hair or headwear, the same clothing: %s), seen from the front at eye level: the "
            "head, the shoulders and the upper chest fill most of the frame, the top of the head close to the top "
            "edge, %s. Behind the person, the room of <image1>, softly out of focus. One person only. A realistic "
            "photograph, no text." % (visages, tenue_vue, tenue, geste_silencieux(action)))


MODES_GROS_PLAN = ("retouche", "references")
# "references" : sans masque, la pièce vide + ses photos ; validé en v15d (08/10). "retouche" : sous un masque, dans
# la vue où elle est peinte (six essais tête-hanches en v15b et v15c)
GROS_PLAN_MODE = "references"
FLOU_GROS_PLAN = 6          # px (rayon gaussien, vue agrandie) : la pièce derrière le gros plan, hors du point
PART_GROS_PLAN = 0.35       # du corps, depuis le haut de la tête : jusqu'à la poitrine (0,6 en v15b : tête-hanches)
EPAULES = 0.26              # largeur des épaules / hauteur du corps
LARGE_GROS_PLAN = 1.3       # masque du gros plan : la largeur des épaules x 1,3 ; une seule personne y tient


def cadre_gros_plan(boite) -> tuple:
    """(cadre, masque) d'un gros plan : `cadre` = (x0, y0, x1, y1) de la vue, de la tête à la poitrine
    (PART_GROS_PLAN du corps de la boîte `boite`, un peu d'air au-dessus) au format des vues ; `masque` = la bande
    où elle se tient dans ce cadre agrandi à VUE_L x VUE_H : toute la hauteur, la largeur de ses épaules à cette
    échelle (EPAULES x LARGE_GROS_PLAN). Qwen remplit le masque d'une personne entière (skill h3-syntaxe §3 bis) :
    étroit et haut, il a peint en v15b une silhouette de la tête aux hanches ou aux pieds."""
    x0, y0, x1, y1 = (float(v) for v in boite)
    corps = y1 - y0
    haut = min(VUE_H, PART_GROS_PLAN * corps * 1.15)
    large = min(VUE_L, haut * VUE_L / VUE_H)
    gx = min(max(0.0, (x0 + x1) / 2 - large / 2), VUE_L - large)
    gy = min(max(0.0, y0 - 0.08 * corps), VUE_H - haut)
    echelle = VUE_L / large
    milieu, demi = ((x0 + x1) / 2 - gx) * echelle, EPAULES * corps * echelle * LARGE_GROS_PLAN / 2
    masque = (max(0, round(milieu - demi)), 0, min(VUE_L, round(milieu + demi)), VUE_H)
    return (gx, gy, gx + large, gy + haut), masque


CONSIGNE_GROS_PLAN = (
    "The first photo should be a close-up of one person; the other photos show that person. Count carefully: look "
    "at every face and every head in the first photo, including half-hidden ones, at the edges or in the background. "
    "Answer with JSON only: "
    '{"visages": <number of faces or heads, even partial, anywhere in the first photo>, '
    '"personnes": <number of people in the first photo>, '
    '"meme": "<what differs between the person of the first photo and the person of the other photos: face, hair '
    'or headwear, clothing; empty string if it is clearly the same person>", '
    '"gros_plan": <true if the first photo is framed from about the chest up, the face large in the frame>, '
    '"entiere": "<any part of the head or face cut off by the frame, missing or deformed; empty string if none>"}')


def motif_refus(raison) -> str:
    """Le motif d'un refus du juge, sans son détail libre (« un meuble se mêle à la personne : … »)."""
    return str(raison or "").split(" : ")[0].strip()


def meme_refus(refus: list) -> bool:
    """La même raison de refus deux fois de suite, sur les mêmes entrées (seule la graine change) : un essai de plus
    n'y changera rien (08/10 : v15b et v15c, trois fois « pas un gros plan », trois essais payés)."""
    return len(refus) >= 2 and refus[-1] == refus[-2] and bool(refus[-1])


def verdict_gros_plan(reponse: str):
    """None si le gros plan est bon (une personne, la même, cadrée de près, la tête entière), sinon la raison."""
    try:
        d = _json_de(reponse)
        n, meme = int(d["personnes"]), str(d.get("meme") or "").strip()
        visages = int(d["visages"])
        serre, entiere = d.get("gros_plan") is True, str(d.get("entiere") or "").strip()
    except (ValueError, KeyError, TypeError) as exc:
        return "verdict illisible (%s)" % exc
    rien = ("none", "nothing", "no", "aucun", "rien")
    # les visages comptés à part : v15 (08/10), deux fois elle côte à côte, jugée « 1 personne »
    if n != 1 or visages != 1:
        return "%d personne(s) et %d visage(s) au lieu d'un(e)" % (n, visages)
    if meme and meme.lower() not in rien:
        return "ce n'est pas la même personne : %s" % _phrase(meme, 200)
    if not serre:
        return "ce n'est pas un gros plan"
    if entiere and entiere.lower() not in rien:
        return "la tête n'est pas entière : %s" % _phrase(entiere, 200)
    return None


def gros_plans(ajout: dict, boite) -> list:
    """[avant, après] recadrés autour du masque du personnage (élargi de moitié), pour le juge ; [] sans masque ou si
    la découpe échoue. Sur la vue entière, le personnage fait 1/10 de l'image : une Leila sans tête, un banc à travers
    sa robe et un feu éteint sont passés (château, 07/10)."""
    if not boite:
        return []
    x0, y0, x1, y1 = boite
    dx, dy = (x1 - x0) / 2, (y1 - y0) / 4
    large = (max(0, x0 - dx), max(0, y0 - dy), min(VUE_L, x1 + dx), min(VUE_H, y1 + dy))
    try:
        return [decouper_boite(ajout["avant"], large), decouper_boite(ajout["apres"], large)]
    except (ValueError, OSError, subprocess.SubprocessError):
        return []


def verdict_peinture(reponse: str):
    """None si la peinture est bonne (une personne ajoutée, rien d'autre), sinon la raison du refus. La largeur seule
    ne dit rien (château, 07/10) : une cheminée inventée faisait 30°, Leila juste avec son ombre sur le mur 38°."""
    try:
        d = _json_de(reponse)
        n, autre = int(d["personnes"]), str(d.get("autre") or "").strip()
        fusion = str(d.get("fusion") or "").strip()
        entiere = str(d.get("entiere") or "").strip()
    except (ValueError, KeyError, TypeError) as exc:
        return "verdict illisible (%s)" % exc
    rien = ("none", "nothing", "no", "aucun", "rien")
    if n != 1:
        return "%d personne(s) ajoutée(s) au lieu d'une" % n
    if autre and autre.lower() not in rien:
        return "la pièce a changé : %s" % _phrase(autre, 200)
    # 07/10, château : peinte sur le bout du banc, la table se voyait à travers sa robe ; le verdict ne le demandait pas
    if fusion and fusion.lower() not in rien:
        return "un meuble se mêle à la personne : %s" % _phrase(fusion, 200)
    # 07/10, château : une Leila sans tête (coupée par le bord du masque) a été acceptée
    if entiere and entiere.lower() not in rien:
        return "la personne n'est pas entière : %s" % _phrase(entiere, 200)
    return None


def lire_choix_personnage(reponse: str, cartes: list) -> dict:
    try:
        d = _json_de(reponse)
    except ValueError as exc:
        raise ValueError("Place du personnage illisible : %s" % exc) from exc
    noms = {c["nom"] for c in cartes}
    choix = {k: _phrase((d or {}).get(k), 200) for k in ("pres_de", "action", "tenue")} if isinstance(d, dict) else {}
    if not all(choix.values()) or choix["pres_de"] not in noms:
        raise ValueError("Place du personnage illisible : il faut un élément du lieu, une action et une tenue.")
    choix["action"] = geste_silencieux(choix["action"])
    return choix


def vivant(carte: dict):
    """La phrase du mouvement propre d'une carte (feu, eau) ; None si elle ne bouge pas d'elle-même."""
    if carte.get("personne"):
        return None
    return next((phrase for motif, phrase in VIVANTS if motif.search(carte.get("description") or "")), None)


MOTS_DESCRIPTION = 500           # detailed_description : 350-500 mots (guide ref-en, skill h3-syntaxe)
MOTS_MIN = 350
# ce que montre tout panoramique sur place, dit seulement pour atteindre MOTS_MIN (v9, 08/10 : les clips de suite,
# qui ne redisent pas ce que le latent porte, faisaient 246 à 316 mots)
PAN_VISIBLE = (
    "The camera turns on the spot at eye level, so the near furniture and the far walls slide across the frame "
    "together, keeping their distances from each other.",
    "The horizon stays level: the vertical edges of the walls, openings and furniture stay upright and straight as "
    "they cross the frame.",
    "The light keeps the same direction, colour and brightness from the start of the shot to its end, and every "
    "shadow stays where it falls on the floor and the walls.",
    "Every surface keeps its texture and colour as it moves across the frame, with each edge and joint staying "
    "sharp.",
    "The focus stays deep and steady, so the far wall is as sharp as the nearest furniture all through the turn.",
)
# fin du groupe nominal d'une description (« A tall narrow window | with small leaded panes ») : virgule,
# préposition, ou participe suivi d'une préposition (« standing torch » reste entier, « standing on » coupe)
_PREPOSITIONS = r"(?:in|into|with|on|of|at|by|from|for|under|above|behind|beside|against|along|across|between|alone)"
# « of » ne coupe pas : « a stretch of bare wall » réduit à « a stretch » ne nomme plus rien (07/10)
_COUPE = _PREPOSITIONS.replace("|of|", "|")
_FIN_NOYAU = re.compile(r"[,:]|\s(?:showing|[a-z]+(?:ing|ed)\s+%s|(?:set|hung|bound)\s+%s|%s)\s"
                        % (_PREPOSITIONS, _PREPOSITIONS, _COUPE))


def _abrege(texte: str, court: bool) -> str:
    """`court` : la description réduite à son groupe nominal (« a large faded medieval tapestry ») ; une carte de
    groupe (« side by side, left to right: A…; B… ») garde tous ses éléments, chacun réduit."""
    if not court:
        return texte

    def noyau(t):
        m = _FIN_NOYAU.search(t, len(" ".join(t.split()[:2])))
        return t[:m.start()].strip() if m else t
    tete, deux, corps = texte.partition("left to right: ")
    if not deux:
        return noyau(texte)
    return tete + deux + "; ".join(noyau(p) for p in corps.split("; "))


_ANGLES = (("trois_quarts", "in three-quarter view"), ("dos", "from the back"), ("", "from the front"))


def _angle(nom: str) -> str:
    return next(a for cle, a in _ANGLES if cle in nom)


def _et(mots: list) -> str:
    return mots[0] if len(mots) == 1 else ", ".join(mots[:-1]) + " and " + mots[-1]


def roles_personne(noms: list, refs: list) -> str:
    """Le rôle de chaque image d'un personnage, d'après son nom (video_h3.VUES_TENUE) : gros plans du visage
    (`…visage…`), photos en pied ; l'angle de chacune."""
    visages = [(n, r) for n, r in zip(noms, refs) if "visage" in n]
    pieds = [(n, r) for n, r in zip(noms, refs) if "visage" not in n]
    parts = []
    if len(visages) == 1 and visages[0][0] == "perso_visage":      # le portrait de la fiche, sans la tenue
        parts.append("the face and hair in %s" % visages[0][1])
    elif visages:
        parts.append("the face, framed by the headwear, in %s, close-ups of the same face %s"
                     % (_et([r for _, r in visages]), _et([_angle(n) for n, _ in visages])))
    if pieds:
        parts.append("the clothing and the whole figure in %s, full-length photos of the same single person %s"
                     % (_et([r for _, r in pieds]), _et([_angle(n) for n, _ in pieds])))
    return "; ".join(parts)


def _essentielles(noms: list) -> list:
    """Les deux images sans lesquelles un personnage n'est plus lui : le premier gros plan du visage et la première
    photo en pied (les vues de face viennent en premier, video_h3.VUES_TENUE)."""
    visages = [n for n in noms if "visage" in n]
    pieds = [n for n in noms if "visage" not in n]
    return visages[:1] + pieds[:1]


def _choisir_sujets(sujets: list, place: int) -> list:
    """Les cartes d'un clip dans ses `place` images (clés déduites), 7 sujets au plus. Le personnage d'abord, puis
    l'élément près duquel il agit (`pres_de`), puis les autres. Le personnage n'y prend que ses deux images
    essentielles tant qu'une carte du clip resterait dehors : nommé sans son image, un élément est inventé (château,
    07/10 : les quatre vues du personnage ont chassé la cheminée du clip, H3 en a fait une seconde et y a mis une
    seconde fois le personnage)."""
    personnes = [c for c in sujets if c.get("personne")]
    pres = {c.get("pres_de") for c in personnes}
    ordre = personnes + [c for c in sujets if not c.get("personne") and c["nom"] in pres] + [
        c for c in sujets if not c.get("personne") and c["nom"] not in pres]

    def remplir(cartes):
        libre, gardes = place, []
        for c in cartes:
            n = len(c.get("images") or [c["nom"]])
            if n <= libre and len(gardes) < 7:
                gardes.append(c)
                libre -= n
        return gardes
    gardes = remplir(ordre)
    if len(gardes) < min(len(ordre), 7):
        reduits = [dict(c, images=_essentielles(c["images"])) if c.get("personne") and len(c.get("images") or []) > 2
                   else c for c in ordre]
        gardes = remplir(reduits)
    return gardes


def carte_de(cartes: list, element, lacet: float = 0.0):
    """Le nom de la carte qui montre `element` (élément du plan ou carte) : elle-même, le groupe qui le compte parmi
    ses `membres`, sinon la carte (hors mur nu) dont le secteur contient le centre de son emprise vu de la caméra ;
    None sans élément. Sans cela, l'élément près duquel le personnage agit, rangé dans un groupe, n'était pas mis en
    tête des images de son clip (`_choisir_sujets`)."""
    if element is None:
        return None
    nom = element["nom"]
    for c in cartes:
        if c["nom"] == nom or any(m.get("nom") == nom for m in c.get("membres") or []):
            return c["nom"]
    if "emprise" in element:
        x0, x1, z0, z1 = element["emprise"]
        cap = math.degrees(math.atan2((x0 + x1) / 2, (z0 + z1) / 2)) - lacet
        for c in cartes:
            if not c.get("mur_nu") and not c["nom"].startswith("mur_nu") and "a0" in c and \
                    (cap - c["a0"]) % 360.0 <= c["a1"] - c["a0"]:
                return c["nom"]
    return nom


def _mots_description(texte: str) -> int:
    return len(texte.split("detailed_description:")[1].split("overall_soundscape:")[0].split())


def invite_clip(consigne: dict, cartes: list, a: float, b: float, demi: float, suite: bool = False,
                arret: bool = True, fin_cle: bool = True, vue_fin: bool = False, coupe: dict = None) -> tuple:
    """L'invite d'un clip (`_invite_clip`), les éléments du départ décrits plus court tant que `detailed_description`
    dépasse 500 mots (château, 07/10 : un clip devant trois groupes de meubles en faisait 658)."""
    texte, images = _invite_clip(consigne, cartes, a, b, demi, suite, arret, fin_cle, False, vue_fin, coupe)
    if _mots_description(texte) > MOTS_DESCRIPTION:
        texte, images = _invite_clip(consigne, cartes, a, b, demi, suite, arret, fin_cle, True, vue_fin, coupe)
    return texte, images


def _invite_clip(consigne: dict, cartes: list, a: float, b: float, demi: float, suite: bool = False,
                 arret: bool = True, fin_cle: bool = True, court: bool = False, vue_fin: bool = False,
                 coupe: dict = None) -> tuple:
    """Les six sections Ref2VA (guide officiel h3-prompt-writing, ref-en ; skill h3-syntaxe) d'un clip du cap a au
    cap b ; rend (texte, noms des images dans l'ordre de leurs <Picture N> après les clés). Clip de tête :
    <Picture 1> clé de départ, <Picture 2> clé d'arrivée, puis les images des cartes ; `suite` (départ tenu par le
    latent du clip précédent) : la clé d'arrivée est <Picture 1>, les cartes suivent. Rien n'est nommé qui ne soit
    sur une image (un élément nommé sans sa carte, H3 l'invente : bibliothèque fantôme, 06/10). `arret=False` : la
    caméra passe la clé sans ralentir (sinon la chaîne s'arrête à chaque jointure). `fin_cle=False` : pas de clé
    d'arrivée (elle montrerait vide la place d'un personnage). Une carte peut porter plusieurs images (`images`,
    un personnage : photo de sa tenue et portrait) et `personne` (son action, dans `action`)."""
    piece, sens = consigne["piece"], "right" if b >= a else "left"
    gauche, droite = ("left", "right") if sens == "right" else ("right", "left")

    def allure(c):                  # ce que fait une personne : son geste à sa place, ou sa marche (08/10)
        if not c.get("marche"):
            return geste_silencieux(c.get("action"))
        # bornée (08/10, v12 : « walking … in the same direction as the camera turns », H3 l'a fait marcher au pas
        # de la caméra, 60° au lieu de 22°, jusqu'à la vue exacte qui l'a effacée au milieu du cadre)
        return "taking a few slow steps across the room %s, with calm natural steps, then standing still, %s" % (
            sens_marche(c), geste_silencieux(c.get("action")))

    def sens_marche(c):
        return MARCHE_SENS if c["marche"] == (1 if b >= a else -1) else MARCHE_CONTRE
    debut, fin = visibles(cartes, a, demi), visibles(cartes, b, demi)
    sujets = visibles(cartes, (a + b) / 2, demi + abs(b - a) / 2)
    if sens == "left":
        sujets = sujets[::-1]                       # dans l'ordre où la caméra les rencontre
    porte, vivants_portes, portes_gens = set(), [], []
    if suite:
        # tout ce qui est déjà dans le cadre au début d'un clip enchaîné : le latent du clip précédent le porte ; ni
        # nommé, ni étiqueté, ni en références. Redit avec sa carte, H3 en ajoute un second à côté de celui qu'il
        # voit : une seconde Leila (château, 07/10, clips 2 et 3), puis une seconde cheminée (même tour, clip 2).
        # Ce qui n'apparaît que dans ce clip garde ses images ; ce qui vit (feu) garde son mouvement, sans étiquette.
        # porté = son milieu est dans le cadre (une personne : dès qu'on la voit) ; un mur qui n'en montre qu'un
        # liseré au bord n'est pas porté : il garde sa carte (château v3, 07/10 : 4° de mur nu au bord droit, sa
        # carte retirée, H3 y a percé une porte)
        debut = [c for c in debut if c.get("personne") or abs(_ecart((c["a0"] + c["a1"]) / 2, a)) <= demi]
        porte = {c["nom"] for c in debut}
        vivants_portes = list(dict.fromkeys(vivant(c) for c in debut if vivant(c) and not c.get("personne")))
        portes_gens = [c for c in debut if c.get("personne")]
        sujets = [c for c in sujets if c["nom"] not in porte]
        debut = []
    p0, p1 = ("<Picture 1>", "<Picture 2>" if fin_cle else None) if not suite else (
        None, "<Picture 1>" if fin_cle else None)
    # sans clé d'arrivée (place d'un personnage peint) : la même vue exacte en référence seulement, pour que les murs
    # découverts sans épingle aient une image (château, 07/10 : 60° sans épingle ni vue, H3 a percé une porte)
    pv = None if fin_cle or not vue_fin else "<Picture 1>" if suite else "<Picture 2>"
    sujets = _choisir_sujets(sujets, IMAGES_MAX - (p0 is not None) - (p1 is not None) - (pv is not None))
    s = {c["nom"]: "<Subject %d>" % (i + 2) for i, c in enumerate(sujets)}
    noms = [c["nom"] for c in sujets]
    dans_debut, dans_fin = {c["nom"] for c in debut}, {c["nom"] for c in fin}
    part = abs(b - a) / (2 * demi)                  # amplitude = part du cadre qui change (base-en 4.3)
    mouvement = "pans %s" % sens + (" with small amplitude" if part < 0.25 else
                                    " with large amplitude" if part > 0.6 else "") + " at slow speed"
    image = 1 + (p0 is not None) + (p1 is not None) + (pv is not None)
    images = []                                     # noms des images après les clés, dans l'ordre des <Picture N>
    # coupé par H3 (`coupe`, 08/10, propriétaire : « ask leila to stop moving, perform a camera field of view change,
    # then restart leila movements, then cut the video transient ») : la fin est celle du [Shot 2]
    dernier = "[Shot 3]" if coupe else "[Shot 1]"
    defs = ([] if suite else ["%s is the first frame of [Shot 1], the view of %s before the camera turns."
                              % (p0, piece)])
    # sans degrés (skill h3-syntaxe §4, rejeu W2 du 09/10 : 41 demandes de tour) : l'amplitude est dans `mouvement`
    if p1:
        defs.append("%s is the last frame of %s, the view of %s where the camera's pan to the %s ends."
                    % (p1, dernier, piece, sens))
    if pv:
        defs.append("%s is the view of %s near the end of %s, close to where the camera's pan to the %s ends."
                    % (pv, piece, dernier, sens))
    vu = " and ".join(p for p in (p0, p1, pv) if p)
    defs.append("<Subject 1> is %s%s, with its walls, floor, ceiling and light."
                % (piece, " seen in %s" % vu if vu else " as the camera turns through it"))
    for c in sujets:
        noms_img = c.get("images") or [c["nom"]]
        refs = ["<Picture %d>" % (image + k) for k in range(len(noms_img))]
        image += len(noms_img)
        images += noms_img
        if c.get("personne") and len(refs) > 1:
            # ce que chaque image apporte (guide ref-en : sources mêlées, dire le rôle de chacune ; 07/10)
            defs.append("%s is %s: %s." % (s[c["nom"]], _minuscule(c["description"].rstrip(".")),
                                           roles_personne(noms_img, refs)))
        else:
            defs.append("%s is %s in %s." % (s[c["nom"]], _minuscule(c["description"].rstrip(".")),
                                              " and ".join(refs)))
    passe = ", ".join(s[n] for n in noms)
    vers = (" to %s" % p1) if p1 else (" toward the framing of %s" % pv) if pv else ""
    depart = ("from %s%s" % (p0, vers)) if p0 else ("continuing the pan of the previous shot without a cut%s" % vers)
    taches = (["video continuation"] if suite else []) + (["keyframe completion"] if p0 or p1 else []) + [
        "reference generation"]
    resume = ("[%s] A single continuous shot in which the camera %s through <Subject 1>, %s"
              % (" + ".join(taches), mouvement, depart)
              + (", passing %s." % passe if passe else
                 ", past what is already in view." if porte else ", along its plain walls."))
    if coupe:
        # franche (08/10, propriétaire : « par exemple close up ») : un gros plan entre deux plans larges
        resume = ("[%s] Three shots joined by two clean cuts, in which the camera %s through <Subject 1>, %s: in "
                  "[Shot 1] the person stops and stands still while the pan comes to rest; [Shot 2] is a close-up of "
                  "the same person, the camera still; [Shot 3] cuts back to the wide view, further to the %s, where "
                  "the same person still stands at the same place, then the pan starts again."
                  % (" + ".join(taches), mouvement, depart, sens))
    garde = ([] if suite else ["%s ([Shot 1] first frame): fully_preserved - the shot starts exactly on this frame."
                               % p0])
    if p1:
        garde.append("%s (%s last frame): fully_preserved - the shot ends exactly on this frame." % (p1, dernier))
    if pv:
        garde.append("%s (%s near the end): partially_preserved - the same walls, openings and furniture, in "
                     "the same places, as the camera reaches this framing." % (pv, dernier))
    garde.append("<Subject 1> (appears in [Shot 1]): fully_preserved - the same walls, floor, ceiling and light "
                  "throughout.")

    def carte(n):
        return next(c for c in sujets if c["nom"] == n)
    garde += [("%s (appears in [Shot 1]): fully_preserved - the same face, hair and clothing throughout." if
               carte(n).get("personne") else
               "%s (appears in [Shot 1]): fully_preserved - the same shape, colour and material throughout.") % s[n]
              for n in noms]

    def qui(n):                     # la première mention : le personnage par ce qu'il fait, la carte par elle-même
        c = carte(n)
        d = _minuscule(c["description"].rstrip("."))
        return "%s, %s, %s" % (s[n], d, allure(c)) if c.get("personne") else \
            "%s, %s, stands" % (s[n], _abrege(d, court))
    au_depart = ["%s %s" % (qui(n), place(carte(n), a, demi)) for n in noms if n in dans_debut]
    ouverture = ("[Shot 1] The shot begins from %s: at eye level, the camera stands in <Subject 1>." % p0 if p0 else
                 "[Shot 1] The shot continues the previous shot without a cut, opening on the exact framing where "
                 "it ended: at eye level, the camera stands in <Subject 1>.")
    phrases = [ouverture + (" " + "; ".join(au_depart) + "." if au_depart else
                            "" if porte else " A stretch of plain wall fills the frame.")]
    # ce que le latent porte reste à sa place dans la pièce, sans étiquette (07/10, château : rien ne le disait ; la
    # personne déjà dans le cadre a marché avec la caméra, « the people keep moving » seul)
    for c in portes_gens:
        if coupe:
            phrases.append("The person already in view %s, standing still at the same place in the room while the pan "
                           "slows and comes to rest." % ("slows down and stops walking" if c.get("marche") else
                                                         "keeps " + geste_silencieux(c.get("action"))))
            continue
        if c.get("marche"):
            phrases.append("The person already in view keeps %s, and moves through the room while the camera turns."
                           % allure(c))
            continue
        phrases.append("The person already in view does not walk: standing at the same place in the room, %s, the "
                       "person drifts toward the %s %s as the camera turns."
                       % (geste_silencieux(c.get("action")), gauche,
                          "of the frame" if c["nom"] in dans_fin else "edge and slides out of the frame"))
    if porte - {c["nom"] for c in portes_gens}:
        phrases.append("Everything already in view at the start keeps its place in the room and drifts toward the %s "
                       "edge of the frame as the camera turns." % gauche)
    # ce qui vit et que le latent porte : son mouvement, sans le renommer
    for phrase in vivants_portes:
        phrases.append("Wherever they are already in view, %s, all through the shot." % phrase.replace("its ", "the ", 1))
    # ce qui bouge se dit tout de suite après l'ouverture, avant les meubles qui « restent immobiles » (07/10 : dit
    # en dernier, après huit éléments immobiles, le personnage et le feu sont restés figés)
    bougent = [(n, vivant(carte(n))) for n in noms if vivant(carte(n))]
    gens = [n for n in noms if carte(n).get("personne")]
    # le geste dit en petits mouvements continus, jamais une pose (07/10 : « warming her hands » seul, dit deux
    # fois « staying in the same place », a donné une figure figée ; l'essai du fauteuil, qui bougeait, disait
    # « keeps reading calmly, … runs a finger along a line of text »)
    for n in gens:
        if coupe:
            phrases.append("In [Shot 1] %s %s, standing still at the same place in the room while the pan slows and "
                           "comes to rest; the gaze shifts, the folds of the clothing stir, the lips stay closed. The "
                           "same face, hair and clothing; there is only one %s in the room."
                           % (s[n], "slows down and stops walking" if carte(n).get("marche") else
                              "keeps " + geste_silencieux(carte(n)["action"]), s[n]))
            continue
        if carte(n).get("marche"):
            phrases.append("Throughout the shot %s keeps %s: the legs take one step after another on the floor, the "
                           "arms swing gently, the gaze shifts, the folds of the clothing stir, the lips stay closed; "
                           "never a frozen pose. The same face, hair and clothing; there is only one %s in the room."
                           % (s[n], allure(carte(n)), s[n]))
            continue
        phrases.append("Throughout the shot %s keeps moving, %s: the hands, head and shoulders move gently and "
                       "continuously, the gaze shifts, the folds of the clothing stir, the lips stay closed; never a "
                       "frozen pose. The same face, hair and clothing; there is only one %s in the room."
                       % (s[n], geste_silencieux(carte(n)["action"]), s[n]))
    # une phrase par mouvement, pas par élément (sept torches faisaient sept fois la même phrase)
    for phrase in dict.fromkeys(p for _, p in bougent):
        qui_bouge = [s[n] for n, p in bougent if p == phrase]
        phrases.append("In %s, %s, all through the shot." % (
            ", ".join(qui_bouge[:-1]) + " and " + qui_bouge[-1] if len(qui_bouge) > 1 else qui_bouge[0],
            phrase.replace("its ", "the ", 1)))
    if coupe:
        # la personne reste dans le cadre à travers la coupe : du côté où le pan l'emporte, à la même place
        qui_coupe = next((s[n] for n in gens), "the same person")
        marche_coupe = next((carte(n) for n in gens if carte(n).get("marche")), None) or next(
            (c for c in portes_gens if c.get("marche")), None)
        geste = geste_silencieux(next((carte(n)["action"] for n in gens), None) or next(
            (c.get("action") for c in portes_gens), None))
        phrases.append("[Shot 2] At %s, the camera cuts to a close-up of %s, framed from the chest up: the face, the "
                       "shoulders and the hands fill the frame, sharp and detailed, <Subject 1> softly out of focus "
                       "behind. %s keeps %s; the gaze shifts, the lips stay closed. The camera holds still."
                       % (_horodatage(coupe["t_s"]), qui_coupe, qui_coupe[:1].upper() + qui_coupe[1:], geste))
        phrases.append("[Shot 3] At %s, the camera cuts back to the wide view of <Subject 1>, further to the %s, from "
                       "the same place at eye level: %s stands still at the %s of the frame, at the same place in the "
                       "room, then %s, as the pan starts again." % (
                           _horodatage(coupe["t2_s"]), sens, qui_coupe, gauche,
                           ("takes a few slow steps again %s, with calm natural steps"
                            % sens_marche(marche_coupe)) if marche_coupe
                           else "keeps the same small gestures"))
    revele =[s[n] for n in noms if n not in dans_debut]
    phrases.append("The camera %s, revealing %s." % (mouvement, ", ".join(revele) if revele else
                                                     "more of the plain walls of <Subject 1>"))
    # Seule la caméra bouge : un élément « entre » parce que le cadre tourne vers lui. Dit d'une personne,
    # « enters … comes into full view » la faisait entrer en marchant, une seconde fois (château, 07/10).
    for n in noms:
        reste = (allure(carte(n)) if carte(n).get("marche") else
                 "staying in the same place, %s" % geste_silencieux(carte(n)["action"]) if carte(n).get("personne") else
                 "keeping its shape, colour and place in the room")
        if n in dans_debut and n not in dans_fin:
            phrases.append("As the camera turns, %s drifts toward the %s edge and slides out of the frame."
                           % (s[n], gauche))
        elif n in dans_debut:
            phrases.append("%s drifts from %s to %s across the frame, %s." % (s[n], droite, gauche, reste))
        elif n in dans_fin:
            phrases.append("As the camera turns, %s comes into view at the %s edge of the frame, %s."
                           % (s[n], droite, allure(carte(n)) if carte(n).get("marche") else "already in place" + (
                               ", " + geste_silencieux(carte(n)["action"]) if carte(n).get("personne") else "")))
        else:
            phrases.append("As the camera turns, %s comes into view at the %s edge, drifts across the frame and "
                           "slides out on the %s, %s." % (s[n], droite, gauche, reste))
    phrases.append("The floor and the base of the walls run as one continuous line across the frame while the view "
                   "turns, and the light stays soft and even.")
    # « is at », jamais « sits at » : dit d'une personne, H3 la faisait s'asseoir (château, 07/10)
    arrivee = ["%s is %s" % (s[n], place(carte(n), b, demi)) for n in noms if n in dans_fin]
    if p1:
        phrases.append(("The pan slows and settles, and the shot ends on %s" % p1 if arret else
                        "Keeping its steady speed, the pan reaches the end of the shot, and the shot ends on %s" % p1)
                       + " with its framing, spacing and composition"
                       + (", where " + ", ".join(arrivee) + "." if arrivee else ", a stretch of plain wall."))
    else:
        phrases.append("Keeping its steady speed, the pan reaches the end of the shot"
                       + (" close to the framing of %s, showing the same walls and furniture in the same places" % pv
                          if pv else "")
                       + (", where " + ", ".join(arrivee) + "." if arrivee else "."))
    quoi = sorted({"the flames" if "flames" in p else "the water" for p in [p for _, p in bougent] + vivants_portes}) + (
        ["the people"] if gens or any(c.get("personne") and c["nom"] in porte for c in cartes) else [])
    # « the people keep moving » seul se lisait marcher (07/10) : leurs gestes, à leur place
    choses = [q for q in quoi if q != "the people"]
    marchent = any(carte(n).get("marche") for n in gens) or any(c.get("marche") for c in portes_gens)
    reste_fin = ([" and ".join(choses) + " keep moving"] if choses else []) + (
        ["the people walk slowly through the room with natural steps" if marchent else
         "the people keep their small gestures where they stand, without walking"] if "the people" in quoi else [])
    phrases.append(("Each of the three shots is one continuous take, joined by two clean cuts" if coupe else
                    "The whole shot is one continuous take") + "; the walls, openings and furniture stay perfectly still"
                   + (", while %s." % " and ".join(reste_fin) if reste_fin else "."))
    style = ("The target video is a live-action, cinematic interior shot of %s, with a calm atmosphere. %s"
             % (piece, "Apart from the camera, only %s move." % " and ".join(quoi) if quoi else
                "Only the camera moves."))
    # sous MOTS_MIN : la matière des murs (celle des cartes de mur nu, vue à chaque image) puis ce que montre tout
    # panoramique sur place ; rien qui ne soit visible
    murs = next((c["description"].split(": ", 1)[1] for c in cartes if c.get("mur_nu") and ": " in c["description"]
                 and not c["description"].startswith("the open view")), "")
    ajouts = (["All along the turn, <Subject 1> shows %s." % _minuscule(murs.rstrip("."))] if murs else []) + \
        list(PAN_VISIBLE)
    while ajouts and len((style + " " + " ".join(phrases)).split()) < MOTS_MIN:
        phrases.insert(len(phrases) - 1, ajouts.pop(0))
    texte = "\n".join(["subject_definitions:", *defs, "", "summary:", resume, "", "retention_analysis:", *garde, "",
                       "detailed_description:", style, " ".join(phrases), "",
                       "overall_soundscape:", ambiance_propre(consigne.get("ambiance")), "",
                       "non_diegetic_music:", "N/A", ""])
    return texte, images


def _horodatage(t_s: float) -> str:
    """00:02.125 : le temps d'un plan dans l'invite (guide base-en, « [Shot 2] At 00:03.500 »)."""
    return "%02d:%06.3f" % (int(t_s // 60), t_s % 60)


def decouper_ffmpeg(png: bytes, x0: int, x1: int) -> bytes:
    """La bande [x0, x1[ (pixels) d'une image clé, en PNG."""
    r = subprocess.run(["ffmpeg", "-v", "error", "-f", "png_pipe", "-i", "pipe:0", "-vf",
                        "crop=%d:ih:%d:0" % (max(2, x1 - x0), x0), "-f", "image2pipe", "-vcodec", "png", "pipe:1"],
                       input=png, capture_output=True, timeout=60)
    if r.returncode or not r.stdout:
        raise ValueError("Découpe impossible : %s" % r.stderr.decode(errors="replace")[-200:])
    return r.stdout


def decouper_boite(png: bytes, boite) -> bytes:
    """Le rectangle (x0, y0, x1, y1, pixels) d'une image, en PNG."""
    x0, y0, x1, y1 = (int(v) for v in boite)
    r = subprocess.run(["ffmpeg", "-v", "error", "-f", "png_pipe", "-i", "pipe:0", "-vf",
                        "crop=%d:%d:%d:%d" % (max(2, x1 - x0), max(2, y1 - y0), x0, y0), "-f", "image2pipe",
                        "-vcodec", "png", "pipe:1"], input=png, capture_output=True, timeout=60)
    if r.returncode or not r.stdout:
        raise ValueError("Découpe impossible : %s" % r.stderr.decode(errors="replace")[-200:])
    return r.stdout


def _data_url(image: bytes) -> str:
    genre = "jpeg" if image[:3] == b"\xff\xd8\xff" else "webp" if image[:4] == b"RIFF" else "png"
    return "data:image/%s;base64,%s" % (genre, base64.b64encode(image).decode())


# --- Le tour, étape par étape -------------------------------------------------------------------------------------

class Arret(Exception):
    """Une étape impossible : le tour s'arrête là, et l'état dit pourquoi."""


class Attente(Exception):
    """Le plan attend le client (« rien ne part en calcul payant avant valider ») : le fil s'arrête, sans erreur.
    Avec un nom d'étape : le mode « controle » attend que le propriétaire valide cette étape."""


A_VALIDER = "plan_a_valider"
# 08/10, propriétaire : « 2 modes : automatic and with my control where each steps can be suppress, modified,
# visualize » (docs/PLAN_DEUX_MODES.md) ; en « controle », le tour s'arrête après chaque étape faite
MODES = ("auto", "controle")
ETAPE_A_VALIDER = "etape_a_valider"


class Tour:
    """`appel(methode, chemin, corps)` -> (code, json) : les routes du Studio ; `chat(consigne, images)` -> texte ;
    `panorama(photo, texte, graine, pas, **plan)` -> {nom: octets} (geometrie.json, pano.png, cle_NNN.png,
    carte_<nom>.png…), Arret sinon ; `mesure(photo)` -> {geometrie.json, grille.json} (PLAN 21.6 étape 1 ; sans
    elle, le tour d'avant le plan : cartes nommées par le chat sur les images clés) ; `decouper(png, x0, x1)` -> png."""

    # « composite » (M15, 08/10) : le décor exact recollé autour de ce qui vit, avant la 4K ; tour continu seulement
    ETAPES = ("consigne", "mesure", "plan", "panorama", "cartes", "personnage", "troncons", "montage", "composite",
              "finition")

    def __init__(self, etat: dict, dossier: Path, appel: Callable, chat: Callable, panorama: Callable,
                 decouper: Callable = decouper_ffmpeg, dormir: Callable = time.sleep, mesure: Callable = None,
                 relecteur: Callable = None, personne: Callable = None, peindre: Callable = None,
                 gros_plan: Callable = None):
        self.etat, self.dossier, self.appel, self.chat = etat, Path(dossier), appel, chat
        self.panorama, self.decouper, self.dormir, self.mesure_ = panorama, decouper, dormir, mesure
        # `personne(fiche, tenue)` -> {"nom", "description", "tenue": png, "visage": png} : la fiche du personnage
        # et la photo de sa tenue (faite par l'image du Studio si elle n'existe pas encore)
        self.personne_ = personne
        # `peindre(pano, cap, fx, texte, images)` -> (pano png, {cap, demi}) : le personnage ajouté par l'image du
        # Studio à la vue de ce cap, et seul ce qui a changé recollé dans le panorama (tour360_pano.coller)
        self.peindre = peindre
        # `gros_plan(pano, cap, fx, boite, texte, images, graine)` -> png VUE_L x VUE_H : le gros plan du personnage
        # vu au cap `cap` dans `pano`, sous la boîte `boite` de cette vue (Tour._gros_plan)
        self.gros_plan = gros_plan
        # le relecteur du plan : un modèle plus fort que celui qui propose (propriétaire, 06/10), même forme que chat
        self.relecteur = relecteur or chat

    def ecrire(self):
        chemin = self.dossier / "tour.json"
        chemin.parent.mkdir(parents=True, exist_ok=True)
        provisoire = chemin.with_suffix(".tmp")
        provisoire.write_text(json.dumps(self.etat, ensure_ascii=False, indent=1), encoding="utf-8")
        provisoire.replace(chemin)

    def noter(self, etape: str, **quoi):
        self.etat["etape"] = etape
        self.etat["journal"].append(dict({"le": round(time.time()), "etape": etape}, **quoi))
        self.ecrire()

    def route(self, methode: str, chemin: str, corps=None) -> dict:
        code, rendu = self.appel(methode, chemin, corps)
        if code != 200:
            detail = rendu.get("detail") if isinstance(rendu, dict) else rendu
            raise Arret("%s %s : %s %s" % (methode, chemin, code, str(detail)[:600]))
        return rendu

    def reussi(self, jid: str, quoi: str) -> dict:
        debut = time.time()
        while True:
            job = self.route("GET", "/jobs/" + jid)
            if job.get("status") not in ("queued", "running"):
                break
            if time.time() - debut > ATTENTE_MAX_S:
                raise Arret("%s : le travail %s n'a pas fini en %d s." % (quoi, jid, ATTENTE_MAX_S))
            self.dormir(ATTENTE_PAS_S)
        if job.get("status") != "succeeded":
            raise Arret("%s a échoué : %s" % (quoi, str(job.get("error") or job.get("status"))[:600]))
        return job

    def _photo(self) -> bytes:
        return (self.dossier / "photo.png").read_bytes()

    def _cle(self, cap: int) -> bytes:
        return (self.dossier / "cles" / ("cle_%03d.png" % (cap % 360))).read_bytes()

    def _caps(self) -> list:
        return list(range(0, 360, self.etat["pas"]))

    # --- les étapes ---
    def consigne(self):
        try:
            if self.etat.get("texte"):
                c = lire_consigne(self.chat(CONSIGNE_DESSIN_TEXTE % _phrase(
                    self.etat["description"] or self.etat["nom"], 1400), []))
            else:
                c = lire_consigne(self.chat(CONSIGNE_DESSIN % _phrase(self.etat["description"], 1400),
                                            [_data_url(self._photo())]))
        except ValueError as exc:
            raise Arret(str(exc)) from exc
        self.etat["consigne"] = c
        self.noter("consigne", piece=c["piece"])

    def mesure(self):
        """PLAN 21.6 étape 1 : MoGe mesure la pièce (ici ou chez Modal) avant que le chat n'en propose le plan."""
        if self.etat.get("texte"):        # sans photo, le repère vient du plan (étape « plan »)
            return
        fichiers = self.mesure_(self._photo())
        if "geometrie.json" not in fichiers or "grille.json" not in fichiers:
            raise Arret("La mesure de la pièce n'a pas rendu geometrie.json et grille.json.")
        (self.dossier / "grille.json").write_bytes(fichiers["grille.json"])
        self.etat["mesure"] = json.loads(fichiers["geometrie.json"])
        self.noter("mesure", piece=self.etat["mesure"]["piece"], retraits=self.etat["mesure"].get("retraits"))

    def plan(self):
        """Le chat propose le plan au sol ; le tour attend que le client le valide (route « plan/valider »)."""
        if not self.etat.get("plan") and self.etat.get("texte"):
            # sans photo (étape 6) : le chat imagine le plan en mètres, son repère vient avec
            try:
                plan, geo, remarques = plan_piece.lire_texte(self.chat(
                    plan_piece.consigne_plan_texte(self.etat["description"] or self.etat["nom"]), []))
            except ValueError as exc:
                raise Arret(str(exc)) from exc
            self.etat.update(plan=plan, mesure=geo, plan_remarques=remarques, plan_historique=[])
            self.noter("plan_propose", elements=len(plan["elements"]), dehors=bool(plan.get("dehors")))
            self.etat["plan_relecture"] = relire_plan(self.etat, self.relecteur, None)
            self.noter("plan_relu", corrige=self.etat["plan_relecture"]["corrige"],
                       problemes=len(self.etat["plan_relecture"]["problemes"]))
        if not self.etat.get("plan"):
            geo = self.etat["mesure"]
            grille = json.loads((self.dossier / "grille.json").read_text(encoding="utf-8"))
            try:
                plan, remarques = plan_piece.lire_proposition(self.chat(
                    plan_piece.consigne_plan(self.etat["description"] or self.etat["nom"], geo),
                    [_data_url(self._photo())]), geo, grille)
            except ValueError as exc:
                raise Arret(str(exc)) from exc
            self.etat.update(plan=plan, plan_remarques=remarques, plan_historique=[])
            self.noter("plan_propose", elements=len(plan["elements"]))
            self.etat["plan_relecture"] = relire_plan(self.etat, self.relecteur, self._photo())
            self.noter("plan_relu", corrige=self.etat["plan_relecture"]["corrige"],
                       problemes=len(self.etat["plan_relecture"]["problemes"]))
        self._personnage_au_plan()
        if not self.etat.get("plan_valide"):
            raise Attente()

    def panorama_(self):
        plan = self.etat.get("plan") if self.etat.get("plan_valide") else None
        extra = {}
        texte = texte_dessin(self.etat["consigne"])
        if plan:
            geo = self.etat["mesure"]
            extra = {"geo": geo, "scene": plan_piece.scene_du_plan(plan, geo),
                     "cartes": [{k: c[k] for k in ("nom", "a0", "a1", "haut", "bas")}
                                for c in plan_piece.cartes_du_plan(plan, geo)]}
            texte = plan_piece.texte_panorama(self.etat["consigne"]["piece"], plan, geo,
                                              photo=not self.etat.get("texte"))
        elif self.etat.get("texte"):
            raise Arret("Un lieu sans photo se peint d'après son plan validé.")
        photo = None if self.etat.get("texte") else self._photo()
        fichiers = self.panorama(photo, texte, self.etat["graine"], self.etat["pas"], **extra)
        manque = [n for n in ["geometrie.json", "pano.png"] + ["cle_%03d.png" % c for c in self._caps()]
                  + ["carte_%s.png" % c["nom"] for c in extra.get("cartes", [])] if n not in fichiers]
        if manque:
            raise Arret("Le panorama n'a pas rendu : %s." % ", ".join(manque))
        (self.dossier / "cles").mkdir(parents=True, exist_ok=True)
        for nom, octets in fichiers.items():
            if re.fullmatch(r"cle_\d{3}\.png", nom):
                (self.dossier / "cles" / nom).write_bytes(octets)
            elif re.fullmatch(r"carte_[a-z0-9_]+\.png", nom):
                (self.dossier / "cartes").mkdir(parents=True, exist_ok=True)
                (self.dossier / "cartes" / nom[len("carte_"):]).write_bytes(octets)
            elif nom in ("pano.png", "maquette.png", "geometrie.json", "temps.json"):
                (self.dossier / nom).write_bytes(octets)
        geo = json.loads(fichiers["geometrie.json"])
        self.etat["geometrie"] = {k: geo.get(k) for k in ("hauteur", "plafond", "piece", "lacet", "tangage", "fx",
                                                          "fx_vue")}
        try:
            self.etat["temps_panorama"] = json.loads(fichiers.get("temps.json") or "{}")
        except ValueError:
            pass
        self.noter("panorama", geometrie=self.etat["geometrie"])

    def cartes(self):
        if self.etat.get("plan") and self.etat.get("plan_valide"):
            # PLAN 21.6 étape 3 : azimuts et découpes calculés depuis la maquette ; le chat n'a écrit que les
            # descriptions, dans le plan
            cartes = [dict(c, vue=0, x0=0, x1=0) for c in plan_piece.cartes_du_plan(self.etat["plan"],
                                                                                     self.etat["mesure"])]
            self.etat["cartes"] = cartes
            self.noter("cartes", nombre=len(cartes), depuis="plan")
            self.controler_cartes(cartes)
            return
        caps, fx = self._caps(), float(self.etat["geometrie"]["fx_vue"])
        try:
            cartes = lire_cartes(self.chat(CONSIGNE_CARTES % (len(caps), self.etat["pas"], CARTES_MAX),
                                           [_data_url(self._cle(c)) for c in caps]), caps, fx)
        except ValueError as exc:
            raise Arret(str(exc)) from exc
        dossier = self.dossier / "cartes"
        dossier.mkdir(parents=True, exist_ok=True)
        for c in cartes:
            x0, x1 = round(c["x0"] / 1000 * VUE_L), round(c["x1"] / 1000 * VUE_L)
            try:
                (dossier / (c["nom"] + ".png")).write_bytes(self.decouper(self._cle(caps[c["vue"]]), x0, x1))
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                self.noter("carte_sans_image", nom=c["nom"], erreur=str(exc)[:200])
        self.etat["cartes"] = cartes
        self.noter("cartes", nombre=len(cartes))

    def _absents(self, cartes: list) -> list:
        images = [_data_url((self.dossier / "cartes" / (c["nom"] + ".png")).read_bytes()) for c in cartes]
        try:
            return lire_controle_cartes(self.chat(consigne_controle_cartes(cartes), images), cartes)
        except ValueError as exc:
            raise Arret(str(exc)) from exc

    def controler_cartes(self, cartes: list):
        """Chaque carte du plan montre-t-elle son élément ? Un élément absent du panorama (château, 07/10 : la
        seconde cheminée peinte en buffet) y est repeint par Qwen à sa place, à la place de ce qu'on y voit, puis
        sa carte relue ; s'il manque encore, le tour s'arrête : il ne se rattrape pas dans la vidéo."""
        avec = [c for c in cartes if (self.dossier / "cartes" / (c["nom"] + ".png")).is_file()]
        if not avec:
            return
        absents = self._absents(avec)
        self.noter("cartes_controlees", absents=absents)
        if absents and self.peindre is None:
            raise Arret("Le panorama n'a pas peint : %s. Repeindre le panorama (autre graine) avant le tour."
                        % "; ".join("%s (on voit : %s)" % (a["nom"], a["vu"]) for a in absents))
        fx = float(self.etat["geometrie"]["fx_vue"])
        for a in absents:
            c = next(x for x in avec if x["nom"] == a["nom"])
            cap = (c["a0"] + c["a1"]) / 2
            boite = boite_element(c, cap, fx)
            vu = a["vu"]
            for essai in range(ESSAIS_PEINTURE):
                try:
                    pano, ajout = self.peindre((self.dossier / "pano.png").read_bytes(), cap, fx,
                                               texte_element_qwen(c["description"], vu), [], boite=boite,
                                               graine=GRAINE + essai)
                    carte = decouper_boite(ajout["apres"], boite)
                except ValueError as exc:
                    self.noter("element_non_repeint", nom=c["nom"], raison=str(exc)[:200])
                    continue
                (self.dossier / "cartes" / (c["nom"] + ".png")).write_bytes(carte)
                encore = self._absents([c])
                self.noter("element_repeint", nom=c["nom"], essai=essai + 1, present=not encore)
                if not encore:
                    (self.dossier / "pano.png").write_bytes(pano)
                    break
                vu = encore[0]["vu"]
            else:
                raise Arret("%s manque au panorama, même repeint (on voit : %s)." % (c["nom"], vu))

    def _choisir_personnage(self, elements: list):
        """Le chat choisit près de quel élément (`elements` : [{nom, description}]) le personnage se tient, ce qu'il
        y fait et la tenue du lieu, pour ce que le client n'a pas fixé."""
        p = self.etat["personnage"]
        if p.get("pres_de") and p.get("action") and p.get("tenue"):
            return
        try:
            choix = lire_choix_personnage(self.chat(consigne_personnage(
                self.etat["consigne"]["piece"], elements), []), elements)
        except ValueError as exc:
            raise Arret(str(exc)) from exc
        p.update({k: p.get(k) or choix[k] for k in ("pres_de", "action", "tenue")})

    def _personnage_au_plan(self):
        """Le personnage sur le plan au sol (07/10, propriétaire : « the 2d layout shall include Leila ») : sa place
        se voit et se valide avec le plan, devant l'élément choisi, du côté de la caméra."""
        plan = self.etat.get("plan")
        if not (self.etat.get("personnage") and plan) or plan.get("personnage") or self.personne_ is None:
            return
        self._choisir_personnage(plan["elements"])
        point = plan_piece.place_personnage(plan, self.etat["personnage"]["pres_de"], sens=self._sens_marche())
        if point:
            plan["personnage"] = dict(point, nom=self.personne_(self.etat["personnage"]["fiche"], None)["nom"])
            self.noter("personnage_au_plan", **plan["personnage"])

    def _sens_marche(self):
        """+1 / -1 : le sens où marche le personnage, à contre-sens du premier clip du tour (propriétaire, après
        v12) ; None s'il ne marche pas."""
        if not (self.etat.get("personnage") or {}).get("marche"):
            return None
        premier = chaine.chemin(lire_camera_etat(self.etat))[0][0]
        return -1 if premier["b"] >= premier["a"] else 1

    def _personnage_repris(self, p: dict):
        """La peinture du personnage déjà acceptée par une course précédente de ce tour, si c'est le même
        personnage et que ses panoramas sont encore là ; None sinon. Château v15e, 09/10 : la reprise après un arrêt
        au gros plan repeignait tout, le juge l'a mise ailleurs, à une place sans trajet, et le tour s'est arrêté
        avant le gros plan."""
        fait = self.etat.get("personnage_peint")
        if not (fait and self.etat.get("plan_valide") and fait.get("pour") == cle_personnage(p)):
            return None
        fichiers = ("pano.png", "pano_sans_personnage.png") + (("pano_arret.png",) if fait.get("arret") else ())
        return fait if all((self.dossier / f).is_file() for f in fichiers) else None

    def personnage(self):
        """Un personnage dans le tour (07/10, propriétaire : « add Leila in all the scene with the appropriate
        dressing », puis « the 360° shall be done continuously as before ; the 2d layout shall include Leila ») : sa
        place vient du plan au sol (sinon de l'élément que le chat choisit) ; ses images viennent de sa fiche
        (portrait de face, photos en pied dans la tenue du lieu : face, trois-quarts, dos) ; il est PEINT dans le
        panorama (image du Studio), si bien que les épingles du tour le montrent et que le tour reste épinglé
        partout ; il devient une carte à plusieurs images, ses épingles espacées comme celles d'un feu."""
        p = self.etat.get("personnage")
        if not p:
            return
        if self.personne_ is None or self.peindre is None:
            raise Arret("Ce Studio ne sait pas encore placer un personnage dans un tour.")
        cartes = [c for c in self.etat["cartes"] if not c.get("personne")]
        # un plan validé avant que le personnage n'arrive (tour importé, ou repris) : sa place au plan d'abord
        if self.etat.get("plan_valide"):
            self._personnage_au_plan()
        self._choisir_personnage(cartes)
        fiche = self.personne_(p["fiche"], None)
        plan = self.etat.get("plan") if self.etat.get("plan_valide") else None
        point = (plan or {}).get("personnage")
        sens, repris = self._sens_marche(), self._personnage_repris(p)
        if repris:
            point = plan["personnage"] = dict(repris["point"], nom=(point or {}).get("nom"))
        elif point and sens is not None and plan_piece.fin_marche(plan, point, sens) is None:
            # une place sans sol pour marcher (château v15e, 09/10) : une autre place, avant toute peinture
            autre = plan_piece.place_personnage(plan, p["pres_de"], sens=sens)
            if autre is None:
                raise Arret("%s ne peut pas marcher : aucune place près de « %s » n'a de sol libre à côté d'elle, à "
                            "contre-sens du tour." % (fiche["nom"], p["pres_de"]))
            point = plan["personnage"] = dict(autre, nom=point.get("nom"))
            self.noter("personnage_deplace", x=point["x"], z=point["z"], raison="marche")
        pres = next((e for e in (plan or {}).get("elements") or [] if e["nom"] == p["pres_de"]), None) or next(
            (c for c in cartes if c["nom"] == p["pres_de"]), None)
        if point:
            vise = math.degrees(math.atan2(point["x"], point["z"])) - float(self.etat["mesure"]["lacet"])
        elif pres is not None and "a0" in pres:
            vise = (pres["a0"] + pres["a1"]) / 2
        else:
            raise Arret("Le personnage se tient près de « %s », qui n'est pas un élément du lieu." % p["pres_de"])
        vise = round((vise + 180) % 360 - 180, 1)
        images = self.personne_(p["fiche"], p["tenue"])
        dossier = self.dossier / "cartes"
        dossier.mkdir(parents=True, exist_ok=True)
        # recette du 07/10 : des vues SÉPARÉES dans la tenue, chacune à pleine définition (pas de planche : réduite
        # d'un bloc, elle dédouble) — deux gros plans du visage coiffe comprise, deux photos en pied cadrées en
        # hauteur (video_h3.VUES_TENUE) ; sans elles, le portrait de la fiche et la photo de la tenue
        vues = images.get("vues") or {}
        refs = ({"perso_" + v: b for v, b in vues.items()} if vues else
                {"perso_visage": images["visage"], "perso_tenue": images["tenue"]})
        for nom, octets in refs.items():
            (dossier / (nom + ".png")).write_bytes(octets)
        vierge = self.dossier / "pano_sans_personnage.png"
        if not vierge.is_file():
            vierge.write_bytes((self.dossier / "pano.png").read_bytes())
        fx = float(self.etat["geometrie"]["fx_vue"])
        hc = (self.etat.get("geometrie") or {}).get("hauteur") or (self.etat.get("mesure") or {}).get("hauteur")
        if point and hc:
            # à sa place du plan : Qwen sous le masque de son volume, avec ses vues dans la tenue (visage de face et
            # de trois-quarts, en pied de trois-quarts)
            boite = boite_personne(point, float(hc), fx)
            photos = [b for b in (vues.get("visage_face") or images["visage"], vues.get("visage_trois_quarts"),
                                  vues.get("pied_trois_quarts") or vues.get("pied_face") or images["tenue"]) if b]
            texte = texte_personnage_qwen(p["action"], p["tenue"], len(photos))
        else:
            boite, photos = None, [vues.get("visage_face") or images["visage"], vues.get("pied_face") or images["tenue"]]
            texte = texte_personnage_pano(self.etat["consigne"]["piece"], p["action"], p["tenue"])
        if repris:
            bande, demi_bande = float(repris["bande"]), float(repris["demi_bande"])
            self.noter("personnage_repris", x=point["x"], z=point["z"], arret=bool(repris.get("arret")))
        else:
            # la vue avant / après jugée par le chat (château, 07/10 : une cheminée inventée) ; d'autres essais, puis
            # l'arrêt, jamais un panorama faux
            raison, essayes, refus = "", [], []
            for essai in range(ESSAIS_PEINTURE):
                try:
                    pano, ajout = self.peindre(vierge.read_bytes(), vise, fx, texte, photos,
                                               **({"boite": boite, "graine": GRAINE + essai} if boite else {}))
                except ValueError as exc:
                    raison = str(exc)
                    continue
                if float(ajout["demi"]) > DEMI_AJOUT_MAX:
                    raison = "l'image a changé %.0f° de la pièce" % (2 * float(ajout["demi"]))
                else:
                    raison = verdict_peinture(self.chat(CONSIGNE_PEINTURE, [_data_url(v) for v in (
                        ajout["avant"], ajout["apres"], *gros_plans(ajout, boite))]))
                    if raison is None:
                        break
                # gardé pour qu'on voie ce que l'image a changé
                (self.dossier / ("pano_refuse_%d.png" % (essai + 1))).write_bytes(pano)
                self.noter("peinture_refusee", demi=ajout["demi"], cap=ajout["cap"], raison=raison)
                # mêlée à quelque chose ou coupée à sa place du plan : ce que le plan ignore (une torche au mur derrière
                # sa tête, château v4, 07/10) y resterait ; l'essai suivant la peint à une autre place libre
                if boite and point and raison.startswith(("un meuble se mêle", "la personne n'est pas entière")):
                    essayes.append(math.degrees(math.atan2(point["x"], point["z"])))
                    autre = plan_piece.place_personnage(plan, p["pres_de"], eviter=essayes, sens=sens)
                    if autre:
                        point = dict(autre, nom=point.get("nom"))
                        plan["personnage"] = point
                        vise = round((math.degrees(math.atan2(point["x"], point["z"]))
                                      - float(self.etat["mesure"]["lacet"]) + 180) % 360 - 180, 1)
                        boite = boite_personne(point, float(hc), fx)
                        self.noter("personnage_deplace", x=point["x"], z=point["z"])
                        # une autre place est une autre tentative : la garde du même refus repart de zéro (dsh3-14,
                        # 08/10 : vise peut rester le même quand le point et la boîte changent)
                        refus.clear()
                refus.append((motif_refus(raison), vise))
                if meme_refus(refus):
                    self.noter("meme_refus", ou="peinture", raison=raison)
                    raise Arret("%s n'a pas pu être peinte dans le panorama : %s" % (fiche["nom"], raison))
            else:
                raise Arret("%s n'a pas pu être peinte dans le panorama : %s" % (fiche["nom"], raison))
            (self.dossier / "pano.png").write_bytes(pano)
            bande, demi_bande = float(ajout["cap"]), float(ajout["demi"])
        # la carte = le corps, pas la bande changée : l'ombre portée l'élargissait jusqu'à 36°, et l'invite la disait
        # dans le cadre quand son corps n'y était pas (château, 07/10 : une seconde Leila est entrée). Le corps est
        # là où l'on a demandé de la peindre (milieu de la vue), ramené dans la bande changée.
        cap, demi = bande + max(-demi_bande, min(demi_bande, _ecart(vise, bande))), LARGEUR_PERSONNE
        # qui marche (08/10) : de sa place peinte, de côté, à contre-sens du tour (propriétaire, après v12 : « marche
        # bornée à contre-sens de la caméra » ; dans le sens du tour, H3 la faisait marcher au pas de la caméra) ; sa
        # carte couvre tout le trajet, si bien que son secteur reste sans épingle et que l'invite la fait marcher
        a0, a1, marche = cap - demi, cap + demi, None
        fin = None
        if p.get("marche"):
            fin = plan_piece.fin_marche(plan, point, sens) if point else None
            if fin is None:
                raise Arret("%s ne peut pas marcher depuis sa place : pas de sol libre à côté d'elle, à contre-sens "
                            "du tour." % fiche["nom"])
            plan["personnage"]["fin"] = fin
            cap_fin = cap + _ecart(math.degrees(math.atan2(fin["x"], fin["z"])), math.degrees(
                math.atan2(point["x"], point["z"])))
            a0, a1, marche = min(a0, cap_fin - demi), max(a1, cap_fin + demi), sens
            self.noter("personnage_marche", x=fin["x"], z=fin["z"], cap_fin=round(cap_fin, 1))
        if not repris and point:
            # gardée pour une reprise : la peinture acceptée, sa place et son trajet (dsh3-14, 09/10)
            repris = self.etat["personnage_peint"] = {
                "pour": cle_personnage(p), "point": {"x": point["x"], "z": point["z"]}, "bande": bande,
                "demi_bande": demi_bande}
            self.ecrire()
        if fin is not None and p.get("coupe") and not (repris or {}).get("arret"):
            self._peindre_arret(fin, float(hc), fx, p["tenue"], photos, fiche["nom"])
            if repris:
                repris["arret"] = True
                self.ecrire()
        if p.get("coupe"):
            # le gros plan d'après la première coupe, là où elle se tient à la coupe (08/10 : coupe franche)
            if not (point and hc):
                raise Arret("Le gros plan de %s demande sa place au plan du lieu." % fiche["nom"])
            self._gros_plan(self.dossier / ("pano_arret.png" if marche else "pano.png"),
                            plan["personnage"]["fin"] if marche else point, float(hc), fx, p, photos, fiche["nom"])
        self.etat["cartes"] = cartes + [{
            "nom": "perso", "personne": True, "dans_pano": True, "images": list(refs),
            "pres_de": carte_de(cartes, pres, float((self.etat.get("mesure") or {}).get("lacet") or 0.0)),
            "description": "%s, wearing %s" % (sans_nom(_phrase(fiche["description"], 160), fiche["nom"]),
                                               p["tenue"]),
            "action": p["action"], "a0": round(a0, 1), "a1": round(a1, 1),
            **({"marche": marche} if marche else {})}]
        camera = self.etat.get("reglages_camera") or {}
        if camera.get("camera", "tour_droite") in ("tour_droite", "tour_gauche"):
            # un tour complet part où l'on veut : ses deux clés de groupe à 90° du personnage, hors de son secteur
            self.etat["reglages_camera"] = dict(lire_camera_etat(self.etat),
                                                cap_depart=round((a0 + demi - 90 + 180) % 360 - 180, 1))
        self.noter("personnage", pres_de=p["pres_de"], tenue=p["tenue"], action=p["action"], cap=round(cap, 1),
                   cap_vise=vise, demi=round(demi, 1), au_plan=bool(point))

    def _peindre_arret(self, arret: dict, hc: float, fx: float, tenue: str, photos: list, nom: str):
        """L'image d'après la coupe voulue (08/10, propriétaire : « rely on a rough 3D for the registration and
        apply a global start image ») : la personne peinte là où elle s'arrête, dans le panorama vide
        (`pano_arret.png`) ; sa vue exacte s'épingle juste après la coupe de H3 (tour360_chaine.demande_groupe),
        si bien que H3 ne devine plus sa place dans le nouveau cadre. Refusée à chaque essai : l'arrêt."""
        vierge = (self.dossier / "pano_sans_personnage.png").read_bytes()
        vise = round((math.degrees(math.atan2(arret["x"], arret["z"])) - float(self.etat["mesure"]["lacet"])
                      + 180) % 360 - 180, 1)
        boite = boite_personne(arret, hc, fx)
        texte = texte_personnage_qwen(ACTION_ARRET, tenue, len(photos))
        vu = {"raison": "", "ajout": None}

        def faire(e):
            try:
                pano, vu["ajout"] = self.peindre(e["vierge"], e["vise"], e["fx"], e["texte"], e["photos"],
                                                 boite=e["boite"], graine=GRAINE + e["essai"] - 1)
            except ValueError as exc:
                vu["raison"] = str(exc)
                raise
            return {"pano_arret.png": pano}

        def juger(sorties):
            ajout = vu["ajout"]             # par la fermeture : ses octets (avant/après) ne sont pas une sortie de l'étape
            if float(ajout["demi"]) > DEMI_AJOUT_MAX:
                raison = "l'image a changé %.0f° de la pièce" % (2 * float(ajout["demi"]))
            else:
                raison = verdict_peinture(self.chat(CONSIGNE_PEINTURE, [_data_url(v) for v in (
                    ajout["avant"], ajout["apres"], *gros_plans(ajout, boite))]))
            if raison is not None:
                vu["raison"] = raison
                self.noter("peinture_arret_refusee", cap=vise, raison=raison)
            return raison

        etape = flux.Etape("peinture_arret", entrees=("vierge", "vise", "fx", "boite", "texte", "photos"),
                           sorties=("pano_arret.png",), fonction=faire, juge=juger, essais=ESSAIS_PEINTURE)
        try:
            flux.executer(etape, {"vierge": vierge, "vise": vise, "fx": fx, "boite": boite, "texte": texte,
                                  "photos": photos}, self.dossier, self._noter_flux("peinture_arret", vu),
                          arret=flux.arret_motif_exact, erreurs_comme_refus=False, sauter=False)
        except Arret:
            raise Arret("%s n'a pas pu être peinte là où elle s'arrête : %s" % (nom, vu["raison"])) from None
        self.noter("personnage_arret_peint", cap=vise)

    def _noter_flux(self, ou: str, vu: dict):
        """`noter` de flux.executer -> le journal du tour (W4). « sans_progres » devient le « meme_refus »
        d'aujourd'hui ; les « essai » de flux vont au journal sans changer etat["etape"] (Tour.noter le ferait) ;
        « saute » n'arrive pas (sauter=False)."""
        def noter(quoi, **champs):
            if quoi == "sans_progres":
                self.noter("meme_refus", ou=ou, raison=vu["raison"])
                return
            champs["pour"] = champs.pop("etape", ou)       # flux passe etape=<nom> : il écraserait la clé du journal
            self.etat["journal"].append(dict(champs, le=round(time.time()), etape="flux_" + quoi))
            self.ecrire()
        return noter

    def _gros_plan(self, source: Path, place: dict, hc: float, fx: float, p: dict, photos: list, nom: str):
        """Le gros plan d'après la première coupe (08/10, propriétaire : « les coupes hard doivent être franches et pas
        marginales ; par exemple close up ») : fait par l'image du Studio depuis sa vue à la coupe (`source`, où elle
        est peinte à cette place) et ses photos, jugé par le chat ; `gros_plan.png`, épinglé après la coupe. Le
        panorama (4096 px) ne le donne pas : son visage y tient en 60 px. Refusé à chaque essai : l'arrêt."""
        if self.gros_plan is None:
            raise Arret("Ce Studio ne sait pas faire le gros plan d'une coupe.")
        cap = round((math.degrees(math.atan2(place["x"], place["z"])) - float(self.etat["mesure"]["lacet"])
                     + 180) % 360 - 180, 1)
        boite = boite_personne(place, hc, fx)
        mode = p.get("gros_plan") or GROS_PLAN_MODE
        if mode == "references":
            # sans masque : la pièce vide au même cadre (pas d'elle floue à remplacer), puis elle d'après ses photos
            source, texte, option = self.dossier / "pano_sans_personnage.png", texte_gros_plan_refs(
                p["action"], p["tenue"], len(photos)), {"mode": mode}
        else:
            texte, option = texte_gros_plan(p["action"], p["tenue"], len(photos)), {}
        vu = {"raison": "", "essai": 0, "recolle": None}

        def faire(e):
            vu["essai"], vu["recolle"] = e["essai"], None
            try:
                png = self.gros_plan(e["source"], e["cap"], e["fx"], e["boite"], e["texte"], e["photos"],
                                     GRAINE + e["essai"] - 1, **option)
            except ValueError as exc:
                vu["raison"] = str(exc)
                raise
            if isinstance(png, tuple):
                png, vu["recolle"] = png
            return {"gros_plan.png": png}

        def juger(sorties):
            if vu["recolle"] is not None:
                self.noter("gros_plan_recolle", essai=vu["essai"], **vu["recolle"])
            raison = verdict_gros_plan(self.chat(CONSIGNE_GROS_PLAN, [_data_url(v) for v in
                                                                      [sorties["gros_plan.png"]] + photos[:2]]))
            if raison is not None:
                vu["raison"] = raison
                self.noter("gros_plan_refuse", raison=raison, mode=mode)
            return raison

        etape = flux.Etape("gros_plan", entrees=("source", "cap", "fx", "boite", "texte", "photos", "mode"),
                           sorties=("gros_plan.png",), fonction=faire, juge=juger, essais=ESSAIS_PEINTURE)
        try:
            flux.executer(etape, {"source": source.read_bytes(), "cap": cap, "fx": fx, "boite": boite,
                                  "texte": texte, "photos": photos, "mode": mode}, self.dossier,
                          self._noter_flux("gros_plan", vu), arret=flux.arret_motif_exact,
                          erreurs_comme_refus=False, garder_refus=True, sauter=False)
        except Arret:
            raise Arret("Le gros plan de %s n'a pas pu être fait : %s" % (nom, vu["raison"])) from None
        self.noter("gros_plan", cap=cap, mode=mode)

    def _zones(self, demi: float) -> list:
        """Les secteurs (caps de la caméra) où une vue exacte épinglée figerait ce qui bouge : un personnage peint
        dans le panorama, un feu ou de l'eau (épingles espacées) ; un personnage absent du panorama (aucune épingle :
        la vue exacte montre sa place vide)."""
        zones = []
        ecart = float(self.etat.get("ecart_vivant") or ECART_VIVANT)    # None : la place vide, aucune clé
        for c in self.etat["cartes"]:
            if c.get("personne"):
                zones.append((c["a0"] - demi - MARGE_ZONE, c["a1"] + demi + MARGE_ZONE,
                              ecart if c.get("dans_pano") else None))
            elif vivant(c) and GRANDS_VIVANTS.search(c.get("description") or ""):
                zones.append((c["a0"] - demi - MARGE_ZONE, c["a1"] + demi + MARGE_ZONE, ecart))
        return zones

    def _groupes(self) -> list:
        """Les groupes du chemin de la caméra, avec l'invite et les cartes de chaque clip ; écrits une fois, la
        reprise et la route du groupe les relisent."""
        if not self.etat.get("groupes") or self.etat.get("invites_de") != SIGNATURE_INVITES:
            demi = math.degrees(math.atan(VUE_L / 2 / float(self.etat["geometrie"]["fx_vue"])))
            # un personnage peint avant le 07/10 n'a pas `pres_de` sur sa carte : le journal le garde
            pres_note = next((j.get("pres_de") for j in reversed(self.etat.get("journal") or [])
                         if j.get("etape") == "personnage"), None)
            for c in self.etat["cartes"]:
                if c.get("personne") and not c.get("pres_de") and pres_note:
                    c["pres_de"] = pres_note
            # une carte sans image ne se nomme pas : nommée sans image, H3 l'invente
            cartes = [c for c in self.etat["cartes"]
                      if all((self.dossier / "cartes" / (n + ".png")).is_file() for n in c.get("images") or [c["nom"]])]
            zones = self._zones(demi)
            # ni clé de groupe ni clé de fin de clip sur la place d'un personnage : vide, elle l'efface ; peinte,
            # elle le fige (le skill h3-syntaxe : « garder l'épingle finale hors de ce secteur »)
            personnes = [c for c in self.etat["cartes"] if c.get("personne")]
            vides = [(c["a0"] - demi - MARGE_ZONE, c["a1"] + demi + MARGE_ZONE, None) for c in personnes]
            groupes = []
            chemin = chaine.chemin(lire_camera_etat(self.etat))
            if vides:
                chemin = jusqu_a_sortie(chemin, vides)
            if any(chaine.dans(chemin[0][0]["a"], a0, a1) for a0, a1, _ in vides):
                raise Arret("Le tour part d'une vue où le personnage se tient : choisissez un autre départ.")
            if any(chaine.dans(chemin[-1][-1]["b"], a0, a1) for a0, a1, _ in vides):
                raise Arret("Le tour finit sur la place du personnage : choisissez un autre départ.")
            # continu par défaut (08/10, propriétaire, v11 : « she disappears abruptly, better to rely on h3 for that in
            # continuous mode ») : depuis que les groupes se lient par le latent, H3 la filme jusqu'à sa sortie du
            # cadre ; la coupe sautait 34° et l'effaçait d'un coup
            coupes = [[dict(c, coupe=False) for c in clips] for clips in chemin]
            # une coupe voulue (`coupe_personnage`) : H3 la fait — elle s'arrête, coupe sur son gros plan, retour au
            # plan large où elle se tient, elle repart ; les deux images d'après les coupes sont épinglées (le gros
            # plan, puis la vue exacte du panorama où elle est peinte à l'arrêt) : sans elles, H3 lissait la coupe
            # (v13c, 08/10)
            if self.etat.get("coupe_personnage") or (self.etat.get("personnage") or {}).get("coupe"):
                placer_coupes(coupes, personnes, vides, demi, self.etat.get("apercu") is True)
                for c in (c for clips in coupes for c in clips if c.get("coupe_h3")):
                    c["coupe_h3"]["depart"] = True
            for clips in coupes:
                for c in clips:
                    sur = [p for p, (a0, a1, _) in zip(personnes, vides) if chaine.dans(c["b"], a0, a1)]
                    c["fin"] = not sur
                    # peint, le personnage est sur la vue d'arrivée : elle reste en référence, sans épingle
                    # qui marche a quitté sa place peinte : la vue d'arrivée la montrerait au départ
                    c["vue_fin"] = bool(sur) and all(p.get("dans_pano") and not p.get("marche") for p in sur)
                # lié : le groupe reprend là où le précédent s'est arrêté, et le prolonge par son latent (skill
                # h3-syntaxe) ; la coupe sur un personnage reste une coupe (le secteur sauté n'est pas filmé)
                avant = groupes[-1]["clips"][-1] if groupes else None
                lie = bool(avant) and not avant.get("coupe") and abs(_ecart(avant["b"], clips[0]["a"])) < 1e-6
                faits = [invite_clip(self.etat["consigne"], cartes, c["a"], c["b"], demi, suite=i > 0 or lie,
                                     arret=c["arret"], fin_cle=c["fin"], vue_fin=c["vue_fin"],
                                     coupe=c.get("coupe_h3"))
                         for i, c in enumerate(clips)]
                groupes.append({"clips": clips, "invites": [t for t, _ in faits], "sujets": [n for _, n in faits],
                                "lie": lie})
            # un chemin découpé ou lié autrement : les rendus des anciens groupes ne correspondent plus
            if [(g["clips"], g.get("lie", False)) for g in self.etat.get("groupes") or []] != \
                    [(g["clips"], g["lie"]) for g in groupes]:
                self.etat["troncons"] = []
            self.etat["groupes"] = groupes
            self.etat["zones"] = zones
            self.etat["invites_de"] = SIGNATURE_INVITES
            self.ecrire()
        return self.etat["groupes"]

    def troncons(self):
        # un groupe à refaire seul est vidé (None) : les autres gardent leur rendu, sauf le groupe lié qui le suit
        # (il prolonge son latent)
        groupes = self._groupes()      # d'abord : un chemin redécoupé remplace la liste des rendus
        faits = self.etat.setdefault("troncons", [])
        for k in range(len(groupes)):
            if k < len(faits) and faits[k]:
                continue
            lance = self.etat.get("groupe_lance") or {}
            if lance.get("groupe") != k:       # lancé une seule fois : une reprise attend le même travail
                if k + 1 < len(faits) and groupes[k + 1].get("lie"):
                    faits[k + 1] = None
                job = self.route("POST", "/video-h3/fiches/%s/tour360/%s/groupe/%d"
                                 % (self.etat["fiche"], self.etat["id"], k), {})
                lance = self.etat["groupe_lance"] = {"groupe": k, "job": job["id"]}
                self.noter("troncon_lance", groupe=k + 1, job=job["id"], clips=len(groupes[k]["clips"]))
            try:
                self.reussi(lance["job"], "Le groupe %d" % (k + 1))
            except Arret:
                self.etat.pop("groupe_lance", None)    # échoué : la reprise le relance
                raise
            if k < len(faits):
                faits[k] = lance["job"]
            else:
                faits.append(lance["job"])
            self.etat.pop("groupe_lance", None)
            self.noter("troncon", groupe=k + 1, job=lance["job"])

    def montage(self):
        n = len(self.etat["troncons"])
        if n == 1:      # un tour arrêté à la sortie du personnage tient en un groupe : il est déjà le film
            self.etat["film"] = self.etat["troncons"][0]
            self.noter("montage", job=self.etat["film"], seul=True)
            return
        film = self.route("POST", "/video-h3/montage", {"clips": self.etat["troncons"],
                                                        "scenario": "Tour 360° : " + self.etat["nom"],
                                                        "lieux": ["tour"] * n})
        self.reussi(film["id"], "Le montage")
        self.etat["film"] = film["id"]
        self.noter("montage", job=film["id"])

    def composite(self):
        """M15 (08/10, propriétaire : « composite v14 n'est pas mal », « porte-le pour le mode continu ») : le décor
        exact du panorama, chemin redressé à vitesse égale, et seul ce qui vit (feu, eau, personnage) pris à H3
        (tour360_composite) ; le film devient le composite, la finition part de lui. Un tour à coupe franche
        (`coupe_h3`) garde le montage de H3. Un composite qui échoue n'arrête pas le tour : le montage de H3 reste
        le film, l'état le dit (`composite.sans`), et une reprise ne le relance pas."""
        if any(c.get("coupe_h3") for g in self.etat.get("groupes") or [] for c in g["clips"]):
            self.noter("composite_saute", raison="coupe franche : le montage de H3 reste le film")
            return
        c = self.etat.get("composite") or {}
        base = self.etat["film"]
        if c.get("job") and base == c["job"]:      # reprise après le composite : le film de H3 est gardé à part
            base = c.get("film_h3")
        if c.get("film_h3") != base or c.get("troncons") != self.etat["troncons"]:
            c = {"film_h3": base, "troncons": list(self.etat["troncons"])}    # autres groupes : à refaire
        self.etat["composite"] = c
        if c.get("sans"):
            self.etat["film"] = c["film_h3"]
            return
        try:
            if not c.get("job"):
                c["job"] = self.route("POST", "/video-h3/fiches/%s/tour360/%s/composite"
                                      % (self.etat["fiche"], self.etat["id"]), {})["id"]
                self.noter("composite_lance", job=c["job"])
            self.reussi(c["job"], "Le décor exact")
        except Arret as exc:      # pas de carte ici, budget, poids absents : le tour reste celui de H3
            c["sans"] = str(exc)[:300]
            self.etat["film"] = c["film_h3"]
            self.noter("composite_sans", erreur=c["sans"])
            return
        self.etat["film"] = c["job"]
        self.noter("composite", job=c["job"], film_h3=c["film_h3"])

    def _travail(self, cle: str, quoi: str, lancer: Callable) -> str:
        """Un morceau de la finition : lancé une seule fois (son numéro gardé dans l'état), attendu, rendu."""
        f = self.etat.setdefault("finition", {})
        if not f.get(cle):
            f[cle] = lancer()["id"]
            self.noter("finition_lancee", morceau=cle, job=f[cle])
        self.reussi(f[cle], quoi)
        return f[cle]

    def finition(self):
        reglages = dict(FINITION_DEFAUT, **(self.etat.get("reglages_finition") or {}))
        f = self.etat.setdefault("finition", {})
        base = film = self.etat["film"]
        if reglages["4k"]:
            fid = self._travail("finalisation", "La 4K", lambda: self.route(
                "POST", "/video-h3/finaliser", {"job": film, "echelle": "4k", "ou": self.etat["ou"]}))
            film = self.route("GET", "/jobs/" + fid).get("finalisation", {}).get("film") or ""
            if not film:
                raise Arret("La 4K n'a pas rendu de film.")
        if reglages["musique"] and not f.get("sans_musique"):
            try:
                chanson = self._travail("chanson", "La musique", lambda: self.route(
                    "POST", "/chanson/creer", {"style": reglages["musique"], "lora": True, "duree": "1",
                                               # un tour tourné ici a sa musique ici aussi (propriétaire, 06/10 :
                                               # « music local too ») ; sinon chez Modal, comme avant
                                               "ou": "ici" if self.etat["ou"] == "maison" else "modal",
                                               "titre": "Tour 360° : " + self.etat["nom"]}))
                film = self._travail("musique", "La pose de la musique", lambda: self.route(
                    "POST", "/video-h3/musique", {"film": film, "chanson": chanson, "debut_s": 0,
                                                  "volume": MUSIQUE_VOLUME, "fondu_s": MUSIQUE_FONDU_S}))
            except Arret as exc:      # sans musique, le tour reste un tour
                f["sans_musique"] = str(exc)[:300]
                self.noter("finition_sans_musique", erreur=f["sans_musique"])
        if reglages["fluide"] and not f.get("sans_fluide"):
            mesure = base if film != base else ""
            try:
                film = self._travail("fluide", "Les 60 images/s", lambda: self.route(
                    "POST", "/video-h3/fluidifier", dict({"job": film}, **({"chemin": mesure} if mesure else {}))))
            except Arret as exc:      # pas de carte ici, par exemple : le tour reste à 24 images/s, l'état le dit
                f["sans_fluide"] = str(exc)[:300]
                self.noter("finition_sans_fluide", erreur=f["sans_fluide"])
        if reglages["compresser"]:
            try:
                film = self._travail("compresse", "La compression", lambda: self.route(
                    "POST", "/video-h3/compresser", {"job": film}))
            except Arret as exc:      # rien de gagné : le film non compressé reste le bon
                self.noter("finition_sans_compression", erreur=str(exc)[:300])
        f["film"] = film
        self.etat["film_final"] = film
        self.noter("finition", job=film)

    def derouler(self):
        try:
            for etape in self.ETAPES:
                if etape in self.etat["faites"]:
                    # une étape faite et pas encore validée retient le tour, même après une reprise
                    if self.etat.get("mode") == "controle" and etape not in self.etat.setdefault("validees", []):
                        raise Attente(etape)
                    continue
                # sans mesure (tour d'avant le plan, ou panorama déjà fait) : ni mesure ni plan
                if etape in ("mesure", "plan") and ((self.mesure_ is None and not self.etat.get("texte"))
                                                    or "panorama" in self.etat["faites"]):
                    continue
                getattr(self, etape + "_" if etape == "panorama" else etape)()
                self.etat["faites"].append(etape)
                self.ecrire()
                if self.etat.get("mode") == "controle" and etape not in self.etat.setdefault("validees", []):
                    raise Attente(etape)
            self.etat["statut"] = "fini"
        except Attente as exc:
            if exc.args:
                self.etat.update(statut=ETAPE_A_VALIDER, etape_a_valider=exc.args[0])
            else:
                self.etat["statut"] = A_VALIDER
        except Arret as exc:
            self.etat.update(statut="arrete", erreur=str(exc))
        except Exception as exc:  # noqa: BLE001 -- l'état dit la panne, le fil ne meurt pas muet
            self.etat.update(statut="arrete", erreur="%s : %s" % (type(exc).__name__, str(exc)[:600]))
        self.noter(self.etat["statut"])


PLAN_HISTORIQUE_MAX = 30


def relire_plan(etat: dict, chat: Callable, photo=None) -> dict:
    """Le relecteur : un second appel du chat reçoit le texte, la photo, le plan proposé et les constats calculés
    (recouvrements, passages bouchés, place sur la photo), et rend le plan amélioré s'il le faut. Une relecture
    en échec ne bloque pas le tour : le plan proposé reste, et l'état le dit."""
    plan, geo = etat["plan"], etat["mesure"]
    propose, problemes = plan, []
    for tour in range(plan_piece.RELECTURES_MAX):
        # un plan corrigé qui garde des défauts calculés repasse une fois (06/10, validation : relecteur indulgent)
        if tour and not plan_piece.defauts(plan, geo):
            break
        try:
            reponse = chat(plan_piece.consigne_relecture(etat.get("description") or etat.get("nom") or "", plan,
                                                         geo, photo is not None), [_data_url(photo)] if photo else [])
            vus, corrige, remarques = plan_piece.lire_relecture(reponse, geo)
        except (Arret, ValueError) as exc:
            if not tour:
                return {"problemes": ["Relecture impossible (%s) : plan proposé gardé." % _phrase(str(exc), 160)],
                        "corrige": False}
            break
        problemes += [p for p in vus if p not in problemes]
        if corrige is None:
            break
        plan = corrige
        etat.update(plan=corrige, plan_remarques=(etat.get("plan_remarques") or []) + remarques,
                    plan_propose=propose)
        plan_piece.recaler_geo(geo, plan)
    return {"problemes": problemes[:plan_piece.RELECTURE_MAX], "corrige": plan is not propose}


def retoucher_plan(etat: dict, message: str, chat: Callable, photo: bytes) -> dict:
    """Le client écrit (« déplace le canapé contre la fenêtre »), le chat rend le plan modifié ; l'ancien plan est
    gardé dans l'historique. ValueError si le tour n'attend pas son plan, ou si la réponse est illisible (le plan
    ne change pas)."""
    if etat.get("statut") != A_VALIDER or not etat.get("plan"):
        raise ValueError("Ce tour n'attend pas la validation de son plan.")
    message = _phrase(message, 600)
    if not message:
        raise ValueError("Écrivez ce qu'il faut changer au plan.")
    reponse = chat(plan_piece.consigne_retouche(etat["plan"], message), [_data_url(photo)] if photo else [])
    plan, remarques = plan_piece.lire_plan(plan_piece._json_de(reponse), etat["mesure"])
    historique = etat.setdefault("plan_historique", [])
    historique.append({"le": round(time.time()), "message": message, "avant": etat["plan"]})
    del historique[:-PLAN_HISTORIQUE_MAX]
    avant = historique[-1]["avant"].get("personnage")
    point = plan_piece.place_personnage(plan, (etat.get("personnage") or {}).get("pres_de")) if avant else None
    if point:                       # le personnage reste devant son élément, même déplacé
        plan["personnage"] = dict(point, nom=avant["nom"])
    etat.update(plan=plan, plan_remarques=remarques)
    plan_piece.recaler_geo(etat["mesure"], plan)
    etat["journal"].append({"le": round(time.time()), "etape": "plan_retouche", "message": message})
    return etat


def valider_plan(etat: dict) -> dict:
    if etat.get("statut") != A_VALIDER or not etat.get("plan"):
        raise ValueError("Ce tour n'attend pas la validation de son plan.")
    etat.update(plan_valide=True, statut="en cours", erreur="")
    if "plan" not in etat["faites"]:
        etat["faites"].append("plan")
    if "plan" not in etat.setdefault("validees", []):     # valider le plan, c'est valider son étape
        etat["validees"].append("plan")
    etat["journal"].append({"le": round(time.time()), "etape": "plan_valide"})
    return etat


def valider_etape(etat: dict, nom: str) -> dict:
    """Mode « controle » : le propriétaire a vu l'étape `nom` et la garde ; le tour peut reprendre."""
    if etat.get("statut") != ETAPE_A_VALIDER or etat.get("etape_a_valider") != nom:
        raise ValueError("Ce tour n'attend pas la validation de l'étape « %s »." % nom)
    etat["validees"] = etat.get("validees") or []
    if nom not in etat["validees"]:
        etat["validees"].append(nom)
    etat.update(statut="en cours", etape_a_valider="", erreur="")
    etat["journal"].append({"le": round(time.time()), "etape": "etape_validee", "nom": nom})
    return etat


def lire_mode(mode) -> str:
    mode = mode or "auto"
    if mode not in MODES:
        raise ValueError("Mode du tour : « auto » ou « controle ».")
    return mode


def changer_mode(etat: dict, mode) -> dict:
    """Passer en automatique valide ce qui attendait ; passer sous contrôle ne revient pas sur les étapes déjà
    faites (elles sont tenues pour vues) et arrête après la prochaine."""
    mode = lire_mode(mode)
    etat["validees"] = list(dict.fromkeys((etat.get("validees") or []) + list(etat.get("faites") or [])))
    if etat.get("statut") == ETAPE_A_VALIDER:
        etat.update(statut="en cours", etape_a_valider="")
    etat["mode"] = mode
    etat["journal"].append({"le": round(time.time()), "etape": "mode", "mode": mode})
    return etat


def lire_finition(reglages) -> dict:
    """{4k, musique (style ou ""), fluide, compresser} ; ce qui manque prend FINITION_DEFAUT. ValueError sinon."""
    if reglages in (None, ""):
        return dict(FINITION_DEFAUT)
    if not isinstance(reglages, dict) or set(reglages) - set(FINITION_DEFAUT):
        raise ValueError("Finition : 4k, musique, fluide, compresser.")
    sortie = dict(FINITION_DEFAUT, **reglages)
    for k in ("4k", "fluide", "compresser"):
        sortie[k] = bool(sortie[k])
    sortie["musique"] = _phrase(sortie["musique"] or "", 300)
    return sortie


# Une coupe franche, jamais un saut de cadre marginal (08/10, propriétaire, après v14b : « les coupes hard doivent être
# franches et pas marginales ; par exemple close up, sinon le moindre défaut se voit ») : plan large, coupe sur le gros
# plan du personnage (son image épinglée), coupe de retour sur le plan large là où le pan serait arrivé.
COUPE_PART = 0.3         # la 1re coupe (gros plan) à 30 % du clip : avant, le temps de s'arrêter
COUPE_RETOUR = 0.75      # la 2e coupe (retour au plan large) à 75 % : 2,2 s de gros plan sur un clip de 5 s
COUPE_RESTE_MIN = 10.0   # degrés de pan au moins après le retour, jusqu'à la clé d'arrivée
COUPE_SAUT_MIN = 10.0    # degrés : en deçà, deux cadres d'un même plan large ne font pas une coupe (composite)
TRANSITOIRE = chaine.TRANSITOIRE


def cap_arret(carte: dict) -> float:
    """Le cap où le personnage se tient à la coupe : le bout de son trajet s'il marche, sa place sinon."""
    if carte.get("marche") == 1:
        return carte["a1"] - LARGEUR_PERSONNE
    if carte.get("marche") == -1:
        return carte["a0"] + LARGEUR_PERSONNE
    return (carte["a0"] + carte["a1"]) / 2


def placer_coupes(groupes: list, personnes: list, vides: list, demi: float, apercu: bool) -> None:
    """Une coupe faite par H3 (08/10, propriétaire : « ask leila to stop moving, perform a camera field of view
    change, then restart leila movements, then cut the video transient »), franche (08/10, après v14b : « par
    exemple close up ») : dans le dernier clip, jusqu'à celui où la caméra quitte la place de chaque personne, où
    elle est dans le cadre à l'instant de la coupe — qui marche à contre-sens s'arrête avant le clip de sortie (v13b,
    v14 : la coupe y était écartée sans un mot). `coupe_h3` = {part : la coupe sur son gros plan, dans le clip ;
    retour : la coupe de retour au plan large ; vers : le cap du plan large au retour, là où le pan serait arrivé ;
    t_s, t2_s : leurs temps dans l'invite ; image, image2 : leurs images dans la vidéo du groupe}. Rien si aucun
    clip ne la montre à la coupe. Tous les clips sauf le tout premier prolongent un latent (tour continu)."""
    longueurs = chaine.APERCU["longueurs"] if apercu else (chaine.LONGUEUR_1, chaine.LONGUEUR_SUITE)
    garde = demi - LARGEUR_PERSONNE          # écart au centre du cadre où la personne reste entière
    for p, (a0, a1, _) in zip(personnes, vides):
        h = cap_arret(p)
        retenue = None
        for k, clips in enumerate(groupes):
            sortie = False
            rendues = 0
            for i, c in enumerate(clips):
                tete = k == 0 and i == 0
                n = longueurs[0] if tete else longueurs[1] - chaine.CONTEXTE
                s = 1 if c["b"] >= c["a"] else -1
                vers = c["a"] + COUPE_RETOUR * (c["b"] - c["a"])
                if abs(_ecart(c["a"] + COUPE_PART * (c["b"] - c["a"]), h)) <= garde and \
                        s * (c["b"] - vers) >= COUPE_RESTE_MIN:
                    retenue = (c, rendues, n, tete, vers)
                rendues += n
                if chaine.dans(c["a"], a0, a1) and not chaine.dans(c["b"], a0, a1):
                    sortie = True
                    break
            if sortie:
                break
        if retenue:
            c, rendues, n, tete, vers = retenue
            dans_clip, dans_clip2 = round(COUPE_PART * (n - 1)), round(COUPE_RETOUR * (n - 1))
            t, t2 = (dans_clip, dans_clip2) if tete else (chaine.CONTEXTE + dans_clip, chaine.CONTEXTE + dans_clip2)
            c["coupe_h3"] = {"vers": round(vers, 2), "part": COUPE_PART, "retour": COUPE_RETOUR,
                             "image": rendues + dans_clip, "image2": rendues + dans_clip2,
                             "t_s": round(t / video_h3.IMAGES_PAR_SECONDE, 3),
                             "t2_s": round(t2 / video_h3.IMAGES_PAR_SECONDE, 3)}


def jusqu_a_sortie(chemin: list, vides: list) -> list:
    """Le chemin arrêté au clip où la caméra quitte pour la dernière fois la place d'un personnage (08/10,
    propriétaire : « inutile de faire les derniers clips du 360° quand Leila n'est plus là ») ; ce clip finit le
    tour et ralentit sur sa clé (`arret`). Un chemin qui ne la croise jamais reste tel quel."""
    plats = [(k, c) for k, clips in enumerate(chemin) for c in clips]

    def croise(c):
        return any(chaine.dans(c["a"] + (c["b"] - c["a"]) * j / 12, a0, a1) for j in range(13) for a0, a1, _ in vides)
    derniers = [i for i, (_, c) in enumerate(plats) if croise(c)]
    if not derniers or derniers[-1] == len(plats) - 1:
        return chemin
    garde = plats[:derniers[-1] + 1]
    sortie = []
    for k, c in garde:
        if len(sortie) <= k:
            sortie.append([])
        sortie[k].append(dict(c))
    sortie[-1][-1]["arret"] = True
    return sortie


def couper_sur_personnage(groupes: list, vides: list) -> list:
    """Le chemin coupé là où la caméra quitte la place d'un personnage. Sans épingle dans sa zone (une vue exacte
    l'efface ou le fige), la caméra de H3 y prend du retard ; l'épingle suivante la rattrape d'un coup et le
    personnage s'efface dans le fondu (château, 07/10 : 25° de retard en fin de clip 2, effacé au début du clip 3).
    Le clip qui part de la zone et en sort (là où le rattrapage se ferait) ouvre un groupe depuis la clé exacte de la
    sortie de la zone, dans le sens du tour ; le clip d'avant ferme le sien (`coupe` : un plan serré du personnage se
    monte là)."""
    sortie = []
    for clips in groupes:
        courant = []
        for c in clips:
            c = dict(c, coupe=False)
            zone = next((z for z in vides if chaine.dans(c["a"], z[0], z[1])), None)
            if zone and (sortie or courant) and not chaine.dans(c["b"], zone[0], zone[1]):
                if courant:
                    sortie.append(courant)
                    courant = []
                sortie[-1][-1]["coupe"] = True
                sens = 1 if c["b"] >= c["a"] else -1
                bord = zone[1] if sens > 0 else zone[0]
                c["a"] = round(c["a"] + sens * ((bord - c["a"]) * sens % 360.0), 3)
            courant.append(c)
        sortie.append(courant)
    return sortie


def lire_camera_etat(etat: dict) -> dict:
    """Les réglages de caméra du tour ; un tour d'avant la liste (sans réglage) fait le tour par défaut."""
    return chaine.lire_camera(etat.get("reglages_camera"))


def demande_du_groupe(etat: dict, dossier: Path, k: int, delai_s: int, latent_avant: bytes = None) -> dict:
    """La demande H3 du groupe k, depuis l'état et les fichiers du tour (rien ne vient de la page). Un groupe lié
    (`lie`) demande `latent_avant`, le latent gardé par le travail du groupe k-1 ; un groupe suivi d'un groupe lié
    garde le sien."""
    groupes = etat.get("groupes") or []
    if not 0 <= k < len(groupes):
        raise ValueError("Groupe inconnu.")
    g, dossier = groupes[k], Path(dossier)
    if g.get("lie") and not latent_avant:
        raise ValueError("le groupe %d prolonge le latent du groupe %d, absent : refaites le groupe %d."
                         % (k + 1, k, k))
    cartes = {n: (dossier / "cartes" / (n + ".png")).read_bytes() for s in g["sujets"] for n in s}
    # l'image d'après une coupe épinglée : la personne peinte là où elle s'arrête (qui marche), sinon à sa place
    depart = None
    if any((c.get("coupe_h3") or {}).get("depart") for c in g["clips"]):
        arret = dossier / "pano_arret.png"
        depart = (arret if arret.is_file() else dossier / "pano.png").read_bytes()
    gros = dossier / "gros_plan.png"
    gros_plan = gros.read_bytes() if gros.is_file() and any(
        "retour" in (c.get("coupe_h3") or {}) for c in g["clips"]) else None
    return chaine.demande_groupe(g["clips"], g["invites"], g["sujets"], cartes, (dossier / "pano.png").read_bytes(),
                                 float(etat["geometrie"]["fx_vue"]), etat["graine"], delai_s,
                                 zones=[tuple(z) for z in etat.get("zones") or []],
                                 ref_image_size=etat.get("ref_image_size") or "match",
                                 apercu=etat.get("apercu") is True,
                                 latent_avant=latent_avant if g.get("lie") else None,
                                 garder_latent=k + 1 < len(groupes) and bool(groupes[k + 1].get("lie")),
                                 depart_png=depart, gros_plan_png=gros_plan)


def lire_personnage(p):
    """{fiche, pres_de?, action?, tenue?} -> le personnage du tour (ce qui manque, le chat le choisit) ; None sans
    personnage. ValueError si illisible."""
    if p in (None, "", {}):
        return None
    if not isinstance(p, dict) or set(p) - {"fiche", "pres_de", "action", "tenue", "marche", "coupe",
                                             "coupe_image", "gros_plan"} or not p.get("fiche"):
        raise ValueError("Personnage : fiche, et au choix pres_de, action, tenue, marche, coupe, coupe_image, "
                         "gros_plan.")
    for cle in ("marche", "coupe", "coupe_image"):
        if p.get(cle) not in (None, True, False):
            raise ValueError("Personnage : %s vaut true ou false." % cle)
    if p.get("gros_plan") not in (None, *MODES_GROS_PLAN):
        raise ValueError("Personnage : gros_plan vaut %s." % " ou ".join(MODES_GROS_PLAN))
    # le geste du client passe la même règle que celui du chat : peint et dit à H3, c'est le même (07/10, château :
    # « warming her hands » peint, « turning the pages of a book » dans l'invite)
    action = _phrase(p.get("action"), 200)
    return {"fiche": str(p["fiche"]), "pres_de": _phrase(p.get("pres_de"), 40),
            "action": geste_silencieux(action) if action else "", "tenue": _phrase(p.get("tenue"), 200),
            **({"marche": True} if p.get("marche") else {}),
            # `coupe_image` : l'ancien nom de la coupe ; depuis le gros plan (08/10), ses images sont toujours épinglées
            **({"coupe": True} if p.get("coupe") or p.get("coupe_image") else {}),
            **({"coupe_image": True} if p.get("coupe_image") else {}),
            **({"gros_plan": p["gros_plan"]} if p.get("gros_plan") else {})}


def cle_personnage(p: dict) -> dict:
    """Ce qui fait la peinture d'un personnage : une reprise ne garde la peinture acceptée que s'il est le même."""
    return {k: p.get(k) for k in ("fiche", "pres_de", "action", "tenue", "marche", "coupe")}


def poser_personnage(etat: dict, p) -> dict:
    """Un personnage ajouté à un tour qui n'a pas encore écrit ses groupes (ValueError sinon)."""
    if etat.get("groupes") or "personnage" in etat.get("faites", []):
        raise ValueError("Ce tour a déjà écrit ses clips : lancez un nouveau tour avec ce personnage.")
    etat["personnage"] = lire_personnage(p)
    etat["journal"].append({"le": round(time.time()), "etape": "personnage_demande"})
    return etat


def nouvel_etat(fiche: dict, ou: str = "modal", graine=None, pas=None, finition=None, camera=None,
                texte: bool = False, personnage=None, ref_image_size=None, apercu: bool = False,
                mode=None) -> dict:
    """`apercu` : chaque clip en 2 s, en 448 × 256, pour évaluer un tour vite (tour360_chaine.APERCU) ; `mode` :
    « auto » (défaut) ou « controle » (arrêt après chaque étape, MODES)."""
    mode = lire_mode(mode)
    if fiche.get("genre") != "decor":
        raise ValueError("Le tour 360° se fait sur une fiche « décor ».")
    personnage = lire_personnage(personnage)
    if ref_image_size not in (None, "", "match", "max"):
        raise ValueError("Taille des références : « match » ou « max ».")
    camera = chaine.lire_camera(camera)
    pas = PAS if pas in (None, "") else pas
    if pas not in PAS_PERMIS:
        raise ValueError("Pas du tour : %s degrés." % " ou ".join(map(str, PAS_PERMIS)))
    try:
        graine = GRAINE if graine in (None, "") else int(graine)
    except (TypeError, ValueError):
        raise ValueError("Graine illisible.") from None
    return {"id": uuid.uuid4().hex, "fiche": fiche["id"], "nom": fiche["nom"],
            "description": fiche.get("description") or "", "cree_le": round(time.time()), "ou": ou, "graine": graine,
            "pas": pas, "reglages_camera": camera, "plan_valide": False,
            # un aperçu s'évalue tel quel : ni 4K, ni images ajoutées, ni musique
            "reglages_finition": dict(lire_finition(finition), **(APERCU_FINITION if apercu is True else {})),
            "statut": "en cours", "etape": "", "texte": bool(texte), "personnage": personnage,
            "ref_image_size": ref_image_size or "match", "apercu": apercu is True, "mode": mode, "faites": [],
            "validees": [], "etape_a_valider": "", "journal": [], "erreur": ""}


def poids_composite(etat: dict) -> list:
    """Les poids que le décor exact lit sous /poids : Mask R-CNN s'il y a un personnage, rien sinon."""
    if not any(c.get("personne") for c in etat.get("cartes") or []):
        return []
    return ["%s/hub/checkpoints/%s" % (tc.TORCH_HOME, tc.MASKRCNN)]


def construire_composite(etat: dict, dossier: Path, videos: list, maison: bool = False,
                         delai_s: int = DUREE_COMPOSITE_S) -> str:
    """Le script du décor exact (M15) : tour360_composite.py tel quel, la demande dedans — les paramètres du tour
    (boîtes du vivant décidées ici, par `vivant`), les vidéos des groupes dans l'ordre, le panorama sans personnage
    et celui avec. Ici (`maison`) : sans Internet, Mask R-CNN lu sur /poids, la carte si elle répond ; chez Modal :
    ses poids posés au premier passage sur le disque de H3."""
    dossier = Path(dossier)
    vide = dossier / "pano_sans_personnage.png"
    d = {"params": dict(tc.parametres(etat, vivant), transitoire=TRANSITOIRE),
         "videos": [base64.b64encode(v).decode() for v in videos],
         "pano": base64.b64encode((vide if vide.is_file() else dossier / "pano.png").read_bytes()).decode(),
         "ab": True, "appareil": "auto", "base_poids": video_h3.POINT_DE_MONTAGE, "internet": not maison,
         "delai_s": int(delai_s)}
    if vide.is_file():      # avec le personnage peint : là où aucune image de H3 ne le montre, il reste à sa place
        d["peint"] = base64.b64encode((dossier / "pano.png").read_bytes()).decode()
    source = Path(tc.__file__).read_text(encoding="utf-8")
    return video_h3._emballer(source + "\n\nprincipal()\n", d)


def construire_recollage(image: bytes, entree: bytes, maison: bool = False) -> str:
    """Le recollage du gros plan en mode références (08/10, tour360_composite.recollage) : la personne de `image`
    (Qwen) et ce qu'elle tient sur `entree` (la pièce floue qu'il a reçue) ; Mask R-CNN, comme le décor exact."""
    d = {"mode": "recoller", "image": base64.b64encode(image).decode(), "entree": base64.b64encode(entree).decode(),
         "appareil": "auto", "base_poids": video_h3.POINT_DE_MONTAGE, "internet": not maison,
         "delai_s": DUREE_MESURE_S - 60}
    source = Path(tc.__file__).read_text(encoding="utf-8")
    return video_h3._emballer(source + "\n\nprincipal()\n", d)
