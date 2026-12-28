#!/usr/bin/env bash
# Menyalakan lrmlive di VPS bersama, dari folder ~/lrmlive. Dipanggil oleh server-deploy.sh
# dan vps-auto-update.sh, sebagai user pemilik folder (biasanya ubuntu).
#
# Secret yang belum ada dibuat acak di sini, di server, dan tidak pernah keluar dari server.
# Password admin awal disimpan di deploy/secrets/admin_password_initial (izin 600);
# baca lewat terminal VPS, lalu ganti dengan secret LRMLIVE_ADMIN_PASSWORD_HASH kalau mau.
set -euo pipefail
cd "$(dirname "$0")/.."
# Workflow deploy dan timer update otomatis bisa jalan bersamaan; yang kedua menunggu.
exec 9>.git/lrmlive-deploy.lock  # di repo milik user deploy, bukan /tmp yang bisa ditebak
flock 9

umask 077
mkdir -p deploy/secrets
chmod 700 deploy/secrets
cd deploy/secrets

gen() { python3 -c "import secrets,base64,sys; print($1, end='')"; }
[ -s token_enc_key ] || { gen "base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()" > token_enc_key; echo "dibuat: token_enc_key"; }
[ -s session_secret ] || { gen "secrets.token_hex(32)" > session_secret; echo "dibuat: session_secret"; }
[ -s db_password ] || { gen "secrets.token_urlsafe(24)" > db_password; echo "dibuat: db_password"; }
if [ ! -s admin_password_hash ]; then
  python3 - <<'EOF'
import hashlib, secrets
pw = secrets.token_urlsafe(12)
salt = secrets.token_bytes(16)
dk = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1)
open("admin_password_initial", "w").write(pw + "\n")
open("admin_password_hash", "w").write(f"scrypt${salt.hex()}${dk.hex()}")
EOF
  echo "dibuat: admin_password_hash (password awal di deploy/secrets/admin_password_initial)"
fi
touch shopee_partner_key shopee_push_partner_key anthropic_api_key tiktok_app_key tiktok_app_secret tiktok_service_id tiktok_stream_url tiktok_stream_key elevenlabs_api_key
cd ../..
[ -f deploy/.env ] || : > deploy/.env

DC="sudo -n docker compose -f deploy/docker-compose.yml"
sudo -n docker network inspect lnint-edge >/dev/null 2>&1 || sudo -n docker network create lnint-edge >/dev/null
$DC up -d --build --remove-orphans

state=starting
for _ in $(seq 1 40); do
  state=$(sudo -n docker inspect --format '{{.State.Health.Status}}' "$($DC ps -q app)" 2>/dev/null || echo missing)
  [ "$state" = healthy ] && break
  sleep 3
done
echo "container health: $state"
if [ "$state" != healthy ]; then
  $DC logs --tail 60 app
  exit 1
fi
sudo -n docker image prune -f >/dev/null
