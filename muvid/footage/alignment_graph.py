"""The alignments of a project as one queryable thing (muvid#17 item 2).

``load_alignments()`` returns a list, and every consumer used to build its own
``{clip_id: alignment}`` index from it and loop over it to ask "who covers song time t?".
:class:`AlignmentGraph` is that index, once: a read-only ``Mapping`` of ``clip_id`` to
:class:`~muvid.footage.edl.FootageAlignment`, plus the three questions asked of it
(``covering``, ``coverage``, spans).

A *span* is a stretch of one clip measured at its own offset
(:class:`~muvid.footage.edl.MeasuredSpan`, muvid#16). A span has no id of its own in the
stored record, so it is addressed by ``(clip_id, index)``: its position in the clip's
``spans`` tuple, which ``measure_spans`` writes in clip-time order and replaces wholesale.
That key is valid for as long as the alignment it was read from; it is not a durable id.

Pure: no I/O, so it needs neither the workspace nor numpy.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from types import MappingProxyType
from typing import NamedTuple

from muvid.footage.edl import FootageAlignment, MeasuredSpan

#: Interval ends this close count as touching (the tolerance ``timeline`` already uses).
_EPS = 1e-6

SpanKey = tuple[str, int]


class Interval(NamedTuple):
    """A stretch of SONG time, ``start`` to ``end`` seconds."""

    start: float
    end: float

    @property
    def duration_s(self) -> float:
        return self.end - self.start

    def to_dict(self) -> dict:
        return {"start": self.start, "end": self.end}


class AlignmentGraph(Mapping):
    """``{clip_id: FootageAlignment}`` with the coverage questions asked of it.

    >>> from muvid.footage.edl import FootageAlignment as A
    >>> g = AlignmentGraph([A('a', 0.0, 0.9, 6.0, (0.0, 6.0)),
    ...                     A('b', 4.0, 0.9, 6.0, (4.0, 10.0))], song_duration=12.0)
    >>> sorted(g), g['a'].offset_s
    (['a', 'b'], 0.0)
    >>> [a.clip_id for a in g.covering(5.0)], g.covering(11.0)
    (['a', 'b'], [])
    >>> g.coverage()['gaps']
    [Interval(start=10.0, end=12.0)]
    """

    def __init__(
        self,
        alignments: Iterable[FootageAlignment],
        *,
        song_duration: "float | None" = None,
    ) -> None:
        self._by_clip = {a.clip_id: a for a in alignments}
        #: needed by :meth:`coverage` only; a graph read as an index needs no song
        self.song_duration = None if song_duration is None else float(song_duration)

    # -- Mapping ----------------------------------------------------------------------
    def __getitem__(self, clip_id: str) -> FootageAlignment:
        return self._by_clip[clip_id]

    def __iter__(self) -> Iterator[str]:
        return iter(self._by_clip)

    def __len__(self) -> int:
        return len(self._by_clip)

    @property
    def by_clip(self) -> Mapping[str, FootageAlignment]:
        """The index itself, read-only (the dict consumers used to build by hand)."""
        return MappingProxyType(self._by_clip)

    # -- coverage ---------------------------------------------------------------------
    def covering(self, song_t: float) -> list[FootageAlignment]:
        """The alignments whose coverage holds song time ``song_t`` (overlaps shown)."""
        return [
            a
            for a in self._by_clip.values()
            if a.overlaps and a.coverage[0] - _EPS <= song_t < a.coverage[1] + _EPS
        ]

    def coverage(self) -> dict:
        """The song's covered intervals and the gaps between them, both in song time.

        ``covered`` is the union of every overlapping clip's coverage, ``gaps`` what
        remains of ``[0, song_duration]``, and together they tile it exactly:
        ``sum(durations of both) == song_duration``.
        """
        if self.song_duration is None:
            raise ValueError("coverage() needs the graph built with song_duration=")
        covered: list[Interval] = []
        for lo, hi in sorted(
            (max(0.0, a.coverage[0]), min(self.song_duration, a.coverage[1]))
            for a in self._by_clip.values()
            if a.overlaps
        ):
            if hi - lo <= _EPS:
                continue
            if covered and lo <= covered[-1].end + _EPS:
                covered[-1] = Interval(covered[-1].start, max(covered[-1].end, hi))
            else:
                covered.append(Interval(lo, hi))
        gaps, cursor = [], 0.0
        for iv in covered:
            if iv.start - cursor > _EPS:
                gaps.append(Interval(cursor, iv.start))
            cursor = iv.end
        if self.song_duration - cursor > _EPS:
            gaps.append(Interval(cursor, self.song_duration))
        return {
            "song_duration": self.song_duration,
            "covered": covered,
            "gaps": gaps,
            "covered_s": sum(i.duration_s for i in covered),
            "gap_s": sum(i.duration_s for i in gaps),
        }

    # -- spans ------------------------------------------------------------------------
    def spans(self) -> Iterator[tuple[SpanKey, MeasuredSpan]]:
        """Every measured span, keyed ``(clip_id, index)`` (see the module docstring)."""
        for cid, a in self._by_clip.items():
            for i, s in enumerate(a.spans or ()):
                yield (cid, i), s

    def span(self, key: SpanKey) -> MeasuredSpan:
        """The span at ``key``; ``KeyError`` when there is none."""
        cid, i = key
        try:
            return (self._by_clip[cid].spans or ())[i]
        except (KeyError, IndexError):
            raise KeyError(key) from None

    def __repr__(self) -> str:
        return f"AlignmentGraph({sorted(self._by_clip)}, song_duration={self.song_duration})"
