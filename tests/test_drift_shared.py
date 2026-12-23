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


def _store(service, fp, cid, monkeypatch, d):
    """Store ``d`` on the placement through an edit of its own; that edit's id."""
    from muvid.footage import drift

    a = service.save_edit(
        fp, edl=[{"song_start": 20.0, "song_end": 30.0, "clip_id": cid}]
    )
    monkeypatch.setattr(drift, "measure_drift", lambda *x, **k: d)
    service.correct_drift(fp, edit_id=a["edit_id"])
    return a["edit_id"]


def _cut(service, fp, edit_id):
    from muvid.footage.edl import _as_entry

    (e,) = [
        _as_entry(x)
        for x in service.get_edit(fp, edit_id=edit_id)["edl"]
        if x["clip_id"]
    ]
    return e


@needs_ffmpeg
def test_a_speed_set_after_the_drift_was_stored_is_never_taken_back(
    project, monkeypatch
):
    service, fp, cid = project
    d = Drift(k=K, offset_s=FIT_OFFSET, residual_s=0.0, n=8)
    first = _store(service, fp, cid, monkeypatch, d)
    # a person's speed equal to the clock, in an edit made after the drift was stored
    c = service.save_edit(
        fp,
        edl=[{"song_start": 53.0, "song_end": 60.0, "clip_id": cid, "rate": 0.997}],
    )
    # ... and in an edit already swept
    service.set_cut(fp, edit_id=first, index=_index(service, fp, first), rate=0.997)
    out = service.correct_drift(fp, edit_id=first)
    assert out["drift"]["reset"] == {}
    assert _cut(service, fp, c["edit_id"]).rate == 0.997
    assert _cut(service, fp, first).rate == 0.997


@needs_ffmpeg
@pytest.mark.parametrize("how", ["save_edit", "replace_edit"])
def test_an_old_cut_list_saved_again_is_not_left_doubled(project, monkeypatch, how):
    """#444: an old per-cut retiming that comes back after the drift was stored."""
    from muvid.footage.edl import clip_in_of, clip_rate_of

    service, fp, cid = project
    d = Drift(k=K, offset_s=FIT_OFFSET, residual_s=0.0, n=8)
    first = _store(service, fp, cid, monkeypatch, d)
    old = _old_retiming(cid, d)
    if how == "save_edit":  # copied to an edit made after the drift was stored
        edit_id = service.save_edit(fp, edl=[old])["edit_id"]
    else:  # put back in an edit already swept
        edit_id = first
        service.replace_edit(fp, edit_id=first, edl=[old])
    index = _index(service, fp, edit_id)
    out = service.correct_drift(fp, edit_id=first)["drift"]
    assert out["reset"] == {edit_id: 1}
    (was,) = out["reset_cuts"][edit_id]
    assert was["index"] == index
    assert {k: was[k] for k in ("song_start", "slip_s", "rate")} == {
        k: old[k] for k in ("song_start", "slip_s", "rate")
    }
    (placed,) = fp.load_alignments()
    e = _cut(service, fp, edit_id)
    assert clip_in_of(e, placed) == pytest.approx(d.clip_time(80.0), abs=1e-3)
    assert clip_rate_of(e, placed) == pytest.approx(d.rate, abs=1e-6)
    assert service.correct_drift(fp, edit_id=first)["drift"]["reset"] == {}


@needs_ffmpeg
def test_the_clocks_exact_rate_alone_is_a_persons_speed_in_a_newer_edit(
    project, monkeypatch
):
    service, fp, cid = project
    d = Drift(k=K, offset_s=FIT_OFFSET, residual_s=0.0, n=8)
    first = _store(service, fp, cid, monkeypatch, d)
    clock = round(d.rate, 6)
    old = _old_retiming(cid, d)
    # where the old retiming's slip was 0, the rate alone says nothing about its origin
    zero_at = (MEASURED_OFFSET - FIT_OFFSET * d.rate) / (1 - d.rate)
    cuts = [
        {"song_start": zero_at, "song_end": zero_at + 5.0, "clip_id": cid},
        old | {"slip_s": 0.0},
        old | {"slip_s": round(old["slip_s"] + 0.01, 4)},
    ]
    cuts = [c | {"rate": clock} for c in cuts]
    # the old slip to the digit, with a rate that is only close to the clock
    cuts.append(old | {"rate": round(clock + 5e-5, 6)})
    made = [
        service.save_edit(fp, edl=[c], name=str(i))["edit_id"]
        for i, c in enumerate(cuts)
    ]
    assert service.correct_drift(fp, edit_id=first)["drift"]["reset"] == {}
    assert [_cut(service, fp, e).rate for e in made] == [c["rate"] for c in cuts]


