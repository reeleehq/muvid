"""``SongInterval`` / ``ClipInterval`` and ``subsegment`` (muvid#18 items 1 and 2)."""

from __future__ import annotations

import random
import shutil

import numpy as np
import pytest

from muvid.footage import service
from muvid.footage.edl import AssemblyCut, EdlEntry, FootageAlignment, derive_cuts
from muvid.footage.errors import FootageError
from muvid.footage.intervals import ClipInterval, SongInterval, subsegment


def _a(offset=2.0, dur=10.0, *, cid="c", overlaps=True):
    return FootageAlignment(
        cid, offset, 0.9, dur, (offset, offset + dur), overlaps=overlaps
    )


def test_the_two_clocks_are_different_types():
    assert SongInterval(1.0, 2.0) != ClipInterval(1.0, 2.0)
    with pytest.raises(TypeError):
        _ = SongInterval(1.0, 2.0) < ClipInterval(1.0, 2.0)
    with pytest.raises(ValueError, match="precedes"):
        SongInterval(3.0, 1.0)


def test_song_time_in_clip_time_out_both_labelled():
    song, clip = subsegment(_a(offset=2.0), 4.0, 6.5)
    assert (type(song), type(clip)) == (SongInterval, ClipInterval)
    assert (clip.start, clip.end) == (2.0, 4.5)


def test_a_negative_offset_maps_the_other_way():
    song, clip = subsegment(_a(offset=-3.0, dur=10.0), 0.0, 4.0)  # clip time 0 is song -3
    assert (clip.start, clip.end) == (3.0, 7.0)


@pytest.mark.parametrize(
    "asked, why",
    [((1.0, 5.0), "starts before"), ((8.0, 13.0), "ends after"), ((20.0, 22.0), "far")],
)
def test_out_of_range_names_the_requested_and_the_valid_interval(asked, why):
    with pytest.raises(ValueError) as e:
        subsegment(_a(offset=2.0, dur=10.0), *asked)
    msg = str(e.value)
    assert f"[{asked[0]:.3f}, {asked[1]:.3f}]" in msg, why
    assert "[2.000, 12.000]" in msg and "[0.000, 10.000]" in msg


def test_an_empty_interval_and_a_clip_off_the_song_are_refused():
    with pytest.raises(ValueError, match="empty"):
        subsegment(_a(), 5.0, 5.0)
    with pytest.raises(ValueError, match="does not overlap"):
        subsegment(_a(overlaps=False), 5.0, 6.0)


@pytest.mark.parametrize("seed", range(40))
def test_any_subinterval_of_the_coverage_maps_inside_the_clip_and_back(seed):
    """Property (the issue's "hereditary" assumption, as a regression test): a stretch
    inside what a clip covers lands inside the clip, keeps its length, and maps back."""
    rng = random.Random(seed)
    a = _a(offset=rng.uniform(-30, 60), dur=rng.uniform(2, 90))
    lo = rng.uniform(a.coverage[0], a.coverage[1] - 0.5)
    hi = rng.uniform(lo + 0.1, a.coverage[1])
    song, clip = subsegment(a, lo, hi)
    assert 0.0 - 1e-9 <= clip.start < clip.end <= a.duration_s + 1e-9
    assert clip.duration_s == pytest.approx(song.duration_s)
    assert (clip.start + a.offset_s, clip.end + a.offset_s) == pytest.approx(
        (song.start, song.end)
    )


def test_an_assembly_cut_knows_where_it_stops_in_its_clip():
    cut = AssemblyCut(10.0, 14.0, "c", 3.0, "/x.mp4", rate=2.0)
    assert cut.clip_out == 3.0 + 4.0 * 2.0
    assert cut.clip_interval == ClipInterval(3.0, 11.0)
    [derived] = derive_cuts([EdlEntry(4.0, 6.5, "c")], [_a(offset=2.0)], {"c": "/c.mp4"})
    assert derived.clip_interval == subsegment(_a(offset=2.0), 4.0, 6.5)[1]


