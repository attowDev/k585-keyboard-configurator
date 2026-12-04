#!/bin/sh
# Install k585 (run as root):   sudo ./install.sh
# Uninstall:                    sudo ./install.sh --uninstall
#
# Installs the `k585` command, an application-menu entry ("Redragon K585",
# also found by searching for keyboard/RGB/macro), its icon, and a udev
# rule so the keyboard can be configured without root.
set -e
PREFIX=${PREFIX:-/usr/local}
LIB="$PREFIX/lib/k585"
BIN="$PREFIX/bin"
APPS="$PREFIX/share/applications"
ICONS="$PREFIX/share/icons/hicolor"
APP_ID=io.github.k585.K585
RULE=/etc/udev/rules.d/70-redragon-k585.rules
HERE=$(cd "$(dirname "$0")" && pwd)

if [ "$(id -u)" -ne 0 ]; then
    echo "Please run as root: sudo $0 $*" >&2
    exit 1
fi

refresh_caches() {
    command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q "$APPS" || true
    command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t -f "$ICONS" || true
    command -v gtk4-update-icon-cache >/dev/null 2>&1 && gtk4-update-icon-cache -q -t -f "$ICONS" || true
}

if [ "$1" = "--uninstall" ]; then
    rm -rf "$LIB"
    rm -f "$BIN/k585" "$RULE" "$APPS/$APP_ID.desktop" "$APPS/k585.desktop" \
          "$ICONS/scalable/apps/$APP_ID.svg"
    refresh_caches
    udevadm control --reload-rules 2>/dev/null || true
    echo "k585 removed."
    exit 0
fi

# program
rm -rf "$LIB/data"                  # bitmap used by an earlier version
install -d "$LIB" "$BIN"
install -m 644 "$HERE/k585.py" "$HERE/k585_gui.py" "$HERE/k585_mock.py" "$LIB/"
cat > "$BIN/k585" <<EOF
#!/bin/sh
exec python3 "$LIB/k585.py" "\$@"
EOF
chmod 755 "$BIN/k585"

# application menu entry + icon
rm -f "$APPS/k585.desktop"          # entry name used by older versions
install -d "$APPS" "$ICONS/scalable/apps"
sed "s|@BINDIR@|$BIN|g" "$HERE/data/$APP_ID.desktop" > "$APPS/$APP_ID.desktop"
chmod 644 "$APPS/$APP_ID.desktop"
install -m 644 "$HERE/data/$APP_ID.svg" "$ICONS/scalable/apps/$APP_ID.svg"
refresh_caches

# permissions for the keyboard
install -D -m 644 "$HERE/70-redragon-k585.rules" "$RULE"
udevadm control --reload-rules 2>/dev/null || true
udevadm trigger --subsystem-match=hidraw 2>/dev/null || true

echo "Installed. Unplug and re-plug the keyboard once."
echo "Start it from your application menu (search \"K585\") or run: k585 gui"

# check GUI dependencies
if ! python3 -c 'import gi, cairo; gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1"); from gi.repository import Gtk, Adw' 2>/dev/null; then
    echo
    echo "NOTE: the graphical interface needs GTK 4 + libadwaita for Python:"
    echo "  Debian/Ubuntu: sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1"
    echo "  Fedora:        sudo dnf install python3-gobject gtk4 libadwaita"
    echo "  Arch:          sudo pacman -S python-gobject python-cairo gtk4 libadwaita"
fi
case ":${XDG_DATA_DIRS:-/usr/local/share:/usr/share}:" in
    *":$PREFIX/share:"*|*":$PREFIX/share/:"*) ;;
    *) echo "NOTE: $PREFIX/share is not in XDG_DATA_DIRS here; if the menu entry does not show up," \
            "reinstall with: sudo PREFIX=/usr ./install.sh" ;;
esac
