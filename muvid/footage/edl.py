"""EDL data types + the ``validate_edl`` single-source-of-truth gate.

An **EDL** (edit decision list) says which clip covers which span of the SONG timeline:
an ordered list of :class:`EdlEntry` ``{song_start, song_end, clip_id}``, where an empty/
null ``clip_id`` is an explicit **gap** (no footage — rendered as fill). A strategy or a
caller produces one; :func:`fill_gaps` pads it to the full song (head/tail/interior holes
become gap entries); :func:`validate_edl` is the ONE gate every path (explicit and
auto/strategy) passes before any cutting, and :func:`derive_cuts` centralizes the sign
convention (``clip_in = song_start - offset_s``) so no third-party strategy can desync the
result. Times are seconds (float).

The gate is a TRUST gate as well as a structural one: an alignment the aligner could
not vouch for (``FootageAlignment.reliable`` False) is refused here with
:class:`UnreliableAlignmentError` rather than quietly cut to, because a wrong offset
does not fail — it renders a video out of sync with the song (muvid#59).

That refusal is right when the CALLER named the clip, and used to be blunt on the auto
path, where one badly-aligned clip out of five failed an edit the other four could have
covered (muvid#88). The auto path now recovers in two steps that leave the single gate
alone: a strategy treats ``reliable`` as a **preference** (it ranks a vouched clip above
an unvouched one for the same span, and falls back to unvouched only where nothing else
covers it), and :func:`exclude_unvouched` sets those forced spans aside as reported
:class:`ExcludedSpan` records, gap-filled like any other hole. What reaches the gate is
therefore a smaller edit; the gate still refuses, with the same error, when the recovery
would leave no footage at all.

An entry may carry an optional :class:`Transition` — a blend IN from its predecessor
instead of a hard cut (muvid#34). It is an annotation on a boundary that already exists
implicitly, so spans stay one-per-song-span and nothing about reading an EDL changes.
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, NamedTuple, Sequence

from looks import fflex

if TYPE_CHECKING:  # pragma: no cover
    from muvid.footage.colour import ToneMap
    from muvid.footage.intervals import ClipInterval

#: Spans shorter than this (seconds) are treated as coincident / zero — guards float
#: noise. Public because a planner must agree with the gate on which two moments are
#: one: comparing at a finer tolerance, it can emit a span the gate calls zero
#: (muvid#210: a beat 60 us before a piece's end left a 60 us take-over).
COINCIDENT_S = 1e-3
_EPS = COINCIDENT_S
#: Cap on EDL entries (env-tunable), on BOTH the auto and the explicit-``edl`` paths. The
#: assembler runs one bounded ffmpeg per PART (memory O(1) in cut count), so this caps
#: total WORK — N encoder invocations on a shared box — not a single command's inputs.
#: It counts footage CUTS, and parts are no longer one-per-cut: a transitioned boundary
#: adds a part, so a fully-transitioned edit approaches ``2 * cuts`` invocations. The cap
#: stays on cuts deliberately — it is the number the caller wrote and can act on — but
#: read it as bounding work only to within that factor.
MAX_EDL_ENTRIES = int(os.environ.get("MUVID_FOOTAGE_MAX_EDL_ENTRIES", "500"))

#: How far past the song's end an entry may run and still be read as ending AT it
#: (seconds, env-tunable). A song's duration is a measurement, and measuring the same
#: song again moves it: re-setting an identical song re-measured 63.624 s as 63.620 s,
#: and a saved edit whose last cut ended at the old end was refused as "outside the
#: song" by 4 ms (muvid#388). Within this band an entry is SNAPPED to the song's end
#: (:func:`fit_to_song_end`), never refused; beyond it the refusal stands, because a
#: cut that far past the end was made against a different song. 50 ms is above any
#: re-measure seen and below a frame at 20 fps, so the snap is never visible.
SONG_END_TOLERANCE_S = float(
    os.environ.get("MUVID_FOOTAGE_SONG_END_TOLERANCE_S", "0.05")
)

#: How many times the delivery canvas a ``look`` may ask for, PER DIMENSION
#: (env-tunable). So the area bound is ``MAX_LOOK_SCALE ** 2`` — 16x the canvas.
#:
#: **Four, chosen against measurements rather than taste.** Three of them:
#:
#: - ``2`` is the standard supersample and would be the tempting answer, but it
#:   REFUSES a look muvid itself compiles: ``stylize(fill, target="1080x1080")``
#:   on a 640x360 canvas emits ``scale=1920:1080,crop=1080:1080:420:0``, which is
#:   exactly 3x linear. A bound that refuses the seam it protects is not a bound,
#:   it is an outage.
#: - ``3`` accepts that one *exactly on the boundary*, which is one rounding away
#:   from the same outage.
#: - ``4`` caps the worst case at 4x muvid's largest canvas — 7680x4320 — which
#:   measures **184.8 MB** peak RSS, against **327.6 MB** for the
#:   ``scale=8000:8000`` this closes and the ~2 GB ``scale=20000:20000``
#:   extrapolates to. (ffmpeg 9.0.1, three frames from a 64x48 source,
#:   ``/usr/bin/time -l``; the same harness reads 18.8 MB for ``scale=64:48`` and
#:   32.8 MB for ``scale=1920:1080``.)
#:
#: Bigger than the canvas is never useful — the delivered frame IS the canvas, so
#: anything past it is resampled straight back down — which is why a *small*
#: multiple is the whole of the legitimate range.
MAX_LOOK_SCALE = int(os.environ.get("MUVID_FOOTAGE_MAX_LOOK_SCALE", "4"))

#: How many filter links one look may carry. **Bounding the frame does not bound the
#: memory** — that is the half :data:`MAX_LOOK_SCALE` misses: thirty-two links of
#: ``scale=7680:4320`` on a 1920x1080 canvas measured 1648 MB, every one inside the
#: size cap. This total bounds the GRAPH; what bounds the memory is
#: :data:`MAX_LOOK_COST` below. muvid's own compilers emit 1 link for ``punch_in`` and at
#: most 7 for a ``stylize`` (the named look ``cartoon``).
MAX_LOOK_LINKS = int(os.environ.get("MUVID_FOOTAGE_MAX_LOOK_LINKS", "16"))

#: What each filter a look may use costs in memory (muvid#229): ``(family, frames)``.
#: ``frames`` is the frames the link allocates of its OUTPUT size, in YUV 4:2:0 frames;
#: ``family`` the pixel family it works in — ``rgb``, ``yuv`` or ``any`` — because
#: what costs memory at a large frame is mostly not a link: it is the conversion ffmpeg
#: inserts when consecutive links want different families.
#:
#: MEASURED, not classified by hand (ffmpeg 8.0.1, default threads, one link vs three
#: at 16x the canvas area, and each filter alternated with a known-RGB and a known-YUV
#: one; the side with no conversion cost is its family). The same-family colour
#: filters cost about nothing at any size; ``eq``/``boxblur``/``unsharp``/``scale``/
#: ``zoompan`` about one frame; ``vignette``/``gblur`` about three (float buffers);
#: ``bilateral`` sixteen — each set a little above the LARGER of what the builds this
#: fleet runs measure (CI's ffmpeg 6.x reads ``gblur`` a frame higher than 8.0.1). ``tests/data/ffmpeg_filter_costs.json`` records the
#: measurement and ``tests/test_edl_look_cost.py`` re-measures the binary in CI and
#: refuses a table that reads a filter cheaper than it is. ``lut3d`` needs a cube file
#: to measure; it is priced like ``scale`` until it is.
_LOOK_FILTER_COSTS: "dict[str, tuple[str, float]]" = {
    "null": ("any", 0.0),
    "setpts": ("any", 0.0),
    "crop": ("any", 0.0),
    "pad": ("any", 1.0),  # a growing pad allocates its larger frame
    "noise": ("any", 0.1),
    "vignette": ("any", 2.9),
    "gblur": ("any", 4.1),  # 2.9 on ffmpeg 8.0.1, 3.9 on CI's 6.x
    "scale": ("yuv", 1.2),
    "zoompan": ("yuv", 1.1),
    "eq": ("yuv", 1.0),
    "hue": ("yuv", 0.4),
    "lutyuv": ("yuv", 0.0),
    "boxblur": ("yuv", 1.0),
    "unsharp": ("yuv", 1.1),
    "bilateral": ("yuv", 16.5),
    "colorchannelmixer": ("rgb", 0.0),
    "colorlevels": ("rgb", 0.0),
    "colorbalance": ("rgb", 0.0),
    "lutrgb": ("rgb", 0.0),
    "lut3d": ("rgb", 1.2),
}
#: What one RGB<->YUV conversion costs, in frames of the size it converts: measured
#: 2.1-2.6 (it holds a frame of each side), rounded up. Measured in alternations that
#: ran in the wide format already (gbrp<->yuv444p after the first RGB link), so unlike
#: an allocation it is NOT scaled by :data:`_LOOK_WIDE_FACTOR` — doubling it priced a
#: 327 MB look at 166 and refused it (the #229 review measured the remaining gap at
#: about 30% on an alternation-heavy look, 1004 MB, well under the ceiling).
_LOOK_CONVERSION_FRAMES = 3.0
#: The family the frame a look is handed is in: the assembler's normalised YUV.
_LOOK_INPUT_FAMILY = "yuv"
#: How much more every allocation costs once the chain has been through an RGB link:
#: ffmpeg then stays in a three-byte format (``gbrp``, and ``yuv444p`` for a YUV link
#: after it) where the table's unit is 4:2:0's one and a half — measured, ``bilateral``
#: after ``colorchannelmixer`` holds twice its 4:2:0 working set (the #229 review:
#: priced as one, two such links measured 904 MB, 1.6 GB under libx264).
_LOOK_WIDE_FACTOR = 2.0
#: Filters whose working set is many frames AND depends on the format and planes it
#: is handed, so a flat price cannot bound them: at most one in a look, and at the
#: canvas size (the counts of muvid#199, kept for this one filter).
_LOOK_HEAVY_FILTERS = frozenset({"bilateral"})
MAX_LOOK_HEAVY_LINKS = 1

#: The memory a look may cost, in canvas-sized YUV frames (:func:`_look_cost`) — ONE
#: budget in place of the three counts of muvid#196/#199 (resizes, links holding a large
#: frame, heavy filters), which each answered one version of this question (#229).
#:
#: Calibrated against measurements (ffmpeg 8.0.1, a 1920x1080 canvas, peak RSS):
#:
#: =================================================================  ======  ========
#: look                                                               cost    peak RSS
#: =================================================================  ======  ========
#: the worst look the three caps kept (zoompan to 16x, vignette...)   ~121    649 MB
#: ``bilateral`` at 16x the canvas (the #199 review)                   ~284    940 MB
#: ``scale,pad`` to 16x + 7x (colorchannelmixer, eq) (muvid#199)       ~819   2527 MB
#: =================================================================  ======  ========
#:
#: 150 keeps the first with room and refuses the others. Encoding (libx264, the
#: assembler's shape), the worst of 230 looks a search found under it measured 1084 MB,
#: against 1034 for the worst look the three caps kept and 640 with no look: the budget
#: holds memory where the caps did. That look is measured in CI under a ceiling
#: (``test_the_worst_look_the_budget_keeps_...``). ``bilateral`` keeps its count
#: (:data:`MAX_LOOK_HEAVY_LINKS`): its working set follows the format, which no flat
#: price bounds.
MAX_LOOK_COST = float(os.environ.get("MUVID_FOOTAGE_MAX_LOOK_COST", "150"))

#: The canvas :func:`validate_edl` bounds a look against when its caller names
#: none: the element-wise maximum of ``workspace.CANVASES``, so the default is
#: the LOOSEST bound that is still a bound — never an absent one.
#:
#: A ``None`` default would have been the smaller diff and the wrong shape: it
#: makes "nobody threaded the canvas through" indistinguishable from "this look
#: is fine", which is the silent no-op this module refuses everywhere else. The
#: default only covers a direct caller of :func:`validate_edl`.
#:
#: **Every muvid path that can carry a caller's look passes the real canvas, and
#: that is asserted by an AST scan of the call sites** rather than by behaviour.
#: The distinction is load-bearing and an earlier version of this comment glossed
#: it: three of the five sites validate machine-generated entries from
#: ``select_edl``, which has no ``look``, so deleting ``canvas=`` from any of
#: them left the whole suite green — the claim was true of one site and prose
#: about the rest. The scan holds all five (it found the fifth, in
#: ``select_score``), and the one site that deliberately passes no canvas is
#: recorded with its reason plus a test of the premise that reason rests on. See
#: ``tests/test_edl_look_size_bound.py``. Pinned against
#: ``workspace.CANVASES`` by a test rather than imported from it, because
#: ``muvid.footage.edl`` is on the import-safe path and ``workspace`` is not on
#: it for free.
DFLT_LOOK_CANVAS = (1920, 1920)

#: Where a transition sits relative to the cut it is on: the fraction taken from
#: BEFORE the boundary. ``0.5`` is centred — each side supplies ``duration/2`` of
#: extra source, and the perceptual midpoint of the blend lands exactly on the
#: authored boundary.
#:
#: Not a tuning knob. A trailing transition (``1.0``) would need spare coverage on
#: only one side and is therefore satisfiable at more boundaries — but it puts the
#: perceived cut ``duration/2`` LATE on every transition, which is precisely what
#: the beat-snapped Viterbi selector in :mod:`muvid.footage.select_score` exists to
#: prevent. Centring is also the NLE convention ("centered on cut").
TRANSITION_SPLIT = 0.5

#: Shortest transition that is not a lie. Below roughly one frame the xfade emits
#: no blended frames at all and the "transition" is a hard cut wearing a label —
#: the same class of silent no-op as muvid#44's ``camera: {move: static}``, which
#: `an` refused precisely so it could not happen quietly. The renderer ALSO warns
#: if a transition rounds to zero frames at the actual render fps, which this
#: song-time floor cannot know.
MIN_TRANSITION_S = float(os.environ.get("MUVID_FOOTAGE_MIN_TRANSITION_S", "0.04"))

#: The transition curves muvid offers. A curated subset of ffmpeg's 58 ``xfade``
#: transitions, not all of them: this is a vocabulary we own and must keep working
#: across ffmpeg builds, and an unrecognised name is refused at
#: :func:`validate_edl` rather than discovered as an ffmpeg error three stages
#: later. Same posture as the ``an`` camera-move table — translate at the boundary,
#: never pass a name through and hope.
TRANSITION_CURVES = frozenset(
    {
        "fade",
        "fadeblack",
        "fadewhite",
        "dissolve",
        "wipeleft",
        "wiperight",
        "wipeup",
        "wipedown",
        "slideleft",
        "slideright",
        "slideup",
        "slidedown",
        "smoothleft",
        "smoothright",
        "circleopen",
        "circleclose",
    }
)


#: Below this, a whole-clip correlation coefficient does not vouch for its offset
#: (env ``MUVID_FOOTAGE_MIN_CONFIDENCE``). Calibrated for the clean-master-vs-phone
#: regime the connector actually sees, on the onset-envelope feature (muvid#15):
#: measured against a studio master, four provably-correct clips scored 0.173-0.603
#: while the one genuinely unrelated clip scored 0.021 — so 0.1 separates them ~2x/5x,
#: where the old 0.3 (a defensible number for the EASIER clip-to-clip regime) flagged
#: five of six correct alignments as suspect.
#:
#: **Read it as the weak instrument it is.** muvid#59 is the demonstration: on a
#: repetitive track the three wrong offsets scored 0.086, 0.121 and 0.086, so this
#: threshold catches two of the three and lets the third — 83 s wrong — through. A
#: coefficient cannot see the runner-up peak that makes it a coin flip; only
#: :data:`FootageAlignment.support` can. This is the fallback for an aligner that
#: reports no support, not the measure of record.
#:
#: **0.1 is kept, not re-derived, and that is a deliberate refusal to invent a number.**
#: The consensus estimator changed what the coefficient IS — a median over the winning
#: window group rather than one whole-clip argmax's score — so the muvid#15 calibration
#: no longer describes it, and 8 s of white noise that used to fall under 0.1 now scores
#: 0.102-0.139 across ten seeds. The obvious response is to raise the threshold past
#: that floor. **It does not work**, measured on clips of the muvid#59 master under the
#: 30 s vote boundary: worst CORRECT alignment 0.129, worst NOISE 0.139. The two
#: distributions overlap, so every threshold either admits noise or refuses correct
#: footage, and one picked to pass a noise-floor test would refuse real clips while
#: looking green. See :func:`vouches_for` for the rest of the evidence and muvid#91 for
#: the decision this leaves open.
MIN_CONFIDENCE = float(os.environ.get("MUVID_FOOTAGE_MIN_CONFIDENCE", "0.1"))

#: Support must EXCEED this for an offset to be vouched for (env
#: ``MUVID_FOOTAGE_MIN_SUPPORT``). Strictly greater, and the value is the meaning:
#: ``mixing`` grades a window 1.0 when its own argmax reached the offset and at most
#: ``BALLOT_VOTE_WEIGHT`` (0.5) when the offset was merely on its ballot, so **0.5 is
#: exactly the ceiling of ballot-only evidence** — at 0.5 nothing found the offset
#: unaided; above it, something did.
#:
#: **This nearly went to 0.25, and the measurement that stopped it is the one worth
#: keeping.** On the muvid#59 master — 24 correct alignments against six pure-noise
#: clips — ``margin > 0`` alone scored 24/24 and 0/6 where this threshold scores 18/24,
#: so dropping the floor and letting :data:`MIN_MARGIN` separate looked strictly better.
#: It is not. **Every wrong case in that set was pure NOISE; not one was an ALIAS** — a
#: bar-multiple repeat of the true offset — which is the case muvid#59 is actually made
#: of. Measured on a tiled fixture, clips of the same source at a true offset of 28.0 s:
#:
#: ========  ==========  =========  ==========  ==========
#: clip      offset      correct?   support     margin
#: ========  ==========  =========  ==========  ==========
#: 8 s       27.988      yes        0.572       +0.237
#: **10 s**  **35.974**  **NO**     **0.487**   **+0.115**
#: 12 s      27.990      yes        0.659       +0.217
#: **14 s**  **11.956**  **NO**     0.451       **-0.349**
#: 16 s      27.986      yes        0.722       +0.353
#: 20 s      27.990      yes        0.638       +0.197
#: ========  ==========  =========  ==========  ==========
#:
#: The 10 s clip lands on a repeat with BOTH numbers positive, so a 0.25 floor vouches
#: for an offset 7.97 s wrong that this one refuses. The 14 s repeat *is* caught by a
#: negative margin — margin catches some aliases and not others, which is worse than a
#: clean signal because it looks like one. Across both data sets:
#:
#: ================================  =============  ===========  ==================
#: gate                              real correct   real noise   synthetic REPEATS
#: ================================  =============  ===========  ==================
#: ``support > 0.25 and margin > 0``  11 / 11       0 / 6        **1 of 2 admitted**
#: ``margin > 0`` alone               11 / 11       0 / 6        **1 of 2 admitted**
#: ``support > 0.5 and margin > 0``   5 / 11        0 / 6        0 of 2
#: ================================  =============  ===========  ==================
#:
#: So the floor is load-bearing on repeating references, which is the material this
#: whole issue is about, and it costs six correct short clips (support 0.30-0.38) to
#: keep. That is the safe direction: a refusal is visible and recoverable, a repeat
#: rendered as if true is the failure muvid#59 exists to prevent.
#:
#: Thirty real cases and six synthetic ones is encouraging and not proof. Re-run BOTH
#: tables before moving this — and make sure the set you re-run contains aliases, not
#: only noise, which is the mistake that nearly lowered it.
MIN_SUPPORT = float(os.environ.get("MUVID_FOOTAGE_MIN_SUPPORT", "0.5"))

#: Margin must EXCEED this for an offset to be vouched for (env
#: ``MUVID_FOOTAGE_MIN_MARGIN``). This is the SEPARATOR, and zero is the meaningful
#: value rather than a tunable one: ``mixing``'s margin is the graded tally at the
#: chosen offset minus the tally at the best offset outside the tolerance, so
#: ``> 0`` means "the clip's own evidence prefers THIS offset over every other one it
#: considered", ``== 0`` means it is indifferent, and ``< 0`` means **the evidence
#: actually prefers somewhere else**.
#:
#: A negative margin is therefore a refusal in its own right, not merely a failure to
#: endorse — and it is the cleanest signal measured anywhere in muvid#59: five of six
#: pure-noise clips came back negative (-0.167, -0.172, -0.176, -0.218, -0.317) and not
#: one correct alignment did.
#:
#: **Why this is the quantity that was missing.** muvid#59's diagnosis was near-tied
#: peaks — the second-to-first ratios on that shoot measured 0.993, 0.989 and 0.987 —
#: and no support fraction, however graded, can see a runner-up at all. Three scalars
#: failed to separate this population before this one: the raw coefficient, the
#: envelope coefficient, and support.
#:
#: One boundary worth knowing before tuning it: a rival closer than ``mixing``'s
#: ``offset_tolerance_s`` is the same hypothesis by construction and never subtracts
#: (measured upstream: a rival 0.20 s away leaves the margin at 1.000, one 0.30 s away
#: takes it to 0.505). **Margin separates different offsets; it is not a precision
#: claim about the one it chose.**
MIN_MARGIN = float(os.environ.get("MUVID_FOOTAGE_MIN_MARGIN", "0.0"))

#: ``MIN_SUPPORT`` used to be qualified by the window it was measured at, because an
#: argmax headcount at a 4 s window was a weaker statistic than the same fraction at
#: 20 s. **That qualifier is deliberately gone.** ``mixing``'s graded tally
#: (reeleehq/mixing#45) is what made a fitted window usable, and keeping a
#: window-based guard alongside it is not merely redundant — it is HARMFUL, because
#: the guard routes short clips to the confidence fallback, and that fallback is the
#: weaker instrument. Measured on six pure-noise clips at a fitted 6.67 s window:
#: falling back to confidence vouches for FOUR of them (0.173, 0.106, 0.143, 0.170 all
#: clear ``MIN_CONFIDENCE``), while judging the graded support against
#: :data:`MIN_SUPPORT` refuses all six. The window is still recorded on every
#: alignment as a diagnostic (:attr:`FootageAlignment.window_s`); it is no longer part
#: of the verdict.


#: The fingerprint verdict that refuses an offset (``mixing.audio.fingerprint``).
SONG_ABSENT = "absent"

#: The bars ``mixing.audio.fingerprint.song_verdict`` judges a clip's song match by,
#: calibrated on the muvid#59 shoot (muvid#251): 9774 clip-song cases, phone
#: recordings of one track against 19 songs, 10 s windows to whole files. Under them,
#: 0 of 8953 negatives read "contains" and 0 of 561 positives read "absent"; negatives
#: read "absent" 8 % of the time at 10 s, rising to 97 % at 60 s and 100 % on whole
#: files. ``max_absent_votes`` caps chance coincidences; ``max_absent_vote_rate`` is
#: the floor on hashes a PRESENT song keeps (0.15-2 % on those recordings), so a short
#: clip under the cap is not called absent. Caveat, stated where the numbers are: one track,
#: one shoot, so a second unrelated shoot should be measured before these are trusted
#: further. A plain mapping (not ``SongThresholds``) so this module stays numpy-free.
#: Each bar is env-tunable (``MUVID_FOOTAGE_SONG_<NAME>``), the hedge against a false
#: "absent" in production, as ``MUVID_FOOTAGE_MIN_SUPPORT`` is for the vote.
SONG_THRESHOLDS = {
    "min_votes": int(os.environ.get("MUVID_FOOTAGE_SONG_MIN_VOTES", "20")),
    "min_ratio": float(os.environ.get("MUVID_FOOTAGE_SONG_MIN_RATIO", "4.0")),
    "max_absent_votes": int(
        os.environ.get("MUVID_FOOTAGE_SONG_MAX_ABSENT_VOTES", "19")
    ),
    "min_query_hashes": int(
        os.environ.get("MUVID_FOOTAGE_SONG_MIN_QUERY_HASHES", "1500")
    ),
    "max_absent_vote_rate": float(
        os.environ.get("MUVID_FOOTAGE_SONG_MAX_ABSENT_VOTE_RATE", "0.0013")
    ),
}


def vouches_for(
    *,
    confidence: float,
    support: float | None,
    margin: float | None = None,
    window_s: float | None = None,
    song_verdict: str | None = None,
    derived: bool = False,
) -> bool:
    """Does the aligner vouch for this offset? The ONE place that verdict is reached.

    **A fresh offset nobody could vote on is never vouched for** (muvid#91): when
    ``support is None`` the clip was too short to hold a vote, the coefficient cannot
    tell a correct offset from noise there (measured: worst correct 0.129, worst noise
    0.139, wrong offsets scoring higher than correct ones), so the answer is False and
    the caller's escape is ``allow_unreliable=True``. A record read back from disk
    that predates the vote fields (``derived=True``, :meth:`FootageAlignment.from_dict`)
    keeps the coefficient fallback, so existing projects are not locked out of their
    own renders (muvid#87).

    Lives here, beside the record it judges and the gate that enforces it, rather than
    with the aligner: :meth:`FootageAlignment.from_dict` has to reach it to derive a
    verdict for a record written before the field existed, and a module that owns a
    dataclass should not need its own consumer to interpret one.

    ``support`` (how much of the clip agrees) decides when the aligner measured it,
    because it is the only one of the two numbers that can tell a clear winner from a
    coin flip — see :attr:`FootageAlignment.support`.

    **When support is absent, this falls back to ``confidence``, and that fallback is
    known to be inadequate.** It is the same instrument muvid#59 was filed about: on
    that shoot it would have refused two of the three wrong offsets and passed the
    third, which was 83 s out. So this is not "unknown forces approval" — an unmeasured
    support is judged by the weaker test rather than refused outright.

    The estimator fits its window to the clip and grades each window's evidence, so a
    vote is held and is READABLE for almost everything — ``support is None`` now only
    for a clip too short to hold two windows at the 3 s floor (measured: 4 s yes, 6 s
    no). The support is used **at whatever window it was measured at**, which is a
    deliberate reversal: an earlier revision of this function refused to read a support
    from a fitted window, on the reasoning that an argmax headcount over few short
    windows is a weaker statistic than the same fraction at 20 s. That was true of the
    ungraded tally and is now actively wrong — see the note above
    :data:`MIN_SUPPORT`. Measured on six pure-noise clips at a fitted 6.67 s window,
    the window guard vouches for FOUR of them by routing to the coefficient, while
    reading the graded support refuses all six.

    **Where it still falls back to the coefficient, it is guessing, and the
    measurements say so plainly.** On heavily degraded cross-device clips of the
    muvid#59 master, the worst CORRECT alignment scored 0.129 while the worst pure-noise
    clip scored 0.139 — the distributions overlap, so no threshold admits the correct
    ones and refuses the noise. Worse, the wrong offsets scored 0.183-0.252, *higher*
    than the correct ones. The real material agrees: of the three 10 s excerpts, the
    WRONG one carried the highest coefficient of the three (0.834 against 0.566 and
    0.621).

    So :data:`MIN_CONFIDENCE` was deliberately NOT re-tuned. There is no value to tune it
    to: raising it past the noise floor refuses correct footage, and a number chosen to
    make a noise-floor test pass would hide that behind a green run. That fallback is now
    reached only by a clip too short to vote at all, which is the narrowest it has been.

    **Two numbers, asking different questions, and BOTH are required.**
    :data:`MIN_SUPPORT` asks whether enough of the clip's evidence reached this offset;
    :data:`MIN_MARGIN` asks whether that evidence prefers this offset over every other
    one it considered. Neither subsumes the other, and the measurement that proves it is
    in :data:`MIN_SUPPORT`'s note: margin alone scores 24/24 on real material where the
    support threshold scores 18/24, and then vouches for a bar-multiple REPEAT that the
    support threshold refuses. Aliases and noise fail differently; margin catches noise
    and only some aliases.

    So this is a strict tightening of what muvid 0.0.53 shipped — it can only refuse
    more, never less.

    **What muvid#91 becomes.** Since the estimator fits its window down to a 3 s floor,
    the regime with no vote at all is now exactly clips shorter than
    ``window_floor + hop`` — measured, **4.5 s**: 4.4 s gives ``support is None`` and
    4.5 s is the first with a number. Those still fall back to the coefficient, which
    produces an inversion worth naming: a 4.4 s clip is VOUCHED while a 4.5 s one is
    refused, because falling off the bottom of the vote hands the decision to the weaker
    instrument. That is not defensible on its own terms, and it is left alone HERE only
    because changing it means separating a fresh verdict from a DERIVED one — a record
    predating these fields also has ``support is None``, and refusing those would
    re-break what muvid#87 fixed. muvid#91 is now that specific decision, over a band too
    short to be usable music-video footage, rather than the open question about a third
    of a shoot that it started as.

    Args:
        confidence: The estimator's correlation coefficient at the chosen lag.
        support: Graded fraction of window evidence reaching the offset, or ``None``
            when no vote could be held.
        margin: That tally minus the tally at the best offset outside the tolerance.
            ``None`` on exactly the same quorum as ``support``. Required to vouch when a
            vote WAS held: an aligner reporting support without it has not answered the
            separating question, and unknown does not vouch. The ``mixing>=0.0.51`` floor
            guarantees both, and ``tests/test_ci_extras_canary.py`` asserts the
            capability so a mis-resolved floor fails loudly rather than quietly refusing
            every clip.
        window_s: The window support was measured at. Recorded and reported as a
            diagnostic; it does **not** enter the verdict, for the reason above.
        song_verdict: An INDEPENDENT second opinion (muvid#251): whether the clip's
            audio contains the song at all, from landmark hashes rather than
            correlation (``mixing.audio.fingerprint``, judged under
            :data:`SONG_THRESHOLDS`). It can only REFUSE: ``"absent"`` refuses an
            offset the vote vouched for, and ``"contains"``, ``"undecided"`` and
            ``None`` (not measured) change nothing. Whether a "contains" may also
            rescue an offset the vote refuses is the user's decision (muvid#330).

    Returns:
        True when the offset may be cut to without the caller opting in.
    """
    if song_verdict == SONG_ABSENT:
        return False
    if support is None:
        return derived and confidence >= MIN_CONFIDENCE
    if margin is None:
        return False
    return support > MIN_SUPPORT and margin > MIN_MARGIN


class UnreliableAlignmentError(ValueError):
    """An edit cuts to a clip whose OFFSET the aligner could not vouch for (muvid#59).

    The defect this exists to make impossible: on a rigidly programmed, repetitive
    track, a whole-clip cross-correlation surface has near-tied peaks spaced at
    musical periods (measured on one real shoot: second-peak-to-first ratios of
    0.993, 0.989, 0.987), so the estimator picks the argmax of a coin-flip and
    reports the coefficient of whichever side it landed on. That number is *low*
    but never looks like failure — and every stage after it (``derive_cuts``, the
    score tracks, the assembled mp4) is built on the offset, so the failure
    presented as a silently desynced video rather than as an error. Three clips
    came back 83 s, 174 s and 83 s wrong, all with ``overlaps=True``.

    So an offset the aligner will not vouch for is a **refusal**, not a number: a
    caller who renders anyway must say so with ``allow_unreliable=True``, exactly
    as an unpriceable shot must be passed with ``--allow-unpriced`` rather than
    being read as free.

    Note what this does NOT yet claim. The verdict is only as good as
    :func:`vouches_for`, which falls back to the confidence coefficient wherever
    ``support`` was never measured — which is every alignment today's ``mixing``
    produces. That fallback would have caught two of muvid#59's three wrong
    offsets and missed the third. The refusal is the half that makes a bad
    measurement stop being silent; the half that makes the measurement good is
    the windowed consensus in reeleehq/mixing#30.

    A refusal is NOT a removal: the clip keeps its record, its coverage and its
    place in the project (see :class:`FootageAlignment`). What it loses is the
    right to be cut to without the caller saying so.
    """

    def __init__(self, unvouched: "Sequence[FootageAlignment]"):
        #: The offending clips, in EDL order — so a caller can re-align exactly these.
        self.alignments = list(unvouched)
        self.clip_ids = [a.clip_id for a in self.alignments]
        detail = ", ".join(
            f"{a.clip_id!r} (confidence {a.confidence:.3f}"
            + (f", support {a.support:.2f}" if a.support is not None else "")
            + ")"
            for a in self.alignments
        )
        super().__init__(
            f"the edit cuts to {len(self.clip_ids)} clip(s) whose alignment is not "
            f"trustworthy: {detail}. A wrong offset does not fail — it renders a "
            "video that is out of sync with the song, so it is refused here rather "
            "than downstream. Re-align (a longer or louder stretch of the song "
            "helps), drop these clips from the edit, or pass allow_unreliable=True "
            "to render on them deliberately."
        )


#: ``FootageAlignment.source`` values: the aligner found the offset, or a person set it.
MEASURED = "measured"
DECLARED = "declared"

ALIGNMENT_SOURCES = (MEASURED, DECLARED)
#: Two more ``source`` values, for records that are NEVER persisted. ``UNPLACED`` stands
#: for a clip (or a still) nobody has placed on the song — :func:`unplaced` — so that a
#: free cut (:attr:`EdlEntry.source_in`) can still find its clip's duration through the
#: same table every other cut uses. ``FREE`` is what :func:`placed_as` derives for one
#: free cut: the placement the cut itself implies.
UNPLACED = "unplaced"
FREE = "free"

#: How long a still image "lasts" as a source: it can be held for any span of song, so
#: its duration is a bound rather than a measurement — longer than any song muvid takes.
STILL_DURATION_S = 3600.0


def unplaced(clip_id: str, duration_s: float) -> "FootageAlignment":
    """The record of a clip with no place on the song: usable by free cuts only.

    Not vouched (an anchored cut to it is refused exactly like a cut to a clip the
    aligner could not place), never overlapping, never persisted.

    >>> a = unplaced('c1', 12.0)
    >>> a.reliable, a.overlaps, a.source
    (False, False, 'unplaced')
    """
    return FootageAlignment(
        clip_id=clip_id,
        offset_s=0.0,
        confidence=0.0,
        duration_s=float(duration_s),
        coverage=(0.0, 0.0),
        overlaps=False,
        reliable=False,
        source=UNPLACED,
    )


#: How far a measured span's offset may sit from its clip's offset and still be read
#: as THAT placement (seconds) — ``mixing``'s own span tolerance
#: (``SPAN_OFFSET_TOLERANCE_S``), restated so this module stays import-light.
SPAN_OFFSET_TOLERANCE_S = 0.25


@dataclass(frozen=True)
class MeasuredSpan:
    """One stretch of a clip that aligns to the song, measured window by window
    (``mixing.audio.aligned_spans``; muvid#16 slice 1).

    ``clip_start_s``/``clip_end_s`` are clip time; ``offset_s`` places the stretch on
    the song (``song = clip + offset_s``). A clip whose parts sit at different offsets
    (a take stopped and restarted) has several; material the song does not contain has
    none. Edges are accurate to about the analysis window, which is enough to tell two
    takes apart and NOT enough to cut on: selection only PREFERS away from a long
    unverified stretch (:func:`selection_unverified_stretches`), never cuts at an edge.
    """

    clip_start_s: float
    clip_end_s: float
    offset_s: float
    confidence: float
    support: "float | None" = None
    margin: "float | None" = None

    def to_dict(self) -> dict:
        return {
            "clip_start_s": self.clip_start_s,
            "clip_end_s": self.clip_end_s,
            "offset_s": self.offset_s,
            "confidence": self.confidence,
            "support": self.support,
            "margin": self.margin,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "MeasuredSpan":
        def opt(key):
            v = d.get(key)
            return None if v is None else float(v)

        return cls(
            clip_start_s=float(d["clip_start_s"]),
            clip_end_s=float(d["clip_end_s"]),
            offset_s=float(d["offset_s"]),
            confidence=float(d["confidence"]),
            support=opt("support"),
            margin=opt("margin"),
        )


@dataclass(frozen=True)
class FootageAlignment:
    """Where one uploaded clip sits on the song timeline (muvid's per-clip record).

    Mirrors ``mixing.audio.ClipAlignment`` but keyed by the caller-facing ``clip_id`` and
    JSON-round-trippable (persisted in the project manifest).
    """

    clip_id: str
    offset_s: float
    confidence: float
    duration_s: float
    coverage: tuple[float, float]  # clamped to [0, song_duration]
    #: Whether the clip intersects the song timeline at all. A clip that does NOT is
    #: still recorded — a source must never leave the addressable set as a side effect
    #: of being measured. Selection filters on this; reporting shows it with a reason.
    overlaps: bool = True
    #: Fraction of the clip's independent analysis windows that agree on ``offset_s``.
    #: ``None`` means no vote was held — since ``mixing>=0.0.48`` fits the window to the
    #: clip, that is now only a clip shorter than ``window_floor + hop`` = 4.5 s
    #: (measured: 4.4 s unvoted, 4.5 s the first with a number). It is a different fact from "the windows disagreed",
    #: which is why it is not 0.0. ``window_s`` records the grid it was measured on and
    #: is reported as a diagnostic; it does NOT qualify the number — see the note above
    #: :data:`MIN_SUPPORT` for why a window-based qualifier was removed rather than
    #: re-tuned.
    #:
    #: **This, not ``confidence``, is the honest number** (muvid#59). A correlation
    #: coefficient says how well the winning lag scored; it cannot say whether the
    #: runner-up scored the same, which is the entire failure mode on repetitive
    #: music. A support fraction says how much of the clip actually agrees — on the
    #: shoot that produced this issue the three correct offsets carried 10/24, 17/37
    #: and 45/61, while the confidently-wrong ones the old estimator returned had no
    #: agreement to speak of at all.
    support: float | None = None
    #: Whether the aligner VOUCHES for ``offset_s``. False means "measured, recorded,
    #: and not to be cut to without the caller saying so" — see
    #: :class:`UnreliableAlignmentError`, which :func:`validate_edl` raises.
    #:
    #: Defaults True for a record built in code; a record read from disk that predates
    #: the field gets its verdict DERIVED instead (see :meth:`from_dict`), never
    #: assumed.
    reliable: bool = True
    #: The analysis grid ``support`` was measured on — ``None`` in exactly the cases
    #: ``support`` is. Recorded because since ``mixing>=0.0.48`` the estimator fits the
    #: window to the clip, so the SCALE of ``support`` is a per-clip quantity: without
    #: these, comparing two clips' support means comparing numbers that answer different
    #: questions. :func:`vouches_for` reads ``window_s``; ``hop_s`` is carried because
    #: the pair is what makes a support fraction reproducible (which windows were
    #: eligible to agree depends on the hop), and a record that cannot reproduce its own
    #: measurement is a record you have to take on faith.
    window_s: float | None = None
    hop_s: float | None = None
    #: How far ``support``'s tally for this offset sits ABOVE the tally for the best
    #: offset outside the tolerance — ``None`` on the same quorum as ``support``.
    #:
    #: ``support`` says how much evidence reaches this offset; this says whether
    #: anything disputes it, and they are different questions. A NEGATIVE value means
    #: the clip's own evidence prefers somewhere else, which is a refusal rather than a
    #: weak endorsement. See :data:`MIN_MARGIN` — this is the number muvid#59 was
    #: actually missing, since its near-ties (0.993/0.989/0.987) are invisible to any
    #: fraction that does not look at the runner-up.
    margin: float | None = None
    #: How the offset is KNOWN: :data:`MEASURED` (the aligner found it by audio) or
    #: :data:`DECLARED` (a person set it — ``muvid.footage.service.set_offset``). A
    #: declared record carries ``reliable=True`` because a person vouched for it, and
    #: ``confidence=1.0`` / ``support=None`` because no measurement was made; read
    #: ``source`` before reading either as evidence. Records on disk that predate the
    #: field were all written by the aligner, so it defaults to measured.
    source: str = "measured"
    #: The clip's stretches measured window by window, at whatever offset each aligns
    #: (:class:`MeasuredSpan`, muvid#16 slice 1) — ``None`` when not measured (the
    #: default: it costs a correlation per window), ``()`` when nothing in the clip
    #: aligns. Selection refuses on it (slice 2) and frame-timed scoring maps clip time to
    #: song time piecewise over it (slice 3, :func:`~muvid.footage.scoring.grid.clip_to_song_times`),
    #: so :func:`~muvid.footage.scoring.grid.align_fingerprint` hashes it when present;
    #: shot boundaries and lip-sync still use the single ``offset_s``.
    #: Omitted from :meth:`to_dict` when ``None``, so records without it stay
    #: byte-identical.
    spans: "tuple[MeasuredSpan, ...] | None" = None
    #: The fingerprint second opinion's record (``SongMatch.to_dict()``, muvid#251) —
    #: whether the clip's audio contains the song at all, and the evidence (votes,
    #: ratio, hashes, the bars it was judged under), kept so a report can say WHY a
    #: clip was refused. Its verdict was folded into ``reliable`` when it was measured;
    #: a stored ``reliable`` is never re-judged (re-aligning is how you re-judge, as
    #: for the vote). ``None`` when not measured (a declared offset, a record from
    #: before it existed); omitted from :meth:`to_dict` then, so those records stay
    #: byte-identical.
    song_match: "dict | None" = field(default=None, compare=False)
    #: How long the clip's PICTURE runs, when that was probed (``None`` = not recorded:
    #: the audio-measured ``duration_s`` stands). Derived from the manifest on load
    #: (``service._aligned`` / ``_placements``), never persisted here and never compared:
    #: a free cut reads only the picture, so :func:`placed_as` bounds it by this
    #: (muvid#322).
    picture_s: "float | None" = field(default=None, compare=False)
    #: The video's clock against the song's (muvid#18): seconds of video per second of
    #: song. ``1.0`` (the default, and every record from before it existed) is a pure
    #: translation, ``song = clip + offset_s``; otherwise ``offset_s`` is the song time
    #: of the video's FIRST frame and ``song = offset_s + clip / rate``. Read it only
    #: through :func:`song_to_clip` / :func:`clip_to_song`, never beside ``offset_s``
    #: by hand. Omitted from :meth:`to_dict` at ``1.0``, so those records stay
    #: byte-identical.
    rate: float = 1.0
    #: How ``rate`` was found (:meth:`muvid.footage.drift.Drift.to_dict`: the slope,
    #: the windows, their scatter), kept so a report can say why; ``None`` when no
    #: drift was stored. Never compared, and omitted from :meth:`to_dict` when ``None``.
    drift: "dict | None" = field(default=None, compare=False)

    def to_dict(self) -> dict:
        out = {
            "clip_id": self.clip_id,
            "offset_s": self.offset_s,
            "confidence": self.confidence,
            "duration_s": self.duration_s,
            "coverage": list(self.coverage),
            "overlaps": self.overlaps,
            "support": self.support,
            "reliable": self.reliable,
            "window_s": self.window_s,
            "hop_s": self.hop_s,
            "margin": self.margin,
            "source": self.source,
        }
        if self.spans is not None:
            out["spans"] = [s.to_dict() for s in self.spans]
        if self.song_match is not None:
            out["song_match"] = self.song_match
        if self.rate != 1.0:
            out["rate"] = self.rate
        if self.drift is not None:
            out["drift"] = self.drift
        return out

    @classmethod
    def from_dict(cls, d: dict) -> "FootageAlignment":
        cov = d["coverage"]
        support = d.get("support")
        support = None if support is None else float(support)
        confidence = float(d["confidence"])
        reliable = d.get("reliable")
        # Absent means the record predates the field, and every such record was measured
        # at the FIXED default window — so absent reads as "comparable", not as "unknown
        # scale". Reading it the other way would refuse every project aligned before the
        # upgrade, which is the mistake `reliable`'s own compat read already records.
        window_s = d.get("window_s")
        window_s = None if window_s is None else float(window_s)
        hop_s = d.get("hop_s")
        hop_s = None if hop_s is None else float(hop_s)
        margin = d.get("margin")
        margin = None if margin is None else float(margin)
        spans = d.get("spans")
        song_match = d.get("song_match")
        song_match = song_match if isinstance(song_match, dict) else None
        drift = d.get("drift")
        return cls(
            song_match=song_match,
            # a malformed rate reads as none stored: the translation the record held
            # before drift was measured, never a refused placement
            rate=_read_rate(d.get("rate")),
            drift=drift if isinstance(drift, dict) else None,
            # a malformed span is skipped, never the record: a placement is not
            # removed by a measurement that went wrong on disk
            spans=(_read_spans(spans) if isinstance(spans, list) else None),
            clip_id=d["clip_id"],
            offset_s=float(d["offset_s"]),
            confidence=confidence,
            duration_s=float(d["duration_s"]),
            coverage=(float(cov[0]), float(cov[1])),
            # Records written before `overlaps` existed were only ever persisted when
            # they overlapped, so absent means True.
            overlaps=bool(d.get("overlaps", True)),
            # Absent means "this aligner never measured it" (muvid#59) — a distinct
            # fact from "it measured zero agreement", which is why it stays None.
            support=support,
            # A verdict is DERIVED for a record that predates the field, not assumed.
            # Defaulting it True was a regression: an alignments.json written before
            # this existed holds exactly the offsets muvid#59 is about, and a blanket
            # True would both render them and drop them out of the caller-facing weak
            # list — quieter than the behaviour the issue was filed against. Deriving
            # gives such a record the same verdict a fresh alignment of the same clip
            # would get today, which is the only defensible reading of a field the
            # writer never wrote. `confidence` has always been required, so this is
            # never a guess about a missing input.
            reliable=(
                vouches_for(
                    confidence=confidence,
                    support=support,
                    margin=margin,
                    window_s=window_s,
                    song_verdict=judge_song_match(song_match),
                    derived=True,
                )
                if reliable is None
                else bool(reliable)
            ),
            window_s=window_s,
            hop_s=hop_s,
            margin=margin,
            # Absent means the aligner wrote it: every record before `source` existed
            # came from `align_footage`, and nothing else wrote alignments.json.
            source=str(d.get("source") or MEASURED),
        )


def song_opinion(song_match: "dict | None") -> "tuple[str, str] | None":
    """``(verdict, reason)`` that ``song_match`` reaches under :data:`SONG_THRESHOLDS`
    (``"contains"`` / ``"absent"`` / ``"undecided"``, and the evidence in words), or
    ``None`` when there is no record. ``mixing`` is imported only when there IS one,
    so a record without one stays numpy-free."""
    if song_match is None:
        return None
    from mixing.audio.fingerprint import SongThresholds, song_verdict

    return song_verdict(song_match, thresholds=SongThresholds(**SONG_THRESHOLDS))


def judge_song_match(song_match: "dict | None") -> "str | None":
    """The verdict of :func:`song_opinion`, or ``None`` when there is no record."""
    opinion = song_opinion(song_match)
    return None if opinion is None else opinion[0]


def _read_rate(raw) -> float:
    """A stored clock rate: a positive finite number, else ``1.0`` (none stored).

    >>> _read_rate(0.999), _read_rate(None), _read_rate("x"), _read_rate(-1.0)
    (0.999, 1.0, 1.0, 1.0)
    """
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return 1.0
    v = float(raw)
    return v if math.isfinite(v) and v > 0 else 1.0


def song_to_clip(a: FootageAlignment, song_t: float) -> float:
    """Where in clip ``a`` the song time ``song_t`` is — THE map from song time to the
    clip's own time, ``(song_t - offset_s) * rate`` (muvid#18). With no drift stored
    (``rate == 1``) it is exactly ``song_t - offset_s``. Unclamped.

    >>> a = FootageAlignment("c", 10.0, 0.9, 300.0, (10.0, 310.0))
    >>> song_to_clip(a, 110.0)
    100.0
    >>> song_to_clip(replace(a, rate=0.999), 110.0)
    99.9
    """
    return (song_t - a.offset_s) * _clock(a)


def clip_to_song(a: FootageAlignment, clip_t: float) -> float:
    """The song time at which clip ``a``'s own time ``clip_t`` plays — the inverse of
    :func:`song_to_clip`, ``offset_s + clip_t / rate``.

    >>> a = FootageAlignment("c", 10.0, 0.9, 300.0, (10.0, 310.0), rate=0.5)
    >>> clip_to_song(a, 100.0)
    210.0
    """
    return a.offset_s + clip_t / _clock(a)


def offset_at(a: FootageAlignment, clip_t: float) -> float:
    """``song - clip`` at clip time ``clip_t``: ``offset_s`` everywhere for a clip
    with no drift, moving along a drifting one.

    >>> a = FootageAlignment("c", 10.0, 0.9, 300.0, (10.0, 310.0))
    >>> offset_at(a, 100.0), offset_at(replace(a, rate=0.5), 100.0)
    (10.0, 110.0)
    """
    return a.offset_s + clip_t * (1.0 / _clock(a) - 1.0)


def _clock(a) -> float:
    """``a``'s clock rate; 1 for a placement-like record that carries none."""
    return getattr(a, "rate", 1.0)


def _read_spans(rows: list) -> "tuple[MeasuredSpan, ...]":
    """The well-formed spans among ``rows`` (a malformed one is skipped)."""
    out = []
    for row in rows:
        try:
            out.append(MeasuredSpan.from_dict(row))
        except (KeyError, TypeError, ValueError):
            continue
    return tuple(out)


def unverified_stretches(
    a: FootageAlignment, *, tolerance_s: float = SPAN_OFFSET_TOLERANCE_S
) -> "list[tuple[float, float]] | None":
    """The clip-time stretches of ``a``'s placement on the song that no measured span
    confirms AT ``a.offset_s`` (muvid#16 slice 1): the part of the clip the single
    offset says is in sync and the window-by-window measurement could not verify there
    — the last 18 s of a 78 s clip that stopped matching, a dropout, another take.

    ``None`` when spans were not measured; ``[]`` when every placed second is confirmed.
    Edges inherit the spans' resolution (about the analysis window).

    >>> a = FootageAlignment("c", 0.0, 0.9, 78.0, (0.0, 78.0),
    ...     spans=(MeasuredSpan(0.0, 60.0, 0.01, 0.8),))
    >>> unverified_stretches(a)
    [(60.0, 78.0)]
    """
    if a.spans is None:
        return None
    lo = max(0.0, song_to_clip(a, a.coverage[0]))
    hi = min(synced_length(a), song_to_clip(a, a.coverage[1]))
    confirmed = sorted(
        (start, end)
        for start, end in (
            (max(lo, s.clip_start_s), min(hi, s.clip_end_s))
            for s in a.spans
            # a drifting placement's offset moves along the clip: judged mid-span
            if abs(s.offset_s - offset_at(a, (s.clip_start_s + s.clip_end_s) / 2))
            <= tolerance_s
        )
        if start < end  # a span outside the placement confirms none of it
    )
    out, at = [], lo
    for start, end in confirmed:
        if start > at + _EPS:
            out.append((at, start))
        at = max(at, end)
    if hi > at + _EPS:
        out.append((at, hi))
    return out


def unverified_song_stretches(
    a: FootageAlignment, *, tolerance_s: float = SPAN_OFFSET_TOLERANCE_S
) -> "list[tuple[float, float]]":
    """:func:`unverified_stretches` on the SONG timeline (``song = clip + offset_s``):
    where this clip's placement shows footage its measured spans do not confirm
    (muvid#16 slice 2). ``[]`` when spans were not measured — no measurement is not
    evidence against the placement.

    >>> a = FootageAlignment("c", 10.0, 0.9, 78.0, (10.0, 88.0),
    ...     spans=(MeasuredSpan(0.0, 60.0, 10.0, 0.8),))
    >>> unverified_song_stretches(a)
    [(70.0, 88.0)]
    """
    stretches = unverified_stretches(a, tolerance_s=tolerance_s) or []
    return [(clip_to_song(a, s), clip_to_song(a, e)) for s, e in stretches]


#: How accurate a measured span's edges are, in seconds — ``mixing``'s span window
#: (``SPAN_WINDOW_S``), restated so this module stays import-light (a test pins it).
SPAN_EDGE_ACCURACY_S = 20.0


#: The shortest unverified stretch SELECTION steers away from (muvid#241): half the span
#: window. A whole window (the first threshold) dropped stretches the measurement does
#: see — #16's own example, the 18 s end of a 78 s take that stopped matching, no longer
#: steered — while the 0.6 s flash it was raised against is far below this. It equals
#: mixing's span HOP, so the shortest inner dropout it reports (two failed windows, one
#: hop) sits exactly on it: compared with a :data:`_EPS` tolerance, so it counts.
SELECTION_MIN_UNVERIFIED_S = SPAN_EDGE_ACCURACY_S / 2


def selection_unverified_stretches(a: FootageAlignment) -> "list[tuple[float, float]]":
    """The unverified stretches SELECTION acts on (muvid#16 slice 2, muvid#241): those
    at least :data:`SELECTION_MIN_UNVERIFIED_S` long — a shorter one is below what the
    measurement resolves, and preferring away from it cut a 0.6 s flash into a confirmed
    take — and none on a DECLARED offset, which a person vouched for, usually because the
    windows land on an alias there (muvid#59). The report (``measure_spans``) still lists
    every stretch.

    >>> a = FootageAlignment("c", 0.0, 0.9, 78.0, (0.0, 78.0),
    ...     spans=(MeasuredSpan(0.0, 60.0, 0.0, 0.8),))
    >>> selection_unverified_stretches(a)  # the 18 s end that stopped matching
    [(60.0, 78.0)]
    """
    if a.source == DECLARED:
        return []
    return [
        (start, end)
        for start, end in unverified_song_stretches(a)
        if end - start >= SELECTION_MIN_UNVERIFIED_S - _EPS
    ]


def unverified_in_cut(
    e: "EdlEntry", a: FootageAlignment
) -> "list[tuple[float, float]]":
    """The song-time stretches of cut ``e`` that show its clip ``a`` where
    :func:`selection_unverified_stretches` says the clip does not match the song
    (muvid#241). Read in the clip's own time through :func:`clip_in_of`, so a slipped or
    retimed cut is judged by what it shows; ``[]`` for a gap and for a free cut (cut to
    the music, it claims no sync for the stretch to contradict).

    >>> a = FootageAlignment("A", 0.0, 0.9, 40.0, (0.0, 40.0),
    ...     spans=(MeasuredSpan(0.0, 15.0, 0.0, 0.8),))
    >>> unverified_in_cut(EdlEntry(0.0, 40.0, "A"), a)
    [(15.0, 40.0)]
    >>> unverified_in_cut(EdlEntry(0.0, 10.0, "A", slip_s=10.0), a)  # shows clip 10-20
    [(5.0, 10.0)]
    """
    if e.is_gap or getattr(e, "source_in", None) is not None:
        return []
    rate = clip_rate_of(e, a)
    clip_in = clip_in_of(e, a)
    clip_out = clip_in + (e.song_end - e.song_start) * rate
    out = []
    for start, end in selection_unverified_stretches(a):
        lo = max(song_to_clip(a, start), clip_in)
        hi = min(song_to_clip(a, end), clip_out)
        if hi - lo > _EPS:
            out.append(
                (
                    e.song_start + (lo - clip_in) / rate,
                    e.song_start + (hi - clip_in) / rate,
                )
            )
    return out


#: Why a stretch of a cut is weak footage (:func:`weak_stretches`).
UNVOUCHED_STRETCH, UNVERIFIED_STRETCH = "unvouched", "unverified"


@dataclass(frozen=True)
class WeakStretch:
    """A stretch of a synced cut showing footage whose sync is not trustworthy there
    (muvid#20 clause b): ``why`` is :data:`UNVOUCHED_STRETCH` (the aligner does not
    vouch for the clip's offset — ``measure`` names the number that failed, with its
    threshold) or :data:`UNVERIFIED_STRETCH` (the measured spans do not confirm the
    placement there). Song-time seconds."""

    song_start: float
    song_end: float
    why: str
    measure: "dict[str, float | None]" = field(default_factory=dict)

    def to_dict(self) -> dict:
        out = {
            "song_start": round(self.song_start, 2),
            "song_end": round(self.song_end, 2),
            "why": self.why,
        }
        if self.measure:
            out["measure"] = dict(self.measure)
        return out


def _failing_measure(a: FootageAlignment) -> "dict[str, float | None]":
    """The number :func:`vouches_for` refused ``a`` on, with its threshold — the one
    that failed, not merely the first one there is (a support of 0.8 refused on its
    margin must not be reported as "support 0.80"); ``{}`` when none of them did."""
    if a.support is None:
        if a.confidence < MIN_CONFIDENCE:
            return {"confidence": round(a.confidence, 3), "threshold": MIN_CONFIDENCE}
        return {}
    if a.margin is None:
        return {"margin": None}
    if not a.support > MIN_SUPPORT:
        return {"support": round(a.support, 3), "threshold": MIN_SUPPORT}
    if not a.margin > MIN_MARGIN:
        return {"margin": round(a.margin, 3), "threshold": MIN_MARGIN}
    return {}  # refused by something other than the numbers (e.g. a derived record)


def _weak_floor(e: "EdlEntry") -> float:
    """The shortest weak stretch worth naming in cut ``e``: half the selection's
    resolution (:data:`SELECTION_MIN_UNVERIFIED_S`), or half the cut when it is
    shorter — a span edge is only good to about the span window, so a 0.05 s overlap
    is noise, while a short cut entirely inside an unverified stretch is not."""
    return min(SELECTION_MIN_UNVERIFIED_S, e.song_end - e.song_start) / 2


def weak_stretches(e: "EdlEntry", a: FootageAlignment) -> "list[WeakStretch]":
    """Where synced cut ``e`` shows its clip ``a`` with sync nobody can vouch for: the
    whole cut when ``a`` is not :attr:`~FootageAlignment.reliable`, else its unverified
    stretches (:func:`unverified_in_cut`) longer than :func:`_weak_floor`. ``[]`` for a
    gap and a free cut (cut to the music, it claims no sync).

    >>> a = FootageAlignment("A", 0.0, 0.9, 40.0, (0.0, 40.0), support=0.8, margin=-0.1,
    ...                      reliable=False)
    >>> [(w.why, w.measure) for w in weak_stretches(EdlEntry(0.0, 40.0, "A"), a)]
    [('unvouched', {'margin': -0.1, 'threshold': 0.0})]
    """
    if e.is_gap or e.is_free:
        return []
    if not a.reliable:
        return [
            WeakStretch(
                e.song_start, e.song_end, UNVOUCHED_STRETCH, _failing_measure(a)
            )
        ]
    floor = _weak_floor(e)
    return [
        WeakStretch(lo, hi, UNVERIFIED_STRETCH)
        for lo, hi in unverified_in_cut(e, a)
        if hi - lo >= floor - _EPS
    ]


def trusted_cover(a: FootageAlignment) -> "list[tuple[float, float]]":
    """The song-time stretches clip ``a`` could show in TRUSTWORTHY sync: its placement
    minus its unverified stretches, and nothing at all when the aligner does not vouch
    for it or it does not overlap the song."""
    if not a.reliable or not a.overlaps:
        return []
    return _subtract(a.coverage[0], a.coverage[1], selection_unverified_stretches(a))


def _subtract(lo: float, hi: float, holes) -> "list[tuple[float, float]]":
    """``[lo, hi]`` minus the union of ``holes``, as sorted disjoint stretches.

    >>> _subtract(0.0, 40.0, [(0.0, 20.0), (15.0, 30.0)])
    [(30.0, 40.0)]
    """
    out, at = [], lo
    for s, t in sorted(holes):
        if t <= at or s >= hi:
            continue
        if s > at + _EPS:
            out.append((at, s))
        at = max(at, t)
    if hi > at + _EPS:
        out.append((at, hi))
    return out


def only_weak_footage(
    e: "EdlEntry", a: FootageAlignment, alternatives: "Sequence[FootageAlignment]"
) -> "list[WeakStretch]":
    """The :func:`weak_stretches` of cut ``e`` that no OTHER clip among
    ``alternatives`` could have shown in trustworthy sync (:func:`trusted_cover`,
    unioned — two cameras can cover one stretch between them): the cut is there only
    because nothing better covers that part of the song (muvid#20 clause b). Pass the
    synced clips as ``alternatives``; a clip cut to the music claims no sync to offer.

    >>> weak = FootageAlignment("A", 0.0, 0.9, 40.0, (0.0, 40.0), support=0.3, margin=0.1,
    ...                         reliable=False)
    >>> b = FootageAlignment("B", 0.0, 0.9, 20.0, (0.0, 20.0), support=0.9, margin=0.5)
    >>> c = FootageAlignment("C", 20.0, 0.9, 20.0, (20.0, 40.0), support=0.9, margin=0.5)
    >>> only_weak_footage(EdlEntry(0.0, 40.0, "A"), weak, [b, c])  # B and C cover it
    []
    >>> [(w.song_start, w.song_end) for w in only_weak_footage(EdlEntry(0.0, 40.0, "A"), weak, [b])]
    [(20.0, 40.0)]
    """
    cover = [
        st for b in alternatives if b.clip_id != e.clip_id for st in trusted_cover(b)
    ]
    # No second floor here: a cover edge is a placement edge, exact to the frame, so a
    # 4 s residue of an unvouched cut is 4 s of footage that may be out of sync and is
    # named; only the weak stretches' own edges (from spans) were floored (#20 review).
    return [
        WeakStretch(lo, hi, w.why, w.measure)
        for w in weak_stretches(e, a)
        for lo, hi in _subtract(w.song_start, w.song_end, cover)
        if hi - lo > COINCIDENT_S
    ]


@dataclass(frozen=True)
class CropWindow:
    """A rectangle to take from the source frame, as fractions of its width/height.

    Normalised rather than pixels so one window is valid for every clip in a
    multi-device edit regardless of its resolution, and so an EDL survives a source
    being re-encoded at a different size. ``(0, 0, 1, 1)`` is the whole frame.

    The convention is ``burns.Rect``'s, deliberately — top-left origin, window
    fraction — so a crop authored here and a Ken Burns path computed there
    interoperate with no rename table.

    This is the spatial half the EDL lacked: without it every source is letterboxed
    onto the canvas, so a portrait clip in a landscape edit is ~68% black bars and a
    caller has no way to say which two-thirds of the frame to keep. That choice is
    editorial — on a real 478x850 clip of dancers a whole body does not fit in a
    full-width 16:9 window at all (315-380px of subject into 269px), so "heads or
    feet" is a decision per cut, not a default.
    """

    x: float
    y: float
    w: float
    h: float

    def to_dict(self) -> dict:
        return {"x": self.x, "y": self.y, "w": self.w, "h": self.h}

    @classmethod
    def from_dict(cls, d: dict) -> "CropWindow":
        return cls(x=float(d["x"]), y=float(d["y"]), w=float(d["w"]), h=float(d["h"]))


@dataclass(frozen=True)
class Transition:
    """How this entry blends IN from its predecessor.

    A small frozen record rather than a bare float, so ``curve`` (and anything
    after it) is an additive field rather than another shape change on a wire
    record.

    The transition belongs to the entry it is *on* — an annotation of that entry's
    **entrance**. That is what keeps the EDL's defining invariant intact: spans
    stay one-per-song-span, so the thing you can read is still the thing that
    renders. (The two rejected shapes both break it: silently widening a span
    makes the EDL stop meaning what it says, and a synthetic third entry between
    two real ones makes authoring one transition a three-entry edit — the class of
    mistake muvid#35 was filed about — while doubling the wire record count of a
    heavily-cut edit for a purely presentational reason.)

    A transition on the FIRST entry is rejected, not ignored: there is no
    predecessor to blend from, so it is a request that cannot be honoured, and
    honouring nothing quietly is how a direction gets lost.
    """

    duration_s: float
    curve: str = "fade"

    def to_dict(self) -> dict:
        return {"duration_s": self.duration_s, "curve": self.curve}

    @classmethod
    def from_dict(cls, d: dict) -> "Transition":
        return cls(duration_s=float(d["duration_s"]), curve=str(d.get("curve", "fade")))


@dataclass(frozen=True)
class EdlEntry:
    """One cut: show ``clip_id`` over the song span ``[song_start, song_end]``.

    ``clip_id == ""`` is a **gap entry** — no footage covers this span, and the renderer
    fills it (black in v1). Gaps are explicit entries rather than absences so that an EDL
    is always contiguous over its span, every span of the song is accounted for by
    exactly one entry, and "no clip here" survives a JSON round trip (``clip_id: null``).
    """

    song_start: float
    song_end: float
    clip_id: str
    #: Blend in from the predecessor rather than hard-cutting. ``None`` (the
    #: default) is a hard cut, so an EDL written before this field existed is a
    #: valid EDL now, and one written with it, read by older code, renders hard
    #: cuts — degraded, never wrong, in both directions.
    transition: "Transition | None" = None
    #: Take only this rectangle of the source frame. ``None`` keeps the whole frame
    #: letterboxed onto the canvas, which is what every EDL written before this
    #: field existed means — additive in both directions, like ``transition``.
    crop: "CropWindow | None" = None
    #: With ``crop``, makes the window MOVE linearly from ``crop`` to ``crop_end``
    #: across the cut — a pan. Same size as ``crop`` (see :func:`validate_edl`): a
    #: window that changes size mid-cut resizes the filter's output every frame,
    #: which is a different and much less robust thing than a pan. A push-in is
    #: expressed as a *different* fixed window on the *next* cut, or — since the
    #: ``looks`` seam below — as a ``look`` carrying a ``zoompan`` ramp, which is
    #: the one filter that CAN resize its window mid-cut (muvid#66).
    crop_end: "CropWindow | None" = None
    #: **The ``looks`` seam.** A compiled ffmpeg filter-chain fragment applied to
    #: this cut's picture once it has been normalised onto the canvas. ``None``
    #: (the default) emits nothing at all, so an EDL written before this field
    #: existed renders byte-identically — additive in both directions, like
    #: ``transition`` and ``crop``.
    #:
    #: muvid does not author this string: :mod:`muvid.footage.look` compiles it
    #: from a :class:`looks.Look` or from a punch-in request. That split is the
    #: whole point of the seam — ``looks`` decides what a pixel becomes, muvid
    #: keeps ``-c:v`` and the process shape.
    #:
    #: **A caller may still hand one over, so this field is a trust boundary.**
    #: ``assemble_music_video`` is a live per-caller MCP tool taking free-form
    #: ``edl`` dicts, and this string becomes ffmpeg the renderer runs. So
    #: :func:`_validate_look` gates it against the ALLOWLIST
    #: :data:`LOOK_FILTERS` — not against a list of refusals — and also refuses a
    #: fragment that names a container input, that is more than ONE linear chain,
    #: that is not lexically closed, that sets an option muvid has not classified
    #: on one of the four filters that can change the output geometry, or that
    #: asks for a frame more than :data:`MAX_LOOK_SCALE` times the delivery
    #: canvas. The first two of those would break the bounded-memory invariant
    #: the assembler rests on; the allowlist is what keeps a look from writing
    #: this machine's disk; and the last two are what keep an allowlisted filter
    #: from spending 900 MB of it (muvid#75).
    look: "str | None" = None
    #: Whether :attr:`look` READS THE FILTER CLOCK — a punch-in, a pan, anything
    #: whose expressions mention ``t`` / ``in_time`` / ``n``. ``False`` (the
    #: default) means a grade, a LUT, a posterise: a look that draws every frame
    #: the same way and is therefore unaffected by where the clock starts.
    #:
    #: **It exists because the string throws that answer away** (muvid#73). A
    #: transitioned boundary renders as a separate two-input invocation whose
    #: inputs are input-side-seeked to the blend window, and input-side ``-ss``
    #: rebases the filter timeline to 0 — so a moving look **restarts its ramp**
    #: for the length of the blend. Measured on a 3.0 s cut at 25 fps with a
    #: 0.4 s fade and ``punch_in(zoom=1.12)``: the solo part's last frame is
    #: drawn at zoom 1.109 (mean |diff| 28.1/255 against the same frame rendered
    #: with no look), the blend part's first frame at zoom 1.000 (0.7/255 —
    #: indistinguishable from no punch at all). muvid cannot rebase the fragment
    #: without rewriting an arbitrary ffmpeg expression, which is exactly what
    #: ``looks`` refuses to do for itself (its rule 27). The assembler first WARNED
    #: about it; since muvid#376 it renders such a cut's every part from the cut's
    #: first on-screen frame through the look and trims afterwards, so the clock
    #: runs on across the blend and the fragment is never touched
    #: (:func:`muvid.footage.assemble._part_plan`). This flag is what tells it
    #: which cuts need that (a static look would pay the extra decode for nothing).
    #:
    #: **A caller-supplied look defaults to ``False``, so an UNDECLARED moving
    #: look still restarts on a blend.** That is the known limit of the chosen shape, not an
    #: oversight: the alternative is muvid deciding by reading the fragment,
    #: which is the same rewriting-an-arbitrary-expression problem one step
    #: earlier. muvid's own compilers declare it for you —
    #: :func:`muvid.footage.look.punch_in` and
    #: :func:`~muvid.footage.look.motion` return a fragment that says ``True``,
    #: :func:`~muvid.footage.look.stylize` one that answers from the compiled
    #: plan, and :func:`~muvid.footage.look.punch_in_cuts` sets this field FROM
    #: the fragment rather than hardcoding it.
    look_time_varying: bool = False
    #: WHICH named look produced :attr:`look` — ``{"name": "slow_push", "zoom": 1.08}``
    #: (:mod:`muvid.footage.named_looks`) — so a screen can show and re-edit the choice
    #: rather than a filter string. Descriptive only: ``look`` is what renders, and the
    #: two are set together by ``service.set_cut``. ``None`` (the default, and always
    #: for a hand-written filter) emits nothing — additive in both directions. Excluded
    #: from the hash because a dict is not hashable; equality still compares it.
    look_spec: "dict | None" = field(default=None, hash=False)
    #: **Slip**: shift WHICH moment of the video this cut shows, by ``slip_s``
    #: seconds, without moving the cut on the song. The clip's alignment offset is
    #: the coarse sync (measured from its own soundtrack); a slip is the local
    #: correction on top of it, per cut — a dancer who is a little late on this
    #: stretch, shown a little earlier (``slip_s > 0`` reads LATER footage). A jump
    #: in footage time at a cut boundary is invisible, which is why this is a cut
    #: property and needs no speed change. Bounded by :data:`SLIP_MAX_S`; ``0.0``
    #: (the default) emits nothing — additive in both directions, like the rest.
    slip_s: float = 0.0
    #: **Speed**: how fast this cut plays its video — ``1.03`` shows 3 % more footage
    #: over the same span of song, so the dancers move 3 % faster; the song is never
    #: touched. With :attr:`slip_s` it makes the cut's footage time an AFFINE map of
    #: song time, ``clip_in_of(e) + rate * (t - song_start)`` (:func:`clip_time_at`);
    #: short cuts, each with its own, make a piecewise-linear time-warp. Bounded to
    #: ``1 +- RATE_MAX_DEV``; ``1.0`` (the default) emits nothing.
    rate: float = 1.0
    #: **Free placement** — the cut shows its clip from ``source_in`` seconds of the
    #: clip's OWN time, whatever the clip's alignment says. ``None`` (the default) is an
    #: ANCHORED cut: footage time follows from where the clip sits on the song
    #: (``song_start - offset + slip``), which is what a recording of the song needs.
    #: A free cut is what footage that does NOT contain the song needs — holiday clips,
    #: b-roll, stills — cut to the music rather than synced to it: its map is
    #: ``source_in + slip + rate * (t - song_start)`` (:func:`clip_in_of`), and since it
    #: claims no sync there is nothing for the aligner to vouch for (see
    #: :func:`placed_as`). Additive in both directions, like the rest: an EDL without it
    #: means what it always meant.
    source_in: "float | None" = None
    #: Provenance of :attr:`source_in`: a person CHOSE which part of the video this cut
    #: shows (``set_cut(source_in_s=)``), as opposed to the cutter picking it. Only
    #: ``explain_edit`` reads it (so it does not invent a rationale for a hand-picked
    #: part, muvid#342); it changes no pixels. Cleared when the cut is given another
    #: video. Omit-when-False, like :attr:`look_time_varying`.
    source_in_by_hand: bool = False
    #: The other half of the provenance (muvid#357): the CUTTER chose :attr:`source_in`
    #: (set when ``music_cut`` fills a free video cut). ``explain_edit`` gives its
    #: beat-change rationale only for an in-point that says so; a record without it, a
    #: swap, a ``save_edit`` write or an editor move gets a neutral sentence (less
    #: detail, never false). Cleared with :attr:`source_in_by_hand` whenever a person
    #: sets or the swap re-picks the in-point. Omit-when-False.
    source_in_by_cutter: bool = False
    #: **Sound level** of this cut's OWN audio (dB), heard only in a render that keeps
    #: the clips' sound (``render(sound="song_and_clips")``): ``0`` as recorded, ``-12``
    #: a quiet room bed under the music, ``-60`` silent. ``None`` (the default) is the
    #: render's default level. A promo plays a soundbite at full level and the rest of
    #: its shots as a bed, so the chatter behind a pose does not compete with the
    #: instructor. Within :data:`SOUND_DB_RANGE`; omit-when-None, like the rest.
    sound_db: "float | None" = None
    #: **J-cut / L-cut** (promo rule 21): this cut's own sound starts :attr:`sound_lead_s`
    #: seconds BEFORE its picture (a J-cut: the voice is heard, then seen) and runs
    #: :attr:`sound_tail_s` seconds AFTER it (an L-cut: the picture moves on, the voice
    #: stays). The extra sound is the clip's own, from before ``clip_in`` and past the
    #: cut's end, laid over the neighbouring cuts' sound; only a render that keeps the
    #: clips' sound hears it. Within ``0..SOUND_OVERLAP_MAX_S``; omit-when-0.
    sound_lead_s: float = 0.0
    sound_tail_s: float = 0.0
    #: **Why this cut** (muvid#20 item 3) — what the ``weighted`` selection knew when it
    #: chose this clip, so a screen can say why and a person can overrule it. Descriptive
    #: only and absent from equality and the hash (they describe how a cut was chosen,
    #: not the cut); every one omits when unset, so an old EDL and an old reader are
    #: unaffected. :attr:`scores`: the mean normalised score of each measured metric over
    #: the span, ``{metric: 0..1}``.
    scores: "dict | None" = field(default=None, hash=False, compare=False)
    #: One sentence in words: the best-scoring video here, the only one covering the
    #: stretch, or kept over a higher-scoring one and why. ``""`` = none given.
    reason: str = field(default="", compare=False)
    #: ``True`` when the selection took this clip although another covering clip scored
    #: higher over the span (a minimum shot length, a switching cost or the run limit
    #: held it), and :attr:`forced_margin` is by how much (composite, ``0..1``) it lost
    #: to that best alternative. Omit-when-False / omit-when-None.
    coverage_forced: bool = field(default=False, compare=False)
    forced_margin: "float | None" = field(default=None, compare=False)

    @property
    def is_gap(self) -> bool:
        return not self.clip_id

    @property
    def is_free(self) -> bool:
        """A free cut (:attr:`source_in` set) — cut to the music, not synced to it."""
        return self.source_in is not None


@dataclass(frozen=True)
class HeldFrame:
    """Which frame a held cut (``AssemblyCut.rate == 0``) freezes: output frame
    ``index`` of a shot read from the cut's ``clip_in`` for ``source_s`` seconds at
    speed ``rate``. The assembler replays that shot's own decode and frame grid, so the
    freeze is the very frame the moving cut showed (muvid#443).

    ``after_look`` counts that frame at the END of the cut's look instead of before it:
    the look runs over the replayed shot and stops on its framing at that frame, for a
    look that moves (muvid#449). A held cut whose own look is declared time-varying (a
    gap filler's) runs that look over the freeze instead."""

    index: int = 0
    rate: float = 1.0
    source_s: float = 0.5
    after_look: bool = False


@dataclass(frozen=True)
class AssemblyCut:
    """A validated cut ready to render: the EDL span + the derived in-point + clip path."""

    song_start: float
    song_end: float
    clip_id: str
    clip_in: (
        float  # seconds into the clip where this span begins (= song_start - offset)
    )
    clip_path: str
    #: Carried through from the EDL entry, unchanged. `derive_cuts` gains no
    #: transition arithmetic: the extra source material a blend needs is measured
    #: in FRAMES at the render fps, which only the assembler knows.
    transition: "Transition | None" = None
    #: Carried through from the EDL entry, unchanged — the assembler compiles these
    #: to a ``crop`` filter, because normalised fractions only become pixels once
    #: you know the source dimensions, which only ffmpeg knows.
    crop: "CropWindow | None" = None
    crop_end: "CropWindow | None" = None
    #: Carried through from the EDL entry, unchanged and already validated — the
    #: ``looks`` seam. The assembler splices it into the ONE filter template both
    #: of its render sites share, so a look lands identically on a solo cut and on
    #: each side of a blended boundary. See :attr:`EdlEntry.look`.
    look: "str | None" = None
    #: Carried through unchanged, and the assembler is its ONE consumer: only it
    #: knows which boundaries become a separate invocation, which is where a
    #: moving look's clock must be carried across (muvid#73, muvid#376). See
    #: :attr:`EdlEntry.look_time_varying` for the measurement.
    look_time_varying: bool = False
    #: Carried through from the EDL entry: the assembler reads ``duration * rate``
    #: seconds of source and retimes it (``setpts``, before ``fps``) onto the span.
    #: What the cut plays at (:func:`clip_rate_of`): its own speed plus its video's clock.
    rate: float = 1.0
    #: The part of ``rate`` that is its video's clock (``FootageAlignment.rate``,
    #: muvid#18), ``1.0`` for a free cut or a video with no drift stored. A cut whose
    #: ``rate`` is only its clock was not retimed by anyone: its own sound still plays,
    #: at that clock (:mod:`muvid.footage.sound`).
    clock: float = 1.0
    #: NOT from the EDL: for a held cut (``rate == 0``,
    #: :func:`muvid.footage.gap_fill.hold_fill`), the frame it freezes. ``None`` on a
    #: held cut means the first frame at or after ``clip_in``.
    held: "HeldFrame | None" = None
    #: NOT from the EDL: this cut's source's colour as the assembler probed it once per
    #: render (:class:`muvid.footage.colour.SourceColour` — the matrix to convert FROM
    #: when the source's tag cannot be trusted, an HDR transfer and its missing tags).
    #: ``None``: ``scale`` reads the frame's own tags.
    source_colour: Any = None
    #: NOT from the EDL: how the assembler tone-maps this cut's HDR source
    #: (a :class:`muvid.footage.colour.ToneMap`, the render's ``tone_map``), set when the
    #: probe says HDR AND this ffmpeg can (:func:`muvid.footage.colour.can_tonemap`);
    #: falsy (``None``) when it does not tone-map.
    source_tonemap: "ToneMap | None" = None
    #: Carried through from the EDL entry: this cut's own sound level in a render
    #: that keeps the clips' sound (:attr:`EdlEntry.sound_db`); ``None`` = default.
    sound_db: "float | None" = None
    #: Carried through from the EDL entry (J/L-cut): see :attr:`EdlEntry.sound_lead_s`.
    sound_lead_s: float = 0.0
    sound_tail_s: float = 0.0

    @property
    def duration(self) -> float:
        return self.song_end - self.song_start

    @property
    def clip_out(self) -> float:
        """Seconds into the clip where this span ends: ``clip_in`` plus the source it
        reads (``duration * rate``). Derived, so it cannot disagree with ``clip_in``."""
        return self.clip_in + self.duration * self.rate

    @property
    def clip_interval(self) -> "ClipInterval":
        """What this cut reads of its clip, as a labelled clip-time interval."""
        from muvid.footage.intervals import ClipInterval

        return ClipInterval(self.clip_in, self.clip_out)

    @property
    def source_duration(self) -> float:
        """Seconds of the clip this cut consumes — its span at its rate."""
        return self.duration * self.rate


def _as_crop(raw, field: str) -> "CropWindow | None":
    """Parse one crop field. RAISES on anything malformed, like the transition read.

    Same reasoning: ``_as_entry`` serves the caller's explicit ``edl=`` argument, and
    dropping a requested framing silently is the bug — a caller who asked for the
    bottom third and got the whole letterboxed frame has no way to tell.
    """
    if raw is None:
        return None
    if isinstance(raw, CropWindow):
        return raw
    try:
        return CropWindow.from_dict(raw)
    except (TypeError, KeyError, ValueError) as exc:
        raise ValueError(
            f"EDL entry {field} is malformed ({raw!r}): it must be an object with "
            "numeric 'x', 'y', 'w' and 'h', as fractions of the source frame."
        ) from exc


def _as_look(raw) -> "str | None":
    """Parse the look field. RAISES on a non-string, like the crop read.

    Same posture and the same reason: ``_as_entry`` serves the caller's explicit
    ``edl=`` argument, so dropping a requested look silently is the bug. The
    *content* of the string is :func:`_validate_look`'s business — this only
    settles the type, because ``validate_edl`` is the ONE gate and a second one
    here would be a second place to keep in agreement.
    """
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(
            f"EDL entry look is malformed ({raw!r}): it must be a string — one "
            "compiled ffmpeg filter chain, as muvid.footage.look emits."
        )
    return raw


def _as_look_time_varying(raw) -> bool:
    """Parse the ``look_time_varying`` flag. RAISES on a non-bool.

    Same posture as the look and crop reads, and here the coercion it refuses is
    the dangerous one: ``bool("false")`` is ``True``, so accepting a string would
    turn a caller writing ``"false"`` into a warning they cannot switch off, and
    ``bool(0)``/``bool("")`` would silently disarm a declaration that was made.
    JSON has real booleans; a caller sending anything else has a bug worth
    hearing about.
    """
    if raw is None:
        return False
    if not isinstance(raw, bool):
        raise ValueError(
            f"EDL entry look_time_varying is malformed ({raw!r}): it must be a "
            "boolean. It says whether the look READS THE CLOCK (a punch-in, a "
            "pan) — true makes the assembler carry the look's clock across "
            "the cut's transitions (muvid#376)."
        )
    return raw


#: The largest slip a cut may carry, either way (s): about one beat at 128 BPM. A
#: slip is a local correction on top of the clip's measured alignment; a shift
#: larger than a beat is a different alignment, which is ``set_offset``'s job.
SLIP_MAX_S = 0.5


#: How far a cut's speed may move from 1, either way: 8 %, a nudge that keeps a
#: dancer looking like themselves. A larger change is a slow-motion or fast-forward
#: effect, a different tool.
RATE_MAX_DEV = 0.08

#: Keep this far (seconds) from a video's first and last frame: phone clips start and
#: stop with the shake of a thumb on the button. Lives here, with the other cut bounds,
#: so the genre can publish all three without importing the cutter (numpy).
EDGE_S = 0.25


def with_pictures(
    aligns: "Sequence[FootageAlignment]", clips: "Sequence[dict]"
) -> "list[FootageAlignment]":
    """``aligns`` with each video's recorded PICTURE length (``picture_s``, from its
    manifest row's ``picture_duration``) — what a free cut is bounded by (muvid#322).
    A clip with none recorded is returned unchanged.

    >>> a = unplaced('c1', 10.0)
    >>> with_pictures([a], [{'clip_id': 'c1', 'picture_duration': 6.0}])[0].picture_s
    6.0
    >>> with_pictures([a], [{'clip_id': 'c1'}])[0].picture_s is None
    True
    """
    recorded = {
        c.get("clip_id"): c["picture_duration"]
        for c in clips
        if c.get("picture_duration") is not None
    }
    return [
        _with_picture(a, recorded[a.clip_id]) if a.clip_id in recorded else a
        for a in aligns
    ]


def _with_picture(a: "FootageAlignment", picture: float) -> "FootageAlignment":
    """``a`` knowing its picture is ``picture`` s long. A placement that overlaps the
    song also loses the part of its coverage past the picture's last frame: the audio
    ran on, the picture did not, and a cut there would freeze (muvid#344)."""
    out = replace(a, picture_s=float(picture))
    if a.source == UNPLACED or not a.overlaps or picture >= a.duration_s:
        return out
    end = max(a.coverage[0], min(a.coverage[1], clip_to_song(a, float(picture))))
    # nothing of the song is left: the clip no longer overlaps it
    return replace(out, coverage=(a.coverage[0], end), overlaps=end > a.coverage[0])


def synced_length(a: "FootageAlignment") -> float:
    """How much of clip ``a`` a SYNCED cut may read: no more than the audio the aligner
    measured and no more than the picture (a cut reads only the picture, ``-an``, so
    past its last frame it would freeze, muvid#344). :func:`free_length` is the free
    cut's: the picture alone.

    >>> synced_length(replace(unplaced('c1', 10.0), picture_s=6.0))
    6.0
    >>> synced_length(replace(unplaced('c1', 10.0), picture_s=12.0))
    10.0
    """
    if a.picture_s is None:
        return a.duration_s
    return min(a.duration_s, a.picture_s)


def synced_song_span(a: "FootageAlignment") -> "tuple[float, float]":
    """The song times a SYNCED cut on clip ``a`` may cover: the first and last moment of
    :func:`synced_length` mapped onto the song through its placement
    (:func:`clip_to_song`, so a drifting clock is followed), unclamped.

    >>> synced_song_span(replace(unplaced('c1', 10.0), offset_s=5.0))
    (5.0, 15.0)
    """
    return clip_to_song(a, 0.0), clip_to_song(a, synced_length(a))


def free_length(a: "FootageAlignment") -> float:
    """How much of clip ``a`` a FREE cut may read: its picture's own length where that
    is recorded, else the placement's ``duration_s``. A free cut reads the picture alone
    (``-an``), so the audio-measured length is the wrong bound for it (muvid#322) — and
    the ONE rule the gate (:func:`placed_as`), the planner and the in-point swap share.

    >>> free_length(unplaced('c1', 10.0))
    10.0
    >>> free_length(replace(unplaced('c1', 10.0), picture_s=6.0))
    6.0
    """
    return a.duration_s if a.picture_s is None else a.picture_s


def clip_in_of(e: "EdlEntry", a: "FootageAlignment") -> float:
    """Where cut ``e`` starts in its clip ``a``'s own time — THE sign convention:
    ``song_to_clip(a, song_start) + slip`` (``song_start - offset + slip`` when no
    drift is stored) — or, for a free cut, ``source_in + slip``, the alignment playing
    no part. UNCLAMPED (a caller checking containment must see a negative in-point);
    :func:`derive_cuts` clamps for the renderer."""
    source_in = getattr(e, "source_in", None)
    if source_in is not None:
        return source_in + getattr(e, "slip_s", 0.0)
    return song_to_clip(a, e.song_start) + getattr(e, "slip_s", 0.0)


def clip_rate_of(e: "EdlEntry", a: "FootageAlignment") -> float:
    """Seconds of clip ``a`` cut ``e`` plays per second of song — what it renders at.

    A cut's own ``rate`` is a nudge relative to staying in sync: ``1.0`` follows its
    clip's placement, which on a video whose clock drifts (``a.rate``, muvid#18) is not
    quite real time. The two add: ``rate + (a.rate - 1)``, so moving a cut's start
    (:func:`with_start`) keeps its footage map without reading the placement. A free cut
    is cut to the music, not to the song's clock: its own rate alone.

    >>> a = FootageAlignment("c", 0.0, 0.9, 300.0, (0.0, 300.0), rate=0.999)
    >>> round(clip_rate_of(EdlEntry(0.0, 4.0, "c"), a), 6)
    0.999
    >>> clip_rate_of(EdlEntry(0.0, 4.0, "c", source_in=1.0), a)
    1.0
    """
    rate = getattr(e, "rate", 1.0)
    if getattr(e, "source_in", None) is not None:
        return rate
    return rate + (_clock(a) - 1.0)


def placed_as(e: "EdlEntry", a: "FootageAlignment") -> "FootageAlignment":
    """The placement cut ``e`` reads its clip ``a`` through — THE free-cut rule.

    An anchored cut reads the clip's own alignment, unchanged. A free cut reads the
    placement it implies itself — offset ``song_start - source_in`` — which it vouches
    for by construction (it claims no sync with the song), so every containment and
    blend check below applies to it with no second code path, and the trust gate has
    nothing to refuse.

    >>> a = unplaced('c1', 10.0)
    >>> e = EdlEntry(song_start=30.0, song_end=34.0, clip_id='c1', source_in=2.0)
    >>> p = placed_as(e, a)
    >>> p.offset_s, p.reliable, p.source, p.duration_s
    (28.0, True, 'free', 10.0)

    A clip whose picture is shorter than its audio bounds a free cut by the picture:

    >>> placed_as(e, replace(a, picture_s=6.0)).duration_s
    6.0
    >>> clip_in_of(e, a)
    2.0
    """
    if getattr(e, "source_in", None) is None:
        return a
    offset = e.song_start - e.source_in
    length = free_length(a)
    return replace(
        a,
        offset_s=offset,
        duration_s=length,
        coverage=(max(0.0, offset), offset + length),
        overlaps=True,
        reliable=True,
        source=FREE,
        rate=1.0,
        drift=None,
    )


def clip_time_at(e: "EdlEntry", a: "FootageAlignment", t: float) -> float:
    """The moment of clip ``a`` cut ``e`` shows at song time ``t`` — the cut's affine
    map, ``clip_in_of(e) + rate * (t - song_start)`` (``rate``: :func:`clip_rate_of`).
    """
    return clip_in_of(e, a) + clip_rate_of(e, a) * (t - e.song_start)


def with_start(e: "EdlEntry", start: float, *, bounded: bool = True) -> "EdlEntry":
    """``e`` starting at song time ``start`` and showing, at every moment it still
    covers, exactly the footage it showed before — its map from song time to clip
    time kept. At speed 1 that is only the new start (the slip carries over); at any
    other speed the slip absorbs ``(rate - 1) * (start - song_start)``. Raises when
    that would take the slip past :data:`SLIP_MAX_S` — unless ``bounded=False``, for a
    render-time window that is never stored."""
    rate = getattr(e, "rate", 1.0)
    if getattr(e, "source_in", None) is not None:
        # A free cut keeps its map by moving its in-point: no slip, so no bound.
        return replace(
            e,
            song_start=float(start),
            source_in=e.source_in + rate * (float(start) - e.song_start),
        )
    slip = e.slip_s + (rate - 1.0) * (float(start) - e.song_start)
    if bounded and abs(slip) > SLIP_MAX_S + _EPS:
        raise ValueError(
            f"moving this cut's start to {start:.3f}s at speed x{rate:.2f} would need a "
            f"slip of {slip:+.3f}s, past +-{SLIP_MAX_S:g}s — set its speed back to x1 first."
        )
    return replace(e, song_start=float(start), slip_s=0.0 if abs(slip) < 1e-9 else slip)


def _as_rate(raw) -> float:
    """A cut's speed: absent/None is 1.0; a number within ``1 +- RATE_MAX_DEV``.
    Raises on anything else, like the other request-side reads."""
    if raw is None:
        return 1.0
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(
            f"EDL entry rate is malformed ({raw!r}): it must be a number (1.0 = as filmed)."
        )
    v = float(raw)
    if not abs(v - 1.0) <= RATE_MAX_DEV + _EPS:
        raise ValueError(
            f"EDL entry rate={v:.3f} is outside {1 - RATE_MAX_DEV:g}..{1 + RATE_MAX_DEV:g}: "
            "a cut's speed is a nudge to put moves on the beat, not a slow-motion effect."
        )
    return v


def _as_slip(raw) -> float:
    """A slip in seconds: absent/None is 0.0; a number within +-:data:`SLIP_MAX_S`.
    Raises on anything else, like the other request-side reads."""
    if raw is None:
        return 0.0
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(
            f"EDL entry slip_s is malformed ({raw!r}): it must be a number of seconds."
        )
    v = float(raw)
    if not abs(v) <= SLIP_MAX_S + _EPS:
        raise ValueError(
            f"EDL entry slip_s={v:.3f} is outside +-{SLIP_MAX_S:g} s: a slip is a local "
            "correction on top of the clip's alignment — move the clip with set_offset instead."
        )
    return v


def _as_entry(e) -> EdlEntry:
    if isinstance(e, EdlEntry):
        return e
    clip_id = e["clip_id"]
    raw = e.get("transition")
    if raw is None:
        transition = None
    else:
        # RAISES on anything malformed, deliberately. `_as_entry` serves the
        # explicit `edl=` argument — a caller's request — where dropping a
        # direction silently is the bug. The lacing bridge's read is the opposite
        # posture (skip, never crash) because that is a browser's output, not a
        # request; the two are not inconsistent, they have different authors.
        try:
            transition = Transition.from_dict(raw)
        except (TypeError, KeyError, ValueError) as exc:
            raise ValueError(
                f"EDL entry transition is malformed ({raw!r}): it must be an "
                "object with a numeric 'duration_s' and an optional 'curve'."
            ) from exc
    return EdlEntry(
        song_start=float(e["song_start"]),
        song_end=float(e["song_end"]),
        # JSON callers write a gap as clip_id: null; internally it is "".
        clip_id="" if clip_id is None else str(clip_id),
        transition=transition,
        crop=_as_crop(e.get("crop"), "crop"),
        crop_end=_as_crop(e.get("crop_end"), "crop_end"),
        look=_as_look(e.get("look")),
        look_time_varying=_as_look_time_varying(e.get("look_time_varying")),
        look_spec=_as_look_spec(e.get("look_spec")),
        slip_s=_as_slip(e.get("slip_s")),
        rate=_as_rate(e.get("rate")),
        source_in=_as_source_in(e.get("source_in")),
        source_in_by_hand=_as_flag(e.get("source_in_by_hand"), "source_in_by_hand"),
        source_in_by_cutter=_as_flag(
            e.get("source_in_by_cutter"), "source_in_by_cutter"
        ),
        sound_db=_as_sound_db(e.get("sound_db")),
        sound_lead_s=_as_sound_overlap(e.get("sound_lead_s"), "sound_lead_s"),
        sound_tail_s=_as_sound_overlap(e.get("sound_tail_s"), "sound_tail_s"),
        scores=_read_scores(e.get("scores")),
        reason=e["reason"] if isinstance(e.get("reason"), str) else "",
        coverage_forced=e.get("coverage_forced") is True,
        forced_margin=_read_margin(e.get("forced_margin")),
    )


def _read_scores(raw) -> "dict | None":
    """The explanation fields describe a cut and never decide one, so unlike the request
    fields a malformed value reads as absent instead of refusing the whole edit."""
    if not isinstance(raw, dict):
        return None
    out = {
        k: float(v)
        for k, v in raw.items()
        if isinstance(k, str)
        and isinstance(v, (int, float))
        and not isinstance(v, bool)
    }
    return out or None


def _read_margin(raw) -> "float | None":
    ok = isinstance(raw, (int, float)) and not isinstance(raw, bool)
    return float(raw) if ok and raw >= 0 else None


#: The levels a cut's own sound may be set to (dB): from silent to a modest boost.
SOUND_DB_RANGE = (-60.0, 12.0)


#: The longest a cut's sound may lead or trail its picture (seconds). Research rule 21
#: puts a J/L-cut at 0.5-1.5 s; past a few seconds it is a different edit.
SOUND_OVERLAP_MAX_S = 3.0


def _as_sound_overlap(raw, name: str) -> float:
    """A J/L-cut overlap: absent/None is 0 (the sound follows the picture); else seconds
    within ``0..SOUND_OVERLAP_MAX_S``. Raises on anything else.

    >>> _as_sound_overlap(None, "sound_lead_s"), _as_sound_overlap(1, "sound_lead_s")
    (0.0, 1.0)
    """
    if raw is None:
        return 0.0
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(
            f"EDL entry {name} is malformed ({raw!r}): it must be a number of seconds."
        )
    v = float(raw)
    if not 0.0 <= v <= SOUND_OVERLAP_MAX_S:
        raise ValueError(
            f"EDL entry {name}={v:g} is outside 0..{SOUND_OVERLAP_MAX_S:g} s."
        )
    return v


def _as_sound_db(raw) -> "float | None":
    """A cut's sound level: absent/None is the render's default; else dB within
    :data:`SOUND_DB_RANGE`. Raises on anything else, like the other request-side reads.

    >>> _as_sound_db(None), _as_sound_db(-12)
    (None, -12.0)
    """
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(
            f"EDL entry sound_db is malformed ({raw!r}): it must be a number of dB."
        )
    v = float(raw)
    lo, hi = SOUND_DB_RANGE
    if not lo <= v <= hi:
        raise ValueError(f"EDL entry sound_db={v:g} is outside {lo:g}..{hi:g} dB.")
    return v


def _as_flag(raw, name: str) -> bool:
    """Parse an optional boolean EDL field. RAISES on a non-bool (``bool("false")`` is
    ``True``, which would arm a flag the caller asked to be off).

    >>> _as_flag(None, 'x'), _as_flag(True, 'x')
    (False, True)
    """
    if raw is None:
        return False
    if not isinstance(raw, bool):
        raise ValueError(
            f"EDL entry {name} is malformed ({raw!r}): it must be true or false."
        )
    return raw


def _as_source_in(raw) -> "float | None":
    """A free cut's in-point: absent/None is an anchored cut; else seconds >= 0.
    Raises on anything else, like the other request-side reads."""
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(
            f"EDL entry source_in is malformed ({raw!r}): it must be a number of "
            "seconds into the clip, or null for a cut synced to the song."
        )
    v = float(raw)
    if not (v >= -_EPS and math.isfinite(v)):
        raise ValueError(
            f"EDL entry source_in={v:.3f} is negative: it is a time in the clip."
        )
    return max(0.0, v)


def _as_look_spec(raw) -> "dict | None":
    """A named look's spec: ``None``, or a JSON object with a string ``name``. Raises
    on anything else, like the other request-side reads."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("name"), str):
        raise ValueError(
            f"EDL entry look_spec is malformed ({raw!r}): it must be an object with a "
            "string 'name' (a named look) and its parameters."
        )
    return dict(raw)


def fit_to_song_end(
    entries: Sequence,
    song_duration: float,
    *,
    tolerance_s: float = SONG_END_TOLERANCE_S,
) -> list[EdlEntry]:
    """``entries`` with every end that overruns ``song_duration`` by at most
    ``tolerance_s`` snapped back to it (muvid#388).

    An entry left with no length by the snap (it lay wholly in the band past the
    song's end, where there is no song to cut to) is dropped. Anything else is
    returned as it was, in order: an entry further out is :func:`validate_edl`'s and
    :func:`fill_gaps`'s to refuse, by name. Both of them call this first, so a stored
    edit and a fresh one are read the same way against the song as it measures now.
    """
    out = []
    for e in (_as_entry(x) for x in entries):
        if song_duration < e.song_end <= song_duration + tolerance_s:
            if song_duration - e.song_start <= _EPS:
                continue
            e = replace(e, song_end=song_duration)
        out.append(e)
    return out


def fill_gaps(
    entries: Sequence, song_duration: float, *, start: float = 0.0
) -> list[EdlEntry]:
    """Make an edit span the WHOLE song by inserting explicit gap entries.

    ``start`` (default 0) and ``song_duration`` bound the span being filled: an edit
    that covers only PART of the song (a named edit's ``span``) fills ``[start,
    song_duration]`` with ``song_duration`` passed as the span's END, and an entry
    outside that span is refused like one outside the song.

    Three holes become gap entries (muvid#21 items 1+2, one mechanism): the head
    (``[0, first.song_start]`` — without this, footage starting at t=5 s silently loses
    the intro), interior holes between consecutive entries, and the tail
    (``[last.song_end, song_duration]``). Entries are sorted by start; overlap and
    containment stay :func:`validate_edl`'s business — call this BEFORE it, never after.

    An empty selection stays empty (an all-black video is not a first cut worth
    rendering silently — the caller decides what "no usable footage" means).

    **A transition blends in from whatever precedes it on the timeline, which after
    this function may be an inserted gap** — i.e. a fade from black. That is a
    consequence worth stating rather than a bug to guard: a transition annotates its
    entry's ENTRANCE, and the entrance is wherever the entry actually starts once the
    edit spans the whole song. So a transition on the caller's first entry is
    REJECTED when footage starts at t=0 (nothing precedes it) and becomes a fade-in
    from black when it does not (the head gap precedes it). Both follow from the same
    rule; the tests pin both so the coherence stays deliberate.
    """
    ordered = sorted(
        fit_to_song_end(entries, song_duration), key=lambda e: e.song_start
    )
    if not ordered:
        return []
    # Range-check the CALLER's entries before inserting anything: a bogus span (say
    # [32, 35] of a 30 s song) would otherwise make validate_edl report the failure on
    # the phantom gap inserted to reach it — an entry the caller never wrote. Note the
    # entries are also SORTED here: an out-of-order list is normalised, not rejected.
    for e in ordered:
        if e.song_start < start - _EPS or e.song_end > song_duration + _EPS:
            raise ValueError(
                f"EDL entry [{e.song_start:.3f}, {e.song_end:.3f}] is outside the "
                f"{'span' if start else 'song'} [{start:g}, {song_duration:.3f}]"
            )
    out: list[EdlEntry] = []
    cursor = float(start)
    for e in ordered:
        if e.song_start - cursor > _EPS:
            out.append(EdlEntry(cursor, e.song_start, ""))
        out.append(e)
        cursor = max(cursor, e.song_end)
    if song_duration - cursor > _EPS:
        out.append(EdlEntry(cursor, song_duration, ""))
    return out


def validate_edl(
    edl: Sequence,
    alignments: Sequence[FootageAlignment],
    song_duration: float,
    *,
    canvas: "tuple[int, int]" = DFLT_LOOK_CANVAS,
    allow_unreliable: bool = False,
) -> list[EdlEntry]:
    """Validate an EDL (from a strategy OR a caller) — the ONE gate before any cutting.

    Enforces, raising ``ValueError`` with a specific message otherwise:

    - non-empty; every non-gap ``clip_id`` is a known alignment;
    - each span is positive and lies within ``[0, song_duration]`` — an end at most
      :data:`SONG_END_TOLERANCE_S` past it is first snapped to it
      (:func:`fit_to_song_end`, muvid#388), so the RETURNED entries can end earlier
      than the ones passed in;
    - spans are in ascending order and **non-overlapping**;
    - spans are **contiguous** (gapless) — a hole must be an explicit gap entry
      (``clip_id`` empty/null, rendered as fill), which :func:`fill_gaps` inserts; an
      *implicit* hole is still an error, so nothing goes missing silently;
    - each non-gap span lies within its clip's aligned coverage, AND the derived
      ``clip_in = song_start - offset`` satisfies ``0 <= clip_in`` and
      ``clip_in + span_duration <= clip_duration`` (the clip actually contains that span);
    - a ``look`` (the ``looks`` seam) names only filters in :data:`LOOK_FILTERS`,
      is ONE lexically-closed linear filter chain, names no container input, is
      not on a gap, sets only options :data:`_LOOK_GEOMETRY_FILTERS` classifies on
      the four filters that can change the output frame, and asks for a frame no
      more than :data:`MAX_LOOK_SCALE` times ``canvas`` — see
      :func:`_validate_look`, which is the trust boundary for a caller-supplied
      filter string;
    - ``look_time_varying`` is a boolean, and is not set on an entry with no
      ``look`` (a declaration about a look that is not there is a request that
      cannot be honoured);
    - every non-gap entry cuts to a clip whose alignment the aligner VOUCHES for
      (``FootageAlignment.reliable``), unless ``allow_unreliable=True`` — see
      :class:`UnreliableAlignmentError`. This is a trust check rather than a
      structural one, so it runs LAST: an EDL that does not even parse should be
      reported as the malformed EDL it is, not blamed on the footage;
    - a :class:`Transition` is on an entry that HAS a predecessor, names a known curve,
      is at least :data:`MIN_TRANSITION_S` long, fits in song time counting BOTH
      transitions an entry can carry, and fits in each side's aligned coverage — see
      :func:`_validate_transition`.

    ``canvas`` is the DELIVERY canvas the assembler will render onto — the only
    thing a look's output frame can honestly be bounded against, since the look is
    spliced after the assembler's own ``scale``/``pad`` onto it. Every muvid path
    passes the real one; :data:`DFLT_LOOK_CANVAS` covers a direct caller and is
    the loosest bound rather than an absent one.

    Returns the normalized list of :class:`EdlEntry`.
    """
    w, h = int(canvas[0]), int(canvas[1])
    if w <= 0 or h <= 0:
        raise ValueError(
            f"canvas must be positive, got {canvas[0]}x{canvas[1]}. It is the "
            "delivery size a look's output frame is bounded against."
        )
    canvas = (w, h)
    # an end a re-measure of the song moved by a few ms is the song's end (muvid#388)
    entries = fit_to_song_end(edl, song_duration)
    if not entries:
        raise ValueError("EDL is empty — nothing to assemble.")
    # Count FOOTAGE cuts only: fill_gaps can as much as double the entry count with gap
    # entries the caller never wrote, and being told "502 entries" after submitting 251
    # is undiagnosable. Gaps are structurally bounded by footage cuts + 1, so the total
    # work stays bounded by ~2x the cap either way.
    n_cuts = sum(1 for e in entries if not e.is_gap)
    if n_cuts > MAX_EDL_ENTRIES:
        raise ValueError(
            f"EDL has {n_cuts} footage cuts; the {MAX_EDL_ENTRIES}-cut limit is exceeded"
        )
    by_id = {a.clip_id: a for a in alignments}

    prev_end = None
    prev: EdlEntry | None = None
    for i, e in enumerate(entries):
        if not e.is_gap and e.clip_id not in by_id:
            raise ValueError(
                f"EDL entry {i} references unknown clip {e.clip_id!r}; "
                f"known: {sorted(by_id)}"
            )
        if e.song_end - e.song_start <= _EPS:
            raise ValueError(
                f"EDL entry {i} has a non-positive span [{e.song_start}, {e.song_end}]"
            )
        if e.song_start < -_EPS or e.song_end > song_duration + _EPS:
            raise ValueError(
                f"EDL entry {i} span [{e.song_start:.3f}, {e.song_end:.3f}] is outside "
                f"the song [0, {song_duration:.3f}]"
            )
        if prev_end is not None:
            if e.song_start < prev_end - _EPS:
                raise ValueError(
                    f"EDL entry {i} overlaps the previous span (starts {e.song_start:.3f} "
                    f"< {prev_end:.3f})"
                )
            if e.song_start > prev_end + _EPS:
                raise ValueError(
                    f"EDL has a gap before entry {i}: [{prev_end:.3f}, {e.song_start:.3f}] "
                    "is covered by no entry. A span with no footage must be an explicit "
                    "gap entry (clip_id null) — fill_gaps() inserts them."
                )
        if e.is_gap and e.slip_s:
            raise ValueError(
                f"EDL entry {i}: a gap has no footage to slip (slip_s={e.slip_s:g})."
            )
        if e.is_gap and e.rate != 1.0:
            raise ValueError(
                f"EDL entry {i}: a gap has no footage to speed up (rate={e.rate:g})."
            )
        if e.is_gap and e.source_in is not None:
            raise ValueError(
                f"EDL entry {i}: a gap has no footage to start at (source_in={e.source_in:g})."
            )
        if not e.is_gap:
            a = placed_as(e, by_id[e.clip_id])
            if not _clip_contains(a, e.song_start, e.song_end, e.slip_s, e.rate):
                slipped = (
                    f" once slipped by {e.slip_s:+.3f} s at speed x{e.rate:.2f} (the cut "
                    f"reads clip time [{clip_in_of(e, a):.3f}, "
                    f"{clip_in_of(e, a) + _span(e) * clip_rate_of(e, a):.3f}] — reduce "
                    "the slip, "
                    "the speed or the span)"
                    if e.slip_s or e.rate != 1.0
                    else ""
                )
                raise ValueError(
                    f"EDL entry {i}: clip {e.clip_id!r} does not contain song span "
                    f"[{e.song_start:.3f}, {e.song_end:.3f}] (its coverage is "
                    f"[{a.coverage[0]:.3f}, {a.coverage[1]:.3f}]){slipped}"
                    f"{_picture_note(a)}."
                )
        if e.transition is not None:
            _validate_transition(i, e, prev, by_id)
        if e.crop is not None or e.crop_end is not None:
            _validate_crop(i, e)
        if e.look is not None:
            _validate_look(i, e, canvas)
        elif e.look_spec is not None:
            raise ValueError(
                f"EDL entry {i} names a look ({e.look_spec.get('name')!r}) but carries "
                "no look to render — the spec describes a look, it is not one."
            )
        elif e.look_time_varying:
            raise ValueError(
                f"EDL entry {i} sets look_time_varying but carries no look. The "
                "flag says whether THE LOOK reads the clock; with no look there "
                "is nothing for it to describe, and the warning it arms would "
                "never fire — a direction that quietly does nothing."
            )
        if e.source_in_by_hand and e.source_in is None:
            raise ValueError(
                f"EDL entry {i} sets source_in_by_hand but has no source_in: the flag "
                "says who chose the part of the video, and an anchored cut has none."
            )
        if e.source_in_by_cutter and e.source_in is None:
            raise ValueError(
                f"EDL entry {i} sets source_in_by_cutter but has no source_in: the flag "
                "says who chose the part of the video, and an anchored cut has none."
            )
        if e.source_in_by_cutter and e.source_in_by_hand:
            raise ValueError(
                f"EDL entry {i} sets both source_in_by_cutter and source_in_by_hand: "
                "one chose the part of the video, not both."
            )
        prev_end = e.song_end
        prev = e
    if not allow_unreliable:
        _refuse_unvouched(entries, by_id)
    return entries


def _refuse_unvouched(entries: Sequence[EdlEntry], by_id: dict) -> None:
    """Raise :class:`UnreliableAlignmentError` if the edit cuts to an unvouched clip.

    Split out only for length; it is part of :func:`validate_edl`, which remains
    the ONE gate. Reports EVERY offending clip at once rather than the first —
    a caller re-aligning a shoot wants the list, and telling them about one clip
    at a time makes a three-camera shoot three round trips.
    """
    seen: set[str] = set()
    unvouched: list[FootageAlignment] = []
    for e in entries:
        if e.is_gap or e.is_free or e.clip_id in seen:
            continue
        seen.add(e.clip_id)
        a = by_id[e.clip_id]
        if not a.reliable:
            unvouched.append(a)
    if unvouched:
        raise UnreliableAlignmentError(unvouched)


#: The span had no alternative: nothing the aligner vouches for covers it at all. The
#: honest answer is a gap, and the remedy is to re-align or re-shoot.
NO_VOUCHED_COVERAGE = "no_vouched_coverage"

#: A vouched clip DOES cover the span and the strategy cut to an unvouched one anyway —
#: so the loss is the SELECTOR's, not the footage's. The two are separate values because
#: they were measured to be separate events and they have different remedies: this one
#: says try another strategy or another selection config. ``weighted`` produces it
#: structurally — see :func:`_absorb_neighbour`, which repairs the repairable half.
UNVOUCHED_SELECTION = "unvouched_selection"

#: Every reason :func:`exclude_unvouched` can give, for a caller matching on the value.
EXCLUSION_REASONS = (NO_VOUCHED_COVERAGE, UNVOUCHED_SELECTION)


@dataclass(frozen=True)
class ExcludedSpan:
    """One span an AUTO-selected edit gave up rather than cut to unvouched footage (muvid#88).

    A typed record, not a log line: it is returned to the caller (and over the MCP wire),
    because "your video is shorter than the song" is only actionable next to *which* clip
    was set aside, *where*, and *on what numbers*. The numbers are the same three
    :func:`vouches_for` reached its verdict on, so the report and the gate can never
    disagree about why. ``song_verdict`` is the fingerprint's second opinion (muvid#251),
    which can set a span aside while those three numbers pass (judged when reported).
    """

    clip_id: str
    song_start: float
    song_end: float
    reason: str = NO_VOUCHED_COVERAGE
    confidence: float = 0.0
    support: float | None = None
    margin: float | None = None
    song_verdict: str | None = None

    def to_dict(self) -> dict:
        """JSON-ready. ``support``/``margin`` stay ``None`` — "not measured" is not zero;
        ``song_verdict`` is left out when there is no fingerprint."""
        heard = {"song_verdict": self.song_verdict} if self.song_verdict else {}
        return {
            "clip_id": self.clip_id,
            "song_start": self.song_start,
            "song_end": self.song_end,
            "reason": self.reason,
            "confidence": self.confidence,
            "support": self.support,
            "margin": self.margin,
            **heard,
        }


def exclude_unvouched(
    edl: Sequence,
    alignments: Sequence[FootageAlignment],
) -> "tuple[list[EdlEntry], list[ExcludedSpan]]":
    """Set aside the spans of an AUTO edit whose only footage is unvouched (muvid#88).

    The auto path's recovery, and deliberately NOT a second gate. A strategy already
    prefers a vouched clip wherever one covers the span (see
    :mod:`muvid.footage.strategy`), so an unvouched entry surviving into its output means
    exactly one thing: **nothing else covered that span**. This drops those entries, which
    :func:`fill_gaps` then turns into explicit gap entries — the encoding muvid already
    uses for "no footage here" — and returns them as :class:`ExcludedSpan` records so the
    loss is reported rather than silent.

    Run it BEFORE :func:`fill_gaps` and pass the result through :func:`validate_edl` as
    usual. It is a transform, not a verdict: it re-decides nothing about trust (it reads
    ``FootageAlignment.reliable``, which :func:`vouches_for` set) and it refuses nothing —
    :func:`validate_edl` remains the ONE gate.

    **It declines to empty the edit, and that is what keeps the refusal alive.** If every
    footage entry would be excluded, the original list is returned unchanged with an empty
    excluded list, so :func:`validate_edl` sees an edit that still cuts to unvouched clips
    and raises :class:`UnreliableAlignmentError` exactly as before. A shoot where nothing
    is trustworthy must not come back as a black video reported as success — that is the
    plausible-artifact failure muvid#59 is about, one level up. A *smaller* edit is a
    recovery; an *empty* one is the same wrong answer wearing a coverage report.

    **A gap is the last resort, not the first.** Before dropping an entry it is offered
    to its neighbours: if the cut on either side is a vouched clip that ALREADY covers the
    span, the span is absorbed into that cut instead. That case is not hypothetical and it
    is not the aligner's fault — ``weighted``'s DP produces it structurally. Its
    transition window is capped at ``max_seg_s`` (4x ``l_max``, a performance bound) and
    consecutive segments must be different clips, so a single vouched take longer than the
    cap CANNOT be one segment and the optimizer is forced to cut away and back. Measured
    on a 60 s song under the DEFAULT config, a 2 s opener plus one 58 s vouched clip
    yields ``[(0,2,O), (2,34,V), (34,36,BAD), (36,60,V)]`` — and gapping that 2 s would
    punch an avoidable black hole through the middle of a continuous take, blamed on an
    alignment that had nothing to do with it. A caller-raised ``l_max_overrun_penalty``
    does the same thing at every ``l_max`` boundary. Absorbing loses nothing: the frames
    come from a clip the aligner vouches for, which the caller's own edit already used on
    both sides, and ``validate_edl`` re-checks containment afterwards either way.

    Absorption is refused into a cut whose meaning depends on its length or on the
    boundary it starts at — one carrying a ``transition``, a ``crop_end`` pan or a
    ``look`` — and across a following ``transition``, since the blend's other side would
    change clip underneath it. Strategies emit none of those, so the auto path always
    absorbs; a hand-written EDL degrades to the gap rather than to a silently restretched
    pan.

    Returns ``(entries, excluded)``.
    """
    by_id = {a.clip_id: a for a in alignments}
    entries = [_as_entry(e) for e in edl]
    kept: list[EdlEntry] = []
    excluded: list[ExcludedSpan] = []
    for i, e in enumerate(entries):
        a = None if e.is_gap else by_id.get(e.clip_id)
        if a is None or a.reliable or e.is_free:
            kept.append(e)
            continue
        if _absorb_neighbour(e, kept, entries, i, by_id):
            continue
        excluded.append(
            ExcludedSpan(
                clip_id=e.clip_id,
                song_start=e.song_start,
                song_end=e.song_end,
                reason=_exclusion_reason(e, alignments),
                confidence=a.confidence,
                support=a.support,
                margin=a.margin,
                song_verdict=judge_song_match(a.song_match),
            )
        )
    if not any(not e.is_gap for e in kept):
        return entries, []
    return _coalesce_absorbed(kept), excluded


def _picture_note(a: "FootageAlignment") -> str:
    """Say so when the PICTURE, not the audio, is what ends the clip (muvid#344): the
    refusal then names both lengths instead of an audio figure that looks long enough.

    >>> _picture_note(replace(unplaced('c1', 8.0), picture_s=2.0))
    ' (its picture ends at 2.000 s although its audio runs to 8.000 s)'
    >>> _picture_note(unplaced('c1', 8.0))
    ''
    """
    if a.picture_s is None or a.picture_s >= a.duration_s - _EPS:
        return ""
    return (
        f" (its picture ends at {a.picture_s:.3f} s although its audio runs to "
        f"{a.duration_s:.3f} s)"
    )


def _clip_contains(
    a: FootageAlignment,
    start: float,
    end: float,
    slip: float = 0.0,
    rate: float = 1.0,
) -> bool:
    """Does clip ``a`` actually hold the song span ``[start, end]`` (read ``slip`` s
    later, for a slipped cut, and at speed ``rate``)?

    The containment arithmetic :func:`validate_edl` enforces, in one place so a caller
    that reshapes an edit (:func:`exclude_unvouched`) tests exactly what the gate will.
    A cut at speed ``rate`` consumes ``span * rate`` seconds of its clip — the rule a
    rate-blind check gets wrong in the direction that validates clean and renders
    past the end of the clip. ``rate`` is the cut's own; a drifting placement's clock
    is added as :func:`clip_rate_of` adds it.
    """
    clip_in = song_to_clip(a, start) + slip
    consumed = (end - start) * (rate + (_clock(a) - 1.0))
    return clip_in >= -_EPS and clip_in + consumed <= synced_length(a) + _EPS


def _absorbable(e: "EdlEntry | None", by_id: dict) -> bool:
    """Is ``e`` a plain vouched cut that can simply be made longer?"""
    if e is None or e.is_gap or e.clip_id not in by_id:
        return False
    if not by_id[e.clip_id].reliable:
        return False
    # A slipped or sped-up cut is not "plain": stretching it over a neighbour's span
    # would carry its timing into footage somebody set for the neighbour.
    return (
        e.transition is None
        and e.crop_end is None
        and e.look is None
        and not e.slip_s
        and e.rate == 1.0
        and not e.is_free
    )


def _absorb_neighbour(e, kept: list, entries: list, i: int, by_id: dict) -> bool:
    """Hand ``e``'s span to a vouched neighbour that already covers it; ``True`` if done.

    Tries the preceding cut first (extend its end), then the following one (extend its
    start), which is what turns ``weighted``'s forced cut-away-and-back into the single
    long take it should have been. Mutates ``kept``/``entries`` in place — ``entries[i+1]``
    is rewritten so the extension is visible when the loop reaches it.
    """
    prev = kept[-1] if kept else None
    nxt = entries[i + 1] if i + 1 < len(entries) else None
    # Absorbing into `prev` leaves the boundary at `e.song_end` in place but changes the
    # clip on its left, so a blend hanging off it would be blending from somewhere else.
    if (
        _absorbable(prev, by_id)
        and (nxt is None or nxt.transition is None)
        and _clip_contains(by_id[prev.clip_id], prev.song_start, e.song_end)
    ):
        kept[-1] = replace(prev, song_end=e.song_end)
        return True
    if _absorbable(nxt, by_id) and _clip_contains(
        by_id[nxt.clip_id], e.song_start, nxt.song_end
    ):
        entries[i + 1] = replace(nxt, song_start=e.song_start)
        return True
    return False


def _coalesce_absorbed(entries: list) -> list:
    """Merge adjacent cuts absorption left identical and touching — one take, one entry.

    Only where every field but the span agrees, so two differently-graded cuts of one clip
    stay two cuts.
    """
    out: list[EdlEntry] = []
    for e in entries:
        prev = out[-1] if out else None
        if (
            prev is not None
            and not e.is_gap
            and prev.clip_id == e.clip_id
            and abs(prev.song_end - e.song_start) <= _EPS
            and e.transition is None
            and (prev.crop, prev.crop_end, prev.look, prev.look_time_varying, prev.rate)
            == (e.crop, e.crop_end, e.look, e.look_time_varying, e.rate)
            # The second cut's footage must CONTINUE the first's, or joining them
            # would jump: at speed 1 that is an equal slip; at any other speed the
            # slip the first cut would have at the second's start.
            and _continues(prev, e)
        ):
            out[-1] = replace(prev, song_end=e.song_end)
        else:
            out.append(e)
    return out


def _continues(prev: "EdlEntry", e: "EdlEntry") -> bool:
    """Does ``e`` show exactly the footage ``prev`` would, were ``prev`` longer?"""
    if prev.is_free != e.is_free:
        return False
    try:
        moved = with_start(prev, e.song_start)
    except ValueError:
        return False
    if e.is_free:
        return (
            abs(moved.source_in - e.source_in) <= _EPS
            and abs(moved.slip_s - e.slip_s) <= _EPS
            and prev.source_in_by_hand == e.source_in_by_hand
            and prev.source_in_by_cutter == e.source_in_by_cutter
        )
    return abs(moved.slip_s - e.slip_s) <= _EPS


def _exclusion_reason(e, alignments: Sequence[FootageAlignment]) -> str:
    """Whose loss was it — the footage's, or the selector's?

    :data:`UNVOUCHED_SELECTION` when some vouched clip could have held the span and the
    strategy did not use it (after absorption, that means a non-adjacent one). Reporting
    both as :data:`NO_VOUCHED_COVERAGE` would tell a caller to re-shoot footage they
    already have.
    """
    for a in alignments:
        if a.reliable and _clip_contains(a, e.song_start, e.song_end):
            return UNVOUCHED_SELECTION
    return NO_VOUCHED_COVERAGE


def _span(e: EdlEntry) -> float:
    return e.song_end - e.song_start


def _validate_crop(i, e) -> None:
    """The four things a crop has to satisfy. Raises ``ValueError``.

    Split out only for length; it is part of :func:`validate_edl`, which remains
    the ONE gate. Nothing else may check these.
    """
    if e.crop is None:
        raise ValueError(
            f"EDL entry {i} has crop_end but no crop. crop_end is where the window "
            "MOVES TO; without a starting window there is nothing to move."
        )
    for name, c in (("crop", e.crop), ("crop_end", e.crop_end)):
        if c is None:
            continue
        if c.w <= 0 or c.h <= 0:
            raise ValueError(
                f"EDL entry {i}: {name} has a non-positive size ({c.w}x{c.h}). "
                "A crop window is a fraction of the source frame, so w and h must "
                "be > 0."
            )
        if c.x < -_EPS or c.y < -_EPS or c.x + c.w > 1 + _EPS or c.y + c.h > 1 + _EPS:
            raise ValueError(
                f"EDL entry {i}: {name} ({c.x:.3f}, {c.y:.3f}, {c.w:.3f}, {c.h:.3f}) "
                "falls outside the source frame. These are FRACTIONS: x, y >= 0 and "
                "x+w, y+h <= 1."
            )
    if e.is_gap:
        raise ValueError(
            f"EDL entry {i} is a gap but carries a crop. A gap has no source frame "
            "to take a rectangle out of — the assembler fills it synthetically."
        )
    if e.crop_end is not None and (
        abs(e.crop_end.w - e.crop.w) > _EPS or abs(e.crop_end.h - e.crop.h) > _EPS
    ):
        # `crop` cannot vary its output size at all: `w` and `h` are evaluated ONCE,
        # at configure time, when `t` is still NAN. So a window that CHANGES SIZE
        # across the cut either refuses to configure or — the quiet, dangerous case —
        # exits 0 and renders every frame at one wrong size. (It does not re-init per
        # frame; an earlier version of this comment said so, and also blamed the same
        # non-existent behaviour on `zoompan`, which can in fact resize.)
        # A push-in is expressed as a different fixed window on the next cut.
        raise ValueError(
            f"EDL entry {i}: crop_end must be the same SIZE as crop "
            f"({e.crop.w:.3f}x{e.crop.h:.3f}, got {e.crop_end.w:.3f}x{e.crop_end.h:.3f}). "
            "crop_end pans the window; it does not resize it. A window that "
            "GROWS is a punch-in: express it as a `look` (muvid.footage.look."
            "punch_in), which compiles to `zoompan` — the one filter that can."
        )


#: Characters a look fragment may not carry as SYNTAX. Each turns the fragment
#: from a filter *chain* into a filter *graph*, and the assembler splices it into
#: a larger chain with commas — so ``a,b;c,d`` spliced into ``X,<frag>,Y`` becomes
#: a different graph than either side wrote. ``[`` and ``]`` are how a graph names
#: a pad, which is also how it would reach a second decoder (``[1:v]``) and take
#: the bounded-memory invariant with it. ``looks`` escapes all three with a single
#: backslash (verified against ``looks.escape_filter_value``), so an escaped one
#: inside a path stays legal and only a bare one is refused.
_LOOK_FORBIDDEN = "[];"

#: The filters a ``look`` may name. **An allowlist, because a look is executable
#: ffmpeg arriving from a remote caller.**
#:
#: ``assemble_music_video`` is a live MCP tool on the per-caller reelee AV
#: connector and its ``edl`` argument is free-form dicts, so this string is
#: attacker-supplied input to a process that can write the host's filesystem.
#: Measured, on this branch before the allowlist existed: a look of
#: ``metadata=mode=print:file=<any path the renderer can write>`` passed the gate,
#: rendered normally, returned a success payload, and truncated the named file to
#: zero bytes. ``deshake=filename=`` is a second, structurally different write
#: primitive; ``movie=``/``amovie=`` open an unaccounted container; ``sendcmd``,
#: ``signature``, ``ssim`` and ``psnr`` each name a file of their own.
#:
#: A blocklist cannot close that — there are ~481 filters and the dangerous ones
#: have nothing lexical in common. So the rule is the one this module already uses
#: for :data:`TRANSITION_CURVES` and that ``an``'s camera table uses for moves:
#: **a curated vocabulary we own, refused at the gate rather than discovered as an
#: ffmpeg side effect three stages later.**
#:
#: Two groups, and the split is the maintenance rule:
#:
#: - **Compiled** — every filter the two compilers on this seam can emit:
#:   :mod:`muvid.footage.look` (``zoompan``/``crop``/``scale``/``setpts``, via
#:   ``looks.compile_motion``) and ``looks``' registered ffmpeg implementations
#:   (their declared ``ImplRef.requires_filters``). This set is *pinned against
#:   ``looks`` by a test*, deliberately rather than derived from it at import
#:   time: deriving would let a new ``looks`` effect widen muvid's remote-input
#:   surface silently, where the test makes it a decision someone records here.
#: - **Hand-authored** — ``hue``, the one filter this repo's own docstrings reach
#:   for and nothing compiles. It is LGPL, takes no path, and is what a person
#:   writes when they want "desaturate that shot".
#:
#: **What earns a place here**, and it is checked by
#: ``tests/test_edl_look.py::test_no_allowlisted_filter_can_name_a_file``: the
#: filter must declare no filesystem-path option at all. ``lut3d``'s ``file`` is
#: the single recorded exception (:data:`_LOOK_FILE_OPTIONS`) — it *loads* a
#: ``.cube``, which is how ``looks``' flagship grade reaches its LUT, and it reads
#: rather than writes (a cube ``looks.materialize`` builds must land in
#: :func:`muvid.paths.lut_dir` — pass ``into=`` — and be named relative to it, to pass
#: muvid#252's rule). Nothing
#: else may name a path, so adding a filter here is a
#: two-place edit and the second place is a measurement of the real binary.
#:
#: **The frame size an allowlisted filter may ask for is bounded separately**
#: (muvid#75) — see :data:`_LOOK_GEOMETRY_FILTERS` and :data:`MAX_LOOK_SCALE`.
#: The allowlist is a vocabulary; it says nothing about the PARAMETERS a member
#: is given, and one of those parameters is memory. Nor is a size bound a bound
#: on the OPTIONS that set a size: ``pad``'s ``aspect`` and ``scale``'s
#: ``force_original_aspect_ratio`` both move the frame while declaring no
#: dimension a bound can read, so the four filters that can change the output
#: geometry are allowlisted per OPTION as well as by name.
#:
#: **``lut3d=file=`` is confined separately** (muvid#244, muvid#252): before that it
#: would *attempt* to open any path the renderer could read, and load a cube of any
#: size. :func:`_validate_look_luts` now allows only a LUT NAME — the cube's path
#: relative to :func:`muvid.paths.lut_dir` — and the assembler resolves it there and
#: checks ``LUT_3D_SIZE`` at most :data:`muvid.footage.luts.MAX_LUT_SIZE` (:mod:`muvid.footage.luts`).
LOOK_FILTERS = frozenset(
    {
        # -- compiled: muvid.footage.look, via looks.compile_motion --
        "zoompan",
        "crop",
        "scale",
        "setpts",
        # -- compiled: looks' registered ffmpeg implementations --
        "bilateral",
        "boxblur",
        "colorchannelmixer",
        "colorlevels",
        "eq",
        "gblur",
        "lut3d",
        "lutrgb",
        "lutyuv",
        "unsharp",
        # `null` and `pad` are emitted by ``looks``' geometry effects and declared
        # by NONE of them: ``fill``/``fit``/``stretch`` each declare
        # ``requires_filters=("scale",)`` and then compile to `null` when the
        # target already IS the clip size, and to `scale,pad=…` when it
        # letterboxes. Found by COMPILING every effect, not by reading the
        # registry — which is why the drift test is a floor on this set and not a
        # definition of it, and why looks' declaration is worth fixing upstream.
        "null",
        "pad",
        # -- compiled: looks 0.0.23 (grain, vignette, colorbalance) --
        # ``curves``, ``halation``, ``gate_weave`` and ``ripple`` are NOT here, deliberately
        # (see :data:`LOOKS_EFFECTS_NOT_OFFERED`): a look compiling to one is
        # refused at this gate, by filter or by option.
        "colorbalance",
        "noise",
        "vignette",
        # -- hand-authored --
        "hue",
    }
)

#: ``looks`` effects muvid's gate does not offer, each with why. A look naming one
#: is refused at the gate by filter name; the drift tests read this table so the
#: omission is recorded rather than a failure. Revisit with a person (muvid#180).
LOOKS_EFFECTS_NOT_OFFERED = {
    "curves": "`curves` has `plot=`, which WRITES a script to a path the caller "
    "names (the `metadata=file=` class this allowlist exists to stop), and "
    "`psfile=`, which reads one. Never allow it by name",
    "halation": "compiles to split/blend with pad labels, which the "
    "one-linear-chain rule refuses",
    "ripple": "compiles to split/blend with pad labels around a `geq` (looks "
    "0.0.38), which the one-linear-chain rule refuses; `geq` is a per-pixel "
    "expression, not yet costed in the memory budget",
    "region": "compiles to split/pixelize/blend with pad labels (looks 0.0.44), "
    "which the one-linear-chain rule refuses; the tracked box it needs is not "
    "something a cut's look can carry yet",
    "gate_weave": "compiles to `crop=...:exact=1`, an option the geometry table "
    "does not classify, and to `setsar`, which is not offered; its "
    "`scale=w=iw+4` is a size expression the frame bound refuses besides",
}


def looks_effects_offered() -> list[str]:
    """The ``looks`` effects a look can reach through this gate, sorted."""
    import looks

    return sorted(set(looks.effects()) - set(LOOKS_EFFECTS_NOT_OFFERED))


#: The only ``(filter, option)`` pair on :data:`LOOK_FILTERS` allowed to name a
#: path, with the reason it is allowed: ``lut3d`` LOADS a ``.cube``, which is the
#: whole of ``looks``' ``lut3d``/``gradient_map`` effect, and loading is a read.
_LOOK_FILE_OPTIONS = {("lut3d", "file")}


class _FilterOptions(NamedTuple):
    """Which options a look may set on one geometry-capable filter."""

    #: option name -> the axis it sets: ``"width"``, ``"height"``, or ``"size"``
    #: (a single ``WxH``). Bounded against the canvas.
    sizes: "dict[str, str]"
    #: accepted and not bounded — measured not to move the output frame.
    free: frozenset
    #: the leading UNNAMED slots a look may fill, in libavfilter's order. Short
    #: on purpose: a positional past the end is REFUSED, never dropped.
    positional: tuple


#: Which options a look may set on a filter that can change the OUTPUT FRAME
#: GEOMETRY — an allowlist, the same shape and for the same reason
#: :data:`LOOK_FILTERS` is one, and the correction of the first pass at muvid#75.
#:
#: **The first pass listed the options that SET a size and read the rest as
#: nothing, which is a blocklist wearing an allowlist's clothes** — and it leaked
#: twice, both bigger than the ``scale=8000:8000`` it refused. Measured on a
#: 1920x1080 canvas with the exact ``-vf`` the assembler builds, 3 frames,
#: ``/usr/bin/time -l`` peak RSS:
#:
#: ==========================================================  ============  =========
#: fragment                                                    frame         peak RSS
#: ==========================================================  ============  =========
#: (look at canvas size)                                       1920x1080      110 MB
#: ``scale=7680:4320`` — the bound's own stated worst case      7680x4320      268 MB
#: ``scale=8000:8000`` — REFUSED, the case muvid#75 named       8000x8000      403 MB
#: ``pad=w=1920:h=1080:aspect=1/30``                           1920x57600      590 MB
#: ``crop=w=1920:h=200,scale=w=7680:h=4320:``
#: ``force_original_aspect_ratio=increase``                    41472x4320      941 MB
#: ==========================================================  ============  =========
#:
#: Both leaks declare nothing the old table could read: ``pad``'s ``aspect``
#: grows w *or* h to satisfy a ratio, so both dimensions can sit AT canvas size;
#: ``scale``'s ``force_original_aspect_ratio`` derives the frame from the input
#: aspect, which a preceding ``crop`` makes extreme, so both dimensions can sit
#: exactly ON the bound. A third, ``force_divisible_by``, only acts in
#: combination with the second — which is why a one-option-at-a-time sweep
#: cannot find it and the table is an allowlist instead.
#:
#: **How this list was arrived at**, because "we named the levers we thought of"
#: is what produced the first pass: for every option of every one of the 17
#: filters in :data:`LOOK_FILTERS`, read out of ``ffmpeg -h filter=<name>``, a
#: value of the option's declared type was rendered from a 64x48 source in three
#: contexts — alone, beside a size, and beside a size AND
#: ``force_original_aspect_ratio`` — and the produced frame compared to the
#: fragment's own baseline. On ffmpeg 9.0.1 and 6.1.6 alike the frame moves for
#: exactly these: ``crop``'s ``out_w``/``w``/``out_h``/``h``, ``pad``'s
#: ``width``/``w``/``height``/``h``/``aspect``, ``scale``'s
#: ``w``/``width``/``h``/``height``/``size``/``s``/
#: ``force_original_aspect_ratio``/``force_divisible_by``, and ``zoompan``'s
#: ``s``. Nothing on the other 13 filters moves it, which is why they are absent
#: here and their options are not checked at all.
#:
#: The sweep is an instrument, not the guard. **The guard is that anything not
#: named here is refused**, because the census the sweep reads is itself
#: incomplete: ``ffmpeg -h filter=scale`` on 6.1.6 does not print ``s``/``size``
#: and ``scale=s=320x240`` works there anyway (measured, 320x240). A table that
#: classified only what the help prints would have had a hole on that binary.
#:
#: Two entries that look like omissions and are not:
#:
#: - ``crop``'s ``w``/``h`` are ``free``, not sizes. ``crop`` cannot GROW a frame
#:   — ``crop=8000:8000`` and ``crop=w='iw*80':h='ih*80'`` are both refused by
#:   ffmpeg ("Invalid too big or non positive size") — so its output is bounded
#:   by its input, and bounding it would refuse ``looks``' constant-size
#:   ``motion`` (``crop=w='iw*0.5':h='ih*0.5'``), the one muvid-compiled fragment
#:   whose size options are expressions.
#: - the positional prefixes stop at what muvid's own compilers emit, and a
#:   positional past the end is refused rather than dropped. Dropping it was the
#:   second half of the ``pad`` leak: ``pad``'s ``aspect`` is its SEVENTH
#:   positional slot, so ``pad=1920:1080:0:0:black:init:1/30`` reaches it without
#:   naming it (measured, both binaries: 192x48 from a 64x48 source at
#:   ``aspect=4/1``, and ``pad=64:48:0:0:black:init:4/1`` likewise). Carrying the
#:   full order instead would not be safe either, and the reason is measurable:
#:   the two builds this fleet runs do not declare the same option list for
#:   ``scale``. On 9.0.1 the fifth slot is ``size`` (``scale=100:100:bicubic:0:X``
#:   answers "Size and width/height expressions cannot be set at the same time");
#:   6.1.6's ``-h filter=scale`` does not list ``size``/``s`` at all, so its fifth
#:   slot is something else. A hardcoded full order would therefore disagree with
#:   one of the two binaries about what a bare argument SAYS, which is the one
#:   thing a gate must never do. Stopping short and refusing is version-proof.
#:
#:   The two rules overlap on purpose, and the overlap is defence rather than
#:   redundancy: lengthening ``pad``'s prefix to all seven slots still refuses
#:   ``pad=1920:1080:0:0:black:init:1/30``, because ``eval`` and ``aspect`` are
#:   then read as unclassified OPTIONS instead of unclassified SLOTS (verified by
#:   mutation). What the short prefix adds is that muvid never has to be right
#:   about a slot it did not measure.
_LOOK_GEOMETRY_FILTERS = {
    "scale": _FilterOptions(
        sizes={
            "w": "width",
            "width": "width",
            "h": "height",
            "height": "height",
            "s": "size",
            "size": "size",
        },
        # ``in_color_matrix``/``out_color_matrix``: ``looks`` Rule 22 wraps every
        # RGB-domain step in ``scale=in_color_matrix=M:out_color_matrix=M`` once a
        # colour space is declared (muvid#190). They pick the YUV<->RGB matrix and
        # never touch the frame size, so such a link costs what any YUV link does
        # (`_look_cost`, muvid#196/#229). `in_range`/
        # `out_range` ride on the same wrapper once a colour RANGE is declared too,
        # which `stylize` does since the assembler normalises it (muvid#195).
        free=frozenset(
            {"flags", "in_color_matrix", "out_color_matrix", "in_range", "out_range"}
        ),
        positional=("w", "h"),
    ),
    "pad": _FilterOptions(
        sizes={"w": "width", "width": "width", "h": "height", "height": "height"},
        free=frozenset({"x", "y", "color"}),
        positional=("w", "h", "x", "y"),
    ),
    "crop": _FilterOptions(
        sizes={},
        free=frozenset({"w", "out_w", "h", "out_h", "x", "y"}),
        positional=("w", "h", "x", "y"),
    ),
    "zoompan": _FilterOptions(
        sizes={"s": "size"},
        free=frozenset({"zoom", "z", "x", "y", "d", "fps"}),
        positional=("zoom", "x", "y", "d", "s", "fps"),
    ),
}

#: The measured reason a particular geometry option is refused rather than
#: bounded, quoted into the refusal so the caller is told what it does and not
#: merely that it is not allowed. Every other unclassified option gets the
#: generic message; these four are the ones a bound could plausibly have been
#: written for, so the reason it was not is recorded where it is enforced.
#:
#: All four are refused rather than bounded for one reason: bounding them means
#: computing the frame this filter will produce from the frame the previous one
#: produced — libavfilter's geometry negotiation, reimplemented in Python and
#: kept in agreement with two binaries. That is the same refusal
#: :func:`_validate_look_size` already makes for an expression, for the same
#: reason, and it costs the seam nothing: **no fragment muvid compiles sets any
#: of them** — swept over ``punch_in`` (4 zooms x 4 canvases x 2 rates),
#: ``motion``, and all 14 ``looks`` effects at 6 targets on 4 canvases, whose
#: entire emitted vocabulary is ``scale`` w/h positional, ``pad`` w/h/x/y
#: positional plus ``color``, ``crop`` w/h/x/y positional, ``zoompan``
#: ``z``/``x``/``y``/``d``/``s``/``fps``, ``lut3d=file``, and the colour filters.
_LOOK_REFUSED_OPTIONS = {
    ("pad", "aspect"): (
        "it pads to fit an ASPECT rather than a resolution, so `w`/`h` can be "
        "left AT canvas size and the frame still explodes: measured on a "
        "1920x1080 canvas, `pad=w=1920:h=1080:aspect=1/30` renders a 1920x57600 "
        "frame at 590 MB peak RSS, against 110 MB for a look that stays at "
        "canvas size and 403 MB for the `scale=8000:8000` this bound refuses"
    ),
    ("scale", "force_original_aspect_ratio"): (
        "it derives the frame from the INPUT aspect, which a preceding `crop` "
        "can make extreme, so both declared sizes can sit exactly ON the bound "
        "and the frame still explodes: measured, "
        "`crop=w=1920:h=200,scale=w=7680:h=4320:force_original_aspect_ratio="
        "increase` renders 41472x4320 at 941 MB peak RSS"
    ),
    ("scale", "force_divisible_by"): (
        "it rounds the frame up, and only in combination with "
        "`force_original_aspect_ratio` — measured on a 64x48 input, "
        "`scale=w=100:h=100:force_original_aspect_ratio=increase` produces "
        "133x100 and adding `force_divisible_by=64` makes it 128x128. An option "
        "that does nothing alone is exactly the one a one-at-a-time sweep misses"
    ),
    ("scale", "eval"): (
        "`eval=frame` re-evaluates the size expressions per frame, and this "
        "gate reads a fragment once. A size muvid cannot read is refused rather "
        "than bounded (see the `not a plain pixel count` rule), and a size that "
        "can CHANGE after it was read is the same problem in time"
    ),
    ("pad", "eval"): (
        "`eval=frame` re-evaluates the size expressions per frame, and this "
        "gate reads a fragment once — the same reason `scale`'s is refused"
    ),
}

#: A size option muvid can bound: a plain pixel count, optionally quoted.
_LOOK_PIXELS = re.compile(r"^\d+$")
#: A ``WxH`` image size muvid can bound. Deliberately NOT ffmpeg's full
#: ``av_parse_video_size`` vocabulary: that also accepts abbreviations, and
#: ``zoompan=d=1:s=whuxga:fps=25`` really does produce a 7680x4800 frame at
#: 321.2 MB (measured). A name muvid would have to keep a second copy of the
#: table for is refused and the caller told to spell the size.
_LOOK_PIXEL_SIZE = re.compile(r"^(\d+)x(\d+)$")


def _look_output_sizes(look: str) -> "list[tuple[str, str, str, str, int | None]]":
    r"""Every output frame DIMENSION the chain declares.

    One ``(filter, option, axis, raw text, pixels or None)`` per declared
    dimension. ``axis`` is ``"width"`` or ``"height"``; ``pixels`` is ``None``
    when the value is not a plain pixel count muvid can bound — an expression, a
    negative auto-value, an image-size abbreviation.

    Only the ``sizes`` options of :data:`_LOOK_GEOMETRY_FILTERS` are reported; an
    absent one leaves the frame unchanged (``scale``/``pad`` default to
    ``iw``/``ih``) and is not a lever. Every OTHER way of moving the frame —
    ``pad=aspect``, ``scale=force_original_aspect_ratio``, an unclassified option
    on a geometry filter, an unclassified positional slot — is not a size this
    function can report at all, and is refused by
    :func:`_look_unclassified_options` instead. The two together are the bound;
    this one alone was the muvid#75 leak.

    ``zoompan``'s absent ``s`` is the one documented exception to that last
    sentence: its default is a literal ``hd720``, so a ``zoompan`` with no ``s``
    outputs 1280x720 whatever the canvas is. It is left unreported deliberately —
    a fixed 0.9 Mpix (36.5 MB measured) cannot be the memory hazard this bound
    exists for, and reporting it would refuse a harmless look on a small canvas
    for a reason that is not memory.

    >>> _look_output_sizes("scale=8000:8000")
    [('scale', 'w', 'width', '8000', 8000), ('scale', 'h', 'height', '8000', 8000)]
    >>> _look_output_sizes("zoompan=d=1:s=640x360:fps=25")
    [('zoompan', 's', 'width', '640x360', 640), ('zoompan', 's', 'height', '640x360', 360)]
    >>> _look_output_sizes("scale=w='iw*80':h='ih*80'")
    [('scale', 'w', 'width', 'iw*80', None), ('scale', 'h', 'height', 'ih*80', None)]
    >>> _look_output_sizes("hue=s=0,crop=w='iw*0.5':h='ih*0.5'")
    []
    """
    return [
        (name, *size)
        for name, args in fflex.links(look)
        for size in _link_output_sizes(name, args)
    ]


def _link_output_sizes(
    name: str, args: str
) -> "list[tuple[str, str, str, int | None]]":
    """One link's declared dimensions, as :func:`_look_output_sizes` reports them
    minus the filter name. Empty for a filter that is not a geometry filter, and for
    a geometry link that declares no size (whose frame is then its input's, except
    ``zoompan``'s, a literal hd720 — :data:`_ZOOMPAN_DEFAULT_SIZE`).

    >>> _link_output_sizes("scale", "in_color_matrix=bt709:out_color_matrix=bt709")
    []
    >>> _link_output_sizes("pad", "640:360")
    [('w', 'width', '640', 640), ('h', 'height', '360', 360)]
    """
    spec = _LOOK_GEOMETRY_FILTERS.get(name)
    if spec is None:
        return []
    out = []
    opts, _overflow = fflex.options(args, spec.positional)
    for opt, value in opts.items():
        axis = spec.sizes.get(opt)
        if axis is None:
            continue
        text = fflex.unquote(fflex.strip_unescaped(value))
        if axis == "size":
            m = _LOOK_PIXEL_SIZE.match(text)
            for ax, group in (("width", 1), ("height", 2)):
                out.append((opt, ax, text, int(m.group(group)) if m else None))
        else:
            px = int(text) if _LOOK_PIXELS.match(text) else None
            out.append((opt, axis, text, px))
    return out


#: ``zoompan``'s output when it declares no ``s``: a literal ``hd720``.
_ZOOMPAN_DEFAULT_SIZE = (1280, 720)


def _look_frames(look: str, canvas) -> "list[tuple[str, str, tuple, tuple]]":
    """``(filter, args, frame in, frame out)`` for each link — the frame size the chain
    carries, starting from the canvas (the assembler conforms the cut to it first).

    A declared dimension replaces that axis; an undeclared one is kept (``scale`` /
    ``pad`` default to ``iw``/``ih``, ``crop`` only shrinks, so keeping its input is an
    upper bound); ``zoompan`` without ``s`` makes :data:`_ZOOMPAN_DEFAULT_SIZE`. A size
    muvid cannot read (an expression) is infinite, so it reads as large;
    :func:`_validate_look_size` refuses it anyway.

    >>> [f[3] for f in _look_frames("scale=7680:4320,hue=s=0,scale=1920:1080", (1920, 1080))]
    [(7680, 4320), (7680, 4320), (1920, 1080)]
    >>> _look_frames("zoompan=d=1", (640, 360))[0][3]
    (1280, 720)
    """
    frame = (canvas[0], canvas[1])
    out = []
    for name, args in fflex.links(look):
        before = frame
        if name in _LOOK_GEOMETRY_FILTERS:
            w, h = frame
            sizes = _link_output_sizes(name, args)
            if name == "zoompan" and not sizes:
                w, h = _ZOOMPAN_DEFAULT_SIZE
            for _opt, axis, _text, px in sizes:
                v = float("inf") if px is None else px
                w, h = (v, h) if axis == "width" else (w, v)
            if name == "crop":  # a literal crop size shrinks the frame (#229 review)
                w, h = _crop_literal_size(args, (w, h))
            frame = (w, h)
        out.append((name, args, before, frame))
    return out


def look_may_resize(look: str) -> bool:
    """Whether ``look`` can end at a frame size other than the one it is handed.

    ``crop`` and ``zoompan`` always may (an expression crop, ``zoompan``'s hd720
    default); ``scale`` / ``pad`` only when they declare a size — a colour-matrix
    ``scale`` (``looks``' RGB wrapper) or a bare ``pad`` keeps the frame. The assembler
    conforms such a look's output back to the canvas (muvid#244), so this errs towards
    True: a conform on a frame already at canvas size passes it through unchanged.

    >>> look_may_resize("eq=gamma=1.1,scale=in_color_matrix=bt709:out_color_matrix=bt709")
    False
    >>> look_may_resize("scale=7680:4320")
    True
    >>> look_may_resize("crop=w='iw*0.9':h=ih")
    True
    """
    return any(
        name in ("crop", "zoompan") or _link_output_sizes(name, args)
        for name, args in fflex.links(look)
    )


def _crop_literal_size(args: str, frame) -> tuple:
    """``crop``'s output when its ``w`` / ``h`` are plain pixel counts (each no larger
    than ``frame``); an expression keeps that axis at ``frame``'s, an upper bound.

    >>> _crop_literal_size("1920:1080:10:0", (2880, 1620))
    (1920, 1080)
    >>> _crop_literal_size("w='iw*0.9':h=1080", (1920, 1200))
    (1920, 1080)
    """
    opts, _overflow = fflex.options(args, _LOOK_GEOMETRY_FILTERS["crop"].positional)
    w, h = frame

    def literal(*keys):
        for k in keys:
            text = fflex.unquote(fflex.strip_unescaped(opts[k])) if k in opts else ""
            if _LOOK_PIXELS.match(text):  # read as _link_output_sizes reads it
                return int(text)
        return None

    cw, ch = literal("w", "out_w"), literal("h", "out_h")
    return (min(w, cw) if cw else w, min(h, ch) if ch else h)


def _allowed_options(filt: str) -> "set[str]":
    """Every option name a look may set on ``filt``. Empty for an unlisted filter.

    >>> sorted(_allowed_options("zoompan"))
    ['d', 'fps', 's', 'x', 'y', 'z', 'zoom']
    >>> _allowed_options("hue")
    set()
    """
    spec = _LOOK_GEOMETRY_FILTERS.get(filt)
    return set() if spec is None else set(spec.sizes) | set(spec.free)


def _look_unclassified_options(look: str) -> "list[tuple[str, str, str]]":
    r"""Every way this chain could move the frame that muvid has NOT classified.

    One ``(filter, what, why)`` per offence, on the filters in
    :data:`_LOOK_GEOMETRY_FILTERS` only — the four that can change the output
    geometry at all. The other thirteen allowlisted filters are not
    option-checked, because no option of any of them moves the frame (measured;
    see the table's docstring and ``tests/test_edl_look_options.py``, which
    re-reads the option list out of the installed binary so a new one cannot
    arrive unnoticed).

    Three offences, and the third is the one a named-option check alone misses:

    - an option with a recorded reason (:data:`_LOOK_REFUSED_OPTIONS`);
    - an option the allowlist does not name at all;
    - a POSITIONAL argument past the slots muvid classifies — ``pad``'s
      ``aspect`` is its seventh slot and needs no name to reach.

    >>> _look_unclassified_options("scale=1920:1080,hue=s=0")
    []
    >>> [(f, w) for f, w, _ in _look_unclassified_options("pad=aspect=4/1")]
    [('pad', "the 'aspect' option")]
    >>> [(f, w) for f, w, _ in _look_unclassified_options("pad=64:48:0:0:black")]
    [('pad', "the positional argument 'black'")]
    """
    out = []
    for name, args in fflex.links(look):
        spec = _LOOK_GEOMETRY_FILTERS.get(name)
        if spec is None:
            continue
        opts, overflow = fflex.options(args, spec.positional)
        for opt in opts:
            if opt in spec.sizes or opt in spec.free:
                continue
            why = _LOOK_REFUSED_OPTIONS.get((name, opt))
            out.append((name, f"the {opt!r} option", why or ""))
        for value, after_named in overflow:
            why = (
                "a bare argument after a `key=value` one means DIFFERENT THINGS "
                "on different ffmpeg builds, so muvid declines to guess: 9.0.1 "
                'discards it (`scale=w=8000:100` exits 234, "No option name '
                "near '100'\") while 6.1.6 fills the next slot and renders "
                "8000x100. Spell every option by name"
                if after_named
                else (
                    f"{name} takes {len(spec.positional)} positional arguments in "
                    "muvid's table and this is one more. The slots past that end "
                    "are not the same on every ffmpeg build (`scale`'s fifth is "
                    "`size` on 9.0.1, and 6.1.6 does not declare `size` on "
                    "`scale` at all) and one of `pad`'s is `aspect`, which grows "
                    "the frame. Spell the option by name"
                )
            )
            out.append((name, f"the positional argument {value!r}", why))
    return out


def _look_cost(look: str, canvas) -> "tuple[float, list[tuple[str, float]]]":
    """What ``look`` costs in memory at ``canvas`` (muvid#229): the total, in
    canvas-sized YUV frames, and each link's share.

    A link costs its own allocation (:data:`_LOOK_FILTER_COSTS`) at its OUTPUT frame's
    area — :data:`_LOOK_WIDE_FACTOR` times that once an RGB link has run — plus a
    conversion (:data:`_LOOK_CONVERSION_FRAMES`) at its INPUT frame's area when it works
    in another pixel family than the frame it is handed: the conversion ffmpeg inserts,
    which is not a link and is where a large frame's memory mostly goes. Areas are
    relative to the canvas, read off :func:`_look_frames`.

    >>> _look_cost("eq=gamma=1", (1920, 1080))[0]
    1.0
    >>> round(_look_cost("scale=7680:4320,colorchannelmixer=rr=1,scale=1920:1080",
    ...                  (1920, 1080))[0], 1)
    117.6
    """
    canvas_area = float(canvas[0] * canvas[1])
    family, wide, total, shares = _LOOK_INPUT_FAMILY, False, 0.0, []
    for name, _args, before, after in _look_frames(look, canvas):
        link_family, frames = _LOOK_FILTER_COSTS.get(name, ("any", 1.0))
        factor = _LOOK_WIDE_FACTOR if wide else 1.0
        cost = factor * frames * (after[0] * after[1]) / canvas_area
        if link_family != "any" and link_family != family:
            cost += _LOOK_CONVERSION_FRAMES * (before[0] * before[1]) / canvas_area
            family = link_family
        wide = wide or link_family == "rgb"
        total += cost
        shares.append((name, cost))
    return total, shares


#: An option key in a link's arguments: at the start or after a ``:``, past any quotes,
#: backslashes or white space ffmpeg strips from it.
_FILE_OPTION_KEY = re.compile(r"(?:^|:)[\s'\"\\]*/")


def _validate_look_no_file_options(i, look: str) -> None:
    """Refuse an option whose name starts with ``/``. Raises ``ValueError``.

    Since ffmpeg 7, ``/name=path`` sets option ``name`` from the file at ``path``, on
    every filter: ``hue=/s=/etc/passwd`` reads the host's file, and the parse error
    quotes it back to the caller. Only some filters' option names are checked against
    a list, so this applies to every link. It reads key positions on the raw text, so
    a ``\\:/`` inside a value is refused too (fails closed).

    >>> _validate_look_no_file_options(0, "hue=s=0,eq=contrast=1.1:brightness=0.02")
    >>> _validate_look_no_file_options(0, "hue=/s=/etc/passwd")
    Traceback (most recent call last):
    ...
    ValueError: EDL entry 0: look link 'hue' loads an option from a file ('/' before an option name), which a look may never do.
    """
    for name, args in fflex.links(look):
        if _FILE_OPTION_KEY.search(args or ""):
            raise ValueError(
                f"EDL entry {i}: look link {name!r} loads an option from a file ('/' "
                "before an option name), which a look may never do."
            )


def _validate_look_links(i, look: str, canvas) -> None:
    """Bound how many filter links a look carries and what it costs in memory. Raises.

    The companion to :func:`_validate_look_size`, and the half it misses: bounding the
    FRAME does not bound the MEMORY. The link count (:data:`MAX_LOOK_LINKS`) bounds the
    graph; the cost (:func:`_look_cost`, :data:`MAX_LOOK_COST`) bounds the memory — one
    budget where three counts each answered one version of the question (muvid#229).

    Counted through :func:`~looks.fflex.filter_names`, so the count is the one ffmpeg will
    make — escaped commas inside an expression are not separators.
    """
    names = fflex.filter_names(look)
    if len(names) > MAX_LOOK_LINKS:
        raise ValueError(
            f"EDL entry {i}: look chains {len(names)} filters, more than the "
            f"{MAX_LOOK_LINKS} muvid allows. Frame size is not the only thing "
            "that costs memory — measured, each additional link at the size cap "
            "adds about 47 MB, and the cap exists so a look cannot reach 3 GB "
            "one accepted link at a time. muvid's own looks use at most seven "
            "(a three-step grade, each step wrapped in a colour conversion)."
        )
    frames = _look_frames(look, canvas)
    heavy = [f for f in frames if f[0] in _LOOK_HEAVY_FILTERS]
    canvas_area = canvas[0] * canvas[1]
    if len(heavy) > MAX_LOOK_HEAVY_LINKS or any(
        f[2][0] * f[2][1] > canvas_area for f in heavy
    ):
        raise ValueError(
            f"EDL entry {i}: look runs {len(heavy)} {heavy[0][0]} link(s) — muvid "
            f"allows {MAX_LOOK_HEAVY_LINKS}, at the canvas size: its working set is "
            "many frames and grows with the format it is handed, so no flat price "
            "bounds it (one at 16x the canvas measured 940 MB)."
        )
    total, shares = _look_cost(look, canvas)
    if total > MAX_LOOK_COST:
        worst = sorted(shares, key=lambda x: -x[1])[:3]
        named = ", ".join(f"{n} ({c:.0f})" for n, c in worst)
        raise ValueError(
            f"EDL entry {i}: look costs {total:.0f} canvas frames of memory, more than "
            f"the {MAX_LOOK_COST:.0f} muvid allows (costliest: {named}). A link at a "
            "frame larger than the canvas costs that many times more, and switching "
            "between RGB and YUV filters costs a frame-sized conversion each time — "
            "return to the canvas size right after the link that needs the larger "
            "frame, and keep RGB and YUV steps together."
        )


def _validate_look_size(i, look: str, canvas) -> None:
    """Bound the frame a look asks for against the delivery canvas. Raises.

    The allowlist :data:`LOOK_FILTERS` is a vocabulary; it does not bound what a
    member is asked to DO, and frame size is memory. Measured on ffmpeg 9.0.1,
    three frames from a 64x48 source, ``/usr/bin/time -l`` peak RSS: 18.8 MB for
    ``scale=64:48``, **327.6 MB** for ``scale=64:48,scale=8000:8000``, **312.5 MB**
    for ``zoompan=d=1:s=8000x8000:fps=25``, **306.6 MB** for ``pad=8000:8000`` and
    **118.4 MB** for ``scale=w='iw*80':h='ih*80'``. All five were accepted before
    muvid#75, from a number a remote OAuth caller writes into
    ``assemble_music_video``'s free-form ``edl=``, on the box muvid#21/#24 was
    OOM-killed on.

    Three rules. The first is the one a *list of size options* alone misses, and
    it is what the first pass at this got wrong:

    - **On a filter that can change the geometry, only options muvid classifies
      may be set** (:data:`_LOOK_GEOMETRY_FILTERS`) — including through an
      unnamed positional slot. Two options move the frame while DECLARING no
      dimension the rule below can read, and both are bigger than the case that
      rule refuses: ``pad=w=1920:h=1080:aspect=1/30`` renders a 1920x57600 frame
      at 590 MB with w and h sitting at canvas size, and
      ``crop=w=1920:h=200,scale=w=7680:h=4320:force_original_aspect_ratio=increase``
      renders 41472x4320 at 941 MB with both sizes sitting exactly on the bound
      (measured on a 1920x1080 canvas against 110 MB at canvas size and 403 MB
      for the refused ``scale=8000:8000``). So the classification is an
      ALLOWLIST: an option muvid has not measured is refused, and the census of
      what the binary offers is a CI test rather than the guard, because the
      census is itself incomplete (ffmpeg 6.1.6's ``-h filter=scale`` omits
      ``s``/``size``, which work there).
    - **A declared dimension may not exceed** :data:`MAX_LOOK_SCALE` **times the
      canvas.** The look is spliced after the assembler's own ``scale``/``pad``,
      so the frame entering it IS the canvas and the frame leaving it is resampled
      straight back onto the canvas — anything much larger is spending memory to
      throw pixels away.
    - **A declared dimension must be a plain pixel count.** ``iw*80`` is a legal
      width and evaluates against the input, so a literal cap does not see it;
      the same is true of ``-1``/``-2`` (derive from the input aspect, which a
      preceding ``crop`` can make extreme — measured:
      ``crop=w=64:h=2,scale=-1:4000`` asks for a 128000x4000 frame) and of
      ``av_parse_video_size``'s abbreviations (``zoompan=d=1:s=whuxga:fps=25``
      really produces 7680x4800, at 321.2 MB).

    **What stays reachable**, stated because a partial claim is worse than none —
    and this paragraph is the one the first pass overstated, so read it as the
    correction it is. A look may still ask for ``MAX_LOOK_SCALE`` x the canvas in
    BOTH dimensions — 16x the area, 268 MB measured at 7680x4320 on a 1920x1080
    canvas against 110 MB at canvas size — on every cut of an edit, and the cap is
    per invocation rather than cumulative, exactly like :data:`MAX_EDL_ENTRIES`.
    What is closed is every way a look can name a frame LARGER than that, in any
    spelling, on any of the four filters that can set one.

    Refusing an EXPRESSION rather than bounding its multiplier syntactically —
    and, for the same reason, refusing an aspect-driven option rather than
    computing the frame it produces — is a decision with a measurement behind it:
    **every size option muvid's own compilers emit is already a literal, and none
    of them sets a refused option** — ``looks.compile_motion`` writes
    ``zoompan=d=1:s=640x360``, ``looks``' geometry effects write ``scale=1280:720``
    and ``pad=1080:1080:0:236:color=0x000000`` — swept over ``punch_in`` (4 zooms
    x 4 canvases x 2 rates), ``motion``, and every ``looks`` effect at 6 targets on
    all four muvid canvases. The only muvid-compiled fragment whose size options
    are expressions is ``motion``'s constant-size ``crop=w='iw*0.5':h='ih*0.5'``,
    and ``crop``'s ``w``/``h`` are ``free`` rather than sizes because ``crop``
    structurally cannot grow a frame. So the strict rule costs the seam nothing,
    where either alternative would be a second copy of libavfilter's geometry
    negotiation to keep in agreement with two binaries.
    """
    for filt, what, why in _look_unclassified_options(look):
        raise ValueError(
            f"EDL entry {i}: look sets {what} on {filt} ({look!r}), which muvid "
            f"does not classify. "
            + (f"That option is refused because {why}. " if why else "")
            + f"A look may set only {sorted(_allowed_options(filt))} on {filt}, "
            f"and at most {len(_LOOK_GEOMETRY_FILTERS[filt].positional)} unnamed "
            f"arguments ({', '.join(_LOOK_GEOMETRY_FILTERS[filt].positional)}). "
            "The four filters that can change the output frame are allowlisted "
            "per OPTION, not per name: frame size is memory, this is a live "
            "per-caller tool on a box that has been OOM-killed, and an option "
            "muvid has not measured could move the frame without declaring a "
            "dimension the bound can read (`pad=w=W:h=H:aspect=1/30` renders "
            "57600 px high with W and H at canvas size)."
        )
    limits = {"width": MAX_LOOK_SCALE * canvas[0], "height": MAX_LOOK_SCALE * canvas[1]}
    for filt, opt, axis, text, px in _look_output_sizes(look):
        if px is None:
            raise ValueError(
                f"EDL entry {i}: look sets {filt}'s {opt!r} to {text!r}, which is "
                f"not a plain pixel count ({look!r}). A look's output frame is "
                "bounded against the delivery canvas, and a bound cannot read an "
                "expression: `iw*80` evaluates against whatever is underneath, "
                "`-1`/`-2` derive from the input aspect (which a preceding crop "
                "can make extreme — `crop=w=64:h=2,scale=-1:4000` asks for a "
                "128000x4000 frame), and a size NAME resolves through ffmpeg's "
                "own table (`s=whuxga` is 7680x4800, 321 MB). Write the size in "
                f"pixels — muvid's own compilers do (muvid.footage.look emits "
                f"`s={canvas[0]}x{canvas[1]}`)."
            )
        if px > limits[axis]:
            raise ValueError(
                f"EDL entry {i}: look asks for a frame {px} px {'wide' if axis == 'width' else 'high'} "
                f"via {filt}'s {opt!r}, more than {MAX_LOOK_SCALE}x the "
                f"{canvas[0]}x{canvas[1]} canvas ({look!r}). Frame size is memory, "
                "and this is a live per-caller tool on a box that has been "
                "OOM-killed: `scale=8000:8000` peaks at 328 MB against 19 MB for a "
                "look that stays at canvas size, and `pad`/`zoompan` reach the "
                "same magnitude. Scaling past the canvas buys nothing either — the "
                f"delivered frame is the canvas — so the limit is {limits['width']}x"
                f"{limits['height']}, which still leaves room to supersample."
            )


#: ``lut3d``'s options a look may set, and its one positional slot. ``file`` is checked
#: by :func:`_validate_look_luts`; ``interp`` and ``clut`` pick an interpolation and a
#: frame policy and allocate nothing; ``enable`` is the timeline gate ``looks.gated``
#: emits for a step with an ``at`` span.
_LUT3D_OPTIONS = frozenset({"file", "interp", "clut", "enable"})
_LUT3D_POSITIONAL = ("file",)


def _validate_look_luts(i, look: str) -> None:
    """Confine what a look's ``lut3d`` may name. Raises ``ValueError``. Reads no file.

    ``lut3d=file=`` is the one path a look may name (:data:`_LOOK_FILE_OPTIONS`), and
    before muvid#244 it would *attempt* to open any path the renderer could read — a
    probe of the host's disk from a remote caller's EDL. Now:

    - only :data:`_LUT3D_OPTIONS` may be set, and no positional past ``file``;
    - ``file`` — the last one, as ffmpeg keeps the last — is a LUT NAME
      (:func:`muvid.footage.luts.lut_name`) once both escape levels are resolved: the
      cube's path relative to :func:`muvid.paths.lut_dir`.

    Whether that LUT exists, stays inside the folder and is small enough is checked by
    the ASSEMBLER (:func:`muvid.footage.luts.bind_look_luts`), not here (muvid#252):
    this gate runs on every named-edit change, and an edit is a plan — a deleted LUT
    must refuse the render, not every later change to the edit.
    """
    from muvid.footage.luts import lut_name

    def refuse(why):
        raise ValueError(
            f"EDL entry {i}: look's lut3d {why}. A look loads a .cube by its NAME in "
            "muvid's LUT folder — lut3d=file=warm.cube (``luts`` lists them)."
        )

    for name, args in fflex.links(look):
        if name != "lut3d":
            continue
        opts, overflow = fflex.options(args, _LUT3D_POSITIONAL)
        if overflow or set(opts) - _LUT3D_OPTIONS:
            extra = sorted(set(opts) - _LUT3D_OPTIONS) + [v for v, _ in overflow]
            refuse(
                f"sets {extra}, which muvid does not offer (only {sorted(_LUT3D_OPTIONS)})"
            )
        text = opts.get("file")  # the last one, as ffmpeg keeps; none: the identity
        if (
            text is not None
            and lut_name(fflex.unquote(fflex.strip_unescaped(text))) is None
        ):
            refuse(f"file {text[:80]!r} is not a LUT name")


def _validate_look(i, e, canvas) -> None:
    """What a look fragment has to satisfy. Raises ``ValueError``.

    Split out only for length; it is part of :func:`validate_edl`, which remains
    the ONE gate. Nothing else may check these.

    A look is **executable ffmpeg supplied by a caller**, and
    ``assemble_music_video`` is a live per-caller MCP tool, so this is the
    trust boundary for the whole seam. Five rules:

    - **Only filters muvid names.** :data:`LOOK_FILTERS` is an allowlist, and the
      constant carries why a blocklist cannot work here.
    - **One linear chain.** The fragment is concatenated with commas into a chain
      the assembler already builds, so a graph separator or a pad label makes the
      result mean something neither side wrote. ``[1:v]`` is also how a filter
      reaches a second ``-i``, and a constant number of decoders per invocation is
      the whole of the bounded-memory guarantee muvid#21/#24 bought.
    - **Lexically closed.** An unterminated quote or a trailing backslash is not a
      forbidden character — it is a fragment that means one thing alone and
      another thing spliced, which is the same defect one level down.
    - **Not on a gap.** A gap has no footage; the assembler builds its black fill
      from a synthetic source with its own chain, so a look there would need a
      third splice site and would be styling nothing.
    - **A bounded frame.** The allowlist is a vocabulary and says nothing about
      the PARAMETERS a member is given; one of those is the output frame size,
      which is memory. See :func:`_validate_look_size`, which is why this
      function needs the ``canvas`` — the assembler knew it and the gate did not
      (muvid#75).

    A look wanting a second SOURCE has nowhere to go, and saying so is the point:
    ``movie=`` — which an earlier version of this message advised — is refused,
    and would not have worked if it were not. It is a zero-input source filter, so
    at the solo site it leaves the preceding chain unconsumed and ffmpeg refuses
    the whole simple filtergraph (*"had 1 input(s) and 2 output(s)"*, measured),
    and at the transition site it opens a second container from inside the
    fragment — the accounting muvid#21/#24 exists to keep. Compositing needs a
    second splice site the assembler does not have.
    """
    look = e.look
    if not look.strip():
        raise ValueError(
            f"EDL entry {i} has an empty look. Omit the field (or pass null) to "
            "render without one — an empty string is a request that cannot be "
            "honoured, and honouring nothing quietly is how a direction gets lost."
        )
    if look.strip() != look:
        raise ValueError(
            f"EDL entry {i}: look has leading or trailing whitespace ({look!r}). "
            "It is spliced verbatim into a filter chain, so trimming it here would "
            "be this module quietly editing an ffmpeg expression."
        )
    if look.startswith(",") or look.endswith(","):
        raise ValueError(
            f"EDL entry {i}: look starts or ends with a comma ({look!r}). The "
            "assembler supplies the separators; a stray one emits an empty filter."
        )
    try:
        bad = fflex.first_unescaped(look, _LOOK_FORBIDDEN)
    except fflex.FilterSyntaxError as exc:
        raise ValueError(
            f"EDL entry {i}: look is not lexically closed — it ends "
            + (
                "inside a single-quoted run"
                if exc.char == "'"
                else "on a dangling backslash"
            )
            + f" ({look!r}). ffmpeg's tokenizer would swallow whatever the "
            "assembler splices after it, so the fragment means one thing on a "
            "solo cut and something else on a blended boundary, where it eats "
            "the `,format=yuv420p[a];[1:` that follows and builds a different "
            "graph. Close it."
        ) from None
    if bad is not None:
        raise ValueError(
            f"EDL entry {i}: look contains an unescaped {bad!r} ({look!r}). A look "
            "must be ONE linear filter chain naming no container input: it is "
            "spliced into the per-cut chain, where a pad label or a graph separator "
            "silently builds a different graph, and a second input would add a "
            "decoder per cut — the shape muvid#21/#24 was OOM-killed for. Escape a "
            f"literal {bad!r} inside a path with a backslash "
            "(looks.escape_filter_value does)."
        )
    for name in fflex.filter_names(look):
        if name in LOOK_FILTERS:
            continue
        raise ValueError(
            f"EDL entry {i}: look names the filter {name!r}, which muvid does not "
            f"offer ({look!r}). A look is executable ffmpeg reaching a renderer "
            "that can write this machine's disk, and it arrives over a per-caller "
            "tool surface, so the filters are an ALLOWLIST rather than a set of "
            "refusals: muvid offers "
            f"{sorted(LOOK_FILTERS)}. Compile the look with muvid.footage.look "
            "(punch_in / motion / stylize) instead of hand-writing one, and if a "
            "filter genuinely belongs on this seam add it to "
            "muvid.footage.edl.LOOK_FILTERS deliberately — it must name no file."
        )
    _validate_look_no_file_options(i, look)
    # the size first: an expression or an oversized frame is refused for what it is,
    # not reported as a link count the tracker can only guess at
    _validate_look_size(i, look, canvas)
    _validate_look_links(i, look, canvas)
    _validate_look_luts(i, look)
    if e.is_gap:
        raise ValueError(
            f"EDL entry {i} is a gap but carries a look. A gap has no footage to "
            "style — the assembler fills it synthetically from its own source."
        )


def blend_lead(t: "Transition") -> float:
    """Seconds a transition reads BEFORE its own cut's start (in that cut's source)."""
    return t.duration_s * TRANSITION_SPLIT


def blend_trail(t: "Transition") -> float:
    """Seconds a transition reads PAST the end of the PREVIOUS cut (in its source)."""
    return t.duration_s * (1 - TRANSITION_SPLIT)


def blend_reads(
    transition: "Transition | None",
    next_transition: "Transition | None",
    *,
    rate: float = 1.0,
) -> "tuple[float, float]":
    """``(lead, trail)``: clip seconds a cut's blends read before its in-point (its own
    ``transition``) and past its end (the FOLLOWING cut's), at the cut's ``rate`` — as
    :func:`_validate_transition` scales them.

    >>> blend_reads(Transition(duration_s=1.0, curve="fade"), None, rate=2.0)
    (1.0, 0.0)
    """
    lead = blend_lead(transition) * rate if transition is not None else 0.0
    trail = blend_trail(next_transition) * rate if next_transition is not None else 0.0
    return lead, trail


def in_point_bounds(
    cut: "EdlEntry",
    *,
    clip_duration_s: float,
    next_transition: "Transition | None" = None,
    edge_s: float = 0.0,
) -> "tuple[float, float] | None":
    """The legal ``source_in`` values ``(lo, hi)`` for free cut ``cut`` in a clip of
    ``clip_duration_s`` seconds — THE owner of that arithmetic (muvid#192), so every
    writer that picks an in-point asks the question :func:`_validate_transition` and
    the containment check enforce.

    Read from ``cut``: its span, which reads ``span * rate`` of the clip; its own
    ``transition``, which reads :func:`blend_lead` before the in-point; its ``slip_s``,
    which the gate adds to ``source_in`` (:func:`clip_in_of`). ``next_transition`` is
    the FOLLOWING cut's blend, which reads :func:`blend_trail` past this cut's end in
    this clip. Both blends scale by this cut's rate, as the gate scales them.

    ``edge_s`` keeps a margin from each end of the clip (a thumb on the button,
    :data:`EDGE_S`) when there is room for it, and gives it up symmetrically when there
    is not: the margin is a preference, the gate's bounds are not. ``None`` when the
    clip cannot hold the span and both blends at all.

    >>> t = Transition(duration_s=1.0, curve="fade")
    >>> cut = EdlEntry(10.0, 12.0, "c", transition=t)
    >>> in_point_bounds(cut, clip_duration_s=10.0, next_transition=t)
    (0.5, 7.5)
    >>> in_point_bounds(cut, clip_duration_s=10.0, edge_s=0.25)
    (0.75, 7.75)
    >>> in_point_bounds(cut, clip_duration_s=3.25, next_transition=t, edge_s=0.25)
    (0.625, 0.625)
    >>> in_point_bounds(replace(cut, slip_s=-0.25), clip_duration_s=10.0, next_transition=t)
    (0.75, 7.75)
    >>> in_point_bounds(cut, clip_duration_s=2.9, next_transition=t) is None
    True
    """
    rate = getattr(cut, "rate", 1.0)
    lead, trail = blend_reads(cut.transition, next_transition, rate=rate)
    slip = getattr(cut, "slip_s", 0.0)
    span = (cut.song_end - cut.song_start) * rate
    # the gate's room for clip_in = source_in + slip, moved into source_in, which is a
    # time in the clip and so never negative (`_as_entry` refuses it)
    lo = max(0.0, lead - slip)
    hi = clip_duration_s - span - trail - slip
    if hi < lo - _EPS:
        return None
    edge = min(edge_s, max(0.0, hi - lo) / 2)
    return lo + edge, max(lo + edge, hi - edge)


def clamp_in_point(
    bounds: "tuple[float, float]", asked: float
) -> "tuple[float, dict | None]":
    """``asked`` moved into ``bounds`` (:func:`in_point_bounds`), rounded to the clock
    muvid keeps; ``(used, None)`` when it already fit, else ``(used, {asked, used})``.

    >>> clamp_in_point((0.5, 7.5), 4.0)
    (4.0, None)
    >>> clamp_in_point((0.5, 7.5), 40.0)
    (7.5, {'asked': 40.0, 'used': 7.5})
    >>> clamp_in_point((0.5, 7.5), 0.0)
    (0.5, {'asked': 0.0, 'used': 0.5})
    """
    lo, hi = bounds
    used = round(min(max(asked, lo), hi), 4)
    if abs(used - asked) < _EPS:
        return used, None
    return used, {"asked": float(asked), "used": used}


def still_in_point(cut: "EdlEntry") -> float:
    """Where a free cut on a STILL starts: the lowest ``source_in`` the gate accepts —
    the blend's lead — the same rule as a video's in-point minus the edge margin a still
    does not need (it has no thumb on the button). muvid#203.

    >>> still_in_point(EdlEntry(0.0, 2.0, "p", transition=Transition(1.0, "fade")))
    0.5
    """
    bounds = in_point_bounds(cut, clip_duration_s=STILL_DURATION_S)
    if bounds is None:
        raise ValueError(
            f"a cut on a still may last at most {STILL_DURATION_S:g} s of picture, "
            f"got {(cut.song_end - cut.song_start) * getattr(cut, 'rate', 1.0):g} s"
        )
    return bounds[0]


def longest_span(
    clip_duration_s: float,
    *,
    rate: float = 1.0,
    transition: "Transition | None" = None,
    next_transition: "Transition | None" = None,
    edge_s: float = 0.0,
) -> float:
    """The longest span (song seconds) a free cut can take from a clip of
    ``clip_duration_s`` seconds with these blends and ``edge_s`` kept at BOTH ends — the
    question "can this clip hold this piece" asked in :func:`in_point_bounds`' own terms
    (muvid#203), so a planner deciding to split a piece and the in-point it then picks
    cannot disagree. ``0.0`` when nothing fits. Slip is left out: it moves where a cut
    reads, not how much it can read, and no planner sets it.

    >>> t = Transition(duration_s=1.0, curve="fade")
    >>> longest_span(10.0, transition=t, next_transition=t, edge_s=0.25)
    8.5
    >>> cut = EdlEntry(0.0, 8.5, "c", transition=t)
    >>> in_point_bounds(cut, clip_duration_s=10.0, next_transition=t, edge_s=0.25)
    (0.75, 0.75)
    """
    lead, trail = blend_reads(transition, next_transition, rate=rate)
    return max(0.0, (clip_duration_s - lead - trail - 2 * edge_s) / rate)


def _validate_transition(i, e, prev, by_id) -> None:
    """The four things a transition has to satisfy. Raises ``ValueError``.

    Split out only for length; it is part of :func:`validate_edl`, which remains
    the ONE gate. Nothing else may check these.
    """
    t = e.transition
    if prev is None:
        raise ValueError(
            f"EDL entry {i} carries a transition but is the first entry — there is "
            "nothing to blend in FROM. A transition annotates an entry's entrance, "
            "so the first entry of the edit cannot have one. (An entry preceded by "
            "a gap CAN: it blends in from black.)"
        )
    if t.curve not in TRANSITION_CURVES:
        raise ValueError(
            f"EDL entry {i}: unknown transition curve {t.curve!r}; "
            f"muvid offers {sorted(TRANSITION_CURVES)}."
        )
    if t.duration_s < MIN_TRANSITION_S:
        raise ValueError(
            f"EDL entry {i}: transition duration {t.duration_s:.3f}s is below the "
            f"{MIN_TRANSITION_S:.3f}s floor. A transition shorter than about a frame "
            "renders as a hard cut, which is a direction that silently did nothing."
        )

    # (1) It must FIT IN SONG TIME. An entry can be claimed from BOTH ends — its own
    # incoming transition eats the head of its span, its successor's eats the tail —
    # and checking each transition against a whole span in isolation lets two
    # legal-looking transitions together consume more than the span between them.
    #
    # Two checks, each looking ONE way, and that is exactly enough. A forward term
    # for the successor's claim would be dead: entry i+1's backward check evaluates
    # the identical inequality, so it could never be the sole cause of a rejection.
    # (Mutation testing is how that was established — the term was written first and
    # deleting it left the suite green.)
    lead, trail = blend_lead(t), blend_trail(t)
    prev_own_trail = blend_trail(prev.transition) if prev.transition else 0.0
    if prev_own_trail + lead > _span(prev) + _EPS:
        raise ValueError(
            f"EDL entry {i}: its transition needs {lead:.3f}s from the END of entry "
            f"{i - 1}, whose {_span(prev):.3f}s span"
            + (
                f" already gives {prev_own_trail:.3f}s to its own transition. "
                "Together they exceed it."
                if prev_own_trail
                else " is shorter than that."
            )
        )
    if trail > _span(e) + _EPS:
        raise ValueError(
            f"EDL entry {i}: its transition needs {trail:.3f}s from the START of its "
            f"own {_span(e):.3f}s span, which is shorter than that."
        )

    # (2) It must fit in each side's aligned COVERAGE, evaluated PER SIDE. A blend
    # reads past its own span into the neighbour's source material — legitimately,
    # which is why this is not the overlap rule above. A gap side is skipped: its
    # black source is synthetic and re-parameterizable, so it can always supply the
    # window.
    if not prev.is_gap:
        a = placed_as(prev, by_id[prev.clip_id])
        # UNCLAMPED, deliberately: `derive_cuts` clamps `clip_in` at 0 for the
        # renderer, and reading a clamped value here would let a short clip pass
        # by silently pretending it starts earlier than it does.
        prev_rate = clip_rate_of(prev, a)
        end_in_clip = clip_in_of(prev, a) + _span(prev) * prev_rate
        if end_in_clip + trail * prev_rate > synced_length(a) + _EPS:
            raise ValueError(
                f"EDL entry {i}: the transition needs {trail:.3f}s of clip "
                f"{prev.clip_id!r} PAST the end of entry {i - 1}'s span, but the clip "
                f"ends {synced_length(a) - end_in_clip:.3f}s after it."
            )
    if not e.is_gap:
        a = placed_as(e, by_id[e.clip_id])
        start_in_clip = clip_in_of(e, a)
        if start_in_clip - lead * clip_rate_of(e, a) < -_EPS:
            raise ValueError(
                f"EDL entry {i}: the transition needs {lead:.3f}s of clip "
                f"{e.clip_id!r} BEFORE its span starts, but the span begins only "
                f"{start_in_clip:.3f}s into the clip."
            )


def derive_cuts(
    edl: Sequence[EdlEntry],
    alignments: Sequence[FootageAlignment],
    clip_paths: dict,
) -> list[AssemblyCut]:
    """Turn a *validated* EDL into render-ready cuts — the ONE place ``clip_in`` is derived.

    Strategies emit only ``{song_start, song_end, clip_id}``; the sign convention
    ``clip_in = song_start - offset + slip`` lives in :func:`clip_in_of` (SSOT), so no
    strategy can desync the cut.
    """
    by_id = {a.clip_id: a for a in alignments}
    cuts = []
    for e in edl:
        if e.is_gap:
            # A gap has no source: the assembler renders fill (black) for the span.
            cuts.append(
                AssemblyCut(
                    song_start=e.song_start,
                    song_end=e.song_end,
                    clip_id="",
                    clip_in=0.0,
                    clip_path="",
                    transition=e.transition,
                    crop=e.crop,
                    crop_end=e.crop_end,
                    look=e.look,
                    look_time_varying=e.look_time_varying,
                )
            )
            continue
        a = placed_as(e, by_id[e.clip_id])
        if e.clip_id not in clip_paths:
            raise ValueError(f"no stored file for clip {e.clip_id!r}")
        cuts.append(
            AssemblyCut(
                song_start=e.song_start,
                song_end=e.song_end,
                clip_id=e.clip_id,
                clip_in=max(0.0, clip_in_of(e, a)),
                clip_path=str(clip_paths[e.clip_id]),
                transition=e.transition,
                crop=e.crop,
                crop_end=e.crop_end,
                look=e.look,
                look_time_varying=e.look_time_varying,
                # what it plays at: its own nudge on its video's clock (muvid#18)
                rate=clip_rate_of(e, a),
                clock=clip_rate_of(replace(e, rate=1.0), a),
                sound_db=e.sound_db,
                sound_lead_s=e.sound_lead_s,
                sound_tail_s=e.sound_tail_s,
            )
        )
    return cuts
