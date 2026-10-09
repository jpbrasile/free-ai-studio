"""Le contrat d'une étape (phase 1) : des entrées, une fonction, des sorties, un juge, et une clé qui dit si
l'étape est déjà faite.

`Etape.fonction(entrees) -> sorties` est pure : elle ne lit que ses entrées (chemins de fichiers, octets ou valeurs
JSON) et rend ses sorties ; elle n'écrit rien. `executer` fait le reste, pour toutes les étapes de la même façon :
- la clé : provenance.cle_etape(nom, empreintes des entrées, réglages, version) ; un résultat de même clé dans
  `dossier` et l'étape est sautée (« saute ») ;
- jusqu'à `essais` essais, chacun noté ; la fonction reçoit le numéro d'essai sous `essai` (1, 2…), hors de la
  clé : une graine qui change d'un essai à l'autre ne change pas l'étape ; une ValueError de la fonction est un
  refus, comme dans tour360 ;
- l'arrêt « sans progrès » : `arret(tentatives)`, par défaut sans_progres.garde (familles, n = 2), pour les juges
  en phrases libres des films ; `arret_motif_exact` (tour360.meme_refus) pour les verdicts en gabarits du tour,
  dont les familles ne distinguent rien (docs/atelier/FLUX.md, mesure du 09/10) ;
- `garder_refus` : chaque sortie en octets d'un essai refusé écrite sous `<nom>_refuse_<n><ext>` (le
  gros_plan_refuse_N.png d'aujourd'hui) ;
- en mode contrôle, après un essai accepté : tour360.Attente(nom), comme Tour.derouler.

Attente et Arret sont ceux de tour360, importé seulement à l'usage (dans les fonctions, et `flux.Arret` /
`flux.Attente` par __getattr__) : tour360 pourra importer flux sans boucle. sans_progres fait de même.
La fonction ne reçoit que les entrées déclarées, `essai` et `reglages` : rien hors de la clé ne l'atteint.
Pas encore branché : ni app.py, ni tour360.py, ni film_auto.py ne l'appellent.
"""
import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import provenance
import sans_progres

SUFFIXE = ".etape.json"
N_SANS_PROGRES = 2
RESERVES = ("essai", "reglages")      # passés à la fonction en plus des entrées : jamais des noms d'entrée
SANS_RAISON = "refus sans raison"


def __getattr__(nom):
    if nom in ("Arret", "Attente"):
        import tour360
        return getattr(tour360, nom)
    raise AttributeError(nom)


def _arret(texte):
    import tour360
    return tour360.Arret(texte)


def _attente(nom):
    import tour360
    return tour360.Attente(nom)


def arret_familles(tentatives: list):
    """Par défaut : la garde des familles (sans_progres.garde, n = 2)."""
    return sans_progres.garde(tentatives, N_SANS_PROGRES)


def arret_motif_exact(tentatives: list):
    """La garde d'aujourd'hui du tour : le même motif (tour360.motif_refus, chiffres compris) deux fois de suite,
    sur le même objet et la même entrée (tour360.meme_refus)."""
    import tour360
    if not tentatives:
        return None
    der = tentatives[-1]
    refus = []
    for t in tentatives:
        if t.get("objet") != der.get("objet"):
            continue
        if t.get("verdict") == "ok" or t.get("entree") != der.get("entree"):
            refus = []
            continue
        refus.append(tour360.motif_refus(t.get("raison")))
    if der.get("verdict") != "ok" and tour360.meme_refus(refus):
        return "même motif 2 fois de suite sur %s : %s" % (der.get("objet"), refus[-1])
    return None


@dataclass
class Etape:
    nom: str
    entrees: tuple                  # noms des entrées attendues
    sorties: tuple                  # noms des sorties ; une sortie en octets est écrite dans `dossier` sous ce nom
    fonction: Callable              # fonction(entrées déclarées + essai + reglages) -> {sortie: octets | valeur}
    juge: Optional[Callable] = None  # juge(sorties) -> None si bon, sinon la raison du refus
    essais: int = 3
    version: int = 1
    fichiers: tuple = ()            # entrées qui sont des chemins de fichier (str ou Path) : empreinte du contenu

    def __post_init__(self):
        inconnus = set(self.fichiers) - set(self.entrees)
        if inconnus:
            raise ValueError("%s : fichiers hors des entrées %s" % (self.nom, ", ".join(sorted(inconnus))))


