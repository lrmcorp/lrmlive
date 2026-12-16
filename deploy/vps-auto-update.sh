#!/usr/bin/env bash
# Deploy origin/main kalau sudah berubah, dan kembali ke commit sebelumnya kalau versi baru tidak sehat.
# Dijalankan timer lrmlive-update (lihat deploy/install-auto-update.sh) dan oleh workflow deploy.
set -euo pipefail
cd "$(dirname "$0")/.."

git fetch --quiet origin main
OLD="$(git rev-parse HEAD)"
NEW="$(git rev-parse origin/main)"
[ "$OLD" = "$NEW" ] && [ "${1:-}" != "--force" ] && exit 0

echo "Update lrmlive $OLD -> $NEW"
# Hanya fast-forward: perubahan manual di server menghentikan update, tidak ditimpa.
git merge --ff-only --quiet origin/main
if bash deploy/vps-up.sh; then
  echo "Versi $NEW sudah jalan."
else
  echo "Versi baru tidak sehat; kembali ke $OLD." >&2
  git reset --hard --quiet "$OLD"
  bash deploy/vps-up.sh && echo "Kembali di $OLD." || echo "Versi lama juga tidak mau jalan. Lihat: sudo docker compose -f deploy/docker-compose.yml logs app" >&2
  exit 1
fi
