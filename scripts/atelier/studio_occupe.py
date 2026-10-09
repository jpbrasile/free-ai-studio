"""Vérification avant départ de la file : la machine est-elle chargée (09/10), la carte prise par le Studio (08/10) ?

Les sondes de harness-3r/file_attente.py ne voient un film du Studio que pendant ses étapes GPU : entre deux, elles
rendent {} et la file lancerait par-dessus (film eb1712859bf8…, 08/10). Ce script lit l'état des films et des tours
dans le conteneur du Studio, en lecture seule (docker exec, sans clé, jamais `import app`) :
  - films automatiques : <config>/h3-films-auto/<id>.json (film_auto.Film.ecrire) ;
  - tours 360° : <config>/h3-fiches/<fiche>/tour360/<tid>/tour.json (tour360.Tour.ecrire, app._tour360_dossier).

  python studio_occupe.py      (--preflight de la file : découpé sur les espaces, chemin sans espace)
  -> code 3 et « occupé : machine chargée … » ou « occupé : charge de la machine illisible … » (voir plus bas) ;
     sinon code 3 et « occupé : … » si un film ou un tour est "en cours" ; sinon code 0 et « libre … » (ou ce qui ne
     bloque pas : attente du propriétaire, orphelin ?) ; docker ou le conteneur injoignable -> code 0, dit tel quel.
     Hors occupé-par-la-charge, la dernière ligne finit par « ; CPU n % sur 20 s (seuil s %) » : la charge qui a
     laissé partir le travail, que la file garde dans son état.

Ne bloque pas : un tour qui attend le propriétaire (tour360.Tour.derouler écrit alors "statut":
"plan_a_valider" ou "etape_a_valider", jamais "en cours" ; film_auto.Film.derouler n'a pas d'attente) ; un état
"en cours" dont le fichier n'a pas bougé depuis ORPHELIN_S (Studio redémarré sous lui).

Charge de la machine (09/10, décision 1 du propriétaire, via c9) : AVANT le Studio, la charge CPU de toute la machine,
moyennée sur FENETRE_S. Au-dessus de SEUIL_PCT -> code 3 « occupé : machine chargée … » (valeur, seuil, processus en
tête). Une mesure impossible (psutil absent, compteur en panne) -> code 3 aussi, raison dite : fermé par défaut, un
travail ne part jamais sur une charge qu'on n'a pas vue. Rien n'est tué, suspendu ni dépriorisé : on lit, on attend.
Pourquoi ici et pas dans file_attente.py : la file délègue au --preflight le jugement de la machine (« le travail
juge lui-même la machine », file_attente.tour) ; une porte CPU dans la file retiendrait TOUS ses travaux (distilleur,
llama…), ce que la décision ne demande pas. Ce script est le --preflight standard des mesures gpuq.
"""
import json
import math
import subprocess
import sys
import time

