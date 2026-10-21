import asyncio
import hashlib
import io
import os
import re
import threading
import time
import json
import logging
import wave
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from fastapi import FastAPI, Header, HTTPException, Request

import garde_exposition
# Le magasin de cles garde les NOMS en clair et les VALEURS non (22/09/2026).
import coffre
# Le bouton « 🏠 Studio » pose sur chaque page (voir PAGES_HTML).
import accueil
# La base de mesures : une ligne par usage, jamais le texte (voir mesures.py).
import mesures
from fastapi.responses import JSONResponse, StreamingResponse, HTMLResponse, Response

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("free-tier-manager")

@asynccontextmanager
async def demarrage_et_arret(_app: FastAPI):
    """Ce que le routeur lance au demarrage, et rien a l'arret.

    ANCIENNEMENT `@app.on_event("startup")`, deprecie par FastAPI : la suite de
    tests le repetait a chaque montee du service. Le plan (etape 7) disait
    << passer a `lifespan` au prochain changement du demarrage >> ; ce
    changement a eu lieu le 20/09/2026 dans l'autre service, et la dette se
    paie ici le meme jour plutot que de rester un avertissement de plus.

    Les deux taches partent DETACHEES, comme avant : le routeur doit repondre
    tout de suite, et le prechauffage de la dictee peut telecharger 464 Mo. Ce
    qui est apres le `yield` s'executerait a l'arret -- rien pour l'instant, et
    c'est voulu : ces taches meurent avec la boucle.
    Le prechauffage des voix vit dans le service `voix` depuis le 23/09/2026.

    Les deux fonctions appelees sont definies PLUS BAS dans ce fichier. C'est
    licite et ce n'est pas un hasard : le corps ne s'execute qu'au demarrage du
    service, alors que `lifespan=` doit etre passe a la construction de `app`,
    donc avant tout le reste.
    """
    asyncio.create_task(poser_reglages_webui())
    # Dans un fil a part : le telechargement ne bloque pas le routeur.
    asyncio.create_task(asyncio.to_thread(prechauffer_whisper))
    yield


app = FastAPI(
    title="Free AI Studio - Free Tier Manager",
    version="1.1.0",
    docs_url="/docs",
    lifespan=demarrage_et_arret,
)
# Les pages HTML de ce service, sauf /studio lui-meme : chacune recoit le
# bouton « 🏠 Studio ». tests/test_accueil.py echoue si une page manque ici.
PAGES_HTML = ("/cles", "/diagnostic", "/notebooklm", "/boost", "/chat")
accueil.brancher(app, PAGES_HTML)

# Une ligne de mesure par usage du chat, de l'image, de la dictee, de la voix
# (demande du 25/09/2026). Prise ici, a l'entree, et non dans chaque route :
# le chat a trois sorties (un bloc, un flux, un refus) et une seule serait
# oubliee. Rien du corps n'est lu -- ni question, ni reponse, ni image. En
# flux, la duree va jusqu'au premier octet. Mesure en reel le 25/09 : UN message
# du chat donne QUATRE lignes chat.reponse -- la reponse, en flux (flux: true),
# et trois taches qu'Open WebUI lance derriere sans flux (titre, suggestions,
# etiquettes). Compter les messages = compter flux: true.
ROUTES_MESUREES = {
    "/v1/chat/completions": "chat.reponse",
    "/v1/images/generations": "image.creation",
    "/v1/audio/transcriptions": "dictee.transcription",
    "/v1/audio/speech": "voix.lecture",
}


def motif_http(statut: int) -> str:
    if statut < 400:
        return ""
    if statut == 429:
        return "quota"
    if statut in (401, 403):
        return "refus"
    return "echec"


@app.middleware("http")
async def mesurer_usage(request: Request, suite):
    fonction = ROUTES_MESUREES.get(request.url.path) if request.method == "POST" else None
    if not fonction:
        return await suite(request)
    debut = time.monotonic()
    statut, entetes = 500, {}
    try:
        reponse = await suite(request)
        statut, entetes = reponse.status_code, reponse.headers
        return reponse
    finally:
        # 401 : un appel sans la cle du Studio, pas un usage.
        if statut != 401:
            champs = {"duree_s": time.monotonic() - debut, "ok": statut < 400,
                      "motif": motif_http(statut),
                      "interne": bool(request.headers.get("x-studio-interne")),
                      "flux": "text/event-stream" in entetes.get("content-type", "")}
            if entetes.get("x-free-ai-provider") in mesures.TEXTES["endroit"]:
                champs["endroit"] = entetes["x-free-ai-provider"]
            if "x-free-ai-secours" in entetes:
                champs["secours"] = entetes["x-free-ai-secours"] == "oui"
            try:
                mesures.ecrire(MESURES, fonction, **champs)
            except Exception:  # noqa: BLE001 -- une mesure ratee ne casse jamais l'usage
                log.exception("Mesure non ecrite")

INTERNAL_KEY = os.getenv("FREE_TIER_MANAGER_KEY", "").strip()
FREE_ONLY = os.getenv("FREE_ONLY", "true").lower() == "true"
ALLOW_PAID = os.getenv("ALLOW_PAID_MODELS", "false").lower() == "true"
ALLOW_FREE_TIER_ACCOUNTS = os.getenv("ALLOW_FREE_TIER_ACCOUNTS", "true").lower() == "true"

AUTO_MODEL = "free-ai-auto"
# Deuxieme choix du chat, pour les questions difficiles : Gemini haut de gamme
# d'abord, puis la meme chaine qu'Auto. Auto ne touche jamais a ce quota-la.
MAX_MODEL = "free-ai-max"
BOOST_MODEL = os.getenv("OPENROUTER_BOOST_MODEL", "openrouter/auto")
BOOST_RESERVE_USD = float(os.getenv("OPENROUTER_PROTECTED_RESERVE_USD", "10"))
BOOST_TOTAL_BUDGET_USD = float(os.getenv("OPENROUTER_BOOST_TOTAL_BUDGET_USD", "5"))
BOOST_DEFAULT_CAP_USD = float(os.getenv("OPENROUTER_BOOST_DEFAULT_CAP_USD", "0.50"))
BOOST_MAX_SINGLE_USD = float(os.getenv("OPENROUTER_BOOST_MAX_SINGLE_USD", "1.00"))
BOOST_SESSION_MINUTES = int(os.getenv("OPENROUTER_BOOST_SESSION_MINUTES", "60"))
boost_state: Dict[str, Any] = {
    "enabled": False,
    "activated_at": 0.0,
    "expires_at": 0.0,
    "session_cap_usd": 0.0,
    "session_spent_usd": 0.0,
    "total_spent_usd": 0.0,
}

PROVIDERS = {
    "openrouter": {
        "key_env": "OPENROUTER_API_KEY",
        "base_url": "https://openrouter.ai/api/v1",
        "model": os.getenv("OPENROUTER_FREE_MODEL", "openrouter/free"),
        "strict_zero": True,
    },
    "groq": {
        "key_env": "GROQ_API_KEY",
        "base_url": "https://api.groq.com/openai/v1",
        "model": os.getenv("GROQ_FREE_MODEL", "openai/gpt-oss-20b"),
        "strict_zero": False,
    },
    "gemini": {
        "key_env": "GEMINI_API_KEY",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        # Flash-Lite : la variante prevue pour l'usage courant (Free AI Auto).
        "model": os.getenv("GEMINI_FREE_MODEL", "gemini-3.5-flash-lite"),
        "strict_zero": False,
    },
    "gemini_max": {
        # Free AI Max : le modele haut de gamme, pour les questions difficiles.
        # Meme cle et meme projet que "gemini", mais Google compte le quota
        # gratuit PAR MODELE : chacun a donc sa propre pause.
        "key_env": "GEMINI_API_KEY",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": os.getenv("GEMINI_MAX_MODEL", "gemini-3.8-flash"),
        "strict_zero": False,
    },
}

# --- Magasin de cles ecrit par la page /cles --------------------------------
# Le conteneur recoit ses variables par env_file, evaluees a sa CREATION : une
# cle ajoutee dans .env n'a aucun effet sur un conteneur deja lance, et
# `docker compose restart` ne suffit pas non plus. Un debutant sans terminal ne
# peut donc pas se depanner. Les cles saisies dans l'interface sont conservees
# ici et relues a chaque appel, ce qui les rend actives immediatement.
# Une variable d'environnement non vide reste prioritaire : le .env garde le
# dernier mot pour qui sait s'en servir.
CONFIG_DIR = Path(os.getenv("FREE_AI_CONFIG_DIR", "/config"))
KEYS_FILE = CONFIG_DIR / "keys.json"
# La base de mesures du routeur (mesures.py, 25/09/2026) : ce que fait la
# personne dans le chat, sans un mot de ce qu'elle ecrit.
MESURES = CONFIG_DIR / "mesures" / "routeur"

# Le drapeau que ce service ne lisait PAS jusqu'au 19/09/2026, alors qu'il le
# recevait bien par env_file. Le seul a le lire etait le bac a sable, qui ne
# detient aucune cle de fournisseur : le drapeau qui declare << cette instance
# est hebergee >> etait donc invisible au service qui ecrit les cles en clair.
STUDIO_HEBERGE = os.getenv("STUDIO_HEBERGE", "false").strip().lower() == "true"
STUDIO_ADRESSE_PUBLIEE = os.getenv("STUDIO_ADRESSE_PUBLIEE", "127.0.0.1").strip()

# Refus au demarrage si ces cles seraient lisibles d'ailleurs que d'ici. Ici et
# non dans un evenement de demarrage : uvicorn doit refuser de CHARGER
# l'application, pas la servir a moitie. Sur un Studio personnel -- publie sur
# 127.0.0.1, non declare heberge -- cette ligne ne fait rien.
garde_exposition.verifier_ou_refuser(str(KEYS_FILE))

# Ce que le debutant doit comprendre de chaque fournisseur, et ou aller chercher
# la cle. L'ordre d'essai reel reste FREE_PROVIDER_ORDER.
PROVIDER_HELP = {
    "gemini": {
        "titre": "Gemini (Google)",
        "role": "Le choix par defaut : il repond aux questions, lit vos images et sait resumer un long texte.",
        "url": "https://aistudio.google.com/apikey",
        "repere": "Connectez-vous avec votre compte Google, puis cliquez sur « Create API key ». La cle commence par AIza.",
    },
    "openrouter": {
        "titre": "OpenRouter",
        "role": "Le filet de secours quand Gemini a atteint sa limite du jour. Route sans aucun cout.",
        "url": "https://openrouter.ai/settings/keys",
        "repere": "Creez un compte, puis « Create Key ». La cle commence par sk-or-.",
    },
    "groq": {
        "titre": "Groq",
        "role": "Optionnel. Tres rapide, utile si les deux autres sont satures.",
        "url": "https://console.groq.com/keys",
        "repere": "Creez un compte, puis « Create API Key ». La cle commence par gsk_.",
    },
}

# Les deux modeles Gemini partagent la cle et la remise a zero (minuit, heure du
# Pacifique) ; pas le quota.
GEMINI = ("gemini", "gemini_max")
# Titre d'un service sans carte de cle a lui : la cle de Max est celle de Gemini.
TITRES = {"gemini_max": "Gemini Max (Google)"}

provider_cooldown_until: Dict[str, float] = {p: 0.0 for p in PROVIDERS}
openrouter_credit_cache: Dict[str, Any] = {"checked_at": 0.0, "data": None, "error": None}

stats: Dict[str, Dict[str, Any]] = {
    p: {"attempts": 0, "successes": 0, "failures": 0, "last_status": None, "last_error": None}
    for p in PROVIDERS
}

# --- Quotas gratuits ----------------------------------------------------------
# Un quota epuise ne doit pas se voir seulement a une reponse differente : la
# personne doit savoir qu'elle a change de service, pourquoi, et quand le premier
# revient. Ce qui suit garde de quoi le dire.
#
# Limites publiees, relevees le 11/09/2026 sur les pages officielles. Google ne
# publie plus de chiffres : ils ne se lisent que dans AI Studio, pour le projet de
# la personne. La seule limite de Gemini que le Studio connaisse est donc celle
# que Google ecrit dans son refus (voir lire_quota).
LIMITES_RELEVEES_LE = "2026-09-11"
LIMITES_PUBLIEES: Dict[str, Dict[str, Any]] = {
    "gemini": {
        "par_jour": None,
        "texte": "non publiée ; visible dans AI Studio, comptée par projet et par modèle, "
                 "remise à zéro à minuit heure du Pacifique",
        "source": "https://ai.google.dev/gemini-api/docs/rate-limits",
    },
    "openrouter": {
        "par_jour": 50,
        "texte": "50 demandes par jour (1 000 après au moins 10 $ de crédits achetés), 20 par minute",
        "source": "https://openrouter.ai/docs/api-reference/limits",
    },
    "groq": {
        "par_jour": 1000,
        "texte": "1 000 demandes par jour et 30 par minute pour openai/gpt-oss-20b",
        "source": "https://console.groq.com/docs/rate-limits",
    },
}

LIMITES_PUBLIEES["gemini_max"] = LIMITES_PUBLIEES["gemini"]

quota_state: Dict[str, Dict[str, Any]] = {p: {} for p in PROVIDERS}
# Derniere limite ecrite par le fournisseur dans un refus du jour : gardee apres
# la fin de la pause, pour estimer ce qui reste le lendemain.
limites_annoncees: Dict[str, Dict[str, Any]] = {}
# Reponses servies depuis minuit, heure du Pacifique. En memoire : un redemarrage
# du routeur remet ce compte a zero, et la page le dit.
servies_du_jour: Dict[str, Dict[str, Any]] = {}
DEMARRE_A = time.time()
# Par service attendu (le premier d'un choix du chat) : vrai quand il vient
# d'etre mis en pause et que personne ne l'a encore dit dans le chat.
avis_bascule: Dict[str, bool] = {}
dernier_service: Dict[str, Any] = {}



