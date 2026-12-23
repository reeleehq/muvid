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
def test_correct_drift_stores_the_drift_with_the_placement(project):
    service, fp, cid = project
    edit = service.save_edit(
        fp,
        edl=[
            {"song_start": 20.0, "song_end": 30.0, "clip_id": cid},
            {"song_start": 80.0, "song_end": 90.0, "clip_id": cid},
        ],
    )
    from muvid.footage.edl import _as_entry, clip_in_of, clip_rate_of

    out = service.correct_drift(fp, edit_id=edit["edit_id"])
    assert out["drift"]["videos"][cid]["status"] == "drifting"
    assert out["drift"]["stored"] == [cid]
    assert out["drift"]["retimed"] == 2 and out["drift"]["skipped"] == []
    (placed,) = fp.load_alignments()
    assert placed.rate == pytest.approx(1 / 1.003, abs=5e-4)
    assert placed.drift["measured_offset_s"] == 10.13
    for e in (_as_entry(e) for e in out["edl"] if e["clip_id"]):
        # the cuts carry nothing of their own: the placement keeps them in sync
        assert (e.slip_s, e.rate) == (0.0, 1.0)
        # song = 10 + 1.003 * clip: within a frame of the truth
        assert clip_in_of(e, placed) == pytest.approx(
            (e.song_start - 10) / 1.003, abs=1 / 30
        )
        assert clip_rate_of(e, placed) == pytest.approx(1 / 1.003, abs=5e-4)
    # a second run does not listen again to a video whose drift is stored
    again = service.correct_drift(fp, edit_id=edit["edit_id"])
    assert again["drift"]["videos"][cid]["status"] == "stored"
    assert again["drift"]["stored"] == [] and again["edl"] == out["edl"]
    assert fp.load_alignments() == [placed]


@needs_ffmpeg
def test_a_cut_retimed_one_by_one_is_returned_to_an_ordinary_cut(project, monkeypatch):
    from muvid.footage import drift

    service, fp, cid = project
    d = Drift(k=0.003, offset_s=10.0, residual_s=0.0, n=8)
    # what the per-cut correction wrote before the drift was stored on the placement
    slip = d.clip_time(80.0) - (80.0 - 10.13)
    edit = service.save_edit(
        fp,
        edl=[
            {"song_start": 80.0, "song_end": 90.0, "clip_id": cid}
            | {"slip_s": round(slip, 4), "rate": round(d.rate, 6)},
            {"song_start": 90.0, "song_end": 95.0, "clip_id": cid, "rate": 1.05},
        ],
    )
    monkeypatch.setattr(drift, "measure_drift", lambda *a, **k: d)
    out = service.correct_drift(fp, edit_id=edit["edit_id"])
    cuts = [e for e in out["edl"] if e["clip_id"]]
    assert cuts[0].get("rate", 1.0) == 1.0 and cuts[0].get("slip_s", 0.0) == 0.0
    # a speed a person set is kept: a nudge relative to the video's clock
    assert cuts[1]["rate"] == 1.05


@needs_ffmpeg
def test_an_offset_set_by_hand_is_left_alone(project):
    service, fp, cid = project
    service.set_offset(fp, clip_id=cid, offset_s=10.13)
    edit = service.save_edit(
        fp, edl=[{"song_start": 20.0, "song_end": 30.0, "clip_id": cid}]
    )
    out = service.correct_drift(fp, edit_id=edit["edit_id"])
    assert out["drift"] == {
        "videos": {},
        "stored": [],
        "retimed": 0,
        "skipped": [],
        "reset": {},
        "reset_cuts": {},
        "invalid": {},
    }
    assert fp.load_alignments()[0].rate == 1.0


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
    assert out["drift"]["retimed"] == 0 and out["drift"]["stored"] == []
    assert "moved" in out["drift"]["skipped"][0]["why"]
    assert fp.load_alignments()[0].rate == 1.0


@needs_ffmpeg
def test_a_correction_past_the_slip_limit_is_stored_not_skipped(project, monkeypatch):
    """Before the drift was stored on the placement, a cut needing more than
    ``SLIP_MAX_S`` was skipped; the placement now carries any amount."""
    from muvid.footage import drift
    from muvid.footage.edl import SLIP_MAX_S, _as_entry, clip_in_of

    service, fp, cid = project
    edit = service.save_edit(
        fp, edl=[{"song_start": 20.0, "song_end": 30.0, "clip_id": cid}]
    )
    far = Drift(k=0.003, offset_s=8.0, residual_s=0.0, n=8)
    assert abs(far.clip_time(20.0) - (20.0 - 10.13)) > SLIP_MAX_S
    monkeypatch.setattr(drift, "measure_drift", lambda *a, **k: far)
    out = service.correct_drift(fp, edit_id=edit["edit_id"])
    assert out["drift"]["retimed"] == 1 and out["drift"]["skipped"] == []
    (placed,) = fp.load_alignments()
    (cut,) = [_as_entry(e) for e in out["edl"] if e["clip_id"]]
    assert clip_in_of(cut, placed) == pytest.approx(far.clip_time(20.0))


