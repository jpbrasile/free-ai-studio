"""Le décor exact recollé autour de ce qui vit (PLAN_DEUX_MODES M15 ; propriétaire, 08/10 : « composite v14 n'est
pas mal », « porte-le avec un agent pour le mode continu »).

La caméra du tour tourne sur place : chaque image de la pièce est une vue exacte du panorama (pano_pan.py), rien
n'est à inventer. Seuls les éléments vivants (feu, torche, eau : tour360.vivant ; le personnage) viennent de H3.
Pour chaque image d'un groupe :
  1. le cap réel de la caméra de H3 (vue exacte la plus proche, hors des boîtes vivantes, au dixième de degré) ;
  2. le chemin voulu : droite ajustée sur ces caps (vitesse égale, pas d'à-coup) ;
  3. la vue exacte du panorama sans personnage au cap voulu ; dans la boîte 3D de chaque élément vivant (plan du
     tour, projetée), l'image de H3 rééchantillonnée par la rotation du cap réel au cap voulu ; le personnage, par
     son masque Mask R-CNN (torchvision).

Une seule implémentation pour deux usages (08/10) :
  - l'atelier : scripts/decor360/composite_vivant.py (ligne de commande, sur ce PC) ;
  - le Studio : ce fichier est envoyé TEL QUEL à la machine du calcul (tour360.construire_composite, comme
    tour360_pano.py), avec `principal()` en dernière ligne. D'où : rien du Studio n'y est importé (ni tour360 ni
    video_h3) ; NumPy et Pillow en tête, SciPy et torch/torchvision seulement où ils servent (le Studio importe ce
    module sans torch pour en tirer `parametres`).
Ce qui vit se décide côté Studio (`parametres`, avec le prédicat tour360.vivant) et voyage en boîtes.
"""
import base64
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

VUE_L = 1344          # largeur d'une image clé (tour360.VUE_L) : la focale fx_vue y est donnée
MARGE = 0.15          # la boîte d'un élément vivant + 15 % de chaque côté (tour360.MARGE_ELEMENT)
FONDU = 6             # bord adouci du collage, en pixels de la sortie
PERSONNE_H, PERSONNE_R = 1.8, 0.45
MESURE = 4            # mesure du cap sur des vues 4 fois plus petites
TRANSITOIRE = 4       # images retirées de chaque côté d'une coupe faite par H3 (tour360_chaine.TRANSITOIRE)
# Mask R-CNN (torchvision, COCO) : un seul fichier de poids, rangé sous TORCH_HOME (hub/checkpoints). Ici (carte de
# cet ordinateur, sans Internet) il est lu sur /poids ; chez Modal, posé sur le même disque au premier passage.
MASKRCNN = "maskrcnn_resnet50_fpn_v2_coco-73cbd019.pth"
TORCH_HOME = "torchvision"     # sous la base des poids (/poids)


def vue(p, cap, f, l, h):
    """La vue de cap `cap` (degrés) du panorama p (float32), focale f, l x h : l'échantillonnage du Studio
    (tour360_chaine._VUES)."""
    hp, lp = p.shape[:2]
    x, y = np.meshgrid((np.arange(l) - l / 2 + 0.5) / f, (np.arange(h) - h / 2 + 0.5) / f)
    c, s = math.cos(math.radians(cap)), math.sin(math.radians(cap))
    X, Z = x * c + s, -x * s + c
    u = (np.arctan2(X, Z) / (2 * np.pi) + 0.5) * lp - 0.5
    v = np.clip((0.5 - np.arctan2(-y, np.hypot(X, Z)) / np.pi) * hp - 0.5, 0, hp - 1.001)
    u0, v0 = np.floor(u).astype(int), np.floor(v).astype(int)
    du, dv = (u - u0)[..., None], (v - v0)[..., None]
    u1, u0, v1 = (u0 + 1) % lp, u0 % lp, np.clip(v0 + 1, 0, hp - 1)
    return (p[v0, u0] * (1 - du) + p[v0, u1] * du) * (1 - dv) + (p[v1, u0] * (1 - du) + p[v1, u1] * du) * dv


def tourner(img, de, vers, f):
    """L'image `img` prise au cap `de`, vue depuis le cap `vers` (même centre, rotation pure) : bilinéaire."""
    h, l = img.shape[:2]
    x, y = np.meshgrid((np.arange(l) - l / 2 + 0.5) / f, (np.arange(h) - h / 2 + 0.5) / f)
    c, s = math.cos(math.radians(vers)), math.sin(math.radians(vers))
    X, Z = x * c + s, -x * s + c
    cm, sm = math.cos(math.radians(de)), math.sin(math.radians(de))
    zc = X * sm + Z * cm
    u = (X * cm - Z * sm) / zc * f + l / 2 - 0.5
    v = y / zc * f + h / 2 - 0.5
    dedans = (zc > 0) & (u >= 0) & (u <= l - 1.001) & (v >= 0) & (v <= h - 1.001)
    u, v = np.clip(u, 0, l - 1.001), np.clip(v, 0, h - 1.001)
    u0, v0 = np.floor(u).astype(int), np.floor(v).astype(int)
    du, dv = (u - u0)[..., None], (v - v0)[..., None]
    r = (img[v0, u0] * (1 - du) + img[v0, u0 + 1] * du) * (1 - dv) + \
        (img[v0 + 1, u0] * (1 - du) + img[v0 + 1, u0 + 1] * du) * dv
    return r, dedans


