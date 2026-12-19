#!/bin/bash
# Opens Unreal Tournament. The first time, it downloads the game in a terminal window,
# because Epic's Terms of Service have to be agreed to by the person installing it.
here="$(dirname "$(readlink -f "$0")")"
game="${XDG_DATA_HOME:-$HOME/.local/share}/OldUnreal/UnrealTournament"
ut99="$HOME/.local/bin/ut99"

ready() { [ -x "$ut99" ] && { [ -f "$game/System/ut-bin-arm64" ] || [ -f "$game/SystemARM64/ut-bin-arm64" ]; }; }

if ready; then exec "$ut99" "$@"; fi

if [ ! -t 0 ]; then
    if command -v x-terminal-emulator >/dev/null; then exec x-terminal-emulator -e "$here/play.sh"; fi
    echo "Open a terminal and run:  bash $here/play.sh" >&2; exit 1
fi

echo "Unreal Tournament needs to download the first time (about 700 MB)."
if bash "$here/setup.sh" --from-portal && ready; then
    read -r -p "Press Enter to play. " _
    exec "$ut99"
fi
read -r -p "It didn't finish. Open the icon again to retry. Press Enter to close. " _
exit 1
