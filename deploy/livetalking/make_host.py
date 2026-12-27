"""Buat host realistis dari foto atau video wajah. Jalankan di container livetalking (lihat deploy/DEPLOY.md bagian 6).

  python make_host.py /berkas/rani.png --id rani --name Rani --gender perempuan --origin Jakarta --asal ai

Aturan 5: hanya wajah buatan AI yang tidak meniru siapa pun, atau orang yang sudah menandatangani persetujuan.
Video menghasilkan gerak kepala yang alami. Dari foto, kepala diam dan hanya mulut yang bergerak.
"""

import argparse
import json
import os
import pickle
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

W, H, FPS, MAX_SEC = 720, 1280, 25, 12  # semua frame disimpan di RAM: 12 detik kira-kira 1,7 GB
ROOT = Path(os.environ.get("AVATAR_DIR", "/app/data/avatars"))


def base_video(src: Path, out: Path) -> None:
    """Video dasar 9:16. Foto diberi gerak kamera sangat halus yang kembali ke posisi awal."""
    fill = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1"
    if src.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
        n = 10 * FPS
        zoom = f"1.03+0.012*sin(2*PI*on/{n})"
        vf = (f"scale={2 * W}:{2 * H}:force_original_aspect_ratio=increase,crop={2 * W}:{2 * H},"
              f"zoompan=z='{zoom}':x='iw/2-iw/zoom/2+5*sin(2*PI*on/{n})':y='ih/2-ih/zoom/2':d={n}:s={W}x{H}:fps={FPS},setsar=1")
        inp, limit = ["-i", str(src)], ["-frames:v", str(n)]
    else:
        vf, inp, limit = f"fps={FPS}," + fill, ["-i", str(src)], ["-t", str(MAX_SEC)]
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *inp, "-an", "-vf", vf, *limit, "-c:v", "libx264", "-crf", "12",
                    "-pix_fmt", "yuv420p", str(out)], check=True)


def generate(video: Path, name: str, save: Path) -> None:
    if os.environ.get("LIVETALKING_MODEL", "musetalk") == "wav2lip":
        from avatars.wav2lip.genavatar import generate_avatar

        generate_avatar(str(video), name, str(save), img_size=256)
        return
    from avatars.musetalk.genavatar import generate_avatar

    generate_avatar(str(video), name, str(save))
    with open(save / name / "coords.pkl", "rb") as f:
        if any(tuple(c) == (0.0, 0.0, 0.0, 0.0) for c in pickle.load(f)):
            raise ValueError("wajah tidak terlihat di sebagian gambar")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("file", type=Path)
    p.add_argument("--id", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--gender", default="", choices=["", "perempuan", "laki-laki"])
    p.add_argument("--origin", default="Indonesia")
    p.add_argument("--look", default="")
    p.add_argument("--asal", required=True, choices=["ai", "izin-tertulis"],
                   help="ai = wajah buatan AI; izin-tertulis = orang sungguhan yang sudah menandatangani persetujuan")
    a = p.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,38}", a.id):
        sys.exit("--id hanya huruf kecil, angka, - dan _")
    if not a.file.is_file():
        sys.exit(f"Berkas tidak ada: {a.file}")
    if (ROOT / a.id).exists():
        sys.exit(f"Host {a.id} sudah ada. Pakai --id lain.")
    ROOT.mkdir(parents=True, exist_ok=True)
    # Dikerjakan di folder sementara: dashboard baru melihat host ini setelah semuanya selesai.
    with tempfile.TemporaryDirectory(prefix=".buat-", dir=ROOT) as t:
        tmp = Path(t)
        base_video(a.file, tmp / "dasar.mp4")
        try:
            generate(tmp / "dasar.mp4", a.id, tmp)
        except Exception as e:
            sys.exit(f"Gagal membuat host. Pastikan satu wajah terlihat jelas dari depan di seluruh gambar.\nDetail: {e}")
        d = tmp / a.id
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(tmp / "dasar.mp4"), "-frames:v", "1", "-vf",
                        "scale=540:-2", "-q:v", "3", str(d / "photo.jpg")], check=True)
        (d / "host.json").write_text(json.dumps({"name": a.name, "gender": a.gender, "origin": a.origin, "look": a.look,
                                                 "asal": a.asal}, ensure_ascii=False), encoding="utf-8")
        shutil.move(str(d), str(ROOT / a.id))
    print(f"Host {a.name} siap. Pilih di dashboard, menu Pengaturan.")


if __name__ == "__main__":
    main()
