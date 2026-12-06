"""The pluggable ``SelectionStrategy`` registry — alignments → an EDL.

The user-extensible strategy pattern behind full-auto assembly: a strategy turns a set of
:class:`~muvid.footage.edl.FootageAlignment`\\ s (which clip covers which span of the
song, with a confidence) into an EDL (which clip to SHOW for each span). Strategies emit
only ``{song_start, song_end, clip_id}`` — the ``clip_in`` sign convention lives in
:func:`muvid.footage.edl.derive_cuts` (SSOT), so a third-party strategy can't desync the
cut. Every strategy's output still passes :func:`~muvid.footage.edl.validate_edl` before
any cutting, so a strategy that leaves a gap fails loudly with the exact uncovered span.

**A strategy sees ``reliable`` the way it already sees ``overlaps``: as a preference**
(muvid#88). Every built-in ranks a vouched clip above an unvouched one for the same span
via :func:`muvid.footage.trust.prefer_trusted`, and falls back to an unvouched clip only where nothing else
covers the span — so one badly-aligned clip in a shoot costs the spans only it covered,
not the whole edit. The strategies still decide nothing about trust: they never drop a
source, and the verdict they read (``FootageAlignment.reliable``) is
:func:`~muvid.footage.edl.vouches_for`'s. A third-party strategy that ranks clips itself
should carry the same preference; ``weighted`` does it as a reward penalty rather than a
special case (see :mod:`muvid.footage.select_score`).

Registry idiom mirrors ``mixing.audio.segmentation`` (a ``strategy: str | callable`` param
+ a ``_STRATEGIES`` dict + :func:`resolve_strategy`) — the federation's established shape.
Register your own with :func:`register_selection_strategy`.

**A key may carry a parameter** (muvid#20): ``"prefer_clip:cam2"`` is the strategy that
shows clip ``cam2`` wherever it covers, ``"round_robin:3"`` rotates the cameras every 3
seconds. The registry's exact-match lookup is untouched; a key with a colon whose prefix
was registered with :func:`register_parameterised_strategy` is built on resolution by the
prefix's factory (``factory(argument) -> SelectionStrategy``, which raises ``ValueError``
for an argument it refuses). :func:`list_parameterised_strategies` names the forms on offer.
"""

from __future__ import annotations

import importlib
import inspect
import os
from typing import Callable, Sequence

from muvid.footage.edl import (
    SELECTION_MIN_UNVERIFIED_S,
    EdlEntry,
    FootageAlignment,
)
from muvid.footage.trust import prefer_trusted, tier_edges

#: A strategy: alignments + song duration → an EDL (built-ins ignore song_duration but it
#: is passed so a strategy MAY reason about the full timeline).
#:
#: **Score-driven opt-in (progressive disclosure).** A strategy that needs the score tensor
#: + beats declares a keyword-only ``context`` parameter (or ``**kwargs``); :func:`select_edl`
#: then passes a ``SelectionContext`` (defined in :mod:`muvid.footage.select_score`) as
#: ``context=``. The built-ins take only ``(alignments, song_duration)`` and never see it —
#: the exact same dispatch idiom as ``nw.jobs._call_dispatch``. The magic parameter name is
#: literally ``context``.
SelectionStrategy = Callable[..., "list[EdlEntry]"]

_STRATEGIES: dict[str, SelectionStrategy] = {}
#: Lazily-loaded strategies: slug -> ``"module:func"``. Resolved (imported) only on first
#: use, so listing/registering the score-driven ``weighted`` strategy never pulls numpy onto
#: the import-light path (thorwhalen/muvid#13; keeps ``import muvid.footage`` cv2/numpy-free).
_LAZY_STRATEGIES: dict[str, str] = {}
#: Each strategy's name in words — what a screen labels it with and what ``explain``
#: says when one cut a video (muvid#217), so the two share one wording.
_TITLES: dict[str, str] = {}
_EPS = 1e-6


def register_selection_strategy(
    slug: str, fn: SelectionStrategy, *, title: str | None = None
) -> SelectionStrategy:
    """Register a selection strategy under ``slug`` (returns it, for inline use).

    ``title`` is its name in words (default: from the slug, see :func:`strategy_title`).
    """
    _check_slug(slug)
    _check_title(title)
    if not callable(fn):
        raise TypeError("a selection strategy must be callable")
    _STRATEGIES[slug] = fn
    _set_title(slug, title)
    return fn


