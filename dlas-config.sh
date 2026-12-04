#!/usr/bin/env bash
# DLAS_Config : choisit les options de dofus_linux_auto_switcher (cases à cocher), puis redémarre le service
# s'il tourne. Utilise kdialog (KDE) ou zenity (GNOME...) ; à défaut, saisie au terminal.
set -euo pipefail

CONF_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/dofus_linux_auto_switcher"
CONF="$CONF_DIR/options.env"
SERVICE="dofus_linux_auto_switcher.service"
mkdir -p "$CONF_DIR"

# option|description
OPTIONS=(
  "--fast|Profil rapide (cadence élevée, balayage réduit)"
  "--no-prefocus|Ne pas préparer le tour suivant"
  "--no-leader|Ne pas remonter le chef de groupe en fin de combat"
  "--full-search|Rechercher bouton/timeline dans l'image si déplacés (inclus dans --fast)"
  "--dry-run|Simulation : détecte sans changer de fenêtre"
  "--debug|Journal détaillé (journalctl --user -u dofus_linux_auto_switcher)"
)

current="--fast"
if [ -f "$CONF" ]; then
  current="$(sed -n 's/^DLAS_OPTIONS=//p' "$CONF" | tail -n1)"
fi

# Ni les étiquettes ni les libellés ne doivent commencer par « -- » : kdialog les prendrait pour
# ses propres options (d'où « Options inconnues »).
selected=""
rc=0
if command -v kdialog >/dev/null 2>&1; then
  args=()
  for o in "${OPTIONS[@]}"; do
    key="${o%%|*}"; desc="${o#*|}"
    state=off; case " $current " in *" $key "*) state=on;; esac
    args+=("${key#--}" "$desc  [$key]" "$state")
  done
  selected="$(kdialog --title "DLAS_Config" --separate-output \
      --checklist "Options de dofus_linux_auto_switcher :" "${args[@]}")" || rc=$?
elif command -v zenity >/dev/null 2>&1; then
  args=()
  for o in "${OPTIONS[@]}"; do
    key="${o%%|*}"; desc="${o#*|}"
    state=FALSE; case " $current " in *" $key "*) state=TRUE;; esac
    args+=("$state" "${key#--}" "$desc  [$key]")
  done
  selected="$(zenity --list --checklist --title "DLAS_Config" \
      --text "Options de dofus_linux_auto_switcher :" --column "" --column "Option" --column "Effet" \
      --separator=$'\n' --width 700 --height 380 "${args[@]}")" || rc=$?
else
  echo "Ni kdialog ni zenity : saisissez les options séparées par des espaces, sans « -- » (actuel : $current)"
  read -r -p "> " selected
  selected="${selected// /$'\n'}"
fi
if [ "$rc" -eq 1 ]; then exit 0; fi          # annulé
if [ "$rc" -ne 0 ]; then                     # vraie erreur : on la montre
  echo "DLAS_Config : la fenêtre de choix a échoué (code $rc)." >&2
  command -v notify-send >/dev/null 2>&1 && notify-send "DLAS_Config" "La fenêtre de choix a échoué (code $rc)." || true
  exit "$rc"
fi

# On ne garde que les options connues.
opts=""
for o in "${OPTIONS[@]}"; do
  key="${o%%|*}"
  if printf '%s\n' "$selected" | grep -qxF -- "${key#--}"; then opts="$opts $key"; fi
done
opts="${opts# }"
printf 'DLAS_OPTIONS=%s\n' "$opts" > "$CONF"

msg="Options enregistrées : ${opts:-(aucune)}"
if systemctl --user is-active --quiet "$SERVICE"; then
  systemctl --user restart "$SERVICE" && msg="$msg — service redémarré"
fi
echo "$msg"
command -v notify-send >/dev/null 2>&1 && notify-send "DLAS" "$msg" || true
