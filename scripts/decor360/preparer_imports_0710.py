"""Les trois lieux déjà tournés (premier salon, passerelle, château) préparés pour importer_tour.py, avec Leila
(07/10). Côté hôte : rassemble meta.json, pano.png, face.png et les cartes dans <sortie>/<cas>/.

  python preparer_imports_0710.py <sortie>
"""
import json
import shutil
import sys
from pathlib import Path

R = Path("C:/Users/test/Desktop/leila_sf")
LEILA = "c978c4e9daaa"
CAS = {
    "salon": {
        "nom": "Salon au jardin (Leila, 07/10)", "piece": "the living room", "lacet": 13.11,
        "description": "A bright living room: a cream sofa and a low coffee table, a floor-to-ceiling glass wall onto "
                       "a sunny lawn, a grey armchair with a floor lamp, a tall bookshelf, a wooden door.",
        "ambiance": "Quiet room tone, a faint breeze and birdsong from the garden beyond the glass.",
        "essai": R / "interieur/blender9", "pano": R / "interieur/maquette_plan2/modal_v3/pano_L7_4096.png"},
    "passerelle": {
        "nom": "Passerelle du vaisseau (Leila, 07/10)", "piece": "the starship bridge", "lacet": 0.0,
        "description": "The bridge of a starship: a captain's chair in the middle, two control consoles in front, a "
                       "huge viewport showing stars, sliding doors at the back.",
        "ambiance": "A low steady engine hum and soft electronic beeps from the consoles.",
        "essai": R / "tours_image_gemini/passerelle/essai", "pano": R / "tours_image_gemini/passerelle/pano/pano.png",
        "musique": "instrumental ambient synth pads, slow tempo, spacious and calm"},
    "chateau": {
        "nom": "Grande salle du château (Leila, 07/10)", "piece": "the great hall of the castle", "lacet": 0.0,
        "description": "The great hall of a medieval castle: stone walls with tapestries, a huge fireplace, a long "
                       "oak banquet table with benches, a throne on a dais at the far end, torches, tall narrow "
                       "windows.",
        "ambiance": "Log fires crackle softly in the hearths; the quiet echo of a large stone hall.",
        "essai": R / "tours_face/chateau/essai", "pano": R / "tours_face/chateau/pano/pano.png",
        "musique": "instrumental medieval ambient, lute and soft recorder, slow tempo"},
}


def main(sortie):
    for cas, m in CAS.items():
        d = sortie / cas
        (d / "cartes").mkdir(parents=True, exist_ok=True)
        cartes = json.loads((m["essai"] / "cartes" / "cartes_lieu.json").read_text(encoding="utf-8"))
        for c in cartes:
            shutil.copyfile(m["essai"] / "cartes" / c["image"], d / "cartes" / (c["nom"] + ".png"))
        shutil.copyfile(m["pano"], d / "pano.png")
        shutil.copyfile(m["essai"] / "plaque.png", d / "face.png")
        meta = {k: m[k] for k in ("nom", "piece", "lacet", "description", "ambiance")}
        meta.update(cartes=[{k: c[k] for k in ("nom", "description", "azimut")} for c in cartes],
                    personnage={"fiche": LEILA}, ou="maison", source=str(m["essai"]), musique=m.get("musique"))
        (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        print(cas, len(cartes), "cartes")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
