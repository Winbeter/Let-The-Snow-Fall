#!/usr/bin/env python3
"""
Snowfall - falling, piling, interactive desktop snow for Linux.

  * Snow falls from the top of every monitor and piles up at the bottom.
  * It lands on top of your windows (and on the panel / taskbar).
  * Shake or drag a window fast and its snow gets knocked off.
    Close or minimise it and the snow falls down.
  * Move the mouse through falling flakes to blow them around, and through
    snow piles to dig into them and throw snow.
  * It pauses and hides itself while a fullscreen app or game is focused.
  * Shove snow into snowballs, pick them up, stack three into a snowman.
  * Foxes and hares visit once the snow is deep; pet them with the cursor.

Window and cursor positions come from a small KWin script that this program
loads into KDE Plasma, which is Bazzite's default desktop. It works on both
Wayland and X11 sessions. On other desktops only the snow and the ground
pile work.

Click the tray icon (or run `snowfall --settings`) for the settings window.
"""

import argparse
import json
import math
import os
import random
import signal
import sys
import time

VERSION = "2.9"
APP_ID = "snowfall-overlay"
DBUS_SERVICE = "org.snowfall.Overlay"
DBUS_PATH = "/Overlay"
KWIN_PLUGIN = "snowfall-overlay"
TITLE_TAG = "SnowfallOverlay|"
IS_WIN = sys.platform == "win32"
if IS_WIN:
    CONFIG_PATH = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "snowfall.json")
else:
    CONFIG_PATH = os.path.join(
        os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "snowfall.json")

COL = 3            # width (px) of one snow column in a pile
INV_COL = 1.0 / COL
TILE = 64          # repaint tile size (px)
TSHIFT = 6         # log2(TILE)
BUCKET_SHIFT = 6   # x-bucket size for collision lookup (64 px)
PACK = 0.35        # how much depth a flake adds (area * PACK / COL)
SLOPE = 2.2        # max height difference between neighbour columns before avalanching
# the steepest slope snow holds varies a little from place to place
COHESION = 5.0    # packed snow can hold a steep step this tall at the edge of a flat shelf


def shelf_edge(d, b, ex, n, i, j, tol):
    """True if column i is the edge of a flat shelf (the two columns behind it,
    away from j, are about as high as i). Only such an edge can hold a steep
    step; on a slope or a narrow ridge snow slumps to its natural angle."""
    step = i - j
    h = d[i] - b[i]
    for m in (1, 2):
        k = i + step * m
        if k < 0 or k >= n or not ex[k] or abs((d[k] - b[k]) - h) > tol:
            return False
    return True
SLOPE_TAB = [SLOPE * (0.8 + 0.45 * ((math.sin(i * 12.9898) * 43758.5453) % 1.0)) for i in range(4096)]
EDGE_HOLD = 2.5    # how much snow a window edge column holds before it spills off
MAX_FLAKES = 4000     # new snowfall stops spawning above this
MAX_TOTAL = 9000      # hard limit incl. snow knocked/dug off piles

FL_DOCK, FL_FULLSCREEN, FL_ACTIVE, FL_COVERS = 1, 2, 4, 8

PRESETS = {"Light": 25, "Normal": 55, "Heavy": 110, "Blizzard": 220}

DEFAULTS = {
    "mode": "behind",        # behind = snow only on the wallpaper; front = over windows
    "amount": 55,            # flakes per second per 1920 px of screen width
    "speed": 1.0,            # fall speed multiplier
    "size": 1.0,             # flake size multiplier
    "wobble": 1.0,           # side-to-side flutter multiplier
    "wind": 0.0,             # steady wind, px/s
    "gusts": 1.0,            # gust strength multiplier
    "ground_depth": 70,      # max pile depth at the bottom of the screen, px
    "window_depth": 26,      # max pile depth on windows/panels, px
    "melt": 0.0,             # px per minute
    "shake": 1.0,            # how easily moving windows lose their snow
    "on_windows": True,
    "on_panels": True,
    "win_top": 0,            # landing surface offset on windows (+ = lower), px
    "win_side": 4,           # side margin on windows, px
    "win_corner": 10,        # rounded-corner radius on windows, px
    "panel_top": 8,          # same for panels / taskbars (floating panels sit inset)
    "panel_side": 8,
    "panel_corner": 14,
    "mouse_radius": 55,
    "mouse_strength": 1.0,
    "push_size": 1.0,          # size of the part of the cursor that touches snow (1 = the arrow)
    "push_strength": 1.0,      # how much snow one sweep moves
    "fps": 60,
    "pause_fullscreen": True,
    "pause_unfocused": False,  # freeze while another window is focused
    "parallax": 0.7,           # depth effect: far flakes smaller, slower, fainter
    "snowballs": True,         # push snow into balls, pick them up, build snowmen
    "animals": True,           # foxes and hares visit when the snow is deep
    "max_animals": 2,
    "animal_depth": 25,        # average ground depth (px) before animals show up
    "gore": True,              # plow / falling snowballs squash animals (red snow)
    "animal_play": True,       # animals play with snowmen and sometimes knock them over
    "igloos": True,            # one igloo per monitor once the snow is deep
    "igloo_depth": 30,         # average ground depth (px) before an igloo gets built
    "water": True,             # big pits in the ground snow fill with water
    "water_depth": 30,         # how deep a pit must be (px) before it fills
    "penguins": True,          # penguins live in igloos and swim in the water
    "polar_bears": True,       # rare polar bears that hunt the other animals
    "bear_chance": 8,          # % of animal visits that are a polar bear
}


# ---------------------------------------------------------------------------
# KWin script (runs inside KWin, reports windows + cursor over D-Bus)
# ---------------------------------------------------------------------------
KWIN_SCRIPT = r"""
// Snowfall helper: sends window geometry and cursor position to the
// snowfall overlay over D-Bus, and keeps the overlay windows positioned.
var SERVICE = "org.snowfall.Overlay";
var OBJPATH = "/Overlay";
var IFACE = "org.snowfall.Overlay";
var TAG = "SnowfallOverlay|";

function on(obj, name, fn) {
    try {
        if (obj && obj[name] && typeof obj[name].connect === "function") {
            obj[name].connect(fn);
            return true;
        }
    } catch (e) {}
    return false;
}

function allWindows() {
    try { if (workspace.stackingOrder) return workspace.stackingOrder; } catch (e) {}
    try { if (workspace.windowList) return workspace.windowList(); } catch (e) {}
    try { if (workspace.clientList) return workspace.clientList(); } catch (e) {}
    return [];
}

function isOverlay(w) {
    try { return ("" + w.caption).indexOf(TAG) === 0; } catch (e) { return false; }
}

function sameDesk(a, b) {
    if (a === b) return true;
    try { return a && b && a.id !== undefined && a.id === b.id; } catch (e) { return false; }
}

function onCurrentDesktop(w) {
    if (w.onAllDesktops) return true;
    var cur = workspace.currentDesktop;
    var ds = w.desktops;
    if (ds !== undefined && ds !== null && typeof ds !== "number") {
        if (ds.length === 0) return true;
        for (var i = 0; i < ds.length; i++) if (sameDesk(ds[i], cur)) return true;
        return false;
    }
    if (typeof w.desktop === "number") return w.desktop === -1 || w.desktop === cur;
    return true;
}

function onCurrentActivity(w) {
    var acts = w.activities, cur = workspace.currentActivity;
    if (!acts || acts.length === 0 || !cur) return true;
    for (var i = 0; i < acts.length; i++) if (acts[i] === cur) return true;
    return false;
}

function idOf(w) {
    var id = w.internalId;
    if (id === undefined || id === null) id = w.windowId;
    return "" + id;
}

function configure(w) {
    if (!isOverlay(w)) return;
    var p = ("" + w.caption).split("|");
    var x = parseInt(p[1]), y = parseInt(p[2]), wd = parseInt(p[3]), ht = parseInt(p[4]);
    var front = (p[5] === "front");
    try { w.skipTaskbar = true; } catch (e) {}
    try { w.skipPager = true; } catch (e) {}
    try { w.skipSwitcher = true; } catch (e) {}
    try { w.onAllDesktops = true; } catch (e) {}
    try { w.keepAbove = front; } catch (e) {}
    try { w.keepBelow = !front; } catch (e) {}
    try {
        var g = w.frameGeometry;
        if (!g || g.x !== x || g.y !== y || g.width !== wd || g.height !== ht)
            w.frameGeometry = {x: x, y: y, width: wd, height: ht};
    } catch (e) {}
}

function snapshot() {
    var out = [];
    fsActive = false;
    try { if (workspace.showingDesktop) return out; } catch (e) {}
    var list = allWindows();
    var act = workspace.activeWindow;
    if (act === undefined) act = workspace.activeClient;
    var actId = act ? idOf(act) : null;
    fsActive = false;
    for (var i = 0; i < list.length; i++) {
        var w = list[i];
        try {
            if (!w || w.deleted) continue;
            if (isOverlay(w)) { configure(w); continue; }
            if (w.minimized || w.desktopWindow || w.hidden === true) continue;
            var dock = !!w.dock;
            if (!(w.normalWindow || w.dialog || w.utility || dock)) continue;
            if (!onCurrentDesktop(w) || !onCurrentActivity(w)) continue;
            var g = w.frameGeometry;
            if (!g || g.width < 30 || g.height < 8) continue;
            var isAct = (w === act) || w.active === true || (actId !== null && idOf(w) === actId);
            var cov = false;
            try {
                var sg = w.output ? w.output.geometry : null;
                cov = !!sg && g.x <= sg.x && g.y <= sg.y &&
                      g.x + g.width >= sg.x + sg.width && g.y + g.height >= sg.y + sg.height;
            } catch (e) {}
            if (isAct && !dock && (w.fullScreen || cov)) fsActive = true;
            var fl = (dock ? 1 : 0) | (w.fullScreen ? 2 : 0) | (isAct ? 4 : 0) | (cov ? 8 : 0);
            out.push([idOf(w), Math.round(g.x), Math.round(g.y),
                      Math.round(g.width), Math.round(g.height), fl]);
        } catch (e) {}
    }
    return out;
}

var dirty = true, lastWin = "", lastX = null, lastY = null, ticks = 0, fsActive = false;

function flush() {
    ticks++;
    var msg = {}, any = false;
    var beat = (ticks % 60) === 0;
    if (dirty || beat) {
        dirty = false;
        var s = snapshot();
        var js = JSON.stringify(s);
        if (js !== lastWin || beat) { lastWin = js; msg.w = s; any = true; }
    }
    var c = workspace.cursorPos;
    // no cursor traffic while a fullscreen app/game is focused (snowfall is paused then)
    if (c && !fsActive && (c.x !== lastX || c.y !== lastY)) {
        lastX = c.x; lastY = c.y;
        msg.c = [c.x, c.y]; any = true;
    }
    if (any) callDBus(SERVICE, OBJPATH, IFACE, "Update", JSON.stringify(msg));
}

var timer = null;
try {
    timer = new QTimer();
    timer.interval = 16;
    timer.singleShot = false;
    timer.timeout.connect(flush);
    timer.start();
} catch (e) { timer = null; }

function markDirty() { dirty = true; if (!timer) flush(); }
if (!timer) on(workspace, "cursorPosChanged", flush);

var WINDOW_SIGNALS = ["frameGeometryChanged", "geometryChanged", "minimizedChanged",
    "fullScreenChanged", "desktopsChanged", "desktopChanged", "activitiesChanged",
    "keepAboveChanged", "keepBelowChanged"];

function hook(w) {
    if (!w) return;
    if (isOverlay(w)) configure(w);
    on(w, "captionChanged", function () { if (isOverlay(w)) configure(w); markDirty(); });
    for (var i = 0; i < WINDOW_SIGNALS.length; i++) on(w, WINDOW_SIGNALS[i], markDirty);
}

var initial = allWindows();
for (var i = 0; i < initial.length; i++) hook(initial[i]);

if (!on(workspace, "windowAdded", function (w) { hook(w); markDirty(); }))
    on(workspace, "clientAdded", function (w) { hook(w); markDirty(); });
var WS_SIGNALS = ["windowRemoved", "clientRemoved", "windowActivated", "clientActivated",
    "clientMinimized", "clientUnminimized", "currentDesktopChanged", "currentActivityChanged",
    "showingDesktopChanged", "stackingOrderChanged", "screensChanged",
    "virtualScreenGeometryChanged", "numberScreensChanged"];
for (var j = 0; j < WS_SIGNALS.length; j++) on(workspace, WS_SIGNALS[j], markDirty);
flush();
"""


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
class Cfg:
    """Plain attribute bag for the settings (keys of DEFAULTS)."""

    def __init__(self, data):
        self.__dict__.update(data)

    def as_dict(self):
        return {k: getattr(self, k) for k in DEFAULTS}


def load_settings():
    s = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    if "intensity" in data and "amount" not in data:      # settings from version 1
        v = data["intensity"]
        data["amount"] = PRESETS.get(str(v).capitalize(), v if isinstance(v, (int, float)) else 55)
    for k, dv in DEFAULTS.items():
        if k in data:
            try:
                s[k] = type(dv)(data[k])
            except (TypeError, ValueError):
                pass
    return s


def save_settings(d):
    try:
        os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(d, fh, indent=2)
        os.replace(tmp, CONFIG_PATH)
    except OSError:
        pass


def parse_args(argv):
    ap = argparse.ArgumentParser(
        description="Falling, piling, interactive desktop snow. Most settings are in the "
                    "Settings window (tray icon, or run `snowfall --settings`).")
    ap.add_argument("--quit", action="store_true", help="close the running snowfall")
    ap.add_argument("--make-shortcuts", choices=["autostart", "no-autostart"],
                    help=argparse.SUPPRESS)   # used by the Windows installer
    ap.add_argument("--settings", action="store_true",
                    help="open the settings window (also works while snowfall is already running)")
    ap.add_argument("--mode", choices=["behind", "front"],
                    help="behind: snow only shows on the wallpaper; front: over your windows")
    ap.add_argument("--amount", type=float, help="flakes per second per 1920px of screen width")
    ap.add_argument("--fps", type=int, help="frame rate")
    ap.add_argument("--reset", action="store_true", help="reset all settings to defaults")
    ap.add_argument("--no-kwin", action="store_true", help="don't load the KWin helper script")
    ap.add_argument("--no-tray", action="store_true", help="no system tray icon")
    ap.add_argument("--verbose", "-v", action="store_true")
    ap.add_argument("--version", action="version", version=f"Snowfall {VERSION}")
    args = ap.parse_args(argv)
    data = dict(DEFAULTS) if args.reset else load_settings()
    if args.reset:
        save_settings(data)
    for k in ("mode", "amount", "fps"):
        v = getattr(args, k)
        if v is not None:
            data[k] = v
    return args, Cfg(data)


def is_kde():
    desk = os.environ.get("XDG_CURRENT_DESKTOP", "") + ":" + os.environ.get("DESKTOP_SESSION", "")
    return "KDE" in desk.upper() or "PLASMA" in desk.upper() or bool(os.environ.get("KDE_FULL_SESSION"))


def choose_platform():
    """KDE: use the native platform (KWin script positions the windows).
    Other Wayland desktops: use XWayland, because only X11 lets a normal
    app keep a window above or below everything else."""
    if "QT_QPA_PLATFORM" in os.environ:
        return
    wayland = bool(os.environ.get("WAYLAND_DISPLAY")) or os.environ.get("XDG_SESSION_TYPE") == "wayland"
    if wayland and not is_kde() and os.environ.get("DISPLAY"):
        os.environ["QT_QPA_PLATFORM"] = "xcb"


from PySide6.QtCore import QObject, QPointF, QRect, QRectF, Qt, QTimer, Slot, ClassInfo
from PySide6.QtGui import (QAction, QActionGroup, QBrush, QColor, QCursor, QFont, QIcon, QImage,
                           QRegion,
                           QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QPolygonF,
                           QRadialGradient, QGuiApplication)
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QFormLayout,
                               QHBoxLayout, QLabel, QMenu, QPushButton, QSlider,
                               QSystemTrayIcon, QTabWidget, QVBoxLayout, QWidget)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
try:
    from PySide6.QtDBus import QDBusConnection, QDBusInterface, QDBusMessage
    HAVE_DBUS = not IS_WIN
except ImportError:          # not every platform's Qt build ships QtDBus
    HAVE_DBUS = False


def log(*a):
    if VERBOSE:
        print("[snowfall]", *a, file=sys.stderr, flush=True)


VERBOSE = False


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------
class Flake:
    __slots__ = ("x", "y", "vx", "vy", "r", "vol", "phase", "wob", "term", "chunk", "spr",
                 "fq", "k")


