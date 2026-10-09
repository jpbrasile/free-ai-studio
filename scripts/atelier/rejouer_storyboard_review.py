"""storyboard_review, à blanc : relit le découpage des 16 films jugés, plan par plan, et dit les issues et les
avertissements qu'il aurait levés, SANS rien bloquer (conception : docs/atelier/STORYBOARD_REVIEW.md, décision c9 du
09/10, après W2). Rien n'est loué, rien n'est envoyé à H3, rien n'est écrit dans config/.

    python scripts/atelier/rejouer_storyboard_review.py [--vivant config/h3-films-auto] [--developper N]
        [--sortie rapport.json]

Entrées : tests/fixtures/films_auto_plans.json (plans + noms des fiches) et tests/fixtures/films_auto_juges.json
(journaux et verdicts du juge, mêmes identifiants). La fixture ne garde des éléments que leur nom ; `--vivant` (lu,
jamais écrit) y ajoute, pour un plan dont le texte est le même, `debut` / `mouvement` / `fin`, la caméra, l'ambiance,
la longueur, l'enchaînement, et les identifiants des fiches (sans eux, les photos des fiches ne partent pas).

Par plan : la demande que le dépliage fabriquerait (app.py, /video-h3/maitre/{jid}/deplier : mode « references » si
le plan nomme une fiche et ne finit pas sur une suite, sinon « premiere » / « premiere_derniere »), faite par le vrai
video_h3.preparer, puis controle_h3.controler(demande, noms, elements=elements_du_plan(plan, noms)).
- issues : les fautes des règles bloquantes (controle_h3.REGLES_BLOQUANTES) et §3 bis « sans carte » (le seul cas
  rejoué que STORYBOARD_REVIEW.md compte bloquant) ; ICI, dites seulement.
- warnings : toute autre faute (controle_h3.a_brancher) et les écarts connus.
Le critère : un plan que le juge a accepté (dernier verdict « ok » de son clip) n'a aucune issue.

Écarts au vrai dépliage, dits dans le rapport : l'image de départ est une image grise à la définition du film
(l'image du maître n'est pas dans config/) ; aucune correction de texte (`corrections`) ; aucune retouche.
`--developper N` : le texte de chaque plan est d'abord développé par le chat du Studio (comme `developper` du
dépliage), N appels au plus, SANS image de départ (même raison) : c'est le seul appel à un modèle, gratuit
(video_h3.MODELE_JUGE par le routeur à SANDBOX_ROUTEUR_URL, clé interne lue dans FREE_TIER_MANAGER_KEY, jamais
affichée ; l'une des deux absente : rien n'est lancé, code 2). Sans
`--developper`, aucun appel : le texte part tel que le découpage l'a écrit.
"""
import argparse
import base64
import io
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.request
from pathlib import Path

RACINE = Path(__file__).resolve().parents[2]
PLANS = RACINE / "tests" / "fixtures" / "films_auto_plans.json"
JUGES = RACINE / "tests" / "fixtures" / "films_auto_juges.json"
ISSUES_EN_PLUS = frozenset({"sans_carte"})        # STORYBOARD_REVIEW.md : §3 bis, d151 plan 1 (« lantern »)
ETAPES_CLIP = ("clip", "clip_rejoue")
REDEMANDES_DEVELOPPE = 2                           # comme app._developper_plan : une seconde demande dit pourquoi
ECARTS = ["image de départ grise (l'image du maître n'est pas dans config/)",
          "texte du découpage, sans les corrections du dépliage ni la retouche du départ"]


def verdicts_du_juge(juge: dict) -> dict:
    """{numéro du plan : "ok" | "defaut"} : le dernier verdict d'un clip de ce plan dans le journal du film."""
    sortie = {}
    for x in sorted(juge.get("journal") or [], key=lambda x: x.get("le") or 0):
        if x.get("etape") in ETAPES_CLIP and x.get("plan") and x.get("verdict"):
            sortie[int(x["plan"])] = x["verdict"]
    return sortie


