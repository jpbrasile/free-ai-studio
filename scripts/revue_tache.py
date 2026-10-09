"""Relecture d'une tâche du plan par le relecteur z.ai (glm-5.3-flash, lecture seule), après la tâche et avant
de la dire « fait » (propriétaire, 08/10 : « add a reviewer of job done correctly after each major steps »).

Le relecteur ne reçoit qu'une COPIE des fichiers nommés, pris DANS le dépôt (jamais .env, secrets/ ni config/), la ligne de la tâche et le
résultat de sa preuve ; il rend docs/revues_plan/<Mn>.md, terminé par « VERDICT: CONFORME » ou « VERDICT: NON
CONFORME ». `scripts/avancement.py` refuse « fait » sans revue conforme.

  python scripts/revue_tache.py M1 sandbox-manager/tour360.py tests/test_tour360.py ... [--plan docs/AUTRE.md]

- Le plan : `--plan` (docs/PLAN_DEUX_MODES.md par défaut).
- La route z.ai : REVUE_ROUTE (agentic-flow-fresh/rt_zai_glm.py par défaut). Elle lit sa clé elle-même, pour son
  propre processus ; ce script ne la lit ni ne l'affiche.
- Le dossier de travail, HORS du dépôt : REVUE_TRAVAIL (~/.cache/free-ai-studio/revues_plan par défaut). Le
  journal brut de la route (<Mn>.md.jsonl) et une relecture non produite (<Mn>.NOT-RUN.md) y restent ; seule la
  revue (.md) est copiée dans docs/revues_plan/.
- La revue précédente est gardée : copiée en <Mn>.<date>.md (jamais par-dessus une archive), SEULEMENT quand la
  nouvelle est produite ; la nouvelle passe par <Mn>.md.tmp puis os.replace. Une
  relecture ratée laisse l'ancienne en place (sinon un quota épuisé retirerait une revue conforme).
- Quota z.ai (429, « Limit Exhausted ») : « QUOTA », code de sortie 75 ; jamais un échec ni « NON CONFORME ».
"""
import argparse
import datetime
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import avancement

RACINE = Path(__file__).resolve().parents[1]
PLAN_DEFAUT = Path("docs") / "PLAN_DEUX_MODES.md"
ROUTE = Path(os.environ.get("REVUE_ROUTE") or "C:/Users/test/Documents/agentic-flow-fresh/rt_zai_glm.py")
TRAVAIL = Path(os.environ.get("REVUE_TRAVAIL") or Path.home() / ".cache" / "free-ai-studio" / "revues_plan")
# Un élément du chemin RÉSOLU qui ne part jamais : .env*, secrets/ (clé du coffre), config/ (clés saisies sur /cles,
# .gitignore). Jugé après resolve() : ni `..`, ni chemin absolu, ni lien, ni nom court 8.3 ne le contournent.
INTERDITS = re.compile(r"\.env.*|secrets?|config", re.I)
# Ce que la route écrit dans <Mn>.NOT-RUN.md quand z.ai refuse pour quota (rt_zai_glm.ERROR_SIGNATURES, mesuré :
# « API Error: Request rejected (429) [1310][Weekly/Monthly Limit Exhausted...] »). Cherché seulement dans la ligne
# « MOTIF » de la banderole et la 1re ligne du transcript : une revue trop courte qui cite `tour360.py:429` n'est
# pas un quota.
QUOTA = re.compile(r"\(429\)|429 too many|limit exhausted|rate_limit", re.I)
FIN_BANDEROLE = "----- transcript brut sous cette ligne -----"
CODE_QUOTA = 75                      # EX_TEMPFAIL : réessayer plus tard
CODE_NON_PRODUITE = 3                # comme la route : aucune revue produite

CONSIGNE = """# Review of one finished task

You are a strict code reviewer. Read-only: Read, Grep, Glob in this folder only. Answer in English.

The task, as written in the plan (`PLAN.md` here is the full plan):

{ligne}

Its proof is `{preuve}`; the proof's run gave:

```
{resultat}
```

The files the task changed are in `fichiers/` (same relative paths as in the repository).

Check that the job is done correctly:
1. Does the code do everything the task says, and nothing that breaks the rest of the project (state or files
   that other code reads, resuming after a restart, existing behaviour the task does not ask to change)?
2. Does the proof really test the task, or could it pass with the task half done?
3. Silent failure paths, missing input checks at the entry points, user-facing messages that are wrong.
Quote the lines you rely on. Mark anything inferred "(inferred)".

End with exactly one last line, either `VERDICT: CONFORME` (done correctly, at most minor remarks) or
`VERDICT: NON CONFORME` followed by nothing else, after listing what must change.
"""


def relecteur_zai(prompt: Path, sortie: Path, dossier: Path) -> int:
    """La route z.ai, en lecture seule dans `dossier` ; elle écrit `sortie` (ou <sortie>.NOT-RUN.md) et son journal
    à côté. Rend son code de sortie."""
    env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
    return subprocess.run([sys.executable, str(ROUTE), str(prompt), "-o", str(sortie), "--cwd", str(dossier),
                           "--tools", "Read,Grep,Glob", "--no-web", "--timeout", "2400", "--min-chars", "800"],
                          env=env, stdin=subprocess.DEVNULL).returncode


