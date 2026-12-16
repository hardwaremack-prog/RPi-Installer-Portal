#!/bin/bash
# Raspberry Pi Installer Portal - one line to start. In a Terminal on the Pi:
#   curl -fsSL https://raw.githubusercontent.com/hardwaremack-prog/RPi-Installer-Portal/main/get.sh | bash
# Everything is inside main() so bash reads the whole script before running any of it.
main() {
    set -e
    local repo="hardwaremack-prog/RPi-Installer-Portal" dest="$HOME/.local/share/rpi-installer/portal" tmp sha
    if [ "$(id -u)" = 0 ]; then
        echo "Run it as your normal user, without sudo. It asks for your password when it needs it."; exit 1
    fi
    command -v python3 >/dev/null || { echo "Installing Python..."; sudo apt-get update -qq; sudo apt-get install -y python3; }
    tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
    echo "Getting the Raspberry Pi Installer Portal..."
    sha="$(curl -fsSL "https://github.com/$repo/info/refs?service=git-upload-pack" | tr -d '\0' | grep -ao '[0-9a-f]\{40\} HEAD' | head -1 | tail -c 46 | cut -d' ' -f1)"
    curl -fsSL --retry 2 "https://github.com/$repo/archive/${sha:-HEAD}.tar.gz" | tar -xz -C "$tmp" --strip-components=1
    [ -f "$tmp/portal.py" ] || { echo "The download didn't have the portal in it. Try again in a minute."; exit 1; }
    rm -rf "$tmp/screenshots" "$tmp/tests"
    mkdir -p "$dest"
    cp -r "$tmp/." "$dest/"
    printf '{"sha": "%s", "files": []}' "$sha" > "$dest/.installed"
    cd "$dest"
    python3 portal.py --icons
    if [ -t 0 ]; then python3 portal.py "$@"; elif ( : </dev/tty ) 2>/dev/null; then python3 portal.py "$@" </dev/tty
    else echo "Installed. Open Pi Installer Portal from the Desktop."; fi
}
main "$@"
