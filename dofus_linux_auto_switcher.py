#!/usr/bin/env python3
"""dofus_linux_auto_switcher, version 0.10.3.

Bascule automatiquement sur la bonne fenêtre Dofus :
  - quand le bouton « FIN DE TOUR » d'une fenêtre devient actif (c'est son tour) ;
  - dès la fin de votre tour, sur la fenêtre de votre PROCHAIN personnage (lecture de la
    timeline d'initiative), pour préparer son tour pendant que les monstres jouent ;
  - à la fin du combat, sur la fenêtre du chef de groupe (portrait à couronne de la colonne
    de droite).

Les cartes de la timeline sont associées aux fenêtres par apprentissage automatique :
chaque fois qu'une fenêtre joue, l'outil mémorise le portrait de la carte active. La
préparation devient donc effective dès que chacune de vos fenêtres a joué un tour.

Backend actuel : KWin (KDE Plasma, Wayland et X11), via D-Bus.

Commandes :
    watch                 surveille les fenêtres et bascule au bon moment (Ctrl+C pour arrêter)
    list [--all]          liste les fenêtres (numérotées par PID croissant)
    focus N | next | prev bascule à la main
    capture [N] [-o DIR]  enregistre des captures PNG des fenêtres
    analyze IMG...        analyse des captures déjà enregistrées (bouton + timeline, sans KWin)

Exemples :
    dofus_linux_auto_switcher watch --dry-run --debug   # voit ce qui est détecté, sans changer de fenêtre
    dofus_linux_auto_switcher watch                     # mode réel
    dofus_linux_auto_switcher watch --fast              # bascules plus rapides (voir --help)
    dofus_linux_auto_switcher watch --no-prefocus       # sans préparation du tour suivant (itération 3)
    dofus_linux_auto_switcher analyze dofus-captures/*.png
"""

from __future__ import annotations

__version__ = "0.10.3"

import argparse
import asyncio
import base64
import json
import os
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from dbus_fast import Message, MessageType, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.service import ServiceInterface, method

COLLECTOR_NAME = "org.dofusswitcher.Collector"
COLLECTOR_PATH = "/Collector"
SCREENSHOT_PATH = "/org/kde/KWin/ScreenShot2"
SCREENSHOT_IFACE = "org.kde.KWin.ScreenShot2"
DEFAULT_MATCH = "^dofus"         # regex (insensible à la casse) sur la CLASSE de la fenêtre (Dofus.x64)
DEFAULT_EXCLUDE = "launcher"     # exclut le Ankama Launcher

# Détection du bouton « FIN DE TOUR » (valeurs mesurées sur des captures 1920x1020).
WHITE_THR = 170     # un pixel est "blanc" (texte) si min(B,G,R) dépasse ce seuil
MATCH_THR = 0.60    # score minimal de reconnaissance du libellé
SAT_THR = 50        # saturation médiane du bouton : orange (actif) ~120, gris (inactif) ~5

# Masque binaire du libellé « FIN DE TOUR » (PNG encodé en base64, 15x118 px).
TEMPLATE_B64 = "iVBORw0KGgoAAAANSUhEUgAAAHYAAAAPCAAAAAAU4WTEAAABCElEQVQ4EcXBgXHcMAAEMWz/RV+oFx3PfAMG8ifyJ2KujBjC5JpXHvPKa64wH2HkmJhXjphXjDDC5Jorx7zymivmipFjYq4QI9eEISbXhCFMvowcQ4wYOSZMGBEj14Q5MrkmxwiTLyPHyDEyckyYMCLmFSbMo8k1eUyYj/waOUaOkZFjwoQRMa8wYRpNrsljxHzk18gxcoyMHBPmihi5JkzmyDV5TJh8GTlGjpGRY8K8QoxcEyZz5JocI0y+jBwjx8gII0xGjhi5JkwMuUYMYfJl5DEyhBEjTIwQI9eECSPXXGGu/DfymCvMK8fEEDFyTRhhcs1HHvMjP0Zec+RjHnlMGJI/kT/xD9+HjRA+SaSzAAAAAElFTkSuQmCC"


class SwitcherError(Exception):
    pass


# --------------------------------------------------------------------------
# Script exécuté DANS KWin (JavaScript). __CFG__ est remplacé par du JSON.
# Compatible Plasma 6 (windowList/activeWindow) et Plasma 5 (clientList/activeClient).
# --------------------------------------------------------------------------
KWIN_JS = r"""
(function () {
  var CFG = __CFG__;

  function report(obj) {
    callDBus("org.dofusswitcher.Collector", "/Collector",
             "org.dofusswitcher.Collector", "Report", JSON.stringify(obj));
  }

  try {
    var isP6 = (typeof workspace.windowList === "function");
    var all = isP6 ? workspace.windowList() : workspace.clientList();
    var active = isP6 ? workspace.activeWindow : workspace.activeClient;
    var activeId = active ? String(active.internalId) : null;

    var inc = new RegExp(CFG.match, "i");
    var exc = CFG.exclude ? new RegExp(CFG.exclude, "i") : null;

    var wins = [];
    for (var i = 0; i < all.length; i++) {
      var w = all[i];
      if (w.normalWindow === false) continue;
      var cls = String(w.resourceClass || "");
      var cap = String(w.caption || "");
      var hay = CFG.title ? (cls + " " + cap) : cls;
      if (!CFG.all) {
        if (!inc.test(hay)) continue;
        if (exc && exc.test(hay)) continue;
      }
      wins.push({ w: w, id: String(w.internalId), cls: cls, cap: cap,
                  pid: Number(w.pid) || 0 });
    }

    // Tri : titre, puis PID (ordre de lancement), puis id : ordre stable.
    wins.sort(function (a, b) {
      var x = a.cap.toLowerCase(), y = b.cap.toLowerCase();
      if (x !== y) return x < y ? -1 : 1;
      if (a.pid !== b.pid) return a.pid - b.pid;
      return a.id < b.id ? -1 : (a.id > b.id ? 1 : 0);
    });

    function activate(w) {
      if (w.minimized) w.minimized = false;
      if (isP6) workspace.activeWindow = w; else workspace.activeClient = w;
    }

    var target = null, error = null, n = wins.length;

    if (CFG.action === "focus_id") {
      for (var q = 0; q < n; q++) {
        if (wins[q].id === CFG.target) { target = wins[q]; break; }
      }
      if (!target) error = "Fenêtre introuvable (fermée ?)";
    } else if (CFG.action === "focus") {
      if (/^\d+$/.test(CFG.target)) {
        var k = parseInt(CFG.target, 10) - 1;
        if (k >= 0 && k < n) target = wins[k];
      } else {
        var t = String(CFG.target).toLowerCase();
        for (var j = 0; j < n; j++) {
          if (wins[j].cap.toLowerCase().indexOf(t) !== -1) { target = wins[j]; break; }
        }
      }
      if (!target) error = "Aucune fenêtre ne correspond à '" + CFG.target + "'";
    } else if (CFG.action === "next" || CFG.action === "prev") {
      if (n === 0) {
        error = "Aucune fenêtre Dofus trouvée";
      } else {
        var cur = -1;
        for (var m = 0; m < n; m++) { if (wins[m].id === activeId) { cur = m; break; } }
        var step = (CFG.action === "next") ? 1 : -1;
        var idx = (cur === -1) ? 0 : (cur + step + n) % n;
        target = wins[idx];
      }
    }

    if (target) activate(target.w);

    var list = [];
    for (var p = 0; p < n; p++) {
      list.push({ id: wins[p].id, cls: wins[p].cls, caption: wins[p].cap,
                  pid: wins[p].pid, active: wins[p].id === activeId });
    }
    report({ ok: !error, error: error, windows: list,
             activated: target ? { id: target.id, caption: target.cap } : null });
  } catch (e) {
    report({ ok: false, error: "Erreur script KWin : " + e, windows: [], activated: null });
  }
})();
"""


# --------------------------------------------------------------------------
# Dépendances d'analyse d'image (importées à la demande : list/focus/next/prev
# fonctionnent même si OpenCV n'est pas installé)
# --------------------------------------------------------------------------
def _deps():
    try:
        import cv2
        import numpy as np
    except ImportError as exc:
        raise SwitcherError(
            "numpy / OpenCV introuvables. Relancez ./install.sh "
            f"(détail : {exc})")
    return cv2, np


