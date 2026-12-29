"""Time the words of any recorded song: hear it, reconcile with the written lyrics, place on the voice.

Written lyrics are often not exactly what is sung: a line comes back once more, a word is
changed, an ad-lib is not written down. And a transcription of singing mishears words. So
neither is the truth here (:func:`align_sung`):

1. **Hear.** The voice (best a separated vocal stem) is cut where it pauses and each
   piece is transcribed on its own (:func:`hear`), so a piece the recogniser loses or
   loops on does not take the rest of the song with it.
2. **Reconcile** (:func:`reconcile`). The written and the heard words are aligned as two
   sequences. Where they differ, **the written word wins** unless the sound itself clearly
   fits the heard one better, measured by the letter model of step 3 and
   :data:`WRITTEN_MARGIN`. A repeated or added line is kept by the same rule, and a written
   word nobody heard stays, marked for review. With no written lyrics, the heard words are
   the lyrics.
3. **Place.** The reconciled words are forced onto the voice, all at once, by a letter-level
   speech model (CTC forced alignment, :func:`ctc_align`), which may pass over sounds
   between lines that no word covers. A word that follows a pause starts where the voice
   does.

A time is never invented silently: a word is ``measured`` only when the letter model is
sure enough of it (:data:`MIN_CONFIDENCE`) or the transcription puts the same word at the
same place (:data:`AGREE_S`). The others carry their best estimate with ``measured=False``,
for a person to check.

Every model runs locally. The two are seams: ``hear`` (faster-whisper) and ``letters``
(:data:`LETTER_MODELS`, by language). In a language with no letter model the words take the
transcription's times and the written word always wins.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
import warnings
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Any

from muvid.lyricvid.timed_text import (
    _LYRIC_TOKEN_RE,
    Line,
    Section,
    TimedText,
    Word,
)

__all__ = [
    "align_sung",
    "hear",
    "Heard",
    "Hearing",
    "reconcile",
    "SungLine",
    "SungWord",
    "ctc_align",
    "Placed",
    "LetterModel",
    "LETTER_MODELS",
    "letter_model",
    "voice_pieces",
    "lines_from_heard",
    "WRITTEN_MARGIN",
    "SWAP_CONFIDENCE",
    "ADDED_CONFIDENCE",
    "ADDED_WORDS",
    "MIN_CONFIDENCE",
    "AGREE_S",
]

SAMPLE_RATE = 16000
_LEVEL_FRAME_S = 0.01

# --- what each mistake costs (one place, see the module docstring) -------------------

#: How much better (log-likelihood, nats) the sound must fit the heard words than the
#: written ones before the written ones give way. A wrong swap puts a misheard word on the
#: screen in place of the right one, which is worse than leaving a small change unsung, so
#: this is well above zero. On twelve sung songs the real changes scored 14 and up, the
#: mishearings under 13, except where the transcription itself was unsure: it must also be
#: this sure (0 to 1, the mean of its words).
WRITTEN_MARGIN, SWAP_CONFIDENCE = 13.0, 0.5
#: Words heard where none are written (a line sung once more, an ad-lib) are put in when the
#: transcription is this sure of them (0 to 1, their mean) and there are at least this many.
#: Leaving a sung line out leaves the singer with no words, and the letter model scores real
#: ones (held, shouted, hummed) too low to be asked. Fewer words, where a stray one only
#: distracts, must also fit the sound better than nothing.
ADDED_CONFIDENCE, ADDED_WORDS = 0.8, 3
#: A heard run may replace at most this many more written words than it has itself: past
#: that the transcription skipped a stretch, which says nothing about what was sung.
MAX_SKIPPED_WORDS = 2
#: The letter model's own confidence (0 to 1) from which a word counts as measured.
MIN_CONFIDENCE = 0.2
#: ... or the transcription has the word starting or ending within this of its place.
AGREE_S = 0.4

# --- placing -------------------------------------------------------------------------

#: What a frame of sound outside the words costs between lines (nats under its best letter).
#: Lower, and the aligner calls sung words noise; higher, and an ad-lib stretches its
#: neighbours.
OUTSIDE_COST = 3.0
#: A word the transcription is sure of (:data:`SWAP_CONFIDENCE`) is placed near where it was
#: heard: a frame of a letter further than this (seconds) from it costs this much (nats).
NEAR_S, FAR_COST = 0.5, 5.0
#: A letter model answers a little after the sound begins: a word that does not follow a
#: pause starts this much before its first letter.
LEAD_S = 0.1
#: A word starts where the voice came back when that is at most this long before its first
#: letter (a held first consonant or vowel).
ONSET_REACH_S = 0.6
#: The shortest quiet that counts as a pause of the voice, and the longest dip in it a held
#: word may carry on over.
PAUSE_S, DIP_S = 0.3, 0.15
#: A frame is quiet this far under the voice's own loud level (as in ``anchored``).
QUIET_DB = -35.0
#: The longest a word is held after its last letter.
MAX_HOLD_S = 6.0
MIN_WORD_S = 0.04

# --- hearing -------------------------------------------------------------------------

#: faster-whisper model that hears the words (env ``MUVID_SUNG_MODEL_SIZE``).
HEAR_MODEL_SIZE = os.environ.get("MUVID_SUNG_MODEL_SIZE") or "large-v3-turbo"
#: A piece is between these long (seconds), cut at the longest pause that allows it.
PIECE_S = (12.0, 28.0)
#: Kept either side of a piece.
PIECE_PAD_S = 0.2
#: Levels under this are all silence (the quietest moment is then the first of them).
_FLOOR_DB = -60.0
_BATCH = 4


@dataclass(frozen=True, slots=True)
class Heard:
    """One word of the transcription."""

    text: str
    start: float
    end: float
    confidence: float = 1.0


@dataclass(frozen=True, slots=True)
class Hearing:
    """What was heard, and in which language (an ISO code, e.g. ``"en"``)."""

    words: tuple[Heard, ...]
    language: str = "en"


def voice_pieces(
    levels: Sequence[float],
    *,
    frame_s: float = _LEVEL_FRAME_S,
    shortest_s: float = PIECE_S[0],
    longest_s: float = PIECE_S[1],
) -> list[tuple[float, float]]:
    """Cut a song at its pauses: ``(start, end)`` seconds, the silence between left out.

    A piece longer than ``longest_s`` is cut at the quietest moment (:data:`PAUSE_S` long)
    between ``shortest_s`` and ``longest_s`` after its start.

    Args:
        levels: The voice's level per frame of ``frame_s``, in dB under its loud level.

    >>> levels = [0] * 20 + [-60] * 5 + [0] * 10 + [-60] * 30 + [0] * 8
    >>> voice_pieces(levels, frame_s=1.0, shortest_s=15, longest_s=28)
    [(0.0, 20.0), (25.0, 35.0), (65.0, 73.0)]
    """
    import numpy as np

    levels = np.maximum(np.asarray(levels, dtype=float), _FLOOR_DB)
    sung = np.flatnonzero(levels >= QUIET_DB)
    if not len(sung):
        return []
    pause = max(1, round(PAUSE_S / frame_s))
    loudness = np.convolve(levels, np.ones(pause) / pause, "same")
    shortest, longest = round(shortest_s / frame_s), round(longest_s / frame_s)
    out, last = [], int(sung[-1]) + 1
    at: int | None = int(sung[0])
    while at is not None:
        cut = last
        if last - at > longest:
            cut = at + shortest + int(np.argmin(loudness[at + shortest : at + longest]))
        inside = sung[(sung >= at) & (sung < cut)]
        out.append((at * frame_s, (int(inside[-1]) + 1) * frame_s))
        after = sung[sung >= cut]
        at = int(after[0]) if len(after) else None
    return out


def hear(
    pcm,
    pieces: Sequence[tuple[float, float]],
    *,
    language: str | None = None,
    model_size: str = HEAR_MODEL_SIZE,
) -> Hearing:
    """Transcribe ``pieces`` (seconds, in order) of 16 kHz mono samples, each on its own,
    with faster-whisper (local, free).

    The written lyrics are not shown to it: prompted with them, it wrote lines over
    stretches where they were not sung and skipped a sung minute of one song.
    """
    from muvid.align import _whisper_model

    # raises, naming the install, without the package
    model = _whisper_model(model_size)
    from faster_whisper import BatchedInferencePipeline

    if not pieces:
        return Hearing((), language or "en")
    if language is None:
        import numpy as np

        sung = np.concatenate(
            [pcm[int(a * SAMPLE_RATE) : int(b * SAMPLE_RATE)] for a, b in pieces]
        )
        language, *_ = model.detect_language(sung, language_detection_segments=4)
    segments, _info = BatchedInferencePipeline(model).transcribe(
        pcm,
        word_timestamps=True,
        language=language,
        batch_size=_BATCH,
        vad_filter=False,
        clip_timestamps=_padded(pieces, duration=len(pcm) / SAMPLE_RATE),
    )
    words = tuple(
        Heard(w.word.strip(), float(w.start), float(w.end), float(w.probability))
        for s in segments
        for w in s.words or ()
        if w.word.strip()
    )
    return Hearing(words, language)


def _whole(heard: Sequence[Heard]) -> tuple[Heard, ...]:
    """The words with the parts of a hyphenated one, which come apart, put together.

    >>> [h.text for h in _whole([Heard('merry', 0, 1), Heard('-go', 1, 2), Heard('on', 2, 3)])]
    ['merry-go', 'on']
    """
    out: list[Heard] = []
    for h in heard:
        if out and h.text[:1] == "-" and _plain(h.text):
            a = out[-1]
            sure = min(a.confidence, h.confidence)
            out[-1] = Heard(a.text + h.text, a.start, h.end, sure)
        else:
            out.append(h)
    return tuple(out)


def _padded(pieces, *, duration: float) -> list[dict[str, float]]:
    """The pieces with a little more on either side, never into one another (the
    transcriber refuses pieces that add up to more than the song).

    >>> _padded([(0.1, 5.0), (5.1, 9.0)], duration=9.1)
    [{'start': 0.0, 'end': 5.05}, {'start': 5.05, 'end': 9.1}]
    """
    out = []
    for k, (a, b) in enumerate(pieces):
        lo = (pieces[k - 1][1] + a) / 2 if k else 0.0
        hi = (b + pieces[k + 1][0]) / 2 if k + 1 < len(pieces) else duration
        out.append({"start": max(lo, a - PIECE_PAD_S), "end": min(hi, b + PIECE_PAD_S)})
    return out


# --- the letter model ----------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class LetterModel:
    """A CTC model that says, per frame, which letter is being sung.

    ``log_probs(pcm)`` gives ``frames x tokens`` log-probabilities for 16 kHz mono samples;
    ``tokens`` maps each letter to its column; ``blank`` is CTC's "nothing new" column and
    ``space`` the word separator's (or None).
    """

    log_probs: Callable[[Any], Any]
    tokens: dict[str, int]
    blank: int = 0
    space: int | None = None
    frame_s: float = 0.02

    def spell(self, word: str) -> list[int]:
        """The columns of ``word``'s letters; empty when it has none the model knows.

        >>> m = LetterModel(log_probs=None, tokens={'A': 1, 'E': 2, 'M': 3, "'": 4})
        >>> m.spell('même'), m.spell("’am"), m.spell('42')
        ([3, 2, 3, 2], [1, 3], [])
        """
        word = _SAID.get(_plain(word), word)
        plain = unicodedata.normalize("NFKD", word.replace("’", "'")).upper()
        return [self.tokens[c] for c in plain.strip("'") if c in self.tokens]


#: Letter models by language: ``(Hugging Face repo, revision, file)`` of an ONNX export of a
#: wav2vec2 CTC model with its ``vocab.json``. Permissive licences only (the English one is
#: Apache-2.0); a language without a row takes the transcription's times.
LETTER_MODELS: dict[str, tuple[str, str, str]] = {
    "en": ("Xenova/wav2vec2-base-960h", "a19f851", "onnx/model_quantized.onnx"),
}
#: The model reads windows this long and keeps their middle (seconds).
_WINDOW_S, _KEEP_S = 30, 26


@lru_cache(maxsize=2)
def letter_model(language: str) -> LetterModel | None:
    """The letter model for ``language`` (downloaded once, about 95 MB), or None."""
    if language not in LETTER_MODELS:
        return None
    import numpy as np
    import onnxruntime as ort
    from huggingface_hub import hf_hub_download

    repo, revision, file = LETTER_MODELS[language]
    vocab = json.loads(
        Path(hf_hub_download(repo, "vocab.json", revision=revision)).read_text("utf-8")
    )
    options = ort.SessionOptions()
    options.intra_op_num_threads = int(os.environ.get("MUVID_SUNG_THREADS") or 4)
    session = ort.InferenceSession(
        hf_hub_download(repo, file, revision=revision),
        options,
        providers=["CPUExecutionProvider"],
    )
    name, hop = session.get_inputs()[0].name, 320

    def log_probs(pcm):
        x = np.asarray(pcm, dtype="float32")
        frames = len(x) // hop
        x = (x - x.mean()) / (x.std() + 1e-7)
        keep, side = _KEEP_S * SAMPLE_RATE, (_WINDOW_S - _KEEP_S) // 2 * SAMPLE_RATE
        x = np.concatenate([np.zeros(side, "f4"), x, np.zeros(side + keep, "f4")])
        rows = []
        for at in range(0, frames * hop, keep):
            window = x[None, at : at + _WINDOW_S * SAMPLE_RATE]
            out = session.run(None, {name: window})[0][0]
            rows.append(out[side // hop : (side + keep) // hop])
        out = np.concatenate(rows)[:frames]
        return out - np.logaddexp.reduce(out, axis=1, keepdims=True)

    return LetterModel(
        log_probs=log_probs,
        tokens={c: k for c, k in vocab.items() if len(c) == 1 and c != "|"},
        blank=vocab["<pad>"],
        space=vocab.get("|"),
    )


@dataclass(frozen=True, slots=True)
class Placed:
    """Where a word's letters were found: frames ``[start, end)`` and how sure (0 to 1)."""

    start: int
    end: int
    confidence: float


