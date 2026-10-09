"""Avancement d'un plan à tâches (docs/PLAN_DEUX_MODES.md par défaut) : chaque tâche a une preuve et un statut.

Une preuve `tests/…::test_…` est lancée par pytest ; une autre preuve (rendu regardé, journal cité) se lit à la main.
Le statut annoncé est confronté à la preuve :
  - « fait » ou « vérifié » avec une preuve pytest qui échoue ou n'existe pas -> REFUSÉ ;
  - « à faire » dont la preuve passe déjà -> signalé (le statut retarde) ;
  - « fait » ou « vérifié » sans revue conforme -> REFUSÉ. Revue = docs/revues_plan/<Mn>.md, écrite par le relecteur
    z.ai (scripts/revue_tache.py <Mn> <fichiers…>) après la tâche ; sa dernière ligne « VERDICT: » doit dire CONFORME
    (propriétaire, 08/10 : « add a reviewer of job done correctly after each major steps »).
Code de sortie 1 s'il y a un refus.

  python scripts/avancement.py [plan.md]
"""
import re
import subprocess
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
LIGNE = re.compile(r"^\|\s*(M\d+)\s*\|(.+)\|(.+)\|\s*([^|]+?)\s*\|\s*$")
NOEUD = re.compile(r"`(tests/[\w/.-]+\.py::\w+)`")
VERDICT = re.compile(r"^\W*VERDICT\W*:?\W*(NON CONFORME|CONFORME)\b", re.M | re.I)


def revue(tache: str, dossier: Path = None) -> str:
    """Le dernier verdict de la revue de `tache` : « CONFORME », « NON CONFORME », ou « » sans revue lisible."""
    f = (dossier or RACINE / "docs" / "revues_plan") / (tache + ".md")
    vus = VERDICT.findall(f.read_text(encoding="utf-8")) if f.is_file() else []
    return vus[-1].upper() if vus else ""


def taches(texte: str) -> list:
    sortie = []
    for ligne in texte.splitlines():
        m = LIGNE.match(ligne)
        if m:
            sortie.append({"id": m[1], "tache": m[2].strip(), "preuve": m[3].strip(), "statut": m[4].strip()})
    return sortie


def passe(noeud: str) -> bool:
    fichier = RACINE / noeud.split("::")[0]
    if not fichier.is_file():
        return False
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", noeud], cwd=RACINE,
                       capture_output=True, text=True)
    return r.returncode == 0


def main(chemin: Path) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    liste = taches(chemin.read_text(encoding="utf-8"))
    refus = 0
    for t in liste:
        noeud = NOEUD.search(t["preuve"])
        if not noeud:
            verdict = "preuve à la main"
            if t["statut"] in ("fait", "vérifié") and revue(t["id"]) != "CONFORME":
                verdict, refus = "REFUSÉ : revue %s" % (revue(t["id"]).lower() or "absente"), refus + 1
        else:
            ok = passe(noeud[1])
            if t["statut"] in ("fait", "vérifié") and not ok:
                verdict, refus = "REFUSÉ : la preuve ne passe pas", refus + 1
            elif t["statut"] in ("fait", "vérifié") and revue(t["id"]) != "CONFORME":
                verdict, refus = "REFUSÉ : revue %s" % (revue(t["id"]).lower() or "absente"), refus + 1
            elif t["statut"] == "à faire" and ok:
                verdict = "preuve déjà verte : statut en retard"
            else:
                verdict = "preuve verte" if ok else "preuve absente ou rouge"
        print("%-4s %-9s %s" % (t["id"], t["statut"], verdict))
    faits = sum(t["statut"] in ("fait", "vérifié") for t in liste)
    print("%d/%d tâches faites, %d vérifiées en vrai, %d refus" % (
        faits, len(liste), sum(t["statut"] == "vérifié" for t in liste), refus))
    return 1 if refus else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]) if len(sys.argv) > 1 else RACINE / "docs" / "PLAN_DEUX_MODES.md"))