# Seuil : mesures, toutes par psutil.cpu_percent sur 32 processeurs logiques (même appel que mesurer_charge) :
#   - 09/10 11:51-11:52, scratchpad preflight_charge/mesure_1.tsv : 71,6-73,4 % (fenêtres de 13-15 s), en tête
#     com.docker.backend.exe 8,9-9,0 cœurs, MsMpEng.exe 1,8-3,0 ; conteneurs du Studio à 0,1-0,3 % (docker stats) ;
#   - 09/10 11:53-14:53, preflight_charge/mesure_long.tsv, 235 fenêtres de ~38 s : moyenne 40,8 %, MINIMUM 37,3 %
#     (12:32), maximum 77,4 % (11:55) ; com.docker.backend.exe 8,6-9,0 cœurs dans TOUTES les fenêtres ;
#   - 09/10 16:05-16:06, preflight_charge/mesure_2.tsv : 73,3 % et 63,9 % (deux autotests de la file tournaient) ;
#   - course B du 09/10 11:04-11:40 (hybrid 1612 s contre 561 s) : com.docker.backend ~9 cœurs sur 10 s (NONPASS.md) ;
#     gpuq/np/ et gpuq/bd/ n'ont que le CPU du processus julia, pas celui de la machine : rien à en tirer ici ;
#   - après le redémarrage de Docker Desktop par le propriétaire (16:24) : 09/10 16:41-17:11,
#     preflight_charge/mesure_calme.tsv, 31 fenêtres de ~52 s : moyenne 55,1 %, min 47,6 % (16:45), max 66,4 %
#     (17:09) ; MsMpEng 2,3-4,0 cœurs, com.docker.backend 2,2 puis 4,1 cœurs (dès 17:05), WmiPrvSE ~0,8 ; ~10 cœurs
#     de temps noyau qu'aucun processus ne porte (bilan_coeurs.txt, 16:48 : system 12,7 cœurs, processus 8,8 ; la VM
#     WSL, vmmemWSL, est la piste, NON VÉRIFIÉE) ; des travaux julia de la file tournaient (~1 cœur) ;
#   - machine calme : JAMAIS observée ce jour-là (aucune fenêtre sous 37 %, ni avant ni après le redémarrage).
#     Aucun écart mesuré entre « Docker qui boucle » (37-77 %) et un état calme : d'où SEUIL_PROVISOIRE.
# 25 % = 8 cœurs sur 32 : sous la seule boucle de com.docker.backend (9 cœurs = 28 %) et sous le plus bas mesuré
# (37,3 %) ; au-dessus d'un travail julia mono-fil (1 cœur = 3 %) et du reste de la machine sans docker, ESTIMÉ (pas
# mesuré) à 37,3 % - 28 % ≈ 10 %. À revoir dès qu'un état calme est mesuré.
SEUIL_PCT = 25.0
SEUIL_PROVISOIRE = True
# Moyenne sur 20 s, pas un instant : un pic (un scan antivirus, un docker exec) ne retient pas, et la file le relance
# à chaque tour (30 s). Le répartiteur attend son preflight sans rien faire d'autre, donc le coût compte (revue du
# 09/10, MEDIUM 1 : 36-44 s chargé avec deux balayages nommés et une fenêtre de 3 s en plus). Depuis :
#   - le relevé des temps CPU par processus (sans nom) est pris DANS la fenêtre, à son début, et coupé à sa fin :
#     calme, la mesure coûte FENETRE_S, pas plus ;
#   - chargé seulement : un second relevé (coupé à BALAYAGE_MAX_S), puis le nom du SEUL processus en tête ;
#   - une mesure qui dépasse MESURE_MAX_S dit « illisible » : on attend, jamais un départ sur une mesure ratée ;
#   - temps mesurés : voir TEMPS_MESURES ci-dessous.
FENETRE_S = 20.0
BALAYAGE_MAX_S = 10.0
MESURE_MAX_S = FENETRE_S + BALAYAGE_MAX_S + 5.0
# Temps mesurés le 09/10 17:12-17:13 (preflight_charge/chrono_check.txt, time.monotonic, 930+ processus, machine à
# 53-64 %) : chargé 26,9 s et 28,3 s (avant : 36 s revue, 44 s auteur) ; calme 20,0 s et 20,0 s (seuil forcé à 100).
TEMPS_MESURES = {"charge_s": (26.9, 28.3), "calme_s": (20.0, 20.0)}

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


def _temps_cpu(psutil, jusqu_a) -> dict:
    """{pid: secondes CPU} de chaque processus, temps CPU seuls (pas de nom) ; coupé à `jusqu_a` (time.monotonic)."""
    out = {}
    for p in psutil.process_iter():
        if time.monotonic() > jusqu_a:
            break                                       # relevé partiel : il ne sert qu'à nommer
        try:
            if p.pid == 0:                              # « System Idle Process » : l'inactivité, pas une charge
                continue
            t = p.cpu_times()
            out[p.pid] = t.user + t.system
        except (psutil.Error, OSError):
            continue                                    # disparu ou refusé : la charge totale le compte quand même
    return out


