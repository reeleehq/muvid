"""Cut footage to the music — the montage half of a music video.

A music video in muvid has always assumed its footage is a RECORDING OF THE SONG — a
concert, a dance, a lip-sync — so every clip is *synced*: placed on the song by
listening to its own soundtrack (:mod:`muvid.footage.align`) and shown at exactly the
moment it was filmed. That is the right answer for that footage and the wrong one for
the other common case, which is the one phone galleries sell as "memories": a day out
filmed in short clips and photos, plus a song that was never playing. There is nothing
to sync to, so the aligner rightly cannot place those clips, and an edit built only from
synced clips is mostly black.

This module is the other answer. Footage that does not contain the song is cut TO the
music instead of synced WITH it:

* **where the cuts fall** is the montage planner's decision
  (:func:`muvid.montage.plan.plan_montage`): every cut on a beat, bar or section
  boundary, denser in loud sections, with the reuse policy that lets a few clips carry a
  whole song and keeps a revisited clip from showing the same stretch twice;
* **which stretch of a video each cut shows** is decided here, by the picture: the
  stretch whose visual hits (:func:`muvid.footage.beats.activity_signal` — the onsets of
  picture change, camera moves included) land on the beats inside the cut, and whose
  liveliness suits the section's loudness. That is the alignment phone "memories" do
  not do;
* **how a still moves** is a named camera look (push, pull, pan) toward the photo's
  salient region (``burns.salient_box`` when ``burns`` is installed).

The output is ordinary :class:`~muvid.footage.edl.EdlEntry` cuts with
:attr:`~muvid.footage.edl.EdlEntry.source_in` set — *free* cuts — so a montage is an
edit like any other: saved, changed cut by cut, rendered by the same assembler over the
clean song. Synced and free cuts mix in one edit: :func:`fill_spans` fills only the
spans it is given, which the service uses to put free cuts in the gaps a synced edit
leaves.

Pure planning: no file is written; the measurements (song analysis, picture-change
envelopes, salient boxes) come in through keyword seams with working defaults.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Sequence

import numpy as np

from muvid.footage.edl import EDGE_S

__all__ = [
    "ARCHETYPE_AUTO",
    "Envelope",
    "FreeSource",
    "MusicCut",
    "ALL_CHANNELS",
    "CHANNELS",
    "PRESENCE_CHANNELS",
    "SEQUENCE_CHANNELS",
    "channel_fits",
    "choose_source_in",
    "fill_spans",
    "pick_archetype",
]

#: Pick the cutting style from the song (see :func:`pick_archetype`).
ARCHETYPE_AUTO = "auto"
#: Below this tempo the auto choice is the slow dissolve, at or above it hard cuts.
SLOW_TEMPO_BPM = 92.0
#: The montage archetypes a free cut can express: one picture per slot. ``grid`` tiles
#: several pictures in one frame, which an edit (one clip per span) cannot hold.
SINGLE_PICTURE_ARCHETYPES = ("beat_cut", "ballad_dissolve", "stop_motion")
#: A piece of a cut shorter than this (seconds) is folded into its neighbour.
MIN_PIECE_S = 0.4
#: The tolerance for comparing two times this module COPIED from one another (a piece's
#: end and the next one's start, a beat and a bound read off it): float noise only, so
#: finer than the gate's ``edl.COINCIDENT_S``, which is what a cut's own length is
#: judged by (muvid#210).
_SAME_FLOAT = 1e-6
#: Weights of the source-in score: beats hit, liveliness matched to loudness, reuse,
#: and focus (log of the stretch's sharpness over the video's own, so a whip-pan blur —
#: which changes a lot and shows nothing — loses to a lively stretch in focus).
W_HITS, W_ENERGY, W_REUSE, W_SHARP = 1.0, 0.35, 2.0, 0.6
#: A shot boundary this close to a cut's own start or end is not "inside" it (seconds):
#: a cut that begins or ends on the boundary is the point of the rule, not a breach.
SHOT_MARGIN_S = 0.15
#: The extra picture channels a cut's in-point may be scored on, besides the hits on the beat
#: of the whole picture: ``subject`` (the part of the change the camera's move does not
#: explain: a person moving) and ``camera`` (a pan or a whip arriving). A channel is on
#: when ``channels`` gives it a weight; none is on by default.
CHANNELS = ("subject", "camera")
#: Channels that are about what is IN the picture, not when it changes: the share of a
#: stretch that shows it. ``faces``: a face is on screen.
PRESENCE_CHANNELS = ("faces",)
#: Channels about how a cut's picture differs from the cut before it: ``variety``, how
#: little the stretch shows what the previous cut showed (1 - the cosine of their image
#: embeddings), so near-identical shots are not cut next to each other.
SEQUENCE_CHANNELS = ("variety",)
#: Every channel a caller may weigh.
ALL_CHANNELS = CHANNELS + PRESENCE_CHANNELS + SEQUENCE_CHANNELS
#: How far a still's camera move goes (zoom factor; the named looks cap it at 1.15).
STILL_ZOOM = 1.12
#: The camera moves a still cycles through, by how often the still has been used, when
#: the planner left it unmoved — so a returning photo moves differently.
STILL_MOVES = ("slow_push", "pan_right", "slow_pull", "pan_left")
#: The montage planner's motion vocabulary, as muvid's named looks.
MOTION_TO_LOOK = {
    "zoom_in": "slow_push",
    "zoom_out": "slow_pull",
    "pan_left": "pan_left",
    "pan_right": "pan_right",
    "punch": "punch_in",
}
#: Looks that take an anchor (where to zoom toward).
_ANCHORED_LOOKS = ("slow_push", "slow_pull", "punch_in")
#: How a picture meets a canvas of another shape: ``cover`` fills the frame (cropping
#: the overflow, around the photo's focal point — what phone "memories" do), ``contain``
#: shows all of it with bars (what a synced recording of the song gets).
FITS = ("cover", "contain")
#: Aspect ratios closer than this are treated as equal (no crop for 2 %).
_ASPECT_TOLERANCE = 0.02
STILL = "still"
VIDEO = "video"
#: How the pictures are ordered across the song. ``taken``: by capture time, so a day
#: reads as it happened (muvid#137) — upload order where a file has no capture time;
#: ``planner``: the montage planner's own reuse policy (least used first, a golden-ratio
#: stride, the strongest held for the finale), which ignores chronology.
ORDERS = ("taken", "planner")
DEFAULT_ORDER = "taken"


@dataclass(frozen=True)
class FreeSource:
    """One picture source a montage may cut to: a video (``duration_s`` its length) or a
    still (``kind="still"``, ``duration_s=None`` — it can be held for any span)."""

    clip_id: str
    path: str
    kind: str = VIDEO
    duration_s: Optional[float] = None
    #: When it was captured (wall-clock seconds, :mod:`muvid.footage.capture_time`);
    #: ``None`` when the file does not say.
    taken_at: Optional[float] = None
    #: The tag ``taken_at`` came from (:mod:`muvid.footage.capture_time`), for the report.
    taken_source: str = ""

    @property
    def is_still(self) -> bool:
        return self.kind == STILL


@dataclass(frozen=True)
class Envelope:
    """A video's picture-change signal on a regular grid of its own time.

    Besides the whole picture's change (``activity``, ``hits``, ``sharpness``), two more
    channels, each present only when it was measured: ``cuts``, the SHOT BOUNDARIES in
    source seconds (a cut must not cross one), and ``subject``, the motion the camera's
    own move does not explain (:data:`muvid.footage.beats.MOTION`, resampled onto this
    grid), from which :meth:`channel_hits` separates a camera move from a subject's."""

    hop_s: float
    activity: np.ndarray
    hits: np.ndarray
    sharpness: Optional[np.ndarray] = None
    cuts: tuple = ()
    subject: Optional[np.ndarray] = None
    faces: Optional[np.ndarray] = None
    #: What the picture shows: unit embedding rows on their own grid of
    #: ``content_hop_s`` seconds (:data:`muvid.footage.beats.PICTURE_CONTENT`).
    content: Optional[np.ndarray] = None
    content_hop_s: float = 0.0

    @classmethod
    def from_signals(cls, record: Mapping) -> "Optional[Envelope]":
        """From :func:`muvid.footage.beats.activity_signal`'s ``signals`` mapping, plus,
        when it holds them, ``shot_cuts``, ``motion`` (the visual pass),
        ``face_presence`` and ``picture_content``."""
        from muvid.footage.beats import (
            ACTIVITY,
            ACTIVITY_HITS,
            FACE_PRESENCE,
            MOTION,
            PICTURE_CONTENT,
            SHARPNESS,
            SHOT_CUTS,
            unit_rows,
        )

        a, h, f = record.get(ACTIVITY), record.get(ACTIVITY_HITS), record.get(SHARPNESS)
        if not a or not h or not a.get("n"):
            return None

        def arr(sig):
            return np.array(
                [np.nan if v is None else v for v in sig["values"]], dtype=float
            )

        hop = float(a["hop_s"])
        shots = record.get(SHOT_CUTS)
        cuts = ()
        if shots and shots.get("n"):
            step, t0 = float(shots["hop_s"]), float(shots.get("t0", 0.0))
            cuts = tuple(
                round(t0 + i * step, 4)
                for i, v in enumerate(arr(shots))
                if v and v > 0.5
            )
        subject = None
        motion = record.get(MOTION)
        if motion and motion.get("n"):
            m = np.nan_to_num(arr(motion), nan=0.0)
            at = float(motion.get("t0", 0.0)) + np.arange(m.size) * float(
                motion["hop_s"]
            )
            subject = np.interp(
                np.arange(int(a["n"])) * hop, at, m, left=np.nan, right=np.nan
            )  # NaN where the visual pass did not look: no channel claim there
        faces = None
        seen = record.get(FACE_PRESENCE)
        if seen and seen.get("n"):
            at = float(seen.get("t0", 0.0)) + np.arange(int(seen["n"])) * float(
                seen["hop_s"]
            )
            faces = np.interp(
                np.arange(int(a["n"])) * hop, at, np.nan_to_num(arr(seen), nan=0.0)
            )
        content, content_hop = None, 0.0
        shown = record.get(PICTURE_CONTENT)
        if shown and shown.get("n") and shown.get("values"):
            content = unit_rows(shown["values"])
            content_hop = float(shown["hop_s"])
        return cls(
            content=content,
            content_hop_s=content_hop,
            faces=faces,
            hop_s=hop,
            activity=arr(a),
            hits=arr(h),
            sharpness=arr(f) if f and f.get("n") else None,
            cuts=cuts,
            subject=subject,
        )

    def channel_hits(self, name: str) -> "Optional[np.ndarray]":
        """The onsets (positive change) of a channel on this grid, or ``None`` when it was
        not measured: ``subject`` is the motion the camera's move does not explain;
        ``camera`` is an ESTIMATE of the change the whole picture shows and the subject's
        motion does not (each scaled by its own 95th percentile, the difference kept
        where positive), so a pan arriving and a person moving are separate events."""
        if name not in CHANNELS:
            raise ValueError(f"channel must be one of {list(CHANNELS)}, got {name!r}")
        if self.subject is None or np.isnan(self.subject).all():
            return None
        n = min(self.subject.size, self.activity.size)
        valid = ~np.isnan(self.subject[:n])  # where the visual pass looked
        subj = np.nan_to_num(self.subject[:n], nan=0.0)
        whole = np.nan_to_num(self.activity[:n], nan=0.0)
        if name == "subject":
            level = subj
        else:
            scale = lambda x: x / (np.percentile(x[valid], 95) + 1e-9)  # noqa: E731
            level = np.maximum(0.0, scale(whole) - scale(subj))
        hits = np.maximum(0.0, np.diff(level, prepend=level[0]))
        return np.where(valid, hits, 0.0)

    def presence(self, name: str, starts, length: float) -> "Optional[np.ndarray]":
        """For each in-point (grid step in ``starts``), the share of the next ``length``
        seconds that shows what presence channel ``name`` looks for; ``None`` when it
        was not measured.

        >>> env = Envelope(hop_s=1.0, activity=np.zeros(4), hits=np.zeros(4),
        ...                faces=np.array([0.0, 0.0, 1.0, 1.0]))
        >>> env.presence("faces", np.array([0, 1, 2]), 2.0).tolist()
        [0.0, 0.5, 1.0]
        """
        if name not in PRESENCE_CHANNELS:
            raise ValueError(
                f"channel must be one of {list(PRESENCE_CHANNELS)}, got {name!r}"
            )
        series = self.faces
        if series is None or not series.size:
            return None
        n, w = series.size, max(1, int(round(length / self.hop_s)))
        csum = np.concatenate([[0.0], np.cumsum(series)])
        starts = np.asarray(starts)
        return (csum[np.clip(starts + w, 0, n)] - csum[np.clip(starts, 0, n)]) / w

    def content_of(self, starts, length: float) -> "Optional[np.ndarray]":
        """For each in-point (grid step in ``starts``), what the next ``length`` seconds
        show: the mean of the content rows in that stretch (the nearest one when none
        falls in it), as a unit row; ``None`` when it was not measured.

        >>> env = Envelope(hop_s=1.0, activity=np.zeros(4), hits=np.zeros(4),
        ...                content=np.array([[1.0, 0.0], [1.0, 0.0], [0.0, 1.0]]),
        ...                content_hop_s=1.0)
        >>> env.content_of(np.array([0, 2]), 2.0).round(3).tolist()
        [[1.0, 0.0], [0.0, 1.0]]
        """
        from muvid.footage.beats import unit_rows

        rows = self.content
        if rows is None or not rows.size or self.content_hop_s <= 0:
            return None
        m, eh = rows.shape[0], self.content_hop_s
        t = np.asarray(starts, dtype=float) * self.hop_s
        lo = np.clip(np.ceil(t / eh - _SAME_FLOAT).astype(int), 0, m - 1)
        hi = np.clip(np.ceil((t + length) / eh - _SAME_FLOAT).astype(int), lo + 1, m)
        csum = np.concatenate([np.zeros((1, rows.shape[1])), np.cumsum(rows, axis=0)])
        return unit_rows((csum[hi] - csum[lo]) / (hi - lo)[:, None])

    def variety(self, starts, length: float, previous) -> "Optional[np.ndarray]":
        """For each in-point, how little the stretch shows what ``previous`` (the cut
        before's content row) showed: ``1 - cosine``, clipped to [0, 1] (0: the same
        picture, 1: nothing in common); ``None`` when either was not measured. Not
        rescaled: SigLIP's image cosines cluster in a narrow band, so this spreads less
        than a ``faces`` share and its weight may need to be higher to compete.

        >>> env = Envelope(hop_s=1.0, activity=np.zeros(2), hits=np.zeros(2),
        ...                content=np.array([[1.0, 0.0], [0.0, 1.0]]), content_hop_s=1.0)
        >>> env.variety(np.array([0, 1]), 1.0, np.array([1.0, 0.0])).tolist()
        [0.0, 1.0]
        """
        if previous is None:
            return None
        rows = self.content_of(starts, length)
        if rows is None:
            return None
        prev = np.asarray(previous, dtype=float)
        norm = float(np.linalg.norm(prev))
        if not norm or prev.size != rows.shape[1]:
            return None
        return np.clip(1.0 - rows @ (prev / norm), 0.0, 1.0)

    def shots_crossed(self, start, length: float):
        """How many shot boundaries fall inside ``[start, start + length]`` (past
        :data:`SHOT_MARGIN_S` from either end); ``start`` may be an array of starts."""
        if not self.cuts:
            return 0 if np.ndim(start) == 0 else np.zeros(np.shape(start), dtype=int)
        cuts = np.sort(np.asarray(self.cuts, dtype=float))
        a = np.asarray(start, dtype=float) + SHOT_MARGIN_S
        b = np.asarray(start, dtype=float) + length - SHOT_MARGIN_S
        out = np.searchsorted(cuts, b, side="left") - np.searchsorted(
            cuts, a, side="right"
        )
        out = np.maximum(out, 0)
        return int(out) if np.ndim(start) == 0 else out