def boites_vivantes(etat, vivant, personnage=True):
    """Les boîtes 3D (x0, x1, z0, z1, y0, y1, mètres, repère du plan) de ce qui vit : éléments du plan dont la
    description dit un feu ou de l'eau (`vivant`, tour360.vivant), et le personnage placé au plan (`personnage`)."""
    plan = etat.get("plan") or {}
    boites = [tuple(e["emprise"]) + tuple(e["hauteur"]) for e in plan.get("elements") or []
              if vivant({"description": e.get("description", "")})]
    p = plan.get("personnage")
    if p and personnage:
        # qui marche (`fin`) : une boîte tous les 0,3 m de son trajet, pas une seule boîte alignée sur les axes
        fin = p.get("fin") or p
        n = max(1, math.ceil(math.hypot(fin["x"] - p["x"], fin["z"] - p["z"]) / 0.3))
        for i in range(n + 1 if p.get("fin") else 1):
            x, z = p["x"] + (fin["x"] - p["x"]) * i / n, p["z"] + (fin["z"] - p["z"]) * i / n
            boites.append((x - PERSONNE_R, x + PERSONNE_R, z - PERSONNE_R, z + PERSONNE_R, 0.0, PERSONNE_H))
    return boites


def parametres(etat, vivant):
    """Ce que le composite lit du tour (tour.json) : focale, repère, chemin de chaque groupe, boîtes, secteur du
    personnage. Du JSON : il voyage tel quel vers la machine du calcul."""
    secteur = next(((c["a0"], c["a1"]) for c in etat.get("cartes") or [] if c.get("personne")), None)
    boites = boites_vivantes(etat, vivant)
    mesure = etat.get("mesure") or {}
    return {"fx_vue": float(etat["geometrie"]["fx_vue"]), "lacet": float(mesure.get("lacet") or 0.0),
            "hauteur": float(mesure.get("hauteur") or (etat.get("geometrie") or {}).get("hauteur") or 1.6),
            "plans": [g["clips"] for g in etat["groupes"]], "secteur": list(secteur) if secteur else None,
            "boites": [list(b) for b in boites],
            # le personnage a son masque (Mask R-CNN) : le feu et l'eau gardent la boîte du plan (ils ne bougent pas)
            "boites_fixes": [list(b) for b in (boites_vivantes(etat, vivant, personnage=False) if secteur
                                               else boites)]}


