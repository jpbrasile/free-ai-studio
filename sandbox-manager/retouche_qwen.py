"""La deuxième retouche des images de départ : Qwen-Image 2.1 (Alibaba, 20/09/2026, « Qwen Research
License », non commerciale — relu le 05/10 sur la carte du modèle ; Apache-2.0 est la gamme 20B d'avant),
par les nœuds d'origine de ComfyUI v0.37.0 (TextEncodeQwenImage21), sur la machine H3 de Modal.

Demande du propriétaire, 04/10/2026 : « ajoute Qwen comme deuxième retouche dans le studio ».
Essai du même jour hors du Studio (« Le robot perdu », maître f970b321), L40S, graphe du modèle
officiel « image_qwen_image_2_1_image_edit » : 186 s en tout, dont 82 s de poids posés sur le
disque et 17 à 32 s par image. Pixel refait d'après sa fiche aux plans 3, 4 et 7, à une taille
plus juste que l'image du Studio ; mais la capsule retirée au plan 3 et Leila recadrée : la
consigne dit donc aussi les objets, le cadrage et la pose (allongé, assis, debout).
"""
import base64
import re
import struct
import zlib

import video_h3

HF = "Comfy-Org/Qwen-Image-2.1"
HF_REVISION = "cb504a4090723e43f17ad01cec0359490e2de613"   # relevée le 04/10/2026
UNET = "qwen_image_2.1_int8_convrot.safetensors"
ENCODEUR = "qwen3vl_8b_int8_convrot.safetensors"
VAE = "qwen_image_2.1_vae_bf16.safetensors"
FICHIERS = ("diffusion_models/" + UNET, "text_encoders/" + ENCODEUR, "vae/" + VAE)
DOSSIER_POIDS = video_h3.POINT_DE_MONTAGE + "/qwen-image-21"

# La machine de l'essai du 04/10.
GPU = "L40S"
MEMOIRE_MB = 32768
COEURS = 4.0
# Machine, ComfyUI, poids (17 Go la première fois), modèles chargés, une image : 186 s à
# l'essai pour quatre images. Au-delà, la machine est arrêtée.
DUREE_MAX_S = 600
PAQUETS = video_h3.PAQUETS_POIDS
RESOLUTION = 1024    # celle du modèle officiel
GRAINE = 42
REFERENCES_MAX = 15  # TextEncodeQwenImage21 prend 16 images, la première est l'image à reprendre
PART_MASQUE = 0.6    # recadrage : le masque fait 60 % de la hauteur du cadre (le reste = le contexte)
ADOUCIR_RECOLLAGE = 6  # px de l'image d'origine : bord du masque fondu au recollage (scripts/decor360/repeindre_qwen.py)
CLASSES = ("UNETLoader", "CLIPLoader", "VAELoader", "LoadImage", "TextEncodeQwenImage21", "KSampler",
           "VAEDecode", "SaveImage")

# Les vues de 3/4 d'une tenue (20/10, lot 3, « La princesse du château blanc ») : la photo de tenue reprise par la LoRA
# Multiple-Angles v2 (akhaliq/Qwen-Image-2.1-Multiple-Angles-LoRA, Apache-2.0), à poser dans poids/loras/ de la carte
# d'ici. Banc des angles du 20/10 (scripts/atelier/banc_angles.py) : 60° à 0,9 tourne (30° ne tourne pas) ; la LoRA
# garde le cadre de l'image de départ, d'où le buste recadré pour le visage ; la graine décide plus que l'étiquette,
# d'où 3 essais jugés. 40 pas, comme au banc. Empreinte relevée le 20/10 sur le fichier téléchargé.
LORA_ANGLES = {"nom": "multiple_angles_v2_step1500.safetensors", "force": 0.9, "pas": 40,
               "sha256": "548c57977c3f1c09c2c9e5f4e83e930cbc6f719c878a576ab8666ce29fef39b6"}
INVITE_TROIS_QUARTS = "<mva> front-right quarter view, eye-level shot"   # étiquettes de la carte du modèle (60°)

GARDER = ("Keep everything else in <image1> exactly as it is: the framing and the camera, the place, the light, "
          "every object (nothing is added, moved or removed), and every character's place, size, pose (lying, "
          "sitting or standing), the side they face and the direction they look. ")


