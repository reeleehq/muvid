"""Turn a Look ``background`` of any concrete kind into what the ASS burn takes (muvid#468).

The burn (:mod:`muvid.lyricvid.render_ass`) reads one thing behind the words: a colour,
a picture, or a video it loops. A Look's ``background`` says more than that
(``kenburns`` panels, a list of ``clips``, a video trimmed or played once), so this
module is the step between the two: :func:`materialize` returns a :class:`Materialized`,
a ``file`` (or a ``colour``) plus the scrim, the credits of what it used and the notes
of anything drawn differently from what was asked.

**One renderer, not a second ffmpeg graph.** ``kenburns``, ``clips`` and a trimmed or
play-once ``video`` are expressed as a :class:`muvid.montage.plan.Plan` (slots, tiles,
windows, crossfades) and rendered by :func:`muvid.montage.render.render_plan`, whose
bounded stages (one ffmpeg per part, a stream-copy concat, one mux) already keep memory
flat in the number of cuts. :func:`background_plan` is the pure half: the plan, no
rendering, so a test or a UI can read it. ``burns`` owns the camera (``ken_burns_path``
returns a normalised ``t -> Rect``); muvid only samples it into montage keyframes, and
the path is a keyword (``kenburns_path``) so a test, or a better camera, plugs in.

**The crossfade arithmetic.** montage centres a ``n``-frame blend on the boundary
(``n // 2`` frames of the incoming clip before it, the rest of the outgoing one after),
so a clip's blends read ``n_in / 2`` frames before its slot and ``n_out / 2`` after.
A clip's *footprint* is its ``[in, out]`` source span, and its slot is that footprint
minus the half-blends (``length = footprint - n_in / 2 - n_out / 2``) with ``source_in``
moved to ``in + n_in / 2``: the solo part and both blends then read exactly
``[in, out]``, never past it. Blends are even frame counts, at most a quarter of either
neighbour's footprint, so montage's own clamp never shortens one behind our back. The
last slot ends at ``duration`` with no outgoing blend, so the video is as long as the
song. Stills have no source to run out of, so their slot is the full ``seconds`` asked.

**Trust.** Every file passes :func:`muvid.lyricvid.render_ass.probe_background` before
it is used (a named still or video demuxer and codec, never a playlist or a concat list
that would make ffmpeg open other files), the same check a fetched background gets. The
frame held after a play-once video is extracted by muvid itself.

Every heavy import (montage, burns, render_ass) is inside a function:
``import muvid.backgrounds`` stays light.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

__all__ = [
    "Materialized",
    "background_plan",
    "burns_path",
    "materialize",
]

#: What ``none`` is drawn as: black, never the karaoke theme's own background.
NONE_COLOUR = "#000000"
#: The scale of the sampled camera path: keyframes per panel, evenly in ``[0, 1]``.
KENBURNS_KEYFRAMES = 9
#: ``kenburns`` defaults (the Look schema's own).
KENBURNS_SECONDS_PER_IMAGE = 8.0
KENBURNS_ZOOM_MAX = 1.12
KENBURNS_CROSSFADE_S = 1.0
KENBURNS_STYLE = "push"
KENBURNS_SEED = 0
#: Crossfade between ``clips``.
CLIPS_CROSSFADE_S = 0.8
#: How long a still listed among ``clips`` is shown when it gives no ``out``.
STILL_CLIP_S = 6.0
#: The motion a still gets among ``clips``, and how far it goes.
STILL_CLIP_MOTION = "zoom_in"
STILL_CLIP_AMPLITUDE = 0.06
#: A blend is at most this fraction of either neighbour's footprint.
MAX_BLEND_FRACTION = 4
#: A blend shorter than this many frames is a cut wearing a label (montage's own bound).
MIN_BLEND_FRAMES = 2
#: Where, before the end of a file, the frame held after a play-once video is read.
HOLD_BEFORE_END_S = 0.05
#: Rounding of the seconds written to credits.
CREDIT_DECIMALS = 2
#: ``Media.kind`` values montage understands.
_STILL_KIND, _CLIP_KIND = "photo", "clip"
PATH_FALLBACK_STYLE = "push"
_SLOT_LABEL = "background"

Camera = Callable[[float], "tuple[float, float, float, float]"]
KenburnsPath = Callable[..., "tuple[Camera, str | None]"]


@dataclass(frozen=True, slots=True, kw_only=True)
class Materialized:
    """What the burn takes behind the words, and the record of how it was made."""

    #: A picture or a video to burn the words over.
    file: Path | None = None
    #: ``"#rrggbb"`` when there is no file.
    colour: str | None = None
    #: The background's own scrim, when it set one.
    scrim: float | None = None
    #: One per source used: ``title?``, ``author?``, ``licence``, ``source_url?`` and
    #: ``used_s`` (``[[in, out], ...]`` of the source seconds on screen).
    credits: tuple[dict, ...] = ()
    #: What was drawn differently from what was asked, in words.
    notes: tuple[str, ...] = ()


# --------------------------------------------------------------------------
# the camera seam
# --------------------------------------------------------------------------


def burns_path(
    index: int, *, style: str, seed: int, zoom: float
) -> "tuple[Camera, str | None]":
    """``(camera, note)``: burns' ``ken_burns_path`` for panel ``index``, as ``t -> (x, y, w, h)``.

    The fitted frame is treated as the image (``output_aspect = image_aspect = 1``), so
    the window is square in image units and maps straight onto montage's
    square-normalised :class:`~muvid.montage.plan.Window`. ``push`` and ``drift`` take
    no seed. ``wander`` is a seeded route (reeleehq/burns#52): when the installed burns
    does not have it (its ``ken_burns_path`` takes no ``seed``), ``push`` is drawn and
    the note says so. The check is a capability test, not an ``except``: an error
    raised by a burns that HAS ``wander`` is burns' bug and surfaces as one.
    """
    import inspect

    from burns import ken_burns_path

    framing = {"output_aspect": 1.0, "image_aspect": 1.0}
    note = None
    if style == "wander" and "seed" not in inspect.signature(ken_burns_path).parameters:
        style, note = (
            PATH_FALLBACK_STYLE,
            "kenburns path 'wander' is not in the installed burns "
            "(reeleehq/burns#52); drew 'push'",
        )
    if style == "wander":
        path = ken_burns_path(
            index, style="wander", seed=seed, zoom=zoom, zoom_max=zoom, **framing
        )
    else:
        path = ken_burns_path(index, style=style, zoom=zoom, **framing)

    def camera(t: float) -> "tuple[float, float, float, float]":
        r = path.evaluate(t)
        return (r.x, r.y, r.w, r.h)

    return camera, note


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------


def _resolve(ref: str, base: Path | None) -> Path:
    if ref.startswith("sha256:") or base is None:
        raise ValueError(
            f"background ref {ref!r} cannot be resolved here (a content address, or "
            "a Look given as a dict has no folder): pass background=<path>"
        )
    path = Path(base) / ref
    if not path.exists():
        raise FileNotFoundError(f"background file not found: {path}")
    return path


@dataclass(frozen=True, slots=True)
class _Source:
    """A checked file: its pool index, kind, size and duration."""

    index: int
    path: Path
    still: bool
    width: int
    height: int
    duration: float | None


class _Pool:
    """The distinct media of one plan, each probed (and trust-checked) once."""

    def __init__(self) -> None:
        self._by_path: dict[str, _Source] = {}

    def add(self, path: Path) -> _Source:
        key = str(path)
        if key not in self._by_path:
            self._by_path[key] = _probe_source(path, index=len(self._by_path))
        return self._by_path[key]

    def media(self) -> tuple[Any, ...]:
        from muvid.montage.analysis import Media

        return tuple(
            Media(
                index=s.index,
                path=str(s.path),
                kind=_STILL_KIND if s.still else _CLIP_KIND,
                width=s.width,
                height=s.height,
                duration=None if s.still else s.duration,
            )
            for s in self._by_path.values()
        )


def _probe_source(path: Path, *, index: int) -> _Source:
    from muvid.lyricvid.render_ass import probe_background
    from muvid.visualize.ffmpeg import picture_duration, probe

    _, still = probe_background(
        path
    )  # the trust check: a picture or a video, nothing else
    info = probe(path)
    video = next(s for s in info["streams"] if s.get("codec_type") == "video")
    duration = None
    if not still:
        # the PICTURE's length: a film's audio may outlast it, and a window read
        # past the last frame would be a frozen frame (muvid#322)
        d = picture_duration(path) or info.get("format", {}).get("duration")
        duration = float(d) if d else None
        if not duration or duration <= 0:
            raise ValueError(f"background video {path.name!r} has no duration")
    return _Source(
        index=index,
        path=path,
        still=still,
        width=int(video["width"]),
        height=int(video["height"]),
        duration=duration,
    )


def _even_down(n: int) -> int:
    return n - n % 2


def _span(in_s: Any, out_s: Any, src: _Source) -> tuple[float, float]:
    """``(in, out)`` seconds of a source: defaults filled, ``out`` held to the file, checked."""
    start = float(in_s or 0.0)
    end = float(out_s) if out_s is not None else (src.duration or STILL_CLIP_S)
    if src.duration is not None:
        end = min(end, src.duration)
    if end <= start:
        raise ValueError(
            f"background {src.path.name!r}: out ({end:g}) must come after in ({start:g})"
        )
    return start, end


# --------------------------------------------------------------------------
# the sequencer: items in, slots out, in whole frames
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Item:
    """One thing to show: ``frames`` of it, from ``source_in`` seconds of ``src``.

    ``bounded`` items (video) cannot be read past their span, so their slot is the span
    less the half-blends; unbounded ones (stills) take the full ``frames``.
    """

    src: _Source
    source_in: float
    frames: int
    bounded: bool
    motion: str = "none"
    amplitude: float = 0.0
    camera: Camera | None = None
    ref: str = ""


@dataclass(frozen=True, slots=True)
class _Placed:
    item: _Item
    start: int
    length: int
    n_in: int  # frames of blend into this slot
    n_out: int  # frames of blend out of it


def _blend_frames(a: _Item, b: _Item, blend_frames: int) -> int:
    """Even frames of blend between two neighbours, or 0 for a cut."""
    cap = min(a.frames, b.frames) // MAX_BLEND_FRACTION
    n = _even_down(min(blend_frames, cap))
    return n if n >= MIN_BLEND_FRAMES else 0


def _sequence(
    items: Callable[[int], _Item], n_total: int, blend_frames: int
) -> list[_Placed]:
    """Place ``items(0), items(1), ...`` back to back until ``n_total`` frames are covered.

    One forward pass: slot ``k`` is the last when it can reach ``n_total`` without an
    outgoing blend, else its length is its footprint less both half-blends.
    """
    placed: list[_Placed] = []
    start, n_in, k = 0, 0, 0
    item = items(0)
    while True:
        head = n_in // 2 if item.bounded else 0
        if start + item.frames - head >= n_total:
            placed.append(_Placed(item, start, n_total - start, n_in, 0))
            return placed
        nxt = items(k + 1)
        n_out = _blend_frames(item, nxt, blend_frames)
        tail = n_out // 2 if item.bounded else 0
        length = max(1, item.frames - head - tail)
        placed.append(_Placed(item, start, length, n_in, n_out))
        start, n_in, item, k = start + length, n_out, nxt, k + 1


def _camera_keyframes(camera: Camera, length_s: float, keyframe, window) -> tuple:
    """The camera sampled at :data:`KENBURNS_KEYFRAMES` even points, over ``length_s``."""
    out = []
    for k in range(KENBURNS_KEYFRAMES):
        t = k / (KENBURNS_KEYFRAMES - 1)
        x, y, w, _h = camera(t)  # square window: w == h
        out.append(keyframe(t * length_s, window(x, y, w)))
    return tuple(out)


def _to_plan(placed: Sequence[_Placed], pool: _Pool, *, fps: int, duration: float):
    from muvid.montage.plan import Keyframe, Plan, Slot, Tile, Window, tile_path

    slots = []
    for i, p in enumerate(placed):
        item = p.item
        length_s = p.length / fps
        if item.camera is not None:
            path = _camera_keyframes(item.camera, length_s, Keyframe, Window)
        else:
            path = tile_path("full", item.motion, length_s, amplitude=item.amplitude)
        seek = item.source_in + (p.n_in // 2) / fps if item.bounded else item.source_in
        slots.append(
            Slot(
                index=i,
                start=p.start / fps,
                end=(p.start + p.length) / fps,
                section=_SLOT_LABEL,
                archetype=_SLOT_LABEL,
                regions=1,
                tiles=(
                    Tile(
                        region=0,
                        media=item.src.index,
                        motion=item.motion,
                        variant="full",
                        path=path,
                        source_in=seek,
                    ),
                ),
                transition="fade" if p.n_in else "cut",
                transition_s=p.n_in / fps,
            )
        )
    return Plan(
        duration=duration,
        # montage's beat fields describe a song this plan has no use for: neutral values
        tempo_bpm=0.0,
        beats_per_bar=4,
        beat_source="",
        section_source="",
        sections=(),
        media=pool.media(),
        slots=tuple(slots),
        notes=(),
    )


# --------------------------------------------------------------------------
# the plan, by kind
# --------------------------------------------------------------------------


def background_plan(
    background: Mapping[str, Any],
    *,
    base: Path | None,
    width: int,
    height: int,
    fps: int,
    duration: float,
    kenburns_path: KenburnsPath = burns_path,
    workdir: Path | None = None,
):
    """The montage plan for a ``kenburns``, ``clips`` or trimmed/play-once ``video`` background.

    ``None`` for every kind that needs none (``none``, ``colour``, ``image``, a plain
    looping ``video``). The plan is canvas-independent (windows are normalised), so
    ``width`` and ``height`` are accepted only to keep one call shape with
    :func:`materialize`. ``workdir`` is where a play-once video's held frame goes; it is
    required only for that one case. Files named by the background are probed here, and
    refused if they are not a picture or a video.
    """
    plan, _, _ = _plan_with_record(
        background,
        base=base,
        fps=fps,
        duration=duration,
        kenburns_path=kenburns_path,
        workdir=workdir,
    )
    return plan


def _plan_with_record(
    background: Mapping[str, Any],
    *,
    base: Path | None,
    fps: int,
    duration: float,
    kenburns_path: KenburnsPath,
    workdir: Path | None,
):
    """``(plan, credits, notes)``; ``plan`` is ``None`` for kinds that need none."""
    kind = background.get("kind", "none")
    # up, never down: a background a frame short of the song is looped by the burn,
    # and its first frame flashes at the very end
    n_total = int(math.ceil(duration * fps - 1e-9))
    if kind == "kenburns":
        return _kenburns_plan(background, base, fps, duration, n_total, kenburns_path)
    if kind == "clips":
        return _clips_plan(background, base, fps, duration, n_total)
    if kind == "video" and _needs_plan(background):
        return _video_plan(background, base, fps, duration, n_total, workdir)
    return None, (), ()


def _needs_plan(bg: Mapping[str, Any]) -> bool:
    return not (bg.get("loop", True) and "in" not in bg and "out" not in bg)


def _kenburns_plan(bg, base, fps, duration, n_total, kenburns_path):
    refs = bg["refs"]
    spi = float(bg.get("seconds_per_image", KENBURNS_SECONDS_PER_IMAGE))
    zoom = float(bg.get("zoom_max", KENBURNS_ZOOM_MAX))
    path = bg.get("path") or {}
    style = path.get("style", KENBURNS_STYLE)
    seed = int(path.get("seed", KENBURNS_SEED))
    pool = _Pool()
    sources = []
    for ref in refs:
        src = pool.add(_resolve(ref, base))
        if not src.still:
            raise ValueError(
                f"kenburns takes pictures; {src.path.name!r} is a video "
                "(use a 'video' or 'clips' background)"
            )
        sources.append(src)
    panel_frames = max(1, int(round(spi * fps)))
    notes: list[str] = []
    cameras: dict[int, Camera] = {}

    def item(k: int) -> _Item:
        if k not in cameras:
            cameras[k], note = kenburns_path(k + 1, style=style, seed=seed, zoom=zoom)
            if note and note not in notes:
                notes.append(note)
        return _Item(
            src=sources[k % len(sources)],
            source_in=0.0,
            frames=panel_frames,
            bounded=False,
            camera=cameras[k],
        )

    placed = _sequence(item, n_total, int(round(KENBURNS_CROSSFADE_S * fps)))
    return _to_plan(placed, pool, fps=fps, duration=duration), (), tuple(notes)


def _clips_plan(bg, base, fps, duration, n_total):
    pool = _Pool()
    entries = []
    for c in bg["clips"]:
        src = pool.add(_resolve(c["ref"], base))
        start, end = _span(c.get("in"), c.get("out"), src)
        entries.append((c, src, start, end))

    def item(k: int) -> _Item:
        c, src, start, end = entries[k % len(entries)]
        frames = max(1, int(round((end - start) * fps)))
        if src.still:
            return _Item(
                src=src,
                source_in=0.0,
                frames=frames,
                bounded=False,
                motion=STILL_CLIP_MOTION,
                amplitude=STILL_CLIP_AMPLITUDE,
                ref=c["ref"],
            )
        return _Item(
            src=src, source_in=start, frames=frames, bounded=True, ref=c["ref"]
        )

    placed = _sequence(item, n_total, int(round(CLIPS_CROSSFADE_S * fps)))
    credits = _credits(bg["clips"], entries, placed, fps)
    return _to_plan(placed, pool, fps=fps, duration=duration), credits, ()


def _credits(clips, entries, placed, fps) -> tuple[dict, ...]:
    """One dict per distinct ref: its credit fields plus the source seconds used."""
    by_ref: dict[str, dict] = {}
    for c, *_ in entries:
        by_ref.setdefault(c["ref"], dict(c.get("credit") or {}))
    spans: dict[str, list[list[float]]] = {}
    for p in placed:
        it = p.item
        if it.bounded:  # the blends read half a transition either side of the slot
            lo = it.source_in
            hi = it.source_in + (p.n_in // 2 + p.length + p.n_out // 2) / fps
        else:
            lo, hi = 0.0, p.length / fps
        spans.setdefault(it.ref, []).append([lo, hi])
    out = []
    for ref, credit in by_ref.items():
        merged: list[list[float]] = []
        for lo, hi in sorted(spans.get(ref, [])):
            if merged and lo <= merged[-1][1] + 1e-9:
                merged[-1][1] = max(merged[-1][1], hi)
            else:
                merged.append([lo, hi])
        credit["used_s"] = [
            [round(lo, CREDIT_DECIMALS), round(hi, CREDIT_DECIMALS)]
            for lo, hi in merged
        ]
        out.append(credit)
    return tuple(out)


def _video_plan(bg, base, fps, duration, n_total, workdir):
    pool = _Pool()
    src = pool.add(_resolve(bg["ref"], base))
    if src.still:
        raise ValueError(f"background video {src.path.name!r} is a picture")
    start, end = _span(bg.get("in"), bg.get("out"), src)
    frames = max(1, int(round((end - start) * fps)))
    clip = _Item(src=src, source_in=start, frames=frames, bounded=True)
    if bg.get("loop", True):
        placed = _sequence(lambda k: clip, n_total, 0)
    else:
        placed = _sequence(
            lambda k: clip if k == 0 else _hold_item(pool, src, end, workdir, fps),
            n_total,
            0,
        )
    return _to_plan(placed, pool, fps=fps, duration=duration), (), ()


def _hold_item(pool: _Pool, src: _Source, at_s: float, workdir, fps: int) -> _Item:
    """The frame at ``at_s`` of ``src`` (or its last), held as a still."""
    from muvid.visualize.ffmpeg import run_ffmpeg

    if workdir is None:
        raise ValueError("a play-once video holds its last frame: pass workdir")
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    png = workdir / f"hold-{src.path.stem}.png"
    seek = max(0.0, min(at_s, src.duration or at_s) - HOLD_BEFORE_END_S)
    run_ffmpeg(["-ss", f"{seek:.3f}", "-i", str(src.path), "-frames:v", "1", str(png)])
    held = pool.add(png)
    # long enough that the sequencer never needs a second slot: it is truncated to fit
    return _Item(src=held, source_in=0.0, frames=10**9, bounded=False)


# --------------------------------------------------------------------------
# the front door
# --------------------------------------------------------------------------


def materialize(
    background: Mapping[str, Any],
    *,
    base: Path | None,
    width: int,
    height: int,
    fps: int,
    duration: float,
    audio: Path | str,
    workdir: Path,
    kenburns_path: KenburnsPath = burns_path,
) -> Materialized:
    """What the burn takes for ``background``, rendered into ``workdir`` when it must be.

    ``none`` is black, ``colour`` its colour (no file). ``image`` and a plain looping
    ``video`` are the file itself (probed first). ``kenburns``, ``clips`` and a trimmed
    or play-once ``video`` are rendered to ``workdir/background.mp4`` as a montage plan
    over ``audio`` (``duration`` long, at ``width`` x ``height`` and ``fps``).

    Raises:
        ValueError: a ``source`` background (a request: resolve it first with
            :func:`muvid.backgrounds.resolve_background`), an unknown kind, a ref that
            cannot be resolved here, or a file that is not a picture or a video.
    """
    kind = background.get("kind", "none")
    scrim = background.get("scrim")
    if kind == "none":
        return Materialized(colour=NONE_COLOUR)
    if kind == "colour":
        return Materialized(colour=background["colour"])
    if kind == "source":
        raise ValueError(
            "a source background is a request, not media: resolve it first with "
            "muvid.backgrounds.resolve_background"
        )
    if kind not in ("image", "video", "kenburns", "clips"):
        raise ValueError(f"unknown background kind {kind!r}")
    if kind == "image" or (kind == "video" and not _needs_plan(background)):
        path = _resolve(background["ref"], base)
        from muvid.lyricvid.render_ass import probe_background

        probe_background(path)
        return Materialized(file=path, scrim=scrim)

    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    plan, credits, notes = _plan_with_record(
        background,
        base=base,
        fps=fps,
        duration=duration,
        kenburns_path=kenburns_path,
        workdir=workdir,
    )
    from muvid.montage.render import Canvas, render_plan

    output = workdir / "background.mp4"
    render_plan(
        plan,
        canvas=Canvas(width=width, height=height, fps=fps),
        audio=audio,
        output=output,
        workdir=workdir / "background-parts",
    )
    return Materialized(file=output, scrim=scrim, credits=credits, notes=notes)
