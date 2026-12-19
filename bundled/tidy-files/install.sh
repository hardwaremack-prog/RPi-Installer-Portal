#!/bin/bash
# Tidy Files for Raspberry Pi OS
set -e
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; BIN="$HOME/.local/bin"; APPS="$HOME/.local/share/applications"
python3 -c "import tkinter" 2>/dev/null || sudo apt-get install -y python3-tk
mkdir -p "$BIN" "$APPS" "$HOME/.local/share/icons"
install -m 755 "$DIR/tidy-files.py" "$BIN/tidy-files.py"
install -m 644 "$DIR/tidy-files.png" "$HOME/.local/share/icons/tidy-files.png"
cat > "$APPS/tidy-files.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=Tidy Files
Comment=Your files with a check box on every one
Exec=python3 "$BIN/tidy-files.py" %f
Icon=$HOME/.local/share/icons/tidy-files.png
Terminal=false
Categories=System;FileTools;Utility;
DESK
# right-click a folder (or the empty part of one) in the Pi's file manager: Open with check boxes
mkdir -p "$HOME/.local/share/file-manager/actions"
cat > "$HOME/.local/share/file-manager/actions/tidy-files.desktop" <<ACT
[Desktop Entry]
Type=Action
Name=Open with check boxes
Icon=$HOME/.local/share/icons/tidy-files.png
TargetContext=true
TargetLocation=true
Profiles=main;

[X-Action-Profile main]
MimeTypes=inode/directory;
SelectionCount==1
Exec=python3 "$BIN/tidy-files.py" %f
ACT
# real check boxes in the Pi's own file manager (View > Detailed List View)
if [ "$(dpkg --print-architecture 2>/dev/null)" = arm64 ] && [ -f "$DIR/libtidy-checks.so" ]; then
  mkdir -p "$HOME/.local/lib/tidy"
  install -m 644 "$DIR/libtidy-checks.so" "$HOME/.local/lib/tidy/libtidy-checks.so.new" && mv -f "$HOME/.local/lib/tidy/libtidy-checks.so.new" "$HOME/.local/lib/tidy/libtidy-checks.so"
  install -m 755 "$DIR/tidy-checks" "$BIN/tidy-checks"; python3 "$BIN/tidy-checks" on
fi
[ -d "$HOME/Desktop" ] && cp "$APPS/tidy-files.desktop" "$HOME/Desktop/Tidy Files.desktop"
echo "Tidy Files is installed."
