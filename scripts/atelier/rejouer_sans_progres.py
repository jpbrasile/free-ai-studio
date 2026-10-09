"""Rejoue la garde sans_progres.garde sur les journaux enregistrés (lecture seule) : où elle aurait arrêté, ce
qu'elle aurait épargné, et ses faux arrêts (un arrêt suivi, sur le même objet, d'un essai accepté).

    python scripts/atelier/rejouer_sans_progres.py [films_auto_juges.json] [--n 2]

Un objet : le maître (par séquence) ou un plan (clip puis clip_rejoue). La durée d'un essai = l'écart de son
horodatage (`le`) à l'entrée précédente du journal : rendu, juge et attente compris ; inconnue pour la première.
Les journaux ne portent pas l'empreinte des entrées : chaque essai est pris comme « rien n'a changé ».
"""
import json
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(RACINE / "sandbox-manager"))

import sans_progres  # noqa: E402

ESSAIS = ("maitre", "clip", "clip_rejoue")


# Un nouveau tour : le maître repart après un découpage ou une reprise, un plan après chaque dépliage (nouvelles
# images de départ, nouvelles retouches) ; ce n'est plus le même objet.
TOUR_MAITRE = ("decoupage", "repris")
TOUR_PLAN = ("deplier", "repris")


def tentatives(film: dict) -> list:
    sortie, avant, tm, tp = [], None, 0, 0
    for e in film.get("journal") or []:
        tm += e.get("etape") in TOUR_MAITRE
        tp += e.get("etape") in TOUR_PLAN
        if e.get("etape") in ESSAIS and "verdict" in e:
            objet = ("maitre %s (tour %d)" % (e.get("sequence", 1), tm) if e["etape"] == "maitre"
                     else "plan %s (dépliage %d)" % (e.get("plan", "?"), tp))
            duree = (e["le"] - avant) if avant and e.get("le") else None
            sortie.append(dict(e, objet=objet, duree_s=duree))
        if e.get("le"):
            avant = e["le"]
    return sortie


def sans_doublons(films: dict) -> dict:
    """Un film repris recopie le journal de son parent (`repris`, 08/10 : eb1712 → d151 → 5ee36 → b2faa) : un
    essai (même `job`) déjà vu dans un autre film n'est compté qu'une fois, chez le premier qui le porte."""
    vus, propres = set(), {}
    # le plus court d'abord : un essai hérité est compté chez le parent
    for fid, film in sorted(films.items(), key=lambda kv: len(kv[1].get("journal") or [])):
        journal = []
        for e in film.get("journal") or []:
            if e.get("job") and e.get("etape") in ESSAIS:
                if e["job"] in vus:
                    e = dict(e, etape="deja_vu")    # garde sa place (tours, durées), n'est plus un essai
                vus.add(e["job"])
            journal.append(e)
        propres[fid] = dict(film, journal=journal)
    return propres


def rejouer(films: dict, n: int = 2) -> list:
    films = sans_doublons(films)
    lignes = []
    for fid, film in films.items():
        ts = tentatives(film)
        arretes = set()                      # la garde arrête un objet une fois : ses essais suivants n'ont pas lieu
        for i, t in enumerate(ts):
            if t["objet"] in arretes:
                continue
            raison = sans_progres.garde(ts[:i + 1], n)
            if not raison:
                continue
            arretes.add(t["objet"])
            apres = [u for u in ts[i + 1:] if u["objet"] == t["objet"]]
            lignes.append({"film": fid[:6], "titre": film.get("titre"), "objet": t["objet"], "apres_essai": i + 1,
                           "raison": raison, "epargnes": len(apres),
                           "epargne_s": sum(u["duree_s"] or 0 for u in apres),
                           "duree_inconnue": sum(1 for u in apres if u["duree_s"] is None),
                           "faux_arret": any(u.get("verdict") == "ok" for u in apres)})
    return lignes


def main(argv):
    n = 2
    if "--n" in argv:
        n = int(argv[argv.index("--n") + 1])
        argv = [a for k, a in enumerate(argv) if a != "--n" and (k == 0 or argv[k - 1] != "--n")]
    chemin = argv[0] if argv else RACINE / "tests" / "fixtures" / "films_auto_juges.json"
    films = sans_doublons(json.loads(Path(chemin).read_text(encoding="utf-8")))
    lignes = rejouer(films, n)
    total = sum(len(tentatives(f)) for f in films.values())
    objets = {(fid, t["objet"]) for fid, f in films.items() for t in tentatives(f)}
    print("films %d, essais jugés %d, objets %d, n=%d" % (len(films), total, len(objets), n))
    for ligne in lignes:
        print(json.dumps(ligne, ensure_ascii=False))
    print("arrêts %d, essais épargnés %d (%.0f s), faux arrêts %d" % (
        len(lignes), sum(x["epargnes"] for x in lignes), sum(x["epargne_s"] for x in lignes),
        sum(x["faux_arret"] for x in lignes)))
    # La garde d'aujourd'hui (film_auto, `routage`) : les mêmes `quoi`, mot pour mot, deux fois de suite.
    mot_pour_mot = 0
    for f in films.values():
        par_objet = {}
        for t in tentatives(f):
            par_objet.setdefault(t["objet"], []).append(t)
        for ts in par_objet.values():
            mot_pour_mot += any(a.get("verdict") != "ok" and a.get("defauts")
                                and sorted(map(str, a["defauts"])) == sorted(map(str, b.get("defauts") or []))
                                for a, b in zip(ts, ts[1:]))
    print("objets où des refus mot pour mot se suivent (garde actuelle de film_auto) : %d" % mot_pour_mot)
    deux_refus = sum(1 for f in films.values() for ts in [tentatives(f)]
                     for o in {t["objet"] for t in ts}
                     if len([t for t in ts if t["objet"] == o]) >= 2
                     and all(t.get("verdict") != "ok" for t in ts if t["objet"] == o))
    print("objets refusés à chacun de leurs 2 essais ou plus : %d" % deux_refus)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(sys.argv[1:])
