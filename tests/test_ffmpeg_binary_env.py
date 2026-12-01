"""``MUVID_FFMPEG`` / ``MUVID_FFPROBE`` point muvid at a specific binary (muvid#380)."""

import pytest

from muvid.visualize import ffmpeg as ff


def test_default_is_the_bare_name(monkeypatch):
    monkeypatch.delenv("MUVID_FFMPEG", raising=False)
    monkeypatch.delenv("MUVID_FFPROBE", raising=False)
    assert ff.binary("ffmpeg") == "ffmpeg" and ff.binary("ffprobe") == "ffprobe"


def test_env_overrides_each_tool_separately(monkeypatch):
    monkeypatch.setenv("MUVID_FFMPEG", "/x/ffmpeg7")
    monkeypatch.delenv("MUVID_FFPROBE", raising=False)
    assert ff.binary("ffmpeg") == "/x/ffmpeg7" and ff.binary("ffprobe") == "ffprobe"


def test_a_missing_override_is_refused_naming_it(monkeypatch):
    monkeypatch.setenv("MUVID_FFMPEG", "/no/such/ffmpeg")
    with pytest.raises(ff.FfmpegError, match="/no/such/ffmpeg"):
        ff.require_ffmpeg("ffmpeg")


def test_filters_are_cached_per_binary(monkeypatch):
    calls = []

    class P:
        stdout = " T.. zscale  V->V  scale\n"

    monkeypatch.setattr(ff, "_run_bounded", lambda cmd, **k: calls.append(cmd) or P())
    ff.filters_of.cache_clear()
    assert ff.filters_of("a") == {"zscale"} and ff.filters_of("a") == {"zscale"}
    ff.filters_of("b")
    assert [c[0] for c in calls] == ["a", "b"]


def test_find_ffmpeg_with_is_none_when_nothing_is_installed(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", None)  # import raises
    assert ff.find_ffmpeg_with("zscale") is None
