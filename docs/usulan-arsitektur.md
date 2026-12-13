# Usulan Arsitektur: AI Host Live 24 Jam (Pilot Shopee)

Status: draf untuk disetujui sebelum coding · 13 Desember 2026

Dokumen ini menjawab 4 permintaan di brief: (1) arsitektur dan pilihan teknologi, (2) estimasi biaya bulanan, (3) risiko teknis, (4) estimasi waktu per tahap. Di akhir ada daftar keputusan yang perlu diambil pemilik proyek.

> **Catatan keandalan angka.** Harga vendor avatar dan TTS di bawah berasal dari halaman pihak ketiga dan ulasan, bukan dari rate card resmi. Sebagian situs vendor tidak bisa diakses dari lingkungan riset ini. Semua angka itu ditandai *perkiraan* dan baru jadi angka pasti setelah penawaran resmi masuk di Tahap 1. Harga LLM (Claude) diambil dari daftar harga resmi Anthropic.

---

## Keputusan yang sudah diambil (update 13 Des 2026)

- **Shopee Open Platform:** toko sudah punya aplikasi. Langkah berikutnya: cek apakah modul livestream sudah aktif untuk aplikasi itu.
- **Wajah dan suara:** tidak ada orang nyata yang bisa dipakai. Karena itu avatar dan suara dibuat **sintetis** (tidak meniru siapa pun) dan **eksklusif untuk toko ini**. Lihat bagian 1.5.
- **Anggaran:** usulan plafon ada di bagian 2.1.

## Ringkasan

- **Temuan terpenting: Shopee punya API live resmi untuk Indonesia.** Di Shopee Open Platform ada modul `v2.livestream.*` (khusus region TW, ID, TH) dengan endpoint untuk membuat sesi live, mengambil URL RTMP, **membaca komentar terbaru (`get_latest_comment_list`)**, membalas komentar, mengatur keranjang produk, dan menarik metrik sesi. Artinya baca komentar dan masuk ke Shopee Live **tidak perlu scraping**. Sumber ini masih dokumentasi SDK komunitas, jadi detail parameter, batas request (rate limit), dan syarat izin harus dicek di dokumen resmi dan ke tim Shopee di minggu pertama.
- **Arsitektur:** kita bangun "otak" (Python) plus compositor video sendiri. Vendor avatar cukup merender wajah dan gerak bibir dari audio yang kita kirim (mode "lite"/BYO-audio). Dengan begitu suara, isi ucapan, label AI, dan sisipan klip ada di tangan kita, dan vendor avatar bisa diganti.
- **Biaya bulanan 1 toko 24 jam (perkiraan): sekitar US$1.500 sampai US$6.000** (± Rp25 juta sampai Rp100 juta, kurs asumsi Rp16.500). Komponen terbesar dan paling tidak pasti adalah vendor avatar, yaitu sekitar US$400 sampai US$4.300 per bulan.
- **Risiko terbesar bukan teknis, tapi izin.** Ada dua izin dari Shopee: akses API livestream untuk aplikasi kita, dan persetujuan live AI untuk toko. Keduanya di luar kendali kita dan bisa menggeser jadwal.
- **Target "jawab dalam 2 detik" perlu didefinisikan ulang.** Kita bisa menjamin ±2 detik dari komentar terbaca sampai suara mulai keluar dari server kita. Penonton tetap melihat jeda tambahan 3 sampai 8 detik dari CDN Shopee, dan itu tidak bisa kita kendalikan.
- **Waktu:** 4 minggu sesuai brief masih mungkin untuk demo. Realistisnya **5 sampai 6 minggu** sampai pilot berjalan stabil dan laporan selesai.

---

## 1. Arsitektur dan Pilihan Teknologi

### 1.1 Gambaran alur

