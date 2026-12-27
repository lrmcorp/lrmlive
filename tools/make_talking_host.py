"""Foto host + suara apa pun -> video host berbicara (bibir, mata, alis, kepala).

Memakai Ditto (Ant Group, Apache-2.0). Deteksi wajah memakai MediaPipe, karena
bobot InsightFace bawaan Ditto hanya untuk non-komersial.

    git clone https://github.com/antgroup/ditto-talkinghead DITTO
    # dari huggingface.co/digital-avatar/ditto-talkinghead ke folder BOBOT:
    #   ditto_cfg/v0.4_hubert_cfg_pytorch.pkl
    #   ditto_pytorch/models/*  -> BOBOT/models/
    #   ditto_pytorch/aux_models/{hubert_streaming_fix_kv.onnx,landmark203.onnx,face_landmarker.task}
    #                           -> BOBOT/aux_models/
    pip install torch onnxruntime mediapipe opencv-python-headless librosa scipy einops imageio colored filetype
    python tools/make_talking_host.py --ditto DITTO --weights BOBOT \
        --source tools/host_assets/host2-duduk.jpg --audio suara.wav --trait ceria --out host.mp4

Tanpa GPU kira-kira 1,7 detik per gambar (video 25 gambar per detik), jadi hanya
untuk membuat contoh. Untuk menjawab chat langsung perlu GPU NVIDIA.
"""
import argparse
import pickle
import subprocess
import sys
import types

import numpy as np

EMOSI = {"marah": 0, "senang": 3, "netral": 4, "sedih": 5, "terkejut": 6}
# sifat host: emosi, gerak kepala, ekspresi wajah, bukaan mulut, jeda kedipan (gambar)
SIFAT = {
    "biasa": dict(emotion="senang", head=1.0, face=.85, mouth=.68, blink=(45, 105)),
    "kalem": dict(emotion="netral", head=.65, face=.6, mouth=.6, blink=(70, 130)),
    "ceria": dict(emotion="senang", head=1.4, face=1.0, mouth=.74, blink=(35, 80)),
    "lembut": dict(emotion="senang", head=.8, face=.8, mouth=.6, blink=(55, 110)),
}
BIBIR = [6, 12, 14, 17, 19, 20]
MATA = [11, 13, 15, 16, 18]
OVAL = [10, 338, 297, 332, 284, 251, 389, 356, 454, 323, 361, 288, 397, 365, 379, 378, 400, 377, 152, 148,
        176, 149, 150, 136, 172, 58, 132, 93, 234, 127, 162, 21, 54, 103, 67, 109]


def smooth(a, b, x):
    t = np.clip((x - a) / (b - a), 0, 1)
    return t * t * (3 - 2 * t)


def speech_level(audio, frames):
    """0..1 per gambar: 0 saat diam, supaya mulut menutup di jeda."""
    audio = np.pad(audio, (0, max(0, frames * 640 - len(audio))))[:frames * 640].reshape(frames, 640)
    rms = np.sqrt((audio ** 2).mean(1) + 1e-9)
    level = np.clip((20 * np.log10(rms / max(rms.max(), 1e-4)) + 42) / 14, 0, 1)
    pad = np.pad(level, 2)
    level = np.max([pad[k:k + frames] for k in range(5)], 0)
    return np.convolve(np.pad(level, 2, mode="edge"), np.ones(5) / 5, "valid")


# Seberapa tertutup kelopak di tiap gambar: menutup cepat, membuka lebih pelan (0,28 detik, seperti manusia).
KEDIP = (.35, .9, 1, .8, .45, .18, .05)


def eye_track(frames, gap, seed=5):
    """Arah pandang (x, y) dan kelopak (0..1) per gambar.

    Mata manusia melompat lalu menetap, sesekali melirik turun ke chat, dan sering berkedip saat pandangan berpindah.
    """
    rng = np.random.default_rng(seed)
    gaze, lids = np.zeros((frames, 2)), np.zeros(frames)
    look, now, i = np.zeros(2), np.zeros(2), 0
    away = int(rng.integers(50, 90))
    while i < frames:
        n = int(rng.integers(9, 28))
        look = rng.normal(0, (1.5, .8))
        if i >= away and i + n < frames - 12:
            look = np.array([rng.uniform(-11, 7), rng.uniform(-14, -5)])
            away = i + n + int(rng.integers(70, 130))
        for k in range(i, min(i + n, frames)):
            now = now + (look - now) * .68
            gaze[k] = now
        i += n
    i = int(rng.integers(15, 30))
    while i < frames - len(KEDIP):
        lids[i:i + len(KEDIP)] = np.maximum(lids[i:i + len(KEDIP)], np.array(KEDIP) * rng.uniform(.82, 1))
        i += int(rng.integers(9, 14) if rng.random() < .15 else rng.integers(*gap))
    return gaze, lids


