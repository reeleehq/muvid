"""Timing what is sung (``muvid.lyricvid.sung``).

The two models are faked: a "voice" is a WAV that is loud where somebody sings, and a letter
model that reads a script of ``(word, start, end)``. What is under test is what the module
decides (which word wins, what is put in, what is marked for review) and where the words land.
"""

from __future__ import annotations

import contextlib
import random
import re
import shutil
import sys
import wave
from dataclasses import replace

import numpy as np
import pytest

from muvid.lyricvid import sung
from muvid.lyricvid.sung import Heard, Hearing, LetterModel, align_sung, reconcile
from muvid.lyricvid.timed_text import _LYRIC_TOKEN_RE

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")

LETTERS = {c: k + 1 for k, c in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ'")}
FRAME_S = 0.02

#: Invented song: what is really sung, and when. "slowly" is written "quietly", the second
#: "drift along" is not written, and there is a pause of 3 s before "row".
SUNG = [
    ("paper", 1.0, 1.5),
    ("boats", 1.5, 2.0),
    ("drift", 2.1, 2.5),
    ("along", 2.5, 3.2),
    ("drift", 3.6, 4.0),
    ("along", 4.0, 4.8),
    ("row", 8.0, 8.5),
    ("them", 8.5, 8.9),
    ("slowly", 8.9, 9.8),
]
WRITTEN = "[verse]\nPaper boats drift along\n\n[chorus]\nRow them quietly\n"
DURATION = 12.0


def _letter_model(script=SUNG, *, sure: float = 0.9) -> LetterModel:
    """Each word's letters, evenly over its time, one frame each; blank everywhere else."""

    def log_probs(pcm):
        n = round(len(pcm) / sung.SAMPLE_RATE / FRAME_S)
        p = np.full((n, len(LETTERS) + 1), (1 - sure) / len(LETTERS))
        p[:, 0] = sure
        for word, start, end in script:
            for k, c in enumerate(word.upper()):
                t = round((start + (end - start) * k / len(word)) / FRAME_S)
                p[t] = (1 - sure) / len(LETTERS)
                p[t, LETTERS[c]] = sure
        return np.log(p)

    return LetterModel(log_probs=log_probs, tokens=LETTERS, frame_s=FRAME_S)


def _hears(*words, language="en"):
    said = tuple(Heard(w, a, b, *rest) for w, a, b, *rest in words)
    return lambda pcm, pieces, language=None: Hearing(said, language or "en")


@pytest.fixture
def voice(tmp_path):
    t = np.arange(int(DURATION * sung.SAMPLE_RATE)) / sung.SAMPLE_RATE
    loud = np.zeros_like(t)
    for _, a, b in SUNG:
        loud[(t >= a) & (t < b)] = 0.5
    path = tmp_path / "voice.wav"
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(sung.SAMPLE_RATE)
        f.writeframes(
            (loud * np.sin(2 * np.pi * 220 * t) * 32767).astype("<i2").tobytes()
        )
    return path


@pytest.fixture
def lyrics(tmp_path):
    path = tmp_path / "lyrics.md"
    path.write_text(WRITTEN)
    return path


def _texts(tt):
    return [line.text for line in tt.lines()]


@needs_ffmpeg
def test_what_is_sung_wins_where_the_sound_is_clear(voice, lyrics):
    tt = align_sung(
        voice, lyrics=lyrics, hear=_hears(*SUNG), letters=lambda _: _letter_model()
    )
    assert _texts(tt) == ["Paper boats drift along", "Drift along", "Row them slowly"]
    assert [s.label for s in tt.sections] == ["verse", "chorus"]
    for word, (text, start, _) in zip(tt.words(), SUNG):
        assert word.text.lower() == text
        assert abs(word.start - start) <= 0.15, word
        assert word.measured
    assert tt.source == "sung" and tt.duration == pytest.approx(DURATION, abs=0.05)


@needs_ffmpeg
def test_a_misheard_word_does_not_replace_the_written_one(voice, tmp_path):
    lyrics = tmp_path / "l.md"
    lyrics.write_text("Paper boats drift along\ndrift along\nRow them slowly\n")
    heard = [("vapour", *SUNG[0][1:]), *SUNG[1:8], ("slow", *SUNG[8][1:])]
    tt = align_sung(
        voice, lyrics=lyrics, hear=_hears(*heard), letters=lambda _: _letter_model()
    )
    assert _texts(tt) == ["Paper boats drift along", "drift along", "Row them slowly"]
    assert tt.measured


@needs_ffmpeg
def test_a_line_after_a_pause_starts_with_the_voice(voice, lyrics):
    # the transcription stretches "row" back over the pause, as Whisper does
    heard = [*SUNG[:6], ("row", 4.8, 8.5), *SUNG[7:]]
    tt = align_sung(
        voice, lyrics=lyrics, hear=_hears(*heard), letters=lambda _: _letter_model()
    )
    row = next(w for w in tt.words() if w.text == "Row")
    assert row.start == pytest.approx(8.0, abs=0.05)
    before = [w for w in tt.words() if w.end <= row.start][-1]
    assert before.end == pytest.approx(4.8, abs=0.2)  # not held over the pause


@needs_ffmpeg
def test_without_lyrics_the_heard_words_are_the_lyrics(voice):
    tt = align_sung(voice, hear=_hears(*SUNG), letters=lambda _: _letter_model())
    assert [w.text for w in tt.words()] == [w for w, *_ in SUNG]
    assert _texts(tt)[-1] == "row them slowly"  # its own line, after the pause


@needs_ffmpeg
def test_lyrics_with_no_line_to_sing_are_no_lyrics(voice, tmp_path):
    lyrics = tmp_path / "l.md"
    lyrics.write_text("[Instrumental]\n")
    fakes = dict(hear=_hears(*SUNG), letters=lambda _: _letter_model())
    with pytest.warns(UserWarning, match="no lyric lines"):
        tt = align_sung(voice, lyrics=lyrics, **fakes)
    assert len(list(tt.words())) == len(SUNG)
    with pytest.raises(ValueError, match="no lyric lines"):
        align_sung(voice, lyrics=lyrics, exact=True, **fakes)


@needs_ffmpeg
def test_a_written_word_nobody_sings_stays_and_is_marked(voice, tmp_path):
    lyrics = tmp_path / "l.md"
    lyrics.write_text("Paper boats drift along\ndrift along\nzigzag\nRow them slowly\n")
    tt = align_sung(
        voice, lyrics=lyrics, hear=_hears(*SUNG), letters=lambda _: _letter_model()
    )
    assert {w.text: w.measured for w in tt.words()}["zigzag"] is False
    assert [w.text for w in tt.words() if not w.measured] == ["zigzag"]


@needs_ffmpeg
def test_a_language_without_a_letter_model_takes_the_heard_times(voice, lyrics):
    with pytest.warns(UserWarning, match="no letter model"):
        tt = align_sung(
            voice, lyrics=lyrics, hear=_hears(*SUNG), letters=lambda _: None
        )
    assert _texts(tt) == ["Paper boats drift along", "Row them quietly"]
    words = list(tt.words())
    assert (words[0].start, words[0].end) == (1.0, 1.5)
    assert all(a.start <= b.start for a, b in zip(words, words[1:]))


@needs_ffmpeg
def test_silence_is_an_error_not_an_empty_timing(tmp_path):
    path = tmp_path / "s.wav"
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1), f.setsampwidth(2), f.setframerate(sung.SAMPLE_RATE)
        f.writeframes(b"\0\0" * sung.SAMPLE_RATE)
    with pytest.raises(ValueError, match="no words were heard"):
        align_sung(path, hear=_hears(), letters=lambda _: _letter_model([]))