def completer(film: dict, vivant) -> tuple:
    """(plans, fiches [{id?, nom}]) : les plans de la fixture, complétés par le film vivant plan par plan quand le
    texte est le même (un plan au texte changé garde la fixture seule, `complet: False`)."""
    vplans = (vivant or {}).get("plans") or []
    plans = []
    for k, p in enumerate(film.get("plans") or []):
        v = vplans[k] if k < len(vplans) else {}
        if v.get("image_paroles") == p.get("image_paroles"):
            plans.append(dict(v, complet=True))
        else:
            plans.append(dict(p, complet=False))
    fiches = [f for f in (vivant or {}).get("fiches") or [] if isinstance(f, dict) and f.get("id")]
    if not fiches:
        fiches = [{"nom": f.get("nom")} for f in film.get("fiches") or [] if f.get("nom")]
    return plans, fiches


def classer(fautes: list, controle_h3) -> dict:
    """{issues, warnings} : bloquantes + ISSUES_EN_PLUS d'un côté, tout le reste de l'autre. Chaque issue porte
    `bloque` : sa règle est dans le jeu bloquant ACTUEL (controle_h3.REGLES_BLOQUANTES), donc ce plan partirait en
    409 aujourd'hui ; False = issue seulement pour storyboard_review (ISSUES_EN_PLUS, pas encore branchée)."""
    est_issue = [f.get("niveau") == controle_h3.FAUTE
                 and (f.get("cle") in controle_h3.REGLES_BLOQUANTES or f.get("cle") in ISSUES_EN_PLUS) for f in fautes]
    return {"issues": [dict(f, bloque=f.get("cle") in controle_h3.REGLES_BLOQUANTES)
                       for f, i in zip(fautes, est_issue) if i],
            "warnings": [f for f, i in zip(fautes, est_issue) if not i]}


def image_grise(definition: str, video_h3) -> str:
    from PIL import Image
    tampon = io.BytesIO()
    Image.new("RGB", video_h3.DEFINITIONS[definition], (128, 128, 128)).save(tampon, "PNG")
    return base64.b64encode(tampon.getvalue()).decode()


def payload_du_plan(plans: list, k: int, texte: str, fiches: list, depart: str, definition: str, video_h3) -> dict:
    """Le payload que /deplier passe à video_h3.preparer pour le plan k (sans retouche ni correction)."""
    p = plans[k]
    suite_apres = k + 1 < len(plans) and plans[k + 1].get("enchainement") == "suite"
    payload = dict(mode="premiere_derniere" if suite_apres else "premiere",
                   images=[depart, depart] if suite_apres else [depart],
                   image_paroles=texte.rstrip() + " " + video_h3.PERSONNE_D_AUTRE,
                   ambiance=p.get("ambiance", ""), camera=p.get("camera"), definition=definition,
                   longueur=p.get("longueur") or video_h3.LONGUEUR_PAR_DEFAUT)
    nommees = [f["id"] for f in fiches if f.get("id") and video_h3.nomme_la_fiche(p, f["nom"])]
    if not suite_apres and nommees:
        nb_photos, visages_seuls = video_h3.photos_avec_depart(nommees)
        if 0 < nb_photos < video_h3.MODES["references"]["images_max"]:
            payload.update(mode="references", images=[], depart_reference=depart, visages_seuls=visages_seuls,
                           fiches=nommees, fiche=None)
    return payload


def noms_et_objets(fiches: list, original: str, video_h3) -> tuple:
    """(noms, objets) comme app._developper_plan (W2b) : les fiches dont le nom est dans le texte d'origine en mot
    entier, personnes d'un côté, objets / poses / décors de l'autre (video_h3.fiche_est_objet sur la fiche lue).
    Une fiche illisible est sautée ; une fiche de la fixture seule (sans identifiant) est prise telle quelle."""
    noms, objets = [], []
    for f in fiches or []:
        try:
            fiche = video_h3.fiche_lire(f["id"]) if f.get("id") else f
        except ValueError:
            continue
        nom = fiche.get("nom") or ""
        if nom and re.search(r"(?<!\w)" + re.escape(nom) + r"(?!\w)", original):
            (objets if video_h3.fiche_est_objet(fiche) else noms).append(nom)
    return noms, objets


