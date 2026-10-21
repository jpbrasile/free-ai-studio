"""Lot 13 (21/10/2026) : le verdict d'un classifieur de surete n'est pas une reponse.

`openrouter/free` a choisi nvidia/nemotron-3.5-content-safety:free pour la description d'un decor ; il a repondu
« User Safety: safe », en HTTP 200, et le Studio a recu ce verdict comme la reponse (plaque de la foret, rien cree).
Le routeur le compte maintenant comme un echec du fournisseur et passe au suivant, comme pour un HTTP 4xx/5xx."""
from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

CLE = {"Authorization": "Bearer cle-interne-de-test"}
# La reponse reelle du 21/10 (rejeu dans le conteneur, essai 3), au format OpenAI.
VERDICT_NEMOTRON = {"model": "nvidia/nemotron-3.5-content-safety:free",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": "User Safety: safe"}}]}
DECOR = '{"un_seul_lieu":true,"nom":"Oak and Beech Forest","description":"A broad dirt path between oaks."}'


def reponse(modele, contenu):
    return {"model": modele, "choices": [{"index": 0, "message": {"role": "assistant", "content": contenu}}]}


class Amont:
    """Chaque fournisseur rend la reponse d'un bloc qu'on lui donne."""

    def __init__(self, par_fournisseur):
        self.par_fournisseur = par_fournisseur
        self.appels = []

    async def __call__(self, client, name, payload):
        self.appels.append(name)
        requete = httpx.Request("POST", f"https://{name}.invalid/chat/completions")
        return httpx.Response(200, json=self.par_fournisseur[name], request=requete)


def demander(client):
    return client.post("/v1/chat/completions", headers={**CLE, "X-Studio-Interne": "1"}, json={
        "model": "free-ai-auto", "stream": False, "messages": [{"role": "user", "content": "Describe the place."}]})


@pytest.fixture
def openrouter_d_abord(routeur, monkeypatch):
    monkeypatch.setenv("FREE_PROVIDER_ORDER", "openrouter,gemini")
    return routeur


def test_le_verdict_de_nemotron_fait_essayer_le_suivant(openrouter_d_abord, monkeypatch):
    routeur = openrouter_d_abord
    amont = Amont({"openrouter": VERDICT_NEMOTRON, "gemini": reponse("gemini-3.5-flash-lite", DECOR)})
    monkeypatch.setattr(routeur, "open_upstream", amont)
    r = demander(TestClient(routeur.app))
    assert r.status_code == 200
    assert amont.appels == ["openrouter", "gemini"]
    assert r.headers["x-free-ai-provider"] == "gemini"
    assert r.json()["choices"][0]["message"]["content"] == DECOR
    assert routeur.stats["openrouter"]["failures"] == 1
    assert "classifieur" in routeur.stats["openrouter"]["last_error"]
    # Un echec du choix du modele, pas du service : OpenRouter n'est pas mis en pause.
    assert not routeur.provider_on_cooldown("openrouter")


def test_une_reponse_normale_passe_telle_quelle(openrouter_d_abord, monkeypatch):
    routeur = openrouter_d_abord
    amont = Amont({"openrouter": reponse("minimax/minimax-m3.1-flash:free", DECOR)})
    monkeypatch.setattr(routeur, "open_upstream", amont)
    r = demander(TestClient(routeur.app))
    assert (r.status_code, amont.appels, r.headers["x-free-ai-provider"]) == (200, ["openrouter"], "openrouter")
    assert r.json() == reponse("minimax/minimax-m3.1-flash:free", DECOR)


def test_tous_classifieurs_503_qui_dit_pourquoi(openrouter_d_abord, monkeypatch):
    routeur = openrouter_d_abord
    monkeypatch.setattr(routeur, "open_upstream", Amont({
        "openrouter": VERDICT_NEMOTRON, "gemini": reponse("meta-llama/llama-guard-4-12b", "unsafe\nS1")}))
    r = demander(TestClient(routeur.app))
    assert r.status_code == 503
    assert "openrouter: classifieur" in r.json()["detail"] and "gemini: classifieur" in r.json()["detail"]


@pytest.mark.parametrize("modele, contenu, ecarte", [
    ("nvidia/nemotron-3.5-content-safety:free", "User Safety: safe", True),
    ("nvidia/nemotron-3.5-content-safety:free", "User Safety: unsafe\nSafety Categories: Violence", True),
    ("un-modele-quelconque", "  Agent Safety: unsafe", True),        # le texte seul est un verdict
    ("meta-llama/llama-guard-4-12b", "safe", True),                   # nom ET verdict court concordent
    ("omni-moderation-latest", "unsafe\nS10", True),
    # Un vrai modele de chat dont le nom contient guard ou safety, qui repond normalement : garde.
    ("acme/safeguard-chat-7b", "The forest is quiet; a broad dirt path runs between oaks.", False),
    ("acme/safety-tuned-llm", "Safe travels! Here is the description you asked for.", False),
    # Un modele ordinaire qui repond « safe » : ce n'est pas un classifieur.
    ("minimax/minimax-m3.1-flash:free", "safe", False),
    # Un long texte qui commence comme un verdict n'en est pas un (une reponse qui cite ce format).
    ("minimax/minimax-m3.1-flash:free", "User Safety: safe is the line a classifier prints. " * 10, False),
    ("minimax/minimax-m3.1-flash:free", DECOR, False),
])
def test_ce_qui_est_un_verdict_de_classifieur(routeur, modele, contenu, ecarte):
    import json
    assert bool(routeur.reponse_de_classifieur(json.dumps(reponse(modele, contenu)).encode())) is ecarte


def test_un_corps_illisible_n_est_pas_un_verdict(routeur):
    assert routeur.reponse_de_classifieur(b"pas du json") is None
    assert routeur.reponse_de_classifieur(b'{"choices": []}') is None


def test_une_reponse_dit_et_journalise_le_modele_servi(openrouter_d_abord, monkeypatch, caplog):
    """Lot 14 (21/10) : `openrouter/free` tire un modele a chaque appel ; la plaque de la foret a ete jugee par un
    modele que personne ne savait nommer. L'en-tete X-Free-AI-Model et une ligne du journal le disent."""
    routeur = openrouter_d_abord
    monkeypatch.setattr(routeur, "open_upstream", Amont({"openrouter": reponse("poolside/laguna-s-2.1:free", DECOR)}))
    with caplog.at_level("INFO", logger="free-tier-manager"):
        r = demander(TestClient(routeur.app))
    assert r.headers["x-free-ai-model"] == "poolside/laguna-s-2.1:free"
    assert "Provider openrouter served model poolside/laguna-s-2.1:free" in caplog.text
