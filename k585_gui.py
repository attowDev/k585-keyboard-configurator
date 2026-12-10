"""
GTK 4 / libadwaita front-end for k585 (start with `k585 gui`).

Design follows Piper: a header bar with the profile picker and an Apply
button; every change is staged locally and only written to the keyboard
when Apply is pressed. All USB work runs on a background thread so the
window never freezes.

Requires: python3-gi, python3-gi-cairo, GTK >= 4.6, libadwaita >= 1.1
"""
from __future__ import annotations

import colorsys
import copy
import json
import os
import queue
import time
import sys
import threading
import traceback

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
import cairo  # noqa: E402  (pycairo, needed by Gtk.DrawingArea)
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

import k585 as K  # noqa: E402

APP_ID = "io.github.k585.K585"
CUSTOM_MODE = 20

# ---------------------------------------------------------------------------
# Names shown to people
# ---------------------------------------------------------------------------
EFFECT_TITLES = {code: name for code, (_slug, name) in K.MODES.items()}
EFFECT_TITLES[CUSTOM_MODE] = "Custom (per-key)"
EFFECT_TITLES[21] = "Effect 21"

CAP_LABELS = {"esc": "Esc", "tab": "Tab", "capslock": "Caps", "lshift": "Shift", "lctrl": "Ctrl",
              "lalt": "Alt", "space": "Space", "fn": "Fn"}

# What is printed on each physical K585 key. The Windows software calls the
# ` and T keys "G7" and "G6" (they are macro-capable), so both names are shown.
PHYS_LABELS = {
    "esc": "Esc", "tab": "Tab", "capslock": "Caps Lock", "lshift": "Shift", "lctrl": "Ctrl",
    "lalt": "Alt", "space": "Space (thumb)", "fn": "Fn", "g7": "` ~  (G7)", "g6": "T  (G6)",
    "g1": "G1", "g2": "G2", "g3": "G3", "g4": "G4", "g5": "G5",
}
PHYS_SHORT = {"g7": "`~", "g6": "T", "capslock": "Caps", "space": "Space"}


def phys_label(name: str, short: bool = False) -> str:
    if short:
        return PHYS_SHORT.get(name, CAP_LABELS.get(name, name.upper()))
    return PHYS_LABELS.get(name, name.upper())

KEY_PRETTY = {
    "esc": "Esc", "enter": "Enter", "backspace": "Backspace", "tab": "Tab", "space": "Space",
    "minus": "-", "equal": "=", "lbracket": "[", "rbracket": "]", "backslash": "\\",
    "semicolon": ";", "apostrophe": "'", "grave": "`", "comma": ",", "dot": ".", "slash": "/",
    "capslock": "Caps Lock", "printscreen": "Print Screen", "scrolllock": "Scroll Lock",
    "pause": "Pause", "insert": "Insert", "home": "Home", "pageup": "Page Up", "delete": "Delete",
    "end": "End", "pagedown": "Page Down", "right": "Right", "left": "Left", "down": "Down",
    "up": "Up", "numlock": "Num Lock", "menu": "Menu", "nonus_backslash": "ISO \\",
    "lctrl": "Left Ctrl", "lshift": "Left Shift", "lalt": "Left Alt", "lmeta": "Left Super",
    "rctrl": "Right Ctrl", "rshift": "Right Shift", "ralt": "Right Alt", "rmeta": "Right Super",
    "kp_slash": "Keypad /", "kp_asterisk": "Keypad *", "kp_minus": "Keypad -", "kp_plus": "Keypad +",
    "kp_enter": "Keypad Enter", "kp_dot": "Keypad .",
}
KEY_SHORT = {
    "capslock": "Caps", "backspace": "Bksp", "printscreen": "PrtSc", "scrolllock": "ScrLk",
    "pageup": "PgUp", "pagedown": "PgDn", "delete": "Del", "insert": "Ins", "numlock": "NumLk",
    "right": "→", "left": "←", "down": "↓", "up": "↑", "lctrl": "Ctrl", "lshift": "Shift",
    "lalt": "Alt", "lmeta": "Super", "rctrl": "RCtrl", "rshift": "RShift", "ralt": "AltGr",
    "rmeta": "RSuper", "nonus_backslash": "ISO\\",
}
MEDIA_PRETTY = {
    "mediaplayer": "Media player", "playpause": "Play / Pause", "stop": "Stop",
    "prev": "Previous track", "next": "Next track", "voldown": "Volume down", "volup": "Volume up",
    "mute": "Mute", "www-home": "Browser home", "www-refresh": "Browser refresh",
    "www-stop": "Browser stop", "www-back": "Browser back", "www-forward": "Browser forward",
    "www-favorites": "Favourites", "www-search": "Search", "mycomputer": "My computer",
    "calc": "Calculator", "mail": "E-mail",
}
MEDIA_SHORT = {
    "mediaplayer": "Player", "playpause": "Play", "stop": "Stop", "prev": "Prev", "next": "Next",
    "voldown": "Vol−", "volup": "Vol+", "mute": "Mute", "www-home": "Home", "www-refresh": "Reload",
    "www-stop": "Stop", "www-back": "Back", "www-forward": "Fwd", "www-favorites": "Fav",
    "www-search": "Search", "mycomputer": "PC", "calc": "Calc", "mail": "Mail",
}
MOUSE_CHOICES = [
    ("Left click", "LMB", bytes([0x01, 0x01, 0x01])),
    ("Right click", "RMB", bytes([0x01, 0x01, 0x02])),
    ("Middle click", "MMB", bytes([0x01, 0x01, 0x04])),
    ("Wheel up", "Wh↑", bytes([0x01, 0x05, 0x01])),
    ("Wheel down", "Wh↓", bytes([0x01, 0x05, 0xFF])),
]
KEY_CHOICES = [k for k, v in K.HID_KEYS.items() if v < 0xE0]
MEDIA_CHOICES = list(K.MEDIA_KEYS)
MODIFIER_ORDER = ["lctrl", "lshift", "lalt", "lmeta", "rctrl", "rshift", "ralt", "rmeta"]
ACTIONS = ["Default", "Keyboard key", "Modifier keys", "Mouse", "Multimedia", "Macro", "Disabled"]
PALETTE = ["#ff0000", "#ff7a00", "#ffe600", "#00e03c", "#00e5ff", "#0050ff",
           "#8a2bff", "#ff00b4", "#ffffff"]

# Linux evdev key codes (GDK hardware keycode - 8) -> our key names
EVDEV = {1: "esc", 12: "minus", 13: "equal", 14: "backspace", 15: "tab", 26: "lbracket",
         27: "rbracket", 28: "enter", 29: "lctrl", 39: "semicolon", 40: "apostrophe", 41: "grave",
         42: "lshift", 43: "backslash", 51: "comma", 52: "dot", 53: "slash", 54: "rshift",
         55: "kp_asterisk", 56: "lalt", 57: "space", 58: "capslock", 69: "numlock", 70: "scrolllock",
         71: "kp7", 72: "kp8", 73: "kp9", 74: "kp_minus", 75: "kp4", 76: "kp5", 77: "kp6",
         78: "kp_plus", 79: "kp1", 80: "kp2", 81: "kp3", 82: "kp0", 83: "kp_dot",
         86: "nonus_backslash", 87: "f11", 88: "f12", 96: "kp_enter", 97: "rctrl", 98: "kp_slash",
         99: "printscreen", 100: "ralt", 102: "home", 103: "up", 104: "pageup", 105: "left",
         106: "right", 107: "end", 108: "down", 109: "pagedown", 110: "insert", 111: "delete",
         119: "pause", 125: "lmeta", 126: "rmeta", 127: "menu"}
for _i, _c in enumerate("1234567890"):
    EVDEV[2 + _i] = _c
for _i, _c in enumerate("qwertyuiop"):
    EVDEV[16 + _i] = _c
for _i, _c in enumerate("asdfghjkl"):
    EVDEV[30 + _i] = _c
for _i, _c in enumerate("zxcvbnm"):
    EVDEV[44 + _i] = _c
for _i in range(10):
    EVDEV[59 + _i] = f"f{_i + 1}"
for _i in range(12):
    EVDEV[183 + _i] = f"f{_i + 13}"


def keycode_to_name(keycode: int) -> str | None:
    return EVDEV.get(keycode - 8)


def pretty_key(name: str) -> str:
    if name in KEY_PRETTY:
        return KEY_PRETTY[name]
    if name.startswith("kp") and name[2:].isdigit():
        return f"Keypad {name[2:]}"
    return name.upper()


def describe(entry: bytes, macros=None, short: bool = False) -> str:
    d = K.describe_entry(entry)
    if d == "disabled":
        return "Off" if short else "Disabled"
    if d.startswith("macro:"):
        i = int(d[6:])
        if short:
            return f"M{i + 1}"
        name = macros[i].name if macros and i < len(macros) and macros[i].name else f"#{i + 1}"
        return f"Macro {name}"
    if d.startswith("media:"):
        k = d[6:]
        return (MEDIA_SHORT if short else MEDIA_PRETTY).get(k, k)
    for label, sh, e in MOUSE_CHOICES:
        if e == bytes(entry):
            return sh if short else label
    if d.startswith(("raw:", "system:", "key:", "mouse:", "wheel:")):
        return d
    if d.startswith("g") and d[1:].isdigit():
        return d.upper()
    parts = d.split("+")
    if short:
        return "+".join(KEY_SHORT.get(p, CAP_LABELS.get(p, p.upper())) for p in parts)
    return " + ".join(pretty_key(p) for p in parts)


def hex_to_rgb(h: str) -> tuple[int, int, int]:
    v = int(h.lstrip("#"), 16)
    return (v >> 16) & 255, (v >> 8) & 255, v & 255


def to_rgba(rgb) -> Gdk.RGBA:
    c = Gdk.RGBA()
    c.parse("#%02x%02x%02x" % tuple(rgb))
    return c


def from_rgba(c: Gdk.RGBA) -> tuple[int, int, int]:
    return tuple(max(0, min(255, int(round(v * 255)))) for v in (c.red, c.green, c.blue))


def build_slots(default: bytes) -> dict[str, int]:
    """Physical K585 key -> keymap slot, found through the keyboard's default layout."""
    by_name = K.keymap_slots(default)
    used = set(by_name.values())
    slots = {n: by_name[n] for n in K.K585_LEDS if n in by_name}
    for name, led in K.K585_LEDS.items():
        if name in slots or name == "fn":   # never touch Fn: it drives the keyboard's own layer
            continue
        entry = bytes(default[led * 3:led * 3 + 3])
        if len(entry) == 3 and entry != b"\0\0\0" and led not in used:
            slots[name] = led          # fall back to matrix position == slot
    return slots


CSS = """
.effect-card { padding: 10px 12px; border-radius: 12px; min-height: 40px; }
.effect-card label { font-weight: 600; }
.effect-card:checked { background-color: @accent_bg_color; color: @accent_fg_color; }
.swatch { min-width: 26px; min-height: 26px; padding: 0; border-radius: 9999px;
          box-shadow: inset 0 0 0 2px alpha(black, 0.15); }
.swatch:hover { box-shadow: inset 0 0 0 2px alpha(@accent_color, 0.9); }
.keyboard-stage { background-color: alpha(@view_fg_color, 0.04); border-radius: 18px; padding: 12px; }
.hint-card { padding: 10px 14px; }
.mono { font-family: monospace; font-size: 9pt; }
.rec-button:checked { background-color: @error_bg_color; color: @error_fg_color; }
.sidebar-pane { background-color: alpha(@view_fg_color, 0.03); }
""" + "".join(f".swatch-{i} {{ background: {c}; }}\n" for i, c in enumerate(PALETTE))