def ctc_align(
    log_probs,
    words: Sequence[Sequence[int]],
    line_of: Sequence[int],
    *,
    blank: int = 0,
    space: int | None = None,
    letters: Sequence[int] | None = None,
    outside_cost: float = OUTSIDE_COST,
    near: Sequence[tuple[float, float] | None] | None = None,
) -> tuple[list[Placed | None], float]:
    """Force ``words`` (each a list of token columns) onto the frames, in order.

    The best CTC path through every letter of every word. Between two lines, before the
    first and after the last, the path may also pass over sounds that are no word of ours,
    at ``outside_cost`` a frame. ``near`` gives, for the words it is known for, the frames
    a word's letters belong in; outside them each costs :data:`FAR_COST` more.

    Returns:
        A :class:`Placed` per word (None for a word with no letters), and the path's
        log-likelihood (``-inf`` when the words do not fit in the frames).

    >>> import numpy as np
    >>> p = np.full((8, 3), .05); p[:, 0] = .9          # blank, 'a', 'b'
    >>> p[2] = .05, .9, .05
    >>> p[5] = .05, .05, .9
    >>> got, score = ctc_align(np.log(p), [[1], [], [2]], [0, 0, 1])
    >>> [g and (g.start, g.end, round(g.confidence, 2)) for g in got]
    [(2, 3, 0.9), None, (5, 6, 0.9)]
    """
    import numpy as np

    log_probs = np.asarray(log_probs, dtype="float32")
    spelt = [k for k, w in enumerate(words) if w]
    frames = len(log_probs)
    nowhere: list[Placed | None] = [None] * len(words)
    if not spelt or not frames:
        return nowhere, float("-inf") if spelt else 0.0

    if letters is None:
        letters = [k for k in range(log_probs.shape[1]) if k not in (blank, space)]
    quiet = log_probs[:, blank]
    between = quiet if space is None else np.maximum(quiet, log_probs[:, space])
    outside = np.maximum(
        between, log_probs[:, list(letters)].max(axis=1) - outside_cost
    )
    table = np.column_stack([log_probs, quiet, between, outside])
    in_word, between_words, between_lines = range(log_probs.shape[1], table.shape[1])

    # states: a gap, then a letter and a gap in turn; `column` is what each one emits
    column, owner = [between_lines], [-1]
    for k, following in zip(spelt, [*spelt[1:], None]):
        new_line = following is None or line_of[following] != line_of[k]
        for token in words[k]:
            column += [token, in_word]
            owner += [k, -1]
        column[-1] = between_lines if new_line else between_words
    column, owner = np.array(column), np.array(owner)
    # a letter may follow the letter before it with no gap, unless it is the same one
    lo, hi = np.full(len(column), -np.inf), np.full(len(column), np.inf)
    for k, span in enumerate(near or ()):
        if span is not None:
            lo[owner == k], hi[owner == k] = span
    may_skip = np.zeros(len(column), bool)
    may_skip[3::2] = column[3::2] != column[1:-2:2]

    never = -1e18
    best = np.full(len(column), never)
    best[:2] = table[0, column[:2]]
    came = np.zeros((frames, len(column)), np.int8)
    one, two = np.full(len(column), never), np.full(len(column), never)
    for t in range(1, frames):
        one[1:] = best[:-1]
        two[2:] = np.where(may_skip[2:], best[:-2], never)
        top = np.maximum(best, np.maximum(one, two))
        came[t] = np.where(top == best, 0, np.where(top == one, 1, 2))
        best = top + table[t, column] - FAR_COST * ((t < lo) | (t >= hi))
    at = len(best) - 1 if best[-1] >= best[-2] else len(best) - 2
    total = float(best[at])
    if total < never / 2:
        return nowhere, float("-inf")

    spans: dict[int, list[int]] = {}
    peaks: dict[int, dict[int, float]] = {}
    for t in range(frames - 1, -1, -1):
        k = int(owner[at])
        if k >= 0:
            spans.setdefault(k, [t, t + 1])[0] = t
            letter = peaks.setdefault(k, {})
            letter[at] = max(letter.get(at, never), float(table[t, column[at]]))
        at -= int(came[t, at])
    placed = list(nowhere)
    for k, (start, end) in spans.items():
        sure = sum(peaks[k].values()) / len(peaks[k])
        placed[k] = Placed(start, end, float(np.exp(sure)))
    return placed, total


