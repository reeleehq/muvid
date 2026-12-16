"""A lyric video's background over MCP (muvid#461).

A background reaches ffmpeg's demuxer, so the fetch is STRICT where other media
kinds are permissive: ``x-muvid-kind: visual`` passes only bytes recognised as an
image or a video. The shapes that matter are the ones graze does not refuse on its
own: an HLS playlist and an ffconcat list (unrecognised text) and an SVG (which
graze calls an image) can all name OTHER files for ffmpeg or librsvg to open.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from muvid.mcp import _fetch

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 600
MP4 = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 600
WEBM = b"\x1a\x45\xdf\xa3" + b"\x00" * 600


def _through(payload: bytes, *, chunk: int = 64) -> bytes:
    chunks = [payload[i : i + chunk] for i in range(0, len(payload), chunk)]
    return b"".join(_fetch._kind_guarded(iter(chunks), "visual", "https://example.test/bg"))


@pytest.mark.parametrize("payload", [PNG, MP4, WEBM], ids=["png", "mp4", "webm"])
def test_a_picture_or_a_video_passes_whole(payload):
    assert _through(payload) == payload


@pytest.mark.parametrize(
    "payload",
    [
        b"#EXTM3U\n#EXTINF:10,\n/some/other/file.ts\n",
        b"ffconcat version 1.0\nfile 'another.mp4'\n",
        b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg">'
        b'<image href="file:///elsewhere.png"/></svg>',
        b"<!doctype html><html><body>sign in</body></html>",
        b"PK\x03\x04" + b"\x00" * 100,
        b"ID3" + b"\x00" * 100,
    ],
    ids=["hls", "ffconcat", "svg", "html", "zip", "mp3"],
)
def test_anything_else_is_refused_before_a_byte_escapes(payload):
    escaped: list[bytes] = []
    with pytest.raises(_fetch.FetchError, match="expected an image or a video"):
        for chunk in _fetch._kind_guarded(
            iter([payload]), "visual", "https://example.test/bg"
        ):
            escaped.append(chunk)
    assert escaped == []


def test_a_short_payload_is_judged_on_what_there_is():
    assert _through(PNG[:16], chunk=4) == PNG[:16]


def test_the_manifest_declares_background_visual_and_scrim_matches_the_renderer():
    from muvid.lyricvid.manifest import LYRIC_VIDEO
    from muvid.lyricvid.render_ass import SCRIM_OPACITY
    from muvid.subgenres._schema import MEDIA_KINDS, declared_media_kind

    assert "visual" in MEDIA_KINDS
    assert declared_media_kind("background", LYRIC_VIDEO.inputs) == "visual"
    assert LYRIC_VIDEO.params_schema["properties"]["scrim"]["default"] == SCRIM_OPACITY


def test_the_mcp_tool_fetches_background_as_visual(monkeypatch, tmp_path):
    pytest.importorskip("fastmcp")
    from muvid.mcp import lyricvid_tools as lt

    class _Proj:
        root = str(tmp_path)
        render_stem = "lyric"

        def new_render_dir(self, rid):
            d = tmp_path / "renders" / rid
            d.mkdir(parents=True)
            return d

        def write_render_meta(self, rid, meta):
            pass

    fetched: dict[str, str] = {}

    def fake_resolve(url, dest, *, label, kind=None):
        fetched[label] = kind
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(b"x")
        return Path(dest)

    seen: dict = {}

    def fake_render(audio, output, **kw):
        seen.update(kw)
        return {"output": output, "meta": {}, "artifacts": {}}

    monkeypatch.setattr(lt, "_project", lambda pid: _Proj())
    monkeypatch.setattr(lt, "_resolve_input", fake_resolve)
    monkeypatch.setattr(lt._lv, "render_lyric_video", fake_render)
    monkeypatch.setattr(lt, "_download_claim", lambda *a: {})
    monkeypatch.setattr("muvid.lyricvid.render_ass.probe_background",
                        lambda path: ("png_pipe", True))
    lt.render_lyric_video("p1", audio="https://example.test/a.wav",
                          background="https://example.test/bg.mp4", scrim=0.3,
                          renderer="ass")
    assert fetched["background"] == "visual"
    assert seen["background"].endswith("background") and seen["scrim"] == 0.3


@pytest.mark.parametrize("kw,match", [({"scrim": 2}, "scrim"), ({"renderer": "web"}, "ass")])
def test_the_mcp_tool_refuses_a_bad_scrim_or_the_web_renderer(kw, match):
    pytest.importorskip("fastmcp")
    from fastmcp.exceptions import ToolError

    from muvid.mcp import lyricvid_tools as lt

    with pytest.raises(ToolError, match=match):
        lt.render_lyric_video("p1", audio="https://example.test/a.wav",
                              background="https://example.test/bg.png", **kw)


def test_the_mcp_tool_refuses_an_unreadable_background_before_rendering(monkeypatch, tmp_path):
    pytest.importorskip("fastmcp")
    from fastmcp.exceptions import ToolError

    from muvid.mcp import lyricvid_tools as lt

    class _Proj:
        root = str(tmp_path)

    def fake_resolve(url, dest, *, label, kind=None):
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(b"not a picture")
        return Path(dest)

    def refuse(path):
        raise ValueError("no picture")

    rendered = []
    monkeypatch.setattr(lt, "_project", lambda pid: _Proj())
    monkeypatch.setattr(lt, "_resolve_input", fake_resolve)
    monkeypatch.setattr(lt._lv, "render_lyric_video", lambda *a, **k: rendered.append(1))
    monkeypatch.setattr("muvid.lyricvid.render_ass.probe_background", refuse)
    with pytest.raises(ToolError, match="background refused"):
        lt.render_lyric_video("p1", audio="https://example.test/a.wav",
                              background="https://example.test/bg.png")
    assert rendered == []
