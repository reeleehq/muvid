"""What a gap shows (muvid#10's remaining sliver): the assembler's ``gap_fill`` seam.

Black stays the default and renders byte for byte as before; ``hold`` freezes the shot
beside a gap; ``visualizer`` draws the song's audio-reactive picture over it. In every
mode the song plays across the gap and the video is the edit's full length. The strict
path is unchanged: an EDL with an IMPLICIT hole is still refused by ``validate_edl``.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import replace

import numpy as np
import pytest

from muvid.footage.edl import (
    AssemblyCut,
    EdlEntry,
    FootageAlignment,
    Transition,
    derive_cuts,
    fill_gaps,
    validate_edl,
)
from muvid.footage.gap_fill import list_gap_fills

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="needs ffmpeg + ffprobe")

SONG_DUR = 20.0
FPS = 30
_A = FootageAlignment("A", 3.0, 0.9, 6.0, (3.0, 9.0))
_B = FootageAlignment("B", 9.0, 0.9, 8.0, (9.0, 17.0))
_PATHS = {"A": "/media/a.mp4", "B": "/media/b.mp4"}


def _cuts(entries, aligns=(_A, _B)):
    aligns = list(aligns)
    return derive_cuts(
        validate_edl(fill_gaps(entries, SONG_DUR), aligns, SONG_DUR), aligns, _PATHS
    )


def _record(monkeypatch):
    """Capture every ffmpeg invocation instead of running it."""
    import muvid.visualize.ffmpeg as F

    calls = []
    monkeypatch.setattr(F, "require_ffmpeg", lambda *a, **k: None)
    monkeypatch.setattr(F, "require_filter", lambda *a, **k: None)
    # The visuals module binds require_filter by name at import: stub its copy too, or
    # a visual's plan probes the real ffmpeg build (absent on a bare CI runner).
    import muvid.visualize.visuals as VV

    monkeypatch.setattr(VV, "require_filter", lambda *a, **k: None)
    monkeypatch.setattr(F, "probe", lambda *a, **k: {})
    monkeypatch.setattr(F, "run_ffmpeg", lambda args, **k: calls.append(list(args)))
    return calls


def _assemble(cuts, tmp_path, **kw):
    from muvid.footage.assemble import assemble_music_video

    return assemble_music_video(
        cuts, "/media/song.wav", str(tmp_path / "final.mp4"), **kw
    )


def _arg(args, flag):
    return args[args.index(flag) + 1]


# -- plan level (ffmpeg recorded, not run) -----------------------------------


def test_the_builtins_are_registered():
    assert list_gap_fills() == ["black", "hold", "visualizer"]


def test_black_is_the_default_and_renders_exactly_as_before(monkeypatch, tmp_path):
    cuts = _cuts([EdlEntry(3, 9, "A"), EdlEntry(9, 16, "B")])
    calls = _record(monkeypatch)
    _assemble(cuts, tmp_path)
    default = list(calls)
    calls.clear()
    _assemble(cuts, tmp_path, gap_fill="black")
    strip = lambda cs: [[a for a in c if ".parts-" not in a] for c in cs]  # noqa: E731
    assert strip(calls) == strip(default)
    assert any("color=black" in a for a in default[0]), "the head gap is black"


def test_an_edit_without_gaps_is_unchanged_by_any_filler(monkeypatch, tmp_path):
    whole = FootageAlignment("A", 0.0, 0.9, SONG_DUR, (0.0, SONG_DUR))
    cuts = _cuts([EdlEntry(0, 8, "A"), EdlEntry(8, SONG_DUR, "A")], aligns=[whole])
    calls = _record(monkeypatch)
    _assemble(cuts, tmp_path)
    black = list(calls)
    for fill in ("hold", "visualizer"):
        calls.clear()
        _assemble(cuts, tmp_path, gap_fill=fill)
        strip = lambda cs: [
            [a for a in c if ".parts-" not in a] for c in cs
        ]  # noqa: E731
        assert strip(calls) == strip(black), fill


def test_hold_freezes_the_previous_shot_and_the_head_holds_the_next(
    monkeypatch, tmp_path
):
    cuts = _cuts([EdlEntry(3, 9, "A"), EdlEntry(9, 16, "B")])
    gaps = [c for c in cuts if not c.clip_path]
    assert len(gaps) == 2  # [0, 3] and [16, 20]
    calls = _record(monkeypatch)
    _assemble(cuts, tmp_path, gap_fill="hold")

    parts, final = calls[:-1], calls[-1]
    assert len(parts) == len(cuts), "still one bounded ffmpeg per cut"
    assert not any("color=black" in a for c in parts for a in c)
    head, tail = parts[0], parts[-1]
    b = cuts[2]
    # Head gap: nothing before it, A after it — A's first output frame.
    # Tail gap: B's last output frame. Each replays the shot's own read and keeps it.
    for part, path, shot, index in (
        (head, _PATHS["A"], cuts[1], 0),
        (tail, _PATHS["B"], b, round(b.duration * FPS) - 1),
    ):
        assert _arg(part, "-i") == path
        assert float(_arg(part, "-ss")) == pytest.approx(shot.clip_in, abs=1e-6)
        assert float(_arg(part, "-t")) == pytest.approx(
            shot.duration + 1 / FPS, abs=1e-6
        )
        vf = _arg(part, "-vf")
        assert f"trim=start_frame={index}:end_frame={index + 1}," in vf
        assert "setpts=(PTS-STARTPTS)/" not in vf, "a freeze is not retimed"
        assert "tpad=stop=-1:stop_mode=clone" in _arg(part, "-vf")
        assert int(_arg(part, "-frames:v")) > 1
    # The song is muxed over the whole edit, whatever fills the gaps.
    assert float(_arg(final, "-t")) == pytest.approx(SONG_DUR, abs=1e-6)
    assert "1:a:0" in final


def test_a_held_frame_stays_put_across_a_blend(monkeypatch, tmp_path):
    """rate 0: the xfade's in-point arithmetic cannot walk the frozen frame forward."""
    from muvid.footage.assemble import _part_plan
    from muvid.footage.gap_fill import GapContext, hold_fill

    a = AssemblyCut(0.0, 4.0, "A", 1.0, "/media/a.mp4")
    gap = AssemblyCut(4.0, 8.0, "", 0.0, "", transition=Transition(0.5))
    held = hold_fill(
        GapContext(
            gap=gap,
            prev=a,
            next=None,
            index=1,
            song_path="/media/song.wav",
            edit_span=(0.0, 8.0),
            canvas=(64, 48),
            fps=FPS,
            workdir=tmp_path,
            crf=20,
            preset="veryfast",
        )
    )
    assert held.transition == Transition(0.5), "the gap's own entrance is kept"
    plan = _part_plan([a, held], FPS)
    frozen = a.clip_in  # the shot's own in-point; HeldFrame says which frame of it
    assert [p.kind for p in plan] == ["solo", "xfade", "solo"]
    assert plan[1].clip_in == pytest.approx(frozen)
    assert plan[2].clip_in == pytest.approx(frozen)


