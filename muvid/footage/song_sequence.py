"""Several songs, one after another: the plan for a footage edit cut to a playlist (muvid#136).

Today a footage project has exactly one song. A longer piece (a playlist, one song per
part of a day) is the same edit over the songs laid end to end, each blending into the
next. This module is the pure half of that, with nothing rendered and no file written:

* :func:`song_spans`: where each song sits on the joint timeline. Song ``n + 1`` starts
  ``crossfade_s`` before song ``n`` ends (the two overlap while the audio crossfades).
* :func:`plan_sequence`: the planner run ONCE PER SONG SPAN (:func:`muvid.footage.music_cut.fill_spans`
  over that song's own beat grid), on a share of the footage that no other song uses (the
  shared no-reuse rule), the entries shifted onto the joint timeline, and a picture
  transition (:class:`muvid.footage.edl.Transition`) on the first cut of every song after
  the first.
* :func:`audio_filtergraph`: the ffmpeg ``acrossfade`` chain that joins the songs, as a
  string (the render hands it to ffmpeg; nothing here runs it).

The footage is shared out in the order it is given (so a chronological order survives),
contiguous and in proportion to each song's length; with fewer clips than songs there is
nothing to share, every song gets them all, and the report says so.

>>> song_spans([10.0, 20.0], crossfade_s=2.0)
[(0.0, 10.0), (8.0, 28.0)]
>>> audio_filtergraph([10.0, 20.0], crossfade_s=2.0)
'[0:a][1:a]acrossfade=d=2.000000:c1=tri:c2=tri[aout]'
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Callable, Optional, Sequence

from muvid.footage.edl import Transition, blend_lead
from muvid.footage.music_cut import FreeSource, MusicCut, fill_spans

__all__ = [
    "DFLT_AUDIO_CURVE",
    "DFLT_CROSSFADE_S",
    "DFLT_TRANSITION_CURVE",
    "Song",
    "SongSequence",
    "audio_filtergraph",
    "plan_sequence",
    "share_footage",
    "song_spans",
]

#: How long one song blends into the next (seconds); never more than half the shorter song.
DFLT_CROSSFADE_S = 2.0
#: The picture transition on a song boundary (a :class:`~muvid.footage.edl.Transition` curve).
DFLT_TRANSITION_CURVE = "fade"
#: The ffmpeg ``acrossfade`` curve of both sides (``tri``: linear, constant amplitude).
DFLT_AUDIO_CURVE = "tri"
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
) -> str:
    """The ffmpeg ``-filter_complex`` that joins input ``0:a``, ``1:a``, ... with an
    ``acrossfade`` at each boundary, its result labelled ``[aout]``.

    >>> audio_filtergraph([30.0, 30.0, 30.0], crossfade_s=3.0).count("acrossfade")
    2
    >>> audio_filtergraph([30.0])
    '[0:a]anull[aout]'
    """
    if not durations:
        raise ValueError("no songs")
    xf = _crossfade(durations, crossfade_s)
    if len(durations) == 1 or xf <= 0:
        if len(durations) == 1:
            return f"[0:a]anull[{AUDIO_OUT}]"
        ins = "".join(f"[{i}:a]" for i in range(len(durations)))
        return f"{ins}concat=n={len(durations)}:v=0:a=1[{AUDIO_OUT}]"
    parts, left = [], "[0:a]"
    for i in range(1, len(durations)):
        out = f"[{AUDIO_OUT}]" if i == len(durations) - 1 else f"[a{i}]"
        parts.append(f"{left}[{i}:a]acrossfade=d={xf:.6f}:c1={curve}:c2={curve}{out}")
        left = out
    return ";".join(parts)


def share_footage(
    sources: Sequence[FreeSource], durations: Sequence[float]
) -> tuple[list[list[FreeSource]], str]:
    """``(chunks, note)``: ``sources`` cut, in the order given, into one contiguous chunk
    per song, in proportion to the songs' lengths, none shared. With fewer sources than
    songs every song gets them all, and ``note`` says so.

    >>> from muvid.footage.music_cut import FreeSource
    >>> s = [FreeSource(f"c{i}", f"/{i}.mp4", duration_s=5.0) for i in range(6)]
    >>> [[x.clip_id for x in c] for c in share_footage(s, [10.0, 20.0])[0]]
    [['c0', 'c1'], ['c2', 'c3', 'c4', 'c5']]
    """
    n, k = len(sources), len(durations)
    if n < k:
        return [list(sources) for _ in durations], (
            f"{n} clip(s) for {k} songs: no clip can be kept to one song, so every song "
            "may show them all"
        )
    total = float(sum(durations))
    cuts, cum = [0], 0.0
    for i, d in enumerate(durations[:-1]):
        cum += d
        at = int(n * cum / total + 0.5)  # half up, never banker's
        # each song keeps at least one clip, and leaves one for each song after it
        cuts.append(min(max(at, cuts[-1] + 1), n - (k - 1 - i)))
    cuts.append(n)
    return [list(sources[a:b]) for a, b in zip(cuts, cuts[1:])], ""


def plan_sequence(
    songs: Sequence[Song],
    sources: Sequence[FreeSource],
    *,
    crossfade_s: float = DFLT_CROSSFADE_S,
    transition_curve: str = DFLT_TRANSITION_CURVE,
    plan: Callable[..., MusicCut] = fill_spans,
    **plan_kw: Any,
) -> SongSequence:
    """Free cuts of ``sources`` over ``songs`` played one after another.

    Each song is planned by ``plan`` (default :func:`~muvid.footage.music_cut.fill_spans`,
    the seam a test or another planner replaces; ``plan_kw`` go to it) over its own span
    on its share of the footage (:func:`share_footage`). The cuts are shifted onto the
    joint timeline (:func:`song_spans`), the last cut of a song stops where the next
    song's first begins, and that first cut blends in with a
    :class:`~muvid.footage.edl.Transition` of the crossfade's length, unless its clip has
    no room before the cut for the blend (it hard-cuts; the report says which).
    """
    if not songs:
        raise ValueError("no songs")
    durations = [float(s.duration_s) for s in songs]
    xf = _crossfade(durations, crossfade_s)
    spans = song_spans(durations, crossfade_s=crossfade_s)
    chunks, share_note = share_footage(sources, durations)
    entries: list = []
    per_song: list[dict] = []
    boundaries: list[dict] = []
    for i, (song, (start, end), chunk) in enumerate(zip(songs, spans, chunks)):
        cut = plan(
            song.path,
            chunk,
            analysis=song.analysis,
            song_duration=song.duration_s,
            **plan_kw,
        )
        mine = [
            replace(e, song_start=e.song_start + start, song_end=e.song_end + start)
            for e in cut.entries
        ]
        if i > 0:
            # The previous song's cuts stop where this song's begin.
            entries[:] = _cut_at(entries, start)
            if mine and xf > 0:
                mine[0], note = _blend_in(
                    mine[0], Transition(duration_s=xf, curve=transition_curve), chunk
                )
                boundaries.append({"song": i, "at": start, **note})
        entries.extend(mine)
        per_song.append(
            {
                "path": song.path,
                "span": [start, end],
                "clips": sorted({e.clip_id for e in cut.entries if e.clip_id}),
                "cuts": len(cut.entries),
                "plan": cut.report,
            }
        )
    return SongSequence(
        entries=entries,
        spans=spans,
        report={
            "crossfade_s": xf,
            "songs": per_song,
            "boundaries": boundaries,
            "audio_filtergraph": audio_filtergraph(durations, crossfade_s=crossfade_s),
            **({"share_note": share_note} if share_note else {}),
        },
    )


def _blend_in(
    entry: Any, lead: Transition, chunk: Sequence[FreeSource]
) -> tuple[Any, dict]:
    """``entry`` blending in with ``lead``: a video cut needs :func:`~muvid.footage.edl.blend_lead`
    seconds of its clip before its in-point (moved there when the clip has the room, else
    the cut stays hard and the note says why); a still needs nothing."""
    need = blend_lead(lead)
    at = getattr(entry, "source_in", None)
    ok = {"transition": lead.curve, "duration_s": lead.duration_s}
    if at is None or at >= need:
        return replace(entry, transition=lead), ok
    clip = next((s for s in chunk if s.clip_id == entry.clip_id), None)
    length = entry.song_end - entry.song_start
    if (
        clip is not None
        and clip.duration_s is not None
        and need + length <= clip.duration_s
    ):
        return replace(entry, transition=lead, source_in=need), ok
    return entry, {"transition": "none: no room before the cut in its clip"}


def _cut_at(entries: list, t: float) -> list:
    """``entries`` with everything from ``t`` on removed and the cut crossing ``t`` ended there."""
    out = []
    for e in entries:
        if e.song_start >= t:
            break
        out.append(replace(e, song_end=t) if e.song_end > t else e)
    return out
