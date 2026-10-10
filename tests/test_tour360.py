"""Le tour 360° d'un décor (06/10/2026) : mesure de la pièce, cartes des éléments, tronçons, par les routes du Studio."""
import base64
import importlib
import importlib.util
import json
import math
import re
import shutil
from pathlib import Path

import pytest


@pytest.fixture
def t3(sandbox):
    return importlib.import_module("tour360")


@pytest.fixture
def tp(t3):
    """Le script de la carte louée : un fichier à côté de tour360, chargé par son chemin."""
    spec = importlib.util.spec_from_file_location("tour360_pano", Path(t3.__file__).with_name("tour360_pano.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- La géométrie (tour360_pano, envoyé tel quel sur la carte louée) ----------------------------------------------

def _piece_synthetique(np, tp, lacet=10.0, tangage=-5.0):
    """Une pièce connue vue par une caméra inclinée : x [-2, 3], z [-2, 5], sol 1,5 m sous la caméra, plafond à
    2,5 m ; les points et normales de MoGe, en repère caméra."""
    w, h, fx = 320, 240, 200.0
    c, s = math.cos(math.radians(tangage)), math.sin(math.radians(tangage))
    incline = np.array([[1, 0, 0], [0, c, -s], [0, s, c]])          # vers le bas pour un tangage négatif
    r_vrai = tp.lacet_y(lacet) @ incline                             # caméra -> pièce
    x, y = np.meshgrid(np.arange(w) - w / 2 + 0.5, np.arange(h) - h / 2 + 0.5)
    d_cam = np.stack([x / fx, y / fx, np.ones_like(x)], -1)
    d = d_cam @ r_vrai.T
    geo = {"piece": [-2.0, 3.0, -2.0, 5.0], "hauteur": 1.5, "plafond": 2.5}
    t, face = tp.boite(d, geo)
    p_piece = d * t[..., None]
    n_piece = np.zeros_like(d)
    axe, signe = face // 2, face % 2
    np.put_along_axis(n_piece, axe[..., None], np.where(signe, -1.0, 1.0)[..., None], -1)
    return p_piece @ r_vrai, n_piece @ r_vrai, np.ones((h, w), bool), fx, w, h


def test_la_piece_mesuree_est_la_boite_vue(tp):
    np = pytest.importorskip("numpy")
    geo = tp.repere(*_piece_synthetique(np, tp))
    assert geo["hauteur"] == pytest.approx(1.5, abs=0.01)
    assert geo["plafond"] == pytest.approx(2.5, abs=0.05)
    assert geo["lacet"] == pytest.approx(10.0, abs=0.5)
    assert geo["tangage"] == pytest.approx(-5.0, abs=0.5)
    x0, x1, _z0, z1 = geo["piece"]
    assert (x0, x1, z1) == (pytest.approx(-2.0, abs=0.05), pytest.approx(3.0, abs=0.05), pytest.approx(5.0, abs=0.05))


def test_sans_sol_la_piece_est_illisible(tp):
    np = pytest.importorskip("numpy")
    p, n, v, fx, w, h = _piece_synthetique(np, tp)
    n[..., 1] = 0.0                       # aucune normale vers le haut : pas de sol
    with pytest.raises(ValueError, match="sol"):
        tp.repere(p, n, v, fx, w, h)


# --- Le module du Studio -------------------------------------------------------------------------------------------

def test_le_script_porte_la_demande_et_les_noeuds_union(t3):
    d = t3.demande(b"\x89PNG photo", "An equirectangular 360 panorama.", 7, 30)
    assert {"QwenImage21UnionLoader", "QwenImage21UnionApply", "QwenImage21UnionLatentFromImage", "SeedVR2Preprocess",
            "RepeatImageBatch", "SaveImage"} <= set(d["classes"])
    assert d["pas"] == 30 and d["graphe_dessin"]["41"]["inputs"]["seed"] == 7
    assert d["graphe_dessin"]["70"]["inputs"]["control_mode"] == "Lineart"
    assert d["graphe_couture"]["20"]["inputs"]["image"] == "tourne.png"
    assert d["poids"][1]["base"].endswith("/controlnet")
    script = t3.construire_script(b"\x89PNG photo", "x", 7, 30)
    assert "__DEMANDE_B64__" not in script and script.rstrip().endswith("principal()")
    compile(script, "tour360_pano", "exec")
    assert any("MoGe.git@" in c for c in t3.commandes()) and any("union_t8" in c for c in t3.commandes())


def test_un_personnage_ajoute_a_la_vue_revient_a_sa_place_dans_le_panorama(tp):
    # 07/10 : Leila peinte dans le panorama ; seule la bande changée revient, à son cap
    np = pytest.importorskip("numpy")
    rng = np.random.default_rng(0)
    pano = (rng.random((256, 512, 3)) * 60 + 100).astype(np.uint8)
    fx, cap = 200.0, 40.0
    avant = tp.vue(pano, cap, fx, 320, 180)
    apres = avant.copy()
    apres[60:170, 200:230] = (20, 140, 40)                 # une robe verte, à droite du milieu de la vue
    grand, info = tp.coller(pano, avant, apres, cap, fx)
    attendu = cap + math.degrees(math.atan((215 - 160) / fx))
    assert abs(info["cap"] - attendu) < 1.5 and 3 < info["demi"] < 10
    revue = tp.vue(grand, cap, fx, 320, 180)
    assert np.abs(revue[90:150, 205:225].astype(int) - (20, 140, 40)).mean() < 25     # elle y est
    assert np.abs(revue[:, :120].astype(int) - avant[:, :120].astype(int)).mean() < 2  # le reste n'a pas bougé
    loin = np.ones(pano.shape[:2], bool)
    loin[:, 250:380] = False                               # caps ~ 1..79 : la vue ; ailleurs, rien ne change
    assert (grand[loin] == pano[loin]).all()
    with pytest.raises(ValueError, match="Rien"):
        tp.coller(pano, avant, avant, cap, fx)


def test_la_zone_peinte_par_qwen_revient_entiere_meme_de_la_couleur_du_banc(tp):
    # 08/10 : robe vert sombre sur banc brun sombre, sous le seuil d'écart : le banc revenait à travers la robe
    np = pytest.importorskip("numpy")
    pano = np.full((256, 512, 3), 150, np.uint8)
    fx, cap = 200.0, 40.0
    avant = tp.vue(pano, cap, fx, 320, 180)
    avant[100:170, 190:240] = (60, 45, 30)                  # le banc
    apres = avant.copy()
    apres[60:170, 200:230] = (40, 60, 35)                   # la robe : écart moyen ~ 17 < SEUIL_CHANGE
    apres[60:100, 200:230] = (40, 60, 35)
    peint = np.zeros(avant.shape[:2], bool)
    peint[50:175, 190:240] = True                           # la boîte donnée à Qwen
    devine = tp.vue(tp.coller(pano, avant, apres, cap, fx)[0], cap, fx, 320, 180)
    assert np.abs(devine[120:160, 205:225].astype(int) - (40, 60, 35)).mean() > 15   # le défaut, reproduit
    grand, info = tp.coller(pano, avant, apres, cap, fx, peint)
    revue = tp.vue(grand, cap, fx, 320, 180)
    assert np.abs(revue[120:160, 205:225].astype(int) - (40, 60, 35)).mean() < 6     # la robe est opaque
    assert abs(info["cap"] - (cap + math.degrees(math.atan((215 - 160) / fx)))) < 1.5
    with pytest.raises(ValueError, match="Rien"):
        tp.coller(pano, avant, apres, cap, fx, np.zeros_like(peint))

def test_consigne_du_chat_lue_meme_entouree_de_texte(t3):
    c = t3.lire_consigne('Voici :\n```json\n{"piece": "the living room", "panorama": "Behind the camera, a bookshelf.",'
                         ' "ambiance": "Quiet room tone, distant birds."}\n```')
    assert c == {"piece": "the living room", "panorama": "Behind the camera, a bookshelf",
                 "ambiance": "Distant birds."}
    assert t3.texte_dessin(c).startswith("An equirectangular 360 panorama of the living room of <image1>")
    with pytest.raises(ValueError):
        t3.lire_consigne("je ne sais pas")


def test_une_carte_qui_ne_montre_pas_son_element_est_signalee(t3):
    cartes = [{"nom": "cheminee_dos", "description": "A second large stone fireplace."},
              {"nom": "coffre", "description": "A heavy dark oak chest."}]
    consigne = t3.consigne_controle_cartes(cartes)
    assert "image 1: A second large stone fireplace" in consigne and "list of 2 objects" in consigne
    rep = '```json\n[{"present": false, "vu": "a wooden cabinet"}, {"present": true, "vu": "a chest"}]\n```'
    assert t3.lire_controle_cartes(rep, cartes) == [{"nom": "cheminee_dos", "vu": "a wooden cabinet"}]
    with pytest.raises(ValueError):
        t3.lire_controle_cartes('[{"present": true}]', cartes)          # une réponse pour deux cartes


def test_un_element_absent_du_panorama_y_est_repeint_a_sa_place(t3, tmp_path):
    import subprocess
    png = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=gray:s=1344x768", "-frames:v", "1",
                          "-f", "image2pipe", "-vcodec", "png", "pipe:1"], capture_output=True, check=True).stdout
    (tmp_path / "cartes").mkdir()
    (tmp_path / "cartes" / "cheminee_dos.png").write_bytes(png)
    (tmp_path / "pano.png").write_bytes(b"PANO1")
    carte = {"nom": "cheminee_dos", "description": "A second large stone fireplace.", "a0": -160.0, "a1": -140.0,
             "haut": 20.0, "bas": -25.0}
    reponses = iter(['[{"present": false, "vu": "A tall wooden cabinet"}]', '[{"present": true, "vu": "a fireplace"}]'])
    vus = []

    def peindre(pano, cap, fx, texte, images, boite=None, graine=None):
        vus.append((pano, cap, texte, boite))
        return b"PANO2", {"apres": png, "cap": cap, "demi": 9.0}

    etat = {"geometrie": {"fx_vue": 904.0}, "journal": []}
    tour = t3.Tour(etat, tmp_path, None, lambda c, i: next(reponses), None, peindre=peindre)
    tour.controler_cartes([carte])
    (pano, cap, texte, boite), = vus
    assert pano == b"PANO1" and cap == -150.0
    assert texte.startswith("In <image1>, replace a tall wooden cabinet inside the masked area by a second large")
    assert boite == t3.boite_element(carte, -150.0, 904.0) and boite[0] < 672 < boite[2] and boite[1] < 384 < boite[3]
    assert (tmp_path / "pano.png").read_bytes() == b"PANO2"
    assert [j["etape"] for j in etat["journal"]] == ["cartes_controlees", "element_repeint"]
    # sans peintre, l'élément absent arrête le tour
    reponses = iter(['[{"present": false, "vu": "a cabinet"}]'])
    with pytest.raises(t3.Arret, match="cheminee_dos"):
        t3.Tour({"geometrie": {"fx_vue": 904.0}, "journal": []}, tmp_path, None, lambda c, i: next(reponses),
                None).controler_cartes([carte])


def test_cartes_azimut_et_visibles(t3):
    fx = 904.0
    caps = [0, 45, 90, 135, 180, 225, 270, 315]
    rep = json.dumps([
        {"nom": "Sofa", "description": "a cream sofa.", "vues": [{"vue": 1, "x0": 400, "x1": 600}]},
        {"nom": "Glass wall", "description": "a glass wall", "vues": [{"vue": 8, "x0": 0, "x1": 1000},
                                                                     {"vue": 1, "x0": 0, "x1": 100}]},
        {"nom": "ghost", "description": "", "vues": [{"vue": 2, "x0": 0, "x1": 500}]},       # sans description
        {"nom": "nowhere", "description": "x", "vues": [{"vue": 12, "x0": 0, "x1": 500}]}])  # vue hors du tour
    cartes = t3.lire_cartes(rep, caps, fx)
    assert [c["nom"] for c in cartes] == ["sofa", "glass_wall"]
    sofa, vitre = cartes
    assert sofa["a0"] == pytest.approx(-math.degrees(math.atan(0.1 * 1344 / fx)), abs=0.1)
    assert sofa["a1"] == pytest.approx(-sofa["a0"], abs=0.1)
    assert vitre["a0"] < 315 - 30 and vitre["a1"] > 315 + 30            # vue 8, la plus centrée
    demi = math.degrees(math.atan(1344 / 2 / fx))
    assert [c["nom"] for c in t3.visibles(cartes, 0, demi)] == ["glass_wall", "sofa"]   # de gauche à droite
    assert t3.visibles(cartes, 180, demi) == []
    consigne = {"piece": "the living room", "ambiance": "Distant birds sing faintly."}
    # clip de tête vers la droite, de -30 à 30° : le canapé est là au départ et à l'arrivée
    texte, noms = t3.invite_clip(consigne, cartes, -30, 30, demi, arret=False)
    sections = ["subject_definitions:", "summary:", "retention_analysis:", "detailed_description:",
                "overall_soundscape:", "non_diegetic_music:"]
    assert [x for x in texte.split("\n") if x in sections] == sections                 # les six, dans l'ordre
    assert noms == ["glass_wall", "sofa"] and "<Subject 3> is a cream sofa in <Picture 4>." in texte
    assert "[keyframe completion + reference generation]" in texte and "pans right" in texte
    assert "<Picture 1> is the first frame" in texte and "Keeping its steady speed" in texte
    assert "Distant birds sing faintly." in texte and " no " not in texte                        # rien de ce qui n'est pas là
    # sans degrés (§4, W2 du 09/10) : la clé d'arrivée se dit par la fin du pan
    assert "degree" not in texte and "<Picture 2> is the last frame of [Shot 1], the view of the living room where " \
        "the camera's pan to the right ends." in texte
    # clip enchaîné vers la gauche : la clé d'arrivée devient <Picture 1>, les cartes suivent, le sens s'inverse
    # le canapé, déjà dans le cadre au départ, est porté par le latent : ni carte ni étiquette
    texte, noms = t3.invite_clip(consigne, cartes, 30, -30, demi, suite=True)
    assert noms == ["glass_wall"] and "sofa" not in texte
    assert "[video continuation + keyframe completion + reference generation]" in texte
    assert "<Picture 1> is the last frame" in texte and "<Picture 2>" in texte and "<Picture 3>" not in texte
    assert "first frame" not in texte and "pans left" in texte and "The pan slows and settles" in texte
    assert "degree" not in texte and "pan to the left ends" in texte
    # un mur nu : aucun sujet, rien d'inventé
    texte, noms = t3.invite_clip(consigne, cartes, 150, 210, demi)
    assert noms == [] and "<Subject 2>" not in texte and "plain wall" in texte


def test_un_feu_bouge_et_un_personnage_se_nomme_par_ses_photos(t3):
    demi = math.degrees(math.atan(1344 / 2 / 904.0))
    consigne = {"piece": "the great hall", "ambiance": "Crackling fire."}
    feu = {"nom": "cheminee", "description": "A stone fireplace with a blazing log fire", "a0": -5.0, "a1": 5.0}
    banc = {"nom": "banc", "description": "A dark oak bench", "a0": 20.0, "a1": 30.0}
    leila = {"nom": "perso", "personne": True, "images": ["perso_visage", "perso_tenue"], "a0": 18.0, "a1": 22.0,
             "description": "a young woman, wearing a green velvet gown", "action": "winding a ribbon around her fingers"}
    assert t3.vivant(feu) and not t3.vivant(banc) and not t3.vivant(leila)
    texte, images = t3.invite_clip(consigne, [feu, banc, leila], -30, 30, demi)
    # le personnage d'abord, ses photos à la suite des deux clés, le rôle de chacune dit (07/10)
    assert images == ["perso_visage", "perso_tenue", "cheminee", "banc"]
    assert ("<Subject 2> is a young woman, wearing a green velvet gown: the face and hair in <Picture 3>; "
            "the clothing and the whole figure in <Picture 4>, full-length photos of the same single person from the "
            "front." in texte)
    assert "only one <Subject 2>" in texte
    assert "<Subject 3> is a stone fireplace with a blazing log fire in <Picture 5>." in texte
    # seule la caméra bouge (château, 07/10) : une personne n'« entre » pas et ne « s'assoit » pas
    assert ("As the camera turns, <Subject 2> comes into view at the right edge of the frame, already in place, "
            "winding a ribbon around her fingers." in texte)
    assert "where <Subject 2> is in the centre of the frame" in texte
    assert "enters" not in texte and "sits " not in texte
    assert "winding a ribbon around her fingers" in texte and "In <Subject 3>, the flames flicker and dance" in texte
    assert "only the flames and the people move" in texte and "Only the camera moves" not in texte
    # sans clé d'arrivée (elle montrerait vide la place du personnage) : pas de <Picture 2> de fin
    texte, images = t3.invite_clip(consigne, [feu, banc, leila], -30, 30, demi, suite=True, fin_cle=False)
    assert "last frame" not in texte and "the shot ends on" not in texte
    assert "the face and hair in <Picture 1>; the clothing and the whole figure in <Picture 2>" in texte
    assert "[video continuation + reference generation]" in texte