def eye_offset(x, y):
    """Geser bola mata dan kelopak. x > 0 ke kanan layar, y < 0 ke bawah."""
    d = np.zeros((21, 3), np.float32)
    d[11, 0] = x * (.0007 if x > 0 else .001)
    d[15, 0] = x * (.001 if x > 0 else .0007)
    d[[11, 15], 1] = -y * .0005
    d[[13, 16], 1] = -y * .00015
    return d.reshape(1, -1)


def load_ditto(path):
    import torch

    sys.path.insert(0, path)
    # Modul ini memuat bobot non-komersial atau butuh kompilasi; keduanya tidak dipakai.
    for name, attrs in (("core.aux_models.insightface_det", ["InsightFaceDet"]),
                        ("core.aux_models.insightface_landmark106", ["Landmark106"]),
                        ("core.aux_models.modules.retinaface", ["RetinaFace"]),
                        ("core.aux_models.modules.landmark106", ["Landmark106"]),
                        ("core.utils.blend", ["blend_images_cy"])):
        mod = types.ModuleType(name)
        for attr in attrs:
            setattr(mod, attr, lambda **_: None)
        sys.modules[name] = mod
    device = "cuda" if torch.cuda.is_available() else "cpu"
    if device == "cpu":  # Ditto menulis "cuda" dan float16 langsung di kodenya
        autocast = torch.autocast
        torch.autocast = lambda device_type, dtype=None, enabled=True: autocast(
            device_type, dtype=torch.bfloat16, enabled=enabled)
        from core.models.modules import LMDM
        init = LMDM.__init__
        LMDM.__init__ = lambda self, *a, **k: init(self, *a, **{**k, "device": "cpu"})
    return device


def face_crop(landmarker, mp):
    from core.utils.crop import crop_image

    def crop(self, img, last_lmk=None, **kw):
        found = landmarker.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(img)))
        if not found.face_landmarks:
            raise SystemExit("Wajah tidak ditemukan di foto.")
        p = np.array([[q.x * img.shape[1], q.y * img.shape[0]] for q in found.face_landmarks[0]], np.float32)
        q = np.tile(p[OVAL], (6, 1))[:203].copy()
        q[[0, 6, 12, 18]] = p[[33, 133, 159, 145]]
        q[[24, 30, 36, 42]] = p[[362, 263, 386, 374]]
        q[[48, 66]] = p[[61, 291]]
        c = crop_image(img, q, dsize=224, scale=1.5, vy_ratio=-0.1, pt_crop_flag=False)
        lmk = self.landmark203(c["img_crop"], c["M_c2o"])
        r = crop_image(img, lmk, dsize=512, scale=2.3, vx_ratio=0, vy_ratio=-0.125, flag_do_rot=True,
                       pt_crop_flag=False)
        return r["img_crop"], r["M_c2o"], lmk
    return crop


