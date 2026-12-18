"""The MCP lyric render tool takes a Look background, every kind (muvid#470).

Fetching is stubbed to a copy of a LOCAL file named by the link (as in
``test_lyricvid_mcp_tools``); the strictness of the real fetch is
``test_lyricvid_remote_background``'s. A ``source`` runs against a fake provider.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

fastmcp = pytest.importorskip("fastmcp")

from muvid.mcp import identity  # noqa: E402
from muvid.mcp.workspace import VisualizerWorkspace  # noqa: E402

from tests.ffmpeg_support import needs_ffmpeg_filter  # noqa: E402

pytestmark = [needs_ffmpeg_filter("subtitles")]

LINK = "https://example.test/"
LYRICS = "river runs deep\nfire burns bright\n"


def _ff(*args):
    subprocess.run(["ffmpeg", "-y", "-v", "error", *args], check=True)


@pytest.fixture
def media(tmp_path):
    wav = tmp_path / "song.wav"
    _ff("-f", "lavfi", "-i", "sine=frequency=220:duration=4", "-ac", "2", "-ar", "48000", str(wav))
    imgs = []
    for i, c in enumerate(("red", "blue")):
        p = tmp_path / f"i{i}.png"
        _ff("-f", "lavfi", "-i", f"color=c={c}:s=160x90", "-frames:v", "1", str(p))
        imgs.append(p)
    vid = tmp_path / "v.mp4"
    _ff("-f", "lavfi", "-i", "testsrc=s=160x90:r=12:d=6", "-pix_fmt", "yuv420p", str(vid))
    lyr = tmp_path / "l.txt"
    lyr.write_text(LYRICS, encoding="utf-8")
    srt = tmp_path / "l.srt"
    srt.write_text(
        "1\n00:00:00,300 --> 00:00:01,500\nriver runs deep\n\n"
        "2\n00:00:02,000 --> 00:00:03,500\nfire burns bright\n",
        encoding="utf-8",
    )
    return {"wav": wav, "imgs": imgs, "vid": vid, "srt": srt}


@pytest.fixture
def tool(tmp_path, monkeypatch):
    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path / "data"))

    def fake(url, dest, *, label, kind=None):
        src = tmp_path / url.rsplit("/", 1)[1] if url.startswith(LINK) else Path(url)
        if not src.exists():
            raise FileNotFoundError(url)
        dest = Path(dest).with_suffix(src.suffix)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        return dest

    import muvid.mcp._look_background as lb
    import muvid.mcp.lyricvid_tools as lt

    monkeypatch.setattr(lt, "_resolve_input", fake)
    monkeypatch.setattr(lb, "_resolve_input", fake)
    with identity.use_email("tester@example.com"):
        VisualizerWorkspace.for_email("tester@example.com").create_project("p1", title="t")
        yield lt


def _render(lt, media, background, **kw):
    return lt.render_lyric_video(
        "p1", audio=str(media["wav"]), subtitles=str(media["srt"]),
        background=background, width=320, height=180, fps=10, renderer="ass", **kw,
    )


def _ok(meta):
    assert Path(meta["video"]).stat().st_size > 0
    return meta["background"]


def test_colour(tool, media):
    _ok(_render(tool, media, {"kind": "colour", "colour": "#102030"}))


def test_image(tool, media):
    _ok(_render(tool, media, {"kind": "image", "ref": LINK + "i0.png"}))


def test_kenburns(tool, media):
    bg = _ok(_render(tool, media, {"kind": "kenburns", "refs": [LINK + "i0.png", LINK + "i1.png"]}))
    assert bg["kind"] == "kenburns" and bg["plan"] is None


def test_video_span_and_play_once(tool, media):
    _ok(_render(tool, media, {"kind": "video", "ref": LINK + "v.mp4", "in": 1, "out": 3}))
    _ok(_render(tool, media, {"kind": "video", "ref": LINK + "v.mp4", "loop": False}))


def test_clips(tool, media):
    clips = [
        {"ref": LINK + "v.mp4", "in": 0, "out": 3, "credit": {"licence": "CC0", "title": "a"}},
        {"ref": LINK + "v.mp4", "in": 2, "out": 5, "credit": {"licence": "CC0", "title": "b"}},
    ]
    bg = _ok(_render(tool, media, {"kind": "clips", "clips": clips}))
    assert {c["title"] for c in bg["credits"]} == {"a", "b"}


@pytest.fixture
def fake_provider(media):
    from muvid.backgrounds import source as src

    class P:
        def search(self, query, *, media_kind=None, media=None, n=1, min_duration_s=None, **_):
            if media != "video":
                return []
            return [
                src.Candidate(
                    provider="fakep", id=f"c{i}", media="video", path=str(media_vid),
                    credit={"licence": "CC0", "title": f"clip {i}"}, query=query,
                )
                for i in range(3)
            ]

    media_vid = media["vid"]
    old = dict(src.providers)
    src.register_provider("fakep", lambda entry, base: P())
    yield "fakep"
    src.providers.clear()
    src.providers.update(old)


def test_source_returns_plan_and_credits(tool, media, fake_provider):
    meta = _render(tool, media, {"kind": "source", "providers": [{"name": fake_provider}]})
    bg = _ok(meta)
    assert bg["plan"] and bg["credits"] and bg["credits_file"]
    proj = VisualizerWorkspace.for_email("tester@example.com").open_project("p1")
    assert (Path(proj.root) / bg["plan"]).exists()
    assert not any(str(proj.root) in json.dumps(v) for v in (bg["plan"], bg["notes"]))


def test_a_keyed_provider_is_unavailable_without_its_key(tool, media, monkeypatch):
    from fastmcp.exceptions import ToolError

    for k in ("PEXELS_API_KEY", "PIXABAY_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    from muvid.backgrounds import source as src

    src.register_provider("pexels", lambda e, b: None, unavailable=lambda: "no PEXELS_API_KEY")
    with pytest.raises(ToolError, match="no provider in this source is available"):
        _render(tool, media, {"kind": "source", "providers": [{"name": "pexels"}]})


def test_the_folder_provider_is_refused(tool, media):
    from fastmcp.exceptions import ToolError

    bg = {"kind": "source", "providers": [{"name": "folder", "ref": "x", "licence": "CC0"}]}
    with pytest.raises(ToolError, match="folder"):
        _render(tool, media, bg)


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "image"},
        {"kind": "image", "ref": "/etc/passwd"},
        {"kind": "image", "ref": "../x.png"},
        {"kind": "kenburns", "refs": []},
        {"kind": "nope"},
    ],
)
def test_a_background_that_is_not_a_look_background_is_refused(tool, media, bad):
    from fastmcp.exceptions import ToolError

    with pytest.raises(ToolError, match="Look background"):
        _render(tool, media, bad)


def test_web_renderer_refuses_a_background_object(tool, media):
    from fastmcp.exceptions import ToolError

    with pytest.raises(ToolError, match="ass renderer"):
        tool.render_lyric_video(
            "p1", audio=str(media["wav"]), subtitles=str(media["srt"]),
            background={"kind": "colour", "colour": "#000000"}, renderer="web",
        )
