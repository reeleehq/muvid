"""Song time and clip time as two types that cannot be mixed up (muvid#18 items 1 and 2).

A footage clip lives on two clocks. ``FootageAlignment.coverage`` is a stretch of SONG
time; the adjacent ``duration_s`` is the clip's own length in CLIP time; both are bare
floats, and so is every in-point. :class:`SongInterval` and :class:`ClipInterval` are the
same pair of numbers with a type, so a function that takes one will not silently accept
the other (they compare unequal, and neither unpacks to a tuple).

The map between them is the clip's placement: ``song = clip + offset_s`` for a clip
whose clock keeps the song's, ``song = offset_s + clip / rate`` for one whose clock
drifts (``FootageAlignment.rate``, stored by :mod:`muvid.footage.drift`); it is
:func:`muvid.footage.edl.song_to_clip`, the one map every cut is read through.
:func:`subsegment` applies it to a stretch of song time and refuses, naming both
intervals, a stretch the clip does not hold. It is pure (no I/O).
"""

from __future__ import annotations

from dataclasses import dataclass

from muvid.footage.edl import (
    COINCIDENT_S,
    FootageAlignment,
    song_to_clip,
    synced_length,
)


@dataclass(frozen=True, order=True)
class _Interval:
    start: float
    end: float

    def __post_init__(self) -> None:
        if self.end < self.start:
            raise ValueError(
                f"{type(self).__name__}: end {self.end} precedes start {self.start}"
            )

    @property
    def duration_s(self) -> float:
        return self.end - self.start

    def to_dict(self) -> dict:
        return {"start": self.start, "end": self.end}

    def __str__(self) -> str:
        return f"[{self.start:.3f}, {self.end:.3f}]"


@dataclass(frozen=True, order=True)
class SongInterval(_Interval):
    """A stretch of SONG time, in seconds from the song's start.

    >>> SongInterval(1.0, 3.5).duration_s
    2.5
    >>> SongInterval(0.0, 1.0) == ClipInterval(0.0, 1.0)
    False
    """


@dataclass(frozen=True, order=True)
class ClipInterval(_Interval):
    """A stretch of one clip's OWN time, in seconds from its first frame."""


def clip_extent(a: FootageAlignment) -> ClipInterval:
    """The part of clip ``a`` a synced cut may read: ``[0, synced_length(a)]``."""
    return ClipInterval(0.0, synced_length(a))


def song_extent(a: FootageAlignment) -> SongInterval:
    """Where on the song clip ``a`` plays: its :attr:`coverage`, as a type."""
    return SongInterval(*a.coverage)


def to_clip_time(a: FootageAlignment, song: SongInterval) -> ClipInterval:
    """``song`` seen from inside clip ``a`` (:func:`~muvid.footage.edl.song_to_clip`:
    ``clip = song - offset_s`` when its clock keeps the song's), unchecked.

    >>> from dataclasses import replace
    >>> a = FootageAlignment('c', 10.0, 0.9, 300.0, (10.0, 310.0))
    >>> to_clip_time(a, SongInterval(110.0, 210.0))
    ClipInterval(start=100.0, end=200.0)
    >>> to_clip_time(replace(a, rate=0.5), SongInterval(110.0, 210.0))
    ClipInterval(start=50.0, end=100.0)
    """
    return ClipInterval(song_to_clip(a, song.start), song_to_clip(a, song.end))


def subsegment(
    a: FootageAlignment, song_start: float, song_end: float
) -> tuple[SongInterval, ClipInterval]:
    """Which part of clip ``a`` plays under song time ``[song_start, song_end]``.

    Returns the interval asked about and the clip-time interval it maps to. Refuses a
    stretch outside what the clip covers, naming the requested and the valid interval
    (in both clocks).

    >>> from muvid.footage.edl import FootageAlignment as A
    >>> a = A('c', 2.0, 0.9, 10.0, (2.0, 12.0))
    >>> subsegment(a, 4.0, 6.0)
    (SongInterval(start=4.0, end=6.0), ClipInterval(start=2.0, end=4.0))
    >>> subsegment(a, 1.0, 6.0)
    Traceback (most recent call last):
    ValueError: song [1.000, 6.000] is outside what clip 'c' covers: song [2.000, 12.000] (its own time [0.000, 10.000])
    """
    if song_end <= song_start:
        raise ValueError(
            f"song interval [{song_start:.3f}, {song_end:.3f}] is empty: "
            "song_end must be greater than song_start"
        )
    asked = SongInterval(float(song_start), float(song_end))
    valid = song_extent(a)
    if (
        not a.overlaps
        or asked.start < valid.start - COINCIDENT_S
        or asked.end > valid.end + COINCIDENT_S
    ):
        where = (
            f"song {valid} (its own time {to_clip_time(a, valid)})"
            if a.overlaps
            else "no part of the song (it does not overlap it)"
        )
        raise ValueError(
            f"song {asked} is outside what clip {a.clip_id!r} covers: {where}"
        )
    return asked, to_clip_time(a, asked)
