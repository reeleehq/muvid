"""Assemble validated cuts into a music video, in BOUNDED memory.

The previous shape — one ffmpeg ``-filter_complex`` pass with one input per cut — held a
decoder context and inter-filter queues for EVERY cut at once, so peak RSS grew roughly
linearly with cut count: a real 30-cut weighted edit needed >2.3 GB and was OOM-killed on
the 3.7 GB production box, while 15 cuts only just fit (muvid#21/#24). Score-driven edits
routinely produce 30-70 cuts, so that shape caps exactly the edits the scoring layer
exists to make.

Now three bounded stages, memory O(1) in cut count:

1. **One intermediate per PART** — a single-input ffmpeg run per cut (input-side ``-ss``,
   so a late cut no longer decodes the whole head of its clip), scaled+padded onto the
   fixed canvas at a constant ``fps``. A gap entry (``clip_path == ""`` — a span of the
   song with no footage) renders as black from a ``color`` source, which is what makes
   partial-coverage edits renderable at all — or, by ``gap_fill``, as a freeze of the
   shot beside it or the song's visualizer (:mod:`muvid.footage.gap_fill`), which turns
   the gap into an ordinary one-decoder cut before planning. Each intermediate is cut to an EXACT frame
   count derived from the shared song-time grid (``round(end*fps) - round(start*fps)``);
   sub-frame cuts (0 grid frames) are dropped, an exhausted source clones its last frame
   up to the count (``tpad``), and a cut whose source yields no frames at all falls back
   to black — so total frames equals ``round(song_duration*fps)`` by construction,
   whatever the cut count, source rates, or a clip whose audio outlives its video.

   A boundary carrying a :class:`~muvid.footage.edl.Transition` contributes a fourth
   kind of part: a **two-input** ``xfade``, sitting between the two solos it blends,
   each of which is correspondingly shortened (see :func:`_part_plan`). TWO is the
   number that matters — the bounded-memory guarantee is O(1) in CUT count, and a
   constant number of decoders per invocation keeps it. Reaching for one filtergraph
   over all parts is exactly how the OOM below comes back. The counts still telescope:
   the ``pre``/``post`` terms cancel against the transition length, so the total is
   ``round(song_duration*fps)`` with or without transitions.
2. **Concat by stream copy** (concat demuxer) — no re-encode, no filtergraph.
3. **Mux the clean song** in the same final pass. When the master already IS the delivery
   contract (aac, 48 kHz stereo), it is still re-encoded, always: a copied AAC master
   plays its priming (22 ms late) under the contract's "no edit list" rule (muvid#383).
   The song is encoded to the contract (aac 192k, 48 kHz stereo — verify_video's audio check
   must be a property of the renderer, not of which song the user brought: muvid#24 B3),
   with the encoder's priming trimmed so the song stays on its picture (muvid#379).

ffmpeg auto-applies each clip's rotation metadata on decode (default ``-autorotate 1``),
so a display-matrix portrait clip lands upright and pillarboxed, never stretched.

A cut may also carry a **look** — a compiled ``looks`` filter fragment
(:mod:`muvid.footage.look`) spliced into the per-part chain by :func:`_part_filter`.
It is the federation seam and it is deliberately the cheapest possible one: a ``-vf``
fragment adds no ``-i``, so it cannot move the invariant above. That is enforced rather
than trusted, and by an ALLOWLIST rather than by refusals —
:func:`~muvid.footage.edl._validate_look` accepts only the filters
:data:`~muvid.footage.edl.LOOK_FILTERS` names, and refuses a fragment that names a
container input, that is more than one linear chain, or that is not lexically closed.
The allowlist is what closes ``movie=``/``amovie=`` (a second container opened from
*inside* the fragment, which is the invariant leaving by the back door) and, because
``assemble_music_video`` is a live per-caller MCP tool whose ``edl`` argument is
free-form, the filters that write the host's disk (``metadata=…:file=``,
``deshake=filename=``, ``sendcmd``, ``signature``). The allowlist is a
vocabulary and bounds no PARAMETER, so the frame size a look asks for is bounded
separately against the delivery canvas (muvid#75) — ``scale=8000:8000`` peaks at
328 MB from a 64x48 source against 19 MB for a look that stays at canvas size,
and ``pad``/``zoompan`` reach the same magnitude. **Nor is a size bound a bound on
the OPTIONS that set one**: ``pad``'s ``aspect`` and ``scale``'s
``force_original_aspect_ratio`` both move the frame while declaring no dimension
a bound can read, and on the production canvas both are larger than the case the
size bound refuses (590 MB and 941 MB against 403 MB). So the four filters that
can change the output geometry are allowlisted per OPTION and per positional
slot — see :data:`~muvid.footage.edl._LOOK_GEOMETRY_FILTERS`.

A cut whose look is **time-varying** — a punch-in, a pan, a photo's Ken Burns move,
anything reading the filter clock — keeps ONE clock across the parts its
transitions split it into (muvid#376). Each part is an invocation whose timeline
starts at 0, so the move used to start again at every blend (muvid#73 only warned);
now such a part is fed from the cut's first on-screen frame, runs the look over
that whole run and is trimmed to its window afterwards (:func:`_part_filter`'s
``trim``), so muvid never rewrites the fragment. The EDL says which kind a look is
(:attr:`~muvid.footage.edl.EdlEntry.look_time_varying`) because the fragment is a
bare string muvid did not author.

**:func:`_part_plan`'s findings go to two places**, and the second half
was missing until now: a :class:`AssemblyWarning` on stderr, *and* the ``on_note``
sink the caller's reply is built from. ``assemble_music_video`` is a live
per-caller MCP tool and its caller has no stderr, so a warning that reached only
stderr was a hitch the caller was billed for and never told about — the silent
no-op this module refuses everywhere else. See :func:`_emit`.

Deliberately NOT moviepy (its ``write_videofile`` runs in-process and would escape the
``$MUVID_FFMPEG_TIMEOUT_S`` worker guard). Every stage runs through
:func:`muvid.visualize.ffmpeg.run_ffmpeg`; note the guard is **per invocation** now, so a
render's wall-clock bound is ``(parts + 1) * MUVID_FFMPEG_TIMEOUT_S`` — the env var bounds
a hang, not the total render. Parts equal cuts for an untransitioned edit and approach
``2 * cuts`` when every boundary is transitioned.
"""

from __future__ import annotations

import shutil
import tempfile
import warnings
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Sequence

from muvid.footage.colour import (
    DELIVERY_COLOR_RANGE,
    DELIVERY_COLOR_SPACE,
    DELIVERY_TAG,
    DEFAULT_TONE_MAP,
    ToneMap,
    can_tonemap,
    read_source_colour,
    tonemap_chain,
)
from muvid.footage.edl import TRANSITION_SPLIT, AssemblyCut, HeldFrame, look_may_resize
from muvid.footage.gap_fill import (
    GapFiller,
    fill_gap_cuts,
    resolve_gap_fill,
)
from muvid.footage.luts import bind_look_luts

#: Default output frame rate for the assembled video.
DEFAULT_FPS = 30
#: Default canvas (16:9 1080p) when the caller/genre gives none.
DEFAULT_CANVAS = (1920, 1080)


def _even(n: int) -> int:
    return n - (n % 2)  # H.264/yuv420p needs even dimensions


