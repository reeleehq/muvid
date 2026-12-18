"""Sung lines written in brackets are kept by ``bracketed="keep"`` (muvid#471)."""

import tempfile
from pathlib import Path

from muvid.lyricvid.anchored import align_anchored
from muvid.lyricvid.timed_text import Line, Section, TimedText, Word
from muvid.lyrics import parse_lyrics_md

LYRICS = "A line\n(Oh-oh-oh)\nAnother line\n"


def test_default_drops_brackets():
    assert [l.text for l in parse_lyrics_md(LYRICS).lines] == ["A line", "Another line"]


def test_keep_marks_backing():
    doc = parse_lyrics_md(LYRICS, bracketed="keep")
    assert [(l.text, l.backing) for l in doc.lines] == [
        ("A line", False),
        ("(Oh-oh-oh)", True),
        ("Another line", False),
    ]


def test_anchored_keeps_line_and_aligner_gets_unbracketed():
    seen = []

    def fake(audio, t0, lyrics, aligner, workdir):
        rows = [r for r in lyrics.read_text().split("\n") if r]
        seen.extend(rows)
        lines = [
            Line(words=(Word(text=r, start=i + 0.0, end=i + 0.5),))
            for i, r in enumerate(rows)
        ]
        return TimedText(sections=(Section(label="*", lines=tuple(lines)),), duration=10.0, source="fake")

    d = Path(tempfile.mkdtemp())
    (d / "l.txt").write_text(LYRICS)
    tt = align_anchored(d / "s.wav", lyrics=d / "l.txt", align_pass=fake, duration=20.0, workdir=d)
    assert [l.text for l in tt.lines()] == ["A line", "(Oh-oh-oh)", "Another line"]
    assert "Oh-oh-oh" in seen and "(Oh-oh-oh)" not in seen