```
                ┌───────────────────────── Shopee Open Platform (v2) ─────────────────────────┐
                │ product / logistics / discount / voucher APIs     v2.livestream.* APIs       │
                └───────▲───────────────────────────────▲──────────────────────▲──────────────┘
                        │ sinkron ≤15 mnt               │ poll komentar ~1 dtk  │ metrik sesi
 ERP / data toko ──► [1. KB Sync] ──► Postgres (KB) ◄── [Shopee Connector] ───┘
                                         │                  │ komentar baru
                                         ▼                  ▼
                       [2. Mesin Naskah] ──►  [4. Pengatur Alur / Show Orchestrator]  ◄── [3. Mesin Balas Komentar]
                                              (antrian prioritas: balasan > sapaan > naskah)     │ grounded ke KB
                                                         │ teks final + validator fakta          │ "tidak tahu" → dashboard
                                                         ▼
                                               [TTS streaming, suara host]
                                                         │ audio
                                                         ▼
                                               [Vendor Avatar, mode lite]  ── video wajah ──┐
                                                                                            ▼
                         klip demo asli ─────────────────────────────────────►  [Compositor ffmpeg/GStreamer]
                                                                                 + label "AI" ditanam di frame
                                                                                            │ RTMP
                                                                                            ▼
                                                                              Shopee Live (push_url dari API)

 [5. Dashboard Admin]  ◄──WebSocket──►  Orchestrator  (pantau, ambil alih, stop darurat, log ucapan)
 [6. Laporan]          ◄── metrik sesi Shopee + order API + log ucapan
```

### 1.2 Komponen dan teknologi

| # | Komponen | Cara kerja | Teknologi |
|---|---|---|---|
| 1 | **Basis pengetahuan (KB)** | Job sinkron tiap 5 sampai 15 menit menarik produk, varian, harga, stok, promo/voucher, ongkir, dan kebijakan retur dari Shopee API dan/atau ERP. Tiap fakta disimpan dengan `sumber` dan `diperbarui_pada`. Fakta yang lebih tua dari 15 menit ditandai basi. Untuk stok/harga, KB tidak pernah menjawab dari data basi. | Python worker (APScheduler/Celery), PostgreSQL, Redis cache |
| 2 | **Mesin naskah** | LLM menulis segmen pendek (30 sampai 90 detik) per produk, memakai *style guide* dan contoh kalimat yang diekstrak dari 3 sampai 5 transkrip live terbaik. Rekomendasi kami: prompting + contoh (few-shot), **bukan fine-tuning**; lebih cepat, lebih murah, dan gampang diubah. Anti-ulang: setiap kalimat dibandingkan dengan ucapan 2 jam terakhir (kemiripan n-gram/embedding) dan ditulis ulang kalau terlalu mirip. | Claude API, transkripsi rekaman (Whisper / ElevenLabs Scribe) |
| 3 | **Mesin balas komentar** | (a) Poll `get_latest_comment_list` tiap ±1 detik. (b) Triase: filter spam/kata kasar dengan aturan dan LLM, prioritaskan pertanyaan beli (harga, stok, ukuran, ongkir). (c) Jawab dengan **tool call ke KB**: model tidak menyebut angka yang tidak dikembalikan tool. (d) **Validator fakta** di luar LLM: setiap angka, nama promo, atau klaim di jawaban dicocokkan ke KB; kalau tidak cocok, jawaban diganti "Kak {nama}, aku cek ke admin dulu ya" dan pertanyaannya diteruskan ke dashboard. (e) Sapaan penonton baru, dibatasi agar tidak mengganggu (mis. digabung: "Halo Kak A, Kak B, selamat datang"). | Claude API (streaming), aturan Python, Redis queue |
| 4 | **Pengatur alur** | *State machine* + timeline: rotasi produk, sisip klip demo, ajakan beli, pengumuman voucher, jeda. Antrian prioritas menggabungkan balasan komentar dengan naskah, dan bisa memotong naskah di batas kalimat. Saat klip demo tampil, avatar tetap bicara langsung (picture-in-picture). Sinkron dengan `update_show_item` agar produk yang dibahas = produk yang disorot di Shopee. | Python asyncio |
| — | **Suara (TTS)** | TTS streaming bahasa Indonesia, suara kloning host asli (dengan persetujuan tertulis). Target suara pertama keluar < 400 ms. Kandidat: ElevenLabs (Flash/Turbo), Azure Custom Neural Voice, Google Chirp; opsi self-host CosyVoice/GPT-SoVITS. Uji logat di Tahap 1 bersama avatar. | Adapter TTS (bisa diganti) |
| — | **Compositor + label AI** | Menyusun video wajah avatar, klip demo, overlay harga/voucher, dan **label "AI" yang di-render di dalam frame oleh kode compositor**. Label bukan opsi konfigurasi: tidak ada flag untuk mematikannya, dan ada test otomatis yang memeriksa piksel label di setiap build. Output RTMP ke `push_url` dari API Shopee. | ffmpeg/GStreamer di VM |
| 5 | **Dashboard admin** | Live preview, feed komentar (terjawab / antre / diteruskan ke admin), kolom ambil alih (admin mengetik, AI mengucapkan), **tombol stop darurat** (hentikan TTS dan akhiri sesi lewat `end_session`, tidak memutar rekaman pengganti), log semua ucapan beserta fakta KB yang dipakai. Login dengan 2FA. | Next.js + WebSocket, PostgreSQL |
| 6 | **Laporan** | GMV per jam (order API, filter jam sesi), konversi, durasi tonton dan penonton (`get_session_metric`, `get_session_item_metric`), jumlah komentar terjawab / diteruskan / terlewat, dibandingkan dengan sesi live manusia di toko yang sama. | SQL + halaman laporan di dashboard |

