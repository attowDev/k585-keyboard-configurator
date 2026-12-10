# Redragon K585 RGB – USB configuration protocol

Recovered by disassembling `Redragon K585RGB Keyboard.exe` (32-bit MFC app,
image base 0x400000) taken from the InstallShield package
`New_version-Redragon_K585RGB_Keyboard.exe`. Addresses refer to that binary.

## Device

| | |
|---|---|
| USB IDs | `0c45:5004` (SONiX) or `320f:5000` (both accepted, 0x436d20) |
| Interface | HID collection with **Usage Page 0xFF1C, Usage 0x92** |
| Transfer | 64-byte **output** report written with `WriteFile`, 64-byte **input** report read back (0x441c40). The app retries up to 4× if no reply arrives. |

On Linux this is the `hidraw` node whose report descriptor contains
Usage Page 0xFF1C. `write()` 64 bytes (report ID first), then `read()` the reply.

## Packet

```
byte  0     report ID = 0x04
byte  1-2   checksum, uint16 LE = sum(bytes 3..63)
byte  3     command
byte  4     length of the data (≤ 0x38)
byte  5-6   offset, uint16 LE
byte  7     0 in requests; status in replies (0xFF / 0xFE = error)
byte  8-63  data
```

Reply: same header echoed back, status in byte 7, read data from byte 8.
Writes are wrapped in `BEGIN` … `END` (the app sleeps 10 ms before `END`).

## Commands (0x441e10 – 0x442fa0)

| cmd | name | notes |
|---|---|---|
| 0x01 | begin | |
| 0x02 | end / commit | |
| 0x03 | read info | len 0x2C |
| 0x04 | write info | len 0x2C |
| 0x05 | read config | offset = profile·0x2A + field |
| 0x06 | write config | |
| 0x07 | read keymap | offset = profile·stride + pos |
| 0x08 | write keymap | |
| 0x09 | read macro memory | offset = pos |
| 0x0A | write macro memory | |
| 0x0B–0x0E | unknown | no arguments; **not used by this tool** |
| 0x0F | read default keymap | |
| 0x10 | read per-key colours | offset = profile·0x200 + slot·3 |
| 0x11 | write per-key colours | 0x36 bytes (18 keys) per packet |
| bytes 3-4 = `EE EE` | jump to bootloader | firmware update only; **never sent by this tool** |

Model differences (0x4370a3): keymap size/stride = 0x17A/0x17A for
`0c45:5004`, 0x180/0x200 for `320f:5000`.

## Info block (44 bytes, cmd 0x03/0x04)

| offset | meaning |
|---|---|
| 10 | active profile (0–3). Profile switch = read, patch, write (0x43eab0) |
| 11 | macro memory size in 128-byte units (0x43f5db) |
| 12–43 | 0-terminated list of supported effect codes (0x424d97, 0x426840) |

## Per-profile config (4 × 42 bytes, cmd 0x05/0x06)

| offset | meaning | source |
|---|---|---|
| 0x00 | effect code | 0x41e59d switch |
| 0x01 | brightness 0–4 | `LightSlider`, range set at 0x41f096 |
| 0x02 | speed 0–3 | `SpeedSlider`, 0x41f0d2 |
| 0x03 | direction 0x00 / 0xFF | 0x420440, 0x420540 |
| 0x04 | "Colourful" random colours flag | |
| 0x05–0x07 | colour R, G, B | |
| 0x0F | USB report rate 0–3 = 125/250/500/1000 Hz | 0x419dc3… |
| 0x11–0x21 | further flags/colours the app writes (meaning not identified) | 0x424efc… |

Effect codes match the `[MODE]` names in `Lang0409.ini` (1 Go with the
stream … 18 Fast and the Furious). Selecting code 20 makes the app refresh
its per-key colour editor (0x41e9bb), so it is the per-key/custom effect.
The app offers the random-colour toggle for codes 1,2,3,5,7,8,9,13,14,15.

## Per-key colours

144 RGB slots per profile at `profile·0x200`, written as 8 packets of 18 slots
(0x41a0f0). LED slot = matrix column·8 + row (tables at 0x655450 / 0x650c30 /
0x655728). K585 key → slot:

```
esc 0  g7 1  tab 2  caps 3  lshift 4  lctrl 5  g2 7
f1 8   1 9   q 10   a 11   g3 15
f2 16  2 17  w 18   s 19   z 20   lalt 21  g4 23
f3 24  3 25  e 26   d 27   x 28   g5 31
f4 32  4 33  r 34   f 35   c 36   g1 39
m 40   5 41  g6 42  g 43   v 44   space 45
6 49   b 52  n 60   p 82   fn 85
```
(g6/g7 occupy the T and ` matrix positions; their slots are inferred.)

## Keymap entries (3 bytes per slot, 126 slots)

Decoded at 0x437510 / 0x4444e0, encoded at 0x438ac1.

| bytes | meaning |
|---|---|
| `00 00 00` | disabled |
| `02 02 uu` | keyboard key, HID usage `uu` |
| `02 01 mm` | modifier bitmask (LCtrl 01, LShift 02, LAlt 04, LGUI 08, R… 10–80) |
| `01 01 bb` | mouse button (01 left, 02 right, 04 middle) |
| `01 05 01/FF` | wheel up / down |
| `03 lo hi` | consumer (media) usage |
| `04 lo hi` | system-control usage |
| `05 01 nn` | play macro `nn` (0-based) |
| `06 A2 nn` | G-key `nn` (as found in the default layout) |

A physical key's slot is found by matching the device's default keymap
(cmd 0x0F) – exactly what the app does.

Media usages offered by the app (table 0x6557f8): 0x183 media player,
0xCD play/pause, 0xB7 stop, 0xB6 prev, 0xB5 next, 0xEA vol−, 0xE9 vol+,
0xE2 mute, 0x223 home, 0x227 refresh, 0x226 stop, 0x224 back,
0x225 forward, 0x22A favourites, 0x221 search, 0x194 my computer,
0x192 calculator, 0x18A mail.

## Macro memory (cmd 0x09/0x0A, serializer at 0x43ab80)

```
0x00 u16  0x55AA
0x02 u16  total size in bytes
0x04 u16  number of macros N
0x06 u16  1 if names are stored, else 0
0x08      8 zero bytes
0x10 u16  offset of macro i, for i in 0..N-1
macro:
  u16  number of actions
  u8   cycles (repeat count)
  u8   name length in UTF-16 characters (0 without names)
  actions × 4 bytes:
     u16  bits 0-11 delay in 10 ms units (the app records the time since the
                     previous step, 0x43bbd5)
          bits 12-14 type: 1 mouse, 2 keyboard, 3 consumer, 4 system
          bit 15 PRESS (set = key down, clear = key up). The recorder hook
                 (0x43bb7c) stores key-up as state 1; the serializer
                 (0x43ae15) sets 0x8000 when state != 1.
     2 bytes  keyboard: (01, modifier mask) or (02, HID usage)
              mouse: (01, button) or (05, 01/FF wheel)
              consumer/system: usage LE
  name (UTF-16LE) if stored
```
If the macros don't fit with names, the app stores them without names.