def masque(boites, cap, f, l, h, lacet, hauteur):
    """Masque 0-1 (h x l) des boîtes vivantes vues au cap `cap`, élargies de MARGE, bord adouci."""
    m = np.zeros((h, l), np.float32)
    for x0, x1, z0, z1, y0, y1 in boites:
        us, vs = [], []
        for x in (x0, x1):
            for z in (z0, z1):
                az = math.radians(math.degrees(math.atan2(x, z)) - lacet - cap)
                r = math.hypot(x, z)
                xc, zc = r * math.sin(az), r * math.cos(az)
                if zc <= 0.05:
                    continue
                for y in (y0, y1):
                    us.append(l / 2 + f * xc / zc)
                    vs.append(h / 2 - f * (y - hauteur) / zc)
        if len(us) < 4 or max(us) < 0 or min(us) > l:
            continue
        du, dv = MARGE * (max(us) - min(us)), MARGE * (max(vs) - min(vs))
        a, b = int(max(0, min(us) - du)), int(min(l, max(us) + du))
        c, d = int(max(0, min(vs) - dv)), int(min(h, max(vs) + dv))
        m[c:d, a:b] = 1.0
    if FONDU and m.any():
        from PIL import ImageFilter
        m = np.asarray(Image.fromarray((m * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(FONDU)),
                       np.float32) / 255
    return m


# Le personnage où H3 le met, pas où le plan le place (v11, 08/10, propriétaire : « she is a ghost ! she appears
# brutally full body and disappears full body ») : sans épingle dans son secteur, H3 le pose 25° à côté du plan ; la
# boîte du plan l'effaçait hors d'elle et le faisait surgir à son bord. Ce qui diffère de la vue exacte, dans son
# secteur élargi, est lui.
SEUIL_DIFF = 45.0     # écart (échelle 0-255 après mise à la même exposition) au-delà duquel un pixel n'est pas la pièce
ELARGI = 30.0         # degrés ajoutés de chaque côté du secteur du personnage (où H3 peut le mettre)
TACHE_MIN = 0.004     # part de l'image : une tache plus petite est du bruit de texture
TACHE_HAUTE = 0.25    # part de la hauteur : une personne debout, pas un banc redessiné


def _flou(a, r):
    from PIL import ImageFilter
    return np.asarray(Image.fromarray(a.clip(0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(r)),
                      np.float32)


def masque_difference(img, exacte, cap, f, secteur):
    """Masque 0-1 (h x l, repère de `img`, prise au cap `cap`) de ce qui n'est pas la pièce dans le secteur
    (a0, a1, degrés) : les taches hautes et assez grandes où H3 diffère de la vue exacte, comblées, adoucies.
    Remplacé par Mask R-CNN (masque_personne) qui garde la tête ; gardé pour comparer."""
    from scipy import ndimage
    h, l = img.shape[:2]
    a = (img - img.mean((0, 1))) / (img.std((0, 1)) + 1e-3)
    b = (exacte - exacte.mean((0, 1))) / (exacte.std((0, 1)) + 1e-3)
    d = np.abs(_flou(a * 40 + 128, 2) - _flou(b * 40 + 128, 2)).mean(-1)
    colonnes = np.degrees(np.arctan((np.arange(l) - l / 2 + 0.5) / f)) + cap
    a0, a1 = secteur[0] - ELARGI, secteur[1] + ELARGI
    dedans = ((colonnes - a0 + 180) % 360 - 180 >= 0) & ((colonnes - a1 + 180) % 360 - 180 <= 0)
    brut = ndimage.binary_opening((d > SEUIL_DIFF) & dedans[None, :], iterations=2)
    etiq, n = ndimage.label(brut)
    m = np.zeros((h, l), bool)
    for i, (sv, su) in enumerate(ndimage.find_objects(etiq), 1):
        tache = etiq[sv, su] == i
        if tache.sum() >= TACHE_MIN * h * l and (sv.stop - sv.start) >= TACHE_HAUTE * h:
            m[sv, su] |= tache
    if not m.any():
        return m.astype(np.float32)
    m = ndimage.binary_fill_holes(ndimage.binary_closing(m, iterations=4))
    m = ndimage.binary_dilation(m, iterations=4)
    return _flou(m.astype(np.float32) * 255, FONDU) / 255


SCORE_PERSONNE = 0.5  # Mask R-CNN : en deçà, ce n'est pas une personne


_detecteur = {}


def masque_personne(img, cap, f, secteur, appareil="cpu"):
    """Masque 0-1 (repère de `img`, prise au cap `cap`) des personnes que voit Mask R-CNN (torchvision, COCO, classe
    1) dont le milieu tombe dans le secteur élargi : le corps entier, coiffe et visage compris — l'écart à la vue
    exacte ne gardait que la robe (v11, 08/10 : un fantôme sans tête). Sur le processeur à l'atelier (le composite
    v14 validé) ; sur la carte quand le Studio en a une (`appareil`)."""
    import torch
    from torchvision.models.detection import MaskRCNN_ResNet50_FPN_V2_Weights, maskrcnn_resnet50_fpn_v2
    if appareil not in _detecteur:
        _detecteur[appareil] = maskrcnn_resnet50_fpn_v2(
            weights=MaskRCNN_ResNet50_FPN_V2_Weights.DEFAULT).eval().to(appareil)
    h, l = img.shape[:2]
    with torch.no_grad():
        r = _detecteur[appareil]([torch.from_numpy(img / 255.0).permute(2, 0, 1).float().to(appareil)])[0]
    r = {k: v.cpu() for k, v in r.items()}
    a0, a1 = secteur[0] - ELARGI, secteur[1] + ELARGI
    m = np.zeros((h, l), np.float32)
    for boite, etiquette, score, masque_ in zip(r["boxes"], r["labels"], r["scores"], r["masks"]):
        if int(etiquette) != 1 or float(score) < SCORE_PERSONNE:
            continue
        u = float(boite[0] + boite[2]) / 2
        a = math.degrees(math.atan((u - l / 2) / f)) + cap
        if (a - a0 + 180) % 360 - 180 >= 0 and (a - a1 + 180) % 360 - 180 <= 0:
            m = np.maximum(m, masque_[0].numpy())
    if not m.any():
        return m
    from scipy import ndimage
    m = ndimage.binary_dilation(m > 0.5, iterations=3)
    return _flou(m.astype(np.float32) * 255, FONDU / 2) / 255


# Le gros plan d'une coupe en mode références (08/10, spec 3 « recollage + livre », portée de l'atelier
# scripts/atelier/essai_gros_plan.py) : sans masque, Qwen redessine toute la pièce ; seuls la personne et ce qu'elle
# tient viennent de lui, le reste est la pièce floue. masque_personne ne gardait que la classe personne : le livre
# tenu fondait dans le flou (graines 12 et 13). Risque connu : une fausse étiquette au contact (car, laptop, graine
# 12) est recollée nette ; la part de la silhouette va au journal.
CONTACT_PX = 6        # dilatation de la personne : un objet qui touche ce bord est tenu
ELARGI_PX = 3         # puis la silhouette entière, comme masque_personne
PERSONNE = 1          # COCO


def detecter(img, appareil="cpu"):
    """Toutes les détections de Mask R-CNN sur `img` (h x l x 3) : [{label, nom, score, masque (0-1)}] ; le modèle
    et le cache de masque_personne."""
    import torch
    from torchvision.models.detection import MaskRCNN_ResNet50_FPN_V2_Weights, maskrcnn_resnet50_fpn_v2
    poids = MaskRCNN_ResNet50_FPN_V2_Weights.DEFAULT
    if appareil not in _detecteur:
        _detecteur[appareil] = maskrcnn_resnet50_fpn_v2(weights=poids).eval().to(appareil)
    with torch.no_grad():
        r = _detecteur[appareil]([torch.from_numpy(img / 255.0).permute(2, 0, 1).float().to(appareil)])[0]
    noms = poids.meta["categories"]
    return [{"label": int(e), "nom": noms[int(e)], "score": float(s), "masque": m[0].cpu().numpy()}
            for e, s, m in zip(r["labels"].cpu(), r["scores"].cpu(), r["masks"])]


def silhouette_objets(detections, forme):
    """(masque 0-1 adouci, {objets, ignores}, zone des objets) : les personnes de score ≥ SCORE_PERSONNE, plus toute
    autre détection au même seuil dont le masque touche la personne dilatée de CONTACT_PX ; puis ELARGI_PX et le
    fondu de masque_personne. La zone = le cœur (> 0,5) des objets retenus, hors de la personne. Aucune classe en
    dur ; sans personne, rien."""
    from scipy import ndimage
    h, l = forme
    sures = [d for d in detections if d["score"] >= SCORE_PERSONNE]
    personne = np.zeros((h, l), bool)
    for d in sures:
        if d["label"] == PERSONNE:
            personne |= d["masque"] > 0.5
    zone, info = np.zeros((h, l), bool), {"objets": [], "ignores": []}
    if not personne.any():
        return np.zeros((h, l), np.float32), info, zone
    contact = ndimage.binary_dilation(personne, iterations=CONTACT_PX)
    for d in sures:
        if d["label"] == PERSONNE:
            continue
        m = d["masque"] > 0.5
        tenu = bool((m & contact).any())
        info["objets" if tenu else "ignores"].append({"nom": d["nom"], "score": round(d["score"], 3)})
        if tenu:
            zone |= m
    tout = ndimage.binary_dilation(personne | zone, iterations=ELARGI_PX)
    return _flou(tout.astype(np.float32) * 255, FONDU / 2) / 255, info, zone & ~personne


def recollage(image, entree, appareil="cpu", detecter_=None):
    """(image·m + entrée·(1−m) en uint8, ou None sans personne ; le rapport) : `image` le gros plan de Qwen,
    `entree` la pièce floue qu'il a reçue, même taille."""
    detections = (detecter_ or (lambda img: detecter(img, appareil)))(image)
    m, info, zone = silhouette_objets(detections, image.shape[:2])
    info.update(recolle=bool(m.any()), part_silhouette=round(float((m > 0.5).mean()), 4),
                part_objets=round(float(zone.mean()), 4))
    if not info["recolle"]:
        return None, dict(info, raison="pas de personne détourée : le gros plan de Qwen est gardé tel quel")
    sortie = image.astype(np.float32) * m[..., None] + entree.astype(np.float32) * (1 - m[..., None])
    return np.clip(sortie + 0.5, 0, 255).astype(np.uint8), info


def lire(video):
    """Les images d'une vidéo, en octets (h x l x 3, uint8) : quatre fois moins de mémoire qu'en float32, mêmes
    valeurs une fois converties (08/10 : un tour de 30 s, 720 images, en tenait 8,9 Go)."""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                        "-of", "csv=p=0", str(video)], capture_output=True, text=True, check=True)
    l, h = (int(x) for x in r.stdout.strip().split(","))
    brut = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                          capture_output=True, check=True).stdout
    return np.frombuffer(brut, np.uint8).reshape(-1, h, l, 3)