@dataclass
class MusicCut:
    """The result: free cuts for the requested spans, and an account of how they were
    chosen (tempo, style, how well each video's picture landed on the beat)."""

    entries: list = field(default_factory=list)
    report: dict = field(default_factory=dict)


# -----------------------------------------------------------------------------
# choosing the stretch of a video: the visual alignment
# -----------------------------------------------------------------------------


def _room(cut, *, clip_duration: float, next_transition=None) -> tuple[float, float]:
    """The in-points a free ``cut`` may take in a clip of ``clip_duration`` seconds:
    :func:`muvid.footage.edl.in_point_bounds`, keeping :data:`EDGE_S` from each end
    where it fits (muvid#192).

    A clip too short for the span AND both blends still gets a room — the in-point
    that keeps the SPAN inside the clip (the gate's containment rule) — and
    :func:`_feasible_blends` then drops whichever blend no longer fits. The old rule
    returned the full lead here, which could run the span off the clip's end. That
    fallback ignores ``slip_s``, which the planner never sets.

    >>> from muvid.footage.edl import EdlEntry, Transition
    >>> fade = Transition(duration_s=1.0, curve="fade")
    >>> _room(EdlEntry(0.0, 2.0, "c", transition=fade), clip_duration=2.25)
    (0.25, 0.25)
    """
    from muvid.footage.edl import blend_lead, in_point_bounds

    room = in_point_bounds(
        cut,
        clip_duration_s=clip_duration,
        next_transition=next_transition,
        edge_s=EDGE_S,
    )
    if room is not None:
        return room
    lead = blend_lead(cut.transition) if cut.transition is not None else 0.0
    length = cut.song_end - cut.song_start
    at = min(lead, max(0.0, clip_duration - length))
    return at, at


def choose_source_in(
    env: "Optional[Envelope]",
    *,
    clip_duration: float,
    length: float,
    beat_offsets: Sequence[float] = (),
    used: Sequence[tuple[float, float]] = (),
    energy: float = 0.0,
    room: "Optional[tuple[float, float]]" = None,
    ordinal: int = 0,
    channels: "Optional[Mapping[str, float]]" = None,
    previous: "Optional[np.ndarray]" = None,
) -> tuple[float, float]:
    """Where in a video a cut of ``length`` seconds should start: ``(source_in, fit)``.

    Scores every in-point on the envelope's grid within ``room`` — the legal in-points,
    :func:`_room` (a blend-less cut's when omitted) — by three terms:

    * **hits on the beat** — the mean picture-change hit at each ``beat_offsets`` (beats
      inside the cut, in seconds from its start), relative to the video's own mean hit:
      above 1 means the picture changes ON the beat more than it does anywhere;
    * **liveliness matched to loudness** — ``energy`` in [-1, 1] (quiet to loud
      section) times how lively the stretch is relative to the whole video;
    * **reuse** — the fraction of the stretch already shown by another cut, penalised.

    Two more channels, each a seam that does nothing until it is measured or asked for:
    **shot boundaries** (``env.cuts``) are a HARD rule: a stretch that crosses one is out
    unless every stretch does, and then the one crossing fewest wins; **channels**
    (``{"subject": w, "camera": w}``, :data:`CHANNELS`) add the hits term of that channel
    (``env.channel_hits``) times its weight; a presence channel (``faces``) adds the
    share of the stretch that shows it (``env.presence``) times its weight; a sequence
    channel (``variety``) adds how little the stretch shows what the cut before showed
    (``env.variety`` against ``previous``, that cut's content row) times its weight.

    ``fit`` is the hits term at the chosen point (0 when there are no inner beats or no
    envelope). Without an envelope it falls back to a golden-ratio stride over the
    room, the montage planner's own blind rule, with reuse still avoided.

    >>> hits = np.zeros(100); hits[[20, 30]] = 1.0   # changes at 2.0 s and 3.0 s
    >>> env = Envelope(hop_s=0.1, activity=np.full(100, 0.1), hits=hits)
    >>> s, fit = choose_source_in(env, clip_duration=10.0, length=2.0, beat_offsets=[0.5, 1.5])
    >>> round(s, 2), fit > 1
    (1.5, True)
    """
    if room is None:
        from muvid.footage.edl import EdlEntry

        room = _room(EdlEntry(0.0, length, ""), clip_duration=clip_duration)
    room_lo, room_hi = room
    if env is None or env.hits.size < 2:
        span = max(0.0, room_hi - room_lo)
        candidates = np.linspace(room_lo, room_hi, max(2, int(span / 0.25) + 1))
        golden = room_lo + ((ordinal * 0.6180339887498949) % 1.0) * span
        overlap = np.array([_overlap(s, s + length, used) for s in candidates])
        best = candidates[np.argmin(overlap * 1e3 + np.abs(candidates - golden))]
        return math.floor(max(0.0, float(best)) * 1e4) / 1e4, 0.0

    hop = env.hop_s
    hits = np.nan_to_num(env.hits, nan=0.0)
    act = np.nan_to_num(env.activity, nan=0.0)
    mean_hit = float(np.mean(hits)) + 1e-9
    mean_act = float(np.mean(act)) + 1e-9
    i_lo = int(math.ceil(room_lo / hop))
    i_hi = int(math.floor(room_hi / hop))
    if i_hi < i_lo:
        i_hi = i_lo
    starts = np.arange(i_lo, i_hi + 1)
    n = hits.size
    offsets = [o for o in beat_offsets if 0.0 < o < length]

    def at(sig, idx):
        return sig[np.clip(idx, 0, n - 1)]

    if offsets:
        # a beat is "hit" by a change on its grid step, half-credited one step off
        acc = np.zeros(starts.size)
        for o in offsets:
            k = starts + int(round(o / hop))
            near = np.maximum(at(hits, k - 1), at(hits, k + 1))
            acc += np.maximum(at(hits, k), 0.5 * near)
        hit_term = acc / len(offsets) / mean_hit
    else:
        hit_term = np.zeros(starts.size)
    w = max(1, int(round(length / hop)))
    csum = np.concatenate([[0.0], np.cumsum(act)])
    lively = (csum[np.clip(starts + w, 0, n)] - csum[np.clip(starts, 0, n)]) / w
    lively_term = energy * (lively / mean_act - 1.0)
    reuse = np.array(
        [_overlap(s * hop, s * hop + length, used) / length for s in starts]
    )
    score = W_HITS * hit_term + W_ENERGY * lively_term - W_REUSE * reuse
    if env.sharpness is not None and env.sharpness.size:
        sharp = np.nan_to_num(env.sharpness, nan=0.0)
        ssum = np.concatenate([[0.0], np.cumsum(sharp)])
        m = sharp.size
        window = (ssum[np.clip(starts + w, 0, m)] - ssum[np.clip(starts, 0, m)]) / w
        mean_sharp = float(np.mean(sharp)) + 1e-9
        score = score + W_SHARP * np.clip(
            np.log((window + 1e-9) / mean_sharp), -2.0, 1.0
        )
    for name, weight in (channels or {}).items():
        if name in PRESENCE_CHANNELS:
            share = env.presence(name, starts, length)
            if share is not None and weight:
                score = score + float(weight) * share
            continue
        if name in SEQUENCE_CHANNELS:
            apart = env.variety(starts, length, previous)
            if apart is not None and weight:
                score = score + float(weight) * apart
            continue
        series = env.channel_hits(name)
        if series is None or not weight or not offsets:
            continue
        score = score + float(weight) * _beat_hits(series, starts, offsets, hop)
    if env.cuts:
        crossed = env.shots_crossed(starts * hop, length)
        # a stretch that crosses a boundary is out, unless every one does: then the
        # ones crossing fewest compete on everything else (reuse, hits, energy)
        score = np.where(crossed == crossed.min(), score, -np.inf)
    j = int(np.argmax(score))
    # never past the room (grid rounding), never negative, rounded DOWN for the wire
    s_in = max(0.0, min(float(starts[j] * hop), max(room_lo, room_hi)))
    return math.floor(s_in * 1e4) / 1e4, float(hit_term[j])


