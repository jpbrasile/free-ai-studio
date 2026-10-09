"""Provenance d'un clip (sandbox-manager/provenance.py) : empreintes, clé, fiche, contrôle d'une suite."""
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[1]
HASHING_QFLOW = RACINE.parent / "dsh3" / "qflow" / "qflow" / "hashing.py"


@pytest.fixture(scope="module")
def p():
    sys.path.insert(0, str(RACINE / "sandbox-manager"))
    try:
        import provenance
        return provenance
    finally:
        sys.path.remove(str(RACINE / "sandbox-manager"))


def _fichier(tmp_path, nom, octets):
    f = tmp_path / nom
    f.write_bytes(octets)
    return f


def test_empreinte_ne_depend_ni_de_l_ordre_ni_des_espaces(p):
    assert p.empreinte({"b": 1, "a": "é"}) == p.empreinte({"a": "é", "b": 1})
    assert p.canonique({"b": 1, "a": "é"}) == '{"a":"é","b":1}'.encode("utf-8")
    assert p.empreinte({"a": 1}) != p.empreinte({"a": 2})


@pytest.mark.skipif(not HASHING_QFLOW.exists(), reason="dsh3/qflow absent de ce poste")
def test_meme_convention_que_qflow(p):
    spec = importlib.util.spec_from_file_location("hashing_qflow", HASHING_QFLOW)
    q = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(q)
    obj = {"z": [1, 2, {"y": "ü"}], "a": None}
    assert p.canonique(obj) == q.canonique(obj)
    assert p.empreinte(obj) == q.sha_obj(obj)


def test_empreinte_fichier(p, tmp_path):
    f = _fichier(tmp_path, "x.png", b"abc")
    assert p.empreinte_fichier(f) == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


def test_cle_etape_change_avec_chaque_partie(p):
    base = p.cle_etape("clip_h3", {"a.png": "1"}, {"graine": 11}, 1)
    assert base == p.cle_etape("clip_h3", {"a.png": "1"}, {"graine": 11}, 1)
    assert len({base,
                p.cle_etape("autre", {"a.png": "1"}, {"graine": 11}, 1),
                p.cle_etape("clip_h3", {"a.png": "2"}, {"graine": 11}, 1),
                p.cle_etape("clip_h3", {"a.png": "1"}, {"graine": 12}, 1),
                p.cle_etape("clip_h3", {"a.png": "1"}, {"graine": 11}, 2)}) == 5


def test_fiche_provenance(p, tmp_path):
    a = _fichier(tmp_path, "a.png", b"abc")
    g = {"10": {"class_type": "MiniMaxH3ImageToVideo", "inputs": {}}}
    f = p.fiche_provenance(g, "<Subject 1> walks.", {"Picture 1": str(a)}, {"longueur": 124, "graine": 11})
    assert set(f) == {"graphe", "invite", "entrees", "reglages", "cle", "cree_le"}
    assert f["entrees"] == {"Picture 1": p.empreinte_fichier(a)}
    # cree_le n'entre pas dans la clé ; une entrée changée la change.
    assert f["cle"] == p.fiche_provenance(g, "<Subject 1> walks.", {"Picture 1": str(a)},
                                          {"longueur": 124, "graine": 11})["cle"]
    a.write_bytes(b"abd")
    assert f["cle"] != p.fiche_provenance(g, "<Subject 1> walks.", {"Picture 1": str(a)},
                                          {"longueur": 124, "graine": 11})["cle"]


def test_empreinte_octets_egale_celle_du_fichier(p, tmp_path):
    octets = bytes(range(256)) * 5000  # plus d'un bloc de lecture (1 Mio)
    assert p.empreinte_octets(octets) == p.empreinte_fichier(_fichier(tmp_path, "x.png", octets))
    assert p.empreinte_octets(b"") == p.empreinte_fichier(_fichier(tmp_path, "vide.png", b""))