def _frame_counts(cuts: Sequence[AssemblyCut], fps: int) -> list[int]:
    """Exact frames per cut on the shared song-time grid — drift-proof by construction.

    Quantizing each cut's *boundaries* (not its duration) to the frame grid means the
    counts telescope: their sum is ``round(last_end*fps) - round(first_start*fps)``
    regardless of how many cuts there are. A cut that rounds to ZERO grid frames (the
    EDL's 1 ms span floor is finer than a frame) gets count 0 and is skipped by the
    renderer — flooring it at 1 would add a frame per tiny cut, and 500 hostile 1 ms
    spans would push everything after them ~15 s late. Dropping keeps the sum exact.
    """
    return [round(c.song_end * fps) - round(c.song_start * fps) for c in cuts]


@dataclass(frozen=True)
class _Part:
    """One bounded ffmpeg invocation: exactly one output file, one frame count.

    ``solo`` is the historical shape — one decoder, one cut. ``xfade`` is the only
    two-decoder part, and TWO is the number that matters: the bounded-memory
    guarantee muvid#21/#24 bought is O(1) in CUT count, and a constant number of
    inputs per invocation keeps it. Reaching for one filtergraph over all parts is
    how the OOM comes back.
    """

    kind: str  # "solo" | "xfade"
    cut: AssemblyCut  # for an xfade, the INCOMING cut
    n_frames: int
    clip_in: float
    prev: AssemblyCut | None = None  # xfade only: the outgoing cut
    prev_in: float = 0.0  # xfade only
    curve: str = "fade"
    #: Frames of THIS cut already on screen before this part's first frame, when the
    #: cut runs on the filter clock (:func:`_runs_on_clock`); ``0`` otherwise. The
    #: part is rendered from the cut's first on-screen frame through its look and
    #: trimmed by this many frames, so the look's clock runs on across the parts
    #: instead of restarting in each (muvid#376). See :func:`_part_filter`.
    look_from: int = 0
    prev_look_from: int = 0  # xfade only: the same, for the outgoing cut


class AssemblyWarning(RuntimeWarning):
    """A render-plan finding the caller should see — not an error, not silence.

    A ``RuntimeWarning`` subclass, so every existing ``pytest.warns(RuntimeWarning)``
    and every stderr reader keeps working. It exists so the *reply* half can pick
    these out: ``warnings.warn`` reaches a developer's stderr and nothing else, and
    :func:`~muvid.mcp.footage_tools.assemble_music_video` is a live per-caller MCP
    tool whose caller has no stderr. A warning the caller cannot see is the silent
    no-op this module refuses everywhere else — so :func:`assemble_music_video`
    takes an ``on_note`` sink and the tool returns what it collects.

    A distinct class rather than a stderr filter or a ``catch_warnings`` block:
    ``catch_warnings`` mutates process-global state and the connector serves
    concurrent callers, so one render could swallow or steal another's warnings.
    """


def _emit(message: str, note=None, *, stacklevel: int = 4) -> None:
    """Raise an :class:`AssemblyWarning` AND hand it to the reply sink.

    Both, never either: the warning is what a developer sees on stderr and what
    ``pytest.warns`` catches, and ``note`` is the only thing a remote MCP caller
    can ever see. Dropping the warning would break every existing stderr reader;
    dropping the note is the muvid#73 half that shipped unnoticed — the finding
    landed in the server process and the caller got an ``ok`` render with the
    hitch in it.
    """
    warnings.warn(message, AssemblyWarning, stacklevel=stacklevel)
    if note is not None:
        note(message)


def _runs_on_clock(cut: AssemblyCut) -> bool:
    """Whether this cut's picture depends on how long the cut has been on screen.

    Two things read the filter clock (or a frame counter, which is the same thing
    here): a look the EDL DECLARES time-varying
    (:attr:`~muvid.footage.edl.EdlEntry.look_time_varying` — a punch-in, a pan, a
    photo's Ken Burns move), and a MOVING crop window (``crop_end``, whose ramp
    :func:`_crop_filter` writes in ``t``). A cut split across parts — a blend in, a
    solo, a blend out — must run either one continuously through all of them, or
    the move snaps back to its start at every blend (muvid#73, muvid#376).

    A static look and a fixed crop return ``False``, and so does a moving look the
    caller did not declare: muvid cannot tell a punch from a grade by reading the
    fragment (that is why the flag exists). For those the parts render exactly as
    they always did.
    """
    if cut.look and cut.look_time_varying:
        return True
    c, e = cut.crop, cut.crop_end
    return (
        c is not None
        and e is not None
        and (abs(e.x - c.x) >= 1e-9 or abs(e.y - c.y) >= 1e-9)
    )


