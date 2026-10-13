#!/usr/bin/env bash
# Sonde de la carte, cote hote. Jumeau de scripts/sonde-carte.ps1 ;
# tests/test_gpu_local.py garde les deux alignes.
#
# Le conteneur ne voit pas les processus de l'hote (autre espace de noms), et
# `nvidia-smi` ne voit pas un processus qui a pris la carte sans encore y
# ecrire. Cette sonde ecrit toutes les ~10 s, dans config/etat-carte-hote.json,
# les processus surveilles. Absent, illisible ou vieux de plus de 30 s : le
# Studio compte la carte PRISE. Elle n'arrete aucun processus.
#
#   ./scripts/sonde-carte.sh            en boucle (lancee par start.sh)
#   ./scripts/sonde-carte.sh --une-fois un seul releve
#
# Noms surveilles : SONDE_CARTE_NOMS (defaut : julia), separes par des espaces.
set -u

racine="$(cd "$(dirname "$0")/.." && pwd)"
cible="${SONDE_CARTE_SORTIE:-$racine/config/etat-carte-hote.json}"
provisoire="$cible.tmp"
intervalle="${SONDE_CARTE_INTERVALLE:-10}"
noms="${SONDE_CARTE_NOMS:-julia}"
# La file de travaux de l'hote (un .json par travail en cours, `pid_executant` et `ressources`) : voir le jumeau.
dossier_file="${SONDE_CARTE_FILE:-$HOME/h3r_runs/_file/encours}"
mkdir -p "$racine/config"

# Le parent de `$1`, lu dans /proc (le nom entre parentheses peut contenir des espaces).
parent_de() {
  sed -n 's/.*) [A-Za-z] \([0-9][0-9]*\) .*/\1/p' "/proc/$1/stat" 2>/dev/null
}

# Le travail de la file dont `$1` descend, sur une ligne « id ressources » ; rien sinon, ou s'il est illisible.
travail_de() {
  local c i f t exe id res
  c=$(parent_de "$1")
  for i in $(seq 1 64); do
    [ -n "$c" ] && [ "$c" -gt 0 ] 2>/dev/null || return 0
    for f in "$dossier_file"/*.json; do
      [ -f "$f" ] || continue
      t=$(tr -d '\n\r' < "$f")
      exe=$(printf '%s' "$t" | sed -n 's/.*"pid_executant": *\([0-9][0-9]*\).*/\1/p')
      if [ "$exe" = "$c" ]; then
        id=$(printf '%s' "$t" | sed -n 's/.*"id": *"\([^"]*\)".*/\1/p')
        res=$(printf '%s' "$t" | sed -n 's/.*"ressources": *\[\([^]]*\)\].*/[\1]/p' | tr -d ' ')
        [ -n "$id" ] && [ -n "$res" ] && printf '%s %s\n' "$id" "$res"
        return 0
      fi
    done
    c=$(parent_de "$c")
  done
}

ecrire_releve() {
  local locataires="" ignores="" surveilles="" n pid calcul travail
  calcul=" $(nvidia-smi --query-compute-apps=pid --format=csv,noheader 2>/dev/null | tr -d ' ' | tr '\n' ' ') "
  for n in $noms; do
    surveilles="$surveilles${surveilles:+,}\"$n\""
    for pid in $(pgrep -x "$n" 2>/dev/null); do
      travail=$(travail_de "$pid")
      # Ignore (voir le jumeau) : un travail de la file sans "gpu", et nvidia-smi ne le voit pas calculer.
      case "$travail|$calcul" in
        "|"*|*'"gpu"'*"|"*|*" $pid "*)
          locataires="$locataires${locataires:+,}{\"nom\":\"$n\",\"pid\":$pid}" ;;
        *)
          ignores="$ignores${ignores:+,}{\"nom\":\"$n\",\"pid\":$pid,\"travail\":\"${travail%% *}\"}" ;;
      esac
    done
  done
  # Ecrit a cote puis deplace : le Studio ne lit jamais un fichier a moitie ecrit.
  printf '{"ecrit_le_epoch":%s,"surveilles":[%s],"locataires":[%s],"ignores":[%s]}\n' \
    "$(date +%s)" "$surveilles" "$locataires" "$ignores" > "$provisoire" &&
    mv -f "$provisoire" "$cible"
}

if [ "${1:-}" = "--une-fois" ]; then
  ecrire_releve && cat "$cible"
  exit $?
fi

# Une seule sonde par dossier.
exec 9>"$racine/config/.sonde-carte.verrou"
if command -v flock >/dev/null 2>&1 && ! flock -n 9; then
  echo "Une sonde de la carte tourne deja pour ce dossier : rien a faire."
  exit 0
fi

while true; do
  ecrire_releve || echo "Releve non ecrit." >&2
  sleep "$intervalle"
done