def test_fiche_depuis_empreintes_egale_fiche_depuis_fichiers(p, tmp_path):
    """W3 : le Studio reçoit les images en base64 et ne les écrit pas ; la fiche faite de leurs empreintes est celle
    qu'auraient donnée des fichiers des mêmes octets, chemins et empreintes mêlés compris."""
    a = _fichier(tmp_path, "a.png", b"abc")
    b = _fichier(tmp_path, "b.png", b"def")
    g, invite, reglages = {"10": {}}, "an invite", {"longueur": 124}
    par_fichiers = p.fiche_provenance(g, invite, {"Picture 1": str(a), "Picture 2": str(b)}, reglages)
    par_empreintes = p.fiche_provenance(g, invite, {}, reglages, empreintes={
        "Picture 1": p.empreinte_octets(b"abc"), "Picture 2": p.empreinte_octets(b"def")})
    meles = p.fiche_provenance(g, invite, {"Picture 1": str(a)}, reglages,
                               empreintes={"Picture 2": p.empreinte_octets(b"def")})
    for f in (par_empreintes, meles):
        assert {k: v for k, v in f.items() if k != "cree_le"} == {
            k: v for k, v in par_fichiers.items() if k != "cree_le"}


def test_empreintes_douteuses_refusees(p, tmp_path):
    a = _fichier(tmp_path, "a.png", b"abc")
    with pytest.raises(ValueError, match="deux fois"):
        p.fiche_provenance({}, "", {"Picture 1": str(a)}, {}, empreintes={"Picture 1": p.empreinte_octets(b"abc")})
    for douteuse in ("YWJj", "ABC" * 21 + "D", p.empreinte_octets(b"abc").upper(), None):
        with pytest.raises(ValueError, match="sha256"):
            p.fiche_provenance({}, "", {}, {}, empreintes={"Picture 1": douteuse})


def test_latent_sortie_dans_la_fiche_hors_de_la_cle(p):
    sans = p.fiche_provenance({}, "x", {}, {"longueur": 124})
    avec = p.fiche_provenance({}, "x", {}, {"longueur": 124}, latent_sortie="L1")
    assert "latent_sortie" not in sans and avec["latent_sortie"] == "L1"
    assert avec["cle"] == sans["cle"]


def test_verifier_suite_sur_fiches_faites_d_empreintes(p, tmp_path):
    """Les deux règles de départ, avec des fiches faites comme le branchement W3 : empreintes, latent_sortie."""
    src = _clip(p, tmp_path, "s.mp4", 124, 100.0)
    cible = tmp_path / "c.mp4"
    sortie = p.lire_fiche(src)["sortie"]
    fiche = p.fiche_provenance({}, "x", {}, {"longueur": 141},
                               empreintes={"source": sortie, "raccord.mp4": p.empreinte_octets(b"r")})
    p.ecrire_fiche(cible, dict(fiche, cree_le=200.0))
    assert p.verifier_suite(src, cible) == []
    fiche = p.fiche_provenance({}, "x", {}, {"longueur": 141}, empreintes={"source": p.empreinte_octets(b"autre")})
    p.ecrire_fiche(cible, dict(fiche, cree_le=200.0))
    assert p.verifier_suite(src, cible) == ["la cible ne part pas de cette source"]
    # groupe de tour : latent gardé écrit par fiche_provenance, repris par la suivante sous latent_avant
    latent = p.empreinte_octets(b"latent du groupe 1")
    g1, g2 = tmp_path / "g1.mp4", tmp_path / "g2.mp4"
    f1 = p.fiche_provenance({}, "x", {}, {"groupe": True, "longueur": 243, "longueurs": [124, 141]},
                            latent_sortie=latent)
    p.ecrire_fiche(g1, dict(f1, cree_le=100.0))
    f2 = p.fiche_provenance({}, "x", {}, {"groupe": True, "longueur": 119, "longueurs": [141]},
                            empreintes={"latent_avant": latent})
    p.ecrire_fiche(g2, dict(f2, cree_le=200.0))
    assert p.verifier_suite(g1, g2) == []
    f2 = p.fiche_provenance({}, "x", {}, {"groupe": True, "longueur": 119, "longueurs": [141]},
                            empreintes={"latent_avant": p.empreinte_octets(b"un autre latent")})
    p.ecrire_fiche(g2, dict(f2, cree_le=200.0))
    assert p.verifier_suite(g1, g2) == ["la cible ne part pas du latent de cette source"]


