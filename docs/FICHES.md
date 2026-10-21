# Fiches de personnage

Une fiche, c'est un personnage : son portrait de face, ses autres angles, et pour chaque tenue une photo en pied et des
vues. Tout se fait depuis la page `/video-h3`. Le moteur se choisit dans la liste « images de fiche » : « maison »
(Qwen-Image 2.1 sur la carte d'ici, 0 $) est proposé d'abord, et le routeur (Gemini) reste au choix. L'un ne prend
jamais le relais de l'autre.

## Le juge des images

Chaque image dessinée est relue par un juge vision, Groq (`GROQ_VISION_MODEL`, `qwen/qwen3.8-27b` par défaut). La clé
`GROQ_API_KEY` vient de l'environnement de sandbox-manager.

- **Questions.** Le juge répond vrai ou faux à des questions fermées : une seule personne, le même visage que le
  portrait, la tenue, la tête tournée ou de face, le cadre, pas de texte. C'est le code qui décide.
- **Cadence.** Un appel toutes les 65 s au plus.
- **Arrêts.** Un 429 arrête net. Un juge muet ou une réponse illisible arrête aussi : rien n'est posé.
- **Journal.** Chaque verdict ajoute une ligne à `juge.jsonl`, dans le dossier de la fiche : vue, essai, graine,
  moteur, réponses, fautes, ok.

## Vues de tenue par Qwen

**Le problème.** Une vue de 3/4 demandée en texte à Qwen (« tournée de 45 degrés ») sort de face. On fait donc
autrement : la photo de la tenue est reprise par Qwen avec la LoRA des angles.

**Ce que la route fait.** `POST /video-h3/fiches/{fid}/tenue` avec `{tenue, ou: "maison"}` fabrique la photo et les
vues, puis les juge.

**Recette, banc des angles du 20/10 :**

- **LoRA.** `multiple_angles_v2_step1500.safetensors`, force 0,9, 40 pas.
  - Elle se trouve dans `~/.cache/free-ai-studio/poids/loras/`, monté sur `/poids/loras`.
  - Son empreinte sha256 est vérifiée sur la carte avant le dessin. Si elle ne correspond pas : `LORA_ALTEREE`, et
    rien n'est dessiné.
- **Invite.** `<mva> front-right quarter view, eye-level shot`, ce qui fait 60°. Le gros plan du visage ajoute
  ` close-up`.
  - À 30°, la tête ne tourne pas.
- **Cadre.** La LoRA garde le cadre de l'image de départ. Pour le gros plan du visage, la photo en pied est donc
  d'abord recadrée en buste carré 1024 × 1024 sur la carte.
- **Graine.** C'est la graine qui décide : au banc, une sur deux tournait. Une vue de 3/4 a donc 3 essais, chacun avec
  une graine neuve, et chacun est jugé (la tête doit être tournée). Si les 3 sont refusés : 422, avec les fautes et la
  graine de chaque essai.
- **Vues de face.** Elles gardent le chemin d'avant : le portrait et la photo de tenue sont joints.
- **Où.** Avec le routeur, ni la LoRA ni le recadrage. Chez Modal, jamais.

**Validée le 20/10** sur trois fiches (le prince, dame Morgane, Hermione), en choisissant à l'œil sur planche contact :

- **3/4.** LoRA v2 à 60°, force 0,9. Les vues retenues tournent le corps et la tête, du même côté pour les trois
  personnages.
- **Gros plan.** Toujours à partir du buste recadré. Sans recadrage, la LoRA garde le cadre de la photo en pied, et on
  obtient un plan à la taille, pas un gros plan.
- **Graine.** C'est elle qui décide. Avec les mêmes graines (11, 7, 123), une vue tourne franchement, une autre à
  peine, une troisième part de l'autre côté. D'où 3 essais par vue.
- **Ratés.** 3 dessins sur 17 étaient ratés (une tête de mannequin, un fond bruité, un objet sans personne). Les 3
  essais par vue suffisent à les écarter.

## Poser un fichier retenu

Une image choisie à la main se pose sans dessin ni juge :

- `POST /video-h3/fiches/{fid}/tenue/{vue}` avec `{tenue, image}`.
  - `vue` vaut `photo` (la photo en pied de la tenue) ou une vue : `visage_face`, `visage_trois_quarts`,
    `pied_face`, `pied_trois_quarts`.
  - La photo se pose avant ses vues.
- `DELETE /video-h3/fiches/{fid}/tenue/{vue}?tenue=…` retire une vue. Retirer la photo emporte aussi toutes ses vues.

## Consignes en anglais

Décision du propriétaire (20/10) : « le llm fonctionne mieux en anglais qu'en français ». Toute consigne qu'une fiche
ou un lieu envoie à un modèle est donc en anglais. Cela vaut pour l'image (objet, objet à vues, pose, personne,
planche, photo et vues de tenue, plaque et vue d'un décor), pour le juge et pour le chat (lieu, sous-titres).

- **Ce qui reste en français** : les textes affichés au propriétaire sur la page, les sous-titres demandés au chat, et
  les descriptions écrites par l'utilisateur.
- **Garde-fou** : le test `test_lot8_les_consignes_envoyees_aux_modeles_sont_en_anglais` construit chaque consigne
  avec une description anglaise. Il refuse tout mot-témoin français et tout accent. Une réplique citée entre « »
  n'est pas vérifiée.
- **Animal** : un animal est une fiche « objet » à vues, sans champ à part. Sa planche dit, sous condition : « If the
  object is an animal: exactly four views of the same animal, each whole from ears to hooves, the second a strict
  side profile of its whole flank. »
- **Images d'un film (lot 9)** : les images de départ, de coupe et de fin (`demande_image`, `PREFIXE_DEPART`,
  `PREFIXE_FIN`, `CONSIGNE_COUPE`, `CONSIGNE_LIEU`, `CONSIGNE_RETOUCHE`, `CONSIGNE_FIN`…) sont en anglais, ainsi que
  le préfixe de la page. Les lecteurs (`_CONSIGNE_DE_L_IMAGE`, `_AMELIORATIONS`, `reformuler_depart`,
  `retouche_qwen._JOINTE`) lisent les deux langues : un scénario d'avant le lot, avec son préfixe français et ses
  « images jointes 1 à 2 », se lit encore (`test_lot9_un_scenario_d_avant_le_lot_se_lit_encore`).