def test_l_invite_d_un_clip_du_tour_passe_le_controle_h3(t3):
    """Revue W2, 6 : la vraie sortie de invite_clip (tête, enchaînée, sans clé d'arrivée, sans arrêt), avec un
    personnage nommé, ne fait aucune faute : ni degrés (`degres`), ni « is a » (`is_A`), ni rien d'autre."""
    controle_h3 = importlib.import_module("controle_h3")
    demi = math.degrees(math.atan(1344 / 2 / 904.0))
    consigne = {"piece": "the great hall", "ambiance": "Crackling fire."}
    feu = {"nom": "cheminee", "description": "A stone fireplace with a blazing log fire", "a0": -5.0, "a1": 5.0}
    banc = {"nom": "banc", "description": "A dark oak bench", "a0": 20.0, "a1": 30.0}
    leila = {"nom": "perso", "personne": True, "images": ["perso_visage", "perso_tenue"], "a0": 18.0, "a1": 22.0,
             "description": "a young woman, wearing a green velvet gown", "action": "winding a ribbon around her fingers"}
    for options in ({}, {"suite": True}, {"suite": True, "fin_cle": False}, {"arret": False}):
        texte, _ = t3.invite_clip(consigne, [feu, banc, leila], -30, 30, demi, **options)
        images = max(int(n) for n in re.findall(r"<Picture (\d+)>", texte))
        demande = {"graphe": controle_h3.video_h3.graphe("references", texte, 124, 11, images)}
        assert controle_h3.controler(demande, noms=["Leila"]) == [], options


def test_les_gros_plans_du_visage_et_les_photos_en_pied_disent_leur_role(t3):
    """07/10 : visage pauvre dans le clip -> gros plans du visage coiffe comprise + photos en pied en hauteur."""
    noms = ["perso_visage_face", "perso_visage_trois_quarts", "perso_pied_face", "perso_pied_trois_quarts"]
    refs = ["<Picture 3>", "<Picture 4>", "<Picture 5>", "<Picture 6>"]
    assert t3.roles_personne(noms, refs) == (
        "the face, framed by the headwear, in <Picture 3> and <Picture 4>, close-ups of the same face from the front "
        "and in three-quarter view; the clothing and the whole figure in <Picture 5> and <Picture 6>, full-length "
        "photos of the same single person from the front and in three-quarter view")


def test_une_description_trop_longue_garde_le_groupe_nominal_de_chaque_element(t3):
    """Château, 07/10 : un clip devant trois groupes de meubles faisait 658 mots (guide : 350-500)."""
    demi = math.degrees(math.atan(1344 / 2 / 904.0))
    long = ("A tall black wrought-iron standing torch on a tripod foot with an open flame at the top; A tall narrow "
            "round-arched window with small leaded panes, set at the back of a deep stone recess with a broad sill; "
            "A dark oak high-backed settle bench with carved panels and arm rests, standing against the stone wall")
    cartes = [{"nom": "g%d" % k, "description": "side by side, left to right: " + long,
               "a0": -40.0 + 12 * k, "a1": -30.0 + 12 * k} for k in range(7)]
    texte, _ = t3.invite_clip({"piece": "the great hall"}, cartes, -30, 30, demi)
    assert t3._mots_description(texte) <= t3.MOTS_DESCRIPTION
    assert ("left to right: A tall black wrought-iron standing torch; A tall narrow round-arched window; "
            "A dark oak high-backed settle bench, stands" in texte)
    # sous la limite, rien n'est raccourci
    texte, _ = t3.invite_clip({"piece": "the great hall"}, cartes[:1], -30, 30, demi)
    assert "on a tripod foot" in texte.split("detailed_description:")[1]


def test_le_groupe_nominal_garde_son_complement_et_coupe_au_participe(t3):
    """07/10 : « a stretch of bare wall: … » réduit à « a stretch », « a heavy dark oak chest bound with … » à
    « … chest bound »."""
    assert t3._abrege("a stretch of bare wall: pale grey walls with tall recesses", True) == "a stretch of bare wall"
    assert t3._abrege("a heavy dark oak chest bound with black iron straps, standing", True) == \
        "a heavy dark oak chest"


def test_les_vues_du_personnage_ne_chassent_pas_l_element_pres_duquel_il_agit(t3):
    """07/10 : les quatre vues ont chassé la cheminée du clip ; H3 en a inventé une, avec un second personnage."""
    demi = math.degrees(math.atan(1344 / 2 / 904.0))
    vues = ["perso_visage_face", "perso_visage_trois_quarts", "perso_pied_face", "perso_pied_trois_quarts"]
    perso = {"nom": "perso", "personne": True, "images": vues, "pres_de": "feu", "action": "winding a ribbon around her fingers",
             "description": "a girl", "a0": 20.0, "a1": 30.0}
    cartes = [{"nom": "m%d" % k, "description": "a chest", "a0": -60.0 + 8 * k, "a1": -56.0 + 8 * k}
              for k in range(4)] + [{"nom": "feu", "description": "a huge stone fireplace", "a0": 12.7, "a1": 37.5},
                                    perso]
    texte, images = t3.invite_clip({"piece": "the great hall"}, cartes, -64.9, -4.9, demi, fin_cle=False)
    assert "feu" in images and images[:2] == ["perso_visage_face", "perso_pied_face"]
    assert len(images) <= t3.IMAGES_MAX - 1
    assert "never a frozen pose" in texte
    # la place suffit : les quatre vues
    texte, images = t3.invite_clip({"piece": "the great hall"}, [cartes[4], perso], 0, 30, demi, fin_cle=False)
    assert images[:4] == vues and "feu" in images


def test_un_personnage_qui_ne_fait_que_sortir_au_debut_d_un_clip_enchaine_n_y_est_ni_nomme_ni_en_reference(t3):
    """07/10, clip 3 : nommé « at the left of the frame » au début, H3 l'a remis dans le cadre une seconde fois."""
    demi = math.degrees(math.atan(1344 / 2 / 904.0))
    vues = ["perso_visage_face", "perso_pied_face"]
    cartes = [{"nom": "feu", "description": "a huge stone fireplace", "a0": 12.7, "a1": 37.5},
              {"nom": "perso", "personne": True, "images": vues, "pres_de": "feu", "action": "winding a ribbon around her fingers",
               "description": "a girl", "a0": 20.0, "a1": 30.0}]
    texte, images = t3.invite_clip({"piece": "the great hall"}, cartes, 55.1, 115.1, demi, suite=True)
    assert "perso_visage_face" not in images and "a girl" not in texte and "keeps moving" not in texte
    # pas enchaîné (clé de départ), il reste nommé : la clé le montre
    texte, images = t3.invite_clip({"piece": "the great hall"}, cartes, 55.1, 115.1, demi)
    assert "perso_visage_face" in images
    # déjà dans le cadre au début d'un clip enchaîné : le latent le porte, ni nommé ni en référence (07/10, clip 2 :
    # nommé, un second personnage ; retiré, un seul, qui bouge) ; « the people » reste
    texte, images = t3.invite_clip({"piece": "the great hall"}, cartes, -4.9, 55.1, demi, suite=True, fin_cle=False)
    assert "perso_visage_face" not in images and "a girl" not in texte and "<Subject 3>" not in texte
    # la cheminée aussi : déjà là, redite avec sa carte, H3 en a dessiné une seconde (même tour, clip 2) ; son feu
    # garde son mouvement, sans étiquette
    assert "the people keep their small gestures where they stand, without walking" in texte
    assert "feu" not in images and "fireplace" not in texte
    # ce que le latent porte reste à sa place, sans étiquette : sans cette phrase, la personne a marché avec la
    # caméra (07/10, château, clip 2)
    assert ("The person already in view does not walk: standing at the same place in the room, winding a ribbon "
            "around her fingers, the person drifts toward the left") in texte
    assert "Everything already in view at the start keeps its place in the room" in texte
    cartes[0]["description"] = "a huge stone fireplace with a blazing log fire"
    texte, images = t3.invite_clip({"piece": "the great hall"}, cartes, -4.9, 55.1, demi, suite=True, fin_cle=False)
    assert "feu" not in images and "Wherever they are already in view, the flames" in texte
    assert "while the flames keep moving and the people keep their small gestures where they stand" in texte
    assert "people keep moving" not in texte
    cartes[0]["description"] = "a huge stone fireplace"
    # le mouvement se dit avant les meubles (clip de tête)
    texte, _ = t3.invite_clip({"piece": "the great hall"}, cartes, -64.9, -4.9, demi, fin_cle=False)
    d = texte.split("detailed_description:")[1]
    assert d.index("keeps moving") < d.index("The camera pans")
    # il n'apparaît qu'au milieu d'un clip enchaîné : ses images restent, c'est sa première apparition
    texte, images = t3.invite_clip({"piece": "the great hall"}, cartes, -64.9, -4.9, demi, suite=True, fin_cle=False)
    assert "perso_visage_face" in images
    # sans épingle de fin, la vue d'arrivée reste en référence (07/10, château : 60° sans image des murs découverts)
    texte, images = t3.invite_clip({"piece": "the great hall"}, cartes, -4.9, 55.1, demi, suite=True, fin_cle=False,
                                   vue_fin=True)
    assert "<Picture 1> is the view of the great hall near the end of [Shot 1], close to where the camera's pan to " \
        "the right ends." in texte and "degree" not in texte
    assert "<Subject 1> is the great hall seen in <Picture 1>" in texte
    assert "<Picture 1> ([Shot 1] near the end): partially_preserved" in texte
    assert "close to the framing of <Picture 1>" in texte and "ends on <Picture 1>" not in texte
    assert all("<Picture %d>" % (k + 2) in texte for k in range(len(images)))


def test_le_choix_du_chat_pour_le_personnage(t3):
    cartes = [{"nom": "banc", "description": "a bench"}]
    assert t3.lire_choix_personnage('{"pres_de": "banc", "action": "reading", "tenue": "a red gown"}', cartes) == {
        "pres_de": "banc", "action": "reading", "tenue": "a red gown"}
    with pytest.raises(ValueError):
        t3.lire_choix_personnage('{"pres_de": "trone", "action": "reading", "tenue": "a red gown"}', cartes)
    assert t3.lire_personnage(None) is None
    with pytest.raises(ValueError):
        t3.lire_personnage({"fiche": "x", "couleur": "bleu"})
    assert t3.lire_personnage({"fiche": "x", "marche": True})["marche"] is True
    assert "marche" not in t3.lire_personnage({"fiche": "x", "marche": False})
    assert t3.lire_personnage({"fiche": "x", "coupe": True})["coupe"] is True
    with pytest.raises(ValueError, match="marche"):
        t3.lire_personnage({"fiche": "x", "marche": "oui"})


def demi_vue(t3):
    return math.degrees(math.atan(t3.VUE_L / 2 / 904.0))


def test_un_personnage_qui_marche_va_de_cote_a_contre_sens_du_tour_et_l_invite_le_dit(t3, tmp_path, monkeypatch):
    # 08/10, propriétaire : « je ne vois pas leila bouger, le déplacement est trop faible, fais la marcher pour voir »
    etat = t3.nouvel_etat({"id": "a" * 12, "nom": "Salon", "genre": "decor", "description": "un salon"}, "modal",
                          personnage={"fiche": "x", "pres_de": "sofa", "action": "reading a book",
                                      "tenue": "a grey cardigan", "marche": True})
    sofa = {"nom": "sofa", "genre": "meuble", "description": "a cream sofa", "emprise": [-0.5, 0.5, 3.0, 3.8],
            "hauteur": [0.0, 0.8]}
    etat.update(cartes=[{"nom": "sofa", "description": "sofa: a cream sofa", "a0": -8.0, "a1": 8.0}],
                consigne={"piece": "a living room"}, plan_valide=True, mesure={"lacet": 0.0, "hauteur": 1.5},
                geometrie={"fx_vue": 904.0, "hauteur": 1.5},
                plan={"piece": [-4.0, 4.0, -4.0, 5.0], "elements": [sofa], "personnage": {"x": -0.9, "z": 3.0}})
    (tmp_path / "pano.png").write_bytes(b"\x89PNG pano")

    def chat(consigne, images):
        return '{"personnes": 1, "autre": ""}' if consigne == t3.CONSIGNE_PEINTURE else _chat(consigne, images)

    def personne(fid, tenue):
        fiche = {"nom": "Leila", "description": "Leila, a young woman with long dark hair"}
        return fiche if tenue is None else dict(fiche, tenue=b"\x89PNG tenue", visage=b"\x89PNG visage")

    def peindre(pano, cap, fx, texte, images, boite=None, graine=None):
        return pano, {"cap": cap, "demi": 4.0, "avant": b"vue", "apres": b"vue"}
    tour = t3.Tour(etat, tmp_path, FauxStudio(), chat, _panorama, decouper=lambda png, x0, x1: png,
                   dormir=lambda s: None, personne=personne, peindre=peindre)
    tour.personnage()
    p = etat["plan"]["personnage"]
    # de côté, sur 2 m de sol libre, à contre-sens du tour (qui tourne à droite : elle va vers les caps décroissants ;
    # propriétaire, après v12 : « marche bornée à contre-sens de la caméra »)
    assert math.hypot(p["fin"]["x"] - p["x"], p["fin"]["z"] - p["z"]) == pytest.approx(2.0, abs=0.01)
    cap0, cap1 = (math.degrees(math.atan2(q["x"], q["z"])) for q in (p, p["fin"]))
    assert cap1 < cap0 - 20
    perso = etat["cartes"][-1]
    # sa carte couvre tout le trajet : son secteur reste sans épingle, le tour part à 90° du bout de son trajet
    assert perso["marche"] == -1
    assert perso["a0"] == pytest.approx(cap1 - t3.LARGEUR_PERSONNE, abs=0.1)
    assert perso["a1"] == pytest.approx(cap0 + t3.LARGEUR_PERSONNE, abs=0.1)
    assert etat["reglages_camera"]["cap_depart"] == pytest.approx(round(cap1 - 90, 1), abs=0.1)
    # continu (08/10, v11 : la coupe sautait 34° et l'effaçait d'un coup) : aucune coupe, chaque groupe lié au
    # précédent par le latent ; la clé de groupe hors de son secteur
    etat.pop("groupes", None)
    groupes = tour._groupes()
    assert not any(c["coupe"] for g in groupes for c in g["clips"])
    assert [g["lie"] for g in groupes] == [False] + [True] * (len(groupes) - 1)
    # le tour s'arrête au clip qui quitte sa place (propriétaire : « inutile de faire les derniers clips du 360° quand
    # Leila n'est plus là »), et ralentit sur sa clé
    clips = [c for g in groupes for c in g["clips"]]
    complet = [c for g in t3.chaine.chemin(t3.lire_camera_etat(etat)) for c in g]
    assert len(clips) < len(complet) and clips[-1]["arret"] and not any(c["arret"] for c in clips[:-1])
    zone = (perso["a0"] - demi_vue(t3) - t3.MARGE_ZONE, perso["a1"] + demi_vue(t3) + t3.MARGE_ZONE)
    assert t3.chaine.dans(clips[-1]["a"], *zone) and not t3.chaine.dans(clips[-1]["b"], *zone)
    # sans personnage sur le chemin, rien n'est retiré
    assert t3.jusqu_a_sortie(t3.chaine.chemin(t3.lire_camera_etat(etat)), []) == \
        t3.chaine.chemin(t3.lire_camera_etat(etat))
    # l'invite la fait marcher quelques pas puis s'arrêter (v12 : sans borne, H3 la faisait marcher au pas de la
    # caméra), jamais « without walking » ni « staying in the same place »
    demi = math.degrees(math.atan(t3.VUE_L / 2 / 904.0))
    for suite in (False, True):
        texte, _ = t3.invite_clip(etat["consigne"], etat["cartes"], cap0 - 30, cap0 + 30, demi, suite=suite)
        assert t3.MARCHE_CONTRE in texte and "a few slow steps" in texte and "then standing still" in texte
        assert "without walking" not in texte and "same place" not in texte and "does not walk" not in texte
    # sans sol libre à côté d'elle, dans le sens du tour : une autre place, où elle peut marcher, avant toute
    # peinture (château v15e, 09/10 : peinte là, puis arrêt) ; jamais une marche dans un meuble
    etat2 = json.loads(json.dumps(etat))
    etat2.pop("personnage_peint")
    etat2["cartes"] = etat2["cartes"][:1]
    etat2["plan"]["personnage"] = {"x": -0.9, "z": 3.0}
    etat2["plan"]["elements"].append({"nom": "mur", "genre": "meuble", "description": "a cabinet",
                                      "emprise": [-4.0, -1.0, -4.0, 5.0], "hauteur": [0.0, 2.0]})
    assert t3.plan_piece.fin_marche(etat2["plan"], etat2["plan"]["personnage"], -1) is None
    (tmp_path / "pano_sans_personnage.png").unlink()
    vises = []

    def peindre_note(pano, cap, fx, texte, images, boite=None, graine=None):
        vises.append(cap)
        return peindre(pano, cap, fx, texte, images, boite, graine)
    tour2 = t3.Tour(etat2, tmp_path, FauxStudio(), chat, _panorama, decouper=lambda png, x0, x1: png,
                    dormir=lambda s: None, personne=personne, peindre=peindre_note)
    tour2.personnage()
    q = etat2["plan"]["personnage"]
    assert (q["x"], q["z"]) != (-0.9, 3.0) and q["fin"] == t3.plan_piece.fin_marche(etat2["plan"], q, -1)
    deplace = [j for j in etat2["journal"] if j["etape"] == "personnage_deplace"]
    assert deplace[0]["raison"] == "marche" and len(vises) == 1     # peinte une seule fois, à la nouvelle place
    # aucune place près du sofa n'a de sol pour marcher : l'arrêt, avant toute peinture
    etat3 = json.loads(json.dumps(etat2))
    etat3.pop("personnage_peint")
    etat3["cartes"] = etat3["cartes"][:1]
    monkeypatch.setattr(t3.plan_piece, "fin_marche", lambda plan, point, sens: None)
    vises.clear()
    tour3 = t3.Tour(etat3, tmp_path, FauxStudio(), chat, _panorama, decouper=lambda png, x0, x1: png,
                    dormir=lambda s: None, personne=personne, peindre=peindre_note)
    with pytest.raises(t3.Arret, match="marcher"):
        tour3.personnage()
    assert vises == []


