"""Anchor-and-continue alignment (``muvid.lyricvid.anchored``).

The aligner is faked: what is under test is the wrapper's bookkeeping (which lines
are kept from a pass, where the next pass starts, how times move onto the song's
clock, that no line is ever dropped), not any ASR. The fake "hears" each lyric line
at a fixed song time, and loses track after ``track`` lines in a pass, which is the
bad tail the wrapper exists to rescue.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from muvid.lyricvid.anchored import align_anchored, start_on_the_voice
from muvid.lyricvid.timed_text import Line, Section, TimedText, Word

#: Invented lines and the song time each is sung at.
SUNG = {
    "paper boats along the gutter": 4.0,
    "we fold them twice": 9.0,
    "and let the rain decide": 15.0,
    "where all of them go": 22.0,
}


def _fake(track: int, *, deaf_before: float = 0.0, calls: list | None = None):
    """A pass that measures the first ``track`` remaining lines sung after ``t0``."""

    def align_pass(audio, t0, lyrics, aligner, workdir):
        if calls is not None:
            calls.append(t0)
        texts = [r for r in Path(lyrics).read_text().split("\n") if r]
        lines = []
        for k, text in enumerate(texts):
            at = SUNG[text] - t0  # segment clock
            good = k < track and SUNG[text] >= t0 and t0 >= deaf_before
            words = tuple(
                Word(text=w, start=at + 0.4 * j, end=at + 0.4 * j + 0.3, measured=good)
                for j, w in enumerate(text.split())
            )
            lines.append(Line(words=words))
        return TimedText(sections=(Section(label="*", lines=tuple(lines)),),
                         duration=30.0 - t0, source="fake")

    return align_pass


@pytest.fixture
def lyrics(tmp_path):
    p = tmp_path / "lyrics.md"
    p.write_text("[verse]\n" + "\n".join(list(SUNG)[:2]) + "\n\n[chorus]\n"
                 + "\n".join(list(SUNG)[2:]) + "\n")
    return p


def test_a_bad_tail_is_rescued_by_starting_again_after_the_last_good_line(tmp_path, lyrics):
    calls: list[float] = []
    tt = align_anchored(tmp_path / "song.wav", lyrics=lyrics, align_pass=_fake(1, calls=calls),
                        duration=30.0, workdir=tmp_path)
    starts = [round(line.start, 6) for line in tt.lines()]
    assert starts == list(SUNG.values())
    assert tt.measured and tt.source == "anchored:fake"
    assert len(calls) == 4  # one pass per line: each pass held one line
    # each pass starts PAD_S before the previous line's last word ended
    assert calls[1] == pytest.approx(4.0 + 0.4 * 4 + 0.3 - 0.25)


def test_sections_and_written_text_are_kept(tmp_path, lyrics):
    tt = align_anchored(tmp_path / "song.wav", lyrics=lyrics, align_pass=_fake(2),
                        duration=30.0, workdir=tmp_path)
    assert [s.label for s in tt.sections] == ["verse", "chorus"]
    assert [line.text for line in tt.lines()] == list(SUNG)
    assert [line.index for line in tt.lines()] == [0, 1, 2, 3]


def test_a_pass_that_places_nothing_slides_on_and_retries(tmp_path, lyrics):
    calls: list[float] = []
    tt = align_anchored(tmp_path / "song.wav", lyrics=lyrics,
                        align_pass=_fake(4, deaf_before=3.0, calls=calls),
                        duration=30.0, workdir=tmp_path)
    assert calls[:3] == [0.0, 2.0, 4.0]  # deaf until 3 s: slid by SLIDE_S twice
    assert [round(line.start, 6) for line in tt.lines()] == list(SUNG.values())


def test_lines_never_placed_are_kept_and_marked_unmeasured(tmp_path, lyrics):
    tt = align_anchored(tmp_path / "song.wav", lyrics=lyrics, align_pass=_fake(0),
                        duration=30.0, workdir=tmp_path)
    assert len(list(tt.lines())) == len(SUNG)
    assert not tt.measured


def test_the_aligner_name_selects_it_through_from_lyrics_and_audio(tmp_path, monkeypatch, lyrics):
    import muvid.lyricvid.anchored as anchored
    from muvid.lyricvid import timed_text

    seen = {}

    def fake_align(audio, *, lyrics, aligner, duration):
        seen.update(aligner=aligner, duration=duration)
        return TimedText(sections=(), duration=duration, source="anchored:x")

    monkeypatch.setattr(anchored, "align_anchored", fake_align)
    song = tmp_path / "song.wav"
    song.write_bytes(b"")
    timed_text.from_lyrics_and_audio(song, lyrics=lyrics, aligner="anchored:whisperx-lite",
                                     duration=12.0)
    assert seen == {"aligner": "whisperx-lite", "duration": 12.0}
    with pytest.raises(ValueError, match="needs lyrics"):
        timed_text.from_lyrics_and_audio(song, aligner="anchored", duration=12.0)


def test_anchored_does_not_wrap_itself(tmp_path, lyrics):
    with pytest.raises(ValueError, match="cannot wrap itself"):
        align_anchored(tmp_path / "song.wav", lyrics=lyrics, aligner="anchored:x",
                       align_pass=_fake(1), duration=30.0, workdir=tmp_path)


def test_passes_are_bounded(tmp_path, lyrics, monkeypatch):
    import muvid.lyricvid.anchored as anchored

    monkeypatch.setattr(anchored, "MAX_PASSES", 2)
    calls: list[float] = []
    tt = align_anchored(tmp_path / "song.wav", lyrics=lyrics, align_pass=_fake(1, calls=calls),
                        duration=30.0, workdir=tmp_path)
    assert len(calls) == 2
    assert len(list(tt.lines())) == len(SUNG)  # the rest kept, as the last pass gave them
    assert not tt.measured


def _deaf_to(never: str, *, calls: list | None = None):
    """Like ``_fake(4)``, but the line ``never`` is never measured (an ad-lib)."""
    inner = _fake(4, calls=calls)

    def align_pass(audio, t0, lyrics, aligner, workdir):
        tt = inner(audio, t0, lyrics, aligner, workdir)
        lines = tuple(
            Line(words=tuple(Word(text=w.text, start=w.start, end=w.end,
                                  measured=w.measured and line_text != never)
                             for w in line.words))
            for line, line_text in zip(tt.lines(),
                                       [r for r in Path(lyrics).read_text().split("\n") if r])
        )
        return TimedText(sections=(Section(label="*", lines=lines),),
                         duration=tt.duration, source="fake")

    return align_pass


def test_one_unplaceable_line_does_not_lose_the_lines_after_it(tmp_path, lyrics):
    """muvid#462: the slide for one line is bounded, and the line filled from its neighbours."""
    never = list(SUNG)[1]
    calls: list[float] = []
    tt = align_anchored(tmp_path / "song.wav", lyrics=lyrics,
                        align_pass=_deaf_to(never, calls=calls), duration=60.0,
                        workdir=tmp_path, max_slide_s=6.0)
    lines = list(tt.lines())
    assert [line.text for line in lines] == list(SUNG)
    before, middle, after = lines[0], lines[1], lines[2]
    # the later lines are placed as if the middle one were absent
    assert [round(line.start, 6) for line in (before, *lines[2:])] == [4.0, 15.0, 22.0]
    assert all(line.measured for line in (before, *lines[2:]))
    # the middle one is kept, unmeasured, in the gap its neighbours leave
    assert not middle.measured
    assert before.end == pytest.approx(middle.start)
    assert middle.end == pytest.approx(after.start)
    assert [w.text for w in middle.words] == never.split()
    # the search for it stopped at max_slide_s, then restarted where it began
    resumed = calls.index(min(calls[2:]), 2)
    assert calls[resumed] == calls[1]
    assert max(calls[1:resumed]) - calls[1] <= 6.0 + 2.0


