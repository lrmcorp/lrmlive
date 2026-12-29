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
- **Super Admin 1** hanya melihat halaman pesanan (langsung tersaring "Perlu dikirim"), menyinkron, dan mengunduh CSV.
  Menu lain disembunyikan dan ditolak server; password-nya direset Pemilik. Buat akunnya di menu **Akun**, pilih peran **Super Admin 1**.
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
  kode 3 (status pesanan) dan 4 (nomor resi). Kode 2 (izin toko dicabut) dan 12 (otorisasi hampir habis) disarankan,
  supaya dashboard langsung menandai toko yang perlu login ulang.
  Tombol **Verify** cukup butuh balasan 200 dengan body kosong; server membalasnya walaupun kunci push belum diisi.
- Catat **Live Push Partner Key** di halaman Push Mechanism. Kunci ini berbeda dari Live Partner Key dan dipakai memeriksa
  tanda tangan push. Simpan di `deploy/secrets/shopee_push_partner_key`. Push dengan tanda tangan salah dijawab 200 tapi
  diabaikan; cek dengan `sudo docker compose -f deploy/docker-compose.yml logs app | grep "Push Shopee"`.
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

Buka dashboard, menu **Pengaturan** (bagian Toko terhubung), pilih **Hubungkan toko Shopee**, login dengan akun toko, lalu izinkan.
Browser kembali ke dashboard, toko muncul di daftar **Toko terhubung**, dan sinkron pesanan pertama langsung berjalan
(15 hari terakhir), lalu otomatis tiap 5 menit. Hanya akun **Pemilik** yang melihat tombol ini. Kalau tombolnya nonaktif, kunci app di langkah b belum terbaca server.

Banyak toko Shopee:
- Ulangi tombol yang sama untuk setiap toko. Di halaman login Shopee, pilih ganti akun sebelum login dengan toko berikutnya
  (atau pakai jendela penyamaran), karena Shopee mengingat akun yang terakhir login.
- Atau login dengan **akun utama** (main account): semua toko di bawahnya ikut terhubung sekaligus. Jalur akun utama
  mengikuti dokumen Shopee tapi belum diuji dengan akun sungguhan.

Token setiap toko disimpan terenkripsi di database (kolom `market_shop.token_enc`, kunci `TOKEN_ENC_KEY` di server) dan
diperbarui otomatis. Otorisasi toko Shopee berlaku 1 tahun. Kalau izin habis atau dicabut, toko ditandai
**perlu login ulang** dan tombol **Hubungkan ulang** muncul di barisnya. **Putuskan** membuang token toko dari server;
untuk mencabut izin sepenuhnya, hapus juga app ini di Seller Center.

Token lama dari versi satu toko (`data/secrets/shop_tokens.enc`) dipindah ke database otomatis saat aplikasi mulai,
jadi toko yang sudah terhubung tidak perlu login ulang.

Toko live (aturan 4, satu avatar satu toko) adalah `SHOPEE_SHOP_ID` kalau diisi di `deploy/.env`, selain itu toko Shopee
pertama yang terhubung. Toko itu ditandai **toko live** di daftar.

Yang sudah jalan: daftar pesanan semua toko dengan status, produk, total, kurir, dan resi; filter per toko; notifikasi
push untuk status dan resi; sinkron produk, harga, dan stok toko live ke basis pengetahuan. Data pembeli yang disimpan
hanya username, tanpa alamat atau telepon. Klien API sudah punya `update_stock` dan `update_price`; tombolnya menyusul
setelah sumber stok internal ditentukan.

## 4. TikTok Shop

### a. Daftar di TikTok Shop Partner Center

- Buat app (tipe untuk penjual sendiri / custom app) di Partner Center. Untuk penjual Indonesia, cek apakah pendaftaran
  lewat portal Tokopedia; ini belum dikonfirmasi.
- **Redirect URL**: `https://live.hasseedev.com/tiktok/callback`
- **Webhook URL**: `https://live.hasseedev.com/tiktok/webhook`, aktifkan topik perubahan status pesanan
  (ORDER_STATUS_CHANGE) dan update paket (PACKAGE_UPDATE).
- Scope: Authorization (daftar toko), Order, Fulfillment, Logistics, Product.
- Catat **App key**, **App secret**, dan **Service ID**.

### b. Isi di VPS (OrcaTerm)

Ketiganya disimpan sebagai file di `deploy/secrets/`. App secret diketik dengan `read -s`, jadi tidak tampil di layar:

```bash
sudo -u ubuntu bash -c 'cd ~/lrmlive/deploy/secrets && umask 077 &&
  read -r  -p "TikTok app_key: " k && printf "%s" "$k" > tiktok_app_key &&
  read -r  -p "TikTok service_id: " k && printf "%s" "$k" > tiktok_service_id &&
  read -rs -p "TikTok app_secret: " k && printf "%s" "$k" > tiktok_app_secret && echo'
sudo docker compose -f /home/ubuntu/lrmlive/deploy/docker-compose.yml up -d --force-recreate app
```

Kalau memakai GitHub Actions, isi secret `TIKTOK_APP_KEY`, `TIKTOK_APP_SECRET`, dan `TIKTOK_SERVICE_ID`; workflow menulis
file yang sama.

### c. Hubungkan toko

Menu **Pengaturan** (bagian Toko terhubung), pilih **Hubungkan toko TikTok**, login dengan akun penjual, lalu izinkan. Satu login membawa
semua toko di akun penjual itu; semuanya muncul di daftar. Untuk akun penjual lain, ulangi tombolnya.

Status TikTok dipetakan ke status yang sama dengan Shopee supaya filter berlaku untuk keduanya
(AWAITING_SHIPMENT dan ON_HOLD jadi "perlu dikirim", AWAITING_COLLECTION jadi "siap diserahkan ke kurir",
IN_TRANSIT jadi "dikirim", DELIVERED jadi "sampai, menunggu konfirmasi"). Status asli disimpan di kolom `raw_status`.

Belum diuji dengan akun TikTok sungguhan. Sebelum go-live, cocokkan dengan dokumen resmi:
- versi endpoint pesanan `/order/202309/orders/search` dan `/order/202309/orders`, serta nama field resi dan kurir;
- format `access_token_expire_in` (kode menerima detik epoch maupun durasi);
- isi webhook (`shop_id` dan `data.order_id`).

## Deploy dari GitHub Actions (opsional)

Timer di VPS sudah cukup. Workflow `.github/workflows/deploy.yml` hanya menambah deploy langsung saat merge, plus cara mengisi
kunci lewat GitHub Secrets. Workflow ini jalan kalau repo punya secret `VPS_SSH_KEY` (kunci SSH yang sama dengan ARAH dan LRMagent);
tanpa secret itu langkah deploy dilewati, test tetap jalan.

| Secret | Isi |
|---|---|
| `VPS_SSH_KEY` | kunci privat SSH untuk `ubuntu@43.152.240.47` |
| `CLAUDE_API_KEY` | API key Claude |
| `SHOPEE_PARTNER_KEY` | partner_key Shopee (Test Key dulu, Live Key setelah Go Live) |
| `SHOPEE_PUSH_PARTNER_KEY` | Push Partner Key dari halaman Push Mechanism, beda dari partner_key |
| `LRMLIVE_ADMIN_PASSWORD_HASH` | opsional, hasil `python -m livehost.main hash-password`, hanya dipakai untuk akun `admin` di database yang masih kosong |
| `TIKTOK_APP_KEY`, `TIKTOK_APP_SECRET`, `TIKTOK_SERVICE_ID` | kunci app TikTok Shop (lihat bagian 4) |

Variable `LRMLIVE_APP_ENV` (isi seperti langkah 3) menimpa `deploy/.env`. Variable `VPS_DEPLOY_ENABLED=false` menahan deploy.
Secret yang kosong dilewati, jadi file di server tetap dipakai.
Jangan isi `LRMLIVE_DB_PASSWORD` atau `LRMLIVE_TOKEN_ENC_KEY` setelah deploy pertama: database dan token toko sudah memakai nilai yang dibuat di server.

## Yang jalan di VPS

- `db` (Postgres 16) dan `app` dalam mode siaga (`python -m livehost.main serve`): dashboard, sinkron produk, mesin balas komentar.
  Live dimulai dengan perintah di bagian 5.
- Avatar (`livetalking`) dan relay video ada di profil `avatar` dan tidak ikut jalan, karena VPS ini tidak punya GPU.
- Data aplikasi di volume Docker `lrmlive_appdata`, database di `lrmlive_pgdata`. Keduanya tidak terhapus saat deploy ulang.
- Log update otomatis: `journalctl -u lrmlive-update -n 30`.

## Cek lokal sebelum commit (opsional)

```bash
gitleaks protect --staged --redact   # tolak kunci di file yang akan di-commit
```

### Izin API untuk halaman Resi, Laba, Iklan, Retur, dan Stok