class Pile:
    """A strip of snow columns resting on a surface.
    (x0, y) is the left end of the surface. base[i] lowers column i's surface
    (used for the top offset and rounded corners); snow grows upward (-y)."""
    __slots__ = ("x0", "y", "n", "depth", "base", "bmax", "exposed", "ground", "cap", "path",
                 "maxd", "t", "w", "h", "flags", "dlo", "dhi", "vx", "vy", "lo", "hi", "top",
                 "stain", "stained", "slide", "active", "shade", "packed")

    def __init__(self, x0, y, width, ground, cap):
        self.x0 = x0
        self.y = y
        self.n = max(1, int(width // COL))
        self.depth = [0.0] * self.n
        self.stain = [0.0] * self.n     # 0..1 blood stain per column; never fades
        self.packed = [0.0] * self.n    # 0..1 how packed (pushed) the snow is; packed snow holds steep walls
        self.stained = False
        self.slide = 0.0                # sideways slide of the snow relative to the window, px/s
        self.active = set()             # columns whose snow is still slumping into place
        self.shade = None               # cached shadow shapes for slopes facing away from the light
        self.base = [0.0] * self.n
        self.bmax = 0.0
        self.top = 0.0
        self.lo, self.hi = 0, self.n
        self.exposed = [True] * self.n
        self.ground = ground
        self.cap = cap
        self.path = None
        self.maxd = 0.0
        self.t = 0.0
        self.w = width
        self.h = 0
        self.flags = 0
        self.dlo = None
        self.dhi = None
        self.vx = 0.0
        self.vy = 0.0

    def touch(self, lo, hi=None):
        if hi is None:
            hi = lo
        if self.dlo is None or lo < self.dlo:
            self.dlo = lo
        if self.dhi is None or hi > self.dhi:
            self.dhi = hi
        self.path = None

    def total(self):
        return sum(self.depth)

    def build_path(self):
        """Smoothed outline of the pile in local coords (x from 0, flat surface at y = 0)."""
        d, b, ex, n = self.depth, self.base, self.exposed, self.n
        path = QPainterPath()
        maxd = 0.0
        i = 0
        while i < n:
            if not ex[i] or d[i] < 0.25:
                i += 1
                continue
            j = i
            while j < n and ex[j] and d[j] >= 0.25:
                j += 1
            pts = [QPointF(i * COL, b[i] + 1.0)]
            for k in range(i, j):
                a = d[k - 1] if k > i else d[k] * 0.6
                c = d[k + 1] if k + 1 < j else d[k] * 0.6
                h = (a + 2 * d[k] + c) * 0.25
                if h > maxd:
                    maxd = h
                pts.append(QPointF(k * COL + COL * 0.5, b[k] - h))
            pts.append(QPointF(j * COL, b[j - 1] + 1.0))
            for k in range(j - 1, i - 1, -1):
                pts.append(QPointF(k * COL + COL * 0.5, b[k] + 1.0))
            path.addPolygon(QPolygonF(pts))
            path.closeSubpath()
            i = j
        self.maxd = maxd
        self.path = path
        self._build_shade()
        return path

    def _build_shade(self):
        """Soft blue shadow bands on slopes facing away from the light (upper left)."""
        d, b, ex, n = self.depth, self.base, self.exposed, self.n
        h = [None] * n
        for k in range(n):
            if ex[k] and d[k] >= 0.25:
                a = d[k - 1] if k > 0 else d[k]
                c = d[k + 1] if k + 1 < n else d[k]
                h[k] = (a + 2 * d[k] + c) * 0.25
        slope = [0.0] * n
        for k in range(1, n - 1):
            if h[k] is not None and h[k - 1] is not None and h[k + 1] is not None:
                slope[k] = (h[k - 1] - h[k + 1]) / (2.0 * COL)
        out = []
        for level in (0.3, 0.75):
            path = QPainterPath()
            k = 0
            while k < n:
                if slope[k] < level:
                    k += 1
                    continue
                j = k
                while j < n and slope[j] >= level:
                    j += 1
                top, bot = [], []
                for m in range(k, j):
                    x = m * COL + COL * 0.5
                    y = b[m] - h[m]
                    top.append(QPointF(x, y))
                    bot.append(QPointF(x, y + min(h[m], 2.0 + 7.0 * min(1.0, slope[m]))))
                if len(top) >= 2:
                    path.addPolygon(QPolygonF(top + bot[::-1]))
                    path.closeSubpath()
                k = j
            out.append(path)
        self.shade = out


class Plow:
    """A 2D wheel loader with a big box plow that drives left to right along a
    pile, scooping the snow into a heap in front of its blade."""
    LENGTH = 250.0   # unscaled size, blade front to rear bumper
    HEIGHT = 145.0   # incl. the beacon glow
    BLADE_H = 46.0

    YELLOW = QColor(236, 172, 32)
    YELLOW_D = QColor(196, 132, 18)
    DARK = QColor(38, 40, 46)
    GLASS = QColor(70, 96, 120)

    def __init__(self, pile, scale, speed, offscreen):
        self.pile = pile
        self.s = scale
        self.speed = speed
        self.offscreen = offscreen
        self.carry = 0.0
        self.dist = 0.0
        # the ground plow drives in from off-screen; window plows fade in at the left end
        self.rel = -6.0 if offscreen else min(pile.n * COL * 0.5, 70 * scale)
        self.alpha = 1.0 if offscreen else 0.0

    def heap_h(self):
        return min(self.BLADE_H * self.s * 1.25, math.sqrt(self.carry * COL) * 0.55)

    def heap_w(self):
        return self.heap_h() * 1.7 + 4

    def paint(self, g, x, y, t):
        s = self.s
        g.save()
        g.setOpacity(self.alpha)
        g.translate(x, y)
        g.setPen(Qt.NoPen)

        # heap of snow being pushed in front of the blade
        hh = self.heap_h()
        if hh > 1:
            hw = self.heap_w()
            path = QPainterPath()
            path.moveTo(-2, 1)
            path.lineTo(-2, -hh * 1.05)
            path.cubicTo(hw * 0.25, -hh * 1.15, hw * 0.75, -hh * 0.55, hw, 1)
            path.closeSubpath()
            grad = QLinearGradient(0, -hh, 0, 0)
            grad.setColorAt(0, QColor(255, 255, 255))
            grad.setColorAt(1, QColor(212, 224, 244))
            g.setBrush(grad)
            g.drawPath(path)

        g.scale(s, s)
        # wheels (drawn first, body overlaps the top of them)
        for wx in (-205.0, -112.0):
            g.setBrush(self.DARK)
            g.drawEllipse(QPointF(wx, -27), 27, 27)
            g.setBrush(QColor(60, 62, 68))
            g.drawEllipse(QPointF(wx, -27), 19, 19)
            g.setBrush(self.YELLOW_D)
            g.drawEllipse(QPointF(wx, -27), 11, 11)
            # tread lugs rotate as it drives
            g.setPen(QPen(QColor(20, 20, 24), 3))
            ang = self.dist / (27 * s)
            for k in range(8):
                a = ang + k * math.pi / 4
                g.drawLine(QPointF(wx + math.cos(a) * 21, -27 + math.sin(a) * 21),
                           QPointF(wx + math.cos(a) * 26, -27 + math.sin(a) * 26))
            g.setPen(Qt.NoPen)

        # rear body / engine hood
        body = QPainterPath()
        body.moveTo(-246, -30)
        body.lineTo(-246, -62)
        body.lineTo(-232, -70)
        body.lineTo(-168, -70)
        body.lineTo(-160, -42)
        body.lineTo(-88, -42)
        body.lineTo(-80, -30)
        body.closeSubpath()
        g.setBrush(self.YELLOW)
        g.drawPath(body)
        g.setBrush(self.YELLOW_D)
        g.drawRect(QRectF(-246, -38, 166, 8))
        # exhaust pipe
        g.setBrush(self.DARK)
        g.drawRect(QRectF(-226, -84, 5, 15))

        # cab
        cab = QPainterPath()
        cab.moveTo(-172, -66)
        cab.lineTo(-168, -110)
        cab.lineTo(-118, -110)
        cab.lineTo(-110, -66)
        cab.closeSubpath()
        g.setBrush(self.DARK)
        g.drawPath(cab)
        win = QPainterPath()
        win.moveTo(-163, -72)
        win.lineTo(-160, -103)
        win.lineTo(-123, -103)
        win.lineTo(-117, -72)
        win.closeSubpath()
        g.setBrush(self.GLASS)
        g.drawPath(win)
        g.setBrush(QColor(255, 255, 255, 50))
        g.drawRect(QRectF(-158, -101, 8, 26))
        g.setBrush(self.DARK)
        g.drawRect(QRectF(-142, -105, 3, 33))          # door frame
        g.drawRect(QRectF(-176, -114, 64, 6))          # roof
        # flashing beacon
        on = math.sin(t * 11.0) > 0
        g.setBrush(QColor(255, 140, 20) if on else QColor(150, 80, 20))
        g.drawRoundedRect(QRectF(-150, -122, 12, 9), 3, 3)
        if on:
            glow = QRadialGradient(QPointF(-144, -118), 22)
            glow.setColorAt(0, QColor(255, 160, 40, 110))
            glow.setColorAt(1, QColor(255, 160, 40, 0))
            g.setBrush(glow)
            g.drawEllipse(QPointF(-144, -118), 22, 22)

        # lift arm from the front frame to the blade
        arm = QPainterPath()
        arm.moveTo(-104, -62)
        arm.lineTo(-90, -74)
        arm.lineTo(-52, -44)
        arm.lineTo(-58, -34)
        arm.closeSubpath()
        g.setBrush(self.YELLOW)
        g.drawPath(arm)
        g.setBrush(QColor(150, 150, 156))
        g.drawRect(QRectF(-96, -56, 40, 5))           # hydraulic ram

        # box plow (side plate) with a dark cutting edge
        blade = QPainterPath()
        blade.moveTo(-74, -4)
        blade.lineTo(-78, -40)
        blade.lineTo(-62, -48)
        blade.lineTo(-4, -48)
        blade.lineTo(2, -40)
        blade.lineTo(2, -4)
        blade.closeSubpath()
        g.setBrush(self.YELLOW)
        g.drawPath(blade)
        g.setBrush(self.YELLOW_D)
        g.drawRect(QRectF(-72, -24, 72, 4))
        g.setBrush(self.DARK)
        g.drawRect(QRectF(-74, -5, 77, 5))
        # snow caked on the blade
        g.setBrush(QColor(245, 249, 255, 230))
        g.drawRoundedRect(QRectF(-60, -51, 50, 5), 2, 2)
        g.restore()


# ---------------------------------------------------------------------------
# Snowballs, snowmen and animals
# ---------------------------------------------------------------------------
BALL_MAX_R = 60.0
BALL_MIN_R = 5.0
MAX_BALLS = 14
MAX_SNOWMEN = 8
GRAVITY = 1500.0


def _heart_path(size):
    s = size
    p = QPainterPath()
    p.moveTo(0, s * 0.35)
    p.cubicTo(-s * 1.1, -s * 0.35, -s * 0.45, -s * 1.05, 0, -s * 0.45)
    p.cubicTo(s * 0.45, -s * 1.05, s * 1.1, -s * 0.35, 0, s * 0.35)
    return p


class Ball:
    __slots__ = ("x", "y", "r", "vx", "vy", "ang", "sup", "rel", "held", "gx", "gy", "air",
                 "thrown", "safe", "fresh")

    def __init__(self, x, y, r):
        self.x, self.y, self.r = x, y, r
        self.vx = self.vy = 0.0
        self.ang = random.random() * 6.28
        self.sup = None          # None (in the air), a Pile, or another Ball
        self.rel = 0.0           # x offset relative to whatever supports it
        self.held = False
        self.gx = self.gy = 0.0
        self.air = 0.0
        self.thrown = 0.0        # speed it was let go at (a throw smashes on landing)
        self.safe = 0.0          # seconds during which it can't squash animals
        self.fresh = 0.0         # seconds during which it won't stack on another ball

    def add_snow(self, amount):
        """Grow by `amount` of pile snow (depth x columns)."""
        a = math.pi * self.r * self.r + amount * COL
        self.r = min(BALL_MAX_R, math.sqrt(a / math.pi))

    def volume(self):
        return math.pi * self.r * self.r / COL

    def bbox(self):
        r = self.r + 6
        return (self.x - r, self.y - r, self.x + r, self.y + r + 6)

    def hit(self, x, y):
        return (x - self.x) ** 2 + (y - self.y) ** 2 <= (self.r + 5) ** 2


class Snowman:
    """Three stacked balls. (x, y) is the point it stands on."""
    __slots__ = ("x", "y", "radii", "vx", "vy", "sup", "rel", "held", "gx", "gy",
                 "face", "hat", "scarf", "air", "born", "shake")
    HATS = [QColor(28, 28, 34), QColor(150, 30, 40), QColor(40, 70, 140), None]
    SCARVES = [QColor(210, 40, 50), QColor(40, 120, 200), QColor(40, 150, 80),
               QColor(240, 170, 30), None]

    def __init__(self, x, y, radii):
        self.x, self.y = x, y
        self.radii = radii
        self.vx = self.vy = 0.0
        self.sup = None
        self.rel = 0.0
        self.held = False
        self.gx = self.gy = 0.0
        self.face = random.choice((-1, 1))
        self.hat = random.choice(self.HATS)
        self.scarf = random.choice(self.SCARVES)
        self.air = 0.0
        self.born = 0.0
        self.shake = 0.0         # wobble (degrees) when something bumps it

    def centers(self):
        r0, r1, r2 = self.radii
        c0 = self.y - r0 * 0.95
        c1 = c0 - r0 * 0.8 - r1 * 0.8
        c2 = c1 - r1 * 0.8 - r2 * 0.8
        return c0, c1, c2

    def bbox(self):
        r0, r1, r2 = self.radii
        c2 = self.centers()[2]
        top = c2 - r2 - (r2 * 1.3 if self.hat is not None else 0) - 6
        w = max(r0, r1 * 2.3, r2 * 1.8) + 8
        return (self.x - w, top, self.x + w, self.y + 6)

    def hit(self, x, y):
        r0, r1, r2 = self.radii
        for c, r in zip(self.centers(), self.radii):
            if (x - self.x) ** 2 + (y - c) ** 2 <= (r + 5) ** 2:
                return True
        return False


ANIMAL_KINDS = {
    "fox": dict(body=QColor(214, 112, 44), belly=QColor(250, 246, 240), legs=QColor(62, 42, 36),
                ear=QColor(70, 46, 38), line=QColor(150, 72, 30), tip=QColor(252, 250, 246),
                eye=QColor(30, 22, 20), speed=125.0, hare=False, scale=1.0),
    "arctic": dict(body=QColor(244, 247, 252), belly=QColor(255, 255, 255), legs=QColor(226, 231, 240),
                   ear=QColor(228, 232, 241), line=QColor(160, 174, 196), tip=QColor(255, 255, 255),
                   eye=QColor(34, 32, 40), speed=115.0, hare=False, scale=0.92),
    "hare": dict(body=QColor(242, 244, 248), belly=QColor(255, 255, 255), legs=QColor(232, 235, 242),
                 ear=QColor(64, 56, 56), line=QColor(160, 170, 192), tip=QColor(255, 255, 255),
                 eye=QColor(40, 30, 30), speed=150.0, hare=True, scale=0.85),
    "bear": dict(body=QColor(244, 241, 230), belly=QColor(248, 246, 238), legs=QColor(234, 230, 218),
                 ear=QColor(232, 228, 216), line=QColor(168, 160, 142), tip=QColor(244, 241, 230),
                 eye=QColor(24, 22, 20), speed=85.0, hare=False, scale=1.75, bear=True),
    "penguin": dict(body=QColor(30, 32, 40), belly=QColor(250, 250, 252), legs=QColor(246, 150, 40),
                    ear=QColor(30, 32, 40), line=QColor(18, 18, 24), tip=QColor(30, 32, 40),
                    eye=QColor(20, 20, 24), speed=50.0, hare=False, scale=1.25, penguin=True),
}


class Animal:
    def __init__(self, kind, ground, screen, from_left):
        sx, sy, sw, sh = screen
        self.kind = kind
        self.c = ANIMAL_KINDS[kind]
        self.s = self.c["scale"] * (0.9 + random.random() * 0.2)
        self.g = ground
        self.screen = screen
        self.dir = 1 if from_left else -1
        self.x = sx - 80 if from_left else sx + sw + 80
        self.y = ground.y
        self.state = "wander"
        self.target = sx + sw * (0.15 + 0.7 * random.random())
        self.timer = 0.0
        self.phase = random.random() * 6.28
        self.jy = 0.0
        self.vjy = 0.0
        self.pet = 0.0
        self.pet_idle = 9.0
        self.heart_t = 0.0
        self.life = 70 + random.random() * 100
        self.notice = 0.0
        self.wag = 0.0
        self.blink = 2 + random.random() * 3
        self.curious_t = 0.0
        self.sit = False
        self.moving = False
        self.speed = self.c["speed"]
        self.step_acc = 0.0
        self.hop_u = 0.0
        self.gone = False
        self.happy = 0.0
        self.squash_t = None     # set when something lands on / runs over it
        self.play_m = None       # the snowman it's playing with
        self.play_cd = 4 + random.random() * 8   # seconds until it may go and play
        self.play_pose = "sniff"
        self.pose_t = 0.0
        self.will_wreck = False
        self.bear = bool(self.c.get("bear"))
        self.penguin = bool(self.c.get("penguin"))
        self.prey = None         # polar bears: the animal being hunted
        self.home = None         # penguins: their igloo
        self.swimming = False
        self.dive = 0.0
        self.swim_left = 0.0
        if self.bear:
            self.life = 50 + random.random() * 40
        if self.penguin:
            self.life = 1e9

    # -- geometry -----------------------------------------------------------
    def bbox(self):
        s = self.s
        return (self.x - 70 * s, self.y - 80 * s, self.x + 70 * s, self.y + 6)

    def hit(self, x, y):
        s = self.s
        return (self.x - 34 * s <= x <= self.x + 34 * s and
                self.y - 52 * s <= y <= self.y + 2)

    def head_pos(self):
        s = self.s
        if self.bear:
            return self.x + self.dir * 34 * s, self.y - 34 * s
        if self.penguin:
            if self.swimming:
                return self.x + self.dir * 14 * s, self.y - 14 * s
            return self.x + self.dir * 3 * s, self.y - 40 * s
        if self.sit:
            return self.x + self.dir * 16 * s, self.y - 50 * s
        return self.x + self.dir * 30 * s, self.y - 40 * s

    # -- behaviour ----------------------------------------------------------
    def go(self, state, timer=0.0):
        self.state = state
        self.timer = timer

    def new_target(self):
        sx, sy, sw, sh = self.screen
        self.target = sx + sw * (0.06 + 0.88 * random.random())
        self.go("wander")

    def scare(self, from_x):
        if self.state in ("leave",):
            return
        self.dir = 1 if self.x >= from_x else -1
        self.notice = 0.8
        self.sit = False
        self.go("scared", 1.4 + random.random() * 0.8)

    def boop(self, fun):
        self.notice = 0.0
        if self.jy == 0.0:
            self.vjy = -420.0
        self.happy = 1.2
        hx, hy = self.head_pos()
        for _ in range(5):
            fun.add_heart(hx + (random.random() - 0.5) * 30, hy - 6, big=True)
        if self.state not in ("scared", "leave"):
            self.sit = False
            self.go("idle", 1.2)

    def t_swim(self):
        self.phase += 0.0
        return self.phase

    def update(self, fun, dt, cur):
        w = fun.world
        sx, sy, sw, sh = self.screen
        if self.squash_t is not None:
            self.squash_t -= dt
            if self.squash_t <= 0:
                fun.splat_animal(self)
                self.gone = True
            return
        self.timer -= dt
        self.notice = max(0.0, self.notice - dt)
        self.happy = max(0.0, self.happy - dt)
        self.blink -= dt
        if self.blink < -0.14:
            self.blink = 2 + random.random() * 4

        # -- cursor reactions
        if cur is not None and self.state not in ("leave",):
            cx, cy, cspeed = cur
            over = self.hit(cx, cy)
            dist = math.hypot(cx - self.x, cy - (self.y - 25 * self.s))
            if over and 12 < cspeed < 1000:
                self.pet += dt
                self.pet_idle = 0.0
            else:
                self.pet_idle += dt
                if self.pet_idle > 0.6:
                    self.pet = max(0.0, self.pet - dt)
            if self.pet > 0.4 and self.state != "petted" and self.state != "scared":
                self.sit = True
                self.dir = 1 if cx >= self.x else -1
                self.go("petted")
            if dist < 150 and cspeed > 1500 and self.state != "petted" and not self.bear:
                self.scare(cx)
            elif (self.state in ("wander", "idle", "sniff") and dist < 300 and cspeed < 110
                  and not over):
                self.curious_t += dt
                if self.curious_t > 0.9:
                    self.curious_t = 0.0
                    self.notice = 0.6
                    self.go("curious", 7.0)
            elif cspeed >= 110:
                self.curious_t = 0.0
        else:
            self.pet_idle += dt

        self.life -= dt
        if self.bear and self.state not in ("petted", "leave", "scared", "hunt"):
            prey = fun.prey_for(self)
            if prey is not None:
                self.prey = prey
                self.sit = False
                self.notice = 0.6
                self.go("hunt", 8.0)
        if self.life < 0 and self.state not in ("leave", "petted"):
            self.dir = -1 if self.x - sx < sx + sw - self.x else 1
            self.sit = False
            self.go("leave")

        # -- states
        st = self.state
        spd = 0.0
        self.play_cd -= dt
        if st == "wander":
            self.sit = False
            if self.penguin and (abs(self.target - self.x) < 8 or self.timer < -4):
                self.go("to_water")
            elif abs(self.target - self.x) < 8:
                r = random.random()
                m = fun.snowman_to_play_with(self)
                if m is not None and random.random() < 0.45:
                    self.play_m = m
                    self.go("to_snowman", 12.0)
                elif (self.kind in ("fox", "arctic") and r < 0.22
                      and w.ground_depth_at(self.g, self.x) > 12):
                    self.vjy = -470.0
                    self.go("pounce")
                elif r < 0.5:
                    self.go("sniff", 1.0 + random.random() * 1.2)
                else:
                    self.go("idle", 1.5 + random.random() * 3.5)
            else:
                self.dir = 1 if self.target > self.x else -1
                spd = self.speed
        elif st == "hunt":
            p = self.prey
            if (p is None or p.gone or p.squash_t is not None or p not in fun.animals
                    or p.g is not self.g or p.swimming or self.timer <= 0):
                self.prey = None
                self.new_target()
            else:
                self.dir = 1 if p.x > self.x else -1
                spd = 300.0
                if abs(p.x - self.x) < 36 * self.s and abs(p.y - self.y) < 40 * self.s:
                    fun.bear_kill(self, p)
                    self.prey = None
                    self.go("idle", 2.0 + random.random() * 2)
                elif p.state not in ("scared", "leave", "petted"):
                    p.scare(self.x)
        elif st == "to_water":
            spans = w.water_spans(self.g)
            if not spans or not fun.cfg.penguins:
                self.go("to_home")
            else:
                x0, x1, wy = min(spans, key=lambda sp: abs((sp[0] + sp[1]) / 2 - self.x))
                if x0 + 8 < self.x < x1 - 8 and self.swimming:
                    self.swim_left = 18 + random.random() * 30
                    fun.splash(self.x, wy, 10, 0.6)
                    self.go("swim", 1.0)
                else:
                    goal = min(max(self.x, x0 + 20), x1 - 20)
                    self.dir = 1 if goal > self.x else -1
                    spd = self.speed
                    if abs(goal - self.x) < 4:
                        self.x += self.dir * 6
        elif st == "swim":
            spans = [sp for sp in w.water_spans(self.g) if sp[0] - 4 <= self.x <= sp[1] + 4]
            self.swim_left -= dt
            if not spans or not fun.cfg.penguins or self.swim_left <= 0:
                self.dive = 0.0
                self.go("to_home")
            else:
                x0, x1, wy = spans[0]
                spd = 115.0
                if self.x < x0 + 14:
                    self.dir = 1
                elif self.x > x1 - 14:
                    self.dir = -1
                elif random.random() < 0.004:
                    self.dir = -self.dir
                self.dive = (0.5 - 0.5 * math.cos(self.t_swim() * 1.3)) * 16
                if self.timer <= 0 and self.jy == 0.0:
                    self.timer = 2.5 + random.random() * 4
                    if random.random() < 0.35:            # porpoise out of the water
                        self.vjy = -420.0
                        self.dive = 0.0
                        fun.splash(self.x, wy, 8, 0.8)
        elif st == "to_home":
            home = self.home
            if home is None or home.gone:
                self.dir = -1 if self.x - sx < sx + sw - self.x else 1
                self.go("leave")
            else:
                door = home.x + home.dir * home.R * 1.15
                self.dir = 1 if door > self.x else -1
                spd = self.speed
                if abs(door - self.x) < 6:
                    home.inside += 1                       # back inside the igloo
                    self.gone = True
        elif st in ("to_snowman", "play", "wreck"):
            m = self.play_m
            if (m is None or m not in fun.snowmen or m.held or m.sup is not self.g
                    or not fun.cfg.animal_play):
                self.play_m = None
                self.new_target()
            elif st == "to_snowman":
                side = 1 if self.x >= m.x else -1
                goal = m.x + side * (m.radii[0] + 26 * self.s)
                if abs(goal - self.x) < 6 or self.timer <= 0:
                    self.dir = 1 if m.x > self.x else -1
                    self.sit = False
                    kind = self.kind
                    chance = 0.35 if kind == "fox" else (0.3 if kind == "arctic" else 0.15)
                    self.will_wreck = random.random() < chance
                    self.pose_t = 0.0
                    self.go("play", 3.5 + random.random() * 4.0)
                else:
                    self.dir = 1 if goal > self.x else -1
                    spd = self.speed * 0.9
            elif st == "play":
                self.dir = 1 if m.x > self.x else -1
                self.pose_t -= dt
                if self.pose_t <= 0:
                    poses = ["sniff", "hop", "paw", "sit"] if not self.c["hare"] else ["sniff", "hop", "sit"]
                    self.play_pose = random.choice(poses)
                    self.pose_t = 0.6 + random.random() * 0.7
                    self.sit = self.play_pose == "sit"
                    if self.play_pose == "hop" and self.jy == 0.0:
                        self.vjy = -280.0 if not self.c["hare"] else -320.0
                        m.shake = max(m.shake, 2.0)
                    elif self.play_pose == "paw":
                        m.shake = max(m.shake, 5.0)
                        fun.footprint(self.g, self.x + self.dir * 20 * self.s)
                    if random.random() < 0.2:
                        hx, hy = self.head_pos()
                        fun.add_heart(hx, hy - 8)
                if self.play_pose == "sit":
                    self.wag += dt * 10
                if self.timer <= 0:
                    self.play_cd = 15 + random.random() * 20
                    if self.will_wreck:
                        self.sit = False
                        if self.jy == 0.0:
                            self.vjy = -400.0
                        self.go("wreck", 0.35)
                    else:
                        self.play_m = None
                        self.new_target()
            elif st == "wreck":
                # leap at the snowman
                self.dir = 1 if m.x > self.x else -1
                spd = 220.0
                if self.timer <= 0.1:
                    fun.animal_wrecks(self, m)
                    self.play_m = None
                    self.go("idle", 1.2 + random.random())
        elif st in ("idle", "sniff"):
            if st == "idle" and self.timer < 1.2 and not self.c["hare"]:
                self.sit = True
            if self.timer <= 0:
                self.new_target()
        elif st == "pounce":
            self.sit = False
            spd = 150.0
            if self.jy >= 0.0 and self.vjy >= 0.0 and self.timer < -0.15:
                fun.snow_dive(self)
                self.go("dive", 0.7)
        elif st == "dive":
            if self.timer <= 0:
                self.go("idle", 1.0 + random.random())
        elif st == "curious":
            if cur is None or self.timer <= 0:
                self.new_target()
            else:
                cx = cur[0]
                gap = cx - self.x
                if abs(gap) > 420:
                    self.new_target()
                elif abs(gap) > 46 * self.s:
                    self.sit = False
                    self.dir = 1 if gap > 0 else -1
                    spd = self.speed * 0.6
                else:
                    self.dir = 1 if gap > 0 else -1
                    self.sit = True
        elif st == "petted":
            self.sit = True
            self.wag += dt * 16
            self.heart_t -= dt
            if self.heart_t <= 0 and self.pet_idle < 0.5:
                hx, hy = self.head_pos()
                fun.add_heart(hx + (random.random() - 0.5) * 16, hy - 8)
                self.heart_t = 0.35
            if self.pet_idle > 1.5:
                self.pet = 0.0
                self.happy = 0.8
                if self.jy == 0.0:
                    self.vjy = -300.0
                self.new_target()
        elif st == "scared":
            self.sit = False
            spd = self.speed * 2.6
            if self.timer <= 0:
                near_edge = self.x < sx + 120 or self.x > sx + sw - 120
                if near_edge:
                    self.go("leave")
                else:
                    self.new_target()
        elif st == "leave":
            self.sit = False
            spd = self.speed * 1.6
            if self.x < sx - 100 or self.x > sx + sw + 100:
                self.gone = True

        if st != "petted":
            self.wag += dt * 3

        # -- movement
        self.moving = spd > 0
        if self.c["hare"] and self.moving:
            # hares hop: move only during the airborne part of each hop
            self.hop_u = (self.hop_u + dt / (0.42 if spd < 200 else 0.3)) % 1.0
            if self.hop_u < 0.75:
                self.x += self.dir * spd * 1.35 * dt
                self.jy = -math.sin(math.pi * self.hop_u / 0.75) * 15 * self.s
            else:
                self.jy = 0.0
                if self.hop_u > 0.75 and self.hop_u - dt / 0.42 <= 0.75:
                    fun.footprint(self.g, self.x)
        else:
            self.x += self.dir * spd * dt
            if self.moving:
                self.phase += spd * dt / (9.0 * self.s)
                self.step_acc += spd * dt
                if self.step_acc > 22 * self.s and not self.swimming:
                    self.step_acc = 0.0
                    fun.footprint(self.g, self.x + self.dir * (8 if random.random() < 0.5 else -14) * self.s)

        # jumping (pounce / happy hop)
        if self.vjy != 0.0 or self.jy < 0.0:
            if not (self.c["hare"] and self.moving):
                self.vjy += 1400.0 * dt
                self.jy += self.vjy * dt
                if self.jy >= 0.0:
                    self.jy = 0.0
                    self.vjy = 0.0
        elif self.c["hare"] and not self.moving:
            self.jy = 0.0

        feet = w.surface_at(self.g, min(max(self.x, sx + 1), sx + sw - 2))
        if feet is None:
            feet = self.g.y
        wy = w.water_at(self.g, self.x)
        was = self.swimming
        self.swimming = wy is not None and wy < feet - 3
        if self.swimming:
            if not was:
                fun.splash(self.x, wy, 8, 0.5)
            if self.penguin and self.state == "swim":
                self.y = wy + (7 + self.dive) * self.s + self.jy
            else:
                self.y = wy + 9 * self.s + self.jy       # paddling across
        else:
            self.y = feet + 2 * self.s + self.jy

    # -- drawing ------------------------------------------------------------
    def paint(self, g, t):
        c = self.c
        s = self.s
        g.save()
        g.translate(self.x, self.y)
        if self.squash_t is not None:
            f = max(0.12, self.squash_t / 0.18)          # flattening
            g.scale(self.dir * s * (1.0 + (1.0 - f) * 0.7), s * f)
        else:
            g.scale(self.dir * s, s)
        line = QPen(c["line"], 1.1)
        line.setCosmetic(True)
        if self.penguin:
            self._paint_penguin(g, line)
        elif self.bear:
            self._paint_bear(g, line)
        elif c["hare"]:
            self._paint_hare(g, line)
        else:
            self._paint_fox(g, line)
        g.restore()
        if self.notice > 0:
            hx, hy = self.head_pos()
            g.save()
            g.setPen(QPen(QColor(255, 255, 255), 3))
            f = QFont()
            f.setBold(True)
            f.setPixelSize(int(18 * s))
            g.setFont(f)
            g.setPen(QColor(250, 210, 60))
            g.drawText(QPointF(hx - 4, hy - 16 * s), "!")
            g.restore()

    def _eye(self, g, x, y, r):
        c = self.c
        closed = self.blink < 0 or self.state == "petted" or self.happy > 0
        if closed:
            pen = QPen(c["eye"], 1.6)
            pen.setCapStyle(Qt.RoundCap)
            g.setPen(pen)
            g.setBrush(Qt.NoBrush)
            path = QPainterPath()
            path.moveTo(x - r, y)
            path.quadTo(x, y - r * 1.4, x + r, y)
            g.drawPath(path)
        else:
            g.setPen(Qt.NoPen)
            g.setBrush(c["eye"])
            g.drawEllipse(QPointF(x, y), r, r)
            g.setBrush(QColor(255, 255, 255, 200))
            g.drawEllipse(QPointF(x + r * 0.35, y - r * 0.35), r * 0.35, r * 0.35)

    def _leg(self, g, x, y, ang, length, color, width=5.0):
        g.save()
        g.translate(x, y)
        g.rotate(ang)
        g.setPen(Qt.NoPen)
        g.setBrush(color)
        g.drawRoundedRect(QRectF(-width / 2, 0, width, length), width / 2, width / 2)
        g.restore()

    def _paint_fox(self, g, line):
        c = self.c
        sit = self.sit
        dive = self.state == "dive"
        bob = -abs(math.sin(self.phase)) * 1.6 if self.moving else 0.0
        dark = c["legs"].darker(125)
        swing = math.sin(self.phase) * 32 if self.moving else 0.0
        if self.jy < -2 and not sit:
            swing = 40
        g.translate(0, bob)

        # tail
        wag = math.sin(self.wag) * (14 if self.state == "petted" else 6)
        g.save()
        if sit:
            g.translate(-14, -6)
            g.rotate(10 + wag * 0.3)
            tail = QPainterPath()
            tail.moveTo(0, -2)
            tail.cubicTo(-14, -6, -34, -2, -38, 4)
            tail.cubicTo(-30, 8, -12, 8, 0, 4)
        else:
            g.translate(-24, -26)
            g.rotate(-8 + wag + (25 if dive else 0))
            tail = QPainterPath()
            tail.moveTo(0, -4)
            tail.cubicTo(-12, -14, -34, -12, -44, -2)
            tail.cubicTo(-34, 6, -14, 8, 0, 6)
        g.setPen(line)
        g.setBrush(c["body"])
        g.drawPath(tail)
        g.setPen(Qt.NoPen)
        g.setBrush(c["tip"])
        g.drawEllipse(QPointF(-40 if not sit else -34, 0 if not sit else 3), 6, 4.5)
        g.restore()

        if sit:
            # haunch, body leaning up, front legs straight
            self._leg(g, 14, -18, 0, 18, dark, 4.5)
            g.setPen(line)
            g.setBrush(c["body"])
            g.save()
            g.translate(0, -18)
            g.rotate(-38)
            g.drawEllipse(QPointF(0, 0), 20, 11)
            g.restore()
            g.drawEllipse(QPointF(-8, -9), 11, 9)          # haunch
            self._leg(g, 18, -20, 0, 20, c["legs"], 4.5)
            g.setPen(Qt.NoPen)
            g.setBrush(c["belly"])
            g.drawEllipse(QPointF(14, -30), 7, 9)
            hx, hy = 16, -46
        else:
            # far legs, body, near legs
            self._leg(g, -16, -20, swing, 20, dark)
            self._leg(g, 16, -20, -swing, 20, dark)
            g.setPen(line)
            g.setBrush(c["body"])
            g.save()
            g.translate(0, -24)
            g.rotate(18 if dive else 0)
            g.drawEllipse(QPointF(0, 0), 26, 11)
            g.restore()
            self._leg(g, -14, -20, -swing, 20, c["legs"])
            self._leg(g, 18, -20, swing, 20, c["legs"])
            g.setPen(Qt.NoPen)
            g.setBrush(c["belly"])
            g.drawEllipse(QPointF(18, -21), 8, 7)
            if dive:
                hx, hy = 32, -8
            elif self.state == "sniff" or (self.state == "play" and self.play_pose == "sniff"):
                hx, hy = 32, -22
            elif self.state == "play" and self.play_pose == "paw":
                hx, hy = 31, -30
                self._leg(g, 20, -22, -55, 18, c["legs"])          # front paw raised
            else:
                hx, hy = 30, -36

        # head: ears, skull, snout
        g.setPen(line)
        g.setBrush(c["ear"] if self.kind == "fox" else c["body"])
        ear_h = 13 if self.kind == "fox" else 9
        for ex, shade in ((hx - 5, 1), (hx + 1, 0)):
            ear = QPainterPath()
            ear.moveTo(ex - 5, hy - 5)
            ear.lineTo(ex - 2, hy - 5 - ear_h)
            ear.lineTo(ex + 4, hy - 6)
            ear.closeSubpath()
            g.drawPath(ear)
        g.setBrush(c["body"])
        g.drawEllipse(QPointF(hx, hy), 10, 8.5)
        snout = QPainterPath()
        snout.moveTo(hx + 4, hy - 4)
        snout.quadTo(hx + 14, hy - 2, hx + 17, hy + 1)
        snout.quadTo(hx + 12, hy + 6, hx + 3, hy + 6)
        snout.closeSubpath()
        g.drawPath(snout)
        g.setPen(Qt.NoPen)
        g.setBrush(c["belly"])
        g.drawEllipse(QPointF(hx + 6, hy + 4), 6, 3)
        g.setBrush(QColor(30, 26, 28))
        g.drawEllipse(QPointF(hx + 17, hy + 0.5), 2.2, 2.0)   # nose
        if not (self.state == "dive"):
            self._eye(g, hx + 4, hy - 2, 1.9)
        if self.state == "dive":
            # head buried: draw snow over it
            g.setPen(Qt.NoPen)
            g.setBrush(QColor(250, 252, 255))
            g.drawEllipse(QPointF(hx + 6, hy + 2), 16, 9)

    def _paint_bear(self, g, line):
        c = self.c
        swing = math.sin(self.phase) * 26 if self.moving else 0.0
        dark = c["legs"].darker(110)
        bob = -abs(math.sin(self.phase)) * 1.4 if self.moving else 0.0
        g.translate(0, bob)
        self._leg(g, -18, -20, swing, 20, dark, 8.5)
        self._leg(g, 16, -20, -swing, 20, dark, 8.5)
        g.setPen(line)
        g.setBrush(c["body"])
        g.drawEllipse(QPointF(-31, -28), 3.5, 3.5)                 # stubby tail
        g.drawEllipse(QPointF(-8, -35), 15, 8)                    # shoulder hump (behind)
        g.drawEllipse(QPointF(0, -27), 31, 15)                    # body
        g.setPen(Qt.NoPen)
        g.drawEllipse(QPointF(-8, -33), 13.5, 6)                  # blend hump into body
        g.setPen(line)
        self._leg(g, -14, -20, -swing, 20, c["legs"], 8.5)
        self._leg(g, 20, -20, swing, 20, c["legs"], 8.5)
        g.setPen(line)
        g.setBrush(c["body"])
        hunting = self.state == "hunt"
        hy = -27 if hunting else -31
        g.drawEllipse(QPointF(24, hy + 1), 11, 9)                 # neck
        g.drawEllipse(QPointF(25, hy - 6), 3.2, 3.2)              # ear
        g.drawEllipse(QPointF(34, hy), 10.5, 8)                   # head
        g.drawEllipse(QPointF(43, hy + 2), 6.5, 4.5)              # snout
        g.setPen(Qt.NoPen)
        g.setBrush(QColor(24, 22, 20))
        g.drawEllipse(QPointF(48.5, hy + 1), 2.3, 2.0)            # nose
        if hunting:
            g.setBrush(QColor(120, 30, 40))
            g.drawEllipse(QPointF(44, hy + 5.5), 3.5, 1.6)        # open mouth
        self._eye(g, 36, hy - 3, 1.6)

    def _paint_penguin(self, g, line):
        c = self.c
        black, white, orange = c["body"], c["belly"], c["legs"]
        g.setPen(Qt.NoPen)
        if self.swimming and self.state == "swim":
            flap = math.sin(self.phase * 1.6) * 25
            g.setBrush(black)
            g.drawEllipse(QPointF(0, -8), 16, 8)
            g.setBrush(white)
            g.drawEllipse(QPointF(1, -5), 12.5, 4.5)
            g.setBrush(black)
            g.drawEllipse(QPointF(14, -11), 6.5, 6)
            g.save()
            g.translate(-2, -9)
            g.rotate(flap)
            g.drawEllipse(QPointF(-5, 0), 7, 2.5)
            g.restore()
            g.setBrush(orange)
            nose = QPainterPath()
            nose.moveTo(19, -12)
            nose.lineTo(25, -10.5)
            nose.lineTo(19, -9)
            nose.closeSubpath()
            g.drawPath(nose)
            g.drawEllipse(QPointF(-16, -7), 3.5, 1.6)
            g.setBrush(QColor(255, 255, 255))
            g.drawEllipse(QPointF(16, -12.5), 1.8, 1.8)
            g.setBrush(QColor(20, 20, 24))
            g.drawEllipse(QPointF(16.5, -12.5), 0.9, 0.9)
            return
        tilt = math.sin(self.phase * 0.9) * 8 if self.moving else 0.0
        if self.state == "petted" or self.happy > 0:
            flap = 35 + math.sin(self.wag * 1.5) * 25            # happy flapping
        else:
            flap = 8 + abs(math.sin(self.phase * 0.9)) * 6
        g.setBrush(orange)
        g.drawEllipse(QPointF(-3, -1.5), 4.5, 1.8)
        g.drawEllipse(QPointF(4, -1.5), 4.5, 1.8)
        g.save()
        g.rotate(tilt)
        g.setBrush(black)
        g.drawEllipse(QPointF(0, -17), 10, 16)
        g.setBrush(white)
        g.drawEllipse(QPointF(2.5, -15), 6.5, 12.5)
        g.setBrush(black)
        g.drawEllipse(QPointF(1, -33), 7.5, 7.5)
        g.save()
        g.translate(-4, -25)
        g.rotate(flap)
        g.drawEllipse(QPointF(0, 8), 2.8, 9)
        g.restore()
        g.setBrush(orange)
        beak = QPainterPath()
        beak.moveTo(7, -34)
        beak.lineTo(13, -32.5)
        beak.lineTo(7, -31)
        beak.closeSubpath()
        g.drawPath(beak)
        g.setBrush(QColor(255, 255, 255))
        g.drawEllipse(QPointF(4, -35), 2.1, 2.1)
        if self.blink < 0 or self.state == "petted":
            g.setBrush(white)
        else:
            g.setBrush(QColor(20, 20, 24))
        g.drawEllipse(QPointF(4.6, -35), 1.0, 1.0)
        g.restore()

    def _paint_hare(self, g, line):
        c = self.c
        sit = not self.moving
        air = self.jy < -2
        dark = c["legs"].darker(115)
        # tail puff
        g.setPen(line)
        g.setBrush(c["tip"])
        g.drawEllipse(QPointF(-17, -20 if not air else -22), 5, 5)
        # hind foot
        g.setBrush(dark)
        if air:
            g.drawEllipse(QPointF(-18, -8), 9, 3.5)
        else:
            g.drawEllipse(QPointF(-8, -2.5), 11, 3.5)
        # body
        g.setBrush(c["body"])
        g.save()
        g.translate(-2, -17)
        g.rotate(-14 if air else (-26 if sit else -8))
        g.drawEllipse(QPointF(0, 0), 18 if not air else 21, 12)
        g.restore()
        # front leg
        g.setBrush(c["legs"])
        if air:
            g.drawEllipse(QPointF(14, -10), 7, 3)
        else:
            g.drawRoundedRect(QRectF(9, -14, 5, 14), 2.5, 2.5)
        hx, hy = (12, -32) if sit else (15, -28)
        # ears (long, dark tips)
        ear_tilt = -20 if self.state == "petted" else (-6 if not air else -30)
        for off, shade in ((-3, 1), (1, 0)):
            g.save()
            g.translate(hx + off - 2, hy - 6)
            g.rotate(ear_tilt - 8 * shade)
            g.setPen(line)
            g.setBrush(c["body"])
            g.drawEllipse(QRectF(-3.2, -24, 6.4, 24))
            g.setPen(Qt.NoPen)
            g.setBrush(c["ear"])
            g.drawEllipse(QRectF(-2.4, -24, 4.8, 6))
            g.restore()
        g.setPen(line)
        g.setBrush(c["body"])
        g.drawEllipse(QPointF(hx, hy), 9, 8)
        g.setPen(Qt.NoPen)
        g.setBrush(QColor(220, 150, 160))
        g.drawEllipse(QPointF(hx + 8.5, hy + 1), 1.6, 1.4)     # nose
        self._eye(g, hx + 3, hy - 2, 1.8)


class Igloo:
    """A dome of snow blocks with an entrance tunnel, standing on a monitor's ground."""
    ROWS = 6

    def __init__(self, ground, screen, x, R):
        self.g = ground
        self.screen = screen
        self.x = x
        self.y = ground.y
        self.R = R
        self.dir = random.choice((-1, 1))      # side the entrance tunnel is on
        self.build = 0.0                       # 0..1 while it's being built, block by block
        self.gone = False
        self.swipe_t = 0.0
        self.inside = 0                        # penguins living in it
        self.out_t = 3.0
        self.th = [k * (math.pi / 2) / self.ROWS for k in range(self.ROWS + 1)]
        self.blocks = []                       # [row, left, right, alive, tint]
        for i in range(self.ROWS):
            n = max(1, int(round(math.cos(self.th[i]) * 2 / 0.45)))
            edges = [-1 + 2 * j / n for j in range(n + 1)]
            if i % 2 and n > 1:                # stagger the joints like real block rows
                half = 1.0 / n
                edges = [-1.0] + [e + half for e in edges[:-1]] + [1.0]
            for j in range(len(edges) - 1):
                self.blocks.append([i, edges[j], edges[j + 1], True, random.random()])
        self.total = len(self.blocks)

    def alive(self):
        return sum(1 for b in self.blocks if b[3])

    def corners(self, blk):
        i, a, b = blk[0], blk[1], blk[2]
        R, cx, cy = self.R, self.x, self.y
        y0 = cy - R * math.sin(self.th[i])
        y1 = cy - R * math.sin(self.th[i + 1])
        wb = R * math.cos(self.th[i])
        wt = R * math.cos(self.th[i + 1])
        return [(cx + a * wb, y0), (cx + b * wb, y0), (cx + b * wt, y1), (cx + a * wt, y1)]

    def centroid(self, blk):
        c = self.corners(blk)
        return sum(p[0] for p in c) / 4.0, sum(p[1] for p in c) / 4.0

    def hit(self, x, y):
        dx, dy = x - self.x, y - self.y
        if dy > 3:
            return False
        if dx * dx + dy * dy <= (self.R + 3) ** 2:
            return True
        t0, t1 = sorted((self.x + self.dir * self.R * 0.55, self.x + self.dir * self.R * 1.22))
        return t0 <= x <= t1 and self.y - self.R * 0.52 <= y <= self.y

    def bbox(self):
        R = self.R
        return (self.x - R * 1.3, self.y - R - 8, self.x + R * 1.3, self.y + 6)


class Fun:
    """Snowballs, snowmen, animals and the cursor interactions with them."""

    def __init__(self, world):
        self.world = world
        self.balls = []
        self.snowmen = []
        self.animals = []
        self.hearts = []       # [x, y, vy, life, size, kind]
        self.held = None
        self.last_cur = None
        self.igloos = {}       # id(ground pile) -> Igloo  (one per monitor)
        self.igloo_cool = {}   # id(ground pile) -> seconds before a new one may be built
        self.igloo_t = 0.0
        self.debris = []       # flying igloo blocks [x, y, vx, vy, ang, spin, w, h, tint]
        self.blood = []        # [x, y, vx, vy, r, QColor or None]
        self.splashes = []     # water droplets [x, y, vx, vy, life]
        self.drag_hist = []
        self.push_t = 0.0
        self.push_acc = 0.0
        self.push_side = 0
        self.push_pile = None
        self.push_last = -1.0
        self.spawn_t = 0.0

    @property
    def cfg(self):
        return self.world.cfg

    # -- helpers ------------------------------------------------------------
    def add_heart(self, x, y, big=False, kind="heart"):
        if len(self.hearts) < 80:
            self.hearts.append([x, y, -40 - random.random() * 30, 1.4, (8 if big else 6) +
                                random.random() * 3, kind, (random.random() - 0.5) * 30])

    def footprint(self, pile, x):
        w = self.world
        i = int((x - pile.x0) * INV_COL)
        if 0 <= i < pile.n and pile.depth[i] > 2.0:
            for j, amt in ((i, 1.0), (i + 1, 0.6)):
                if j < pile.n:
                    pile.depth[j] = max(0.0, pile.depth[j] - amt)
            pile.touch(i, min(pile.n - 1, i + 1))

    def snow_dive(self, a):
        """A fox dives nose-first into the snow: spray and a little hole."""
        w = self.world
        hx = a.x + a.dir * 30 * a.s
        p = a.g
        i0 = int((hx - 8 - p.x0) * INV_COL)
        total = 0.0
        for i in range(max(0, i0), min(p.n, i0 + 6)):
            take = min(p.depth[i], 4.0)
            p.depth[i] -= take
            total += take
        if total > 0:
            p.touch(max(0, i0), min(p.n - 1, i0 + 5))
            w.spill(hx, p.y - 4, total, a.dir * 60, -220, 1.4)

    def all_objects(self):
        return self.snowmen + self.balls

    # -- squashing ----------------------------------------------------------
    def crush(self, a, vx=0.0):
        """Something heavy landed on / ran over an animal."""
        if a.squash_t is not None or a.gone:
            return
        if self.cfg.gore:
            a.squash_t = 0.18
            a.notice = 0.0
            a.push_vx = vx
        else:
            # no gore: it gets bonked and runs off
            a.notice = 1.0
            if a.jy == 0.0:
                a.vjy = -260.0
            a.scare(a.x - (1 if vx >= 0 else -1))

    def splat_animal(self, a):
        self.splat_at(a.g, a.x, a.y, a.s, getattr(a, "push_vx", 0.0), a.c["body"])

    def splat_at(self, g, x, y, s, push, fur):
        w = self.world
        cx, cy = x, y - 18 * s
        # the snow under it turns red straight away
        w.stain(g, x, 30 * s, 1.0)
        w.stain(g, x + (14 if push >= 0 else -14) * s, 46 * s, 0.45)
        for _ in range(85):
            ang = math.pi * (1.05 + random.random() * 0.9)      # mostly upward
            sp = 90 + random.random() * 520
            self.blood.append([cx + (random.random() - 0.5) * 30 * s, cy + (random.random() - 0.5) * 12 * s,
                               math.cos(ang) * sp + push * 0.25, math.sin(ang) * sp,
                               1.0 + random.random() * 2.4, None])
        # bits of fur
        for _ in range(10):
            ang = math.pi * (1.1 + random.random() * 0.8)
            sp = 120 + random.random() * 300
            self.blood.append([cx, cy, math.cos(ang) * sp + push * 0.2, math.sin(ang) * sp,
                               2.0 + random.random() * 2.5, fur])
        w.mark(cx - 80, cy - 80, cx + 80, cy + 40)

    def _step_blood(self, dt):
        w = self.world
        bx0, by0, bx1, by1 = w.bounds
        keep = []
        for d in self.blood:
            x, y, vx, vy, r, col = d
            w.mark(x - r - 2, y - r - 2, x + r + 2, y + r + 2)
            vy += 1300.0 * dt
            vx *= max(0.0, 1.0 - 0.6 * dt)
            nx, ny = x + vx * dt, y + vy * dt
            landed = False
            if vy > 0:
                for p in w.buckets.get(int(nx) >> BUCKET_SHIFT, ()):
                    sy = w.surface_at(p, nx)
                    if sy is not None and y <= sy + 2 and ny >= sy:
                        w.stain(p, nx, 3 + r * 2.2, 0.22 + r * 0.12 if col is None else 0.15)
                        landed = True
                        break
            if landed or ny > by1 + 20 or nx < bx0 - 50 or nx > bx1 + 50:
                continue
            d[0], d[1], d[2], d[3] = nx, ny, vx, vy
            w.mark(nx - r - 2, ny - r - 2, nx + r + 2, ny + r + 2)
            keep.append(d)
        self.blood = keep

    def ball_hits_animals(self, x, y, r, vx, vy):
        """A fast-moving ball (swung or thrown) that touches an animal squashes it."""
        if math.hypot(vx, vy) < 350:
            return
        for a in self.animals:
            if a.squash_t is not None:
                continue
            if a.bear and r < 26:
                if abs(x - a.x) < 60 * a.s and a.y - 60 * a.s < y < a.y + 4:
                    a.notice = 1.0                  # a small ball just annoys a polar bear
                continue
            s = a.s
            px = min(max(x, a.x - 34 * s), a.x + 34 * s)
            py = min(max(y, a.y - 52 * s), a.y)
            if (px - x) ** 2 + (py - y) ** 2 <= r * r:
                self.crush(a, vx)

    def smash(self, b, p, x, sy, vx, vy):
        """A snowball slammed into the snow: it shatters and blasts a crater,
        throwing snow up into the air (harder hit = bigger blast)."""
        w = self.world
        power = min(1.0, math.hypot(vx, vy) / 2200.0)
        rad = b.r * (1.0 + power) + 6
        lo = max(0, int((x - rad - p.x0) * INV_COL))
        hi = min(p.n - 1, int((x + rad - p.x0) * INV_COL))
        for i in range(lo, hi + 1):
            if not p.exposed[i] or p.depth[i] <= 0.05:
                continue
            cx = p.x0 + (i + 0.5) * COL
            k = max(0.0, 1.0 - abs(cx - x) / rad)
            take = min(p.depth[i], (b.r * 0.45 + 12 * power) * k)
            if take <= 0.05:
                continue
            p.depth[i] -= take
            out = (cx - x) / rad
            w.spill(cx, p.y + p.base[i] - p.depth[i], take,
                    out * (140 + 480 * power) + vx * 0.12,
                    -(230 + 700 * power) * (0.45 + 0.55 * k), 0.8)
        if hi >= lo:
            p.touch(lo, hi)
            w.wake(p, lo - 2, hi + 2)        # crater walls slump in
        self.burst_ball(b, x, sy - b.r * 0.4, vx, power)

    def burst_ball(self, b, x, y, vx, power):
        """The ball itself bursts into flying snow."""
        w = self.world
        vol = b.volume()
        while vol > 0.5:
            part = min(vol, 90.0)
            w.spill(x + (random.random() - 0.5) * b.r, y, part,
                    vx * 0.12 + (random.random() - 0.5) * 300,
                    -(200 + 520 * power) * (0.6 + random.random() * 0.4), 2.0)
            vol -= part
        if b.held or self.held is b:
            b.held = False
            self.held = None
        self.remove(b)

    # -- igloos --------------------------------------------------------------
    def knock_igloo(self, ig, x, y, n, vx, vy):
        """Knock the n blocks nearest (x, y) out of an igloo."""
        alive = [b for b in ig.blocks if b[3]]
        if not alive:
            return
        alive.sort(key=lambda b: (ig.centroid(b)[0] - x) ** 2 + (ig.centroid(b)[1] - y) ** 2)
        for blk in alive[:max(1, n)]:
            blk[3] = False
            self._block_debris(ig, blk, vx, vy)
        self.world.mark(*self._pad(ig.bbox(), 10))
        if ig.alive() < ig.total * 0.4:
            self.collapse_igloo(ig, vx)

    def ground_flat(self, g, x, R, tol):
        """Is the snow under an igloo (and its tunnel) plain and flat enough?"""
        w = self.world
        hs = []
        for k in range(-5, 6):
            y = w.surface_at(g, x + k * R * 0.25)
            if y is None:
                return False
            hs.append(y)
        return max(hs) - min(hs) <= tol

    def _block_debris(self, ig, blk, vx, vy):
        cx, cy = ig.centroid(blk)
        i = blk[0]
        w = max(6.0, (blk[2] - blk[1]) * ig.R * math.cos(ig.th[i]) * 0.9)
        h = max(5.0, ig.R * (math.sin(ig.th[i + 1]) - math.sin(ig.th[i])) * 0.95)
        out = (cx - ig.x) / ig.R
        self.debris.append([cx, cy, vx * 0.4 + out * 220 + (random.random() - 0.5) * 80,
                            vy * 0.3 - 200 - random.random() * 260, random.random() * 6.28,
                            (random.random() - 0.5) * 12, w, h, blk[4]])

    def collapse_igloo(self, ig, vx=0.0):
        """The whole igloo comes down."""
        for blk in ig.blocks:
            if blk[3]:
                blk[3] = False
                self._block_debris(ig, blk, vx, -60.0)
        # the entrance tunnel breaks up too
        for k in range(3):
            tx = ig.x + ig.dir * ig.R * (0.7 + 0.18 * k)
            self.debris.append([tx, ig.y - ig.R * 0.3, vx * 0.4 + ig.dir * 120, -150 - random.random() * 150,
                                random.random() * 6.28, (random.random() - 0.5) * 10,
                                ig.R * 0.3, ig.R * 0.24, random.random()])
        # penguins still inside don't make it
        for k in range(ig.inside):
            px = ig.x + (random.random() - 0.5) * ig.R
            if self.cfg.gore:
                self.splat_at(ig.g, px, ig.y, 0.9, vx, QColor(30, 32, 40))
            else:
                for _ in range(4):
                    self.add_heart(px + (random.random() - 0.5) * 20, ig.y - ig.R * 0.5, kind="star")
        ig.inside = 0
        ig.gone = True
        key = id(ig.g)
        if self.igloos.get(key) is ig:
            del self.igloos[key]
        self.igloo_cool[key] = 45.0
        self.world.mark(*self._pad(ig.bbox(), 10))

    def _ball_vs_igloos(self, b, nx, ny, vx, vy):
        """A flying ball meets an igloo: fast = knocks blocks out and bursts,
        slow = bounces off. Returns (state, nx, ny) with state "smash"/"bounce"/None."""
        for ig in list(self.igloos.values()):
            dx, dy = nx - ig.x, ny - ig.y
            if dy > b.r * 0.5:
                continue
            dist = math.hypot(dx, dy) or 1.0
            if dist >= ig.R + b.r:
                continue
            speed = math.hypot(vx, vy)
            if speed > 300:
                n = 1 + int(speed / 700) + int(b.r / 22)
                self.knock_igloo(ig, ig.x + dx / dist * ig.R, ig.y + dy / dist * ig.R, n, vx, vy)
                self.burst_ball(b, nx, ny, vx, min(1.0, speed / 2200))
                return "smash", nx, ny
            nxu, nyu = dx / dist, dy / dist
            vn = vx * nxu + vy * nyu
            if vn < 0:
                b.vx = (vx - 2 * vn * nxu) * 0.4
                b.vy = (vy - 2 * vn * nyu) * 0.4
            return "bounce", ig.x + nxu * (ig.R + b.r), ig.y + nyu * (ig.R + b.r)
        return None, nx, ny

    def _step_igloos(self, dt, cur):
        w = self.world
        cfg = self.cfg
        grounds = {id(g): (g, scr) for g, scr in zip(w.grounds, w.screens)}
        for k in list(self.igloos):
            if k not in grounds or not cfg.igloos:
                w.mark(*self._pad(self.igloos[k].bbox(), 10))
                del self.igloos[k]
        for k in list(self.igloo_cool):
            self.igloo_cool[k] -= dt
            if self.igloo_cool[k] <= 0:
                del self.igloo_cool[k]
        self.igloo_t += dt
        if self.igloo_t >= 1.0 and cfg.igloos:
            self.igloo_t = 0.0
            for k, (g, scr) in grounds.items():
                if k in self.igloos or k in self.igloo_cool:
                    continue
                avg = sum(g.depth) / max(1, g.n)
                if avg >= cfg.igloo_depth and random.random() < 0.07:
                    R = (85 + random.random() * 25) * max(0.85, min(1.4, scr[3] / 1080.0))
                    for _ in range(14):
                        x = scr[0] + scr[2] * (0.12 + 0.76 * random.random())
                        # igloos are only built on plain, flat snow (not in a pit of water)
                        if (all(abs(x - m.x) > R * 1.6 for m in self.snowmen)
                                and self.ground_flat(g, x, R, max(6.0, R * 0.1))
                                and w.water_at(g, x) is None):
                            ig = Igloo(g, scr, x, R)
                            if cfg.penguins:
                                ig.inside = random.randint(1, 3)
                            self.igloos[k] = ig
                            break
        for ig in list(self.igloos.values()):
            w.mark(*self._pad(ig.bbox(), 8))
            if ig.build < 1.0:
                ig.build = min(1.0, ig.build + dt / 4.0)     # built up block by block
            # it rests on the typical snow level under it (a pile of snow against its
            # wall doesn't lift it); if the ground under it is dug out or sloped, or
            # it gets flooded, it collapses
            hs = [w.surface_at(ig.g, ig.x + k * ig.R * 0.225) for k in range(-4, 5)]
            if None in hs or w.water_at(ig.g, ig.x) is not None:
                self.collapse_igloo(ig, 0.0)
                continue
            mid = sorted(hs)[4]
            ig.y = mid + ig.R * 0.06
            undermined = max(hs) - mid > ig.R * 0.3          # a hole dug under it
            sloped = abs(hs[0] - hs[-1]) > ig.R * 0.4 and abs(hs[1] - hs[-2]) > ig.R * 0.3
            if undermined or sloped:
                self.collapse_igloo(ig, 0.0)
                continue
            # penguins come out to swim when there's water on this screen
            ig.out_t -= dt
            if (ig.build >= 1.0 and ig.inside > 0 and cfg.penguins and ig.out_t <= 0
                    and w.water_spans(ig.g)):
                ig.out_t = 3.0 + random.random() * 6.0
                ig.inside -= 1
                pg = Animal("penguin", ig.g, ig.screen, True)
                pg.x = ig.x + ig.dir * ig.R * 1.15
                pg.dir = ig.dir
                pg.home = ig
                pg.go("to_water")
                self.animals.append(pg)
            # a fast swipe of the cursor through it knocks blocks out
            ig.swipe_t -= dt
            if (cur is not None and cur[2] > 1400 and ig.swipe_t <= 0 and self.held is None
                    and ig.hit(cur[0], cur[1])):
                self.knock_igloo(ig, cur[0], cur[1], 1, w.cvx, w.cvy)
                ig.swipe_t = 0.08
            if not ig.gone:
                w.mark(*self._pad(ig.bbox(), 8))

    def _step_debris(self, dt):
        w = self.world
        bx0, by0, bx1, by1 = w.bounds
        keep = []
        for d in self.debris:
            x, y, vx, vy, ang, spin, bw, bh, tint = d
            r = max(bw, bh)
            w.mark(x - r, y - r, x + r, y + r)
            vy += 1300.0 * dt
            nx, ny = x + vx * dt, y + vy * dt
            if nx < bx0 or nx > bx1:
                vx = -vx * 0.4
                nx = min(max(nx, bx0), bx1)
            landed = False
            if vy > 0:
                for p in w.buckets.get(int(nx) >> BUCKET_SHIFT, ()):
                    sy = w.surface_at(p, nx)
                    if sy is not None and y + bh * 0.5 <= sy + 3 and ny + bh * 0.5 >= sy:
                        # a block shatters back into snow where it lands
                        w.spill(nx, sy - 2, bw * bh * 0.45 * INV_COL, vx * 0.2, -60, 1.2)
                        landed = True
                        break
            if landed or ny > by1 + 40:
                continue
            d[0], d[1], d[2], d[3], d[4] = nx, ny, vx, vy, ang + spin * dt
            w.mark(nx - r, ny - r, nx + r, ny + r)
            keep.append(d)
        self.debris = keep

    def window_jolt(self, pile, dvx):
        """Balls sitting on a window roll when it suddenly starts or stops moving."""
        for b in self.balls:
            if b.sup is pile and not b.held:
                b.vx -= dvx * 0.5

    def _crush_under(self, x, bottom_prev, bottom, half, vy):
        """Check animals under a falling heavy object."""
        if vy < 200:
            return
        for a in self.animals:
            if a.bear and half < 13:
                continue
            if a.squash_t is None and abs(x - a.x) < 24 * a.s + half:
                top = a.y - 40 * a.s
                if bottom >= top and bottom_prev <= a.y:
                    self.crush(a, 0.0)

    # -- pushing snow into balls -------------------------------------------
    def take_push(self, p, cx, cy, side, amt, moving_sideways, rd):
        """Called by World.dig for snow the cursor shoves sideways. Returns how much
        of it went into a snowball (the rest is dropped back on the pile)."""
        if not self.cfg.snowballs:
            return 0.0
        w = self.world
        # an existing ball sitting right where the snow is being shoved grows
        for b in self.balls:
            if b.held or b.sup is not p:
                continue
            ahead = (b.x - cx) * side
            if -2 < ahead < rd + b.r * 2 + 8 and abs((b.y + b.r) - (cy + rd)) < b.r + rd + 10:
                got = min(amt * 0.45, 1.5)          # balls grow gradually
                b.add_snow(got)
                if moving_sideways and abs(w.cvx) > 40:
                    b.vx = side * max(abs(b.vx), min(200.0, abs(w.cvx) * 0.4))
                return got
        if not moving_sideways:
            return 0.0
        # a sustained sideways shove rolls the drift up into a new ball
        t = w.t
        if p is self.push_pile and side == self.push_side and t - self.push_last < 0.15:
            self.push_t += t - self.push_last
            self.push_acc += amt
        else:
            self.push_t = 0.0
            self.push_acc = amt
            self.push_pile = p
            self.push_side = side
        self.push_last = t
        crowded = any(b.sup is p and abs(b.x - cx) < 160 + b.r for b in self.balls)
        if (self.push_t > 0.35 and self.push_acc > 35 and len(self.balls) < MAX_BALLS
                and not crowded):
            x_s = cx + side * (rd + 10)
            got = amt                       # this shove, plus the drift already built up
            # gather the drift that has built up ahead of the cursor
            i0 = int((x_s - 18 - p.x0) * INV_COL)
            for i in range(max(0, i0), min(p.n, i0 + 12)):
                if p.exposed[i]:
                    take = min(p.depth[i], 6.0)
                    p.depth[i] -= take
                    got += take
            p.touch(max(0, i0), min(p.n - 1, i0 + 11))
            r = max(BALL_MIN_R + 2, math.sqrt(got * COL / math.pi))
            b = Ball(x_s + side * r * 0.6, 0.0, min(r, BALL_MAX_R))
            b.sup = p
            b.rel = b.x - p.x0
            b.vx = side * min(180.0, abs(w.cvx) * 0.4)
            sy = w.surface_span(p, b.x, b.r * 0.45)
            b.y = (sy if sy is not None else p.y) - b.r + 2
            self.balls.append(b)
            self.push_t = 0.0
            self.push_acc = 0.0
            return amt
        return 0.0

    # -- mouse --------------------------------------------------------------
    def object_at(self, x, y):
        if self.held is not None:
            return self.held
        # top-most first: animals, then balls high to low, then snowmen
        for a in self.animals:
            if a.hit(x, y):
                return a
        for b in sorted(self.balls, key=lambda b: b.y):
            if b.hit(x, y):
                return b
        for m in self.snowmen:
            if m.hit(x, y):
                return m
        for ig in self.igloos.values():
            if ig.hit(x, y):
                return ig
        return None

    def press(self, x, y):
        o = self.object_at(x, y)
        if o is None:
            return None
        if isinstance(o, Animal):
            o.boop(self)
            return o
        if isinstance(o, Igloo):
            self.knock_igloo(o, x, y, 2, 0.0, -150.0)
            return o
        o.held = True
        o.sup = None
        o.vx = o.vy = 0.0
        o.gx, o.gy = x - o.x, y - o.y
        self.held = o
        self.drag_hist = []
        return o

    def drag(self, x, y):
        o = self.held
        if o is None:
            return
        prev_bottom = o.y + (o.r if isinstance(o, Ball) else 0.0)
        o.x, o.y = x - o.gx, y - o.gy
        now = time.monotonic()
        self.drag_hist.append((now, x, y))
        # keep the last ~0.1 s of movement to work out the throw
        while len(self.drag_hist) > 2 and now - self.drag_hist[0][0] > 0.1:
            self.drag_hist.pop(0)
        if not isinstance(o, Ball):
            return
        h = self.drag_hist
        if len(h) < 2 or h[-1][0] - h[0][0] < 0.004:
            return
        dt = h[-1][0] - h[0][0]
        vx = (h[-1][1] - h[0][1]) / dt
        vy = (h[-1][2] - h[0][2]) / dt
        # swinging a ball into an animal
        if self.animals:
            self.ball_hits_animals(o.x, o.y, o.r, vx, vy)
        # ... or into an igloo
        if self.igloos and math.hypot(vx, vy) > 450:
            for ig in list(self.igloos.values()):
                dx, dy = o.x - ig.x, o.y - ig.y
                if dy < o.r * 0.5 and math.hypot(dx, dy) < ig.R + o.r:
                    sp = math.hypot(vx, vy)
                    self.knock_igloo(ig, o.x, o.y, 1 + int(sp / 700) + int(o.r / 22), vx, vy)
                    self.burst_ball(o, o.x, o.y, vx, min(1.0, sp / 2200))
                    return
        # slamming it down into the snow
        if math.hypot(vx, vy) > 650 and vy > 120:
            w = self.world
            for p in w.buckets.get(int(o.x) >> BUCKET_SHIFT, ()):
                sy = w.surface_at(p, o.x)
                if sy is not None and o.y + o.r >= sy and prev_bottom <= sy + 6:
                    self.smash(o, p, o.x, sy, vx, vy)
                    return

    def release(self, x, y):
        o = self.held
        if o is None:
            return
        self.drag(x, y)
        h = self.drag_hist
        vx = vy = 0.0
        if len(h) >= 2 and h[-1][0] - h[0][0] > 0.001:
            dt = h[-1][0] - h[0][0]
            vx = (h[-1][1] - h[0][1]) / dt
            vy = (h[-1][2] - h[0][2]) / dt
        sp = math.hypot(vx, vy)
        if sp > 2600:
            vx *= 2600 / sp
            vy *= 2600 / sp
        o.held = False
        o.sup = None
        o.vx, o.vy = vx, vy
        o.air = 0.0
        if isinstance(o, Ball):
            o.thrown = sp
        self.held = None
        if isinstance(o, Snowman) and sp > 1300:
            self.break_snowman(o, vx, vy)

    # -- snowmen ------------------------------------------------------------
    def break_snowman(self, m, vx, vy):
        if m not in self.snowmen:
            return
        self.snowmen.remove(m)
        # the pieces scatter: the head flies furthest, the base barely moves
        side = 1 if vx >= 0 else -1
        for k, (c, r) in enumerate(zip(m.centers(), m.radii)):
            b = Ball(m.x + (random.random() - 0.5) * 10, c, r)
            b.vx = vx * (0.3 + 0.35 * k) + side * (60 + 90 * k) + (random.random() - 0.5) * 60
            b.vy = min(vy * 0.5, 0) - 120 - random.random() * 120
            b.fresh = 0.7            # don't land straight back on each other
            self.balls.append(b)
        self.world.mark(*self._pad(m.bbox()))

    def animal_wrecks(self, a, m):
        """An animal knocks a snowman down: either just the head comes off
        (the body stays standing, so you can put it back) or it topples."""
        if m not in self.snowmen or m.held:
            return
        if random.random() < 0.5 and isinstance(m.sup, Pile):
            self.snowmen.remove(m)
            c0, c1, c2 = m.centers()
            r0, r1, r2 = m.radii
            bot = Ball(m.x, c0, r0)
            bot.sup = m.sup
            bot.rel = m.x - m.sup.x0
            mid = Ball(m.x, c1, r1)
            mid.sup = bot
            top = Ball(m.x, c2, r2)
            top.vx = a.dir * (220 + random.random() * 140)
            top.vy = -260.0
            for b in (bot, mid, top):
                b.safe = 1.5
                self.balls.append(b)
            self.world.mark(*self._pad(m.bbox()))
        else:
            n = len(self.balls)
            self.break_snowman(m, a.dir * 320.0, -120.0)
            for b in self.balls[n:]:
                b.safe = 1.5
        a.happy = 1.0
        hx, hy = a.head_pos()
        for _ in range(3):
            self.add_heart(hx + (random.random() - 0.5) * 20, hy - 8)

    def prey_for(self, bear):
        """The nearest animal a polar bear can see on its ground."""
        best = None
        for a in self.animals:
            if (a is bear or a.bear or a.gone or a.squash_t is not None or a.g is not bear.g
                    or a.swimming or a.x < bear.screen[0] or a.x > bear.screen[0] + bear.screen[2]):
                continue
            dist = abs(a.x - bear.x)
            if dist < 650 and (best is None or dist < abs(best.x - bear.x)):
                best = a
        return best

    def bear_kill(self, bear, prey):
        if self.cfg.gore:
            self.crush(prey, bear.dir * 200.0)
        else:
            # no gore: it vanishes in a puff of snow
            prey.gone = True
            self.world.spill(prey.x, prey.y - 15 * prey.s, 25.0, 0, -200, 3.0)
            for _ in range(6):
                self.add_heart(prey.x + (random.random() - 0.5) * 30, prey.y - 30 * prey.s, kind="star")
        bear.happy = 0.0

    def splash(self, x, y, n, power):
        for _ in range(n):
            if len(self.splashes) > 300:
                break
            ang = math.pi * (1.15 + random.random() * 0.7)
            sp = (120 + random.random() * 260) * power
            self.splashes.append([x + (random.random() - 0.5) * 12, y - 1,
                                  math.cos(ang) * sp, math.sin(ang) * sp, 0.6 + random.random() * 0.4])

    def _step_splashes(self, dt):
        w = self.world
        keep = []
        for sp in self.splashes:
            w.mark(sp[0] - 3, sp[1] - 3, sp[0] + 3, sp[1] + 3)
            sp[3] += 1300.0 * dt
            sp[0] += sp[2] * dt
            sp[1] += sp[3] * dt
            sp[4] -= dt
            if sp[4] > 0:
                w.mark(sp[0] - 3, sp[1] - 3, sp[0] + 3, sp[1] + 3)
                keep.append(sp)
        self.splashes = keep

    def paint_splashes(self, g, clip):
        g.setPen(Qt.NoPen)
        for x, y, vx, vy, life in self.splashes:
            if clip.left() - 4 < x < clip.right() + 4 and clip.top() - 4 < y < clip.bottom() + 4:
                g.setBrush(QColor(200, 228, 255, int(220 * min(1.0, life / 0.3))))
                g.drawEllipse(QPointF(x, y), 1.6, 1.6)

    def snowman_to_play_with(self, a):
        if not self.cfg.animal_play or a.play_cd > 0 or a.bear or a.penguin:
            return None
        best = None
        for m in self.snowmen:
            if m.sup is a.g and not m.held and abs(m.x - a.x) < 700:
                if not any(o is not a and o.play_m is m for o in self.animals):
                    if best is None or abs(m.x - a.x) < abs(best.x - a.x):
                        best = m
        return best

    def check_snowmen(self):
        for top in self.balls:
            mid = top.sup
            if not isinstance(mid, Ball) or top.held:
                continue
            bot = mid.sup
            if not isinstance(bot, Ball) or mid.held:
                continue
            base = bot.sup
            if isinstance(base, Ball) or base is None or bot.held:
                continue
            if len(self.snowmen) >= MAX_SNOWMEN:
                return
            m = Snowman(bot.x, bot.y + bot.r * 0.95, (bot.r, mid.r, top.r))
            m.sup = base
            m.rel = m.x - base.x0
            m.born = self.world.t
            for b in (top, mid, bot):
                self.balls.remove(b)
            self.snowmen.append(m)
            c2 = m.centers()[2]
            for _ in range(10):
                self.add_heart(m.x + (random.random() - 0.5) * m.radii[0] * 2,
                               c2 - random.random() * 20, kind="star")
            return

    # -- plow / windows -----------------------------------------------------
    def plow_push(self, pile, blade_x, end_x, speed=500.0):
        for o in list(self.balls) + list(self.snowmen):
            if o.sup is not pile or o.held:
                continue
            r = o.r if isinstance(o, Ball) else o.radii[0]
            if isinstance(o, Snowman) and o.x - r < blade_x + 4:
                self.break_snowman(o, speed * 0.9, -160.0)     # the plow knocks it apart
                continue
            if o.x - r < blade_x:
                o.x = blade_x + r
                o.rel = o.x - pile.x0
                if o.x - r > end_x:
                    self.remove(o)
        for ig in list(self.igloos.values()):
            if ig.g is pile and blade_x >= ig.x - ig.R * 1.05:
                self.collapse_igloo(ig, speed)
        for a in self.animals:
            if a.g is not pile or a.squash_t is not None:
                continue
            if blade_x >= a.x - 24 * a.s and blade_x < a.x + 90 * a.s:
                if self.cfg.gore:
                    self.crush(a, speed)
                else:
                    a.x = blade_x + 30 * a.s                    # shoved along instead
                    self.crush(a, speed)
            elif 0 < a.x - blade_x < 380 and a.state not in ("scared", "leave"):
                a.dir = 1
                a.notice = 0.8
                a.sit = False
                a.go("leave")

    def plow_finished(self, pile, end_x):
        """Everything the plow shoved along goes with it, including balls that
        were still flying ahead of the blade."""
        for o in list(self.balls) + list(self.snowmen):
            if o.held:
                continue
            on_it = o.sup is pile or o.sup is None or isinstance(o.sup, Ball)
            if on_it and pile.x0 - 20 <= o.x <= end_x + 80 and o.y < pile.y + 20:
                self.remove(o)

    def knock(self, pile, vx, vy):
        for o in self.balls + self.snowmen:
            if o.sup is pile and not o.held:
                o.sup = None
                o.vx = vx * 0.35 + (random.random() - 0.5) * 80
                o.vy = min(0.0, vy * 0.3) - 150 - random.random() * 100

    def remove(self, o):
        if o in self.balls:
            self.balls.remove(o)
        elif o in self.snowmen:
            self.snowmen.remove(o)
        if self.held is o:
            self.held = None
        self.world.mark(*self._pad(o.bbox()))

    def clear(self):
        for o in self.balls + self.snowmen:
            self.world.mark(*self._pad(o.bbox()))
        self.balls = []
        self.snowmen = []
        self.held = None

    @staticmethod
    def _pad(b, p=4):
        return (b[0] - p, b[1] - p, b[2] + p, b[3] + p)

    # -- per-frame ----------------------------------------------------------
    def step(self, dt, cur):
        w = self.world
        for o in self.balls + self.snowmen + self.animals:
            w.mark(*self._pad(o.bbox()))
        alive = set(id(p) for p in w.grounds)
        alive.update(id(p) for p in w.wins.values())
        self._step_balls(dt, cur, alive)
        self._step_snowmen(dt, cur, alive)
        if self.balls:
            self.check_snowmen()
        self._step_animals(dt, cur)
        self._step_igloos(dt, cur)
        if self.debris:
            self._step_debris(dt)
        if self.blood:
            self._step_blood(dt)
        if self.splashes:
            self._step_splashes(dt)
        # hearts / sparkles
        keep = []
        for h in self.hearts:
            w.mark(h[0] - 14, h[1] - 14, h[0] + 14, h[1] + 14)
            h[3] -= dt
            if h[3] > 0:
                h[1] += h[2] * dt
                h[0] += h[6] * dt * math.sin(h[3] * 5)
                keep.append(h)
                w.mark(h[0] - 14, h[1] - 14, h[0] + 14, h[1] + 14)
        self.hearts = keep
        for o in self.balls + self.snowmen + self.animals:
            w.mark(*self._pad(o.bbox()))

    def _land(self, o, nx, prev_bottom, new_bottom, center=None):
        """Find a pile surface crossed by the object's bottom between two frames
        (or that it is buried in, e.g. after being dropped into a drift)."""
        w = self.world
        best = None
        by = 1e18
        for p in w.buckets.get(int(nx) >> BUCKET_SHIFT, ()):
            sy = w.surface_at(p, nx)
            if sy is None:
                continue
            crossed = prev_bottom <= sy + 2 and new_bottom >= sy
            buried = (center is not None and new_bottom >= sy
                      and (p.ground or center <= p.y + p.base[int((nx - p.x0) * INV_COL)] + 1))
            if (crossed or buried) and sy < by:
                best, by = p, sy
        return best, by

    def _step_balls(self, dt, cur, alive):
        w = self.world
        bx0, by0, bx1, by1 = w.bounds
        balls = self.balls
        # the arrow pushes balls it actually touches: only the part of its motion
        # going *into* the ball counts, heavier (bigger) balls take more to move,
        # and the push is capped, so a brush nudges and a swipe rolls it a bit
        prev = self.last_cur
        self.last_cur = (cur[0], cur[1]) if cur is not None else None
        if cur is not None and self.held is None and balls:
            cx, cy, cspeed = cur
            px, py = prev if prev is not None else (cx, cy)
            seg = math.hypot(cx - px, cy - py)
            if seg > 300:
                px, py, seg = cx, cy, 0.0
            nsamp = max(1, int(seg / 6.0) + 1)
            cvx, cvy = w.cvx, w.cvy
            for b in balls:
                if b.held:
                    continue
                hit = None
                for k_ in range(1, nsamp + 1):         # along the path since last frame
                    sx = px + (cx - px) * k_ / nsamp
                    sy = py + (cy - py) * k_ / nsamp
                    for qx, qy, qr in w.cursor_circles(sx, sy):
                        dx, dy = b.x - qx, b.y - qy
                        dd = math.hypot(dx, dy) or 1.0
                        pen = b.r + qr - dd
                        if pen > 0 and (hit is None or pen > hit[0]):
                            hit = (pen, dx / dd, dy / dd)
                    if hit is not None:
                        break
                if hit is None:
                    continue
                pen, nx, ny = hit
                vn = cvx * nx + cvy * ny               # how fast the arrow moves into it
                if vn <= 30.0:
                    continue
                kmass = 1.0 / (1.0 + 0.6 * (b.r / 14.0) ** 2)
                if b.sup is None or isinstance(b.sup, Ball):
                    if vn > 900:                       # only a real swipe knocks it off a stack
                        b.sup = None
                        b.vx = nx * vn * 0.35 * kmass
                        b.vy = -100.0 - 60.0 * kmass
                    continue
                if abs(nx) > 0.15:
                    push = nx * vn * 0.55 * kmass
                    cap = 350.0 * kmass + 40.0
                    push = max(-cap, min(cap, push))
                    if push * b.vx <= 0 or abs(push) > abs(b.vx):
                        b.vx = push
                    # and it's nudged out of the arrow's way (slowly moving it by hand)
                    shift = min(pen, 6.0) * (1.0 if nx >= 0 else -1.0) * min(1.0, abs(nx) * 2.0)
                    b.rel += shift
                    b.x += shift
        for b in list(balls):
            if b.held:
                continue
            if b.safe > 0:
                b.safe -= dt
            if b.fresh > 0:
                b.fresh -= dt
            s = b.sup
            if isinstance(s, Ball):
                if s not in balls or s.held:
                    b.sup = None
                else:
                    b.x = s.x + b.rel
                    b.y = s.y - s.r * 0.8 - b.r * 0.8
                    continue
            elif s is not None:
                if id(s) not in alive:
                    b.sup = None
                else:
                    b.rel += b.vx * dt
                    b.x = s.x0 + b.rel
                    half = b.r * 0.45
                    sy = w.surface_span(s, b.x, half)
                    if sy is None:
                        b.sup = None                          # rolled off the edge
                        b.vy = 0.0
                    else:
                        # roll downhill, friction, pick up snow while rolling
                        left = w.surface_at(s, b.x - b.r * 0.6)
                        right = w.surface_at(s, b.x + b.r * 0.6)
                        if left is None:
                            left = sy + b.r
                        if right is None:
                            right = sy + b.r
                        b.vx += (right - left) / max(4.0, b.r) * 500 * dt
                        # rolling through snow brakes hard (drag + a steady friction)
                        b.vx *= math.exp(-2.4 * dt)
                        brake = 80.0 * dt
                        b.vx = 0.0 if abs(b.vx) <= brake else b.vx - math.copysign(brake, b.vx)
                        if abs(b.vx) > 8 and b.r < BALL_MAX_R:
                            got = w.scoop(s, b.x, half, min(0.4, abs(b.vx) * dt * 0.03))
                            if got:
                                b.add_snow(got * 0.9)
                        b.ang += b.vx * dt / max(3.0, b.r)
                        b.y = sy - b.r + min(3.0, b.r * 0.1)
                        if s.ground and w.pools:
                            wy = w.water_at(s, b.x)
                            if wy is not None and b.y - b.r * 0.2 > wy:
                                # it rolled / fell into the water and melts
                                self.splash(b.x, wy, 14, 0.9)
                                w.spill(b.x, wy + 4, b.volume(), 0.0, 60.0, 2.0)
                                self.remove(b)
                                continue
                        for ig in list(self.igloos.values()):
                            if ig.g is s and abs(b.x - ig.x) < ig.R + b.r * 0.7 \
                                    and (b.x - ig.x) * b.vx < 0:
                                if b.r >= 22 and abs(b.vx) > 350:
                                    self.knock_igloo(ig, ig.x + math.copysign(ig.R, b.x - ig.x),
                                                     b.y, 1 + int(b.r / 20), b.vx, 0.0)
                                b.vx = -b.vx * 0.35
                                b.x = ig.x + math.copysign(ig.R + b.r * 0.7, b.x - ig.x)
                                b.rel = b.x - s.x0
                        if self.animals and b.safe <= 0 and b.r >= 26 and abs(b.vx) > 220:
                            for a in self.animals:
                                if (a.g is s and a.squash_t is None
                                        and abs(b.x - a.x) < b.r * 0.6 + 18 * a.s):
                                    self.crush(a, b.vx)
                        # stay inside the screens
                        if b.x - b.r < bx0 and b.vx < 0 or b.x + b.r > bx1 and b.vx > 0:
                            b.vx = -b.vx * 0.3
                        continue
            # in the air
            b.air += dt
            b.vy += GRAVITY * dt
            b.vx *= max(0.0, 1.0 - 0.25 * dt)
            nx = b.x + b.vx * dt
            ny = b.y + b.vy * dt
            if nx - b.r < bx0:
                nx = bx0 + b.r
                b.vx = abs(b.vx) * 0.4
            elif nx + b.r > bx1:
                nx = bx1 - b.r
                b.vx = -abs(b.vx) * 0.4
            if self.animals and b.safe <= 0:
                self._crush_under(nx, b.y + b.r, ny + b.r, b.r * 0.5, b.vy)
                self.ball_hits_animals(nx, ny, b.r, b.vx, b.vy)
            if self.igloos:
                state, nx, ny = self._ball_vs_igloos(b, nx, ny, b.vx, b.vy)
                if state == "smash":
                    continue
            stacked = False
            if b.vy > 0 and b.fresh <= 0:
                for o in balls:
                    if o is b or o.held or o.fresh > 0 or self._supported_by(o, b):
                        continue
                    dx = nx - o.x
                    if abs(dx) < o.r * 0.75 and ny < o.y and ny + b.r >= o.y - o.r * 0.9:
                        b.sup = o
                        b.rel = max(-o.r * 0.25, min(o.r * 0.25, dx))
                        b.vx = b.vy = 0.0
                        stacked = True
                        break
            if stacked:
                continue
            if b.vy > 0:
                p, sy = self._land(b, nx, b.y + b.r, ny + b.r, ny)
                if p is not None:
                    impact = b.vy
                    if impact > 1000 or (b.thrown > 650 and impact > 450):
                        self.smash(b, p, nx, sy, b.vx, b.vy)
                        continue
                    b.thrown = 0.0
                    b.x = nx
                    b.sup = p
                    b.rel = nx - p.x0
                    b.vy = 0.0
                    b.vx *= 0.5
                    b.y = sy - b.r + 2
                    continue
            b.x, b.y = nx, ny
            if b.y - b.r > by1 + 40:
                balls.remove(b)
        # resting balls push each other apart
        for i in range(len(balls)):
            a = balls[i]
            if a.held or isinstance(a.sup, Ball) or a.sup is None:
                continue
            for j in range(i + 1, len(balls)):
                o = balls[j]
                if o.held or isinstance(o.sup, Ball) or o.sup is None:
                    continue
                dx = o.x - a.x
                dy = o.y - a.y
                mind = a.r + o.r
                if abs(dx) < mind and abs(dy) < max(a.r, o.r):
                    ov = (mind - abs(dx)) * 0.5
                    sgn = 1 if dx >= 0 else -1
                    a.rel -= sgn * ov
                    o.rel += sgn * ov
                    a.x -= sgn * ov
                    o.x += sgn * ov
                    va, vo = a.vx, o.vx
                    a.vx, o.vx = vo * 0.8, va * 0.8

    def _supported_by(self, o, b):
        """True if `o` rests (directly or indirectly) on ball `b`."""
        s = o.sup
        n = 0
        while isinstance(s, Ball) and n < 10:
            if s is b:
                return True
            s = s.sup
            n += 1
        return False

    def _step_snowmen(self, dt, cur, alive):
        w = self.world
        bx0, by0, bx1, by1 = w.bounds
        for m in list(self.snowmen):
            if m.shake > 0:
                m.shake = max(0.0, m.shake - dt * 7.0)
            if m.held:
                continue
            # a hard swipe through a snowman topples it
            if cur is not None and self.held is None and cur[2] > 1700 and m.hit(cur[0], cur[1]):
                self.break_snowman(m, w.cvx * 0.6, w.cvy * 0.3)
                continue
            s = m.sup
            if s is not None:
                if id(s) not in alive:
                    m.sup = None
                else:
                    m.x = s.x0 + m.rel
                    sy = w.surface_span(s, m.x, m.radii[0] * 0.4)
                    if sy is None:
                        m.sup = None
                    else:
                        m.y = sy + min(3.0, m.radii[0] * 0.1)
                        continue
            m.air += dt
            m.vy += GRAVITY * dt
            nx = min(max(m.x + m.vx * dt, bx0 + m.radii[0]), bx1 - m.radii[0])
            ny = m.y + m.vy * dt
            if self.animals:
                self._crush_under(nx, m.y, ny, m.radii[0] * 0.6, m.vy)
            if m.vy > 0:
                p, sy = self._land(m, nx, m.y, ny, ny - m.radii[0])
                if p is not None:
                    if m.vy > 1600:
                        m.x, m.y = nx, sy
                        self.break_snowman(m, m.vx, -m.vy * 0.2)
                        continue
                    m.x, m.y = nx, sy
                    m.sup = p
                    m.rel = nx - p.x0
                    m.vx = m.vy = 0.0
                    continue
            m.x, m.y = nx, ny
            if m.y - 200 > by1:
                self.snowmen.remove(m)

    def _step_animals(self, dt, cur):
        w = self.world
        cfg = self.cfg
        self.spawn_t += dt
        if self.spawn_t >= 1.0:
            self.spawn_t = 0.0
            visitors = [a for a in self.animals if not a.penguin]
            for g, scr in zip(w.grounds, w.screens):
                avg = sum(g.depth) / max(1, g.n)
                if avg < cfg.animal_depth * 0.5:
                    for a in self.animals:
                        if a.g is g and not a.penguin and a.state not in ("leave", "scared"):
                            a.dir = -1 if a.x - scr[0] < scr[0] + scr[2] - a.x else 1
                            a.go("leave")
                elif (cfg.animals and avg >= cfg.animal_depth and len(visitors) < cfg.max_animals
                      and random.random() < 0.09):
                    kind = random.choices(("fox", "arctic", "hare"), (0.45, 0.33, 0.22))[0]
                    if (cfg.polar_bears and not any(a.bear for a in self.animals)
                            and random.random() * 100 < cfg.bear_chance):
                        kind = "bear"
                    self.animals.append(Animal(kind, g, scr, random.random() < 0.5))
                    visitors.append(self.animals[-1])
        for a in self.animals:
            if a.state == "leave" or a.squash_t is not None:
                continue
            if a.penguin:
                if not cfg.penguins and a.state != "to_home":
                    a.go("to_home")
            elif not cfg.animals or (a.bear and not cfg.polar_bears):
                a.go("leave")
        grounds = set(id(g) for g in w.grounds)
        for a in list(self.animals):
            if id(a.g) not in grounds:
                self.animals.remove(a)
                continue
            a.update(self, dt, cur)
            if a.gone:
                self.animals.remove(a)

    # -- drawing ------------------------------------------------------------
    def paint(self, g, clip, t):
        cx0, cy0, cx1, cy1 = clip.left(), clip.top(), clip.right(), clip.bottom()

        def vis(b):
            return not (b[2] < cx0 or b[0] > cx1 or b[3] < cy0 or b[1] > cy1)

        for ig in self.igloos.values():
            if vis(ig.bbox()):
                self._paint_igloo(g, ig)
        for m in self.snowmen:
            if vis(m.bbox()):
                self._paint_snowman(g, m)
        for b in sorted(self.balls, key=lambda b: -b.y):
            if vis(b.bbox()):
                self._paint_ball(g, b.x, b.y, b.r, b.ang, shadow=b.sup is not None
                                 and not isinstance(b.sup, Ball))
        for a in self.animals:
            if vis(a.bbox()):
                a.paint(g, t)
        for x, y, vx, vy, ang, spin, bw, bh, tint in self.debris:
            if cx0 - 40 < x < cx1 + 40 and cy0 - 40 < y < cy1 + 40:
                g.save()
                g.translate(x, y)
                g.rotate(math.degrees(ang))
                g.setPen(QPen(QColor(168, 188, 220), 1.0))
                g.setBrush(QColor(int(246 - tint * 14), int(249 - tint * 10), 255))
                g.drawRect(QRectF(-bw / 2, -bh / 2, bw, bh))
                g.restore()
        if self.blood:
            g.setPen(Qt.NoPen)
            red = QColor(150, 8, 20)
            for x, y, vx, vy, r, col in self.blood:
                if cx0 - 10 < x < cx1 + 10 and cy0 - 10 < y < cy1 + 10:
                    g.setBrush(red if col is None else col)
                    g.drawEllipse(QPointF(x, y), r, r * (1.0 if col is None else 0.7))
        for h in self.hearts:
            x, y, _, life, size, kind, _ = h
            if not (cx0 - 20 < x < cx1 + 20 and cy0 - 20 < y < cy1 + 20):
                continue
            alpha = int(255 * min(1.0, life / 0.5))
            g.save()
            g.translate(x, y)
            g.setPen(Qt.NoPen)
            if kind == "heart":
                g.setBrush(QColor(236, 72, 104, alpha))
                g.drawPath(_heart_path(size))
            else:
                g.setBrush(QColor(255, 236, 140, alpha))
                g.rotate(life * 200)
                star = QPainterPath()
                for k in range(8):
                    rr = size if k % 2 == 0 else size * 0.4
                    a = k * math.pi / 4
                    pt = QPointF(math.cos(a) * rr, math.sin(a) * rr)
                    if k == 0:
                        star.moveTo(pt)
                    else:
                        star.lineTo(pt)
                star.closeSubpath()
                g.drawPath(star)
            g.restore()

    def _paint_igloo(self, g, ig):
        R, cx, cy = ig.R, ig.x, ig.y
        seam = QPen(QColor(166, 186, 218), 1.2)
        g.save()
        # entrance tunnel (once the dome is finished)
        if ig.build >= 1.0:
            dd = ig.dir
            x0, x1 = cx + dd * R * 0.55, cx + dd * R * 1.22
            h = R * 0.52
            t = QPainterPath()
            t.moveTo(x0, cy)
            t.lineTo(x0, cy - h * 0.8)
            t.quadTo(x0, cy - h, x0 + dd * h * 0.25, cy - h)
            t.lineTo(x1 - dd * h * 0.25, cy - h)
            t.quadTo(x1, cy - h, x1, cy - h * 0.8)
            t.lineTo(x1, cy)
            t.closeSubpath()
            grad = QLinearGradient(0, cy - h, 0, cy)
            grad.setColorAt(0, QColor(250, 252, 255))
            grad.setColorAt(1, QColor(212, 225, 246))
            g.setPen(seam)
            g.setBrush(QBrush(grad))
            g.drawPath(t)
            for k in (1, 2):
                xs = x0 + (x1 - x0) * k / 3.0
                g.drawLine(QPointF(xs, cy - h * 0.97), QPointF(xs, cy))
            g.drawLine(QPointF(x0, cy - h * 0.45), QPointF(x1, cy - h * 0.45))
            g.setPen(Qt.NoPen)
            g.setBrush(QColor(38, 52, 82))
            g.drawEllipse(QPointF(x1 - dd * h * 0.1, cy - h * 0.36), h * 0.16, h * 0.34)
        # dark inside, visible through missing blocks / while it's being built
        shown = int(ig.build * ig.total + 0.999)
        if shown < ig.total or ig.alive() < ig.total:
            inside = QPainterPath()
            inside.moveTo(cx - R, cy)
            inside.arcTo(QRectF(cx - R, cy - R, 2 * R, 2 * R), 180, -180)
            inside.closeSubpath()
            g.setPen(Qt.NoPen)
            g.setBrush(QColor(38, 52, 82, 235))
            g.drawPath(inside)
        g.setPen(seam)
        for idx, blk in enumerate(ig.blocks):
            if idx >= shown or not blk[3]:
                continue
            tint = blk[4]
            g.setBrush(QColor(int(246 - tint * 14), int(249 - tint * 10), 255))
            g.drawPolygon(QPolygonF([QPointF(px, py) for px, py in ig.corners(blk)]))
        # soft shading on the side away from the light
        dome = QPainterPath()
        dome.moveTo(cx - R, cy)
        dome.arcTo(QRectF(cx - R, cy - R, 2 * R, 2 * R), 180, -180)
        dome.closeSubpath()
        sh = QLinearGradient(cx - R, 0, cx + R, 0)
        sh.setColorAt(0.0, QColor(255, 255, 255, 40))
        sh.setColorAt(0.55, QColor(255, 255, 255, 0))
        sh.setColorAt(1.0, QColor(110, 130, 185, 60))
        g.setPen(Qt.NoPen)
        g.fillPath(dome, QBrush(sh))
        g.restore()

    def _paint_ball(self, g, x, y, r, ang, shadow=True):
        if shadow:
            g.setPen(Qt.NoPen)
            g.setBrush(QColor(110, 130, 170, 45))
            g.drawEllipse(QPointF(x, y + r * 0.92), r * 0.85, max(1.5, r * 0.16))
        grad = QRadialGradient(QPointF(x - r * 0.35, y - r * 0.4), r * 1.35)
        grad.setColorAt(0.0, QColor(255, 255, 255))
        grad.setColorAt(0.65, QColor(234, 241, 252))
        grad.setColorAt(1.0, QColor(196, 210, 234))
        pen = QPen(QColor(178, 195, 222, 170), 1.0)
        pen.setCosmetic(True)
        g.setPen(pen)
        g.setBrush(QBrush(grad))
        g.drawEllipse(QPointF(x, y), r, r)
        # lumps of packed snow that turn as it rolls
        g.setPen(Qt.NoPen)
        g.setBrush(QColor(212, 224, 243, 170))
        for k in range(5):
            a = ang + k * 1.2566
            rr = r * (0.5 + 0.12 * (k % 2))
            g.drawEllipse(QPointF(x + math.cos(a) * rr, y + math.sin(a) * rr * 0.9),
                          max(1.0, r * 0.13), max(1.0, r * 0.1))

    def _paint_snowman(self, g, m):
        if m.shake > 0.05:
            g.save()
            g.translate(m.x, m.y)
            g.rotate(math.sin(self.world.t * 24.0) * m.shake)
            g.translate(-m.x, -m.y)
            self._paint_snowman_body(g, m)
            g.restore()
        else:
            self._paint_snowman_body(g, m)

    def _paint_snowman_body(self, g, m):
        r0, r1, r2 = m.radii
        c0, c1, c2 = m.centers()
        x = m.x
        f = m.face
        # arms behind the middle ball
        pen = QPen(QColor(96, 62, 38), max(1.5, r1 * 0.09))
        pen.setCapStyle(Qt.RoundCap)
        g.setPen(pen)
        for side in (-1, 1):
            sx = x + side * r1 * 0.8
            ex = x + side * r1 * 2.0
            ey = c1 - r1 * (0.7 if side == f else 0.2)
            g.drawLine(QPointF(sx, c1 - r1 * 0.1), QPointF(ex, ey))
            g.drawLine(QPointF(x + side * r1 * 1.6, c1 - r1 * 0.35 - (0.12 * r1 if side == f else 0)),
                       QPointF(x + side * r1 * 1.85, ey - r1 * 0.35))
        self._paint_ball(g, x, c0, r0, 0.3)
        self._paint_ball(g, x, c1, r1, 1.7, shadow=False)
        # buttons
        g.setPen(Qt.NoPen)
        g.setBrush(QColor(36, 34, 40))
        for k in (-0.35, 0.05, 0.45):
            g.drawEllipse(QPointF(x + f * r1 * 0.12, c1 + k * r1), r1 * 0.08, r1 * 0.08)
        # scarf
        if m.scarf is not None:
            g.setBrush(m.scarf)
            g.drawRoundedRect(QRectF(x - r2 * 0.95, c2 + r2 * 0.6, r2 * 1.9, r2 * 0.38), 3, 3)
            g.drawRoundedRect(QRectF(x - f * r2 * 0.6 - r2 * 0.18, c2 + r2 * 0.75, r2 * 0.36, r2 * 1.1),
                              3, 3)
            g.setBrush(m.scarf.darker(130))
            g.drawRect(QRectF(x - f * r2 * 0.6 - r2 * 0.18, c2 + r2 * 1.6, r2 * 0.36, r2 * 0.12))
        self._paint_ball(g, x, c2, r2, 2.9, shadow=False)
        # face
        g.setPen(Qt.NoPen)
        g.setBrush(QColor(30, 30, 36))
        for ex in (-0.32, 0.18):
            g.drawEllipse(QPointF(x + f * (ex + 0.1) * r2, c2 - r2 * 0.22), r2 * 0.1, r2 * 0.11)
        for k in range(5):
            a = math.pi * (0.25 + 0.125 * k)
            g.drawEllipse(QPointF(x + f * 0.08 * r2 + math.cos(a) * r2 * 0.45,
                                  c2 + math.sin(a) * r2 * 0.4 - r2 * 0.02), r2 * 0.055, r2 * 0.055)
        nose = QPainterPath()
        nose.moveTo(x + f * r2 * 0.1, c2 - r2 * 0.08)
        nose.lineTo(x + f * r2 * 0.95, c2 + r2 * 0.02)
        nose.lineTo(x + f * r2 * 0.1, c2 + r2 * 0.12)
        nose.closeSubpath()
        g.setBrush(QColor(240, 128, 36))
        g.drawPath(nose)
        # hat
        if m.hat is not None:
            g.setBrush(m.hat)
            top = c2 - r2 * 0.78
            g.drawRoundedRect(QRectF(x - r2 * 0.95, top - r2 * 0.12, r2 * 1.9, r2 * 0.22), 2, 2)
            g.drawRect(QRectF(x - r2 * 0.6, top - r2 * 1.15, r2 * 1.2, r2 * 1.05))
            g.setBrush(QColor(200, 40, 50) if m.hat != Snowman.HATS[1] else QColor(240, 200, 60))
            g.drawRect(QRectF(x - r2 * 0.6, top - r2 * 0.36, r2 * 1.2, r2 * 0.2))


class World:
    def __init__(self, cfg):
        self.cfg = cfg
        self.flakes = []
        self.screens = []      # list of (x, y, w, h)
        self.grounds = []
        self.wins = {}         # id -> Pile
        self.order = []        # window entries bottom -> top
        self.last_entries = []
        self.buckets = {}      # x bucket -> [pile, ...]
        self.dirty = set()
        self.t = 0.0
        self.spawn_acc = 0.0
        self.melt_acc = 0.0
        self.cursor = None     # (x, y)
        self.cursor_t = 0.0
        self.cvx = self.cvy = 0.0
        self.dig_prev = None
        self.cur_hist = []
        self.bounds = (0, 0, 1, 1)
        self.sprites = {}
        self.total_width = 1920
        self.plows = []
        self.pools = {}        # id(ground pile) -> list of water pools in pits
        self.pool_t = 0.0
        self.glints = []
        self.glint_acc = 0.0
        self.fun = Fun(self)

    # -- setup --------------------------------------------------------------
    def set_screens(self, rects):
        self.screens = rects
        self.grounds = [Pile(x, y + h, w, True, self.cfg.ground_depth) for (x, y, w, h) in rects]
        if rects:
            self.bounds = (min(r[0] for r in rects), min(r[1] for r in rects),
                           max(r[0] + r[2] for r in rects), max(r[1] + r[3] for r in rects))
            self.total_width = sum(r[2] for r in rects)
        self.recompute_exposure()
        self.mark_all()

    def profile(self, p):
        """Landing shape for a window/panel pile: top offset, side insets, rounded corners."""
        if p.ground:
            return
        c = self.cfg
        dock = p.flags & FL_DOCK
        top = float(c.panel_top if dock else c.win_top)
        side = float(c.panel_side if dock else c.win_side)
        rad = float(c.panel_corner if dock else c.win_corner)
        n = p.n
        width = n * COL
        base = [top] * n
        if rad > 0:
            for i in range(n):
                x = i * COL + COL * 0.5
                dd = min(x - side, width - side - x)
                if 0 <= dd < rad:
                    k = rad - dd
                    base[i] = top + rad - math.sqrt(max(0.0, rad * rad - k * k))
        p.base = base
        p.top = top
        p.bmax = max(base) if base else top
        lo = int(math.ceil(side * INV_COL))
        p.lo = max(0, min(n, lo))
        p.hi = max(p.lo, n - lo)
        p.cap = c.window_depth
        p.path = None

    def reconfigure(self):
        """Called when landing/depth settings change."""
        for g in self.grounds:
            g.cap = self.cfg.ground_depth
        self.set_windows(self.last_entries, self.t_now(), reprofile=True)
        self.mark_all()

    def t_now(self):
        return time.monotonic()

    def mark_all(self):
        x0, y0, x1, y1 = self.bounds
        self.mark(x0, y0, x1, y1)

    def mark(self, x0, y0, x1, y1):
        d = self.dirty
        for ty in range(int(y0) >> TSHIFT, (int(y1) >> TSHIFT) + 1):
            for tx in range(int(x0) >> TSHIFT, (int(x1) >> TSHIFT) + 1):
                d.add((tx, ty))

    def mark_pile(self, p, full=False):
        top = p.y - max(p.maxd, max(p.depth) if full else p.maxd, p.cap * 0.2) - 4
        bot = p.y + p.bmax + 3
        if full or p.dlo is None:
            self.mark(p.x0 - 4, top, p.x0 + p.n * COL + 4, bot)
        else:
            self.mark(p.x0 + p.dlo * COL - 6, top - p.cap, p.x0 + (p.dhi + 1) * COL + 6, bot)
        p.dlo = p.dhi = None

    def clear(self):
        for p in self.grounds + list(self.wins.values()):
            p.depth = [0.0] * p.n
            p.path = None
        self.flakes = []
        self.fun.clear()
        self.mark_all()

    # -- surface queries (used by snowballs and animals) ----------------------
    def surface_at(self, p, x):
        i = int((x - p.x0) * INV_COL)
        if i < 0 or i >= p.n or not p.exposed[i]:
            return None
        return p.y + p.base[i] - p.depth[i]

    def surface_span(self, p, x, half):
        """Highest snow surface under [x-half, x+half]; None if x itself isn't on p."""
        i = int((x - p.x0) * INV_COL)
        if i < 0 or i >= p.n or not p.exposed[i]:
            return None
        lo = max(0, int((x - half - p.x0) * INV_COL))
        hi = min(p.n - 1, int((x + half - p.x0) * INV_COL))
        best = None
        d, b, ex = p.depth, p.base, p.exposed
        for j in range(lo, hi + 1):
            if ex[j]:
                y = p.y + b[j] - d[j]
                if best is None or y < best:
                    best = y
        return best

    def scoop(self, p, x, half, per_col):
        """Take up to `per_col` depth from each column under [x-half, x+half]."""
        lo = max(0, int((x - half - p.x0) * INV_COL))
        hi = min(p.n - 1, int((x + half - p.x0) * INV_COL))
        got = 0.0
        d, ex = p.depth, p.exposed
        for j in range(lo, hi + 1):
            if ex[j] and d[j] > 0.0:
                take = min(d[j], per_col)
                d[j] -= take
                got += take
        if got:
            p.touch(lo, hi)
            self.wake(p, lo - 1, hi + 1)
        return got

    def stain(self, p, x, half, amount):
        """Turn the snow around x red. Stains are permanent: they stay on the
        surface under new snow and after the plow clears the snow away."""
        lo = max(0, int((x - half - p.x0) * INV_COL))
        hi = min(p.n - 1, int((x + half - p.x0) * INV_COL))
        if hi < lo:
            return
        mid = (lo + hi) * 0.5
        span = max(1.0, (hi - lo) * 0.5 + 1)
        st = p.stain
        for j in range(lo, hi + 1):
            st[j] = min(1.0, st[j] + amount * (1.0 - abs(j - mid) / span * 0.7))
        p.stained = True
        p.touch(lo, hi)

    def paint_stain(self, painter, p):
        """Red bands that follow the snow surface. Drawn in a few strength levels,
        each level as smooth polygons, so stains have soft, layered edges."""
        d, b, st, ex, n = p.depth, p.base, p.stain, p.exposed, p.n
        surf = [0.0] * n
        for i in range(n):
            a = d[i - 1] if i > 0 else d[i]
            c = d[i + 1] if i + 1 < n else d[i]
            surf[i] = b[i] - (a + 2 * d[i] + c) * 0.25
        for level in (0.05, 0.3, 0.6, 0.85):
            path = QPainterPath()
            i = 0
            while i < n:
                if st[i] < level or not ex[i]:
                    i += 1
                    continue
                j = i
                while j < n and st[j] >= level and ex[j]:
                    j += 1
                top = []
                bot = []
                for k in range(i, j):
                    x = k * COL + COL * 0.5
                    h = surf[k]
                    thick = max(1.5, min(b[k] - h + 1.0, 2.0 + 13.0 * st[k]))
                    top.append(QPointF(x, h - 0.5))
                    bot.append(QPointF(x, h + thick))
                top.insert(0, QPointF(i * COL, top[0].y() + 1.0))
                top.append(QPointF(j * COL, top[-1].y() + 1.0))
                path.addPolygon(QPolygonF(top + bot[::-1]))
                path.closeSubpath()
                i = j
            if not path.isEmpty():
                painter.fillPath(path, QColor(150, 8, 20, 70 if level < 0.5 else 85))

    def ground_depth_at(self, g, x):
        i = int((x - g.x0) * INV_COL)
        return g.depth[i] if 0 <= i < g.n else 0.0

    # -- particles ----------------------------------------------------------
    def sprite(self, r, alpha=1.0):
        size_key = max(2, min(24, int(round(r * 2))))
        ab = max(1, min(4, int(round(alpha * 4))))
        key = (size_key, ab)
        s = self.sprites.get(key)
        if s is None:
            a = ab / 4.0
            rr = size_key / 2.0
            dpr = 2
            size = int(math.ceil(rr * 2 + 2))
            img = QImage(size * dpr, size * dpr, QImage.Format_ARGB32_Premultiplied)
            img.fill(Qt.transparent)
            img.setDevicePixelRatio(dpr)
            p = QPainter(img)
            p.setRenderHint(QPainter.Antialiasing)
            g = QRadialGradient(QPointF(size / 2, size / 2), rr + 0.6)
            g.setColorAt(0.0, QColor(255, 255, 255, int(255 * a)))
            g.setColorAt(0.55, QColor(250, 252, 255, int(235 * a)))
            g.setColorAt(1.0, QColor(235, 242, 255, 0))
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(g))
            p.drawEllipse(QPointF(size / 2, size / 2), rr + 0.6, rr + 0.6)
            p.end()
            s = (QPixmap.fromImage(img), size / 2.0)
            self.sprites[key] = s
        return s

    def new_flake(self, x, y, r, chunk, vx=0.0, vy=0.0, vol=None, base_r=None, z=1.0):
        """z is depth: 1 = near (big, fast, bright), smaller = further away."""
        f = Flake()
        f.x, f.y, f.vx, f.vy, f.r = x, y, vx, vy, r
        f.vol = vol if vol is not None else math.pi * r * r * PACK * INV_COL
        f.phase = random.random() * 6.283
        f.fq = 0.6 + random.random() * 1.5         # personal flutter rhythm
        f.chunk = chunk
        br = r if base_r is None else base_r
        if chunk:
            f.wob = 4 + random.random() * 6
            f.term = 300 + br * 40 + random.random() * 90    # clumps drop much faster than flakes
            f.k = 2.2
        else:
            f.wob = (8 + random.random() * 20) * (0.55 + 0.45 * z)
            f.term = (26 + br * 19 + random.random() * 16) * (0.5 + 0.5 * z)
            f.k = 1.1 + 2.2 / (0.6 + br)           # small flakes follow the air more
        f.spr = self.sprite(r, 1.0 if chunk else 0.45 + 0.55 * z)
        return f

    def spawn(self):
        tw = self.total_width
        pick = random.random() * tw
        for (sx, sy, sw, sh) in self.screens:
            if pick < sw:
                break
            pick -= sw
        drift = self.cfg.wind * 12 / max(0.2, self.cfg.speed)
        x = sx + random.random() * (sw + abs(drift)) - max(0.0, drift)
        br = 0.9 + 2.3 * random.random() ** 1.8
        z = 1.0 - max(0.0, min(1.0, self.cfg.parallax)) * 0.6 * random.random()
        f = self.new_flake(x, sy - 6 - random.random() * 30, br * self.cfg.size * (0.5 + 0.5 * z),
                           False, vy=(20 + random.random() * 20) * self.cfg.speed * z,
                           base_r=br, z=z)
        self.flakes.append(f)

    def prewarm(self):
        """Fill the sky so it's already snowing when the program starts."""
        if not self.screens or self.cfg.amount <= 0 or self.flakes:
            return
        bx0, by0, bx1, by1 = self.bounds
        fall = (by1 - by0) / (40.0 * max(0.2, self.cfg.speed))
        n = int(min(MAX_FLAKES * 0.5, self.cfg.amount * self.total_width / 1920.0 * fall))
        for _ in range(n):
            self.spawn()
            self.flakes[-1].y = by0 + random.random() * (by1 - by0) * 0.92

    def spill(self, x, y, amount, vx, vy, spread=1.0):
        """Turn `amount` of pile depth (one column) into flying snow chunks.
        Snow is conserved: every bit removed from a pile comes back as a chunk."""
        if amount <= 0.01:
            return
        room = MAX_TOTAL - len(self.flakes)
        if room <= 0:
            # far too much flying already: hand the snow to an existing chunk
            for f in reversed(self.flakes):
                if f.chunk:
                    f.vol += amount
                    return
            return
        cnt = max(1, min(int(amount / 2.2 + random.random()), room, 40))
        vol = amount / cnt
        # chunk size matches the amount of snow it carries
        r_vol = math.sqrt(vol * COL / (math.pi * PACK))
        for _ in range(cnt):
            r = max(0.8, min(4.0, r_vol * (0.85 + random.random() * 0.3)))
            f = self.new_flake(x + (random.random() - 0.5) * COL * 2 * spread,
                               y - random.random() * 3 * spread, r, True,
                               vx + (random.random() - 0.5) * 70 * spread,
                               vy - random.random() * 50 * spread, vol)
            self.flakes.append(f)

    # -- piles --------------------------------------------------------------
    def settle(self, p, start):
        """Wake a column up: the flow step lets its snow slump into place over the
        next frames instead of snapping there instantly."""
        if 0 <= start < p.n:
            p.active.add(start)

    def settle_now(self, p, start, block_lo=-1, block_hi=-2):
        """Instant local avalanche (used where snow is dumped in one go, e.g. the
        wedge the cursor pushes ahead of it). Columns block_lo..block_hi are
        where the cursor is: snow can't slide back into them."""
        d, b, ex, n = p.depth, p.base, p.exposed, p.n
        base_idx = int(p.x0 * INV_COL)
        stack = [start]
        guard = 0
        while stack and guard < 500:
            guard += 1
            i = stack.pop()
            for j in (i - 1, i + 1):
                if j < 0 or j >= n or not ex[j] or block_lo <= j <= block_hi:
                    continue
                di = d[i]
                if di <= 0.0:
                    break
                diff = (di - b[i]) - (d[j] - b[j])
                sl = SLOPE_TAB[(base_idx + min(i, j)) & 4095]
                pk = p.packed
                if pk[i] > 0.05 and shelf_edge(d, b, ex, n, i, j, 1.5):
                    sl += COHESION * max(pk[i], pk[j])
                if diff > sl:
                    amt = min(di, (diff - sl) * 0.5 + 0.01)
                    d[i] = di - amt
                    d[j] += amt
                    p.touch(min(i, j), max(i, j))
                    stack.append(j)
                    stack.append(i)
        p.active.add(start)

    def deposit_spread(self, p, j, side, amt, width, block=None):
        """Drop pushed snow as a wedge starting at column j and tapering off in the
        push direction, so it builds a mound that moves forward (not a thin pillar)."""
        cols = []
        jj = j
        while len(cols) < width and 0 <= jj < p.n and p.exposed[jj]:
            cols.append(jj)
            jj += side
        if not cols:
            return False
        weights = [width - k for k in range(len(cols))]
        tot = float(sum(weights))
        d = p.depth
        for c, wgt in zip(cols, weights):
            d[c] += amt * wgt / tot
            p.packed[c] = 1.0
        p.touch(min(cols), max(cols))
        for c in cols:
            if block:
                self.settle_now(p, c, block[0], block[1])
            else:
                self.settle_now(p, c)
        return True

    def wake(self, p, lo, hi):
        lo = max(0, lo)
        hi = min(p.n - 1, hi)
        if hi - lo < 400:
            p.active.update(range(lo, hi + 1))

    def flow(self, dt):
        """Granular snow: steeper-than-it-can-hold slopes slump gradually, steep
        walls crumble and drop clumps, and edges of windows shed their overhang."""
        rate = min(1.0, 13.0 * dt)
        budget = 9000
        for p in self.grounds + list(self.wins.values()):
            if not p.active:
                continue
            act = p.active
            p.active = set()
            d, b, ex, n = p.depth, p.base, p.exposed, p.n
            ground = p.ground
            base_idx = int(p.x0 * INV_COL)
            for i in act:
                budget -= 1
                if budget < 0:
                    p.active.add(i)
                    continue
                if i >= n:
                    continue
                for j in (i - 1, i + 1):
                    di = d[i]
                    if di <= 0.0:
                        break
                    if j < 0 or j >= n or not ex[j]:
                        if ground or di <= EDGE_HOLD:
                            continue
                        amt = (di - EDGE_HOLD) * min(1.0, 0.6 + rate)
                        d[i] = di - amt
                        side = -1 if j < i else 1
                        self.spill(p.x0 + i * COL + COL * 0.5 + side * COL, p.y + b[i] - d[i],
                                   amt, side * (25 + random.random() * 30), 10, 0.5)
                        p.touch(i)
                        continue
                    diff = (di - b[i]) - (d[j] - b[j])
                    sl = SLOPE_TAB[(base_idx + min(i, j)) & 4095]
                    if -diff > sl:
                        p.active.add(j)        # a too-steep wall above us: wake it up
                        p.active.add(i)
                        continue
                    # packed snow holds a steep wall if there's snow behind it;
                    # a lone spike has nothing to lean on and falls over
                    pk = p.packed
                    if pk[i] > 0.05 and shelf_edge(d, b, ex, n, i, j, 1.5):
                        sl += COHESION * max(pk[i], pk[j])
                    if diff > sl:
                        excess = diff - sl
                        amt = min(di, excess * 0.5 * rate + 0.02)
                        if excess > sl * 4 and amt > 0.8 and random.random() < 0.25:
                            # a steep wall crumbles: a clump breaks off and tumbles down
                            chunk = amt * 0.6
                            d[i] -= chunk
                            self.spill(p.x0 + (j + 0.5) * COL, p.y + b[i] - d[i], chunk,
                                       (j - i) * (30 + random.random() * 40), -10, 0.3)
                            amt -= chunk
                        d[i] -= amt
                        d[j] += amt
                        p.touch(min(i, j), max(i, j))
                        p.active.add(i)
                        p.active.add(j)
                # sharp peaks sag into rounded mounds, like real snow
                if 0 < i < n - 1 and ex[i - 1] and ex[i + 1] and d[i] > 0.0:
                    hi_ = d[i] - b[i]
                    sl0 = SLOPE_TAB[(base_idx + i) & 4095] * 0.6
                    ea = hi_ - (d[i - 1] - b[i - 1]) - sl0
                    eb = hi_ - (d[i + 1] - b[i + 1]) - sl0
                    if ea > 0.05 and eb > 0.05:
                        ma = min(ea * 0.25 * rate, d[i] * 0.25)
                        mb = min(eb * 0.25 * rate, d[i] * 0.25)
                        d[i] -= ma + mb
                        d[i - 1] += ma
                        d[i + 1] += mb
                        p.touch(i - 1, i + 1)
                        p.active.update((i - 1, i, i + 1))

    def wind_drift(self, wind):
        """Strong gusts push the loose top layer of the ground snow downwind,
        building drifts and blowing wisps of powder off the crests."""
        w_abs = abs(wind)
        if w_abs < 18:
            return
        k = min(1.0, (w_abs - 18) / 40.0)
        side = 1 if wind > 0 else -1
        for p in self.grounds:
            n = p.n
            d = p.depth
            for _ in range(int(n * 0.08 * k) + 1):
                i = random.randrange(n)
                if i + side < 0 or i + side >= n or d[i] < 1.0 or d[i] < d[i + side] - 1.0:
                    continue                      # nothing loose, or sheltered from the wind
                # grains hop a few columns downwind, stopping early against a rise
                j = i
                for _hop in range(random.randint(2, 10)):
                    nj = j + side
                    if nj < 0 or nj >= n or d[nj] > d[i] + 2.0:
                        break
                    j = nj
                if j == i:
                    continue
                amt = min(d[i] - 0.5, 0.6 * k)
                d[i] -= amt
                if random.random() < 0.08 * k and len(self.flakes) < MAX_TOTAL:
                    f = self.new_flake(p.x0 + (i + 0.5) * COL, p.y - d[i] - 1,
                                       0.9 + random.random() * 0.8, False,
                                       vx=wind * 1.5, vy=-40 - random.random() * 50, vol=amt)
                    self.flakes.append(f)
                else:
                    d[j] += amt
                    p.active.add(j)
                p.active.add(i)
                p.touch(min(i, j), max(i, j))

    # -- water in deep pits ------------------------------------------------
    def _find_pools(self, g):
        """Where would water collect in this ground snow? (level = the lower of the
        highest snow to the left and to the right, like rain filling a valley)"""
        key = id(g)
        old = self.pools.get(key, [])
        new = []
        if self.cfg.water:
            h = g.depth
            n = g.n
            lm = [0.0] * n
            rm = [0.0] * n
            m = 0.0
            for i in range(n):
                if h[i] > m:
                    m = h[i]
                lm[i] = m
            m = 0.0
            for i in range(n - 1, -1, -1):
                if h[i] > m:
                    m = h[i]
                rm[i] = m
            i = 0
            while i < n:
                lvl = min(lm[i], rm[i])
                if lvl - h[i] < 1.0:
                    i += 1
                    continue
                j = i
                deep = 0.0
                bottom = h[i]
                while j < n and min(lm[j], rm[j]) - h[j] >= 1.0:
                    deep = max(deep, min(lm[j], rm[j]) - h[j])
                    bottom = min(bottom, h[j])
                    j += 1
                if (j - i) * COL >= 120 and deep >= self.cfg.water_depth:
                    pl = {"g": g, "lo": i, "hi": j - 1, "L": lvl - 3.0, "cur": bottom, "bottom": bottom}
                    for o in old:
                        if o["lo"] <= j and o["hi"] >= i:
                            pl["cur"] = o["cur"]
                            o["matched"] = True
                            break
                    new.append(pl)
                i = j
        # pools that no longer qualify drain away instead of vanishing
        for o in old:
            if not o.get("matched") and o["cur"] > o["bottom"] + 1.0:
                o["L"] = o["bottom"] - 5.0
                new.append(o)
            o.pop("matched", None)
        for o in old:
            self._mark_pool(o)
        self.pools[key] = new

    def _mark_pool(self, pl):
        g = pl["g"]
        self.mark(g.x0 + pl["lo"] * COL - 4, g.y - max(pl["L"], pl["cur"]) - 6,
                  g.x0 + (pl["hi"] + 1) * COL + 4, g.y + 2)

    def update_pools(self, dt):
        self.pool_t += dt
        if self.pool_t >= 0.4:
            self.pool_t = 0.0
            for g in self.grounds:
                self._find_pools(g)
            live = set(id(g) for g in self.grounds)
            for k in list(self.pools):
                if k not in live:
                    del self.pools[k]
        for key, pools in self.pools.items():
            keep = []
            for pl in pools:
                if pl["cur"] < pl["L"]:
                    pl["cur"] = min(pl["L"], pl["cur"] + 10.0 * dt)     # fills slowly
                else:
                    pl["cur"] = max(pl["L"], pl["cur"] - 40.0 * dt)     # drains faster
                if pl["cur"] > pl["bottom"] - 4.0 or pl["L"] > pl["bottom"]:
                    keep.append(pl)
                self._mark_pool(pl)
            pools[:] = keep

    def water_at(self, g, x):
        """Water surface y at x if there's water over the snow there, else None."""
        pools = self.pools.get(id(g))
        if not pools:
            return None
        i = int((x - g.x0) * INV_COL)
        if i < 0 or i >= g.n:
            return None
        for pl in pools:
            if pl["lo"] <= i <= pl["hi"] and g.depth[i] < pl["cur"] - 0.5:
                return g.y - pl["cur"]
        return None

    def water_spans(self, g):
        """(x_left, x_right, surface_y) for each stretch of open water on this ground."""
        out = []
        d = g.depth
        for pl in self.pools.get(id(g), ()):
            cur = pl["cur"]
            i = pl["lo"]
            while i <= pl["hi"]:
                if d[i] >= cur - 0.5:
                    i += 1
                    continue
                j = i
                while j <= pl["hi"] and d[j] < cur - 0.5:
                    j += 1
                if (j - i) * COL >= 40:
                    out.append((g.x0 + i * COL, g.x0 + j * COL, g.y - cur))
                i = j
        return out

    def paint_water(self, painter, clip):
        t = self.t
        for pools in self.pools.values():
            for pl in pools:
                g = pl["g"]
                cur = pl["cur"]
                d = g.depth
                x0 = g.x0 + pl["lo"] * COL
                if x0 > clip.right() + 8 or g.x0 + (pl["hi"] + 1) * COL < clip.left() - 8:
                    continue
                body = QPainterPath()
                line = QPainterPath()
                i = pl["lo"]
                while i <= pl["hi"]:
                    if d[i] >= cur - 0.5:
                        i += 1
                        continue
                    j = i
                    while j <= pl["hi"] and d[j] < cur - 0.5:
                        j += 1
                    top, bot = [], []
                    for k in range(i, j):
                        x = g.x0 + (k + 0.5) * COL
                        wave = 1.3 * math.sin(x * 0.045 + t * 2.1) + 0.6 * math.sin(x * 0.11 - t * 3.3)
                        top.append(QPointF(x, g.y - cur + wave))
                        a = d[k - 1] if k > 0 else d[k]
                        c = d[k + 1] if k + 1 < g.n else d[k]
                        bot.append(QPointF(x, g.y - (a + 2 * d[k] + c) * 0.25 + 1))
                    if len(top) >= 2:
                        body.addPolygon(QPolygonF(top + bot[::-1]))
                        body.closeSubpath()
                        line.addPolygon(QPolygonF(top))
                    i = j
                if body.isEmpty():
                    continue
                grad = QLinearGradient(0, g.y - cur, 0, g.y - pl["bottom"])
                grad.setColorAt(0.0, QColor(70, 130, 200, 165))
                grad.setColorAt(1.0, QColor(18, 45, 100, 215))
                painter.setPen(Qt.NoPen)
                painter.fillPath(body, QBrush(grad))
                pen = QPen(QColor(205, 232, 255, 200), 1.4)
                painter.setPen(pen)
                painter.setBrush(Qt.NoBrush)
                painter.drawPath(line)
        painter.setPen(Qt.NoPen)

    def step_glints(self, dt):
        """Sparkles that twinkle on the snow surface."""
        keep = []
        for gl in self.glints:
            self.mark(gl[0] - 6, gl[1] - 6, gl[0] + 6, gl[1] + 6)
            gl[2] -= dt
            if gl[2] > 0:
                keep.append(gl)
        self.glints = keep
        self.glint_acc += dt * 4.0 * self.total_width / 1920.0
        piles = self.grounds + list(self.wins.values())
        while self.glint_acc >= 1.0 and piles:
            self.glint_acc -= 1.0
            p = random.choice(self.grounds) if random.random() < 0.8 or not self.wins else random.choice(piles)
            i = random.randrange(p.n)
            if p.exposed[i] and p.depth[i] > 2.0:
                self.glints.append([p.x0 + (i + 0.5) * COL, p.y + p.base[i] - p.depth[i] + 1.5,
                                    0.7, 1.4 + random.random() * 1.6])

    def paint_glints(self, painter, clip):
        cx0, cy0, cx1, cy1 = clip.left() - 6, clip.top() - 6, clip.right() + 6, clip.bottom() + 6
        for x, y, life, size in self.glints:
            if not (cx0 < x < cx1 and cy0 < y < cy1):
                continue
            ph = max(0.0, 1.0 - abs(life - 0.35) / 0.35)
            if ph <= 0.05:
                continue
            r = size * ph * 2.2
            pen = QPen(QColor(255, 255, 255, int(235 * ph)), 1.0)
            painter.setPen(pen)
            painter.drawLine(QPointF(x - r, y), QPointF(x + r, y))
            painter.drawLine(QPointF(x, y - r), QPointF(x, y + r))
        painter.setPen(Qt.NoPen)

    def land(self, p, i, f):
        d = p.depth
        fill = d[i] / p.cap if p.cap > 0 else 2.0
        # snow that came off a pile always lands again; only new snowfall is
        # limited by the max depth (it packs into the pile instead)
        if f.chunk or fill < 0.6 or random.random() > fill ** 3:
            v = f.vol
            ex = p.exposed
            # spread each flake a little so piles build up smoothly
            if 0 < i < p.n - 1 and ex[i - 1] and ex[i + 1]:
                d[i - 1] += v * 0.25
                d[i + 1] += v * 0.25
                d[i] += v * 0.5
                p.touch(i - 1, i + 1)
            else:
                d[i] += v
                p.touch(i)
            if d[i] > p.maxd:
                p.maxd = d[i]
            if p.packed[i] > 0.0:
                p.packed[i] *= 0.85              # fresh powder on top
            self.settle(p, i)

    def drop_all(self, p, vx=0.0, vy=0.0):
        d = p.depth
        for i in range(p.n):
            if d[i] > 0.05:
                self.spill(p.x0 + i * COL + COL * 0.5, p.y + p.base[i] - d[i] * 0.5, d[i],
                           vx, vy, 0.6)
                d[i] = 0.0
        p.path = None

    def recompute_exposure(self):
        order = self.order
        wins = self.wins
        screens = self.screens
        for idx, e in enumerate(order):
            p = wins.get(e[0])
            if p is None:
                continue
            n = p.n
            ty = p.y + p.top - 1
            exp = [False] * n
            for (sx, sy, sw, sh) in screens:
                if sy <= ty < sy + sh:
                    a = max(0, int(math.ceil((sx - p.x0) * INV_COL)))
                    b = min(n, int((sx + sw - p.x0) * INV_COL))
                    if b > a:
                        exp[a:b] = [True] * (b - a)
            for e2 in order[idx + 1:]:
                x2, y2, w2, h2 = e2[1], e2[2], e2[3], e2[4]
                if y2 <= ty + 1 and y2 + h2 >= ty - 10:
                    a = max(0, int((x2 - p.x0) * INV_COL))
                    b = min(n, int(math.ceil((x2 + w2 - p.x0) * INV_COL)))
                    if b > a:
                        exp[a:b] = [False] * (b - a)
            if p.lo > 0:
                exp[:p.lo] = [False] * p.lo
            if p.hi < n:
                exp[p.hi:] = [False] * (n - p.hi)
            d = p.depth
            changed = False
            for i in range(n):
                if not exp[i] and d[i] > 0.0:
                    if d[i] > 0.05:
                        self.spill(p.x0 + i * COL + COL * 0.5, p.y + p.base[i] - d[i] * 0.5,
                                   d[i], 0, 0, 0.5)
                    d[i] = 0.0
                    changed = True
            if changed or exp != p.exposed:
                p.exposed = exp
                p.path = None
                self.mark_pile(p, True)
        # collision buckets
        buckets = {}
        for p in self.grounds + [wins[e[0]] for e in order if e[0] in wins]:
            for b in range((int(p.x0) >> BUCKET_SHIFT), (int(p.x0 + p.n * COL) >> BUCKET_SHIFT) + 1):
                buckets.setdefault(b, []).append(p)
        self.buckets = buckets

    def set_windows(self, entries, now, reprofile=False):
        cfg = self.cfg
        self.last_entries = entries
        seen = set()
        for e in entries:
            wid, x, y, w, h, fl = e
            if not (cfg.on_panels if fl & FL_DOCK else cfg.on_windows):
                continue
            seen.add(wid)
            p = self.wins.get(wid)
            if p is None:
                p = Pile(x, y, w, False, cfg.window_depth)
                p.t = now
                p.flags = fl
                self.profile(p)
                self.wins[wid] = p
            else:
                dx, dy = x - p.x0, y - p.y
                if dx or dy:
                    self.mark_pile(p, True)
                    dt = min(max(now - p.t, 1 / 240.0), 0.25)
                    vx, vy = dx / dt, dy / dt
                    if now - p.t > 0.25:      # window was resting before this move
                        p.vx = p.vy = 0.0
                    speed = math.hypot(vx, vy)
                    jolt = math.hypot(vx - p.vx, vy - p.vy)
                    # snow has inertia: when the window speeds up or slows down
                    # sideways, its snow slides the other way and spills off the side
                    dvx = vx - p.vx
                    p.slide = max(-1600.0, min(1600.0, p.slide - dvx * 0.55 * cfg.shake))
                    self.fun.window_jolt(p, dvx)
                    p.vx, p.vy = vx, vy
                    p.x0, p.y = x, y
                    # fast drags slowly blow snow off, sudden jolts/shakes knock it off
                    sh = cfg.shake
                    f_speed = 1.0 - math.exp(-sh * max(0.0, speed - 350) / 450.0 * dt)
                    f_jolt = min(0.7, sh * max(0.0, jolt - 900) / 5000.0)
                    frac = 1.0 - (1.0 - f_speed) * (1.0 - f_jolt)
                    if vy < -150:             # moving up packs snow down
                        frac *= 0.5
                    self.shake(p, frac, vx, vy)
                    p.path = None
                n = max(1, int(w // COL))
                if n != p.n:
                    self.mark_pile(p, True)
                    if n < p.n:
                        for k, dd in enumerate(p.depth[n:]):
                            if dd > 0.05:
                                self.spill(p.x0 + (n + k) * COL, p.y - dd, dd, 0, 0, 0.5)
                        p.depth = p.depth[:n]
                        p.stain = p.stain[:n]
                        p.packed = p.packed[:n]
                        p.exposed = p.exposed[:n]
                    else:
                        p.depth += [0.0] * (n - p.n)
                        p.stain += [0.0] * (n - p.n)
                        p.packed += [0.0] * (n - p.n)
                        p.exposed += [True] * (n - p.n)
                    p.n = n
                    reprofile_this = True
                else:
                    reprofile_this = reprofile
                if (fl & FL_DOCK) != (p.flags & FL_DOCK):
                    reprofile_this = True
                p.flags = fl
                if reprofile_this:
                    self.mark_pile(p, True)
                    self.profile(p)
            p.t, p.w, p.h, p.flags = now, w, h, fl
        for wid in list(self.wins):
            if wid not in seen:
                p = self.wins.pop(wid)
                self.mark_pile(p, True)
                self.drop_all(p, 0, 20)
        self.order = list(entries)
        self.recompute_exposure()
        for p in self.wins.values():
            self.mark_pile(p, True)

    def shake(self, p, frac, vx, vy):
        frac = min(0.9, frac)
        if frac > 0.25:
            self.fun.knock(p, vx, vy)
        if frac <= 0.005:
            return
        d = p.depth
        # snow keeps some of the window's momentum, but not all of it
        svx = max(-260.0, min(260.0, vx * 0.12))
        svy = max(-220.0, min(60.0, vy * 0.25))
        for i in range(p.n):
            if d[i] > 0.1:
                amt = d[i] * frac
                d[i] -= amt
                self.spill(p.x0 + i * COL + COL * 0.5, p.y + p.base[i] - d[i] - 1, amt,
                           svx * (0.4 + random.random() * 0.6),
                           svy - 20 - random.random() * 70, 1.0)
        p.touch(0, p.n - 1)

    def slide_snow(self, p, dt):
        """Move a window's snow sideways by its slide speed; what slides past
        the end of the window falls off."""
        shift = p.slide * dt
        p.slide *= math.exp(-5.0 * dt)
        f_total = abs(shift) * INV_COL
        if f_total < 0.01:
            return
        step = 1 if shift > 0 else -1
        d, ex, n, b = p.depth, p.exposed, p.n, p.base
        moved = False
        while f_total > 1e-6:
            f = min(1.0, f_total)
            f_total -= f
            old = d[:]
            for i in range(n):
                if old[i] <= 0.0 or not ex[i]:
                    continue
                mv = old[i] * f
                d[i] -= mv
                j = i + step
                if 0 <= j < n and ex[j]:
                    d[j] += mv
                else:
                    self.spill(p.x0 + (i + 0.5 + step) * COL, p.y + b[i] - old[i] * 0.5, mv,
                               step * (60 + abs(p.slide) * 0.4) + p.vx * 0.5, -30, 0.6)
                moved = True
        if moved:
            p.touch(0, n - 1)

    def melt(self, amount):
        for p in self.grounds + list(self.wins.values()):
            d = p.depth
            hit = False
            for i in range(p.n):
                if d[i] > 0.0:
                    d[i] = max(0.0, d[i] - amount)
                    hit = True
            if hit:
                p.path = None
                p.touch(0, p.n - 1)

    def compact(self, dt):
        """Drifts pushed far above the max depth slowly pack down to it."""
        k = 1.0 - math.exp(-0.35 * dt)
        fade = math.exp(-dt / 30.0)              # pushed snow slowly loses its packing
        for p in self.grounds + list(self.wins.values()):
            pk = p.packed
            for i in range(p.n):
                if pk[i] > 0.0:
                    pk[i] = pk[i] * fade if pk[i] > 0.02 else 0.0
            lim = p.cap * 1.2
            d = p.depth
            if lim <= 0 or max(d) <= lim:
                continue
            for i in range(p.n):
                if d[i] > lim:
                    d[i] -= (d[i] - lim) * k
            p.touch(0, p.n - 1)

    def point_in_window(self, x, y):
        for e in self.order:
            if e[5] & FL_DOCK:
                continue
            if e[1] <= x < e[1] + e[3] and e[2] <= y < e[2] + e[4]:
                return True
        return False

    # -- cursor -------------------------------------------------------------
    def set_cursor(self, x, y, now):
        """Track the cursor. Its speed is measured over the last ~80 ms rather than
        between two neighbouring updates: positions can arrive in bursts (KWin on
        Wayland), and a 1 ms gap between two updates would fake a huge speed."""
        h = self.cur_hist
        if self.cursor is not None and now - self.cursor_t >= 0.25:
            h.clear()
            self.cvx = self.cvy = 0.0
        h.append((now, x, y))
        while len(h) > 2 and now - h[0][0] > 0.08:
            h.pop(0)
        span = h[-1][0] - h[0][0]
        if span >= 0.015:
            vx = (h[-1][1] - h[0][1]) / span
            vy = (h[-1][2] - h[0][2]) / span
            sp = math.hypot(vx, vy)
            if sp > 2500:
                vx *= 2500 / sp
                vy *= 2500 / sp
            self.cvx = self.cvx * 0.3 + vx * 0.7
            self.cvy = self.cvy * 0.3 + vy * 0.7
        self.cursor = (x, y)
        self.cursor_t = now

    # The part of the cursor that touches snow: three circles along the arrow,
    # starting at its tip (the hotspot) and going down-right like the pointer.
    CURSOR_SHAPE = ((0.6, 1.6, 3.0), (2.4, 6.4, 3.5), (4.3, 11.0, 3.5))

    def cursor_circles(self, cx, cy):
        k = max(0.0, float(self.cfg.push_size))
        return [(cx + ox * k, cy + oy * k, r * k) for ox, oy, r in self.CURSOR_SHAPE]

    def dig(self, cx, cy):
        """Push snow with the cursor. The cursor only touches snow where the arrow
        actually is, sweeps the whole path it moved since the last frame, moves only
        part of the snow it touches per pass, and deep snow pushes back harder."""
        cfg = self.cfg
        prev = self.dig_prev
        self.dig_prev = (cx, cy)
        if cfg.push_size <= 0 or cfg.push_strength <= 0 or prev is None:
            return
        cvx, cvy = self.cvx, self.cvy
        speed = math.hypot(cvx, cvy)
        if speed < 25:
            return                                  # a cursor that isn't moving doesn't push
        dx, dy = cx - prev[0], cy - prev[1]
        dist = math.hypot(dx, dy)
        if dist > 400 or dist < 0.01:
            return                                  # jumped (another monitor) or didn't move
        dir_side = 0
        if abs(cvx) > 40 and abs(cvx) >= abs(cvy) * 0.5:
            dir_side = 1 if cvx > 0 else -1
        k = float(cfg.push_size)
        shape = [(ox * k, oy * k, r * k) for ox, oy, r in self.CURSOR_SHAPE]
        n = max(1, int(dist / (2.0 * k)) + 1)
        # the arrow is a small solid thing: snow it moves through gets shoved out of
        # its way (Push strength < 1 makes the snow only partly give way)
        share = max(0.0, min(1.0, cfg.push_strength))
        for step in range(1, n + 1):
            sx = prev[0] + dx * step / n
            sy = prev[1] + dy * step / n
            self._push_at(sx, sy, shape, dir_side, speed, cvx, cvy, share)

    def _push_at(self, sx, sy, shape, dir_side, speed, cvx, cvy, share):
        minx = min(ox - r for ox, oy, r in shape)
        maxx = max(ox + r for ox, oy, r in shape)
        miny = min(oy - r for ox, oy, r in shape)
        maxy = max(oy + r for ox, oy, r in shape)
        cands = set()
        for bk in range((int(sx + minx) >> BUCKET_SHIFT), (int(sx + maxx) >> BUCKET_SHIFT) + 1):
            for p in self.buckets.get(bk, ()):
                cands.add(p)
        throw = min(0.15, max(0.0, speed - 600) / 8000.0)
        mid_x = sx + (minx + maxx) * 0.5
        for p in cands:
            if sy + maxy < p.y - p.cap - 2 or sy + miny > p.y + p.bmax + 2:
                continue
            d, b, ex = p.depth, p.base, p.exposed
            i0 = max(0, int((sx + minx - p.x0) * INV_COL))
            i1 = min(p.n, int((sx + maxx - p.x0) * INV_COL) + 1)
            pushed = {}
            for i in range(i0, i1):
                if not ex[i] or d[i] <= 0.05:
                    continue
                colx = p.x0 + (i + 0.5) * COL
                lo = hi = None
                for ox, oy, r in shape:
                    ddx = colx - (sx + ox)
                    if ddx * ddx >= r * r:
                        continue
                    hh = math.sqrt(r * r - ddx * ddx)
                    a_ = sy + oy - hh
                    b_ = sy + oy + hh
                    lo = a_ if lo is None or a_ < lo else lo
                    hi = b_ if hi is None or b_ > hi else hi
                if lo is None:
                    continue
                floor = p.y + b[i]
                top = floor - d[i]
                if hi <= top:
                    continue                        # the arrow is above the snow here
                # everything from the surface down to the arrow's lowest point is in
                # its way; loose snow near the top gives way, deeper snow resists
                depth_in = min(hi, floor) - top
                resist = 1.0 if depth_in <= 14.0 else max(0.12, 14.0 / depth_in)
                amt = min(d[i], depth_in) * share * resist
                if amt < 0.01:
                    continue
                d[i] -= amt
                side = dir_side or (1 if colx >= mid_x else -1)
                t_amt = amt * throw
                if t_amt > 0.02:
                    self.spill(colx, top, t_amt, cvx * 0.4 + side * (40 + random.random() * 50),
                               min(cvy * 0.3, 0.0) - 40 - random.random() * 50, 0.6)
                else:
                    t_amt = 0.0
                pushed[side] = pushed.get(side, 0.0) + amt - t_amt
                p.packed[i] = 1.0
                p.touch(i)
            if not pushed:
                continue
            for side, amt in pushed.items():
                amt -= self.fun.take_push(p, sx, sy, side, amt, dir_side != 0, (maxx - minx) * 0.5)
                if amt <= 0.0:
                    continue
                # the shoved snow piles up as a low wave just ahead of the arrow
                j = i1 if side > 0 else i0 - 1
                if not (0 <= j < p.n and ex[j]):
                    if p.ground:
                        j = min(p.n - 1, max(0, j))
                    else:
                        self.spill(p.x0 + (j + 0.5) * COL, p.y + p.top - 3, amt, side * 70.0, -20.0, 1.0)
                        continue
                width = max(9, int((maxx - minx) * INV_COL) + 8)
                self.deposit_spread(p, j, side, amt, width, (i0, i1 - 1))
                # pushed too much? whatever rises well above the arrow slides back
                # over it and settles in the groove just behind
                cap_y = sy + miny - 16.0
                cols = [c for c in range(j, j + side * width, side) if 0 <= c < p.n and ex[c]]
                took = 0.0
                for c in cols:
                    over = cap_y - (p.y + b[c] - d[c])
                    if over > 0.5:
                        t_ = min(d[c], over)
                        d[c] -= t_
                        took += t_
                if took > 0.05:
                    p.touch(min(cols), max(cols))
                    jb = i0 - 1 if side > 0 else i1
                    fly = took * 0.15 if (took > 1.5 and random.random() < 0.15) else 0.0
                    if 0 <= jb < p.n and ex[jb]:
                        self.deposit_spread(p, jb, -side, took - fly, 8, (i0, i1 - 1))
                    else:
                        fly = took
                    if fly > 0.02:                    # now and then a clump tumbles over
                        self.spill(p.x0 + ((i0 + i1) * 0.5) * COL, sy + miny - 4, fly,
                                   -side * (40 + random.random() * 40), -60.0, 0.6)
                # smooth the groove floor right away (no little teeth), without
                # letting the wave slide back in
                blk = (i1, i1 + width) if side > 0 else (i0 - 1 - width, i0 - 1)
                for c in range(i0, i1):
                    self.settle_now(p, c, blk[0], blk[1])
            self.wake(p, i0 - 1, i1 + 1)

    # -- snowplow (Clear snow) ----------------------------------------------
    def start_plows(self):
        """Send a snowplow along every pile; it shoves the snow off the right end."""
        self.plows = []
        for p in self.grounds:
            sc = max(0.8, min(1.6, (p.cap + 40) / 90.0))
            self.plows.append(Plow(p, sc, 430.0 * sc, offscreen=True))
        for p in self.wins.values():
            if p.total() < 1.0 and not any(o.sup is p for o in self.fun.all_objects()):
                continue
            sc = 0.32 if p.flags & FL_DOCK else 0.42
            self.plows.append(Plow(p, sc, 300.0, offscreen=False))

    def step_plows(self, dt):
        if not self.plows:
            return
        alive = []
        wins = set(id(p) for p in self.wins.values())
        for pl in self.plows:
            p = pl.pile
            if not p.ground and id(p) not in wins:
                continue                       # window closed mid-plow
            self.mark_plow(pl)
            pl.rel += pl.speed * dt
            pl.dist += pl.speed * dt
            end = p.n * COL
            self.fun.plow_push(p, p.x0 + pl.rel, p.x0 + end, pl.speed)
            d = p.depth
            i_to = max(0, min(p.n, int(pl.rel * INV_COL)))
            if i_to > 0:
                got = 0.0
                for i in range(0, i_to):
                    if d[i] > 0.0:
                        got += d[i]
                        d[i] = 0.0
                if got > 0.0:
                    pl.carry += got
                    p.touch(0, i_to - 1)
            # a little powder sprays off the top of the blade
            if pl.carry > 6 and pl.rel < end - 80 * pl.s and random.random() < 0.6:
                amt = min(pl.carry, 1.5)
                pl.carry -= amt
                bh = Plow.BLADE_H * pl.s
                self.spill(p.x0 + pl.rel + 2, p.y + p.top - bh - pl.heap_h() * 0.6, amt,
                           pl.speed * 1.5 + random.random() * 80, -120 - random.random() * 90, 0.6)
            if pl.rel > end:
                if pl.offscreen:
                    done = pl.rel > end + Plow.LENGTH * pl.s + 200
                else:
                    pl.alpha = max(0.0, 1.0 - (pl.rel - end) / (90.0 * pl.s + 30))
                    done = pl.alpha <= 0.0
            else:
                if not pl.offscreen:
                    pl.alpha = min(1.0, pl.alpha + dt * 3.0)
                done = False
            self.mark_plow(pl)
            if done:
                pl.carry = 0.0                 # pushed away for good
                self.fun.plow_finished(p, p.x0 + end)
            else:
                alive.append(pl)
        self.plows = alive

    def mark_plow(self, pl):
        p, s = pl.pile, pl.s
        x = p.x0 + pl.rel
        y = p.y + p.top
        self.mark(x - Plow.LENGTH * s - 12, y - Plow.HEIGHT * s - 30, x + pl.heap_w() + 14, y + 6)

    def paint_plows(self, painter, clip):
        for pl in self.plows:
            p = pl.pile
            x = p.x0 + pl.rel
            y = p.y + p.top
            if x + pl.heap_w() < clip.left() or x - Plow.LENGTH * pl.s > clip.right() + 1:
                continue
            if y < clip.top() - 5 or y - Plow.HEIGHT * pl.s - 30 > clip.bottom():
                continue
            pl.paint(painter, x, y, self.t)

    # -- step ---------------------------------------------------------------
    def step(self, dt, now):
        cfg = self.cfg
        self.t += dt
        t = self.t
        if self.screens and cfg.amount > 0:
            rate = cfg.amount * self.total_width / 1920.0
            self.spawn_acc += rate * dt
            while self.spawn_acc >= 1.0:
                self.spawn_acc -= 1.0
                if len(self.flakes) < MAX_FLAKES:
                    self.spawn()

        self.melt_acc += dt
        if self.melt_acc >= 0.5:
            if cfg.melt > 0:
                self.melt(cfg.melt / 60.0 * self.melt_acc)
            self.compact(self.melt_acc)
            self.melt_acc = 0.0

        self.step_plows(dt)

        # windows that stopped moving (no more updates arrive): the snow keeps
        # going a bit; then let all sliding window snow move
        for p in self.wins.values():
            if p.vx != 0.0 and now - p.t > 0.07:
                p.slide = max(-1600.0, min(1600.0, p.slide + p.vx * 0.55 * cfg.shake))
                self.fun.window_jolt(p, -p.vx)
                p.vx = p.vy = 0.0
            if abs(p.slide) > 3.0:
                self.slide_snow(p, dt)

        wind = cfg.wind + cfg.gusts * (14 * math.sin(t * 0.11) + 9 * math.sin(t * 0.37 + 1.3))
        turb = 9.0 * cfg.gusts          # swirling air that varies across the screen
        self.wind_drift(wind)
        self.flow(dt)
        self.update_pools(dt)
        self.step_glints(dt)
        speed = cfg.speed
        wobble = cfg.wobble

        # cursor
        cur = None
        if self.cursor is not None:
            if now - self.cursor_t > 0.06:
                self.cvx *= 0.5
                self.cvy *= 0.5
            cx, cy = self.cursor
            if not (cfg.mode == "behind" and self.point_in_window(cx, cy)):
                cur = (cx, cy)
                if self.fun.held is None:
                    self.dig(cx, cy)
                else:
                    self.dig_prev = None
            else:
                self.dig_prev = None
        self.fun.step(dt, (cur[0], cur[1], math.hypot(self.cvx, self.cvy)) if cur else None)
        R = float(cfg.mouse_radius)
        if R <= 0:
            cur = None
        R2 = R * R
        mstr = cfg.mouse_strength
        cvx, cvy = self.cvx, self.cvy

        kc = 1.0 - math.exp(-2.2 * dt)
        buckets = self.buckets
        dirty = self.dirty
        bx0, by0, bx1, by1 = self.bounds
        ex0, ex1 = bx0, bx1 - 1
        bx0 -= 300
        bx1 += 300
        by1 += 30
        sin = math.sin
        sqrt = math.sqrt
        keep = []
        land = self.land
        if cur:
            ccx, ccy = cur
        for f in self.flakes:
            ox, oy = f.x, f.y
            if f.chunk:
                # clumps of snow: real gravity, a little air drag
                f.vx += (wind - f.vx) * kc * 0.3
                f.vy += 1100.0 * dt
                term = f.term * speed
                if f.vy > term:
                    f.vy += (term - f.vy) * kc
            else:
                k = f.k * dt
                if k > 1.0:
                    k = 1.0
                ph = f.phase
                tvx = (wind + turb * sin(ox * 0.0043 + oy * 0.0031 + t * 0.63)
                       + sin(t * f.fq * 2.6 + ph) * f.wob * wobble)
                tvy = f.term * speed * (1.0 + 0.13 * sin(t * f.fq * 1.9 + ph * 1.7))
                f.vx += (tvx - f.vx) * k
                f.vy += (tvy - f.vy) * k
            if cur:
                dx = ox - ccx
                dy = oy - ccy
                if -R < dx < R and -R < dy < R:
                    d2 = dx * dx + dy * dy
                    if 0.01 < d2 < R2:
                        dd = sqrt(d2)
                        s = 1.0 - dd / R
                        a = s * s * 2600 * mstr * dt / dd
                        f.vx += dx * a
                        f.vy += dy * a
                        m = min(1.0, s * 9 * mstr * dt)
                        f.vx += (cvx * 0.7 - f.vx) * m
                        f.vy += (cvy * 0.7 - f.vy) * m
            nx = ox + f.vx * dt
            ny = oy + f.vy * dt
            if f.vy > 0:
                ps = buckets.get(int(nx) >> BUCKET_SHIFT)
                if ps:
                    best = None
                    by = 1e18
                    bi = 0
                    for p in ps:
                        rel = nx - p.x0
                        if rel < 0:
                            continue
                        i = int(rel * INV_COL)
                        if i >= p.n or not p.exposed[i]:
                            continue
                        sy = p.y + p.base[i] - p.depth[i]
                        # land when crossing the surface, or when already inside
                        # the snow (e.g. drifted sideways into a taller column)
                        if ny >= sy and oy <= p.y + p.base[i] + 0.5 and sy < by:
                            best, by, bi = p, sy, i
                    if best is not None:
                        land(best, bi, f)
                        dirty.add((int(ox) >> TSHIFT, int(oy) >> TSHIFT))
                        continue
            if f.chunk:
                # snow thrown off a pile bounces off the screen edges instead of leaving
                if nx < ex0:
                    nx = ex0
                    f.vx = abs(f.vx) * 0.3
                elif nx > ex1:
                    nx = ex1
                    f.vx = -abs(f.vx) * 0.3
            if ny > by1 or nx < bx0 or nx > bx1:
                continue
            f.x = nx
            f.y = ny
            r = f.r + 3
            lx = int(min(ox, nx) - r) >> TSHIFT
            hx = int(max(ox, nx) + r) >> TSHIFT
            ly = int(min(oy, ny) - r) >> TSHIFT
            hy = int(max(oy, ny) + r) >> TSHIFT
            dirty.add((lx, ly))
            if hx != lx or hy != ly:
                dirty.add((hx, hy))
                dirty.add((lx, hy))
                dirty.add((hx, ly))
            keep.append(f)
        self.flakes = keep

        for p in self.grounds:
            if p.dlo is not None:
                self.mark_pile(p)
        for p in self.wins.values():
            if p.dlo is not None:
                self.mark_pile(p)

    # -- drawing ------------------------------------------------------------
    def paint(self, painter, clip):
        """Paint everything intersecting `clip` (global coords)."""
        cx0, cy0 = clip.left() - 8, clip.top() - 8
        cx1, cy1 = clip.right() + 8, clip.bottom() + 8
        painter.setPen(Qt.NoPen)
        piles = self.grounds + [self.wins[e[0]] for e in self.order if e[0] in self.wins]
        for p in piles:
            if (p.x0 > cx1 or p.x0 + p.n * COL < cx0 or p.y + p.bmax < cy0 - 2
                    or p.y - p.cap - 4 > cy1):
                continue
            path = p.path or p.build_path()
            if p.maxd < 0.3 and not p.stained:
                continue
            painter.save()
            painter.translate(p.x0, p.y)
            if p.maxd >= 0.3:
                g = QLinearGradient(0, p.top - p.maxd, 0, p.top if not p.ground else min(30, p.maxd))
                g.setColorAt(0.0, QColor(255, 255, 255, 250))
                g.setColorAt(1.0, QColor(214, 226, 245, 245))
                painter.setBrush(QBrush(g))
                painter.setPen(QPen(QColor(190, 205, 230, 140), 1.0))
                painter.drawPath(path)
                if p.shade:
                    painter.setPen(Qt.NoPen)
                    painter.fillPath(p.shade[0], QColor(140, 160, 212, 45))
                    painter.fillPath(p.shade[1], QColor(120, 142, 200, 55))
            if p.stained:
                painter.setPen(Qt.NoPen)
                self.paint_stain(painter, p)
            painter.restore()
        if self.glints:
            self.paint_glints(painter, clip)
        if self.plows:
            self.paint_plows(painter, clip)
        fn = self.fun
        if fn.balls or fn.snowmen or fn.animals or fn.hearts or fn.blood or fn.igloos or fn.debris:
            self.fun.paint(painter, clip, self.t)
        if self.pools:
            self.paint_water(painter, clip)       # over animals, so swimmers look submerged
        if fn.splashes:
            fn.paint_splashes(painter, clip)
        painter.setPen(Qt.NoPen)
        draw = painter.drawPixmap
        for f in self.flakes:
            x, y = f.x, f.y
            if cx0 < x < cx1 and cy0 < y < cy1:
                pm, half = f.spr
                draw(QPointF(x - half, y - half), pm)


# ---------------------------------------------------------------------------
# Windows
# ---------------------------------------------------------------------------
class Overlay(QWidget):
    def __init__(self, world, screen, index, mode, kde, app=None):
        flags = (Qt.FramelessWindowHint | Qt.WindowTransparentForInput |
                 Qt.WindowDoesNotAcceptFocus | Qt.NoDropShadowWindowHint)
        if IS_WIN:
            flags |= Qt.Tool                     # no taskbar button
            if mode == "front":
                flags |= Qt.WindowStaysOnTopHint
            # "behind" is handled by WinBackend.keep_above_desktop()
        elif not kde:
            flags |= Qt.Tool
            flags |= Qt.WindowStaysOnTopHint if mode == "front" else Qt.WindowStaysOnBottomHint
        super().__init__(None, flags)
        self.world = world
        self.index = index
        self.app = app
        self._input_key = None          # current clickable area (None = click-through)
        self._cursor_kind = None
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_X11DoNotAcceptFocus)
        self.setAutoFillBackground(False)
        self.geo = screen.geometry()
        self.set_mode(mode)
        self.setGeometry(self.geo)
        try:
            self.setScreen(screen)
        except Exception:
            pass

    def set_mode(self, mode):
        g = self.geo
        self.setWindowTitle(f"{TITLE_TAG}{g.x()}|{g.y()}|{g.width()}|{g.height()}|{mode}|{self.index}")

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setCompositionMode(QPainter.CompositionMode_Source)
        for r in ev.region():
            p.fillRect(r, Qt.transparent)
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        gx, gy = self.geo.x(), self.geo.y()
        p.translate(-gx, -gy)  # the world is simulated in global desktop coordinates
        self.world.paint(p, ev.rect().translated(gx, gy))
        p.end()

    # Mouse events only arrive while InputControl has made part of the window
    # clickable (a snowball, snowman or animal is under the cursor).
    def _wpos(self, ev):
        p = ev.position()
        return p.x() + self.geo.x(), p.y() + self.geo.y()

    def mousePressEvent(self, ev):
        if self.app and ev.button() == Qt.LeftButton:
            self.app.mouse_press(*self._wpos(ev))

    def mouseMoveEvent(self, ev):
        if self.app:
            self.app.mouse_move(*self._wpos(ev))

    def mouseReleaseEvent(self, ev):
        if self.app and ev.button() == Qt.LeftButton:
            self.app.mouse_release(*self._wpos(ev))

    def set_cursor_kind(self, kind):
        if kind == self._cursor_kind:
            return
        self._cursor_kind = kind
        shapes = {"grab": Qt.OpenHandCursor, "drag": Qt.ClosedHandCursor, "pet": Qt.PointingHandCursor}
        if kind in shapes:
            self.setCursor(shapes[kind])
        else:
            self.unsetCursor()

    def flush_dirty(self, tiles):
        gx, gy, gw, gh = self.geo.x(), self.geo.y(), self.geo.width(), self.geo.height()
        rows = {}
        tx0, ty0 = gx >> TSHIFT, gy >> TSHIFT
        tx1, ty1 = (gx + gw) >> TSHIFT, (gy + gh) >> TSHIFT
        for (tx, ty) in tiles:
            if tx0 <= tx <= tx1 and ty0 <= ty <= ty1:
                rows.setdefault(ty, []).append(tx)
        for ty, xs in rows.items():
            xs.sort()
            start = prev = xs[0]
            for tx in xs[1:] + [None]:
                if tx is not None and tx == prev + 1:
                    prev = tx
                    continue
                self.update(QRect((start << TSHIFT) - gx, (ty << TSHIFT) - gy,
                                  (prev - start + 1) << TSHIFT, TILE))
                if tx is not None:
                    start = prev = tx


# (key, label, min, max, step, decimals, suffix, tooltip)
SLIDERS = {
    "Snowfall": [
        ("amount", "Amount of snow", 0, 400, 1, 0, " flakes/s",
         "How many flakes fall per second (per 1920 px of screen width)."),
        ("speed", "Fall speed", 0.2, 3.0, 0.05, 2, "×", "How fast flakes fall."),
        ("size", "Flake size", 0.4, 2.5, 0.05, 2, "×", "Size of new flakes."),
        ("wobble", "Flutter", 0.0, 3.0, 0.05, 2, "×", "How much flakes sway side to side."),
        ("wind", "Wind", -150, 150, 1, 0, " px/s", "Steady wind. Negative blows left."),
        ("gusts", "Gusts", 0.0, 3.0, 0.05, 2, "×",
         "Strength of the changing gusts and swirls on top of the wind."),
        ("parallax", "Depth effect", 0.0, 1.0, 0.05, 2, "",
         "Far-away flakes are smaller, slower and fainter. 0 = all flakes the same distance."),
    ],
    "Fun": [
        ("max_animals", "Animals at once", 0, 6, 1, 0, "", "How many animals can visit at the same time."),
        ("animal_depth", "Snow needed for animals", 5, 150, 1, 0, " px",
         "Animals start visiting once the snow at the bottom is about this deep."),
        ("igloo_depth", "Snow needed for igloos", 5, 150, 1, 0, " px",
         "An igloo gets built on each monitor once the snow at the bottom is about this deep."),
        ("water_depth", "Pit depth for water", 10, 150, 1, 0, " px",
         "A wide pit in the snow at least this deep fills up with water."),
        ("bear_chance", "Polar bear chance", 0, 100, 1, 0, " %",
         "Chance that a visiting animal is a polar bear (they hunt the other animals)."),
    ],
    "Piles": [
        ("ground_depth", "Max depth at the bottom", 0, 300, 1, 0, " px",
         "How deep snow can get at the bottom of the screen."),
        ("window_depth", "Max depth on windows", 0, 120, 1, 0, " px",
         "How deep snow can get on windows and panels."),
        ("melt", "Melting", 0.0, 30.0, 0.5, 1, " px/min", "Snow slowly melts away. 0 = never."),
        ("shake", "Shake-off sensitivity", 0.0, 4.0, 0.05, 2, "×",
         "How easily dragging or shaking a window knocks its snow off. 0 = never."),
    ],
    "Windows": [
        ("win_top", "Landing height offset", -20, 40, 1, 0, " px",
         "Moves where snow sits on windows. Positive = lower."),
        ("win_side", "Side margin", 0, 80, 1, 0, " px",
         "Keeps snow away from the left/right edges of windows."),
        ("win_corner", "Corner rounding", 0, 60, 1, 0, " px",
         "Snow slides off rounded corners. Match your theme's corner radius."),
    ],
    "Panels": [
        ("panel_top", "Landing height offset", -20, 40, 1, 0, " px",
         "Floating panels are inset from their window. Raise this until snow touches the panel."),
        ("panel_side", "Side margin", 0, 80, 1, 0, " px",
         "Keeps snow away from the left/right ends of panels."),
        ("panel_corner", "Corner rounding", 0, 60, 1, 0, " px",
         "Snow slides off the panel's rounded ends."),
    ],
    "Mouse": [
        ("mouse_radius", "Blow radius", 0, 200, 1, 0, " px",
         "How far the cursor pushes falling flakes. 0 = off."),
        ("mouse_strength", "Blow strength", 0.0, 4.0, 0.05, 2, "×", "How hard the cursor pushes flakes."),
        ("push_size", "Push hitbox size", 0.0, 3.0, 0.05, 2, "×",
         "Size of the part of the cursor that touches snow. 1 = the arrow itself. 0 = off."),
        ("push_strength", "Push strength", 0.0, 1.0, 0.05, 2, "×",
         "How easily snow gives way to the cursor. 1 = it's shoved out of the arrow's way. "
         "Deep snow always resists more."),
    ],
    "Performance": [
        ("fps", "Frame rate", 15, 144, 1, 0, " fps", "Lower uses less CPU."),
    ],
}


class SliderRow(QWidget):
    def __init__(self, dialog, key, lo, hi, step, decimals, suffix):
        super().__init__()
        self.dialog, self.key = dialog, key
        self.lo, self.step, self.decimals, self.suffix = lo, step, decimals, suffix
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, int(round((hi - lo) / step)))
        self.slider.setMinimumWidth(220)
        self.label = QLabel()
        self.label.setMinimumWidth(90)
        lay.addWidget(self.slider, 1)
        lay.addWidget(self.label)
        self.sync()
        self.slider.valueChanged.connect(self.changed)

    def value(self):
        v = self.lo + self.slider.value() * self.step
        return round(v, self.decimals) if self.decimals else int(round(v))

    def show_value(self, v):
        self.label.setText(f"{v:.{self.decimals}f}{self.suffix}")

    def sync(self):
        v = getattr(self.dialog.app.cfg, self.key)
        self.slider.blockSignals(True)
        self.slider.setValue(int(round((v - self.lo) / self.step)))
        self.slider.blockSignals(False)
        self.show_value(v)

    def changed(self, _):
        v = self.value()
        self.show_value(v)
        self.dialog.app.set_option(self.key, v)


class SettingsDialog(QDialog):
    def __init__(self, app):
        super().__init__()
        self.app = app
        self.setWindowTitle(f"Snowfall Settings (v{VERSION})")
        self.setWindowIcon(make_icon())
        self.rows = []
        self.checks = {}
        root = QVBoxLayout(self)
        tabs = QTabWidget()
        root.addWidget(tabs)

        def section(title, keys, extra=None):
            page = QWidget()
            form = QFormLayout(page)
            if extra:
                extra(form)
            for (key, label, lo, hi, step, dec, suffix, tip) in SLIDERS[keys]:
                row = SliderRow(self, key, lo, hi, step, dec, suffix)
                row.setToolTip(tip)
                lab = QLabel(label)
                lab.setToolTip(tip)
                form.addRow(lab, row)
                self.rows.append(row)
            tabs.addTab(page, title)
            return form

        def snow_extra(form):
            self.mode = QComboBox()
            self.mode.addItem("Behind windows (on the wallpaper)", "behind")
            self.mode.addItem("In front of windows", "front")
            self.mode.currentIndexChanged.connect(
                lambda _: self.app.set_option("mode", self.mode.currentData()))
            form.addRow("Show snow", self.mode)
            presets = QHBoxLayout()
            for name, val in PRESETS.items():
                b = QPushButton(name)
                b.clicked.connect(lambda _=False, v=val: (self.app.set_option("amount", v), self.sync()))
                presets.addWidget(b)
            form.addRow("Presets", presets)

        def check(form, key, text):
            cb = QCheckBox(text)
            cb.toggled.connect(lambda v, k=key: self.app.set_option(k, bool(v)))
            self.checks[key] = cb
            form.addRow("", cb)

        snow = section("Snow", "Snowfall", snow_extra)
        piles = section("Piles", "Piles")
        check(piles, "on_windows", "Snow lands on windows")
        check(piles, "on_panels", "Snow lands on panels / taskbars")

        def landing_extra(form):
            hint = QLabel("Adjust these while watching the snow: the change shows straight away.\n"
                          "Use this if snow floats above a window or hangs past its rounded corners.")
            hint.setWordWrap(True)
            form.addRow(hint)
        land = QWidget()
        lv = QVBoxLayout(land)
        inner = QTabWidget()
        for title, key in (("Windows", "Windows"), ("Panels / taskbars", "Panels")):
            page = QWidget()
            form = QFormLayout(page)
            landing_extra(form)
            for (k, label, lo, hi, step, dec, suffix, tip) in SLIDERS[key]:
                row = SliderRow(self, k, lo, hi, step, dec, suffix)
                row.setToolTip(tip)
                lab = QLabel(label)
                lab.setToolTip(tip)
                form.addRow(lab, row)
                self.rows.append(row)
            inner.addTab(page, title)
        lv.addWidget(inner)
        tabs.addTab(land, "Landing")

        def fun_extra(form):
            hint = QLabel("Shove snow sideways with the mouse and it rolls up into a snowball. "
                          "Push balls to roll them bigger. Hover a ball, then click and drag to "
                          "pick it up and throw it; drop it on another ball to stack. Three "
                          "stacked balls become a snowman.\n\nOnce the snow is deep, foxes and "
                          "hares visit. Keep the mouse still and they come to look; move it "
                          "gently over them to pet them; click them for a happy hop.")
            hint.setWordWrap(True)
            form.addRow(hint)
            check(form, "snowballs", "Snowballs and snowmen")
            check(form, "animals", "Animals")
            check(form, "animal_play", "Animals play with snowmen (and sometimes knock them over)")
            check(form, "gore", "Gore: the snowplow and falling snowballs squash animals (red snow)")
            check(form, "igloos", "Igloos (one per monitor, on flat snow; break them with snowballs, clicks or the snowplow)")
            check(form, "water", "Deep pits in the snow fill with water")
            check(form, "penguins", "Penguins (live in igloos and come out to swim when there's water)")
            check(form, "polar_bears", "Polar bears (rare; they hunt the other animals)")
        section("Fun", "Fun", fun_extra)
        section("Mouse", "Mouse")
        other = section("Other", "Performance")
        check(other, "pause_fullscreen", "Pause and hide while a fullscreen app or game is focused")
        check(other, "pause_unfocused",
              "Freeze the snow while another window is focused (runs only on the desktop)")

        buttons = QHBoxLayout()
        b_clear = QPushButton("Clear snow (snowplow)")
        b_clear.clicked.connect(self.app.world.start_plows)
        b_reset = QPushButton("Reset to defaults")
        b_reset.clicked.connect(self.reset)
        b_close = QPushButton("Close")
        b_close.clicked.connect(self.close)
        buttons.addWidget(b_clear)
        buttons.addWidget(b_reset)
        buttons.addStretch(1)
        buttons.addWidget(b_close)
        root.addLayout(buttons)
        self.sync()

    def sync(self):
        for r in self.rows:
            r.sync()
        for k, cb in self.checks.items():
            cb.blockSignals(True)
            cb.setChecked(bool(getattr(self.app.cfg, k)))
            cb.blockSignals(False)
        self.mode.blockSignals(True)
        self.mode.setCurrentIndex(0 if self.app.cfg.mode == "behind" else 1)
        self.mode.blockSignals(False)
        act = getattr(self.app, "act_focus", None)
        if act is not None:
            act.blockSignals(True)
            act.setChecked(bool(self.app.cfg.pause_unfocused))
            act.blockSignals(False)

    def reset(self):
        for k, v in DEFAULTS.items():
            self.app.set_option(k, v)
        self.sync()


@ClassInfo({"D-Bus Interface": DBUS_SERVICE})
class Bridge(QObject):
    """D-Bus endpoint: the KWin script calls Update, a second launch calls ShowSettings."""

    def __init__(self, app):
        super().__init__()
        self.app = app

    @Slot(str)
    def Update(self, payload):
        try:
            msg = json.loads(payload)
        except ValueError:
            return
        self.app.on_kwin_update(msg)

    @Slot()
    def Quit(self):
        QTimer.singleShot(0, self.app.qapp.quit)

    @Slot()
    def ShowSettings(self):
        self.app.show_settings()


def make_icon():
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.translate(32, 32)
    pen = QPen(QColor(220, 235, 255), 5, Qt.SolidLine, Qt.RoundCap)
    p.setPen(pen)
    for k in range(6):
        p.save()
        p.rotate(k * 60)
        p.drawLine(0, 0, 0, -26)
        p.drawLine(0, -15, -8, -22)
        p.drawLine(0, -15, 8, -22)
        p.restore()
    p.end()
    return QIcon(pm)


class WinBackend:
    """Windows: reads window positions, the taskbar and the foreground window
    straight from Win32 (no helper needed), and keeps the snow layer just above
    the desktop in "behind windows" mode."""

    GWL_EXSTYLE = -20
    WS_EX_TOPMOST = 0x00000008
    WS_EX_TRANSPARENT = 0x00000020
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_LAYERED = 0x00080000
    WS_EX_NOACTIVATE = 0x08000000
    DWMWA_EXTENDED_FRAME_BOUNDS = 9
    DWMWA_CLOAKED = 14
    GW_HWNDPREV = 3
    GA_ROOT = 2
    SWP_FLAGS = 0x0002 | 0x0001 | 0x0010 | 0x0200   # NOMOVE | NOSIZE | NOACTIVATE | NOOWNERZORDER
    HWND_BOTTOM = 1
    DOCK_CLASSES = ("Shell_TrayWnd", "Shell_SecondaryTrayWnd")
    DESKTOP_CLASSES = ("Progman", "WorkerW")

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.ct = ctypes
        u, d = ctypes.windll.user32, ctypes.windll.dwmapi
        H = wintypes.HWND
        self.RECT = wintypes.RECT
        proto = ctypes.WINFUNCTYPE(wintypes.BOOL, H, wintypes.LPARAM)
        u.EnumWindows.argtypes = [proto, wintypes.LPARAM]
        u.IsWindowVisible.argtypes = [H]
        u.IsIconic.argtypes = [H]
        u.GetClassNameW.argtypes = [H, wintypes.LPWSTR, ctypes.c_int]
        u.GetWindowTextLengthW.argtypes = [H]
        u.GetWindowRect.argtypes = [H, ctypes.POINTER(wintypes.RECT)]
        u.GetForegroundWindow.restype = H
        u.GetAncestor.argtypes = [H, wintypes.UINT]
        u.GetAncestor.restype = H
        u.GetWindow.argtypes = [H, wintypes.UINT]
        u.GetWindow.restype = H
        u.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        u.FindWindowW.restype = H
        u.FindWindowExW.argtypes = [H, H, wintypes.LPCWSTR, wintypes.LPCWSTR]
        u.FindWindowExW.restype = H
        u.SetWindowPos.argtypes = [H, H, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   wintypes.UINT]
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.get_long = u.GetWindowLongPtrW
            self.get_long.restype = ctypes.c_ssize_t
            self.set_long = u.SetWindowLongPtrW
            self.set_long.restype = ctypes.c_ssize_t
            self.set_long.argtypes = [H, ctypes.c_int, ctypes.c_ssize_t]
        else:
            self.get_long = u.GetWindowLongW
            self.get_long.restype = ctypes.c_long
            self.set_long = u.SetWindowLongW
            self.set_long.restype = ctypes.c_long
            self.set_long.argtypes = [H, ctypes.c_int, ctypes.c_long]
        self.get_long.argtypes = [H, ctypes.c_int]
        d.DwmGetWindowAttribute.argtypes = [H, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        self.u, self.d = u, d
        self._found = []
        self._cb = proto(self._enum_cb)   # keep a reference so it isn't garbage collected
        self._clsbuf = ctypes.create_unicode_buffer(256)

    # -- small Win32 helpers ------------------------------------------------
    def _enum_cb(self, hwnd, _lparam):
        if hwnd:
            self._found.append(hwnd)
        return True

    def class_name(self, hwnd):
        self.u.GetClassNameW(hwnd, self._clsbuf, 256)
        return self._clsbuf.value

    def cloaked(self, hwnd):
        v = self.ct.c_int(0)
        r = self.d.DwmGetWindowAttribute(hwnd, self.DWMWA_CLOAKED, self.ct.byref(v), 4)
        return r == 0 and v.value != 0

    def rect(self, hwnd):
        """Visible frame (without the invisible resize borders/shadow), physical px."""
        r = self.RECT()
        if self.d.DwmGetWindowAttribute(hwnd, self.DWMWA_EXTENDED_FRAME_BOUNDS,
                                        self.ct.byref(r), self.ct.sizeof(r)) != 0:
            if not self.u.GetWindowRect(hwnd, self.ct.byref(r)):
                return None
        return r.left, r.top, r.right - r.left, r.bottom - r.top

    def ex_style(self, hwnd):
        return self.get_long(hwnd, self.GWL_EXSTYLE) or 0

    def set_click_through(self, hwnd, on):
        ex = self.ex_style(hwnd)
        new = (ex | self.WS_EX_TRANSPARENT) if on else (ex & ~self.WS_EX_TRANSPARENT)
        if new != ex:
            self.set_long(hwnd, self.GWL_EXSTYLE, new)

    # -- window list --------------------------------------------------------
    def windows(self, own, to_logical):
        """Window entries bottom -> top, in Qt's logical coordinates."""
        self._found = []
        self.u.EnumWindows(self._cb, 0)          # top -> bottom
        fg = self.u.GetForegroundWindow()
        if fg:
            fg = self.u.GetAncestor(fg, self.GA_ROOT) or fg
        out = []
        for h in self._found:
            if h in own or not self.u.IsWindowVisible(h) or self.u.IsIconic(h):
                continue
            cls = self.class_name(h)
            if cls in self.DESKTOP_CLASSES:
                continue
            dock = cls in self.DOCK_CLASSES
            if not dock:
                ex = self.ex_style(h)
                if ex & (self.WS_EX_TOOLWINDOW | self.WS_EX_NOACTIVATE):
                    continue
                if ex & self.WS_EX_TRANSPARENT and ex & self.WS_EX_LAYERED:
                    continue                        # click-through overlays (game bars etc.)
                if self.u.GetWindowTextLengthW(h) == 0:
                    continue
                if self.cloaked(h):
                    continue                        # hidden UWP apps / other virtual desktops
            r = self.rect(h)
            if r is None or r[2] < 30 or r[3] < 8:
                continue
            x, y, w, hh = to_logical(*r)
            fl = (FL_DOCK if dock else 0) | (FL_ACTIVE if h == fg else 0)
            out.append((str(h), x, y, w, hh, fl))
        out.reverse()
        return out

    # -- z-order for "behind windows" mode ---------------------------------
    def desktop_window(self):
        """The top-level window that holds the desktop icons (Progman or a WorkerW)."""
        u = self.u
        prog = u.FindWindowW("Progman", None)
        if prog and u.FindWindowExW(prog, None, "SHELLDLL_DefView", None):
            return prog
        w = None
        while True:
            w = u.FindWindowExW(None, w, "WorkerW", None)
            if not w:
                break
            if u.FindWindowExW(w, None, "SHELLDLL_DefView", None):
                return w
        return prog

    def keep_above_desktop(self, hwnds):
        """Put our overlay windows directly above the desktop, below every app window."""
        if not hwnds:
            return
        u = self.u
        desk = self.desktop_window()
        if not desk:
            return
        ours = set(hwnds)
        # already in place? (the windows just above the desktop are all ours)
        above = u.GetWindow(desk, self.GW_HWNDPREV)
        seen = set()
        while above and above in ours and len(seen) < len(ours):
            seen.add(above)
            above = u.GetWindow(above, self.GW_HWNDPREV)
        if seen == ours:
            return
        # the lowest window that isn't ours, sitting above the desktop
        above = u.GetWindow(desk, self.GW_HWNDPREV)
        while above and above in ours:
            above = u.GetWindow(above, self.GW_HWNDPREV)
        for h in hwnds:
            if above and not (self.ex_style(above) & self.WS_EX_TOPMOST):
                u.SetWindowPos(h, above, 0, 0, 0, 0, self.SWP_FLAGS)   # just below `above`
            else:
                # no normal windows open: go to the bottom, then put the desktop under us
                u.SetWindowPos(h, self.HWND_BOTTOM, 0, 0, 0, 0, self.SWP_FLAGS)
                u.SetWindowPos(desk, self.HWND_BOTTOM, 0, 0, 0, 0, self.SWP_FLAGS)


def make_to_logical():
    """Win32 gives physical pixels; Qt works in logical (scaled) pixels. Qt keeps each
    screen's origin in physical units and scales the size, so convert per screen."""
    screens = []
    for s in QGuiApplication.screens():
        g = s.geometry()
        f = s.devicePixelRatio() or 1.0
        screens.append((g.x(), g.y(), g.width() * f, g.height() * f, f))

    def conv(x, y, w, h):
        cx, cy = x + w / 2.0, y + h / 2.0
        best, bd = None, None
        for sc in screens:
            sx, sy, sw, sh, f = sc
            dx = max(sx - cx, 0, cx - (sx + sw))
            dy = max(sy - cy, 0, cy - (sy + sh))
            dist = dx * dx + dy * dy
            if bd is None or dist < bd:
                best, bd = sc, dist
        if best is None:
            return x, y, w, h
        sx, sy, _, _, f = best
        return (int(round(sx + (x - sx) / f)), int(round(sy + (y - sy) / f)),
                int(round(w / f)), int(round(h / f)))
    return conv


class _X11InputShape:
    """X11: set a window's *input* shape (what receives clicks) without touching
    what is drawn, via libXext."""

    def __init__(self):
        import ctypes
        import ctypes.util
        ct = ctypes
        self.x = ct.CDLL(ct.util.find_library("X11") or "libX11.so.6")
        self.xe = ct.CDLL(ct.util.find_library("Xext") or "libXext.so.6")

        class XRect(ct.Structure):
            _fields_ = [("x", ct.c_short), ("y", ct.c_short),
                        ("width", ct.c_ushort), ("height", ct.c_ushort)]
        self.XRect = XRect
        self.x.XOpenDisplay.restype = ct.c_void_p
        self.x.XOpenDisplay.argtypes = [ct.c_char_p]
        self.x.XFlush.argtypes = [ct.c_void_p]
        self.xe.XShapeCombineRectangles.argtypes = [
            ct.c_void_p, ct.c_ulong, ct.c_int, ct.c_int, ct.c_int,
            ct.POINTER(XRect), ct.c_int, ct.c_int, ct.c_int]
        self.dpy = self.x.XOpenDisplay(None)
        if not self.dpy:
            raise RuntimeError("cannot open X display")

    def set_input(self, wid, key):
        SHAPE_INPUT, SHAPE_SET, UNSORTED = 2, 0, 0
        if key is None:
            rects, n = (self.XRect * 1)(), 0
        else:
            x, y, w, h = key
            rects, n = (self.XRect * 1)(self.XRect(max(-32768, x), max(-32768, y),
                                                   max(1, min(65535, w)), max(1, min(65535, h)))), 1
        self.xe.XShapeCombineRectangles(self.dpy, wid, SHAPE_INPUT, 0, 0, rects, n,
                                        SHAPE_SET, UNSORTED)
        self.x.XFlush(self.dpy)


class InputControl:
    """The snow layer is click-through, except for a small area around a snowball,
    snowman or animal while the cursor is on it, so those can be clicked and dragged."""

    def __init__(self, app):
        self.app = app
        plat = QGuiApplication.platformName()
        if IS_WIN:
            self.kind = "win"
        elif plat.startswith("wayland"):
            self.kind = "wayland"
        elif plat == "xcb":
            self.kind = "xcb"
        else:
            self.kind = None
        self.x11 = None
        if self.kind == "xcb":
            try:
                self.x11 = _X11InputShape()
            except Exception as e:
                log("X11 input shapes unavailable:", e)
                self.kind = None

    def set(self, o, rect):
        key = None if rect is None else (rect.x(), rect.y(), rect.width(), rect.height())
        if o._input_key == key:
            return
        o._input_key = key
        try:
            if self.kind in ("win", "wayland"):
                wh = o.windowHandle()
                if wh is None:
                    return
                if key is None:
                    wh.setFlag(Qt.WindowTransparentForInput, True)
                else:
                    if self.kind == "wayland":
                        wh.setMask(QRegion(rect))      # Wayland: mask = input region only
                    wh.setFlag(Qt.WindowTransparentForInput, False)
                if self.kind == "win" and self.app.win:
                    self.app.win.set_click_through(int(o.winId()), key is None)
            elif self.kind == "xcb":
                self.x11.set_input(int(o.winId()), key)
        except Exception as e:
            log("input region failed:", e)


class SnowApp:
    def __init__(self, qapp, args, cfg):
        self.qapp = qapp
        self.args = args
        self.cfg = cfg
        self.kde = is_kde() and not IS_WIN
        self.x11 = QGuiApplication.platformName() == "xcb"
        self.win = None
        self.local_server = None
        self.world = World(cfg)
        self.overlays = []
        self.kwin_ok = False
        self.kwin_seen = 0.0
        self.paused = False
        self.fs_paused = False
        self.focus_paused = False
        self.last_entries_applied = []
        self.script_path = None
        self.settings = None
        self.tray = None
        self.last = time.monotonic()

        self.save_timer = QTimer()
        self.save_timer.setSingleShot(True)
        self.save_timer.timeout.connect(lambda: save_settings(self.cfg.as_dict()))
        self.reconf_timer = QTimer()
        self.reconf_timer.setSingleShot(True)
        self.reconf_timer.timeout.connect(self.world.reconfigure)

        self.input = InputControl(self)
        self.setup_screens()
        self.world.prewarm()
        qapp.screenAdded.connect(lambda *_: QTimer.singleShot(500, self.setup_screens))
        qapp.screenRemoved.connect(lambda *_: QTimer.singleShot(500, self.setup_screens))

        self.setup_dbus()
        if not args.no_kwin and self.kde:
            self.setup_kwin()
        if IS_WIN:
            self.setup_windows()
        if not args.no_tray:
            self.setup_tray()

        self.timer = QTimer()
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(self.tick)
        self.apply_fps()

        if args.settings or (self.tray is None and not args.no_tray):
            QTimer.singleShot(300, self.show_settings)

    # -- options ------------------------------------------------------------
    def set_option(self, key, value):
        old = getattr(self.cfg, key)
        if old == value:
            return
        setattr(self.cfg, key, value)
        if key == "fps":
            self.apply_fps()
        elif key == "mode":
            if self.kde:
                for o in self.overlays:
                    o.set_mode(value)   # the KWin script picks up the new title
            else:
                self.setup_screens()
            if self.tray:
                self.act_front.blockSignals(True)
                self.act_front.setChecked(value == "front")
                self.act_front.blockSignals(False)
        elif key in ("ground_depth", "window_depth", "on_windows", "on_panels") or \
                key.startswith("win_") or key.startswith("panel_"):
            self.reconf_timer.start(40)
        elif key == "pause_fullscreen" and not value:
            self.set_fs_paused(False)
        elif key == "pause_unfocused":
            self.update_focus_pause(self.last_entries_applied)
        elif key == "snowballs" and not value:
            self.world.fun.clear()
        self.save_timer.start(600)

    def apply_fps(self):
        if self.paused or self.fs_paused:
            return
        self.timer.start(max(5, int(1000 / max(5, self.cfg.fps))))

    # -- screens ------------------------------------------------------------
    def setup_screens(self):
        for o in self.overlays:
            o.hide()
            o.deleteLater()
        self.overlays = []
        rects = []
        for i, s in enumerate(QGuiApplication.screens()):
            g = s.geometry()
            rects.append((g.x(), g.y(), g.width(), g.height()))
            o = Overlay(self.world, s, i, self.cfg.mode, self.kde, self)
            self.overlays.append(o)
            if not self.fs_paused and not self.paused:
                o.show()
        log("screens", rects)
        self.world.set_screens(rects)
        if IS_WIN and self.win:
            self.to_logical = make_to_logical()
            QTimer.singleShot(50, self.fix_z_order)

    # -- Windows ------------------------------------------------------------
    def setup_windows(self):
        try:
            self.win = WinBackend()
        except Exception as e:                       # pragma: no cover
            print("snowfall: couldn't read the window list:", e, file=sys.stderr)
            return
        self.to_logical = make_to_logical()
        self.last_entries = None
        self.win_timer = QTimer()
        self.win_timer.timeout.connect(self.poll_windows)
        self.win_timer.start(33)
        self.z_timer = QTimer()
        self.z_timer.timeout.connect(self.fix_z_order)
        self.z_timer.start(1000)
        QTimer.singleShot(200, self.fix_z_order)

    def own_hwnds(self):
        return [int(o.winId()) for o in self.overlays]

    def poll_windows(self):
        try:
            entries = self.win.windows(set(self.own_hwnds()), self.to_logical)
        except Exception as e:                       # pragma: no cover
            log("window poll failed:", e)
            return
        # poll slower while paused for a fullscreen game
        self.win_timer.setInterval(250 if (self.paused or self.fs_paused) else 33)
        if entries != self.last_entries:
            self.last_entries = entries
            self.apply_windows(entries, time.monotonic())

    def fix_z_order(self):
        if self.win and self.cfg.mode == "behind" and not (self.paused or self.fs_paused):
            try:
                self.win.keep_above_desktop(self.own_hwnds())
            except Exception as e:                   # pragma: no cover
                log("z-order failed:", e)

    # -- D-Bus / KWin -------------------------------------------------------
    def setup_dbus(self):
        if not HAVE_DBUS:
            return
        bus = QDBusConnection.sessionBus()
        if not bus.isConnected():
            log("no session bus")
            return
        self.bridge = Bridge(self)
        if not bus.registerService(DBUS_SERVICE):
            # handled in main(); shouldn't normally get here
            log("D-Bus name already taken")
            return
        bus.registerObject(DBUS_PATH, self.bridge, QDBusConnection.ExportAllSlots)

    def setup_kwin(self):
        bus = QDBusConnection.sessionBus()
        if not bus.isConnected():
            return
        cache = os.path.join(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "snowfall")
        os.makedirs(cache, exist_ok=True)
        self.script_path = os.path.join(cache, "snowfall-kwin.js")
        with open(self.script_path, "w") as fh:
            fh.write(KWIN_SCRIPT)
        scripting = QDBusInterface("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", bus)
        if not scripting.isValid():
            print("snowfall: KWin scripting not reachable; windows/mouse won't interact.", file=sys.stderr)
            return
        scripting.call("unloadScript", KWIN_PLUGIN)
        reply = scripting.call("loadScript", self.script_path, KWIN_PLUGIN)
        if reply.type() == QDBusMessage.ErrorMessage or not reply.arguments():
            print("snowfall: KWin refused the helper script:", reply.errorMessage(), file=sys.stderr)
            return
        sid = reply.arguments()[0]
        log("kwin script id", sid)
        ran = False
        for path in (f"/Scripting/Script{sid}", f"/{sid}"):
            s = QDBusInterface("org.kde.KWin", path, "org.kde.kwin.Script", bus)
            if s.isValid():
                r = s.call("run")
                if r.type() != QDBusMessage.ErrorMessage:
                    ran = True
                    break
        if not ran:
            scripting.call("start")
        self.kwin_ok = True

    def unload_kwin(self):
        if not self.kwin_ok or not HAVE_DBUS:
            return
        bus = QDBusConnection.sessionBus()
        scripting = QDBusInterface("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", bus)
        if scripting.isValid():
            scripting.call("unloadScript", KWIN_PLUGIN)
        self.kwin_ok = False

    def on_kwin_update(self, msg):
        now = time.monotonic()
        self.kwin_seen = now
        c = msg.get("c")
        if c:
            self.world.set_cursor(float(c[0]), float(c[1]), now)
        w = msg.get("w")
        if w is not None:
            entries = []
            for e in w:
                try:
                    entries.append((str(e[0]), int(e[1]), int(e[2]), int(e[3]), int(e[4]), int(e[5])))
                except (TypeError, ValueError, IndexError):
                    pass
            self.apply_windows(entries, now)

    def apply_windows(self, entries, now):
        self.last_entries_applied = entries
        self.world.set_windows(entries, now)
        fs = any((e[5] & FL_ACTIVE) and not (e[5] & FL_DOCK) and
                 (e[5] & (FL_FULLSCREEN | FL_COVERS) or self.covers_screen(e))
                 for e in entries)
        self.set_fs_paused(fs and self.cfg.pause_fullscreen)
        self.update_focus_pause(entries)

    def update_focus_pause(self, entries):
        """Optional: freeze the snow while any other app window is focused, so it
        only runs while you're looking at the desktop."""
        other = any((e[5] & FL_ACTIVE) and not (e[5] & FL_DOCK) for e in entries)
        if other and isinstance(QApplication.activeWindow(), SettingsDialog):
            other = False            # that's our own settings window
        v = bool(other and self.cfg.pause_unfocused)
        if v != self.focus_paused:
            self.focus_paused = v
            log("focus pause", v)

    def covers_screen(self, e):
        """Borderless 'windowed fullscreen' games aren't flagged fullscreen by KWin,
        but they cover a whole screen."""
        _, x, y, w, h, _ = e
        for (sx, sy, sw, sh) in self.world.screens:
            if x <= sx and y <= sy and x + w >= sx + sw and y + h >= sy + sh:
                return True
        return False

    def set_fs_paused(self, v):
        if v == self.fs_paused:
            return
        self.fs_paused = v
        log("fullscreen pause", v)
        self.update_running()

    # -- tray / settings ----------------------------------------------------
    def show_settings(self):
        if self.settings is None:
            self.settings = SettingsDialog(self)
        self.settings.sync()
        self.settings.show()
        self.settings.raise_()
        self.settings.activateWindow()

    def setup_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            log("no system tray")
            return
        self.tray = QSystemTrayIcon(make_icon())
        self.tray.setToolTip("Snowfall: click for settings")
        m = QMenu()
        self.menu = m
        act_settings = QAction("Settings…", m)
        act_settings.triggered.connect(self.show_settings)
        m.addAction(act_settings)
        self.act_pause = QAction("Pause snow", m, checkable=True)
        self.act_pause.toggled.connect(self.set_paused)
        m.addAction(self.act_pause)
        self.act_front = QAction("Snow in front of windows", m, checkable=True)
        self.act_front.setChecked(self.cfg.mode == "front")
        self.act_front.toggled.connect(lambda v: self.set_option("mode", "front" if v else "behind"))
        m.addAction(self.act_front)
        self.act_focus = QAction("Freeze while another window is focused", m, checkable=True)
        self.act_focus.setChecked(self.cfg.pause_unfocused)
        self.act_focus.toggled.connect(lambda v: (self.set_option("pause_unfocused", bool(v)),
                                                  self.settings and self.settings.sync()))
        m.addAction(self.act_focus)
        sub = m.addMenu("Amount of snow")
        for name, val in PRESETS.items():
            a = QAction(name, sub)
            a.triggered.connect(lambda _=False, v=val: self.set_amount(v))
            sub.addAction(a)
        act_clear = QAction("Clear snow (send the snowplow)", m)
        act_clear.triggered.connect(self.world.start_plows)
        m.addAction(act_clear)
        m.addSeparator()
        act_quit = QAction("Quit", m)
        act_quit.triggered.connect(self.qapp.quit)
        m.addAction(act_quit)
        self.tray.setContextMenu(m)
        self.tray.activated.connect(
            lambda reason: self.show_settings() if reason == QSystemTrayIcon.Trigger else None)
        self.tray.show()

    def set_amount(self, v):
        self.set_option("amount", v)
        if self.settings:
            self.settings.sync()

    def set_paused(self, v):
        self.paused = v
        self.update_running()

    def update_running(self):
        """Hide the overlays and stop the frame timer completely while paused."""
        off = self.paused or self.fs_paused
        for o in self.overlays:
            o.setVisible(not off)
            o._input_key = "reset"
            if off:
                self.world.fun.held = None
        if off:
            self.timer.stop()
        else:
            self.last = time.monotonic()
            self.apply_fps()
            if IS_WIN:
                QTimer.singleShot(50, self.fix_z_order)

    # -- main loop ----------------------------------------------------------
    def tick(self):
        now = time.monotonic()
        dt = min(0.05, now - self.last)
        self.last = now
        if self.paused or self.fs_paused:
            return
        # Fallback cursor source when KWin isn't feeding us. Only X11 can report
        # the global cursor to a normal app; on Wayland QCursor.pos() is stale.
        if self.kwin_seen == 0.0 and (self.x11 or IS_WIN):
            pos = QCursor.pos()
            self.world.set_cursor(float(pos.x()), float(pos.y()), now)
        if not self.focus_paused:
            self.world.step(dt, now)
        self.update_interaction()
        tiles = self.world.dirty
        if tiles:
            for o in self.overlays:
                o.flush_dirty(tiles)
            self.world.dirty = set()

    # -- snowballs / animals: clicking and dragging ----------------------------
    def update_interaction(self):
        w = self.world
        fun = w.fun
        obj = None
        if not self.focus_paused and w.cursor is not None:
            cx, cy = w.cursor
            if fun.held is not None:
                obj = fun.held
            elif not (self.cfg.mode == "behind" and w.point_in_window(cx, cy)):
                obj = fun.object_at(cx, cy)
        if obj is None:
            kind = None
        elif isinstance(obj, Animal):
            kind = "pet"
        elif isinstance(obj, Igloo):
            kind = "pet"
        else:
            kind = "drag" if fun.held is not None else "grab"
        for o in self.overlays:
            g = o.geo
            r = None
            if obj is not None:
                if fun.held is not None:
                    r = QRect(0, 0, g.width(), g.height())    # keep the drag while it lasts
                else:
                    b = obj.bbox()
                    r = QRect(int(b[0]) - g.x() - 6, int(b[1]) - g.y() - 6,
                              int(b[2] - b[0]) + 12, int(b[3] - b[1]) + 12)
                    if not r.intersects(QRect(0, 0, g.width(), g.height())):
                        r = None
            self.input.set(o, r)
            o.set_cursor_kind(kind if r is not None else None)

    def mouse_press(self, x, y):
        self.world.set_cursor(x, y, time.monotonic())
        self.world.fun.press(x, y)

    def mouse_move(self, x, y):
        self.world.set_cursor(x, y, time.monotonic())
        self.world.fun.drag(x, y)

    def mouse_release(self, x, y):
        self.world.fun.release(x, y)

    def shutdown(self):
        save_settings(self.cfg.as_dict())
        self.unload_kwin()
        if self.script_path:
            try:
                os.remove(self.script_path)
            except OSError:
                pass


def make_windows_shortcuts(autostart):
    """Start-menu (and optionally sign-in) shortcuts to the snowfall.exe launcher
    that pip created next to this Python. QFile.link makes a .lnk on Windows."""
    from PySide6.QtCore import QFile
    exe = os.path.join(os.path.dirname(sys.executable), "snowfall.exe")
    if not os.path.exists(exe):
        print("snowfall.exe not found next to", sys.executable, file=sys.stderr)
        return 1
    progs = os.path.join(os.environ["APPDATA"], "Microsoft", "Windows", "Start Menu", "Programs")
    links = [os.path.join(progs, "Snowfall.lnk")]
    startup = os.path.join(progs, "Startup", "Snowfall.lnk")
    if autostart:
        links.append(startup)
    elif os.path.exists(startup):
        os.remove(startup)
    for lnk in links:
        if os.path.exists(lnk):
            os.remove(lnk)
        if not QFile.link(exe, lnk):
            print("could not create", lnk, file=sys.stderr)
            return 1
    return 0


def main():
    global VERBOSE
    choose_platform()
    args, cfg = parse_args(sys.argv[1:])
    VERBOSE = args.verbose
    if args.make_shortcuts:
        sys.exit(make_windows_shortcuts(args.make_shortcuts == "autostart"))
    QGuiApplication.setDesktopFileName(APP_ID)
    qapp = QApplication(sys.argv[:1])
    qapp.setApplicationName("Snowfall")
    qapp.setQuitOnLastWindowClosed(False)

    # Already running? Then just open its settings window (or tell it to quit).
    if HAVE_DBUS:
        bus = QDBusConnection.sessionBus()
        if bus.isConnected() and bus.interface().isServiceRegistered(DBUS_SERVICE).value():
            other = QDBusInterface(DBUS_SERVICE, DBUS_PATH, DBUS_SERVICE, bus)
            if args.quit:
                other.call("Quit")
                print("snowfall closed.")
            else:
                other.call("ShowSettings")
                print("snowfall is already running; opened its settings window.")
            return
    else:
        sock = QLocalSocket()
        sock.connectToServer(APP_ID)
        if sock.waitForConnected(500):
            sock.write(b"quit\n" if args.quit else b"settings\n")
            sock.flush()
            sock.waitForBytesWritten(500)
            sock.disconnectFromServer()
            print("snowfall closed." if args.quit else
                  "snowfall is already running; opened its settings window.")
            return
    if args.quit:
        print("snowfall isn't running.")
        return

    app = SnowApp(qapp, args, cfg)
    if not HAVE_DBUS:
        # single-instance endpoint for platforms without D-Bus (Windows)
        QLocalServer.removeServer(APP_ID)
        server = QLocalServer()
        if server.listen(APP_ID):
            def on_conn():
                c = server.nextPendingConnection()
                if c is None:
                    return

                def on_read():
                    if b"quit" in bytes(c.readAll()):
                        qapp.quit()
                    else:
                        app.show_settings()
                c.readyRead.connect(on_read)
                c.disconnected.connect(c.deleteLater)
            server.newConnection.connect(on_conn)
            app.local_server = server
    signal.signal(signal.SIGINT, lambda *_: qapp.quit())
    signal.signal(signal.SIGTERM, lambda *_: qapp.quit())
    qapp.aboutToQuit.connect(app.shutdown)
    sys.exit(qapp.exec())


if __name__ == "__main__":
    main()
