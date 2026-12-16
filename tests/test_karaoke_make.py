"""``muvid karaoke make``: song + timing in, an mp4, its .ass and a Bundle out.

Run through the real CLI, on an invented tone and invented lyrics with a saved timing
(so no ASR runs in CI). What it pins is the phase's acceptance: the mp4 has a video
and an audio stream, the ``.ass`` event times equal the timing tiers, and the bundle
written beside it satisfies the contract's Bundle schema. A Look whose audio dials
this renderer cannot apply is refused, never rendered without them.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.ffmpeg_support import needs_ffmpeg, needs_ffmpeg_filter

pytestmark = [needs_ffmpeg, needs_ffmpeg_filter("subtitles")]

LYRICS = "[verse]\nPaper boats along the gutter,\nwe fold them twice\n"


def _timing() -> dict:
    """An invented TimedText: two lines, word times measured."""
    def words(texts, t):
        out = []
        for w in texts:
            out.append({"text": w, "start": round(t, 2), "end": round(t + 0.32, 2)})
            t += 0.4
        return out

    return {
        "duration": 7.0,
        "source": "invented",
        "sections": [{"label": "verse", "lines": [
            {"text": "Paper boats along the gutter,",
             "words": words(["paper", "boats", "along", "the", "gutter"], 1.0)},
            {"text": "we fold them twice", "words": words(["we", "fold", "them", "twice"], 3.6)},
        ]}],
    }


@pytest.fixture
def inputs(tmp_path):
    song = tmp_path / "song.wav"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "sine=frequency=330:duration=7", "-ac", "2", "-ar", "48000", str(song)],
                   check=True)
    lyrics = tmp_path / "lyrics.md"
    lyrics.write_text(LYRICS)
    timing = tmp_path / "timing.json"
    timing.write_text(json.dumps(_timing()))
    return song, lyrics, timing


def _cli(*args, cwd) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "muvid", "karaoke", "make", *args],
                          capture_output=True, text=True, cwd=cwd)


def _streams(video: Path) -> list[str]:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type",
                          "-of", "csv=p=0", str(video)], capture_output=True, text=True,
                         check=True).stdout
    return sorted(out.split())


def test_make_gives_an_mp4_whose_ass_times_equal_the_timing(tmp_path, inputs):
    import pysubs2

    import muvid.contract as contract

    song, lyrics, timing = inputs
    out = tmp_path / "out" / "karaoke.mp4"
    proc = _cli(str(song), "--lyrics", str(lyrics), "--timed-text", str(timing),
                "--output", str(out), "--look", str(_look(tmp_path, export={"height": 720})),
                cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)

    assert _streams(out) == ["audio", "video"]
    assert report["canvas"] == [1280, 720]
    assert not report["meta"]["verify_failures"]

    subs = pysubs2.load(report["ass"])
    lines = sorted((e for e in subs.events if "\\kf" in e.text), key=lambda e: e.start)
    assert len(lines) == 2
    tiers = _timing()["sections"][0]["lines"]
    for event, line in zip(lines, tiers):
        t, starts = event.start / 1000, []
        for kind, cs in re.findall(r"\{\\(kf|k)(\d+)\}", event.text):
            if kind == "kf":
                starts.append(round(t, 2))
            t += int(cs) / 100
        assert starts == [w["start"] for w in line["words"]]

    doc = json.loads(Path(report["bundle"]).read_text())
    contract.validate("bundle", doc)
    kinds = [p["kind"] for p in doc["parts"]]
    assert kinds == ["song", "lyrics", "timing", "look", "subtitles", "export"]
    # nothing in the bundle names a place on this machine
    assert str(tmp_path) not in Path(report["bundle"]).read_text()
    export = doc["parts"][-1]
    assert export["path"] == "karaoke.mp4"
    assert export["id"] == contract.file_id(out)


def _look(tmp_path: Path, **dials) -> Path:
    p = tmp_path / "look.json"
    p.write_text(json.dumps({"schema": "muvid.look/1", **dials}))
    return p


@pytest.mark.parametrize("dials, says", [
    ({"key": 2}, "key"),
    ({"tempo": 0.9}, "tempo"),
    ({"mix": {"lead": 0.0}}, "mix.lead"),
    ({"background": {"kind": "kenburns", "refs": ["a.jpg"]}}, "made upstream"),
])
def test_a_look_this_renderer_cannot_apply_is_refused(tmp_path, inputs, dials, says):
    song, lyrics, timing = inputs
    proc = _cli(str(song), "--timed-text", str(timing), "--output", str(tmp_path / "o.mp4"),
                "--look", str(_look(tmp_path, **dials)), cwd=tmp_path)
    assert proc.returncode != 0
    assert says in proc.stderr
    assert not (tmp_path / "o.mp4").exists()


def test_a_look_failing_its_schema_is_refused(tmp_path, inputs):
    song, _, timing = inputs
    proc = _cli(str(song), "--timed-text", str(timing), "--output", str(tmp_path / "o.mp4"),
                "--look", str(_look(tmp_path, key=13)), cwd=tmp_path)
    assert proc.returncode != 0 and "key" in proc.stderr
