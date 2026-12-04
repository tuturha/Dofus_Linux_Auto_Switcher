#!/usr/bin/env bash
# Désinstalle proprement Dofus Linux Auto Switcher (DLAS) de votre session utilisateur.
# Supprime AUSSI les installations des versions précédentes (ancien nom « dofus-switcher »).
# Aucun droit administrateur : tout se trouve dans votre dossier personnel.
#
# Usage : ./uninstall.sh [--dry-run] [--yes] [--purge | --keep-config]
#   --dry-run      affiche ce qui serait supprimé, sans rien toucher
#   --yes, -y      ne demande pas de confirmation
#   --purge        supprime aussi la configuration (~/.config/<nom>/)
#   --keep-config  conserve la configuration (sinon : question posée)
set -uo pipefail

DRY=0; YES=0; CONF=ask
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    -y|--yes) YES=1 ;;
    --purge) CONF=purge ;;
    --keep-config) CONF=keep ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "Option inconnue : $a" >&2; exit 2 ;;
  esac
done

DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
CFG="${XDG_CONFIG_HOME:-$HOME/.config}"
BIN="$HOME/.local/bin"
NAMES=(dofus_linux_auto_switcher dofus-switcher)      # nouveau nom, puis ancien nom

# Garde-fou : on ne supprime que des chemins précis, situés dans le dossier personnel.
safe_rm() {
  local p="$1"
  [ -n "$p" ] || return 0
  case "$p" in "$HOME"/?*) ;; *) echo "Refusé (hors du dossier personnel) : $p" >&2; return 0 ;; esac
  if [ -e "$p" ] || [ -L "$p" ]; then
    if [ "$DRY" -eq 1 ]; then echo "  [simulation] supprimerait : $p"
    else rm -rf -- "$p" && echo "  supprimé : $p"; fi
  fi
}

# ---- Inventaire ------------------------------------------------------------
FILES=()
for n in "${NAMES[@]}"; do
  FILES+=("$DATA/$n" "$BIN/$n" "$DATA/applications/$n.desktop" "$CFG/systemd/user/$n.service")
done
FILES+=("$BIN/dlas-tray" "$BIN/dlas-config"
        "$DATA/applications/dlas-tray.desktop" "$CFG/autostart/dlas-tray.desktop"
        "$DATA/applications/dlas-on.desktop" "$DATA/applications/dlas-off.desktop"
        "$DATA/applications/dlas-config.desktop")
CONFDIRS=()
for n in "${NAMES[@]}"; do CONFDIRS+=("$CFG/$n"); done

found=()
for p in "${FILES[@]}" "${CONFDIRS[@]}"; do [ -e "$p" ] || [ -L "$p" ] && found+=("$p"); done
if [ "${#found[@]}" -eq 0 ]; then echo "Rien à désinstaller : aucune installation trouvée."; exit 0; fi

echo "Éléments trouvés :"
printf '  %s\n' "${found[@]}"
if [ "$DRY" -eq 0 ] && [ "$YES" -eq 0 ]; then
  read -r -p "Désinstaller ? [o/N] " rep
  case "$rep" in o|O|oui|OUI|y|Y) ;; *) echo "Annulé."; exit 0 ;; esac
fi
if [ "$CONF" = ask ]; then
  has_conf=0; for d in "${CONFDIRS[@]}"; do [ -d "$d" ] && has_conf=1; done
  if [ "$has_conf" -eq 1 ] && [ "$DRY" -eq 0 ] && [ "$YES" -eq 0 ]; then
    read -r -p "Supprimer aussi la configuration (options, choix de l'icône) ? [o/N] " rep
    case "$rep" in o|O|oui|OUI|y|Y) CONF=purge ;; *) CONF=keep ;; esac
  else
    CONF=$([ "$YES" -eq 1 ] && echo keep || echo purge)    # simulation : montre le cas complet
  fi
fi

run() { if [ "$DRY" -eq 1 ]; then echo "  [simulation] $*"; else "$@" >/dev/null 2>&1 || true; fi; }

# ---- 1. Processus et services ---------------------------------------------
echo "Arrêt des processus et des services…"
run pkill -f "dlas_tray.py"
for n in "${NAMES[@]}"; do
  run systemctl --user disable --now "$n.service"
  run systemctl --user reset-failed "$n.service"
done
run pkill -f "dofus_linux_auto_switcher.py watch"
run pkill -f "dofus_switcher.py watch"

# ---- 2. Fichiers ----------------------------------------------------------
echo "Suppression des fichiers…"
for p in "${FILES[@]}"; do safe_rm "$p"; done
if [ "$CONF" = purge ]; then
  for d in "${CONFDIRS[@]}"; do safe_rm "$d"; done
else
  for d in "${CONFDIRS[@]}"; do [ -d "$d" ] && echo "  configuration conservée : $d"; done
fi

# ---- 3. Rafraîchissement des caches ---------------------------------------
run systemctl --user daemon-reload
if command -v kbuildsycoca6 >/dev/null 2>&1; then run kbuildsycoca6
elif command -v kbuildsycoca5 >/dev/null 2>&1; then run kbuildsycoca5; fi

echo
if [ "$DRY" -eq 1 ]; then echo "Simulation terminée : rien n'a été modifié."
else
  echo "Désinstallation terminée."
  echo "Non touchés : vos captures (dofus-captures/), les paquets système (python3-venv, kdialog…)"
  echo "et le fichier de logs du journal systemd (il expire seul)."
fi
