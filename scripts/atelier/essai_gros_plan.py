"""Banc du gros plan d'une coupe (08/10, propriétaire : des essais rapides hors du Studio, intégrés une fois validés).

Compare en une passe les variantes du gros plan (tour360.Tour._gros_plan), au lieu d'un tour complet par idée : v15b et
v15c refusés « pas un gros plan » (sous un masque haut et étroit, Qwen peint une personne entière) ; plan B = mode
"references", la pièce vide floue + ses photos, sans masque. Tout le calcul est celui du Studio, importé, jamais
recopié : le cap de Tour._gros_plan, tour360.boite_personne, tour360.cadre_gros_plan, la vue de
tour360.construire_incrustation("vue") exécutée ici (comme app._tour360_local), puis recadrer, agrandir, flouter
(app._tour360_peindre.gros_plan), les textes tour360.texte_gros_plan / texte_gros_plan_refs, Qwen par
retouche_qwen.demande (poids à plat, comme la carte d'ici du Studio) dans un conteneur jetable
(anyangle_local.tourner, comme repeindre_qwen.py), le juge tour360.CONSIGNE_GROS_PLAN + verdict_gros_plan avec le
modèle de app._tour360_chat (free-ai-auto, par le routeur publié sur l'hôte).

  python essai_gros_plan.py <copie du dossier du tour> <sortie> [--a-blanc] [--modes retouche,references]
         [--photos 2,3] [--graines 0,1,2] [--ou kaggle|ici|colab] [--sans-juge] [--flou]
  --flou : la grille « garder la pièce floue » (references, 2 visages) : témoin, texte (+ PHRASE_FOND), recollage
  (la personne du témoin détourée par tour360_composite.masque_personne, posée sur l'entrée floue ; sans Qwen)
  -> <sortie>/<mode>_<photos>_<graine>.png, planche.png, verdicts.json, entrees/ (vue floue, masque, textes)
  python essai_gros_plan.py --recoller-dossier <grille --flou> [<sortie>]
  -> le recollage C refait avec la personne + les objets qu'elle tient (processeur), planche C ancienne | nouvelle
  python essai_gros_plan.py --juger <sortie>
  -> le juge sur une grille faite --sans-juge (dans la file, sans la clé) : verdicts.json et planche.png réécrits
  python essai_gros_plan.py --essai-kaggle <copie du dossier du tour> [<sortie>]
  -> essai 1 sur Kaggle par /jobs du Studio (SANDBOX_MANAGER_KEY et FREE_TIER_MANAGER_KEY dans l'environnement) :
     references_2visages_0.png, verdicts.json (mémoire, temps, téléchargement des poids), comfy.log

Le dossier du tour (lecture seule) : tour.json, pano_sans_personnage.png, pano_arret.png (si elle marche) ou
pano.png, perso_*.png (à la racine ou dans cartes/). --photos 2 = les deux visages ; 3 = + la photo en pied (celle du
Studio : de trois-quarts, sinon de face). Graines = tour360.GRAINE + n. --ou kaggle (défaut, mêmes poids int8 que
le Studio) : pas encore écrit, la CLI kaggle de l'hôte n'est pas configurée. --ou ici : la carte (gpu), à déposer
par la file (harness-3r/file_attente.py), jamais à la main. --ou colab : l'écoute (Ecoute) est là, pas le graphe
GGUF. --a-blanc : ni carte ni chat, des images factices (la vue
floue, le masque tracé) et un juge qui rend un verdict fixe.
Chat : le routeur sur ROUTEUR_URL (défaut http://127.0.0.1:8010), clé FREE_TIER_MANAGER_KEY de l'environnement
du processus seulement ; jamais affichée.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

DEPOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(DEPOT / "sandbox-manager"))
sys.path.insert(0, str(DEPOT / "scripts" / "decor360"))
import retouche_qwen as rq  # noqa: E402
import tour360  # noqa: E402

MODES = tour360.MODES_GROS_PLAN                 # ("retouche", "references")
PHOTOS = (2, 3)                                 # 2 visages ; 2 visages + en pied
GRAINES = (0, 1, 2)                             # ajoutées à tour360.GRAINE
NOM_PHOTOS = {2: "2visages", 3: "2visages_pied"}
MODELE_JUGE = "free-ai-auto"                    # celui de app._tour360_chat
OU = ("kaggle", "colab", "ici")                 # kaggle : T4 gratuites, en lot (défaut) ; ici : la carte, par la file
POIDS = {"ici": "int8", "kaggle": "int8", "colab": "gguf-q5"}   # jamais deux précisions comparées sans le savoir
VERDICT_A_BLANC ='{"visages": 1, "personnes": 1, "meme": "", "gros_plan": true, "entiere": ""}'
NON_JUGE = "non jugé"                           # --sans-juge : la case attend --juger, ce n'est pas un refus


# --- Le tour copié -------------------------------------------------------------------------------------------------

def _photo(dossier: Path, vue: str):
    for chemin in (dossier / ("perso_%s.png" % vue), dossier / "cartes" / ("perso_%s.png" % vue)):
        if chemin.is_file():
            return chemin.read_bytes()
    return None


def lire_tour(dossier) -> dict:
    """Ce que Tour._gros_plan calcule, depuis la copie d'un tour : la place (fin de la marche si elle marche), le cap,
    la boîte, le cadre et le masque du gros plan, les sources de chaque mode, les photos dans l'ordre du Studio."""
    dossier = Path(dossier)
    etat = json.loads((dossier / "tour.json").read_text(encoding="utf-8"))
    p = etat["personnage"]
    point = (etat.get("plan") or {}).get("personnage")
    if not point:
        raise ValueError("tour.json n'a pas la place du personnage au plan (plan.personnage).")
    marche = bool(p.get("marche"))
    place = point["fin"] if marche else point
    fx = float(etat["geometrie"]["fx_vue"])
    hc = (etat.get("geometrie") or {}).get("hauteur") or (etat.get("mesure") or {}).get("hauteur")
    if not hc:
        raise ValueError("tour.json n'a pas la hauteur de la caméra.")
    # la formule de Tour._gros_plan
    cap = round((tour360.math.degrees(tour360.math.atan2(place["x"], place["z"])) - float(etat["mesure"]["lacet"])
                 + 180) % 360 - 180, 1)
    boite = tour360.boite_personne(place, float(hc), fx)
    cadre, masque = tour360.cadre_gros_plan(boite)
    # les photos de Tour.personnage : visage de face, de trois-quarts, en pied de trois-quarts (sinon de face)
    visages = [_photo(dossier, "visage_face"), _photo(dossier, "visage_trois_quarts")]
    pied = _photo(dossier, "pied_trois_quarts") or _photo(dossier, "pied_face")
    if not all(visages):
        raise ValueError("Il manque perso_visage_face.png ou perso_visage_trois_quarts.png.")
    sources = {"retouche": dossier / ("pano_arret.png" if marche else "pano.png"),
               "references": dossier / "pano_sans_personnage.png"}
    for s in sources.values():
        if not s.is_file():
            raise ValueError("Il manque %s." % s.name)
    return {"dossier": dossier, "cap": cap, "fx": fx, "hc": float(hc), "place": place, "marche": marche,
            "boite": boite, "cadre": cadre, "masque": masque, "action": p["action"], "tenue": p["tenue"],
            "noms": [n for n in (point.get("nom"), p.get("nom")) if n], "sources": sources,
            "photos": {2: visages, 3: visages + [pied] if pied else None}}


# --- La grille -----------------------------------------------------------------------------------------------------