def test_visualizer_draws_the_gap_from_the_song_alone(monkeypatch, tmp_path):
    cuts = _cuts([EdlEntry(3, 9, "A"), EdlEntry(9, 16, "B")])
    calls = _record(monkeypatch)
    _assemble(cuts, tmp_path, gap_fill="visualizer")

    visuals = [c for c in calls if "-filter_complex" in c and "[vout]" in c]
    assert len(visuals) == 2, "one visual render per gap"
    for v in visuals:
        assert v.count("-i") == 1 and _arg(v, "-i") == "/media/song.wav"
        assert "atrim=start=" in _arg(v, "-filter_complex")
        assert "showcqt" in _arg(v, "-filter_complex")
    head_visual = visuals[0][-1]
    head_part = [c for c in calls if c not in visuals][0]
    assert _arg(head_part, "-i") == head_visual, "the gap renders from its visual"
    assert float(_arg(calls[-1], "-t")) == pytest.approx(SONG_DUR, abs=1e-6)


def test_an_unknown_filler_fails_before_any_encode(monkeypatch, tmp_path):
    cuts = _cuts([EdlEntry(3, 9, "A")], aligns=[_A])
    calls = _record(monkeypatch)
    with pytest.raises(ValueError, match="unknown gap_fill 'mauve'"):
        _assemble(cuts, tmp_path, gap_fill="mauve")
    assert calls == []