@needs_ffmpeg
def test_it_is_reached_by_name_and_reports_its_stages(voice, lyrics, monkeypatch):
    from muvid.lyricvid.pipeline import build_timed_text

    monkeypatch.setitem(align_sung.__kwdefaults__, "hear", _hears(*SUNG))
    monkeypatch.setitem(align_sung.__kwdefaults__, "letters", lambda _: _letter_model())
    told = []
    tt = build_timed_text(
        audio=voice, lyrics=lyrics, aligner="sung", on_progress=told.append
    )
    assert tt.source == "sung"
    fractions = [t["fraction"] for t in told]
    assert fractions == sorted(fractions) and fractions[-1] == 1.0
    assert all(t["stage"] for t in told)


@needs_ffmpeg
def test_corrected_lyrics_are_timed_as_they_are(voice, lyrics, monkeypatch):
    from muvid.lyricvid.timed_text import from_lyrics_and_audio

    monkeypatch.setitem(align_sung.__kwdefaults__, "hear", _hears(*SUNG))
    monkeypatch.setitem(align_sung.__kwdefaults__, "letters", lambda _: _letter_model())
    tt = from_lyrics_and_audio(voice, lyrics=lyrics, aligner="sung:exact")
    assert _texts(tt) == ["Paper boats drift along", "Row them quietly"]
    assert next(tt.words()).start == pytest.approx(1.0, abs=0.05)
    with pytest.raises(ValueError, match="sung:exact"):
        from_lyrics_and_audio(voice, lyrics=lyrics, aligner="sung:loud")