def variantes(ctx: dict, modes=MODES, photos=PHOTOS, graines=GRAINES) -> list:
    """Une demande par (mode, photos, graine), dans l'ordre de la planche : une ligne par (mode, photos)."""
    sortie = []
    for mode in modes:
        if mode not in MODES:
            raise ValueError("Mode inconnu : %s." % mode)
        for n in photos:
            refs = ctx["photos"].get(n)
            if not refs:
                raise ValueError("Pas de photo en pied dans le tour : --photos 2 seulement.")
            fabrique = tour360.texte_gros_plan_refs if mode == "references" else tour360.texte_gros_plan
            texte = fabrique(ctx["action"], ctx["tenue"], len(refs))
            # skill h3-syntaxe l.80 : un personnage ne se nomme jamais, ni dans la demande d'image
            for nom in ctx["noms"]:
                if nom.lower() in texte.lower():
                    raise ValueError("Le texte du gros plan nomme le personnage.")
            for k in graines:
                sortie.append({"nom": "%s_%s_%d" % (mode, NOM_PHOTOS[n], k), "mode": mode, "photos": n,
                               "graine": tour360.GRAINE + k, "source": ctx["sources"][mode], "texte": texte,
                               "masque": mode == "retouche", "refs": refs})
    return sortie


# Grille 2, « garder la pièce floue » (08/10, propriétaire) : en references la pièce revient nette (x50 à x112).
# A témoin = references tel quel ; B texte = + PHRASE_FOND ; C recollage = l'image de A, la personne détourée
# (tour360_composite.masque_personne, sur le processeur) posée sur l'entrée floue : sans second appel de Qwen.
FLOU = ("temoin", "texte", "recollage")
PHRASE_FOND = ("The background is exactly the blurred room of <image1>: out of focus, a shallow depth of field, "
               "nothing in it redrawn sharp.")


def variantes_flou(ctx: dict, graines=GRAINES) -> list:
    """references, 2 visages : une ligne par variante de FLOU, une colonne par graine ; A avant C (C part de A)."""
    temoin = variantes(ctx, ("references",), (2,), graines)
    sortie = []
    for var in FLOU:
        for v in temoin:
            texte = v["texte"] + " " + PHRASE_FOND if var == "texte" else v["texte"]
            for nom in ctx["noms"]:
                if nom.lower() in texte.lower():
                    raise ValueError("Le texte du gros plan nomme le personnage.")
            k = v["graine"] - tour360.GRAINE
            sortie.append(dict(v, nom="references_flou_%s_%d" % (var, k), texte=texte, variante=var,
                               ligne="references_flou_" + var,
                               depuis="references_flou_temoin_%d" % k if var == "recollage" else None))
    return sortie


def _detourer(img: np.ndarray) -> np.ndarray:
    """Le masque 0-1 de la personne du gros plan : toute l'image compte (cap 0, secteur ±60° sous une focale de
    VUE_L : ±26,6° couverts), une seule personne y est demandée."""
    import tour360_composite
    return tour360_composite.masque_personne(img, 0.0, float(tour360.VUE_L), (-60.0, 60.0), "cpu")


def _vue(png: bytes) -> Image.Image:
    im = Image.open(io.BytesIO(png)).convert("RGB")
    return im if im.size == (tour360.VUE_L, tour360.VUE_H) else im.resize((tour360.VUE_L, tour360.VUE_H),
                                                                         Image.LANCZOS)


def silhouette(png: bytes, detourer=_detourer) -> tuple:
    """(masque 0-1 de la personne au format des vues, secondes de détourage)."""
    t = time.time()
    m = detourer(np.asarray(_vue(png), np.uint8))
    return m, round(time.time() - t, 1)


# Spec 3, « recollage + livre » (08/10, propriétaire) : masque_personne ne garde que la classe personne, le livre
# tenu fondait dans le flou (graines 12 et 13). La silhouette prend aussi toute détection d'une autre classe qui
# touche la personne ; mêmes poids et même seuil que tour360_composite, sans y toucher (fichier de dsh3-06).
CONTACT_PX = 6             # dilatation de la personne : un objet qui touche ce bord est tenu
ELARGI_PX = 3              # puis la silhouette entière, comme masque_personne
PERSONNE = 1               # COCO


def _detecter(img: np.ndarray) -> list:
    """Toutes les détections de Mask R-CNN sur `img` (h x l x 3, uint8) : [{label, nom, score, masque (0-1)}]. Le
    modèle est celui de tour360_composite.masque_personne, chargé une fois dans son cache (_detecteur["cpu"])."""
    import torch
    import tour360_composite as tc
    from torchvision.models.detection import MaskRCNN_ResNet50_FPN_V2_Weights, maskrcnn_resnet50_fpn_v2
    poids = MaskRCNN_ResNet50_FPN_V2_Weights.DEFAULT
    if "cpu" not in tc._detecteur:
        tc._detecteur["cpu"] = maskrcnn_resnet50_fpn_v2(weights=poids).eval().to("cpu")
    with torch.no_grad():
        r = tc._detecteur["cpu"]([torch.from_numpy(img / 255.0).permute(2, 0, 1).float()])[0]
    noms = poids.meta["categories"]
    return [{"label": int(e), "nom": noms[int(e)], "score": float(s), "masque": m[0].numpy()}
            for e, s, m in zip(r["labels"], r["scores"], r["masks"])]


def silhouette_objets(detections: list, forme=(None, None)) -> tuple:
    """(masque 0-1 adouci, {objets, ignores}, zone des objets) : les personnes de score ≥ SCORE_PERSONNE, plus toute
    autre détection au même seuil dont le masque touche la personne dilatée de CONTACT_PX ; puis ELARGI_PX et le
    fondu de masque_personne. La zone = le cœur (> 0,5) des objets retenus, hors de la personne. Aucune classe en
    dur ; sans personne, rien (le recollage dira « pas de personne détourée »)."""
    from scipy import ndimage
    import tour360_composite as tc
    h, l = forme if forme[0] else (tour360.VUE_H, tour360.VUE_L)
    sures = [d for d in detections if d["score"] >= tc.SCORE_PERSONNE]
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
    return tc._flou(tout.astype(np.float32) * 255, tc.FONDU / 2) / 255, info, zone & ~personne


def recoller(png: bytes, entree_png: bytes, m: np.ndarray):
    """La personne de `png` (masque `m`, déjà adouci) posée sur l'entrée floue ; None si le masque est vide."""
    if not m.any():
        return None
    a = np.asarray(_vue(png), np.float32)
    b = np.asarray(_vue(entree_png), np.float32)
    sortie = a * m[..., None] + b * (1 - m[..., None])
    tampon = io.BytesIO()
    Image.fromarray(np.clip(sortie + 0.5, 0, 255).astype(np.uint8)).save(tampon, "PNG")
    return tampon.getvalue()


# --- Le calcul du Studio -------------------------------------------------------------------------------------------

def vue_studio(pano: bytes, cap: float, fx: float) -> bytes:
    """La vue au cap, par le script du Studio (construire_incrustation "vue"), exécuté ici comme app._tour360_local."""
    with tempfile.TemporaryDirectory(prefix="gros_plan_vue_") as t:
        t = Path(t)
        (t / "script.py").write_text(tour360.construire_incrustation("vue", pano, cap, fx), encoding="utf-8")
        r = subprocess.run([sys.executable, str(t / "script.py")], cwd=str(t), capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           env=dict(os.environ, FREE_AI_OUTPUT_DIR=str(t / "output"), PYTHONIOENCODING="utf-8"))
        if r.returncode != 0:
            raise RuntimeError("La vue du gros plan a échoué : %s" % (r.stderr or "")[-300:])
        return (t / "output" / "vue.png").read_bytes()