def test_ecrire_puis_lire_fiche(p, tmp_path):
    clip = _fichier(tmp_path, "clip.mp4", b"v")
    chemin = p.ecrire_fiche(clip, {"cle": "k", "cree_le": 1.0})
    assert chemin == str(clip) + ".provenance.json"
    assert p.lire_fiche(clip) == {"cle": "k", "cree_le": 1.0, "sortie": p.empreinte_fichier(clip)}
    assert not os.path.exists(chemin + ".tmp")
    assert p.lire_fiche(tmp_path / "absent.mp4") is None


def test_pas_de_sortie_sans_clip(p, tmp_path):
    p.ecrire_fiche(tmp_path / "pas_tourne.mp4", {"cle": "k"})
    assert p.lire_fiche(tmp_path / "pas_tourne.mp4") == {"cle": "k"}


def _clip(p, tmp_path, nom, longueur, cree_le, depuis=None):
    """Un clip et sa fiche ; `depuis` : la source dont la sortie est une de ses entrées."""
    clip = _fichier(tmp_path, nom, nom.encode("utf-8"))
    entrees = {"source": p.lire_fiche(depuis)["sortie"]} if depuis else {}
    p.ecrire_fiche(clip, {"reglages": {"longueur": longueur}, "cree_le": cree_le, "cle": nom,
                          "entrees": entrees})
    return clip


def test_cible_qui_ne_part_pas_de_la_source(p, tmp_path):
    src = _clip(p, tmp_path, "s.mp4", 124, 100.0)
    autre = _clip(p, tmp_path, "autre.mp4", 124, 100.0)
    fautes = p.verifier_suite(src, _clip(p, tmp_path, "c.mp4", 124, 200.0, depuis=autre))
    assert fautes == ["la cible ne part pas de cette source"]


def test_ancienne_fiche_source_sans_sortie(p, tmp_path):
    src = _fichier(tmp_path, "s.mp4", b"v")
    (tmp_path / "s.mp4.provenance.json").write_text(
        json.dumps({"reglages": {"longueur": 124}, "cree_le": 100.0}), encoding="utf-8")
    cible = _clip(p, tmp_path, "c.mp4", 124, 200.0)
    fautes = p.verifier_suite(src, cible)
    assert fautes == ["la fiche de la source n'a pas de sortie (ancienne fiche) : départ de la cible non vérifié"]


def test_suite_correcte(p, tmp_path):
    """La fiche de la suite faite comme le branchement la fera : fiche_provenance avec le clip source lui-même sous
    « source » et raccord.mp4 (ses dernières images : un autre fichier, une autre empreinte)."""
    src = _clip(p, tmp_path, "s.mp4", 124, 100.0)
    raccord = _fichier(tmp_path, "raccord.mp4", b"les 22 dernieres images")
    cible = _fichier(tmp_path, "c.mp4", b"la suite")
    fiche = p.fiche_provenance({"10": {}}, "an invite", {"source": src, "raccord.mp4": raccord}, {"longueur": 141})
    assert fiche["entrees"]["source"] != fiche["entrees"]["raccord.mp4"]
    p.ecrire_fiche(cible, dict(fiche, cree_le=200.0))
    assert p.verifier_suite(src, cible) == []
    # le raccord seul ne prouve rien : sans le clip source dans les entrées, la suite est refusée
    fiche = p.fiche_provenance({"10": {}}, "an invite", {"raccord.mp4": raccord}, {"longueur": 141})
    p.ecrire_fiche(cible, dict(fiche, cree_le=200.0))
    assert p.verifier_suite(src, cible) == ["la cible ne part pas de cette source"]
    # cible pas encore tournée : comparée à maintenant
    assert p.verifier_suite(src, tmp_path / "pas_encore.mp4") == []