def _part_plan(
    cuts: Sequence[AssemblyCut], fps: int, note=None, *, quiet: bool = False
) -> list[_Part]:
    """The ordered ffmpeg jobs for these cuts. Pure — no encoding, no I/O.

    **Per CUT, never per boundary.** The per-boundary reading is the tempting one
    and it is wrong: for A->B->C with a transition at each boundary it emits
    ``solo(A) xfade solo(B)`` for the first and ``solo(B) xfade solo(C)`` for the
    second, so B's solo appears twice — measured at 240 frames for a 180-frame
    song. Each cut owns exactly one solo part, shortened at the head by its OWN
    incoming transition and at the tail by its SUCCESSOR's.

    The counts still telescope, which is the property the whole assembler rests
    on. Cut *i* contributes ``d_i + (n_i - post_i - pre_{i+1})``, and summing over
    all cuts the ``pre``/``post`` terms cancel against ``d = pre + post``, leaving
    ``sum(n_i) = round(song_duration*fps)`` exactly as before. Verified end to end
    on a three-cut chain: parts ``[54, 12, 48, 12, 54]``, concat by stream copy,
    180 frames for a 6.000000 s song.

    Preconditions, both raising ``ValueError`` BEFORE any encoding: no transition
    on cut 0 (there is nothing to blend from, and ``cuts[-1]`` would wrap), and
    every transition fits at this fps. :func:`~muvid.footage.edl.validate_edl` gates the fit in SONG time
    with a 1 ms tolerance and cannot know the render rate, so a span within a frame
    of the limit can still fail here.

    **A cut that runs on the clock keeps ONE clock across its parts** (muvid#376).
    A cut split by its transitions into a blend in, a solo and a blend out is three
    invocations, and each one's filter timeline starts at 0 — so a moving look (a
    photo's Ken Burns move, a punch-in) used to start its move again at every blend
    and the picture snapped back to its unzoomed framing on the blend's first frame
    (muvid#73 warned about it; in a photo montage cut with fades it was every cut).
    Each part of such a cut now carries ``look_from``: how many frames of the cut
    were on screen before the part's first frame, counted from the cut's FIRST
    on-screen frame (the start of its incoming blend, else its song start). The
    part is rendered from that first frame through the look and trimmed afterwards
    (:func:`_part_filter`), so the look sees one continuous run and muvid never
    rewrites the fragment. For a photo the extra frames are a looped still and cost
    nothing; for a video they are decoded again, which is the price of the move
    being right and is paid only by cuts :func:`_runs_on_clock` names. Every other
    part keeps ``look_from == 0`` and renders byte for byte as before.

    It also WARNS, in the same "never a silent no-op" posture, about a transition
    that rounds to zero frames at this rate. Only here is the fps known at all.

    ``note`` is the reply sink — a ``str -> None`` callable that receives the same
    text. It exists because ``warnings.warn`` reaches a developer's stderr and
    stops there: the only production caller of this finding is a remote MCP caller
    who has no stderr, so before it, an ``ok`` render came back with the hitch in it
    and no way to know. See :func:`_emit`. ``quiet`` re-plans without repeating
    findings already reported (the assembler plans once before filling gaps, once after).
    """
    counts = _frame_counts(cuts, fps)

    def _n_transition(i: int) -> int:
        t = cuts[i].transition
        if t is None:
            return 0
        n = round(t.duration_s * fps)
        if n == 0 and not quiet:
            # Never a silent no-op: a transition that rounds away at this rate is a
            # direction that did nothing, which is the muvid#44 failure shape.
            _emit(
                f"cut {i}: a {t.duration_s:.3f}s transition rounds to zero frames at "
                f"{fps} fps and renders as a hard cut.",
                note,
                stacklevel=4,
            )
        return n

    n_trans = [_n_transition(i) for i in range(len(cuts))]
    on_clock = [_runs_on_clock(c) for c in cuts]
    # Frames each cut is on screen BEFORE its song start: the head of its own
    # incoming blend. A cut's look clock starts there (see the docstring).
    head = [round(n * TRANSITION_SPLIT) for n in n_trans]
    parts: list[_Part] = []
    for i, (cut, n) in enumerate(zip(cuts, counts)):
        d = n_trans[i]
        pre = round(d * TRANSITION_SPLIT)
        post = d - pre
        tail = round(n_trans[i + 1] * TRANSITION_SPLIT) if i + 1 < len(cuts) else 0
        if d:
            if i == 0:
                # `cuts[i - 1]` would wrap to the LAST cut of the song and add
                # `pre` uncancelled frames, so the telescoping identity below would
                # quietly stop holding. `validate_edl` rejects this, but it is
                # another module's gate and `_part_plan` takes AssemblyCuts
                # directly — the module already raises before encoding for a
                # transition that does not fit, so this gets the same treatment.
                raise ValueError(
                    "cut 0 carries a transition but nothing precedes it; a "
                    "transition annotates an entry's entrance."
                )
            prev = cuts[i - 1]
            parts.append(
                _Part(
                    kind="xfade",
                    cut=cut,
                    n_frames=d,
                    # Seek the INCOMING clip `pre` frames BEFORE its span starts
                    # (frames of OUTPUT: at speed `rate` each is `rate / fps` s of
                    # source)...
                    clip_in=cut.clip_in - pre / fps * cut.rate,
                    prev=prev,
                    # ...and the OUTGOING clip to the same instant, which is `pre`
                    # frames before ITS span ends. Both inputs therefore start at
                    # the window's first frame, which is why the filter's
                    # `offset=0` is right and no arithmetic is duplicated between
                    # the seek and the filter.
                    prev_in=prev.clip_in + (prev.duration - pre / fps) * prev.rate,
                    curve=cut.transition.curve,
                    # The incoming cut's first on-screen frame IS this window's
                    # first frame, so its clock already starts here. The outgoing
                    # cut has been on screen for its own head, its whole span, less
                    # the `pre` frames of it this blend replaces.
                    prev_look_from=(
                        head[i - 1] + counts[i - 1] - pre if on_clock[i - 1] else 0
                    ),
                )
            )
        solo = n - post - tail
        if solo < 0:
            raise ValueError(
                f"cut {i} is {n} frames at {fps} fps, but its transitions claim "
                f"{post + tail} of them ({post} at the head, {tail} at the tail). "
                "Shorten a transition or lengthen the cut."
            )
        if solo:
            parts.append(
                _Part(
                    kind="solo",
                    cut=cut,
                    n_frames=solo,
                    # Advanced past the frames the incoming transition already
                    # showed. Without this the solo REPLAYS them and then runs
                    # post/fps behind the song for the rest of the cut.
                    clip_in=cut.clip_in + post / fps * cut.rate,
                    # The incoming blend showed this cut's first `d` frames.
                    look_from=d if on_clock[i] else 0,
                )
            )
    return parts


def _crop_filter(cut: "AssemblyCut") -> str:
    """Compile a cut's normalised crop window into a ``crop`` filter, or ``""``.

    Normalised fractions only become pixels once the source dimensions are known,
    and the only thing that knows them is ffmpeg — hence ``iw``/``ih`` rather than
    arithmetic here. Emitting nothing when there is no crop is what keeps every
    pre-crop EDL byte-identical through this path.

    A moving window is a linear ramp in the filter's own ``t``, clamped at both
    ends so the last frame lands exactly on ``crop_end`` rather than overshooting
    by the one spare frame ``_render_part`` decodes. ``setpts=PTS-STARTPTS`` is
    prepended ONLY in the moving case, because ``t`` must start at 0 for the ramp
    to mean anything and adding it unconditionally would change a path that works.

    ``crop`` is the right filter HERE because the window never changes size —
    not because ``zoompan`` is unusable. What ``crop`` cannot do is vary ``w``/``h``:
    those two expressions are evaluated ONCE, at configure time, when ``t`` is NAN.
    Both of that root cause's symptoms are real, and the quiet one is the dangerous
    one — ``w='iw*0.5*(1+t)'`` refuses to configure ("Error when evaluating the
    expression" / "Failed to configure input pad"), while ``w='iw*(0.5+0.2*min(t/2,1))'``
    exits 0 and renders a plausible video frozen at ONE size (measured: 224 px for
    every frame of a window that was meant to run 160 -> 224).

    ``zoompan`` CAN vary size, and the note that used to sit here was wrong about
    why it was passed over. Measured on ffmpeg 8.1: ``t`` really is undefined in
    ``zoompan``, but the filter is not time-blind — ``in_time``/``it`` work, as do
    the counters ``on``/``in``. Nor does it inherently duplicate frames: that is
    entirely its default ``d=90`` (20 input frames -> 1800 out), and ``d=1`` is
    exactly 1:1. So a resizing window is a ``zoompan`` job; a pan at constant size
    is this one, and ``crop`` expresses it with one expression per axis.

    That ``zoompan`` job now has a home: :func:`muvid.footage.look.punch_in` rides
    in the cut's ``look`` rather than in its ``crop``, which is why this function
    is still only ever asked for a pan.
    """
    c = cut.crop
    if c is None:
        return ""
    w = f"iw*{c.w:.6f}"
    h = f"ih*{c.h:.6f}"
    e = cut.crop_end
    if e is None or (abs(e.x - c.x) < 1e-9 and abs(e.y - c.y) < 1e-9):
        return f"crop=w='{w}':h='{h}':x='iw*{c.x:.6f}':y='ih*{c.y:.6f}'"
    T = max(cut.duration, 1e-6)
    prog = f"min(max(t/{T:.6f},0),1)"
    x = f"iw*({c.x:.6f}+({e.x - c.x:.6f})*{prog})"
    y = f"ih*({c.y:.6f}+({e.y - c.y:.6f})*{prog})"
    return f"setpts=PTS-STARTPTS,crop=w='{w}':h='{h}':x='{x}':y='{y}'"