def consigne(personnages: list, a_eviter=(), etats: str = "") -> str:
    """`personnages` : [(nom, nombre de photos)] dans l'ordre des images jointes, qui suivent <image1>.
    `etats` : l'état de départ des éléments du plan (video_h3.etats_au_debut), suivi même contre <image1>."""
    phrases, n = [], 2
    for nom, k in personnages:
        images = " and ".join("<image%d>" % i for i in range(n, n + k))
        phrases.append("%s is the character of %s." % (nom, images))
        n += k
    texte = (" ".join(phrases) + " In <image1>, replace each of them who does not look like their pictures with "
             "the one of the pictures, whole: head, body, proportions, material, colours, face and clothes, at the "
             "same place and facing the same way, with ITS OWN size and shape from the pictures even if the old one "
             "was taller or shaped differently; nothing of the old one remains. " + GARDER)
    if etats:
        texte += ("At this instant each element is exactly in this state, even where <image1> shows it otherwise: "
                  + etats + " ")
    fautes = [" ".join(str(f or "").split()).rstrip(".") for f in a_eviter]
    fautes = [f for f in fautes if f]
    if fautes:
        texte += "A previous attempt had these faults, avoid them: " + "; ".join(fautes) + "."
    return texte


def graphe(base: str, refs: list, texte: str, graine: int = GRAINE) -> dict:
    """Le modèle officiel « image_qwen_image_2_1_image_edit » de ComfyUI v0.37.0, en format API."""
    g = {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": UNET, "weight_dtype": "default"}},
         "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": ENCODEUR, "type": "qwen_image",
                                                     "device": "default"}},
         "3": {"class_type": "VAELoader", "inputs": {"vae_name": VAE}},
         "10": {"class_type": "LoadImage", "inputs": {"image": base}}}
    enc = {"clip": ["2", 0], "prompt": texte, "negative_prompt": "", "vae": ["3", 0], "resolution": RESOLUTION,
           "images.image_1": ["10", 0]}
    for k, r in enumerate(refs, 2):
        g[str(9 + k)] = {"class_type": "LoadImage", "inputs": {"image": r}}
        enc["images.image_%d" % k] = [str(9 + k), 0]
    g["40"] = {"class_type": "TextEncodeQwenImage21", "inputs": enc}
    g["41"] = {"class_type": "KSampler", "inputs": {"model": ["1", 0], "seed": graine, "steps": 25, "cfg": 1.0,
                                                    "sampler_name": "euler", "scheduler": "simple", "denoise": 1.0,
                                                    "positive": ["40", 0], "negative": ["40", 1],
                                                    "latent_image": ["40", 2]}}
    g["42"] = {"class_type": "VAEDecode", "inputs": {"samples": ["41", 0], "vae": ["3", 0]}}
    g["43"] = {"class_type": "SaveImage", "inputs": {"images": ["42", 0], "filename_prefix": "retouche"}}
    return g


def graphe_masque(g: dict, masque: str) -> dict:
    """Le graphe qui ne repeint que le masque (blanc) de <image1> : l'image encodée sous un masque de bruit
    (VAEEncode -> SetLatentNoiseMask) au lieu du latent vide (07/10, château : le personnage peint à sa place du plan
    dans la vue exacte, tout le reste de la vue gardé ; usage courant de Qwen-Image 2.1 pour repeindre)."""
    g["50"] = {"class_type": "LoadImage", "inputs": {"image": masque}}
    g["51"] = {"class_type": "ImageToMask", "inputs": {"image": ["50", 0], "channel": "red"}}
    g["52"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["10", 0], "vae": ["3", 0]}}
    g["53"] = {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["52", 0], "mask": ["51", 0]}}
    g["41"]["inputs"]["latent_image"] = ["53", 0]
    return g


CLASSES_MASQUE = ("ImageToMask", "VAEEncode", "SetLatentNoiseMask")


def recadrage(boite, largeur: int, hauteur: int, part: float = PART_MASQUE, cote: int = RESOLUTION) -> dict:
    """Recadrer puis recoller (« crop and stitch ») autour du masque `boite` (x0, y0, x1, y1) d'une image
    `largeur` × `hauteur` : le cadre où le masque fait `part` de la hauteur (4:3, borné à l'image), et la taille de
    travail où ce cadre fait `cote` px de haut (multiple de 16). Qwen repeint à ~1 Mpx toute l'image : un personnage de
    200 px de haut (10 m dans une vue 1344 × 768) y perdait la tête (château, 08/10), recadré il la garde."""
    x0, y0, x1, y1 = (float(v) for v in boite)
    ch = min(float(hauteur), (y1 - y0) / part)
    cw = min(float(largeur), ch * 4 / 3)
    cx0 = min(max(0.0, (x0 + x1) / 2 - cw / 2), largeur - cw)
    cy0 = min(max(0.0, (y0 + y1) / 2 - ch / 2), hauteur - ch)
    cadre = [int(round(cx0)), int(round(cy0)), int(round(cx0 + cw)), int(round(cy0 + ch))]
    k = cote / (cadre[3] - cadre[1])
    taille = [max(16, int(round((cadre[2] - cadre[0]) * k / 16)) * 16), max(16, int(round(cote / 16)) * 16)]
    return {"cadre": cadre, "taille": taille}


