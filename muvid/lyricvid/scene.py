"""The renderer-neutral scene — every number computed, no renderer opinions.

A :class:`Scene` is a flat list of :class:`Cue`\\ s: a piece of text, where it
sits, how big it is, what colour, and its time envelope. That is all. It says
nothing about ASS tags or CSS, which is exactly what lets ``render_ass`` and
``render_web`` be two backends over one compiler instead of two half-products.

Positions are **normalised** (``0..1`` of the canvas, origin top-left, anchor at
the text's centre) and sizes are a **fraction of canvas height**, so one scene
renders correctly at 1080p, at 4K and in portrait without recomputation.

The compiler is where the treatment spec stops being advice and becomes
geometry. Each archetype is a small function ``(spec, scene_spec, timed_text,
canvas) -> list[Cue]``; adding one is adding a function and a vocabulary entry,
which is the seam a plugin author or a future muvid uses to grow the vocabulary.
"""

from __future__ import annotations

import math
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from muvid.lyricvid import spec as spec_mod
from muvid.lyricvid.timed_text import Glyph, Line, TimedText, Word

__all__ = [
    "Canvas",
    "Cue",
    "Scene",
    "compile_scene",
    "register_archetype",
    "ARCHETYPE_FNS",
]


@dataclass(frozen=True, slots=True, kw_only=True)
class Canvas:
    """Output geometry. Sizes in the scene are relative to :attr:`height`."""

    width: int = 1920
    height: int = 1080
    fps: int = 30

    @property
    def aspect(self) -> float:
        return self.width / self.height


@dataclass(frozen=True, slots=True, kw_only=True)
class Cue:
    """One piece of text, placed and timed.

    :param x, y: centre of the text, normalised to the canvas (0..1).
    :param size: cap height as a fraction of canvas height.
    :param t_in: when it starts arriving.
    :param t_full: when it is fully arrived. ``t_in == t_full`` is a hard cut.
    :param t_out: when it starts leaving; ``None`` means it never leaves.
    :param t_gone: when it has fully left.
    :param dim_from: when it recedes to ``dim_colour`` (``persistence='dim'``).
    """

    text: str
    x: float
    y: float
    size: float
    t_in: float
    t_full: float
    t_out: float | None = None
    t_gone: float | None = None
    colour: str = "#ffffff"
    dim_colour: str | None = None
    dim_from: float | None = None
    motion: str = "fade"
    layer: int = 0
    #: Free-form, for a renderer that can use it (e.g. per-word wipe fraction).
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True, kw_only=True)
class Scene:
    """Everything a renderer needs, and nothing it has to interpret."""

    canvas: Canvas
    duration: float
    background: str
    cues: tuple[Cue, ...]
    typography: spec_mod.Typography
    #: Provenance, for reporting and for tests.
    meta: dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------
# text helpers
# --------------------------------------------------------------------------


def _apply_case(text: str, case: str) -> str:
    if case == "upper":
        return text.upper()
    if case == "lower":
        return text.lower()
    if case == "title":
        return text.title()
    return text


#: Rough advance width of one character as a fraction of cap height. Used only
#: to lay text out; the renderer does real shaping. Deliberately generous, so
#: layout errs toward too much room rather than overlap.
_CHAR_W = 0.62


#: Advance of a full-width character (kana, CJK, full-width forms) as a
#: fraction of cap height: they occupy a whole em, not ``_CHAR_W`` of one.
_WIDE_CHAR_W = 1.0


def _char_w(ch: str) -> float:
    """``_WIDE_CHAR_W`` for East Asian Wide/Fullwidth characters, else ``_CHAR_W``."""
    return _WIDE_CHAR_W if unicodedata.east_asian_width(ch) in "WF" else _CHAR_W


def _text_width(text: str, size: float, tracking: float = 0.0) -> float:
    """Approximate rendered width, in the same normalised units as ``size``.

    >>> _text_width("ab", 1.0) == 2 * _CHAR_W
    True
    >>> _text_width("カス", 1.0) == 2 * _WIDE_CHAR_W
    True
    """
    if all(
        _char_w(c) == _CHAR_W for c in text
    ):  # bit-identical to before for non-wide text
        return len(text) * size * (_CHAR_W + tracking)
    return sum(_char_w(c) + tracking for c in text) * size


def _fit_size(text: str, *, max_frac: float, canvas: Canvas, base: float) -> float:
    """Shrink ``base`` until ``text`` fits inside ``max_frac`` of the width."""
    limit = max_frac * canvas.aspect  # width budget, in height-relative units
    w = _text_width(text, base)
    return base if w <= limit else max(0.02, base * limit / w)


def _envelope(
    word: Word, sc: spec_mod.Scene, *, line: Line, tt: TimedText
) -> tuple[float, float]:
    """When a cue starts arriving and when it is fully there.

    The model chose a quantisation policy; this applies it to measured times.
    ``line`` quantisation is also the automatic fallback when the word times
    were interpolated rather than measured, because pretending to word-accuracy
    we do not have is the thing that makes a lyric video look broken.
    """
    q = sc.timing.quantize_to
    if q in {"line", "downbeat"} or not word.measured:
        t = line.start
    else:
        t = word.start
    t = max(0.0, t - sc.timing.lead_s)
    # A word shorter than the attack never reached full opacity (fast songs);
    # the arrival must finish by the time the word does.
    return t, min(t + max(0.0, sc.timing.attack_s), max(t, word.end))


def _persistence_times(
    word: Word, line: Line, tt: TimedText, sc: spec_mod.Scene
) -> tuple[float | None, float | None, float | None]:
    """``(t_out, t_gone, dim_from)`` for one word under a persistence policy."""
    fade = 0.25
    if sc.persistence == "hold":
        return None, None, None
    if sc.persistence == "dim":
        return None, None, word.end
    if sc.persistence == "clear_on_line":
        return line.end, line.end + fade, None
    section = tt.section_for(line.start)
    end = section.end if section else line.end
    return end, end + fade, None


# --------------------------------------------------------------------------
# archetypes
# --------------------------------------------------------------------------

