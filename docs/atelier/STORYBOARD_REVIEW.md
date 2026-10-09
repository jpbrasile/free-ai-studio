# storyboard_review : relire le découpage avant le premier clip payé (conception, pas de code)

Décision c9 (09/10) : **approuvé, écrit APRÈS W2** (dsh3-06 y branche `controle_h3` dans le dépliage et le maître).
Idée prise à Director-Studio (`docs/IDEES_DIRECTOR_STUDIO.md`, ligne `storyboard_review`), aucun code repris.

## Ce que ça fait

`relire_decoupage(plans, fiches) -> {"issues": [...], "warnings": [...]}`, par plan, avant tout tournage.

- **issues (bloquantes)** : les règles `controle_h3` de niveau `faute` seulement, et seulement celles appuyées sur un
  cas réel rejoué (aujourd'hui : §3 bis « élément nommé sans carte ni image », d151 plan 1, « lantern » ;
  `scripts/atelier/rejouer_sans_carte.py`). Une règle sans cas rejoué reste un avertissement.
- **warnings** : `ecart_connu` et toute faute sans cas rejoué.
- `video_h3.verifier_plans` (video_h3.py:3541) ne change pas : il refuse une saisie illisible, autre travail.
- Entrée par plan : la demande que le dépliage fabriquerait (`video_h3.preparer`, comme le rejeu), puis
  `controle_h3.controler(demande, noms, elements=elements_du_plan(plan, fiches, depart))`. Rien n'est envoyé.

## Où ça range ses raisons

Une étape `flux` par plan (`relire_<plan>`) : ses `blocked_reasons` = les issues, dans le `.etape.json` du plan.
C'est le premier pas du schéma `Shot` (approuvé seul ; le schéma entier reste « plus tard »). Pas de changement du
format de `tour.json` ni des travaux du film.

## Mesure demandée (avant de brancher le blocage)

Sur les 16 films jugés : `tests/fixtures/films_auto_plans.json` (plans + fiches) et
`tests/fixtures/films_auto_juges.json` (verdicts, mêmes identifiants).

- Par film : issues et warnings par plan.
- **Critère : un film accepté par le juge n'a aucune issue** (zéro faux blocage). Jamais desserrer une règle pour
  passer : chaque issue sur un film accepté est classée, avec sa preuve réelle (le clip, le texte envoyé), en
  (a) **vraie faute que le juge a manquée** : la règle reste ; corriger le film ou son découpage ;
  (b) **règle trop large** : la resserrer, avec le cas rejoué qui le prouve (rouge avant, vert après) ;
  (c) **trou connu** : `ecart_connu` + une ligne dans `docs/FRICTIONS.md` (le dépôt n'a pas de fichier ISSUES).
  Le tableau de ces cas va au propriétaire avant tout blocage branché.
- Pour les films refusés : compter les issues qui annoncent un défaut vu par le juge (élément inventé, doublon), sans
  en faire une promesse (le juge parle en phrases libres).

## Ordre

1. W2 (dsh3-06) : `controle_h3` branché ; correctif à la cause de l'item 5 (film : faire la carte ou bloquer le
   plan ; tour : réduction dite ou refus).
2. Ici : module + tests sur les 16 films, rapport par film, puis les `blocked_reasons` dans le `.etape.json`.
3. Après W4 : chaîne des révisions (liste de sha256 par étape), décision c9 séparée.
