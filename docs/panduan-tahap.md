# Panduan per Tahap

Status kode: semua komponen 1 sampai 6 sudah ada dan teruji dengan simulasi (36 test).
Yang belum bisa dikerjakan dari sini butuh akun, GPU, atau keputusan Anda; daftarnya di
setiap tahap di bawah, ditandai **[Anda]**.

---

## Tahap 1 — Uji suara & avatar (versi hemat)

Tujuan: membuktikan LiveTalking + suara open source cukup layak, dan mengukur GPU terkecil.

1. **[Anda]** Sewa VPS GPU per jam (RTX 3060 12 GB untuk wav2lip, RTX 3080 Ti/4090/L4 untuk MuseTalk).
2. Pasang LiveTalking sesuai README-nya; siapkan avatar dari **wajah sintetis** (aturan 5).
3. Pasang Piper + model suara bahasa Indonesia. **Cek lisensi model card suara** sebelum dipakai komersial.
4. Ukur dan dengarkan:
   ```bash
   python tools/bench_speech.py --tts piper --piper-model /models/<suara>.onnx \
       --avatar livetalking --livetalking-url http://127.0.0.1:8010 --save-wav out_wav
   ```
5. Isi lembar nilai:

| Kriteria | Skor 1–5 | Catatan |
|---|---|---|
| Logat & kejelasan bahasa Indonesia | | |
| Sinkron bibir | | |
| Kewajaran gerak | | |
| Latensi TTS p90 (target < 400 ms per kalimat) | | |
| Stabil 8 jam tanpa putus | | |
| Lisensi komersial model avatar & suara jelas | | |
| Biaya GPU per bulan (24 jam) | | |

Keluaran: rekomendasi (lanjut versi hemat, atau ganti suara/avatar ke berbayar).

## Tahap 2 — Basis pengetahuan + balas komentar di akun percobaan

1. **[Anda]** Pastikan modul livestream aktif di aplikasi Shopee Open Platform Anda (`v2.livestream.*`).
2. Rahasia: ikuti `deploy/README-secrets.md`.
3. Otorisasi toko percobaan:
   ```bash
   python -m livehost.main shopee-auth-url       # buka URL, login toko percobaan
   python -m livehost.main shopee-auth <code>    # code dari URL redirect
   python -m livehost.main sync                  # tarik produk, varian, stok, voucher
   ```
4. Salin `data/kb_manual.example.json` -> `data/kb_manual.json`, isi kebijakan retur/ongkir/COD dan klaim yang boleh.
5. Gaya bicara: taruh 3–5 transkrip live terbaik di `data/transcripts/`, lalu
   `python -m livehost.main style-guide data/transcripts/*.txt`; periksa `data/style_guide.md`.
6. **Cocokkan dengan dokumen resmi Shopee** (dokumentasi yang dipakai adalah SDK komunitas):
   - nama parameter & metode HTTP tiap endpoint `livestream` di `livehost/shopee/client.py`,
   - bentuk respons `get_latest_comment_list` (nama field komentar, ada `comment_id`/`create_time`?),
   - rate limit polling komentar (default tiap 1 detik, `COMMENT_POLL_INTERVAL`),
   - cara menggabungkan `push_url` + `push_key` (`push_address()`).
7. Uji set pertanyaan (harga, stok, ongkir, retur, voucher, klaim kesehatan, di luar topik). Target: 0 jawaban
   mengarang; semua yang tidak ada fakta -> diteruskan ke admin.
8. Bandingkan model: `LLM_MODEL=claude-opus-5-5` vs `claude-haiku-5-5` (versi hemat). Lihat `ready_p90_ms`
   di laporan. **[Anda]** memutuskan model.

## Tahap 3 — Alur + dashboard + label AI

Sudah ada di kode. Yang dikerjakan di tahap ini:
1. Jalankan `docker compose` di VPS GPU (lihat `deploy/docker-compose.yml`).
2. Dashboard hanya di localhost; buka dari luar lewat Cloudflare Tunnel / Tailscale.
3. Klip demo: taruh file di `data/clips/`, daftarkan di `kb_manual.json` (`"clip"`).
4. Uji stop darurat, ambil alih, jeda/lanjut, blokir pengguna, di sesi uji.
5. Cek visual label AI di aplikasi Shopee (penonton) dan di rekaman layar.

## Tahap 4 — Pilot 22.00–08.00

1. **[Anda]** Izin live AI Shopee. Selama belum keluar, pilot tetap di sesi uji (otomatis).
   Setelah keluar: `ALLOW_MAIN_SHOP=true` dan `SHOPEE_AI_LIVE_APPROVAL_REF=<nomor izin>`.
2. **[Anda]** Admin piket memantau dashboard; notifikasi peringatan tampil di dashboard.
3. Jalankan: `python -m livehost.main run --title "Live Malam"` (atau `docker compose up -d app`) jam 22.00,
   stop darurat / hentikan jam 08.00. Penjadwalan: cron di VPS.
4. Catat sesi live manusia sebagai pembanding:
   `python -m livehost.main add-human-session --start 2027-01-10T19:00+07:00 --end 2027-01-10T22:00+07:00 --metrics '{"viewers": 300}'`
5. Laporan: dashboard -> "laporan" (CSV per jam), dan `GET /api/compare` untuk AI vs manusia.

---

## Templat laporan progres (akhir tiap tahap)

```
Tahap: _   Tanggal: _
Selesai: ...
Hasil ukur: (latensi p50/p90, tingkat jawab, jawaban ditolak validator, uptime)
Masalah & keputusan yang dibutuhkan: ...
Link demo: ...
```