- **Encore en français** : la demande d'image de `tour360.py` (« Ajoute à cette photo de %s une seule personne… »),
  hors du lot 9.

## Plaque d'un lieu refusée ou non jugée

`POST /video-h3/lieu` dessine la plaque, puis la fait juger, avec 2 essais. Une plaque refusée ou non jugée n'est
jamais perdue :

- **Avec une fiche du lieu** : la plaque va dans `refusees/` de la fiche (vue `plaque`, `plaque_e<n>[_nonjuge].png`),
  et sa ligne dans `juge.jsonl` (fautes, ou motif du juge muet).
- **Sans fiche** (refusée à chaque essai, ou arrêt) : elle va dans un dossier daté,
  `config/h3-plaques-refusees/<date>-<hex>/`, avec son propre `juge.jsonl`. La réponse nomme ce dossier dans
  `refusees`. Depuis le lot 10, la réponse et chaque ligne de `juge.jsonl` portent aussi le `nom` et la
  `description` que le chat a écrits. Une plaque retenue plus tard se pose avec son texte : `POST /video-h3/fiches`
  (genre `decor`, ce nom, cette description), puis `POST /video-h3/fiches/<id>/images/face {image}`.
- La fiche du lieu garde le nom anglais que le chat lui donne (décision du propriétaire, 20/10).
- **Pas de refus pour un nombre (lot 10)** : le juge de la plaque ne compte pas les éléments répétés (fenêtres,
  créneaux, marches, colonnes, arbres). La consigne le lui dit, et `video_h3.fautes_sans_compte` écarte une faute qui
  ne reproche qu'un nombre ; la réponse liste ces fautes dans `comptes`. Une personne, un animal, un élément nommé qui
  manque ou un grand élément non nommé restent des fautes. Le juge des images de fiche ne compte pas : ses questions
  sont fermées (forme, couleurs, matière, personne).
- **Dehors, rien d'ajouté (lot 11)** : la description d'un lieu en plein air ne garde que ce que les plans nomment, avec
  le sol, les murs et le ciel. Un côté sans élément nommé reste nu (herbe, mur, vue dégagée), et la description n'écrit
  jamais ce qui est absent. Avant, la consigne citait « statues, benches, lamps » en exemples : le chat avait meublé la
  fontaine d'un banc, d'un lion de bronze, d'une lanterne et d'une table. Dedans, la règle des meubles ne change pas.
- **Aucune phrase d'absence (lot 12)** : `video_h3.sans_absences` retire de la description d'un lieu, avant Qwen et
  avant la fiche, chaque phrase en No / Nothing / There is no / There are no, et chaque fin « with no … » ou
  « no additional | other … ». Une phrase ou une fin qui nomme aussi ce qui est là (except, besides, apart from,
  other than, but, only) reste entière. « There is no other furniture / objects / items / features », seule dans sa
  phrase, reste aussi : elle ne nomme rien de concret, et la règle des meubles d'intérieur la demande.
- **Un nom de fiche ne se double pas (lot 12)** : un lieu d'intérieur se nomme « <dedans sans inside> interior »
  (« the lighthouse tower interior »), distinct du dehors du même bâtiment. `fiche_creer` refuse un nom dont la clé
  (`video_h3.cle_de_fiche` : casse, article en tête et espaces ignorés) est celle d'une fiche existante, quel que
  soit son genre. `POST /video-h3/fiches` rend alors 409, avec le nom et l'id de la fiche déjà là. `POST
  /video-h3/lieu` le voit avant de dessiner, et rend `{fiche: null, pourquoi, deja: {id, nom}}`, sans GPU ni plaque.
  Pour refaire un lieu sous le même nom, supprimer d'abord l'ancienne fiche. film_auto reprend `deja` comme lieu
  (journal `lieu_repris`), et reprend un personnage par la même clé.
