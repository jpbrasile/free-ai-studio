"""Relecture d'une tâche du plan (scripts/revue_tache.py) avec un FAUX relecteur : aucun appel à z.ai, aucune clé."""
import importlib.util
import os
import shutil
import sys
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[1]
PLAN = "| M1 | le mode contrôle | relu à la main | fait |\n| M2 | autre | relu à la main | à faire |\n"
REVUE_OK = "# Review\n\n" + "Detail. " * 120 + "\n\nVERDICT: CONFORME\n"


def _not_run(motif, transcript, entete=""):
    """<Mn>.NOT-RUN.md comme l'écrit la route (rt_zai_glm.NOT_RUN_BANNER, puis l'en-tête éventuel et le transcript)."""
    return ("# RT NOT-RUN -- ceci n'est PAS une relecture, et ne doit etre ni replie ni committe\n\n"
            "STATUT : NOT-RUN\nMOTIF  : %s\nMODELE : glm-5.3-flash\n\n"
            "La garde a refuse ce run AVANT qu'aucun octet ne soit ecrit sous le nom juge.\n\n"
            "----- transcript brut sous cette ligne -----\n\n%s%s\n" % (motif, entete, transcript))


# Ce que la route écrit quand z.ai refuse pour quota (texte mesuré) : le motif ne dit pas 429, la 1re ligne si
REFUS_QUOTA = _not_run("an API refusal, not a review (the transcript OPENS with 'api error')",
                       "API Error: Request rejected (429) [1310][Weekly/Monthly Limit Exhausted. Your limit will reset]",
                       entete="> BASCULE DE MODELE : `glm-5.3` demande, `glm-5.3-flash` servi\n\n")


@pytest.fixture(scope="module")
def r():
    sys.path.insert(0, str(RACINE / "scripts"))
    try:
        import revue_tache
        return revue_tache
    finally:
        sys.path.remove(str(RACINE / "scripts"))


@pytest.fixture
def lieux(tmp_path):
    plan = tmp_path / "plan.md"
    plan.write_text(PLAN, encoding="utf-8")
    return {"plan": plan, "travail": tmp_path / "travail", "revues": tmp_path / "revues"}


def _relecteur(texte=REVUE_OK, rc=0, refus=None, vus=None):
    """Un faux relecteur : écrit `texte` sous le nom jugé (rc 0), ou `refus` sous <Mn>.NOT-RUN.md (rc 3)."""
    def relecteur(prompt, sortie, dossier):
        if vus is not None:
            vus.append({"prompt": prompt.read_text(encoding="utf-8"), "sortie": sortie,
                        "fichiers": sorted(str(p.relative_to(dossier)) for p in dossier.rglob("*") if p.is_file())})
        if refus is not None:
            sortie.with_name(sortie.stem + ".NOT-RUN" + sortie.suffix).write_text(refus, encoding="utf-8")
            (sortie.parent / (sortie.name + ".jsonl")).write_text("{}", encoding="utf-8")
            return rc or 3
        sortie.write_text(texte, encoding="utf-8")
        (sortie.parent / (sortie.name + ".jsonl")).write_text("{}", encoding="utf-8")   # le journal de la route
        return rc
    return relecteur


def _lancer(r, lieux, relecteur, horodatage="20261009-100000", fichiers=("scripts/avancement.py",)):
    return r.main("M1", list(fichiers), plan=lieux["plan"], relecteur=relecteur, travail=lieux["travail"],
                  revues=lieux["revues"], horodatage=horodatage)


def test_une_revue_produite_est_ecrite_et_le_journal_reste_hors_du_depot(r, lieux):
    vus = []
    assert _lancer(r, lieux, _relecteur(vus=vus)) == 0
    assert (lieux["revues"] / "M1.md").read_text(encoding="utf-8") == REVUE_OK
    assert r.avancement.revue("M1", lieux["revues"]) == "CONFORME"
    # le journal (.jsonl) reste dans le dossier de travail ; dans les revues, seule la revue
    assert [p.name for p in lieux["revues"].iterdir()] == ["M1.md"]
    assert (lieux["travail"] / "M1.20261009-100000" / "M1.md.jsonl").is_file()
    # le relecteur reçoit la tâche, le plan et une COPIE des fichiers nommés
    assert "| M1 | le mode contrôle | relu à la main | fait |" in vus[0]["prompt"]
    assert vus[0]["fichiers"] == ["PLAN.md", "PROMPT.md", str(Path("fichiers/scripts/avancement.py"))]


