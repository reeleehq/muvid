"""The ASS renderer's BURN-IN path — document → libass → mp4 (muvid#97).

The document half (``scene_to_ass``) is covered by doctests. This is the other
half, the one #97 was filed about: it had never run anywhere, not because it was
skipped but because no test existed. It needs an ffmpeg built with libass, so it
guards with ``needs_ffmpeg_filter("subtitles")`` — and ``test_ci_extras_canary``
asserts that filter is present in CI, so a runner image that loses libass turns
this from "silently skipped" into a loud failure.

The assertion that matters is the frame check: a frame sampled while a cue is
on screen must contain ink, and a frame before any cue must not. ``verify_video``
passing on a black video would prove nothing.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.ffmpeg_support import needs_ffmpeg, needs_ffmpeg_filter

pytestmark = [needs_ffmpeg, needs_ffmpeg_filter("subtitles")]


def _sine(path: Path, seconds: float = 3.0) -> Path:
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
         f"sine=frequency=220:duration={seconds}", "-ac", "2", "-ar", "48000", str(path)],
        check=True,
    )
    return path


def _mean_luma(video: Path, at_s: float) -> float:
    """Mean grey level of one frame, 0..255, via a raw gray dump."""
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", str(at_s), "-i", str(video), "-frames:v", "1",
         "-f", "rawvideo", "-pix_fmt", "gray", "-"],
        check=True, capture_output=True,
    ).stdout
    return sum(raw) / max(1, len(raw))


def test_ass_burn_in_produces_ink_at_cue_time_and_none_before(tmp_path):
    from muvid.lyricvid import spec as S
    from muvid.lyricvid.render_ass import render
    from muvid.lyricvid.scene import Canvas, compile_scene
    from muvid.lyricvid.timed_text import from_words
    from muvid.visualize import verify_video

    audio = _sine(tmp_path / "song.wav")
    # one big word from 1.0 s to 2.5 s; nothing before 1.0 s
    tt = from_words([("HELLO", 1.0, 2.5)], duration=3.0)
    treatment = S.TreatmentSpec(
        direction=S.Direction(palette=S.Palette(bg="#000000", fg="#ffffff")),
        scenes=(S.Scene(archetype="one_word_centred", motion="cut",
                        timing=S.Timing(quantize_to="word", attack_s=0.0)),),
    )
    # 720p: verify_video applies YouTube's floor, and a burn-in test that had to
    # special-case that check would be testing less than the real path does.
    scene = compile_scene(treatment, tt, canvas=Canvas(width=1280, height=720, fps=24))

    out = tmp_path / "out.mp4"
    result = render(scene, audio=audio, output=out, workdir=tmp_path / "wd")

    assert result.output == out and out.exists()
    ass = result.artifacts.get("ass")
    assert ass is not None and Path(ass).exists(), "the .ass side artifact is a deliverable"
    assert "HELLO" in Path(ass).read_text(encoding="utf-8")

    checks = verify_video(out, audio=audio)
    failures = [c for c in checks if not c.ok] if hasattr(checks[0], "ok") else []
    assert not failures, failures

    dark = _mean_luma(out, 0.4)   # before the cue
    lit = _mean_luma(out, 1.7)    # mid-cue
    assert dark < 4.0, f"pre-cue frame is not black: mean luma {dark:.1f}"
    assert lit > dark + 3.0, (
        f"the cue left no ink on the frame: luma before={dark:.1f} during={lit:.1f}. "
        "libass ran but drew nothing — check the .ass Style/Dialogue or font fallback."
    )


def test_ass_burn_in_records_a_font_substitution_honestly(tmp_path):
    """Asking for a font the system lacks must not fail — and must not lie."""
    from muvid.lyricvid import spec as S
    from muvid.lyricvid.render_ass import render
    from muvid.lyricvid.scene import Canvas, compile_scene
    from muvid.lyricvid.timed_text import from_words

    audio = _sine(tmp_path / "song.wav", 1.5)
    tt = from_words([("x", 0.2, 1.0)], duration=1.5)
    treatment = S.TreatmentSpec(
        direction=S.Direction(typography=S.Typography(family="No Such Font 9000")),
    )
    scene = compile_scene(treatment, tt, canvas=Canvas(width=320, height=180, fps=12))
    result = render(scene, audio=audio, output=tmp_path / "o.mp4", workdir=tmp_path / "wd")
    assert result.meta.get("font_requested") == "No Such Font 9000"
    assert result.meta.get("font") and result.meta["font"] != "No Such Font 9000"


def test_render_refuses_a_font_that_would_draw_boxes_before_encoding(tmp_path):
    """muvid#405: tofu passed verify_video; now nothing is encoded."""
    from muvid.lyricvid import spec as S
    from muvid.lyricvid.render_ass import FontCoverageError, render
    from muvid.lyricvid.scene import Canvas, compile_scene
    from muvid.lyricvid.timed_text import from_words

    audio = _sine(tmp_path / "song.wav", 1.5)
    tt = from_words([("跑步", 0.2, 1.0)], duration=1.5)
    scene = compile_scene(S.TreatmentSpec(), tt, canvas=Canvas(width=320, height=180, fps=12))
    out = tmp_path / "o.mp4"
    with pytest.raises(FontCoverageError):
        render(scene, audio=audio, output=out, workdir=tmp_path / "wd", covers=lambda *_: False)
    assert not out.exists()


# --------------------------------------------------------------------------
# muvid#457: a background (image or video) instead of the flat colour
# --------------------------------------------------------------------------


