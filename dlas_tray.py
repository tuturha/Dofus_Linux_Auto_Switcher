#!/usr/bin/env python3
"""DLAS_Tray : icône de zone de notification (KDE, StatusNotifierItem) pour dofus_linux_auto_switcher.

- icône verte (lecture) : service actif ; grise (pause) : arrêté ; rouge (!) : en échec ;
- clic gauche : active / désactive le service ;
- clic droit : menu à cocher (état, Détection Jeu Auto, Raccourcis clavier, Fast, Prefocus, Leader-detect) et Quitter ;
- raccourcis clavier globaux (KGlobalAccel) : fenêtre Dofus suivante / précédente, utilisables aussi hors combat ;
- automatisme : le service s'arrête seul sans fenêtre Dofus pendant 1 min (--auto-exit) et l'icône
  le relance quand une fenêtre Dofus apparaît (sauf désactivation manuelle pendant que le jeu tourne).

Ne dépend que de dbus-fast (déjà requis par dofus_linux_auto_switcher). Le service piloté est l'unité
utilisateur systemd « dofus_linux_auto_switcher.service » créée par install.sh.
"""
# Pas de « from __future__ import annotations » : dbus-fast lit les annotations comme signatures D-Bus.
import asyncio
import json
import os
import shutil
import sys

from dbus_fast import Message, MessageType, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.constants import NameFlag, RequestNameReply
from dbus_fast.service import PropertyAccess, ServiceInterface, dbus_property, method

UNIT = "dofus_linux_auto_switcher.service"
CONF_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "dofus_linux_auto_switcher")
AUTO_FILE = os.path.join(CONF_DIR, "auto.env")
AUTO_LINE = "DLAS_AUTO=--auto-exit 60"       # le service s'arrête après 1 min sans fenêtre Dofus
PROBE_SECONDS = 6.0                           # fréquence de recherche de Dofus quand le service est arrêté
SNI_PATH, MENU_PATH = "/StatusNotifierItem", "/MenuBar"
SNI_IFACE, MENU_IFACE = "org.kde.StatusNotifierItem", "com.canonical.dbusmenu"
WATCHER = "org.kde.StatusNotifierWatcher"
POLL_SECONDS = 2.0

# état -> (teinte claire, teinte de base, teinte sombre, libellé) : œuf « émeraude » / « ébène » / « pourpre »
STATES = {   # teintes relevées sur les icônes du jeu
    # Dofus Émeraude : vert-jaune translucide, halo vert vif
    "on": ((238, 255, 80), (150, 214, 22), (58, 128, 10), "actif", (70, 235, 45)),
    # Dofus Ébène : bronze sombre brillant, liseré bronze
    "off": ((196, 156, 122), (64, 46, 50), (13, 9, 12), "désactivé", (176, 136, 98)),
    # Dofus Pourpre : flammes orange-rouge, cœur jaune
    "failed": ((255, 226, 70), (232, 98, 14), (140, 28, 4), "en échec", (255, 80, 24)),
}


# --------------------------------------------------------------------------
# Icône dessinée à la volée (pas de dépendance à un thème d'icônes) : un œuf de dragon
# (design original, inspiré de la forme des Dofus), ombré, avec reflet brillant.
# --------------------------------------------------------------------------
def _egg_pixel(x: float, y: float, state: str):
    """(r, g, b, couverture 0/1) du point (x, y) en coordonnées normalisées [-1, 1]."""
    light, base, dark, _, edge = STATES[state]
    dy = (y - 0.04) / 0.93                            # haut de l'œuf : -1, bas : +1
    half = 0.66 * (1.0 + 0.17 * dy)                   # plus large en bas qu'en haut
    nx = x / half
    d2 = nx * nx + dy * dy
    if d2 > 1.0:
        return None
    z = (1.0 - d2) ** 0.5
    lam = max(0.0, -0.40 * nx - 0.50 * dy + 0.77 * z)          # lumière en haut à gauche
    spec = max(0.0, -0.30 * nx - 0.42 * dy + 0.85 * z) ** 26    # reflet brillant
    rim = max(0.0, 1.0 - z * 1.7) * 0.6                          # bord légèrement éclairci (reflet de fond)
    out = []
    for c in range(3):
        v = dark[c] + (base[c] - dark[c]) * min(1.0, lam * 1.1)
        v += (light[c] - v) * min(1.0, spec * 1.4 + rim * 0.35 * (lam > 0.2))
        v += (255 - v) * min(1.0, spec * 0.85)
        v += (edge[c] - v) * 0.75 * max(0.0, (d2 - 0.70) / 0.30)       # liseré / halo de la couleur du Dofus
        out.append(max(0, min(255, int(v))))
    return out