@needs_ffmpeg
def test_a_speed_set_after_an_undo_is_kept(project, monkeypatch):
    """Undo dropped the mark that says the edit was swept, so it was swept again."""
    service, fp, cid = project
    d = Drift(k=K, offset_s=FIT_OFFSET, residual_s=0.0, n=8)
    b = service.save_edit(
        fp, edl=[{"song_start": 53.0, "song_end": 60.0, "clip_id": cid}]
    )["edit_id"]
    service.rename_edit(fp, edit_id=b, name="renamed")
    first = _store(service, fp, cid, monkeypatch, d)
    for step in (service.undo_edit, service.redo_edit):
        step(fp, edit_id=b)
        index = _index(service, fp, b)
        service.set_cut(fp, edit_id=b, index=index, rate=0.997)
        assert service.correct_drift(fp, edit_id=first)["drift"]["reset"] == {}
        assert _cut(service, fp, b).rate == 0.997
        service.undo_edit(fp, edit_id=b)  # leaves the speed to redo


@needs_ffmpeg
def test_a_speed_set_after_a_redo_is_kept(project, monkeypatch):
    """The version redo brings back was never swept: the drift came after the undo."""
    service, fp, cid = project
    d = Drift(k=K, offset_s=FIT_OFFSET, residual_s=0.0, n=8)
    b = service.save_edit(
        fp, edl=[{"song_start": 53.0, "song_end": 60.0, "clip_id": cid}]
    )["edit_id"]
    service.rename_edit(fp, edit_id=b, name="renamed")
    service.undo_edit(fp, edit_id=b)
    first = _store(service, fp, cid, monkeypatch, d)
    service.redo_edit(fp, edit_id=b)
    service.set_cut(fp, edit_id=b, index=_index(service, fp, b), rate=0.997)
    assert service.correct_drift(fp, edit_id=first)["drift"]["reset"] == {}
    assert _cut(service, fp, b).rate == 0.997


@needs_ffmpeg
@pytest.mark.parametrize("before_the_drift", [False, True])
def test_an_old_retiming_with_a_slip_on_top_is_still_reset_after_an_undo(
    project, monkeypatch, before_the_drift
):
    """Its slip is no longer the old one to the digit, so only the rate tells: a
    version brought back with it must not count as swept."""
    service, fp, cid = project
    d = Drift(k=K, offset_s=FIT_OFFSET, residual_s=0.0, n=8)
    old = _old_retiming(cid, d)
    slipped = old | {"slip_s": round(old["slip_s"] + 0.2, 4)}
    b = service.save_edit(fp, edl=[slipped])["edit_id"]
    if before_the_drift:  # only in the history when the drift is stored
        plain = {"song_start": 53.0, "song_end": 60.0, "clip_id": cid}
        service.replace_edit(fp, edit_id=b, edl=[plain])
    first = _store(service, fp, cid, monkeypatch, d)
    service.undo_edit(fp, edit_id=b)
    assert _cut(service, fp, b).rate == slipped["rate"]
    assert service.correct_drift(fp, edit_id=first)["drift"]["reset"] == {b: 1}
    e = _cut(service, fp, b)
    assert (e.rate, e.slip_s) == (1.0, pytest.approx(0.2, abs=1e-3))


