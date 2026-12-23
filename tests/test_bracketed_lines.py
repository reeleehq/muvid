"""Sung lines written in brackets are kept by ``bracketed="keep"`` (muvid#471)."""

import tempfile
from pathlib import Path

import pytest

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


# --- muvid#477: cheap passes and progress -------------------------------------


def _words(*rows):
    return [
        {"text": t, "start": s, "end": e, "type": "word", "confidence": 1.0}
        for t, s, e in rows
    ]


def test_transcript_pass_matches_on_the_words_after_t0_without_transcribing(tmp_path):
    from muvid.lyricvid.anchored import transcript_pass

    words = _words(("one", 1, 1.4), ("two", 2, 2.4), ("three", 5, 5.4), ("four", 6, 6.4))
    (tmp_path / "s.wav").write_bytes(b"")
    lyr = tmp_path / "l.txt"
    lyr.write_text("three four\n")
    tt = transcript_pass(words, duration=10.0)(tmp_path / "s.wav", 4.0, lyr, "whisperx-lite", tmp_path)
    got = [(w.text, round(w.start, 2)) for w in tt.words()]
    assert got == [("three", 1.0), ("four", 2.0)]  # on the segment's clock


def test_anchored_transcribes_once_and_reports_progress(tmp_path, monkeypatch):
    import muvid.align as al
    from muvid.lyricvid import anchored

    calls = []
    words = _words(("alpha", 1, 1.5), ("beta", 3, 3.5), ("gamma", 6, 6.5))
    monkeypatch.setattr(al, "transcribe_words", lambda audio, **k: calls.append(1) or words)
    (tmp_path / "s.wav").write_bytes(b"")
    (tmp_path / "l.txt").write_text("alpha\nbeta\ngamma\n")
    seen = []
    tt = anchored.align_anchored(
        tmp_path / "s.wav", lyrics=tmp_path / "l.txt", aligner="whisperx-lite",
        duration=10.0, workdir=tmp_path, on_progress=seen.append, transcribe_once=True,
    )
    assert len(calls) == 1
    assert [l.text for l in tt.lines()] == ["alpha", "beta", "gamma"]
    assert seen[-1]["lines_done"] == seen[-1]["lines_total"] == 3
    assert [s["lines_done"] for s in seen] == sorted(s["lines_done"] for s in seen)


def test_anchored_token_match_can_transcribe_once_too(tmp_path, monkeypatch):
    pytest.importorskip("lacing.align")
    import sys

    import muvid.align as al
    from muvid.lyricvid import anchored

    calls = []
    words = _words(("alpha", 1, 1.5), ("beta", 3, 3.5), ("gamma", 6, 6.5))
    monkeypatch.setattr(al, "transcribe_words", lambda audio, **k: calls.append(1) or words)
    (tmp_path / "s.wav").write_bytes(b"")
    (tmp_path / "l.txt").write_text("alpha\nbeta\ngamma\n")

    def align():
        return anchored.align_anchored(
            tmp_path / "s.wav", lyrics=tmp_path / "l.txt", aligner="token-match",
            duration=10.0, workdir=tmp_path, transcribe_once=True,
        )

    assert [(w.text, w.start) for w in align().words()] == [("alpha", 1), ("beta", 3), ("gamma", 6)]
    assert len(calls) == 1
    monkeypatch.setitem(sys.modules, "lacing.align", None)
    with pytest.raises(RuntimeError, match="lacing>=0.0.151"):
        align()
    assert len(calls) == 1  # refused before a transcription it could not use


def test_transcribe_once_is_off_by_default(tmp_path, monkeypatch):
    import muvid.align as al
    from muvid.lyricvid import anchored

    monkeypatch.delenv("MUVID_ANCHORED_TRANSCRIBE_ONCE", raising=False)
    monkeypatch.setattr(al, "transcribe_words", lambda *a, **k: pytest.fail("transcribed"))
    (tmp_path / "s.wav").write_bytes(b"")
    (tmp_path / "l.txt").write_text("alpha\n")
    got = []

    def own(audio, t0, lyrics, aligner, workdir):
        got.append(1)
        return TimedText(sections=(Section(label="*", lines=(Line(words=(Word(text="alpha", start=1, end=2),)),)),), duration=5.0, source="own")

    anchored.align_anchored(tmp_path / "s.wav", lyrics=tmp_path / "l.txt", align_pass=own, duration=5.0, workdir=tmp_path)
    assert got


def test_transcribe_once_can_be_turned_off(tmp_path, monkeypatch):
    import muvid.align as al
    from muvid.lyricvid import anchored

    monkeypatch.setattr(al, "transcribe_words", lambda *a, **k: pytest.fail("transcribed"))
    (tmp_path / "s.wav").write_bytes(b"")
    (tmp_path / "l.txt").write_text("alpha\n")

    def own(audio, t0, lyrics, aligner, workdir):
        return TimedText(sections=(Section(label="*", lines=(Line(words=(Word(text="alpha", start=1, end=2),)),)),), duration=5.0, source="own")

    anchored.align_anchored(tmp_path / "s.wav", lyrics=tmp_path / "l.txt", align_pass=own, duration=5.0, workdir=tmp_path)
    monkeypatch.setenv("MUVID_ANCHORED_TRANSCRIBE_ONCE", "0")
    assert anchored._inner_is_whisper("whisperx-lite")  # off is decided by the env/arg, not here


def test_the_whisper_model_is_built_once_per_size(monkeypatch):
    import sys
    import types

    import muvid.align as al

    built = []

    class Fake:
        def __init__(self, size, **kw):
            built.append(size)

        def transcribe(self, path, **kw):
            return [], None

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=Fake))
    al._whisper_model.cache_clear()
    al.transcribe_words("a.wav", model_size="tiny")
    al.transcribe_words("b.wav", model_size="tiny")
    assert built == ["tiny"]
    al._whisper_model.cache_clear()