# --- reconciling ---------------------------------------------------------------------


@dataclass(slots=True)
class SungWord:
    """A word of the reconciled lyric: where it is in the written and in the heard words."""

    text: str
    written: int | None = None
    heard: int | None = None


@dataclass(slots=True)
class SungLine:
    """A line of the reconciled lyric; ``changed`` when it is not the written line."""

    words: list[SungWord] = field(default_factory=list)
    text: str = ""
    label: str = "*"
    changed: bool = False


def _plain(word: str) -> str:
    """The word as it is compared: letters and digits only, lower case, no accents."""
    word = unicodedata.normalize("NFKD", word).lower()
    return "".join(c for c in word if c.isalnum())


#: Words not written as they are said.
_SAID = {"mr": "mister", "mrs": "missus", "dr": "doctor"}


def _sound(words: Sequence[str]) -> str:
    """Roughly what the words sound like in English, vowels left out: two spellings of one
    sound, or words a vowel apart, are not told apart by a transcription.

    >>> _sound(['Knight']) == _sound(['night']), _sound(['know']) == _sound(['no'])
    (True, True)
    >>> _sound(["we'll"]) == _sound(['we']), _sound(['going', 'to']) == _sound(['gonna'])
    (False, False)
    """
    out = []
    for word in map(_plain, words):
        word = _SAID.get(word, word)
        for spelt, said in _SPELT:
            word = re.sub(spelt, said, word)
        out.append(
            re.sub(r"(.)\1+", r"\1", word[:1] + re.sub("[aeiouy]", "", word[1:]))
        )
    return "".join(re.sub("^[aeiouy]+", "", w) for w in out)


