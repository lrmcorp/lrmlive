"""Foto host -> bahan gerak kerangka tulang (livehost/media/hosts/<id>/). Dipakai sekali per host, CPU cukup.

    python tools/make_host_rig.py --ditto DITTO --weights BOBOT --pose pose_landmarker_full.task <id> [<id> ...]
    # host baru: tulis host.json dulu (salin dari host lain), lalu
    python tools/make_host_rig.py ... --photo foto.png --matte BiRefNet.onnx <id>

Foto: tegak, satu orang duduk menghadap kamera, kedua tangan terlihat di meja, latar hijau polos.
--matte  model pemisah latar BiRefNet (MIT, huggingface.co/onnx-community/BiRefNet-ONNX, onnx/model.onnx)
Yang ditulis:
  cut.webp    foto 720x1280 tanpa latar (hanya dengan --photo)
  mouth.webp  bentuk mulut: baris = bukaan, kolom = lebar bibir (mengerucut, biasa, melebar)
  eyes.webp   arah pandang dan kelopak, satu kotak per keadaan
  host.json   letak wajah dan sendi tubuh ("rig"). Untuk rambut panjang atau hijab, isi sendiri rig.hair: letak y ujung rambut
              di sisi kiri dan kanan layar, supaya rambut berayun dan ujungnya ikut badan.

Bentuk mulut dan mata digambar Ditto (Ant Group, Apache-2.0) dari foto yang sama, lihat make_talking_host.py untuk cara
mengunduhnya. Sendi tubuh dari MediaPipe Pose (Apache-2.0). Saat live tidak ada model yang dipakai: hanya kerangka tulang.
Aturan 5: hanya wajah buatan AI yang tidak meniru siapa pun, atau orang yang sudah menandatangani persetujuan.
"""

import argparse
import json
import pickle
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from make_talking_host import BIBIR, Paster, eye_offset, face_crop, load_ditto

HOSTS = Path(__file__).resolve().parents[1] / "livehost/media/hosts"
# (bukaan, lebar) mulut dalam persen tinggi wajah -> gerak enam titik bibir Ditto. Diukur dari 72 gambar uji.
LIPS = np.array([
    [0.365, 0.145], [0.493, -0.036], [-0.000, 0.000],
    [-0.161, 0.119], [-0.008, -0.026], [0.047, 0.005],
    [1.300, 1.658], [-4.049, -13.017], [-0.012, -0.002],
    [1.787, -1.567], [-3.960, 2.106], [1.472, 4.725],
    [-1.727, -5.041], [52.839, -28.651], [5.487, -3.781],
    [-0.876, -2.927], [-13.180, -15.342], [-5.373, -4.631]], np.float32) * 1e-4
OPEN = (0, 1.5, 3.0, 4.6, 6.2, 7.8)
WIDE = (-5.5, 0, 3.0)
# (pandang x, pandang y, kelopak 0..1)
EYES = ((-11, 0, 0), (-5, 0, 0), (5, 0, 0), (11, 0, 0), (-7, -11, 0), (0, -12, 0), (0, 0, .4), (0, 0, .75), (0, 0, 1))
W, H = 720, 1280


