# DESIGN.md: Dashboard Host AI

Arah desain: gaya internal aplikasi LRM, sama dengan LRMsmm (lrmsosmed.playgo.id), HR Group (hrd.playgo.id), dan ERP Duta Tunggal. Admin yang sudah memakai aplikasi itu tidak perlu belajar tampilan baru.

## Token

| Token | Nilai | Dipakai untuk |
|---|---|---|
| Huruf | Plus Jakarta Sans 400/500/600/700/800 | Semua teks |
| Netral | slate-50 sampai slate-900 (Tailwind) | Latar, garis, teks |
| Utama | emerald-700 `#047857`, hover emerald-800 | Tombol utama, nav aktif, ikon kartu |
| Status | amber (perlu dicek), rose (bahaya, terlewat), sky (info) | Chip, banner, ikon statistik |
| Label AI | merah | Blok "AI" dan tombol Stop darurat, sama dengan label di video |
| Radius | 6 / 8 / 12 / 16 px | Chip kecil / tombol / isian / kartu |
| Bayangan | `0 1px 2px rgb(0 0 0 / .05)` | Kartu dan header |
| Ikon | Heroicons v1 outline, garis 2 px | Nav, kartu, banner |

## Kerangka

- Sidebar putih: logo, grup nav "Live" dan "Laporan", kartu pengguna dan tombol Keluar di bawah.
- Header putih lengket 4 rem: breadcrumb, jam WIB, chip status live, Jeda, Stop darurat.
- Isi: tanggal, judul halaman, banner, 4 kartu statistik, lalu papan dua kolom (antrean admin lebih lebar).
- Di bawah 1024 px sidebar jadi menu geser. Di bawah 640 px Jeda dan Stop darurat pindah ke bilah bawah tetap.

## Penyimpangan dari gaya internal, demi keterbacaan

- Teks abu-abu memakai slate-500 (kontras 4,76:1), bukan slate-400 (2,56:1, gagal untuk teks).
- Garis isian memakai `#7d8da3` (3,38:1 di putih), bukan slate-200, agar batas kolom terlihat.
- Hanya tema terang, mengikuti aplikasi internal lain. Tema gelap dari versi sebelumnya dihapus.
- Label kecil huruf kapital berjarak lebar (KOMENTAR, LIVE) dipertahankan karena itu ciri gaya internal, walau skill anti-slop menandainya (R-06).

## Logo

`livehost/dashboard/static/brand/` berisi logo LRM yang diambil dari LRMsmm. Ganti file di folder itu untuk merek lain.