def _checks(tt):
    words = list(tt.words())
    assert all(a.start <= b.start for a, b in zip(words, words[1:])), words
    assert all(a.end <= b.start + 1e-6 for a, b in zip(words, words[1:])), words
    assert all(w.start < w.end <= tt.duration + 0.05 for w in words), words
    return words


@needs_ffmpeg
@pytest.mark.parametrize("model", [True, False])
def test_words_the_letter_model_cannot_spell_keep_the_time_they_were_heard_at(
    voice, tmp_path, model
):
    lyrics = tmp_path / "l.md"
    lyrics.write_text("Paper boats 7 8\nrow them slowly\n")
    heard = [*SUNG[:2], ("7", 2.1, 2.5), ("8", 2.5, 3.2), *SUNG[6:]]
    letters = (lambda _: _letter_model()) if model else (lambda _: None)
    with pytest.warns(UserWarning) if not model else contextlib.nullcontext():
        tt = align_sung(voice, lyrics=lyrics, hear=_hears(*heard), letters=letters)
    seven, eight = _checks(tt)[2:4]
    assert (seven.start, eight.start) == pytest.approx((2.1, 2.5), abs=0.05)
    assert seven.measured and eight.measured


@needs_ffmpeg
def test_more_words_than_there_is_room_for_still_come_in_order(voice, tmp_path):
    lyrics = tmp_path / "l.md"
    lyrics.write_text("Paper boats 1 2 3 4 5 6 7 8 9 drift along\nrow them slowly\n")
    heard = [*SUNG[:4], *SUNG[6:]]
    tt = align_sung(
        voice, lyrics=lyrics, hear=_hears(*heard), letters=lambda _: _letter_model()
    )
    _checks(tt)


@needs_ffmpeg
def test_another_word_heard_in_its_place_does_not_make_a_word_measured(voice, tmp_path):
    lyrics = tmp_path / "l.md"
    lyrics.write_text("Paper zigzag drift along\nrow them slowly\n")
    heard = [*SUNG[:4], *SUNG[6:]]
    with pytest.warns(UserWarning):
        tt = align_sung(
            voice, lyrics=lyrics, hear=_hears(*heard), letters=lambda _: None
        )
    assert {w.text: w.measured for w in tt.words()}["zigzag"] is False
    assert sum(w.measured for w in tt.words()) == 6


@needs_ffmpeg
def test_nothing_heard_is_an_error_even_with_lyrics(voice, lyrics):
    with pytest.raises(ValueError, match="no words were heard"):
        align_sung(
            voice, lyrics=lyrics, hear=_hears(), letters=lambda _: _letter_model()
        )


def test_a_missing_transcriber_names_the_extra(monkeypatch):
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    with pytest.raises(ImportError, match="lyricvid-sung"):
        sung.hear(np.zeros(16000, "float32"), [(0.0, 1.0)])


def test_a_word_nobody_heard_takes_free_room_before_it_takes_a_words_own():
    held, free, after = sung._fill(
        [None] * 3, [(1.0, 9.0), None, (10.0, 11.0)], duration=12.0
    )
    assert (held, free, after) == ((1.0, 9.0), (9.0, 10.0), (10.0, 11.0))


def test_a_word_does_not_reach_back_over_the_unspelt_one_before_it():
    voiced = np.ones(400, bool)
    voiced[120:246] = False  # the voice comes back at 2.46 s, with a number
    placed = [sung.Placed(50, 55, 1.0), None, sung.Placed(137, 145, 1.0)]
    heard = [(1.0, 1.2), (2.5, 2.75), (2.75, 3.5)]
    times = sung._on_the_clock(placed, voiced, heard=heard, frame_s=0.02, duration=4.0)
    first, number, last = sung._fill(times, heard, duration=4.0)
    assert number[1] - number[0] > 0.15 and last[0] >= 2.7


def test_a_changed_line_keeps_no_half_of_a_pair():
    line = 'stay, tonight, my "dear" friend'
    got = reconcile([("*", line)], _said("stay today friend"), gain=lambda *_: 99.0)
    assert got[0].text == "stay, today friend"