@needs_ffmpeg
def test_a_speed_set_while_the_drift_is_being_stored_is_kept(project, monkeypatch):
    """#444: between storing the drift and sweeping the edits, a speed set on an old
    edit was read as the old per-cut retiming and taken back."""
    import threading

    service, fp, cid = project
    d = Drift(k=K, offset_s=FIT_OFFSET, residual_s=0.0, n=8)
    b = service.save_edit(
        fp, edl=[{"song_start": 53.0, "song_end": 60.0, "clip_id": cid}]
    )["edit_id"]
    index = _index(service, fp, b)
    person = threading.Thread(
        target=lambda: service.set_cut(fp, edit_id=b, index=index, rate=0.997)
    )
    store = service._store_drift

    def then_a_person_sets_a_speed(*args, **kw):
        out = store(*args, **kw)
        if not person.ident:  # started once
            person.start()
            person.join(timeout=0.5)  # done by now if nothing holds the edits
        return out

    monkeypatch.setattr(service, "_store_drift", then_a_person_sets_a_speed)
    _store(service, fp, cid, monkeypatch, d)
    person.join(timeout=30)
    assert not person.is_alive()
    assert _cut(service, fp, b).rate == 0.997


def _cut_at(service, fp, edit_id, n):
    """The ``n``-th cut (gaps not counted) of an edit, as an entry."""
    from muvid.footage.edl import _as_entry

    edl = service.get_edit(fp, edit_id=edit_id)["edl"]
    return [_as_entry(x) for x in edl if x["clip_id"]][n]


def _index(service, fp, edit_id):
    edl = service.get_edit(fp, edit_id=edit_id)["edl"]
    return next(i for i, x in enumerate(edl) if x["clip_id"])


@needs_ffmpeg
def test_a_slip_added_to_an_old_retiming_is_kept(project, monkeypatch):
    from muvid.footage.edl import clip_in_of

    service, fp, cid = project
    d = Drift(k=K, offset_s=FIT_OFFSET, residual_s=0.0, n=8)
    old = _old_retiming(cid, d)
    b = service.save_edit(fp, edl=[old | {"slip_s": round(old["slip_s"] + 0.2, 4)}])
    _store(service, fp, cid, monkeypatch, d)
    e = _cut(service, fp, b["edit_id"])
    (placed,) = fp.load_alignments()
    assert e.rate == 1.0 and e.slip_s == pytest.approx(0.2, abs=1e-3)
    assert clip_in_of(e, placed) == pytest.approx(d.clip_time(80.0) + 0.2, abs=1e-3)


@needs_ffmpeg
def test_an_edit_the_gate_refuses_is_reset_all_the_same(project, monkeypatch):
    from muvid.footage.edl import clip_in_of

    service, fp, cid = project
    # a clock running fast: the take's placement ends earlier on the song once stored
    d = Drift(k=-K, offset_s=10.26, residual_s=0.0, n=8)
    old = _old_retiming(cid, d) | {"song_end": 85.0}
    edge = {"song_start": 95.0, "song_end": 100.1, "clip_id": cid}
    b = service.save_edit(fp, edl=[old, edge])
    a = service.save_edit(
        fp, edl=[{"song_start": 20.0, "song_end": 30.0, "clip_id": cid}]
    )
    from muvid.footage import drift

    monkeypatch.setattr(drift, "measure_drift", lambda *x, **k: d)
    out = service.correct_drift(fp, edit_id=a["edit_id"])
    assert out["drift"]["reset"] == {b["edit_id"]: 1}
    assert "does not contain" in out["drift"]["invalid"][b["edit_id"]]
    (placed,) = fp.load_alignments()
    first = _cut_at(service, fp, b["edit_id"], 0)
    assert (first.slip_s, first.rate) == (0.0, 1.0)
    assert clip_in_of(first, placed) == pytest.approx(d.clip_time(80.0), abs=1e-3)


def test_the_vocal_slice_is_played_at_the_videos_clock(tmp_path):
    np = pytest.importorskip("numpy")
    sf = pytest.importorskip("soundfile")
    from muvid.footage.scoring.lipsync import _slice_stem

    sr = 16000
    sf.write(tmp_path / "v.wav", np.zeros(sr * 60, dtype="float32"), sr)
    clock = 1 / 1.003
    # 30 s of the clip's own time span 30 / clock s of song
    out = _slice_stem(
        str(tmp_path / "v.wav"),
        start_s=5.0,
        dur_s=30.0 / clock,
        out_dir=str(tmp_path),
        rate=clock,
    )
    assert sf.info(out).duration == pytest.approx(30.0, abs=1e-3)
    same = _slice_stem(
        str(tmp_path / "v.wav"), start_s=5.0, dur_s=30.0, out_dir=str(tmp_path)
    )
    assert sf.info(same).samplerate == sr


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