def _f(img):
    return img.astype(np.float32)


def _gris_norme(img):
    g = img.mean(-1)
    return (g - g.mean()) / (g.std() + 1e-3)


def mesurer(images, p_petit, depart, f, boites, lacet, hauteur, large=15.0, suivi=False):
    """Le cap réel de chaque image (dixième de degré) : vue exacte la plus proche hors des boîtes vivantes. La
    première image se cherche à ±`large` degrés de `depart` ; `suivi` : elle suit `depart` comme si elle venait
    après lui (même grille que les suivantes, le résultat d'une mesure d'un seul tenant)."""
    h, l = images.shape[1] // MESURE, images.shape[2] // MESURE
    fp = f / MESURE
    caps, ecarts, cap = [], [], depart
    for k, img in enumerate(images):
        petit = np.asarray(Image.fromarray(img.astype(np.uint8)).resize((l, h), Image.BILINEAR), np.float32)
        a = _gris_norme(petit)

        def ecart(c):
            hors = 1 - masque(boites, c, fp, l, h, lacet, hauteur)
            return float((np.abs(a - _gris_norme(vue(p_petit, c, fp, l, h))) * hors).sum() / (hors.sum() + 1e-3))
        if k == 0 and not suivi:
            grille = np.arange(depart - large, depart + large + 0.01, 1.0 if large > 5 else 0.5)
        else:
            grille = np.arange(cap - 3, cap + 6.01, 0.5)
        cap = min(grille, key=ecart)
        fine = np.arange(cap - 0.5, cap + 0.51, 0.1)
        cap = float(min(fine, key=ecart))
        caps.append(cap)
        ecarts.append(ecart(cap))
    return np.array(caps), np.array(ecarts)


