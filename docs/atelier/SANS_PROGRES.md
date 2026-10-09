# Garde « sans progrès »

Arrêter de payer un essai qui sera refusé pour la même raison. État au 08/10 : module écrit et testé, **pas encore
branché** (ni `film_auto.py`, ni `tour360.py`, ni `app.py` ne l'appellent ; branchement par dsh3-06 après l'accord
du propriétaire).

- Code : `sandbox-manager/sans_progres.py`
- Tests : `tests/test_sans_progres.py` (26)
- Rejeu : `python scripts/atelier/rejouer_sans_progres.py [<films.json>] [--n 2]` (lecture seule ; un dict
  `{id: film}` au format de `/config/h3-films-auto/<id>.json`)

## Ce qu'elle fait

Aujourd'hui, deux gardes existent, chacune de son côté : `tour360.meme_refus` (gros plan) et `film_auto`, au maître
seulement en `routage`. Les deux comparent le texte mot pour mot. Or le juge se répète rarement mot pour mot :
« Oscar ne monte pas l'escalier en colimaçon… » devient ensuite « Oscar ne monte pas les marches de l'escalier… ».

- `normaliser(raison)` : retire le détail après « : » (`tour360.motif_refus`), passe le texte en minuscules, ôte
  les accents et les chiffres (images, secondes, %). Il range ensuite la faute dans la première **famille** qui la
  reconnaît, dans cet ordre : replique, coupe_manquante, apparence, fantome, doublon, coupe_imprevue, saut,
  lumiere, apparition, disparition, etat, action. La famille se cherche dans le motif, puis dans la phrase entière
  (« Personnage : le vieux gardien … est présent en double » n'a que « Personnage » avant les deux-points). Si
  aucune famille ne la reconnaît, la clé est faite de ses mots pleins.
- `cle_tentative(t)` : l'**ensemble** des fautes d'un verdict, lues dans `defauts`, sinon dans `causes`, sinon dans
  `raison`.
- `garde(tentatives, n=2)` : `None`, ou la raison d'arrêter. La garde arrête quand les n dernières tentatives sur le
  **même objet** (un plan, le maître, un gros plan) sont refusées avec le même ensemble de fautes, et qu'aucune
  `entree` n'a changé d'une tentative à l'autre. Le mieux est de prendre l'empreinte `provenance.cle_etape` comme
  `entree`. Une entrée ne compte comme changée que si les deux tentatives la portent.

## Le rejeu : objets, tours, essais hérités

Un objet est le maître d'un **tour** (le compte repart après chaque `decoupage` ou `repris`) ou un plan d'un
**dépliage** (le compte repart après chaque `deplier` ou `repris`) : de nouvelles images de départ font un autre
objet. Un film repris recopie le journal de son parent (08/10 : eb1712 → d151 → 5ee36 → b2faa) ; `sans_doublons`
compte chaque essai (même `job`) une seule fois, chez le film au journal le plus court. Sans lui, la nuit comptait
33 essais au lieu de 13. Quand la spec D2 de dsh3-06 (lignes héritées marquées `herite: <source>`) sera
reconstruite, `sans_doublons` s'appuiera sur ce marqueur au lieu du « journal le plus court ».

## Rejeu (fixture `films_auto_juges.json` : 16 films, 99 essais jugés, 52 objets ; n = 2)

| Film | Objet | Arrêt après | Familles | Essais épargnés | Temps épargné | Faux arrêt |
|-|-|-|-|-|-|-|
| 2f0f62 Le phare | maître | essai 2 | coupe_manquante + fantome | 1 (le 3e, refusé lui aussi) | 214 s | non |
| d3e2bf Le robot perdu | maître | essai 2 | coupe_manquante | 1 (le 3e, refusé lui aussi) | 708 s | non |
| 2f0f62 | plan 1 | rejeu | action | 0 (pas de 3e essai) | — | — |
| 2f0f62 | plan 3 | rejeu | fantome | 0 | — | — |
| 51dc4f | plan 1 | rejeu | action | 0 | — | — |

Total : 5 arrêts, 2 appels H3 épargnés, 922 s (≈ 15 min), **0 faux arrêt**. Aucun appel Qwen : la fixture n'en
contient pas. La durée d'un essai est l'écart entre son horodatage `le` et l'entrée précédente du journal ; elle
comprend donc le juge et l'attente. Pour comparer, la garde actuelle de film_auto (mot pour mot) ne s'applique
qu'à un seul objet (d3e2bf).

## Rejeu (fixture `films_nuit_0810.json`, apportée par dsh3-06 : d151, 5ee36, b2faa ; 13 essais uniques, 9 objets)

| n | Arrêts | Essais épargnés | Temps épargné | Faux arrêts |
|-|-|-|-|-|
| 2 | 1 : 5ee36e plan 1 (dépliage 5), après l'essai 2, disparition + etat | 0 (pas de 3e essai) | 0 s | 0 |
| 1 | 6 | 4 | 1 230 s | 1 : 5ee36e plan 2 (dépliage 5), accepté au rejeu |

La garde actuelle de film_auto (mot pour mot) ne s'applique à aucun objet de la nuit. 3 objets sur 9 ont été refusés
à chacun de leurs 2 essais ou plus.

## Limites

1. **Le taux de faux arrêts ne repose que sur 2 cas** où un essai a suivi l'arrêt. Le Studio ne rejoue un plan
   qu'une fois. Sur ces données, la garde à n = 2 ne peut donc ni rien épargner ni se tromper sur un plan. Les 3
   arrêts de plans disent seulement qu'un 3e essai serait refusé : c'est une prédiction, pas une mesure.
2. 33 objets sur 52 ont été refusés à chacun de leurs essais, mais le juge change de famille d'un essai à l'autre.
   La garde est donc prudente : elle ne s'est déclenchée que 5 fois.
3. Repère, avec n = 1 (arrêt dès le premier refus) : 45 arrêts et 46 essais épargnés (38 834 s), mais **5 faux
   arrêts**, des plans acceptés au rejeu (07de22 p1, 661320 p1/p4/p6, a8ce95 p2). n = 2 est donc le minimum, et un
   test le fixe.
4. Les journaux ne portent pas l'empreinte des entrées. Le rejeu suppose que rien n'a changé, ce qui est le pire cas
   pour les faux arrêts.
5. Les familles sont des motifs écrits à la main sur les phrases du juge en français. Pendant le rejeu, une erreur
   a été corrigée : « Saut brutal de cadrage et de décor » est une coupe, pas un saut (d3e2bf p1). C'est pourquoi
   coupe_imprevue passe avant saut, et un test le vérifie. Un juge qui écrirait autrement (une autre langue, d'autres
   mots) retomberait sur la clé faite de mots pleins, plus stricte.
6. **Le rejeu de la nuit n'est pas une mesure indépendante.** Trois manques y ont été corrigés sur ses propres
   phrases : la famille etat (lanterne « allumée au lieu d'être éteinte » et « allumée alors que la consigne stipule
   qu'elle doit être éteinte »), « Changement brusque de plan » rangé en coupe_imprevue, et le repli sur la phrase
   entière. Les chiffres de films_auto_juges n'ont pas bougé avec ces correctifs. Une mesure indépendante demande
   des films jugés après le 08/10.
