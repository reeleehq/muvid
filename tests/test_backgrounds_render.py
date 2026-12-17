"""Tests for ``muvid.backgrounds.render`` (muvid#468): a Look background to what the burn takes.

Plans are checked without rendering (fake camera, no burns); a few tiny real renders
(160x96, 10 fps, a few seconds) check that the video is exactly as long as the song.
"""

from __future__ import annotations

import importlib.util
import math
import subprocess
from pathlib import Path

import pytest

from muvid.backgrounds.render import (
    CLIPS_CROSSFADE_S,
    KENBURNS_KEYFRAMES,
    Materialized,
    background_plan,
    materialize,
)
from tests.ffmpeg_support import needs_ffmpeg

W, H, FPS = 160, 96, 10
FRAME_S = 1 / FPS


def _ff(*args) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *map(str, args)],
        check=True,
    )


@pytest.fixture
def media(tmp_path: Path) -> Path:
    """Tiny media: two 4 s clips, a 3 s clip, two PNGs, an SVG, a playlist, a sine song."""
    for name, secs in (("a.mp4", 4), ("b.mp4", 4), ("c.mp4", 3)):
        _ff(
            "-f", "lavfi", "-i", f"testsrc=size=160x90:rate=10:duration={secs}",
            "-pix_fmt", "yuv420p", "-c:v", "libx264", tmp_path / name,
        )  # fmt: skip
    for name, colour in (("one.png", "red"), ("two.png", "blue")):
        _ff(
            "-f",
            "lavfi",
            "-i",
            f"color={colour}:size=160x90",
            "-frames:v",
            1,
            tmp_path / name,
        )
    _ff("-f", "lavfi", "-i", "sine=frequency=330:duration=12", tmp_path / "song.wav")
    (tmp_path / "x.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"/>'
    )
    (tmp_path / "list.m3u8").write_text("#EXTM3U\n#EXTINF:1,\na.mp4\n#EXT-X-ENDLIST\n")
    return tmp_path


def _mat(bg, base, *, duration, workdir, **kw) -> Materialized:
    return materialize(
        bg, base=base, width=W, height=H, fps=FPS, duration=duration,
        audio=(base or workdir) / "song.wav", workdir=workdir, **kw,
    )  # fmt: skip


def _dur(path: Path) -> float:
    from muvid.visualize.ffmpeg import media_duration

    return media_duration(path)


def _fake_camera(index, *, style, seed, zoom):
    """A pure camera: panel ``index`` moves from x=0 to x=0.1*index at size 0.8."""
    return (lambda t: (0.1 * index * t, 0.05, 0.8, 0.8)), (
        "fake note" if style == "wander" else None
    )


# ------------------------------------------------------------------ kinds without media


def test_none_is_black_and_colour_is_its_colour(tmp_path):
    for bg, want in (
        ({"kind": "none"}, "#000000"),
        ({"kind": "colour", "colour": "#112233"}, "#112233"),
    ):
        m = _mat(bg, tmp_path, duration=3, workdir=tmp_path / "w")
        assert (m.file, m.colour, m.credits) == (None, want, ())
        assert (
            background_plan(bg, base=tmp_path, width=W, height=H, fps=FPS, duration=3)
            is None
        )


def test_source_is_a_request_not_media(tmp_path):
    with pytest.raises(ValueError, match="resolve_background"):
        _mat(
            {"kind": "source", "providers": [{"name": "x"}]},
            tmp_path,
            duration=3,
            workdir=tmp_path,
        )


def test_unknown_kind_is_named(tmp_path):
    with pytest.raises(ValueError, match="'hologram'"):
        _mat({"kind": "hologram"}, tmp_path, duration=3, workdir=tmp_path)


# ------------------------------------------------------------------ image


@needs_ffmpeg
def test_image_resolves_against_base_with_its_scrim(media):
    m = _mat(
        {"kind": "image", "ref": "one.png", "scrim": 0.3},
        media,
        duration=3,
        workdir=media / "w",
    )
    assert (m.file, m.scrim, m.colour) == (media / "one.png", 0.3, None)