def droite(caps):
    """Le chemin voulu : droite des caps mesurés, refaite sans les images à plus de 2° (H3 qui invente)."""
    t = np.arange(len(caps))
    a, b = np.polyfit(t, caps, 1)
    garde = np.abs(caps - (a * t + b)) < 2.0
    if garde.sum() >= max(5, len(caps) // 3):
        a, b = np.polyfit(t[garde], caps[garde], 1)
    return a * t + b


# Une coupe annoncée n'est pas toujours faite (v13c, 08/10 : coupe_h3 {vers 23.1, image 70}, H3 a filmé un pan
# continu ; remesuré depuis 23.1, le feu recollé au mauvais cap, « la cheminée décroche »). Après le transitoire, les
# deux hypothèses sont mesurées sur VERIFIE images, chacune à ±LARGE_HYPOTHESE° de son cap prévu (fenêtres
# disjointes : une coupe saute au moins tour360.COUPE_SAUT_MIN = 10°) ; la plus proche de la vue exacte gagne.
VERIFIE = 6
LARGE_HYPOTHESE = 4.0


def coupe_faite(images, j, transitoire, vers, caps_avant, p_petit, f, boites, lacet, hauteur):
    """H3 a-t-il fait la coupe annoncée à l'image `j` ? `caps_avant` : les caps mesurés des images 0.. d'avant le
    transitoire. -> (faite, {coupe, continu : écarts moyens ; prevu : le cap du chemin continué})."""
    debut = j + transitoire + 1
    essai = images[debut:debut + VERIFIE]
    if not len(essai) or len(caps_avant) < 2:
        return True, {}
    t = np.arange(len(caps_avant))
    n = min(len(t), 12)
    a, b = np.polyfit(t[-n:], np.asarray(caps_avant)[-n:], 1)
    prevu = float(a * debut + b)
    _, e_coupe = mesurer(essai, p_petit, vers, f, boites, lacet, hauteur, large=LARGE_HYPOTHESE)
    _, e_continu = mesurer(essai, p_petit, prevu, f, boites, lacet, hauteur, large=LARGE_HYPOTHESE)
    verif = {"coupe": round(float(e_coupe.mean()), 4), "continu": round(float(e_continu.mean()), 4),
             "prevu": round(prevu, 2)}
    return verif["coupe"] < verif["continu"], verif


SAUT = 3.0            # deux images de H3 consécutives à plus de 3° : un secteur non filmé
FIGE_PART = 0.2       # une image est comptée figée quand plus de 20 % du vivant visible vient du panorama peint


def _plus_proche(mesure, vers):
    i = int(np.clip(np.searchsorted(mesure, vers), 0, len(mesure) - 1))
    return i - 1 if i > 0 and abs(mesure[i - 1] - vers) < abs(mesure[i] - vers) else i


def chemin_voulu(plans, tous_caps, coupures, n):
    """Le chemin voulu : chaque plan (entre deux coupes de H3) à vitesse égale, autant d'images que H3 en a rendu ;
    chaque image prend ses vivants à l'image de H3 dont le cap mesuré est le plus proche (dans l'ordre du tour).
    -> (caps voulus, sources : pour chaque image, les images de H3 où prendre le vivant)."""
    bornes = [0] + coupures + [n]
    voulu, sources = [], []
    for s0, s1 in zip(bornes, bornes[1:]):
        mesure = np.maximum.accumulate(np.array(tous_caps[s0:s1]))
        v = np.linspace(plans[0][0]["a"] if s0 == 0 else mesure[0],
                        plans[-1][-1]["b"] if s1 == n else mesure[-1], s1 - s0)
        src = [[_plus_proche(mesure, x)] for x in v]
        # secteur que H3 n'a pas filmé : le vivant ne se fige pas, il continue au ralenti — les G images de H3
        # d'avant le trou s'étirent jusqu'à sa fin, les G d'après depuis son début ; chaque pixel prend la première
        # des deux qui le voit (rotation exacte), le panorama peint seulement là où aucune ne le voit
        for j in np.flatnonzero(np.diff(mesure) > SAUT):
            dans = np.flatnonzero((v > mesure[j]) & (v < mesure[j + 1]))
            if not len(dans):
                continue
            g = len(dans)
            a0, b1 = max(0, j - g), min(len(mesure) - 1, j + 1 + g)
            avant = np.flatnonzero((v >= mesure[a0]) & (v < mesure[j + 1]))
            apres = np.flatnonzero((v > mesure[j]) & (v <= mesure[b1]))
            for k, s in zip(avant, np.linspace(a0, j, len(avant)).round().astype(int)):
                src[k] = [int(s)]
            for k, s in zip(apres, np.linspace(j + 1, b1, len(apres)).round().astype(int)):
                src[k] = src[k] + [int(s)] if k in dans else [int(s)]
        voulu += list(v)
        sources += [[s0 + i for i in s] for s in src]
    return np.array(voulu), sources


class _Ecrivain:
    """Un film écrit image par image (libx264 CRF 16, 24 i/s), le son des groupes bout à bout dessous : rien n'est
    gardé en mémoire (08/10 : le composite et l'A/B d'un tour de 30 s en auraient tenu 2,2 Go de plus)."""

    def __init__(self, chemin, l, h, sons):
        self.chemin = Path(chemin)
        self.ff = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s",
                                    "%dx%d" % (l, h), "-r", "24", "-i", "-", "-f", "concat", "-safe", "0", "-i",
                                    str(sons), "-map", "0:v", "-map", "1:a?", "-c:v", "libx264", "-crf", "16",
                                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(self.chemin)],
                                   stdin=subprocess.PIPE)

    def ecrire(self, img):
        self.ff.stdin.write(img.tobytes())

    def fermer(self):
        self.ff.stdin.close()
        if self.ff.wait():
            raise RuntimeError("ECRITURE_ECHOUEE ffmpeg a échoué pour %s" % self.chemin)