TOUR_V15E = Path(__file__).parent / "fixtures" / "tour_v15e_7f01ef57.json"


def _etat_v15e(t3, place):
    """Le château v15e (tour 7f01ef57, 09/10) : son plan, sa mesure, sa caméra et son personnage réels."""
    reel = json.loads(TOUR_V15E.read_text(encoding="utf-8"))
    etat = t3.nouvel_etat({"id": "e6b6390e8305", "nom": "Château", "genre": "decor", "description": "a castle hall"},
                          "maison", personnage=reel["personnage"])
    plan = dict(reel["plan"], personnage=dict(place, nom="Leila"))
    etat.update(plan=plan, plan_valide=True, mesure=reel["mesure"], reglages_camera=reel["reglages_camera"],
                geometrie={"fx_vue": 904.0, "hauteur": reel["mesure"]["hauteur"]}, consigne={"piece": "a castle hall"},
                cartes=[{"nom": "cheminee", "description": "cheminee: a stone fireplace", "a0": 20.0, "a1": 40.0}])
    return reel, etat


def test_au_chateau_v15e_la_place_sans_trajet_est_sautee(t3, tmp_path):
    # 09/10, 3e course du tour 7f01ef57 : peinte en (2.875, 4.5), acceptée, puis « ne peut pas marcher » ; la 1re
    # course avait marché depuis (2.1, 4.5)
    reel, etat = _etat_v15e(t3, {"x": 2.875, "z": 4.5})
    assert reel["erreur"].startswith("Leila ne peut pas marcher")
    tour = t3.Tour(etat, tmp_path, FauxStudio(), _chat, _panorama, decouper=lambda png, x0, x1: png,
                   dormir=lambda s: None)
    sens = tour._sens_marche()
    assert sens == -1                                   # tour à droite : elle marche vers les caps décroissants
    plan = etat["plan"]
    assert t3.plan_piece.fin_marche(plan, {"x": 2.875, "z": 4.5}, sens) is None
    assert t3.plan_piece.fin_marche(plan, {"x": 2.1, "z": 4.5}, sens) is not None
    # sans refus, la première place a maintenant un trajet (elle n'en avait pas : (4.225, 5.0))
    premiere = t3.plan_piece.place_personnage(plan, "cheminee", sens=sens)
    assert t3.plan_piece.fin_marche(plan, {"x": 4.225, "z": 5.0}, sens) is None
    assert premiere != {"x": 4.225, "z": 5.0} and t3.plan_piece.fin_marche(plan, premiere, sens) is not None
    # 1re course : la torche refusée en (4.225, 5.0), la suivante a un trajet : (2.1, 4.5), comme le 08/10
    torche = [math.degrees(math.atan2(4.225, 5.0))]
    assert t3.plan_piece.place_personnage(plan, "cheminee", eviter=torche, sens=sens) == {"x": 2.1, "z": 4.5}
    # 2e course : (2.1, 4.5) refusée aussi (la tête mêlée à la cheminée) ; la seule place qui reste, (2.875, 4.5),
    # n'a pas de trajet : sautée, plus aucune place (arrêt AVANT de peindre, pas après ; seule la reprise qui garde
    # la peinture de la 1re course, test suivant, aurait mené au gros plan)
    deux = torche + [math.degrees(math.atan2(2.1, 4.5))]
    assert t3.plan_piece.place_personnage(plan, "cheminee", eviter=deux) == {"x": 2.875, "z": 4.5}
    assert t3.plan_piece.place_personnage(plan, "cheminee", eviter=deux, sens=sens) is None


def test_une_reprise_garde_le_personnage_deja_peint_et_va_droit_au_gros_plan(t3, tmp_path):
    # 09/10, château v15e : arrêté au gros plan (poids de Mask R-CNN absents), puis repris : tout repeint, le juge l'a
    # mise ailleurs, à une place sans trajet, et le tour s'est arrêté AVANT le gros plan (dsh3-14 : correctif générique)
    reel, etat = _etat_v15e(t3, {"x": 2.1, "z": 4.5})
    (tmp_path / "pano.png").write_bytes(b"\x89PNG pano")
    peints, gros = [], []

    def chat(consigne, images):
        return '{"personnes": 1, "autre": ""}' if consigne == t3.CONSIGNE_PEINTURE else _chat(consigne, images)

    def personne(fid, tenue):
        fiche = {"nom": "Leila", "description": "Leila, a young woman with long dark hair"}
        return fiche if tenue is None else dict(fiche, tenue=b"\x89PNG tenue", visage=b"\x89PNG visage")

    def peindre(pano, cap, fx, texte, images, boite=None, graine=None):
        peints.append(cap)
        return b"\x89PNG peint %d" % len(peints), {"cap": cap, "demi": 4.0, "avant": b"vue", "apres": b"vue"}

    def tour_de(e, gros_plan):
        t = t3.Tour(e, tmp_path, FauxStudio(), chat, _panorama, decouper=lambda png, x0, x1: png,
                    dormir=lambda s: None, personne=personne, peindre=peindre)
        t._gros_plan = gros_plan
        return t

    def gros_absent(source, place, *a):
        gros.append((source.name, place))
        raise t3.Arret("Le gros plan de Leila n'a pas pu être fait : MASKRCNN_ABSENT")
    with pytest.raises(t3.Arret, match="gros plan"):
        tour_de(etat, gros_absent).personnage()
    assert len(peints) == 2                              # sa place, puis là où elle s'arrête
    fait = etat["personnage_peint"]
    assert fait["point"] == {"x": 2.1, "z": 4.5} and fait["arret"] is True
    assert json.loads((tmp_path / "tour.json").read_text(encoding="utf-8"))["personnage_peint"] == fait
    pano, arret = (tmp_path / "pano.png").read_bytes(), (tmp_path / "pano_arret.png").read_bytes()
    fin = etat["plan"]["personnage"]["fin"]
    # la reprise (l'état relu du disque) : rien de repeint, ni déplacé ; droit au gros plan, au même arrêt
    repris = json.loads((tmp_path / "tour.json").read_text(encoding="utf-8"))
    tour_de(repris, lambda source, place, *a: gros.append((source.name, place))).personnage()
    assert len(peints) == 2 and (tmp_path / "pano.png").read_bytes() == pano
    assert (tmp_path / "pano_arret.png").read_bytes() == arret
    assert gros[-1] == ("pano_arret.png", fin) and gros[0] == gros[-1]
    assert repris["plan"]["personnage"]["x"] == 2.1 and repris["cartes"][-1]["personne"]
    assert any(j["etape"] == "personnage_repris" for j in repris["journal"])
    assert not any(j["etape"] in ("personnage_deplace", "peinture_refusee") for j in repris["journal"])
    # un autre personnage (autre tenue) ou un panorama d'arrêt perdu : repeint
    for change in ("tenue", "arret"):
        e = json.loads(json.dumps(repris))
        e["cartes"] = [c for c in e["cartes"] if not c.get("personne")]
        if change == "tenue":
            e["personnage"]["tenue"] = "a red velvet gown"
        else:
            (tmp_path / "pano_arret.png").unlink()
        avant = len(peints)
        tour_de(e, lambda *a: None).personnage()
        assert len(peints) > avant, change


def test_la_coupe_voulue_est_faite_par_h3_et_garde_le_personnage(t3):
    # 08/10, propriétaire : « ask leila to stop moving, perform a camera field of view change, then restart leila
    # movements, then cut the video transient »
    perso = {"nom": "perso", "personne": True, "marche": 1, "a0": 20.0, "a1": 52.0, "action": "reading a book",
             "description": "a young woman in a green gown", "images": ["perso_visage"]}
    demi = 40.0
    vides = [(perso["a0"] - demi - 5, perso["a1"] + demi + 5, None)]
    groupes = [[{"a": -65.0, "b": -5.0, "arret": False}, {"a": -5.0, "b": 55.0, "arret": False},
                {"a": 55.0, "b": 115.0, "arret": False}],
               [{"a": 115.0, "b": 175.0, "arret": False}]]
    t3.placer_coupes(groupes, [perso], vides, demi, apercu=True)
    coupes = [c.get("coupe_h3") for g in groupes for c in g]
    # coupe franche (08/10, après v14b : « par exemple close up ») : le dernier clip, jusqu'à celui où la caméra
    # quitte sa place (55 -> 115), où elle est dans le cadre à la coupe (73°, 26° de son arrêt à 47°) ; le clip
    # d'avant la gardait aussi, le dernier l'emporte. Retour au plan large là où le pan serait arrivé (100°)
    assert coupes[:2] == [None, None] and coupes[3] is None
    c = coupes[2]
    assert c["vers"] == pytest.approx(55.0 + t3.COUPE_RETOUR * 60.0) == pytest.approx(100.0)
    assert c["part"] == t3.COUPE_PART and c["retour"] == t3.COUPE_RETOUR
    # aperçu : clip de tête 49 images, puis 48 rendues par clip enchaîné ; gros plan à 30 %, retour à 75 %
    n, n2 = round(t3.COUPE_PART * 47), round(t3.COUPE_RETOUR * 47)
    assert (n, n2) == (14, 35)
    assert c["image"] == 49 + 48 + n and c["image2"] == 49 + 48 + n2
    assert c["t_s"] == pytest.approx((t3.chaine.CONTEXTE + n) / 24, abs=1e-3)
    assert c["t2_s"] == pytest.approx((t3.chaine.CONTEXTE + n2) / 24, abs=1e-3)
    # aucune épingle avant le retour (sa place, puis le gros plan) ; après, des vues exactes de `vers` à la clé
    pins = t3.chaine.epingles(groupes[0][2], True, [], longueurs=t3.chaine.APERCU["longueurs"])
    assert pins and all(f > t3.chaine.CONTEXTE + n2 for f in pins) and all(c["vers"] < cap < 115 for cap in pins.values())
    # l'invite : trois plans, le large qui s'arrête, le gros plan immobile, le retour au large où elle repart
    cartes = [perso, {"nom": "sofa", "description": "sofa: a cream sofa", "a0": 80.0, "a1": 95.0}]
    texte, _ = t3.invite_clip({"piece": "a great hall"}, cartes, 55.0, 115.0, demi, suite=True, arret=False,
                              coupe=c)
    assert "Three shots joined by two clean cuts" in texte and "joined by two clean cuts;" in texte
    assert "[Shot 2] At 00:01.500, the camera cuts to a close-up of" in texte and "The camera holds still." in texte
    assert "[Shot 3] At 00:02.375, the camera cuts back to the wide view" in texte
    assert "takes a few slow steps again" in texte and "[Shot 3] last frame" in texte
    assert t3._horodatage(2.125) == "00:02.125"
    # à contre-sens (v13b, 08/10) : arrêtée à 3,1°, elle a quitté le cadre quand le clip de sortie (33 -> 93) coupe ;
    # la coupe va au clip d'avant (-8,9° à la coupe), retour à 75 % de son pan
    contre = dict(perso, marche=-1, a0=-1.9, a1=30.0)
    pan = [[{"a": -86.9, "b": -26.9}, {"a": -26.9, "b": 33.1}, {"a": 33.1, "b": 93.1, "arret": True}]]
    t3.placer_coupes(pan, [contre], [(-46.9, 75.0, None)], demi, apercu=True)
    assert [("coupe_h3" in c) for c in pan[0]] == [False, True, False]
    assert pan[0][1]["coupe_h3"]["vers"] == pytest.approx(18.1)
    # qu'aucun clip ne garde : pas de coupe
    loin = [[{"a": -86.9, "b": -26.9}, {"a": 33.1, "b": 93.1}]]
    t3.placer_coupes(loin, [contre], [(-46.9, 75.0, None)], demi, apercu=True)
    assert not any("coupe_h3" in c for c in loin[0])
    # le retour au plan large, personnage compris (`_peindre_arret`), épinglé à la première image gardée après le
    # transitoire de la seconde coupe ; `coupe_image` reste un synonyme de `coupe`
    assert t3.lire_personnage({"fiche": "x", "coupe_image": True})["coupe"] is True
    longueurs = t3.chaine.APERCU["longueurs"]
    assert t3.chaine.image_depart(groupes[0][2], True, longueurs) is None
    c["depart"] = True
    f, cap = t3.chaine.image_depart(groupes[0][2], True, longueurs)
    fin = t3.chaine.CONTEXTE + longueurs[1] - t3.chaine.CONTEXTE - 1
    assert f == round(c["t2_s"] * 24) + t3.TRANSITOIRE == 61
    assert cap == pytest.approx(c["vers"] + (115.0 - c["vers"]) * t3.TRANSITOIRE / (fin - round(c["t2_s"] * 24)))
    # le gros plan, épinglé après le transitoire de la première coupe, à l'image que l'invite donne
    f_gros = t3.chaine.image_gros_plan(groupes[0][2], True, longueurs)
    assert f_gros == round(c["t_s"] * 24) + t3.TRANSITOIRE == 40
    assert t3.chaine.image_gros_plan({"coupe_h3": {"part": 0.3, "t_s": 1.0}}, True, longueurs) is None
    import io

    import numpy as np
    from PIL import Image
    tampon = io.BytesIO()
    Image.fromarray(np.zeros((64, 128, 3), np.uint8)).save(tampon, format="PNG")
    pano = tampon.getvalue()
    d = t3.chaine.demande_groupe([groupes[0][2]], ["x"], [[]], {}, pano, 600.0, 11, 60, apercu=True,
                                 latent_avant=b"l", depart_png=pano, gros_plan_png=b"\x89PNG gros")
    guides = {nd["inputs"]["frame_idx"]: nd["inputs"]["image"][0] for nd in d["graphe"].values()
              if nd["class_type"] == "MiniMaxH3AddGuide"}
    assert guides[f] == "v0" and d["graphe"]["v0"]["inputs"]["image"] == "_depart.png"
    # le gros plan part tel quel (pas découpé du panorama), seule épingle entre les deux coupes
    assert guides[f_gros] == "vg" and d["graphe"]["vg"]["inputs"]["image"] == "_gros_plan.png"
    assert base64.b64decode(d["images"]["_gros_plan.png"]) == b"\x89PNG gros"
    assert not [g for g in guides if f_gros < g < f]
    # découpée sur la machine (le Studio n'a pas NumPy), depuis le panorama de départ
    assert d["vues"]["caps_depart"] == {"_depart.png": cap} and "_depart.png" not in d["vues"]["caps"]
    espace = {"D": d, "base64": base64}
    exec(t3.chaine._VUES, espace)
    assert "_depart.png" in d["images"] and all(n in d["images"] for n in d["vues"]["caps"])
    # sans le panorama de départ, rien n'est épinglé à la coupe
    d = t3.chaine.demande_groupe([groupes[0][2]], ["x"], [[]], {}, pano, 600.0, 11, 60, apercu=True,
                                 latent_avant=b"l")
    assert "caps_depart" not in d["vues"] and not any(nd["inputs"].get("image") == "_depart.png"
                                                      for nd in d["graphe"].values())
    # une coupe impossible (le cadre d'après dépasserait la clé d'arrivée) : pas de coupe, le tour reste continu
    serre = [[{"a": 55.0, "b": 70.0, "arret": False}]]
    t3.placer_coupes(serre, [perso], vides, demi, apercu=True)
    assert "coupe_h3" not in serre[0][0]