def test_a_custom_filler_plugs_in_and_must_keep_the_span(monkeypatch, tmp_path):
    cuts = _cuts([EdlEntry(3, 9, "A")], aligns=[_A])
    calls = _record(monkeypatch)
    _assemble(cuts, tmp_path, gap_fill=lambda ctx: replace(ctx.gap, clip_path="/x.png"))
    assert _arg(calls[0], "-i") == "/x.png"
    with pytest.raises(ValueError, match="must keep a gap's span"):
        _assemble(cuts, tmp_path, gap_fill=lambda ctx: replace(ctx.gap, song_end=99.0))


def test_an_implicit_hole_is_still_refused():
    """The strict contiguous check is where it was: no filler sees an unfilled EDL."""
    with pytest.raises(ValueError, match="fill_gaps"):
        validate_edl([EdlEntry(3, 5, "A"), EdlEntry(6, 9, "A")], [_A], SONG_DUR)


# -- real renders (ffmpeg) ---------------------------------------------------


def _wav_song(tmp_path, seconds):
    from scipy.io import wavfile

    sr = 44100
    t = np.arange(int(seconds * sr)) / sr
    x = 0.5 * np.sin(2 * np.pi * 220 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 1.3 * t))
    p = tmp_path / "song.wav"
    wavfile.write(str(p), sr, (x * 32767).astype(np.int16))
    return p


def _testsrc(tmp_path, name, seconds, *, pix_fmt="yuv420p"):
    out = tmp_path / f"{name}.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
            f"testsrc=size=320x240:rate=30:duration={seconds}",
            "-pix_fmt", pix_fmt, str(out),
        ],
        check=True,
    )  # fmt: skip
    return out


def _frame(video, t) -> np.ndarray:
    r = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-ss", str(t), "-i", str(video),
            "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-",
        ],
        capture_output=True,
        check=True,
    )  # fmt: skip
    return np.frombuffer(r.stdout, dtype=np.uint8).astype(float)


def _render(tmp_path, gap_fill, *, song_dur=6.0):
    from muvid.footage.assemble import assemble_music_video

    song = _wav_song(tmp_path, song_dur)
    clip = _testsrc(tmp_path, "A", 3.0)
    a = FootageAlignment("A", 1.0, 0.9, 3.0, (1.0, 4.0))
    entries = validate_edl(fill_gaps([EdlEntry(1, 4, "A")], song_dur), [a], song_dur)
    cuts = derive_cuts(entries, [a], {"A": str(clip)})
    return assemble_music_video(
        cuts,
        str(song),
        str(tmp_path / f"{gap_fill}.mp4"),
        canvas=(320, 240),
        gap_fill=gap_fill,
    )


def _streams(path):
    import json

    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    return {s["codec_type"]: s for s in json.loads(r.stdout)["streams"]}


@needs_ffmpeg
def test_hold_renders_the_full_song_with_frozen_gaps(tmp_path):
    from muvid.visualize.ffmpeg import media_duration

    out = _render(tmp_path, "hold")
    assert media_duration(out) == pytest.approx(6.0, abs=0.15)
    s = _streams(out)
    assert float(s["audio"]["duration"]) == pytest.approx(
        6.0, abs=0.1
    ), "the song plays across the gaps"
    assert int(s["video"]["nb_frames"]) == 6 * FPS
    head, tail = _frame(out, 0.3), _frame(out, 5.5)
    assert head.mean() > 40 and tail.mean() > 40, "gaps show the held shot, not black"
    assert np.abs(_frame(out, 4.5) - tail).mean() < 2, "the tail gap is a freeze"
    assert np.abs(_frame(out, 0.1) - head).mean() < 2, "the head gap is a freeze"
    assert _gap_rms(out, 0.1, 0.9) > _AUDIBLE_RMS, "the song plays over the head gap"
    assert _gap_rms(out, 4.2, 5.8) > _AUDIBLE_RMS, "and over the tail gap"