@needs_ffmpeg
def test_only_signs_heard_is_nothing_heard(voice, lyrics):
    signs = _hears(("♪", 1.0, 2.0), ("...", 2.0, 3.0))
    with pytest.raises(ValueError, match="no words were heard"):
        align_sung(voice, lyrics=lyrics, hear=signs, letters=lambda _: None)


def test_a_model_that_does_not_load_is_not_a_missing_package(monkeypatch):
    pytest.importorskip("faster_whisper")
    import muvid.align

    def broken(size):
        raise RuntimeError("Unable to open file")

    monkeypatch.setattr(muvid.align, "_whisper_model", broken)
    with pytest.raises(RuntimeError, match="Unable to open"):
        sung.hear(np.zeros(16000, "float32"), [(0.0, 1.0)])


@needs_ffmpeg
def test_a_duration_shorter_than_the_sound_does_not_turn_words_around(voice, lyrics):
    fakes = dict(hear=_hears(*SUNG), letters=lambda _: _letter_model())
    _checks(align_sung(voice, lyrics=lyrics, duration=2.0, **fakes))


# --- reconcile, on its own -----------------------------------------------------------


def _said(text: str, confidence: float = 1.0):
    return [Heard(w, k, k + 0.9, confidence) for k, w in enumerate(text.split())]


@pytest.mark.parametrize(
    "confidence, gain, lines",
    [
        (0.95, 0.0, 2),  # sung once more
        (0.95, -30.0, 2),  # the letter model is no judge of a held or shouted line
        (0.5, 50.0, 1),  # the transcription is not sure of it
    ],
)
def test_a_line_is_added_when_the_transcription_is_sure_of_it(confidence, gain, lines):
    said = _said("mind the lamp mind the lamp", confidence)
    got = reconcile([("*", "Mind the lamp!")], said, gain=lambda *_: gain)
    assert [x.text for x in got] == ["Mind the lamp!"] * lines


@pytest.mark.parametrize(
    "gain, text", [(-1.0, "mind the lamp"), (5.0, "mind the lamp now")]
)
def test_a_stray_word_must_also_fit_the_sound(gain, text):
    got = reconcile(
        [("*", "mind the lamp")], _said("mind the lamp now"), gain=lambda *_: gain
    )
    assert " ".join(x.text for x in got) == text


def test_a_line_sung_again_before_a_misheard_word_does_not_take_that_word_along():
    written = [("*", "my kite is over the barn roof"), ("*", "green sails and rope")]
    said = _said(
        "my kite is over the barn roof my kite is over the barn roof grain sails and rope"
    )
    fits = {
        "my kite is over the barn roof green": 25.0,
        "my kite is over the barn roof grain": 30.0,
    }
    got = reconcile(written, said, gain=lambda h, *_: fits.get(" ".join(h), -9.0))
    assert [x.text for x in got] == [
        "my kite is over the barn roof",
        "my kite is over the barn roof",
        "green sails and rope",
    ]


def test_the_repeat_is_a_line_of_its_own_not_the_middle_of_one():
    written = [("*", "snow lies on the post box"), ("*", "goodnight")]
    said = _said("snow lies on the post box snow lies on the post box goodnight")
    got = reconcile(written, said, gain=lambda *_: 0.0)
    assert [x.text for x in got] == [written[0][1]] * 2 + ["goodnight"]


def test_a_guess_never_replaces_a_written_word():
    written = [("*", "pour slowly over it")]
    for confidence, text in (
        (0.3, "pour slowly over it"),
        (0.9, "four lonely over it"),
    ):
        got = reconcile(
            written, _said("four lonely over it", confidence), gain=lambda *_: 99.0
        )
        assert got[0].text == text


def test_a_misheard_repeat_of_a_written_line_takes_its_words():
    written = [("*", "Three green kettles hum in the hall")]
    said = _said("three green kettles hum in the hall free grain kettles hum in")
    for gain, last in (
        (0.0, "Three green kettles hum in"),
        (99.0, "Free grain kettles hum in"),
    ):
        fits = lambda h, w, *_, gain=gain: gain if "grain" in h else 0.0
        assert reconcile(written, said, gain=fits)[-1].text == last