def entree(vue: bytes, cadre) -> bytes:
    """app._tour360_peindre.gros_plan : la vue recadrée sur le haut du corps, agrandie aux vues du tour, floutée."""
    tampon = io.BytesIO()
    Image.open(io.BytesIO(vue)).convert("RGB").crop(cadre).resize(
        (tour360.VUE_L, tour360.VUE_H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(tour360.FLOU_GROS_PLAN)).save(
        tampon, "PNG")
    return tampon.getvalue()


def demande_qwen(v: dict, image: bytes, masque) -> dict:
    """La demande du Studio (carte d'ici : poids à plat sur /poids), masque seulement en retouche."""
    png = rq.masque_rectangle(tour360.VUE_L, tour360.VUE_H, masque) if v["masque"] else None
    return rq.demande(image, v["refs"], v["texte"], v["graine"], masque=png, maison=True)


def qwen_local(d: dict, travail: Path, sortie: Path) -> tuple:
    from anyangle_local import tourner      # ici : docker n'est demandé qu'avec la carte
    return tourner(d, travail, sortie)


def qwen_a_blanc(image: bytes, masque, v: dict) -> bytes:
    """L'image factice : l'entrée floue, le masque tracé s'il y en a un."""
    im = Image.open(io.BytesIO(image)).convert("RGB")
    dessin = ImageDraw.Draw(im)
    if v["masque"]:
        dessin.rectangle(masque, outline=(255, 0, 0), width=6)
    # l'étiquette dans la bande de la personne : hors des bandes du fond (fond() les mesure)
    dessin.text((masque[0] + 24, 24), "A BLANC\n" + v["nom"], fill=(255, 255, 0), font=_police(32))
    tampon = io.BytesIO()
    im.save(tampon, "PNG")
    return tampon.getvalue()


# --- Le juge -------------------------------------------------------------------------------------------------------

def _cle_routeur() -> str:
    # l'environnement du processus seulement, posée par le propriétaire au lancement ; ni .env ni le conteneur
    cle = os.environ.get("FREE_TIER_MANAGER_KEY", "").strip()
    if not cle:
        raise RuntimeError("Clé du routeur absente : posez FREE_TIER_MANAGER_KEY dans l'environnement du banc.")
    return cle


def chat_routeur(consigne: str, images: list, modele: str = MODELE_JUGE) -> str:
    """Le corps de app._chat_du_studio, envoyé au routeur publié sur l'hôte."""
    contenu = [{"type": "text", "text": consigne}] + [{"type": "image_url", "image_url": {"url": u}} for u in images]
    corps = json.dumps({"model": modele, "stream": False, "messages": [{"role": "user", "content": contenu}]})
    requete = urllib.request.Request(
        os.environ.get("ROUTEUR_URL", "http://127.0.0.1:8010") + "/v1/chat/completions", data=corps.encode(),
        headers={"Authorization": "Bearer " + _cle_routeur(), "X-Studio-Interne": "1",
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(requete, timeout=300) as r:
        d = json.loads(r.read())
    choix = (d.get("choices") or [{}])[0]
    if str(choix.get("finish_reason") or "").startswith("content_filter"):
        raise RuntimeError("le filtre du modèle a refusé")
    return (choix.get("message") or {}).get("content") or ""


def chat_a_blanc(consigne: str, images: list) -> str:
    return VERDICT_A_BLANC


def juger(chat, png: bytes, refs: list) -> tuple:
    """(réponse brute, raison ou None) : le juge voit le gros plan + les 2 visages, comme Tour._gros_plan."""
    try:
        brut = chat(tour360.CONSIGNE_GROS_PLAN, [tour360._data_url(x) for x in [png] + refs[:2]])
    except Exception as exc:  # noqa: BLE001 — un juge muet est une case refusée, pas un banc arrêté
        return "", "juge : %s" % str(exc)[:200]
    return brut, tour360.verdict_gros_plan(brut)


# --- Kaggle, par l'API du Studio (08/10, décision du propriétaire) ---------------------------------------------------
# Les identifiants Kaggle restent dans le conteneur : le banc pousse un travail par POST /jobs (provider kaggle,
# app.create_job -> run_kaggle), le suit par GET /jobs/{id}, rapatrie ses artefacts par GET /artifacts/{id}. La clé
# de l'API : SANDBOX_MANAGER_KEY de l'environnement du banc seulement, jamais écrite. Le code envoyé = le script du
# Studio (retouche_qwen._SCRIPT, mêmes poids int8, même graphe), ComfyUI posé comme chez Modal (video_h3.COMMANDES),
# ComfyUI en --lowvram (T4 : 16 Go, ni bf16 ni fp8 natifs), une sonde de mémoire autour.
# Essai 1 (contrôleur, 08/10) : charge-t-il, quelle mémoire, quel temps ; 1 image, references, 2 visages, graine 11.
# Entrées réduites pour tenir sous MAX_JOB_CODE (500 000 octets, app.py) : ce résultat ne compare pas de variantes.
STUDIO_URL = "http://127.0.0.1:8020"
CODE_MAX = 480_000                       # sous MAX_JOB_CODE = 500 000 octets (app.py), marge pour l'enveloppe
QUALITES_JPEG = (90, 85, 80, 75, 70)
PHOTO_COTE = 768
COMFY_KAGGLE, POIDS_KAGGLE = "/tmp/ComfyUI", "/tmp/poids"   # hors de /kaggle/working, que Kaggle rapatrie
ECHEANCE_S = 3600 + 900                  # le délai Kaggle du Studio + une marge ; au-delà, le banc cesse d'attendre
TERMINES = ("succeeded", "failed", "cancelled", "needs_configuration", "handoff_ready", "introuvable")
_ARGS_COMFY = '"--output-directory", "/tmp/sortie"]'

_KAGGLE = r'''
import json, os, shutil, subprocess, sys, threading, time
from pathlib import Path
OUT = Path(os.environ["FREE_AI_OUTPUT_DIR"])
OUT.mkdir(parents=True, exist_ok=True)
M = {"commandes": COMMANDES}
t0 = time.time()
pic = {"gpu_mo": {}, "ram_mo": 0}
fini = threading.Event()


def sonde():
    while not fini.is_set():
        try:
            r = subprocess.run(["nvidia-smi", "--query-gpu=index,memory.used,memory.total,name",
                                "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10)
            for ligne in r.stdout.strip().splitlines():
                i, util, total, nom = [x.strip() for x in ligne.split(",")]
                pic["gpu_mo"][i] = max(pic["gpu_mo"].get(i, 0), int(util))
                M.setdefault("gpus", {})[i] = {"nom": nom, "total_mo": int(total)}
            info = dict(l.split(":", 1) for l in Path("/proc/meminfo").read_text().splitlines() if ":" in l)
            kio = lambda k: int(info[k].split()[0])
            M["ram_totale_mo"] = kio("MemTotal") // 1024
            pic["ram_mo"] = max(pic["ram_mo"], (kio("MemTotal") - kio("MemAvailable")) // 1024)
        except Exception as exc:  # noqa: BLE001
            M["sonde_erreur"] = repr(exc)[:200]
        fini.wait(2)


threading.Thread(target=sonde, daemon=True).start()
try:
    for c in COMMANDES:
        r = subprocess.run(c, shell=True, capture_output=True, text=True)
        if r.returncode:
            M["echec_commande"] = {"commande": c, "sortie": (r.stdout + r.stderr)[-2000:]}
            raise RuntimeError("commande en échec")
    M["comfy_s"] = round(time.time() - t0, 1)
    Path("/tmp/retouche.py").write_text(SCRIPT, encoding="utf-8")
    t = time.time()
    r = subprocess.run([sys.executable, "/tmp/retouche.py"], capture_output=True, text=True,
                       env=dict(os.environ, FREE_AI_OUTPUT_DIR=str(OUT)))
    M.update({"rc": r.returncode, "script_s": round(time.time() - t, 1), "stderr": r.stderr[-4000:]})
    for ligne in r.stdout.splitlines():
        if ligne.startswith("RETOUCHE "):
            M["retouche"] = json.loads(ligne[9:])        # poids_s (téléchargement HF), dessin_s, total_s
except BaseException as exc:  # noqa: BLE001 — tout échec reste dans mesures.json
    M["exception"] = repr(exc)[:500]
finally:
    fini.set()
    M.update({"pic_gpu_mo": pic["gpu_mo"], "pic_ram_mo": pic["ram_mo"], "total_s": round(time.time() - t0, 1)})
    if Path("/tmp/comfy.log").is_file():
        shutil.copyfile("/tmp/comfy.log", OUT / "comfy.log")
    (OUT / "mesures.json").write_text(json.dumps(M, indent=1), encoding="utf-8")
# toujours 0 : un notebook en erreur n'est jamais rapatrié (app.attendre_kaggle ne lit la sortie que sur
# « complete »), et l'échec (rc, echec_commande, stderr, comfy.log) est justement ce que l'essai doit rapporter
sys.exit(0)
'''


def reduire(octets: bytes, qualite: int, cote: int = None) -> bytes:
    """En JPEG, le plus grand côté ramené à `cote` s'il est plus grand."""
    im = Image.open(io.BytesIO(octets)).convert("RGB")
    if cote and max(im.size) > cote:
        k = cote / max(im.size)
        im = im.resize((round(im.width * k), round(im.height * k)), Image.LANCZOS)
    tampon = io.BytesIO()
    im.save(tampon, "JPEG", quality=qualite)
    return tampon.getvalue()


def code_kaggle(d: dict) -> str:
    """Le code poussé : ComfyUI posé, puis le script du Studio sur la demande `d`, sous la sonde de mémoire."""
    import video_h3
    d = dict(d, comfy=COMFY_KAGGLE, base_poids=POIDS_KAGGLE)
    script = video_h3._emballer(rq._SCRIPT, d)
    assert script.count(_ARGS_COMFY) == 1
    script = script.replace(_ARGS_COMFY, _ARGS_COMFY[:-1] + ', "--lowvram"]')
    commandes = [c.replace(video_h3.DOSSIER_COMFY, COMFY_KAGGLE) for c in video_h3.COMMANDES]
    return "COMMANDES = %r\nSCRIPT = %r\n" % (commandes, script) + _KAGGLE


def essai_kaggle_code(ctx: dict, v: dict, image: bytes) -> tuple:
    """(code, entrées) : la première qualité JPEG dont le code tient sous CODE_MAX ; ValueError sinon."""
    for q in QUALITES_JPEG:
        refs = [reduire(r, q, PHOTO_COTE) for r in v["refs"]]
        d = rq.demande(reduire(image, q), refs, v["texte"], v["graine"],
                       masque=rq.masque_rectangle(tour360.VUE_L, tour360.VUE_H, ctx["masque"]) if v["masque"]
                       else None)
        code = code_kaggle(d)
        if len(code.encode()) <= CODE_MAX:
            return code, "reduites (jpeg q%d, photos %d)" % (q, PHOTO_COTE)
    raise ValueError("Même en JPEG q%d, le code dépasse %d octets." % (QUALITES_JPEG[-1], CODE_MAX))


def raison_d_echec(fiche: dict, mesures: dict, journal: Path) -> str:
    """Pourquoi il n'y a pas d'image : le statut du travail, sinon ce que le script a noté dans mesures.json (rc,
    commande en échec, fin de stderr), sinon la fin de comfy.log."""
    if fiche.get("status") != "succeeded":
        return "Kaggle : %s (%s)" % (fiche.get("status"), str(fiche.get("error") or "")[-300:])
    if not mesures:
        return "Kaggle : fini sans image ni mesures.json"
    if mesures.get("echec_commande"):
        e = mesures["echec_commande"]
        return "Kaggle : « %s » a échoué : %s" % (e.get("commande"), str(e.get("sortie") or "")[-300:])
    fin = str(mesures.get("stderr") or mesures.get("exception") or "").strip()
    if not fin and journal.is_file():
        fin = journal.read_text(encoding="utf-8", errors="replace").strip()
    return "Kaggle : script rc %s : %s" % (mesures.get("rc"), fin[-300:] or "aucune trace")


class Studio:
    """L'API /jobs du Studio. La clé : SANDBOX_MANAGER_KEY de l'environnement, jamais écrite ni affichée."""

    def __init__(self, url: str = None, cle: str = None):
        self.url = (url or os.environ.get("STUDIO_URL") or STUDIO_URL).rstrip("/")
        self._cle = cle if cle is not None else os.environ.get("SANDBOX_MANAGER_KEY", "").strip()
        if not self._cle:
            raise SystemExit("SANDBOX_MANAGER_KEY absente de l'environnement du banc : rien n'est envoyé. "
                             "Le propriétaire la pose au lancement.")

    def _appel(self, chemin: str, corps: dict = None) -> bytes:
        requete = urllib.request.Request(self.url + chemin, data=json.dumps(corps).encode() if corps else None,
                                         headers={"Authorization": "Bearer " + self._cle,
                                                  "Content-Type": "application/json"})
        with urllib.request.urlopen(requete, timeout=120) as r:
            return r.read()

    def pousser(self, code: str, titre: str) -> dict:
        return json.loads(self._appel("/jobs", {"provider": "kaggle", "gpu": True, "internet": True,
                                                "title": titre, "code": code}))

    def fiche(self, jid: str) -> dict:
        return json.loads(self._appel("/jobs/" + jid))

    def artefact(self, aid: str) -> bytes:
        return self._appel("/artifacts/" + aid)


def essai_kaggle(tour, sortie, studio: Studio = None, chat=None, dormir=time.sleep, pas_s: float = 30.0,
                 horloge=time.time) -> dict:
    """Essai 1 : chargement + 1 image (references, 2 visages, graine 11) sur Kaggle, jugée ici."""
    studio = studio or Studio()
    ctx = lire_tour(tour)
    v = variantes(ctx, ("references",), (2,), (0,))[0]
    sortie = Path(sortie)
    (sortie / "entrees").mkdir(parents=True, exist_ok=True)
    image = entree(vue_studio(v["source"].read_bytes(), ctx["cap"], ctx["fx"]), ctx["cadre"])
    (sortie / "entrees" / "references_entree.png").write_bytes(image)
    code, entrees = essai_kaggle_code(ctx, v, image)
    debut = time.time()
    fiche = studio.pousser(code, "Banc gros plan : essai 1 Kaggle")
    jid = fiche["id"]
    print("POUSSE", jid, "(%d octets de code)" % len(code.encode()), flush=True)
    echeance = horloge() + ECHEANCE_S
    while fiche.get("status") not in TERMINES:
        if horloge() > echeance:
            # un Studio redémarré ou une fiche bloquée : le travail n'est pas touché, le banc le dit
            fiche = dict(fiche, status="non terminé", artifacts=[],
                         error="pas fini après %d s d'attente du banc" % ECHEANCE_S)
            break
        dormir(pas_s)
        fiche = studio.fiche(jid)
    session = time.time() - debut
    mesures, png = {}, sortie / (v["nom"] + ".png")
    for a in fiche.get("artifacts") or []:
        if a.get("skipped") or not a.get("id"):
            continue
        octets = studio.artefact(a["id"])
        if a["name"] == "retouche.png":
            png.write_bytes(octets)
        elif a["name"] == "mesures.json":
            mesures = json.loads(octets)
        elif a["name"] == "comfy.log":
            (sortie / "comfy.log").write_bytes(octets)
    t = time.time()
    if fiche["status"] == "succeeded" and png.is_file():
        brut, raison = juger(chat or chat_routeur, png.read_bytes(), v["refs"])
    else:
        brut, raison = "", raison_d_echec(fiche, mesures, sortie / "comfy.log")
    resultat = {"nom": v["nom"], "mode": v["mode"], "photos": v["photos"], "graine": v["graine"],
                "source": v["source"].name, "masque": v["masque"], "poids": POIDS["kaggle"], "reponse": brut,
                "raison": raison, "fond": fond(png.read_bytes(), image, ctx["masque"]) if png.is_file() else None,
                "juge_s": round(time.time() - t, 1), "png": str(png) if png.is_file() else None}
    retouche = mesures.get("retouche") or {}
    (sortie / "verdicts.json").write_text(json.dumps(
        {"tour": str(ctx["dossier"]), "a_blanc": False, "ou": "kaggle", "poids": POIDS["kaggle"],
         "entrees": entrees, "comparable": False, "travail": jid, "statut": fiche.get("status"),
         "session_s": round(session, 1), "telechargement_s": retouche.get("poids_s"),
         "dessin_s": retouche.get("dessin_s"), "comfy_s": mesures.get("comfy_s"),
         "pic_gpu_mo": mesures.get("pic_gpu_mo"), "pic_ram_mo": mesures.get("pic_ram_mo"),
         "gpus": mesures.get("gpus"), "ram_totale_mo": mesures.get("ram_totale_mo"), "mesures": mesures,
         "cap": ctx["cap"], "cadre": [round(c, 1) for c in ctx["cadre"]], "images": [resultat]},
        ensure_ascii=False, indent=1), encoding="utf-8")
    print("FAIT", fiche.get("status"), "OK" if raison is None else raison, flush=True)
    return {"verdicts": sortie / "verdicts.json", "resultat": resultat, "fiche": fiche}


# --- Le carnet Colab -----------------------------------------------------------------------------------------------
# colab_pont.py (le pont du Studio) n'ouvre aucun port : dans le Studio, l'onglet Colab se branche sur la route
# websocket de app.py (colab_branchement, port 8020). Hors du conteneur, cette écoute-ci la remplace : 127.0.0.1
# seulement, un port libre (jamais 8020), les gardes de Pont.refus, le sous-protocole mcp, puis Pont.servir.

class Ecoute:
    """`with Ecoute(pont) as e:` -> e.port, e.adresse (le carnet à ouvrir) ; fermée en sortant, même sur une erreur."""

    def __init__(self, pont, port: int = 0):
        if int(port) == 8020:
            raise ValueError("8020 est le port du Studio.")
        self.pont, self.port, self.adresse = pont, int(port), ""
        self._boucle = self._fil = self._serveur = None

    def _garde(self, connexion, requete):
        from urllib.parse import parse_qs, urlsplit
        entete = requete.headers.get("Authorization", "") or ""
        jeton = (parse_qs(urlsplit(requete.path).query).get("access_token") or [""])[0] or (
            entete[7:] if entete.startswith("Bearer ") else "")
        refus = self.pont.refus(requete.headers.get("Origin"), jeton)
        if refus:
            self.pont.dernier_refus = refus
            return connexion.respond(403, "refus : %s\n" % refus)
        return None

    async def _tenir(self, connexion):
        from websockets.exceptions import ConnectionClosed
        try:
            await self.pont.servir(connexion.send, connexion.recv)
        except ConnectionClosed:
            pass

    def __enter__(self):
        import asyncio
        import threading
        from websockets.asyncio.server import serve
        pret = threading.Event()

        def fil():
            self._boucle = asyncio.new_event_loop()
            asyncio.set_event_loop(self._boucle)

            async def demarrer():
                self._serveur = await serve(self._tenir, "127.0.0.1", self.port, subprotocols=["mcp"],
                                            process_request=self._garde)
            self._boucle.run_until_complete(demarrer())
            self.port = self._serveur.sockets[0].getsockname()[1]
            pret.set()
            self._boucle.run_forever()

        self._fil = threading.Thread(target=fil, name="ecoute-colab", daemon=True)
        self._fil.start()
        if not pret.wait(10):
            raise RuntimeError("L'écoute du carnet Colab n'a pas démarré.")
        self.adresse = self.pont.adresse(self.port)
        return self

    def __exit__(self, *exc):
        import asyncio

        async def arreter():
            # sans attendre les sessions : Pont.servir attend jusqu'à APPEL_S la réponse d'un onglet parti
            self._serveur.close()
            for t in asyncio.all_tasks():
                if t is not asyncio.current_task():
                    t.cancel()
        if self._boucle is not None:
            asyncio.run_coroutine_threadsafe(arreter(), self._boucle).result(10)
            self._boucle.call_soon_threadsafe(self._boucle.stop)
            self._fil.join(10)
        return False


# --- Le fond -------------------------------------------------------------------------------------------------------
# v15d (08/10) : gros plan accepté au 1er essai en "references", mais la pièce redessinée nette au lieu de la pièce
# floue de l'entrée. Le fond se mesure hors de la personne : une bande à gauche, une à droite de la bande de son
# masque (cadre_gros_plan), écartées de MARGE_FOND de la largeur ; la personne est au même endroit dans les deux modes.
MARGE_FOND = 0.05


def _gris(png: bytes) -> np.ndarray:
    im = Image.open(io.BytesIO(png)).convert("L")
    if im.size != (tour360.VUE_L, tour360.VUE_H):
        im = im.resize((tour360.VUE_L, tour360.VUE_H), Image.LANCZOS)
    return np.asarray(im, np.float32)


def _nettete(g: np.ndarray) -> float:
    """Variance du laplacien : grande sur une image nette, petite sur une image floue."""
    lap = g[1:-1, :-2] + g[1:-1, 2:] + g[:-2, 1:-1] + g[2:, 1:-1] - 4 * g[1:-1, 1:-1]
    return float(lap.var())


def fond(sortie: bytes, entree_png: bytes, masque) -> dict:
    """L'écart moyen (0-255, gris) entre le fond du gros plan et la vue floue d'entrée, et le rapport de netteté
    sortie / entrée (≈ 1 : flou gardé ; ≫ 1 : pièce redessinée nette), sur les bandes gauche et droite."""
    a, b = _gris(sortie), _gris(entree_png)
    marge = round(MARGE_FOND * tour360.VUE_L)
    bandes = [(0, masque[0] - marge), (masque[2] + marge, tour360.VUE_L)]
    bandes = [(x0, x1) for x0, x1 in bandes if x1 - x0 >= 16]
    if not bandes:
        return {"ecart": None, "nettete": None, "bandes": []}
    ecart = np.concatenate([np.abs(a[:, x0:x1] - b[:, x0:x1]).ravel() for x0, x1 in bandes]).mean()
    na = sum(_nettete(a[:, x0:x1]) for x0, x1 in bandes)
    nb = sum(_nettete(b[:, x0:x1]) for x0, x1 in bandes)
    return {"ecart": round(float(ecart), 1), "nettete": round(na / nb, 2) if nb > 0 else None,
            "bandes": [list(x) for x in bandes]}


HORS_SILHOUETTE = "hors silhouette"
BORD_SILHOUETTE = 2        # px ajoutés au masque dilaté : le laplacien d'un pixel voit ses voisins
FOND_MIN = 0.05            # part de l'image : en deçà, plus assez de fond pour le mesurer


def fond_silhouette(sortie: bytes, entree_png: bytes, m: np.ndarray) -> dict:
    """Comme fond(), mais sur tout pixel hors de la silhouette détourée (masque_personne, déjà dilaté, + BORD) :
    en references Qwen place la personne où il veut, les bandes fixes la comptaient (08/10, épaule à x≈130)."""
    from scipy import ndimage
    a, b = _gris(sortie), _gris(entree_png)
    hors = ~ndimage.binary_dilation(m > 0, iterations=BORD_SILHOUETTE)
    part = float(hors.mean())
    if part < FOND_MIN:
        return {"ecart": None, "nettete": None, "mesure": HORS_SILHOUETTE, "part_fond": round(part, 3)}
    dedans = hors[1:-1, 1:-1]

    def lap(g):
        return (g[1:-1, :-2] + g[1:-1, 2:] + g[:-2, 1:-1] + g[2:, 1:-1] - 4 * g[1:-1, 1:-1])[dedans]
    nb = float(lap(b).var())
    return {"ecart": round(float(np.abs(a - b)[hors].mean()), 1),
            "nettete": round(float(lap(a).var()) / nb, 2) if nb > 0 else None,
            "mesure": HORS_SILHOUETTE, "part_fond": round(part, 3)}


def fond_silhouette_dossier(dossier, detourer=_detourer) -> dict:
    """La grille 1 remesurée hors silhouette, sur le processeur : <dossier>/fond_silhouette.json, verdicts.json
    intact."""
    dossier = Path(dossier)
    v = json.loads((dossier / "verdicts.json").read_text(encoding="utf-8"))
    sortie = {"mesure": HORS_SILHOUETTE, "images": []}
    for r in v["images"]:
        if not r.get("png") or not Path(r["png"]).is_file():
            continue
        png = Path(r["png"]).read_bytes()
        m, t = silhouette(png, detourer)
        entree_png = (dossier / "entrees" / ("%s_entree.png" % r["mode"])).read_bytes()
        f = fond_silhouette(png, entree_png, m) if m.any() else {"ecart": None, "nettete": None,
                                                                 "mesure": "pas de personne détourée"}
        sortie["images"].append({"nom": r["nom"], "fond_bandes": r.get("fond"), "fond": f, "detourage_s": t})
        print("FOND", r["nom"], f, flush=True)
    (dossier / "fond_silhouette.json").write_text(json.dumps(sortie, ensure_ascii=False, indent=1), encoding="utf-8")
    return sortie


def _ecart_zone(a: bytes, b: bytes, zone: np.ndarray):
    return round(float(np.abs(_gris(a) - _gris(b))[zone].mean()), 1) if zone.any() else None


def recoller_dossier(grille, sortie=None, detecter=_detecter) -> dict:
    """--recoller-dossier : le recollage C refait depuis les témoins A d'une grille --flou, avec la silhouette
    personne + objets tenus ; sur le processeur, sans Qwen ni juge. Par graine : l'écart de la zone des objets à A
    (ancienne C : le livre fondu ; nouvelle : ≈ 0) et la part de l'image sous la silhouette (ne doit pas manger
    la pièce). -> <sortie>/references_flou_objet_<k>.png, recollage_objet.json, planche.png (C ancienne | nouvelle)."""
    grille = Path(grille)
    sortie = Path(sortie) if sortie else grille.with_name(grille.name.replace("_flou_", "_flou_objet_"))
    sortie.mkdir(parents=True, exist_ok=True)
    v = json.loads((grille / "verdicts.json").read_text(encoding="utf-8"))
    entree_png = (grille / "entrees" / "references_entree.png").read_bytes()
    lignes = []
    for r in v["images"]:
        if r.get("variante") != "temoin" or not r.get("png"):
            continue
        k = r["graine"] - tour360.GRAINE
        a = Path(r["png"]).read_bytes()
        ancienne = grille / ("references_flou_recollage_%d.png" % k)
        t = time.time()
        detections = detecter(np.asarray(_vue(a), np.uint8))
        m, info, zone = silhouette_objets(detections)
        detection_s = round(time.time() - t, 1)
        m_ancien = silhouette_objets([d for d in detections if d["label"] == PERSONNE])[0]
        nouvelle = recoller(a, entree_png, m)
        png = sortie / ("references_flou_objet_%d.png" % k)
        if nouvelle is not None:
            png.write_bytes(nouvelle)
        lignes.append({
            "graine": r["graine"], "temoin": r["png"], "ancienne": str(ancienne) if ancienne.is_file() else None,
            "nouvelle": str(png) if nouvelle is not None else None,
            "raison": None if nouvelle is not None else "pas de personne détourée",
            "objets": info["objets"], "ignores": info["ignores"], "part_zone_objets": round(float(zone.mean()), 4),
            "ecart_objet_ancienne": _ecart_zone(ancienne.read_bytes(), a, zone) if ancienne.is_file() else None,
            "ecart_objet_nouvelle": _ecart_zone(nouvelle, a, zone) if nouvelle is not None else None,
            "part_silhouette_ancienne": round(float((m_ancien > 0.5).mean()), 3),
            "part_silhouette_nouvelle": round(float((m > 0.5).mean()), 3), "detection_s": detection_s})
        print("RECOLLE", k, {c: lignes[-1][c] for c in ("objets", "ecart_objet_ancienne", "ecart_objet_nouvelle",
                                                        "part_silhouette_ancienne", "part_silhouette_nouvelle",
                                                        "detection_s")}, flush=True)
    resultat = {"grille": str(grille), "contact_px": CONTACT_PX, "elargi_px": ELARGI_PX, "lignes": lignes}
    (sortie / "recollage_objet.json").write_text(json.dumps(resultat, ensure_ascii=False, indent=1),
                                                 encoding="utf-8")
    planche_avant_apres(lignes, sortie / "planche.png")
    return resultat


def planche_avant_apres(lignes: list, chemin: Path, case=(672, 384)):
    """Une ligne par graine : C ancienne (personne seule) | C nouvelle (personne + objets tenus)."""
    bas, police = 70, _police(16)
    im = Image.new("RGB", (2 * case[0], len(lignes) * (case[1] + bas)), (24, 24, 24))
    dessin = ImageDraw.Draw(im)
    for i, ligne in enumerate(lignes):
        y = i * (case[1] + bas)
        objets = ", ".join("%s %.2f" % (o["nom"], o["score"]) for o in ligne["objets"]) or "aucun objet tenu"
        for j, (cle, titre, ecart, part) in enumerate((
                ("ancienne", "C ancienne (personne seule)", ligne["ecart_objet_ancienne"],
                 ligne["part_silhouette_ancienne"]),
                ("nouvelle", "C nouvelle (+ %s)" % objets, ligne["ecart_objet_nouvelle"],
                 ligne["part_silhouette_nouvelle"]))):
            x = j * case[0]
            if ligne[cle]:
                im.paste(Image.open(ligne[cle]).convert("RGB").resize(case, Image.LANCZOS), (x, y))
            dessin.text((x + 6, y + case[1] + 4), "%s · graine %d" % (titre, ligne["graine"]),
                        fill=(230, 230, 230), font=police)
            dessin.text((x + 6, y + case[1] + 26), "objet : écart à A %s ; silhouette %.1f %% de l'image" % (
                "—" if ecart is None else "%.1f" % ecart, 100 * part), fill=(160, 190, 240), font=police)
            if not ligne[cle]:
                dessin.text((x + 6, y + case[1] + 46), ligne["raison"] or "absente", fill=(240, 110, 90), font=police)
    im.save(chemin)


# --- La planche ----------------------------------------------------------------------------------------------------

def _police(taille: int):
    for nom in ("arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(nom, taille)
        except OSError:
            pass
    return ImageFont.load_default(size=taille)


def _lignes(texte: str, n: int) -> list:
    mots, lignes = texte.split(), [""]
    for m in mots:
        if len(lignes[-1]) + len(m) + 1 > n:
            lignes.append(m)
        else:
            lignes[-1] = (lignes[-1] + " " + m).strip()
    return lignes


def planche(resultats: list, chemin: Path, colonnes: int, case=(448, 256)):
    """Une ligne par (mode, photos), une colonne par graine ; sous chaque case la variante et le verdict."""
    lignes = (len(resultats) + colonnes - 1) // colonnes
    bas, police = 96, _police(15)
    im = Image.new("RGB", (colonnes * case[0], lignes * (case[1] + bas)), (24, 24, 24))
    dessin = ImageDraw.Draw(im)
    for i, r in enumerate(resultats):
        x, y = (i % colonnes) * case[0], (i // colonnes) * (case[1] + bas)
        if r.get("png") and Path(r["png"]).is_file():
            im.paste(Image.open(r["png"]).convert("RGB").resize(case, Image.LANCZOS), (x, y))
        ok = r["raison"] is None
        quoi = r.get("variante") or NOM_PHOTOS[r["photos"]]
        if r.get("detourage_s") is not None:
            quoi += " (détourage %.1f s)" % r["detourage_s"]
        dessin.text((x + 6, y + case[1] + 4), "%s · %s · graine %d" % (r["mode"], quoi, r["graine"]),
                    fill=(230, 230, 230), font=police)
        f = r.get("fond") or {}
        if f.get("ecart") is not None:
            dessin.text((x + 6, y + case[1] + 24), "fond%s : écart %.1f, netteté x%s" % (
                " (hors silhouette)" if f.get("mesure") == HORS_SILHOUETTE else "", f["ecart"], f["nettete"]),
                fill=(160, 190, 240), font=police)
        if _en_attente(r):
            texte, couleur = NON_JUGE, (170, 170, 170)
        else:
            texte, couleur = ("OK", (90, 220, 90)) if ok else (r["raison"], (240, 110, 90))
        for k, ligne in enumerate(_lignes(texte, 52)[:3]):
            dessin.text((x + 6, y + case[1] + 44 + 17 * k), ligne, fill=couleur, font=police)
    # k/n par ligne (mode, photos) : la variante tient-elle sur les graines ? (rien tant qu'une case attend le juge)
    for i in range(0, len(resultats), colonnes):
        tient = _tient(resultats[i:i + colonnes])
        y = (i // colonnes) * (case[1] + bas) + case[1] - 24
        dessin.rectangle((0, y, 110, y + 24), fill=(0, 0, 0))
        dessin.text((6, y + 3), NON_JUGE if tient is None else "tient " + tient, fill=(255, 255, 255), font=police)
    # d'abord à côté, puis à la place : une planche ouverte dans la visionneuse Windows refuse d'être réécrite
    # (08/10, --juger : OSError 22) ; elle reste alors telle quelle et la nouvelle s'appelle planche_jugee.png
    chemin = Path(chemin)
    provisoire = chemin.with_name(chemin.stem + ".tmp.png")
    im.save(provisoire)
    try:
        os.replace(provisoire, chemin)
    except OSError:
        repli = chemin.with_name(chemin.stem + "_jugee.png")
        try:
            os.replace(provisoire, repli)
        except OSError:
            repli = provisoire
        print("%s est ouverte ailleurs : la planche est écrite dans %s." % (chemin.name, repli.name), flush=True)
        return repli
    return chemin


def _en_attente(r: dict) -> bool:
    """Une image faite que le juge n'a pas vue (--sans-juge) : ni tenue ni refusée."""
    return r.get("juge") is False and bool(r.get("png"))


def _tient(ligne: list):
    """« k/n » sur les cases d'une ligne ; None tant qu'une case attend le juge (jamais 0/n)."""
    if any(_en_attente(r) for r in ligne):
        return None
    return "%d/%d" % (sum(r["raison"] is None for r in ligne), len(ligne))


# --- Le banc -------------------------------------------------------------------------------------------------------

def lancer(tour, sortie, a_blanc=False, modes=MODES, photos=PHOTOS, graines=GRAINES, chat=None,
           ou: str = "kaggle", juge: bool = True, flou: bool = False, detourer=_detourer) -> dict:
    if ou not in OU:
        raise ValueError("--ou vaut %s." % " ou ".join(OU))
    if ou != "ici" and not a_blanc:
        # Kaggle : la CLI de l'hôte n'est pas configurée (08/10) ; Colab : passé au second plan
        raise SystemExit("--ou %s n'est pas encore écrit ; --ou ici (par la file) ou --a-blanc." % ou)
    debut = time.time()
    poids = "aucun (a blanc)" if a_blanc else POIDS[ou]
    ctx = lire_tour(tour)
    grille = variantes_flou(ctx, graines) if flou else variantes(ctx, modes, photos, graines)
    sortie = Path(sortie)
    (sortie / "entrees").mkdir(parents=True, exist_ok=True)
    chat = chat or (chat_a_blanc if a_blanc else chat_routeur)
    # l'entrée de Qwen ne dépend que de la source : une vue par mode
    entrees = {}
    for mode in dict.fromkeys(v["mode"] for v in grille):
        entrees[mode] = entree(vue_studio(ctx["sources"][mode].read_bytes(), ctx["cap"], ctx["fx"]), ctx["cadre"])
        (sortie / "entrees" / ("%s_entree.png" % mode)).write_bytes(entrees[mode])
    (sortie / "entrees" / "masque.png").write_bytes(
        rq.masque_rectangle(tour360.VUE_L, tour360.VUE_H, ctx["masque"]))
    resultats, masques = [], {}
    for v in grille:
        png, t_qwen, t_detour, m = sortie / (v["nom"] + ".png"), None, None, None
        if v.get("variante") == "recollage":
            # C : l'image de A à la même graine, posée sur l'entrée floue par la silhouette de A (pas refaite) ;
            # Qwen ne tourne pas
            source, m = sortie / (v["depuis"] + ".png"), masques.get(v["depuis"])
            recolle = recoller(source.read_bytes(), entrees[v["mode"]], m) if m is not None else None
            if not source.is_file():
                echec = "pas d'image témoin (%s)" % v["depuis"]
            elif recolle is None:
                echec = "pas de personne détourée"              # rien n'est recollé, ce n'est pas une réussite
            else:
                png.write_bytes(recolle)
                echec = None
        else:
            d = demande_qwen(v, entrees[v["mode"]], ctx["masque"])
            # la demande sans ses images (base64), pour la relire
            (sortie / "entrees" / (v["nom"] + ".json")).write_text(json.dumps(
                {"texte": v["texte"], "graine": v["graine"], "source": v["source"].name, "masque": v["masque"],
                 "photos": len(v["refs"]), "graphe": d["graphe"], "classes": d["classes"]}, ensure_ascii=False,
                indent=1), encoding="utf-8")
            t = time.time()
            if a_blanc:
                png.write_bytes(qwen_a_blanc(entrees[v["mode"]], ctx["masque"], v))
                rc = 0
            else:
                rc, _ = qwen_local(d, sortie / "travail" / v["nom"], png)
            t_qwen = round(time.time() - t, 1)
            echec = None if rc == 0 and png.is_file() else (
                "Qwen a échoué (rc %s, voir travail/%s/sortie.log)" % (rc, v["nom"]))
            if flou and echec is None:
                # la silhouette mesure le fond de A et de B ; celle de A sert aussi à C
                m, t_detour = silhouette(png.read_bytes(), detourer)
                masques[v["nom"]] = m
        t = time.time()
        if echec is None:
            # --sans-juge : la case attend le juge (--juger <dossier>, lancé à part), ce n'est pas un refus
            brut, raison = juger(chat, png.read_bytes(), v["refs"]) if juge else ("", None)
        else:
            brut, raison = "", echec
        if not png.is_file():
            mesure = None
        elif not flou:
            mesure = fond(png.read_bytes(), entrees[v["mode"]], ctx["masque"])
        elif m is not None and m.any():
            mesure = fond_silhouette(png.read_bytes(), entrees[v["mode"]], m)
        else:
            mesure = {"ecart": None, "nettete": None, "mesure": "pas de personne détourée"}
        resultats.append({"nom": v["nom"], "mode": v["mode"], "photos": v["photos"], "graine": v["graine"],
                          "source": v["source"].name, "masque": v["masque"], "poids": poids, "reponse": brut,
                          "raison": raison, "fond": mesure, "qwen_s": t_qwen,
                          "juge_s": round(time.time() - t, 1) if juge else None, "juge": juge,
                          "png": str(png) if png.is_file() else None})
        if v.get("variante"):
            resultats[-1].update(variante=v["variante"], ligne=v["ligne"], detourage_s=t_detour,
                                 detourage_de=v["depuis"])
        print("FAIT", v["nom"], NON_JUGE if _en_attente(resultats[-1]) else "OK" if raison is None else raison,
              flush=True)
        ecrire_verdicts(sortie, ctx, a_blanc, ou, poids, resultats, len(graines), time.time() - debut)
    planche(resultats, sortie / "planche.png", len(graines))
    return {"planche": sortie / "planche.png", "resultats": resultats}


def ecrire_verdicts(sortie: Path, ctx: dict, a_blanc: bool, ou: str, poids: str, resultats: list, colonnes: int,
                    duree: float):
    (sortie / "verdicts.json").write_text(json.dumps(
        {"tour": str(ctx["dossier"]), "a_blanc": a_blanc, "ou": ou, "poids": poids, "session_s": round(duree, 1),
         "cap": ctx["cap"], "boite": list(ctx["boite"]), "cadre": [round(c, 1) for c in ctx["cadre"]],
         "masque": list(ctx["masque"]), "juge": not any(_en_attente(r) for r in resultats),
         "fond": "fond (hors silhouette)" if any(r.get("variante") for r in resultats) else "fond (bandes fixes)",
         "tient": _tient_par_ligne(resultats), "images": resultats}, ensure_ascii=False, indent=1), encoding="utf-8")


def _tient_par_ligne(resultats: list) -> dict:
    lignes = {}
    for r in resultats:
        lignes.setdefault(r.get("ligne") or "%s_%s" % (r["mode"], NOM_PHOTOS[r["photos"]]), []).append(r)
    return {k: _tient(ligne) for k, ligne in lignes.items()}


def juger_dossier(dossier, chat=None) -> dict:
    """--juger : le juge sur les images d'une grille faite --sans-juge, lancé à part (clé posée dans la console).
    Réécrit seulement raison, reponse, juge_s, juge des cases, puis tient, juge et la planche ; ni images ni temps."""
    if chat is None:
        try:
            _cle_routeur()
        except RuntimeError as exc:
            raise SystemExit("%s Rien n'est réécrit." % exc) from None
        chat = chat_routeur
    dossier = Path(dossier)
    v = json.loads((dossier / "verdicts.json").read_text(encoding="utf-8"))
    ctx = lire_tour(v["tour"])
    for r in v["images"]:
        if not _en_attente(r):
            continue
        t = time.time()
        r["reponse"], r["raison"] = juger(chat, Path(r["png"]).read_bytes(), ctx["photos"][r["photos"]])
        r["juge_s"], r["juge"] = round(time.time() - t, 1), True
        print("JUGE", r["nom"], "OK" if r["raison"] is None else r["raison"], flush=True)
    v["juge"] = not any(_en_attente(r) for r in v["images"])
    v["tient"] = _tient_par_ligne(v["images"])
    (dossier / "verdicts.json").write_text(json.dumps(v, ensure_ascii=False, indent=1), encoding="utf-8")
    planche(v["images"], dossier / "planche.png", len({r["graine"] for r in v["images"]}))
    return v


def _liste(a: list, option: str, defaut, conv):
    if option not in a:
        return defaut
    i = a.index(option)
    valeur = a[i + 1]
    del a[i:i + 2]
    return tuple(conv(x) for x in valeur.split(","))


def main(a):
    a = list(a)
    if "--essai-kaggle" in a:        # essai 1 : chargement + 1 image, entrées réduites
        a.remove("--essai-kaggle")
        sortie = a[1] if len(a) > 1 else str(Path.home() / "Desktop" / "leila_sf" / "atelier" /
                                              ("gros_plan_kaggle_" + datetime.now().strftime("%Y%m%d_%H%M")))
        print("ok", essai_kaggle(a[0], sortie)["verdicts"], flush=True)
        return
    if "--recoller-dossier" in a:    # spec 3 : C refait avec la personne + les objets tenus (processeur)
        i = a.index("--recoller-dossier")
        recoller_dossier(a[i + 1], a[i + 2] if len(a) > i + 2 else None)
        return
    if "--fond-silhouette" in a:     # une grille déjà faite, remesurée hors silhouette (processeur)
        fond_silhouette_dossier(a[a.index("--fond-silhouette") + 1])
        return
    if "--juger" in a:               # le juge seul, sur une grille faite --sans-juge
        print("ok", juger_dossier(a[a.index("--juger") + 1])["tient"], flush=True)
        return
    a_blanc = "--a-blanc" in a
    if a_blanc:
        a.remove("--a-blanc")
    juge = "--sans-juge" not in a
    if not juge:
        a.remove("--sans-juge")
    flou = "--flou" in a                 # grille 2 : references, 2 visages, témoin / texte / recollage
    if flou:
        a.remove("--flou")
    modes = _liste(a, "--modes", MODES, str)
    photos = _liste(a, "--photos", PHOTOS, int)
    graines = _liste(a, "--graines", GRAINES, int)
    ou = _liste(a, "--ou", ("kaggle",), str)[0]
    tour = a[0]
    sortie = a[1] if len(a) > 1 else str(Path.home() / "Desktop" / "leila_sf" / "atelier" /
                                          ("gros_plan_" + datetime.now().strftime("%Y%m%d_%H%M")))
    r = lancer(tour, sortie, a_blanc, modes, photos, graines, ou=ou, juge=juge, flou=flou)
    print("ok", r["planche"], flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])