# ---------------------------------------------------------------------------
# Small widget helpers
# ---------------------------------------------------------------------------
class ColorPicker:
    """Gtk.ColorDialogButton on GTK >= 4.10, Gtk.ColorButton before."""

    def __init__(self, on_change):
        self.on_change = on_change
        self._quiet = False
        if hasattr(Gtk, "ColorDialogButton"):
            dialog = Gtk.ColorDialog()
            dialog.set_with_alpha(False)
            self.widget = Gtk.ColorDialogButton(dialog=dialog)
            self.widget.connect("notify::rgba", self._changed)
        else:
            self.widget = Gtk.ColorButton()
            self.widget.set_use_alpha(False)
            self.widget.connect("color-set", self._changed)
        self.widget.set_valign(Gtk.Align.CENTER)
        self.widget.set_tooltip_text("Pick any colour")

    def set(self, rgb) -> None:
        self._quiet = True
        try:
            self.widget.set_rgba(to_rgba(rgb))
        finally:
            self._quiet = False

    def get(self):
        return from_rgba(self.widget.get_rgba())

    def _changed(self, *_a):
        if not self._quiet:
            self.on_change(self.get())


def swatch_box(callback) -> Gtk.Box:
    box = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
    for i, hx in enumerate(PALETTE):
        b = Gtk.Button()
        b.add_css_class("swatch")
        b.add_css_class(f"swatch-{i}")
        b.set_tooltip_text(hx)
        b.connect("clicked", lambda _b, c=hex_to_rgb(hx): callback(c))
        box.append(b)
    return box


def make_scale(lo: int, hi: int, labels: dict[int, str], callback) -> Gtk.Scale:
    sc = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, 1)
    sc.set_digits(0)
    sc.set_round_digits(0)
    sc.set_draw_value(False)
    sc.set_size_request(260, -1)
    sc.set_valign(Gtk.Align.CENTER)
    for v in range(lo, hi + 1):
        sc.add_mark(v, Gtk.PositionType.BOTTOM, labels.get(v))
    sc.connect("value-changed", lambda s: callback(int(round(s.get_value()))))
    return sc


def string_combo_row(title: str, items: list[str], subtitle: str | None = None) -> Adw.ComboRow:
    row = Adw.ComboRow(title=title)
    if subtitle:
        row.set_subtitle(subtitle)
    row.set_model(Gtk.StringList.new(items))
    return row


def boxed_list() -> Gtk.ListBox:
    lb = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
    lb.add_css_class("boxed-list")
    return lb


# ---------------------------------------------------------------------------
# Keyboard picture
# ---------------------------------------------------------------------------
# An original vector drawing of the K585 (no bitmaps). Units are "design
# pixels" in a 362 x 469 canvas; regular keys use the Windows skin
# rectangles (shifted by SKIN_ORIGIN), odd-shaped keys and the case are
# polygons.
SKIN_ORIGIN = (345, 104)
CANVAS = (362, 469)
KEY_POLYGONS = {
    "g1": [(317, 157), (350, 171), (359, 200), (347, 229), (320, 226), (316, 200)],
    "g2": [(14, 70), (41, 65), (42, 113), (6, 113), (6, 92)],
    "g3": [(6, 116), (42, 116), (42, 158), (10, 158)],
    "g4": [(10, 161), (42, 161), (42, 202), (14, 202)],
    "g5": [(15, 205), (41, 205), (41, 249), (24, 249), (17, 232)],
    "space": [(308, 243), (337, 246), (310, 300), (300, 313), (272, 320), (260, 290)],
}
BODY = [(52, 27), (140, 23), (150, 7), (244, 5), (304, 20), (318, 38), (318, 126), (305, 132),
        (305, 230), (255, 233), (255, 268), (52, 271), (47, 266), (47, 32)]
PLATE = [(56, 52), (301, 52), (301, 229), (252, 229), (252, 263), (56, 263)]
G_POD = [(2, 92), (12, 61), (47, 55), (49, 254), (21, 254), (12, 236), (2, 120)]
WRIST = [(37, 280), (246, 276), (275, 370), (227, 453), (49, 464), (9, 323)]
TOP_BUTTONS = [("M1", 156), ("M2", 180), ("M3", 204), ("M4", 228), ("REC", 258)]
LEGENDS = {
    "esc": "Esc", "g7": "` ~", "tab": "Tab", "capslock": "Caps", "lshift": "Shift",
    "lctrl": "Ctrl", "fn": "Fn", "lalt": "Alt", "g6": "T", "space": "",
}
ACCENT = (0.21, 0.52, 0.89)


def _key_rect(name):
    x, y, w, h = K.K585_GEOMETRY[name]
    return x - SKIN_ORIGIN[0], y - SKIN_ORIGIN[1], w, h


def _key_bbox(name):
    if name in KEY_POLYGONS:
        xs = [p[0] for p in KEY_POLYGONS[name]]
        ys = [p[1] for p in KEY_POLYGONS[name]]
        return min(xs), min(ys), max(xs), max(ys)
    x, y, w, h = _key_rect(name)
    return x, y, x + w, y + h


def _poly(cr, pts):
    cr.move_to(*pts[0])
    for p in pts[1:]:
        cr.line_to(*p)
    cr.close_path()


def _round_poly(cr, pts, r):
    """Polygon with rounded corners."""
    n = len(pts)
    for i in range(n):
        p0, p1, p2 = pts[i - 1], pts[i], pts[(i + 1) % n]
        v1 = (p0[0] - p1[0], p0[1] - p1[1])
        v2 = (p2[0] - p1[0], p2[1] - p1[1])
        l1 = max((v1[0] ** 2 + v1[1] ** 2) ** 0.5, 1e-6)
        l2 = max((v2[0] ** 2 + v2[1] ** 2) ** 0.5, 1e-6)
        rr = min(r, l1 / 2, l2 / 2)
        a = (p1[0] + v1[0] / l1 * rr, p1[1] + v1[1] / l1 * rr)
        b = (p1[0] + v2[0] / l2 * rr, p1[1] + v2[1] / l2 * rr)
        if i == 0:
            cr.move_to(*a)
        else:
            cr.line_to(*a)
        cr.curve_to(p1[0], p1[1], p1[0], p1[1], *b)
    cr.close_path()


def _inset_poly(pts, k):
    cx = sum(p[0] for p in pts) / len(pts)
    cy = sum(p[1] for p in pts) / len(pts)
    return [(cx + (x - cx) * k, cy + (y - cy) * k - 1.2) for x, y in pts]


def _key_path(cr, name):
    if name in KEY_POLYGONS:
        _round_poly(cr, KEY_POLYGONS[name], 4)
    else:
        x, y, w, h = _key_rect(name)
        _round_rect(cr, x - 1, y - 1, w + 2, h + 2, 3.5)


def _face_path(cr, name):
    if name in KEY_POLYGONS:
        _round_poly(cr, _inset_poly(KEY_POLYGONS[name], 0.84), 3.5)
    else:
        x, y, w, h = _key_rect(name)
        _round_rect(cr, x + 2.2, y + 1.2, w - 4.4, h - 5.2, 2.8)


def _point_in_key(name, px, py):
    if name not in KEY_POLYGONS:
        x0, y0, x1, y1 = _key_bbox(name)
        return x0 - 1 <= px <= x1 + 1 and y0 - 1 <= py <= y1 + 1
    pts = KEY_POLYGONS[name]
    inside = False
    j = len(pts) - 1
    for i in range(len(pts)):
        xi, yi = pts[i]
        xj, yj = pts[j]
        if (yi > py) != (yj > py) and px < (xj - xi) * (py - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _round_rect(cr, x, y, w, h, r):
    r = max(0.0, min(r, w / 2, h / 2))
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -1.5708, 0)
    cr.arc(x + w - r, y + h - r, r, 0, 1.5708)
    cr.arc(x + r, y + h - r, r, 1.5708, 3.1416)
    cr.arc(x + r, y + r, r, 3.1416, 4.7124)
    cr.close_path()


def _text(cr, txt, cx, cy, size, maxw, bold=True):
    cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL,
                        cairo.FONT_WEIGHT_BOLD if bold else cairo.FONT_WEIGHT_NORMAL)
    cr.set_font_size(size)
    te = cr.text_extents(txt)
    while te.width > maxw and size > 3:
        size -= 0.25
        cr.set_font_size(size)
        te = cr.text_extents(txt)
    cr.move_to(cx - te.width / 2 - te.x_bearing, cy - te.height / 2 - te.y_bearing)
    cr.show_text(txt)
    return te.width


def _vgrad(y0, y1, top, bottom):
    g = cairo.LinearGradient(0, y0, 0, y1)
    g.add_color_stop_rgb(0, *top)
    g.add_color_stop_rgb(1, *bottom)
    return g


def _mix(a, b, t):
    return tuple(a[i] * (1 - t) + b[i] * t for i in range(3))