def _part_filter(
    cut: "AssemblyCut",
    *,
    w: int,
    h: int,
    fps: int,
    tail: str = "",
    look_from: int = 0,
) -> str:
    """THE per-cut filter chain. ONE implementation, used by BOTH render sites.

    This template used to be written out twice — once in :func:`_render_part` and
    once inside :func:`_render_transition`'s ``_norm`` — and the two copies are
    the two sides of a blended boundary. Anything that lands on one and not the
    other is a **visible seam**: the A side and the B side of a cut disagree
    exactly where the blend puts them on top of each other. Two copies stayed in
    agreement while the chain was fixed; a per-cut ``look`` is the first thing
    that varies, so the copies became one function rather than a comment asking
    the next reader to keep them equal.

    The order is the contract:

    ``[retime,] [crop,] scale [, tonemap], pad, setsar, fps, tpad [, look [, conform]]
    [, trim], setparams [, tail]``

    ``trim`` (``look_from`` frames, then ``setpts`` back to 0) is there only for a part
    that does not start at its cut's first on-screen frame and whose cut runs on the
    clock (:func:`_runs_on_clock`): the caller feeds the source from that first frame,
    the crop ramp and the look run over the whole run, and the frames an earlier part
    already showed are dropped AFTER them (muvid#376). It counts frames, not seconds,
    because ``fps`` has put every frame on the grid by then, and it sits after the look
    and before the tag and ``tail`` so neither the look nor ``xfade`` sees a timeline
    that does not start at 0.

    ``conform`` (:func:`_canvas_conform`) follows a look that can change the frame size
    (:func:`~muvid.footage.edl.look_may_resize`), so every part reaches the encoder and
    the stream-copy concat at the canvas size (muvid#244).

    ``retime`` is a cut's speed (``setpts=(PTS-STARTPTS)/rate``) and it comes BEFORE
    ``fps``, so ``fps`` picks frames on the retimed clock. (Measured on ffmpeg 9.0: the
    other order happens to be rescued by the mp4 muxer's constant-rate frame dropping
    — this order does not depend on that.) What does break silently is reading only
    ``duration`` seconds of source: ``tpad`` clones the last frame to fill the count,
    so the part has exactly the right number of frames and freezes. That is why the
    guard test (``test_footage_rate.py``) reads the SOURCE MOMENT of the last frame,
    not the frame count.

    The look is spliced **after** the normalisation and **before** ``tail``, and
    both halves of that are load-bearing:

    - *After* ``scale``/``pad``/``fps``, the look sees a frame whose geometry is
      exactly the canvas and whose rate is exactly the delivery rate — so a
      time-varying look (``muvid.footage.look.punch_in``'s ``zoompan``) can be
      given exact numbers instead of per-clip probes, and a look's normalised
      window means a fraction of the canvas rather than a fraction of whichever
      source happens to be under it. It is also the last pixel stage, which is
      where ``looks``' own ordering rule wants a quantiser.
    - *Before* ``tail`` (``format=yuv420p`` on the transition path), because
      ``xfade`` needs its two sides in one pixel format and that is the tail's
      whole job.

    ``tail`` is the only difference between the two sites, and it is a parameter
    rather than a second string.

    ``scale`` also converts to the delivery colour (:mod:`muvid.footage.colour`,
    muvid#195) — from ``cut.source_colour.in_matrix`` when the source's own tag cannot
    be trusted. An HDR source (``cut.source_tonemap``) is instead fitted at its own
    colour and then tone-mapped at canvas size
    (:func:`~muvid.footage.colour.tonemap_chain`, its missing tags filled first,
    muvid#201) — and ``setparams`` (:data:`~muvid.footage.colour.DELIVERY_TAG`) says so on the
    frame the ENCODER gets: after the look, because a look can drop the frame's
    colour tags (ffmpeg 6.1's ``zoompan`` — a punch-in — left a part untagged that
    its look-less twin was not; ``looks``' own steps convert with explicit
    matrices, so they do not depend on the tag).

    The conversion is this ``scale``, not the encoder options, although on ffmpeg
    8.0.1 the options alone do the same (that build negotiates ``-colorspace`` /
    ``-color_range`` through the filtergraph and inserts the conversion itself;
    measured on 7.0.2, it does not). The ``scale`` is what makes the builds agree.

    With no crop and no look this returns exactly the pinned bytes —
    ``tests/test_edl_look.py`` pins the ``look``-absent chain character for
    character, so changing it is a deliberate two-place edit (the last one was the
    colour conversion of muvid#195).
    """
    crop = _crop_filter(cut)
    rate = getattr(cut, "rate", 1.0)
    colour = getattr(cut, "source_colour", None)
    held = (getattr(cut, "held", None) or HeldFrame()) if rate == 0.0 else None
    speed = held.rate if held else rate
    retime = f"setpts=(PTS-STARTPTS)/{speed:.6f}," if speed != 1.0 else ""
    clone, stop = "tpad=stop=-1:stop_mode=clone", ""
    # the shot's own look runs over the shot, then stops (muvid#449); one declared
    # moving on the held cut itself is a filler's, and runs over the freeze (muvid#487)
    if held and held.after_look and not (cut.look and cut.look_time_varying):
        # `fps` again: `zoompan` leaves the rate unset, and `tpad`/`xfade` need one
        clone, stop = _held_clone(held), f",{_held_pick(held)},fps={fps},{clone}"
    elif held:
        retime += f"fps={fps},{_held_clone(held)},{_held_pick(held)},"
    fit = f"scale={w}:{h}:force_original_aspect_ratio=decrease"
    tone_map = getattr(cut, "source_tonemap", None)
    if tone_map:
        # HDR: fit at the source's own colour, then tone-map at canvas size (muvid#201),
        # by the render's curve (muvid#215)
        fill = colour.hdr_fill if colour else ()
        # zscale refuses an odd width or height on 4:2:0 ("image dimensions must be
        # divisible by subsampling factor"): a landscape clip cover-cropped to portrait
        # fits at 1080x1921, and the part rendered no frame at all. Even sizes only.
        convert = (
            f"{fit}:force_divisible_by=2,{tonemap_chain(fill, tone_map=tone_map)},"
        )
    else:
        in_matrix = colour.in_matrix if colour else None
        convert = (
            f"{fit}"
            f"{f':in_color_matrix={in_matrix}' if in_matrix else ''}"
            f":out_color_matrix={DELIVERY_COLOR_SPACE}:out_range={DELIVERY_COLOR_RANGE},"
        )
    return (
        f"{retime}"
        f"{crop + ',' if crop else ''}"
        f"{convert}"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps},"
        f"{clone}"
        f"{',' + cut.look if cut.look else ''}"
        f"{',' + _canvas_conform(w, h) if cut.look and look_may_resize(cut.look) else ''}"
        f"{stop}"
        f"{f',trim=start_frame={look_from},setpts=PTS-STARTPTS' if look_from else ''}"
        f",{DELIVERY_TAG}"
        f"{tail}"
    )


def _canvas_conform(w: int, h: int) -> str:
    """Fit a look's output back onto the ``w`` x ``h`` canvas, letterboxed (muvid#244).

    A look may end at another size — on purpose (``stylize(fill, target=...)``,
    ``zoompan``'s hd720 default) or not (an expression ``crop``). Nothing scaled after
    the look, so the ENCODER got that frame: ``scale=7680:4320`` alone encoded 8K at
    2.9 GB peak (347 MB conformed; the look's own links cost 186 MB). And the parts are
    joined by stream copy, which needs every part at the canvas size anyway. On a frame
    already at canvas size ``scale`` and ``pad`` pass it through, so a look that returns
    to the canvas renders byte for byte as before (``tests/test_look_conform.py``).
    """
    return (
        f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1"
    )


