"""One analysis behind a joined song (muvid#136): ``song_analysis`` of a song sequence is
each song's own grid laid on the joint timeline, so the readers (``explain_edit``, the
editor's beat lane, ``propose_promo``) see the beats ``propose_edit`` cut on. No ffmpeg,
no audio model: synthetic analyses stand in for the measured ones."""

from __future__ import annotations

import pytest

from muvid.footage import service
from muvid.footage.music_cut import FreeSource, MusicCut, extend_grid
from muvid.footage.song_sequence import Song, plan_sequence, sequence_analysis
from muvid.montage.analysis import Analysis, Section

#: Two songs at different paces; neither has a beat on the picture's switch (7.0 s).
DUR_A, BPM_A = 8.0, 72.0
DUR_B, BPM_B = 6.0, 150.0
CROSSFADE_S = 2.0


def _grid(bpm: float, dur: float, *, lead_s: float = 0.0) -> Analysis:
    """A steady grid from ``lead_s`` (a late first beat is carried back by the cutter)."""
    step = 60.0 / bpm
    beats = tuple(
        round(lead_s + k * step, 4)
        for k in range(int(dur / step) + 1)
        if lead_s + k * step < dur
    )
    return Analysis(
        duration=dur,
        tempo_bpm=bpm,
        beats=beats,
        downbeats=beats[::4],
        sections=(
            Section(label="verse", start=0.0, end=dur / 2),
            Section(label="chorus", start=dur / 2, end=dur),
        ),
        cut_rank=tuple(0.5 for _ in beats),
    )


ANALYSES = {"a": _grid(BPM_A, DUR_A, lead_s=2.0), "b": _grid(BPM_B, DUR_B)}


def _recording_planner(seen: list):
    """A planner that keeps, on the joint timeline's terms, the beats it was handed for
    its window, read the way :func:`~muvid.footage.music_cut.fill_spans` reads them
    (the song's grid carried over the song's own length)."""
    from muvid.footage.edl import EdlEntry

    def plan(song_path, sources, *, spans, analysis, song_duration, **kw):
        ((a, b),) = spans
        grid, _ = extend_grid(analysis, song_duration)
        closed = b >= song_duration  # the last song keeps a beat on its very end
        seen.append([t for t in grid.beats if a <= t < b or (closed and t == b)])
        return MusicCut(entries=[EdlEntry(a, b, sources[0].clip_id)], report={})

    return plan


def _songs():
    return [
        Song("/a.wav", DUR_A, ANALYSES["a"]),
        Song("/b.wav", DUR_B, ANALYSES["b"]),
    ]


def test_the_joined_grid_is_the_grids_the_songs_were_cut_on():
    seen: list = []
    stills = [FreeSource(c, f"/{c}.jpg", kind="still") for c in ("p", "q")]
    seq = plan_sequence(
        _songs(), stills, crossfade_s=CROSSFADE_S, plan=_recording_planner(seen)
    )
    planned = [start + t for (start, _), beats in zip(seq.spans, seen) for t in beats]
    joined = sequence_analysis(_songs(), crossfade_s=CROSSFADE_S)
    assert joined.beats == pytest.approx(planned)
    # what every reader does to it first leaves it as it is: no beat across the join
    again, _ = extend_grid(joined, joined.duration)
    assert again.beats == joined.beats
    # each part keeps its own pace; the whole is weighed by how long each is shown
    assert [p.tempo_bpm for p in joined.parts] == [BPM_A, BPM_B]
    assert [(p.start, p.end) for p in joined.parts] == [(0.0, 7.0), (7.0, 12.0)]
    assert joined.tempo_at(3.0) == BPM_A and joined.tempo_at(9.0) == BPM_B
    assert joined.tempo_bpm == pytest.approx((BPM_A * 7 + BPM_B * 5) / 12)
    assert joined.duration == pytest.approx(12.0)
    # the per-beat rank and the bars follow the beats that were kept
    assert len(joined.cut_rank) == len(joined.beats)
    assert set(joined.downbeats) <= set(joined.beats)
    # sections stop where the picture moves to the next song
    assert [(s.label, s.start, s.end) for s in joined.sections] == [
        ("verse", 0.0, 4.0),
        ("chorus", 4.0, 7.0),
        ("verse", 7.0, 9.0),
        ("chorus", 9.0, 12.0),
    ]
    # the first song's late first beat was carried back, and the part says where
    assert joined.parts[0].carried and joined.parts[0].carried[0][0] == 0.0
    assert joined.parts[0].grid_note == ""  # only a lead-in: nothing worth saying


