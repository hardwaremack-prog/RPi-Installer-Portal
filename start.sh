#!/bin/bash
# Opens the portal (used by the Desktop icons). Gets the newest app list first.
cd "$(dirname "$(readlink -f "$0")")" || exit 1
echo "Checking for new games and apps..."
python3 portal.py --self-update
python3 portal.py "$@" || read -r -p "Press Enter to close. " _