Halaman ini membaca data tambahan. Izin yang belum ada tidak mengganggu halaman lain; halaman yang terkena menampilkan pesannya.

| Halaman | Shopee | TikTok Shop |
|---|---|---|
| Pesanan & resi | Order, Logistics | Order, Fulfillment, Logistics |
| Laba | Payment | Finance |
| Iklan | Ads | belum didukung, isi sebagai biaya usaha |
| Retur | Returns | belum didukung |
| Stok | Product | belum didukung |

Setelah izin ditambah, hubungkan ulang tokonya di Pengaturan. Sinkron pertama mengambil 15 hari; riwayat lebih lama diambil dari halaman Performa.

## 5. Host, demo produk, dan layar live

- **Host:** menu **Pengaturan**, bagian **Karakter host** (hanya Pemilik). Ada 4 wanita buatan AI: Michelle, Angela,
  Wulan, dan Aisyah. Bawaannya **Otomatis**: tiap live memakai host lain, bergantian di antara 2 host per toko, jadi cukup untuk dua toko.
  Bisa juga dipilih sendiri. Satu live bisa dibawakan satu host, atau dua host di kiri dan kanan yang bicara bergantian.
  Satu host hanya untuk satu toko (aturan 4).
- **Detail karakter:** `livehost/media/hosts/<id>/host.json` (penampilan, sifat, cara bicara, kalimat khas). Dashboard, prompt
  AI, dan layar live membaca berkas yang sama, jadi karakternya konsisten di setiap live.
- **Gerakan:** animasi rangka (`rig.py`, `acting.py`). Badan, bahu, leher, kepala, tangan, rambut, mata, dan bibir digerakkan saat itu
  juga dari suara dan chat; kamera, studio, dan meja diam. Sifat gerak tiap host ada di `motion` pada `host.json`. Host baru dibuat
  dengan `tools/make_host_rig.py`.
- **Demo produk:** menu **Pengaturan**, bagian **Demo produk**. Unggah foto atau video asli produk per langkah dan tulis
  penjelasannya. Saat produk dibahas, tiap langkah tampil besar di depan host selama kalimatnya diucapkan. Kalau ada komentar yang memotong,
  langkah itu diulang. Berkasnya di `data/demo`.
- **Lihat layar:** menu **Pantau live**, kartu **Layar live**. Selama live, gambarnya diambil dari frame yang dikirim ke
  Shopee (tanda **Sedang tayang**). Di luar itu gambarnya studio (tanda **Pratinjau**).
- **Suara alami (disarankan):** `TTS_PROVIDER=elevenlabs` di `deploy/.env` dan kunci API di `deploy/secrets/elevenlabs_api_key`.
  Isi `voice` di `host.json` tiap host dengan id suara dari **My Voices** di ElevenLabs; selama kosong, semua host memakai suara bawaan. Pakai paket berbayar (hak pakai komersial) dan cek kredit: sekitar 30.000 huruf, atau 15.000 kredit
  dengan model `eleven_flash_v2_5`, per jam live kalau host bicara 60% waktu. Kalau kredit habis di tengah live, kalimat
  diucapkan Piper kalau terpasang; tanpa Piper, live berhenti bersuara dan kesalahannya muncul di dashboard.
- **Suara gratis:** `TTS_PROVIDER=piper` dan `PIPER_MODEL`. Tinggi suara tiap host dibedakan dari satu model. Model Indonesia
  yang tersedia (`id_ID-news_tts-medium`) dilatih dari data non-komersial (CC BY-NC-SA 4.0): cukup untuk uji, jangan
  dipakai berjualan tanpa izin. Model Piper sendiri per host: `data/voices/<id>.onnx` beserta `<id>.onnx.json`.
- **Balas chat atau satu arah:** kartu **Komentar masuk** di **Pantau live**. **Balas chat**: AI menjawab dan bereaksi.
  **Satu arah**: AI hanya berjualan, komentar dicatat tanpa dijawab. Bisa diganti di tengah live.
- **TikTok, latihan:** perintah live di bawah dengan `run --platform tiktok --title "Latihan"`. Tidak ada yang disiarkan. Ketik
  komentar di kartu **Komentar masuk** untuk melihat AI menjawab dan bereaksi.