def mesurer_charge(fenetre=None, seuil=None) -> tuple:
    """(pourcentage CPU de la machine moyenné sur `fenetre` s, processus en tête ou '') ; RuntimeError si illisible.

    Lecture seule (psutil) : aucun processus n'est touché. Le processus en tête n'est cherché que si c'est chargé."""
    fenetre = FENETRE_S if fenetre is None else fenetre
    seuil = SEUIL_PCT if seuil is None else seuil
    t0 = time.monotonic()
    try:
        import psutil
        psutil.cpu_percent(interval=None)               # amorce : la mesure suivante couvre la fenêtre
        avant = _temps_cpu(psutil, t0 + fenetre)        # dans la fenêtre, pas en plus
        t_avant = time.monotonic()
        time.sleep(max(0.0, fenetre - (t_avant - t0)))
        t_fin = time.monotonic()
        pct = float(psutil.cpu_percent(interval=None))
    except Exception as exc:                            # import, compteur, tout : fermé par défaut (main)
        raise RuntimeError("%s: %s" % (type(exc).__name__, str(exc)[:160])) from exc
    if not (math.isfinite(pct) and 0.0 <= pct <= 100.0):
        raise RuntimeError("valeur absurde : %r" % pct)  # NaN ou négatif ne passent jamais pour du calme
    tete = ""
    if pct > seuil:
        try:
            apres = _temps_cpu(psutil, time.monotonic() + BALAYAGE_MAX_S)
            duree = (time.monotonic() + t_fin) / 2 - (t_avant + t0) / 2       # milieu à milieu des deux relevés
            pid = max((p for p in apres if p in avant), key=lambda p: apres[p] - avant[p])
            tete = "%s (%.1f cœurs)" % (psutil.Process(pid).name(), (apres[pid] - avant[pid]) / duree)
        except Exception:                               # le nom n'est qu'une aide : la charge suffit à attendre
            tete = "?"
    ecoule = time.monotonic() - t0
    if ecoule > MESURE_MAX_S:
        raise RuntimeError("mesure trop lente : %.0f s, plus de %.0f s" % (ecoule, MESURE_MAX_S))
    return pct, tete


def bilan_charge(pct, tete, seuil=None, fenetre=None) -> tuple:
    """(code, ligne) : OCCUPE si la moyenne dépasse le seuil ; une valeur qui n'est pas un pourcentage lève."""
    seuil = SEUIL_PCT if seuil is None else seuil
    fenetre = FENETRE_S if fenetre is None else fenetre
    pct = float(pct)
    if not (math.isfinite(pct) and 0.0 <= pct <= 100.0):
        raise ValueError("valeur absurde : %r" % pct)
    if pct > seuil:
        return OCCUPE, "occupé : machine chargée, CPU %.0f %% en moyenne sur %.0f s (seuil %.0f %%%s), en tête %s" % (
            pct, fenetre, seuil, ", provisoire" if SEUIL_PROVISOIRE else "", tete or "?")
    return LIBRE, "CPU %.0f %% sur %.0f s (seuil %.0f %%)" % (pct, fenetre, seuil)


def main(lire=lire_docker, charge=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")        # « occupé » lisible dans une console Windows
    try:
        pct, tete = (charge or mesurer_charge)()
        code, ligne_charge = bilan_charge(pct, tete)
    except Exception as exc:                            # une panne de la mesure ne laisse jamais partir (rc 1 partirait)
        print("occupé : charge de la machine illisible, on attend (%s)" % exc, flush=True)
        return OCCUPE
    if code == OCCUPE:
        print(ligne_charge, flush=True)                 # la file recopie cette ligne dans l'état du travail
        return OCCUPE
    try:
        etats = lire()
    except RuntimeError as exc:
        # jamais un « occupé » muet : la file le lit dans son journal
        print("Studio injoignable : rien ne tourne là-bas (%s) ; %s" % (exc, ligne_charge), flush=True)
        return LIBRE
    code, ligne = bilan(etats)
    print("%s ; %s" % (ligne, ligne_charge), flush=True)  # une ligne : la charge qui a laissé partir, gardée par la file
    return code


if __name__ == "__main__":
    sys.exit(main())