def register_lazy_strategy(
    slug: str, target_ref: str, *, title: str | None = None
) -> None:
    """Register a strategy by a ``"module:func"`` reference, imported only on first use.

    Lets a heavy strategy (numpy DP, cv2, …) be *listed* and *named* without importing its
    module at registration time — the import happens in :func:`resolve_strategy`.
    """
    _check_slug(slug)
    _check_title(title)
    if ":" not in target_ref:
        raise ValueError(f"target_ref must be 'module:func', got {target_ref!r}")
    _LAZY_STRATEGIES[slug] = target_ref
    _set_title(slug, title)


#: Parameterised strategies: prefix -> (factory(argument) -> strategy, the form's
#: placeholder such as ``"<clip_id>"``). See :func:`register_parameterised_strategy`.
_PARAMETERISED: dict[
    str, tuple[Callable[[str], SelectionStrategy], str, str | None]
] = {}


def register_parameterised_strategy(
    prefix: str,
    factory: Callable[[str], SelectionStrategy],
    *,
    parameter: str,
    title: str | None = None,
) -> None:
    """Register ``"<prefix>:<argument>"`` keys: ``factory(argument)`` builds the strategy.

    ``parameter`` is the argument's placeholder in words (``"<clip_id>"``), what
    :func:`list_parameterised_strategies` shows; ``title`` may use ``{argument}``.
    """
    _check_slug(prefix)
    _check_title(title)
    if ":" in prefix:
        raise ValueError(f"a strategy prefix has no colon: {prefix!r}")
    if not callable(factory):
        raise TypeError("a strategy factory must be callable")
    _PARAMETERISED[prefix] = (factory, parameter, title)


def list_parameterised_strategies() -> dict[str, str]:
    """The keys that take a parameter, as ``{prefix: "prefix:<parameter>"}``, sorted."""
    return {p: f"{p}:{_PARAMETERISED[p][1]}" for p in sorted(_PARAMETERISED)}


def _check_title(title: str | None) -> None:
    """Refuse a blank title BEFORE anything is registered, so a refused call changes
    nothing."""
    if title is not None and not (isinstance(title, str) and title.strip()):
        raise ValueError(f"a strategy title must be non-empty words: {title!r}")


def _set_title(slug: str, title: str | None) -> None:
    if title is not None:
        _TITLES[slug] = title
    else:  # a re-registration without a title must not keep the old one's words
        _TITLES.pop(slug, None)


def strategy_title(slug: str) -> str:
    """``slug``'s name in words: its registered ``title``, else the slug made readable
    (``"my_rule"`` -> ``"My rule"``), so every listed strategy has one."""
    prefix, colon, argument = slug.partition(":")
    if colon and prefix in _PARAMETERISED:
        words = _PARAMETERISED[prefix][2] or prefix.replace("_", " ").capitalize()
        return (
            words.format(argument=argument)
            if "{argument}" in words
            else f"{words} {argument}"
        )
    return _TITLES.get(slug) or slug.strip("_").replace("_", " ").capitalize() or slug


def _check_slug(slug: str) -> None:
    if not isinstance(slug, str) or not slug.strip() or any(c.isspace() for c in slug):
        raise ValueError(
            f"strategy slug must be a non-empty whitespace-free string: {slug!r}"
        )


def list_strategies() -> list[str]:
    """All strategy slugs (eager + lazy), sorted. Lazy slugs are NOT imported to list them."""
    return sorted(set(_STRATEGIES) | set(_LAZY_STRATEGIES))


def resolve_strategy(strategy: "str | SelectionStrategy") -> SelectionStrategy:
    """Resolve a strategy name OR a bare callable to a :data:`SelectionStrategy`.

    A lazy slug is imported here (and cached into the eager table) on first resolution.
    """
    if callable(strategy):
        return strategy
    if strategy in _STRATEGIES:
        return _STRATEGIES[strategy]
    if strategy in _LAZY_STRATEGIES:
        module_name, _, func_name = _LAZY_STRATEGIES[strategy].partition(":")
        fn = getattr(importlib.import_module(module_name), func_name)
        _STRATEGIES[strategy] = fn  # cache the resolved callable
        return fn
    prefix, colon, argument = strategy.partition(":")
    if colon and prefix in _PARAMETERISED:
        if not argument.strip():
            form = list_parameterised_strategies()[prefix]
            raise ValueError(f"strategy {strategy!r} needs its parameter: {form}")
        return _PARAMETERISED[prefix][0](argument)  # built per call, never cached
    raise KeyError(
        f"unknown strategy {strategy!r}; registered: {list_strategies()}"
        + (
            f"; with a parameter: {list(list_parameterised_strategies().values())}"
            if _PARAMETERISED
            else ""
        )
    )


