# dofus_linux_auto_switcher (DLAS)

Changement automatique de fenêtre pour jouer **plusieurs comptes Dofus (2 à 8)** sous Linux, sans cliquer ni utiliser de raccourcis : dès que c'est au tour d'un de vos personnages, sa fenêtre passe au premier plan.

> Version actuelle : **0.11.0** (développement en cours, voir `Changelog.txt`).
> Cible : **KDE Plasma** (Wayland ou X11), testé sur Fedora 45 KDE / Wayland.

---

## Fonctionnement

L'outil ne touche pas au jeu : il **observe l'écran** et **donne le focus** aux fenêtres.

1. **Détection des fenêtres** : un petit script KWin (chargé via D-Bus) liste les fenêtres de classe `Dofus.x64` (le lanceur et Chrome sont exclus).
2. **Capture** : chaque fenêtre est capturée par l'API `ScreenShot2` de KWin (fonctionne sous Wayland, même fenêtre non visible).
3. **Analyse d'image** (OpenCV / NumPy) :
   - le bouton **« FIN DE TOUR »** actif (texte blanc + saturation) indique que c'est le tour de cette fenêtre ;
   - la **timeline** (verticale ou horizontale, repérée automatiquement) est lue pour connaître l'ordre d'initiative, distinguer alliés et ennemis et reconnaître vos personnages (signature de couleurs, apprentissage du roster).
4. **Bascule** : la fenêtre dont le bouton est actif reçoit le focus.
5. **Préparation du tour suivant** (prefocus) : en fin de tour, si le prochain combattant est l'un de vos personnages, sa fenêtre est mise en avant tout de suite.
6. **Fin de combat** : quand le bouton disparaît de toutes les fenêtres, le focus revient sur la fenêtre du **chef de groupe** (reconnu à sa couronne).

Un mode `--fast` réduit la latence (fenêtre attendue testée en premier, autres fenêtres une passe sur trois, sortie anticipée dès qu'un tour est détecté).

---

## Installation

Aucun droit administrateur requis : tout est installé dans votre dossier personnel.

```bash
cd dofus_linux_auto_switcher
chmod +x install.sh uninstall.sh
./install.sh
```

Le script :

- crée un environnement Python isolé (`~/.local/share/dofus_linux_auto_switcher/venv`) et y installe `requirements.txt` ;
- installe le lanceur `~/.local/bin/dofus_linux_auto_switcher` (vérifiez que `~/.local/bin` est dans votre `PATH`) ;
- déclare l'autorisation d'accès à `ScreenShot2` de KWin (fichier `.desktop` + `kbuildsycoca6`) ;
- crée la configuration par défaut (`--fast`, arrêt auto après 60 s sans jeu) dans `~/.config/dofus_linux_auto_switcher/` ;
- installe le service **systemd utilisateur** `dofus_linux_auto_switcher.service` ;
- installe l'icône de zone de notification **DLAS_Tray** (entrée de menu + lancement à l'ouverture de session).

> Si l'autorisation de capture est refusée après l'installation, **fermez puis rouvrez votre session** (ou relancez `kbuildsycoca6`).

### Désinstallation

```bash
./uninstall.sh              # demande confirmation
./uninstall.sh --dry-run    # affiche ce qui serait supprimé
./uninstall.sh --yes        # sans confirmation
./uninstall.sh --purge      # supprime aussi la configuration
./uninstall.sh --keep-config
```

Le script arrête l'icône et le service, supprime l'environnement Python, les lanceurs, les entrées de menu, l'autostart et l'unité systemd (y compris celles des anciennes versions nommées `dofus-switcher`). Il **conserve** vos captures, les paquets système et les journaux.

---

## Utilisation

### Au quotidien : l'icône DLAS_Tray

Lancez **DLAS_Tray** (menu d'applications, ou automatiquement à l'ouverture de session).

- **Clic gauche** : activer / désactiver.
- **Clic droit** : menu avec cases à cocher.

| Entrée | Rôle |
|---|---|
| Activé / Désactivé | Information d'état (non cliquable) ; le clic gauche sur l'icône active/désactive |
| Détection Jeu Auto | Le service s'arrête de lui-même 60 s après la fermeture du dernier Dofus et l'icône repasse en « désactivé » |
| Raccourcis clavier | Active les raccourcis globaux « fenêtre suivante / précédente » (voir ci-dessous) |
| Fast | Profil rapide (`--fast`) |
| Prefocus | Préparation du tour suivant (désactivé = `--no-prefocus`) |
| Leader-detect | Retour sur le chef de groupe en fin de combat (désactivé = `--no-leader`) |
| Quitter | Ferme l'icône |