def render_icon(size: int, state: str) -> bytes:
    """Pixmap ARGB32 (octets A,R,G,B par pixel, ordre réseau), suréchantillonné 3x3."""
    out = bytearray()
    n = 3
    for py in range(size):
        for px in range(size):
            acc, cov = [0, 0, 0], 0
            for sy in range(n):
                for sx in range(n):
                    x = ((px + (sx + 0.5) / n) / size) * 2.0 - 1.0
                    y = ((py + (sy + 0.5) / n) / size) * 2.0 - 1.0
                    # badge « ! » (en échec) : petit disque blanc en bas à droite
                    if state == "failed":
                        bx, by = x - 0.55, y - 0.55
                        if bx * bx + by * by <= 0.30 ** 2:
                            bar = abs(bx) <= 0.07 and -0.22 <= by <= 0.05
                            dot = abs(bx) <= 0.08 and 0.12 <= by <= 0.24
                            col = STATES['failed'][1] if (bar or dot) else (255, 255, 255)
                            acc = [acc[i] + col[i] for i in range(3)]
                            cov += 1
                            continue
                    pix = _egg_pixel(x, y, state)
                    if pix is not None:
                        acc = [acc[i] + pix[i] for i in range(3)]
                        cov += 1
            if cov == 0:
                out += bytes((0, 0, 0, 0))
            else:
                out += bytes((int(255 * cov / (n * n)), acc[0] // cov, acc[1] // cov, acc[2] // cov))
    return bytes(out)


_PIXMAPS: dict = {}


def icon_pixmaps(state: str) -> list:
    if state not in _PIXMAPS:
        _PIXMAPS[state] = [[s, s, render_icon(s, state)] for s in (16, 22, 32, 48)]
    return _PIXMAPS[state]


# --------------------------------------------------------------------------
# Pilotage du service systemd
# --------------------------------------------------------------------------
async def _run(*args: str) -> tuple:
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await proc.communicate()
    return proc.returncode, out.decode().strip()


async def service_state() -> str:
    _, out = await _run("systemctl", "--user", "is-active", UNIT)
    if out in ("active", "activating", "reloading"):
        return "on"
    return "failed" if out == "failed" else "off"


def load_auto() -> bool:
    try:
        with open(AUTO_FILE, encoding="utf-8") as f:
            return "--auto-exit" in f.read()
    except OSError:
        return True              # activé par défaut


def save_auto(on: bool) -> None:
    os.makedirs(CONF_DIR, exist_ok=True)
    with open(AUTO_FILE, "w", encoding="utf-8") as f:
        f.write((AUTO_LINE if on else "DLAS_AUTO=") + "\n")


SHORTCUTS_FILE = os.path.join(CONF_DIR, "shortcuts.env")
GA_NAME, GA_PATH, GA_IFACE = "org.kde.kglobalaccel", "/kglobalaccel", "org.kde.KGlobalAccel"
GA_COMPONENT = "dofus_linux_auto_switcher"
_CTRL_ALT = 0x04000000 | 0x08000000                      # Qt::CTRL | Qt::ALT
SHORTCUTS = {                                              # action -> (libellé, touches par défaut, commande)
    "next": ("Fenêtre Dofus suivante", _CTRL_ALT | 0x01000014, "next"),      # Ctrl+Alt+Droite
    "prev": ("Fenêtre Dofus précédente", _CTRL_ALT | 0x01000012, "prev"),   # Ctrl+Alt+Gauche
}
GA_SET_PRESENT, GA_IS_DEFAULT = 2, 8
OPTIONS_FILE = os.path.join(CONF_DIR, "options.env")


def load_shortcuts() -> bool:
    try:
        with open(SHORTCUTS_FILE, encoding="utf-8") as f:
            return "DLAS_SHORTCUTS=0" not in f.read()
    except OSError:
        return True              # activés par défaut


def save_shortcuts(on: bool) -> None:
    os.makedirs(CONF_DIR, exist_ok=True)
    with open(SHORTCUTS_FILE, "w", encoding="utf-8") as f:
        f.write(f"DLAS_SHORTCUTS={1 if on else 0}\n")
MENU_FLAGS = ("--fast", "--no-prefocus", "--no-leader")     # gérées par le menu ; le reste est conservé


def load_options() -> tuple:
    """(fast, prefocus, leader, autres) d'après options.env ; défaut : --fast seul."""
    tokens = ["--fast"]
    try:
        with open(OPTIONS_FILE, encoding="utf-8") as f:
            for line in f:
                if line.startswith("DLAS_OPTIONS="):
                    tokens = line.split("=", 1)[1].split()
    except OSError:
        pass
    return ("--fast" in tokens, "--no-prefocus" not in tokens, "--no-leader" not in tokens,
            [t for t in tokens if t not in MENU_FLAGS])


def save_options(fast: bool, prefocus: bool, leader: bool, other: list) -> None:
    tokens = (["--fast"] if fast else []) + (["--no-prefocus"] if not prefocus else []) \
        + (["--no-leader"] if not leader else []) + list(other)
    os.makedirs(CONF_DIR, exist_ok=True)
    with open(OPTIONS_FILE, "w", encoding="utf-8") as f:
        f.write("DLAS_OPTIONS=" + " ".join(tokens) + "\n")


async def dofus_present():
    """True / False selon qu'une fenêtre Dofus est ouverte ; None si on ne sait pas.
    Utilise « dofus_linux_auto_switcher list --json » : même filtre que le service (classe Dofus.x64)."""
    exe = shutil.which("dofus_linux_auto_switcher") or os.path.expanduser("~/.local/bin/dofus_linux_auto_switcher")
    try:
        code, out = await asyncio.wait_for(_run(exe, "list", "--json"), 10)
        return len(json.loads(out)) > 0 if code == 0 else None
    except (asyncio.TimeoutError, ValueError, OSError):
        return None


async def set_service(on: bool) -> None:
    await _run("systemctl", "--user", "start" if on else "stop", UNIT)


# --------------------------------------------------------------------------
# Menu (com.canonical.dbusmenu)
# --------------------------------------------------------------------------
ID_TOGGLE, ID_AUTO, ID_FAST, ID_PREFOCUS, ID_LEADER, ID_QUIT, ID_KEYS = 3, 5, 10, 11, 12, 8, 13


def menu_items(app) -> list:
    """[(id, propriétés)] dans l'ordre d'affichage (app : état courant du Tray)."""
    sep = {"type": Variant("s", "separator")}

    def check(label: str, checked: bool) -> dict:
        return {"label": Variant("s", label), "enabled": Variant("b", True),
                "visible": Variant("b", True), "toggle-type": Variant("s", "checkmark"),
                "toggle-state": Variant("i", 1 if checked else 0)}

    label = {"on": "Activé", "off": "Désactivé", "failed": "En échec (clic sur l'icône pour relancer)"}[app.state]
    return [
        (ID_TOGGLE, {"label": Variant("s", label), "enabled": Variant("b", False),
                     "visible": Variant("b", True)}),   # information seule (le clic sur l'icône bascule)
        (2, sep),
        (ID_AUTO, check("Détection Jeu Auto", app.auto)),
        (ID_KEYS, check("Raccourcis clavier" + ("" if app.keys_ok else " (indisponible)"), app.keys)),
        (7, sep),
        (ID_FAST, check("Fast", app.fast)),
        (ID_PREFOCUS, check("Prefocus", app.prefocus)),
        (ID_LEADER, check("Leader-detect", app.leader)),
        (9, sep),
        (ID_QUIT, {"label": Variant("s", "Quitter"), "enabled": Variant("b", True),
                   "visible": Variant("b", True)}),
    ]


class DbusMenu(ServiceInterface):
    def __init__(self, app):
        super().__init__(MENU_IFACE)
        self.app = app

    @dbus_property(access=PropertyAccess.READ)
    def Version(self) -> "u":
        return 3

    @dbus_property(access=PropertyAccess.READ)
    def TextDirection(self) -> "s":
        return "ltr"

    @dbus_property(access=PropertyAccess.READ)
    def Status(self) -> "s":
        return "normal"

    @dbus_property(access=PropertyAccess.READ)
    def IconThemePath(self) -> "as":
        return []

    @method()
    def GetLayout(self, parent_id: "i", recursion_depth: "i", property_names: "as") -> "u(ia{sv}av)":
        items = menu_items(self.app)
        children = [Variant("(ia{sv}av)", [i, p, []]) for i, p in items]
        root = [0, {"children-display": Variant("s", "submenu")}, children]
        if parent_id != 0:
            match = [(i, p) for i, p in items if i == parent_id]
            root = [parent_id, match[0][1] if match else {}, []]
        return [self.app.revision, root]

    @method()
    def GetGroupProperties(self, ids: "ai", property_names: "as") -> "a(ia{sv})":
        items = dict(menu_items(self.app))
        wanted = ids or list(items)
        return [[i, items.get(i, {})] for i in wanted if i in items or i == 0]

    @method()
    def GetProperty(self, id: "i", name: "s") -> "v":
        props = dict(menu_items(self.app)).get(id, {})
        return props.get(name, Variant("s", ""))

    @method()
    def Event(self, id: "i", event_id: "s", data: "v", timestamp: "u"):
        if event_id == "clicked":
            asyncio.get_running_loop().create_task(self.app.on_menu(id))

    @method()
    def EventGroup(self, events: "a(isvu)") -> "ai":
        for i, event_id, _data, _ts in events:
            if event_id == "clicked":
                asyncio.get_running_loop().create_task(self.app.on_menu(i))
        return []

    @method()
    def AboutToShow(self, id: "i") -> "b":
        return False

    @method()
    def AboutToShowGroup(self, ids: "ai") -> "aiai":
        return [[], []]


# --------------------------------------------------------------------------
# Élément de la zone de notification (org.kde.StatusNotifierItem)
# --------------------------------------------------------------------------
class StatusNotifierItem(ServiceInterface):
    def __init__(self, app):
        super().__init__(SNI_IFACE)
        self.app = app

    @dbus_property(access=PropertyAccess.READ)
    def Category(self) -> "s":
        return "ApplicationStatus"

    @dbus_property(access=PropertyAccess.READ)
    def Id(self) -> "s":
        return "dofus_linux_auto_switcher"

    @dbus_property(access=PropertyAccess.READ)
    def Title(self) -> "s":
        return "DLAS (Dofus Linux Auto Switcher)"

    @dbus_property(access=PropertyAccess.READ)
    def Status(self) -> "s":
        return "Active"

    @dbus_property(access=PropertyAccess.READ)
    def WindowId(self) -> "u":
        return 0

    @dbus_property(access=PropertyAccess.READ)
    def IconName(self) -> "s":
        return ""

    @dbus_property(access=PropertyAccess.READ)
    def IconPixmap(self) -> "a(iiay)":
        return icon_pixmaps(self.app.state)

    @dbus_property(access=PropertyAccess.READ)
    def OverlayIconName(self) -> "s":
        return ""

    @dbus_property(access=PropertyAccess.READ)
    def OverlayIconPixmap(self) -> "a(iiay)":
        return []

    @dbus_property(access=PropertyAccess.READ)
    def AttentionIconName(self) -> "s":
        return ""

    @dbus_property(access=PropertyAccess.READ)
    def AttentionIconPixmap(self) -> "a(iiay)":
        return []

    @dbus_property(access=PropertyAccess.READ)
    def AttentionMovieName(self) -> "s":
        return ""

    @dbus_property(access=PropertyAccess.READ)
    def ToolTip(self) -> "(sa(iiay)ss)":
        return ["", [], "DLAS", f"Dofus Linux Auto Switcher : {STATES[self.app.state][3]}\nClic : activer / désactiver"]

    @dbus_property(access=PropertyAccess.READ)
    def ItemIsMenu(self) -> "b":
        return False

    @dbus_property(access=PropertyAccess.READ)
    def Menu(self) -> "o":
        return MENU_PATH

    @method()
    def Activate(self, x: "i", y: "i"):
        asyncio.get_running_loop().create_task(self.app.toggle())

    @method()
    def SecondaryActivate(self, x: "i", y: "i"):
        asyncio.get_running_loop().create_task(self.app.toggle())

    @method()
    def ContextMenu(self, x: "i", y: "i"):
        pass            # KDE affiche le menu dbusmenu (propriété Menu)

    @method()
    def Scroll(self, delta: "i", orientation: "s"):
        pass


# --------------------------------------------------------------------------
# Application
# --------------------------------------------------------------------------
class Tray:
    def __init__(self):
        self.state = "off"
        self.revision = 1
        self.bus = None
        self.quit = asyncio.Event()
        self.auto = load_auto()
        self.fast, self.prefocus, self.leader, self.other_opts = load_options()
        self.keys = load_shortcuts()   # raccourcis clavier globaux activés
        self.keys_ok = True            # False si KGlobalAccel a refusé l'enregistrement
        self._key_busy = False
        self.manual_off = False     # désactivé à la main alors que Dofus est ouvert : ne pas relancer
        self.was_present = False
        self.last_probe = -1e9
        self._owner = None          # propriétaire courant du « watcher » (pour se réenregistrer)
        self.item_name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"

    def _signal(self, path: str, iface: str, member: str, signature: str = "", body=None) -> None:
        pending = self.bus.send(Message.new_signal(path, iface, member, signature, body or []))
        if asyncio.iscoroutine(pending):
            asyncio.ensure_future(pending)

    async def toggle(self) -> None:
        await self.switch(self.state != "on")

    async def switch(self, on: bool) -> None:
        """Activation / désactivation demandée par l'utilisateur."""
        self.manual_off = not on
        await set_service(on)
        await self.refresh()

    async def set_auto(self) -> None:
        self.auto = not self.auto
        save_auto(self.auto)
        self.revision += 1
        self._signal(MENU_PATH, MENU_IFACE, "LayoutUpdated", "ui", [self.revision, 0])
        if self.state == "on":                    # le service relit son option au redémarrage
            await _run("systemctl", "--user", "restart", UNIT)

    async def set_option(self, which: str) -> None:
        """Coche / décoche Fast, Prefocus ou Leader-detect : écrit options.env et relance le service."""
        setattr(self, which, not getattr(self, which))
        save_options(self.fast, self.prefocus, self.leader, self.other_opts)
        self.revision += 1
        self._signal(MENU_PATH, MENU_IFACE, "LayoutUpdated", "ui", [self.revision, 0])
        if self.state == "on":                    # le service relit ses options au redémarrage
            await _run("systemctl", "--user", "restart", UNIT)

    # -- raccourcis clavier globaux (KGlobalAccel) --------------------------------
    @staticmethod
    def _action_id(name: str) -> list:
        return [GA_COMPONENT, name, "Dofus Linux Auto Switcher", SHORTCUTS[name][0]]

    async def _ga(self, member: str, signature: str, body: list):
        reply = await self.bus.call(Message(destination=GA_NAME, path=GA_PATH, interface=GA_IFACE,
                                            member=member, signature=signature, body=body))
        if reply.message_type == MessageType.ERROR:
            raise RuntimeError(f"{member} : {reply.error_name} {reply.body}")
        return reply.body

    async def shortcuts_enable(self) -> None:
        """Déclare « suivante » / « précédente » à KDE. Les touches choisies par l'utilisateur dans
        Paramètres système → Raccourcis (composant « Dofus Linux Auto Switcher ») sont conservées."""
        try:
            for name, (_, keys, _) in SHORTCUTS.items():
                aid = self._action_id(name)
                await self._ga("doRegister", "as", [aid])
                await self._ga("setShortcut", "asaiu", [aid, [keys], GA_IS_DEFAULT])      # touches par défaut
                await self._ga("setShortcut", "asaiu", [aid, [keys], GA_SET_PRESENT])     # activation (reprend les touches enregistrées)
            self.keys_ok = True
        except Exception as exc:
            self.keys_ok = False
            print(f"DLAS_Tray : raccourcis clavier indisponibles ({exc})", file=sys.stderr)

    async def shortcuts_disable(self) -> None:
        for name in SHORTCUTS:
            try:
                await self._ga("setInactive", "as", [self._action_id(name)])
            except Exception:
                pass

    async def set_keys(self) -> None:
        self.keys = not self.keys
        save_shortcuts(self.keys)
        if self.keys:
            await self.shortcuts_enable()
        else:
            await self.shortcuts_disable()
        self.revision += 1
        self._signal(MENU_PATH, MENU_IFACE, "LayoutUpdated", "ui", [self.revision, 0])

    def on_message(self, msg):
        """Signal « globalShortcutPressed » de KGlobalAccel -> lance « next » / « prev »."""
        if (msg.message_type == MessageType.SIGNAL and msg.member == "globalShortcutPressed"
                and msg.interface == "org.kde.kglobalaccel.Component"
                and msg.body and msg.body[0] == GA_COMPONENT and msg.body[1] in SHORTCUTS):
            asyncio.ensure_future(self.run_shortcut(msg.body[1]))
        return None

    async def run_shortcut(self, name: str) -> None:
        if self._key_busy or not self.keys:           # un appui à la fois (évite l'empilement)
            return
        self._key_busy = True
        try:
            exe = shutil.which("dofus_linux_auto_switcher") or os.path.expanduser("~/.local/bin/dofus_linux_auto_switcher")
            await asyncio.wait_for(_run(exe, SHORTCUTS[name][2]), 10)
        except (asyncio.TimeoutError, OSError):
            pass
        finally:
            self._key_busy = False

    async def on_menu(self, item_id: int) -> None:
        if item_id == ID_KEYS:
            await self.set_keys()
        elif item_id == ID_TOGGLE:
            await self.toggle()
        elif item_id == ID_AUTO:
            await self.set_auto()
        elif item_id == ID_FAST:
            await self.set_option("fast")
        elif item_id == ID_PREFOCUS:
            await self.set_option("prefocus")
        elif item_id == ID_LEADER:
            await self.set_option("leader")
        elif item_id == ID_QUIT:
            self.quit.set()

    async def refresh(self) -> None:
        new = await service_state()
        if new == self.state:
            return
        self.state = new
        self.revision += 1
        self._signal(SNI_PATH, SNI_IFACE, "NewIcon")
        self._signal(SNI_PATH, SNI_IFACE, "NewToolTip")
        self._signal(MENU_PATH, MENU_IFACE, "LayoutUpdated", "ui", [self.revision, 0])

    async def auto_start(self) -> None:
        """Service arrêté : le relance quand Dofus apparaît (sauf désactivation manuelle)."""
        if not self.auto or self.state != "off":
            return
        now = asyncio.get_running_loop().time()
        if now - self.last_probe < PROBE_SECONDS:
            return
        self.last_probe = now
        present = await dofus_present()
        if present is None:
            return
        if not present:
            self.manual_off = False
        elif not self.was_present and not self.manual_off:
            await set_service(True)
            await self.refresh()
        self.was_present = present

    async def _watcher_owner(self):
        reply = await self.bus.call(Message(
            destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
            interface="org.freedesktop.DBus", member="GetNameOwner",
            signature="s", body=[WATCHER]))
        return reply.body[0] if reply.message_type == MessageType.METHOD_RETURN else None

    async def register(self) -> None:
        """(Re)déclare l'icône auprès du plasmashell, au démarrage et s'il redémarre."""
        owner = await self._watcher_owner()
        if owner is None or owner == self._owner:
            return
        reply = await self.bus.call(Message(
            destination=WATCHER, path="/StatusNotifierWatcher", interface=WATCHER,
            member="RegisterStatusNotifierItem", signature="s", body=[self.item_name]))
        if reply.message_type == MessageType.METHOD_RETURN:
            self._owner = owner

    async def run(self) -> int:
        self.bus = await MessageBus().connect()
        reply = await self.bus.request_name("org.dofusswitcher.Tray", NameFlag.DO_NOT_QUEUE)
        if reply != RequestNameReply.PRIMARY_OWNER:
            print("DLAS_Tray est déjà lancé.")
            return 0
        await self.bus.request_name(self.item_name)
        self.state = await service_state()
        self.bus.export(SNI_PATH, StatusNotifierItem(self))
        self.bus.export(MENU_PATH, DbusMenu(self))
        self.bus.add_message_handler(self.on_message)
        try:
            await self.bus.call(Message(
                destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
                interface="org.freedesktop.DBus", member="AddMatch", signature="s",
                body=["type='signal',interface='org.kde.kglobalaccel.Component',member='globalShortcutPressed'"]))
        except Exception as exc:
            print(f"DLAS_Tray : abonnement aux raccourcis impossible ({exc})", file=sys.stderr)
        if self.keys:
            await self.shortcuts_enable()
        while not self.quit.is_set():
            try:
                await self.register()
                await self.refresh()
                await self.auto_start()
            except Exception as exc:                      # le bureau peut être en train de démarrer
                print(f"DLAS_Tray : {exc}", file=sys.stderr)
            try:
                await asyncio.wait_for(self.quit.wait(), POLL_SECONDS)
            except asyncio.TimeoutError:
                pass
        await self.shortcuts_disable()                   # libère les touches à la fermeture de l'icône
        return 0


def main() -> int:
    try:
        return asyncio.run(Tray().run())
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
