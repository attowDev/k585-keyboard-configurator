#!/usr/bin/env python3
"""
k585 - Linux configuration tool for the Redragon K585 RGB (wired) keyboard.

A port of the Windows "Redragon K585RGB Keyboard" driver software
(InstallShield package, "DRIVER VERSION V1.0.2021").  The USB protocol was
recovered by disassembling the Windows application; see PROTOCOL.md.

No third-party Python packages are needed: the tool talks to the keyboard's
vendor HID interface directly through /dev/hidraw*.

    k585 info                         # device + profile summary
    k585 light --mode breathing --color ff0080 --brightness 4 --speed 2
    k585 profile 2                    # switch active on-board profile
    k585 rate 1000                    # USB report rate
    k585 perkey --set w,a,s,d=ff0000 --all 101010 --activate
    k585 remap capslock lctrl         # remap a key (current profile)
    k585 macro add hello "tap:h tap:e tap:l tap:l tap:o"
    k585 gui                          # Tk graphical front-end
"""
from __future__ import annotations

import argparse
import errno
import glob
import os
import select
import struct
import sys
import time
from dataclasses import dataclass, field

__version__ = "1.0.0"

# --------------------------------------------------------------------------
# Device identification (from the Windows app's device scan)
# --------------------------------------------------------------------------
# The app accepts two USB IDs and then picks the HID collection whose
# usage page is 0xFF1C and usage 0x92.  Keymap block size/stride differ.
MODELS = {
    (0x0C45, 0x5004): dict(name="Redragon K585 RGB (SONiX 0c45:5004)", keymap_size=0x17A, keymap_stride=0x17A),
    (0x320F, 0x5000): dict(name="Redragon K585 RGB (320f:5000)", keymap_size=0x180, keymap_stride=0x200),
}
VENDOR_USAGE_PAGE = 0xFF1C
VENDOR_USAGE = 0x92

REPORT_ID = 0x04
PACKET_LEN = 64
CHUNK = 0x38          # max payload bytes per packet (56)

# Commands (byte 3 of every packet)
CMD_BEGIN = 0x01
CMD_END = 0x02
CMD_READ_INFO = 0x03
CMD_WRITE_INFO = 0x04
CMD_READ_CONFIG = 0x05
CMD_WRITE_CONFIG = 0x06
CMD_READ_KEYMAP = 0x07
CMD_WRITE_KEYMAP = 0x08
CMD_READ_MACROS = 0x09
CMD_WRITE_MACROS = 0x0A
CMD_READ_DEFAULT_KEYMAP = 0x0F
CMD_READ_COLORS = 0x10
CMD_WRITE_COLORS = 0x11
# NOTE: the Windows app can also send 0xEE 0xEE (jump to firmware bootloader)
# and opcodes 0x0B-0x0E whose purpose is unknown.  This tool never sends them.

INFO_LEN = 0x2C
INFO_ACTIVE_PROFILE = 10
INFO_MACRO_UNITS = 11      # macro memory size = value * 128 bytes
INFO_MODE_LIST = 12        # 0-terminated list of supported effect codes

NUM_PROFILES = 4
PROFILE_STRIDE = 0x2A      # 42 config bytes per profile

# Per-profile config fields (offset inside the 42-byte block)
CFG_MODE = 0x00
CFG_BRIGHTNESS = 0x01      # 0..4
CFG_SPEED = 0x02           # 0..3
CFG_DIRECTION = 0x03       # 0x00 / 0xFF
CFG_RANDOM = 0x04          # 1 = "Colourful" (random colours)
CFG_COLOR = 0x05           # R, G, B
CFG_REPORT_RATE = 0x0F     # 0..3 -> 125/250/500/1000 Hz

BRIGHTNESS_MAX = 4
SPEED_MAX = 3
REPORT_RATES = {125: 0, 250: 1, 500: 2, 1000: 3}

COLOR_SLOTS = 144          # per-key colour slots written by the app
COLOR_PROFILE_STRIDE = 0x200

# Effect codes -> (slug, English name from Lang0409.ini)
MODES = {
    1: ("stream", "Go with the stream"),
    2: ("clouds", "Clouds fly"),
    3: ("winding", "Winding paths"),
    4: ("trial", "The trial of light"),
    5: ("breathing", "Breathing"),
    6: ("static", "Normally on"),
    7: ("trace", "Pass without trace"),
    8: ("ripple", "Ripple graff"),
    9: ("fast-trace", "Fast run without trace"),
    10: ("snow", "Snow winter jasmine"),
    11: ("flowers", "Flowers blooming"),
    12: ("swift", "Swift action"),
    13: ("hurricane", "Hurricane"),
    14: ("accumulate", "Accumulate"),
    15: ("digital", "Digital Times"),
    16: ("both-ways", "Both ways"),
    17: ("surmount", "Surmount"),
    18: ("furious", "Fast and the Furious"),
    20: ("custom", "Custom per-key (\"Coastal\" in the Windows language file)"),
    21: ("mode21", "Effect 21 (unnamed in the Windows app)"),
}
MODE_ALIASES = {"coastal": 20, "per-key": 20, "perkey": 20, "on": 6, "solid": 6}
# Effects for which the Windows app offers the "Colourful" (random colour) toggle
RANDOM_CAPABLE = {1, 2, 3, 5, 7, 8, 9, 13, 14, 15}

# --------------------------------------------------------------------------
# Key tables
# --------------------------------------------------------------------------
HID_KEYS: dict[str, int] = {}
for _i, _c in enumerate("abcdefghijklmnopqrstuvwxyz"):
    HID_KEYS[_c] = 0x04 + _i
for _i, _c in enumerate("1234567890"):
    HID_KEYS[_c] = 0x1E + _i
for _i in range(12):
    HID_KEYS[f"f{_i + 1}"] = 0x3A + _i
for _i in range(12):
    HID_KEYS[f"f{_i + 13}"] = 0x68 + _i
HID_KEYS.update({
    "enter": 0x28, "esc": 0x29, "backspace": 0x2A, "tab": 0x2B, "space": 0x2C,
    "minus": 0x2D, "equal": 0x2E, "lbracket": 0x2F, "rbracket": 0x30,
    "backslash": 0x31, "semicolon": 0x33, "apostrophe": 0x34, "grave": 0x35,
    "comma": 0x36, "dot": 0x37, "slash": 0x38, "capslock": 0x39,
    "printscreen": 0x46, "scrolllock": 0x47, "pause": 0x48, "insert": 0x49,
    "home": 0x4A, "pageup": 0x4B, "delete": 0x4C, "end": 0x4D, "pagedown": 0x4E,
    "right": 0x4F, "left": 0x50, "down": 0x51, "up": 0x52, "numlock": 0x53,
    "kp_slash": 0x54, "kp_asterisk": 0x55, "kp_minus": 0x56, "kp_plus": 0x57,
    "kp_enter": 0x58, "kp_dot": 0x63, "nonus_backslash": 0x64, "menu": 0x65,
    "lctrl": 0xE0, "lshift": 0xE1, "lalt": 0xE2, "lmeta": 0xE3,
    "rctrl": 0xE4, "rshift": 0xE5, "ralt": 0xE6, "rmeta": 0xE7,
})
for _i in range(1, 10):
    HID_KEYS[f"kp{_i}"] = 0x58 + _i
