"""Tahap 1: ukur latensi suara (TTS) dan avatar dengan naskah Indonesia yang sama.

Contoh:
  python tools/bench_speech.py --tts piper --piper-model /models/id_ID-news_tts-medium.onnx
  python tools/bench_speech.py --tts piper --piper-model ... --avatar livetalking --livetalking-url http://gpu:8010

Hasil: CSV per kalimat (waktu sintesis, durasi audio, waktu kirim ke avatar) +
ringkasan p50/p90. Dengarkan juga keluarannya untuk menilai logat (skor 1-5 di
docs/tahap-1-uji-vendor.md).
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from livehost.media.speech import LiveTalkingAvatar, NullAvatar, NullTTS, PiperTTS  # noqa: E402
from livehost.textutil import speakable  # noqa: E402

SENTENCES = [
    "Halo kakak-kakak, selamat datang di live kami malam ini!",
    "Kak Rina, kaos hitam ukuran M harganya Rp59.000 ya, stoknya masih ada.",
    "Yuk langsung klik keranjang kuning, checkout sekarang mumpung lagi live.",
    "Bahannya cotton combed 30s, adem dan tidak menerawang.",
    "Kak Joko, pertanyaannya aku cek ke admin dulu ya, ditunggu sebentar.",
    "Jangan lupa pakai voucher LIVEMALAM, potongan Rp10.000 untuk belanja minimal Rp100.000.",
    "Retur bisa dalam 3 hari setelah barang diterima lewat fitur Pengembalian di Shopee.",
    "Ada yang mau tanya ukuran? Tulis aja di kolom komentar ya kak.",
]


async def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--tts", choices=["piper", "null"], default="null")
    p.add_argument("--piper-bin", default="piper")
    p.add_argument("--piper-model", default="")
    p.add_argument("--avatar", choices=["livetalking", "null"], default="null")
    p.add_argument("--livetalking-url", default="http://127.0.0.1:8010")
    p.add_argument("--out", default="bench_speech.csv")
    p.add_argument("--save-wav", default="", help="folder untuk menyimpan audio agar bisa didengar")
    a = p.parse_args()

    tts = PiperTTS(a.piper_bin, a.piper_model) if a.tts == "piper" else NullTTS()
    avatar = LiveTalkingAvatar(a.livetalking_url) if a.avatar == "livetalking" else NullAvatar(0)
    rows = []
    for i, text in enumerate(SENTENCES):
        t0 = time.monotonic()
        clip = await tts.synth(speakable(text))
        t_tts = time.monotonic() - t0
        if a.save_wav:
            Path(a.save_wav).mkdir(parents=True, exist_ok=True)
            Path(a.save_wav, f"{i:02d}.wav").write_bytes(clip.wav)
        t1 = time.monotonic()
        await avatar.speak(clip)
        t_avatar = time.monotonic() - t1
        rows.append({"i": i, "text": text, "tts_ms": int(t_tts * 1000), "audio_sec": round(clip.duration, 2),
                     "avatar_total_ms": int(t_avatar * 1000), "rtf": round(t_tts / max(clip.duration, 0.01), 3)})
        print(f"{i:02d} tts={rows[-1]['tts_ms']}ms audio={rows[-1]['audio_sec']}s rtf={rows[-1]['rtf']}")
    with open(a.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    tts_ms = sorted(r["tts_ms"] for r in rows)
    print(f"\nTTS p50={statistics.median(tts_ms)}ms p90={tts_ms[int(0.9 * (len(tts_ms) - 1))]}ms -> {a.out}")


if __name__ == "__main__":
    asyncio.run(main())
