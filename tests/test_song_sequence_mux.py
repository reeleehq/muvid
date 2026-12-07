"""``mux_sequence_audio``: the song files joined by the acrossfade chain (muvid#136)."""

from __future__ import annotations

import pytest

from muvid.footage.song_sequence import mux_sequence_audio
from tests.ffmpeg_support import needs_ffmpeg


def test_the_run_gets_one_input_per_song_the_graph_and_the_output():
    seen = []
    total = mux_sequence_audio(
        ["a.wav", "b.wav", "c.wav"],
        "joint.m4a",
        crossfade_s=2.0,
        durations=[10.0, 10.0, 10.0],
        run=seen.append,
    )
    (args,) = seen
    assert args[:6] == ["-i", "a.wav", "-i", "b.wav", "-i", "c.wav"]
    assert args[args.index("-filter_complex") + 1].count("acrossfade") == 2
    assert args[-3:] == ["-map", "[aout]", "joint.m4a"]
    assert total == pytest.approx(26.0)  # 30 s less two 2 s blends


def test_the_blend_is_clamped_to_half_the_shortest_song_in_the_length_too():
    total = mux_sequence_audio(
        ["a", "b"], "o", crossfade_s=9.0, durations=[4.0, 10.0], run=lambda a: None
    )
    assert total == pytest.approx(12.0)  # blend 2.0 (half of 4)


def test_refuses_no_songs_and_mismatched_durations():
    with pytest.raises(ValueError, match="no songs"):
        mux_sequence_audio([], "o", run=lambda a: None)
    with pytest.raises(ValueError, match="2 durations for 1"):
        mux_sequence_audio(["a"], "o", durations=[1.0, 2.0], run=lambda a: None)


@needs_ffmpeg
def test_ffmpeg_joins_two_tiny_songs_into_the_length_the_plan_says(tmp_path):
    from muvid.visualize.ffmpeg import media_duration, run_ffmpeg

    files = []
    for name, hz in (("a.wav", 440), ("b.wav", 660)):
        path = tmp_path / name
        run_ffmpeg(
            ["-f", "lavfi", "-i", f"sine=frequency={hz}:duration=3", str(path)]
        )
        files.append(path)
    out = tmp_path / "joint.wav"
    total = mux_sequence_audio(files, out, crossfade_s=1.0)
    assert total == pytest.approx(5.0)
    assert media_duration(out) == pytest.approx(5.0, abs=0.1)
