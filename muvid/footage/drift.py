"""A video whose clock runs a little off the song's (muvid#18): measure it, and map around it.

``align`` places a video at ONE offset (``song = clip + offset_s``), which holds only when
the recorder's clock agrees with the song's. When it does not, the offset itself changes
with time, ``offset(clip_t) = offset_0 + k * clip_t``, and a cut late in a long take is
out of sync although its early cuts are right. The window-by-window spans (muvid#16)
cannot show this (a drifting take reads as one span at an average offset, or as none),
so :func:`measure_drift` listens to short windows spread over the video, each placed by
``mixing``'s own estimator, and :func:`fit_drift` draws the line through them.

Nothing here changes a placement or an edit: :class:`Drift` says where in the video a
song time really is (:meth:`Drift.clip_time`) and how fast to play it
(:attr:`Drift.rate`), which an edit's ``slip_s`` and ``rate`` already express.

>>> d = fit_drift([(5.0, 10.005), (65.0, 10.065), (125.0, 10.125)])
>>> round(d.k, 6), round(d.offset_s, 6), round(d.rate, 6)
(0.001, 10.0, 0.999001)
>>> round(d.clip_time(110.1), 6)
100.0
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from statistics import median
from typing import Callable, Optional, Sequence

__all__ = ["Drift", "fit_drift", "measure_drift"]

#: Length of each listening window, seconds: short enough that the drift inside it is
#: small, long enough to be placed on the song.
WINDOW_S = 10.0
#: How many windows are spread over the video.
N_WINDOWS = 8
#: The fewest windows, and the least clip time between the first and last, a line may be
#: drawn through: closer together, measurement noise reads as drift.
MIN_POINTS = 3
MIN_SPREAD_S = 30.0
#: The most the windows may scatter about the line (median, seconds): under half a frame.
MAX_RESIDUAL_S = 0.012
#: A window placed further than this from the video's offset landed somewhere else in the
#: song (a repeated chorus), and says nothing about the clock.
MAX_DEVIATION_S = 1.0
#: No single window may sit further than this from the line: a jump in the recording (a
#: dropout, a restart) bends a line through it while the median scatter stays small.
MAX_OUTLIER_S = 0.035


@dataclass(frozen=True)
class Drift:
    """``song - clip = offset_s + k * clip`` (``offset_s``: the offset at the video's
    first frame), from ``n`` windows scattering ``residual_s`` about that line."""

    k: float
    offset_s: float
    residual_s: float
    n: int

    @property
    def rate(self) -> float:
        """Seconds of video per second of song: what a cut plays at to stay in sync."""
        return 1.0 / (1.0 + self.k)

    def clip_time(self, song_t: float) -> float:
        """Where in the video the song time ``song_t`` really is."""
        return (song_t - self.offset_s) * self.rate

    def to_dict(self) -> dict:
        return {
            "k": self.k,
            "offset_s": self.offset_s,
            "rate": self.rate,
            "residual_s": self.residual_s,
            "windows": self.n,
        }


def fit_drift(
    points: Sequence[tuple[float, float]],
    *,
    min_points: int = MIN_POINTS,
    min_spread_s: float = MIN_SPREAD_S,
    max_residual_s: float = MAX_RESIDUAL_S,
    max_outlier_s: float = MAX_OUTLIER_S,
) -> Optional[Drift]:
    """The line through ``(clip_time, offset)`` points, robust to a few wrong ones
    (Theil-Sen: the median of the pairwise slopes), or ``None`` when they do not make
    one: too few, too close together, scattered more than ``max_residual_s``, or with
    any point further than ``max_outlier_s`` off (a jump, not a clock).

    >>> fit_drift([(0.0, 1.0), (10.0, 1.0)]) is None  # too few, too close
    True
    """
    if len(points) < min_points:
        return None
    ts = [t for t, _ in points]
    if max(ts) - min(ts) < min_spread_s:
        return None
    k = median(
        (o2 - o1) / (t2 - t1)
        for (t1, o1), (t2, o2) in combinations(points, 2)
        if t2 != t1
    )
    offset = median(o - k * t for t, o in points)
    errors = [abs(o - offset - k * t) for t, o in points]
    residual = median(errors)
    if residual > max_residual_s or max(errors) > max_outlier_s:
        return None
    return Drift(k=k, offset_s=offset, residual_s=residual, n=len(points))


def _window_offsets(
    song_path: str, clip_path: str, starts: Sequence[float], window_s: float
) -> list[Optional[float]]:
    """Where ``mixing`` puts each window of the video's sound on the song (``None``: not
    on it). One offset per start, in order."""
    from mixing.audio import align_clips_to_reference  # lazy: heavy

    from muvid.footage.align import ALIGN_SAMPLE_RATE
    from muvid.visualize.ffmpeg import run_ffmpeg

    with tempfile.TemporaryDirectory(prefix="muvid-drift-") as tmp:
        windows = []
        for i, start in enumerate(starts):
            out = Path(tmp) / f"{i}.wav"
            run_ffmpeg(
                ["-ss", f"{start:.6f}", "-t", f"{window_s:.6f}", "-i", str(clip_path)]
                + ["-vn", "-ac", "1", "-ar", str(ALIGN_SAMPLE_RATE), str(out)]
            )
            windows.append(str(out))
        placed = align_clips_to_reference(
            str(song_path), windows, sample_rate=ALIGN_SAMPLE_RATE
        )
    by_index = {a.index: a for a in placed}
    return [
        # a silent window is "placed" somewhere with no confidence at all
        float(a.offset_s) if a.overlaps and a.confidence > 0 else None
        for a in (by_index[i] for i in range(len(starts)))
    ]


def measure_drift(
    song_path: str,
    clip_path: str,
    *,
    clip_duration_s: float,
    offset_s: float,
    song_duration_s: Optional[float] = None,
    window_s: float = WINDOW_S,
    n_windows: int = N_WINDOWS,
    max_deviation_s: float = MAX_DEVIATION_S,
    place: Callable[..., "list[Optional[float]]"] = _window_offsets,
) -> Optional[Drift]:
    """The drift of a video placed at ``offset_s``, or ``None`` when it cannot be told:
    too short for ``MIN_SPREAD_S``, or the windows that land near the offset do not make
    a line. Only the part of the video that lies on the song (``song_duration_s``, when
    given) is listened to. ``place``
    (``(song, clip, starts, window_s) -> offsets``) is the estimator seam.
    """
    lo = max(0.0, -offset_s)
    end = clip_duration_s
    if song_duration_s is not None:
        end = min(end, song_duration_s - offset_s)
    hi = end - window_s
    if hi - lo < MIN_SPREAD_S:
        return None
    n = max(MIN_POINTS, int(n_windows))
    starts = [lo + (hi - lo) * i / (n - 1) for i in range(n)]
    offsets = place(song_path, clip_path, starts, window_s)
    # a window's offset is where ITS first sample falls: minus its start, the video's
    points = [
        (start + window_s / 2.0, at - start)
        for start, at in zip(starts, offsets)
        if at is not None and abs(at - start - offset_s) <= max_deviation_s
    ]
    return fit_drift(points)