def test_le_tour_coupe_ou_la_camera_quitte_le_personnage(t3):
    # château, 07/10 : zone sans épingle (-22, 72) ; sans coupe, la caméra en retard y était rattrapée d'un coup au
    # clip 3 et le personnage s'effaçait dans le fondu
    chemin = [[{"a": -64.9, "b": -4.9, "arret": False}, {"a": -4.9, "b": 55.1, "arret": False},
               {"a": 55.1, "b": 115.1, "arret": False}],
              [{"a": 115.1, "b": 175.1, "arret": False}, {"a": 175.1, "b": 235.1, "arret": True}]]
    g = t3.couper_sur_personnage(chemin, [(-22.0, 72.0, None)])
    assert [[(c["a"], c["b"]) for c in clips] for clips in g] == [
        [(-64.9, -4.9), (-4.9, 55.1)], [(72.0, 115.1)], [(115.1, 175.1), (175.1, 235.1)]]
    assert [c["coupe"] for clips in g for c in clips] == [False, True, False, False, False]
    # sans personnage : le chemin tel quel
    assert [[(c["a"], c["b"]) for c in clips] for clips in t3.couper_sur_personnage(chemin, [])] == \
        [[(c["a"], c["b"]) for c in clips] for clips in chemin]


def test_geste_muet_et_ambiance_sans_fond_continu(t3):
    # un geste qui verse ou qui fait tinter devient un ton continu chez H3 (château, 07/10) : remplacé
    cartes = [{"nom": "table", "description": "a banquet table"}]
    choix = t3.lire_choix_personnage('{"pres_de": "table", "action": "pouring wine from a jug into a goblet", '
                                     '"tenue": "a red gown"}', cartes)
    assert choix["action"] == t3.GESTE_DEFAUT
    # une pose gardée dans l'état d'un tour plus ancien donne une figure figée : remplacée elle aussi
    assert t3.geste_silencieux("warming her hands by the fire") == t3.GESTE_DEFAUT
    # le geste du client aussi, dès l'état : la peinture et l'invite disent le même (07/10)
    p = t3.lire_personnage({"fiche": "x", "action": "warming her hands by the fire"})
    assert p["action"] == t3.GESTE_DEFAUT
    assert t3.lire_personnage({"fiche": "x"})["action"] == ""
    assert t3.GESTE_DEFAUT in t3.texte_personnage_pano("the great hall", "warming her hands", "a green gown")
    for muet in ("winding a ribbon around her fingers", "slowly turning the pages of a book",
                 "stroking the tapestry's fringe"):
        assert t3.geste_silencieux(muet) == muet
    consigne = t3.consigne_personnage("the great hall", cartes)
    assert "wine" not in consigne and "goblet" not in consigne and "NO sound" in consigne
    # l'ambiance : jamais de fond continu demandé
    assert t3.ambiance_propre("Log fires crackle softly in the hearths; the quiet echo of a large stone hall.") == \
        "Log fires crackle softly in the hearths; the quiet echo of a large stone hall."
    assert t3.ambiance_propre("Quiet room tone, a faint breeze.") == "A faint breeze."
    for vide in ("Quiet room tone", "Silence.", "No sound.", "", None):
        assert t3.ambiance_propre(vide) == t3.AMBIANCE_DEFAUT
    assert "room tone" not in t3.CONSIGNE_DESSIN.replace("never a hum, a drone or a room tone", "")


class FauxStudio:
    def __init__(self):
        self.appels, self.jobs, self.n = [], {}, 0

    def job(self):
        self.n += 1
        jid = "%032x" % self.n
        self.jobs[jid] = {"id": jid, "status": "succeeded"}
        return dict(self.jobs[jid])

    def __call__(self, methode, chemin, corps=None):
        self.appels.append((methode, chemin, corps))
        if methode == "GET" and chemin.startswith("/jobs/"):
            return 200, self.jobs[chemin.split("/")[-1]]
        if chemin == "/video-h3/finaliser":           # la 4K rend son film dans « finalisation »
            film = self.job()["id"]
            rendu = self.job()
            self.jobs[rendu["id"]]["finalisation"] = {"film": film}
            return 200, rendu
        return 200, self.job()


def _chat(consigne, images):
    if consigne.startswith("The attached photo"):
        assert len(images) == 1 and images[0].startswith("data:image/png;base64,")
        return '{"piece": "the living room", "panorama": "A bookshelf behind.", "ambiance": "Quiet"}'
    assert len(images) == 8
    return json.dumps([{"nom": "sofa", "description": "a cream sofa", "vues": [{"vue": 1, "x0": 400, "x1": 600}]}])


def _panorama(photo, texte, graine, pas):
    assert texte.startswith("An equirectangular 360 panorama of the living room")
    sortie = {"cle_%03d.png" % c: b"\x89PNG cle %d" % c for c in range(0, 360, pas)}
    sortie["pano.png"] = b"\x89PNG pano"
    sortie["geometrie.json"] = json.dumps({"hauteur": 1.2, "plafond": 2.5, "piece": [-1, 3, -3, 5], "lacet": 13,
                                           "tangage": -2, "fx": 756, "fx_vue": 904}).encode()
    return sortie


def _tour(t3, tmp_path, studio, **quoi):
    etat = t3.nouvel_etat({"id": "a" * 12, "nom": "Salon", "genre": "decor", "description": "un salon"}, "modal")
    (tmp_path / "photo.png").write_bytes(b"\x89PNG photo")
    return etat, t3.Tour(etat, tmp_path, studio, quoi.get("chat", _chat), quoi.get("panorama", _panorama),
                         decouper=lambda png, x0, x1: png, dormir=lambda s: None)


def test_le_tour_va_de_la_photo_au_film_par_les_routes_du_studio(t3, tmp_path):
    studio = FauxStudio()
    etat, tour = _tour(t3, tmp_path, studio)
    tour.derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert etat["faites"] == [e for e in t3.Tour.ETAPES if e not in ("mesure", "plan")]   # sans mesure, sans plan
    groupes = [c for m, c, x in studio.appels if "/groupe/" in c]
    # 30 s par défaut : 6 clips de 60°, en 2 groupes de 3 (le tour v3 de l'atelier)
    assert groupes == ["/video-h3/fiches/%s/tour360/%s/groupe/%d" % ("a" * 12, etat["id"], k) for k in (0, 1)]
    assert not any(c == "/video-h3/creer" for _m, c, _x in studio.appels)
    clips = [c for g in etat["groupes"] for c in g["clips"]]
    assert [(c["a"], c["b"]) for c in clips] == [(60 * k, 60 * (k + 1)) for k in range(6)]
    assert [c["arret"] for c in clips] == [False] * 5 + [True]
    assert all(n == ["sofa"] or n == [] for g in etat["groupes"] for n in g["sujets"])
    montage = next(x for m, c, x in studio.appels if c == "/video-h3/montage")
    assert montage["clips"] == etat["troncons"] and montage["lieux"] == ["tour"] * 2
    # le second groupe reprend où le premier s'arrête : il prolonge son latent (v9, 08/10 : à-coup à la jointure)
    assert [g["lie"] for g in etat["groupes"]] == [False, True]
    assert etat["groupes"][1]["invites"][0].split("summary:")[1].lstrip().startswith("[video continuation")
    # 350-500 mots par description (guide ref-en) : les clips de suite en faisaient 246 à 316 ; une pièce presque
    # vide (ici un canapé) n'a pas de quoi : tout ce qui est visible est dit, rien n'est inventé
    for i in (i for g in etat["groupes"] for i in g["invites"]):
        assert t3._mots_description(i) <= t3.MOTS_DESCRIPTION
        assert t3._mots_description(i) >= t3.MOTS_MIN or t3.PAN_VISIBLE[-1] in i
    assert etat["film"] and (tmp_path / "cartes" / "sofa.png").is_file() and (tmp_path / "pano.png").is_file()
    assert json.loads((tmp_path / "tour.json").read_text(encoding="utf-8"))["statut"] == "fini"
    # des invites écrites par un code plus ancien se réécrivent (château, 07/10 : le groupe rejoué était le clip v3)
    assert etat["invites_de"] == t3.SIGNATURE_INVITES
    for g in etat["groupes"]:
        g["invites"] = ["ancien texte"] * len(g["invites"])
    tour._groupes()
    assert all(i == "ancien texte" for g in etat["groupes"] for i in g["invites"])        # même code : relues
    etat["invites_de"] = "ancien"
    tour._groupes()
    assert all(i.startswith("subject_definitions:") for g in etat["groupes"] for i in g["invites"])


def test_un_tour_d_un_seul_groupe_est_son_propre_film(t3, tmp_path):
    # v13b et v14 (08/10) : arrêtés à la sortie de Leila, un seul groupe ; le montage refusait (« de 2 à 12 clips »)
    studio = FauxStudio()
    etat, tour = _tour(t3, tmp_path, studio)
    etat["troncons"] = ["b" * 32]
    tour.montage()
    assert etat["film"] == "b" * 32
    assert not any(c == "/video-h3/montage" for _m, c, _x in studio.appels)


def test_le_mode_controle_s_arrete_apres_chaque_etape(t3, tmp_path):
    # 08/10, propriétaire : un mode automatique et un mode sous contrôle, étape par étape (PLAN_DEUX_MODES M1)
    studio = FauxStudio()
    etat, tour = _tour(t3, tmp_path, studio)
    assert etat["mode"] == "auto"
    etat["mode"] = "controle"
    arrets = []
    for _ in range(len(t3.Tour.ETAPES) + 1):
        tour.derouler()
        if etat["statut"] != t3.ETAPE_A_VALIDER:
            break
        nom = etat["etape_a_valider"]
        assert etat["faites"][-1] == nom                          # arrêté juste après l'étape, rien de plus
        arrets.append(nom)
        with pytest.raises(ValueError, match="n'attend pas"):
            t3.valider_etape(etat, "finition" if nom != "finition" else "consigne")
        tour.derouler()                                          # une reprise sans validation ne passe pas
        assert etat["statut"] == t3.ETAPE_A_VALIDER and etat["etape_a_valider"] == nom and etat["faites"][-1] == nom
        t3.valider_etape(etat, nom)
    assert etat["statut"] == "fini", etat["erreur"]
    assert arrets == [e for e in t3.Tour.ETAPES if e not in ("mesure", "plan")]
    assert json.loads((tmp_path / "tour.json").read_text(encoding="utf-8"))["validees"] == arrets
    # passer en automatique en cours de route : plus aucun arrêt
    (tmp_path / "b").mkdir()
    etat, tour = _tour(t3, tmp_path / "b", FauxStudio())
    etat["mode"] = "controle"
    tour.derouler()
    assert etat["statut"] == t3.ETAPE_A_VALIDER and etat["etape_a_valider"] == "consigne"
    t3.changer_mode(etat, "auto")
    tour.derouler()
    assert etat["statut"] == "fini" and etat["mode"] == "auto"
    with pytest.raises(ValueError, match="Mode"):
        t3.nouvel_etat({"id": "a" * 12, "nom": "S", "genre": "decor"}, mode="manuel")
    assert t3.nouvel_etat({"id": "a" * 12, "nom": "S", "genre": "decor"}, mode="controle")["mode"] == "controle"

def test_la_reprise_garde_les_groupes_tournes_et_relance_l_echoue(t3, tmp_path):
    studio = FauxStudio()
    etat, tour = _tour(t3, tmp_path, studio)
    reel = studio.__call__

    def second_echoue(methode, chemin, corps=None):
        code, rendu = reel(methode, chemin, corps)
        if chemin.endswith("/groupe/1"):
            studio.jobs[rendu["id"]].update(status="failed", error="NOEUD_ABSENT")
        return code, rendu

    tour.appel = second_echoue
    tour.derouler()
    assert etat["statut"] == "arrete" and "NOEUD_ABSENT" in etat["erreur"] and len(etat["troncons"]) == 1
    assert "groupe_lance" not in etat
    etat.update(statut="en cours", erreur="")
    tour.appel = reel
    tour.derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert [c for _m, c, _x in studio.appels if "/groupe/" in c][-2:] == [c for _m, c, _x in studio.appels
                                                                           if c.endswith("/groupe/1")]
    # refaire le premier groupe refait le groupe lié qui prolonge son latent
    etat["troncons"][0] = None
    etat.update(statut="en cours", faites=[e for e in etat["faites"] if e not in ("troncons", "montage", "finition")])
    avant = len(studio.appels)
    tour.derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert [c[-1] for _m, c, _x in studio.appels[avant:] if "/groupe/" in c] == ["0", "1"]