**Penyimpanan rahasia (aturan 7):** API key, token OAuth toko Shopee, dan kredensial vendor disimpan di secret manager (GCP Secret Manager / AWS Secrets Manager / Vault), dienkripsi KMS, dan disuntikkan saat runtime. Tidak ada file `.env` yang di-commit. Pre-commit hook `gitleaks` memblokir rahasia masuk repo. Token Shopee punya masa berlaku dan di-refresh otomatis.

### 1.3 Pilihan LLM

| Peran | Usulan | Alasan |
|---|---|---|
| Balas komentar dan naskah | **Claude Opus 5.5** (`claude-opus-5-5`), effort `low` untuk balasan dan `medium` untuk naskah | Model default terkuat; patuh pada aturan "hanya dari KB", bagus untuk gaya bahasa santai. Prompt caching untuk KB dan aturan (cache read $0,20 per juta token). |
| Alternatif kalau latensi atau biaya tidak masuk target | Claude Sonnet 5.5 atau Claude Haiku 5.5 | Diukur di Tahap 2 terhadap set uji pertanyaan nyata. **Turun model adalah keputusan pemilik proyek**, bukan default kami. |

Target 2 detik membuat latensi LLM kritis. Di Tahap 2 kami ukur waktu ke token pertama untuk tiap model dengan pertanyaan nyata dari transkrip, lalu memilih berdasarkan data.

### 1.4 Vendor avatar: kriteria uji Tahap 1

Kami menguji tiga kandidat dari brief, ditambah satu pembanding self-host.

| Kandidat | Yang sudah diketahui | Yang harus dibuktikan di Tahap 1 |
|---|---|---|
| **HeyGen LiveAvatar** | API streaming real-time; mode FULL (ASR + LLM + suara di HeyGen) dan **LITE (render avatar saja, kita kirim audio), setengah kredit**. Ditagih terpisah dari paket video HeyGen. | Kualitas lip-sync bahasa Indonesia, cara mengambil output (WebRTC) ke compositor kita, harga untuk 43.200 menit per bulan. |
| **Syntopia** | Platform live AI 24/7, mendukung Shopee menurut ulasan; paket BOX berjalan di PC Windows sendiri. Harga bervariasi antar sumber (US$29 sampai US$2.580 per bulan; satu komentar pengguna menyebut ±US$3,5 per jam). | Apakah bisa dipakai sebagai renderer saja dengan otak kita, atau harus memakai otak mereka. Apakah lolos aturan KB kita. |
| **BocaLive** | Live multi-platform (TikTok, Shopee, Lazada), avatar dan dubbing bahasa Indonesia, sistem kredit. Belum ada harga publik dan ulasan independen. | Sama seperti Syntopia, plus harga. |
| *Pembanding: LiveTalking (open source, Apache-2.0)* | Wav2lip/MuseTalk, output WebRTC/RTMP/kamera virtual, real-time di RTX 3060 (wav2lip) atau 3080Ti ke atas (MuseTalk). README meminta watermark LiveTalking untuk video di beberapa platform; perlu dicek apakah berlaku di Shopee. | Patokan biaya dan rencana cadangan kalau vendor mahal atau terkunci. Gerakan tubuhnya lebih terbatas dibanding vendor. |