class Paster:
    """Tempel wajah 512 px ke foto asli. Pori dan rambut diambil dari foto, bukan dari hasil yang buram."""

    def __init__(self, cv2, photo, still, info):
        self.cv2, self.photo, self.still = cv2, photo, still
        h, w = photo.shape[:2]
        self.y, self.x = np.mgrid[0:h, 0:w].astype(np.float32)
        m = np.float32(info["M_c2o"][:2])
        inv = np.float32(np.linalg.inv(np.vstack([m, [0, 0, 1]]))[:2])
        self.rot = m[:2, :2]
        self.cx = inv[0, 0] * self.x + inv[0, 1] * self.y + inv[0, 2]
        self.cy = inv[1, 0] * self.x + inv[1, 1] * self.y + inv[1, 2]
        lmk = info["lmk203"]
        c, size = lmk.mean(0), np.ptp(lmk[:, 1])
        d = np.sqrt(((self.x - c[0]) / (size * .98)) ** 2 + ((self.y - c[1] + size * .17) / (size * 1.03)) ** 2)
        self.mask = ((1 - smooth(.9, 1.12, d)) * smooth(6, 60, np.minimum(511 - self.cy, self.cy + 40)))[..., None]
        self.flow = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
        self.y5, self.x5 = np.mgrid[0:512, 0:512].astype(np.float32)

    def __call__(self, face):
        cv2 = self.cv2
        blur = lambda a, s: cv2.GaussianBlur(a, (0, 0), s)
        fl = blur(self.flow.calc(cv2.cvtColor(face, cv2.COLOR_BGR2GRAY),
                                 cv2.cvtColor(self.still, cv2.COLOR_BGR2GRAY), None), 1.2)
        back = cv2.remap(self.still, self.x5 + fl[..., 0], self.y5 + fl[..., 1], 1)
        ok = np.float32(1 - smooth(7, 20, blur(np.abs(back.astype(np.float32) - face).max(2), 2.5)))
        big = cv2.remap(fl, self.cx, self.cy, 1)
        dx = big[..., 0] * self.rot[0, 0] + big[..., 1] * self.rot[0, 1]
        dy = big[..., 0] * self.rot[1, 0] + big[..., 1] * self.rot[1, 1]
        sharp = cv2.remap(self.photo, self.x + dx, self.y + dy, cv2.INTER_CUBIC,
                          borderMode=cv2.BORDER_REPLICATE).astype(np.float32)
        soft = cv2.remap(face, self.cx, self.cy, cv2.INTER_CUBIC).astype(np.float32)
        ok = cv2.remap(ok, self.cx, self.cy, 1)[..., None]
        out = (blur(soft, 3.2) + sharp - blur(sharp, 3.2)) * ok + (soft + (soft - blur(soft, 2.2)) * .7) * (1 - ok)
        return np.clip(out * self.mask + self.photo * (1 - self.mask), 0, 255).astype(np.uint8)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("ditto", "weights", "source", "audio", "out"):
        ap.add_argument("--" + name, required=True)
    ap.add_argument("--trait", choices=SIFAT, default="biasa", help="sifat host: cara bergerak dan berekspresi")
    ap.add_argument("--limit", type=int, default=0, help="hanya N gambar pertama, untuk uji cepat")
    ap.add_argument("--seed", type=int, default=3)
    a = ap.parse_args()
    trait = SIFAT[a.trait]

    device = load_ditto(a.ditto)
    import cv2
    import librosa
    import mediapipe as mp
    import torch
    from mediapipe.tasks.python import BaseOptions, vision
    import core.atomic_components.source2info as s2i
    from core.atomic_components.audio2motion import Audio2Motion
    from core.atomic_components.avatar_registrar import AvatarRegistrar
    from core.atomic_components.cfg import parse_cfg
    from core.atomic_components.condition_handler import ConditionHandler
    from core.atomic_components.decode_f3d import DecodeF3D
    from core.atomic_components.motion_stitch import StitchNetwork, _fix_gaze, bin66_to_degree, transform_keypoint
    from core.atomic_components.warp_f3d import WarpF3D
    from core.atomic_components.wav2feat import Wav2Feat

    np.random.seed(a.seed)
    torch.manual_seed(a.seed)
    cfg_path = a.weights + "/v0.4_hubert_cfg_pytorch.pkl"
    with open(cfg_path, "rb") as f:
        parts = [k for k in pickle.load(f)["base_cfg"]]
    import core.atomic_components.cfg as cfg_mod
    load = cfg_mod.load_pkl

    def patched(path):
        cfg = load(path)
        for k in parts:
            cfg["base_cfg"][k]["device"] = device
        cfg["audio2motion_cfg"]["device"] = device
        return cfg
    cfg_mod.load_pkl = patched
    reg_c, cond_c, lmdm_c, stitch_c, warp_c, dec_c, w2f_c, dflt = parse_cfg(cfg_path, a.weights)

    landmarker = vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
        base_options=BaseOptions(model_asset_path=a.weights + "/aux_models/face_landmarker.task"), num_faces=1))
    s2i.Source2Info._crop = face_crop(landmarker, mp)
    photo = cv2.imread(a.source)
    if photo is None:
        raise SystemExit("Foto tidak bisa dibuka: " + a.source)
    info = AvatarRegistrar(**reg_c).source2info(photo[..., ::-1].copy())
    src = info["x_s_info"]

    # suara -> gerakan
    audio, _ = librosa.load(a.audio, sr=16000)
    feat = Wav2Feat(**w2f_c).wav2feat(audio)
    frames = len(feat)
    cond = ConditionHandler(**cond_c)
    cond.setup({"x_s_info_lst": [src], "eye_open_lst": [info["eye_open"]], "eye_ball_lst": [info["eye_ball"]],
                "sc": src["kp"].flatten()}, EMOSI[trait["emotion"]])
    a2m = Audio2Motion(lmdm_c)
    a2m.setup(cond.x_s_info_0, overlap_v2=10, fix_kp_cond=1, fix_kp_cond_dim=[0, 202], sampling_timesteps=50,
              smo_k_d=3, v_min_max_for_clip=dflt["v_min_max_for_clip"])
    seq, res = cond(feat, 0), None
    for i in range(0, frames, a2m.valid_clip_len):
        part = seq[i:i + a2m.seq_frames][None]
        part = np.concatenate([part, np.repeat(part[:, -1:], a2m.seq_frames - part.shape[1], 1)], 1)
        res = a2m(part.astype(np.float32), res)
    motion = a2m.cvt_fmt(a2m._smo(res[:, :frames], 0, frames))

    # gerakan -> gambar
    keys = ("pitch", "yaw", "roll")
    pose = {k: np.array([bin66_to_degree(m[k]).item() for m in motion]) for k in keys}
    mid = {k: np.median(v) for k, v in pose.items()}
    level = speech_level(audio, frames)
    quiet = level < .1
    pick = [i for i in range(frames) if quiet[i]] or list(range(min(3, frames)))
    rest = np.median([motion[i]["exp"] for i in pick], 0)
    t0 = np.median([m["t"] for m in motion], 0)
    lip, eye = np.zeros((21, 3), np.float32), np.zeros((21, 3), np.float32)
    lip[BIBIR], eye[MATA] = 1, 1
    lip, eye = lip.reshape(1, -1), eye.reshape(1, -1)
    shut = np.asarray(dflt["delta_eye_arr"])
    shut = shut[np.abs(shut).reshape(len(shut), -1).max(1).argmax()].reshape(1, -1)
    look, lids = eye_track(frames, trait["blink"], a.seed)
    follow = np.hanning(17) / np.hanning(17).sum()  # kepala menyusul mata, lebih pelan dan lebih kecil
    turn = np.stack([np.convolve(np.pad(look[:, k], 8, mode="edge"), follow, "valid") for k in (0, 1)], 1)
    gaze = [bin66_to_degree(src["yaw"]).item(), bin66_to_degree(src["pitch"]).item()]
    stitch, warp, dec = StitchNetwork(**stitch_c.get("stitch_network_cfg", stitch_c)), WarpF3D(warp_c), DecodeF3D(dec_c)
    x_s = transform_keypoint(src)
    draw = lambda x_d: dec(warp(info["f_s"], x_s, x_d.astype(np.float32)))[..., ::-1].astype(np.uint8)
    paste = Paster(cv2, photo, draw(x_s), info)
    h, w = photo.shape[:2]
    total = min(a.limit or frames, frames)
    ff = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}",
                           "-r", "25", "-i", "-", "-i", a.audio, "-c:v", "libx264", "-crf", "18", "-pix_fmt",
                           "yuv420p", "-c:a", "aac", "-t", str(total / 25), a.out], stdin=subprocess.PIPE)
    for i in range(total):
        m = motion[i]
        x = {"scale": src["scale"], "kp": src["kp"], "t": src["t"] + m["t"] - t0}
        for k, gain in zip(keys, (.75, 1.35, 1.5)):
            x[k] = np.array([bin66_to_degree(src[k]).item() + (pose[k][i] - mid[k]) * gain * trait["head"]], np.float32)
        gain = lip * trait["mouth"] * (.3 + .7 * level[i]) + (1 - lip) * (1 - eye) * trait["face"]
        x["exp"] = src["exp"] + (m["exp"] - rest) * gain
        x["yaw"], x["pitch"] = x["yaw"] - .22 * turn[i, 0], x["pitch"] - .28 * turn[i, 1]
        lively = (m["exp"] - rest) * .45 + eye_offset(*look[i]) * (1 - lids[i]) + shut * lids[i]
        x["exp"] = x["exp"] + lively * eye
        x = {k: np.asarray(v, np.float32) for k, v in _fix_gaze(gaze, x).items()}
        ff.stdin.write(paste(draw(stitch(x_s, transform_keypoint(x)))).tobytes())
        if i % 25 == 24:
            print(f"{i + 1}/{total}", flush=True)
    ff.stdin.close()
    if ff.wait():
        raise SystemExit("ffmpeg gagal")
    print("Selesai:", a.out)


if __name__ == "__main__":
    main()
