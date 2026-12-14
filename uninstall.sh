#!/usr/bin/env bash
# Removes everything install.sh created.
set -u
pkill -f "python[0-9.]* [^ ]*snowfall/snowfall[.]py" 2>/dev/null || true
rm -rf "${XDG_DATA_HOME:-$HOME/.local/share}/snowfall"
rm -f "$HOME/.local/bin/snowfall"
rm -f "${XDG_DATA_HOME:-$HOME/.local/share}/applications/snowfall-overlay.desktop"
rm -f "${XDG_CONFIG_HOME:-$HOME/.config}/autostart/snowfall-overlay.desktop"
rm -f "${XDG_CONFIG_HOME:-$HOME/.config}/snowfall.json"
rm -rf "${XDG_CACHE_HOME:-$HOME/.cache}/snowfall"
# In case it was killed hard and left its KWin helper loaded:
if command -v qdbus6 >/dev/null 2>&1; then
    qdbus6 org.kde.KWin /Scripting org.kde.kwin.Scripting.unloadScript snowfall-overlay >/dev/null 2>&1 || true
elif command -v qdbus >/dev/null 2>&1; then
    qdbus org.kde.KWin /Scripting org.kde.kwin.Scripting.unloadScript snowfall-overlay >/dev/null 2>&1 || true
fi
echo "Snowfall removed."