HID_KEYS["kp0"] = 0x62
KEY_ALIASES = {
    "escape": "esc", "caps": "capslock", "return": "enter", "ctrl": "lctrl",
    "shift": "lshift", "alt": "lalt", "win": "lmeta", "super": "lmeta",
    "meta": "lmeta", "lwin": "lmeta", "rwin": "rmeta", "del": "delete",
    "ins": "insert", "pgup": "pageup", "pgdn": "pagedown", "`": "grave",
    "-": "minus", "=": "equal", "[": "lbracket", "]": "rbracket",
    "\\": "backslash", ";": "semicolon", "'": "apostrophe", ",": "comma",
    ".": "dot", "/": "slash", "prtsc": "printscreen", "bksp": "backspace",
}
HID_NAMES = {v: k for k, v in HID_KEYS.items()}

MODIFIER_BITS = {"lctrl": 0x01, "lshift": 0x02, "lalt": 0x04, "lmeta": 0x08,
                 "rctrl": 0x10, "rshift": 0x20, "ralt": 0x40, "rmeta": 0x80}
MODIFIER_NAMES = {v: k for k, v in MODIFIER_BITS.items()}

# Consumer-page usages in the order of the Windows app's "Multimedia" list
MEDIA_KEYS = {
    "mediaplayer": 0x183, "playpause": 0x0CD, "stop": 0x0B7, "prev": 0x0B6,
    "next": 0x0B5, "voldown": 0x0EA, "volup": 0x0E9, "mute": 0x0E2,
    "www-home": 0x223, "www-refresh": 0x227, "www-stop": 0x226,
    "www-back": 0x224, "www-forward": 0x225, "www-favorites": 0x22A,
    "www-search": 0x221, "mycomputer": 0x194, "calc": 0x192, "mail": 0x18A,
}
MEDIA_NAMES = {v: k for k, v in MEDIA_KEYS.items()}
MOUSE_BUTTONS = {"left": 0x01, "right": 0x02, "middle": 0x04}

# LED slot of each physical K585 key.  Derived from the app's
# control->LED table (LED index = matrix column * 8 + row).
# g6/g7 sit in the matrix positions of T and ` (the app shows them there);
# their LED slots are inferred from that position.
K585_LEDS = {
    "esc": 0, "g7": 1, "tab": 2, "capslock": 3, "lshift": 4, "lctrl": 5, "g2": 7,
    "f1": 8, "1": 9, "q": 10, "a": 11, "g3": 15,
    "f2": 16, "2": 17, "w": 18, "s": 19, "z": 20, "lalt": 21, "g4": 23,
    "f3": 24, "3": 25, "e": 26, "d": 27, "x": 28, "g5": 31,
    "f4": 32, "4": 33, "r": 34, "f": 35, "c": 36, "g1": 39,
    "m": 40, "5": 41, "g6": 42, "g": 43, "v": 44, "space": 45,
    "6": 49, "b": 52, "n": 60, "p": 82, "fn": 85,
}

# Key positions (x, y, w, h) from the Windows skin file Main.ini - used by the GUI
K585_GEOMETRY = {
    "esc": (408, 164, 24, 26), "f1": (484, 164, 24, 26), "f2": (518, 164, 24, 26),
    "f3": (552, 164, 24, 26), "f4": (586, 164, 24, 26), "m": (620, 164, 24, 26),
    "g7": (408, 203, 31, 26), "1": (450, 203, 24, 26), "2": (484, 203, 24, 26),
    "3": (517, 203, 24, 26), "4": (551, 203, 24, 26), "5": (585, 203, 24, 26),
    "6": (619, 203, 26, 26),
    "tab": (408, 236, 42, 26), "q": (458, 236, 24, 26), "w": (492, 236, 24, 26),
    "e": (526, 236, 24, 26), "r": (560, 236, 24, 26), "g6": (594, 236, 49, 26),
    "capslock": (407, 270, 49, 26), "a": (467, 270, 24, 26), "s": (501, 270, 24, 26),
    "d": (535, 270, 24, 26), "f": (569, 270, 24, 26), "g": (603, 270, 40, 26),
    "lshift": (408, 304, 65, 26), "z": (484, 304, 24, 26), "x": (518, 304, 24, 26),
    "c": (552, 304, 24, 26), "v": (585, 304, 24, 26), "b": (619, 304, 24, 26),
    "lctrl": (408, 337, 31, 25), "fn": (450, 337, 31, 26), "lalt": (492, 337, 31, 26),
    "n": (534, 337, 24, 26), "p": (569, 338, 24, 26), "space": (601, 342, 84, 87),
    "g1": (659, 258, 48, 81), "g2": (348, 170, 40, 46), "g3": (349, 220, 40, 42),
    "g4": (353, 264, 35, 42), "g5": (358, 309, 30, 47),
}


class K585Error(Exception):
    pass


def norm_key(name: str) -> str:
    n = name.strip().lower()
    return KEY_ALIASES.get(n, n)


