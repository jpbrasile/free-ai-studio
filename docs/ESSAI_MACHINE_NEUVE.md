# Essai sur un autre ordinateur — protocole

But : mesurer l'indicateur de l'étape 5 du `PLAN.md`, soit le nombre de tâches menées à terme
sans aide, sur un autre ordinateur que celui où le Studio est développé.

Écrit le 11/09/2026 pour une machine virtuelle Hyper-V. Adapté le 12/09/2026 à un ordinateur
physique, décision de l'utilisateur. **Joué en partie le 13/09/2026** : voir `PLAN.md`,
étape 5. Les points de la section 4 ont été lus dans les scripts ; l'essai du 13/09 en a vu
un, le premier démarrage du chat.

Depuis le 13/09/2026, `main` contient le travail de l'audit (`6a934cc`) : le README
s'applique tel quel, sans choisir de branche.

Le Studio de ce PC ne sert pas à l'essai. Il n'écoute que `127.0.0.1`, et l'essai porte
d'abord sur l'installation. Que l'autre ordinateur soit sur le même Wi-Fi n'y change rien :
il lui faut seulement Internet.

## La date : 31 janvier 2027 (reportée le 13/12/2026, butoir initial le 31 octobre 2026)

<!-- echeance: essai-machine-neuve | butoir: 2027-01-31 | etat: en-attente -->

Décision de l'utilisateur du 19/09/2026 (`docs/PLAN-PLATEFORME.md` §8, décision 9). La
grille de la section 2 est vide : le Studio n'a **aucun** nombre sur la seule question qui
compte — un débutant sous Windows y arrive-t-il seul. Une mesure repoussée sans date ne se
repousse pas, elle s'oublie ; celle-ci a donc un jour de péremption.

La ligne de commentaire ci-dessus est relue par `scripts/verifier-echeances.py`, étape
« Échéances » de la CI. Trois écritures possibles :

- l'essai est joué → `etat: tenue | preuve: <date, n/6, version testée>` ;
- on renonce à mesurer → `etat: abandonnee | preuve: <date et qui décide>`, **et** le texte
  de ce document écrit les mots **mesure abandonnée** ;
- rien n'est fait et on est avant le butoir → `etat: en-attente`.

Passé le butoir, cette dernière écriture fait **échouer la CI**. « En attente » cesse
d'être une réponse : ou l'essai est joué, ou la mesure est déclarée abandonnée — écrit,
daté, et par quelqu'un. Reporter la date est possible, mais demande de la changer **ici et
dans le script** : un report redevient une décision qu'on voit passer.

## Ce qu'il faut

- Windows 10 22H2 ou Windows 11 23H2 au moins, 64 bits : c'est l'exigence de Docker Desktop,
  et `demarrer.cmd` la vérifie.
- 8 Go de mémoire au moins.
- De la place sur le disque. Compter 25 Go, une estimation : Docker Desktop, WSL, l'image
  d'Open WebUI (5,1 Go) et les quatre services construits sur place. Mesuré le 23/09/2026
  sur un clone neuf : les cinq images occupent 6,5 Go (Open WebUI 5,09 Go ; les quatre
  services 1,4 Go). Docker Desktop et WSL n'ont pas été mesurés.
- La virtualisation activée : Gestionnaire des tâches, Performance, Processeur, ligne
  « Virtualisation ». Si elle est désactivée, c'est un obstacle réel pour un débutant : le
  noter, ne pas le corriger en silence.
- Les droits d'administrateur sur cet ordinateur, pour installer Docker Desktop.
- Une connexion Internet : environ 6 Go à télécharger.
- Une vraie clé Gemini pour les tâches 2 à 5 : quelques demandes, gratuites.
- Idéalement, une personne qui n'a jamais ouvert un terminal. À défaut, vous, en vous
  interdisant tout ce qui n'est pas écrit dans le README.

**Le jour de l'essai** : imprimer `docs/ESSAI_MACHINE_NEUVE_FEUILLE.md`, la feuille à remplir au stylo (état de départ, six tâches, observations, report du n/6). Ce protocole-ci reste la règle ; la feuille ne fait que le mettre en cases.

## 1. Avant la séance : noter l'état de départ

L'ordinateur n'est pas neuf : ce qui y est déjà installé fausse la mesure, surtout la
tâche 1. Ne rien installer ni désinstaller : noter seulement.

| Relevé | Où le lire | Valeur |
|---|---|---|
| Version de Windows | touche Windows, taper `winver` | |
| Mémoire, place libre sur C: | Paramètres, Système, Stockage | |
| Virtualisation | Gestionnaire des tâches, Performance, Processeur | |
| Déjà installés : Docker Desktop, Git, Visual Studio Code, Python | Paramètres, Applications, Applications installées | |

Si Docker Desktop est déjà installé, la tâche 1 ne mesure pas son installation : l'écrire à
côté du résultat.

Il n'y a pas de retour arrière : un seul essai « neuf » par ordinateur. Un second essai sur la
même machine mesure une réinstallation, et doit être noté comme tel.

## 2. La séance : la grille

