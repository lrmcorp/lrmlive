"""Obrolan pengisi: dipakai saat naskah berikutnya belum selesai ditulis, supaya host tidak pernah mendadak diam.

Topik utamanya ditulis LLM (segment "topic"). Kalimat di sini hanya cadangan untuk beberapa detik itu, jadi tidak
menyebut fakta, harga, manfaat, atau stok apa pun, dan tidak mengaku punya pengalaman sebagai manusia.
"""

from __future__ import annotations

import random

# Mengajak penonton menulis komentar: tidak dipakai di mode satu arah.
ASKING = [
    "Ngomong-ngomong, Kakak nonton dari kota mana nih? Tulis di komentar ya.",
    "Sambil jalan, aku mau tanya deh, Kakak biasanya belanja buat diri sendiri atau buat kado?",
    "Coba tulis di komentar, warna favorit Kakak apa sih?",
    "Eh, Kakak lebih suka model yang simpel, atau yang ramai sekalian?",
    "Yang baru gabung, sapa dulu dong di komentar, biar kita kenalan.",
    "Aku penasaran, Kakak lagi nonton sambil ngapain nih?",
    "Kalau ada yang mau dilihat lebih jelas, tulis aja ya, nanti aku bahas.",
    "Kakak tim belanja pagi, atau tim belanja malam sebelum tidur?",
    "Menurut Kakak, kado yang paling berkesan itu yang seperti apa?",
    "Siapa di sini yang suka cocokin warna aksesori sama baju? Coba cerita ya.",
]
TELLING = [
    "Nah, sambil lanjut, yang baru masuk selamat datang ya, santai aja dulu di sini.",
    "Pelan-pelan aja lihatnya ya Kak, nggak usah buru-buru.",
    "Setelah ini aku tunjukin yang lain juga, jadi jangan ke mana-mana dulu.",
    "Buat yang lagi istirahat, pas banget, temenin aku ngobrol sebentar di sini.",
    "Oh iya, detail lengkapnya bisa Kakak cek juga di halaman produknya ya.",
    "Aku senang deh ditemenin sampai sini, makasih ya Kakak-kakak.",
    "Kalau lagi bingung pilih, mulai dari yang paling sering Kakak pakai aja dulu.",
    "Kita lanjut sedikit-sedikit ya, biar enak nyimaknya.",
]
# Pembuka saat pertanyaan harus dicek ke admin; jawaban biasa disambung sendiri oleh LLM.
BRIDGES = ["Oh iya, ini ada yang tanya.", "Eh, ini ada pertanyaan masuk.", "Nah, ini ada yang nanya juga."]


def filler(is_repeat, asking: bool) -> str | None:
    """Satu kalimat pengisi yang belum diucapkan belakangan ini, atau None kalau semuanya sudah terpakai."""
    pool = [t for t in TELLING + (ASKING if asking else []) if not is_repeat(t)]
    return random.choice(pool) if pool else None