def _video_codec_args(crf: int, preset: str) -> list[str]:
    """The encode every part shares, tagged :data:`DELIVERY_COLOR_SPACE` /
    :data:`DELIVERY_COLOR_RANGE` — identical tags on every part are also what lets
    the concat stage stream-copy them into one consistently tagged video. The
    options repeat :data:`DELIVERY_TAG` for a build that reads the codec context
    rather than the frames."""
    return [
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-colorspace",
        DELIVERY_COLOR_SPACE,
        "-color_primaries",
        DELIVERY_COLOR_SPACE,
        "-color_trc",
        DELIVERY_COLOR_SPACE,
        "-color_range",
        DELIVERY_COLOR_RANGE,
        "-crf",
        str(crf),
        "-preset",
        preset,
    ]


#: Source files read as a still picture, held for the cut — mirrors
#: :data:`muvid.footage.service.STILL_SUFFIXES` (kept here so the assembler needs no
#: service import).
_STILL_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff")


def _is_still(path: str) -> bool:
    return Path(path).suffix.lower() in _STILL_SUFFIXES


def _held_clone(held: HeldFrame) -> str:
    """The clone pad before :func:`_held_pick`: it makes a clip that ends early give its
    last frame, as it does under the moving cut. Bounded, because ``trim`` does not stop
    an endless input (muvid#443)."""
    return f"tpad=stop={held.index + 1}:stop_mode=clone"


def _held_pick(held: HeldFrame) -> str:
    """Keep the one frame a held cut freezes (``rate == 0``,
    :mod:`muvid.footage.gap_fill`) of the shot replayed on its own retiming and frame
    grid; the chain's endless ``tpad`` then holds it for the part."""
    return (
        f"trim=start_frame={held.index}:end_frame={held.index + 1},setpts=PTS-STARTPTS"
    )


#: A held cut that several parts show (its solo and the blends beside it) and that reads
#: more than this many seconds of source is read ONCE into a one-frame file (muvid#449):
#: a shorter read costs less than the extra encode.
SHARED_HOLD_MIN_READ_S = 1.0


def _freeze_shared_holds(
    cuts: Sequence[AssemblyCut],
    plan: Sequence[_Part],
    workdir: Path,
    *,
    w: int,
    h: int,
    fps: int,
    checkpoint=lambda where: None,
) -> list[AssemblyCut]:
    """``cuts`` with each held cut that ``plan`` decodes more than once, over a long
    read, reading its frame from a file instead (:data:`SHARED_HOLD_MIN_READ_S`).

    The file is one lossless frame (FFV1) as the part chain leaves it, its look and the
    delivery's pixel format included: what is left of the chain passes it through, and
    an HDR frame is tone-mapped with its source's own metadata. Kept in the source's
    format, or before its look, it would reach yuv420p by another route than the shot
    beside it, and the freeze would show as a change of colour. A cut that MOVES over
    its freeze (a filler's own look, declared time-varying) is left as it is, and so
    is one whose frame cannot be read, for :func:`_render_first_usable` to report."""
    from muvid.visualize.ffmpeg import run_ffmpeg

    out = []
    for i, cut in enumerate(cuts):
        held = (cut.held or HeldFrame()) if cut.rate == 0.0 and cut.clip_path else None
        shown_by = sum(
            1 for p in plan if p.n_frames and (p.cut is cut or p.prev is cut)
        )
        if (
            held is None
            or shown_by < 2
            or held.source_s <= SHARED_HOLD_MIN_READ_S
            or _runs_on_clock(cut)
        ):
            out.append(cut)
            continue
        checkpoint(f"before reading the held frame of cut {i}")
        frame = workdir / f"held{i:04d}.mkv"
        chain = _part_filter(cut, w=w, h=h, fps=fps, tail=",format=yuv420p")
        run_ffmpeg(
            _source_input(str(cut.clip_path), cut.clip_in, held.source_s, fps=fps)
            + ["-vf", chain, "-frames:v", "1"]
            + ["-an", "-c:v", "ffv1", str(frame)]
        )
        if not frame.exists() or not _has_video_frames(frame):
            out.append(cut)
            continue
        out.append(
            replace(
                cut,
                clip_path=str(frame),
                clip_in=0.0,
                held=HeldFrame(),
                crop=None,
                crop_end=None,
                source_colour=None,
                source_tonemap=None,
                look=None,
            )
        )
    return out


def _read_window(cut: AssemblyCut, start: float, seconds: float) -> tuple[float, float]:
    """``(in-point, seconds)`` of source a part reads: unchanged for a moving cut, and
    for a held cut the read of the shot whose frame it freezes."""
    if cut.rate:
        return start, seconds
    held = getattr(cut, "held", None) or HeldFrame()
    return start, held.source_s


def _source_input(path: str, clip_in: float, seconds: float, *, fps: int) -> list:
    """The ``-i`` arguments for one cut's source: an input-side seek into a video, or a
    still looped at the render rate for ``seconds`` (a picture has no time to seek)."""
    if _is_still(path):
        return [
            "-loop",
            "1",
            "-framerate",
            str(fps),
            "-t",
            f"{seconds:.6f}",
            "-i",
            path,
        ]
    return ["-ss", f"{clip_in:.6f}", "-t", f"{seconds:.6f}", "-i", path]


def _tonemap_hint() -> str:
    """What to do about an ffmpeg that cannot tone-map: the capable one already on this
    machine, if there is one, and the seam that points muvid at it (muvid#380)."""
    from muvid.footage.colour import TONEMAP_FILTERS
    from muvid.visualize.ffmpeg import FFMPEG_ENV_VAR, find_ffmpeg_with

    found = find_ffmpeg_with(*TONEMAP_FILTERS)
    if found:
        return f" — an ffmpeg that can is at {found}; set {FFMPEG_ENV_VAR}={found}"
    return f" — point {FFMPEG_ENV_VAR} at an ffmpeg with {'/'.join(TONEMAP_FILTERS)}"


def _with_source_colour(
    cuts: Sequence[AssemblyCut],
    note=None,
    *,
    tone_map: ToneMap = DEFAULT_TONE_MAP,
) -> list[AssemblyCut]:
    """``cuts`` with each source's colour read once
    (:func:`~muvid.footage.colour.read_source_colour`, one ``ffprobe`` per source, not
    per cut): the matrix to convert FROM where the source's tag cannot be trusted, and
    for an HDR source the ``tone_map`` it is brought to SDR by (muvid#201, #215). A
    build that cannot tone-map delivers an HDR clip washed out, and says so per clip."""
    seen: "dict[str, str]" = {}  # path -> clip id, first cut that shows it
    for cut in cuts:
        if cut.clip_path and cut.clip_path not in seen:
            seen[cut.clip_path] = cut.clip_id
    colours = {path: read_source_colour(path) for path in seen}
    tonemap = any(c.hdr_transfer for c in colours.values()) and can_tonemap()
    for path, colour in colours.items():
        if colour.hdr_transfer and not tonemap:
            _emit(
                f"clip {seen[path]!r} is HDR ({colour.hdr_transfer}) and this ffmpeg "
                "has no zscale/tonemap, so it is delivered as SDR "
                f"{DELIVERY_COLOR_SPACE} without tone mapping and will look washed out"
                + _tonemap_hint(),
                note,
            )

    def coloured(c: AssemblyCut) -> AssemblyCut:
        colour = colours.get(c.clip_path)
        if colour is None:
            return c
        return replace(
            c,
            source_colour=colour,
            source_tonemap=tone_map if colour.hdr_transfer and tonemap else None,
        )

    return [coloured(c) for c in cuts]


