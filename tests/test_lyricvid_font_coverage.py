"""A font that lacks the cues' glyphs must fail the render, not draw boxes (muvid#405).

Needs no fonts and no ffmpeg: fontconfig is faked through the two seams
(`_fontconfig_family`, the `covers` lister).
"""

from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from muvid.lyricvid import render_ass as R


def _scene(family: str, *texts: str):
    return NS(typography=NS(family=family), cues=tuple(NS(text=t) for t in texts))


def _fontconfig(monkeypatch, installed: set[str]):
    """fc-match answers the name when installed, else a Latin substitute (Arial)."""
    monkeypatch.setattr(
        R, "_fontconfig_family", lambda name: name if name in installed else "Arial"
    )


def _covers_only(*families: str, cjk: bool = True):
    """A lister: the given families cover everything; others only Latin-1."""

    def covers(family, codepoints):
        return family in families or all(cp < 0x100 for cp in codepoints)

    return covers


def test_cjk_cues_on_a_latin_resolution_fail_loudly_naming_both_families(monkeypatch):
    _fontconfig(monkeypatch, {"Arial", "DejaVu Sans"})
    with pytest.raises(R.FontCoverageError) as e:
        R._resolve_font_for_scene(_scene("PingFang SC", "跑步 游泳"), covers=_covers_only())
    assert "PingFang SC" in str(e.value) and "DejaVu Sans" in str(e.value)


def test_kana_with_a_latin_substitute_fails_too(monkeypatch):
    _fontconfig(monkeypatch, {"DejaVu Sans"})
    with pytest.raises(R.FontCoverageError):
        R._resolve_font_for_scene(_scene("Futura", "さくら"), covers=_covers_only())


def test_a_covering_installed_fallback_is_picked_and_the_request_reported(monkeypatch):
    _fontconfig(monkeypatch, {"Arial", "Noto Sans CJK SC"})
    family, requested = R._resolve_font_for_scene(
        _scene("PingFang SC", "跑步"), covers=_covers_only("Noto Sans CJK SC")
    )
    assert (family, requested) == ("Noto Sans CJK SC", "PingFang SC")


def test_a_family_that_covers_is_left_alone(monkeypatch):
    _fontconfig(monkeypatch, {"Heiti SC"})
    family, requested = R._resolve_font_for_scene(
        _scene("Heiti SC", "跑步"), covers=_covers_only("Heiti SC")
    )
    assert (family, requested) == ("Heiti SC", None)


def test_latin_text_is_never_checked(monkeypatch):
    _fontconfig(monkeypatch, {"DejaVu Sans"})

    def boom(*_):
        raise AssertionError("coverage must not be asked about ASCII text")

    assert R._resolve_font_for_scene(_scene("DejaVu Sans", "hello world"), covers=boom)[0] == "DejaVu Sans"


def test_without_fontconfig_the_caller_is_believed(monkeypatch):
    monkeypatch.setattr(R, "_fontconfig_family", lambda name: None)
    family, requested = R._resolve_font_for_scene(
        _scene("PingFang SC", "跑步"), covers=lambda *_: None
    )
    assert (family, requested) == ("PingFang SC", None)


def test_the_default_lister_builds_an_fc_list_charset_query(monkeypatch):
    seen = []

    class Proc:
        returncode, stdout = 0, "Noto Sans CJK SC\n"

    monkeypatch.setattr(R.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(R.subprocess, "run", lambda cmd, **kw: seen.append(cmd) or Proc())
    R._fontconfig_covers.cache_clear()
    assert R._fontconfig_covers("Noto Sans CJK SC", frozenset({0x8DD1, 0x6B65})) is True
    assert seen[0][:2] == ["fc-list", ":family=Noto Sans CJK SC:charset=6b65 8dd1"]
    R._fontconfig_covers.cache_clear()