_SPELT = [
    ("^kn", "n"), ("^wr", "r"), ("^wh", "w"), ("ght", "t"), ("ph", "f"), ("mb$", "m"),
    ("que", "k"), ("ck|c(?![eiyh])|q", "k"), ("c(?=[eiy])", "s"), ("x", "ks"),
    ("(?<=[aeiou])[wh]", ""),
]  # fmt: skip


def _bare(word: str) -> str:
    """A heard word without the punctuation around it."""
    return word.strip('()[]{}.,;:?!"“”…-–— ')


def _mean(values) -> float:
    values = list(values)
    return sum(values) / len(values)


def _match_score(a: str, b: str) -> float:
    if a == b:
        return 2.0
    return 0.5 if SequenceMatcher(None, a, b).ratio() >= 0.6 else -1.5


def _pair(a: Sequence[str], b: Sequence[str]) -> list[tuple[int | None, int | None]]:
    """Needleman-Wunsch: the two sequences side by side, a gap costing 1.

    Of equally good pairings, the one that matches earliest: a line sung twice is the
    written line, then once more.

    >>> _pair(['keep', 'on'], ['keep', 'on', 'keep', 'on'])
    [(0, 0), (1, 1), (None, 2), (None, 3)]
    """
    # reversed, so that the walk back from the end is a walk from the start
    a, b = a[::-1], b[::-1]
    known: dict[tuple[str, str], float] = {}
    above = [-float(j) for j in range(len(b) + 1)]
    came = [bytearray([2] * (len(b) + 1))]
    for i, x in enumerate(a, 1):
        row, steps = [-float(i)], bytearray([1])
        for j, y in enumerate(b, 1):
            if (x, y) not in known:
                known[x, y] = _match_score(x, y)
            options = (above[j - 1] + known[x, y], above[j] - 1, row[j - 1] - 1)
            row.append(max(options))
            steps.append(options.index(row[-1]))
        came.append(steps)
        above = row
    i, j, out = len(a), len(b), []
    while i or j:
        step = came[i][j]
        i, j = i - (step != 2), j - (step != 1)
        out.append(
            (
                None if step == 2 else len(a) - 1 - i,
                None if step == 1 else len(b) - 1 - j,
            )
        )
    return out


