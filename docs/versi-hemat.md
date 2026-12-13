# Versi Hemat: AI Host Live 24 Jam (Pilot Shopee)

Status: draf · 13 Desember 2026 · pelengkap `usulan-arsitektur.md`

Tujuan versi ini: menekan biaya bulanan serendah mungkin dengan komponen gratis dan open source. Arsitektur dan 7 aturan wajib **tidak berubah**. Yang diganti hanya tiga komponen berbayar: avatar, suara, dan LLM.

> **Catatan keandalan.** Lisensi komersial beberapa komponen gratis di bawah belum saya verifikasi dari sumber aslinya (ditandai "cek lisensi"). Ini wajib dicek di Tahap 1 sebelum dipakai jualan. Harga perangkat dan listrik adalah perkiraan.

---

## 1. Ringkasan

| | Versi usulan | **Versi hemat** |
|---|---|---|
| Biaya per bulan | ±Rp57 sampai 68 juta | **±Rp1 sampai 1,5 juta** kalau sudah punya PC dengan GPU NVIDIA; **±Rp4 sampai 9 juta** kalau GPU disewa di cloud |
| Biaya satu kali | Rp25 sampai 50 juta | Rp0 kalau PC sudah ada; kalau beli PC ber-GPU, kira-kira Rp12 sampai 20 juta |
| Kualitas wajah | Vendor, gerak tubuh natural | Open source: bibir sinkron, gerak kepala dan tubuh terbatas |
| Kualitas suara | TTS premium, natural | TTS gratis: jelas tapi lebih datar |
| Waktu pengerjaan | 5 sampai 6 minggu | **6 sampai 8 minggu** (lebih banyak yang dirakit sendiri) |
| Kalau rusak tengah malam | Ada dukungan vendor | Ditangani sendiri |

**Syarat kunci:** satu PC dengan GPU NVIDIA (minimal RTX 3060 12 GB, lebih aman RTX 3080 Ti / 4070 Ti ke atas) yang menyala 24 jam, dan internet dengan upload stabil minimal 5 Mbps.

---

## 2. Komponen: apa diganti dengan apa

| Komponen | Versi usulan (berbayar) | Versi hemat | Biaya | Catatan |
|---|---|---|---|---|
| **Avatar** | Vendor (HeyGen/Syntopia/BocaLive) | **LiveTalking** (Apache-2.0) dengan model **MuseTalk**, jalan di PC sendiri. Real-time 42+ fps di RTX 3080 Ti. | Rp0 | Model wav2lip lebih ringan (RTX 3060), tapi bobot Wav2Lip asli setahu saya hanya untuk riset/non-komersial. **Cek lisensi** model yang dipakai LiveTalking sebelum memilih. README LiveTalking juga meminta watermark untuk video di beberapa platform Tiongkok; tanyakan apakah berlaku di Shopee. |
| **Wajah sintetis** | Dibuat vendor | Gambar wajah dibuat dengan model gambar open source di PC yang sama, lalu dijadikan video dasar pendek untuk LiveTalking | Rp0 | Tidak meniru orang nyata (aturan 5). **Cek lisensi** model gambar untuk pemakaian komersial. |
| **Suara (TTS)** | ElevenLabs / Azure | **Piper** (mesin MIT, jalan di CPU, ada suara bahasa Indonesia `id_ID`) | Rp0 | Ini titik paling lemah. Lisensi tiap suara Piper mengikuti dataset-nya dan sumber yang saya temukan saling bertentangan: **cek model card**. Cadangan: Chatterbox Multilingual (MIT, perlu diuji untuk bahasa Indonesia). |
| **LLM** | Claude Opus 5.5 (±US$900/bln) | **Claude Haiku 5.5** | ±US$30 sampai 60/bln (±Rp0,5 sampai 1 juta) | Bukan gratis, tapi hampir. Lihat bagian 3 kenapa tidak pakai yang gratis penuh. |
| **Baca komentar + kirim video** | API resmi Shopee + RTMP | Sama | Rp0 | API Shopee Open Platform tidak berbayar. |
| **Compositor + label AI** | ffmpeg di VM cloud | ffmpeg di PC yang sama | Rp0 | Label "AI" tetap ditanam di frame oleh kode. |
| **Database, antrian** | DB terkelola di cloud | PostgreSQL + Redis lokal (Docker) | Rp0 | Backup harian ke penyimpanan gratis. |
| **Dashboard admin** | Hosting cloud | Jalan di PC yang sama, diakses dari luar lewat Cloudflare Tunnel atau Tailscale (paket gratis) | Rp0 | Login tetap wajib. |
| **Penyimpanan rahasia** | Secret manager cloud | File terenkripsi `sops` + `age`, kunci di luar repo; `gitleaks` di pre-commit | Rp0 | Memenuhi aturan 7. |
| **Monitoring** | Layanan berbayar | Health check sendiri + notifikasi bot Telegram | Rp0 | |
| **Transkrip rekaman live** | Layanan berbayar | Whisper open source di PC yang sama | Rp0 | Sekali jalan di awal. |