def test_the_real_planners_cuts_land_on_the_joined_grid():
    """The music cutter itself (no fake): every cut it places starts on a beat of the
    joined analysis, or on a section's edge, or where the picture moves to the next song."""
    stills = [FreeSource(c, f"/{c}.jpg", kind="still") for c in "pqrstuvw"]
    seq = plan_sequence(
        _songs(),
        stills,
        crossfade_s=CROSSFADE_S,
        size_of=lambda path: (1920, 1080),  # no picture is opened
        affect_of=None,
        archetype="beat_cut",
    )
    joined = sequence_analysis(_songs(), crossfade_s=CROSSFADE_S)
    edges = {0.0} | {p.start for p in joined.parts}
    edges |= {s.start for s in joined.sections}
    landed = [
        e.song_start
        for e in seq.entries
        if not any(abs(e.song_start - x) < 1e-6 for x in edges)
    ]
    assert landed, "the plan put no cut on a beat: nothing was checked"
    for t in landed:
        assert min(abs(t - b) for b in joined.beats) < 1e-3, t


def test_a_joined_analysis_survives_its_cache_shape():
    joined = sequence_analysis(_songs(), crossfade_s=CROSSFADE_S)
    assert Analysis.from_dict(joined.to_dict()).parts == joined.parts
    # one song's record is what it was: no parts key
    assert "parts" not in ANALYSES["a"].to_dict()


# ---------------------------------------------------------------------------
# the project: song_analysis is the one source
# ---------------------------------------------------------------------------


@pytest.fixture
def fp(tmp_path, monkeypatch):
    """A project whose song is a join of candidates ``a`` and ``b`` (the join itself is
    not encoded: the record ``use_song_sequence`` writes is written directly)."""
    from muvid.catalog import hash_file
    from muvid.footage.workspace import FootageWorkspace

    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_warm", lambda *a, **k: None)
    monkeypatch.setattr(service, "_candidate_analysis", lambda fp, cid: ANALYSES[cid])
    monkeypatch.setattr(
        service,
        "_measured_song_analysis",
        lambda fp, **kw: _grid(100.0, DUR_A + DUR_B - CROSSFADE_S),
    )
    proj = FootageWorkspace.for_email("u@x.com").create_project("p")
    durations = {"a": DUR_A, "b": DUR_B}
    for cid, dur in durations.items():
        f = tmp_path / f"{cid}.wav"
        f.write_bytes(f"RIFF-{cid}".encode())
        service.add_song_candidate(
            proj, path=str(f), filename=f.name, candidate_id=cid, duration_s=dur
        )
    joined = tmp_path / "joined.m4a"
    joined.write_bytes(b"joined")
    proj.set_song(
        str(joined),
        ext=".m4a",
        name="a + b.m4a",
        duration_s=DUR_A + DUR_B - CROSSFADE_S,
        joined_from={
            "crossfade_s": CROSSFADE_S,
            "songs": [
                {"song_hash": hash_file(tmp_path / f"{c}.wav"), "duration_s": d}
                for c, d in durations.items()
            ],
        },
    )
    assert proj.song_sequence_mux() is not None
    return proj


