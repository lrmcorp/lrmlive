#!/usr/bin/env bash
# Pasang timer systemd yang menjalankan deploy/vps-auto-update.sh tiap 5 menit. Jalankan sekali sebagai root.
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
OWNER="$(stat -c %U "$DIR")"
[ "$(id -u)" -eq 0 ] || { echo "Jalankan sebagai root." >&2; exit 1; }
[ -d "$DIR/.git" ] || { echo "$DIR bukan checkout git; update otomatis butuh checkout." >&2; exit 1; }

cat > /etc/systemd/system/lrmlive-update.service <<UNIT
[Unit]
Description=Deploy lrmlive when origin/main changes
After=network-online.target docker.service

[Service]
Type=oneshot
User=$OWNER
WorkingDirectory=$DIR
ExecStart=/usr/bin/env bash $DIR/deploy/vps-auto-update.sh
UNIT
cat > /etc/systemd/system/lrmlive-update.timer <<UNIT
[Unit]
Description=Check for lrmlive updates every 5 minutes

[Timer]
OnBootSec=4min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now lrmlive-update.timer
echo "Update otomatis aktif. Log: journalctl -u lrmlive-update -n 30"
