"""``muvid karaoke make``: song + timing in, an mp4, its .ass and a Bundle out.

Run through the real CLI, on an invented tone and invented lyrics with a saved timing
(so no ASR runs in CI). What it pins is the phase's acceptance: the mp4 has a video
and an audio stream, the ``.ass`` event times equal the timing tiers, and the bundle
written beside it satisfies the contract's Bundle schema. A Look whose audio dials
this renderer cannot apply is refused, never rendered without them. Every background
kind renders (muvid#468), and what a background used is credited and bundled.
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


# --------------------------------------------------------------------------
# backgrounds (muvid#468)
# --------------------------------------------------------------------------


def _media(tmp_path: Path) -> tuple[Path, Path]:
    d = tmp_path / "bg"
    d.mkdir(exist_ok=True)
    clip, still = d / "waves.mp4", d / "harbour.png"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc=size=320x180:rate=10:duration=12", "-pix_fmt", "yuv420p",
                    str(clip)], check=True)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=320x180", "-frames:v", "1", str(still)], check=True)
    return clip, still


def _make(tmp_path, inputs, background):
    from muvid.lyricvid.karaoke import make

    song, _, timing = inputs
    look = _look(tmp_path, background=background, export={"aspect": "16:9", "height": 720})
    return make(song, timed_text=timing, output=tmp_path / "out" / "k.mp4", look=look,
                workdir=tmp_path / "wd")


def _bundle_kinds(result) -> list[str]:
    doc = json.loads(Path(result["bundle"]).read_text())
    return [p["kind"] for p in doc["parts"]]


def _duration(video: Path) -> float:
    from muvid.visualize.ffmpeg import media_duration

    return float(media_duration(video))


def test_no_background_is_black(tmp_path, inputs):
    from muvid.contract import look_defaults

    assert look_defaults()["background"] == {"kind": "colour", "colour": "#000000"}
    r = _make(tmp_path, inputs, {"kind": "none"})
    assert r["background"] is None and r["credits"] is None
    frame = subprocess.run(["ffmpeg", "-v", "error", "-ss", "0.2", "-i", r["output"],
                            "-frames:v", "1", "-vf", "crop=32:32:0:0,scale=1:1",
                            "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                           capture_output=True, check=True).stdout
    assert frame[0] < 24  # the corner is black


@pytest.mark.parametrize("make_bg", [
    lambda clip, still: {"kind": "kenburns", "refs": [f"bg/{still.name}"] * 2,
                         "seconds_per_image": 8, "path": {"style": "wander", "seed": 3}},
    lambda clip, still: {"kind": "video", "ref": f"bg/{clip.name}", "loop": False,
                         "in": 1, "out": 4},
    lambda clip, still: {"kind": "clips", "clips": [
        {"ref": f"bg/{clip.name}", "in": 0, "out": 4, "credit": {"licence": "CC0", "title": "waves"}},
        {"ref": f"bg/{still.name}", "in": 0, "out": 4, "credit": {"licence": "CC-BY-4.0"}},
    ]},
], ids=["kenburns", "video-once", "clips"])
def test_each_rendered_kind_becomes_the_background_and_is_bundled(tmp_path, inputs, make_bg):
    clip, still = _media(tmp_path)
    bg = make_bg(clip, still)
    r = _make(tmp_path, inputs, bg)
    made = Path(r["background"])
    assert made.parent == Path(r["output"]).parent and made.name == "k.background.mp4"
    assert _duration(made) == pytest.approx(7.0, abs=0.15)
    assert _streams(Path(r["output"])) == ["audio", "video"]
    kinds = _bundle_kinds(r)
    assert "background" in kinds
    if bg["kind"] == "clips":
        credits = json.loads(Path(r["credits"]).read_text())["credits"]
        assert {c["licence"] for c in credits} == {"CC0", "CC-BY-4.0"}
        assert "credits" in kinds


def test_a_source_is_resolved_planned_credited_and_rendered(tmp_path, inputs, monkeypatch):
    from muvid.backgrounds import source as src
    from muvid.backgrounds.source import Candidate

    clip, _ = _media(tmp_path)
    queries = []

    class Stock:
        def search(self, query, *, media, n, min_duration_s=None):
            queries.append(query)
            return [Candidate(provider="stock", id=f"{query}-{i}", media="video",
                              url=f"https://example.org/{i}.mp4", query=query,
                              credit={"licence": "CC0", "title": f"{query} {i}"})
                    for i in range(3)] if media == "video" else []

    def fetch(c, dest):  # the guarded fetch is tested in tests/test_lyricvid_remote_background.py
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(clip.read_bytes())
        return dest

    src._ensure_providers()
    monkeypatch.setitem(src.providers, "stock", src.ProviderSpec(lambda e, b: Stock(), media=("video",)))
    monkeypatch.setattr(src, "fetch_checked", fetch)
    r = _make(tmp_path, inputs, {"kind": "source", "providers": [{"name": "stock"}],
                                 "brief": "harbour", "seed": 1, "scrim": 0.5})
    plan = json.loads(Path(r["background_plan"]).read_text())
    assert plan["background"]["kind"] == "clips" and plan["request"]["kind"] == "source"
    assert queries and queries[0].startswith("harbour ")  # brief, then the lyrics' word
    root = Path(r["output"]).parent
    for c in plan["background"]["clips"]:
        assert (root / c["ref"]).is_file() and c["ref"].startswith("k.media/")
    credits = json.loads(Path(r["credits"]).read_text())["credits"]
    assert credits and all(c["licence"] == "CC0" and c["used_s"] for c in credits)
    assert _duration(Path(r["background"])) == pytest.approx(7.0, abs=0.15)
    kinds = _bundle_kinds(r)
    assert kinds.count("background") == 2 and "credits" in kinds
    # the plan renders again as a plain clips background, with no search
    queries.clear()
    look = {"schema": "muvid.look/1", "background": plan["background"],
            "export": {"aspect": "16:9", "height": 720}}
    (root / "again.look.json").write_text(json.dumps(look))
    from muvid.lyricvid.karaoke import make

    song, _, timing = inputs
    again = make(song, timed_text=timing, output=root / "again.mp4",
                 look=root / "again.look.json", workdir=tmp_path / "wd2")
    assert not queries and Path(again["background"]).is_file()


def test_a_treatments_own_background_survives_the_black_default(tmp_path, inputs):
    from muvid.lyricvid.karaoke import KARAOKE_TREATMENT, make

    song, _, timing = inputs
    paper = json.loads(json.dumps(KARAOKE_TREATMENT))
    paper["direction"]["palette"] = {"bg": "#f4ecdd", "fg": "#17130e"}

    def corner(background):
        dials = {"treatment": paper, "export": {"aspect": "16:9", "height": 720}}
        if background is not None:
            dials["background"] = background
        name = "said" if background else "silent"
        out = make(song, timed_text=timing, output=tmp_path / name / "k.mp4",
                   look=_look(tmp_path, **dials), workdir=tmp_path / f"wd-{name}")
        return subprocess.run(["ffmpeg", "-v", "error", "-ss", "0.2", "-i", out["output"],
                               "-frames:v", "1", "-vf", "crop=32:32:0:0,scale=1:1",
                               "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                              capture_output=True, check=True).stdout[0]

    assert corner(None) > 200  # the paper colour, not black
    assert corner({"kind": "none"}) < 24  # a Look that says none gets black