def test_sha256_ref_and_missing_base_are_refused(tmp_path):
    for base in (tmp_path, None):
        with pytest.raises(ValueError, match="pass background=<path>"):
            _mat(
                {"kind": "image", "ref": "sha256:abc"},
                base,
                duration=3,
                workdir=tmp_path,
            )
    with pytest.raises(ValueError, match="pass background=<path>"):
        _mat({"kind": "image", "ref": "one.png"}, None, duration=3, workdir=tmp_path)


@needs_ffmpeg
def test_svg_is_refused_by_the_probe(media):
    with pytest.raises(ValueError):
        _mat({"kind": "image", "ref": "x.svg"}, media, duration=3, workdir=media / "w")


# ------------------------------------------------------------------ video


@needs_ffmpeg
def test_looping_video_with_no_span_is_the_file_itself(media):
    bg = {"kind": "video", "ref": "a.mp4", "scrim": 0.2}
    m = _mat(bg, media, duration=6, workdir=media / "w")
    assert (m.file, m.scrim) == (media / "a.mp4", 0.2)
    assert (
        background_plan(bg, base=media, width=W, height=H, fps=FPS, duration=6) is None
    )


@needs_ffmpeg
def test_video_out_before_in_is_refused(media):
    with pytest.raises(ValueError, match="must come after"):
        _mat(
            {"kind": "video", "ref": "a.mp4", "in": 3, "out": 1},
            media,
            duration=3,
            workdir=media / "w",
        )


@needs_ffmpeg
def test_video_loop_plan_restarts_at_in_and_ends_at_duration(media):
    bg = {"kind": "video", "ref": "a.mp4", "in": 1, "out": 3}
    plan = background_plan(bg, base=media, width=W, height=H, fps=FPS, duration=5)
    assert [(s.start, s.end) for s in plan.slots] == [
        (0.0, 2.0),
        (2.0, 4.0),
        (4.0, 5.0),
    ]
    assert {s.tiles[0].source_in for s in plan.slots} == {1.0}
    assert {s.transition for s in plan.slots} == {"cut"}


@needs_ffmpeg
def test_video_loop_false_renders_to_duration_and_holds_the_last_frame(media):
    bg = {
        "kind": "video",
        "ref": "a.mp4",
        "in": 0.5,
        "out": 2.5,
        "loop": False,
        "scrim": 0.1,
    }
    plan = background_plan(
        bg, base=media, width=W, height=H, fps=FPS, duration=5, workdir=media / "w"
    )
    assert [(s.start, s.end) for s in plan.slots] == [(0.0, 2.0), (2.0, 5.0)]
    assert plan.media[plan.slots[1].tiles[0].media].kind == "photo"
    m = _mat(bg, media, duration=5, workdir=media / "w")
    assert m.scrim == 0.1
    assert abs(_dur(m.file) - 5) <= FRAME_S


@needs_ffmpeg
def test_video_loop_true_with_a_span_renders_to_duration(media):
    m = _mat(
        {"kind": "video", "ref": "a.mp4", "in": 1, "out": 3},
        media,
        duration=5,
        workdir=media / "w",
    )
    assert abs(_dur(m.file) - 5) <= FRAME_S


# ------------------------------------------------------------------ kenburns


@needs_ffmpeg
def test_kenburns_plan_has_ceil_slots_and_the_fake_cameras_windows(media):
    bg = {"kind": "kenburns", "refs": ["one.png", "two.png"], "seconds_per_image": 3}
    plan = background_plan(
        bg,
        base=media,
        width=W,
        height=H,
        fps=FPS,
        duration=7,
        kenburns_path=_fake_camera,
    )
    assert len(plan.slots) == math.ceil(7 / 3) == 3
    assert [s.end - s.start for s in plan.slots] == [3.0, 3.0, 1.0]
    assert [plan.media[s.tiles[0].media].path.rsplit("/", 1)[1] for s in plan.slots] == [
        "one.png", "two.png", "one.png",
    ]  # fmt: skip
    for k, s in enumerate(plan.slots):
        path = s.tiles[0].path
        assert len(path) == KENBURNS_KEYFRAMES
        length = s.end - s.start
        for j, kf in enumerate(path):
            t = j / (KENBURNS_KEYFRAMES - 1)
            assert kf.t == pytest.approx(t * length)
            assert (kf.window.x, kf.window.y, kf.window.size) == pytest.approx(
                (0.1 * (k + 1) * t, 0.05, 0.8)
            )
    assert [s.transition for s in plan.slots] == ["cut", "fade", "fade"]