def _call_strategy(fn, alignments, song_duration, context):
    """Call ``fn``, passing ``context=`` only if it declares ``context`` or ``**kwargs``.

    Mirrors ``nw.jobs._call_dispatch`` exactly (try/except signature; VAR_KEYWORD → pass;
    else pass only when a ``context`` parameter is present) so a 2-arg built-in is untouched
    and a ``def s(a, d, **kw)`` strategy still receives the context.
    """
    accepts_context = False
    try:
        params = inspect.signature(fn).parameters.values()
        accepts_context = any(p.kind is p.VAR_KEYWORD for p in params) or any(
            p.name == "context" for p in params
        )
    except (ValueError, TypeError):
        accepts_context = False
    if accepts_context:
        return fn(alignments, song_duration, context=context)
    return fn(alignments, song_duration)


def select_edl(
    strategy: "str | SelectionStrategy",
    alignments: Sequence[FootageAlignment],
    song_duration: float,
    *,
    context=None,
) -> list[EdlEntry]:
    """Run ``strategy`` (name or callable) to produce an EDL from ``alignments``.

    ``context`` (a ``SelectionContext``) is passed to score-driven strategies that declare it;
    the alignment-only built-ins ignore it. See :data:`SelectionStrategy`.
    """
    return list(
        _call_strategy(resolve_strategy(strategy), alignments, song_duration, context)
    )


# --------------------------------------------------------------------------
# The built-in strategies — all deterministic, non-AI, over the covered timeline.
# --------------------------------------------------------------------------


def _breakpoints(alignments: Sequence[FootageAlignment]) -> list[float]:
    """Sorted unique coverage boundaries — the elementary-interval grid — and the edges
    of every trust tier's intervals (:mod:`muvid.footage.trust`; the unverified
    stretches of muvid#16 today), so a preference can change there.

    A stretch edge closer than :data:`SELECTION_MIN_UNVERIFIED_S` to a boundary already
    on the grid is left off it (muvid#241 review): its position is only good to the span
    window, and an interval that short between them is a flash cut made on noise.
    """
    bs = {round(x, 6) for a in alignments for x in a.coverage}
    for x in (round(x, 6) for x in tier_edges(alignments)):
        if all(abs(x - b) >= SELECTION_MIN_UNVERIFIED_S for b in bs):
            bs.add(x)
    return sorted(bs)


def _covering(
    alignments: Sequence[FootageAlignment], mid: float
) -> list[FootageAlignment]:
    """Alignments whose coverage contains ``mid``."""
    return [a for a in alignments if a.coverage[0] - _EPS <= mid < a.coverage[1] + _EPS]


def _coalesce(spans: list[tuple[float, float, str]]) -> list[EdlEntry]:
    """Merge consecutive same-clip elementary spans into one EDL entry."""
    out: list[EdlEntry] = []
    for start, end, clip_id in spans:
        if out and out[-1].clip_id == clip_id and abs(out[-1].song_end - start) <= 1e-3:
            out[-1] = EdlEntry(out[-1].song_start, end, clip_id)
        else:
            out.append(EdlEntry(start, end, clip_id))
    return out


def _slices(lo: float, hi: float, step_s: float | None):
    """``[lo, hi]`` as one span, or as consecutive slices of at most ``step_s`` seconds
    (the last may be shorter, and never shorter than a millisecond)."""
    if not step_s:
        yield lo, hi
        return
    start = lo
    while hi - start > 1e-3:
        end = min(hi, start + step_s)
        if hi - end <= 1e-3:
            end = hi
        yield start, end
        start = end


def _build(alignments, pick, *, max_span_s: float | None = None) -> list[EdlEntry]:
    """Walk the elementary intervals, ``pick`` a clip for each covered one, coalesce.

    ``pick(covering, prev_clip_id) -> clip_id``. Intervals covered by no clip are left
    out — the resulting gap is surfaced by validate_edl with the exact uncovered span.
    ``max_span_s`` cuts each interval into slices of at most that length first, so a
    strategy that rotates can rotate inside one long interval.
    """
    if not alignments:
        return []
    bs = _breakpoints(alignments)
    spans: list[tuple[float, float, str]] = []
    prev_clip_id = None
    for interval_lo, interval_hi in zip(bs, bs[1:]):
        for lo, hi in _slices(interval_lo, interval_hi, max_span_s):
            if hi - lo <= 1e-3:
                continue
            covering = _covering(alignments, (lo + hi) / 2)
            if not covering:
                prev_clip_id = None  # a gap breaks continuity
                continue
            # Trust first, then whatever the strategy optimizes (muvid#88). Here rather
            # than in each `pick` so every built-in — and `fewest_cuts`, which would
            # otherwise sit on an unvouched clip precisely because staying is free —
            # carries it identically.
            covering = prefer_trusted(covering, (lo + hi) / 2)
            clip_id = pick(covering, prev_clip_id)
            spans.append((lo, hi, clip_id))
            prev_clip_id = clip_id
    return _coalesce(spans)


