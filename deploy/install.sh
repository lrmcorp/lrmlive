#!/usr/bin/env bash
# Pasang lrmlive di VPS bersama dengan satu perintah, sebagai root (Tencent Lighthouse, OrcaTerm atau "Run commands"):
#   curl -fsSL https://raw.githubusercontent.com/lrmcorp/lrmlive/main/deploy/install.sh | bash
# Aman dijalankan ulang.
set -euo pipefail
OWNER="${LRMLIVE_OWNER:-ubuntu}"
DIR="$(getent passwd "$OWNER" | cut -d: -f6)/lrmlive"
[ "$(id -u)" -eq 0 ] || { echo "Jalankan sebagai root." >&2; exit 1; }
if [ -d "$DIR/.git" ]; then
  sudo -u "$OWNER" git -C "$DIR" fetch -q origin main
  sudo -u "$OWNER" git -C "$DIR" merge -q --ff-only origin/main
elif [ -e "$DIR" ]; then
  mv "$DIR" "$DIR.lama.$(date +%s)"
  echo "Folder lama dipindah ke $DIR.lama.*"
  sudo -u "$OWNER" git clone -q https://github.com/lrmcorp/lrmlive.git "$DIR"
else
  sudo -u "$OWNER" git clone -q https://github.com/lrmcorp/lrmlive.git "$DIR"
fi
exec bash "$DIR/deploy/server-deploy.sh"