@needs_ffmpeg
def test_visualizer_renders_the_full_song_with_a_moving_gap(tmp_path):
    from muvid.visualize.ffmpeg import has_filter, media_duration

    if not has_filter("showcqt"):
        pytest.skip("this ffmpeg has no showcqt")
    out = _render(tmp_path, "visualizer")
    assert media_duration(out) == pytest.approx(6.0, abs=0.15)
    s = _streams(out)
    assert float(s["audio"]["duration"]) == pytest.approx(6.0, abs=0.1)
    assert int(s["video"]["nb_frames"]) == 6 * FPS
    assert _frame(out, 5.0).mean() > 1, "the tail gap shows the visualizer, not black"
    assert _gap_rms(out, 4.2, 5.8) > _AUDIBLE_RMS, "the song plays over the gap"


# -- the service operation ---------------------------------------------------


def test_service_forwards_a_named_filler_and_refuses_an_unknown_one(
    tmp_path, monkeypatch
):
    pytest.importorskip("nw")
    from pathlib import Path

    import muvid.footage.assemble as A
    import muvid.visualize as V
    from muvid.footage import service
    from muvid.footage.errors import FootageError
    from tests.test_footage_render import _fake_state

    proj = _fake_state(tmp_path, monkeypatch)
    seen = {}

    def fake_assemble(cuts, song, out, canvas, on_note=None, **kw):
        seen.update(kw)
        Path(out).write_bytes(b"v")
        return Path(out)

    monkeypatch.setattr(A, "assemble_music_video", fake_assemble)
    monkeypatch.setattr(V, "verify_video", lambda *a, **k: [])
    monkeypatch.setattr(V, "failures", lambda c: [])
    monkeypatch.setattr(V, "report", lambda c: "ok")
    edl = [{"song_start": 5, "song_end": 15, "clip_id": "A"}]

    meta = service.assemble(proj, edl=edl, gap_fill="hold")
    assert seen["gap_fill"] == "hold" and meta["gap_fill"] == "hold"
    seen.clear()
    assert service.assemble(proj, edl=edl)["gap_fill"] == "black"
    assert "gap_fill" not in seen, "the default render passes nothing new"
    with pytest.raises(FootageError, match="gap_fill must be one of"):
        service.assemble(proj, edl=edl, gap_fill="mauve")


# -- review follow-ups -------------------------------------------------------


def test_a_hold_that_cannot_be_read_falls_back_to_black_and_says_so(
    monkeypatch, tmp_path
):
    import muvid.visualize.ffmpeg as F
    from muvid.footage.assemble import AssemblyWarning

    cuts = _cuts([EdlEntry(3, 9, "A")], aligns=[_A])
    calls = _record(monkeypatch)

    def run(args, **k):  # every part is written, and none has a video stream
        calls.append(list(args))
        from pathlib import Path

        Path(args[-1]).write_bytes(b"")

    monkeypatch.setattr(F, "run_ffmpeg", run)
    notes = []
    with pytest.warns(AssemblyWarning, match="held frame of clip 'A'"):
        _assemble(cuts, tmp_path, gap_fill="hold", on_note=notes.append)
    assert any("renders black" in n for n in notes), "the caller is told"
    assert any("color=black" in a for c in calls for a in c)


def test_an_edit_that_cannot_render_fails_before_any_gap_visual(monkeypatch, tmp_path):
    a = AssemblyCut(0.0, 4.0, "A", 0.0, "/media/a.mp4")
    gap = AssemblyCut(4.0, 4.1, "", 0.0, "", transition=Transition(1.0))
    calls = _record(monkeypatch)
    with pytest.raises(ValueError, match="transitions claim"):
        _assemble([a, gap], tmp_path, gap_fill="visualizer")
    assert calls == [], "planned on the unfilled cuts, before any encode"