def _beat_hits(
    series: np.ndarray, starts: np.ndarray, offsets: Sequence[float], hop: float
) -> np.ndarray:
    """For each in-point (grid step in ``starts``), the mean over ``offsets`` (beats inside
    the cut, seconds from its start) of ``series`` at that beat's grid step, half-credited
    one step off, relative to the series' own mean: above 1, its onsets land on the beats
    more than they do anywhere in the video."""
    m = series.size
    mean = float(np.mean(series)) + 1e-9
    acc = np.zeros(np.shape(starts), dtype=float)
    for o in offsets:
        k = np.asarray(starts) + int(round(o / hop))
        near = np.maximum(
            series[np.clip(k - 1, 0, m - 1)], series[np.clip(k + 1, 0, m - 1)]
        )
        acc = acc + np.maximum(series[np.clip(k, 0, m - 1)], 0.5 * near)
    return acc / len(offsets) / mean


def channel_fits(
    env: "Optional[Envelope]",
    s_in: float,
    *,
    length: float,
    beat_offsets: Sequence[float],
    names: Sequence[str] = CHANNELS,
    previous: "Optional[np.ndarray]" = None,
) -> dict[str, float]:
    """The hits-on-the-beat term of each measured channel at ``s_in`` (what the report's
    ``on_beat_channels`` averages), scored as :func:`choose_source_in` scores it; for a
    presence channel, the share of the stretch that shows it; for a sequence channel,
    how far it is from ``previous`` (the cut before's content row)."""
    out: dict[str, float] = {}
    offsets = [o for o in beat_offsets if 0.0 < o < length]
    if env is None:
        return out
    start = np.array([int(round(s_in / env.hop_s))])
    for name in names:
        if name in PRESENCE_CHANNELS:
            share = env.presence(name, start, length)
            if share is not None:
                out[name] = float(share[0])
            continue
        if name in SEQUENCE_CHANNELS:
            apart = env.variety(start, length, previous)
            if apart is not None:
                out[name] = float(apart[0])
            continue
        if not offsets:
            continue
        series = env.channel_hits(name)
        if series is None or series.size < 2:
            continue
        out[name] = float(_beat_hits(series, start, offsets, env.hop_s)[0])
    return out


def _overlap(a: float, b: float, used: Sequence[tuple[float, float]]) -> float:
    return sum(max(0.0, min(b, u1) - max(a, u0)) for u0, u1 in used)


# -----------------------------------------------------------------------------
# the plan
# -----------------------------------------------------------------------------


def pick_archetype(analysis) -> str:
    """The cutting style for a song: a slow dissolve below :data:`SLOW_TEMPO_BPM`, hard
    cuts on the beat otherwise.

    >>> class A: tempo_bpm = 80.0
    >>> pick_archetype(A())
    'ballad_dissolve'
    """
    return "ballad_dissolve" if analysis.tempo_bpm < SLOW_TEMPO_BPM else "beat_cut"


#: Fill a hole in the beat grid longer than this many beats (a quiet passage the beat
#: tracker went silent on) — and run the grid on to the song's ends.
GRID_HOLE_BEATS = 1.6


def _grid_gaps(beats, dur: float):
    """``(period, head, filled, tail)`` — the beat the grid is carried at, the beats that
    would be added before the first and after the last, and the ``(a, b)`` holes between
    two measured beats wider than :data:`GRID_HOLE_BEATS` periods — or ``None`` when the
    grid is too thin to carry. The ONE reading of "where is this grid carried", shared by
    :func:`extend_grid` (which adds the beats) and :func:`carried_spans` (which reports
    where they would go)."""
    if len(beats) < 4:
        return None
    period = float(np.median(np.diff(beats)))
    if not period > 0:
        return None
    filled = [
        (a, b) for a, b in zip(beats, beats[1:]) if b - a > GRID_HOLE_BEATS * period
    ]
    head = []
    t = beats[0] - period
    while t >= 0.5 * period:  # no beat crammed against 0
        head.insert(0, t)
        t -= period
    tail = []
    t = beats[-1] + period
    while t < dur - 0.5 * period:
        tail.append(t)
        t += period
    return period, head, filled, tail


def carried_spans(beats, dur: float) -> list:
    """``[[start_s, end_s], ...]`` — where a measured beat grid has no beats and the
    planner carries it on at the song's own pace (:func:`extend_grid`): before the first
    beat, through each quiet hole, after the last. Empty for a grid that is not carried.

    >>> carried_spans([1.0, 1.5, 2.0, 2.5, 3.0], 4.6)
    [[0.0, 1.0], [3.0, 4.6]]
    >>> carried_spans([1.0, 1.5, 2.0, 2.5, 3.0], 3.1)
    [[0.0, 1.0]]
    """
    beats = list(beats)
    found = _grid_gaps(beats, float(dur))
    if found is None:
        return []
    _, head, filled, tail = found
    spans = []
    if head:
        spans.append([0.0, float(beats[0])])
    spans += [[float(a), float(b)] for a, b in filled]
    if tail:
        spans.append([float(beats[-1]), float(dur)])
    return spans


def analysis_carried_spans(analysis, dur: float) -> list:
    """:func:`carried_spans` of ``analysis``'s grid; for a joined song, each part's own
    (they were carried part by part, so the whole is not read as one grid).

    >>> from muvid.montage.analysis import Analysis, Part
    >>> a = Analysis(duration=4.6, tempo_bpm=120.0, beats=(1.0, 1.5, 2.0, 2.5, 3.0),
    ...              downbeats=(1.0,))
    >>> analysis_carried_spans(a, 4.6)
    [[0.0, 1.0], [3.0, 4.6]]
    >>> j = Analysis(duration=9.0, tempo_bpm=90.0, beats=(), downbeats=(),
    ...              parts=(Part(start=0.0, end=4.0, tempo_bpm=60.0, carried=((3.0, 4.0),)),))
    >>> analysis_carried_spans(j, 9.0)
    [[3.0, 4.0]]
    """
    parts = getattr(analysis, "parts", ())
    if parts:
        return [[float(a), float(b)] for p in parts for a, b in p.carried]
    return carried_spans(analysis.beats, dur)