def test_la_revue_precedente_est_gardee(r, lieux):
    _lancer(r, lieux, _relecteur(texte=REVUE_OK.replace("Detail", "Ancienne")), horodatage="20261008-090000")
    assert _lancer(r, lieux, _relecteur(), horodatage="20261009-100000") == 0
    assert "Ancienne" in (lieux["revues"] / "M1.20261009-100000.md").read_text(encoding="utf-8")
    assert (lieux["revues"] / "M1.md").read_text(encoding="utf-8") == REVUE_OK


def test_quota_est_quota_jamais_un_echec_et_l_ancienne_revue_reste(r, lieux, capsys):
    _lancer(r, lieux, _relecteur(), horodatage="20261008-090000")
    capsys.readouterr()
    assert _lancer(r, lieux, _relecteur(refus=REFUS_QUOTA)) == r.CODE_QUOTA == 75
    dit = capsys.readouterr().out
    assert dit.startswith("QUOTA (z.ai)") and "FAIL" not in dit and "NON CONFORME" not in dit
    assert (lieux["revues"] / "M1.md").read_text(encoding="utf-8") == REVUE_OK          # intacte
    assert sorted(p.name for p in lieux["revues"].iterdir()) == ["M1.md"]                # rien de neuf au dépôt
    assert r.avancement.revue("M1", lieux["revues"]) == "CONFORME"


def test_un_autre_refus_n_est_pas_un_quota_et_l_ancienne_revue_reste(r, lieux, capsys):
    _lancer(r, lieux, _relecteur(), horodatage="20261008-090000")
    capsys.readouterr()
    rc = _lancer(r, lieux, _relecteur(refus=_not_run("120 chars, below the 800-char floor", "short")))
    assert rc == 3 and capsys.readouterr().out.startswith("Relecture non produite")
    assert (lieux["revues"] / "M1.md").read_text(encoding="utf-8") == REVUE_OK


@pytest.mark.parametrize("transcript", [
    "Short review.\nSee tour360.py:429 and the limit exhausted path; rate_limit (429) handled.",
    "tour360.py:429 is where the clip is cut.\nVERDICT: CONFORME"])
def test_une_revue_trop_courte_qui_cite_429_n_est_pas_un_quota(r, lieux, capsys, transcript):
    rc = _lancer(r, lieux, _relecteur(refus=_not_run("310 chars, below the 800-char floor", transcript)))
    assert rc == 3 and capsys.readouterr().out.startswith("Relecture non produite")


def test_quota_dans_le_motif(r, lieux, capsys):
    refus = _not_run("the CLI's result event is flagged is_error: API Error: Request rejected (429)", "")
    assert _lancer(r, lieux, _relecteur(refus=refus)) == r.CODE_QUOTA


def test_route_en_panne_sans_fichier(r, lieux):
    def panne(prompt, sortie, dossier):
        return 1
    assert _lancer(r, lieux, panne) == 1
    assert not lieux["revues"].exists()


@pytest.fixture
def depot(r, tmp_path, monkeypatch):
    """Un faux dépôt où les secrets EXISTENT (c'est le filtre qui refuse, pas l'absence), et un secret au dehors."""
    racine = tmp_path / "depot"
    for f in ("scripts/avancement.py", ".env", "secrets/cle.txt", "sandbox-manager/.env.local", "config/x",
              "sandbox-manager/Config/cles.json"):
        (racine / f).parent.mkdir(parents=True, exist_ok=True)
        (racine / f).write_text("SECRET-ICI" if "avancement" not in f else "x = 1\n", encoding="utf-8")
    dehors = tmp_path / ".local" / "share" / "opencode" / "auth.json"
    dehors.parent.mkdir(parents=True)
    dehors.write_text("SECRET-ICI", encoding="utf-8")
    monkeypatch.setattr(r, "RACINE", racine)
    return {"racine": racine, "dehors": dehors}


