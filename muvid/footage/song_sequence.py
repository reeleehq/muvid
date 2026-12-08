"""Several songs, one after another: the plan for a footage edit cut to a playlist (muvid#136).

Today a footage project has exactly one song. A longer piece (a playlist, one song per
part of a day) is the same edit over the songs laid end to end, each blending into the
next. This module is the pure half of that, with nothing rendered and no file written:

* :func:`song_spans`: where each song sits on the joint timeline. Song ``n + 1`` starts
  ``crossfade_s`` before song ``n`` ends (the two overlap while the audio crossfades);
  the picture changes at the middle of that overlap, where the picture blend is centred.
* :func:`plan_sequence`: the planner run ONCE PER SONG SPAN (:func:`muvid.footage.music_cut.fill_spans`
  over the part of that song the picture shows, on its own beat grid), on a share of the
  footage that no other song uses (the shared no-reuse rule), the entries shifted onto the
  joint timeline, a picture transition (:class:`muvid.footage.edl.Transition`) on the first
  cut of every song after the first, and the whole edit checked by the edit gate
  (:func:`muvid.footage.edl.validate_edl`); a boundary the gate refuses hard-cuts instead.
* :func:`sequence_analysis`: ONE analysis of the songs laid end to end, each on the grid
  its cuts were placed on, for whatever reads the joined song's beats (an explanation, an
  editor's beat lane, a promo).
* :func:`audio_filtergraph`: the ffmpeg ``acrossfade`` chain that joins the songs, as a
  string (the render hands it to ffmpeg; nothing here runs it).

The footage is shared out in the order it is given (so a chronological order survives),
contiguous and in proportion to each song's length, by seconds of footage (a still counts
:data:`STILL_SHARE_S`); with fewer clips than songs there is
nothing to share, every song gets them all, and the report says so.

>>> song_spans([10.0, 20.0], crossfade_s=2.0)
[(0.0, 10.0), (8.0, 28.0)]
>>> audio_filtergraph([10.0, 20.0], crossfade_s=2.0)
'[0:a][1:a]acrossfade=d=2.000000:c1=qsin:c2=qsin[aout]'
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Callable, Optional, Sequence

from muvid.footage.edl import (
    MAX_EDL_ENTRIES,
    STILL_DURATION_S,
    Transition,
    in_point_bounds,
    unplaced,
    validate_edl,
)
from muvid.footage.music_cut import FreeSource, MusicCut, fill_spans

__all__ = [
    "DFLT_AUDIO_CURVE",
    "DFLT_CROSSFADE_S",
    "DFLT_TRANSITION_CURVE",
    "Song",
    "SongSequence",
    "audio_filtergraph",
    "merged_report",
    "mux_sequence_audio",
    "plan_sequence",
    "sequence_analysis",
    "share_footage",
    "song_spans",
]

#: How long one song blends into the next (seconds); never more than half the shorter song.
DFLT_CROSSFADE_S = 2.0
#: The picture transition on a song boundary (a :class:`~muvid.footage.edl.Transition` curve).
DFLT_TRANSITION_CURVE = "fade"
#: The ffmpeg ``acrossfade`` curve of both sides: ``qsin`` (quarter sine) is the equal-power
#: pair for two unrelated songs (``tri``, ffmpeg's own default, dips about 3 dB in the middle).
DFLT_AUDIO_CURVE = "qsin"
#: The one format every song is brought to before they are joined: ``acrossfade``
#: otherwise gives the whole join the FIRST input's rate and channels.
DFLT_AUDIO_FORMAT = "sample_rates=48000:channel_layouts=stereo"
#: A joined song's ``beat_source`` / ``section_source`` when its songs' differ.
MIXED = "mixed"
#: Label the audio filtergraph's result carries.
AUDIO_OUT = "aout"


@dataclass(frozen=True)
class Song:
    """One song of the sequence: its file, its length, and (optionally) its analysis
    (:func:`muvid.montage.analysis.analyze`; ``None`` analyses the file)."""

    path: str
    duration_s: float
    analysis: Any = None


@dataclass
class SongSequence:
    """The sequence plan: every cut on the joint timeline, where each song sits, and an
    account of it (``report``: the crossfade, each song's clips, the transitions)."""

    entries: list = field(default_factory=list)
    spans: list[tuple[float, float]] = field(default_factory=list)
    report: dict = field(default_factory=dict)


def _crossfade(durations: Sequence[float], crossfade_s: float) -> float:
    """``crossfade_s`` clamped to half the shortest song (a longer blend would swallow it)."""
    if crossfade_s < 0:
        raise ValueError(f"crossfade_s must be >= 0, got {crossfade_s}")
    return min(float(crossfade_s), min(durations) / 2.0) if len(durations) > 1 else 0.0


def song_spans(
    durations: Sequence[float], *, crossfade_s: float = DFLT_CROSSFADE_S
) -> list[tuple[float, float]]:
    """``(start, end)`` of each song on the joint timeline: each starts ``crossfade_s``
    before the one before it ends.

    >>> song_spans([30.0, 30.0, 30.0], crossfade_s=3.0)
    [(0.0, 30.0), (27.0, 57.0), (54.0, 84.0)]
    >>> song_spans([30.0])
    [(0.0, 30.0)]
    """
    if not durations:
        raise ValueError("no songs")
    xf = _crossfade(durations, crossfade_s)
    spans, start = [], 0.0
    for d in durations:
        spans.append((start, start + float(d)))
        start += float(d) - xf
    return spans


def audio_filtergraph(
    durations: Sequence[float],
    *,
    crossfade_s: float = DFLT_CROSSFADE_S,
    curve: str = DFLT_AUDIO_CURVE,
    input_offset: int = 0,
    input_format: Optional[str] = None,
) -> str:
    """The ffmpeg ``-filter_complex`` that joins the songs' audio, ``input_offset``
    (default 0) the index of the first song among ffmpeg's inputs, with an ``acrossfade``
    at each boundary, its result labelled ``[aout]``. The durations are the audio FILES'
    (``acrossfade`` needs each input longer than the fade). ``input_format`` (an
    ``aformat`` argument) brings every input to one format first.

    >>> audio_filtergraph([30.0, 30.0, 30.0], crossfade_s=3.0).count("acrossfade")
    2
    >>> audio_filtergraph([30.0])
    '[0:a]anull[aout]'
    >>> audio_filtergraph([30.0, 30.0], crossfade_s=2.0, input_offset=1)
    '[1:a][2:a]acrossfade=d=2.000000:c1=qsin:c2=qsin[aout]'
    """
    if not durations:
        raise ValueError("no songs")
    xf = _crossfade(durations, crossfade_s)
    n, k0 = len(durations), int(input_offset)
    ins = [f"[{k0 + i}:a]" for i in range(n)]
    parts: list[str] = []
    if input_format:
        parts = [f"{x}aformat={input_format}[f{i}]" for i, x in enumerate(ins)]
        ins = [f"[f{i}]" for i in range(n)]
    if n == 1:
        return ";".join([*parts, f"{ins[0]}anull[{AUDIO_OUT}]"])
    if xf <= 0:
        join = f"{''.join(ins)}concat=n={n}:v=0:a=1[{AUDIO_OUT}]"
        return ";".join([*parts, join])
    left = ins[0]
    for i in range(1, n):
        out = f"[{AUDIO_OUT}]" if i == n - 1 else f"[a{i}]"
        parts.append(f"{left}{ins[i]}acrossfade=d={xf:.6f}:c1={curve}:c2={curve}{out}")
        left = out
    return ";".join(parts)


def mux_sequence_audio(
    songs: Sequence[Any],
    out: Any,
    *,
    crossfade_s: float = DFLT_CROSSFADE_S,
    curve: str = DFLT_AUDIO_CURVE,
    durations: Optional[Sequence[float]] = None,
    run: Optional[Callable[[list[str]], Any]] = None,
    output_args: Sequence[str] = (),
    input_format: Optional[str] = DFLT_AUDIO_FORMAT,
) -> float:
    """Join the song FILES ``songs`` into one audio file ``out`` (an ffmpeg run of
    :func:`audio_filtergraph`) and return the joint length in seconds: the songs'
    lengths less one crossfade per boundary, the blend clamped as :func:`song_spans`
    clamps it.

    ``durations`` (default: probed from the files) are the audio files' own lengths.
    ``run`` (default :func:`muvid.visualize.ffmpeg.run_ffmpeg`) takes the argument list
    after ffmpeg's global flags, so a caller or a test can see or replace the run. The
    output's format is its extension's; ``output_args`` are ffmpeg's output options
    (codec, bitrate) for it. Raises ``ValueError`` for no songs, or for
    ``durations`` that do not match them.
    """
    paths = [str(p) for p in songs]
    if not paths:
        raise ValueError("no songs")
    if run is None or durations is None:
        from muvid.visualize.ffmpeg import media_duration, run_ffmpeg

        run = run or run_ffmpeg
        durations = durations or [media_duration(p) for p in paths]
    if len(durations) != len(paths):
        raise ValueError(f"{len(durations)} durations for {len(paths)} songs")
    graph = audio_filtergraph(
        durations, crossfade_s=crossfade_s, curve=curve, input_format=input_format
    )
    args: list[str] = []
    for p in paths:
        args += ["-i", p]
    args += ["-filter_complex", graph, "-map", f"[{AUDIO_OUT}]"]
    args += [*output_args, str(out)]
    run(args)
    return song_spans(durations, crossfade_s=crossfade_s)[-1][1]


#: What a still weighs when footage is shared out: about as long as one is held.
#: (:data:`~muvid.footage.edl.STILL_DURATION_S` is the most it *may* be held.)
STILL_SHARE_S = 5.0


def _seconds(src: FreeSource) -> float:
    return float(src.duration_s) if src.duration_s else float(STILL_DURATION_S)


def share_footage(
    sources: Sequence[FreeSource], durations: Sequence[float]
) -> tuple[list[list[FreeSource]], str]:
    """``(chunks, note)``: ``sources`` cut, in the order given, into one contiguous chunk
    per song, none shared, each in proportion to its song's length by seconds of footage
    (a still counts :data:`STILL_SHARE_S`); every song keeps at
    least one clip. With fewer sources than songs every song gets them all, and ``note``
    says so.

    >>> from muvid.footage.music_cut import FreeSource
    >>> s = [FreeSource(f"c{i}", f"/{i}.mp4", duration_s=5.0) for i in range(6)]
    >>> [[x.clip_id for x in c] for c in share_footage(s, [10.0, 20.0])[0]]
    [['c0', 'c1'], ['c2', 'c3', 'c4', 'c5']]
    """
    if any(d <= 0 for d in durations):
        raise ValueError(f"song durations must be > 0, got {list(durations)}")
    n, k = len(sources), len(durations)
    if n < k:
        return [list(sources) for _ in durations], (
            f"{n} clip(s) for {k} songs: no clip can be kept to one song, so every song "
            "may show them all"
        )
    weights = [float(s.duration_s or STILL_SHARE_S) for s in sources]
    centres, run = [], 0.0
    for w in weights:
        centres.append(run + w / 2.0)
        run += w
    total_d, cum = float(sum(durations)), 0.0
    cuts = [0]
    for i, d in enumerate(durations[:-1]):
        cum += d
        target = run * cum / total_d
        at = sum(1 for c in centres if c < target)
        # each song keeps at least one clip, and leaves one for each song after it
        cuts.append(min(max(at, cuts[-1] + 1), n - (k - 1 - i)))
    cuts.append(n)
    return [list(sources[a:b]) for a, b in zip(cuts, cuts[1:])], ""


def _windows(durations: Sequence[float], xf: float) -> list[tuple[float, float]]:
    """Per song, the part of it the picture shows, in its own seconds: from the middle
    of the crossfade in (the first: from 0) to the middle of the crossfade out (the
    last: to its end). The ONE reading shared by :func:`plan_sequence` (where each song
    is cut) and :func:`sequence_analysis` (whose beats the readers see).

    >>> _windows([10.0, 20.0, 10.0], 2.0)
    [(0.0, 9.0), (1.0, 19.0), (1.0, 10.0)]
    """
    last = len(durations) - 1
    return [
        (xf / 2.0 if i > 0 else 0.0, d - xf / 2.0 if i < last else d)
        for i, d in enumerate(durations)
    ]


def sequence_analysis(
    songs: Sequence[Song],
    *,
    crossfade_s: float = DFLT_CROSSFADE_S,
    analyse: Optional[Callable[[str], Any]] = None,
):
    """ONE :class:`~muvid.montage.analysis.Analysis` of the songs played one after
    another: each song's grid carried on its own (as :func:`plan_sequence`'s planner
    carries it, :func:`~muvid.footage.music_cut.extend_grid`), moved onto the joint
    timeline and kept where the picture shows that song, so whatever reads the beats,
    bars and sections of the joined song (an explanation, an editor's beat lane, a
    promo) reads the grids the cuts were placed on. ``parts`` keeps each song's span,
    pace and carried spans; ``tempo_bpm`` is the songs' tempos weighed by how long each
    is shown, and ``beats_per_bar`` the first song's (a song's own: its part). A source
    the songs do not share is :data:`MIXED`; a song without a per-beat rank ranks its
    beats 0.0, so the others' accents still count. A song without an analysis is
    analysed by ``analyse`` (default: the music cutter's own analysis of the file).

    >>> from muvid.montage.analysis import Analysis
    >>> def grid(bpm, d):
    ...     step = 60.0 / bpm
    ...     beats = tuple(round(k * step, 4) for k in range(int(d / step) + 1) if k * step < d)
    ...     return Analysis(duration=d, tempo_bpm=bpm, beats=beats, downbeats=beats[::4])
    >>> a = sequence_analysis([Song("/a", 4.0, grid(60, 4.0)), Song("/b", 4.0, grid(120, 4.0))],
    ...                       crossfade_s=2.0)
    >>> a.beats
    (0.0, 1.0, 2.0, 3.0, 3.5, 4.0, 4.5, 5.0, 5.5)
    >>> [(p.start, p.end, p.tempo_bpm) for p in a.parts], a.tempo_bpm, a.duration
    ([(0.0, 3.0, 60.0), (3.0, 6.0, 120.0)], 90.0, 6.0)
    """
    from muvid.footage.music_cut import _default_analysis, carried_spans, extend_grid
    from muvid.montage.analysis import Analysis, Part, Section

    if not songs:
        raise ValueError("no songs")
    analyse = analyse or _default_analysis
    durations = [float(s.duration_s) for s in songs]
    xf = _crossfade(durations, crossfade_s)
    spans = song_spans(durations, crossfade_s=crossfade_s)
    windows = _windows(durations, xf)
    owns = [s.analysis if s.analysis is not None else analyse(s.path) for s in songs]
    last = len(songs) - 1
    beats: list = []
    downs: list = []
    ranks: list = []
    sections: list = []
    parts: list = []
    for i, (song, own, (start, _), (w0, w1)) in enumerate(
        zip(songs, owns, spans, windows)
    ):
        carried, note = extend_grid(own, song.duration_s, offset_s=start)
        # the next part starts exactly where this one ends (no float seam between them)
        lo, hi = (parts[-1].end if parts else start + w0), start + w1

        def shown(t, lo=lo, hi=hi, closed=i == last):
            return lo <= t < hi or (closed and t == hi)

        kept = [k for k, t in enumerate(carried.beats) if shown(start + t)]
        beats += [start + carried.beats[k] for k in kept]
        rank = carried.cut_rank if len(carried.cut_rank) == len(carried.beats) else ()
        # an unranked song's beats rank 0.0, as a carried beat does (_carried_rank):
        # the other songs' accents still count
        ranks += [rank[k] if rank else 0.0 for k in kept]
        downs += [start + t for t in carried.downbeats if shown(start + t)]
        own_sections = [
            Section(
                label=x.label,
                start=max(start + x.start, lo),
                end=min(start + x.end, hi),
                energy_db=x.energy_db,
            )
            for x in carried.sections
            if start + x.end > lo and start + x.start < hi
        ]
        sections += own_sections
        parts.append(
            Part(
                start=lo,
                end=hi,
                tempo_bpm=float(own.tempo_bpm),
                beats_per_bar=int(own.beats_per_bar),
                carried=tuple(
                    (max(start + a, lo), min(start + b, hi))
                    for a, b in carried_spans(own.beats, song.duration_s)
                    if start + b > lo and start + a < hi
                ),
                grid_note=f"in song {i + 1}, {note}" if note else "",
                section_source=own.section_source,
                n_sections=len(own_sections),
            )
        )
    shown_s = sum(p.end - p.start for p in parts)
    tempo = (
        sum(p.tempo_bpm * (p.end - p.start) for p in parts) / shown_s
        if shown_s > 0
        else float(owns[0].tempo_bpm)
    )

    def one_or_mixed(values):
        found = list(dict.fromkeys(v for v in values if v))
        return found[0] if len(found) == 1 else (MIXED if found else "")

    measured_rank = any(len(a.cut_rank) for a in owns)

    return Analysis(
        duration=spans[-1][1],
        tempo_bpm=tempo,
        beats=tuple(beats),
        downbeats=tuple(downs),
        beats_per_bar=owns[0].beats_per_bar,
        sections=tuple(sections),
        beat_source=one_or_mixed(a.beat_source for a in owns),
        section_source=one_or_mixed(a.section_source for a in owns),
        # the per-bar energies belonged to each song's own bars
        bar_energy_db=(),
        cut_rank=tuple(ranks) if measured_rank else (),
        notes=tuple(dict.fromkeys(n for a in owns for n in a.notes)),
        parts=tuple(parts),
    )


#: What ``plan_sequence`` decides itself, so a caller cannot also pass it.
_OWNED = ("spans", "song_duration", "analysis")


def plan_sequence(
    songs: Sequence[Song],
    sources: Sequence[FreeSource],
    *,
    crossfade_s: float = DFLT_CROSSFADE_S,
    transition_curve: str = DFLT_TRANSITION_CURVE,
    plan: Callable[..., MusicCut] = fill_spans,
    canvas: tuple[int, int] = (1920, 1080),
    **plan_kw: Any,
) -> SongSequence:
    """Free cuts of ``sources`` over ``songs`` played one after another.

    Each song is planned by ``plan`` (default :func:`~muvid.footage.music_cut.fill_spans`,
    the seam a test or another planner replaces; ``plan_kw`` go to it, and ``canvas``
    to it and to the gate) over the part of it the picture shows, on its own beat grid and
    its share of the footage (:func:`share_footage`). The picture changes where the audio
    crossfade is centred, so a song's window starts ``crossfade_s / 2`` in (but the first's)
    and ends ``crossfade_s / 2`` early (but the last's), and the cuts need no trimming. The
    first cut of each later song blends in with a :class:`~muvid.footage.edl.Transition`
    of the crossfade's length, its in-point (and the previous cut's) kept where the clip
    has the room (:func:`~muvid.footage.edl.in_point_bounds`). The whole edit goes through
    :func:`~muvid.footage.edl.validate_edl`; when the gate refuses it the transitions
    are dropped (hard cuts), and the report's ``gate`` says what it said. ``max_cuts`` is
    shared out over the songs by length (the gate's cap is for the whole edit).
    """
    if not songs:
        raise ValueError("no songs")
    clash = [k for k in _OWNED if k in plan_kw]
    if clash:
        raise TypeError(
            f"plan_sequence decides {clash} itself (per song); do not pass "
            f"{'it' if len(clash) == 1 else 'them'}"
        )
    durations = [float(s.duration_s) for s in songs]
    xf = _crossfade(durations, crossfade_s)
    spans = song_spans(durations, crossfade_s=crossfade_s)
    chunks, share_note = share_footage(sources, durations)
    cap = plan_kw.pop("max_cuts", None) or MAX_EDL_ENTRIES
    windows = _windows(durations, xf)
    shown = sum(b - a for a, b in windows)
    per_song: list[dict] = []
    songs_cuts: list[list] = []
    for i, (song, (start, _end), chunk, (w0, w1)) in enumerate(
        zip(songs, spans, chunks, windows)
    ):
        cut = plan(
            song.path,
            chunk,
            analysis=song.analysis,
            song_duration=song.duration_s,
            spans=[(w0, w1)],
            canvas=canvas,
            max_cuts=max(1, int(cap * (w1 - w0) / shown)),
            **plan_kw,
        )
        songs_cuts.append(
            [
                replace(e, song_start=e.song_start + start, song_end=e.song_end + start)
                for e in cut.entries
            ]
        )
        per_song.append(
            {
                "path": song.path,
                "span": [start, spans[i][1]],
                "shown": [start + w0, start + w1],
                "clips": sorted({e.clip_id for e in cut.entries if e.clip_id}),
                "cuts": len(cut.entries),
                "plan": cut.report,
            }
        )
    clips = {s.clip_id: s for s in sources}
    entries, boundaries = _join(songs_cuts, xf, transition_curve, clips)
    gate = _gate(entries, clips, spans[-1][1], canvas)
    if gate != "ok" and any(
        b.get("transition") == transition_curve for b in boundaries
    ):
        # the gate refused: drop the transitions (hard cuts), and say so
        entries = [
            replace(e, transition=None) if _is_lead(e, boundaries) else e
            for e in entries
        ]
        for b in boundaries:
            b["transition"] = "none: the edit gate refused the blend"
        gate = _gate(entries, clips, spans[-1][1], canvas) if entries else gate
    return SongSequence(
        entries=entries,
        spans=spans,
        report={
            "crossfade_s": xf,
            "songs": per_song,
            "boundaries": boundaries,
            "gate": gate,
            "audio_filtergraph": audio_filtergraph(durations, crossfade_s=crossfade_s),
            **({"share_note": share_note} if share_note else {}),
        },
    )


def merged_report(seq: SongSequence) -> dict:
    """``seq`` as ONE music-cut report, in the shape
    :func:`~muvid.footage.music_cut.fill_spans` reports a single song, so what reads a
    report need not know there were several: counts added up, per-video measures
    gathered, times moved onto the joint timeline. What differs song by song (tempo,
    style, beats) is the first song's here and each song's own under ``sequence``."""
    songs = seq.report["songs"]
    plans = [s["plan"] for s in songs]
    out = dict(plans[0]) if plans else {}

    def averaged(key):
        """Per video, over the songs it was cut into, weighted by its cuts in each."""
        seen: dict = {}
        for p in plans:
            for cid, v in p.get(key, {}).items():
                seen.setdefault(cid, []).append((v, p.get("uses", {}).get(cid, 1)))

        def mean(pairs):
            if isinstance(pairs[0][0], dict):
                names = {n for v, _ in pairs for n in v}
                return {n: mean([(v[n], w) for v, w in pairs if n in v]) for n in names}
            return round(sum(v * w for v, w in pairs) / sum(w for _, w in pairs), 3)

        return {cid: mean(pairs) for cid, pairs in sorted(seen.items())}

    def added(key):
        total: dict = {}
        for p in plans:
            for k, n in p.get(key, {}).items():
                total[k] = total.get(k, 0) + n
        return dict(sorted(total.items()))

    def shifted(key):
        return [
            {**row, "start": row["start"] + start, "end": row["end"] + start}
            for (start, _), p in zip(seq.spans, plans)
            for row in p.get(key, [])
        ]

    def notes(key):
        return "; ".join(dict.fromkeys(p[key] for p in plans if p.get(key)))

    fits = [
        (p["affect_fit"], s["shown"][1] - s["shown"][0])
        for p, s in zip(plans, songs)
        if p.get("affect_fit") is not None
    ]
    out.update(
        n_cuts=len(seq.entries),
        uncovered_s=round(sum(p.get("uncovered_s", 0.0) for p in plans), 2),
        held=max((p.get("held", 1) for p in plans), default=1),
        grid_note=notes("grid_note"),
        cap_note=notes("cap_note"),
        order_note=notes("order_note"),
        affect=any(p.get("affect") for p in plans),
        affect_fit=(
            sum(f * w for f, w in fits) / sum(w for _, w in fits) if fits else None
        ),
        affect_withheld=shifted("affect_withheld"),
        # a song's sections only where the picture shows it, so none overlaps the next's
        sections=[
            {
                **row,
                "start": start + max(row["start"], s["shown"][0] - start),
                "end": start + min(row["end"], s["shown"][1] - start),
            }
            for (start, _), p, s in zip(seq.spans, plans, songs)
            for row in p.get("sections", [])
            if row["end"] > s["shown"][0] - start
            and row["start"] < s["shown"][1] - start
        ],
        uses=added("uses"),
        shot_crossings=added("shot_crossings"),
        on_beat=averaged("on_beat"),
        on_beat_channels=averaged("on_beat_channels"),
        presence_channels=averaged("presence_channels"),
        faces_measured=sorted({c for p in plans for c in p.get("faces_measured", [])}),
        sequence_channels=averaged("sequence_channels"),
        variety_measured=sorted(
            {c for p in plans for c in p.get("variety_measured", [])}
        ),
        measured_pictures=sorted(
            {c for p in plans for c in p.get("measured_pictures", [])}
        ),
        shots_measured=sorted({c for p in plans for c in p.get("shots_measured", [])}),
        sequence={
            "crossfade_s": seq.report["crossfade_s"],
            "boundaries": seq.report["boundaries"],
            "songs": [
                {
                    "span": s["span"],
                    "clips": s["clips"],
                    "cuts": s["cuts"],
                    "tempo_bpm": s["plan"].get("tempo_bpm"),
                    "style": s["plan"].get("style"),
                }
                for s in songs
            ],
            **(
                {"share_note": seq.report["share_note"]}
                if seq.report.get("share_note")
                else {}
            ),
        },
    )
    return out


def _is_lead(entry: Any, boundaries: Sequence[dict]) -> bool:
    return any(abs(entry.song_start - b["at"]) < 1e-6 for b in boundaries)


def _gate(entries: Sequence, clips: dict, end: float, canvas: tuple[int, int]) -> str:
    """``"ok"``, or what :func:`~muvid.footage.edl.validate_edl` said about ``entries``
    laid over a joint timeline of ``end`` seconds."""
    places = [unplaced(c.clip_id, _seconds(c)) for c in clips.values()]
    try:
        validate_edl(list(entries), places, end, canvas=canvas)
    except ValueError as e:
        return str(e)
    return "ok"


def _join(
    per_song: Sequence[Sequence], xf: float, curve: str, clips: dict
) -> tuple[list, list[dict]]:
    """The songs' cuts (already on the joint timeline) as one edit: each boundary's cut
    meets its predecessor exactly, and blends in (:func:`_blend_in`)."""
    entries: list = list(per_song[0]) if per_song else []
    boundaries: list[dict] = []
    for i, mine in enumerate(per_song[1:], start=1):
        mine = list(mine)
        if not mine or not entries:
            entries.extend(mine)
            continue
        at = entries[-1].song_end
        mine[0] = replace(mine[0], song_start=at)  # the exact join, not float noise
        if xf > 0:
            lead = Transition(duration_s=xf, curve=curve)
            entries[-1], mine[0], note = _blend_in(
                entries[-1], mine[0], mine[1] if len(mine) > 1 else None, lead, clips
            )
            boundaries.append({"song": i, "at": at, **note})
        entries.extend(mine)
    return entries, boundaries


def _fit_in(
    entry: Any, clip: Optional[FreeSource], next_t: Optional[Transition]
) -> Any:
    """``entry`` with its ``source_in`` inside the gate's bounds for its clip (the cutter's
    choice kept when it is inside; moved, and no longer the cutter's, when it is not), or
    ``None`` when the clip cannot hold the cut and its blends. A cut with no
    in-point, has nothing to fit."""
    at = getattr(entry, "source_in", None)
    if at is None or clip is None:
        return entry
    # a still is the gate's clip of STILL_DURATION_S: it needs its blend room too
    room = in_point_bounds(
        entry, clip_duration_s=_seconds(clip), next_transition=next_t
    )
    if room is None:
        return None
    lo, hi = room
    if lo - 1e-9 <= at <= hi + 1e-9:
        return entry
    return replace(entry, source_in=min(max(at, lo), hi), source_in_by_cutter=False)


def _blend_in(
    prev: Any, cut: Any, after: Any, lead: Transition, clips: dict
) -> tuple[Any, Any, dict]:
    """``(prev, cut, note)`` with ``cut`` blending in with ``lead``: ``prev`` must hold
    :func:`~muvid.footage.edl.blend_trail` past its end and ``cut`` :func:`~muvid.footage.edl.blend_lead`
    before its start, in their clips; if either clip cannot, both stay as they were
    (a hard cut) and the note says why."""
    blended = replace(cut, transition=lead)
    new_cut = _fit_in(
        blended, clips.get(cut.clip_id), getattr(after, "transition", None)
    )
    new_prev = _fit_in(prev, clips.get(prev.clip_id), lead) if not prev.is_gap else prev
    if new_cut is None or new_prev is None:
        return prev, cut, {"transition": "none: no room before the cut in its clip"}
    return new_prev, new_cut, {"transition": lead.curve, "duration_s": lead.duration_s}
