#!/bin/bash
# Opens Luanti with Mineclonia, a free block game a lot like Minecraft. No account needed.
# Luanti comes from Raspberry Pi OS; Mineclonia (about 30 MB) comes from Luanti's own site the first time you open this.
#   play.sh              play
#   play.sh --uninstall  removes the Mineclonia this put there, keeps your worlds
here="$(dirname "$(readlink -f "$0")")"
PATH="$PATH:/usr/games"
home="$HOME/.minetest"; game="$home/games/mineclonia"
URL=https://content.luanti.org/packages/ryvnf/mineclonia/releases/39595/download/

if [ "${1:-}" = --uninstall ]; then [ -f "$game/.from-portal" ] && rm -rf -- "$game"; echo "Removed. Your worlds are still in $home/worlds"; exit 0; fi

if [ ! -f "$game/game.conf" ]; then
    if [ ! -t 0 ]; then exec x-terminal-emulator -e "bash '$here/play.sh'"; fi
    echo "Getting Mineclonia, the block game (about 30 MB). This is only needed once."
    mkdir -p "$home/games"; t="$(mktemp -d "$home/games/.dl.XXXXXX")"
    if curl -fL --retry 3 -o "$t/g.zip" "$URL" && unzip -q "$t/g.zip" -d "$t/x" && c="$(find "$t/x" -maxdepth 2 -name game.conf | head -1)" && [ -n "$c" ]; then
        rm -rf "$game"; mv "$(dirname "$c")" "$game" && touch "$game/.from-portal"
    fi
    rm -rf "$t"
    if [ ! -f "$game/game.conf" ]; then
        echo; echo "The automatic download didn't work. You can still get it inside Luanti: open the Content tab,"
        read -r -p "browse online content, and install Mineclonia. Press Enter to open Luanti. " _
        exec luanti
    fi
    # (the menu opens on Mineclonia the first time)
    grep -qs '^menu_last_game' "$home/minetest.conf" || echo "menu_last_game = mineclonia" >> "$home/minetest.conf"
    echo; echo "Ready. Press New to make a world, then Play Game."; sleep 3
fi
exec luanti "$@"