def test_un_groupe_lance_n_est_pas_relance_a_la_reprise(t3, tmp_path):
    studio = FauxStudio()
    etat, tour = _tour(t3, tmp_path, studio)
    reel = studio.__call__

    def coupe(methode, chemin, corps=None):          # le Studio redémarre pendant l'attente du groupe 0
        lance = etat.get("groupe_lance") or {}
        if methode == "GET" and chemin == "/jobs/" + lance.get("job", "-"):
            raise RuntimeError("Studio redémarré")
        return reel(methode, chemin, corps)

    tour.appel = coupe
    tour.derouler()
    assert etat["statut"] == "arrete" and etat["groupe_lance"]["groupe"] == 0
    etat.update(statut="en cours", erreur="")
    tour.appel = reel
    tour.derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert sum(c.endswith("/groupe/0") for _m, c, _x in studio.appels) == 1


def _finition(studio):
    return [(c, x) for m, c, x in studio.appels if m == "POST" and c in (
        "/video-h3/finaliser", "/chanson/creer", "/video-h3/musique", "/video-h3/fluidifier", "/video-h3/compresser")]


def test_le_personnage_choisit_sa_place_et_sa_tenue_et_le_tour_s_y_regle(t3, tmp_path):
    studio, demandes = FauxStudio(), []

    def chat(consigne, images):
        if "will appear in a slow 360" in consigne:
            assert "sofa: a cream sofa" in consigne and "Leila" not in consigne    # jamais nommée (07/10)
            return '{"pres_de": "sofa", "action": "reading a book on the sofa", "tenue": "a cosy grey cardigan"}'
        if consigne == t3.CONSIGNE_PEINTURE:                  # le juge voit la vue avant / après
            if images[1] == t3._data_url(b"vue faux"):
                return '{"personnes": 1, "autre": "a second stone fireplace next to the wardrobe"}'
            return '{"personnes": 1, "autre": ""}'
        return _chat(consigne, images)

    def personne(fid, tenue):
        demandes.append((fid, tenue))
        fiche = {"nom": "Leila", "description": "Leila, a young woman with long dark hair"}
        return fiche if tenue is None else dict(fiche, tenue=b"\x89PNG tenue", visage=b"\x89PNG visage",
                                                vues={"visage_face": b"\x89PNG gros plan",
                                                      "visage_trois_quarts": b"\x89PNG gros plan 3/4",
                                                      "pied_face": b"\x89PNG pied", "pied_trois_quarts": b"\x89PNG 3/4"})
    peints = []

    def peindre(pano, cap, fx, texte, images):
        peints.append((cap, texte, images))
        if len(peints) == 1:                                  # 1er essai : la pièce a changé (cheminée inventée)
            return b"faux", {"cap": cap + 20.0, "demi": 15.2, "avant": b"vue", "apres": b"vue faux"}
        # la peinture tombe un peu à côté du cap visé ; plus large que la personne (son ombre) : acceptée
        return pano, {"cap": cap + 4.0, "demi": 3.0, "avant": b"vue", "apres": b"vue juste"}
    etat, tour = _tour(t3, tmp_path, studio, chat=chat)
    tour.personne_, tour.peindre = personne, peindre
    t3.poser_personnage(etat, {"fiche": "c978c4e9daaa"})
    tour.derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert [t for _f, t in demandes if t] == ["a cosy grey cardigan"]           # la tenue, faite une fois
    assert (tmp_path / "cartes" / "perso_visage_face.png").read_bytes() == b"\x89PNG gros plan"
    assert (tmp_path / "cartes" / "perso_pied_trois_quarts.png").read_bytes() == b"\x89PNG 3/4"
    # peinte une fois dans le panorama, au cap du sofa, avec le gros plan de face et la photo en pied de face
    assert len(peints) == 2 and peints[0][0] == 0.0 and peints[0][2] == [b"\x89PNG gros plan", b"\x89PNG pied"]
    assert "a cosy grey cardigan" in peints[0][1] and (tmp_path / "pano_sans_personnage.png").is_file()
    assert "cream sofa" not in peints[0][1]                 # l'élément n'est pas décrit : décrit, il est repeint
    assert "Leila" not in peints[0][1]                      # ni nommée (07/10)
    assert (tmp_path / "pano.png").read_bytes() != b"faux" and (tmp_path / "pano_refuse_1.png").read_bytes() == b"faux"
    assert any(j["etape"] == "peinture_refusee" for j in etat["journal"])
    perso = etat["cartes"][-1]
    # recette du 07/10 : gros plans du visage coiffe comprise + photos en pied en hauteur, dans la tenue du lieu
    assert perso["personne"] and perso["dans_pano"]
    assert perso["images"] == ["perso_visage_face", "perso_visage_trois_quarts", "perso_pied_face",
                               "perso_pied_trois_quarts"]
    # son corps, pas la bande changée (ombre comprise) : le cap visé (0) ramené dans la bande [1, 7], ± 5°
    assert (perso["a0"], perso["a1"]) == (-4.0, 6.0)
    assert perso["description"] == "a young woman with long dark hair, wearing a cosy grey cardigan"
    # le tour part à 90° d'elle, et reste épinglé partout (« the 360° shall be done continuously as before »)
    assert etat["reglages_camera"]["cap_depart"] == -89.0
    clips = [c for g in etat["groupes"] for c in g["clips"]]
    assert clips[0]["a"] == -89.0
    # sa place (et son feu) sans épingle ni clé de fin : épinglée, elle restait figée comme une photo (07/10)
    a0, a1, ecart = etat["zones"][0]
    assert not ecart
    assert [c["fin"] for c in clips] == [not t3.chaine.dans(c["b"], a0, a1) for c in clips]
    assert not all(c["fin"] for c in clips) and clips[-1]["fin"]
    # peinte, elle est sur la vue d'arrivée : celle-ci reste en référence, sans épingle (07/10, château)
    assert all(c["vue_fin"] == (not c["fin"]) for c in clips)
    for i, c in enumerate(clips):
        assert not any(t3.chaine.dans(cap, a0, a1) for cap in t3.chaine.epingles(c, i % 3 > 0, etat["zones"]).values())
    invites = " ".join(c.get("invite") or json.dumps(c) for c in clips)
    assert "Leila" not in invites and "sits " not in invites and "enters from" not in invites
    assert [z[2] for z in etat["zones"]] == [t3.ECART_VIVANT]
    with pytest.raises(ValueError, match="déjà écrit"):
        t3.poser_personnage(etat, {"fiche": "c978c4e9daaa"})


def test_l_element_du_personnage_se_retrouve_dans_sa_carte_de_groupe(t3):
    # château, 07/10 : « cheminee » (plan) est dans la carte « groupe_14 » ; son clip la mettait en queue d'images
    cartes = [{"nom": "groupe_14", "a0": 6.9, "a1": 37.5}, {"nom": "mur_nu_1", "mur_nu": True, "a0": 20.0, "a1": 66.0},
              {"nom": "groupe_9", "a0": -11.8, "a1": 11.8, "membres": [{"nom": "dais"}]}]
    assert t3.carte_de(cartes, {"nom": "cheminee", "emprise": [3.6, 4.6, 6.0, 9.0]}) == "groupe_14"
    assert t3.carte_de(cartes, {"nom": "dais", "emprise": [-3.0, 3.0, 14.4, 20.8]}) == "groupe_9"
    assert t3.carte_de(cartes, {"nom": "groupe_14"}) == "groupe_14"
    assert t3.carte_de(cartes, None) is None


def test_le_volume_du_personnage_dans_la_vue_vient_de_sa_place_du_plan(t3):
    # château, 07/10 : à 6 m, caméra à 1,6 m du sol ; au milieu de la vue, pieds sous l'horizon, 1,8 m de haut
    x0, y0, x1, y1 = t3.boite_personne({"x": 3.3, "z": 5.0}, 1.6, 904.0)
    d = math.hypot(3.3, 5.0)
    assert abs((x0 + x1) / 2 - t3.VUE_L / 2) < 1
    pieds, tete = t3.VUE_H / 2 + 904 * 1.6 / d, t3.VUE_H / 2 + 904 * (1.6 - 1.8) / d
    assert y0 < tete < pieds < y1 <= t3.VUE_H
    assert pieds - tete == pytest.approx(904 * 1.8 / d, abs=1)
    assert (x1 - x0) < 200                                   # un corps, pas une bande de la pièce
    # plus près : plus grand ; sur la caméra : refusé
    assert t3.boite_personne({"x": 0.0, "z": 2.5}, 1.6, 904.0)[3] == t3.VUE_H
    with pytest.raises(ValueError):
        t3.boite_personne({"x": 0.0, "z": 0.1}, 1.6, 904.0)


def test_la_consigne_qwen_du_personnage_ne_nomme_ni_lui_ni_les_meubles(t3):
    t = t3.texte_personnage_qwen("pouring wine into a goblet", "a deep green wool gown", 3)
    assert "<image2>, <image3>, <image4>" in t and "<image5>" not in t
    assert "a deep green wool gown" in t and t3.GESTE_DEFAUT in t and "wine" not in t
    assert "Leila" not in t and "the whole body" in t


def test_qwen_ne_repeint_que_le_masque(sandbox):
    import zlib
    rq = importlib.import_module("retouche_qwen")
    png = rq.masque_rectangle(8, 4, (2, 1, 5, 3))
    assert png.startswith(b"\x89PNG")
    brut = zlib.decompress(png[png.index(b"IDAT") + 4:png.index(b"IEND") - 8])
    lignes = [brut[i * 25 + 1:(i + 1) * 25] for i in range(4)]
    assert lignes[0] == lignes[3] == b"\x00" * 24
    assert lignes[1] == lignes[2] == b"\x00" * 6 + b"\xff" * 9 + b"\x00" * 9
    d = rq.demande(b"vue", [b"a", b"b"], "texte", 7, masque=png, maison=True)
    g = d["graphe"]
    assert g["41"]["inputs"]["latent_image"] == ["53", 0] and g["53"]["class_type"] == "SetLatentNoiseMask"
    assert g["52"]["inputs"]["pixels"] == ["10", 0] and "masque.png" in d["refs"]
    assert {"ImageToMask", "VAEEncode", "SetLatentNoiseMask"} <= set(d["classes"])
    assert d["base_poids"] == "/poids"
    # sans masque : la retouche entière d'avant, poids du disque Modal
    d = rq.demande(b"vue", [b"a"], "texte")
    assert "50" not in d["graphe"] and d["base_poids"] == rq.DOSSIER_POIDS


def test_qwen_peint_un_personnage_lointain_recadre_puis_recolle(sandbox):
    """À 10 m, le personnage fait 200 px dans la vue : Qwen le peignait sans tête (château, 08/10). Le cadre autour
    du masque est agrandi pour Qwen, puis recollé ; il reste dans la vue et le masque y fait 60 % de la hauteur."""
    rq = importlib.import_module("retouche_qwen")
    boite = (619, 332, 725, 542)
    r = rq.recadrage(boite, 1344, 768)
    x0, y0, x1, y1 = r["cadre"]
    assert 0 <= x0 < 619 and 725 < x1 <= 1344 and 0 <= y0 < 332 and 542 < y1 <= 768
    assert abs((542 - 332) / (y1 - y0) - rq.PART_MASQUE) < 0.01
    w, h = r["taille"]
    assert h == rq.RESOLUTION and w % 16 == 0 and abs(w / h - (x1 - x0) / (y1 - y0)) < 0.02
    # un masque au bord de la vue : le cadre est poussé dedans, jamais coupé
    r = rq.recadrage((0, 600, 80, 768), 1344, 768)
    assert r["cadre"][0] == 0 and r["cadre"][3] == 768
    png = rq.masque_rectangle(1344, 768, boite)
    d = rq.demande(b"vue", [b"a"], "texte", masque=png, recadre=rq.recadrage(boite, 1344, 768))
    assert d["recadrage"]["cadre"] == list(rq.recadrage(boite, 1344, 768)["cadre"])
    assert d["recadrage"]["adoucir"] == rq.ADOUCIR_RECOLLAGE
    # le script recadre l'entrée et recolle la sortie sous le masque adouci
    assert 'R = D.get("recadrage")' in rq._SCRIPT and "original.paste(peint" in rq._SCRIPT
    with pytest.raises(ValueError):
        rq.demande(b"vue", [b"a"], "texte", recadre=rq.recadrage(boite, 1344, 768))


def test_la_finition_va_4k_musique_60_images_puis_compression(t3, tmp_path):
    studio = FauxStudio()
    etat, tour = _tour(t3, tmp_path, studio)
    tour.derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    f = etat["finition"]
    appels = _finition(studio)
    assert [c for c, _x in appels] == ["/video-h3/finaliser", "/chanson/creer", "/video-h3/musique",
                                       "/video-h3/fluidifier", "/video-h3/compresser"]
    assert appels[0][1] == {"job": etat["film"], "echelle": "4k", "ou": "modal"}
    film_4k = studio.jobs[f["finalisation"]]["finalisation"]["film"]
    assert appels[1][1]["duree"] == "1" and appels[1][1]["lora"] is True and appels[1][1]["ou"] == "modal"
    assert appels[2][1]["film"] == film_4k and appels[2][1]["chanson"] == f["chanson"]
    # le chemin se mesure sur le montage d'avant la 4K : la 4K efface la texture d'un mur nu
    assert appels[3][1] == {"job": f["musique"], "chemin": etat["film"]}
    assert appels[4][1] == {"job": f["fluide"]}
    assert etat["film_final"] == f["compresse"] == f["film"]


def test_un_tour_tourne_ici_a_sa_musique_ici(t3, tmp_path):
    studio = FauxStudio()
    etat, tour = _tour(t3, tmp_path, studio)
    etat["ou"] = "maison"
    tour.derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert [x for c, x in _finition(studio) if c == "/chanson/creer"][0]["ou"] == "ici"


def test_sans_musique_ni_carte_le_tour_finit_quand_meme(t3, tmp_path):
    studio = FauxStudio()
    etat, tour = _tour(t3, tmp_path, studio)
    reel = studio.__call__

    def refus(methode, chemin, corps=None):
        if chemin in ("/chanson/creer", "/video-h3/fluidifier"):
            studio.appels.append((methode, chemin, corps))
            return 409, {"detail": "Pas de carte ici."}
        return reel(methode, chemin, corps)

    tour.appel = refus
    tour.derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    f = etat["finition"]
    assert "409" in f["sans_musique"] and "409" in f["sans_fluide"]
    compresser = next(x for c, x in _finition(studio) if c == "/video-h3/compresser")
    assert compresser == {"job": studio.jobs[f["finalisation"]]["finalisation"]["film"]}
    # reprise : rien n'est relancé, ni ce qui a réussi ni ce qui a été écarté
    avant = len(_finition(studio))
    etat["faites"].remove("finition")
    tour.appel = reel
    tour.derouler()
    assert etat["statut"] == "fini" and len(_finition(studio)) == avant


def test_la_finition_se_regle_et_refuse_l_inconnu(t3):
    assert t3.lire_finition(None) == t3.FINITION_DEFAUT
    sortie = t3.lire_finition({"musique": "", "fluide": 0})
    assert sortie["musique"] == "" and sortie["fluide"] is False and sortie["4k"] is True
    with pytest.raises(ValueError, match="Finition"):
        t3.lire_finition({"8k": True})
    etat = t3.nouvel_etat({"id": "a" * 12, "nom": "Salon", "genre": "decor"}, finition={"4k": False, "musique": ""})
    assert etat["reglages_finition"]["4k"] is False
    # un aperçu (2 s par clip, basse définition) s'évalue tel quel, quoi que demande la finition
    etat = t3.nouvel_etat({"id": "a" * 12, "nom": "Salon", "genre": "decor"}, finition={"4k": True}, apercu=True)
    assert etat["apercu"] is True and not etat["reglages_finition"]["4k"] and not etat["reglages_finition"]["fluide"]
    assert etat["reglages_finition"]["musique"] == ""
    assert t3.nouvel_etat({"id": "a" * 12, "nom": "Salon", "genre": "decor"})["apercu"] is False