class KeyboardView(Gtk.DrawingArea):
    """Vector drawing of the K585 with per-key colours / markings.

    colours: name -> (r,g,b) shows the keys lit (Per-key page); None shows plain keys.
    sublabels: name -> short text shown as a badge (Keys page).
    """

    def __init__(self):
        super().__init__()
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_size_request(340, 420)
        self.colours: dict | None = None
        self.sublabels: dict[str, str] = {}
        self.marked: set[str] = set()
        self.selected: set[str] = set()
        self.disabled: set[str] = set()
        self.hover: str | None = None
        self.show_wrist_rest = True
        self.on_press = None      # (name|None, extend: bool)
        self.on_drag = None       # (name)
        self._xf = (1.0, 0.0, 0.0)
        self._start = (0.0, 0.0)
        self._last = None
        self.set_draw_func(self._draw)
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._drag_begin)
        drag.connect("drag-update", self._drag_update)
        self.add_controller(drag)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._motion)
        motion.connect("leave", self._leave)
        self.add_controller(motion)

    # geometry
    def _layout(self, w, h):
        iw, ih = CANVAS
        pad = 12
        s = max(0.1, min((w - 2 * pad) / iw, (h - 2 * pad) / ih, 3.0))
        self._xf = (s, (w - iw * s) / 2, (h - ih * s) / 2)

    def key_at(self, px, py):
        s, ox, oy = self._xf
        x, y = (px - ox) / s, (py - oy) / s
        for name in K.K585_LEDS:
            if _point_in_key(name, x, y):
                return name
        return None

    # input
    def _drag_begin(self, gesture, x, y):
        self._start = (x, y)
        name = self.key_at(x, y)
        self._last = name
        state = gesture.get_current_event_state()
        extend = bool(state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK))
        if self.on_press:
            self.on_press(name, extend)

    def _drag_update(self, _gesture, dx, dy):
        name = self.key_at(self._start[0] + dx, self._start[1] + dy)
        if name and name != self._last:
            self._last = name
            if self.on_drag:
                self.on_drag(name)

    def _motion(self, _ctl, x, y):
        name = self.key_at(x, y)
        if name != self.hover:
            self.hover = name
            self.set_tooltip_text(phys_label(name) if name else None)
            self.queue_draw()

    def _leave(self, *_a):
        self.hover = None
        self.queue_draw()

    # drawing --------------------------------------------------------------
    def _draw(self, _area, cr, w, h):
        self._layout(w, h)
        s, ox, oy = self._xf
        cr.translate(ox, oy)
        cr.scale(s, s)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        self._draw_case(cr, s)
        colours = self.colours
        if colours is not None:                  # light spill around lit keys, under the caps
            for name in K.K585_LEDS:
                rgb = colours.get(name)
                if rgb is not None and max(rgb) > 6:
                    c = tuple(v / 255 for v in rgb)
                    for width, alpha in ((7, 0.12), (3.5, 0.28)):
                        _key_path(cr, name)
                        cr.set_source_rgba(*c, alpha)
                        cr.set_line_width(width)
                        cr.stroke()
        for name in K.K585_LEDS:
            self._draw_key(cr, name, s)

    def _shadow(self, cr, path_fn, dy=4, alpha=0.35):
        cr.save()
        cr.translate(0, dy)
        path_fn()
        cr.set_source_rgba(0, 0, 0, alpha)
        cr.fill()
        cr.restore()

    def _draw_case(self, cr, s):
        edge = (1, 1, 1, 0.10)
        if self.show_wrist_rest:
            self._shadow(cr, lambda: _round_poly(cr, WRIST, 16), 5, 0.30)
            _round_poly(cr, WRIST, 16)
            cr.set_source(_vgrad(276, 464, (0.17, 0.17, 0.19), (0.11, 0.11, 0.12)))
            cr.fill_preserve()
            cr.set_source_rgba(*edge)
            cr.set_line_width(1)
            cr.stroke()
            _round_poly(cr, _inset_poly(WRIST, 0.93), 12)
            cr.set_source_rgba(1, 1, 1, 0.04)
            cr.set_line_width(1.5)
            cr.stroke()
            cr.move_to(60, 432)                              # decorative trim near the front edge
            cr.line_to(140, 432)
            cr.line_to(150, 424)
            cr.line_to(232, 420)
            cr.set_source_rgba(1, 1, 1, 0.07)
            cr.set_line_width(1.2)
            cr.stroke()

        for poly, r in ((G_POD, 8), (BODY, 10)):
            self._shadow(cr, lambda poly=poly, r=r: _round_poly(cr, poly, r), 5, 0.40)
        for poly in (KEY_POLYGONS["g1"], KEY_POLYGONS["space"]):  # thumb pods
            pod = _inset_poly(poly, 1.14)
            self._shadow(cr, lambda pod=pod: _round_poly(cr, pod, 7), 4, 0.40)
            _round_poly(cr, pod, 7)
            cr.set_source(_vgrad(150, 330, (0.20, 0.20, 0.22), (0.13, 0.13, 0.15)))
            cr.fill_preserve()
            cr.set_source_rgba(*edge)
            cr.set_line_width(1)
            cr.stroke()
        for poly, r in ((G_POD, 8), (BODY, 10)):
            _round_poly(cr, poly, r)
            cr.set_source(_vgrad(0, 275, (0.22, 0.22, 0.245), (0.14, 0.14, 0.155)))
            cr.fill_preserve()
            cr.set_source_rgba(*edge)
            cr.set_line_width(1)
            cr.stroke()

        _round_poly(cr, PLATE, 5)                            # recessed switch plate
        cr.set_source_rgb(0.055, 0.055, 0.065)
        cr.fill_preserve()
        cr.set_source_rgba(0, 0, 0, 0.6)
        cr.set_line_width(1.5)
        cr.stroke()

        for label, x in TOP_BUTTONS:                         # profile / record buttons
            w = 22 if label == "REC" else 18
            _round_rect(cr, x, 15, w, 8, 2)
            cr.set_source(_vgrad(15, 23, (0.30, 0.30, 0.33), (0.20, 0.20, 0.22)))
            cr.fill()
            cr.set_source_rgba(0.75, 0.75, 0.8, 0.9)
            _text(cr, label, x + w / 2, 19, 4.2, w - 3)
        cr.set_source_rgba(1, 1, 1, 0.22)                    # model name, engraved
        _text(cr, "K585", 98, 39, 8, 60)

    def _draw_key(self, cr, name, s):
        rgb = self.colours.get(name) if self.colours is not None else None
        lit = rgb is not None and max(rgb) > 6
        led = tuple(v / 255 for v in rgb) if rgb is not None else None
        top, bottom, skirt = (0.27, 0.27, 0.30), (0.20, 0.20, 0.225), (0.10, 0.10, 0.115)
        legend = (0.86, 0.86, 0.89)
        if lit:
            top, bottom = _mix(top, led, 0.22), _mix(bottom, led, 0.18)
            skirt = _mix(skirt, led, 0.35)
            legend = _mix(led, (1, 1, 1), 0.25)
        elif rgb is not None:                                # LED off
            legend = (0.40, 0.40, 0.43)
        elif name in self.marked:
            top, bottom = _mix(top, ACCENT, 0.45), _mix(bottom, ACCENT, 0.40)
            legend = (1, 1, 1)
        if name == self.hover and name not in self.disabled:
            top, bottom = _mix(top, (1, 1, 1), 0.12), _mix(bottom, (1, 1, 1), 0.10)

        x0, y0, x1, y1 = _key_bbox(name)
        _key_path(cr, name)                                  # skirt
        cr.set_source_rgb(*skirt)
        cr.fill_preserve()
        cr.set_source_rgba(0, 0, 0, 0.7)
        cr.set_line_width(0.8)
        cr.stroke()
        _face_path(cr, name)                                 # top face
        cr.set_source(_vgrad(y0, y1, top, bottom))
        cr.fill_preserve()
        cr.set_source_rgba(1, 1, 1, 0.10)
        cr.set_line_width(0.6)
        cr.stroke()

        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2 - 1.5
        if name in KEY_POLYGONS:
            cy += 0.5
        if self.sublabels.get(name):
            cy -= 4 if name not in KEY_POLYGONS else 6
        label = LEGENDS.get(name, name.upper())
        cr.set_source_rgb(*legend)
        if name == "space":                                  # the thumb key carries a light bar
            cr.move_to(281, 296)
            cr.line_to(298, 272)
            cr.set_line_width(2)
            cr.set_line_cap(cairo.LINE_CAP_ROUND)
            cr.stroke()
        elif label:
            size = 7.5 if len(label) <= 2 else 6.0
            _text(cr, label, cx, cy, size, x1 - x0 - 6)

        if name in self.disabled:
            _key_path(cr, name)
            cr.set_source_rgba(0, 0, 0, 0.55)
            cr.fill()
        if name in self.selected:
            _key_path(cr, name)
            cr.set_source_rgb(*ACCENT)
            cr.set_line_width(3.0 / s)
            cr.stroke()
            _key_path(cr, name)
            cr.set_source_rgba(1, 1, 1, 0.9)
            cr.set_line_width(1.0 / s)
            cr.stroke()
        sub = self.sublabels.get(name)
        if sub:
            maxw = x1 - x0 - 2
            cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            cr.set_font_size(6)
            tw = min(cr.text_extents(sub).width, maxw - 4)
            bw, bh = tw + 5, 8
            by = y1 + 1 - bh if name not in KEY_POLYGONS else (y0 + y1) / 2 + 5
            _round_rect(cr, (x0 + x1) / 2 - bw / 2, by, bw, bh, bh / 2)
            cr.set_source_rgb(*ACCENT)
            cr.fill_preserve()
            cr.set_source_rgba(1, 1, 1, 0.6)
            cr.set_line_width(0.5)
            cr.stroke()
            cr.set_source_rgb(1, 1, 1)
            _text(cr, sub, (x0 + x1) / 2, by + bh / 2, 6, maxw - 4)


# ---------------------------------------------------------------------------
# Staged state
# ---------------------------------------------------------------------------
class Model:
    def __init__(self, info: bytes, default, macros, profiles):
        self.info = bytes(info)
        self.modes = []
        for b in self.info[K.INFO_MODE_LIST:]:
            if b == 0:
                break
            self.modes.append(b)
        self.capacity = self.info[K.INFO_MACRO_UNITS] * 128
        self.active = min(self.info[K.INFO_ACTIVE_PROFILE], K.NUM_PROFILES - 1)
        self.default = bytes(default) if default is not None else None
        self.slots = build_slots(self.default) if self.default else {}
        self.cfg0 = [bytearray(p[0]) for p in profiles]
        self.col0 = [bytearray(p[1]) for p in profiles]
        self.km0 = [bytearray(p[2]) if p[2] is not None else None for p in profiles]
        self.macros_ok = macros is not None
        self.macros0 = copy.deepcopy(macros or [])
        self.revert()

    def revert(self):
        self.cfg = [bytearray(c) for c in self.cfg0]
        self.col = [bytearray(c) for c in self.col0]
        self.km = [bytearray(k) if k is not None else None for k in self.km0]
        self.macros = copy.deepcopy(self.macros0)

    def macros_dirty(self) -> bool:
        return self.macros_ok and K.encode_macros(self.macros) != K.encode_macros(self.macros0)

    def profile_dirty(self, p: int) -> bool:
        return (self.cfg[p] != self.cfg0[p] or self.col[p] != self.col0[p]
                or (self.km[p] is not None and self.km[p] != self.km0[p]))

    def dirty(self) -> bool:
        return self.macros_dirty() or any(self.profile_dirty(p) for p in range(K.NUM_PROFILES))

    def snapshot(self):
        return ([bytearray(c) for c in self.cfg], [bytearray(c) for c in self.col],
                [bytearray(k) if k is not None else None for k in self.km], copy.deepcopy(self.macros))

    def commit(self, snap):
        cfg, col, km, macros = snap
        self.cfg0, self.col0, self.km0, self.macros0 = cfg, col, km, macros

    def macro_bytes(self) -> bytes:
        data = K.encode_macros(self.macros)
        if len(data) > self.capacity:
            data = K.encode_macros(self.macros, with_names=False)
        return data


# ---------------------------------------------------------------------------
# Background worker (one thread, FIFO, so USB access is never concurrent)
# ---------------------------------------------------------------------------
class Worker:
    def __init__(self):
        self.q: queue.Queue = queue.Queue()
        threading.Thread(target=self._loop, daemon=True).start()

    def submit(self, fn, done, fail):
        self.q.put((fn, done, fail))

    def _loop(self):
        while True:
            fn, done, fail = self.q.get()
            try:
                res = fn()
            except Exception as e:  # noqa: BLE001 - reported in the UI
                tb = traceback.format_exc()
                GLib.idle_add(_call_once, fail, e, tb)
            else:
                GLib.idle_add(_call_once, done, res)