def empreinte_entree(valeur, fichier: bool = False) -> str:
    """Un fichier par son contenu (un Path, ou un str quand l'entrée est déclarée dans `Etape.fichiers` ; un str
    non déclaré est un texte et se hache comme tel), des octets par leur sha256, une liste par celles de ses
    éléments (les photos d'un personnage), le reste par son JSON canonique."""
    if isinstance(valeur, Path) or (fichier and isinstance(valeur, str)):
        return provenance.empreinte_fichier(valeur)
    if isinstance(valeur, (bytes, bytearray)):
        return hashlib.sha256(valeur).hexdigest()
    if isinstance(valeur, (list, tuple)):
        return provenance.empreinte([empreinte_entree(v, fichier) for v in valeur])
    return provenance.empreinte(valeur)


def cle(etape: Etape, entrees: dict, reglages: Optional[dict] = None) -> str:
    reserves = set(RESERVES) & (set(etape.entrees) | set(etape.fichiers))
    if reserves:
        raise KeyError("%s : noms d'entrée réservés %s" % (etape.nom, ", ".join(sorted(reserves))))
    manque = set(etape.entrees) - set(entrees)
    if manque:
        raise KeyError("%s : entrées manquantes %s" % (etape.nom, ", ".join(sorted(manque))))
    return provenance.cle_etape(etape.nom, {k: empreinte_entree(entrees[k], k in etape.fichiers)
                                            for k in etape.entrees}, reglages or {}, etape.version)


def _sha(octets) -> str:
    return hashlib.sha256(octets).hexdigest()


