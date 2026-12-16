"""A stored or fetched media file keeps an extension only when it is a media one.

The extension steers which demuxer ffmpeg uses, and a caller chooses it (a link's
path, an uploaded file's name): a ``.m3u8`` is read as an HLS playlist, which opens
the local files and URLs it names. So every place that names a media file goes
through one allowlist, :data:`muvid.footage.media_types.MEDIA_SUFFIXES`.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from muvid.footage import service
from muvid.footage.media_types import MEDIA_SUFFIXES
from muvid.footage.workspace import FootageWorkspace, _safe_ext
from tests.ffmpeg_support import needs_ffmpeg

PLAYLISTS = ("m3u8", "m3u", "ffconcat", "concat", "txt", "sdp", "pls")


@pytest.mark.parametrize("ext", PLAYLISTS)
def test_no_playlist_extension_is_a_media_one(ext):
    assert f".{ext}" not in MEDIA_SUFFIXES


@pytest.mark.parametrize("ext", PLAYLISTS)
def test_the_lowest_layer_never_names_a_file_with_one(ext):
    assert _safe_ext(ext) == ".bin"


def test_a_media_extension_is_kept():
    assert _safe_ext("MOV") == ".mov"
    assert service._ext_of("", "take.MP4", Path("x")) == "mp4"


def test_a_playlist_extension_falls_through_to_the_next_candidate():
    assert service._ext_of("m3u8", "song.wav", Path("x.m3u8")) == "wav"
    assert service._ext_of("m3u8", "list.m3u8", Path("x.m3u8")) == ""


def test_a_link_cannot_name_the_fetched_file():
    pytest.importorskip("fastmcp")
    from muvid.mcp.footage_tools import _url_ext

    assert _url_ext("https://example.test/a/song.m3u8", "") == ""
    assert _url_ext("https://example.test/a/song.m3u8", "mp3") == "mp3"
    assert _url_ext("https://example.test/a/take.MOV?dl=1", "mp4") == "mov"


@needs_ffmpeg
def test_an_upload_named_like_a_playlist_is_stored_as_media(tmp_path, monkeypatch):
    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path / "data"))
    fp = FootageWorkspace.for_email("u@x.com").create_project("a")
    song = tmp_path / "upload"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
         "sine=frequency=440:duration=1", "-f", "wav", str(song)],
        check=True,
    )  # fmt: skip
    service.set_song(fp, path=str(song), filename="song.m3u8")
    stored = fp.song_path()
    assert stored.suffix != ".m3u8" and stored.is_file()