def extend_grid(analysis, duration: Optional[float] = None, *, offset_s: float = 0.0):
    """``analysis`` with its beat grid carried through the quiet passages a beat
    tracker goes silent on, and on to both ends of the song, at its own pace.

    Without this, a song whose last 25 s are a quiet outro has no beats there: the
    planner cannot cut on them, and the last picture holds to the end (measured: a
    21 s hold on a 4:24 song whose beat was last found at 3:58). Returns
    ``(analysis, note)``; ``note`` is ``None`` when nothing was added. A joined song's
    analysis (``parts``, :func:`muvid.footage.song_sequence.sequence_analysis`) is
    returned as it is, with its parts' notes: each part was carried on its own.
    ``offset_s`` is where this song starts on the timeline the note's times are read on
    (a song of a sequence: its start in the joined song); the beats are not moved.

    >>> from muvid.montage.analysis import Analysis
    >>> a = Analysis(duration=4.6, tempo_bpm=120.0, beats=(1.0, 1.5, 2.0, 2.5, 3.0),
    ...              downbeats=(1.0, 3.0))
    >>> b, note = extend_grid(a)
    >>> b.beats[:3], b.beats[-2:], b.downbeats, note is not None
    ((0.5, 1.0, 1.5), (3.5, 4.0), (1.0, 3.0), True)
    """
    from dataclasses import replace

    parts = getattr(analysis, "parts", ())
    if parts:
        # a joined song: each part's grid was carried on its own (muvid#136); carrying
        # the whole again would add beats across a boundary no cut was placed on
        note = "; ".join(dict.fromkeys(p.grid_note for p in parts if p.grid_note))
        return analysis, note or None
    beats = list(analysis.beats)
    dur = float(duration if duration is not None else analysis.duration)
    found = _grid_gaps(beats, dur)
    if found is None:
        return analysis, None
    period, head, filled, tail = found
    wide = set(filled)
    out = []
    for a, b in zip(beats, beats[1:]):
        out.append(a)
        if (a, b) in wide:
            n = int(round((b - a) / period))
            step = (b - a) / n
            out += [a + k * step for k in range(1, n)]
    out.append(beats[-1])
    if not head and not tail and not filled:
        return analysis, None
    grid = tuple(round(x, 4) for x in head + out + tail)
    bpb = int(getattr(analysis, "beats_per_bar", 4) or 4)
    new_downs = _carried_downbeats(grid, analysis.downbeats, bpb)
    if tail:
        note = (
            f"the song's beat was last heard at {_clock(beats[-1] + offset_s)}; it was "
            "carried on, at the song's own pace, to the end"
        )
    elif filled:
        note = (
            "the song's beat was carried on through its quiet passages, at its own pace"
        )
    else:
        note = None  # only a lead-in before the first beat: nothing worth saying
    return (
        replace(
            analysis,
            beats=grid,
            downbeats=new_downs,
            cut_rank=_carried_rank(analysis, grid),
        ),
        note,
    )


def _carried_rank(analysis, grid) -> tuple:
    """``analysis.cut_rank`` re-indexed onto ``grid``: a measured beat keeps its rank, a
    carried-on one (a quiet passage, an end) ranks 0.0 — nothing was heard there. Empty
    when the analysis has no rank, so the planner's ``accents`` still falls back to the
    grid exactly as before; without this, ANY added beat broke the one-rank-per-beat
    invariant and ``accents`` fell back silently."""
    rank = tuple(getattr(analysis, "cut_rank", ()) or ())
    beats = tuple(analysis.beats)
    if not rank or len(rank) != len(beats):
        return ()
    by_time = {round(float(b), 4): r for b, r in zip(beats, rank)}
    return tuple(by_time.get(round(float(x), 4), 0.0) for x in grid)


def _carried_downbeats(grid, measured, bpb: int) -> tuple:
    """The measured downbeats, kept exactly, plus every ``bpb``-th grid beat before
    the first and after each measured one where the measurement leaves a gap of more
    than a bar and a half — so a filled hole or a carried-on ending gets bars without
    relabelling a single measured one."""
    g = list(grid)
    if not g:
        return tuple(measured)
    idx = sorted(
        {min(range(len(g)), key=lambda i: abs(g[i] - d)) for d in measured}
    ) or [0]
    out = set(idx)
    for a, b in zip(idx, idx[1:] + [len(g) + bpb]):
        k = a + bpb
        while k < len(g) and b - k > bpb // 2:
            out.add(k)
            k += bpb
    k = idx[0] - bpb
    while k >= 0:
        out.add(k)
        k -= bpb
    return tuple(g[i] for i in sorted(out))


def _clock(t: float) -> str:
    """``72.41`` -> ``"1:12.4"``."""
    m, sec = divmod(max(0.0, float(t)), 60.0)
    return f"{int(m)}:{sec:04.1f}"


def _default_analysis(song_path: str):
    from muvid.montage.analysis import analyze

    return analyze(song_path)


def _file_key(path: str) -> tuple:
    """``(path, mtime_ns, size)`` — what a per-file memo is keyed on, so a replaced file
    is measured again and an unchanged one never is."""
    import os

    try:
        st = os.stat(path)
    except OSError:
        return (str(path), None, None)
    return (str(path), st.st_mtime_ns, st.st_size)


def _memo(fn):
    """Memoise a per-file measurement for the life of the process (a server answers
    many "Cut it for me"s over the same files)."""
    from functools import lru_cache, wraps

    @lru_cache(maxsize=1024)
    def cached(key, *rest):
        return fn(key[0], *rest)

    @wraps(fn)
    def wrapper(path, *rest):
        return cached(_file_key(path), *rest)

    wrapper.cache_clear = cached.cache_clear
    return wrapper


@_memo
def _salient_centre(path: str) -> tuple[float, float]:
    from burns import salient_box

    x, y, w, h = salient_box(path)
    return float(x + w / 2.0), float(y + h / 2.0)


def _default_anchor(source: FreeSource) -> tuple[float, float]:
    """Where a still's camera move should go: the centre of ``burns.salient_box`` —
    the photo's busy, detailed region, away from sky and wall — or the frame's centre
    without ``burns``."""
    try:
        return _salient_centre(source.path)
    except Exception:  # no burns, or an unreadable image: the centre, never a failure
        return 0.5, 0.5


@_memo
def display_size(path: str) -> Optional[tuple[int, int]]:
    """A picture's size as SHOWN — a phone video stored 640x360 with a -90 rotation is
    360x640 on screen, and ffmpeg rotates before any filter, so a crop must be computed
    on this size, not the stored one. ``None`` when it cannot be read."""
    from muvid.visualize.ffmpeg import probe

    try:
        streams = probe(path)["streams"]
    except Exception:
        return None
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not video or not video.get("width"):
        return None
    w, h = int(video["width"]), int(video["height"])
    rotation = 0.0
    for side in video.get("side_data_list") or []:
        if "rotation" in side:
            rotation = float(side["rotation"])
    rotation = rotation or float((video.get("tags") or {}).get("rotate", 0) or 0)
    if int(round(abs(rotation))) % 180 == 90:
        w, h = h, w
    return w, h


def cover_crop(
    size: Optional[tuple[int, int]],
    canvas: tuple[int, int],
    *,
    anchor: tuple[float, float] = (0.5, 0.5),
):
    """The crop window that fills ``canvas`` from a picture of ``size``, centred as near
    ``anchor`` as the picture allows; ``None`` when the shapes already match.

    >>> c = cover_crop((1920, 1080), (1080, 1920))     # landscape onto portrait
    >>> round(c.w, 3), c.h, round(c.x, 3)
    (0.316, 1.0, 0.342)
    >>> cover_crop((1080, 1920), (1080, 1920)) is None
    True
    """
    from muvid.footage.edl import CropWindow

    if not size or not size[0] or not size[1]:
        return None
    a, target = size[0] / size[1], canvas[0] / canvas[1]
    if abs(a / target - 1.0) <= _ASPECT_TOLERANCE:
        return None
    if a > target:  # wider than the canvas: keep full height, take a column
        w = target / a
        x = min(max(anchor[0] - w / 2.0, 0.0), 1.0 - w)
        return CropWindow(x=round(x, 4), y=0.0, w=round(w, 4), h=1.0)
    h = a / target
    y = min(max(anchor[1] - h / 2.0, 0.0), 1.0 - h)
    return CropWindow(x=0.0, y=round(y, 4), w=1.0, h=round(h, 4))


@_memo
def _probe_one(path: str, kind: str):
    from muvid.montage.analysis import probe_media

    (m,) = list(probe_media([path], kind=kind, start_index=0))
    return m


def _media_for(sources: Sequence[FreeSource]):
    """The montage planner's pool, one :class:`~muvid.montage.analysis.Media` per source,
    ranked by the planner's own strength measure."""
    from dataclasses import replace

    from muvid.montage.analysis import Media

    media = []
    for i, s in enumerate(sources):
        kind = "photo" if s.is_still else "clip"
        try:
            m = replace(_probe_one(s.path, kind), index=i)
        except Exception:  # unmeasurable: plan with it anyway, weakest
            m = Media(index=i, path=s.path, kind=kind, width=1, height=1, strength=0.0)
        if not s.is_still and s.duration_s is not None:
            m = Media(
                index=i,
                path=m.path,
                kind=kind,
                width=m.width,
                height=m.height,
                duration=float(s.duration_s),
                strength=m.strength,
            )
        media.append(replace(m, taken_at=s.taken_at))
    return media


def _mixed_clock_note(sources: Sequence[FreeSource]) -> str:
    """A caution when the capture times are not on one clock: a video that only carries a
    UTC ``creation_time`` is compared as is, hours from photos beside it."""
    from muvid.footage.capture_time import CREATION_TIME

    kinds = {s.taken_source for s in sources if s.taken_at is not None}
    if CREATION_TIME in kinds and len(kinds) > 1:
        return (
            "some videos only carry a UTC capture time, so they may sit hours from the "
            "photos taken at the same moment"
        )
    return ""


def _treatment(archetype: str, cut_feel: str, cut_on: str = ""):
    from muvid.montage import spec as spec_mod
    from muvid.montage.pipeline import build_treatment

    treatment, _notes, _src = build_treatment({"archetype": archetype})
    if cut_on and cut_on != treatment.direction.cut_on:
        from dataclasses import replace

        if cut_on not in spec_mod.CUT_ONS:
            raise ValueError(
                f"unknown cut_on {cut_on!r}; one of {sorted(spec_mod.CUT_ONS)}"
            )
        treatment = replace(
            treatment, direction=replace(treatment.direction, cut_on=cut_on)
        )
    if cut_feel and cut_feel != treatment.direction.cut_feel:
        from dataclasses import replace

        if cut_feel not in spec_mod.CUT_FEELS:
            raise ValueError(
                f"unknown pace {cut_feel!r}; the paces are {sorted(spec_mod.CUT_FEELS)}"
            )
        treatment = replace(
            treatment, direction=replace(treatment.direction, cut_feel=cut_feel)
        )
    return treatment


def liveliness(src: FreeSource, env: "Optional[Envelope]") -> Optional[float]:
    """The default ``affect_of`` (muvid#134): how much a video's picture moves — the
    mean of its picture-change activity — or ``None`` (a still, or no envelope).
    Arousal only, of the whole clip (not per stretch: the in-point choice already
    matches a stretch's liveliness to its section), and raw — :func:`fill_spans`
    rescales it across the pool."""
    if env is None or env.activity.size == 0:
        return None
    return float(np.mean(np.nan_to_num(env.activity, nan=0.0)))


#: The length of one stretch of a clip's affect profile (muvid#262), seconds: long enough
#: that a stretch's mean is a feel and not a flicker, short enough that a calm minute and
#: a wild minute are different stretches.
PROFILE_STRETCH_S = float(os.environ.get("MUVID_AFFECT_STRETCH_S", "4.0"))


