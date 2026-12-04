# k585 – Redragon K585 RGB (wired) software for Linux

An unofficial Linux port of the Windows *Redragon K585RGB Keyboard* software.
It uses the same USB commands as the Windows app, reverse-engineered from its
executable (see [PROTOCOL.md](PROTOCOL.md)). Settings are stored in the
keyboard itself, so nothing has to keep running.

## Features

| | GUI | CLI |
|---|---|---|
| 4 on-board profiles, choose the active one | ✓ | ✓ |
| Lighting effect, colour, “Colourful”, brightness, speed, direction | ✓ | ✓ |
| Per-key RGB: paint/drag, select, presets (rainbow, WASD), copy between profiles | ✓ | ✓ |
| Key assignment: keys, modifier combos, mouse buttons/wheel, media, macros, disable; capture by pressing a key | ✓ | ✓ |
| Macros: recorder with real timing, step editor, repeat count, memory meter | ✓ | ✓ |
| USB report rate 125–1000 Hz | ✓ | ✓ |
| Copy a profile, back up / restore everything to a file | ✓ | ✓ |
| USB diagnostics log | ✓ | `-v` |

The GUI is GTK 4 + libadwaita, like Piper. Changes are staged and written
when you press **Apply** (or Ctrl+S); the undo button discards them.

## Install

```sh
# GUI dependencies
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1   # Debian/Ubuntu
sudo dnf install python3-gobject gtk4 libadwaita                           # Fedora
sudo pacman -S python-gobject python-cairo gtk4 libadwaita                 # Arch

sudo ./install.sh
```

Then unplug and re-plug the keyboard once. **Redragon K585** now appears in
your application menu/search (also found with “keyboard”, “RGB”, “macro”).
Uninstall with `sudo ./install.sh --uninstall`.

If the menu entry does not show up, log out and back in; on unusual setups
install into `/usr` instead: `sudo PREFIX=/usr ./install.sh`.

Needs GTK ≥ 4.6 and libadwaita ≥ 1.1 (Ubuntu 22.04, Debian 12, Fedora 36 or newer).

## Command line

```sh
k585 info                                   # all profiles at a glance
k585 light --mode static --color ff8000 --brightness 4
k585 light --mode breathing --random on --speed 2 --profile 2
k585 profile 2                              # make profile 2 active
k585 rate 1000
k585 perkey --all 101010 --set w,a,s,d=red --activate
k585 remap capslock lctrl
k585 remap g1 media:playpause
k585 macro add copy "down:lctrl tap:c up:lctrl"
k585 remap g4 macro:0
k585 copy-profile 1 3
k585 backup my-k585.json
k585 restore my-k585.json
k585 gui                                    # same as the menu entry
k585 --mock gui                             # try without a keyboard
k585 -v gui                                 # print USB packets to the terminal
```

Run `k585 --help` or `k585 COMMAND --help` for everything.

## USB log / reporting problems

**Device → Diagnostics → Open log** opens a live log window. It always records
what the app does (connecting, reading each profile, every write on Apply,
reconnects, errors with details). Switch on **Log USB packets** (or the
*Packets* button in the log window) to also record every raw 64-byte packet:
`>` lines are sent to the keyboard, `<` lines are its replies. Starting with
`k585 -v gui` turns packet logging on from the start and also prints it in the
terminal. Use the copy button to include the log in a report.

The keyboard picture in the GUI is an original vector drawing rendered in code
(no bitmaps); it follows the K585's real layout and proportions.

## Safety

The tool only sends the configuration commands the Windows app uses for
settings. It never sends the firmware-update (bootloader) command or the four
commands whose purpose is unknown.

## Caveats

* Effect 20 is called “Coastal” in the Windows language file, but the app uses
  it for per-key colours, so it is “Custom (per-key)” here.
* Which way “Normal/Reverse” direction runs is not known.
* G6/G7 per-key LED positions are inferred.
* The Fn key cannot be reassigned (it drives the keyboard's own layer).
