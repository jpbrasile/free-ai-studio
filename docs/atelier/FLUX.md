# Contrat d'étape (phase 1) : le gros plan du tour en `Etape`

État au 09/10 : `sandbox-manager/flux.py` est écrit et testé (`tests/test_flux.py`, avec des fonctions
factices). Il n'est **pas branché**. Cette page décrit seulement comment le gros plan du tour passerait par lui.
Le pilote est fait par dsh3-06.

## Le contrat

```python
Etape(nom, entrees, sorties, fonction, juge=None, essais=3, version=1, fichiers=())
executer(etape, entrees, dossier, noter, controle=False, reglages=None, arret=None, garder_refus=False) -> sorties
```

- `fonction(entrees) -> sorties` : elle reçoit les seules entrées déclarées, le numéro d'essai (`essai`, à partir
  de 1) et `reglages`. Une sortie en octets est écrite dans `dossier` sous son nom ; une autre sortie est une valeur
  JSON (une valeur qui ne s'y met pas, un `Path`, échoue avant tout fichier). Une `ValueError` compte comme un
  refus ; `json.JSONDecodeError` et `UnicodeDecodeError` en sont des sous-classes : une erreur de décodage dans la
  fonction compte donc aussi comme un refus, pas comme une panne.
- `fichiers` : les entrées qui sont des chemins (str ou Path), hachées par leur contenu ; un nom absent de
  `entrees` est refusé à la construction.
- `juge(sorties) -> None | raison` ; une raison vide est un refus « refus sans raison ».
- Écriture : un temporaire au nom unique (droits 0644) puis `os.replace`, la fiche avec le sha256 de chaque sortie,
  et seulement ensuite la ligne « ok » du journal. Si `noter` lève après l'écriture, le résultat est sur disque sans
  ligne « ok » : la relance dit « saute », sans « ok » au journal (voulu : rien n'est refait ni payé deux fois).
- La clé vaut `provenance.cle_etape(nom, empreintes des entrées, reglages, version)`.
  - Le numéro d'essai n'y entre pas.
  - Si un résultat de même clé existe déjà (`<nom>.etape.json` et ses fichiers), l'étape est sautée : `saute`.
- `noter` est appelé une fois pour chaque essai : `essai`, avec etape, essai, cle, verdict et raison. Il est appelé
  aussi pour `saute` et pour `sans_progres`.
- L'arrêt sans progrès vient de `sans_progres.garde` (n = 2), qui compare les familles de refus.
- Fin de l'étape :
  - aucun essai accepté : `tour360.Arret` ;
  - mode contrôle, un essai accepté : `tour360.Attente(nom)`, après l'écriture du résultat. À la relance,
    l'étape est sautée.
  - `Attente` et `Arret` sont ceux de tour360 : il s'importe sans effet de bord.

## Le gros plan aujourd'hui

Le gros plan se fait en deux morceaux :
- `Tour._gros_plan` (tour360.py, vers la ligne 1651) prépare l'appel, juge, réessaie et s'arrête ;
- `_tour360_peindre(ou).gros_plan` (app.py, vers la ligne 8285) produit l'image : la vue au cap, le recadrage
  flouté, Qwen, puis le recollage en mode « references ».

La boucle d'essais vit dans `Tour._gros_plan`. Elle fait 3 essais (`ESSAIS_PEINTURE`) avec la graine
`GRAINE + essai`. Le juge est `verdict_gros_plan(chat(CONSIGNE_GROS_PLAN, png + 2 photos))`. Elle s'arrête sur
`meme_refus` : le même motif mot pour mot. Chaque refus est écrit dans `gros_plan_refuse_N.png`.

## Le gros plan en `Etape`

| | Nom | Valeur |
|-|-|-|
| entrée | `source` | `Path` : `pano.png` ou, en mode references, `pano_sans_personnage.png` |
| entrée | `cap`, `fx` | nombres (cap calculé depuis `place` et `mesure.lacet`, comme aujourd'hui) |
| entrée | `boite` | `boite_personne(place, hc, fx)` (liste de 4 nombres) |
| entrée | `texte` | `texte_gros_plan(…)` ou `texte_gros_plan_refs(…)` |
| entrée | `photos` | liste d'octets (empreinte élément par élément, dans l'ordre) |
| réglage | `mode` | `"retouche"` ou `"references"` |
| réglage | `ou` | **non** : modal ou maison doivent donner la même image ; à confirmer par dsh3-06 |
| sortie | `gros_plan.png` | octets, écrits dans le dossier du tour |
| sortie | `recolle` | le rapport du recollage (dict ; `{}` en mode retouche) |
| juge | | `lambda s: verdict_gros_plan(self.chat(CONSIGNE_GROS_PLAN, [png] + photos[:2]))` |

La fonction est la fonction d'app.py, enveloppée sans changer son code :

```python
def fonction(e):
    png = peindre.gros_plan(e["source"].read_bytes(), e["cap"], e["fx"], e["boite"], e["texte"], e["photos"],
                            GRAINE + e["essai"] - 1, **({"mode": "references"} if mode == "references" else {}))
    png, recolle = png if isinstance(png, tuple) else (png, {})
    return {"gros_plan.png": png, "recolle": recolle}
```

`Tour._gros_plan` garde le calcul du cap, de la boîte et du texte. Il remplace sa boucle par
`flux.executer(Etape("gros_plan", …), entrees, self.dossier, self.noter, reglages={"mode": mode})`.
Sa signature et ce qu'elle rend ne changent pas.

## Ce qui change pour dsh3-06

1. **Le journal du tour.** `gros_plan`, `gros_plan_refuse`, `gros_plan_recolle` et `meme_refus` deviennent
   `essai` (verdict ok ou refus), `sans_progres` et `saute`. Il faut vérifier ce qui les lit : la page du tour
   et le rejeu. On peut aussi garder les anciens noms pendant une transition, au moyen d'un `noter` qui traduit.
2. **Les images refusées.** `gros_plan_refuse_N.png` n'est plus écrit par flux.py. **Décidé (dsh3-14, 09/10) :
   oui, option `garder_refus`** : les images refusées sont nos preuves. Écrite : `executer(…, garder_refus=True)`
   écrit `<nom>_refuse_<n><ext>`, soit `gros_plan_refuse_N.png` comme aujourd'hui.
3. **L'arrêt.** On passe de `meme_refus` (le motif mot pour mot) aux familles de `sans_progres`. Il s'arrêtera
   plus souvent. Mesuré sur films_auto_juges à n = 2 : 0 faux arrêt. Sur les gros plans, rien n'est mesuré.
4. **La reprise.** Une reprise du tour avec les mêmes entrées ne repaie plus Qwen : `saute`. Aujourd'hui, on
   ne saute que parce que l'étape est dans `faites`. Un changement de texte, de photo ou de boîte refait le
   gros plan, et c'est voulu.
5. **La graine.** Aujourd'hui, c'est `GRAINE + essai` avec un essai qui part de 0. Ici, `essai` part de 1,
   d'où le `- 1` dans la fonction. Ce `- 1` donne les mêmes images qu'aujourd'hui.
6. **Le mode contrôle.** `Tour.derouler` lève déjà `Attente(etape)` après chaque étape du tour. Dans le pilote,
   le gros plan reste à l'intérieur d'une étape du tour : il faut donc lui passer `controle=False`, sinon le
   tour attendrait deux fois. `controle=True` ne sert que pour une étape qui est elle-même une étape du tour.

## Limites

- Le juge appelle le chat. L'étape n'est donc pure que si l'on met le juge de côté. La clé ne dépend pas du juge :
  une nouvelle consigne de juge ne refait pas un gros plan déjà accepté. Pour qu'elle le refasse, il faut
  augmenter `version`.
- `executer` n'écrit pas de fiche `provenance` (`<png>.provenance.json`). C'est possible en une ligne après
  l'écriture, mais ce n'est pas fait.
- Rien de ce qui précède n'a tourné sur un vrai tour : seuls les tests factices sont passés.

## Mesure du point 3 : familles ou motif exact, sur les tours enregistrés (09/10)

Script : `python scripts/atelier/rejouer_garde_tour.py [copies d'atelier…]` (lecture seule). Données : les
`tour.json` de `config/h3-fiches/*/tour360/*/` (lus sur l'hôte, `/config` est un montage du dossier : aucun
`docker exec`), plus les deux copies d'atelier `Desktop\leila_sf\atelier\v15d_tour` et `Desktop\leila_sf\v11`,
qui sont des tours déjà présents dans config (même id) et ne comptent qu'une fois. **31 tours, 37 objets** (peinture
25, peinture à l'arrêt 9, gros plan 3), **80 essais jugés**. Aucun événement `meme_refus` n'est au journal : la
garde d'aujourd'hui est rejouée depuis son code (`tour360.meme_refus` sur `motif_refus`, remise à zéro à chaque
déplacement pour la peinture).

| | Pire cas (même entrée pour tout l'objet) | Réel (un déplacement change l'entrée) |
|-|-|-|
| arrêts que meme_refus n'a pas faits | **4** | **1** |
| dont faux (un essai suivant accepté) | **0** | **0** |
| temps épargné | **97 s** | **8 s** |

Garde d'aujourd'hui rejouée : 2 arrêts (les deux gros plans « ce n'est pas un gros plan » × 2), 0 faux. Les
familles les font aussi, au même essai.

Les 4 arrêts en plus, pire cas :
- e404c406, peinture : « l'image a changé 78° » puis « 80° » ; le motif garde les chiffres, pas les familles
  (3e essai refusé aussi : 8 s épargnées). C'est le seul arrêt en plus dans le cas réel.
- 68cd2829, peinture : « un meuble se mêle à la personne » × 2, à deux places différentes (89 s ; en réel,
  l'entrée change).
- 7f01ef57 (2e peinture) et eaa8aa82 : arrêt sur le dernier essai, rien d'épargné.

**Ce que la mesure dit surtout : sur les verdicts du tour, les familles ne distinguent rien.** Les raisons du gros
plan sont des gabarits fixes (`verdict_gros_plan`) : « N personne(s) et N visage(s) au lieu d'un(e) », « ce n'est
pas la même personne », « ce n'est pas un gros plan », « la tête n'est pas entière ». **Les quatre tombent dans la
seule famille `action`** (`n'… pas`, `au lieu d`), comme « la personne n'est pas entière » de la peinture. Sur le
gros plan, la garde des familles revient donc à « deux refus de suite, quelle que soit la raison ». Les données n'ont
aucun cas de deux raisons différentes de suite sur un gros plan : le faux arrêt que ça causerait n'est pas mesuré,
il est seulement prévisible.

**Recommandation : le pilote garde la règle du motif exact sur le gros plan** (et sur les peintures). Les raisons
du tour sont déjà des gabarits : le motif avant « : » est déjà leur famille. Seul gain mesuré des familles : ôter les
chiffres (« 78° » / « 80° »), 8 s sur 31 tours. Si on le veut, `flux.executer` peut prendre la règle d'arrêt en
paramètre (motif exact sans chiffres pour le tour, familles pour les juges en phrases libres des films).
Limites : 3 gros plans seulement dans les données ; un essai qui a levé une erreur n'est pas au journal.

**Décidé (dsh3-14, 09/10) : motif exact (`flux.arret_motif_exact`, chiffres gardés) sur le gros plan et les
peintures du tour ; familles (`flux.arret_familles`, le défaut) pour les juges en phrases libres des films.**
