#!/usr/bin/env bash
# Unreal Tournament (1999, GOTY) installer for Raspberry Pi 5 / 500.
#
#   bash setup.sh                    install
#   bash setup.sh --from-portal      install; the Pi Installer Portal did the packages and icons
#   bash setup.sh --uninstall [--yes]  remove the game (keeps your settings)
#
# It installs the packages needed, runs OldUnreal's own installer (which
# downloads the game and the native ARM64 patch), then applies Pi-friendly
# graphics settings and adds a menu entry and desktop icon.
# Do not run it with sudo; it asks for your password when it needs it.
set -euo pipefail

INSTALLER_URL="https://raw.githubusercontent.com/OldUnreal/FullGameInstallers/master/Linux/install-ut99.sh"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
GAME_DIR="$DATA_HOME/OldUnreal/UnrealTournament"
LAUNCHER="$HOME/.local/bin/ut99"
MENU_ENTRY="$DATA_HOME/applications/ut99-pi.desktop"
DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
DESKTOP_ICON="$DESKTOP_DIR/ut99-pi.desktop"
NEED_MB=2500

say()  { printf '\n\033[1;32m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mNote:\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31mStopped:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -ne 0 ] || die "run this as your normal user, without sudo."

if [ "${1:-}" = "--uninstall" ]; then
  [ -d "$GAME_DIR" ] || warn "no game folder at $GAME_DIR"
  if [ "${2:-}" != "--yes" ]; then
    read -r -p "Delete $GAME_DIR and its shortcuts? [y/N] " a
    [[ "$a" =~ ^[Yy]$ ]] || die "nothing was removed."
  fi
  rm -rf -- "$GAME_DIR"
  rm -f -- "$LAUNCHER" "$MENU_ENTRY" "$DESKTOP_ICON"
  say "Removed. Your settings are still in ~/.utpg"
  exit 0
fi
PORTAL=0
if [ "${1:-}" = "--from-portal" ]; then PORTAL=1; shift; fi
[ $# -eq 0 ] || die "unknown option: $1"

# ---------- checks ----------
[ "$(uname -m)" = "aarch64" ] || die "this needs a 64-bit (aarch64) system; yours reports $(uname -m)."
[ "$(getconf LONG_BIT)" = "64" ] || die "this is 32-bit Raspberry Pi OS. Use the 64-bit version."
command -v apt-get >/dev/null || die "this expects Raspberry Pi OS or another Debian-based system."

MODEL="$(tr -d '\0' 2>/dev/null </proc/device-tree/model || true)"
echo "Machine: ${MODEL:-unknown}"
case "$MODEL" in
  *"Raspberry Pi 5"*) ;;
  *) warn "this was tuned for the Pi 5 / 500. It may be slow on this machine." ;;
esac

GLIBC="$(getconf GNU_LIBC_VERSION | awk '{print $2}')"
dpkg --compare-versions "$GLIBC" ge 2.34 ||
  die "your OS is too old (glibc $GLIBC, needs 2.34). Use Raspberry Pi OS Bookworm or newer."

mkdir -p "$DATA_HOME"
FREE_MB="$(df -Pm "$DATA_HOME" | awk 'NR==2{print $4}')"
if [ ! -d "$GAME_DIR" ] && [ "$FREE_MB" -lt "$NEED_MB" ]; then
  die "only ${FREE_MB} MB free; please free up about ${NEED_MB} MB first."
fi

# ---------- packages ----------
if [ "$PORTAL" = 0 ]; then
  say "Installing packages"
  sudo apt-get update
  sudo apt-get install -y curl jq tar p7zip-full libsdl2-2.0-0 libopenal1 libgl1 libgl1-mesa-dri
fi

# ---------- game ----------
find_binary() {
  local f
  for f in "$GAME_DIR/System/ut-bin-arm64" "$GAME_DIR/SystemARM64/ut-bin-arm64"; do
    if [ -f "$f" ]; then echo "$f"; return 0; fi
  done
  return 1
}

if find_binary >/dev/null; then
  say "The game is already installed; refreshing settings and shortcuts only"
else
  say "Running OldUnreal's installer (about 700 MB to download)"
  echo "It will ask you to agree to Epic's Terms of Service."
  TMP="$(mktemp -d)"
  trap 'rm -rf -- "$TMP"' EXIT
  curl -fL --retry 3 -o "$TMP/install-ut99.sh" "$INSTALLER_URL"
  bash "$TMP/install-ut99.sh" --destination "$GAME_DIR" --ui-mode none \
    --application-entry skip --desktop-shortcut skip
  find_binary >/dev/null || die "the installer finished but the ARM64 game file is missing."
fi

