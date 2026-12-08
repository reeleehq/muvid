"""The song sequence as the project's song (muvid#136): joined into one file, set as the
song, and cut song by song on each song's own analysis."""

from __future__ import annotations

import shutil
import subprocess

import pytest

pytest.importorskip("nw")

from muvid.footage import service  # noqa: E402
from muvid.footage.errors import FootageError  # noqa: E402
from muvid.footage.music_cut import FreeSource, MusicCut  # noqa: E402
from muvid.footage.song_sequence import (  # noqa: E402
    SongSequence,
    merged_report,
)
from muvid.footage.workspace import FootageWorkspace  # noqa: E402

needs_ffmpeg = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg"
)


@pytest.fixture
def fp(tmp_path, monkeypatch):
    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_warm", lambda *a, **k: None)  # no analysis
    proj = FootageWorkspace.for_email("u@x.com").create_project("p")
    for cid, freq in (("a", 440), ("b", 660)):
        f = tmp_path / f"{cid}.wav"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i"]
            + [f"sine=frequency={freq}:duration=3", str(f)],
            check=True,
        )
        service.add_song_candidate(proj, path=str(f), filename=f.name, candidate_id=cid)
    return proj


@needs_ffmpeg
def test_the_sequence_becomes_the_song(fp):
    service.set_song_sequence(fp, candidate_ids=["a", "b"], crossfade_s=1.0)
    assert service.song_sequence(fp)["in_use"] is False
    out = service.use_song_sequence(fp)
    assert out["song_duration"] == pytest.approx(5.0, abs=0.01)
    assert out["sequence"]["in_use"] is True
    assert fp.song_path().suffix == ".m4a"
    assert [s["duration_s"] for s in fp.song_sequence_mux()["songs"]] == [
        pytest.approx(3.0, abs=0.01)
    ] * 2
    # another order is not the song that was joined
    service.set_song_sequence(fp, candidate_ids=["b", "a"], crossfade_s=1.0)
    assert service.song_sequence(fp)["in_use"] is False
    # and replacing the song retires the record
    service.use_song_candidate(fp, candidate_id="a")
    assert fp.song_sequence_mux() is None


def test_no_sequence_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path / "data"))
    proj = FootageWorkspace.for_email("u@x.com").create_project("p")
    with pytest.raises(FootageError, match="set_song_sequence"):
        service.use_song_sequence(proj)


@needs_ffmpeg
def test_too_long_a_join_is_refused_before_encoding(fp, monkeypatch):
    service.set_song_sequence(fp, candidate_ids=["a", "b"], crossfade_s=1.0)
    monkeypatch.setattr(service, "SONG_MAX_DURATION_S", 4)
    with pytest.raises(FootageError, match="limit is exceeded"):
        service.use_song_sequence(fp)
    assert not fp.has_song()


def _fake_fill(calls):
    """A planner that records what it is asked and puts one cut per window."""
    from muvid.footage.edl import EdlEntry

    def fill(song_path, sources, *, spans=None, **kw):
        calls.append((song_path, [s.clip_id for s in sources], spans, kw))
        (a, b), = spans or [(0.0, kw["song_duration"])]
        entry = EdlEntry(a, b, sources[0].clip_id)
        report = {
            "n_cuts": 1,
            "uses": {sources[0].clip_id: 1},
            "sections": [{"label": "A", "start": 0.0, "end": 1.0}],
            "order": kw["order"],
            "uncovered_s": 0.0,
        }
        return MusicCut(entries=[entry], report=report)

    return fill


