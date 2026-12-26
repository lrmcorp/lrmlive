"""Ubah foto wajah buatan AI menjadi berkas host studio (livehost/media/hosts/<id>/). Dipakai sekali per wajah.

Jalankan di folder LiveTalking yang modelnya sudah diunduh (deploy/livetalking/download_models.py), CPU cukup:

  python /path/lrmlive/tools/make_photo_host.py foto.png vania --matte BiRefNet.onnx --voice contoh.wav \
    --landmarks face_landmarker.task

--landmarks  model titik wajah MediaPipe (Apache-2.0, pip install mediapipe; storage.googleapis.com/mediapipe-models)
--matte  model pemisah latar BiRefNet (MIT, huggingface.co/onnx-community/BiRefNet-ONNX, onnx/model.onnx)
--voice  WAV orang bicara beberapa detik; hanya untuk memunculkan bentuk mulut, suaranya tidak disimpan

host.json (nama, sifat, dan seterusnya) ditulis tangan lebih dulu; alat ini mengisi letak wajah, mulut, dan mata.
Aturan 5: hanya wajah buatan AI yang tidak meniru siapa pun, atau orang yang sudah menandatangani persetujuan.
"""

import argparse
import json
import os
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, os.getcwd())
W, H = 720, 1280
JAW, CHIN, NOSE, BRIDGE, INNER = (234, 454), 152, 2, 195, (13, 14)
LIPS = [61, 185, 40, 39, 37, 0, 267, 269, 270, 409, 291, 375, 321, 405, 314, 17, 84, 181, 91, 146]
EYES = (([33, 246, 161, 160, 159, 158, 157, 173, 133], [33, 7, 163, 144, 145, 153, 154, 155, 133]),
        ([362, 398, 384, 385, 386, 387, 388, 466, 263], [362, 382, 381, 380, 374, 373, 390, 249, 263]))