def analyze_boost_need(payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    Cheap local heuristic: no extra model call, so recommending Boost never costs money.
    It intentionally errs on the conservative side.
    """
    messages = payload.get("messages") or []
    text_parts = []
    image_like = 0
    for m in messages:
        content = m.get("content", "")
        if isinstance(content, str):
            text_parts.append(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict):
                    if part.get("type") in ("image_url", "input_image", "image"):
                        image_like += 1
                    t = part.get("text")
                    if isinstance(t, str):
                        text_parts.append(t)
    text = "\n".join(text_parts)
    lower = text.lower()
    score = 0
    reasons = []

    if len(text) > 12000:
        score += 3
        reasons.append("contexte très long")
    elif len(text) > 5000:
        score += 2
        reasons.append("contexte long")

    code_markers = text.count("```") + sum(lower.count(x) for x in (
        "traceback", "exception", "docker", "typescript", "python", "javascript",
        "refactor", "repository", "fichier", "files", "codebase"
    ))
    if code_markers >= 5:
        score += 3
        reasons.append("travail de code important")
    elif code_markers >= 2:
        score += 1
        reasons.append("analyse de code")

    reasoning_terms = (
        "raisonnement", "démontrer", "preuve", "analyse approfondie", "compare en détail",
        "architecture", "optimise", "debug", "diagnosti", "plan complexe", "multi-étapes",
        "research", "deep research"
    )
    hits = sum(1 for t in reasoning_terms if t in lower)
    if hits >= 3:
        score += 3
        reasons.append("raisonnement multi-étapes")
    elif hits >= 1:
        score += 1

    if image_like >= 3:
        score += 2
        reasons.append("plusieurs éléments visuels")

    if len(messages) >= 18:
        score += 2
        reasons.append("conversation très longue")

    if score >= 6:
        gain = "élevé"
        suggested = min(BOOST_DEFAULT_CAP_USD, BOOST_MAX_SINGLE_USD)
    elif score >= 3:
        gain = "moyen"
        suggested = min(0.25, BOOST_MAX_SINGLE_USD)
    else:
        gain = "faible"
        suggested = 0.0

    return {
        "gain_expected": gain,
        "score": score,
        "reasons": reasons or ["la tâche semble adaptée au mode gratuit"],
        "boost_recommended": gain in ("moyen", "élevé"),
        "suggested_max_cost_usd": round(suggested, 2),
    }


def boost_active() -> bool:
    if not boost_state["enabled"]:
        return False
    if time.time() >= boost_state["expires_at"]:
        boost_state["enabled"] = False
        return False
    if boost_state["session_spent_usd"] >= boost_state["session_cap_usd"]:
        boost_state["enabled"] = False
        return False
    if boost_state["total_spent_usd"] >= BOOST_TOTAL_BUDGET_USD:
        boost_state["enabled"] = False
        return False
    return True


async def available_openrouter_balance() -> Optional[float]:
    management_key = os.getenv("OPENROUTER_MANAGEMENT_KEY", "").strip()
    if not management_key:
        return None
    tier = await get_openrouter_credit_tier()
    if tier.get("status") == "unknown":
        return None
    purchased = float(tier.get("total_credits_purchased_usd") or 0)
    usage = float(tier.get("total_usage_usd") or 0)
    return max(0.0, purchased - usage)


async def can_activate_boost(cap_usd: float) -> Dict[str, Any]:
    if cap_usd <= 0 or cap_usd > BOOST_MAX_SINGLE_USD:
        return {"ok": False, "reason": f"Le plafond doit être entre 0 et {BOOST_MAX_SINGLE_USD:.2f} $."}

    remaining_total = max(0.0, BOOST_TOTAL_BUDGET_USD - boost_state["total_spent_usd"])
    if cap_usd > remaining_total:
        return {"ok": False, "reason": "Le budget Boost global restant est insuffisant."}

    balance = await available_openrouter_balance()
    if balance is None:
        return {
            "ok": False,
            "reason": "Solde OpenRouter non vérifiable. Ajoutez OPENROUTER_MANAGEMENT_KEY pour activer un Boost protégé."
        }
    if balance - cap_usd < BOOST_RESERVE_USD:
        return {
            "ok": False,
            "reason": f"Activation refusée : la réserve protégée de {BOOST_RESERVE_USD:.2f} $ serait entamée."
        }
    return {"ok": True, "balance_usd": round(balance, 4), "remaining_total_usd": round(remaining_total, 4)}


async def record_openrouter_usage(response_json: Dict[str, Any]) -> float:
    usage = response_json.get("usage") or {}
    cost = usage.get("cost")
    try:
        return max(0.0, float(cost or 0))
    except Exception:
        return 0.0

def provider_order() -> List[str]:
    raw = os.getenv("FREE_PROVIDER_ORDER", "gemini,openrouter,groq")
    names = [x.strip().lower() for x in raw.split(",") if x.strip()]
    return [x for x in names if x in PROVIDERS]


def chaine_de(modele: str) -> List[str]:
    """Ordre d'essai pour le choix fait dans le chat."""
    auto = [n for n in provider_order() if n != "gemini_max"]
    if modele == MAX_MODEL:
        return ["gemini_max"] + auto
    return auto


def ordre_affiche() -> List[str]:
    """Tous les services, dans l'ordre ou les pages les montrent."""
    ordre = [n for n in provider_order() if n != "gemini_max"]
    ordre.insert(ordre.index("gemini") + 1 if "gemini" in ordre else 0, "gemini_max")
    return ordre


def _magasin_brut() -> Dict[str, str]:
    """Le fichier tel qu'il est : valeurs FERMEES depuis le 22/09/2026."""
    try:
        data = json.loads(KEYS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.warning("magasin de cles illisible (%s) : %s", KEYS_FILE, exc)
        return {}
    return {k: v for k, v in data.items() if isinstance(v, str)}


def _ecrire_le_magasin(data: Dict[str, str]) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    blob = json.dumps(data, indent=2)
    tmp = CONFIG_DIR / "keys.json.tmp"
    try:
        tmp.write_text(blob, encoding="utf-8")
        tmp.replace(KEYS_FILE)
    except OSError:
        # Le renommage atomique echoue sur certains montages Windows ; le fichier
        # est petit et n'a qu'un ecrivain, l'ecriture directe reste acceptable.
        KEYS_FILE.write_text(blob, encoding="utf-8")
    try:
        KEYS_FILE.chmod(0o600)
    except OSError:
        pass


def stored_keys() -> Dict[str, str]:
    """Les cles EN CLAIR, pour le code qui appelle les fournisseurs.

    Le FICHIER ne les porte plus en clair : `coffre.py`. Ce magasin-ci est celui
    que le sous-plan ne nommait pas, et c'est pourtant LUI qui portait deux
    vraies cles sur l'installation du proprietaire (mesure le 22/09/2026)."""
    return coffre.ouvrir_le_magasin(_magasin_brut())


def store_key(env_name: str, value: str) -> None:
    """Ecrit une cle, FERMEE. Sans cle de coffre, `coffre.chiffrer` leve et rien
    n'est ecrit."""
    data = _magasin_brut()
    if value:
        data[env_name] = coffre.chiffrer(value)
    else:
        data.pop(env_name, None)
    _ecrire_le_magasin(data)


def migrer_le_magasin() -> bool:
    """Ferme en place un magasin d'avant le coffre. Rend True s'il a bouge.

    Tout se construit en memoire AVANT la moindre ecriture. Sans cle, on laisse
    en clair et on le DIT : effacer les cles de quelqu'un pour les proteger
    serait une reparation qui coute plus que le defaut."""
    brut = _magasin_brut()
    if not coffre.doit_migrer(brut):
        return False
    try:
        ferme = coffre.fermer_ce_qui_est_en_clair(brut)
    except coffre.CoffreSansCle as exc:
        log.warning("magasin laisse EN CLAIR, faute de cle de coffre : %s", exc)
        return False
    _ecrire_le_magasin(ferme)
    log.info("magasin de cles ferme (%d valeur(s))", len(ferme))
    return True


# Au demarrage : un magasin d'avant le coffre se ferme ici, une fois.
migrer_le_magasin()


def provider_key(name: str) -> str:
    env_name = PROVIDERS[name]["key_env"]
    value = os.getenv(env_name, "").strip()
    if value:
        return value
    return stored_keys().get(env_name, "").strip()


def key_source(name: str) -> Optional[str]:
    env_name = PROVIDERS[name]["key_env"]
    if os.getenv(env_name, "").strip():
        return "env"
    if stored_keys().get(env_name, "").strip():
        return "interface"
    return None


def mask(value: str) -> str:
    """Ne rend jamais la cle : juste de quoi la reconnaitre."""
    return ("*" * 6 + value[-4:]) if len(value) >= 8 else "*" * 8


def configured(name: str) -> bool:
    return bool(provider_key(name))


def enabled(name: str) -> bool:
    if name == "gemini_max":
        # Couper Gemini coupe ses deux modeles. La cle de Max est celle de
        # Gemini : la coller dans /cles active Gemini, pas Max, que
        # ENABLE_GEMINI_MAX=false retire dans tous les cas.
        return enabled("gemini") and os.getenv("ENABLE_GEMINI_MAX", "true").lower() == "true"
    env_name = f"ENABLE_{name.upper()}"
    # Gemini Free Tier is the normal first choice; OpenRouter Free is the
    # strict-zero fallback. Groq remains an optional third fallback.
    default = "true" if name in ("gemini", "gemini_max", "openrouter") else "false"
    if os.getenv(env_name, default).lower() == "true":
        return True
    # Coller une cle dans /cles est un acte delibere : il vaut activation, comme
    # les jetons Modal/Kaggle cote Sandbox. Sans cela, ENABLE_GROQ=false rendrait
    # la saisie sans effet et la page annoncerait une cle qui ne sert jamais.
    # Le bouton << Oublier >> revoque.
    return bool(stored_keys().get(PROVIDERS[name]["key_env"], "").strip())


def provider_allowed(name: str) -> bool:
    p = PROVIDERS[name]
    if not enabled(name) or not configured(name):
        return False

    # In FREE_ONLY mode, OpenRouter's openrouter/free is strict-zero.
    # Gemini/Groq are free-tier-account routes and require ALLOW_FREE_TIER_ACCOUNTS.
    if FREE_ONLY and not p["strict_zero"] and not ALLOW_FREE_TIER_ACCOUNTS:
        return False
    return True



async def get_openrouter_credit_tier() -> Dict[str, Any]:
    """
    Optional visibility helper.
    OpenRouter documents /api/v1/credits as requiring a management key.
    No management key is needed for normal inference.
    """
    management_key = os.getenv("OPENROUTER_MANAGEMENT_KEY", "").strip()
    if not management_key:
        return {
            "status": "unknown",
            "reason": "management-key-not-configured",
            "free_requests_per_day": None,
            "free_requests_per_minute": 20,
        }

    now = time.time()
    if openrouter_credit_cache["data"] is not None and now - openrouter_credit_cache["checked_at"] < 300:
        return openrouter_credit_cache["data"]

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(
                "https://openrouter.ai/api/v1/credits",
                headers={"Authorization": f"Bearer {management_key}"}
            )
        if response.status_code != 200:
            result = {
                "status": "unknown",
                "reason": f"credits-api-http-{response.status_code}",
                "free_requests_per_day": None,
                "free_requests_per_minute": 20,
            }
        else:
            payload = response.json().get("data", {})
            total_credits = float(payload.get("total_credits") or 0)
            total_usage = float(payload.get("total_usage") or 0)
            enhanced = total_credits >= 10.0
            result = {
                "status": "enhanced" if enhanced else "standard",
                "total_credits_purchased_usd": round(total_credits, 4),
                "total_usage_usd": round(total_usage, 4),
                "free_requests_per_day": 1000 if enhanced else 50,
                "free_requests_per_minute": 20,
            }
        openrouter_credit_cache.update({"checked_at": now, "data": result, "error": None})
        return result
    except Exception as exc:
        result = {
            "status": "unknown",
            "reason": type(exc).__name__,
            "free_requests_per_day": None,
            "free_requests_per_minute": 20,
        }
        openrouter_credit_cache.update({"checked_at": now, "data": result, "error": str(exc)[:200]})
        return result


def provider_on_cooldown(name: str) -> bool:
    return time.time() < provider_cooldown_until.get(name, 0.0)


def fuseau_pacifique():
    """Le quota du jour de Gemini repart a minuit, heure du Pacifique.

    L'image Docker porte la base des fuseaux horaires ; un Python sous Windows
    sans le paquet tzdata ne l'a pas. On retombe alors sur UTC-8, l'heure
    d'hiver : l'ete, la reprise annoncee a une heure de retard, jamais d'avance."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("America/Los_Angeles")
    except Exception:
        return timezone(timedelta(hours=-8))


def minuit_pacifique(maintenant: float) -> float:
    fuseau = fuseau_pacifique()
    demain = (datetime.fromtimestamp(maintenant, fuseau) + timedelta(days=1)).date()
    return datetime(demain.year, demain.month, demain.day, tzinfo=fuseau).timestamp()


def debut_du_jour_pacifique(maintenant: float) -> float:
    local = datetime.fromtimestamp(maintenant, fuseau_pacifique())
    return local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def jour_pacifique(maintenant: float) -> str:
    return datetime.fromtimestamp(maintenant, fuseau_pacifique()).strftime("%Y-%m-%d")


_JOUR = re.compile(r"per.?day|daily", re.I)
_LIMITE = re.compile(r"limit:\s*(\d+)", re.I)
_ATTENTE = re.compile(r"retry in\s*([\d.]+)\s*s", re.I)
_MODELE = re.compile(r"model:\s*([\w.\-]+)", re.I)


def _nombre(texte: Any) -> Optional[float]:
    try:
        return float(str(texte).strip().rstrip("s"))
    except (TypeError, ValueError):
        return None


def lire_quota(corps: Any) -> Dict[str, Any]:
    """Lit un refus 429 : quota du jour ou de la minute, limite, attente, modele.

    Deux formes existent. La page officielle des erreurs de Gemini ne documente
    que {"error": {"code": "quota_exceeded" | "rate_limit_exceeded", "message"}}.
    Les refus reels portent en plus des details google.rpc (QuotaFailure avec
    quotaId et quotaValue, RetryInfo avec retryDelay), et arrivent parfois dans
    une LISTE. On cherche donc partout, sans supposer la forme. Ne leve jamais :
    un refus illisible rend un dictionnaire vide, et le routeur garde alors sa
    pause courte d'avant."""
    violations: List[Dict[str, Any]] = []
    delais: List[str] = []
    modeles: List[str] = []
    codes: List[str] = []
    messages: List[str] = []

    def parcourir(noeud: Any, profondeur: int = 0) -> None:
        if profondeur > 12:
            return
        if isinstance(noeud, list):
            for element in noeud:
                parcourir(element, profondeur + 1)
            return
        if not isinstance(noeud, dict):
            return
        if isinstance(noeud.get("quotaId"), str):
            violations.append(noeud)
        for cle, valeur in noeud.items():
            if isinstance(valeur, str):
                if cle == "retryDelay":
                    delais.append(valeur)
                elif cle == "model":
                    modeles.append(valeur)
                elif cle in ("code", "status"):
                    codes.append(valeur.lower())
                elif cle == "message":
                    messages.append(valeur)
            else:
                parcourir(valeur, profondeur + 1)

    parcourir(corps)
    if not (violations or delais or codes or messages):
        return {}
    texte = " ".join(messages)
    du_jour = [v for v in violations if "perday" in str(v.get("quotaId")).lower()]
    par_jour = bool(du_jour) or "quota_exceeded" in codes or bool(_JOUR.search(texte))

    limite = None
    for violation in (du_jour if par_jour and du_jour else violations):
        valeur = _nombre(violation.get("quotaValue"))
        if valeur is not None:
            limite = int(valeur)
            break
    if limite is None:
        trouve = _LIMITE.search(texte)
        if trouve:
            limite = int(trouve.group(1))

    attente = next((a for a in (_nombre(d) for d in delais) if a is not None), None)
    if attente is None:
        trouve = _ATTENTE.search(texte)
        if trouve:
            attente = _nombre(trouve.group(1))

    modele = modeles[0] if modeles else None
    if modele is None:
        trouve = _MODELE.search(texte)
        modele = trouve.group(1) if trouve else None

    sortie: Dict[str, Any] = {"par_jour": par_jour}
    if limite is not None:
        sortie["limite"] = limite
    if attente is not None:
        sortie["attente_s"] = attente
    if modele:
        sortie["modele"] = modele
    return sortie


def pause_indisponible(name: str, attente: Optional[float] = None) -> None:
    """Service qui ne repond pas (5xx, coupure reseau) : pause courte, puis
    nouvel essai. Sans elle, chaque message repaierait l'aller-retour rate."""
    maintenant = time.time()
    jusqu_a = maintenant + max(5.0, min(attente or 30.0, 60.0))
    provider_cooldown_until[name] = jusqu_a
    quota_state[name] = {"cause": "indisponible", "depuis": maintenant, "jusqu_a": jusqu_a, "limite": None}


def apply_rate_limit_cooldown(name: str, response: httpx.Response, corps: Any = None) -> bool:
    """Met le service en pause si le refus le demande ; rend vrai s'il l'a ete."""
    if response.status_code >= 500:
        # Google renvoie regulierement 503 << The model is overloaded >>.
        pause_indisponible(name, _nombre(response.headers.get("retry-after")))
        return True
    if response.status_code != 429:
        return False
    maintenant = time.time()
    quota = lire_quota(corps)
    if quota.get("par_jour") and name in GEMINI:
        # Reessayer toutes les 30 s jusqu'a minuit ne ferait que rallonger chaque
        # reponse d'un refus : la pause court jusqu'a la remise a zero documentee.
        jusqu_a = minuit_pacifique(maintenant)
    else:
        # Ailleurs, l'heure de remise a zero n'est pas documentee : on garde une
        # pause courte et on reessaie.
        attente = quota.get("attente_s")
        if attente is None:
            attente = _nombre(response.headers.get("retry-after")) or 30.0
        jusqu_a = maintenant + max(5.0, min(attente, 300.0))
    provider_cooldown_until[name] = jusqu_a
    quota_state[name] = {
        "cause": "quota_du_jour" if quota.get("par_jour") else "limite_par_minute",
        "depuis": maintenant,
        "jusqu_a": jusqu_a,
        "limite": quota.get("limite"),
    }
    if quota.get("par_jour") and quota.get("limite"):
        limites_annoncees[name] = {
            "limite": quota["limite"],
            "modele": quota.get("modele") or PROVIDERS[name]["model"],
            "le": maintenant,
        }
    return True


def titre_de(name: str) -> str:
    return TITRES.get(name) or PROVIDER_HELP.get(name, {}).get("titre", name)


def duree_lisible(secondes: float) -> str:
    s = max(0, int(round(secondes)))
    if s < 90:
        return "%d s" % s
    if s < 90 * 60:
        return "%d min" % round(s / 60)
    return "%d h" % round(s / 3600)


def noter_service(name: str, prefere: Optional[str]) -> bool:
    """Compte la reponse servie ; rend vrai si elle vient d'un secours."""
    maintenant = time.time()
    jour = jour_pacifique(maintenant)
    compte = servies_du_jour.get(name)
    if not compte or compte.get("jour") != jour:
        compte = servies_du_jour[name] = {"jour": jour, "n": 0}
    compte["n"] += 1
    if name == prefere:
        quota_state[name] = {}
        avis_bascule[name] = False
    bascule = prefere is not None and name != prefere
    dernier_service.update({
        "fournisseur": name,
        "titre": titre_de(name),
        "modele": PROVIDERS[name]["model"],
        "a": maintenant,
        "bascule": bascule,
    })
    return bascule


def texte_avis(prefere: str, servi: str) -> str:
    q = quota_state.get(prefere) or {}
    reste = duree_lisible(provider_cooldown_until.get(prefere, 0.0) - time.time())
    # Le modele est nomme : entre les deux Gemini, le titre seul ne dit pas lequel repond.
    par = "%s (%s)" % (titre_de(servi), PROVIDERS[servi]["model"])
    if q.get("cause") == "quota_du_jour":
        limite = " (%d demandes)" % q["limite"] if q.get("limite") else ""
        quand = ("Retour prévu dans environ %s, à minuit heure du Pacifique." % reste
                 if prefere in GEMINI else "Nouvel essai dans %s." % reste)
        return "_ℹ️ %s a atteint sa limite gratuite du jour%s : cette réponse est fournie par %s. %s_\n\n" % (
            titre_de(prefere), limite, par, quand)
    if q.get("cause") == "indisponible":
        return "_ℹ️ %s ne répond pas pour l’instant : cette réponse est fournie par %s. Nouvel essai dans %s._\n\n" % (
            titre_de(prefere), par, reste)
    return "_ℹ️ %s est saturé pour l’instant : cette réponse est fournie par %s. Nouvel essai dans %s._\n\n" % (
        titre_de(prefere), par, reste)


def morceau_avis(texte: str, modele: str = AUTO_MODEL, ident: str = "free-ai-avis") -> bytes:
    """Un morceau SSE au format OpenAI : l'avis en tete du flux du secours, ou
    les dessins SVG en fin de reponse (voir flux_avec_dessins)."""
    morceau = {
        "id": ident,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": modele,
        "choices": [{"index": 0, "delta": {"role": "assistant", "content": texte}, "finish_reason": None}],
    }
    return ("data: " + json.dumps(morceau, ensure_ascii=False) + "\n\n").encode("utf-8")


def etat_quotas() -> Dict[str, Any]:
    """Ce que /studio et /diagnostic affichent. Aucune cle, aucun secret."""
    maintenant = time.time()
    jour = jour_pacifique(maintenant)
    fiches = []
    for name in ordre_affiche():
        q = quota_state.get(name) or {}
        jusqu_a = provider_cooldown_until.get(name, 0.0)
        en_pause = maintenant < jusqu_a
        du_jour = en_pause and q.get("cause") == "quota_du_jour"
        compte = servies_du_jour.get(name) or {}
        servies = compte.get("n", 0) if compte.get("jour") == jour else 0
        annonce = limites_annoncees.get(name) or {}
        limite = annonce.get("limite") if annonce.get("modele") == PROVIDERS[name]["model"] else None
        if du_jour:
            reste: Optional[int] = 0
        elif limite is not None:
            reste = max(0, limite - servies)
        else:
            reste = None
        s = stats[name]
        fiches.append({
            "nom": name,
            "titre": titre_de(name),
            "modele": PROVIDERS[name]["model"],
            "eligible": provider_allowed(name),
            "en_pause": en_pause,
            "reprise_a": jusqu_a if en_pause else None,
            # Faux quand on sait seulement quand on REESSAIERA, pas quand le
            # quota repart (fournisseur sans heure de remise a zero documentee).
            "reprise_connue": en_pause and (not du_jour or name in GEMINI),
            "quota_du_jour_atteint": du_jour,
            "indisponible": en_pause and q.get("cause") == "indisponible",
            "limite_annoncee": limite,
            "servies_aujourdhui": servies,
            "reste_estime": reste,
            "limite_publiee": LIMITES_PUBLIEES.get(name, {}),
            "demandes": {"essais": s["attempts"], "reussites": s["successes"], "echecs": s["failures"]},
        })
    par_nom = {f["nom"]: f for f in fiches}

    def chaine_eligible(modele: str) -> List[Dict[str, Any]]:
        return [par_nom[n] for n in chaine_de(modele) if n in par_nom and par_nom[n]["eligible"]]

    def secours(modele: str) -> bool:
        # Secours : le premier service de CE choix est en pause, un suivant repond.
        el = chaine_eligible(modele)
        return bool(el) and el[0]["en_pause"] and any(not f["en_pause"] for f in el[1:])

    def etat_du_choix(modele: str, titre: str) -> Dict[str, Any]:
        """Ce que voit quelqu'un qui choisit CE modele en haut du chat.

        Les pages raisonnaient par service : elles annonçaient << tout est en
        place >> des qu'un service repondait, meme quand le choix affiche dans
        le chat, lui, ne repondait plus (16/09/2026)."""
        el = chaine_eligible(modele)
        libre = next((f for f in el if not f["en_pause"]), None)
        attentes = [f["reprise_a"] for f in el if f["en_pause"] and f["reprise_a"]]
        return {
            "modele": modele,
            "titre": titre,
            "pret": libre is not None,
            "sert": libre["nom"] if libre else None,
            "titre_du_service": libre["titre"] if libre else None,
            "secours": secours(modele),
            "sans_service": not el,
            "reprise_a": min(attentes) if attentes and libre is None else None,
        }

    return {
        "maintenant": maintenant,
        "fournisseurs": fiches,
        "choix": [etat_du_choix(AUTO_MODEL, "Free AI Auto"),
                  etat_du_choix(MAX_MODEL, "Free AI Max")],
        "secours_en_cours": secours(AUTO_MODEL),
        "secours_max_en_cours": secours(MAX_MODEL),
        "dernier_service": dict(dernier_service) or None,
        "compte_depuis": max(DEMARRE_A, debut_du_jour_pacifique(maintenant)),
        "limites_relevees_le": LIMITES_RELEVEES_LE,
    }

def auth_ok(auth: Optional[str]) -> bool:
    # Refuse protected endpoints when no local key exists instead of falling
    # back to an implicit shared default. /health remains intentionally public.
    return bool(INTERNAL_KEY) and auth == f"Bearer {INTERNAL_KEY}"


async def safe_status() -> Dict[str, Any]:
    providers = []
    for name in ordre_affiche():
        p = PROVIDERS[name]
        providers.append({
            "name": name,
            "configured": configured(name),
            "enabled": enabled(name),
            "eligible": provider_allowed(name),
            "mode": "strict-zero" if p["strict_zero"] else "free-tier-account",
            "model": p["model"],
            "cooldown_seconds": max(0, int(provider_cooldown_until.get(name, 0.0) - time.time())),
            "stats": stats[name],
        })
    openrouter_tier = await get_openrouter_credit_tier()
    return {
        "openrouter_free_tier": openrouter_tier,
        "free_only": FREE_ONLY,
        "allow_paid_models": ALLOW_PAID,
        "allow_free_tier_accounts": ALLOW_FREE_TIER_ACCOUNTS,
        "public_model": AUTO_MODEL,
        "public_models": [AUTO_MODEL, MAX_MODEL],
        "boost": {
            "active": boost_active(),
            "protected_reserve_usd": BOOST_RESERVE_USD,
            "global_budget_usd": BOOST_TOTAL_BUDGET_USD,
            "total_spent_usd": round(boost_state["total_spent_usd"], 6),
            "session_cap_usd": boost_state["session_cap_usd"],
            "session_spent_usd": round(boost_state["session_spent_usd"], 6),
        },
        "providers": providers,
    }


# --- Reglages d'Open WebUI, poses une seule fois -----------------------------
# Open WebUI garde ses reglages dans SA base. Les variables du docker-compose ne
# sont lues qu'au tout premier demarrage : ensuite la base gagne, en silence.
# Mesure du 09/09 : ENABLE_WEB_SEARCH=true etait bien dans le conteneur et
# << web.search.enable >> valait quand meme false en base. Resultat pour le
# debutant : le bouton de recherche web n'existait nulle part, et rien
# n'expliquait pourquoi.
#
# Ce reglage est donc pose par un appel a l'API d'administration, UNE SEULE
# FOIS : le temoin ecrit dans /config dit que c'est fait. Sans ce temoin, une
# personne qui coupe volontairement la recherche web la verrait revenir a chaque
# redemarrage.
WEBUI_URL = os.getenv("OPEN_WEBUI_INTERNAL_URL", "http://open-webui:8080")
WEBUI_ADMIN_EMAIL = "admin@localhost"
WEBUI_ADMIN_PASSWORD = "admin"
WEBUI_JETON_ESSAIS = 4
WEBUI_JETON_PAUSE = 3.0
REGLAGES_FAITS = CONFIG_DIR / "open-webui-regle.json"
IMAGE_SIZE_DEFAUT = "1024x1024"

# Les six exemples proposes sur la page d'accueil du chat. Ceux d'origine sont en
# anglais, sur une interface qu'on vient de mettre en francais : le debutant lit
# << Overcome procrastination >> comme premier contact.
SUGGESTIONS = [
    {"title": ["Expliquer simplement", "ce qu'est la méthanisation"],
     "content": "Explique en trois phrases simples ce qu'est la méthanisation."},
    {"title": ["Résumer un texte", "que je vais coller"],
     "content": "Je vais coller un texte. Résume-le en cinq points, en français simple."},
    {"title": ["Écrire un courriel", "poli et bref"],
     "content": "Aide-moi à écrire un courriel poli et bref pour demander un rendez-vous."},
    {"title": ["Fabriquer une image", "à partir d'une description"],
     "content": "Active « Image » dans les intégrations (le bouton en forme de rouage sous la zone de saisie), puis décris l'image voulue. Exemple : un phare breton sous un ciel d'orage, peinture à l'huile."},
    {"title": ["Chercher sur le Web", "et citer les sources"],
     "content": "Active « Recherche Web » dans les intégrations (le bouton en forme de rouage sous la zone de saisie), puis pose ta question. Exemple : quel est le prix du gaz naturel en France cette semaine ?"},
    {"title": ["Comprendre une photo", "que je joins"],
     "content": "Je joins une photo avec le bouton +. Dis-moi ce qu'elle montre et ce qui mérite attention."},
]


async def webui_jeton(client: httpx.AsyncClient) -> Optional[str]:
    """Ouvre une session d'administration. Avec WEBUI_AUTH=false, Open WebUI
    cree et accepte admin@localhost/admin ; avec un vrai compte, il refuse et
    les reglages restent a faire a la main, ce que le journal dit.

    Une erreur 5xx ou une coupure se retente : essai du 23/09/2026 sur un
    Docker vide, deux connexions a 8 ms d'intervalle ont cree admin@localhost
    ensemble, la seconde a pris un 500 (UNIQUE constraint), et le routeur a
    conclu << Open WebUI demande un compte >> jusqu'au redemarrage suivant --
    images et recherche web restaient eteintes. Un refus (4xx) reste definitif :
    c'est un vrai compte."""
    for essai in range(WEBUI_JETON_ESSAIS):
        if essai:
            await asyncio.sleep(WEBUI_JETON_PAUSE)
        try:
            r = await client.post(
                f"{WEBUI_URL}/api/v1/auths/signin",
                json={"email": WEBUI_ADMIN_EMAIL, "password": WEBUI_ADMIN_PASSWORD},
            )
        except httpx.HTTPError:
            continue
        if r.status_code >= 500:
            continue
        if r.status_code != 200:
            return None
        return r.json().get("token")
    return None


async def reparer_connexion_webui(client: httpx.AsyncClient, entetes: Dict[str, str]) -> None:
    """Remet d'aplomb la liaison entre le chat et le routeur, a CHAQUE demarrage.

    Open WebUI recopie OPENAI_API_KEY dans sa propre base au tout premier
    demarrage, puis n'ecoute plus la variable d'environnement. Le jour ou la cle
    interne change -- un second dossier clone par megarde, un .env efface et
    refait, une reinstallation qui garde l'ancien volume -- les deux cotes ne
    parlent plus de la meme cle. Le routeur repond alors 401, et Open WebUI
    affiche simplement une liste de modeles VIDE, sans un mot d'explication.
    Impossible a deviner pour un debutant : il vient de coller une cle de
    fournisseur et croit que c'est elle qui ne marche pas.

    On ne peut donc pas poser cette liaison une fois pour toutes comme les
    reglages de confort : elle se verifie a chaque demarrage. On n'ecrit que si
    la valeur gardee differe, pour ne rien deranger dans le cas normal.
    """
    if not INTERNAL_KEY:
        return
    interne = os.getenv("FREE_TIER_MANAGER_INTERNAL_URL",
                        "http://free-tier-manager:8000/v1")
    try:
        r = await client.get(f"{WEBUI_URL}/openai/config", headers=entetes)
        cfg = r.json()
        cfg.pop("status", None)
        urls = list(cfg.get("OPENAI_API_BASE_URLS") or [])
        cles = list(cfg.get("OPENAI_API_KEYS") or [])

        if interne in urls:
            rang = urls.index(interne)
        else:
            urls.append(interne)
            rang = len(urls) - 1
        # Open WebUI apparie les deux listes par leur rang : une cle manquante
        # decalerait toutes les suivantes.
        while len(cles) < len(urls):
            cles.append("")

        if cles[rang] == INTERNAL_KEY and cfg.get("ENABLE_OPENAI_API"):
            return

        cles[rang] = INTERNAL_KEY
        cfg["ENABLE_OPENAI_API"] = True
        cfg["OPENAI_API_BASE_URLS"] = urls
        cfg["OPENAI_API_KEYS"] = cles
        r = await client.post(f"{WEBUI_URL}/openai/config/update",
                              headers=entetes, json=cfg)
        r.raise_for_status()
        log.info("Liaison chat -> routeur remise d'aplomb (la cle gardee par "
                 "Open WebUI ne correspondait plus).")
    except (httpx.HTTPError, ValueError, IndexError) as exc:
        log.warning("Liaison chat -> routeur non verifiee : %s", exc)


async def reparer_images_webui(client: httpx.AsyncClient, entetes: Dict[str, str]) -> None:
    """Meme remise d'aplomb que ci-dessus, pour la fabrication d'images.

    Le reglage Images d'Open WebUI garde, lui aussi, sa propre copie du mot de
    passe interne, posee une seule fois. Quand ce mot de passe change -- .env
    refait, ou recopie depuis un autre ordinateur --, le chat est repare par
    reparer_connexion_webui, les images non : le routeur refuse la demande
    (401) et l'interrupteur << Image >> ne rend qu'un texte. Mesure du
    13/09/2026 sur l'ordinateur de developpement : cle gardee par le reglage
    Images differente du mot de passe interne, alors que le chat marchait.

    On ne retouche qu'un reglage qui vise encore NOTRE route (moteur openai,
    notre adresse) : un autre moteur ou une autre adresse est un choix de
    l'utilisateur. Une cle Gemini collee dans ce champ, en revanche, est
    remplacee : le routeur ne l'accepterait jamais.
    """
    if not INTERNAL_KEY:
        return
    interne = os.getenv("FREE_TIER_MANAGER_INTERNAL_URL",
                        "http://free-tier-manager:8000/v1")
    try:
        r = await client.get(f"{WEBUI_URL}/api/v1/images/config", headers=entetes)
        r.raise_for_status()
        cfg = r.json()
        cfg.pop("status", None)
        adresse = str(cfg.get("IMAGES_OPENAI_API_BASE_URL") or "").rstrip("/")
        if cfg.get("IMAGE_GENERATION_ENGINE") != "openai" or adresse != interne.rstrip("/"):
            return
        if cfg.get("IMAGES_OPENAI_API_KEY") == INTERNAL_KEY:
            return
        cfg["IMAGES_OPENAI_API_KEY"] = INTERNAL_KEY
        r = await client.post(f"{WEBUI_URL}/api/v1/images/config/update",
                              headers=entetes, json=cfg)
        r.raise_for_status()
        log.info("Liaison images -> routeur remise d'aplomb (la cle gardee par "
                 "Open WebUI ne correspondait plus).")
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("Liaison images -> routeur non verifiee : %s", exc)


ARENA_FAIT = CONFIG_DIR / "open-webui-arena.json"


async def masquer_arena(client: httpx.AsyncClient, entetes: Dict[str, str]) -> None:
    """Retire << Arena Model >> du choix du chat, une seule fois.

    Open WebUI l'ajoute d'office (ENABLE_EVALUATION_ARENA_MODELS vaut true par
    defaut). Son temoin est a part de celui des reglages de confort : une
    installation qui a deja ce temoin recoit quand meme ce reglage, une fois.
    Ensuite, si l'utilisateur le remet dans Admin > Evaluations, il reste."""
    if ARENA_FAIT.exists():
        return
    url = f"{WEBUI_URL}/api/v1/evaluations/config"
    try:
        r = await client.get(url, headers=entetes)
        r.raise_for_status()
        if r.json().get("ENABLE_EVALUATION_ARENA_MODELS"):
            r = await client.post(url, headers=entetes, json={"ENABLE_EVALUATION_ARENA_MODELS": False})
            r.raise_for_status()
            etat = "Arena Model retire du chat"
        else:
            etat = "Arena Model deja absent"
    except (httpx.HTTPError, ValueError) as exc:
        # Pas de temoin : nouvel essai au prochain demarrage.
        log.warning("Arena Model non retire : %s", exc)
        return
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        ARENA_FAIT.write_text(json.dumps({
            "pose_le": time.strftime("%Y-%m-%d %H:%M:%S"),
            "etat": etat,
            "note": "Tant que ce fichier existe, Free AI Studio ne touche plus a Arena. "
                    "Pour le remettre : Open WebUI, Admin, Settings, Evaluations.",
        }, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        log.warning("Temoin Arena non ecrit (%s) : %s", ARENA_FAIT, exc)
    log.info("%s", etat)


QUOI_DE_NEUF_FAIT = CONFIG_DIR / "open-webui-quoi-de-neuf.json"


async def couper_quoi_de_neuf(client: httpx.AsyncClient, entetes: Dict[str, str]) -> None:
    """Coupe la fenetre << Quoi de neuf >> d'Open WebUI, une seule fois.

    A chaque nouvelle version, Open WebUI montre ses notes de version, en
    anglais, a tout administrateur -- et sans compte (WEBUI_AUTH=false), la
    personne EST l'administrateur (admin@localhost, le compte de ce jeton).
    Vu le 25/09/2026 au passage a 0.11.4 ; l'utilisateur : << switch it off >>.
    C'est le reglage << What's new >> de l'interface (showChangelog). Depuis
    0.11.4, Open WebUI fusionne les reglages d'interface champ par champ : on
    n'envoie que celui-la, les autres restent. Ensuite, si l'utilisateur le
    remet (Parametres, Interface), il reste."""
    if QUOI_DE_NEUF_FAIT.exists():
        return
    try:
        r = await client.post(f"{WEBUI_URL}/api/v1/users/user/settings/update",
                              headers=entetes, json={"ui": {"showChangelog": False}})
        r.raise_for_status()
        if (r.json().get("ui") or {}).get("showChangelog") is not False:
            raise ValueError("reglage non garde par Open WebUI")
    except (httpx.HTTPError, ValueError) as exc:
        # Pas de temoin : nouvel essai au prochain demarrage.
        log.warning("Fenetre << Quoi de neuf >> non coupee : %s", exc)
        return
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        QUOI_DE_NEUF_FAIT.write_text(json.dumps({
            "pose_le": time.strftime("%Y-%m-%d %H:%M:%S"),
            "etat": "fenetre << Quoi de neuf >> coupee",
            "note": "Tant que ce fichier existe, Free AI Studio ne touche plus a ce reglage. "
                    "Pour la remettre : chat, Parametres, Interface, What's new.",
        }, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        log.warning("Temoin << Quoi de neuf >> non ecrit (%s) : %s", QUOI_DE_NEUF_FAIT, exc)
    log.info("Fenetre << Quoi de neuf >> d'Open WebUI coupee")


INTERPRETEUR_FAIT = CONFIG_DIR / "open-webui-interpreteur.json"


async def couper_interpreteur(client: httpx.AsyncClient, entetes: Dict[str, str]) -> None:
    """Coupe l'interpreteur de code d'Open WebUI, une seule fois.

    Interrupteur mis, Open WebUI demande au modele d'ecrire du Python entre des
    balises, puis l'execute dans le navigateur. Les modeles gratuits ferment mal
    ces balises. Mesure du 15/09/2026 : le 14/09, << fais moi un cube en svg >>
    a fini en erreur de syntaxe Python puis en bulle vide ; rejouee avec
    l'invite de l'interpreteur, la demande rend encore une balise jamais
    fermee ; sans elle, le dessin arrive dans la reponse.

    Le bouton << Executer >> d'un bloc de code reste : c'est la personne qui le
    declenche. Meme regle que pour Arena : temoin a part, et un reglage remis
    par l'utilisateur dans l'administration reste."""
    if INTERPRETEUR_FAIT.exists():
        return
    url = f"{WEBUI_URL}/api/v1/configs/code_execution"
    try:
        r = await client.get(url, headers=entetes)
        r.raise_for_status()
        cfg = r.json()
        if cfg.get("ENABLE_CODE_INTERPRETER"):
            cfg["ENABLE_CODE_INTERPRETER"] = False
            r = await client.post(url, headers=entetes, json=cfg)
            r.raise_for_status()
            etat = "Interpreteur de code d'Open WebUI coupe"
        else:
            etat = "Interpreteur de code d'Open WebUI deja coupe"
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        # Pas de temoin : nouvel essai au prochain demarrage.
        log.warning("Interpreteur de code non coupe : %s", exc)
        return
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        INTERPRETEUR_FAIT.write_text(json.dumps({
            "pose_le": time.strftime("%Y-%m-%d %H:%M:%S"),
            "etat": etat,
            "note": "Tant que ce fichier existe, Free AI Studio ne touche plus a "
                    "l'interpreteur de code. Pour le remettre : Open WebUI, "
                    "Panneau d'administration, puis Execution de code.",
        }, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        log.warning("Temoin de l'interpreteur non ecrit (%s) : %s", INTERPRETEUR_FAIT, exc)
    log.info("%s", etat)


# --- La dictee : Groq si possible, sinon le Whisper du routeur ------------------
# Open WebUI envoie chaque dictee au routeur, qui choisit a chaque fois :
# - choix "groq" (par defaut) : Groq si sa cle est branchee ; sinon, ou s'il
#   refuse (limite, panne, cle), le Whisper du routeur, sans message d'erreur ;
# - choix "local" : jamais Groq, la voix ne quitte pas l'ordinateur.
# Le choix se fait sur la page d'accueil du Studio (/studio).
DICTEE_MODES = ("groq", "local")
DICTEE_CHOIX = CONFIG_DIR / "dictee.json"
WHISPER_SILENCES = os.getenv("WHISPER_VAD_FILTER", "true").lower() == "true"
WHISPER_DOSSIER = os.getenv("WHISPER_MODEL_DIR", "/modeles")
_whisper: Dict[str, Any] = {"modele": None}
_whisper_verrou = threading.Lock()
# Alignement mot a mot (/v1/audio/alignement), pour le nettoyage du dialogue.
# MODELE ET VERROU A PART, et les deux separations comptent :
#   - meme emplacement = le medium evincerait le small de la dictee a chaque
#     nettoyage, et la dictee redeviendrait lente sans que personne comprenne ;
#   - meme verrou = une dictee interactive attendrait derriere un alignement de
#     60 s. Les deux se disputeront le processeur ; une dictee ralentie vaut
#     mieux qu'une dictee bloquee.
# << medium >> est le choix de l'utilisateur, 17/09/2026 (<< medium, comme la
# reparation validee >>) : c'est le modele avec lequel les cinq intrusions ont
# ete trouvees et la reparation approuvee a l'oreille.
WHISPER_ALIGNEMENT = os.getenv("ALIGNEMENT_WHISPER_MODEL", "medium").strip() or "medium"
_whisper_align: Dict[str, Any] = {"modele": None}
_whisper_align_verrou = threading.Lock()
DICTEE_MODELE = "free-ai-dictee"
# Releve du 15/09/2026 (console.groq.com/docs/speech-to-text et /rate-limits) :
# taux d'erreur annonce par Groq 10,3 % (12 % pour la variante turbo) ; palier
# gratuit de 20 requetes par minute, 2 000 par jour, 25 Mo par fichier.
GROQ_DICTEE_MODELE = os.getenv("GROQ_STT_MODEL", "whisper-large-v3")


def langue_de_dictee(valeur: Optional[str]) -> Optional[str]:
    """<< auto >> ou vide : Whisper reconnait la langue ; sinon le code donne (fr, en...)."""
    v = (valeur or "").strip().lower()
    return None if v in ("", "auto") else v


# Langue de la dictee. << auto >> par defaut depuis le 15/09/2026, a la demande
# de l'utilisateur (<< il fonctionne en francais mais plus en anglais :! il
# traduit >>) : forcee en francais, une dictee en anglais etait TRADUITE en
# francais par Whisper. Un code (fr, en...) la force de nouveau.
DICTEE_LANGUE = langue_de_dictee(os.getenv("DICTEE_LANGUE", "auto"))
# Sur le Whisper de l'ordinateur, la langue reconnue doit etre l'une de celles-ci ;
# sinon, on retient la plus probable de la liste. Une dictee de quelques mots
# peut etre prise pour une langue voisine : ce garde-fou evite de la transcrire
# dans une langue que personne n'a parlee.
DICTEE_LANGUES = [x.strip().lower() for x in os.getenv("DICTEE_LANGUES", "fr,en").split(",")
                  if x.strip()] or ["fr"]


def langue_retenue(detectee: Optional[str], probas, permises: List[str]) -> str:
    """La langue reconnue si elle est permise, sinon la plus probable des permises."""
    if detectee in permises:
        return detectee
    classees = [code for code, _ in sorted(probas or [], key=lambda p: -p[1]) if code in permises]
    return classees[0] if classees else permises[0]
# Mesure du 15/09/2026, 4 coeurs de l'ordinateur de developpement, sans carte
# graphique, trois dictees de 4 a 7 s : base 0,5 s et 0,27 Gio ; small 0,7 a
# 0,9 s et 0,95 Gio ; large-v3-turbo 2,6 a 3 s et 2,6 Gio. small corrige
# << 3,4,5,5 >> en << 3 x 5, 15 >> ; turbo fait un peu mieux, pour trois fois
# la memoire d'un portable de debutant.
WHISPER_LOCAL = os.getenv("WHISPER_MODEL", "small").strip() or "small"
DICTEE_MAX_OCTETS = 25_000_000
DICTEE_FAIT = CONFIG_DIR / "open-webui-dictee.json"


def dictee_mode() -> str:
    """Le choix fait sur /studio, sinon DICTEE_MODE du .env, sinon Groq."""
    try:
        mode = json.loads(DICTEE_CHOIX.read_text(encoding="utf-8")).get("mode")
    except (OSError, ValueError, AttributeError):
        mode = None
    if mode not in DICTEE_MODES:
        mode = os.getenv("DICTEE_MODE", "groq").strip().lower()
    return mode if mode in DICTEE_MODES else "groq"


def dictee_groq_possible() -> bool:
    return dictee_mode() == "groq" and provider_allowed("groq")


def transcrire_local(audio: bytes, langue: Optional[str]) -> str:
    """Le Whisper du routeur, sur le processeur, sans carte graphique.

    Charge a la premiere dictee locale, puis garde en memoire. Un seul calcul a
    la fois : deux dictees simultanees se partageraient les memes coeurs."""
    from faster_whisper import WhisperModel  # lourd : importe seulement ici

    with _whisper_verrou:
        if _whisper["modele"] is None:
            _whisper["modele"] = WhisperModel(WHISPER_LOCAL, device="cpu", compute_type="int8",
                                              download_root=WHISPER_DOSSIER)
        modele = _whisper["modele"]
        segments, info = modele.transcribe(io.BytesIO(audio), beam_size=5,
                                           vad_filter=WHISPER_SILENCES, language=langue)
        if langue is None:
            # Le texte ne se calcule qu'en lisant les segments : le second appel
            # ne refait que la preparation de l'audio.
            retenue = langue_retenue(info.language, info.all_language_probs, DICTEE_LANGUES)
            if retenue != info.language:
                segments, _ = modele.transcribe(io.BytesIO(audio), beam_size=5,
                                                vad_filter=WHISPER_SILENCES, language=retenue)
        return "".join(s.text for s in segments).strip()


def prechauffer_whisper() -> None:
    """Telecharge le modele au demarrage, sans le charger en memoire : la
    premiere dictee locale, ou le premier repli, n'attend pas le telechargement."""
    try:
        from faster_whisper.utils import download_model
        download_model(WHISPER_LOCAL, cache_dir=WHISPER_DOSSIER)
    except Exception as exc:  # reseau coupe, disque plein, paquet absent
        log.warning("Whisper local non telecharge d'avance (%s) : %s", WHISPER_LOCAL, exc)
        return
    log.info("Whisper local pret (%s)", WHISPER_LOCAL)


def transcrire_alignement(audio: bytes, langue: Optional[str]) -> Dict[str, Any]:
    """Transcrit MOT A MOT, avec l'instant de chaque mot.

    Sert le nettoyage du dialogue a deux voix : comparer ce qui a ete ENTENDU
    au texte ENVOYE, et retirer ce que le modele a ajoute de lui-meme.

    TROIS REGLAGES QUI NE SONT PAS DES PREFERENCES. Chacun a ete paye par un
    essai rate le 17/09/2026, et les inverser rendrait cette route inutile sans
    qu'aucune erreur ne s'affiche :

      vad_filter=False -- le filtre de detection de voix SUPPRIME les passages
      faibles entre deux repliques, c'est-a-dire exactement ceux qu'on examine.
      Actif, il efface la preuve avant qu'on la regarde.

      condition_on_previous_text=False -- sinon Whisper se sert du contexte pour
      rendre un texte plausible : il REPARE ce qu'il entend, et l'intrusion
      disparait du rapport.

      word_timestamps=True -- sans les instants, on saurait qu'il y a une
      intrusion sans savoir ou couper.

    RESERVE, a dire a qui lira le resultat : Whisper SOUS-ESTIME. Entraine a
    produire du langage bien forme, il rend un charabia par le mot reel le plus
    proche. Ce qui ressort est un plancher, pas un compte.
    """
    from faster_whisper import WhisperModel  # lourd : importe seulement ici

    with _whisper_align_verrou:
        if _whisper_align["modele"] is None:
            # Telecharge a la PREMIERE demande, pas au demarrage. Ce modele pese
            # plus lourd que celui de la dictee, et la plupart des installations
            # ne s'en serviront jamais : le prechauffer couterait ce poids a
            # tout le monde pour une fonction que peu utilisent.
            _whisper_align["modele"] = WhisperModel(
                WHISPER_ALIGNEMENT, device="cpu", compute_type="int8",
                download_root=WHISPER_DOSSIER)
        modele = _whisper_align["modele"]
        segments, info = modele.transcribe(
            io.BytesIO(audio), language=langue, beam_size=5, temperature=0.0,
            word_timestamps=True, vad_filter=False,
            condition_on_previous_text=False)
        mots: List[Dict[str, Any]] = []
        for segment in segments:
            for mot in (segment.words or []):
                texte = str(mot.word).strip()
                if texte:
                    mots.append({"mot": texte,
                                 "debut": round(float(mot.start), 3),
                                 "fin": round(float(mot.end), 3)})
    return {"modele": WHISPER_ALIGNEMENT, "langue": info.language,
            "duree": round(float(info.duration), 2), "mots": mots}


async def aligner_dictee(client: httpx.AsyncClient, entetes: Dict[str, str]) -> None:
    """Confie la dictee d'Open WebUI au routeur, une fois ; ensuite, a chaque
    demarrage, verifie seulement la cle interne de cette liaison.

    Mesure du 15/09/2026 : la dictee tournait sur le Whisper << base >> d'Open
    WebUI, sans langue ; il devinait le francais a 55 % et rendait << 3,4,5,5 >>.
    Le routeur choisit ensuite a chaque dictee (voir /v1/audio/transcriptions).

    La premiere fois, seulement si Open WebUI est encore sur son Whisper
    d'origine : un autre moteur est un choix de l'administration, qui reste. Le
    Whisper d'Open WebUI remis apres coup reste aussi (temoin)."""
    if not INTERNAL_KEY:
        return
    interne = os.getenv("FREE_TIER_MANAGER_INTERNAL_URL",
                        "http://free-tier-manager:8000/v1").rstrip("/")
    try:
        r = await client.get(f"{WEBUI_URL}/api/v1/audio/config", headers=entetes)
        r.raise_for_status()
        cfg = r.json()
        stt = dict(cfg["stt"])
        tts = dict(cfg["tts"])
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        log.warning("Dictee non reglee : %s", exc)
        return

    moteur = stt.get("ENGINE") or ""
    notre_route = (moteur == "openai"
                   and str(stt.get("OPENAI_API_BASE_URL") or "").rstrip("/") == interne)
    if notre_route:
        if stt.get("OPENAI_API_KEY") == INTERNAL_KEY:
            return
        voulu = dict(stt, OPENAI_API_KEY=INTERNAL_KEY)
        etat = ("Liaison dictee -> routeur remise d'aplomb (la cle gardee par "
                "Open WebUI ne correspondait plus)")
    elif moteur == "" and not DICTEE_FAIT.exists():
        voulu = dict(stt, ENGINE="openai", OPENAI_API_BASE_URL=interne,
                     OPENAI_API_KEY=INTERNAL_KEY, OPENAI_API_REQUEST_FORMAT="multipart",
                     MODEL=DICTEE_MODELE)
        etat = "Dictee confiee au routeur (Groq si possible, sinon Whisper %s)" % WHISPER_LOCAL
    else:
        return

    try:
        r = await client.post(f"{WEBUI_URL}/api/v1/audio/config/update", headers=entetes,
                              json={"tts": tts, "stt": voulu})
        r.raise_for_status()
    except httpx.HTTPError as exc:
        log.warning("Dictee non reglee : %s", exc)
        return
    if not DICTEE_FAIT.exists():
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            DICTEE_FAIT.write_text(json.dumps({
                "pose_le": time.strftime("%Y-%m-%d %H:%M:%S"),
                "etat": etat,
                "note": "Tant que ce fichier existe, Free AI Studio ne reprend plus la "
                        "dictee d'Open WebUI : un autre moteur choisi dans Open WebUI "
                        "(Panneau d'administration, Audio) reste. Le choix entre Groq "
                        "et cet ordinateur se fait sur la page d'accueil du Studio.",
            }, indent=2, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            log.warning("Temoin de la dictee non ecrit (%s) : %s", DICTEE_FAIT, exc)
    log.info("%s", etat)


# --- Lire a haute voix : une voix par langue, sur cet ordinateur -----------------
# Jusqu'au 15/09/2026, le 🔊 du chat prenait la voix du navigateur. Open WebUI ne
# lui donne pas la langue du texte (releve dans son code, version 0.11.3) : le
# navigateur prenait sa voix par defaut, anglaise, et lisait le francais avec
# l'accent anglais. Le routeur lit desormais lui-meme, avec Piper et une voix
# francaise, sur le processeur : sans cle, et le texte ne quitte pas l'ordinateur.
# Depuis le 23/09/2026, Piper (GPL-3.0-or-later) tourne dans son propre
# conteneur, `voix/`, et le routeur (MIT) l'appelle par HTTP sans rien en
# importer (PLAN.md point 15). Ici restent le nettoyage du texte, le decoupage
# par langue et le collage des morceaux ; les fichiers de voix sont la-bas.
VOIX_MODELE = "free-ai-voix"
# Le nom de la voix de chaque langue. La liste complete (revision, empreintes)
# est dans voix/app.py ; tests/test_voix.py echoue si les deux divergent.
VOIX = {"fr": {"nom": "fr_FR-siwis-medium"}, "en": {"nom": "en_US-norman-medium"}}
VOIX_DEFAUT = "fr"
VOIX_NOM = VOIX[VOIX_DEFAUT]["nom"]  # la voix annoncee a Open WebUI
VOIX_URL = os.getenv("VOIX_URL", "http://voix:8000").rstrip("/")
VOIX_MAX_CARACTERES = 10_000
VOIX_FAIT = CONFIG_DIR / "open-webui-voix.json"

# Mots les plus courants de chaque langue : ils suffisent a trancher une phrase
# entiere, sans rien installer de plus. Une phrase sans aucun de ces mots garde
# la langue de la phrase precedente.
MOTS_FR = {"le", "la", "les", "un", "une", "des", "du", "de", "et", "est", "sont", "que",
           "qui", "pour", "avec", "dans", "vous", "nous", "je", "tu", "il", "elle", "on",
           "ce", "cette", "ces", "mais", "pas", "plus", "tout", "comme", "sur", "au", "aux",
           "par", "son", "sa", "ses", "leur", "peut", "faire", "fait", "bien", "aussi",
           "encore", "alors", "donc", "votre", "notre", "merci", "oui", "non", "ici"}
MOTS_EN = {"the", "an", "of", "and", "is", "are", "was", "were", "that", "which", "for",
           "with", "in", "you", "we", "he", "she", "it", "this", "these", "those", "but",
           "not", "more", "all", "like", "to", "by", "his", "her", "their", "can", "do",
           "does", "did", "well", "also", "still", "so", "your", "our", "thanks", "what",
           "how", "there", "here", "about", "from", "have", "has", "will", "would"}
ACCENTS = re.compile(r"[àâäçéèêëîïôöùûüœ]")
PHRASE = re.compile(r"[^.!?…]+[.!?…]*\s*")


def texte_a_lire(texte: str) -> str:
    """Retire ce qu'on ne veut pas entendre : blocs de code, liens, signes de
    mise en forme du chat (sinon la voix lit << asterisque >>)."""
    texte = re.sub(r"```.*?```", " ", texte, flags=re.S)
    texte = re.sub(r"https?://\S+", " ", texte)
    texte = re.sub(r"[*_#`>|~]+", " ", texte)
    return " ".join(texte.split())


def langue_du_texte(texte: str, defaut: str = VOIX_DEFAUT) -> str:
    """Francais ou anglais ? Par les mots les plus courants, et les accents."""
    mots = re.findall(r"[a-zà-öø-ÿ']+", texte.lower())
    francais = sum(1 for m in mots if m in MOTS_FR) + bool(ACCENTS.search(texte.lower()))
    anglais = sum(1 for m in mots if m in MOTS_EN)
    if francais > anglais:
        return "fr"
    if anglais > francais:
        return "en"
    return defaut


def decouper_par_langue(texte: str, defaut: str = VOIX_DEFAUT) -> List[Any]:
    """Coupe en phrases, donne une langue a chacune, puis recolle les phrases
    voisines de meme langue : une seule voix chargee par bloc."""
    morceaux: List[Any] = []
    courant = defaut
    for phrase in PHRASE.findall(texte):
        if not phrase.strip():
            continue
        courant = langue_du_texte(phrase, courant)
        if morceaux and morceaux[-1][0] == courant:
            morceaux[-1] = (courant, morceaux[-1][1] + phrase)
        else:
            morceaux.append((courant, phrase))
    return morceaux or [(defaut, texte)]


def coller_wav(sons: List[bytes]) -> bytes:
    """Un seul WAV a partir de plusieurs. Les voix ont le meme format (22 050 Hz,
    mono, 16 bits) : les echantillons se suivent sans conversion."""
    if len(sons) == 1:
        return sons[0]
    tampon = io.BytesIO()
    sortie = None
    try:
        for son in sons:
            with wave.open(io.BytesIO(son), "rb") as lu:
                if sortie is None:
                    sortie = wave.open(tampon, "wb")
                    sortie.setparams(lu.getparams())
                sortie.writeframes(lu.readframes(lu.getnframes()))
    finally:
        if sortie is not None:
            sortie.close()
    return tampon.getvalue()


def lire_local(texte: str, vitesse: float) -> bytes:
    """Rend un WAV 16 bits mono, chaque phrase lue par la voix de sa langue.
    Le service `voix` lit un morceau a la fois, sur cet ordinateur. Le premier
    appel peut attendre le telechargement d'une voix (63 Mo)."""
    sons = []
    with httpx.Client(timeout=httpx.Timeout(300.0, connect=5.0)) as client:
        for langue, morceau in decouper_par_langue(texte):
            r = client.post(VOIX_URL + "/lire",
                            json={"langue": langue, "texte": morceau, "vitesse": vitesse})
            r.raise_for_status()
            sons.append(r.content)
    return coller_wav(sons)


async def aligner_voix(client: httpx.AsyncClient, entetes: Dict[str, str]) -> None:
    """Confie le 🔊 d'Open WebUI au routeur, une fois ; ensuite, a chaque
    demarrage, verifie seulement la cle interne de cette liaison.

    Memes regles que la dictee : seulement si Open WebUI lit encore avec la voix
    du navigateur ; un autre moteur est un choix de l'administration, qui reste,
    et la voix du navigateur remise apres coup reste aussi (temoin)."""
    if not INTERNAL_KEY:
        return
    interne = os.getenv("FREE_TIER_MANAGER_INTERNAL_URL",
                        "http://free-tier-manager:8000/v1").rstrip("/")
    try:
        r = await client.get(f"{WEBUI_URL}/api/v1/audio/config", headers=entetes)
        r.raise_for_status()
        cfg = r.json()
        stt = dict(cfg["stt"])
        tts = dict(cfg["tts"])
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        log.warning("Lecture a haute voix non reglee : %s", exc)
        return

    moteur = tts.get("ENGINE") or ""
    notre_route = (moteur == "openai"
                   and str(tts.get("OPENAI_API_BASE_URL") or "").rstrip("/") == interne)
    if notre_route:
        if tts.get("OPENAI_API_KEY") == INTERNAL_KEY:
            return
        voulu = dict(tts, OPENAI_API_KEY=INTERNAL_KEY)
        etat = ("Liaison lecture a haute voix -> routeur remise d'aplomb (la cle "
                "gardee par Open WebUI ne correspondait plus)")
    elif moteur == "" and not VOIX_FAIT.exists():
        voulu = dict(tts, ENGINE="openai", OPENAI_API_BASE_URL=interne,
                     OPENAI_API_KEY=INTERNAL_KEY, MODEL=VOIX_MODELE, VOICE=VOIX_NOM)
        etat = "Lecture a haute voix confiee au routeur (Piper, %s)" % VOIX_NOM
    else:
        return

    try:
        r = await client.post(f"{WEBUI_URL}/api/v1/audio/config/update", headers=entetes,
                              json={"tts": voulu, "stt": stt})
        r.raise_for_status()
    except httpx.HTTPError as exc:
        log.warning("Lecture a haute voix non reglee : %s", exc)
        return
    if not VOIX_FAIT.exists():
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            VOIX_FAIT.write_text(json.dumps({
                "pose_le": time.strftime("%Y-%m-%d %H:%M:%S"),
                "etat": etat,
                "note": "Tant que ce fichier existe, Free AI Studio ne reprend plus la "
                        "lecture a haute voix d'Open WebUI : la voix du navigateur, ou "
                        "un autre moteur, choisis dans Open WebUI (Panneau "
                        "d'administration, Audio) restent.",
            }, indent=2, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            log.warning("Temoin de la lecture a haute voix non ecrit (%s) : %s", VOIX_FAIT, exc)
    log.info("%s", etat)


async def poser_reglages_webui() -> None:
    faits: List[str] = []
    echecs: List[str] = []
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0)) as client:
        # Open WebUI demarre apres nous : on attend, sans jamais bloquer le
        # routeur lui-meme (cette fonction tourne dans une tache de fond).
        for _ in range(120):
            try:
                r = await client.get(f"{WEBUI_URL}/health")
                if r.status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            await asyncio.sleep(5)
        else:
            log.info("Open WebUI n'a pas repondu : reglages remis a plus tard.")
            return

        jeton = await webui_jeton(client)
        if not jeton:
            log.info("Open WebUI demande un compte : recherche web et image a "
                     "activer depuis ses parametres d'administration.")
            return
        entetes = {"Authorization": f"Bearer {jeton}"}

        # 0. La liaison elle-meme, verifiee a chaque demarrage. Elle passe AVANT
        #    le temoin ci-dessous : sans elle, il n'y a aucun modele dans le chat
        #    et tout le reste est sans objet.
        await reparer_connexion_webui(client, entetes)
        # Meme chose pour la copie du mot de passe que garde le reglage Images.
        await reparer_images_webui(client, entetes)
        # Avant le temoin, lui aussi : il a son propre temoin (voir masquer_arena).
        await masquer_arena(client, entetes)
        await couper_interpreteur(client, entetes)
        await couper_quoi_de_neuf(client, entetes)
        # A chaque demarrage : une cle Groq a pu arriver ou partir entre-temps.
        await aligner_dictee(client, entetes)
        # Apres la dictee : elle relit les reglages audio que la dictee vient d'ecrire.
        await aligner_voix(client, entetes)

        # Les reglages de confort, eux, ne se posent qu'une fois : ce que
        # l'utilisateur y change ensuite lui appartient.
        if REGLAGES_FAITS.exists():
            return

        # 1. Appel d'outils << legacy >>. Sans cela, les interrupteurs
        #    << Recherche Web >> et << Image >> ne declenchent RIEN : Open WebUI
        #    se contente alors de proposer l'outil au modele, qui decide seul --
        #    et avec le routeur gratuit, la reponse revenait vide (mesure du
        #    09/09 : bulle vide, aucun appel a /v1/images/generations). En
        #    << legacy >>, c'est Open WebUI lui-meme qui fabrique l'image ou
        #    lance la recherche des que l'interrupteur est mis. Ce que le
        #    debutant coche se produit.
        try:
            r = await client.get(f"{WEBUI_URL}/api/v1/configs/models", headers=entetes)
            cfg = r.json()
            cfg.pop("status", None)
            params = dict(cfg.get("DEFAULT_MODEL_PARAMS") or {})
            if params.get("function_calling") != "legacy":
                params["function_calling"] = "legacy"
                cfg["DEFAULT_MODEL_PARAMS"] = params
                r = await client.post(f"{WEBUI_URL}/api/v1/configs/models",
                                      headers=entetes, json=cfg)
                r.raise_for_status()
                faits.append("interrupteurs d'integrations effectifs")
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("Appel d'outils non regle : %s", exc)
            echecs.append("appel d'outils")

        # 2. Exemples de depart en francais, l'interface l'etant deja.
        try:
            r = await client.post(f"{WEBUI_URL}/api/v1/configs/suggestions",
                                  headers=entetes, json={"suggestions": SUGGESTIONS})
            r.raise_for_status()
            faits.append("exemples de depart en francais")
        except httpx.HTTPError as exc:
            log.warning("Exemples de depart non poses : %s", exc)
            echecs.append("exemples de depart")

        # 3. Recherche web. DuckDuckGo ne demande ni cle ni compte.
        try:
            r = await client.get(f"{WEBUI_URL}/api/v1/retrieval/config", headers=entetes)
            cfg = r.json()
            cfg.pop("status", None)
            web = cfg.get("web") or {}
            if not web.get("ENABLE_WEB_SEARCH") or not web.get("WEB_SEARCH_ENGINE"):
                web["ENABLE_WEB_SEARCH"] = True
                web["WEB_SEARCH_ENGINE"] = os.getenv("WEB_SEARCH_ENGINE", "duckduckgo")
                cfg["web"] = web
                r = await client.post(f"{WEBUI_URL}/api/v1/retrieval/config/update",
                                      headers=entetes, json=cfg)
                r.raise_for_status()
                faits.append("recherche web (%s)" % web["WEB_SEARCH_ENGINE"])
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("Recherche web non activee : %s", exc)
            echecs.append("recherche web")

        # 4. Fabrication d'images, adressee a NOTRE route /v1/images/generations.
        #    La cle Google reste ainsi au seul endroit ou le debutant la saisit.
        try:
            r = await client.get(f"{WEBUI_URL}/api/v1/images/config", headers=entetes)
            cfg = r.json()
            cfg.pop("status", None)
            if not cfg.get("ENABLE_IMAGE_GENERATION"):
                cfg["ENABLE_IMAGE_GENERATION"] = True
                cfg["IMAGE_GENERATION_ENGINE"] = "openai"
                cfg["IMAGES_OPENAI_API_BASE_URL"] = os.getenv(
                    "FREE_TIER_MANAGER_INTERNAL_URL", "http://free-tier-manager:8000/v1")
                cfg["IMAGES_OPENAI_API_KEY"] = INTERNAL_KEY
                cfg["IMAGE_GENERATION_MODEL"] = IMAGE_MODEL
                cfg["IMAGE_SIZE"] = IMAGE_SIZE_DEFAUT
                r = await client.post(f"{WEBUI_URL}/api/v1/images/config/update",
                                      headers=entetes, json=cfg)
                r.raise_for_status()
                faits.append("fabrication d'images")
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("Fabrication d'images non activee : %s", exc)
            echecs.append("fabrication d'images")

    # Un reglage a echoue : pas de temoin, tout est retente au prochain
    # demarrage. Jusqu'au 13/09/2026, le temoin etait pose malgre l'echec, et le
    # reglage manque ne revenait jamais -- sans << legacy >>, l'interrupteur
    # Image ne fait rien, sans un mot.
    if echecs:
        log.warning("Reglages Open WebUI incomplets (%s) : nouvel essai au prochain "
                    "demarrage.", ", ".join(echecs))
        return

    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        REGLAGES_FAITS.write_text(
            json.dumps({
                "pose_le": time.strftime("%Y-%m-%d %H:%M:%S"),
                "reglages": faits,
                "note": "Tant que ce fichier existe, Free AI Studio ne retouche plus "
                        "les reglages d'Open WebUI : ce que vous y changez reste. "
                        "Supprimez ce fichier et redemarrez pour les reposer.",
            }, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError as exc:
        log.warning("Temoin de reglages non ecrit (%s) : %s", REGLAGES_FAITS, exc)
    log.info("Reglages Open WebUI poses : %s", ", ".join(faits) or "rien a changer")


@app.get("/health")
async def health():
    return {"ok": True, "service": "free-tier-manager", "free_only": FREE_ONLY}


@app.get("/status")
async def status(authorization: Optional[str] = Header(default=None)):
    if not auth_ok(authorization):
        raise HTTPException(status_code=401, detail="Unauthorized")
    return await safe_status()








async def verify_key(name: str, key: str) -> Dict[str, Any]:
    """Essaie vraiment la cle chez le fournisseur. Une cle n'est jamais declaree
    bonne sans qu'un appel ait abouti : un `max_tokens: 1` coute zero sur les
    plans gratuits et evite d'annoncer un chat qui ne repondra pas."""
    p = PROVIDERS[name]
    url = p["base_url"].rstrip("/") + "/chat/completions"
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "User-Agent": "Free-AI-Studio/1.0",
    }
    if name == "openrouter":
        headers["X-Title"] = "Free AI Studio"
    payload = {
        "model": p["model"],
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
        "stream": False,
    }
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(url, headers=headers, json=payload)
    except httpx.HTTPError as exc:
        return {
            "valide": False,
            "message": "Le fournisseur n'a pas repondu (%s). Verifiez votre connexion Internet." % type(exc).__name__,
        }

    # Les trois fournisseurs ne rendent pas la meme forme : OpenRouter et Groq un
    # objet {"error": {"message": ...}}, Gemini parfois une LISTE d'objets. Un
    # acces direct .get() plantait le point d'entree et le navigateur n'affichait
    # qu'un « Internal Server Error » illisible au lieu du motif du refus.
    def message_erreur(body: Any) -> str:
        if isinstance(body, list):
            body = body[0] if body else None
        if not isinstance(body, dict):
            return ""
        err = body.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or "")
        if isinstance(err, str):
            return err
        return str(body.get("message") or "")

    try:
        detail = message_erreur(response.json())
    except ValueError:
        detail = ""
    detail = (detail or response.text)[:300]

    if response.status_code == 200:
        return {"valide": True, "message": "Cle valide : le fournisseur a repondu."}
    if response.status_code == 429:
        return {
            "valide": True,
            "message": "Cle valide, mais le quota du moment est atteint. Elle est enregistree et servira des que le quota repart. " + detail,
        }
    # Le motif du fournisseur est en anglais : il suit la phrase francaise, annonce.
    motif = (" Reponse du fournisseur, en anglais : " + detail) if detail.strip() else ""
    # Google refuse une cle inconnue par un 400 << API key not valid >>, pas un 401.
    cle_inconnue = response.status_code == 400 and "api key" in detail.lower().replace("_", " ")
    if response.status_code in (401, 403) or cle_inconnue:
        return {
            "valide": False,
            "message": "Cle refusee. Verifiez que vous l'avez copiee en entier, sans espace au debut ni a la fin." + motif,
        }
    return {
        "valide": False,
        "message": "Le fournisseur a refuse l'essai (HTTP %d)." % response.status_code + motif,
    }


@app.get("/quotas/etat")
async def quotas_etat():
    return etat_quotas()


@app.get("/cles/etat")
async def cles_etat():
    fournisseurs = []
    cles_deja_demandees: set = set()
    for name in provider_order():
        # UNE CARTE PAR CLÉ, pas par service (20/09/2026). Free AI Max partage la
        # clé de Gemini : même `key_env`, même projet Google, seul le quota
        # diffère. Un `FREE_PROVIDER_ORDER` contenant `gemini_max` posait donc
        # une deuxième carte sur /cles, sans titre ni mode d'emploi — parce que
        # `PROVIDER_HELP` ne le connaît pas — qui redemandait la clé saisie
        # juste au-dessus. Un débutant à qui l'on demande deux fois la même clé
        # croit s'être trompé la première fois.
        cle_env = PROVIDERS[name]["key_env"]
        if cle_env in cles_deja_demandees:
            continue
        cles_deja_demandees.add(cle_env)
        aide = PROVIDER_HELP.get(name, {})
        key = provider_key(name)
        fournisseurs.append({
            "nom": name,
            # `titre_de` et non l'aide seule : un service sans carte d'aide
            # s'affichait sous son nom de code, `gemini_max`.
            "titre": titre_de(name),
            "role": aide.get("role", ""),
            "url": aide.get("url", ""),
            "repere": aide.get("repere", ""),
            "renseignee": bool(key),
            "indice": mask(key) if key else "",
            "source": key_source(name),
            "active": provider_allowed(name),
            "autorise": enabled(name),
        })
    return {
        "fournisseurs": fournisseurs,
        "chat_pret": any(f["active"] for f in fournisseurs),
    }


REFUS_AUTRE_SITE = ("Cette demande ne vient pas d'une page du Studio : refusee. "
                    "Ouvrez la page du Studio et recommencez.")


def exiger_page_du_studio(request) -> None:
    """Un bouton du Studio, pas une page d'un autre site (16/09/2026).

    Le Studio ecoute sur cet ordinateur, sans mot de passe : n'importe quel
    site ouvert dans le meme navigateur pouvait lui envoyer une demande, sans
    meme lire la reponse. Cela suffisait pour effacer une cle ou lancer une
    mise a jour. Le navigateur dit lui-meme d'ou vient la demande, et une page
    ne peut pas mentir sur ces deux en-tetes."""
    venue_de = request.headers.get("sec-fetch-site", "").strip().lower()
    if venue_de and venue_de not in ("same-origin", "none"):
        raise HTTPException(status_code=403, detail=REFUS_AUTRE_SITE)
    origine = request.headers.get("origin", "").strip()
    if origine and origine.split("//", 1)[-1] != request.headers.get("host", ""):
        raise HTTPException(status_code=403, detail=REFUS_AUTRE_SITE)


def exiger_json(request) -> None:
    """JSON exige : un autre site ne peut pas en envoyer sans une verification
    prealable du navigateur, que le routeur n'accepte pas."""
    if not request.headers.get("content-type", "").startswith("application/json"):
        raise HTTPException(status_code=415, detail="JSON attendu")


@app.post("/cles/tester")
async def cles_tester(request: Request):
    exiger_page_du_studio(request)
    exiger_json(request)
    body = await request.json()
    name = str(body.get("fournisseur", "")).strip().lower()
    key = str(body.get("cle", "")).strip()
    if name not in PROVIDERS:
        raise HTTPException(status_code=400, detail="Fournisseur inconnu")
    if not key:
        raise HTTPException(status_code=400, detail="Aucune cle fournie")
    result = await verify_key(name, key)
    env_name = PROVIDERS[name]["key_env"]
    if result["valide"]:
        store_key(env_name, key)
        log.info("cle enregistree pour %s (source interface)", name)
        if os.getenv(env_name, "").strip():
            # Sans cet avertissement, coller une cle ici serait sans effet visible :
            # la variable d'environnement garde la priorite et le message
            # « enregistree » laisserait croire au contraire.
            result["message"] += (
                " Attention : le fichier .env contient deja une cle pour ce service,"
                " et c'est elle qui continue d'etre utilisee. Pour que la cle saisie"
                " ici serve, videz la ligne %s du fichier .env." % env_name
            )
    return {
        "valide": result["valide"],
        "message": result["message"],
        "enregistree": result["valide"],
        "active": provider_allowed(name),
        "autorise": enabled(name),
    }


@app.post("/cles/oublier")
async def cles_oublier(request: Request):
    exiger_page_du_studio(request)
    exiger_json(request)
    body = await request.json()
    name = str(body.get("fournisseur", "")).strip().lower()
    if name not in PROVIDERS:
        raise HTTPException(status_code=400, detail="Fournisseur inconnu")
    store_key(PROVIDERS[name]["key_env"], "")
    return {"oubliee": True, "encore_dans_env": key_source(name) == "env"}


CLES_HTML = """
<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Free AI Studio — vos cles</title>
<style>
:root{font-family:system-ui,sans-serif}
body{max-width:820px;margin:32px auto;padding:0 18px;line-height:1.5}
h1{margin-bottom:4px}
.sous{opacity:.75;margin-top:0}
.banniere{padding:16px 18px;border-radius:14px;margin:18px 0;border:1px solid #bbb}
.pret{background:#e8f6ec;border-color:#7fb98f}
.pasret{background:#fdf3e3;border-color:#d9ad63}
.carte{border:1px solid #bbb;border-radius:16px;padding:18px;margin-bottom:16px}
.entete{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.entete h2{margin:0;font-size:1.15rem}
.pastille{font-size:.8rem;border-radius:999px;padding:3px 10px;border:1px solid #999}
.verte{background:#e8f6ec;border-color:#7fb98f}
.grise{background:#f1f1f1}
.role{margin:8px 0 14px}
.etape{margin:10px 0}
.num{display:inline-block;width:22px;height:22px;line-height:22px;text-align:center;
 border-radius:999px;background:#333;color:#fff;font-size:.78rem;margin-right:7px}
a.bouton,button{font:inherit;padding:9px 14px;border-radius:10px;border:1px solid #666;
 background:#fff;cursor:pointer;text-decoration:none;color:inherit;display:inline-block}
button.primaire{background:#222;color:#fff;border-color:#222}
button[disabled]{opacity:.5;cursor:default}
input[type=password]{font:inherit;padding:9px 11px;border-radius:10px;border:1px solid #999;
 width:min(420px,100%);box-sizing:border-box}
.repere{font-size:.86rem;opacity:.75;margin:6px 0 0 29px}
.resultat{margin-top:10px;font-size:.92rem}
.ok{color:#1d6b32}.ko{color:#9b2116}
.pied{margin-top:26px;padding-top:16px;border-top:1px solid #ddd;font-size:.9rem;opacity:.8}
</style></head><body>
<h1>Vos cles</h1>
<p class="sous">Une cle est un mot de passe que le service vous donne pour que ce studio puisse
lui parler en votre nom. Elle reste sur cet ordinateur.</p>

<div id="banniere" class="banniere pasret">Verification en cours...</div>
<div id="cartes"></div>

<div class="pied">
Vous n'avez rien a payer : ces trois services ont une offre gratuite.
La cle collee ici est verifiee par un vrai appel avant d'etre gardee, et elle
prend effet tout de suite — rien d'autre a relancer.
</div>

<script>
function element(html){const d=document.createElement("div");d.innerHTML=html.trim();return d.firstChild;}

function pastille(f){
  if(f.active) return '<span class="pastille verte">marche</span>';
  if(f.renseignee && !f.autorise) return '<span class="pastille grise">cle enregistree, service desactive dans la configuration</span>';
  if(f.renseignee) return '<span class="pastille grise">cle enregistree</span>';
  return '<span class="pastille grise">pas encore de cle</span>';
}

function carte(f){
  const indice = f.renseignee ? ' <span class="repere">Cle actuelle : '+f.indice+' (venue de '+(f.source==="env"?"votre fichier .env":"cette page")+')</span>' : '';
  const c = element(
    '<div class="carte">'+
      '<div class="entete"><h2>'+f.titre+'</h2>'+pastille(f)+'</div>'+
      '<p class="role">'+f.role+'</p>'+
      '<div class="etape"><span class="num">1</span>'+
        '<a class="bouton" href="'+f.url+'" target="_blank" rel="noopener">Ouvrir la page officielle</a>'+
        '<div class="repere">'+f.repere+'</div>'+
      '</div>'+
      '<div class="etape"><span class="num">2</span>'+
        '<input type="password" placeholder="Collez la cle ici" autocomplete="off">'+
      '</div>'+
      '<div class="etape"><span class="num">3</span>'+
        '<button class="primaire verifier">Verifier et enregistrer</button>'+
        (f.source==="interface" ? '<button class="oublier" style="margin-left:10px">Oublier</button>' : '')+
        indice+
      '</div>'+
      '<div class="resultat"></div>'+
    '</div>');
  const champ = c.querySelector("input");
  const bouton = c.querySelector(".verifier");
  const sortie = c.querySelector(".resultat");
  const oublier = c.querySelector(".oublier");
  if(oublier){
    oublier.addEventListener("click", async () => {
      oublier.disabled = true;
      try{
        await fetch("/cles/oublier", {method:"POST", headers:{"Content-Type":"application/json"},
          body: JSON.stringify({fournisseur: f.nom})});
        charger();
      }finally{ oublier.disabled = false; }
    });
  }
  bouton.addEventListener("click", async () => {
    const cle = champ.value.trim();
    if(!cle){ sortie.className="resultat ko"; sortie.textContent="Collez d'abord une cle."; return; }
    bouton.disabled = true; sortie.className="resultat"; sortie.textContent="Verification aupres du fournisseur...";
    try{
      const r = await fetch("/cles/tester", {method:"POST", headers:{"Content-Type":"application/json"},
        body: JSON.stringify({fournisseur: f.nom, cle: cle})});
      const d = await r.json();
      sortie.className = "resultat " + (d.valide ? "ok" : "ko");
      sortie.textContent = d.message;
      if(d.valide){ champ.value=""; setTimeout(charger, 600); }
    }catch(e){
      sortie.className="resultat ko"; sortie.textContent="Le studio local n'a pas repondu : "+e;
    }finally{ bouton.disabled = false; }
  });
  champ.addEventListener("keydown", e => { if(e.key==="Enter") bouton.click(); });
  return c;
}

async function charger(){
  const r = await fetch("/cles/etat");
  const d = await r.json();
  const b = document.getElementById("banniere");
  if(d.chat_pret){
    b.className = "banniere pret";
    b.innerHTML = 'Le chat fonctionne. <a href="/chat">Ouvrir le chat</a>';
  }else{
    b.className = "banniere pasret";
    b.textContent = "Le chat ne peut pas encore repondre : aucune cle valide. Remplissez au moins la premiere carte ci-dessous.";
  }
  const zone = document.getElementById("cartes");
  zone.innerHTML = "";
  d.fournisseurs.forEach(f => zone.appendChild(carte(f)));
}
charger();
</script>
</body></html>
"""


@app.get("/cles", response_class=HTMLResponse)
async def cles_page():
    return HTMLResponse(CLES_HTML)


# --- Diagnostic ---------------------------------------------------------------
# Sur un ordinateur sans terminal, une panne se raconte de memoire : << il n'y a
# pas de modele dans le chat >>. On ne peut rien en tirer, et on repart pour un
# tour de suppositions. Cette page fait les mesures a la place de la personne,
# les ecrit en phrases, et les met dans le presse-papier d'un clic.
#
# Aucune cle n'y figure. D'une cle on ne montre que sa longueur et une empreinte
# tronquee : cela suffit a dire si les deux cotes portent la MEME sans jamais
# reveler laquelle.

def empreinte(valeur: str) -> str:
    if not valeur:
        return "absente"
    return "%d signes, empreinte %s" % (
        len(valeur), hashlib.sha256(valeur.encode()).hexdigest()[:12])


async def etat_liaison() -> Dict[str, Any]:
    """La chaine chat -> routeur, maillon par maillon."""
    sortie: Dict[str, Any] = {
        "cle_du_routeur": empreinte(INTERNAL_KEY),
        "chat_joignable": False,
        "session_admin": False,
        "api_activee": None,
        "url_configuree": None,
        "cle_du_chat": None,
        "memes_cles": None,
        "modeles": None,
        "detail": None,
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=5.0)) as client:
        try:
            r = await client.get(f"{WEBUI_URL}/health")
            sortie["chat_joignable"] = r.status_code == 200
        except httpx.HTTPError as exc:
            sortie["detail"] = "Le chat ne repond pas : %s" % exc
            return sortie
        if not sortie["chat_joignable"]:
            sortie["detail"] = "Le chat repond, mais pas normalement."
            return sortie

        jeton = await webui_jeton(client)
        if not jeton:
            sortie["detail"] = ("Le chat demande un compte (WEBUI_AUTH=true) : le Studio ne "
                                "peut pas verifier la liaison a votre place.")
            return sortie
        sortie["session_admin"] = True
        entetes = {"Authorization": f"Bearer {jeton}"}

        interne = os.getenv("FREE_TIER_MANAGER_INTERNAL_URL",
                            "http://free-tier-manager:8000/v1")
        try:
            r = await client.get(f"{WEBUI_URL}/openai/config", headers=entetes)
            cfg = r.json()
            urls = list(cfg.get("OPENAI_API_BASE_URLS") or [])
            cles = list(cfg.get("OPENAI_API_KEYS") or [])
            sortie["api_activee"] = bool(cfg.get("ENABLE_OPENAI_API"))
            sortie["url_configuree"] = ", ".join(urls) if urls else None
            gardee = ""
            if interne in urls:
                rang = urls.index(interne)
                if rang < len(cles):
                    gardee = cles[rang]
            sortie["cle_du_chat"] = empreinte(gardee)
            sortie["memes_cles"] = bool(gardee) and gardee == INTERNAL_KEY
        except (httpx.HTTPError, ValueError) as exc:
            sortie["detail"] = "Reglages du chat illisibles : %s" % exc
            return sortie

        try:
            r = await client.get(f"{WEBUI_URL}/api/models", headers=entetes)
            sortie["modeles"] = [m.get("id") for m in (r.json().get("data") or [])]
        except (httpx.HTTPError, ValueError) as exc:
            sortie["detail"] = "Liste des modeles illisible : %s" % exc
    return sortie


@app.get("/diagnostic/etat")
async def diagnostic_etat():
    return {
        "version": version_locale(),
        # `ordre_affiche()` et non `PROVIDERS` (20/09/2026), pour deux raisons.
        # D'abord l'ordre : le dictionnaire les rend dans l'ordre où ils sont
        # écrits dans le code, la page les montre dans l'ordre d'essai, et la
        # ligne du diagnostic ne coïncidait donc avec rien. Ensuite, et c'est
        # plus qu'un détail d'affichage : `PROVIDERS` contient AUSSI les
        # services absents de `FREE_PROVIDER_ORDER`. Une clé Groq laissée là
        # après avoir retiré Groq de l'ordre faisait annoncer « un service
        # gratuit est branché » pour un service que le chat n'appelle jamais.
        # gemini_max porte la cle de gemini : la compter serait compter une cle deux fois.
        "fournisseurs_branches": [n for n in ordre_affiche()
                                  if n != "gemini_max" and configured(n)],
        "quotas": etat_quotas(),
        "liaison": await etat_liaison(), "fumee": lire_fumee(),  # fumee : voir la fin du fichier
    }


@app.post("/diagnostic/reparer")
async def diagnostic_reparer(request: Request):
    exiger_page_du_studio(request)
    exiger_json(request)
    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0)) as client:
        jeton = await webui_jeton(client)
        if not jeton:
            raise HTTPException(
                409, "Le chat demande un compte : reparation impossible depuis cette page.")
        entetes = {"Authorization": f"Bearer {jeton}"}
        await reparer_connexion_webui(client, entetes)
        await reparer_images_webui(client, entetes)
    return {"fait": True, "liaison": await etat_liaison()}


DIAGNOSTIC_HTML = """
<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Diagnostic - Free AI Studio</title>
<style>
:root{font-family:system-ui,sans-serif} body{max-width:820px;margin:32px auto;padding:0 18px;line-height:1.5}
.bloc{border:1px solid #bbb;border-radius:16px;padding:18px;margin-bottom:16px}
.ligne{display:flex;gap:10px;align-items:flex-start;padding:7px 0;border-bottom:1px solid #eee}
.ligne:last-child{border-bottom:0}
.quoi{flex:1}.det{opacity:.7;font-size:.92em}
button{font:inherit;padding:10px 16px;border-radius:10px;border:1px solid #222;background:#222;color:#fff;cursor:pointer}
button.pale{background:#fff;color:#222}
textarea{width:100%;height:190px;font-family:ui-monospace,Consolas,monospace;font-size:.86em;
 border:1px solid #bbb;border-radius:10px;padding:10px}
.verdict{padding:12px 14px;border-radius:12px;border:1px solid #bbb;margin:10px 0}
.bon{background:#e8f6ec;border-color:#7fb98f}.mauvais{background:#fdecec;border-color:#d98d8d}
</style></head><body>
<h1>Diagnostic</h1>
<p>Cette page mesure la chaine qui va du chat jusqu'aux services gratuits, et dit
ou elle casse. Aucune cle n'est affichee : d'une cle on ne montre que sa longueur
et une empreinte, de quoi verifier que deux endroits portent la meme.</p>

<div class="bloc">
  <div id="verdict" class="verdict">Mesure en cours...</div>
  <div id="lignes"></div>
</div>

<div class="bloc">
  <button id="reparer">Reparer la liaison</button>
  <button id="relancer" class="pale">Refaire la mesure</button>
  <span id="mot" class="det"></span>
</div>

<div class="bloc">
  <h2>A montrer si vous demandez de l'aide</h2>
  <button id="copier" class="pale">Copier ce diagnostic</button>
  <p class="det">Ce texte ne contient aucune cle.</p>
  <textarea id="texte" readonly></textarea>
</div>
<p><a href="/studio">&larr; Retour au Studio</a></p>

<script>
function ligne(ok, quoi, detail) {
  var d = document.createElement("div");
  d.className = "ligne";
  var marque = ok === null ? "\\u2753" : (ok ? "\\u2705" : "\\u274C");
  d.innerHTML = "<div>" + marque + "</div><div class='quoi'>" + quoi
              + "<div class='det'>" + (detail || "") + "</div></div>";
  return d;
}

function rendre(d) {
  var L = d.liaison, zone = document.getElementById("lignes");
  zone.innerHTML = "";
  var modeles = L.modeles || [];
  zone.appendChild(ligne(true, "Routeur en marche",
    "version " + (d.version || "inconnue") + ", mot de passe interne : " + L.cle_du_routeur));
  zone.appendChild(ligne(L.chat_joignable, "Le chat repond",
    L.chat_joignable ? "" : "le conteneur du chat ne repond pas"));
  zone.appendChild(ligne(L.session_admin, "Le Studio peut regler le chat",
    L.session_admin ? "" : (L.detail || "")));
  zone.appendChild(ligne(L.api_activee, "Connexion au routeur activee dans le chat",
    L.url_configuree || "aucune adresse enregistree"));
  zone.appendChild(ligne(L.memes_cles, "Les deux cotes portent le meme mot de passe",
    "cote chat : " + (L.cle_du_chat || "inconnue")));
  zone.appendChild(ligne(modeles.length > 0, "Un modele est proposable dans le chat",
    modeles.length ? modeles.join(", ") : "la liste est vide"));
  // Les noms de code (« gemini_max ») ne veulent rien dire pour qui lit cette
  // page ; le reste du Studio dit « Gemini Max (Google) ». Le titre vient de la
  // meme source que partout ailleurs, et le nom de code sert de repli.
  var titres = {};
  ((d.quotas && d.quotas.fournisseurs) || []).forEach(function (f) { titres[f.nom] = f.titre; });
  var branches = d.fournisseurs_branches.map(function (n) { return titres[n] || n; });
  zone.appendChild(ligne(branches.length > 0, "Au moins un service gratuit est branche",
    branches.length ? branches.join(", ") : "aucune cle enregistree"));

  // Quotas : quel service repond, lequel est en pause, jusqu'a quand.
  var actifs = ((d.quotas && d.quotas.fournisseurs) || []).filter(function (f) { return f.eligible; });
  actifs.forEach(function (f) {
    var officielle = "limite officielle : " + ((f.limite_publiee || {}).texte || "inconnue");
    var quoi = f.titre + " (" + f.modele + ") disponible";
    var det = officielle;
    if (f.en_pause) {
      quoi = f.titre + " (" + f.modele + ") : "
           + (f.quota_du_jour_atteint ? "limite gratuite du jour atteinte"
              : f.indisponible ? "ne repond pas pour l'instant" : "sature pour l'instant");
      det = (f.limite_annoncee ? "limite annoncee dans le refus : " + f.limite_annoncee + " demandes ; " : "")
          + (f.reprise_connue ? "reprise vers " : "nouvel essai vers ")
          + new Date(f.reprise_a * 1000).toLocaleTimeString("fr-FR") + " ; " + officielle;
    } else if (f.reste_estime !== null && f.reste_estime !== undefined) {
      det = "environ " + f.reste_estime + " demande(s) restante(s) aujourd'hui (estimation) ; " + officielle;
    }
    zone.appendChild(ligne(!f.en_pause, quoi, det));
  });
  // Une ligne par CHOIX du chat (16/09/2026). Avant, la page ne parlait que des
  // services : avec la seule cle Gemini, Auto a bout et Max libre, elle disait
  // encore << tout est en place >> alors que le choix affiche ne repondait plus.
  var choix = ((d.quotas && d.quotas.choix) || []).filter(function (c) { return !c.sans_service; });
  choix.forEach(function (c) {
    var quoi = c.pret
      ? c.titre + " repond (" + (c.titre_du_service || c.sert) + ")"
      : c.titre + " n'a plus de service libre";
    var det = c.pret
      ? (c.secours ? "par un service de secours : le premier de sa liste a atteint sa limite"
                   : "son service habituel repond")
      : (c.reprise_a ? "reprise prevue vers "
                       + new Date(c.reprise_a * 1000).toLocaleTimeString("fr-FR")
                     : "aucune heure de reprise annoncee");
    zone.appendChild(ligne(c.pret, quoi, det));
  });
  var prets = choix.filter(function (c) { return c.pret; });
  var bloques = choix.filter(function (c) { return !c.pret; });
  var tousEnPause = choix.length
    ? prets.length === 0
    : actifs.length > 0 && actifs.every(function (f) { return f.en_pause; });

  var v = document.getElementById("verdict");
  if (modeles.length && d.fournisseurs_branches.length && tousEnPause) {
    v.className = "verdict mauvais";
    v.textContent = "Tous les services gratuits branches ont atteint leur limite. Le chat reprendra "
                  + "de lui-meme, aux heures indiquees ci-dessous. Rien n'est paye.";
  } else if (modeles.length && d.fournisseurs_branches.length && bloques.length) {
    v.className = "verdict mauvais";
    v.textContent = bloques.map(function (c) { return c.titre; }).join(" et ")
                  + " n'a plus de service libre. En haut du chat, choisissez "
                  + prets.map(function (c) { return c.titre; }).join(" ou ")
                  + " : ce choix-la repond. Rien n'est paye.";
  } else if (modeles.length && d.fournisseurs_branches.length) {
    v.className = "verdict bon";
    v.textContent = "Tout est en place. Le chat doit proposer un modele."
      + (d.quotas && d.quotas.secours_en_cours
         ? " Il repond en ce moment par un service de secours : le premier a atteint sa limite." : "");
  } else if (!modeles.length && L.session_admin && L.memes_cles === false) {
    v.className = "verdict mauvais";
    v.textContent = "Le chat garde un ancien mot de passe interne. Cliquez Reparer la liaison.";
  } else if (!modeles.length) {
    v.className = "verdict mauvais";
    v.textContent = "Le chat ne propose aucun modele. Le detail ci-dessous dit a quel maillon ca casse.";
  } else {
    v.className = "verdict mauvais";
    v.textContent = "Le chat a un modele, mais aucun service gratuit n'est branche : allez a la page Cles.";
  }
  document.getElementById("texte").value = JSON.stringify(d, null, 2);
}

function mesurer() {
  document.getElementById("mot").textContent = "";
  fetch("/diagnostic/etat").then(function (r) { return r.json(); }).then(rendre)
    .catch(function (e) {
      document.getElementById("verdict").className = "verdict mauvais";
      document.getElementById("verdict").textContent = "Le routeur ne repond pas : " + e;
    });
}

document.getElementById("relancer").onclick = mesurer;
document.getElementById("reparer").onclick = function () {
  document.getElementById("mot").textContent = "Reparation en cours...";
  fetch("/diagnostic/reparer", { method: "POST", headers: {"Content-Type": "application/json"} })
    .then(function (r) { return r.json(); })
    .then(function (d) {
      document.getElementById("mot").textContent = "Repare. Rechargez l'onglet du chat.";
      if (d.liaison) { rendre({ version: null, fournisseurs_branches: [], liaison: d.liaison }); }
      mesurer();
    })
    .catch(function (e) { document.getElementById("mot").textContent = "Echec : " + e; });
};
document.getElementById("copier").onclick = function () {
  var t = document.getElementById("texte");
  t.select();
  try { navigator.clipboard.writeText(t.value); } catch (e) { document.execCommand("copy"); }
  document.getElementById("copier").textContent = "Copie";
};
mesurer();
</script>
</body></html>
"""


@app.get("/diagnostic", response_class=HTMLResponse)
async def diagnostic_page():
    return HTMLResponse(DIAGNOSTIC_HTML)


# --- Mise a jour --------------------------------------------------------------
# Un conteneur ne peut pas se reconstruire lui-meme, et donner a une page web les
# pleins pouvoirs sur Docker serait une mauvaise affaire pour l'utilisateur. Le
# bouton depose donc une DEMANDE dans le repertoire partage ; un veilleur qui
# tourne sous le compte de l'utilisateur la ramasse et fait le travail avec ses
# propres identifiants git. demarrer.cmd le lance, et il repart ensuite seul a
# chaque ouverture de session (scripts/maj-veilleuse.ps1). Sans veilleur, la page
# renvoie vers le double-clic sur demarrer.cmd : le bouton dit toujours quoi faire.

DEPOT_GIT = Path(os.getenv("DEPOT_GIT_DIR", "/depot/.git"))
MAJ_DEMANDE = CONFIG_DIR / "maj-demandee.json"
MAJ_ETAT = CONFIG_DIR / "maj-etat.json"
MAJ_VEILLEUSE = CONFIG_DIR / "maj-veilleuse.json"
VEILLEUSE_FRAICHE_S = 30
# Tolerance quand le fichier porte une date a venir : voir veilleuse_vivante.
VEILLEUSE_AVANCE_S = 120


def branche_locale() -> Optional[str]:
    """La branche sur laquelle ce dossier est pose, ou None s'il n'y en a pas.

    POURQUOI ELLE EXISTE, mesure le 20/09/2026 en ouvrant la page. Le Studio
    comparait sa version aux dix derniers commits de `main`, en dur. Sur la
    branche `audit-20260911`, qui est EN AVANCE sur `main`, le commit installe
    n'est evidemment pas dans cette liste, et la page annoncait << Une version
    plus recente existe >> a un debutant dont le dossier etait le plus a jour
    des deux. Le bouton l'aurait ramene en arriere.

    Lue dans `.git/HEAD` comme le reste : aucun binaire git n'est requis. Un
    dossier en tete detachee n'a pas de branche et rend None -- c'est un etat,
    pas une panne.
    """
    try:
        tete = (DEPOT_GIT / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not tete.startswith("ref:"):
        return None
    ref = tete.split(":", 1)[1].strip()
    prefixe = "refs/heads/"
    return ref[len(prefixe):] or None if ref.startswith(prefixe) else None


def version_locale() -> Optional[str]:
    """Le commit installe, lu directement dans .git : aucun binaire git requis."""
    try:
        tete = (DEPOT_GIT / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not tete.startswith("ref:"):
        return tete or None
    ref = tete.split(":", 1)[1].strip()
    try:
        return (DEPOT_GIT / ref).read_text(encoding="utf-8").strip() or None
    except OSError:
        pass
    # Un depot fraichement clone range ses references dans un seul fichier.
    try:
        for ligne in (DEPOT_GIT / "packed-refs").read_text(encoding="utf-8").splitlines():
            if ligne.startswith("#") or " " not in ligne:
                continue
            sha, nom = ligne.split(" ", 1)
            if nom.strip() == ref:
                return sha.strip()
    except OSError:
        pass
    return None


def depot_github() -> Optional[str]:
    """« proprietaire/depot » deduit de l'adresse d'origine, ou None."""
    try:
        config = (DEPOT_GIT / "config").read_text(encoding="utf-8")
    except OSError:
        return None
    for motif in (r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?\s*$",):
        for ligne in config.splitlines():
            ligne = ligne.strip()
            if not ligne.startswith("url"):
                continue
            trouve = re.search(motif, ligne)
            if trouve:
                return trouve.group(1)
    return None


def lire_json_windows(chemin: Path) -> Optional[dict]:
    """Lit un fichier JSON ecrit par PowerShell.

    PowerShell 5.1 met une marque d'octets en tete de ses fichiers « utf8 » :
    trois octets invisibles que json.loads refuse. Les lire en utf-8-sig les
    enleve. Mesure du 09/09 : sans cela, le veilleur tournait et la page le
    croyait absent.
    """
    try:
        return json.loads(chemin.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def veilleuse_vivante() -> bool:
    """Le veilleur a-t-il donne signe de vie recemment ?

    On regarde la DATE DU FICHIER, pas l'heure ecrite dedans : le veilleur note
    son heure locale, ce conteneur vit en heure universelle, et comparer les deux
    donnerait deux heures d'ecart -- assez pour croire vivant un veilleur mort,
    ou l'inverse. La date du fichier, elle, est la meme des deux cotes.
    """
    try:
        age = time.time() - MAJ_VEILLEUSE.stat().st_mtime
    except OSError:
        return False
    # Une date A VENIR reste un signe de vie (16/09/2026). Le veilleur ecrit
    # depuis Windows et ce conteneur lit l'heure de Docker : les deux horloges
    # s'ecartent, surtout apres une mise en veille de l'ordinateur. Refuser tout
    # age negatif faisait repondre << le veilleur ne tourne pas >> a une seconde
    # d'ecart, et le bouton << Mettre a jour >> renvoyait le debutant vers
    # demarrer.cmd pour rien.
    return -VEILLEUSE_AVANCE_S < age < VEILLEUSE_FRAICHE_S


# La page se rafraichit toutes les cinq secondes pour suivre une mise a jour en
# cours. Sans garde-fou, cela ferait 720 appels par heure a GitHub, qui en
# autorise 60 sans jeton : au bout de cinq minutes, l'API refuserait tout et la
# page annoncerait « depot prive » sur un depot parfaitement public. La reponse
# de GitHub est donc gardee quelques minutes -- ce qui vient de .git, lui, est
# relu a chaque fois, parce que c'est ce qui bouge pendant une mise a jour.
_GITHUB_CACHE: Dict[str, Any] = {"cle": None, "quand": 0.0, "valeur": None}
GITHUB_CACHE_S = max(60, int(os.getenv("MAJ_CACHE_SECONDS", "600")))
_CHAMPS_CACHES = ("comparaison", "a_jour", "retard", "version_distante", "quota_repris_a",
                  # Ajoutes le 20/09/2026 avec la comparaison par branche. Un
                  # champ absent d'ici revient VIDE au coup suivant, servi par
                  # le cache : la page dirait alors << a jour >> sans branche ni
                  # avance, dix minutes durant.
                  "branche", "avance_de", "retard_de")


def _cle_cache(slug: str, locale: str) -> str:
    # La version installee entre dans la cle : sitot la mise a jour finie, la
    # reponse gardee ne vaut plus rien puisqu'elle comparait l'ANCIENNE version.
    return slug + "@" + locale


def _github_en_cache(slug: str, locale: str) -> Optional[Dict[str, Any]]:
    if _GITHUB_CACHE["cle"] != _cle_cache(slug, locale) or not _GITHUB_CACHE["valeur"]:
        return None
    if time.time() - _GITHUB_CACHE["quand"] > GITHUB_CACHE_S:
        return None
    valeur = dict(_GITHUB_CACHE["valeur"])
    valeur["age_secondes"] = round(time.time() - _GITHUB_CACHE["quand"])
    return valeur


def _dans_les_commits(sha: str, commits: Any) -> bool:
    try:
        return sha in [c.get("sha", "") for c in commits]
    except (AttributeError, TypeError):
        return False


async def _situer_par_comparaison(client, slug: str, locale: str,
                                  branche: str) -> Dict[str, Any]:
    """Ou est le dossier par rapport a sa branche, quand la liste ne suffit pas.

    GitHub repond a exactement cette question : `compare/base...head` rend un
    `status` qui decrit HEAD PAR RAPPORT A BASE. Avec base = le commit installe
    et head = la branche :

      ahead      la branche a des commits de plus  -> ce dossier est EN RETARD
      behind     la branche est derriere           -> ce dossier est EN AVANCE
      identical  meme commit                       -> a jour
      diverged   les deux ont avance chacun de leur cote

    Et 404 quand le commit installe n'existe pas chez GitHub : c'est le cas
    normal d'un commit local pas encore pousse. Ce n'est pas une panne, et ce
    n'est surtout pas << vous etes en retard >>.
    """
    sortie: Dict[str, Any] = {"comparaison": "inconnue", "a_jour": None, "retard": []}
    try:
        r = await client.get(
            f"https://api.github.com/repos/{slug}/compare/{locale}...{branche}",
            headers={"Accept": "application/vnd.github+json",
                     "User-Agent": "Free-AI-Studio/1.0"},
        )
    except httpx.HTTPError as exc:
        log.warning("comparaison de version impossible : %s", exc)
        sortie["comparaison"] = "reseau"
        return sortie
    if r.status_code == 404:
        sortie["comparaison"] = "commit_local_inconnu"
        return sortie
    if r.status_code != 200:
        sortie["comparaison"] = f"http_{r.status_code}"
        return sortie
    corps = r.json()
    etat = corps.get("status")
    sortie["comparaison"] = "faite"
    sortie["version_distante"] = (corps.get("commits") or [{}])[-1].get("sha")
    if etat == "identical":
        sortie["a_jour"] = True
    elif etat == "ahead":
        sortie["a_jour"] = False
        sortie["retard"] = [
            {"sha": c.get("sha", "")[:7],
             "titre": (c.get("commit", {}).get("message") or "").splitlines()[0][:120]}
            for c in reversed(corps.get("commits") or [])
        ][:10]
    elif etat == "behind":
        # Ce dossier porte des commits que la branche n'a pas : il est DEVANT.
        # Lui proposer une mise a jour, c'est lui proposer de les perdre.
        sortie["comparaison"] = "en_avance"
        sortie["avance_de"] = corps.get("behind_by")
    elif etat == "diverged":
        sortie["comparaison"] = "divergee"
        sortie["avance_de"] = corps.get("behind_by")
        sortie["retard_de"] = corps.get("ahead_by")
    return sortie


def _github_mettre_en_cache(slug: str, locale: str, sortie: Dict[str, Any]) -> None:
    _GITHUB_CACHE.update({
        "cle": _cle_cache(slug, locale),
        "quand": time.time(),
        "valeur": {c: sortie[c] for c in _CHAMPS_CACHES if c in sortie},
    })


@app.get("/maj/etat")
async def maj_etat():
    locale = version_locale()
    slug = depot_github()
    sortie: Dict[str, Any] = {
        "version_locale": locale,
        "version_locale_courte": locale[:7] if locale else None,
        "depot": slug,
        "veilleuse": veilleuse_vivante(),
        "comparaison": "impossible",
        "a_jour": None,
        "retard": [],
    }
    sortie["travaux"] = lire_json_windows(MAJ_ETAT)
    # Le bouton fait `git pull --ff-only` (scripts/mettre-a-jour.ps1) : il tire
    # la branche DU DOSSIER, quoi que dise `DEPOT_BRANCHE`. Si les deux
    # different, la page compare a l'une et le bouton recupere l'autre ; on le
    # dit plutot que de laisser croire (PLAN 20.3, 27/09/2026). Hors cache :
    # un reglage change doit se voir tout de suite.
    impose = os.getenv("DEPOT_BRANCHE", "").strip()
    tiree = branche_locale()
    if impose and tiree and impose != tiree:
        sortie["branche_divergente"] = {"annoncee": impose, "tiree": tiree}

    if locale and slug:
        frais = _github_en_cache(slug, locale)
        if frais is not None:
            sortie.update(frais)
            return sortie
        # Sans jeton, l'API GitHub ne repond que pour un depot public. Un depot
        # prive rend 404 : ce n'est pas une panne, et le dire evite de faire
        # croire a une erreur.
        # LA BRANCHE DE CE DOSSIER, pas `main` en dur. Defaut mesure le
        # 20/09/2026 en ouvrant la page : sur `audit-20260911`, en AVANCE sur
        # `main`, le Studio annoncait << une version plus recente existe >> et
        # le bouton aurait ramene l'utilisateur en arriere. `DEPOT_BRANCHE`
        # garde la main pour qui veut suivre une autre branche que la sienne.
        branche = os.getenv("DEPOT_BRANCHE", "").strip() or branche_locale() or "main"
        sortie["branche"] = branche
        try:
            async with httpx.AsyncClient(timeout=8) as client:
                r = await client.get(
                    f"https://api.github.com/repos/{slug}/commits",
                    params={"sha": branche, "per_page": "10"},
                    headers={"Accept": "application/vnd.github+json",
                             "User-Agent": "Free-AI-Studio/1.0"},
                )
                if r.status_code == 200 and not _dans_les_commits(locale, r.json()):
                    # Le commit installe n'est pas dans les dix derniers de la
                    # branche. Il y a DEUX raisons possibles, et elles appellent
                    # des gestes opposes : tres en retard (mettre a jour) ou en
                    # avance / modifie localement (surtout pas). L'ancien code
                    # disait << en retard >> dans les deux cas. GitHub sait
                    # trancher, et c'est un seul appel de plus, seulement ici.
                    sortie.update(await _situer_par_comparaison(client, slug, locale, branche))
                    _github_mettre_en_cache(slug, locale, sortie)
                    return sortie
            if r.status_code == 200:
                commits = r.json()
                distants = [c.get("sha", "") for c in commits]
                sortie["comparaison"] = "faite"
                sortie["version_distante"] = distants[0] if distants else None
                if locale in distants:
                    retard = distants[: distants.index(locale)]
                    sortie["a_jour"] = not retard
                    sortie["retard"] = [
                        {"sha": c.get("sha", "")[:7],
                         "titre": (c.get("commit", {}).get("message") or "").splitlines()[0][:120]}
                        for c in commits[: len(retard)]
                    ]
                else:
                    # Inatteignable en pratique : ce cas est traite plus haut,
                    # par comparaison. Garde en filet, et sans mentir : on ne
                    # sait pas, on le dit.
                    sortie["comparaison"] = "inconnue"
                    sortie["a_jour"] = None
            elif r.status_code in (403, 429) and r.headers.get("x-ratelimit-remaining") == "0":
                # Quota epuise n'est PAS « depot prive » : confondre les deux
                # ferait dire a la page que le depot est ferme alors qu'il est
                # ouvert, et le proprietaire chercherait du cote des droits.
                sortie["comparaison"] = "quota_github"
                sortie["quota_repris_a"] = r.headers.get("x-ratelimit-reset")
            elif r.status_code in (401, 403, 404):
                sortie["comparaison"] = "depot_prive"
            else:
                sortie["comparaison"] = f"http_{r.status_code}"
            _github_mettre_en_cache(slug, locale, sortie)
        except httpx.HTTPError as exc:
            log.warning("comparaison de version impossible : %s", exc)
            sortie["comparaison"] = "reseau"
    return sortie


@app.post("/maj/lancer")
async def maj_lancer(request: Request):
    exiger_page_du_studio(request)
    exiger_json(request)
    if not veilleuse_vivante():
        raise HTTPException(
            503,
            "Le veilleur de mise a jour ne tourne pas sur cet ordinateur. Ouvrez le "
            "dossier free-ai-studio et double-cliquez une fois « demarrer.cmd » : il "
            "le relance, et le veilleur repartira ensuite tout seul a chaque "
            "demarrage de Windows. Puis cliquez de nouveau sur « Mettre a jour ».",
        )
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    MAJ_DEMANDE.write_text(
        json.dumps({"demande_le": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False),
        encoding="utf-8",
    )
    return {"demande": True,
            "message": "Mise a jour demandee. La reconstruction prend quelques minutes ; "
                       "les services se coupent brievement."}


@app.get("/studio", response_class=HTMLResponse)
async def studio_home():
    html = """
<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Free AI Studio</title>
<style>
:root{font-family:system-ui,sans-serif} body{max-width:960px;margin:32px auto;padding:0 18px;line-height:1.45}
.hero{padding:24px;border:1px solid #bbb;border-radius:18px;margin-bottom:18px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:14px}
.card{display:block;border:1px solid #bbb;border-radius:16px;padding:18px;text-decoration:none;color:inherit}
.card:hover{transform:translateY(-1px)} .status{font-weight:700}.muted{opacity:.72}
.pill{display:inline-block;border:1px solid #999;border-radius:999px;padding:5px 10px;margin:3px}
.etat{padding:14px 16px;border-radius:12px;border:1px solid #bbb;margin:12px 0}
.etat.pret{background:#e8f6ec;border-color:#7fb98f}
.etat.pasret{background:#fdf3e3;border-color:#d9ad63}
.exp{font-size:.7rem;font-weight:600;border:1px solid #c9a227;background:#fff8e1;border-radius:999px;
 padding:2px 8px;vertical-align:middle;margin-left:4px}
ul.quotas{margin:6px 0 8px;padding-left:20px} ul.quotas li{margin:5px 0}
</style></head><body>
<div class="hero">
<h1>Free AI Studio</h1>
<p>Votre studio IA local. Une clé gratuite suffit : le chat, la lecture d’images, la fabrication d’images, la recherche Web et la voix marchent alors sans rien installer d’autre. La vidéo demande en plus un compte Modal : carte bancaire exigée, 30 $ de calcul offerts par mois, et facturation au-delà tant que vous n’avez pas réglé de limite de dépense chez Modal.</p>
<div class="etat" id="etat">Vérification de l’état…</div>
<p class="status">🟢 Gratuit par défaut</p>
<span class="pill">Pas de dépense automatique</span>
<span class="pill">Fallback strictement contrôlé</span>
<span class="pill">Boost volontaire et plafonné</span>
</div>
<div class="etat" id="quotas" hidden></div>
<div class="grid">
<a class="card" href="/cles"><h2>🔑 Vos clés</h2><p>Première étape : brancher un service gratuit, en trois clics et sans toucher à un fichier.</p></a>
<a class="card" href="/chat"><h2>💬 Chat</h2><p>Questions, rédaction, raisonnement, vision et conversation. Deux choix en haut du chat : <b>Free AI Auto</b> pour le courant, <b>Free AI Max</b> pour les questions difficiles (modèle plus fort, avec son propre quota).</p></a>
<a class="card" href="/chat"><h2>🎨 Image</h2><p>Dans le chat, ouvrez le rouage sous la zone de saisie, mettez <b>Image</b>, puis décrivez le dessin voulu. Utilise votre clé Google, comme le chat.</p></a>
<a class="card" href="/chat"><h2>🔎 Recherche Web</h2><p>Même rouage, interrupteur <b>Recherche Web</b> : la réponse cite ses sources. Aucun compte ni clé supplémentaire.</p></a>
<a class="card" href="/chat"><h2>🎤 Voix <span class="exp">expérimental</span></h2><p>🔊 sous chaque réponse pour l’écouter : une voix française et une voix anglaise tournent sur votre ordinateur, sans clé, et la langue est reconnue phrase par phrase. Le texte ne quitte pas le PC. 🎙️ dans la barre de saisie pour dicter, en français comme en anglais : choisissez plus bas où votre voix est transcrite.</p><p class="muted">Voix : Piper (GPL-3.0) ; « siwis » entraînée sur la base SIWIS de l’université d’Édimbourg (CC BY 4.0), « norman » sur des enregistrements LibriVox (domaine public).</p></a>
<a class="card" href="http://localhost:8020/video" target="_blank"><h2>🎬 Vidéo <span class="exp">expérimental</span></h2><p>Décrivez une scène, ou donnez l’image de départ, celle d’arrivée, et une image de référence pour garder le même personnage. Le calcul tourne sur une machine Modal louée à la minute (Modal exige une carte bancaire). La page affiche la dépense estimée par le Studio, pas votre facture Modal.</p></a>
<a class="card" href="http://localhost:8020/video-h3" target="_blank"><h2>🎞️ Vidéo H3 <span class="exp">expérimental</span></h2><p>MiniMax H3 fabrique l’image et le son ensemble, de 5 à 15 s (seuls les clips de 5 s ont été essayés) : texte seul, première image, première et dernière, ou images de référence pour garder un personnage. Sur une machine Modal louée (carte bancaire). Exige l’autorisation écrite de MiniMax : la page demande sa copie avant tout clip.</p></a>
<a class="card" href="http://localhost:8020/chanson" target="_blank"><h2>🎵 Chanson <span class="exp">expérimental</span></h2><p>Écrivez des paroles et un style : le modèle ouvert YuE2 compose la mélodie et la chante, jusqu’à 3 minutes. Sur Modal (loué, carte bancaire), Kaggle ou Colab (gratuits, plus lents). Licence non commerciale ; chante en anglais et en chinois.</p></a>
<a class="card" href="http://localhost:8020/composite" target="_blank"><h2>🔗 Enchaîner <span class="exp">expérimental</span></h2><p>Demandez en une phrase plusieurs étapes à la suite (« résume ce PDF, puis fais-en un dialogue à deux voix »). Avant de lancer, la page dit ce que fait chaque étape, où partent vos données et ce que ça coûte au pire. C’est ici, pas dans le chat, que se demandent les chaînes.</p></a>
<a class="card" href="http://localhost:8020/dialogue" target="_blank"><h2>🎙️ Dialogue <span class="exp">expérimental</span></h2><p>Un texte à deux voix, lu par le modèle ouvert FireRedTTS-2 : jusqu’à 35 répliques. Sur Modal (loué) ou Kaggle (gratuit, plus lent).</p></a>
<a class="card" href="/notebooklm"><h2>📚 Étudier <span class="exp">expérimental</span></h2><p>Documents, sources, citations, quiz, cartes mentales et résumés avec NotebookLM.</p></a>
<a class="card" href="/chat"><h2>💻 Code <span class="exp">expérimental</span></h2><p>Demander de l'aide pour coder ; les résultats Sandbox peuvent devenir des ressources de travail de l'agent.</p></a>
<a class="card" href="http://localhost:8020/" target="_blank"><h2>🧪 Sandbox <span class="exp">expérimental</span></h2><p>Local isolé, Kaggle automatisable et Colab direct. Les sorties sont conservées comme artefacts réutilisables.</p></a>
</div>
<p class="muted">Chat, Image et Recherche Web sont les fonctions stabilisées. Les cartes marquées « expérimental » peuvent changer ou casser d’une version à l’autre.</p>
<div class="hero" style="margin-top:18px">
<h2>🎙️ Dictée</h2>
<p>Où votre voix est-elle transcrite quand vous dictez dans le chat ? Parlez français ou anglais : la langue est reconnue toute seule.</p>
<label style="display:block;margin:8px 0;cursor:pointer"><input type="radio" name="dictee" value="groq">
<b>Groq si possible</b> : plus précis. Votre voix part chez Groq (palier gratuit, avec une clé Groq).
Sans clé, ou si Groq refuse, votre ordinateur prend le relais, sans message.</label>
<label style="display:block;margin:8px 0;cursor:pointer"><input type="radio" name="dictee" value="local">
<b>Sur cet ordinateur</b> : confidentiel, votre voix ne quitte jamais le PC. Un peu moins précis ; aucune carte graphique n’est nécessaire.</label>
<div class="etat" id="dictee">Lecture du choix…</div>
</div>
<script>
// --- Dictée : Groq si possible, ou sur cet ordinateur (15/09/2026) ---
const dicteeCase = document.getElementById("dictee");
function dicteeAfficher(d){
  document.querySelectorAll("input[name=dictee]").forEach(b => { b.checked = (b.value === d.mode); });
  if(d.mode === "local"){
    dicteeCase.className = "etat pret";
    dicteeCase.textContent = "Votre voix reste sur cet ordinateur (Whisper " + d.modele_local + ").";
  } else if(d.groq_branche){
    dicteeCase.className = "etat pret";
    dicteeCase.textContent = "Dictée par Groq (" + d.modele_groq + ") ; s’il refuse, par cet ordinateur (Whisper "
      + d.modele_local + ").";
  } else {
    dicteeCase.className = "etat";
    dicteeCase.innerHTML = 'Pas de clé Groq : la dictée se fait sur cet ordinateur (Whisper '
      + d.modele_local + '). <a href="/cles">Brancher Groq →</a>';
  }
}
function dicteeRafraichir(){
  return fetch("/dictee/etat").then(r => r.json()).then(dicteeAfficher).catch(() => {
    dicteeCase.className = "etat pasret";
    dicteeCase.textContent = "Choix non lisible : le routeur local ne répond pas.";
  });
}
document.querySelectorAll("input[name=dictee]").forEach(b => b.addEventListener("change", () => {
  dicteeCase.className = "etat";
  dicteeCase.textContent = "Enregistrement du choix…";
  fetch("/dictee/choix", {method:"POST", headers:{"Content-Type":"application/json"},
                          body: JSON.stringify({mode: b.value})})
    .then(r => { if(!r.ok){ throw new Error("HTTP " + r.status); } return r.json(); })
    .then(dicteeAfficher)
    .catch(e => {
      dicteeCase.className = "etat pasret";
      dicteeCase.textContent = "Choix non enregistré (" + e.message + ").";
    });
}));
dicteeRafraichir();
setInterval(dicteeRafraichir, 30000);
</script>

<div class="hero" style="margin-top:18px">
<h2>🔄 Mise à jour</h2>
<div class="etat" id="maj">Vérification de la version…</div>
<button id="majBouton" style="font:inherit;padding:10px 16px;border-radius:10px;border:1px solid #222;background:#222;color:#fff;cursor:pointer">Mettre à jour</button>
<span id="majMot" class="muted"></span>
<p class="muted" style="margin-top:10px">La mise à jour récupère la dernière version puis reconstruit les
services : ils se coupent une ou deux minutes. Rien n’est envoyé nulle part, et vos clés ne sont pas touchées.</p>
</div>

<div class="hero" style="margin-top:18px">
<h2>⚡ Besoin de plus de puissance ?</h2>
<p>Le Boost reste désactivé tant que vous ne le demandez pas. Free AI Studio peut expliquer le gain attendu avant toute dépense.</p>
<a href="/boost">Voir le Boost et mes limites →</a>
<p style="margin-top:14px">Quelque chose ne marche pas ? <a href="/diagnostic"><b>🩺 Diagnostic</b></a> —
la page mesure la chaîne et dit où elle casse, sans terminal.</p>
<p class="muted">Le nom d’un service n’apparaît ici que pour dire lequel répond, et jusqu’à quand.</p>
</div>
<script>
// --- État du chat, relu toutes les 10 s. Essai du 13/09/2026 : lu une seule
// fois, il restait faux après une clé collée sur l'autre page, et rien ne
// disait qu'Open WebUI n'était pas encore ouvert.
const etatDebut = Date.now();
function chatJoignable(){
  // no-cors : la réponse reste illisible, mais la promesse n'aboutit que si le
  // chat répond vraiment sur le port 3000.
  const arret = new AbortController();
  const minuterie = setTimeout(() => arret.abort(), 4000);
  return fetch("http://localhost:3000/health", {mode: "no-cors", cache: "no-store", signal: arret.signal})
    .then(() => true, () => false)
    .finally(() => clearTimeout(minuterie));
}
function etatRafraichir(){
  const e = document.getElementById("etat");
  return Promise.all([fetch("/cles/etat").then(r => r.json()), chatJoignable()]).then(([d, ouvert]) => {
    const lienCles = '<a href="/cles">Brancher un service gratuit →</a>';
    if (!ouvert) {
      e.className = "etat pasret";
      const long = Date.now() - etatDebut > 5 * 60 * 1000;
      e.innerHTML = (long
          ? "Le chat ne répond toujours pas. Relancez <b>demarrer.cmd</b> ; si cela ne suffit pas, "
            + "redémarrez Docker Desktop, puis relancez demarrer.cmd."
          : "Le chat démarre encore : au premier démarrage, comptez quelques minutes. Cette case se met à jour seule.")
        + (d.chat_pret ? "" : " En attendant : " + lienCles);
    } else if (d.chat_pret) {
      e.className = "etat pret";
      e.textContent = "Le chat fonctionne : au moins un service gratuit répond.";
    } else {
      e.className = "etat pasret";
      e.innerHTML = "Le chat est ouvert, mais ne peut pas encore répondre : aucune clé valide. " + lienCles;
    }
  }).catch(() => {
    e.className = "etat pasret";
    e.textContent = "État non vérifiable : le routeur local ne répond pas.";
  });
}
etatRafraichir();
setInterval(etatRafraichir, 10000);

// --- Quotas gratuits ---
function dureeLisible(s){
  s = Math.max(0, Math.round(s));
  if(s < 90) return s + " s";
  if(s < 5400) return Math.round(s / 60) + " min";
  return Math.round(s / 3600) + " h";
}
function heureLocale(t){
  return new Date(t * 1000).toLocaleTimeString("fr-FR", {hour:"2-digit", minute:"2-digit"});
}
function quotasAfficher(q){
  const z = document.getElementById("quotas");
  const actifs = q.fournisseurs.filter(f => f.eligible);
  if(!actifs.length){ z.hidden = true; return; }
  const lignes = actifs.map(f => {
    let t = "<b>" + f.titre + "</b> <span class='muted'>(" + f.modele + ")</span> : ";
    if(f.en_pause){
      t += f.quota_du_jour_atteint
        ? "limite gratuite du jour atteinte" + (f.limite_annoncee ? " (" + f.limite_annoncee + " demandes)" : "")
        : f.indisponible ? "ne répond pas pour l’instant" : "saturé pour l’instant";
      t += (f.reprise_connue ? ", reprise vers " : ", nouvel essai vers ") + heureLocale(f.reprise_a)
        + " (dans " + dureeLisible(f.reprise_a - q.maintenant) + ")";
    } else if(f.reste_estime !== null && f.reste_estime !== undefined){
      t += "disponible, environ " + f.reste_estime + " demande(s) restante(s) aujourd’hui (estimation)";
    } else {
      t += "disponible, " + f.servies_aujourdhui + " réponse(s) servie(s) aujourd’hui";
    }
    return "<li>" + t + ".<br><span class='muted'>Limite officielle : "
      + ((f.limite_publiee || {}).texte || "inconnue") + ".</span></li>";
  });
  // Le titre parle du CHOIX fait en haut du chat, pas seulement des services
  // (16/09/2026) : Auto à bout et Max libre, la page disait « tout va bien ».
  var choix = (q.choix || []).filter(function (c) { return !c.sans_service; });
  var prets = choix.filter(function (c) { return c.pret; });
  var bloques = choix.filter(function (c) { return !c.pret; });
  var titre;
  if (choix.length && !prets.length) {
    titre = "<b>Les deux choix du chat ont atteint leur limite</b> : le chat reprendra de lui-même,"
          + " aux heures indiquées ci-dessous. Rien n’est payé.";
  } else if (bloques.length) {
    titre = "<b>" + bloques.map(function (c) { return c.titre; }).join(" et ")
          + " n’a plus de service libre</b> : en haut du chat, choisissez "
          + prets.map(function (c) { return c.titre; }).join(" ou ") + ". Rien n’est payé.";
  } else if (q.secours_en_cours) {
    titre = "<b>Le chat répond en ce moment avec un service de secours</b> : le premier a atteint sa limite. Rien n’est payé pour autant.";
  } else {
    titre = "<b>Services gratuits</b>";
  }
  var ennui = q.secours_en_cours || bloques.length > 0;
  z.className = ennui ? "etat pasret" : "etat";
  z.innerHTML = titre
    + "<ul class='quotas'>" + lignes.join("") + "</ul>"
    + "<span class='muted'>Limites relevées le " + q.limites_relevees_le + ". Réponses comptées depuis minuit "
    + "(heure du Pacifique) ou depuis le dernier démarrage du Studio. Une limite ne s’affiche qu’une fois "
    + "annoncée par le service lui-même dans un refus.</span>";
  z.hidden = false;
}
function quotasRafraichir(){
  return fetch("/quotas/etat").then(r => r.json()).then(quotasAfficher).catch(() => {});
}
quotasRafraichir();
setInterval(quotasRafraichir, 30000);

// --- Mise à jour ---
const majCase = document.getElementById("maj");
const majBouton = document.getElementById("majBouton");
const majMot = document.getElementById("majMot");
let majEnCours = false;

function majAfficher(d){
  const version = d.version_locale_courte ? ("version installée " + d.version_locale_courte) : "version inconnue";
  if(d.travaux && !d.travaux.fini){
    majEnCours = true;
    majCase.className = "etat pasret";
    majCase.textContent = "⏳ " + d.travaux.message;
    majBouton.disabled = true;
    return;
  }
  if(d.travaux && d.travaux.fini && majEnCours){
    majEnCours = false;
    majCase.className = d.travaux.ok ? "etat pret" : "etat pasret";
    majCase.textContent = (d.travaux.ok ? "✔ " : "✖ ") + d.travaux.message;
    majBouton.disabled = false;
    return;
  }
  majBouton.disabled = false;
  if(d.a_jour === true){
    majCase.className = "etat pret";
    majCase.textContent = "À jour (" + version + ").";
  } else if(d.a_jour === false){
    majCase.className = "etat pasret";
    // Barre oblique DOUBLEE dans le source : la page est une chaine Python, qui
    // ferait d'un retour a la ligne echappe une seule fois un vrai saut de ligne,
    // au milieu d'une chaine JavaScript. Tout ce script cesserait de marcher.
    const liste = (d.retard || []).map(c => "• " + c.titre).join("\\n");
    majCase.textContent = "Une version plus récente existe (" + version + ")."
      + (liste ? "\\nCe qui vous manque :\\n" + liste : "");
    majCase.style.whiteSpace = "pre-line";
  } else if(d.comparaison === "quota_github"){
    majCase.className = "etat";
    const reprise = d.quota_repris_a
      ? new Date(Number(d.quota_repris_a) * 1000).toLocaleTimeString("fr-FR", {hour:"2-digit", minute:"2-digit"})
      : null;
    majCase.textContent = "GitHub ne répond plus pour l’instant : trop de questions posées "
      + "depuis cette connexion (" + version + ")."
      + (reprise ? " Réessayez après " + reprise + "." : "")
      + " Le bouton met quand même à jour.";
  } else if(d.comparaison === "depot_prive"){
    majCase.className = "etat";
    majCase.textContent = "Dépôt privé : je ne peux pas comparer avec GitHub sans identifiants ("
      + version + "). Le bouton met quand même à jour.";
  } else if(d.comparaison === "en_avance"){
    // Ce dossier est DEVANT sa branche : il n'y a rien à récupérer. Ce que le
    // bouton fait vraiment, lu dans scripts/mettre-a-jour.ps1 le 20/09/2026 :
    // `git pull --ff-only`, qui n'avance qu'en ligne droite et refuse sinon —
    // il ne peut donc PAS ramener ce dossier en arrière. La page dit les deux :
    // ni retard, ni danger.
    majCase.className = "etat pret";
    majCase.textContent = "À jour, et même en avance : ce dossier porte "
      + (d.avance_de ? d.avance_de + " commit(s)" : "des commits")
      + " que « " + (d.branche || "?") + " » n’a pas encore (" + version + "). "
      + "Le bouton n’a rien à récupérer ; il ne ferait que reconstruire les services.";
  } else if(d.comparaison === "divergee"){
    majCase.className = "etat";
    majCase.textContent = "Ce dossier et « " + (d.branche || "?") + " » ont avancé chacun de "
      + "leur côté (" + version + ") : " + (d.avance_de || 0) + " commit(s) ici que la branche "
      + "n’a pas, " + (d.retard_de || 0) + " là-bas que vous n’avez pas. À trancher à la main : "
      + "le bouton refusera, sans rien effacer.";
  } else if(d.comparaison === "commit_local_inconnu"){
    majCase.className = "etat";
    majCase.textContent = "Votre version (" + version + ") n’existe pas sur GitHub : "
      + "elle n’a pas encore été poussée, ou elle est modifiée sur place. Rien à comparer. "
      + "Le bouton ne peut pas effacer ce travail : il ne sait qu’avancer en ligne droite, "
      + "et s’il ne peut pas, il le dit.";
  } else {
    majCase.className = "etat";
    majCase.textContent = "Comparaison impossible pour l’instant (" + version + "). Le bouton met quand même à jour.";
  }
  if(d.branche_divergente){
    majCase.className = "etat pasret";
    majCase.textContent += " Attention : la comparaison suit « " + d.branche_divergente.annoncee
      + " », mais le bouton récupère « " + d.branche_divergente.tiree
      + " », la branche de ce dossier (réglage DEPOT_BRANCHE).";
  }
  majMot.textContent = d.veilleuse ? "" : " — le veilleur n’est pas lancé ; le bouton dira quoi faire.";
}

function majRafraichir(){
  return fetch("/maj/etat").then(r => r.json()).then(majAfficher).catch(() => {
    majCase.className = "etat pasret";
    majCase.textContent = "Version non vérifiable : le routeur local ne répond pas.";
  });
}

majBouton.addEventListener("click", () => {
  majBouton.disabled = true;
  majCase.className = "etat";
  majCase.textContent = "Demande envoyée…";
  fetch("/maj/lancer", {method:"POST", headers:{"Content-Type":"application/json"}}).then(async r => {
    const d = await r.json().catch(() => ({}));
    if(!r.ok){ throw new Error(d.detail || ("HTTP " + r.status)); }
    majEnCours = true;
    majCase.className = "etat pasret";
    majCase.textContent = "⏳ " + d.message;
  }).catch(e => {
    majBouton.disabled = false;
    majCase.className = "etat pasret";
    majCase.style.whiteSpace = "pre-line";
    majCase.textContent = e.message;
  });
});

majRafraichir();
setInterval(majRafraichir, 5000);
</script>
</body></html>
"""
    if os.getenv("VIDEO_H3_ACTIF", "false").strip().lower() != "true":
        # H3 est un outil du poste administrateur (PLAN 20.1) : sans le
        # réglage, sa carte n'est pas proposée (ses routes répondent 404).
        html = re.sub(r'<a class="card" href="http://localhost:8020/video-h3".*?</a>\n', "", html)
    return HTMLResponse(html)


@app.get("/notebooklm", response_class=HTMLResponse)
async def notebooklm_page():
    html = """
<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Free AI Studio — Étudier avec NotebookLM</title>
<style>
body{font-family:system-ui;max-width:780px;margin:40px auto;padding:0 18px;line-height:1.5}
.card{border:1px solid #bbb;border-radius:14px;padding:18px;margin:16px 0}
a.button{display:inline-block;padding:12px 18px;border:1px solid #777;border-radius:10px;text-decoration:none}
small{opacity:.75}
</style></head><body>
<h1>📚 Étudier avec NotebookLM</h1>
<p>NotebookLM complète Free AI Studio pour apprendre, analyser et explorer vos propres sources.</p>
<div class="card">
<h3>Particulièrement utile pour</h3>
<p>📄 PDF et documents · 🌐 pages Web · ▶️ vidéos YouTube · 🎧 audio · 🧠 questions avec citations · 🗺️ cartes mentales · 📝 quiz et flashcards · 🎙️ résumés audio · 📊 rapports et supports d'étude</p>
</div>
<div class="card">
<h3>Gratuit, avec limites</h3>
<p>NotebookLM possède une offre gratuite, mais certaines fonctions ont des quotas journaliers ou mensuels. Ces limites peuvent évoluer : consultez l'aide officielle Google pour les valeurs actuelles.</p>
</div>
<div class="card">
<h3>🎙️ Le Studio fabrique le résumé audio pour vous <small>(expérimental)</small></h3>
<p>Donnez vos documents : le Studio crée un carnet NotebookLM dans votre compte, demande un résumé audio en français et vous le rapporte. Il faut brancher NotebookLM une fois, avec votre session Google : cela ouvre votre compte Google entier au Studio, qui la garde chiffrée sur cet ordinateur. Vos documents partent alors chez Google.</p>
<p><a class="button" href="http://localhost:8020/notebooklm" target="_blank">Résumé audio automatique</a></p>
</div>
<p><a class="button" href="https://notebooklm.google.com/" target="_blank" rel="noopener noreferrer">Ouvrir NotebookLM vous-même ↗</a></p>
<p><small>NotebookLM reste un service Google externe. Free AI Studio n’y envoie vos documents que si vous passez par « Résumé audio automatique » ; il ne transmet jamais vos clés API.</small></p>
</body></html>
"""
    return HTMLResponse(html)


# Le chat DANS le Studio (demande du 25/09/2026 : « on quitte studio on est
# sur web ui, ce n'est pas normal »). Open WebUI n'est pas a nous : il est
# montre dans un cadre sous le bouton « 🏠 Studio », qui reste la. Le micro
# (dictee), le son (voix lue) et le presse-papiers sont permis au cadre.
CHAT_PAGE = """<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Free AI Studio — Chat</title>
<style>html,body{margin:0;height:100%;background:#171717}
iframe{display:block;width:100%;height:calc(100vh - 46px);border:0}</style>
</head><body>
<iframe id="chat" src="http://localhost:3000/" title="Chat du Studio"
 allow="microphone; autoplay; clipboard-read; clipboard-write; fullscreen"></iframe>
<script>(function(){var f=document.getElementById("chat");
if(location.hostname){f.src=location.protocol+"//"+location.hostname+":3000/"+location.hash.replace(/^#/,"");}})();</script>
</body></html>
"""


@app.get("/chat", response_class=HTMLResponse)
async def chat_page():
    return HTMLResponse(CHAT_PAGE)


@app.get("/boost", response_class=HTMLResponse)
async def boost_page():
    active = boost_active()
    remaining = max(0.0, BOOST_TOTAL_BUDGET_USD - boost_state["total_spent_usd"])
    html = f"""
<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Free AI Studio — Boost</title>
<style>
body{{font-family:system-ui;max-width:760px;margin:40px auto;padding:0 18px;line-height:1.45}}
.card{{border:1px solid #bbb;border-radius:14px;padding:18px;margin:16px 0}}
button{{padding:12px 18px;border-radius:10px;border:1px solid #888;cursor:pointer}}
.good{{font-weight:700}} small{{opacity:.75}}
</style></head><body>
<h1>⚡ Boost ponctuel</h1>
<p>Le Boost sert uniquement aux tâches où un modèle plus puissant peut apporter un gain réel.</p>
<div class="card">
<b>Mode actuel :</b> {"BOOST ACTIF" if active else "GRATUIT"}<br>
Réserve protégée : {BOOST_RESERVE_USD:.2f} $<br>
Budget Boost global restant : {remaining:.2f} $<br>
Plafond conseillé par session : {BOOST_DEFAULT_CAP_USD:.2f} $
</div>
<div class="card">
<h3>Quand le Boost peut aider</h3>
<p>🧠 raisonnement difficile · 💻 gros travail de code · 📄 contexte très long · 🔬 analyse complexe</p>
<p><b>Peu utile :</b> questions courantes, traduction simple, petit résumé, conversation normale.</p>
</div>
<p><small>L'activation réelle nécessite une Management Key OpenRouter afin de vérifier que la réserve protégée reste disponible.</small></p>
</body></html>"""
    return HTMLResponse(html)


@app.post("/boost/analyze")
async def boost_analyze(request: Request, authorization: Optional[str] = Header(default=None)):
    if not auth_ok(authorization):
        raise HTTPException(status_code=401, detail="Unauthorized")
    payload = await request.json()
    if boost_active():
        # Exact budget accounting is prioritized over streaming during a paid Boost.
        payload["stream"] = False
    result = analyze_boost_need(payload)
    result["boost_active"] = boost_active()
    result["protected_reserve_usd"] = BOOST_RESERVE_USD
    result["boost_budget_remaining_usd"] = round(max(0.0, BOOST_TOTAL_BUDGET_USD - boost_state["total_spent_usd"]), 4)
    return result


@app.post("/boost/activate")
async def boost_activate(request: Request, authorization: Optional[str] = Header(default=None)):
    if not auth_ok(authorization):
        raise HTTPException(status_code=401, detail="Unauthorized")
    body = await request.json()
    try:
        cap = float(body.get("max_cost_usd", BOOST_DEFAULT_CAP_USD))
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid max_cost_usd")
    check = await can_activate_boost(cap)
    if not check["ok"]:
        raise HTTPException(status_code=403, detail=check["reason"])
    now = time.time()
    boost_state.update({
        "enabled": True,
        "activated_at": now,
        "expires_at": now + BOOST_SESSION_MINUTES * 60,
        "session_cap_usd": cap,
        "session_spent_usd": 0.0,
    })
    return {
        "ok": True,
        "mode": "boost",
        "max_cost_usd": cap,
        "expires_in_minutes": BOOST_SESSION_MINUTES,
        "protected_reserve_usd": BOOST_RESERVE_USD,
    }


@app.post("/boost/disable")
async def boost_disable(authorization: Optional[str] = Header(default=None)):
    if not auth_ok(authorization):
        raise HTTPException(status_code=401, detail="Unauthorized")
    boost_state["enabled"] = False
    return {"ok": True, "mode": "free"}


@app.get("/boost/status")
async def boost_status(authorization: Optional[str] = Header(default=None)):
    if not auth_ok(authorization):
        raise HTTPException(status_code=401, detail="Unauthorized")
    return {
        "active": boost_active(),
        "model": BOOST_MODEL if boost_active() else AUTO_MODEL,
        "session_cap_usd": boost_state["session_cap_usd"],
        "session_spent_usd": round(boost_state["session_spent_usd"], 6),
        "total_spent_usd": round(boost_state["total_spent_usd"], 6),
        "global_budget_usd": BOOST_TOTAL_BUDGET_USD,
        "protected_reserve_usd": BOOST_RESERVE_USD,
        "expires_at": boost_state["expires_at"] if boost_active() else None,
    }


@app.get("/v1/models")
async def models(authorization: Optional[str] = Header(default=None)):
    if not auth_ok(authorization):
        raise HTTPException(status_code=401, detail="Unauthorized")
    data = [{"id": AUTO_MODEL, "object": "model", "created": 0,
             "owned_by": "free-ai-studio", "name": "Free AI Auto"}]
    # Max n'a de sens qu'avec une cle Gemini : sans elle, il repondrait
    # exactement comme Auto, sous un nom qui promet plus.
    if provider_allowed("gemini_max"):
        data.append({"id": MAX_MODEL, "object": "model", "created": 0,
                     "owned_by": "free-ai-studio", "name": "Free AI Max"})
    return {"object": "list", "data": data}


# --- Fabriquer une image -----------------------------------------------------
# Open WebUI sait demander une image a n'importe quel service << compatible
# OpenAI >>. En le pointant ici plutot que directement sur Google, la cle reste
# au seul endroit que le debutant connait : la page << Vos cles >>, relue a
# chaque appel. S'il remplace sa cle, l'image continue de marcher sans qu'il
# ait rien a recopier ailleurs -- et il n'existe pas de deuxieme exemplaire de
# la cle qui vieillit en silence dans la base d'Open WebUI.
GEMINI_IMAGE_MODEL = os.getenv("GEMINI_IMAGE_MODEL", "gemini-3.1-flash-lite-image")
IMAGE_MODEL = "free-ai-image"
# Une image par appel chez Google. Le plafond evite qu'un client bavard vide le
# quota du jour d'un seul coup.
IMAGE_MAX_N = 4


IMAGE_REFERENCE = re.compile(r"data:(image/(?:png|jpeg|webp));base64,([A-Za-z0-9+/=]+)\Z")
IMAGE_REFERENCE_MAX_B64 = 8 * 1024 * 1024 * 4 // 3 + 4
# Plusieurs personnes dans une meme image (image de depart d'un plan a deux
# personnages, 28/09) : les photos de chaque fiche ; 14 au plus, la limite de
# Gemini 3.1 Flash Lite Image (ai.google.dev, fiche du modèle, lue le 28/09).
IMAGE_REFERENCE_MAX = 14


def aspect_ratio(size: Any) -> Optional[str]:
    """Traduit un << 1024x1024 >> d'Open WebUI en proportion comprise par Google."""
    try:
        largeur, hauteur = (int(x) for x in str(size).lower().split("x"))
    except (ValueError, TypeError):
        return None
    if largeur == hauteur:
        return "1:1"
    return "16:9" if largeur > hauteur else "9:16"


@app.post("/v1/images/generations")
async def images_generations(request: Request, authorization: Optional[str] = Header(default=None)):
    if not auth_ok(authorization):
        raise HTTPException(status_code=401, detail="Unauthorized")

    payload = await request.json()
    prompt = str(payload.get("prompt") or "").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="Aucune description d'image n'a ete envoyee.")

    key = provider_key("gemini")
    if not key or not enabled("gemini"):
        raise HTTPException(
            status_code=503,
            detail="La fabrication d'images passe par la cle Google (Gemini). "
                   "Ajoutez-la sur la page « Vos cles », puis reessayez.",
        )

    combien = 1
    try:
        combien = max(1, min(int(payload.get("n") or 1), IMAGE_MAX_N))
    except (TypeError, ValueError):
        pass

    corps: Dict[str, Any] = {"contents": [{"parts": [{"text": prompt}]}]}
    # Une image de depart, facultative (fiches de casting de la video H3, PLAN
    # 18.9) : Google la recoit avant le texte et garde la meme personne sous un
    # autre angle. Champ propre au Studio ; Open WebUI ne l'envoie pas.
    # Une liste est acceptee aussi : les images passent dans leur ordre, avant le texte.
    references = payload.get("image_reference") or []
    if not isinstance(references, list):
        references = [references]
    if len(references) > IMAGE_REFERENCE_MAX:
        raise HTTPException(status_code=400, detail="Quatorze images de depart au plus.")
    for rang, reference in enumerate(references):
        m = IMAGE_REFERENCE.match(str(reference or ""))
        if not m or len(m.group(2)) > IMAGE_REFERENCE_MAX_B64:
            raise HTTPException(status_code=400,
                                detail="Image de depart illisible ou trop lourde (PNG, JPEG ou WebP, 8 Mo).")
        corps["contents"][0]["parts"].insert(rang, {"inlineData": {"mimeType": m.group(1), "data": m.group(2)}})
    ratio = aspect_ratio(payload.get("size"))
    if ratio:
        corps["generationConfig"] = {"imageConfig": {"aspectRatio": ratio}}

    url = ("https://generativelanguage.googleapis.com/v1beta/models/"
           f"{GEMINI_IMAGE_MODEL}:generateContent")
    headers = {
        "x-goog-api-key": key,
        "Content-Type": "application/json",
        "User-Agent": "Free-AI-Studio/1.0",
    }

    images: List[Dict[str, str]] = []
    async with httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=15.0)) as client:
        for _ in range(combien):
            r = await client.post(url, headers=headers, json=corps)
            if r.status_code >= 400:
                # Le corps de la reponse peut contenir le detail du refus (quota,
                # securite). Il part dans le journal, pas vers le navigateur.
                log.warning("Gemini image HTTP %s : %s", r.status_code, r.text[:300])
                raise HTTPException(
                    status_code=502,
                    detail=f"Google a refuse la demande d'image (HTTP {r.status_code}).",
                )
            data = r.json()
            for candidat in data.get("candidates", []):
                for part in candidat.get("content", {}).get("parts", []):
                    inline = part.get("inlineData") or part.get("inline_data") or {}
                    b64 = inline.get("data")
                    if not b64:
                        continue
                    mime = inline.get("mimeType") or inline.get("mime_type") or "image/png"
                    # b64_json : du base64 nu, comme le veut l'API OpenAI.
                    # url : la meme image en data-URI, qui porte en plus le vrai
                    # type MIME -- Google rend souvent du JPEG, et sans cette
                    # indication le client l'enregistrerait sous une etiquette PNG.
                    images.append({"b64_json": b64, "url": f"data:{mime};base64,{b64}"})

    if not images:
        raise HTTPException(
            status_code=502,
            detail="Google n'a renvoye aucune image : la description a probablement ete refusee.",
        )

    return JSONResponse({"created": int(time.time()), "data": images})


# --- Dicter --------------------------------------------------------------------
# Avec une cle Groq branchee, Open WebUI envoie chaque dictee ICI (reglage pose
# par aligner_dictee). Meme principe que l'image : la cle reste sur la page
# << Vos cles >>, relue a chaque appel. Sans cle Groq, cette route ne sert pas :
# la dictee tourne dans Open WebUI, sur le Whisper de l'ordinateur.


def erreur_dictee(statut: int, message: str) -> JSONResponse:
    """Le format d'erreur de l'API OpenAI : Open WebUI en affiche le message."""
    return JSONResponse(status_code=statut, content={"error": {"message": message}})


# Ce que l'ecoute des clips du Studio garde de chaque segment (29/09/2026) : un
# passage sans voix (pas, pluie) y devenait un mot invente (<< Bye. >>).
SEGMENT_CHAMPS = ("start", "end", "text", "no_speech_prob", "avg_logprob")


async def dicter_groq(audio: bytes, nom: Optional[str], type_mime: Optional[str],
                      langue: Optional[str],
                      segments: Optional[list] = None) -> "tuple[Optional[str], Optional[str]]":
    """Rend (texte, None) si Groq a transcrit, sinon (None, motif du refus).
    Une liste `segments` fournie se remplit des segments de Groq, avec leur
    confiance (avg_logprob) et leur probabilite de silence (no_speech_prob)."""
    champs = {"model": GROQ_DICTEE_MODELE,
              "response_format": "json" if segments is None else "verbose_json"}
    if langue:
        champs["language"] = langue
    url = PROVIDERS["groq"]["base_url"].rstrip("/") + "/audio/transcriptions"
    entetes = {"Authorization": f"Bearer {provider_key('groq')}",
               "User-Agent": "Free-AI-Studio/1.0"}
    envoi = {"file": (nom or "dictee.mp3", audio, type_mime or "application/octet-stream")}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0)) as client:
            r = await client.post(url, headers=entetes, data=champs, files=envoi)
    except httpx.HTTPError as exc:
        return None, "Groq injoignable : %s" % exc
    if r.status_code >= 400:
        return None, "Groq HTTP %s : %s" % (r.status_code, " ".join(r.text[:300].split()))
    try:
        corps = r.json()
        texte = str(corps.get("text") or "").strip()
        if segments is not None:
            segments.extend({k: s.get(k) for k in SEGMENT_CHAMPS} for s in corps.get("segments") or []
                            if isinstance(s, dict))
        return texte, None
    except (ValueError, AttributeError):
        return None, "reponse de Groq illisible"


@app.post("/v1/audio/transcriptions")
async def audio_transcriptions(request: Request, authorization: Optional[str] = Header(default=None)):
    if not auth_ok(authorization):
        raise HTTPException(status_code=401, detail="Unauthorized")
    try:
        formulaire = await request.form()
    except Exception as exc:  # un corps qui n'est pas un formulaire
        log.warning("Dictee illisible : %s", exc)
        return erreur_dictee(400, "La dictee n'a pas ete recue sous une forme lisible.")
    fichier = formulaire.get("file")
    if fichier is None or isinstance(fichier, str):
        return erreur_dictee(400, "Aucun enregistrement n'a ete envoye.")
    audio = await fichier.read()
    if not audio:
        return erreur_dictee(400, "L'enregistrement est vide.")
    # La langue envoyee par Open WebUI est ignoree : c'est son WHISPER_LANGUAGE
    # (fr), fait pour son propre Whisper, et il forcait le francais sur une
    # dictee en anglais, que Whisper traduisait. Le Studio decide : DICTEE_LANGUE.
    langue = DICTEE_LANGUE

    # Le moteur NOMME par l'appelant. Deux briques du registre arrivent ici a
    # la meme adresse -- `dictee_locale`, dont la fiche promet << la voix ne
    # quitte pas la machine >>, et `dictee_groq`, dont la fiche promet le
    # contraire -- et jusqu'au 22/09/2026 rien ne disait laquelle on voulait :
    # le reglage global tranchait seul, donc la voix partait chez Groq sous
    # l'etiquette de la brique locale. Defaut releve par une relecture adverse.
    #
    # Absent, ce champ ne change RIEN : /essai et Open WebUI n'en envoient pas.
    # Nomme, il est STRICT -- aucun repli sous une autre etiquette, dans un
    # sens comme dans l'autre, parce qu'un repli silencieux sert une brique
    # pour une autre et dement la fiche qui vient d'etre montree au client.
    moteur = str(formulaire.get("moteur") or "").strip().lower()
    if moteur and moteur not in DICTEE_MODES:
        return erreur_dictee(400, "Moteur de dictee inconnu : << %s >>." % moteur)
    exige_groq, exige_local = moteur == "groq", moteur == "local"
    if exige_groq and not provider_allowed("groq"):
        return erreur_dictee(409, "La dictee chez Groq a ete demandee nommement, et "
                                  "aucune cle Groq n'est branchee.")
    if exige_groq and len(audio) > DICTEE_MAX_OCTETS:
        return erreur_dictee(409, "Plus de 25 Mo : au-dela, la dictee gratuite de Groq "
                                  "refuse.")

    # Le journal dit qui a transcrit et pourquoi, jamais ce qui a ete dit.
    if exige_local or (not exige_groq and not dictee_groq_possible()):
        motif = ("demande : sur cet ordinateur" if exige_local else
                 "choix : sur cet ordinateur" if dictee_mode() == "local" else
                 "pas de cle Groq")
    elif not exige_groq and len(audio) > DICTEE_MAX_OCTETS:
        motif = "plus de 25 Mo, la limite gratuite de Groq"
    else:
        # << details=segments >> (l'ecoute des clips du Studio) : les segments
        # et leur confiance en plus du texte. Le repli local n'en rend pas.
        segments = [] if str(formulaire.get("details") or "").strip() == "segments" else None
        texte, motif = await dicter_groq(audio, fichier.filename, fichier.content_type, langue, segments)
        if texte is not None:
            log.info("Dictee : Groq (%s)", GROQ_DICTEE_MODELE)
            return JSONResponse({"text": texte} if segments is None else {"text": texte, "segments": segments})
        if exige_groq:
            return erreur_dictee(502, "La dictee chez Groq n'a pas abouti : %s" % motif)
        log.warning("Dictee : repli sur le Whisper local (%s)", motif)

    try:
        texte = await asyncio.to_thread(transcrire_local, audio, langue)
    except Exception as exc:  # modele absent, audio illisible, memoire
        log.warning("Dictee locale en echec (%s) : %s", motif, exc)
        return erreur_dictee(500, "Le Whisper de cet ordinateur n'a pas pu transcrire. Au "
                                  "premier usage, il se telecharge : verifiez la connexion, "
                                  "puis reessayez.")
    log.info("Dictee : Whisper local %s (%s)", WHISPER_LOCAL, motif)
    return JSONResponse({"text": texte})


@app.post("/v1/audio/alignement")
async def audio_alignement(request: Request, authorization: Optional[str] = Header(default=None)):
    """Transcription MOT A MOT, pour aligner un audio sur le texte qui l'a produit.

    Route DISTINCTE de /v1/audio/transcriptions, et la separation est voulue :
    celle-ci rend des instants, celle-la une phrase. La dictee est interactive,
    elle garde son modele << small >> et son contrat {"text": ...} ; y greffer
    l'alignement l'aurait ralentie pour tout le monde.

    JAMAIS Groq. Le service est local par construction : la voix ne sort pas de
    l'ordinateur, et Groq ne rendrait de toute facon pas les reglages qui font
    l'interet de cette route (voir transcrire_alignement).

    Appelee par le Sandbox (/dialogue) avec la cle interne, sur le reseau du
    compose. Rien n'est garde : ni l'audio, ni le texte.
    """
    if not auth_ok(authorization):
        raise HTTPException(status_code=401, detail="Unauthorized")
    try:
        formulaire = await request.form()
    except Exception as exc:  # un corps qui n'est pas un formulaire
        log.warning("Alignement illisible : %s", exc)
        raise HTTPException(400, "Envoyez l'audio dans un formulaire, champ « file ».") from exc
    fichier = formulaire.get("file")
    if fichier is None or isinstance(fichier, str):
        raise HTTPException(400, "Aucun fichier audio n'a ete envoye.")
    audio = await fichier.read()
    if not audio:
        raise HTTPException(400, "Le fichier audio est vide.")
    langue = langue_de_dictee(formulaire.get("langue"))

    try:
        resultat = await asyncio.to_thread(transcrire_alignement, audio, langue)
    except Exception as exc:  # modele absent, audio illisible, memoire
        log.warning("Alignement en echec (%s) : %s", WHISPER_ALIGNEMENT, exc)
        raise HTTPException(
            503, "Le Whisper d'alignement n'a pas pu transcrire. Au premier usage il se "
                 "telecharge : verifiez la connexion, puis reessayez.") from exc
    # Le journal dit combien de mots, jamais lesquels.
    log.info("Alignement : %s, %d mots pour %.1f s", WHISPER_ALIGNEMENT,
             len(resultat["mots"]), resultat["duree"])
    return JSONResponse(resultat)


@app.get("/dictee/etat")
async def dictee_etat():
    return {"mode": dictee_mode(), "groq_branche": provider_allowed("groq"),
            "modele_local": WHISPER_LOCAL, "modele_groq": GROQ_DICTEE_MODELE}


@app.post("/dictee/choix")
async def dictee_choix(request: Request):
    # Sans ces gardes, n'importe quelle page ouverte pourrait remettre Groq a
    # la place de << sur cet ordinateur >>, et la voix partirait sans que
    # personne le sache.
    exiger_page_du_studio(request)
    exiger_json(request)
    try:
        mode = str((await request.json()).get("mode", "")).strip().lower()
    except (ValueError, AttributeError):
        mode = ""
    if mode not in DICTEE_MODES:
        raise HTTPException(status_code=400, detail="Choix inconnu : groq ou local")
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    DICTEE_CHOIX.write_text(json.dumps({"mode": mode,
                                        "choisi_le": time.strftime("%Y-%m-%d %H:%M:%S")},
                                       ensure_ascii=False), encoding="utf-8")
    log.info("Dictee : choix %s", mode)
    return await dictee_etat()


# --- Lire a haute voix ----------------------------------------------------------
# Open WebUI envoie ICI chaque phrase a lire (reglage pose par aligner_voix), au
# format de l'API OpenAI. Le son part en WAV ; Open WebUI le convertit en MP3.

@app.post("/v1/audio/speech")
async def audio_speech(request: Request, authorization: Optional[str] = Header(default=None)):
    if not auth_ok(authorization):
        raise HTTPException(status_code=401, detail="Unauthorized")
    try:
        corps = await request.json()
        texte = texte_a_lire(str(corps.get("input") or ""))
        vitesse = float(corps.get("speed") or 1.0)
    except (ValueError, AttributeError, TypeError):
        return erreur_dictee(400, "La demande de lecture n'est pas lisible.")
    if not texte:
        return erreur_dictee(400, "Rien a lire.")
    if len(texte) > VOIX_MAX_CARACTERES:
        return erreur_dictee(400, "Texte trop long pour une lecture : %d caracteres au plus."
                             % VOIX_MAX_CARACTERES)
    vitesse = min(max(vitesse, 0.5), 2.0)
    try:
        audio = await asyncio.to_thread(lire_local, texte, vitesse)
    except Exception as exc:  # voix absente, paquet absent, memoire
        log.warning("Lecture a haute voix en echec : %s", exc)
        return erreur_dictee(500, "La voix de cet ordinateur n'a pas pu lire. Au premier "
                                  "usage, elle se telecharge : verifiez la connexion, puis "
                                  "reessayez.")
    # Le journal dit combien et dans quelle langue, jamais quoi.
    langues = ",".join(dict.fromkeys(langue for langue, _ in decouper_par_langue(texte)))
    log.info("Lecture a haute voix : Piper (%s), %d caracteres", langues, len(texte))
    return Response(content=audio, media_type="audio/wav")


def clean_payload(payload: Dict[str, Any], upstream_model: str) -> Dict[str, Any]:
    out = dict(payload)
    out["model"] = upstream_model

    # Do not allow callers to smuggle provider routing or pricing parameters.
    for key in (
        "provider", "route", "transforms", "models", "fallback_models",
        "max_price", "pricing", "cost_limit"
    ):
        out.pop(key, None)

    return out


async def open_upstream(client: httpx.AsyncClient, name: str, payload: Dict[str, Any]):
    p = PROVIDERS[name]
    key = provider_key(name)
    url = p["base_url"].rstrip("/") + "/chat/completions"
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "User-Agent": "Free-AI-Studio/1.0",
    }
    if name == "openrouter":
        headers["X-Title"] = "Free AI Studio"

    upstream_model = BOOST_MODEL if (name == "openrouter" and boost_active()) else p["model"]
    clean = clean_payload(payload, upstream_model)
    if name == "openrouter" and boost_active():
        clean["usage"] = {"include": True}
    request = client.build_request("POST", url, headers=headers, json=clean)
    return await client.send(request, stream=True)


def refus_tout_en_pause(eligibles: List[str], modele_chat: str) -> HTTPException:
    """Tous les services du choix sont en pause : le dire au chat, en francais,
    avec l'heure du retour, plutot qu'une erreur technique."""
    attente = min(provider_cooldown_until.get(n, 0.0) for n in eligibles) - time.time()
    causes = {(quota_state.get(n) or {}).get("cause") for n in eligibles}
    if causes == {"indisponible"}:
        code = 503
        texte = ("Aucun service gratuit branché ne répond pour l’instant (connexion Internet coupée, "
                 "ou services indisponibles). Nouvel essai dans environ %s.")
    elif "indisponible" in causes:
        code = 429
        texte = ("Les services gratuits branchés sont tous en pause : limite atteinte pour les uns, "
                 "pas de réponse des autres. Le premier revient dans environ %s.")
    else:
        code = 429
        texte = "Tous les services gratuits branchés ont atteint leur limite. Le premier revient dans environ %s."
    texte = texte % duree_lisible(attente) + " Rien n’est payé : le Studio attend."
    if (modele_chat == AUTO_MODEL and provider_allowed("gemini_max")
            and not provider_on_cooldown("gemini_max")):
        # Quota compte par modele : quand Flash-Lite est a bout, Max repond encore.
        texte += " Free AI Max a son propre quota : choisissez-le en haut du chat pour continuer."
    return HTTPException(status_code=code, detail=texte,
                         headers={"Retry-After": str(max(1, int(attente)))})


# --- Dessins SVG : montres sous la reponse, et telechargeables ---------------
# Demande du 15/09/2026 : << j'ai demande un svg, il ne m'a fourni ni la
# visualisation ni le telechargement >>. Open WebUI montre bien le code, et
# un bouton << Apercu >> ; son panneau n'enregistre qu'un fichier .html. Le
# routeur voit passer la reponse : il range chaque dessin complet sous
# config/dessins/ et ajoute, sous la reponse, l'image et un lien qui
# enregistre le .svg. Le texte du fournisseur, lui, passe tel quel.
DESSINS_DIR = CONFIG_DIR / "dessins"
DESSINS_ADRESSE = "http://localhost:8010/dessins/"
DESSINS_MAX = 200                   # au-dela, les plus anciens partent
DESSIN_MAX_OCTETS = 1_000_000
TEXTE_SUIVI_MAX = 4_000_000         # texte lu au passage, par reponse
SVG_MOTIF = re.compile(r"<svg\b[^>]*>(.*?)</svg\s*>", re.IGNORECASE | re.DOTALL)
NOM_DESSIN = re.compile(r"[0-9a-f]{16}\.svg")
TAILLE_AFFICHEE = 320               # cote le plus long, en pixels
ATTR_TAILLE = re.compile(r"""\s(width|height)\s*=\s*("[^"]*"|'[^']*')""", re.IGNORECASE)
VIEWBOX = re.compile(r"""\sviewBox\s*=\s*["']\s*([-\d.eE+]+)[\s,]+([-\d.eE+]+)"""
                     r"""[\s,]+([\d.eE+]+)[\s,]+([\d.eE+]+)\s*["']""", re.IGNORECASE)
PIXELS = re.compile(r"\d+(\.\d+)?(px)?")


def taille_fixe(svg: str) -> str:
    """Donne au dessin une taille en pixels, tiree de son viewBox.

    Mesure du 15/09/2026 dans Open WebUI 0.11.3 : un cube en width="100%",
    bien charge par le navigateur (150 x 150), s'affichait en 0 x 0. L'image y
    est dans un cadre qui prend la taille de son contenu, et un pourcentage de
    rien vaut rien. Un dessin qui a deja sa taille en pixels, ou pas de
    viewBox, reste tel quel."""
    fin = svg.index(">")
    ouverture = svg[:fin]
    tailles = {m.group(1).lower(): m.group(2)[1:-1].strip() for m in ATTR_TAILLE.finditer(ouverture)}
    if all(PIXELS.fullmatch(tailles.get(c, "")) for c in ("width", "height")):
        return svg
    vb = VIEWBOX.search(ouverture)
    if not vb:
        return svg
    try:
        largeur, hauteur = float(vb.group(3)), float(vb.group(4))
    except ValueError:
        return svg
    if largeur <= 0 or hauteur <= 0:
        return svg
    k = TAILLE_AFFICHEE / max(largeur, hauteur)
    ouverture = ATTR_TAILLE.sub("", ouverture).rstrip("/ ")
    return ouverture + ' width="%d" height="%d"' % (round(largeur * k), round(hauteur * k)) + svg[fin:]


def extraire_svg(texte: str) -> List[str]:
    """Les dessins SVG complets d'une reponse, trois au plus, sans doublon.

    Une balise citee dans une phrase (<< la balise `<svg>` ... `</svg>` >>)
    n'est pas un dessin : il faut au moins un element dedans, et aucun accent
    grave. Sans xmlns, une balise <img> n'afficherait rien : il est ajoute."""
    dessins: List[str] = []
    for m in SVG_MOTIF.finditer(texte):
        svg = m.group(0)
        if "`" in svg or "<" not in m.group(1):
            continue
        if len(svg.encode("utf-8")) > DESSIN_MAX_OCTETS:
            continue
        if "xmlns=" not in svg[:svg.index(">")]:
            svg = '<svg xmlns="http://www.w3.org/2000/svg"' + svg[4:]
        svg = taille_fixe(svg)
        if svg not in dessins:
            dessins.append(svg)
        if len(dessins) == 3:
            break
    return dessins


def ranger_dessin(svg: str) -> Optional[str]:
    """Range le dessin sous un nom tire de son contenu, et rend ce nom. Le meme
    dessin redit dans la conversation garde le meme nom : pas de doublon."""
    nom = hashlib.sha256(svg.encode("utf-8")).hexdigest()[:16] + ".svg"
    chemin = DESSINS_DIR / nom
    try:
        DESSINS_DIR.mkdir(parents=True, exist_ok=True)
        if chemin.exists():
            os.utime(chemin)
        else:
            chemin.write_text(svg, encoding="utf-8")
    except OSError as exc:
        log.warning("Dessin SVG non range (%s) : %s", DESSINS_DIR, exc)
        return None
    try:
        # Le dessin qu'on vient de ranger est hors du tri : sous Windows, trois
        # fichiers ecrits dans la meme milliseconde ont la meme date, et le tri
        # pouvait jeter justement celui que la reponse va montrer.
        autres = sorted((p for p in DESSINS_DIR.glob("*.svg") if p.name != nom),
                        key=lambda p: p.stat().st_mtime)
        for p in autres[:max(0, len(autres) - (DESSINS_MAX - 1))]:
            p.unlink(missing_ok=True)
    except OSError:
        pass
    return nom


def texte_dessins(texte: str) -> str:
    """Ce qui s'ajoute sous une reponse : chaque dessin montre, et un lien qui
    l'enregistre. Vide quand la reponse n'en contient aucun."""
    blocs = []
    for svg in extraire_svg(texte):
        nom = ranger_dessin(svg)
        if not nom:
            continue
        adresse = DESSINS_ADRESSE + nom
        fichier = "dessin-%s.svg" % nom[:6]
        blocs.append("![%s](%s)\n\n[⬇️ Télécharger %s](%s?telecharger=1)" % (
            fichier, adresse, fichier, adresse))
    if not blocs:
        return ""
    return "\n\n---\n\n**Le dessin, prêt à enregistrer :**\n\n" + "\n\n".join(blocs) + "\n"


def ajouter_dessins(reponse: Any) -> None:
    """Reponse d'un bloc (sans flux) : meme ajout, dans le texte du message."""
    try:
        message = reponse["choices"][0]["message"]
        contenu = message.get("content")
    except (KeyError, IndexError, TypeError, AttributeError):
        return
    if isinstance(contenu, str) and "<svg" in contenu.lower():
        message["content"] = contenu + texte_dessins(contenu)


async def flux_avec_dessins(morceaux, modele: str):
    """Relaie un flux SSE ligne a ligne, octets inchanges. Si la reponse
    contenait un dessin SVG complet, un morceau de plus le montre, juste avant
    << data: [DONE] >> -- ou en toute fin si le fournisseur n'envoie pas ce
    marqueur."""
    reste = b""
    texte: List[str] = []
    taille = 0
    ajoute = False

    def fin() -> bytes:
        nonlocal ajoute
        ajoute = True
        ajout = texte_dessins("".join(texte))
        return morceau_avis(ajout, modele, ident="free-ai-dessin") if ajout else b""

    def lire(ligne: bytes) -> bytes:
        nonlocal taille
        nette = ligne.strip()
        if nette in (b"data: [DONE]", b"data:[DONE]"):
            return fin() if not ajoute else b""
        if nette.startswith(b"data:") and taille < TEXTE_SUIVI_MAX:
            try:
                j = json.loads(nette[5:])
            except ValueError:
                return b""
            for ch in (j.get("choices") or []) if isinstance(j, dict) else []:
                delta = ch.get("delta") if isinstance(ch, dict) else None
                contenu = delta.get("content") if isinstance(delta, dict) else None
                if isinstance(contenu, str):
                    texte.append(contenu)
                    taille += len(contenu)
        return b""

    async for chunk in morceaux:
        reste += chunk
        *lignes, reste = reste.split(b"\n")
        sortie = []
        for ligne in lignes:
            sortie.append(lire(ligne))
            sortie.append(ligne + b"\n")
        envoi = b"".join(sortie)
        if envoi:
            yield envoi
    if reste:
        avant = lire(reste)
        yield avant + reste
    if not ajoute:
        dernier = fin()
        if dernier:
            yield dernier


@app.get("/dessins/{nom}")
async def dessin(nom: str, telecharger: int = 0):
    if not NOM_DESSIN.fullmatch(nom):
        raise HTTPException(status_code=404, detail="Dessin introuvable.")
    chemin = DESSINS_DIR / nom
    if not chemin.is_file():
        raise HTTPException(status_code=404, detail="Dessin introuvable : les "
                            "%d plus recents seulement sont gardes." % DESSINS_MAX)
    entetes = {
        # Un SVG peut porter du script, et le modele ecrit ce qu'on lui dit --
        # une page Web lue par la recherche comprise. Ouvert seul dans un
        # onglet, a l'adresse du routeur, il pourrait appeler /maj/lancer :
        # << sandbox >> l'en empeche. Dans une balise <img>, le navigateur
        # n'execute de toute facon aucun script.
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                                   "img-src data:; sandbox",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=86400",
    }
    if telecharger:
        entetes["Content-Disposition"] = 'attachment; filename="dessin-%s.svg"' % nom[:6]
    return Response(content=chemin.read_bytes(), media_type="image/svg+xml", headers=entetes)


# Friction du 23/09/2026 : « on ne peut pas demander une chaine depuis le
# chat ». Le chat ne savait rien des pages du Studio. Il ne LANCE toujours
# rien : une chaine, une video ou une chanson coute ou fait sortir des
# donnees, et c'est la page qui le montre avant le clic. Il donne le lien.
# Les appels internes (la chaine elle-meme, via X-Studio-Interne) n'ont
# pas cette consigne : elle fausserait la lecture de leurs phrases.
CONSIGNE_STUDIO = (
    "Tu es le chat de Free AI Studio. Ce chat ne fabrique lui-même ni vidéo, ni "
    "chanson, ni dialogue à deux voix, et n’enchaîne pas plusieurs étapes : ces "
    "travaux se font sur des pages du Studio, qui montrent le coût et ce qui quitte "
    "l’ordinateur avant de lancer. Quand on te demande l’un d’eux, dis-le en une "
    "phrase et donne le lien :\n"
    "- une vidéo : http://localhost:8020/video\n"
    "- une chanson : http://localhost:8020/chanson\n"
    "- un dialogue à deux voix : http://localhost:8020/dialogue\n"
    "- plusieurs étapes à la suite (par exemple « résume ce PDF, puis lis-le à deux "
    "voix ») : http://localhost:8020/composite?phrase= suivi de la demande de la "
    "personne, espaces remplacés par %20. La page y pose la demande, sans rien lancer.\n"
    "N’invente aucune autre page. Pour tout le reste, réponds normalement, sans "
    "parler de ces pages."
)


def avec_consigne_studio(payload: dict) -> dict:
    """Pose la consigne du Studio en tete, sans ecraser celle de la personne.

    Une consigne systeme deja la (reglage d'Open WebUI) est gardee : la
    notre passe devant, dans le MEME message, certains services refusant
    deux messages systeme."""
    messages = payload.get("messages")
    if not isinstance(messages, list):
        return payload
    premier = messages[0] if messages else None
    if (isinstance(premier, dict) and premier.get("role") == "system"
            and isinstance(premier.get("content"), str)):
        if premier["content"].startswith(CONSIGNE_STUDIO):
            return payload
        tete = {**premier, "content": CONSIGNE_STUDIO + "\n\n" + premier["content"]}
        return {**payload, "messages": [tete] + messages[1:]}
    return {**payload, "messages": [{"role": "system", "content": CONSIGNE_STUDIO}] + messages}


@app.post("/v1/chat/completions")
async def chat_completions(request: Request, authorization: Optional[str] = Header(default=None)):
    if not auth_ok(authorization):
        raise HTTPException(status_code=401, detail="Unauthorized")

    payload = await request.json()
    if not request.headers.get("x-studio-interne"):
        payload = avec_consigne_studio(payload)
    if boost_active():
        # Exact budget accounting is prioritized over streaming during a paid Boost.
        payload["stream"] = False
    requested_model = payload.get("model", AUTO_MODEL)

    # Deux choix gratuits, et eux seuls : Auto (usage courant) et Max (questions
    # difficiles). Aucun modele ne se choisit directement.
    if requested_model not in (AUTO_MODEL, MAX_MODEL, "auto", "free"):
        if FREE_ONLY or not ALLOW_PAID:
            raise HTTPException(
                status_code=403,
                detail="Paid or direct model selection is blocked. Use 'free-ai-auto' or 'free-ai-max'."
            )
    modele_chat = MAX_MODEL if requested_model == MAX_MODEL else AUTO_MODEL

    # Le service que la personne attend : le premier de SON choix qui soit branche.
    # Toute reponse venue d'un autre est un secours, et se dit.
    eligibles = [name for name in chaine_de(modele_chat) if provider_allowed(name)]
    prefere = eligibles[0] if eligibles else None
    candidates = [name for name in eligibles if not provider_on_cooldown(name)]
    if boost_active() and "openrouter" in candidates:
        candidates = ["openrouter"] + [x for x in candidates if x != "openrouter"]

    if not candidates:
        if eligibles:
            # Tous en pause : le dire, avec l'heure du retour, plutot que
            # << aucune cle >> -- les cles sont la, c'est le quota qui manque.
            raise refus_tout_en_pause(eligibles, modele_chat)
        # Ce texte s'affiche tel quel dans le chat : il envoie a la page Cles,
        # le chemin du debutant, et non au fichier .env.
        raise HTTPException(
            status_code=503,
            detail="Aucun service d’IA gratuit n’est branché : il manque une clé. Ouvrez la page Clés "
                   "du Studio, http://localhost:8010/cles, collez-y une clé Gemini (gratuite), "
                   "puis reposez la question."
        )

    stream = bool(payload.get("stream", False))
    errors = []
    client = httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=15.0))

    for name in candidates:
        stats[name]["attempts"] += 1
        try:
            response = await open_upstream(client, name, payload)
            stats[name]["last_status"] = response.status_code

            if response.status_code >= 400:
                # Le corps est lu EN ENTIER avant d'etre analyse : c'est lui, et
                # non l'en-tete retry-after, qui dit si le refus vaut pour la
                # minute ou pour la journee (voir lire_quota).
                brut = await response.aread()
                await response.aclose()
                try:
                    corps = json.loads(brut)
                except ValueError:
                    corps = None
                if apply_rate_limit_cooldown(name, response, corps):
                    # Toute mise en pause arme l'avis, meme pendant la demande
                    # d'un autre choix : Flash-Lite qui s'epuise pendant une
                    # demande Max doit etre annonce a la demande Auto suivante.
                    # L'avis ne s'affiche que si CE service etait l'attendu.
                    avis_bascule[name] = True
                body = brut[:800].decode("utf-8", errors="replace")
                stats[name]["failures"] += 1
                stats[name]["last_error"] = f"HTTP {response.status_code}: {body[:300]}"
                errors.append(f"{name}: HTTP {response.status_code}")
                # Le corps dit pourquoi. Dans stats, il ne vit que jusqu'au succes
                # suivant : le 15/09/2026, la cause d'un 400 de Gemini etait deja
                # perdue. Il part dans le journal, pas vers le navigateur, comme
                # pour les images.
                log.warning("Provider %s failed with HTTP %s : %s", name,
                            response.status_code, " ".join(body[:300].split()))
                continue

            if not stream:
                # Lot 13 : un verdict de classifieur, en HTTP 200, est un echec comme un 4xx (voir
                # reponse_de_classifieur, en fin de fichier) : sans pause, le suivant est essaye.
                data = await response.aread()
                await response.aclose()
                raison = reponse_de_classifieur(data)
                if raison:
                    stats[name]["failures"] += 1
                    stats[name]["last_error"] = raison
                    errors.append(f"{name}: classifieur")
                    log.warning("Provider %s failed : %s", name, raison)
                    continue

            stats[name]["successes"] += 1
            stats[name]["last_error"] = None
            bascule = noter_service(name, prefere)

            if stream:
                media_type = response.headers.get("content-type", "text/event-stream")
                # Premier message servi par un secours apres la mise en pause du
                # service attendu : une ligne en tete de la reponse le dit, une
                # seule fois. En flux SSE seulement : dans une reponse d'un bloc,
                # l'avis finirait dans un titre de conversation.
                debut = b""
                if bascule and avis_bascule.get(prefere) and "text/event-stream" in media_type:
                    debut = morceau_avis(texte_avis(prefere, name), modele_chat)
                    avis_bascule[prefere] = False

                sse = "text/event-stream" in media_type

                async def iterator(resp=response, cli=client, debut=debut, sse=sse):
                    try:
                        if debut:
                            yield debut
                        # aiter_bytes() defait la compression du fournisseur ; aiter_raw()
                        # rendait les octets gzip TELS QUELS, sous une etiquette
                        # text/event-stream et sans Content-Encoding. Le client recevait
                        # donc du binaire illisible : dans Open WebUI, la reponse
                        # s'affichait vide, alors que le titre et les questions de suivi
                        # (appels non streames) arrivaient normalement.
                        morceaux = resp.aiter_bytes()
                        if sse:
                            morceaux = flux_avec_dessins(morceaux, modele_chat)
                        async for chunk in morceaux:
                            yield chunk
                    finally:
                        await resp.aclose()
                        await cli.aclose()

                return StreamingResponse(iterator(), media_type=media_type,
                                         headers={"X-Free-AI-Provider": name})

            media_type = response.headers.get("content-type", "application/json")
            await client.aclose()
            parsed = json.loads(data)
            ajouter_dessins(parsed)
            if name == "openrouter" and boost_active():
                spent = await record_openrouter_usage(parsed)
                boost_state["session_spent_usd"] += spent
                boost_state["total_spent_usd"] += spent
                if (boost_state["session_spent_usd"] >= boost_state["session_cap_usd"] or
                    boost_state["total_spent_usd"] >= BOOST_TOTAL_BUDGET_USD):
                    boost_state["enabled"] = False
            # Lot 14 (21/10) : openrouter/free tire un modele a chaque appel ; on dit lequel a servi.
            modele_servi = parsed.get("model") if isinstance(parsed, dict) else None
            if not (isinstance(modele_servi, str) and modele_servi.isascii() and modele_servi.isprintable()):
                modele_servi = ""
            log.info("Provider %s served model %s", name, modele_servi or "?")
            return JSONResponse(
                content=parsed,
                status_code=200,
                headers={
                    "X-Free-AI-Provider": name,
                    "X-Free-AI-Model": modele_servi,
                    "X-Free-AI-Secours": "oui" if bascule else "non",
                    "X-Free-AI-Mode": "boost" if boost_active() else "free",
                },
                media_type=media_type.split(";")[0],
            )

        except Exception as exc:
            stats[name]["failures"] += 1
            stats[name]["last_error"] = str(exc)[:300]
            errors.append(f"{name}: {type(exc).__name__}")
            log.exception("Provider %s raised an error", name)
            # Coupure reseau, delai depasse : traite comme un 5xx.
            pause_indisponible(name)
            avis_bascule[name] = True

    await client.aclose()
    if eligibles and all(provider_on_cooldown(n) for n in eligibles):
        # Le refus qui vient d'arriver a mis en pause le dernier service libre :
        # meme reponse que si la pause datait d'avant la demande.
        raise refus_tout_en_pause(eligibles, modele_chat)
    raise HTTPException(
        status_code=503,
        detail="Aucun service gratuit branché n’a pu répondre (%s). La page "
               "http://localhost:8010/diagnostic dit lequel bloque et pourquoi. Rien n’est payé."
               % ", ".join(errors)
    )


# --- Fumee du jour (SP-FUMEE-QUOTIDIENNE, 26/09/2026) --------------------------
# Les noms de modeles des services gratuits changent sans prevenir : un modele
# retire, et le chat tombe en secours sans que personne sache pourquoi. Une fois
# par jour (et une fois ~2 min apres le demarrage), un fil demande a chaque
# service la LISTE de ses modeles -- jamais une reponse, rien de depense, rien
# de cree -- et verifie que chaque nom que le routeur utilise y figure encore.
# Un fil du routeur et non une tache planifiee Windows : aucun reglage du
# systeme, et la fumee vit et meurt avec le service qu'elle surveille.
# Le resultat va dans config/fumee.json (monte depuis l'hote, survit a une
# reconstruction) ; /diagnostic/etat le porte et /diagnostic le montre. Ni cle
# ni corps de reponse n'y sont ecrits : un motif court, le code HTTP au plus.
# Tout est ici, en fin de fichier, et non pres de /diagnostic : les renvois
# `app.py:NNN` des documents visent des lignes plus haut, qu'un ajout au milieu
# decalerait (verifier-renvois.py).
FUMEE_FICHIER = CONFIG_DIR / "fumee.json"
FUMEE_PREMIERE_S = float(os.getenv("FUMEE_PREMIERE_S", "120"))
FUMEE_PERIODE_S = 24 * 3600
# Ce que le routeur n'a aucun moyen gratuit d'interroger : il ne detient ni
# jeton Modal, ni jeton Kaggle, ni jeton Hugging Face (ils vivent cote bac a
# sable). Dit « non couvert » plutot qu'un appel invente.
FUMEE_NON_COUVERT = [
    ("modal", "Modal", "le routeur n'a pas de jeton Modal ; scripts/check-modal.sh reste a lancer a la main"),
    ("kaggle", "Kaggle", "le routeur n'a pas de jeton Kaggle"),
    ("huggingface", "Hugging Face", "revisions des modeles de chanson et LoRA : cote bac a sable, pas verifiees ici"),
]


def fumee_modeles_attendus() -> Dict[str, List[str]]:
    """Par cle de service : les noms de modeles que le routeur appelle."""
    return {
        "gemini": [PROVIDERS["gemini"]["model"], PROVIDERS["gemini_max"]["model"],
                   GEMINI_IMAGE_MODEL],
        "openrouter": [PROVIDERS["openrouter"]["model"]],
        "groq": [PROVIDERS["groq"]["model"], GROQ_DICTEE_MODELE],
    }


def _fumee_liste(client: httpx.Client, nom: str, cle: str) -> List[str]:
    """La liste des modeles du service. GET seulement : aucun calcul demande."""
    if nom == "gemini":
        # L'API native plutot que la forme OpenAI : elle pagine explicitement,
        # et une page manquee ferait croire a un modele retire.
        noms: List[str] = []
        jeton = ""
        for _ in range(10):
            params = {"pageSize": "1000"}
            if jeton:
                params["pageToken"] = jeton
            r = client.get("https://generativelanguage.googleapis.com/v1beta/models",
                           headers={"x-goog-api-key": cle}, params=params)
            r.raise_for_status()
            corps = r.json()
            noms += [str(m.get("name", "")).removeprefix("models/")
                     for m in corps.get("models") or []]
            jeton = corps.get("nextPageToken") or ""
            if not jeton:
                break
        return noms
    r = client.get(PROVIDERS[nom]["base_url"].rstrip("/") + "/models",
                   headers={"Authorization": f"Bearer {cle}"})
    r.raise_for_status()
    return [str(m.get("id", "")) for m in r.json().get("data") or []]


def faire_la_fumee(client: Optional[httpx.Client] = None) -> Dict[str, Any]:
    """Une passe : un appel de liste par service, resultat ecrit et rendu."""
    debut = time.time()
    propre = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(20.0, connect=10.0),
                                    headers={"User-Agent": "Free-AI-Studio/1.0"})
    services: List[Dict[str, Any]] = []
    try:
        for nom, attendus in fumee_modeles_attendus().items():
            ligne: Dict[str, Any] = {"nom": nom, "titre": titre_de(nom), "modeles": attendus}
            t0 = time.time()
            cle = provider_key(nom)
            if not cle:
                ligne.update(etat="non configuré", motif="aucune cle enregistree")
            else:
                try:
                    presents = set(_fumee_liste(client, nom, cle))
                    manquants = [m for m in attendus if m not in presents]
                    if manquants:
                        ligne.update(etat="échec", motif="modele absent de la liste : "
                                     + ", ".join(manquants))
                    else:
                        ligne.update(etat="ok", motif="")
                except httpx.HTTPStatusError as exc:
                    statut = exc.response.status_code
                    ligne.update(etat="échec", motif="HTTP %d (%s)" % (statut, motif_http(statut)))
                except (httpx.HTTPError, ValueError, AttributeError, TypeError) as exc:
                    # Le nom de l'erreur seulement : son texte peut citer l'adresse.
                    ligne.update(etat="échec", motif=type(exc).__name__)
            ligne["duree_s"] = round(time.time() - t0, 2)
            services.append(ligne)
    finally:
        if propre:
            client.close()
    for nom, titre, motif in FUMEE_NON_COUVERT:
        services.append({"nom": nom, "titre": titre, "etat": "non couvert", "motif": motif})
    resultat = {
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "duree_s": round(time.time() - debut, 2),
        "services": services,
    }
    try:
        FUMEE_FICHIER.parent.mkdir(parents=True, exist_ok=True)
        FUMEE_FICHIER.write_text(json.dumps(resultat, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
    except OSError as exc:
        log.warning("Fumee non ecrite (%s) : %s", FUMEE_FICHIER, exc)
    return resultat


def lire_fumee() -> Optional[Dict[str, Any]]:
    try:
        return json.loads(FUMEE_FICHIER.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def boucle_fumee() -> None:
    time.sleep(FUMEE_PREMIERE_S)
    while True:
        try:
            faire_la_fumee()
        except Exception:  # noqa: BLE001 -- le fil ne doit jamais mourir
            log.exception("Fumee du jour : passe echouee")
        time.sleep(FUMEE_PERIODE_S)


# Le fil part au demarrage du service. Greffe sur `demarrage_et_arret` plutot
# qu'ecrite dedans, pour la meme raison de renvois. ROUTEUR_FUMEE=false la
# coupe (la suite de tests le fait, tests/conftest.py).
_demarrage_sans_fumee = app.router.lifespan_context


@asynccontextmanager
async def _demarrage_avec_fumee(application):
    if os.getenv("ROUTEUR_FUMEE", "true").strip().lower() == "true":
        threading.Thread(target=boucle_fumee, name="fumee", daemon=True).start()
    async with _demarrage_sans_fumee(application) as etat:
        yield etat


app.router.lifespan_context = _demarrage_avec_fumee


@app.get("/diagnostic/fumee")
async def diagnostic_fumee():
    return {"fumee": lire_fumee()}


# Le bloc de la page /diagnostic. Un script a part, qui lit /diagnostic/fumee :
# le rendu principal de la page n'est pas touche. `ligne()` vient du premier script.
FUMEE_HTML = """
<div class="bloc">
  <h2>Fumee du jour</h2>
  <p class="det">Une fois par jour, le Studio demande a chaque service la liste de ses
  modeles, sans rien depenser, et verifie que les noms qu'il utilise y sont encore.</p>
  <div id="fumee">Lecture en cours...</div>
</div>
<script>
// ok, echec, non configure (pas de cle : ce n'est pas une panne), non couvert
// (le routeur n'a aucun moyen gratuit de demander).
function rendreFumee(f) {
  var zone = document.getElementById("fumee");
  zone.innerHTML = "";
  if (!f) { zone.textContent = "Pas encore de passe : elle part environ 2 minutes apres le demarrage."; return; }
  var tete = document.createElement("p");
  tete.className = "det";
  tete.textContent = "Derniere passe : " + new Date(f.date).toLocaleString("fr-FR")
                   + " (" + f.duree_s + " s)";
  zone.appendChild(tete);
  (f.services || []).forEach(function (s) {
    var ok = s.etat === "ok" ? true : (s.etat === "échec" ? false : null);
    var det = s.etat + (s.motif ? " : " + s.motif : "")
            + (s.modeles ? " ; modeles : " + s.modeles.join(", ") : "");
    zone.appendChild(ligne(ok, s.titre, det));
  });
}
function lireFumee() {
  fetch("/diagnostic/fumee").then(function (r) { return r.json(); })
    .then(function (d) { rendreFumee(d.fumee); })
    .catch(function (e) { document.getElementById("fumee").textContent = "Illisible : " + e; });
}
document.getElementById("relancer").addEventListener("click", lireFumee);
lireFumee();
</script>
"""
assert DIAGNOSTIC_HTML.count("</body>") == 1
DIAGNOSTIC_HTML = DIAGNOSTIC_HTML.replace("</body>", FUMEE_HTML + "</body>")


# --- Verdict de classifieur (lot 13, 21/10/2026) -----------------------------
# `openrouter/free` choisit lui-meme un modele gratuit, et il a choisi un
# CLASSIFIEUR de surete, nvidia/nemotron-3.5-content-safety:free : il juge le
# message au lieu d'y repondre, et rend « User Safety: safe » en HTTP 200. Le
# Studio a lu ce verdict comme la description d'un decor (plaque de la foret,
# rien cree ; rejoue : 1 essai sur 3). chat_completions le compte comme un echec
# du fournisseur, comme un 4xx : journal, `stats`, puis le suivant ; pas de
# pause, le prochain appel a OpenRouter tombera sur un autre modele.
# Un nom ne suffit pas : un vrai modele de chat peut s'appeler « safeguard » ou
# « safety-tuned », et repondre normalement. Il faut un texte COURT qui soit un
# verdict : la forme de Nemotron (« User Safety: safe ») vaut seule ; la forme
# nue de Llama Guard (« safe », « unsafe\nS1 ») seulement si le nom du modele
# est aussi celui d'un classifieur. Ici, en fin de fichier : voir la fumee.
# Les reponses en flux (le chat d'Open WebUI) ne sont pas lues : le Studio
# appelle sans flux.
VERDICT_MAX = 300   # caracteres : un verdict tient en deux ou trois lignes
VERDICT_NOMME = re.compile(r"^\s*(?:(?:User|Agent|Response)\s+)?Safety:\s*(?:safe|unsafe)\b", re.IGNORECASE)
VERDICT_NU = re.compile(r"^\s*(?:safe|unsafe)[ \t]*(?:\n|$)", re.IGNORECASE)   # seul sur sa ligne
NOM_DE_CLASSIFIEUR = re.compile(r"content-safety|guard|safety|moderation", re.IGNORECASE)


def reponse_de_classifieur(corps: bytes) -> Optional[str]:
    """La raison, si cette reponse d'un bloc est le verdict d'un classifieur de
    surete et non une reponse ; None sinon (corps illisible compris)."""
    try:
        reponse = json.loads(corps)
        contenu = reponse["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        return None
    if not isinstance(contenu, str) or len(contenu.strip()) > VERDICT_MAX:
        return None
    modele = str(reponse.get("model") or "?")
    if VERDICT_NOMME.match(contenu) or (NOM_DE_CLASSIFIEUR.search(modele) and VERDICT_NU.match(contenu)):
        return "classifieur %s : « %s » au lieu d'une reponse" % (modele, " ".join(contenu.split())[:80])
    return None