@needs_ffmpeg
def test_a_joined_song_is_cut_song_by_song(fp, monkeypatch):
    from muvid.footage import music_cut, song_sequence as ss

    service.set_song_sequence(fp, candidate_ids=["a", "b"], crossfade_s=1.0)
    service.use_song_sequence(fp)
    monkeypatch.setattr(service, "_candidate_analysis", lambda fp, cid: f"of-{cid}")
    calls: list = []
    fake = _fake_fill(calls)
    real = ss.plan_sequence
    monkeypatch.setattr(
        ss, "plan_sequence", lambda *a, **kw: real(*a, plan=fake, **kw)
    )
    monkeypatch.setattr(music_cut, "fill_spans", fake)
    sources = [
        FreeSource("late", "/late.jpg", kind="still", taken_at=20.0),
        FreeSource("early", "/early.jpg", kind="still", taken_at=10.0),
    ]
    entries, report = service._music_fill(fp, [], sources, fp.song_duration())
    # each song planned once, on its own analysis, with its own share, in order taken
    assert [(c[1], c[3]["analysis"]) for c in calls] == [
        (["early"], "of-a"),
        (["late"], "of-b"),
    ]
    assert [e.clip_id for e in entries] == ["early", "late"]
    assert entries[-1].song_end == pytest.approx(fp.song_duration())
    assert report["n_cuts"] == 2 and len(report["sequence"]["songs"]) == 2


def test_merged_report_moves_times_and_adds_counts():
    def plan(n, fit):
        return {
            "n_cuts": n,
            "uses": {"c": n},
            "sections": [{"label": "A", "start": 1.0, "end": 2.0}],
            "affect_fit": fit,
            "grid_note": "same note",
        }

    seq = SongSequence(
        entries=[1, 2, 3],
        spans=[(0.0, 10.0), (8.0, 28.0)],
        report={
            "crossfade_s": 2.0,
            "boundaries": [],
            "songs": [
                {"span": [0, 10], "shown": [0, 9], "clips": [], "cuts": 1,
                 "plan": plan(1, 1.0)},
                {"span": [8, 28], "shown": [9, 28], "clips": [], "cuts": 2,
                 "plan": plan(2, 0.0)},
            ],
        },
    )
    out = merged_report(seq)
    assert out["n_cuts"] == 3 and out["uses"] == {"c": 3}
    assert [s["start"] for s in out["sections"]] == [1.0, 9.0]
    assert out["affect_fit"] == pytest.approx(9 / 28)
    assert out["grid_note"] == "same note"


def test_a_photo_blends_in_at_a_song_boundary():
    from muvid.footage.edl import EdlEntry
    from muvid.footage.song_sequence import Song, plan_sequence

    def fill(song_path, sources, *, spans, **kw):
        ((a, b),) = spans
        entry = EdlEntry(a, b, sources[0].clip_id, source_in=0.0)
        return MusicCut(entries=[entry], report={})

    stills = [FreeSource(c, f"/{c}.jpg", kind="still") for c in ("p", "q")]
    seq = plan_sequence([Song("/a.wav", 10.0), Song("/b.wav", 10.0)], stills, plan=fill)
    assert seq.report["gate"] == "ok"
    assert seq.report["boundaries"][0]["transition"] == "fade"
    assert seq.entries[1].transition is not None


@needs_ffmpeg
def test_the_join_does_not_take_the_first_songs_format(fp, tmp_path):
    rich = tmp_path / "rich.wav"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=duration=3"]
        + ["-ac", "2", "-ar", "48000", str(rich)],
        check=True,
    )
    service.add_song_candidate(fp, path=str(rich), candidate_id="rich")
    service.set_song_sequence(fp, candidate_ids=["a", "rich"], crossfade_s=1.0)
    service.use_song_sequence(fp)  # "a" is mono 44.1 kHz
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=sample_rate,channels"]
        + ["-of", "csv=p=0", str(fp.song_path())],
        check=True,
        capture_output=True,
        text=True,
    )
    assert probe.stdout.strip() == "48000,2"


@needs_ffmpeg
def test_why_a_join_is_cut_as_one_song(fp, monkeypatch):
    service.set_song_sequence(fp, candidate_ids=["a", "b"], crossfade_s=1.0)
    service.use_song_sequence(fp)
    monkeypatch.setattr(service, "declared_beat_grid", lambda fp: {"beats": []})
    assert "declared" in service._joined_songs(fp)[2]
    monkeypatch.setattr(service, "declared_beat_grid", lambda fp: None)
    service.remove_song_candidate(fp, candidate_id="b")
    parts, _, note = service._joined_songs(fp)
    assert parts is None and "no longer" in note
