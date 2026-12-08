"""A drift stored with a placement is shared by everything that reads the video
(muvid#18): every edit, the lip-sync scorer, and the cut's own sound."""

from __future__ import annotations

import shutil
import subprocess
import sys
import types

import pytest

from muvid.footage.drift import Drift
from tests.test_drift import needs_ffmpeg, project  # noqa: F401 (a fixture)

#: the per-cut correction the operation wrote before drift was stored on a placement
K, FIT_OFFSET, MEASURED_OFFSET = 0.003, 10.0, 10.13


def _old_retiming(cid, d, *, at=80.0):
    slip = d.clip_time(at) - (at - MEASURED_OFFSET)
    return {
        "song_start": at,
        "song_end": at + 10.0,
        "clip_id": cid,
        "slip_s": round(slip, 4),
        "rate": round(d.rate, 6),
    }


@needs_ffmpeg
def test_a_stored_drift_is_not_applied_twice_in_another_edit(project, monkeypatch):
    from muvid.footage import drift
    from muvid.footage.edl import _as_entry, clip_in_of, clip_rate_of

    service, fp, cid = project
    d = Drift(k=K, offset_s=FIT_OFFSET, residual_s=0.0, n=8)
    a = service.save_edit(fp, edl=[_old_retiming(cid, d)])
    b = service.save_edit(fp, edl=[_old_retiming(cid, d)])  # retimed the old way too
    monkeypatch.setattr(drift, "measure_drift", lambda *x, **k: d)
    first = service.correct_drift(fp, edit_id=a["edit_id"])
    # one run returns the per-cut retiming of EVERY edit to an ordinary cut
    assert first["drift"]["reset"] == {a["edit_id"]: 1, b["edit_id"]: 1}
    (placed,) = fp.load_alignments()
    for edit_id in (a["edit_id"], b["edit_id"]):
        (e,) = [
            _as_entry(x)
            for x in service.get_edit(fp, edit_id=edit_id)["edl"]
            if x["clip_id"]
        ]
        assert clip_in_of(e, placed) == pytest.approx(d.clip_time(80.0), abs=1 / 30)
        assert clip_rate_of(e, placed) == pytest.approx(d.rate, abs=1e-6)


@needs_ffmpeg
def test_an_edit_retimed_after_the_drift_was_stored_is_reset_too(project, monkeypatch):
    """The reviewer's repro: edit B still holds the old retiming when its own run finds
    the drift already stored."""
    from muvid.footage import drift
    from muvid.footage.edl import _as_entry, clip_in_of

    service, fp, cid = project
    d = Drift(k=K, offset_s=FIT_OFFSET, residual_s=0.0, n=8)
    a = service.save_edit(
        fp, edl=[{"song_start": 20.0, "song_end": 30.0, "clip_id": cid}]
    )
    monkeypatch.setattr(drift, "measure_drift", lambda *x, **k: d)
    service.correct_drift(fp, edit_id=a["edit_id"])
    b = service.save_edit(fp, edl=[_old_retiming(cid, d)])  # e.g. restored from history
    again = service.correct_drift(fp, edit_id=b["edit_id"])
    assert again["drift"]["videos"][cid]["status"] == "stored"
    (placed,) = fp.load_alignments()
    (e,) = [_as_entry(x) for x in again["edl"] if x["clip_id"]]
    assert (e.slip_s, e.rate) == (0.0, 1.0)
    assert clip_in_of(e, placed) == pytest.approx(d.clip_time(80.0), abs=1 / 30)


def test_lipsync_maps_frames_through_the_stored_clock(monkeypatch, tmp_path):
    np = pytest.importorskip("numpy")
    from muvid.footage.scoring import lipsync

    class Pipeline:
        def __init__(self, **kw):
            pass

        def inference(self, **kw):
            return [0], [5.0], [7.0], 5.0, 7.0, {}, True

    monkeypatch.setitem(
        sys.modules, "syncnet_python", types.SimpleNamespace(SyncNetPipeline=Pipeline)
    )
    monkeypatch.setenv("MUVID_SYNCNET_S3FD_WEIGHTS", "s3fd")
    monkeypatch.setenv("MUVID_SYNCNET_WEIGHTS", "syncnet")
    monkeypatch.setattr(lipsync, "lipsync_available", lambda: (True, "ok"))
    monkeypatch.setattr(lipsync, "_slice_stem", lambda path, **kw: path)
    monkeypatch.setattr(lipsync, "_detections_fps", lambda det: 1.0)
    # one face over the whole 100 s take, one frame a second
    monkeypatch.setattr(lipsync, "_detection_spans", lambda det, **kw: [(0, 100)])

    def last_scored(rate):
        (track, _) = lipsync.lipsync_tracks(
            "c.mp4",
            clip_id="c",
            offset_s=10.0,
            duration_s=100.0,
            coverage=(10.0, 10.0 + 100.0 / rate),
            vocal_stem_path="v.wav",
            t0=0.0,
            hop_s=1.0,
            n=400,
            rate=rate,
        )
        return int(np.flatnonzero(track.mask).max())

    assert last_scored(1.0) == 109  # frame 99 at song 109: as before
    # at a clock of 0.5 the same frame plays at song 99 / 0.5 + 10
    assert last_scored(0.5) == 208


@pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg"
)
def test_a_cut_on_a_drifting_video_keeps_its_own_sound_at_the_video_clock(tmp_path):
    np = pytest.importorskip("numpy")
    from muvid.footage.edl import AssemblyCut
    from muvid.footage.sound import _sounding, clip_sound_track, read_wav

    clip = tmp_path / "a.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=64x36:d=6"]
        + ["-f", "lavfi", "-i", "sine=frequency=440:duration=6"]
        + ["-c:a", "aac", "-shortest", "-c:v", "libx264", str(clip)],
        check=True,
    )
    clock = 1 / 1.003
    drifting = AssemblyCut(0.0, 4.0, "a", 1.0, str(clip), rate=clock, clock=clock)
    nudged = AssemblyCut(0.0, 4.0, "a", 1.0, str(clip), rate=1.05)
    nudged_on_clock = AssemblyCut(
        0.0, 4.0, "a", 1.0, str(clip), rate=clock + 0.05, clock=clock
    )
    cache: dict = {}
    assert _sounding(drifting, cache)  # no one retimed it: its sound plays
    assert not _sounding(nudged, cache)  # a person's speed: still left out
    assert not _sounding(nudged_on_clock, cache)
    x, sr = read_wav(str(clip_sound_track([drifting], tmp_path / "s.wav")))
    assert len(x) == pytest.approx(4.0 * sr, abs=sr // 100)
    assert float(np.abs(x[sr : 3 * sr]).mean()) > 0.05  # the tone, tempo-matched
