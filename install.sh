#!/usr/bin/env bash
# Installs Snowfall for the current user only. No root and no rpm-ostree, so it
# is safe on Bazzite / Fedora Atomic.
#   ./install.sh              install
#   ./install.sh --autostart  install and start automatically when you log in
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="${XDG_DATA_HOME:-$HOME/.local/share}/snowfall"
BIN="$HOME/.local/bin"
APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
AUTOSTART="${XDG_CONFIG_HOME:-$HOME/.config}/autostart"

if ! command -v python3 >/dev/null 2>&1; then
    echo "python3 not found. It ships with Bazzite/Fedora, so something is unusual here." >&2
    exit 1
fi

# Stop a running (older) copy so the new version actually gets used.
WAS_RUNNING=0
if pgrep -f "python[0-9.]* [^ ]*snowfall/snowfall[.]py" >/dev/null 2>&1; then
    WAS_RUNNING=1
    echo "==> Stopping the running Snowfall"
    pkill -f "python[0-9.]* [^ ]*snowfall/snowfall[.]py" || true
    sleep 1
fi

echo "==> Creating Python environment in $PREFIX"
mkdir -p "$PREFIX" "$BIN" "$APPS"
if [ ! -x "$PREFIX/venv/bin/python" ]; then
    python3 -m venv "$PREFIX/venv"
fi
echo "==> Installing PySide6 (Qt for Python), about 150 MB, needed only once"
"$PREFIX/venv/bin/python" -m pip install --quiet --upgrade pip
"$PREFIX/venv/bin/python" -m pip install --quiet --upgrade PySide6-Essentials

install -m 755 "$HERE/snowfall.py" "$PREFIX/snowfall.py"

cat > "$BIN/snowfall" <<EOF
#!/usr/bin/env bash
exec "$PREFIX/venv/bin/python" "$PREFIX/snowfall.py" "\$@"
EOF
chmod 755 "$BIN/snowfall"

DESKTOP_ENTRY="[Desktop Entry]
Type=Application
Name=Snowfall
Comment=Falling, piling, interactive snow on your desktop
Exec=$BIN/snowfall
Icon=weather-snow
Terminal=false
Categories=Utility;
StartupNotify=false
X-KDE-autostart-after=panel"

echo "$DESKTOP_ENTRY" > "$APPS/snowfall-overlay.desktop"

if [ "${1:-}" = "--autostart" ]; then
    mkdir -p "$AUTOSTART"
    echo "$DESKTOP_ENTRY" > "$AUTOSTART/snowfall-overlay.desktop"
    echo "==> Snowfall will start automatically when you log in"
fi

VER="Snowfall $(grep -m1 "^VERSION" "$PREFIX/snowfall.py" | cut -d\" -f2)"
echo
echo "Installed: $VER"
if [ "$WAS_RUNNING" = 1 ]; then
    setsid "$BIN/snowfall" >/dev/null 2>&1 < /dev/null &
    echo "==> Restarted Snowfall with the new version"
fi
echo "Done! Start it from your app menu (\"Snowfall\") or run:  snowfall"
echo "Use the snowflake icon in the system tray for settings and Quit."
case ":$PATH:" in
    *":$BIN:"*) ;;
    *) echo "(Note: $BIN is not on your PATH; use the app menu or $BIN/snowfall)";;
esac