def composer(params, pano, peint, groupes, sortie, ab=None, appareil="cpu", limite=None, dire=print):
    """Le composite : `params` (parametres), `pano` le panorama sans personnage et `peint` celui avec (float32,
    h x l x 3), `groupes` les vidéos des groupes (chemins, dans l'ordre du tour). Écrit `sortie` (décor exact +
    vivants de H3, son des groupes) et, avec `ab`, le film H3 | composite côte à côte. -> le rapport (par groupe :
    caps mesurés, écart de la vue exacte ; puis vitesse, sources, images figées). `limite` : heure (time.time())
    au-delà de laquelle le calcul s'arrête (TimeoutError)."""
    def a_l_heure():
        if limite and time.time() > limite:
            raise TimeoutError("DELAI le composite n'était pas fini avant le délai")

    debut = time.time()
    dire_ = dire

    def dire(texte):      # le temps écoulé à chaque phase : de quoi régler les délais (08/10)
        dire_("%s [%d s]" % (texte, time.time() - debut))

    sortie = Path(sortie)
    lacet, hauteur, boites, plans = params["lacet"], params["hauteur"], params["boites"], params["plans"]
    secteur = params.get("secteur")
    if len(plans) != len(groupes):
        raise ValueError("%d groupes au tour, %d vidéos données" % (len(plans), len(groupes)))
    p_petit = np.asarray(Image.fromarray(pano.astype(np.uint8)).resize(
        (pano.shape[1] // MESURE, pano.shape[0] // MESURE), Image.BILINEAR), np.float32)
    transitoire = int(params.get("transitoire", TRANSITOIRE))
    rapport, toutes, tous_caps, coupures = [], [], [], []
    for k, (clips, video) in enumerate(zip(plans, groupes)):
        images = lire(video)
        n, h, l = images.shape[:3]
        f = float(params["fx_vue"]) * l / VUE_L
        # une coupe faite par H3 (tour360.placer_coupes) : son transitoire retiré, le cap remesuré après le saut ;
        # annoncée mais pas faite (coupe_faite) : un seul plan, rien de retiré. Le Studio n'envoie que les tours
        # continus, l'atelier les deux
        coupe = next((c["coupe_h3"] for c in clips if c.get("coupe_h3")), None)
        a_l_heure()
        faite, verif = False, None
        if coupe:
            j = int(coupe["image"])
            avant = images[:max(1, j - transitoire)]
            caps_a, ecarts_a = mesurer(avant, p_petit, clips[0]["a"], f, boites, lacet, hauteur)
            faite, verif = coupe_faite(images, j, transitoire, coupe["vers"], caps_a, p_petit, f, boites, lacet,
                                       hauteur)
            if faite:
                reste = images[j + transitoire + 1:]
                caps_r, ecarts_r = mesurer(reste, p_petit, coupe["vers"], f, boites, lacet, hauteur)
            else:   # la suite d'un seul tenant, comme si elle avait été mesurée avec le début
                reste = images[len(avant):]
                caps_r, ecarts_r = mesurer(reste, p_petit, caps_a[-1], f, boites, lacet, hauteur, suivi=True)
            toutes += list(avant)
            tous_caps += caps_a.tolist()
            if faite:
                coupures.append(len(toutes))
            toutes += list(reste)
            tous_caps += caps_r.tolist()
            caps, ecarts = np.concatenate([caps_a, caps_r]), np.concatenate([ecarts_a, ecarts_r])
        else:
            caps, ecarts = mesurer(images, p_petit, clips[0]["a"], f, boites, lacet, hauteur)
            toutes += list(images)
            tous_caps += caps.tolist()
        dire("groupe %d : %d images%s, cap %.1f -> %.1f (voulu %.1f -> %.1f), écart moyen %.3f, max %.3f"
             % (k + 1, len(caps), (" (coupe de H3, %d images de transitoire retirées)" % (n - len(caps)) if faite
                                   else " (coupe annoncée, pas faite par H3 : pan continu %s)" % verif)
                if coupe else "", caps[0], caps[-1], clips[0]["a"], clips[-1]["b"], ecarts.mean(), ecarts.max()))
        rapport.append(dict({"groupe": k + 1, "voulu": [clips[0]["a"], clips[-1]["b"]],
                             "caps": caps.round(2).tolist(), "ecart": ecarts.round(3).tolist(), "coupe": coupe},
                            **({"coupe_faite": faite, "hypotheses": verif} if coupe else {})))
    voulu, sources = chemin_voulu(plans, tous_caps, coupures, len(toutes))
    # le personnage : ce que Mask R-CNN voit dans son secteur, image de H3 par image, lissé sur trois images voisines
    # du même tour (pas à travers un saut) ; le feu et l'eau gardent la boîte du plan (ils ne bougent pas)
    boites_fixes = params["boites_fixes"]
    gens = None
    if secteur:
        bruts = []
        for img, c in zip(toutes, tous_caps):
            a_l_heure()
            bruts.append(masque_personne(_f(img), c, f, secteur, appareil))
        gens = []
        for i in range(len(bruts)):
            voisins = [bruts[j] for j in (i - 1, i, i + 1)
                       if 0 <= j < len(bruts) and abs(tous_caps[j] - tous_caps[i]) < SAUT]
            gens.append(np.mean(voisins, 0))
        del bruts
        dire("personnage : vu dans %d images de H3 sur %d" % (sum(g.max() > 0.5 for g in gens), len(gens)))
    sortie.parent.mkdir(parents=True, exist_ok=True)
    sons = sortie.with_name(sortie.stem + "_son.txt")
    sons.write_text("".join("file '%s'\n" % Path(g).resolve().as_posix() for g in groupes), encoding="utf-8")
    ecrivains = [_Ecrivain(sortie, l, h, sons)] + ([_Ecrivain(ab, 2 * l, h, sons)] if ab else [])
    source, figees = [], 0
    try:
        for k, vers in enumerate(voulu):
            if k % 24 == 0:
                a_l_heure()
            fond = vue(pano, vers, f, l, h)
            m = masque(boites_fixes, vers, f, l, h, lacet, hauteur)
            vivant, vu = vue(peint if not secteur else pano, vers, f, l, h), np.zeros(m.shape, bool)
            mg = np.zeros(m.shape, np.float32)
            for i in reversed(sources[k]):
                r, dedans = tourner(_f(toutes[i]), tous_caps[i], vers, f)
                vivant, vu = np.where(dedans[..., None], r, vivant), vu | dedans
                if gens is not None:
                    g, _ = tourner(gens[i][..., None], tous_caps[i], vers, f)
                    mg = np.where(dedans, g[..., 0], mg)
            visible = m > 0.5
            if visible.sum() and (visible & ~vu).sum() > FIGE_PART * visible.sum():
                figees += 1
            mm = np.maximum(m, mg)[..., None]
            image = (fond * (1 - mm) + vivant * mm).clip(0, 255).astype(np.uint8)
            ecrivains[0].ecrire(image)
            if ab:
                ecrivains[1].ecrire(np.concatenate([toutes[k].astype(np.uint8), image], 1))   # H3 tel quel | composite
            source.append([sources[k], round(float(tous_caps[sources[k][0]] - vers), 2)])
    except BaseException:
        for e in ecrivains:       # le calcul a échoué : ffmpeg est arrêté, sa phrase n'est pas celle de la panne
            e.ff.kill()
        sons.unlink(missing_ok=True)
        raise
    try:
        for e in ecrivains:
            e.fermer()
    finally:
        sons.unlink(missing_ok=True)
    rapport.append({"voulu_par_image": round(float(voulu[1] - voulu[0]), 4), "source": source,
                    "figees": figees})
    dire("vitesse %.3f °/image ; %d images où une part du vivant vient du panorama peint (immobile)"
         % (voulu[1] - voulu[0], figees))
    return rapport


def lire_panorama(chemin_ou_octets):
    import io
    source = io.BytesIO(chemin_ou_octets) if isinstance(chemin_ou_octets, bytes) else chemin_ou_octets
    return np.asarray(Image.open(source).convert("RGB"), np.float32)


def phrase_d_echec(stderr: str) -> str:
    s = stderr or ""
    for mot, phrase in (
            ("MASKRCNN_ABSENT", "Le détecteur de personnes (Mask R-CNN, torchvision) n'a pas ses poids sur cette "
                                "machine : posez " + MASKRCNN + " dans /poids/" + TORCH_HOME + "/hub/checkpoints."),
            ("RECOLLAGE_TORCH_ABSENT", "La machine du calcul n'a pas torch/torchvision/SciPy : le gros plan n'y "
                                       "est pas recollé sur la pièce floue."),
            ("TORCH_ABSENT", "La machine du calcul n'a pas torch/torchvision/SciPy : le décor exact ne s'y fait pas."),
            ("LECTURE_ECHOUEE", "Une vidéo de groupe du tour n'a pas pu être lue."),
            ("DELAI", "Le décor exact n'était pas fini avant le délai. Rien n'a été rendu."),
            ("ECRITURE_ECHOUEE", "Le film du décor exact n'a pas pu être écrit.")):
        if mot in s:
            return phrase
    return ""


def phrases_durables() -> set:
    """Les échecs qui reviendraient à chaque essai sur la même machine (torch ou les poids de Mask R-CNN absents) :
    le gros plan ne relance pas le recollage après l'un d'eux (app._tour360_peindre)."""
    return {phrase_d_echec(mot) for mot in ("MASKRCNN_ABSENT", "RECOLLAGE_TORCH_ABSENT", "TORCH_ABSENT")}


def principal():
    """Sur la machine du calcul (tour360.construire_composite) : la demande -> video.mp4 (le composite),
    composite_ab.mp4 (H3 | composite), composite.json (le rapport)."""
    D = json.loads(base64.b64decode("__DEMANDE_B64__").decode())
    OUT = Path(os.environ.get("FREE_AI_OUTPUT_DIR", "/tmp/free_ai_output"))
    OUT.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    def echouer(code, mot, detail=""):
        print(mot + " " + str(detail)[-3000:], file=sys.stderr)
        sys.exit(code)

    # les poids de Mask R-CNN sous /poids : lus ici (sans Internet), posés une fois chez Modal (disque de H3)
    os.environ["TORCH_HOME"] = str(Path(D["base_poids"]) / TORCH_HOME)
    recoller = D.get("mode") == "recoller"
    try:
        import scipy  # noqa: F401
        import torch
        import torchvision  # noqa: F401
    except ImportError as exc:
        echouer(3, ("RECOLLAGE_" if recoller else "") + "TORCH_ABSENT", repr(exc))
    poids = Path(os.environ["TORCH_HOME"]) / "hub" / "checkpoints" / MASKRCNN
    if (recoller or D["params"].get("secteur")) and not poids.is_file() and not D.get("internet"):
        echouer(3, "MASKRCNN_ABSENT", poids)
    appareil = D.get("appareil") or "cpu"
    if appareil == "auto":
        appareil = "cuda" if torch.cuda.is_available() else "cpu"
    if recoller:        # le gros plan d'une coupe (tour360.construire_recollage) : recolle.png, recolle.json
        image = lire_panorama(base64.b64decode(D["image"])).astype(np.uint8)
        sortie, info = recollage(image, lire_panorama(base64.b64decode(D["entree"])).astype(np.uint8), appareil)
        if sortie is not None:
            Image.fromarray(sortie).save(OUT / "recolle.png")
        (OUT / "recolle.json").write_text(json.dumps(dict(info, appareil=appareil,
                                                          total_s=round(time.time() - t0, 1))))
        print("RECOLLE " + json.dumps(info), flush=True)
        return
    dossier = Path("/tmp/composite_entree")
    dossier.mkdir(parents=True, exist_ok=True)
    groupes = []
    for k, b64 in enumerate(D["videos"]):
        groupes.append(dossier / ("groupe%d.mp4" % (k + 1)))
        groupes[-1].write_bytes(base64.b64decode(b64))
    pano = lire_panorama(base64.b64decode(D["pano"]))
    peint = lire_panorama(base64.b64decode(D["peint"])) if D.get("peint") else pano
    try:
        rapport = composer(D["params"], pano, peint, groupes, OUT / "video.mp4",
                           OUT / "composite_ab.mp4" if D.get("ab") else None, appareil,
                           t0 + D["delai_s"] - 60, dire=lambda t: print(t, flush=True))
    except subprocess.CalledProcessError as exc:
        echouer(9, "LECTURE_ECHOUEE", exc.stderr)
    except TimeoutError as exc:
        echouer(8, "DELAI", exc)
    except RuntimeError as exc:
        if "ECRITURE_ECHOUEE" in str(exc):
            echouer(9, "ECRITURE_ECHOUEE", exc)
        raise
    resume = {"appareil": appareil, "groupes": len(groupes), "total_s": round(time.time() - t0, 1),
              "images": len(rapport[-1]["source"]), "figees": rapport[-1]["figees"],
              "voulu_par_image": rapport[-1]["voulu_par_image"]}
    (OUT / "composite.json").write_text(json.dumps(rapport, indent=1))
    print("COMPOSITE " + json.dumps(resume), flush=True)