def demande(image: bytes, refs: list, texte: str, graine: int = GRAINE, masque: bytes = None,
            maison: bool = False, recadre: dict = None, toile_seule: bool = False, lora: dict = None,
            buste: bool = False) -> dict:
    """`refs` : les photos des fiches (octets), dans l'ordre que `consigne` a nommé. `masque` (PNG, blanc = à
    repeindre) : seule cette zone de `image` est repeinte. `maison` : la carte de cet ordinateur, poids à plat
    sur /poids. `recadre` (`recadrage`, avec un masque) : seul ce cadre, agrandi, est repeint, puis recollé dans
    l'image sous le masque adouci ; la sortie a la taille de `image`. `toile_seule` : un dessin sans photo, la
    toile seule en <image1> (la plaque vide d'un lieu, 1 bis : banc A du 15/10, refusée ici faute de photo).
    `lora` (LORA_ANGLES) : chargée entre le modèle et l'échantillonneur, empreinte vérifiée sur la carte, maison
    seulement. `buste` : <image1> recadrée en buste sur la carte (recadrer_buste) avant le dessin."""
    if not refs and not toile_seule:
        raise ValueError("Aucune photo de fiche pour la retouche Qwen.")
    if lora and not maison:
        raise ValueError("La LoRA des angles n'est posée que sur la carte d'ici (poids/loras), pas chez Modal.")
    refs = list(refs)[:REFERENCES_MAX]
    noms = ["ref_%02d.png" % k for k in range(len(refs))]
    g, classes = graphe("base.png", noms, texte, graine), list(CLASSES)
    fichiers = {n: base64.b64encode(r).decode() for n, r in zip(noms, refs)}
    if masque is not None:
        g, classes = graphe_masque(g, "masque.png"), classes + list(CLASSES_MASQUE)
        fichiers["masque.png"] = base64.b64encode(masque).decode()
    elif recadre is not None:
        raise ValueError("Un recadrage sans masque ne recolle rien.")
    if lora:
        g["5"] = {"class_type": "LoraLoaderModelOnly",
                  "inputs": {"model": ["1", 0], "lora_name": lora["nom"], "strength_model": lora["force"]}}
        g["41"]["inputs"].update(model=["5", 0], steps=lora["pas"])
        classes.append("LoraLoaderModelOnly")
    return {"base": base64.b64encode(image).decode(), "refs": fichiers, "graphe": g, "classes": classes,
            "comfy": video_h3.DOSSIER_COMFY, "base_poids": "/poids" if maison else DOSSIER_POIDS, "depot": HF,
            "revision": HF_REVISION, "fichiers": list(FICHIERS), "delai_s": DUREE_MAX_S,
            "loras": {lora["nom"]: lora["sha256"]} if lora else {}, "buste": bool(buste),
            **({"recadrage": dict(recadre, adoucir=ADOUCIR_RECOLLAGE)} if recadre else {})}


def construire_script(image: bytes, refs: list, texte: str, graine: int = GRAINE, masque: bytes = None,
                      maison: bool = False, recadre: dict = None, toile_seule: bool = False, lora: dict = None,
                      buste: bool = False) -> str:
    return video_h3._emballer(_SCRIPT, demande(image, refs, texte, graine, masque, maison, recadre, toile_seule,
                                               lora, buste))