### Yang sengaja tidak dipakai, walau gratis

| Pilihan | Alasan |
|---|---|
| `edge-tts` (suara Microsoft Edge, ada `id-ID-GadisNeural` dan `id-ID-ArdiNeural`) | Kualitasnya bagus dan gratis, tapi ini klien tidak resmi untuk layanan Microsoft. Jawaban di forum Microsoft menyebut pemakaian komersial tanpa langganan Azure bisa melanggar ketentuan. Boleh untuk **demo internal**, tidak untuk tayang jualan. |
| F5-TTS, XTTS-v2 | Lisensi non-komersial. |
| Avatar stok gratis dari vendor | Dipakai banyak toko, melanggar aturan 4. |
| Google Colab / Kaggle untuk GPU gratis | Sesi dibatasi beberapa jam dan bukan untuk layanan 24 jam. |
| Scraping komentar Shopee | Melanggar ketentuan; API resmi sudah ada. |

---

## 3. LLM: kenapa Haiku 5.5, bukan yang gratis penuh

Kebutuhan kita ±2.200 permintaan per hari (±1.440 balasan + ±720 segmen naskah), dan balasan harus cepat.

| Pilihan | Biaya | Masalah |
|---|---|---|
| **Claude Haiku 5.5** (usulan) | ±US$30 sampai 60/bln | Kualitas bahasa Indonesia santai dan kepatuhan pada aturan "hanya dari basis pengetahuan" harus dibuktikan dengan set uji di Tahap 2. Kalau gagal, naik ke Sonnet 5.5 (±US$450/bln). |
| Paket gratis Gemini API | Rp0 | Batas harian berubah-ubah dan tidak lagi dipublikasikan sebagai tabel tetap; laporan pengguna menyebut pernah dipotong tajam. Tidak aman untuk layanan 24 jam. Cocok untuk percobaan. |
| Model lokal (Ollama, mis. Qwen/Gemma) di PC yang sama | Rp0 | Berebut GPU dengan avatar, jadi butuh GPU 24 GB atau PC kedua. Lebih rawan mengarang fakta; validator fakta kita tetap menahan, tapi lebih banyak jawaban jatuh ke "dicek admin". |

Hitungan Haiku 5.5: ±280 juta token input dan ±15 juta token output per bulan, dengan harga $0,10 dan $0,50 per juta token, hasilnya ±US$35. Saya beri kisaran sampai US$60 untuk cadangan.

---

## 4. Rincian biaya bulanan