_TEMPLATE = None


def _template():
    global _TEMPLATE
    if _TEMPLATE is None:
        cv2, np = _deps()
        buf = np.frombuffer(base64.b64decode(TEMPLATE_B64), dtype=np.uint8)
        _TEMPLATE = cv2.imdecode(buf, cv2.IMREAD_GRAYSCALE)
        if _TEMPLATE is None:
            raise SwitcherError("Gabarit interne illisible.")
    return _TEMPLATE


# --------------------------------------------------------------------------
# Images : capture KWin -> tableau BGR
# --------------------------------------------------------------------------
_BGRA_FORMATS = {4, 5, 6}        # QImage RGB32, ARGB32, ARGB32_Premultiplied (little-endian : B,G,R,A)
_RGBA_FORMATS = {16, 17, 18}     # RGBX8888, RGBA8888, RGBA8888_Premultiplied


@dataclass
class RawFrame:
    width: int
    height: int
    stride: int
    fmt: int
    data: bytes


def frame_to_bgr(frame: RawFrame):
    """Vue BGR (sans copie quand c'est possible) du tampon brut renvoyé par KWin."""
    _, np = _deps()
    if frame.stride % 4:
        raise SwitcherError(f"Stride inattendu : {frame.stride}")
    if len(frame.data) < frame.stride * frame.height:
        raise SwitcherError(
            f"Données image incomplètes ({len(frame.data)} octets, "
            f"{frame.stride * frame.height} attendus)")
    arr = np.frombuffer(frame.data, dtype=np.uint8, count=frame.stride * frame.height)
    arr = arr.reshape(frame.height, frame.stride // 4, 4)[:, :frame.width, :]
    if frame.fmt in _BGRA_FORMATS:
        return arr[:, :, :3]
    if frame.fmt in _RGBA_FORMATS:
        return arr[:, :, 2::-1]
    raise SwitcherError(f"Format d'image KWin non géré : {frame.fmt}")


# --------------------------------------------------------------------------
# Détection du bouton « FIN DE TOUR »
# --------------------------------------------------------------------------
@dataclass
class Detection:
    state: str                 # "my_turn" (bouton actif) | "waiting" (grisé) | "none" (absent)
    score: float               # qualité de reconnaissance du libellé (0 à 1)
    sat: float                 # saturation médiane du bouton
    pos: tuple | None          # position (x, y) du libellé dans la fenêtre


def _match(region, tmpl):
    cv2, np = _deps()
    th, tw = tmpl.shape
    if region.shape[0] < th or region.shape[1] < tw:
        return 0.0, (0, 0)
    mask = (region.min(axis=2) > WHITE_THR).astype(np.uint8) * 255
    res = np.nan_to_num(cv2.matchTemplate(mask, tmpl, cv2.TM_CCOEFF_NORMED))
    _, best, _, loc = cv2.minMaxLoc(res)
    return float(best), loc


def analyze(bgr, tmpl, hint=None, full=False) -> Detection:
    """Cherche le libellé « FIN DE TOUR » puis lit l'état (actif/grisé) du bouton.

    hint : dernière position connue (recherche locale rapide) ; sinon, ou si le score
    est insuffisant, recherche dans le quart bas-droit de la fenêtre ; puis, si full=True
    et que rien n'a été trouvé, dans l'image COMPLÈTE (le bouton a pu changer de place).
    """
    cv2, np = _deps()
    h, w = bgr.shape[:2]
    th, tw = tmpl.shape
    score, pos = 0.0, None

    if hint is not None:
        m = 10
        x0, y0 = max(hint[0] - m, 0), max(hint[1] - m, 0)
        x1, y1 = min(hint[0] + tw + m, w), min(hint[1] + th + m, h)
        s, (mx, my) = _match(bgr[y0:y1, x0:x1], tmpl)
        score, pos = s, (x0 + mx, y0 + my)

    if pos is None or score < MATCH_THR:
        rx, ry = int(w * 0.30), int(h * 0.70)
        s, (mx, my) = _match(bgr[ry:, rx:], tmpl)
        if s > score:
            score, pos = s, (rx + mx, ry + my)

    if full and (pos is None or score < MATCH_THR):
        s, (mx, my) = _match(bgr, tmpl)
        if s > score:
            score, pos = s, (mx, my)

    if pos is None or score < MATCH_THR:
        return Detection("none", score, 0.0, None)

    bx0, by0 = max(pos[0] - 28, 0), max(pos[1] - 18, 0)
    bx1, by1 = min(pos[0] + tw + 28, w), min(pos[1] + th + 16, h)
    roi = np.ascontiguousarray(bgr[by0:by1, bx0:bx1])
    sat = float(np.median(cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)[:, :, 1]))
    return Detection("my_turn" if sat >= SAT_THR else "waiting", score, sat, pos)


# --------------------------------------------------------------------------
# Timeline d'initiative : colonne de cartes à droite de l'écran de combat
# (couleurs et géométrie mesurées sur des captures 1920x1020 ; coordonnées relatives
#  au bord droit de la fenêtre et mises à l'échelle selon la largeur)
# --------------------------------------------------------------------------
_BLUE = (131, 102, 62)       # BGR : fond d'une carte alliée
_BROWN = (84, 80, 117)       # BGR : fond d'une carte ennemie
_BEIGE = (130, 178, 214)     # BGR : halo de la carte dont c'est le tour
_COLOR_TOL = 10
CARD_MATCH = 0.55            # similarité minimale pour reconnaître un personnage
CARD_MARGIN = 0.12           # écart minimal avec le deuxième meilleur candidat
CARD_MIN_PIXELS = 120        # pixels colorés minimum pour qu'une signature soit fiable
SAMPLES_MAX = 6              # signatures mémorisées par fenêtre (personnage + invocations)
TL_RIGHT = 99.0              # dernière colonne de fond d'une carte, en pixels depuis le bord droit (1920 px)


@dataclass
class Card:
    y0: int
    y1: int
    team: str                # "ally" (fond bleu) | "enemy" (fond brun)
    active: bool             # carte entourée du halo : c'est son tour
    sig: object | None       # signature de couleur du portrait (None si peu fiable)


def _near(arr, color, tol=_COLOR_TOL):
    _, np = _deps()
    return np.abs(arr.astype(np.int16) - np.array(color, dtype=np.int16)).max(axis=2) <= tol