def test_cancel_is_checked_before_each_gap_is_filled(monkeypatch, tmp_path):
    from muvid.footage.errors import FootageCancelled

    cuts = _cuts([EdlEntry(3, 9, "A"), EdlEntry(9, 16, "B")])
    calls = _record(monkeypatch)
    with pytest.raises(FootageCancelled, match="before filling gap 0"):
        _assemble(cuts, tmp_path, gap_fill="visualizer", should_cancel=lambda: True)
    assert calls == []


def test_a_filler_that_returns_no_cut_is_refused_clearly(monkeypatch, tmp_path):
    cuts = _cuts([EdlEntry(3, 9, "A")], aligns=[_A])
    _record(monkeypatch)
    with pytest.raises(TypeError, match="must return an AssemblyCut.*returned None"):
        _assemble(cuts, tmp_path, gap_fill=lambda ctx: None)


def test_visualizer_seeks_the_song_near_its_gap(monkeypatch, tmp_path):
    from muvid.footage.gap_fill import VISUAL_PREROLL_S

    cuts = _cuts([EdlEntry(3, 9, "A"), EdlEntry(9, 16, "B")])
    calls = _record(monkeypatch)
    _assemble(cuts, tmp_path, gap_fill="visualizer")
    tail_visual = [c for c in calls if "[vout]" in c][-1]
    assert float(_arg(tail_visual, "-ss")) == pytest.approx(16.0 - VISUAL_PREROLL_S)
    assert f"atrim=start={VISUAL_PREROLL_S:.6f}" in _arg(tail_visual, "-filter_complex")


@needs_ffmpeg
@pytest.mark.parametrize("rate", ["24", "25"])
def test_hold_after_a_clip_played_to_its_end_is_not_black(tmp_path, rate):
    """The frame on screen at the shot's last output frame started BEFORE that moment
    on a 24/25 fps source; a forward read from it found nothing and went black."""
    from muvid.footage.assemble import assemble_music_video

    song = _wav_song(tmp_path, 5.0)
    clip = tmp_path / "A.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
            f"testsrc=size=320x240:rate={rate}:duration=3",
            "-pix_fmt", "yuv420p", str(clip),
        ],
        check=True,
    )  # fmt: skip
    a = FootageAlignment("A", 0.0, 0.9, 3.0, (0.0, 3.0))
    entries = validate_edl(fill_gaps([EdlEntry(0, 3, "A")], 5.0), [a], 5.0)
    cuts = derive_cuts(entries, [a], {"A": str(clip)})
    notes = []
    out = assemble_music_video(
        cuts,
        str(song),
        str(tmp_path / "out.mp4"),
        canvas=(320, 240),
        gap_fill="hold",
        on_note=notes.append,
    )
    assert not notes
    gap = _frame(out, 4.5)
    assert gap.mean() > 40, f"the tail gap after a {rate} fps clip must not be black"
    assert np.abs(_frame(out, 2.98) - gap).mean() < 2, "it holds the shot's last frame"
    assert _gap_rms(out, 3.2, 4.8) > _AUDIBLE_RMS


#: A gap's audio must be the song, not silence: the test song peaks at 0.5 full scale.
_AUDIBLE_RMS = 0.05


def _gap_rms(video, start, end) -> float:
    r = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-ss", str(start), "-t", str(end - start),
            "-i", str(video), "-vn", "-ac", "1", "-f", "f32le", "-",
        ],
        capture_output=True,
        check=True,
    )  # fmt: skip
    x = np.frombuffer(r.stdout, dtype=np.float32)
    assert x.size, "the gap has audio samples"
    return float(np.sqrt(np.mean(x**2)))


