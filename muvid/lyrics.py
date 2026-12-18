"""Lyrics — transcription and markdown round-trip.

Two surfaces for the user:

1. ``transcribe(audio_path)`` — calls ``mixing.transcript.transcribe``
   (ElevenLabs Scribe) and writes the raw word-timestamped JSON to
   ``lyrics/transcript.json``. This is the *seed*; the user is expected
   to correct it.
2. ``write_lyrics_md`` / ``parse_lyrics_md`` — the canonical, editable
   form. A simple markdown with ``[section]`` headers, one line per
   sung line, and an optional ``// <seconds>`` end-of-line anchor.

The alignment module consumes both: it reads ``lyrics.md`` for the
*text* the user committed to, and ``transcript.json`` for the *timing*
to splice in.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional


SECTION_RE = re.compile(r"^\[([^\]]+)\]\s*(.*)$")
ANCHOR_RE = re.compile(r"//\s*([0-9]+(?:\.[0-9]+)?)\s*$")


@dataclass(frozen=True, slots=True, kw_only=True)
class LyricLine:
    """One line of lyric text, optionally with a known start time."""

    text: str
    line_index: int  # 0-based, contiguous across the whole song
    section_label: str = ""
    start_s: float | None = None  # the user's manual anchor, if any
    backing: bool = field(
        default=False, repr=False
    )  # a sung line written in brackets, kept by ``bracketed="keep"``


@dataclass(frozen=True, slots=True, kw_only=True)
class LyricSection:
    """A user-tagged section in the lyrics markdown.

    Times are *optional* — if not present, alignment is computed from
    transcripts; if present, they override.
    """

    label: str
    title: str = ""  # free-form e.g. "verse 1"
    start_s: float | None = None
    end_s: float | None = None
    lines: tuple[LyricLine, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class LyricsDoc:
    """Full parsed view of the user's lyrics markdown."""

    sections: tuple[LyricSection, ...]

    @property
    def lines(self) -> tuple[LyricLine, ...]:
        out: list[LyricLine] = []
        for s in self.sections:
            out.extend(s.lines)
        return tuple(out)


# --- transcription --------------------------------------------------------


def transcribe(
    audio_path: str | Path,
    *,
    api_key: str | None = None,
    out_path: str | Path | None = None,
    cache: bool | str | Path = True,
) -> dict[str, Any]:
    """Run ElevenLabs Scribe on the audio and (optionally) write the JSON.

    Returns the raw response dict (which contains ``words: [...]`` with
    per-word ``text``, ``start``, ``end``, ``confidence``).

    The on-disk Scribe cache (in ``mixing.transcript``) is enabled by
    default, so re-running on the same audio is free. Pass
    ``cache=False`` to force a fresh round-trip.
    """
    from mixing.transcript import transcribe as _transcribe

    response = _transcribe(audio_path, api_key=api_key, cache=cache)
    if out_path is not None:
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w", encoding="utf-8") as f:
            json.dump(response, f, indent=2)
    return response