def _resultat(etape: Etape, dossier: Path, la_cle: str):
    """Les sorties d'un résultat de même clé, ou None (absent, autre clé, un fichier de sortie manquant ou dont le
    contenu n'a plus l'empreinte notée : réécrit après la fiche, ou coupé par un arrêt brutal)."""
    try:
        fait = json.loads((dossier / (etape.nom + SUFFIXE)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if fait.get("cle") != la_cle:
        return None
    sorties = dict(fait.get("valeurs") or {})
    shas = fait.get("sha256") or {}
    for nom in fait.get("fichiers") or []:
        try:
            if provenance.empreinte_fichier(dossier / nom) != shas.get(nom):     # lu par blocs
                return None
        except OSError:
            return None
        sorties[nom] = dossier / nom
    return sorties if set(sorties) == set(etape.sorties) else None


def _remplacer(chemin: Path, octets: bytes):
    """Un fichier temporaire au nom unique dans le même dossier, puis os.replace : jamais un fichier à moitié écrit
    sous son nom ; en cas d'échec (os.replace refusé sous Windows…), le temporaire est retiré."""
    fd, tmp = tempfile.mkstemp(dir=chemin.parent, prefix=chemin.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(octets)
        os.chmod(tmp, 0o644)      # mkstemp crée en 0600 : lisible par un autre UID du conteneur (sans effet sous Windows)
        os.replace(tmp, chemin)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _ecrire(etape: Etape, dossier: Path, la_cle: str, sorties: dict) -> dict:
    """La fiche d'abord mise en JSON (une valeur qui ne s'y met pas, un Path, échoue avant tout fichier), puis chaque
    sortie, puis la fiche avec l'empreinte de chacune : un arrêt entre les deux laisse une fiche dont les empreintes
    ne collent plus, donc pas de saut (_resultat)."""
    fichiers, valeurs, shas, rendu = [], {}, {}, {}
    for nom in etape.sorties:
        v = sorties[nom]
        if isinstance(v, (bytes, bytearray)):
            fichiers.append(nom)
            shas[nom] = _sha(v)
            rendu[nom] = dossier / nom
        else:
            valeurs[nom] = rendu[nom] = v
    fiche = json.dumps({"cle": la_cle, "fichiers": fichiers, "sha256": shas, "valeurs": valeurs,
                        "version": etape.version}, ensure_ascii=False, sort_keys=True).encode("utf-8")
    dossier.mkdir(parents=True, exist_ok=True)
    for nom in fichiers:
        _remplacer(dossier / nom, bytes(sorties[nom]))
    _remplacer(dossier / (etape.nom + SUFFIXE), fiche)
    return rendu


def _garder_refus(etape: Etape, dossier: Path, sorties: dict, n: int):
    dossier.mkdir(parents=True, exist_ok=True)
    for nom in etape.sorties:
        v = sorties.get(nom)
        if isinstance(v, (bytes, bytearray)):
            p = Path(nom)
            (dossier / ("%s_refuse_%d%s" % (p.stem, n, p.suffix))).write_bytes(v)


def executer(etape: Etape, entrees: dict, dossier, noter: Callable, controle: bool = False,
             reglages: Optional[dict] = None, arret: Optional[Callable] = None, garder_refus: bool = False,
             erreurs_comme_refus: bool = True, sauter: bool = True) -> dict:
    """Les sorties de l'étape ({nom: Path pour un fichier, valeur sinon}). `noter(quoi, **champs)` comme
    Tour.noter : « saute », puis un « essai » par essai, « sans_progres » à l'arrêt. `arret(tentatives) -> raison |
    None` (défaut : arret_familles). Arret si aucun essai n'est accepté ; Attente(nom) en contrôle après un essai
    accepté (pas après un saut : le résultat attendait déjà). `erreurs_comme_refus=False` (le tour, W4) : une
    ValueError de la fonction est notée (verdict « erreur ») et sautée, comme dans tour360 : elle n'entre pas dans
    les tentatives, ne déclenche pas la garde et ne la remet pas à zéro ; sa raison reste celle de l'Arret final
    si aucun essai ne suit. `sauter=False` (le tour, W4 : son seul saut est celui de tour.json) : un résultat de
    même clé est rejoué, et l'essai accepté réécrit sorties et fiche comme d'habitude."""
    arret = arret or arret_familles
    dossier = Path(dossier)
    la_cle = cle(etape, entrees, reglages)
    deja = _resultat(etape, dossier, la_cle) if sauter else None
    if deja is not None:
        noter("saute", etape=etape.nom, cle=la_cle)
        return deja
    tentatives, raison = [], ""
    # seulement ce qui est dans la clé : les entrées déclarées, le numéro d'essai (hors clé, voulu) et les réglages
    vues = {k: entrees[k] for k in etape.entrees}
    for n in range(1, etape.essais + 1):
        try:
            sorties = etape.fonction(dict(vues, essai=n, reglages=dict(reglages or {})))
        except ValueError as exc:
            sorties, raison = None, str(exc) or SANS_RAISON
            if not erreurs_comme_refus:
                noter("essai", etape=etape.nom, essai=n, cle=la_cle, verdict="erreur", raison=raison)
                continue
        else:
            manque = set(etape.sorties) - set(sorties or {})
            if manque:      # une faute de la fonction, pas un refus : ne pas la payer encore
                raise TypeError("%s : sorties manquantes %s" % (etape.nom, ", ".join(sorted(manque))))
            raison = etape.juge(sorties) if etape.juge else None
            if raison is not None and not str(raison).strip():
                raison = SANS_RAISON         # « » n'est pas « bon » : un refus, avec une raison qui se lit
        if raison is None:
            # écrit AVANT de noter « ok » : un échec d'écriture ne laisse jamais un journal « ok » sans rien sur disque
            rendu = _ecrire(etape, dossier, la_cle, sorties)
            noter("essai", etape=etape.nom, essai=n, cle=la_cle, verdict="ok", raison=None)
            if controle:
                raise _attente(etape.nom)
            return rendu
        noter("essai", etape=etape.nom, essai=n, cle=la_cle, verdict="refus", raison=raison)
        if garder_refus and sorties:
            _garder_refus(etape, dossier, sorties, n)
        tentatives.append({"objet": etape.nom, "verdict": "refus", "raison": raison, "entree": la_cle})
        stop = arret(tentatives)
        if stop:
            noter("sans_progres", etape=etape.nom, raison=stop)
            break
    raise _arret("%s n'a pas pu être fait : %s" % (etape.nom, raison))