ArchetypeFn = Callable[..., list[Cue]]
ARCHETYPE_FNS: dict[str, ArchetypeFn] = {}


def register_archetype(name: str) -> Callable[[ArchetypeFn], ArchetypeFn]:
    """Register a layout archetype.

    Follows muvid's house registry idiom (``register_visual``,
    ``register_aligner``, ``register_selection_strategy``). A new archetype is a
    function plus an entry in :data:`muvid.lyricvid.spec.ARCHETYPES` so the
    model knows it exists.

    >>> @register_archetype('doctest-demo')
    ... def _demo(**kw): return []
    >>> 'doctest-demo' in ARCHETYPE_FNS
    True
    >>> del ARCHETYPE_FNS['doctest-demo']
    """

    def deco(fn: ArchetypeFn) -> ArchetypeFn:
        ARCHETYPE_FNS[name] = fn
        return fn

    return deco


@register_archetype("one_word_centred")
def _one_word_centred(*, sc, direction, lines, tt, canvas, **_) -> list[Cue]:
    """One word at a time, as large as it can be without touching the edges."""
    cues: list[Cue] = []
    base = float(sc.params.get("size", 0.20))
    for line in lines:
        for w in line.words:
            text = _apply_case(w.text, direction.typography.case)
            t_in, t_full = _envelope(w, sc, line=line, tt=tt)
            cues.append(
                Cue(
                    text=text,
                    x=0.5,
                    y=0.5,
                    size=_fit_size(text, max_frac=0.82, canvas=canvas, base=base),
                    t_in=t_in,
                    t_full=t_full,
                    t_out=w.end,
                    t_gone=w.end + 0.08,
                    colour=direction.palette.fg,
                    motion=sc.motion,
                )
            )
    return cues


@register_archetype("stacked_lines")
def _stacked_lines(*, sc, direction, lines, tt, canvas, **_) -> list[Cue]:
    """Lines accumulate down the frame; the current one is accented."""
    cues: list[Cue] = []
    size = float(sc.params.get("size", 0.075))
    # Never reserve more slots than there are lines to put in them: a
    # three-line song laid out on a six-line grid renders in the top third of
    # the frame with dead space below it.
    per_screen = min(int(sc.params.get("lines_on_screen", 6)), max(1, len(lines)))
    gap = size * 1.55
    for i, line in enumerate(lines):
        slot = i % per_screen
        y = 0.5 + (slot - (per_screen - 1) / 2) * gap
        text = _apply_case(line.text, direction.typography.case)
        first = line.words[0] if line.words else None
        if first is None:
            continue
        t_in, t_full = _envelope(first, sc, line=line, tt=tt)
        cycle_end = (
            lines[i + per_screen - slot].start
            if i + per_screen - slot < len(lines)
            else tt.duration
        )
        cues.append(
            Cue(
                text=text,
                x=0.5,
                y=y,
                size=_fit_size(text, max_frac=0.86, canvas=canvas, base=size),
                t_in=t_in,
                t_full=t_full,
                t_out=cycle_end,
                t_gone=cycle_end + 0.3,
                colour=direction.palette.fg,
                dim_colour=direction.palette.dim,
                dim_from=line.end,
                motion=sc.motion,
            )
        )
    return cues


def _karaoke_words(text: str, words, direction) -> list[list]:
    """``[[shown, start, end], ...]`` for one line's karaoke event.

    The shown text of each word is the WRITTEN line's token when the line splits
    into as many tokens as there are aligned words — an aligner's tokens often
    drop the punctuation the lyric was written with — and the aligned word's
    own text otherwise.

    >>> class W:
    ...     def __init__(self, text, start, end): self.text, self.start, self.end = text, start, end
    >>> class D: pass
    >>> d = D(); d.typography = D(); d.typography.case = 'none'
    >>> _karaoke_words('Hello, world!', [W('hello', 1.0, 1.5), W('world', 1.6, 2.0)], d)
    [['Hello,', 1.0, 1.5], ['world!', 1.6, 2.0]]
    """
    written = text.split()
    if len(written) != len(words):
        written = [_apply_case(w.text, direction.typography.case) for w in words]
    return [[shown, float(w.start), float(w.end)] for shown, w in zip(written, words)]


