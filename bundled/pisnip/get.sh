#!/bin/bash
# PiSnip: one-line install (or update) straight from GitHub. In a Terminal on the Pi:
#   curl -fsSL https://raw.githubusercontent.com/CharlesPhillips3/pisnip/main/get.sh | bash
# Run it as yourself (not with sudo); it asks for your password once, for the packages.
# Everything is inside main() so bash reads the whole script before running any of it.
main() {
    set -e
    local repo="CharlesPhillips3/pisnip" tmp web now diff
    if [ "$(id -u)" -eq 0 ]; then
        echo "Run this as your normal user, without sudo (PiSnip installs into your home folder):"
        echo "  curl -fsSL https://raw.githubusercontent.com/$repo/main/get.sh | bash"
        exit 1
    fi
    # A Pi has no clock battery. If its date is far off, https downloads fail, so check it first
    # against a web server's clock (plain http on purpose, since https can't work until the date is right).
    web=$(curl -fsI --max-time 10 http://deb.debian.org/debian/ 2>/dev/null | tr -d '\r' | sed -n 's/^[Dd]ate: *//p' | head -1)
    if web=$(date -d "$web" +%s 2>/dev/null); then
        now=$(date +%s); diff=$(( web - now )); diff=${diff#-}
        if [ "$diff" -gt 300 ]; then
            echo "==> The Pi's clock is wrong ($(date '+%b %d, %Y %I:%M %p')). Fixing it (needs your password)."
            sudo date -s "@$web" >/dev/null && sudo timedatectl set-ntp true >/dev/null 2>&1 || true
        fi
    fi
    tmp=$(mktemp -d /tmp/pisnip-get.XXXXXX)
    trap 'rm -rf "$tmp"' EXIT
    echo "==> Downloading the newest PiSnip from github.com/$repo"
    curl -fsSL --retry 2 --max-time 300 "https://github.com/$repo/archive/HEAD.tar.gz" \
        | tar -xz -C "$tmp" --strip-components=1
    [ -f "$tmp/install.sh" ] || { echo "The download didn't have the installer in it."; exit 1; }
    echo "   Version $(sed -n 's/^VERSION = "\(.*\)"/\1/p' "$tmp/pisnip.py")"
    bash "$tmp/install.sh" < /dev/null
}
main "$@"