def developper(plan: dict, fiches: list, chat, video_h3, essais: int = REDEMANDES_DEVELOPPE) -> tuple:
    """(texte, note, appels) : comme app._developper_plan, sans image de départ ; le texte d'origine si le chat
    refuse ou que le texte ne tient pas (video_h3.lire_developpe : noms des fiches ET du tableau `elements` gardés
    mot pour mot, W2b). `essais` appels au plus."""
    original = str(plan.get("image_paroles") or "")
    noms, objets = noms_et_objets(fiches, original, video_h3)
    duree = (plan.get("longueur") or video_h3.LONGUEUR_PAR_DEFAUT) / video_h3.IMAGES_PAR_SECONDE
    consigne, pourquoi, appels = video_h3.consigne_developpe(plan, noms, duree, objets), "", 0
    for _ in range(min(essais, REDEMANDES_DEVELOPPE)):
        appels += 1
        try:
            texte = video_h3.lire_developpe(chat(consigne + (("\n\nYour previous answer was refused: " + pourquoi)
                                                             if pourquoi else "")), original, noms + objets,
                                            video_h3.noms_des_elements(plan))
            return texte, "%d mots" % len(texte.split()), appels
        except (OSError, ValueError) as exc:
            pourquoi = str(exc)[:200]
    return original, "texte d'origine : " + pourquoi, appels


_ARTICLE = re.compile(r"^(?:the|an?|les?|la|une?|des)\s+|^l['’]\s*", re.I)


def _present(nom: str, texte: str) -> bool:
    """Le nom (sans son article) en mot entier, pluriel simple -s / -es permis, casse ignorée."""
    return bool(re.search(r"(?<!\w)" + re.escape(nom) + r"(?:e?s)?(?!\w)", texte, re.I))


def noms_perdus(plan: dict, fiches: list, developpe: str) -> dict:
    """Les noms référencés (fiches + éléments du plan) présents dans le texte d'origine et absents du texte
    développé (décision du propriétaire du 09/10 : un nom référencé s'écrit mot pour mot, jamais par un alias).
    {perdus: [nom], remplaces: [(nom, forme gardée)]} : « remplacé » quand seul le dernier mot du nom reste
    (« the large lantern » -> « lantern ») ; un vrai synonyme (« the lamp ») ne se voit que comme perdu."""
    original = str(plan.get("image_paroles") or "")
    noms = list(dict.fromkeys(_ARTICLE.sub("", " ".join(str(n).split())).strip()
                              for n in list(fiches) + [(e or {}).get("nom") for e in plan.get("elements") or []
                                                       if isinstance(e, dict)] if n))
    perdus, remplaces = [], []
    for nom in noms:
        if not nom or not _present(nom, original) or _present(nom, developpe):
            continue
        tete = nom.split()[-1]
        if len(nom.split()) > 1 and _present(tete, developpe):
            remplaces.append((nom, tete))
        else:
            perdus.append(nom)
    return {"perdus": perdus, "remplaces": remplaces}


