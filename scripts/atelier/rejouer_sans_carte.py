"""Rejoue, sans rien louer, la demande H3 d'un plan déplié d'un film enregistré, puis le contrôle « chaque élément
nommé a sa carte » (controle_h3, §3 bis) dessus.

    python scripts/atelier/rejouer_sans_carte.py tests/fixtures/maitre_d151.json [plan=1]

(un fichier {fiches, plans} dont les plans portent `image_depart` : le travail maître enregistré de d151)

La demande est fabriquée par le vrai video_h3.preparer, avec le payload que fait la route du dépliage (app.py,
/video-h3/maitre/{jid}/deplier) quand le plan nomme une fiche : mode « references », l'image de départ en
depart_reference, les fiches nommées. Deux écarts au vrai dépliage, dits ici : l'image de départ est celle du
découpage (`image_depart`, config/h3-departs), pas l'image du maître ; le texte est celui du plan, sans le
développement par le chat (`developper: false`). Les fiches et l'image sont COPIÉES dans un dossier temporaire
(FREE_AI_CONFIG_DIR) : preparer n'écrit rien dans config/.
"""
import base64
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

RACINE = Path(__file__).resolve().parents[2]


def main(argv):
    film = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    film = film.get("film", film)
    k = int(argv[1]) - 1 if len(argv) > 1 else 0
    plan = film["plans"][k]
    config = RACINE / "config"
    tmp = Path(tempfile.mkdtemp(prefix="sans_carte_"))
    try:
        for f in film.get("fiches") or []:
            shutil.copytree(config / "h3-fiches" / f["id"], tmp / "h3-fiches" / f["id"])
        os.environ["FREE_AI_CONFIG_DIR"] = str(tmp)
        sys.path.insert(0, str(RACINE / "sandbox-manager"))
        import controle_h3
        import video_h3
        depart = next((config / "h3-departs").glob(plan["image_depart"] + ".*")).read_bytes()
        noms = [f["nom"] for f in film.get("fiches") or []]
        nommees = [f["id"] for f in film.get("fiches") or [] if video_h3.nomme_la_fiche(plan, f["nom"])]
        payload = dict(mode="references", images=[], depart_reference=base64.b64encode(depart).decode(),
                       fiches=nommees, fiche=None, visages_seuls=False,
                       image_paroles=plan["image_paroles"].rstrip() + " " + video_h3.PERSONNE_D_AUTRE,
                       ambiance=plan.get("ambiance", ""), camera=plan.get("camera"),
                       definition=(film.get("reglages") or film.get("commun") or {}).get("definition") or "480p",
                       longueur=plan.get("longueur") or video_h3.LONGUEUR_PAR_DEFAUT)
        demande = video_h3.preparer(payload)["demande"]
        elements = controle_h3.elements_du_plan(plan, noms)
        print("film %s, plan %d, fiches nommées %s" % (film.get("id", "?")[:6], k + 1, nommees))
        print("éléments :", json.dumps(elements, ensure_ascii=False))
        noeud = next(n for n in demande["graphe"].values() if n.get("class_type") == controle_h3.NOEUD_REFS)
        print("invite envoyée :\n" + noeud["inputs"]["prompt"] + "\n")
        fautes = controle_h3.controler(demande, noms, elements=elements)
        for f in fautes:
            print("%-11s %-6s %s" % (f["niveau"], f["regle"], f["quoi"]))
        compte = {}
        for f in fautes:
            compte[(f["regle"], f["niveau"])] = compte.get((f["regle"], f["niveau"]), 0) + 1
        print("compte par règle :", ", ".join("%s %s = %d" % (r, n, c) for (r, n), c in sorted(compte.items())))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(sys.argv[1:])
