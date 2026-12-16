"""``karaoke_wipe`` through the ASS writer: one event per line, ``\\kf`` per word (muvid#458).

The per-word events the archetype used to become sat at widths the scene ESTIMATES,
so in a proportional font the lit words overprinted their neighbours, and the drift
grew along the line. The fix lets libass measure: the line is one Dialogue whose
``\\k`` / ``\\kf`` tags carry the word times. These tests read the document back and
check the tags against the timing they came from — the times are the contract, so
they are compared, not the pixels.

No ffmpeg needed: this is the document half. The burn is covered in
``test_lyricvid_render_ass.py``.
"""

from __future__ import annotations

import re

import pytest

pysubs2 = pytest.importorskip("pysubs2")

from muvid.lyricvid import spec as S  # noqa: E402
from muvid.lyricvid.render_ass import scene_to_ass  # noqa: E402
from muvid.lyricvid.scene import Canvas, compile_scene  # noqa: E402
from muvid.lyricvid.timed_text import Line, Section, TimedText, Word  # noqa: E402

CANVAS = Canvas(width=1280, height=720, fps=30)

#: Invented lyrics, 8+ words a line, as #458's reproduction asks.
LINES = (
    "Paper boats along the gutter, we fold them twice",
    "and let the rain decide where all of them go",
)


def _timed(lines=LINES, *, start=2.0, word_s=0.31, gap_s=0.07, line_gap_s=0.9) -> TimedText:
    out, t = [], start
    for i, text in enumerate(lines):
        words = []
        for w in text.split():
            words.append(Word(text=w.strip(",").lower(), start=round(t, 3), end=round(t + word_s, 3)))
            t += word_s + gap_s
        # the line as written keeps its punctuation; the aligned tokens do not
        out.append(Line(words=tuple(words), index=i, text=text))
        t += line_gap_s
    return TimedText(sections=(Section(label="*", lines=tuple(out)),), duration=t + 2.0)


def _doc(tt: TimedText, *, family: str = "DejaVu Sans") -> pysubs2.SSAFile:
    treatment = S.TreatmentSpec(
        direction=S.Direction(typography=S.Typography(family=family)),
        scenes=(S.Scene(archetype="karaoke_wipe", motion="wipe"),),
    )
    scene = compile_scene(treatment, tt, canvas=CANVAS)
    return pysubs2.SSAFile.from_string(scene_to_ass(scene, font=family))


_K = re.compile(r"\{\\(kf|k)(\d+)\}")


def _word_starts(event) -> list[tuple[float, float]]:
    """(start, end) in seconds of each ``\\kf`` syllable, from the event's tags."""
    t = event.start / 1000
    out = []
    for kind, cs in _K.findall(event.text):
        d = int(cs) / 100
        if kind == "kf":
            out.append((round(t, 2), round(t + d, 2)))
        t += d
    return out


def test_one_dialogue_per_line_and_no_per_word_events():
    tt = _timed()
    subs = _doc(tt)
    karaoke = [e for e in subs.events if "\\kf" in e.text]
    assert len(karaoke) == len(LINES)
    # no other event carries a single sung word: the parts are drawn by the line
    singles = [e for e in subs.events if e.plaintext.strip().lower() in {"paper", "boats", "fold"}]
    assert not singles, [e.text for e in singles]


def test_kf_times_equal_the_timing_tiers():
    tt = _timed()
    subs = _doc(tt)
    karaoke = sorted((e for e in subs.events if "\\kf" in e.text), key=lambda e: e.start)
    for line, event in zip(tt.sections[0].lines, karaoke):
        got = _word_starts(event)
        want = [(w.start, w.end) for w in line.words]
        assert len(got) == len(want)
        for (g0, g1), (w0, w1) in zip(got, want):
            # ASS is centiseconds; each boundary is rounded from the song clock
            assert abs(g0 - w0) <= 0.0051 and abs(g1 - w1) <= 0.0051, (got, want)
        # the k-family after the lead-in sums to the line's sung duration
        lead, *rest = (int(cs) for _, cs in _K.findall(event.text))
        sung = round(line.words[-1].end * 100) - round(line.words[0].start * 100)
        assert sum(rest) == sung


def test_written_punctuation_is_kept_and_colours_are_sung_and_unsung():
    tt = _timed()
    subs = _doc(tt)
    first = min((e for e in subs.events if "\\kf" in e.text), key=lambda e: e.start)
    assert "gutter," in first.plaintext  # the aligned token was "gutter"
    assert "Paper" in first.plaintext
    assert re.search(r"\\1c&H[0-9A-F]{6}&", first.text) and re.search(r"\\2c&H[0-9A-F]{6}&", first.text)


def test_the_web_renderer_still_gets_its_per_word_cues():
    # render_web draws word cues at their own positions; the ASS change must not
    # take them away from the scene, only from the ASS document
    tt = _timed()
    scene = compile_scene(
        S.TreatmentSpec(scenes=(S.Scene(archetype="karaoke_wipe"),)), tt, canvas=CANVAS
    )
    parts = [c for c in scene.cues if c.extra.get("karaoke_part")]
    assert len(parts) == sum(len(line.words) for line in tt.sections[0].lines)
    assert all("wipe_end" in c.extra for c in parts)