@register_archetype("karaoke_wipe")
def _karaoke_wipe(*, sc, direction, lines, tt, canvas, **_) -> list[Cue]:
    """Two lines low in the frame, the live one wiped word by word.

    Emits a dim cue for the whole line plus one cue per WORD carrying its own
    wipe window — which is how a CSS clip animation wants it. The per-word cues
    sit at widths this module ESTIMATES (``_text_width``), so a renderer whose
    text engine can measure the words itself should not use them: the line cue
    also carries the word times as ``extra["karaoke"]`` (``{"sung": colour,
    "words": [[text, start, end], ...]}``, the line's written punctuation kept
    when the aligned tokens dropped it) and every word cue is marked
    ``extra["karaoke_part"]``. The ASS renderer draws the line as ONE event with
    ``\\kf`` per word, so libass measures, and skips the parts (muvid#458): at
    estimated widths a proportional font overprinted neighbouring words.
    """
    cues: list[Cue] = []
    size = float(sc.params.get("size", 0.070))
    y_live = float(sc.params.get("y", 0.80))
    y_next = y_live + size * 1.6
    lead = float(sc.params.get("preroll_s", 1.0))
    # Each line's live window starts `lead` before it is sung — but never
    # before the previous line has finished, or two lines sit on top of each
    # other at y_live for the whole overlap (most real lyrics have sub-second
    # gaps, so this was the common case, not the edge case).
    starts: list[float] = []
    for i, line in enumerate(lines):
        floor = lines[i - 1].end if i > 0 else 0.0
        starts.append(max(0.0, line.start - lead, floor))
    for i, line in enumerate(lines):
        text = _apply_case(line.text, direction.typography.case)
        fitted = _fit_size(text, max_frac=0.88, canvas=canvas, base=size)
        show_from = starts[i]
        cues.append(
            Cue(
                text=text,
                x=0.5,
                y=y_live,
                size=fitted,
                t_in=show_from,
                t_full=min(show_from + 0.2, line.end),
                t_out=line.end,
                t_gone=line.end + 0.25,
                colour=direction.palette.dim,
                motion="fade",
                layer=0,
                extra={
                    "karaoke": {
                        "sung": direction.palette.accent,
                        "words": _karaoke_words(text, line.words, direction),
                    }
                },
            )
        )
        # the wipe: each word lights the accent colour across its own span.
        # Widths come back in HEIGHT units (that is what _fit_size compares
        # against max_frac * aspect); Cue.x is a fraction of WIDTH, so every
        # horizontal offset is divided by the aspect on the way out.
        width = _text_width(text, fitted, direction.typography.tracking)
        cursor = 0.0
        for w in line.words:
            wt = _apply_case(w.text, direction.typography.case)
            ww = _text_width(wt + " ", fitted, direction.typography.tracking)
            t_full = min(w.start + max(0.01, sc.timing.attack_s), max(w.start, w.end))
            cues.append(
                Cue(
                    text=wt,
                    x=0.5 + (cursor - width / 2 + ww / 2) / canvas.aspect,
                    y=y_live,
                    size=fitted,
                    t_in=w.start,
                    t_full=t_full,
                    t_out=line.end,
                    t_gone=line.end + 0.25,
                    colour=direction.palette.accent,
                    motion="wipe",
                    layer=1,
                    extra={"wipe_end": w.end, "karaoke_part": True},
                )
            )
            cursor += ww
        if i + 1 < len(lines):
            nxt = _apply_case(lines[i + 1].text, direction.typography.case)
            # the preview leaves the moment the next line goes live, so a line
            # is never drawn at y_next and y_live at once
            preview_until = starts[i + 1]
            cues.append(
                Cue(
                    text=nxt,
                    x=0.5,
                    y=y_next,
                    size=_fit_size(nxt, max_frac=0.88, canvas=canvas, base=size * 0.86),
                    t_in=show_from,
                    t_full=min(show_from + 0.2, preview_until),
                    t_out=preview_until,
                    t_gone=preview_until + 0.15,
                    colour=direction.palette.dim,
                    motion="fade",
                    layer=0,
                )
            )
    return cues


#: Seconds the dim->bright handover in ``concrete_page``/``calligram`` takes.
#: Expressed as an overlap between two cues rather than as a renderer effect,
#: so it works on both backends (see ``_concrete_page``, ``_calligram``).
_IGNITE_CROSSFADE_S = 0.12