def _numbered_clip(tmp_path, rate):
    """3 s whose every frame is a different flat grey, so frames cannot be mistaken."""
    clip = tmp_path / "numbered.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
            f"color=size=64x48:rate={rate}:duration=3,format=yuv420p,"
            "geq=lum='mod(N*37,200)+30':cb=128:cr=128",
            "-g", "12", str(clip),
        ],
        check=True,
    )  # fmt: skip
    return clip


@needs_ffmpeg
@pytest.mark.parametrize("clip_in", [0.0, 0.37, 0.9])
@pytest.mark.parametrize("rate", ["24000/1001", "24", "25", "30000/1001", "60"])
def test_a_held_frame_is_the_one_the_moving_cut_showed(tmp_path, rate, clip_in):
    """muvid#443: a mid-clip end held one source frame LATER than the cut had shown."""
    from muvid.footage.assemble import assemble_music_video

    song = _wav_song(tmp_path, 3.0)
    clip = _numbered_clip(tmp_path, rate)
    # footage over song [1, 2]; a held gap before it and one after it
    a = FootageAlignment("A", 1.0 - clip_in, 0.9, 3.0, (1.0 - clip_in, 3.0))
    entries = validate_edl(fill_gaps([EdlEntry(1, 2, "A")], 3.0), [a], 3.0)
    out = assemble_music_video(
        derive_cuts(entries, [a], {"A": str(clip)}),
        str(song),
        str(tmp_path / "out.mp4"),
        canvas=(64, 48),
        gap_fill="hold",
    )
    shown = lambda k: _frame(out, (k - 0.1) / FPS).mean()  # noqa: E731
    assert abs(shown(15) - shown(FPS)) < 3, "the head holds the first moving frame"
    assert abs(shown(2 * FPS + 15) - shown(2 * FPS - 1)) < 3, "the tail holds the last"


# -- what a held gap costs, and a moving look (muvid#449) --------------------


def _held_edit(clip, *, look=None, moving=False, fade=0.4, song_dur=5.0, rate=1.0):
    """Shot A over [0, 3], a gap over [3, 5] that blends in (when ``fade``)."""
    t = Transition(fade) if fade else None
    return [
        AssemblyCut(
            0.0,
            3.0,
            "A",
            0.5,
            str(clip),
            look=look,
            look_time_varying=moving,
            rate=rate,
        ),
        AssemblyCut(3.0, 4.0, "", 0.0, "", transition=t),
        AssemblyCut(4.0, song_dur, "A", 0.0, str(clip), transition=t),
    ]


def _reads(calls, path):
    """The seconds of ``path`` each ffmpeg invocation asked for."""
    return [
        float(args[i - 1])
        for args in calls
        for i, a in enumerate(args)
        if a == "-i" and args[i + 1] == str(path)
    ]


def _spy_on_ffmpeg(monkeypatch):
    import muvid.visualize.ffmpeg as F

    calls, run = [], F.run_ffmpeg
    monkeypatch.setattr(
        F, "run_ffmpeg", lambda args, **k: (calls.append(list(args)), run(args, **k))[1]
    )
    return calls


def _render_cuts(cuts, tmp_path, name, *, gap_fill="hold", **kw):
    from muvid.footage.assemble import assemble_music_video

    song = _wav_song(tmp_path, cuts[-1].song_end)
    out = tmp_path / f"{name}.mp4"
    return assemble_music_video(
        cuts, str(song), str(out), canvas=(320, 240), gap_fill=gap_fill, **kw
    )


def _all_frames(video) -> np.ndarray:
    r = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(video), "-f", "rawvideo"]
        + ["-pix_fmt", "rgb24", "-"],
        capture_output=True,
        check=True,
    )
    # colour too: a freeze that is only off in chroma still shows as a jump
    return np.frombuffer(r.stdout, np.uint8).reshape(-1, 240, 320 * 3).astype(float)


