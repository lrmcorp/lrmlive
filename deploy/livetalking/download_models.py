"""Unduh model yang dibutuhkan LiveTalking + MuseTalk (kira-kira 4 GB) ke folder models/. Aman dijalankan ulang.

Versi dikunci supaya hasilnya selalu sama. Lisensi: MuseTalk dan sd-vae MIT, whisper Apache-2.0, face-parse WTFPL.
"""

import sys
import urllib.request
from pathlib import Path

HF = "https://huggingface.co/{}/resolve/{}/{}"
MUSE = ("TMElyralab/MuseTalk", "b32b9e5e6dcb70f4c9206ca35d094a6e9eec5975")
VAE = ("stabilityai/sd-vae-ft-mse", "31f26fdeee1355a5c34592e401dd41e45d25a493")
WHISPER = ("openai/whisper-tiny", "169d4a4341b33bc18d8881c4b69c2e104e1cc0af")
PARSE = ("ManyOtherFunctions/face-parse-bisent", "0073b233a5a3c4b1377d4dbf49245017938a72b5")
FILES = {
    "musetalkV15/unet.pth": HF.format(*MUSE, "musetalkV15/unet.pth"),
    "musetalkV15/musetalk.json": HF.format(*MUSE, "musetalkV15/musetalk.json"),
    "sd-vae/config.json": HF.format(*VAE, "config.json"),
    "sd-vae/diffusion_pytorch_model.safetensors": HF.format(*VAE, "diffusion_pytorch_model.safetensors"),
    "whisper/config.json": HF.format(*WHISPER, "config.json"),
    "whisper/model.safetensors": HF.format(*WHISPER, "model.safetensors"),
    "whisper/preprocessor_config.json": HF.format(*WHISPER, "preprocessor_config.json"),
    "face-parse-bisent/79999_iter.pth": HF.format(*PARSE, "79999_iter.pth"),
    "face-parse-bisent/resnet18-5c106cde.pth": HF.format(*PARSE, "resnet18-5c106cde.pth"),
    "torch/hub/checkpoints/s3fd-619a316812.pth": "https://www.adrianbulat.com/downloads/python-fan/s3fd-619a316812.pth",
}


def main(root: Path) -> None:
    for name, url in FILES.items():
        dst = root / name
        if dst.exists():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        print("mengunduh", name, flush=True)
        part = dst.with_suffix(".part")
        with urllib.request.urlopen(url, timeout=60) as r, open(part, "wb") as f:
            want = int(r.headers.get("Content-Length") or 0)
            while b := r.read(1 << 20):
                f.write(b)
            if want and f.tell() != want:
                sys.exit(f"{name} terpotong, jalankan lagi")
        part.replace(dst)
    print("Semua model siap.")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "/app/models"))
