"""Vérification avant départ de la file (08/10, propriétaire) : la carte est-elle prise par un film ou un tour du Studio ?

Les sondes de harness-3r/file_attente.py ne voient un film du Studio que pendant ses étapes GPU : entre deux, elles
rendent {} et la file lancerait par-dessus (film eb1712859bf8…, 08/10). Ce script lit l'état des films et des tours
dans le conteneur du Studio, en lecture seule (docker exec, sans clé, jamais `import app`) :
  - films automatiques : <config>/h3-films-auto/<id>.json (film_auto.Film.ecrire) ;
  - tours 360° : <config>/h3-fiches/<fiche>/tour360/<tid>/tour.json (tour360.Tour.ecrire, app._tour360_dossier).

  python studio_occupe.py      (--preflight de la file : découpé sur les espaces, chemin sans espace)
  -> code 3 et « occupé : … » si un film ou un tour est "en cours" ; sinon code 0 et « libre » (ou ce qui ne bloque
     pas : attente du propriétaire, orphelin ?) ; docker ou le conteneur injoignable -> code 0, dit tel quel.

Ne bloque pas : un tour qui attend le propriétaire (tour360.Tour.derouler écrit alors "statut":
"plan_a_valider" ou "etape_a_valider", jamais "en cours" ; film_auto.Film.derouler n'a pas d'attente) ; un état
"en cours" dont le fichier n'a pas bougé depuis ORPHELIN_S (Studio redémarré sous lui).
"""
import json
import subprocess
import sys

CONTENEUR = "free-ai-studio-sandbox-manager"
ORPHELIN_S = 3 * 3600
OCCUPE, LIBRE = 3, 0
EN_COURS = "en cours"
ATTENTES = ("plan_a_valider", "etape_a_valider")     # tour360.A_VALIDER, tour360.ETAPE_A_VALIDER
DELAI_S = 30

# Exécuté dans le conteneur (stdin de docker exec) : lit, n'écrit rien, n'importe rien du Studio. L'âge est pris à
# l'horloge du conteneur, la même que celle qui a écrit le fichier.
_LECTURE = r'''
import json, os, time
from pathlib import Path
config = Path(os.getenv("FREE_AI_CONFIG_DIR", "/config"))
sortie = []
for genre, motif in (("film", "h3-films-auto/*.json"), ("tour", "h3-fiches/*/tour360/*/tour.json")):
    for f in sorted(config.glob(motif)):
        try:
            e = json.loads(f.read_text(encoding="utf-8"))
            age = time.time() - f.stat().st_mtime
        except (OSError, ValueError):
            continue
        ident = e.get("id") or (f.stem if genre == "film" else f.parent.name)
        sortie.append({"type": genre, "id": ident, "statut": e.get("statut"), "etape": e.get("etape") or "",
                       "etape_a_valider": e.get("etape_a_valider") or "", "age_s": round(age)})
print(json.dumps(sortie))
'''


def lire_docker() -> list:
    """Les états des films et des tours, lus dans le conteneur ; RuntimeError si docker ou le conteneur ne répond pas."""
    try:
        r = subprocess.run(["docker", "exec", "-i", CONTENEUR, "python", "-"], input=_LECTURE, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=DELAI_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(str(exc)[:200]) from exc
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout or "rc %d" % r.returncode).strip()[-200:])
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError) as exc:
        raise RuntimeError("réponse illisible : %s" % r.stdout[-200:]) from exc


def bilan(etats: list) -> tuple:
    """(code, ligne) : OCCUPE si un état "en cours" récent ; les attentes et les orphelins ne bloquent pas."""
    bloque, notes = [], []
    for e in etats:
        if e.get("statut") in ATTENTES or (e.get("statut") == EN_COURS and e.get("etape_a_valider")):
            continue                                       # le propriétaire a la main, la carte est libre
        if e.get("statut") != EN_COURS:
            continue
        if (e.get("age_s") or 0) > ORPHELIN_S:
            notes.append("orphelin ? %s %s (%d h sans écriture)" % (e["type"], e["id"], e["age_s"] // 3600))
            continue
        bloque.append("%s %s etape %s" % (e["type"], e["id"], e.get("etape") or "?"))
    if bloque:
        return OCCUPE, "occupé : " + " ; ".join(bloque + notes)
    return LIBRE, "libre" + (" ; " + " ; ".join(notes) if notes else "")


def main(lire=lire_docker) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")        # « occupé » lisible dans une console Windows
    try:
        etats = lire()
    except RuntimeError as exc:
        # jamais un « occupé » muet : la file le lit dans son journal
        print("Studio injoignable : rien ne tourne là-bas (%s)" % exc, flush=True)
        return LIBRE
    code, ligne = bilan(etats)
    print(ligne, flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
