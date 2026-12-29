# lrmlive

AI Host Live 24 Jam (pilot Shopee). Kode utama di `livehost/`.

## Ringkasan

Otak dan penghubung untuk host AI live jualan: basis pengetahuan produk, mesin naskah,
mesin balas komentar, pengatur alur, compositor dengan label AI, dashboard admin, dan laporan.
Wajah dan suara memakai adapter (versi hemat: LiveTalking + Piper, open source).

Dokumen: [usulan arsitektur](docs/usulan-arsitektur.md) · [versi hemat](docs/versi-hemat.md) ·
[panduan per tahap](docs/panduan-tahap.md)

### Coba sekarang (tanpa akun, tanpa API key)

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
python -m livehost.main demo -v          # simulasi live + dashboard di http://127.0.0.1:8080
pytest                                   # 37 test, termasuk aturan wajib
```

Mode demo memakai Shopee tiruan, LLM tiruan berbasis aturan, host studio yang bergerak, dan tanpa suara.
Login dashboard: nama pengguna `admin`, password dicetak di terminal. `--llm claude` memakai Claude sungguhan (butuh `ANTHROPIC_API_KEY`).

### Struktur

| Modul | Isi | Brief |
|---|---|---|
| `livehost/kb/` | Sinkron produk, varian, harga, stok, voucher dari Shopee (+ CSV ERP, + file manual admin); fakta basi > 15 menit tidak diberikan ke AI | Komponen 1 |
| `livehost/brain/script.py` | Naskah per segmen (detail, klip, CTA, voucher, jeda), gaya dari transkrip, anti-ulang 2 jam | Komponen 2 |
| `livehost/brain/replies.py`, `triage.py` | Pilih komentar, jawab dari fakta, sebut nama, teruskan ke admin bila tidak tahu | Komponen 3 |
| `livehost/brain/validator.py` | Penjaga deterministik: angka, promo, stok, retur, klaim harus ada di fakta | Aturan 1 |
| `livehost/show/orchestrator.py` | Rotasi produk, klip demo, obrolan tanpa jeda, sapaan, CTA, voucher, menyambung pertanyaan ke obrolan, stop darurat | Komponen 4 |
| `livehost/media/compositor.py` | Avatar + klip + banner + label AI konstan di setiap frame -> RTMP | Aturan 2 & 3 |
| `livehost/media/speech.py` | Adapter TTS (Piper) dan avatar (LiveTalking) | Pendukung |
| `livehost/media/characters.py`, `stage.py` | 4 host wanita realistis buatan AI di studio, sendirian atau berdua, tanpa GPU | Aturan 3, 4 & 5 |
| `livehost/media/rig.py`, `acting.py`, `lips.py` | Animasi rangka: foto host digerakkan tulang (badan, leher, kepala, bahu, tangan, rambut), sifat gerak tiap host, dan bentuk bibir dari suara | Aturan 3 |
| `livehost/shopee/` | Klien Open Platform v2 (tanda tangan HMAC, token terenkripsi, endpoint livestream) + tiruan | Pendukung |
| `livehost/dashboard/` | Pantau, komentar tak terjawab, ambil alih, stop darurat, log ucapan + fakta, laporan | Komponen 5 |
| `livehost/reports.py` | GMV per jam, konversi, tonton, komentar terjawab, latensi; AI vs manusia | Komponen 6 |
| `tools/bench_speech.py` | Ukur latensi dan dengar logat TTS/avatar | Tahap 1 |
| `deploy/livetalking/` | Host realistis di mesin GPU: LiveTalking, pengatur host, pembuat host dari foto/video | Aturan 4 & 5 |
| `deploy/` | Docker Compose untuk satu VPS GPU, rahasia lewat file | Aturan 7 |

### Aturan wajib di kode

1. Hanya dari basis pengetahuan: fakta ber-id + validator di luar LLM; gagal -> "aku cek ke admin dulu" dan masuk dashboard.
2. Label AI: konstanta di `compositor.py`, tidak ada pengaturan untuk mematikannya (`tests/test_label.py`).
3. Real time: audio disintesis tiap ucapan, tanpa cache; avatar putus -> berhenti, tidak memutar rekaman.
4. Satu host hanya untuk satu toko: tabel `host_shop`, dicek saat live dimulai dan saat pemilik memilih host. Satu toko boleh punya banyak host supaya tiap live berganti. Host mesin GPU memakai `avatar_binding` (unik dua arah).
5. Wajah & suara: dipakai aset sintetis (bukan orang nyata); simpan lisensi eksklusifnya.
6. Sesi Shopee selalu `is_test` kecuali `ALLOW_MAIN_SHOP=true` dan nomor izin diisi.
7. Rahasia dari env/file (`*_FILE`), token toko terenkripsi, `.gitignore` + gitleaks.