@needs_ffmpeg
def test_kenburns_camera_note_is_carried_once(media):
    bg = {
        "kind": "kenburns",
        "refs": ["one.png"],
        "seconds_per_image": 4,
        "path": {"style": "wander", "seed": 3},
    }
    m = _mat(bg, media, duration=6, workdir=media / "w", kenburns_path=_fake_camera)
    assert m.notes == ("fake note",)
    assert abs(_dur(m.file) - 6) <= FRAME_S


@needs_ffmpeg
def test_kenburns_refuses_a_video_ref(media):
    with pytest.raises(ValueError, match="takes pictures"):
        background_plan(
            {"kind": "kenburns", "refs": ["a.mp4"]},
            base=media, width=W, height=H, fps=FPS, duration=3,
        )  # fmt: skip


@needs_ffmpeg
@pytest.mark.skipif(
    importlib.util.find_spec("burns") is None, reason="burns not installed"
)
def test_kenburns_real_burns_renders_to_duration(media):
    bg = {
        "kind": "kenburns",
        "refs": ["one.png", "two.png"],
        "seconds_per_image": 3,
        "scrim": 0.4,
    }
    m = _mat(bg, media, duration=7, workdir=media / "w")
    assert m.scrim == 0.4
    assert abs(_dur(m.file) - 7) <= FRAME_S


@pytest.mark.skipif(
    importlib.util.find_spec("burns") is None, reason="burns not installed"
)
def test_burns_path_wander_falls_back_with_a_note_on_a_burns_without_it(monkeypatch):
    import burns

    from muvid.backgrounds.render import burns_path

    real = burns.ken_burns_path

    def no_wander(index, *, style="push", zoom=1.18, output_aspect=None, image_aspect=None):
        assert style != "wander"  # the fallback never asks this burns for wander
        return real(index, style=style, zoom=zoom, output_aspect=output_aspect,
                    image_aspect=image_aspect)

    monkeypatch.setattr(burns, "ken_burns_path", no_wander)
    camera, note = burns_path(1, style="wander", seed=1, zoom=1.1)
    assert "reeleehq/burns#52" in note and "'push'" in note
    x, y, w, h = camera(0.5)
    assert w == pytest.approx(h) and 0 <= x <= 1 - w + 1e-9


# ------------------------------------------------------------------ clips


def _credit(n):
    return {"licence": "CC0", "title": f"t{n}", "author": "someone"}


@needs_ffmpeg
def test_clips_plan_restarts_and_stays_inside_each_clips_span(media):
    clips = [
        {"ref": "a.mp4", "in": 0.5, "out": 3.5, "credit": _credit(1)},
        {"ref": "b.mp4", "credit": _credit(2)},
    ]
    plan = background_plan(
        {"kind": "clips", "clips": clips},
        base=media,
        width=W,
        height=H,
        fps=FPS,
        duration=14,
    )
    refs = [plan.media[s.tiles[0].media].path.rsplit("/", 1)[1] for s in plan.slots]
    assert refs[:4] == ["a.mp4", "b.mp4", "a.mp4", "b.mp4"]  # the list started again
    assert plan.slots[-1].end == pytest.approx(14)
    assert [s.start for s in plan.slots[1:]] == pytest.approx(
        [s.end for s in plan.slots[:-1]]
    )
    blend = round(CLIPS_CROSSFADE_S * FPS)
    for i, s in enumerate(plan.slots):
        lo_in, hi_out = (0.5, 3.5) if refs[i] == "a.mp4" else (0.0, 4.0)
        n_in = round(s.transition_s * FPS)
        assert n_in <= blend and n_in % 2 == 0  # capped by the shorter neighbour
        seek = s.tiles[0].source_in
        n_out = (
            round(plan.slots[i + 1].transition_s * FPS)
            if i + 1 < len(plan.slots)
            else 0
        )
        read_from = seek - n_in / 2 / FPS
        read_to = seek + ((s.end - s.start) * FPS + n_out / 2) / FPS
        assert read_from >= lo_in - 1e-9 and read_to <= hi_out + 1e-9


