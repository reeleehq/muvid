"""More picture channels for cutting to the music (muvid#132): shot boundaries as a hard rule and a
camera-vs-subject split of the picture change, each a seam that does nothing until measured or asked
for. Pure: synthetic envelopes and a fake detector; no video is decoded."""

from __future__ import annotations

import numpy as np
import pytest

from muvid.footage import beats as bs
from muvid.footage.music_cut import (
    CHANNELS,
    Envelope,
    FreeSource,
    channel_fits,
    choose_source_in,
    fill_spans,
)
from muvid.montage.analysis import Analysis, Section

HOP = 0.1


def _bumps(n: int, at: list[float], width: int = 3) -> np.ndarray:
    out = np.zeros(n)
    for t in at:
        i = int(round(t / HOP))
        out[i : i + width] = 1.0
    return out


def _env(*, subject_at=(), camera_at=(), cuts=(), n=200, with_subject=True) -> Envelope:
    subj = _bumps(n, list(subject_at))
    whole = subj + _bumps(n, list(camera_at))
    return Envelope(
        hop_s=HOP,
        activity=whole,
        hits=np.maximum(0.0, np.diff(whole, prepend=whole[0])),
        cuts=tuple(cuts),
        subject=subj if with_subject else None,
    )


def _pick(env, *, channels=None, length=2.0, offsets=(0.5, 1.5), **kw):
    return choose_source_in(
        env,
        clip_duration=20.0,
        length=length,
        beat_offsets=list(offsets),
        channels=channels,
        **kw,
    )[0]


# -- shot boundaries: a hard rule ---------------------------------------------------


def test_a_cut_never_crosses_a_shot_boundary_even_where_the_picture_changes_most():
    # the picture changes on the beats at 5.0 and 6.0, which is where a cut would start at 4.5
    base = _env(camera_at=[5.0, 6.0], with_subject=False)
    free = _pick(base)
    assert (
        4.0 < free < 5.0
    )  # without the rule, the stretch straddling a boundary at 5.5 wins
    cut_at = free + 1.0
    ruled = _env(camera_at=[5.0, 6.0], cuts=[cut_at], with_subject=False)
    s = _pick(ruled)
    assert ruled.shots_crossed(s, 2.0) == 0
    assert not (s + 0.15 < cut_at < s + 2.0 - 0.15)


def test_when_every_stretch_crosses_one_the_one_crossing_fewest_wins():
    # a boundary every 1 s: nothing is clear; two are crossed by every 2 s stretch at best
    env = _env(cuts=[float(t) + 0.5 for t in range(0, 20)], camera_at=[3.0])
    s = _pick(env)
    assert env.shots_crossed(s, 2.0) == min(
        env.shots_crossed(x * HOP, 2.0) for x in range(3, 175)
    )


def test_a_boundary_at_the_cuts_own_edge_is_not_a_crossing():
    env = _env(cuts=[5.0])
    assert env.shots_crossed(5.0, 2.0) == 0 and env.shots_crossed(3.0, 2.0) == 0
    assert env.shots_crossed(4.0, 2.0) == 1


def test_no_boundaries_measured_is_the_old_choice_exactly():
    plain = Envelope(
        hop_s=HOP, activity=np.full(200, 0.1), hits=_bumps(200, [2.0, 3.0])
    )
    with_fields = Envelope(
        hop_s=HOP, activity=plain.activity, hits=plain.hits, cuts=(), subject=None
    )
    for kw in ({}, {"energy": 0.5}, {"used": [(1.0, 3.0)]}):
        assert _pick(plain, **kw) == _pick(with_fields, channels={"subject": 2.0}, **kw)


# -- camera versus subject ---------------------------------------------------------


