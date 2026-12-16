"""Anchor-and-continue alignment: keep what was measured, re-align the rest after it.

A word aligner run once over a whole sung song often loses track part way through:
the opening lines come back measured, and every line after some point is
interpolated or wrong (the "bad tail"). Re-running it on the remainder fixes most of
that, because the aligner starts again from a clean slate on audio it has not yet
mis-matched. This module does that, as a wrapper over any aligner:

1. align the remaining lines against the audio from ``t0`` on;
2. keep the leading run of lines that were measured well enough
   (:data:`MIN_MEASURED` of their words measured, not interpolated);
3. move ``t0`` to just before the last kept word's end and go to 1;
4. when a pass keeps nothing (an ad-lib, an instrumental before the next line),
   slide ``t0`` on by :data:`SLIDE_S` and retry the same line.

It is a wrapper, not an aligner, so it is not an entry in :mod:`muvid.align`'s
registry: any aligner registered there (``whisperx-lite`` by default) is the
per-pass measure, and a better one registered later improves this for free. The
pass is the one seam (``align_pass``); the default cuts the audio from ``t0`` with
ffmpeg and runs :func:`muvid.lyricvid.timed_text.from_lyrics_and_audio` on it.

A line the passes never place well is NOT dropped: once sliding cannot reach it,
the remaining lines are kept as the last pass returned them (their interpolated
words say so: ``Word.measured`` is ``False``). The result has every lyric line, and
``TimedText.measured`` stays the honest flag.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Callable

from muvid.lyricvid.timed_text import Line, Section, TimedText

__all__ = [
    "align_anchored",
    "AlignPass",
    "MIN_MEASURED",
    "PAD_S",
    "SLIDE_S",
    "SEGMENT_RATE",
    "MAX_PASSES",
]

#: A line counts as placed when at least this fraction of its words was measured.
MIN_MEASURED = 0.6
#: The next pass starts this long before the last kept word ends, so a word sung
#: straight after it is not cut at its attack.
PAD_S = 0.25
#: How far ``t0`` slides when a pass places nothing, before the same line is retried.
SLIDE_S = 2.0
#: Sample rate of the cut segments (speech aligners resample to 16 kHz anyway).
SEGMENT_RATE = 16000
#: The most passes one alignment may run. Each pass runs the inner aligner once,
#: so this bounds the work a long song full of ad-libs can cost (and what a remote
#: caller choosing ``aligner="anchored"`` can ask for). Past it, the remaining lines
#: are kept as the last pass gave them, as when sliding runs out.
MAX_PASSES = int(os.environ.get("MUVID_ANCHORED_MAX_PASSES", "64"))

#: ``(audio, t0, lyrics_file, aligner, workdir) -> TimedText`` for the audio from
#: ``t0`` on, with times on that SEGMENT's clock (``0`` = ``t0``);
#: :func:`align_anchored` shifts them onto the song's.
AlignPass = Callable[[Path, float, Path, "str | None", Path], TimedText]


def default_pass(
    audio: Path, t0: float, lyrics: Path, aligner: str | None, workdir: Path
) -> TimedText:
    """Cut ``audio`` from ``t0`` (mono, :data:`SEGMENT_RATE`) and align ``lyrics`` to it."""
    from muvid.lyricvid.timed_text import from_lyrics_and_audio
    from muvid.visualize.ffmpeg import run_ffmpeg

    seg = workdir / f"{lyrics.stem}.wav"
    run_ffmpeg(
        [
            "-ss",
            f"{t0:.3f}",
            "-i",
            str(audio),
            "-ac",
            "1",
            "-ar",
            str(SEGMENT_RATE),
            str(seg),
        ]
    )
    return from_lyrics_and_audio(seg, lyrics=lyrics, aligner=aligner)


def _placed_well(line: Line, *, min_measured: float) -> bool:
    words = line.words
    return bool(words) and sum(w.measured for w in words) / len(words) >= min_measured


def _on_song_clock(line: Line, t0: float, *, index: int, text: str) -> Line:
    """The pass's line, shifted by ``t0``, carrying the WRITTEN line's text.

    Glyph spans are cleared, as every pass that moves glyphs does (see
    ``Glyph.span``): ``with_spans`` runs last.
    """
    return Line(
        words=tuple(
            replace(
                w,
                start=w.start + t0,
                end=w.end + t0,
                glyphs=tuple(
                    replace(g, start=g.start + t0, end=g.end + t0, span=None)
                    for g in w.glyphs
                ),
            )
            for w in line.words
        ),
        index=index,
        text=text,
    )


def align_anchored(
    audio: Path | str,
    *,
    lyrics: Path | str,
    aligner: str | None = None,
    align_pass: AlignPass = default_pass,
    min_measured: float = MIN_MEASURED,
    pad_s: float = PAD_S,
    slide_s: float = SLIDE_S,
    duration: float | None = None,
    workdir: Path | str | None = None,
) -> TimedText:
    """Align ``lyrics`` to ``audio`` in passes, each starting after the last line placed well.

    Args:
        audio: The sung audio (a lead-vocal stem aligns best).
        lyrics: muvid's lyrics markdown or plain text, one sung line per line.
            Section labels are kept on the result.
        aligner: Registered aligner for each pass (``None``: the installed default).
        align_pass: The per-pass measure (:data:`AlignPass`). Default:
            :func:`default_pass`.
        min_measured: Fraction of a line's words that must be measured for the
            line to be kept from a pass.
        pad_s: The next pass starts this long before the last kept word's end.
        slide_s: Where a pass keeps nothing, the start moves on by this much.
        duration: The song's length in seconds (default: measured with ffprobe).
        workdir: Where the passes' files go (default: a temporary directory).

    Returns:
        A :class:`~muvid.lyricvid.timed_text.TimedText` holding EVERY lyric line,
        on the song's clock, ``source`` ``"anchored:<the last pass's source>"``.

    Examples:
        A fake pass that measures only the first remaining line, one second into
        whatever segment it is given, and interpolates the rest:

        >>> from muvid.lyricvid.timed_text import Word
        >>> def first_only(audio, t0, lyrics, aligner, workdir):
        ...     first, *rest = [r for r in lyrics.read_text().split('\\n') if r]
        ...     lines = [Line(words=(Word(text=first, start=1.0, end=1.5),))]
        ...     lines += [Line(words=(Word(text=r, start=9.0, end=9.5, measured=False),))
        ...               for r in rest]
        ...     return TimedText(sections=(Section(label='*', lines=tuple(lines)),),
        ...                      duration=10.0, source='fake')
        >>> d = Path(tempfile.mkdtemp())
        >>> _ = (d / 'l.txt').write_text('One\\ntwo\\nthree\\n')
        >>> tt = align_anchored(d / 'song.wav', lyrics=d / 'l.txt',
        ...                     align_pass=first_only, duration=20.0, workdir=d)
        >>> [(l.text, l.start) for l in tt.lines()]
        [('One', 1.0), ('two', 2.25), ('three', 3.5)]
        >>> tt.source, tt.measured
        ('anchored:fake', True)
    """
    from muvid.lyrics import parse_lyrics_md

    if aligner is not None and aligner.partition(":")[0] == "anchored":
        raise ValueError(
            "anchored alignment cannot wrap itself; name the inner aligner"
        )
    audio, lyrics = Path(audio), Path(lyrics)
    doc = parse_lyrics_md(lyrics.read_text(encoding="utf-8"))
    wanted = [(ln.section_label or "*", ln.text) for ln in doc.lines]
    if not wanted:
        raise ValueError(f"no lyric lines found in {lyrics}")
    if duration is None:
        from muvid.visualize.ffmpeg import media_duration

        duration = media_duration(audio)
    wd = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="muvid-anchored-"))
    wd.mkdir(parents=True, exist_ok=True)

    placed: list[Line] = []
    t0, i, n_pass, inner = 0.0, 0, 0, "unknown"
    while i < len(wanted):
        lyr = wd / f"pass{n_pass:03d}.txt"
        lyr.write_text(
            "\n".join(text for _, text in wanted[i:]) + "\n", encoding="utf-8"
        )
        tt = align_pass(audio, t0, lyr, aligner, wd)
        n_pass += 1
        inner = tt.source
        got = list(tt.lines())[: len(wanted) - i]
        kept = 0
        for line in got:
            if not _placed_well(line, min_measured=min_measured):
                break
            placed.append(
                _on_song_clock(line, t0, index=i + kept, text=wanted[i + kept][1])
            )
            kept += 1
        if kept and n_pass < MAX_PASSES:
            i += kept
            t0 = max(0.0, placed[-1].end - pad_s)
        elif kept:  # out of passes: keep the rest of this pass as it came back
            for k, line in enumerate(got[kept:], start=kept):
                placed.append(
                    _on_song_clock(line, t0, index=i + k, text=wanted[i + k][1])
                )
            if len(placed) < len(wanted):
                raise ValueError(
                    f"the aligner returned no time for "
                    f"{len(wanted) - len(placed)} line(s)"
                )
            i = len(wanted)
        elif t0 + slide_s < duration - slide_s and n_pass < MAX_PASSES:
            t0 += slide_s  # junk before the next line: slide on, retry the same line
        else:
            # nothing more can be placed well: keep the rest as this pass gave it
            for k, line in enumerate(got):
                placed.append(
                    _on_song_clock(line, t0, index=i + k, text=wanted[i + k][1])
                )
            if len(placed) < len(wanted):
                missing = [text for _, text in wanted[len(placed) :]]
                raise ValueError(
                    f"the aligner returned no time for {len(missing)} "
                    f"line(s), from {missing[0]!r} on"
                )
            i = len(wanted)

    sections: list[Section] = []
    for line, (label, _) in zip(placed, wanted):
        if sections and sections[-1].label == label:
            sections[-1] = Section(label=label, lines=(*sections[-1].lines, line))
        else:
            sections.append(Section(label=label, lines=(line,)))
    return TimedText(
        sections=tuple(sections), duration=duration, source=f"anchored:{inner}"
    )