# ---------- launcher ----------
say "Adding the launcher and Pi settings"
mkdir -p "$(dirname "$LAUNCHER")" "$(dirname "$MENU_ENTRY")"
{
  echo '#!/usr/bin/env bash'
  printf 'GAME_DIR=%q\n' "$GAME_DIR"
  cat <<'LAUNCH'
# ut99                     play
# ut99 --res 1280x720      change the resolution
# ut99 --renderer gles     use the OpenGL ES renderer (try this if the picture is wrong)
# ut99 --renderer opengl   go back to the default renderer
# ut99 --windowed on|off   play in a window or full screen
# ut99 --log               show the last game log
set -euo pipefail
SYS=""
for d in "$GAME_DIR/System" "$GAME_DIR/SystemARM64"; do
  if [ -f "$d/ut-bin-arm64" ]; then SYS="$d"; break; fi
done
[ -n "$SYS" ] || { echo "Game not found in $GAME_DIR" >&2; exit 1; }
USER_INI="$HOME/.utpg/System/UnrealTournament.ini"

# set_ini SECTION KEY VALUE: changes the defaults and, if present, your saved settings
set_ini() {
  local f t
  for f in "$SYS/Default.ini" "$USER_INI"; do
    [ -f "$f" ] || continue
    [ -f "$f.before-pi" ] || cp -p -- "$f" "$f.before-pi"
    t="$(mktemp)"
    awk -v sec="[$1]" -v key="$2" -v val="$3" '
      function flush() { if (inside && !done) { print key "=" val eol; done = 1 } }
      {
        eol = ""; line = $0
        if (sub(/\r$/, "", line)) eol = "\r"
        if (line ~ /^\[/) { flush(); inside = (tolower(line) == tolower(sec)); if (inside) seen = 1 }
        else if (inside && line == "") flush()
        else if (inside && tolower(substr(line, 1, length(key) + 1)) == tolower(key "=")) {
          if (!done) { print key "=" val eol; done = 1 }
          next
        }
        print
      }
      END { flush(); if (!seen) { print ""; print sec; print key "=" val } }
    ' "$f" >"$t"
    cat "$t" >"$f"
    rm -f -- "$t"
  done
}
set_res() {
  [[ "$1" =~ ^([0-9]{3,4})x([0-9]{3,4})$ ]] || { echo "Use a size like 1280x720" >&2; exit 1; }
  local k
  for k in Windowed Fullscreen; do
    set_ini SDLDrv.SDLClient "${k}ViewportX" "${BASH_REMATCH[1]}"
    set_ini SDLDrv.SDLClient "${k}ViewportY" "${BASH_REMATCH[2]}"
  done
}
set_renderer() {
  local r k
  case "$1" in
    opengl) r=OpenGLDrv.OpenGLRenderDevice ;;
    gles) r=XOpenGLDrv.XOpenGLRenderDevice
          set_ini XOpenGLDrv.XOpenGLRenderDevice OpenGLVersion ES ;;
    *) echo "Renderer must be opengl or gles" >&2; exit 1 ;;
  esac
  for k in GameRenderDevice WindowedRenderDevice RenderDevice; do set_ini Engine.Engine "$k" "$r"; done
}

case "${1:-}" in
  --res) set_res "${2:-}"; echo "Resolution set to $2" ;;
  --renderer) set_renderer "${2:-}"; echo "Renderer set to $2" ;;
  --windowed)
    case "${2:-}" in
      on) set_ini SDLDrv.SDLClient StartupFullscreen False ;;
      off) set_ini SDLDrv.SDLClient StartupFullscreen True ;;
      *) echo "Use: ut99 --windowed on|off" >&2; exit 1 ;;
    esac
    echo "Windowed mode: $2" ;;
  --pi-defaults)
    set_res 1280x720
    set_renderer opengl
    set_ini OpenGLDrv.OpenGLRenderDevice UseAA False
    set_ini OpenGLDrv.OpenGLRenderDevice MaxAnisotropy 4
    set_ini XOpenGLDrv.XOpenGLRenderDevice UseAA False ;;
  --log)
    L="$(find "$HOME/.utpg" "$SYS" -maxdepth 2 -name 'UnrealTournament.log' -printf '%T@ %p\n' 2>/dev/null | sort -rn | head -n1 | cut -d' ' -f2-)"
    [ -n "$L" ] || { echo "No log yet" >&2; exit 1; }
    echo "$L"; tail -n 80 -- "$L" ;;
  -h|--help) sed -n '3,8p' "$0" | sed 's/^# //' ;;
  *) cd -- "$SYS"; exec ./ut-bin-arm64 "$@" ;;
esac
LAUNCH
} >"$LAUNCHER"
chmod +x "$LAUNCHER"

# Only on a fresh install, so running this again never undoes your own changes.
if [ ! -f "$GAME_DIR/.pi-settings-applied" ]; then
  "$LAUNCHER" --pi-defaults
  touch "$GAME_DIR/.pi-settings-applied"
fi

if [ "$PORTAL" = 1 ]; then
  say "Done. Next time, the icon goes straight to the game."
  exit 0
fi

cat >"$MENU_ENTRY" <<EOF
[Desktop Entry]
Type=Application
Name=Unreal Tournament
Comment=Unreal Tournament GOTY (OldUnreal, ARM64)
Exec="$LAUNCHER" %u
Icon=$GAME_DIR/Help/Unreal.ico
Terminal=false
Categories=Game;
MimeType=x-scheme-handler/unreal;
EOF
if [ -d "$DESKTOP_DIR" ]; then
  cp -- "$MENU_ENTRY" "$DESKTOP_ICON"
  chmod +x "$DESKTOP_ICON"
fi

say "Done. Start Unreal Tournament from the Games menu or the desktop icon."
echo "If the picture looks wrong or it won't start:"
echo "  $LAUNCHER --renderer gles"
echo "To see what went wrong:"
echo "  $LAUNCHER --log"
