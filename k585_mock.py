"""
Simulated K585 for testing without hardware (k585 --mock ...).

It implements the same packet protocol as the real keyboard: it checks the
report ID and checksum of every packet, keeps the memory areas the Windows
app reads/writes, and answers with the request echoed back plus data.
The default layout is a plausible K585 layout; real contents come from the
keyboard itself.
"""
from __future__ import annotations

import collections

import k585 as K


def _default_layout() -> bytearray:
    lay = bytearray(126 * 3)
    for name, slot in K.K585_LEDS.items():
        if name.startswith("g") and name[1:].isdigit():
            entry = bytes([0x06, 0xA2, int(name[1:])])
        elif name == "fn":
            entry = bytes([0x05, 0x02, 0x00])
        elif name in K.MODIFIER_BITS:
            entry = bytes([0x02, 0x01, K.MODIFIER_BITS[name]])
        else:
            entry = bytes([0x02, 0x02, K.HID_KEYS[name]])
        lay[slot * 3:slot * 3 + 3] = entry
    return lay


class MockKeyboard:
    def __init__(self, keymap_size: int = 0x17A, keymap_stride: int = 0x17A):
        self.replies: collections.deque[bytes] = collections.deque()
        self.log: list[bytes] = []
        self.in_txn = False
        info = bytearray(K.INFO_LEN)
        info[0:4] = b"\x01\x02\x03\x04"
        info[K.INFO_ACTIVE_PROFILE] = 0
        info[K.INFO_MACRO_UNITS] = 8           # 1 KiB of macro memory
        modes = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 20]
        info[K.INFO_MODE_LIST:K.INFO_MODE_LIST + len(modes)] = bytes(modes)
        self.info = info
        self.config = bytearray(0x200)
        for p in range(4):
            base = p * K.PROFILE_STRIDE
            self.config[base:base + 8] = bytes([5, 4, 1, 0, 0, 255, 0, 0])
            self.config[base + K.CFG_REPORT_RATE] = 3
        self.default = _default_layout()
        self.keymap_size, self.keymap_stride = keymap_size, keymap_stride
        self.keymaps = bytearray(0x800)
        for p in range(4):
            self.keymaps[p * keymap_stride:p * keymap_stride + len(self.default)] = self.default
        self.colors = bytearray(0x800)
        self.macros = bytearray(8 * 128)

    # transport interface -------------------------------------------------
    def write(self, pkt: bytes) -> None:
        assert len(pkt) == K.PACKET_LEN, "packet must be 64 bytes"
        assert pkt[0] == K.REPORT_ID, "report id must be 4"
        csum = sum(pkt[3:]) & 0xFFFF
        assert pkt[1] | (pkt[2] << 8) == csum, "bad checksum"
        assert pkt[7] == 0
        self.log.append(bytes(pkt))
        cmd, n, off = pkt[3], pkt[4], pkt[5] | (pkt[6] << 8)
        data = pkt[8:8 + n]
        assert cmd not in (0x0B, 0x0C, 0x0D, 0x0E, 0xEE), "tool must never send these"
        reply = bytearray(pkt)
        reply[7] = 0
        reply[8:] = bytes(56)

        def rd(mem: bytearray, base: int) -> None:
            assert n <= K.CHUNK and base + n <= len(mem), f"read out of range {base}+{n}"
            reply[8:8 + n] = mem[base:base + n]

        def wr(mem: bytearray, base: int) -> None:
            assert self.in_txn or cmd == K.CMD_WRITE_INFO, "writes must be inside begin/end"
            assert n <= K.CHUNK and base + n <= len(mem), f"write out of range {base}+{n}"
            mem[base:base + n] = data

        if cmd == K.CMD_BEGIN:
            self.in_txn = True
        elif cmd == K.CMD_END:
            self.in_txn = False
        elif cmd == K.CMD_READ_INFO:
            assert n == K.INFO_LEN
            rd(self.info, 0)
        elif cmd == K.CMD_WRITE_INFO:
            assert n == K.INFO_LEN
            self.info[:] = data
        elif cmd == K.CMD_READ_CONFIG:
            rd(self.config, off)
        elif cmd == K.CMD_WRITE_CONFIG:
            wr(self.config, off)
        elif cmd == K.CMD_READ_KEYMAP:
            rd(self.keymaps, off)
        elif cmd == K.CMD_WRITE_KEYMAP:
            wr(self.keymaps, off)
        elif cmd == K.CMD_READ_DEFAULT_KEYMAP:
            rd(self.default + bytearray(64), off)
        elif cmd == K.CMD_READ_MACROS:
            rd(self.macros, off)
        elif cmd == K.CMD_WRITE_MACROS:
            wr(self.macros, off)
        elif cmd == K.CMD_READ_COLORS:
            rd(self.colors, off)
        elif cmd == K.CMD_WRITE_COLORS:
            wr(self.colors, off)
        else:
            reply[7] = 0xFF
        self.replies.append(bytes(reply))

    def read(self, timeout: float):
        return self.replies.popleft() if self.replies else None

    def drain(self) -> None:
        self.replies.clear()

    def close(self) -> None:
        pass