def parse_color(text: str) -> tuple[int, int, int]:
    t = text.strip().lower().lstrip("#")
    named = {"red": "ff0000", "green": "00ff00", "blue": "0000ff", "white": "ffffff",
             "black": "000000", "off": "000000", "yellow": "ffff00", "cyan": "00ffff",
             "magenta": "ff00ff", "purple": "8000ff", "orange": "ff8000", "pink": "ff0080"}
    t = named.get(t, t)
    if "," in t:
        parts = [int(p) for p in t.split(",")]
        if len(parts) != 3 or not all(0 <= p <= 255 for p in parts):
            raise ValueError(f"bad colour {text!r}")
        return tuple(parts)  # type: ignore[return-value]
    if len(t) != 6:
        raise ValueError(f"bad colour {text!r} (use rrggbb, r,g,b or a name)")
    v = int(t, 16)
    return (v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF


def parse_mode(text: str) -> int:
    t = text.strip().lower()
    if t.isdigit():
        return int(t)
    if t in MODE_ALIASES:
        return MODE_ALIASES[t]
    for code, (slug, _) in MODES.items():
        if slug == t:
            return code
    raise ValueError(f"unknown mode {text!r}; see 'k585 modes'")


# --------------------------------------------------------------------------
# Transport
# --------------------------------------------------------------------------
@dataclass
class DeviceInfo:
    path: str
    vid: int
    pid: int
    name: str


def _descriptor_has_vendor_page(desc: bytes) -> bool:
    """Walk a HID report descriptor and look for Usage Page 0xFF1C."""
    i = 0
    while i < len(desc):
        b = desc[i]
        if b == 0xFE:  # long item
            if i + 2 >= len(desc):
                break
            i += 3 + desc[i + 1]
            continue
        size = (0, 1, 2, 4)[b & 3]
        tag = b & 0xFC
        data = desc[i + 1:i + 1 + size]
        if tag == 0x04 and size:  # Usage Page (global)
            if int.from_bytes(data, "little") == VENDOR_USAGE_PAGE:
                return True
        i += 1 + size
    return False


def find_devices(sysfs_root: str = "/sys/class/hidraw") -> list[DeviceInfo]:
    found = []
    for node in sorted(glob.glob(os.path.join(sysfs_root, "hidraw*"))):
        try:
            with open(os.path.join(node, "device", "uevent")) as f:
                uevent = f.read()
        except OSError:
            continue
        hid_id = next((l.split("=", 1)[1] for l in uevent.splitlines() if l.startswith("HID_ID=")), "")
        try:
            _bus, vid, pid = (int(x, 16) for x in hid_id.split(":"))
        except ValueError:
            continue
        if (vid, pid) not in MODELS:
            continue
        try:
            with open(os.path.join(node, "device", "report_descriptor"), "rb") as f:
                desc = f.read()
        except OSError:
            desc = b""
        if desc and not _descriptor_has_vendor_page(desc):
            continue  # the ordinary keyboard/consumer interfaces
        found.append(DeviceInfo("/dev/" + os.path.basename(node), vid, pid, MODELS[(vid, pid)]["name"]))
    return found


class HidrawTransport:
    def __init__(self, path: str):
        self.path = path
        try:
            self.fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
        except PermissionError as e:
            raise K585Error(
                f"permission denied opening {path}. Install the udev rule "
                f"(70-redragon-k585.rules, see install.sh) or run with sudo.") from e

    def write(self, data: bytes) -> None:
        n = os.write(self.fd, data)
        if n != len(data):
            raise K585Error(f"short write ({n}/{len(data)} bytes)")

    def read(self, timeout: float) -> bytes | None:
        r, _, _ = select.select([self.fd], [], [], timeout)
        if not r:
            return None
        try:
            return os.read(self.fd, 256)
        except BlockingIOError:
            return None

    def drain(self) -> None:
        while True:
            try:
                if not os.read(self.fd, 256):
                    return
            except (BlockingIOError, OSError):
                return

    def close(self) -> None:
        os.close(self.fd)


# --------------------------------------------------------------------------
# Protocol
# --------------------------------------------------------------------------
def build_packet(cmd: int, length: int = 0, offset: int = 0, payload: bytes = b"") -> bytes:
    if len(payload) > CHUNK:
        raise ValueError("payload too large")
    pkt = bytearray(PACKET_LEN)
    pkt[0] = REPORT_ID
    pkt[3] = cmd
    pkt[4] = length & 0xFF
    pkt[5] = offset & 0xFF
    pkt[6] = (offset >> 8) & 0xFF
    pkt[8:8 + len(payload)] = payload
    csum = sum(pkt[3:]) & 0xFFFF
    pkt[1] = csum & 0xFF
    pkt[2] = csum >> 8
    return bytes(pkt)


class NoReply(K585Error):
    """The keyboard did not answer (it may be re-enumerating on USB)."""


def _ranges(indices: list[int]) -> list[tuple[int, int]]:
    """[1,2,3,7] -> [(1,4), (7,8)]"""
    out: list[tuple[int, int]] = []
    for i in sorted(indices):
        if out and out[-1][1] == i:
            out[-1] = (out[-1][0], i + 1)
        else:
            out.append((i, i + 1))
    return out


class K585:
    """High level access to one keyboard.

    Every public method is self-contained: it wraps its packets in a
    BEGIN/END transaction where the Windows app does, and if the USB link
    breaks (the keyboard re-enumerates, e.g. after a report-rate change) it
    reopens the device and repeats the whole transaction.
    """

    def __init__(self, transport, vid: int = 0x0C45, pid: int = 0x5004, verbose: bool = False,
                 reopen=None, log=None):
        self.t = transport
        self.vid, self.pid = vid, pid
        model = MODELS.get((vid, pid), MODELS[(0x0C45, 0x5004)])
        self.keymap_size = model["keymap_size"]
        self.keymap_stride = model["keymap_stride"]
        self.name = model["name"]
        self.verbose = verbose
        self.path = getattr(transport, "path", "")
        self._reopen = reopen
        self.log = log or (lambda line: print(line, file=sys.stderr))
        self._info: bytes | None = None

    @classmethod
    def open(cls, path: str | None = None, verbose: bool = False, log=None) -> "K585":
        devs = find_devices()
        if path:
            match = [d for d in devs if d.path == path]
            dev = match[0] if match else DeviceInfo(path, 0x0C45, 0x5004, "user-specified")
        else:
            if not devs:
                raise K585Error(
                    "no Redragon K585 found (looked for USB 0c45:5004 / 320f:5000 with the "
                    "vendor HID interface). Is it plugged in? Try 'k585 list'.")
            dev = devs[0]

        def reopen():
            for d in find_devices():
                if (d.vid, d.pid) == (dev.vid, dev.pid):
                    return HidrawTransport(d.path)
            return None

        return cls(HidrawTransport(dev.path), dev.vid, dev.pid, verbose, reopen=reopen, log=log)

    def close(self) -> None:
        try:
            self.t.close()
        except OSError:
            pass

    # -- link handling -----------------------------------------------------
    def reconnect(self, timeout: float = 5.0) -> bool:
        if self._reopen is None:
            return False
        self.close()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(0.4)
            try:
                t = self._reopen()
            except (OSError, K585Error):
                t = None
            if t is not None:
                self.t = t
                self.path = getattr(t, "path", self.path)
                self._info = None
                self.log(f"reconnected to keyboard at {self.path}")
                return True
        return False

    def _run(self, body, txn: bool = True):
        """Run body() (raw xfer calls), optionally inside BEGIN/END, with reconnect+retry."""
        attempts = 3 if self._reopen else 1
        for attempt in range(attempts):
            try:
                if not txn:
                    return body()
                self.xfer(CMD_BEGIN)
                result = body()
                time.sleep(0.01)
                self.xfer(CMD_END)
                return result
            except (OSError, NoReply) as e:
                self.log(f"USB link problem: {e}")
                if attempt + 1 < attempts and self.reconnect():
                    continue
                raise K585Error(f"lost connection to the keyboard ({e}). "
                                f"Re-plug it and try again.") from e
            except K585Error:
                if txn:
                    try:
                        time.sleep(0.01)
                        self.xfer(CMD_END)
                    except (OSError, K585Error):
                        pass
                raise

    # -- low level ---------------------------------------------------------
    def xfer(self, cmd: int, length: int = 0, offset: int = 0, payload: bytes = b"") -> bytes:
        pkt = build_packet(cmd, length, offset, payload)
        if hasattr(self.t, "drain"):
            self.t.drain()
        for _attempt in range(4):
            if self.verbose:
                self.log(f"  > {pkt.hex(' ')}")
            self.t.write(pkt)
            reply = self._read_reply(cmd)
            if reply is None:
                continue
            if self.verbose:
                self.log(f"  < {reply.hex(' ')}")
            status = reply[7]
            if status == 0xFF:
                raise K585Error(f"keyboard rejected command 0x{cmd:02x} (status 0xFF)")
            if status == 0xFE:
                raise K585Error(f"keyboard reported an error for command 0x{cmd:02x} (status 0xFE)")
            return reply
        raise NoReply(f"no reply to command 0x{cmd:02x}")

    def _read_reply(self, cmd: int) -> bytes | None:
        deadline = time.monotonic() + 0.3
        fallback = None
        while (remaining := deadline - time.monotonic()) > 0:
            data = self.t.read(remaining)
            if not data:
                break
            if len(data) < 8 or data[0] != REPORT_ID:
                continue  # some other report on this interface
            if data[3] == cmd:
                return bytes(data[:PACKET_LEN])
            fallback = bytes(data[:PACKET_LEN])
        return fallback

    def _read_block(self, cmd: int, total: int, base: int = 0) -> bytearray:
        out = bytearray()
        pos = 0
        while pos < total:
            n = min(CHUNK, total - pos)
            r = self.xfer(cmd, n, base + pos)
            out += r[8:8 + n]
            pos += n
        return out

    def _write_block(self, cmd: int, data: bytes, base: int = 0) -> None:
        pos = 0
        while pos < len(data):
            part = data[pos:pos + CHUNK]
            self.xfer(cmd, len(part), base + pos, part)
            pos += len(part)

    # -- info / profiles ---------------------------------------------------
    def read_info(self, refresh: bool = False) -> bytes:
        if self._info is None or refresh:
            r = self._run(lambda: self.xfer(CMD_READ_INFO, INFO_LEN, 0), txn=False)
            self._info = bytes(r[8:8 + INFO_LEN])
        return self._info

    def write_info(self, info: bytes) -> None:
        if len(info) != INFO_LEN:
            raise ValueError("info block must be 44 bytes")
        self._run(lambda: self.xfer(CMD_WRITE_INFO, INFO_LEN, 0, info), txn=False)
        self._info = bytes(info)

    def active_profile(self) -> int:
        """0-based index of the profile the keyboard is using."""
        return self.read_info(refresh=True)[INFO_ACTIVE_PROFILE]

    def set_active_profile(self, profile: int) -> None:
        _check_profile(profile)

        def body():
            r = self.xfer(CMD_READ_INFO, INFO_LEN, 0)
            info = bytearray(r[8:8 + INFO_LEN])
            info[INFO_ACTIVE_PROFILE] = profile
            self.xfer(CMD_WRITE_INFO, INFO_LEN, 0, bytes(info))
            return bytes(info)
        self._info = self._run(body, txn=False)

    def supported_modes(self) -> list[int]:
        out = []
        for b in self.read_info()[INFO_MODE_LIST:]:
            if b == 0:
                break
            out.append(b)
        return out

    def macro_capacity(self) -> int:
        return self.read_info()[INFO_MACRO_UNITS] * 128

    # -- lighting config ---------------------------------------------------
    def read_config(self, profile: int) -> bytearray:
        _check_profile(profile)
        r = self._run(lambda: self.xfer(CMD_READ_CONFIG, CHUNK, profile * PROFILE_STRIDE))
        return bytearray(r[8:8 + PROFILE_STRIDE])

    def write_config(self, profile: int, new: bytes, old: bytes | None = None) -> None:
        """Write the bytes of a 42-byte config block that differ from `old`
        (everything when old is None). The report-rate byte goes last, in its
        own transaction, because changing it can make the keyboard reconnect."""
        _check_profile(profile)
        new = bytes(new[:PROFILE_STRIDE])
        changed = [i for i in range(len(new)) if old is None or new[i] != old[i]]
        base = profile * PROFILE_STRIDE
        ranges = _ranges([i for i in changed if i != CFG_REPORT_RATE])
        if ranges:
            def body():
                for a, b in ranges:
                    self.xfer(CMD_WRITE_CONFIG, b - a, base + a, new[a:b])
            self._run(body)
        if CFG_REPORT_RATE in changed:
            rate = new[CFG_REPORT_RATE:CFG_REPORT_RATE + 1]
            self._run(lambda: self.xfer(CMD_WRITE_CONFIG, 1, base + CFG_REPORT_RATE, rate))

    def write_config_bytes(self, profile: int, field_offset: int, data: bytes) -> None:
        _check_profile(profile)
        self._run(lambda: self.xfer(CMD_WRITE_CONFIG, len(data), profile * PROFILE_STRIDE + field_offset, data))

    def set_lighting(self, profile: int, *, mode: int | None = None, brightness: int | None = None,
                     speed: int | None = None, direction: int | None = None,
                     color: tuple[int, int, int] | None = None, random: bool | None = None,
                     report_rate: int | None = None) -> None:
        """Change any subset of a profile's settings."""
        _check_profile(profile)
        writes: list[tuple[int, bytes]] = []
        if mode is not None:
            if not 1 <= mode <= 255:
                raise ValueError("mode out of range")
            writes.append((CFG_MODE, bytes([mode])))
        if brightness is not None:
            if not 0 <= brightness <= BRIGHTNESS_MAX:
                raise ValueError(f"brightness must be 0..{BRIGHTNESS_MAX}")
            writes.append((CFG_BRIGHTNESS, bytes([brightness])))
        if speed is not None:
            if not 0 <= speed <= SPEED_MAX:
                raise ValueError(f"speed must be 0..{SPEED_MAX}")
            writes.append((CFG_SPEED, bytes([speed])))
        if direction is not None:
            writes.append((CFG_DIRECTION, bytes([0xFF if direction else 0x00])))
        if random is not None:
            writes.append((CFG_RANDOM, bytes([1 if random else 0])))
        if color is not None:
            writes.append((CFG_COLOR, bytes(color)))
        if report_rate is not None and report_rate not in REPORT_RATES:
            raise ValueError("report rate must be 125, 250, 500 or 1000")
        base = profile * PROFILE_STRIDE
        if writes:
            def body():
                for off, data in writes:
                    self.xfer(CMD_WRITE_CONFIG, len(data), base + off, data)
            self._run(body)
        if report_rate is not None:
            self._run(lambda: self.xfer(CMD_WRITE_CONFIG, 1, base + CFG_REPORT_RATE,
                                        bytes([REPORT_RATES[report_rate]])))

    # -- per-key colours ---------------------------------------------------
    def read_colors(self, profile: int) -> bytearray:
        _check_profile(profile)

        def body():
            out = bytearray()
            for first in range(0, COLOR_SLOTS, 18):
                n = min(18, COLOR_SLOTS - first) * 3
                r = self.xfer(CMD_READ_COLORS, n, profile * COLOR_PROFILE_STRIDE + first * 3)
                out += r[8:8 + n]
            return out
        return self._run(body)

    def write_colors(self, profile: int, colors: bytes) -> None:
        _check_profile(profile)
        if len(colors) != COLOR_SLOTS * 3:
            raise ValueError("colour table must have 144 RGB entries")

        def body():
            for first in range(0, COLOR_SLOTS, 18):
                part = bytes(colors[first * 3:(first + 18) * 3])
                self.xfer(CMD_WRITE_COLORS, len(part), profile * COLOR_PROFILE_STRIDE + first * 3, part)
        self._run(body)

    # -- key mapping -------------------------------------------------------
    def read_default_keymap(self) -> bytearray:
        return self._run(lambda: self._read_block(CMD_READ_DEFAULT_KEYMAP, self.keymap_size))

    def read_keymap(self, profile: int) -> bytearray:
        _check_profile(profile)
        return self._run(lambda: self._read_block(CMD_READ_KEYMAP, self.keymap_size,
                                                  profile * self.keymap_stride))

    def write_keymap(self, profile: int, keymap: bytes) -> None:
        _check_profile(profile)
        if len(keymap) != self.keymap_size:
            raise ValueError(f"keymap must be {self.keymap_size} bytes")
        self._run(lambda: self._write_block(CMD_WRITE_KEYMAP, bytes(keymap), profile * self.keymap_stride))

    # -- macros ------------------------------------------------------------
    def read_macro_area(self) -> bytearray:
        cap = self.macro_capacity()
        if not cap:
            return bytearray()
        return self._run(lambda: self._read_block(CMD_READ_MACROS, cap))

    def write_macro_area(self, data: bytes) -> None:
        cap = self.macro_capacity()
        if len(data) > cap:
            raise K585Error(f"macros need {len(data)} bytes but the keyboard has {cap}")
        self._run(lambda: self._write_block(CMD_WRITE_MACROS, bytes(data)))

    # -- whole-keyboard helpers ---------------------------------------------
    def copy_profile(self, src: int, dst: int) -> None:
        _check_profile(src)
        _check_profile(dst)
        self.write_config(dst, self.read_config(src), self.read_config(dst))
        self.write_colors(dst, bytes(self.read_colors(src)))
        self.write_keymap(dst, bytes(self.read_keymap(src)))

    def backup(self) -> dict:
        info = self.read_info(refresh=True)
        data = {"format": "k585-backup", "version": 1, "usb_id": f"{self.vid:04x}:{self.pid:04x}",
                "info": info.hex(), "profiles": []}
        for p in range(NUM_PROFILES):
            data["profiles"].append({
                "config": bytes(self.read_config(p)).hex(),
                "colors": bytes(self.read_colors(p)).hex(),
                "keymap": bytes(self.read_keymap(p)).hex(),
            })
        data["macros"] = bytes(self.read_macro_area()).hex()
        return data

    def restore(self, data: dict) -> None:
        if data.get("format") != "k585-backup":
            raise K585Error("this is not a k585 backup file")
        if data.get("usb_id") != f"{self.vid:04x}:{self.pid:04x}":
            raise K585Error(f"backup is from a different keyboard model ({data.get('usb_id')})")
        macros = bytes.fromhex(data.get("macros", ""))
        if macros:
            self.write_macro_area(macros[:self.macro_capacity()])
        for p, prof in enumerate(data["profiles"][:NUM_PROFILES]):
            self.write_config(p, bytes.fromhex(prof["config"]), self.read_config(p))
            self.write_colors(p, bytes.fromhex(prof["colors"]))
            self.write_keymap(p, bytes.fromhex(prof["keymap"]))
        self.set_active_profile(bytes.fromhex(data["info"])[INFO_ACTIVE_PROFILE])


def _check_profile(p: int) -> None:
    if not 0 <= p < NUM_PROFILES:
        raise ValueError("profile must be 1..4")


# --------------------------------------------------------------------------
# Keymap entries (3 bytes per slot, 126 slots)
# --------------------------------------------------------------------------
def describe_entry(e: bytes) -> str:
    t, a, b = e[0], e[1], e[2]
    if t == 0 and a == 0 and b == 0:
        return "disabled"
    if t == 0x02 and a == 0x02:
        return HID_NAMES.get(b, f"key:0x{b:02x}")
    if t == 0x02 and a == 0x01:
        names = [MODIFIER_NAMES[bit] for bit in MODIFIER_NAMES if b & bit]
        return "+".join(names) if names else "mod:0"
    if t == 0x01 and a == 0x01:
        return {1: "mouse:left", 2: "mouse:right", 4: "mouse:middle"}.get(b, f"mouse:0x{b:02x}")
    if t == 0x01 and a == 0x05:
        return {1: "wheel:up", 0xFF: "wheel:down"}.get(b, f"wheel:0x{b:02x}")
    if t == 0x03:
        u = a | (b << 8)
        return "media:" + MEDIA_NAMES.get(u, f"0x{u:03x}")
    if t == 0x04:
        return f"system:0x{a | (b << 8):04x}"
    if t == 0x05 and a == 0x01:
        return f"macro:{b}"
    if t == 0x06 and a == 0xA2:
        return f"g{b}"
    return f"raw:{t:02x}{a:02x}{b:02x}"


def encode_target(spec: str) -> bytes:
    """Turn 'b', 'lctrl', 'mouse:left', 'media:volup', 'macro:0', 'disable', 'raw:020204'."""
    s = spec.strip().lower()
    if s in ("disable", "disabled", "none", "off"):
        return b"\x00\x00\x00"
    if ":" in s:
        kind, val = s.split(":", 1)
        if kind == "mouse":
            if val not in MOUSE_BUTTONS:
                raise ValueError("mouse button must be left, right or middle")
            return bytes([0x01, 0x01, MOUSE_BUTTONS[val]])
        if kind == "wheel":
            if val not in ("up", "down"):
                raise ValueError("wheel must be up or down")
            return bytes([0x01, 0x05, 0x01 if val == "up" else 0xFF])
        if kind == "media":
            u = MEDIA_KEYS.get(val)
            if u is None:
                u = int(val, 16) if val.startswith("0x") else None
            if u is None:
                raise ValueError(f"unknown media key {val!r}; one of: {', '.join(MEDIA_KEYS)}")
            return bytes([0x03, u & 0xFF, u >> 8])
        if kind == "macro":
            return bytes([0x05, 0x01, int(val)])
        if kind == "raw":
            b = bytes.fromhex(val)
            if len(b) != 3:
                raise ValueError("raw entry must be 3 bytes (6 hex digits)")
            return b
        if kind == "key":
            return bytes([0x02, 0x02, int(val, 16)])
        raise ValueError(f"unknown target type {kind!r}")
    if "+" in s:  # modifier combination, e.g. lctrl+lshift
        mask = 0
        for part in s.split("+"):
            part = norm_key(part)
            if part not in MODIFIER_BITS:
                raise ValueError("only modifiers can be combined with '+'")
            mask |= MODIFIER_BITS[part]
        return bytes([0x02, 0x01, mask])
    k = norm_key(s)
    if k in MODIFIER_BITS:
        return bytes([0x02, 0x01, MODIFIER_BITS[k]])
    if k in HID_KEYS:
        return bytes([0x02, 0x02, HID_KEYS[k]])
    raise ValueError(f"unknown key {spec!r}")


def keymap_slots(default_map: bytes) -> dict[str, int]:
    """Map physical key name -> keymap slot, using the keyboard's own default layout."""
    slots: dict[str, int] = {}
    for i in range(len(default_map) // 3):
        name = describe_entry(default_map[i * 3:i * 3 + 3])
        if name == "disabled" or name.startswith("raw:"):
            continue
        slots.setdefault(name, i)
    return slots


# --------------------------------------------------------------------------
# Macro memory
# --------------------------------------------------------------------------
ACT_MOUSE, ACT_KEY, ACT_CONSUMER, ACT_SYSTEM = 0x1000, 0x2000, 0x3000, 0x4000
# Bit 15 set = key PRESS, clear = key release (Windows recorder at 0x43bb7c stores
# key-up as state 1 and the serializer at 0x43ae15 sets 0x8000 for state != 1).
ACT_PRESS = 0x8000
MACRO_MAGIC = 0x55AA


@dataclass
class MacroAction:
    kind: int            # ACT_*
    data: bytes          # 2 bytes
    release: bool
    delay_ms: int = 10

    def encode(self) -> bytes:
        d = min(max(self.delay_ms // 10, 0), 0xFFF)
        word = d | self.kind | (0 if self.release else ACT_PRESS)
        return struct.pack("<H", word) + self.data

    def describe(self) -> str:
        verb = "up" if self.release else "down"
        a, b = self.data[0], self.data[1]
        if self.kind == ACT_KEY:
            if a == 0x01:
                what = MODIFIER_NAMES.get(b, f"mod:0x{b:02x}")
            else:
                what = HID_NAMES.get(b, f"key:0x{b:02x}")
        elif self.kind == ACT_MOUSE:
            if a == 0x05:
                what = "wheel:" + ("up" if b == 1 else "down")
            else:
                what = "mouse:" + {1: "left", 2: "right", 4: "middle"}.get(b, hex(b))
        elif self.kind == ACT_CONSUMER:
            u = a | (b << 8)
            what = "media:" + MEDIA_NAMES.get(u, f"0x{u:03x}")
        else:
            what = f"system:0x{a | (b << 8):04x}"
        return f"{verb}:{what}" + (f"/{self.delay_ms}" if self.delay_ms != 10 else "")


@dataclass
class Macro:
    name: str = ""
    cycles: int = 1
    actions: list[MacroAction] = field(default_factory=list)


def decode_macros(area: bytes) -> list[Macro]:
    if len(area) < 16 or struct.unpack_from("<H", area, 0)[0] != MACRO_MAGIC:
        return []
    count = struct.unpack_from("<H", area, 4)[0]
    with_names = struct.unpack_from("<H", area, 6)[0] == 1
    macros = []
    for i in range(count):
        off = struct.unpack_from("<H", area, 16 + 2 * i)[0]
        if off + 4 > len(area):
            break
        n_act = struct.unpack_from("<H", area, off)[0]
        cycles, name_len = area[off + 2], area[off + 3]
        p = off + 4
        acts = []
        for _ in range(n_act):
            if p + 4 > len(area):
                break
            word = struct.unpack_from("<H", area, p)[0]
            acts.append(MacroAction(word & 0x7000, bytes(area[p + 2:p + 4]),
                                    not (word & ACT_PRESS), (word & 0xFFF) * 10))
            p += 4
        name = ""
        if with_names and name_len:
            name = bytes(area[p:p + 2 * name_len]).decode("utf-16le", "replace")
        macros.append(Macro(name, cycles, acts))
    return macros


def encode_macros(macros: list[Macro], with_names: bool = True) -> bytes:
    count = len(macros)
    bodies = []
    for m in macros:
        name = m.name.encode("utf-16le")[:2 * 255] if with_names else b""
        body = struct.pack("<HBB", len(m.actions), max(1, min(m.cycles, 255)), len(name) // 2)
        body += b"".join(a.encode() for a in m.actions) + name
        bodies.append(body)
    header_len = 16 + 2 * count
    offsets, pos = [], header_len
    for b in bodies:
        offsets.append(pos)
        pos += len(b)
    total = pos
    out = bytearray(struct.pack("<HHHH", MACRO_MAGIC, total, count, 1 if with_names else 0))
    out += bytes(8)
    for o in offsets:
        out += struct.pack("<H", o)
    for b in bodies:
        out += b
    return bytes(out)


def parse_macro_script(script: str) -> list[MacroAction]:
    """
    Tokens separated by spaces:
      down:KEY  up:KEY  tap:KEY      keyboard keys / modifiers
      down:mouse:left  up:mouse:left  tap:mouse:right
      tap:wheel:up / tap:wheel:down
      tap:media:volup
      text:hello                    types lowercase letters/digits/space
      delay:MS                       pause before the next step
    Optional suffix: tap:a/50 waits 50 ms before the press (and between press and release).
    Each step's delay is the pause *before* it, as in the Windows recorder.
    """
    acts: list[MacroAction] = []

    def make(spec: str, release: bool, delay: int) -> MacroAction:
        s = spec.lower()
        if s.startswith("mouse:"):
            b = MOUSE_BUTTONS[s.split(":", 1)[1]]
            return MacroAction(ACT_MOUSE, bytes([0x01, b]), release, delay)
        if s.startswith("wheel:"):
            b = 0x01 if s.endswith("up") else 0xFF
            return MacroAction(ACT_MOUSE, bytes([0x05, b]), release, delay)
        if s.startswith("media:"):
            u = MEDIA_KEYS[s.split(":", 1)[1]]
            return MacroAction(ACT_CONSUMER, struct.pack("<H", u), release, delay)
        k = norm_key(s)
        if k in MODIFIER_BITS:
            return MacroAction(ACT_KEY, bytes([0x01, MODIFIER_BITS[k]]), release, delay)
        if k in HID_KEYS:
            return MacroAction(ACT_KEY, bytes([0x02, HID_KEYS[k]]), release, delay)
        raise ValueError(f"unknown key in macro: {spec!r}")

    pending: int | None = None          # from delay:MS, applies to the next step

    def first(delay: int) -> int:
        nonlocal pending
        if pending is not None:
            delay, pending = pending, None
        return delay

    for tok in script.split():
        delay = 10
        if "/" in tok and not tok.startswith("text:"):
            tok, d = tok.rsplit("/", 1)
            delay = int(d)
        verb, _, rest = tok.partition(":")
        verb = verb.lower()
        if verb == "delay":
            pending = int(rest)
        elif verb == "down":
            acts.append(make(rest, False, first(delay)))
        elif verb == "up":
            acts.append(make(rest, True, first(delay)))
        elif verb == "tap":
            acts.append(make(rest, False, first(delay)))
            acts.append(make(rest, True, delay))
        elif verb == "text":
            for ch in rest:
                k = "space" if ch == " " else ch
                acts.append(make(k, False, first(delay)))
                acts.append(make(k, True, delay))
        else:
            raise ValueError(f"unknown macro token {tok!r}")
    if pending is not None:
        raise ValueError("delay: is a pause before the next step, so it needs a step after it")
    if not acts:
        raise ValueError("empty macro")
    return acts


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def _profile_arg(dev: K585, value: int | None) -> int:
    return dev.active_profile() if value is None else value - 1


def cmd_list(args) -> int:
    devs = find_devices()
    if not devs:
        print("No K585 vendor interface found.")
        return 1
    for d in devs:
        print(f"{d.path}  {d.vid:04x}:{d.pid:04x}  {d.name}")
    return 0


def cmd_modes(args) -> int:
    for code, (slug, name) in MODES.items():
        print(f"{code:3d}  {slug:<12} {name}")
    return 0


def cmd_info(args, dev: K585) -> int:
    info = dev.read_info(refresh=True)
    active = info[INFO_ACTIVE_PROFILE]
    print(f"Device:          {dev.name}")
    print(f"Active profile:  {active + 1}")
    print(f"Macro memory:    {dev.macro_capacity()} bytes")
    modes = dev.supported_modes()
    print("Supported modes: " + ", ".join(MODES.get(m, (str(m),))[0] for m in modes))
    if args.raw:
        print(f"Info block:      {info.hex(' ')}")
    rates = {v: k for k, v in REPORT_RATES.items()}
    for p in range(NUM_PROFILES):
        c = dev.read_config(p)
        mode = MODES.get(c[CFG_MODE], (f"0x{c[CFG_MODE]:02x}",))[0]
        print(f"\nProfile {p + 1}{' (active)' if p == active else ''}:")
        print(f"  mode={mode} brightness={c[CFG_BRIGHTNESS]} speed={c[CFG_SPEED]} "
              f"direction={'reverse' if c[CFG_DIRECTION] else 'normal'} "
              f"colour=#{bytes(c[CFG_COLOR:CFG_COLOR + 3]).hex()} random={'on' if c[CFG_RANDOM] else 'off'} "
              f"report-rate={rates.get(c[CFG_REPORT_RATE], '?')}Hz")
        if args.raw:
            print(f"  raw: {bytes(c).hex(' ')}")
    return 0


def cmd_light(args, dev: K585) -> int:
    p = _profile_arg(dev, args.profile)
    mode = parse_mode(args.mode) if args.mode else None
    if mode is not None:
        supported = dev.supported_modes()
        if supported and mode not in supported and not args.force:
            raise K585Error(f"the keyboard does not list mode {mode} as supported "
                            f"(supported: {supported}); use --force to send anyway")
    direction = None if args.direction is None else (args.direction == "reverse")
    random = None if args.random is None else (args.random == "on")
    color = parse_color(args.color) if args.color else None
    if color is not None and random is None and mode in RANDOM_CAPABLE:
        random = False  # picking a colour implies turning "Colourful" off, like the app
    dev.set_lighting(p, mode=mode, brightness=args.brightness, speed=args.speed,
                     direction=direction, color=color, random=random)
    print(f"Profile {p + 1} updated.")
    return 0


def cmd_profile(args, dev: K585) -> int:
    if args.number is None:
        print(dev.active_profile() + 1)
        return 0
    dev.set_active_profile(args.number - 1)
    print(f"Active profile is now {args.number}.")
    return 0


def cmd_rate(args, dev: K585) -> int:
    p = _profile_arg(dev, args.profile)
    dev.set_lighting(p, report_rate=args.hz)
    print(f"Profile {p + 1}: USB report rate {args.hz} Hz.")
    return 0


def _resolve_led(name: str) -> int:
    n = norm_key(name)
    if n.startswith("#") and n[1:].isdigit():
        return int(n[1:])
    if n not in K585_LEDS:
        raise ValueError(f"unknown K585 key {name!r}; keys: {', '.join(K585_LEDS)} (or #index)")
    return K585_LEDS[n]


def cmd_perkey(args, dev: K585) -> int:
    p = _profile_arg(dev, args.profile)
    colors = bytearray(COLOR_SLOTS * 3) if args.clear else dev.read_colors(p)
    if args.all:
        r, g, b = parse_color(args.all)
        for name, idx in K585_LEDS.items():
            colors[idx * 3:idx * 3 + 3] = bytes((r, g, b))
    for spec in args.set or []:
        keys, _, col = spec.partition("=")
        if not col:
            raise ValueError(f"--set expects KEYS=COLOUR, got {spec!r}")
        rgb = bytes(parse_color(col))
        for k in keys.split(","):
            idx = _resolve_led(k)
            colors[idx * 3:idx * 3 + 3] = rgb
    if args.show:
        for name, idx in K585_LEDS.items():
            print(f"{name:<9} #{idx:<3} {bytes(colors[idx * 3:idx * 3 + 3]).hex()}")
        if not (args.set or args.all or args.clear):
            return 0
    dev.write_colors(p, bytes(colors))
    if args.activate:
        dev.set_lighting(p, mode=20)
    print(f"Per-key colours written to profile {p + 1}"
          + (" and custom mode activated." if args.activate else
             ". Use --activate (or 'light --mode custom') to show them."))
    return 0


def cmd_keys(args, dev: K585) -> int:
    p = _profile_arg(dev, args.profile)
    default = dev.read_default_keymap()
    current = dev.read_keymap(p)
    print(f"Key mapping of profile {p + 1} (slot: default -> current)")
    for i in range(len(default) // 3):
        d = bytes(default[i * 3:i * 3 + 3])
        c = bytes(current[i * 3:i * 3 + 3])
        if d == b"\x00\x00\x00" and c == b"\x00\x00\x00" and not args.all:
            continue
        mark = "" if c == d else "   *remapped*"
        print(f"  {i:3d}: {describe_entry(d):<16} -> {describe_entry(c)}{mark}")
    return 0


def cmd_remap(args, dev: K585) -> int:
    p = _profile_arg(dev, args.profile)
    default = dev.read_default_keymap()
    keymap = dev.read_keymap(p)
    if args.key.startswith("#"):
        slot = int(args.key[1:])
    else:
        slots = keymap_slots(default)
        k = norm_key(args.key)
        if k not in slots:
            raise K585Error(f"key {args.key!r} not found in the keyboard's default layout. "
                            f"Run 'k585 keys' to see slot numbers and use #SLOT.")
        slot = slots[k]
    if args.target.lower() == "default":
        entry = bytes(default[slot * 3:slot * 3 + 3])
    else:
        entry = encode_target(args.target)
    if slot * 3 + 3 > len(keymap):
        raise K585Error("slot out of range")
    keymap[slot * 3:slot * 3 + 3] = entry
    dev.write_keymap(p, bytes(keymap))
    print(f"Profile {p + 1}: slot {slot} ({describe_entry(default[slot * 3:slot * 3 + 3])}) "
          f"-> {describe_entry(entry)}")
    return 0


def cmd_reset_keys(args, dev: K585) -> int:
    p = _profile_arg(dev, args.profile)
    dev.write_keymap(p, bytes(dev.read_default_keymap()))
    print(f"Profile {p + 1}: all keys restored to their defaults.")
    return 0


def cmd_macro(args, dev: K585) -> int:
    area = dev.read_macro_area()
    macros = decode_macros(area)
    if args.action == "list":
        if not macros:
            print(f"No macros stored ({dev.macro_capacity()} bytes available).")
        for i, m in enumerate(macros):
            print(f"macro:{i}  {m.name or '(unnamed)'}  cycles={m.cycles}")
            print("    " + " ".join(a.describe() for a in m.actions))
        return 0
    if args.action == "add":
        if not args.name or not args.script:
            raise ValueError("usage: k585 macro add NAME \"SCRIPT\"")
        macros.append(Macro(args.name, args.cycles, parse_macro_script(args.script)))
        idx = len(macros) - 1
    elif args.action == "delete":
        idx = int(args.name)
        del macros[idx]
    elif args.action == "clear":
        macros = []
        idx = None
    else:
        raise ValueError("unknown macro action")
    data = encode_macros(macros, with_names=True)
    cap = dev.macro_capacity()
    if len(data) > cap:
        data = encode_macros(macros, with_names=False)  # same fallback as the Windows app
        if len(data) > cap:
            raise K585Error(f"macros need {len(data)} bytes but only {cap} are available")
        print("Note: not enough space to store macro names; names dropped.")
    dev.write_macro_area(data)
    if args.action == "add":
        print(f"Stored as macro:{idx}. Assign it with: k585 remap KEY macro:{idx}")
    else:
        print("Macros updated." + (" Keys still pointing at removed macros should be remapped."
                                   if args.action != "add" else ""))
    return 0


def cmd_dump(args, dev: K585) -> int:
    print("info:", dev.read_info(refresh=True).hex(" "))
    for p in range(NUM_PROFILES):
        print(f"config[{p + 1}]:", bytes(dev.read_config(p)).hex(" "))
    print("default keymap:", bytes(dev.read_default_keymap()).hex(" "))
    for p in range(NUM_PROFILES):
        print(f"keymap[{p + 1}]:", bytes(dev.read_keymap(p)).hex(" "))
        print(f"colors[{p + 1}]:", bytes(dev.read_colors(p)).hex(" "))
    print("macros:", bytes(dev.read_macro_area()).hex(" "))
    return 0


def cmd_backup(args, dev: K585) -> int:
    import json
    data = dev.backup()
    with open(args.file, "w") as f:
        json.dump(data, f, indent=1)
    print(f"Saved all 4 profiles, colours, key mappings and macros to {args.file}")
    return 0


def cmd_restore(args, dev: K585) -> int:
    import json
    with open(args.file) as f:
        data = json.load(f)
    dev.restore(data)
    print(f"Restored keyboard settings from {args.file}")
    return 0


def cmd_copy_profile(args, dev: K585) -> int:
    if args.src == args.dst:
        raise ValueError("source and destination are the same profile")
    dev.copy_profile(args.src - 1, args.dst - 1)
    print(f"Copied profile {args.src} to profile {args.dst}.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="k585", description="Configure a Redragon K585 RGB keyboard on Linux.")
    ap.add_argument("--device", help="hidraw node (default: auto-detect)")
    ap.add_argument("--mock", action="store_true", help="use a simulated keyboard (for trying the tool)")
    ap.add_argument("-v", "--verbose", action="store_true", help="print raw USB packets")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="list detected keyboards")
    sub.add_parser("modes", help="list lighting effects")
    s = sub.add_parser("info", help="show device and profile settings")
    s.add_argument("--raw", action="store_true", help="also print raw bytes")

    s = sub.add_parser("light", help="set lighting effect/colour/brightness/speed")
    s.add_argument("-p", "--profile", type=int, choices=range(1, 5), metavar="1-4",
                   help="profile to change (default: active)")
    s.add_argument("-m", "--mode", help="effect name or number (see 'k585 modes')")
    s.add_argument("-c", "--color", help="rrggbb, r,g,b or a colour name")
    s.add_argument("-b", "--brightness", type=int, help=f"0..{BRIGHTNESS_MAX}")
    s.add_argument("-s", "--speed", type=int, help=f"0..{SPEED_MAX}")
    s.add_argument("-d", "--direction", choices=["normal", "reverse"])
    s.add_argument("-r", "--random", choices=["on", "off"], help="'Colourful' random colours")
    s.add_argument("--force", action="store_true", help="send a mode the keyboard does not list")

    s = sub.add_parser("profile", help="show or switch the active on-board profile")
    s.add_argument("number", nargs="?", type=int, choices=range(1, 5), metavar="1-4")

    s = sub.add_parser("rate", help="set USB report (polling) rate")
    s.add_argument("hz", type=int, choices=sorted(REPORT_RATES))
    s.add_argument("-p", "--profile", type=int, choices=range(1, 5), metavar="1-4")

    s = sub.add_parser("perkey", help="per-key RGB colours (custom mode)")
    s.add_argument("-p", "--profile", type=int, choices=range(1, 5), metavar="1-4")
    s.add_argument("--set", action="append", metavar="KEYS=COLOUR",
                   help="e.g. --set w,a,s,d=ff0000 (repeatable; #N addresses LED slot N)")
    s.add_argument("--all", metavar="COLOUR", help="colour for every key first")
    s.add_argument("--clear", action="store_true", help="start from all-off instead of current")
    s.add_argument("--show", action="store_true", help="print the per-key table")
    s.add_argument("--activate", action="store_true", help="switch the profile to custom mode")

    s = sub.add_parser("keys", help="show key mapping slots")
    s.add_argument("-p", "--profile", type=int, choices=range(1, 5), metavar="1-4")
    s.add_argument("--all", action="store_true", help="include empty slots")

    s = sub.add_parser("remap", help="remap a key: k585 remap KEY TARGET")
    s.add_argument("key", help="physical key name (as in 'k585 keys') or #SLOT")
    s.add_argument("target", help="key (b, f13, lctrl, lctrl+lshift), mouse:left, wheel:up, "
                                  "media:volup, macro:N, disable, default, raw:XXXXXX")
    s.add_argument("-p", "--profile", type=int, choices=range(1, 5), metavar="1-4")

    s = sub.add_parser("reset-keys", help="restore default key mapping for a profile")
    s.add_argument("-p", "--profile", type=int, choices=range(1, 5), metavar="1-4")

    s = sub.add_parser("macro", help="list/add/delete/clear on-board macros")
    s.add_argument("action", choices=["list", "add", "delete", "clear"])
    s.add_argument("name", nargs="?", help="name (add) or macro number (delete)")
    s.add_argument("script", nargs="?", help='e.g. "down:lctrl tap:c up:lctrl" or "text:hello"')
    s.add_argument("--cycles", type=int, default=1, help="repeat count (default 1)")

    sub.add_parser("dump", help="print every readable memory area (for debugging)")
    s = sub.add_parser("backup", help="save every setting of the keyboard to a JSON file")
    s.add_argument("file")
    s = sub.add_parser("restore", help="write a backup file back to the keyboard")
    s.add_argument("file")
    s = sub.add_parser("copy-profile", help="copy lighting, colours and keys from one profile to another")
    s.add_argument("src", type=int, choices=range(1, 5), metavar="SRC")
    s.add_argument("dst", type=int, choices=range(1, 5), metavar="DST")
    sub.add_parser("gui", help="open the graphical interface")
    return ap


COMMANDS = {
    "info": cmd_info, "light": cmd_light, "profile": cmd_profile, "rate": cmd_rate,
    "perkey": cmd_perkey, "keys": cmd_keys, "remap": cmd_remap, "reset-keys": cmd_reset_keys,
    "macro": cmd_macro, "dump": cmd_dump, "backup": cmd_backup, "restore": cmd_restore,
    "copy-profile": cmd_copy_profile,
}


def open_device(args, log=None) -> K585:
    if args.mock:
        from k585_mock import MockKeyboard  # noqa: WPS433 (local helper module)
        return K585(MockKeyboard(), verbose=args.verbose, log=log)
    return K585.open(args.device, verbose=args.verbose, log=log)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "list":
            return cmd_list(args)
        if args.command == "modes":
            return cmd_modes(args)
        if args.command == "gui":
            try:
                from k585_gui import run_gui  # noqa: WPS433
            except (ImportError, ValueError) as e:
                print("k585: the GUI needs GTK 4 and libadwaita for Python.\n"
                      "  Debian/Ubuntu: sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1\n"
                      "  Fedora:        sudo dnf install python3-gobject gtk4 libadwaita\n"
                      "  Arch:          sudo pacman -S python-gobject gtk4 libadwaita\n"
                      f"  ({e})", file=sys.stderr)
                return 1
            return run_gui(lambda log: open_device(args, log), verbose=args.verbose)
        dev = open_device(args)
        try:
            return COMMANDS[args.command](args, dev)
        finally:
            dev.close()
    except (K585Error, ValueError) as e:
        print(f"k585: {e}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        sys.stderr.close()  # output piped into e.g. `head`
        return 0
    except OSError as e:
        if e.errno in (errno.ENODEV, errno.EIO):
            print("k585: keyboard disconnected", file=sys.stderr)
            return 1
        raise


if __name__ == "__main__":
    sys.exit(main())
