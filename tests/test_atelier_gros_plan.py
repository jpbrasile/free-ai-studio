"""Le banc du gros plan (scripts/atelier/essai_gros_plan.py, 08/10) : la grille, les textes, la planche à blanc, la
mesure du fond, l'écoute du carnet Colab. Ni carte, ni chat, ni Colab."""
import importlib.util
import io
import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageFilter

RACINE = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def gp():
    spec = importlib.util.spec_from_file_location("essai_gros_plan", RACINE / "scripts" / "atelier" /
                                                  "essai_gros_plan.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _png(im) -> bytes:
    tampon = io.BytesIO()
    im.save(tampon, "PNG")
    return tampon.getvalue()


def _tour(dossier: Path, marche=True, pied=True) -> Path:
    """Un tour copié factice : la géométrie de v14 (Leila marche jusqu'à sa fin), des panoramas de bruit."""
    dossier.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(0)
    for nom in ("pano.png", "pano_arret.png", "pano_sans_personnage.png"):
        Image.fromarray(rng.integers(0, 255, (512, 1024, 3), dtype=np.uint8)).save(dossier / nom)
    (dossier / "cartes").mkdir(exist_ok=True)
    vues = ["visage_face", "visage_trois_quarts", "pied_face", "pied_trois_quarts"] if pied else [
        "visage_face", "visage_trois_quarts"]
    for k, v in enumerate(vues):
        Image.new("RGB", (64, 64), (40 * k, 80, 120)).save(dossier / "cartes" / ("perso_%s.png" % v))
    etat = {"personnage": {"fiche": "c978c4e9daaa", "pres_de": "cheminee", "marche": marche, "coupe": True,
                           "action": "slowly turning the pages of a book held in the hands",
                           "tenue": "a deep green wool gown with gold embroidery and a white linen wimple"},
            "plan": {"personnage": {"x": 2.1, "z": 4.5, "nom": "Leila", "fin": {"x": 0.288, "z": 5.346}}},
            "plan_valide": True, "mesure": {"lacet": 0.0, "hauteur": 1.6},
            "geometrie": {"fx_vue": 800.9302325581393, "hauteur": 1.6}}
    (dossier / "tour.json").write_text(json.dumps(etat), encoding="utf-8")
    return dossier


def test_grille_douze_variantes(gp, tmp_path):
    ctx = gp.lire_tour(_tour(tmp_path / "tour"))
    g = gp.variantes(ctx)
    assert len(g) == 12
    assert [v["nom"] for v in g[:3]] == ["retouche_2visages_0", "retouche_2visages_1", "retouche_2visages_2"]
    assert [v["graine"] for v in g[:3]] == [gp.tour360.GRAINE + k for k in range(3)]
    for v in g:
        # elle marche : la retouche part de pano_arret (Tour._gros_plan) ; references de la pièce vide
        assert v["source"].name == {"retouche": "pano_arret.png", "references": "pano_sans_personnage.png"}[v["mode"]]
        assert v["masque"] is (v["mode"] == "retouche")
        assert len(v["refs"]) == v["photos"] in (2, 3)
    assert sorted({(v["mode"], v["photos"]) for v in g}) == [("references", 2), ("references", 3),
                                                             ("retouche", 2), ("retouche", 3)]
    # la photo en pied du Studio : de trois-quarts d'abord
    assert g[3]["refs"][2] == (tmp_path / "tour" / "cartes" / "perso_pied_trois_quarts.png").read_bytes()


def test_grille_sans_marche_et_options(gp, tmp_path):
    ctx = gp.lire_tour(_tour(tmp_path / "tour", marche=False))
    assert ctx["place"] == {"x": 2.1, "z": 4.5, "nom": "Leila", "fin": {"x": 0.288, "z": 5.346}}
    g = gp.variantes(ctx, modes=("references",), photos=(2,), graines=(0, 5))
    assert [v["nom"] for v in g] == ["references_2visages_0", "references_2visages_5"]
    assert gp.variantes(ctx, modes=("retouche",), photos=(2,), graines=(0,))[0]["source"].name == "pano.png"
    with pytest.raises(ValueError):
        gp.variantes(gp.lire_tour(_tour(tmp_path / "sans_pied", pied=False)), photos=(3,))


def test_cap_et_cadre_du_studio(gp, tmp_path):
    ctx = gp.lire_tour(_tour(tmp_path / "tour"))
    t3 = gp.tour360
    import math
    assert ctx["cap"] == round(math.degrees(math.atan2(0.288, 5.346)), 1)
    assert ctx["boite"] == t3.boite_personne({"x": 0.288, "z": 5.346}, 1.6, 800.9302325581393)
    assert (ctx["cadre"], ctx["masque"]) == t3.cadre_gros_plan(ctx["boite"])


def test_textes_sans_prenom_ni_masque_en_references(gp, tmp_path):
    g = gp.variantes(gp.lire_tour(_tour(tmp_path / "tour")))
    for v in g:
        assert "leila" not in v["texte"].lower()
        assert ("masked area" in v["texte"]) is (v["mode"] == "retouche")
    ctx = gp.lire_tour(_tour(tmp_path / "tour"))
    ctx["tenue"] = "the gown Leila wears"
    with pytest.raises(ValueError):
        gp.variantes(ctx)


def test_demande_qwen_masque_seulement_en_retouche(gp, tmp_path):
    ctx = gp.lire_tour(_tour(tmp_path / "tour"))
    image = _png(Image.new("RGB", (gp.tour360.VUE_L, gp.tour360.VUE_H)))
    for v in gp.variantes(ctx, graines=(0,)):
        d = gp.demande_qwen(v, image, ctx["masque"])
        assert ("masque.png" in d["refs"]) is v["masque"]
        assert ("SetLatentNoiseMask" in d["classes"]) is v["masque"]
        assert len([n for n in d["refs"] if n.startswith("ref_")]) == v["photos"]
        assert d["base_poids"] == "/poids" and "recadrage" not in d


def test_fond(gp):
    rng = np.random.default_rng(1)
    net = Image.fromarray(rng.integers(0, 255, (gp.tour360.VUE_H, gp.tour360.VUE_L, 3), dtype=np.uint8))
    flou = _png(net.filter(ImageFilter.GaussianBlur(6)))
    masque = (600, 0, 744, gp.tour360.VUE_H)
    m = gp.fond(flou, flou, masque)
    assert m["ecart"] == 0 and m["nettete"] == 1.0 and len(m["bandes"]) == 2
    # une pièce redessinée nette (v15d) : le rapport de netteté s'envole
    assert gp.fond(_png(net), flou, masque)["nettete"] > 10
    # la personne au bord : une seule bande
    assert len(gp.fond(flou, flou, (0, 0, 300, gp.tour360.VUE_H))["bandes"]) == 1


def test_a_blanc_planche(gp, tmp_path):
    sortie = tmp_path / "sortie"
    r = gp.lancer(_tour(tmp_path / "tour"), sortie, a_blanc=True)
    assert r["planche"] == sortie / "planche.png"
    assert Image.open(r["planche"]).size == (3 * 448, 4 * (256 + 96))
    assert len(list(sortie.glob("*_*_[0-9].png"))) == 12
    v = json.loads((sortie / "verdicts.json").read_text(encoding="utf-8"))
    assert v["a_blanc"] is True and v["poids"] == "aucun (a blanc)" and v["session_s"] >= 0
    assert len(v["images"]) == 12 and all(i["raison"] is None for i in v["images"])
    assert v["tient"] == {"retouche_2visages": "3/3", "retouche_2visages_pied": "3/3",
                          "references_2visages": "3/3", "references_2visages_pied": "3/3"}
    for i in v["images"]:
        # l'image factice = l'entrée floue : fond intact
        assert i["reponse"] == gp.VERDICT_A_BLANC and i["fond"]["ecart"] < 1 and i["fond"]["nettete"] == 1.0
    for mode in ("retouche", "references"):
        assert Image.open(sortie / "entrees" / ("%s_entree.png" % mode)).size == (gp.tour360.VUE_L,
                                                                                  gp.tour360.VUE_H)
    assert "leila" not in (sortie / "entrees" / "references_2visages_pied_0.json").read_text(
        encoding="utf-8").lower()


def test_sans_juge_jamais_un_refus(gp, tmp_path, capsys):
    sortie = tmp_path / "sortie"
    appels = []
    gp.lancer(_tour(tmp_path / "tour"), sortie, a_blanc=True, chat=lambda *a: appels.append(a), juge=False)
    assert appels == []
    v = json.loads((sortie / "verdicts.json").read_text(encoding="utf-8"))
    assert v["juge"] is False
    # « non jugé » : tient vaut null, jamais 0/n ; aucune case ne porte de raison
    assert v["tient"] == {"retouche_2visages": None, "retouche_2visages_pied": None,
                          "references_2visages": None, "references_2visages_pied": None}
    for i in v["images"]:
        assert i["juge"] is False and i["raison"] is None and i["juge_s"] is None and i["png"]
        assert i["qwen_s"] is not None and i["fond"]["ecart"] is not None
    sortie_texte = capsys.readouterr().out
    assert sortie_texte.count(gp.NON_JUGE) == 12 and "refus" not in sortie_texte.lower()
    assert Image.open(sortie / "planche.png").size == (3 * 448, 4 * (256 + 96))


def _juge_faux(refusees):
    """Le juge du Studio, simulé : refuse les gros plans dont l'image (data URL) est dans `refusees`."""
    def chat(consigne, images):
        return json.dumps({"visages": 1, "personnes": 1, "meme": "", "gros_plan": images[0] not in refusees,
                           "entiere": ""})
    return chat


def test_juger_un_dossier_fait_sans_juge(gp, tmp_path):
    sortie = tmp_path / "sortie"
    gp.lancer(_tour(tmp_path / "tour"), sortie, a_blanc=True, juge=False)
    avant = json.loads((sortie / "verdicts.json").read_text(encoding="utf-8"))
    pngs = {p.name: p.read_bytes() for p in sortie.glob("*_*_[0-9].png")}
    # refusées : references_2visages graine 1, et les trois references_2visages_pied
    refusees = ["references_2visages_1"] + ["references_2visages_pied_%d" % k for k in range(3)]
    v = gp.juger_dossier(sortie, chat=_juge_faux([gp.tour360._data_url(pngs[n + ".png"]) for n in refusees]))
    assert v["juge"] is True
    assert v["tient"] == {"retouche_2visages": "3/3", "retouche_2visages_pied": "3/3",
                          "references_2visages": "2/3", "references_2visages_pied": "0/3"}
    lu = json.loads((sortie / "verdicts.json").read_text(encoding="utf-8"))
    assert lu["tient"] == v["tient"] and lu["juge"] is True
    for a, b in zip(avant["images"], lu["images"]):
        assert b["juge"] is True and b["juge_s"] is not None
        assert (b["raison"] is not None) == (b["nom"] in refusees)
        # ni les images ni les temps ni le fond ne changent
        for cle in ("qwen_s", "png", "fond", "graine", "nom"):
            assert a[cle] == b[cle]
    assert lu["session_s"] == avant["session_s"]
    assert {p.name: p.read_bytes() for p in sortie.glob("*_*_[0-9].png")} == pngs


def test_juger_sans_cle_arret_fichiers_intacts(gp, tmp_path, monkeypatch):
    sortie = tmp_path / "sortie"
    gp.lancer(_tour(tmp_path / "tour"), sortie, a_blanc=True, juge=False)
    verdicts, planche = (sortie / "verdicts.json").read_bytes(), (sortie / "planche.png").read_bytes()
    monkeypatch.delenv("FREE_TIER_MANAGER_KEY", raising=False)
    appels = []
    monkeypatch.setattr(gp, "chat_routeur", lambda *a: appels.append(a))
    with pytest.raises(SystemExit):
        gp.main(["--juger", str(sortie)])
    assert appels == []
    assert (sortie / "verdicts.json").read_bytes() == verdicts and (sortie / "planche.png").read_bytes() == planche


def test_grille_flou_neuf_cases_trois_lignes(gp, tmp_path):
    ctx = gp.lire_tour(_tour(tmp_path / "tour"))
    g = gp.variantes_flou(ctx)
    assert [v["nom"] for v in g] == ["references_flou_%s_%d" % (var, k) for var in gp.FLOU for k in range(3)]
    assert all(v["mode"] == "references" and v["photos"] == 2 and not v["masque"] for v in g)
    temoin, texte, recollage = g[:3], g[3:6], g[6:]
    for a, b, c in zip(temoin, texte, recollage):
        assert a["graine"] == b["graine"] == c["graine"]
        assert b["texte"] == a["texte"] + " " + gp.PHRASE_FOND and c["texte"] == a["texte"]
        assert c["depuis"] == a["nom"] and a["depuis"] is None
    assert "<image1>" in gp.PHRASE_FOND and "leila" not in " ".join(v["texte"] for v in g).lower()


def _detourer_faux(x0=420, x1=920):
    def detourer(img):
        m = np.zeros(img.shape[:2], np.float32)
        m[:, x0:x1] = 1.0
        return m
    return detourer


def test_flou_recollage_sans_second_qwen(gp, tmp_path, monkeypatch):
    appels = []
    vrai = gp.qwen_a_blanc
    monkeypatch.setattr(gp, "qwen_a_blanc", lambda *a: appels.append(a[2]["nom"]) or vrai(*a))
    sortie = tmp_path / "sortie"
    gp.lancer(_tour(tmp_path / "tour"), sortie, a_blanc=True, juge=False, flou=True, detourer=_detourer_faux())
    # Qwen 6 fois (témoin, texte) ; le recollage part de l'image du témoin
    assert appels == ["references_flou_%s_%d" % (var, k) for var in ("temoin", "texte") for k in range(3)]
    v = json.loads((sortie / "verdicts.json").read_text(encoding="utf-8"))
    assert v["tient"] == {"references_flou_temoin": None, "references_flou_texte": None,
                          "references_flou_recollage": None}
    entree = np.asarray(Image.open(sortie / "entrees" / "references_entree.png").convert("RGB"))
    for k in range(3):
        c = [i for i in v["images"] if i["nom"] == "references_flou_recollage_%d" % k][0]
        assert c["qwen_s"] is None and c["variante"] == "recollage"
        assert c["juge"] is False and c["raison"] is None
        a = np.asarray(Image.open(sortie / ("references_flou_temoin_%d.png" % k)).convert("RGB"))
        r = np.asarray(Image.open(c["png"]).convert("RGB"))
        assert (r[:, :420] == entree[:, :420]).all() and (r[:, 920:] == entree[:, 920:]).all()
        assert (r[:, 420:920] == a[:, 420:920]).all()
        # le fond hors silhouette de C est l'entrée floue elle-même ; la silhouette est celle de A, pas refaite
        assert c["fond"]["mesure"] == "hors silhouette" and c["fond"]["ecart"] == 0.0 and c["fond"]["nettete"] == 1.0
        assert c["detourage_s"] is None and c["detourage_de"] == "references_flou_temoin_%d" % k
    for i in v["images"]:
        if i["variante"] != "recollage":
            assert i["detourage_s"] is not None and i["fond"]["mesure"] == "hors silhouette"
    assert v["fond"] == "fond (hors silhouette)"
    assert Image.open(sortie / "planche.png").size == (3 * 448, 3 * (256 + 96))


def test_fond_hors_silhouette_ignore_la_personne_qui_deborde(gp):
    """Une personne nette qui déborde sur la bande gauche fixe (comme l'épaule à x≈130, 08/10) : les bandes la
    comptent, la mesure hors silhouette non."""
    L, H = gp.tour360.VUE_L, gp.tour360.VUE_H
    rng = np.random.default_rng(3)
    flou = Image.fromarray(rng.integers(0, 255, (H, L, 3), dtype=np.uint8)).filter(ImageFilter.GaussianBlur(6))
    entree_png = _png(flou)
    sortie = np.asarray(flou).copy()
    sortie[:, 100:900] = rng.integers(0, 255, (H, 800, 3), dtype=np.uint8)     # la personne, nette, de 100 à 900
    m = np.zeros((H, L), np.float32)
    m[:, 100:900] = 1.0
    masque = (350, 0, 994, H)                                               # le masque fixe de la grille 1
    bandes = gp.fond(_png(Image.fromarray(sortie)), entree_png, masque)
    hors = gp.fond_silhouette(_png(Image.fromarray(sortie)), entree_png, m)
    assert bandes["nettete"] > 5 and bandes["ecart"] > 5
    assert hors == {"ecart": 0.0, "nettete": 1.0, "mesure": "hors silhouette", "part_fond": hors["part_fond"]}
    assert 0.3 < hors["part_fond"] < 0.42
    # plus de fond à mesurer : rien d'inventé
    plein = gp.fond_silhouette(_png(Image.fromarray(sortie)), entree_png, np.ones((H, L), np.float32))
    assert plein["ecart"] is None and plein["nettete"] is None


def test_fond_silhouette_dossier_laisse_verdicts_intact(gp, tmp_path):
    sortie = tmp_path / "sortie"
    gp.lancer(_tour(tmp_path / "tour"), sortie, a_blanc=True, juge=False, modes=("references",), photos=(2,))
    verdicts = (sortie / "verdicts.json").read_bytes()
    r = gp.fond_silhouette_dossier(sortie, detourer=_detourer_faux())
    assert (sortie / "verdicts.json").read_bytes() == verdicts
    lu = json.loads((sortie / "fond_silhouette.json").read_text(encoding="utf-8"))
    assert lu == json.loads(json.dumps(r)) and len(lu["images"]) == 3
    for i in lu["images"]:
        assert i["fond"]["mesure"] == "hors silhouette" and i["fond_bandes"]["bandes"] and i["detourage_s"] >= 0


def test_flou_personne_non_detouree_rien_recolle(gp, tmp_path):
    sortie = tmp_path / "sortie"
    gp.lancer(_tour(tmp_path / "tour"), sortie, a_blanc=True, juge=False, flou=True,
              detourer=lambda img: np.zeros(img.shape[:2], np.float32))
    v = json.loads((sortie / "verdicts.json").read_text(encoding="utf-8"))
    for i in v["images"]:
        if i["variante"] == "recollage":
            assert i["raison"] == "pas de personne détourée" and i["png"] is None and i["fond"] is None
    assert not list(sortie.glob("references_flou_recollage_*.png"))
    # pas une réussite, et pas « non jugé » non plus : un échec dit tel quel
    assert v["tient"]["references_flou_recollage"] == "0/3" and v["tient"]["references_flou_temoin"] is None


def test_planche_ouverte_ailleurs_ecrite_a_cote(gp, tmp_path, monkeypatch, capsys):
    sortie = tmp_path / "sortie"
    gp.lancer(_tour(tmp_path / "tour"), sortie, a_blanc=True, juge=False, modes=("references",), photos=(2,))
    avant = (sortie / "planche.png").read_bytes()
    v = json.loads((sortie / "verdicts.json").read_text(encoding="utf-8"))
    capsys.readouterr()
    vrai = gp.os.replace

    def refuse_la_planche(src, dst):
        # la visionneuse Windows tient planche.png : Errno 22 (08/10)
        if Path(dst).name == "planche.png":
            raise OSError(22, "Invalid argument")
        return vrai(src, dst)
    monkeypatch.setattr(gp.os, "replace", refuse_la_planche)
    r = gp.juger_dossier(sortie, chat=_juge_faux([]))
    assert r["tient"] == {"references_2visages": "3/3"}
    assert (sortie / "planche.png").read_bytes() == avant                       # l'ancienne, intacte
    assert Image.open(sortie / "planche_jugee.png").size == (3 * 448, 256 + 96)
    assert not list(sortie.glob("*.tmp.png"))
    sortie_texte = capsys.readouterr().out
    assert "planche_jugee.png" in sortie_texte and "Traceback" not in sortie_texte
    assert json.loads((sortie / "verdicts.json").read_text(encoding="utf-8"))["juge"] is True and not v["juge"]


def _detections_fausses():
    """Une personne (colonnes 500-800), un livre qu'elle tient (il la touche), une chaise loin derrière, et un
    objet qui la touche mais sous le seuil de score."""
    L, H = 1344, 768

    def rect(y0, y1, x0, x1):
        m = np.zeros((H, L), np.float32)
        m[y0:y1, x0:x1] = 1.0
        return m
    return [{"label": 1, "nom": "person", "score": 0.99, "masque": rect(100, 768, 500, 800)},
            {"label": 84, "nom": "book", "score": 0.9, "masque": rect(650, 760, 790, 1000)},
            {"label": 62, "nom": "chair", "score": 0.95, "masque": rect(400, 700, 1150, 1300)},
            {"label": 47, "nom": "cup", "score": 0.3, "masque": rect(300, 360, 300, 505)}]


def test_silhouette_objets_garde_le_livre_pas_la_chaise(gp):
    m, info, zone = gp.silhouette_objets(_detections_fausses())
    assert [o["nom"] for o in info["objets"]] == ["book"] and [o["nom"] for o in info["ignores"]] == ["chair"]
    assert m[700, 950] > 0.99 and m[400, 650] > 0.99            # le livre et la personne, pleins
    assert m[550, 1220] == 0 and m[330, 350] == 0               # ni la chaise, ni la tasse sous le seuil
    assert m[400, 500 - gp.ELARGI_PX - 8] < 0.01 and m[400, 500 - 20] == 0   # bord adouci de quelques px
    assert zone[700, 950] and not zone[400, 650] and not zone[550, 1220]
    # sans personne : rien, même avec un livre
    vide, _, _ = gp.silhouette_objets([d for d in _detections_fausses() if d["nom"] != "person"])
    assert not vide.any()


def test_recoller_dossier_objet_ancienne_et_nouvelle(gp, tmp_path):
    grille = tmp_path / "gros_plan_grille_flou_essai"
    gp.lancer(_tour(tmp_path / "tour"), grille, a_blanc=True, juge=False, flou=True, detourer=_detourer_faux())
    # des témoins nets, différents de l'entrée floue : l'ancienne C (masque 420-920) a fondu le bout du livre
    rng = np.random.default_rng(5)
    for k in range(3):
        Image.fromarray(rng.integers(0, 255, (768, 1344, 3), dtype=np.uint8)).save(
            grille / ("references_flou_temoin_%d.png" % k))
    verdicts = (grille / "verdicts.json").read_bytes()
    r = gp.recoller_dossier(grille, detecter=lambda img: _detections_fausses())
    sortie = tmp_path / "gros_plan_grille_flou_objet_essai"
    assert (sortie / "planche.png").is_file() and (sortie / "recollage_objet.json").is_file()
    assert Image.open(sortie / "planche.png").size == (2 * 672, 3 * (384 + 70))
    assert (grille / "verdicts.json").read_bytes() == verdicts
    for ligne in r["lignes"]:
        assert ligne["objets"] == [{"nom": "book", "score": 0.9}] and ligne["ignores"][0]["nom"] == "chair"
        # ≈ 0 : seul le fondu du bord touche encore la zone du livre
        assert ligne["ecart_objet_nouvelle"] < 1 and ligne["ecart_objet_ancienne"] > 10
        assert ligne["part_silhouette_nouvelle"] > ligne["part_silhouette_ancienne"]
        assert ligne["part_silhouette_nouvelle"] < 0.3
        assert Path(ligne["nouvelle"]).is_file() and ligne["raison"] is None


def test_kaggle_colab_pas_encore_ecrits(gp, tmp_path):
    for ou in ("kaggle", "colab"):
        with pytest.raises(SystemExit):
            gp.lancer(_tour(tmp_path / "tour"), tmp_path / "s", ou=ou)
    with pytest.raises(ValueError):
        gp.lancer(_tour(tmp_path / "tour"), tmp_path / "s", ou="modal")


# --- L'écoute du carnet Colab : les gardes de colab_pont.Pont.refus --------------------------------------------------

@pytest.fixture
def pont():
    import sys
    sys.path.insert(0, str(RACINE / "sandbox-manager"))
    import colab_pont
    return colab_pont.Pont()


def test_ecoute_refuse_mauvaise_origine_et_faux_jeton(gp, pont):
    from websockets.exceptions import InvalidStatus
    from websockets.sync.client import connect
    with gp.Ecoute(pont) as e:
        assert e.port not in (0, 8020)
        assert "mcpProxyPort=%d" % e.port in e.adresse and pont.jeton in e.adresse
        url = "ws://127.0.0.1:%d/" % e.port
        with pytest.raises(InvalidStatus):
            connect(url + "?access_token=" + pont.jeton, origin="https://evil.example", subprotocols=["mcp"])
        assert pont.dernier_refus.startswith("origine refusée")
        with pytest.raises(InvalidStatus):
            connect(url + "?access_token=faux", origin="https://colab.research.google.com", subprotocols=["mcp"])
        assert pont.dernier_refus == "jeton refusé"
        # le bon jeton en en-tête : accepté, et Pont.servir ouvre la session (initialize)
        with connect(url, origin="https://colab.research.google.com", subprotocols=["mcp"],
                     additional_headers={"Authorization": "Bearer " + pont.jeton}) as ws:
            assert ws.subprotocol == "mcp"
            assert json.loads(ws.recv(timeout=5))["method"] == "initialize"
    # fermée en sortant
    with pytest.raises(OSError):
        connect("ws://127.0.0.1:%d/" % e.port, open_timeout=2)


def test_ecoute_jamais_8020(gp, pont):
    with pytest.raises(ValueError):
        gp.Ecoute(pont, 8020)


# --- Kaggle par /jobs du Studio : un faux /jobs, sans réseau ----------------------------------------------------------

class _FauxStudio:
    """POST /jobs, GET /jobs/{id} (en cours, puis fini avec ses artefacts), GET /artifacts/{id} ; vérifie la clé."""

    def __init__(self, cle, statut_final="succeeded", jamais_fini=False):
        import http.server
        import threading
        self.recus, self.appels, faux = [], [], self
        self.artefacts = {"a1": ("retouche.png", _png(Image.new("RGB", (1344, 768), (90, 90, 90)))),
                          "a2": ("mesures.json", json.dumps({"comfy_s": 61.0, "retouche": {
                              "poids_s": 412.5, "dessin_s": 88.1, "total_s": 520.0}, "pic_gpu_mo": {"0": 14000},
                              "pic_ram_mo": 21000}).encode()),
                          "a3": ("comfy.log", b"journal")}

        class Gestion(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _repondre(self, code, corps, genre="application/json"):
                self.send_response(code)
                self.send_header("Content-Type", genre)
                self.end_headers()
                self.wfile.write(corps)

            def _cle_ok(self):
                faux.appels.append((self.command, self.path))
                if self.headers.get("Authorization") != "Bearer " + cle:
                    self._repondre(401, b'{"detail": "Unauthorized"}')
                    return False
                return True

            def do_POST(self):
                if not self._cle_ok():
                    return
                faux.recus.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self._repondre(200, json.dumps({"id": "j1", "status": "queued"}).encode())

            def do_GET(self):
                if not self._cle_ok():
                    return
                if self.path == "/jobs/j1":
                    n = sum(1 for m, p in faux.appels if p == "/jobs/j1")
                    fiche = {"id": "j1", "status": "running"} if n < 2 or jamais_fini else {
                        "id": "j1", "status": statut_final, "error": "" if statut_final == "succeeded" else "boom",
                        "artifacts": [{"id": k, "name": v[0]} for k, v in faux.artefacts.items()]
                        if statut_final == "succeeded" else []}
                    self._repondre(200, json.dumps(fiche).encode())
                elif self.path.startswith("/artifacts/"):
                    self._repondre(200, faux.artefacts[self.path.rsplit("/", 1)[1]][1], "application/octet-stream")
                else:
                    self._repondre(404, b"{}")

        self.serveur = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Gestion)
        self.url = "http://127.0.0.1:%d" % self.serveur.server_address[1]
        threading.Thread(target=self.serveur.serve_forever, daemon=True).start()

    def fermer(self):
        self.serveur.shutdown()


def test_essai_kaggle_par_le_faux_jobs(gp, tmp_path):
    cle = "cle-de-test-0123456789"
    faux = _FauxStudio(cle)
    try:
        sortie = tmp_path / "sortie"
        r = gp.essai_kaggle(_tour(tmp_path / "tour"), sortie, gp.Studio(faux.url, cle), chat=gp.chat_a_blanc,
                            dormir=lambda s: None)
    finally:
        faux.fermer()
    (corps,) = faux.recus
    assert corps["provider"] == "kaggle" and corps["gpu"] is True and corps["internet"] is True
    assert len(corps["code"].encode()) <= gp.CODE_MAX
    compile(corps["code"], "kaggle", "exec")
    assert "--lowvram" in corps["code"] and gp.COMFY_KAGGLE in corps["code"] and "leila" not in corps["code"].lower()
    v = json.loads(r["verdicts"].read_text(encoding="utf-8"))
    assert (v["ou"], v["poids"], v["comparable"], v["statut"]) == ("kaggle", "int8", False, "succeeded")
    assert v["entrees"].startswith("reduites (jpeg q") and v["entrees"].endswith("photos 768)")
    assert (v["telechargement_s"], v["dessin_s"], v["comfy_s"], v["pic_ram_mo"]) == (412.5, 88.1, 61.0, 21000)
    (image,) = v["images"]
    assert image["nom"] == "references_2visages_0" and image["graine"] == gp.tour360.GRAINE and image["raison"] is None
    assert image["fond"]["ecart"] is not None and (sortie / "comfy.log").read_bytes() == b"journal"
    # la clé n'est écrite nulle part
    for f in sortie.rglob("*"):
        if f.is_file():
            assert cle.encode() not in f.read_bytes()


def test_essai_kaggle_echec_dit_tel_quel(gp, tmp_path):
    cle = "cle-de-test"
    faux = _FauxStudio(cle, statut_final="failed")
    try:
        r = gp.essai_kaggle(_tour(tmp_path / "tour"), tmp_path / "s", gp.Studio(faux.url, cle),
                            chat=gp.chat_a_blanc, dormir=lambda s: None)
    finally:
        faux.fermer()
    assert r["resultat"]["raison"] == "Kaggle : failed (boom)" and r["resultat"]["png"] is None


def test_cle_absente_arret_propre(gp, tmp_path, monkeypatch):
    monkeypatch.delenv("SANDBOX_MANAGER_KEY", raising=False)
    with pytest.raises(SystemExit, match="SANDBOX_MANAGER_KEY"):
        gp.essai_kaggle(_tour(tmp_path / "tour"), tmp_path / "s")
    assert not (tmp_path / "s").exists()


def test_le_code_kaggle_est_le_script_du_studio(gp):
    import video_h3
    d = gp.rq.demande(b"x", [b"y"], "texte", 11)
    code = gp.code_kaggle(d)
    ns = {}
    exec(code.split("\nimport json, os, shutil")[0], ns)        # COMMANDES et SCRIPT seulement
    assert ns["COMMANDES"] == [c.replace(video_h3.DOSSIER_COMFY, gp.COMFY_KAGGLE) for c in video_h3.COMMANDES]
    attendu = video_h3._emballer(gp.rq._SCRIPT, dict(d, comfy=gp.COMFY_KAGGLE, base_poids=gp.POIDS_KAGGLE))
    assert ns["SCRIPT"] == attendu.replace(gp._ARGS_COMFY, gp._ARGS_COMFY[:-1] + ', "--lowvram"]')


def _essai_mesures(gp, tmp_path, mesures, journal=b""):
    """Un script qui finit sans image : Kaggle « complete », mesures.json (et comfy.log) rapatriés."""
    cle = "cle-de-test"
    faux = _FauxStudio(cle)
    faux.artefacts = {"a2": ("mesures.json", json.dumps(mesures).encode()), "a3": ("comfy.log", journal)}
    try:
        return gp.essai_kaggle(_tour(tmp_path / "tour"), tmp_path / "s", gp.Studio(faux.url, cle),
                               chat=gp.chat_a_blanc, dormir=lambda s: None)
    finally:
        faux.fermer()


def test_script_en_echec_mesures_rapatriees_raison_lue(gp, tmp_path):
    r = _essai_mesures(gp, tmp_path, {"rc": 6, "stderr": "CALCUL_ECHOUE CUDA error: no kernel image is available",
                                      "pic_gpu_mo": {"0": 15800}, "pic_ram_mo": 27000, "comfy_s": 70.0,
                                      "retouche": {"poids_s": 400.0}})
    assert r["resultat"]["png"] is None
    assert r["resultat"]["raison"].startswith("Kaggle : script rc 6 : CALCUL_ECHOUE CUDA error")
    v = json.loads(r["verdicts"].read_text(encoding="utf-8"))
    assert (v["statut"], v["pic_gpu_mo"], v["pic_ram_mo"], v["telechargement_s"]) == (
        "succeeded", {"0": 15800}, 27000, 400.0)


def test_commande_en_echec_puis_comfy_log(gp, tmp_path):
    r = _essai_mesures(gp, tmp_path / "a", {"echec_commande": {"commande": "pip install -r x", "sortie": "conflit"}})
    assert r["resultat"]["raison"] == "Kaggle : « pip install -r x » a échoué : conflit"
    r = _essai_mesures(gp, tmp_path / "b", {"rc": 7, "stderr": ""}, b"... torch.OutOfMemoryError")
    assert r["resultat"]["raison"] == "Kaggle : script rc 7 : ... torch.OutOfMemoryError"


def test_l_attente_du_banc_est_bornee(gp, tmp_path):
    cle = "cle-de-test"
    faux = _FauxStudio(cle, jamais_fini=True)
    temps = iter(range(0, 10 ** 6, 600))
    try:
        r = gp.essai_kaggle(_tour(tmp_path / "tour"), tmp_path / "s", gp.Studio(faux.url, cle),
                            chat=gp.chat_a_blanc, dormir=lambda s: None, horloge=lambda: next(temps))
    finally:
        faux.fermer()
    v = json.loads(r["verdicts"].read_text(encoding="utf-8"))
    assert v["statut"] == "non terminé" and r["resultat"]["raison"].startswith("Kaggle : non terminé (pas fini après")
    # le travail n'est pas touché : aucun appel autre que POST /jobs et GET /jobs/j1
    assert {(m, p) for m, p in faux.appels} == {("POST", "/jobs"), ("GET", "/jobs/j1")}


def test_l_enveloppe_kaggle_sort_en_zero_et_garde_l_echec(gp, tmp_path):
    """L'enveloppe exécutée ici, avec une commande qui échoue : code 0, mesures.json écrit (Kaggle le rapatrie)."""
    import os
    import subprocess
    import sys
    code = "COMMANDES = %r\nSCRIPT = %r\n" %(["exit 3"], "") + gp._KAGGLE
    (tmp_path / "job.py").write_text(code, encoding="utf-8")
    sortie = tmp_path / "sortie"
    r = subprocess.run([sys.executable, str(tmp_path / "job.py")], capture_output=True, text=True,
                       env=dict(os.environ, FREE_AI_OUTPUT_DIR=str(sortie)), timeout=60)
    assert r.returncode == 0, r.stderr
    m = json.loads((sortie / "mesures.json").read_text(encoding="utf-8"))
    assert m["echec_commande"]["commande"] == "exit 3" and "commande en échec" in m["exception"]
    assert "total_s" in m and "rc" not in m