@pytest.mark.parametrize("which", [0, 3])
def test_an_unplaceable_first_or_last_line_is_filled_against_the_song_edge(
    tmp_path, lyrics, which
):
    never = list(SUNG)[which]
    tt = align_anchored(tmp_path / "song.wav", lyrics=lyrics, align_pass=_deaf_to(never),
                        duration=30.0, workdir=tmp_path, max_slide_s=6.0)
    lines = list(tt.lines())
    assert [line.text for line in lines] == list(SUNG)
    filled = lines[which]
    assert not filled.measured
    if which == 0:
        assert filled.start == 0.0 and filled.end == pytest.approx(lines[1].start)
    else:
        assert filled.start == pytest.approx(lines[2].end) and filled.end == pytest.approx(30.0)
    assert sum(not line.measured for line in lines) == 1


# ------------------------------------------------------------ the pause before a line


def _timed(*lines):
    """Lines from ``(text, start, end)`` words."""
    return [Line(words=tuple(Word(text=t, start=a, end=b) for t, a, b in words))
            for words in lines]


def _levels(*spans, until: float):
    """Loud (0 dB) in ``spans``, quiet elsewhere, one level per 10 ms."""
    return [0.0 if any(a <= k / 100 < b for a, b in spans) else -60.0
            for k in range(round(until * 100))]


