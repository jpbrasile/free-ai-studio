"""PLAN_DEUX_MODES M15 (propriétaire, 08/10 : « run the M15 compositing test ») : le décor exact recollé autour de ce
qui vit. Le calcul est celui du Studio (sandbox-manager/tour360_composite.py, docstring) : ce script n'en garde que
la ligne de commande, sur ce PC (Mask R-CNN sur le processeur, comme le composite v14 validé le 08/10).

  python composite_vivant.py <dossier du tour> <sortie.mp4> <groupe1.mp4> [<groupe2.mp4> ...]
  -> <sortie.mp4> (décor exact + vivants de H3, son des groupes), <sortie>_ab.mp4 (H3 | composite),
     <sortie>.json (par groupe : caps mesurés, droite, écart de la vue exacte)
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sandbox-manager"))
import tour360  # noqa: E402
import tour360_composite as tc  # noqa: E402


def main(dossier, sortie, groupes):
    dossier, sortie = Path(dossier), Path(sortie)
    etat = json.loads((dossier / "tour.json").read_text(encoding="utf-8"))
    vide = dossier / "pano_sans_personnage.png"
    pano = tc.lire_panorama(vide if vide.is_file() else dossier / "pano.png")
    # avec le personnage peint : là où aucune image de H3 ne le montre (secteur sauté à la coupe), il reste à sa place
    peint = tc.lire_panorama(dossier / "pano.png")
    params = dict(tc.parametres(etat, tour360.vivant), transitoire=tour360.TRANSITOIRE)
    try:
        rapport = tc.composer(params, pano, peint, groupes, sortie, sortie.with_name(sortie.stem + "_ab.mp4"),
                              dire=lambda t: print(t, flush=True))
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from exc
    sortie.with_suffix(".json").write_text(json.dumps(rapport, indent=1), encoding="utf-8")
    print("écrit", sortie, flush=True)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3:])
