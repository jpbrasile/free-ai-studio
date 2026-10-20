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
