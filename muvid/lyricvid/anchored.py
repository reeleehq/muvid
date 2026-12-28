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
4. when a pass keeps nothing (an instrumental before the next line), slide ``t0``
   on by :data:`SLIDE_S` and retry the same line;
5. when the slide for one line passes :data:`MAX_SLIDE_S` past where its search
   began (the line is sung differently from its text: an ad-lib, a changed word, a
   skipped line), give up on THAT line, go back to where its search began and go
   on with the next one (muvid#462). Without this bound one unplaceable line slid
   past every later line and lost them all.

It is a wrapper, not an aligner, so it is not an entry in :mod:`muvid.align`'s
registry: any aligner registered there (``whisperx-lite`` by default) is the
per-pass measure, and a better one registered later improves this for free. The
pass is the one seam (``align_pass``); the default cuts the audio from ``t0`` with
ffmpeg and runs :func:`muvid.lyricvid.timed_text.from_lyrics_and_audio` on it.

A line the passes never place well is NOT dropped: it is given the gap between
its placed neighbours, its written words spread evenly over it with
``Word.measured=False``, so the renderer shows it and a timing editor can flag it
for correction. When passes run out (:data:`MAX_PASSES`), the remaining lines are
kept as the last pass returned them (interpolated words say so too). The result
has every lyric line, and ``TimedText.measured`` stays the honest flag.

Last, a line's first word is taken off the pause before it. A transcription often
starts the first word after a pause where the word before it ended, so the line lights
up while nobody sings. :func:`start_on_the_voice` moves such a start to where the voice
comes back; nothing else moves.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import replace
from itertools import groupby
from pathlib import Path
from typing import Callable, Sequence

from muvid.lyricvid.timed_text import Line, Section, TimedText, Word

__all__ = [
    "align_anchored",
    "AlignPass",
    "MIN_MEASURED",
    "PAD_S",
    "SLIDE_S",
    "MAX_SLIDE_S",
    "SEGMENT_RATE",
    "MAX_PASSES",
    "start_on_the_voice",
    "MIN_PAUSE_S",
    "QUIET_DB",
    "MIN_VOICE_S",
]

#: A line counts as placed when at least this fraction of its words was measured.
MIN_MEASURED = 0.6
#: The next pass starts this long before the last kept word ends, so a word sung
#: straight after it is not cut at its attack.
PAD_S = 0.25
#: How far ``t0`` slides when a pass places nothing, before the same line is retried.
SLIDE_S = 2.0
#: How far past where its search began ``t0`` may slide for ONE line before that
#: line is given up on (and filled from its neighbours). 20 s spans an instrumental
#: break; on a real song it is what let every line after an ad-lib be placed.
MAX_SLIDE_S = 20.0
#: The shortest a filled-in (unplaced) word may last, where its neighbours leave
#: less room than this per word.
MIN_FILL_WORD_S = 0.1
#: Sample rate of the cut segments (speech aligners resample to 16 kHz anyway).
SEGMENT_RATE = 16000
#: The most passes one alignment may run. Each pass runs the inner aligner once,
#: so this bounds the work a long song full of ad-libs can cost (and what a remote
#: caller choosing ``aligner="anchored"`` can ask for); each unplaceable line costs
#: up to ``MAX_SLIDE_S / SLIDE_S + 1`` passes. Past it, the remaining lines are
#: kept as the last pass gave them.
MAX_PASSES = int(os.environ.get("MUVID_ANCHORED_MAX_PASSES", "128"))

#: A line's first word is taken off the pause before it when it spans at least this
#: much unbroken quiet: longer than the closed consonants inside a word.
MIN_PAUSE_S = 0.3
#: A frame is quiet this far under the voice's own loud level. Lower, and what leaks into
#: a separated voice counts as singing; higher, and a softly sung word counts as quiet
#: (so does one sung this far under the loudest passages of its song).
QUIET_DB = -35.0
#: Sound shorter than this inside a pause (a click, a lip noise) is not the voice, and a
#: dip shorter than this inside the voice (a creaky or wavering one) is not quiet.
MIN_VOICE_S = 0.05
#: Frame length of those levels, and how near the previous word's end a start is at it.
_LEVEL_FRAME_S = 0.01
_AT_S = 0.03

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


def _inner_is_whisper(aligner: str | None) -> bool:
    """True when the per-pass aligner transcribes with faster-whisper (the default, if installed)."""
    if aligner in ("whisperx-lite", "token-match"):
        return True
    if aligner is None:
        from importlib.util import find_spec

        return find_spec("faster_whisper") is not None
    return False


def transcript_pass(words: list[dict], *, duration: float) -> AlignPass:
    """A pass that matches against one whole-song transcript instead of re-transcribing.

    ``words`` is ``muvid.align.transcribe_words(audio)``, made once. A pass at ``t0``
    keeps the words from ``t0`` on (moved onto the segment's clock) and re-runs only
    the greedy matcher, so a pass costs milliseconds where ``default_pass`` pays an
    ffmpeg cut and Whisper over the whole remainder (muvid#477).
    """

    def run(audio: Path, t0: float, lyrics: Path, aligner, workdir: Path) -> TimedText:
        from muvid.lyricvid.timed_text import from_lyrics_and_audio

        rest = [
            {**w, "start": w["start"] - t0, "end": w["end"] - t0}
            for w in words
            if w["start"] >= t0
        ]
        return from_lyrics_and_audio(
            audio,
            lyrics=lyrics,
            aligner=aligner,
            duration=max(duration - t0, 0.001),
            words=rest,
        )

    return run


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


def _fill_unplaced(
    placed: list[Line | None], wanted: list[tuple[str, str]], *, duration: float
) -> list[Line]:
    """Give each run of unplaced lines the gap between its placed neighbours.

    The written words are spread evenly over the gap, ``measured=False``.

    >>> w = lambda t, a, b: Word(text=t, start=a, end=b)
    >>> lines = [Line(words=(w('a', 1.0, 2.0),), index=0, text='a'), None,
    ...          Line(words=(w('d', 6.0, 7.0),), index=2, text='d')]
    >>> out = _fill_unplaced(lines, [('*', 'a'), ('*', 'b c'), ('*', 'd')], duration=9.0)
    >>> [(x.text, x.start, x.end, x.measured) for x in out[1].words]
    [('b', 2.0, 4.0, False), ('c', 4.0, 6.0, False)]
    """
    out: list[Line] = []
    n, k = len(placed), 0
    while k < n:
        if placed[k] is not None:
            out.append(placed[k])
            k += 1
            continue
        end = k
        while end < n and placed[end] is None:
            end += 1
        lo = out[-1].end if out else 0.0
        hi = placed[end].start if end < n else duration
        texts = [(j, wanted[j][1]) for j in range(k, end)]
        n_words = sum(max(1, len(t.split())) for _, t in texts)
        step = max(hi - lo, n_words * MIN_FILL_WORD_S) / n_words
        at = lo
        for j, text in texts:
            words = []
            for token in text.split() or [text]:
                words.append(Word(text=token, start=at, end=at + step, measured=False))
                at += step
            out.append(Line(words=tuple(words), index=j, text=text))
        k = end
    return out


def start_on_the_voice(
    lines: Sequence[Line],
    levels: Sequence[float],
    *,
    frame_s: float = _LEVEL_FRAME_S,
    min_pause_s: float = MIN_PAUSE_S,
    quiet_db: float = QUIET_DB,
) -> list[Line]:
    """``lines``, each first word that was stretched back over a pause cut to its voice.

    A line's first word that starts where the word before it ends and spans
    ``min_pause_s`` or more of quiet starts where the voice comes back after the last
    such quiet. A word after which the voice does not come back is left alone (it was
    sung before the quiet, or its place is a guess). A return in the word's last
    :data:`MIN_FILL_WORD_S` is taken for the next word's attack, and does not count; an
    earlier one does, even if it was a breath: levels cannot tell. A word that
    carries glyph times is left alone too. Ends never move.

    Args:
        lines: The timed lines, in order.
        levels: The voice's level per frame of ``frame_s``, in dB relative to its loud
            level (:func:`muvid.lyricvid.glyph_align.levels_db`).
        frame_s: Seconds per level.
        min_pause_s: The shortest quiet that counts as a pause.
        quiet_db: A frame under this level is quiet.

    >>> w = lambda t, a, b: Word(text=t, start=a, end=b)
    >>> lines = [Line(words=(w('one', 0.0, 1.0),)), Line(words=(w('two', 1.0, 3.0),))]
    >>> sung = [0.0] * 10 + [-60.0] * 15 + [0.0] * 5  # quiet from 1.0 s to 2.5 s
    >>> [x.start for x in start_on_the_voice(lines, sung, frame_s=0.1)]
    [0.0, 2.5]
    """
    #: ``(first frame, frame after the last)`` of each stretch of voice
    voice: list[tuple[int, int]] = []
    shortest = MIN_VOICE_S - frame_s / 2
    for loud, run in groupby(range(len(levels)), key=lambda k: levels[k] >= quiet_db):
        if loud:
            frames = list(run)
            came, went = frames[0], frames[-1] + 1
            if voice and (came - voice[-1][1]) * frame_s < shortest:
                came = voice.pop()[0]
            voice.append((came, went))
    voice = [(came, went) for came, went in voice if (went - came) * frame_s >= shortest]

    def voice_back(start: float, end: float) -> float | None:
        a = max(round(start / frame_s), 0)
        latest = round((end - MIN_FILL_WORD_S) / frame_s)
        back, silent_from = None, a
        for came, went in voice:
            if went <= a:
                continue
            if came > latest:
                break
            if (came - silent_from) * frame_s >= min_pause_s - frame_s / 2:
                back = came * frame_s
            silent_from = went
        return back

    out: list[Line] = []
    for line in lines:
        first = line.words[0] if line.words else None
        if out and out[-1].words and first is not None and not first.glyphs:
            at_previous = abs(first.start - out[-1].words[-1].end) <= _AT_S
            back = voice_back(first.start, first.end) if at_previous else None
            if back is not None:
                first = replace(first, start=back)
                line = replace(line, words=(first, *line.words[1:]))
        out.append(line)
    return out


def _voice_levels(audio: Path) -> Sequence[float]:
    """:func:`levels_db` of ``audio``; empty when there is no file (a custom ``align_pass``
    need not have one) or it cannot be decoded: an alignment is worth more than this."""
    import warnings

    import numpy as np

    from muvid.lyricvid.glyph_align import levels_db
    from muvid.visualize.ffmpeg import FfmpegError, decode_pcm

    if not audio.exists():
        return ()
    try:
        pcm = decode_pcm(audio, sample_rate=SEGMENT_RATE)
    except FfmpegError as error:
        warnings.warn(
            f"the pauses before lines were not looked for: {error}", stacklevel=3
        )
        return ()
    if not pcm:
        warnings.warn(
            f"the pauses before lines were not looked for: no sound read from {audio.name}",
            stacklevel=3,
        )
        return ()
    y = np.frombuffer(pcm[: len(pcm) // 4 * 4], dtype="<f4")
    return levels_db(y, SEGMENT_RATE, frame_s=_LEVEL_FRAME_S).tolist()


def align_anchored(
    audio: Path | str,
    *,
    lyrics: Path | str,
    aligner: str | None = None,
    align_pass: AlignPass = default_pass,
    min_measured: float = MIN_MEASURED,
    pad_s: float = PAD_S,
    slide_s: float = SLIDE_S,
    max_slide_s: float = MAX_SLIDE_S,
    duration: float | None = None,
    workdir: Path | str | None = None,
    transcribe_once: bool | None = None,
    min_pause_s: float | None = MIN_PAUSE_S,
    on_progress: Callable[[dict], None] | None = None,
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
        max_slide_s: How far the start may slide for one line before that line
            is given up on and filled from its neighbours.
        duration: The song's length in seconds (default: measured with ffprobe).
        workdir: Where the passes' files go (default: a temporary directory).
        transcribe_once: With the default pass and a faster-whisper aligner, transcribe
            the whole song once and let each pass re-run only the matcher on the words
            after its ``t0`` (:func:`transcript_pass`). Faster (66 s against about
            5 min on one 155 s song) but measured WORSE: 213 of 251 words measured
            against 234 per pass, because a transcription started at ``t0`` hears
            the tail afresh. Default off; ``None`` reads the environment variable
            ``MUVID_ANCHORED_TRANSCRIBE_ONCE`` (``1`` turns it on). A custom
            ``align_pass`` is never replaced.
        min_pause_s: The shortest quiet a line's first word is taken off
            (:func:`start_on_the_voice`); ``None`` leaves the passes' starts as they are.
        on_progress: Called after every pass with ``{"pass": n, "lines_done": k,
            "lines_total": N, "t0": seconds}`` (``lines_done`` counts lines placed or
            given up on), and once more at the end with ``lines_done == lines_total``.
            An exception it raises stops the alignment.

    Returns:
        A :class:`~muvid.lyricvid.timed_text.TimedText` holding EVERY lyric line,
        on the song's clock, ``source`` ``"anchored:<the last pass's source>"``. A
        line's first word that was stretched back over the pause before it starts where
        the voice comes back (:func:`start_on_the_voice`).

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
    from muvid.lyrics import parse_lyrics_md, unbracket

    if aligner is not None and aligner.partition(":")[0] == "anchored":
        raise ValueError(
            "anchored alignment cannot wrap itself; name the inner aligner"
        )
    audio, lyrics = Path(audio), Path(lyrics)
    doc = parse_lyrics_md(lyrics.read_text(encoding="utf-8"), bracketed="keep")
    wanted = [(ln.section_label or "*", ln.text) for ln in doc.lines]
    if not wanted:
        raise ValueError(f"no lyric lines found in {lyrics}")
    if duration is None:
        from muvid.visualize.ffmpeg import media_duration

        duration = media_duration(audio)
    if transcribe_once is None:
        transcribe_once = os.environ.get("MUVID_ANCHORED_TRANSCRIBE_ONCE", "0") == "1"
    if align_pass is default_pass and transcribe_once and _inner_is_whisper(aligner):
        from muvid.align import _lacing_token_match, transcribe_words

        if aligner == "token-match":
            _lacing_token_match()  # before a transcription it would waste
        align_pass = transcript_pass(transcribe_words(audio), duration=duration)
    wd = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="muvid-anchored-"))
    wd.mkdir(parents=True, exist_ok=True)

    placed: list[Line | None] = []  # None: given up on, filled from neighbours

    def keep_as_given(got: list[Line], first: int, t0: float) -> None:
        """Out of passes: the rest as this pass returned it (missing ones: None)."""
        for k in range(first, len(wanted) - i):
            line = got[k] if k < len(got) else None
            placed.append(
                None
                if line is None
                else _on_song_clock(line, t0, index=i + k, text=wanted[i + k][1])
            )

    def tick(done: int) -> None:
        if on_progress is not None:
            on_progress(
                {
                    "pass": n_pass,
                    "lines_done": done,
                    "lines_total": len(wanted),
                    "t0": t0,
                }
            )

    t0, i, n_pass, inner = 0.0, 0, 0, "unknown"
    anchor: float | None = None  # where the search for line i began
    while i < len(wanted):
        lyr = wd / f"pass{n_pass:03d}.txt"
        lyr.write_text(
            "\n".join(unbracket(text) for _, text in wanted[i:]) + "\n",
            encoding="utf-8",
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
        if n_pass >= MAX_PASSES:
            keep_as_given(got, kept, t0)
            break
        if kept:
            i += kept
            t0 = max(0.0, placed[-1].end - pad_s)
            anchor = None
            tick(i)
            continue
        anchor = t0 if anchor is None else anchor
        t0 += slide_s  # junk before the next line: slide on, retry the same line
        if t0 - anchor > max_slide_s or t0 >= duration - slide_s:
            placed.append(None)  # line i cannot be placed: go on without it
            i, t0, anchor = i + 1, anchor, None
            tick(i)
        else:
            tick(i)

    tick(len(wanted))
    lines = _fill_unplaced(placed, wanted, duration=duration)
    if min_pause_s is not None:
        lines = start_on_the_voice(
            lines, _voice_levels(audio), min_pause_s=min_pause_s
        )
    sections: list[Section] = []
    for line, (label, _) in zip(lines, wanted):
        if sections and sections[-1].label == label:
            sections[-1] = Section(label=label, lines=(*sections[-1].lines, line))
        else:
            sections.append(Section(label=label, lines=(line,)))
    return TimedText(
        sections=tuple(sections), duration=duration, source=f"anchored:{inner}"
    )
