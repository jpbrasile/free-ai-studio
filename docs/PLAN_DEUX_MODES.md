# Tour 360° : deux modes, automatique et sous contrôle

Demande du propriétaire (08/10/2026) : « i want studio to operate in 2 modes : automatic and with my control where
each steps can be suppress, modified, visualize » ; « create a to do plan for implementing that, with tasks
advancement control ».

## Ce que l'on construit

- **Automatique** : le tour d'aujourd'hui, du texte ou de la photo jusqu'au film fini, sans s'arrêter (sauf le plan
  au sol, qui attend déjà sa validation).
- **Sous contrôle** : le tour s'arrête après CHAQUE étape (`statut` « à valider », comme le plan aujourd'hui). La page
  montre ce que l'étape a produit ; le propriétaire choisit :
  - **voir** : images, plan, textes, invites, clips de l'étape, avec leurs mesures (durée, coût, verdicts) ;
  - **modifier** : ce que l'étape permet (tableau ci-dessous), puis valider ;
  - **refaire** : la même étape, autre graine ou consigne corrigée ;
  - **supprimer** : sauter l'étape quand elle est facultative (personnage, 4K, fluidité, musique, compression) ;
  - **valider** : le tour passe à l'étape suivante.
- Le mode se choisit au lancement et peut changer en cours de route (passer en automatique pour finir).

## Étapes du tour et ce que chacune permet

| Étape (`Tour.ETAPES`) | Voir | Modifier | Supprimer |
|-|-|-|-|
| consigne | texte de la pièce, ambiance | le texte | non |
| mesure | champ, hauteur caméra, grille | champ, hauteur | oui (mode texte) |
| plan | vue de dessus | déjà possible (chat, route `plan`) | non |
| panorama | panorama, vues clés | refaire (graine), remplacer par un fichier | non |
| cartes | chaque carte et sa description | description, retirer une carte, refaire une carte | non |
| personnage | place sur le plan, vue peinte à 100 %, verdict du juge, **carte de différence avant / après** (nulle hors du masque), taille en pixels contre la taille attendue | place, geste, tenue ; accepter une peinture refusée | oui |
| troncons | invite, références et épingles de chaque clip ; aperçus (plusieurs graines) ; puis le clip et ses **mesures** (écart au panoramique exact hors du personnage, dérive d'exposition d'un mur, images figées en fin, caps aux épingles) | texte d'une invite, retirer une référence ; choisir la graine d'un aperçu ; refaire un groupe | non |
| montage | le film monté, une mesure par jointure (texture, luminosité) | — | non |
| finition | décor exact recollé hors du personnage, 4K, 60 i/s, musique, compression, chacun | réglages, style de musique | chaque morceau |

## Tâches

Statuts : `à faire`, `en cours`, `fait` (code + tests), `vérifié` (rejoué en vrai depuis le Studio, rendu regardé).
Une tâche ne passe `fait` que si sa preuve passe : `python scripts/avancement.py` lance chaque preuve et refuse un
statut que sa preuve ne tient pas. **Et que si sa revue est conforme** (propriétaire, 08/10 : « add a reviewer of job
done correctly after each major steps », réponse « Both ») : après chaque tâche,
`python scripts/revue_tache.py <Mn> <fichiers changés>` fait relire la tâche par le relecteur z.ai (glm-5.3-flash,
lecture seule, copie des seuls fichiers nommés) ; il écrit `docs/revues_plan/<Mn>.md`, terminé par
`VERDICT: CONFORME` ou `VERDICT: NON CONFORME`. Sans `CONFORME`, `avancement.py` refuse « fait ».