def test_a_word_stays_near_where_it_was_heard():
    p = np.full((40, 3), 0.05)
    p[:, 0] = 0.9
    p[5] = 0.3, 0.65, 0.05  # sung here, and louder in something else at 30
    p[30] = 0.05, 0.9, 0.05
    (free,), _ = sung.ctc_align(np.log(p), [[1]], [0])
    (held,), _ = sung.ctc_align(np.log(p), [[1]], [0], near=[(2, 10)])
    assert (free.start, held.start) == (30, 5)


def test_another_spelling_of_the_same_sound_is_not_a_change():
    got = reconcile(
        [("*", "the last knight")], _said("the last night"), gain=lambda *_: 99.0
    )
    assert got[0].text == "the last knight" and not got[0].changed


def test_backing_words_are_never_given_up():
    written = [("*", "never again (ooh ooh) my friend")]
    got = reconcile(written, _said("never again now my friend"), gain=lambda *_: 99.0)
    assert [x.text for x in got] == ["never again (ooh ooh) my friend"]


@pytest.mark.parametrize(
    "lines, bracketed",
    [
        (["stay [ooh ooh] my friend"], "ooh ooh"),
        (["stay (ooh", "ooh dear) my friend"], "ooh ooh dear"),
    ],
)
def test_backing_words_are_kept_in_any_bracket_and_over_a_line_break(lines, bracketed):
    got = reconcile(
        [("*", x) for x in lines],
        _said("stay banana lady oh my friend"),
        gain=lambda *_: 99.0,
    )
    text = " ".join(x.text for x in got)
    assert bracketed in " ".join(re.sub(r"[()\[\]]", "", text).split())


def test_a_change_over_a_line_break_stays_on_its_lines():
    got = reconcile(
        [("*", "walk with me tonight"), ("*", "under stars")],
        _said("walk with me tomorrow beneath stars"),
        gain=lambda *_: 99.0,
    )
    assert [x.text for x in got] == ["walk with me tomorrow", "beneath stars"]


def _fits(said):
    """A sound that fits the words heard, and no others."""
    known = {h.text for h in said}
    return lambda words, *_: 20.0 * sum(w.lower() in known for w in words)


def test_a_phrase_sung_before_a_line_is_not_glued_to_it():
    said = _said("row slowly home since river ice was thin")
    said = [
        *said[:3],
        *(replace(h, start=h.start + 4, end=h.end + 4) for h in said[3:]),
    ]
    got = reconcile([("*", "Thus river ice was thin")], said, gain=_fits(said))
    assert [x.text for x in got] == ["Row slowly home", "since river ice was thin"]


def test_a_phrase_sung_after_a_line_is_not_glued_to_it():
    said = _said("river ice was thick row slowly home")
    said = [
        *said[:4],
        *(replace(h, start=h.start + 4, end=h.end + 4) for h in said[4:]),
    ]
    got = reconcile([("*", "River ice was thin")], said, gain=_fits(said))
    assert [x.text for x in got] == ["River ice was thick", "Row slowly home"]


@needs_ffmpeg
def test_a_line_holds_together_when_its_first_word_was_not_heard(voice, tmp_path):
    """The word goes by its line, not to a sound like it seconds before."""
    lyrics = tmp_path / "l.md"
    lyrics.write_text("Paper boats drift along\nrow them slowly\n")
    heard = [*SUNG[:4], *SUNG[7:]]  # "row" is not heard
    tt = align_sung(
        voice, lyrics=lyrics, hear=_hears(*heard), letters=lambda _: _letter_model()
    )
    row, them = _checks(tt)[4:6]
    assert them.start - row.start < sung.REACH_S + sung.LEAD_S


def test_a_long_gap_in_a_line_moves_only_a_word_or_two_heard_far_from_the_rest():
    def at(*spans):
        return [x and Heard("la", *x) for x in spans]

    rest = [(9, 9.5), (9.5, 10), (10, 10.5)]
    assert sung._windows([0] * 4, at((1, 2), *rest))[0] == (8.0, 9.5)
    # with unheard words in it, it may well be a rest; and of two equal sides, or two
    # phrases, neither is the odd one out
    assert sung._windows([0] * 5, at((1, 2), None, *rest))[0] == (0.5, 2.5)
    assert sung._windows([0] * 2, at((1, 2), (9, 9.5)))[0] == (0.5, 2.5)
    phrase = [(1, 2), (2, 2.5), (2.5, 3)]
    assert sung._windows([0] * 7, at(*phrase, *rest, (10.5, 11)))[0] == (0.5, 2.5)


