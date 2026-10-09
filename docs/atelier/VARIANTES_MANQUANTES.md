# Relecture des variantes manquantes (idée 5 de Director-Studio) : conception seule

Conçu le 08/10, sans code. C'est au propriétaire de décider. Le problème : un plan demande un personnage ou un objet
dans un état dont aucune photo n'existe (« le gardien en ciré », « la lanterne allumée »). Aujourd'hui, H3 ou Qwen
invente cet état, ou garde celui de la photo, et le juge refuse après le tournage.

## Règle de base : les attributs passent par des images, jamais par le texte

C'est la décision du propriétaire du 03/10 (« les attributs sont toujours avec des images, jamais en texte »). La
relecture ne peut donc **que demander une photo**. Elle n'écrit jamais la tenue dans l'invite, ne modifie pas le
découpage et ne choisit pas de tenue à la place du propriétaire.

## Où elle se place

Après le découpage (`video_h3.verifier_plans`, `borner_les_suites`), avant le clip maître. À ce stade, les plans
sont fixés et rien n'a encore été payé. Elle s'affiche en **mode contrôle** (M1, la page de l'étape) et **ne bloque
jamais** : le propriétaire peut ajouter la photo, ou continuer quand même.

## Entrée

- Les plans du découpage : `image_paroles`, `elements[]` (`nom`, `debut`, `mouvement`, `fin`).
- Les fiches du film (`video_h3.fiches_liste`) : `nom`, `genre`, `description`, `angles` (photos présentes) et
  `tenues` (variantes déjà posées, `video_h3.fiche_poser_tenue`).
- Les photos elles-mêmes, jointes à l'appel au modèle : le modèle voit ce qui existe déjà, au lieu de deviner à
  partir d'un nom de fichier.

## Sortie

Une ligne par variante manquante, en français, qui demande une photo :

```text
plan 2 : il faut le vieux gardien de phare en ciré jaune ; aucune photo (fiche 7b3cf6310b37, tenues : aucune).
plan 3 : il faut la lanterne allumée ; la fiche n'a que la lanterne éteinte.
```

En JSON pour la page : `[{plan, fiche, variante, existe: [tenues/angles], niveau: "ecart_connu"}]`. On garde le
même `niveau` que `controle_h3` : cela permet d'afficher cette relecture à côté des autres contrôles, sans bloquer.
Un bouton « ajouter la photo » ouvre la fiche à la bonne tenue (`fiche_poser_tenue`). Aucune ligne n'entre dans
l'invite.

## Coût

Un appel au modèle de langue par film (le relecteur du Studio, gratuit), avec les photos des fiches jointes. Il
n'y a ni carte, ni H3, ni Qwen. Pour comparer : un clip maître refusé coûte de 214 à 708 s de rendu (rejeu de
`sans_progres`, 08/10).

## Ce qu'il faudrait mesurer avant de le brancher

- Sur les 16 films jugés (`tests/fixtures/films_auto_juges.json`) : combien de refus du juge relèvent d'une
  variante absente. Exemples : « Oscar ne porte plus son bonnet noir » (065bc9), « la lampe torche est allumée
  alors qu'elle devrait être éteinte » (661320 p6). La relecture les aurait-elle annoncés ?
- Les fausses alertes, c'est-à-dire une variante demandée alors que la photo existe déjà. Le seuil acceptable reste
  à fixer par le propriétaire.

## Décision du propriétaire

- A. La faire : un appel par film, en mode contrôle, non bloquante, qui ne demande que des photos.
- B. D'abord la rejouer à sec sur les 16 films jugés (lecture seule, un appel gratuit par film), puis décider.
- C. Ne pas la faire.

**Ma recommandation : B.** C'est peu coûteux (16 appels gratuits) et cela répond à la seule question qui
compte : combien de refus réels elle aurait annoncés, et avec combien de fausses alertes. Si elle annonce au moins
un vrai refus sur trois sans gêner, alors A.