def test_the_readers_get_the_beats_propose_edit_cut_on(fp, monkeypatch):
    from muvid.footage import song_sequence as ss

    seen: list = []
    real = ss.plan_sequence
    monkeypatch.setattr(
        ss,
        "plan_sequence",
        lambda *a, **kw: real(*a, **{**kw, "plan": _recording_planner(seen)}),
    )
    sources = [FreeSource(c, f"/{c}.jpg", kind="still") for c in ("p", "q")]
    service._music_fill(fp, [], sources, fp.song_duration())
    spans = ss.song_spans([DUR_A, DUR_B], crossfade_s=CROSSFADE_S)
    planned = [start + t for (start, _), beats in zip(spans, seen) for t in beats]
    # what explain_edit and propose_promo read, and the editor's beat lane
    read, _ = extend_grid(service.song_analysis(fp), fp.song_duration())
    assert read.beats == pytest.approx(planned)
    assert [p.tempo_bpm for p in read.parts] == [BPM_A, BPM_B]
    # beat_grid's "carried" is read part by part too
    carried = service._song_shape(fp)["carried"]
    assert carried == [list(c) for p in read.parts for c in p.carried]


def test_the_report_names_each_songs_tempo(fp):
    """What propose_edit records as the tempos that chose each style (muvid#442)."""
    sources = [FreeSource(c, f"/{c}.jpg", kind="still") for c in ("p", "q")]
    _, report = service._music_fill(fp, [], sources, fp.song_duration())
    songs = report["sequence"]["songs"]
    assert [x["tempo_bpm"] for x in songs] == [BPM_A, BPM_B]


def test_a_join_not_cut_song_by_song_reads_as_one_song(fp, monkeypatch):
    whole = _grid(100.0, DUR_A + DUR_B - CROSSFADE_S)
    monkeypatch.setattr(service, "_joined_songs", lambda fp: (None, 0.0, ""))
    assert service.song_analysis(fp) == whole and not whole.parts


def test_a_single_song_is_unchanged(tmp_path, monkeypatch):
    from muvid.footage.workspace import FootageWorkspace

    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_warm", lambda *a, **k: None)
    measured = _grid(BPM_A, DUR_A, lead_s=2.0)
    monkeypatch.setattr(service, "_measured_song_analysis", lambda fp, **kw: measured)
    proj = FootageWorkspace.for_email("u@x.com").create_project("p")
    song = tmp_path / "song.wav"
    song.write_bytes(b"RIFF-one")
    service.set_song(proj, path=str(song), filename="song.wav", duration_s=DUR_A)
    assert proj.song_sequence_mux() is None
    got = service.song_analysis(proj)
    assert got is measured
    # the readers still carry a single song's grid themselves, as before
    carried, note = extend_grid(got, DUR_A)
    assert carried.beats[0] < measured.beats[0] and note is None


# ---------------------------------------------------------------------------
# review fixes: what the readers say of a joined song
# ---------------------------------------------------------------------------


def test_a_songs_carried_note_is_on_the_joint_clock_and_names_the_song():
    # song b's beat stops 3 s into it (9.0 s on the joint timeline)
    quiet = _grid(BPM_B, 3.0)
    late = Analysis(
        duration=DUR_B,
        tempo_bpm=BPM_B,
        beats=quiet.beats,
        downbeats=quiet.downbeats,
    )
    songs = [Song("/a.wav", DUR_A, ANALYSES["a"]), Song("/b.wav", DUR_B, late)]
    joined = sequence_analysis(songs, crossfade_s=CROSSFADE_S)
    note = joined.parts[1].grid_note
    assert note.startswith("in song 2, ") and "0:08.8" in note  # 6.0 + 2.8, not 0:02.8
    _, said = extend_grid(joined, joined.duration)
    assert said == note


def _explained(joined, selection, *, fades=False):
    from muvid.footage.edl import EdlEntry, Transition
    from muvid.footage.explain import explain

    fade = Transition(0.5) if fades else None
    entries = [
        EdlEntry(float(a), float(a + 2), "v", source_in=0.0, transition=a and fade or None)
        for a in (0, 2, 4)
    ]
    return explain(
        entries,
        analysis=joined,
        song_duration=joined.duration,
        clips={"v": {"name": "v", "kind": "video", "role": None}},
        selection=selection,
    )["summary"]


