"""A video whose clock runs off the song's (muvid#18): measured from short windows, and
an edit's synced cuts retimed around it."""

from __future__ import annotations

import shutil
import subprocess

import pytest

from muvid.footage.drift import Drift, fit_drift, measure_drift

needs_ffmpeg = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg"
)


def _place(k, offset, *, wrong=()):
    """The offsets a perfect estimator gives for windows of a drifting video; the
    indexes in ``wrong`` land a chorus later."""

    def place(song, clip, starts, window_s):
        return [
            offset + (1 + k) * t + k * window_s / 2 + (30.0 if i in wrong else 0.0)
            for i, t in enumerate(starts)
        ]

    return place


def _measure(place, *, duration=200.0, offset=10.0):
    return measure_drift(
        "s", "c", clip_duration_s=duration, offset_s=offset, place=place
    )


def test_drift_is_recovered_despite_windows_on_the_wrong_chorus():
    d = _measure(_place(0.001, 10.0, wrong=(2, 5)), offset=10.1)
    assert d.k == pytest.approx(0.001)
    assert d.offset_s == pytest.approx(10.0)
    assert d.n == 6
    # a song time maps to where the drifting video really is
    assert d.clip_time(10.0 + 1.001 * 150.0) == pytest.approx(150.0)


def test_what_cannot_be_told_is_none():
    assert _measure(_place(0.0, 10.0), duration=30.0) is None  # too short
    assert _measure(lambda *a: [None] * len(a[2])) is None  # nothing on the song
    scatter = [(0.0, 1.0), (40.0, 1.5), (80.0, 0.7), (120.0, 1.4)]
    assert fit_drift(scatter) is None


def test_a_video_starting_before_the_song_is_heard_where_it_is_on_it():
    seen = []

    def place(song, clip, starts, window_s):
        seen.extend(starts)
        return [None] * len(starts)

    _measure(place, offset=-20.0)
    assert min(seen) == 20.0 and max(seen) == 190.0


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A song of random notes and a 90 s video of it whose clock runs 0.3 % slow."""
    pytest.importorskip("nw")
    np = pytest.importorskip("numpy")
    sf = pytest.importorskip("soundfile")
    from muvid.footage import service
    from muvid.footage.workspace import FootageWorkspace

    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_warm", lambda *a, **k: None)
    sr, rng = 16000, np.random.default_rng(0)
    song = np.concatenate(
        [
            np.sin(2 * np.pi * rng.uniform(150, 600) * np.arange(n) / sr)
            * rng.uniform(0.1, 0.8)
            * np.linspace(1, 0.2, n)
            for n in rng.integers(sr // 8, sr // 2, 500)
        ]
    )[: sr * 110]
    heard = np.interp(10 * sr + 1.003 * np.arange(sr * 90), np.arange(len(song)), song)
    sf.write(tmp_path / "song.wav", song, sr)
    sf.write(tmp_path / "heard.wav", heard, sr)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi"]
        + ["-i", "color=black:s=64x36:r=10:d=90", "-i", str(tmp_path / "heard.wav")]
        + ["-c:v", "libx264", "-c:a", "aac", "-shortest", str(tmp_path / "take.mp4")],
        check=True,
    )
    fp = FootageWorkspace.for_email("u@x.com").create_project("p")
    service.set_song(fp, path=str(tmp_path / "song.wav"))
    cid = service.add_clip(fp, path=str(tmp_path / "take.mp4"))["clip_id"]
    service.set_offset(fp, clip_id=cid, offset_s=10.13)
    # as the aligner would have recorded it: measured, at the take's middle offset
    from dataclasses import replace

    fp.save_alignments([replace(a, source="measured") for a in fp.load_alignments()])
    return service, fp, cid


@needs_ffmpeg
def test_correct_drift_retimes_the_synced_cuts(project):
    service, fp, cid = project
    edit = service.save_edit(
        fp,
        edl=[
            {"song_start": 20.0, "song_end": 30.0, "clip_id": cid},
            {"song_start": 80.0, "song_end": 90.0, "clip_id": cid},
        ],
    )
    from muvid.footage.edl import _as_entry, clip_in_of

    out = service.correct_drift(fp, edit_id=edit["edit_id"])
    assert out["drift"]["videos"][cid]["status"] == "drifting"
    assert out["drift"]["retimed"] == 2 and out["drift"]["skipped"] == []
    for e in (e for e in out["edl"] if e["clip_id"]):
        placed = fp.load_alignments()
        clip_in = clip_in_of(_as_entry(e), placed[0])
        # song = 10 + 1.003 * clip: within a frame of the truth
        assert clip_in == pytest.approx((e["song_start"] - 10) / 1.003, abs=1 / 30)
        assert e["rate"] == pytest.approx(1 / 1.003, abs=5e-4)
    # a second run leaves the retimed cuts alone
    again = service.correct_drift(fp, edit_id=edit["edit_id"])
    assert again["drift"]["retimed"] == 0 and again["edl"] == out["edl"]


@needs_ffmpeg
def test_an_offset_set_by_hand_is_left_alone(project):
    service, fp, cid = project
    service.set_offset(fp, clip_id=cid, offset_s=10.13)
    edit = service.save_edit(
        fp, edl=[{"song_start": 20.0, "song_end": 30.0, "clip_id": cid}]
    )
    out = service.correct_drift(fp, edit_id=edit["edit_id"])
    assert out["drift"] == {"videos": {}, "retimed": 0, "skipped": []}


def test_a_jump_in_the_recording_is_not_drift():
    points = [(t, 1.0 + (0.1 if t > 100 else 0.0)) for t in range(5, 200, 25)]
    assert fit_drift(points) is None


def test_only_the_part_on_the_song_is_listened_to():
    seen = []

    def place(song, clip, starts, window_s):
        seen.extend(starts)
        return [None] * len(starts)

    measure_drift(
        "s",
        "c",
        clip_duration_s=600.0,
        offset_s=-100.0,
        song_duration_s=120.0,
        place=place,
    )
    assert min(seen) == 100.0 and max(seen) == 210.0


@needs_ffmpeg
def test_a_video_moved_while_being_listened_to_is_not_retimed(project, monkeypatch):
    from muvid.footage import drift

    service, fp, cid = project
    edit = service.save_edit(
        fp, edl=[{"song_start": 20.0, "song_end": 30.0, "clip_id": cid}]
    )

    def meanwhile(*args, **kwargs):
        service.set_offset(fp, clip_id=cid, offset_s=10.6)
        return Drift(k=0.003, offset_s=10.0, residual_s=0.0, n=8)

    monkeypatch.setattr(drift, "measure_drift", meanwhile)
    out = service.correct_drift(fp, edit_id=edit["edit_id"])
    assert out["drift"]["retimed"] == 0
    assert "moved" in out["drift"]["skipped"][0]["why"]


@needs_ffmpeg
def test_a_slip_past_what_a_cut_may_have_is_skipped_with_why(project, monkeypatch):
    from muvid.footage import drift

    service, fp, cid = project
    edit = service.save_edit(
        fp, edl=[{"song_start": 20.0, "song_end": 30.0, "clip_id": cid}]
    )
    far = Drift(k=0.003, offset_s=8.0, residual_s=0.0, n=8)
    monkeypatch.setattr(drift, "measure_drift", lambda *a, **k: far)
    out = service.correct_drift(fp, edit_id=edit["edit_id"])
    assert out["drift"]["retimed"] == 0
    assert "slip" in out["drift"]["skipped"][0]["why"]