| Pos | PC sendiri | GPU sewa di cloud |
|---|---:|---:|
| Avatar, suara, compositor, DB, dashboard (software) | Rp0 | Rp0 |
| LLM (Haiku 5.5) | ±Rp0,5 sampai 1 juta | ±Rp0,5 sampai 1 juta |
| Listrik PC 24 jam (±250 W, ±180 kWh) | ±Rp0,3 juta | — |
| Sewa GPU 24 jam | — | ±Rp2,5 sampai 7,5 juta (±US$150 sampai 450, tergantung penyedia) |
| Internet | sudah ada | — |
| **Total** | **±Rp1 sampai 1,5 juta** | **±Rp4 sampai 9 juta** |

Cara dapat gratis untuk masa uji: penyedia cloud besar biasanya memberi kredit percobaan untuk akun baru (Google Cloud, Azure, AWS). Itu bisa menutup uji Tahap 1 dan 2, tapi kuota GPU untuk akun baru sering harus diajukan dulu.

---

## 5. Risiko tambahan versi hemat

| Risiko | Tingkat | Mitigasi |
|---|---|---|
| **Lisensi komersial** model avatar dan suara belum pasti | Tinggi | Tahap 1 dimulai dengan audit lisensi dari model card asli. Yang tidak jelas, tidak dipakai. |
| Suara gratis terdengar datar, penonton cepat pergi | Tinggi | Uji dengarkan di Tahap 1. Kalau tidak layak, ini pos pertama yang pantas dibayar (Azure Speech resmi untuk suara Indonesia yang sama dengan `edge-tts`; harga perlu dicek). |
| Satu PC = satu titik gagal (mati listrik, internet putus, GPU panas) | Tinggi | UPS, restart otomatis, notifikasi Telegram, sesi diakhiri bersih lewat API. Tidak memutar rekaman pengganti (aturan 3). |
| Target 2 detik lebih sulit di GPU kecil | Sedang | Ukur di Tahap 1; MuseTalk butuh RTX 3080 Ti ke atas untuk real-time. |
| Gerak avatar terbatas (kepala dan bahu) | Sedang | Tutupi dengan klip demo produk asli dan overlay harga. |
| Waktu pengerjaan bertambah 1 sampai 2 minggu | Sedang | Sudah masuk estimasi 6 sampai 8 minggu. |

---

## 6. Rekomendasi

**Mulai dari versi hemat untuk Tahap 1 dan 2**, karena biayanya hampir nol dan hasilnya langsung menunjukkan apakah kualitas gratis cukup. Otak, dashboard, dan connector Shopee sama persis di kedua versi, jadi tidak ada pekerjaan terbuang. Kalau setelah uji suara atau wajahnya tidak layak, cukup ganti komponen itu saja dengan yang berbayar:

1. Suara dulu (pengaruh terbesar ke penonton, biaya tambahan terkecil).
2. Avatar vendor belakangan, kalau pilot menunjukkan penjualan menutup biayanya.

---

## Sumber

- LiveTalking: https://github.com/lipku/LiveTalking
- Piper voices: https://huggingface.co/rhasspy/piper-voices/blob/main/README.md , https://tts.ai/voices/piper-news-indonesian/
- edge-tts: https://github.com/rany2/edge-tts ; jawaban Microsoft soal pemakaian komersial: https://learn.microsoft.com/en-us/answers/questions/2088770/are-opensource-edge-tts-free-for-commercial-use
- Lisensi TTS open source: https://www.thundercompute.com/blog/best-open-source-text-to-speech-models , https://www.cekura.ai/blogs/open-source-tts
- Batas paket gratis Gemini: https://ai.google.dev/gemini-api/docs/rate-limits , https://discuss.ai.google.dev/t/do-they-really-think-we-wouldnt-notice-a-92-free-tier-quota/111262
- Proyek sejenis untuk referensi: https://github.com/TheRamU/Fay (GPLv3 menurut mirror), https://github.com/Kedreamix/Linly-Talker-Stream
- Harga Claude API: daftar harga resmi Anthropic (Haiku 5.5 $0,10/$0,50; Sonnet 5.5 $2/$10 per juta token)