**Kriteria penilaian (skor 1 sampai 5, naskah Indonesia yang sama):** logat dan kejelasan, sinkron bibir, kewajaran gerak, latensi audio ke bibir, stabilitas 8 jam tanpa putus, bisa menerima audio dari kita (BYO-audio), cara keluaran video masuk ke Shopee (RTMP), biaya 24 jam per bulan, dan kontrak (data wajah/suara, satu avatar untuk satu akun).

**Rekomendasi awal (dikunci setelah uji):** utamakan vendor yang mendukung **mode render-saja dengan audio dari kita**. Hanya dengan itu aturan 1 (jawaban dari KB) dan aturan 2 (label di frame) sepenuhnya di bawah kendali kita. Platform "all-in-one" yang memakai LLM dan naskah mereka sendiri sulit diaudit.

### 1.5 Wajah dan suara sintetis (karena tidak ada host yang bisa dipakai)

Aturan 5 brief: wajah dan suara hanya dari orang yang sudah tanda tangan persetujuan. Karena tidak ada orang seperti itu, pilihannya:

| Opsi | Penilaian |
|---|---|
| **A. Wajah dan suara sintetis eksklusif (usulan)** | Wajah dirancang (generated), tidak diambil dari orang nyata. Suara dirancang dari deskripsi (mis. ElevenLabs Voice Design), bukan kloning. Vendor harus memberi lisensi tertulis bahwa avatar dan suara itu **eksklusif untuk toko ini** dan tidak dibuat dari wajah atau suara orang tertentu. Memenuhi aturan 4 dan 5. |
| B. Avatar stok dari katalog vendor | Wajahnya milik aktor yang sudah memberi persetujuan ke vendor, jadi aturan 5 bisa dipenuhi lewat dokumen vendor. Tapi avatar stok dipakai banyak toko lain, sehingga **melanggar aturan 4** (satu avatar satu toko) kecuali vendor menjual lisensi eksklusif. Tidak disarankan. |
| C. Menyewa talent dan kloning wajah serta suaranya | Paling natural, tapi butuh kontrak, honor, dan hak cabut. Bisa jadi tahap berikutnya kalau pilot berhasil. |

Dampak ke desain:
- Mesin naskah tetap belajar **gaya bicara** dari 3 sampai 5 transkrip live terbaik. Yang ditiru adalah pilihan kata dan pola jualan, bukan suara orangnya.
- Uji Tahap 1 ditambah syarat: vendor bisa membuat avatar dari wajah sintetis dan memberi lisensi eksklusif tertulis.
- Risiko baru: Help Center Shopee ID melarang host yang hanya bersuara tanpa menunjukkan identitas. Avatar sintetis menampilkan wajah, tapi perlu dikonfirmasi ke Shopee saat mengajukan izin live AI bahwa host sintetis berlabel "AI" diterima.

> Catatan tentang repo referensi: **LiveTalking** relevan sebagai pembanding avatar self-host. **go-live-stream-ai** ternyata sistem deteksi objek (YOLOv4) pada video stream, bukan pembaca komentar, jadi tidak kami pakai untuk komponen komentar.

---

## 2. Estimasi Biaya Bulanan (1 toko, 24 jam, 30 hari)

Asumsi: 720 jam live per bulan; rata-rata 60 komentar dijawab per jam (lebih ramai malam, sepi dini hari); naskah dibuat per segmen ±2 menit; avatar bicara ±60% waktu (±26.000 menit bicara, ±23 juta karakter per bulan).