def test_words_heard_out_of_order_leave_no_impossible_window():
    heard = [Heard("row", 5, 5.5), None, Heard("them", 1, 1.5)]
    assert all(x is None or x[0] < x[1] for x in sung._windows([0] * 3, heard))


@needs_ffmpeg
def test_a_word_heard_on_over_a_silence_stays_before_it(voice):
    """ "along" is sung before the silence and heard until "row", after it."""
    heard = [*SUNG[:5], ("along", 4.0, 8.2), ("row", 8.2, 8.5), *SUNG[7:]]
    tt = align_sung(voice, hear=_hears(*heard), letters=lambda _: None)
    along = [w for w in _checks(tt) if w.text == "along"][-1]
    assert along.start == pytest.approx(4.0, abs=0.1)
    assert not any(line.startswith("along") for line in _texts(tt))


def test_the_lines_own_changed_words_are_not_split_off():
    said = _said("quiver rice cause tin")
    said = [*said[:3], replace(said[3], start=said[3].start + 4, end=said[3].end + 4)]
    got = reconcile([("*", "River ice was thin")], said, gain=_fits(said))
    assert len(got) == 1


def test_each_phrase_sung_before_a_line_is_a_line():
    said = _said("row slowly home drift along now since river ice was thin")
    said = [
        replace(h, start=h.start + 4 * (n // 3), end=h.end + 4 * (n // 3))
        if n < 6
        else replace(h, start=h.start + 8, end=h.end + 8)
        for n, h in enumerate(said)
    ]
    got = reconcile([("*", "Thus river ice was thin")], said, gain=_fits(said))
    assert [x.text for x in got] == [
        "Row slowly home",
        "Drift along now",
        "since river ice was thin",
    ]


def test_a_changed_word_keeps_what_is_around_it():
    got = reconcile(
        [("*", 'she said "tonight" to me')],
        _said("she said tomorrow to me"),
        gain=lambda *_: 99.0,
    )
    assert got[0].text == 'she said "tomorrow" to me'


def test_no_written_word_is_lost_or_moved_whatever_was_heard():
    rng = random.Random(0)
    pool = "ah oh ah la (la la) one two one! three-four 5 è".split()
    for _ in range(300):
        lines = [
            ("*", " ".join(rng.choices(pool, k=rng.randint(1, 6)))) for _ in range(4)
        ]
        said = _said(" ".join(rng.choices(pool, k=rng.randint(1, 25))), rng.random())
        for gain in (None, lambda *_: -1e9, lambda *_: 99.0):
            got = reconcile(lines, said, gain=gain)
            used = [w.heard for x in got for w in x.words if w.heard is not None]
            assert used == sorted(set(used))
            written = [w.written for x in got for w in x.words if w.written is not None]
            assert written == sorted(set(written))
            if gain is None or gain() < 0:
                assert len(written) == sum(
                    len(_LYRIC_TOKEN_RE.findall(t)) for _, t in lines
                )
            for x in got:  # the line reads as its words
                assert _LYRIC_TOKEN_RE.findall(x.text) == [
                    t for w in x.words for t in _LYRIC_TOKEN_RE.findall(w.text)
                ]


def test_a_stretch_the_transcription_skipped_keeps_its_words():
    written = [("*", "one two three four"), ("*", "five six seven eight")]
    got = reconcile(written, _said("one banana eight"), gain=lambda *_: 99.0)
    assert [x.text for x in got] == [t for _, t in written]


def test_a_changed_word_inside_a_line_keeps_the_rest_as_written():
    got = reconcile(
        [("*", "I’m going to sleep, (hush) now")],
        _said("I'm gonna sleep hush now"),
        gain=lambda *_: 99.0,
    )
    assert got[0].text == "I’m gonna sleep, (hush) now"
    assert got[0].changed
    assert [w.text for w in got[0].words] == ["I’m", "gonna", "sleep", "hush", "now"]


def test_with_nobody_to_ask_the_written_words_stand():
    got = reconcile([("*", "a b c")], _said("a x c d d"))
    assert [x.text for x in got] == ["a b c"]


def test_a_repeated_letter_needs_a_gap_and_impossible_words_say_so():
    p = np.full((3, 3), 0.05)
    p[:, 1] = 0.9
    _, too_short = sung.ctc_align(np.log(p[:2]), [[1, 1]], [0])
    assert too_short == float("-inf")
    placed, score = sung.ctc_align(np.log(p), [[1, 1]], [0])
    assert placed[0] is not None and score > float("-inf")