def masque_rectangle(largeur: int, hauteur: int, boite) -> bytes:
    """Un masque PNG (RGB) noir avec le rectangle `boite` (x0, y0, x1, y1, pixels) blanc, sans dépendance."""
    x0, y0, x1, y1 = (int(round(v)) for v in boite)
    x0, x1 = max(0, min(largeur, x0)), max(0, min(largeur, x1))
    y0, y1 = max(0, min(hauteur, y0)), max(0, min(hauteur, y1))
    noire = b"\x00" + b"\x00" * (3 * largeur)
    trouee = b"\x00" + b"\x00" * (3 * x0) + b"\xff" * (3 * (x1 - x0)) + b"\x00" * (3 * (largeur - x1))
    brut = b"".join(trouee if y0 <= y < y1 else noire for y in range(hauteur))

    def bloc(genre, donnees):
        return (struct.pack(">I", len(donnees)) + genre + donnees
                + struct.pack(">I", zlib.crc32(genre + donnees) & 0xFFFFFFFF))
    return (b"\x89PNG\r\n\x1a\n" + bloc(b"IHDR", struct.pack(">IIBBBBB", largeur, hauteur, 8, 2, 0, 0, 0))
            + bloc(b"IDAT", zlib.compress(brut, 6)) + bloc(b"IEND", b""))


# --- L'image de départ entière par Qwen (propriétaire, 05/10 : « qwen est meilleur pour le job ») ---
# Jalon 0 bis, clip 6 : même texte, mêmes photos, même plaque du lieu ; ArcFace contre la fiche 0,562
# (Qwen) contre 0,408 (Gemini du routeur). La demande du routeur (video_h3.demande_image) est reprise
# telle quelle : ses « image jointe N » deviennent des <imageN>. <image1> fixe la taille du latent
# (TextEncodeQwenImage21) : la plaque du lieu quand il y en a une, sinon une toile unie au format
# de l'image du Studio.
TOILE = ("<image1> is an empty canvas that only gives the size of the picture: paint a complete new photograph "
         "over the whole of it, nothing of the canvas remains. ")
# Lot 9 (20/10) : la demande est en anglais (« attached image 3 », « attached images 1 to 2 ») ; une demande gardée
# d'avant le lot reste en français (« l'image jointe 3 », « images jointes 1 à 2 »). Les deux se lisent.
_JOINTE = re.compile(r"(?:(?:l'|L')?images? jointes?|[Aa]ttached images?) (\d+)(?:( à | to )(\d+))?")


def _png_uni(largeur: int, hauteur: int, gris: int = 24) -> bytes:
    """Une toile PNG unie, sans dépendance (le gestionnaire n'a pas PIL)."""
    def bloc(genre, donnees):
        return (struct.pack(">I", len(donnees)) + genre + donnees
                + struct.pack(">I", zlib.crc32(genre + donnees) & 0xFFFFFFFF))
    ligne = b"\x00" + bytes([gris]) * (3 * largeur)
    return (b"\x89PNG\r\n\x1a\n" + bloc(b"IHDR", struct.pack(">IIBBBBB", largeur, hauteur, 8, 2, 0, 0, 0))
            + bloc(b"IDAT", zlib.compress(ligne * hauteur, 9)) + bloc(b"IEND", b""))


def depuis_demande_image(demande: dict, lieu=None, taille=None) -> tuple:
    """(image1, références, texte) pour Qwen depuis la demande du routeur. `lieu` : le rang (1…) de la
    plaque du lieu parmi les images jointes, qui passe alors en <image1>. `taille` (« 768x1344 ») : celle de la
    toile, sinon TAILLE_IMAGE_DEMANDEE (20/10 : une vue en pied d'une fiche reste cadrée en hauteur)."""
    jointes = demande.get("image_reference") or []
    photos = [base64.b64decode(str(u).split(",", 1)[1]) for u in ([jointes] if isinstance(jointes, str) else jointes)]
    if lieu and not 1 <= int(lieu) <= len(photos):
        raise ValueError("Plaque du lieu introuvable parmi les images jointes.")
    if lieu:
        base, refs = photos[lieu - 1], photos[:lieu - 1] + photos[lieu:]
        rang = lambda i: 1 if i == lieu else (i + 1 if i < lieu else i)  # noqa: E731
        tete = ""
    else:
        largeur, hauteur = (int(x) for x in str(taille or video_h3.TAILLE_IMAGE_DEMANDEE).split("x"))
        base, refs, rang, tete = _png_uni(largeur, hauteur), photos, (lambda i: i + 1), TOILE
    if len(refs) > REFERENCES_MAX:
        raise ValueError("Trop de photos pour Qwen (%d au plus)." % REFERENCES_MAX)

    def nommer(m):
        debut = "<image%d>" % rang(int(m.group(1)))
        return debut + (m.group(2) + "<image%d>" % rang(int(m.group(3))) if m.group(3) else "")
    return base, refs, tete + _JOINTE.sub(nommer, str(demande.get("prompt") or ""))