def test_la_source_doit_etre_sous_source(p, tmp_path):
    """N5 : la même empreinte sous un autre nom (« raccord.mp4 ») ne prouve pas que c'est la source."""
    src = _clip(p, tmp_path, "s.mp4", 124, 100.0)
    cible = _fichier(tmp_path, "c.mp4", b"la suite")
    fiche = p.fiche_provenance({"10": {}}, "an invite", {"raccord.mp4": src}, {"longueur": 141})
    p.ecrire_fiche(cible, dict(fiche, cree_le=200.0))
    assert p.verifier_suite(src, cible) == ["la cible ne part pas de cette source"]


def test_plus_de_controle_mort_du_nombre_d_images(p):
    """Le contrôle « moins de RACCORD_IMAGES images » est retiré : la grille part de 124, toujours plus que 22."""
    assert min(p.video_h3.LONGUEURS) > p.video_h3.RACCORD_IMAGES


def test_suite_sans_fiche_source(p, tmp_path):
    src = _fichier(tmp_path, "s.mp4", b"v")
    fautes = p.verifier_suite(src, tmp_path / "c.mp4")
    assert len(fautes) == 1 and "pas de fiche" in fautes[0]


def test_suite_source_posterieure(p, tmp_path):
    src = _clip(p, tmp_path, "s.mp4", 124, 300.0)
    fautes = p.verifier_suite(src, _clip(p, tmp_path, "c.mp4", 124, 200.0, depuis=src))
    assert fautes == ["la source n'est pas antérieure à la cible"]


@pytest.mark.parametrize("n", [125, 100, 379, "x"])
def test_suite_hors_grille(p, tmp_path, n):
    """125 et 100 ne sont pas 17k+5 ; 379 = 17·22+5 mais hors de l'entraînement (LONGUEURS va de 124
    à 362) ; "x" est illisible."""
    src = _clip(p, tmp_path, "s.mp4", n, 100.0)
    fautes = p.verifier_suite(src, _clip(p, tmp_path, "c.mp4", 124, 200.0, depuis=src))
    assert len(fautes) == 1 and fautes[0].startswith("nombre d'images de la source")


def test_suite_sans_nombre_d_images(p, tmp_path):
    src = _clip(p, tmp_path, "s.mp4", None, 100.0)
    fautes = p.verifier_suite(src, _clip(p, tmp_path, "c.mp4", 124, 200.0, depuis=src))
    assert fautes == ["la fiche de la source ne dit pas son nombre d'images"]


def test_la_grille_est_celle_de_video_h3(p):
    assert all(n % 17 == 5 for n in p.video_h3.LONGUEURS)
    assert p.video_h3.RACCORD_IMAGES % 17 == 5


def test_fiche_illisible(p, tmp_path):
    src = _fichier(tmp_path, "s.mp4", b"v")
    (tmp_path / "s.mp4.provenance.json").write_text("{pas du json", encoding="utf-8")
    assert "pas de fiche" in p.verifier_suite(src, tmp_path / "c.mp4")[0]


def _groupe(p, tmp_path, nom, longueurs, cree_le, latent_sortie=None, latent_avant=None):
    """Un groupe de tour 360° et sa fiche : `longueur` = le total (tour360_chaine.demande_groupe), `longueurs` =
    celle de chaque clip ; `latent_sortie` : le latent gardé ; `latent_avant` : celui reçu du groupe précédent."""
    clip = _fichier(tmp_path, nom, nom.encode("utf-8"))
    total = sum(longueurs) - 22 * (len(longueurs) - 1 + bool(latent_avant))
    fiche = {"reglages": {"groupe": True, "longueur": total, "longueurs": longueurs}, "cree_le": cree_le,
             "cle": nom, "entrees": {"latent_avant": latent_avant} if latent_avant else {}}
    if latent_sortie:
        fiche["latent_sortie"] = latent_sortie
    p.ecrire_fiche(clip, fiche)
    return clip