def _refuse(r, lieux, f):
    vus = []
    assert _lancer(r, lieux, _relecteur(vus=vus), fichiers=("scripts/avancement.py", f)) == 2
    assert vus == []                                     # le relecteur n'est même pas appelé


@pytest.mark.parametrize("interdit", [".env", "secrets/cle.txt", "sandbox-manager/.env.local", "config/x",
                                      "sandbox-manager/Config/cles.json", "scripts/../secrets/cle.txt"])
def test_env_secrets_et_config_ne_partent_jamais(r, lieux, depot, interdit):
    assert (depot["racine"] / interdit).is_file()        # il existe : c'est bien le filtre qui refuse
    _refuse(r, lieux, interdit)


def test_un_fichier_hors_du_depot_ne_part_jamais(r, lieux, depot):
    _refuse(r, lieux, "../.local/share/opencode/auth.json")                  # par ..
    _refuse(r, lieux, str(depot["dehors"]))                                  # absolu
    assert _lancer(r, lieux, _relecteur(), fichiers=("scripts/avancement.py",)) == 0   # le dépôt, lui, part


def _lien_dossier(cible, lien):
    """Lien symbolique vers un dossier ; sous Windows sans le droit, une jonction (même effet, aucun droit requis)."""
    try:
        os.symlink(cible, lien, target_is_directory=True)
    except OSError:
        if sys.platform != "win32":
            raise
        import _winapi
        _winapi.CreateJunction(str(cible), str(lien))


def test_un_lien_vers_un_secret_ne_part_jamais(r, lieux, depot):
    lien = depot["racine"] / "scripts" / "lien.txt"
    try:
        os.symlink(depot["dehors"], lien)
    except (OSError, NotImplementedError) as e:
        pytest.skip("liens symboliques non permis ici : %s" % e)
    _refuse(r, lieux, "scripts/lien.txt")            # hors du dépôt une fois résolu


def test_un_lien_de_dossier_vers_un_secret_ne_part_jamais(r, lieux, depot):
    _lien_dossier(depot["racine"] / "secrets", depot["racine"] / "docs_lien")
    _lien_dossier(depot["dehors"].parent, depot["racine"] / "scripts" / "opencode")
    assert (depot["racine"] / "docs_lien" / "cle.txt").is_file()
    _refuse(r, lieux, "docs_lien/cle.txt")                     # dans secrets/ une fois résolu
    _refuse(r, lieux, "scripts/opencode/auth.json")            # hors du dépôt une fois résolu


def test_seule_une_copie_du_depot_part_meme_par_un_detour(r, lieux, depot):
    vus = []
    assert _lancer(r, lieux, _relecteur(vus=vus), fichiers=("secrets/../scripts/avancement.py",)) == 0
    assert vus[0]["fichiers"] == ["PLAN.md", "PROMPT.md", str(Path("fichiers/scripts/avancement.py"))]


def _charger(nom):
    """Une copie neuve du module, lue avec l'environnement du moment (REVUE_ROUTE et REVUE_TRAVAIL sont lus à l'import)."""
    sys.path.insert(0, str(RACINE / "scripts"))
    try:
        spec = importlib.util.spec_from_file_location(nom, RACINE / "scripts" / "revue_tache.py")
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m
    finally:
        sys.path.remove(str(RACINE / "scripts"))


def test_revue_route_choisit_la_route(monkeypatch, tmp_path):
    monkeypatch.setenv("REVUE_ROUTE", str(tmp_path / "ma_route.py"))
    assert _charger("revue_tache_route").ROUTE == tmp_path / "ma_route.py"
    monkeypatch.delenv("REVUE_ROUTE")
    assert _charger("revue_tache_route_defaut").ROUTE.name == "rt_zai_glm.py"


