#!/bin/bash
# Launch Fixer installer for Raspberry Pi OS
set -e
REPO="https://raw.githubusercontent.com/hardwaremack-prog/RPi-Installer-Portal/main/bundled/launch-fixer"
BIN="$HOME/.local/bin"
APPS="$HOME/.local/share/applications"
mkdir -p "$BIN" "$APPS"

if ! python3 -c "import tkinter" 2>/dev/null; then
  echo "Installing python3-tk..."
  sudo apt-get install -y python3-tk
fi

DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
if [ -f "$DIR/launch-fixer.py" ]; then
  cp "$DIR/launch-fixer.py" "$BIN/launch-fixer.py"
else
  curl -fsSL "$REPO/launch-fixer.py" -o "$BIN/launch-fixer.py"
fi

cat > "$APPS/launch-fixer.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=Launch Fixer
Comment=Stop the Execute File prompt on desktop shortcuts
Exec=python3 $BIN/launch-fixer.py
Icon=preferences-desktop
Terminal=false
Categories=Utility;Settings;
DESK
chmod 644 "$APPS/launch-fixer.desktop"

if [ -d "$HOME/Desktop" ]; then
  cp "$APPS/launch-fixer.desktop" "$HOME/Desktop/Launch-Fixer.desktop"
  chmod 644 "$HOME/Desktop/Launch-Fixer.desktop"
  gio set "$HOME/Desktop/Launch-Fixer.desktop" metadata::trust true 2>/dev/null || true
fi

echo "Launch Fixer installed. Find it in the menu under Accessories, or on your Desktop."
