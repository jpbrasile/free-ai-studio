# Idées prises à Director-Studio

Ce que nous avons appris de [github.com/ai2764/Director-Studio](https://github.com/ai2764/Director-Studio)
(branche `main`, commit `5f6b68811add38d3627a36bf9e13b6dfa05a26ab`, relevé le 08/10/2026).

- **Le dépôt n'a PAS de licence** (l'API GitHub ne lui en connaît aucune, 08/10/2026). On le lit pour les idées ;
  on n'en copie **aucun code**, aucun texte d'invite, aucun schéma tel quel.
- **Ils font de la continuation simple** : un clip repart de la dernière image du précédent, ou de 22 images de
  contexte. Nous avons pris d'abord le difficile : les maîtres figés (PLAN 21.2, points 2 et 3) et le tour 360°
  (`docs/PLAN_DEUX_MODES.md`).
- **On emprunte leur tenue des comptes, pas leur méthode vidéo** : états, raisons de blocage, empreintes, contrôles
  avant soumission. Leur façon d'enchaîner les clips contredit notre skill (section 2 ci-dessous).

Les modules cités ci-dessous existent dans ce commit (arborescence relevée le 08/10). Le contenu de chaque idée a
été relevé par le contrôleur (dsh3-14), pas relu ligne à ligne pour ce document.

## 1. Les idées, une par une