def test_explain_gives_each_songs_pace_where_each_song_picked_its_style():
    from muvid.footage.explain import SONG_BY_SONG
    from muvid.footage.music_cut import SLOW_TEMPO_BPM

    assert BPM_A < SLOW_TEMPO_BPM <= BPM_B  # one song of fades, one of hard cuts
    joined = sequence_analysis(_songs(), crossfade_s=CROSSFADE_S)
    said = _explained(joined, {"strategy": "music", SONG_BY_SONG: True})
    assert "Song 1 is about 72 beats a minute, so Reelee picked fades" in said
    assert "song 2 is about 150 beats a minute, so Reelee picked hard cuts" in said
    assert f"about {round(joined.tempo_bpm)} beats" not in said  # no averaged pace


def test_a_joined_song_cut_as_one_is_explained_by_its_one_pace():
    """Videos synced to the joined song: the rest was cut as ONE song, its style
    picked from the joint tempo, so that is the pace explain gives."""
    joined = sequence_analysis(_songs(), crossfade_s=CROSSFADE_S)
    said = _explained(joined, {"strategy": "music"})
    assert f"The song is about {round(joined.tempo_bpm)} beats a minute" in said
    assert "Song 1 is about" not in said


def test_the_tempo_an_edit_recorded_wins_over_a_recomputed_one():
    """muvid#442: an edit's own tempo, not the analysis of today."""
    from muvid.footage.explain import STYLE_TEMPOS

    joined = sequence_analysis(_songs(), crossfade_s=CROSSFADE_S)
    said = _explained(joined, {"strategy": "music", STYLE_TEMPOS: [80.0]}, fades=True)
    assert "about 80 beats a minute, so Reelee picked fades" in said


def test_the_recorded_style_wins_at_the_threshold():
    """91.996 bpm picked fades and is recorded as 92.0."""
    from muvid.footage.explain import STYLE_TEMPOS, STYLES_PICKED

    joined = sequence_analysis(_songs(), crossfade_s=CROSSFADE_S)
    selection = {STYLE_TEMPOS: [92.0], STYLES_PICKED: ["ballad_dissolve"]}
    said = _explained(joined, {"strategy": "music", **selection}, fades=True)
    assert "about 92 beats a minute, so Reelee picked fades" in said


def test_an_unrecorded_pace_the_cuts_contradict_is_not_named():
    from muvid.footage.music_cut import SLOW_TEMPO_BPM

    joined = sequence_analysis(_songs(), crossfade_s=CROSSFADE_S)
    assert joined.tempo_bpm >= SLOW_TEMPO_BPM  # would say hard cuts
    said = _explained(joined, {"strategy": "music"}, fades=True)
    assert "beats a minute" not in said


def test_a_single_songs_unrecorded_pace_the_cuts_contradict_is_not_named():
    """#449: an edit made before its tempo was recorded, then another beat grid set."""
    from muvid.footage.music_cut import SLOW_TEMPO_BPM

    single = _flat(20.0, 120.0)
    assert single.tempo_bpm >= SLOW_TEMPO_BPM  # would say hard cuts
    music = {"strategy": "music"}
    assert "beats a minute" not in _explained(single, music, fades=True)
    assert "so Reelee picked hard cuts" in _explained(single, music)
    # a fade added by hand since does not contradict the style
    by_hand = _explained(single, music | {"recut_by_hand": True}, fades=True)
    assert "so Reelee picked hard cuts" in by_hand


def _flat(dur: float, bpm: float, source: str = "energy") -> Analysis:
    g = _grid(bpm, dur)
    return Analysis(
        duration=dur,
        tempo_bpm=bpm,
        beats=g.beats,
        downbeats=g.downbeats,
        sections=(Section(label="verse", start=0.0, end=dur),),
        section_source=source,
    )