def _resultat_preuve(preuve: str) -> str:
    noeud = avancement.NOEUD.search(preuve)
    if not noeud:
        return "(proof checked by hand: " + preuve + ")"
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", noeud[1]], cwd=RACINE,
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    return (r.stdout + r.stderr)[-3000:]


def _chemin_sur(f: str):
    """Le fichier à copier et son chemin relatif dans le dépôt, ou None s'il sort du dépôt, n'existe pas ou touche
    à un secret. Tout se juge sur le chemin résolu."""
    racine = RACINE.resolve()
    vrai = (RACINE / f).resolve()
    if not vrai.is_relative_to(racine) or not vrai.is_file():
        return None
    rel = vrai.relative_to(racine)
    if any(INTERDITS.fullmatch(p) for p in rel.parts):
        return None
    return vrai, rel


def _est_quota(texte: str) -> bool:
    """La ligne « MOTIF » de la banderole NOT-RUN et la 1re ligne du transcript (après l'en-tête « > » éventuel)."""
    lignes = texte.splitlines()
    motif = next((x for x in lignes if x.startswith("MOTIF")), "")
    debut = lignes.index(FIN_BANDEROLE) + 1 if FIN_BANDEROLE in lignes else 0
    premiere = next((x for x in lignes[debut:] if x.strip() and not x.startswith(">")), "")
    return bool(QUOTA.search(motif) or QUOTA.search(premiere))


def _archiver(cible: Path, horodatage: str) -> Path:
    """Copie <Mn>.md en <Mn>.<horodatage>.md, jamais par-dessus une archive existante (compteur sinon)."""
    for n in range(1000):
        archive = cible.with_name("%s.%s%s.md" % (cible.stem, horodatage, "-%d" % n if n else ""))
        try:
            with cible.open("rb") as src, archive.open("xb") as dst:
                shutil.copyfileobj(src, dst)
            return archive
        except FileExistsError:
            continue
    raise FileExistsError(archive)


def main(tache: str, fichiers: list, plan=None, relecteur=None, travail=None, revues=None, horodatage=None) -> int:
    """`relecteur(prompt, sortie, dossier) -> code` (relecteur_zai par défaut ; un faux dans les tests)."""
    plan = Path(plan or PLAN_DEFAUT)
    plan = plan if plan.is_absolute() else RACINE / plan
    relecteur = relecteur or relecteur_zai
    revues = Path(revues or RACINE / "docs" / "revues_plan")
    horodatage = horodatage or datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    if not plan.is_file():
        print("Plan absent : %s" % plan)
        return 2
    t = next((x for x in avancement.taches(plan.read_text(encoding="utf-8")) if x["id"] == tache), None)
    if t is None:
        print("Tâche inconnue : " + tache)
        return 2
    copies = []
    for f in fichiers:
        sur = _chemin_sur(f)
        if sur is None:
            print("Refusé ou absent : " + f)
            return 2
        copies.append(sur)
    travail = Path(travail or TRAVAIL) / ("%s.%s" % (tache, horodatage))
    travail.mkdir(parents=True, exist_ok=True)
    sortie = travail / (tache + ".md")
    with tempfile.TemporaryDirectory(prefix="revue_" + tache + "_") as d:
        d = Path(d)
        for vrai, rel in copies:
            (d / "fichiers" / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(vrai, d / "fichiers" / rel)
        shutil.copy2(plan, d / "PLAN.md")
        ligne = "| %s | %s | %s | %s |" % (t["id"], t["tache"], t["preuve"], t["statut"])
        (d / "PROMPT.md").write_text(CONSIGNE.format(ligne=ligne, preuve=t["preuve"],
                                                     resultat=_resultat_preuve(t["preuve"])), encoding="utf-8")
        rc = relecteur(d / "PROMPT.md", sortie, d)
    if rc == 0 and sortie.is_file():
        revues.mkdir(parents=True, exist_ok=True)
        cible = revues / (tache + ".md")
        tmp = revues / (tache + ".md.tmp")
        try:
            shutil.copy2(sortie, tmp)           # copie ratée : l'ancienne <Mn>.md reste telle quelle
            if cible.exists():
                _archiver(cible, horodatage)    # la précédente, gardée (copie : <Mn>.md n'est jamais absente)
            os.replace(tmp, cible)
        finally:
            tmp.unlink(missing_ok=True)
        print("Revue écrite : %s | verdict : %s | journal : %s" % (
            cible, avancement.revue(tache, revues) or "illisible", travail))
        return 0
    refus = sortie.with_name(sortie.stem + ".NOT-RUN" + sortie.suffix)
    texte = refus.read_text(encoding="utf-8", errors="replace") if refus.is_file() else ""
    if _est_quota(texte):
        print("QUOTA (z.ai) : revue non faite, réessayer plus tard ; la revue précédente reste en place (%s)"
              % refus)
        return CODE_QUOTA
    print("Relecture non produite (code %s) : la revue précédente reste en place ; voir %s" % (rc, travail))
    return rc or CODE_NON_PRODUITE


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("tache")
    ap.add_argument("fichiers", nargs="*")
    ap.add_argument("--plan", default=str(PLAN_DEFAUT))
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main(a.tache, a.fichiers, plan=a.plan))
