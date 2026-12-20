#!/bin/bash
# NVMe Rescue installer for Raspberry Pi OS.  Run:  bash install.sh     Remove:  bash /opt/nvme-rescue/install.sh --remove
set -e
cd "$(dirname "$(readlink -f "$0")")"
[ "$(id -u)" -ne 0 ] || { echo "Run it as your normal user, without sudo."; exit 1; }
DESK="$(xdg-user-dir DESKTOP 2>/dev/null || true)"; [ -n "$DESK" ] && [ "$DESK" != "$HOME" ] || DESK="$HOME/Desktop"
APP=/opt/nvme-rescue

if [ "$1" = "--remove" ]; then
  sudo rm -rf /opt/nvme-rescue /usr/share/applications/nvme-rescue.desktop /usr/share/icons/hicolor/256x256/apps/nvme-rescue.png
  rm -f "$DESK/nvme-rescue.desktop" "$DESK/Pi Tools/NVMe Rescue.desktop"
  echo "NVMe Rescue was removed. Rescued files and repair undo files were left alone."; exit 0
fi

need=()
for p in python3-tk testdisk gddrescue smartmontools dosfstools exfatprogs ntfs-3g rsync pciutils e2fsprogs fdisk; do
  dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q "install ok installed" || need+=("$p")
done
if [ ${#need[@]} -gt 0 ]; then
  echo "Installing the recovery tools: ${need[*]}"
  sudo apt-get -o DPkg::Lock::Timeout=600 update -qq || echo "(Couldn't refresh the package list, carrying on.)"
  sudo DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=600 install -y --no-install-recommends "${need[@]}"
fi

# Owned by root, because the engine runs as root and nobody else should be able to change it.
sudo install -d -o root -g root -m 755 "$APP" /usr/share/icons/hicolor/256x256/apps
for f in nvme_rescue.py nvme_rescue_helper.py install.sh; do
  [ "$PWD/$f" -ef "$APP/$f" ] || sudo install -o root -g root -m 755 "$f" "$APP/"
done
for f in nvme-rescue.png nvme-rescue-48.png nvme-rescue.desktop; do
  [ "$PWD/$f" -ef "$APP/$f" ] || sudo install -o root -g root -m 644 "$f" "$APP/"
done
sudo install -o root -g root -m 644 nvme-rescue.png /usr/share/icons/hicolor/256x256/apps/
sudo install -o root -g root -m 644 nvme-rescue.desktop /usr/share/applications/
[ -d "$DESK" ] && install -m 755 nvme-rescue.desktop "$DESK/"
echo "NVMe Rescue is installed."