def test_finition_sans_4k_ni_musique_fluidifie_le_montage_sans_chemin(t3, tmp_path):
    studio = FauxStudio()
    etat = t3.nouvel_etat({"id": "a" * 12, "nom": "Salon", "genre": "decor"}, "modal",
                          finition={"4k": False, "musique": "", "compresser": False})
    (tmp_path / "photo.png").write_bytes(b"\x89PNG photo")
    t3.Tour(etat, tmp_path, studio, _chat, _panorama, decouper=lambda png, x0, x1: png,
            dormir=lambda s: None).derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert _finition(studio) == [("/video-h3/fluidifier", {"job": etat["film"]})]
    assert etat["film_final"] == etat["finition"]["fluide"]


def test_un_panorama_en_echec_arrete_le_tour_avec_sa_phrase(t3, tmp_path):
    def en_panne(*a):
        raise t3.Arret(t3.phrase_d_echec("... PIECE_ILLISIBLE pas de sol"))
    etat, tour = _tour(t3, tmp_path, FauxStudio(), panorama=en_panne)
    tour.derouler()
    assert etat["statut"] == "arrete" and "sol" in etat["erreur"] and etat["faites"] == ["consigne"]


def test_le_tour_refuse_ce_qui_n_est_pas_un_decor_et_un_pas_inconnu(t3):
    with pytest.raises(ValueError, match="décor"):
        t3.nouvel_etat({"id": "a" * 12, "nom": "Leila", "genre": "personne"})
    with pytest.raises(ValueError, match="30 ou 45"):
        t3.nouvel_etat({"id": "a" * 12, "nom": "Salon", "genre": "decor"}, pas=60)


def test_la_taille_des_references_se_choisit_par_tour(t3):
    # 07/10 : essai « match » contre « max » sur le château (identité de Leila)
    decor = {"id": "a" * 12, "nom": "Salon", "genre": "decor"}
    assert t3.nouvel_etat(decor)["ref_image_size"] == "match"
    assert t3.nouvel_etat(decor, ref_image_size="max")["ref_image_size"] == "max"
    with pytest.raises(ValueError, match="match"):
        t3.nouvel_etat(decor, ref_image_size="grand")


def test_le_gros_plan_de_la_coupe_est_fait_puis_juge_par_le_chat(t3, tmp_path):
    # 08/10, propriétaire : « les coupes hard doivent être franches et pas marginales ; par exemple close up »
    ok = '{"visages": 1, "personnes": 1, "meme": "", "gros_plan": true, "entiere": ""}'
    assert t3.verdict_gros_plan(ok) is None
    assert "2 personne" in t3.verdict_gros_plan(ok.replace('"personnes": 1', '"personnes": 2'))
    # v15 (08/10) : deux fois elle côte à côte, jugée « 1 personne » ; les visages comptés à part la refusent
    assert "2 visage" in t3.verdict_gros_plan(ok.replace('"visages": 1', '"visages": 2'))
    assert "illisible" in t3.verdict_gros_plan(ok.replace('"visages": 1, ', ""))
    assert "visages" in t3.CONSIGNE_GROS_PLAN
    # le cadre : de la tête à la poitrine (v15b : à 60 % du corps, Qwen peignait tête-hanches, refusé « pas un gros
    # plan ») ; le masque : toute la hauteur, la largeur de ses épaules x 1,3, centré sur elle
    cadre, masque = t3.cadre_gros_plan((600, 200, 680, 600))
    x0, y0, x1, y1 = cadre
    assert (y1 - y0) == pytest.approx(t3.PART_GROS_PLAN * 400 * 1.15) and (x1 - x0) / (y1 - y0) == pytest.approx(
        t3.VUE_L / t3.VUE_H)
    echelle = t3.VUE_L / (x1 - x0)
    assert masque[1] == 0 and masque[3] == t3.VUE_H
    assert masque[2] - masque[0] == pytest.approx(t3.EPAULES * 400 * echelle * t3.LARGE_GROS_PLAN, abs=1)
    assert (masque[0] + masque[2]) / 2 == pytest.approx((640 - x0) * echelle, abs=1)
    # épaules d'un gros plan : environ la moitié du cadre, ni une bande étroite ni tout le cadre
    assert 0.35 < (masque[2] - masque[0]) / t3.VUE_L < 0.65
    assert "red hair" in t3.verdict_gros_plan(ok.replace('"meme": ""', '"meme": "red hair"'))
    assert "gros plan" in t3.verdict_gros_plan(ok.replace("true", "false"))
    assert "chin" in t3.verdict_gros_plan(ok.replace('"entiere": ""', '"entiere": "the chin is cut off"'))
    assert "illisible" in t3.verdict_gros_plan("oui")
    texte = t3.texte_gros_plan("reading a book", "a green gown", 2)
    assert "<image2>, <image3>" in texte and "a green gown" in texte and "chest" in texte
    # skill h3-syntaxe §3 bis : « replace … inside the masked area … nothing else remains there », jamais de nom
    assert texte.startswith("Replace the blurred person inside the masked area of <image1>")
    assert "nothing else remains there" in texte and "Leila" not in texte
    reponses = iter([ok.replace('"personnes": 1', '"personnes": 2'), ok])
    vus, faits = [], []

    def chat(consigne, images):
        vus.append((consigne, len(images)))
        return next(reponses)

    def gros_plan(pano, cap, fx, boite, texte, photos, graine):
        faits.append((pano, cap, graine))
        return b"\x89PNG gros %d" % graine
    etat, tour = _tour(t3, tmp_path, FauxStudio(), chat=chat)
    etat["mesure"] = {"lacet": 13}
    (tmp_path / "pano_arret.png").write_bytes(b"\x89PNG arret")
    # le chemin sous masque, gardé au choix (`gros_plan` "retouche")
    p = {"action": "reading a book", "tenue": "a green gown", "gros_plan": "retouche"}
    with pytest.raises(t3.Arret, match="gros plan"):
        tour._gros_plan(tmp_path / "pano_arret.png", {"x": 1.0, "z": 1.0}, 1.2, 600.0, p, [b"\x89PNG photo"], "Leila")
    tour.gros_plan = gros_plan
    tour._gros_plan(tmp_path / "pano_arret.png", {"x": 1.0, "z": 1.0}, 1.2, 600.0, p, [b"\x89PNG photo"], "Leila")
    # cap de sa place (45°) moins le lacet ; refusé au premier essai (deux personnes), gardé au second
    assert [(c, g) for _, c, g in faits] == [(32.0, t3.GRAINE), (32.0, t3.GRAINE + 1)]
    assert faits[0][0] == b"\x89PNG arret" and vus == [(t3.CONSIGNE_GROS_PLAN, 2)] * 2
    assert (tmp_path / "gros_plan.png").read_bytes() == b"\x89PNG gros %d" % (t3.GRAINE + 1)
    assert (tmp_path / "gros_plan_refuse_1.png").is_file()


def test_le_gros_plan_par_references_part_de_la_piece_vide_sans_masque(t3, tmp_path):
    # plan B du 08/10 : sous le masque haut et étroit, six essais tête-hanches (v15b, v15c) refusés « pas un gros plan »
    assert t3.GROS_PLAN_MODE == "references"    # validé en v15d (08/10)
    assert t3.lire_personnage({"fiche": "x", "gros_plan": "references"})["gros_plan"] == "references"
    assert "gros_plan" not in t3.lire_personnage({"fiche": "x"})
    with pytest.raises(ValueError, match="gros_plan"):
        t3.lire_personnage({"fiche": "x", "gros_plan": "masque"})
    texte = t3.texte_gros_plan_refs("reading a book", "a green gown", 3)
    assert "<image2> and <image3>" in texte and "a green gown" in texte and "chest-up" in texte
    # la photo en pied : la tenue seulement, dont le haut se voit (sinon l'indice « personne entière »)
    assert "clothing as in <image4>, of which only the upper part shows" in texte
    assert "only the upper part" not in t3.texte_gros_plan_refs("reading a book", "a green gown", 2)
    assert "<image1>" in texte and "masked area" not in texte and "Leila" not in texte
    ok = '{"visages": 1, "personnes": 1, "meme": "", "gros_plan": true, "entiere": ""}'
    vus, faits = [], []

    def chat(consigne, images):
        vus.append(len(images))
        return ok

    def gros_plan(pano, cap, fx, boite, texte, photos, graine, mode="retouche"):
        faits.append((pano, mode, texte, len(photos)))
        return b"\x89PNG gros"
    etat, tour = _tour(t3, tmp_path, FauxStudio(), chat=chat)
    etat["mesure"] = {"lacet": 13}
    tour.gros_plan = gros_plan
    (tmp_path / "pano_arret.png").write_bytes(b"\x89PNG arret")
    (tmp_path / "pano_sans_personnage.png").write_bytes(b"\x89PNG vide")
    photos = [b"\x89PNG face", b"\x89PNG trois-quarts", b"\x89PNG pied"]
    p = {"action": "reading a book", "tenue": "a green gown"}
    tour._gros_plan(tmp_path / "pano_arret.png", {"x": 1.0, "z": 1.0}, 1.2, 600.0, p, photos, "Leila")
    # la pièce vide (pas elle, floue, à remplacer), toutes ses photos ; le juge voit le gros plan et deux photos
    assert faits == [(b"\x89PNG vide", "references", t3.texte_gros_plan_refs("reading a book", "a green gown", 3), 3)]
    assert vus == [3]
    # au choix, le chemin d'avant : la vue où elle est peinte, la retouche sous masque
    p["gros_plan"] = "retouche"
    tour._gros_plan(tmp_path / "pano_arret.png", {"x": 1.0, "z": 1.0}, 1.2, 600.0, p, photos, "Leila")
    assert faits[-1][:2] == (b"\x89PNG arret", "retouche")


def test_le_verdict_de_la_peinture_veut_une_personne_et_rien_d_autre(t3):
    assert t3.verdict_peinture('{"personnes": 1, "autre": ""}') is None
    assert t3.verdict_peinture('{"personnes": 1, "autre": "none"}') is None
    assert "2 personne" in t3.verdict_peinture('{"personnes": 2, "autre": ""}')
    assert "cheminée" not in t3.verdict_peinture('{"personnes": 1, "autre": "a second fireplace"}')
    assert "second fireplace" in t3.verdict_peinture('{"personnes": 1, "autre": "a second fireplace"}')
    assert "illisible" in t3.verdict_peinture("oui")
    # un meuble à travers la personne (07/10, château : le bout du banc dans la robe)
    assert t3.verdict_peinture('{"personnes": 1, "autre": "", "fusion": "none"}') is None
    assert "bench" in t3.verdict_peinture('{"personnes": 1, "autre": "", "fusion": "the end of the bench shows '
                                          'through her gown"}')
    assert '"fusion"' in t3.CONSIGNE_PEINTURE
    # une personne sans tête (07/10, château : coupée par le bord du masque, acceptée)
    assert "head" in t3.verdict_peinture('{"personnes": 1, "autre": "", "fusion": "", "entiere": "the head is '
                                         'missing"}')
    assert t3.verdict_peinture('{"personnes": 1, "autre": "", "fusion": "", "entiere": ""}') is None
    assert '"entiere"' in t3.CONSIGNE_PEINTURE and "went out" in t3.CONSIGNE_PEINTURE
    assert t3.gros_plans({"avant": b"a", "apres": b"b"}, None) == []


def test_un_mur_dont_on_ne_voit_qu_un_lisere_au_depart_garde_sa_carte(t3):
    # château v3, 07/10 : clip 4,4 -> 64,4 ; le mur nu 40,5-66 montrait 4° au bord droit de la 1re image, compté
    # « porté par le latent », sa carte retirée : H3 y a percé une porte
    demi = 40.0
    cartes = [{"nom": "groupe_14", "description": "a long bench and a huge fireplace", "a0": 6.9, "a1": 37.5},
              {"nom": "mur_nu_1", "description": "a stretch of bare wall: pale stone", "a0": 40.5, "a1": 66.0,
               "mur_nu": True},
              {"nom": "perso", "personne": True, "description": "a girl", "action": "reading", "a0": 29.4, "a1": 39.4,
               "images": ["perso_visage_face", "perso_pied_face"]}]
    texte, images = t3.invite_clip({"piece": "the great hall"}, cartes, 4.4, 64.4, demi, suite=True, fin_cle=False,
                                   vue_fin=True)
    assert "mur_nu_1" in images                                  # le mur découvert garde sa carte
    assert "groupe_14" not in images and "perso_visage_face" not in images     # porté par le latent


def test_le_masque_laisse_de_la_place_au_dessus_de_la_tete(t3):
    # château, 07/10 : Qwen peint la personne plus grande que prévu ; le bord du masque lui coupait la tête
    x0, y0, x1, y1 = t3.boite_personne({"x": 3.8, "z": 5.55}, 1.6, 800.93)
    d = math.hypot(3.8, 5.55)
    tete = t3.VUE_H / 2 - 800.93 * (1.8 - 1.6) / (d - t3.LARGEUR_CORPS / 2)
    pieds = t3.VUE_H / 2 + 800.93 * 1.6 / (d - t3.LARGEUR_CORPS / 2)
    assert tete - y0 >= t3.MARGE_TETE * (pieds - tete) - 1
    # 08/10 : pas plus — Qwen remplit la hauteur du masque, la même personne y changeait de taille (283 puis 315 px)
    assert tete - y0 <= max(t3.MARGE_MASQUE[1], 0.15 * (pieds - tete)) + 1


def test_seul_un_grand_feu_espace_ses_epingles_une_torche_reste_epinglee(t3):
    # château, 07/10 : les torches espaçaient les épingles sur 150° et H3 y a inventé une seconde Leila
    tour = t3.Tour.__new__(t3.Tour)
    tour.etat = {"cartes": [
        {"nom": "torche", "description": "A tall wrought-iron standing torch with an open flame", "a0": -30, "a1": -20},
        {"nom": "cheminee", "description": "A huge stone fireplace with a blazing log fire", "a0": 10, "a1": 30},
        {"nom": "bougies", "description": "A row of lit candles", "a0": 100, "a1": 110}]}
    zones = tour._zones(36.6)
    assert len(zones) == 1 and zones[0][2] == t3.ECART_VIVANT and zones[0][0] < 10 < 30 < zones[0][1]
    assert t3.vivant(tour.etat["cartes"][0])                  # la torche reste dite en mouvement dans l'invite


# --- Le décor exact (M15, tour360_composite : un seul calcul pour l'atelier et le Studio) --------------------------

AVEC_FFMPEG = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg absent")


@pytest.fixture
def tc(t3):
    return t3.tc


FEU = {"emprise": [0.43, 0.83, 2.7, 3.1], "hauteur": [0.0, 1.0], "description": "a crackling log fire"}
L, H = 336, 192               # f = 904 x 336 / 1344 = 226 px


def _pano(np):
    """Un panorama 1024 x 512 de texture douce, sans motif qui se répète."""
    from PIL import Image
    graine = np.random.default_rng(3).uniform(0, 255, (48, 96, 3)).astype(np.uint8)
    return np.asarray(Image.fromarray(graine).resize((1024, 512), Image.BICUBIC), np.float32)


def _video(np, chemin, images):
    import subprocess
    h, l = images[0].shape[:2]
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "%dx%d" % (l, h),
                    "-r", "24", "-i", "-", "-c:v", "libx264", "-crf", "8", "-pix_fmt", "yuv444p", str(chemin)],
                   input=b"".join(np.ascontiguousarray(i).tobytes() for i in images), check=True)


def _params(tc, t3, clips, plan=None):
    etat = {"geometrie": {"fx_vue": 904.0}, "mesure": {"lacet": 0.0, "hauteur": 1.6}, "groupes": [{"clips": clips}],
            "plan": plan or {"elements": [FEU]}, "cartes": []}
    return dict(tc.parametres(etat, t3.vivant), transitoire=t3.TRANSITOIRE)