def test_groupe_de_4_clips_juge_clip_par_clip(p, tmp_path):
    """4 clips sans latent avant : 124 + 3 x 119 = 481 images, hors de LONGUEURS ; chaque clip est sur la grille d'un
    clip de tour (LONGUEUR_1, LONGUEUR_SUITE) : rien à redire."""
    src = _groupe(p, tmp_path, "g1.mp4", [124, 141, 141, 141], 100.0, latent_sortie="L1")
    assert p.lire_fiche(src)["reglages"]["longueur"] == 481
    cible = _groupe(p, tmp_path, "g2.mp4", [141, 141], 200.0, latent_avant="L1")
    assert p.verifier_suite(src, cible) == []


def test_groupe_apres_un_latent_juge_clip_par_clip(p, tmp_path):
    """Un groupe qui prolonge un latent : 119 n images (238 pour 2 clips), jamais sur LONGUEURS ; aperçu compris."""
    src = _groupe(p, tmp_path, "g2.mp4", [141, 141], 100.0, latent_sortie="L2", latent_avant="L1")
    assert p.lire_fiche(src)["reglages"]["longueur"] == 238
    assert p.verifier_suite(src, _groupe(p, tmp_path, "g3.mp4", [141], 200.0, latent_avant="L2")) == []
    apercu = _groupe(p, tmp_path, "a1.mp4", [49, 70], 100.0, latent_sortie="A1")
    assert p.verifier_suite(apercu, _groupe(p, tmp_path, "a2.mp4", [70], 200.0, latent_avant="A1")) == []


def test_groupe_dont_un_clip_est_hors_grille(p, tmp_path):
    src = _groupe(p, tmp_path, "g1.mp4", [124, 125], 100.0, latent_sortie="L1")
    fautes = p.verifier_suite(src, _groupe(p, tmp_path, "g2.mp4", [141], 200.0, latent_avant="L1"))
    assert len(fautes) == 1 and fautes[0].startswith("nombre d'images du clip 2 du groupe source")
    src = _groupe(p, tmp_path, "g0.mp4", [], 100.0, latent_sortie="L0")
    assert p.verifier_suite(src, _groupe(p, tmp_path, "g9.mp4", [141], 200.0, latent_avant="L0")) == [
        "la fiche du groupe source ne dit pas le nombre d'images de ses clips"]


def test_groupe_qui_ne_part_pas_de_ce_latent(p, tmp_path):
    src = _groupe(p, tmp_path, "g1.mp4", [124, 141], 100.0, latent_sortie="L1")
    fautes = p.verifier_suite(src, _groupe(p, tmp_path, "g2.mp4", [141], 200.0, latent_avant="AUTRE"))
    assert fautes == ["la cible ne part pas du latent de cette source"]


def test_source_sans_latent_sortie(p, tmp_path):
    """Comme une ancienne fiche sans `sortie` : dit tel, rien n'est deviné."""
    src = _groupe(p, tmp_path, "g1.mp4", [124, 141], 100.0)
    fautes = p.verifier_suite(src, _groupe(p, tmp_path, "g2.mp4", [141], 200.0, latent_avant="L1"))
    assert fautes == ["la fiche de la source n'a pas de latent_sortie : départ de la cible (latent_avant) non vérifié"]


def test_fiche_ecrite_en_json_trie(p, tmp_path):
    clip = _fichier(tmp_path, "clip.mp4", b"v")
    p.ecrire_fiche(clip, {"b": 1, "a": 2})
    assert list(json.loads((tmp_path / "clip.mp4.provenance.json").read_text(encoding="utf-8"))) == ["a", "b", "sortie"]