@needs_ffmpeg
@pytest.mark.parametrize("rate", [1.0, 1.04])
@pytest.mark.parametrize("look", [None, "eq=contrast=1.4", "colorchannelmixer=rr=0.7"])
@pytest.mark.parametrize("pix_fmt", ["yuv420p", "yuv444p"])
def test_a_shot_held_across_blends_is_read_once_and_looks_the_same(
    monkeypatch, tmp_path, look, rate, pix_fmt
):
    from muvid.footage import assemble

    clip = _testsrc(tmp_path, "A", 5.0, pix_fmt=pix_fmt)
    cuts = _held_edit(clip, look=look, rate=rate)
    calls = _spy_on_ffmpeg(monkeypatch)
    once = _all_frames(_render_cuts(cuts, tmp_path, "once"))
    long_reads = [s for s in _reads(calls, clip) if s > 2]
    # the shot itself (its solo), and ONE replay for the frame its two blends and
    # solo hold
    assert len(long_reads) == 2
    monkeypatch.setattr(assemble, "SHARED_HOLD_MIN_READ_S", float("inf"))
    calls.clear()
    each = _all_frames(_render_cuts(cuts, tmp_path, "each"))
    assert len([s for s in _reads(calls, clip) if s > 2]) == 4  # as before
    assert once.shape == each.shape == (5 * FPS, 240, 320 * 3)
    assert np.abs(once - each).max() <= 2


@needs_ffmpeg
@pytest.mark.parametrize("fade", [0.0, 0.4])
@pytest.mark.parametrize("shot_moves", [False, True])
def test_a_move_a_filler_puts_on_the_held_frame_still_moves(tmp_path, shot_moves, fade):
    """It runs over the freeze, unlike the shot's own look, which stops with it."""
    from muvid.footage.gap_fill import resolve_gap_fill
    from muvid.footage.look import punch_in

    push = punch_in(zoom=2.0, duration_s=1.0, canvas=(320, 240), fps=FPS)

    def push_the_freeze(context):
        held = resolve_gap_fill("hold")(context)
        return replace(held, look=push, look_time_varying=True)

    own = dict(duration_s=3.0, canvas=(320, 240), fps=FPS)
    look = punch_in(zoom=1.5, **own) if shot_moves else None
    clip = _testsrc(tmp_path, "A", 5.0)
    cuts = _held_edit(clip, look=look, moving=shot_moves, fade=fade)
    out = _render_cuts(cuts, tmp_path, "pushed", gap_fill=push_the_freeze)
    gap = _all_frames(out)[3 * FPS + 8 : 4 * FPS - 8]  # clear of the blends
    assert np.abs(np.diff(gap, axis=0)).mean(axis=(1, 2)).min() > 1


@needs_ffmpeg
@pytest.mark.parametrize("fade", [0.0, 0.4])
def test_a_filler_that_only_pans_does_not_replay_the_shots_move(tmp_path, fade):
    """A pan shows nothing on a single frame; the shot's punch-in must stay where it
    had got to, not start again."""
    from muvid.footage.edl import CropWindow
    from muvid.footage.gap_fill import resolve_gap_fill
    from muvid.footage.look import punch_in

    left, right = (CropWindow(x=x, y=0.0, w=0.5, h=1.0) for x in (0.0, 0.5))

    def pan_the_freeze(context):
        held = resolve_gap_fill("hold")(context)
        return replace(held, crop=left, crop_end=right)

    look = punch_in(zoom=1.5, duration_s=3.0, canvas=(320, 240), fps=FPS)
    clip = _testsrc(tmp_path, "A", 5.0)
    cuts = _held_edit(clip, look=look, moving=True, fade=fade)
    out = _render_cuts(cuts, tmp_path, "panned", gap_fill=pan_the_freeze)
    gap = _all_frames(out)[3 * FPS + 8 : 4 * FPS - 8]  # clear of the blends
    assert np.abs(gap - gap[0]).mean(axis=(1, 2)).max() < 1.5


