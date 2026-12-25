#!/usr/bin/env bash
# Deploy lrmlive di VPS bersama, di belakang Caddy milik lrmcorp/ln. Dijalankan sebagai root oleh install.sh.
# Langkah: nyalakan container, tambah situs Caddy, cek dari dalam dan luar, pasang update otomatis.
# Tidak pernah mencetak secret, kecuali password admin awal satu kali di akhir (hanya untuk Anda).
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
DIR="$(pwd)"
OWNER="$(stat -c %U "$DIR")"
DOMAIN="${LRMLIVE_DOMAIN:-live.hasseedev.com}"
FALLBACK="live.43.152.240.47.sslip.io"
CADDY="${LRMLIVE_CADDY_CONTAINER:-ln-demo-caddy-1}"
BLOCK="$DOMAIN, $FALLBACK {
  encode zstd gzip
  reverse_proxy lrmlive:8080
}"

# Benar kalau Caddyfile di stdin punya blok situs yang menyebut $DOMAIN.
serves_domain() {
  awk -v d="$DOMAIN" '
    /^[^[:space:]#].*\{[[:space:]]*$/ {
      line = $0; sub(/\{[[:space:]]*$/, "", line); gsub(/,/, " ", line)
      n = split(line, a, /[[:space:]]+/)
      for (i = 1; i <= n; i++) { h = a[i]; sub(/^https?:\/\//, "", h); sub(/:[0-9]+$/, "", h); if (h == d) found = 1 }
    }
    END { exit !found }'
}

declare -a REPORT=()
ok()   { REPORT+=("OK    $1"); echo "OK    $1"; }
warn() { REPORT+=("WARN  $1"); echo "WARN  $1" >&2; }
fail() { REPORT+=("GAGAL $1"); echo "GAGAL $1" >&2; summary; exit 1; }
step() { printf '\n== %s\n' "$1"; }
summary() {
  printf '\n==================== LAPORAN DEPLOY LRMLIVE ====================\n'
  printf '%s\n' "${REPORT[@]}"
  printf 'revisi: %s\n' "$(sudo -u "$OWNER" git -C "$DIR" rev-parse --short HEAD 2>/dev/null || echo '?')"
  printf '================================================================\n'
}

step "1/6 Pemeriksaan awal"
[ "$(id -u)" -eq 0 ] || fail "jalankan sebagai root"
for c in docker git curl python3; do command -v "$c" >/dev/null || fail "perintah $c tidak ada"; done
sudo -u "$OWNER" sudo -n true 2>/dev/null || fail "user $OWNER butuh sudo tanpa password (dipakai untuk docker)"
docker inspect "$CADDY" >/dev/null 2>&1 || fail "container Caddy $CADDY tidak ada; deploy lrmcorp/ln dulu"
docker network inspect lnint-edge >/dev/null 2>&1 || docker network create lnint-edge >/dev/null
ok "Docker, git, dan Caddy ($CADDY) siap"
resolved="$(getent ahostsv4 "$DOMAIN" | awk '{print $1}' | sort -u | tr '\n' ' ')"
if [ "${resolved% }" = 43.152.240.47 ]; then ok "DNS $DOMAIN -> 43.152.240.47"
else warn "DNS $DOMAIN belum mengarah ke 43.152.240.47 (sekarang: '${resolved:-tidak ada}'). Sementara pakai https://$FALLBACK"; fi

step "2/6 Bangun dan nyalakan container (pertama kali beberapa menit)"
if ! sudo -u "$OWNER" bash deploy/vps-up.sh; then
  prev="$(cat .git/lrmlive-prev 2>/dev/null || true)"
  if [ -n "$prev" ] && [ "$prev" != "$(git rev-parse HEAD)" ]; then
    # Kembali ke versi sebelumnya dan tandai versi ini supaya update otomatis tidak mencobanya lagi.
    sudo -u "$OWNER" sh -c "git rev-parse HEAD > .git/lrmlive-bad-sha"
    sudo -u "$OWNER" git reset --hard --quiet "$prev"
    sudo -u "$OWNER" bash deploy/vps-up.sh && echo "Kembali ke versi $prev." >&2
  fi
  fail "container tidak sehat; log-nya ada di atas"
fi
ok "container lrmlive sehat"

step "3/6 Situs Caddy"
src="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/etc/caddy/Caddyfile"}}{{.Source}}{{end}}{{end}}' "$CADDY")"
[ -n "$src" ] && [ -f "$src" ] || fail "Caddyfile yang dipasang ke $CADDY tidak ditemukan"
# Caddyfile dipakai bersama semua situs: ubahan dicek dulu di salinan, baru ditulis ke file aslinya.
valid() {
  local envs=() log
  log="$(mktemp)"
  while IFS= read -r e; do [ -n "$e" ] && envs+=(-e "$e"); done \
    < <(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$CADDY")
  if docker run --rm "${envs[@]}" -v "$1:/etc/caddy/Caddyfile:ro" caddy:2-alpine \
      caddy adapt --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>"$log"; then
    rm -f "$log"
  else
    cat "$log" >&2; rm -f "$log"; return 1
  fi
}
if ! serves_domain < "$src"; then
  # lrmcorp/ln main membawa blok yang sama, jadi deploy ln berikutnya tidak menghapusnya.
  cand="$(mktemp)"
  cp "$src" "$cand"
  printf '\n# lrmlive (Host AI Live), deployed separately from lrmcorp/lrmlive onto the lnint-edge network.\n%s\n' "$BLOCK" >> "$cand"
  valid "$cand" || { rm -f "$cand"; fail "Blok baru membuat Caddyfile tidak valid; file asli tidak diubah"; }
  cp "$src" "$src.bak.$(date +%s)"
  cat "$cand" > "$src"  # tulis di tempat: file ini di-bind ke container, inode-nya harus tetap
  rm -f "$cand"
  echo "Blok $DOMAIN ditambahkan ke $src (cadangan ada di sebelahnya)."
fi
# Yang dicek adalah konfigurasi yang sedang dipakai Caddy (admin API), bukan isi file: file yang ditambah di tempat
# langsung terlihat di dalam container, padahal Caddy belum memuatnya.
loaded() { docker exec "$CADDY" wget -qO- http://localhost:2019/config/apps/http/servers 2>/dev/null | grep -qF "\"$DOMAIN\""; }
if loaded; then
  ok "Caddy sudah melayani $DOMAIN"
else
  valid "$src" || fail "Caddyfile tidak valid; Caddy TIDAK di-restart"
  docker restart "$CADDY" >/dev/null || fail "Caddy gagal restart"
  for _ in 1 2 3 4 5 6; do sleep 5; loaded && break; done
  loaded || fail "Caddy sudah restart tapi situs $DOMAIN belum termuat"
  ok "Caddy restart dengan situs $DOMAIN dan $FALLBACK"
fi

step "4/6 Pemeriksaan"
docker exec "$CADDY" wget -qO- "http://lrmlive:8080/api/me" 2>/dev/null | grep -q logged_in \
  && ok "Caddy terhubung ke lrmlive:8080" || fail "Caddy tidak bisa menjangkau lrmlive:8080 lewat lnint-edge"
url=""
for host in "$DOMAIN" "$FALLBACK"; do
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 --retry 12 --retry-delay 10 --retry-all-errors "https://$host/api/me" || true)"
  if [ "$code" = 200 ]; then ok "https://$host bisa dibuka (sertifikat valid)"; url="${url:-https://$host}"
  else warn "https://$host menjawab '$code'"; fi
done

step "5/6 Update otomatis"
bash deploy/install-auto-update.sh && ok "tiap 5 menit, commit baru di main langsung di-deploy (kembali ke versi lama kalau gagal)" \
  || warn "update otomatis belum terpasang"

step "6/6 Login"
echo "Buka ${url:-https://$FALLBACK}"
# Workflow GitHub mengisi LRMLIVE_SHOW_PASSWORD=0 supaya password tidak masuk log Actions.
if [ "${LRMLIVE_SHOW_PASSWORD:-1}" = 1 ] && [ -s deploy/secrets/admin_password_initial ]; then
  echo "Password admin awal: $(cat deploy/secrets/admin_password_initial)"
  echo "(tersimpan di $DIR/deploy/secrets/admin_password_initial, hanya bisa dibaca $OWNER)"
fi
summary