Chronométrer chaque tâche. « Sans aide » veut dire que personne n'a dit ni montré quoi faire.
Toute aide donnée se note, avec les mots employés.

| # | Tâche | Menée à terme sans aide (oui/non) | Durée | Où ça a bloqué, mot pour mot |
|---|---|---|---|---|
| 1 | Installer : gestes 1 à 5 du README (Docker Desktop, Git, VS Code, récupérer le dossier, `demarrer.cmd`), jusqu'à la page du Studio ouverte | | | |
| 2 | Coller la clé Gemini sur la page Clés | | | |
| 3 | Poser une question dans le chat et lire la réponse | | | |
| 4 | Poser une question avec Recherche Web, et obtenir une réponse qui cite ses sources | | | |
| 5 | Fabriquer une image | | | |
| 6 | Ouvrir le diagnostic et dire ce qu'il affiche | | | |

**Quand une tâche compte « non ».** Écrit avant la séance, le 23/09/2026, pour ne pas le
décider en voyant le résultat. Une tâche compte « non » dès que quelqu'un a dit ou montré
quoi faire, ou dès que la personne abandonne. Elle ne compte pas « non » parce qu'elle a
été longue : il n'y a pas de durée plafond. La durée se note à part, et les téléchargements
de la tâche 1 dépendent de la ligne, pas de la personne. Une panne du Studio compte
« non » : la personne n'y est pour rien, mais l'indicateur mesure ce qu'elle obtient.

Tâche 5 : le 13/09, « Image » a rendu du texte sur l'autre ordinateur, et la cause n'a pas
été établie. Si cela revient, noter la réponse exacte et copier le diagnostic (bouton
**Copier ce diagnostic**) avant de toucher à quoi que ce soit.

Indicateur : le nombre de « oui » sur 6. Le reporter, daté, dans `PLAN.md` (étape 5), avec
l'état de départ de la section 1 et la version testée : la page du Studio l'affiche
(« version installée … »).

## 3. Pendant la tâche 1 : Docker Desktop

Noter ce qui apparaît :

- une demande de redémarrage ;
- une mise à jour de WSL ;
- les conditions de Docker à accepter ;
- le temps jusqu'à la baleine verte.

Si Docker affiche « Virtualization support not detected », la virtualisation est désactivée
dans le BIOS ou l'UEFI. C'est un blocage : il se note comme tel.

## 4. À observer en plus, propre à Windows

- **ZIP d'abord, puis clone.** `demarrer.cmd` conseille à qui a pris le ZIP de reprendre le
  dossier avec VS Code (`Git: Clone`). Le ZIP s'extrait en `free-ai-studio-main`, le clone en
  `free-ai-studio` : deux projets Docker, mais les mêmes noms de conteneurs. Essai à blanc du
  23/09/2026 dans un Docker vide : le second démarrage échoue (`Conflict. The container name
  "/free-ai-studio-voix" is already in use`), le premier Studio reste intact. **Corrigé le
  même jour** : `demarrer.ps1` s'arrête avant de rien construire, nomme l'autre dossier et
  propose deux choix (garder l'ancien, ou supprimer son groupe dans Docker Desktop puis
  relancer ici). Si la personne passe par là, noter si elle comprend le message et ce
  qu'elle fait ensuite.

- **Avertissement au double-clic.** Un `demarrer.cmd` venu d'un ZIP fait-il paraître
  « Fichier ouvert — Avertissement de sécurité » ou SmartScreen ? La personne sait-elle quoi
  cliquer ? Un antivirus le bloque-t-il ?
- **Politique d'exécution.** `demarrer.cmd` lance PowerShell avec `-ExecutionPolicy Bypass`.
  Vérifier qu'aucun refus n'apparaît.
- **Python absent.** La page `/diagnostic` suffit-elle à la place de `self-test.ps1` ?
- **Premier démarrage du chat.** Une fois la page du Studio ouverte par `demarrer.cmd`, combien
  de temps le lien « Chat » reste-t-il sans réponse pendant le premier démarrage d'Open WebUI ?
- **Menu du chat.** Il doit proposer Free AI Auto et, avec la clé Gemini, Free AI Max, sans
  « Arena Model ».
- **Bouton « Mettre à jour » après un redémarrage.** Redémarrer l'ordinateur, puis ouvrir
  la page du Studio : la mention « le veilleur n'est pas lancé » doit être absente. Un
  antivirus signale-t-il le veilleur, un PowerShell sans fenêtre lancé à l'ouverture de
  session ?

## 5. Après

Garder le Studio ou le retirer appartient au propriétaire de l'ordinateur. Pour le retirer :
désinstaller Docker Desktop (Paramètres, Applications), supprimer **les deux** raccourcis
du dossier Démarrage (touches Windows+R, taper `shell:startup`) : « Free AI Studio - mises
a jour » et « Free AI Studio - sonde de la carte ». `demarrer.cmd` pose le second sur toute
machine, avec ou sans carte graphique. Supprimer enfin le dossier du Studio.

Ce que l'essai ne mesure pas : macOS, Linux, les autres versions de Windows ; une seule
personne sur un seul ordinateur ne fait pas une statistique.