def _starts(lines, levels):
    return [round(x.start, 2) for x in start_on_the_voice(lines, levels)]


def test_a_first_word_stretched_over_a_pause_starts_where_the_voice_comes_back():
    lines = _timed([("paper", 0.0, 0.5), ("boats", 0.5, 1.0)], [("we", 1.0, 3.0), ("fold", 3.0, 3.4)])
    # the last note rings on into the "we", then a pause
    out = start_on_the_voice(lines, _levels((0.0, 1.4), (2.7, 3.4), until=4))
    assert out[1].words[0].start == pytest.approx(2.7) and out[1].words[0].end == 3.0
    assert out[0] == lines[0] and out[1].words[1:] == lines[1].words[1:]


def test_the_last_pause_counts_when_a_breath_splits_it():
    lines = _timed([("boats", 0.0, 1.0)], [("we", 1.0, 3.0)])
    assert _starts(lines, _levels((0.0, 1.0), (1.5, 1.6), (2.6, 3.0), until=3)) == [0.0, 2.6]


@pytest.mark.parametrize("levels, why", [
    (_levels((0.0, 1.0), (1.2, 3.0), until=3), "a gap too short to be a pause"),
    (_levels((0.0, 1.5), until=3), "sung at once, then held in silence"),
    (_levels(until=3), "nobody sings at all"),
    ([], "no audio to listen to"),
])
def test_a_first_word_is_left_alone(levels, why):
    lines = _timed([("boats", 0.0, 1.0)], [("we", 1.0, 3.0)])
    assert start_on_the_voice(lines, levels) == lines, why


def test_only_a_first_word_at_the_previous_word_s_end_moves():
    levels = _levels((0.0, 0.5), (2.7, 3.0), until=3)
    apart = _timed([("boats", 0.0, 0.5)], [("we", 1.0, 3.0)])
    assert start_on_the_voice(apart, levels) == apart
    inside = _timed([("boats", 0.0, 0.5), ("we", 0.5, 3.0)])
    assert start_on_the_voice(inside, levels) == inside


def test_a_moved_word_keeps_some_length():
    lines = _timed([("boats", 0.0, 1.0)], [("we", 1.0, 3.0)])
    out = start_on_the_voice(lines, _levels((0.0, 1.0), (2.98, 3.5), until=4))
    assert out[1].start == pytest.approx(2.9) and out[1].words[0].end == 3.0


def test_the_alignment_listens_to_the_pauses_of_its_audio(tmp_path):
    np = pytest.importorskip("numpy")
    import wave

    rate = 16000
    t = np.arange(4 * rate) / rate
    sung = ((t < 1.0) | (t >= 2.5)) * 0.5 * np.sin(2 * np.pi * 220 * t)
    song = tmp_path / "voice.wav"
    with wave.open(str(song), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes((sung * 32767).astype("<i2").tobytes())
    (tmp_path / "l.txt").write_text("boats\nwe\n")

    def stretched(audio, t0, lyrics, aligner, workdir):
        lines = _timed([("boats", 0.0, 1.0)], [("we", 1.0, 3.0)])
        return TimedText(sections=(Section(label="*", lines=tuple(lines)),), duration=4.0, source="fake")

    tt = align_anchored(song, lyrics=tmp_path / "l.txt", align_pass=stretched, duration=4.0,
                        workdir=tmp_path)
    assert [round(x.start, 1) for x in tt.lines()] == [0.0, 2.5]