| # | Tâche | Preuve | Statut |
|-|-|-|-|
| M1 | État : `mode` (« auto » / « controle ») au lancement et à l'import ; en contrôle, `derouler` s'arrête après chaque étape non validée (`Attente`, statut « à valider », `etape_a_valider`) | `tests/test_tour360.py::test_le_mode_controle_s_arrete_apres_chaque_etape` | fait |
| M2 | Routes génériques : `GET …/tour360/{tid}/etape/{nom}` (ce qu'elle a produit), `POST …/etape/{nom}/valider`, `…/refaire`, `…/sauter` (refusé si non facultative), `…/mode` | `tests/test_video_h3.py::test_les_routes_d_etape_du_tour` | en cours |
| M3 | Voir : chaque étape écrit ce qu'elle montre (`etat["vues_etapes"][nom]` : fichiers du dossier du tour et données) | `tests/test_tour360.py::test_chaque_etape_dit_ce_qu_elle_montre` | à faire |
| M4 | Modifier consigne, mesure, cartes (description, retrait, refaire une carte) | `tests/test_tour360.py::test_modifier_consigne_mesure_cartes` | à faire |
| M5 | Personnage : déplacer sa place, changer geste et tenue, accepter une peinture refusée, supprimer le personnage | `tests/test_tour360.py::test_modifier_ou_supprimer_le_personnage` | à faire |
| M6 | Tronçons : voir et modifier l'invite d'un clip, retirer une référence, refaire un groupe (autre graine), aperçu `apercu` | `tests/test_tour360.py::test_modifier_une_invite_et_refaire_un_groupe` | à faire |
| M7 | Finition : chaque morceau supprimable ou refait, son résultat visible | `tests/test_tour360.py::test_chaque_morceau_de_finition_se_saute_ou_se_refait` | à faire |
| M8 | Page : choix du mode au lancement ; liste des étapes avec leur état ; panneau « voir » ; boutons valider / modifier / refaire / supprimer | `tests/test_video_h3.py::test_la_page_du_tour_sous_controle` | à faire |
| M9 | Rejeu réel du château en mode contrôle depuis le Studio, carte d'ici par la file : chaque étape vue, une invite modifiée, un groupe refait, finition sans musique | rendu regardé par le propriétaire (journal du tour cité dans PLAN.md) | à faire |
| M10 | Rejeu réel en automatique, même tour : aucun arrêt hors plan | journal du tour sans « à valider » hors plan | à faire |
| M11 | Skill et docs : `docs/DECOR_360.md` (les deux modes) ; FRICTIONS si une gêne est vue au rejeu | relu | à faire |
| M12 | Personnage, voir : carte de différence vue avant / après peinture, part de pixels changés HORS du masque (doit être 0), taille du personnage en pixels contre focale × 1,7 m ÷ distance ; refus si hors masque > 0 | `tests/test_tour360.py::test_la_peinture_ne_change_rien_hors_du_masque` | à faire |
| M13 | Tronçons, voir : mesures de chaque clip contre le panoramique exact (`pano_pan.py`) — écart hors d'un masque du personnage dilaté, luminosité d'un pan de mur image par image, nombre d'images figées en fin de clip, cap réel aux épingles ; montrées à l'étape et dans le journal | `tests/test_tour360.py::test_chaque_clip_a_ses_mesures_contre_le_pan_exact` | à faire |
| M14 | Aperçu sous contrôle : N graines en `apercu` (3-4), le propriétaire choisit, le clip final est rendu avec la graine choisie ; la page dit qu'un aperçu ne prédit pas le final (même graine, autre taille = autre prise) et ne juge que placement, rythme et décor | `tests/test_tour360.py::test_l_apercu_rend_plusieurs_graines_et_garde_le_choix` | à faire |
| M15 | Étape « décor exact » du Studio, entre montage et finition (avant la 4K) : `scripts/decor360/composite_vivant.py` porté dans `sandbox-manager` (`tour360_composite.py`) — cap réel de chaque image de H3 hors des boîtes vivantes, tout le tour refait à vitesse égale depuis `pano_sans_personnage.png`, boîtes 3D du vivant (éléments du plan dont la description dit feu ou eau, personnage) collées depuis l'image de H3 la plus proche en cap, tournée au cap voulu ; film A/B et rapport (`sans_h3`, dérive par groupe) montrés à l'étape (M3) ; facultative et sautable en contrôle. Essai fait sur v9 le 08/10 (CPU, 30 s pour 13,5 s d'aperçu ; plus aucun pas hors ligne, saut de la coupe compris) : « it works » (propriétaire). Porté le 08/10 par un agent (étape « composite » après montage ; carte d'ici par sa file, Modal sur L4 ; sautée pour un tour à coupe franche ; détecte une coupe annoncée que H3 n'a pas faite, v13c) : v14 et v12 rejoués hors Studio = composites validés à l'image près ; jamais tourné dans le conteneur ni chez Modal ; poids Mask R-CNN à poser à la main dans `/poids/torchvision/hub/checkpoints/` de comfy-maison | `tests/test_tour360.py::test_le_decor_exact_refait_la_piece_et_garde_le_vivant` + rejeu Studio regardé | en cours |
| M17 | Relecteur du Studio après chaque étape majeure (panorama, cartes, personnage, tronçons, montage, finition) : `Tour.relire(nom)` rend {verdict ok/refus, constats, mesures} rangé dans `vues_etapes[nom]["revue"]` — d'abord les contrôles calculés (M12, M13, caps, durées, fichiers présents et lisibles), puis un juge de vision sur ce que l'étape montre (même forme que `verdict_peinture`, `controler_cartes`). Automatique : un refus refait l'étape une fois, puis arrête le tour avec la raison ; sous contrôle : le verdict est montré avant « valider » | `tests/test_tour360.py::test_chaque_etape_majeure_est_relue_et_un_refus_arrete_ou_refait` | à faire |
| M16 | Aperçu rapide : option du tronçon d'aperçu avec l'ajout 8 pas (lightx2v Turbo, euler/simple, cfg 1), mesuré contre l'aperçu actuel (temps, placement) avant de le garder | `tests/test_tour360_chaine.py::test_l_apercu_rapide_prend_l_ajout_8_pas` + mesure de temps citée | à faire |

Idées de Director-Studio utiles à M1, M2, M6, M8 et M17 (états, raisons de blocage, contrôle avant soumission, couverture des références) : `docs/IDEES_DIRECTOR_STUDIO.md`.

Ordre : M1 → M2 → M3 (le socle), puis M4 à M7 dans l'ordre du tour, M8 en dernier pour le code, puis M9, M10, M11.
M17 suit M3 (il lit `vues_etapes`) et prend M12 / M13 comme premiers contrôles. M12 et M13 rejoignent M3 (« voir » sans mesure ne sert pas à juger) ; M14 avec M6 ; M16 après M10, sur
mesure seulement. M15 passe avant (propriétaire, 08/10 : l'essai marche, au plan du Studio) : il ne dépend que du
montage, sa vue rejoint M3 quand M3 sera fait.

Pas prioritaire (propriétaire, 08/10 : « add to plan, it is not a priority ») :
- **Compression d'un aperçu** : v9 et v10 finissent sur « La compression a échoué : … la qualité mesurée ne
  suffisait pas » (`montage._compacter_av1_qualite` : AV1 CRF 34 puis 30, gardé seulement si PSNR Y ≥ 41 dB, pire
  image ≥ 40 dB ET plus petit que l'original). Pas une panne : le film est gardé tel quel ; mais le travail est marqué
  « failed » et ses essais (PSNR, Mo) ne sont rangés nulle part, on ne sait pas lequel des deux seuils a manqué. À
  faire : ne pas compresser un `apercu` (rien à gagner à 448 × 256), statut « sauté » et essais dans le journal du
  tour quand rien n'est gagné.

## Apports du plan « MiniMax H3 best settings plan » (doc du 08/10)

Repris ici ce qui touche le tour ; ses étiquettes de preuve sont les siennes (Tested / Official / Author / Inferred),
rien n'est mesuré dans le Studio tant qu'une tâche ne l'a pas fait.
- **Le décor identique se garantit par recollage, pas par la génération** (Inferred, chaîne entière jamais publiée) :
  fond exact hors d'un masque doux du personnage et de son ombre → M15. Notre tour tourne sur place : la vue exacte
  de chaque image se calcule (`vues_pano.vue` au cap mesuré), ce que le doc réserve au plan fixe.
- **Contrôle « différence nulle hors du masque »** à l'étape des images clés → M12. Il aurait arrêté la robe
  transparente du v7 (le recollage `coller` gardait le banc DANS le masque ; corrigé le 08/10).
- **Un aperçu ne prédit pas le final** à une autre taille, même graine (doc, Stage 3) → la page le dit (M14).
- **Mesures du plan d'essai** (écart au fond hors masque, dérive d'exposition, épingle du milieu, images figées) → M13.
- **Jointures** : texture qui croît d'environ 1,3× par jointure sans traitement (Author, H3-Multishot) ; à surveiller
  sur nos 6 tronçons par groupe → mesure de jointure à l'étape montage.
- **Licences** (doc, non juridique) : Qwen-Image 2.1 est sous Qwen Research License (pas d'usage commercial) ;
  à dire au propriétaire avant toute vente d'un tour, sans changer de modèle seul (décision du 05/10 : références =
  Qwen 2.1).
- Non repris : pose par Fisher Pose / VNCCS, passe d'ombre FLUX.2 klein, raffinage LTX-2.5, verrou de décor par
  inpainting vidéo (non testé avec épingles), Herrgott/tritant (le Studio enchaîne par le latent, déjà mesuré).
Rien n'est commité ni poussé sans demande.
