# DESIGN.md: Dashboard Host AI

Arah desain: gaya internal aplikasi LRM, sama dengan LRMsmm (lrmsosmed.playgo.id), HR Group (hrd.playgo.id), dan ERP Duta Tunggal. Admin yang sudah memakai aplikasi itu tidak perlu belajar tampilan baru.

## Token

| Token | Nilai | Dipakai untuk |
|---|---|---|
| Huruf | Plus Jakarta Sans 400/500/600/700/800 | Semua teks |
| Netral | slate-50 sampai slate-900 (Tailwind) | Latar, garis, teks |
| Utama | emerald-700 `#047857`, hover emerald-800 | Tombol utama, nav aktif, filter terpilih |
| Status | amber (perlu dicek), rose (bahaya, terlewat), sky (info) | Chip, banner, angka yang perlu perhatian |
| Label AI | merah | Blok "AI" dan tombol Stop darurat, sama dengan label di video |
| Radius | 6 / 8 / 12 / 16 px | Chip kecil / tombol / isian / kartu |
| Bayangan | `0 1px 2px rgb(0 0 0 / .05)` | Kartu dan header |
| Ikon | Heroicons v1 outline, garis 2 px | Nav, tombol, banner (judul kartu dan kotak angka tanpa ikon) |

## Kerangka

Lima halaman, dipilih lewat alamat (`#live`, `#pesanan`, `#laporan`, `#pengaturan`, `#akun`) supaya tombol Kembali dan tautan langsung jalan:

| Halaman | Isi |
|---|---|
| Pantau live | 4 angka, layar live (gambar yang sedang tayang, yang sedang diucapkan AI, yang disiapkan, dan yang berikutnya), antrean admin (kolom kiri yang lebih lebar), ambil alih suara, komentar masuk, log ucapan AI |
| Audit pesanan | papan toko per platform (jumlah pesanan, tanda merah perlu dikirim), filter periode, toko dan status, cari, daftar pesanan, rekap per kode barang (pembeli, pcs, karton, nominal), isi per karton, unduh CSV |
| Laporan | ringkasan sesi dan tabel per jam, unduh CSV |
| Pengaturan | toko terhubung (hubungkan, sinkron, putuskan), karakter host (8 wanita realistis di studio, satu atau dua host, otomatis berganti tiap live; atau host dari LiveTalking), demo produk per langkah, alamat callback untuk Shopee dan TikTok |
| Akun | akun sendiri (ganti password, keluar); untuk pemilik juga daftar pengguna dan aktivitas admin |

Tiga keadaan tata letak:

- **1024 px ke atas:** sidebar putih (logo, 5 menu dengan angka antrean dan pesanan perlu dikirim, kartu pengguna, Keluar). Header lengket: judul halaman, jam WIB, status live, Jeda, Stop darurat.
- **640 sampai 1023 px:** sidebar hilang, 5 tab di bawah layar. Jeda dan Stop tetap di header.
- **Di bawah 640 px:** header hanya logo dan status; Jeda dan Stop jadi baris penuh di bawahnya selama live berjalan. Angka live jadi baris ringkas, daftar tidak bergulir di dalam kartu, tabel pesanan jadi kartu label-nilai, filter status bergeser ke samping.
- **Teks sistem diperbesar di layar sempit:** header tidak menempel, tombol Jeda dan Stop bertumpuk, label pesanan di atas nilainya.

## Penyimpangan dari gaya internal, demi keterbacaan

- Teks abu-abu memakai slate-500 (kontras 4,76:1), bukan slate-400 (2,56:1, gagal untuk teks).
- Garis isian memakai `#7d8da3` (3,38:1 di putih), bukan slate-200, agar batas kolom terlihat.
- Hanya tema terang, mengikuti aplikasi internal lain. Tema gelap dari versi sebelumnya dihapus.
- Label kecil huruf kapital berjarak lebar (KOMENTAR, LIVE) dipertahankan karena itu ciri gaya internal, walau skill anti-slop menandainya (R-06).

## Logo

`livehost/dashboard/static/brand/` berisi logo LRM yang diambil dari LRMsmm. Ganti file di folder itu untuk merek lain.