@AVEC_FFMPEG
def test_le_decor_exact_refait_la_piece_et_garde_le_vivant(t3, tc, tmp_path):
    np = pytest.importorskip("numpy")
    pano = _pano(np)
    f = 904.0 * L / tc.VUE_L
    params = _params(tc, t3, [{"a": 0.0, "b": 24.0}])
    assert len(params["boites"]) == 1 and params["boites"] == params["boites_fixes"] and params["secteur"] is None
    # H3 : le pan de 0 à 24° avec des à-coups (±0,6°) ; le feu, rouge, à sa place dans chaque image
    rng = np.random.default_rng(1)
    vrais = np.linspace(0, 24, 25) + np.r_[0, rng.uniform(-0.6, 0.6, 23), 0]
    images = []
    for cap in vrais:
        img = tc.vue(pano, cap, f, L, H)
        img[tc.masque(params["boites"], cap, f, L, H, 0.0, 1.6) > 0.99] = (255, 0, 0)
        images.append(img.clip(0, 255).astype(np.uint8))
    _video(np, tmp_path / "groupe1.mp4", images)
    sortie = tmp_path / "composite.mp4"
    rapport = tc.composer(params, pano, pano, [tmp_path / "groupe1.mp4"], sortie, tmp_path / "ab.mp4",
                          dire=lambda t: None)
    caps = np.array(rapport[0]["caps"])
    assert np.abs(caps - vrais).max() <= 0.35                      # le cap réel de chaque image, hors du feu
    assert rapport[-1]["voulu_par_image"] == 1.0 and rapport[-1]["figees"] == 0
    rendu = tc.lire(sortie).astype(np.float32)
    assert len(rendu) == 25 and tc.lire(tmp_path / "ab.mp4").shape[2] == 2 * L
    for k in (0, 12, 24):         # vitesse égale : l'image k est la vue exacte du cap k, le feu à sa place
        m = tc.masque(params["boites"], float(k), f, L, H, 0.0, 1.6)
        exacte = tc.vue(pano, float(k), f, L, H)
        assert np.abs(rendu[k] - exacte)[m == 0].mean() < 4        # la pièce : la vue exacte (codec près)
        coeur = m > 0.999
        assert coeur.sum() > 50 and (rendu[k][coeur][:, 0] > 200).mean() > 0.8   # le vivant : H3 (rouge)


@AVEC_FFMPEG
@pytest.mark.parametrize("faite", [False, True])
def test_une_coupe_annoncee_que_h3_n_a_pas_faite_reste_un_pan_continu(t3, tc, tmp_path, faite):
    # v13c, 08/10 : coupe_h3 {vers 23.1, image 70}, H3 a filmé un pan continu ; remesuré depuis `vers`, le feu était
    # recollé au mauvais cap (« la cheminée décroche »)
    np = pytest.importorskip("numpy")
    pano = _pano(np)
    f = 904.0 * L / tc.VUE_L
    n, j, saut = 40, 18, 16.0
    vrais = np.linspace(0, 39, n) + (np.where(np.arange(n) > j, saut, 0.0) if faite else 0.0)
    _video(np, tmp_path / "g.mp4", [tc.vue(pano, c, f, L, H).clip(0, 255).astype(np.uint8) for c in vrais])
    coupe = {"vers": round(float(j + 1 + saut), 1), "image": j, "part": 0.45}
    params = _params(tc, t3, [{"a": 0.0, "b": 20.0, "coupe_h3": coupe}, {"a": 20.0, "b": 39.0 + saut}],
                     plan={"elements": []})
    rapport = tc.composer(params, pano, pano, [tmp_path / "g.mp4"], tmp_path / "c.mp4", dire=lambda t: None)
    g = rapport[0]
    assert g["coupe_faite"] is faite and set(g["hypotheses"]) == {"coupe", "continu", "prevu"}
    caps = np.array(g["caps"])
    if faite:                     # le transitoire retiré, le cap remesuré après le saut
        garde = np.r_[np.arange(j - t3.TRANSITOIRE), np.arange(j + t3.TRANSITOIRE + 1, n)]
        assert len(caps) == len(garde) and np.abs(caps - vrais[garde]).max() <= 0.35
    else:                         # rien de retiré, un seul plan à vitesse égale
        assert len(caps) == n and np.abs(caps - vrais).max() <= 0.35
        assert len(rapport[-1]["source"]) == n


def test_le_script_du_decor_exact_porte_le_calcul_de_l_atelier_et_la_demande(t3, tc, tmp_path):
    (tmp_path / "pano.png").write_bytes(b"\x89PNG peint")
    (tmp_path / "pano_sans_personnage.png").write_bytes(b"\x89PNG vide")
    etat = {"geometrie": {"fx_vue": 904.0}, "mesure": {"lacet": 13.0, "hauteur": 1.5},
            "groupes": [{"clips": [{"a": 0, "b": 60}]}],
            "plan": {"elements": [FEU, {"emprise": [1, 2, 1, 2], "hauteur": [0, 1], "description": "a sofa"}],
                     "personnage": {"x": 1.0, "z": 2.0}},
            "cartes": [{"nom": "leila", "personne": True, "a0": 20.0, "a1": 30.0}]}
    script = t3.construire_composite(etat, tmp_path, [b"video1"], maison=True, delai_s=1800)
    assert script.endswith("principal()\n") and "def composer(" in script and "__DEMANDE_B64__" not in script
    d = json.loads(base64.b64decode(re.search(r'b64decode\("([A-Za-z0-9+/=]+)"\)', script).group(1)))
    assert base64.b64decode(d["videos"][0]) == b"video1" and d["internet"] is False and d["delai_s"] == 1800
    assert base64.b64decode(d["pano"]) == b"\x89PNG vide" and base64.b64decode(d["peint"]) == b"\x89PNG peint"
    p = d["params"]
    # le feu et le personnage collés depuis H3 ; le canapé, non ; le personnage par son masque, pas par sa boîte
    assert len(p["boites"]) == 2 and len(p["boites_fixes"]) == 1 and p["secteur"] == [20.0, 30.0]
    assert p["lacet"] == 13.0 and p["hauteur"] == 1.5 and p["transitoire"] == t3.TRANSITOIRE
    assert t3.poids_composite(etat) == ["torchvision/hub/checkpoints/" + tc.MASKRCNN]
    assert t3.poids_composite(dict(etat, cartes=[])) == []
    assert tc.VUE_L == t3.VUE_L and tc.MARGE == t3.MARGE_ELEMENT
    assert "posez" in tc.phrase_d_echec("MASKRCNN_ABSENT /poids/x") and tc.phrase_d_echec("autre") == ""


# --- Le recollage du gros plan en mode références (08/10, spec 3 « recollage + livre », portée de l'atelier) -------

def _detections_fausses(np):
    """tests/test_atelier_gros_plan.py : une personne (colonnes 500-800), un livre qu'elle tient (il la touche), une
    chaise loin derrière, et un objet qui la touche mais sous le seuil de score."""
    def rect(y0, y1, x0, x1):
        m = np.zeros((768, 1344), np.float32)
        m[y0:y1, x0:x1] = 1.0
        return m
    return [{"label": 1, "nom": "person", "score": 0.99, "masque": rect(100, 768, 500, 800)},
            {"label": 84, "nom": "book", "score": 0.9, "masque": rect(650, 760, 790, 1000)},
            {"label": 62, "nom": "chair", "score": 0.95, "masque": rect(400, 700, 1150, 1300)},
            {"label": 47, "nom": "cup", "score": 0.3, "masque": rect(300, 360, 300, 505)}]


def test_la_silhouette_du_gros_plan_garde_le_livre_tenu_pas_la_chaise(tc):
    import numpy as np
    m, info, zone = tc.silhouette_objets(_detections_fausses(np), (768, 1344))
    # livre gardé, chaise ignorée, tasse à 0,3 sous le seuil : ni gardée ni comptée
    assert [o["nom"] for o in info["objets"]] == ["book"] and [o["nom"] for o in info["ignores"]] == ["chair"]
    assert m[700, 950] > 0.99 and m[400, 650] > 0.99
    assert m[550, 1220] == 0 and m[330, 350] == 0
    # le bord : adouci sur quelques pixels, comme masque_personne
    assert m[400, 500 - tc.ELARGI_PX - 8] < 0.01 and m[400, 500 - 20] == 0
    assert zone[700, 950] and not zone[400, 650] and not zone[550, 1220]
    # sans personne : rien, même avec un livre
    vide, info, _ = tc.silhouette_objets([d for d in _detections_fausses(np) if d["nom"] != "person"], (768, 1344))
    assert not vide.any() and info == {"objets": [], "ignores": []}


def test_le_recollage_pose_la_personne_et_son_livre_nets_sur_la_piece_floue(tc):
    import numpy as np
    rng = np.random.default_rng(5)
    qwen = rng.integers(0, 255, (768, 1344, 3), dtype=np.uint8)
    floue = rng.integers(0, 255, (768, 1344, 3), dtype=np.uint8)
    sortie, info = tc.recollage(qwen, floue, detecter_=lambda img: _detections_fausses(np))
    assert sortie.shape == qwen.shape and sortie.dtype == np.uint8
    ecart = np.abs(sortie.astype(np.float32) - qwen)
    # zone du livre < 1 : il vient de Qwen (seul le fondu du bord y touche encore) ; la chaise, de la pièce floue
    assert ecart[660:750, 810:990].mean() < 1 and ecart[300:700, 520:780].mean() < 1
    assert np.array_equal(sortie[420:680, 1170:1280], floue[420:680, 1170:1280])
    assert info["recolle"] and [o["nom"] for o in info["objets"]] == ["book"]
    assert 0 < info["part_objets"] < info["part_silhouette"] < 0.3
    # sans personne : rien n'est recollé, le rapport le dit (le gros plan de Qwen reste tel quel)
    rien, info = tc.recollage(qwen, floue, detecter_=lambda img: _detections_fausses(np)[1:])
    assert rien is None and not info["recolle"] and "pas de personne" in info["raison"]


def test_le_script_du_recollage_porte_les_deux_images_et_ses_echecs_se_disent(t3, tc):
    script = t3.construire_recollage(b"\x89PNG qwen", b"\x89PNG floue", maison=True)
    assert script.endswith("principal()\n") and "def recollage(" in script
    d = json.loads(base64.b64decode(re.search(r'b64decode\("([A-Za-z0-9+/=]+)"\)', script).group(1)))
    assert d["mode"] == "recoller" and d["internet"] is False and d["appareil"] == "auto"
    assert base64.b64decode(d["image"]) == b"\x89PNG qwen" and base64.b64decode(d["entree"]) == b"\x89PNG floue"
    assert json.loads(base64.b64decode(re.search(r'b64decode\("([A-Za-z0-9+/=]+)"\)', t3.construire_recollage(
        b"a", b"b")).group(1)))["internet"] is True
    # lancé par _tour360_ici / _tour360_modal, qui lisent tour360.phrase_d_echec
    assert "posez" in t3.phrase_d_echec("MASKRCNN_ABSENT /poids/x") and t3.phrase_d_echec("autre") == ""


def test_le_recollage_sans_torch_le_dit_sans_parler_du_decor_exact(t3, tc, tmp_path):
    # revue du 09/10 : sans torch, le recollage échouait avec la phrase du décor exact
    import os
    import subprocess
    import sys
    script = tmp_path / "recoller.py"
    script.write_text("import sys\nsys.modules['torch'] = None\n" + t3.construire_recollage(b"a", b"b", maison=True),
                      encoding="utf-8")
    res = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, encoding="utf-8",
                         errors="replace", env=dict(os.environ, FREE_AI_OUTPUT_DIR=str(tmp_path / "sortie")))
    assert res.returncode == 3 and "\nRECOLLAGE_TORCH_ABSENT " in "\n" + res.stderr
    phrase = t3.phrase_d_echec(res.stderr)
    assert "gros plan" in phrase and "décor exact" not in phrase
    # le décor exact garde la sienne ; les deux, et les poids absents, ne se relancent pas (app.gros_plan)
    assert "décor exact" in tc.phrase_d_echec("TORCH_ABSENT x")
    assert tc.phrases_durables() == {phrase, tc.phrase_d_echec("TORCH_ABSENT"), tc.phrase_d_echec("MASKRCNN_ABSENT")}


def test_le_gros_plan_recolle_est_note_au_journal_puis_juge(t3, tmp_path):
    ok = '{"visages": 1, "personnes": 1, "meme": "", "gros_plan": true, "entiere": ""}'
    juges = []

    def chat(consigne, images):
        juges.append(images[0])
        return ok
    rapport = {"objets": [{"nom": "book", "score": 0.9}], "ignores": [], "recolle": True, "part_silhouette": 0.2,
               "part_objets": 0.02}

    def gros_plan(pano, cap, fx, boite, texte, photos, graine, mode="retouche"):
        return b"\x89PNG recolle", rapport
    etat, tour = _tour(t3, tmp_path, FauxStudio(), chat=chat)
    etat["mesure"] = {"lacet": 13}
    tour.gros_plan = gros_plan
    (tmp_path / "pano_arret.png").write_bytes(b"\x89PNG arret")
    (tmp_path / "pano_sans_personnage.png").write_bytes(b"\x89PNG vide")
    p = {"action": "reading a book", "tenue": "a green gown"}
    tour._gros_plan(tmp_path / "pano_arret.png", {"x": 1.0, "z": 1.0}, 1.2, 600.0, p, [b"\x89PNG photo"], "Leila")
    # le juge voit l'image recollée, c'est elle qui est gardée ; le rapport (part de la silhouette) au journal
    assert juges == [t3._data_url(b"\x89PNG recolle")]
    assert (tmp_path / "gros_plan.png").read_bytes() == b"\x89PNG recolle"
    note = next(j for j in etat["journal"] if j["etape"] == "gros_plan_recolle")
    assert note["essai"] == 1 and note["part_silhouette"] == 0.2 and note["objets"][0]["nom"] == "book"


def _composites(studio):
    return [(c, x) for m, c, x in studio.appels if m == "POST" and c.endswith("/composite")]


def test_un_tour_continu_passe_par_le_decor_exact_avant_la_finition(t3, tmp_path):
    studio = FauxStudio()
    etat, tour = _tour(t3, tmp_path, studio)
    tour.derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    assert etat["faites"][-3:] == ["montage", "composite", "finition"]
    chemins = [c for m, c, _x in studio.appels if m == "POST"]
    assert chemins.index("/video-h3/montage") < chemins.index(_composites(studio)[0][0]) \
        < chemins.index("/video-h3/finaliser")
    assert _composites(studio)[0][0] == "/video-h3/fiches/%s/tour360/%s/composite" % ("a" * 12, etat["id"])
    c = etat["composite"]
    montage = next(j for j in reversed(etat["journal"]) if j["etape"] == "montage")["job"]
    assert c["film_h3"] == montage and etat["film"] == c["job"] != montage
    assert _finition(studio)[0][1]["job"] == c["job"]               # la 4K part du décor exact
    etat["faites"].remove("composite")                            # une reprise ne le relance pas
    tour.derouler()
    assert len(_composites(studio)) == 1 and etat["film"] == c["job"] and etat["composite"]["film_h3"] == montage


def test_un_tour_d_un_seul_groupe_a_aussi_son_decor_exact(t3, tmp_path):
    studio = FauxStudio()
    etat, tour = _tour(t3, tmp_path, studio)
    etat.update(troncons=["b" * 32], groupes=[{"clips": [{"a": 0, "b": 60}]}])
    tour.montage()
    tour.composite()
    assert etat["composite"]["film_h3"] == "b" * 32 and etat["film"] == etat["composite"]["job"]


def test_une_coupe_franche_garde_le_montage_de_h3(t3, tmp_path):
    studio = FauxStudio()
    etat, tour = _tour(t3, tmp_path, studio)
    etat.update(troncons=["b" * 32], film="b" * 32,
                groupes=[{"clips": [{"a": 0, "b": 60, "coupe_h3": {"vers": 40, "image": 50}}]}])
    tour.composite()
    assert etat["film"] == "b" * 32 and not _composites(studio) and "composite" not in etat
    assert etat["journal"][-1]["etape"] == "composite_saute"