def _render_part(
    cut: AssemblyCut,
    part: Path,
    *,
    w: int,
    h: int,
    fps: int,
    n_frames: int,
    crf: int,
    preset: str,
    look_from: int = 0,
) -> None:
    """Render ONE cut (footage or gap) to an intermediate — the single-decoder stage.

    ``look_from`` frames are read BEFORE ``cut.clip_in`` and trimmed after the look, so
    a cut that runs on the clock keeps the clock it had in the previous part
    (:func:`_part_filter`, muvid#376). ``0`` is the historical part, unchanged. One
    consequence, on purpose: a rewound part whose window lies past its clip's last
    video frame finds earlier frames to clone (``tpad``) where an unrewound one finds
    none and falls back to black, so a moving cut holds its last frame instead."""
    from muvid.visualize.ffmpeg import run_ffmpeg

    # tpad at the tail: -frames:v alone is a CAP, not a guarantee — a clip whose audio
    # outlives its video (alignment durations come from the AUDIO length) legitimately
    # validates a span past the last video frame, and without tpad that part comes up
    # short, silently desyncing every later cut. Cloning the last frame makes the frame
    # count exact whenever the source yields at least one frame.
    vf = _part_filter(cut, w=w, h=h, fps=fps, look_from=look_from)
    if cut.clip_path:
        # Input-side seek: lands on the keyframe before clip_in and decodes forward to
        # it, so a cut 3 minutes into a clip does not decode 3 minutes of video. One
        # spare frame of input beyond the target; -frames:v is the exact cap. At speed
        # `rate` the span consumes `duration * rate` s of source.
        rate = getattr(cut, "rate", 1.0)
        args = _source_input(
            str(cut.clip_path),
            *_read_window(
                cut,
                _rewound(cut.clip_in, look_from, fps=fps, rate=rate),
                (cut.duration + (look_from + 1.0) / fps) * rate,
            ),
            fps=fps,
        ) + ["-vf", vf]
    else:  # a gap entry: no footage for this span — fill black on the same grid
        vf = f"setsar=1,fps={fps},{DELIVERY_TAG}"
        args = [
            "-f",
            "lavfi",
            "-i",
            f"color=black:size={w}x{h}:rate={fps}:duration={cut.duration + 1.0 / fps:.6f}",
            "-vf",
            vf,
        ]
    args += [
        "-frames:v",
        str(n_frames),
        "-an",
        *_video_codec_args(crf, preset),
        str(part),
    ]
    run_ffmpeg(args)


def _rewound(clip_in: float, look_from: int, *, fps: int, rate: float) -> float:
    """The source in-point ``look_from`` output frames before ``clip_in`` (muvid#376).

    Clamped at 0: the rewound point of an outgoing cut is computed from its frame
    counts, which can sit a sub-frame before a source's first frame."""
    if not look_from:
        return clip_in
    return max(clip_in - look_from / fps * rate, 0.0)


def _xfade_input(
    cut: AssemblyCut, clip_in: float, n_frames: int, *, w, h, fps, look_from: int = 0
):
    """One decoder for the transition stage — a real clip, or a gap's black source.

    A gap side is always satisfiable: its ``color`` source is synthetic and
    re-parameterizable per invocation, so it can supply the blend window however far
    it reaches. That is why :func:`~muvid.footage.edl.validate_edl`'s coverage rule
    skips gap sides — not because anything at HEAD is unbounded.
    """
    if cut.clip_path:
        rate = getattr(cut, "rate", 1.0)
        return _source_input(
            str(cut.clip_path),
            *_read_window(
                cut,
                _rewound(clip_in, look_from, fps=fps, rate=rate),
                (look_from + n_frames + 1) / fps * rate,
            ),
            fps=fps,
        )
    return [
        "-f",
        "lavfi",
        "-i",
        f"color=black:size={w}x{h}:rate={fps}:duration={(n_frames + 1) / fps:.6f}",
    ]


def _render_transition(part, out: Path, *, w, h, fps, crf: int, preset: str) -> None:
    """Render one blended boundary — the only two-decoder stage.

    Both inputs are already seeked to the window's first frame, so ``offset=0`` is
    correct and ``-frames:v`` is the exact cap.

    **What the blend actually looks like, stated precisely rather than called
    seamless.** With ``duration = n/fps`` the filter's progress runs ``0, 1/n, ...,
    (n-1)/n`` across the emitted frames, so across the whole boundary — last solo-A
    frame, ``n`` blended frames, first solo-B frame — the ramp is ``0, 0, 1/n, ...,
    (n-1)/n, 1``: uniform, monotone, with one duplicated endpoint on the A side.
    Measured on a 12-frame fade: SSIM to a pure-A render of the same window falls
    0.9895 -> 0.4533 while SSIM to pure-B rises 0.4206 -> 0.9580, both strictly
    monotone. The endpoints approach but do not equal the neighbouring solo parts,
    which is why the guard asserts MONOTONICITY and not endpoint identity.
    """
    from muvid.visualize.ffmpeg import run_ffmpeg

    # Per-input, not one shared string: the two sides of a boundary are different
    # cuts and may carry different crops. A single `norm` would silently apply the
    # A-side framing to the B-side — the blend would still render, at the wrong
    # framing, which is exactly the kind of failure nothing downstream can see.
    #
    # Each side also keeps its own cut's clock (`look_from`, muvid#376): the outgoing
    # side of a photo's Ken Burns move is read from the photo's first on-screen frame
    # and trimmed, so the blend's first frame is the solo's next frame, not frame 0.
    #
    # A side whose look moves also gets ``fps`` back in its tail: ``zoompan`` (every
    # moving camera path) leaves the stream's frame rate unset (1/0) on video input, and
    # ``xfade`` refuses to configure without a constant rate, so a dissolve between two
    # moving shots rendered nothing at all. Other sides keep their pinned chain.
    def _norm(cut, look_from: int) -> str:
        moving = cut.look and getattr(cut, "look_time_varying", False)
        tail = f",fps={fps},format=yuv420p" if moving else ",format=yuv420p"
        return _part_filter(cut, w=w, h=h, fps=fps, tail=tail, look_from=look_from)

    n = part.n_frames
    prev_from, cut_from = part.prev_look_from, part.look_from
    run_ffmpeg(
        [
            *_xfade_input(
                part.prev, part.prev_in, n, w=w, h=h, fps=fps, look_from=prev_from
            ),
            *_xfade_input(
                part.cut, part.clip_in, n, w=w, h=h, fps=fps, look_from=cut_from
            ),
            "-filter_complex",
            f"[0:v]{_norm(part.prev, prev_from)}[a];[1:v]{_norm(part.cut, cut_from)}[b];"
            f"[a][b]xfade=transition={part.curve}:duration={n / fps:.6f}:offset=0[v]",
            "-map",
            "[v]",
            "-frames:v",
            str(n),
            "-an",
            *_video_codec_args(crf, preset),
            str(out),
        ]
    )