| Komponen | Rendah | Tinggi | Dasar perhitungan |
|---|---:|---:|---|
| Vendor avatar (43.200 menit) | US$400 | US$4.300 | HeyGen LITE: klaim vendor ±US$0,01/menit di volume besar, sampai ±US$0,10/menit dari tabel pembanding. Syntopia ±US$3,5/jam ≈ US$2.500. **Paling tidak pasti.** |
| LLM (Claude Opus 5.5) | US$600 | US$1.200 | ±1.440 balasan per hari + ±720 segmen naskah per hari, KB di-cache. Kalau pemilik memilih Sonnet 5.5: kira-kira setengahnya. Haiku 5.5: < US$100. |
| TTS suara kloning (±23 juta karakter) | US$400 | US$2.500 | Harga per karakter beda jauh antar penyedia dan paket (Azure/Google lebih murah, ElevenLabs lebih mahal tapi lebih natural). Dikunci di Tahap 1. |
| Server (otak, compositor, DB, dashboard) | US$150 | US$300 | 1 VM 8 vCPU untuk compositor + DB terkelola kecil + bandwidth RTMP ±3 Mbps 24 jam. |
| GPU (hanya jika avatar self-host) | US$0 | US$600 | 1 GPU kelas RTX 4090/L4 24 jam. |
| Monitoring, log, secret manager | US$30 | US$80 | |
| **Total per bulan** | **±US$1.600** | **±US$9.000** | Kisaran realistis setelah memilih vendor: **US$1.500 sampai US$6.000** |

Biaya satu kali (bukan bulanan): pembuatan avatar kustom (beberapa vendor menagih terpisah, mis. ±US$1.380 di Syntopia menurut satu ulasan) dan desain suara sintetis.

### 2.1 Usulan anggaran

Karena wajah dan suara sintetis, tidak ada biaya kloning atau honor talent. Tiga skenario untuk operasi 24 jam (kurs asumsi Rp16.500 per US$):

| Skenario | Avatar | Suara (TTS) | LLM (Opus 5.5) | Server + monitoring | **Total per bulan** |
|---|---:|---:|---:|---:|---:|
| **Hemat:** avatar self-host LiveTalking di GPU sewaan | US$450 (GPU) | US$400 | US$900 | US$250 | **±US$2.000 (±Rp33 juta)** |
| **Usulan:** vendor avatar, harga dinegosiasi ≤ US$0,05 per menit | US$1.500 sampai 2.200 | US$800 | US$900 | US$250 | **±US$3.450 sampai 4.150 (±Rp57 sampai 68 juta)** |
| **Atas:** vendor tanpa diskon volume, TTS premium | US$4.300 | US$2.000 | US$1.200 | US$380 | **±US$7.900 (±Rp130 juta)** |

**Usulan anggaran:**
- **Plafon operasional: Rp75 juta per bulan (±US$4.500) untuk 24 jam.** Plafon ini menutup skenario Usulan dengan cadangan ±10%. Kalau penawaran vendor di Tahap 1 di atas plafon, kami jatuh ke skenario Hemat atau negosiasi ulang, bukan menaikkan anggaran diam-diam.
- **Biaya satu kali: Rp25 sampai 50 juta** (±US$1.500 sampai 3.000) untuk avatar sintetis eksklusif, desain suara, dan trial vendor di Tahap 1.
- **Bulan pilot** (Tahap 4, 22.00 sampai 08.00 atau 10 jam per malam): biaya pemakaian kira-kira 40% dari angka 24 jam, jadi **±Rp30 juta**, kecuali vendor menagih paket bulanan tetap.
- Belum termasuk: biaya tim pengembang dan admin piket.

Angka avatar dan suara baru pasti setelah penawaran resmi di Tahap 1. Kami laporkan ulang di akhir Tahap 1 dengan angka nyata.

---

## 3. Risiko Teknis dan Mitigasi

### 3.1 Membaca komentar Shopee Live: apakah ada API resmi?

**Ya, kemungkinan besar ada.** Shopee Open Platform v2 punya modul `livestream` untuk region Indonesia:

| Kebutuhan | Endpoint |
|---|---|
| Buat, mulai, akhiri sesi | `create_session`, `start_session`, `end_session`, `get_session_detail` |
| Alamat RTMP untuk push video | `get_session_detail` → `stream_url_list` (`push_url`, `push_key`, `domain_id`) |
| Baca komentar | `get_latest_comment_list` (session_id, offset, page_size → username, comment, user_id) |
| Balas / blokir komentar | `post_comment`, `ban_user_comment`, `unban_user_comment` |
| Keranjang dan produk yang disorot | `add_item_list`, `update_show_item`, `get_show_item`, dll. |
| Metrik | `get_session_metric`, `get_session_item_metric` |

Yang belum pasti dan harus dicek di minggu 1:

| Risiko | Dampak | Mitigasi |
|---|---|---|
| Aplikasi kita belum punya izin modul livestream (pesan error "You do not have permission to livestream") | Komponen 3 dan alur RTMP terblokir | **Hari pertama:** daftar/upgrade aplikasi di Shopee Open Platform, ajukan izin livestream, hubungi account manager Shopee. |
| Rate limit dan cara paging komentar tidak terdokumentasi (offset, tanpa cursor/timestamp) | Komentar terlewat atau terbaca dua kali; batas 2 detik terlampaui | Deduplikasi per (user_id, teks, waktu); ukur rate limit di akun uji; atur interval poll adaptif. |
| Event "penonton baru masuk" mungkin tidak tersedia di API | Fitur sapa penonton baru tidak bisa persis | Sapa saat seseorang pertama kali berkomentar atau menyukai, atau dari perubahan jumlah penonton di metrik. |
| Hanya satu sesi aktif per toko | Tidak bisa uji paralel di toko yang sama | Pakai akun percobaan terpisah (sesuai aturan 6). |
| **Tidak dipakai:** scraping web/aplikasi atau membajak sesi login penjual | Melanggar ketentuan, rawan diblokir | Tidak masuk rencana. Kalau API ditolak, proyek berhenti di demo sampai izin keluar. |

### 3.2 Risiko lain

| Risiko | Tingkat | Mitigasi |
|---|---|---|
| **Izin live AI dari Shopee belum keluar.** Help Center Shopee ID menyebut program AI yang belum ditinjau dan disetujui Shopee dihitung pelanggaran; ada juga larangan host yang hanya bersuara tanpa menunjukkan identitas. | Tinggi | Aturan 6 brief sudah benar: semua uji di akun percobaan, `is_test` di `create_session`. Ajukan persetujuan sejak minggu 1, dengan contoh label AI dan persetujuan host. |
| **Latensi 2 detik.** Anggaran kasar: poll 0,5 s + LLM token pertama 0,5 sampai 1,2 s + TTS suara pertama 0,3 s + render avatar 0,3 sampai 0,8 s. Ditambah jeda CDN Shopee 3 sampai 8 s yang terlihat penonton. | Tinggi | Definisikan target sebagai "komentar terbaca sampai suara keluar dari server ≤ 2 dtk (p90)". Streaming di semua tahap; kalimat pembuka cepat ("Oke Kak Rina, ...") sambil jawaban lengkap disusun. |
| **AI mengarang fakta (halusinasi).** | Tinggi | Jawaban hanya lewat tool KB + validator fakta deterministik + fallback "dicek admin" + set uji pertanyaan jebakan yang wajib lulus 100% sebelum tayang. |
| Data KB basi (stok habis tapi AI bilang ada) | Sedang | Sinkron stok lebih sering untuk produk yang sedang dibahas (tiap 1 sampai 2 menit); jawaban stok pakai kalimat aman ("stok masih ada, buruan ya") tanpa angka kalau data > 15 menit. |
| Stream putus di tengah malam (vendor, jaringan, token kedaluwarsa) | Sedang | Health check tiap 10 detik, reconnect otomatis, notifikasi ke admin piket (Telegram/WhatsApp), refresh token terjadwal. |
| Kerusakan atau ketidakwajaran avatar setelah berjam-jam (drift, artefak) | Sedang | Uji stabilitas 8 jam di Tahap 1; restart terjadwal di jeda segmen. |
| Konten tidak pantas dari komentar (provokasi, SARA, pertanyaan di luar produk) | Sedang | Filter, daftar topik yang ditolak dengan sopan, `ban_user_comment` lewat dashboard. |
| Vendor lock-in / perubahan harga vendor | Sedang | Adapter avatar dan TTS sebagai antarmuka; LiveTalking sebagai cadangan. |
| Wajah dan suara sintetis (aturan 4 dan 5) | Sedang | Lisensi tertulis dari vendor: eksklusif untuk toko ini dan tidak dibuat dari orang tertentu. Satu avatar terikat satu `shop_id` di konfigurasi dan dicek saat sesi dibuat. Konfirmasi ke Shopee bahwa host sintetis berlabel AI diterima. |
| Kebocoran kredensial toko | Sedang | Secret manager + KMS, akses minimal, `gitleaks`, rotasi kunci. |

---

## 4. Estimasi Waktu per Tahap