def _card_signature(bgr, x0, x1, y0, y1):
    """Histogramme de teintes du portrait (invariant aux petits décalages de cadrage)."""
    cv2, np = _deps()
    roi = bgr[y0 + 2:y1 - 2, x0 + 2:x1 - 2]
    if roi.size == 0:
        return None
    roi = np.ascontiguousarray(roi)
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    background = _near(roi, _BLUE) | _near(roi, _BROWN)
    keep = ((hsv[:, :, 1] > 60) & (hsv[:, :, 2] > 50) & ~background).astype(np.uint8) * 255
    if int(keep.sum() // 255) < CARD_MIN_PIXELS:
        return None
    hist = cv2.calcHist([hsv], [0], keep, [36], [0, 180]).flatten().astype(np.float32)
    return hist / hist.sum()


def locate_timeline(bgr):
    """Cherche la colonne de cartes dans TOUTE l'image (moitié droite, plus de 2/3 de la
    hauteur). Renvoie la zone (dx, y_haut) à passer à read_timeline : décalage horizontal par
    rapport à la position nominale et ligne de départ des cartes ; None si introuvable."""
    _, np = _deps()
    h, w = bgr.shape[:2]
    s = w / 1920.0
    x_lo, y_lo, y_hi = w // 3, int(h * 0.05), int(h * 0.98)
    sub = bgr[y_lo:y_hi, x_lo:]
    mask = _near(sub, _BLUE) | _near(sub, _BROWN)
    cols = mask.sum(axis=0)
    peak = int(cols.max()) if cols.size else 0
    if peak < 30 * s:
        return None
    idx = np.where(cols >= 0.3 * peak)[0]
    a, b = int(idx[0]), int(idx[-1])
    if not 25 * s <= b - a + 1 <= 52 * s:
        return None
    # bord droit : stable (la carte active, elle, est décalée vers la gauche)
    dx = int(round(x_lo + b - (w - TL_RIGHT * s)))
    rows = np.where(mask[:, a:b + 1].sum(axis=1) >= 3)[0]
    ytop = max(0, y_lo + int(rows[0]) - 12)
    return dx, ytop


def read_timeline(bgr, zone=None) -> list:
    """Lit les cartes de la timeline, de haut en bas (ordre de jeu).

    zone : (dx, y_haut) renvoyé par locate_timeline si la colonne n'est pas à sa place nominale."""
    _, np = _deps()
    h, w = bgr.shape[:2]
    s = w / 1920.0
    dx, ytop = zone if zone else (0, None)
    # 1. Les cartes sont séparées par des interstices gris foncé uniforme.
    gx0, gx1 = max(int(w - 148 * s) + dx, 0), min(int(w - 98 * s) + dx, w)
    ya, yb = (int(h * 0.19) if ytop is None else ytop), int(h * 0.97)
    if gx1 - gx0 < 10 or yb - ya < 30:
        return []
    band = bgr[ya:yb, gx0:gx1].astype(np.int16)
    mx, mn = band.max(axis=2), band.min(axis=2)
    grey = ((mx - mn) <= 22) & (mx >= 26) & (mx <= 72)
    gap = grey.mean(axis=1) >= 0.90
    runs, start = [], None
    for y, is_gap in enumerate(gap):
        if not is_gap and start is None:
            start = y
        elif is_gap and start is not None:
            runs.append((start, y))
            start = None
    if start is not None:
        runs.append((start, len(gap)))

    # Un tronçon trop haut = plusieurs cartes collées (le halo de la carte active comble
    # l'interstice voisin) : on le redécoupe avec un seuil d'interstice plus tolérant.
    fine = []
    for a, b in runs:
        if b - a <= 72 * s:
            fine.append((a, b))
            continue
        sub, st = [], None
        for y in range(a, b):
            g2 = grey[y].mean() >= 0.60
            if not g2 and st is None:
                st = y
            elif g2 and st is not None:
                sub.append((st, y))
                st = None
        if st is not None:
            sub.append((st, b))
        fine.extend(sub)
    # Panneau translucide : sur un fond clair, l'interstice n'est plus gris et plusieurs cartes
    # restent collées dans un même tronçon. On le redécoupe alors depuis le haut au pas régulier
    # des cartes (47 px + ~5 px) ; une carte active (halo) est plus haute : sa fin est lue sur
    # le liseré beige. On s'arrête à la première « carte » sans fond de couleur d'équipe.
    split = []
    px0, px1 = max(int(w - 150 * s) + dx, 0), max(int(w - 100 * s) + dx, 1)
    for a, b in runs:
        if b - a <= 72 * s or b - a > 800 * s:
            split.append((a, b))
            continue
        # ajustement du départ : 1re ligne qui contient du fond de carte (ou le liseré beige)
        head = bgr[ya + a:ya + a + int(24 * s), px0:px1]
        bgrow = np.where((_near(head, _BLUE) | _near(head, _BROWN)).sum(axis=1) >= 3)[0]
        rimrow = np.where(_near(head, _BEIGE).sum(axis=1) >= 1)[0]
        first = int(bgrow[0]) if bgrow.size else 0
        if rimrow.size and rimrow[0] <= first:
            first = max(int(rimrow[0]) - 2, 0)
        c = float(a + first)
        while c + 30 * s <= b:
            y = ya + int(c)
            top = _near(bgr[y:y + int(16 * s), px0:px1], _BEIGE).sum()
            if top >= 12:                                   # carte active
                win = _near(bgr[y:min(y + int(80 * s), ya + b), px0:px1], _BEIGE).sum(axis=1)
                rows = np.where(win >= 1)[0]
                end = y + int(rows[-1]) + 5
                chunk = (int(c), end - ya)
                c = chunk[1] + 5 * s
            else:
                chunk = (int(c), int(c + 47 * s))
                c += 51.85 * s
            seg = bgr[ya + chunk[0]:ya + chunk[1], max(int(w - 165 * s) + dx, 0):max(int(w - 92 * s) + dx, 1)]
            if int(_near(seg, _BLUE).sum()) + int(_near(seg, _BROWN).sum()) < 100:
                break
            split.append(chunk)
    runs = sorted(split)

    # 2. Chaque tronçon de hauteur plausible est une carte : équipe, halo, signature.
    cards = []
    for a, b in runs:
        if not 30 * s <= b - a <= 72 * s:
            continue
        seg = bgr[ya + a:ya + b, max(int(w - 165 * s) + dx, 0):max(int(w - 92 * s) + dx, 1)]
        n_blue = int(_near(seg, _BLUE).sum())
        n_brown = int(_near(seg, _BROWN).sum())
        halo = _near(seg, _BEIGE)
        if n_blue + n_brown < 100:
            continue
        active = int(halo.sum()) > 150
        if active:   # carte active : décalée de 9 px à gauche, cadre de ~7 px
            rows = np.where(halo.sum(axis=1) >= 1)[0]     # liseré latéral du halo
            sy0 = ya + a + int(rows[0]) + 7
            sy1 = ya + a + int(rows[-1]) - 8
            sx0, sx1 = int(w - 146 * s) + dx, int(w - 107 * s) + dx
        else:
            sy0, sy1 = ya + a, ya + b
            sx0, sx1 = int(w - 137 * s) + dx, int(w - 98 * s) + dx
        cards.append(Card(ya + a, ya + b, "ally" if n_blue >= n_brown else "enemy", active,
                          _card_signature(bgr, sx0, sx1, sy0, sy1) if sy1 - sy0 > 8 else None))
    return cards


def locate_timeline_h(bgr):
    """Cherche une timeline affichée EN LIGNE (rangée horizontale de cartes) dans l'image
    complète. Renvoie la zone (y_haut, y_bas) de la rangée, ou None."""
    _, np = _deps()
    h, w = bgr.shape[:2]
    s = w / 1920.0
    y_lo, y_hi = int(h * 0.03), int(h * 0.99)
    x_lo, x_hi = int(w * 0.03), int(w - 170 * s)      # hors colonne de droite
    sub = bgr[y_lo:y_hi, x_lo:x_hi]
    mask = _near(sub, _BLUE) | _near(sub, _BROWN)
    rows = mask.sum(axis=1)
    peak = int(rows.max()) if rows.size else 0
    if peak < 150 * s:                 # une colonne verticale ne donne que ~40 pixels par ligne
        return None
    c = int(rows.argmax())
    idx = np.where(rows >= 0.3 * peak)[0]
    idx = idx[np.abs(idx - c) <= 60 * s]
    ya, yb = int(idx.min()), int(idx.max()) + 1
    if not 25 * s <= yb - ya <= 64 * s:
        return None
    return max(y_lo + ya - 2, 0), min(y_lo + yb + 2, h)


def read_timeline_h(bgr, zone) -> list:
    """Cartes d'une timeline en ligne, de gauche à droite (ordre de jeu). zone = (y_haut, y_bas).
    Card.y0 / Card.y1 sont ici les positions horizontales de la carte.

    Les cartes sont posées au pas régulier (47 px + ~5 px) à partir de la première ; la carte
    active (halo beige) est plus large : sa fin est lue sur le liseré beige. Cette méthode ne
    dépend pas de la couleur du fond, visible à travers le panneau translucide."""
    _, np = _deps()
    h, w = bgr.shape[:2]
    s = w / 1920.0
    ya, yb = zone
    xmax = int(w - 170 * s)
    band = bgr[ya:yb, :xmax]
    bg = (_near(band, _BLUE) | _near(band, _BROWN)).sum(axis=0)
    win = np.convolve(bg, np.ones(20, dtype=int), mode="valid")
    starts = np.where(win >= 60)[0]
    if not starts.size:
        return []
    c = float(starts[0]) - 11 * s            # bord gauche de la 1re carte (barre de vie incluse)
    cards = []
    while len(cards) < 16 and c + 30 * s <= xmax:
        x = max(int(c), 0)
        around = bgr[max(ya - 12, 0):yb + 12]
        look = _near(around[:, x:min(x + int(75 * s), xmax)], _BEIGE).sum(axis=0)
        if int(look.sum()) >= 100:             # carte active : le liseré beige est dans les 75 px
            cols = np.where(look >= 5)[0]
            x0, x1 = x, x + int(cols[-1]) + 5
            interior = (x0 + int(16 * s), x1 - int(8 * s))
            c = x1 + 5 * s
            active = True
        else:
            x0, x1 = x, int(x + 47 * s)
            interior = (x0 + int(8 * s), x1)
            c += 51.85 * s
            active = False
        seg = bgr[ya:yb, x0:x1]
        n_blue, n_brown = int(_near(seg, _BLUE).sum()), int(_near(seg, _BROWN).sum())
        if n_blue + n_brown < 100:
            break
        cards.append(Card(x0, x1, "ally" if n_blue >= n_brown else "enemy", active,
                          _card_signature(bgr, interior[0], interior[1], ya, yb)
                          if interior[1] - interior[0] > 8 else None))
    return cards


def _sim(a, b) -> float:
    _, np = _deps()
    return float(np.minimum(a, b).sum())


class Roster:
    """Apprend quelle carte de la timeline correspond à quelle fenêtre."""

    def __init__(self):
        self.samples: dict = {}

    def forget_missing(self, ids) -> None:
        self.samples = {k: v for k, v in self.samples.items() if k in ids}

    def learn(self, wid, sig) -> bool:
        """Associe ce portrait à la fenêtre ; renvoie True si c'est une nouvelle signature."""
        for other, lst in self.samples.items():      # un portrait n'appartient qu'à une fenêtre :
            if other != wid:                         # le dernier apprentissage l'emporte
                lst[:] = [x for x in lst if _sim(x, sig) < 0.90]
        mine = self.samples.setdefault(wid, [])
        if any(_sim(x, sig) >= 0.95 for x in mine):
            return False
        mine.append(sig)
        del mine[:-SAMPLES_MAX]
        return True

    def scores(self, sig) -> dict:
        return {wid: max(_sim(x, sig) for x in lst) for wid, lst in self.samples.items() if lst}

    def identify(self, sig):
        """Fenêtre du portrait, ou None si inconnu / ambigu. Renvoie (fenêtre, score)."""
        scores = sorted(((max(_sim(x, sig) for x in lst), wid)
                         for wid, lst in self.samples.items() if lst), reverse=True)
        if not scores or scores[0][0] < CARD_MATCH:
            return None, (scores[0][0] if scores else 0.0)
        if len(scores) > 1 and scores[0][0] - scores[1][0] < CARD_MARGIN:
            return None, scores[0][0]
        return scores[0][1], scores[0][0]


ASSIGN_MIN = 0.40            # similarité minimale pour affecter une carte à une fenêtre


def assign_cards(cards: list, roster: Roster, window_ids: list) -> dict:
    """Affecte chaque fenêtre à la carte alliée qui lui ressemble le plus (une carte par
    fenêtre). Plus fiable qu'un seuil absolu : la bonne carte est la MEILLEURE, même si le
    portrait diffère un peu de celui appris (carte active agrandie, animation...).
    Renvoie {indice de carte: (fenêtre, similarité)}."""
    pairs = []
    for i, c in enumerate(cards):
        if c.team != "ally" or c.sig is None:
            continue
        for wid in window_ids:
            lst = roster.samples.get(wid)
            if lst:
                pairs.append((max(_sim(x, c.sig) for x in lst), i, wid))
    pairs.sort(key=lambda t: -t[0])
    used_c, used_w, out = set(), set(), {}
    for score, i, wid in pairs:
        if score < ASSIGN_MIN:
            break
        if i in used_c or wid in used_w:
            continue
        out[i] = (wid, score)
        used_c.add(i)
        used_w.add(wid)
    return out


def describe_cards(cards: list, assign: dict, index: dict) -> str:
    parts = []
    for i, c in enumerate(cards):
        if c.team != "ally":
            continue
        if i in assign:
            parts.append(f"n°{i + 1} = fenêtre {index.get(assign[i][0], '?')} ({assign[i][1]:.2f})")
        else:
            parts.append(f"n°{i + 1} = ?" + ("" if c.sig is not None else " (portrait illisible)"))
    return ", ".join(parts) or "aucune carte alliée"


def plan_next(cards: list, roster: Roster, holder, window_ids: list):
    """Prochain de vos personnages à jouer, à partir de la carte active (incluse).

    Renvoie (statut, fenêtre, indice de carte, score) avec statut :
      found      fenêtre identifiée
      stale      la carte active est encore celle de `holder` : timeline pas encore à jour
      no_active  aucune carte active lisible
      unknown    une carte alliée n'est pas identifiable alors qu'elle pourrait être à vous
    """
    n = len(cards)
    a = next((i for i, c in enumerate(cards) if c.active), None)
    if a is None:
        return "no_active", None, None, 0.0
    assign = assign_cards(cards, roster, window_ids)
    # Si une de vos fenêtres n'a aucune carte affectée (jamais jouée, ou portrait trop
    # différent), une carte alliée inconnue pourrait être la sienne : on s'abstient plutôt
    # que de sauter un tour.
    settled = all(wid in {v[0] for v in assign.values()} for wid in window_ids)
    for k in range(n):
        i = (a + k) % n
        c = cards[i]
        if c.team != "ally":
            continue
        if i not in assign:
            if settled:
                continue                      # allié d'un autre joueur, ou invocation
            return "unknown", None, i, 0.0
        wid, score = assign[i]
        if k == 0 and wid == holder:
            return "stale", wid, i, score
        return "found", wid, i, score
    return "unknown", None, None, 0.0


_CROWN = (148, 209, 255)     # BGR : teinte pêche des icônes en surbrillance (colonne de droite)
CROWN_MATCH = 0.75           # score minimal de reconnaissance de la forme de la couronne
# Masque binaire de la couronne (PNG en base64, 12x12 px).
CROWN_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAwAAAAMCAAAAABzHgM7AAAAMUlEQVQIHU3BgQ2AMAzAsOT/o0NBaJ0tn2TIK2RIQiBkSAzD+BnGMpaxJA65yEXieADIZQ8FQ2nwVwAAAABJRU5ErkJggg=="
_CROWN_TMPL = None


def _crown_template():
    global _CROWN_TMPL
    if _CROWN_TMPL is None:
        cv2, np = _deps()
        buf = np.frombuffer(base64.b64decode(CROWN_B64), dtype=np.uint8)
        _CROWN_TMPL = cv2.imdecode(buf, cv2.IMREAD_GRAYSCALE)
    return _CROWN_TMPL


OWN_ICON_MIN = 100           # pixels pêche (épées + botte) sous la couronne : carte de VOTRE personnage


def _crown_card(bgr):
    """Carte à couronne de la colonne de droite : (y0, y1) ou None.

    La couronne (forme pêche) est en haut à droite de la carte du chef. Les icônes de VOTRE
    personnage sont aussi pêche (botte, épées) : on reconnaît donc la forme, pas la couleur.
    """
    cv2, np = _deps()
    h, w = bgr.shape[:2]
    s = w / 1920.0
    gx0, gx1 = int(w - 82 * s), int(w - 42 * s)
    ya, yb = int(h * 0.16), int(h * 0.97)
    band = bgr[ya:yb, gx0:gx1].astype(np.int16)
    mx, mn = band.max(axis=2), band.min(axis=2)
    grey = ((mx - mn) <= 22) & (mx >= 26) & (mx <= 72)
    gap = grey.mean(axis=1) >= 0.90
    tmpl = _crown_template()
    best, start = None, None
    for y in range(len(gap) + 1):
        is_gap = y == len(gap) or gap[y]
        if not is_gap and start is None:
            start = y
        elif is_gap and start is not None:
            a, b = start, y
            start = None
            if not 30 * s <= b - a <= 72 * s:
                continue
            zone = bgr[ya + a:ya + a + int(30 * s), int(w - 66 * s):int(w - 36 * s)]
            if zone.shape[0] < tmpl.shape[0] or zone.shape[1] < tmpl.shape[1]:
                continue
            mask = (_near(zone, _CROWN, 45)).astype(np.uint8) * 255
            score = float(np.nan_to_num(cv2.matchTemplate(mask, tmpl, cv2.TM_CCOEFF_NORMED)).max())
            if score >= CROWN_MATCH and (best is None or score > best[0]):
                best = (score, ya + a, ya + b)
    return None if best is None else (best[1], best[2])


def read_role(bgr):
    """Rôle de CETTE fenêtre dans le groupe, lu dans la colonne de droite (combat ou non).

    Chaque fenêtre affiche en pêche les icônes de son propre personnage. Si la carte à
    couronne est aussi en pêche sous la couronne (épées, botte), cette fenêtre est celle du
    chef. Renvoie "leader", "follower", ou None si aucune couronne n'est visible.
    """
    _, np = _deps()
    card = _crown_card(bgr)
    if card is None:
        return None
    h, w = bgr.shape[:2]
    s = w / 1920.0
    y0, y1 = card
    third = (y1 - y0) // 3
    icons = _near(bgr[y0 + third:y1, int(w - 62 * s):int(w - 40 * s)], _CROWN, 45)
    return "leader" if int(icons.sum()) >= OWN_ICON_MIN * s else "follower"


def read_leader(bgr):
    """Signature du portrait du chef de groupe (carte à couronne de la colonne de droite).

    Renvoie None si aucune couronne n'est visible. Les pixels de la couronne sont exclus
    de la signature pour qu'elle reste comparable à celle de la timeline.
    """
    cv2, np = _deps()
    card = _crown_card(bgr)
    if card is None:
        return None
    h, w = bgr.shape[:2]
    s = w / 1920.0
    y0, y1 = card
    roi = np.ascontiguousarray(bgr[y0 + 3:y1 - 3, int(w - 74 * s):int(w - 52 * s)])
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    crown_px = _near(roi, _CROWN, 45)
    crown_px = cv2.dilate(crown_px.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    keep = ((hsv[:, :, 1] > 60) & (hsv[:, :, 2] > 50) & ~crown_px).astype(np.uint8) * 255
    if int(keep.sum() // 255) < CARD_MIN_PIXELS:
        return None
    hist = cv2.calcHist([hsv], [0], keep, [36], [0, 180]).flatten().astype(np.float32)
    return hist / hist.sum()


# --------------------------------------------------------------------------
# Session KWin (D-Bus) : scripts de fenêtres + captures
# --------------------------------------------------------------------------
class Collector(ServiceInterface):
    """Petit service D-Bus qui reçoit le rapport du script KWin."""

    def __init__(self, deliver):
        super().__init__(COLLECTOR_NAME)
        self._deliver = deliver

    @method()
    def Report(self, payload: "s"):  # noqa: F821
        self._deliver(payload)


def _read_all(fd: int) -> bytes:
    chunks = []
    with os.fdopen(fd, "rb", closefd=True) as fh:
        while True:
            block = fh.read(1 << 20)
            if not block:
                break
            chunks.append(block)
    return b"".join(chunks)


class Backend:
    """Interface commune des backends (un par environnement de bureau).

    Le reste du programme (analyse d'image, logique de bascule) n'utilise QUE ces méthodes :
      - query(cfg)    : exécute une action {"action": "list" | "focus_id" | ..., ...} et renvoie
                        {"ok": bool, "windows": [{"id", "pid", "caption", ...}], ...}
      - capture(id)   : capture une fenêtre (même masquée) et renvoie un RawFrame.
    Pour ajouter un bureau : sous-classer Backend, l'enregistrer dans create_backend().
    """
    name = "?"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def query(self, cfg: dict, timeout: float = 5.0) -> dict:
        raise NotImplementedError

    async def capture(self, handle: str) -> RawFrame:
        raise NotImplementedError


class KWinSession(Backend):
    """Backend KDE Plasma (Wayland et X11) : script KWin via D-Bus + ScreenShot2."""
    name = "kwin"

    def __init__(self):
        self.bus: MessageBus | None = None
        self._fut: asyncio.Future | None = None
        self._count = 0

    async def __aenter__(self):
        self.bus = await MessageBus(negotiate_unix_fd=True).connect()
        self.bus.export(COLLECTOR_PATH, Collector(self._deliver))
        await self.bus.request_name(COLLECTOR_NAME)
        return self

    async def __aexit__(self, *exc):
        if self.bus:
            self.bus.disconnect()

    def _deliver(self, payload: str):
        if self._fut is not None and not self._fut.done():
            self._fut.set_result(payload)

    async def _call(self, path, iface, member, signature="", body=None,
                    destination="org.kde.KWin", fds=None):
        reply = await self.bus.call(Message(
            destination=destination, path=path, interface=iface, member=member,
            signature=signature, body=body or [], unix_fds=fds or []))
        return reply

    async def _kwin(self, path, iface, member, signature="", body=None):
        reply = await self._call(path, iface, member, signature, body)
        if reply.message_type == MessageType.ERROR:
            raise SwitcherError(f"KWin ({member}) : {reply.error_name} {reply.body}")
        return reply

    async def query(self, cfg: dict, timeout: float = 5.0) -> dict:
        """Exécute le script KWin (liste / focus) et renvoie son rapport."""
        self._fut = asyncio.get_running_loop().create_future()
        self._count += 1
        name = f"dofus_linux_auto_switcher-{os.getpid()}-{self._count}"
        fd, tmp = tempfile.mkstemp(prefix="dofus_linux_auto_switcher-", suffix=".js")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(KWIN_JS.replace("__CFG__", json.dumps(cfg)))
        try:
            reply = await self._kwin("/Scripting", "org.kde.kwin.Scripting",
                                     "loadScript", "ss", [tmp, name])
            script_id = reply.body[0]
            if script_id < 0:
                raise SwitcherError("KWin a refusé de charger le script.")
            last = None
            for path in (f"/Scripting/Script{script_id}", f"/{script_id}"):  # Plasma 6 / 5
                try:
                    await self._kwin(path, "org.kde.kwin.Script", "run")
                    last = None
                    break
                except SwitcherError as exc:
                    last = exc
            if last:
                raise last
            return json.loads(await asyncio.wait_for(self._fut, timeout))
        except asyncio.TimeoutError:
            raise SwitcherError("Pas de réponse du script KWin (timeout).")
        finally:
            try:
                await self._call("/Scripting", "org.kde.kwin.Scripting",
                                 "unloadScript", "s", [name])
            except Exception:
                pass
            try:
                os.unlink(tmp)
            except OSError:
                pass

    async def capture(self, handle: str) -> RawFrame:
        """Capture une fenêtre (même masquée), sans confirmation (API KWin ScreenShot2)."""
        read_fd, write_fd = os.pipe()
        loop = asyncio.get_running_loop()
        reader = loop.run_in_executor(None, _read_all, read_fd)  # lecture en parallèle
        try:
            reply = await self._call(
                SCREENSHOT_PATH, SCREENSHOT_IFACE, "CaptureWindow",
                "sa{sv}h", [handle, {"native-resolution": Variant("b", True)}, 0],
                fds=[write_fd])
        finally:
            os.close(write_fd)  # permet à la lecture de se terminer (EOF)
        data = await reader

        if reply.message_type == MessageType.ERROR:
            name = reply.error_name or ""
            if "Authorized" in name or "AccessDenied" in name:
                raise SwitcherError(
                    "KWin refuse la capture (interface restreinte). Relancez ./install.sh "
                    "puis 'kbuildsycoca6'. En dernier recours, fermez puis rouvrez la session.")
            raise SwitcherError(f"Capture refusée par KWin : {name} {reply.body}")

        meta = {k: v.value for k, v in reply.body[0].items()}
        return RawFrame(int(meta["width"]), int(meta["height"]),
                        int(meta["stride"]), int(meta["format"]), data)


def create_backend() -> Backend:
    """Choisit le backend selon le bureau (DOFUS_SWITCHER_BACKEND=kwin force KDE)."""
    forced = os.environ.get("DOFUS_SWITCHER_BACKEND", "").lower()
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
    if forced == "kwin" or (not forced and "KDE" in desktop):
        return KWinSession()
    raise SwitcherError(
        "Environnement non pris en charge pour l'instant (KDE Plasma uniquement). "
        "Les backends GNOME / X11 viendront dans une prochaine version."
    )


# --------------------------------------------------------------------------
# Surveillance : bascule sur la fenêtre dont le bouton « FIN DE TOUR » est actif
# --------------------------------------------------------------------------
def log(msg: str) -> None:
    print(f"{time.strftime('%H:%M:%S')}  {msg}", flush=True)


async def watch(session, cfg: dict, args) -> None:
    tmpl = _template()
    loop = asyncio.get_running_loop()
    roster = Roster()
    windows: list = []
    last_list = -1e9
    pos_cache: dict = {}
    streak: dict = {}
    holder = None      # id de la fenêtre dont c'est le tour
    lost = 0
    prep = None        # préparation en cours : {"from": fenêtre qui vient de finir, "until": échéance}
    leader_sig = None  # dernier portrait de chef de groupe (couronne), repli si le rôle est inconnu
    leader_wid = None  # fenêtre du chef de groupe, lue dans la colonne de droite
    learn_state = None  # apprentissage en attente de stabilité : {"wid", "last", "tries"}
    turn_card: dict = {}   # fenêtre -> (indice de sa carte, nombre de cartes) au dernier tour
    last_role_scan = -1e9
    fight_active = False
    none_streak = 0
    tl_zone: dict = {}      # fenêtre -> zone (dx, y_haut) de la timeline, si elle a bougé
    last_tl_search: dict = {}
    last_full: dict = {}    # fenêtre -> dernière recherche du bouton dans l'image complète
    seen_at: dict = {}      # fenêtre -> instant de la 1re lecture « mon tour » (mesure de latence)
    lost_at = 0.0           # instant de la 1re lecture « tour fini » du porteur
    expected = None         # fenêtre attendue pour le prochain tour (mode --fast)
    tick = 0
    empty_since = None      # début de la période sans fenêtre Dofus (--auto-exit)

    def read_zone(wid, bgr) -> list:
        z = tl_zone.get(wid)
        if z is not None and z[0] == "h":
            return read_timeline_h(bgr, z[1:])
        return read_timeline(bgr, z)

    def timeline(wid, bgr) -> list:
        """Cartes de la timeline (colonne verticale OU rangée en ligne). Si rien n'est trouvé à
        l'endroit connu, recherche dans l'image complète (au plus toutes les 3 s, pas en fin de
        combat probable) et mémorise la zone trouvée pour cette fenêtre."""
        cards = read_zone(wid, bgr)
        if cards or none_streak > 0:
            return cards
        t = time.monotonic()
        if t - last_tl_search.get(wid, -1e9) < 3.0:
            return cards
        last_tl_search[wid] = t
        z = locate_timeline(bgr) if args.full_search else None
        if z is not None and z != tl_zone.get(wid):
            found = read_timeline(bgr, z)
            if found:
                tl_zone[wid] = z
                log(f"  Timeline retrouvée (fenêtre {index.get(wid, '?')}, décalage "
                    f"{z[0]:+d} px) : zone de recherche mise à jour")
                return found
        zh = locate_timeline_h(bgr)      # affichage en ligne : pas de position nominale
        if zh is not None and tl_zone.get(wid) != ("h",) + zh:
            found = read_timeline_h(bgr, zh)
            if found:
                tl_zone[wid] = ("h",) + zh
                log(f"  Timeline en ligne trouvée (fenêtre {index.get(wid, '?')}) : "
                    f"{len(found)} carte(s)")
                return found
        return cards

    def scan_roles(frames_by_wid: dict) -> None:
        """Cherche la fenêtre dont la carte à couronne est aussi celle de son personnage."""
        nonlocal leader_wid
        roles = {wid: read_role(bgr) for wid, bgr in frames_by_wid.items()}
        chefs = [wid for wid, r in roles.items() if r == "leader"]
        if len(chefs) == 1:
            if chefs[0] != leader_wid:
                log(f"Chef de groupe : fenêtre {index.get(chefs[0], '?')}")
            leader_wid = chefs[0]
        elif args.debug:
            log("  Rôles : " + ", ".join(f"fenêtre {index.get(k, '?')} {v or 'aucune couronne'}"
                                        for k, v in roles.items()))

    def note_leader(bgr) -> None:
        nonlocal leader_sig
        sig = read_leader(bgr)
        if sig is not None:
            leader_sig = sig

    def try_learn(bgr) -> None:
        """Apprend le portrait de la carte active une fois qu'elle est stable (2 lectures
        identiques), pour ne pas apprendre une carte voisine pendant l'animation."""
        nonlocal learn_state
        st = learn_state
        if st is None:
            return
        st["tries"] += 1
        cards = timeline(st["wid"], bgr)
        active = [(i, c) for i, c in enumerate(cards) if c.active]
        ok = len(active) == 1 and active[0][1].team == "ally" and active[0][1].sig is not None
        if ok:
            ci, card = active[0]
            if st["last"] is not None and _sim(st["last"], card.sig) >= 0.90:
                turn_card[st["wid"]] = (ci, len(cards))
                if roster.learn(st["wid"], card.sig):
                    log(f"  Appris : fenêtre {index.get(st['wid'], '?')} = carte n°{ci + 1} "
                        f"de la timeline")
                learn_state = None
                return
            st["last"] = card.sig
        if st["tries"] >= 12:
            if args.debug:
                log("  Timeline non exploitable pour l'apprentissage "
                    f"({len(cards)} carte(s), {len(active)} active(s))")
            learn_state = None

    async def focus(wid) -> float:
        """Active la fenêtre ; renvoie la durée de l'opération (ms)."""
        t0 = time.perf_counter()
        r = await session.query({**cfg, "action": "focus_id", "target": wid})
        if not r.get("ok"):
            log(f"Bascule impossible : {r.get('error')}")
        return (time.perf_counter() - t0) * 1000

    def report_latency(t_start: float, focus_ms: float) -> None:
        if args.timing:
            log(f"  latence : {(time.perf_counter() - t_start) * 1000:.0f} ms entre la 1re "
                f"lecture et la bascule (dont focus {focus_ms:.0f} ms)")

    log("Surveillance démarrée" + (" (simulation : aucune bascule)" if args.dry_run else "")
        + (", préparation du tour suivant activée" if args.prefocus else "")
        + ". Ctrl+C pour arrêter.")

    while True:
        now = loop.time()
        tick += 1
        tick0 = time.perf_counter()
        if now - last_list >= args.refresh:
            res = await session.query(cfg)
            if not res.get("ok"):
                raise SwitcherError(res.get("error") or "Liste des fenêtres impossible")
            new = res["windows"]
            if [w["id"] for w in new] != [w["id"] for w in windows]:
                log(f"{len(new)} fenêtre(s) Dofus suivie(s)")
            windows, last_list = new, now
            auto_exit = getattr(args, "auto_exit", 0) or 0
            if auto_exit > 0:
                if windows:
                    empty_since = None
                elif empty_since is None:
                    empty_since = now
                elif now - empty_since >= auto_exit:
                    log(f"Aucune fenêtre Dofus depuis {auto_exit:.0f} s : arrêt automatique.")
                    return
            ids = {w["id"] for w in windows}
            pos_cache = {k: v for k, v in pos_cache.items() if k in ids}
            streak = {k: v for k, v in streak.items() if k in ids}
            tl_zone = {k: v for k, v in tl_zone.items() if k in ids}
            roster.forget_missing(ids)
            if expected is not None and expected not in ids:
                expected = None
            if holder and holder not in ids:
                log("La fenêtre dont c'était le tour a disparu.")
                holder, lost = None, 0

        index = {w["id"]: i for i, w in enumerate(windows, 1)}
        if holder:
            targets = [w for w in windows if w["id"] == holder]
        else:
            targets = list(windows)
            if args.fast and expected is not None:
                # on regarde d'abord la fenêtre attendue ; les autres seulement 1 balayage sur 3
                first = [w for w in windows if w["id"] == expected]
                rest = [w for w in windows if w["id"] != expected]
                targets = first + (rest if tick % 3 == 0 else [])

        results: dict = {}
        frames: dict = {}
        scanned: set = set()
        for w in targets:
            wid = w["id"]
            try:
                t0 = time.perf_counter()
                frame = await session.capture(wid)
                t1 = time.perf_counter()
                bgr = frame_to_bgr(frame)
                det = analyze(bgr, tmpl, pos_cache.get(wid))
                if (det.state == "none" and args.full_search
                        and loop.time() - last_full.get(wid, -1e9) >= 3.0
                        and read_zone(wid, bgr)):
                    # bouton introuvable alors que le combat est visible (timeline présente) :
                    # il a pu changer de place. Pas de recherche coûteuse en fin de combat.
                    last_full[wid] = loop.time()
                    det = analyze(bgr, tmpl, pos_cache.get(wid), full=True)
                t2 = time.perf_counter()
            except SwitcherError as exc:
                if args.debug:
                    log(f"  fenêtre {index[wid]} : {exc}")
                continue
            if det.pos:
                if args.full_search and wid in pos_cache and \
                        max(abs(det.pos[0] - pos_cache[wid][0]), abs(det.pos[1] - pos_cache[wid][1])) > 40:
                    log(f"  Bouton retrouvé (fenêtre {index[wid]}) : zone de recherche mise à jour")
                pos_cache[wid] = det.pos
            results[wid] = det
            frames[wid] = bgr
            scanned.add(wid)
            if args.debug:
                log(f"  fenêtre {index[wid]} (pid {w['pid']}) : {det.state:8s} "
                    f"score {det.score:.2f}  saturation {det.sat:.0f}  "
                    f"[capture {(t1 - t0) * 1000:.0f} ms, analyse {(t2 - t1) * 1000:.0f} ms]")
            if args.fast and not holder and det.state == "my_turn":
                break      # un seul bouton actif à la fois : inutile de capturer les autres

        if (windows and len(frames) == len(windows) and args.leader_focus
                and loop.time() - last_role_scan >= 2.0):
            last_role_scan = loop.time()
            scan_roles(frames)
        if leader_wid is not None and leader_wid not in index:
            leader_wid = None

        # Fin de combat : le bouton « FIN DE TOUR » a disparu de TOUTES les fenêtres, après
        # avoir été vu pendant le combat (le placement affiche « PRÊT », sans bouton reconnu).
        if windows and len(results) == len(windows):
            if any(d.state != "none" for d in results.values()):
                fight_active, none_streak = True, 0
            elif fight_active:
                none_streak += 1
                if none_streak >= args.end_confirm:
                    fight_active, none_streak, prep, expected = False, 0, None, None
                    log("Fin de combat.")
                    if args.leader_focus:
                        scan_roles(frames)       # dernière lecture, la colonne est encore là
                        wid = leader_wid
                        if wid is None and leader_sig is not None:      # repli : portrait
                            wid = roster.identify(leader_sig)[0]
                        if args.debug and wid is None and leader_sig is not None:
                            log("  Similarité du chef avec : " + ", ".join(
                                f"fenêtre {index.get(k, '?')} {v:.2f}"
                                for k, v in roster.scores(leader_sig).items()))
                        if wid in index:
                            log(f"Chef de groupe : fenêtre {index[wid]}")
                            if not args.dry_run:
                                await focus(wid)
                        else:
                            log("Chef de groupe non identifié (couronne non vue, ou "
                                "fenêtre qui n'a pas encore joué).")

        if holder:
            det = results.get(holder)
            if det is not None and det.state == "my_turn":
                lost = 0
                if learn_state is not None and learn_state["wid"] == holder and holder in frames:
                    try_learn(frames[holder])
            else:
                lost += 1
                if lost == 1:
                    lost_at = tick0
                if args.fast and det is not None and det.state == "none":
                    # bouton disparu (et non grisé) : probable fin de combat. Les lectures du
                    # porteur comptent déjà ; un seul balayage complet suffira à conclure.
                    none_streak = max(none_streak, args.end_confirm - 1)
                if lost >= args.confirm:
                    log(f"Fin de tour : fenêtre {index.get(holder, '?')}")
                    learn_state = None
                    if args.prefocus:
                        prep = {"from": holder, "until": loop.time() + args.prepare_timeout,
                                "learned": False, "t0": lost_at}
                    holder, lost, streak = None, 0, {}
                    continue  # nouveau balayage immédiat de toutes les fenêtres
            interval = args.interval
        else:
            for w in windows:
                if w["id"] not in scanned:
                    continue          # non lue ce tour-ci : on garde son compteur
                d = results.get(w["id"])
                if d and d.state == "my_turn":
                    if not streak.get(w["id"], 0):
                        seen_at[w["id"]] = tick0
                    streak[w["id"]] = streak.get(w["id"], 0) + 1
                else:
                    streak[w["id"]] = 0
            ready = [w for w in windows if streak.get(w["id"], 0) >= args.confirm]
            if ready:
                w = ready[0]
                holder, lost, prep, expected = w["id"], 0, None, None
                log(f"Tour détecté : fenêtre {index[holder]} (pid {w['pid']})")
                if args.prefocus and holder in frames:
                    note_leader(frames[holder])
                    learn_state = {"wid": holder, "last": None, "tries": 0}
                    try_learn(frames[holder])
                if not args.dry_run:
                    report_latency(seen_at.get(holder, tick0), await focus(holder))
                interval = args.interval
            else:
                if prep is not None:
                    interval = args.interval
                    src = prep["from"] if prep["from"] in frames else next(iter(frames), None)
                    source = frames.get(src)
                    cards = timeline(src, source) if source is not None else []
                    if source is not None:
                        note_leader(source)
                    ids_now = [w["id"] for w in windows]
                    if not prep["learned"] and prep["from"] in turn_card:
                        # La carte du personnage qui vient de jouer est maintenant en état
                        # normal : on mémorise aussi ce portrait-là (plus fiable ensuite).
                        ci0, n0 = turn_card[prep["from"]]
                        if len(cards) == n0 and not cards[ci0].active \
                                and cards[ci0].team == "ally" and cards[ci0].sig is not None:
                            known = roster.samples.get(prep["from"], [])
                            if known and max(_sim(x, cards[ci0].sig) for x in known) >= 0.45:
                                roster.learn(prep["from"], cards[ci0].sig)
                            prep["learned"] = True
                    status, wid, ci, score = plan_next(cards, roster, prep["from"], ids_now)
                    if args.debug:
                        log(f"  Timeline : {len(cards)} carte(s) -> {status}"
                            + (f" (carte n°{ci + 1}, score {score:.2f})" if ci is not None else ""))
                    if status == "found":
                        finished, t_start = prep["from"], prep["t0"]
                        prep = None
                        if wid != finished and wid in index:
                            log(f"Préparation : fenêtre {index[wid]} "
                                f"(carte n°{ci + 1}, similarité {score:.2f})")
                            expected = wid
                            if not args.dry_run:
                                report_latency(t_start, await focus(wid))
                            roster.learn(wid, cards[ci].sig)   # affine la signature (état normal)
                        elif args.debug:
                            log("Le prochain de vos personnages est dans la même fenêtre.")
                    elif loop.time() > prep["until"]:
                        if status == "unknown":
                            missing = [index[w["id"]] for w in windows
                                       if not roster.samples.get(w["id"])]
                            log("Préparation impossible : "
                                + (f"la fenêtre {', '.join(map(str, missing))} n'a pas encore joué."
                                   if missing else "carte alliée non reconnue."))
                            log("  Cartes alliées : "
                                + describe_cards(cards, assign_cards(cards, roster, ids_now), index))
                        elif args.debug:
                            log(f"Préparation abandonnée ({status}).")
                        prep = None
                else:
                    in_combat = fight_active or any(d.state != "none" for d in results.values())
                    interval = args.idle_interval if in_combat else args.lazy_interval

        if args.fast:    # cadence régulière : on retire le temps de travail de la pause
            await asyncio.sleep(max(0.0, interval - (time.perf_counter() - tick0)))
        else:
            await asyncio.sleep(interval)


# --------------------------------------------------------------------------
# Commandes
# --------------------------------------------------------------------------
def print_windows(windows: list) -> None:
    if not windows:
        print("Aucune fenêtre trouvée. Essayez 'list --all' puis ajustez --match.")
        return
    print(f"{'#':>2}  {'':1}  {'PID':>7}  {'Classe':<22}  Titre")
    for i, w in enumerate(windows, 1):
        mark = "*" if w["active"] else " "
        print(f"{i:>2}  {mark:1}  {w['pid']:>7}  {w['cls'][:22]:<22}  {w['caption']}")


def cmd_analyze(paths: list) -> int:
    cv2, _ = _deps()
    tmpl = _template()
    status = 0
    for p in paths:
        img = cv2.imread(p)
        if img is None:
            print(f"{p} : image illisible", file=sys.stderr)
            status = 1
            continue
        det = analyze(img, tmpl, full=True)
        label = {"my_turn": "bouton FIN DE TOUR ACTIF", "waiting": "bouton FIN DE TOUR grisé",
                 "none": "pas de bouton FIN DE TOUR"}[det.state]
        print(f"{p} : {label} (score {det.score:.2f}, saturation {det.sat:.0f}, "
              f"position {det.pos})")
        cards = read_timeline(img)
        if not cards:
            zh = locate_timeline_h(img)
            if zh is not None:
                cards = read_timeline_h(img, zh)
                if cards:
                    print("   (timeline affichée en ligne)")
        if not cards:
            zone = locate_timeline(img)
            if zone is not None and zone != (0, zone[1]):
                cards = read_timeline(img, zone)
                if cards:
                    print(f"   (timeline décalée de {zone[0]:+d} px, retrouvée dans l'image complète)")
        if cards:
            desc = ", ".join(
                f"{i}{'*' if c.active else ''} {'allié' if c.team == 'ally' else 'ennemi'}"
                + ("" if c.sig is not None else " (portrait illisible)")
                for i, c in enumerate(cards, 1))
            print(f"   timeline : {len(cards)} carte(s) : {desc}  (* = carte active)")
        else:
            print("   timeline : aucune carte détectée")
        role = read_role(img)
        print("   groupe : " + {"leader": "cette fenêtre est celle du CHEF de groupe",
                               "follower": "cette fenêtre est celle d'un suiveur",
                               None: "aucune couronne visible"}[role])
    return status


async def run_session(args, cfg: dict) -> int:
    async with create_backend() as session:
        if args.cmd == "watch":
            await watch(session, cfg, args)
            return 0

        result = await session.query(cfg)
        if not result.get("ok"):
            print(f"Erreur : {result.get('error')}", file=sys.stderr)
            return 1

        if args.cmd == "list":
            if args.json:
                print(json.dumps(result["windows"], ensure_ascii=False, indent=2))
            else:
                print_windows(result["windows"])
        elif args.cmd == "capture":
            cv2, np = _deps()
            windows = result["windows"]
            if not windows:
                raise SwitcherError("Aucune fenêtre Dofus à capturer.")
            if args.target == "all":
                chosen = list(enumerate(windows, 1))
            else:
                k = int(args.target)
                if not 1 <= k <= len(windows):
                    raise SwitcherError(f"Fenêtre {k} inexistante ({len(windows)} trouvée(s)).")
                chosen = [(k, windows[k - 1])]
            out_dir = Path(args.out).expanduser()
            out_dir.mkdir(parents=True, exist_ok=True)
            for idx, win in chosen:
                frame = await session.capture(win["id"])
                path = out_dir / f"dofus-{idx}-pid{win['pid']}.png"
                cv2.imwrite(str(path), np.ascontiguousarray(frame_to_bgr(frame)))
                print(f"Fenêtre {idx} : {path} ({frame.width}x{frame.height})")
        else:
            print(f"Fenêtre activée : {result['activated']['caption']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="dofus_linux_auto_switcher", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("--match", default=DEFAULT_MATCH,
                   help=f"regex sur la classe de la fenêtre (défaut : {DEFAULT_MATCH}) ; "
                        "voir --match-title")
    p.add_argument("--match-title", action="store_true",
                   help="applique --match et --exclude à 'classe + titre' au lieu de la classe seule")
    p.add_argument("--exclude", default=DEFAULT_EXCLUDE,
                   help=f"regex d'exclusion (défaut : {DEFAULT_EXCLUDE})")
    sub = p.add_subparsers(dest="cmd", required=True)

    w = sub.add_parser("watch", help="surveille et bascule automatiquement")
    w.add_argument("--dry-run", action="store_true", help="détecte et journalise, sans basculer")
    w.add_argument("--debug", action="store_true", help="affiche l'état détecté de chaque fenêtre")
    w.add_argument("--fast", action="store_true",
                   help="profil rapide : périodes réduites (0,1 / 0,15 / 1 s), cadence régulière, "
                        "fenêtre attendue lue en premier (les autres 1 balayage sur 3), arrêt du "
                        "balayage au premier bouton actif, recherche dans l'image complète")
    w.add_argument("--full-search", action="store_true",
                   help="si le bouton ou la timeline ne sont plus à leur place, les recherche dans "
                        "l'image complète (au plus toutes les 3 s) et met à jour la zone de "
                        "recherche (inclus dans --fast)")
    w.add_argument("--interval", type=float, default=None,
                   help="période (s) pendant un tour surveillé (défaut 0.25 ; 0.1 avec --fast)")
    w.add_argument("--idle-interval", type=float, default=None,
                   help="période (s) en combat quand aucun de vos tours n'est en cours "
                        "(défaut 0.5 ; 0.15 avec --fast)")
    w.add_argument("--lazy-interval", type=float, default=None,
                   help="période (s) hors combat (défaut 1.5 ; 1.0 avec --fast)")
    w.add_argument("--confirm", type=int, default=2,
                   help="lectures consécutives requises avant d'agir (défaut 2)")
    w.add_argument("--refresh", type=float, default=2.0,
                   help="période (s) de rafraîchissement de la liste des fenêtres (défaut 2)")
    w.add_argument("--auto-exit", type=float, default=0, metavar="SECONDES",
                   help="s'arrête (proprement) si aucune fenêtre Dofus n'est ouverte depuis ce délai "
                        "(défaut : 0 = jamais)")
    w.add_argument("--no-prefocus", dest="prefocus", action="store_false",
                   help="désactive la bascule anticipée sur le prochain de vos personnages")
    w.add_argument("--no-leader", dest="leader_focus", action="store_false",
                   help="ne remonte pas la fenêtre du chef de groupe en fin de combat")
    w.add_argument("--end-confirm", type=int, default=3,
                   help="balayages consécutifs sans combat avant de conclure à sa fin (défaut 3)")
    w.add_argument("--prepare-timeout", type=float, default=2.0,
                   help="durée max (s) d'attente de la mise à jour de la timeline (défaut 2)")

    ls = sub.add_parser("list", help="liste les fenêtres")
    ls.add_argument("--all", action="store_true", help="ignore le filtre, liste tout")
    ls.add_argument("--json", action="store_true", help="sortie JSON")

    fo = sub.add_parser("focus", help="active une fenêtre (numéro ou morceau de titre)")
    fo.add_argument("target")
    sub.add_parser("next", help="fenêtre suivante (cyclique)")
    sub.add_parser("prev", help="fenêtre précédente (cyclique)")

    cp = sub.add_parser("capture", help="capture des fenêtres en PNG")
    cp.add_argument("target", nargs="?", default="all", help="numéro de fenêtre, ou 'all'")
    cp.add_argument("-o", "--out", default="dofus-captures", help="dossier de sortie")

    an = sub.add_parser("analyze", help="analyse des captures PNG (sans KWin)")
    an.add_argument("images", nargs="+")
    return p


def main() -> int:
    args = build_parser().parse_args()

    if args.cmd == "watch":
        fast = args.fast
        if args.interval is None:
            args.interval = 0.1 if fast else 0.25
        if args.idle_interval is None:
            args.idle_interval = 0.15 if fast else 0.5
        if args.lazy_interval is None:
            args.lazy_interval = 1.0 if fast else 1.5
        args.full_search = args.full_search or fast
        args.timing = args.debug or fast

    if args.cmd == "analyze":
        try:
            return cmd_analyze(args.images)
        except SwitcherError as exc:
            print(f"Erreur : {exc}", file=sys.stderr)
            return 1

    if args.cmd == "capture" and args.target != "all" and not args.target.isdigit():
        print("Erreur : la cible de 'capture' est un numéro ou 'all'.", file=sys.stderr)
        return 2

    action = {"watch": "list", "capture": "list"}.get(args.cmd, args.cmd)
    cfg = {
        "action": action,
        "target": args.target if args.cmd == "focus" else "",
        "all": bool(getattr(args, "all", False)),
        "match": args.match,
        "title": bool(args.match_title),
        "exclude": args.exclude,
    }
    try:
        return asyncio.run(run_session(args, cfg))
    except SwitcherError as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nArrêt.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
