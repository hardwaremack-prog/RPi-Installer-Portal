#!/bin/bash
# Clock Settings for Raspberry Pi OS
set -e
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; BIN="$HOME/.local/bin"; APPS="$HOME/.local/share/applications"
python3 -c "import tkinter" 2>/dev/null || sudo apt-get install -y python3-tk
mkdir -p "$BIN" "$APPS" "$HOME/.local/share/icons"
install -m 755 "$DIR/clock-settings.py" "$BIN/clock-settings.py"
install -m 644 "$DIR/clock-settings.png" "$HOME/.local/share/icons/clock-settings.png"
python3 "$BIN/clock-settings.py" --repair || true        # a choice the first version saved in the wrong place
cat > "$APPS/clock-settings.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=Clock Settings
Comment=12 or 24 hours, AM / PM, seconds and the date for the clock on the top bar
Exec=python3 "$BIN/clock-settings.py"
Icon=$HOME/.local/share/icons/clock-settings.png
Terminal=false
Categories=Settings;DesktopSettings;
DESK
[ -d "$HOME/Desktop" ] && cp "$APPS/clock-settings.desktop" "$HOME/Desktop/Clock Settings.desktop"
echo "Clock Settings is installed."