def _clip(path: Path, seconds: float = 3.0, size: str = "640x480") -> Path:
    """An invented 4:3 test clip, so the cover-and-crop to 16:9 is exercised."""
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
         f"testsrc2=size={size}:rate=25:duration={seconds}",
         "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )
    return path


def _two_line_scene(duration: float):
    from muvid.lyricvid import spec as S
    from muvid.lyricvid.scene import Canvas, compile_scene
    from muvid.lyricvid.timed_text import from_words

    tt = from_words(
        [("paper", 0.5, 0.9), ("boats", 0.9, 1.4), ("and", 2.2, 2.5), ("rain", 2.5, 3.2)],
        duration=duration,
    )
    treatment = S.TreatmentSpec(scenes=(S.Scene(archetype="karaoke_wipe", motion="wipe"),))
    return compile_scene(treatment, tt, canvas=Canvas(width=1280, height=720, fps=24))


def _size(video: Path) -> tuple[int, int]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "csv=p=0", str(video)],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    w, h = out.split(",")
    return int(w), int(h)


@pytest.mark.parametrize("kind", ["video", "image"])
def test_ass_burn_over_a_background_keeps_the_song_length_and_canvas(tmp_path, kind):
    import pysubs2

    from muvid.lyricvid.render_ass import render
    from muvid.visualize import verify_video
    from muvid.visualize.ffmpeg import media_duration

    # the song is LONGER than the clip, so the clip must loop to cover it
    audio = _sine(tmp_path / "song.wav", seconds=5.0)
    clip = _clip(tmp_path / "bg.mp4")
    if kind == "image":
        still = tmp_path / "bg.png"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(clip), "-frames:v", "1",
                        str(still)], check=True)
        background = still
    else:
        background = clip
    scene = _two_line_scene(5.0)

    out = tmp_path / "out.mp4"
    result = render(scene, audio=audio, output=out, workdir=tmp_path / "wd",
                    background=background)

    assert abs(media_duration(out) - media_duration(audio)) < 0.1
    assert _size(out) == (1280, 720)
    checks = verify_video(out, audio=audio, expected_canvas=(1280, 720))
    assert all(checks), [f"{c.name}: {c.detail}" for c in checks if not c]
    style = pysubs2.load(str(result.artifacts["ass"])).styles["Lyric"]
    assert style.outline > 0, "words over footage need an outline (muvid#457)"
    assert result.meta["background"] == background.name and result.meta["scrim"] > 0
    # the picture is not the flat colour: the background reached the frame
    assert _mean_luma(out, 4.5) > 20.0


def test_flat_render_meta_and_ass_are_unchanged_without_a_background(tmp_path):
    import pysubs2

    from muvid.lyricvid.render_ass import render

    audio = _sine(tmp_path / "song.wav", seconds=4.0)
    result = render(_two_line_scene(4.0), audio=audio, output=tmp_path / "o.mp4",
                    workdir=tmp_path / "wd")
    assert "background" not in result.meta
    assert pysubs2.load(str(result.artifacts["ass"])).styles["Lyric"].outline == 0


def test_a_missing_background_fails_before_encoding(tmp_path):
    from muvid.lyricvid.render_ass import render

    audio = _sine(tmp_path / "song.wav", seconds=2.0)
    with pytest.raises(FileNotFoundError, match="background"):
        render(_two_line_scene(2.0), audio=audio, output=tmp_path / "o.mp4",
               workdir=tmp_path / "wd", background=tmp_path / "nope.mp4")
    assert not (tmp_path / "o.mp4").exists()


def test_a_playlist_background_is_refused_not_followed(tmp_path):
    """A concat list names OTHER files for ffmpeg to open: a background is never one."""
    from muvid.lyricvid.render_ass import render

    audio = _sine(tmp_path / "song.wav", seconds=2.0)
    clip = _clip(tmp_path / "real.mp4", seconds=1.0)
    listing = tmp_path / "bg.txt"
    listing.write_text(f"ffconcat version 1.0\nfile '{clip}'\n")
    with pytest.raises(ValueError, match="neither an image nor a video|not a picture or a video"):
        render(_two_line_scene(2.0), audio=audio, output=tmp_path / "o.mp4",
               workdir=tmp_path / "wd", background=listing)
    assert not (tmp_path / "o.mp4").exists()


def test_an_svg_background_is_refused_even_by_its_extension(tmp_path):
    """image2 picks its decoder by extension: an .svg must not reach librsvg (muvid#461)."""
    from muvid.lyricvid.render_ass import _is_still

    svg = tmp_path / "bg.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8">'
                   '<rect width="8" height="8" fill="red"/></svg>')
    with pytest.raises(ValueError):
        _is_still(svg)


def test_an_extensionless_picture_is_a_still(tmp_path):
    """A fetched background has no extension; ffmpeg reads it through png_pipe."""
    from muvid.lyricvid.render_ass import _is_still

    bare = tmp_path / "background"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "color=red:s=64x48", "-frames:v", "1", "-f", "image2", "-c:v", "png",
                    str(bare)], check=True)
    assert _is_still(bare) is True


def test_the_burn_reads_with_the_demuxer_the_probe_accepted(tmp_path):
    """No second detection: what was checked is what is read (muvid#461 review)."""
    from muvid.lyricvid.render_ass import _background_input
    from muvid.lyricvid.scene import Canvas

    clip = _clip(tmp_path / "bg.mp4", seconds=1.0)
    args = _background_input(clip, canvas=Canvas(width=64, height=48, fps=24), song_s=2.0)
    assert args[:2] == ["-f", "mov"]
    assert args[args.index("-protocol_whitelist") + 1] == "file"