@dataclass(frozen=True)
class AffectProfile:
    """A video's affect per stretch of its OWN time (muvid#262): ``values[k]`` is the raw
    affect (same scale as :func:`liveliness`) over ``[k * stretch_s, (k + 1) * stretch_s)``.

    An ``affect_of`` may return one instead of a number: the planner then scores a slot by
    the clip's best-matching run of stretches rather than by the whole-clip mean, so a clip
    that is calm for a minute and wild for the next is eligible for both kinds of section.
    """

    values: tuple[float, ...]
    stretch_s: float

    @property
    def mean(self) -> float:
        return float(np.mean(self.values)) if self.values else float("nan")


def liveliness_profile(
    src: FreeSource,
    env: "Optional[Envelope]",
    *,
    stretch_s: float = PROFILE_STRETCH_S,
) -> "Optional[AffectProfile]":
    """:func:`liveliness` per stretch: an ``affect_of`` for ``fill_spans(affect_of=...)``
    that lets a mixed clip match both quiet and loud slots. ``None`` for a still or a clip
    with no envelope; a trailing stretch under half a stretch is folded into the last.

    >>> import numpy as np
    >>> env = Envelope(hop_s=1.0, activity=np.r_[np.zeros(4), np.ones(4)], hits=np.zeros(8))
    >>> liveliness_profile(None, env, stretch_s=4.0).values
    (0.0, 1.0)
    """
    if env is None or env.activity.size == 0:
        return None
    activity = np.nan_to_num(env.activity, nan=0.0)
    per = max(1, int(round(stretch_s / env.hop_s)))
    n = max(1, int(round(len(activity) / per)))  # a short tail joins the last stretch
    cuts = [k * per for k in range(n)] + [len(activity)]
    return AffectProfile(
        values=tuple(float(np.mean(activity[a:b])) for a, b in zip(cuts, cuts[1:])),
        stretch_s=float(stretch_s),
    )


def _best_stretch_mismatch(
    values, stretch_s: float, loud: float, length_s: float
) -> float:
    """``min`` over runs of stretches as long as the slot of ``|run mean - loud|``."""
    arr = np.asarray(values, dtype=float)
    run = int(min(len(arr), max(1, round(length_s / stretch_s))))
    sums = np.convolve(arr, np.ones(run), mode="valid") / run
    return float(np.min(np.abs(sums - loud)))


#: How far apart (relative to the larger) the pool's affects must be to tell pictures
#: apart (muvid#134): below it, two clips differ by noise — compression, low light —
#: and splitting the pool on that would only add repeats.
AFFECT_MIN_SPREAD = 0.25


def _affect_mismatch(sources, analysis, energy_at, *, affect_of, envelope):
    """``mismatch(start, end, source_index)`` — ``|arousal - loudness|`` in [0, 1] for a
    picture shown over ``[start, end)`` (muvid#134), arousal being the picture's
    ``affect_of`` value scaled over the pool (:func:`_affect_band`) and the loudness its
    section's — or ``None`` when there is nothing to match: no ``affect_of``, fewer than
    two sections with a measured loudness, or affects that do not differ by
    :data:`AFFECT_MIN_SPREAD`. A picture with no affect (or a non-finite one) sits in
    the middle."""
    measured = [s for s in analysis.sections if s.energy_db is not None]
    if affect_of is None or len(measured) < 2:
        return None
    raw = {i: affect_of(s, envelope(s)) for i, s in enumerate(sources)}
    # a profile is scaled by its clip's MEAN, the number the pool's band is made of, so
    # the scale does not move when a pool holds profiles (muvid#262); the stretches are
    # then scaled on it
    profiles = {i: v for i, v in raw.items() if isinstance(v, AffectProfile)}
    known = {
        i: float(v.mean if isinstance(v, AffectProfile) else v)
        for i, v in raw.items()
        if v is not None
        and math.isfinite(v.mean if isinstance(v, AffectProfile) else v)
    }
    band = _affect_band(list(known.values()))
    if band is None:
        return None
    lo, hi = band

    def scale(v: float) -> float:
        return min(1.0, max(0.0, (v - lo) / (hi - lo)))

    arousal = {i: scale(v) for i, v in known.items()}
    stretches = {
        i: [scale(v) for v in p.values] for i, p in profiles.items() if i in known
    }

    def mismatch(start: float, end: float, index: int) -> float:
        loud = (energy_at((start + end) / 2.0) + 1.0) / 2.0
        if index in stretches:
            return _best_stretch_mismatch(
                stretches[index], profiles[index].stretch_s, loud, end - start
            )
        return abs(arousal.get(index, 0.5) - loud)

    return mismatch


#: The share of the pool trimmed off EACH end before the affects are scaled
#: (muvid#234), at least one clip once the pool has more than :data:`AFFECT_TRIM_MIN_POOL`
#: — a count, not a percentile, so one wild clip is trimmed from a pool of five as from a
#: pool of fifty.
AFFECT_TRIM_SHARE = 0.1
#: The smallest pool trimmed at all: in three clips the extremes ARE the pool.
AFFECT_TRIM_MIN_POOL = 4


def _spread_enough(lo: float, hi: float) -> bool:
    return hi - lo > AFFECT_MIN_SPREAD * max(abs(hi), abs(lo), 1e-12)


def _affect_band(values: Sequence[float]) -> "Optional[tuple[float, float]]":
    """The ``(lo, hi)`` the pool's affects are scaled between (values outside clip to
    the end), or ``None`` when they do not differ enough to match on (muvid#234).

    The TRIMMED band first — :data:`AFFECT_TRIM_SHARE` of the pool off each end — so one
    wild clip no longer squashes the lively ones into misfits in every loud section, as
    the pool's min and max did. The spread guard reads that same band, so noise between
    near-identical clips is never stretched to the full scale. Where the trimmed band is
    flat (all but a few clips alike) the full range is the honest scale: the few ARE the
    lively ones.

    >>> _affect_band([.05] * 4 + [.6] * 3 + [10.])  # one wild clip in eight: trimmed off
    (0.05, 0.6)
    >>> _affect_band([.49, .5, .5, .51, 10.])        # noise + one outlier: the full range
    (0.49, 10.0)
    >>> _affect_band([.49, .5, .51]) is None         # noise alone: no affect
    True
    """
    vs = sorted(values)
    if not vs:
        return None
    k = (
        max(1, math.ceil(AFFECT_TRIM_SHARE * len(vs)))
        if len(vs) >= AFFECT_TRIM_MIN_POOL
        else 0
    )
    for lo, hi in ((vs[k], vs[-1 - k]), (vs[0], vs[-1])):
        if _spread_enough(lo, hi):
            return lo, hi
    return None


def _cut_affect_fit(entries, sources, mismatch) -> Optional[float]:
    """``1 - mismatch`` averaged over the cuts' time, or ``None`` without affect."""
    if mismatch is None or not entries:
        return None
    index = {s.clip_id: i for i, s in enumerate(sources)}
    total = good = 0.0
    for e in entries:
        length = e.song_end - e.song_start
        good += length * (
            1.0 - mismatch(e.song_start, e.song_end, index.get(e.clip_id, -1))
        )
        total += length
    return round(good / total, 3) if total else None


#: How a song's fit to the footage is scored (muvid#135), from the planner's own account
#: of cutting the footage to it, each term on a bounded scale: the pictures changing on
#: its beat (``tanh(on_beat - 1)``, measured pictures only), their feel fitting its loud
#: and quiet parts (``affect_fit`` mapped to [-1, 1]), the song left with no picture (a
#: fraction — a black hole in the video, the worst), and how many times over the footage
#: must be shown to fill it (above once, capped at 1).
SONG_FIT_WEIGHTS = {"beat": 1.0, "affect": 1.0, "uncovered": 3.0, "reuse": 1.0}
#: How many seconds of footage a photo counts for when judging repetition: shown much
#: longer than a few moves, the same photo is repetition.
STILL_FOOTAGE_S = 4.0


def song_fit(
    song_path: str,
    sources: Sequence[FreeSource],
    *,
    analysis: Any = None,
    weights: Mapping[str, float] = SONG_FIT_WEIGHTS,
    still_footage_s: float = STILL_FOOTAGE_S,
    **fill_kw,
) -> dict:
    """How well ``sources`` cut to the music of ``song_path`` (muvid#135): plan the cut
    (:func:`fill_spans`, pure — nothing is rendered) and score the plan on its own
    terms (:data:`SONG_FIT_WEIGHTS`). ``{"score", "on_beat", "affect_fit",
    "uncovered_s", "times_over", "duration_s", "n_cuts"}``; higher ``score`` fits
    better. ``on_beat`` is ``None`` when no video's picture was measured, ``affect_fit``
    when the feel could not be matched (each then counts nothing). ``fill_kw`` reaches
    :func:`fill_spans`; the order defaults to ``planner`` so the feel can be matched.
    """
    fill_kw.setdefault("order", "planner")
    cut = fill_spans(song_path, sources, analysis=analysis, **fill_kw)
    r = cut.report
    covered = sum(e.song_end - e.song_start for e in cut.entries)
    uncovered_s = float(r.get("uncovered_s", 0.0))
    duration = float(getattr(analysis, "duration", 0.0) or covered + uncovered_s)
    measured = set(r.get("measured_pictures", ()))
    beats = [v for cid, v in r.get("on_beat", {}).items() if cid in measured]
    beat = float(np.mean(beats)) if beats else None
    footage = sum(
        still_footage_s if s.is_still else float(s.duration_s or 0.0) for s in sources
    )
    times_over = covered / footage if footage else 0.0
    affect = r.get("affect_fit")
    score = (
        weights["beat"] * (math.tanh(beat - 1.0) if beat is not None else 0.0)
        + weights["affect"] * (2.0 * affect - 1.0 if affect is not None else 0.0)
        - weights["uncovered"] * (uncovered_s / duration if duration else 0.0)
        - weights["reuse"] * min(1.0, max(0.0, times_over - 1.0))
    )
    return {
        "score": round(score, 4),
        "on_beat": None if beat is None else round(beat, 3),
        "affect_fit": affect,
        "uncovered_s": round(uncovered_s, 2),
        "times_over": round(times_over, 2),
        "duration_s": round(duration, 2),
        "n_cuts": len(cut.entries),
    }


