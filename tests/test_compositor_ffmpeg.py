"""Uji compositor dengan ffmpeg sungguhan: sumber uji -> frame berlabel -> file FLV."""

import shutil
import subprocess
import time

import numpy as np
import pytest

from livehost.media.compositor import Compositor

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg tidak terpasang")


def test_pipeline_writes_labelled_video(tmp_path):
    src = tmp_path / "avatar.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=black:s=360x640:d=3:r=25",
                    "-f", "lavfi", "-i", "sine=f=440:d=3", "-shortest", "-pix_fmt", "yuv420p", str(src)], check=True)
    out = tmp_path / "out.flv"
    failures = []
    comp = Compositor(str(src), 360, 640, 25, "800k", on_failure=failures.append)
    comp.start(str(out))
    deadline = time.time() + 20
    while comp.frames_out < 50 and time.time() < deadline:
        time.sleep(0.1)
    time.sleep(1.5)  # biarkan sumber habis -> compositor melapor stream terputus
    comp.stop()
    assert comp.frames_out >= 50
    assert failures and "terputus" in failures[0]  # tidak diganti rekaman; dilaporkan gagal
    frame = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(out), "-frames:v", "1", "-f", "rawvideo",
                            "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    img = np.frombuffer(frame, np.uint8).reshape(640, 360, 3)
    r, g, b = img[24, 30].astype(int)
    assert r > 120 and g < 90  # label merah tertanam di video keluaran