#: ``(heard words, written words, left, right) -> nats``: how much better the sound between
#: the heard words ``left`` and ``right`` (their indices, None at an end of the song; both
#: included) fits the heard words than the written ones.
Gain = Callable[[list[str], list[str], "int | None", "int | None"], float]


def _slid(pairs, ours: Sequence[str], theirs: Sequence[str], ends: set[int]):
    """Move a run of words only ``theirs`` has to the end of a written line, where the words
    around it allow it: of "the lamp burns" heard twice, the second is the added one, and not
    "lamp burns the" in the middle of the first.

    >>> a, b = 'the lamp burns'.split(), 'the lamp burns the lamp burns'.split()
    >>> _slid([(0, 0), (None, 1), (None, 2), (None, 3), (1, 4), (2, 5)], a, b, {2})
    [(0, 0), (1, 1), (2, 2), (None, 3), (None, 4), (None, 5)]
    """
    out, k = list(pairs), 0
    while k < len(out):
        end = k
        while end < len(out) and out[end][0] is None:
            end += 1
        size = end - k
        if not size or k == 0 or out[k - 1][0] in ends:
            k = max(end, k + 1)
            continue
        moved = list(out)
        for at in range(k, len(out) - size):
            i, j = moved[at + size]
            if i is None or j is None or ours[i] != theirs[moved[at][1]]:
                break
            heard = [pair[1] for pair in moved[at : at + size + 1]]
            moved[at : at + size + 1] = [(i, heard[0]), *((None, j) for j in heard[1:])]
            if i in ends:
                out, end = moved, at + 1 + size
                break
        k = end
    return out


def reconcile(
    lines: Sequence[tuple[str, str]],
    heard: Sequence[Heard],
    *,
    gain: Gain | None = None,
    margin: float = WRITTEN_MARGIN,
) -> list[SungLine]:
    """The words that were sung, from the written ``lines`` and the ``heard`` words.

    Both are aligned as sequences. Between two words they agree on, the written words stay
    unless ``gain`` of the heard ones is over ``margin``, the transcription is not guessing
    (:data:`SWAP_CONFIDENCE`) and they sound different (:func:`_sound`); with no ``gain`` (no way to ask the sound) they always stay. Heard
    words where none are written, also before or after written ones that stay, are put in
    as :data:`ADDED_CONFIDENCE` says, in the words of the written line they nearly are
    (the same margin decides). Words in brackets (backing vocals) are never given up:
    the transcription follows the lead. Written words with nothing heard in their place
    stay too.

    Args:
        lines: ``(section label, text)`` of each written line.
        heard: The transcription.
        gain: See :data:`Gain`.
        margin: How much better the heard words must fit to replace written ones.

    >>> said = [Heard(w, k, k + 1) for k, w in enumerate('so lift it now lift it now'.split())]
    >>> written = [('v', 'So, lift that now')]
    >>> [x.text for x in reconcile(written, said, gain=lambda h, w, a, b: 0)]
    ['So, lift that now', 'Lift that now']
    >>> [x.text for x in reconcile(written, said, gain=lambda h, w, a, b: 99)]
    ['So, lift it now', 'Lift that now']
    """
    tokens = [
        (
            k,
            m.start(),
            m.end(),
            text.count("(", 0, m.start()) > text.count(")", 0, m.start()),
        )
        for k, (_, text) in enumerate(lines)
        for m in _LYRIC_TOKEN_RE.finditer(text)
    ]
    shown = [lines[k][1][a:b] for k, a, b, _ in tokens]
    said = [j for j, h in enumerate(heard) if _plain(h.text)]
    ours_plain = [_plain(t) for t in shown]
    theirs_plain = [_plain(heard[j].text) for j in said]
    ends = {
        i
        for i, t in enumerate(tokens)
        if i + 1 == len(tokens) or tokens[i + 1][0] != t[0]
    }
    pairs = _slid(_pair(ours_plain, theirs_plain), ours_plain, theirs_plain, ends)

    heard_for: dict[int, int] = {}  # written token -> heard word
    gone: set[int] = set()  # written tokens given up
    # after this written token (-1: before the first), these heard words
    added: dict[int, list[int]] = {}
    retold: dict[int, str] = {}  # heard word -> how the written lyrics have it
    agreed = [
        n
        for n, (i, j) in enumerate(pairs)
        if i is not None and j is not None and ours_plain[i] == theirs_plain[j]
    ]
    before = -1
    for n in [*agreed, len(pairs)]:
        block = pairs[before + 1 : n]
        ours = [i for i, _ in block if i is not None]
        theirs = [said[j] for _, j in block if j is not None]
        after = pairs[before][0] if before >= 0 else -1
        left = said[pairs[before][1]] if before >= 0 else None
        right = said[pairs[n][1]] if n < len(pairs) else None
        written = [shown[i] for i in ours]

        def fits(words: list[str]) -> float:
            return gain(words, written, left, right)

        def told(run: list[int]) -> list[str]:
            return [_bare(heard[j].text) for j in run]

        # the best that keeps the written words: its gain, what it adds
        kept, extra = 0.0, {}
        if gain is not None and len(theirs) > len(ours):
            many = len(theirs) - len(ours)
            options = [(after, theirs[:many], True)]
            if ours:
                options.append((ours[-1], theirs[-many:], False))
            for at, run, first in options:
                if _mean(heard[j].confidence for j in run) < ADDED_CONFIDENCE:
                    continue
                value = fits(
                    [*told(run), *written] if first else [*written, *told(run)]
                )
                if (len(run) >= ADDED_WORDS or value > 0) and (
                    not extra or value > kept
                ):
                    kept, extra = value, {at: run}
        if (
            ours
            and theirs
            and gain is not None
            and len(ours) <= len(theirs) + MAX_SKIPPED_WORDS
            and not any(tokens[i][3] for i in ours)
            and _mean(heard[j].confidence for j in theirs) >= SWAP_CONFIDENCE
            and _sound(written) != _sound(told(theirs))
            and fits(told(theirs)) - kept > margin
        ):
            gone.update(ours)
            added[ours[-1]] = theirs
        else:
            added.update(extra)
            for run in extra.values():
                again = _as_written(told(run), shown)
                if again and fits(told(run)) - fits(again) <= margin:
                    retold.update(zip(run, again))
            used = {j for run in extra.values() for j in run}
            heard_for.update(
                (i, said[j])
                for i, j in block
                if i is not None and j is not None and said[j] not in used
            )
        if n < len(pairs):
            heard_for[pairs[n][0]] = said[pairs[n][1]]
        before = n
    return _lines_with(
        lines, tokens, heard, heard_for=heard_for, gone=gone, added=added, retold=retold
    )