def best_confidence(alignments, song_duration) -> list[EdlEntry]:
    """For each covered span, show the highest-confidence clip (ties: longest coverage)."""

    def pick(covering, _prev):
        return max(
            covering, key=lambda a: (a.confidence, a.coverage[1] - a.coverage[0])
        ).clip_id

    return _build(alignments, pick)


def longest_take(alignments, song_duration) -> list[EdlEntry]:
    """Prefer the clip that keeps rolling longest — pick the one whose coverage extends
    furthest forward (ties: higher confidence). Yields long, continuous takes."""

    def pick(covering, _prev):
        return max(covering, key=lambda a: (a.coverage[1], a.confidence)).clip_id

    return _build(alignments, pick)


def fewest_cuts(alignments, song_duration) -> list[EdlEntry]:
    """Stay on the current clip as long as it covers; only switch when it runs out
    (then to the clip extending furthest). Minimizes the number of cuts."""

    def pick(covering, prev):
        if prev is not None and any(a.clip_id == prev for a in covering):
            return prev
        return max(covering, key=lambda a: (a.coverage[1], a.confidence)).clip_id

    return _build(alignments, pick)


#: How long ``round_robin`` stays on one camera before the next (seconds, env-tunable).
ROUND_ROBIN_SHOT_S = float(os.environ.get("MUVID_FOOTAGE_ROUND_ROBIN_SHOT_S", "4.0"))


def round_robin_strategy(shot_s: float = ROUND_ROBIN_SHOT_S) -> SelectionStrategy:
    """A strategy that rotates through the clips that cover each moment, ``shot_s``
    seconds at a time, in clip-id order: the camera after the one just shown, else the
    first. Deterministic, no scores; trust still ranks first (:func:`_build`)."""
    if not shot_s > 0:
        raise ValueError(f"round_robin needs a shot length above zero: {shot_s!r}")

    def round_robin(alignments, song_duration) -> list[EdlEntry]:
        def pick(covering, prev):
            ids = sorted(a.clip_id for a in covering)
            return next((c for c in ids if prev is not None and c > prev), ids[0])

        return _build(alignments, pick, max_span_s=shot_s)

    return round_robin


def prefer_clip_strategy(clip_id: str) -> SelectionStrategy:
    """A strategy that shows ``clip_id`` wherever it covers (trusted, else where no
    trusted clip does) and the best-aligned clip elsewhere. Raises ``ValueError``, naming
    the clips there are, when no alignment is ``clip_id``: a typo must not read as
    "preferred nothing"."""

    def prefer_clip(alignments, song_duration) -> list[EdlEntry]:
        known = sorted(a.clip_id for a in alignments)
        if clip_id not in known:
            raise ValueError(
                f"prefer_clip: no clip {clip_id!r} to prefer; the clips are {known}"
            )

        def pick(covering, _prev):
            for a in covering:
                if a.clip_id == clip_id:
                    return clip_id
            return max(
                covering, key=lambda a: (a.confidence, a.coverage[1] - a.coverage[0])
            ).clip_id

        return _build(alignments, pick)

    return prefer_clip


def _round_robin_from_key(argument: str) -> SelectionStrategy:
    try:
        return round_robin_strategy(float(argument))
    except ValueError as exc:
        raise ValueError(
            f"round_robin:{argument!r} — the parameter is the seconds per shot, "
            f"for example round_robin:3 ({exc})"
        ) from exc


for _slug, _fn, _title in [
    ("best_confidence", best_confidence, "Best-aligned video at each moment"),
    ("longest_take", longest_take, "Longest takes"),
    ("fewest_cuts", fewest_cuts, "Fewest cuts"),
]:
    register_selection_strategy(_slug, _fn, title=_title)

register_selection_strategy(
    "round_robin", round_robin_strategy(), title="Rotate through the videos"
)
register_parameterised_strategy(
    "round_robin",
    _round_robin_from_key,
    parameter="<seconds_per_shot>",
    title="Rotate through the videos every {argument} s",
)
register_parameterised_strategy(
    "prefer_clip",
    prefer_clip_strategy,
    parameter="<clip_id>",
    title="Prefer {argument}",
)

# The score-driven beat-snapped semi-Markov Viterbi selector (thorwhalen/muvid#13). Lazy:
# its module pulls numpy, so it is registered by reference and imported only when resolved —
# keeping `import muvid.footage` numpy-free (and `list_strategies()` shows it regardless).
register_lazy_strategy(
    "weighted",
    "muvid.footage.select_score:weighted_selection",
    title="Best footage by its scores",
)

#: The default auto-strategy when none is chosen.
DEFAULT_STRATEGY = "best_confidence"