def _render_first_usable(candidates, part: Path, *, note=None, **render_kwargs) -> None:
    """Render the first candidate that actually yields frames; black if none does.

    A candidate is a ``(cut, look_from)`` pair — the cut at the part's in-point and
    the clock offset its look must keep (:func:`_part_filter`, muvid#376), so a side
    that carries a blend alone still moves on from where its solo left off.

    ONE implementation, used by both part kinds, and that is the point. The
    per-cut and the transition-fallback paths were doing the same three things —
    render, check the part really has a video stream, degrade — and only the
    first got it right. The transition path re-rendered from ``p.cut``
    *unconditionally* and then never re-checked, so when the incoming side was the
    one that had failed it produced a **streamless** part: the concat demuxer
    swallows it in silence and ffmpeg exits 0, so the delivered video came up short
    by exactly the transition length with no error anywhere. Measured: 168 frames
    against a 180-frame song.

    Two rules follow, and they are why this is a loop rather than a preference:

    - **Verify every attempt.** ``-frames:v`` is a cap, not a guarantee — a clip
      whose audio outlives its video (alignment durations come from the AUDIO
      length, so this shape is normal and documented) legitimately validates a span
      past its last video frame and can yield nothing at all.
    - **Try the other side before giving up on picture.** The fallback exists
      *because* one side failed; preferring a fixed side ignores which. Black is the
      last resort, not the second option — a 0.4 s black flash where the surviving
      clip could have carried the boundary is a visible defect, not a graceful one.
    """
    for cut, look_from in candidates:
        if not cut.clip_path:
            continue
        _render_part(cut, part, look_from=look_from, **render_kwargs)
        if not part.exists() or _has_video_frames(part):
            # A part that does not exist at all is a DIFFERENT failure — ffmpeg
            # did not write one — and degrading it to black here would cost a
            # second invocation per cut, breaking the one-ffmpeg-per-part bound
            # that muvid#24's OOM fix is pinned by
            # (`test_assemble_runs_one_bounded_ffmpeg_per_cut`). This function
            # answers exactly one question: "the file is there, but is anything
            # IN it?"
            return
        part.unlink(missing_ok=True)
    held = [c for c, _ in candidates if c.clip_path and c.rate == 0.0]
    if held:  # a gap the caller asked to fill: going black is a finding, not silence
        c = held[0]
        at = c.held or HeldFrame()  # clip_in is where the replayed shot starts
        _emit(
            f"gap [{c.song_start:.3f}, {c.song_end:.3f}] s: the held frame of clip "
            f"{c.clip_id!r} at {c.clip_in + at.index / render_kwargs['fps'] * at.rate:.3f}"
            " s could not be read, so it renders black.",
            note,
        )
    _render_part(
        replace(candidates[0][0], clip_path="", clip_in=0.0), part, **render_kwargs
    )


#: A render starting less than this far into the song is a whole-song render: the
#: master is read from its first sample (and may be stream-copied).
_HEAD_TRIM_MIN_S = 1e-3


def _audio_args(
    song_path: str,
    *,
    fade_out_s: float = 0.0,
    total_s: float = 0.0,
    song_start: float = 0.0,
) -> list[str]:
    """Encode the master to the delivery contract, always (aac 192k, 48 kHz, stereo).

    The master is never stream-copied, even when it already is aac/48000/2ch (muvid#383):
    an AAC master carries its own 1024 priming samples and an edit list that skips them,
    and a copy into a file muxed with ``-use_editlist 0`` (the delivery contract,
    muvid#24 B3) drops that edit list, so the song plays 22 ms late. Sync is what a viewer
    notices; the bit-identical master (muvid#21 item 5) is not visible, and costs one
    generation of AAC loss. A tail fade (``fade_out_s`` over the last seconds of a
    ``total_s`` render) and a render that starts after the song does (``song_start``)
    are filters on the same path.

    **Every encode is put back on the picture** (muvid#379). The AAC encoder primes
    1024 samples and the delivery contract writes no edit list, so a player plays
    them and the song landed 21.3 ms late. :func:`~muvid.footage.sound.aac_priming_filter`
    trims them off the input, LAST, so the fade's ``st`` is still read on the delivered
    timeline.

    **The head is cut by ``atrim`` on decoded samples, never by an input ``-ss``**: on
    an AAC master ffmpeg 9.0.1's input seek is off by its own priming — measured
    21.7 ms EARLY on a 44.1 kHz master, 1.7 ms on a 48 kHz one — which used to cancel
    the encode's lateness by accident and would surface as an early song once the
    lateness is fixed. Decoding the head of a song is cheap; a seek that depends on
    the codec is not exact.
    """
    from muvid.footage.sound import aac_priming_filter

    encode = ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
    trimmed = song_start >= _HEAD_TRIM_MIN_S
    fading = fade_out_s > 0 and total_s > 0
    links = []
    if trimmed:
        links.append(f"atrim=start={song_start:.6f},asetpts=PTS-STARTPTS")
    if fading:
        fade = min(fade_out_s, total_s)
        links.append(f"afade=t=out:st={max(0.0, total_s - fade):.6f}:d={fade:.6f}")
    links.append(aac_priming_filter())
    return ["-af", ",".join(links), *encode]


def _has_video_frames(part: Path) -> bool:
    """Whether a rendered part actually carries a video stream.

    ffmpeg exits 0 even when an input-side ``-ss`` lands wholly past the source's last
    video frame — the result is a streamless few-hundred-byte mp4 the concat demuxer
    silently swallows, shortening the video and desyncing every later cut. This is the
    check that turns that silence into the black-gap fallback.
    """
    from muvid.visualize.ffmpeg import probe

    try:
        streams = probe(part).get("streams", [])
    except Exception:  # noqa: BLE001 — unreadable part: treat as frameless, fall back
        return False
    return any(s.get("codec_type") == "video" for s in streams)


