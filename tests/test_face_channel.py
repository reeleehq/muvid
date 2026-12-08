"""The ``faces`` picture channel (muvid#132): where a face is on screen, measured with a
replaceable detector, and preferred when a cut picks where in a video to start."""

from __future__ import annotations

import shutil
import subprocess

import numpy as np
import pytest

from muvid.footage import beats as bs
from muvid.footage.music_cut import Envelope, channel_fits, choose_source_in

needs_video = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def _env(faces=None):
    flat = np.full(100, 0.1)  # nothing else distinguishes one stretch from another
    return Envelope(hop_s=0.1, activity=flat, hits=np.zeros(100), faces=faces)


def test_a_weighted_face_channel_picks_the_stretch_with_the_face():
    faces = np.zeros(100)
    faces[60:80] = 1.0  # a face from 6 s to 8 s
    kw = dict(clip_duration=10.0, length=2.0)
    start, _ = choose_source_in(_env(faces), channels={"faces": 1.0}, **kw)
    assert start == pytest.approx(6.0)
    plain, _ = choose_source_in(_env(faces), **kw)
    assert plain != pytest.approx(6.0)  # off by default
    unmeasured, _ = choose_source_in(_env(), channels={"faces": 1.0}, **kw)
    assert unmeasured == pytest.approx(plain)
    fits = channel_fits(
        _env(faces), start, length=2.0, beat_offsets=[], names=("faces",)
    )
    assert fits == {"faces": pytest.approx(1.0)}


@pytest.fixture
def video(tmp_path):
    pytest.importorskip("cv2")
    out = tmp_path / "v.mp4"
    # 2 s black, then 2 s white
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=black:s=64x36:d=2"]
        + ["-f", "lavfi", "-i", "color=white:s=64x36:d=2", "-filter_complex"]
        + ["[0:v][1:v]concat=n=2:v=1[v]", "-map", "[v]", "-r", "10", str(out)],
        check=True,
    )
    return out


@needs_video
def test_face_signal_follows_the_detector(video):
    record = bs.face_signal(video, detector=lambda f: int(f.mean() > 128))
    sig = record["signals"][bs.FACE_PRESENCE]
    assert sig["hop_s"] == pytest.approx(0.5)
    assert sig["values"][:4] == [0, 0, 0, 0] and sig["values"][-3:] == [1, 1, 1]


@needs_video
def test_the_default_detector_sees_no_face_in_a_blank_video(video):
    values = bs.face_signal(video)["signals"][bs.FACE_PRESENCE]["values"]
    assert not any(values)


def test_the_signal_reaches_the_envelope_on_its_grid():
    def sig(values, hop):
        return {"n": len(values), "hop_s": hop, "t0": 0.0, "values": values}

    env = Envelope.from_signals(
        {
            bs.ACTIVITY: sig([0.1] * 8, 0.25),
            bs.ACTIVITY_HITS: sig([0.0] * 8, 0.25),
            bs.FACE_PRESENCE: sig([0.0, 1.0], 1.0),
        }
    )
    assert env.faces.tolist() == [0.0, 0.25, 0.5, 0.75, 1.0, 1.0, 1.0, 1.0]


def test_faces_is_a_channel_a_caller_may_weigh():
    pytest.importorskip("nw")
    from muvid.footage import service

    assert service._checked_channels({"faces": 2}) == {"faces": 2.0}


def test_a_face_share_is_not_reported_as_an_on_beat_score():
    from muvid.footage import music_cut as mc

    fits = {"a": {"faces": [1.0, 0.5], "camera": [1.4]}, "b": {"faces": []}}
    assert mc._per_video_means(fits, mc.CHANNELS) == {"a": {"camera": 1.4}}
    assert mc._per_video_means(fits, mc.PRESENCE_CHANNELS) == {"a": {"faces": 0.75}}


def test_the_cache_key_carries_the_detector_settings_and_the_opencv_in_use():
    cv2 = pytest.importorskip("cv2")
    key = bs.cache_key(bs.FACES)
    assert cv2.__version__ in key and f"-n{bs._HAAR_NEIGHBORS}-" in key
    assert "/" not in key