def words_from_transcript(transcript: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize Scribe's word entries: ``[{text, start, end, confidence}, ...]``.

    Filters out non-word events (Scribe surfaces ``(laughs)`` etc. with
    ``type`` ≠ ``word``) and ones missing timing. ``confidence`` is
    pass-through; absent → ``None``.
    """
    out: list[dict[str, Any]] = []
    for w in transcript.get("words", ()):
        if w.get("type") and w.get("type") != "word":
            continue
        text = (w.get("text") or "").strip()
        start = w.get("start")
        end = w.get("end")
        if not text or start is None or end is None:
            continue
        conf = w.get("confidence")
        out.append(
            {
                "text": text,
                "start": float(start),
                "end": float(end),
                "confidence": float(conf) if conf is not None else None,
            }
        )
    return out


# --- markdown round-trip --------------------------------------------------


class ShapedLyricsWarning(UserWarning):
    """Lyric lines are indented differently, and the parse is about to drop it.

    A lyrics file whose lines carry *differing* leading whitespace is almost
    always a drawn layout (a concrete poem, an *Il pleut*), and the default
    parse strips that whitespace — so the shape is gone before any archetype
    sees it (muvid#109). This is the signal that it happened. Uniform
    indentation (every line indented alike) carries no shape and does not warn.
    """


#: Bracketed lines that are stage directions, not singing: dropped even when
#: ``bracketed="keep"`` (muvid#471). Compared on the lowercased inner text.
PLACEHOLDER_WORDS = frozenset(
    {
        "instrumental",
        "solo",
        "guitar solo",
        "intro",
        "outro",
        "interlude",
        "break",
        "music",
        "silence",
        "instrumental break",
        "instrumental solo",
    }
)


def unbracket(text: str) -> str:
    """``(Oh-oh-oh)`` -> ``Oh-oh-oh``: the words an aligner should measure (muvid#471).

    >>> unbracket("(Oh-oh-oh)"), unbracket("plain")
    ('Oh-oh-oh', 'plain')
    """
    t = text.strip()
    if len(t) > 1 and t.startswith("(") and t.endswith(")"):
        return t[1:-1].strip()
    return text


def parse_lyrics_md(
    md: str, *, preserve_indent: bool = False, bracketed: str = "drop"
) -> LyricsDoc:
    """Parse the user-editable lyrics markdown.

    Format::

        [section_label] optional title
        line of lyric            // 12.5
        another line

        [next section]
        ...

    Empty lines are separators between sections. ``(instrumental)`` or
    any line starting with ``(`` and ending with ``)`` is treated as a
    non-lyric placeholder (no LyricLine emitted). In song lyrics such a line
    is usually *sung* (an echo, ``(Oh-oh-oh)``): ``bracketed="keep"`` emits it
    as a line with ``backing=True`` whose text keeps its brackets (use
    :func:`unbracket` for what an aligner measures). The default ``"drop"``
    leaves every other genre unchanged (muvid#471).

    Leading whitespace is stripped by default, and the result for every
    existing input is unchanged by that default (pinned by a golden test). When
    the lines are indented *differently* from one another — a drawn layout —
    stripping destroys the shape, so a :class:`ShapedLyricsWarning` says so.
    ``preserve_indent=True`` keeps each line's leading whitespace in
    ``LyricLine.text`` instead (trailing whitespace and the ``//`` anchor are
    still removed), which :func:`render_lyrics_md` writes back verbatim and
    which anything displaying that text (an alignment's line text, say) then
    carries. No
    lyric-video archetype honours indentation yet; the word tokeniser skips
    whitespace, so alignment is the same either way. :func:`line_indents`
    reads the indentation without changing the parse.

    >>> md = "[v]\\nIl pleut\\n  des voix\\n"
    >>> [L.text for L in parse_lyrics_md(md, preserve_indent=True).lines]
    ['Il pleut', '  des voix']
    """
    if bracketed not in ("drop", "keep"):
        raise ValueError(f"bracketed must be 'drop' or 'keep', got {bracketed!r}")
    doc, indents = _parse_lyrics_md(
        md, preserve_indent=preserve_indent, bracketed=bracketed
    )
    if not preserve_indent:
        _warn_if_shaped(doc, indents, stacklevel=3)
    return doc


def _warn_if_shaped(doc: LyricsDoc, indents: tuple[str, ...], *, stacklevel: int):
    """Raise a ShapedLyricsWarning when the lines that carry text are indented differently."""
    worded = _worded_indents(doc, indents)
    if not indentation_varies(worded):
        return
    import warnings

    warnings.warn(
        f"{len(worded)} lyric lines carry {len(set(worded))} different "
        "indentations, which may be a drawn layout. The parse strips leading "
        "whitespace and no lyric-video archetype honours indentation "
        "(concrete_page centres every row), so any shape is lost. For a shaped "
        "lyric video see the calligram or shape_fill archetypes; to keep the "
        "indentation in the parsed text, call parse_lyrics_md(..., "
        "preserve_indent=True).",
        ShapedLyricsWarning,
        stacklevel=stacklevel,
    )


def _worded_indents(doc: LyricsDoc, indents: tuple[str, ...]) -> list[str]:
    """Indents of the lines that carry text. An anchor-only line ("   // 4") shapes nothing."""
    return [i for i, line in zip(indents, doc.lines) if line.text]


def layout_dropped(md: str) -> dict[str, int] | None:
    """What the default parse flattens, as data: ``None`` for ordinary lyrics.

    The same test as :class:`ShapedLyricsWarning`, for a caller that cannot see
    a Python warning (an MCP reply, a render's meta; muvid#165). Does not warn.

    >>> layout_dropped("one\\ntwo\\n")
    >>> layout_dropped("one\\n  two\\n    three\\n")
    {'lines': 3, 'indentations': 3}
    """
    doc, indents = _parse_lyrics_md(md, preserve_indent=False)
    worded = _worded_indents(doc, indents)
    if not indentation_varies(worded):
        return None
    return {"lines": len(worded), "indentations": len(set(worded))}


def line_indents(md: str) -> tuple[str, ...]:
    """The leading whitespace of each lyric line, aligned with ``parse_lyrics_md(md).lines``.

    Reads the shape the default parse strips, without changing the parse.

    >>> line_indents("[v]\\none\\n  two\\n(aside)\\n\\tthree\\n")
    ('', '  ', '\\t')
    """
    return _parse_lyrics_md(md, preserve_indent=False)[1]


def indentation_varies(indents: Iterable[str]) -> bool:
    """True when lyric lines are indented differently: a shape a parse would lose.

    >>> indentation_varies(["", "  "]), indentation_varies(["  ", "  "])
    (True, False)
    """
    return len(set(indents)) > 1


def _parse_lyrics_md(
    md: str, *, preserve_indent: bool, bracketed: str = "drop"
) -> tuple[LyricsDoc, tuple[str, ...]]:
    """The parse proper: the doc, plus each lyric line's leading whitespace."""
    sections: list[LyricSection] = []
    current_label: str | None = None
    current_title = ""
    current_lines: list[LyricLine] = []
    indents: list[str] = []
    line_index = 0

    def flush():
        nonlocal current_label, current_title, current_lines
        if current_label is None and not current_lines:
            return
        sections.append(
            LyricSection(
                label=current_label or "",
                title=current_title,
                lines=tuple(current_lines),
            )
        )
        current_label = None
        current_title = ""
        current_lines = []

    for raw in md.splitlines():
        line = raw.strip()
        if not line:
            # Blank line — keep accumulating in the current section. We
            # only flush on a new section header.
            continue
        m = SECTION_RE.match(line)
        if m:
            flush()
            current_label = m.group(1).strip()
            current_title = m.group(2).strip()
            continue
        backing = False
        if bracketed == "drop" and line.startswith("(") and line.endswith(")"):
            # Non-lyric placeholder; ignored.
            continue
        anchor = ANCHOR_RE.search(line)
        start_s: float | None = None
        if anchor:
            start_s = float(anchor.group(1))
            line = ANCHOR_RE.sub("", line).strip()
        if bracketed == "keep" and unbracket(line) != line:
            inner = unbracket(line).lower()
            if not inner or inner in PLACEHOLDER_WORDS:
                continue  # nothing to sing: "()" or a stage direction
            backing = True
        if line.startswith("#"):
            # Markdown headers other than [section] tags are ignored.
            continue
        # Whatever str.strip() took off the front: the same notion of
        # whitespace the default parse has always used.
        indent = raw[: len(raw) - len(raw.lstrip())]
        indents.append(indent)
        current_lines.append(
            LyricLine(
                text=indent + line if preserve_indent and line else line,
                line_index=line_index,
                section_label=current_label or "",
                start_s=start_s,
                backing=backing,
            )
        )
        line_index += 1
    flush()
    return LyricsDoc(sections=tuple(sections)), tuple(indents)


def render_lyrics_md(doc: LyricsDoc) -> str:
    """Inverse of ``parse_lyrics_md``. Stable round-trip."""
    parts: list[str] = []
    for section in doc.sections:
        header = f"[{section.label}]"
        if section.title:
            header += f" {section.title}"
        parts.append(header)
        for line in section.lines:
            text = line.text
            if line.start_s is not None:
                text = f"{text}  // {line.start_s:.2f}"
            parts.append(text)
        parts.append("")
    return "\n".join(parts).rstrip() + "\n"


def lyrics_from_transcript(transcript: dict[str, Any]) -> LyricsDoc:
    """Build a default LyricsDoc from a transcription response.

    Heuristic: split lines on punctuation (``. ? !``) or on long pauses
    (>0.6 s gap between consecutive words). One ``[transcribed]`` section
    holds everything; the user is expected to re-tag with real sections.
    """
    words = words_from_transcript(transcript)
    if not words:
        return LyricsDoc(sections=())
    lines: list[list[dict[str, Any]]] = [[]]
    GAP = 0.6
    for i, w in enumerate(words):
        if i > 0 and w["start"] - words[i - 1]["end"] > GAP:
            if lines[-1]:
                lines.append([])
        lines[-1].append(w)
        if w["text"].endswith((".", "?", "!")):
            lines.append([])
    lines = [grp for grp in lines if grp]

    out_lines: list[LyricLine] = []
    for idx, grp in enumerate(lines):
        text = " ".join(w["text"] for w in grp).strip()
        start_s = float(grp[0]["start"])
        out_lines.append(
            LyricLine(
                text=text,
                line_index=idx,
                section_label="transcribed",
                start_s=start_s,
            )
        )
    return LyricsDoc(
        sections=(
            LyricSection(
                label="transcribed",
                title="auto",
                lines=tuple(out_lines),
            ),
        )
    )


# --- file helpers ---------------------------------------------------------

# Every read/write below pins ``encoding="utf-8"``. Lyrics are non-ASCII by
# nature, and an unqualified ``read_text``/``write_text``/``open`` takes its
# codec from the process locale — ASCII under ``LC_ALL=C`` (a container with no
# locale, cron, a systemd unit), cp1252 on Windows. So the on-disk format is
# UTF-8 *by contract*, which is what these files already are everywhere muvid
# has run; the ambient setting no longer gets a vote.


def write_lyrics_md(path: str | Path, doc: LyricsDoc) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(render_lyrics_md(doc), encoding="utf-8")


def read_lyrics_md(path: str | Path, *, preserve_indent: bool = False) -> LyricsDoc:
    doc, indents = _parse_lyrics_md(
        Path(path).read_text(encoding="utf-8"), preserve_indent=preserve_indent
    )
    if not preserve_indent:
        _warn_if_shaped(doc, indents, stacklevel=3)
    return doc


def read_transcript(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))