def test_the_subject_and_camera_channels_separate_a_person_moving_from_a_pan_arriving():
    env = _env(subject_at=[2.0, 3.0], camera_at=[8.0, 9.0])
    sub, cam = env.channel_hits("subject"), env.channel_hits("camera")
    assert sub[20] > 0 and sub[30] > 0 and sub[80] == 0 and sub[90] == 0
    assert cam[80] > 0 and cam[90] > 0 and cam[20] == 0 and cam[30] == 0
    assert _env(subject_at=[2.0], with_subject=False).channel_hits("camera") is None
    with pytest.raises(ValueError, match="channel must be one of"):
        env.channel_hits("faces")


def test_a_weighted_channel_decides_between_stretches_the_whole_picture_cannot_tell_apart():
    env = _env(subject_at=[2.0, 3.0], camera_at=[8.0, 9.0])
    by_subject = _pick(env, channels={"subject": 5.0})
    by_camera = _pick(env, channels={"camera": 5.0})
    assert 1.0 <= by_subject <= 2.5 and 7.0 <= by_camera <= 8.5
    # off by default: the same envelope, no weights
    assert _pick(env) == _pick(env, channels={})


def test_each_channel_reports_how_it_landed_on_the_beats():
    env = _env(subject_at=[2.0, 3.0], camera_at=[8.0, 9.0])
    on = channel_fits(env, 1.5, length=2.0, beat_offsets=[0.5, 1.5])
    assert set(on) == set(CHANNELS) and on["subject"] > 1.0 and on["camera"] == 0.0
    assert channel_fits(None, 1.5, length=2.0, beat_offsets=[0.5]) == {}
    assert (
        channel_fits(
            _env(subject_at=[2.0], with_subject=False),
            1.5,
            length=2.0,
            beat_offsets=[0.5],
        )
        == {}
    )


# -- measuring and keeping the shot boundaries ---------------------------------------


def test_shot_boundaries_are_a_cached_signal_that_remembers_a_video_with_none(tmp_path):
    calls = []

    def detector(path):
        calls.append(path)
        return ([4.0, 9.5], 12.0) if str(path).endswith("a.mp4") else ([], 6.0)

    for name, expect in (("a.mp4", (4.0, 9.5)), ("b.mp4", ())):
        record = bs.cached_signals(
            tmp_path,
            f"hash-{name}",
            bs.SHOTS,
            lambda n=name: bs.shot_signal(n, detector=detector),
        )
        act = {"n": 3, "hop_s": 0.1, "t0": 0.0, "values": [0.1, 0.1, 0.1]}
        env = Envelope.from_signals(
            {**record["signals"], bs.ACTIVITY: act, bs.ACTIVITY_HITS: act}
        )
        assert env.cuts == expect
    n_calls = len(calls)
    for name in ("a.mp4", "b.mp4"):  # both are read back, neither is measured again
        assert bs.peek_signals(tmp_path, f"hash-{name}", bs.SHOTS) is not None
        bs.cached_signals(
            tmp_path, f"hash-{name}", bs.SHOTS, lambda: pytest.fail("measured twice")
        )
    assert len(calls) == n_calls
    assert bs.peek_signals(tmp_path, "hash-never", bs.SHOTS) is None


def test_the_subject_motion_the_visual_pass_already_measured_is_read_onto_the_activity_grid():
    act = {"n": 4, "hop_s": 0.5, "t0": 0.0, "values": [0.1, 0.2, 0.1, 0.2]}
    motion = {"n": 3, "hop_s": 1.0, "t0": 0.5, "values": [1.0, 2.0, 3.0]}
    env = Envelope.from_signals(
        {bs.ACTIVITY: act, bs.ACTIVITY_HITS: act, bs.MOTION: motion}
    )
    assert env.subject.shape == (4,) and env.subject[1] == pytest.approx(
        1.0
    )  # at 0.5 s
    assert (
        Envelope.from_signals({bs.ACTIVITY: act, bs.ACTIVITY_HITS: act}).subject is None
    )


# -- the planner ------------------------------------------------------------------