def _call_once(fn, *args):
    fn(*args)
    return False


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------
class LightingPage(Adw.PreferencesPage):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self._loading = False
        self.cards: dict[int, Gtk.ToggleButton] = {}

        g = Adw.PreferencesGroup(title="Effect", description="How the keys light up in this profile")
        self.flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True,
                                max_children_per_line=5, min_children_per_line=2,
                                column_spacing=8, row_spacing=8)
        g.add(self.flow)
        self.add(g)
        self.custom_hint = Adw.ActionRow(title="Per-key colours",
                                         subtitle="This effect shows the colours you paint on the Per-key page")
        edit = Gtk.Button(label="Edit colours", valign=Gtk.Align.CENTER)
        edit.connect("clicked", lambda _b: win.stack.set_visible_child_name("perkey"))
        self.custom_hint.add_suffix(edit)
        hint_group = Adw.PreferencesGroup()
        hint_group.add(self.custom_hint)
        self.add(hint_group)

        g = Adw.PreferencesGroup(title="Colour")
        row = Adw.ActionRow(title="Effect colour", subtitle="Used by single-colour effects")
        row.add_suffix(swatch_box(self.set_colour))
        self.picker = ColorPicker(self.set_colour)
        row.add_suffix(self.picker.widget)
        g.add(row)
        self.random_row = Adw.ActionRow(title="Colourful", subtitle="Cycle through colours instead of using one")
        self.random_sw = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.random_sw.connect("notify::active", lambda sw, _p: self._set(K.CFG_RANDOM, 1 if sw.get_active() else 0))
        self.random_row.add_suffix(self.random_sw)
        self.random_row.set_activatable_widget(self.random_sw)
        g.add(self.random_row)
        self.add(g)

        g = Adw.PreferencesGroup(title="Animation")
        row = Adw.ActionRow(title="Brightness")
        self.bright = make_scale(0, K.BRIGHTNESS_MAX, {0: "Off", K.BRIGHTNESS_MAX: "Max"},
                                 lambda v: self._set(K.CFG_BRIGHTNESS, v))
        row.add_suffix(self.bright)
        g.add(row)
        self.speed_row = Adw.ActionRow(title="Speed")
        self.speed = make_scale(0, K.SPEED_MAX, {0: "0", K.SPEED_MAX: str(K.SPEED_MAX)},
                                lambda v: self._set(K.CFG_SPEED, v))
        self.speed_row.add_suffix(self.speed)
        g.add(self.speed_row)
        self.dir_row = Adw.ActionRow(title="Direction")
        box = Gtk.Box(valign=Gtk.Align.CENTER)
        box.add_css_class("linked")
        self.dir_a = Gtk.ToggleButton(label="Normal")
        self.dir_b = Gtk.ToggleButton(label="Reverse")
        self.dir_b.set_group(self.dir_a)
        self.dir_a.connect("toggled", lambda b: b.get_active() and self._set(K.CFG_DIRECTION, 0x00))
        self.dir_b.connect("toggled", lambda b: b.get_active() and self._set(K.CFG_DIRECTION, 0xFF))
        box.append(self.dir_a)
        box.append(self.dir_b)
        self.dir_row.add_suffix(box)
        g.add(self.dir_row)
        self.add(g)

    def build_cards(self, modes: list[int]):
        first = None
        for code in modes or list(K.MODES):
            btn = Gtk.ToggleButton()
            lbl = Gtk.Label(label=EFFECT_TITLES.get(code, f"Effect {code}"), wrap=True,
                            justify=Gtk.Justification.CENTER, max_width_chars=14)
            btn.set_child(lbl)
            btn.add_css_class("effect-card")
            if first is None:
                first = btn
            else:
                btn.set_group(first)
            btn.connect("toggled", self._card_toggled, code)
            self.flow.insert(btn, -1)
            self.cards[code] = btn

    def _card_toggled(self, btn, code):
        if btn.get_active():
            self._set(K.CFG_MODE, code)
            self.custom_hint.set_visible(code == CUSTOM_MODE)
            self.random_row.set_sensitive(code in K.RANDOM_CAPABLE)

    def _set(self, off, val):
        if not self._loading:
            self.win.edit_cfg(off, bytes([val]) if isinstance(val, int) else bytes(val))

    def set_colour(self, rgb):
        if self._loading:
            return
        self.picker.set(rgb)
        self.win.edit_cfg(K.CFG_COLOR, bytes(rgb))
        if self.random_sw.get_active():
            self.random_sw.set_active(False)    # picking a colour turns "Colourful" off, as in Windows

    def load(self):
        c = self.win.model.cfg[self.win.p]
        self._loading = True
        try:
            mode = c[K.CFG_MODE]
            if mode in self.cards:
                self.cards[mode].set_active(True)
            else:
                for b in self.cards.values():
                    b.set_active(False)
            self.custom_hint.set_visible(mode == CUSTOM_MODE)
            self.picker.set(tuple(c[K.CFG_COLOR:K.CFG_COLOR + 3]))
            self.random_sw.set_active(bool(c[K.CFG_RANDOM]))
            self.random_row.set_sensitive(mode in K.RANDOM_CAPABLE)
            self.bright.set_value(min(c[K.CFG_BRIGHTNESS], K.BRIGHTNESS_MAX))
            self.speed.set_value(min(c[K.CFG_SPEED], K.SPEED_MAX))
            (self.dir_b if c[K.CFG_DIRECTION] else self.dir_a).set_active(True)
        finally:
            self._loading = False


class PerKeyPage(Gtk.Box):
    def __init__(self, win):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                         margin_top=12, margin_bottom=12, margin_start=18, margin_end=18)
        self.win = win
        self.brush = (255, 0, 0)

        self.hint = Gtk.Box(spacing=12)
        self.hint.add_css_class("card")
        self.hint.add_css_class("hint-card")
        icon = Gtk.Image(icon_name="dialog-information-symbolic")
        lbl = Gtk.Label(label="These colours only show while the profile uses the “Custom (per-key)” effect.",
                        xalign=0, hexpand=True, wrap=True)
        use = Gtk.Button(label="Use per-key effect", valign=Gtk.Align.CENTER)
        use.add_css_class("suggested-action")
        use.connect("clicked", lambda _b: (win.edit_cfg(K.CFG_MODE, bytes([CUSTOM_MODE])), win.refresh()))
        for w in (icon, lbl, use):
            self.hint.append(w)
        self.append(self.hint)

        stage = Gtk.Box()
        stage.add_css_class("keyboard-stage")
        self.kb = KeyboardView()
        self.kb.on_press = self._press
        self.kb.on_drag = self._drag
        stage.append(self.kb)
        self.append(stage)

        bar = Gtk.Box(spacing=14, halign=Gtk.Align.CENTER)
        tools = Gtk.Box()
        tools.add_css_class("linked")
        self.paint_btn = Gtk.ToggleButton(child=Adw.ButtonContent(icon_name="document-edit-symbolic", label="Paint"))
        self.paint_btn.set_tooltip_text("Click or drag over keys to paint them")
        self.select_btn = Gtk.ToggleButton(child=Adw.ButtonContent(icon_name="edit-select-all-symbolic", label="Select"))
        self.select_btn.set_tooltip_text("Click keys to select (Ctrl-click to add), then pick a colour")
        self.select_btn.set_group(self.paint_btn)
        self.paint_btn.set_active(True)
        self.select_btn.connect("toggled", lambda _b: self._clear_selection())
        tools.append(self.paint_btn)
        tools.append(self.select_btn)
        bar.append(tools)
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        bar.append(swatch_box(self.set_brush))
        self.picker = ColorPicker(self.set_brush)
        self.picker.set(self.brush)
        bar.append(self.picker.widget)
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))

        group = Gio.SimpleActionGroup()
        for nm, fn in (("fill", self.fill_all), ("off", self.all_off), ("rainbow", self.rainbow),
                       ("gaming", self.gaming), ("select-all", self.select_all)):
            a = Gio.SimpleAction.new(nm, None)
            a.connect("activate", lambda _a, _p, f=fn: f())
            group.add_action(a)
        ca = Gio.SimpleAction.new("copy", GLib.VariantType.new("i"))
        ca.connect("activate", lambda _a, v: self.copy_from(v.get_int32()))
        group.add_action(ca)
        self.insert_action_group("perkey", group)
        menu = Gio.Menu()
        sec = Gio.Menu()
        sec.append("Fill every key with this colour", "perkey.fill")
        sec.append("Turn every key off", "perkey.off")
        sec.append("Select all keys", "perkey.select-all")
        menu.append_section(None, sec)
        sec = Gio.Menu()
        sec.append("Rainbow", "perkey.rainbow")
        sec.append("Gaming (WASD)", "perkey.gaming")
        menu.append_section("Presets", sec)
        sub = Gio.Menu()
        for i in range(K.NUM_PROFILES):
            item = Gio.MenuItem.new(f"Profile {i + 1}", None)
            item.set_action_and_target_value("perkey.copy", GLib.Variant.new_int32(i))
            sub.append_item(item)
        menu.append_submenu("Copy colours from", sub)
        mb = Gtk.MenuButton(child=Adw.ButtonContent(icon_name="view-more-symbolic", label="More"), menu_model=menu)
        bar.append(mb)
        self.append(bar)

    @property
    def p(self):
        return self.win.p

    def _paint(self, names, rgb=None):
        rgb = rgb or self.brush
        col = self.win.model.col[self.p]
        for n in names:
            led = K.K585_LEDS[n]
            col[led * 3:led * 3 + 3] = bytes(rgb)
            self.kb.colours[n] = tuple(rgb)
        self.win.changed()
        self.kb.queue_draw()

    def _press(self, name, extend):
        if self.paint_btn.get_active():
            if name:
                self._paint([name])
            return
        if name is None:
            self._clear_selection()
            return
        if extend:
            self.kb.selected ^= {name}
        else:
            self.kb.selected = {name}
        self.kb.queue_draw()

    def _drag(self, name):
        if self.paint_btn.get_active():
            self._paint([name])
        else:
            self.kb.selected.add(name)
            self.kb.queue_draw()

    def _clear_selection(self):
        self.kb.selected = set()
        self.kb.queue_draw()

    def set_brush(self, rgb):
        self.brush = tuple(rgb)
        self.picker.set(rgb)
        if self.select_btn.get_active() and self.kb.selected:
            self._paint(list(self.kb.selected))

    def select_all(self):
        self.select_btn.set_active(True)
        self.kb.selected = set(K.K585_LEDS)
        self.kb.queue_draw()

    def fill_all(self):
        self._paint(list(K.K585_LEDS))

    def all_off(self):
        self._paint(list(K.K585_LEDS), (0, 0, 0))

    def rainbow(self):
        centres = {n: (_key_bbox(n)[0] + _key_bbox(n)[2]) / 2 for n in K.K585_LEDS}
        lo, hi = min(centres.values()), max(centres.values())
        for n, cx in centres.items():
            hue = (cx - lo) / (hi - lo) * 0.85
            r, g, b = colorsys.hsv_to_rgb(hue, 1, 1)
            self._paint([n], (int(r * 255), int(g * 255), int(b * 255)))

    def gaming(self):
        self._paint(list(K.K585_LEDS), (0, 30, 90))
        self._paint(["w", "a", "s", "d", "space"], (255, 0, 0))
        self._paint(["g1", "g2", "g3", "g4", "g5"], (255, 110, 0))
        self._paint(["esc", "1", "2", "3", "4", "5"], (255, 255, 255))

    def copy_from(self, src):
        self.win.model.col[self.p][:] = self.win.model.col[src]
        self.win.changed()
        self.load()

    def load(self):
        col = self.win.model.col[self.p]
        self.kb.colours = {n: tuple(col[i * 3:i * 3 + 3]) for n, i in K.K585_LEDS.items()}
        self.hint.set_visible(self.win.model.cfg[self.p][K.CFG_MODE] != CUSTOM_MODE)
        self.kb.queue_draw()


