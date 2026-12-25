#!/usr/bin/env bash
# Deploy origin/main kalau sudah berubah, dan kembali ke commit sebelumnya kalau versi baru tidak sehat.
# Dijalankan timer lrmlive-update (lihat deploy/install-auto-update.sh) dan oleh workflow deploy.
set -euo pipefail
cd "$(dirname "$0")/.."

git fetch --quiet origin main
OLD="$(git rev-parse HEAD)"
NEW="$(git rev-parse origin/main)"
[ "$OLD" = "$NEW" ] && [ "${1:-}" != "--force" ] && exit 0
# Versi yang sudah terbukti gagal tidak dicoba ulang tiap 5 menit (setiap percobaan mematikan app sebentar).
if [ "$NEW" = "$(cat .git/lrmlive-bad-sha 2>/dev/null || true)" ] && [ "${1:-}" != "--force" ]; then
  exit 0
fi

echo "Update lrmlive $OLD -> $NEW"
# Hanya fast-forward: perubahan manual di server menghentikan update, tidak ditimpa.
git rev-parse HEAD > .git/lrmlive-prev
git merge --ff-only --quiet origin/main
if bash deploy/vps-up.sh; then
  echo "Versi $NEW sudah jalan."
else
  echo "Versi baru tidak sehat; kembali ke $OLD. Versi $NEW tidak dicoba lagi sampai ada commit baru." >&2
  echo "$NEW" > .git/lrmlive-bad-sha
  git reset --hard --quiet "$OLD"
  bash deploy/vps-up.sh && echo "Kembali di $OLD." || echo "Versi lama juga tidak mau jalan. Lihat: sudo docker compose -f deploy/docker-compose.yml logs app" >&2
  exit 1
fi