def test_two_flat_songs_are_no_shape_and_differing_sources_are_mixed(fp, monkeypatch):
    flat = {"a": _flat(DUR_A, BPM_A), "b": _flat(DUR_B, BPM_B)}
    monkeypatch.setattr(service, "_candidate_analysis", lambda fp, cid: flat[cid])
    shape = service._song_shape(fp)
    assert len(shape["sections"]) == 2  # one per song ...
    assert shape["sections_source"] == "none"  # ... but neither song has a shape
    assert shape["sections_basis"] == "energy"
    # explain judges the one-long-stretch rule song by song too (each ~half the whole)
    said = _explained(service.song_analysis(fp), {"strategy": "music"})
    assert "Song 1 was heard as one long stretch" in said
    assert "Song 2 was heard as one long stretch" in said
    flat["b"] = _flat(DUR_B, BPM_B, source="structure")  # one structural section stands
    shape = service._song_shape(fp)
    assert shape["sections_source"] == "measured"
    assert shape["sections_basis"] == "mixed"


def test_an_unranked_song_keeps_the_others_accents():
    plain = _grid(BPM_B, DUR_B)
    unranked = Analysis(
        duration=DUR_B, tempo_bpm=BPM_B, beats=plain.beats, downbeats=plain.downbeats
    )
    songs = [Song("/a.wav", DUR_A, ANALYSES["a"]), Song("/b.wav", DUR_B, unranked)]
    joined = sequence_analysis(songs, crossfade_s=CROSSFADE_S)
    assert len(joined.cut_rank) == len(joined.beats)
    in_b = [r for t, r in zip(joined.beats, joined.cut_rank) if t >= 7.0]
    in_a = [r for t, r in zip(joined.beats, joined.cut_rank) if t < 7.0]
    assert in_b and set(in_b) == {0.0} and 0.5 in in_a


def test_parts_meet_exactly():
    durations = (100.1, 7.3, 9.7)
    songs = [Song(f"/{k}.wav", d, _grid(120.0, d)) for k, d in enumerate(durations)]
    joined = sequence_analysis(songs, crossfade_s=2.2)
    for before, after in zip(joined.parts, joined.parts[1:]):
        assert after.start == before.end


def test_a_promo_dissolve_follows_the_pace_of_the_song_playing():
    from muvid.footage.promo import Shot, plan_promo

    joined = sequence_analysis(_songs(), crossfade_s=CROSSFADE_S)
    shots = [Shot(clip_id=c, transition="dissolve") for c in ("p", "q")]
    stills = {"p": None, "q": None}

    def dissolve(span):
        plan = plan_promo(joined, shots, clip_durations=stills, span=span)
        return next(e.transition.duration_s for e in plan.entries if e.transition)

    slow, fast = dissolve((0.0, 6.0)), dissolve((7.0, 12.0))
    assert slow == pytest.approx(60.0 / BPM_A, abs=1e-3)  # one beat of song a
    assert fast == pytest.approx(0.4)  # one beat of song b (0.4 s), the floor
    assert slow > fast


def test_an_edit_cut_song_by_song_is_recorded_and_explained_so(fp, tmp_path):
    from muvid.footage.explain import SONG_BY_SONG

    for cid in ("v1", "v2"):
        clip = tmp_path / f"{cid}.mp4"
        clip.write_bytes(cid.encode())
        service.add_clip(fp, path=str(clip), clip_id=cid, duration_s=30.0)
        service.set_has_song(fp, clip_id=cid, has_song="no")
    made = service.propose_edit(fp)
    record = fp.read_edit(made["edit_id"])
    assert record["selection"].get(SONG_BY_SONG) is True
    said = service.explain_edit(fp, edit_id=made["edit_id"])["summary"]
    assert "Song 1 is about 72 beats a minute" in said