def matte(img: np.ndarray, model: str) -> np.ndarray:
    import onnxruntime as ort

    x = cv2.cvtColor(cv2.resize(img, (1024, 1024), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB).astype(np.float32) / 255
    x = ((x - [.485, .456, .406]) / [.229, .224, .225]).transpose(2, 0, 1)[None].astype(np.float32)
    s = ort.InferenceSession(model, providers=["CPUExecutionProvider"])
    y = s.run(None, {s.get_inputs()[0].name: x})[0][0, 0]
    if y.min() < 0 or y.max() > 1:
        y = 1 / (1 + np.exp(-y))
    y = cv2.resize(y, (img.shape[1], img.shape[0]), interpolation=cv2.INTER_LINEAR)
    y = np.clip((y - .3) / .6, 0, 1)  # buang sisa samar latar lama di tepi rambut
    k = cv2.getStructuringElement
    core = cv2.morphologyEx(y, cv2.MORPH_OPEN, k(cv2.MORPH_ELLIPSE, (15, 15)))
    y = np.minimum(y, cv2.dilate(core, k(cv2.MORPH_ELLIPSE, (5, 5))))  # serpihan rak di balik rambut
    _, lab, stat, _ = cv2.connectedComponentsWithStats((y > 0).astype(np.uint8))
    return np.where(lab == 1 + stat[1:, cv2.CC_STAT_AREA].argmax(), y, 0).astype(np.float32)


def foreground(img: np.ndarray, a: np.ndarray, r: int = 45) -> np.ndarray:
    """Buang warna latar lama dari helai rambut dan tepi baju (Forte, "Approximate Fast Foreground Colour Estimation")."""
    im, al = img.astype(np.float32) / 255, a[..., None].astype(np.float32)
    f = im
    for k in (2 * r + 1, 7):
        blur_a = cv2.blur(al, (k, k))[..., None]
        fg = cv2.blur(f * al, (k, k)) / (blur_a + 1e-5)
        bg = cv2.blur(im * (1 - al), (k, k)) / (1 - blur_a + 1e-5)
        f = np.clip(fg + al * (im - al * fg - (1 - al) * bg), 0, 1)
    return (f * 255).round().astype(np.uint8)


def arms(a: np.ndarray, chin_y: int) -> np.ndarray:
    """Foto yang memotong lengan diberi tepi lembut yang melebar pelan dari bahu, supaya tidak terpotong di batas gambar."""
    out = a.copy()
    for side in (0, 1):
        s = out[:, ::-1] if side else out
        rows = np.where((s[chin_y:, :6].mean(1) > .5))[0]
        if not len(rows):
            continue
        top = chin_y + rows[0]
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        edge = 14 * np.clip((yy - top + 60) / 160, 0, 1)
        s *= np.where(edge > 0, np.clip((xx - edge) / 3, 0, 1), 1)
    return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("photo", type=Path)
    p.add_argument("id")
    p.add_argument("--matte", required=True)
    p.add_argument("--voice", required=True)
    p.add_argument("--landmarks", required=True)
    p.add_argument("--check", type=Path, help="simpan lembar periksa di folder ini")
    a = p.parse_args()
    dst = Path(__file__).resolve().parents[1] / "livehost/media/hosts" / a.id
    info = json.loads((dst / "host.json").read_text(encoding="utf-8"))

    import mediapipe as mp
    import soundfile as sf
    import torch
    from mediapipe.tasks.python import BaseOptions, vision

    torch.set_grad_enabled(False)
    from avatars.musetalk.utils.utils import load_all_model
    from avatars.musetalk.whisper.audio2feature import Audio2Feature

    img = cv2.imread(str(a.photo))
    k = max(W / img.shape[1], H / img.shape[0])
    img = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)
    y0, x0 = (img.shape[0] - H) // 2, (img.shape[1] - W) // 2
    img = img[y0:y0 + H, x0:x0 + W]

    finder = vision.FaceLandmarker.create_from_options(
        vision.FaceLandmarkerOptions(base_options=BaseOptions(model_asset_path=a.landmarks), num_faces=1))

    def marks(im):
        rgb = np.ascontiguousarray(cv2.cvtColor(im, cv2.COLOR_BGR2RGB))
        found = finder.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)).face_landmarks
        if not found:
            sys.exit("Wajah tidak ditemukan. Pakai foto dengan satu wajah menghadap kamera.")
        return np.array([[q.x * im.shape[1], q.y * im.shape[0]] for q in found[0]], np.float32)

    lm = marks(img)
    alpha = arms(matte(img, a.matte), int(lm[CHIN][1]))
    fg = foreground(img, alpha)

    # Bentuk mulut dari MuseTalk
    chin, mid = lm[CHIN][1], lm[BRIDGE][1]
    bx0, bx1 = int(lm[:, 0].min()), int(lm[:, 0].max())
    by0, by1 = int(max(0, 2 * mid - chin)), int(min(chin + 10, H))
    cache = a.check / f"{a.id}-mulut.npy" if a.check else None
    if cache and cache.exists():
        mouths = np.load(cache)
    else:
        vae, unet, pe = load_all_model(device=torch.device("cpu"))
        vae.vae.float(), unet.model.float(), pe.float()
        if hasattr(vae, "_use_float16"):
            vae._use_float16 = False
        wav, sr = sf.read(a.voice)
        wav = np.interp(np.arange(int(len(wav) * 16000 / sr)) * sr / 16000, np.arange(len(wav)), wav).astype(np.float32)
        a2f = Audio2Feature(model_path="./models/whisper")
        feat = a2f.audio2feat(wav)
        chunks = [a2f.get_sliced_feature_sparse(feat, i)[0] for i in range(4, int(len(wav) / 16000 * 25) - 4, 3)]
        lat = vae.get_latents_for_unet(cv2.resize(img[by0:by1, bx0:bx1], (256, 256), interpolation=cv2.INTER_LANCZOS4)).float()
        out = []
        for i in range(0, len(chunks), 8):
            c = pe(torch.from_numpy(np.stack(chunks[i:i + 8])).float())
            out += list(vae.decode_latents(unet.model(lat.repeat(len(c), 1, 1, 1), torch.tensor([0]), encoder_hidden_states=c).sample))
        mouths = np.stack(out).astype(np.uint8)
        if cache:
            a.check.mkdir(parents=True, exist_ok=True)
            np.save(cache, mouths)
    frames = []
    for f in mouths:
        im = img.copy()
        im[by0:by1, bx0:bx1] = cv2.resize(f, (bx1 - bx0, by1 - by0), interpolation=cv2.INTER_LANCZOS4)
        frames.append(im)
    face_w = float(np.linalg.norm(lm[JAW[1]] - lm[JAW[0]]))
    gap = np.array([np.linalg.norm(m[INNER[0]] - m[INNER[1]]) / face_w for m in map(marks, frames)])
    top = np.percentile(gap, 97)
    want = [top * v for v in (.22, .48, .74, 1.0)]
    pick = [int(np.abs(gap - g).argmin()) for g in want]

    # Area mulut dengan tepi lembut
    mw = lm[LIPS]
    mcx, mcy = mw[:, 0].mean(), (mw[:, 1].mean() + chin) / 2
    rx, ry = face_w * .40, (chin - lm[NOSE][1]) * .72
    m0 = [max(0, int(mcx - rx * 1.25)), int(mcy - ry * 1.25), min(W, int(mcx + rx * 1.25)), min(H, int(mcy + ry * 1.25))]
    yy, xx = np.mgrid[m0[1]:m0[3], m0[0]:m0[2]].astype(np.float32)
    d = np.sqrt(((xx - mcx) / rx) ** 2 + ((yy - mcy) / ry) ** 2)
    # Tidak melewati garis rahang: di sana warna kulit hasil model bertemu rambut atau hijab dan meninggalkan garis terang.
    face = np.zeros((H, W), np.uint8)
    cv2.fillConvexPoly(face, cv2.convexHull(lm.astype(np.int32)), 255)
    n = max(3, int(face_w * .035))
    face = cv2.GaussianBlur(cv2.erode(face, np.ones((n, n), np.uint8)), (0, 0), face_w * .012).astype(np.float32) / 255
    soft = np.clip((1.12 - d) / .3, 0, 1) * (alpha * face)[m0[1]:m0[3], m0[0]:m0[2]]

    def sharpen(new, ref):
        """MuseTalk bekerja di 256 px dan melembutkan kulit; tekstur pori dari foto asli dikembalikan di sekitar bibir."""
        hi = ref.astype(np.float32) - cv2.GaussianBlur(ref, (0, 0), 2.2).astype(np.float32)
        lips = np.zeros(ref.shape[:2], np.float32)
        cv2.fillPoly(lips, [(cv2.convexHull(mw.astype(np.float32)).reshape(-1, 2) - [m0[0], m0[1]]).astype(np.int32)], 1.)
        lips = cv2.GaussianBlur(cv2.dilate(lips, np.ones((13, 13))), (0, 0), 5)[..., None]
        soft_new = cv2.GaussianBlur(new, (0, 0), 1.2).astype(np.float32) * (1 - lips) + new.astype(np.float32) * lips
        crisp = new.astype(np.float32) + .7 * (new.astype(np.float32) - cv2.GaussianBlur(new, (0, 0), 1.6).astype(np.float32))
        return np.clip((soft_new + hi) * (1 - lips) + crisp * lips, 0, 255).astype(np.uint8)

    ref = img[m0[1]:m0[3], m0[0]:m0[2]]
    sheet = np.hstack([np.dstack([sharpen(frames[i][m0[1]:m0[3], m0[0]:m0[2]], ref), (soft * 255).astype(np.uint8)]) for i in pick])

    # Kedip: kulit kelopak atas ditarik turun menutupi mata
    both = lm[[i for eye in EYES for arc in eye for i in arc]]
    e0 = [int(both[:, 0].min() - face_w * .10), int(both[:, 1].min() - face_w * .15),
          int(both[:, 0].max() + face_w * .10), int(both[:, 1].max() + face_w * .10)]
    shut, ea = img.copy(), np.zeros((H, W), np.float32)
    for upper, lower in EYES:
        eu, el = lm[upper], lm[lower]
        cx, ex = (eu[0][0] + eu[-1][0]) / 2, abs(eu[-1][0] - eu[0][0]) / 2 * 1.22
        up = np.polyfit(eu[:, 0] - cx, eu[:, 1], 2)
        lo = np.polyfit(el[:, 0] - cx, el[:, 1], 2)
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        u = xx - cx
        yu, yl = np.polyval(up, u) - face_w * .012, np.polyval(lo, u) + face_w * .004
        lid = face_w * .055  # tinggi kelopak atas yang diregangkan
        s = np.clip((yy - (yu - lid)) / np.maximum(yl - yu + lid, 1), 0, 1)
        srcy = np.where((yy > yu - lid) & (yy < yl), yu - lid + s * lid * .98, yy).astype(np.float32)
        w = cv2.remap(img, xx, srcy, cv2.INTER_CUBIC)
        dark = np.exp(-((yy - yl) / (face_w * .008)) ** 2) * (np.abs(u) < ex * .92)  # garis bulu mata
        w = (w * (1 - .62 * dark[..., None])).astype(np.uint8)
        am = np.clip((1 - np.abs(u) / ex) / .18, 0, 1) * np.clip((yy - (yu - lid)) / 5, 0, 1) * np.clip((yl + face_w * .022 - yy) / 4, 0, 1)
        shut = (w * am[..., None] + shut * (1 - am[..., None])).astype(np.uint8)
        ea = np.maximum(ea, am)
    blink = np.dstack([shut, (ea * 255).astype(np.uint8)])[e0[1]:e0[3], e0[0]:e0[2]]

    from PIL import Image

    def save(bgra, name, q):
        Image.fromarray(cv2.cvtColor(bgra, cv2.COLOR_BGRA2RGBA)).save(dst / name, "WEBP", quality=q, method=6)

    save(np.dstack([fg, (alpha * 255).round().astype(np.uint8)]), "cut.webp", 93)
    save(sheet, "mouth.webp", 93)
    save(blink, "blink.webp", 93)
    info |= {"head": [int((lm[JAW[0]][0] + lm[JAW[1]][0]) / 2), int(both[:, 1].mean()), int(face_w)], "mouth": m0, "eyes": e0}
    (dst / "host.json").write_text(json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(a.id, info["head"], "bukaan mulut", gap[pick].round(3), flush=True)


if __name__ == "__main__":
    main()
