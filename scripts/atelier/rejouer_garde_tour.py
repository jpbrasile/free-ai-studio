"""Rejoue, sur les journaux des tours enregistrés (lecture seule), la garde « sans progrès » (familles,
sans_progres.garde, n = 2) contre la garde d'aujourd'hui (tour360.meme_refus, le motif mot pour mot), sur les trois
boucles d'essais du personnage : la peinture dans le panorama, la peinture à l'arrêt et le gros plan.

    python scripts/atelier/rejouer_garde_tour.py [tour.json ...]
    (sans argument : config/h3-fiches/*/tour360/*/tour.json, puis les copies d'atelier passées en argument)

Un objet = une boucle d'essais d'une étape dans un tour, jusqu'à son essai accepté (la suivante est un autre objet).
Entrée : « pire cas », toutes les tentatives d'un objet sont prises de même entrée, même quand la peinture déplace
la personne ; « réel », un `personnage_deplace` change l'entrée (et remet à zéro la garde d'aujourd'hui, comme
tour360 le fait). Un tour vu deux fois (copie d'atelier) n'est compté qu'une fois, par son id.
La durée d'un essai = l'écart de son horodatage à l'entrée précédente du journal (juge compris). Un essai qui a
levé une erreur (ValueError) n'est pas au journal : invisible ici.
"""
import glob
import json
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(RACINE / "sandbox-manager"))

import sans_progres  # noqa: E402
import tour360  # noqa: E402

# étape : (événement de refus, événements qui disent l'essai accepté)
ETAPES = {
    "peinture": ("peinture_refusee", ("personnage_marche", "personnage")),
    "peinture_arret": ("peinture_arret_refusee", ("personnage_arret_peint",)),
    "gros_plan": ("gros_plan_refuse", ("gros_plan",)),
}


def objets(tour: dict) -> list:
    """[{tour, etape, tour_k, essais: [{verdict, raison, duree_s, entree}]}] dans l'ordre du journal."""
    sortie, ouverts, avant, entree = [], {}, None, 0
    for e in tour.get("journal") or []:
        quoi, le = e.get("etape"), e.get("le")
        duree = (le - avant) if (le and avant) else None
        if quoi == "personnage_deplace":
            entree += 1
        for nom, (refus, oks) in ETAPES.items():
            if quoi == refus:
                o = ouverts.get(nom)
                if o is None:
                    o = ouverts[nom] = {"tour": tour.get("id", "?")[:8], "etape": nom, "essais": [],
                                        "k": sum(1 for x in sortie if x["etape"] == nom) + 1}
                    sortie.append(o)
                o["essais"].append({"verdict": "refus", "raison": e.get("raison") or "", "duree_s": duree,
                                    "entree": entree})
            elif quoi in oks and nom in ouverts:
                ouverts.pop(nom)["essais"].append({"verdict": "ok", "duree_s": duree, "entree": entree})
        if quoi == "arrete":
            ouverts.clear()
        if le:
            avant = le
    return sortie


def arret_meme_refus(o: dict):
    """L'indice de l'essai où la garde d'aujourd'hui arrête, ou None (tour360 : peinture avec (motif, cap) remis à
    zéro à chaque déplacement ; arrêt et gros plan : le motif seul)."""
    refus, entree = [], None
    for i, t in enumerate(o["essais"]):
        if t["verdict"] == "ok":
            return None
        if o["etape"] == "peinture" and t["entree"] != entree:
            refus = []
        entree = t["entree"]
        refus.append(tour360.motif_refus(t["raison"]))
        if tour360.meme_refus(refus):
            return i
    return None


def arret_familles(o: dict, reel: bool):
    tentatives = []
    for i, t in enumerate(o["essais"]):
        tentatives.append({"objet": o["etape"], "verdict": "ok" if t["verdict"] == "ok" else "refus",
                           "raison": t.get("raison"), "entree": str(t["entree"]) if reel else "meme"})
        if t["verdict"] != "ok" and sans_progres.garde(tentatives, 2):
            return i
    return None


def bilan(o: dict, i):
    apres = o["essais"][i + 1:]
    return {"faux": any(t["verdict"] == "ok" for t in apres), "epargnes": len(apres),
            "epargne_s": sum(t["duree_s"] or 0 for t in apres)}


def main(argv):
    chemins = sorted(glob.glob(str(RACINE / "config" / "h3-fiches" / "*" / "tour360" / "*" / "tour.json")))
    chemins += argv
    vus, tous = set(), []
    for c in chemins:
        tour = json.loads(Path(c).read_text(encoding="utf-8"))
        if tour.get("id") in vus:
            continue
        vus.add(tour.get("id"))
        tous += objets(tour)
    print("tours %d, objets %d (%s), essais jugés %d" % (
        len(vus), len(tous), ", ".join("%s %d" % (n, sum(o["etape"] == n for o in tous)) for n in ETAPES),
        sum(len(o["essais"]) for o in tous)))
    for reel in (False, True):
        nouveaux = []
        for o in tous:
            i = arret_familles(o, reel)
            if i is None:
                continue
            j = arret_meme_refus(o)
            ligne = dict(bilan(o, i), tour=o["tour"], etape=o["etape"], k=o["k"], apres_essai=i + 1,
                         meme_refus_apres=None if j is None else j + 1,
                         familles=sorted(sans_progres.cle_tentative(o["essais"][i])),
                         motifs=[tour360.motif_refus(t.get("raison"))[:50] for t in o["essais"][:i + 1]])
            print(("pire cas " if not reel else "réel     ") + json.dumps(ligne, ensure_ascii=False))
            if j is None or j > i:
                nouveaux.append(ligne)
        print("%s : arrêts que meme_refus n'aurait pas faits (ou plus tard) %d, dont faux %d, temps épargné %d s "
              "(vrais arrêts seulement : %d s)\n" % (
                  "PIRE CAS" if not reel else "RÉEL", len(nouveaux), sum(x["faux"] for x in nouveaux),
                  sum(x["epargne_s"] for x in nouveaux),
                  sum(x["epargne_s"] for x in nouveaux if not x["faux"])))
    j_tous = [(o, arret_meme_refus(o)) for o in tous]
    print("meme_refus d'aujourd'hui, rejoué : %d arrêts, dont faux %d" % (
        sum(j is not None for _, j in j_tous), sum(j is not None and bilan(o, j)["faux"] for o, j in j_tous)))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(sys.argv[1:])