def phrase_d_echec(stderr: str) -> str:
    s = stderr or ""
    for mot, phrase in (
            ("POIDS_ABSENTS", "Les poids de Qwen-Image 2.1 n'ont pas pu être posés sur le disque Modal."),
            ("LORA_ALTEREE", "La LoRA des angles est absente de poids/loras ou n'a pas l'empreinte sha256 attendue : "
                             "rien n'est dessiné."),
            ("NOEUD_ABSENT", "Ce ComfyUI n'a pas les nœuds de Qwen-Image 2.1."),
            ("GRAPHE_REFUSE", "ComfyUI a refusé le graphe de la retouche Qwen."),
            ("COMFY_ARRETE", "ComfyUI s'est arrêté pendant la retouche Qwen (mémoire ?)."),
            ("CALCUL_ECHOUE", "La retouche Qwen n'a pas pu être dessinée."),
            ("DELAI", "La retouche Qwen n'était pas finie avant le délai.")):
        if mot in s:
            return phrase
    return ""


# --- Le script envoyé sur la machine louée -----------------------------------------

# Deux outils du script, exécutés aussi ici pour les tests (lot 3, 20/10) : une seule source, recopiée dans _SCRIPT.
_OUTILS = r'''
def verifier_loras(base, loras):
    """Les LoRA de `loras` ({nom: sha256}) absentes de <base>/loras ou d'une autre empreinte ; [] si toutes sont
    justes."""
    import hashlib
    from pathlib import Path
    fausses = []
    for nom, attendue in loras.items():
        h = hashlib.sha256()
        try:
            with open(Path(base) / "loras" / nom, "rb") as f:
                for bloc in iter(lambda: f.read(1 << 20), b""):
                    h.update(bloc)
        except OSError:
            fausses.append(nom)
            continue
        if h.hexdigest() != attendue:
            fausses.append(nom)
    return fausses


def recadrer_buste(chemin):
    """Tête, épaules et haut de la poitrine d'une photo en pied cadrée en hauteur (banc du 20/10) : carré de côté la
    moitié de la largeur, centré, à partir de 3 % de la hauteur, agrandi en 1024 x 1024, écrit à la place."""
    from PIL import Image
    im = Image.open(chemin).convert("RGB")
    largeur, hauteur = im.size
    c, x, y = largeur // 2, largeur // 4, round(hauteur * 0.03)
    im.crop((x, y, x + c, y + c)).resize((1024, 1024), Image.LANCZOS).save(chemin)
'''
exec(_OUTILS)