class KeysPage(Gtk.Box):
    def __init__(self, win):
        super().__init__(spacing=0)
        self.win = win
        self._loading = False
        self.key: str | None = None

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, hexpand=True,
                       margin_top=12, margin_bottom=12, margin_start=18, margin_end=12)
        stage = Gtk.Box()
        stage.add_css_class("keyboard-stage")
        self.kb = KeyboardView()
        self.kb.on_press = self._press
        self.kb.on_drag = None
        stage.append(self.kb)
        left.append(stage)
        tip = Gtk.Label(label="Click a key to change what it does. Blue keys have a custom function.")
        tip.add_css_class("dim-label")
        left.append(tip)
        self.append(left)

        self.panel = Adw.PreferencesPage()
        self.panel.set_size_request(400, -1)
        self.panel.set_hexpand(False)
        self.append(self.panel)

        self.key_group = Adw.PreferencesGroup(title="No key selected",
                                              description="Pick a key on the keyboard")
        self.panel.add(self.key_group)
        self.action_row = string_combo_row("Action", ACTIONS)
        self.action_row.connect("notify::selected", self._action_changed)
        self.key_group.add(self.action_row)

        self.detail = Gtk.Stack(vhomogeneous=False)
        self.detail.set_margin_top(12)
        self.key_group.add(self.detail)
        self.detail.add_named(Gtk.Box(), "none")

        lb = boxed_list()
        self.key_row = string_combo_row("Key", [pretty_key(k) for k in KEY_CHOICES])
        if hasattr(self.key_row, "set_enable_search"):
            self.key_row.set_enable_search(True)
        self.key_row.connect("notify::selected", self._controls_changed)
        lb.append(self.key_row)
        cap = Adw.ActionRow(title="Capture", subtitle="Press the key you want")
        self.capture_btn = Gtk.ToggleButton(label="Press a key…", valign=Gtk.Align.CENTER)
        self.capture_btn.connect("toggled", self._capture_toggled)
        cap.add_suffix(self.capture_btn)
        lb.append(cap)
        self.detail.add_named(lb, "key")

        lb = boxed_list()
        self.mod_checks = {}
        for m in MODIFIER_ORDER:
            row = Adw.ActionRow(title=pretty_key(m))
            chk = Gtk.CheckButton(valign=Gtk.Align.CENTER)
            chk.connect("toggled", self._controls_changed)
            row.add_prefix(chk)
            row.set_activatable_widget(chk)
            lb.append(row)
            self.mod_checks[m] = chk
        self.detail.add_named(lb, "mods")

        lb = boxed_list()
        self.mouse_row = string_combo_row("Button", [m[0] for m in MOUSE_CHOICES])
        self.mouse_row.connect("notify::selected", self._controls_changed)
        lb.append(self.mouse_row)
        self.detail.add_named(lb, "mouse")

        lb = boxed_list()
        self.media_row = string_combo_row("Function", [MEDIA_PRETTY[m] for m in MEDIA_CHOICES])
        self.media_row.connect("notify::selected", self._controls_changed)
        lb.append(self.media_row)
        self.detail.add_named(lb, "media")

        self.macro_stack = Gtk.Stack()
        lb = boxed_list()
        self.macro_row = Adw.ComboRow(title="Macro")
        self.macro_row.set_model(Gtk.StringList.new([]))
        self.macro_row.connect("notify::selected", self._controls_changed)
        lb.append(self.macro_row)
        self.macro_stack.add_named(lb, "list")
        empty = Gtk.Label(label="No macros yet. Create one on the Macros page.", wrap=True)
        empty.add_css_class("dim-label")
        self.macro_stack.add_named(empty, "empty")
        self.detail.add_named(self.macro_stack, "macro")

        self.changed_group = Adw.PreferencesGroup(title="Changed keys")
        reset = Gtk.Button(label="Reset all", valign=Gtk.Align.CENTER)
        reset.add_css_class("flat")
        reset.connect("clicked", lambda _b: self.reset_all())
        self.changed_group.set_header_suffix(reset)
        self.panel.add(self.changed_group)
        self._changed_rows: list = []

    @property
    def p(self):
        return self.win.p

    @property
    def available(self):
        m = self.win.model
        return m.default is not None and m.km[self.p] is not None

    def _entry(self, name) -> bytes:
        slot = self.win.model.slots[name]
        return bytes(self.win.model.km[self.p][slot * 3:slot * 3 + 3])

    def _default(self, name) -> bytes:
        slot = self.win.model.slots[name]
        return bytes(self.win.model.default[slot * 3:slot * 3 + 3])

    def _press(self, name, _extend):
        if not name or not self.available:
            return
        if name not in self.win.model.slots:
            self.win.toast(f"{phys_label(name)} can't be reassigned")
            return
        self.key = name
        self.kb.selected = {name}
        self.kb.queue_draw()
        self._show_key()

    def _show_key(self):
        name = self.key
        if name is None:
            self.key_group.set_title("No key selected")
            self.key_group.set_description("Pick a key on the keyboard")
            self.action_row.set_sensitive(False)
            self.detail.set_visible_child_name("none")
            return
        entry, default = self._entry(name), self._default(name)
        self.key_group.set_title(phys_label(name))
        self.key_group.set_description(f"Currently: {describe(entry, self.win.model.macros)}")
        self.action_row.set_sensitive(True)
        self._loading = True
        try:
            self._refresh_macro_names()
            t, a, b = entry
            if entry == default:
                act = 0
            elif entry == b"\0\0\0":
                act = 6
            elif t == 0x02 and a == 0x02 and K.HID_NAMES.get(b) in KEY_CHOICES:
                act = 1
                self.key_row.set_selected(KEY_CHOICES.index(K.HID_NAMES[b]))
            elif t == 0x02 and a == 0x01:
                act = 2
                for m, chk in self.mod_checks.items():
                    chk.set_active(bool(b & K.MODIFIER_BITS[m]))
            elif any(entry == e for _l, _s, e in MOUSE_CHOICES):
                act = 3
                self.mouse_row.set_selected([e for _l, _s, e in MOUSE_CHOICES].index(entry))
            elif t == 0x03 and K.MEDIA_NAMES.get(a | b << 8) in MEDIA_CHOICES:
                act = 4
                self.media_row.set_selected(MEDIA_CHOICES.index(K.MEDIA_NAMES[a | b << 8]))
            elif t == 0x05 and a == 0x01:
                act = 5
                if b < len(self.win.model.macros):
                    self.macro_row.set_selected(b)
            else:
                act = 0
            self.action_row.set_selected(act)
            self._show_detail(act)
        finally:
            self._loading = False

    def _show_detail(self, act):
        self.detail.set_visible_child_name({1: "key", 2: "mods", 3: "mouse", 4: "media", 5: "macro"}.get(act, "none"))

    def _refresh_macro_names(self):
        macros = self.win.model.macros
        names = [f"{i + 1}. {m.name or 'Unnamed'}" for i, m in enumerate(macros)]
        model = self.macro_row.get_model()
        model.splice(0, model.get_n_items(), names)
        self.macro_stack.set_visible_child_name("list" if names else "empty")

    def _action_changed(self, *_a):
        act = self.action_row.get_selected()
        self._show_detail(act)
        if not self._loading:
            self._controls_changed()

    def _controls_changed(self, *_a):
        if self._loading or self.key is None:
            return
        act = self.action_row.get_selected()
        entry = None
        if act == 0:
            entry = self._default(self.key)
        elif act == 1:
            entry = bytes([0x02, 0x02, K.HID_KEYS[KEY_CHOICES[self.key_row.get_selected()]]])
        elif act == 2:
            mask = sum(K.MODIFIER_BITS[m] for m, c in self.mod_checks.items() if c.get_active())
            if mask:
                entry = bytes([0x02, 0x01, mask])
        elif act == 3:
            entry = MOUSE_CHOICES[self.mouse_row.get_selected()][2]
        elif act == 4:
            u = K.MEDIA_KEYS[MEDIA_CHOICES[self.media_row.get_selected()]]
            entry = bytes([0x03, u & 0xFF, u >> 8])
        elif act == 5:
            i = self.macro_row.get_selected()
            if self.win.model.macros and i < len(self.win.model.macros):
                entry = bytes([0x05, 0x01, i])
        elif act == 6:
            entry = b"\0\0\0"
        if entry is not None:
            self.win.edit_key(self.p, self.key, entry)
            self.key_group.set_description(f"Currently: {describe(entry, self.win.model.macros)}")
            self._decorate()

    def _capture_toggled(self, btn):
        if btn.get_active():
            btn.set_label("Listening…")
            self.win.listen_keys(self._captured)
        else:
            btn.set_label("Press a key…")
            self.win.listen_keys(None)

    def _captured(self, name, pressed):
        if not pressed:
            return True
        if name in K.MODIFIER_BITS:
            self.action_row.set_selected(2)
            for m, chk in self.mod_checks.items():
                chk.set_active(m == name)
        elif name in KEY_CHOICES:
            if self.action_row.get_selected() != 1:
                self.action_row.set_selected(1)
            self.key_row.set_selected(KEY_CHOICES.index(name))
        else:
            self.win.toast("That key isn't supported")
            return True
        self.capture_btn.set_active(False)
        return True

    def reset_all(self):
        m = self.win.model
        if m.default is None or m.km[self.p] is None:
            return
        m.km[self.p][:] = m.default[:len(m.km[self.p])]
        self.win.changed()
        self.load()

    def _decorate(self):
        m = self.win.model
        self.kb.marked = set()
        self.kb.sublabels = {}
        self.kb.disabled = {n for n in K.K585_LEDS if n not in m.slots}
        for row in self._changed_rows:
            self.changed_group.remove(row)
        self._changed_rows = []
        if not self.available:
            return
        for name in K.K585_LEDS:
            if name not in m.slots:
                continue
            e, d = self._entry(name), self._default(name)
            if e != d:
                self.kb.marked.add(name)
                self.kb.sublabels[name] = describe(e, m.macros, short=True)
                row = Adw.ActionRow(title=phys_label(name),
                                    subtitle=describe(e, m.macros))
                row.set_activatable(True)
                row.connect("activated", lambda _r, n=name: self._press(n, False))
                undo = Gtk.Button(icon_name="edit-undo-symbolic", valign=Gtk.Align.CENTER,
                                  tooltip_text="Restore this key")
                undo.add_css_class("flat")
                undo.connect("clicked", lambda _b, n=name: self._restore_key(n))
                row.add_suffix(undo)
                self.changed_group.add(row)
                self._changed_rows.append(row)
        self.changed_group.set_description(None if self._changed_rows else "All keys do what is printed on them")
        self.kb.queue_draw()

    def _restore_key(self, name):
        self.win.edit_key(self.p, name, self._default(name))
        if self.key == name:
            self._show_key()
        self._decorate()

    def load(self):
        if not self.available:
            self.key_group.set_title("Key assignment unavailable")
            self.key_group.set_description("The key layout could not be read. See Device → Diagnostics.")
            self.action_row.set_sensitive(False)
            return
        if self.key and self.key not in self.win.model.slots:
            self.key = None
        self._decorate()
        self._show_key()