def _mix(a: str, b: str, t: float) -> str:
    """``#rrggbb`` colour ``t`` of the way from ``a`` to ``b``.

    >>> _mix("#000000", "#ffffff", 0.5)
    '#808080'
    """
    ca = [int(a[i : i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i : i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(ca, cb))


def _fold(ch: str) -> str:
    """The base character, voicing marks dropped: ``バ``/``パ`` -> ``ハ``."""
    return unicodedata.normalize("NFD", ch)[0]


def _word_lit(word: Word, *, line: Line) -> list[tuple[Glyph, float]]:
    """``(glyph, when it lights)`` for each glyph of ``word`` (see :func:`_lit_starts`)."""
    gs = _word_glyphs(word, line=line)
    return list(zip(gs, _lit_starts(gs)))


def _word_glyphs(word: Word, *, line: Line) -> tuple[Glyph, ...]:
    """Measured glyphs if any, else the word's characters spread over it, unmeasured."""
    if word.glyphs:
        return word.glyphs
    # an unmeasured word's own times are already interpolated inside its line
    start, end = word.start, word.end
    chars = [c for c in word.text if not c.isspace()]
    step = (end - start) / max(1, len(chars))
    return tuple(
        Glyph(
            text=c, start=start + i * step, end=start + (i + 1) * step, measured=False
        )
        for i, c in enumerate(chars)
    )


def _lit_starts(glyphs: Sequence[Glyph]) -> list[float]:
    """When each glyph of ONE word lights: its own start, except a glyph the
    stem shows was not sung (``sung=False``, muvid#177), whose time is whatever
    the aligner left there. It lights with the glyph before it in the word, else
    with the word's first sung glyph, so the written word completes without
    anything lighting before its word is sung."""
    first_sung = next((g.start for g in glyphs if g.sung), None)
    out: list[float] = []
    for g in glyphs:
        if g.sung:
            out.append(g.start)
        else:
            out.append(
                out[-1] if out else (g.start if first_sung is None else first_sung)
            )
    return out


#: Seconds a glyph takes to go from grey to lit in ``glyph_pages``. Short on
#: purpose: the point is that the eye sees the change AT the sound.
_GLYPH_IGNITE_S = 0.04
#: Seconds a ``glyph_pages`` page fades in / out.
_PAGE_FADE_S = 0.15


@register_archetype("glyph_pages")
def _glyph_pages(*, sc, direction, lines, tt, canvas, **_) -> list[Cue]:
    """Pages of a few lines; each glyph dim from the page start, lit when sung.

    Per glyph, two overlapping cues (the renderer-neutral dim->ink construction
    of ``concrete_page``/``calligram``): a ghost from the page's start until
    the glyph's measured start, and the ink from then until the page turns.
    Glyphs in ``params.emphasis`` (compared after dropping voicing marks when
    ``fold_marks``, so ``ハ`` covers ``バ`` and ``パ``) use the palette's
    ``dim``/``accent``; the rest a milder grey and highlight
    (``params.mild_dim``/``mild_fg``, derived from the palette by default).
    With no ``emphasis`` every glyph is a target. A glyph with ``sung=False``
    lights with the glyph before it in its word (see :func:`_lit_starts`), and
    never moves a page turn (muvid#177).

    Gloss rows (a transliteration, a translation) go under each line when
    ``params.glosses`` maps a line's text to a list of strings (or to a mapping,
    whose rows ``params.gloss_rows`` picks and orders). Keys are compared with
    whitespace removed, so ``"做运动 做运动"`` finds ``"做运动做运动"``. Rows are
    shown for the page's whole life at ``params.gloss_size`` (0.3) of the glyph
    size, shrunk to fit the width, in ``params.gloss_colours`` (the first is
    near the foreground, later ones dimmer). A line with no gloss gets none.

    With ``params.gloss_sync`` the rows are lit with the glyphs they translate: a row is
    either a string (lit whole with the line's first glyph) or a list of segments
    ``[text, n]``, each covering the next ``n`` non-space glyph characters of the line and
    lit with the first of them, in ``params.gloss_lit_colour`` (the palette's accent); an
    unlit segment is its row colour mixed ``params.gloss_unlit_mix`` (0.4) toward the
    background. Segments whose counts do not add up to the line's glyphs light whole.
    """
    p = sc.params
    pal = direction.palette
    per_page = max(1, int(p.get("lines_on_screen", 2)))
    base_size = float(p.get("size", 0.12))
    preroll = float(p.get("preroll_s", 0.8))
    hold = float(p.get("hold_s", 1.0))
    fold = bool(p.get("fold_marks", True))
    key = _fold if fold else (lambda c: c)
    emphasis = {key(c) for c in str(p.get("emphasis", "")) if not c.isspace()}
    strong = (pal.dim, pal.accent)
    mild = (
        str(p.get("mild_dim") or _mix(pal.dim, pal.bg, 0.55)),
        str(p.get("mild_fg") or _mix(pal.fg, pal.dim, 0.35)),
    )
    word_gap = float(p.get("word_gap", 0.45))  # em between words
    lead = sc.timing.lead_s

    gloss_of = _gloss_lookup(p)
    gloss_size = float(p.get("gloss_size", 0.3))
    gloss_colours = list(
        p.get("gloss_colours")
        or [_mix(pal.fg, pal.bg, 0.2), _mix(pal.fg, pal.bg, 0.45)]
    )
    gloss_sync = bool(p.get("gloss_sync", False))
    gloss_lit = str(p.get("gloss_lit_colour") or pal.accent)
    gloss_unlit_mix = float(p.get("gloss_unlit_mix", 0.4))

    min_lit = float(p.get("min_lit_s", 0.25))
    min_preview = float(p.get("min_preview_s", 0.25))
    pages = [lines[i : i + per_page] for i in range(0, len(lines), per_page)]
    # When the first / last glyph of each page lights up. Page turns are driven
    # by glyph times, not by Line.end: a held last note (or a vendor's generous
    # word end) would otherwise keep the old page up while the next is sung.
    page_glyphs = [
        [
            (g, t)
            for line in pg
            for w in line.words
            for g, t in _word_lit(w, line=line)
            if g.text.strip()
        ]
        for pg in pages
    ]
    keep = [i for i, gs in enumerate(page_glyphs) if gs]  # a page with nothing to light
    pages = [pages[i] for i in keep]
    page_glyphs = [page_glyphs[i] for i in keep]
    firsts = [min(t for _, t in gs) - lead for gs in page_glyphs]
    lasts = [max(t for _, t in gs) - lead for gs in page_glyphs]

    def _turn(n: int) -> float:
        """When page ``n`` gives way: after its last glyph has been lit a
        moment, and before the next page's first glyph, which the learner should
        see grey first. The preview wins when the two collide."""
        if n + 1 == len(pages):
            return max(tt.duration or 0.0, lasts[n] + hold)
        nxt = firsts[n + 1]
        t = max(nxt - preroll, lasts[n] + min_lit)
        # preview wins: a glyph of this page sung after that is lit at the turn
        return max(0.0, min(t, nxt - min_preview))

    cues: list[Cue] = []
    prev_end = 0.0
    for n, page in enumerate(pages):
        shown = max(0.0, firsts[n] - preroll, prev_end)
        turn = _turn(n)
        prev_end = turn
        # lay out every line of the page at one size: the widest line decides
        rows = []
        for line in page:
            items = []  # (glyph, lights at, x-offset in em, width in em)
            x = 0.0
            for wi, w in enumerate(line.words):
                if wi:
                    x += word_gap
                for g, t in _word_lit(w, line=line):
                    cw = sum(_char_w(c) for c in g.text)
                    items.append((g, t, x, cw))
                    x += cw
            rows.append((items, x))
        widest = max((wd for _, wd in rows), default=1.0) or 1.0
        size = min(base_size, 0.9 * canvas.aspect / widest)
        glosses = [gloss_of(line) for line in page]
        # each line is a block: its glyph row, then its gloss rows; blocks are
        # stacked and the stack centred (with no glosses: the old 1.7-size pitch)
        gl_sizes = [
            [
                _fit_size(
                    _row_text(t), max_frac=0.92, canvas=canvas, base=gloss_size * size
                )
                for t in gs
            ]
            for gs in glosses
        ]
        heights = [size * 1.7 + sum(g * 1.45 for g in gz) for gz in gl_sizes]
        top = 0.5 - sum(heights) / 2
        ys = []
        for h in heights:
            ys.append(top + size * 0.85)
            top += h
        for r, (items, width) in enumerate(rows):
            y = ys[r]
            gy = y + size * 0.62
            # when each glyph of this line lights, in reading order (segments of a gloss row
            # light with the first glyph they cover)
            glyph_lit = [
                min(max(shown, lit_at - lead), turn)
                for g, lit_at, _, _ in items
                for c in g.text
                if not c.isspace()
            ]
            for k, (row, gsz) in enumerate(zip(glosses[r], gl_sizes[r])):
                gy += gsz * 0.72
                colour = gloss_colours[min(k, len(gloss_colours) - 1)]
                cues.extend(
                    _gloss_row_cues(
                        row,
                        x=0.5,
                        y=gy,
                        size=gsz,
                        shown=shown,
                        turn=turn,
                        colour=colour,
                        sync=gloss_sync,
                        lit_colour=gloss_lit,
                        unlit_colour=_mix(colour, pal.bg, gloss_unlit_mix),
                        glyph_lit=glyph_lit,
                        extra={"page": n, "gloss": k},
                    )
                )
                gy += gsz * 0.73
            x0 = 0.5 - (width * size / canvas.aspect) / 2
            for g, lit_at, off, cw in items:
                if not g.text.strip():
                    continue
                x = x0 + (off + cw / 2) * size / canvas.aspect
                ghost, ink = (
                    strong if (not emphasis or key(g.text[0]) in emphasis) else mild
                )
                ignite = min(max(shown, lit_at - lead), turn)  # stays on its page
                cues.append(
                    Cue(
                        text=g.text,
                        x=x,
                        y=y,
                        size=size,
                        t_in=shown,
                        t_full=shown + _PAGE_FADE_S,
                        t_out=ignite,
                        t_gone=ignite + _GLYPH_IGNITE_S,
                        colour=ghost,
                        motion="fade",
                        layer=0,
                        extra={"measured": g.measured, "page": n},
                    )
                )
                cues.append(
                    Cue(
                        text=g.text,
                        x=x,
                        y=y,
                        size=size,
                        t_in=ignite,
                        t_full=ignite + _GLYPH_IGNITE_S,
                        t_out=turn,
                        t_gone=turn + _PAGE_FADE_S,
                        colour=ink,
                        motion="fade",
                        layer=1,
                        extra={"measured": g.measured, "page": n},
                    )
                )
    return cues


def _row_text(row: Any) -> str:
    """A gloss row's text: the string, or its segments' texts joined.

    >>> _row_text("zuò"), _row_text([["Nǐ ", 1], ["hǎo", 1]])
    ('zuò', 'Nǐ hǎo')
    """
    return row if isinstance(row, str) else "".join(str(t) for t, _ in row)


def _segment_times(row: Any, glyph_lit: list[float]) -> list[tuple[str, float]]:
    """``[(segment text, when it lights)]`` for one gloss row (see :func:`_glyph_pages`).

    >>> _segment_times([["Nǐ ", 1], ["hǎo", 1]], [1.0, 2.0])
    [('Nǐ ', 1.0), ('hǎo', 2.0)]
    >>> _segment_times("bonjour", [1.0, 2.0])
    [('bonjour', 1.0)]
    >>> _segment_times([["a", 1], ["b", 5]], [1.0, 2.0])  # counts do not add up: whole
    [('ab', 1.0)]
    """
    if not glyph_lit:
        return [(_row_text(row), 0.0)]
    if (
        isinstance(row, str)
        or sum(int(n) for _, n in row) != len(glyph_lit)
        or any(int(n) < 0 for _, n in row)
    ):
        return [(_row_text(row), glyph_lit[0])]
    out, i = [], 0
    for text, n in row:
        at = glyph_lit[min(i, len(glyph_lit) - 1)]
        if out and (
            int(n) == 0 or at <= out[-1][1]
        ):  # covers no glyph, or lights together
            out[-1] = (out[-1][0] + str(text), out[-1][1])
        else:
            out.append((str(text), at))
        i += int(n)
    return out


def _gloss_row_cues(
    row,
    *,
    x,
    y,
    size,
    shown,
    turn,
    colour,
    sync,
    lit_colour,
    unlit_colour,
    glyph_lit,
    extra,
) -> list[Cue]:
    """One gloss row's cues: one static cue, or (``sync``) one cue per lit state, each the
    whole row in coloured runs, so the layout never moves while the segments light."""
    text = _row_text(row)
    common = dict(x=x, y=y, size=size, motion="fade", layer=0)
    if not sync:
        return [
            Cue(
                text=text,
                t_in=shown,
                t_full=shown + _PAGE_FADE_S,
                t_out=turn,
                t_gone=turn + _PAGE_FADE_S,
                colour=colour,
                extra=dict(extra),
                **common,
            )
        ]
    segs = _segment_times(row, glyph_lit)
    bounds = [shown] + [min(max(shown, t), turn) for _, t in segs] + [turn]
    cues = []
    for state in range(len(segs) + 1):  # state = how many segments are lit
        a, b = bounds[state], bounds[state + 1]
        last = state == len(segs)
        if b <= a and not last:  # lit before it was shown
            continue
        first = not cues
        runs = [
            (t, lit_colour if i < state else unlit_colour)
            for i, (t, _) in enumerate(segs)
        ]
        cues.append(
            Cue(
                text=text,
                t_in=a,
                t_full=a + _PAGE_FADE_S if first else a,
                t_out=b,
                t_gone=b + _PAGE_FADE_S if last else b,
                colour=lit_colour if state == len(segs) else unlit_colour,
                extra=dict(extra, runs=runs, lit=state),
                **common,
            )
        )
    return cues


def _as_row(v: Any) -> Any:
    """A gloss row as given: a string, or a list of ``[text, n]`` segments."""
    return [[str(t), int(n)] for t, n in v] if isinstance(v, (list, tuple)) else str(v)


def _gloss_lookup(params: Mapping[str, Any]) -> Callable[[Any], list[str]]:
    """``line -> [gloss row, ...]`` from ``params.glosses`` (see :func:`_glyph_pages`).

    >>> look = _gloss_lookup({"glosses": {"做运动 做运动": {"py": "zuò yùndòng", "fr": "faire du sport"}},
    ...                       "gloss_rows": ["fr"]})
    >>> class L: text = "做运动做运动"
    >>> look(L())
    ['faire du sport']
    """
    table = {
        "".join(str(k).split()): v for k, v in (params.get("glosses") or {}).items()
    }
    order = params.get("gloss_rows")

    def rows(line) -> list[str]:
        v = table.get("".join(str(line.text).split()))
        if v is None:
            return []
        if isinstance(v, Mapping):
            keys = order or list(v)
            return [_as_row(v[k]) for k in keys if v.get(k)]
        return [_as_row(x) for x in v if x]

    return rows


@register_archetype("concrete_page")
def _concrete_page(*, sc, direction, lines, tt, canvas, **_) -> list[Cue]:
    """The whole lyric typeset as one fixed page; words ignite in reading order.

    The page never reflows — every word's position is computed once — so the
    shape the text makes is stable for the whole song, which is the entire
    point of the treatment. Words that have not been sung yet are either absent
    (``persistence`` other than ``dim``) or present in the dim colour.

    The dim->bright handover (``persistence="dim"``) is expressed as an OVERLAP
    OF TWO CUES, the same construction ``calligram`` uses, rather than as the
    ``extra["ignite_at"]`` renderer hint the single-cue form used to rely on:
    ``ignite_at`` is honoured by ``render_web`` only, so under the default
    ``ass`` renderer the page came up fully bright at frame 1 and never
    ignited (muvid#108). Two cues is renderer-neutral — both backends already
    understand ``t_in``/``t_out``/``t_gone``/``layer``.
    """
    cues: list[Cue] = []
    rows = list(lines)
    if not rows:
        return cues
    top = float(sc.params.get("top", 0.08))
    bottom = float(sc.params.get("bottom", 0.94))
    leading = float(sc.params.get("leading", 1.18))
    widest = max((_text_width(l.text, 1.0) / _CHAR_W for l in rows), default=1)

    # one size that makes both the tallest column and the widest row fit
    size_h = (bottom - top) / max(1, len(rows)) / leading
    size_w = (0.90 * canvas.aspect) / max(1, widest * _CHAR_W)
    size = min(size_h, size_w)
    total_h = len(rows) * size * leading
    y0 = (top + bottom) / 2 - total_h / 2 + size * leading / 2

    show_all = sc.persistence == "dim"
    for r, line in enumerate(rows):
        y = y0 + r * size * leading
        row_w = _text_width(
            _apply_case(line.text, direction.typography.case),
            size,
            direction.typography.tracking,
        )
        cursor = 0.0  # height units, from the row's left edge
        for w in line.words:
            wt = _apply_case(w.text, direction.typography.case)
            ww = _text_width(wt + " ", size, direction.typography.tracking)
            t_in, t_full = _envelope(w, sc, line=line, tt=tt)
            # height-unit offset -> width fraction (see karaoke_wipe)
            x = (
                0.5
                + (cursor - row_w / 2 + (ww - _text_width(" ", size)) / 2)
                / canvas.aspect
            )
            if show_all:
                # dim->bright as an overlap of two cues (see docstring) instead
                # of the extra["ignite_at"] hint, which only render_web reads.
                cues.append(
                    Cue(
                        text=wt,
                        x=x,
                        y=y,
                        size=size,
                        t_in=0.0,
                        t_full=0.0,
                        t_out=t_in,
                        t_gone=t_in + _IGNITE_CROSSFADE_S,
                        colour=direction.palette.dim,
                        # The ghost is already on the page, not being sung, so
                        # it never carries the scene's motion: a `typewriter`
                        # ghost would spell itself out across the whole pre-sung
                        # gap (muvid#116). `fade` gives an instant arrival at 0
                        # and the crossfade out at ignite; the INK cue below
                        # carries `sc.motion`.
                        motion="fade",
                        layer=0,
                    )
                )
                cues.append(
                    Cue(
                        text=wt,
                        x=x,
                        y=y,
                        size=size,
                        t_in=t_in,
                        t_full=t_in + _IGNITE_CROSSFADE_S,
                        colour=direction.palette.fg,
                        motion=sc.motion,
                        layer=1,
                    )
                )
            else:
                cues.append(
                    Cue(
                        text=wt,
                        x=x,
                        y=y,
                        size=size,
                        t_in=t_in,
                        t_full=t_full,
                        t_out=None,
                        t_gone=None,
                        colour=direction.palette.fg,
                        dim_colour=None,
                        dim_from=None,
                        motion=sc.motion,
                    )
                )
            cursor += ww
    return cues


@register_archetype("calligram")
def _calligram(*, sc, direction, lines, tt, canvas, **_) -> list[Cue]:
    """Each line is a slanting streak of upright letters, one letter per slot.

    This is the Apollinaire ``Il pleut`` shape, generalised: the lyric is not
    typeset as rows of words but as a *fan of streaks*, one per line, each
    steeper than the one before it, with the letters themselves left upright.
    That upright-letter-on-a-slanting-axis construction is what separates a
    calligram from ordinary shaped text, and it is why ``concrete_page`` (whose
    docstring offers "a concrete poem") cannot express one: it lays every line
    out as a centred horizontal row.

    WHY THIS LIVES IN MUVID, AND WHERE IT PROBABLY BELONGS INSTEAD
    -------------------------------------------------------------
    Strictly, this is *structured text animation* — glyphs placed by a
    parameterised layout and animated on a timeline — which is ``an``'s domain,
    not muvid's. It is here because muvid owns the layout-archetype vocabulary
    that ``lyricvid`` compiles, and because as one function plus one vocabulary
    entry it is exactly the seam this module's docstring describes. The general
    version — a text/typography subgenre in ``an``, where glyphs are first-class
    animatable objects that can appear, transform and move under a declared
    parameterisation, and of which this fan is one preset — is proposed as
    reeleehq/an#155. If that lands, this archetype should become a thin caller
    of it rather than growing more geometry of its own. Do not add a second
    layout family here; add it there.

    GEOMETRY
    --------
    All layout is done in *row-pitch units* — ``u`` across, ``v`` down, one unit
    per letter slot — and only fitted to the canvas at the end. That keeps the
    shape identical in portrait, landscape and 4K, and means the defaults are
    aspect-independent rather than tuned to one frame.

    For streak ``k``, slot ``i``::

        u = head_offset[k] + i * slant[k]
        v = i

    ``slant`` is ``dx/dy`` (a tangent, not an angle) so the recurrence is a plain
    addition. Words are separated by **exactly one** empty slot, which is what
    the 1918 setting of ``Il pleut`` does throughout.

    Defaults describe a generic rain-fan. A facsimile of a specific page passes
    its measured ``slants`` and ``head_offsets`` instead; those are shape
    parameters, not per-letter coordinates, so the spec's "no coordinates" rule
    is intact.

    Parameters (all via ``scene.params``)
    ------------------------------------
    ``slant`` / ``slant_step``  tangent of the first streak, and the increment
        added per streak, so the group fans open as it descends.
    ``head_gap``  horizontal distance between successive streak heads, in slots.
    ``slants`` / ``head_offsets``  explicit per-streak overrides (lists).
    ``top`` / ``bottom`` / ``left`` / ``right``  the box to fit inside.
    ``size_ratio``  cap height as a fraction of the row pitch.
    ``stagger``  0..1 — how much of a word's own duration its letters are
        spread over, so a word trickles down its streak instead of flashing.
    """
    rows = [ln for ln in lines if ln.words]
    if not rows:
        return []

    p = sc.params
    top = float(p.get("top", 0.05))
    bottom = float(p.get("bottom", 0.97))
    left = float(p.get("left", 0.04))
    right = float(p.get("right", 0.96))
    size_ratio = float(p.get("size_ratio", 0.62))
    stagger = min(1.0, max(0.0, float(p.get("stagger", 1.0))))
    n = len(rows)

    # per-streak shape: explicit override, else the fan the scalars describe
    given_slants = [float(x) for x in (p.get("slants") or [])]
    given_heads = [float(x) for x in (p.get("head_offsets") or [])]
    slant0 = float(p.get("slant", 0.19))
    slant_step = float(p.get("slant_step", 0.042))
    head_gap = float(p.get("head_gap", 5.0))
    slant = (
        given_slants
        if len(given_slants) >= n
        else [slant0 + k * slant_step for k in range(n)]
    )
    head = given_heads if len(given_heads) >= n else [k * head_gap for k in range(n)]

    # 1. place every letter on the abstract slot grid
    placed: list[tuple[int, int, str, Word, int, int, Line]] = []
    for k, line in enumerate(rows):
        slot = 0
        for w in line.words:
            text = _apply_case(w.text, direction.typography.case)
            for j, ch in enumerate(text):
                placed.append((k, slot, ch, w, j, len(text), line))
                slot += 1
            slot += 1  # exactly one empty slot between words
    if not placed:
        return []

    # 2. fit the grid to the canvas — the only step that knows the frame
    us = [head[k] + s * slant[k] for k, s, *_ in placed]
    vs = [s for _, s, *_ in placed]
    u_lo, u_hi, v_lo, v_hi = min(us), max(us), min(vs), max(vs)
    u_span = max(1e-6, u_hi - u_lo)
    v_span = max(1e-6, v_hi - v_lo)
    # a horizontal distance of `pitch` height-units is `pitch / aspect` of width
    pitch = min((bottom - top) / v_span, (right - left) * canvas.aspect / u_span)
    x0 = (left + right) / 2 - (u_span * pitch / canvas.aspect) / 2
    y0 = (top + bottom) / 2 - (v_span * pitch) / 2
    size = pitch * size_ratio

    # 3. one cue per letter, ignited on its own word
    show_all = sc.persistence == "dim"
    cues: list[Cue] = []
    for k, s, ch, w, j, ln_len, line in placed:
        if not ch.strip():
            continue
        x = x0 + (head[k] + s * slant[k] - u_lo) * pitch / canvas.aspect
        y = y0 + (s - v_lo) * pitch
        t_in, t_full = _envelope(w, sc, line=line, tt=tt)
        # trickle the word's letters down its streak across the word's own span
        offset = stagger * (j / max(1, ln_len)) * max(0.0, w.end - w.start)
        ignite = t_in + offset
        if show_all:
            # dim->bright as an OVERLAP OF TWO CUES, not a renderer effect:
            # `ignite_at` is honoured by render_web only, so a scene that
            # depended on it would silently render as a flat bright page under
            # the default ASS backend. Two cues is renderer-neutral.
            cues.append(
                Cue(
                    text=ch,
                    x=x,
                    y=y,
                    size=size,
                    t_in=0.0,
                    t_full=0.0,
                    t_out=ignite,
                    t_gone=ignite + _IGNITE_CROSSFADE_S,
                    colour=direction.palette.dim,
                    # the ghost is already on the page: never the scene's
                    # motion (muvid#116, same as concrete_page)
                    motion="fade",
                    layer=0,
                )
            )
            cues.append(
                Cue(
                    text=ch,
                    x=x,
                    y=y,
                    size=size,
                    t_in=ignite,
                    t_full=ignite + _IGNITE_CROSSFADE_S,
                    colour=direction.palette.fg,
                    motion=sc.motion,
                    layer=1,
                )
            )
        else:
            t_out, t_gone, dim_from = _persistence_times(w, line, tt, sc)
            cues.append(
                Cue(
                    text=ch,
                    x=x,
                    y=y,
                    size=size,
                    t_in=ignite,
                    t_full=max(ignite, t_full + offset),
                    t_out=t_out,
                    t_gone=t_gone,
                    colour=direction.palette.fg,
                    dim_colour=direction.palette.dim,
                    dim_from=dim_from,
                    motion=sc.motion,
                )
            )
    return cues


@register_archetype("text_on_path")
def _text_on_path(*, sc, direction, lines, tt, canvas, **_) -> list[Cue]:
    """Words ride a gentle arc across the frame, one line per sweep."""
    cues: list[Cue] = []
    size = float(sc.params.get("size", 0.085))
    amp = float(sc.params.get("amplitude", 0.14))
    for line in lines:
        n = max(1, len(line.words))
        for i, w in enumerate(line.words):
            frac = (i + 0.5) / n
            t_in, t_full = _envelope(w, sc, line=line, tt=tt)
            t_out, t_gone, dim_from = _persistence_times(w, line, tt, sc)
            cues.append(
                Cue(
                    text=_apply_case(w.text, direction.typography.case),
                    x=0.10 + 0.80 * frac,
                    y=0.5 - amp * math.sin(math.pi * frac),
                    size=size,
                    t_in=t_in,
                    t_full=t_full,
                    t_out=t_out,
                    t_gone=t_gone,
                    colour=direction.palette.fg,
                    dim_colour=direction.palette.dim,
                    dim_from=dim_from,
                    motion=sc.motion,
                )
            )
    return cues


@register_archetype("scatter")
def _scatter(*, sc, direction, lines, tt, canvas, **_) -> list[Cue]:
    """Words placed away from centre on a deterministic phyllotaxis spiral.

    Deterministic on purpose: the same song must produce the same video, so the
    placement is a closed-form function of the word's index, never ``random``.
    """
    cues: list[Cue] = []
    size = float(sc.params.get("size", 0.075))
    spread = float(sc.params.get("spread", 0.36))
    golden = math.pi * (3 - math.sqrt(5))
    words = [(l, w) for l in lines for w in l.words]
    n = max(1, len(words))
    for i, (line, w) in enumerate(words):
        r = spread * math.sqrt((i + 0.5) / n)
        a = i * golden
        t_in, t_full = _envelope(w, sc, line=line, tt=tt)
        t_out, t_gone, dim_from = _persistence_times(w, line, tt, sc)
        cues.append(
            Cue(
                text=_apply_case(w.text, direction.typography.case),
                x=0.5 + r * math.cos(a) / canvas.aspect,
                y=0.5 + r * math.sin(a),
                size=size,
                t_in=t_in,
                t_full=t_full,
                t_out=t_out,
                t_gone=t_gone,
                colour=direction.palette.fg,
                dim_colour=direction.palette.dim,
                dim_from=dim_from,
                motion=sc.motion,
            )
        )
    return cues


@register_archetype("shape_fill")
def _shape_fill(*, sc, direction, lines, tt, canvas, **_) -> list[Cue]:
    """Words packed inside an outline, filling it as the song proceeds.

    Placement is delegated to :mod:`muvid.lyricvid.shape`, which grows an
    Archimedean spiral inside the shape's distance field — the classic
    shape-word-cloud construction. It is deterministic and it is Python's job,
    never the model's.
    """
    from muvid.lyricvid.shape import pack_words_into_shape

    words = [(l, w) for l in lines for w in l.words]
    shape = sc.shape or spec_mod.ShapeRef()
    placements = pack_words_into_shape(
        [_apply_case(w.text, direction.typography.case) for _, w in words],
        shape_kind=shape.kind,
        shape_value=shape.value,
        aspect=canvas.aspect,
        base_size=float(sc.params.get("size", 0.06)),
    )
    cues: list[Cue] = []
    for (line, w), place in zip(words, placements):
        if place is None:  # did not fit; dropping is better than overlapping
            continue
        t_in, t_full = _envelope(w, sc, line=line, tt=tt)
        t_out, t_gone, dim_from = _persistence_times(w, line, tt, sc)
        cues.append(
            Cue(
                text=place.text,
                x=place.x,
                y=place.y,
                size=place.size,
                t_in=t_in,
                t_full=t_full,
                t_out=t_out,
                t_gone=t_gone,
                colour=direction.palette.fg,
                dim_colour=direction.palette.dim,
                dim_from=dim_from,
                motion=sc.motion,
            )
        )
    return cues


# --------------------------------------------------------------------------
# the compiler
# --------------------------------------------------------------------------


def _lines_for_scene(sc: spec_mod.Scene, tt: TimedText) -> list[Line]:
    if "*" in sc.applies_to:
        return list(tt.lines())
    wanted = {a.lower() for a in sc.applies_to}
    return [
        l
        for section in tt.sections
        if section.label.lower() in wanted
        for l in section.lines
    ]


def compile_scene(
    treatment: spec_mod.TreatmentSpec,
    timed_text: TimedText,
    *,
    canvas: Canvas | None = None,
) -> Scene:
    """Turn a treatment plus timed text into a fully-resolved :class:`Scene`.

    Every number in the result was computed here, from measurement. Nothing the
    model wrote reaches a renderer as a coordinate or a time.

    >>> from muvid.lyricvid.timed_text import from_words
    >>> tt = from_words([('one', 0.0, .5), ('two', .5, 1.0)], duration=1.0)
    >>> s = compile_scene(spec_mod.TreatmentSpec(), tt)
    >>> len(s.cues), s.cues[0].text
    (2, 'one')
    """
    canvas = canvas or Canvas()
    treatment, _notes = spec_mod.repair(treatment)
    direction = treatment.direction

    covered: set[int] = set()
    cues: list[Cue] = []
    fallback: spec_mod.Scene | None = None

    def run(sc: spec_mod.Scene, lines: list[Line]) -> None:
        fn = ARCHETYPE_FNS.get(sc.archetype)
        if fn is None:  # repair() guarantees this, but stay total
            fn = ARCHETYPE_FNS["one_word_centred"]
        cues.extend(
            fn(sc=sc, direction=direction, lines=lines, tt=timed_text, canvas=canvas)
        )
        covered.update(id(l) for l in lines)

    # Named scenes first: a scene that names a section wins that section even
    # if a '*' scene is listed before it.
    for sc in treatment.scenes:
        if "*" in sc.applies_to:
            if fallback is None:
                fallback = sc
            continue
        lines = [l for l in _lines_for_scene(sc, timed_text) if id(l) not in covered]
        if lines:
            run(sc, lines)

    # Then everything nothing claimed goes to the '*' scene — or, if the spec
    # named only sections, to a default scene. The promise in spec.Scene's
    # docstring ("sections the spec does not mention fall back") was written
    # before the code that keeps it; a lyric must never silently vanish.
    uncovered = [l for l in timed_text.lines() if id(l) not in covered]
    uncovered_sections = sorted(
        {s.label for s in timed_text.sections for l in s.lines if id(l) not in covered}
    )
    if uncovered:
        run(fallback or spec_mod.Scene(), uncovered)

    return Scene(
        canvas=canvas,
        duration=timed_text.duration,
        background=direction.palette.bg,
        cues=tuple(sorted(cues, key=lambda c: (c.t_in, c.layer))),
        typography=direction.typography,
        meta={
            "source": timed_text.source,
            "measured": timed_text.measured,
            "archetypes": sorted({s.archetype for s in treatment.scenes}),
            "n_cues": len(cues),
            # sections no named scene claimed (rendered by the fallback);
            # omit-when-empty so a fully-specified treatment carries no noise
            **(
                {"uncovered_sections": uncovered_sections}
                if uncovered_sections
                and not any("*" in s.applies_to for s in treatment.scenes)
                else {}
            ),
        },
    )
