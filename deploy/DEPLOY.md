# Deploy otomatis ke VPS bersama

lrmlive jalan di VPS yang sama dengan int.hasseedev.com, LRMagent (agent.hasseedev.com) dan ARAH (arah.hasseedev.com):
Tencent Lighthouse `ubuntu@43.152.240.47`. Polanya sama dengan ARAH.

Setiap push ke `main` (atau Actions, "Deploy lrmlive to the VPS", Run workflow), `.github/workflows/deploy.yml`:

1. menjalankan test dan mengecek `docker-compose.yml`,
2. mengirim commit yang persis itu ke `~/lrmlive` di VPS dengan rsync (tanpa `.git`, `data/`, `.env`, `deploy/secrets/`),
3. menulis setiap secret sebagai file di `~/lrmlive/deploy/secrets/` (izin 600, dikirim lewat stdin SSH),
4. menulis `~/lrmlive/deploy/.env` dari variable `LRMLIVE_APP_ENV`,
5. menjalankan `docker compose -f deploy/docker-compose.yml up -d --build`, lalu menunggu container `app` sehat,
6. mengecek `https://live.hasseedev.com/api/me` dari luar.

Container `app` tidak membuka port ke internet. Ia bergabung ke network Docker `lnint-edge` dengan nama `lrmlive`,
dan Caddy milik lrmcorp/ln yang meneruskan HTTPS ke `lrmlive:8080`.

Nilai rahasia hanya ada di GitHub Secrets dan di VPS. Tidak ada yang masuk repo, log workflow, atau chat.
Workflow `.github/workflows/secret-scan.yml` memindai setiap push dan pull request dengan gitleaks, dan gagal kalau ada kunci yang ikut ter-commit.

Deploy hanya jalan kalau variable `VPS_DEPLOY_ENABLED` berisi `true`. Sebelum itu, workflow hanya menjalankan test.

## 1. DNS

Di Cloudflare, zona `hasseedev.com`: tambah record **A** `live` ke `43.152.240.47`, mode **DNS only** (awan abu-abu), tanpa AAAA.
Sama seperti `arah` dan `agent`.

## 2. Rute Caddy di lrmcorp/ln

Tambah blok ini di `deploy/Caddyfile.domain` repo lrmcorp/ln, lalu deploy ln:

```
live.hasseedev.com {
	encode zstd gzip
	reverse_proxy lrmlive:8080
}
```

Selama container lrmlive belum jalan, Caddy membalas 502 untuk domain ini. Situs lain tidak terpengaruh.

## 3. Environment "production" di GitHub

Repo lrmlive, Settings, Environments, New environment, nama `production`.
Centang **Required reviewers** dan isi nama Anda, supaya setiap deploy menunggu persetujuan. Batasi **Deployment branches** ke `main`.

## 4. Secret di environment "production"

| Secret | Isi | Wajib |
|---|---|---|
| `VPS_SSH_KEY` | kunci privat SSH yang sama dengan yang dipakai ARAH dan LRMagent untuk `ubuntu@43.152.240.47` | ya |
| `LRMLIVE_TOKEN_ENC_KEY` | hasil `python -m livehost.main gen-key` | ya |
| `LRMLIVE_ADMIN_PASSWORD_HASH` | hasil `python -m livehost.main hash-password` | ya |
| `LRMLIVE_SESSION_SECRET` | hasil `python -c "import secrets;print(secrets.token_hex(32))"` | ya |
| `LRMLIVE_DB_PASSWORD` | hasil `python -c "import secrets;print(secrets.token_urlsafe(24))"` | ya |
| `CLAUDE_API_KEY` | API key Claude (nama sama dengan di LRMagent) | untuk AI menjawab |
| `SHOPEE_PARTNER_KEY` | partner_key dari Shopee Open Platform (Test Key dulu, Live Key setelah Go Live) | untuk Shopee |
| `TIKTOK_APP_KEY`, `TIKTOK_APP_SECRET`, `TIKTOK_SERVICE_ID` | dari TikTok Shop Partner Center | belum dipakai kode; disiapkan untuk modul integrasi |

Jalankan perintah `python -m livehost.main ...` di komputer Anda sendiri, lalu tempel hasilnya ke GitHub.

Secret yang kosong dilewati, jadi file lama di VPS tetap dipakai. Kalau salah satu dari empat secret `LRMLIVE_*` belum pernah ada, deploy berhenti dengan pesan nama file yang kurang.
Kalau `LRMLIVE_DB_PASSWORD` diganti setelah database dibuat, password di Postgres harus diganti juga.

## 5. Variable

Settings, Environments, production, **Environment variables**:

| Variable | Isi |
|---|---|
| `VPS_DEPLOY_ENABLED` | `true` (isi paling akhir, setelah DNS, Caddy dan secret siap) |
| `LRMLIVE_DOMAIN` | opsional, default `live.hasseedev.com` |
| `LRMLIVE_APP_ENV` | baris `NAMA=nilai` yang bukan rahasia, contoh di bawah |

```
SHOPEE_PARTNER_ID=1234567
SHOPEE_SHOP_ID=7654321
SHOPEE_BASE_URL=https://openplatform.sandbox.test-stable.shopee.sg
SHOPEE_REDIRECT_URL=https://live.hasseedev.com/shopee/callback
LLM_MODEL=claude-opus-5-5
LIVE_TITLE=Live Host AI
```

Daftarkan domain `live.hasseedev.com` sebagai Redirect URL Domain di Shopee Console.
Belum ada halaman callback di aplikasi, jadi browser akan menampilkan "Not Found" setelah seller mengizinkan. Itu wajar.
Salin nilai `code` dari alamat di browser, lalu dalam 10 menit jalankan di VPS (folder `~/lrmlive`):
`sudo docker compose -f deploy/docker-compose.yml run --rm --no-deps app shopee-auth KODE`.
Pastikan `shop_id` di alamat itu sama dengan `SHOPEE_SHOP_ID`.
Ganti `SHOPEE_BASE_URL` ke `https://partner.shopeemobile.com` dan partner_id ke Live Partner_id setelah app Shopee disetujui Go Live.
Jangan isi `ALLOW_MAIN_SHOP` sebelum izin live AI dari Shopee keluar (aturan 6).

Kalau `SHOPEE_PARTNER_ID` kosong, aplikasi tetap jalan (dashboard bisa dibuka), hanya sinkron produk yang belum aktif.

## Yang jalan di VPS

- `db` (Postgres 16) dan `app` (dashboard, sinkron produk, mesin balas komentar) dalam mode siaga: `python -m livehost.main serve`.
  Live baru dimulai dari dashboard.
- Avatar (`livetalking`) dan relay video ada di profil `avatar` dan tidak ikut jalan, karena VPS ini tidak punya GPU.
  Avatar nanti jalan di server GPU terpisah.
- Data aplikasi (token toko terenkripsi, log) di volume Docker `lrmlive_appdata`, database di `lrmlive_pgdata`.
  Keduanya tidak terhapus saat deploy ulang.

## Cek lokal sebelum commit (opsional)

```bash
gitleaks protect --staged --redact   # tolak kunci di file yang akan di-commit
```