@pytest.mark.parametrize("panne", ["refus", "echec"])
def test_un_decor_exact_en_echec_laisse_le_film_de_h3_et_le_tour_finit(t3, tmp_path, panne):
    studio = FauxStudio()
    etat, tour = _tour(t3, tmp_path, studio)
    reel = studio.__call__

    def composite_en_panne(methode, chemin, corps=None):
        if chemin.endswith("/composite"):
            if panne == "refus":
                studio.appels.append((methode, chemin, corps))
                return 409, {"detail": "Pas de carte ici."}
            code, rendu = reel(methode, chemin, corps)
            studio.jobs[rendu["id"]].update(status="failed", error="MASKRCNN_ABSENT")
            return code, rendu
        return reel(methode, chemin, corps)

    tour.appel = composite_en_panne
    tour.derouler()
    assert etat["statut"] == "fini", etat["erreur"]
    c = etat["composite"]
    assert ("409" if panne == "refus" else "MASKRCNN_ABSENT") in c["sans"] and etat["film"] == c["film_h3"]
    assert _finition(studio)[0][1]["job"] == c["film_h3"]
    assert any(j["etape"] == "composite_sans" for j in etat["journal"])
    etat["faites"].remove("composite")          # reprise : l'échec n'est pas relancé
    tour.derouler()
    assert len(_composites(studio)) == 1 and etat["film"] == c["film_h3"]


def test_le_gros_plan_refuse_deux_fois_pour_la_meme_raison_arrete_le_tour(t3, tmp_path):
    # SPEC 2, 08/10 : v15c, trois refus « pas un gros plan » de suite ; le troisième essai n'apprenait rien
    assert t3.motif_refus("pas un gros plan : la tête et les hanches") == "pas un gros plan"
    assert t3.meme_refus(["a", "a"]) and not t3.meme_refus(["a", "b"]) and not t3.meme_refus(["a"])
    assert not t3.meme_refus(["", ""])
    pas_gros = '{"visages": 1, "personnes": 1, "meme": "", "gros_plan": false, "entiere": ""}'
    faits = []

    def gros_plan(pano, cap, fx, boite, texte, photos, graine, mode="retouche"):
        faits.append(graine)
        return b"\x89PNG gros %d" % graine
    etat, tour = _tour(t3, tmp_path, FauxStudio(), chat=lambda consigne, images: pas_gros)
    etat["mesure"] = {"lacet": 13}
    tour.gros_plan = gros_plan
    (tmp_path / "pano_arret.png").write_bytes(b"\x89PNG arret")
    (tmp_path / "pano_sans_personnage.png").write_bytes(b"\x89PNG vide")
    p = {"action": "reading a book", "tenue": "a green gown"}
    with pytest.raises(t3.Arret, match="gros plan"):
        tour._gros_plan(tmp_path / "pano_arret.png", {"x": 1.0, "z": 1.0}, 1.2, 600.0, p, [b"\x89PNG photo"], "Leila")
    assert len(faits) == 2
    assert any(j.get("etape") == "meme_refus" and j.get("ou") == "gros_plan" for j in etat["journal"])


def test_le_meme_refus_apres_un_deplacement_n_arrete_pas_la_peinture(t3, tmp_path, monkeypatch):
    # dsh3-14, 08/10 : déplacée à une autre place du même cap (plus loin), le point et la boîte changent, pas `vise` ;
    # la garde du même refus repart de zéro, le déplacement étant justement la tentative de progrès
    etat = t3.nouvel_etat({"id": "a" * 12, "nom": "Salon", "genre": "decor", "description": "un salon"}, "modal",
                          personnage={"fiche": "x", "pres_de": "sofa", "action": "reading a book",
                                      "tenue": "a grey cardigan"})
    sofa = {"nom": "sofa", "genre": "meuble", "description": "a cream sofa", "emprise": [-0.5, 0.5, 3.0, 3.8],
            "hauteur": [0.0, 0.8]}
    etat.update(cartes=[{"nom": "sofa", "description": "sofa: a cream sofa", "a0": -8.0, "a1": 8.0}],
                consigne={"piece": "a living room"}, plan_valide=True, mesure={"lacet": 0.0, "hauteur": 1.5},
                geometrie={"fx_vue": 904.0, "hauteur": 1.5},
                plan={"piece": [-4.0, 4.0, -4.0, 5.0], "elements": [sofa], "personnage": {"x": -0.9, "z": 3.0}})
    (tmp_path / "pano.png").write_bytes(b"\x89PNG pano")
    places = iter([{"x": -1.2, "z": 4.0}, {"x": -0.6, "z": 2.0}])
    monkeypatch.setattr(t3.plan_piece, "place_personnage", lambda plan, pres_de, eviter=(), sens=None: next(places))
    melee = '{"personnes": 1, "autre": "", "fusion": "the sofa arm shows through her skirt"}'
    verdicts = iter([melee, melee, '{"personnes": 1, "autre": ""}'])

    def chat(consigne, images):
        return next(verdicts) if consigne == t3.CONSIGNE_PEINTURE else _chat(consigne, images)

    def personne(fid, tenue):
        fiche = {"nom": "Leila", "description": "Leila, a young woman with long dark hair"}
        return fiche if tenue is None else dict(fiche, tenue=b"\x89PNG tenue", visage=b"\x89PNG visage")
    vises = []

    def peindre(pano, cap, fx, texte, images, boite=None, graine=None):
        vises.append(cap)
        return pano, {"cap": cap, "demi": 4.0, "avant": b"vue", "apres": b"vue"}
    tour = t3.Tour(etat, tmp_path, FauxStudio(), chat, _panorama, decouper=lambda png, x0, x1: png,
                   dormir=lambda s: None, personne=personne, peindre=peindre)
    tour.personnage()
    assert len(vises) == 3 and len(set(vises)) == 1          # trois essais au même cap, sans arrêt
    assert sum(j["etape"] == "personnage_deplace" for j in etat["journal"]) == 2
    assert not any(j["etape"] == "meme_refus" for j in etat["journal"])


# --- W4 (09/10) : le gros plan et la peinture à l'arrêt passent par flux.executer -----------------------------------
# Décisions de dsh3-14 : arret=flux.arret_motif_exact, erreurs_comme_refus=False, sauter=False ; garder_refus pour
# le gros plan seulement ; la peinture du personnage n'est pas enveloppée ; les lignes du journal d'aujourd'hui
# restent ; un seul mécanisme de saut, celui de tour.json (aucun saut par flux). Noms d'étape supposés : « gros_plan », « peinture_arret »
# (docs/atelier/FLUX.md) ; la preuve du passage par flux est la fiche `<nom>.etape.json` écrite à l'acceptation.
# ROUGES sur a775d13 : les tests marqués « rouge » ; les autres sont des gardes, verts aujourd'hui, à garder verts.

W4_OK_GROS = '{"visages": 1, "personnes": 1, "meme": "", "gros_plan": true, "entiere": ""}'
W4_PAS_GROS = W4_OK_GROS.replace("true", "false")
W4_P = {"action": "reading a book", "tenue": "a green gown"}


def _w4_tour_gros_plan(t3, tmp_path, verdicts, gros_plan):
    reponses = iter(verdicts)
    etat, tour = _tour(t3, tmp_path, FauxStudio(), chat=lambda consigne, images: next(reponses))
    etat["mesure"] = {"lacet": 13}
    tour.gros_plan = gros_plan
    (tmp_path / "pano_arret.png").write_bytes(b"\x89PNG arret")
    (tmp_path / "pano_sans_personnage.png").write_bytes(b"\x89PNG vide")
    return etat, tour


def _w4_gros_plan(tour, tmp_path):
    tour._gros_plan(tmp_path / "pano_arret.png", {"x": 1.0, "z": 1.0}, 1.2, 600.0, dict(W4_P), [b"\x89PNG photo"],
                    "Leila")


def _w4_etapes(etat):
    return [j["etape"] for j in etat["journal"]]


def test_w4_le_gros_plan_passe_par_flux_et_garde_son_journal(t3, tmp_path):
    """Rouge : refusé une fois, accepté au 2e essai ; la graine suit l'essai (GRAINE + n - 1 : flux numérote à
    partir de 1), le refusé est gardé, les lignes d'aujourd'hui restent, et flux a écrit sa fiche."""
    graines = []

    def gros_plan(pano, cap, fx, boite, texte, photos, graine, mode="retouche"):
        graines.append(graine)
        return b"\x89PNG gros %d" % graine
    etat, tour = _w4_tour_gros_plan(t3, tmp_path, [W4_PAS_GROS, W4_OK_GROS], gros_plan)
    _w4_gros_plan(tour, tmp_path)
    assert graines == [t3.GRAINE, t3.GRAINE + 1]
    assert (tmp_path / "gros_plan.png").read_bytes() == b"\x89PNG gros %d" % (t3.GRAINE + 1)
    assert (tmp_path / "gros_plan_refuse_1.png").read_bytes() == b"\x89PNG gros %d" % t3.GRAINE
    assert _w4_etapes(etat).count("gros_plan_refuse") == 1 and _w4_etapes(etat).count("gros_plan") == 1
    assert (tmp_path / "gros_plan.etape.json").is_file()            # rouge sur a775d13 : pas de flux


def test_w4_une_erreur_du_gros_plan_est_sautee_sans_compter(t3, tmp_path):
    """Rouge : une ValueError (Studio en panne) n'est ni un refus ni une image gardée ; l'essai suivant change de
    graine, comme aujourd'hui (erreurs_comme_refus=False)."""
    graines = []

    def gros_plan(pano, cap, fx, boite, texte, photos, graine, mode="retouche"):
        graines.append(graine)
        if len(graines) == 1:
            raise ValueError("l'image du Studio a échoué : délai dépassé")
        return b"\x89PNG gros"
    etat, tour = _w4_tour_gros_plan(t3, tmp_path, [W4_OK_GROS], gros_plan)
    _w4_gros_plan(tour, tmp_path)
    assert graines == [t3.GRAINE, t3.GRAINE + 1]
    assert not list(tmp_path.glob("gros_plan_refuse_*")) and "gros_plan_refuse" not in _w4_etapes(etat)
    assert (tmp_path / "gros_plan.etape.json").is_file()            # rouge sur a775d13


def test_w4_garde_le_meme_motif_deux_fois_arrete_avec_la_phrase_d_aujourd_hui(t3, tmp_path):
    """Garde (vert aujourd'hui) : l'Arret de flux (« gros_plan n'a pas pu être fait ») est réécrit avec la phrase
    d'aujourd'hui ; « meme_refus » (ou = gros_plan) reste au journal ; une erreur entre deux refus du même motif
    n'empêche pas l'arrêt (ESSAIS_PEINTURE = 3 : refus, erreur, refus)."""
    appels = []

    def gros_plan(pano, cap, fx, boite, texte, photos, graine, mode="retouche"):
        appels.append(graine)
        if len(appels) == 2:
            raise ValueError("l'image du Studio a échoué")
        return b"\x89PNG gros %d" % graine
    etat, tour = _w4_tour_gros_plan(t3, tmp_path, [W4_PAS_GROS, W4_PAS_GROS], gros_plan)
    with pytest.raises(t3.Arret) as exc:
        _w4_gros_plan(tour, tmp_path)
    assert str(exc.value) == "Le gros plan de Leila n'a pas pu être fait : ce n'est pas un gros plan"
    assert len(appels) == 3
    assert any(j["etape"] == "meme_refus" and j.get("ou") == "gros_plan" for j in etat["journal"])
    assert sorted(p.name for p in tmp_path.glob("gros_plan_refuse_*")) == ["gros_plan_refuse_1.png",
                                                                          "gros_plan_refuse_3.png"]


def test_w4_garde_aucun_saut_par_flux_un_gros_plan_redemande_est_refait(t3, tmp_path):
    """Garde (vert aujourd'hui, ROUGE avec un branchement naïf) : un seul mécanisme de saut, celui de tour.json.
    Redemandé avec les mêmes entrées (reprise de l'étape « personnage »), le gros plan est refait : flux.executer ne
    doit pas le rendre depuis gros_plan.etape.json : le tour appelle flux.executer(…, sauter=False) (W4 3c)."""
    appels = []

    def gros_plan(pano, cap, fx, boite, texte, photos, graine, mode="retouche"):
        appels.append(graine)
        return b"\x89PNG gros %d" % len(appels)
    etat, tour = _w4_tour_gros_plan(t3, tmp_path, [W4_OK_GROS, W4_OK_GROS], gros_plan)
    _w4_gros_plan(tour, tmp_path)
    _w4_gros_plan(tour, tmp_path)
    assert len(appels) == 2 and (tmp_path / "gros_plan.png").read_bytes() == b"\x89PNG gros 2"
    assert "saute" not in _w4_etapes(etat)


def _w4_tour_arret(t3, tmp_path, verdicts, peindre):
    reponses = iter(verdicts)
    etat, _ = _tour(t3, tmp_path, FauxStudio())
    etat["mesure"] = {"lacet": 13}
    (tmp_path / "pano_sans_personnage.png").write_bytes(b"\x89PNG vide")
    tour = t3.Tour(etat, tmp_path, FauxStudio(), lambda consigne, images: next(reponses), _panorama,
                   decouper=lambda png, x0, x1: png, dormir=lambda s: None, peindre=peindre)
    return etat, tour


def test_w4_la_peinture_a_l_arret_passe_par_flux_sans_garder_ses_refus(t3, tmp_path):
    """Rouge : refusée une fois, acceptée au 2e essai ; aucun fichier refusé (garder_refus=False, comme
    aujourd'hui), le journal d'aujourd'hui reste, flux a écrit sa fiche."""
    graines = []

    def peindre(pano, cap, fx, texte, images, boite=None, graine=None):
        graines.append(graine)
        return b"\x89PNG arret %d" % graine, {"cap": cap, "demi": 4.0, "avant": b"vue", "apres": b"vue"}
    melee = '{"personnes": 1, "autre": "", "fusion": "the throne shows through her skirt"}'
    etat, tour = _w4_tour_arret(t3, tmp_path, [melee, '{"personnes": 1, "autre": ""}'], peindre)
    tour._peindre_arret({"x": 1.0, "z": 1.0}, 1.2, 600.0, "a green gown", [b"\x89PNG photo"], "Leila")
    assert graines == [t3.GRAINE, t3.GRAINE + 1]
    assert (tmp_path / "pano_arret.png").read_bytes() == b"\x89PNG arret %d" % (t3.GRAINE + 1)
    assert not list(tmp_path.glob("*_refuse_*"))
    assert _w4_etapes(etat).count("peinture_arret_refusee") == 1
    assert _w4_etapes(etat).count("personnage_arret_peint") == 1
    assert (tmp_path / "peinture_arret.etape.json").is_file()       # rouge sur a775d13


def test_w4_garde_la_peinture_a_l_arret_refusee_deux_fois_garde_sa_phrase(t3, tmp_path):
    """Garde (vert aujourd'hui) : le même motif deux fois (chiffres compris : motif_refus, pas les familles)
    arrête avec la phrase d'aujourd'hui et « meme_refus » (ou = peinture_arret)."""
    def peindre(pano, cap, fx, texte, images, boite=None, graine=None):
        return b"\x89PNG arret", {"cap": cap, "demi": 4.0, "avant": b"vue", "apres": b"vue"}
    melee = '{"personnes": 1, "autre": "", "fusion": "the throne"}'
    etat, tour = _w4_tour_arret(t3, tmp_path, [melee, melee], peindre)
    with pytest.raises(t3.Arret) as exc:
        tour._peindre_arret({"x": 1.0, "z": 1.0}, 1.2, 600.0, "a green gown", [b"\x89PNG photo"], "Leila")
    assert str(exc.value).startswith("Leila n'a pas pu être peinte là où elle s'arrête : un meuble se mêle")
    assert any(j["etape"] == "meme_refus" and j.get("ou") == "peinture_arret" for j in etat["journal"])