def _as_written(run: Sequence[str], shown: Sequence[str]) -> list[str] | None:
    """The written words that ``run``, a phrase heard once more, nearly is.

    >>> _as_written("row row it never sleeps".split(), "Lo lo it never sleeps now".split())
    ['Lo', 'lo', 'it', 'never', 'sleeps']
    >>> _as_written('something else was sung'.split(), 'Lo lo it never sleeps'.split())
    """
    size, plain = len(run), [_plain(w) for w in run]
    if size < ADDED_WORDS:
        return None
    at = range(len(shown) - size + 1)
    same = [sum(a == _plain(b) for a, b in zip(plain, shown[k : k + size])) for k in at]
    if not same or max(same) < 0.6 * size:
        return None
    k = same.index(max(same))
    return list(shown[k : k + size])


def _lines_with(
    lines, tokens, heard, *, heard_for, gone, added, retold
) -> list[SungLine]:
    """The written lines with some words given up and heard runs put in: inside a line where
    its own words went or go on, else as a line of their own after it."""
    known = {
        tuple(_plain(m.group()) for m in _LYRIC_TOKEN_RE.finditer(text)): text
        for _, text in lines
    }

    def from_heard(run: list[int]) -> list[SungWord]:
        return [SungWord(retold.get(j) or _bare(heard[j].text), heard=j) for j in run]

    capital = bool(lines) and lines[0][1][:1].isupper()

    def new_line(run: list[int], label: str) -> SungLine:
        words = from_heard(run)
        written = known.get(tuple(_plain(w.text) for w in words))
        if written is not None:  # a written line, sung once more
            for w, m in zip(words, _LYRIC_TOKEN_RE.finditer(written)):
                w.text = m.group()
        elif capital:
            words[0].text = words[0].text[:1].upper() + words[0].text[1:]
        text = written or " ".join(w.text for w in words)
        return SungLine(words, text, label, changed=True)

    mine: list[list[int]] = [[] for _ in lines]
    for i, (k, *_) in enumerate(tokens):
        mine[k].append(i)
    out = [new_line(added[-1], lines[0][0] if lines else "*")] if -1 in added else []
    for (label, text), own in zip(lines, mine):
        line, pieces, cursor, after = SungLine(label=label), [], 0, None
        for i in own:
            _, a, b, _ = tokens[i]
            pieces.append(text[cursor : a if i in gone else b])
            cursor = b
            if i in gone:
                line.changed = True
            else:
                line.words.append(SungWord(text[a:b], i, heard_for.get(i)))
            if i not in added:
                continue
            if i == own[-1] and i not in gone:
                after = new_line(added[i], label)
                continue
            words = from_heard(added[i])
            line.words += words
            line.changed = True
            pieces.append(" " + " ".join(w.text for w in words))
        line.text = " ".join("".join([*pieces, text[cursor:]]).split())
        out += [x for x in (line, after) if x is not None and x.words]
    return out


#: A line of heard words is broken at a pause, at the end of a sentence, before a capital or
#: after a comma once it has the first of these words, and at the second whatever happens.
_LINE_WORDS = (3, 12)
#: Capitals mark where lines start (the transcriber learned from lyrics) unless more of the
#: words than this have one (German nouns, a transcript in capitals).
_MANY_CAPITALS = 0.35


