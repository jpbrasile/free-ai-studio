# Plan enregistré (idée 6 de Director-Studio) : conception seule

Projet du 08/10, sans code. Le propriétaire décide. Aujourd'hui, un plan est un dict libre dans le film
(`plans[k]` du découpage). Son état est éparpillé : `film_auto` garde `etat.clips[k].job` et son journal,
`resume_public` dit la voie d'une suite, et le refus est écrit dans un message. L'idée est d'en faire une fiche
typée, qu'un programme lit sans deviner.

## Le format proposé (`plan`, version 1)

```json
{
  "version": 1,
  "numero": 2,
  "texte": "<image_paroles>", "ambiance": "...", "camera": {"mouvement": "monte", "vitesse": "lente"},
  "enchainement": "coupe | suite",
  "elements": [{"nom": "le vieux gardien de phare", "debut": "...", "mouvement": "...", "fin": "..."}],
  "refs": [
    {"rang": 1, "role": "depart", "image": "8ebd4686d9e22934c010a082", "sha256": "…"},
    {"rang": 2, "role": "personnage", "fiche": "7b3cf6310b37", "photo": "face", "sha256": "…"},
    {"rang": 3, "role": "tenue", "fiche": "7b3cf6310b37", "tenue": "raincoat", "sha256": "…"}
  ],
  "longueur": 124, "duree_s": 5.17,
  "statut": "a_ecrire | controle | pret | tourne | juge | accepte | refuse | bloque",
  "bloque_par": [{"regle": "§3", "quoi": "...", "niveau": "faute | ecart_connu", "par": "controle_h3"}],
  "video_context": {"source": "<job du plan d'avant>", "source_sha256": "…",
                    "raccord": "raccord.mp4", "raccord_sha256": "…", "voie": "raccord | image | troncon"},
  "script_hash": "<provenance.cle_etape('plan', entrees, reglages, version)>",
  "essais": [{"job": "...", "verdict": "defaut", "defauts": ["..."], "entree": "<script_hash>"}]
}
```

- `refs[]` sont numérotées dans l'ordre des `<Picture N>`. `rang` vaut N, ce qui relie une étiquette de l'invite à
  son fichier. `sha256` fige l'image.
- `statut` avance dans un seul sens. `bloque` se lève quand `bloque_par` ne contient plus aucune entrée de niveau
  `faute`. Les entrées `ecart_connu` restent visibles mais ne bloquent pas.
- `video_context` applique la règle de provenance : une suite cite le clip source dans l'entrée `source`, à côté
  de `raccord.mp4`. `provenance.verifier_suite` peut alors vérifier que la cible part bien de cette source.
- `script_hash` = `provenance.cle_etape("plan", {nom: sha256 des refs}, {texte, camera, elements, longueur},
  version)`. Un découpage modifié change le hash, et c'est aussi l'`entree` que lit `sans_progres.garde`.
- `essais` sert de journal du plan. C'est ce que `sans_progres.garde` lit tel quel, avec `objet` = « plan N ».

## Le film d151 d'aujourd'hui (`tests/fixtures/maitre_d151.json`) dans ce format

| Aujourd'hui (`plans[k]`, `commun`) | Champ proposé | Rempli ? |
|-|-|-|
| `image_paroles` | `texte` | oui |
| `ambiance`, `camera`, `enchainement` | idem | oui |
| `elements` (une chaîne JSON, à relire) | `elements` (une liste) | oui, après lecture |
| `image_depart` (un identifiant) | `refs[0]` (role `depart`) | identifiant oui, **sha256 non** |
| `commun.fiche` / `commun.fiches` | `refs[]` (role `personnage`) | fiche oui, **photo et sha256 non** |
| `longueur` (absente dans d151) | `longueur` | non → `video_h3.LONGUEUR_PAR_DEFAUT` |
| `etat.clips[k].job` + journal `clip` / `clip_rejoue` | `essais[]`, `statut` | oui, déduit du journal |
| message de refus (`regles` de `film_auto`) | `bloque_par` | texte oui, **niveau non** |
| `resume_public.voie` / `precedent` (suites) | `video_context` | voie et source oui, **sha256 non** |
| — | `script_hash` | **non** : aucune empreinte aujourd'hui |

## Les anciens films restent lisibles : un lecteur, pas de migration

`lire_plan(film, k)` rend la version 1 à partir de l'ancien dict, à la lecture, sans jamais réécrire le fichier.
Un champ introuvable reste `null`, et le lecteur ne le devine pas. Un plan déjà au format v1 (`version` présent)
est rendu tel quel. Le journal reste la source des essais. Seuls les films nouveaux écriraient la v1.

## Ce qui manque aujourd'hui pour remplir chaque champ

1. `sha256` des images (départ, photos de fiche, tenues). Les fiches gardent le nom du fichier, pas son
   empreinte : il faut `provenance.empreinte_fichier` à l'écriture de chaque photo.
2. Le choix des photos d'une fiche envoyées au plan (`face`, `pied`…). Il est calculé à l'envoi
   (`video_h3.demande_image`, `tour360._choisir_sujets`) et n'est gardé nulle part.
3. Le `niveau` des refus avant tournage : `controle_h3` le donne, mais n'est pas branché.
4. Le `script_hash`, que personne n'écrit aujourd'hui.
5. Le `sha256` de la source et du raccord d'une suite (règle « source » de provenance, à brancher).

## Décision du propriétaire

- A. Adopter la v1 pour les films nouveaux, avec un lecteur pour les anciens (rien n'est migré).
- B. Garder le dict libre et n'ajouter que `script_hash` et `essais[]` au plan.
- C. Ne rien faire pour l'instant.

**Ma recommandation : B d'abord, puis A.** `script_hash` et `essais[]` suffisent pour brancher
`sans_progres.garde` et la provenance ; c'est petit, et rien ne casse. Le format complet (A) touche `film_auto`
et `video_h3` partout. Il vaut mieux l'attendre, quand B aura tourné sur un film et que les sha256 des photos
(manque 1) seront écrits.