def assemble_music_video(
    cuts: Sequence[AssemblyCut],
    song_path: str,
    out_path: str,
    *,
    canvas: tuple[int, int] = DEFAULT_CANVAS,
    fps: int = DEFAULT_FPS,
    crf: int = 20,
    preset: str = "veryfast",
    on_note=None,
    fade_out_s: float = 0.0,
    should_cancel=None,
    tone_map: ToneMap = DEFAULT_TONE_MAP,
    gap_fill: "str | GapFiller" = "black",
) -> Path:
    """Render ``cuts`` (a validated, contiguous, gap-filled EDL) into ``out_path``.

    Bounded stages: one single-input ffmpeg run per cut (gaps render black unless
    ``gap_fill`` says otherwise), a stream-copy
    concat, and a final mux of the clean song for ``[cuts[0].song_start,
    cuts[-1].song_end]`` — which, for EDLs produced by ``fill_gaps``, is the whole song.
    Returns ``out_path``.

    Args:
        on_note: optional ``str -> None`` sink for the render-plan findings
            :func:`_part_plan` raises (a transition that rounds to zero frames).
            They are ALWAYS
            raised as :class:`AssemblyWarning` as well; this is the additional
            path, and the only one a remote caller can see. ``assemble_music_video``
            is a live per-caller MCP tool, so a finding that reaches only the
            server's stderr is a hitch the caller is billed for and never told
            about. A callback rather than a changed return type, because the
            return type is a public contract and because ``catch_warnings``
            mutates process-global state that concurrent renders would share.
        fade_out_s: fade the song out over this many seconds at the END of the
            render. For an edit that stops before the song does (a trimmed
            ``span``), so the music does not stop dead mid-bar; ``0`` (the default)
            keeps the master untouched — and, for an aac/48k/2ch master, stream-copied
            bit for bit. A fade re-encodes the audio (a filter cannot run on a copy).
        should_cancel: a zero-argument callable polled before every part and before the
            mux; when it returns True the render stops there (its parts are removed)
            and :class:`~muvid.footage.errors.FootageCancelled` is raised — so a
            cancelled render ends within one cut's encode rather than minutes later.
        tone_map: how an HDR (HLG/PQ) source is brought to the SDR delivery — a
            :class:`~muvid.footage.colour.ToneMap` (curve, its parameter, the HDR
            luminance that becomes SDR white). The default is the measured choice of
            muvid#201; an SDR source never reads it.
        gap_fill: what a gap entry (a span with no footage) shows — ``"black"`` (the
            default), ``"hold"`` (a freeze of the neighbouring shot), ``"visualizer"``
            (the song's audio-reactive picture), or any
            :data:`~muvid.footage.gap_fill.GapFiller` callable. Only the picture: the
            song plays across a gap whatever fills it. See :mod:`muvid.footage.gap_fill`.
    """
    from muvid.visualize.ffmpeg import require_ffmpeg, require_filter, run_ffmpeg

    if not cuts:
        raise ValueError("no cuts to assemble")
    if not isinstance(tone_map, ToneMap):  # before any probe or encode (#215 review)
        raise TypeError(f"tone_map must be a ToneMap, got {tone_map!r}")
    gap_fill = resolve_gap_fill(gap_fill)  # an unknown name fails before any encode
    require_ffmpeg("ffmpeg")
    require_ffmpeg("ffprobe")
    # A look names its LUT; the file is found and checked HERE, where the encode is,
    # and before any part is on disk (muvid#252). Raises LutError (a ValueError).
    cuts = [replace(c, look=bind_look_luts(c.look)) if c.look else c for c in cuts]
    w, h = _even(canvas[0]), _even(canvas[1])
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    # A unique, per-call directory: a fixed name next to out_path would rmtree
    # whatever already lived there, and two concurrent renders into one directory
    # would interleave part files and delete each other's work.
    parts_dir = Path(tempfile.mkdtemp(dir=out.parent, prefix=".parts-"))
    try:

        def stop_if_asked(where: str) -> None:
            if should_cancel is not None and should_cancel():
                from muvid.footage.errors import FootageCancelled

                raise FootageCancelled(f"render stopped {where}")

        # Planned in full BEFORE any encoding, so a transition that does not fit at
        # this fps fails on cut 0 rather than after forty parts are on disk. Planned on
        # the UNFILLED cuts first: a filler keeps every span and blend, so the plan's
        # findings and refusals are the same, and a gap's visual is never encoded for
        # an edit that cannot render.
        _part_plan(cuts, fps, on_note)
        # Then gaps get their picture, so a filled gap is footage to everything below:
        # its source's colour is read, its blends plan, its part renders like any cut.
        filled = fill_gap_cuts(
            cuts,
            gap_fill,
            song_path=str(song_path),
            canvas=(w, h),
            fps=fps,
            workdir=parts_dir,
            crf=crf,
            preset=preset,
            checkpoint=stop_if_asked,
        )
        cuts = _with_source_colour(filled, on_note, tone_map=tone_map)
        plan = _part_plan(cuts, fps, quiet=True)  # its findings were reported above
        if any(p.kind == "xfade" for p in plan):
            require_filter("xfade", needed_for="EDL transitions")
            cuts = _freeze_shared_holds(
                cuts, plan, parts_dir, w=w, h=h, fps=fps, checkpoint=stop_if_asked
            )
            plan = _part_plan(cuts, fps, quiet=True)

        names = []
        for i, p in enumerate(plan):
            stop_if_asked(f"before part {i} of {len(plan)}")
            if p.n_frames == 0:  # a sub-frame cut owns no grid frame — _frame_counts
                continue
            name = f"part{i:04d}.mp4"
            part = parts_dir / name
            render_kwargs = dict(
                w=w,
                h=h,
                fps=fps,
                n_frames=p.n_frames,
                crf=crf,
                preset=preset,
            )
            if p.kind == "xfade":
                _render_transition(p, part, w=w, h=h, fps=fps, crf=crf, preset=preset)
                if part.exists() and not _has_video_frames(part):
                    # One side yielded nothing, so the blend is not renderable. The
                    # window still exists in song time — fill it from a side that CAN
                    # supply frames: a hard cut displaced by at most duration/2, with
                    # the frame count unchanged.
                    part.unlink()
                    _render_first_usable(
                        [
                            (replace(p.cut, clip_in=p.clip_in), p.look_from),
                            (replace(p.prev, clip_in=p.prev_in), p.prev_look_from),
                        ],
                        part,
                        note=on_note,
                        **render_kwargs,
                    )
            else:
                # `clip_in` is the PART's in-point, not the cut's: a cut whose head
                # was consumed by an incoming transition starts later in its clip.
                _render_first_usable(
                    [(replace(p.cut, clip_in=p.clip_in), p.look_from)],
                    part,
                    note=on_note,
                    **render_kwargs,
                )
            names.append(name)
        if not names:
            raise ValueError("no renderable cuts — every span rounds to zero frames")
        # Concat-demuxer entries resolve relative to the LIST file, and the names are
        # ours (partNNNN.mp4) — plain relative names, so the demuxer's default "safe"
        # mode is fine and no quoting/escaping surface exists here.
        stop_if_asked("before the final mux")
        concat_list = parts_dir / "parts.txt"
        concat_list.write_text("".join(f"file {n}\n" for n in names))
        song_start = cuts[0].song_start
        total = cuts[-1].song_end - song_start
        # The song is cut to the covered span by `_audio_args`' atrim, on decoded
        # samples (an input -ss on an AAC master is off by its priming, muvid#379).
        # For a fill_gaps EDL the span IS the whole song and -t admits every packet,
        # which admits every packet of the encoded song.
        song_input = ["-i", str(song_path)]
        run_ffmpeg(
            [
                "-f",
                "concat",
                "-i",
                str(concat_list),
                *song_input,
                "-map",
                "0:v",
                # :a:0, not :a — a multi-stream master would otherwise carry extra audio
                # tracks past the contract decision, which probes only the first.
                "-map",
                "1:a:0",
                "-t",
                f"{total:.6f}",
                "-c:v",
                "copy",
                *_audio_args(
                    song_path,
                    fade_out_s=fade_out_s,
                    total_s=total,
                    song_start=song_start,
                ),
                # Delivery contract (muvid#24 B3): no edit lists, moov up front.
                # Negative CTS offsets carry the parts' B-frame delay that an edit
                # list would have hidden; without them it became the video's start
                # time and every frame played 2 frames late (muvid#384).
                "-use_editlist",
                "0",
                "-movflags",
                "+faststart+negative_cts_offsets",
                str(out),
            ]
        )
    finally:
        shutil.rmtree(parts_dir, ignore_errors=True)
    return out