class MacrosPage(Gtk.Box):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self._loading = False
        self.index: int | None = None
        self._down: set[str] = set()
        self._last_t: int | None = None

        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        side.add_css_class("sidebar-pane")
        side.set_size_request(260, -1)
        scroller = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.listbox = Gtk.ListBox()
        self.listbox.add_css_class("navigation-sidebar")
        self.listbox.connect("row-selected", self._row_selected)
        scroller.set_child(self.listbox)
        side.append(scroller)
        new = Gtk.Button(child=Adw.ButtonContent(icon_name="list-add-symbolic", label="New macro"),
                         margin_start=12, margin_end=12)
        new.add_css_class("pill")
        new.connect("clicked", lambda _b: self.new_macro())
        side.append(new)
        self.usage = Gtk.LevelBar(min_value=0, max_value=1, margin_start=12, margin_end=12)
        side.append(self.usage)
        self.usage_label = Gtk.Label(margin_bottom=12)
        self.usage_label.add_css_class("dim-label")
        self.usage_label.add_css_class("caption")
        side.append(self.usage_label)
        self.append(side)
        self.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))

        self.right = Gtk.Stack(hexpand=True)
        self.right.add_named(Adw.StatusPage(icon_name="media-record-symbolic", title="Macros",
                                            description="A macro plays a sequence of keys when you press "
                                                        "a key it is assigned to.\nCreate one with “New macro”."),
                             "empty")
        self.right.add_named(Adw.StatusPage(icon_name="dialog-warning-symbolic", title="Macros unavailable",
                                            description="Macro memory could not be read from the keyboard. "
                                                        "See Device → Diagnostics."), "unavailable")
        editor = Adw.PreferencesPage()
        self.right.add_named(editor, "editor")
        self.append(self.right)

        g = Adw.PreferencesGroup(title="Macro")
        row = Adw.ActionRow(title="Name")
        self.name_entry = Gtk.Entry(valign=Gtk.Align.CENTER, hexpand=True, max_length=40)
        self.name_entry.connect("changed", self._name_changed)
        row.add_suffix(self.name_entry)
        g.add(row)
        row = Adw.ActionRow(title="Repeat", subtitle="How many times the macro plays")
        self.cycles = Gtk.SpinButton.new_with_range(1, 255, 1)
        self.cycles.set_valign(Gtk.Align.CENTER)
        self.cycles.connect("value-changed", self._cycles_changed)
        row.add_suffix(self.cycles)
        g.add(row)
        self.used_row = Adw.ActionRow(title="Assigned to")
        g.add(self.used_row)
        editor.add(g)

        g = Adw.PreferencesGroup(title="Steps")
        head = Gtk.Box(spacing=6)
        self.rec_btn = Gtk.ToggleButton(child=Adw.ButtonContent(icon_name="media-record-symbolic", label="Record"))
        self.rec_btn.add_css_class("rec-button")
        self.rec_btn.set_tooltip_text("Type on your keyboard to record key presses and timing")
        self.rec_btn.connect("toggled", self._record_toggled)
        head.append(self.rec_btn)
        add_pop = Gtk.Popover()
        pop_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=6, margin_bottom=6,
                          margin_start=6, margin_end=6)
        self.script_entry = Gtk.Entry(placeholder_text="tap:a  down:lctrl tap:c up:lctrl  text:hello",
                                      width_chars=36)
        self.script_entry.connect("activate", lambda _e: self._add_script(add_pop))
        pop_box.append(self.script_entry)
        hint = Gtk.Label(label="tap: down: up: text: delay:MS · mouse:left wheel:up media:volup",
                         xalign=0)
        hint.add_css_class("dim-label")
        hint.add_css_class("caption")
        pop_box.append(hint)
        add_btn = Gtk.Button(label="Add steps")
        add_btn.add_css_class("suggested-action")
        add_btn.connect("clicked", lambda _b: self._add_script(add_pop))
        pop_box.append(add_btn)
        add_pop.set_child(pop_box)
        head.append(Gtk.MenuButton(icon_name="list-add-symbolic", popover=add_pop, tooltip_text="Add steps"))
        clear = Gtk.Button(icon_name="edit-clear-all-symbolic", tooltip_text="Remove all steps")
        clear.connect("clicked", lambda _b: self._clear_steps())
        head.append(clear)
        g.set_header_suffix(head)
        self.rec_delays = Gtk.Switch(valign=Gtk.Align.CENTER, active=True)
        row = Adw.ActionRow(title="Record timing", subtitle="Keep the pauses between key presses")
        row.add_suffix(self.rec_delays)
        row.set_activatable_widget(self.rec_delays)
        g.add(row)
        self.steps = boxed_list()
        self.steps.set_margin_top(12)
        g.add(self.steps)
        self._step_rows: list = []
        editor.add(g)

        g = Adw.PreferencesGroup()
        delete = Gtk.Button(label="Delete macro", halign=Gtk.Align.START)
        delete.add_css_class("destructive-action")
        delete.connect("clicked", lambda _b: self.delete_macro())
        g.add(delete)
        editor.add(g)

    @property
    def macro(self):
        m = self.win.model
        return m.macros[self.index] if self.index is not None and self.index < len(m.macros) else None

    # list
    def load(self):
        m = self.win.model
        if not m.macros_ok:
            self.right.set_visible_child_name("unavailable")
            return
        self._loading = True
        try:
            while (row := self.listbox.get_row_at_index(0)) is not None:
                self.listbox.remove(row)
            for i, mac in enumerate(m.macros):
                lbl = Gtk.Label(label=f"{i + 1}. {mac.name or 'Unnamed'}", xalign=0,
                                ellipsize=Pango.EllipsizeMode.END, margin_top=6, margin_bottom=6)
                self.listbox.append(lbl)
            if self.index is not None and self.index < len(m.macros):
                self.listbox.select_row(self.listbox.get_row_at_index(self.index))
            else:
                self.index = None
        finally:
            self._loading = False
        self._update_usage()
        self._show_editor()

    def _row_selected(self, _lb, row):
        if self._loading:
            return
        self._stop_recording()
        self.index = row.get_index() if row is not None else None
        self._show_editor()

    def _update_usage(self):
        m = self.win.model
        used = len(m.macro_bytes()) if m.macros else 0
        cap = max(m.capacity, 1)
        self.usage.set_value(min(used / cap, 1))
        self.usage_label.set_label(f"{used} of {m.capacity} bytes used")
        if used > m.capacity:
            self.usage_label.add_css_class("error")
        else:
            self.usage_label.remove_css_class("error")

    def _show_editor(self):
        mac = self.macro
        if mac is None:
            self.right.set_visible_child_name("empty")
            return
        self.right.set_visible_child_name("editor")
        self._loading = True
        try:
            self.name_entry.set_text(mac.name)
            self.cycles.set_value(mac.cycles)
        finally:
            self._loading = False
        self._update_used_by()
        self._rebuild_steps()

    def _update_used_by(self):
        m = self.win.model
        uses = []
        for p in range(K.NUM_PROFILES):
            if m.km[p] is None:
                continue
            for name, slot in m.slots.items():
                if bytes(m.km[p][slot * 3:slot * 3 + 3]) == bytes([0x05, 0x01, self.index]):
                    uses.append(f"{phys_label(name)} (profile {p + 1})")
        self.used_row.set_subtitle(", ".join(uses) if uses else "No key yet – assign it on the Keys page")

    def _rebuild_steps(self):
        for row in self._step_rows:
            self.steps.remove(row)
        self._step_rows = []
        mac = self.macro
        if mac is None:
            return
        for i, act in enumerate(mac.actions):
            verb, _, what = act.describe().partition(":")
            what = what.split("/")[0]
            what = describe(K.encode_target(what), self.win.model.macros) if self._is_target(what) else what
            row = Adw.ActionRow(title=f"{'Release' if act.release else 'Press'} {what}")
            row.add_prefix(Gtk.Image(icon_name="go-up-symbolic" if act.release else "go-down-symbolic"))
            spin = Gtk.SpinButton.new_with_range(0, 40950, 10)
            spin.set_value(act.delay_ms)
            spin.set_valign(Gtk.Align.CENTER)
            spin.set_tooltip_text("Pause before this step, in milliseconds")
            spin.connect("value-changed", self._delay_changed, i)
            row.add_suffix(spin)
            row.add_suffix(Gtk.Label(label="ms"))
            rm = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Remove step")
            rm.add_css_class("flat")
            rm.connect("clicked", lambda _b, idx=i: self._remove_step(idx))
            row.add_suffix(rm)
            self.steps.append(row)
            self._step_rows.append(row)
        if not mac.actions:
            row = Adw.ActionRow(title="No steps yet", subtitle="Press Record and type, or use +")
            self.steps.append(row)
            self._step_rows.append(row)

    @staticmethod
    def _is_target(what: str) -> bool:
        try:
            K.encode_target(what)
            return True
        except ValueError:
            return False

    # edits
    def _edited(self, rebuild_list=False):
        self.win.changed()
        self._update_usage()
        if rebuild_list:
            row = self.listbox.get_row_at_index(self.index) if self.index is not None else None
            if row is not None and self.macro is not None:
                row.get_child().set_label(f"{self.index + 1}. {self.macro.name or 'Unnamed'}")

    def _name_changed(self, entry):
        if not self._loading and self.macro is not None:
            self.macro.name = entry.get_text()
            self._edited(rebuild_list=True)

    def _cycles_changed(self, spin):
        if not self._loading and self.macro is not None:
            self.macro.cycles = int(spin.get_value())
            self._edited()

    def _delay_changed(self, spin, i):
        if self.macro is not None and i < len(self.macro.actions):
            self.macro.actions[i].delay_ms = int(spin.get_value()) // 10 * 10
            self._edited()

    def _remove_step(self, i):
        if self.macro is not None:
            del self.macro.actions[i]
            self._rebuild_steps()
            self._edited()

    def _clear_steps(self):
        if self.macro is not None:
            self.macro.actions.clear()
            self._rebuild_steps()
            self._edited()

    def _add_script(self, popover):
        if self.macro is None:
            return
        try:
            acts = K.parse_macro_script(self.script_entry.get_text())
        except (ValueError, KeyError) as e:
            self.win.toast(f"Can't add steps: {e}")
            return
        self.macro.actions.extend(acts)
        self.script_entry.set_text("")
        popover.popdown()
        self._rebuild_steps()
        self._edited()

    def new_macro(self):
        m = self.win.model
        if not m.macros_ok:
            return
        m.macros.append(K.Macro(f"Macro {len(m.macros) + 1}", 1, []))
        self.index = len(m.macros) - 1
        self.win.changed()
        self.load()

    def delete_macro(self):
        if self.macro is None:
            return
        self._stop_recording()
        self.win.delete_macro(self.index)
        self.index = None
        self.load()

    # recording
    def _record_toggled(self, btn):
        if btn.get_active():
            self._down = set()
            self._last_t = None
            self.win.listen_keys(self._record_key)
            self.win.toast("Recording – type your macro, then press Record again")
        else:
            self._finish_recording()

    def _stop_recording(self):
        if self.rec_btn.get_active():
            self.rec_btn.set_active(False)

    def _finish_recording(self):
        self.win.listen_keys(None)
        mac = self.macro
        if mac is not None:
            for name in list(self._down):   # release anything still held
                mac.actions.append(self._action(name, True))
            self._down = set()
            self._rebuild_steps()
            self._edited()

    def _action(self, name, release):
        if name in K.MODIFIER_BITS:
            return K.MacroAction(K.ACT_KEY, bytes([0x01, K.MODIFIER_BITS[name]]), release, 10)
        return K.MacroAction(K.ACT_KEY, bytes([0x02, K.HID_KEYS[name]]), release, 10)

    def _record_key(self, name, pressed):
        mac = self.macro
        if mac is None or name is None:
            return True
        if pressed and name in self._down:
            return True                     # auto-repeat
        if not pressed and name not in self._down:
            return True                     # was held before recording started
        (self._down.add if pressed else self._down.discard)(name)
        now = GLib.get_monotonic_time() // 1000
        act = self._action(name, not pressed)
        # Like the Windows recorder, each step stores the pause since the previous step.
        if self._last_t is not None and self.rec_delays.get_active():
            act.delay_ms = max(10, min(40950, int(round((now - self._last_t) / 10)) * 10))
        self._last_t = now
        mac.actions.append(act)
        self._rebuild_steps()
        self._edited()
        return True


