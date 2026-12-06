"""Several songs in sequence (muvid#136): one plan per song span, no clip across songs, the
crossfade's audio and picture strings. Pure: synthetic beat grids and a fake clip set; the
ffmpeg filtergraph is asserted, never run."""

from __future__ import annotations

import numpy as np
import pytest

from muvid.footage.edl import EdlEntry, Transition, validate_edl, unplaced
from muvid.footage.music_cut import FreeSource, MusicCut, fill_spans
from muvid.footage.song_sequence import (
    Song,
    audio_filtergraph,
    plan_sequence,
    share_footage,
    song_spans,
)
from muvid.montage.analysis import Analysis, Section


def _analysis(duration: float, bpm: float = 120.0) -> Analysis:
    beat = 60.0 / bpm
    beats = tuple(float(t) for t in np.arange(0.0, duration, beat))
    return Analysis(
        duration=duration,
        tempo_bpm=bpm,
        beats=beats,
        downbeats=beats[::4],
        sections=(
            Section(label="verse", start=0.0, end=duration / 2, energy_db=-20.0),
            Section(label="chorus", start=duration / 2, end=duration, energy_db=-10.0),
        ),
        beat_source="test",
        section_source="test",
    )


def _clips(n: int) -> list[FreeSource]:
    return [FreeSource(f"c{i}", f"/clips/{i}.mp4", duration_s=30.0) for i in range(n)]


def _songs(*durations: float, bpm=120.0):
    return [
        Song(f"/m/{i}.wav", d, analysis=_analysis(d, bpm))
        for i, d in enumerate(durations)
    ]


_FILL = dict(
    envelope_of=lambda s: None,
    anchor_of=lambda s: (0.5, 0.5),
    size_of=lambda p: (1920, 1080),
)


def test_songs_overlap_by_the_crossfade_and_it_never_swallows_a_short_song():
    assert song_spans([30.0, 30.0, 30.0], crossfade_s=3.0) == [
        (0.0, 30.0),
        (27.0, 57.0),
        (54.0, 84.0),
    ]
    assert song_spans([30.0, 4.0], crossfade_s=10.0) == [
        (0.0, 30.0),
        (28.0, 32.0),
    ]  # clamped to 4 / 2
    with pytest.raises(ValueError):
        song_spans([])


def test_the_audio_filtergraph_chains_one_acrossfade_per_boundary():
    g = audio_filtergraph([30.0, 30.0, 30.0], crossfade_s=3.0)
    assert g == (
        "[0:a][1:a]acrossfade=d=3.000000:c1=tri:c2=tri[a1];"
        "[a1][2:a]acrossfade=d=3.000000:c1=tri:c2=tri[aout]"
    )
    assert audio_filtergraph([30.0]) == "[0:a]anull[aout]"
    assert (
        audio_filtergraph([30.0, 30.0], crossfade_s=0.0)
        == "[0:a][1:a]concat=n=2:v=0:a=1[aout]"
    )


def test_footage_is_shared_out_in_order_and_in_proportion_without_overlap():
    chunks, note = share_footage(_clips(9), [10.0, 20.0, 30.0])
    ids = [[c.clip_id for c in ch] for ch in chunks]
    assert (
        ids == [["c0", "c1"], ["c2", "c3", "c4"], ["c5", "c6", "c7", "c8"]]
        and note == ""
    )
    chunks, note = share_footage(_clips(2), [10.0, 20.0, 30.0])
    assert (
        all(len(c) == 2 for c in chunks) and "no clip can be kept to one song" in note
    )
    # every song keeps at least one clip even when it is far shorter than the others
    chunks, _ = share_footage(_clips(3), [1.0, 100.0, 1.0])
    assert [len(c) for c in chunks] == [1, 1, 1]


def test_one_plan_per_song_span_and_no_clip_is_reused_across_songs():
    calls = []

    def spy(path, sources, **kw):
        calls.append((path, [s.clip_id for s in sources], kw["song_duration"]))
        return fill_spans(path, sources, **kw, **_FILL)

    seq = plan_sequence(_songs(24.0, 32.0, 16.0), _clips(9), crossfade_s=2.0, plan=spy)
    assert [c[0] for c in calls] == [
        "/m/0.wav",
        "/m/1.wav",
        "/m/2.wav",
    ]  # one planner run per song
    assert [c[2] for c in calls] == [24.0, 32.0, 16.0]
    used = [set(song["clips"]) for song in seq.report["songs"]]
    assert (
        all(used)
        and not (used[0] & used[1])
        and not (used[1] & used[2])
        and not (used[0] & used[2])
    )
    for song, (_, offered, _) in zip(seq.report["songs"], calls):
        assert set(song["clips"]) <= set(offered)
    assert seq.spans == [(0.0, 24.0), (22.0, 54.0), (52.0, 68.0)]


def test_the_edit_is_contiguous_on_the_joint_timeline_with_a_transition_on_each_boundary():
    seq = plan_sequence(
        _songs(24.0, 32.0),
        _clips(6),
        crossfade_s=2.0,
        **_FILL,
    )
    e = seq.entries
    assert e[0].song_start == 0.0 and e[-1].song_end == pytest.approx(54.0)
    assert all(
        a.song_end == pytest.approx(b.song_start) for a, b in zip(e, e[1:])
    )  # no gap, no overlap
    first_of_second = next(x for x in e if x.song_start == pytest.approx(22.0))
    assert first_of_second.transition == Transition(duration_s=2.0, curve="fade")
    assert e[0].transition is None
    (b,) = seq.report["boundaries"]
    assert b["at"] == 22.0 and b["transition"] == "fade"
    assert seq.report["audio_filtergraph"] == audio_filtergraph(
        [24.0, 32.0], crossfade_s=2.0
    )
    # the joint edit passes the edit gate over the whole span
    places = [unplaced(s.clip_id, s.duration_s) for s in _clips(6)]
    validate_edl(e, places, 54.0, canvas=(1920, 1080))


def test_a_clip_with_no_room_before_its_cut_hard_cuts_and_the_report_says_so():
    def planner(path, sources, **kw):
        return MusicCut(
            entries=[EdlEntry(0.0, 8.0, sources[0].clip_id, source_in=0.0)], report={}
        )

    short = [
        FreeSource(f"c{i}", f"/clips/{i}.mp4", duration_s=8.5) for i in range(2)
    ]  # 8 s cut + 1 s lead > 8.5
    seq = plan_sequence(_songs(8.0, 8.0), short, crossfade_s=2.0, plan=planner)
    assert seq.entries[1].transition is None
    assert "no room" in seq.report["boundaries"][0]["transition"]
    # with room the cut moves its in-point to leave the blend its lead
    seq = plan_sequence(_songs(8.0, 8.0), _clips(2), crossfade_s=2.0, plan=planner)
    assert (
        seq.entries[1].transition == Transition(2.0, "fade")
        and seq.entries[1].source_in == 1.0
    )


def test_one_song_is_the_one_song_plan_unchanged():
    one = plan_sequence(_songs(24.0), _clips(4), **_FILL)
    direct = fill_spans(
        "/m/0.wav", _clips(4), analysis=_analysis(24.0), song_duration=24.0, **_FILL
    )
    assert one.entries == direct.entries
    assert one.report["boundaries"] == [] and one.spans == [(0.0, 24.0)]
    assert one.report["audio_filtergraph"] == "[0:a]anull[aout]"