_SCRIPT = r'''
# Retouche Qwen-Image 2.1 du Free AI Studio : lance ComfyUI (service à part, GPL-3.0) et lui
# envoie un graphe. Rien de ComfyUI n'est importé ici.
import base64, json, os, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path

D = json.loads(base64.b64decode("__DEMANDE_B64__").decode())
OUT = Path(os.environ.get("FREE_AI_OUTPUT_DIR", "/tmp/free_ai_output"))
OUT.mkdir(parents=True, exist_ok=True)
BASE, COMFY = Path(D["base_poids"]), Path(D["comfy"])
t0 = time.time()

# Les poids restent sur le disque Modal : téléchargés une seule fois.
manque = [f for f in D["fichiers"] if not (BASE / f).is_file()]
if manque:
    try:
        from huggingface_hub import hf_hub_download
        for f in manque:
            hf_hub_download(D["depot"], f, revision=D["revision"], local_dir=str(BASE))
        subprocess.run(["sync"], check=False)
    except Exception as exc:
        print("POIDS_ABSENTS " + repr(exc)[:500], file=sys.stderr)
        sys.exit(3)
poids_s = round(time.time() - t0, 1)

Path("/tmp/chemins.yaml").write_text("qwen:\n  base_path: " + str(BASE) + "\n  diffusion_models: "
                                     "diffusion_models\n  text_encoders: text_encoders\n  vae: vae\n  loras: loras\n")
# __OUTILS__
if D.get("loras"):
    fausses = verifier_loras(BASE, D["loras"])
    if fausses:
        print("LORA_ALTEREE " + " ".join(fausses), file=sys.stderr)
        sys.exit(9)
entree = COMFY / "input"
entree.mkdir(exist_ok=True)
(entree / "base.png").write_bytes(base64.b64decode(D["base"]))
if D.get("buste"):
    recadrer_buste(entree / "base.png")
for nom, b64 in D["refs"].items():
    (entree / nom).write_bytes(base64.b64decode(b64))
R = D.get("recadrage")
if R:
    # recadrer puis recoller : seul le cadre autour du masque, agrandi, est repeint
    from PIL import Image
    original = Image.open(entree / "base.png").convert("RGB")
    masque_entier = Image.open(entree / "masque.png").convert("L")
    cadre, taille = tuple(R["cadre"]), tuple(R["taille"])
    original.crop(cadre).resize(taille, Image.LANCZOS).save(entree / "base.png")
    masque_entier.crop(cadre).resize(taille, Image.NEAREST).convert("RGB").save(entree / "masque.png")

journal = open("/tmp/comfy.log", "w")
proc = subprocess.Popen(
    [sys.executable, "main.py", "--listen", "127.0.0.1", "--port", "8188",
     "--extra-model-paths-config", "/tmp/chemins.yaml", "--output-directory", "/tmp/sortie"],
    cwd=str(COMFY), stdout=journal, stderr=subprocess.STDOUT)
URL = "http://127.0.0.1:8188"


def lire(chemin):
    with urllib.request.urlopen(URL + chemin, timeout=30) as r:
        return json.loads(r.read())


def echouer(code, mot, detail=""):
    journal.flush()
    print(mot + " " + str(detail)[:3000], file=sys.stderr)
    print("--- journal ComfyUI ---\n" + Path("/tmp/comfy.log").read_text(errors="replace")[-4000:], file=sys.stderr)
    proc.kill()
    sys.exit(code)


for _ in range(300):
    try:
        lire("/system_stats")
        break
    except Exception:
        if proc.poll() is not None:
            echouer(7, "COMFY_ARRETE", "au démarrage")
        time.sleep(1)
else:
    echouer(7, "COMFY_ARRETE", "pas de réponse en 300 s")
info = lire("/object_info")
absents = [x for x in D["classes"] if x not in info]
if absents:
    echouer(4, "NOEUD_ABSENT", absents)

t = time.time()
corps = json.dumps({"prompt": D["graphe"], "client_id": "free-ai-studio"}).encode()
try:
    with urllib.request.urlopen(urllib.request.Request(URL + "/prompt", data=corps,
                                headers={"Content-Type": "application/json"}), timeout=60) as r:
        rep = json.loads(r.read())
except urllib.error.HTTPError as e:
    echouer(5, "GRAPHE_REFUSE", e.read().decode(errors="replace"))
if rep.get("node_errors") or "prompt_id" not in rep:
    echouer(5, "GRAPHE_REFUSE", json.dumps(rep))
pid, etat, limite = rep["prompt_id"], None, t0 + D["delai_s"] - 30
while time.time() < limite:
    h = lire("/history/" + pid)
    if pid in h:
        etat = h[pid]
        break
    if proc.poll() is not None:
        echouer(7, "COMFY_ARRETE", "pendant le dessin")
    time.sleep(1)
if etat is None:
    echouer(8, "DELAI", "")
if etat.get("status", {}).get("status_str") != "success":
    echouer(6, "CALCUL_ECHOUE", json.dumps(etat.get("status", {}).get("messages", []))[-3000:])
images = etat.get("outputs", {}).get("43", {}).get("images", [])
if not images:
    echouer(6, "CALCUL_ECHOUE", "aucune image rendue")
proc.kill()
png = Path("/tmp/sortie", images[0].get("subfolder", ""), images[0]["filename"]).read_bytes()
if R:
    import io
    from PIL import ImageFilter
    peint = Image.open(io.BytesIO(png)).convert("RGB").resize((cadre[2] - cadre[0], cadre[3] - cadre[1]),
                                                               Image.LANCZOS)
    alpha = masque_entier.crop(cadre).filter(ImageFilter.GaussianBlur(R["adoucir"]))
    original.paste(peint, cadre[:2], alpha)
    tampon = io.BytesIO()
    original.save(tampon, "PNG")
    png = tampon.getvalue()
(OUT / "retouche.png").write_bytes(png)
resume = {"poids_s": poids_s, "dessin_s": round(time.time() - t, 1), "total_s": round(time.time() - t0, 1)}
print("RETOUCHE " + json.dumps(resume), flush=True)
'''
_SCRIPT = _SCRIPT.replace("# __OUTILS__\n", _OUTILS.lstrip("\n") + "\n\n")