def _analysis(duration=40.0, bpm=120.0) -> Analysis:
    beat = 60.0 / bpm
    beats = tuple(float(t) for t in np.arange(0.0, duration, beat))
    return Analysis(
        duration=duration,
        tempo_bpm=bpm,
        beats=beats,
        downbeats=beats[::4],
        sections=(
            Section(label="verse", start=0.0, end=duration / 2, energy_db=-20.0),
            Section(label="chorus", start=duration / 2, end=duration, energy_db=-10.0),
        ),
        beat_source="test",
        section_source="test",
    )


def _plan(envs, **kw):
    srcs = [FreeSource(c, f"/c/{c}.mp4", duration_s=20.0) for c in sorted(envs)]
    return fill_spans(
        "/x/song.wav",
        srcs,
        analysis=_analysis(),
        envelope_of=lambda s: envs[s.clip_id],
        anchor_of=lambda s: (0.5, 0.5),
        size_of=lambda p: (1920, 1080),
        canvas=(1920, 1080),
        **kw,
    )


def _envs(**kw):
    return {
        "c0": _env(subject_at=[2.0, 3.0, 11.0], camera_at=[8.0, 9.0, 14.0], **kw),
        "c1": _env(subject_at=[1.0, 6.0, 12.0], camera_at=[4.0, 10.0, 15.0], **kw),
    }


def test_a_plan_never_cuts_across_a_measured_shot_boundary_and_says_so():
    envs = _envs(cuts=[2.5, 5.0, 8.5, 10.0, 13.0, 16.0])
    cut = _plan(envs)
    for e in cut.entries:
        env = envs[e.clip_id]
        assert env.shots_crossed(e.source_in, e.song_end - e.song_start) == 0
    assert cut.report["shot_crossings"] == {}
    assert cut.report["shots_measured"] == ["c0", "c1"]


def test_a_plan_reports_each_channel_per_video_when_asked_for_them():
    cut = _plan(_envs(), channels={"subject": 0.5, "camera": 0.5})
    assert cut.report["channels"] == {"subject": 0.5, "camera": 0.5}
    per = cut.report["on_beat_channels"]
    assert per and all(set(v) <= set(CHANNELS) for v in per.values())


def test_with_the_channels_off_the_plan_is_what_it_was():
    """The Bath-style case: envelopes of the activity signal alone, no channel measured or asked for."""
    old = {
        cid: Envelope(hop_s=e.hop_s, activity=e.activity, hits=e.hits)
        for cid, e in _envs().items()
    }
    base = _plan(old)
    assert _plan(old, channels={}).entries == base.entries
    # measured channels that nobody weighs, and no boundaries, change nothing either
    assert _plan(_envs()).entries == base.entries
    assert base.report["on_beat_channels"] == {} and base.report["shot_crossings"] == {}


# -- the service seam --------------------------------------------------------------


