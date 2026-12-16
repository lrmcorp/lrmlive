# Deploy ke VPS bersama

lrmlive jalan di VPS yang sama dengan int.hasseedev.com, LRMagent (agent.hasseedev.com) dan ARAH (arah.hasseedev.com):
Tencent Lighthouse `43.152.240.47`, di belakang Caddy milik lrmcorp/ln. Caranya sama dengan ARAH.

Alamat:
- `https://live.hasseedev.com`, setelah record DNS-nya dibuat (langkah 2).
- `https://live.43.152.240.47.sslip.io`, langsung jalan tanpa record DNS. Nama ini selalu mengarah ke IP VPS lewat layanan sslip.io.

## 1. Pasang sekali di VPS

Buka Tencent Lighthouse, instance VPS, **Login** (OrcaTerm), lalu jalankan sebagai root:

```bash
sudo -i
curl -fsSL https://raw.githubusercontent.com/lrmcorp/lrmlive/main/deploy/install.sh | bash
```

Skrip ini (`deploy/install.sh`, lalu `deploy/server-deploy.sh`):

1. meng-clone repo ke `/home/ubuntu/lrmlive`,
2. membuat secret yang belum ada secara acak di server (kunci enkripsi token, session, password database, password admin),
3. membangun dan menyalakan container `db` dan `app`, lalu menunggu sampai sehat,
4. menambah situs `live.hasseedev.com` dan `live.43.152.240.47.sslip.io` ke Caddyfile, mengecek file itu, lalu me-restart Caddy
   (situs lain putus sekitar 5 detik),
5. mengecek alamat dari dalam server dan dari luar,
6. memasang timer `lrmlive-update`: tiap 5 menit, commit baru di `main` langsung di-deploy, dan kembali ke versi lama kalau gagal,
7. menampilkan alamat dan **password admin awal** di akhir laporan.

Password admin awal tersimpan di `/home/ubuntu/lrmlive/deploy/secrets/admin_password_initial`. Hanya user `ubuntu` yang bisa membacanya.
Skrip aman dijalankan ulang.

Setelah ini tidak perlu SSH lagi: merge ke `main` sudah cukup untuk deploy.

## 2. DNS untuk live.hasseedev.com

Di Cloudflare, zona `hasseedev.com`: tambah record **A** `live` ke `43.152.240.47`, mode **DNS only** (awan abu-abu), tanpa AAAA.
Sama seperti `arah` dan `agent`. Caddy menerbitkan sertifikatnya sendiri dalam beberapa menit setelah DNS aktif.

## 3. Pengaturan aplikasi (bukan rahasia)

Edit `/home/ubuntu/lrmlive/deploy/.env` di VPS, isinya baris `NAMA=nilai`:

```
SHOPEE_PARTNER_ID=1234567
SHOPEE_SHOP_ID=7654321
SHOPEE_BASE_URL=https://openplatform.sandbox.test-stable.shopee.sg
SHOPEE_REDIRECT_URL=https://live.hasseedev.com/shopee/callback
LLM_MODEL=claude-opus-5-5
LIVE_TITLE=Live Host AI
```

Lalu jalankan `bash ~/lrmlive/deploy/vps-up.sh` sebagai `ubuntu`.

- Ganti `SHOPEE_BASE_URL` ke `https://partner.shopeemobile.com` dan partner_id ke Live Partner_id setelah app Shopee disetujui Go Live.
- Jangan isi `ALLOW_MAIN_SHOP` sebelum izin live AI dari Shopee keluar (aturan 6).
- Kalau `SHOPEE_PARTNER_ID` kosong, dashboard tetap jalan, hanya sinkron produk yang belum aktif.

## 4. Kunci API (rahasia)

Tulis langsung di VPS sebagai `ubuntu`, satu kunci per file, lalu jalankan `bash ~/lrmlive/deploy/vps-up.sh`:

```bash
cd ~/lrmlive/deploy/secrets
umask 077
read -rs -p "Claude API key: " k && printf '%s' "$k" > anthropic_api_key; echo
read -rs -p "Shopee partner_key: " k && printf '%s' "$k" > shopee_partner_key; echo
```

`read -s` tidak menampilkan apa yang diketik, dan kuncinya tidak masuk riwayat shell.

## 5. Shopee Console

Daftarkan `live.hasseedev.com` sebagai Redirect URL Domain.
Belum ada halaman callback di aplikasi, jadi browser akan menampilkan "Not Found" setelah seller mengizinkan. Itu wajar.
Salin nilai `code` dari alamat di browser, lalu dalam 10 menit jalankan di VPS (folder `~/lrmlive`):
`sudo docker compose -f deploy/docker-compose.yml run --rm --no-deps app shopee-auth KODE`.
Pastikan `shop_id` di alamat itu sama dengan `SHOPEE_SHOP_ID`.

## Deploy dari GitHub Actions (opsional)

Timer di VPS sudah cukup. Workflow `.github/workflows/deploy.yml` hanya menambah deploy langsung saat merge, plus cara mengisi
kunci lewat GitHub Secrets. Workflow ini jalan kalau repo punya secret `VPS_SSH_KEY` (kunci SSH yang sama dengan ARAH dan LRMagent);
tanpa secret itu langkah deploy dilewati, test tetap jalan.

| Secret | Isi |
|---|---|
| `VPS_SSH_KEY` | kunci privat SSH untuk `ubuntu@43.152.240.47` |
| `CLAUDE_API_KEY` | API key Claude |
| `SHOPEE_PARTNER_KEY` | partner_key Shopee (Test Key dulu, Live Key setelah Go Live) |
| `LRMLIVE_ADMIN_PASSWORD_HASH` | opsional, hasil `python -m livehost.main hash-password`, untuk mengganti password admin |
| `TIKTOK_APP_KEY`, `TIKTOK_APP_SECRET`, `TIKTOK_SERVICE_ID` | belum dipakai kode; disiapkan untuk modul integrasi |

Variable `LRMLIVE_APP_ENV` (isi seperti langkah 3) menimpa `deploy/.env`. Variable `VPS_DEPLOY_ENABLED=false` menahan deploy.
Secret yang kosong dilewati, jadi file di server tetap dipakai.
Jangan isi `LRMLIVE_DB_PASSWORD` atau `LRMLIVE_TOKEN_ENC_KEY` setelah deploy pertama: database dan token toko sudah memakai nilai yang dibuat di server.

## Yang jalan di VPS

- `db` (Postgres 16) dan `app` dalam mode siaga (`python -m livehost.main serve`): dashboard, sinkron produk, mesin balas komentar.
  Live baru dimulai dari dashboard.
- Avatar (`livetalking`) dan relay video ada di profil `avatar` dan tidak ikut jalan, karena VPS ini tidak punya GPU.
- Data aplikasi di volume Docker `lrmlive_appdata`, database di `lrmlive_pgdata`. Keduanya tidak terhapus saat deploy ulang.
- Log update otomatis: `journalctl -u lrmlive-update -n 30`.

## Cek lokal sebelum commit (opsional)

```bash
gitleaks protect --staged --redact   # tolak kunci di file yang akan di-commit
```