def matte(img: np.ndarray, model: str) -> np.ndarray:
    import cv2
    import onnxruntime as ort

    x = cv2.cvtColor(cv2.resize(img, (1024, 1024), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB).astype(np.float32) / 255
    x = ((x - [.485, .456, .406]) / [.229, .224, .225]).transpose(2, 0, 1)[None].astype(np.float32)
    s = ort.InferenceSession(model, providers=["CPUExecutionProvider"])
    y = s.run(None, {s.get_inputs()[0].name: x})[0][0, 0]
    if y.min() < 0 or y.max() > 1:
        y = 1 / (1 + np.exp(-y))
    y = cv2.resize(y, (img.shape[1], img.shape[0]), interpolation=cv2.INTER_LINEAR)
    y = np.clip((y - .3) / .6, 0, 1)  # buang sisa samar latar lama di tepi rambut
    _, lab, stat, _ = cv2.connectedComponentsWithStats((y > 0).astype(np.uint8))
    return np.where(lab == 1 + stat[1:, cv2.CC_STAT_AREA].argmax(), y, 0).astype(np.float32)


def foreground(img: np.ndarray, a: np.ndarray, r: int = 45) -> np.ndarray:
    """Buang warna latar lama dari helai rambut dan tepi baju (Forte, "Approximate Fast Foreground Colour Estimation")."""
    import cv2

    im, al = img.astype(np.float32) / 255, a[..., None].astype(np.float32)
    f = im
    for k in (2 * r + 1, 7):
        blur_a = cv2.blur(al, (k, k))[..., None]
        fg = cv2.blur(f * al, (k, k)) / (blur_a + 1e-5)
        bg = cv2.blur(im * (1 - al), (k, k)) / (1 - blur_a + 1e-5)
        f = np.clip(fg + al * (im - al * fg - (1 - al) * bg), 0, 1)
    return (f * 255).round().astype(np.uint8)


def cutout(photo: str, model: str) -> np.ndarray:
    """Foto berlatar hijau -> RGBA 720x1280 tanpa sisa hijau di tepi rambut dan baju."""
    import cv2

    im = cv2.imread(photo)
    k = max(1080 / im.shape[1], 1920 / im.shape[0])
    im = cv2.resize(im, None, fx=k, fy=k, interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)
    y0, x0 = (im.shape[0] - 1920) // 2, (im.shape[1] - 1080) // 2
    im = im[y0:y0 + 1920, x0:x0 + 1080]
    a = matte(im, model)
    f = foreground(im, a).astype(np.float32)
    b, g, r = f[..., 0], f[..., 1], f[..., 2]
    edge = cv2.GaussianBlur(cv2.dilate((a < .98).astype(np.float32), np.ones((25, 25))), (0, 0), 6)
    f[..., 1] = np.minimum(g, np.maximum(r, b) * (1 - edge) + (r + b) / 2 * edge)
    out = cv2.resize(np.dstack([f, a * 255]), (W, H), interpolation=cv2.INTER_AREA)
    return np.clip(out.round(), 0, 255).astype(np.uint8)[..., [2, 1, 0, 3]]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for n in ("ditto", "weights", "pose"):
        ap.add_argument("--" + n, required=True)
    ap.add_argument("--photo", help="foto host baru; hanya untuk satu id")
    ap.add_argument("--matte", help="wajib kalau memakai --photo")
    ap.add_argument("--check", type=Path, help="simpan lembar periksa di folder ini")
    ap.add_argument("ids", nargs="+")
    a = ap.parse_args()
    if a.photo and (len(a.ids) != 1 or not a.matte):
        ap.error("--photo butuh satu id dan --matte")
    device = load_ditto(a.ditto)
    import cv2
    import mediapipe as mp
    from mediapipe.tasks.python import BaseOptions, vision
    from PIL import Image

    import core.atomic_components.cfg as cfg_mod
    import core.atomic_components.source2info as s2i
    from core.atomic_components.avatar_registrar import AvatarRegistrar
    from core.atomic_components.cfg import parse_cfg
    from core.atomic_components.decode_f3d import DecodeF3D
    from core.atomic_components.motion_stitch import StitchNetwork, transform_keypoint
    from core.atomic_components.warp_f3d import WarpF3D

    cfg_path, load = a.weights + "/v0.4_hubert_cfg_pytorch.pkl", cfg_mod.load_pkl

    def patched(path):
        cfg = load(path)
        for part in cfg["base_cfg"].values():
            part["device"] = device
        cfg["audio2motion_cfg"]["device"] = device
        return cfg

    cfg_mod.load_pkl = patched
    reg_c, _, _, stitch_c, warp_c, dec_c, _, dflt = parse_cfg(cfg_path, a.weights)
    task = lambda cls, opt, path, **k: cls.create_from_options(opt(base_options=BaseOptions(model_asset_path=path), **k))
    faces = task(vision.FaceLandmarker, vision.FaceLandmarkerOptions, a.weights + "/aux_models/face_landmarker.task", num_faces=1)
    bodies = task(vision.PoseLandmarker, vision.PoseLandmarkerOptions, a.pose)
    s2i.Source2Info._crop = face_crop(faces, mp)
    reg, stitch = AvatarRegistrar(**reg_c), StitchNetwork(**stitch_c.get("stitch_network_cfg", stitch_c))
    warp, dec = WarpF3D(warp_c), DecodeF3D(dec_c)
    shut = np.asarray(dflt["delta_eye_arr"])
    shut = shut[np.abs(shut).reshape(len(shut), -1).max(1).argmax()].reshape(1, -1)

    for cid in a.ids:
        dst = HOSTS / cid
        if a.photo:
            Image.fromarray(cutout(a.photo, a.matte), "RGBA").save(dst / "cut.webp", "WEBP", quality=93, method=6)
        cut = np.array(Image.open(dst / "cut.webp").convert("RGBA"))
        al = cut[..., 3:].astype(np.float32) / 255
        bgr = (cut[..., 2::-1] * al + 190 * (1 - al)).round().astype(np.uint8)
        seen = mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(bgr[..., ::-1]))
        lm = np.array([[q.x * W, q.y * H] for q in faces.detect(seen).face_landmarks[0]], np.float32)
        body = np.array([[q.x * W, q.y * H] for q in bodies.detect(seen).pose_landmarks[0]], np.float32)

        info = reg.source2info(bgr[..., ::-1].copy())
        src = info["x_s_info"]
        x_s = transform_keypoint(src).astype(np.float32)

        def draw(exp):
            x = {k: np.asarray(v, np.float32) for k, v in src.items()} | {"exp": np.float32(src["exp"] + exp)}
            x_d = stitch(x_s, transform_keypoint(x).astype(np.float32)).astype(np.float32)
            return np.asarray(dec(warp(info["f_s"], x_s, x_d)))[..., ::-1].astype(np.uint8)

        paste = Paster(cv2, bgr, draw(0), info)
        face_h, face_w = np.linalg.norm(lm[152] - lm[10]), np.linalg.norm(lm[454] - lm[234])
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)

        def blob(cx, cy, rx, ry, soft=.3):
            return np.clip((1 + soft / 2 - np.hypot((xx - cx) / rx, (yy - cy) / ry)) / soft, 0, 1)

        def box(m):
            y, x = np.nonzero(m > .004)
            return [int(x.min()), int(y.min()), int(x.max()) + 1, int(y.max()) + 1]

        def tile(im, m, b):
            c = np.s_[b[1]:b[3], b[0]:b[2]]
            return np.dstack([im[c][..., ::-1], (m * al[..., 0])[c] * 255]).round().astype(np.uint8)

        mx, my = lm[[61, 291, 0, 17]].mean(0)
        chin = lm[152][1]
        mouth = blob(mx, (my + chin) / 2 - face_h * .01, face_w * .43, (chin - lm[2][1]) * .74)
        mb, rows, tall = box(mouth), [], []
        for o in OPEN:
            row = []
            for w in WIDE:
                exp = np.zeros((21, 3), np.float32)
                exp[BIBIR] = (LIPS @ np.float32([o, w])).reshape(6, 3)
                im = bgr if o == 0 and w == 0 else paste(draw(exp.reshape(1, -1)))
                row.append(tile(im, mouth, mb))
                got = faces.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(im[..., ::-1]))).face_landmarks
                tall.append(round(float(abs(got[0][14].y - got[0][13].y) * H / face_h * 100), 1) if got else -1)
            rows.append(np.hstack(row))
        ex, ey = lm[[33, 133, 362, 263]].mean(0)
        ew = np.linalg.norm(lm[263] - lm[33]) / 2
        eyes = np.maximum(*(blob(*lm[list(p)].mean(0), ew * .52, face_h * .085) for p in ((33, 133), (362, 263))))
        eb = box(eyes)
        looks = [tile(paste(draw(eye_offset(x, y) + shut * s)), eyes, eb) for x, y, s in EYES]

        for name, im in (("mouth", np.vstack(rows)), ("eyes", np.hstack(looks))):
            Image.fromarray(im, "RGBA").save(dst / f"{name}.webp", "WEBP", quality=92, method=6)
        r = lambda p: [int(round(float(v))) for v in p]
        ink = np.nonzero(al[..., 0].max(1) > .5)[0]
        d = json.loads((dst / "host.json").read_text(encoding="utf-8"))
        d |= {"head": [int((lm[234][0] + lm[454][0]) / 2), int(ey), int(face_w)], "mouth": mb, "eyes": eb}
        d["rig"] = {k: v for k, v in d.get("rig", {}).items() if k == "hair"} | {"top": int(ink[0]), "chin": r(lm[152]), "nose": r(lm[1]), "brow": r(lm[[105, 334]].mean(0)),
                    "lips": r(lm[61]) + r(lm[291]), "shoulder": [r(body[12]), r(body[11])], "elbow": [r(body[14]), r(body[13])],
                    "wrist": [r(body[16]), r(body[15])], "bottom": int(ink[-1])}
        (dst / "host.json").write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if a.check:
            a.check.mkdir(parents=True, exist_ok=True)
            back = lambda t: (t[..., 2::-1] * (t[..., 3:] / 255) + 190 * (1 - t[..., 3:] / 255)).astype(np.uint8)
            cv2.imwrite(str(a.check / f"{cid}-mulut.png"), back(np.vstack(rows)))
            cv2.imwrite(str(a.check / f"{cid}-mata.png"), back(np.vstack(looks)))
        print(cid, "bukaan terukur", tall, flush=True)


if __name__ == "__main__":
    main()
