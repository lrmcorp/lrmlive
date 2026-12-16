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
Login pertama: nama pengguna **admin** dengan password itu. Akun ini berperan **Pemilik**.

Akun dashboard:

- **Pemilik** menambah akun admin piket di menu **Akun**, memberi peran, menonaktifkan akun, dan mereset password.
  Hanya pemilik yang bisa menghubungkan toko Shopee dan melihat log aktivitas admin.
- **Admin piket** menjaga live: menjawab antrean, ambil alih suara, blokir, jeda, stop darurat, melihat pesanan dan laporan.
- Setiap orang mengganti passwordnya sendiri lewat **Akun**, lalu **Ganti password**. Login akun itu di perangkat lain otomatis keluar.
- Semua akun dan password tersimpan di database (password dalam bentuk hash scrypt). Server yang sebelumnya sudah mengganti
  password lewat dashboard memakai password terakhir itu untuk akun `admin`.

Lupa password dan tidak ada pemilik lain yang bisa mereset: jalankan di OrcaTerm, lalu ketik password baru dua kali.
```
cd ~/lrmlive && sudo docker compose -f deploy/docker-compose.yml exec app sh -c 'PGPASSWORD=$(cat /run/secrets/db_password) python -m livehost.main reset-password admin'
```
Ganti `admin` dengan nama pengguna lain kalau perlu. Perintah ini juga mengaktifkan lagi akun yang dinonaktifkan.
Skrip aman dijalankan ulang.

Setelah ini tidak perlu SSH lagi: merge ke `main` sudah cukup untuk deploy.

## 2. DNS untuk live.hasseedev.com

Di Cloudflare, zona `hasseedev.com`: tambah record **A** `live` ke `43.152.240.47`, mode **DNS only** (awan abu-abu), tanpa AAAA.
Sama seperti `arah` dan `agent`. Caddy menerbitkan sertifikatnya sendiri dalam beberapa menit setelah DNS aktif.

## 3. Hubungkan Shopee

### a. Shopee Console (open.shopee.com, app Seller In House System)

- **Redirect URL Domain**: `https://live.hasseedev.com` (isi untuk Test dan Live).
- **Live Push**: callback URL `https://live.hasseedev.com/shopee/push`, lalu centang minimal
  kode 3 (status pesanan) dan 4 (nomor resi). Kode 12 (otorisasi hampir habis) dan 15 (dokumen pengiriman) disarankan.
- Catat **Partner ID** dan **Partner Key** (Test dulu, Live setelah app disetujui Go Live).

### b. Isi di VPS (OrcaTerm)

Pengaturan bukan rahasia di `/home/ubuntu/lrmlive/deploy/.env`:

```bash
sudo -u ubuntu tee /home/ubuntu/lrmlive/deploy/.env >/dev/null <<'ENV'
SHOPEE_PARTNER_ID=1234567
SHOPEE_BASE_URL=https://partner.test-stable.shopeemobile.com
LLM_MODEL=claude-opus-5-5
ENV
```

Kunci rahasia, satu per file. `read -s` tidak menampilkan apa yang diketik dan tidak masuk riwayat shell:

```bash
sudo -u ubuntu bash -c 'cd ~/lrmlive/deploy/secrets && umask 077 &&
  read -rs -p "Shopee partner_key: " k && printf "%s" "$k" > shopee_partner_key && echo &&
  read -rs -p "Claude API key (Enter untuk lewati): " k && { [ -z "$k" ] || printf "%s" "$k" > anthropic_api_key; } && echo'
sudo docker compose -f /home/ubuntu/lrmlive/deploy/docker-compose.yml up -d --force-recreate app
```

- Sandbox: `SHOPEE_BASE_URL=https://partner.test-stable.shopeemobile.com` dengan Test Partner ID dan Key.
  Panduan developer Shopee yang lebih baru menyebut `https://openplatform.sandbox.test-stable.shopee.sg`; kalau Console Anda
  menampilkan host itu, pakai host tersebut.
- Live: `SHOPEE_BASE_URL=https://partner.shopeemobile.com` dengan Live Partner ID dan Key.
- Jangan isi `ALLOW_MAIN_SHOP` sebelum izin live AI dari Shopee keluar (aturan 6).

### c. Hubungkan toko dari dashboard

Buka dashboard, menu **Pesanan Shopee**, pilih **Hubungkan toko Shopee**, login dengan akun toko, lalu izinkan.
Browser kembali ke dashboard dan sinkron pesanan pertama langsung berjalan (15 hari terakhir), lalu otomatis tiap 5 menit.
Token toko disimpan terenkripsi di server dan diperbarui otomatis. Otorisasi toko berlaku 1 tahun; setelah itu pilih **Hubungkan ulang**.

Yang sudah jalan: daftar pesanan dengan status, produk, total, kurir, dan resi; notifikasi push untuk status dan resi;
sinkron produk, harga, dan stok dari Shopee ke basis pengetahuan. Data pembeli yang disimpan hanya username, tanpa alamat atau telepon.
Klien API juga sudah punya `update_stock` dan `update_price` untuk mengirim stok dan harga ke Shopee; tombolnya menyusul
setelah sumber stok internal ditentukan.

## Deploy dari GitHub Actions (opsional)

Timer di VPS sudah cukup. Workflow `.github/workflows/deploy.yml` hanya menambah deploy langsung saat merge, plus cara mengisi
kunci lewat GitHub Secrets. Workflow ini jalan kalau repo punya secret `VPS_SSH_KEY` (kunci SSH yang sama dengan ARAH dan LRMagent);
tanpa secret itu langkah deploy dilewati, test tetap jalan.

| Secret | Isi |
|---|---|
| `VPS_SSH_KEY` | kunci privat SSH untuk `ubuntu@43.152.240.47` |
| `CLAUDE_API_KEY` | API key Claude |
| `SHOPEE_PARTNER_KEY` | partner_key Shopee (Test Key dulu, Live Key setelah Go Live) |
| `LRMLIVE_ADMIN_PASSWORD_HASH` | opsional, hasil `python -m livehost.main hash-password`, hanya dipakai untuk akun `admin` di database yang masih kosong |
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