class _FP:
    def __init__(self, aligns):
        self._aligns = aligns

    def load_alignments(self):
        return self._aligns

    def manifest(self):
        return {"clips": []}


def test_the_operation_answers_labelled_and_refuses_plainly():
    out = service.subsegment(
        _FP([_a(offset=2.0)]), clip_id="c", song_start=4.0, song_end=6.0
    )
    assert out == {
        "clip_id": "c",
        "song": {"start": 4.0, "end": 6.0},
        "clip": {"start": 2.0, "end": 4.0},
    }
    with pytest.raises(FootageError, match=r"outside what clip 'c' covers"):
        service.subsegment(_FP([_a()]), clip_id="c", song_start=0.0, song_end=1.0)
    with pytest.raises(FootageError, match="align_footage"):
        service.subsegment(_FP([]), clip_id="c", song_start=0.0, song_end=1.0)
    with pytest.raises(FootageError, match=r"aligned: \['c'\]"):
        service.subsegment(_FP([_a()]), clip_id="zz", song_start=3.0, song_end=4.0)


# -- the round trip on synthetic audio ----------------------------------------------------

SR = 44100
SONG_S = 30.0
ONE_FRAME_S = 1 / 25  # the issue's bar: under one frame

try:
    import mixing.audio as _ma

    _HAS_ALIGNER = hasattr(_ma, "align_clips_to_reference")
except Exception:  # pragma: no cover
    _HAS_ALIGNER = False
needs_aligner = pytest.mark.skipif(
    not (_HAS_ALIGNER and shutil.which("ffmpeg") and shutil.which("ffprobe")),
    reason="needs mixing's aligner + ffmpeg",
)


def _wav(path, samples):
    from scipy.io import wavfile

    seg = samples / np.max(np.abs(samples))
    wavfile.write(str(path), SR, (seg * 32767).astype(np.int16))
    return path


def _song():
    """A song with enough variety to be locatable within itself (sweeps + a slow tremolo
    + noise bursts, so no stretch repeats)."""
    rng = np.random.default_rng(18)
    t = np.arange(int(SONG_S * SR)) / SR
    x = np.zeros_like(t)
    for f0, f1 in [(180, 520), (440, 130), (700, 900), (110, 250)]:
        x += np.sin(2 * np.pi * (f0 + (f1 - f0) * (t / t[-1])) * t)
    x *= 0.6 + 0.4 * np.sin(2 * np.pi * 1.7 * t)
    for k in range(60):  # irregular noise bursts break any periodicity
        at = int(rng.uniform(0, SONG_S - 0.2) * SR)
        x[at : at + int(0.05 * SR)] += rng.normal(0, 1.5, int(0.05 * SR))
    return x / np.max(np.abs(x))


@needs_aligner
@pytest.mark.parametrize("sub", [(14.0, 22.0), (11.5, 18.0), (19.0, 25.5)])
def test_subsegment_then_realign_recovers_the_song_position(tmp_path, sub):
    """Cut the clip where ``subsegment`` says, align that region on its own: it must
    land at the song time it was asked for, to under one frame (muvid#18)."""
    from muvid.footage.align import align_footage

    song = _song()
    song_p = _wav(tmp_path / "song.wav", song)
    clip_p = _wav(tmp_path / "clip.wav", song[int(8.0 * SR) : int(26.0 * SR)])
    [whole] = align_footage(
        str(song_p), [("c", str(clip_p))], song_duration=SONG_S
    )
    assert whole.offset_s == pytest.approx(8.0, abs=ONE_FRAME_S)  # clip starts at song 8 s

    _, clip_iv = subsegment(whole, *sub)
    clip_audio = song[int(8.0 * SR) : int(26.0 * SR)]
    region = clip_audio[int(clip_iv.start * SR) : int(clip_iv.end * SR)]
    region_p = _wav(tmp_path / "region.wav", region)
    [again] = align_footage(
        str(song_p), [("r", str(region_p))], song_duration=SONG_S
    )
    # the region begins at clip time clip_iv.start, i.e. at song time sub[0]
    assert again.offset_s == pytest.approx(sub[0], abs=ONE_FRAME_S)