@needs_ffmpeg
def test_clips_credits_are_merged_per_ref_with_used_seconds(media):
    clips = [
        {"ref": "a.mp4", "credit": _credit(1)},
        {
            "ref": "b.mp4",
            "in": 1,
            "credit": {"licence": "CC-BY-4.0", "source_url": "https://example.test/b"},
        },
    ]
    m = _mat(
        {"kind": "clips", "clips": clips, "scrim": 0.5},
        media,
        duration=11,
        workdir=media / "w",
    )
    assert m.scrim == 0.5
    by_title = {c.get("title", c["licence"]): c for c in m.credits}
    assert len(m.credits) == 2
    a, b = by_title["t1"], by_title["CC-BY-4.0"]
    assert a["author"] == "someone" and b["source_url"] == "https://example.test/b"
    assert a["used_s"] == [
        [0.0, 4.0]
    ]  # a played twice, over the same span, merged into one
    assert b["used_s"] == [[1.0, 4.0]]
    assert abs(_dur(m.file) - 11) <= FRAME_S


@needs_ffmpeg
def test_clips_a_still_among_them_gets_a_slow_zoom(media):
    clips = [
        {"ref": "one.png", "out": 3, "credit": _credit(1)},
        {"ref": "a.mp4", "credit": _credit(2)},
    ]
    plan = background_plan(
        {"kind": "clips", "clips": clips},
        base=media,
        width=W,
        height=H,
        fps=FPS,
        duration=6,
    )
    tile = plan.slots[0].tiles[0]
    assert (
        tile.motion == "zoom_in"
        and tile.path[0].window.size > tile.path[-1].window.size
    )
    assert plan.slots[0].end - plan.slots[0].start == pytest.approx(3.0)


@needs_ffmpeg
def test_clips_with_a_playlist_are_refused_by_the_probe(media):
    clips = [{"ref": "list.m3u8", "credit": _credit(1)}]
    with pytest.raises(ValueError):
        background_plan(
            {"kind": "clips", "clips": clips},
            base=media,
            width=W,
            height=H,
            fps=FPS,
            duration=3,
        )


@needs_ffmpeg
def test_clips_real_render_matches_duration_with_a_short_last_slot(media):
    clips = [
        {"ref": "c.mp4", "credit": _credit(1)},
        {"ref": "a.mp4", "credit": _credit(2)},
    ]
    m = _mat({"kind": "clips", "clips": clips}, media, duration=8, workdir=media / "w")
    assert abs(_dur(m.file) - 8) <= FRAME_S
    assert m.file == media / "w" / "background.mp4"


@pytest.mark.skipif(
    importlib.util.find_spec("burns") is None, reason="burns not installed"
)
def test_an_error_inside_a_burns_that_has_wander_is_not_hidden(monkeypatch):
    import burns

    from muvid.backgrounds.render import burns_path

    def broken(index, *, style="push", seed=0, zoom=1.18, zoom_max=1.12,
               output_aspect=None, image_aspect=None):
        raise ValueError("a bug in wander")

    monkeypatch.setattr(burns, "ken_burns_path", broken)
    with pytest.raises(ValueError, match="a bug in wander"):
        burns_path(1, style="wander", seed=1, zoom=1.1)


@pytest.mark.skipif(
    importlib.util.find_spec("burns") is None, reason="burns not installed"
)
def test_wander_is_burns_own_seeded_route_when_burns_has_it():
    import inspect

    import burns

    from muvid.backgrounds.render import burns_path

    if "seed" not in inspect.signature(burns.ken_burns_path).parameters:
        pytest.skip("this burns predates wander (burns>=0.0.34 has it)")
    a, note = burns_path(1, style="wander", seed=4, zoom=1.12)
    b, _ = burns_path(1, style="wander", seed=4, zoom=1.12)
    c, _ = burns_path(1, style="wander", seed=5, zoom=1.12)
    assert note is None
    ts = [i / 8 for i in range(9)]
    assert [a(t) for t in ts] == [b(t) for t in ts]  # seeded: the same route twice
    assert [a(t) for t in ts] != [c(t) for t in ts]
    for t in ts:
        x, y, w, h = a(t)
        assert 0 <= x <= 1 - w + 1e-9 and 0 <= y <= 1 - h + 1e-9