@needs_ffmpeg
def test_a_moving_photo_held_across_blends_keeps_its_colours(monkeypatch, tmp_path):
    """An RGB frame stored as it is came back lighter on ffmpeg 6.1."""
    from muvid.footage import assemble
    from muvid.footage.look import punch_in

    photo = tmp_path / "p.png"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i"]
        + ["testsrc=size=320x240:rate=1:duration=1", "-frames:v", "1", str(photo)],
        check=True,
    )
    push = punch_in(zoom=2.0, duration_s=3.0, canvas=(320, 240), fps=FPS)
    cuts = _held_edit(photo, look=push, moving=True)
    once = _all_frames(_render_cuts(cuts, tmp_path, "once"))
    monkeypatch.setattr(assemble, "SHARED_HOLD_MIN_READ_S", float("inf"))
    each = _all_frames(_render_cuts(cuts, tmp_path, "each"))
    assert np.abs(once - each).max() <= 2


@needs_ffmpeg
def test_a_held_photo_is_read_for_one_frame(monkeypatch, tmp_path):
    photo = tmp_path / "p.png"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i"]
        + ["testsrc=size=320x240:rate=1:duration=1", "-frames:v", "1", str(photo)],
        check=True,
    )
    calls = _spy_on_ffmpeg(monkeypatch)
    frames = _all_frames(_render_cuts(_held_edit(photo), tmp_path, "photo"))
    assert sorted(_reads(calls, photo))[:3] == pytest.approx([1 / FPS] * 3, abs=1e-6)
    assert len(frames) == 5 * FPS
    assert np.abs(frames - frames[0]).mean(axis=(1, 2)).max() < 2  # never black


@needs_ffmpeg
@pytest.mark.parametrize("fade", [0.0, 0.4])
@pytest.mark.parametrize("still", [False, True])
def test_a_moving_look_stops_where_it_had_got_to(tmp_path, still, fade):
    """The freeze used to run the move again from its start."""
    from muvid.footage.look import punch_in

    clip = _testsrc(tmp_path, "A", 5.0)
    if still:
        photo = tmp_path / "p.png"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-ss", "1", "-i", str(clip)]
            + ["-frames:v", "1", str(photo)],
            check=True,
        )
        clip = photo
    push = punch_in(zoom=2.0, duration_s=3.0, canvas=(320, 240), fps=FPS)
    cuts = _held_edit(clip, look=push, moving=True, fade=fade)
    frames = _all_frames(_render_cuts(cuts, tmp_path, "push"))
    assert len(frames) == 5 * FPS
    gap = frames[3 * FPS + 8 : 4 * FPS - 8]  # clear of the blends
    assert np.abs(gap - gap[0]).mean(axis=(1, 2)).max() < 1.5, "it is a freeze"
    # on the framing the shot ended on, not the one it started from
    before = frames[3 * FPS - 1 - (6 if fade else 0)]
    assert np.abs(gap[0] - before).mean() < 0.5 * np.abs(gap[0] - frames[0]).mean()


@needs_ffmpeg
def test_a_move_that_began_in_a_blend_is_held_on_its_own_clock(tmp_path):
    """The shot's clock starts with its incoming blend, before its song start."""
    from muvid.footage.look import punch_in

    clip = _testsrc(tmp_path, "A", 6.0)
    photo = tmp_path / "p.png"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-ss", "1", "-i", str(clip)]
        + ["-frames:v", "1", str(photo)],
        check=True,
    )
    push = punch_in(zoom=2.0, duration_s=2.4, canvas=(320, 240), fps=FPS)
    cuts = [
        AssemblyCut(0.0, 1.0, "A", 0.0, str(clip)),
        AssemblyCut(
            1.0, 3.0, "P", 0.0, str(photo), look=push, look_time_varying=True,
            transition=Transition(0.8),
        ),
        AssemblyCut(3.0, 4.0, "", 0.0, ""),
    ]  # fmt: skip
    frames = _all_frames(_render_cuts(cuts, tmp_path, "clock"))
    last, gap = frames[3 * FPS - 1], frames[3 * FPS + 15]
    # the frame before it on the move is already farther from the last than the freeze
    assert np.abs(gap - last).mean() < 0.5 * np.abs(frames[3 * FPS - 6] - last).mean()