#: "I", "I'm", "I'll": a capital wherever it stands.
_I_RE = re.compile(r"\W*I\b")


def lines_from_heard(heard: Sequence[Heard], *, pause_s: float = 0.6) -> list[SungLine]:
    """Lines to sing from, when nobody wrote any: broken at pauses, capitals, punctuation.

    >>> said = "We go down, to the river and I sing Row the boat. Oh".split()
    >>> [x.text for x in lines_from_heard([Heard(w, k, k + 1) for k, w in enumerate(said)])]
    ['We go down', 'to the river and I sing', 'Row the boat', 'Oh']
    """
    spoken = [j for j, h in enumerate(heard) if _plain(h.text)]
    capitals = {
        j
        for j in spoken
        if _bare(heard[j].text)[:1].isupper() and not _I_RE.match(heard[j].text)
    }
    if len(capitals) > _MANY_CAPITALS * len(spoken):
        capitals = set()
    runs: list[list[int]] = []
    for j in spoken:
        if runs:
            run, last = runs[-1], heard[runs[-1][-1]]
            if not (
                heard[j].start - last.end >= pause_s
                or last.text[-1] in ".?!"
                or len(run) >= _LINE_WORDS[0]
                and (last.text[-1] in ",;:" or j in capitals)
                or len(run) >= _LINE_WORDS[1]
            ):
                run.append(j)
                continue
        runs.append([j])
    return [
        SungLine(
            [SungWord(_bare(heard[j].text), heard=j) for j in run],
            " ".join(heard[j].text for j in run).strip(".,;: "),
            changed=True,
        )
        for run in runs
    ]


# --- the whole of it -----------------------------------------------------------------


def _sound_gain(model: LetterModel, log_probs, heard: Sequence[Heard]) -> Gain:
    """:data:`Gain` by the letter model, over the stretch between two words both agree on."""

    def fit(words: list[str], a: int, b: int) -> float:
        spelt = [model.spell(w) for w in words]
        return ctc_align(
            log_probs[a:b],
            spelt,
            [0] * len(spelt),
            blank=model.blank,
            space=model.space,
            letters=list(model.tokens.values()),
        )[1]

    def gain(theirs, ours, left, right) -> float:
        start = heard[left].start - 0.5 if left is not None else 0.0
        end = heard[right].end + 0.5 if right is not None else float("inf")
        a = max(0, int(start / model.frame_s))
        b = int(min(len(log_probs), end / model.frame_s))
        first = [heard[left].text] if left is not None else []
        last = [heard[right].text] if right is not None else []
        new = fit([*first, *theirs, *last], a, b)
        if new == float("-inf"):  # no room for them: the sound says nothing for them
            return new
        return new - fit([*first, *ours, *last], a, b)

    return gain


def _on_the_clock(
    placed: Sequence[Placed | None], voiced, *, frame_s: float, duration: float
) -> list[tuple[float, float] | None]:
    """Letter frames as word times: a word starts where the voice came back when it follows
    a pause, else :data:`LEAD_S` before its first letter; it ends where the next word starts
    or the voice stops."""
    import numpy as np

    voiced = np.asarray(voiced, dtype=bool)
    pause, dip = round(PAUSE_S / _LEVEL_FRAME_S), round(DIP_S / _LEVEL_FRAME_S)
    silent = np.convolve(~voiced, np.ones(pause), "full")[: len(voiced)] >= pause
    back = (np.flatnonzero(voiced[1:] & silent[:-1]) + 1) * _LEVEL_FRAME_S

    starts: list[float | None] = []
    earliest, letter_before = 0.0, -1.0
    for p in placed:
        if p is None:
            starts.append(None)
            continue
        letter = p.start * frame_s
        # only the first word after a pause starts with the voice
        nearest = max(letter - ONSET_REACH_S, letter_before + frame_s)
        came = back[(back >= nearest) & (back <= letter + LEAD_S)]
        letter_before = letter
        start = float(came[-1]) if len(came) else letter - LEAD_S
        starts.append(max(start, earliest))
        earliest = starts[-1] + MIN_WORD_S
    out: list[tuple[float, float] | None] = [None] * len(placed)
    following = duration
    for k in range(len(placed) - 1, -1, -1):
        if placed[k] is None:
            continue
        letters_end = placed[k].end * frame_s
        stop = min(following, letters_end + MAX_HOLD_S)
        t = round(letters_end / _LEVEL_FRAME_S)
        while t * _LEVEL_FRAME_S < stop and voiced[t : t + dip].any():
            t += 1
        end = max(min(t * _LEVEL_FRAME_S, stop), starts[k] + MIN_WORD_S)
        out[k] = (starts[k], end)
        following = starts[k]
    return out


def _fill(
    times: Sequence[tuple[float, float] | None], *, duration: float
) -> list[tuple[float, float]]:
    """Give each run of words without a time the room between its neighbours, evenly.

    >>> _fill([(1.0, 2.0), None, None, (6.0, 7.0)], duration=9.0)
    [(1.0, 2.0), (2.0, 4.0), (4.0, 6.0), (6.0, 7.0)]
    """
    out, k = list(times), 0
    while k < len(out):
        if out[k] is not None:
            k += 1
            continue
        end = k
        while end < len(out) and out[end] is None:
            end += 1
        lo = out[k - 1][1] if k else 0.0
        hi = out[end][0] if end < len(out) else duration
        step = max((hi - lo) / (end - k), MIN_WORD_S)
        for n in range(k, end):
            out[n] = (lo + (n - k) * step, lo + (n - k + 1) * step)
        k = end
    return out