def test_revue_travail_choisit_le_dossier_de_travail(monkeypatch, tmp_path, lieux):
    monkeypatch.setenv("REVUE_TRAVAIL", str(tmp_path / "ailleurs"))
    m = _charger("revue_tache_travail")
    assert m.TRAVAIL == tmp_path / "ailleurs"
    assert m.main("M1", [], plan=lieux["plan"], relecteur=_relecteur(), revues=lieux["revues"], horodatage="h") == 0
    assert (tmp_path / "ailleurs" / "M1.h" / "M1.md.jsonl").is_file()   # le journal, là où l'env le dit


def test_une_archive_n_est_jamais_ecrasee(r, lieux):
    for i in range(3):          # même horodatage trois fois : trois revues différentes, aucune perdue
        _lancer(r, lieux, _relecteur(texte=REVUE_OK.replace("Detail", "V%d" % i)), horodatage="20261009-100000")
    noms = sorted(p.name for p in lieux["revues"].iterdir())
    assert noms == ["M1.20261009-100000-1.md", "M1.20261009-100000.md", "M1.md"]
    assert "V0" in (lieux["revues"] / "M1.20261009-100000.md").read_text(encoding="utf-8")
    assert "V1" in (lieux["revues"] / "M1.20261009-100000-1.md").read_text(encoding="utf-8")
    assert "V2" in (lieux["revues"] / "M1.md").read_text(encoding="utf-8")


def test_horodatage_par_defaut_a_la_microseconde(r, lieux):
    _lancer(r, lieux, _relecteur(), horodatage=None)
    _lancer(r, lieux, _relecteur(), horodatage=None)
    archives = [p.name for p in lieux["revues"].iterdir() if p.name != "M1.md"]
    assert len(archives) == 1 and len(archives[0].split(".")[1].split("-")) == 3     # AAAAMMJJ-HHMMSS-ffffff


def test_copie_ratee_l_ancienne_revue_reste(r, lieux, monkeypatch):
    _lancer(r, lieux, _relecteur(), horodatage="20261008-090000")
    vraie = shutil.copy2

    def copie(src, dst, *a, **k):
        if str(dst).endswith(".md.tmp"):
            raise OSError("disque plein")
        return vraie(src, dst, *a, **k)
    monkeypatch.setattr(r.shutil, "copy2", copie)
    with pytest.raises(OSError):
        _lancer(r, lieux, _relecteur(texte=REVUE_OK.replace("Detail", "Neuve")))
    assert sorted(p.name for p in lieux["revues"].iterdir()) == ["M1.md"]           # ni archive, ni .tmp
    assert (lieux["revues"] / "M1.md").read_text(encoding="utf-8") == REVUE_OK


def test_plan_en_argument_et_tache_inconnue(r, lieux, tmp_path):
    autre = tmp_path / "autre_plan.md"
    autre.write_text("| M7 | une tâche d'un autre plan | relu à la main | fait |\n", encoding="utf-8")
    assert r.main("M7", [], plan=autre, relecteur=_relecteur(), travail=lieux["travail"],
                  revues=lieux["revues"], horodatage="x") == 0
    assert r.main("M1", [], plan=autre, relecteur=_relecteur(), travail=lieux["travail"],
                  revues=lieux["revues"], horodatage="y") == 2
    assert r.main("M1", [], plan=tmp_path / "absent.md", relecteur=_relecteur(), travail=lieux["travail"],
                  revues=lieux["revues"]) == 2


def test_la_consigne_n_est_plus_propre_au_tour(r):
    assert "tour" not in r.CONSIGNE.lower()


def test_avancement_refuse_fait_sans_revue_conforme(r, lieux):
    """avancement lit le dernier VERDICT de docs/revues_plan/<Mn>.md (ici le dossier de test)."""
    a = r.avancement
    assert a.revue("M1", lieux["revues"]) == ""
    lieux["revues"].mkdir()
    (lieux["revues"] / "M1.md").write_text("x\nVERDICT: NON CONFORME\n", encoding="utf-8")
    assert a.revue("M1", lieux["revues"]) == "NON CONFORME"
    (lieux["revues"] / "M1.md").write_text("VERDICT: NON CONFORME\n…\nVERDICT: CONFORME\n", encoding="utf-8")
    assert a.revue("M1", lieux["revues"]) == "CONFORME"