# -- the drift stored with the placement (muvid#18) ---------------------------------
#: a 300 s take whose clock runs 0.1 % fast against the song: song = 10 + 1.001 * clip
TRUE_K, TRUE_OFFSET, TAKE_S = 0.001, 10.0, 300.0


def _take(**kw):
    from muvid.footage.edl import FootageAlignment

    # the aligner's single offset is the take's average: right only at its middle
    mid = TRUE_OFFSET + TRUE_K * TAKE_S / 2
    return FootageAlignment("t", mid, 0.9, TAKE_S, (mid, mid + TAKE_S), **kw)


def _drifted():
    from muvid.footage.service import placement_with_drift

    d = Drift(k=TRUE_K, offset_s=TRUE_OFFSET, residual_s=0.001, n=8)
    return placement_with_drift(_take(), d, song_duration=400.0)


def _truth(song_t):
    return (song_t - TRUE_OFFSET) / (1 + TRUE_K)


def test_drift_round_trips_through_storage():
    from muvid.footage.edl import FootageAlignment

    a = _drifted()
    stored = a.to_dict()
    assert stored["rate"] == a.rate and stored["drift"]["k"] == TRUE_K
    back = FootageAlignment.from_dict(stored)
    assert back == a and back.rate == a.rate and back.drift == a.drift
    # a malformed rate on disk reads as no drift, never a lost placement
    assert FootageAlignment.from_dict(stored | {"rate": "fast"}).rate == 1.0


def test_a_record_without_drift_is_stored_as_before():
    from muvid.footage.edl import FootageAlignment

    a = _take()
    assert "rate" not in a.to_dict() and "drift" not in a.to_dict()
    old = {k: v for k, v in a.to_dict().items()}
    assert FootageAlignment.from_dict(old).rate == 1.0


def test_a_late_cut_lands_in_sync_with_stored_drift_and_not_without():
    from muvid.footage.edl import EdlEntry, clip_in_of, derive_cuts

    late = EdlEntry(290.0, 296.0, "t")
    frame = 1 / 30
    # translation only: the average offset is off by several frames this late
    assert abs(clip_in_of(late, _take()) - _truth(290.0)) > 3 * frame
    # the stored drift puts the cut where the song really is in the take
    drifted = _drifted()
    assert clip_in_of(late, drifted) == pytest.approx(_truth(290.0), abs=1e-6)
    # and it plays at the take's clock, so its end is in sync too
    (cut,) = derive_cuts([late], [drifted], {"t": "t.mp4"})
    assert cut.clip_in + cut.duration * cut.rate == pytest.approx(
        _truth(296.0), abs=1e-6
    )


def test_subsegments_and_scoring_follow_the_stored_drift():
    import numpy as np

    from muvid.footage.intervals import subsegment
    from muvid.footage.scoring.grid import align_fingerprint, clip_to_song_times

    a = _drifted()
    _, clip = subsegment(a, 250.0, 260.0)
    assert (clip.start, clip.end) == pytest.approx((_truth(250.0), _truth(260.0)))
    song = clip_to_song_times(np.array([0.0, 200.0]), a.offset_s, rate=a.rate)
    assert song.tolist() == pytest.approx([TRUE_OFFSET, TRUE_OFFSET + 1.001 * 200.0])
    # scores made before the drift was stored are stale; a record without one keys
    # them exactly as before
    assert align_fingerprint([a]) != align_fingerprint([_take()])
    no_drift = _take()
    assert align_fingerprint([no_drift]) == align_fingerprint(
        [type(no_drift).from_dict(no_drift.to_dict() | {"drift": {"k": 0.0}})]
    )


def test_a_placement_without_drift_maps_as_a_translation():
    from muvid.footage.edl import EdlEntry, clip_in_of, clip_rate_of, synced_song_span

    a = _take()
    for e in (EdlEntry(20.0, 30.0, "t"), EdlEntry(20.0, 30.0, "t", slip_s=0.3)):
        assert clip_in_of(e, a) == e.song_start - a.offset_s + e.slip_s
        assert clip_rate_of(e, a) == 1.0
    assert clip_rate_of(EdlEntry(20.0, 30.0, "t", rate=1.05), a) == 1.05
    assert synced_song_span(a) == (a.offset_s, a.offset_s + TAKE_S)


def test_the_cutter_sees_the_drifting_take_where_it_really_ends():
    from muvid.footage.edl import synced_song_span

    # with the drift stored the take ends 0.15 s later on the song than its average
    # offset says: a segment there is one the take holds
    lo, hi = synced_song_span(_drifted())
    assert lo == pytest.approx(TRUE_OFFSET)
    assert hi == pytest.approx(TRUE_OFFSET + 1.001 * TAKE_S)
    assert hi > synced_song_span(_take())[1]