- **TikTok, siaran:** isi `TIKTOK_AI_LIVE_APPROVAL_REF` di `deploy/.env` dengan nomor atau tanggal izin tertulis host AI dari TikTok,
  lalu isi `deploy/secrets/tiktok_stream_url` dan `tiktok_stream_key` dari halaman live TikTok. Akun harus punya akses
  siaran dari software luar. Live dibuka, diakhiri, dan produknya disematkan di TikTok. TikTok tidak menyediakan API publik
  untuk komentar, jadi admin meneruskannya lewat kartu yang sama. Jalur ini belum diuji dengan akun sungguhan.

- **Shopee dan TikTok bersamaan:** perintah live di bawah dengan `run --platform both --title "Live Malam"`. Keduanya jalan dalam satu
  proses, dengan host, suara, chat, dan tombol stop sendiri-sendiri. Pilih **Shopee** atau **TikTok** di bagian atas dashboard untuk
  menentukan live yang dilihat dan dikendalikan; pilihan host dan mode chat juga disimpan per platform. Kalau salah satu gagal
  dimulai atau berhenti, yang lain tetap jalan. TikTok tetap latihan selama `TIKTOK_AI_LIVE_APPROVAL_REF` kosong.
  Dua video 720x1280 memakai sekitar 1,6 inti prosesor (diukur di komputer pengembangan, bukan di server ini), dan biaya
  otak AI serta suara menjadi dua kali lipat. Host tidak pernah sama di kedua live. Dalam mode otomatis tiap toko bergantian
  memakai 4 host, supaya 4 lainnya tersedia untuk toko lain (aturan 4).

Dashboard hanya melihat live yang jalan di proses yang sama. Untuk live, ganti container siaga dengan container live,
supaya `live.hasseedev.com` menampilkan layarnya (perintah ini belum diuji di server sungguhan):

```bash
cd /home/ubuntu/lrmlive && sudo docker compose -f deploy/docker-compose.yml stop app
```

```bash
sudo docker compose -f deploy/docker-compose.yml run -d --rm --use-aliases --name lrmlive-live app run --title "Live Malam"
```

Jangan merge ke `main` selama live: update otomatis akan menyalakan lagi container siaga.

Untuk mengakhiri live, klik **Stop darurat** di dashboard dulu (untuk tiap platform yang live) supaya sesi di Shopee ikut ditutup, lalu kembali ke mode siaga:

```bash
sudo docker stop -t 30 lrmlive-live; sudo docker compose -f deploy/docker-compose.yml up -d app
```

## 6. Host realistis (wajah buatan AI)

Perlu mesin dengan GPU NVIDIA (untuk MuseTalk minimal RTX 3080 Ti; memori GPU 12 GB ke atas) dan NVIDIA Container
Toolkit. Server `live.hasseedev.com` sekarang tidak punya GPU, jadi seluruh paket lrmlive dijalankan di mesin GPU itu.
LiveTalking tidak punya login: jangan membuka port 8010 atau 8011 ke publik.

Isi `deploy/.env` di mesin GPU dengan `AVATAR_PROVIDER=livetalking`, lalu dari folder repo:

```bash
sudo docker compose -f deploy/docker-compose.yml --profile avatar build livetalking
```

```bash
sudo docker compose -f deploy/docker-compose.yml --profile avatar run --rm livetalking python download_models.py
```

Buat host dari foto atau video wajah (taruh berkasnya di `data/avatar/`). Video 5 sampai 12 detik menghasilkan gerak
kepala alami; dari foto, hanya mulut yang bergerak:

```bash
sudo docker compose -f deploy/docker-compose.yml --profile avatar run --rm livetalking python make_host.py data/avatars/rani.png --id rani --name Rani --gender perempuan --origin Jakarta --asal ai
```

```bash
sudo docker compose -f deploy/docker-compose.yml --profile avatar up -d
```

Setelah itu pilih host di dashboard, menu **Pengaturan**, bagian **Karakter host**. Penggantian hanya bisa saat live
tidak berjalan. Suara khusus per host: `data/voices/<id>.onnx`, sama seperti bagian 5.

Aturan wajah (aturan 5): `--asal ai` untuk wajah buatan AI yang tidak meniru siapa pun, `--asal izin-tertulis` untuk
orang sungguhan yang sudah menandatangani persetujuan. Simpan bukti lisensi atau persetujuannya.

Lisensi: MuseTalk MIT. Data latih pendeteksi titik wajah (dlib 68 titik, dipakai sekali saat membuat host) dibatasi untuk
penggunaan non-komersial menurut pembuat datanya; minta kejelasan sebelum dipakai komersial. LiveTalking meminta
namanya tampil di siaran, jadi tulisan kecil "LiveTalking" ada di kiri bawah gambar.
