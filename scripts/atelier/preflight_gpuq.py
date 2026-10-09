"""Preflight des seuls tests GPU de la file (gpuq) : la machine est-elle chargée (09/10), puis la carte est-elle prise
par le Studio (studio_occupe.py, inchangé) ?

Portée (décision du propriétaire, 09/10, après la revue) : SEULS les travaux gpuq portent ce preflight. Tout autre
travail julia de la file garde `studio_occupe.py`, qui ne regarde que le Studio : la charge de la machine n'est PAS
une porte par défaut. Pourquoi une porte : course B du 09/10 (hybrid 1612 s contre 561 s), com.docker.backend ~9
cœurs hors de la file pendant la mesure ; une mesure de temps sur une machine chargée ne mesure pas le code.

  python preflight_gpuq.py      (--preflight d'un dépôt gpuq : découpé sur les espaces, chemin sans espace)
  -> code 3 et « occupé : machine chargée, CPU n % … (seuil s %), en tête P (c cœurs) » au-dessus du seuil ;
     code 3 et « occupé : charge de la machine illisible, on attend (…) » si la mesure échoue (psutil absent,
     compteur en panne, valeur qui n'est pas un pourcentage, mesure plus longue que MESURE_MAX_S) : fermé par défaut,
     un test ne part jamais sur une charge qu'on n'a pas vue ;
     sinon le verdict de studio_occupe (code 3 « occupé : film … » ou code 0 « libre … » / « Studio injoignable … »),
     la ligne finissant par « ; CPU n % sur 20 s (seuil s %) » : la charge qui a laissé partir le test, que la file
     garde dans l'état du travail (preflight_depart).

Lecture seule (psutil) : rien n'est tué, suspendu ni dépriorisé ; on lit, on attend. Pourquoi pas dans
file_attente.py : la file délègue au --preflight le jugement de la machine (« le travail juge lui-même la machine »,
file_attente.tour) ; une porte CPU dans la file retiendrait TOUS ses travaux, ce que la décision ne demande pas.
"""
import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import studio_occupe  # noqa: E402  (à côté de ce fichier ; sa signification ne change pas)

OCCUPE, LIBRE = studio_occupe.OCCUPE, studio_occupe.LIBRE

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
# Moyenne sur 20 s, pas un instant : un pic (un scan antivirus, un docker exec) ne retient pas, et la file relance le
# preflight à chaque tour (30 s). Le répartiteur attend son preflight sans rien faire d'autre, donc le coût compte
# (revue du 09/10, MEDIUM 1 : 36-44 s chargé avec deux balayages nommés et une fenêtre de 3 s en plus). Depuis :
#   - le relevé des temps CPU par processus (sans nom) est pris DANS la fenêtre, à son début, et coupé à sa fin :
#     calme, la mesure coûte FENETRE_S, pas plus ;
#   - chargé seulement : un second relevé (coupé à BALAYAGE_MAX_S), puis le nom du SEUL processus en tête ;
#   - une mesure qui dépasse MESURE_MAX_S dit « illisible » : on attend, jamais un départ sur une mesure ratée, et
#     jamais le délai de 120 s de la file (PREFLIGHT_S), dont la panne aurait un autre sens ;
#   - temps mesurés : voir TEMPS_MESURES ci-dessous.
FENETRE_S = 20.0
BALAYAGE_MAX_S = 10.0
MESURE_MAX_S = FENETRE_S + BALAYAGE_MAX_S + 5.0
# Temps mesurés le 09/10 17:12-17:13 (preflight_charge/chrono_check.txt, time.monotonic, 930+ processus, machine à
# 53-64 %) : chargé 26,9 s et 28,3 s (avant : 36 s revue, 44 s auteur) ; calme 20,0 s et 20,0 s (seuil forcé à 100).
TEMPS_MESURES = {"charge_s": (26.9, 28.3), "calme_s": (20.0, 20.0)}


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


def main(lire=None, charge=None) -> int:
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
    # machine calme : le jugement du Studio, celui de studio_occupe.main, mot pour mot
    try:
        etats = (lire or studio_occupe.lire_docker)()
    except RuntimeError as exc:
        print("Studio injoignable : rien ne tourne là-bas (%s) ; %s" % (exc, ligne_charge), flush=True)
        return LIBRE
    code, ligne = studio_occupe.bilan(etats)
    print("%s ; %s" % (ligne, ligne_charge), flush=True)  # une ligne : la charge qui a laissé partir, gardée par la file
    return code


if __name__ == "__main__":
    sys.exit(main())
