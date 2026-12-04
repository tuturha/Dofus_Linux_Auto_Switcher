#!/usr/bin/env bash
# Installe dofus_linux_auto_switcher dans un environnement virtuel isolé (Fedora / Ubuntu / Arch...).
# - venv avec --copies : l'interpréteur Python est une vraie copie, ce qui permet d'autoriser
#   uniquement CET interpréteur (et pas tout Python du système) à capturer des fenêtres via KWin.
# - enregistre l'autorisation KWin (fichier .desktop avec X-KDE-DBUS-Restricted-Interfaces).
# - si pip ne sait pas installer numpy/OpenCV (version de Python trop récente), repli sur les
#   paquets système (python3-opencv / python-opencv).
set -euo pipefail

APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/dofus_linux_auto_switcher"
BIN_DIR="$HOME/.local/bin"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

command -v python3 >/dev/null || { echo "python3 introuvable."; exit 1; }
mkdir -p "$APP_DIR" "$BIN_DIR" "$APPS_DIR"
APP_DIR="$(readlink -f "$APP_DIR")"
PY="$APP_DIR/venv/bin/python"

make_venv() {
  if ! python3 -m venv --copies --clear "$@" "$APP_DIR/venv"; then
    echo "Le module venv est manquant. Sur Ubuntu/Debian : sudo apt install python3-venv"
    exit 1
  fi
  "$PY" -m pip install --quiet --upgrade pip
}

make_venv
if ! "$PY" -m pip install --quiet -r "$HERE/requirements.txt"; then
  echo "pip n'a pas pu installer numpy/OpenCV : repli sur les paquets système."
  make_venv --system-site-packages
  "$PY" -m pip install --quiet "dbus-fast>=2.0"
  if ! "$PY" -c "import cv2, numpy" 2>/dev/null; then
    echo "Installez OpenCV pour Python avec votre gestionnaire de paquets, puis relancez ./install.sh :"
    echo "  Fedora : sudo dnf install python3-opencv python3-numpy"
    echo "  Ubuntu : sudo apt install python3-opencv python3-numpy"
    echo "  Arch   : sudo pacman -S python-opencv python-numpy"
    exit 1
  fi
fi

install -m 0755 "$HERE/dofus_linux_auto_switcher.py" "$APP_DIR/dofus_linux_auto_switcher.py"
PYBIN="$(readlink -f "$PY")"

cat > "$BIN_DIR/dofus_linux_auto_switcher" <<LAUNCHER
#!/usr/bin/env bash
exec "$PYBIN" "$APP_DIR/dofus_linux_auto_switcher.py" "\$@"
LAUNCHER
chmod +x "$BIN_DIR/dofus_linux_auto_switcher"

# Autorisation KWin pour l'API de capture (interface restreinte).
cat > "$APPS_DIR/dofus_linux_auto_switcher.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Dofus Linux Auto Switcher
Comment=Bascule et capture de fenêtres Dofus via KWin
Exec=$PYBIN
NoDisplay=true
X-KDE-DBUS-Restricted-Interfaces=org.kde.KWin.ScreenShot2
DESKTOP

# Rafraîchit le cache des applications KDE pour que KWin voie le fichier.
if command -v kbuildsycoca6 >/dev/null; then kbuildsycoca6 >/dev/null 2>&1 || true
elif command -v kbuildsycoca5 >/dev/null; then kbuildsycoca5 >/dev/null 2>&1 || true; fi

# ---------------------------------------------------------------------------
# Service utilisateur systemd (aucun droit administrateur) + entrées de menu DLAS_*
# ---------------------------------------------------------------------------
CONF_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/dofus_linux_auto_switcher"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
mkdir -p "$CONF_DIR" "$UNIT_DIR"
[ -f "$CONF_DIR/options.env" ] || echo "DLAS_OPTIONS=--fast" > "$CONF_DIR/options.env"
# Arrêt automatique du service sans fenêtre Dofus (géré depuis le menu de l'icône)
[ -f "$CONF_DIR/auto.env" ] || echo "DLAS_AUTO=--auto-exit 60" > "$CONF_DIR/auto.env"

install -m 0755 "$HERE/dlas-config.sh" "$BIN_DIR/dlas-config"

cat > "$UNIT_DIR/dofus_linux_auto_switcher.service" <<UNIT
[Unit]
Description=Dofus Linux Auto Switcher (bascule automatique des fenêtres Dofus)
After=graphical-session.target

[Service]
Type=simple
Environment=PYTHONUNBUFFERED=1
EnvironmentFile=-%E/dofus_linux_auto_switcher/options.env
EnvironmentFile=-%E/dofus_linux_auto_switcher/auto.env
ExecStart=$BIN_DIR/dofus_linux_auto_switcher watch \$DLAS_OPTIONS \$DLAS_AUTO
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
UNIT
systemctl --user daemon-reload 2>/dev/null || echo "systemctl --user indisponible : service non enregistré."

entry() {  # entry <fichier> <nom> <commentaire> <commande>
  cat > "$APPS_DIR/$1.desktop" <<ENTRY
[Desktop Entry]
Type=Application
Name=$2
Comment=$3
Exec=$4
Icon=input-gaming
Terminal=false
Categories=Game;Utility;
ENTRY
}
# Anciennes entrées DLAS_ON / DLAS_OFF / DLAS_Config (versions précédentes) : tout se gère
# désormais depuis l'icône DLAS_Tray.
rm -f "$APPS_DIR/dlas-on.desktop" "$APPS_DIR/dlas-off.desktop" "$APPS_DIR/dlas-config.desktop"

# Icône de zone de notification (DLAS_Tray) : lancée dans le menu et à l'ouverture de session.
install -m 0755 "$HERE/dlas_tray.py" "$APP_DIR/dlas_tray.py"
cat > "$BIN_DIR/dlas-tray" <<TRAYBIN
#!/usr/bin/env bash
exec "$PYBIN" "$APP_DIR/dlas_tray.py" "\$@"
TRAYBIN
chmod +x "$BIN_DIR/dlas-tray"
entry dlas-tray "DLAS_Tray" "Icône de zone de notification pour dofus_linux_auto_switcher" "$BIN_DIR/dlas-tray"
AUTOSTART_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/autostart"
mkdir -p "$AUTOSTART_DIR"
cp "$APPS_DIR/dlas-tray.desktop" "$AUTOSTART_DIR/dlas-tray.desktop"   # supprimez ce fichier pour ne plus la lancer au démarrage

if command -v kbuildsycoca6 >/dev/null; then kbuildsycoca6 >/dev/null 2>&1 || true; fi

echo "Installé : $BIN_DIR/dofus_linux_auto_switcher (vérifiez que ~/.local/bin est dans votre PATH)."
echo "Lancez DLAS_Tray (menu d'applications ; lancée aussi à l'ouverture de session) : clic gauche = activer/désactiver, clic droit = menu et options (défaut : --fast)."
echo "Démarrage automatique à l'ouverture de session (facultatif) : systemctl --user enable dofus_linux_auto_switcher"
