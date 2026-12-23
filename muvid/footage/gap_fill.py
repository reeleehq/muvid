"""What a gap in an edit shows: the assembler's ``gap_fill`` seam.

A gap is a span of the song with no footage — an explicit gap entry
(:attr:`~muvid.footage.edl.EdlEntry.is_gap`, made by
:func:`~muvid.footage.edl.fill_gaps`), which reaches the assembler as an
:class:`~muvid.footage.edl.AssemblyCut` with ``clip_path == ""``. The SONG plays on
across it either way: the assembler muxes the master over the whole edit, so a filler
only ever chooses the PICTURE.

A filler is a strategy, ``GapContext -> AssemblyCut``: it receives one gap and its
neighbours and returns the cut to render in its place. Returning the gap itself keeps it
black; returning a cut with a source makes the gap render exactly like footage — the same
per-cut chain, the same frame grid, the same transitions at its boundaries — so nothing
downstream of this module knows a gap was filled. Built-ins, by name:

- ``"black"`` (the default) — the gap renders black, as it always has.
- ``"hold"`` — a freeze of the shot beside it: the previous shot's last frame, or the
  next shot's first frame for a gap at the head of the song — the frame the moving cut
  itself put on screen there. A held frame is a cut at speed ZERO (``rate=0``): every in-point the assembler derives is ``clip_in + k * rate``,
  so the frame stays put across any blend that splits the gap into parts.
- ``"visualizer"`` — the song's own audio-reactive picture over the gap
  (:mod:`muvid.visualize.visuals`, ``"cqt"`` unless told otherwise), rendered once per gap
  from the song alone, so the gap stays a one-decoder part.

    >>> sorted(list_gap_fills())
    ['black', 'hold', 'visualizer']

Anything else plugs in as a callable — :func:`functools.partial` of
:func:`visualizer_fill` with another ``visual``, or your own function.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Sequence

from muvid.footage.edl import TRANSITION_SPLIT, AssemblyCut, HeldFrame

#: A visualizer gap's song input is seeked this far before the window it draws, and
#: the rest is cut by ``atrim`` on decoded samples: the song is not decoded from 0 for
#: every gap, and the visual's analysis has some audio before its first frame.
VISUAL_PREROLL_S = 1.0

#: The visual :func:`visualizer_fill` draws when none is named: needs no cover image.
DEFAULT_GAP_VISUAL = "cqt"


@dataclass(frozen=True)
class GapContext:
    """One gap, what surrounds it, and what a filler may need to render its picture.

    Attributes:
        gap: The gap cut (``clip_path == ""``).
        prev: The cut before it, or ``None`` at the head of the edit.
        next: The cut after it, or ``None`` at the tail.
        index: The gap's position in the edit (stable, so a filler can name files by it).
        song_path: The song the edit is cut to.
        edit_span: ``(start, end)`` of the whole edit in song time.
        canvas: ``(width, height)`` of the delivery canvas.
        fps: The render frame rate.
        workdir: A per-render directory a filler may write intermediates into.
        crf: The intermediate encode's quality, as the assembler's parts use.
        preset: The intermediate encode's x264 preset.
    """

    gap: AssemblyCut
    prev: AssemblyCut | None
    next: AssemblyCut | None
    index: int
    song_path: str
    edit_span: tuple[float, float]
    canvas: tuple[int, int]
    fps: int
    workdir: Path
    crf: int
    preset: str

    @property
    def lead_s(self) -> float:
        """Seconds of picture a blend INTO the gap shows before the gap starts."""
        t = self.gap.transition
        return t.duration_s if t is not None else 0.0

    @property
    def trail_s(self) -> float:
        """Seconds of picture a blend OUT of the gap shows after the gap ends."""
        t = self.next.transition if self.next is not None else None
        return t.duration_s if t is not None else 0.0


#: A filler: one gap in, the cut to render in its place out. A filler that freezes a
#: frame itself (``rate=0``) with no ``held`` gets the first frame AT OR AFTER its
#: ``clip_in``, so ``clip_in`` must not be the source's very end.
GapFiller = Callable[[GapContext], AssemblyCut]

_GAP_FILLS: dict[str, GapFiller] = {}


def register_gap_fill(name: str) -> Callable[[GapFiller], GapFiller]:
    """Register a gap filler under ``name`` (the open-closed seam)."""

    def decorate(fn: GapFiller) -> GapFiller:
        _GAP_FILLS[name] = fn
        return fn

    return decorate


def list_gap_fills() -> list[str]:
    """The names of every registered gap filler."""
    return sorted(_GAP_FILLS)


def resolve_gap_fill(gap_fill: "str | GapFiller") -> GapFiller:
    """A filler from a registered name or a callable; a :class:`ValueError` otherwise.

    >>> resolve_gap_fill("black") is black_fill
    True
    >>> resolve_gap_fill("mauve")
    Traceback (most recent call last):
      ...
    ValueError: unknown gap_fill 'mauve'; registered: black, hold, visualizer (or pass a callable)
    """
    if callable(gap_fill):
        return gap_fill
    if gap_fill in _GAP_FILLS:
        return _GAP_FILLS[gap_fill]
    raise ValueError(
        f"unknown gap_fill {gap_fill!r}; registered: {', '.join(list_gap_fills())} "
        "(or pass a callable)"
    )


def fill_gap_cuts(
    cuts: Sequence[AssemblyCut],
    gap_fill: "str | GapFiller",
    *,
    song_path: str,
    canvas: tuple[int, int],
    fps: int,
    workdir: Path,
    crf: int,
    preset: str,
    checkpoint: "Callable[[str], None] | None" = None,
) -> list[AssemblyCut]:
    """``cuts`` with every gap replaced by what ``gap_fill`` returns for it.

    A gap that owns no frame on the render grid and carries no blend is left alone (it
    renders nothing). Neighbours are the ORIGINAL cuts, so a filler never holds a frame
    of another gap's filler. Song time is untouched: each returned cut spans exactly the
    gap it replaces. ``checkpoint(where)`` is called before each gap is filled (the
    assembler's cancel check: a filler may encode).
    """
    filler = resolve_gap_fill(gap_fill)
    if filler is black_fill:
        return list(cuts)
    span = (cuts[0].song_start, cuts[-1].song_end) if cuts else (0.0, 0.0)
    out = []
    for i, cut in enumerate(cuts):
        owns_frames = round(cut.song_end * fps) != round(cut.song_start * fps)
        if cut.clip_path or not (owns_frames or cut.transition is not None):
            out.append(cut)
            continue
        if checkpoint is not None:
            checkpoint(f"before filling gap {i}")
        ctx = GapContext(
            gap=cut,
            prev=cuts[i - 1] if i > 0 else None,
            next=cuts[i + 1] if i + 1 < len(cuts) else None,
            index=i,
            song_path=song_path,
            edit_span=span,
            canvas=canvas,
            fps=fps,
            workdir=workdir,
            crf=crf,
            preset=preset,
        )
        filled = filler(ctx)
        if not isinstance(filled, AssemblyCut):
            raise TypeError(
                f"gap_fill must return an AssemblyCut (the gap itself to leave it "
                f"black); for gap {i} it returned {filled!r}"
            )
        if (filled.song_start, filled.song_end) != (cut.song_start, cut.song_end):
            raise ValueError(
                f"gap_fill must keep a gap's span; gap {i} is "
                f"[{cut.song_start:.3f}, {cut.song_end:.3f}] s and the filler returned "
                f"[{filled.song_start:.3f}, {filled.song_end:.3f}] s"
            )
        out.append(filled)
    return out


# --------------------------------------------------------------------------
# Built-in fillers
# --------------------------------------------------------------------------


@register_gap_fill("black")
def black_fill(ctx: GapContext) -> AssemblyCut:
    """The gap as it is: the assembler renders a source-less cut black."""
    return ctx.gap


@register_gap_fill("hold")
def hold_fill(ctx: GapContext) -> AssemblyCut:
    """A freeze of the neighbouring shot: the previous one's last frame, else the next
    one's first frame; black when neither neighbour is footage.

    The held cut keeps the shot's source, colour, look and framing (its END window for a
    moving crop, so the freeze is the frame that was on screen) and the GAP's own span
    and incoming transition. A look declared time-varying is run over the shot again, on
    the clock it had there, and stopped at the held frame: the freeze keeps the framing
    the move had reached (muvid#449). When the held frame cannot be read (a clip whose
    audio outlives its video), the assembler's usual fallback renders the gap black and
    says so in its notes.
    """
    from muvid.footage.assemble import _is_still, _rewound

    gap, prev, nxt = ctx.gap, ctx.prev, ctx.next
    if prev is not None and prev.clip_path:
        shot = prev
        # its last output frame, on the render grid
        n = round(shot.song_end * ctx.fps) - round(shot.song_start * ctx.fps)
        index = max(n - 1, 0)
        crop = shot.crop_end or shot.crop
    elif nxt is not None and nxt.clip_path:
        shot = nxt
        index = 0
        crop = shot.crop
    else:
        return gap
    moves = bool(shot.look and shot.look_time_varying)
    # A moving look's clock starts with the shot's incoming blend, `lead` frames before
    # its song start (`assemble._part_plan`), so the replay starts there too.
    lead = 0
    if moves and shot.transition is not None:
        lead = round(round(shot.transition.duration_s * ctx.fps) * TRANSITION_SPLIT)
    if _is_still(shot.clip_path) and not moves:
        held = HeldFrame(source_s=1.0 / ctx.fps)  # every frame of a photo is the photo
    else:
        held = HeldFrame(
            index=index + lead,
            rate=shot.rate,
            # the shot's own read
            source_s=(shot.duration + (lead + 1.0) / ctx.fps) * shot.rate,
            after_look=moves,
        )
    return replace(
        shot,
        clip_in=_rewound(shot.clip_in, lead, fps=ctx.fps, rate=shot.rate),
        song_start=gap.song_start,
        song_end=gap.song_end,
        rate=0.0,  # a held frame is a cut at speed zero (see the module docstring)
        held=held,
        crop=crop,
        crop_end=None,
        look_time_varying=False,
        transition=gap.transition,
    )


def visualizer_fill(
    ctx: GapContext,
    *,
    visual: str = DEFAULT_GAP_VISUAL,
    image: "str | Path | None" = None,
    options: "dict | None" = None,
) -> AssemblyCut:
    """The song's own visualizer over the gap — ``visual`` is any
    :func:`~muvid.visualize.visuals.list_visuals` name or a visual callable.

    Rendered once per gap, from the song alone, as a silent intermediate in
    ``ctx.workdir`` that also covers the blends at the gap's two boundaries; the gap then
    becomes an ordinary cut over that file. The audio driving the picture is cut from
    the song by ``atrim`` on decoded samples, the way the assembler cuts the song it
    muxes, so the picture reacts to the music the viewer hears at that moment.
    ``image``/``options`` go to the visual (a cover for ``"still"``/``"ken_burns"``, knobs
    such as ``tint``).
    """
    from muvid.footage.assemble import _video_codec_args
    from muvid.visualize.ffmpeg import run_ffmpeg
    from muvid.visualize.visuals import VisualContext, resolve_visual

    gap, fps = ctx.gap, ctx.fps
    start = max(gap.song_start - ctx.lead_s, ctx.edit_span[0])
    end = min(gap.song_end + ctx.trail_s, ctx.edit_span[1])
    n_frames = max(round(end * fps) - round(start * fps), 1)
    out = Path(ctx.workdir) / f"gap{ctx.index:04d}-visual.mp4"
    vctx = VisualContext(
        audio=Path(ctx.song_path),
        image=Path(image) if image else None,
        duration=end - start,
        size=ctx.canvas,
        fps=fps,
        workdir=Path(ctx.workdir),
        options=dict(options or {}),
    )
    plan = resolve_visual(visual, vctx)
    if plan.still is not None:  # a static picture: the still path needs no render
        return replace(gap, clip_path=str(plan.still), clip_in=0.0)
    seek = max(start - VISUAL_PREROLL_S, 0.0)
    inputs = (["-ss", f"{seek:.6f}"] if seek else []) + ["-i", str(ctx.song_path)]
    for group in plan.inputs:
        inputs += [str(a) for a in group]
    chains = []
    if plan.uses_audio:
        chains.append(
            f"[0:a]atrim=start={start - seek:.6f}:end={end - seek:.6f},"
            "asetpts=PTS-STARTPTS[aviz]"
        )
    chains += list(plan.filters)
    chains.append(
        f"[{plan.video}]fps={fps},tpad=stop=-1:stop_mode=clone,"
        f"trim=end_frame={n_frames},format=yuv420p[vout]"
    )
    run_ffmpeg(
        [
            *inputs,
            "-filter_complex",
            ";".join(chains),
            "-map",
            "[vout]",
            "-frames:v",
            str(n_frames),
            "-an",
            *_video_codec_args(ctx.crf, ctx.preset),
            str(out),
        ]
    )
    return replace(gap, clip_path=str(out), clip_in=gap.song_start - start)


register_gap_fill("visualizer")(visualizer_fill)