| Leur idée | Ce qu'elle fait | Notre plus proche | Empruntée | Où chez nous |
|-|-|-|-|-|
| Schéma `Shot` (`backend/app/core/projects/models.py` : `Project`, `Shot`, `PromptSections` ; synchronisé par `core/jobs/shot_sync.py`) : `refs[]` indexés, `status`, `blocked_reasons`, `duration_s`, `video_context` | Un plan est une fiche typée : ses références numérotées, son état, pourquoi il est bloqué, sa durée, d'où il repart | `tour360.py` : les cartes d'un clip (`_choisir_sujets`, `invite_clip`) ; `film_auto.py` : `Film.derouler` | **plus tard** (décision c9, 09/10) : touche tour360.py, film_auto.py, app.py et le format de tour.json enregistré, migration de travaux vivants ; premier pas seulement, sans changement de format : `blocked_reasons` = les fautes de storyboard_review, rangées dans le `.etape.json` du plan (`flux.py`) | PLAN 21.2 point 3 (la scène comme unité) |
| `video_context` (`pipelines/h3_ref2va/video_context.py`) | La source d'un clip enchaîné est figée par son sha256, lue avant la cible ; `carry_audio` désactivé | `tour360_chaine.demande_groupe` (enchaînement par le latent) ; `video_h3.preparer_prolonger` | **oui** pour la source figée par empreinte ; **non** pour le son coupé (contradiction 4) | PLAN 21.2 point 7 (provenance hachée) |
| `storyboard_review` (`agents/director/storyboard_review.py`) | Relit le découpage avant tournage ; sépare les `issues` (bloquantes) des `warnings` | `video_h3.verifier_plans`, `video_h3.verifier_ordre` | **oui** (décision c9, 09/10), après W2 : réutilise `controle_h3` une fois branché ; bloquant = règles de niveau faute seulement, chacune appuyée sur un cas réel rejoué ; `ecart_connu` = avertissement ; mesure sur les 16 films jugés, aucun faux blocage d'un film accepté (conception : `docs/atelier/STORYBOARD_REVIEW.md`) | PLAN 21.2 point 4 (juge en deux étages) ; M17 |
| `video-qc` (`agents/director/guides/video-qc.md`) : verdict `usable_with_trim` | Un clip peut être gardé en le coupant ; la cause du défaut est diagnostiquée avant de rejouer | `video_h3.defaut_de_lumiere` ; juge du tour (`tour360.verdict_peinture`, `verdict_gros_plan`) | **oui** : c'est la spec 2, en cours chez dsh3-06 | M17 ; PLAN 21.2 point 5 (candidats et escalade) |
| `prompt_repair` (`agents/director/prompt_repair.py`) | Retouche une invite champ par champ ; s'arrête si une retouche ne fait « pas de progrès » | les essais refaits avec les défauts du juge renvoyés (`film_auto.py`), sans garde de non-progrès | **oui pour la garde** de non-progrès ; la retouche champ par champ, non | PLAN 21.2 point 5 (escalade à 3 tours) |
| `transitions` / `assert_h3_submittable` (`core/projects/transitions.py`) | Contrôle une demande H3 avant de la soumettre : refus net plutôt qu'un calcul perdu | `video_h3.controler_suite`, `tour360.valider_etape` | **oui** | M6 (invite modifiée) ; M17 |
| `layouts` (`core/projects/layouts.py`, `pipelines/qwen21_layout`) | États de revue d'une image de départ et chaîne de ses révisions ; départ depuis la dernière image d'un clip | `tour360.valider_plan`, `tour360.valider_etape` ; mode contrôle (M1) | **partiel** (décision c9, 09/10) : la chaîne des révisions seulement (une liste de sha256 par étape, `flux.py`), après W4 ; les états de revue existent déjà (mode contrôle M1) ; **NON** pour le départ depuis la dernière image d'un clip (PLAN 21.1 : une référence ne pointe jamais vers la sortie d'un clip) | M1, M2, M4 |
| `AssetCoverageReview` | Vérifie que chaque élément nommé dans un plan a son image de référence | `tour360.controler_cartes` (`consigne_controle_cartes`, `lire_controle_cartes`) ; règle du skill : chaque élément nommé a sa carte dans le clip | **oui**. Audit du 09/10 : tenu par construction dans le tour, sauf une carte lâchée en silence au-delà de 7 sujets / 9 images ; PAS tenu dans le film (d151 plan 1 : « lantern » sans carte). Refus avant soumission : `controle_h3` §3 bis ; correctif à la cause chez dsh3-06, W2 (film : faire la carte ou bloquer le plan ; tour : réduction dite ou refus) | M6 ; M17 |
| `script_hash` | Empreinte du texte du film : un découpage changé se voit | `tour360.SIGNATURE_INVITES` (empreinte du code qui écrit les invites, pas du texte du film) | **oui** | PLAN 21.2 point 7 |
| sha256 du workflow (`api/h3_workflow_profiles.py`) | Empreinte du graphe ComfyUI envoyé : on sait avec quel graphe un clip a été fait | rien : graine, invite et poids par travail, pas le graphe (PLAN 21.1, ligne « Provenance ») | **oui** | PLAN 21.2 point 7 |
| `casting_service` (`agents/director/casting_service.py`) | Choisit les acteurs et leurs références | fiches `config/h3-fiches/<id>/`, vues de tenue `video_h3.VUES_TENUE`, `tour360.roles_personne` | **non** : le nôtre est plus strict (2 gros plans du visage + 2 en pied, rien d'autre ; skill §3) | — |
| `chat_orchestrator` (`agents/director/chat_orchestrator.py`) | Une conversation pilote le projet : chaque demande devient une action outillée | les routes d'étape du tour (M2) | **pas maintenant** (décision c9, 09/10) : chaque étape doit d'abord passer par `flux.py` sous un nom stable, et une phrase mal lue lancerait une action payante ou sur la carte ; à revoir quand flux couvre le tour, en lecture seule (Claude propose, le propriétaire clique) | M8 (page du tour sous contrôle) |
| Registre de pipelines (`pipelines/registry.py`) | Chaque chaîne (acteur, accessoire, scène, Ref2VA…) s'enregistre sous un nom | les modules du Studio appelés par leurs routes | **non** | — |
| API MiniMax payante (`integrations/minimax_h3.py`) | H3 chez MiniMax, à l'appel | H3 dans ComfyUI, chez Modal ou sur la carte d'ici | **non** : rien de payant (PLAN 21.3). Seules ses **limites** sont reprises comme bornes de contrôle : ≤ 9 images, ≤ 3 sons / 15 s, 7 000 caractères d'invite, nombre d'images d'un clip de la forme 17k+5, de 5 à 362 (même grille que notre `LONGUEURS` = 124 + 17k, `video_h3.py`) | contrôle avant soumission (ligne `transitions`) |

## 2. Les six contradictions avec notre skill `h3-syntaxe`

Leur méthode s'écarte de notre skill sur six points. **Notre skill l'emporte tant qu'un rejeu chez nous ne dit pas
le contraire** (même graine, un seul changement, rendu regardé).

| Chez eux | Notre skill (`.claude/skills/h3-syntaxe/SKILL.md`) |
|-|-|
| `<Picture N>` sans rôle dans le temps | Une image concrète dit sa place : `<Picture 2> is the first frame of [Shot 1]`, `the shot ends on <Picture 3>` (§3) |
| `retention_analysis` en texte libre | Une ligne par étiquette, marqueurs fixes : `fully_preserved`, `partially_preserved`, `attribute_transfer`, `weak_reference` (§3) |
| Musique donnée en référence audio | `non_diegetic_music` reste `N/A` dans un tour ; la musique se pose après, sous la vidéo finie (§5, §3 bis « Finir un tour ») |
| Son porté désactivé (`carry_audio`) | Le son porté par le latent est gardé ; vérifié : ce n'est pas lui qui fait le ton continu (§5) |
| Départ depuis la dernière image du clip précédent | Enchaînement par le latent, pas par les images décodées (§3 bis) ; aucune référence ne pointe vers la sortie d'un clip (PLAN 21.1) |
| Pas d'identifiant de locuteur `(S1)` | Locuteur : identité stable + `(S1)`, réplique `<d>[English] …</d>` (§5) |

## 3. Ce qui n'est PAS venu d'eux

**Le plan B du gros plan (mode `references`, v15d, 08/10) vient de notre diagnostic du masque**, pas de
Director-Studio : sous un masque haut et étroit, Qwen peignait une personne entière (v15b, v15c, « pas un gros
plan ») ; sans masque, la pièce vide floue et les photos du personnage ont donné un gros plan accepté au premier
essai (`tour360.texte_gros_plan_refs`, `tour360.cadre_gros_plan`). Ne pas le leur attribuer.
