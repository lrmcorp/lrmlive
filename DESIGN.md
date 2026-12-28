# DESIGN.md: Dashboard Host AI

Arah desain: mengikuti rekaman layar yang dikirim pemilik (28 Desember 2026). Latar abu-abu muda, kartu dan tombol putih membulat, pilihan aktif hampir hitam, satu warna aksen oranye-merah, menu berbentuk pil di atas.

## Token

Semua warna adalah variabel di `static/index.html`; tema gelap menimpa variabel yang sama lewat `:root[data-theme="dark"]`. Jangan menulis warna langsung di komponen.

| Token | Terang | Dipakai untuk |
|---|---|---|
| Huruf | Geist 400/500/600/700, Geist Mono untuk nomor pesanan, resi, SKU | Semua teks |
| `--bg`, `--card` | `#e9e9ec`, putih | Latar, kartu |
| `--ink` | `#1f1f21` | Pilihan aktif, tombol utama |
| `--accent` | `#cc3710` | Laba bersih, Atur & cetak resi, fokus keyboard. Satu per layar |
| `--slate-*` | abu-abu netral | Garis dan teks |
| Status | hijau baik, amber perlu dicek, rose bahaya | Chip, naik dan turun, banner. Selalu dengan teks |
| `--c1` sampai `--c8` | palet kategori | Titik dan bagian per toko: satu toko satu warna di semua halaman, toko ke-9 dan seterusnya abu-abu |
| Label AI | merah | Blok "AI" dan Stop darurat, sama dengan label di video |

## Kerangka

Halaman dipilih lewat alamat (`#live`, `#pesanan`, ...) supaya tombol Kembali dan tautan langsung jalan.

| Halaman | Isi | Akses |
|---|---|---|
| Live | angka, layar live, antrean admin, ambil alih suara, komentar, log | pemilik, admin |
| Pesanan | Pesanan & resi (atur pengiriman, cetak resi), Semua pesanan, Total per SKU | semua peran |
| Retur, Stok, Performa, Kalkulator | lihat `static/toko.js` | pemilik, admin |
| Laba, Iklan | laba bersih, transaksi, biaya, HPP; iklan Shopee | pemilik |
| Laporan live, Pengaturan, Akun | laporan sesi; toko, karakter, demo; akun | pemilik, admin |

- **1024 px ke atas:** menu pil di atas. Baris Jeda dan Stop darurat muncul di semua halaman selama live berjalan.
- **Di bawah 1024 px:** 5 tab di bawah layar: Live, Pesanan, Performa, Laba (admin: Retur), Menu.
- **Di bawah 768 px:** pesanan jadi kartu, angka dua kolom, tabel lain bergulir di dalam kartunya.

## Aturan

- Angka tidak pernah dikarang. Data yang belum lengkap disebut jumlahnya di atas angka, bukan disamarkan.
- Grafik: satu sumbu, garis 2 px, keterangan saat disentuh atau digeser dengan panah, dan tabel angkanya.
- Kontras teks minimal 4,5:1 di kedua tema (diperiksa `tools/orders_clickthrough.js`).
- Tindakan ke Shopee atau TikTok selalu lewat konfirmasi yang menyebut jumlah pesanan dan cara kirimnya.

## Logo

`livehost/dashboard/static/brand/` berisi logo LRM yang diambil dari LRMsmm. Ganti file di folder itu untuk merek lain.