def chat_du_routeur(consigne: str) -> str:
    """Le chat gratuit du Studio (routeur, video_h3.MODELE_JUGE), sans image ; la clé interne vient de
    l'environnement (FREE_TIER_MANAGER_KEY) et n'est jamais affichée."""
    cle = os.environ.get("FREE_TIER_MANAGER_KEY", "").strip()
    url = os.environ.get("SANDBOX_ROUTEUR_URL", "").rstrip("/")
    if not cle or not url:
        raise OSError("FREE_TIER_MANAGER_KEY ou SANDBOX_ROUTEUR_URL absent : aucun appel")
    import video_h3
    corps = json.dumps({"model": video_h3.MODELE_JUGE, "stream": False,
                        "messages": [{"role": "user", "content": consigne}]}).encode()
    req = urllib.request.Request(url + "/v1/chat/completions", data=corps, headers={
        "Authorization": "Bearer " + cle, "X-Studio-Interne": "1", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        d = json.loads(r.read().decode("utf-8"))
    choix = (d.get("choices") or [{}])[0]
    if str(choix.get("finish_reason") or "").startswith("content_filter"):
        raise OSError("refus du filtre du modèle")
    return (choix.get("message") or {}).get("content") or ""


def appels_estimes(films: dict, developper_max: int, juges=None) -> dict:
    """{plans, au_moins, au_plus} : un appel par plan développé, deux s'il est refusé (REDEMANDES_DEVELOPPE) ;
    `juges` donné : les plans acceptés par le juge seulement (`--seulement-ok`)."""
    if juges is None:
        n = sum(len(f.get("plans") or []) for f in films.values())
    else:
        n = sum(1 for fid, f in films.items() for k in range(len(f.get("plans") or []))
                if verdicts_du_juge(juges.get(fid) or {}).get(k + 1) == "ok")
    m = min(n, developper_max) if developper_max else 0
    return {"plans": n, "au_moins": m, "au_plus": min(m * REDEMANDES_DEVELOPPE, developper_max)}


def relire_film(fid: str, film: dict, juge: dict, vivant, modules, chat=None, budget=None,
                seulement_ok=False) -> dict:
    """Le rapport d'un film : par plan, la demande refaite, ses issues et ses avertissements, le verdict du juge.
    `modules` : (video_h3, controle_h3) ; `chat` : None = aucun développement ; `budget` : [appels restants] ;
    `seulement_ok` : les plans acceptés par le juge seulement (le critère « aucun faux blocage »)."""
    video_h3, controle_h3 = modules
    plans, fiches = completer(film, vivant)
    noms = [f["nom"] for f in fiches if f.get("nom")]
    definition = ((juge.get("reglages") or {}).get("definition") or (vivant or {}).get("reglages", {})
                  .get("definition") or "480p")
    verdicts = verdicts_du_juge(juge)
    depart = image_grise(definition, video_h3)
    sortie = {"id": fid, "titre": juge.get("titre"), "statut": juge.get("statut"), "plans": [], "appels": 0}
    for k, p in enumerate(plans):
        ligne = {"plan": k + 1, "juge": verdicts.get(k + 1, "non tourné"), "complet": p.get("complet", False)}
        if seulement_ok and ligne["juge"] != "ok":
            continue
        texte = p.get("image_paroles") or ""
        if chat is not None and (budget is None or budget[0] > 0):
            texte, ligne["developpe"], appels = developper(
                p, fiches, chat, video_h3, REDEMANDES_DEVELOPPE if budget is None else budget[0])
            ligne["texte_developpe"] = texte          # le texte d'origine si le développement n'a pas tenu
            ligne["noms"] = noms_perdus(p, noms, texte)
            sortie["appels"] += appels
            if budget is not None:
                budget[0] -= appels
        try:
            payload = payload_du_plan(plans, k, texte, fiches, depart, definition, video_h3)
            ligne["mode"] = payload["mode"]
            demande = video_h3.preparer(payload)["demande"]
        except (ValueError, KeyError) as exc:
            ligne.update(issues=[], warnings=[], refuse_par_preparer=str(exc)[:300])
            sortie["plans"].append(ligne)
            continue
        fautes = controle_h3.controler(demande, noms, elements=controle_h3.elements_du_plan(p, noms))
        ligne.update(classer(fautes, controle_h3))
        sortie["plans"].append(ligne)
    sortie["issues"] = sum(len(x["issues"]) for x in sortie["plans"])
    sortie["warnings"] = sum(len(x["warnings"]) for x in sortie["plans"])
    # plans acceptés par le juge avec une issue : ils seraient bloqués si leur règle bloquait (ex-« faux_blocages »)
    sortie["bloquerait_si_la_regle_bloquait"] = [x["plan"] for x in sortie["plans"]
                                                 if x["juge"] == "ok" and x["issues"]]
    # ceux qui partiraient en 409 AUJOURD'HUI (jeu bloquant actuel), sans attendre storyboard_review
    sortie["faux_blocages_actuels"] = [x["plan"] for x in sortie["plans"] if x["juge"] == "ok"
                                       and any(f.get("bloque") for f in x["issues"])]
    return sortie


def config_temporaire(films_vivants: dict, config: Path) -> Path:
    """Les fiches des films copiées dans un dossier temporaire (FREE_AI_CONFIG_DIR) : preparer n'écrit rien dans
    config/."""
    tmp = Path(tempfile.mkdtemp(prefix="storyboard_review_"))
    for v in films_vivants.values():
        for f in (v or {}).get("fiches") or []:
            src = config / "h3-fiches" / str((f or {}).get("id") or "")
            if isinstance(f, dict) and f.get("id") and src.is_dir() and not (tmp / "h3-fiches" / f["id"]).exists():
                shutil.copytree(src, tmp / "h3-fiches" / f["id"])
    return tmp


def charger_modules():
    sys.path.insert(0, str(RACINE / "sandbox-manager"))
    import controle_h3
    import video_h3
    return video_h3, controle_h3


def texte_du_rapport(rapports: list, estimes: dict) -> str:
    lignes = ["storyboard_review à blanc : %d films, %d plans ; appels au chat : %d (estimés %d à %d)"
              % (len(rapports), estimes["plans"], sum(r["appels"] for r in rapports), estimes["au_moins"],
                 estimes["au_plus"]),
              "écarts au vrai dépliage : " + " ; ".join(ECARTS)]
    for r in rapports:
        # un rapport d'avant le renommage porte encore « faux_blocages »
        si_bloquait = r.get("bloquerait_si_la_regle_bloquait", r.get("faux_blocages"))
        lignes.append("\n%s « %s » (%s) : %d issue(s), %d avertissement(s), bloquerait si la règle bloquait : %s, "
                      "dont bloqués aujourd'hui (jeu actuel) : %s"
                      % (r["id"][:6], r.get("titre") or "?", r.get("statut") or "?", r["issues"], r["warnings"],
                         si_bloquait or "aucun", r.get("faux_blocages_actuels") or "aucun"))
        for x in r["plans"]:
            lignes.append("  plan %d [%s, juge %s%s]" % (x["plan"], x.get("mode", "?"), x["juge"],
                                                        "" if x["complet"] else ", fixture seule"))
            if "noms" in x:
                n = x["noms"]
                lignes.append("    noms perdus : %s ; remplacés (tête gardée) : %s ; développé : %s" % (
                    ", ".join(n["perdus"]) or "aucun",
                    ", ".join("%s -> %s" % (a, b) for a, b in n["remplaces"]) or "aucun", x.get("developpe")))
            if x.get("refuse_par_preparer"):
                lignes.append("    preparer refuse : " + x["refuse_par_preparer"])
            for f in x["issues"]:
                lignes.append("    ISSUE   %-7s %s" % (f["regle"], f["quoi"]))
                lignes.append("            bloquerait aujourd'hui : %s%s" % (
                    "OUI (%s dans REGLES_BLOQUANTES)" % f.get("cle") if f.get("bloque")
                    else "non (%s hors du jeu bloquant actuel)" % f.get("cle"),
                    " -> FAUX BLOCAGE (plan accepté par le juge)" if f.get("bloque") and x["juge"] == "ok" else ""))
            for f in x["warnings"]:
                lignes.append("    avert.  %-7s %s" % (f["regle"], f["quoi"]))
    return "\n".join(lignes)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--plans", default=str(PLANS))
    ap.add_argument("--juges", default=str(JUGES))
    ap.add_argument("--vivant", default=None, help="dossier des films vivants (config/h3-films-auto), lu seulement")
    ap.add_argument("--developper", type=int, default=0, help="plans développés par le chat, au plus (0 = aucun appel)")
    ap.add_argument("--estimer", action="store_true", help="dire le nombre d'appels et s'arrêter")
    ap.add_argument("--seulement-ok", action="store_true", help="les plans acceptés par le juge seulement")
    ap.add_argument("--sortie", default=None, help="le rapport en JSON")
    a = ap.parse_args(argv)
    films = json.loads(Path(a.plans).read_text(encoding="utf-8"))["films"]
    juges = json.loads(Path(a.juges).read_text(encoding="utf-8"))
    estimes = appels_estimes(films, a.developper, juges if a.seulement_ok else None)
    if a.estimer:
        print(json.dumps(estimes))
        return 0
    if a.developper and not (os.environ.get("FREE_TIER_MANAGER_KEY", "").strip()
                             and os.environ.get("SANDBOX_ROUTEUR_URL", "").strip()):
        print("--developper demande FREE_TIER_MANAGER_KEY et SANDBOX_ROUTEUR_URL : rien n'est lancé")
        return 2
    vivants = {}
    if a.vivant:
        for fid in films:
            f = Path(a.vivant) / (fid + ".json")
            vivants[fid] = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None
    tmp = config_temporaire(vivants, RACINE / "config")
    try:
        os.environ["FREE_AI_CONFIG_DIR"] = str(tmp)
        modules = charger_modules()
        budget = [a.developper]
        chat = chat_du_routeur if a.developper else None
        rapports = [relire_film(fid, films[fid], juges.get(fid) or {}, vivants.get(fid), modules, chat, budget,
                                a.seulement_ok)
                    for fid in films]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(texte_du_rapport(rapports, estimes))
    if a.sortie:
        Path(a.sortie).write_text(json.dumps({"estimes": estimes, "ecarts": ECARTS, "films": rapports},
                                             ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
