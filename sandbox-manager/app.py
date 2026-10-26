from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Dict, Optional

import httpx
from fastapi import FastAPI, File, Header, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

import agrandir
import budget_modal
import chanson
import chanson_maison
# Le magasin de secrets garde les NOMS en clair et les VALEURS non. Ce qui a
# mordu le 22/09/2026 : un filtre de lecture sur la configuration a emporte les
# jetons Modal. Ce que cela ne ferme PAS est dit en tete du module.
import coffre
# Le carnet Colab ouvert dans le navigateur de la personne, pilote par
# cellules (PLAN.md 17.4). Rien n'y tourne sur cet ordinateur.
import colab_pont
import composite
import controle_h3
import depenses
# Les derniers travaux de /video, /chanson et /dialogue : une page rechargee
# retrouve ce qu'elle suivait (friction du 23/09/2026).
import derniers
import dialogue
# Les montants et les dates s'ecrivent en francais -- virgule decimale, date en
# jour/mois/annee -- des deux cotes : ici en Python, et dans le JavaScript des
# pages via `format_fr.avec_formateurs`.
import file_carte
import film_auto
import format_fr
# Le bouton « 🏠 Studio » pose sur chaque page (voir PAGES_HTML).
import accueil
import garde_exposition
# Les règles numérotées du Studio vidéo et leur contrôle (30/09).
import regles
# Que faire d'un travail qu'un redemarrage a laisse sans personne
# derriere lui. Le raisonnement y est pur : il se teste sans reseau.
import reprise
# La sonde de la carte. Elle ne leve jamais : `vue` dit si une carte a ete
# MESUREE, `motif` dit pourquoi quand elle ne l'a pas ete. C'est ce qui permet
# a /essai de demander au lieu d'affirmer (releve du proprietaire, 20/09/2026).
import gpu_local
# Nettoyage du rendu de /dialogue. Au niveau du module, PAS au moment de
# l'appel : le Dockerfile prend tout le dossier (COPY *.py), donc un module
# absent serait une erreur de livraison, pas un alea d'execution -- et elle doit
# tomber bruyamment au demarrage plutot que degrader en silence un nettoyage
# annonce comme systematique. Bibliotheque standard seulement, rien a installer.
import nettoyage_dialogue
# NotebookLM par notebooklm-py : session Google fermee dans le coffre
# (PLAN.md 17.6). La bibliotheque elle-meme n'est chargee qu'a l'usage.
import mesures
import montage
import notebooklm_pont
import ou_calculer
import poids_video
import provenance
import retouche_qwen
import tour360
import fluide
import tour360_chaine
import video
import video_h3
import visages
import voix_langue

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("sandbox-manager")


class MasquerJeton(logging.Filter):
    """uvicorn ecrit l'adresse entiere de chaque requete, question comprise :
    le jeton du carnet Colab (?access_token=...) s'y lisait en clair, vu dans
    le journal le 25/09/2026. Il est remplace par *** avant l'ecriture."""
    MOTIF = re.compile(r"(access_token=)[^&\s\"]+")

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(self.MOTIF.sub(r"\1***", a) if isinstance(a, str) else a
                                for a in record.args)
        if isinstance(record.msg, str):
            record.msg = self.MOTIF.sub(r"\1***", record.msg)
        return True


for _nom in ("uvicorn.access", "uvicorn.error"):
    logging.getLogger(_nom).addFilter(MasquerJeton())

app = FastAPI(title="Free AI Studio Sandbox Manager", version="2.0.0")
# Les pages HTML de ce service : chacune recoit le bouton « 🏠 Studio ».
# tests/test_accueil.py echoue si une page HTML manque ici.
PAGES_HTML = ("/", "/notebooklm", "/cles", "/essai", "/video", "/video-h3", "/chanson", "/dialogue",
              "/composite")
accueil.brancher(app, PAGES_HTML)

KEY = os.getenv("SANDBOX_MANAGER_KEY", "").strip()
WORKER_KEY = os.getenv("SANDBOX_WORKER_KEY", "").strip()
WORKER_URL = os.getenv("SANDBOX_WORKER_URL", "http://sandbox-worker:8000").rstrip("/")
# Le bac a sable de la MAISON : le meme code, sur la carte graphique. Il
# n'existe que si la surcouche docker-compose.gpu.yml a ete appliquee, donc
# seulement si la machine a une carte. Vide = pas de carte, et le routage part
# chez Modal comme avant ce chantier.
WORKER_GPU_URL = os.getenv("SANDBOX_WORKER_GPU_URL", "").rstrip("/")
# La machine H3 de la carte (comfy-maison/, 01/10/2026), meme surcouche. Vide =
# H3 part chez Modal, seul choix offert.
WORKER_COMFY_URL = os.getenv("SANDBOX_WORKER_COMFY_URL", "").rstrip("/")
# La machine de la chanson (YuE2) de la carte (sandbox-worker-chanson/, 01/10/2026) :
# la roue de YuE2 veut un autre torch que la machine video. Vide = la machine video,
# comme avant (elle dit elle-meme dans son /health qu'elle n'a pas YuE2).
WORKER_CHANSON_URL = os.getenv("SANDBOX_WORKER_CHANSON_URL", "").rstrip("/")


def url_chanson() -> str:
    return WORKER_CHANSON_URL or WORKER_GPU_URL
# /workspace dans le conteneur ; configurable pour charger le service hors
# conteneur (CI : scripts/verifier-imports.py, tests/).
ROOT = Path(os.getenv("SANDBOX_WORKSPACE", "/workspace"))
JOBS = ROOT / "jobs"
ART = ROOT / "artifacts"
# La base de mesures (voir mesures.py) : hors git, sur ce poste, dans le
# dossier config/ du Studio, a cote de celle du routeur (config/mesures/routeur)
# -- un dossier chacun, jamais le meme fichier ecrit par deux services.
MESURES = Path(os.getenv("FREE_AI_CONFIG_DIR", "/config")) / "mesures" / "bac-a-sable"
JOBS.mkdir(parents=True, exist_ok=True)
ART.mkdir(parents=True, exist_ok=True)

# Le worker execute le code utilisateur sous un compte non privilegie (USER sandbox,
# uid 10001 dans sandbox-worker/Dockerfile) et partage ce volume avec le manager, qui
# tourne en root. Sans transfert de propriete, le worker ne peut ni ecrire main.py ni
# creer <job>/output dans un repertoire cree par le manager : POST /run rend 500.
WORKER_UID = int(os.getenv("SANDBOX_WORKER_UID", "10001"))

MAX_UPLOAD = int(os.getenv("SANDBOX_MAX_ARTIFACT_BYTES", str(100 * 1024 * 1024)))
# Un film fait PAR le Studio (montage, 4K) n'est pas un envoi : 02/10, la 4K de « Leila et
# un martien » (102 Mo) a été jetée après 3 h 30 de carte. Propriétaire : « on peut dépasser ».
MAX_FILM = int(os.getenv("SANDBOX_MAX_FILM_BYTES", str(2 * 1024 ** 3)))
MAX_JOB_CODE = int(os.getenv("SANDBOX_MAX_CODE_BYTES", "500000"))
MAX_OUTPUT = int(os.getenv("SANDBOX_MAX_OUTPUT_BYTES", "200000"))
COLAB_API_ENABLED = os.getenv("COLAB_API_ENABLED", "false").lower() == "true"

# --- Kaggle automatique : identifiants personnels, machine personnelle --------
# run_kaggle pousse du code sur Kaggle avec LES identifiants de la personne qui
# les a saisis. Sur son ordinateur, pour elle seule, c'est le but. Des qu'un
# Studio sert d'autres personnes, leurs calculs partiraient sur ce compte-la : le
# Sandbox coupe alors Kaggle automatique et ne laisse que le lien manuel.
# Ces signes sont des indices, pas une preuve : une instance exposee par un moyen
# qui n'en laisse aucun doit etre declaree avec STUDIO_HEBERGE=true.
STUDIO_HEBERGE = os.getenv("STUDIO_HEBERGE", "false").strip().lower() == "true"
MULTI_UTILISATEUR = os.getenv("WEBUI_AUTH", "false").strip().lower() == "true"
HOTES_LOCAUX = {"localhost", "127.0.0.1", "::1"}
KAGGLE_MANUEL = "https://www.kaggle.com/code"


def contexte_partage(request: Optional[Request] = None) -> Optional[str]:
    """La raison de couper Kaggle automatique, ou None sur un Studio personnel.

    19/09/2026 : la premiere branche n'est plus atteignable a l'import. Un
    STUDIO_HEBERGE=true fait desormais REFUSER le demarrage de ce service
    (garde_exposition.py) parce qu'il ecrit ses jetons en clair -- couper Kaggle
    ne suffisait pas. Elle reste ecrite et testee : elle reprendra du service le
    jour ou les cles seront chiffrees et le refus rouvert. Les deux autres
    branches, elles, sont vivantes.
    """
    if STUDIO_HEBERGE:
        return "STUDIO_HEBERGE=true : instance declaree hebergee"
    if MULTI_UTILISATEUR:
        return "WEBUI_AUTH=true : le Studio a plusieurs comptes"
    if request is None:
        return None
    if request.headers.get("x-forwarded-for") or request.headers.get("forwarded"):
        return "requete relayee par un proxy"
    hote = (request.url.hostname or "").strip("[]").lower()
    if hote not in HOTES_LOCAUX:
        return "page ouverte par l'adresse %s, pas par localhost" % hote
    return None


def refus_kaggle(raison: str) -> HTTPException:
    return HTTPException(
        403,
        "Kaggle automatique est coupe ici (%s) : il utiliserait les identifiants Kaggle "
        "personnels du proprietaire de cette machine. Ouvrez Kaggle vous-meme : %s"
        % (raison, KAGGLE_MANUEL),
    )

# --- Magasin de secrets ecrit par la page /cles ------------------------------
# Meme raison que cote routeur de chat : les variables arrivent par le compose au
# moment de la CREATION du conteneur, donc un jeton ajoute dans .env n'agit pas a
# chaud. Ce magasin est relu a chaud, ce qui permet de brancher Modal ou Kaggle
# depuis le navigateur, sans terminal.
CONFIG_DIR = Path(os.getenv("FREE_AI_CONFIG_DIR", "/config"))
KEYS_FILE = CONFIG_DIR / "sandbox-keys.json"
notebooklm_pont.regler(CONFIG_DIR)

# Meme refus que cote routeur, et pour la meme raison : ce magasin-ci tient les
# jetons Modal et les identifiants Kaggle, en clair. Le paragraphe 2.1 du plan ne
# nommait que config/keys.json ; il y en a DEUX, releve le 19/09/2026.
garde_exposition.verifier_ou_refuser(str(KEYS_FILE))
SECRET_NAMES = ("MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET", "KAGGLE_USERNAME", "KAGGLE_KEY")

# Photographie de l'environnement AVANT toute injection du magasin : sert a
# distinguer ce qui vient de .env (que l'interface ne doit pas pouvoir effacer)
# de ce qu'elle a elle-meme pose.
ENV_SECRETS = {name: os.getenv(name, "").strip() for name in SECRET_NAMES}

# Ce que le debutant doit comprendre de chaque backend, et ou aller chercher les
# identifiants. Les liens sont les pages officielles, pas des raccourcis maison.
SANDBOX_HELP = {
    "modal": {
        "titre": "Modal — machine distante",
        "role": "Prete un ordinateur puissant (CPU ou GPU) quand le votre ne suffit pas. Offre gratuite mensuelle, puis payant.",
        "url": "https://modal.com/settings/tokens",
        "repere": "Creez un compte, puis « New token ». Vous obtenez DEUX valeurs : un identifiant (ak-...) et un secret (as-...).",
        "champs": [
            {"nom": "MODAL_TOKEN_ID", "libelle": "Identifiant du jeton (ak-...)"},
            {"nom": "MODAL_TOKEN_SECRET", "libelle": "Secret du jeton (as-...)"},
        ],
    },
    "kaggle": {
        "titre": "Kaggle — GPU gratuit",
        "role": "GPU gratuit par tranches horaires, pour les travaux longs. Aucune facturation possible. "
                "Pilotage automatique reserve a votre machine, avec vos identifiants.",
        "url": "https://www.kaggle.com/settings",
        "repere": "Section « API », bouton « Create New Token » : un fichier kaggle.json se telecharge, contenant username et key.",
        "champs": [
            {"nom": "KAGGLE_USERNAME", "libelle": "Nom d'utilisateur Kaggle"},
            {"nom": "KAGGLE_KEY", "libelle": "Cle d'API (champ « key » du fichier)"},
        ],
    },
}


class JobRequest(BaseModel):
    provider: str = Field(default="auto", pattern="^(auto|modal|local|kaggle|colab)$")
    code: str = Field(min_length=1)
    title: str = "Free AI Studio job"
    gpu: bool = False
    internet: bool = False


class BackendUnavailable(RuntimeError):
    """Infrastructure/configuration failure where a fallback is appropriate."""


def auth(value: Optional[str]):
    if not KEY or value != f"Bearer {KEY}":
        raise HTTPException(401, "Unauthorized")


REFUS_AUTRE_SITE = ("Cette demande ne vient pas d'une page du Studio : refusee. "
                    "Ouvrez la page du Studio et recommencez.")


def exiger_page_du_studio(request) -> None:
    """Un bouton des pages du Sandbox, pas une page d'un autre site (16/09/2026).

    Les routes des cles n'ont pas de mot de passe : elles servent les pages
    ouvertes sur cet ordinateur. Sans cette garde, un site visite pouvait
    effacer les identifiants Modal ou Kaggle. Le navigateur dit d'ou vient la
    demande, et une page ne peut pas mentir sur ces deux en-tetes."""
    venue_de = request.headers.get("sec-fetch-site", "").strip().lower()
    if venue_de and venue_de not in ("same-origin", "none"):
        raise HTTPException(403, REFUS_AUTRE_SITE)
    origine = request.headers.get("origin", "").strip()
    if origine and origine.split("//", 1)[-1] != request.headers.get("host", ""):
        raise HTTPException(403, REFUS_AUTRE_SITE)


def exiger_json(request) -> None:
    """JSON exige : un autre site ne peut pas en envoyer sans une verification
    prealable du navigateur, que le Sandbox n'accepte pas."""
    if not request.headers.get("content-type", "").startswith("application/json"):
        raise HTTPException(415, "JSON attendu")


def clean_name(name: str) -> str:
    name = Path(name).name
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name)[:180] or "artifact.bin"


def meta_path(jid: str) -> Path:
    return JOBS / jid / "job.json"


def read_job(jid: str) -> dict:
    p = meta_path(jid)
    if not p.exists():
        raise HTTPException(404, "Unknown job")
    return json.loads(p.read_text(encoding="utf-8"))


# Travaux effaces depuis la page alors qu'un fil les suivait encore. Sans
# cette liste, le fil reecrirait sa fiche a la fin -- write_job recree le
# dossier -- et le travail efface reviendrait dans << Vos travaux >>. En
# memoire seulement : les fils meurent avec le processus.
SUPPRIMES: set = set()

# La fiche d'un travail qui attend la carte et l'arrêt du client l'écrivent tous deux en
# « lire, changer, réécrire » (02/10) : ce verrou empêche l'un de recouvrir l'autre.
FICHE_ARRET_VERROU = threading.RLock()
ECRITURE_FICHE_VERROU = threading.Lock()   # un remplacement de fiche à la fois (write_job)


def write_job(jid: str, data: dict):
    if jid in SUPPRIMES:
        return
    d = JOBS / jid
    created = not d.exists()
    d.mkdir(parents=True, exist_ok=True)
    if created:
        # Le groupe reste inchange (-1) : le proprietaire suffit, et cela evite de
        # coder en dur le gid que useradd attribue dans l'image du worker.
        try:
            os.chown(d, WORKER_UID, -1)
        except OSError as exc:
            log.warning("chown %s -> uid %s impossible : %s", d, WORKER_UID, exc)
    # Un fichier temporaire par écriture (02/10) : deux fils qui écrivaient la même fiche
    # partageaient « job.json.tmp », et sous Windows le second replace() échouait
    # (PermissionError) ou publiait le texte de l'autre.
    tmp = d / ("job.json.%d.%d.tmp" % (os.getpid(), threading.get_ident()))
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    # Sous Windows (la suite de tests), remplacer un fichier qu'un autre fil remplace ou lit
    # à cet instant est refusé (PermissionError) ; sous Linux, jamais. Courte relance.
    with ECRITURE_FICHE_VERROU:
        for essai in range(50):
            try:
                tmp.replace(meta_path(jid))
                break
            except PermissionError:
                if essai == 49:
                    raise
                time.sleep(0.01)


def truncate(value: str) -> str:
    raw = value.encode("utf-8", errors="replace")
    if len(raw) <= MAX_OUTPUT:
        return value
    return raw[:MAX_OUTPUT].decode("utf-8", errors="replace") + "\n[output truncated]"


def add_artifact(jid: str, path: Path, source: str, limite: int = 0) -> dict:
    if jid in SUPPRIMES:
        return {"name": path.name, "job_id": jid, "source": source,
                "skipped": True, "reason": "job_deleted"}
    if path.is_symlink() or not path.is_file():
        raise ValueError("Artifact must be a regular file")
    size = path.stat().st_size
    if size > (limite or MAX_UPLOAD):
        return {
            "name": path.name,
            "size": size,
            "job_id": jid,
            "source": source,
            "skipped": True,
            "reason": "artifact_too_large",
        }
    aid = uuid.uuid4().hex
    dest = ART / f"{aid}--{clean_name(path.name)}"
    shutil.copy2(path, dest)
    info = {
        "id": aid,
        "name": path.name,
        "size": dest.stat().st_size,
        "job_id": jid,
        "source": source,
        "created_at": time.time(),
        "path": dest.name,
    }
    (ART / f"{aid}.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    return info


def _magasin_brut() -> Dict[str, str]:
    """Le fichier tel qu'il est : valeurs FERMEES depuis le 22/09/2026."""
    try:
        data = json.loads(KEYS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.warning("magasin de secrets illisible (%s) : %s", KEYS_FILE, exc)
        return {}
    return {k: v for k, v in data.items() if isinstance(v, str)}


def _ecrire_le_magasin(data: Dict[str, str]) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    blob = json.dumps(data, indent=2)
    tmp = CONFIG_DIR / "sandbox-keys.json.tmp"
    try:
        tmp.write_text(blob, encoding="utf-8")
        tmp.replace(KEYS_FILE)
    except OSError:
        KEYS_FILE.write_text(blob, encoding="utf-8")
    try:
        KEYS_FILE.chmod(0o600)
    except OSError:
        pass


def stored_keys() -> Dict[str, str]:
    """Les secrets EN CLAIR, pour le code qui en a besoin -- le SDK Modal et la
    CLI Kaggle lisent l'environnement, il faut bien leur donner la valeur.

    Le FICHIER, lui, ne les porte plus en clair : `coffre.py`. Une valeur que la
    cle presente n'ouvre pas est ecartee et dite, jamais devinee."""
    return coffre.ouvrir_le_magasin(_magasin_brut())


def store_key(name: str, value: str) -> None:
    """Ecrit un secret, FERME. Sans cle de coffre, `coffre.chiffrer` leve et rien
    n'est ecrit : retomber en clair << juste cette fois >> serait le defaut du
    22/09 refait en silence."""
    data = _magasin_brut()
    if value:
        data[name] = coffre.chiffrer(value)
    else:
        data.pop(name, None)
    _ecrire_le_magasin(data)
    apply_stored_secrets()


def migrer_le_magasin() -> bool:
    """Ferme en place un magasin d'avant le coffre. Rend True s'il a bouge.

    Tout se construit en memoire AVANT la moindre ecriture : si le chiffrement
    echoue, le fichier d'origine n'est pas touche. Sans cle, on laisse en clair
    et on le DIT -- effacer les cles de quelqu'un pour les proteger serait une
    reparation qui coute plus que le defaut."""
    brut = _magasin_brut()
    if not coffre.doit_migrer(brut):
        return False
    try:
        ferme = coffre.fermer_ce_qui_est_en_clair(brut)
    except coffre.CoffreSansCle as exc:
        log.warning("magasin laisse EN CLAIR, faute de cle de coffre : %s", exc)
        return False
    _ecrire_le_magasin(ferme)
    log.info("magasin de secrets ferme (%d valeur(s))", len(ferme))
    return True


def apply_stored_secrets() -> None:
    """Recopie les secrets du magasin dans l'environnement du processus, sans
    jamais ecraser une variable deja posee par .env.

    Le SDK Modal et la CLI Kaggle lisent leurs identifiants dans l'environnement.
    Passer par lui evite de reecrire chacun de leurs points d'appel, et garde
    une regle de priorite unique : .env d'abord, magasin ensuite."""
    for name, value in stored_keys().items():
        if value and not os.getenv(name, "").strip():
            os.environ[name] = value


def forget_secrets(names) -> None:
    """Retire les secrets du magasin ET de l'environnement du processus.

    Sans le second geste, le backend resterait actif jusqu'au prochain
    redemarrage du conteneur : apply_stored_secrets() a deja recopie la valeur
    dans os.environ. Une valeur venue de .env est restauree telle quelle : elle
    n'appartient pas a l'interface, qui ne doit pas pouvoir l'effacer."""
    for name in names:
        store_key(name, "")
        depuis_env = ENV_SECRETS.get(name, "")
        if depuis_env:
            os.environ[name] = depuis_env
        else:
            os.environ.pop(name, None)


def mask(value: str) -> str:
    """Ne rend jamais le secret : juste de quoi le reconnaitre."""
    return ("*" * 6 + value[-4:]) if len(value) >= 8 else "*" * 8


def poses_a_la_main_dans_le_env(*noms: str) -> bool:
    """Ces identifiants viennent-ils du .env, et de lui seul ? (22/09/2026)

    ENV_SECRETS est la photographie prise AVANT toute injection du magasin :
    c'est le seul endroit qui distingue << ecrit a la main dans .env >> de
    << pose par l'interface >>. Sans ce bras, les deux interrupteurs ci-dessous
    ne reconnaissaient qu'un jeton passe par l'interface. Un jeton ecrit dans
    .env, avec MODAL_ENABLED=false comme le depot le livre, donnait un Studio
    qui repond << non configure >> avec des identifiants valides sous la main --
    et vider le magasin de jetons REVOQUES eteignait le backend que .env tenait.
    """
    return all(ENV_SECRETS.get(nom, "").strip() for nom in noms)


def modal_enabled() -> bool:
    if os.getenv("MODAL_ENABLED", "false").strip().lower() == "true":
        return True
    # MODAL_ENABLED=false protege une installation fraiche d'un usage cloud
    # accidentel. Coller un jeton dans l'interface est tout sauf accidentel :
    # cet acte vaut activation, et le bouton << Oublier >> la revoque.
    # L'ecrire a la main dans .env ne l'est pas davantage : meme motif, meme
    # conclusion.
    if poses_a_la_main_dans_le_env("MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET"):
        return True
    keys = stored_keys()
    return bool(keys.get("MODAL_TOKEN_ID") and keys.get("MODAL_TOKEN_SECRET"))


def kaggle_enabled() -> bool:
    if os.getenv("KAGGLE_ENABLED", "false").strip().lower() == "true":
        return True
    if poses_a_la_main_dans_le_env("KAGGLE_USERNAME", "KAGGLE_KEY"):
        return True
    keys = stored_keys()
    return bool(keys.get("KAGGLE_USERNAME") and keys.get("KAGGLE_KEY"))


def modal_configured() -> bool:
    return modal_enabled() and bool(os.getenv("MODAL_TOKEN_ID", "").strip()) and bool(
        os.getenv("MODAL_TOKEN_SECRET", "").strip()
    )


def kaggle_configured() -> bool:
    return kaggle_enabled() and bool(os.getenv("KAGGLE_USERNAME", "").strip()) and bool(
        os.getenv("KAGGLE_API_TOKEN", "").strip() or os.getenv("KAGGLE_KEY", "").strip()
    )


# L'ordre du mode << auto >>. Ordre du proprietaire, 23/09/2026 : << local
# first before modal if ressources available >>. Le bac a sable local tourne sur
# processeur, sans Internet : il a la ressource d'un job qui ne demande ni carte
# ni reseau, et celui-la part donc ici d'abord, gratuitement. Un job qui demande
# une carte SANS Internet part sur la carte d'ici quand elle est libre
# (`ou_lancer_essai`, la meme sonde que le mode << local >>) : le bac a sable GPU
# ne lit plus le cache des modeles qu'en LECTURE SEULE (docker-compose.gpu.yml,
# decision du proprietaire du 23/09, option a). Un job qui demande Internet garde
# Modal en tete : aucun bac a sable d'ici n'a de reseau.
ORDRE_AUTO = ["modal", "local", "kaggle", "colab"]
ORDRE_AUTO_LOCAL_D_ABORD = ["local", "modal", "kaggle", "colab"]
ORDRE_AUTO_CARTE_D_ICI = ["maison", "modal", "local", "kaggle", "colab"]


def ordre_auto(gpu: bool, internet: bool) -> list[str]:
    if internet:
        return list(ORDRE_AUTO)
    return list(ORDRE_AUTO_CARTE_D_ICI if gpu else ORDRE_AUTO_LOCAL_D_ABORD)


def backend_automatique() -> str:
    """Ou part un job << auto >> ordinaire (ni carte, ni Internet) : ici. Kaggle
    n'est jamais la destination ordinaire, meme configure : il ne recoit que
    des jobs GPU, et apres Modal et le worker local."""
    return "local"


def backend_carte_ou_internet() -> str:
    """Ou part d'abord un job << auto >> qui demande Internet -- ou une carte,
    quand celle d'ici est occupee ou absente."""
    return "modal" if modal_configured() else "local"


# Au demarrage, DANS CET ORDRE : fermer d'abord ce qui traine en clair, puis
# rendre actif ce qui a ete saisi lors d'une session precedente. L'inverse
# laisserait une fenetre ou le magasin est encore lisible par un filtre.
migrer_le_magasin()
apply_stored_secrets()

# Puis, DANS UN FIL, le compteur Modal va chercher le vrai chiffre une fois.
# Sans cela il garde l'estimation locale jusqu'a la premiere depense, et le
# premier refus d'apres redemarrage se decide sur un nombre trop petit -- mesure
# le 20/09/2026 : `lire()` rendait encore 1,3878 $ alors que Modal en comptait
# 3,7971. Dans un fil parce que le releve dure environ 0,85 s quand Modal repond
# et jusqu'au delai d'attente quand il ne repond pas : le demarrage n'attend
# jamais un service distant. apply_stored_secrets() a deja pose le jeton, et si
# rien ne repond amorcer() rend None sans rien ecrire.
# Coupee sous test, comme la reprise : la suite charge ce module des dizaines de
# fois, et un fil parti a un chargement lancait le VRAI `modal billing` pendant
# le test suivant, puis ecrivait sa reponse dans le cache des depenses que ce
# test venait de vider (23/09/2026, test_sans_jeton_rien_n_est_lance).
if os.getenv("SANDBOX_AMORCE_BUDGET", "true").strip().lower() not in ("0", "false", "non"):
    threading.Thread(target=budget_modal.amorcer, name="amorce-budget",
                     daemon=True).start()


# Une vidéo faite par la machine d'ici est un film : elle a la réserve des films (MAX_FILM).
# 03/10, film « Le phare » : la 4K de 15,5 s (106 Mo, FlashVSR réussi en 529 s) mise de côté à
# 100 Mo, et la finalisation disait « l'agrandissement a échoué ».
VIDEOS = (".mp4", ".mkv", ".webm", ".mov")


def collect_local_artifacts(jid: str, source: str) -> list[dict]:
    out = JOBS / jid / "output"
    arts: list[dict] = []
    if out.exists():
        for p in out.rglob("*"):
            if p.is_file() and not p.is_symlink():
                arts.append(add_artifact(jid, p, source,
                                         limite=MAX_FILM if p.suffix.lower() in VIDEOS else 0))
    return arts


def local_execute(jid: str, code: str) -> dict:
    try:
        with httpx.Client(timeout=int(os.getenv("SANDBOX_TIMEOUT_SECONDS", "120")) + 30) as c:
            r = c.post(
                WORKER_URL + "/run",
                headers={"Authorization": f"Bearer {WORKER_KEY}"},
                json={"job_id": jid, "code": code},
            )
            r.raise_for_status()
            data = r.json()
    except Exception as exc:
        raise BackendUnavailable(f"Local worker unavailable: {type(exc).__name__}: {exc}") from exc
    data["artifacts"] = collect_local_artifacts(jid, "local")
    return data


def maison_execute(jid: str, code: str, secondes: int | None = None, url: str | None = None) -> dict:
    """Le meme appel que local_execute, vers le bac a sable qui a la carte.

    Deux differences, toutes les deux mesurees le 19/09/2026 :
      - l'attente. Un clip de 3 s a demande 412 s de calcul plus 24 s de
        chargement du modele ; le PREMIER clip ajoute le telechargement des
        34 Go. D'ou VIDEO_TIMEOUT_SECONDS (2400 s par defaut) et non les 120 s
        du bac a sable sur processeur ;
      - la source ecrite dans la fiche du fichier : << maison >>, pour que la
        page sache dire d'ou vient le clip.
    """
    url = url or WORKER_GPU_URL
    if not url:
        raise BackendUnavailable("Aucun bac a sable GPU : la surcouche docker-compose.gpu.yml n'est pas appliquee.")
    # `secondes` RACCOURCIT, jamais ne rallonge : le bac a sable plafonne de
    # son cote, et la video garde ses 2 400 s en ne demandant rien.
    plafond = int(os.getenv("VIDEO_TIMEOUT_SECONDS", "2400"))
    demande = plafond if secondes is None else max(1, min(plafond, int(secondes)))
    attente = demande + 60
    try:
        with httpx.Client(timeout=attente) as c:
            r = c.post(
                url + "/run",
                headers={"Authorization": f"Bearer {WORKER_KEY}"},
                json={"job_id": jid, "code": code, "secondes": demande},
            )
            r.raise_for_status()
            data = r.json()
    except Exception as exc:
        raise BackendUnavailable(f"Maison worker unavailable: {type(exc).__name__}: {exc}") from exc
    data["artifacts"] = collect_local_artifacts(jid, "maison")
    return data


# Cartes essayees l'une apres l'autre quand Modal n'en attribue pas (meme memoire ou plus).
CARTES_DE_REPLI = {"L4": ("A10G", "L40S"), "A10G": ("L4", "L40S"), "L40S": ("A100-80GB", "H100"),
                   "A100-40GB": ("A100-80GB", "H100"), "A100-80GB": ("H100",), "H100": ("A100-80GB",)}
ATTENTE_CARTE_S = int(os.getenv("MODAL_ATTENTE_CARTE_SECONDS", "240"))


def carte_attribuee(sb, delai_s: float) -> bool:
    """Vrai quand la sandbox a demarre (une commande y repond) avant `delai_s` secondes. Une commande envoyee a une
    sandbox en attente de carte attend avec elle : on la lance dans un fil et on ne l'attend qu'un temps."""
    import threading
    fait = threading.Event()

    def sonde():
        try:
            sb.exec("true", timeout=30).wait()
            fait.set()
        except Exception:
            log.exception("Modal : sonde de demarrage")
    threading.Thread(target=sonde, daemon=True).start()
    return fait.wait(delai_s)


def modal_execute(
    jid: str,
    code: str,
    gpu: bool,
    internet: bool,
    *,
    gpu_type: Optional[str] = None,
    timeout_s: Optional[int] = None,
    memory_mb: Optional[int] = None,
    paquets: Optional[tuple] = None,
    apt: Optional[tuple] = None,
    commandes: Optional[tuple] = None,
    volume: Optional[str] = None,
    point_de_montage: str = "/modeles",
    usage: Optional[str] = "autonome",
    coeurs: Optional[float] = None,
) -> dict:
    """Execute du code sur une machine Modal.

    Les arguments nommes ne servent qu'aux travaux lourds (la video). Sans eux,
    le comportement est exactement celui d'avant. Ils permettent de demander une
    carte plus grosse, un delai plus long, une image ou les bibliotheques sont
    deja installees, des commandes de construction pour les depots que pip
    n'installe pas correctement, et un disque persistant ou garder les modeles
    telecharges d'un clip a l'autre.

    `usage` dit QUI paie, et son defaut est deliberement le bac a sable.
    Jusqu'au 19/09/2026, cette fonction etait le QUATRIEME depensier Modal du
    Studio, et le seul que personne ne comptait : run_auto() met << modal >>
    en tete de son ordre de repli, donc tout code envoye au bac a sable
    partait sur une carte louee a cote des trois compteurs. La video, la
    chanson et le dialogue, eux, comptent DEJA avant et apres leur appel --
    ils passent donc usage=None pour ne pas etre comptes deux fois.

    Le defaut va dans le sens du refus : un appelant qui oublie ce parametre
    est compte, il n'echappe pas au plafond. C'est l'inverse qui avait cours.

    CE QUE CE CHOIX SIMPLIFIE, et qu'il faut savoir : la meme route sert a un
    agent et a une personne qui envoie du code depuis la page. Le service ne
    sait pas les distinguer, donc les deux sont comptes sur << autonome >> et
    peuvent entamer la part reservee. C'est un defaut connu et ecrit, la ou
    l'etat d'avant etait de ne rien compter du tout.
    """
    if not modal_configured():
        raise BackendUnavailable("Modal is not configured")
    try:
        import modal
    except Exception as exc:
        raise BackendUnavailable(f"Modal SDK unavailable: {exc}") from exc

    timeout = timeout_s or max(1, int(os.getenv("MODAL_JOB_TIMEOUT_SECONDS", os.getenv("SANDBOX_TIMEOUT_SECONDS", "120"))))
    cleanup_grace = max(15, int(os.getenv("MODAL_CLEANUP_GRACE_SECONDS", "60")))
    sandbox_lifetime = timeout + cleanup_grace
    # Le delai d'inactivite est un filet contre une machine oubliee si CE service
    # meurt en cours de route. Il ne doit jamais etre plus court que le travail
    # lui-meme : la documentation de Modal ne dit pas si un calcul de vingt
    # minutes, qui n'echange rien pendant ce temps, compte comme inactif. Dans le
    # doute, on ne parie pas la reussite du clip dessus -- le vrai plafond reste
    # la duree absolue ci-dessus, qui, elle, est sans ambiguite.
    idle_timeout = max(1, int(os.getenv("MODAL_IDLE_TIMEOUT_SECONDS", "60")))
    if idle_timeout < sandbox_lifetime and timeout_s:
        idle_timeout = sandbox_lifetime
    # `coeurs` : la video H3 charge 52 Go de poids, essayee avec 4 coeurs
    # le 27/09/2026 ; les autres travaux gardent le reglage general.
    cpu = float(coeurs) if coeurs else float(os.getenv("MODAL_CPU", "1.0"))
    memory = memory_mb or int(os.getenv("MODAL_MEMORY_MB", "2048"))
    gpu_name = (gpu_type or os.getenv("MODAL_GPU_DEFAULT", "T4")).strip() if gpu else None
    app_name = os.getenv("MODAL_APP_NAME", "free-ai-studio-sandbox").strip() or "free-ai-studio-sandbox"

    # REFUSER AVANT DE LOUER. Le pire cas, c'est la machine qui va jusqu'au
    # bout de son delai sans rien rendre : c'est le seul chiffre honnete ici,
    # et il se calcule sur la carte et la memoire reellement demandees. Un
    # travail sans carte ne paie que le processeur et la memoire, ce que
    # budget_modal.prix_seconde() sait faire -- le compter au prix d'un H100
    # refuserait les travaux les moins chers du service.
    # Réservé jusqu'à l'encaissement (30/09) : un travail en cours compte dans le
    # refus des suivants. Sans `usage`, l'appelant encaisse lui-même avec cle=jid.
    try:
        budget_modal.reserver(jid, usage or "video", gpu_name, sandbox_lifetime, memory, coeurs=cpu,
                              quoi="Ce travail sur Modal")
    except budget_modal.BudgetDepasse as exc:
        if usage:
            raise
        # Ces appelants n'attendent que BackendUnavailable : sans cela, le fil
        # mourrait et le travail resterait « en cours » pour toujours.
        raise BackendUnavailable(str(exc)) from exc
    sb = None
    loue_depuis = None
    local_out = JOBS / jid / "modal-output"
    local_out.mkdir(parents=True, exist_ok=True)

    try:
        modal_app = modal.App.lookup(app_name, create_if_missing=True)
        image = modal.Image.debian_slim(python_version="3.12")
        if apt:
            image = image.apt_install(*apt)
        if paquets:
            # Modal garde l'image construite en cache : PyTorch n'est telecharge
            # qu'une fois, pas a chaque clip. La construction est facturee en
            # temps processeur, pas en temps de carte graphique.
            image = image.pip_install(*paquets)
        if commandes:
            # Pourquoi des commandes et pas seulement des paquets : certains
            # depots ne s'installent PAS correctement par pip, et le cas qui a
            # impose ce parametre est instructif. FireRedTTS-2 a un setup.py
            # reduit a find_packages(), et son sous-dossier fireredtts2/utils/
            # n'a PAS de __init__.py. find_packages() ne le voit donc pas, et
            # << pip install git+... >> livre un paquet AMPUTE : le travail meurt
            # sur ModuleNotFoundError: No module named 'fireredtts2.utils'.
            # Leurs auteurs ne peuvent pas voir ce trou : leur procedure est
            # << pip install -e . >> depuis un clone, et un editable met
            # l'arborescence entiere sur le sys.path, __init__.py ou pas.
            # Reproduire une procedure d'installation demande d'executer des
            # commandes ; l'approcher avec une liste de paquets est un pari.
            # Ces commandes tournent APRES pip_install, et l'ordre compte :
            # une version epinglee ci-dessus satisfait un requirements.txt sans
            # version, donc elle survit. L'inverse la remonterait en silence.
            image = image.run_commands(*commandes)
        volumes = {}
        if volume:
            volumes[point_de_montage] = modal.Volume.from_name(volume, create_if_missing=True)
        # A partir d'ici une machine est louee : le compteur encaissera le
        # temps passe, meme si la suite echoue.
        loue_depuis = time.time()
        # Une sandbox sans carte libre reste en attente sans fin, et son delai ne court
        # qu'une fois demarree (08/10 : sandbox L40S de Qwen en attente plus de 20 min,
        # aucun conteneur, la premiere du meme tour servie en 79 s). Modal ne prend pas
        # de liste de cartes pour une sandbox : on attend la carte un temps borne, puis
        # on passe a la suivante de CARTES_DE_REPLI, puis on renonce.
        cartes = [gpu_name] + list(CARTES_DE_REPLI.get(gpu_name or "", ())) if gpu_name else [None]
        for rang, carte in enumerate(cartes):
            if rang:
                budget_modal.liberer(jid)
                try:
                    budget_modal.reserver(jid, usage or "video", carte, sandbox_lifetime, memory, coeurs=cpu,
                                          quoi="Ce travail sur Modal")
                except budget_modal.BudgetDepasse as exc:
                    raise BackendUnavailable(str(exc)) from exc
                gpu_name = carte
                log.warning("Modal : pas de carte %s en %d s pour %s, essai sur %s",
                            cartes[rang - 1], ATTENTE_CARTE_S, jid, carte)
            sb = modal.Sandbox.create(
                "sleep",
                str(sandbox_lifetime),
                app=modal_app,
                image=image,
                timeout=sandbox_lifetime,
                idle_timeout=idle_timeout,
                cpu=cpu,
                memory=memory,
                gpu=carte,
                block_network=not internet,
                volumes=volumes,
                tags={"free-ai-studio-job": jid},
            )
            if carte is None or carte_attribuee(sb, ATTENTE_CARTE_S):
                break
            try:
                sb.terminate(wait=False)
            except Exception:
                pass
            sb = None
        if sb is None:
            loue_depuis = None          # aucune machine n'a demarre : la reserve est rendue
            raise BackendUnavailable("Modal n'a attribué aucune carte (%s) en %d s chacune."
                                     % (", ".join(cartes), ATTENTE_CARTE_S))
        sb.filesystem.make_directory("/tmp/free_ai_output")
        sb.filesystem.write_text(code, "/tmp/free_ai_job.py")
        proc = sb.exec(
            "python",
            "/tmp/free_ai_job.py",
            timeout=timeout,
            env={"FREE_AI_OUTPUT_DIR": "/tmp/free_ai_output"},
        )
        exit_code = proc.wait()
        stdout = truncate(proc.stdout.read() or "")
        stderr = truncate(proc.stderr.read() or "")

        # Ask Python in the remote sandbox to enumerate output paths safely as JSON.
        manifest_proc = sb.exec(
            "python",
            "-c",
            "import json,os; r='/tmp/free_ai_output'; print(json.dumps([os.path.join(dp,f) for dp,_,fs in os.walk(r) for f in fs]))",
            timeout=30,
        )
        manifest_code = manifest_proc.wait()
        paths = []
        if manifest_code == 0:
            try:
                paths = json.loads(manifest_proc.stdout.read() or "[]")
            except Exception:
                paths = []
        arts: list[dict] = []
        for idx, remote_path in enumerate(paths[:1000]):
            try:
                rel = str(remote_path).removeprefix("/tmp/free_ai_output/")
                safe = clean_name(rel.replace("/", "__"))
                target = local_out / f"{idx:04d}-{safe}"
                sb.filesystem.copy_to_local(str(remote_path), target)
                arts.append(add_artifact(jid, target, "modal"))
            except Exception as exc:
                arts.append({"name": str(remote_path), "source": "modal", "skipped": True, "reason": str(exc)[:300]})

        return {
            "exit_code": int(exit_code),
            "timed_out": False,
            "stdout": stdout,
            "stderr": stderr,
            "artifacts": arts,
            "remote_ref": getattr(sb, "object_id", None),
            "gpu": gpu_name,
        }
    except Exception as exc:
        # A process exit is returned above; exceptions here are treated as infrastructure failures.
        raise BackendUnavailable(f"Modal unavailable: {type(exc).__name__}: {str(exc)[:800]}") from exc
    finally:
        if loue_depuis is None:
            budget_modal.liberer(jid)   # rien n'a été loué
        if usage and loue_depuis is not None:
            # Meme si le travail a echoue : la carte a ete louee pendant ce
            # temps-la. Ne compter que les reussites donnerait un compteur
            # menteur -- c'est deja la regle des trois autres usages.
            try:
                budget_modal.consommer(usage, gpu_name,
                                       time.time() - loue_depuis, memory, coeurs=cpu, cle=jid)
            except Exception:
                # Un compteur qui ne sait pas s'ecrire ne doit pas faire perdre
                # le resultat d'un calcul qui, lui, a abouti.
                log.exception("budget Modal : encaissement impossible")
        if sb is not None:
            # Release cloud resources (including any GPU reservation) as soon as
            # stdout/stderr and artifacts have been collected. wait=True makes
            # cleanup deterministic before this function returns. Modal's
            # idle_timeout and absolute timeout remain server-side safety nets.
            try:
                sb.terminate(wait=True)
            except Exception:
                try:
                    sb.terminate(wait=False)
                except Exception:
                    pass


def finish_execution(jid: str, effective_provider: str, data: dict, attempts: list[dict] | None = None):
    job = read_job(jid)
    exit_code = int(data.get("exit_code", 1))
    # Un calcul tue par le bouton d'arret finit en erreur : c'est la preuve de
    # l'arret, pas un echec (meme lecon que terminer_en_echec, 17/09).
    arrete = bool(job.get("arret_demande")) and exit_code != 0
    job.update(
        {
            "provider_effective": effective_provider,
            "status": "cancelled" if arrete else "succeeded" if exit_code == 0 else "failed",
            "finished_at": time.time(),
            "exit_code": exit_code,
            "timed_out": bool(data.get("timed_out", False)),
            "stdout": data.get("stdout", ""),
            "stderr": data.get("stderr", ""),
            "artifacts": data.get("artifacts", []),
        }
    )
    if data.get("remote_ref"):
        job["remote_ref"] = data["remote_ref"]
    if data.get("gpu"):
        job["remote_gpu"] = data["gpu"]
    if attempts is not None:
        job["fallback_attempts"] = attempts
    write_job(jid, job)


def terminer_en_echec(jid: str, message: str) -> None:
    """Ecrit la fin d'un travail qui s'est mal passe -- SANS ecraser un arret voulu.

    Le 17/09/2026, le tout premier essai du bouton d'arret a affiche ceci, en
    rouge, sous le mot << Echec >> :

        Modal unavailable: NotFoundError: Modal Sandbox with container ID
        ta-... not found. This means this Sandbox has already shut down.

    C'etait pourtant la preuve que l'arret avait REUSSI : la machine n'existait
    plus parce qu'on venait de la terminer. Le fil de travail, qui ne savait
    rien de l'arret, ecrasait une seconde plus tard le << cancelled >> pose par
    la route -- et avec lui le compte-rendu (combien de machines arretees).
    Resultat : impossible pour l'utilisateur de distinguer son propre arret d'un
    plantage du service, et impossible pour moi de dire ce que le bouton avait
    fait. Un bouton dont on ne peut pas verifier l'effet ne vaut guere mieux
    qu'un bouton qui ment.

    Fonction PARTAGEE par tous les chemins d'execution. Il en existait cinq
    copies de trois lignes, une par fournisseur : corriger la seule qui avait
    mordu aurait laisse le piege arme sur les quatre autres.

    Le message d'echec est passe tel quel par l'appelant, et non reconstruit
    ici : chaque chemin formate deja le sien, et une panne ordinaire doit
    continuer de s'afficher mot pour mot comme avant ce correctif.
    """
    job = read_job(jid)
    if job.get("arret_demande"):
        job.update({
            "status": "cancelled",
            "finished_at": time.time(),
            # L'erreur brute est conservee, mais dans un champ technique : elle
            # explique le COMMENT, elle ne doit pas etre le message montre.
            "erreur_technique": message[:1000],
            "error": "Arrêté à votre demande.",
        })
    else:
        job.update({"status": "failed", "finished_at": time.time(), "error": message[:1000]})
    write_job(jid, job)


# Ce que /essai s'autorise a attendre quand le code part sur la carte. Le bac
# a sable GPU est regle a 2 400 s pour la video -- un clip de 3 s a demande
# 412 s de calcul le 19/09 -- mais ici c'est quelqu'un devant une page, et un
# code qui ne s'arrete pas tiendrait la carte quarante minutes. 600 s : de quoi
# charger un modele (25 s mesurees pour celui de la video) et calculer, pas de
# quoi immobiliser la carte de quelqu'un d'autre.
ESSAI_MAISON_S = int(os.getenv("ESSAI_MAISON_TIMEOUT_SECONDS", "600"))


# Les deux bacs a sable n'ont PAS les memes bibliotheques, et c'est voulu : celui
# du processeur est un `python:3.12-slim` (fastapi, uvicorn, pydantic), celui de
# la carte part d'une image `pytorch/pytorch:2.6.0-cuda12.4` de plusieurs Go.
# Sans cette phrase, un repli correct -- carte prise, voisin jamais interrompu --
# rendait `ModuleNotFoundError: No module named 'torch'`, une trace que personne
# ne relie au repli. Mesure du 21/09 sur les conteneurs en marche.
# Un test tient les DEUX bouts : cette phrase et les deux images. Le jour ou
# quelqu'un ajoute torch au bac a sable du processeur, il tombe, au lieu de
# laisser la page mentir.
SANS_TORCH = (" Attention : torch et CUDA n'y sont pas installes, "
              "un code qui les importe s'arretera la.")


def ou_lancer_essai() -> tuple[str, str]:
    """Carte ou processeur, decide a la seconde. Rend (ou, phrase a montrer).

    REG-1, tranche par le proprietaire le 21/09/2026 : on lance sur la carte si
    elle est LIBRE. La place qu'un code jamais vu prendra n'est pas connue et ne
    peut pas l'etre ; on ne la devine donc pas, on mesure l'occupation a
    l'instant. S'il deborde quand meme, CUDA l'arrete en quelques secondes dans
    un bac a sable -- l'echec est immediat et lisible, il ne contamine aucun
    resultat. C'est ce qui distingue ce cas de tous les autres chiffres du
    Studio, ou une valeur supposee se glisserait dans une mesure.
    """
    if not WORKER_GPU_URL:
        return "local", ("Aucun bac a sable GPU sur cette machine : la surcouche "
                         "docker-compose.gpu.yml n'est pas appliquee. Le code "
                         "tourne sur le processeur." + SANS_TORCH)
    libre, phrase, _ = gpu_local.libre_pour_un_code_inconnu()
    if libre:
        return "maison", phrase + " Le code tourne sur la carte."
    return "local", phrase + " Le code tourne sur le processeur." + SANS_TORCH


def run_local(jid: str, code: str, gpu: bool = False):
    """Le code du client sur SA machine : processeur, ou carte s'il l'a demandee."""
    job = read_job(jid)
    ou, phrase = ("local", "")
    if gpu:
        ou, phrase = ou_lancer_essai()
    job.update({"status": "running", "started_at": time.time(),
                "provider_effective": ou})
    if phrase:
        # La fiche PORTE la raison. Un repli silencieux sur le processeur
        # serait la meme faute que la case grisee sans explication : le client
        # croirait avoir utilise sa carte.
        job["placement"] = phrase
    write_job(jid, job)
    try:
        if ou == "maison":
            finish_execution(jid, "maison", maison_execute(jid, code, ESSAI_MAISON_S))
        else:
            finish_execution(jid, "local", local_execute(jid, code))
    except BackendUnavailable as exc:
        terminer_en_echec(jid, str(exc)[:1000])


def run_modal(jid: str, code: str, gpu: bool, internet: bool):
    job = read_job(jid)
    job.update({"status": "running", "started_at": time.time(), "provider_effective": "modal"})
    write_job(jid, job)
    if not modal_configured():
        job.update({
            "status": "needs_configuration",
            "finished_at": time.time(),
            "error": "Modal requires MODAL_TOKEN_ID and MODAL_TOKEN_SECRET (page /cles, or MODAL_ENABLED=true in .env).",
        })
        write_job(jid, job)
        return
    try:
        finish_execution(jid, "modal", modal_execute(jid, code, gpu, internet))
    except budget_modal.BudgetDepasse as exc:
        # Un refus de budget n'est pas une panne de Modal, et le message dit
        # deja quoi faire. Ici l'utilisateur a demande Modal explicitement :
        # on ne choisit pas un autre fournisseur a sa place.
        terminer_en_echec(jid, str(exc)[:1000])
    except BackendUnavailable as exc:
        terminer_en_echec(jid, str(exc)[:1000])


def kaggle_ref(jid: str):
    user = os.getenv("KAGGLE_USERNAME", "").strip()
    slug = f"free-ai-studio-{jid[:12]}"
    return user, slug, f"{user}/{slug}" if user else ""


# Le Studio attend Kaggle un peu plus longtemps que le delai qu'il lui donne, le
# temps d'une file d'attente : il voit ainsi l'arret decide par Kaggle.
KAGGLE_MARGE_S = 900


def journal_kaggle(jid: str, ref: str) -> str:
    """Rapatrie le journal d'execution du noyau, pour un travail Kaggle en echec.

    DEFAUT REEL du 17/09/2026. Le chemin Kaggle du dialogue est mort sur
    << kernelworkerstatus.error >> -- et c'etait TOUT ce que le Studio savait en
    dire. Une phrase d'etat, pas une ligne de ce qui s'est passe sur la machine.
    Le chemin Modal, lui, remonte un vrai journal ; le chemin gratuit ne
    remontait rien, alors que Kaggle garde ce journal et que la CLI sait le
    rendre. Il a fallu aller le chercher a la main pour y trouver, en clair, un
    ModuleNotFoundError survenu 83 s apres le demarrage.

    Un echec qu'on ne peut pas lire est un echec qu'on ne peut pas reparer, et
    c'est pire encore pour un debutant : il ne lui reste qu'a relancer au hasard,
    sur son quota.

    Rien ici ne peut aggraver la panne. Toute erreur de rapatriement est avalee
    et rendue comme texte ; le message d'echec reste celui de l'appelant.
    """
    try:
        d = JOBS / jid / "journal-kaggle"
        d.mkdir(parents=True, exist_ok=True)
        # La CLI n'a pas d'option << journal seul >> : elle descend tout le
        # dossier de travail, depot clone compris. D'ou le delai genereux, et
        # d'ou le fait que ceci ne tourne QUE sur un echec, jamais en routine.
        subprocess.run(["kaggle", "kernels", "output", ref, "-p", str(d), "--force"],
                       capture_output=True, text=True, timeout=180)
        fichiers = sorted(d.glob("*.log"))
        if not fichiers:
            return ""
        brut = fichiers[0].read_text(encoding="utf-8", errors="replace")
        # Le journal est une liste JSON d'evenements {stream_name, time, data}.
        # Le livrer tel quel serait tendre le probleme sans la reponse : on le
        # remet a plat, dans l'ordre, et on garde la FIN -- une trace d'erreur
        # se lit par le bas.
        try:
            lignes = [str(ev.get("data", "")).rstrip("\n") for ev in json.loads(brut)]
            plat = "\n".join(x for x in lignes if x)
        except Exception:
            plat = brut
        return plat[-4000:]
    except Exception as exc:
        return f"(journal Kaggle non recupere : {type(exc).__name__})"


def _echec_kaggle(jid: str, exc: BaseException) -> None:
    """La fin d'un travail Kaggle qui s'est mal passe. Un seul endroit.

    Le journal AVANT terminer_en_echec : celle-ci relit la fiche sur le
    disque et ne remplace que le statut, l'heure et le message. Ce qui est
    ecrit ici lui survit donc.

    PAS sur un arret demande : le noyau tourne encore, il n'y a pas de
    journal final a prendre, et faire patienter jusqu'a 180 s quelqu'un qui
    vient d'appuyer sur << Arret >> serait lui repondre par une attente. Un
    bouton d'arret doit s'arreter.
    """
    fiche = read_job(jid)
    if fiche.get("remote_ref") and not fiche.get("arret_demande"):
        texte = journal_kaggle(jid, fiche["remote_ref"])
        if texte:
            fiche = read_job(jid)
            fiche["journal_kaggle"] = texte
            write_job(jid, fiche)
    terminer_en_echec(jid, f"{type(exc).__name__}: {str(exc)[:1000]}")


def run_kaggle(jid: str, code: str, gpu: bool, internet: bool,
               machine_shape: Optional[str] = None, timeout_s: Optional[int] = None):
    """machine_shape et timeout_s ne servent qu'aux chansons ; sans eux, rien ne change."""
    job = read_job(jid)
    job.update({"status": "preparing", "provider_effective": "kaggle", "started_at": job.get("started_at", time.time())})
    write_job(jid, job)
    user, slug, ref = kaggle_ref(jid)
    if not kaggle_configured():
        job.update(
            {
                "status": "needs_configuration",
                "finished_at": time.time(),
                "error": "Kaggle orchestration requires KAGGLE_USERNAME and KAGGLE_KEY (page /cles, or KAGGLE_ENABLED=true in .env).",
            }
        )
        write_job(jid, job)
        return
    d = JOBS / jid / "kaggle"
    d.mkdir(parents=True, exist_ok=True)
    wrapped = (
        "import os\nfrom pathlib import Path\n"
        "os.environ.setdefault('FREE_AI_OUTPUT_DIR','/kaggle/working/free_ai_output')\n"
        "Path(os.environ['FREE_AI_OUTPUT_DIR']).mkdir(parents=True, exist_ok=True)\n" + code
    )
    (d / "job.py").write_text(wrapped, encoding="utf-8")
    metadata = {
        "id": ref,
        # Kaggle ne retient pas l'id tel quel : il fabrique le slug a partir du TITRE.
        # Avec un titre libre, le push avertit << your kernel title does not resolve to
        # the specified id >> puis cree le kernel sous un autre nom ; le manager
        # interrogeait alors un slug inexistant, recevait << cannot access kernel >> et
        # tournait jusqu'au delai d'une heure. Le titre est donc le slug lui-meme.
        # Le titre lisible choisi par l'appelant reste dans notre fiche de job.
        "title": slug,
        "code_file": "job.py",
        "language": "python",
        "kernel_type": "script",
        "is_private": True,
        "enable_gpu": bool(gpu),
        "enable_internet": bool(internet),
        "dataset_sources": [],
        "competition_sources": [],
        "kernel_sources": [],
        "model_sources": [],
    }
    if machine_shape:
        # Sans ce champ, Kaggle choisit la carte lui-meme.
        metadata["machine_shape"] = machine_shape
    (d / "kernel-metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    # Kaggle arrete lui-meme le notebook a ce delai (-t de << kaggle kernels push >>).
    # Sans lui, un Studio qui abandonnait l'attente laissait le notebook tourner
    # jusqu'a la limite de Kaggle, sur le quota de l'utilisateur. La CLI 2.2.4 n'a
    # pas de commande d'annulation, et l'API d'annulation demande un numero de
    # session qu'aucune reponse de l'envoi ni de l'etat ne donne.
    limite = int(timeout_s or os.getenv("KAGGLE_JOB_TIMEOUT_SECONDS", "3600"))
    # La limite entre DANS la fiche : une reprise apres redemarrage doit
    # recalculer l'echeance d'origine, et la variable d'environnement peut
    # avoir change entre-temps. Sans elle, la reprise devinerait.
    job["kaggle_limite_s"] = limite
    try:
        job["status"] = "submitting"
        job["remote_ref"] = ref
        write_job(jid, job)
        p = subprocess.run(["kaggle", "kernels", "push", "-p", str(d), "-t", str(limite)],
                           capture_output=True, text=True, timeout=90)
        if p.returncode:
            raise RuntimeError((p.stderr or p.stdout)[-1000:])
        job = read_job(jid)
        job["status"] = "running"
        job["submit_log"] = (p.stdout or "")[-1000:]
        write_job(jid, job)
    except Exception as exc:  # noqa: BLE001
        _echec_kaggle(jid, exc)
        return
    attendre_kaggle(jid, ref, time.time(), limite)


def attendre_kaggle(jid: str, ref: str, pousse: float, limite: float) -> None:
    """Surveille un notebook DEJA pousse, jusqu'a son echeance.

    Sortie de `run_kaggle` le 22/09/2026 pour qu'une reprise apres
    redemarrage emprunte la MEME boucle. La dupliquer garantirait qu'elles
    divergent : la garde du refus d'acces -- celle qui evite d'attendre une
    heure sur un slug inexistant -- a ete ajoutee apres coup a celle-ci, et
    c'est exactement le genre de correctif qui n'atterrit que d'un cote.

    `pousse` est l'heure de DEPART du notebook, pas celle de l'appel. Une
    reprise qui repartirait de maintenant offrirait une heure neuve a un
    travail deja vieux -- le cas mesure le 22/09 : une fiche Kaggle a
    `running` depuis 318 h, dont les deux delais (le `-t` remis a Kaggle et
    cette echeance-ci) n'avaient jamais pu jouer parce que tous deux
    vivaient dans le fil mort.
    """
    deadline = pousse + limite + KAGGLE_MARGE_S
    try:
        while time.time() < deadline:
            s = subprocess.run(["kaggle", "kernels", "status", ref], capture_output=True, text=True, timeout=30)
            text = ((s.stdout or "") + "\n" + (s.stderr or "")).lower()
            job = read_job(jid)
            job["remote_status_raw"] = text[-800:]
            write_job(jid, job)
            # Arret d'urgence demande depuis la page : on cesse d'attendre. On
            # n'annule RIEN chez Kaggle -- il n'existe pas de commande pour ca --
            # et le message le dit, pour que personne ne croie le quota libere.
            if job.get("arret_demande"):
                raise RuntimeError(
                    "Arrêt demandé depuis le Studio : le Studio a cessé d'attendre. "
                    "Kaggle n'a pas d'annulation, le notebook s'arrête de lui-même "
                    f"à l'échéance de {limite} s qu'il a reçue.")
            if "complete" in text:
                break
            # Un statut illisible n'est pas un statut << en cours >>. Sans cette ligne,
            # un refus d'acces faisait patienter une heure entiere sans rien dire.
            if s.returncode or "cannot access" in text or "not found" in text or "denied" in text:
                raise RuntimeError(text[-1000:])
            if any(x in text for x in ("error", "cancel", "failed")):
                if time.time() - pousse >= limite:
                    raise RuntimeError(f"Délai de {limite} s dépassé : Kaggle a sans doute arrêté "
                                       f"le notebook lui-même. " + text[-900:])
                raise RuntimeError(text[-1000:])
            time.sleep(15)
        else:
            raise TimeoutError(f"Kaggle job timeout ({limite} s, plus {KAGGLE_MARGE_S} s de file d'attente)")
        od = JOBS / jid / "output"
        od.mkdir(exist_ok=True)
        p = subprocess.run(["kaggle", "kernels", "output", ref, "-p", str(od), "--force"], capture_output=True, text=True, timeout=180)
        if p.returncode:
            raise RuntimeError((p.stderr or p.stdout)[-1000:])
        arts = [add_artifact(jid, p, "kaggle") for p in od.rglob("*") if p.is_file() and not p.is_symlink()]
        job = read_job(jid)
        job.update({"status": "succeeded", "finished_at": time.time(), "artifacts": arts})
        write_job(jid, job)
    except Exception as exc:  # noqa: BLE001
        _echec_kaggle(jid, exc)


def make_colab_bundle(jid: str, code: str) -> Path:
    d = JOBS / jid
    nb = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {"colab": {"name": f"Free AI Studio {jid[:8]}"}, "kernelspec": {"name": "python3", "display_name": "Python 3"}},
        "cells": [
            {
                "cell_type": "markdown",
                "metadata": {},
                "source": [
                    "# Free AI Studio — Colab handoff\n",
                    "Exécutez les cellules. Placez les résultats à récupérer dans `/content/free_ai_output`, puis téléchargez le ZIP final et importez-le dans le Studio.\n",
                ],
            },
            {
                "cell_type": "code",
                "execution_count": None,
                "metadata": {},
                "outputs": [],
                "source": [
                    "from pathlib import Path\n",
                    "import os\n",
                    "OUTPUT_DIR=Path('/content/free_ai_output')\n",
                    "OUTPUT_DIR.mkdir(exist_ok=True)\n",
                    "os.environ['FREE_AI_OUTPUT_DIR']=str(OUTPUT_DIR)\n",
                    "print('Dossier de sortie:', OUTPUT_DIR)\n",
                ],
            },
            {"cell_type": "code", "execution_count": None, "metadata": {}, "outputs": [], "source": [code]},
            {
                "cell_type": "code",
                "execution_count": None,
                "metadata": {},
                "outputs": [],
                "source": [
                    "import shutil\n",
                    "archive=shutil.make_archive('/content/free-ai-studio-results','zip','/content/free_ai_output')\n",
                    "from google.colab import files\n",
                    "files.download(archive)\n",
                ],
            },
        ],
    }
    p = d / "free-ai-studio-colab.ipynb"
    p.write_text(json.dumps(nb, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def prepare_colab_handoff(jid: str, code: str, attempts: list[dict] | None = None):
    make_colab_bundle(jid, code)
    job = read_job(jid)
    job.update({
        "status": "handoff_ready",
        "provider_effective": "colab",
        "finished_at": time.time(),
        "notebook": "free-ai-studio-colab.ipynb",
        "direct_url": "https://colab.research.google.com/",
    })
    if attempts is not None:
        job["fallback_attempts"] = attempts
    write_job(jid, job)


# Le port que le NAVIGATEUR voit : celui que docker-compose publie (8020), pas
# celui du conteneur (8000). L'onglet Colab ouvre ws://localhost:<ce port>.
PORT_PUBLIE = int(os.getenv("SANDBOX_MANAGER_PORT_PUBLIE", "8020"))
COLAB_DELAI_S = int(os.getenv("COLAB_JOB_TIMEOUT_SECONDS", "3600"))


def colab_execute(jid: str, code: str, gpu: bool, delai_s: int = COLAB_DELAI_S) -> dict:
    """Le travail dans le carnet Colab branche, s'il y en a un.

    Meme forme de reponse que les autres executeurs. Toute impossibilite --
    pas de carnet, carnet occupe, pas de carte, carnet debranche -- devient
    BackendUnavailable avec sa phrase : ce n'est jamais l'erreur du code."""
    od = JOBS / jid / "output"

    def arret() -> bool:
        return bool(read_job(jid).get("arret_demande"))

    def progres(e: dict) -> None:
        job = read_job(jid)
        job["colab"] = e
        write_job(jid, job)

    try:
        data = colab_pont.executer(colab_pont.PONT, code, od, delai_s, gpu=gpu,
                                   arret=arret, progres=progres, liberer=gpu)
    except (colab_pont.ColabAbsent, colab_pont.ColabOccupe,
            colab_pont.ColabSansCarte, colab_pont.ColabErreur) as exc:
        raise BackendUnavailable(str(exc)) from exc
    data["artifacts"] = [add_artifact(jid, p, "colab") for p in data.pop("fichiers")]
    return data


def run_colab(jid: str, code: str, gpu: bool) -> None:
    """Un travail envoye au carnet ; sans carnet branche, le carnet a importer
    comme avant -- la personne a toujours une suite."""
    if not colab_pont.PONT.branche():
        prepare_colab_handoff(jid, code)
        return
    job = read_job(jid)
    job.update({"status": "running", "provider_effective": "colab", "started_at": job.get("started_at", time.time())})
    write_job(jid, job)
    try:
        data = colab_execute(jid, code, gpu)
    except BackendUnavailable as exc:
        terminer_en_echec(jid, str(exc)[:1000])
        return
    finish_execution(jid, "colab", data)


def _essayer_colab(jid: str, code: str, gpu: bool, attempts: list) -> bool:
    if not colab_pont.PONT.branche():
        attempts.append({"provider": "colab", "result": "not_connected"})
        return False
    try:
        job = read_job(jid)
        job.update({"status": "running", "provider_effective": "colab"})
        write_job(jid, job)
        data = colab_execute(jid, code, gpu)
        attempts.append({"provider": "colab", "result": "executed", "exit_code": data.get("exit_code")})
        finish_execution(jid, "colab", data, attempts)
        return True
    except BackendUnavailable as exc:
        attempts.append({"provider": "colab", "result": "unavailable", "detail": str(exc)[:500]})
    return False


def _essayer_modal(jid: str, code: str, gpu: bool, internet: bool, attempts: list) -> bool:
    if not modal_configured():
        attempts.append({"provider": "modal", "result": "not_configured"})
        return False
    try:
        job = read_job(jid)
        job.update({"status": "running", "provider_effective": "modal"})
        write_job(jid, job)
        data = modal_execute(jid, code, gpu, internet)
        attempts.append({"provider": "modal", "result": "executed", "exit_code": data.get("exit_code")})
        finish_execution(jid, "modal", data, attempts)
        return True
    except budget_modal.BudgetDepasse as exc:
        # Le plafond du mois est atteint : ce n'est pas une panne, c'est un
        # refus, et le mode auto a justement trois suites gratuites. Le
        # laisser remonter tuerait le fil et laisserait le travail en
        # << routing >> pour toujours.
        attempts.append({"provider": "modal", "result": "budget_exhausted", "detail": str(exc)[:500]})
    except BackendUnavailable as exc:
        attempts.append({"provider": "modal", "result": "unavailable", "detail": str(exc)[:500]})
    return False


def _essayer_local(jid: str, code: str, attempts: list) -> bool:
    try:
        job = read_job(jid)
        job.update({"status": "running", "provider_effective": "local"})
        write_job(jid, job)
        data = local_execute(jid, code)
        attempts.append({"provider": "local", "result": "executed", "exit_code": data.get("exit_code")})
        finish_execution(jid, "local", data, attempts)
        return True
    except BackendUnavailable as exc:
        attempts.append({"provider": "local", "result": "unavailable", "detail": str(exc)[:500]})
    return False


def _essayer_maison(jid: str, code: str, attempts: list) -> bool:
    """La carte d'ici, si la sonde la dit libre. Sinon la raison est ecrite dans
    la fiche : un passage chez Modal sans un mot laisserait croire la carte en
    panne."""
    ou, phrase = ou_lancer_essai()
    if ou != "maison":
        attempts.append({"provider": "maison", "result": "not_free", "detail": phrase[:500]})
        return False
    try:
        job = read_job(jid)
        job.update({"status": "running", "provider_effective": "maison", "placement": phrase})
        write_job(jid, job)
        data = maison_execute(jid, code, ESSAI_MAISON_S)
        attempts.append({"provider": "maison", "result": "executed", "exit_code": data.get("exit_code")})
        finish_execution(jid, "maison", data, attempts)
        return True
    except BackendUnavailable as exc:
        attempts.append({"provider": "maison", "result": "unavailable", "detail": str(exc)[:500]})
    return False


def run_auto(jid: str, code: str, gpu: bool, internet: bool, kaggle_permis: bool = True):
    attempts: list[dict] = []
    ordre = ordre_auto(gpu, internet)
    job = read_job(jid)
    job.update({"status": "routing", "started_at": time.time(), "fallback_order": ordre})
    write_job(jid, job)

    if ordre[0] == "local":
        if _essayer_local(jid, code, attempts) or _essayer_modal(jid, code, gpu, internet, attempts):
            return
    elif ordre[0] == "maison":
        if (_essayer_maison(jid, code, attempts) or _essayer_modal(jid, code, gpu, internet, attempts)
                or _essayer_local(jid, code, attempts)):
            return
    elif _essayer_modal(jid, code, gpu, internet, attempts) or _essayer_local(jid, code, attempts):
        return

    if not kaggle_permis:
        # Studio partage : les identifiants Kaggle presents sont ceux d'une seule
        # personne. On passe au notebook Colab, que chacun ouvre avec son compte.
        attempts.append({"provider": "kaggle", "result": "disabled_shared_context"})
    elif not gpu:
        # Politique d'usage de Kaggle : de la science des donnees, pas un code
        # quelconque. Le mode auto ne lui envoie que les jobs GPU (decision de
        # l'utilisateur du 11/09/2026, option b du PLAN).
        attempts.append({"provider": "kaggle", "result": "cpu_job_not_sent"})
    elif kaggle_configured():
        attempts.append({"provider": "kaggle", "result": "selected"})
        job = read_job(jid)
        job["fallback_attempts"] = attempts
        write_job(jid, job)
        run_kaggle(jid, code, gpu, internet)
        return
    else:
        attempts.append({"provider": "kaggle", "result": "not_configured"})

    # Un carnet Colab branche par la personne passe avant le fichier a importer.
    # Pas en Studio partage : le carnet est celui d'une seule personne, comme
    # les identifiants Kaggle.
    if kaggle_permis and _essayer_colab(jid, code, gpu, attempts):
        return
    attempts.append({"provider": "colab", "result": "handoff"})
    prepare_colab_handoff(jid, code, attempts)


@app.get("/colab/etat")
def colab_etat(request: Request, authorization: Optional[str] = Header(default=None)):
    """Le carnet Colab est-il branche ? Et l'adresse qui le branche.

    L'adresse porte le jeton du pont : elle ne sort que contre la cle du
    service, comme le reste des pages. En Studio partage, pas d'adresse du
    tout : le carnet serait celui d'une seule personne."""
    auth(authorization)
    raison = contexte_partage(request)
    etat = colab_pont.PONT.etat()
    etat["coupe"] = raison
    if raison is None:
        etat["adresse"] = colab_pont.PONT.adresse(PORT_PUBLIE)
    return etat


@app.websocket("/{chemin:path}")
async def colab_branchement(websocket: WebSocket, chemin: str = ""):
    """L'onglet Colab se branche ici (ws://localhost:8020, sous-protocole mcp).

    Trois gardes avant d'accepter : l'Origin est Colab, le jeton est celui de
    l'adresse donnee par /colab/etat, et aucun autre carnet n'est branche."""
    if contexte_partage() is not None:
        await websocket.close(code=1008)
        return
    auth_entete = websocket.headers.get("authorization", "")
    jeton = websocket.query_params.get("access_token") or (
        auth_entete[7:] if auth_entete.startswith("Bearer ") else "")
    refus = colab_pont.PONT.refus(websocket.headers.get("origin"), jeton)
    if refus:
        colab_pont.PONT.dernier_refus = refus
        log.warning("branchement Colab refuse : %s", refus)
        await websocket.close(code=1008)
        return
    await websocket.accept(subprotocol="mcp")
    log.info("carnet Colab branche")

    async def recevoir() -> str:
        return await websocket.receive_text()

    try:
        await colab_pont.PONT.servir(websocket.send_text, recevoir)
    except (WebSocketDisconnect, colab_pont.ColabErreur) as exc:
        log.info("carnet Colab debranche : %s", type(exc).__name__)
    except Exception:  # noqa: BLE001 -- un onglet qui part mal ne tue pas le service
        log.exception("carnet Colab debranche sur une erreur")


# --- NotebookLM (PLAN.md 17.6) -------------------------------------------------

NLM_ERREURS = (notebooklm_pont.SessionAbsente, notebooklm_pont.SessionExpiree,
               notebooklm_pont.QuotaAtteint, notebooklm_pont.NotebookLMEchec)


def _nlm_coupe(request: Request) -> None:
    raison = contexte_partage(request)
    if raison:
        raise HTTPException(403, "NotebookLM piloté est coupé ici (%s) : la session est celle du "
                                 "compte Google d'une seule personne. Ouvrez NotebookLM vous-même : "
                                 "https://notebook.google.com/" % raison)


@app.get("/notebooklm/etat")
def notebooklm_etat(request: Request, verifier: int = Query(default=0),
                    authorization: Optional[str] = Header(default=None)):
    """La session est-elle branchee ? Avec verifier=1, un appel qui ne fabrique
    rien (la liste des carnets) dit si Google l'accepte encore."""
    auth(authorization)
    raison = contexte_partage(request)
    if raison:
        return {"branchee": False, "coupe": raison}
    etat = notebooklm_pont.compte()
    etat["coupe"] = None
    etat["veilleur"] = notebooklm_pont.veilleur_sait_brancher()
    if verifier and etat.get("branchee"):
        try:
            etat.update(notebooklm_pont.executer(notebooklm_pont.verifier))
        except NLM_ERREURS as exc:
            etat.update({"ok": False, "message": str(exc)})
    return etat


@app.post("/notebooklm/session")
async def notebooklm_session(request: Request, authorization: Optional[str] = Header(default=None)):
    """Ferme dans le coffre la session collee par la personne, puis l'essaie.
    Ni la reponse ni le journal ne portent une valeur de cookie."""
    auth(authorization)
    exiger_page_du_studio(request)
    exiger_json(request)
    _nlm_coupe(request)
    payload = await request.json()
    try:
        r = await asyncio.to_thread(notebooklm_pont.enregistrer, str(payload.get("export") or ""))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    try:
        v = await asyncio.to_thread(notebooklm_pont.executer, notebooklm_pont.verifier)
    except NLM_ERREURS as exc:
        await asyncio.to_thread(notebooklm_pont.noter_branchement, False, str(exc))
        return {"enregistree": True, "ok": False, "message": str(exc), **r}
    await asyncio.to_thread(notebooklm_pont.noter_branchement, True)
    return {"enregistree": True, **r, **v}


@app.post("/notebooklm/oublier")
def notebooklm_oublier(request: Request, authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    exiger_page_du_studio(request)
    return {"oubliee": notebooklm_pont.oublier()}


def run_notebooklm(jid: str, sources: list, reglages: dict) -> None:
    job = read_job(jid)
    job.update({"status": "running", "started_at": time.time(), "provider_effective": "notebooklm"})
    write_job(jid, job)

    def progres(texte: str) -> None:
        j = read_job(jid)
        j["etape"] = texte
        write_job(jid, j)

    try:
        r = notebooklm_pont.executer(lambda: notebooklm_pont.resume_audio(
            sources, JOBS / jid / "output", progres=progres, **reglages))
    except NLM_ERREURS as exc:
        if isinstance(exc, notebooklm_pont.CarnetsPleins):
            # La page ouvre alors la boite des anciens carnets a supprimer.
            # AVANT l'echec : ecrit apres, une page qui relisait entre les deux
            # voyait « echoue » sans la boite (test intermittent, 26/09/2026).
            # terminer_en_echec relit la fiche, il garde ce drapeau.
            job = read_job(jid)
            job["plein"] = True
            write_job(jid, job)
        terminer_en_echec(jid, str(exc)[:1000])
        return
    except Exception as exc:  # noqa: BLE001 -- jamais un fil mort sur une fiche << running >>
        log.exception("notebooklm")
        terminer_en_echec(jid, "NotebookLM a échoué : %s" % type(exc).__name__)
        return
    art = add_artifact(jid, r["audio"], "notebooklm")
    job = read_job(jid)
    job.update({"status": "succeeded", "finished_at": time.time(), "artifacts": [art],
                "carnet_id": r["carnet_id"], "carnet_url": r["carnet_url"], "etape": ""})
    write_job(jid, job)


@app.post("/notebooklm/resume")
async def notebooklm_resume(request: Request, authorization: Optional[str] = Header(default=None)):
    """Documents et/ou texte -> un carnet NotebookLM neuf -> un resume audio."""
    auth(authorization)
    exiger_page_du_studio(request)
    _nlm_coupe(request)
    if not notebooklm_pont.branchee():
        raise HTTPException(409, notebooklm_pont.PHRASE_ABSENTE)
    f = await request.form()
    jid = uuid.uuid4().hex
    dossier = JOBS / jid / "sources"
    dossier.mkdir(parents=True, exist_ok=True)
    sources: list[dict] = []
    for envoi in f.getlist("fichiers"):
        if not getattr(envoi, "filename", ""):
            continue
        nom = clean_name(envoi.filename)
        if not nom.lower().endswith(notebooklm_pont.EXTENSIONS):
            raise HTTPException(400, "« %s » : NotebookLM reçoit ici des PDF, .txt, .md ou .docx." % nom)
        contenu = await envoi.read()
        if len(contenu) > MAX_UPLOAD:
            raise HTTPException(413, "« %s » est trop gros (%s au plus)." % (
                nom, format_fr.en_memoire(MAX_UPLOAD // 2**20)))
        (dossier / nom).write_bytes(contenu)
        sources.append({"chemin": str(dossier / nom), "titre": nom})
    texte = str(f.get("texte") or "").strip()
    if texte:
        if len(texte) > notebooklm_pont.TEXTE_MAX:
            raise HTTPException(413, "Texte trop long (%d signes au plus)." % notebooklm_pont.TEXTE_MAX)
        sources.append({"titre": notebooklm_pont.titre_du_texte(texte), "texte": texte})
    if not sources:
        raise HTTPException(400, "Donnez au moins un document ou un texte.")
    titre = str(f.get("titre") or "").strip()[:80]
    reglages = {
        "consigne": str(f.get("consigne") or "").strip()[:2000],
        "format_": str(f.get("format") or "approfondi"),
        "longueur": str(f.get("longueur") or "normal"),
        "langue": "fr",
        # Le nom du carnet : « Studio · <titre> · <heure de la page> ».
        "titre": titre or sources[0]["titre"],
        "quand": str(f.get("quand") or "")[:20],
    }
    write_job(jid, {"id": jid, "provider": "notebooklm", "title": "NotebookLM", "status": "queued",
                    "created_at": time.time(), "artifacts": [], "titre": titre or sources[0]["titre"],
                    "sources": [s["titre"] for s in sources]})
    threading.Thread(target=run_notebooklm, args=(jid, sources, reglages), daemon=True).start()
    return read_job(jid)


@app.get("/notebooklm/resumes")
def notebooklm_resumes(authorization: Optional[str] = Header(default=None)):
    """Les resumes NotebookLM deja faits, du plus recent au plus ancien.

    25/09/2026, le proprietaire : « toujours pas de son ». Le seul resume
    existant avait ete lance hors de la page ; la page ne montrait que le son
    d'un resume lance par elle, et le perdait au rechargement."""
    auth(authorization)
    sortie = []
    for p in sorted(JOBS.glob("*/job.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            job = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 -- une fiche illisible ne vide pas la liste
            continue
        if job.get("provider") == "notebooklm":
            sortie.append(_fiche_nlm(job))
            if len(sortie) >= 30:
                break
    return {"resumes": sortie}


@app.get("/notebooklm/jobs/{jid}")
def notebooklm_job(jid: str, authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    job = read_job(jid)
    if job.get("provider") != "notebooklm":
        raise HTTPException(404, "Ce travail n'est pas un résumé NotebookLM")
    return _fiche_nlm(job)


def _fiche_nlm(job: dict) -> dict:
    jid = job.get("id") or ""
    sortie = {"id": jid, "status": job.get("status"), "etape": job.get("etape") or "",
              "created_at": job.get("created_at"), "titre": job.get("titre") or "",
              "message": job.get("error") or "", "carnet_url": job.get("carnet_url") or "",
              "carnet_id": job.get("carnet_id") or "", "plein": bool(job.get("plein"))}
    if any(a.get("path") for a in job.get("artifacts", [])):
        sortie["audio_url"] = "/notebooklm/jobs/%s/audio?cle=%s" % (jid, jeton_video(jid))
    return sortie


@app.get("/notebooklm/jobs/{jid}/audio")
def notebooklm_audio(jid: str, cle: str = Query(default=""), telecharger: int = Query(default=0),
                     format: str = Query(default="")):
    attendu = jeton_video(jid)
    if not attendu or not hmac.compare_digest(cle, attendu):
        raise HTTPException(401, "Unauthorized")
    arts = [a for a in read_job(jid).get("artifacts", []) if a.get("path")]
    if not arts:
        raise HTTPException(404, "Pas de résumé audio pour ce travail")
    chemin = ART / arts[0]["path"]
    if not chemin.exists() or chemin.is_symlink():
        raise HTTPException(404, "Fichier absent")
    if format == "opus":
        # Repli pour un navigateur sans AAC (voir notebooklm_pont.version_opus).
        opus = notebooklm_pont.version_opus(chemin)
        if not opus:
            raise HTTPException(404, "Version Opus indisponible")
        return FileResponse(opus, media_type="audio/ogg")
    if telecharger:
        return FileResponse(chemin, media_type="audio/mp4", filename="resume-notebooklm.m4a")
    return FileResponse(chemin, media_type="audio/mp4")


@app.post("/notebooklm/reparer")
async def notebooklm_reparer(request: Request, authorization: Optional[str] = Header(default=None)):
    """Le bouton « Réparer la session » : l'entretien, a la demande, sur la
    session deja dans le coffre -- sans reconnexion. S'il echoue, la page dit
    de relancer brancher-notebooklm.cmd."""
    auth(authorization)
    exiger_page_du_studio(request)
    _nlm_coupe(request)
    if not notebooklm_pont.branchee():
        raise HTTPException(409, notebooklm_pont.PHRASE_ABSENTE)
    r = await asyncio.to_thread(notebooklm_pont.entretenir, origine="bouton")
    if r.get("ok"):
        return {"ok": True}
    return {"ok": False, "message": notebooklm_pont.PHRASE_IRREPARABLE}


@app.post("/notebooklm/connexion")
async def notebooklm_connexion(request: Request, authorization: Optional[str] = Header(default=None)):
    """Le bouton « Me reconnecter à Google » : un mot au veilleur, qui ouvre
    brancher-notebooklm.cmd sur Windows. Coupe en Studio partage, comme le
    branchement lui-meme : la session serait celle d'une seule personne."""
    auth(authorization)
    exiger_page_du_studio(request)
    _nlm_coupe(request)
    if not await asyncio.to_thread(notebooklm_pont.demander_branchement):
        return {"ok": False, "message": "Le veilleur du Studio ne tourne pas (ou il est trop ancien) : "
                "relancez demarrer.cmd, ou double-cliquez sur brancher-notebooklm.cmd."}
    return {"ok": True}


@app.post("/notebooklm/demander")
async def notebooklm_demander(request: Request, authorization: Optional[str] = Header(default=None)):
    """Une question aux sources d'un carnet que le Studio a fabrique."""
    auth(authorization)
    exiger_page_du_studio(request)
    exiger_json(request)
    _nlm_coupe(request)
    p = await request.json()
    carnet, question = str(p.get("carnet_id") or ""), str(p.get("question") or "").strip()
    if not carnet or not question:
        raise HTTPException(400, "Il faut un carnet et une question.")
    question, web, debut = question[:4000], bool(p.get("web")), time.monotonic()
    try:
        r = await asyncio.to_thread(notebooklm_pont.executer,
                                    lambda: notebooklm_pont.demander(carnet, question, web=web))
    except NLM_ERREURS as exc:
        _mesurer_question(debut, web, motif=_motif_nlm(exc))
        raise HTTPException(502, str(exc)) from exc
    _mesurer_question(debut, web, pages_web=len(r.get("web") or []),
                      citations=len(r.get("citations") or []))
    # L'historique ecrit reste dans le Studio, avec le resume (effacé avec lui).
    jid = _job_du_carnet(carnet)
    if jid:
        with contextlib.suppress(OSError):
            with (JOBS / jid / FICHIER_QUESTIONS).open("a", encoding="utf-8") as f:
                f.write(json.dumps({"quand": time.time(), "question": question, **r},
                                   ensure_ascii=False) + "\n")
    return r


# L'historique des questions d'un resume, dans son dossier : il reste lisible
# session refusee, et part avec le resume quand on le supprime.
FICHIER_QUESTIONS = "questions.jsonl"


def _job_du_carnet(carnet: str) -> str:
    """Le resume NotebookLM qui a cree ce carnet, ou ""."""
    for p in JOBS.glob("*/job.json"):
        with contextlib.suppress(Exception):
            job = json.loads(p.read_text(encoding="utf-8"))
            if job.get("provider") == "notebooklm" and job.get("carnet_id") == carnet:
                return p.parent.name
    return ""


def _motif_nlm(exc: BaseException) -> str:
    """Le motif d'un refus, pris dans la liste fermee de mesures.py."""
    if isinstance(exc, (notebooklm_pont.SessionAbsente, notebooklm_pont.SessionExpiree)):
        return "session"
    if isinstance(exc, notebooklm_pont.QuotaAtteint):
        return "quota"
    if isinstance(exc, notebooklm_pont.CarnetsPleins):
        return "plein"
    return "echec"


def _mesurer_question(debut: float, web: bool, motif: str = "", **nombres) -> None:
    """Une ligne dans la base de mesures, SANS le texte de la question
    (decision du 25/09/2026). Une mesure ratee ne fait pas echouer la question."""
    with contextlib.suppress(OSError):
        mesures.ecrire(MESURES, "notebooklm.question", endroit="notebooklm", ok=not motif,
                       motif=motif, web=web, duree_s=time.monotonic() - debut, **nombres)


@app.get("/notebooklm/historique")
async def notebooklm_historique(request: Request, carnet_id: str,
                                authorization: Optional[str] = Header(default=None)):
    """Les questions d'un carnet : celles posees depuis le Studio (gardees ici,
    avec citations et pages du web), puis celles posees directement dans
    NotebookLM (relues chez Google si la session est valide)."""
    auth(authorization)
    _nlm_coupe(request)   # Studio partage : l'historique d'une personne ne se montre pas
    studio = []
    jid = _job_du_carnet(carnet_id)
    if jid and (JOBS / jid / FICHIER_QUESTIONS).exists():
        for ligne in (JOBS / jid / FICHIER_QUESTIONS).read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                studio.append(json.loads(ligne))
    sortie = {"studio": studio, "notebooklm": [], "distant": ""}
    if not notebooklm_pont.branchee():
        sortie["distant"] = notebooklm_pont.PHRASE_ABSENTE
        return sortie
    try:
        paires = await asyncio.to_thread(notebooklm_pont.executer,
                                         lambda: notebooklm_pont.historique(carnet_id))
    except NLM_ERREURS as exc:
        sortie["distant"] = str(exc)
        return sortie
    # Une question posee depuis le Studio est aussi dans NotebookLM : on ne
    # garde de NotebookLM que celles qui n'y sont pas deja.
    deja = {e.get("question", "").strip() for e in studio}
    sortie["notebooklm"] = [x for x in paires if x["question"].strip() not in deja]
    return sortie


@app.get("/notebooklm/carnets")
def notebooklm_carnets(request: Request, authorization: Optional[str] = Header(default=None)):
    """Les carnets du compte, du plus ancien au plus recent (titre, date, sources)."""
    auth(authorization)
    _nlm_coupe(request)
    try:
        return {"carnets": notebooklm_pont.executer(notebooklm_pont.carnets)}
    except NLM_ERREURS as exc:
        raise HTTPException(502, str(exc)) from exc


@app.post("/notebooklm/carnets/supprimer")
async def notebooklm_carnets_supprimer(request: Request,
                                       authorization: Optional[str] = Header(default=None)):
    """Supprime DEFINITIVEMENT les carnets choisis dans la page. Exige
    {"ids": [...], "confirme": true} : la case cochee par la personne."""
    auth(authorization)
    exiger_page_du_studio(request)
    exiger_json(request)
    _nlm_coupe(request)
    p = await request.json()
    ids = [str(i) for i in (p.get("ids") or []) if str(i).strip()][:200]
    if p.get("confirme") is not True:
        raise HTTPException(400, "Rien n'est supprimé sans votre confirmation.")
    if not ids:
        raise HTTPException(400, "Aucun carnet choisi.")
    try:
        return await asyncio.to_thread(notebooklm_pont.executer,
                                       lambda: notebooklm_pont.supprimer(ids))
    except NLM_ERREURS as exc:
        raise HTTPException(502, str(exc)) from exc


@app.get("/notebooklm", response_class=HTMLResponse)
def notebooklm_page():
    return HTMLResponse(format_fr.avec_formateurs(notebooklm_pont.PAGE_HTML.replace("__CLE__", KEY)))


@app.get("/health")
def health():
    # `ok` dit que CE service repond, et reste vrai : une carte debranchee
    # n'est pas une panne du gestionnaire. `carte_debranchee` (26/09/2026) est
    # la ligne rouge que scripts/self-test.py lit ; `None` = non controle.
    rendu = {"ok": True, "service": "sandbox-manager", "version": "2.0.0",
             "carte_debranchee": carte_debranchee()}
    if rendu["carte_debranchee"]:
        rendu["alerte"] = PHRASE_CARTE_DEBRANCHEE
    return rendu


def verifier_modal(token_id: str, token_secret: str) -> Dict[str, object]:
    """Verifie le couple de jetons aupres de Modal. Client.verify n'ouvre aucune
    machine et ne consomme aucun credit : c'est une authentification seche."""
    try:
        from modal.client import Client
    except Exception as exc:
        return {"valide": False, "message": "SDK Modal indisponible dans le conteneur (%s)." % exc}
    url = os.getenv("MODAL_SERVER_URL", "https://api.modal.com")
    try:
        Client.verify(url, (token_id, token_secret))
    except Exception as exc:
        texte = str(exc)[:300]
        return {
            "valide": False,
            "message": "Modal a refuse ces jetons. Verifiez que l'identifiant commence par ak- et le secret par as-, "
                       "et qu'ils viennent du meme jeton. " + texte,
        }
    return {"valide": True, "message": "Jetons valides : Modal a repondu."}


def verifier_kaggle(username: str, key: str) -> Dict[str, object]:
    """Verifie les identifiants par un appel d'API authentifie et gratuit."""
    try:
        response = httpx.get(
            "https://www.kaggle.com/api/v1/datasets/list",
            auth=(username, key),
            params={"pageSize": 1},
            timeout=30,
        )
    except httpx.HTTPError as exc:
        return {"valide": False, "message": "Kaggle n'a pas repondu (%s). Verifiez votre connexion Internet." % type(exc).__name__}
    if response.status_code == 200:
        return {"valide": True, "message": "Identifiants valides : Kaggle a repondu."}
    if response.status_code in (401, 403):
        return {
            "valide": False,
            "message": "Kaggle a refuse ces identifiants. Le nom d'utilisateur est celui du fichier kaggle.json, "
                       "pas votre adresse e-mail.",
        }
    return {"valide": False, "message": "Refus de Kaggle (HTTP %d)." % response.status_code}


def secret_source(name: str) -> Optional[str]:
    if ENV_SECRETS.get(name):
        return "env"
    if stored_keys().get(name):
        return "interface"
    return None


@app.get("/cles/etat")
def cles_etat(request: Request):
    raison = contexte_partage(request)
    backends = []
    for nom, aide in SANDBOX_HELP.items():
        configure = modal_configured() if nom == "modal" else kaggle_configured()
        champs = []
        for champ in aide["champs"]:
            valeur = os.getenv(champ["nom"], "").strip()
            champs.append({
                "nom": champ["nom"],
                "libelle": champ["libelle"],
                "renseigne": bool(valeur),
                "indice": mask(valeur) if valeur else "",
                "source": secret_source(champ["nom"]),
            })
        backends.append({
            "nom": nom,
            "titre": aide["titre"],
            "role": aide["role"],
            "url": aide["url"],
            "repere": aide["repere"],
            "configure": configure,
            "champs": champs,
            # Un secret venu de .env n'appartient pas a l'interface : elle ne
            # propose pas de l'oublier, elle ne saurait pas le remettre.
            "oubliable": any(c["source"] == "interface" for c in champs),
            # Kaggle automatique coupe : la carte le dit, au lieu d'accepter des
            # identifiants qui serviraient a d'autres personnes.
            "coupe": raison if nom == "kaggle" else None,
        })
    return {"backends": backends, "backend_automatique": backend_automatique(),
            "backend_carte_ou_internet": backend_carte_ou_internet()}


@app.post("/cles/tester")
async def cles_tester(request: Request):
    exiger_page_du_studio(request)
    exiger_json(request)
    body = await request.json()
    nom = str(body.get("backend", "")).strip().lower()
    if nom not in SANDBOX_HELP:
        raise HTTPException(400, "Backend inconnu")
    if nom == "kaggle":
        raison = contexte_partage(request)
        if raison:
            # Refus AVANT tout appel a Kaggle : des identifiants de tiers ne sont
            # ni essayes ni gardes.
            raise refus_kaggle(raison)
    valeurs = body.get("valeurs") or {}
    attendus = [c["nom"] for c in SANDBOX_HELP[nom]["champs"]]
    fournis = {k: str(valeurs.get(k, "")).strip() for k in attendus}
    manquants = [k for k, v in fournis.items() if not v]
    if manquants:
        raise HTTPException(400, "Champ(s) vide(s) : " + ", ".join(manquants))

    if nom == "modal":
        resultat = verifier_modal(fournis["MODAL_TOKEN_ID"], fournis["MODAL_TOKEN_SECRET"])
    else:
        resultat = verifier_kaggle(fournis["KAGGLE_USERNAME"], fournis["KAGGLE_KEY"])

    if resultat["valide"]:
        for cle, valeur in fournis.items():
            store_key(cle, valeur)
        log.info("identifiants %s enregistres (source interface)", nom)
        deja_env = [k for k in attendus if ENV_SECRETS.get(k)]
        if deja_env:
            resultat["message"] += (
                " Attention : %s vient deja du fichier .env, et c'est cette valeur qui reste utilisee."
                % ", ".join(deja_env)
            )
    configure = modal_configured() if nom == "modal" else kaggle_configured()
    return {"valide": resultat["valide"], "message": resultat["message"],
            "enregistre": resultat["valide"], "configure": configure}


@app.post("/cles/oublier")
async def cles_oublier(request: Request):
    exiger_page_du_studio(request)
    exiger_json(request)
    body = await request.json()
    nom = str(body.get("backend", "")).strip().lower()
    if nom not in SANDBOX_HELP:
        raise HTTPException(400, "Backend inconnu")
    forget_secrets([c["nom"] for c in SANDBOX_HELP[nom]["champs"]])
    configure = modal_configured() if nom == "modal" else kaggle_configured()
    return {"oublie": True, "configure": configure}


CLES_SANDBOX_HTML = """
<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sandbox — vos identifiants</title>
<style>
:root{font-family:system-ui,sans-serif}
body{max-width:820px;margin:32px auto;padding:0 18px;line-height:1.5}
h1{margin-bottom:4px}.sous{opacity:.75;margin-top:0}
.banniere{padding:16px 18px;border-radius:14px;margin:18px 0;border:1px solid #bbb;background:#eef4fb}
.carte{border:1px solid #bbb;border-radius:16px;padding:18px;margin-bottom:16px}
.entete{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.entete h2{margin:0;font-size:1.15rem}
.pastille{font-size:.8rem;border-radius:999px;padding:3px 10px;border:1px solid #999;background:#f1f1f1}
.pastille.verte{background:#e8f6ec;border-color:#7fb98f}
.role{margin:8px 0 14px}.etape{margin:10px 0}
.num{display:inline-block;width:22px;height:22px;line-height:22px;text-align:center;
 border-radius:999px;background:#333;color:#fff;font-size:.78rem;margin-right:7px}
a.bouton,button{font:inherit;padding:9px 14px;border-radius:10px;border:1px solid #666;
 background:#fff;cursor:pointer;text-decoration:none;color:inherit;display:inline-block}
button.primaire{background:#222;color:#fff;border-color:#222}
button[disabled]{opacity:.5;cursor:default}
label{display:block;font-size:.86rem;margin:8px 0 3px 29px}
input{font:inherit;padding:9px 11px;border-radius:10px;border:1px solid #999;
 width:min(420px,100%);box-sizing:border-box;margin-left:29px}
.repere{font-size:.86rem;opacity:.75;margin:6px 0 0 29px}
.resultat{margin-top:10px;font-size:.92rem}.ok{color:#1d6b32}.ko{color:#9b2116}
.pied{margin-top:26px;padding-top:16px;border-top:1px solid #ddd;font-size:.9rem;opacity:.8}
</style></head><body>
<h1>Vos identifiants Sandbox</h1>
<p class="sous">Ces services executent votre code ailleurs que sur votre ordinateur.
Sans eux, tout tourne en local — ce qui suffit dans la plupart des cas.</p>

<div id="banniere" class="banniere">Verification en cours...</div>
<div id="cartes"></div>

<div class="pied">
Chaque valeur est essayee aupres du service avant d'etre gardee : une valeur refusee
n'est jamais enregistree. Elle prend effet tout de suite, sans rien relancer.
<br><a href="/">Retour au Sandbox</a>
</div>

<script>
function element(html){const d=document.createElement("div");d.innerHTML=html.trim();return d.firstChild;}

function carte(b){
  let champs = "";
  b.champs.forEach(c => {
    const venu = c.renseigne ? ' &nbsp;<span style="opacity:.7">actuel : '+c.indice+
      ' ('+(c.source==="env"?"fichier .env":"cette page")+')</span>' : '';
    champs += '<label>'+c.libelle+venu+'</label>'+
              '<input type="password" data-nom="'+c.nom+'" placeholder="Collez ici" autocomplete="off">';
  });
  const oubli = b.oubliable ? '<button class="oublier" style="margin-left:10px">Oublier</button>' : '';
  const c = element(
    '<div class="carte">'+
      '<div class="entete"><h2>'+b.titre+'</h2>'+
        '<span class="pastille'+(b.configure?" verte":"")+'">'+(b.configure?"actif":"pas configure")+'</span>'+
      '</div>'+
      '<p class="role">'+b.role+'</p>'+
      '<div class="etape"><span class="num">1</span>'+
        '<a class="bouton" href="'+b.url+'" target="_blank" rel="noopener">Ouvrir la page officielle</a>'+
        '<div class="repere">'+b.repere+'</div></div>'+
      '<div class="etape"><span class="num">2</span>Collez les valeurs :</div>'+
      champs+
      '<div class="etape" style="margin-top:14px"><span class="num">3</span>'+
        '<button class="primaire verifier">Verifier et enregistrer</button>'+oubli+'</div>'+
      '<div class="resultat"></div>'+
    '</div>');

  const sortie = c.querySelector(".resultat");
  const bouton = c.querySelector(".verifier");
  if(b.coupe){
    c.querySelector(".role").textContent = "Pilotage automatique coupe ici (" + b.coupe + ") : il utiliserait "
      + "les identifiants Kaggle personnels du proprietaire de la machine. Ouvrez Kaggle vous-meme : "
      + "https://www.kaggle.com/code";
    c.querySelectorAll("input").forEach(i => i.disabled = true);
    bouton.disabled = true;
  }
  bouton.addEventListener("click", async () => {
    const valeurs = {};
    let vide = false;
    c.querySelectorAll("input").forEach(i => {
      valeurs[i.dataset.nom] = i.value.trim();
      if(!i.value.trim()) vide = true;
    });
    if(vide){ sortie.className="resultat ko"; sortie.textContent="Remplissez les deux champs."; return; }
    bouton.disabled = true; sortie.className="resultat"; sortie.textContent="Verification aupres du service...";
    try{
      const r = await fetch("/cles/tester", {method:"POST", headers:{"Content-Type":"application/json"},
        body: JSON.stringify({backend: b.nom, valeurs: valeurs})});
      const d = await r.json();
      sortie.className = "resultat " + (d.valide ? "ok" : "ko");
      sortie.textContent = d.message || (d.detail || "Reponse inattendue.");
      if(d.valide){ c.querySelectorAll("input").forEach(i => i.value=""); setTimeout(charger, 600); }
    }catch(e){
      sortie.className="resultat ko"; sortie.textContent="Le Sandbox local n'a pas repondu : "+e;
    }finally{ bouton.disabled = false; }
  });

  const oublier = c.querySelector(".oublier");
  if(oublier){
    oublier.addEventListener("click", async () => {
      oublier.disabled = true;
      try{
        await fetch("/cles/oublier", {method:"POST", headers:{"Content-Type":"application/json"},
          body: JSON.stringify({backend: b.nom})});
        charger();
      }finally{ oublier.disabled = false; }
    });
  }
  return c;
}

async function charger(){
  const d = await (await fetch("/cles/etat")).json();
  const nom = {modal:"Modal, une machine distante", kaggle:"Kaggle", local:"votre ordinateur, isole dans Docker"}[d.backend_automatique];
  document.getElementById("banniere").textContent = "Actuellement, le code envoye au Sandbox s'execute sur : " + nom + "." + (d.backend_carte_ou_internet === "modal" ? " Un code qui demande une carte graphique passe sur la vôtre si elle est libre, sinon chez Modal ; un code qui demande Internet part chez Modal." : "");
  const zone = document.getElementById("cartes");
  zone.innerHTML = "";
  d.backends.forEach(b => zone.appendChild(carte(b)));
}
charger();
</script>
</body></html>
"""


@app.get("/cles", response_class=HTMLResponse)
def cles_page():
    return HTMLResponse(CLES_SANDBOX_HTML)


# --- Page d'essai ------------------------------------------------------------
# Sans elle, brancher Modal ne sert a rien pour qui n'a pas d'assistant de code :
# la seule facon de lancer un calcul est POST /jobs, qui reclame la cle Bearer,
# donc un terminal. La page est servie par ce meme service, publie sur 127.0.0.1
# seulement ; le serveur y depose la cle et le navigateur appelle l'API normale,
# celle qui est deja authentifiee. Aucune route d'execution sans cle n'est ouverte.

CODE_DEMO = """import os
import platform
import socket
from pathlib import Path

print("machine     :", platform.node())
print("systeme     :", platform.platform())
print("processeurs :", os.cpu_count())

total = sum(i * i for i in range(1, 1001))
print("somme des carres 1..1000 =", total, "(attendu 333833500)")

sortie = Path(os.environ["FREE_AI_OUTPUT_DIR"])
sortie.mkdir(parents=True, exist_ok=True)
(sortie / "preuve.txt").write_text(
    "execute sur %s, somme=%d" % (platform.node(), total), encoding="utf-8"
)
print("artefact ecrit : preuve.txt")

try:
    socket.setdefaulttimeout(5)
    socket.create_connection(("1.1.1.1", 443)).close()
    print("reseau      : disponible")
except Exception as exc:
    print("reseau      : bloque (%s)" % type(exc).__name__)
"""

ESSAI_HTML = r"""<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Essai - Sandbox</title>
<style>
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;max-width:900px;
 margin:34px auto;padding:0 18px;line-height:1.55}
h1{font-size:1.5rem;margin-bottom:4px}
.sous{opacity:.8;margin-top:0}
.banniere{padding:14px 16px;border-radius:14px;margin:16px 0;border:1px solid #bbb;background:#eef4fb}
.ligne{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin:14px 0}
select,button{font:inherit;padding:9px 12px;border-radius:10px;border:1px solid #666;background:#fff}
button.primaire{background:#222;color:#fff;border-color:#222;cursor:pointer}
button[disabled]{opacity:.5;cursor:default}
textarea{font:13px ui-monospace,Consolas,monospace;width:100%;box-sizing:border-box;
 height:250px;padding:12px;border-radius:12px;border:1px solid #999}
pre{background:#f6f6f6;border:1px solid #ddd;border-radius:12px;padding:12px;
 overflow-x:auto;white-space:pre-wrap;word-break:break-word}
.ok{color:#1d6b32}.ko{color:#9b2116}
.avert{font-size:.86rem;opacity:.75}
.pied{margin-top:26px;padding-top:16px;border-top:1px solid #ddd;font-size:.9rem;opacity:.8}
</style></head><body>
<h1>Lancer un essai</h1>
<p class="sous">Le meme chemin que celui de l'agent, sans terminal : votre code part sur le
backend choisi, la reponse revient ici.</p>

<div id="banniere" class="banniere">Verification en cours...</div>

<div id="budget" class="banniere">Budget Modal : verification en cours...</div>

<div class="ligne">
  <label for="backend">Ou executer :</label>
  <select id="backend">
    <option value="auto">Automatique</option>
    <option value="modal">Modal - machine distante</option>
    <option value="local">Votre ordinateur, isole dans Docker</option>
    <option value="kaggle">Kaggle</option>
  </select>
  <label><input type="checkbox" id="gpu"> carte graphique</label>
  <button id="lancer" class="primaire">Lancer</button>
</div>
<!-- Cette phrase AFFIRMAIT << La carte graphique n'existe pas sur le backend
     local >>. Faux sur cet ordinateur depuis le 19/09/2026 : la carte y est, le
     bac a sable GPU tourne, et la page Video s'en sert. Releve du proprietaire
     le 20/09 : << affirmation fausse sur ce pc >>, puis << fais en sorte que le
     test soit fait, le client a ou pas de gpu >>. La page VERIFIE donc sur la
     machine (/essai/carte, sonde nvidia-smi reelle) au lieu de decreter. On ne
     DEMANDE a personne : un debutant ne sait pas si son PC a une carte, et
     c'est precisement pour lui que le Studio existe. -->
<p class="avert" id="carte">Carte graphique : verification en cours...</p>

<textarea id="code" spellcheck="false"></textarea>

<div id="etat" class="ligne"></div>
<pre id="sortie" hidden></pre>
<div id="artefacts" class="ligne"></div>

<h2 style="font-size:1.15rem;margin:26px 0 6px">Vos essais</h2>
<div id="essais"><p class="avert">Aucun essai pour l’instant.</p></div>

<div class="pied">Le code part au service local sur 127.0.0.1 ; il ne quitte votre machine
que si vous choisissez un backend distant.
<br><a href="/">Retour au Sandbox</a> &nbsp; <a href="/cles">Brancher Modal ou Kaggle</a></div>

<script>
const CLE = "__CLE__";
const DEMO = "__DEMO__";
const ENTETES = {"Authorization": "Bearer " + CLE, "Content-Type": "application/json"};
const OU = {modal:"Modal (machine distante)", local:"votre ordinateur, isole dans Docker",
            maison:"la carte de votre ordinateur, isolee dans Docker",
            kaggle:"Kaggle", colab:"Colab"};

document.getElementById("code").value = DEMO;

fetch("/etat").then(r => r.json()).then(d => {
  const b = document.getElementById("banniere");
  b.textContent = "En mode automatique, le code s'execute sur : "
    + (OU[d.backend_automatique] || d.backend_automatique) + "." + (d.backend_carte_ou_internet === "modal" ? " Un code qui demande une carte graphique passe sur la vôtre si elle est libre, sinon chez Modal ; un code qui demande Internet part chez Modal." : "");
  if(!d.modal.configure){ b.textContent += " Modal n'est pas branche : rien ne part sur une machine distante."; }
}).catch(() => {
  document.getElementById("banniere").textContent = "Etat non verifiable : le service Sandbox ne repond pas.";
});

// Le code envoye d'ici part sur Modal avec usage="autonome" : il DEPENSE, et
// cette page ne montrait aucun montant, alors que les pages video, chanson et
// dialogue en montrent un. Trouve le 20/09/2026 en validant les trois autres
// dans un navigateur. Meme fonction nommee que sur ces pages, pour que le test
// puisse l'executer dans node au lieu de relire le code.
function budgetTexte(b){
  const reel = (b.usd_reel !== null && b.usd_reel !== undefined
                && b.usd_reel >= b.usd_estime);
  return "Depense sur Modal ce mois-ci " + (reel ? "selon Modal" : "selon le Studio")
    + ", tous usages confondus : " + fr(b.usd, 2) + " $ sur "
    + fr(b.plafond_usd, 2) + " $. " + renouvellementTexte(b) + "Ce que vous lancez ici est compte sur la part du "
    + "Sandbox : " + fr(b.reserve_autonome_usd, 2) + " $ que les pages video, chanson "
    + "et dialogue ne peuvent pas entamer, mais qui se depensent d'ici. "
    // Les 8 % decrivent la METHODE de comptage, pas le total affiche : ce total
    // court sur tout le mois et peut contenir des travaux comptes AVANT la
    // correction des tarifs du 20/09/2026, a des prix trop bas. Mesure faite ce
    // jour-la sur cette page : 1,39 $ estime contre 3,80 $ factures, soit 37 % --
    // annoncer << 8 % >> sur CE nombre-la serait faux de loin.
    + (reel
       ? "Chiffre releve chez Modal le " + dateFr(b.usd_reel_le) + " ; notre estimation locale dit "
         + fr(b.usd_estime, 2) + " $. La methode sous-compte d'environ 8 % (le processeur "
         + "reellement utilise depasse le coeur reserve), et ce total peut contenir des travaux "
         + "comptes avant le " + dateFr(b.prix_releve_le) + ", a des tarifs plus bas."
       : "Modal n'a pas repondu : c'est notre estimation locale. La methode sous-compte "
         + "d'environ 8 %, le processeur reellement utilise depassant le coeur reserve, et ce "
         + "total peut contenir des travaux comptes avant le " + dateFr(b.prix_releve_le)
         + ", a des tarifs plus bas.");
}

fetch("/budget/modal", {headers: ENTETES}).then(r => r.json()).then(d => {
  document.getElementById("budget").textContent = budgetTexte(d);
}).catch(() => {
  document.getElementById("budget").textContent =
    "Budget non verifiable : le service Sandbox ne repond pas.";
});

// La carte de CET ordinateur. La phrase d'avant decretait qu'il n'y en a pas ;
// celle-ci vient d'un nvidia-smi lance a l'instant.
const MODAL_PLUS_VITE = "Sur Modal, la carte consomme l'offre gratuite beaucoup "
  + "plus vite qu'un calcul sur processeur.";

function carteTexte(d){
  const c = (d && d.carte) || {};
  if(!c.vue){
    return "Cet ordinateur n'a pas de carte graphique utilisable par le Studio"
      + (c.motif ? " (" + c.motif + ")" : "")
      + ". Sur « Votre ordinateur », le code tourne sur le processeur. "
      + MODAL_PLUS_VITE;
  }
  return "Cet ordinateur a une carte : " + c.nom
    + (c.libre_mo !== null && c.libre_mo !== undefined
       ? " (" + moFr(c.libre_mo) + " libres sur " + moFr(c.totale_mo, "") + ")" : "")
    + ". La page Vidéo s'en sert pour fabriquer des clips gratuitement. "
    // Depuis le 21/09/2026 cette page s'en sert aussi. La phrase dit la regle
    // exacte, parce qu'une case qui marche << parfois >> sans dire quand est
    // aussi trompeuse qu'une case grisee sans raison.
    + "Cochez « carte graphique » et le code partira dessus, à une condition "
    + "vérifiée au moment du lancement : que personne d'autre ne la tienne. "
    + "Sinon il tourne sur le processeur, et la réponse vous dit laquelle des "
    + "deux a servi. Un calcul déjà en cours n'est jamais arrêté. "
    + MODAL_PLUS_VITE;
}

// La case a ete grisee du 20 au 21/09/2026 parce qu'elle ne faisait rien.
// Elle fait maintenant quelque chose : le code part sur la carte SI elle est
// libre a cet instant, et la fiche du travail dit ou il a tourne et pourquoi.
function accorderLaCase(){
  const case_ = document.getElementById("gpu");
  case_.disabled = false;
  case_.parentElement.title = document.getElementById("backend").value === "local"
    ? "Sur votre carte si elle est libre au moment du lancement ; sinon sur le "
      + "processeur, et la reponse vous dira laquelle."
    : "";
}

document.getElementById("backend").addEventListener("change", accorderLaCase);
accorderLaCase();

fetch("/essai/carte", {headers: ENTETES}).then(r => r.json()).then(d => {
  document.getElementById("carte").textContent = carteTexte(d);
}).catch(() => {
  document.getElementById("carte").textContent =
    "Carte graphique non verifiable : le service Sandbox ne repond pas.";
});

function afficher(d){
  const etat = document.getElementById("etat");
  const sortie = document.getElementById("sortie");
  const ou = OU[d.provider_effective] || d.provider_effective || "backend inconnu";
  // Kaggle ne rend pas de code de sortie : exiger exit_code === 0 affichait en rouge
  // une execution parfaitement reussie.
  const bien = d.status === "succeeded" && (d.exit_code === undefined || d.exit_code === null || d.exit_code === 0);
  etat.className = "ligne " + (bien ? "ok" : "ko");
  let texte = bien ? ("Termine sur " + ou) : ("Statut : " + d.status + " (" + ou + ")");
  if(d.exit_code !== undefined && d.exit_code !== null){ texte += " - code de sortie " + d.exit_code; }
  if(d.status === "needs_configuration"){ texte += ". Ce backend n'est pas branche : voir la page des cles."; }
  if(d.status === "handoff_ready"){ texte += ". Aucun backend automatique disponible : un notebook Colab a ete prepare."; }
  // La raison du placement, quand il y en a une. Sans elle, un repli sur le
  // processeur se lirait comme un lancement sur la carte.
  if(d.placement){ texte += ". " + d.placement; }
  etat.textContent = texte;

  let brut = d.stdout || "";
  if(d.stderr){ brut += "\n--- erreurs ---\n" + d.stderr; }
  if(d.error){ brut += "\n--- service ---\n" + d.error; }
  if(!brut && bien){
    // Kaggle n'expose pas la sortie standard dans la fiche du job : elle arrive
    // dans le fichier .log rapatrie avec les artefacts.
    brut = "Ce backend ne renvoie pas la sortie directement : elle est dans le fichier .log ci-dessous.";
  }
  sortie.hidden = !brut;
  sortie.textContent = brut;

  const arts = document.getElementById("artefacts");
  arts.innerHTML = "";
  (d.artifacts || []).forEach(a => {
    const b = document.createElement("button");
    b.textContent = "Telecharger " + a.name + " (" + a.size + " octets)";
    b.addEventListener("click", async () => {
      const r = await fetch("/artifacts/" + a.id, {headers: {"Authorization": "Bearer " + CLE}});
      const blob = await r.blob();
      const u = URL.createObjectURL(blob);
      const l = document.createElement("a");
      l.href = u; l.download = a.name; l.click();
      URL.revokeObjectURL(u);
    });
    arts.appendChild(b);
  });
}

document.getElementById("lancer").addEventListener("click", async () => {
  const bouton = document.getElementById("lancer");
  const etat = document.getElementById("etat");
  document.getElementById("sortie").hidden = true;
  document.getElementById("artefacts").innerHTML = "";
  bouton.disabled = true;
  etat.className = "ligne";
  etat.textContent = "Envoi...";
  try{
    const r = await fetch("/jobs", {method: "POST", headers: ENTETES, body: JSON.stringify({
      provider: document.getElementById("backend").value,
      code: document.getElementById("code").value,
      title: "Essai depuis la page Sandbox",
      gpu: document.getElementById("gpu").checked,
      internet: false
    })});
    if(!r.ok){
      const refus = await r.json().catch(() => ({}));
      etat.className = "ligne ko";
      etat.textContent = "Le service a refuse la demande (HTTP " + r.status + ")"
        + (typeof refus.detail === "string" ? " : " + refus.detail : ".");
      return;
    }
    let d = await r.json();
    const debut = Date.now();
    while(["queued", "routing", "running"].indexOf(d.status) >= 0){
      etat.textContent = "En cours (" + d.status + ", " + Math.round((Date.now() - debut) / 1000) + " s)...";
      await new Promise(f => setTimeout(f, 2000));
      const q = await fetch("/jobs/" + d.id, {headers: ENTETES});
      d = await q.json();
    }
    afficher(d);
  }catch(e){
    etat.className = "ligne ko";
    etat.textContent = "Le Sandbox local n'a pas repondu : " + e;
  }finally{
    bouton.disabled = false;
    chargerEssais();
  }
});

// --- Vos essais : revoir ou supprimer ce qui a deja tourne (25/09/2026) -----
// « on devrait pouvoir supprimer ... tout ce qui est cree par studio ».
// textContent seulement : la sortie d'un code n'est jamais ecrite en HTML.
const ETATS_ESSAI = {queued:"en attente", routing:"en attente", running:"en cours",
  succeeded:"fini", failed:"échec", cancelled:"arrêté", handoff_ready:"à lancer vous-même",
  needs_configuration:"à configurer"};
function quandEssai(ts){
  if(!ts) return "";
  const d = new Date(ts * 1000), z = n => (n < 10 ? "0" : "") + n;
  return z(d.getDate()) + "/" + z(d.getMonth() + 1) + "/" + d.getFullYear()
    + " " + z(d.getHours()) + ":" + z(d.getMinutes());
}
function boutonSupprimerEssai(t){
  const b = document.createElement("button");
  const sage = t.en_cours ? "⛔ Arrêter et supprimer" : "🗑️ Supprimer";
  b.textContent = sage;
  // Deux clics, comme sur /video : le premier demande, le second efface.
  b.addEventListener("click", async () => {
    if(b.dataset.arme !== "1"){
      b.dataset.arme = "1";
      b.textContent = t.en_cours ? "Confirmer : arrêter et effacer" : "Confirmer : effacer pour de bon";
      setTimeout(() => { b.dataset.arme = ""; b.textContent = sage; }, 5000);
      return;
    }
    b.disabled = true;
    const r = await fetch("/essai/jobs/" + encodeURIComponent(t.id),
                          {method: "DELETE", headers: {"Authorization": "Bearer " + CLE}});
    const d = await r.json().catch(() => ({}));
    if(!r.ok){ b.disabled = false; b.textContent = "✖ " + (d.detail || ("HTTP " + r.status)); return; }
    chargerEssais();
  });
  return b;
}
async function chargerEssais(){
  const boite = document.getElementById("essais");
  let liste = [];
  try{
    const r = await fetch("/essai/derniers", {headers: ENTETES});
    if(!r.ok) return;
    liste = await r.json();
  }catch(e){ return; }
  boite.textContent = "";
  if(!liste.length){
    const p = document.createElement("p");
    p.className = "avert"; p.textContent = "Aucun essai pour l’instant.";
    boite.appendChild(p);
    return;
  }
  for(const t of liste){
    const l = document.createElement("div");
    l.className = "ligne";
    const s = document.createElement("span");
    s.textContent = quandEssai(t.created_at) + " — " + t.libelle + " — "
      + (ETATS_ESSAI[t.status] || t.status) + (t.ou ? " (" + (OU[t.ou] || t.ou) + ")" : "")
      + (t.fichiers ? " — " + t.fichiers + " fichier(s)" : "");
    const voir = document.createElement("button");
    voir.textContent = "Revoir";
    voir.addEventListener("click", async () => {
      const q = await fetch("/jobs/" + encodeURIComponent(t.id), {headers: ENTETES});
      if(q.ok){ afficher(await q.json()); document.getElementById("etat").scrollIntoView({behavior: "smooth"}); }
    });
    l.append(s, voir, boutonSupprimerEssai(t));
    boite.appendChild(l);
  }
}
chargerEssais();
</script>
</body></html>
"""


@app.get("/essai/carte")
def essai_carte(authorization: Optional[str] = Header(default=None)):
    """Cet ordinateur a-t-il une carte graphique ? Mesure, pas decret.

    La page AFFIRMAIT << La carte graphique n'existe pas sur le backend local >>.
    C'etait vrai le jour ou la phrase a ete ecrite, et faux depuis le 19/09/2026
    sur toute machine equipee : la surcouche `docker-compose.gpu.yml` donne la
    carte au gestionnaire ET un deuxieme bac a sable qui sait s'en servir. Un
    debutant lisait donc, sur un PC muni d'une 4090, que sa carte n'existe pas.

    Ce que cette route rend, et qui n'est pas la meme chose :
      - `carte` : le releve REEL de `nvidia-smi` a cette seconde (`vue` faux et
        `motif` rempli sur une machine sans carte -- jamais d'exception) ;
      - `bac_a_sable_gpu` : le deuxieme bac a sable est-il monte ;
      - `utilisee_par_cette_page` : vrai depuis le 21/09/2026 des qu'un bac a
        sable GPU est monte. Ce champ a ete faux du 20 au 21/09, et l'etait
        honnetement : la place qu'un code QUELCONQUE prendrait sur la carte
        n'est pas connue d'avance. Le proprietaire a tranche (REG-1) : on ne
        devine pas ce besoin -- il ne peut pas se mesurer -- on mesure
        l'OCCUPATION a l'instant du lancement. Un code qui deborde quand meme
        est arrete par CUDA en quelques secondes, dans un bac a sable, avec un
        message lisible ; il ne contamine aucun resultat. C'est ce qui separe
        ce cas d'un clip dont la duree n'a pas ete mesuree, ou un chiffre
        suppose se glisserait dans une mesure publiee.
    """
    auth(authorization)
    return {
        "carte": gpu_local.releve(),
        "bac_a_sable_gpu": bool(WORKER_GPU_URL),
        "utilisee_par_cette_page": bool(WORKER_GPU_URL),
        # Vrai = un bac a sable de carte tourne sans etre branche (26/09/2026).
        "carte_debranchee": carte_debranchee(),
    }


@app.get("/essai/derniers")
def essai_derniers(authorization: Optional[str] = Header(default=None)):
    """« Vos essais » : les codes deja lances, a revoir ou a supprimer (25/09/2026)."""
    auth(authorization)
    return derniers.lister_essais(JOBS)


@app.get("/essai", response_class=HTMLResponse)
def essai_page():
    page = ESSAI_HTML.replace("__CLE__", KEY)
    # json.dumps rend un litteral JavaScript valide : guillemets, sauts de ligne et
    # antislashs du code de demonstration sont echappes au lieu d'etre colles tels quels.
    page = page.replace('"__DEMO__"', json.dumps(CODE_DEMO))
    return HTMLResponse(format_fr.avec_formateurs(page))


@app.get("/etat")
def etat(request: Request):
    """Etat reel des backends, sans secret ni authentification, pour que la page
    d'accueil dise ce qui marche au lieu d'annoncer Modal en principal alors
    qu'il est desactive et sans jeton. Ne rend que des booleens et, pour Kaggle,
    la raison d'une coupure."""
    raison = contexte_partage(request)
    return {
        "modal": {"configure": modal_configured(), "autorise": modal_enabled()},
        "local": {"disponible": True},
        "kaggle": {
            "configure": kaggle_configured(),
            "autorise": kaggle_enabled(),
            "automatique_permis": raison is None,
            "raison": raison,
            "acces_manuel": KAGGLE_MANUEL,
        },
        "colab": {"handoff": True},
        "backend_automatique": backend_automatique(),
        "backend_carte_ou_internet": backend_carte_ou_internet(),
    }


@app.get("/budget/modal")
def budget_modal_etat(authorization: Optional[str] = Header(default=None)):
    """Le compteur UNIQUE des depenses Modal, tous usages confondus.

    Les trois pages n'en montrent chacune qu'une tranche -- leur plafond, leur
    compte a elles. Celle-ci rend le total, la part reservee au bac a sable et
    la repartition par usage, qui est le seul endroit ou le quatrieme
    depensier devient visible.

    Authentifiee, comme /depenses/etat et contrairement a /etat : elle rend
    des montants, pas des booleens.

    Depuis le 20/09/2026 elle ne dit plus seulement l'estimation locale : `usd`
    est le plus grand de l'estimation (`usd_estime`) et du releve pris chez
    Modal (`usd_reel`, date dans `usd_reel_le`). Quand Modal ne repond pas,
    `usd_reel` vaut null et tout se passe comme avant, sur le plancher local.
    """
    auth(authorization)
    return budget_modal.lire()


@app.get("/depenses/etat")
def depenses_etat(
    forcer: bool = False,
    cycle: str = "this month",
    authorization: Optional[str] = Header(default=None),
):
    """Ce que Modal facture vraiment, demande a Modal.

    Authentifiee, contrairement a /etat : celle-ci ne rend pas des booleens mais
    des montants d'un compte. Separee de /chanson/etat a dessein : le bandeau du
    budget doit paraitre tout de suite, sans attendre un aller-retour reseau qui
    peut prendre des secondes ou echouer. La page appelle donc cette route
    ensuite, et se contente de l'estimation locale si elle ne repond pas.

    Ne remplace aucun garde-fou : budget_verifier() continue de refuser avant de
    lancer, hors ligne, sur l'estimation locale."""
    auth(authorization)
    return depenses.etat(cycle=cycle, forcer=forcer)


@app.get("/providers")
def providers(request: Request, authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    raison = contexte_partage(request)
    return {
        "default": "auto",
        "automatic_order": ORDRE_AUTO_LOCAL_D_ABORD,
        "automatic_order_gpu_or_internet": ORDRE_AUTO,
        "automatic_order_gpu_without_internet": ORDRE_AUTO_CARTE_D_ICI,
        "modal": {
            "configured": modal_configured(),
            "enabled": modal_enabled(),
            "automatic": True,
            "primary_when_configured": "gpu_or_internet_jobs",
            "gpu_default": os.getenv("MODAL_GPU_DEFAULT", "T4"),
            "job_timeout_seconds": int(os.getenv("MODAL_JOB_TIMEOUT_SECONDS", "300")),
            "idle_timeout_seconds": int(os.getenv("MODAL_IDLE_TIMEOUT_SECONDS", "60")),
            "cleanup_grace_seconds": int(os.getenv("MODAL_CLEANUP_GRACE_SECONDS", "60")),
            "terminate_after_artifacts": True,
            "direct_url": "https://modal.com/",
        },
        "local": {
            "available": True,
            "automatic": True,
            "network": "disabled by worker",
            "timeout_seconds": int(os.getenv("SANDBOX_TIMEOUT_SECONDS", "120")),
        },
        "kaggle": {
            "configured": kaggle_configured(),
            "direct_url": KAGGLE_MANUEL,
            "automatic": raison is None,
            "disabled_reason": raison,
            # Kaggle n'accepte que la science des donnees : auto ne lui envoie
            # que les jobs gpu=true, et seulement si le worker local manque.
            "automatic_only_for": "gpu_jobs",
        },
        "colab": {
            "direct_url": "https://colab.research.google.com/",
            "api_beta_allowlist": True,
            "api_enabled": COLAB_API_ENABLED,
            # Vrai quand la personne a branche un carnet ouvert (/colab/etat).
            "automatic_execution": raison is None and colab_pont.PONT.branche(),
            "automatic_handoff": True,
            "note": "Direct access stays available; an open Colab notebook connected to the Studio runs jobs cell by cell; otherwise auto routing prepares a notebook handoff.",
        },
    }


@app.post("/jobs")
def create_job(req: JobRequest, request: Request, authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    if len(req.code.encode()) > MAX_JOB_CODE:
        raise HTTPException(413, "Code too large")
    raison = contexte_partage(request)
    if req.provider == "kaggle" and raison:
        raise refus_kaggle(raison)
    jid = uuid.uuid4().hex
    job = {
        "id": jid,
        "provider": req.provider,
        "title": req.title,
        "gpu": req.gpu,
        "internet": req.internet,
        "status": "queued",
        "created_at": time.time(),
        "artifacts": [],
    }
    write_job(jid, job)
    if req.provider == "auto":
        threading.Thread(target=run_auto, args=(jid, req.code, req.gpu, req.internet),
                         kwargs={"kaggle_permis": raison is None}, daemon=True).start()
    elif req.provider == "modal":
        threading.Thread(target=run_modal, args=(jid, req.code, req.gpu, req.internet), daemon=True).start()
    elif req.provider == "local":
        threading.Thread(target=run_local, args=(jid, req.code, req.gpu), daemon=True).start()
    elif req.provider == "kaggle":
        threading.Thread(target=run_kaggle, args=(jid, req.code, req.gpu, req.internet), daemon=True).start()
    elif raison is None and colab_pont.PONT.branche():
        threading.Thread(target=run_colab, args=(jid, req.code, req.gpu), daemon=True).start()
    else:
        prepare_colab_handoff(jid, req.code)
    return read_job(jid)


# GET /jobs rendait les 100 fiches les plus recentes EN ENTIER. Le NOMBRE etait
# donc deja borne (depuis l'import du 09/09/2026) ; ce qui ne l'etait pas, c'est
# le POIDS d'une fiche : `stdout`, `stderr` et `code` y sont gardes sans coupe.
# 67 fiches pesaient 203 262 octets le 18/09 (PLAN.md), et rien n'empechait
# quelques journaux bavards de franchir les 2 000 000 d'octets de l'auto-test.
# Correctif du 26/09/2026, compatible : sans parametre, la reponse est la meme
# qu'avant (liste de 100 fiches entieres, la plus recente d'abord). `limite`
# (1 a 100) raccourcit la liste ; `abrege=1` retire les champs sans borne, qui
# restent lisibles fiche par fiche sur GET /jobs/{id}. Le total des fiches sur le
# disque part dans l'en-tete `X-Total-Count` : le corps reste une liste, et
# aucun lecteur existant n'a a changer.
LISTE_TRAVAUX_MAX = 100
# W3 : "provenance" (graphe, empreintes) pèse ~20 ko par travail H3, 2 Mo sur 100 fiches.
CHAMPS_SANS_BORNE = ("stdout", "stderr", "code", "submit_log", "provenance")


def _date_de_fiche(p: Path) -> float:
    # Une fiche effacee entre le parcours et la lecture ne doit pas rendre 500.
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


@app.get("/jobs")
def list_jobs(response: Response,
              authorization: Optional[str] = Header(default=None),
              limite: int = Query(default=LISTE_TRAVAUX_MAX, ge=1, le=LISTE_TRAVAUX_MAX),
              abrege: int = Query(default=0)):
    auth(authorization)
    fiches = sorted(JOBS.glob("*/job.json"), key=_date_de_fiche, reverse=True)
    response.headers["X-Total-Count"] = str(len(fiches))
    out = []
    for p in fiches[:limite]:
        try:
            job = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if abrege and isinstance(job, dict):
            for champ in CHAMPS_SANS_BORNE:
                job.pop(champ, None)
        out.append(job)
    return out


def lien_de_telechargement(usage: str, jid: str) -> str:
    """L'adresse signee du fichier d'un travail fini, ou "" s'il n'en a pas."""
    if usage == "video":
        trouve, cle, jeton, ext = video_fichiers, "video", jeton_video, ".mp4"
    elif usage == "chanson":
        trouve, cle, jeton, ext = chanson_fichiers, "son", jeton_chanson, ".flac"
    else:
        trouve, cle, jeton, ext = dialogue_fichiers, "son", jeton_dialogue, ".wav"
    try:
        if not trouve(jid).get(cle):
            return ""
        nom = derniers.nom_de_fichier(read_job(jid).get("titre") or usage, ext)
    except HTTPException:
        return ""
    signe = jeton(jid)
    if not signe:
        return ""
    # Le fichier telecharge porte le titre du travail, pas « video.mp4 ».
    return "/%s/jobs/%s/fichier?cle=%s&telecharger=1&nom=%s" % (usage, jid, signe, nom)


def _route_derniers(usage: str):
    def derniers_travaux(authorization: Optional[str] = Header(default=None)):
        auth(authorization)
        return derniers.lister(JOBS, usage, lien=lambda jid: lien_de_telechargement(usage, jid))
    return derniers_travaux


def _route_suppression(usage: str):
    def supprimer_travail(jid: str, authorization: Optional[str] = Header(default=None)):
        """Efface un travail de cette page. En cours, il est d'abord arrete par
        la meme route que le bouton d'arret d'urgence, qui dit ce qu'elle a
        vraiment fait selon le fournisseur."""
        auth(authorization)
        if not derniers.id_sur(jid):
            raise HTTPException(404, "Travail inconnu.")
        job = read_job(jid)
        if not derniers.appartient(job, usage):
            raise HTTPException(404, "Ce travail n'est pas de cette page.")
        arret = ""
        if str(job.get("status") or "") in derniers.EN_COURS:
            if usage == "notebooklm":
                # Rien n'arrete un resume chez Google : effacer la fiche
                # laisserait le Studio ecrire un son que personne ne verrait.
                raise HTTPException(409, "Ce résumé est encore en fabrication chez Google : "
                                         "supprimez-le quand il sera fini.")
            arret = arreter_job(jid, authorization).get("detail", "")
        SUPPRIMES.add(jid)
        try:
            effaces = derniers.supprimer(JOBS, ART, usage, jid)
        except LookupError:
            raise HTTPException(404, "Travail inconnu.") from None
        except derniers.TravailEnCours:
            SUPPRIMES.discard(jid)
            raise HTTPException(409, "Ce travail tourne encore : il n'a pas pu être arrêté.") from None
        return {"id": jid, "supprime": True, "arret": arret, "effaces": len(effaces)}
    return supprimer_travail


for _usage in derniers.USAGES:
    app.get("/%s/derniers" % _usage, name="derniers_" + _usage)(_route_derniers(_usage))
    app.delete("/%s/jobs/{jid}" % _usage, name="supprimer_" + _usage)(_route_suppression(_usage))
# Les resumes NotebookLM et le code des pages /essai et d'accueil (25/09/2026).
for _usage in ("notebooklm", "essai"):
    app.delete("/%s/jobs/{jid}" % _usage, name="supprimer_" + _usage)(_route_suppression(_usage))


@app.get("/jobs/{jid}")
def get_job(jid: str, authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    return read_job(jid)


@app.get("/jobs/{jid}/colab-notebook")
def colab_notebook(jid: str, authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    p = JOBS / jid / "free-ai-studio-colab.ipynb"
    if not p.exists():
        raise HTTPException(404, "No Colab notebook")
    return FileResponse(p, media_type="application/x-ipynb+json", filename=p.name)


def arreter_modal(jid: str) -> dict:
    """Termine les Sandbox Modal etiquetees par ce travail. Rend un constat.

    POURQUOI PAR ETIQUETTE, ET NON PAR remote_ref. modal_execute pose
    tags={"free-ai-studio-job": jid} a la CREATION de la machine, alors que
    remote_ref n'est ecrit dans la fiche qu'a la FIN. Le 17/09/2026, un fil est
    reste bloque 2335 s sans jamais atteindre son finally : la fiche n'avait
    donc aucun remote_ref -- et c'est exactement le cas ou l'on veut arreter.
    L'etiquette, elle, existe des la premiere seconde.

    La signature Sandbox.list(*, app_id, tags, client) a ete relevee sur le SDK
    installe (1.5.5) avant d'ecrire ceci : le filtrage par etiquette existe
    reellement, il n'est pas suppose.

    Aucune cle n'est manipulee : apply_stored_secrets() pose les jetons dans
    l'environnement du processus, comme pour depenses.py.
    """
    try:
        import modal
    except Exception as exc:  # noqa: BLE001
        return {"arretees": 0, "detail": f"SDK Modal indisponible : {type(exc).__name__}."}
    apply_stored_secrets()
    if not modal_configured():
        return {"arretees": 0, "detail": "Modal n'est pas branché ici : rien à arrêter."}
    nom = os.getenv("MODAL_APP_NAME", "free-ai-studio-sandbox").strip() or "free-ai-studio-sandbox"
    try:
        app_id = modal.App.lookup(nom, create_if_missing=False).app_id
        boites = list(modal.Sandbox.list(app_id=app_id, tags={"free-ai-studio-job": jid}))
    except Exception as exc:  # noqa: BLE001
        return {"arretees": 0, "detail": f"Modal n'a pas répondu ({type(exc).__name__}) : "
                                         "la machine n'a peut-être pas été arrêtée."}
    if not boites:
        return {"arretees": 0,
                "detail": "Aucune machine ne porte l'étiquette de ce travail chez Modal : "
                          "elle est déjà partie, rien n'est plus facturé."}
    arretees = 0
    for boite in boites:
        try:
            if boite.poll() is None:
                boite.terminate()
                arretees += 1
        except Exception:  # noqa: BLE001
            pass
    return {"arretees": arretees,
            "detail": f"{arretees} machine(s) arrêtée(s) chez Modal."}


# --- Reprendre ce qu'un redemarrage a laisse sans personne derriere lui -----
#
# DECISION DU PROPRIETAIRE, 22/09/2026 : readopter, et non arreter. Le fichier
# est deja paye ; on va le chercher.
#
# Le raisonnement -- quoi faire de quelle fiche, et avec quelle echeance -- est
# dans `reprise.py`, ou il se teste sans reseau. Ici, le branchement.

# Le demarrage peut lancer la reprise : c'est son seul point d'appel en
# production. Coupable par reglage, parce que la suite de tests charge ce module
# des dizaines de fois, chaque fois sur un dossier de travaux different -- une
# reprise qui partirait a chaque chargement ecrirait dans les fiches d'un autre
# test. Les tests appellent `reprendre_les_travaux()` eux-memes : c'est
# precisement ce qu'ils verifient.
REPRISE_AU_DEMARRAGE = os.getenv(
    "SANDBOX_REPRISE_AU_DEMARRAGE", "true").strip().lower() not in ("0", "false", "non")
# Entre deux coups de sonde dans une machine reprise. Quinze secondes : la meme
# cadence que la boucle Kaggle, et un `exec` distant n'est pas gratuit.
REPRISE_ATTENTE_S = float(os.getenv("SANDBOX_REPRISE_ATTENTE_SECONDS", "15"))
# Combien de temps on accepte d'attendre un calcul repris, compte depuis SON
# depart et non depuis la reprise. Le defaut suit la duree de vie d'une machine
# Modal : au-dela, elle n'existe plus, il n'y a plus rien a attendre.
REPRISE_LIMITE_S = float(os.getenv("SANDBOX_REPRISE_LIMITE_SECONDS", "3600"))

_MANIFESTE = ("import json,os; r='/tmp/free_ai_output'; "
              "print(json.dumps([os.path.join(dp,f) for dp,_,fs in os.walk(r) for f in fs]))")


def boites_du_travail(jid: str):
    """Les machines Modal etiquetees par ce travail.

    Rend une LISTE quand Modal a repondu -- vide si plus rien ne porte cette
    etiquette -- et None quand on n'a pas pu lui demander. La distinction n'est
    pas cosmetique : une liste vide fait conclure que la machine est partie et
    ferme le travail en echec, alors que None doit laisser la fiche tranquille.
    Un sondeur separe << pas ENCORE >> de << JAMAIS >>, et c'est ici la
    difference entre un travail perdu et un travail qu'on n'a pas su joindre.
    """
    try:
        import modal
    except Exception:  # noqa: BLE001
        return None
    apply_stored_secrets()
    if not modal_configured():
        return None
    nom = os.getenv("MODAL_APP_NAME", "free-ai-studio-sandbox").strip() or "free-ai-studio-sandbox"
    try:
        app_id = modal.App.lookup(nom, create_if_missing=False).app_id
        return list(modal.Sandbox.list(app_id=app_id, tags={"free-ai-studio-job": jid}))
    except Exception:  # noqa: BLE001
        return None


def processus_du_travail(boite) -> Optional[str]:
    """Le calcul du client tourne-t-il encore DANS la machine ?

    On ne demande pas a la machine : elle est creee avec `sleep` pour
    entrypoint, donc elle survit au calcul et `poll()` ne repondrait pas a la
    question. On cherche le processus. Rend la sortie de `pgrep`, ou None si la
    sonde elle-meme n'a pas repondu -- et None ne vaut pas << termine >>.
    """
    try:
        p = boite.exec("sh", "-c", "pgrep -f free_ai_job.py || true", timeout=30)
        p.wait()
        return p.stdout.read() or ""
    except Exception:  # noqa: BLE001
        return None


def ramasser_la_boite(boite, jid: str) -> list:
    """Descend ce que le calcul a laisse dans /tmp/free_ai_output.

    Meme chemin et meme nommage que `modal_execute`, pour qu'un fichier repris
    soit indiscernable d'un fichier rendu du premier coup.
    """
    local_out = JOBS / jid / "modal-output"
    local_out.mkdir(parents=True, exist_ok=True)
    try:
        mp = boite.exec("python", "-c", _MANIFESTE, timeout=30)
        mp.wait()
        chemins = json.loads(mp.stdout.read() or "[]")
    except Exception:  # noqa: BLE001
        chemins = []
    arts: list = []
    for idx, distant in enumerate(chemins[:1000]):
        try:
            rel = str(distant).removeprefix("/tmp/free_ai_output/")
            cible = local_out / ("%04d-%s" % (idx, clean_name(rel.replace("/", "__"))))
            boite.filesystem.copy_to_local(str(distant), cible)
            arts.append(add_artifact(jid, cible, "modal"))
        except Exception as exc:  # noqa: BLE001
            arts.append({"name": str(distant), "source": "modal", "skipped": True,
                         "reason": str(exc)[:300]})
    return arts


def _clore_par_ramassage(jid: str, boite) -> bool:
    """Ramasse, puis ecrit la fin. Rend True si un fichier est revenu.

    Le statut se DEDUIT de ce qu'on a ramasse, il ne se decide pas. Une machine
    vide ne devient pas un succes parce qu'on l'a retrouvee : on ne sait pas ce
    qui s'y est passe pendant notre absence, et le dire serait fabriquer un
    resultat.
    """
    arts = ramasser_la_boite(boite, jid)
    utiles = [a for a in arts if not a.get("skipped")]
    if not utiles:
        terminer_en_echec(jid, (
            "Reprise apres redemarrage : la machine a ete retrouvee, mais elle "
            "ne contenait aucun fichier. Ce qui s'y est passe pendant l'absence "
            "du Studio n'est pas connu."))
        return False
    job = read_job(jid)
    job.update({"status": "succeeded", "finished_at": time.time(),
                "artifacts": arts, "repris_apres_redemarrage": True})
    write_job(jid, job)
    return True


def _attendre_puis_ramasser(jid: str, boite, echeance: float) -> None:
    """Le fil de reprise d'un calcul qui tournait encore.

    Son echeance vient du DEPART du travail, pas de la reprise : offrir une
    horloge neuve a un travail deja vieux le ferait patienter pour rien. C'est
    la lecon du travail Kaggle reste << en cours >> 318 h.
    """
    while time.time() < echeance:
        if reprise.travail_fini_dans_la_boite(processus_du_travail(boite)):
            _clore_par_ramassage(jid, boite)
            return
        time.sleep(REPRISE_ATTENTE_S)
    terminer_en_echec(jid, (
        "Reprise apres redemarrage : le calcul tournait encore, et son delai "
        "d'origine est echu. Le Studio cesse d'attendre."))


def reprendre_les_travaux() -> dict:
    """Passe les fiches en revue et rend un constat chiffre.

    Ne touche jamais une fiche close, et ne promet jamais plus que ce qui est
    fait : `non_mesures` compte les travaux qu'on n'a pas su joindre, et ceux-la
    restent exactement comme ils etaient.
    """
    constat = {"repris": 0, "attendus": 0, "orphelins": 0,
               "non_mesures": 0, "laisses": 0}
    try:
        dossiers = sorted(p for p in JOBS.iterdir() if p.is_dir())
    except OSError:
        return constat
    for d in dossiers:
        jid = d.name
        try:
            fiche = read_job(jid)
        except Exception:  # noqa: BLE001
            continue
        quoi = reprise.que_faire(fiche)
        if quoi == reprise.RIEN:
            constat["laisses"] += 1
            continue
        if quoi == reprise.ORPHELIN:
            terminer_en_echec(jid, (
                "Reprise apres redemarrage : ce travail n'a plus personne "
                "derriere lui et rien ne permet de le retrouver. Il tournait "
                "sur cet ordinateur, ou bien il est parti sans laisser de "
                "reference."))
            constat["orphelins"] += 1
            continue
        if quoi == reprise.REPRENDRE_KAGGLE:
            limite = float(fiche.get("kaggle_limite_s")
                           or os.getenv("KAGGLE_JOB_TIMEOUT_SECONDS", "3600"))
            if reprise.echeance_depassee(fiche, limite=limite,
                                         marge=KAGGLE_MARGE_S,
                                         maintenant=time.time()):
                terminer_en_echec(jid, (
                    "Reprise après redémarrage : le délai d'origine de ce "
                    "travail Kaggle est échu depuis longtemps. Kaggle a arrêté "
                    "le notebook lui-même à l'échéance du -t qu'il avait reçu ; "
                    "seule la fiche disait encore « en cours »."))
                constat["orphelins"] += 1
            else:
                threading.Thread(target=run_kaggle_reprise, args=(jid,),
                                 name="reprise-kaggle-%s" % jid[:8],
                                 daemon=True).start()
                constat["attendus"] += 1
            continue
        # Modal.
        boites = boites_du_travail(jid)
        if boites is None:
            constat["non_mesures"] += 1
            continue
        if not boites:
            terminer_en_echec(jid, (
                "Reprise apres redemarrage : plus aucune machine ne porte "
                "l'etiquette de ce travail chez Modal. Elle s'est arretee "
                "pendant l'absence du Studio, et ce qu'elle a produit n'est "
                "plus accessible. Rien n'est plus facture."))
            constat["orphelins"] += 1
            continue
        boite = boites[0]
        if reprise.travail_fini_dans_la_boite(processus_du_travail(boite)):
            if _clore_par_ramassage(jid, boite):
                constat["repris"] += 1
            else:
                constat["orphelins"] += 1
            continue
        echeance = reprise.depart(fiche) + REPRISE_LIMITE_S
        threading.Thread(target=_attendre_puis_ramasser,
                         args=(jid, boite, echeance),
                         name="reprise-modal-%s" % jid[:8], daemon=True).start()
        constat["attendus"] += 1
    return constat


def run_kaggle_reprise(jid: str) -> None:
    """Reprend l'attente d'un notebook Kaggle deja pousse.

    On ne repousse RIEN : le notebook est chez Kaggle depuis le depart, et le
    relancer en ferait tourner deux sur le quota de l'utilisateur. On se
    contente de reprendre la surveillance, avec l'echeance d'origine.
    """
    fiche = read_job(jid)
    ref = str(fiche.get("remote_ref") or "").strip()
    if not ref:
        return
    limite = float(fiche.get("kaggle_limite_s")
                   or os.getenv("KAGGLE_JOB_TIMEOUT_SECONDS", "3600"))
    echeance = reprise.echeance_kaggle(fiche, limite=limite, marge=KAGGLE_MARGE_S)
    attendre_kaggle(jid, ref, echeance, limite)


def reprise_au_demarrage() -> dict:
    """Lance la reprise et ECRIT son constat au journal, toujours.

    Le constat etait calcule, rendu, puis jete par le fil qui l'appelait.
    Mesure le 22/09/2026 au premier redeploiement reel : le temoin Kaggle de
    318 h s'est bien ferme, sa fiche porte son motif, et le journal du
    gestionnaire ne disait rien. Une reprise qui ne trouve rien et une reprise
    qui n'a pas tourne rendaient donc le MEME silence -- et un fil daemon qui
    leve meurt sans un mot, ce qui ressemble trait pour trait a << il n'y
    avait rien a faire >>. Un sondeur separe << pas ENCORE >> de << JAMAIS >> ;
    un journal muet ne separe rien.

    Les cinq compteurs sont ecrits meme a zero : un zero est une reponse, et
    c'est celle qu'on lit les bons jours.
    """
    try:
        constat = reprendre_les_travaux()
    except Exception as exc:  # noqa: BLE001
        log.exception("Reprise au demarrage : elle a ECHOUE (%s). Les fiches "
                      "n'ont pas ete revues ; aucune n'a ete touchee.",
                      type(exc).__name__)
        return {"echec": type(exc).__name__}
    log.info("Reprise au demarrage : %d repris, %d attendus, %d orphelins, "
             "%d non mesures, %d laisses.",
             constat["repris"], constat["attendus"], constat["orphelins"],
             constat["non_mesures"], constat["laisses"])
    return constat


if REPRISE_AU_DEMARRAGE:
    # Dans un fil, meme regle que le compteur Modal plus haut : le demarrage
    # n'attend jamais un service distant.
    threading.Thread(target=reprise_au_demarrage, name="reprise-travaux",
                     daemon=True).start()
    # La session NotebookLM s'entretient seule : sans cela Google la perime et
    # la personne devrait se reconnecter (25/09/2026). Meme drapeau : les tests
    # ne lancent pas ce fil.
    threading.Thread(target=notebooklm_pont.entretenir_sans_fin, name="entretien-notebooklm",
                     daemon=True).start()


def arreter_maison(jid: str, url: Optional[str] = None) -> dict:
    """Arrete le calcul sur la carte de cet ordinateur (24/09).

    Le bac a sable de la carte tue le script et tout ce qu'il a lance : la
    memoire de la carte est rendue. Un arret arrive avant le calcul est retenu
    la-bas, et le calcul ne part pas.
    """
    url = url or WORKER_GPU_URL
    if not url:
        return {"arretees": 0,
                "detail": "Aucun bac à sable sur la carte de cet ordinateur : rien à arrêter."}
    try:
        with httpx.Client(timeout=15) as c:
            r = c.post(url + "/stop", headers={"Authorization": f"Bearer {WORKER_KEY}"},
                       json={"job_id": jid})
            r.raise_for_status()
            reponse = r.json()
    except Exception as exc:  # noqa: BLE001 -- l'echec de l'arret se DIT
        return {"arretees": 0,
                "detail": "Le calcul sur la carte de cet ordinateur n'a pas pu être arrêté "
                          f"({type(exc).__name__}) : il continue jusqu'à sa fin."}
    if reponse.get("en_cours"):
        return {"arretees": 1,
                "detail": "Le calcul sur la carte de cet ordinateur est arrêté : la carte est libérée."}
    return {"arretees": 0,
            "detail": "Le calcul n'avait pas encore commencé sur la carte de cet ordinateur : "
                      "il ne partira pas."}


@app.post("/jobs/{jid}/arreter")
def arreter_job(jid: str, authorization: Optional[str] = Header(default=None)):
    """Arret d'urgence d'un travail en cours.

    NE JAMAIS PROMETTRE PLUS QUE CE QUI EST FAIT. Le geste n'est pas le meme
    selon le fournisseur, et la reponse le dit mot pour mot :

    - Modal : la machine est reellement terminee (par etiquette). La facturation
      s'arrete.
    - Kaggle : il n'existe AUCUNE annulation. La CLI 2.2.4 n'a pas de commande
      pour ca, et l'API (cancel_kernel_session) reclame un numero de session
      qu'aucune reponse de l'envoi ni de l'etat ne donne (constat du 15/09,
      PLAN.md). Le Studio cesse donc d'attendre, et Kaggle arrete le notebook
      lui-meme a l'echeance du -t qu'il a recu. Le quota court jusque-la.
    - Local / Colab : rien a arreter a distance.

    ET DANS TOUS LES CAS, ON ECRIT LA FIN. C'est la lecon du 17/09 : un fil
    coince n'ecrit jamais son etat terminal, et la fiche reste << running >>
    pour toujours -- l'interface montre alors un travail qui n'existe plus.
    """
    auth(authorization)
    job = read_job(jid)
    statut = job.get("status")
    if statut not in ("queued", "running", "preparing", "submitting"):
        return {"id": jid, "status": statut, "deja_termine": True,
                "detail": "Ce travail est déjà terminé : rien n'a été arrêté."}

    fournisseur = (job.get("provider_effective") or job.get("provider") or "").strip()
    if fournisseur == "modal":
        constat = arreter_modal(jid)
    elif fournisseur == "kaggle":
        constat = {"arretees": 0,
                   "detail": "Kaggle n'a pas d'annulation : le Studio cesse d'attendre, "
                             "mais le notebook tourne jusqu'à l'échéance que Kaggle applique "
                             "lui-même, et votre quota court jusque-là."}
    elif fournisseur == "maison" and job.get("attente_carte"):
        # Encore dans la file de la carte : rien n'a tourné. La fiche passe
        # « annulé » plus bas, et l'attente le relit tout de suite.
        constat = {"arretees": 0,
                   "detail": "Le calcul attendait la carte de cet ordinateur : il ne partira pas."}
    elif fournisseur == "maison":
        constat = arreter_maison(jid, {"comfy": WORKER_COMFY_URL,
                                       "chanson": url_chanson()}.get(job.get("machine") or ""))
    elif fournisseur == "colab":
        # Le fil du travail relit cette marque a chaque suivi (toutes les
        # colab_pont.SUIVI_S secondes) et tue le calcul dans le carnet.
        constat = {"arretees": 1 if colab_pont.PONT.branche() else 0,
                   "detail": ("Le calcul dans votre carnet Colab est tué à la prochaine vérification, "
                              "dans %d s au plus. Le carnet reste ouvert." % int(colab_pont.SUIVI_S))
                   if colab_pont.PONT.branche() else
                   "Le carnet Colab n'est plus branché : rien à arrêter depuis le Studio."}
    else:
        constat = {"arretees": 0,
                   "detail": f"Rien à arrêter à distance pour « {fournisseur or 'inconnu'} »."}

    with FICHE_ARRET_VERROU:   # jamais entre la lecture et l'écriture d'une attente de la carte
        job = read_job(jid)
        job.update({
            "status": "cancelled",
            "finished_at": time.time(),
            "arret_demande": True,
            # arret_detail vit dans une cle QUE PERSONNE D'AUTRE N'ECRIT. La fin de
            # travail reecrit status et error ; le 17/09 elle a ainsi detruit le
            # compte-rendu de cette route, et je n'ai plus pu dire si le bouton
            # avait termine une machine ou si elle etait morte seule.
            "arret_detail": constat["detail"],
            "error": "Arrêt demandé depuis le Studio. " + constat["detail"],
        })
        write_job(jid, job)
    file_carte.reveiller()
    return {"id": jid, "status": "cancelled", "deja_termine": False,
            "arretees": constat["arretees"], "detail": constat["detail"]}


@app.post("/jobs/{jid}/artifacts")
async def upload_job_artifact(jid: str, file: UploadFile = File(...), authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    read_job(jid)
    name = clean_name(file.filename or "artifact.bin")
    tmp = JOBS / jid / ("upload-" + uuid.uuid4().hex + "-" + name)
    size = 0
    with tmp.open("wb") as f:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_UPLOAD:
                tmp.unlink(missing_ok=True)
                raise HTTPException(413, "Artifact too large")
            f.write(chunk)
    info = add_artifact(jid, tmp, "user-import")
    tmp.unlink(missing_ok=True)
    job = read_job(jid)
    job.setdefault("artifacts", []).append(info)
    write_job(jid, job)
    return info


@app.get("/artifacts")
def list_artifacts(authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    out = []
    for p in sorted(ART.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except Exception:
            pass
    return out


@app.get("/artifacts/{aid}")
def download_artifact(aid: str, authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    m = ART / f"{aid}.json"
    if not m.exists():
        raise HTTPException(404, "Unknown artifact")
    info = json.loads(m.read_text(encoding="utf-8"))
    p = ART / info["path"]
    if not p.exists() or p.is_symlink():
        raise HTTPException(404, "Missing artifact")
    return FileResponse(p, filename=info["name"], media_type="application/octet-stream")


# --- Video --------------------------------------------------------------------
# Seule fonction du Studio qui loue une carte graphique a la minute : elle a donc
# son compteur, son plafond, et un refus AVANT de lancer plutot qu'une facture
# apres coup. Le detail (modeles, prix, script envoye au GPU) est dans video.py.

# Bibliotheques installees une fois pour toutes dans l'image Modal : sans cela,
# chaque clip retelechargerait PyTorch pendant que la carte tourne a vide.
VIDEO_PAQUETS = (
    "torch", "torchvision", "diffusers>=0.35.0", "transformers", "accelerate",
    "sentencepiece", "protobuf", "ftfy", "imageio", "imageio-ffmpeg", "pillow",
)


def jeton_video(jid: str) -> str:
    """Laissez-passer pour UN fichier, a mettre dans une adresse sans danger.

    La balise <video> du navigateur ne sait pas envoyer d'en-tete : la
    permission doit donc voyager dans l'adresse. Y mettre la cle maitresse
    serait une faute -- une adresse se recopie, se retrouve dans l'historique du
    navigateur, dans un journal, dans un message ; celui qui la lit peut alors
    lancer n'importe quel calcul sur le compte Modal de l'utilisateur. Ce jeton
    n'ouvre qu'un seul fichier, en lecture, et ne dit rien de la cle qui l'a
    fabrique.
    """
    if not KEY:
        return ""
    return hmac.new(KEY.encode(), ("video:" + jid).encode(), hashlib.sha256).hexdigest()[:32]


def video_fichiers(jid: str) -> dict:
    """Retrouve la video et son resume parmi les artefacts du travail."""
    trouve = {}
    for art in read_job(jid).get("artifacts", []):
        nom = str(art.get("name", ""))
        if art.get("skipped") or not art.get("id"):
            continue
        if nom.endswith("video.mp4"):
            trouve["video"] = art
        elif nom.endswith("resume.json"):
            trouve["resume"] = art
    return trouve


def run_video(jid: str, code: str, gpu_type: str, ou: str):
    """Lance le clip, puis encaisse le temps de carte reellement consomme.

    Le temps est encaisse meme si le calcul echoue : une carte louee qui plante
    a la derniere minute a quand meme ete louee. Ne compter que les reussites
    donnerait un compteur menteur, donc un plafond qui ne tient pas.
    """
    debut = time.time()
    job = read_job(jid)
    job.update({"status": "running", "started_at": debut, "provider_effective": ou})
    write_job(jid, job)
    try:
        if ou == "maison":
            # La carte de cet ordinateur. Rien a encaisser : elle ne facture
            # rien. Le `finally` plus bas ne compte que la location, et c'est
            # pourquoi il teste `ou == "modal"` et non l'inverse.
            finish_execution(jid, "maison", maison_execute(jid, code))
            job = read_job(jid)
            if job.get("status") == "failed":
                # Qui tenait la carte A LA SECONDE de l'echec : relu plus tard,
                # a l'affichage, le voisin serait peut-etre deja parti.
                job["voisins_a_l_echec"] = gpu_local.voisins()
                write_job(jid, job)
            return
        if ou == "kaggle":
            # Kaggle ne facture rien : pas de compteur, mais un GPU plus petit et
            # un modele a retelecharger a chaque fois.
            run_kaggle(jid, code, True, True)
            return
        if ou == "colab":
            # Le carnet de la personne : rien a encaisser non plus. Sans carte
            # dans le carnet, l'echec dit quel menu ouvrir.
            finish_execution(jid, "colab", colab_execute(jid, code, True, video.DUREE_MAX_S))
            return
        donnees = modal_execute(
            jid, code, True, True,
            gpu_type=gpu_type,
            timeout_s=video.DUREE_MAX_S,
            memory_mb=int(os.getenv("VIDEO_MEMORY_MB", "16384")),
            paquets=VIDEO_PAQUETS,
            apt=("ffmpeg",),
            volume=video.VOLUME_MODELES,
            # Compte par video.budget_verifier()/budget_consommer(), juste
            # au-dessus et juste en dessous : pas deux fois.
            usage=None,
        )
        finish_execution(jid, "modal", donnees)
    except BackendUnavailable as exc:
        terminer_en_echec(jid, str(exc)[:1000])
    finally:
        if ou == "modal":
            reste = video.budget_consommer(gpu_type, time.time() - debut, cle=jid)
            job = read_job(jid)
            job["budget"] = reste
            write_job(jid, job)


# Ou ce bac a sable repondrait S'IL tournait sans avoir ete branche
# (SP-CARTE-DEBRANCHEE-AU-REDEMARRAGE, 26/09/2026). Un `docker compose up -d`
# sans la surcouche recree le gestionnaire SANS `SANDBOX_WORKER_GPU_URL`, mais
# laisse `sandbox-worker-gpu` debout sur le reseau `sandbox-internal` : le
# Studio disait alors calmement << pas de carte >> et louait chaque clip
# (0,24 $ mesure le 22/09). Posee par docker-compose.yml, donc presente meme
# sans surcouche ; vide (tests, service lance hors conteneur) = controle
# eteint, rendu `None` et jamais << faux >>. Le signal choisi est le /health
# public du bac a sable, sans cle et sans socket Docker : le nom du service ne
# se resout sur ce reseau que si le conteneur existe.
WORKER_GPU_CONNU = os.getenv("SANDBOX_WORKER_GPU_CONNU", "").rstrip("/")
DEBRANCHEE_CACHE_S = 30
_debranchee: dict = {"le": 0.0, "vu": None}
PHRASE_CARTE_DEBRANCHEE = (
    "Une carte graphique est prête à côté du Studio (sandbox-worker-gpu répond), "
    "mais le Studio a été relancé sans elle : chaque clip part chez le loueur et se paie. "
    "Fermez le Studio et relancez-le par demarrer.cmd (ou ./start.sh), "
    "qui rebranche la carte.")


def carte_debranchee(maintenant: Optional[float] = None) -> Optional[bool]:
    """Un bac a sable de la carte tourne-t-il sans que ce gestionnaire le sache ?

    `False` quand la carte est branchee (rien a chercher), `None` quand le
    controle est eteint (`SANDBOX_WORKER_GPU_CONNU` vide), sinon la reponse du
    /health connu -- gardee 30 s pour que /health, que le conteneur interroge
    lui-meme, ne fasse pas un appel reseau a chaque coup. Une panne de nom ou
    de connexion = pas de bac a sable = `False` : c'est le cas de toute machine
    sans carte, le plus courant."""
    if WORKER_GPU_URL:
        return False
    if not WORKER_GPU_CONNU:
        return None
    t = time.time() if maintenant is None else maintenant
    if _debranchee["vu"] is not None and t - _debranchee["le"] < DEBRANCHEE_CACHE_S:
        return _debranchee["vu"]
    try:
        with httpx.Client(timeout=1.5) as c:
            vu = c.get(WORKER_GPU_CONNU + "/health").json().get("ok") is True
    except Exception:
        vu = False
    _debranchee.update(le=t, vu=vu)
    return vu


def maison_prete() -> tuple[bool, str, bool]:
    """Le bac a sable de la carte a-t-il de quoi travailler, a cette seconde ?

    Il repond sur /health, qui dit aussi si les 34 Go de poids sont la. Ce
    detour vaut son appel : sans les poids, un clip routé << maison >>
    s'arrêterait au bout de dix minutes au lieu de partir tout de suite chez le
    loueur. Une demi-seconde d'attente contre dix minutes perdues.

    Rend trois choses, et la troisieme est nouvelle (20/09) : *est-ce que ca
    s'arrange tout seul ?* Une carte absente ne s'arrange pas -- le clip part
    chez le loueur, point. Des poids manquants, si : on LANCE le telechargement
    ici meme, et le client choisit d'attendre ou de payer. C'est la regle posee
    par le proprietaire -- << si on supprime, l'usage de la ressource demandee
    demarre par son telechargement >> -- et c'est ce qui rend le vidage de
    `scripts/ressources.*` sans danger."""
    if not WORKER_GPU_URL:
        # Meme verdict (le clip part chez le loueur), mais plus muet : la
        # phrase calme ne sert qu'a une machine VRAIMENT sans carte.
        if carte_debranchee():
            return False, PHRASE_CARTE_DEBRANCHEE, False
        return False, "Cet ordinateur n'a pas de carte branchee au Studio", False
    try:
        with httpx.Client(timeout=2.0) as c:
            etat = c.get(WORKER_GPU_URL + "/health").json()
    except Exception as exc:
        return False, "Le bac a sable de la carte ne repond pas (%s)" % type(exc).__name__, False
    if etat.get("poids_presents") is False:
        # Demarre, ou continue : `demarrer()` ne relance rien s'il tourne deja.
        e = poids_video.demarrer()
        if e["possible"]:
            return False, poids_video.phrase(e), True
        # Le decideur ne voit pas le cache (surcouche GPU incomplete) : on ne
        # peut pas telecharger a la place du client, on lui rend la commande.
        return False, ("Les 34 Go du modele video ne sont pas encore telecharges sur cet "
                       "ordinateur. Une seule fois, dans le dossier du Studio : "
                       + video.commande_telechargement()), False
    return True, "", False


def chanson_maison_prete() -> tuple[bool, str]:
    """Le bac a sable de la carte peut-il faire une chanson, a cette seconde ?

    Les memes questions que `maison_prete()` pour la video, sans le
    telechargement automatique (pas encore ecrit pour YuE2) : une carte
    branchee, un bac a sable qui repond ET qui a les bibliotheques de YuE2,
    les poids epingles deja dans le cache. Tout << non >> envoie la chanson
    chez le loueur, avec la raison ecrite dans sa fiche (26/09/2026)."""
    if not url_chanson():
        if carte_debranchee():
            return False, PHRASE_CARTE_DEBRANCHEE
        return False, "Cet ordinateur n'a pas de carte branchée au Studio."
    try:
        with httpx.Client(timeout=2.0) as c:
            etat = c.get(url_chanson() + "/health").json()
    except Exception as exc:
        return False, "Le bac à sable de la carte ne répond pas (%s)." % type(exc).__name__
    if etat.get("yue2") is not True:
        return False, ("Le bac à sable de la carte n'a pas les bibliothèques du modèle de "
                       "chanson (YuE2) : son image ne les installe pas encore.")
    return chanson_maison.poids_presents()


def decider_ou_fabriquer(plan: dict, loueur: str, payload: dict) -> dict:
    """Ou ce clip se fabrique : la carte d'ici, ou la machine louee choisie.

    Trois choses arrivent de la page et n'ont rien a faire dans le module de
    decision, qui doit rester jugeable sans service autour :
      - `ou_calculer` : le reglage, quand le client vient de le changer dans la
        boite de dialogue sans le rendre permanent ;
      - `attendre` : le client a repondu << j'attends >> a une carte prise ; la
        demande revient ici avec cette marque et se comporte comme
        << toujours a la maison >>, c'est-a-dire qu'elle attend la carte ;
      - l'absence de bac a sable GPU : sans la surcouche compose, il n'y a rien
        a router, et la question ne se pose meme pas.
    """
    prete, motif, ca_s_arrange = maison_prete()
    if not prete and ca_s_arrange:
        # Les poids se telechargent MAINTENANT, parce que ce clip les demande.
        # Meme boite que pour une carte prise, et pour la meme raison : ce n'est
        # pas une panne, c'est une attente dont le client connait le prix. La
        # page relance toute seule toutes les 30 s ; quand les 34 Go sont la,
        # le clip part ici et ne coute rien.
        prix = video.prix_estime(plan["qualite"], plan["duree"])
        attendre = bool(payload.get("attendre"))
        return {
            "ou": ou_calculer.ATTENTE if attendre else ou_calculer.ON_DEMANDE,
            "reglage": ou_calculer.TOUJOURS_MAISON if attendre else ou_calculer.reglage_lu(),
            "titre": "Le modèle vidéo se télécharge",
            "pourquoi": motif + (
                " Attendre ne coûte rien ; louer chez %s coûte %s."
                % (loueur.capitalize(),
                   ("environ " + format_fr.en_dollars(prix, 3)) if prix is not None
                   else "ce que la page affiche")),
            "besoin_mo": None,
            "carte": {"vue": False, "motif": motif},
            "prix_estime_usd": prix,
            "sorties": [ou_calculer.ATTENTE, ou_calculer.MODAL, "annuler"],
        }
    reglage_demande = (ou_calculer.TOUJOURS_MAISON if payload.get("attendre")
                       else str(payload.get("ou_calculer") or "").strip()
                       or ou_calculer.reglage_lu())
    if not prete and reglage_demande == ou_calculer.TOUJOURS_MAISON:
        # << Toujours a la maison >> promet que rien ne part sans accord. Jusqu'au
        # 23/09/2026 ce chemin louait quand meme, avant meme de lire le reglage.
        # Rien ne part : le client choisit entre louer et annuler. Sans carte
        # (le cas de la plupart des clients), le reglage par defaut << maison si
        # libre >> ne passe pas ici et le clip part chez le loueur, prix dit.
        prix = video.prix_estime(plan["qualite"], plan["duree"])
        return {
            "ou": ou_calculer.ON_DEMANDE,
            "reglage": ou_calculer.TOUJOURS_MAISON,
            "titre": "Votre carte ne répond pas",
            "pourquoi": ("%s. Vous avez réglé « toujours à la maison » : rien n'est "
                         "parti, rien n'est facturé. Relancez le Studio pour réveiller "
                         "la carte, ou louez chez %s." % (motif, loueur.capitalize())),
            "besoin_mo": None,
            "carte": {"vue": False, "motif": motif},
            "prix_estime_usd": prix,
            "sorties": [ou_calculer.MODAL, "annuler"],
        }
    if not prete:
        return {
            "ou": ou_calculer.MODAL,
            "reglage": ou_calculer.TOUJOURS_MODAL,
            "pourquoi": "%s : le clip part chez %s." % (motif, loueur.capitalize()),
            "besoin_mo": None,
            "carte": {"vue": False, "motif": motif},
            "prix_estime_usd": video.prix_estime(plan["qualite"], plan["duree"]),
            "sorties": [],
        }
    reglage = str(payload.get("ou_calculer") or "").strip() or None
    if payload.get("attendre"):
        # << J'attends >> vaut, pour CETTE demande seulement, le reglage le plus
        # ferme : on reste sur la carte d'ici, quoi qu'il en coute en minutes.
        reglage = ou_calculer.TOUJOURS_MAISON
    return ou_calculer.decider(
        plan["resume_public"],
        video.images_maison(plan["duree"]),
        prix_estime_usd=video.prix_estime(plan["qualite"], plan["duree"]),
        reglage=reglage,
        loueur=loueur.capitalize(),
        # Une duree que le loueur ne sait pas faire ne doit jamais lui etre
        # proposee : elle y serait rabattue sur une plus courte, en silence.
        loueur_peut=video.loueur_sait_faire(plan["duree"]),
    )


@app.post("/video/enrichir")
async def video_enrichir(request: Request, authorization: Optional[str] = Header(default=None)):
    """La description allongee par le chat gratuit, pour que la page la MONTRE.

    Rien ne part au calcul d'ici : la page remplace le texte, la personne relit,
    puis lance. Un chat muet rend une phrase, jamais une description vide."""
    auth(authorization)
    exiger_json(request)
    exiger_page_du_studio(request)
    payload = await corps_json(request)
    texte = " ".join(str(payload.get("description") or "").split())[:2000]
    if not texte:
        raise HTTPException(400, "Il faut d'abord décrire la scène en quelques mots.")
    # La traduction en anglais est toujours faite ; l'enrichissement, sauf si
    # la case est decochee (24/09 : « en grisé si obligatoire […] ou
    # modifiable enrichissement »).
    enrichir = payload.get("enrichir", True) is not False
    try:
        brut = await asyncio.to_thread(composite.appeler_le_modele,
                                       video.consigne_de_preparation(texte, enrichir))
    except composite.CompositeRefuse as exc:
        raise HTTPException(503, exc.phrase) from exc
    except Exception as exc:  # noqa: BLE001 -- reseau, delai : une phrase, pas une trace
        raise HTTPException(503, "Le chat ne répond pas : la description n'a pas pu "
                                 "être préparée. Vous pouvez l'écrire vous-même en "
                                 "anglais.") from exc
    enrichie = video.nettoyer_preparee(brut, enrichir)
    if not enrichie:
        raise HTTPException(502, "Le chat a rendu une réponse inutilisable : la "
                                 "description reste la vôtre.")
    return {"originale": texte, "enrichie": enrichie, "enrichir": enrichir}


@app.get("/video/budget")
def video_budget(request: Request, authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    raison = contexte_partage(request)
    return {
        "budget": video.budget_lire(),
        "modeles": video.MODELES,
        "durees": video.DUREES,
        "modal_configure": modal_configured(),
        "kaggle_configure": kaggle_configured(),
        "kaggle_permis": raison is None,
        "kaggle_raison": raison,
        # Le temps d'un clip sur Kaggle, par duree : la page le montre quand
        # Kaggle est choisi, pour qu'on le lance en tache de fond (24/09).
        "kaggle_temps": {d: video.secondes_kaggle(d) for d in video.DUREES},
    }


@app.get("/video/poids/etat")
def video_poids_etat(request: Request, authorization: Optional[str] = Header(default=None)):
    """Ou en sont les 34 Go du modele video, en chiffres.

    Sert a deux choses : la page, qui montre l'avancement pendant l'attente, et
    `scripts/ressources.*`, qui dit au client ce qu'il occupe et ce qu'il rend.
    Ne DEMARRE rien : consulter n'est pas demander."""
    auth(authorization)
    e = poids_video.etat()
    e["phrase"] = poids_video.phrase(e)
    return e


@app.get("/video/ou-calculer")
def video_ou_calculer_lire(request: Request, authorization: Optional[str] = Header(default=None)):
    """Le reglage du client, et de quoi le lui montrer sans qu'il devine."""
    auth(authorization)
    return {
        "reglage": ou_calculer.reglage_lu(),
        "reglages": list(ou_calculer.REGLAGES),
        "defaut": ou_calculer.REGLAGE_DEFAUT,
        "carte_possible": bool(WORKER_GPU_URL),
        "durees_maison": video.DUREES_MAISON,
        # TROIS listes differentes, et la page ne doit en confondre aucune :
        # ce que le menu OFFRE, les durees dont la PLACE a ete relevee sur un
        # vrai clip, et celles dont le TEMPS a ete chronometre aux 50 passes de
        # la production. La place a ete mesuree a 2 passes et n'en depend pas
        # (temoin du 21/09 a 0,1 %) ; le temps en depend du simple au double.
        "durees_mesurees": video.durees_mesurees(),
        "durees_chronometrees": video.durees_chronometrees(),
    }


@app.post("/video/ou-calculer")
async def video_ou_calculer_ecrire(request: Request, authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    exiger_json(request)
    exiger_page_du_studio(request)
    payload = await corps_json(request)
    try:
        pose = ou_calculer.reglage_ecrit(str(payload.get("reglage") or ""))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"reglage": pose}


@app.post("/video/creer")
async def video_creer(request: Request, authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    payload = await request.json()
    # `ou` ne dit plus OU le clip se fabrique : il dit quelle machine on LOUE si
    # la maison ne le prend pas. C'est `ou_calculer.decider()` qui tranche entre
    # la carte d'ici et cette location -- ou qui rend la question au client.
    ou = str(payload.get("ou") or "modal")
    if ou not in ("modal", "kaggle", "colab"):
        ou = "modal"
    if ou == "kaggle":
        raison = contexte_partage(request)
        if raison:
            raise refus_kaggle(raison)
    if ou == "colab":
        raison = contexte_partage(request)
        if raison:
            raise HTTPException(403, "Colab piloté est coupé ici (%s) : le carnet branché serait "
                                     "celui d'une seule personne." % raison)
        if not colab_pont.PONT.branche():
            raise HTTPException(503, colab_pont.PHRASE_ABSENT)
    try:
        plan = video.preparer(payload, pour_modal=(ou == "modal"))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    decision = decider_ou_fabriquer(plan, ou, payload)
    if decision["ou"] in (ou_calculer.ON_DEMANDE, ou_calculer.ATTENTE):
        # 409 et non 503 : rien n'est en panne. La carte est prise, et c'est le
        # client qui dit quoi faire -- attendre, louer, ou renoncer. La page
        # renvoie la meme demande avec `attendre: true` ou avec
        # `ou_calculer: "toujours-modal"`. L'attente vit dans la page et non
        # dans le service : une file cote serveur n'a pas ete chiffree, et on
        # ne promet pas ce qu'on n'a pas mesure.
        raise HTTPException(409, detail=decision)

    if decision["ou"] == ou_calculer.MAISON:
        try:
            plan = video.preparer(payload, pour_modal=False, maison=True)
        except ValueError as exc:
            # La maison a ete choisie puis s'est revelee incapable : on le dit,
            # on ne bascule pas en silence sur une location payante.
            raise HTTPException(400, str(exc)) from exc
        ou = "maison"

    if ou == "modal":
        if not modal_configured():
            raise HTTPException(503, "Modal n'est pas branche. Ouvrez la page « Brancher Modal "
                                     "ou Kaggle » et collez les deux valeurs du jeton Modal.")
        try:
            video.budget_verifier(plan["gpu"], video.DUREE_MAX_S)
        except video.BudgetDepasse as exc:
            raise HTTPException(429, str(exc)) from exc
    elif ou == "kaggle" and not kaggle_configured():
        raise HTTPException(503, "Kaggle n'est pas branche. Ouvrez la page « Brancher Modal "
                                 "ou Kaggle » et collez votre nom d'utilisateur et votre cle Kaggle.")

    if ou == "colab":
        # Colab gratuit : environ 12,7 Go de memoire vive. Le lecteur de texte
        # de Wan (umt5-xxl, 11,4 Go) y passait et le calcul etait tue (-9) au
        # chargement, vu le 25/09/2026. Le script le charge alors directement
        # sur la carte (voir PEU_DE_RAM dans video._SCRIPT).
        plan["demande"]["peu_de_ram"] = True
    code = video.construire_script(plan["demande"])
    fiche = dict(plan["resume_public"])
    if ou == "kaggle":
        # La table des modeles porte la carte LOUEE chez Modal ; Kaggle donne
        # un T4. La fiche disait « L4 » pour le clip Kaggle du 23/09.
        fiche["carte"] = "T4 (Kaggle)"
    elif ou == "colab":
        # La carte que Colab donnera n'est connue qu'au lancement ; la
        # cellule de depart la lit (`nvidia-smi -L`) et la fiche la reprend.
        fiche["carte"] = "celle de votre carnet Colab (T4 gratuite si Colab en donne une)"
    jid = uuid.uuid4().hex
    write_job(jid, {
        "id": jid,
        "provider": ou,
        "title": "Free AI Studio video",
        "gpu": True,
        "internet": True,
        "status": "queued",
        "created_at": time.time(),
        "artifacts": [],
        "video": fiche,
        "titre": derniers.titre(payload, "video"),
        # Pourquoi ce clip part la plutot qu'ailleurs, garde avec le travail :
        # la page le montre en deux mots, et un journal le relit six mois plus
        # tard sans avoir a refaire le raisonnement.
        "ou_calculer": decision,
    })
    threading.Thread(target=run_video, args=(jid, code, plan["gpu"], ou), daemon=True).start()
    return read_job(jid)


@app.get("/video/jobs/{jid}")
def video_job(jid: str, authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    job = read_job(jid)
    fichiers = video_fichiers(jid)
    sortie = {
        "id": jid,
        "status": job.get("status"),
        "created_at": job.get("created_at"),
        "titre": job.get("titre") or "",
        "fournisseur": job.get("provider_effective") or job.get("provider"),
        "stdout": job.get("stdout", ""),
        "stderr": job.get("stderr", ""),
        "message": job.get("error") or (
            video.phrase_d_echec(job.get("stderr", ""),
                                 maison=bool((job.get("video") or {}).get("maison")),
                                 voisins=job.get("voisins_a_l_echec"),
                                 code=job.get("exit_code"),
                                 fournisseur=job.get("provider_effective") or "")
            if job.get("status") == "failed" else ""),
        # Ce que le bouton d'arret a vraiment fait, dit par la page vidéo.
        "arret_detail": job.get("arret_detail") or "",
        # « recollage » : le plan H3 prolongé est rendu, le Studio le recolle.
        "etape": job.get("etape") or "",
        "video": job.get("video"),
        # Ou ce clip a ete fabrique, et pourquoi la. Deux mots sur la page,
        # et de quoi ne pas refaire le raisonnement six mois plus tard.
        "ou_calculer": job.get("ou_calculer"),
        # Ce que le suiveur de visages dit d'un mauvais choix (visages.avertissements).
        "avertissements": job.get("avertissements") or [],
        # Les étapes d'une finalisation (visages, 4K) et ses films.
        "finalisation": job.get("finalisation"),
        # H3 « ici, sans urgence » : la file de la carte, et pourquoi on attend.
        "attente_carte": bool(job.get("attente_carte")),
        "file_position": job.get("file_position"),
        "attente_motif": job.get("attente_motif") or "",
    }
    if fichiers.get("video"):
        sortie["video_url"] = f"/video/jobs/{jid}/fichier?cle={jeton_video(jid)}"
    if fichiers.get("resume"):
        try:
            chemin = ART / fichiers["resume"]["path"]
            sortie["resume"] = json.loads(chemin.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return sortie


@app.get("/video/jobs/{jid}/fichier")
def video_fichier(jid: str, cle: str = Query(default=""),
                  telecharger: int = Query(default=0), nom: str = Query(default="")):
    attendu = jeton_video(jid)
    # compare_digest compare en temps constant : le temps de reponse ne dit pas
    # combien de caracteres du jeton etaient bons.
    if not attendu or not hmac.compare_digest(cle, attendu):
        raise HTTPException(401, "Unauthorized")
    art = video_fichiers(jid).get("video")
    if not art:
        raise HTTPException(404, "Pas de video pour ce travail")
    chemin = ART / art["path"]
    if not chemin.exists() or chemin.is_symlink():
        raise HTTPException(404, "Fichier absent")
    if not telecharger:
        # Meme adresse pour lire et pour enregistrer, mais pas la meme reponse :
        # annoncer une piece jointe a un lecteur video, c'est lui demander de
        # ranger un fichier au lieu de le jouer. Sans le drapeau, on sert le
        # fichier tel quel et la balise <video> le lit.
        return FileResponse(chemin, media_type="video/mp4")
    # Le nom vient de la page, donc de la description tapee par l'utilisateur :
    # il passe par le meme nettoyage que tout nom de fichier venu du dehors.
    propre = clean_name(nom) if nom else ""
    if propre.lower().endswith(".mp4"):
        propre = propre[:-4]
    propre = propre.strip("._-")
    return FileResponse(chemin, media_type="video/mp4", filename=(propre or "video") + ".mp4")


@app.get("/video", response_class=HTMLResponse)
def video_page():
    # Le menu des durees est fabrique a chaque affichage : il suit la loi
    # memoire, qui suit les clips mesures. Un menu ecrit en dur se serait
    # perime des le premier clip plus long.
    return HTMLResponse(derniers.dans_la_page(format_fr.avec_formateurs(
        video.PAGE_HTML
        .replace("__OPTIONS_DUREE__", video.options_duree_html())
        .replace("__QUALITE_LOUEE__", video.QUALITE_LOUEE_PAR_DEFAUT)
        .replace("__CLE__", KEY)), "video"))


# --- Video H3 -----------------------------------------------------------------
# MiniMax H3 par ComfyUI, sur une machine louee chez Modal (PLAN.md, 18.9).
# ComfyUI est sous GPL-3.0 : il tourne a part sur la machine louee, et le
# script qu'on y envoie lui parle par HTTP. Rien de ComfyUI n'est importe ici.
# Le detail (graphe, scripts, page, garde de licence) est dans video_h3.py.

def run_video_h3(jid: str, code: str, precedent: Optional[str] = None, retirer: int = 0,
                 ou: str = "modal", groupe: bool = False, recoller: bool = True):
    """Un clip H3 chez Modal ; le temps de location est encaisse meme en echec.

    Avec `precedent` (prolonger), le plan rendu est recolle apres le clip
    precedent, son compris, et la video du travail devient la chaine entiere.
    `ou="maison"` : la file de la carte de cet ordinateur, gratuite.
    `groupe` : un groupe de clips d'un tour 360° enchaînés par le latent (tour360_chaine) :
    le nœud Motion-Context toujours, et le délai d'un groupe. Un plan de film relayé par le latent (V3, son script
    vient de tour360_chaine : tour360_chaine.relaye) : le nœud Motion-Context toujours, le délai d'un clip.
    `recoller=False` (un plan tourné seul, /video-h3/plan) : `precedent` ne sert qu'à la provenance."""
    if ou == "maison":
        return run_video_h3_maison(jid, code, precedent, retirer, **({} if recoller else {"recoller": False}))
    debut = time.time()
    job = read_job(jid)
    job.update({"status": "running", "started_at": debut, "provider_effective": "modal"})
    write_job(jid, job)
    try:
        finish_execution(jid, "modal", modal_execute(
            jid, code, True, True,
            gpu_type=video_h3.GPU,
            timeout_s=tour360_chaine.GROUPE_MODAL_S if groupe else video_h3.DUREE_MAX_S,
            memory_mb=video_h3.MEMOIRE_MB,
            coeurs=video_h3.COEURS,
            apt=video_h3.APT,
            commandes=(video_h3.COMMANDES + video_h3.COMMANDES_MC) if groupe or tour360_chaine.relaye(code)
            else video_h3.commandes(),
            volume=video_h3.VOLUME,
            point_de_montage=video_h3.POINT_DE_MONTAGE,
            # Compte juste en dessous, sur l'usage « video » : pas deux fois.
            usage=None,
        ))
    except BackendUnavailable as exc:
        terminer_en_echec(jid, str(exc)[:1000])
    finally:
        etat = budget_modal.consommer("video", video_h3.GPU, time.time() - debut,
                                      video_h3.MEMOIRE_MB, coeurs=video_h3.COEURS, cle=jid)
        job = read_job(jid)
        job["budget"] = etat
        if job.get("status") == "failed" and not job.get("error"):
            phrase = video_h3.phrase_d_echec(job.get("stderr", ""))
            if phrase:
                job["error"] = phrase
        a_recoller = recoller and bool(precedent) and job.get("status") == "succeeded"
        if a_recoller:
            # Pas « réussi » avant le recollage : la page montrerait le plan seul.
            job.update({"status": "running", "etape": "recollage"})
        write_job(jid, job)
    if a_recoller:
        recoller_h3(jid, precedent, retirer)
    _provenance_h3(jid, precedent)


def attendre_la_carte(jid: str) -> bool:
    """Le travail attend son tour dans la file de la carte d'ici (H3, chanson) ; sa
    fiche dit sa place et pourquoi. False : annulé pendant l'attente."""
    def annule() -> bool:
        return read_job(jid).get("status") == "cancelled"

    def noter(rang: int, motif: str):
        # Sous FICHE_ARRET_VERROU (02/10) : un arrêt écrit entre la lecture et l'écriture
        # était recouvert par la fiche « queued » relue avant lui, et l'attente ne le voyait plus.
        with FICHE_ARRET_VERROU:
            job = read_job(jid)
            if job.get("status") == "cancelled":
                return
            job.update({"attente_carte": True, "file_position": rang, "attente_motif": motif})
            write_job(jid, job)

    return file_carte.attendre_son_tour(jid, annule, noter)


def run_video_h3_maison(jid: str, code: str, precedent: Optional[str] = None, retirer: int = 0,
                        recoller: bool = True):
    """Le meme plan sur la carte de cet ordinateur : il attend son tour et une
    carte libre (file_carte), puis part a la machine H3 d'ici. Rien a encaisser."""
    if not attendre_la_carte(jid):
        return
    try:
        job = read_job(jid)
        job.update({"status": "running", "started_at": time.time(), "provider_effective": "maison",
                    "attente_carte": False, "file_position": None})
        write_job(jid, job)
        try:
            finish_execution(jid, "maison", maison_execute(jid, code, secondes=video_h3.MAISON_DUREE_MAX_S,
                                                           url=WORKER_COMFY_URL))
        except BackendUnavailable as exc:
            terminer_en_echec(jid, str(exc)[:1000])
    finally:
        file_carte.rendre(jid)
    job = read_job(jid)
    if job.get("status") == "failed":
        if not job.get("error"):
            phrase = video_h3.phrase_d_echec(job.get("stderr", ""), maison=True)
            if phrase:
                job["error"] = phrase
        job["voisins_a_l_echec"] = gpu_local.voisins()
    a_recoller = recoller and bool(precedent) and job.get("status") == "succeeded"
    if a_recoller:
        job.update({"status": "running", "etape": "recollage"})
    write_job(jid, job)
    if a_recoller:
        recoller_h3(jid, precedent, retirer)
    _provenance_h3(jid, precedent)


def _video_h3_octets(jid: str) -> Optional[Path]:
    art = video_fichiers(jid).get("video")
    if not art:
        return None
    chemin = ART / art["path"]
    return chemin if chemin.is_file() and not chemin.is_symlink() else None


def recoller_h3(jid: str, precedent: str, retirer: int):
    """Le plan neuf va apres la chaine precedente ; la video du travail devient
    la chaine entiere. Un montage rate fait echouer le travail, avec sa phrase :
    montrer le plan seul le ferait passer pour la chaine."""
    job = read_job(jid)
    video = job.get("video") or {}
    avant, plan = _video_h3_octets(precedent), _video_h3_octets(jid)
    try:
        if not avant or not plan:
            raise montage.MontageImpossible("Le clip précédent ou le plan neuf est introuvable.")
        suite = plan.read_bytes()
        gros_plan = video.get("gros_plan") or {}
        if gros_plan.get("coupe") == "franche":
            # Le travelling vers le visage est ôté : le film passe d'un coup au gros plan (07/10).
            ecarts = montage.ecarts_d_images(suite)[retirer:]
            k = montage.arret_camera(ecarts)
            if k is None:
                gros_plan["arret"] = "La caméra ne s'arrête pas : le travelling est gardé (coupe douce)."
            else:
                suite = montage.extraire(suite, retirer + k, len(ecarts) + retirer + 1)
                gros_plan["arret"] = round(k / video_h3.IMAGES_PAR_SECONDE, 2)
                retirer = 0
        chaine = montage.recoller_son(avant.read_bytes(), suite, retirer)
    except montage.MontageImpossible as exc:
        job.update({"status": "failed", "error": str(exc), "etape": ""})
        write_job(jid, job)
        return
    plan.write_bytes(chaine)
    # Compte sur la chaine rendue : le plan par troncon arrive deja raccourci.
    video["secondes"] = round(montage.images(plan) / video_h3.IMAGES_PAR_SECONDE, 2)
    job.update({"video": video, "status": "succeeded", "etape": ""})
    write_job(jid, job)


def _provenance_h3(jid: str, precedent: Optional[str] = None):
    """W3 (09/10) : la fiche de provenance d'un clip H3 réussi, écrite à côté de son fichier (provenance.ecrire_fiche,
    `sortie` = l'empreinte du clip servi). Une suite l'écrit après recoller_h3 (sa sortie est la chaîne entière) ;
    elle cite le clip précédent sous « source » (haché AU DÉPART, _travail_h3 : le raccord est fait de ce clip-là),
    à côté de raccord.mp4, puis provenance.verifier_suite juge le lien (job["provenance_suite_apres"], dit
    seulement). Un groupe de tour garde l'empreinte de son latent (`latent_sortie`), que le groupe suivant cite sous
    « latent_avant ». Une erreur va au journal, jamais à l'échec du clip."""
    try:
        job = read_job(jid)
        depart = job.get("provenance")
        clip = _video_h3_octets(jid)
        if job.get("status") != "succeeded" or not depart or clip is None:
            return
        latent = _latent_garde(jid)
        fiche = provenance.fiche_provenance(depart["graphe"], depart["invite"], {}, depart["reglages"],
                                            empreintes=depart["empreintes"],
                                            latent_sortie=provenance.empreinte_fichier(latent) if latent else None)
        provenance.ecrire_fiche(clip, fiche)
        if precedent:
            source = _video_h3_octets(precedent)
            fautes = (_source_sans_depart(precedent)
                      or (["le clip source n'a plus de fichier"] if source is None
                          else provenance.verifier_suite(source, clip)))
            if fautes:
                log.info("provenance %s : suite de %s, après : %s", jid, precedent,
                         fautes["non_verifie"] if isinstance(fautes, dict) else " | ".join(fautes))
            job = read_job(jid)
            job["provenance_suite_apres"] = fautes
            write_job(jid, job)
    except Exception as exc:  # noqa: BLE001 -- la provenance ne fait jamais échouer un clip réussi
        log.warning("provenance %s : fiche non écrite (%r)", jid, exc)


def run_poids_h3(jid: str, code: str):
    """Telecharge les poids vers le disque Modal, sur processeur seulement."""
    job = read_job(jid)
    job.update({"status": "running", "started_at": time.time(), "provider_effective": "modal"})
    write_job(jid, job)
    try:
        finish_execution(jid, "modal", modal_execute(
            jid, code, False, True,
            timeout_s=video_h3.POIDS_DUREE_MAX_S,
            memory_mb=video_h3.POIDS_MEMOIRE_MB,
            coeurs=video_h3.POIDS_COEURS,
            paquets=video_h3.PAQUETS_POIDS,
            volume=video_h3.VOLUME,
            point_de_montage=video_h3.POINT_DE_MONTAGE,
            # Compte par modal_execute lui-meme, avant et apres.
            usage="video",
        ))
    except BackendUnavailable as exc:
        terminer_en_echec(jid, str(exc)[:1000])
    job = read_job(jid)
    video_h3.poids_noter(job.get("status") == "succeeded",
                         (job.get("stdout") or "")[-300:] if job.get("status") == "succeeded"
                         else (job.get("error") or job.get("stderr") or "")[-300:])


def _modal_ou_refus():
    if not modal_configured():
        raise HTTPException(503, "Modal n'est pas branche. Ouvrez la page « Brancher Modal "
                                 "ou Kaggle » et collez les deux valeurs du jeton Modal.")


def _h3_ou_404():
    # Outil du poste administrateur (PLAN 20.1) : sans le réglage, les routes
    # H3 n'existent pas pour ce Studio.
    if not video_h3.actif():
        raise HTTPException(404, "La vidéo H3 n'est pas activée sur ce Studio.")


@app.get("/video-h3/etat")
def video_h3_etat(authorization: Optional[str] = Header(default=None)):
    _h3_ou_404()
    auth(authorization)
    return {
        "budget": budget_modal.vue("video"),
        "modes": video_h3.MODES,
        "durees": video_h3.durees(),
        "secondes_mesurees": video_h3.SECONDES_MESUREES[video_h3.LONGUEUR_PAR_DEFAUT],
        "mesure_le": video_h3.MESURE_LE,
        "pire_cas_usd": video_h3.pire_cas(),
        "pire_cas_poids_usd": video_h3.pire_cas_poids(),
        "poids_go": video_h3.POIDS_GO,
        "definitions": {nom: {"largeur": l, "hauteur": h} for nom, (l, h) in video_h3.DEFINITIONS.items()},
        "autorisation": video_h3.autorisation_etat(),
        "poids": video_h3.poids_etat(),
        "modal_configure": modal_configured(),
        "prolonger": {"par_troncon": video_h3.motion_context_actif(), "plans_max": video_h3.PLANS_MAX},
        "scenario": {"plans_max": video_h3.SCENARIO_PLANS_MAX},
    }


@app.post("/video-h3/autorisation")
async def video_h3_autorisation(request: Request, authorization: Optional[str] = Header(default=None)):
    _h3_ou_404()
    auth(authorization)
    corps = await request.json()
    try:
        return video_h3.autorisation_poser(corps.get("copie", ""), corps.get("date_autorisation", ""))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/video-h3/poids/preparer")
def video_h3_poids(authorization: Optional[str] = Header(default=None)):
    _h3_ou_404()
    auth(authorization)
    if not video_h3.autorisation_etat()["presente"]:
        raise HTTPException(403, "Déposez d'abord la copie de votre autorisation MiniMax H3.")
    _modal_ou_refus()
    try:
        budget_modal.verifier("video", None, video_h3.POIDS_DUREE_MAX_S, video_h3.POIDS_MEMOIRE_MB,
                              quoi="Le téléchargement des poids", coeurs=video_h3.POIDS_COEURS)
    except budget_modal.BudgetDepasse as exc:
        raise HTTPException(429, str(exc)) from exc
    jid = uuid.uuid4().hex
    write_job(jid, {"id": jid, "provider": "modal", "title": "Poids H3", "gpu": False, "internet": True,
                    "status": "queued", "created_at": time.time(), "artifacts": [],
                    "titre": "Poids MiniMax H3"})
    threading.Thread(target=run_poids_h3, args=(jid, video_h3.construire_script_poids()),
                     daemon=True).start()
    return read_job(jid)


@app.post("/video-h3/creer")
async def video_h3_creer(request: Request, authorization: Optional[str] = Header(default=None)):
    _h3_ou_404()
    auth(authorization)
    payload = await request.json()
    _garde_licence_h3()
    try:
        video_h3.preparer(payload)   # les refus d'abord, avant d'appeler le chat
        # Les personnages de l'image de départ : le juge les compare au clip.
        fiches_image = payload.get("fiches_image") or []
        if not isinstance(fiches_image, list):
            raise ValueError("Liste de fiches illisible.")
        fiches_image = [{"id": f["id"], "nom": f["nom"]} for f in map(video_h3.fiche_lire, fiches_image)]
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    ou = _ou_h3(payload)
    _h3_peut(ou)                     # poids, Modal, budget ou carte : avant la traduction aussi
    texte_client = str(payload.get("image_paroles") or "")
    try:
        traduit = video_h3.a_traduire(payload)
        if traduit:
            noms = _noms_des_fiches(payload.get("fiches") or [payload.get("fiche")])
            payload = video_h3.lire_traduction(
                await _chat_du_studio(video_h3.consigne_traduction(payload, noms)), payload, noms)
        await _etiquettes_assurer(payload.get("fiches") or [payload.get("fiche")])
        plan = video_h3.preparer(payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    plan["resume_public"].update(traduit_en_anglais=traduit, texte_client=texte_client,
                                 fiches_image=fiches_image)
    return _lancer_h3(plan, ou=ou)


# La correction des plans demande le haut de gamme gratuit. Mesuré le 29/09 sur les
# 5 découpages du banc dont la correction était illisible (3 essais chacun, mêmes
# remarques) : free-ai-auto (gemini-3.5-flash-lite) 4 lues sur 15, il rendait 5 plans
# au lieu de 4 quand une remarque bloquante dit « deux actions dans un plan » ; la
# même consigne avec une règle « garde le nombre de plans » 7 sur 15 ; free-ai-max
# (gemini-3.8-flash) 15 sur 15. Même routage gratuit, son propre quota.
MODELE_CORRECTION = "free-ai-max"
# L'attente d'une réponse du chat : le routeur attend 120 s chaque service, puis passe au suivant.
CHAT_DU_STUDIO_S = 300.0


async def _chat_du_studio(consigne: str, quoi: str = "la traduction en anglais", images=None,
                          modele: str = "free-ai-auto") -> str:
    """Une réponse du chat gratuit du Studio (routeur) ; HTTPException sinon.
    `images` (adresses data:) : le routeur les passe à un modèle qui voit
    (Gemini le 28/09, en-tête x-free-ai-provider)."""
    contenu = consigne if not images else [{"type": "text", "text": consigne}] + [
        {"type": "image_url", "image_url": {"url": u}} for u in images]
    cle = os.getenv("FREE_TIER_MANAGER_KEY", "").strip()
    if not cle:
        raise HTTPException(503, "Le chat du Studio n'est pas joignable d'ici (clé interne du routeur "
                                 "absente) : %s est impossible, rien n'est lancé." % quoi)
    # Plus long que l'attente du routeur par service (120 s) : le 02/10, Gemini Max a expiré à 120 s
    # sur la correction d'avant tournage, deux fois ; le routeur passait au secours, mais le Studio
    # avait raccroché à la même seconde, et le secours ne servait à rien.
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(CHAT_DU_STUDIO_S, connect=15.0)) as client:
            r = await client.post(ROUTEUR_INTERNE + "/v1/chat/completions",
                                  headers={"Authorization": "Bearer " + cle, "X-Studio-Interne": "1"},
                                  json={"model": modele, "stream": False,
                                        "messages": [{"role": "user", "content": contenu}]})
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Le chat du Studio ne répond pas (%s) : rien n'est lancé."
                            % type(exc).__name__) from exc
    try:
        d = r.json()
    except ValueError:
        d = {}
    if r.status_code >= 400:
        raise HTTPException(502, "Le chat du Studio a refusé %s : rien n'est lancé." % quoi)
    choix = (d.get("choices") or [{}])[0]
    # 29/09 : un refus du filtre du modèle arrivait en réponse vide, lue comme « rien à dire ».
    if str(choix.get("finish_reason") or "").startswith("content_filter"):
        raise HTTPException(502, "Le filtre du modèle a refusé %s : rien n'est lancé." % quoi)
    # Lot 14 (21/10) : qui a répondu (fournisseur et modèle, en-têtes du routeur), pour le journal de la fiche.
    _CHAT_REPONDU.set(" ".join(filter(None, [r.headers.get("x-free-ai-provider"),
                                             r.headers.get("x-free-ai-model")])))
    return (choix.get("message") or {}).get("content") or ""


def _garde_licence_h3():
    # LA GARDE DE LICENCE, AVANT TOUT : sans copie de l'autorisation de CE
    # Studio, rien n'est loue (PLAN.md, 18.0).
    if not video_h3.autorisation_etat()["presente"]:
        raise HTTPException(403, "Aucune copie d'autorisation MiniMax H3 sur ce Studio : "
                                 "déposez-la en haut de la page. Sans elle, H3 n'est pas permis ici.")


def _h3_peut_louer():
    """Poids, Modal, budget d'un clip : HTTPException sinon."""
    if not video_h3.poids_etat()["prets"]:
        raise HTTPException(409, "Les poids de H3 ne sont pas encore sur le disque Modal : "
                                 "cliquez « Préparer les poids » (une fois).")
    _modal_ou_refus()
    try:
        budget_modal.verifier("video", video_h3.GPU, video_h3.DUREE_MAX_S, video_h3.MEMOIRE_MB,
                              quoi="Ce clip", coeurs=video_h3.COEURS)
    except budget_modal.BudgetDepasse as exc:
        raise HTTPException(429, str(exc)) from exc


# --- Ici ou chez Modal (01/10/2026) -------------------------------------------------
# « Le client débutant n'aura peut-être pas une carte GPU et en tout cas aucun hook
# installé. Studio doit gérer les deux configs. » Sans machine H3 d'ici (pas de
# surcouche GPU), ou carte trop petite, ou poids absents : seul Modal est offert, et la
# page dit pourquoi. Sinon, le client choisit ; « ici » attend la carte, sans limite.
_H3_ICI_CACHE_S = 30
_h3_ici_vu: dict = {"le": 0.0, "sante": None}


def _h3_ici_sante() -> Optional[dict]:
    """Le /health de la machine H3 d'ici (liste des poids), gardé 30 s ; None si muette."""
    t = time.time()
    if _h3_ici_vu["sante"] is not None and t - _h3_ici_vu["le"] < _H3_ICI_CACHE_S:
        return _h3_ici_vu["sante"]
    try:
        with httpx.Client(timeout=5.0) as c:
            sante = c.get(WORKER_COMFY_URL + "/health").json()
    except Exception:  # noqa: BLE001 -- muette = pas offerte, avec sa phrase
        sante = None
    _h3_ici_vu.update(le=t, sante=sante)
    return sante


def h3_ici(demande: Optional[dict] = None) -> dict:
    """Peut-on offrir « ici » ? {possible, motif, carte}. `demande` : vérifie aussi
    les poids que CE plan lit (chaque mode en lit d'autres)."""
    def non(motif, carte=None):
        return {"possible": False, "motif": motif, "carte": carte}
    if not WORKER_COMFY_URL:
        return non("Cet ordinateur n'a pas de carte graphique branchée au Studio : H3 se calcule chez Modal.")
    if video_h3.motion_context_actif():
        return non("L'option « par tronçon » (H3_MOTION_CONTEXT) garde la fin du clip sur le disque "
                   "Modal : elle n'existe que là-bas.")
    etat = gpu_local.releve()
    if not etat["vue"]:
        return non("La carte de cet ordinateur n'est pas visible (%s)." % etat["motif"])
    carte = {"nom": etat["nom"], "totale_mo": etat["totale_mo"], "libre_mo": etat["libre_mo"]}
    if etat["totale_mo"] < video_h3.MAISON_CARTE_MIN_MO:
        return non("%s a %s de mémoire ; H3 n'a été essayé que sur une carte de 24 Go : il se "
                   "calcule chez Modal." % (etat["nom"], format_fr.en_memoire(etat["totale_mo"], "")), carte)
    sante = _h3_ici_sante()
    if not sante:
        return non("La machine H3 de cet ordinateur ne répond pas : relancez le Studio par "
                   "demarrer.cmd (ou ./start.sh).", carte)
    presents = sante.get("fichiers") or {}
    if not presents:
        return non("Les poids de H3 ne sont pas sur cet ordinateur (dossier des poids vide).", carte)
    manque = video_h3.maison_manque(presents, demande or {"fichiers": list(video_h3.FICHIERS)})
    if manque:
        return non("Il manque sur cet ordinateur %d fichier%s de poids de H3 (%s)."
                   % (len(manque), "s" if len(manque) > 1 else "", ", ".join(manque)[:300]), carte)
    return {"possible": True, "motif": "", "carte": carte}


def _ou_h3(payload: dict) -> str:
    ou = str((payload or {}).get("ou") or "modal").strip()
    if ou not in ("modal", "maison"):
        raise HTTPException(400, "Lieu de calcul inconnu : « ici » ou « Modal ».")
    return ou


def _h3_peut(ou: str, demande: Optional[dict] = None):
    """`_h3_peut_louer` pour Modal ; pour « ici », la machine, la carte et les poids."""
    if ou == "modal":
        return _h3_peut_louer()
    ici = h3_ici(demande)
    if not ici["possible"]:
        raise HTTPException(409, ici["motif"] + " Rien n'est parti ; choisissez Modal pour le "
                                 "calculer tout de suite (payant).")


@app.get("/video-h3/ou")
def video_h3_ou(authorization: Optional[str] = Header(default=None)):
    """Ce que la page offre : « ici » (et pourquoi pas), Modal, et la file de la carte."""
    _h3_ou_404()
    auth(authorization)
    ici = h3_ici()
    f = file_carte.etat()
    ici["file"] = len(f["en_attente"]) + (f["en_cours"] is not None)
    if ici["possible"]:
        _, ici["occupation"], _ = gpu_local.libre_pour_un_code_inconnu()
    return {"ici": ici, "modal": {"configure": modal_configured(),
                                  "poids_prets": video_h3.poids_etat()["prets"]}}


def _lancer_h3(plan: dict, precedent: Optional[str] = None, retirer: int = 0, ou: str = "modal"):
    """Le travail part dans un fil. Commun a creer et prolonger."""
    jid, args = _travail_h3(plan, precedent, retirer, ou)
    threading.Thread(target=run_video_h3, args=args, daemon=True).start()
    return read_job(jid)


def _controle_h3(jid: str, demande: dict, noms=(), apercu: bool = False, personnes=None) -> dict:
    """controle_h3 sur la demande au départ (W2, 09/10). Règle par règle (propriétaire, par dsh3-14) : une faute d'une
    règle de controle_h3.REGLES_BLOQUANTES refuse le départ (409, rien ne part, aucun travail écrit) ; les autres
    (`a_brancher`) et les écarts connus vont dans la fiche du travail (`controle_h3`) et une ligne `controle_h3` au
    journal du serveur. Une erreur du contrôle lui-même est dite et ne retient jamais le clip. Pas d'éléments du
    plan ici : le §3 bis n'y est pas jugé. Le refus est une phrase (la page et le scénario n'affichent `detail` que
    s'il est une chaîne, revue W2, 3) : chaque faute bloquante, sa règle, sa clé et ce qui ne va pas ; toutes les
    fautes vont au journal. `personnes` : le nombre de fiches de personne du clip (locuteurs numérotés par film)."""
    try:
        fautes = controle_h3.controler(demande, noms=[str(n) for n in noms if n], apercu=apercu, personnes=personnes)
    except Exception as exc:  # noqa: BLE001 -- le contrôle en panne ne doit jamais arrêter un clip
        log.warning("controle_h3 %s : contrôle impossible (%r)", jid, exc)
        return {"bloquant": False, "erreur": repr(exc)[:300]}
    bloquantes = controle_h3.bloquantes(fautes)
    if fautes:
        log.info("controle_h3 %s : %d faute(s), %d bloquante(s) : %s", jid, len(fautes), len(bloquantes),
                 " | ".join("%s %s %s" % (f["regle"], f["cle"], f["quoi"][:120]) for f in fautes)[:1500])
    if bloquantes:
        raise HTTPException(409, ("Demande H3 refusée avant l'envoi (skill h3-syntaxe), rien n'est loué : " + " ; ".join(
            "%s %s : %s" % (f["regle"], f["cle"], f["quoi"]) for f in bloquantes))[:1500])
    return {"bloquant": False, "fautes": fautes, "a_brancher": len(controle_h3.a_brancher(fautes))}


def _controle_du_plan(jid: str, plan: dict, demande=None) -> dict:
    """_controle_h3 sur un plan préparé (video_h3.preparer) : les noms de ses fiches et son nombre de personnes ;
    celui du film quand le plan le dit (W2c : les (Sx) sont numérotés par film)."""
    fiches = [f for f in plan["resume_public"].get("fiches") or [] if isinstance(f, dict)]
    personnes = 0
    for f in fiches:
        try:
            personnes += not video_h3.fiche_est_objet(video_h3.fiche_lire(f["id"]))
        except (ValueError, KeyError, TypeError):
            personnes += 1   # illisible : comptée comme une personne, le contrôle ne refuse pas sur un doute
    personnes = plan["resume_public"].get("personnes_film") or personnes
    return _controle_h3(jid, plan["demande"] if demande is None else demande, [f.get("nom") for f in fiches],
                        personnes=personnes if fiches else None)


def _noms_du_tour(etat: dict) -> list:
    """Les noms des personnages d'un tour (fiche et plans), pour que controle_h3 dise un nom qui va jusqu'à H3."""
    noms, pile = [], [etat]
    while pile:
        x = pile.pop()
        if isinstance(x, dict):
            p = x.get("personnage")
            if isinstance(p, dict) and isinstance(p.get("nom"), str) and p["nom"] not in noms:
                noms.append(p["nom"])
            pile.extend(x.values())
        elif isinstance(x, list):
            pile.extend(x)
    return noms


# Les réglages d'une demande H3 gardés dans sa fiche de provenance (la définition est dans le graphe).
REGLAGES_PROVENANCE = ("mode", "longueur", "graine", "coupe_s", "comfy_version")


def _empreintes_demande(demande: dict) -> dict:
    """W3 (09/10) : {nom : sha256} des médias que la demande emporte en base64 (images, sons, videos, latent_avant,
    vues du panorama), hachés DÉCODÉS (provenance.empreinte_octets) : la même empreinte que le fichier écrit sur la
    machine (provenance.empreinte_fichier). Le graphe ne porte aucun média (il nomme leurs fichiers)."""
    empreintes = {}
    for cle in ("images", "sons", "videos"):
        for nom, b64 in (demande.get(cle) or {}).items():
            empreintes[nom] = provenance.empreinte_octets(base64.b64decode(b64))
    if demande.get("latent_avant"):
        empreintes["latent_avant"] = provenance.empreinte_octets(base64.b64decode(demande["latent_avant"]))
    vues = demande.get("vues") or {}
    for cle, nom in (("pano", "pano.png"), ("depart", "pano_depart.png")):
        if vues.get(cle):
            empreintes[nom] = provenance.empreinte_octets(base64.b64decode(vues[cle]))
    return empreintes


def _provenance_depart(jid: str, demande: dict, invite, reglages: dict) -> Optional[dict]:
    """job["provenance"] au départ : le graphe tel quel (5 à 20 ko, sans média : sonde W3), l'invite, les
    empreintes, les réglages ; jamais de base64. Une erreur est dite au journal, le clip part sans fiche."""
    try:
        return {"graphe": demande["graphe"], "invite": invite, "empreintes": _empreintes_demande(demande),
                "reglages": reglages}
    except Exception as exc:  # noqa: BLE001 -- la provenance ne retient jamais un clip
        log.warning("provenance %s : empreintes impossibles au départ (%r)", jid, exc)
        return None


def _source_sans_depart(precedent: str) -> Optional[dict]:
    """Un précédent sans job["provenance"] (gros plan recollé, film de _film_h3, plans repris, montage, clip d'avant
    W3) n'a pas de fiche par construction : le lien est « non vérifié », jamais une faute (une faute refuserait à
    tort le jour où la vérification bloquera ; revue W3 de dsh3-14). None : le précédent est un clip H3 à fiche."""
    try:
        job = read_job(precedent)
    except Exception:  # noqa: BLE001 -- travail introuvable : verifier_suite dira l'absence du fichier
        return None
    if job.get("provenance"):
        return None
    return {"non_verifie": "source hors H3 ou d'avant W3 (%s)"
            % ((job.get("video") or {}).get("mode") or job.get("title") or "?")}


def _verifier_suite_avant(jid: str, precedent: str):
    """W3 (09/10) : provenance.verifier_suite avant qu'une suite parte. Pour l'instant dit seulement (journal et
    job["provenance_suite"]), jamais bloquant ; bloquant plus tard, règle par règle, comme controle_h3 (dsh3-14).
    Rend la liste des fautes, ou la marque « non_verifie » d'un précédent sans fiche (_source_sans_depart)."""
    marque = _source_sans_depart(precedent)
    if marque:
        log.info("provenance %s : suite de %s non vérifiée : %s", jid, precedent, marque["non_verifie"])
        return marque
    try:
        source = _video_h3_octets(precedent)
        fautes = (["le clip source n'a pas de fichier"] if source is None
                  else provenance.verifier_suite(source, ART / jid / "video.mp4"))
    except Exception as exc:  # noqa: BLE001 -- la vérification ne retient jamais un clip
        log.warning("provenance %s : vérification de la suite impossible (%r)", jid, exc)
        return ["vérification impossible : %r" % exc]
    if fautes:
        log.info("provenance %s : suite de %s : %s", jid, precedent, " | ".join(fautes))
    return fautes


def _travail_h3(plan: dict, precedent: Optional[str] = None, retirer: int = 0, ou: str = "modal"):
    """Controles, puis la fiche du travail ; rend (jid, arguments de run_video_h3).
    Le scenario tourne s'en sert pour attendre chaque plan avant le suivant."""
    _h3_peut(ou, plan["demande"])
    jid = uuid.uuid4().hex
    # V3 (12/10) : un plan relayé par le latent (le reçoit, `latent_avant`, ou le garde, `garder_latent`) part par
    # le script du tour, qui écrit l'un et rend l'autre en artefact, chez Modal comme ici ; pas de latent_vers
    relais = bool(plan["demande"].get("latent_avant") or plan["demande"].get("garder_latent"))
    demande = plan["demande"] if ou == "maison" or relais else video_h3.garder_latent(plan["demande"], jid)
    if ou == "maison":
        # Le délai de ComfyUI dans le script : celui de la carte d'ici, pas celui de Modal.
        demande = dict(demande, delai_s=max(60, video_h3.MAISON_DUREE_MAX_S - 120))
        # Lot 26 (26/10, banc E) : kitchen puis creux sur la carte d'ici, jamais chez Modal ; ce que le script en a
        # fait (gardés, omis, non appliqués) revient dans son résumé, « acceleration ».
        demande = video_h3.accelerer_maison(demande)
    resume = dict(plan["resume_public"])
    if demande.get("latent_vers"):
        resume["latent_vers"] = demande["latent_vers"]
    fiche = {
        "id": jid, "provider": ou, "title": "Free AI Studio video H3", "gpu": True,
        "internet": ou == "modal", "status": "queued", "created_at": time.time(), "artifacts": [],
        "video": resume,
        "titre": (resume["invite"][:60] or "Vidéo H3"),
        "controle_h3": _controle_du_plan(jid, plan, demande),
    }
    depart = _provenance_depart(jid, demande, resume.get("invite", ""),
                                {k: demande.get(k) for k in REGLAGES_PROVENANCE})
    if depart:
        fiche["provenance"] = depart
    if precedent:
        fiche["provenance_suite"] = _verifier_suite_avant(jid, precedent)
        # « source » hachée au départ : le raccord est fait de ce fichier-là ; haché à la fin, un clip source
        # remplacé ou rechaîné entre-temps ferait passer un faux lien (revue W3 de dsh3-14)
        try:
            source = _video_h3_octets(precedent)
            if depart and source is not None:
                depart["empreintes"]["source"] = provenance.empreinte_fichier(source)
        except Exception as exc:  # noqa: BLE001 -- la provenance ne retient jamais un clip
            log.warning("provenance %s : source non hachée au départ (%r)", jid, exc)
    if ou == "maison":
        # Le résumé vient de `preparer`, écrit pour Modal : ici, ni carte louée ni prix.
        resume.update(carte="ici", cout_max_usd=0.0, prix_estime_usd=0.0)
        fiche.update(machine="comfy", attente_carte=True, provider_effective="maison",
                     attente_motif="En file pour la carte de cet ordinateur.")
    write_job(jid, fiche)
    code = (tour360_chaine.construire_script if relais else video_h3.construire_script)(demande)
    return jid, (jid, code, precedent, retirer, ou)


@app.post("/video-h3/prolonger")
async def video_h3_prolonger(request: Request, authorization: Optional[str] = Header(default=None)):
    """Un plan de plus après un clip H3 réussi (PLAN 18.9, V2).

    Par la dernière image du clip par défaut ; par tronçon si l'option
    H3_MOTION_CONTEXT est mise et que le clip a gardé son latent."""
    _h3_ou_404()
    auth(authorization)
    _garde_licence_h3()
    payload = await request.json()
    precedent = str(payload.get("precedent") or "")
    if not re.fullmatch(r"[0-9a-f]{32}", precedent):
        raise HTTPException(400, "Clip à prolonger illisible.")
    try:
        avant = read_job(precedent)
    except HTTPException as exc:
        raise HTTPException(404, "Ce clip n'existe plus sur ce Studio.") from exc
    derniere = fin = None
    if avant.get("status") == "succeeded":
        chemin = _video_h3_octets(precedent)
        if not chemin:
            raise HTTPException(404, "La vidéo de ce clip n'est plus sur ce Studio.")
        try:
            derniere, fin = _derniere_et_raccord(chemin.read_bytes(), ambiance=_ambiance_du_lieu(payload))
        except montage.MontageImpossible as exc:
            raise HTTPException(503, str(exc)) from exc
    try:
        plan = video_h3.preparer_prolonger(payload, avant, derniere, fin_b64=fin)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return _lancer_h3(plan, precedent, retirer=video_h3.images_a_retirer(plan), ou=_ou_h3(payload))


@app.post("/video-h3/gros-plan")
async def video_h3_gros_plan(request: Request, authorization: Optional[str] = Header(default=None)):
    """Un gros plan sur un personnage à la seconde X d'un film H3 (07/10, propriétaire : « i want a close up on
    leila (soft or hard cut) at second xxx »). Le film est coupé à X, la suite part de sa fin comme « Prolonger »
    (fiche du personnage, sa tenue du film si `tenue` est donnée), la caméra avance jusqu'au gros plan et s'y tient ;
    `coupe` « franche » ôte le travelling au recollage (`recoller_h3`). Champs : precedent, seconde, fiche, coupe,
    replique, tenue, et ceux de « Prolonger » (longueur, graine, langue, ou)."""
    _h3_ou_404()
    auth(authorization)
    _garde_licence_h3()
    corps = await request.json()
    precedent = str(corps.get("precedent") or "")
    if not re.fullmatch(r"[0-9a-f]{32}", precedent):
        raise HTTPException(400, "Film illisible.")
    try:
        avant = read_job(precedent)
    except HTTPException as exc:
        raise HTTPException(404, "Ce film n'existe plus sur ce Studio.") from exc
    chemin = _video_h3_octets(precedent) if avant.get("status") == "succeeded" else None
    if not chemin:
        raise HTTPException(404, "La vidéo de ce film n'est pas (ou plus) sur ce Studio.")
    try:
        fiche = video_h3.fiche_lire(str(corps.get("fiche") or ""))
    except ValueError as exc:
        raise HTTPException(404, "Fiche du personnage introuvable.") from exc
    tenue = str(corps.get("tenue") or "").strip()
    photo = (video_h3.fiche_tenue_vue(fiche["id"], tenue, "visage_face")
             or video_h3.fiche_tenue_image(fiche["id"], tenue)) if tenue else None
    if tenue and not photo:
        raise HTTPException(400, "Cette tenue n'a pas encore de photo sur la fiche.")
    film, total = chemin.read_bytes(), montage.images(chemin)
    coupe = str(corps.get("coupe") or "douce")
    try:
        payload = video_h3.payload_gros_plan(corps, fiche, photo)
        n = video_h3.image_de_coupe(corps.get("seconde"), total)
        tete = montage.extraire(film, 0, n) if n < total else film
        v = avant.get("video") or {}
        tete_jid = _film_h3(tete, {k: x for k, x in {
            "mode": "coupe", "mode_titre": "Film coupé à %.2f s" % (n / video_h3.IMAGES_PAR_SECONDE),
            "invite": v.get("invite", ""), "plans": v.get("plans"), "chaine": v.get("chaine"),
            "source": precedent}.items() if x is not None}, "Gros plan : film coupé")
        derniere, fin = _derniere_et_raccord(tete, ambiance=_ambiance_du_lieu(payload))
        plan = video_h3.preparer_prolonger(payload, read_job(tete_jid), derniere, fin_b64=fin)
    except montage.MontageImpossible as exc:
        raise HTTPException(503, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    plan["resume_public"].update(
        mode_titre="Gros plan sur %s (coupe %s)" % (fiche["nom"], coupe),
        gros_plan={"coupe": coupe, "fiche": fiche["id"], "seconde": round(n / video_h3.IMAGES_PAR_SECONDE, 2),
                   "source": precedent})
    return _lancer_h3(plan, tete_jid, retirer=video_h3.images_a_retirer(plan), ou=_ou_h3(payload))


def _ambiance_du_lieu(payload: dict) -> Optional[bytes]:
    """La piste son du décor du plan (fiche du lieu), si elle existe et que `decor_son` n'est pas éteint."""
    if not payload.get("decor") or payload.get("decor_son") is False:
        return None
    return video_h3.fiche_son_lieu(payload["decor"])


def _derniere_et_raccord(video: bytes, fin_vue: Optional[bytes] = None, ambiance: Optional[bytes] = None) -> tuple:
    """La dernière image (base64) et les video_h3.RACCORD_IMAGES dernières images avec
    leur son (mp4 base64) : une suite en « Références » (raccord) ou par tronçon les épingle à
    son début (30/09). Une voix y est remplacée par la fin de `ambiance` (la piste du lieu), à
    défaut par un silence."""
    fin_vue = fin_vue if fin_vue is not None else montage.derniere_image(video)
    raccord = montage.fin(video, video_h3.RACCORD_IMAGES)
    # 02/10, film 4, plan 2, deux prises : le plan 1 finit sur « Parfaite ! » (9,2-9,8 s), dans le
    # raccord ; H3 a continué à faire parler Leila 4 à 5 s (anglais puis français sans suite), malgré
    # la consigne écrite. Une voix dans le raccord est tue : ses images restent, et elles sont
    # retirées au recollage ; les voix viennent des fiches.
    try:
        # 05/10, clip 10 K : la fin de l'ambiance du lieu à la place de la voix, le plan suivant
        # continue le jardin sans réplique inventée (« ça fonctionne », propriétaire).
        if montage.passages_de_voix(raccord):
            raccord = montage.sous_ambiance(raccord, ambiance) if ambiance else montage.taire(raccord)
    except montage.MontageImpossible:
        pass   # une aide : sans elle, le raccord part tel quel, comme avant le 02/10
    return base64.b64encode(fin_vue).decode(), base64.b64encode(raccord).decode()


@app.post("/video-h3/image")
async def video_h3_image(request: Request, authorization: Optional[str] = Header(default=None)):
    """La première ou la dernière image, par l'image du Studio (routeur, Gemini).

    Demande du propriétaire, 27/09/2026 : créer ces images dans le Studio ou
    les téléverser, au choix. Gratuit (palier gratuit de Google) ; rien n'est
    loué. La page recadre ensuite l'image à la taille du clip.
    """
    _h3_ou_404()
    auth(authorization)
    corps = await request.json()
    try:
        demande, texte = video_h3.demande_image(corps.get("texte", ""), corps.get("ameliorations") or [],
                                                corps.get("fiches") or [])
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"image": await _image_du_studio(demande), "texte": texte}


@app.post("/video-h3/depart")
async def video_h3_depart(request: Request, authorization: Optional[str] = Header(default=None)):
    """L'image de départ d'un plan « coupe » de scénario : créée par l'image du
    Studio (avec les photos des fiches), ou téléversée (champ `image`). Gardée
    sur le Studio ; le plan n'en porte que le numéro. Gratuit, rien n'est loué.
    Demande du propriétaire, 28/09 : « l'image générée par Studio n'est jamais
    utilisée dans le scénario : c'est pas normal »."""
    _h3_ou_404()
    auth(authorization)
    return await _creer_depart(await request.json())


async def _creer_depart(corps: dict) -> dict:
    """La route ci-dessus, aussi appelée par le tournage pour le plan 1 (01/10)."""
    # Un personnage hors champ au début du plan n'est pas joint à l'image (01/10).
    if isinstance(corps.get("fiches"), list) and isinstance(corps.get("elements"), list):
        corps["fiches"] = video_h3.fiches_au_depart([str(f) for f in corps["fiches"]], corps["elements"],
                                                    str(corps.get("texte") or ""))
    # La tenue du plan (29/09) : `plans` (les textes du film) et `plan` (son numéro, 1…)
    # donnent à l'image de départ la même tenue que celle du plan tourné.
    tenues = {}
    if not corps.get("image") and corps.get("fiches") and isinstance(corps.get("plans"), list):
        plans = [{"image_paroles": str(p)} for p in corps["plans"][:video_h3.SCENARIO_PLANS_MAX]]
        try:
            k = int(corps.get("plan") or 0) - 1
            ids = [str(f) for f in corps["fiches"]]
            # Lot 17 (22/10, plan 2) : d'abord la tenue que la fiche garde et que le texte du plan écrit, sans le
            # chat (il l'avait écrite autrement : photo « neuve » chez Google, 402, Qwen jamais atteint). Le chat pour
            # les autres seulement ; une tenue inconnue d'un film tourné ici se fait par Qwen et son juge, jamais par
            # le routeur.
            texte_plan = plans[k]["image_paroles"] if 0 <= k < len(plans) else ""
            for fid in ids:
                gardee = video_h3.tenue_du_texte(fid, texte_plan) if texte_plan else None
                b64 = video_h3.fiche_tenue_image(fid, gardee) if gardee else None
                if b64:
                    tenues[fid] = b64
            autres = [f for f in ids if f not in tenues]
            ou = "maison" if _QWEN_OU.get() == "maison" else None
            for fid, par_plan in ((await _tenues_des_plans(autres, plans)) if autres else {}).items():
                if 0 <= k < len(par_plan) and par_plan[k]:
                    tenues[fid] = (await _photo_de_tenue(fid, par_plan[k], ou, []))[0]
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, "Plans ou fiches illisibles.") from exc
    try:
        if corps.get("image"):
            image, texte = str(corps["image"]), ""
        else:
            demande, texte = video_h3.demande_image(corps.get("texte", ""), corps.get("ameliorations") or [],
                                                    corps.get("fiches") or [], corps.get("decor"), tenues,
                                                    coupe=corps.get("coupe") is True, lieu=corps.get("lieu"),
                                                    fin_de=corps.get("fin_de"), meubles=corps.get("meubles"),
                                                    a_eviter=corps.get("a_eviter") or [])
            image = None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    moteur = "téléversée"
    if image is None:
        image, moteur = await _image_de_depart(demande)
    try:
        did = video_h3.depart_poser(image)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"id": did, "image": image, "texte": texte, "moteur": moteur}


@app.get("/video-h3/depart/{did}")
def video_h3_depart_voir(did: str, authorization: Optional[str] = Header(default=None)):
    _h3_ou_404()
    auth(authorization)
    try:
        octets = video_h3.depart_lire(did)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    genre = next((g for debut, g in ((b"\x89PNG", "png"), (b"\xff\xd8\xff", "jpeg"), (b"RIFF", "webp"))
                  if octets.startswith(debut)), "png")
    return {"image": "data:image/%s;base64," % genre + base64.b64encode(octets).decode()}


# Où dessine Qwen : « maison » (la carte d'ici) pour le maître et le dépliage d'un film tourné ici, posé par leurs
# routes d'après `ou` ; « modal » partout ailleurs. Nuit du 08/10 (dsh3-14) : le film d151, tourné ici, louait
# une A100-80GB chez Modal pour chaque image de départ.
from contextvars import ContextVar   # ici et non en tête : PLAN.md renvoie à des numéros de ligne de ce fichier

_QWEN_OU: ContextVar = ContextVar("qwen_ou", default="modal")
# Lot 14 (21/10) : « fournisseur modèle » du dernier chat réussi de cette demande (_chat_du_studio) ; "" sans en-tête.
_CHAT_REPONDU: ContextVar = ContextVar("chat_repondu", default="")


async def _qwen_ici(code: str, quoi: str) -> bytes:
    """Un dessin Qwen-Image 2.1 (script de retouche_qwen, `maison=True`) sur la carte d'ici, à son tour dans la
    file de la carte, comme le personnage peint d'un tour : rien de loué. HTTPException s'il ne rend rien."""
    try:
        sortie = await asyncio.to_thread(_tour360_ici, "qwen-ici-" + uuid.uuid4().hex[:12], code, quoi, quoi)
    except tour360.Arret as exc:
        raise HTTPException(503, str(exc)) from exc
    if "retouche.png" not in sortie:
        raise HTTPException(502, "%s n'a rien rendu." % quoi)
    return sortie["retouche.png"]


async def _image_de_depart(demande: dict) -> tuple:
    """(data-URI, moteur) de l'image de départ d'un plan : Qwen-Image 2.1 sur Modal d'abord
    (propriétaire, 05/10 : « qwen est meilleur pour le job » ; jalon 0 bis, clip 6 : ArcFace 0,562
    contre 0,408), sur la carte d'ici pour un film tourné ici (_QWEN_OU) ; l'image du routeur (Gemini,
    gratuite) si Qwen manque, refuse ou n'a plus de budget. H3_DEPART_QWEN=false garde le routeur seul."""
    ici = _QWEN_OU.get() == "maison"
    if (ici or modal_configured()) and os.getenv("H3_DEPART_QWEN", "true").strip().lower() != "false":
        try:
            base, refs, texte = retouche_qwen.depuis_demande_image(demande, demande.get("lieu_jointe"))
            png = await _qwen_image(base, refs, texte)
            return "data:image/png;base64," + base64.b64encode(png).decode(), "Qwen-Image 2.1"
        except (HTTPException, ValueError) as exc:
            detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
            print("[depart] Qwen indisponible, image du routeur : %s" % str(detail)[:300], flush=True)
    return await _image_du_studio(demande), "Gemini (routeur)"


async def _qwen_image(base: bytes, refs: list, texte: str, toile_seule: bool = False, graine: int = None,
                      lora: dict = None, buste: bool = False) -> bytes:
    """Un dessin Qwen-Image 2.1 sur une carte Modal (le script de retouche_qwen), compté sur « video » ; sur la
    carte d'ici pour un film tourné ici (_QWEN_OU). `toile_seule` : sans photo (la plaque d'un lieu). `graine` :
    tirée au hasard si absente. `lora`, `buste` (lot 3, vues de 3/4 d'une tenue) : la carte d'ici seulement."""
    if graine is None:
        graine = int.from_bytes(os.urandom(4), "big")
    if _QWEN_OU.get() == "maison":
        return await _qwen_ici(retouche_qwen.construire_script(base, refs, texte, graine, maison=True,
                                                               toile_seule=toile_seule, lora=lora, buste=buste),
                               "L'image de départ Qwen")
    if lora or buste:
        raise HTTPException(400, "La LoRA des angles ne tourne que sur la carte d'ici, jamais chez Modal.")
    jid = "depart-" + uuid.uuid4().hex[:12]
    code = retouche_qwen.construire_script(base, refs, texte, graine, toile_seule=toile_seule)
    try:
        budget_modal.verifier("video", retouche_qwen.GPU, retouche_qwen.DUREE_MAX_S, retouche_qwen.MEMOIRE_MB,
                              quoi="L'image de départ Qwen", coeurs=retouche_qwen.COEURS)
    except budget_modal.BudgetDepasse as exc:
        raise HTTPException(429, str(exc)) from exc
    debut = time.time()
    try:
        res = await asyncio.to_thread(
            modal_execute, jid, code, True, True, gpu_type=retouche_qwen.GPU, timeout_s=retouche_qwen.DUREE_MAX_S,
            memory_mb=retouche_qwen.MEMOIRE_MB, coeurs=retouche_qwen.COEURS, paquets=retouche_qwen.PAQUETS,
            apt=video_h3.APT, commandes=video_h3.commandes(), volume=video_h3.VOLUME,
            point_de_montage=video_h3.POINT_DE_MONTAGE, usage=None)
    except BackendUnavailable as exc:
        raise HTTPException(503, "Image Qwen : %s" % str(exc)[:300]) from exc
    finally:
        budget_modal.consommer("video", retouche_qwen.GPU, time.time() - debut, retouche_qwen.MEMOIRE_MB,
                               coeurs=retouche_qwen.COEURS, cle=jid)
    sortie = next((a for a in res.get("artifacts") or []
                   if str(a.get("name", "")).endswith("retouche.png") and not a.get("skipped")), None)
    if res.get("exit_code") != 0 or not sortie:
        raise HTTPException(502, retouche_qwen.phrase_d_echec(res.get("stderr", "")) or
                            "L'image Qwen n'a rien rendu : %s" % str(res.get("stderr") or "")[-200:])
    return (JOBS / jid / "modal-output" / sortie["name"]).read_bytes()


async def _image_du_studio(demande: dict) -> str:
    """Une image par le routeur (Gemini) ; rend son data-URI ou lève une HTTPException."""
    demande = {k: v for k, v in demande.items() if k != "lieu_jointe"}   # propre à Qwen
    cle = os.getenv("FREE_TIER_MANAGER_KEY", "").strip()
    if not cle:
        raise HTTPException(503, "L'image du Studio n'est pas joignable d'ici : la clé interne du "
                                 "routeur manque. Téléversez l'image à la place.")
    try:
        async with httpx.AsyncClient(timeout=200) as client:
            r = await client.post(ROUTEUR_INTERNE + "/v1/images/generations",
                                  headers={"Authorization": "Bearer " + cle, "X-Studio-Interne": "1"},
                                  json=demande)
    except httpx.HTTPError as exc:
        raise HTTPException(502, "L'image du Studio ne répond pas (%s)." % type(exc).__name__) from exc
    try:
        d = r.json()
    except ValueError:
        d = {}
    if r.status_code >= 400:
        detail = d.get("detail") if isinstance(d.get("detail"), str) else "refus sans détail"
        raise HTTPException(r.status_code if r.status_code in (400, 503) else 502,
                            "L'image du Studio a refusé : " + detail)
    images = [x.get("url") for x in d.get("data") or [] if str(x.get("url", "")).startswith("data:image/")]
    if not images:
        raise HTTPException(502, "L'image du Studio n'a rendu aucune image.")
    return images[0]


# --- Scénario monté après coup (PLAN 18.9) : des clips réussis, recollés dans l'ordre ---

def _clips_h3() -> list:
    """Les clips H3 réussis de ce Studio dont la vidéo est encore là, du plus récent au plus ancien."""
    clips = []
    for p in sorted(JOBS.glob("*/job.json"), key=_date_de_fiche, reverse=True):
        try:
            job = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        v = job.get("video") if isinstance(job, dict) else None
        if not isinstance(v, dict) or not str(v.get("moteur", "")).startswith("MiniMax H3"):
            continue
        if job.get("status") != "succeeded" or not _video_h3_octets(job.get("id", "")):
            continue
        clips.append({"id": job["id"], "invite": v.get("invite", ""), "secondes": v.get("secondes"),
                      "cree_a": job.get("created_at"), "fiche": (v.get("fiche") or {}).get("nom"),
                      "mode": v.get("mode", ""), "mo": _mo_du_film(job["id"]),
                      "video_url": f"/video/jobs/{job['id']}/fichier?cle={jeton_video(job['id'])}"})
    return clips


def _mo_du_film(jid: str) -> Optional[float]:
    chemin = _video_h3_octets(jid)
    return round(chemin.stat().st_size / 1e6, 1) if chemin else None


# Les films en haute définition : agrandis (4K, 1080p) ou fluidifiés à 60 images/s (06/10, fluide.py).
MOTEURS_HD = ("SeedVR2 (agrandissement)", fluide.MOTEUR)


def _films_hd() -> list:
    """Les films et clips agrandis (4K, 1080p) réussis, du plus récent au plus ancien. Ils
    n'entrent pas dans un montage de clips 480p, mais la page doit les retrouver : le
    30/09/2026, le film campus finalisé en 4K n'était plus visible nulle part dans le
    Studio une fois le bloc « Finaliser » refermé (« 4k dans studio »). Les morceaux d'une
    finalisation (champ `passages`) ne sont pas des films : seul le film recollé l'est."""
    films = []
    for p in sorted(JOBS.glob("*/job.json"), key=_date_de_fiche, reverse=True):
        try:
            job = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        v = job.get("video") if isinstance(job, dict) else None
        if not isinstance(v, dict) or v.get("moteur") not in MOTEURS_HD or v.get("passages"):
            continue
        if job.get("status") != "succeeded" or not _video_h3_octets(job.get("id", "")):
            continue
        films.append({"id": job["id"], "titre": job.get("titre") or "", "echelle": v.get("echelle", ""),
                      "secondes": v.get("secondes"), "cree_a": job.get("created_at"),
                      "compression": v.get("compression"), "mo": _mo_du_film(job["id"]),
                      "video_url": f"/video/jobs/{job['id']}/fichier?cle={jeton_video(job['id'])}"})
    return films


@app.get("/video-h3/clips")
def video_h3_clips(authorization: Optional[str] = Header(default=None)):
    _h3_ou_404()
    auth(authorization)
    return {"clips": _clips_h3(), "clips_max": video_h3.MONTAGE_CLIPS_MAX, "chansons": _chansons_pretes(),
            "films_hd": _films_hd()}


# --- Agrandir un clip ou un film H3, visages compris (SeedVR2, agrandir.py) --------

def _agrandir_source(jid: str) -> tuple:
    """Le fichier et le nombre d'images d'un clip ou d'un film H3 de ce Studio."""
    if jid not in {c["id"] for c in _clips_h3()}:
        raise HTTPException(404, "Clip ou film H3 introuvable.")
    chemin = _video_h3_octets(jid)
    try:
        images = montage.images(chemin)
    except montage.MontageImpossible as exc:
        raise HTTPException(422, str(exc)) from exc
    return chemin, images


def _agrandir_coupes(images: int, sid: str) -> list:
    """Aux fins de plans du scénario quand il est donné et qu'il décrit bien ce film ;
    sinon en parts égales. Un raccord coupé au milieu d'un plan se verrait."""
    fins = []
    if sid:
        try:
            fins = _fins_images(video_h3.scenario_lire(sid))
        except ValueError:
            fins = []
        if not fins or abs(fins[-1] - images) > 2:
            fins = []
    return agrandir.bornes(images, fins)


@app.get("/video-h3/agrandir/prix")
def video_h3_agrandir_prix(job: str = Query(...), authorization: Optional[str] = Header(default=None)):
    """Ce que coûterait chaque agrandissement, affiché AVANT de louer."""
    _h3_ou_404()
    auth(authorization)
    _, images = _agrandir_source(job)
    echelles = []
    for e in agrandir.ECHELLES:
        try:
            echelles.append(agrandir.prix(images, e))
        except ValueError as exc:
            echelles.append({"echelle": e, "titre": agrandir.ECHELLES[e]["titre"], "refus": str(exc)})
    return {"images": images, "echelles": echelles, "budget": budget_modal.vue("video")}


def run_agrandir(jid: str, code: str, delai: int, echelle: str = "x2"):
    """L'agrandissement chez Modal (SeedVR2 ×2 ; FlashVSR en 4K depuis le 07/10, agrandir.machine) ; le temps de
    location est encaissé même en échec."""
    debut = time.time()
    m = agrandir.machine(echelle)
    job = read_job(jid)
    job.update({"status": "running", "started_at": debut, "provider_effective": "modal"})
    write_job(jid, job)
    try:
        finish_execution(jid, "modal", modal_execute(
            jid, code, True, True,
            gpu_type=m["gpu"],
            timeout_s=delai,
            memory_mb=m["memoire_mb"],
            coeurs=m["coeurs"],
            **agrandir.image(echelle),
            volume=video_h3.VOLUME,
            point_de_montage=video_h3.POINT_DE_MONTAGE,
            # Compté juste en dessous, sur l'usage « video » : pas deux fois.
            usage=None,
        ))
    except BackendUnavailable as exc:
        terminer_en_echec(jid, str(exc)[:1000])
    finally:
        etat = budget_modal.consommer("video", m["gpu"], time.time() - debut,
                                      m["memoire_mb"], coeurs=m["coeurs"], cle=jid)
        job = read_job(jid)
        job["budget"] = etat
        if job.get("status") == "failed" and not job.get("error"):
            phrase = agrandir.phrase_d_echec(job.get("stderr", ""))
            if phrase:
                job["error"] = phrase
        write_job(jid, job)


def run_agrandir_maison(jid: str, code: str):
    """L'agrandissement sur la carte d'ici (01/10) : la file de la carte, puis la machine
    H3 d'ici, avec FlashVSR depuis le 03/10 (agrandir._SCRIPT_MAISON). Rien à encaisser."""
    if not attendre_la_carte(jid):
        return
    try:
        job = read_job(jid)
        job.update({"status": "running", "started_at": time.time(), "provider_effective": "maison",
                    "attente_carte": False, "file_position": None})
        write_job(jid, job)
        try:
            finish_execution(jid, "maison", maison_execute(jid, code, secondes=video_h3.MAISON_DUREE_MAX_S,
                                                           url=WORKER_COMFY_URL))
        except BackendUnavailable as exc:
            terminer_en_echec(jid, str(exc)[:1000])
    finally:
        file_carte.rendre(jid)
    job = read_job(jid)
    if job.get("status") == "failed" and not job.get("error"):
        phrase = agrandir.phrase_d_echec(job.get("stderr", ""))
        if phrase:
            job["error"] = phrase
        write_job(jid, job)


@app.post("/video-h3/agrandir")
async def video_h3_agrandir(request: Request, authorization: Optional[str] = Header(default=None)):
    """{job, echelle ("x2" ou "4k"), scenario?} : un travail neuf, dont la vidéo est
    l'agrandie. Le clip d'origine n'est pas touché. Rien n'est loué si le prix au
    pire dépasse ce qui reste."""
    _h3_ou_404()
    auth(authorization)
    corps = await request.json()
    source = str(corps.get("job") or "")
    echelle = str(corps.get("echelle") or "")
    chemin, images = _agrandir_source(source)
    try:
        devis = agrandir.prix(images, echelle)
        coupes = _agrandir_coupes(images, str(corps.get("scenario") or ""))
        video = chemin.read_bytes()
        code = agrandir.construire_script(video, echelle, coupes,
                                          taille=montage.taille(video) if echelle == "4k" and agrandir.FLASHVSR_CHEZ_MODAL else None)
    except (ValueError, montage.MontageImpossible) as exc:
        raise HTTPException(422, str(exc)) from exc
    _modal_ou_refus()
    m = agrandir.machine(echelle)
    try:
        budget_modal.verifier("video", m["gpu"], devis["delai_s"], m["memoire_mb"],
                              quoi="L'agrandissement", coeurs=m["coeurs"])
    except budget_modal.BudgetDepasse as exc:
        raise HTTPException(429, str(exc)) from exc
    jid = uuid.uuid4().hex
    origine = read_job(source)
    write_job(jid, {
        "id": jid, "provider": "modal", "title": "Free AI Studio agrandissement", "gpu": True,
        "internet": True, "status": "queued", "created_at": time.time(), "artifacts": [],
        # Pas « MiniMax H3 » : une vidéo agrandie n'entre pas dans un montage de clips 480p.
        "video": {"moteur": "SeedVR2 (agrandissement)", "modele": agrandir.modele(echelle), "source": source,
                  "echelle": echelle, "morceaux": len(coupes) - 1, "devis": devis,
                  "secondes": round(images / video_h3.IMAGES_PAR_SECONDE, 2)},
        "titre": ((origine.get("titre") or "Vidéo H3") + " — " + devis["titre"])[:200],
    })
    threading.Thread(target=run_agrandir, args=(jid, code, devis["delai_s"]), daemon=True).start()
    return read_job(jid)


# --- Refaire les visages petits d'un clip H3 (FaceRefine, visages.py) ----------------

def _visages_bornes(images: int, de, a, sid: str = "", plan=None) -> tuple:
    """Les images [de, a) à traiter : un plan du scénario quand il est donné (le clip
    d'une « suite » contient aussi les plans d'avant), sinon celles demandées, sinon tout."""
    if sid and plan is not None:
        try:
            fins = _fins_images(video_h3.scenario_lire(sid))
            k = int(plan)
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, "Plan ou scénario illisible.") from exc
        if not 1 <= k <= len(fins):
            raise HTTPException(400, "Ce scénario n'a pas de plan %d." % k)
        de, a = (fins[k - 2] if k > 1 else 0), fins[k - 1]
    try:
        de, a = int(de or 0), int(a or images)
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, "Bornes illisibles.") from exc
    if not 0 <= de < a <= images:
        raise HTTPException(400, "Ce passage n'est pas dans la vidéo (%d images)." % images)
    return de, a


@app.get("/video-h3/visages/prix")
def video_h3_visages_prix(job: str = Query(...), sujets: int = Query(1), de: Optional[int] = Query(None),
                          a: Optional[int] = Query(None), scenario: str = Query(""),
                          plan: Optional[int] = Query(None), authorization: Optional[str] = Header(default=None)):
    """Ce que coûterait de refaire les visages, affiché AVANT de louer."""
    _h3_ou_404()
    auth(authorization)
    _, images = _agrandir_source(job)
    video = read_job(job).get("video") or {}
    scenario = scenario or str(video.get("scenario") or "")
    de, a = _visages_bornes(images, de, a, scenario, plan)
    try:
        devis = visages.prix(a - de, sujets)
    except ValueError as exc:
        devis = {"refus": str(exc)}
    return {"de": de, "a": a, "images": images, "devis": devis, "choix": list(visages.CHOIX),
            "fiches": _visages_fiches(video), "scenario": scenario, "plans": _visages_plans(scenario, images),
            "budget": budget_modal.vue("video")}


def _visages_fiches(video: dict) -> list:
    """Les personnes du clip, dans l'ordre du clip ; sinon toutes celles du casting.
    Un objet n'a pas de visage à refaire."""
    connues = {f["id"]: f for f in video_h3.fiches_liste()}
    ids = [f.get("id") for f in video.get("fiches") or [] if isinstance(f, dict)] or list(connues)
    return [{"id": i, "nom": connues[i]["nom"]} for i in ids
            if i in connues and connues[i]["genre"] == "personne" and connues[i]["angles"]]


def _visages_plans(sid: str, images: int) -> list:
    """Les plans du scénario présents dans cette vidéo : une suite contient aussi ceux d'avant."""
    if not sid:
        return []
    try:
        fins = _fins_images(video_h3.scenario_lire(sid))
    except (ValueError, OSError):
        return []
    debuts = [0] + fins[:-1]
    return [{"plan": k + 1, "de": d, "a": f} for k, (d, f) in enumerate(zip(debuts, fins)) if d < f <= images]


def run_visages(jid: str, code: str, delai: int):
    """Les visages chez Modal ; le temps de location est encaissé même en échec."""
    debut = time.time()
    job = read_job(jid)
    job.update({"status": "running", "started_at": debut, "provider_effective": "modal"})
    write_job(jid, job)
    try:
        finish_execution(jid, "modal", modal_execute(
            jid, code, True, True, gpu_type=visages.GPU, timeout_s=delai, memory_mb=visages.MEMOIRE_MB,
            coeurs=visages.COEURS, paquets=visages.PAQUETS, apt=video_h3.APT, commandes=visages.COMMANDES,
            volume=video_h3.VOLUME, point_de_montage=video_h3.POINT_DE_MONTAGE,
            usage=None))   # compté juste en dessous, sur l'usage « video »
    except BackendUnavailable as exc:
        terminer_en_echec(jid, str(exc)[:1000])
    finally:
        etat = budget_modal.consommer("video", visages.GPU, time.time() - debut, visages.MEMOIRE_MB,
                                      coeurs=visages.COEURS, cle=jid)
        job = read_job(jid)
        job["budget"] = etat
        _visages_avertir(job)
        if job.get("status") == "failed" and not job.get("error"):
            phrase = visages.phrase_d_echec(job.get("stderr", ""))
            if phrase:
                job["error"] = phrase
        write_job(jid, job)


def _visages_avertir(job: dict) -> None:
    """Relit le rapport du suiveur : un passant suivi à la place du personnage se voit là."""
    ligne = next((l for l in (job.get("stdout") or "").splitlines() if l.startswith("VISAGES ")), "")
    try:
        rapports = json.loads(ligne[len("VISAGES "):]).get("rapports") or []
    except ValueError:
        return
    connues = {f["id"]: f["nom"] for f in video_h3.fiches_liste()}
    noms = [connues.get(s.get("fiche"), "Personnage %d" % (i + 1))
            for i, s in enumerate((job.get("video") or {}).get("sujets") or [])]
    dits = visages.avertissements(rapports, noms)
    if dits:
        job["avertissements"] = dits


@app.post("/video-h3/visages")
async def video_h3_visages(request: Request, authorization: Optional[str] = Header(default=None)):
    """{job, sujets: [{fiche, choix}], scenario?, plan? | de?, a?} : un travail neuf, dont
    la vidéo est le passage avec les visages refaits. Le clip d'origine n'est pas touché.
    Rien n'est loué si le prix au pire dépasse ce qui reste."""
    _h3_ou_404()
    auth(authorization)
    _garde_licence_h3()
    corps = await request.json()
    source = str(corps.get("job") or "")
    chemin, images = _agrandir_source(source)
    de, a = _visages_bornes(images, corps.get("de"), corps.get("a"), str(corps.get("scenario") or ""),
                            corps.get("plan"))
    try:
        sujets = [(str(s["fiche"]), str(s.get("choix") or "largest_face")) for s in corps.get("sujets") or []]
        devis = visages.prix(a - de, len(sujets))
        code = visages.construire_script(chemin.read_bytes(), sujets, de, a)
    except (KeyError, TypeError, AttributeError) as exc:
        raise HTTPException(400, "Personnages illisibles : [{fiche, choix}].") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    _modal_ou_refus()
    try:
        budget_modal.verifier("video", visages.GPU, devis["delai_s"], visages.MEMOIRE_MB,
                              quoi="Refaire les visages", coeurs=visages.COEURS)
    except budget_modal.BudgetDepasse as exc:
        raise HTTPException(429, str(exc)) from exc
    jid = uuid.uuid4().hex
    origine = read_job(source)
    write_job(jid, {
        "id": jid, "provider": "modal", "title": "Free AI Studio visages", "gpu": True,
        "internet": True, "status": "queued", "created_at": time.time(), "artifacts": [],
        # Pas « MiniMax H3 » : ce n'est pas un clip tourné, il n'entre pas dans les montages.
        "video": {"moteur": "H3 FaceRefine (visages)", "source": source, "de": de, "a": a,
                  "sujets": [{"fiche": f, "choix": c} for f, c in sujets], "devis": devis,
                  "secondes": round((a - de) / video_h3.IMAGES_PAR_SECONDE, 2)},
        "titre": ((origine.get("titre") or "Vidéo H3") + " — visages refaits")[:200],
    })
    threading.Thread(target=run_visages, args=(jid, code, devis["delai_s"]), daemon=True).start()
    return read_job(jid)



# --- Finaliser un film validé : visages plan par plan, puis 4K plan par plan -----
# Demande du propriétaire, 30/09/2026 : « applique aussi après validation de la
# video le passage en 4k et l'amélioration des visages (en passant par le studio) ».
# Visages : les passages cochés passent en UNE location (un seul chargement des
# modèles, 30/09 : « autant avoir un seul chargement et en série »). 4K : la 4K du
# film entier dépasse une location (3613 s pour 2880), donc deux, en série. Chaque étape payante vérifie le
# budget avant de louer ; quand il manque, la finalisation attend (« attente de
# budget ») et reprend plus tard là où elle s'est arrêtée.

_FINALISATIONS_VIVANTES: set = set()   # les fils en cours ; un Studio redémarré les a perdus


def _finaliser_plans(images: int, plans) -> list:
    """Les plans à finaliser, bout à bout de 0 à la fin du film : un trou ou un
    chevauchement se verrait dans le film recollé. ValueError sinon. Sans plans, le film
    entier en un seul, sans visages (03/10 : le film automatique ne fait que l'agrandir)."""
    if plans is None or plans == []:
        plans = [{"de": 0, "a": images, "sujets": []}]
    if not isinstance(plans, list):
        raise ValueError("Donnez les plans du film : [{de, a, sujets}].")
    sortie, attendu = [], 0
    for k, p in enumerate(plans):
        try:
            de, a = int(p["de"]), int(p["a"])
            sujets = [(str(s["fiche"]), str(s.get("choix") or "largest_face")) for s in p.get("sujets") or []]
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ValueError("Plan %d illisible : {de, a, sujets: [{fiche, choix}]}." % (k + 1)) from exc
        if de != attendu or a <= de:
            raise ValueError("Les plans doivent se suivre sans trou depuis l'image 0 (plan %d)." % (k + 1))
        if len(sujets) > visages.SUJETS_MAX:
            raise ValueError("Plan %d : deux personnages au plus." % (k + 1))
        for _, choix in sujets:
            if choix not in visages.CHOIX:
                raise ValueError("Plan %d : place du personnage inconnue (%s)." % (k + 1, choix))
        sortie.append({"de": de, "a": a, "sujets": [{"fiche": f, "choix": c} for f, c in sujets],
                       "visages": None, "agrandi": None})
        attendu = a
    if attendu != images:
        raise ValueError("Les plans s'arrêtent à l'image %d, le film en a %d." % (attendu, images))
    return sortie


def _groupes(passages: list, tient) -> list:
    """Les passages [(k, images, sujets)] en locations successives : chacune en prend
    autant qu'elle peut, dans l'ordre (`tient` dit si une liste tient en une location).
    Une location = un seul chargement des modèles (30/09, « autant avoir un seul
    chargement et en série »)."""
    groupes = []
    for x in passages:
        if groupes and tient(groupes[-1] + [x]):
            groupes[-1].append(x)
        else:
            groupes.append([x])
    return groupes


def _tient_4k(echelle):
    return lambda g: agrandir.estimation_s(sum(n for _, n, _ in g), echelle) <= agrandir.DUREE_MAX_S * 0.8


def _tient_visages(g) -> bool:
    return visages.tient_en_une_location([(n, s) for _, n, s in g])


def _finaliser_devis(plans: list, echelle: str) -> dict:
    """La somme des devis des locations ; ValueError si un passage est trop long seul."""
    estime = pire = 0.0
    avec = [(k, p["a"] - p["de"], len(p["sujets"])) for k, p in enumerate(plans) if p["sujets"]]
    groupes = _groupes(avec, _tient_visages)
    for g in groupes:
        d = visages.prix_passages([(n, s) for _, n, s in g])
        estime, pire = estime + d["estime_usd"], pire + d["pire_usd"]
    locations = len(groupes)
    if echelle:
        tous = [(k, p["a"] - p["de"], 0) for k, p in enumerate(plans)]
        groupes = _groupes(tous, _tient_4k(echelle))
        for g in groupes:
            d = agrandir.prix(sum(n for _, n, _ in g), echelle)
            estime, pire = estime + d["estime_usd"], pire + d["pire_usd"]
        locations += len(groupes)
    return {"estime_usd": round(estime, 2), "pire_usd": round(pire, 2), "locations": locations}


def _finaliser_devis_maison(plans: list, echelle: str) -> dict:
    """La 4K sur la carte d'ici (01/10) : rien à payer ; ValueError pour ce qu'elle ne fait
    pas (les visages, ×2 jamais mesuré ici) ou pour un passage trop long seul."""
    if any(p["sujets"] for p in plans):
        raise ValueError("Les visages ne se refont que chez Modal : finalisez-les là-bas, "
                         "ou agrandissez seulement ici.")
    if echelle != "4k":
        raise ValueError("Ici, seule la 4K a été mesurée sur la carte de cet ordinateur.")
    tous = [(k, p["a"] - p["de"], 0) for k, p in enumerate(plans)]
    if not all(agrandir.tient_maison(n) for _, n, _ in tous):
        raise ValueError("Un passage est trop long pour la carte d'ici en une fois : redécoupez le film.")
    groupes = _groupes(tous, _tient_4k_maison)
    return {"estime_usd": 0.0, "pire_usd": 0.0, "locations": len(groupes), "ici": True,
            "secondes_estimees": round(sum(agrandir.estimation_maison_s(sum(n for _, n, _ in g))
                                           for g in groupes))}


def _couper_pour_ici(plans: list) -> list:
    """01/10 : le plan 6 de « Leila et un martien » (243 images) faisait refuser la 4K
    ici (« redécoupez le film ») ; il a fallu le couper à la main. Un plan sans visage
    trop long pour une fois est partagé en parts égales qui tiennent."""
    sortie = []
    for p in plans:
        n = p["a"] - p["de"]
        if p["sujets"] or agrandir.tient_maison(n):
            sortie.append(p)
            continue
        parts = 2
        while parts < n and not agrandir.tient_maison(-(-n // parts)):
            parts += 1
        bornes = [p["de"] + round(k * n / parts) for k in range(parts + 1)]
        sortie += [dict(p, de=x, a=y) for x, y in zip(bornes, bornes[1:])]
    return sortie


def _tient_4k_maison(g) -> bool:
    return agrandir.tient_maison(sum(n for _, n, _ in g))


@app.post("/video-h3/finaliser")
async def video_h3_finaliser(request: Request, authorization: Optional[str] = Header(default=None)):
    """{job, plans: [{de, a, sujets: [{fiche, choix}]}], echelle ("4k", "x2" ou "")} :
    un travail de finalisation. Le film d'origine n'est pas touché."""
    _h3_ou_404()
    auth(authorization)
    corps = await request.json()
    source = str(corps.get("job") or "")
    echelle = str(corps.get("echelle") or "")
    _, images = _agrandir_source(source)
    try:
        plans = _finaliser_plans(images, corps.get("plans"))
        if echelle and echelle not in agrandir.ECHELLES:
            raise ValueError("Agrandissement non proposé.")
        if not echelle and not any(p["sujets"] for p in plans):
            raise ValueError("Rien à faire : ni visages ni agrandissement.")
        ou = _ou_h3(corps)
        if ou == "maison":
            plans = _couper_pour_ici(plans)
        devis = _finaliser_devis_maison(plans, echelle) if ou == "maison" else _finaliser_devis(plans, echelle)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if any(p["sujets"] for p in plans):
        _garde_licence_h3()
    if ou == "maison":
        ici = h3_ici({"fichiers": list(agrandir.FICHIERS_MAISON)})
        if not ici["possible"]:
            raise HTTPException(409, ici["motif"].replace("de H3", "de FlashVSR") + " Rien n'est parti ; "
                                     "choisissez Modal pour l'agrandir tout de suite (payant).")
    else:
        _modal_ou_refus()
    fid = uuid.uuid4().hex
    origine = read_job(source)
    write_job(fid, {
        "id": fid, "provider": "local", "title": "Free AI Studio finalisation", "gpu": False,
        "internet": False, "status": "queued", "created_at": time.time(), "artifacts": [],
        # Pas « MiniMax H3 » : la finalisation n'entre pas dans un montage de clips 480p.
        "video": {"moteur": "Finalisation (visages, agrandissement)", "source": source, "echelle": echelle,
                  "devis": devis, "ou": ou, "secondes": round(images / video_h3.IMAGES_PAR_SECONDE, 2)},
        "finalisation": {"plans": plans, "film_visages": None, "film": None, "etape": ""},
        "titre": ((origine.get("titre") or "Vidéo H3") + " — finalisée")[:200],
    })
    _finaliser_lancer(fid)
    return read_job(fid)


@app.post("/video-h3/finaliser/{fid}/reprendre")
def video_h3_finaliser_reprendre(fid: str, authorization: Optional[str] = Header(default=None)):
    """Reprend une finalisation arrêtée (budget, échec, Studio redémarré) là où elle
    en était : les étapes réussies ne sont pas relouées."""
    _h3_ou_404()
    auth(authorization)
    job = read_job(fid)
    if "finalisation" not in job:
        raise HTTPException(404, "Finalisation introuvable.")
    if fid in _FINALISATIONS_VIVANTES:
        raise HTTPException(409, "Cette finalisation tourne déjà.")
    if job.get("status") == "succeeded":
        raise HTTPException(409, "Cette finalisation est terminée.")
    # Une étape louée qui tourne encore (reprise chez Modal après redémarrage) :
    # la refaire la paierait deux fois.
    etapes = [p.get(e) for p in job["finalisation"]["plans"] for e in ("visages", "agrandi")]
    if any(j and read_job(j).get("status") in ("queued", "running") for j in etapes):
        raise HTTPException(409, "Une étape de cette finalisation tourne encore : attendez sa fin.")
    if job["video"].get("ou") != "maison":
        _modal_ou_refus()
    job.update({"status": "queued", "error": ""})
    write_job(fid, job)
    _finaliser_lancer(fid)
    return read_job(fid)


def _finaliser_lancer(fid: str):
    _FINALISATIONS_VIVANTES.add(fid)
    threading.Thread(target=run_finaliser, args=(fid,), daemon=True).start()


def _reussi(jid) -> bool:
    return bool(jid) and read_job(jid).get("status") == "succeeded" and bool(_video_h3_octets(jid))


def _finaliser_noter(fid: str, **champs):
    job = read_job(fid)
    job["finalisation"].update(champs)
    write_job(fid, job)


def _finaliser_decoupe(source: str, sid: str, film: bytes, images: int) -> list:
    """Les passages proposés : coupés aux fins de plans du scénario, aux jointures des
    clips d'un montage, et aux coupes ou fondus vus dans l'image (montage.transitions) ;
    un passage trop long pour une machine est partagé en parts égales (agrandir.bornes).
    Un fondu au milieu d'un plan change les visages présents : chaque côté a les siens."""
    video = read_job(source).get("video") or {}
    fins = set()
    sid = sid or str(video.get("scenario") or "")
    if sid:
        try:
            f = _fins_images(video_h3.scenario_lire(sid))
        except (ValueError, OSError):
            f = []
        if f and abs(f[-1] - images) <= 2:
            fins |= set(f[:-1])
    somme = 0
    for c in video.get("clips") or []:
        somme += round(float((read_job(c).get("video") or {}).get("secondes") or 0) * video_h3.IMAGES_PAR_SECONDE)
        fins.add(somme)
    fins = {x for x in fins if 0 < x < images}
    vues = [t for t in montage.transitions(film)
            if all(abs(t - x) > montage.TRANSITION_PAS for x in fins | {0, images})]
    bornes = agrandir.bornes(images, sorted(fins | set(vues)))
    return [{"de": d, "a": a, "transition": d in vues} for d, a in zip(bornes, bornes[1:])]


@app.post("/video-h3/finaliser/prix")
async def video_h3_finaliser_prix(request: Request, authorization: Optional[str] = Header(default=None)):
    """{job, scenario?, plans?, echelle?} : sans plans, les passages proposés (avec une
    vignette chacun, pour voir qui s'y trouve) ; avec, le devis. Rien n'est loué."""
    _h3_ou_404()
    auth(authorization)
    corps = await request.json()
    source = str(corps.get("job") or "")
    echelle = str(corps.get("echelle") or "")
    chemin, images = _agrandir_source(source)
    video = read_job(source).get("video") or {}
    sortie = {"images": images, "fiches": _visages_fiches(video), "choix": list(visages.CHOIX),
              "echelles": [{"echelle": e, "titre": v["titre"]} for e, v in agrandir.ECHELLES.items()],
              "budget": budget_modal.vue("video"),
              # La 4K sur la carte d'ici (01/10) : offerte, ou pourquoi pas.
              "ici": h3_ici({"fichiers": list(agrandir.FICHIERS_MAISON)})}
    if corps.get("plans") is None:
        film = chemin.read_bytes()
        try:
            plans = await asyncio.to_thread(_finaliser_decoupe, source, str(corps.get("scenario") or ""),
                                            film, images)
            images_du_milieu = [(p["de"] + p["a"]) // 2 for p in plans]
            vues = await asyncio.to_thread(montage.vignettes, film, images_du_milieu)
        except montage.MontageImpossible as exc:
            raise HTTPException(503, str(exc)) from exc
        for p, v in zip(plans, vues):
            p["vignette"] = "data:image/jpeg;base64," + base64.b64encode(v).decode()
        sortie["plans"] = plans
        return sortie
    try:
        plans = _finaliser_plans(images, corps.get("plans"))
        if echelle and echelle not in agrandir.ECHELLES:
            raise ValueError("Agrandissement non proposé.")
        sortie["devis"] = (_finaliser_devis_maison(_couper_pour_ici(plans), echelle) if corps.get("ou") == "maison"
                           else _finaliser_devis(plans, echelle))
    except ValueError as exc:
        sortie["devis"] = {"refus": str(exc)}
    return sortie


def _extrait(jid: str, p: dict) -> bytes:
    """Le passage `p` dans la vidéo du travail `jid`, qui rend ses passages bout à bout."""
    v = read_job(jid).get("video") or {}
    passages = [tuple(x) for x in v.get("passages") or [[v.get("de"), v.get("a")]]]
    video = _video_h3_octets(jid).read_bytes()
    if len(passages) == 1:
        return video
    k = passages.index((p["de"], p["a"]))
    debut = sum(a - d for d, a in passages[:k])
    return montage.extraire(video, debut, debut + p["a"] - p["de"])


def _film_des_passages(plans: list, champ: str, morceau) -> list:
    """Les vidéos à mettre bout à bout : la vidéo entière d'un travail quand ses passages
    se suivent tels quels dans le film (rien à réextraire), sinon passage par passage."""
    sortie, k = [], 0
    while k < len(plans):
        jid = plans[k][champ]
        v = (read_job(jid).get("video") or {}) if jid else {}
        passages = [tuple(x) for x in v.get("passages") or []]
        suite = [(p["de"], p["a"]) for p in plans[k:k + len(passages)]]
        if passages and suite == passages and all(p[champ] == jid for p in plans[k:k + len(passages)]):
            sortie.append(_video_h3_octets(jid).read_bytes())
            k += len(passages)
        else:
            sortie.append(morceau(plans[k]))
            k += 1
    return sortie


def run_finaliser(fid: str):
    """Les étapes : visages (une location, un seul chargement, les passages en série ;
    davantage de locations, l'une après l'autre, seulement si le film ne tient pas en
    une), film aux visages refaits, agrandissement (même règle), film final."""
    try:
        job = read_job(fid)
        job.update({"status": "running", "started_at": job.get("started_at") or time.time()})
        write_job(fid, job)
        source = job["video"]["source"]
        echelle = job["video"]["echelle"]
        titre_film = job.get("titre") or "Film"
        film = _video_h3_octets(source)
        if not film:
            raise montage.MontageImpossible("Le film d'origine n'est plus sur ce Studio.")
        film = film.read_bytes()
        plans = job["finalisation"]["plans"]

        # 1. Les visages.
        a_faire = [(k, p["a"] - p["de"], len(p["sujets"])) for k, p in enumerate(plans)
                   if p["sujets"] and not _reussi(p["visages"])]
        groupes = _groupes(a_faire, _tient_visages)
        for g, groupe in enumerate(groupes):
            ks = [k for k, _, _ in groupe]
            _finaliser_noter(fid, etape="Visages : %d passage(s) en une location (%d sur %d)"
                                        % (len(ks), g + 1, len(groupes)))
            passages = [(plans[k]["de"], plans[k]["a"], [(s["fiche"], s["choix"]) for s in plans[k]["sujets"]])
                        for k in ks]
            devis = visages.prix_passages([(n, s) for _, n, s in groupe])
            code = visages.construire_script_passages(film, passages)
            jid = uuid.uuid4().hex
            budget_modal.verifier("video", visages.GPU, devis["delai_s"], visages.MEMOIRE_MB,
                                  quoi="Les visages", coeurs=visages.COEURS)
            write_job(jid, {
                "id": jid, "provider": "modal", "title": "Free AI Studio visages", "gpu": True,
                "internet": True, "status": "queued", "created_at": time.time(), "artifacts": [],
                "video": {"moteur": "H3 FaceRefine (visages)", "source": source,
                          "de": passages[0][0], "a": passages[-1][1],
                          "passages": [[d, a] for d, a, _ in passages],
                          # Dans l'ordre des passes : les rapports du suiveur se lisent ainsi.
                          "sujets": [s for k in ks for s in plans[k]["sujets"]],
                          "devis": devis, "finalisation": fid,
                          "secondes": round(sum(n for _, n, _ in groupe) / video_h3.IMAGES_PAR_SECONDE, 2)},
                "titre": "%s — visages de %d passage(s)" % (titre_film, len(ks)),
            })
            for k in ks:
                plans[k]["visages"] = jid
            _finaliser_noter(fid, plans=plans)
            run_visages(jid, code, devis["delai_s"])
            if not _reussi(jid):
                raise montage.MontageImpossible("Les visages ont échoué : %s"
                                                % (read_job(jid).get("error") or "voir le travail " + jid))
        dits = []
        for jid in dict.fromkeys(p["visages"] for p in plans if p["visages"]):
            dits += read_job(jid).get("avertissements") or []
        job = read_job(fid)
        job["avertissements"] = dits
        write_job(fid, job)

        # Chaque passage tel qu'il entre dans l'agrandissement : visages refaits, sinon tel quel.
        def morceau(p) -> bytes:
            if p["sujets"]:
                return _extrait(p["visages"], p)
            return montage.extraire(film, p["de"], p["a"])

        # 2. Le film aux visages refaits : visible avant la 4K, et en 480p.
        if any(p["sujets"] for p in plans) and not _reussi(read_job(fid)["finalisation"].get("film_visages")):
            _finaliser_noter(fid, etape="Recollage des visages")
            recolle = _recoller_tous(_film_des_passages(plans, "visages", morceau))
            _finaliser_noter(fid, film_visages=_film_h3(
                recolle, {"mode": "finalisation", "mode_titre": "Visages refaits", "source": source,
                          "finalisation": fid}, titre_film + " — visages refaits"))
            # Un visage qui saute se voit ici, avant de payer la 4K (30/09) : dit, pas bloqué.
            # Le contrôle raté n'arrête pas un film déjà payé : il est dit « non fait ».
            ips = video_h3.IMAGES_PAR_SECONDE
            try:
                sauts = montage.sauts_de_visages(film, recolle, [(p["de"], p["a"]) for p in plans if p["sujets"]])
                dits = ["Un visage refait saute peut-être à %.1f s (écart %.1f fois l'ordinaire du passage "
                        "%.1f–%.1f s) : regardez-le dans le film aux visages refaits."
                        % (s["image"] / ips, s["fois"], s["de"] / ips, s["a"] / ips) for s in sauts]
            except montage.MontageImpossible:
                sauts, dits = None, ["Le contrôle des visages refaits n'a pas pu lire les images : non fait."]
            job = read_job(fid)
            job["visages_sauts"] = sauts
            job["avertissements"] = (job.get("avertissements") or []) + dits
            write_job(fid, job)

        # 3. L'agrandissement : plusieurs morceaux en une location (SeedVR2 chez Modal),
        # ou en une fois sur la carte d'ici (FlashVSR, 03/10).
        if echelle:
            ici = job["video"].get("ou") == "maison"
            a_faire = [(k, p["a"] - p["de"], 0) for k, p in enumerate(plans) if not _reussi(p["agrandi"])]
            groupes = _groupes(a_faire, _tient_4k_maison if ici else _tient_4k(echelle))
            for g, groupe in enumerate(groupes):
                ks = [k for k, _, _ in groupe]
                _finaliser_noter(fid, etape="%s : %d passage(s) en une %s (%d sur %d)"
                                            % (agrandir.ECHELLES[echelle]["titre"], len(ks),
                                               "fois sur la carte d'ici" if ici else "location", g + 1, len(groupes)))
                n = sum(x for _, x, _ in groupe)
                fins, somme = [], 0
                for _, x, _ in groupe:
                    somme += x
                    fins.append(somme)
                video = _recoller_tous([morceau(plans[k]) for k in ks])
                if ici:
                    # La carte d'ici : morceaux courts (mémoire vive), rien à payer, le plafond de sa machine.
                    devis = {"titre": agrandir.ECHELLES[echelle]["titre"], "estime_usd": 0.0, "pire_usd": 0.0,
                             "secondes_estimees": round(agrandir.estimation_maison_s(n)),
                             "delai_s": video_h3.MAISON_DUREE_MAX_S}
                    coupes = agrandir.bornes(n, fins, agrandir.MORCEAU_MAX_MAISON)
                    code = agrandir.construire_script_maison(video, coupes, fins, *montage.taille(video),
                                                             delai_s=video_h3.MAISON_DUREE_MAX_S)
                else:
                    devis = agrandir.prix(n, echelle)
                    coupes = agrandir.bornes(n, fins)
                    code = agrandir.construire_script(video, echelle, coupes, fins=fins,
                                                      taille=montage.taille(video) if echelle == "4k" and agrandir.FLASHVSR_CHEZ_MODAL else None)
                    m = agrandir.machine(echelle)
                    budget_modal.verifier("video", m["gpu"], devis["delai_s"], m["memoire_mb"],
                                          quoi="L'agrandissement", coeurs=m["coeurs"])
                jid = uuid.uuid4().hex
                write_job(jid, {
                    "id": jid, "provider": "maison" if ici else "modal", "title": "Free AI Studio agrandissement",
                    "gpu": True, "internet": not ici, "status": "queued", "created_at": time.time(),
                    "artifacts": [], **({"machine": "comfy", "attente_carte": True} if ici else {}),
                    "video": {"moteur": "SeedVR2 (agrandissement)", "source": source, "echelle": echelle,
                              # « moteur » reste la catégorie (agrandissement) ; le modèle qui a tourné :
                              "modele": agrandir.MOTEUR_MAISON if ici else agrandir.modele(echelle),
                              "passages": [[plans[k]["de"], plans[k]["a"]] for k in ks],
                              "morceaux": len(coupes) - 1, "devis": devis, "finalisation": fid,
                              "secondes": round(n / video_h3.IMAGES_PAR_SECONDE, 2)},
                    "titre": "%s — %d passage(s), %s" % (titre_film, len(ks), devis["titre"]),
                })
                for k in ks:
                    plans[k]["agrandi"] = jid
                _finaliser_noter(fid, plans=plans)
                if ici:
                    run_agrandir_maison(jid, code)
                else:
                    run_agrandir(jid, code, devis["delai_s"])
                if not _reussi(jid):
                    raise montage.MontageImpossible("L'agrandissement a échoué : %s"
                                                    % (read_job(jid).get("error") or "voir le travail " + jid))
            _finaliser_noter(fid, etape="Recollage final")
            # Sans réencoder : des locations de la même machine, mêmes réglages.
            # Cadence reposée et son de l'original : les morceaux agrandis sortent à
            # 24,77 ou 24,83 images/s (02/10), le film doit rester calé sur sa voix.
            recolle = montage.coller_sans_reencoder(
                _film_des_passages(plans, "agrandi", lambda p: _extrait(p["agrandi"], p)),
                ips=video_h3.IMAGES_PAR_SECONDE, son=film)
            _finaliser_noter(fid, etape="Compression AV1 (qualité mesurée)")
            final = _film_h3(recolle, {"mode": "finalisation", "mode_titre": "Film finalisé", "source": source,
                                       "echelle": echelle, "finalisation": fid},
                             titre_film, moteur="SeedVR2 (agrandissement)")
        else:
            final = read_job(fid)["finalisation"]["film_visages"]
        _finaliser_noter(fid, film=final, etape="")
        job = read_job(fid)
        job.update({"status": "succeeded", "finished_at": time.time(), "error": ""})
        write_job(fid, job)
    except budget_modal.BudgetDepasse as exc:
        job = read_job(fid)
        job.update({"status": "attente", "error": "En attente de budget : " + str(exc)})
        write_job(fid, job)
    except (montage.MontageImpossible, ValueError, OSError) as exc:
        job = read_job(fid)
        job.update({"status": "failed", "error": str(exc)[:1000]})
        write_job(fid, job)
    finally:
        _FINALISATIONS_VIVANTES.discard(fid)


@app.post("/video-h3/scenario/ordonner")
async def video_h3_scenario_ordonner(request: Request, authorization: Optional[str] = Header(default=None)):
    """Le chat du Studio range les clips cochés selon le scénario ; rien n'est loué."""
    _h3_ou_404()
    auth(authorization)
    corps = await request.json()
    scenario = str(corps.get("scenario") or "").strip()
    if not scenario:
        raise HTTPException(400, "Écrivez d'abord le scénario.")
    if len(scenario) > video_h3.SCENARIO_MAX:
        raise HTTPException(400, "Scénario trop long (2 000 caractères au plus).")
    try:
        choisis = video_h3.verifier_ordre(corps.get("clips"))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    invites = {c["id"]: c["invite"] for c in _clips_h3() if c["id"] in choisis}
    if len(invites) != len(choisis):
        raise HTTPException(404, "Un des clips n'est plus sur ce Studio.")
    reponse = await _chat_du_studio(video_h3.consigne_ordre(scenario, invites), "le rangement des clips")
    try:
        return {"ordre": video_h3.lire_ordre(reponse, invites)}
    except ValueError as exc:
        raise HTTPException(502, str(exc)) from exc


@app.post("/video-h3/raccord")
async def video_h3_raccord(request: Request, authorization: Optional[str] = Header(default=None)):
    """{avant, apres} : l'écart entre la dernière image du clip `avant` et la première de `apres`
    (montage.ecart_de_raccord) ; le film automatique vérifie ainsi chaque suite avant le montage (08/10)."""
    _h3_ou_404()
    auth(authorization)
    corps = await request.json()
    chemins = [_video_h3_octets(str(corps.get(k) or "")) if re.fullmatch(r"[0-9a-f]{32}", str(corps.get(k) or ""))
               else None for k in ("avant", "apres")]
    if not all(chemins):
        raise HTTPException(404, "Clip inconnu.")
    try:
        apres = chemins[1].read_bytes()
        retirer = _retirer_au_montage(str(corps["apres"]), str(corps["avant"]))
        if retirer:   # une suite tournée seule : sa première image neuve suit les images partagées
            apres = await asyncio.to_thread(montage.extraire, apres, retirer, montage.images(chemins[1]))
        ecart = await asyncio.to_thread(montage.ecart_de_raccord, chemins[0].read_bytes(), apres)
    except montage.MontageImpossible as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ecart": ecart}


def _retirer_au_montage(jid: str, avant: str) -> int:
    """Les images du début d'un clip qui répètent la fin du clip `avant` : une suite tournée seule
    (/video-h3/plan, `clip_seul`) commence par le raccord ou la dernière image de son précédent, que recoller_h3
    retirait (video_h3.images_a_retirer) ; 0 pour tout autre clip, et pour une suite qui ne suit pas `avant`."""
    v = (read_job(jid) or {}).get("video") or {}
    if not v.get("clip_seul") or not avant or v.get("precedent") != avant:
        return 0
    return video_h3.images_a_retirer({"resume_public": v})


@app.post("/video-h3/montage")
async def video_h3_montage(request: Request, authorization: Optional[str] = Header(default=None)):
    """Recolle les clips dans l'ordre donné, son compris, sans rien couper : chacun
    a été tourné à part. Le film devient un travail de plus, jouable et prolongeable.
    `muets` : les clips (de l'ordre) dont le son est coupé au montage.
    `lieux` : le lieu de chaque clip (une étiquette par clip) ; avec lui, chaque lieu garde un
    même fond sous ses coupes (`_fond_continu`, 05/10)."""
    _h3_ou_404()
    auth(authorization)
    corps = await request.json()
    try:
        ordre = video_h3.verifier_ordre(corps.get("clips"))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    muets = corps.get("muets") or []
    if not isinstance(muets, list) or any(m not in ordre for m in muets):
        raise HTTPException(400, "Les clips muets doivent être des clips du montage.")
    lieux = corps.get("lieux")
    if lieux is not None and (not isinstance(lieux, list) or len(lieux) != len(ordre)
                              or not all(re.fullmatch(r"[\w-]{1,40}", str(x)) for x in lieux)):
        raise HTTPException(400, "Il faut un lieu (lettres, chiffres) par clip du montage.")
    # `coupes` : {clip : secondes retirées au début} (video_h3.COUPES) ; un clip dont la faute tient dans son
    # début est gardé coupé plutôt que rejoué (film_auto, « utilisable après coupe », 08/10)
    coupes = corps.get("coupes") or {}
    if not isinstance(coupes, dict) or any(j not in ordre or s not in video_h3.COUPES[1:] for j, s in coupes.items()):
        raise HTTPException(400, "Coupes illisibles : {clip du montage : %s}."
                            % " ou ".join("%g" % s for s in video_h3.COUPES[1:]))
    scenario = str(corps.get("scenario") or "").strip()[:video_h3.SCENARIO_MAX]
    chemins = [_video_h3_octets(jid) for jid in ordre]
    avec = {c["id"] for c in _clips_h3()}
    if any(jid not in avec for jid in ordre) or not all(chemins):
        raise HTTPException(404, "Un des clips n'est plus sur ce Studio.")
    import tempfile         # ici et non en tête : PLAN.md renvoie à des numéros de ligne de ce fichier
    with tempfile.TemporaryDirectory() as dossier:
        try:
            videos = [c.read_bytes() for c in chemins]
            for k, jid in enumerate(ordre):
                retirer = _retirer_au_montage(jid, ordre[k - 1]) if k else 0
                if retirer:
                    # une suite tournée seule (/video-h3/plan) : ses images partagées avec la fin du clip d'avant
                    # ôtées, comme recoller_h3 les ôtait ; le fond continu borne les clips sur ce fichier-là
                    videos[k] = await asyncio.to_thread(montage.extraire, videos[k], retirer,
                                                        montage.images(chemins[k]))
                    chemins[k] = Path(dossier, "%s.mp4" % jid)
                    chemins[k].write_bytes(videos[k])
                if jid in coupes:
                    videos[k] = await asyncio.to_thread(montage.couper_debut, videos[k], float(coupes[jid]))
                    # le fond continu borne les clips sur leurs fichiers : les coupés, ici
                    chemins[k] = Path(dossier, "%s.mp4" % jid)
                    chemins[k].write_bytes(videos[k])
                if jid in muets:
                    videos[k] = await asyncio.to_thread(montage.couper_son, videos[k])
            film = await asyncio.to_thread(_recoller_tous, videos)
        except montage.MontageImpossible as exc:
            raise HTTPException(503, str(exc)) from exc
        fond = None
        if lieux:
            film, fond = await asyncio.to_thread(_fond_continu, film, chemins, [str(x) for x in lieux])
    return read_job(_film_h3(film, dict({"mode": "montage", "mode_titre": "Montage de clips", "invite": scenario,
                                         "clips": ordre, "plans": len(ordre)}, **({"muets": muets} if muets else {}),
                                        **({"coupes": coupes} if coupes else {}),
                                        **({"fond": fond} if fond else {})),
                             scenario[:60] or "Montage H3"))


SEPARER_URL = os.getenv("SEPARER_URL", "http://separer:8000").rstrip("/")


def _fond_continu(film: bytes, chemins: list, lieux: list) -> tuple:
    """Le film dont chaque lieu garde un même fond sous ses coupes, et le rapport (05/10, PLAN 21).

    Chaque clip H3 réinvente son ambiance. Le service `separer` sépare la voix (DeepFilterNet3),
    boucle le fond d'un passage sans voix du premier clip du lieu sous tous ses clips, et rouvre
    par une porte ce qui dépasse ce fond (fins de phrase, souffles, pas) : essai « Leila » 1-8,
    jugé « parfait » par le propriétaire. Un échec n'arrête rien : le film garde son son, le
    rapport dit pourquoi."""
    try:
        bornes = montage.bornes_des_clips(chemins)
        son = montage.son_du_film(film)
        r = httpx.post(SEPARER_URL + "/remixer", content=son, headers={"Content-Type": "audio/wav"},
                       params={"bornes": ",".join("%.3f" % b for b in bornes), "lieux": ",".join(lieux)},
                       timeout=httpx.Timeout(900.0, connect=10.0))
        if r.status_code != 200:
            raise ValueError("le service du fond a répondu %d : %s" % (r.status_code, r.text[:200]))
        rapport = json.loads(r.headers.get("X-Rapport") or "{}")
        return montage.poser_son(film, r.content), rapport
    except (httpx.HTTPError, ValueError, OSError, montage.MontageImpossible, subprocess.SubprocessError) as exc:
        return film, {"erreur": str(exc)[:300] or type(exc).__name__}


def _artefact_du_film(jid: str, chemin: Path) -> dict:
    """L'artefact d'un film fait ici ; MontageImpossible s'il n'a pas été gardé.

    Le 30/09, le film campus 4K sous-titré (147 Mo) a dépassé la réserve des
    artefacts : mis de côté, sans fichier, et le travail disait « réussi »."""
    art = add_artifact(jid, chemin, "montage", limite=MAX_FILM)
    if art.get("skipped"):
        message = ("Le film fait %d Mo, au-delà de la réserve du Studio (%d Mo) : il n'est pas gardé."
                   % (art.get("size", 0) // 2**20, MAX_FILM // 2**20)
                   if art.get("reason") == "artifact_too_large" else "Le film n'a pas été gardé.")
        terminer_en_echec(jid, message)
        raise montage.MontageImpossible(message)
    return art


def _compacter_hd(film: bytes, moteur: str, plafond: int = 0) -> tuple:
    """Un film en haute définition passe en AV1 si la qualité mesurée tient
    (`montage.compacter_av1`, 30/09) ; les autres, et tout échec, restent tels quels.
    `plafond` (octets) : recompression plus forte, sur demande seulement (02/10)."""
    if moteur not in MOTEURS_HD:
        return film, None
    try:
        return montage.compacter_av1(film, plafond)
    except (montage.MontageImpossible, subprocess.TimeoutExpired) as exc:
        return film, {"raison": str(exc) or type(exc).__name__}


def _film_h3(film: bytes, video: dict, titre: str, moteur: str = "MiniMax H3 (montage)") -> str:
    """Un film fait ici (montage, musique) devient un travail réussi de plus :
    jouable, téléchargeable, prolongeable. Rend son numéro."""
    film, compression = _compacter_hd(film, moteur)
    if compression:
        video = dict(video, compression=compression)
    jid = uuid.uuid4().hex
    write_job(jid, {"id": jid, "provider": "local", "title": "Free AI Studio montage H3",
                    "gpu": False, "internet": False, "status": "queued", "created_at": time.time(),
                    "artifacts": [], "titre": titre})
    chemin = JOBS / jid / "video.mp4"   # provisoire : l'artefact en est une copie
    chemin.write_bytes(film)
    try:
        secondes = round(montage.images(chemin) / video_h3.IMAGES_PAR_SECONDE, 2)
        art = _artefact_du_film(jid, chemin)
    finally:
        chemin.unlink(missing_ok=True)
    write_job(jid, {
        "id": jid, "provider": "local", "title": "Free AI Studio montage H3", "gpu": False,
        "internet": False, "status": "succeeded", "created_at": time.time(), "finished_at": time.time(),
        "artifacts": [art],
        "video": dict({"moteur": moteur}, **video, secondes=secondes),
        "titre": titre,
    })
    return jid


def _egaliser_scenario(sid: str, film_jid: str, fins: list, ips: float, ajustements=None) -> str:
    """L'ambiance du film fini égalisée d'un plan à l'autre (`montage.egaliser_ambiance` ;
    propriétaire, 02/10 : « tu mets ces réglages en automatique dans le studio »). Rend le
    film à garder. Un échec n'arrête rien : le film brut reste, l'erreur est notée."""
    try:
        brut = _video_h3_octets(film_jid)
        if not brut:
            raise ValueError("Ce film n'est plus sur ce Studio.")
        octets = brut.read_bytes()
        # La piste son du lieu (03/10) : celle de la fiche du décor, sinon un passage du film,
        # gardé ensuite sur la fiche pour les films suivants tournés au même endroit.
        lieu = (video_h3.scenario_lire(sid).get("reglages") or {}).get("decor")
        piste = video_h3.fiche_son_lieu(lieu) if lieu else None
        egal, rapport = montage.egaliser_ambiance(octets, [f / ips for f in fins], ajustements, piste)
    except (OSError, ValueError, HTTPException, montage.MontageImpossible, subprocess.SubprocessError) as exc:
        video_h3.scenario_noter(sid, ambiance={"erreur": str(getattr(exc, "detail", exc))[:300]})
        return film_jid
    if lieu and not piste and rapport.get("nappe_depuis_s"):
        try:
            video_h3.fiche_poser_son_lieu(lieu, montage.piste_du_lieu(octets, rapport["nappe_depuis_s"]))
            rapport = dict(rapport, piste_gardee_sur_la_fiche=lieu)
        except (OSError, ValueError, montage.MontageImpossible, subprocess.SubprocessError) as exc:
            rapport = dict(rapport, piste_non_gardee=str(exc)[:200])
    if egal is octets:
        video_h3.scenario_noter(sid, ambiance=rapport)
        return film_jid
    avant = read_job(film_jid).get("video") or {}
    jid = _film_h3(egal, {"mode": "ambiance", "mode_titre": "Ambiance égalisée", "invite": avant.get("invite", ""),
                          "clips": [film_jid], "plans": avant.get("plans") or len(fins),
                          **({"echelle": avant["echelle"]} if avant.get("echelle") else {}),
                          "ambiance": rapport},
                   (read_job(film_jid).get("titre") or "Film H3")[:50], moteur=_moteur_du_film(avant))
    video_h3.scenario_noter(sid, ambiance=rapport, film_sans_ambiance=film_jid)
    return jid


def _musique_du_scenario(sid: str, film_jid: str, fins: list, ips: float) -> str:
    """La musique du scénario posée sous `film_jid` (rien sans musique) ; rend le film à garder."""
    musique = video_h3.scenario_lire(sid).get("musique")
    if not musique:
        return film_jid
    k = musique["a_partir_du_plan"]
    # Le film recollé à la fin du plan k-1 dure ce que la musique attend.
    debut = fins[k - 2] / ips if k > 1 else 0.0
    avec = _mettre_musique(film_jid, musique["chanson"], debut, 0.3)
    video_h3.scenario_noter(sid, film_sans_musique=film_jid)
    return avec


def _chansons_pretes() -> list:
    """Les chansons réussies de ce Studio, pour servir de musique à un film."""
    pretes = []
    for p in sorted(JOBS.glob("*/job.json"), key=_date_de_fiche, reverse=True):
        try:
            job = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(job, dict) or job.get("status") != "succeeded" or "chanson" not in job:
            continue
        try:
            if chanson_fichiers(job["id"]).get("son"):
                pretes.append({"id": job["id"], "titre": job.get("titre") or "Chanson",
                               "cree_a": job.get("created_at"),
                               "voix_des_s": (job.get("ecoute") or {}).get("voix_des_s")})
        except HTTPException:
            continue
    return pretes


def _mettre_musique(film_jid: str, chanson_jid: str, debut_s: float, volume: float,
                    depart_chanson_s: float = 0.0, fondu_s: float = 0.3, sous_paroles: bool = False) -> str:
    """Pose la musique d'une chanson sous un film H3 ; rend le numéro du nouveau film."""
    film = _video_h3_octets(film_jid)
    if not film or film_jid not in _films_du_studio():
        raise ValueError("Ce film n'est plus sur ce Studio.")
    pretes = {c["id"]: c for c in _chansons_pretes()}
    if chanson_jid not in pretes:
        raise ValueError("Cette musique n'est plus sur ce Studio.")
    son = ART / chanson_fichiers(chanson_jid)["son"]["path"]
    # Une voix entendue dans un morceau voulu sans voix (30/09) : prendre le morceau
    # au-delà la ferait entendre sous le film. Refusé, avec le réglage qui passe.
    voix = pretes[chanson_jid].get("voix_des_s")
    if voix is not None:
        duree_s = montage.images(film) / video_h3.IMAGES_PAR_SECONDE
        jusqua = depart_chanson_s + duree_s - debut_s
        if jusqua > voix:
            assez = -(-(depart_chanson_s + duree_s - voix) * 10 // 1) / 10   # arrondi au dixième supérieur
            raise montage.MontageImpossible(
                "Une voix s'entend peut-être dans ce morceau dès %.1f s ; posé ainsi, il irait jusqu'à %.1f s. "
                "Faites commencer la musique au moins à %.1f s dans le film." % (voix, jusqua, assez))
    avec = montage.poser_musique(film.read_bytes(), son.read_bytes(), debut_s, volume,
                                 depart_chanson_s, fondu_s, sous_paroles)
    avant = read_job(film_jid).get("video") or {}
    # Un film en haute définition le reste : même moteur, même échelle (30/09, film campus 4K).
    return _film_h3(avec, {"mode": "musique", "mode_titre": "Film et musique", "invite": avant.get("invite", ""),
                           "clips": [film_jid], "plans": avant.get("plans") or 1,
                           **({"echelle": avant["echelle"]} if avant.get("echelle") else {}),
                           "musique": {"chanson": chanson_jid, "debut_s": round(debut_s, 3), "volume": volume,
                                       "depart_chanson_s": round(depart_chanson_s, 3),
                                       "fondu_s": round(fondu_s, 3), "sous_paroles": sous_paroles}},
                    (read_job(film_jid).get("titre") or "Film H3")[:50] + " + musique",
                    moteur=_moteur_du_film(avant))


def _films_du_studio() -> set:
    """Les films qu'on peut reprendre (musique, sous-titres) : clips H3 et films HD."""
    return {c["id"] for c in _clips_h3()} | {f["id"] for f in _films_hd()}


def _moteur_du_film(video: dict) -> str:
    """Un film HD reste HD (il n'entre pas dans un montage de clips 480p)."""
    m = str(video.get("moteur") or "")
    return m if m in MOTEURS_HD else "MiniMax H3 (montage)"


# --- Sous-titres en français, faits ici (30/09/2026) ---------------------------
# Demande du propriétaire : « il manque la musique et les sous titres… via le studio »,
# puis « tout en français ». Rien n'est loué : l'écoute (Whisper) et la traduction passent
# par le routeur gratuit, l'incrustation par ffmpeg sur ce PC.

# Numérotées (01/10) : avec le contexte, le chat rendait 4 répliques sur 6 deux fois
# sur trois, comme s'il les rangeait par plan du scénario. Il rend les mêmes numéros,
# et l'on redemande, SOUS_TITRES_ESSAIS fois au plus, si un numéro manque.
# Lot 8 (20/10) : la consigne est en anglais, comme toute consigne envoyée à un modèle ; les sous-titres, eux,
# restent demandés en français (c'est ce que la page montre).
SOUS_TITRES_CONSIGNE = (
    "Here are the lines of a film, transcribed by ear, numbered in order, as JSON. Return ONLY a JSON object "
    "with exactly the same numbers: each line as a French subtitle, one per number, even when a sentence is "
    "split between two lines. A line already in French is copied as it is (only obvious transcription mistakes "
    "are corrected); any other language is translated naturally, short, without quotation marks. ALL the lines "
    "come out in French, whatever language the context gives. Nothing else.\n\n")
SOUS_TITRES_ESSAIS = 3

# Le 30/09, « Hey, are you lost? » adressé à Leila (15 ans) est devenu « Hé, tu es
# perdu ? » : le traducteur ne voyait que les répliques. Le Studio sait qui joue et qui
# parle à qui (fiches des personnages, scénario plan par plan) : il le lui donne.
SOUS_TITRES_CONTEXTE = (
    "Context of the film, to get gender, number and the familiar or formal form of address right, according to "
    "who speaks to whom (do not translate it, do not return it):\n%s\n\n")
CONTEXTE_TRAVAUX_MAX = 60     # fiches lues en remontant la filiation d'un film
CONTEXTE_PLAN_CAR = 600       # un plan de scénario, au plus
CONTEXTE_CAR = 6000           # tout le contexte, au plus


def _contexte_du_film(film_jid: str) -> str:
    """Personnages et scénario d'un film, trouvés en remontant sa filiation (film
    source, clips, finalisation) ; chaîne vide si le Studio n'en sait rien."""
    a_voir, vus, fiches, scenarios = [film_jid], set(), {}, []
    while a_voir and len(vus) < CONTEXTE_TRAVAUX_MAX:
        jid = a_voir.pop(0)
        if jid in vus or not re.fullmatch(r"[0-9a-f]{32}", str(jid)):
            continue
        vus.add(jid)
        try:
            v = read_job(jid).get("video") or {}
        except HTTPException:
            continue
        # `precedent` : le clip qu'une prolongation continue (le plan 5 du film campus).
        a_voir += [x for x in [v.get("source"), v.get("finalisation"), v.get("precedent"),
                               *(v.get("clips") or [])] if x]
        for f in v.get("fiches") or []:
            if isinstance(f, dict) and f.get("id"):
                fiches.setdefault(f["id"], f.get("nom") or "")
        if v.get("scenario") and v["scenario"] not in scenarios:
            scenarios.append(v["scenario"])
    lignes = []
    for fid, nom in fiches.items():
        try:
            d = video_h3.fiche_lire(fid)
        except ValueError:
            d = {}
        lignes.append("- %s : %s" % (d.get("nom") or nom or "?", " ".join(str(d.get("description") or "").split())))
    numero = 0
    for sid in scenarios:
        try:
            plans = video_h3.scenario_lire(sid).get("plans") or []
        except (ValueError, OSError):
            continue
        # Numérotés à la suite : un film fait de deux scénarios ne recommence pas au plan 1.
        for p in plans:
            if isinstance(p, dict):
                numero += 1
                lignes.append("Plan %d : %s" % (numero, " ".join(str(p.get("image_paroles") or "").split())
                                                [:CONTEXTE_PLAN_CAR]))
    return "\n".join(lignes)[:CONTEXTE_CAR]


def _transcrire(octets: bytes) -> dict | None:
    """La transcription d'un MP3 (Whisper du Studio, par le routeur), avec ses
    segments ; None si l'écoute manque."""
    cle = os.getenv("FREE_TIER_MANAGER_KEY", "").strip()
    if not cle:
        return None
    try:
        r = httpx.post(ROUTEUR_INTERNE + "/v1/audio/transcriptions",
                       headers={"Authorization": "Bearer " + cle, "X-Studio-Interne": "1"},
                       files={"file": ("passage.mp3", octets, "audio/mpeg")},
                       data={"model": "whisper-1", "details": "segments"}, timeout=300)
        d = r.json() if r.status_code < 400 else None
    except (httpx.HTTPError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def _ecouter_replique(octets: bytes) -> str | None:
    """Ce que dit un passage, les segments sans parole écartés ; None si l'écoute manque."""
    d = _transcrire(octets) or {}
    t = d.get("text")
    if not isinstance(t, str):
        return None
    if isinstance(d.get("segments"), list) and d["segments"]:
        t, _ = video_h3.segments_parles(d["segments"])
    return t


def lire_liste_json(reponse: str, n: int) -> list:
    """Les `n` chaînes rendues par le chat, en objet numéroté {"1": ...} ou en liste ;
    ValueError sinon."""
    liste = None
    m = re.search(r"\{.*\}", reponse or "", re.S)
    if m:
        try:
            objet = json.loads(m.group(0))
        except ValueError:
            objet = None
        if isinstance(objet, dict) and set(objet) == {str(k) for k in range(1, n + 1)}:
            liste = [objet[str(k)] for k in range(1, n + 1)]
    m = None if liste is not None else re.search(r"\[.*\]", reponse or "", re.S)
    if m:
        try:
            liste = json.loads(m.group(0))
        except ValueError:
            liste = None
    if not isinstance(liste, list) or len(liste) != n or not all(isinstance(x, str) and x.strip() for x in liste):
        raise ValueError("La traduction n'a pas rendu %d répliques." % n)
    return [" ".join(x.split()) for x in liste]


def run_sous_titres(jid: str, film_jid: str):
    try:
        _job_noter(jid, status="running", started_at=time.time(), etape="Écoute des répliques")
        video = _video_h3_octets(film_jid).read_bytes()
        repliques = []
        for de, a, morceaux in montage.passages_de_voix(video):
            t = _ecouter_replique(montage.son_du_passage(video, max(0.0, de - 0.2), a + 0.2))
            if t is None:
                raise montage.MontageImpossible("L'écoute du film a échoué (transcription du routeur).")
            repliques += montage.repartir(morceaux, t)
        if not repliques:
            raise montage.MontageImpossible("Aucune réplique entendue dans ce film.")
        _job_noter(jid, etape="Traduction en français")
        contexte = _contexte_du_film(film_jid)
        consigne = (SOUS_TITRES_CONSIGNE + (SOUS_TITRES_CONTEXTE % contexte if contexte else "")
                    + json.dumps({str(k + 1): t for k, (_, _, t) in enumerate(repliques)}, ensure_ascii=False))
        for essai in range(SOUS_TITRES_ESSAIS):
            try:
                francais = lire_liste_json(_dans_un_fil(_chat_du_studio(consigne, "la traduction des sous-titres")),
                                           len(repliques))
                break
            except HTTPException as exc:
                raise montage.MontageImpossible(str(exc.detail)) from exc
            except ValueError as exc:
                if essai == SOUS_TITRES_ESSAIS - 1:
                    raise montage.MontageImpossible("%s (%d essais)" % (exc, SOUS_TITRES_ESSAIS)) from exc
        cales = montage.calage([(de, a, f) for (de, a, _), f in zip(repliques, francais)])
        texte_srt = montage.srt(cales)
        _job_noter(jid, etape="Incrustation dans l'image")
        film = montage.incruster_sous_titres(video, texte_srt)
        moteur = str((read_job(jid).get("video") or {}).get("moteur") or "")
        if moteur in MOTEURS_HD:
            _job_noter(jid, etape="Compression AV1 (qualité mesurée)")
        film, compression = _compacter_hd(film, moteur)
        chemin = JOBS / jid / "video.mp4"
        chemin.write_bytes(film)
        try:
            art = _artefact_du_film(jid, chemin)
        finally:
            chemin.unlink(missing_ok=True)
        job = read_job(jid)
        if compression:
            job["video"]["compression"] = compression
        job["video"]["sous_titres"] = [{"de": de, "a": a, "entendu": e, "texte": f}
                                       for (de, a, f), (_, _, e) in zip(cales, repliques)]
        job["video"]["srt"] = texte_srt
        job.update({"status": "succeeded", "finished_at": time.time(), "artifacts": [art], "etape": "",
                    "error": ""})
        write_job(jid, job)
    except Exception as exc:  # noqa: BLE001 -- la phrase va à la page, le travail finit en échec
        _job_noter(jid, etape="")
        terminer_en_echec(jid, str(exc) if isinstance(exc, montage.MontageImpossible)
                          else "Les sous-titres ont échoué : %s" % type(exc).__name__)


def _dans_un_fil(coro):
    """Le résultat d'une coroutine depuis du code synchrone, dans un fil à part :
    asyncio.run refuse de tourner là où une boucle est déjà active."""
    sortie, erreurs = [], []

    def tourner():
        try:
            sortie.append(asyncio.run(coro))
        except BaseException as exc:  # noqa: BLE001 -- relevée dans le fil appelant
            erreurs.append(exc)
    fil = threading.Thread(target=tourner)
    fil.start()
    fil.join()
    if erreurs:
        raise erreurs[0]
    return sortie[0]


def _job_noter(jid: str, **champs):
    job = read_job(jid)
    job.update(champs)
    write_job(jid, job)


# --- Compresser un film à la demande (05/10/2026) ------------------------------
# Propriétaire : « on n'a pas l'assemblage de clips ni la demande haute résolution et la
# compression ». La recompression sous un plafond (montage.compacter_av1, 02/10) n'avait
# pas de bouton. Un nouveau film, fait ici ; l'original reste tel quel.

@app.post("/video-h3/compresser")
async def video_h3_compresser(request: Request, authorization: Optional[str] = Header(default=None)):
    """{job, mo?} : le film en AV1, la qualité mesurée d'abord ; avec `mo`, serré jusqu'à
    tenir sous `mo` Mo, la qualité obtenue notée. Rien n'est loué."""
    _h3_ou_404()
    auth(authorization)
    corps = await request.json()
    film_jid = str(corps.get("job") or "")
    if film_jid not in _films_du_studio() or not _video_h3_octets(film_jid):
        raise HTTPException(404, "Ce film n'est plus sur ce Studio.")
    try:
        mo = float(corps.get("mo") or 0)
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, "Taille visée illisible.") from exc
    if mo < 0:
        raise HTTPException(400, "Taille visée négative.")
    avant_mo = _mo_du_film(film_jid) or 0
    if mo and avant_mo <= mo:
        raise HTTPException(422, "Ce film fait déjà %.1f Mo, sous les %.1f Mo visés : rien à faire." % (avant_mo, mo))
    origine = read_job(film_jid)
    avant = origine.get("video") or {}
    jid = uuid.uuid4().hex
    write_job(jid, {
        "id": jid, "provider": "local", "title": "Free AI Studio compression", "gpu": False, "internet": False,
        "status": "queued", "created_at": time.time(), "artifacts": [],
        "video": dict({"moteur": _moteur_du_film(avant), "mode": "compression", "mode_titre": "Film compressé",
                       "source": film_jid, "clips": [film_jid], "invite": avant.get("invite", ""),
                       "plans": avant.get("plans") or 1, "secondes": avant.get("secondes")},
                      **({"echelle": avant["echelle"]} if avant.get("echelle") else {})),
        "titre": ((origine.get("titre") or "Film H3")[:60] + " (compressé)"),
    })
    threading.Thread(target=run_compresser, args=(jid, film_jid, int(mo * 1e6)), daemon=True).start()
    return read_job(jid)


def run_compresser(jid: str, film_jid: str, plafond: int):
    """La compression sur ce PC. Un film qui ne gagne rien n'est pas gardé en double :
    le travail finit en échec, avec la raison mesurée."""
    try:
        _job_noter(jid, status="running", started_at=time.time(), etape="Compression AV1 (qualité mesurée)")
        source = _video_h3_octets(film_jid)
        if not source:
            raise montage.MontageImpossible("Ce film n'est plus sur ce Studio.")
        film = source.read_bytes()
        octets, fiche = montage.compacter_av1(film, plafond)
        if octets == film:
            raise montage.MontageImpossible(
                "Rien de gagné, le film reste tel quel : "
                + (fiche.get("plafond") or fiche.get("raison") or ("déjà en AV1" if fiche.get("deja") else "aucun gain"))
                + ".")
        chemin = JOBS / jid / "video.mp4"
        chemin.write_bytes(octets)
        try:
            art = _artefact_du_film(jid, chemin)
        finally:
            chemin.unlink(missing_ok=True)
        job = read_job(jid)
        job["video"]["compression"] = fiche
        job.update({"status": "succeeded", "finished_at": time.time(), "artifacts": [art], "etape": "",
                    "error": ""})
        write_job(jid, job)
    except Exception as exc:  # noqa: BLE001 -- la phrase va à la page, le travail finit en échec
        _job_noter(jid, etape="")
        terminer_en_echec(jid, str(exc) if isinstance(exc, montage.MontageImpossible)
                          else "La compression a échoué : %s" % type(exc).__name__)


# --- 60 images/s à pas réguliers (06/10/2026, PLAN 21.6 étape 5) -------------------------
# Propriétaire : « plus de saccades, tout est ok » sur le tour fluidifié à l'atelier. Sur la
# carte d'ici seulement (fluide.py) ; rien n'est loué.

@app.post("/video-h3/fluidifier")
async def video_h3_fluidifier(request: Request, authorization: Optional[str] = Header(default=None)):
    """{job, chemin?} : le film à 60 images/s, images placées à pas égaux le long du mouvement.
    `chemin` : le film d'avant l'agrandissement (mêmes images), sur lequel le mouvement se mesure."""
    _h3_ou_404()
    auth(authorization)
    corps = await request.json()
    film_jid, chemin_jid = str(corps.get("job") or ""), str(corps.get("chemin") or "")
    films = _films_du_studio()
    for j in [film_jid] + ([chemin_jid] if chemin_jid else []):
        if j not in films or not _video_h3_octets(j):
            raise HTTPException(404, "Ce film n'est plus sur ce Studio.")
    source = _video_h3_octets(film_jid)
    try:
        images = montage.images(source)
        _, hauteur = montage.taille(source.read_bytes())
        if not fluide.tient(images, hauteur):
            raise ValueError("Film trop long pour une passe sur la carte d'ici (%d images, environ %d s de "
                             "calcul ; %d s au plus)." % (images, fluide.estimation_s(images, hauteur),
                                                          video_h3.MAISON_DUREE_MAX_S * 0.8))
        code = fluide.construire_script(source.read_bytes(),
                                        _video_h3_octets(chemin_jid).read_bytes() if chemin_jid else b"")
    except (ValueError, montage.MontageImpossible) as exc:
        raise HTTPException(422, str(exc)) from exc
    ici = h3_ici({"fichiers": list(fluide.FICHIERS)})
    if not ici["possible"]:
        raise HTTPException(409, ici["motif"].replace("de H3", "de GIMM-VFI") + " Rien n'est parti.")
    origine = read_job(film_jid)
    avant = origine.get("video") or {}
    jid = uuid.uuid4().hex
    write_job(jid, {
        "id": jid, "provider": "maison", "title": "Free AI Studio fluidification", "gpu": True, "internet": False,
        "status": "queued", "created_at": time.time(), "artifacts": [],
        "video": dict({"moteur": fluide.MOTEUR, "mode": "fluide", "mode_titre": "Film à 60 images/s",
                       "source": film_jid, "chemin": chemin_jid, "clips": [film_jid],
                       "invite": avant.get("invite", ""), "plans": avant.get("plans") or 1,
                       "secondes": avant.get("secondes"), "ips": fluide.IPS,
                       "estimation_s": round(fluide.estimation_s(images, hauteur))},
                      **({"echelle": avant["echelle"]} if avant.get("echelle") else {})),
        "titre": ((origine.get("titre") or "Film H3")[:60] + " (60 i/s)"),
    })
    threading.Thread(target=run_fluidifier, args=(jid, code), daemon=True).start()
    return read_job(jid)


def run_fluidifier(jid: str, code: str):
    """Comme run_agrandir_maison : la file de la carte, puis la machine de la carte d'ici."""
    if not attendre_la_carte(jid):
        return
    try:
        job = read_job(jid)
        job.update({"status": "running", "started_at": time.time(), "provider_effective": "maison",
                    "attente_carte": False, "file_position": None})
        write_job(jid, job)
        try:
            finish_execution(jid, "maison", maison_execute(jid, code, secondes=video_h3.MAISON_DUREE_MAX_S,
                                                           url=WORKER_COMFY_URL))
        except BackendUnavailable as exc:
            terminer_en_echec(jid, str(exc)[:1000])
    finally:
        file_carte.rendre(jid)
    job = read_job(jid)
    if job.get("status") == "failed" and not job.get("error"):
        phrase = fluide.phrase_d_echec(job.get("stderr", ""))
        if phrase:
            job["error"] = phrase
            write_job(jid, job)


@app.post("/video-h3/sous-titres")
async def video_h3_sous_titres(request: Request, authorization: Optional[str] = Header(default=None)):
    """{film} : le même film, sous-titré en français dans l'image. Rien n'est loué."""
    _h3_ou_404()
    auth(authorization)
    corps = await request.json()
    film_jid = str(corps.get("film") or "")
    if film_jid not in _films_du_studio() or not _video_h3_octets(film_jid):
        raise HTTPException(404, "Ce film n'est plus sur ce Studio.")
    if not os.getenv("FREE_TIER_MANAGER_KEY", "").strip():
        raise HTTPException(503, "L'écoute et la traduction passent par le routeur du Studio, "
                                 "injoignable d'ici (clé interne absente) : rien n'est lancé.")
    origine = read_job(film_jid)
    avant = origine.get("video") or {}
    jid = uuid.uuid4().hex
    write_job(jid, {
        "id": jid, "provider": "local", "title": "Free AI Studio sous-titres", "gpu": False, "internet": False,
        "status": "queued", "created_at": time.time(), "artifacts": [],
        "video": dict({"moteur": _moteur_du_film(avant), "mode": "sous_titres", "mode_titre": "Film sous-titré",
                       "source": film_jid, "clips": [film_jid], "invite": avant.get("invite", ""),
                       "plans": avant.get("plans") or 1, "secondes": avant.get("secondes")},
                      **({"echelle": avant["echelle"]} if avant.get("echelle") else {})),
        "titre": ((origine.get("titre") or "Film H3")[:60] + " (sous-titré)"),
    })
    threading.Thread(target=run_sous_titres, args=(jid, film_jid), daemon=True).start()
    return read_job(jid)


@app.post("/video-h3/musique")
async def video_h3_musique(request: Request, authorization: Optional[str] = Header(default=None)):
    """Une musique du Studio (page Chanson) sous un film H3, à partir de `debut_s`."""
    _h3_ou_404()
    auth(authorization)
    corps = await request.json()
    try:
        debut_s, volume = float(corps.get("debut_s") or 0), float(corps.get("volume") or 0.3)
        depart_chanson_s = float(corps.get("depart_chanson_s") or 0)
        fondu_s = float(corps.get("fondu_s") if corps.get("fondu_s") is not None else 0.3)
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, "Début, volume, départ dans la chanson ou fondu illisible.") from exc
    if not 0 < volume <= 1:
        raise HTTPException(400, "Volume hors bornes (au-dessus de 0, 1 au plus).")
    try:
        jid = await asyncio.to_thread(_mettre_musique, str(corps.get("film") or ""),
                                      str(corps.get("chanson") or ""), debut_s, volume,
                                      depart_chanson_s, fondu_s, bool(corps.get("sous_paroles")))
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    except montage.MontageImpossible as exc:
        raise HTTPException(400, str(exc)) from exc
    return read_job(jid)


def _recoller_tous(videos: list) -> bytes:
    film = videos[0]
    for suite in videos[1:]:
        film = montage.recoller_son(film, suite, 0)
    return film


# --- Scénario tourné plan par plan (PLAN 18.9) : pour les scénarios neufs --------

_SCENARIOS_VIVANTS: set = set()   # les fils en cours ; un Studio redémarré les a perdus


class _DecoupageRefuse(HTTPException):
    """Le 502 du découpage après sa redemande (dsh3-14, 12/10, film 99866da7 : « refait le mouvement », réponses
    perdues, diagnostic impossible). `detail` reste la phrase (la page l'affiche) ; la redemande et les plans de la
    dernière réponse, bornés, viennent à côté, pour le journal du film."""

    def __init__(self, raison: str, redemande: str, plans: list):
        super().__init__(502, raison)
        self.redemande, self.plans = redemande, plans


def _plans_bornes(plans: list) -> list:
    """Les plans d'une réponse refusée, bornés pour un journal : SCENARIO_PLANS_MAX plans, 300 caractères par texte."""
    def court(x):
        return str(x or "")[:300]
    return [{c: court(p.get(c)) for c in ("enchainement", "camera", "image_paroles", "ambiance")} | {
             "elements": [{c: court(e.get(c)) for c in ("nom", "debut", "mouvement", "fin")}
                          for e in (p.get("elements") or [])[:6] if isinstance(e, dict)]}
            for p in (plans or [])[:video_h3.SCENARIO_PLANS_MAX] if isinstance(p, dict)]


def _sans_faute_dure(plans: list, fiches: list) -> bool:
    """Aucune des fautes qui refusent le découpage après sa redemande (les 502 de la route)."""
    return not (video_h3.personnes_sans_nom(plans, fiches) or video_h3.objets_sans_depart(plans, fiches)
                or regles.mouvements_refaits(plans) or any(h[3] == "contraire" for h in regles.hauteurs_a_revoir(plans)))


def _plans_sans_niveau_fautif(plans: list, autres: list, numeros, fiches: list) -> tuple:
    """(plans, numéros pris) : chaque plan `numeros` est pris d'`autres` (même nombre de plans) s'il y est sans faute
    SENS (regles.niveaux_de_depart) et n'ajoute aucune faute dure ; sinon il reste."""
    pris = []
    if len(autres) != len(plans):
        return plans, pris
    for k in sorted(numeros):
        essai = [autres[k - 1] if j == k else p for j, p in enumerate(plans, 1)]
        if not any(f[0] == k for f in regles.niveaux_de_depart(essai)) and _sans_faute_dure(essai, fiches):
            plans, pris = essai, pris + [k]
    return plans, pris


@app.exception_handler(_DecoupageRefuse)
async def _decoupage_refuse_rendu(request: Request, exc: _DecoupageRefuse):
    return JSONResponse(status_code=502, content={"detail": exc.detail, "redemande": exc.redemande,
                                                  "plans": _plans_bornes(exc.plans)})


@app.post("/video-h3/scenario/decouper")
async def video_h3_scenario_decouper(request: Request, authorization: Optional[str] = Header(default=None)):
    """Le chat du Studio découpe l'histoire en plans ; rien n'est loué."""
    _h3_ou_404()
    auth(authorization)
    corps = await request.json()
    scenario = str(corps.get("scenario") or "").strip()
    if not scenario:
        raise HTTPException(400, "Écrivez d'abord le scénario.")
    if len(scenario) > video_h3.SCENARIO_MAX:
        raise HTTPException(400, "Scénario trop long (2 000 caractères au plus).")
    # Les fiches choisies (03/10) : sans elles, le découpage inventait la tenue.
    ids = corps.get("fiches") or [corps.get("fiche")]
    try:
        fiches = [video_h3.fiche_lire(f) for f in ids if isinstance(f, str) and f]
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    scenario = await _histoire_en_anglais(scenario, [f["nom"] for f in fiches])
    # FILM AUTO v2 (12/10) : le film des plans tourne chaque plan seul ; « coupe » par défaut entre ses plans.
    par_plan = corps.get("chemin") == "plans"
    consigne = video_h3.consigne_decoupage(scenario, fiches, par_plan=par_plan)
    reponse = await _chat_du_studio(consigne, "le découpage en plans")
    try:
        plans = video_h3.exiger_cadrages(video_h3.lire_decoupage(reponse, scenario))
    except ValueError as exc:
        raise HTTPException(502, str(exc)) from exc
    # 08/10, film eb1712 : « A character » au lieu de la fiche ; le maître a peint quelqu'un d'autre. Redemandé une
    # fois avec la raison (en essai aussi : le film automatique n'y redemande pas), puis refusé en le disant.
    # 08/10, films d151 et b2faa : la lanterne hors champ au début, « is handed over » sans personne pour la tendre.
    # Même redemande, une seule pour les deux fautes.
    # 09/10, spec F, film eb1712 : la montée du plan 1 redite au plan 2, une suite. Même redemande.
    sans_nom = video_h3.personnes_sans_nom(plans, fiches)
    sans_depart = video_h3.objets_sans_depart(plans, fiches)
    refaits = regles.mouvements_refaits(plans)
    # 09/10, point 5, étape 0 : un nom par objet dans tout le film (REGLE_NOM_UNIQUE). Même redemande ; après elle,
    # jamais de 502 pour un nom : le repli déterministe plus bas (unifier_noms_d_objets).
    noms_fiches = [f["nom"] for f in fiches]
    noms_objets = video_h3.noms_d_objets_a_revoir(plans, noms_fiches)
    # G4 (dsh3-14, 10/10, film c2cff) : une montée qui finit au sol. Même redemande ; après elle, une hauteur à
    # contre-sens est un 502, une hauteur non écrite part au journal du film (hauteur_absente), jamais un 502.
    hauteurs = regles.hauteurs_a_revoir(plans)
    # W2 / W6 (dsh3-14, 12/10, film 8348c1b1), film des plans seulement : une coupe sans changement franc (même
    # taille ou presque, même angle, même lieu) et une suite qui re-pose son départ. Même redemande ; après elle, au
    # journal du film (coupe_molle, pose_de_suite), jamais un 502.
    molles = regles.coupes_molles(plans) if par_plan else []
    poses = regles.poses_de_suite(plans) if par_plan else []
    # (b), dsh3-14, 12/10, film f83ffddc : « wind howls outside ». Même redemande ; après elle, au journal du film.
    ambiances = video_h3.ambiances_interdites(plans) if par_plan else []
    # dsh3-14, 13/10, film 32108e4a : le plan 3 n'était plus qu'une pose, « il allume la grande lampe » perdu. Même
    # redemande ; après elle, au journal du film (plan_sans_action), jamais un 502.
    sans_action = regles.plans_sans_action(plans, noms_fiches) if par_plan else []
    # SENS (dsh3-5f, 13/10, film 21768bbb) : « Large lamp : at the summit » au départ d'une montée, l'image a été
    # dessinée au sommet. Même redemande ; après elle, au journal du film (niveau_de_depart), jamais un 502.
    niveaux = regles.niveaux_de_depart(plans) if par_plan else []
    redemande, redemande_sens, niveau_rendu, niveau_corrige, premiers = "", "", [], [], plans
    if sans_nom or sans_depart or refaits or noms_objets or hauteurs or molles or poses or ambiances or sans_action \
            or niveaux:
        raisons = ([video_h3.raison_sans_nom(sans_nom, fiches, anglais=True)] if sans_nom else []) \
            + ([video_h3.raison_objets_sans_depart(sans_depart, anglais=True)] if sans_depart else []) \
            + ([regles.raison_mouvements_refaits(refaits, anglais=True)] if refaits else []) \
            + ([video_h3.raison_noms_d_objets(noms_objets)] if noms_objets else []) \
            + ([regles.raison_hauteurs(hauteurs, anglais=True)] if hauteurs else [])
        if par_plan:
            # W6, cause (dsh3-14, 12/10, film f83ffddc) : la redemande était aveugle (consigne + raisons, sans la
            # réponse) et la coupe molle n'y venait qu'en 6e ; le chat refaisait tout et gardait « coupe ». Film des
            # plans : molles et poses en premier, la réponse jointe, seul ce que les raisons nomment change.
            raisons = ([regles.raison_coupes_molles(molles)] if molles else []) \
                + ([regles.raison_poses_de_suite(poses)] if poses else []) \
                + ([regles.raison_plans_sans_action(sans_action, scenario)] if sans_action else []) \
                + ([regles.raison_niveaux_de_depart(niveaux)] if niveaux else []) + raisons \
                + ([video_h3.raison_ambiances_interdites(ambiances)] if ambiances else [])
            redemande = " ".join(raisons)
            reponse = await _chat_du_studio(
                consigne + "\n\nYour previous answer was:\n" + str(reponse).strip() + "\n\nIt could not be used: "
                + redemande + " Give the whole JSON array again, changing only what these reasons name; keep "
                "everything else exactly as it was.", "le découpage en plans")
        else:
            redemande = " ".join(raisons)
            reponse = await _chat_du_studio(consigne + "\n\nYour previous answer could not be used: " + redemande
                                            + " Try again.", "le découpage en plans")
        try:
            plans = video_h3.exiger_cadrages(video_h3.lire_decoupage(reponse, scenario))
        except ValueError as exc:
            raise HTTPException(502, str(exc)) from exc
        sans_nom = video_h3.personnes_sans_nom(plans, fiches)
        if sans_nom:
            raise _DecoupageRefuse(video_h3.raison_sans_nom(sans_nom, fiches), redemande, plans)
        sans_depart = video_h3.objets_sans_depart(plans, fiches)
        if sans_depart:
            raise _DecoupageRefuse(video_h3.raison_objets_sans_depart(sans_depart), redemande, plans)
        refaits = regles.mouvements_refaits(plans)
        if refaits:
            raise _DecoupageRefuse(regles.raison_mouvements_refaits(refaits), redemande, plans)
        contraires = [h for h in regles.hauteurs_a_revoir(plans) if h[3] == "contraire"]
        if contraires:
            raise _DecoupageRefuse(regles.raison_hauteurs(contraires), redemande, plans)
        # SENS rejoué après TOUTE redemande (propriétaire, 14/10, banc 1 du phare) : redemandée pour d'autres fautes,
        # la réponse a mis « the large lamp … at the top » au départ du plan 1, juste dans la 1re. Le plan de la 1re
        # réponse revient ; fautif dans les deux, une redemande SENS seule (seuls ses plans fautifs sont pris), puis
        # le journal (niveau_de_depart), jamais un 502.
        if par_plan:
            fautifs = {f[0] for f in regles.niveaux_de_depart(plans)} - {f[0] for f in niveaux}
            plans, niveau_rendu = _plans_sans_niveau_fautif(plans, premiers, fautifs, fiches)
            restent = regles.niveaux_de_depart(plans)
            if restent:
                redemande_sens = regles.raison_niveaux_de_depart(restent)
                reponse = await _chat_du_studio(
                    consigne + "\n\nYour previous answer was:\n" + json.dumps(plans, ensure_ascii=False)
                    + "\n\nIt could not be used: " + redemande_sens + " Give the whole JSON array again, changing "
                    "only what these reasons name; keep everything else exactly as it was.", "le découpage en plans")
                try:
                    cibles = video_h3.exiger_cadrages(video_h3.lire_decoupage(reponse, scenario))
                except ValueError:
                    cibles = []
                plans, niveau_corrige = _plans_sans_niveau_fautif(plans, cibles, {f[0] for f in restent}, fiches)
    # W6, filet (dsh3-14, 12/10) : la coupe molle restée après la redemande devient une suite quand ses gardes le
    # permettent (regles.convertir_coupes_molles) ; sinon elle reste une coupe, au journal (coupe_molle).
    converties, gardees = [], []
    if par_plan:
        plans, converties, gardees = regles.convertir_coupes_molles(plans, noms_fiches)
    nommes = json.loads(json.dumps(plans))
    continuite = await _continuite(plans, scenario)
    plans, continuite, relecture = await _relire_et_corriger(plans, continuite, scenario,
                                                             [f["nom"] for f in fiches])
    # Second tour (29/09, gare : la seconde relecture a demandé le geste qui ouvre le
    # parapluie, rien ne l'a corrigé, et le parapluie est passé tête en bas ; « oui fais
    # le second tour de correction »). Seulement après un premier tour gardé ; mêmes
    # règles pour être gardé.
    if relecture.get("corrige") and continuite.get("ok") is False:
        plans, continuite, second = await _relire_et_corriger(plans, continuite, scenario,
                                                              [f["nom"] for f in fiches])
        relecture["second_tour"] = second
    # Une correction du relecteur qui a retiré un nom : le plan d'avant la relecture revient (un 502 ici
    # arrêterait tout le film automatique, dsh3-14, 08/10).
    retablis = [k for k, _ in video_h3.personnes_sans_nom(plans, fiches)]
    if retablis:
        plans = ([nommes[k - 1] if k in retablis else p for k, p in enumerate(plans, 1)]
                 if len(plans) == len(nommes) else nommes)
    # Même chose pour un objet que la relecture a remis hors champ (spec C, dsh3-14, 08/10) ; les plans d'avant la
    # relecture ont passé objets_sans_depart plus haut.
    objets_retablis = sorted({k for k, _, _ in video_h3.objets_sans_depart(plans, fiches)})
    if objets_retablis:
        plans = ([nommes[k - 1] if k in objets_retablis else p for k, p in enumerate(plans, 1)]
                 if len(plans) == len(nommes) else nommes)
    # Et pour un mouvement que la relecture fait refaire (spec F, 09/10).
    mouvements_retablis = sorted({k for k, _, _ in regles.mouvements_refaits(plans)})
    if mouvements_retablis:
        plans = ([nommes[k - 1] if k in mouvements_retablis else p for k, p in enumerate(plans, 1)]
                 if len(plans) == len(nommes) else nommes)
    # Et pour une hauteur que la relecture met à contre-sens (G4, revue dsh3-14, 10/10 : c'est le cas de c2cff) ; les
    # plans d'avant la relecture n'en ont aucune (502 plus haut).
    hauteurs_retablies = sorted({h[0] for h in regles.hauteurs_a_revoir(plans) if h[3] == "contraire"})
    if hauteurs_retablies:
        plans = ([nommes[k - 1] if k in hauteurs_retablies else p for k, p in enumerate(plans, 1)]
                 if len(plans) == len(nommes) else nommes)
    # Et pour un départ que la relecture rend fautif selon SENS (propriétaire, 14/10 : rejoué après toute réécriture).
    niveaux_retablis = sorted({f[0] for f in regles.niveaux_de_depart(plans)}
                              - {f[0] for f in regles.niveaux_de_depart(nommes)}) if par_plan else []
    if niveaux_retablis:
        plans = ([nommes[k - 1] if k in niveaux_retablis else p for k, p in enumerate(plans, 1)]
                 if len(plans) == len(nommes) else nommes)
    # Et pour une suite du filet W6 que la relecture a remise en pose ou fait partir d'ailleurs (revue W7, 3) : la
    # relecture ne refait pas la coupe (lire_correction garde l'enchaînement), mais réécrit texte et tableau.
    poses_relues = {k for k, _ in regles.poses_de_suite(plans)}
    suites_retablies = sorted(c["plan"] for c in converties if c["plan"] <= len(plans) and (
        c["plan"] in poses_relues or regles.depart_ailleurs(plans[c["plan"] - 1], plans[c["plan"] - 2], noms_fiches)))
    if suites_retablies:
        plans = ([nommes[k - 1] if k in suites_retablies else p for k, p in enumerate(plans, 1)]
                 if len(plans) == len(nommes) else nommes)
    plans, marques = await _marquer_repliques(plans)
    plans, scissions = await _scinder_repliques(plans)
    # 03/10, propriétaire : « les attributs sont toujours avec des images, jamais en texte ».
    plans, tenues = video_h3.sans_tenue_du_texte(plans, scenario)
    # Point 5, étape 0 : un nom par objet, choisi par le code dans elements[] et, depuis J2 (11/10), dans le texte
    # hors répliques ; ce qui reste va au journal du film (noms_restants), jamais un 502.
    plans, unifies, restants = video_h3.unifier_noms_d_objets(plans, noms_fiches)
    # G4 : une hauteur non écrite, lue sur les plans rendus (après la relecture) ; au journal du film seulement.
    hauteur_absente = [{"plan": k, "nom": n, "sens": s, "debut": d, "fin": fi}
                       for k, n, s, f, d, fi in regles.hauteurs_a_revoir(plans) if f == "absente"]
    # W2 / W6 : ce qui reste après la redemande, lu sur les plans rendus ; au journal du film seulement.
    # La garde qui a gardé la coupe, tant que les numéros de plan n'ont pas bougé (une scission les décale).
    gardes = {g["plan"]: g["garde"] for g in gardees} if len(plans) == len(nommes) else {}
    coupe_molle = [dict({"plan": k, "avant": a, "cadrage": b}, **({"garde": gardes[k]} if k in gardes else {}))
                   for k, a, b in regles.coupes_molles(plans)] if par_plan else []
    pose_de_suite = [{"plan": k, "phrase": p} for k, p in regles.poses_de_suite(plans)] if par_plan else []
    ambiance_interdite = [{"plan": k, "mots": m} for k, m in video_h3.ambiances_interdites(plans)] if par_plan else []
    replique_apres_arret = ([{"plan": k, "phrase": p} for k, p in regles.repliques_apres_arret(plans)]
                            if par_plan else [])
    plan_sans_action = ([{"plan": k, "texte": t[:300]} for k, t in regles.plans_sans_action(plans, noms_fiches)]
                        if par_plan else [])
    niveau_de_depart = ([{"plan": k, "nom": n, "sens": s, "faute": f}
                         for k, n, s, f, _ in regles.niveaux_de_depart(plans)] if par_plan else [])
    return dict({"plans": plans, "continuite": continuite, "relecture": relecture, "histoire_anglais": scenario,
                 "marques": marques, "scissions": scissions}, **({"tenue_retiree": tenues} if tenues else {}),
                **({"noms_unifies": unifies} if unifies else {}),
                **({"noms_restants": restants} if restants else {}),
                **({"redemande": redemande} if redemande else {}),
                **({"hauteur_absente": hauteur_absente} if hauteur_absente else {}),
                **({"coupe_molle": coupe_molle} if coupe_molle else {}),
                **({"pose_de_suite": pose_de_suite} if pose_de_suite else {}),
                **({"coupe_convertie": converties} if converties else {}),
                **({"ambiance_interdite": ambiance_interdite} if ambiance_interdite else {}),
                **({"replique_apres_arret": replique_apres_arret} if replique_apres_arret else {}),
                **({"plan_sans_action": plan_sans_action} if plan_sans_action else {}),
                **({"niveau_de_depart": niveau_de_depart} if niveau_de_depart else {}),
                **({"redemande_sens": [redemande_sens]} if redemande_sens else {}),
                **({"niveau_rendu": niveau_rendu} if niveau_rendu else {}),
                **({"niveau_corrige": niveau_corrige} if niveau_corrige else {}),
                **({"niveau_retabli": niveaux_retablis} if niveaux_retablis else {}),
                **({"nom_retabli": retablis} if retablis else {}),
                **({"objet_retabli": objets_retablis} if objets_retablis else {}),
                **({"mouvement_retabli": mouvements_retablis} if mouvements_retablis else {}),
                **({"hauteur_retablie": hauteurs_retablies} if hauteurs_retablies else {}),
                **({"suite_retablie": suites_retablies} if suites_retablies else {}))


async def _scinder_repliques(plans: list) -> tuple:
    """Chaque plan à plusieurs répliques coupé en plans d'une réplique (30/09, film
    campus ; « la découpe doit être hard codée (et proposée) dans le studio »). Une
    découpe illisible, ou qui dépasserait les limites du scénario, n'est pas posée :
    elle est dite, avec sa raison, et le plan reste tel quel."""
    notes = []
    for i in reversed(video_h3.plans_a_scinder(plans)):
        note = {"plan": i + 1}
        consigne = video_h3.consigne_scission(plans[i])
        for essai in (1, 2):
            try:
                morceaux = video_h3.lire_scission(await _chat_du_studio(consigne, "la découpe d'un plan à deux répliques"),
                                                  plans[i])
                plans = video_h3.scinder(plans, i, morceaux)
                note.pop("erreur", None)
                note["en"] = len(morceaux)
                break
            except HTTPException as exc:
                note["erreur"] = str(exc.detail)
                break
            except ValueError as exc:
                note["erreur"] = str(exc)
                if "au plus" in str(exc):   # une limite du scénario : redemander n'y change rien
                    break
                consigne += "\n\nYour previous answer could not be used (%s). Try again." % exc
        notes.append(note)
    return plans, sorted(notes, key=lambda n: n["plan"])


@app.post("/video-h3/scenario/scinder")
async def video_h3_scenario_scinder(request: Request, authorization: Optional[str] = Header(default=None)):
    """Les plans relus (ou un ancien scénario) : ceux à plusieurs répliques sont coupés ; rien n'est loué."""
    _h3_ou_404()
    auth(authorization)
    try:
        plans = video_h3.verifier_plans((await request.json()).get("plans"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    plans, scissions = await _scinder_repliques(plans)
    return {"plans": plans, "scissions": scissions}


async def _marquer_repliques(plans: list) -> tuple:
    """La langue et l'émotion de chaque réplique (30/09) : sans marque, une réplique part
    dans la langue de son personnage. Un échec ici ne perd pas le découpage : il est dit."""
    consigne = video_h3.consigne_marquer(plans)
    if not consigne:
        return plans, {"demandees": 0}
    try:
        marques = video_h3.poser_marques(plans, await _chat_du_studio(consigne, "les marques des répliques"))
    except HTTPException as exc:
        return plans, {"erreur": str(exc.detail)}
    except ValueError as exc:
        return plans, {"erreur": str(exc)}
    return marques, {"demandees": len(video_h3._repliques_a_marquer(plans)),
                     "sans_langue_ou_emotion": len(video_h3._repliques_a_marquer(marques))}


async def _histoire_en_anglais(histoire: str, noms=()) -> str:
    """Règle 0 : l'histoire de l'utilisateur en anglais, avant tout découpage (30/09).
    Toujours traduite (une histoire courte n'a pas trois mots-outils à reconnaître) ;
    déjà en anglais, elle revient la même. Deux essais, puis refus (502). `noms` : ceux des
    fiches choisies, gardés tels quels (W2b, 09/10 : « le vieux gardien de phare » de d151)."""
    consigne = video_h3.consigne_histoire_anglais(histoire, noms)
    for essai in (1, 2):
        try:
            return video_h3.lire_histoire_anglais(await _chat_du_studio(
                consigne, "la traduction de l'histoire en anglais"), histoire, noms)
        except ValueError as exc:
            if essai == 2:
                raise HTTPException(502, str(exc)) from exc
            consigne += ("\n\nYour previous answer could not be used (%s) Translate again, every word outside "
                         "the quoted dialogue in English, the dialogue copied exactly." % exc)


def _noms_des_fiches(ids) -> list:
    """Les noms des fiches `ids` (personnes et objets), une fiche illisible passée. Sans les poses : distribution()
    les laisse de côté exprès, ce ne sont pas des noms que le texte dit (revue W2b)."""
    noms = []
    for fid in ids or []:
        try:
            fiche = video_h3.fiche_lire(fid)
        except (ValueError, TypeError):
            continue
        if fiche.get("genre") != "pose":
            noms.append(fiche["nom"])
    return noms


async def _relire_et_corriger(plans: list, continuite: dict, histoire: str, noms=()) -> tuple:
    """Le relecteur a trouvé des problèmes : le texte est corrigé une fois (gratuit ;
    répliques et nombre de plans intouchables), puis relu. La correction n'est gardée
    que si la seconde relecture trouve moins de problèmes. Demande du propriétaire,
    29/09 : « rajoute un reviewer pour le scénario complet qui fera comme toi »."""
    if continuite.get("ok") is not False:
        return plans, continuite, {"trouves": [], "corrige": False}
    trouves = continuite["problemes"]
    retours = ("Review of the text BEFORE shooting (nothing is filmed yet): "
               + " ; ".join("shot %d: %s" % (p["plan"], p["quoi"]) for p in trouves))
    consigne = video_h3.consigne_correction(plans, retours, histoire, noms)
    # Banc du 29/09 (10 découpages, gravité) : 5 corrections sur 10 illisibles, le
    # chat rendait plus de plans qu'il n'en recevait. La cause est le modèle
    # (MODELE_CORRECTION) ; la seconde demande, qui le lui dit, reste en filet.
    for essai in (1, 2):
        try:
            corriges = video_h3.lire_correction(await _chat_du_studio(
                consigne, "la correction du scénario", modele=MODELE_CORRECTION), plans)
            break
        except ValueError as exc:
            if essai == 2:
                return plans, continuite, {"trouves": trouves, "corrige": False, "erreur": str(exc)}
            consigne += ("\n\nYour previous answer could not be used: it must be a JSON array of exactly %d "
                         "shots, the same shots in the same order, rewritten; never split or add a shot." % len(plans))
        except HTTPException as exc:
            return plans, continuite, {"trouves": trouves, "corrige": False, "erreur": str(exc.detail)}
    # 03/10 : une tenue que ni l'histoire ni le plan ne donnaient (la fiche la donne) est retirée.
    corriges, tenues = video_h3.sans_tenue_inventee(corriges, plans, histoire)
    if all(n["image_paroles"] == p["image_paroles"] and n.get("ambiance") == p.get("ambiance")
           for n, p in zip(corriges, plans)):
        return plans, continuite, dict({"trouves": trouves, "corrige": False,
                                         "erreur": "La correction n'a rien changé au texte."},
                                        **({"tenue_retiree": tenues} if tenues else {}))
    apres = await _continuite(corriges, histoire)
    # Mesuré le 29/09 : la correction retirait bien « facing the camera » (2 fois sur 2),
    # mais la seconde relecture, qui varie d'un appel à l'autre, relevait un AUTRE petit
    # point, et le compte égal rejetait la correction. Gardée aussi quand les mots cités
    # ont quitté leur plan et que le compte ne monte pas.
    cites = [p for p in trouves if p.get("citation")]
    partis = bool(cites) and all(
        f" {video_h3._norme_replique(p['citation'])} " not in f" {video_h3._norme_replique(corriges[p['plan'] - 1]['image_paroles'])} "
        for p in cites)
    # Mesuré le 29/09 (découpage au retournement sauté, 3 essais) : la correction
    # réparait le plan 3 les trois fois, puis la seconde relecture ajoutait 2 ou 3
    # remarques mineures sur les plans 1 et 2, que la correction n'avait pas touchés
    # (« rappeler le décor »). Seuls comptent les plans que la correction a changés.
    changes = {k + 1 for k, (n, p) in enumerate(zip(corriges, plans))
               if n["image_paroles"] != p["image_paroles"] or n.get("ambiance") != p.get("ambiance")}
    restent = [p for p in apres.get("problemes") or [] if p["plan"] in changes]
    avant = [p for p in trouves if p["plan"] in changes]
    if apres.get("ok") is None or len(restent) > len(avant) or (len(restent) == len(avant) and not partis):
        return plans, continuite, {"trouves": trouves, "corrige": False,
                                   "erreur": "La correction n'a pas fait mieux : le texte d'origine est gardé."}
    return corriges, apres, dict({"trouves": trouves, "corrige": True}, **({"tenue_retiree": tenues} if tenues else {}))


async def _continuite(plans: list, histoire: str, deja_filmes=None, fins_vues=None, departs_vus=None) -> dict:
    """Le contrôle de continuité du texte (gratuit) ; illisible, il le dit sans
    rien bloquer : c'est une aide, le propriétaire relit. `deja_filmes` : les plans
    repris d'un rejeu, dont le film fait foi, pas le texte (02/10) ; `fins_vues` :
    {numéro: JPEG} de la vraie dernière image de certains d'entre eux, jointe ;
    `departs_vus` : {numéro: image} de l'image de départ des coupes, jointe (03/10)."""
    vues, departs = sorted(fins_vues or {}), sorted(departs_vus or {})
    images = [_data_url(fins_vues[n]) for n in vues] + [_data_url(departs_vus[n]) for n in departs]
    try:
        c = video_h3.lire_continuite(await _chat_du_studio(
            video_h3.consigne_continuite(plans, histoire, deja_filmes, vues, departs), "le contrôle de continuité",
            images=images or None, modele=video_h3.MODELE_JUGE), len(plans),
            [p["image_paroles"] + " " + p.get("ambiance", "") for p in plans], deja_filmes)
    except (ValueError, HTTPException) as exc:
        return {"ok": None, "problemes": [], "details": [], "etats": [], "erreur": str(getattr(exc, "detail", exc))}
    # Le tableau des éléments (29/09) : un élément qui surgit sans origine se voit
    # sans avis de modèle ; il est toujours bloquant.
    ruptures = video_h3.apparitions_du_tableau(plans)
    if ruptures:
        c = dict(c, ok=False, problemes=c["problemes"] + ruptures)
    return c


def _histoire(plans: list) -> str:
    return " ".join(p["image_paroles"] for p in plans)


REGLAGES_SCENARIO = ("fiche", "fiches", "langues", "langue", "musique", "longueur", "graine",
                     "definition", "decor",   # `decor` : la fiche du lieu (02/10), jointe aux images des coupes
                     "plan_par_plan",         # 02/10 : arrêt après chaque plan neuf, pour le valider
                     "invite_legere",         # 02/10 : invite H3 sans redites (sujets_des_fiches), à l'essai
                     "decor_video",           # 03/10 : la vue du décor part aussi à H3 (preparer)
                     "decor_son")             # 05/10 : la piste son du lieu aussi, en <Audio j> (preparer)


def _scenario_prepare(corps: dict, plans: list) -> tuple:
    """Les plans contrôlés, AVANT le premier sou : (réglages, musique, à tourner). ValueError sinon."""
    commun = {k: corps.get(k) for k in REGLAGES_SCENARIO}
    chanson = str(corps.get("musique_chanson") or "")
    if not (commun["fiche"] or commun["fiches"]):
        raise ValueError("Choisissez le personnage du scénario (une fiche de casting).")
    if commun["decor"]:
        video_h3.fiche_lieu_image(commun["decor"])   # un décor avec son image, sinon ValueError
    musique = None
    if chanson:
        # Une seule piste posée après coup, du début du plan N à la fin : trois
        # clips tournés à part auraient chacun leur musique, changée à la coupe.
        if chanson not in {c["id"] for c in _chansons_pretes()}:
            raise ValueError("Cette musique n'est plus sur ce Studio.")
        try:
            a_partir = int(corps.get("musique_a_partir_du_plan") or 1)
        except (TypeError, ValueError):
            a_partir = 0
        if not 1 <= a_partir <= len(plans):
            raise ValueError("La musique doit commencer à un des plans du scénario.")
        musique = {"chanson": chanson, "a_partir_du_plan": a_partir}
        commun["musique"] = ""
    a_tourner = []
    for p in plans:
        payload = dict(commun, image_paroles=p["image_paroles"], ambiance=p["ambiance"], coupe_s=0, images=[],
                       elements=p.get("elements") or [],   # qui l'image de départ montre (01/10)
                       camera=p.get("camera"),             # le menu « Caméra » du plan (01/10)
                       longueur=p.get("longueur") or commun.get("longueur"),   # sa « Durée », sinon celle du scénario
                       # Les fiches du film : le (Sx) de chacun y est compté (W2c), même quand le plan en retire une.
                       locuteurs_film=commun["fiches"] or ([commun["fiche"]] if commun["fiche"] else []))
        if p["enchainement"] == "coupe" and p.get("image_depart"):
            # Parti de son image validée : H3 la suit à coup sûr ; les fiches ne
            # donnent plus que les voix, et la description de l'image passe à H3.
            definition = str(commun.get("definition") or video_h3.DEFINITION_PAR_DEFAUT)
            if definition not in video_h3.DEFINITIONS:
                raise ValueError("Définition non proposée.")
            try:
                image = montage.recadrer_image(video_h3.depart_lire(p["image_depart"]),
                                               *video_h3.DEFINITIONS[definition])
            except montage.MontageImpossible as exc:
                raise ValueError(str(exc)) from exc
            image_b64 = base64.b64encode(image).decode()
            # Avec les photos des fiches quand elles tiennent (9 images au plus) : un
            # départ d'image seule réinventait le visage (29/09). Sinon, l'image seule.
            # Trop de photos pour tenir avec l'image : le visage de face de chaque
            # personne seulement (30/09), plutôt que perdre fiches et voix.
            nb_photos, visages_seuls = video_h3.photos_avec_depart(commun["fiches"] or [commun["fiche"]])
            if 0 < nb_photos < video_h3.MODES["references"]["images_max"]:
                payload.update(mode="references", depart_reference=image_b64, visages_seuls=visages_seuls)
            else:
                payload.update(mode="premiere", images=[image_b64],
                               description_premiere=p.get("description_depart", ""))
            video_h3.preparer(payload)
        elif p["enchainement"] == "coupe":
            payload["mode"] = "references"
            video_h3.preparer(payload)
        else:
            # La suite part de la dernière image, qui n'existera qu'au tournage. Elle
            # garde ses fiches (30/09) : contrôlée ici en mode Références avec une photo
            # de fiche à la place de l'image ; sans place pour elles, l'image seule.
            ids = commun["fiches"] or ([commun["fiche"]] if commun["fiche"] else [])
            nb_photos, visages_seuls = video_h3.photos_avec_depart(ids)
            if 0 < nb_photos < video_h3.MODES["references"]["images_max"]:
                payload.update(mode="references", visages_seuls=visages_seuls)
                video_h3.controler_suite(payload)   # l'invite du tournage, pas le texte nu (bug 20)
            else:
                payload.update(mode="premiere", fiche=None, fiches=None, langues=None)
                video_h3.preparer(dict(payload, mode="texte"))
        a_tourner.append({"enchainement": p["enchainement"], "payload": payload, "numero": len(a_tourner) + 1})
    return commun, musique, a_tourner


# --- Les règles numérotées, vérifiées avant le premier sou (30/09) -----------------
# Demande du propriétaire après l'audit des deux films : « add a reviewer that say for
# each clip that rule n° 1 to xx are followed ». Les règles et leurs contrôles sont dans
# regles.py ; ici, ce qui appelle le modèle qui voit, et la garde du tournage.
# La règle 4 (la voix de chaque locuteur) est « hard coded » : même « tourner quand
# même » ne la passe pas.
REGLES_SANS_PASSE_DROIT = (4,)


def _fiches_du_scenario(commun: dict) -> list:
    fiches = []
    for fid in commun.get("fiches") or ([commun["fiche"]] if commun.get("fiche") else []):
        try:
            f = video_h3.fiche_lire(fid)
        except ValueError:
            continue
        fiches.append({"id": f["id"], "nom": f["nom"], "description": f["description"],
                       "genre": f.get("genre") or "personne", "voix": f.get("voix"),
                       "voix_langues": f.get("voix_langues") or {}})
    return fiches


def _voix_envoyees(plan: dict, fiches: list, langues: dict | None = None,
                   langue: str = video_h3.LANGUE_PAROLES) -> set:
    """Les fiches dont la voix part VRAIMENT avec ce plan, comme _scenario_prepare et
    video_h3.preparer les choisissent : aucune quand les photos ne tiennent pas avec l'image
    (de départ ou dernière du plan d'avant) ; sinon les VOIX_PAR_PLAN premières personnes à
    voix QUI PARLENT dans ce plan, dans l'ordre des fiches. Revue du 30/09 : la règle 4
    disait « suivie » pour une voix qui ne partait pas."""
    # Une suite part de sa dernière image comme une coupe de son image de départ (30/09).
    if plan.get("image_depart") or plan.get("enchainement") == "suite":
        try:
            nb_photos, _ = video_h3.photos_avec_depart([f["id"] for f in fiches])
        except ValueError:
            nb_photos = 0
        if not 0 < nb_photos < video_h3.MODES["references"]["images_max"]:
            return set()
    objets = {k: f.get("genre") for k, f in enumerate(fiches) if f.get("genre", "personne") != "personne"}
    # Une voix par langue parlée (30/09), choisie comme video_h3.preparer la choisit.
    sujets = [(f["nom"], (langues or {}).get(f["id"]) or langue) for f in fiches]
    dites = []
    for t in (plan.get("image_paroles", ""), plan.get("ambiance", "")):
        video_h3.attribuer_repliques(t, sujets, objets=objets, releve=dites)
    parlants = [{} if k in objets else f for k, f in enumerate(fiches)]
    return {fiches[k]["id"] for k, _l in video_h3.voix_du_plan(dites, parlants)}


async def _controle_image(image: bytes, attendus: list, absents: list, personnes: list, quoi: str,
                          essais: int = 1):
    """Règles 6 à 8 sur une image (de départ, ou la dernière du plan d'avant) : présence
    et nombre de chaque élément, hors champ compris, texte ajouté, visage de chaque
    personnage de fiche présent. Rend (règles, erreur de lecture ou "")."""
    presence, erreur = None, ""
    if attendus or absents:
        for _ in range(essais):
            try:
                presence = regles.lire_presence(await _chat_du_studio(
                    regles.consigne_presence(attendus, absents), quoi, images=[_data_url(image)],
                    modele=video_h3.MODELE_JUGE), len(attendus) + len(absents))
                erreur = ""
                break
            except (ValueError, HTTPException) as exc:
                erreur = str(getattr(exc, "detail", exc))
    ressemblances = {}
    for f, a in personnes:
        try:
            avis = await _comparer_visage(image, f["id"], a["ou"])
            # 02/10, film 4, plan 4 refusé : « Ressemblance faible : Tyler » sur la fin du plan 3 ;
            # rejoué 3 fois, « moyenne » 3 fois. Un « faible » seul ne bloque plus : il est redemandé,
            # et le second avis compte.
            if avis.get("ressemblance") == "faible":
                avis = await _comparer_visage(image, f["id"], a["ou"])
            ressemblances[f["nom"]] = avis.get("ressemblance")
        except HTTPException:
            ressemblances[f["nom"]] = None
    mains = {}
    for f, a in personnes:   # règle 16 (02/10) : seulement là où le tableau dit les mains
        if video_h3.attend_des_mains(a["ou"]):
            mains[f["nom"]] = await _verifier_mains(image, f, a)
    return regles.regles_depart(attendus, presence, ressemblances, absents, mains), erreur


async def _verifier_mains(image: bytes, fiche: dict, attendu: dict) -> tuple:
    """(ok True | False | None, pourquoi) : le personnage trouvé et recadré, chaque main
    décrite sans le texte attendu, puis comparée au tableau sans l'image (règle 16)."""
    qui = "%s (%s)" % (fiche["nom"], video_h3.sans_age(fiche.get("description") or ""))
    try:
        boite = video_h3.lire_visage(await _chat_du_studio(video_h3.consigne_corps(qui, attendu["ou"]),
                                                           "la recherche des mains", images=[_data_url(image)],
                                                           modele=video_h3.MODELE_JUGE))
        if not boite:
            return None, "personnage introuvable sur l'image"
        gros = montage.recadrer_zone(image, video_h3.zone_corps(boite), 768)
        vu = video_h3.lire_mains(await _chat_du_studio(video_h3.CONSIGNE_MAINS, "la lecture des mains",
                                                       images=[_data_url(gros)], modele=video_h3.MODELE_JUGE))
        contradiction, pourquoi = video_h3.lire_contradiction(await _chat_du_studio(
            video_h3.consigne_mains_attendues(fiche["nom"], attendu["ou"], vu), "la comparaison des mains",
            modele=video_h3.MODELE_JUGE))
    except (ValueError, HTTPException, montage.MontageImpossible) as exc:
        return None, str(getattr(exc, "detail", exc))
    if contradiction:
        return False, "%s (vu : main droite %s, main gauche %s)" % (pourquoi or "main contraire au tableau",
                                                                   vu["main_droite"], vu["main_gauche"])
    return True, ""


async def _regles_depart(plan: dict, fiches: list) -> dict:
    """Règles 6 à 8 d'un plan parti de son image : compte des éléments, texte ajouté,
    visage de chaque personnage présent. Gardé par image et par attendus : un second
    contrôle de la même image ne rappelle pas le modèle."""
    triplets = [(f["nom"], f["description"], f["genre"]) for f in fiches]
    attendus = regles.attendus_du_depart(plan, triplets)
    absents = regles.absents_du_depart(plan, triplets)
    personnes = [(f, a) for a in attendus if a["personne"] for f in fiches
                 if regles._cle(f["nom"]) == regles._cle(a["nom"])]
    # La clé compte aussi les photos des fiches et le modèle qui voit (revue du 30/09 :
    # une photo changée gardait l'ancien verdict de visage).
    photos = []
    for f, _ in personnes:
        try:
            photos.append(sorted((video_h3.fiche_lire(f["id"]).get("images") or {}).items()))
        except ValueError:
            photos.append(None)
    empreinte = hashlib.sha256(json.dumps([plan["image_depart"], attendus, absents, [f["id"] for f, _ in personnes],
                                           photos, video_h3.MODELE_JUGE],
                                          ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()[:16]
    # Pas dans DOSSIER_DEPARTS même : depart_lire y prend le premier « <id>.* ».
    cache = video_h3.DOSSIER_DEPARTS / "regles" / f"{plan['image_depart']}-{empreinte}.json"
    try:
        return {int(n): v for n, v in json.loads(cache.read_text(encoding="utf-8")).items()}
    except (OSError, ValueError):
        pass
    image = video_h3.depart_lire(plan["image_depart"])
    r, _ = await _controle_image(image, attendus, absents, personnes, "le contrôle de l'image de départ")
    # Un contrôle illisible se refait ; la règle 16 sans aucune main dite est sans objet, pas illisible.
    sans_mains = not any(video_h3.attend_des_mains(a["ou"]) for _, a in personnes)
    if all(v["ok"] is not None for n, v in r.items() if not (n == 16 and sans_mains)):
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
    return r


async def _verifier_scenario(plans: list, commun: dict, continuite=None, deja_filmes=None,
                             fins_vues=None) -> list:
    """Le rapport des règles 0 à 8, plan par plan : [{plan, regles: [{n, regle, ok, pourquoi}]}].
    Gratuit (chat du Studio et modèle qui voit)."""
    fiches = _fiches_du_scenario(commun)
    if continuite is None:
        # Le relecteur voit l'image de départ de chaque coupe qui en a une (03/10) : elle fait foi
        # sur le texte pour le début du plan. Un plan déjà filmé garde sa vraie dernière image.
        repris = set(deja_filmes or ()) | set(fins_vues or {})
        departs = {}
        for k, p in enumerate(plans, 1):
            if p.get("enchainement") == "coupe" and p.get("image_depart") and k not in repris:
                try:
                    departs[k] = video_h3.depart_lire(p["image_depart"])
                except ValueError:
                    pass
        continuite = await _continuite(plans, _histoire(plans), deja_filmes, fins_vues, departs)
    texte = regles.regles_texte(plans, continuite, fiches, commun.get("langues") or {},
                                commun.get("langue") or video_h3.LANGUE_PAROLES,
                                [_voix_envoyees(p, fiches, commun.get("langues") or {},
                                                commun.get("langue") or video_h3.LANGUE_PAROLES)
                                 for p in plans])
    rapport = []
    for k, (plan, r) in enumerate(zip(plans, texte), 1):
        if plan.get("enchainement") == "coupe" and plan.get("image_depart"):
            try:
                r.update(await _regles_depart(plan, fiches))
            except ValueError as exc:
                r.update({n: regles.resultat(None, str(exc)) for n in regles.NUMEROS["depart"]})
        else:
            r.update(regles.sans_depart(plan))
        rapport.append({"plan": k, "regles": regles.en_liste(r)})
    return rapport


@app.post("/video-h3/scenario/verifier")
async def video_h3_scenario_verifier(request: Request, authorization: Optional[str] = Header(default=None)):
    """Les règles 0 à 8 sur les plans, avant tout tournage ; rien n'est loué."""
    _h3_ou_404()
    auth(authorization)
    corps = await request.json()
    corps = corps if isinstance(corps, dict) else {}
    try:
        plans = video_h3.verifier_plans(corps.get("plans"))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    rapport = await _verifier_scenario(plans, {k: corps.get(k) for k in REGLAGES_SCENARIO})
    return {"rapport": rapport, "non_suivies": regles.non_suivies(rapport, regles.AVANT_TOURNAGE)}


def _refus_sans_carte(bloques: list) -> JSONResponse:
    """Point 5 (dsh3-14, 09/10, Q2) : 409 lisible ; `detail` reste une phrase (la page la montre telle quelle),
    `blocked_reasons` la liste [{plan, element, raison}] (le film automatique la garde dans son journal). Une image
    de carte impossible vient du service d'images du Studio (le routeur) : la phrase le dit, et dit la reprise."""
    service = any(str(b.get("raison", "")).startswith("image de la carte impossible") for b in bloques)
    return JSONResponse(status_code=409, content={
        "detail": "Objets sans carte, que H3 inventerait : " + " ; ".join(
            "plan %d, « %s » (%s)" % (b["plan"], b["element"], b["raison"]) for b in bloques)
        + ". Donnez-leur une fiche, ou ne les nommez pas avant qu'ils soient à l'image."
        + (" Le service d'images du Studio (le routeur) n'a pas fait la carte : relancez quand il répond ; un film"
           " automatique reprend à l'étape « maitre »." if service else ""),
        "blocked_reasons": bloques})


def _proteges_du_corps(corps: dict, plans: list) -> dict:
    """J1 d (dsh3-14, 11/10) : les lieux du film (`lieux`, optionnel, film_auto) et les noms des éléments des plans,
    où un nom de fiche n'est pas étiqueté (video_h3.noms_en_etiquettes). Sans `lieux` (la page) : les éléments seuls."""
    lieux = corps.get("lieux")
    if lieux is not None and (not isinstance(lieux, list) or not all(isinstance(x, str) for x in lieux)):
        raise ValueError("Lieux illisibles : une étiquette de lieu par plan.")
    return {"lieux": lieux or [], "noms_du_film": [n for p in plans for n in video_h3.noms_des_elements(p)]}


async def _avec_objets_clefs(plans: list, corps: dict) -> dict:
    """Ajoute aux fiches du scénario celles de ses objets clefs (`video_h3.objets_clefs`),
    tant qu'elles tiennent avec l'image de départ dans les neuf images de H3 : sans
    place, les photos des personnes passeraient au seul visage (`photos_avec_depart`).
    L'image d'une fiche neuve est faite par l'image du Studio (gratuite) ; une image
    impossible laisse l'objet sans fiche, comme avant. Rend la note du scénario."""
    ids = [f for f in (corps.get("fiches") or ([corps["fiche"]] if corps.get("fiche") else [])) if f]
    fiches = [video_h3.fiche_lire(f) for f in ids]
    place = video_h3.MODES["references"]["images_max"] - 1 - sum(video_h3._nombre_images_h3(f) for f in fiches)
    note = {"ajoutes": [], "sans_fiche": []}
    du_chat = []
    if place > 0:
        try:
            du_chat = video_h3.lire_objets(await _chat_du_studio(video_h3.consigne_objets(plans),
                                                                 "la liste des objets clefs"), plans)
        except HTTPException as exc:   # sans chat : les objets des tableaux seuls
            note["chat"] = str(exc.detail)
    # Point 5 (dsh3-14, 09/10) : un objet nommé sans fiche et pas à l'image au début de son plan a sa carte avant
    # le clip ; sans place ou sans image, le plan est bloqué (note["bloques"], _refus_sans_carte).
    requis = controle_h3.objets_requis(plans, [f["nom"] for f in fiches])
    collisions = []
    for nom in video_h3.objets_clefs(plans, [f["nom"] for f in fiches], place, du_chat,
                                     requis=[n for _k, n in requis]):
        try:
            fiche = video_h3.fiche_objet_clef(nom, collisions)
            if not fiche.get("images"):
                image = await _image_du_studio(video_h3.fiche_demande_image(fiche, video_h3.ANGLE_DEPART))
                fiche = video_h3.fiche_poser_image(fiche["id"], video_h3.ANGLE_DEPART, image)
        except (HTTPException, ValueError) as exc:
            note["sans_fiche"].append({"nom": nom, "erreur": str(getattr(exc, "detail", exc))})
            continue
        ids.append(fiche["id"])
        note["ajoutes"].append({"nom": nom, "fiche": fiche["id"]})
    if note["ajoutes"]:
        corps["fiches"] = ids
    if collisions:   # J2 : deux fiches d'objet pour un même nom ; la plus ancienne sert, aucune n'est retirée
        note["collisions"] = collisions
    faites = {video_h3.cle_objet(a["nom"]) for a in note["ajoutes"]}
    erreurs = {video_h3.cle_objet(s["nom"]): s["erreur"] for s in note["sans_fiche"]}
    bloques = [{"plan": k, "element": nom, "raison": "image de la carte impossible : " + erreurs[video_h3.cle_objet(nom)]
                if video_h3.cle_objet(nom) in erreurs else "pas de place pour sa carte parmi les %d images de H3"
                % video_h3.MODES["references"]["images_max"]}
               for k, nom in requis if video_h3.cle_objet(nom) not in faites]
    if bloques:
        note["bloques"] = bloques
    # La liste vérifiée, que /maitre range dans le maître et sur laquelle /deplier juge (revue dsh3-14, 09/10).
    par_cle = {video_h3.cle_objet(a["nom"]): a["fiche"] for a in note["ajoutes"]}
    verifies = [{"plan": k, "element": nom, "fiche_id": par_cle[video_h3.cle_objet(nom)]}
                for k, nom in requis if video_h3.cle_objet(nom) in par_cle]
    if verifies:
        note["requis"] = verifies
    return note


def _departs_refaits(plans: list) -> set:
    """Les numéros (1…) des coupes dont l'image de départ sera refaite au tournage,
    depuis la dernière image du plan d'avant (`_depart_de_coupe`) : toute coupe après
    le premier plan. 02/10, « Leila et un martien » : rejeu refusé pour la règle 6 sur
    l'image du découpage du plan 5, qui allait être remplacée ; « tourner quand même »
    a alors rendu non bloquants les vrais contrôles des plans 2 et 3. Ses règles
    d'image (6 à 8) se jugent sur l'image neuve, au tournage."""
    return {i + 1 for i, p in enumerate(plans) if i and p.get("enchainement") == "coupe"}


async def _garde_des_regles(plans: list, commun: dict, forcer: bool, tournes=None, rapport=None,
                            refus=None, fins_vues=None) -> list:
    """Refuse le tournage (409) si une règle d'avant tournage n'est pas suivie, sauf
    « tourner quand même » ; la règle de la voix n'a jamais de passe-droit.
    `tournes` : les numéros des plans vraiment tournés (un rejeu reprend les autres) ;
    `fins_vues` : la vraie dernière image de plans repris, montrée au relecteur.
    `rapport` : déjà fait (la correction d'avant tournage vient de le refaire) ;
    `refus` : ajouté tel quel au refus (les plans corrigés, pour la page)."""
    if rapport is None:
        rapport = await _verifier_scenario(plans, commun, deja_filmes=None if tournes is None else
                                           set(range(1, len(plans) + 1)) - set(tournes), fins_vues=fins_vues)
    refaites = _departs_refaits(plans)
    fautes = [f for f in regles.non_suivies(rapport, regles.AVANT_TOURNAGE) if (tournes is None or f[0] in tournes)
              and not (f[0] in refaites and f[1] in regles.NUMEROS["depart"])]
    bloquent = [f for f in fautes if f[1] in REGLES_SANS_PASSE_DROIT] if forcer else fautes
    if bloquent:
        raise HTTPException(409, dict({"message": "Règles non suivies : "
                                       + " ; ".join("plan %d, règle %d : %s" % f for f in bloquent),
                                       "regles": rapport, "passe_droit": not any(
                                           f[1] in REGLES_SANS_PASSE_DROIT for f in bloquent)}, **(refus or {})))
    return rapport


async def _corriger_avant_tournage(plans: list, commun: dict, rapport: list) -> tuple:
    """Les règles de TEXTE non suivies au moment de tourner, passées une fois au
    correcteur du découpage. « Leila et un martien », 01/10 : sept remarques (télescope
    et soucoupe qui disparaissent, réaction non écrite) après deux relectures ; la page
    ne disait que « corrigez les plans, ou tournez quand même », et il a fallu trois
    corrections à la main. La correction n'est gardée que si elle laisse MOINS de
    règles non suivies ; répliques, caméras, durées et images de départ intouchées
    (`lire_correction`). Rend (plans, rapport, note)."""
    fautes = [f for f in regles.non_suivies(rapport, regles.NUMEROS["texte"])
              if f[1] not in REGLES_SANS_PASSE_DROIT]
    if not fautes:
        return plans, rapport, None
    note = {"trouvees": len(fautes), "corrige": False}
    retours = ("Review of the text BEFORE shooting (nothing is filmed yet): "
               + " ; ".join("shot %d, rule %d: %s" % f for f in fautes))
    consigne = video_h3.consigne_correction(plans, retours, _histoire(plans),
                                            _noms_des_fiches(commun.get("fiches") or [commun.get("fiche")]))
    try:
        corriges = video_h3.verifier_plans(video_h3.lire_correction(await _chat_du_studio(
            consigne, "la correction avant le tournage", modele=MODELE_CORRECTION), plans))
    except HTTPException as exc:
        return plans, rapport, dict(note, erreur=str(exc.detail))
    except ValueError as exc:
        return plans, rapport, dict(note, erreur=str(exc))
    apres = await _verifier_scenario(corriges, commun)
    avant_n = len(regles.non_suivies(rapport, regles.AVANT_TOURNAGE))
    apres_n = len(regles.non_suivies(apres, regles.AVANT_TOURNAGE))
    if apres_n >= avant_n:
        return plans, rapport, dict(note, erreur="La correction n'a pas fait mieux (%d règle(s) non suivie(s) "
                                                 "au lieu de %d) : le texte d'origine est gardé." % (apres_n, avant_n))
    return corriges, apres, dict(note, corrige=True, restent=apres_n)


async def _scenario_tenues(commun: dict, plans: list, a_tourner: list) -> list:
    """Une tenue que les plans donnent à un personnage, autre que celle de sa fiche :
    une photo en pied dans cette tenue (image du Studio, gratuite) rejoint ses photos
    dans tous les plans tournés avec sa fiche. Décision du propriétaire, 29/09 : « si
    on change les vêtements on le fait pour tous les plans et on rajoute une photo de
    référence pour la consistance ». Rien de lisible : les plans partent tels quels."""
    ids = commun["fiches"] or ([commun["fiche"]] if commun["fiche"] else [])
    # Un objet (29/09) n'a pas de tenue.
    ids = [f for f in ids if not video_h3.fiche_est_objet(video_h3.fiche_lire(f))]
    faites = []
    releve = await _tenues_des_plans(ids, plans)
    # La tenue n'est plus ÉCRITE dans l'invite (29/09 : celle du plan, sinon celle de la fiche lue
    # sur sa photo). Propriétaire, 03/10 : « les attributs sont toujours avec des images, jamais
    # en texte » ; les photos de la fiche, et celle d'une tenue changée, la portent seules.
    for fid, par_plan in releve.items():
        nom = video_h3.fiche_lire(fid)["nom"]
        for tenue in dict.fromkeys(t for t in par_plan if t):
            b64, reprise = await _photo_de_tenue(fid, tenue)
            numeros = [k + 1 for k, t in enumerate(par_plan) if t == tenue]
            # Au rejeu, les plans repris sont retirés de `a_tourner` : chacun garde son numéro.
            for p in a_tourner:
                if p["numero"] in numeros and p["payload"].get("mode") == "references":
                    p["payload"].setdefault("tenues", {})[fid] = b64
                    video_h3.preparer(p["payload"])   # neuf images au plus, contrôlé avant le premier sou
            faites.append({"fiche": fid, "nom": nom, "tenue": tenue, "plans": numeros, "reprise": reprise})
    return faites


async def _tenues_des_plans(ids: list, plans: list) -> dict:
    """{fiche: [tenue de chaque plan, ou None]} pour les fiches dont les plans nomment
    la tenue ; rien de lisible, {} (les plans partent avec les photos de la fiche)."""
    fiches = [video_h3.fiche_lire(f) for f in ids]
    fiches = [f for f in fiches if f.get("images")]
    if not fiches:
        return {}
    noms = [f["nom"] for f in fiches]
    try:
        releve = video_h3.lire_tenues(await _chat_du_studio(
            video_h3.consigne_tenues(plans, noms), "le relevé des tenues"), noms, len(plans))
    except HTTPException:
        return {}
    return {f["id"]: video_h3.tenues_par_plan(releve[f["nom"]], len(plans)) for f in fiches if f["nom"] in releve}


async def _tenue_de_base(fid: str):
    """La tenue de la fiche, lue une fois sur sa photo en pied par le modèle qui voit,
    puis gardée sur la fiche (relue si la photo change) ; None si rien de lisible."""
    try:
        deja = video_h3.fiche_tenue_de_base(fid)
        photo = video_h3.fiche_photo_de_tenue(fid)
    except ValueError:
        return None
    if deja or not photo:
        return deja
    try:
        tenue = video_h3.lire_tenue_photo(await _chat_du_studio(
            video_h3.consigne_tenue_photo(), "la lecture de la tenue", images=[photo[1]],
            modele=video_h3.MODELE_JUGE))
    except HTTPException:
        return None
    if tenue:
        video_h3.fiche_noter_tenue_de_base(fid, photo[0], tenue)
    return tenue or None


# --- Les images de fiche par un moteur choisi (20/10, lot A–F, « La princesse du château blanc ») ---
# Avant : toutes passaient par le routeur (Gemini) seul, sans juge. Le moteur se choisit (`ou`), un seul par fiche
# (celui du portrait de face, lot C), et un juge commun aux deux moteurs relit chaque image (lot D).
FICHE_ESSAIS = 2   # dessins d'une image de fiche au plus, le juge entre chacun (comme PLAQUE_ESSAIS)
# Lot 3 (20/10) : une vue de 3/4 par la LoRA des angles tourne selon la graine (banc des angles : 1 graine sur 2) ;
# 3 essais, une graine neuve à chacun.
FICHE_ESSAIS_TROIS_QUARTS = 3

# Le juge des images de fiche voit par Groq (lot 3, 20/10 : l'image et le chat Gemini rendent 402, « prepayment
# credits are depleted »). Un seul modèle vision chez Groq le 20/10 ; 7 000 jetons d'entrée par minute, ~4 300 par
# jugement (deux images) : un appel toutes les 65 s au plus. Un 429 arrête net, sans nouvel essai.
GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
JUGE_CADENCE_S = 65.0
_JUGE_PROCHAIN = [0.0]   # l'heure (monotone) avant laquelle aucun appel du juge ne part


def _modele_juge_vision() -> str:
    return os.getenv("GROQ_VISION_MODEL", "").strip() or "qwen/qwen3.8-27b"


async def _juge_vision(consigne: str, images: list, quoi: str) -> str:
    """La réponse du juge vision (Groq, GROQ_VISION_MODEL, clé GROQ_API_KEY lue dans l'environnement) ; HTTPException
    sinon : 503 sans clé, 429 sur un quota (arrêt net), 502 pour le reste. Deux appels sont espacés de
    JUGE_CADENCE_S au moins."""
    cle = os.getenv("GROQ_API_KEY", "").strip()
    if not cle:
        raise HTTPException(503, "Le juge des images (Groq) n'a pas de clé : GROQ_API_KEY manque à ce service, %s "
                                 "est impossible." % quoi)
    maintenant = time.monotonic()
    depart = max(maintenant, _JUGE_PROCHAIN[0])
    _JUGE_PROCHAIN[0] = depart + JUGE_CADENCE_S   # réservé avant d'attendre : deux juges ne partent jamais ensemble
    if depart > maintenant:
        await asyncio.sleep(depart - maintenant)
    contenu = [{"type": "text", "text": consigne}] + [{"type": "image_url", "image_url": {"url": u}} for u in images]
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(CHAT_DU_STUDIO_S, connect=15.0)) as client:
            r = await client.post(GROQ_CHAT_URL, headers={"Authorization": "Bearer " + cle},
                                  json={"model": _modele_juge_vision(),
                                        "stream": False, "temperature": 1.0, "reasoning_format": "hidden",
                                        "messages": [{"role": "user", "content": contenu}]})
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Le juge (Groq) ne répond pas (%s)." % type(exc).__name__) from exc
    if r.status_code == 429:
        raise HTTPException(429, "Groq a refusé le juge pour quota (HTTP 429) : arrêt, sans nouvel essai.")
    if r.status_code >= 400:
        raise HTTPException(502, "Le juge (Groq) a refusé %s (HTTP %d)." % (quoi, r.status_code))
    try:
        return ((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    except ValueError as exc:
        raise HTTPException(502, "Le juge (Groq) a rendu une réponse illisible.") from exc


JUGE_ILLISIBLE_MAX = 2000   # lot 18 : le texte brut d'une réponse illisible du juge, gardé au journal, coupé ici


async def _juge_relu(demander, *args, lire=video_h3.lire_raccord, illisibles: Optional[list] = None, **kwargs):
    """Lot 18 (22/10, plan 2, essai 3 : le juge du départ a répondu, HTTP 200, une réponse illisible pour le raccord,
    et le départ est parti en 409 « juge muet ») : `lire(await demander(*args, **kwargs))`, une réponse illisible
    (ValueError de `lire`) redemandée UNE fois, même image et même consigne ; le texte brut de chacune, coupé à
    JUGE_ILLISIBLE_MAX, va dans `illisibles`. Une HTTPException (429 compris) remonte sans nouvel essai, comme la
    ValueError du second illisible."""
    for essai in (1, 2):
        reponse = await demander(*args, **kwargs)
        try:
            return lire(reponse)
        except ValueError:
            if illisibles is not None:
                illisibles.append(str(reponse or "")[:JUGE_ILLISIBLE_MAX])
            if essai == 2:
                raise


def _ou_fiche(corps) -> str:
    """Le moteur d'une image de fiche, exigé : « routeur » (Gemini) ou « maison » (Qwen sur la carte d'ici, 0 $) ;
    jamais Modal ici."""
    ou = str((corps if isinstance(corps, dict) else {}).get("ou") or "").strip()
    if ou not in video_h3.MOTEURS_FICHE:
        raise HTTPException(400, "Dites quel moteur dessine l'image de fiche (« ou » : routeur ou maison) : rien "
                                 "n'est choisi par défaut, et Modal n'est pas proposé ici.")
    return ou


def _moteur_de_la_fiche(fiche: dict, ou: str) -> None:
    """Lot C : 409 si le portrait de face de la fiche vient d'un autre moteur ; le message le nomme."""
    deja = fiche.get("moteur")
    if deja and deja != ou:
        raise HTTPException(409, "Le portrait de face de « %s » est dessiné par %s : toutes ses images passent par ce "
                                 "moteur (retirez le portrait pour en changer)."
                            % (fiche["nom"], video_h3.MOTEURS_FICHE.get(deja, deja)))


async def _dessin_de_fiche(demande: dict, ou: str, graine: int = None, reprise: dict = None) -> str:
    """Un dessin (data-URI) par le moteur `ou`, sans repli de l'un sur l'autre. Un 429 de Google : HTTPException 429,
    à ne jamais redemander (remarque 3 : arrêt net). Un 402 (20/10 : l'image Gemini n'est pas gratuite sur ce
    projet) arrête net de même, en 402. `reprise` (maison, lot 3) : {base, texte, buste} — la photo de tenue reprise
    par Qwen avec la LoRA des angles au lieu de la demande ; `graine` : celle de Qwen (le routeur n'en a pas)."""
    if ou == "maison":
        _QWEN_OU.set("maison")
        if reprise:
            png = await _qwen_image(reprise["base"], [], reprise["texte"], toile_seule=True, graine=graine,
                                    lora=retouche_qwen.LORA_ANGLES, buste=reprise["buste"])
            return "data:image/png;base64," + base64.b64encode(png).decode()
        try:
            base, refs, texte = retouche_qwen.depuis_demande_image(demande, taille=demande.get("size"))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        png = await _qwen_image(base, refs, texte, toile_seule=not refs, graine=graine)
        return "data:image/png;base64," + base64.b64encode(png).decode()
    try:
        return await _image_du_studio(demande)
    except HTTPException as exc:
        # le routeur rend le 429 (et le 402) de Google en 502 « … (HTTP 429). »
        if exc.status_code == 429 or "(HTTP 429)" in str(exc.detail):
            raise HTTPException(429, "Google a refusé l'image pour quota (HTTP 429) : arrêt, sans repli ni nouvel "
                                     "essai.") from exc
        if exc.status_code == 402 or "(HTTP 402)" in str(exc.detail):
            raise HTTPException(402, "Google a refusé l'image : image Gemini non gratuite sur ce projet (HTTP 402) : "
                                     "arrêt, sans repli ni nouvel essai.") from exc
        raise


async def _image_de_fiche(demande: dict, ou: str, genre: str, attendu: dict, portrait: str = None, fid: str = None,
                          vue: str = None, reprise: dict = None) -> tuple:
    """(data-URI, contrôle) : une image de fiche dessinée par `ou` puis jugée (video_h3.consigne_juge_fiche, le même
    juge pour les deux moteurs, par Groq ; `portrait` : le portrait de face, joint au juge en 2e image). `vue` : le
    cadre attendu (video_h3.CADRES_JUGE_FICHE) ; une vue de 3/4 a FICHE_ESSAIS_TROIS_QUARTS essais, les autres
    FICHE_ESSAIS, une graine neuve à chacun. Chaque verdict va au journal de la fiche `fid`. Refusée à chaque
    essai : 422, fautes dites par essai ; juge muet ou en erreur (lot 3) : arrêt, son statut gardé, rien n'est posé.
    Une pose ou un décor n'a pas de juge. `reprise` : _dessin_de_fiche."""
    controle = {"moteur": video_h3.MOTEURS_FICHE[ou], "fautes": []}
    attendu = dict(attendu, vue=vue)
    essais = FICHE_ESSAIS_TROIS_QUARTS if video_h3.CADRES_JUGE_FICHE.get(vue or "", (None, None))[1] is True \
        else FICHE_ESSAIS
    graines = []
    while len(graines) < essais:   # distinctes : une vue de 3/4 tourne ou non selon la graine
        g = int.from_bytes(os.urandom(4), "big") >> 1
        if g not in graines:
            graines.append(g)
    quoi = "le contrôle de l'image de fiche (%s)" % (vue or "fiche")
    refus = []
    for n, graine in enumerate(graines, 1):
        image = await _dessin_de_fiche(demande, ou, graine, reprise)
        graine = graine if ou == "maison" else None
        if genre not in ("personne", "objet"):
            return image, dict(controle, sans_juge=True)
        ligne = {"vue": vue or "fiche", "essai": n, "graine": graine, "moteur": ou}
        try:
            fautes, reponses = video_h3.lire_juge_fiche(await _juge_vision(
                video_h3.consigne_juge_fiche(genre, attendu), [image] + ([portrait] if portrait else []), quoi),
                genre, attendu)
        except (HTTPException, ValueError) as exc:
            detail = getattr(exc, "detail", None) or str(exc)
            log.warning("contrôle de l'image de fiche muet : %s", detail)
            if fid:   # lot 7 : le dessin non jugé gardé pour le propriétaire (la jument perdue sur un 429), jamais posé
                ligne["refusee"] = video_h3.fiche_garder_refusee(fid, vue or "fiche", n, graine, image, non_juge=True)
                video_h3.fiche_noter_verdict(fid, dict(ligne, muet=detail, ok=False))
            raise HTTPException(getattr(exc, "status_code", 502),
                                "Juge muet à l'essai %d (%s) : rien n'est posé." % (n, detail)) from exc
        if fid:
            if fautes:   # lot 4 : la refusée gardée pour le propriétaire, jamais posée
                ligne["refusee"] = video_h3.fiche_garder_refusee(fid, vue or "fiche", n, graine, image)
            video_h3.fiche_noter_verdict(fid, dict(ligne, reponses=reponses, fautes=fautes, ok=not fautes))
        controle["fautes"].append(fautes)
        if not fautes:
            return image, controle
        refus.append("essai %d%s : %s" % (n, " (graine %d)" % graine if graine is not None else "",
                                          " ; ".join(fautes)))
    raise HTTPException(422, "Image refusée %d fois par le juge (%s) : %s" % (
        essais, controle["moteur"], " | ".join(refus)))


async def _photo_de_tenue(fid: str, tenue: str, ou: str = None, faites: list = None) -> tuple:
    """(photo en base64, reprise ?) : la variante gardée sur la fiche, sinon faite
    (image du Studio, gratuite) puis gardée pour les films suivants. `ou` (lot B, /tenue) : le moteur choisi et le
    juge ; chaque image faite s'ajoute à `faites` (nom, contrôle). Sans `ou` (tournage, tour 360°) : comme avant."""
    b64 = video_h3.fiche_tenue_image(fid, tenue)
    if b64:
        return b64, True
    if ou is None:
        demande, _ = video_h3.demande_image(video_h3.texte_photo_tenue(tenue), [], [fid])
        image = await _image_du_studio(demande)
    else:
        # Pas demande_image : elle présente la fiche par son nom (« Hermione is the person in attached image 1 »),
        # contre la règle h3-syntaxe (un personnage ne se nomme pas dans la demande d'image). Le portrait seul,
        # en pied cadrée en hauteur comme les vues.
        portrait = video_h3.fiche_image_data_url(fid, video_h3.ANGLE_DEPART)
        demande = {"prompt": video_h3.texte_photo_tenue(tenue), "n": 1,
                   "size": video_h3.taille_vue_tenue("pied_face"), "image_reference": [portrait]}
        image, controle = await _image_de_fiche(
            demande, ou, "personne", {"description": video_h3.fiche_lire(fid)["description"], "tenue": tenue,
                                      "portrait": True},
            portrait, fid, "photo")
        faites.append(("photo", controle))
    video_h3.fiche_poser_tenue(fid, tenue, image)
    return image.split(",", 1)[1], False


async def _vues_de_tenue(fid: str, tenue: str, photo: str, ou: str = None, faites: list = None) -> dict:
    """{vue: base64} : les vues de la personne dans cette tenue (video_h3.VUES_TENUE : gros plans du visage coiffe
    comprise, photos en pied cadrées en hauteur), chacune gardée sur la fiche, sinon faite par l'image du Studio
    depuis le portrait de face et la photo en pied de la tenue (`photo`), puis gardée (07/10). `ou`, `faites` :
    comme _photo_de_tenue. Lot 3 (20/10) : en maison, une vue de 3/4 est la photo de la tenue reprise par Qwen avec
    la LoRA des angles (une demande de 3/4 à Qwen rendait une vue de face) ; le visage part du buste recadré."""
    visage = video_h3.fiche_images(fid, visage_seul=True)[:1]
    vues = {}
    for vue in video_h3.VUES_TENUE:
        b64 = video_h3.fiche_tenue_vue(fid, tenue, vue)
        if not b64:
            # le portrait d'abord (le visage à reprendre), puis la photo en pied de la tenue
            demande = {"prompt": video_h3.texte_vue_tenue(tenue, vue), "n": 1,
                       "size": video_h3.taille_vue_tenue(vue),
                       "image_reference": [video_h3._data_url(b) for b in visage + [photo]]}
            if ou is None:
                image = await _image_du_studio(demande)
            else:
                gros_plan = video_h3.VUES_TENUE[vue][0]
                reprise = None
                if ou == "maison" and video_h3.CADRES_JUGE_FICHE[vue][1] is True:
                    reprise = {"base": base64.b64decode(photo), "buste": gros_plan,
                               "texte": retouche_qwen.INVITE_TROIS_QUARTS + (" close-up" if gros_plan else "")}
                image, controle = await _image_de_fiche(
                    demande, ou, "personne", {"description": video_h3.fiche_lire(fid)["description"], "tenue": tenue,
                                              "portrait": bool(visage)},
                    demande["image_reference"][0] if visage else None, fid, vue, reprise)
                faites.append((vue, controle))
            video_h3.fiche_poser_tenue_vue(fid, tenue, vue, image)
            b64 = image.split(",", 1)[1]
        vues[vue] = b64
    return vues


async def _scenario_traduire(a_tourner: list, musique):
    for p in a_tourner:
        if "reprise" in p:
            continue
        p["traduit"] = video_h3.a_traduire(p["payload"])
        if p["traduit"]:
            try:
                noms = _noms_des_fiches(p["payload"].get("fiches") or [p["payload"].get("fiche")])
                p["payload"] = video_h3.lire_traduction(
                    await _chat_du_studio(video_h3.consigne_traduction(p["payload"], noms)), p["payload"], noms)
            except ValueError as exc:
                raise HTTPException(502, str(exc)) from exc
        if musique:
            p["payload"]["musique"] = ""   # la traduction n'en rajoute pas : N/A pour H3


def _scenario_lancer(plans: list, commun: dict, musique, a_tourner: list, **autres) -> dict:
    sid = uuid.uuid4().hex
    sc = video_h3.scenario_ecrire(dict({
        "id": sid, "cree_le": time.time(), "etat": "en cours", "erreur": "",
        "plans": plans, "plans_initiaux": plans, "travaux": [], "fins_images": [], "film": None,
        "arret_demande": False,
        "fiche": commun["fiche"] or (commun["fiches"] or [None])[0], "fiches": commun["fiches"] or [],
        "reglages": commun, "musique": musique,
    }, **autres))
    _SCENARIOS_VIVANTS.add(sid)
    threading.Thread(target=run_scenario_h3, args=(sid, a_tourner), daemon=True).start()
    return sc


async def _depart_redemande(corps: dict) -> dict:
    """`_creer_depart`, redemandé sur panne passagère (COUPE_ESSAIS) ; « aucune image » (refus
    probable de Google) : le dernier essai part de la description redite par le chat. L'échec
    final nomme le plan (03/10, « Le jardin de verre » : le refus ne disait pas lequel)."""
    corps = dict(corps)
    for essai in range(COUPE_ESSAIS):
        try:
            return await _creer_depart(dict(corps))
        except HTTPException as exc:
            if exc.status_code not in (429, 500, 502, 503, 504) or essai == COUPE_ESSAIS - 1:
                if corps.get("plan"):
                    raise HTTPException(exc.status_code, "Image de départ du plan %s : %s"
                                        % (corps["plan"], exc.detail)) from exc
                raise
            if essai == COUPE_ESSAIS - 2 and "aucune image" in str(exc.detail) and corps.get("texte"):
                try:
                    corps["texte"] = video_h3.reformuler_depart(corps["texte"], await _chat_du_studio(
                        video_h3.CONSIGNE_REFORMULER_DEPART % corps["texte"], "la description redite"),
                        _noms_des_fiches(corps.get("fiches") if isinstance(corps.get("fiches"), list) else []))
                except HTTPException:
                    pass   # le chat muet : la même description, redemandée
            await asyncio.sleep(COUPE_PAUSE_S)


DEPART_CONTROLES = 3   # dessins d'une image de départ au plus, le juge entre chacun


async def _depart_controle(plan: dict, corps: dict, dessins: Optional[list] = None) -> dict:
    """L'image de départ, comparée au texte du plan par le juge qui voit (consigne_depart_conforme) ;
    ses fautes repartent au dessin suivant (`a_eviter`), et la moins fautive est gardée. Propriétaire,
    04/10 : « autant le faire bosser lui s'il sait mieux le faire » — le relecteur de la continuité
    avait vu la rue de ville à la place du jardin, mais seulement après coup. Un juge muet : l'image reste.
    `dessins` (G2, dsh3-14, 10/10) reçoit chaque dessin : {plan, n, image, fautes, garde} ; fautes None = juge
    muet (c2cff : 3 dessins chez comfy, aucun dit au journal du film)."""
    meilleur = None
    for n in range(1, DEPART_CONTROLES + 1):
        d = await _depart_redemande(dict(corps))
        note = {"plan": corps.get("plan"), "n": n, "image": d.get("id"), "fautes": None, "garde": False,
                "juge": _juge_de_plaque()}
        if dessins is not None:
            dessins.append(note)
        illisibles = []   # lot 18 : une réponse illisible est redemandée une fois, et son texte gardé
        try:
            # Lot 19 (23/10) : jugé par Groq, comme la plaque (lot 14) ; par le routeur, Gemini en 402, des modèles
            # gratuits tirés au hasard rendaient du vide (plan 2, essais 3 et 4 : 409 « juge muet »)
            fautes = await _juge_relu(
                _juge_vision,
                # lot 24 : un objet déjà en vue y est dit en anglais, comme dans l'invite H3
                video_h3.consigne_depart_conforme(video_h3.objets_en_vue_en_anglais(
                    plan.get("image_paroles") or "", video_h3.fiches_d_objets_en_vue(plan, corps.get("fiches") or [])),
                    plan.get("dedans") or ""),
                [_data_url(video_h3.depart_lire(d["id"]))], "le contrôle de l'image de départ",
                illisibles=illisibles)
        except (HTTPException, ValueError) as exc:
            log.warning("contrôle de l'image de départ muet : %s", getattr(exc, "detail", exc))
            note["garde"] = True
            if illisibles:
                note["illisibles"] = illisibles
            return d
        if illisibles:
            note["illisibles"] = illisibles
        note["fautes"] = list(fautes)
        if not fautes:
            note["garde"] = True
            return d
        # J5 (dsh3-14, 11/10) : les fautes graves d'abord (video_h3.faute_de_depart_grave), puis leur nombre ; le
        # premier à égalité
        note["graves"] = sum(video_h3.faute_de_depart_grave(f, plan) for f in fautes)
        if meilleur is None or (note["graves"], len(fautes)) < (meilleur[2]["graves"], len(meilleur[0])):
            meilleur = (fautes, d, note)
        corps["a_eviter"] = (list(plan.get("a_eviter_depart") or []) + fautes)[:video_h3.A_EVITER_MAX]
    meilleur[2]["garde"] = True
    if meilleur[2]["graves"]:   # chaque dessin a une faute grave : dit au journal du film (« depart_grave »)
        meilleur[2]["depart_grave"] = True
    return meilleur[1]


async def _departs_des_coupes(plans: list, commun: dict, dessins: Optional[list] = None) -> bool:
    """01/10, propriétaire : « le premier clip doit démarrer à partir d'une image », puis
    « une coupure démarre par une image créée par un text to image ». Elle ne se faisait
    qu'au bouton de la page ; « Leila et un martien », lancé trois fois par la route, est
    parti des seules fiches. Le Studio crée l'image de chaque « coupe » qui n'en a pas,
    comme la page (l'image de la coupe d'avant jointe : même lieu, même lumière) ; True
    s'il en a posé une. Une image en échec : l'HTTPException remonte, rien ne part."""
    ids = [f for f in (commun.get("fiches") or [commun.get("fiche")]) if f]
    if not ids:
        return False
    textes, pose, decor = [p["image_paroles"] for p in plans], False, None
    for k, p in enumerate(plans):
        if p["enchainement"] != "coupe":
            continue
        if not p.get("image_depart"):
            # Avec la fiche du décor (02/10), elle donne le lieu, et chaque coupe change de cadrage ;
            # l'image de la coupe d'avant tient les meubles en place (03/10, « le fauteuil se balade »).
            lieu = commun.get("decor")
            d = await _depart_controle(p, {"texte": video_h3.texte_depart(p), "fiches": ids,
                                           "decor": None if lieu else decor, "meubles": decor if lieu else None,
                                           "lieu": lieu, "coupe": bool(lieu and k),
                                           "elements": p.get("elements") or [], "plans": textes, "plan": k + 1,
                                           "a_eviter": p.get("a_eviter_depart") or []}, dessins)
            p.update(image_depart=d["id"], description_depart=d["texte"])
            pose = True
        decor = p["image_depart"]
    return pose


@app.post("/video-h3/scenario/tourner")
async def video_h3_scenario_tourner(request: Request, authorization: Optional[str] = Header(default=None)):
    """Tous les plans sont contrôlés et traduits AVANT le premier sou ; puis un
    fil les tourne dans l'ordre. Un plan en échec arrête le scénario."""
    _h3_ou_404()
    auth(authorization)
    _garde_licence_h3()
    corps = await request.json()
    try:
        plans = video_h3.verifier_plans(corps.get("plans"))
        objets = await _avec_objets_clefs(plans, corps)
        commun, musique, a_tourner = _scenario_prepare(corps, plans)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    ou = _ou_h3(corps)
    _h3_peut(ou)
    # Sans fiche de décor, le Studio en fait une d'après le texte (03/10), avant la première
    # image : chaque coupe en garde le lieu. `decor_auto: false` la coupe.
    decor_auto = None
    if (not commun.get("decor") and corps.get("decor_auto") is not False
            and os.getenv("STUDIO_DECOR_AUTO", "true").strip().lower() != "false"):
        decor_auto = await _decor_du_texte(plans)
        if decor_auto["fiche"]:
            corps["decor"] = decor_auto["fiche"]
            try:
                commun, musique, a_tourner = _scenario_prepare(corps, plans)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
    if await _departs_des_coupes(plans, commun):
        try:
            commun, musique, a_tourner = _scenario_prepare(corps, plans)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    # Les règles 0 à 8 AVANT le premier sou (30/09) : l'audit a montré des remarques
    # bloquantes vues, puis tournées quand même.
    forcer = corps.get("forcer") is True
    rapport, refus = None, {}
    if decor_auto and decor_auto["fiche"]:   # un refus la rend : relancée avec `decor`, elle n'est pas refaite
        refus["decor"] = decor_auto["fiche"]
    if not forcer:
        # Une correction gratuite AVANT de refuser (01/10) ; « tourner quand même » n'en fait pas.
        rapport = await _verifier_scenario(plans, commun)
        plans, rapport, correction = await _corriger_avant_tournage(plans, commun, rapport)
        if correction:
            refus = {"correction": correction, "plans": plans}
        if correction and correction["corrige"]:
            try:
                commun, musique, a_tourner = _scenario_prepare(corps, plans)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
    rapport = await _garde_des_regles(plans, commun, forcer, rapport=rapport, refus=refus)
    try:
        tenues = await _scenario_tenues(commun, plans, a_tourner)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await _scenario_traduire(a_tourner, musique)
    return _scenario_lancer(plans, commun, musique, a_tourner, tenues=tenues, regles=rapport, force=forcer, ou=ou,
                            correction=refus.get("correction"), objets_clefs=objets, decor_auto=decor_auto)


@app.post("/video-h3/scenario/simuler")
async def video_h3_scenario_simuler(request: Request, authorization: Optional[str] = Header(default=None)):
    """Le film en images seules, rien de tourné (03/10, propriétaire : « simule tous les clips sans
    les lancer, seulement en images », et « image de début + script = image de fin »). Pour chaque
    plan, dans l'ordre : l'image de début (le plan 1 comme au tournage ; une coupe depuis l'image de
    fin du plan d'avant, autre cadrage, son raccord jugé ; une suite reprend l'image de fin du plan
    d'avant), puis l'image de fin (l'image de début et le texte du plan). Gratuit (image et juge du
    Studio). Une image impossible s'arrête là et le dit ; ce qui est fait est rendu."""
    _h3_ou_404()
    auth(authorization)
    corps = await request.json()
    try:
        plans = video_h3.verifier_plans(corps.get("plans"))
        objets = await _avec_objets_clefs(plans, corps)
        commun, _musique, _a_tourner = _scenario_prepare(corps, plans)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    decor_auto = None
    if (not commun.get("decor") and corps.get("decor_auto") is not False
            and os.getenv("STUDIO_DECOR_AUTO", "true").strip().lower() != "false"):
        decor_auto = await _decor_du_texte(plans)
        commun["decor"] = decor_auto["fiche"] or None
    lieu = commun.get("decor")
    ids = [f for f in (commun.get("fiches") or [commun.get("fiche")]) if f]
    textes = [p["image_paroles"] for p in plans]
    sortie, fin_avant = [], None
    for k, p in enumerate(plans):
        ligne = {"plan": k + 1, "enchainement": p["enchainement"], "depart": None, "fin": None}
        sortie.append(ligne)
        commun_image = {"fiches": ids, "plans": textes, "plan": k + 1, "lieu": lieu}
        try:
            if p["enchainement"] == "suite" and fin_avant:
                ligne["depart"], ligne["description_depart"] = fin_avant, "fin du plan d'avant"
            elif k == 0 or not fin_avant:
                d = ({"id": p["image_depart"], "texte": p.get("description_depart", "")} if p.get("image_depart")
                     else await _depart_redemande(dict(commun_image, texte=video_h3.texte_depart(p), decor=None,
                                                       coupe=False, elements=p.get("elements") or [])))
                ligne["depart"], ligne["description_depart"] = d["id"], d["texte"]
            else:
                # Un faux raccord se redessine, comme au tournage (RACCORD_ESSAIS) ; l'essai où le
                # juge voit le moins de fautes est gardé, avec ses fautes (03/10, propriétaire).
                meilleur = None
                for tour in range(video_h3.RACCORD_ESSAIS):
                    d = await _depart_redemande(dict(commun_image, texte=video_h3.texte_depart(p), decor=fin_avant,
                                                     coupe=True, elements=p.get("elements") or [],
                                                     a_eviter=ligne.get("raccord") or []))
                    ligne["depart"], ligne["description_depart"] = d["id"], d["texte"]
                    ligne["raccord_essais"] = tour + 1
                    try:
                        ligne["raccord"] = video_h3.lire_raccord(await _chat_du_studio(
                            video_h3.consigne_raccord(d["texte"]), "le contrôle du raccord",
                            images=[_data_url(video_h3.depart_lire(fin_avant)),
                                    _data_url(video_h3.depart_lire(d["id"]))],
                            modele=video_h3.MODELE_JUGE))
                    except (ValueError, HTTPException) as exc:
                        ligne["raccord_erreur"] = str(getattr(exc, "detail", exc))
                        meilleur = None
                        break
                    if meilleur is None or len(ligne["raccord"]) <= len(meilleur["raccord"]):
                        meilleur = {k: ligne[k] for k in ("depart", "description_depart", "raccord")}
                        meilleur["raccord_garde"] = tour + 1
                    if not ligne["raccord"]:
                        break
                ligne.update(meilleur or {})
            # L'image de fin se juge contre le début du plan et le décor, et se redessine une fois
            # (03/10 : la fin du plan 3 avait changé de salon, et les coupes suivantes avec elle).
            # L'essai où le juge voit le moins de fautes est gardé.
            meilleur = None
            for tour in range(video_h3.RACCORD_ESSAIS):
                f = await _depart_redemande(dict(commun_image, texte=video_h3.texte_fin(p), decor=None, coupe=False,
                                                 fin_de=ligne["depart"], a_eviter=ligne.get("controle_fin") or [],
                                                 elements=video_h3.elements_a_la_fin(p.get("elements") or [])))
                ligne["fin"], ligne["description_fin"] = f["id"], f["texte"]
                ligne["fin_essais"] = tour + 1
                images = [_data_url(video_h3.depart_lire(ligne["depart"])), _data_url(video_h3.depart_lire(f["id"]))]
                try:
                    if lieu:
                        images.append(video_h3.fiche_lieu_image(lieu))
                    ligne["controle_fin"] = video_h3.lire_raccord(await _chat_du_studio(
                        video_h3.consigne_controle_fin(f["texte"], avec_decor=bool(lieu)), "le contrôle de la fin",
                        images=images, modele=video_h3.MODELE_JUGE))
                except (ValueError, HTTPException) as exc:
                    ligne["controle_fin_erreur"] = str(getattr(exc, "detail", exc))
                    meilleur = None
                    break
                if meilleur is None or len(ligne["controle_fin"]) <= len(meilleur["controle_fin"]):
                    meilleur = {k: ligne[k] for k in ("fin", "description_fin", "controle_fin")}
                    meilleur["fin_garde"] = tour + 1
                if not ligne["controle_fin"]:
                    break
            ligne.update(meilleur or {})
            fin_avant = ligne["fin"]
        except HTTPException as exc:
            ligne["erreur"] = str(exc.detail)
            break
    return {"plans": sortie, "decor": lieu, "decor_auto": decor_auto, "objets_clefs": objets}


def _fins_images(sc: dict) -> list:
    """Le nombre d'images du film à la fin de chaque plan. Les scénarios d'avant
    le 28/09 ne le notaient pas : il se relit sur leurs travaux (chaîne recollée)."""
    if sc.get("fins_images"):
        return list(sc["fins_images"])
    return [round(float((read_job(j).get("video") or {}).get("secondes") or 0) * video_h3.IMAGES_PAR_SECONDE)
            for j in sc.get("travaux") or []]


def _film_du_scenario(sc: dict):
    """Le film tourné jusqu'ici : le film fini, sinon (scénario échoué ou arrêté) le
    travail du dernier plan réussi, qui porte tous les plans d'avant recollés."""
    # Le film brut (02/10) : un rejeu y reprend ses plans, puis égalise l'ambiance une fois.
    if sc.get("film_sans_ambiance") or sc.get("film_sans_musique") or sc.get("film"):
        return sc.get("film_sans_ambiance") or sc.get("film_sans_musique") or sc.get("film")
    faits = len(_fins_images(sc))
    travaux = sc.get("travaux") or []
    if not faits:
        return None
    # Les plans repris d'un rejeu n'ajoutent pas de travail (02/10, film 4 : rejouer un rejeu
    # arrêté plantait en 500) : le dernier travail réussi porte toute la chaîne.
    for jid in reversed(travaux):
        try:
            if read_job(jid).get("status") == "succeeded":
                return jid
        except (HTTPException, OSError, ValueError, TypeError):
            continue
    return travaux[faits - 1] if faits <= len(travaux) else None


def _scenario_tourne(sid: str, partiel: bool = False) -> dict:
    """`partiel` : un scénario échoué ou arrêté en route se reprend aussi, ses plans
    réussis repris, les autres tournés (01/10 : arrêt au plan 6 de « Leila et un
    martien », cinq plans tournés que rien ne savait reprendre)."""
    try:
        sc = video_h3.scenario_lire(sid)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    fins = _fins_images(sc)
    entier = sc.get("etat") == "réussi" and len(fins) == len(sc["plans"])
    en_route = partiel and sc.get("etat") in ("échoué", "arrêté") and 0 < len(fins) < len(sc["plans"])
    film = _film_du_scenario(sc)
    if not (entier or en_route) or not film or not _video_h3_octets(film):
        raise HTTPException(409, "Ce scénario n'est pas tourné en entier sur ce Studio.")
    return sc


@app.post("/video-h3/scenario/{sid}/juger")
async def video_h3_scenario_juger(sid: str, authorization: Optional[str] = Header(default=None)):
    """Chaque plan en planche (une image toutes les 0,5 s) avec les fiches, montré
    au chat gratuit du Studio (un modèle qui voit) : les personnages restent-ils
    les mêmes ? Rien n'est loué."""
    _h3_ou_404()
    auth(authorization)
    sc = _scenario_tourne(sid)
    fins, ips = _fins_images(sc), video_h3.IMAGES_PAR_SECONDE
    film = _video_h3_octets(_film_du_scenario(sc)).read_bytes()
    fiches, refs = _photos_des_fiches(sc.get("fiches") or [sc.get("fiche")])
    if not refs:
        raise HTTPException(409, "Les fiches de ce scénario n'ont plus d'image : rien à comparer.")
    jugement = []
    initiaux = sc.get("plans_initiaux") or sc["plans"]
    if len(initiaux) != len(sc["plans"]):
        initiaux = sc["plans"]
    for k in range(len(fins)):
        premiere = fins[k - 1] if k else 0
        debut = premiere / ips
        # Le texte du scénario INITIAL : une correction a pu changer l'histoire
        # (James assis avant d'être invité, 28/09) ; la vidéo doit suivre l'histoire voulue.
        texte = initiaux[k]["image_paroles"]
        # Une seconde du plan d'avant ouvre la planche : le raccord se juge aussi (29/09).
        avant = min(1.0, debut) if k else 0.0
        verdict = await _juger_passage(film, debut - avant, (fins[k] / ips) - debut + avant, fiches, refs, texte,
                                       raccord=round(avant * 2))
        try:
            morceau = await asyncio.to_thread(montage.extraire, film, premiere, fins[k])
        except montage.MontageImpossible as exc:
            morceau, verdict["paroles"] = None, {"erreur": str(exc)}
        if morceau is not None:
            verdict["paroles"] = await _ecouter(morceau, texte)
            _ajouter_defaut_de_paroles(verdict, debut)
            await _ajouter_defaut_de_lumiere(verdict, morceau, texte, debut)
        # Les règles 9 à 12, numérotées (30/09 : « for each clip that rule n° 1 to xx are followed »).
        r = {9: regles.regle_paroles(verdict.get("paroles"))}
        r.update(await _regles_clip(film, debut, fins[k] / ips - debut, fiches, refs, initiaux[k]))
        verdict["regles"] = regles.en_liste(r)
        jugement.append(dict(verdict, plan=k + 1))
    return video_h3.scenario_noter(sid, jugement=jugement)


async def _regles_clip(film: bytes, debut: float, duree: float, noms: list, refs: list, plan: dict) -> dict:
    """Règles 10 à 12 sur la planche du plan seul (sans la seconde du plan d'avant)."""
    try:
        png, _ = await asyncio.to_thread(montage.planche, film, debut, duree)
        return regles.lire_regles_clip(await _chat_du_studio(
            regles.consigne_regles_clip(noms, plan), "le contrôle des règles du plan",
            images=refs + ["data:image/png;base64," + base64.b64encode(png).decode()],
            modele=video_h3.MODELE_JUGE))
    except (montage.MontageImpossible, HTTPException) as exc:
        return {n: regles.resultat(None, str(getattr(exc, "detail", exc))) for n in (10, 11, 12)}


def _photos_des_fiches(ids) -> tuple:
    """(noms, une photo par fiche) : la première photo de chaque fiche encore là."""
    noms, refs = [], []
    for fid in ids or []:
        try:
            f = video_h3.fiche_lire(fid)
        except ValueError:
            continue
        angle = next((a for a in video_h3.ANGLES if a in f["images"]), None)
        if angle:
            noms.append(f["nom"])
            refs.append(video_h3.fiche_image_data_url(fid, angle))
    return noms, refs


async def _etiquettes_assurer(ids) -> None:
    """L'étiquette H3 de chaque fiche qui n'en a pas (video_h3.CONSIGNE_ETIQUETTE), lue sur ses photos
    et sa planche par le modèle du juge. Un refus laisse le nom au plan, et se journalise."""
    for fid in video_h3.fiches_sans_etiquette([f for f in ids or [] if f]):
        f = video_h3.fiche_lire(fid)
        images = [video_h3.fiche_image_data_url(fid, a) for a in video_h3.ANGLES if a in f["images"]]
        planche = video_h3.fiche_planche_data_url(fid)
        try:
            video_h3.fiche_poser_etiquette(fid, await _chat_du_studio(
                video_h3.CONSIGNE_ETIQUETTE, "l'étiquette d'un personnage",
                images=images + ([planche] if planche else []), modele=video_h3.MODELE_JUGE))
        except (HTTPException, ValueError) as exc:
            log.warning("fiche %s : pas d'étiquette H3 (%s), son nom reste", fid,
                        str(getattr(exc, "detail", exc))[:200])


async def _juger_passage(film: bytes, debut: float, duree: float, noms: list, refs: list, texte: str,
                         raccord: int = 0) -> dict:
    # Tout le passage est vu (03/10) : une planche par tranche de 18 s au plus, chacune jugée.
    fenetre = montage.PLANCHE_IMAGES_MAX * 0.5
    verdict, t, premiere = {"verdict": "ok", "defauts": []}, debut, True
    while premiere or t < debut + duree - 1e-6:
        morceau = min(fenetre, debut + duree - t) if duree > 0 else duree
        try:
            png, nombre = await asyncio.to_thread(montage.planche, film, t, morceau)
        except montage.MontageImpossible as exc:
            raise HTTPException(400, str(exc)) from exc
        # Free AI Max : le 28/09, sur la même planche du plan 2, « Auto » (Gemini
        # flash-lite) a dit « rien à signaler » quatre fois ; « Max » (Gemini
        # 3.8 flash) a vu deux fois l'homme en trop et la veste grise de Léa.
        reponse = await _chat_du_studio(video_h3.consigne_jugement(noms, texte, raccord if premiere else 0, t - debut),
                                        "le jugement des plans",
                                        images=refs + ["data:image/png;base64," + base64.b64encode(png).decode()],
                                        modele=video_h3.MODELE_JUGE)
        try:
            vu = video_h3.lire_jugement(reponse, t, nombre)
        except ValueError as exc:
            raise HTTPException(502, str(exc)) from exc
        verdict["defauts"] += vu["defauts"]
        if vu["verdict"] == "defaut":
            verdict["verdict"] = "defaut"
        premiere, t = False, t + max(morceau, 0.5)
    # Second regard, serré, sur la première seconde et demie du plan lui-même (29/09).
    depart = debut + raccord * 0.5
    serre = min(video_h3.DEBUT_SERRE_S, max(0.0, debut + duree - depart))
    if serre <= 0:
        return verdict
    try:
        png, nombre = await asyncio.to_thread(montage.planche_serree, film, depart, serre, video_h3.DEBUT_SERRE_PAS)
        reponse = await _chat_du_studio(video_h3.consigne_debut(noms, texte), "le jugement du début des plans",
                                        images=refs + ["data:image/png;base64," + base64.b64encode(png).decode()],
                                        modele=video_h3.MODELE_JUGE)
        debut_vu = video_h3.lire_jugement(reponse, depart, nombre, video_h3.DEBUT_SERRE_PAS)
    except (montage.MontageImpossible, ValueError, HTTPException) as exc:
        # Une aide de plus : illisible, le jugement d'ensemble reste, et on le dit.
        verdict["debut_erreur"] = str(getattr(exc, "detail", exc))
        return verdict
    verdict["defauts"] = debut_vu["defauts"] + verdict["defauts"]
    if debut_vu["defauts"]:
        verdict["verdict"] = "defaut"
    return verdict


async def _ecouter(video: bytes, texte: str) -> dict:
    """Ce que dit le clip (Whisper du Studio, par le routeur), comparé aux répliques
    du texte. Le 28/09, le juge a dit « ok » à des images justes quand la réplique
    anglaise avait disparu (remarque du propriétaire) : il ne voit que les images."""
    # Un plan sans réplique est écouté aussi : le 30/09 (film du parc, plan 3), H3 y a
    # fait dire du français inventé, et le juge, qui n'écoutait pas, l'a laissé passer.
    muet = not video_h3.repliques(texte)
    cle = os.getenv("FREE_TIER_MANAGER_KEY", "").strip()
    if not cle:
        if muet:
            return video_h3.comparer_paroles(texte, "")
        return {"erreur": "L'écoute n'est pas joignable d'ici (clé interne du routeur absente)."}
    ecartes, sans_segments = [], []

    async def transcrire(client, nom, octets, type_mime):
        # Les segments et leur probabilité de silence : un passage sans voix devenait
        # un mot inventé (« Bye. », gare, 29/09). Le repli local n'en rend pas : texte brut.
        try:
            r = await client.post(ROUTEUR_INTERNE + "/v1/audio/transcriptions",
                                  headers={"Authorization": "Bearer " + cle, "X-Studio-Interne": "1"},
                                  files={"file": (nom, octets, type_mime)},
                                  data={"model": "whisper-1", "details": "segments"})
            d = r.json() if r.status_code < 400 else {}
        except (httpx.HTTPError, ValueError):
            d = {}
        t = d.get("text") if isinstance(d, dict) else None
        if not isinstance(t, str):
            return None
        if isinstance(d.get("segments"), list) and d["segments"]:
            t, sans = video_h3.segments_parles(d["segments"])
            ecartes.extend(sans)
        else:
            sans_segments.append(nom)
        return t

    if muet:
        # Rien au-dessus de -35 dB : pas de voix, et Whisper n'est pas appelé. Rejeu du
        # parc, 30/09 : sur le plan 2 (-57 dB en moyenne), il inventait « I'm going to
        # make a » (sans parole à 0,25, sous le seuil) ; le plan 3 parlé avait 3 passages.
        try:
            if not await asyncio.to_thread(montage.passages_parles, video):
                return video_h3.comparer_paroles(texte, "")
        except montage.MontageImpossible:
            pass
        # Le clip entier suffit : on cherche une voix, pas une réplique à retrouver.
        async with httpx.AsyncClient(timeout=300) as client:
            entendu = await transcrire(client, "clip.mp4", video, "video/mp4")
        if entendu is None:
            return {"erreur": "L'écoute du clip a échoué (transcription du routeur)."}
        # Sans segments (repli local), les mots inventés sur un souffle ne sont pas
        # écartés : on ne condamne pas sur un tel texte, on le montre à vérifier.
        resultat = video_h3.comparer_paroles(texte, entendu, sur=not sans_segments)
        if ecartes:
            resultat["ecartes"] = ecartes
        return resultat

    # Le clip entier, puis chaque passage parlé à part : sur le clip entier,
    # Whisper garde une seule langue (essai du 28/09 : une réplique perdue).
    try:
        passages = await asyncio.to_thread(montage.passages_parles, video)
    except montage.MontageImpossible:
        passages = []
    async with httpx.AsyncClient(timeout=300) as client:
        entendu = await transcrire(client, "clip.mp4", video, "video/mp4")
        if entendu is None:
            return {"erreur": "L'écoute du clip a échoué (transcription du routeur)."}
        morceaux = []
        for debut, fin in passages:
            try:
                son = await asyncio.to_thread(montage.son_du_passage, video, debut, fin)
            except montage.MontageImpossible:
                continue
            t = await transcrire(client, "passage.mp3", son, "audio/mpeg")
            if t and t.strip():
                morceaux.append({"de_s": debut, "a_s": fin, "entendu": " ".join(t.split())})
    resultat = video_h3.comparer_paroles(
        texte, entendu + (" " + " ".join(m["entendu"] for m in morceaux) if morceaux else ""))
    resultat["entendu"] = " ".join(entendu.split())
    resultat["passages"] = morceaux
    trop = video_h3.passages_en_trop(resultat.get("attendu"), morceaux)
    if trop:   # 02/10 : la réplique entendue ne suffit pas, rien d'autre ne doit être dit
        resultat["en_trop"] = trop
        resultat["ok"] = False
    # 05/10 : ni rien de plus au milieu de la réplique (passage par passage ; le clip entier s'il n'y en a pas)
    inseres = video_h3.mots_inseres(resultat.get("attendu"), [m["entendu"] for m in morceaux] or [entendu])
    if inseres:
        resultat["inseres"] = inseres
        resultat["ok"] = False
    if ecartes:
        resultat["ecartes"] = ecartes
    return resultat


def _ajouter_defaut_de_paroles(verdict: dict, debut: float) -> None:
    defaut = video_h3.defaut_de_paroles(verdict.get("paroles") or {}, debut)
    if defaut:
        verdict["defauts"] = list(verdict.get("defauts") or []) + [defaut]
        verdict["verdict"] = "defaut"


async def _ajouter_defaut_de_lumiere(verdict: dict, video: bytes, texte: str, debut: float) -> None:
    """Jalon 0, 05/10 : un clip qui s'éclaircit en halo passait le juge et l'écoute ; mesuré, il est refusé
    (et le film automatique le rejoue avec une autre graine)."""
    courbe = await asyncio.to_thread(montage.luminosites, video, video_h3.LUMIERE_PAR_SECONDE)
    verdict["lumiere"] = courbe
    defaut = video_h3.defaut_de_lumiere(courbe, texte, debut)
    if defaut:
        verdict["defauts"] = list(verdict.get("defauts") or []) + [defaut]
        verdict["verdict"] = "defaut"


@app.post("/video-h3/jobs/{jid}/juger")
async def video_h3_clip_juger(jid: str, authorization: Optional[str] = Header(default=None)):
    """Le juge du Studio sur un clip seul : sa planche avec les photos des fiches,
    et l'écoute de ses répliques. Gratuit ; rien n'est loué (demande du
    propriétaire, 28/09 : le juge ne tournait que sur un scénario)."""
    _h3_ou_404()
    auth(authorization)
    if not re.fullmatch(r"[0-9a-f]{32}", jid):
        raise HTTPException(404, "Clip inconnu.")
    job = read_job(jid)
    v = (job or {}).get("video") or {}
    chemin = _video_h3_octets(jid) if job and job.get("status") == "succeeded" else None
    if not chemin or not str(v.get("moteur", "")).startswith("MiniMax H3"):
        raise HTTPException(404, "Ce clip H3 n'est pas (ou plus) sur ce Studio.")
    film = chemin.read_bytes()
    ids = [f["id"] for f in (v.get("fiches") or []) + (v.get("fiches_image") or []) if f.get("id")]
    noms, refs = _photos_des_fiches(list(dict.fromkeys(ids)))
    texte = str(v.get("texte_client") or "")
    verdict = await _juger_passage(film, 0.0, float(v.get("secondes") or 0) or 5.0, noms, refs, texte)
    verdict["paroles"] = await _ecouter(film, texte)
    _ajouter_defaut_de_paroles(verdict, 0.0)
    maitre = v.get("maitre")
    if not maitre:   # le maître enchaîne des plans : sa lumière change aux coupes
        await _ajouter_defaut_de_lumiere(verdict, film, texte, 0.0)
    if maitre:
        # Film « Le phare », 03/10 : trois maîtres sans une coupe demandée, vus seulement au dépliage,
        # une fois les trois essais passés. Le juge le dit : l'essai suivant le remplace.
        try:
            fortes, faibles = await _coupes_du_maitre(film)
            video_h3.cles_du_maitre(maitre["plans"], maitre["debuts_s"], fortes, maitre["longueur"], faibles)
        except ValueError as exc:
            verdict["verdict"] = "defaut"
            verdict.setdefault("defauts", []).append({"t_s": 0.0, "quoi": str(exc), "cause": "video"})
    job["jugement"] = verdict
    write_job(jid, job)
    return verdict


# --- Le clip maître, puis déplié (03/10, « Le jardin de verre ») ---------------------
# Toute l'histoire en un clip de 15 s, un [Shot N] daté par coupe, sans paroles (video_h3,
# texte_maitre) ; puis chaque plan tourné seul entre ses deux images du maître. Le maître
# passe par le Studio comme un scénario : plans contrôlés, image de départ du plan 1, règles
# d'avant tournage, traduction ; le dépliage attend le juge (règle 10 : pas de double).
@app.post("/video-h3/maitre")
async def video_h3_maitre(request: Request, authorization: Optional[str] = Header(default=None)):
    _h3_ou_404()
    auth(authorization)
    _garde_licence_h3()
    corps = await request.json()
    try:
        # Avant les règles (film « Le phare » n° 2, 03/10) : la suite qui recadre était refusée par les
        # règles 2 et 5 comme une suite, alors que le maître la tourne en coupe.
        plans = video_h3.suites_du_maitre(video_h3.verifier_plans(corps.get("plans")))
        longueur = int(corps.get("longueur_maitre") or video_h3.LONGUEUR_MAITRE)
        # Point 5 (dsh3-14, 09/10) : les cartes des objets requis avant de préparer (leurs fiches en sont) ; un objet
        # requis resté sans carte : 409 lisible, rien ne part.
        objets = await _avec_objets_clefs(plans, corps)
        if objets.get("bloques"):
            return _refus_sans_carte(objets["bloques"])
        commun, musique, a_tourner = _scenario_prepare(corps, plans)
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    ou = _ou_h3(corps)
    _h3_peut(ou)
    _QWEN_OU.set(ou)
    # Le maître part de l'image du plan 1 ; les autres plans n'en ont pas besoin (leurs images
    # sont celles du maître). Chaque dessin (G2) part avec le refus comme avec le travail : le film le note.
    dessins = []
    if await _departs_des_coupes(plans[:1], commun, dessins):
        try:
            commun, musique, a_tourner = _scenario_prepare(corps, plans)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    forcer = corps.get("forcer") is True
    # Comme au tournage : une correction gratuite AVANT de refuser (essai à blanc du 03/10, « Le phare » :
    # la règle 2 refusée, le maître parti en « tourner quand même » sans qu'on ait rien corrigé).
    rapport = None
    if not forcer:
        rapport = await _verifier_scenario(plans, commun)
        plans, rapport, correction = await _corriger_avant_tournage(plans, commun, rapport)
        if correction and correction["corrige"]:
            try:
                commun, musique, a_tourner = _scenario_prepare(corps, plans)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
    # Les images de départ déjà faites, jointes au refus : la redemande « tourner quand même » les reprend au lieu
    # d'en redessiner (film d151, 08/10 : 3 départs de plus chez Modal, jetés par le 409).
    departs = {str(k): {c: p.get(c) or "" for c in ("image_depart", "description_depart")}
               for k, p in enumerate(plans, 1) if p.get("image_depart")}
    refus = dict({"departs": departs} if departs else {}, **({"dessins_depart": dessins} if dessins else {}))
    regles = await _garde_des_regles(plans, commun, forcer, rapport=rapport, refus=refus or None)
    await _scenario_traduire(a_tourner, musique)
    anglais = video_h3.suites_du_maitre(
        [dict(p, image_paroles=t["payload"]["image_paroles"], ambiance=t["payload"].get("ambiance", ""))
         for p, t in zip(plans, a_tourner)])
    try:
        m = video_h3.texte_maitre(anglais, longueur)
        payload = dict(video_h3.payload_maitre(a_tourner[0]["payload"], plans[0].get("description_depart", "")),
                       image_paroles=m["texte"], ambiance=m["ambiance"], longueur=longueur, camera=None,
                       **_proteges_du_corps(corps, plans))
        await _etiquettes_assurer(payload.get("fiches") or [payload.get("fiche")])
        plan = video_h3.preparer(payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    plan["resume_public"].update(texte_client=m["texte"], traduit_en_anglais=any(t.get("traduit") for t in a_tourner),
                                 dessins_depart=dessins,
                                 **({"collisions_fiches": objets["collisions"]} if objets.get("collisions") else {}),
                                 maitre={"plans": anglais, "debuts_s": m["debuts_s"], "longueur": longueur,
                                         "commun": {k: commun.get(k) for k in ("fiche", "fiches", "langue",
                                                                               "langues", "definition")},
                                         # requis : les objets requis vérifiés ici et leur carte ; /deplier juge
                                         # sur cette liste (point 5, revue dsh3-14, 09/10)
                                         "requis": objets.get("requis") or [],
                                         "regles": regles})
    return _lancer_h3(plan, ou=ou)


@app.post("/video-h3/maitre/{jid}/deplier")
async def video_h3_maitre_deplier(jid: str, request: Request, authorization: Optional[str] = Header(default=None)):
    """Chaque plan du maître tourné seul (premiere_derniere), de sa première à sa dernière image
    dans le maître, à la définition voulue (768p par défaut) ; les plans partent l'un après l'autre."""
    _h3_ou_404()
    auth(authorization)
    _garde_licence_h3()
    if not re.fullmatch(r"[0-9a-f]{32}", jid):
        raise HTTPException(404, "Clip maître inconnu.")
    corps = await request.json()
    job = read_job(jid)
    maitre = ((job or {}).get("video") or {}).get("maitre")
    chemin = _video_h3_octets(jid) if job and job.get("status") == "succeeded" else None
    if not maitre or not chemin:
        raise HTTPException(404, "Ce clip maître n'est pas (ou plus) sur ce Studio.")
    jugement = job.get("jugement") or {}
    if corps.get("forcer") is not True and jugement.get("verdict") != "ok":
        raise HTTPException(409, "Jugez d'abord le clip maître (/video-h3/jobs/%s/juger) : un défaut du maître "
                                 "passerait dans chaque plan déplié." % jid if not jugement else
                            "Le juge a vu des défauts dans le clip maître : %s. Rejouez-le, ou dépliez quand même."
                            % "; ".join(d["quoi"] for d in jugement.get("defauts") or [])[:600])
    definition = str(corps.get("definition") or "768p")
    if definition not in video_h3.DEFINITIONS:
        raise HTTPException(400, "Définition non proposée.")
    ou = _ou_h3(corps)
    _QWEN_OU.set(ou)
    film = chemin.read_bytes()
    plans = maitre["plans"]
    # `plans` : les numéros à (re)tourner seulement (un plan que le juge a refusé) ; tous sinon.
    voulus = corps.get("plans") or list(range(1, len(plans) + 1))
    if not isinstance(voulus, list) or not all(isinstance(n, int) and 1 <= n <= len(plans) for n in voulus):
        raise HTTPException(400, "Numéros de plans illisibles.")
    # `remarques` : {numéro du plan : [fautes vues par le juge dans un essai de ce plan]}.
    remarques = corps.get("remarques") or {}
    if not isinstance(remarques, dict) or not all(isinstance(v, list) for v in remarques.values()):
        raise HTTPException(400, "Remarques illisibles : {plan : [fautes]}.")
    remarques = {str(n): v for n, v in remarques.items()}
    # `corrections` : {numéro du plan : [fautes dont le texte du plan est la cause]} ; le texte de ce plan est
    # réécrit par le chat (comme la correction d'un scénario) avant d'être développé et tourné (08/10).
    corrections = corps.get("corrections") or {}
    if not isinstance(corrections, dict) or not all(isinstance(v, list) for v in corrections.values()):
        raise HTTPException(400, "Corrections illisibles : {plan : [fautes]}.")
    corrections = {str(n): [str(x) for x in v if x] for n, v in corrections.items()}
    try:
        lieux = _proteges_du_corps(corps, [])["lieux"]
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    corriges = {}
    fiches_film =[f for f in (maitre["commun"].get("fiches") or [maitre["commun"].get("fiche")]) if f]
    # Point 5 (revue dsh3-14, 09/10) : /deplier juge sur la liste que /maitre a vérifiée (maitre["requis"]), jamais
    # sur un recalcul : un plan dont la carte n'est plus dans les fiches du maître ne se déplie pas (409 lisible).
    # Le recalcul (un maître d'avant le point 5, sans la clé ; un texte changé depuis) ne fait qu'avertir
    # (cartes_manquantes) : le plan part.
    stockes = maitre.get("requis")
    bloques = [{"plan": r["plan"], "element": r["element"],
                "raison": "sa carte n'est pas dans les fiches du clip maître"}
               for r in stockes or [] if r.get("plan") in voulus and r.get("fiche_id") not in fiches_film]
    if bloques:
        return _refus_sans_carte(bloques)
    noms_film = []
    for f in fiches_film:
        try:
            noms_film.append(video_h3.fiche_lire(f)["nom"])
        except (ValueError, KeyError):
            continue
    verifies = {(r.get("plan"), video_h3.cle_objet(str(r.get("element") or ""))) for r in stockes or []}
    cles_fiches = {video_h3.cle_objet(n) for n in noms_film}
    bloques = [{"plan": k, "element": nom, "raison": "pas de carte : le clip maître a été tourné sans elle"}
               for k, nom in controle_h3.objets_requis(plans, noms_film)
               if k in voulus and (k, video_h3.cle_objet(nom)) not in verifies
               and video_h3.cle_objet(nom) not in cles_fiches]
    try:
        coupes, faibles = await _coupes_du_maitre(film)
        continus = []
        cles = video_h3.cles_du_maitre(plans, maitre["debuts_s"], coupes, maitre["longueur"], faibles, continus)
        travaux, retouches, departs, developpes, deja_vus = [], {}, {}, {}, {}
        notes = {"corriges": corriges, "developpes": developpes, "departs": departs, "deja_vus": deja_vus}
        await _etiquettes_assurer(maitre["commun"].get("fiches") or [maitre["commun"].get("fiche")])
        for k, (a, b) in enumerate(cles):
            if k + 1 not in voulus:
                continue
            # La dernière image n'est imposée que si le plan suivant est une suite (il en repart). Avant une
            # coupe, rien ne s'y raccorde : film « Le phare » n° 4, 04/10, la fin imposée tirait Oscar en
            # arrière (« il se téléporte en bas des escaliers ») et le bateau d'un bord à l'autre.
            suite_apres = k + 1 < len(cles) and cles[k + 1][0] == b
            bornes = (a, b) if suite_apres else (a,)
            images = [montage.recadrer_image(await asyncio.to_thread(montage.image_numero, film, n),
                                             *video_h3.DEFINITIONS[definition]) for n in bornes]
            faux = []
            # Une suite (le plan repart de la dernière image du précédent) garde l'image du maître telle quelle : sa
            # retouche casse le raccord (« Le robot perdu », plans 7-8 : robot déplacé, écart 14,3 à la jonction, 1,6
            # pour une jonction intacte). Itération MVP, 08/10 ; la retouche partagée par les deux plans : PLAN 21.2, 5.
            suite_avant = k > 0 and cles[k - 1][1] == a
            if corps.get("retoucher") is True and suite_avant:
                retouches[k + 1] = ("retouche sautée : suite (image du maître, partagée avec la fin du plan %d)" % k)
            elif corps.get("retoucher") is True:
                # Les fautes que le juge a vues dans un essai de CE plan (rejeu) s'ajoutent à celles du
                # maître : audit du 04/10, « Le robot perdu », plan 6, la lampe allumée dès le départ,
                # vue par le juge au premier essai, et le second reparti de la même image.
                images[0], retouches[k + 1] = await _retoucher_depart(
                    images[0], maitre["commun"], plans[k], definition,
                    # Une parole entendue n'est pas une faute de l'image (PAROLES_EN_TROP).
                    [str(r) for r in remarques.get(str(k + 1)) or [] if r and not video_h3.PAROLES_EN_TROP.match(str(r))]
                    + [d.get("quoi") for d in jugement.get("defauts") or [] if isinstance(d, dict)], jid=jid,
                    faux=faux)
            payload = await _payload_du_plan(plans, k, images, maitre["commun"], fiches_film, definition, lieux,
                                             corrections.get(str(k + 1)), corps.get("developper") is not False,
                                             suite_apres, faux, notes)
            plan = video_h3.preparer(payload)
            plan["resume_public"].update(texte_client=plans[k]["image_paroles"],
                                         deplie_de={"maitre": jid, "plan": k + 1, "images": list(bornes),
                                                    "depart": departs[k + 1]})
            travaux.append(plan)
    except montage.MontageImpossible as exc:
        raise HTTPException(400, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    _h3_peut(ou)
    # Tous les plans contrôlés AVANT le premier travail écrit (revue W2, 1) : un refus du plan 2 laissait le travail
    # du plan 1 écrit et jamais lancé. Le contrôle vient après la retouche et le développement (revue W2, 2) : le
    # texte envoyé à H3 est développé d'après l'image de départ retouchée (_developper_plan(…, images[0], …)).
    for plan in travaux:
        _controle_du_plan("deplier-" + jid[:8], plan)
    lances = [_travail_h3(plan, ou=ou) for plan in travaux]

    def un_par_un():
        for _jid, args in lances:
            run_video_h3(*args)
    threading.Thread(target=un_par_un, daemon=True).start()
    clips = [j for j, _a in lances]
    if len(voulus) == len(plans):
        job["deplie"] = clips
        write_job(jid, job)
    return dict({"maitre": jid, "clips": clips, "plans": voulus, "cles": cles, "coupes_vues_s": coupes,
                 "departs": departs},
                **({"retouches": retouches} if retouches else {}),
                **({"developpes": developpes} if developpes else {}),
                **({"corriges": corriges} if corriges else {}),
                **({"continus": continus} if continus else {}),
                **({"deja_en_vue": deja_vus} if deja_vus else {}),
                **({"cartes_manquantes": bloques} if bloques else {}))


async def _payload_du_plan(plans: list, k: int, images: list, commun: dict, fiches_film: list, definition: str,
                           lieux: list, corrections, developper: bool, suite_apres: bool, faux: list, notes: dict,
                           noms_du_film=None) -> dict:
    """Le payload d'UN plan parti de son image de départ (`images` en octets : la première, et la dernière quand le plan
    suivant en repart), commun au dépliage du maître et au plan tourné seul (/video-h3/plan, V1, dsh3-14, 12/10) : le
    texte corrigé (`corrections`) puis développé d'après l'image, l'image gardée, les fiches que le plan nomme, et un
    objet déjà à l'image sans carte. `notes` reçoit, au numéro du plan, ce que la route rend : corriges, developpes,
    departs, deja_vus."""
    # Le texte du plan développé d'après son image de départ (video_h3.CONSIGNE_DEVELOPPE, 05/10) ;
    # `developper: false` le laisse tel que le maître l'a joué.
    texte_deplie = plans[k]["image_paroles"]
    if corrections:
        texte_deplie, notes["corriges"][k + 1] = await _corriger_plan(plans, k, corrections,
                                                                      _noms_des_fiches(fiches_film))
    if developper:
        texte_deplie, notes["developpes"][k + 1] = await _developper_plan(dict(plans[k], image_paroles=texte_deplie),
                                                                          images[0], fiches_film)
    images = [base64.b64encode(i).decode() for i in images]
    # Lot 25 (26/10) : des figurants décrits sans fiche (« two villagers ») ne sont pas niés ; le juge et Qwen
    # n'en reçoivent rien.
    personne = video_h3.phrase_personne_d_autre(
        texte_deplie, video_h3.noms_des_fiches_lues([video_h3.fiche_lire(f) for f in fiches_film]))
    # L'image d'où part le clip, gardée dès le dépliage (propriétaire, 04/10 : « montre-moi les
    # images retouchées » ; un clip en file ne l'écrivait nulle part avant de démarrer).
    notes["departs"][k + 1] = video_h3.depart_poser(images[0])
    payload = dict({x: y for x, y in commun.items() if y},
                   mode="premiere_derniere" if suite_apres else "premiere", images=images,
                   image_paroles=texte_deplie.rstrip() + " " + personne,
                   ambiance=plans[k].get("ambiance", ""),
                   camera=plans[k].get("camera"), definition=definition,
                   longueur=plans[k].get("longueur") or video_h3.LONGUEUR_PAR_DEFAUT,
                   # Le plan ne reçoit que les fiches qu'il nomme ; chacun garde son (Sx) du film (W2c).
                   locuteurs_film=list(fiches_film),
                   # J1 d : ses lieux et ses éléments, où un nom de fiche n'est pas étiqueté
                   lieux=lieux, noms_du_film=(video_h3.noms_des_elements(plans[k]) if noms_du_film is None
                                              else list(noms_du_film)))
    # Les photos des fiches avec l'image de départ, quand elles tiennent (comme un plan « coupe »
    # parti de son image, _scenario_prepare). Audit du 04/10 : en « premiere », H3 ne recevait que
    # l'image du maître, jamais les fiches (demandes du propriétaire du 29/09 et du 03/10). Le
    # maître reste en « premiere » (payload_maitre : ses coupes fondaient en Références) ; un plan
    # déplié n'a pas de coupe. Une fin imposée (suite après) garde « premiere_derniere ».
    # Seulement les fiches que le plan nomme (comme la retouche) : un plan sans personne n'en reçoit
    # aucune (« Le jardin de verre », 03/10 : une photo envoyée a fait traverser le champ à Mila).
    # Nommées dans le texte ou les éléments : le texte du maître est traduit (d151, video_h3.nomme_la_fiche).
    # Ni celles d'un personnage resté faux dans l'image de départ (absent, doublé, autre dessin) :
    # essais A, C, D, E du plan 6, 04/10, ses photos face à un autre dessin ont fait des doubles à
    # chaque fois. Le clip le suit alors tel que l'image le montre.
    mal = {n.casefold() for n in faux}
    nommees = [f for f in fiches_film if video_h3.nomme_la_fiche(plans[k], video_h3.fiche_lire(f)["nom"])
               and video_h3.fiche_lire(f)["nom"].casefold() not in mal]
    # Spec I (propriétaire, 10/10 : « doublon quand l'objet est déjà dans le latent, ou nommé en texte, ou en
    # syntaxe H3 ») : un OBJET que l'image de départ montre déjà (son `debut` dans le cadre) part sans carte
    # ni étiquette ; s'il ne bouge pas, le texte dit une fois, sans le renommer, que ce qui est déjà à
    # l'image reste à sa place (video_h3.deja_en_vue). c2cff661, clip 2 (182b553f) : la grande lampe à
    # l'image ET en <Subject 4>, H3 en a mis une seconde. Les personnages gardent leur carte (propriétaire) ;
    # un objet qui entre pendant le plan (hors champ au début) aussi.
    objets = [video_h3.fiche_lire(f)["nom"] for f in nommees if video_h3.fiche_lire(f).get("genre") == "objet"]
    vus = video_h3.objets_deja_en_vue(plans[k], objets)
    if vus:
        sans_carte = {n.casefold() for n, _e, _i in vus}
        nommees = [f for f in nommees if video_h3.fiche_lire(f)["nom"].casefold() not in sans_carte]
        notes["deja_vus"][k + 1] = [e for _n, e, _i in vus]
        if any(immobile for _n, _e, immobile in vus):
            payload["image_paroles"] = (texte_deplie.rstrip() + " " + video_h3.deja_en_vue() + ". "
                                        + personne)
        # Lot 24 (26/10) : sans carte ni étiquette, l'objet n'arrive pas à H3 sous son nom de fiche (« les lettres »)
        payload["image_paroles"] = video_h3.objets_en_vue_en_anglais(
            payload["image_paroles"], [video_h3.fiche_lire(f) for f in fiches_film
                                       if video_h3.fiche_lire(f)["nom"].casefold() in sans_carte])
    # Lot 16 (22/10, plan 2 du château blanc) : une personne dont le plan écrit la tenue part avec les vues de cette
    # tenue (skill h3-syntaxe §3 : 2 gros plans du visage + 2 photos en pied, rôles dits), plus avec son portrait
    # (face.png, épaules nues : la robe n'était tenue que par l'image de départ). Aucune clé de fin ici.
    vues_tenues = video_h3.vues_tenues_du_plan(plans[k]["image_paroles"], nommees) if not suite_apres and nommees \
        else {}
    if vues_tenues:
        payload.update(mode="references", images=[], depart_reference=images[0], visages_seuls=False,
                       fiches=nommees, fiche=None, vues_tenues=vues_tenues)
    elif not suite_apres and nommees:
        nb_photos, visages_seuls = video_h3.photos_avec_depart(nommees)
        if 0 < nb_photos < video_h3.MODES["references"]["images_max"]:
            payload.update(mode="references", images=[], depart_reference=images[0],
                           visages_seuls=visages_seuls, fiches=nommees, fiche=None)
    return payload


# --- Un plan du film tourné seul (V1, « FILM AUTO v2 », dsh3-14, 12/10) ---------------
# Le propriétaire, 12/10 : le maître sort du film automatique ; un clip par plan, comme Director-Studio (idées
# seulement). Le scénario (/scenario/tourner) recolle chaque plan à la chaîne d'avant (recoller_h3) : son travail
# est le film entier, ni jugeable seul ni montable. Ici, un travail = un plan, jamais recollé.
def _dessins_juges(dessins: list) -> list:
    """Lot 19 (23/10) : le verdict de chaque dessin du départ, {n, fautes, graves, juge, garde, illisibles?} ; fautes
    None = juge muet. Seul le dessin gardé était dit (essai 4 du plan 2 : les fautes des dessins 1 et 2 perdues)."""
    return [dict({"n": x["n"], "fautes": x["fautes"],
                  "graves": x.get("graves", None if x["fautes"] is None else 0), "juge": x.get("juge"),
                  "garde": x["garde"]}, **({"illisibles": x["illisibles"]} if x.get("illisibles") else {}))
            for x in dessins]


def _note_du_depart(note: dict, plan: dict, dessins: int, juges: Optional[list] = None) -> dict:
    """{fautes, graves, depart_grave, dessins} : l'image de départ gardée et ce que le juge y voit encore, rangé dans
    le travail du clip (K1 b la lira). `juge_muet` : le juge n'a pas répondu, l'image est partie sans avis.
    `juges` (lot 19) : le verdict de chaque dessin, en `dessins_juges`."""
    fautes = list(note.get("fautes") or [])
    graves = note.get("graves")
    if graves is None:
        graves = sum(video_h3.faute_de_depart_grave(f, plan) for f in fautes)
    return dict({"fautes": fautes, "graves": graves, "depart_grave": bool(note.get("depart_grave") or graves),
                 "dessins": dessins}, **({"juge_muet": True} if note.get("fautes") is None else {}),
                **({"illisibles": note["illisibles"]} if note.get("illisibles") else {}),
                **({"dessins_juges": juges} if juges else {}))


async def _depart_du_premier_plan(plans: list, k: int, fiches: list, a_eviter: list, lieu: Optional[str] = None,
                                  dedans: str = "") -> tuple:
    """(image, note) : l'image de départ d'une coupe sans plan tourné avant elle, dessinée et jugée
    par _depart_controle (J5 : les fautes graves d'abord) ; les remarques d'un essai passé sont à éviter dès le
    premier dessin. `lieu` : la plaque du lieu (fiche décor, <image1> de Qwen) ; `dedans` : son lieu d'intérieur,
    dit au dessin et au juge (1 bis)."""
    plan = dict(plans[k], a_eviter_depart=a_eviter, **({"dedans": dedans} if dedans else {}))
    dessins = []
    d = await _depart_controle(plan, {"texte": video_h3.texte_depart(plan), "fiches": fiches, "decor": None,
                                      "meubles": None, "lieu": lieu, "coupe": False,
                                      "elements": plan.get("elements") or [],
                                      "plans": [p["image_paroles"] for p in plans], "plan": k + 1,
                                      "a_eviter": a_eviter}, dessins)
    garde = next((x for x in dessins if x["garde"]), dessins[-1])
    return video_h3.depart_lire(d["id"]), _note_du_depart(garde, plan, len(dessins), _dessins_juges(dessins))


async def _depart_apres_coupe(plans: list, k: int, fiches: list, fin: bytes, a_eviter: list,
                              lieu: Optional[str] = None, dedans: str = "") -> tuple:
    """(image, note) : l'image de départ d'une coupe après un plan tourné, comme _depart_de_coupe (la
    dernière image du plan d'avant tient le lieu et l'instant ; le juge du raccord compare), sans scénario : jamais
    d'arrêt, le dessin le moins fautif part (graves d'abord, J5) et sa note le dit. `lieu`, `dedans` : comme
    _depart_du_premier_plan."""
    plan = dict(plans[k], **({"dedans": dedans} if dedans else {}))
    corps = {"texte": video_h3.texte_depart(plan), "fiches": fiches,
             "decor": video_h3.depart_poser(base64.b64encode(fin).decode()), "lieu": lieu, "coupe": True,
             "elements": plan.get("elements") or [], "plans": [p["image_paroles"] for p in plans], "plan": k + 1,
             "a_eviter": a_eviter}
    meilleur, n, notes = None, 0, []
    for n in range(1, video_h3.RACCORD_ESSAIS + 1):
        d = await _depart_redemande(dict(corps))
        image = video_h3.depart_lire(d["id"])
        illisibles = []
        fautes, erreur = await _fautes_de_raccord(fin, image, d.get("texte") or corps["texte"], illisibles)
        note = dict({"n": n, "fautes": None if erreur else fautes,
                     "graves": sum(video_h3.faute_de_depart_grave(f, plan) for f in fautes),
                     "juge": _juge_de_plaque(), "garde": False},
                    **({"illisibles": illisibles} if illisibles else {}))
        notes.append(note)
        if meilleur is None or (note["graves"], len(fautes)) < (meilleur[1]["graves"], len(meilleur[1]["fautes"] or [])):
            meilleur = (image, note)
        if not fautes:
            break
        corps["a_eviter"] = (list(a_eviter) + fautes)[:video_h3.A_EVITER_MAX]
    image, note = meilleur
    note["garde"] = True
    return image, _note_du_depart(note, plan, n, _dessins_juges(notes))


def _liste_par_plan(valeur, quoi: str) -> list:
    if valeur is None:
        return []
    if not isinstance(valeur, list) or not all(isinstance(x, str) for x in valeur):
        raise ValueError("%s illisibles : une liste de fautes." % quoi)
    return [x for x in valeur if x.strip()]


@app.post("/video-h3/plan")
async def video_h3_plan(request: Request, authorization: Optional[str] = Header(default=None)):
    """{plans, k, ou, fiches|fiche, definition?, longueur?, lieux?, noms_du_film?, precedent?, remarques?,
    corrections?, essai?, developper?, lieu?, dedans?} : le plan k (1…) du film tourné SEUL, un travail jamais recollé.
    - une coupe sans `precedent` : son image dessinée et jugée (_depart_du_premier_plan) ;
    - une coupe après un plan tourné (`precedent`) : depuis sa dernière image (_depart_apres_coupe) ;
    - une suite : preparer_prolonger depuis le latent que `precedent` a gardé (V3), sinon depuis son raccord, comme
      le scénario ; la fiche du clip cite sa source, et le montage retire les images partagées (_retirer_au_montage) ;
    - un plan suivi d'une suite garde son latent (video_h3.garder_latent_relais).
    `remarques` (fautes d'image d'un essai passé) : à éviter au dessin du départ ; `corrections` : le texte du plan
    réécrit (_corriger_plan). `lieu` (1 bis, 15/10) : la plaque du lieu du plan (/video-h3/lieu, Qwen), vue d'un
    seul point de vue, jointe au dessin du départ d'une coupe (règle des 180° : la coupe change de cadrage, pas de
    côté) ; ni planche du décor ni image du routeur. `dedans` : son lieu d'intérieur, dit au dessin et au juge du
    départ. `ou` est exigé : pas de Modal par défaut."""
    _h3_ou_404()
    auth(authorization)
    _garde_licence_h3()
    corps = await request.json()
    if not str(corps.get("ou") or "").strip():
        raise HTTPException(400, "Dites où tourner le plan (« ou » : maison ou modal) : rien n'est choisi par défaut.")
    ou = _ou_h3(corps)
    try:
        plans = video_h3.verifier_plans(corps.get("plans"))
        k = int(corps.get("k") or 0) - 1
        if not 0 <= k < len(plans):
            raise ValueError("Numéro de plan hors du film (de 1 à %d)." % len(plans))
        if corps.get("longueur") is not None:
            plans[k] = dict(plans[k], longueur=video_h3.lire_longueur_plan(corps["longueur"]))
        definition = str(corps.get("definition") or video_h3.DEFINITION_PAR_DEFAUT)
        if definition not in video_h3.DEFINITIONS:
            raise ValueError("Définition non proposée.")
        remarques = [r for r in _liste_par_plan(corps.get("remarques"), "Remarques")
                     if not video_h3.PAROLES_EN_TROP.match(r)]   # une parole entendue n'est pas une faute d'image
        corrections = _liste_par_plan(corps.get("corrections"), "Corrections")
        lieux = _proteges_du_corps(corps, [])["lieux"]
        noms_du_film = corps.get("noms_du_film")
        if noms_du_film is not None and (not isinstance(noms_du_film, list)
                                         or not all(isinstance(x, str) for x in noms_du_film)):
            raise ValueError("noms_du_film illisibles : une liste de noms.")
        lieu = str(corps.get("lieu") or "") or None
        if lieu:
            video_h3.fiche_lieu_image(lieu)   # une fiche de décor qui a sa plaque, sinon 400
        dedans = video_h3.dedans_du_corps(corps.get("dedans"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    precedent = str(corps.get("precedent") or "")
    suite = plans[k]["enchainement"] == "suite"
    avant = video = None
    if not k and precedent:   # revue dsh3-14 : le plan 1 ne part d'aucun clip ; un `precedent` y serait un oubli
        raise HTTPException(400, "Le plan 1 ne part d'aucun clip : retirez « precedent ».")
    if k:
        if not re.fullmatch(r"[0-9a-f]{32}", precedent):
            raise HTTPException(400, "Le plan %d part du clip du plan %d : donnez-le (« precedent »)." % (k + 1, k))
        avant = read_job(precedent)
        chemin = _video_h3_octets(precedent) if avant and avant.get("status") == "succeeded" else None
        if not chemin:
            raise HTTPException(404, "Le clip du plan d'avant n'est pas (ou plus) sur ce Studio.")
        video = chemin.read_bytes()
    # W4 (dsh3-14, 12/10, film 8348c1b1) : la règle 0 sur le film avant de tourner, comme maitre_regles ; un nom
    # resté en français est traduit dans tout le film (rendu dans `plans_anglais`, que le film garde).
    try:
        plans, anglais = await _plans_en_anglais(
            plans, k, _noms_des_fiches([f for f in (corps.get("fiches") or [corps.get("fiche")]) if f]))
    except ValueError as exc:
        raise HTTPException(502, str(exc)) from exc
    try:
        objets = await _avec_objets_clefs(plans, corps)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    bloques = [b for b in objets.get("bloques") or [] if b.get("plan") == k + 1]
    if bloques:
        return _refus_sans_carte(bloques)
    _h3_peut(ou)
    _QWEN_OU.set(ou)
    fiches_film = [f for f in (corps.get("fiches") or [corps.get("fiche")]) if f]
    commun = dict({c: corps.get(c) for c in ("langue", "langues")}, definition=definition,
                  **({"fiches": fiches_film} if len(fiches_film) > 1 else {"fiche": (fiches_film or [None])[0]}))
    notes = {"corriges": {}, "developpes": {}, "departs": {}, "deja_vus": {}}
    depart, retirer = None, 0
    try:
        await _etiquettes_assurer(fiches_film)
        if suite:
            derniere, fin = await asyncio.to_thread(_derniere_et_raccord, video)
            payload = await _payload_du_plan(plans, k, [base64.b64decode(derniere)], commun, fiches_film, definition,
                                             lieux, corrections, corps.get("developper") is not False, False, [],
                                             notes, noms_du_film)
            # la suite part de la fin du clip d'avant, pas d'une image : preparer_prolonger choisit le mode
            for c in ("mode", "images", "depart_reference", "visages_seuls"):
                payload.pop(c, None)
            # V3 : par le latent que le plan d'avant a gardé (voie « latent »), sinon par le raccord comme avant
            latent = _latent_garde(precedent)
            plan = video_h3.preparer_prolonger(
                payload, avant, derniere, fin_b64=fin,
                latent_b64=base64.b64encode(latent.read_bytes()).decode() if latent else None)
            retirer = video_h3.images_a_retirer(plan)
        else:
            if k:
                fin_avant = await asyncio.to_thread(montage.derniere_image, video)
                image, depart = await _depart_apres_coupe(plans, k, fiches_film, fin_avant, remarques, lieu, dedans)
            else:
                image, depart = await _depart_du_premier_plan(plans, k, fiches_film, remarques, lieu, dedans)
            # Lot 17 (22/10) : juge muet, ou une faute grave à chaque dessin : H3 ne part pas sur ce départ ; il est
            # gardé (h3-departs-refuses/, comme les plaques refusées) et la réponse le dit, en 409.
            if depart.get("juge_muet") or depart.get("depart_grave"):
                dossier = video_h3.depart_refuse_garder(k + 1, image, depart, plans[k]["image_paroles"])
                return JSONResponse(status_code=409, content={
                    "detail": "Image de départ du plan %d %s : rien n'est tourné. Le départ dessiné est gardé dans %s."
                    % (k + 1, "non jugée, le juge du départ n'a pas répondu" if depart.get("juge_muet")
                       else "refusée, une faute grave à chaque dessin (%s)" % "; ".join(depart.get("fautes") or []),
                       dossier),
                    "depart": depart, "refuse": str(dossier)})
            image = await asyncio.to_thread(montage.recadrer_image, image, *video_h3.DEFINITIONS[definition])
            payload = await _payload_du_plan(plans, k, [image], commun, fiches_film, definition, lieux, corrections,
                                             corps.get("developper") is not False, False, [], notes, noms_du_film)
            plan = video_h3.preparer(payload)
    except montage.MontageImpossible as exc:
        raise HTTPException(400, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if k + 1 < len(plans) and plans[k + 1]["enchainement"] == "suite":   # V3 : la suite partira de ce latent
        video_h3.garder_latent_relais(plan["demande"])
    plan["resume_public"].update(
        texte_client=plans[k]["image_paroles"], clip_seul=True, essai=corps.get("essai") is True,
        plan_du_film={"plan": k + 1, "precedent": precedent or None, "depart": notes["departs"].get(k + 1),
                      "retirer": retirer},
        **({"depart_controle": depart} if depart else {}))
    # Une suite cite sa source (provenance_suite) sans s'y recoller : le clip reste seul.
    jid, args = _travail_h3(plan, precedent if suite else None, retirer, ou)
    threading.Thread(target=run_video_h3, args=args, kwargs={"recoller": False}, daemon=True).start()
    return dict({"job": jid, "plan": k + 1, "suite": suite, "retirer": retirer,
                 "depart_image": notes["departs"].get(k + 1)},
                **({"depart": depart} if depart else {}),
                **({"corriges": notes["corriges"]} if notes["corriges"] else {}),
                **({"developpes": notes["developpes"]} if notes["developpes"] else {}),
                **({"deja_en_vue": notes["deja_vus"]} if notes["deja_vus"] else {}),
                **({"collisions_fiches": objets["collisions"]} if objets.get("collisions") else {}),
                **({"plans_anglais": plans, "anglais": anglais} if anglais else {}))


async def _plans_en_anglais(plans: list, k: int, noms: list) -> tuple:
    """(plans, note) : W4, la règle 0 avant de tourner le plan k (compté de 0). Les noms du tableau restés en français
    (video_h3.noms_francais) sont traduits par le chat, deux demandes au plus, puis remplacés par le code dans tout le
    film ; ce qui reste de français dans le texte ou l'ambiance du plan k passe par la traduction des clips, noms des
    fiches et du tableau gardés. `note` : {} si rien n'a changé. ValueError si du français reste."""
    note = {}
    francais = video_h3.noms_francais(plans, noms)
    autres = [n for p in plans for n in video_h3.noms_des_elements(p) if n not in francais]
    if francais:
        consigne, pourquoi = video_h3.consigne_noms_anglais(francais), ""
        for essai in (1, 2):
            try:
                table = video_h3.lire_noms_anglais(await _chat_du_studio(
                    consigne + pourquoi, "la traduction des noms en anglais"), francais, noms, autres)
                break
            except ValueError as exc:
                if essai == 2:
                    raise
                pourquoi = "\n\nYour previous answer could not be used (%s) Try again." % exc
        plans = video_h3.plans_aux_noms(plans, table, noms)
        note["noms"] = table
    restes = regles.en_francais(plans[k], noms)
    if restes:
        # Revue dsh3-14 : les cases du tableau où reste du français sont traduites avec le texte et l'ambiance
        # (sans elles, un reste dans le tableau seul donnait un 502 assuré après un appel au chat).
        gardes = list(noms) + video_h3.noms_des_elements(plans[k])
        payload = {c: plans[k].get(c, "") for c in ("image_paroles", "ambiance")}
        elements = list(plans[k].get("elements") or [])
        for i, e in enumerate(elements):
            champs = [c for c in video_h3.TABLEAU_CHAMPS if c != "nom"] if isinstance(e, dict) else []
            if champs and video_h3.reste_du_francais(" ".join(str(e.get(c, "")) for c in video_h3.TABLEAU_CHAMPS),
                                                      noms):
                payload.update({"e%d_%s" % (i, c): str(e.get(c) or "") for c in champs if e.get(c)})
        cles = tuple(payload)
        traduit = video_h3.lire_traduction(await _chat_du_studio(
            video_h3.consigne_traduction(payload, gardes, cles)), payload, gardes, cles)
        elements = [dict(e, **{c: traduit["e%d_%s" % (i, c)] for c in video_h3.TABLEAU_CHAMPS
                               if "e%d_%s" % (i, c) in traduit}) if isinstance(e, dict) else e
                    for i, e in enumerate(elements)]
        plans = list(plans)
        plans[k] = dict(plans[k], image_paroles=traduit["image_paroles"], ambiance=traduit["ambiance"],
                        **({"elements": elements} if "elements" in plans[k] else {}))
        note["cases"] = restes
        restes = regles.en_francais(plans[k], noms)
        if restes:
            raise ValueError("Reste du français dans %s du plan %d : rien n'est tourné." % (", ".join(restes), k + 1))
    return plans, note


async def _corriger_plan(plans: list, k: int, fautes: list, noms=()) -> tuple:
    """(texte, note) : le texte du plan k réécrit par le chat d'après les fautes dont il est la cause
    (video_h3.consigne_correction, les autres plans donnés pour la continuité) ; si la correction ne tient pas
    (video_h3.lire_correction) ou que le chat refuse, le texte d'origine, et la note dit pourquoi."""
    retours = "\n".join("Shot %d: %s" % (k + 1, " ".join(f.split())[:200]) for f in fautes[:DEFAUTS_PAR_PLAN])
    try:
        nouveaux = video_h3.lire_correction(await _chat_du_studio(
            video_h3.consigne_correction(plans, retours, _histoire(plans), noms), "la correction du plan",
            modele=MODELE_CORRECTION), plans)
    except (ValueError, KeyError, HTTPException) as exc:
        return plans[k]["image_paroles"], {"retours": retours, "erreur": str(getattr(exc, "detail", exc))[:300]}
    return nouveaux[k]["image_paroles"], {"retours": retours}


async def _developper_plan(plan: dict, depart: bytes, fiches) -> tuple:
    """(texte, note) : le texte du plan développé par le chat d'après son image de départ ; s'il ne
    tient pas (video_h3.lire_developpe) ou que le chat refuse, le texte d'origine, et la note dit pourquoi."""
    original = str(plan.get("image_paroles") or "")
    # Les fiches que le texte nomme : les personnes, puis les autres (objet, pose, décor), nommées exactement elles
    # aussi, comme les noms du tableau `elements` (W2b, propriétaire, 09/10).
    noms, objets = [], []
    for fid in fiches or []:
        try:
            fiche = video_h3.fiche_lire(fid)
        except ValueError:
            continue
        if re.search(r"(?<!\w)" + re.escape(fiche["nom"]) + r"(?!\w)", original):
            (objets if video_h3.fiche_est_objet(fiche) else noms).append(fiche["nom"])
    duree = (plan.get("longueur") or video_h3.LONGUEUR_PAR_DEFAUT) / video_h3.IMAGES_PAR_SECONDE
    # Deux demandes (05/10, propriétaire : « hard code studio pour éviter ces bugs ») : un texte de
    # ~100 mots parti tel quel laisse H3 inventer le cadrage (jalon 0 bis, clip 10) ; la seconde
    # demande dit pourquoi la première n'a pas tenu.
    consigne, pourquoi = video_h3.consigne_developpe(plan, noms, duree, objets), ""
    for _ in range(2):
        try:
            texte = video_h3.lire_developpe(await _chat_du_studio(
                consigne + (("\n\nYour previous answer was refused: " + pourquoi) if pourquoi else ""),
                "le développement du texte d'un plan", images=[_data_url(depart)], modele=video_h3.MODELE_JUGE),
                original, noms + objets, video_h3.noms_des_elements(plan))
            return texte, "%d mots" % len(texte.split())
        except (HTTPException, ValueError) as exc:
            pourquoi = str(getattr(exc, "detail", exc))[:200]
    log.warning("texte du plan non développé (%s), il part tel quel", pourquoi)
    return original, "texte d'origine : " + pourquoi


async def _coupes_du_maitre(film: bytes) -> tuple:
    """(coupes franches, changements plus faibles) d'un clip maître ; les seconds ne comptent que
    près d'une coupe demandée (video_h3.COUPE_SEUIL_ATTENDUE)."""
    fortes = await asyncio.to_thread(montage.coupes_vues, film)
    faibles = await asyncio.to_thread(montage.coupes_vues, film, video_h3.COUPE_SEUIL_ATTENDUE)
    return fortes, faibles


# « Le robot perdu », 04/10, troisième dépliage : deux plans gardent le Pixel cube du maître sur un 503
# passager de Google, et le plan 6 n'a pas eu assez de deux dessins.
RETOUCHE_ESSAIS = 3
RETOUCHE_REDEMANDES_S = (20, 60)   # un refus passager (429, 5xx) est redemandé après ces attentes
_PASSAGER = re.compile(r"HTTP (429|5\d\d)")
# Propriétaire, 04/10 : « ajoute Qwen comme deuxième retouche ». Essai du même jour (plans 3, 4, 7) :
# Qwen-Image 2.1 rend Pixel juste et à sa taille là où Google le laissait faux ; il a aussi retiré la
# capsule et recadré Leila. Les deux moteurs alternent donc, et le juge garde le dessin le moins fautif.
RETOUCHE_MOTEURS = ("google", "qwen", "google")


async def _retouche_qwen(jid: str, image: bytes, nommes: list, a_eviter: list, etats: str = "") -> bytes:
    """L'image redessinée par Qwen-Image 2.1 sur une carte Modal (retouche_qwen), d'après la première
    photo et la planche de chaque fiche ; sur la carte d'ici pour un film tourné ici (_QWEN_OU).
    HTTPException si Modal manque, refuse ou ne rend rien."""
    ici = _QWEN_OU.get() == "maison"
    if not jid or not (ici or modal_configured()):
        raise HTTPException(503, "Modal n'est pas branché : pas de retouche Qwen.")
    personnages, refs = [], []
    for fid in nommes:
        f = video_h3.fiche_lire(fid)
        angle = next((a for a in video_h3.ANGLES if a in f["images"]), None)
        urls = [u for u in ((video_h3.fiche_image_data_url(fid, angle) if angle else None),
                            video_h3.fiche_planche_data_url(fid)) if u]
        if urls:
            personnages.append((f["nom"], len(urls)))
            refs += [base64.b64decode(u.split(",", 1)[1]) for u in urls]
    code = retouche_qwen.construire_script(image, refs, retouche_qwen.consigne(personnages, a_eviter, etats),
                                           maison=ici)
    if ici:
        # un travail à lui (`jid` est celui du dépliage, dont la fiche ne doit pas être réécrite)
        return await _qwen_ici(code, "La retouche Qwen")
    try:
        budget_modal.verifier("video", retouche_qwen.GPU, retouche_qwen.DUREE_MAX_S, retouche_qwen.MEMOIRE_MB,
                              quoi="La retouche Qwen", coeurs=retouche_qwen.COEURS)
    except budget_modal.BudgetDepasse as exc:
        raise HTTPException(429, str(exc)) from exc
    debut = time.time()
    try:
        res = await asyncio.to_thread(
            modal_execute, jid, code, True, True, gpu_type=retouche_qwen.GPU, timeout_s=retouche_qwen.DUREE_MAX_S,
            memory_mb=retouche_qwen.MEMOIRE_MB, coeurs=retouche_qwen.COEURS, paquets=retouche_qwen.PAQUETS,
            apt=video_h3.APT, commandes=video_h3.commandes(), volume=video_h3.VOLUME,
            point_de_montage=video_h3.POINT_DE_MONTAGE, usage=None)   # compté ici, sur « video »
    except BackendUnavailable as exc:
        raise HTTPException(503, "Retouche Qwen : %s" % str(exc)[:300]) from exc
    finally:
        budget_modal.consommer("video", retouche_qwen.GPU, time.time() - debut, retouche_qwen.MEMOIRE_MB,
                               coeurs=retouche_qwen.COEURS, cle=jid)
    sortie = next((a for a in res.get("artifacts") or []
                   if str(a.get("name", "")).endswith("retouche.png") and not a.get("skipped")), None)
    if res.get("exit_code") != 0 or not sortie:
        raise HTTPException(502, retouche_qwen.phrase_d_echec(res.get("stderr", "")) or
                            "La retouche Qwen n'a rien rendu : %s" % str(res.get("stderr") or "")[-200:])
    return (JOBS / jid / "modal-output" / sortie["name"]).read_bytes()


async def _retouche_google(demande: dict) -> bytes:
    for attente in RETOUCHE_REDEMANDES_S + (None,):
        try:
            rendu = await _image_du_studio(demande)
            return base64.b64decode(rendu.split(",", 1)[-1])
        except HTTPException as exc:
            if attente is None or not _PASSAGER.search(str(exc.detail)):
                raise
            await asyncio.sleep(attente)


async def _retoucher_depart(image: bytes, commun: dict, plan: dict, definition: str,
                            remarques: list = (), jid: str = "", faux: Optional[list] = None) -> tuple:
    """L'image du maître d'où part un plan déplié, redessinée par l'image du Studio d'après les
    fiches des personnages que le plan nomme — toutes leurs vues et leur planche multivue
    (CONSIGNE_RETOUCHE) : (image, ce qui s'est passé). Propriétaire, 04/10 : « reconstruire les
    images intermédiaires avec les multiview et la remarque des reviewers » : les défauts que le
    juge a vus dans le maître sont à éviter dès le premier dessin ; un juge compare ensuite la
    retouche au maître et aux photos, et ses fautes repartent au dessin suivant (RETOUCHE_ESSAIS).
    Les dessins alternent l'image du Studio et Qwen (RETOUCHE_MOTEURS) ; un moteur qui refuse n'est
    plus redemandé, le dessin aux moins de personnages faux, puis aux moins de fautes, est gardé ; `faux`
    reçoit les noms des personnages restés faux dans ce dessin. Tout refusé : l'image du maître, et le dit."""
    ids = [f for f in (commun.get("fiches") or [commun.get("fiche")]) if f]
    # Le texte ou les éléments (le maître garde ses plans traduits, film d151 : video_h3.nomme_la_fiche).
    nommes = [f for f in ids if video_h3.nomme_la_fiche(plan, video_h3.fiche_lire(f)["nom"])]
    if not nommes:
        return image, "aucun personnage nommé : image du maître"
    a_eviter = [str(r) for r in remarques if r][:video_h3.A_EVITER_MAX]
    # L'état de départ de chaque élément du plan (son tableau) : l'instant de l'image, pas l'action.
    etats = video_h3.etats_au_debut(plan)
    noms, photos = _photos_des_fiches(nommes)
    meilleur, refus = None, {}   # meilleur : (fautes, octets, moteur, tour)
    try:
        did = video_h3.depart_poser(base64.b64encode(image).decode())
    except ValueError as exc:
        return image, "image du maître gardée : %s" % str(exc)[:200]
    for tour, moteur in enumerate(RETOUCHE_MOTEURS[:RETOUCHE_ESSAIS]):
        if moteur in refus:
            continue
        try:
            if moteur == "qwen":
                brut = await _retouche_qwen(jid, image, nommes, a_eviter, etats)
            else:
                # Les noms seuls, pas l'action : « Le robot perdu », 04/10, plan 1, le texte (« la capsule
                # tombe ») a fait dessiner la capsule déjà au sol et Leila la regardant.
                demande, _texte = video_h3.demande_image(
                    video_h3.TEXTE_RETOUCHE % ", ".join(noms) + (video_h3.ETATS_RETOUCHE % etats if etats else ""),
                    fiches=nommes, retouche=did, a_eviter=a_eviter)
                brut = await _retouche_google(demande)
            octets = montage.recadrer_image(brut, *video_h3.DEFINITIONS[definition])
        except (HTTPException, ValueError) as exc:
            refus[moteur] = str(getattr(exc, "detail", exc))[:200]
            continue
        par = "par Qwen" if moteur == "qwen" else "par l'image du Studio"
        try:
            fautes, mal = video_h3.lire_retouche(await _chat_du_studio(
                video_h3.consigne_retouche(noms, etats), "le contrôle de la retouche",
                images=[_data_url(image), _data_url(octets)] + list(photos), modele=video_h3.MODELE_JUGE), noms)
        except (ValueError, HTTPException) as exc:
            return octets, "retouchée %s (%d fiches), contrôle muet : %s" % (
                par, len(nommes), str(getattr(exc, "detail", exc))[:150])
        if not fautes:
            return octets, "retouchée %s (%d fiches), contrôle ok au dessin %d" % (par, len(nommes), tour + 1)
        # Un personnage faux (absent, doublé, remplacé) pèse plus que toutes les autres fautes : essais D et E
        # du plan 6, 04/10, Pixel remplacé par une fille gardé à égalité de fautes, et H3 a fait deux Leila.
        if meilleur is None or (len(mal), len(fautes)) < (len(meilleur[4]), len(meilleur[0])):
            meilleur = (fautes, octets, par, tour, mal)
        a_eviter = fautes[:video_h3.A_EVITER_MAX]
    if meilleur:
        fautes, octets, par, tour, mal = meilleur
        if faux is not None:
            faux.extend(mal)
        return octets, "retouchée %s (%d fiches, dessin %d), fautes restantes : %s%s" % (
            par, len(nommes), tour + 1, " ; ".join(fautes)[:300],
            (" ; resté faux : %s" % ", ".join(mal)) if mal else "")
    return image, "image du maître gardée : %s" % " ; ".join("%s : %s" % m for m in refus.items())[:300]


# --- Le film automatique (03/10) : d'un texte simple au film fini (film_auto.py) ---------
DOSSIER_FILMS_AUTO = budget_modal.CONFIG_DIR / "h3-films-auto"
# Le fil appelle les routes du Studio comme la page : ce service-ci, dans son conteneur.
STUDIO_ICI = os.getenv("STUDIO_SELF_URL", "http://127.0.0.1:8000")
FILM_AUTO_DELAI_S = 1800.0   # une route du maître fait image, règles et traduction avant de rendre


def _film_auto_appel(methode: str, chemin: str, corps=None) -> tuple:
    with httpx.Client(timeout=httpx.Timeout(FILM_AUTO_DELAI_S, connect=15.0)) as c:
        r = c.request(methode, STUDIO_ICI + chemin, json=corps, headers={"Authorization": "Bearer " + KEY})
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, {"detail": r.text[:600]}


def _film_auto_chat(consigne: str) -> str:
    return asyncio.run(_chat_du_studio(consigne, "le film automatique"))


def _film_auto_lire(fid: str) -> dict:
    if not re.fullmatch(r"[0-9a-f]{32}", fid or ""):
        raise HTTPException(404, "Film inconnu.")
    try:
        return json.loads((DOSSIER_FILMS_AUTO / (fid + ".json")).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(404, "Film inconnu.") from exc


# Les fils des films qui se déroulent dans ce processus. « Le robot perdu », 04/10 : une reconstruction a
# coupé le film, resté « en cours » dans son fichier ; sa reprise était refusée sans fin.
_FILMS_AUTO_FILS: dict = {}


def _film_auto_lancer(etat: dict) -> dict:
    film_auto.drapeau_arret(DOSSIER_FILMS_AUTO, etat["id"]).unlink(missing_ok=True)  # une reprise repart
    film = film_auto.Film(etat, DOSSIER_FILMS_AUTO, _film_auto_appel, _film_auto_chat)
    film.ecrire()
    fil = threading.Thread(target=film.derouler, daemon=True)
    _FILMS_AUTO_FILS[etat["id"]] = fil
    fil.start()
    return etat


@app.post("/video-h3/film/auto")
async def video_h3_film_auto(request: Request, authorization: Optional[str] = Header(default=None)):
    """{histoire, titre?, essai?, duree_s?, chemin?} : le film se fait seul, du texte au film 4K avec musique.
    `chemin` « plans » (défaut d'un film neuf, FILM AUTO v2) : un clip par plan, tourné seul ; « maitre » : le clip
    maître déplié. `essai` : l'essai à blanc, deux plans courts en 480p, sans 4K ni musique.
    {depuis: film, etape, routage?, ou?} : un nouveau film repris de cette étape d'un film fait (film_auto.reprendre_de).
    `duree_s` au-delà de 15 : le film en séquences de 15 s, une par clip (120 s au plus), par le maître ; sans
    `chemin`, un tel film prend le maître, comme avant le 12/10. `ou` (13/10) : maison (défaut) ou modal, pour tous
    les clips H3 et les images de départ Qwen du film ; une reprise sans lui garde celui du film repris."""
    _h3_ou_404()
    auth(authorization)
    _garde_licence_h3()
    corps = await request.json()
    try:
        if corps.get("depuis"):
            # itération MVP (08/10) : {depuis: film, etape} repart de cette étape du film, sans refaire l'avant
            source = _film_auto_lire(str(corps["depuis"]))
            etat = film_auto.reprendre_de(source, str(corps.get("etape") or ""),
                                          routage=corps["routage"] is True if "routage" in corps else None,
                                          ou=corps["ou"] if "ou" in corps else None)
        else:
            # FILM AUTO v2 (propriétaire, 12/10) : un film neuf tourne un clip par plan ; `chemin: "maitre"` garde le
            # clip maître (et ses séquences, `duree_s`). Revue dsh3-14 : un appel d'avant, sans `chemin` et de plus
            # de 15 s, reste un film en séquences (le chemin « plans » le refuserait).
            chemin = corps.get("chemin")
            if not chemin:
                try:
                    longue = float(corps.get("duree_s") or 0) > film_auto.SEQUENCE_S
                except (TypeError, ValueError):
                    longue = False   # nouvel_etat dit pourquoi la durée est illisible
                chemin = "maitre" if longue else "plans"
            etat = film_auto.nouvel_etat(corps.get("histoire"), corps.get("titre") or "", corps.get("essai") is True,
                                         corps.get("duree_s") or 0, routage=corps.get("routage") is True,
                                         chemin=str(chemin), ou=corps.get("ou") or "maison")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return _film_auto_lancer(etat)


@app.get("/video-h3/film/auto/{fid}")
def video_h3_film_auto_etat(fid: str, authorization: Optional[str] = Header(default=None)):
    """L'état du film, et `journal_replie` : le journal à lire, les lignes copiées du film source pliées en une."""
    _h3_ou_404()
    auth(authorization)
    etat = _film_auto_lire(fid)
    return dict(etat, journal_replie=film_auto.journal_replie(etat.get("journal")))


@app.post("/video-h3/film/auto/{fid}/reprendre")
async def video_h3_film_auto_reprendre(fid: str, request: Request,
                                       authorization: Optional[str] = Header(default=None)):
    """Reprend un film arrêté à l'étape où il s'est arrêté ; les étapes faites sont gardées.
    {depuis: étape} : cette étape et les suivantes sont refaites (« Le robot perdu », 04/10 : le
    montage refait pour couper le son des clips parlants, les plans dépliés gardés). {ou: maison|modal} (13/10) :
    la suite du film tourne là (film_auto.changer_ou, ligne « ou_change » au journal)."""
    _h3_ou_404()
    auth(authorization)
    etat = _film_auto_lire(fid)
    fil = _FILMS_AUTO_FILS.get(fid)
    if etat.get("statut") == "en cours" and fil is not None and fil.is_alive():
        raise HTTPException(409, "Ce film est déjà en cours.")
    try:
        corps = await request.json()
    except ValueError:
        corps = {}
    if isinstance(corps, dict) and "ou" in corps:
        try:
            film_auto.changer_ou(etat, corps["ou"])
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    depuis = (corps or {}).get("depuis") if isinstance(corps, dict) else None
    if depuis:
        etapes = list(film_auto.Film(etat, DOSSIER_FILMS_AUTO, _film_auto_appel, _film_auto_chat).etapes())
        if depuis not in etapes:
            raise HTTPException(400, "Étape inconnue : %s." % ", ".join(etapes))
        film_auto.refaire_depuis(etat, etapes, depuis)
    etat.update(statut="en cours", erreur="")
    return _film_auto_lancer(etat)


@app.post("/video-h3/film/auto/{fid}/clip")
async def video_h3_film_auto_clip(fid: str, request: Request, authorization: Optional[str] = Header(default=None)):
    """{plan, job} : l'essai que le propriétaire garde pour ce plan, parmi ceux tournés pour lui ; vaut au
    prochain montage (reprendre depuis « montage »). Propriétaire, 04/10 (« Le robot perdu ») : « prends
    l'essai 2 du plan 4 » — à égalité de défauts, le film gardait le premier, un double de Leila."""
    _h3_ou_404()
    auth(authorization)
    etat = _film_auto_lire(fid)
    fil = _FILMS_AUTO_FILS.get(fid)
    if fil is not None and fil.is_alive():
        raise HTTPException(409, "Ce film est en cours : choisissez le clip une fois le film arrêté ou fini.")
    corps = await request.json()
    plan, job = corps.get("plan"), corps.get("job")
    clips = etat.get("clips") or []
    if not isinstance(plan, int) or not 1 <= plan <= len(clips):
        raise HTTPException(400, "Numéro de plan illisible.")
    essais = {j.get("job"): j for j in etat.get("journal") or []
              if j.get("etape") in ("clip", "clip_rejoue") and j.get("plan") == plan}
    if job not in essais:
        raise HTTPException(400, "Ce clip n'est pas un essai du plan %d de ce film." % plan)
    # Revue dsh3-14 : dans le film des plans, une suite est tournée depuis le clip gardé du plan d'avant ; changer
    # cette prise la laisserait partir d'une image que le film ne montre plus.
    if (etat.get("chemin") == "plans" and plan < len(clips) and clips[plan].get("suite")
            and job != clips[plan - 1].get("job")):
        raise HTTPException(409, "Le plan %d part de l'autre prise du plan %d : reprenez le film depuis « plans »."
                            % (plan + 1, plan))
    clips[plan - 1].update(job=job, verdict=essais[job].get("verdict"), defauts=essais[job].get("defauts") or [],
                           choisi=True)
    film_auto.Film(etat, DOSSIER_FILMS_AUTO, _film_auto_appel, _film_auto_chat).ecrire()
    return etat


@app.post("/video-h3/film/auto/{fid}/maitre")
async def video_h3_film_auto_maitre(fid: str, request: Request, authorization: Optional[str] = Header(default=None)):
    """{job} : le clip maître que le propriétaire veut voir déplié, parmi les essais tournés ; vaut à la
    reprise d'un film arrêté. Propriétaire, 04/10 (« Le robot perdu ») : « prends l'essai 2 si égalité »."""
    _h3_ou_404()
    auth(authorization)
    etat = _film_auto_lire(fid)
    fil = _FILMS_AUTO_FILS.get(fid)
    if fil is not None and fil.is_alive():
        raise HTTPException(409, "Ce film est en cours : choisissez le clip maître une fois le film arrêté.")
    if "deplier" in etat.get("faites", []):
        raise HTTPException(409, "Ce film a déjà déplié son clip maître.")
    job = (await request.json()).get("job")
    if job not in [m.get("job") for m in etat.get("maitres") or []]:
        raise HTTPException(400, "Ce clip maître n'est pas un essai de ce film.")
    etat["maitre_choisi"] = job
    film_auto.Film(etat, DOSSIER_FILMS_AUTO, _film_auto_appel, _film_auto_chat).ecrire()
    return etat


@app.post("/video-h3/film/auto/{fid}/arreter")
def video_h3_film_auto_arreter(fid: str, authorization: Optional[str] = Header(default=None)):
    """Arrête un film en cours avant son prochain travail ou sa prochaine étape (statut « arrete », erreur
    film_auto.ARRET_DEMANDE) ; le travail en cours finit seul. Le film se reprend ensuite par /reprendre.
    dsh3-14, 08/10 : d151 tournait Qwen chez Modal sans moyen de l'arrêter proprement."""
    _h3_ou_404()
    auth(authorization)
    etat = _film_auto_lire(fid)
    fil = _FILMS_AUTO_FILS.get(fid)
    if etat.get("statut") != "en cours" or fil is None or not fil.is_alive():
        raise HTTPException(409, "Ce film n'est pas en cours.")
    film_auto.drapeau_arret(DOSSIER_FILMS_AUTO, fid).touch()
    return {"id": fid, "arret_demande": True}


# --- Le tour 360° d'un décor (06/10) : photo -> panorama -> cartes -> tronçons H3 -> montage (tour360.py) ---------
_TOURS_360_FILS: dict = {}


def _tour360_chat(consigne: str, images: list, modele: str = "free-ai-auto") -> str:
    try:
        return asyncio.run(_chat_du_studio(consigne, "le tour 360°", images=images, modele=modele))
    except HTTPException as exc:
        raise tour360.Arret("Chat du Studio : %s" % exc.detail) from exc


def _tour360_relecteur(consigne: str, images: list) -> str:
    """Le relecteur du plan sur le modèle fort du routeur (propriétaire, 06/10 : « ok for 1 ») ; le plan proposé
    reste sur free-ai-auto. Le routeur passe au secours de lui-même quand Max est en pause."""
    return _tour360_chat(consigne, images, MODELE_CORRECTION)


def _tour360_modal(jid: str, code: str, quoi: str, gpu: str, duree_s: int, memoire_mb: int, coeurs: float) -> dict:
    """Un script du tour (tour360_pano.py) sur une carte Modal, compté sur « video » : {nom: octets} rendus."""
    if not modal_configured():
        raise tour360.Arret("%s se calcule chez Modal, qui n'est pas configuré ici." % quoi)
    try:
        budget_modal.verifier("video", gpu, duree_s, memoire_mb, quoi=quoi + " du tour 360°", coeurs=coeurs)
    except budget_modal.BudgetDepasse as exc:
        raise tour360.Arret(str(exc)) from exc
    debut = time.time()
    try:
        res = modal_execute(jid, code, True, True, gpu_type=gpu, timeout_s=duree_s,
                            memory_mb=memoire_mb, coeurs=coeurs, paquets=tour360.PAQUETS,
                            apt=video_h3.APT, commandes=tour360.commandes(), volume=video_h3.VOLUME,
                            point_de_montage=video_h3.POINT_DE_MONTAGE, usage=None)
    except BackendUnavailable as exc:
        raise tour360.Arret("%s : %s" % (quoi, str(exc)[:300])) from exc
    finally:
        budget_modal.consommer("video", gpu, time.time() - debut, memoire_mb, coeurs=coeurs, cle=jid)
    if res.get("exit_code") != 0:
        raise tour360.Arret(tour360.phrase_d_echec(res.get("stderr", "")) or
                            "%s a échoué : %s" % (quoi, str(res.get("stderr") or "")[-300:]))
    fichiers = {}
    for a in res.get("artifacts") or []:
        chemin = JOBS / jid / "modal-output" / str(a.get("name", ""))
        if not a.get("skipped") and chemin.is_file():
            # le ramassage Modal range « 0000-vue.png » (rang, puis « / » devenu « __ ») : le tour lit « vue.png »
            # (v8, 08/10 : KeyError 'vue.png', le tour chez Modal n'avait jamais pu lire sa vue)
            fichiers[re.sub(r"^\d{4}-", "", chemin.name).replace("__", "/")] = chemin.read_bytes()
    return fichiers


def _tour360_panorama(photo: bytes, texte: str, graine: int, pas: int, **plan) -> dict:
    """Le panorama, les images clés (et les cartes du plan) sur une carte Modal (tour360_pano.py)."""
    return _tour360_modal("tour360-" + uuid.uuid4().hex[:12],
                          tour360.construire_script(photo, texte, graine, pas, **plan), "Le panorama",
                          tour360.GPU, tour360.DUREE_MAX_S, tour360.MEMOIRE_MB, tour360.COEURS)


def _tour360_mesure(photo: bytes, ou: str) -> dict:
    """PLAN 21.6 étape 1 : MoGe mesure la pièce. Ici (« ou » = maison) : la file de la carte de cet ordinateur,
    poids sur /poids, gratuit ; sinon une L4 chez Modal."""
    jid = "tour360-mesure-" + uuid.uuid4().hex[:12]
    if ou != "maison":
        return _tour360_modal(jid, tour360.construire_mesure(photo), "La mesure de la pièce", tour360.GPU_MESURE,
                              tour360.DUREE_MESURE_S, tour360.MEMOIRE_MESURE_MB, tour360.COEURS_MESURE)
    sortie = _tour360_ici(jid, tour360.construire_mesure(photo, maison=True), "La mesure de la pièce",
                          "Tour 360° : mesure de la pièce")
    return {n: o for n, o in sortie.items() if n.endswith(".json")}


def _tour360_ici(jid: str, script: str, quoi: str, titre: str) -> dict:
    """Un script du tour (tour360_pano.py) sur la carte de cet ordinateur, à son tour dans sa file : {nom: octets}."""
    write_job(jid, {"id": jid, "provider": "maison", "title": "Free AI Studio " + titre, "gpu": True,
                    "internet": False, "status": "queued", "created_at": time.time(), "artifacts": [],
                    "machine": "comfy", "attente_carte": True, "provider_effective": "maison",
                    "attente_motif": "En file pour la carte de cet ordinateur.", "titre": titre})
    if not attendre_la_carte(jid):
        raise tour360.Arret("%s a été annulée." % quoi)
    try:
        res = maison_execute(jid, script, secondes=tour360.DUREE_MESURE_S, url=WORKER_COMFY_URL)
        finish_execution(jid, "maison", res)
    except BackendUnavailable as exc:
        terminer_en_echec(jid, str(exc)[:1000])
        raise tour360.Arret("%s : %s" % (quoi, str(exc)[:300])) from exc
    finally:
        file_carte.rendre(jid)
    if res.get("exit_code") != 0:
        raise tour360.Arret(tour360.phrase_d_echec(res.get("stderr", "")) or
                            "%s a échoué : %s" % (quoi, str(res.get("stderr") or "")[-300:]))
    sortie = JOBS / jid / "output"
    return {p.name: p.read_bytes() for p in sortie.iterdir() if p.is_file() and not p.is_symlink()}


def _tour360_local(jid: str, script: str, quoi: str, duree_s: int = None) -> dict:
    """Un script du tour sans carte (NumPy et Pillow seuls) dans un processus du Studio : {nom: octets} rendus.
    08/10 : « coller » a pris 18 min chez Modal sur 4 cœurs pour un panorama de 13 Mo ; ici, quelques secondes."""
    import sys   # ici et non en tête : PLAN.md renvoie à des numéros de ligne de ce fichier
    duree_s = duree_s or tour360.DUREE_MESURE_S
    dossier = JOBS / jid
    sortie = dossier / "output"
    sortie.mkdir(parents=True, exist_ok=True)
    fichier = dossier / "script.py"
    fichier.write_text(script, encoding="utf-8")
    try:
        try:
            res = subprocess.run([sys.executable, str(fichier)], cwd=str(dossier), capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=duree_s,
                                 env=dict(os.environ, FREE_AI_OUTPUT_DIR=str(sortie), PYTHONIOENCODING="utf-8"))
        except subprocess.TimeoutExpired as exc:
            raise tour360.Arret("%s n'était pas fini après %d s." % (quoi, duree_s)) from exc
        if res.returncode != 0:
            raise tour360.Arret(tour360.phrase_d_echec(res.stderr) or
                                "%s a échoué : %s" % (quoi, (res.stderr or "")[-300:]))
        return {p.relative_to(sortie).as_posix(): p.read_bytes() for p in sorted(sortie.rglob("*"))
                if p.is_file() and not p.is_symlink()}
    finally:
        shutil.rmtree(dossier, ignore_errors=True)   # le script porte le panorama en base64 : rien n'est gardé


def _tour360_peindre(ou: str):
    """`peindre` du tour (07/10) : la vue du panorama au cap du personnage (script « vue »), le personnage ajouté
    par l'image du Studio, puis seul ce qui a changé recollé dans le panorama (script « coller »)."""
    def calcul(script: str, quoi: str) -> dict:
        # « vue » et « coller » : NumPy seul, sans poids ; ni carte louée ni file de la carte, quel que soit `ou` (08/10)
        return _tour360_local("tour360-personnage-" + uuid.uuid4().hex[:12], script, quoi)

    def qwen(vue: bytes, images: list, texte: str, boite, graine: int) -> bytes:
        """Le personnage peint par Qwen-Image 2.1 sous le masque `boite` de la vue (tour360.boite_personne)."""
        jid = "tour360-personnage-qwen-" + uuid.uuid4().hex[:12]
        masque = retouche_qwen.masque_rectangle(tour360.VUE_L, tour360.VUE_H, boite)
        # recadré autour du masque puis recollé : à 10 m le personnage fait 200 px de haut, peint sans tête (08/10)
        code = retouche_qwen.construire_script(vue, images, texte, graine, masque=masque, maison=ou == "maison",
                                               recadre=retouche_qwen.recadrage(boite, tour360.VUE_L, tour360.VUE_H))
        if ou == "maison":
            sortie = _tour360_ici(jid, code, "Le personnage peint par Qwen", "Tour 360° : personnage peint (Qwen)")
        else:
            sortie = _tour360_modal(jid, code, "Le personnage peint par Qwen", retouche_qwen.GPU,
                                    retouche_qwen.DUREE_MAX_S, retouche_qwen.MEMOIRE_MB, retouche_qwen.COEURS)
        if "retouche.png" not in sortie:
            raise ValueError("Qwen n'a rendu aucune image.")
        return sortie["retouche.png"]

    def peindre(pano: bytes, cap: float, fx: float, texte: str, images: list, boite=None, graine: int = 11) -> tuple:
        vue = calcul(tour360.construire_incrustation("vue", pano, cap, fx), "La vue du personnage")["vue.png"]
        zone = None
        if boite is not None:
            zone = retouche_qwen.masque_rectangle(tour360.VUE_L, tour360.VUE_H, boite)
            try:
                peinte = qwen(vue, images, texte, boite, graine)
            except tour360.Arret as exc:
                raise ValueError(str(exc)) from exc
        else:
            try:
                image = asyncio.run(_image_du_studio({
                    "prompt": texte, "n": 1, "size": video_h3.TAILLE_IMAGE_DEMANDEE,
                    "image_reference": [video_h3._data_url(base64.b64encode(b).decode()) for b in [vue] + images]}))
            except HTTPException as exc:
                raise ValueError(str(exc.detail)) from exc
            peinte = base64.b64decode(image.split(",", 1)[1])
        # la zone peinte par Qwen revient entière ; l'image du Studio, sans masque, est devinée par l'écart
        sortie = calcul(tour360.construire_incrustation("coller", pano, cap, fx, peinte, zone),
                        "Le personnage dans le panorama")
        # la vue avant et après, pour que le tour fasse juger ce qui a changé (tour360.verdict_peinture)
        return sortie["pano.png"], dict(json.loads(sortie["ajout.json"]), avant=vue, apres=peinte)

    def gros_plan(pano: bytes, cap: float, fx: float, boite, texte: str, images: list, graine: int,
                  mode: str = "retouche"):
        """Le gros plan d'une coupe (tour360.Tour._gros_plan) : la vue de ce cap recadrée sur le haut du corps de la
        personne (boîte `boite`), la pièce floutée, puis la personne repeinte de près par Qwen avec ses photos sous
        un masque à sa largeur, à la taille des vues du tour. Sans masque, Qwen ajoutait la personne des photos à
        côté de celle, floue, de la vue : deux fois elle, aux deux essais de v15 (08/10)."""
        import io               # ici et non en tête : PLAN.md renvoie à des numéros de ligne de ce fichier
        from PIL import Image, ImageFilter
        vue = calcul(tour360.construire_incrustation("vue", pano, cap, fx), "La vue du gros plan")["vue.png"]
        cadre, masque = tour360.cadre_gros_plan(boite)
        tampon = io.BytesIO()
        Image.open(io.BytesIO(vue)).convert("RGB").crop(cadre).resize(
            (tour360.VUE_L, tour360.VUE_H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(tour360.FLOU_GROS_PLAN)).save(
            tampon, "PNG")
        jid = "tour360-gros-plan-qwen-" + uuid.uuid4().hex[:12]
        code = retouche_qwen.construire_script(
            tampon.getvalue(), images, texte, graine, maison=ou == "maison",
            # "references" : sans masque, la pièce vide (tour360.texte_gros_plan_refs)
            masque=None if mode == "references" else retouche_qwen.masque_rectangle(
                tour360.VUE_L, tour360.VUE_H, masque))
        try:
            if ou == "maison":
                sortie = _tour360_ici(jid, code, "Le gros plan par Qwen", "Tour 360° : gros plan (Qwen)")
            else:
                sortie = _tour360_modal(jid, code, "Le gros plan par Qwen", retouche_qwen.GPU,
                                        retouche_qwen.DUREE_MAX_S, retouche_qwen.MEMOIRE_MB, retouche_qwen.COEURS)
        except tour360.Arret as exc:
            raise ValueError(str(exc)) from exc
        if "retouche.png" not in sortie:
            raise ValueError("Qwen n'a rendu aucun gros plan.")
        net = io.BytesIO()
        Image.open(io.BytesIO(sortie["retouche.png"])).convert("RGB").resize(
            (tour360.VUE_L, tour360.VUE_H), Image.LANCZOS).save(net, "PNG")
        if mode != "references":
            return net.getvalue()
        # sans masque, Qwen redessine toute la pièce : la personne et ce qu'elle tient sur la pièce floue, avant le
        # juge (tour360_composite.recollage, torch : un travail, comme le décor exact) ; (png, rapport) au journal.
        # Recollage en échec : l'image de Qwen, nette, va au juge (le gros plan déjà payé n'est pas refait) ; torch ou
        # les poids absents ne se relancent pas aux essais suivants (recollage_impossible).
        if recollage_impossible:
            return net.getvalue(), {"recolle": False, "raison": recollage_impossible[0], "saute": True}
        jid = "tour360-gros-plan-recolle-" + uuid.uuid4().hex[:12]
        code = tour360.construire_recollage(net.getvalue(), tampon.getvalue(), maison=ou == "maison")
        try:
            if ou == "maison":
                sortie = _tour360_ici(jid, code, "Le recollage du gros plan", "Tour 360° : gros plan (recollage)")
            else:
                sortie = _tour360_modal(jid, code, "Le recollage du gros plan", tour360.GPU_COMPOSITE,
                                        tour360.DUREE_MESURE_S, tour360.MEMOIRE_COMPOSITE_MB, tour360.COEURS_COMPOSITE)
        except tour360.Arret as exc:
            if str(exc) in tour360.tc.phrases_durables():
                recollage_impossible.append(str(exc))
            return net.getvalue(), {"recolle": False, "raison": str(exc)}
        if "recolle.json" not in sortie:
            return net.getvalue(), {"recolle": False, "raison": "Le recollage du gros plan n'a rendu aucun rapport."}
        return sortie.get("recolle.png") or net.getvalue(), json.loads(sortie["recolle.json"])
    recollage_impossible = []   # la phrase d'un recollage qui échouerait à chaque essai sur cette machine
    peindre.gros_plan = gros_plan
    return peindre


def _tour360_dossier(fid: str, tid: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", tid or ""):
        raise HTTPException(404, "Tour inconnu.")
    try:
        return video_h3._dossier_fiche(fid) / "tour360" / tid
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


def _tour360_public(etat: dict) -> dict:
    sortie = {k: v for k, v in etat.items() if k not in ("consignes", "groupes", "plan_historique", "plan_propose")}
    sortie["groupes_nombre"] = len(etat.get("groupes") or [])
    sortie["plan_retouches"] = len(etat.get("plan_historique") or [])
    film = etat.get("film_final") or etat.get("film")
    if film:
        sortie["video_url"] = f"/video/jobs/{film}/fichier?cle={jeton_video(film)}"
        sortie["film_id"] = film   # le « Gros plan » de la page part de ce film (07/10)
    return sortie


def _tour360_personne(fid: str, tenue) -> dict:
    """Le personnage d'un tour (07/10) : sa fiche, et avec `tenue` la photo de cette tenue (gardée sur la fiche,
    faite par l'image du Studio la première fois) et son portrait de face."""
    try:
        fiche = video_h3.fiche_lire(fid)
    except ValueError as exc:
        raise tour360.Arret("Personnage : %s" % exc) from exc
    # une fiche sans genre est une personne (les fiches d'avant le genre, comme partout dans le Studio)
    if (fiche.get("genre") or "personne") != "personne":
        raise tour360.Arret("« %s » n'est pas une fiche de personne." % fiche.get("nom", fid))
    # l'étiquette H3 (anglais, sans âge) avant la description de la fiche (français) : elle va dans l'invite H3
    sortie = {"nom": fiche["nom"], "description": fiche.get("etiquette_h3") or fiche.get("description") or ""}
    if tenue is None:
        return sortie
    try:
        b64, _reprise = asyncio.run(_photo_de_tenue(fid, tenue))
        vues = asyncio.run(_vues_de_tenue(fid, tenue, b64))
        visage = video_h3.fiche_images(fid, visage_seul=True)[0]
    except (HTTPException, ValueError, IndexError) as exc:
        raise tour360.Arret("La tenue de %s : %s" % (fiche["nom"], getattr(exc, "detail", exc))) from exc
    return dict(sortie, tenue=base64.b64decode(b64), visage=base64.b64decode(visage),
                vues={v: base64.b64decode(b) for v, b in vues.items()})


def _tour360_lancer(etat: dict) -> dict:
    ou = etat.get("ou") or "modal"
    peintre = _tour360_peindre(ou)
    tour = tour360.Tour(etat, _tour360_dossier(etat["fiche"], etat["id"]), _film_auto_appel, _tour360_chat,
                        _tour360_panorama, mesure=lambda photo: _tour360_mesure(photo, ou),
                        relecteur=_tour360_relecteur, personne=_tour360_personne, peindre=peintre,
                        gros_plan=peintre.gros_plan)
    tour.ecrire()
    fil = threading.Thread(target=tour.derouler, daemon=True)
    _TOURS_360_FILS[etat["id"]] = fil
    fil.start()
    return _tour360_public(etat)


@app.post("/video-h3/fiches/{fid}/tour360")
async def video_h3_tour360(fid: str, request: Request, authorization: Optional[str] = Header(default=None)):
    """{ou?, graine?, pas?, camera?, finition?} : le tour 360° du décor se fait seul, de sa photo au film fini
    (finition : {4k, musique, fluide, compresser}, tour360.FINITION_DEFAUT).
    Le panorama part toujours chez Modal ; `ou` vaut pour les tronçons H3."""
    _h3_ou_404()
    auth(authorization)
    _garde_licence_h3()
    try:
        corps = await request.json()
    except ValueError:
        corps = {}
    corps = corps if isinstance(corps, dict) else {}
    ou = _ou_h3(corps)
    _h3_peut(ou)
    try:
        fiche = video_h3.fiche_lire(fid)
        photo = video_h3.fiche_lieu_image(fid)
        etat = tour360.nouvel_etat(fiche, ou, corps.get("graine"), corps.get("pas"), corps.get("finition"),
                                     corps.get("camera"), personnage=corps.get("personnage"),
                                     ref_image_size=corps.get("ref_image_size"), apercu=corps.get("apercu") is True,
                                     mode=corps.get("mode"))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    dossier = _tour360_dossier(fid, etat["id"])
    dossier.mkdir(parents=True, exist_ok=True)
    (dossier / "photo.png").write_bytes(base64.b64decode(photo.split(",", 1)[1]))
    return _tour360_lancer(etat)


def _tour360_lire(fid: str, tid: str) -> dict:
    try:
        return json.loads((_tour360_dossier(fid, tid) / "tour.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(404, "Tour inconnu.") from exc


@app.get("/video-h3/fiches/{fid}/tour360")
def video_h3_tour360_dernier(fid: str, authorization: Optional[str] = Header(default=None)):
    """Le dernier tour 360° de ce décor (404 s'il n'y en a pas)."""
    _h3_ou_404()
    auth(authorization)
    try:
        racine = video_h3._dossier_fiche(fid) / "tour360"
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    tours = []
    for f in racine.glob("*/tour.json") if racine.is_dir() else []:
        try:
            tours.append(json.loads(f.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    if not tours:
        raise HTTPException(404, "Pas encore de tour 360° pour ce décor.")
    return _tour360_public(max(tours, key=lambda t: t.get("cree_le", 0)))


@app.post("/video-h3/fiches/{fid}/tour360/{tid}/reprendre")
def video_h3_tour360_reprendre(fid: str, tid: str, authorization: Optional[str] = Header(default=None)):
    """Reprend un tour arrêté là où il s'est arrêté ; les étapes faites (panorama, tronçons tournés) sont gardées."""
    _h3_ou_404()
    auth(authorization)
    etat = _tour360_lire(fid, tid)
    fil = _TOURS_360_FILS.get(tid)
    if fil is not None and fil.is_alive():
        raise HTTPException(409, "Ce tour est déjà en cours.")
    etat.update(statut="en cours", erreur="")
    return _tour360_lancer(etat)


def _tour360_libre(tid: str):
    fil = _TOURS_360_FILS.get(tid)
    if fil is not None and fil.is_alive():
        raise HTTPException(409, "Ce tour est déjà en cours.")


@app.post("/video-h3/fiches/{fid}/tour360/{tid}/plan")
async def video_h3_tour360_plan(fid: str, tid: str, request: Request,
                                authorization: Optional[str] = Header(default=None)):
    """{message} : le client retouche le plan au sol en l'écrivant (PLAN 21.6 étape 1) ; le chat rend le plan
    modifié. Rien n'est lancé : le tour attend toujours « valider »."""
    _h3_ou_404()
    auth(authorization)
    _tour360_libre(tid)
    try:
        corps = await request.json()
    except ValueError:
        corps = {}
    etat = _tour360_lire(fid, tid)
    dossier = _tour360_dossier(fid, tid)

    def chat(consigne, images):
        return _tour360_chat(consigne, images)

    try:
        etat = await asyncio.to_thread(tour360.retoucher_plan, etat, (corps or {}).get("message", ""), chat,
                                       (dossier / "photo.png").read_bytes())
    except tour360.Arret as exc:
        raise HTTPException(502, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    tour360.Tour(etat, dossier, _film_auto_appel, _tour360_chat, _tour360_panorama).ecrire()
    return _tour360_public(etat)


@app.post("/video-h3/fiches/{fid}/tour360/{tid}/personnage")
async def video_h3_tour360_personnage(fid: str, tid: str, request: Request,
                                      authorization: Optional[str] = Header(default=None)):
    """{fiche, pres_de?, action?, tenue?} : un personnage dans un tour qui n'a pas encore écrit ses clips (07/10) ;
    ce que le client ne fixe pas, le chat le choisit pour le lieu (place, action, tenue). Rien n'est lancé."""
    _h3_ou_404()
    auth(authorization)
    _tour360_libre(tid)
    try:
        corps = await request.json()
    except ValueError:
        corps = {}
    try:
        video_h3.fiche_lire(str((corps or {}).get("fiche") or ""))
        etat = tour360.poser_personnage(_tour360_lire(fid, tid), corps)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    tour360.Tour(etat, _tour360_dossier(fid, tid), _film_auto_appel, _tour360_chat, _tour360_panorama).ecrire()
    return _tour360_public(etat)


@app.post("/video-h3/fiches/{fid}/tour360/{tid}/plan/valider")
def video_h3_tour360_plan_valider(fid: str, tid: str, authorization: Optional[str] = Header(default=None)):
    """Le client valide le plan : le tour repart (panorama, cartes, groupes H3…)."""
    _h3_ou_404()
    auth(authorization)
    _garde_licence_h3()
    _tour360_libre(tid)
    try:
        etat = tour360.valider_plan(_tour360_lire(fid, tid))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _tour360_lancer(etat)


def _tour360_etape_connue(nom: str):
    if nom not in tour360.Tour.ETAPES:
        raise HTTPException(404, "Étape inconnue : " + " / ".join(tour360.Tour.ETAPES) + ".")


@app.get("/video-h3/fiches/{fid}/tour360/{tid}/etape/{nom}")
def video_h3_tour360_etape(fid: str, tid: str, nom: str, authorization: Optional[str] = Header(default=None)):
    """Mode « controle » (PLAN_DEUX_MODES) : où en est l'étape `nom` et ce qu'elle montre (`vues_etapes`)."""
    _h3_ou_404()
    auth(authorization)
    _tour360_etape_connue(nom)
    etat = _tour360_lire(fid, tid)
    return {"nom": nom, "faite": nom in (etat.get("faites") or []), "validee": nom in (etat.get("validees") or []),
            "a_valider": etat.get("statut") == tour360.ETAPE_A_VALIDER and etat.get("etape_a_valider") == nom,
            "mode": etat.get("mode") or "auto", "vue": (etat.get("vues_etapes") or {}).get(nom)}


@app.post("/video-h3/fiches/{fid}/tour360/{tid}/etape/{nom}/valider")
def video_h3_tour360_etape_valider(fid: str, tid: str, nom: str,
                                   authorization: Optional[str] = Header(default=None)):
    """Le propriétaire garde l'étape qu'il a vue : le tour passe à la suivante."""
    _h3_ou_404()
    auth(authorization)
    _garde_licence_h3()
    _tour360_etape_connue(nom)
    _tour360_libre(tid)
    try:
        etat = tour360.valider_etape(_tour360_lire(fid, tid), nom)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _tour360_lancer(etat)


@app.post("/video-h3/fiches/{fid}/tour360/{tid}/mode")
async def video_h3_tour360_mode(fid: str, tid: str, request: Request,
                                authorization: Optional[str] = Header(default=None)):
    """{mode: auto | controle} : passer en automatique reprend un tour qui attendait une étape."""
    _h3_ou_404()
    auth(authorization)
    _garde_licence_h3()
    _tour360_libre(tid)
    try:
        corps = await request.json()
    except ValueError:
        corps = {}
    etat = _tour360_lire(fid, tid)
    attendait = etat.get("statut") == tour360.ETAPE_A_VALIDER
    try:
        etat = tour360.changer_mode(etat, (corps if isinstance(corps, dict) else {}).get("mode"))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if attendait:
        return _tour360_lancer(etat)
    tour360.Tour(etat, _tour360_dossier(fid, tid), _film_auto_appel, _tour360_chat, _tour360_panorama).ecrire()
    return _tour360_public(etat)


@app.get("/video-h3/fiches/{fid}/tour360/{tid}/plan/{vue}.svg")
def video_h3_tour360_plan_vue(fid: str, tid: str, vue: str, authorization: Optional[str] = Header(default=None)):
    """La vue de dessus du plan (« dessus »), ou ses arêtes vues par la caméra de la photo (« camera »), à poser
    sur la photo."""
    _h3_ou_404()
    auth(authorization)
    etat = _tour360_lire(fid, tid)
    if not etat.get("plan") or not etat.get("mesure"):
        raise HTTPException(404, "Ce tour n'a pas encore de plan.")
    if vue not in ("dessus", "camera"):
        raise HTTPException(404, "Vue inconnue.")
    dessin = (tour360.plan_piece.svg_dessus if vue == "dessus" else tour360.plan_piece.svg_camera)(
        etat["plan"], etat["mesure"])
    return Response(dessin, media_type="image/svg+xml")


def _latent_garde(jid: str) -> Optional[Path]:
    """Le latent gardé par un travail (artefact tour360_chaine.LATENT_FICHIER d'un groupe de tour) ; None sans lui."""
    try:
        arts = read_job(jid).get("artifacts", [])
    except Exception:
        return None
    for art in arts:
        if str(art.get("name", "")).endswith(tour360_chaine.LATENT_FICHIER) and art.get("id") \
                and not art.get("skipped"):
            chemin = ART / art["path"]
            if chemin.is_file() and not chemin.is_symlink():
                return chemin
    return None


def _tour360_latent(etat: dict, k: int) -> Optional[bytes]:
    """Le latent gardé par le travail du groupe k-1 (artefact tour360_chaine.LATENT_FICHIER) ; None sans lui."""
    rendus = etat.get("troncons") or []
    if not 0 < k <= len(rendus) or not rendus[k - 1]:
        return None
    chemin = _latent_garde(rendus[k - 1])
    return chemin.read_bytes() if chemin else None


@app.post("/video-h3/fiches/{fid}/tour360/{tid}/groupe/{k}")
def video_h3_tour360_groupe(fid: str, tid: str, k: int, authorization: Optional[str] = Header(default=None)):
    """Un groupe de clips du tour (tour360_chaine : vues du panorama épinglées, latent entre les clips). La
    demande se fait ici, depuis l'état et les fichiers du tour : la page n'envoie aucun graphe."""
    _h3_ou_404()
    auth(authorization)
    _garde_licence_h3()
    etat = _tour360_lire(fid, tid)
    ou = etat.get("ou") or "modal"
    delai = (video_h3.MAISON_DUREE_MAX_S if ou == "maison" else tour360_chaine.GROUPE_MODAL_S) - 120
    try:
        # des invites écrites par un code plus ancien se réécrivent avant de partir (tour360.SIGNATURE_INVITES)
        tour360.Tour(etat, _tour360_dossier(fid, tid), _film_auto_appel, _tour360_chat, _tour360_panorama)._groupes()
    except tour360.Arret as exc:
        raise HTTPException(409, "Groupe du tour impossible : %s" % exc) from exc
    try:
        demande = tour360.demande_du_groupe(etat, _tour360_dossier(fid, tid), k, delai, _tour360_latent(etat, k))
    except (ValueError, OSError, KeyError) as exc:
        raise HTTPException(400, "Groupe du tour impossible : %s" % exc) from exc
    if ou == "modal":
        if not video_h3.poids_etat()["prets"]:
            raise HTTPException(409, "Les poids de H3 ne sont pas encore sur le disque Modal : "
                                     "cliquez « Préparer les poids » (une fois).")
        _modal_ou_refus()
        try:
            budget_modal.verifier("video", video_h3.GPU, tour360_chaine.GROUPE_MODAL_S, video_h3.MEMOIRE_MB,
                                  quoi="Ce groupe du tour 360°", coeurs=video_h3.COEURS)
        except budget_modal.BudgetDepasse as exc:
            raise HTTPException(429, str(exc)) from exc
    else:
        _h3_peut(ou, demande)
    groupe = etat["groupes"][k]
    jid = uuid.uuid4().hex
    resume = {"moteur": "MiniMax H3 (ComfyUI " + video_h3.COMFY_VERSION + ")", "mode": "references",
              "mode_titre": "Tour 360° : groupe %d sur %d" % (k + 1, len(etat["groupes"])),
              "invite": "Tour 360° : %s, groupe %d" % (etat.get("nom", ""), k + 1),
              "secondes": round(demande["longueur"] / video_h3.IMAGES_PAR_SECONDE, 1),
              "tour360": {"tour": tid, "groupe": k, "clips": groupe["clips"]}}
    fiche = {"id": jid, "provider": ou, "title": "Free AI Studio video H3", "gpu": True,
             "internet": ou == "modal", "status": "queued", "created_at": time.time(), "artifacts": [],
             "video": resume, "titre": resume["invite"][:60],
             "controle_h3": _controle_h3(jid, demande, _noms_du_tour(etat), apercu=etat.get("apercu") is True)}
    # W3 : une invite et un nombre d'images par clip ; le groupe se juge clip par clip (provenance.verifier_suite)
    depart = _provenance_depart(jid, demande, list(demande.get("invites") or []),
                                dict({k: demande.get(k) for k in REGLAGES_PROVENANCE},
                                     longueurs=demande.get("longueurs"), groupe=True))
    if depart:
        fiche["provenance"] = depart
    if ou == "maison":
        resume.update(carte="ici", cout_max_usd=0.0, prix_estime_usd=0.0)
        fiche.update(machine="comfy", attente_carte=True, provider_effective="maison",
                     attente_motif="En file pour la carte de cet ordinateur.")
    write_job(jid, fiche)
    threading.Thread(target=run_video_h3, args=(jid, tour360_chaine.construire_script(demande), None, 0, ou),
                     kwargs={"groupe": True}, daemon=True).start()
    return read_job(jid)


@app.post("/video-h3/fiches/{fid}/tour360/{tid}/composite")
def video_h3_tour360_composite(fid: str, tid: str, authorization: Optional[str] = Header(default=None)):
    """M15 (08/10) : le décor exact d'un tour continu (tour360_composite), depuis les vidéos de ses groupes et ses
    panoramas. Mask R-CNN veut torch, absent du Studio : ici, la carte de cet ordinateur par sa file (tour « ici ») ;
    chez Modal sinon, une L4. Un nouveau film ; ceux de H3 restent tels quels."""
    _h3_ou_404()
    auth(authorization)
    etat = _tour360_lire(fid, tid)
    ou = etat.get("ou") or "modal"
    groupes = etat.get("groupes") or []
    if any(c.get("coupe_h3") for g in groupes for c in g["clips"]):
        raise HTTPException(409, "Le décor exact ne se fait que sur un tour continu : ce tour a une coupe franche.")
    videos = [_video_h3_octets(j) if j else None for j in etat.get("troncons") or []]
    if not groupes or len(videos) != len(groupes) or not all(videos):
        raise HTTPException(409, "Le décor exact attend la vidéo de chaque groupe du tour.")
    if ou == "maison":
        ici = h3_ici({"fichiers": tour360.poids_composite(etat)})
        if not ici["possible"]:
            raise HTTPException(409, ici["motif"].replace("de H3", "du détecteur de personnes (Mask R-CNN)")
                                + " Rien n'est parti.")
        delai = video_h3.MAISON_DUREE_MAX_S
    else:
        _modal_ou_refus()
        try:
            budget_modal.verifier("video", tour360.GPU_COMPOSITE, tour360.DUREE_COMPOSITE_S,
                                  tour360.MEMOIRE_COMPOSITE_MB, quoi="Le décor exact du tour 360°",
                                  coeurs=tour360.COEURS_COMPOSITE)
        except budget_modal.BudgetDepasse as exc:
            raise HTTPException(429, str(exc)) from exc
        delai = tour360.DUREE_COMPOSITE_S
    try:
        code = tour360.construire_composite(etat, _tour360_dossier(fid, tid), [v.read_bytes() for v in videos],
                                            maison=ou == "maison", delai_s=delai)
    except (OSError, KeyError, ValueError) as exc:
        raise HTTPException(400, "Décor exact impossible : %s" % exc) from exc
    avant = (read_job(etat["film"]).get("video") or {}) if etat.get("film") else {}
    jid = uuid.uuid4().hex
    # « MiniMax H3 » en tête : le film entre dans la finition comme un clip du Studio (4K, 60 i/s, AV1)
    resume = {"moteur": "MiniMax H3 (décor exact)", "mode": "composite", "mode_titre": "Tour 360° : décor exact",
              "invite": "Tour 360° : %s, décor exact" % etat.get("nom", ""), "secondes": avant.get("secondes"),
              "tour360": {"tour": tid, "composite": True, "groupes": list(etat["troncons"])}}
    fiche = {"id": jid, "provider": ou, "title": "Free AI Studio décor exact", "gpu": True,
             "internet": ou == "modal", "status": "queued", "created_at": time.time(), "artifacts": [],
             "video": resume, "titre": resume["invite"][:60]}
    if ou == "maison":
        resume.update(carte="ici", cout_max_usd=0.0, prix_estime_usd=0.0)
        fiche.update(machine="comfy", attente_carte=True, provider_effective="maison",
                     attente_motif="En file pour la carte de cet ordinateur.")
    write_job(jid, fiche)
    threading.Thread(target=run_tour360_composite, args=(jid, code, ou), daemon=True).start()
    return read_job(jid)


def run_tour360_composite(jid: str, code: str, ou: str):
    """Comme run_fluidifier (ici) ou run_video_h3 (chez Modal, encaissé même en échec) ; la phrase d'échec vient de
    tour360_composite."""
    if ou == "maison":
        if not attendre_la_carte(jid):
            return
        try:
            job = read_job(jid)
            job.update({"status": "running", "started_at": time.time(), "provider_effective": "maison",
                        "attente_carte": False, "file_position": None})
            write_job(jid, job)
            try:
                finish_execution(jid, "maison", maison_execute(jid, code, secondes=video_h3.MAISON_DUREE_MAX_S,
                                                               url=WORKER_COMFY_URL))
            except BackendUnavailable as exc:
                terminer_en_echec(jid, str(exc)[:1000])
        finally:
            file_carte.rendre(jid)
    else:
        debut = time.time()
        job = read_job(jid)
        job.update({"status": "running", "started_at": debut, "provider_effective": "modal"})
        write_job(jid, job)
        try:
            # l'image de la mesure du tour (tour360.commandes, PAQUETS) : déjà construite chez Modal, torch compris
            finish_execution(jid, "modal", modal_execute(
                jid, code, True, True, gpu_type=tour360.GPU_COMPOSITE, timeout_s=tour360.DUREE_COMPOSITE_S,
                memory_mb=tour360.MEMOIRE_COMPOSITE_MB, coeurs=tour360.COEURS_COMPOSITE, paquets=tour360.PAQUETS,
                apt=video_h3.APT, commandes=tour360.commandes(), volume=video_h3.VOLUME,
                point_de_montage=video_h3.POINT_DE_MONTAGE, usage=None))
        except BackendUnavailable as exc:
            terminer_en_echec(jid, str(exc)[:1000])
        finally:
            etat = budget_modal.consommer("video", tour360.GPU_COMPOSITE, time.time() - debut,
                                          tour360.MEMOIRE_COMPOSITE_MB, coeurs=tour360.COEURS_COMPOSITE, cle=jid)
            job = read_job(jid)
            job["budget"] = etat
            write_job(jid, job)
    job = read_job(jid)
    if job.get("status") == "succeeded" and not _video_h3_octets(jid):
        terminer_en_echec(jid, "Le décor exact n'a rendu aucun film.")
    elif job.get("status") == "failed" and not job.get("error"):
        phrase = tour360.tc.phrase_d_echec(job.get("stderr", ""))
        if phrase:
            job["error"] = phrase
            write_job(jid, job)


DEFAUTS_PAR_PLAN = 3


@app.post("/video-h3/scenario/{sid}/corriger")
async def video_h3_scenario_corriger(sid: str, request: Request,
                                     authorization: Optional[str] = Header(default=None)):
    """Le chat remet les plans à jour d'après les retours (le jugement, et ce
    qu'écrit le propriétaire) ; les répliques ne bougent pas. Rien n'est loué."""
    _h3_ou_404()
    auth(authorization)
    sc = _scenario_tourne(sid)
    corps = await request.json()
    # Seuls les défauts que le propriétaire a gardés : le 28/09, le juge a pris
    # une passante derrière la vitre pour « un double de Léa » (plan 1).
    retours = [str(corps.get("retours") or "").strip()]
    if len(retours[0]) > video_h3.SCENARIO_MAX:
        raise HTTPException(400, "Remarques trop longues (2 000 caractères au plus).")
    # Le juge répète un défaut image après image (dix lignes pour un plan, le 28/09) :
    # trois par plan suffisent à corriger, et la boucle « tout seul » ne bute plus.
    par_plan, video_seule = {}, []
    for d in corps.get("defauts") or []:
        if isinstance(d, dict) and str(d.get("quoi") or "").strip():
            # Un défaut dont le texte n'est pas la cause ne réécrit rien : le plan se
            # rejoue tel quel, avec une autre graine (29/09).
            if d.get("cause") == "video":
                video_seule.append(d.get("plan"))
                continue
            par_plan.setdefault(d.get("plan"), []).append(d)
    for plan, liste in par_plan.items():
        for d in liste[:DEFAUTS_PAR_PLAN]:
            retours.append("Shot %s, at %s s: %s" % (plan, d.get("t_s"), " ".join(str(d["quoi"]).split())[:200]))
    retours = "\n".join(r for r in retours if r)
    if not retours and video_seule:
        return {"plans": sc["plans"], "retours": "", "continuite": {"ok": None, "problemes": [], "etats": []},
                "sans_texte": sorted(set(video_seule), key=str)}
    if not retours:
        raise HTTPException(400, "Aucun retour : faites juger les plans, ou écrivez vos remarques.")
    # L'histoire de référence est celle du scénario initial : une correction ne la change pas.
    histoire = _histoire(sc.get("plans_initiaux") or sc["plans"])
    noms = _noms_des_fiches(sc.get("fiches") or [sc.get("fiche")])
    consigne = video_h3.consigne_correction(sc["plans"], retours, histoire, noms)
    for essai in (1, 2):
        try:
            plans = video_h3.lire_correction(await _chat_du_studio(
                consigne, "la correction des plans", modele=MODELE_CORRECTION), sc["plans"])
        except ValueError as exc:
            raise HTTPException(502, str(exc)) from exc
        continuite = await _continuite(plans, histoire)
        if continuite["ok"] is not False or essai == 2:
            break
        # Un second essai, avec ce que le contrôle reproche à la réécriture.
        consigne = video_h3.consigne_correction(sc["plans"], retours + "\nYour previous rewrite broke the "
                                                "continuity; avoid this:\n" + "\n".join(
                                                    "Shot %d: %s" % (p["plan"], p["quoi"])
                                                    for p in continuite["problemes"]), histoire, noms)
    return {"plans": plans, "retours": retours, "continuite": continuite,
            "sans_texte": sorted(set(video_seule) - set(par_plan), key=str)}


@app.post("/video-h3/scenario/{sid}/rejouer")
async def video_h3_scenario_rejouer(sid: str, request: Request,
                                    authorization: Optional[str] = Header(default=None)):
    """Un nouveau scénario, avec les réglages de l'ancien : les plans changés (ou
    cochés) sont retournés, les autres repris tels quels dans l'ancien film ;
    la musique est reposée. On ne paie que les plans retournés."""
    _h3_ou_404()
    auth(authorization)
    _garde_licence_h3()
    parent = _scenario_tourne(sid, partiel=True)
    # Un seul rejeu à la fois par scénario : le 28/09, sans signe que le premier
    # tournait, un second clic a payé une seconde fois le même plan.
    for vivant in list(_SCENARIOS_VIVANTS):
        try:
            if video_h3.scenario_lire(vivant).get("parent") == sid:
                raise HTTPException(409, "Un rejeu de ce scénario tourne déjà : attendez sa fin.")
        except ValueError:
            continue
    corps = await request.json()
    try:
        plans = video_h3.verifier_plans(corps.get("plans"))
        retourner = {int(i) for i in corps.get("retourner") or []}
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    # Le texte tel qu'écrit, avant que l'adaptation du départ et le tableau ne le touchent.
    initiaux = video_h3.plans_initiaux_du_rejeu(parent.get("plans_initiaux") or parent["plans"],
                                                parent["plans"], [dict(p) for p in plans])
    plans = video_h3.plans_avec_coupes_refaites(plans, parent["plans"], parent.get("departs_de_coupe"))
    reglages = dict(parent.get("reglages") or {"fiche": parent.get("fiche"), "fiches": parent.get("fiches")})
    for cle in ("decor", "plan_par_plan", "invite_legere", "decor_video", "decor_son"):   # aussi sur un rejeu (02/10)
        if cle in corps:
            reglages[cle] = corps.get(cle)
    musique = parent.get("musique") or {}
    commun_corps = dict(reglages, musique_chanson=musique.get("chanson"),
                        musique_a_partir_du_plan=musique.get("a_partir_du_plan"))
    fins, source = _fins_images(parent), _film_du_scenario(parent)
    # Un scénario arrêté en route : seuls ses plans tournés se reprennent.
    repris = [i for i in video_h3.plans_a_reprendre(parent["plans"], plans, retourner) if i < len(fins)]
    if len(repris) == len(plans):
        raise HTTPException(400, "Aucun plan n'a changé : modifiez un plan, ou cochez ceux à retourner.")
    # Le départ de la suite à tourner, lu sur le film (02/10) ; `adapter_depart: false` le coupe.
    adaptations = (await _adapter_departs(plans, source, fins, set(repris))
                   if corps.get("adapter_depart") is not False else [])
    adaptations += await _tableaux_a_jour(plans, parent["plans"], set(repris))
    try:
        objets = await _avec_objets_clefs(plans, commun_corps)
        commun, musique, a_tourner = _scenario_prepare(commun_corps, plans)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    for i in repris:
        a_tourner[i]["reprise"] = {"film": source, "de": fins[i - 1] if i else 0, "a": fins[i]}
    for i, p in enumerate(a_tourner):
        if i not in repris:
            p["payload"]["graine"] = None   # une nouvelle prise, pas la même
    ou = _ou_h3(corps)
    _h3_peut(ou)
    forcer = corps.get("forcer") is True
    rapport = await _garde_des_regles(plans, commun, forcer,
                                      tournes={i + 1 for i in range(len(plans)) if i not in repris},
                                      fins_vues=_fins_vues(source, fins, repris),
                                      refus={"plans": plans, "adaptations": adaptations} if adaptations else None)
    try:
        tenues = await _scenario_tenues(commun, plans, [p for p in a_tourner if "reprise" not in p])
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await _scenario_traduire(a_tourner, musique)
    return _scenario_lancer(plans, commun, musique, a_tourner, parent=sid, tenues=tenues, repris=[i + 1 for i in repris],
                            regles=rapport, force=forcer, ou=ou, adaptations=adaptations,
                            plans_initiaux=initiaux, objets_clefs=objets,
                            ambiance_plans_db=(parent.get("ambiance_plans_db")
                                               if len(parent.get("ambiance_plans_db") or []) == len(plans) else None))


async def _adapter_departs(plans: list, film, fins: list, repris) -> list:
    """Chaque « suite » à tourner juste après un plan repris (déjà filmé) : son texte adapté
    à la dernière seconde de ce plan (`consigne_depart_reel`, gratuit). `plans` est modifié
    en place ; rend les notes [{plan, avant, apres, changements} | {plan, erreur}]. Une
    adaptation illisible garde le texte écrit : les contrôles qui suivent le jugent."""
    notes, video = [], None
    chemin = _video_h3_octets(film) if film else None
    for i, p in enumerate(plans):
        # Une coupe aussi (02/10, plan 5) : même instant, autre cadrage ; poses et mains recalées.
        if not chemin or not i or i in repris or i - 1 not in repris or i - 1 >= len(fins) \
                or p["enchainement"] not in ("suite", "coupe"):
            continue
        video = video or chemin.read_bytes()
        debut, fin = (fins[i - 2] if i >= 2 else 0), fins[i - 1]
        try:
            images = montage.vignettes(video, sorted({max(debut, fin - 1 - k) for k in (24, 12, 0)}), largeur=640)
            r = video_h3.lire_depart_reel(await _chat_du_studio(
                video_h3.consigne_depart_reel(i, p["image_paroles"], coupe=p["enchainement"] == "coupe"),
                "l'adaptation du départ",
                images=[_data_url(x) for x in images], modele=video_h3.MODELE_JUGE), p["image_paroles"])
        except (ValueError, HTTPException, montage.MontageImpossible) as exc:
            notes.append({"plan": i + 1, "erreur": str(getattr(exc, "detail", exc))})
            continue
        if r["texte"] != " ".join(p["image_paroles"].split()):
            notes.append({"plan": i + 1, "avant": p["image_paroles"], "apres": r["texte"],
                          "changements": r["changements"]})
            plans[i] = dict(p, image_paroles=r["texte"])
        else:   # 02/10, plan 4 : sans note, rien ne disait que la lecture avait eu lieu
            notes.append({"plan": i + 1, "changements": "Le départ écrit correspond déjà à la fin filmée."})
    return notes


async def _tableaux_a_jour(plans: list, anciens: list, repris) -> list:
    """Chaque plan à tourner dont le texte a changé (à la main, ou par l'adaptation du
    départ) depuis l'ancien scénario : son tableau `elements` réécrit d'après le nouveau
    texte (gratuit). `plans` est modifié en place ; rend les notes [{plan, tableau} |
    {plan, erreur}]. Un tableau illisible garde l'ancien, et le dit."""
    notes = []
    for i, p in enumerate(plans):
        ancien = anciens[i] if i < len(anciens) and isinstance(anciens[i], dict) else {}
        avant = ancien.get("image_paroles")
        # Un tableau vidé par le client repart de l'ancien (02/10, plan 6a : texte changé,
        # tableau retiré, plan tourné et jugé sans tableau).
        base = p.get("elements") or ancien.get("elements")
        if i in repris or not base or avant is None \
                or " ".join(str(avant).split()) == " ".join(p["image_paroles"].split()):
            continue
        try:
            tableau = video_h3.lire_tableau_a_jour(await _chat_du_studio(
                video_h3.consigne_tableau_a_jour(p["image_paroles"], base), "la mise à jour du tableau",
                modele=video_h3.MODELE_JUGE))
        except (ValueError, HTTPException) as exc:
            notes.append({"plan": i + 1, "erreur": str(getattr(exc, "detail", exc))})
            continue
        if tableau != p["elements"]:
            plans[i] = dict(p, elements=tableau)
            notes.append({"plan": i + 1, "tableau": "Tableau des éléments réécrit d'après le texte changé."})
    return notes


async def _image_redemandee(demande: dict) -> str:
    """`_image_du_studio`, redemandée sur panne passagère (COUPE_ESSAIS)."""
    for essai in range(COUPE_ESSAIS):
        try:
            return await _image_du_studio(dict(demande))
        except HTTPException as exc:
            if exc.status_code not in (429, 500, 502, 503, 504) or essai == COUPE_ESSAIS - 1:
                raise
            await asyncio.sleep(COUPE_PAUSE_S)


PLAQUE_ESSAIS = 2   # dessins de la plaque d'un lieu au plus, le juge entre chacun


async def _decor_du_texte(plans: list, dedans: str = "", qwen: bool = False, debut_seul: bool = False,
                          dehors: bool = False) -> dict:
    """La fiche du décor d'après le TEXTE du scénario (03/10), avant la première image :
    {"fiche": id} ; {"fiche": None, "pourquoi": …} si le film change de lieu ou si une étape
    échoue. Gratuit (chat et image du Studio). Un échec ne bloque rien : le film part comme
    avant, la coupe gardant le lieu d'après la fin du plan d'avant.
    `qwen` (1 bis, 15/10, /video-h3/lieu) : la plaque est dessinée par Qwen-Image 2.1 sur une toile vide (_QWEN_OU),
    jamais par l'image du routeur, puis jugée par Groq (_juge_vision, consigne_plaque, lot 14) ; refusée
    PLAQUE_ESSAIS fois, juge muet ou en erreur (lot 14), ou Qwen refusé (carte prise) : pas de fiche. `dedans` : le
    lieu d'intérieur des plans, qui nomme aussi la fiche (« the lighthouse tower interior » depuis le lot 12 b :
    distinct du dehors du même bâtiment). `dehors` (lot 14) : sans `dedans`, le lieu est un dehors, la consigne n'a
    pas de meubles à inventer. Un nom déjà pris : {fiche: None, pourquoi, deja: {id, nom}}, avant tout dessin. Les
    plaques refusées ou non jugées sont gardées (lot 8, 20/10) : dans refusees/ de la fiche, ou, sans fiche, dans un
    dossier daté que la réponse nomme (`refusees`). Lot 14 : la fiche dit qui a décrit le lieu (`decrit_par`), et
    juge.jsonl a une ligne par plaque, l'acceptée comprise, avec le juge."""
    essais = []   # les plaques refusées ou non jugées, gardées même si la suite échoue
    nom = description = decrit_par = ""
    try:
        reponse = await _chat_du_studio(
            video_h3.consigne_decor_du_texte([p["image_paroles"] for p in plans], dedans, debut_seul, dehors),
            "la description du décor",
            modele=video_h3.MODELE_JUGE)
        decrit_par = _CHAT_REPONDU.get()
        # lot 15 : un seul plan ne change pas de lieu, un « un_seul_lieu: false » n'y est pas cru
        lu = video_h3.lire_decor_du_texte(reponse, un_seul_texte=len(plans) == 1)
        if lu is None:
            return dict({"fiche": None, "pourquoi": "le scénario change de lieu"}, **_qui_a_decrit(decrit_par))
        nom = video_h3.nom_du_lieu_dedans(dedans) if dedans else lu["nom"]
        deja = video_h3.fiche_du_nom_pris(nom)
        if deja:   # lot 12 (b) : vu avant de dessiner, ni GPU ni plaque ; film_auto reprend `deja` comme lieu
            pris = video_h3.NomDeFichePris(deja)
            return dict({"fiche": None, "pourquoi": str(pris), "deja": pris.deja}, **_qui_a_decrit(decrit_par))
        description = lu["description"]
        note = {}
        if qwen:
            vue, note = await _plaque_qwen(lu["description"], dedans, essais)
            if vue is None:
                return dict({"fiche": None}, **note, **_plaques_sans_fiche(nom, essais, description, decrit_par),
                            **_qui_a_decrit(decrit_par))
        else:
            # La vue d'ensemble seule (03/10 : les vues d'autres côtés étaient fausses, règle des 180°).
            vue = await _image_redemandee(video_h3.demandes_decor_du_texte(lu["description"]))
        fiche = video_h3.fiche_creer(nom, lu["description"], "decor", decrit_par=decrit_par)
        video_h3.fiche_poser_image(fiche["id"], video_h3.ANGLE_DEPART, vue)
    except (ValueError, HTTPException) as exc:
        return dict({"fiche": None, "pourquoi": str(getattr(exc, "detail", exc))},
                    **_plaques_sans_fiche(nom, essais, description, decrit_par), **_qui_a_decrit(decrit_par))
    _plaques_au_journal(fiche["id"], essais, len(note["plaques"]) if qwen else 0)
    return dict({"fiche": fiche["id"], "nom": nom}, **note)


def _plaques_au_journal(fid: str, essais: list, acceptee: int = 0) -> None:
    """Les plaques refusées ou non jugées gardées sur la fiche `fid` (lot 8), une ligne chacune dans juge.jsonl ; et
    celle de la plaque acceptée, à l'essai `acceptee` (lot 14), si elle a été jugée."""
    for e in essais:
        ligne = {"vue": "plaque", "essai": e["essai"], "graine": None, "moteur": "maison"}
        ligne["refusee"] = video_h3.fiche_garder_refusee(fid, "plaque", e["essai"], None, e["image"],
                                                         non_juge="muet" in e)
        video_h3.fiche_noter_verdict(fid, dict(ligne, ok=False, **{k: e[k] for k in ("fautes", "muet", "juge")
                                                                   if k in e}))
    if acceptee:
        video_h3.fiche_noter_verdict(fid, {"vue": "plaque", "essai": acceptee, "graine": None, "moteur": "maison",
                                           "juge": _juge_de_plaque(), "ok": True})


def _plaques_sans_fiche(nom: str, essais: list, description: str = "", decrit_par: str = "") -> dict:
    """Lot 8 : {refusees: dossier} quand des plaques ont été dessinées sans qu'une fiche les reçoive ; {} sinon.
    Lot 10 : avec le nom et la description que le chat a écrits, pour poser plus tard une plaque retenue."""
    if not essais:
        return {}
    return {"refusees": str(video_h3.plaques_refusees_garder(nom, essais, description, decrit_par)), "nom": nom,
            "description": description}


def _qui_a_decrit(decrit_par: str) -> dict:
    """Lot 15 : {decrit_par} dans une réponse sans fiche, quand on sait quel chat a décrit le lieu ; {} sinon."""
    return {"decrit_par": decrit_par} if decrit_par else {}


def _juge_de_plaque() -> str:
    """Lot 14 : le juge de plaque, pour juge.jsonl (« groq qwen/qwen3.8-27b »)."""
    return "groq " + _modele_juge_vision()


async def _plaque_qwen(description: str, dedans: str, essais: list = None, heure: tuple = None) -> tuple:
    """(data-URI ou None, note) : la plaque vide d'un lieu par Qwen sur toile vide, jugée par Groq (_juge_vision,
    lot 14 : le routeur jugeait par un modèle tiré au hasard) ; la note dit les fautes de chaque dessin (`plaques`),
    ou `pourquoi` (refusée, ou `juge_muet` : juge muet ou en erreur, pas de fiche, lot 14 ; un 429 arrête net, sans
    autre essai). HTTPException si Qwen ne dessine pas (503 : carte prise) : jamais de repli sur l'image du routeur.
    `essais` (lot 8) : reçoit chaque plaque refusée {essai, image, fautes, juge} ou non jugée {essai, image, muet,
    juge}, pour qu'elle soit gardée. `heure` (lot 22) : (data-URI de la plaque gardée, moment) ; Qwen redessine CETTE
    plaque à ce moment (consigne_heure), et le juge la compare à elle (consigne_plaque_heure, deux images)."""
    essais = [] if essais is None else essais
    if heure:
        plaque, moment = heure
        base, refs, texte = base64.b64decode(plaque.split(",", 1)[1]), [], video_h3.consigne_heure(moment)
        consigne, avant = video_h3.consigne_plaque_heure(moment), [plaque]
    else:
        base, refs, texte = retouche_qwen.depuis_demande_image(video_h3.demandes_decor_du_texte(description))
        consigne, avant = video_h3.consigne_plaque(description, dedans), []
    plaques, comptes = [], []   # comptes : les fautes écartées parce qu'elles ne disent qu'un nombre (lot 10)
    juge = _juge_de_plaque()
    for n in range(1, PLAQUE_ESSAIS + 1):
        vue = "data:image/png;base64," + base64.b64encode(
            await _qwen_image(base, refs, texte, toile_seule=True)).decode()
        illisibles = []   # lot 18 : une réponse illisible redemandée une fois, son texte gardé au journal
        lus = {"illisibles": illisibles}
        try:
            fautes, ecartees = video_h3.fautes_sans_compte(await _juge_relu(
                _juge_vision, consigne, avant + [vue], "le contrôle de la plaque", illisibles=illisibles))
        except (HTTPException, ValueError) as exc:
            detail = str(getattr(exc, "detail", None) or exc)
            log.warning("contrôle de la plaque muet : %s", detail)
            essais.append(dict({"essai": n, "image": vue, "muet": detail, "juge": juge}, **(lus if illisibles else {})))
            return None, dict({"plaques": plaques, "juge_muet": True,
                               "pourquoi": "plaque non jugée, pas de fiche : %s" % detail},
                              **({"comptes": comptes} if comptes else {}))
        plaques.append(fautes)
        comptes += ecartees
        if fautes:
            essais.append(dict({"essai": n, "image": vue, "fautes": fautes, "juge": juge}, **(lus if illisibles else {})))
        if not fautes:
            return vue, dict({"plaques": plaques}, **({"comptes": comptes} if comptes else {}))
    return None, dict({"plaques": plaques, "pourquoi": "plaque refusée %d fois par le juge : %s"
                       % (PLAQUE_ESSAIS, " ; ".join(plaques[-1]))}, **({"comptes": comptes} if comptes else {}))


@app.post("/video-h3/lieu")
async def video_h3_lieu(request: Request, authorization: Optional[str] = Header(default=None)):
    """{plans, ou, dedans?} → {fiche, nom, plaques} | {fiche: None, pourquoi} : la fiche du lieu de ces plans (1 bis,
    dsh3-5c, 15/10 ; propriétaire : « plaque Qwen confirmée »), une plaque vide vue d'un seul point de vue, dessinée par
    Qwen-Image 2.1 (`ou` : maison = la carte d'ici, 0 $) et jugée. Rien ne bloque : sans fiche, le film part sans lieu.
    `ou` est exigé : pas de Modal par défaut. Sans `dedans`, le lieu est un dehors (lot 14)."""
    _h3_ou_404()
    auth(authorization)
    corps = await request.json()
    if not str(corps.get("ou") or "").strip():
        raise HTTPException(400, "Dites où dessiner la plaque (« ou » : maison ou modal) : rien n'est choisi par défaut.")
    ou = _ou_h3(corps)
    try:
        plans = video_h3.verifier_plans(corps.get("plans"))
        dedans = video_h3.dedans_du_corps(corps.get("dedans"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    _QWEN_OU.set(ou)
    # Lot F (20/10) : la plaque est le cadre du PREMIER plan du lieu ; la lampe que le plan 2 du phare apportait se
    # retrouvait dans la plaque.
    return await _decor_du_texte(plans[:1], dedans, qwen=True, debut_seul=len(plans) > 1, dehors=not dedans)


@app.post("/video-h3/lieu/{fid}/lumiere")
async def video_h3_lieu_lumiere(fid: str, request: Request, authorization: Optional[str] = Header(default=None)):
    """{moment, ou} → {fiche, nom, source, plaques} | {fiche: None, pourquoi, …} : la plaque gardée du lieu `fid`,
    redessinée par Qwen à une autre heure (lot 22, 23/10, propriétaire : « la plaque du soir d'abord ») ; même lieu,
    mêmes éléments, même cadre, seuls la lumière et le ciel changent. Jugée par Groq contre l'originale, comme une
    plaque (PLAQUE_ESSAIS, juge muet ou 429 : pas de fiche, plaques gardées) ; acceptée, une fiche décor distincte
    « <nom> at <moment> », avec `source`. 400 : moment inconnu, ou pas une fiche décor avec sa plaque ; 409 : nom
    pris, avant tout dessin."""
    _h3_ou_404()
    auth(authorization)
    corps = await request.json()
    if not str(corps.get("ou") or "").strip():
        raise HTTPException(400, "Dites où dessiner la plaque (« ou » : maison ou modal) : rien n'est choisi par défaut.")
    ou = _ou_h3(corps)
    try:
        lieu = video_h3.fiche_lire(fid)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    if lieu.get("genre") != "decor" or video_h3.ANGLE_DEPART not in (lieu.get("images") or {}):
        raise HTTPException(400, "Seule une fiche décor qui a sa plaque se redessine à une autre heure.")
    moment = video_h3.moment_du_texte(corps.get("moment"))
    if not moment:
        raise HTTPException(400, "Moment inconnu : dites une heure ou une lumière (sunset, dusk, night, dawn…).")
    try:
        nom, description = video_h3.lieu_a_l_heure(lieu, moment)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    deja = video_h3.fiche_du_nom_pris(nom)
    if deja:
        pris = video_h3.NomDeFichePris(deja)
        raise HTTPException(409, {"pourquoi": str(pris), "deja": pris.deja})
    _QWEN_OU.set(ou)
    essais = []
    try:
        vue, note = await _plaque_qwen(description, "", essais,
                                       heure=(video_h3.fiche_image_data_url(fid, video_h3.ANGLE_DEPART), moment))
        if vue is None:
            return dict({"fiche": None}, **note, **_plaques_sans_fiche(nom, essais, description))
        fiche = video_h3.fiche_creer(nom, description, "decor", source=fid)
        video_h3.fiche_poser_image(fiche["id"], video_h3.ANGLE_DEPART, vue)
    except (ValueError, HTTPException) as exc:
        return dict({"fiche": None, "pourquoi": str(getattr(exc, "detail", exc))},
                    **_plaques_sans_fiche(nom, essais, description))
    _plaques_au_journal(fiche["id"], essais, len(note["plaques"]))
    return dict({"fiche": fiche["id"], "nom": nom, "source": fid}, **note)


@app.post("/video-h3/scenario/{sid}/decor")
async def video_h3_scenario_decor(sid: str, request: Request, authorization: Optional[str] = Header(default=None)):
    """La fiche du décor D'APRÈS LE FILM (02/10) : les dernières images des plans tournés,
    décrites en détail par le juge (gratuit) ; la vue d'ensemble vide et la planche à
    quatre vues faites par l'image du Studio à partir d'elles. Rend la fiche ; elle se
    choisit ensuite comme décor du scénario (au rejeu : `decor`)."""
    _h3_ou_404()
    auth(authorization)
    try:
        corps = await request.json()
    except ValueError:
        corps = {}
    try:
        sc = video_h3.scenario_lire(sid)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    fins = _fins_images(sc)
    film = _film_du_scenario(sc)
    chemin = _video_h3_octets(film) if film and fins else None
    if not chemin:
        raise HTTPException(409, "Aucun plan tourné sur ce Studio : la fiche du décor se fait d'après le film.")
    try:
        images = montage.vignettes(chemin.read_bytes(), video_h3.images_pour_decor(fins), largeur=1024)
    except montage.MontageImpossible as exc:
        raise HTTPException(500, str(exc)) from exc
    urls = [_data_url(x) for x in images]
    try:
        lu = video_h3.lire_decor_du_film(await _chat_du_studio(
            video_h3.consigne_decor_du_film(len(urls)), "la description du décor", images=urls,
            modele=video_h3.MODELE_JUGE))
    except ValueError as exc:
        raise HTTPException(502, str(exc)) from exc
    image_vue = await _image_redemandee(video_h3.demandes_decor_du_film(lu["description"], urls))
    nom = " ".join(str((corps or {}).get("nom") or "").split()) if isinstance(corps, dict) else ""
    fiche = _fiche_ou_400(lambda: video_h3.fiche_creer(nom or lu["nom"], lu["description"], "decor"))
    return _fiche_publique(_fiche_ou_400(lambda: video_h3.fiche_poser_image(fiche["id"], video_h3.ANGLE_DEPART,
                                                                            image_vue)))


def _fins_vues(film, fins: list, repris: list) -> dict:
    """{numéro: JPEG} : la vraie dernière image de chaque plan repris suivi d'un plan
    retourné, lue dans l'ancien film. Le relecteur jugeait la suite sur le TEXTE du
    plan repris (02/10, film 4 : « le plan 1 s'achevait en plan moyen », il finit en
    gros plan). Sans film lisible, rien : le relecteur relit le texte, comme avant."""
    garder = [i for i in repris if i + 1 not in repris and i < len(fins)]
    chemin = _video_h3_octets(film) if film and garder else None
    if not chemin:
        return {}
    try:
        images = montage.vignettes(chemin.read_bytes(), [fins[i] - 1 for i in garder], largeur=640)
    except montage.MontageImpossible:
        return {}
    return {i + 1: v for i, v in zip(garder, images)}


async def _fautes_de_raccord(fin: bytes, image: bytes, description: str, illisibles: Optional[list] = None) -> tuple:
    """(fautes, erreur) : le juge compare la dernière image du plan d'avant et l'image de départ de la coupe ; une
    réponse illisible est redemandée une fois (lot 18, son texte dans `illisibles`) ; deux, ou un chat en panne,
    rendent ([], la raison)."""
    try:
        # lot 19 : par Groq, comme le juge du départ
        return await _juge_relu(
            _juge_vision, video_h3.consigne_raccord(description), [_data_url(fin), _data_url(image)],
            "le contrôle du raccord", illisibles=illisibles), ""
    except (ValueError, HTTPException) as exc:
        return [], str(getattr(exc, "detail", exc))


def _controle_raccord(sid: str, i: int, fin: bytes, image: bytes, description: str) -> list:
    """Le raccord d'une coupe (03/10, « Le jardin de verre », plan 2 : le pot haut et cylindrique
    revenu en coupe basse, devant un autre canapé) : le juge compare la dernière image du plan
    d'avant et l'image de départ refaite. Rend les fautes ; [] si tout va, si la réponse est
    illisible (une aide, notée) ou avec « tourner quand même »."""
    fautes, erreur = asyncio.run(_fautes_de_raccord(fin, image, description))
    sc = video_h3.scenario_lire(sid)
    video_h3.scenario_noter(sid, raccords=(sc.get("raccords") or []) + [
        {"plan": i + 1, "fautes": fautes, "erreur": erreur}])
    return [] if sc.get("force") else fautes


def _controle_derniere_image(sid: str, i: int, image: bytes):
    """Avant un plan « suite » : la dernière image VRAIE du plan d'avant est son image de
    départ ; la règle 6 s'y vérifie comme sur une image de départ (gratuit). Audit du
    30/09, parc : Marc manquait sur la fin du plan 1, la suite l'a recréé en adolescent
    dans la tenue de Leila. Rend la phrase de l'arrêt, ou None (tout va, illisible, ou
    « tourner quand même »)."""
    sc = video_h3.scenario_lire(sid)
    plan = sc["plans"][i]
    fiches = _fiches_du_scenario(sc.get("reglages") or {"fiche": sc.get("fiche"), "fiches": sc.get("fiches")})
    triplets = [(f["nom"], f["description"], f["genre"]) for f in fiches]
    attendus = regles.attendus_du_depart(plan, triplets)
    absents = regles.absents_du_depart(plan, triplets)
    if not attendus and not absents:
        return None
    personnes = [(f, a) for a in attendus if a["personne"] for f in fiches
                 if regles._cle(f["nom"]) == regles._cle(a["nom"])]
    # Revue du 30/09 : une réponse illisible laissait passer la suite ; on redemande une
    # fois, puis on s'arrête. Le visage (7) et le texte ajouté (8) comptent aussi : la
    # suite part de cette image, sans fiche, et garde ce qu'elle montre.
    r, erreur = asyncio.run(_controle_image(image, attendus, absents, personnes,
                                            "le contrôle de la dernière image", essais=2))
    note = {"plan": i + 1, "regles": regles.en_liste(r), "erreur": erreur}
    video_h3.scenario_noter(sid, controles_suite=(sc.get("controles_suite") or []) + [note])
    if sc.get("force"):
        return None
    fautes = ["règle %d : %s" % (n, r[n]["pourquoi"]) for n in regles.NUMEROS["depart"] if r[n]["ok"] is False]
    if fautes:
        return ("la dernière image du plan %d ne montre pas ce que le plan %d attend (%s) : le tourner recréerait "
                "ce qui manque ou doublerait ce qui est en trop. Retournez le plan %d, ou relancez avec "
                "« tourner quand même »." % (i, i + 1, " ; ".join(fautes), i))
    if (attendus or absents) and r[6]["ok"] is None:
        return ("la dernière image du plan %d n'a pas pu être contrôlée (%s) : le plan %d n'est pas tourné "
                "à l'aveugle. Relancez, ou relancez avec « tourner quand même »." % (i, erreur or "illisible", i + 1))
    return None


# 01/10, « Leila et un martien » : le juge a vu un double fantôme de Zib dans le plan 2
# après le tournage des six plans ; le plan 3 était déjà parti de cette image-là.
# Remarque du propriétaire : « le rerun plan2 aurait dû être fait avant plan 3 par
# studio ». Ici, une prise ne coûte que du temps : une reprise, pas plus.
REPRISES_AUTO_MAX = 1
# Les règles du plan tourné qui font reprendre une prise. La 17 (décor constant, 03/10) est
# notée seulement, tant que son juge n'est pas mesuré sur des plans au décor connu.
REGLES_QUI_REPRENNENT = (9, 10, 15)
DECOR_IMAGES_JUGEES = 3   # début, milieu et fin du plan


async def _decor_constant(film: bytes, premiere: int, fin: int, lieu):
    """Règle 17 (03/10) : le plan tourné contre la vue vide de la fiche du décor. None sans
    fiche de décor ; « non jugé » (ok None) si une image ou le juge manque."""
    if not lieu:
        return None
    try:
        vue = video_h3.fiche_lieu_image(lieu)
        pas = max(1, (fin - 1 - premiere) // (DECOR_IMAGES_JUGEES - 1))
        numeros = sorted({min(fin - 1, premiere + k * pas) for k in range(DECOR_IMAGES_JUGEES)})
        images = await asyncio.to_thread(montage.vignettes, film, numeros, largeur=768)
        return regles.lire_decor_constant(await _chat_du_studio(
            regles.consigne_decor_constant(len(images)), "le contrôle du décor",
            images=[vue] + [_data_url(x) for x in images], modele=video_h3.MODELE_JUGE))
    except (ValueError, HTTPException, montage.MontageImpossible) as exc:
        return regles.resultat(None, "Décor non contrôlé : %s" % getattr(exc, "detail", exc))


def _juger_plan_tourne(sid: str, i: int, jid: str, premiere: int) -> dict:
    """Règles 9 (ce qui est dit) et 10 (rien en double) sur le plan i seul, juste
    après sa prise. Seules ces deux-là se rejouent par une autre graine sans toucher
    au texte ; la 11 compare à la photo de la fiche, pas à la tenue du scénario (faux
    défauts sur les six plans du 01/10) : notée, elle ne fait pas reprendre."""
    note = {"plan": i + 1, "travail": jid, "fautes": []}
    sc = video_h3.scenario_lire(sid)
    chemin = _video_h3_octets(jid)
    if not chemin:
        return dict(note, erreur="vidéo du plan introuvable : non jugé.")
    ips = video_h3.IMAGES_PAR_SECONDE
    fin = round(float((read_job(jid).get("video") or {}).get("secondes") or 0) * ips)
    initiaux = sc.get("plans_initiaux") or sc["plans"]
    plan = (initiaux if len(initiaux) == len(sc["plans"]) else sc["plans"])[i]
    noms, refs = _photos_des_fiches(sc.get("fiches") or [sc.get("fiche")])
    film = chemin.read_bytes()

    async def juger():
        # 01/10, plan 2 de « Leila et un martien » : la reprise n'a pas été jugée (le chat
        # du Studio, ReadTimeout) et a passé pour propre. Un second essai, puis « non jugé ».
        for _ in range(2):
            r = await _regles_clip(film, premiere / ips, (fin - premiere) / ips, noms, refs, plan)
            if (r.get(10) or {}).get("ok") is not None:
                break
        try:
            morceau = await asyncio.to_thread(montage.extraire, film, premiere, fin)
            paroles = await _ecouter(morceau, plan["image_paroles"])
        except montage.MontageImpossible as exc:
            morceau, paroles = None, {"erreur": str(exc)}
        try:
            # Une suite se mesure depuis la dernière image du plan d'avant : une coupe au
            # raccord est la même faute qu'une coupe dedans (02/10, film 4, plan 6).
            vu = (await asyncio.to_thread(montage.extraire, film, premiere - 1, fin) if raccord
                  else morceau)
            ecarts = await asyncio.to_thread(montage.ecarts_d_images, vu) if vu else None
        except montage.MontageImpossible:
            ecarts = None
        return r, paroles, ecarts, await _decor_constant(film, premiere, fin, lieu)
    raccord = i > 0 and premiere > 0 and plan.get("enchainement") == "suite"
    lieu = (sc.get("reglages") or {}).get("decor")
    try:
        r, paroles, ecarts, decor = asyncio.run(juger())
    except HTTPException as exc:
        return dict(note, erreur=str(exc.detail))
    r[9] = regles.regle_paroles(paroles)
    r[15] = regles.regle_sans_coupe(ecarts, ips, raccord)
    if decor is not None:
        r[17] = decor
    note["regles"] = regles.en_liste(r)
    note["fautes"] = ["règle %d : %s" % (n, r[n]["pourquoi"]) for n in REGLES_QUI_REPRENNENT
                      if (r.get(n) or {}).get("ok") is False]
    if (r.get(10) or {}).get("ok") is None:
        # Gardée faute de mieux (une prise fautive vaut moins qu'une inconnue), mais dite.
        note["non_juge"] = r.get(10, {}).get("pourquoi") or "règle 10 sans réponse"
    return note


COUPE_ESSAIS, COUPE_PAUSE_S = 3, 20   # l'image d'une coupe, redemandée sur panne passagère


def _depart_de_coupe(sid: str, i: int, precedent: str, payload: dict) -> bool:
    """Une coupe après un plan tourné : son image de départ est refaite depuis la
    DERNIÈRE image de ce plan, retouchée (même lieu, mêmes objets aux mêmes places ;
    cadrage et poses selon le plan), puis contrôlée comme une fin de plan (règles 6 à
    8). Demande du propriétaire, 02/10 (« code le 1 ») : au plan 5 de « Leila et un
    martien », l'image faite au découpage partait du plan 1, et le décor a sauté.
    Une panne passagère se redemande (COUPE_ESSAIS). Une image refusée ou impossible
    est écrite dans `departs_de_coupe` et arrête le film (ValueError) ; avec « tourner
    quand même » seulement, celle du découpage part (et arrête encore le film si elle a
    des fautes d'image au rapport d'avant tournage... sauf forcé). Rend True si l'image
    neuve part."""
    sc = video_h3.scenario_lire(sid)
    plan = sc["plans"][i]
    # `decoupage` : l'image d'avant, pour qu'un rejeu qui la renvoie ne retourne pas le plan (bug 18).
    note = {"plan": i + 1, "depart": None, "garde": plan.get("image_depart"), "decoupage": plan.get("image_depart"),
            "note": ""}
    try:
        chemin = _video_h3_octets(precedent)
        if not chemin:
            raise ValueError("la vidéo du plan précédent est introuvable.")
        # La fiche du décor (02/10), si le scénario en a une, donne le lieu, et la coupe change
        # franchement de cadrage par rapport à la fin du plan ; la dernière image donne l'instant.
        lieu = (sc.get("reglages") or {}).get("decor")
        fin = montage.derniere_image(chemin.read_bytes())
        # Avec la fiche du décor aussi (03/10) : le décor donne le lieu, la dernière image l'instant.
        decor = video_h3.depart_poser(base64.b64encode(fin).decode())
        ids = [f for f in (sc.get("fiches") or [sc.get("fiche")]) if f]
        corps = {"texte": video_h3.texte_depart(plan), "fiches": ids, "decor": decor, "lieu": lieu,
                 "coupe": True, "elements": plan.get("elements") or [],
                 "plans": [x["image_paroles"] for x in sc["plans"]], "plan": i + 1}
        for tour in range(video_h3.RACCORD_ESSAIS):
            # 02/10, film 4, plan 5 : « Google a refusé la demande d'image (HTTP 503) », une panne
            # passagère, et la coupe est partie de l'image du découpage (Tyler debout, d'avant les
            # corrections). Une panne passagère se redemande.
            d = asyncio.run(_depart_redemande(dict(corps)))
            image = video_h3.depart_lire(d["id"])
            note["depart"] = d["id"]
            arret = _controle_derniere_image(sid, i, image)
            if arret:
                raise ValueError("image refusée par le contrôle : " + arret)
            fautes = _controle_raccord(sid, i, fin, image, d.get("texte") or corps["texte"])
            if not fautes:
                break
            if tour == video_h3.RACCORD_ESSAIS - 1:
                raise ValueError("image refusée par le contrôle du raccord (redessinée %d fois) : %s"
                                 % (video_h3.RACCORD_ESSAIS, " ; ".join(fautes)))
            corps["a_eviter"] = fautes   # le redessin sait ce que le juge a vu (03/10)
        definition = str(payload.get("definition") or video_h3.DEFINITION_PAR_DEFAUT)
        recadree = base64.b64encode(montage.recadrer_image(image, *video_h3.DEFINITIONS[definition])).decode()
    except HTTPException as exc:
        note["note"] = "image de la coupe non refaite, celle du découpage part : %s" % exc.detail
    except (ValueError, KeyError, OSError, montage.MontageImpossible) as exc:
        note["note"] = "image de la coupe non refaite, celle du découpage part : %s" % exc
    else:
        if payload.get("mode") == "premiere":   # trop de photos pour tenir avec l'image
            payload.update(images=[recadree], description_premiere=d["texte"])
        else:
            payload.update(mode="references", depart_reference=recadree)
        plans = [dict(x) for x in video_h3.scenario_lire(sid)["plans"]]
        plans[i].update(image_depart=d["id"], description_depart=d["texte"])
        video_h3.scenario_noter(sid, plans=plans)
        note["garde"] = d["id"]
    sc = video_h3.scenario_lire(sid)
    video_h3.scenario_noter(sid, departs_de_coupe=(sc.get("departs_de_coupe") or []) + [note])
    # 02/10, même plan 5 : l'image du découpage date d'avant le tournage et d'avant les textes
    # corrigés ; elle ne part plus sans « tourner quand même ». Le film s'arrête, et se rejoue.
    if note["garde"] != note["depart"] and not sc.get("force"):
        raise ValueError("%s. Le film s'arrête plutôt que de partir de l'image du découpage, faite avant le "
                         "tournage : rejouez-le, ou relancez avec « tourner quand même »."
                         % note["note"].replace(", celle du découpage part", ""))
    # L'image du découpage repart : ses fautes d'image, laissées passer avant le tournage
    # parce qu'elle devait être refaite (`_departs_refaits`), arrêtent ici le film.
    fautes = [f for f in regles.non_suivies(sc.get("regles") or [], regles.NUMEROS["depart"]) if f[0] == i + 1]
    if note["garde"] != note["depart"] and fautes and not sc.get("force"):
        raise ValueError("%s ; et l'image du découpage ne suit pas les règles (%s). Retournez ce plan, ou "
                         "relancez avec « tourner quand même »." % (
                             note["note"], " ; ".join("règle %d : %s" % (n, pq) for _, n, pq in fautes)))
    return note["garde"] == note["depart"]


def _relayer_ensuite(a_tourner: list, i: int) -> bool:
    """V3 (12/10) : le plan i garde son latent si le plan suivant est une « suite » tournée (pas reprise), qu'il
    parle ou non (banc F : le latent porte la même voix d'un clip à l'autre)."""
    suivant = a_tourner[i + 1] if i + 1 < len(a_tourner) else None
    return bool(suivant and suivant.get("enchainement") == "suite" and "reprise" not in suivant)


def run_scenario_h3(sid: str, a_tourner: list):
    """Chaque plan attend le précédent ; chacun est recollé au film déjà tourné.
    Un plan repris est découpé dans l'ancien film, sans rien louer."""
    try:
        sc = video_h3.scenario_lire(sid)
        asyncio.run(_etiquettes_assurer(sc.get("fiches") or [sc.get("fiche")]))
    except Exception:   # sans étiquette, le nom reste : jamais le scénario arrêté pour elle
        log.exception("scénario %s : étiquettes des fiches", sid)
    precedent, en_attente, fins = None, None, []
    chaine_reprise = 0   # les plans repris depuis la dernière coupe (01/10)
    ips = video_h3.IMAGES_PAR_SECONDE
    # Les scénarios d'avant le 01/10 n'ont pas de lieu : ils étaient tous chez Modal.
    ou = video_h3.scenario_lire(sid).get("ou") or "modal"

    def poser_en_attente(n):
        # Les plans repris deviennent un film, pour que le plan suivant s'y recolle.
        return _film_h3(en_attente, {"mode": "reprise", "mode_titre": "Plans repris", "invite": "",
                                     "plans": n, "chaine": chaine_reprise, "scenario": sid},
                        "Scénario : plans repris")
    try:
        for i, p in enumerate(a_tourner):
            sc_avant = video_h3.scenario_lire(sid)
            if sc_avant.get("arret_demande"):
                # Le motif (plan fautif, ou plan par plan) s'affiche comme une erreur de la page.
                video_h3.scenario_noter(sid, etat="arrêté", **({"erreur": sc_avant["arret_motif"]}
                                                              if sc_avant.get("arret_motif") else {}))
                return
            try:
                if "reprise" in p:
                    r = p["reprise"]
                    source = _video_h3_octets(r["film"])
                    if not source:
                        raise ValueError("le film du scénario d'origine est introuvable.")
                    morceau = montage.extraire(source.read_bytes(), r["de"], r["a"])
                    if en_attente is None and precedent:
                        en_attente = _video_h3_octets(precedent).read_bytes()
                    en_attente = morceau if en_attente is None else montage.recoller_son(en_attente, morceau, 0)
                    precedent = None
                    chaine_reprise = 1 if p["enchainement"] == "coupe" else chaine_reprise + 1
                    fins.append((fins[-1] if fins else 0) + r["a"] - r["de"])
                    video_h3.scenario_noter(sid, fins_images=fins)
                    continue
                if en_attente is not None:
                    precedent, en_attente = poser_en_attente(i), None
                derniere = fin = None
                if p["enchainement"] == "coupe" and precedent:
                    _depart_de_coupe(sid, i, precedent, p["payload"])
                if p["enchainement"] == "suite":
                    chemin = _video_h3_octets(precedent)
                    if not chemin:
                        raise ValueError("la vidéo du plan précédent est introuvable.")
                    fin_vue = montage.derniere_image(chemin.read_bytes())
                    arret = _controle_derniere_image(sid, i, fin_vue)
                    if arret:
                        raise ValueError(arret)
                    derniere, fin = _derniere_et_raccord(chemin.read_bytes(), fin_vue, _ambiance_du_lieu(p["payload"]))
            except HTTPException as exc:
                video_h3.scenario_noter(sid, etat="échoué", erreur=f"Plan {i + 1} : {exc.detail}")
                return
            except (ValueError, montage.MontageImpossible) as exc:
                video_h3.scenario_noter(sid, etat="échoué", erreur=f"Plan {i + 1} : {exc}")
                return
            premiere = fins[-1] if fins else 0
            prises = []
            for essai in range(1 + (REPRISES_AUTO_MAX if ou == "maison" else 0)):
                # Une reprise : même départ, même texte, autre graine.
                payload = p["payload"] if not essai else dict(p["payload"], graine=None)
                try:
                    if p["enchainement"] == "suite":
                        latent = _latent_garde(precedent)
                        plan = video_h3.preparer_prolonger(
                            payload, read_job(precedent), derniere, fin_b64=fin,
                            latent_b64=base64.b64encode(latent.read_bytes()).decode() if latent else None)
                        retirer = video_h3.images_a_retirer(plan)
                    else:
                        plan, retirer = video_h3.preparer(payload), 0
                    if _relayer_ensuite(a_tourner, i):
                        video_h3.garder_latent_relais(plan["demande"])
                    # `plans` dit ici le rang dans le film ; `chaine`, les plans depuis la
                    # dernière coupe, que la limite de PLANS_MAX compte (01/10 : plan 6
                    # refusé, « déjà 4 plans », juste après la coupe du plan 5).
                    plan["resume_public"].update({"chaine": plan["resume_public"].get("plans") or 1,
                                                  "plans": i + 1, "scenario": sid,
                                                  "traduit_en_anglais": p.get("traduit", False)})
                    jid, args = _travail_h3(plan, precedent, retirer, ou)
                except HTTPException as exc:
                    video_h3.scenario_noter(sid, etat="échoué", erreur=f"Plan {i + 1} : {exc.detail}")
                    return
                except (ValueError, montage.MontageImpossible) as exc:
                    video_h3.scenario_noter(sid, etat="échoué", erreur=f"Plan {i + 1} : {exc}")
                    return
                travaux = video_h3.scenario_lire(sid)["travaux"]
                video_h3.scenario_noter(sid, travaux=(travaux[:-1] if essai else travaux) + [jid])
                run_video_h3(*args)
                job = read_job(jid)
                if job.get("status") != "succeeded":
                    if prises:
                        break  # la première prise reste : une reprise ratée n'arrête pas le film
                    video_h3.scenario_noter(sid, etat="échoué", erreur=f"Plan {i + 1} : "
                                            + (job.get("error") or "échec, voir son journal."))
                    return
                # Jugé aussi chez Modal (02/10, film 4 : deux prises fautives du plan 2, une coupe
                # cachée puis des paroles non écrites, passées sans un mot) ; le jugement est gratuit.
                prises.append(_juger_plan_tourne(sid, i, jid, premiere))
                if not prises[-1]["fautes"] or video_h3.scenario_lire(sid).get("arret_demande"):
                    break
            # La prise gardée : la moins fautive ; à égalité, la première.
            garde = min(prises, key=lambda x: len(x["fautes"]))
            jid = garde["travail"]
            sc = video_h3.scenario_lire(sid)
            maj = {"travaux": sc["travaux"][:-1] + [jid],
                   "controles_plans": (sc.get("controles_plans") or []) + prises}
            if len(prises) > 1:
                maj["reprises_auto"] = (sc.get("reprises_auto") or []) + [
                    {"plan": i + 1, "prises": [x["travail"] for x in prises], "garde": jid}]
            # Chez Modal, une reprise se paie : un plan fautif arrête le film pour qu'on décide,
            # au lieu de bâtir le plan suivant dessus. Et, réglage « plan par plan » (demande du
            # propriétaire, 02/10 : « tu valides (ou pas) chaque plan avant de passer au suivant »),
            # chaque plan neuf arrête le film ; `/rejouer` reprend les plans faits sans rien louer.
            # Le dernier plan n'arrête rien : le film se finit (musique), et un scénario réussi
            # se rejoue ; ses fautes restent dans `controles_plans`.
            motif = None
            if i == len(a_tourner) - 1:
                pass
            elif garde["fautes"] and ou != "maison" and not sc.get("force"):
                motif = "Plan %d à revoir : %s" % (i + 1, " ; ".join(garde["fautes"]))
            elif (sc.get("reglages") or {}).get("plan_par_plan"):
                motif = "Plan %d tourné : à valider avant le suivant (plan par plan)." % (i + 1)
            if motif:
                maj.update(arret_demande=True, arret_motif=motif)
            video_h3.scenario_noter(sid, **maj)
            job = read_job(jid)
            precedent = jid
            fins.append(round(float((job.get("video") or {}).get("secondes") or 0) * ips))
            video_h3.scenario_noter(sid, fins_images=fins)
        if en_attente is not None:
            precedent = poser_en_attente(len(a_tourner))
        precedent = _egaliser_scenario(sid, precedent, fins, ips,
                                       video_h3.scenario_lire(sid).get("ambiance_plans_db"))
        try:
            precedent = _musique_du_scenario(sid, precedent, fins, ips)
        except (ValueError, montage.MontageImpossible, HTTPException) as exc:
            video_h3.scenario_noter(sid, etat="échoué", film=precedent,
                                    erreur="Film tourné, mais la musique n'a pas pu être posée : "
                                    + str(getattr(exc, "detail", exc)))
            return
        video_h3.scenario_noter(sid, etat="réussi", film=precedent)
    finally:
        _SCENARIOS_VIVANTS.discard(sid)


@app.get("/video-h3/scenarios")
def video_h3_scenarios(authorization: Optional[str] = Header(default=None)):
    """Les scénarios de ce Studio, du plus récent au plus ancien."""
    _h3_ou_404()
    auth(authorization)
    liste = []
    for p in sorted(video_h3.DOSSIER_SCENARIOS.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            sc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        liste.append({"id": sc.get("id"), "etat": sc.get("etat"), "cree_a": sc.get("cree_le"),
                      "plans": len(sc.get("plans") or []), "debut": (sc.get("plans") or [{}])[0].get(
                          "image_paroles", "")[:80]})
    return {"scenarios": liste}


@app.get("/video-h3/scenario/{sid}")
def video_h3_scenario(sid: str, authorization: Optional[str] = Header(default=None)):
    _h3_ou_404()
    auth(authorization)
    try:
        sc = video_h3.scenario_lire(sid)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    if sc["etat"] == "en cours" and sid not in _SCENARIOS_VIVANTS:
        sc["etat"] = "interrompu"
        sc["erreur"] = "Le Studio a redémarré pendant le tournage : relancez le scénario."
    sc["statuts"] = []
    for jid in sc["travaux"]:
        try:
            j = read_job(jid)
            sc["statuts"].append({"id": jid, "status": j.get("status"), "etape": j.get("etape", "")})
        except HTTPException:
            sc["statuts"].append({"id": jid, "status": "introuvable", "etape": ""})
    if sc.get("film"):
        sc["video_url"] = f"/video/jobs/{sc['film']}/fichier?cle={jeton_video(sc['film'])}"
    return sc


@app.post("/video-h3/scenario/{sid}/ambiance")
async def video_h3_scenario_ambiance(sid: str, request: Request, authorization: Optional[str] = Header(default=None)):
    """{plans_db: [dB par plan]} : le fond sonore refait depuis le film brut, avec un réglage à la
    main par plan (propriétaire, 02/10 : « un bouton d'ajustement manuel pour chaque clip si
    besoin »), puis la musique reposée. Rien n'est loué."""
    _h3_ou_404()
    auth(authorization)
    try:
        corps = await request.json()
    except ValueError:
        corps = {}
    sc = _scenario_tourne(sid)
    if sid in _SCENARIOS_VIVANTS:
        raise HTTPException(409, "Le scénario tourne encore : réglez le fond quand il est fini.")
    try:
        ajustements = montage.ajustements_valides(corps.get("plans_db"), len(sc["plans"]))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    fins, ips = _fins_images(sc), video_h3.IMAGES_PAR_SECONDE
    brut = _film_du_scenario(sc)
    video_h3.scenario_noter(sid, ambiance_plans_db=ajustements)
    film = await asyncio.to_thread(_egaliser_scenario, sid, brut, fins, ips, ajustements)
    erreur = (video_h3.scenario_lire(sid).get("ambiance") or {}).get("erreur")
    if erreur:
        raise HTTPException(500, "Le fond sonore n'a pas pu être réglé : " + erreur)
    try:
        film = await asyncio.to_thread(_musique_du_scenario, sid, film, fins, ips)
    except (ValueError, montage.MontageImpossible, HTTPException) as exc:
        raise HTTPException(409, "Fond réglé, mais la musique n'a pas pu être reposée : "
                                 + str(getattr(exc, "detail", exc))) from exc
    sc = video_h3.scenario_noter(sid, film=film)
    return {"ambiance": sc.get("ambiance"), "plans_db": ajustements, "film": film,
            "video_url": f"/video/jobs/{film}/fichier?cle={jeton_video(film)}"}


@app.post("/video-h3/scenario/{sid}/arreter")
def video_h3_scenario_arreter(sid: str, authorization: Optional[str] = Header(default=None)):
    """Aucun plan de plus ; le plan en cours est arrêté comme par son propre bouton."""
    _h3_ou_404()
    auth(authorization)
    try:
        sc = video_h3.scenario_noter(sid, arret_demande=True)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    en_cours = [j for j in sc["travaux"] if read_job(j).get("status") in ("queued", "running")]
    return {"arret_demande": True,
            "plan_en_cours": arreter_job(en_cours[-1], authorization) if en_cours else None}


# --- Fiches de casting (PLAN 18.9) : un personnage et ses images, gardés ici ---

def _fiche_publique(fiche: dict, avec_images: bool = True) -> dict:
    d = {k: fiche[k] for k in ("id", "nom", "description", "cree_le")}
    d["genre"] = fiche.get("genre") or "personne"
    d["images"] = {a: video_h3.fiche_image_data_url(fiche["id"], a) if avec_images else True
                   for a in video_h3.ANGLES if a in fiche.get("images", {})}
    d["planche"] = (video_h3.fiche_planche_data_url(fiche["id"]) if avec_images else True) \
        if fiche.get("planche") else None
    # Les tenues gardées et leurs vues (lot 3, 20/10), dans l'ordre de VUES_TENUE.
    d["tenues"] = [{"tenue": t["tenue"], "vues": [v for v in video_h3.VUES_TENUE if v in (t.get("vues") or {})]}
                   for t in (fiche.get("tenues") or {}).values()]
    # Les essais refusés par le juge (lot 5, 20/10) : leur nombre ; la page les liste par …/refusees.
    d["refusees"] = len(video_h3.fiche_refusees(fiche["id"]))
    d["voix"] = None
    son = video_h3.fiche_voix(fiche["id"]) if fiche.get("voix") else None
    if son:
        d["voix"] = dict(fiche["voix"], son="data:audio/wav;base64," + base64.b64encode(son).decode()
                         if avec_images else True)
    # La même voix dans d'autres langues (30/09).
    d["voix_langues"] = {}
    for langue, infos in (fiche.get("voix_langues") or {}).items():
        son = video_h3.fiche_voix(fiche["id"], langue) if avec_images else b"-"
        if son:
            d["voix_langues"][langue] = dict(infos, son="data:audio/wav;base64," + base64.b64encode(son).decode()
                                             if avec_images else True)
    return d


def _fiche_ou_400(action):
    try:
        return action()
    except video_h3.NomDeFichePris as exc:   # lot 12 (b)
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(404 if "inconnue" in str(exc) else 400, str(exc)) from exc


@app.get("/video-h3/fiches")
def video_h3_fiches(authorization: Optional[str] = Header(default=None)):
    _h3_ou_404()
    auth(authorization)
    return {"fiches": video_h3.fiches_liste(),
            "angles": {a: titre for a, (titre, _) in video_h3.ANGLES.items()}}


@app.post("/video-h3/fiches")
async def video_h3_fiche_creer(request: Request, authorization: Optional[str] = Header(default=None)):
    """Une fiche vide ; la page fabrique ensuite ses images, angle par angle. `vues: true` (fiche objet seulement,
    lot 2 du 20/10) : son image sera la planche à vues."""
    _h3_ou_404()
    auth(authorization)
    corps = await request.json()
    fiche = _fiche_ou_400(lambda: video_h3.fiche_creer(corps.get("nom", ""), corps.get("description", ""),
                                                       corps.get("genre") or "personne", corps.get("vues") is True))
    return _fiche_publique(fiche)


@app.get("/video-h3/fiches/{fid}")
def video_h3_fiche(fid: str, authorization: Optional[str] = Header(default=None)):
    _h3_ou_404()
    auth(authorization)
    return _fiche_publique(_fiche_ou_400(lambda: video_h3.fiche_lire(fid)))


@app.delete("/video-h3/fiches/{fid}")
def video_h3_fiche_supprimer(fid: str, authorization: Optional[str] = Header(default=None)):
    _h3_ou_404()
    auth(authorization)
    _fiche_ou_400(lambda: video_h3.fiche_supprimer(fid))
    return {"supprimee": fid}


@app.post("/video-h3/fiches/{fid}/images/{angle}")
async def video_h3_fiche_image(fid: str, angle: str, request: Request,
                               authorization: Optional[str] = Header(default=None)):
    """Crée (ou rejoue) une image de la fiche par le moteur `ou` (routeur ou maison, exigé ; lot A, 20/10), jugée,
    ou pose l'image téléversée si la page en envoie une (champ `image`). Le portrait de face note le moteur de la
    fiche ; une autre image demandée à un autre moteur : 409 (lot C)."""
    _h3_ou_404()
    auth(authorization)
    try:
        corps = await request.json()
    except ValueError:
        corps = {}
    fiche = _fiche_ou_400(lambda: video_h3.fiche_lire(fid))
    image = corps.get("image") if isinstance(corps, dict) else None
    controle = None
    if not image:
        ou = _ou_fiche(corps)
        _moteur_de_la_fiche(fiche, ou)
        demande = _fiche_ou_400(lambda: video_h3.fiche_demande_image(fiche, angle))
        genre = fiche.get("genre") or "personne"
        portrait = (video_h3.fiche_image_data_url(fid, video_h3.ANGLE_DEPART)
                    if genre == "personne" and angle != video_h3.ANGLE_DEPART else None)
        image, controle = await _image_de_fiche(demande, ou, genre, {
            "description": fiche["description"], "portrait": bool(portrait), "vues": bool(fiche.get("vues"))},
            portrait, fid, angle)
    elif corps.get("visage"):
        # « Recadrer sur le visage » (essai du 28/09) : une photo où le
        # visage est petit ne donne pas la ressemblance.
        try:
            octets = base64.b64decode(str(image).split(",", 1)[-1], validate=False)
        except ValueError as exc:
            raise HTTPException(400, "Image illisible.") from exc
        gros_plan = await _gros_plan_visage(octets)
        if gros_plan is None:
            raise HTTPException(400, "Aucun visage trouvé sur cette photo : envoyez-la sans recadrage, "
                                     "ou une photo où le visage se voit.")
        image = _data_url(gros_plan)
    fiche = _fiche_ou_400(lambda: video_h3.fiche_poser_image(fid, angle, image))
    if controle is None:
        return _fiche_publique(fiche)
    if angle == video_h3.ANGLE_DEPART:
        fiche = video_h3.fiche_noter_moteur(fid, ou)
    return dict(_fiche_publique(fiche), controle=controle)


@app.post("/video-h3/fiches/{fid}/tenue")
async def video_h3_fiche_tenue(fid: str, request: Request, authorization: Optional[str] = Header(default=None)):
    """{tenue, ou} → la photo en pied de la tenue et ses vues (video_h3.VUES_TENUE), faites par le moteur de la fiche,
    jugées, gardées (20/10, lot B ; avant, seuls le tournage et le tour 360° les faisaient). Celles déjà gardées ne
    sont pas refaites. Un refus (429 de Google, juge) arrête net : le détail et le journal disent combien d'images
    sont faites et combien restent."""
    _h3_ou_404()
    auth(authorization)
    try:
        corps = await request.json()
    except ValueError:
        corps = {}
    ou = _ou_fiche(corps)
    fiche = _fiche_ou_400(lambda: video_h3.fiche_lire(fid))
    tenue = " ".join(str(corps.get("tenue") or "").split())
    if not tenue:
        raise HTTPException(400, "Dites la tenue (« tenue »).")
    if video_h3.fiche_est_objet(fiche):
        raise HTTPException(400, "Une tenue est celle d'une personne.")
    if video_h3.ANGLE_DEPART not in fiche.get("images", {}):
        raise HTTPException(400, "Créez d'abord le portrait de face : la tenue part de lui.")
    _moteur_de_la_fiche(fiche, ou)
    faites = []
    try:
        photo, _reprise = await _photo_de_tenue(fid, tenue, ou, faites)
        vues = await _vues_de_tenue(fid, tenue, photo, ou, faites)
    except HTTPException as exc:
        gardees = int(bool(video_h3.fiche_tenue_image(fid, tenue))) + sum(
            1 for v in video_h3.VUES_TENUE if video_h3.fiche_tenue_vue(fid, tenue, v))
        bilan = "%d images faites, %d restent ; rien de plus n'est demandé." % (
            len(faites), 1 + len(video_h3.VUES_TENUE) - gardees)
        log.warning("tenue de la fiche %s arrêtée : %s %s", fid, exc.detail, bilan)
        raise HTTPException(exc.status_code, "%s %s" % (exc.detail, bilan)) from exc
    return {"fiche": _fiche_publique(video_h3.fiche_lire(fid)), "tenue": tenue, "faites": len(faites),
            "vues": list(vues), "controle": dict(faites)}


def _vue_de_tenue_400(vue: str) -> None:
    if vue != "photo" and vue not in video_h3.VUES_TENUE:
        raise HTTPException(400, "Vue de tenue inconnue : « photo » ou %s." % ", ".join(video_h3.VUES_TENUE))


@app.post("/video-h3/fiches/{fid}/tenue/{vue}")
async def video_h3_fiche_tenue_poser(fid: str, vue: str, request: Request,
                                     authorization: Optional[str] = Header(default=None)):
    """{tenue, image} → pose un fichier choisi comme photo en pied de la tenue (`vue` = « photo ») ou comme une de
    ses vues (video_h3.VUES_TENUE), comme images/{angle} pose un fichier téléversé : ni moteur ni juge (lot 3,
    20/10 : les vues de 3/4 retenues par le propriétaire au banc des angles)."""
    _h3_ou_404()
    auth(authorization)
    _vue_de_tenue_400(vue)
    try:
        corps = await request.json()
    except ValueError:
        corps = {}
    corps = corps if isinstance(corps, dict) else {}
    tenue = " ".join(str(corps.get("tenue") or "").split())
    image = corps.get("image")
    if not tenue or not image:
        raise HTTPException(400, "Dites la tenue (« tenue ») et joignez l'image (« image »).")
    if video_h3.fiche_est_objet(_fiche_ou_400(lambda: video_h3.fiche_lire(fid))):
        raise HTTPException(400, "Une tenue est celle d'une personne.")
    if vue == "photo":
        return _fiche_publique(_fiche_ou_400(lambda: video_h3.fiche_poser_tenue(fid, tenue, image)))
    return _fiche_publique(_fiche_ou_400(lambda: video_h3.fiche_poser_tenue_vue(fid, tenue, vue, image)))


@app.delete("/video-h3/fiches/{fid}/tenue/{vue}")
def video_h3_fiche_tenue_retirer(fid: str, vue: str, tenue: str = "",
                                 authorization: Optional[str] = Header(default=None)):
    """Retire une vue de la tenue `?tenue=…`, ou sa photo (« photo ») avec toutes ses vues (lot 3, 20/10)."""
    _h3_ou_404()
    auth(authorization)
    _vue_de_tenue_400(vue)
    return _fiche_publique(_fiche_ou_400(lambda: video_h3.fiche_retirer_tenue_vue(fid, tenue, vue)))


def _image_de_fiche_servie(chemin) -> FileResponse:
    return FileResponse(chemin, media_type=video_h3._TYPES[chemin.suffix])


@app.get("/video-h3/fiches/{fid}/tenue/{vue}")
def video_h3_fiche_tenue_image(fid: str, vue: str, tenue: str = "",
                               authorization: Optional[str] = Header(default=None)):
    """La photo en pied de la tenue `?tenue=…` (« photo ») ou une de ses vues, telle quelle : les vignettes de la page
    (lot 5, 20/10 : le propriétaire ne voyait aucune image de tenue), sans data-URI dans la fiche."""
    _h3_ou_404()
    auth(authorization)
    _vue_de_tenue_400(vue)
    return _image_de_fiche_servie(_fiche_ou_400(lambda: video_h3.fiche_tenue_fichier(fid, tenue, vue)))


@app.get("/video-h3/fiches/{fid}/refusees")
def video_h3_fiche_refusees(fid: str, authorization: Optional[str] = Header(default=None)):
    """Les essais refusés par le juge (lot 4), avec leurs fautes tirées de juge.jsonl (lot 5, 20/10)."""
    _h3_ou_404()
    auth(authorization)
    return {"refusees": _fiche_ou_400(lambda: video_h3.fiche_refusees(fid))}


@app.get("/video-h3/fiches/{fid}/refusees/{nom}")
def video_h3_fiche_refusee(fid: str, nom: str, authorization: Optional[str] = Header(default=None)):
    _h3_ou_404()
    auth(authorization)
    return _image_de_fiche_servie(_fiche_ou_400(lambda: video_h3.fiche_refusee_fichier(fid, nom)))


@app.post("/video-h3/fiches/{fid}/voix")
async def video_h3_fiche_voix(fid: str, request: Request, authorization: Optional[str] = Header(default=None)):
    """Le profil voix du personnage (29/09) : un exemple à cloner envoyé par la page
    (`son`, avec `droit` coché), ou une voix générée par la voix du Studio dans la
    langue du personnage (`generer` : "French" ou "English"). Gratuit."""
    _h3_ou_404()
    auth(authorization)
    try:
        corps = await request.json()
    except ValueError:
        corps = {}
    corps = corps if isinstance(corps, dict) else {}
    _fiche_ou_400(lambda: video_h3.fiche_lire(fid))
    langue = corps.get("generer")
    if langue:
        if langue not in video_h3.PHRASE_VOIX:
            raise HTTPException(400, "La voix générée existe en français et en anglais.")
        son, source = await _voix_du_studio(video_h3.PHRASE_VOIX[langue]), "generee"
    else:
        # La voix d'une vraie personne : seulement avec son accord (ou la sienne).
        if corps.get("droit") is not True:
            raise HTTPException(400, "Cochez « j'ai le droit d'utiliser cette voix » : la vôtre, "
                                     "ou celle d'une personne d'accord.")
        # La langue de l'exemple est dite par la page (règle 4, 30/09).
        langue = corps.get("langue")
        if langue not in video_h3.LANGUES_PAROLES:
            raise HTTPException(400, "Dites dans quelle langue parle cet exemple de voix.")
        try:
            son = base64.b64decode(str(corps.get("son") or "").split(",", 1)[-1], validate=False)
        except ValueError as exc:
            raise HTTPException(400, "Son illisible.") from exc
        if not son or len(son) > video_h3.VOIX_MAX_OCTETS:
            raise HTTPException(400, "Envoyez un son de 20 Mo au plus.")
        source = "exemple"
    try:
        wav, duree = await asyncio.to_thread(montage.voix_de_reference, son, video_h3.VOIX_MAX_S)
    except montage.MontageImpossible as exc:
        raise HTTPException(400, str(exc)) from exc
    return _fiche_publique(_fiche_ou_400(lambda: video_h3.fiche_poser_voix(fid, wav, duree, source, langue)))


@app.delete("/video-h3/fiches/{fid}/voix")
def video_h3_fiche_voix_retirer(fid: str, authorization: Optional[str] = Header(default=None)):
    _h3_ou_404()
    auth(authorization)
    return _fiche_publique(_fiche_ou_400(lambda: video_h3.fiche_retirer_voix(fid)))


# --- La voix d'une fiche dans une autre langue (30/09) ---------------------------
# Demande du propriétaire : « Leila part d'une voix française et la transforme en anglais,
# à l'inverse pour l'américain ». FireRedTTS3 lit la phrase neutre de l'autre langue avec
# le timbre de la fiche (voix_langue.py) ; le Whisper du Studio vérifie ensuite qu'elle
# dit bien la phrase avant qu'elle soit posée.
VOIX_LANGUE_SEUIL = 0.8   # part des mots de la phrase entendus


def _transcrire_voix(octets: bytes) -> str | None:
    """Ce que dit un son (Whisper du Studio, par le routeur) ; None si l'écoute manque."""
    cle = os.getenv("FREE_TIER_MANAGER_KEY", "").strip()
    if not cle:
        return None
    try:
        r = httpx.post(ROUTEUR_INTERNE + "/v1/audio/transcriptions",
                       headers={"Authorization": "Bearer " + cle, "X-Studio-Interne": "1"},
                       files={"file": ("voix.wav", octets, "audio/wav")}, data={"model": "whisper-1"},
                       timeout=300)
        t = r.json().get("text") if r.status_code < 400 else None
    except (httpx.HTTPError, ValueError, AttributeError):
        return None
    return t if isinstance(t, str) else None


def _artefact(job: dict, nom: str) -> bytes | None:
    for a in job.get("artifacts") or []:
        if a.get("name") == nom or str(a.get("name", "")).endswith("-" + nom):
            m = ART / f"{a['id']}.json"
            if m.exists():
                p = ART / json.loads(m.read_text(encoding="utf-8"))["path"]
                if p.is_file() and not p.is_symlink():
                    return p.read_bytes()
    return None


def run_voix_langue(jid: str, fid: str, langue: str, code: str) -> None:
    """Le clonage chez Modal (encaissé même en échec), puis l'écoute, puis la fiche."""
    debut = time.time()
    job = read_job(jid)
    job.update({"status": "running", "started_at": debut, "provider_effective": "modal"})
    write_job(jid, job)
    try:
        finish_execution(jid, "modal", modal_execute(
            jid, code, True, True, gpu_type=voix_langue.GPU_MODAL, timeout_s=voix_langue.DUREE_MAX_S,
            memory_mb=voix_langue.MEMOIRE_MB, paquets=voix_langue.PAQUETS_MODAL, apt=voix_langue.APT_MODAL,
            commandes=voix_langue.COMMANDES_MODAL, volume=voix_langue.VOLUME_MODELES,
            usage=None))   # compté juste en dessous
    except BackendUnavailable as exc:
        terminer_en_echec(jid, str(exc)[:1000])
    finally:
        etat = voix_langue.budget_consommer(time.time() - debut, cle=jid)
        job = read_job(jid)
        job["budget"] = etat
        write_job(jid, job)
    job = read_job(jid)
    if job.get("status") != "succeeded":
        return
    wav = _artefact(job, "voix.wav")
    erreur = None
    try:
        if not wav:
            raise ValueError("La machine louée n'a pas rendu de voix.")
        propre, duree = montage.voix_de_reference(wav, video_h3.VOIX_MAX_S)
        phrase = video_h3.PHRASE_VOIX[langue]
        entendu = _transcrire_voix(propre)
        ecoute = video_h3.comparer_paroles("« %s »" % phrase, entendu or "") if entendu is not None else None
        if ecoute and (ecoute.get("part") or 0) < VOIX_LANGUE_SEUIL:
            raise ValueError("La voix clonée ne dit pas la phrase (%d %% des mots entendus : « %s ») : "
                             "elle n'est pas posée." % (round(100 * (ecoute.get("part") or 0)), entendu[:200]))
        infos = {"source": "clonee", "moteur": "%s@%s" % (voix_langue.MODELE["hf"], voix_langue.MODELE["revision"][:12]),
                 "ecoute": None if ecoute is None else {"part": ecoute.get("part"), "entendu": entendu[:300]}}
        video_h3.fiche_poser_voix_langue(fid, langue, propre, duree, infos)
    except (ValueError, montage.MontageImpossible) as exc:
        erreur = str(exc)
    job = read_job(jid)
    if erreur:
        job.update({"status": "failed", "error": erreur[:1000]})
    else:
        job["voix_posee"] = {"fiche": fid, "langue": langue}
    write_job(jid, job)


@app.post("/video-h3/fiches/{fid}/voix/langue")
async def video_h3_fiche_voix_langue(fid: str, request: Request, authorization: Optional[str] = Header(default=None)):
    """{langue} : la voix de la fiche, clonée dans cette langue par FireRedTTS3 sur Modal.
    Rien n'est loué si le prix au pire dépasse ce qui reste."""
    _h3_ou_404()
    auth(authorization)
    try:
        corps = await request.json()
    except ValueError:
        corps = {}
    langue = str((corps if isinstance(corps, dict) else {}).get("langue") or "")
    fiche = _fiche_ou_400(lambda: video_h3.fiche_lire(fid))
    voix = fiche.get("voix") or {}
    if not voix.get("langue"):
        raise HTTPException(400, "Posez d'abord la voix de la fiche, avec sa langue.")
    if langue not in video_h3.PHRASE_VOIX:
        raise HTTPException(400, "La voix clonée existe en français et en anglais.")
    if langue == voix["langue"]:
        raise HTTPException(400, "La voix de la fiche est déjà dans cette langue.")
    son = video_h3.fiche_voix(fid)
    # Le texte dit par la voix d'origine : la phrase du Studio, sinon ce qu'en entend Whisper.
    texte = video_h3.PHRASE_VOIX.get(voix["langue"]) if voix.get("source") == "generee" else None
    if not texte:
        texte = await asyncio.to_thread(_transcrire_voix, son)
    if not texte or not texte.strip():
        raise HTTPException(503, "L'écoute du Studio n'a pas pu lire la voix d'origine : réessayez plus tard.")
    try:
        code = voix_langue.construire_script(voix_langue.demande(
            son, texte, voix["langue"], video_h3.PHRASE_VOIX[langue], langue))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    _modal_ou_refus()
    try:
        devis = voix_langue.budget_verifier()
    except budget_modal.BudgetDepasse as exc:
        raise HTTPException(429, str(exc)) from exc
    jid = uuid.uuid4().hex
    write_job(jid, {
        "id": jid, "provider": "modal", "title": "Voix de %s en %s" % (fiche["nom"], video_h3.LANGUES_PAROLES[langue]),
        "gpu": True, "internet": True, "status": "queued", "created_at": time.time(), "artifacts": [],
        "voix_langue": {"fiche": fid, "langue": langue, "depuis": voix["langue"],
                        "cout_max_usd": devis.get("cout_max_usd")},
    })
    threading.Thread(target=run_voix_langue, args=(jid, fid, langue, code), daemon=True).start()
    return read_job(jid)


@app.delete("/video-h3/fiches/{fid}/voix/langue/{langue}")
def video_h3_fiche_voix_langue_retirer(fid: str, langue: str, authorization: Optional[str] = Header(default=None)):
    _h3_ou_404()
    auth(authorization)
    return _fiche_publique(_fiche_ou_400(lambda: video_h3.fiche_retirer_voix_langue(fid, langue)))


async def _voix_du_studio(texte: str) -> bytes:
    """La voix de lecture du Studio (Piper, par le routeur, sur ce PC) : une voix par
    langue, donc deux personnages de même langue ont le même timbre généré."""
    cle = os.getenv("FREE_TIER_MANAGER_KEY", "").strip()
    if not cle:
        raise HTTPException(503, "La voix du Studio n'est pas joignable d'ici (clé interne du routeur absente).")
    try:
        async with httpx.AsyncClient(timeout=120) as client:
            r = await client.post(ROUTEUR_INTERNE + "/v1/audio/speech",
                                  headers={"Authorization": "Bearer " + cle, "X-Studio-Interne": "1"},
                                  json={"input": texte})
    except httpx.HTTPError as exc:
        raise HTTPException(502, "La voix du Studio n'a pas répondu.") from exc
    if r.status_code >= 400 or not r.content:
        raise HTTPException(502, "La voix du Studio n'a pas pu lire la phrase.")
    return r.content


@app.post("/video-h3/fiches/{fid}/planche")
async def video_h3_fiche_planche(fid: str, request: Request, authorization: Optional[str] = Header(default=None)):
    """La planche de personnage : faite par le moteur `ou` de la fiche (routeur ou maison, exigé ; lot A, 20/10) à
    partir des photos de la fiche, jugée, ou posée telle quelle si la page en envoie une (`image`)."""
    _h3_ou_404()
    auth(authorization)
    try:
        corps = await request.json()
    except ValueError:
        corps = {}
    fiche = _fiche_ou_400(lambda: video_h3.fiche_lire(fid))
    image = corps.get("image") if isinstance(corps, dict) else None
    if image:
        return _fiche_publique(_fiche_ou_400(lambda: video_h3.fiche_poser_planche(fid, image)))
    ou = _ou_fiche(corps)
    _moteur_de_la_fiche(fiche, ou)
    demande = _fiche_ou_400(lambda: video_h3.fiche_demande_planche(fiche))
    genre = fiche.get("genre") or "personne"
    image, controle = await _image_de_fiche(demande, ou, genre, {
        "description": fiche["description"], "planche": True, "vues": True}, fid=fid, vue="planche")
    return dict(_fiche_publique(_fiche_ou_400(lambda: video_h3.fiche_poser_planche(fid, image))), controle=controle)


@app.delete("/video-h3/fiches/{fid}/planche")
def video_h3_fiche_planche_retirer(fid: str, authorization: Optional[str] = Header(default=None)):
    _h3_ou_404()
    auth(authorization)
    return _fiche_publique(_fiche_ou_400(lambda: video_h3.fiche_retirer_planche(fid)))


def _data_url(octets: bytes) -> str:
    type_mime = "image/png" if octets.startswith(b"\x89PNG") else (
        "image/webp" if octets[8:12] == b"WEBP" else "image/jpeg")
    return "data:%s;base64,%s" % (type_mime, base64.b64encode(octets).decode())


async def _boite_visage(octets: bytes, qui: str = "", ou: str = ""):
    """La boîte (x0, y0, x1, y1, en fractions) du visage de `qui`, ou None."""
    return video_h3.lire_visage(await _chat_du_studio(video_h3.consigne_visage(qui, ou), "la recherche du visage",
                                                      images=[_data_url(octets)]))


async def _gros_plan_visage(octets: bytes, qui: str = "", ou: str = "", visage=None):
    """Le gros plan du visage de `qui` (sinon du visage principal), en PNG ; None si le
    modèle qui voit n'en trouve pas. `visage` : sa boîte, déjà trouvée."""
    visage = visage or await _boite_visage(octets, qui, ou)
    if visage is None:
        return None
    try:
        return await asyncio.to_thread(montage.recadrer_zone, octets, video_h3.zone_gros_plan(visage))
    except montage.MontageImpossible:
        return None


@app.post("/video-h3/depart/{did}/comparer")
async def video_h3_depart_comparer(did: str, request: Request,
                                   authorization: Optional[str] = Header(default=None)):
    """Le visage d'une image de départ à côté des photos d'une fiche, et l'avis du
    modèle qui voit sur la ressemblance. Gratuit."""
    _h3_ou_404()
    auth(authorization)
    corps = await request.json()
    try:
        depart = video_h3.depart_lire(did)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    return await _comparer_visage(depart, str((corps or {}).get("fiche") or ""))


@app.post("/video-h3/visage/comparer")
async def video_h3_visage_comparer(request: Request, authorization: Optional[str] = Header(default=None)):
    """La même comparaison pour n'importe quelle image (`image`, data URL ou
    base64) : la première ou la dernière image d'un clip, quel que soit le mode."""
    _h3_ou_404()
    auth(authorization)
    corps = await request.json()
    corps = corps if isinstance(corps, dict) else {}
    try:
        image = base64.b64decode(str(corps.get("image") or "").split(",", 1)[-1], validate=False)
    except ValueError as exc:
        raise HTTPException(400, "Image illisible.") from exc
    if not image:
        raise HTTPException(400, "Aucune image à comparer.")
    return await _comparer_visage(image, str(corps.get("fiche") or ""))


async def _comparer_visage(depart: bytes, fid: str, ou: str = "") -> dict:
    references = [base64.b64decode(b) for b in _fiche_ou_400(lambda: video_h3.fiche_images(fid))]
    if not references:
        raise HTTPException(400, "La fiche n'a encore aucune photo à comparer.")
    # Le visage de CETTE fiche, nommé et décrit (audit du 30/09, réparation 3).
    fiche = video_h3.fiche_lire(fid)
    boite = await _boite_visage(depart, "%s (%s)" % (fiche["nom"], fiche["description"]), ou)
    visage = (await _gros_plan_visage(depart, visage=boite) if boite else None) or depart
    try:
        planche = await asyncio.to_thread(montage.planche_visages, references + [visage])
    except montage.MontageImpossible as exc:
        raise HTTPException(400, str(exc)) from exc
    # 02/10, film 4 : fin du plan 2 en plan large, Leila de profil, visage de 93 à 111 px sur
    # 1344 ; « faible » 3 fois sur 3, alors que c'est la Leila du plan 1 (« forte » 3 fois sur 3,
    # visage de 350 px). Trop petit, le visage ne se juge pas : ni bon, ni mauvais.
    if boite:
        try:
            largeur = round((boite[2] - boite[0]) * await asyncio.to_thread(montage.largeur_image, depart))
        except montage.MontageImpossible:
            largeur = None
        if largeur is not None and largeur < video_h3.VISAGE_MIN_PX:
            return {"planche": _data_url(planche), "ressemblance": video_h3.TROP_PETIT,
                    "ecarts": "Visage de %d px de large (moins de %d) : trop petit pour juger la ressemblance."
                              % (largeur, video_h3.VISAGE_MIN_PX)}
    avis = video_h3.lire_ressemblance(await _chat_du_studio(
        video_h3.consigne_ressemblance(len(references)), "l'avis sur la ressemblance",
        images=[_data_url(o) for o in references + [visage]]))
    return {"planche": _data_url(planche), **avis}


@app.delete("/video-h3/fiches/{fid}/images/{angle}")
def video_h3_fiche_image_retirer(fid: str, angle: str, authorization: Optional[str] = Header(default=None)):
    _h3_ou_404()
    auth(authorization)
    return _fiche_publique(_fiche_ou_400(lambda: video_h3.fiche_retirer_image(fid, angle)))


@app.get("/video-h3", response_class=HTMLResponse)
def video_h3_page():
    _h3_ou_404()
    return HTMLResponse(format_fr.avec_formateurs(video_h3.PAGE_HTML.replace("__CLE__", KEY)))


# --- Chanson ------------------------------------------------------------------
# Des paroles et un style, chantes par YuE2-3B. Meme principe que la video :
# Modal compte et refuse avant de lancer ; Kaggle est gratuit et reste coupe en
# contexte partage ; Colab recoit un carnet que la personne lance elle-meme.
# Le detail (modele, prix, script envoye au GPU, page) est dans chanson.py.


def jeton_chanson(jid: str) -> str:
    """Laissez-passer pour UN fichier, comme jeton_video : la balise <audio> ne
    sait pas envoyer d'en-tete, et la cle maitresse ne va jamais dans une adresse."""
    if not KEY:
        return ""
    return hmac.new(KEY.encode(), ("chanson:" + jid).encode(), hashlib.sha256).hexdigest()[:32]


def chanson_fichiers(jid: str) -> dict:
    """Retrouve le son, la partition et le resume parmi les artefacts du travail."""
    trouve = {}
    for art in read_job(jid).get("artifacts", []):
        nom = str(art.get("name", ""))
        if art.get("skipped") or not art.get("id"):
            continue
        for suffixe, cle in (("chanson.flac", "son"), ("partition.abc", "partition"), ("resume.json", "resume")):
            if nom.endswith(suffixe):
                trouve[cle] = art
    return trouve


def run_chanson(jid: str, code: str, ou: str):
    """Compose la chanson ; si elle devait se taire, l'écoute ensuite."""
    _composer_chanson(jid, code, ou)
    _ecouter_chanson(jid)


def _ecouter_chanson(jid: str) -> None:
    """Une chanson réussie qui ne devait pas chanter est écoutée (Whisper du routeur,
    gratuit) ; sa fiche dit à partir de quand une voix s'y entend (`chanson.premiere_voix`)."""
    job = read_job(jid)
    if job.get("status") != "succeeded" or not (job.get("chanson") or {}).get("sans_voix"):
        return
    ecoute = {"non_ecoutee": True}
    try:
        son = ART / chanson_fichiers(jid)["son"]["path"]
        passage = montage.son_du_passage(son.read_bytes(), 0.0, chanson.SECONDES_ECOUTE_MAX)
        # Deux écoutes : les mots que Whisper invente sur la musique changent de l'une à
        # l'autre, une vraie voix revient (01/10/2026, `chanson.voix_confirmee`).
        ecoutes = []
        for _ in range(2):
            d = _transcrire(passage)
            if d is not None:
                ecoutes.append(d.get("segments") or ([{"start": 0, "text": d.get("text")}]
                                                     if d.get("text") else []))
        if ecoutes:
            voix = chanson.voix_confirmee(ecoutes)
            ecoute = {"voix_des_s": voix[0], "entendu": voix[1]} if voix else {"voix_des_s": None}
            ecoute["ecoutes"] = len(ecoutes)
    except (KeyError, OSError, HTTPException, montage.MontageImpossible):
        pass
    job = read_job(jid)
    job["ecoute"] = ecoute
    write_job(jid, job)


def _composer_chanson(jid: str, code: str, ou: str):
    """Lance la chanson, puis encaisse le temps Modal reellement consomme, echec compris."""
    # « Ici, sans urgence » (01/10) : la chanson attend son tour dans la file de
    # la carte, fiche « en attente », avant d'être dite « en cours ».
    en_file = ou == "maison" and read_job(jid).get("attente_carte")
    if en_file and not attendre_la_carte(jid):
        return
    debut = time.time()
    job = read_job(jid)
    job.update({"status": "running", "started_at": debut, "provider_effective": ou,
                "attente_carte": False, "file_position": None})
    write_job(jid, job)
    try:
        if ou == "maison":
            # La carte d'ici (26/09/2026) : rien a encaisser, le `finally` ne
            # compte que Modal. Meme delai que chez Modal ; la duree reelle
            # sur la 4090 n'a pas ete chronometree.
            try:
                finish_execution(jid, "maison", maison_execute(jid, code, chanson.DUREE_MAX_S,
                                                               url=url_chanson()))
            finally:
                if en_file:
                    file_carte.rendre(jid)
            job = read_job(jid)
            if job.get("status") == "failed":
                job["voisins_a_l_echec"] = gpu_local.voisins()
                write_job(jid, job)
            return
        if ou == "kaggle":
            run_kaggle(jid, code, True, True, machine_shape=chanson.KAGGLE_MACHINE,
                       timeout_s=chanson.KAGGLE_DELAI_S)
            return
        donnees = modal_execute(
            jid, code, True, True,
            gpu_type=chanson.GPU_MODAL,
            timeout_s=chanson.DUREE_MAX_S,
            memory_mb=chanson.MEMOIRE_MB,
            paquets=chanson.PAQUETS_MODAL,
            volume=chanson.VOLUME_MODELES,
            # Compte par chanson.budget_verifier()/budget_consommer(), juste
            # au-dessus et juste en dessous : pas deux fois.
            usage=None,
        )
        finish_execution(jid, "modal", donnees)
    except BackendUnavailable as exc:
        terminer_en_echec(jid, str(exc)[:1000])
    finally:
        if ou == "modal":
            reste = chanson.budget_consommer(chanson.GPU_MODAL, time.time() - debut, cle=jid)
            job = read_job(jid)
            job["budget"] = reste
            write_job(jid, job)


async def corps_json(request: Request) -> dict:
    try:
        payload = await request.json()
    except ValueError as exc:
        raise HTTPException(400, "Corps JSON attendu.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Corps JSON attendu.")
    return payload


@app.get("/chanson/etat")
def chanson_etat(request: Request, authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    raison = contexte_partage(request)
    return {
        "budget": chanson.budget_lire(),
        "modele": chanson.MODELE,
        # La LoRA est un CHOIX offert a la personne : sa licence doit voyager
        # avec l'option pour s'afficher la ou l'on choisit, pas en note de pied.
        "lora": chanson.LORA,
        "durees": chanson.DUREES,
        "carte_modal": chanson.GPU_MODAL,
        "cout_max_modal_usd": round(chanson.prix_seconde(chanson.GPU_MODAL) * chanson.DUREE_MAX_S, 3),
        "modal_configure": modal_configured(),
        "kaggle_configure": kaggle_configured(),
        "kaggle_permis": raison is None,
        "kaggle_raison": raison,
        # « Ici, sans urgence » (01/10) : la machine de la chanson d'ici, ses poids.
        **dict(zip(("ici_possible", "ici_motif"), chanson_maison_prete())),
    }


@app.post("/chanson/creer")
async def chanson_creer(request: Request, authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    payload = await corps_json(request)
    ou = str(payload.get("ou") or "modal")
    duree = str(payload.get("duree") or "1")
    attente = ou == "ici"
    if attente:
        # « Ici, sans urgence » (01/10/2026) : la carte d'ici, quand elle sera
        # libre, dans la même file que les plans H3. Jamais chez le loueur.
        pas_ici = chanson_maison.pas_ici(duree, bool(payload.get("lora")), chanson_maison_prete)
        if pas_ici:
            raise HTTPException(409, pas_ici + " Choisissez Modal pour la faire tout de suite.")
        ou = "maison"
        placement = {"pourquoi": "Faite ici, gratuitement, quand la carte de cet ordinateur sera libre."}
    else:
        if ou not in ("modal", "kaggle"):
            ou = "modal"
        # La carte d'ici d'abord, si elle est prete et libre A CETTE SECONDE ;
        # sinon le loueur choisi, comme avant (26/09/2026, chanson_maison.py).
        placement = chanson_maison.decider(
            duree if duree in chanson.DUREES else "1", bool(payload.get("lora")),
            ou_calculer.reglage_lu(), chanson_maison_prete, gpu_local.utilisable,
            loueur=ou.capitalize())
        if placement["ou"] == chanson_maison.MAISON:
            ou = "maison"
    if ou == "kaggle":
        raison = contexte_partage(request)
        if raison:
            raise refus_kaggle(raison)
    try:
        plan = chanson.preparer(payload, ou)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    plan["resume_public"]["ou_pourquoi"] = placement["pourquoi"]

    # La carte d'ici ne demande ni jeton ni budget : aucune des deux gardes.
    if ou == "modal":
        if not modal_configured():
            raise HTTPException(503, "Modal n'est pas branché. Ouvrez la page « Brancher Modal "
                                     "ou Kaggle » et collez les deux valeurs du jeton Modal.")
        try:
            chanson.budget_verifier(plan["gpu"], chanson.DUREE_MAX_S)
        except chanson.BudgetDepasse as exc:
            raise HTTPException(429, str(exc)) from exc
    elif ou == "kaggle" and not kaggle_configured():
        raise HTTPException(503, "Kaggle n'est pas branché. Ouvrez la page « Brancher Modal "
                                 "ou Kaggle » et collez votre nom d'utilisateur et votre clé Kaggle.")

    code = chanson.construire_script(plan["demande"])
    jid = uuid.uuid4().hex
    write_job(jid, {
        "id": jid,
        "provider": ou,
        "title": "Free AI Studio chanson",
        "gpu": True,
        # Le bac a sable de la carte n'a pas Internet : la fiche dit ce qui est.
        "internet": ou != "maison",
        "status": "queued",
        "created_at": time.time(),
        "artifacts": [],
        "chanson": plan["resume_public"],
        "titre": derniers.titre(payload, "chanson"),
        **({"machine": "chanson"} if ou == "maison" else {}),
        **({"attente_carte": True} if attente else {}),
    })
    threading.Thread(target=run_chanson, args=(jid, code, ou), daemon=True).start()
    return read_job(jid)


@app.post("/chanson/colab")
async def chanson_colab(request: Request, authorization: Optional[str] = Header(default=None)):
    """Le carnet part chez la personne, qui le lance sur SON compte Google : ni
    identifiant ni credit du proprietaire n'y est engage, d'ou l'absence de garde."""
    auth(authorization)
    payload = await corps_json(request)
    try:
        plan = chanson.preparer(payload, "colab")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    carnet = chanson.carnet_colab(plan["demande"])
    return Response(
        json.dumps(carnet, ensure_ascii=False, indent=1),
        media_type="application/x-ipynb+json",
        headers={"Content-Disposition": 'attachment; filename="chanson-colab.ipynb"'},
    )


@app.get("/chanson/jobs/{jid}")
def chanson_job(jid: str, authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    job = read_job(jid)
    fichiers = chanson_fichiers(jid)
    sortie = {
        "id": jid,
        "status": job.get("status"),
        "created_at": job.get("created_at"),
        "titre": job.get("titre") or "",
        "stdout": job.get("stdout", ""),
        "stderr": job.get("stderr", ""),
        "message": job.get("error") or "",
        "arret_detail": job.get("arret_detail") or "",
        "chanson": job.get("chanson"),
        "ecoute": job.get("ecoute"),
        # Le bouton d'arret change selon le fournisseur : Kaggle n'a pas
        # d'annulation, la page ne doit pas promettre un arret (23/09/2026).
        "fournisseur": job.get("provider_effective") or job.get("provider") or "",
    }
    if fichiers.get("son"):
        sortie["son_url"] = f"/chanson/jobs/{jid}/fichier?cle={jeton_chanson(jid)}"
    try:
        if fichiers.get("resume"):
            sortie["resume"] = json.loads((ART / fichiers["resume"]["path"]).read_text(encoding="utf-8"))
        if fichiers.get("partition"):
            sortie["partition"] = (ART / fichiers["partition"]["path"]).read_text(encoding="utf-8")[:20000]
    except (OSError, ValueError):
        pass
    return sortie


@app.get("/chanson/jobs/{jid}/fichier")
def chanson_fichier(jid: str, cle: str = Query(default=""),
                    telecharger: int = Query(default=0), nom: str = Query(default="")):
    attendu = jeton_chanson(jid)
    if not attendu or not hmac.compare_digest(cle, attendu):
        raise HTTPException(401, "Unauthorized")
    art = chanson_fichiers(jid).get("son")
    if not art:
        raise HTTPException(404, "Pas de chanson pour ce travail")
    chemin = ART / art["path"]
    if not chemin.exists() or chemin.is_symlink():
        raise HTTPException(404, "Fichier absent")
    if not telecharger:
        return FileResponse(chemin, media_type="audio/flac")
    propre = clean_name(nom) if nom else ""
    if propre.lower().endswith(".flac"):
        propre = propre[:-5]
    propre = propre.strip("._-")
    return FileResponse(chemin, media_type="audio/flac", filename=(propre or "chanson") + ".flac")


@app.get("/chanson", response_class=HTMLResponse)
def chanson_page():
    return HTMLResponse(derniers.dans_la_page(format_fr.avec_formateurs(
        chanson.PAGE_HTML.replace("__CLE__", KEY)), "chanson"))


# abcjs 6.7.0 (MIT) : la bibliotheque qui dessine les portees sur /chanson.
# SERVIE PAR LE SERVICE, JAMAIS PAR UN CDN : le Studio doit marcher sans acces
# reseau, et une page qui depend d'un hebergeur tiers casse le jour ou il bouge.
# Aucun jeton exige, et c'est voulu : une balise <script src> ne peut pas porter
# d'en-tete Authorization. C'est du code public, au meme titre que la page
# /chanson elle-meme qui est deja servie sans jeton.
@app.get("/chanson/abcjs.js")
def chanson_abcjs():
    chemin = Path(__file__).with_name("abcjs-basic-min.js")
    if not chemin.is_file():
        # Arrive si le Dockerfile n'a pas copie le fichier. On le dit au lieu de
        # servir du vide : une page muette ferait chercher l'erreur ailleurs.
        raise HTTPException(status_code=404,
                            detail="abcjs-basic-min.js absent de l'image")
    return FileResponse(chemin, media_type="application/javascript")


# --- Dialogue -----------------------------------------------------------------
# Un script a plusieurs voix, rendu facon podcast par FireRedTTS-2. Meme
# principe que la chanson pour le compteur, le laissez-passer et l'arret
# d'urgence -- MAIS UN SEUL ENDROIT : Modal. Le chemin gratuit de la chanson
# (carte T4 de Kaggle) a ete essaye en vrai le 15/09 ; celui-ci ne l'a jamais
# ete nulle part, et proposer un endroit non verifie reviendrait a vendre un
# essai dont personne ne connait le resultat.
# Le detail (modele, licence, prix, script envoye au GPU, page) est dans
# dialogue.py.


def jeton_dialogue(jid: str) -> str:
    """Laissez-passer pour UN fichier, comme jeton_chanson : la balise <audio>
    ne sait pas envoyer d'en-tete, et la cle maitresse ne va jamais dans une
    adresse. Le prefixe differe de celui de la chanson, sinon un jeton obtenu
    sur une route ouvrirait le fichier de l'autre."""
    if not KEY:
        return ""
    return hmac.new(KEY.encode(), ("dialogue:" + jid).encode(), hashlib.sha256).hexdigest()[:32]


def dialogue_fichiers(jid: str) -> dict:
    """Retrouve le son et le resume parmi les artefacts du travail."""
    trouve = {}
    for art in read_job(jid).get("artifacts", []):
        nom = str(art.get("name", ""))
        if art.get("skipped") or not art.get("id"):
            continue
        # << dialogue-nettoye.wav >> ne finit PAS par << dialogue.wav >> : les
        # deux cles ne peuvent pas se marcher dessus, et l'original reste
        # atteignable apres le nettoyage. C'est voulu : rien n'est coupe en
        # douce, la personne doit pouvoir reecouter ce que le modele a rendu.
        for suffixe, cle in (("dialogue.wav", "son"),
                             ("dialogue-nettoye.wav", "son_nettoye"),
                             ("resume.json", "resume")):
            if nom.endswith(suffixe):
                trouve[cle] = art
    return trouve


ROUTEUR_INTERNE = os.getenv("SANDBOX_ROUTEUR_URL", "http://free-tier-manager:8000")


async def etat_des_cles(request: Optional[Request] = None) -> dict:
    """Ce qui est branche, pour que le verdict ne reclame que ce qui manque.

    Le routeur qui ne repond pas laisse son cote a None : le verdict dit alors
    << il faut un service deja branche >>, comme avant le 24/09, au lieu
    d'affirmer qu'il manque ou qu'il est la.

    NotebookLM (PLAN 17.6b, 26/09/2026) : la session dans le coffre, et la
    raison de le couper lue sur la requete DU CLIENT -- la chaine appelle
    ensuite /notebooklm/resume depuis 127.0.0.1, ou ces signes n'existent plus."""
    etat = {"routeur": None,
            "sandbox": {"modal": modal_configured(), "kaggle": kaggle_configured()},
            "notebooklm": {"branchee": notebooklm_pont.branchee(),
                           "coupe": contexte_partage(request)}}
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            reponse = await client.get(ROUTEUR_INTERNE + "/cles/etat")
            reponse.raise_for_status()
            etat["routeur"] = {f["nom"]: bool(f["active"])
                               for f in reponse.json()["fournisseurs"]}
    except Exception:  # noqa: BLE001 -- un verdict ne casse pas faute de routeur
        pass
    return etat
# La transcription d'un dialogue de 147 s a pris 63 s sur le processeur (mesure
# du 17/09/2026). Le delai couvre largement cela, plus le telechargement du
# modele d'alignement a la toute premiere demande.
NETTOYAGE_DELAI_S = int(os.getenv("DIALOGUE_NETTOYAGE_TIMEOUT_SECONDS", "900"))


def marquer_nettoyage_en_cours(jid: str, en_cours: bool) -> None:
    """Pose ou retire le temoin que la page attend. Ne casse jamais le travail.

    La fiche peut etre illisible ou non ecrivable ; dans ce cas la page se
    rabattra sur sa propre borne d'attente plutot que de tourner sans fin.
    """
    try:
        job = read_job(jid)
        if en_cours:
            job["nettoyage_en_cours"] = True
        else:
            job.pop("nettoyage_en_cours", None)
        write_job(jid, job)
    except Exception as exc:  # noqa: BLE001 - un temoin n'a pas a faire echouer un rendu paye
        log.warning("Temoin de nettoyage du dialogue %s impossible : %s", jid, exc)


def nettoyer_dialogue(jid: str) -> None:
    """Retire du rendu la parole que personne n'a demandee. NE CASSE JAMAIS LE TRAVAIL.

    POURQUOI CE NETTOYAGE EXISTE. FireRedTTS-2 insere, en fin de replique, des
    bouts de parole absents du texte -- dont de l'ANGLAIS. Mesure du 17/09/2026
    sur 147,5 s : << I see. Enthusie, be impressed. >>, << What a >>, << tch. >>,
    << Voooh >>, << sans. >>. Cinq intrusions, sur un fond de 96,5 % de mots
    corrects. Elles sont INVISIBLES a toute mesure de signal (voisees, clarte
    0,92, pleine echelle) : seule la comparaison au texte envoye les designe.

    POURQUOI ICI, ET PAS AILLEURS. Modal passe par finish_execution, Kaggle
    ecrit la fiche en direct : les deux ne convergent pas cote ecriture. Cette
    fonction est appelee depuis run_dialogue, qui est le seul endroit que les
    deux chemins traversent. Cote lecture, ce serait pire : dialogue_fichiers
    sert un GET que la page interroge toutes les 5 s, et une transcription de
    60 s y serait un delai d'attente depasse, pas une fonctionnalite.

    POURQUOI RIEN NE PEUT ECHOUER ICI. Le rendu est deja fait, et sur Modal il
    est deja paye. Un routeur injoignable, une cle absente, un Whisper en panne
    ne doivent PAS transformer un travail reussi en echec : l'original reste,
    le travail reste << succeeded >>, et la fiche dit pourquoi le nettoyage n'a
    pas eu lieu. Un post-traitement qui peut casser un rendu paye serait une
    regression, pas une fonctionnalite.
    """
    def noter(motif: str) -> None:
        travail = read_job(jid)
        travail["nettoyage"] = {"fait": False, "motif": motif}
        write_job(jid, travail)

    try:
        job = read_job(jid)
        repliques = job.get("dialogue_repliques") or []
        if not repliques:
            noter("le texte envoyé n'a pas été conservé pour ce travail")
            return
        art = dialogue_fichiers(jid).get("son")
        if not art:
            noter("aucun fichier audio à nettoyer")
            return
        source = ART / art["path"]
        if not source.exists() or source.is_symlink():
            noter("le fichier audio est introuvable")
            return

        cle = os.getenv("FREE_TIER_MANAGER_KEY", "").strip()
        if not cle:
            noter("le routeur n'est pas joignable : la clé interne manque dans ce service")
            return

        with httpx.Client(timeout=NETTOYAGE_DELAI_S) as client:
            reponse = client.post(
                ROUTEUR_INTERNE + "/v1/audio/alignement",
                headers={"Authorization": "Bearer " + cle},
                files={"file": (source.name, source.read_bytes(), "audio/wav")},
            )
            reponse.raise_for_status()
            mots = reponse.json().get("mots") or []
        if not mots:
            noter("la transcription n'a rendu aucun mot")
            return

        cible = JOBS / jid / "dialogue-nettoye.wav"
        cible.parent.mkdir(parents=True, exist_ok=True)
        rapport = nettoyage_dialogue.nettoyer(str(source), str(cible), repliques, mots)
        rapport["fait"] = True
        if rapport.get("coupes"):
            ajout = add_artifact(jid, cible, "nettoyage")
            job = read_job(jid)
            job["artifacts"] = list(job.get("artifacts") or []) + [ajout]
        else:
            job = read_job(jid)
        job["nettoyage"] = rapport
        write_job(jid, job)
        log.info("Nettoyage du dialogue %s : %d coupe(s), %.2f s retirees",
                 jid, rapport.get("coupes", 0), rapport.get("secondes_retirees", 0.0))
    except Exception as exc:  # noqa: BLE001 - rien ne doit remonter jusqu'au travail
        log.warning("Nettoyage du dialogue %s impossible : %s", jid, exc)
        try:
            noter("%s: %s" % (type(exc).__name__, str(exc)[:200]))
        except Exception:  # la fiche elle-meme est illisible : on n'insiste pas
            pass


def run_dialogue(jid: str, code: str, ou: str):
    """Lance le dialogue, encaisse le temps Modal consomme, puis nettoie le rendu.

    Le finally encaisse meme en cas d'echec : une machine qui tombe a quand meme
    tourne, et le premier lancement telecharge environ 12,6 Go au tarif de la
    carte, puisque le compteur facture le temps d'horloge. Sur Kaggle il n'y a
    rien a encaisser -- c'est gratuit, et le compteur du mois ne suit que Modal.

    Le nettoyage vient APRES le finally, donc son temps de calcul n'entre pas
    dans la facture Modal : il tourne sur le processeur de cette machine-ci.
    """
    debut = time.time()
    job = read_job(jid)
    job.update({"status": "running", "started_at": debut, "provider_effective": ou})
    write_job(jid, job)
    try:
        if ou == "kaggle":
            run_kaggle(jid, code, True, True, machine_shape=dialogue.KAGGLE_MACHINE,
                       timeout_s=dialogue.KAGGLE_DELAI_S)
        else:
            donnees = modal_execute(
                jid, code, True, True,
                gpu_type=dialogue.GPU_MODAL,
                timeout_s=dialogue.DUREE_MAX_S,
                memory_mb=dialogue.MEMOIRE_MB,
                paquets=dialogue.PAQUETS_MODAL,
                apt=dialogue.APT_MODAL,
                commandes=dialogue.COMMANDES_MODAL,
                volume=dialogue.VOLUME_MODELES,
                # Compte par dialogue.budget_verifier()/budget_consommer(),
                # juste au-dessus et juste en dessous : pas deux fois.
                usage=None,
            )
            finish_execution(jid, "modal", donnees)
    except BackendUnavailable as exc:
        terminer_en_echec(jid, str(exc)[:1000])
    finally:
        if ou == "modal":
            reste = dialogue.budget_consommer(dialogue.GPU_MODAL, time.time() - debut, cle=jid)
            job = read_job(jid)
            job["budget"] = reste
            write_job(jid, job)
    # LE FILTRAGE NE SE DECLENCHE PLUS TOUT SEUL. Choix de l'utilisateur,
    # 18/09/2026 : << parfois le dialogue initial est ok >>. Il coutait une
    # transcription Whisper medium sur le processeur de la machine -- une
    # vingtaine de secondes pour 44 s d'audio -- a CHAQUE rendu, y compris ceux
    # que personne n'aurait voulu retoucher. Et la decision demande d'avoir
    # ecoute : elle ne peut donc pas se prendre ici, avant que quiconque ait
    # entendu le son. Elle se prend depuis la page, par /dialogue/jobs/{id}/nettoyer.
    return


def _nettoyage_en_arriere_plan(jid: str) -> None:
    """Le filtrage demande depuis la page, hors du fil qui repond a la requete.

    Le temoin se leve AVANT le fil : si on le posait dedans, la reponse pourrait
    partir la premiere et la page verrait une fiche sans temoin ni rapport --
    exactement l'etat << rien demande >>. Elle croirait son clic perdu.
    """
    try:
        nettoyer_dialogue(jid)
    finally:
        marquer_nettoyage_en_cours(jid, False)


@app.get("/dialogue/etat")
def dialogue_etat(request: Request, authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    # La page doit savoir d'avance si Kaggle est coupe ici, pour griser l'option
    # plutot que de laisser cliquer sur un refus. Le verrou qui compte reste
    # celui du serveur, dans /dialogue/creer.
    raison = contexte_partage(request)
    return {
        "budget": dialogue.budget_lire(),
        # MODELE porte la licence ET la reserve des auteurs : les deux doivent
        # arriver jusqu'a la page, qui les affiche la ou le modele se choisit.
        "modele": dialogue.MODELE,
        "carte_modal": dialogue.GPU_MODAL,
        "cout_max_modal_usd": round(
            dialogue.prix_seconde(dialogue.GPU_MODAL) * dialogue.DUREE_MAX_S, 3),
        "locuteurs_max": dialogue.LOCUTEURS_MAX,
        "max_caracteres": dialogue.MAX_CARACTERES,
        "modal_configure": modal_configured(),
        "kaggle_configure": kaggle_configured(),
        "kaggle_permis": raison is None,
        "kaggle_raison": raison,
    }


@app.post("/dialogue/creer")
async def dialogue_creer(request: Request, authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    payload = await corps_json(request)
    ou = str(payload.get("ou") or "modal")
    # ON REFUSE, ON NE DEVINE PAS. /chanson ramene un << ou >> inconnu a
    # << modal >> sans le dire : ici, une faute de frappe (<< kagle >>)
    # demarrerait une machine PAYANTE alors que la personne demandait la
    # gratuite. Le cout d'un refus est une phrase ; celui d'une supposition est
    # une facture que personne n'a voulue.
    if ou not in ("modal", "kaggle"):
        raise HTTPException(400, "Endroit inconnu : « %s ». Choisissez « modal » (machine "
                                 "louée) ou « kaggle » (gratuit)." % ou[:40])
    # LA GARDE DE CONTEXTE PARTAGE PASSE AVANT TOUT LE RESTE. Kaggle automatique
    # se sert des identifiants PERSONNELS du proprietaire de cette machine : des
    # que le Studio sert quelqu'un d'autre, il est coupe. Voir AGENTS.md.
    if ou == "kaggle":
        raison = contexte_partage(request)
        if raison:
            raise refus_kaggle(raison)
    # preparer() AVANT toute autre verification : un dialogue mal balise se
    # refuse meme quand Modal n'est pas branche, et surtout sans rien payer.
    try:
        plan = dialogue.preparer(payload, ou)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    if ou == "modal":
        if not modal_configured():
            raise HTTPException(503, "Modal n'est pas branché. Ouvrez la page « Brancher Modal "
                                     "ou Kaggle » et collez les deux valeurs du jeton Modal.")
        try:
            dialogue.budget_verifier(plan["gpu"], dialogue.DUREE_MAX_S)
        except dialogue.BudgetDepasse as exc:
            raise HTTPException(429, str(exc)) from exc
    elif not kaggle_configured():
        raise HTTPException(503, "Kaggle n'est pas branché. Ouvrez la page « Brancher Modal "
                                 "ou Kaggle » et collez votre nom d'utilisateur et votre clé Kaggle.")

    code = dialogue.construire_script(plan["demande"])
    jid = uuid.uuid4().hex
    write_job(jid, {
        "id": jid,
        "provider": ou,
        "title": "Free AI Studio dialogue",
        "gpu": True,
        "internet": True,
        "status": "queued",
        "created_at": time.time(),
        "artifacts": [],
        "dialogue": plan["resume_public"],
        "titre": derniers.titre(payload, "dialogue"),
        # LA VERITE TERRAIN DU NETTOYAGE. Sans le texte reellement envoye, il
        # est impossible de dire ce que le modele a AJOUTE : resume.json n'en
        # garde que le NOMBRE de repliques, ce qui ne sert a rien ici. Ce champ
        # reste dans la fiche interne et n'est pas publie par /dialogue/jobs.
        "dialogue_repliques": list(plan["demande"]["repliques"]),
    })
    threading.Thread(target=run_dialogue, args=(jid, code, ou), daemon=True).start()
    return read_job(jid)


@app.get("/dialogue/jobs/{jid}")
def dialogue_job(jid: str, authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    job = read_job(jid)
    fichiers = dialogue_fichiers(jid)
    sortie = {
        "id": jid,
        "status": job.get("status"),
        "created_at": job.get("created_at"),
        "titre": job.get("titre") or "",
        "stdout": job.get("stdout", ""),
        "stderr": job.get("stderr", ""),
        # Le journal du noyau Kaggle, quand il y en a un. Le 17/09/2026, sur le
        # premier echec du chemin gratuit, stdout ET stderr etaient vides : la
        # page n'avait donc rien a montrer, alors que Kaggle gardait la trace
        # complete de la panne et que la CLI savait la rendre. Voir
        # journal_kaggle(), qui ne tourne que sur un echec.
        "journal_kaggle": job.get("journal_kaggle", ""),
        "message": job.get("error") or "",
        "arret_detail": job.get("arret_detail") or "",
        "dialogue": job.get("dialogue"),
        # Le bouton d'arret change selon le fournisseur : Kaggle n'a pas
        # d'annulation, la page ne doit pas promettre un arret (23/09/2026).
        "fournisseur": job.get("provider_effective") or job.get("provider") or "",
    }
    if fichiers.get("son"):
        jeton = jeton_dialogue(jid)
        sortie["son_url"] = f"/dialogue/jobs/{jid}/fichier?cle={jeton}"
        # Le nettoyage ne fait jamais disparaitre l'original : la page propose
        # les deux, et c'est ce qui rend la coupe acceptable. Une suppression
        # silencieuse serait invendable, meme si elle ameliore le son.
        if fichiers.get("son_nettoye"):
            sortie["son_original_url"] = (
                f"/dialogue/jobs/{jid}/fichier?cle={jeton}&version=origine")
    sortie["nettoyage"] = job.get("nettoyage")
    # LE TEMOIN DOIT TRAVERSER. Il est pose sur la fiche par le serveur et
    # attendu par la page ; cette ligne est le chainon entre les deux, et son
    # absence a rendu la correction du 18/09 entierement inerte -- ecrite,
    # testee des deux cotes, poussee, et morte. Les deux tests regardaient
    # chacun une moitie : l'un que la fiche porte le temoin, l'autre que la
    # page le lit. AUCUN ne passait par cette route. Le test
    # test_le_temoin_traverse_la_route_qui_le_sert ferme ce trou-la.
    sortie["nettoyage_en_cours"] = bool(job.get("nettoyage_en_cours"))
    try:
        if fichiers.get("resume"):
            sortie["resume"] = json.loads(
                (ART / fichiers["resume"]["path"]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return sortie


@app.post("/dialogue/jobs/{jid}/nettoyer")
def dialogue_nettoyer(jid: str, authorization: Optional[str] = Header(default=None)):
    """Filtre la voix D'UN RENDU DEJA FAIT, sur demande explicite de la page.

    POURQUOI CE N'EST PLUS AUTOMATIQUE. Choix de l'utilisateur, 18/09/2026 :
    << parfois le dialogue initial est ok >>. Le filtrage coute une
    transcription Whisper medium sur le processeur de la machine -- une
    vingtaine de secondes pour 44 s d'audio -- et il ne sert a rien quand le
    modele a bien dit le texte. Surtout, la decision demande d'avoir ECOUTE :
    elle ne peut pas se prendre a la fin du rendu, avant que quiconque ait
    entendu le son.

    REPOND TOUT DE SUITE, TRAVAILLE DERRIERE. Vingt secondes de transcription
    dans le fil de la requete, c'est un navigateur qui attend sans rien dire et
    un delai d'attente depasse au bout du compte. Le temoin est pose AVANT de
    lancer le fil, jamais dedans : sinon la reponse pourrait partir la premiere
    et la page verrait une fiche sans temoin ni rapport -- l'etat << rien
    demande >> -- et croirait son clic perdu.

    IDEMPOTENTE. Deux clics, ou un clic sur une page rechargee, ne lancent pas
    deux transcriptions : le rapport deja la est rendu tel quel, et un filtrage
    en cours est signale sans en demarrer un second.
    """
    auth(authorization)
    job = read_job(jid)
    if not job.get("dialogue"):
        raise HTTPException(404, "Ce travail n'est pas un dialogue.")
    if job.get("nettoyage"):
        return {"etat": "deja fait", "nettoyage": job["nettoyage"]}
    if job.get("nettoyage_en_cours"):
        return {"etat": "en cours"}
    if job.get("status") != "succeeded":
        raise HTTPException(409, "Le dialogue n'est pas encore rendu : rien à filtrer.")
    if not dialogue_fichiers(jid).get("son"):
        raise HTTPException(409, "Ce dialogue n'a pas de fichier son.")
    marquer_nettoyage_en_cours(jid, True)
    threading.Thread(target=_nettoyage_en_arriere_plan, args=(jid,), daemon=True).start()
    return {"etat": "lancé"}


@app.get("/dialogue/jobs/{jid}/fichier")
def dialogue_fichier(jid: str, cle: str = Query(default=""),
                     telecharger: int = Query(default=0), nom: str = Query(default=""),
                     version: str = Query(default="")):
    attendu = jeton_dialogue(jid)
    if not attendu or not hmac.compare_digest(cle, attendu):
        raise HTTPException(401, "Unauthorized")
    fichiers = dialogue_fichiers(jid)
    # Par defaut la version nettoyee, quand elle existe ; << version=origine >>
    # rend ce que le modele a produit, intact. Les deux restent servies.
    art = fichiers.get("son") if version == "origine" else (
        fichiers.get("son_nettoye") or fichiers.get("son"))
    if not art:
        raise HTTPException(404, "Pas de dialogue pour ce travail")
    chemin = ART / art["path"]
    if not chemin.exists() or chemin.is_symlink():
        raise HTTPException(404, "Fichier absent")
    if not telecharger:
        return FileResponse(chemin, media_type="audio/wav")
    propre = clean_name(nom) if nom else ""
    if propre.lower().endswith(".wav"):
        propre = propre[:-4]
    propre = propre.strip("._-")
    return FileResponse(chemin, media_type="audio/wav", filename=(propre or "dialogue") + ".wav")


@app.get("/dialogue", response_class=HTMLResponse)
def dialogue_page():
    return HTMLResponse(derniers.dans_la_page(format_fr.avec_formateurs(
        dialogue.PAGE_HTML.replace("__CLE__", KEY)), "dialogue"))


@app.get("/composite", response_class=HTMLResponse)
def composite_page():
    return HTMLResponse(format_fr.avec_formateurs(
        composite.PAGE_HTML.replace("__CLE__", KEY)))


def _refus_composite(exc: composite.CompositeRefuse) -> HTTPException:
    """Un refus du composite devient un refus HTTP qui porte SON motif.

    409 et non 500 : rien n'est casse. La chaine demandee ne tient pas, et la
    page a de quoi le dire en francais.
    """
    return HTTPException(409, exc.phrase, headers={"X-Composite-Ou": exc.ou,
                                                   "X-Composite-Motif": exc.motif})


async def _chaine_depuis(request: Request):
    """La phrase -> un graphe -> une chaine de briques nommees."""
    formulaire = await request.form()
    phrase = str(formulaire.get("phrase") or "")
    # Un reglage vient de changer sur la page : le verdict se refait sur les
    # briques MONTREES, sans relire la phrase (23/09, reglages de la chaine).
    briques = [b for b in str(formulaire.get("briques") or "").split(",") if b]
    if briques:
        chaine = composite.chaine_depuis_briques(briques, phrase=phrase)
        chaine["proprietes"] = composite.proprietes_lues(formulaire.get("proprietes"), chaine)
        composite.consignes_lues(formulaire.get("consignes"), chaine)
        return formulaire, chaine
    graphe = composite.compiler(phrase, composite.appeler_le_modele,
                                entree=composite.entree_lue(formulaire.get("entree")))
    chaine = composite.lier(graphe)
    chaine["proprietes"], chaine["proprietes_sans_effet"] = (
        composite.appliquer_proposees(chaine, graphe))
    return formulaire, chaine


@app.post("/composite/verdict")
async def composite_verdict(request: Request,
                            authorization: Optional[str] = Header(default=None)):
    """Dit AVANT de lancer si la chaine tient, et ce qu'elle coute au pire."""
    auth(authorization)
    try:
        formulaire, chaine = await _chaine_depuis(request)
        verdict = composite.verifier(chaine, entree=composite.entree_lue(formulaire.get("entree")),
                                     etat_cles=await etat_des_cles(request))
        # Le calcul a etabli les faits ; le modele les met en francais, et les
        # montants sont verrouilles dans `rediger`. Hors boucle : c'est un appel
        # reseau, il ne doit pas tenir le service pendant qu'il attend.
        verdict["phrase"] = await asyncio.to_thread(composite.rediger, verdict)
        # Les reglages que la page montre et laisse changer (23/09).
        verdict["proprietes"] = composite.proprietes_montrees(chaine)
        verdict["proprietes_sans_effet"] = chaine.get("proprietes_sans_effet", [])
        return JSONResponse(verdict)
    except composite.CompositeRefuse as exc:
        raise _refus_composite(exc) from exc


@app.post("/composite/lancer")
async def composite_lancer(request: Request,
                           authorization: Optional[str] = Header(default=None)):
    """Lance la chaine, noeud par noeud, et rend ce qu'elle a produit.

    Le verdict est RE-JOUE ici : la page peut avoir ete laissee ouverte, et une
    chaine refusee ne doit pas partir parce qu'un bouton etait deja actif.

    Mais la chaine n'est PAS recompilee. Jusqu'au 22/09/2026 cette route
    repassait par le modele, qui n'est pas deterministe : ce qui partait
    pouvait n'etre pas ce dont le client venait de lire le verdict. La page
    renvoie les briques qu'elle a montrees, on les rebatit depuis le registre,
    et c'est cette chaine-la -- la meme -- qui est reverifiee puis lancee.
    """
    auth(authorization)
    try:
        chaine, verdict, entree = await _preparer_le_lancement(request)
        trace = await asyncio.to_thread(
            composite.executer, chaine, composite.lancer_par_le_routeur, entree,
            verdict, pretraiter=composite.pretraiter_par_le_chat)
    except composite.CompositeRefuse as exc:
        raise _refus_composite(exc) from exc
    return JSONResponse(await asyncio.to_thread(_resultat_de_la_chaine, chaine, trace))


async def _preparer_le_lancement(request: Request):
    """La chaine MONTREE, rebatie, reglee et reverifiee : (chaine, verdict, entree)."""
    formulaire = await request.form()
    briques = [b for b in str(formulaire.get("briques") or "").split(",") if b]
    if not briques:
        raise composite.CompositeRefuse(
            "chaine_absente",
            "Cette demande n'a pas encore \u00e9t\u00e9 regard\u00e9e. Cliquez "
            "\u00ab Voir si c\u2019est possible \u00bb, puis \u00ab Lancer \u00bb.",
            ou=composite.CONTROLE)
    chaine = composite.chaine_depuis_briques(
        briques, phrase=str(formulaire.get("phrase") or ""))
    # Les reglages tels que la page les montre au moment du clic, VERIFIES.
    chaine["proprietes"] = composite.proprietes_lues(formulaire.get("proprietes"), chaine)
    # Et la consigne de chaque etape, telle qu'elle est montree (23/09).
    composite.consignes_lues(formulaire.get("consignes"), chaine)
    fichier = formulaire.get("fichier")
    # Le VRAI fichier decide ici, pas ce que la page a annonce : une
    # image ne part plus jamais comme du texte (23/09, 540 498 jetons).
    joint = (composite.type_d_entree(fichier.filename, fichier.content_type)
             if fichier is not None and not isinstance(fichier, str) else composite.SANS_FICHIER)
    verdict = composite.verifier(chaine, entree=joint, etat_cles=await etat_des_cles(request))
    if verdict["atteignable"] == composite.NON:
        raise composite.CompositeRefuse(
            ";".join(verdict["motifs"]) or "refuse", verdict["pourquoi"],
            ou=composite.CONTROLE)

    entree = await fichier.read() if fichier is not None and not isinstance(
        fichier, str) else None
    return chaine, verdict, entree


def _resultat_de_la_chaine(chaine: dict, trace: dict) -> dict:
    """Ce que la page montre d'une chaine finie ; HTTPException si elle n'a pas abouti."""
    if trace["resultat"] != "rendu":
        # La PHRASE d'abord : c'est elle que la page montre. Le motif reste,
        # dans l'en-tete, pour le journal. L'inverse etait en service jusqu'au
        # 22/09 au soir, et un client dont la carte etait prise lisait
        # << arbitrage_du_client >>.
        raise HTTPException(409,
                            trace.get("phrase") or trace["motif"]
                            or "La chaîne n'a pas abouti.",
                            headers={"X-Composite-Ou": trace["ou"] or "",
                                     "X-Composite-Motif": trace["motif"] or ""})

    sortie = trace["sortie"]
    # Toujours du JSON depuis le 23/09 (« on a la voix mais pas le texte ») :
    # les textes rendus en chemin voyagent avec le fichier final.
    textes = [{"fonction": e.get("fonction", e["brique"]), "texte": e["texte"]}
              for e in trace["etapes"] if e.get("texte")]
    derniere = chaine["etapes"][-1]["fonction"]
    if isinstance(sortie, (bytes, bytearray)):
        # Le type ANNONCE suit ce que les octets disent, et a defaut ce que la
        # derniere brique declare rendre. Il etait fige sur `audio/wav`, ce qui
        # ne se voyait pas tant qu'aucune chaine ne pouvait finir autrement.
        mime, nom = composite.type_de_sortie(sortie, chaine["etapes"][-1]["sorties"])
        # « une voix en anglais et un texte en français » (23/09) : le texte
        # dit, traduit a part, puisque la chaine finit par le son.
        traduction = composite.traduire_le_texte_dit(
            chaine, trace, composite.lancer_par_le_routeur)
        return {"fichier": base64.b64encode(bytes(sortie)).decode("ascii"),
                "type": mime, "nom": nom, "textes": textes,
                "derniere": derniere, "etapes": trace["etapes"],
                "ecoute": getattr(sortie, "ecoute", None),
                "traduction": traduction}
    return {"texte": str(sortie), "textes": textes, "derniere": derniere,
            "etapes": trace["etapes"]}


# --- Une chaine SUIVIE pas a pas, et arretable (24/09) ------------------------
# << enchainer : pas de visualisation intermediaire, ni d'abort button >>, puis
# << il faut les y mettre dans l'ui de pilotage >>. `/composite/lancer` rendait
# tout a la fin, en un bloc. Une COURSE tourne dans un fil ; la page lit son
# avancement, montre chaque sortie des qu'elle existe, et peut l'arreter.
# En memoire : une course ne survit pas a un redemarrage, et la page le dit.
COURSES: Dict[str, dict] = {}
COURSES_VERROU = threading.Lock()
COURSES_GARDEES = 20
PHRASE_ARRET = ("Arrêt demandé. Aucune étape de plus ne part. Un travail en cours (vidéo, "
                "chanson, dialogue) est arrêté tout de suite ; une autre étape déjà partie "
                "(chat, image, voix) finit d'abord, et son résultat reste montré.")


# Une pause oubliee ne tient pas un fil pour toujours : au-dela, la chaine
# s'arrete d'elle-meme, et le dit.
PAUSE_MAX_S = int(os.getenv("COMPOSITE_PAUSE_MAX_S", "3600"))


def _attendre_le_feu_vert(course: dict, chaine: dict, rang: int, etape: dict):
    """Mode pas a pas : la course attend « Continuer » ou « Arreter »."""
    course["continuer"].clear()
    course.pop("consigne_suivante", None)
    course["pause"] = {"avant": rang, "fonction": etape["fonction"],
                       "consigne": etape.get("demande") or ""}
    course["etapes"][rang] = dict(course["etapes"][rang], statut="pause")
    limite = time.monotonic() + PAUSE_MAX_S
    try:
        while not course["continuer"].is_set():
            if course["arret"].is_set():
                return None
            if time.monotonic() > limite:
                course["arret"].set()
                raise composite.CompositeRefuse(
                    composite.ARRETE_PAR_LE_CLIENT,
                    "En pause depuis plus de %d min sans suite : la chaîne s'est arrêtée "
                    "d'elle-même avant « %s ». Ce qui était déjà fait reste montré."
                    % (PAUSE_MAX_S // 60, etape["fonction"]), ou=composite.EXECUTION)
            course["continuer"].wait(0.25)
        retouchee = (course.pop("consigne_suivante", None) or "").strip()
        return retouchee if retouchee and retouchee != course["pause"]["consigne"] else None
    finally:
        course["pause"] = None


def _courir(course: dict, chaine: dict, verdict: dict, entree) -> None:
    def suivi(rang, statut, rendu, sortie):
        vue = {"fonction": chaine["etapes"][rang]["fonction"], "statut": statut}
        for cle in ("texte", "ecoute", "phrase", "pretraitement"):
            if rendu and rendu.get(cle):
                vue[cle] = rendu[cle]
        if isinstance(sortie, (bytes, bytearray)):
            mime, _ = composite.type_de_sortie(sortie, chaine["etapes"][rang]["sorties"])
            course["sorties"][rang] = (bytes(sortie), mime)
            vue["type"] = mime
        course["etapes"][rang] = vue

    try:
        pause = ((lambda rang, etape: _attendre_le_feu_vert(course, chaine, rang, etape))
                 if course.get("pas_a_pas") else None)
        trace = composite.executer(chaine, composite.lancer_par_le_routeur, entree, verdict,
                                   suivi=suivi, arret=course["arret"], pause=pause,
                                   pretraiter=composite.pretraiter_par_le_chat)
        course["resultat"] = _resultat_de_la_chaine(chaine, trace)
        course["etat"] = "rendu"
    except HTTPException as exc:
        entetes = exc.headers or {}
        course["erreur"] = {"detail": exc.detail, "ou": entetes.get("X-Composite-Ou", "")}
        course["etat"] = ("arrete" if entetes.get("X-Composite-Motif")
                          == composite.ARRETE_PAR_LE_CLIENT else "echec")
    except Exception as exc:  # noqa: BLE001 -- une course finit TOUJOURS, et le dit
        course["erreur"] = {"detail": "%s : %s" % (type(exc).__name__, exc),
                            "ou": composite.EXECUTION}
        course["etat"] = "echec"


def _course(cid: str) -> dict:
    course = COURSES.get(cid)
    if course is None:
        raise HTTPException(404, "Cette chaîne n'est plus suivie : le Studio a peut-être "
                                 "redémarré. Relancez-la.")
    return course


@app.post("/composite/demarrer")
async def composite_demarrer(request: Request,
                             authorization: Optional[str] = Header(default=None)):
    """Comme `/composite/lancer`, mais rend tout de suite un numero de course.

    `pas_a_pas` (formulaire) : la course attend « Continuer » avant chaque
    etape a partir de la deuxieme. Sans lui, elle va d'un trait.
    """
    auth(authorization)
    try:
        chaine, verdict, entree = await _preparer_le_lancement(request)
    except composite.CompositeRefuse as exc:
        raise _refus_composite(exc) from exc
    pas_a_pas = str((await request.form()).get("pas_a_pas") or "").strip().lower() in (
        "1", "true", "oui", "on")
    cid = uuid.uuid4().hex
    course = {"etat": "en_cours", "arret": threading.Event(), "sorties": {},
              "pas_a_pas": pas_a_pas, "continuer": threading.Event(), "pause": None,
              "etapes": [{"fonction": e["fonction"], "statut": "attente"}
                         for e in chaine["etapes"]],
              "resultat": None, "erreur": None, "cree": time.time()}
    with COURSES_VERROU:
        finies = sorted((c["cree"], k) for k, c in COURSES.items() if c["etat"] != "en_cours")
        for _, vieille in finies[:max(0, len(COURSES) + 1 - COURSES_GARDEES)]:
            COURSES.pop(vieille, None)
        COURSES[cid] = course
    threading.Thread(target=_courir, args=(course, chaine, verdict, entree),
                     name="composite-" + cid[:8], daemon=True).start()
    return {"id": cid}


@app.get("/composite/courses/{cid}")
def composite_course(cid: str, authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    course = _course(cid)
    return {"etat": course["etat"], "etapes": course["etapes"], "erreur": course["erreur"],
            "resultat": course["resultat"], "arret_demande": course["arret"].is_set(),
            "pas_a_pas": course["pas_a_pas"], "pause": course["pause"]}


@app.get("/composite/courses/{cid}/etapes/{rang}")
def composite_sortie_d_etape(cid: str, rang: int,
                             authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    sortie = _course(cid)["sorties"].get(rang)
    if sortie is None:
        raise HTTPException(404, "Cette étape n'a pas rendu de fichier.")
    return Response(content=sortie[0], media_type=sortie[1])


@app.post("/composite/courses/{cid}/arreter")
def composite_arreter(cid: str, authorization: Optional[str] = Header(default=None)):
    auth(authorization)
    course = _course(cid)
    if course["etat"] != "en_cours":
        return {"detail": "Cette chaîne est déjà finie : rien n'a été arrêté."}
    course["arret"].set()
    return {"detail": PHRASE_ARRET}


@app.post("/composite/courses/{cid}/continuer")
async def composite_continuer(cid: str, request: Request,
                              authorization: Optional[str] = Header(default=None)):
    """Pas a pas : laisse partir l'etape qui attend, avec sa consigne retouchee
    (champ `consigne`) si le client l'a changee."""
    auth(authorization)
    course = _course(cid)
    if course["etat"] != "en_cours" or not course["pause"]:
        raise HTTPException(409, "Cette chaîne n'attend pas de feu vert.")
    consigne = (await request.form()).get("consigne")
    if isinstance(consigne, str):
        course["consigne_suivante"] = consigne
    course["continuer"].set()
    return {"detail": "L'étape « %s » part." % course["pause"]["fonction"]}


@app.get("/", response_class=HTMLResponse)
def home():
    return HTMLResponse(
        """<!doctype html><html lang=fr><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>
<title>Sandbox — Free AI Studio</title><style>body{font-family:system-ui;max-width:980px;margin:35px auto;padding:0 18px;line-height:1.5}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:14px}.card{border:1px solid #aaa;border-radius:14px;padding:18px}.primary{border-width:2px}a.button{display:inline-block;border:1px solid #777;border-radius:9px;padding:9px 12px;text-decoration:none;margin:4px 4px 4px 0}.flow{padding:12px;border-radius:10px;background:#eee;font-family:ui-monospace,monospace}</style>
<h1>🧪 Sandbox</h1><p id=etat style='padding:12px;border-radius:10px;border:1px solid #bbb'>Vérification de l’état…</p>
<p>L’agent utilise <strong>votre ordinateur d’abord</strong> quand il suffit : un code qui ne demande ni carte graphique ni Internet s’exécute ici, gratuitement. Un code qui demande une carte graphique passe sur la vôtre si elle est libre, sinon chez Modal s’il est configuré ; un code qui demande Internet part chez Modal. En cas d’indisponibilité d’infrastructure, il bascule vers le suivant, puis Kaggle, puis un handoff Colab. Une erreur dans votre code n’est jamais dupliquée automatiquement sur un autre fournisseur.</p>
<div class=flow>Sans carte ni Internet : Local → Modal → Colab &nbsp; | &nbsp; Avec carte : votre carte si libre → Modal → Local → Kaggle → Colab &nbsp; | &nbsp; Avec Internet : Modal → Local → Kaggle → Colab</div>
<div class=grid>
<div class='card primary'><h2>Local <span id=b-local></span></h2><p>Premier choix. Python isolé dans Docker, sur le processeur de votre ordinateur, sans Internet ni secrets du Studio.</p></div>
<div class=card><h2>⚡ Modal <span id=b-modal></span></h2><p>Machine distante, pour ce qui demande une carte graphique ou Internet ; secours si votre ordinateur ne répond pas. Résultats récupérés comme ressources de l’agent.</p><a class=button href='https://modal.com/' target=_blank rel='noopener'>Ouvrir Modal ↗</a></div>
<div class=card><h2>Kaggle <span id=b-kaggle></span></h2><p>Fallback automatisable si configuré — sur votre machine seulement, avec vos identifiants. L’accès direct reste toujours disponible.</p><a class=button href='https://www.kaggle.com/code' target=_blank rel='noopener'>Ouvrir Kaggle ↗</a></div>
<div class=card><h2>Colab</h2><p>Accès direct permanent. En dernier recours, le Studio génère un notebook prêt à ouvrir puis réimporte les résultats.</p><a class=button href='https://colab.research.google.com/' target=_blank rel='noopener'>Ouvrir Colab ↗</a></div>
</div><p><a class=button href='/essai'>▶️ Lancer un essai</a> &nbsp; <a class=button href='/video'>🎬 Fabriquer une vidéo</a> &nbsp; __H3__<a class=button href='/chanson'>🎵 Faire chanter des paroles</a> &nbsp; <a class=button href='/dialogue'>🎙️ Faire parler deux voix</a> &nbsp;<a class=button href='/cles'>🔑 Brancher Modal ou Kaggle</a> &nbsp; <a href='/docs'>API Sandbox / Agent →</a></p>
<script>
(function(){
 var pastille = function(ok, oui, non){
   return "<span style='font-size:.72rem;border:1px solid #999;border-radius:999px;padding:2px 9px;vertical-align:middle;background:"
        + (ok ? "#e8f6ec" : "#f1f1f1") + "'>" + (ok ? oui : non) + "</span>";
 };
 fetch('/etat').then(function(r){return r.json();}).then(function(d){
   document.getElementById('b-modal').innerHTML  = pastille(d.modal.configure, 'actif', d.modal.autorise ? 'jeton manquant' : 'desactive');
   document.getElementById('b-local').innerHTML  = pastille(d.local.disponible, 'actif', 'indisponible');
   document.getElementById('b-kaggle').innerHTML = d.kaggle.automatique_permis
     ? pastille(d.kaggle.configure, 'actif', d.kaggle.autorise ? 'identifiants manquants' : 'desactive')
     : pastille(false, '', 'automatique coupe : Studio partage');
   var e = document.getElementById('etat');
   var nom = {modal:'Modal (machine distante)', kaggle:'Kaggle', local:'votre ordinateur, isole dans Docker'}[d.backend_automatique];
   e.style.background = '#e8f6ec'; e.style.borderColor = '#7fb98f';
   e.textContent = "Le code envoye ici s'execute sur : " + nom + "." + (d.backend_carte_ou_internet === "modal" ? " Un code qui demande une carte graphique passe sur la vôtre si elle est libre, sinon chez Modal ; un code qui demande Internet part chez Modal." : "")
     + (d.modal.configure ? "" : " Modal n'est pas configure : rien ne part sur une machine distante, et rien ne peut etre facture.");
 }).catch(function(){
   var e = document.getElementById('etat');
   e.style.background = '#fdf3e3'; e.style.borderColor = '#d9ad63';
   e.textContent = "Etat non verifiable : le service Sandbox ne repond pas.";
 });
})();
</script>
</html>""".replace("__H3__", "<a class=button href='/video-h3'>🎞️ Vidéo H3 (image et son)</a> &nbsp; "
                   if video_h3.actif() else "")
    )
