# Deploy otomatis dengan GitHub Secrets

Setiap push ke `main`, workflow `.github/workflows/deploy.yml` menjalankan test, lalu lewat SSH:

1. menarik kode terbaru di server,
2. menulis setiap secret sebagai file di `deploy/secrets/` (izin 600),
3. menulis `deploy/.env` dari variable `APP_ENV`,
4. membangun ulang dan menjalankan container `app`,
5. mengecek dashboard menjawab di `http://127.0.0.1:8080`.

Nilai rahasia hanya ada di GitHub Secrets dan di server. Tidak ada yang masuk repo, log workflow, atau chat.
Workflow `.github/workflows/secret-scan.yml` memindai setiap push dan pull request dengan gitleaks, dan gagal kalau ada kunci yang ikut ter-commit.

## 1. Siapkan server (sekali saja)

Server Linux dengan Docker dan Docker Compose. Untuk avatar butuh GPU NVIDIA (lihat `docker-compose.yml`).

```bash
sudo adduser --disabled-password deploy
sudo usermod -aG docker deploy
sudo -u deploy git clone https://github.com/lrmcorp/lrmlive.git /home/deploy/lrmlive
```

Buat kunci SSH khusus deploy di komputer Anda (bukan di server), lalu pasang kunci publiknya:

```bash
ssh-keygen -t ed25519 -N "" -C "github-actions-lrmlive" -f lrmlive_deploy
# salin isi lrmlive_deploy.pub ke /home/deploy/.ssh/authorized_keys di server
ssh-keyscan -t ed25519 ALAMAT_SERVER        # hasilnya untuk secret DEPLOY_KNOWN_HOSTS
```

Jalankan database dan relay sekali: `docker compose -f deploy/docker-compose.yml up -d db relay`.
Deploy berikutnya hanya membangun ulang `app`.

## 2. Buat environment "production" di GitHub

Repo, Settings, Environments, New environment, beri nama `production`.
Centang **Required reviewers** dan isi nama Anda, supaya setiap deploy menunggu persetujuan.
Batasi **Deployment branches** ke `main`.

## 3. Isi secret di environment "production"

| Secret | Isi | Wajib |
|---|---|---|
| `DEPLOY_HOST` | alamat IP atau domain server | ya |
| `DEPLOY_USER` | `deploy` | ya |
| `DEPLOY_PATH` | `/home/deploy/lrmlive` | ya |
| `DEPLOY_SSH_KEY` | isi file `lrmlive_deploy` (kunci privat) | ya |
| `DEPLOY_KNOWN_HOSTS` | hasil `ssh-keyscan` | ya |
| `SHOPEE_PARTNER_KEY` | partner_key dari Shopee Open Platform (Test Key dulu, Live Key setelah Go Live) | untuk Shopee |
| `TOKEN_ENC_KEY` | hasil `python -m livehost.main gen-key` | ya |
| `ADMIN_PASSWORD_HASH` | hasil `python -m livehost.main hash-password` | ya |
| `SESSION_SECRET` | hasil `python -c "import secrets;print(secrets.token_hex(32))"` | ya |
| `ANTHROPIC_API_KEY` | API key Claude | ya |
| `DB_PASSWORD` | hasil `python -c "import secrets;print(secrets.token_urlsafe(24))"` | ya |
| `TIKTOK_APP_KEY`, `TIKTOK_APP_SECRET`, `TIKTOK_SERVICE_ID` | dari TikTok Shop Partner Center | belum dipakai kode; disiapkan untuk modul integrasi |

Secret yang kosong dilewati, jadi file lama di server tetap dipakai.
Kalau `DB_PASSWORD` diganti setelah database dibuat, password di Postgres harus diganti juga.

## 4. Isi variable `APP_ENV`

Settings, Environments, production, **Environment variables**, nama `APP_ENV`. Isinya baris `NAMA=nilai` yang bukan rahasia:

```
SHOPEE_PARTNER_ID=1234567
SHOPEE_SHOP_ID=7654321
SHOPEE_BASE_URL=https://openplatform.sandbox.test-stable.shopee.sg
SHOPEE_REDIRECT_URL=https://integrasi.playgo.id/shopee/callback
LLM_MODEL=claude-opus-5-5
LIVE_TITLE=Live Host AI
```

Ganti `SHOPEE_BASE_URL` ke `https://partner.shopeemobile.com` dan partner_id ke Live Partner_id setelah app Shopee disetujui Go Live.
Jangan isi `ALLOW_MAIN_SHOP` sebelum izin live AI dari Shopee keluar (aturan 6).

## 5. Jalankan

Merge ke `main`, atau Actions, Deploy, Run workflow. Setujui deploy saat diminta.
Untuk mengganti kunci: ubah secret di GitHub, lalu jalankan Deploy lagi.

## Cek lokal sebelum commit (opsional)

```bash
gitleaks protect --staged --redact   # tolak kunci di file yang akan di-commit
```