**Raccourcis clavier** (utilisables aussi hors combat, tant que l'icône est lancée) :

| Touches par défaut | Action |
|---|---|
| `Ctrl+Alt+→` | Fenêtre Dofus suivante |
| `Ctrl+Alt+←` | Fenêtre Dofus précédente |

Les touches se changent dans *Paramètres système → Raccourcis*, composant « Dofus Linux Auto Switcher ». Les flèches seules ne sont pas proposées : un raccourci global les rendrait inutilisables dans tout le système. Si l'enregistrement échoue (menu : « Raccourcis clavier (indisponible) »), créez deux raccourcis personnalisés qui lancent `dofus_linux_auto_switcher next` et `dofus_linux_auto_switcher prev`.

Couleurs de l'œuf : **émeraude** = actif, **ébène** = inactif, **pourpre** = erreur. Les choix sont enregistrés dans `~/.config/dofus_linux_auto_switcher/` et le service est relancé automatiquement.

### En ligne de commande

```bash
dofus_linux_auto_switcher list                 # fenêtres détectées
dofus_linux_auto_switcher watch --fast         # surveillance (bascule automatique)
dofus_linux_auto_switcher watch --dry-run --debug   # observer sans changer le focus
dofus_linux_auto_switcher focus 1              # focus sur une fenêtre
dofus_linux_auto_switcher next | prev          # fenêtre suivante / précédente
dofus_linux_auto_switcher capture              # enregistre une capture par fenêtre
dofus_linux_auto_switcher analyze dofus-captures/*.png   # analyse hors ligne
dofus_linux_auto_switcher --version
```

Service systemd (géré en général par l'icône) :

```bash
systemctl --user start|stop|status dofus_linux_auto_switcher
systemctl --user enable dofus_linux_auto_switcher   # démarrage à l'ouverture de session (facultatif)
journalctl --user -u dofus_linux_auto_switcher -f   # journaux
```

### Options

**Globales**

| Option | Description |
|---|---|
| `--match REGEX` | Filtre sur la classe de fenêtre (défaut `^dofus`) |
| `--match-title REGEX` | Filtre supplémentaire sur le titre |
| `--exclude REGEX` | Exclusion (défaut `launcher`) |
| `--version` | Affiche la version |

**Commande `watch`**

| Option | Description |
|---|---|
| `--fast` | Profil à faible latence (plus de CPU) |
| `--dry-run` | Détecte et journalise sans changer de fenêtre |
| `--debug` | Journal détaillé (temps de capture et d'analyse par fenêtre) |
| `--full-search` | Recherche la timeline et le bouton dans l'image entière (si l'interface est déplacée) |
| `--interval S` | Période de scrutation en jeu |
| `--idle-interval S` | Période hors combat |
| `--lazy-interval S` | Période des fenêtres non attendues |
| `--confirm N` | Détections consécutives avant bascule (défaut 2) |
| `--refresh N` | Fréquence de rafraîchissement de la lecture de timeline (défaut 2) |
| `--auto-exit SECONDES` | Arrêt si aucune fenêtre Dofus pendant ce délai |
| `--no-prefocus` | Désactive la préparation du tour suivant |
| `--no-leader` | Désactive le retour sur le chef de groupe |
| `--end-confirm N` | Balayages sans bouton pour conclure à la fin de combat (défaut 3) |
| `--prepare-timeout S` | Délai max de préparation du tour suivant (défaut 2) |

Pour modifier les options par défaut du service, éditez `~/.config/dofus_linux_auto_switcher/options.env` (`DLAS_OPTIONS=--fast`) ou utilisez `dlas-config` (boîte de dialogue à cocher).

---

## Dépendances

| Dépendance | Rôle | Obligatoire |
|---|---|---|
| **KDE Plasma** (KWin 6 ; 5 partiel), Wayland ou X11 | Gestion des fenêtres, scripts KWin, capture `ScreenShot2` | Oui |
| **Python ≥ 3.9** + `python3-venv` | Exécution et environnement isolé | Oui |
| `dbus-fast` (≥ 2.0) | Communication D-Bus avec KWin, icône de notification (StatusNotifierItem + dbusmenu) | Oui |
| `numpy` | Calcul sur les images capturées | Oui |
| `opencv-python-headless` | Analyse d'image : masques, template matching, histogrammes de couleur | Oui |
| **systemd** (session utilisateur) | Service `dofus_linux_auto_switcher.service` | Oui (pour le service/l'icône) |
| `kbuildsycoca6` / `kbuildsycoca5` | Prise en compte de l'autorisation de capture et des entrées de menu | Recommandé |
| `kdialog` ou `zenity` | Fenêtre de configuration `dlas-config` | Facultatif |
| `notify-send` | Notifications éventuelles | Facultatif |

Paquets système usuels : `python3`, `python3-venv` (Debian/Ubuntu : `python3-venv`), `kdialog`. Les paquets Python sont installés par `install.sh` depuis `requirements.txt`.

---

## Limites connues

- KDE uniquement pour l'instant (pas de GNOME, wlroots ni X11 hors KWin).
- Interface du jeu supposée à l'échelle usuelle ; une interface très modifiée peut nécessiter `--full-search`.
- Validé de 2 à 4 comptes ; 5 à 8 comptes à confirmer en conditions réelles.
- Le projet n'est pas affilié à Ankama ; il ne lit que l'image de l'écran et n'interagit pas avec le client du jeu.

---

## Crédits

Ce projet (scripts, installeurs, documentation) a été conçu et généré par **Claude** (Anthropic), en collaboration itérative avec son utilisateur, qui l'a testé et validé sur sa machine (Fedora 45 KDE, Wayland, 2 à 4 comptes) et a orienté chaque évolution.