def song_fit_sentence(name: str, fit: dict) -> str:
    """One sentence a person reads about ``fit`` (:func:`song_fit`) for song ``name``."""
    parts = []
    beat = fit["on_beat"]
    if beat is not None and beat > 1.05:
        parts.append(
            f"the videos change on its beat {beat:.1f} times as often as elsewhere"
        )
    elif beat is not None and beat < 0.95:
        parts.append("the videos change off its beat more than on it")
    if fit["affect_fit"] is not None:
        parts.append(
            "lively videos land in its loud parts and calm ones in its quiet parts"
            if fit["affect_fit"] >= 0.7
            else "the videos' feel does not match its loud and quiet parts well"
        )
    if fit["uncovered_s"] > 0:
        parts.append(f"{fit['uncovered_s']:.0f} s of it would have no picture")
    parts.append(
        f"the footage would be shown about {fit['times_over']:.1f} times over to fill it"
        if fit["times_over"] > 1.05
        else "it needs no footage twice"
    )
    return f"{name}: " + "; ".join(parts) + "."


def _section_energy(analysis) -> Callable[[float], float]:
    """Song time -> the loudness of its section in [-1, 1] (0 when unmeasured)."""
    secs = [s for s in analysis.sections if s.energy_db is not None]
    if len(secs) < 2:
        return lambda t: 0.0
    dbs = np.array([s.energy_db for s in secs])
    mid, half = float(np.mean(dbs)), float(np.ptp(dbs)) / 2.0 or 1.0

    def energy(t: float) -> float:
        for s in secs:
            if s.start <= t < s.end:
                return max(-1.0, min(1.0, (s.energy_db - mid) / half))
        return 0.0

    return energy


def fill_spans(
    song_path: str,
    sources: Sequence[FreeSource],
    *,
    spans: Optional[Sequence[tuple[float, float]]] = None,
    song_duration: Optional[float] = None,
    analysis: Any = None,
    archetype: str = ARCHETYPE_AUTO,
    cut_feel: str = "",
    cut_on: str = "",
    envelope_of: Optional[Callable[[FreeSource], "Optional[Envelope]"]] = None,
    anchor_of: Callable[[FreeSource], tuple[float, float]] = _default_anchor,
    canvas: tuple[int, int] = (1920, 1080),
    fps: float = 30.0,
    fit: str = "cover",
    size_of: Callable[[str], Optional[tuple[int, int]]] = display_size,
    order: str = DEFAULT_ORDER,
    affect_of: Optional[
        Callable[[FreeSource, "Optional[Envelope]"], "Optional[float | AffectProfile]"]
    ] = liveliness,
    max_cuts: Optional[int] = None,
    channels: Optional[Mapping[str, float]] = None,
) -> MusicCut:
    """Free cuts of ``sources`` covering ``spans`` of the song (default: all of it).

    Seams, each with a default that works: ``analysis`` (the song's beats, bars and
    sections — :func:`muvid.montage.analysis.analyze`), ``envelope_of`` (a video's
    picture-change :class:`Envelope`; ``None`` falls back to the planner's blind stride),
    ``anchor_of`` (a still's focal point). ``archetype`` is a montage archetype with one
    picture per slot, or ``"auto"``; ``cut_feel`` a montage pace (``slow``, ``steady``,
    ``driving``, ``frantic``); ``cut_on`` which beats the cuts land on (a key of
    :data:`muvid.montage.spec.CUT_ONS`: ``grid``, the archetype's default, or ``accents``,
    each cut nudged onto the most accented beat near it, ``analysis.cut_rank``; same count
    and pace). ``fit`` is one of :data:`FITS`; ``size_of`` reads a
    picture's displayed size (for ``cover``). ``order`` is one of :data:`ORDERS`: by
    default the pictures follow the order they were TAKEN in
    (:func:`chronological_picks`); the report says which order applied and why.
    ``affect_of`` (muvid#134) gives each picture's feel — ``(source, envelope) ->`` a
    number, higher livelier, or ``None`` — and the planner then puts lively pictures in
    the loud sections and calm ones in the quiet sections (default :func:`liveliness`;
    ``None`` turns it off). It may return an :class:`AffectProfile` (:func:`liveliness_profile`)
    instead of a number: a slot is then matched against the clip's best-fitting stretch,
    and the whole-clip mean (the number) is the fallback (muvid#262). It reorders pictures, so it acts in the ``planner`` order
    only; ``taken`` keeps the order they were taken in. The report's ``affect`` says
    whether it applied. ``max_cuts`` (default :data:`~muvid.footage.edl.MAX_EDL_ENTRIES`)
    is the most cuts the plan may make: past it, consecutive slots of a section are held
    as one picture (:func:`_hold_slots`) until it fits, and the report's ``held`` and
    ``cap_note`` say so (muvid#228) — so the planner never proposes an edit the gate is
    certain to refuse.

    ``channels`` (muvid#132, default off) weighs more picture channels in each cut's
    in-point (:func:`choose_source_in`): ``{"subject": 0.5, "camera": 0.5}``, and the
    presence (``faces``) and sequence (``variety``) channels; the shot
    boundaries ``envelope_of`` carries (``Envelope.cuts``) are a hard rule whenever they
    are measured. The report says per video how each channel landed on the beats
    (``on_beat_channels``) and how many shot boundaries a cut still crosses
    (``shot_crossings``).

    Returns :class:`MusicCut` whose ``entries`` are validated-shape
    :class:`~muvid.footage.edl.EdlEntry` free cuts, contiguous over each span, in song
    order (spans with nothing in them are simply not covered — the caller's
    ``fill_gaps`` makes that explicit).
    """
    from muvid.montage.plan import plan_montage

    if not sources:
        raise ValueError("no footage to cut to the music")
    if analysis is None:
        analysis = _default_analysis(song_path)
    duration = float(song_duration or analysis.duration)
    analysis, grid_note = extend_grid(analysis, duration)
    spans = (
        [(0.0, duration)] if spans is None else [(float(a), float(b)) for a, b in spans]
    )
    spans = [(a, b) for a, b in spans if b - a > MIN_PIECE_S]
    chosen = (
        pick_archetype(analysis) if archetype in ("", ARCHETYPE_AUTO) else archetype
    )
    if chosen not in SINGLE_PICTURE_ARCHETYPES:
        raise ValueError(
            f"archetype {chosen!r} cannot be an edit (one picture per cut); use one of "
            f"{list(SINGLE_PICTURE_ARCHETYPES)} or 'auto'"
        )
    treatment = _treatment(chosen, cut_feel, cut_on)
    if order not in ORDERS:
        raise ValueError(f"order must be one of {list(ORDERS)}, got {order!r}")
    media = _media_for(sources)
    if order == "taken":
        from dataclasses import replace as _replace

        direction = treatment.direction
        treatment = _replace(
            treatment,
            direction=_replace(
                direction, reuse=_replace(direction.reuse, order="chronological")
            ),
        )
    envelopes: dict[str, Optional[Envelope]] = {}

    def envelope(src: FreeSource) -> "Optional[Envelope]":
        if src.clip_id not in envelopes:
            envelopes[src.clip_id] = (
                None if envelope_of is None or src.is_still else envelope_of(src)
            )
        return envelopes[src.clip_id]

    energy_at = _section_energy(analysis)
    mismatch = (
        None
        if order == "taken"
        else _affect_mismatch(
            sources, analysis, energy_at, affect_of=affect_of, envelope=envelope
        )
    )
    affect_fit = (  # the planner's shape: (slot, media) -> mismatch
        None
        if mismatch is None
        else (lambda draft, media: mismatch(draft.start, draft.end, media.index))
    )
    plan = plan_montage(
        analysis,
        media,
        treatment,
        active=lambda d: any(
            d.start < b - _SAME_FLOAT and d.end > a + _SAME_FLOAT for a, b in spans
        ),
        affect_fit=affect_fit,
    )
    order_used = plan.reuse.get("order", "planner")
    order_note = plan.reuse.get("order_note", "") or _mixed_clock_note(sources)
    beats = np.asarray(analysis.beats, dtype=float)
    if fit not in FITS:
        raise ValueError(f"fit must be one of {list(FITS)}, got {fit!r}")
    crops: dict[str, Any] = {}

    def crop_for(src: FreeSource):
        if fit != "cover":
            return None
        if src.clip_id not in crops:
            anchor = (
                anchors.setdefault(src.clip_id, anchor_of(src))
                if src.is_still
                else (0.5, 0.5)
            )
            crops[src.clip_id] = cover_crop(size_of(src.path), canvas, anchor=anchor)
        return crops[src.clip_id]

    anchors: dict[str, tuple[float, float]] = {}
    chan_fits: dict[str, dict[str, list[float]]] = {}
    crossings: dict[str, int] = {}
    chan_state = {
        "weights": dict(channels or {}),
        "fits": chan_fits,
        "crossings": crossings,
    }

    def cut(slots):
        """The plan's ``slots`` as free cuts: ``(entries, uses, fits)``."""
        used: dict[str, list[tuple[float, float]]] = {}
        fits: dict[str, list[float]] = {}
        chan_fits.clear()
        crossings.clear()
        chan_state["previous"] = None
        uses: dict[str, int] = {}
        pieces: list[dict] = []
        for slot in slots:
            for a, b in spans:
                lo, hi = max(slot.start, a), min(slot.end, b)
                if hi - lo <= _SAME_FLOAT:
                    continue
                tile = slot.tiles[0]
                fade = (
                    slot.transition_s
                    if (lo == slot.start and slot.transition != "cut")
                    else 0.0
                )
                pieces.append(
                    {
                        # a sliver a span boundary cut off a slot — not a slot the
                        # planner made short on purpose (a flip-book hold)
                        "clipped": lo > slot.start + _SAME_FLOAT
                        or hi < slot.end - _SAME_FLOAT,
                        "start": lo,
                        "end": hi,
                        "media": tile.media,
                        "motion": tile.motion,
                        "fade": fade,
                        "first_in_span": abs(lo - a) < _SAME_FLOAT,
                    }
                )
        pieces = _fold_tiny(pieces)
        _fades_start_on_the_beat(pieces)
        for this, nxt in zip(pieces, pieces[1:]):
            this["next"], nxt["prev"] = (
                {"media": nxt["media"]},
                {"media": this["media"]},
            )
            # The next cut's blend reads past this cut's end in this cut's source.
            if (
                abs(this["end"] - nxt["start"]) < _SAME_FLOAT
                and not nxt["first_in_span"]
            ):
                this["next_fade"] = nxt["fade"]

        entries = []
        for k, p in enumerate(pieces):
            entries += _cuts_for_piece(
                p,
                k,
                sources=sources,
                beats=beats,
                energy_at=energy_at,
                envelope=envelope,
                anchor_of=anchor_of,
                anchors=anchors,
                used=used,
                fits=fits,
                uses=uses,
                canvas=canvas,
                fps=fps,
                crop_for=crop_for,
                channels=chan_state,
            )
        entries = _feasible_blends(entries, {s.clip_id: s for s in sources})
        entries = _back_on_the_beat(
            entries,
            {round(p["start"], 6): p["shift"] for p in pieces if p.get("shift")},
            {s.clip_id: s for s in sources},
        )
        return entries, uses, fits

    from muvid.footage.edl import MAX_EDL_ENTRIES

    cap = MAX_EDL_ENTRIES if max_cuts is None else int(max_cuts)
    if cap < 1:
        raise ValueError(f"max_cuts must be at least 1, got {max_cuts}")
    held, slots = 1, plan.slots
    entries, uses, fits = cut(slots)
    # Coarsen until the plan fits the cut cap (muvid#228), as `weighted` escalates its
    # switch cost: fewer, longer pieces on the same beats. Holding never crosses a
    # section boundary, so it bottoms out — and a piece longer than its clip is still
    # split into take-overs — hence the stop when holding changes nothing more.
    while len(entries) > cap:
        coarser = _hold_slots(plan.slots, held * 2)
        if len(coarser) == len(slots):
            break
        held, slots = held * 2, coarser
        entries, uses, fits = cut(slots)
    if len(entries) > cap:
        cap_note = (
            f"{len(entries)} cuts, over the {cap}-cut limit even with each picture held "
            f"for up to {held} of the planned slots: the videos are too short to fill "
            "this song in fewer cuts — add longer videos, or cut part of the song"
        )
    elif held > 1:
        cap_note = (
            f"each picture holds up to {held} of the planned slots, to stay within the "
            f"{cap}-cut limit"
        )
    else:
        cap_note = ""
    asked = sum(b - a for a, b in spans)
    covered = sum(e.song_end - e.song_start for e in entries)
    report = {
        # seconds of the asked spans no picture could fill (left as gaps) — 0 normally
        "uncovered_s": round(max(0.0, asked - covered), 2),
        "grid_note": grid_note,
        # how many planned slots each picture holds (1 normally) and why (muvid#228)
        "held": held,
        "cap_note": cap_note,
        "tempo_bpm": round(float(analysis.tempo_bpm), 2),
        "beat_source": getattr(analysis, "beat_source", ""),
        "style": chosen,
        "pace": treatment.direction.cut_feel,
        # which beats the cuts land on; ``accents`` with no per-beat rank is the grid
        "cut_on": (
            treatment.direction.cut_on
            if treatment.direction.cut_on != "accents"
            or len(analysis.cut_rank) == len(analysis.beats)
            else "grid"
        ),
        # which order the pictures follow, and why (taken -> upload when no file says
        # when it was taken)
        "order": order_used,
        "order_note": order_note,
        # whether the pictures' feel was matched to the sections' loudness (muvid#134)
        "affect": bool(plan.reuse.get("affect")),
        # which pictures that matching kept out of which stretch of the song (muvid#234):
        # one entry per section occurrence, pictures never shown there because of it
        "affect_withheld": [
            {
                **{k: w[k] for k in ("section", "start", "end")},
                "clips": [sources[m].clip_id for m in w["media"]],
            }
            for w in plan.reuse.get("affect_withheld", [])
        ],
        # how well the pictures' feel fits the sections', over cut time: 1 a perfect
        # match, 0 the opposite; None when affect did not apply (muvid#135 ranks on it)
        "affect_fit": _cut_affect_fit(entries, sources, mismatch),
        "sections": [
            {"label": s.label, "start": round(s.start, 2), "end": round(s.end, 2)}
            for s in analysis.sections
        ],
        "n_cuts": len(entries),
        "uses": {cid: n for cid, n in sorted(uses.items())},
        # Mean "hits on the beat" per video: above 1, its picture changes on the beat
        # more than it does anywhere else in it.
        "on_beat": {
            cid: round(float(np.mean(v)), 3) for cid, v in sorted(fits.items()) if v
        },
        "measured_pictures": sorted(c for c, e in envelopes.items() if e is not None),
        # muvid#132: the extra channels. ``channels`` the weights asked for; per video,
        # how each measured channel's change landed on the beats (above 1: more than
        # anywhere in it); how many cuts still cross a measured shot boundary (0 unless
        # a video offered no stretch without one); which videos had shots measured.
        "channels": dict(channels or {}),
        "on_beat_channels": _per_video_means(chan_fits, CHANNELS),
        # a presence channel's number is the share of its cuts showing it (0 to 1),
        # not an on-the-beat ratio, so it is reported apart
        "presence_channels": _per_video_means(chan_fits, PRESENCE_CHANNELS),
        "faces_measured": sorted(
            c for c, e in envelopes.items() if e is not None and e.faces is not None
        ),
        # a sequence channel's number is how far its cuts were from the cut before
        # (variety: 0 the same picture, 1 nothing in common), reported apart likewise
        "sequence_channels": _per_video_means(chan_fits, SEQUENCE_CHANNELS),
        "variety_measured": sorted(
            c for c, e in envelopes.items() if e is not None and e.content is not None
        ),
        "shot_crossings": {cid: n for cid, n in sorted(crossings.items()) if n},
        "shots_measured": sorted(
            c for c, e in envelopes.items() if e is not None and e.cuts
        ),
    }
    return MusicCut(entries=entries, report=report)