def align_sung(
    audio: Path | str,
    *,
    lyrics: Path | str | None = None,
    language: str | None = None,
    hear: Callable[..., Hearing] = hear,
    letters: Callable[[str], LetterModel | None] = letter_model,
    margin: float = WRITTEN_MARGIN,
    exact: bool = False,
    duration: float | None = None,
    on_progress: Callable[[dict], None] | None = None,
) -> TimedText:
    """Time the words sung in ``audio``, with or without written ``lyrics``.

    Args:
        audio: The recording; a separated vocal stem is much better than a full mix.
        lyrics: muvid's lyrics markdown or plain text, one sung line per line: a strong
            second opinion on *which* words these are, not on whether or when they are sung.
        language: ISO code (default: detected).
        hear: ``(pcm, pieces, language=) -> Hearing``: the transcription.
        letters: ``language -> LetterModel | None``: the model that places the words.
        margin: See :data:`WRITTEN_MARGIN`.
        exact: The lyrics are exactly what is sung (a person corrected them): time them as
            they are, changing and adding nothing.
        duration: The song's length in seconds (default: the audio's).
        on_progress: Called with ``{"stage", "fraction"}`` before each stage and at the end.

    Returns:
        A :class:`~muvid.lyricvid.timed_text.TimedText` of what is sung. A word with
        ``measured=False`` has an estimated time: check it by ear.
    """
    import numpy as np

    from muvid.lyrics import parse_lyrics_md
    from muvid.lyricvid.glyph_align import levels_db
    from muvid.visualize.ffmpeg import decode_pcm

    def tell(stage: str, fraction: float) -> None:
        if on_progress is not None:
            on_progress({"stage": stage, "fraction": fraction})

    written = None
    if lyrics is not None:
        doc = parse_lyrics_md(Path(lyrics).read_text("utf-8"), bracketed="keep")
        written = [(ln.section_label or "*", ln.text) for ln in doc.lines]
        if not written:
            raise ValueError(f"no lyric lines found in {lyrics}")
    audio = Path(audio)
    raw = decode_pcm(audio, sample_rate=SAMPLE_RATE)
    pcm = np.frombuffer(raw[: len(raw) // 4 * 4], dtype="<f4")
    if not len(pcm):
        raise ValueError(f"no sound could be read from {audio.name}")
    duration = duration or len(pcm) / SAMPLE_RATE
    levels = levels_db(pcm, SAMPLE_RATE, frame_s=_LEVEL_FRAME_S)
    voiced = levels >= QUIET_DB

    tell("listening to the words", 0.05)
    hearing = hear(pcm, voice_pieces(levels), language=language)
    heard = _whole(hearing.words)

    tell("placing the words on the voice", 0.75)
    model = letters(hearing.language)
    log_probs = None if model is None else model.log_probs(pcm)
    if model is None:
        warnings.warn(
            f"no letter model for language {hearing.language!r}: the words take the "
            "transcription's times, and the written words are not checked against the sound",
            stacklevel=2,
        )
    if written is None:
        lines = lines_from_heard(heard)
    else:
        asked = model is not None and not exact
        gain = _sound_gain(model, log_probs, heard) if asked else None
        lines = reconcile(written, heard, gain=gain, margin=margin)
    words = [(k, w) for k, line in enumerate(lines) for w in line.words]
    if not words:
        raise ValueError(f"no words were heard in {audio.name}")

    tell("checking each word", 0.95)
    said = [None if w.heard is None else heard[w.heard] for _, w in words]
    if model is None:
        times = [None if h is None else (h.start, h.end) for h in said]
        sure = [t is not None for t in times]
    else:
        placed, _ = ctc_align(
            log_probs,
            [model.spell(w.text) for _, w in words],
            [k for k, _ in words],
            blank=model.blank,
            space=model.space,
            letters=list(model.tokens.values()),
            near=[
                None
                if h is None or h.confidence < SWAP_CONFIDENCE
                else (
                    (h.start - NEAR_S) / model.frame_s,
                    (h.end + NEAR_S) / model.frame_s,
                )
                for h in said
            ],
        )
        times = _on_the_clock(placed, voiced, frame_s=model.frame_s, duration=duration)
        sure = [
            p is not None
            and (
                p.confidence >= MIN_CONFIDENCE
                or h is not None
                and min(abs(t[0] - h.start), abs(t[1] - h.end)) <= AGREE_S
            )
            for p, t, h in zip(placed, times, said)
        ]

    timed: list[list[Word]] = [[] for _ in lines]
    for (k, w), (a, b), ok in zip(words, _fill(times, duration=duration), sure):
        timed[k].append(
            Word(text=w.text, start=round(a, 3), end=round(b, 3), measured=ok)
        )
    sections: list[Section] = []
    for n, (line, ws) in enumerate(zip(lines, timed)):
        row = Line(words=tuple(ws), index=n, text=line.text)
        if sections and sections[-1].label == line.label:
            sections[-1] = Section(label=line.label, lines=(*sections[-1].lines, row))
        else:
            sections.append(Section(label=line.label, lines=(row,)))
    tell("done", 1.0)
    return TimedText(sections=tuple(sections), duration=duration, source="sung")