class DevicePage(Adw.PreferencesPage):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self._loading = False

        g = Adw.PreferencesGroup(title="Keyboard")
        self.model_row = Adw.ActionRow(title="Model")
        self.conn_row = Adw.ActionRow(title="Connection")
        self.info_row = Adw.ActionRow(title="Device information")
        for r in (self.model_row, self.conn_row, self.info_row):
            if hasattr(r, "set_subtitle_selectable"):     # libadwaita >= 1.3
                r.set_subtitle_selectable(True)
            g.add(r)
        self.add(g)

        g = Adw.PreferencesGroup(title="Profiles")
        self.active_row = string_combo_row("Profile in use", [f"Profile {i + 1}" for i in range(K.NUM_PROFILES)],
                                           "Switches the keyboard immediately")
        self.active_row.connect("notify::selected", self._active_changed)
        g.add(self.active_row)
        self.copy_row = string_combo_row("Copy this profile to", [f"Profile {i + 1}" for i in range(K.NUM_PROFILES)],
                                         "Lighting, per-key colours and key assignments")
        copy_btn = Gtk.Button(label="Copy", valign=Gtk.Align.CENTER)
        copy_btn.connect("clicked", lambda _b: self._copy_profile())
        self.copy_row.add_suffix(copy_btn)
        g.add(self.copy_row)
        row = Adw.ActionRow(title="Reset key assignments", subtitle="Every key of this profile does its default job")
        reset = Gtk.Button(label="Reset", valign=Gtk.Align.CENTER)
        reset.add_css_class("destructive-action")
        reset.connect("clicked", lambda _b: (win.keys.reset_all(), win.toast("Keys reset – press Apply to save")))
        row.add_suffix(reset)
        g.add(row)
        self.add(g)

        g = Adw.PreferencesGroup(title="Performance")
        self.rate_row = string_combo_row("USB report rate", ["125 Hz", "250 Hz", "500 Hz", "1000 Hz"],
                                         "The keyboard reconnects for a moment when this changes")
        self.rate_row.connect("notify::selected", self._rate_changed)
        g.add(self.rate_row)
        self.add(g)

        g = Adw.PreferencesGroup(title="Backup",
                                 description="Saves all four profiles, colours, keys and macros as a file")
        row = Adw.ActionRow(title="Back up to a file")
        b = Gtk.Button(label="Save…", valign=Gtk.Align.CENTER)
        b.connect("clicked", lambda _b: win.backup())
        row.add_suffix(b)
        g.add(row)
        row = Adw.ActionRow(title="Restore from a file")
        b = Gtk.Button(label="Open…", valign=Gtk.Align.CENTER)
        b.connect("clicked", lambda _b: win.restore())
        row.add_suffix(b)
        g.add(row)
        self.add(g)

        g = Adw.PreferencesGroup(
            title="Diagnostics",
            description="The log records everything this app does with the keyboard. "
                        "Include it when reporting a problem.")
        row = Adw.ActionRow(title="USB log", subtitle="Opens in its own window and updates live")
        b = Gtk.Button(label="Open log", valign=Gtk.Align.CENTER)
        b.connect("clicked", lambda _b: win.show_log())
        row.add_suffix(b)
        g.add(row)
        row = Adw.ActionRow(title="Log USB packets",
                            subtitle="Also record every raw 64-byte packet sent (→) and received (←)")
        self.verbose_sw = Gtk.Switch(valign=Gtk.Align.CENTER, active=win.verbose)
        self.verbose_sw.connect("notify::active", lambda sw, _p: win.set_verbose(sw.get_active()))
        row.add_suffix(self.verbose_sw)
        row.set_activatable_widget(self.verbose_sw)
        g.add(row)
        row = Adw.ActionRow(title="Copy log to clipboard")
        b = Gtk.Button(icon_name="edit-copy-symbolic", valign=Gtk.Align.CENTER, tooltip_text="Copy log")
        b.add_css_class("flat")
        b.connect("clicked", lambda _b: win.copy_log())
        row.add_suffix(b)
        g.add(row)
        self.add(g)

    def load(self):
        w, m = self.win, self.win.model
        self._loading = True
        try:
            self.model_row.set_subtitle(w.dev.name)
            self.conn_row.set_subtitle(f"{w.dev.path or 'simulated'}  ·  USB {w.dev.vid:04x}:{w.dev.pid:04x}")
            self.info_row.set_subtitle(m.info[:K.INFO_ACTIVE_PROFILE].hex(" "))
            self.active_row.set_selected(m.active)
            self.copy_row.set_selected((w.p + 1) % K.NUM_PROFILES)
            self.rate_row.set_selected(min(m.cfg[w.p][K.CFG_REPORT_RATE], 3))
        finally:
            self._loading = False

    def _active_changed(self, *_a):
        if not self._loading:
            self.win.set_active_profile(self.active_row.get_selected())

    def _rate_changed(self, *_a):
        if not self._loading:
            self.win.edit_cfg(K.CFG_REPORT_RATE, bytes([self.rate_row.get_selected()]))

    def _copy_profile(self):
        dst = self.copy_row.get_selected()
        src = self.win.p
        if dst == src:
            self.win.toast("Choose a different profile to copy to")
            return
        m = self.win.model
        m.cfg[dst][:] = m.cfg[src]
        m.col[dst][:] = m.col[src]
        if m.km[src] is not None and m.km[dst] is not None:
            m.km[dst][:] = m.km[src]
        self.win.changed()
        self.win.toast(f"Profile {src + 1} copied to profile {dst + 1} – press Apply to save")


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------
class LogWindow(Adw.Window):
    """Live view of the USB log."""

    def __init__(self, win):
        super().__init__(transient_for=win, title="K585 USB log", default_width=820, default_height=540)
        self.set_hide_on_close(True)
        self.win = win
        header = Adw.HeaderBar()
        packets = Gtk.ToggleButton(label="Packets", active=win.verbose,
                                   tooltip_text="Record every raw USB packet")
        packets.connect("toggled", lambda b: win.set_verbose(b.get_active()))
        header.pack_start(packets)
        self.packets = packets
        clear = Gtk.Button(icon_name="edit-clear-all-symbolic", tooltip_text="Clear log")
        clear.connect("clicked", lambda _b: win.log_buffer.set_text(""))
        header.pack_end(clear)
        copy_b = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Copy log")
        copy_b.connect("clicked", lambda _b: win.copy_log())
        header.pack_end(copy_b)
        self.view = Gtk.TextView(buffer=win.log_buffer, editable=False, cursor_visible=False,
                                 monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                 top_margin=8, bottom_margin=8, left_margin=10, right_margin=10)
        self.scroller = Gtk.ScrolledWindow(vexpand=True, hexpand=True)
        self.scroller.set_child(self.view)
        self.end_mark = win.log_buffer.create_mark(None, win.log_buffer.get_end_iter(), False)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(header)
        box.append(self.scroller)
        self.set_content(box)

    def follow(self):
        if self.get_visible():
            buf = self.win.log_buffer
            buf.move_mark(self.end_mark, buf.get_end_iter())
            self.view.scroll_mark_onscreen(self.end_mark)


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app, opener, verbose: bool):
        super().__init__(application=app, title="Redragon K585")
        self.set_default_size(1120, 760)
        self.opener = opener
        self.verbose = verbose
        self.dev = None
        self.model: Model | None = None
        self.worker = Worker()
        self._busy = 0
        self._profile_loading = False
        self._force_close = False
        self._key_listener = None
        self._chooser = None
        self.log_buffer = Gtk.TextBuffer()
        self._log_window = None

        header = Adw.HeaderBar()
        self.profile_model = Gtk.StringList.new([f"Profile {i + 1}" for i in range(K.NUM_PROFILES)])
        self.profile_dd = Gtk.DropDown(model=self.profile_model)
        self.profile_dd.set_tooltip_text("Profile being edited")
        self.profile_dd.connect("notify::selected", self._profile_changed)
        header.pack_start(self.profile_dd)

        self.stack = Adw.ViewStack()
        self.switcher = Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(self.switcher)

        menu = Gio.Menu()
        menu.append("Reload from keyboard", "win.reload")
        menu.append("Back up to file…", "win.backup")
        menu.append("Restore from file…", "win.restore")
        menu.append("About", "win.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Menu"))
        self.apply_btn = Gtk.Button(label="Apply", tooltip_text="Write changes to the keyboard (Ctrl+S)")
        self.apply_btn.add_css_class("suggested-action")
        self.apply_btn.connect("clicked", lambda _b: self.apply())
        header.pack_end(self.apply_btn)
        self.revert_btn = Gtk.Button(icon_name="edit-undo-symbolic", tooltip_text="Discard changes")
        self.revert_btn.connect("clicked", lambda _b: self.revert())
        header.pack_end(self.revert_btn)
        self.spinner = Gtk.Spinner()
        header.pack_end(self.spinner)
        self.header = header

        self.lighting = LightingPage(self)
        self.perkey = PerKeyPage(self)
        self.keys = KeysPage(self)
        self.macros = MacrosPage(self)
        self.device = DevicePage(self)
        for name, title, icon, page in (
                ("lighting", "Lighting", "weather-clear-symbolic", self.lighting),
                ("perkey", "Per-key", "applications-graphics-symbolic", self.perkey),
                ("keys", "Keys", "input-keyboard-symbolic", self.keys),
                ("macros", "Macros", "media-record-symbolic", self.macros),
                ("device", "Device", "preferences-system-symbolic", self.device)):
            sp = self.stack.add_titled(page, name, title)
            sp.set_icon_name(icon)

        self.outer = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        spin = Gtk.Spinner(width_request=32, height_request=32, halign=Gtk.Align.CENTER)
        spin.start()
        loading = Adw.StatusPage(title="Connecting to the keyboard…", child=spin)
        self.outer.add_named(loading, "loading")
        self.error_page = Adw.StatusPage(icon_name="input-keyboard-symbolic", title="Keyboard not found")
        retry = Gtk.Button(label="Try again", halign=Gtk.Align.CENTER)
        retry.add_css_class("pill")
        retry.add_css_class("suggested-action")
        retry.connect("clicked", lambda _b: self.connect_device())
        self.error_page.set_child(retry)
        self.outer.add_named(self.error_page, "error")
        self.outer.add_named(self.stack, "main")

        self.toasts = Adw.ToastOverlay()
        self.toasts.set_child(self.outer)
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        root.append(header)
        root.append(self.toasts)
        self.set_content(root)

        for name, fn in (("reload", self.reload), ("backup", self.backup), ("restore", self.restore),
                         ("about", self.about), ("apply", self.apply)):
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda _a, _p, f=fn: f())
            self.add_action(a)
        app.set_accels_for_action("win.apply", ["<Control>s"])

        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key_pressed)
        keys.connect("key-released", self._key_released)
        self.add_controller(keys)
        self.connect("close-request", self._close_request)

        self._show_main(False)
        self.connect_device()

    # -- plumbing -----------------------------------------------------------
    @property
    def p(self) -> int:
        sel = self.profile_dd.get_selected()
        return sel if 0 <= sel < K.NUM_PROFILES else 0

    def log(self, line: str, stamp: str | None = None):
        """Append to the USB log (main thread only)."""
        stamp = stamp or time.strftime("%H:%M:%S")
        buf = self.log_buffer
        for part in line.rstrip("\n").split("\n"):
            buf.insert(buf.get_end_iter(), f"{stamp}  {part}\n")
        if buf.get_line_count() > 5000:
            end = buf.get_iter_at_line(2000)
            if isinstance(end, tuple):          # PyGObject returns (ok, iter) on newer GTK
                end = end[1]
            buf.delete(buf.get_start_iter(), end)
        if self._log_window is not None:
            self._log_window.follow()

    def _log_from_thread(self, line: str):
        """Log callback used by the K585 object; called on the worker thread."""
        stamp = time.strftime("%H:%M:%S.") + f"{int(time.time() * 1000) % 1000:03d}"
        if self.verbose:
            print(f"{stamp}  {line}", file=sys.stderr)
        GLib.idle_add(_call_once, self.log, line, stamp)

    def set_verbose(self, on: bool):
        if on == self.verbose:
            return
        self.verbose = on
        if self.dev is not None:
            self.dev.verbose = on
        self.log("packet logging " + ("ON – packets appear as  > sent  /  < received" if on else "off"))
        if self.device.verbose_sw.get_active() != on:
            self.device.verbose_sw.set_active(on)
        if self._log_window is not None and self._log_window.packets.get_active() != on:
            self._log_window.packets.set_active(on)

    def show_log(self):
        if self._log_window is None:
            self._log_window = LogWindow(self)
        self._log_window.present()
        self._log_window.follow()

    def copy_log(self):
        text = self.log_buffer.get_text(self.log_buffer.get_start_iter(), self.log_buffer.get_end_iter(), False)
        self.get_clipboard().set_content(Gdk.ContentProvider.new_for_value(text))
        self.toast("Log copied")

    def toast(self, msg: str, timeout: int = 3):
        t = Adw.Toast.new(GLib.markup_escape_text(msg))
        t.set_timeout(timeout)
        self.toasts.add_toast(t)

    def run_bg(self, fn, done=None, fail=None, what: str = "working"):
        self._busy += 1
        self._update_buttons()
        self.log(f"▶ {what}")
        started = time.monotonic()

        def ok(res):
            self._busy -= 1
            self._update_buttons()
            self.log(f"✓ {what} – done in {time.monotonic() - started:.1f} s")
            if done:
                done(res)

        def bad(e, tb):
            self._busy -= 1
            self._update_buttons()
            self.log(f"✗ {what} – FAILED: {e}\n{tb}")
            print(tb, file=sys.stderr)
            self.toast(f"Error: {e}", timeout=8)
            if fail:
                fail(e)

        self.worker.submit(fn, ok, bad)

    def _update_buttons(self):
        busy = self._busy > 0
        self.spinner.set_visible(busy)
        if busy:
            self.spinner.start()
        else:
            self.spinner.stop()
        dirty = self.model is not None and self.model.dirty()
        self.apply_btn.set_sensitive(dirty and not busy)
        self.revert_btn.set_visible(dirty)
        self.profile_dd.set_sensitive(self.model is not None)
        if dirty:
            profs = [str(p + 1) for p in range(K.NUM_PROFILES) if self.model.profile_dirty(p)]
            parts = []
            if profs:
                parts.append("profile " + ", ".join(profs))
            if self.model.macros_dirty():
                parts.append("macros")
            self.apply_btn.set_tooltip_text("Write changes to the keyboard (Ctrl+S): " + " and ".join(parts))

    def _show_main(self, on: bool):
        self.switcher.set_visible(on)
        self.profile_dd.set_visible(on)
        self.apply_btn.set_visible(on)
        if not on:
            self.revert_btn.set_visible(False)

    def _profile_names(self):
        names = [f"Profile {i + 1}" + ("  ●" if self.model and i == self.model.active else "")
                 for i in range(K.NUM_PROFILES)]
        sel = self.profile_dd.get_selected()
        self._profile_loading = True
        try:
            self.profile_model.splice(0, self.profile_model.get_n_items(), names)
            self.profile_dd.set_selected(sel)
        finally:
            self._profile_loading = False

    # -- connect / load ---------------------------------------------------------
    def connect_device(self):
        self.outer.set_visible_child_name("loading")
        self._show_main(False)
        opener, log = self.opener, self._log_from_thread

        def work():
            dev = opener(log)
            dev.verbose = self.verbose
            log(f"opened {dev.name} at {dev.path or 'simulated device'}")
            return dev, self._read_everything(dev)

        def done(res):
            self.dev, state = res
            self._install_model(state, select_active=True)
            self.outer.set_visible_child_name("main")
            self._show_main(True)

        def fail(e):
            self.error_page.set_description(str(e))
            self.outer.set_visible_child_name("error")

        self.run_bg(work, done, fail, what="connecting to keyboard")

    def _read_everything(self, dev):
        log = self._log_from_thread
        log("reading device info, key layout, macros and 4 profiles")
        info = dev.read_info(refresh=True)
        log(f"info block: {bytes(info).hex(' ')}")
        try:
            default = dev.read_default_keymap()
        except K.K585Error as e:
            self._log_from_thread(f"could not read default key layout: {e}")
            default = None
        try:
            macros = K.decode_macros(dev.read_macro_area())
        except K.K585Error as e:
            self._log_from_thread(f"could not read macros: {e}")
            macros = None
        else:
            log(f"macros: {len(macros)} stored, {dev.macro_capacity()} bytes of macro memory")
        profiles = []
        for p in range(K.NUM_PROFILES):
            cfg = dev.read_config(p)
            col = dev.read_colors(p)
            km = None
            if default is not None:
                try:
                    km = dev.read_keymap(p)
                except K.K585Error as e:
                    log(f"could not read keys of profile {p + 1}: {e}")
            log(f"profile {p + 1}: effect {cfg[K.CFG_MODE]}, brightness {cfg[K.CFG_BRIGHTNESS]}, "
                f"speed {cfg[K.CFG_SPEED]}, colour #{bytes(cfg[K.CFG_COLOR:K.CFG_COLOR + 3]).hex()}")
            profiles.append((cfg, col, km))
        return info, default, macros, profiles

    def _install_model(self, state, select_active=False):
        info, default, macros, profiles = state
        first = self.model is None
        self.model = Model(info, default, macros, profiles)
        if first:
            self.lighting.build_cards(self.model.modes)
        self._profile_names()
        if select_active:
            self._profile_loading = True
            self.profile_dd.set_selected(self.model.active)
            self._profile_loading = False
        self.refresh()
        self.macros.load()

    def refresh(self):
        if self.model is None:
            return
        self.lighting.load()
        self.perkey.load()
        self.keys.load()
        self.device.load()
        self._update_buttons()

    def _profile_changed(self, *_a):
        if self._profile_loading or self.model is None:
            return
        self.refresh()

    # -- edits ----------------------------------------------------------------
    def changed(self):
        self._update_buttons()

    def edit_cfg(self, off: int, data: bytes):
        self.model.cfg[self.p][off:off + len(data)] = data
        if off == K.CFG_MODE:
            self.perkey.hint.set_visible(data[0] != CUSTOM_MODE)
        self.changed()

    def edit_key(self, p: int, name: str, entry: bytes):
        slot = self.model.slots[name]
        self.model.km[p][slot * 3:slot * 3 + 3] = entry
        self.changed()

    def delete_macro(self, index: int):
        m = self.model
        del m.macros[index]
        for p in range(K.NUM_PROFILES):         # keep key assignments pointing at the right macros
            km = m.km[p]
            if km is None:
                continue
            for i in range(len(km) // 3):
                if km[i * 3] == 0x05 and km[i * 3 + 1] == 0x01:
                    if km[i * 3 + 2] == index:
                        km[i * 3:i * 3 + 3] = m.default[i * 3:i * 3 + 3]
                    elif km[i * 3 + 2] > index:
                        km[i * 3 + 2] -= 1
        self.changed()
        self.keys.load()

    def listen_keys(self, callback):
        self._key_listener = callback

    def _key_pressed(self, _ctl, _keyval, keycode, _state):
        if self._key_listener is None:
            return False
        return bool(self._key_listener(keycode_to_name(keycode), True))

    def _key_released(self, _ctl, _keyval, keycode, _state):
        if self._key_listener is not None:
            self._key_listener(keycode_to_name(keycode), False)

    # -- device operations ------------------------------------------------------
    def apply(self):
        m = self.model
        if m is None or not m.dirty() or self._busy:
            return
        macro_data = None
        if m.macros_dirty():
            macro_data = m.macro_bytes()
            if len(macro_data) > m.capacity:
                self.toast(f"Macros are too large ({len(macro_data)} of {m.capacity} bytes)", timeout=6)
                return
        jobs = []
        for p in range(K.NUM_PROFILES):
            jobs.append((
                p,
                bytes(m.cfg[p]) if m.cfg[p] != m.cfg0[p] else None,
                bytes(m.cfg0[p]),
                bytes(m.col[p]) if m.col[p] != m.col0[p] else None,
                bytes(m.km[p]) if m.km[p] is not None and m.km[p] != m.km0[p] else None,
            ))
        snap = m.snapshot()
        dev = self.dev

        log = self._log_from_thread

        def work():
            if macro_data is not None:
                log(f"writing macros ({len(macro_data)} bytes)")
                dev.write_macro_area(macro_data)
            for p, _cfg, _cfg0, col, km in jobs:
                if col is not None:
                    log(f"writing per-key colours of profile {p + 1}")
                    dev.write_colors(p, col)
                if km is not None:
                    log(f"writing key assignments of profile {p + 1}")
                    dev.write_keymap(p, km)
            for p, cfg, cfg0, _col, _km in jobs:     # last: a report-rate change may reconnect USB
                if cfg is not None:
                    changed = [f"0x{i:02x}" for i in range(len(cfg)) if cfg[i] != cfg0[i]]
                    log(f"writing settings of profile {p + 1} (bytes {', '.join(changed)})")
                    dev.write_config(p, cfg, cfg0)

        def done(_res):
            m.commit(snap)
            self.changed()
            self.toast("Saved to keyboard")

        self.run_bg(work, done, what="applying changes")

    def revert(self):
        if self.model is None:
            return
        self.model.revert()
        self.refresh()
        self.macros.load()
        self.toast("Changes discarded")

    def reload(self):
        if self.dev is None:
            self.connect_device()
            return

        def go():
            dev = self.dev
            self.run_bg(lambda: self._read_everything(dev),
                        lambda state: (self._install_model(state), self.toast("Reloaded from keyboard")),
                        what="reloading from keyboard")

        if self.model is not None and self.model.dirty():
            self.confirm("Discard changes?", "Unsaved changes will be lost when reloading.", "Reload", go)
        else:
            go()

    def set_active_profile(self, p: int):
        dev = self.dev

        def done(_r):
            self.model.active = p
            self._profile_names()
            self.toast(f"Keyboard now uses profile {p + 1}")

        self.run_bg(lambda: dev.set_active_profile(p), done, what=f"switching keyboard to profile {p + 1}")

    def backup(self):
        if self.dev is None:
            return
        chooser = Gtk.FileChooserNative(title="Back up keyboard settings", transient_for=self,
                                        action=Gtk.FileChooserAction.SAVE, accept_label="Save")
        chooser.set_current_name("k585-backup.json")
        dev = self.dev

        def response(dlg, resp):
            self._chooser = None
            if resp != Gtk.ResponseType.ACCEPT:
                return
            path = dlg.get_file().get_path()

            def work():
                data = dev.backup()
                with open(path, "w") as f:
                    json.dump(data, f, indent=1)

            note = " (unapplied changes are not included)" if self.model.dirty() else ""
            self.run_bg(work, lambda _r: self.toast(f"Backup saved{note}"), what=f"backing up to {path}")

        chooser.connect("response", response)
        self._chooser = chooser
        chooser.show()

    def restore(self):
        if self.dev is None:
            return
        chooser = Gtk.FileChooserNative(title="Restore keyboard settings", transient_for=self,
                                        action=Gtk.FileChooserAction.OPEN, accept_label="Restore")
        flt = Gtk.FileFilter()
        flt.set_name("k585 backups")
        flt.add_pattern("*.json")
        chooser.add_filter(flt)
        dev = self.dev

        def response(dlg, resp):
            self._chooser = None
            if resp != Gtk.ResponseType.ACCEPT:
                return
            path = dlg.get_file().get_path()

            def work():
                with open(path) as f:
                    data = json.load(f)
                dev.restore(data)
                return self._read_everything(dev)

            def done(state):
                self._install_model(state, select_active=True)
                self.toast("Settings restored")

            self.confirm("Restore this backup?", "Every setting on the keyboard will be replaced.",
                         "Restore", lambda: self.run_bg(work, done, what=f"restoring from {path}"))

        chooser.connect("response", response)
        self._chooser = chooser
        chooser.show()

    def about(self):
        dlg = Gtk.AboutDialog(transient_for=self, modal=True, program_name="Redragon K585",
                              version=K.__version__, logo_icon_name=APP_ID,
                              comments="Lighting, keys and macros for the Redragon K585 RGB keypad.\n"
                                       "Unofficial Linux port of the Windows driver software.")
        dlg.present()

    def confirm(self, heading, body, ok_label, on_ok, destructive=True):
        if hasattr(Adw, "MessageDialog"):
            d = Adw.MessageDialog(transient_for=self, heading=heading, body=body)
            d.add_response("cancel", "Cancel")
            d.add_response("ok", ok_label)
            d.set_response_appearance("ok", Adw.ResponseAppearance.DESTRUCTIVE if destructive
                                      else Adw.ResponseAppearance.SUGGESTED)
            d.connect("response", lambda _d, r: on_ok() if r == "ok" else None)
            d.present()
        else:
            d = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.QUESTION,
                                  buttons=Gtk.ButtonsType.OK_CANCEL, text=heading, secondary_text=body)

            def resp(dlg, r):
                dlg.destroy()
                if r == Gtk.ResponseType.OK:
                    on_ok()
            d.connect("response", resp)
            d.present()

    def _close_request(self, *_a):
        if self.model is not None and self.model.dirty() and not self._force_close:
            def really():
                self._force_close = True
                self.close()
            self.confirm("Quit without applying?", "Your changes have not been written to the keyboard.",
                         "Quit", really)
            return True
        if self.dev is not None:
            self.dev.close()
        return False


class App(Adw.Application):
    def __init__(self, opener, verbose):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
        self.opener, self.verbose = opener, verbose
        self.win = None

    def do_activate(self):
        if self.win is None:
            provider = Gtk.CssProvider()
            if hasattr(provider, "load_from_string"):
                provider.load_from_string(CSS)
            else:
                provider.load_from_data(CSS.encode())
            Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                                      Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            Gtk.Window.set_default_icon_name(APP_ID)
            self.win = MainWindow(self, self.opener, self.verbose)
        self.win.present()


def run_gui(opener, verbose: bool = False) -> int:
    """opener(log_callback) -> K585"""
    return App(opener, verbose).run([sys.argv[0]])