def _per_video_means(fits, names: Sequence[str]) -> dict:
    """``{clip_id: {channel: mean}}`` over the channels in ``names`` that were measured."""
    means = {
        cid: {
            n: round(float(np.mean(v)), 3)
            for n, v in sorted(per.items())
            if v and n in names
        }
        for cid, per in sorted(fits.items())
    }
    return {cid: per for cid, per in means.items() if per}


def _hold_slots(slots, every: int) -> list:
    """``slots`` with each run of up to ``every`` consecutive slots OF ONE SECTION held
    as its first slot's picture (muvid#228): the same beats, fewer cuts. A section's
    first slot keeps its own boundary, so a cut still lands where the music changes.

    >>> from muvid.montage.plan import Slot
    >>> s = [Slot(index=i, start=i, end=i + 1, section="v" if i < 3 else "c",
    ...           archetype="x", regions=1, tiles=()) for i in range(5)]
    >>> [(x.start, x.end, x.section) for x in _hold_slots(s, 2)]
    [(0, 2, 'v'), (2, 3, 'v'), (3, 5, 'c')]
    """
    from dataclasses import replace as _replace

    out, run = [], 0
    for slot in slots:
        if out and run < every and slot.section == out[-1].section:
            out[-1] = _replace(out[-1], end=slot.end)
            run += 1
        else:
            out.append(slot)
            run = 1
    return out


def _fades_start_on_the_beat(pieces: list[dict]) -> None:
    """Move each faded boundary later by the fade's lead, so the fade STARTS on the
    beat the planner chose, instead of straddling it (measured on a real edit: 44 of
    62 cuts were fades centred on their beat, so the picture began changing a third
    of a second early — heard as "slightly off the beat"). In place; a piece the move
    would leave shorter than :data:`MIN_PIECE_S` keeps a hard cut instead."""
    from muvid.footage.edl import Transition, blend_lead

    for prev, p in zip(pieces, pieces[1:]):
        fade = p.get("fade") or 0.0
        if (
            fade <= 0
            or p["first_in_span"]
            or abs(prev["end"] - p["start"]) > _SAME_FLOAT
        ):
            continue
        lead = blend_lead(Transition(duration_s=fade, curve="fade"))
        if p["end"] - (p["start"] + lead) < MIN_PIECE_S:
            p["fade"] = 0.0
            continue
        prev["end"] = p["start"] = p["start"] + lead
        p["shift"] = lead  # undone if the blend is later dropped (_back_on_the_beat)


def _fold_tiny(pieces: list[dict]) -> list[dict]:
    """Fold the slivers a span boundary clipped off a slot — shorter than
    :data:`MIN_PIECE_S` — into the previous piece of the same span (or the next
    one), so a clipped slot leaves no flash frames. A slot the planner made short
    ON PURPOSE (a flip-book hold of a third of a second) is left alone: folding
    those cascades them into one long hold."""
    out: list[dict] = []
    for p in pieces:
        short = p.get("clipped", True) and p["end"] - p["start"] < MIN_PIECE_S
        if (
            short
            and out
            and not p["first_in_span"]
            and abs(out[-1]["end"] - p["start"]) < _SAME_FLOAT
        ):
            out[-1] = dict(out[-1], end=p["end"])
        else:
            out.append(dict(p))
    merged: list[dict] = []
    for p in out:
        if (
            merged
            and merged[-1].get("clipped", True)
            and merged[-1]["end"] - merged[-1]["start"] < MIN_PIECE_S
            and abs(merged[-1]["end"] - p["start"]) < _SAME_FLOAT
            and not p["first_in_span"]
        ):
            p = dict(p, start=merged[-1]["start"], fade=0.0)
            merged[-1] = p
        else:
            merged.append(p)
    return merged