| Tahap | Brief | Estimasi kami | Isi dan keluaran | Bergantung pada |
|---|---|---|---|---|
| 0. Persiapan (paralel dengan Tahap 1) | — | 2 sampai 3 hari | Cek izin modul livestream di aplikasi Shopee yang sudah ada, ajukan izin live AI, akun percobaan, akses ERP, 3 sampai 5 rekaman live terbaik | Shopee, tim toko |
| 1. Uji vendor | 1 minggu | **1 sampai 1,5 minggu** | Uji 3 vendor + pembanding dengan naskah yang sama; uji TTS; laporan skor, latensi, cara masuk Shopee, biaya 24 jam; rekomendasi 1 vendor | Akses trial vendor (Syntopia dan BocaLive biasanya lewat sales) |
| 2. KB + balas komentar | 1 minggu | **1,5 sampai 2 minggu** | Sinkron KB, connector Shopee, mesin balas dengan validator, set uji 200+ pertanyaan, demo di akun percobaan | Izin API livestream |
| 3. Alur + dashboard + label AI | 1 minggu | **1,5 minggu** | Orchestrator, mesin naskah, compositor + label, dashboard (ambil alih, stop darurat, log) | Vendor terpilih |
| 4. Pilot 22.00 sampai 08.00 + laporan | 1 minggu | **1 minggu + 3 hari laporan** | 7 malam pilot dengan admin piket, perbaikan harian, laporan perbandingan dengan live manusia | Izin live AI Shopee (kalau belum keluar, pilot tetap di akun percobaan dan laporan hanya berisi metrik teknis) |
| **Total** | 4 minggu | **5 sampai 6 minggu** | | |

Laporan progres singkat dan link demo diberikan di akhir setiap tahap, sesuai brief.

---

## 5. Keputusan yang Dibutuhkan dari Pemilik Proyek

1. ~~Akun Shopee Open Platform~~: **sudah ada.** Masih perlu: kontak account manager Shopee, dan apakah modul livestream sudah aktif.
2. **Sumber data produk:** ERP apa yang dipakai (atau cukup dari Shopee Seller API)?
3. ~~Host~~: **tidak ada**, dipakai wajah dan suara sintetis (bagian 1.5). Masih perlu: arahan karakter (usia, gender, gaya berpakaian, nada suara).
4. **Anggaran:** setujui plafon Rp75 juta per bulan dan biaya satu kali Rp25 sampai 50 juta (bagian 2.1)?
5. **Model LLM:** setuju mulai dengan Claude Opus 5.5 dan memutuskan turun model hanya berdasarkan hasil ukur di Tahap 2?
6. **Admin piket** untuk pilot malam (22.00 sampai 08.00): siapa yang memantau dashboard?

---

## Sumber

- Dokumentasi SDK komunitas Shopee, modul livestream (menautkan ke `open.shopee.com/documents/v2/v2.livestream.*`): https://github.com/congminh1254/shopee-sdk/blob/main/docs/managers/livestream.md
- Ketentuan streaming Shopee Live Indonesia (Help Center): https://help.shopee.co.id/4/article/130278-%5BShopee-Live%5D-Apa-saja-ketentuan-streaming-di-Shopee-Live
- Panduan AI di Shopee Live (Malaysia): https://seller.shopee.com.my/edu/article/25071/using-AI-on-Shopee-Live
- Kebijakan live AI menurut Syntopia: https://syntopia.ai/is-ai-live-selling-allowed-on-shopee/
- Harga HeyGen / LiveAvatar (pihak ketiga): https://www.heygen.com/blog/best-real-time-ai-avatar-platforms , https://anam.ai/blog/heygen-pricing
- Harga Syntopia (pihak ketiga): https://www.gappsy.com/tools/syntopia/ , https://aimojo.io/tools/syntopia/ , https://ecommerceguide.com/apps/syntopia/
- BocaLive: https://www.g2.com/products/bocalive/discuss , https://eliteai.tools/tool/bocalive
- LiveTalking: https://github.com/lipku/LiveTalking
- go-live-stream-ai: https://github.com/sanduword/go-live-stream-ai
- Harga Claude API: daftar harga resmi Anthropic (Opus 5.5 $4/$20, Sonnet 5.5 $2/$10, Haiku 5.5 $0,10/$0,50 per juta token input/output)