def test_the_service_envelope_carries_shots_and_subject_only_when_they_are_there(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from muvid.footage import service

    act = {"n": 50, "hop_s": 0.1, "t0": 0.0, "values": [0.1] * 50}
    root = tmp_path
    calls = {"shots": 0}
    monkeypatch.setattr(service, "_recorded_clip_hash", lambda fp, cid, path: "h1")
    monkeypatch.setattr(
        bs,
        "activity_signal",
        lambda path: {"signals": {bs.ACTIVITY: act, bs.ACTIVITY_HITS: act}},
    )

    real = bs.shot_signal

    def fake_shots(path, **kw):
        calls["shots"] += 1
        return real(path, detector=lambda p: ([2.0], 5.0))

    monkeypatch.setattr(bs, "shot_signal", fake_shots)
    fp = SimpleNamespace(root=root)
    src = FreeSource("c", "/c/c.mp4", duration_s=5.0)
    plain = service._activity_envelope(fp, src)
    assert (
        plain.cuts == () and plain.subject is None and calls["shots"] == 0
    )  # nothing asked, nothing measured
    shots = service._activity_envelope(fp, src, shots=True)
    assert shots.cuts == (2.0,) and calls["shots"] == 1
    service._activity_envelope(fp, src, shots=True)
    assert calls["shots"] == 1  # measured once and kept
    # the visual pass's motion is used when it was already measured, never measured here
    motion = bs.binned_visual_signals(
        np.array([0.5, 1.5]), np.array([0.2, 0.4]), np.ones((2, 8)), 1.0
    )
    bs.cached_signals(root, "h1", "video", lambda: motion)
    assert service._activity_envelope(fp, src).subject is not None


def test_when_every_stretch_crosses_a_boundary_the_rest_of_the_score_still_decides():
    """Reuse and the hits term still compete among the stretches crossing fewest (a review found
    the penalty replacing the score, so every busy video's cut took its first stretch).
    """
    env = _env(
        cuts=[float(t) + 0.5 for t in range(0, 20)], camera_at=[3.0, 4.0, 10.0, 11.0]
    )
    first = _pick(env)
    again = _pick(env, used=[(first, first + 2.0)])
    assert again != first and abs(again - first) >= 1.0


def test_the_cap_loop_does_not_count_a_crossing_twice():
    envs = _envs(
        cuts=[0.5 + t for t in range(0, 20)]
    )  # every stretch crosses at least one
    once = _plan(envs)
    tight = _plan(envs, max_cuts=max(2, len(once.entries) // 2))
    assert tight.report["held"] > 1  # the cap loop ran again
    total = sum(tight.report["shot_crossings"].values())
    assert (
        total <= len(tight.entries) * 2
    )  # not accumulated over the abandoned attempts


def test_the_subject_channel_claims_nothing_where_the_visual_pass_did_not_look():
    act = {
        "n": 100,
        "hop_s": 0.1,
        "t0": 0.0,
        "values": [0.1 + (i > 70) for i in range(100)],
    }
    motion = {
        "n": 5,
        "hop_s": 1.0,
        "t0": 0.5,
        "values": [0.1] * 5,
    }  # covers 0 .. 5 s of 10 s
    env = Envelope.from_signals(
        {bs.ACTIVITY: act, bs.ACTIVITY_HITS: act, bs.MOTION: motion}
    )
    assert np.isnan(env.subject[60:]).all()
    for name in CHANNELS:
        assert not env.channel_hits(name)[55:].any()  # no false pan beyond the data


def test_shots_crossed_takes_unsorted_cuts_and_arrays_of_starts():
    env = _env(cuts=[9.0, 3.0, 6.0])
    assert [env.shots_crossed(s, 2.0) for s in (2.0, 5.0, 8.0, 0.0)] == [1, 1, 1, 0]
    assert list(env.shots_crossed(np.array([2.0, 5.0, 8.0, 0.0]), 2.0)) == [1, 1, 1, 0]


def test_the_default_detector_keeps_a_video_with_no_cut_as_one_scene(
    monkeypatch, tmp_path
):
    import sys
    import types

    seen = {}

    class Time:
        def __init__(self, s):
            self.s = s

        def get_seconds(self):
            return self.s

    def detect(path, detector, **kw):
        seen.update(kw)
        return [(Time(0.0), Time(7.5))]  # one scene: no cut

    fake = types.ModuleType("scenedetect")
    fake.detect, fake.ContentDetector = detect, lambda: object()
    monkeypatch.setitem(sys.modules, "scenedetect", fake)
    cuts, duration = bs.scenedetect_detector("/c/a.mp4")
    assert cuts == [] and duration == 7.5 and seen == {"start_in_scene": True}
    record = bs.cached_signals(
        tmp_path, "h", bs.SHOTS, lambda: bs.shot_signal("/c/a.mp4")
    )
    assert record["signals"][bs.SHOT_CUTS]["n"] > 0  # remembered as having none