def _cuts_for_piece(
    p,
    k,
    *,
    sources,
    beats,
    energy_at,
    envelope,
    anchor_of,
    anchors,
    used,
    fits,
    uses,
    canvas,
    fps,
    crop_for,
    channels=None,
) -> list:
    """One planned piece -> one or more free cuts (more when its video is shorter than
    the piece: the rest goes to the longest other source)."""
    from muvid.footage.edl import COINCIDENT_S, EdlEntry, Transition, longest_span

    def fade_of(seconds):
        return Transition(duration_s=seconds, curve="fade") if seconds > 0 else None

    out = []
    start, end = p["start"], p["end"]
    src = sources[p["media"]]
    # the pictures either side of this piece, so a take-over does not repeat them
    avoid = {sources[q["media"]].clip_id for q in (p.get("prev"), p.get("next")) if q}
    fade = p["fade"] if not p["first_in_span"] else 0.0
    next_blend = fade_of(p.get("next_fade", 0.0))  # the blend out of this piece
    steps, max_steps = 0, int((end - start) / MIN_PIECE_S) + 4
    while end - start > COINCIDENT_S and steps < max_steps:
        steps += 1
        no_trail = False
        length = end - start
        own = fade_of(fade)
        holds = longest_span(
            src.duration_s or 0.0,
            transition=own,
            next_transition=next_blend,
            edge_s=EDGE_S,
        )
        if not src.is_still and holds < length - _SAME_FLOAT:
            # The video cannot hold the whole piece: show what it has, ending on a beat
            # before the piece's end, so a take-over continues it with a hard cut and
            # this cut carries no next blend. Ending ON the piece's end would carry it
            # — which `holds` just said does not fit — so that end is capped by `holds`,
            # and no earlier than leaves a real piece after it. Where no such cut point
            # exists the whole piece stays, without reserving the next blend's trail:
            # `_feasible_blends` then turns that blend into a hard cut if the gate
            # refuses it, and where it still fits the edge margin gives way instead —
            # coverage is never what is traded (the #203 review).
            cap = longest_span(src.duration_s or 0.0, transition=own, edge_s=EDGE_S)
            cut_at = _last_beat_before(beats, start + cap, after=start + MIN_PIECE_S)
            if cut_at is not None and cut_at >= end - COINCIDENT_S:
                cut_at = _last_beat_before(
                    beats,
                    min(start + holds, end - MIN_PIECE_S),
                    after=start + MIN_PIECE_S,
                )
                if cut_at is None:
                    cut_at, no_trail = end, True
            if cut_at is None or cap < MIN_PIECE_S:
                nxt = _take_over(
                    sources,
                    src,
                    need=length,
                    avoid=avoid,
                    uses=uses,
                    transition=own,
                    next_transition=next_blend,
                )
                if nxt.clip_id == src.clip_id:
                    break  # nothing else to show: the rest stays uncovered (reported)
                avoid.add(src.clip_id)
                src = nxt
                continue
            piece_end = min(cut_at, end)
        else:
            piece_end = end
        trail = p.get("next_fade", 0.0) if piece_end == end and not no_trail else 0.0
        entry = _one_cut(
            src,
            start,
            piece_end,
            fade=fade,
            trail=trail,
            motion=p["motion"],
            k=k,
            beats=beats,
            energy_at=energy_at,
            envelope=envelope,
            anchor_of=anchor_of,
            anchors=anchors,
            used=used,
            fits=fits,
            uses=uses,
            canvas=canvas,
            fps=fps,
            transition_cls=Transition,
            entry_cls=EdlEntry,
            channels=channels,
        )
        crop = crop_for(src)
        if crop is not None:
            from dataclasses import replace as _replace

            entry = _replace(entry, crop=crop)
        out.append(entry)
        start, fade = piece_end, 0.0
        if end - start > COINCIDENT_S:
            avoid.add(src.clip_id)
            # the take-over starts on a hard cut and may end carrying the next blend
            src = _take_over(
                sources,
                src,
                need=end - start,
                avoid=avoid,
                uses=uses,
                next_transition=next_blend,
            )
    return out


def _last_beat_before(beats, t: float, *, after: float) -> Optional[float]:
    cands = beats[(beats <= t + _SAME_FLOAT) & (beats >= after)]
    if cands.size:
        return float(cands[-1])
    return t if t >= after else None


def _take_over(
    sources,
    current,
    *,
    need: float,
    avoid: set,
    uses: Mapping[str, int],
    transition=None,
    next_transition=None,
):
    """A source to take over the rest of a piece: one that can hold ``need`` seconds (a
    still always can) — preferably not a picture either side, the least used first —
    and only when nothing can hold it, the longest of the rest. ``current`` back means
    there is nothing else at all.

    "Hold" counts the blends the piece carries — ``transition`` in, ``next_transition``
    out — by the same rule :func:`_cuts_for_piece` then applies (``longest_span``), so a
    clip that holds ``need`` only without its blends is not picked just to be found
    short and replaced on the next pass (muvid#210)."""
    others = [s for s in sources if s.clip_id != current.clip_id]
    if not others:
        return current

    from muvid.footage.edl import longest_span

    def holds(s):
        return (
            s.is_still
            or longest_span(
                s.duration_s or 0.0,
                transition=transition,
                next_transition=next_transition,
                edge_s=EDGE_S,
            )
            >= need
        )

    able = [s for s in others if holds(s)]
    pool = [s for s in able if s.clip_id not in avoid] or able
    if pool:
        return min(
            pool,
            key=lambda s: (uses.get(s.clip_id, 0), -(s.duration_s or 1e9), s.clip_id),
        )
    fresh = [s for s in others if s.clip_id not in avoid] or others
    return max(fresh, key=lambda s: (s.is_still, s.duration_s or 0.0))


def _one_cut(
    src,
    start,
    end,
    *,
    fade,
    trail,
    motion,
    k,
    beats,
    energy_at,
    envelope,
    anchor_of,
    anchors,
    used,
    fits,
    uses,
    canvas,
    fps,
    transition_cls,
    entry_cls,
    channels=None,
):
    from dataclasses import replace

    from muvid.footage.edl import TRANSITION_SPLIT, still_in_point
    from muvid.footage.named_looks import compile_named_look, resolve_named_look

    length = end - start
    transition = transition_cls(duration_s=fade, curve="fade") if fade > 0 else None
    # the FOLLOWING cut's blend, which reads `trail` past this cut's end
    next_transition = (
        transition_cls(duration_s=trail, curve="fade") if trail > 0 else None
    )
    draft = entry_cls(
        song_start=start, song_end=end, clip_id=src.clip_id, transition=transition
    )
    use = uses.get(src.clip_id, 0)
    uses[src.clip_id] = use + 1
    # what the cut just before showed, when it ends where this one starts (variety)
    before = (channels or {}).get("previous")
    previous = before[1] if before and abs(before[0] - start) <= _SAME_FLOAT else None
    if channels is not None:
        channels["previous"] = None  # unless this cut's content is measured, below
    if src.is_still:
        name = MOTION_TO_LOOK.get(motion) or STILL_MOVES[use % len(STILL_MOVES)]
        spec: dict = {"name": name, "zoom": STILL_ZOOM}
        if name in _ANCHORED_LOOKS:
            if src.clip_id not in anchors:
                anchors[src.clip_id] = anchor_of(src)
            ax, ay = anchors[src.clip_id]
            spec |= {"anchor_x": round(ax, 3), "anchor_y": round(ay, 3)}
        resolved = resolve_named_look(spec)
        # The move runs over the photo's whole time ON SCREEN, not its span: the
        # assembler starts a moving look's clock at the first frame of the incoming
        # blend and keeps it through the outgoing one (muvid#376), so a move timed
        # to the span alone would finish early and stand still through the fade.
        on_screen = fade * TRANSITION_SPLIT + length + trail * (1 - TRANSITION_SPLIT)
        look = compile_named_look(
            resolved, canvas=canvas, fps=fps, duration_s=on_screen
        )
        return replace(
            draft,
            look=look,
            look_time_varying=bool(getattr(look, "time_varying", True)),
            look_spec=resolved,
            # a blend reads its lead BEFORE the cut's in-point: the gate's own lower
            # bound (a still has no thumb on the button, so no edge)
            source_in=round(still_in_point(draft), 4),
        )
    inner = [float(b - start) for b in beats if start < b < end]
    clip_duration = float(src.duration_s or length)
    s_in, fit = choose_source_in(
        envelope(src),
        clip_duration=clip_duration,
        length=length,
        beat_offsets=inner,
        used=used.get(src.clip_id, ()),
        energy=energy_at((start + end) / 2.0),
        room=_room(draft, clip_duration=clip_duration, next_transition=next_transition),
        ordinal=k,
        channels=(channels or {}).get("weights"),
        previous=previous,
    )
    used.setdefault(src.clip_id, []).append((s_in, s_in + length))
    if inner:
        fits.setdefault(src.clip_id, []).append(fit)
    env = envelope(src)
    if channels is not None and env is not None:
        # per-channel fits are reported for the channels asked for
        asked = tuple(n for n, w in (channels.get("weights") or {}).items() if w)
        for name, value in channel_fits(
            env,
            s_in,
            length=length,
            beat_offsets=inner,
            names=asked,
            previous=previous,
        ).items():
            channels["fits"].setdefault(src.clip_id, {}).setdefault(name, []).append(
                value
            )
        n = env.shots_crossed(s_in, length)
        if n:
            channels["crossings"][src.clip_id] = (
                channels["crossings"].get(src.clip_id, 0) + n
            )
        shown = env.content_of(np.array([int(round(s_in / env.hop_s))]), length)
        if shown is not None:
            channels["previous"] = (end, shown[0])
    return replace(draft, source_in=round(s_in, 4), source_in_by_cutter=True)


def _back_on_the_beat(entries: list, shifted: Mapping[float, float], by_id) -> list:
    """A boundary moved later so its fade would START on the beat, whose fade was
    then dropped (no footage to blend), goes back ON the beat as a hard cut — else
    the fallback lands a third of a second after it. Skipped where the move back
    would read past either clip's footage."""
    from dataclasses import replace

    from muvid.footage.edl import with_start

    out = list(entries)
    for i in range(1, len(out)):
        e, prev = out[i], out[i - 1]
        shift = shifted.get(round(e.song_start, 6))
        if (
            not shift
            or e.transition is not None
            or abs(prev.song_end - e.song_start) > _SAME_FLOAT
        ):
            continue
        at = e.song_start - shift
        if at - prev.song_start < MIN_PIECE_S:
            continue
        moved = (
            with_start(e, at, bounded=False)
            if e.source_in is not None
            else replace(e, song_start=at)
        )
        src = by_id.get(e.clip_id)
        if moved.source_in is not None and moved.source_in < 0:
            continue
        if src is not None and not src.is_still and moved.source_in is not None:
            if (
                moved.source_in + (moved.song_end - at) * moved.rate
                > (src.duration_s or 0.0) + _SAME_FLOAT
            ):
                continue
        out[i - 1], out[i] = replace(prev, song_end=at), moved
    return out


def _feasible_blends(entries: list, by_id: Mapping[str, FreeSource]) -> list:
    """Drop a blend the edit gate would refuse — a short video that could not keep the
    margin, a cut too short to give its neighbour the blend — asking the gate's own
    check (:func:`muvid.footage.edl._validate_transition`), so the two cannot drift. A
    hard cut there is the honest fallback."""
    from dataclasses import replace

    from muvid.footage.edl import STILL_DURATION_S, _validate_transition, unplaced

    places = {
        cid: unplaced(
            cid, STILL_DURATION_S if s.is_still else float(s.duration_s or 0.0)
        )
        for cid, s in by_id.items()
    }
    out = list(entries)
    for i in range(len(out)):
        e = out[i]
        if e.transition is None:
            continue
        prev = out[i - 1] if i > 0 else None
        try:
            if prev is None or abs(prev.song_end - e.song_start) > _SAME_FLOAT:
                raise ValueError("no contiguous predecessor")
            _validate_transition(i, e, prev, places)
        except (ValueError, KeyError):
            out[i] = replace(e, transition=None)
    return out
