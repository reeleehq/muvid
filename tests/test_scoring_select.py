"""Pure tests for the score grid + the beat-snapped semi-Markov Viterbi selector.

No heavy deps — synthetic score tensors only. Covers the correctness properties the design
review flagged as load-bearing: continuous containment (validate_edl by construction),
beat-only switching, L_min/L_max, the λ_switch scaling, missing-metric collapse, the
infeasible→fallback classification, selection_margin, determinism, and the context dispatch.
"""

from __future__ import annotations

import numpy as np
import pytest

from muvid.footage.edl import EdlEntry, FootageAlignment, validate_edl
from muvid.footage import strategy as S


def _align(clip_id, offset, duration, song=None, conf=0.9):
    end = offset + duration if song is None else min(song, offset + duration)
    return FootageAlignment(clip_id, offset, conf, duration, (max(0.0, offset), end))


def make_tensor(aligns, comp_by_clip, *, hop=0.1, n=None, metric="m"):
    """Build a single-metric ScoreTensor whose composite ĝ equals ``comp_by_clip`` directly.

    ``comp_by_clip[clip_id]`` is a length-n array (NaN where not covered/scored). With one
    metric of weight 1, the selector's ĝ = S·M, so setting S=comp and M=~isnan(comp) makes
    ĝ exactly the array we supply — precise control for the DP tests.
    """
    from muvid.footage.scoring.grid import ScoreTensor

    clip_ids = [a.clip_id for a in aligns]
    if n is None:
        n = len(next(iter(comp_by_clip.values())))
    nc, nm = len(clip_ids), 1
    Sarr = np.full((nc, n, nm), np.nan, dtype=np.float32)
    M = np.zeros((nc, n, nm), dtype=bool)
    raw = np.full((nc, n, nm), np.nan, dtype=np.float32)
    for ci, cid in enumerate(clip_ids):
        comp = np.asarray(comp_by_clip[cid], dtype=np.float32)
        Sarr[ci, :, 0] = comp
        raw[ci, :, 0] = comp
        M[ci, :, 0] = np.isfinite(comp)
    return ScoreTensor(
        clip_ids=clip_ids,
        metrics=[metric],
        t0=0.0,
        hop_s=hop,
        n=n,
        S=Sarr,
        M=M,
        raw=raw,
        norms={
            metric: {
                "median": 0.5,
                "iqr": 1.0,
                "p5": 0.0,
                "p95": 1.0,
                "direction": "higher_better",
            }
        },
    )


# ---------------------------------------------------------------------------
# λ_switch scaling — the review's exact "switch iff δ·(T/2) > λ" test
# ---------------------------------------------------------------------------


def _lambda_fixture(hop=0.1):
    """A: density 1 on [0,2), 0 on [2,4); B: mirror. δ=1, T/2=2 → switch iff 2 > λ."""
    from muvid.footage.select_score import SelectionContext, WeightedSelectionConfig

    song = 4.0
    n = int(np.ceil(song / hop)) + 1
    t = np.arange(n) * hop
    a = np.where(t < 2.0, 1.0, 0.0)
    b = np.where(t < 2.0, 0.0, 1.0)
    aligns = [_align("A", 0.0, 4.0, song), _align("B", 0.0, 4.0, song)]
    tensor = make_tensor(aligns, {"A": a, "B": b}, hop=hop, n=n)
    beats = [1.0, 2.0, 3.0]

    def ctx(lam):
        return SelectionContext(
            tensor=tensor,
            beat_times=beats,
            config=WeightedSelectionConfig(
                weights={"m": 1.0}, lambda_switch=lam, l_min_s=0.0, l_max_s=4.0
            ),
        )

    return aligns, song, ctx


def test_lambda_switch_scaling_boundary_is_delta_times_halfT():
    from muvid.footage.select_score import weighted_selection

    aligns, song, ctx = _lambda_fixture()
    # δ·(T/2) = 1·2 = 2. λ=1 (< 2) → switch (2 entries A then B). λ=3 (> 2) → no switch.
    edl_switch = weighted_selection(aligns, song, context=ctx(1.0))
    edl_stay = weighted_selection(aligns, song, context=ctx(3.0))
    assert [e.clip_id for e in edl_switch] == ["A", "B"]
    assert edl_switch[0].song_end == pytest.approx(2.0)  # cut on the beat at T/2
    assert len(edl_stay) == 1 and edl_stay[0].clip_id == "A"  # tie → deterministic A


def test_more_lambda_never_increases_cuts():
    from muvid.footage.select_score import weighted_selection

    aligns, song, ctx = _lambda_fixture()
    cuts = [
        len(weighted_selection(aligns, song, context=ctx(lam)))
        for lam in (0.1, 1.0, 3.0, 10.0)
    ]
    assert cuts == sorted(cuts, reverse=True) or all(
        cuts[i] >= cuts[i + 1] for i in range(len(cuts) - 1)
    )


# ---------------------------------------------------------------------------
# Valid-by-construction, gapless, beat-snapped
# ---------------------------------------------------------------------------


def test_output_is_gapless_and_passes_validate_edl():
    from muvid.footage.select_score import (
        SelectionContext,
        WeightedSelectionConfig,
        weighted_selection,
    )

    hop = 0.1
    song = 6.0
    n = int(np.ceil(song / hop)) + 1
    t = np.arange(n) * hop
    aligns = [_align("A", 0.0, 6.0, song), _align("B", 0.0, 6.0, song)]
    tensor = make_tensor(
        aligns,
        {"A": np.where(t < 3, 1.0, 0.2), "B": np.where(t < 3, 0.2, 1.0)},
        hop=hop,
        n=n,
    )
    ctx = SelectionContext(
        tensor=tensor,
        beat_times=[1, 2, 3, 4, 5],
        config=WeightedSelectionConfig(
            weights={"m": 1.0}, lambda_switch=0.2, l_min_s=0.5, l_max_s=6.0
        ),
    )
    edl = weighted_selection(aligns, song, context=ctx)
    validate_edl(edl, aligns, song)  # must not raise
    assert edl[0].song_start == pytest.approx(0.0)
    assert edl[-1].song_end == pytest.approx(6.0)
    for a, b in zip(edl, edl[1:]):
        assert a.song_end == pytest.approx(b.song_start)  # gapless
        assert a.song_end in (1, 2, 3, 4, 5)  # cut on a beat


def test_by_construction_fractional_offset_off_grid_boundary():
    """offset_s=2.05, a beat at 2.00 → a grid mask would call A covered; the CONTINUOUS
    containment must reject A there, so the emitted EDL still survives validate_edl."""
    from muvid.footage.select_score import (
        SelectionContext,
        WeightedSelectionConfig,
        weighted_selection,
    )

    hop = 0.1
    song = 5.0
    n = int(np.ceil(song / hop)) + 1
    t = np.arange(n) * hop
    # A starts at 2.05 (covers [2.05, 5]); B covers [0, 5]. Beats include 2.00.
    aligns = [_align("A", 2.05, 2.95, song), _align("B", 0.0, 5.0, song)]
    a = np.where(t >= 2.05, 1.0, np.nan)  # A only scored where it exists
    b = np.full(n, 0.3)
    tensor = make_tensor(aligns, {"A": a, "B": b}, hop=hop, n=n)
    ctx = SelectionContext(
        tensor=tensor,
        beat_times=[1.0, 2.0, 3.0, 4.0],
        config=WeightedSelectionConfig(
            weights={"m": 1.0}, lambda_switch=0.1, l_min_s=0.0, l_max_s=5.0
        ),
    )
    edl = weighted_selection(aligns, song, context=ctx)
    validate_edl(edl, aligns, song)  # the real assertion: no "does not contain" raise
    # A must never be shown before 2.05 (a cut to A can only land at a beat ≥ 2.05 → 3.0).
    for e in edl:
        if e.clip_id == "A":
            assert e.song_start >= 2.05 - 1e-9


# ---------------------------------------------------------------------------
# L_min / L_max
# ---------------------------------------------------------------------------


def test_soft_l_max_does_not_force_a_cutaway_to_worse_footage():
    """A best everywhere, B much worse; L_max small. The DP must NOT alternate to B just to
    honor L_max (soft-L_max fix) — it stays on the strictly-better clip."""
    from muvid.footage.select_score import (
        SelectionContext,
        WeightedSelectionConfig,
        weighted_selection,
    )

    hop = 0.1
    song = 20.0
    n = int(np.ceil(song / hop)) + 1
    aligns = [_align("A", 0.0, 20.0, song), _align("B", 0.0, 20.0, song)]
    tensor = make_tensor(
        aligns, {"A": np.full(n, 0.9), "B": np.full(n, 0.1)}, hop=hop, n=n
    )
    ctx = SelectionContext(
        tensor=tensor,
        beat_times=[float(i) for i in range(2, 20, 2)],
        config=WeightedSelectionConfig(
            weights={"m": 1.0},
            lambda_switch=0.35,
            l_min_s=0.0,
            l_max_s=4.0,
            l_max_overrun_penalty=0.15,
        ),
    )
    edl = weighted_selection(aligns, song, context=ctx)
    validate_edl(edl, aligns, song)
    assert [e.clip_id for e in edl] == ["A"]  # one shot on A, no forced cutaway to B


def test_l_max_forces_a_cut_when_a_choice_exists():
    from muvid.footage.select_score import (
        SelectionContext,
        WeightedSelectionConfig,
        weighted_selection,
    )

    hop = 0.1
    song = 10.0
    n = int(np.ceil(song / hop)) + 1
    aligns = [_align("A", 0.0, 10.0, song), _align("B", 0.0, 10.0, song)]
    # Both equally good everywhere → the ONLY reason to cut is L_max; with a choice available
    # the DP must not exceed L_max=3 on a single shot.
    tensor = make_tensor(
        aligns, {"A": np.full(n, 0.5), "B": np.full(n, 0.5)}, hop=hop, n=n
    )
    beats = [float(i) for i in range(1, 10)]
    ctx = SelectionContext(
        tensor=tensor,
        beat_times=beats,
        config=WeightedSelectionConfig(
            weights={"m": 1.0}, lambda_switch=0.0, l_min_s=0.0, l_max_s=3.0
        ),
    )
    edl = weighted_selection(aligns, song, context=ctx)
    validate_edl(edl, aligns, song)
    assert all(e.song_end - e.song_start <= 3.0 + 1e-6 for e in edl)


# ---------------------------------------------------------------------------
# Missing-metric collapse, fallback classification, margin, determinism
# ---------------------------------------------------------------------------


def test_missing_metric_collapses_to_zero_weight():
    from muvid.footage.select_score import (
        SelectionContext,
        WeightedSelectionConfig,
        weighted_selection,
    )

    hop = 0.1
    song = 4.0
    n = int(np.ceil(song / hop)) + 1
    t = np.arange(n) * hop
    aligns = [_align("A", 0.0, 4.0, song), _align("B", 0.0, 4.0, song)]
    tensor = make_tensor(
        aligns,
        {"A": np.where(t < 2, 1.0, 0.0), "B": np.where(t < 2, 0.0, 1.0)},
        hop=hop,
        n=n,
    )
    # weights reference a metric 'lip_sync_lse_c' that isn't in the tensor → it must collapse,
    # and 'm' (weight 1) still drives a valid selection.
    ctx = SelectionContext(
        tensor=tensor,
        beat_times=[1, 2, 3],
        config=WeightedSelectionConfig(
            weights={"m": 1.0, "lip_sync_lse_c": 5.0},
            lambda_switch=0.1,
            l_min_s=0.0,
            l_max_s=4.0,
        ),
    )
    edl = weighted_selection(aligns, song, context=ctx)
    validate_edl(edl, aligns, song)
    assert [e.clip_id for e in edl] == ["A", "B"]


def test_coverage_gap_falls_back_and_surfaces_the_gap():
    from muvid.footage.select_score import (
        SelectionContext,
        WeightedSelectionConfig,
        run_weighted,
    )

    hop = 0.1
    song = 10.0
    n = int(np.ceil(song / hop)) + 1
    # A covers [0,4], B covers [6,10] → [4,6] is an interior coverage gap.
    aligns = [_align("A", 0.0, 4.0, song), _align("B", 6.0, 4.0, song)]
    tensor = make_tensor(
        aligns, {"A": np.full(n, 0.8), "B": np.full(n, 0.8)}, hop=hop, n=n
    )
    ctx = SelectionContext(
        tensor=tensor,
        beat_times=[1, 2, 3, 7, 8, 9],
        config=WeightedSelectionConfig(
            weights={"m": 1.0}, lambda_switch=0.2, l_min_s=1.0, l_max_s=8.0
        ),
    )
    entries, meta = run_weighted(aligns, song, ctx)
    assert (
        meta.get("fallback") == "best_confidence"
        and meta.get("cause") == "coverage_gap"
    )


def test_selection_margin_shape_and_nan_where_single_cover():
    from muvid.footage.select_score import selection_margin

    hop = 0.1
    song = 4.0
    n = int(np.ceil(song / hop)) + 1
    t = np.arange(n) * hop
    # A covers [0,4]; B covers [2,4] → frames < 2s have a single cover → NaN margin.
    aligns = [_align("A", 0.0, 4.0, song), _align("B", 2.0, 2.0, song)]
    tensor = make_tensor(
        aligns, {"A": np.full(n, 0.7), "B": np.where(t >= 2, 0.4, np.nan)}, hop=hop, n=n
    )
    margin = selection_margin(aligns, tensor, weights={"m": 1.0})
    assert margin.shape == (n,)
    assert np.isnan(margin[5])  # ~0.5s: only A covers
    assert not np.isnan(margin[35])  # ~3.5s: both cover → a real margin ≈ 0.3


def test_selection_margin_counts_only_clips_measured_at_the_frame():
    """muvid#294: an unmeasured frame is the DP's 0, not a score. Two covering clips
    both unmeasured are not a toss-up (margin 0), and one measured beside one
    unmeasured is not a lead (margin = the measured score): both are NaN."""
    from muvid.footage.select_score import selection_margin

    hop = 0.1
    song = 6.0
    n = int(np.ceil(song / hop)) + 1
    t = np.arange(n) * hop
    aligns = [_align("A", 0.0, 6.0, song), _align("B", 0.0, 6.0, song)]
    # [0,2): both unmeasured; [2,4): A only; [4,6]: both measured, A 0.7 vs B 0.4
    a = np.where(t >= 2, 0.7, np.nan)
    b = np.where(t >= 4, 0.4, np.nan)
    tensor = make_tensor(aligns, {"A": a, "B": b}, hop=hop, n=n)
    margin = selection_margin(aligns, tensor, weights={"m": 1.0})
    assert np.isnan(margin[10])  # 1.0 s: neither measured
    assert np.isnan(margin[30])  # 3.0 s: only A measured
    assert margin[50] == pytest.approx(0.3, abs=1e-6)  # 5.0 s: a real margin


def test_determinism_same_input_same_output():
    from muvid.footage.select_score import weighted_selection

    aligns, song, ctx = _lambda_fixture()
    e1 = weighted_selection(aligns, song, context=ctx(1.0))
    e2 = weighted_selection(aligns, song, context=ctx(1.0))
    assert [(e.song_start, e.song_end, e.clip_id) for e in e1] == [
        (e.song_start, e.song_end, e.clip_id) for e in e2
    ]


# ---------------------------------------------------------------------------
# Registry dispatch: context passed only when declared; built-ins untouched
# ---------------------------------------------------------------------------


def test_weighted_is_listed_and_resolvable_lazily():
    assert "weighted" in S.list_strategies()
    fn = S.resolve_strategy("weighted")
    assert callable(fn)


def test_select_edl_passes_context_only_when_declared():
    seen = {}

    def ctx_strategy(alignments, song_duration, *, context=None):
        seen["got_context"] = context
        return [EdlEntry(0, 1, alignments[0].clip_id)]

    def plain_strategy(alignments, song_duration):
        seen["plain"] = True
        return [EdlEntry(0, 1, alignments[0].clip_id)]

    aligns = [_align("A", 0.0, 5.0, 5.0)]
    S.select_edl(ctx_strategy, aligns, 5.0, context="SENTINEL")
    assert seen["got_context"] == "SENTINEL"
    S.select_edl(plain_strategy, aligns, 5.0, context="SENTINEL")  # must not raise
    assert seen.get("plain") is True


def test_kwargs_strategy_receives_context():
    seen = {}

    def kw_strategy(alignments, song_duration, **kwargs):
        seen["context"] = kwargs.get("context")
        return [EdlEntry(0, 1, alignments[0].clip_id)]

    aligns = [_align("A", 0.0, 5.0, 5.0)]
    S.select_edl(kw_strategy, aligns, 5.0, context="X")
    assert seen["context"] == "X"


# -- composite renormalisation over AVAILABLE weight (muvid#19) ----------------


def _two_metric_tensor(*, available):
    """One clip, one frame, two metrics of equal weight; ``available`` masks metric 2.

    Metric 1 scores a perfect 1.0. Metric 2 is either measured-and-perfect, or not
    measured at all. The composite must read 1.0 in BOTH cases: an unmeasured metric
    is not evidence of badness.
    """
    from muvid.footage.scoring.grid import ScoreTensor

    S_arr = np.array([[[1.0, 1.0]]], dtype=np.float32)
    M = np.array([[[True, available]]])
    return ScoreTensor(
        clip_ids=["A"],
        metrics=["m1", "m2"],
        t0=0.0,
        hop_s=0.1,
        n=1,
        S=S_arr,
        M=M,
        raw=S_arr,
        norms={"m1": None, "m2": None},
    )


def test_composite_does_not_count_an_unavailable_metric_as_zero():
    # muvid#19: dividing by the FIXED total weight scores "could not measure this"
    # identically to "measured it, it is the worst possible" — which silently drags a
    # clip down for a metric that never ran. The denominator must be the weight
    # actually available at that frame.
    from muvid.footage.select_score import _composite

    aligns = [_align("A", 0.0, 1.0)]
    weights = {"m1": 1.0, "m2": 1.0}

    g_both, _ = _composite(_two_metric_tensor(available=True), weights, aligns)
    g_one, _ = _composite(_two_metric_tensor(available=False), weights, aligns)

    assert g_both[0][0] == pytest.approx(1.0)
    # Before the fix this was 0.5 — a perfect clip reading as half-bad because a
    # metric was unavailable.
    assert g_one[0][0] == pytest.approx(1.0)


def test_composite_is_zero_when_nothing_is_available():
    # A frame with no metric measured at all is genuinely unusable, and must be 0
    # rather than NaN: _prefix takes a cumulative sum, so one NaN would poison every
    # downstream segment reward.
    from muvid.footage.select_score import _composite

    aligns = [_align("A", 0.0, 1.0)]
    tensor = _two_metric_tensor(available=False)
    tensor.M[0, 0, 0] = False  # mask the other one too

    g, _ = _composite(tensor, {"m1": 1.0, "m2": 1.0}, aligns)
    assert g[0][0] == 0.0
    assert np.isfinite(g).all()


def test_composite_weights_the_available_metrics_proportionally():
    # Two metrics, unequal weights, one unavailable → the answer is the surviving
    # metric's own score, not a fraction of it.
    from muvid.footage.scoring.grid import ScoreTensor
    from muvid.footage.select_score import _composite

    S_arr = np.array([[[0.8, 0.2]]], dtype=np.float32)
    M = np.array([[[True, False]]])
    tensor = ScoreTensor(
        clip_ids=["A"],
        metrics=["m1", "m2"],
        t0=0.0,
        hop_s=0.1,
        n=1,
        S=S_arr,
        M=M,
        raw=S_arr,
        norms={"m1": None, "m2": None},
    )
    g, _ = _composite(tensor, {"m1": 0.4, "m2": 1.6}, [_align("A", 0.0, 1.0)])
    assert g[0][0] == pytest.approx(0.8)


# -- NA rather than 0.0 at the face-scoring boundary (muvid#19) ----------------


def test_face_sample_is_na_when_nothing_was_measured():
    # Three ways to have not measured a face; all must be NaN, none 0.0. Scoring them
    # 0.0 made them indistinguishable from a face that IS present and framed as badly
    # as the metric allows.
    from muvid.footage.scoring.frames import _face_sample

    def raises(_frame):
        raise RuntimeError("detector blew up")

    assert np.isnan(_face_sample(None, object()))  # no detector installed
    assert np.isnan(_face_sample(lambda _f: None, object()))  # detector found no face
    assert np.isnan(_face_sample(raises, object()))  # detector failed

    assert _face_sample(lambda _f: 0.75, object()) == pytest.approx(0.75)
    # A real, measured zero is still a zero — only *absence* becomes NA.
    assert _face_sample(lambda _f: 0.0, object()) == 0.0


# -- the fallback is visible to the caller (muvid#19, item 6) -------------------


def test_weighted_selection_reports_its_fallback_through_the_context():
    from muvid.footage.select_score import (
        SelectionContext,
        WeightedSelectionConfig,
        weighted_selection,
    )
    from muvid.footage.select_score import selection_notice

    hop, song = 0.1, 10.0
    n = int(np.ceil(song / hop)) + 1
    aligns = [_align("A", 0.0, 4.0, song), _align("B", 6.0, 4.0, song)]  # a gap
    tensor = make_tensor(
        aligns, {"A": np.full(n, 0.8), "B": np.full(n, 0.8)}, hop=hop, n=n
    )
    ctx = SelectionContext(
        tensor=tensor,
        beat_times=[1, 2, 3, 7, 8, 9],
        config=WeightedSelectionConfig(weights={"m": 1.0}, l_min_s=1.0, l_max_s=8.0),
    )
    weighted_selection(aligns, song, context=ctx)
    notice = selection_notice(ctx)
    assert notice["fallback"] == "best_confidence" and notice["cause"] == "coverage_gap"
    assert "not score-driven" in notice["message"]


def test_a_clean_run_has_no_notice():
    from muvid.footage.select_score import SelectionContext
    from muvid.footage.select_score import selection_notice

    assert selection_notice(SelectionContext(tensor=None)) is None
    assert selection_notice(None) is None


# -- composite + raw lanes under the caller's weights (muvid#19, item 5) --------


class _Fp:
    def __init__(self, aligns):
        self._aligns = aligns

    def load_alignments(self):
        return self._aligns


def test_the_composite_lane_follows_the_callers_weights_and_nulls_unmeasured():
    from muvid.footage.service import _clip_scores

    hop, song = 0.1, 4.0
    n = int(np.ceil(song / hop)) + 1
    aligns = [_align("A", 0.0, 4.0, song)]
    comp = np.full(n, 0.6)
    comp[:5] = np.nan  # not measurable: must read null, not 0.0
    tensor = make_tensor(aligns, {"A": comp}, hop=hop, n=n)
    out = _clip_scores(
        _Fp(aligns), tensor, {}, {"n": n}, "A", None, 1000, {"m": 2.0}, raw=True
    )
    lane = out["composite"]["values"]
    assert lane[:5] == [None] * 5
    assert lane[10] == pytest.approx(
        0.6, abs=1e-3
    )  # renormalised: weight 2 → still 0.6
    assert out["weights"] == {"m": 2.0}
    assert out["metrics"]["m"]["raw"][:5] == [None] * 5
    no_weight = _clip_scores(
        _Fp(aligns), tensor, {}, {"n": n}, "A", None, 1000, {"other": 1.0}, raw=False
    )
    assert no_weight["composite"]["values"] is None
    assert "raw" not in no_weight["metrics"]["m"]


def test_a_reused_context_does_not_carry_the_last_runs_fallback():
    from muvid.footage.select_score import (
        SelectionContext,
        WeightedSelectionConfig,
        selection_notice,
        weighted_selection,
    )

    hop, song = 0.1, 10.0
    n = int(np.ceil(song / hop)) + 1
    gappy = [_align("A", 0.0, 4.0, song), _align("B", 6.0, 4.0, song)]
    whole = [_align("A", 0.0, 10.0, song)]
    cfg = WeightedSelectionConfig(weights={"m": 1.0}, l_min_s=1.0, l_max_s=8.0)
    beats = [1, 2, 3, 4, 5, 6, 7, 8, 9]
    bad = SelectionContext(
        tensor=make_tensor(
            gappy, {"A": np.full(n, 0.8), "B": np.full(n, 0.8)}, hop=hop, n=n
        ),
        beat_times=beats,
        config=cfg,
    )
    weighted_selection(gappy, song, context=bad)
    assert selection_notice(bad)
    good = SelectionContext(
        tensor=make_tensor(whole, {"A": np.full(n, 0.8)}, hop=hop, n=n),
        beat_times=beats,
        config=cfg,
        report=bad.report,  # the SAME sink, as dataclasses.replace would share
    )
    weighted_selection(whole, song, context=good)
    assert selection_notice(good) is None


def test_nothing_to_select_from_is_not_a_fallback_worth_a_warning():
    from muvid.footage.select_score import SelectionContext, selection_notice

    ctx = SelectionContext(tensor=None)
    ctx.report.update({"fallback": "empty", "cause": "no_alignments"})
    assert selection_notice(ctx) is None
    ctx.report.clear()
    ctx.report.update({"cause": "dwell_relaxed"})
    assert selection_notice(ctx)["cause"] == "dwell_relaxed"


def test_bad_weights_and_unknown_metrics_are_refusals_not_tracebacks():
    from muvid.footage.errors import FootageError
    from muvid.footage.service import require_scorable

    class _P:
        def has_song(self):
            return True

        def load_alignments(self):
            return [object()]

    with pytest.raises(FootageError, match=r"unknown metric\(s\) \['bogus'\]"):
        require_scorable(_P(), metrics=["bogus"])
    assert require_scorable(_P(), metrics=["sharpness"])


def test_composite_lane_is_the_composite_with_nan_where_nothing_was_measured():
    """The public lane (muvid#184): the DP's composite where a weighted metric was
    measured, NaN (never the DP's 0) where none was, all-NaN for an unknown clip."""
    from muvid.footage.select_score import composite_lane

    weights = {"m1": 1.0, "m2": 1.0}
    lane = composite_lane(_two_metric_tensor(available=False), weights, "A")
    assert lane.tolist() == [pytest.approx(1.0)]
    nothing = _two_metric_tensor(available=False)
    nothing.M[0, 0, 0] = False
    assert np.isnan(composite_lane(nothing, weights, "A")).all()
    assert np.isnan(composite_lane(nothing, weights, "Z")).all()
    assert np.isnan(composite_lane(nothing, {"m3": 1.0}, "A")).all()  # no weight


# ---------------------------------------------------------------------------
# muvid#217: causes worded beside their source, the DP value pinned to span_rewards
# ---------------------------------------------------------------------------


def _emitted_causes() -> set[str]:
    """Every cause literal ``select_score`` can hand back: a ``cause=`` argument (every
    ``_Solved`` and ``_fallback`` names it), an assignment to ``cause``, and a
    ``"cause":`` dict value."""
    import ast
    import inspect

    from muvid.footage import select_score

    def strings(node):  # a literal, or literals joined by `or` / `x if c else y`
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return {node.value}
        if isinstance(node, ast.BoolOp):
            return set().union(*map(strings, node.values))
        if isinstance(node, ast.IfExp):
            return strings(node.body) | strings(node.orelse)
        return (
            set()
        )  # a value read from elsewhere (`report.get("cause")`) is not a cause

    found: set[str] = set()
    for node in ast.walk(ast.parse(inspect.getsource(select_score))):
        if isinstance(node, ast.keyword) and node.arg == "cause":
            found |= strings(node.value)
        elif isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and k.value == "cause":
                    found |= strings(v)
        elif isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "cause" for t in node.targets
        ):
            found |= strings(node.value)
    return found


def test_every_cause_the_dp_emits_is_worded_and_every_worded_cause_is_emitted():
    from muvid.footage.select_score import FALLBACK_CAUSES, RUN_CAUSES

    emitted = _emitted_causes()
    assert {"coverage_gap", "infeasible", "optimal"} <= emitted  # the scan works
    assert emitted <= set(FALLBACK_CAUSES) | set(RUN_CAUSES), (
        "a cause with no words: add it to select_score.FALLBACK_CAUSES"
    )
    assert set(FALLBACK_CAUSES) | set(RUN_CAUSES) <= emitted, (
        "a worded cause nothing emits"
    )
    assert not set(FALLBACK_CAUSES) & set(RUN_CAUSES)


def _random_fixture(seed, *, n_clips=3, song=24.0, hop=0.1, beat=0.5, **cfg_kw):
    from muvid.footage.select_score import SelectionContext, WeightedSelectionConfig

    rng = np.random.default_rng(seed)
    n = int(np.ceil(song / hop)) + 1
    aligns = [_align(chr(65 + c), 0.0, song, song) for c in range(n_clips)]
    comps = {
        a.clip_id: np.clip(
            np.repeat(rng.random(n // 20 + 1), 20)[:n] + 0.1 * rng.random(n), 0, 1
        )
        for a in aligns
    }
    tensor = make_tensor(aligns, comps, hop=hop, n=n)
    cfg = WeightedSelectionConfig(weights={"m": 1.0}, **cfg_kw)
    beats = list(np.arange(beat, song, beat))
    return (
        aligns,
        song,
        tensor,
        SelectionContext(tensor=tensor, beat_times=beats, config=cfg),
    )


def _relaxed_fixture():
    """C is the only clip over [5.0, 5.5): a 0.5 s shot below ``l_min_s`` = 2 that the
    DP can only take with the minimum dropped (``dwell_relaxed``)."""
    from muvid.footage.select_score import SelectionContext, WeightedSelectionConfig

    hop, song = 0.1, 10.0
    n = int(np.ceil(song / hop)) + 1
    aligns = [
        _align("A", 0.0, 5.0, song),
        _align("C", 4.9, 0.7, song),
        _align("B", 5.5, 4.5, song),
    ]
    tensor = make_tensor(
        aligns, {a.clip_id: np.full(n, 0.6) for a in aligns}, hop=hop, n=n
    )
    cfg = WeightedSelectionConfig(weights={"m": 1.0}, l_min_s=2.0, l_max_s=8.0)
    beats = list(np.arange(0.5, song, 0.5))
    return (
        aligns,
        song,
        tensor,
        SelectionContext(tensor=tensor, beat_times=beats, config=cfg),
    )


@pytest.mark.parametrize(
    "seed, cfg_kw, cause, max_entries",
    [
        (0, {}, "optimal", None),
        (1, {"lambda_switch": 0.1, "l_min_s": 0.5, "l_max_s": 3.0}, "optimal", None),
        # a long l_max overrun is charged: the penalty term must agree too
        (
            2,
            {"lambda_switch": 2.0, "l_max_s": 2.0, "l_max_overrun_penalty": 0.3},
            "optimal",
            None,
        ),
        (3, {"lambda_switch": 0.0, "l_min_s": 1.0}, "optimal", None),
        # the cut-count cap forces λ up: the objective must be the escalated λ's
        (1, {"lambda_switch": 0.05, "l_min_s": 0.5, "l_max_s": 3.0}, "optimal", 3),
        ("relaxed", {}, "dwell_relaxed", None),
    ],
)
def test_the_objective_is_the_span_rewards_of_its_edit_minus_a_switch_cost_per_cut(
    seed, cfg_kw, cause, max_entries, monkeypatch
):
    """muvid#217 item 3: ``span_rewards`` and the DP share one arithmetic, measured on
    the DP's own answer — so a candidate's reward is the reward the DP optimised. On
    every path that solves: optimal, λ escalated by the cut cap, minimum dropped."""
    from muvid.footage import select_score
    from muvid.footage.select_score import run_weighted, span_rewards

    if seed == "relaxed":
        aligns, song, tensor, ctx = _relaxed_fixture()
    else:
        aligns, song, tensor, ctx = _random_fixture(seed, **cfg_kw)
    if max_entries is not None:
        unescalated, _ = run_weighted(aligns, song, ctx)
        assert len(unescalated) > max_entries  # the premise: the cap bites
        monkeypatch.setattr(select_score, "MAX_EDL_ENTRIES", max_entries)
    entries, meta = run_weighted(aligns, song, ctx)
    assert meta["cause"] == cause
    if max_entries is not None:
        assert meta["lambda_effective"] > ctx.config.lambda_switch
    rewards = span_rewards(
        tensor,
        aligns,
        [(e.clip_id, e.song_start, e.song_end) for e in entries],
        config=ctx.config,
    )
    assert None not in rewards
    cuts = len(entries) - 1
    assert sum(rewards) - meta["lambda_effective"] * cuts == pytest.approx(
        meta["objective"], abs=1e-6
    )


def test_a_fallback_carries_no_objective():
    from muvid.footage.select_score import run_weighted

    aligns, song, tensor, ctx = _random_fixture(0)
    gap = [_align("A", 0.0, 8.0, song), _align("B", 12.0, 12.0, song)]
    _, meta = run_weighted(gap, song, ctx)
    assert meta["fallback"] == "best_confidence" and "objective" not in meta


def test_strategies_have_titles_shared_by_the_registry_and_the_strategies_op():
    from muvid.footage import service

    out = service.strategies()
    assert set(out["titles"]) == set(out["strategies"])
    assert out["titles"]["best_confidence"] == "Best-aligned video at each moment"
    assert out["titles"]["weighted"] == "Best footage by its scores"
    S.register_selection_strategy("my_rule_217", S.best_confidence)
    try:
        assert S.strategy_title("my_rule_217") == "My rule 217"
        S.register_selection_strategy("my_rule_217", S.best_confidence, title="Mine")
        assert S.strategy_title("my_rule_217") == "Mine"
        S.register_selection_strategy("my_rule_217", S.best_confidence)
        assert S.strategy_title("my_rule_217") == "My rule 217"  # not the old words
        assert S.strategy_title("_test_only") == "Test only"
        for blank in ("", "  "):
            with pytest.raises(ValueError, match="title"):
                S.register_selection_strategy("my_rule_217", S.fewest_cuts, title=blank)
            with pytest.raises(ValueError, match="title"):
                S.register_lazy_strategy("my_rule_217", "x:y", title=blank)
            # a refused call changed nothing
            assert S.resolve_strategy("my_rule_217") is S.best_confidence
            assert "my_rule_217" not in S._LAZY_STRATEGIES
    finally:
        S._STRATEGIES.pop("my_rule_217", None)
        S._TITLES.pop("my_rule_217", None)


# ---------------------------------------------------------------------------
# muvid#20 item 5: max_consecutive_from_same_clip, cut_on_beat
# ---------------------------------------------------------------------------


def _alternating_fixture(**cfg_kw):
    """Two clips that cover the whole 12 s song; A is best on [0,4) and [8,12), B on [4,8):
    the optimum switches twice, so a limit on neighbours of one clip is not the binding one."""
    from muvid.footage.select_score import SelectionContext, WeightedSelectionConfig

    song, hop = 12.0, 0.1
    n = int(song / hop) + 1
    t = np.arange(n) * hop
    a = np.where((t >= 4) & (t < 8), 0.2, 0.9)
    b = np.where((t >= 4) & (t < 8), 0.9, 0.2)
    aligns = [_align("A", 0.0, song, song), _align("B", 0.0, song, song)]
    tensor = make_tensor(aligns, {"A": a, "B": b}, hop=hop, n=n)
    cfg = WeightedSelectionConfig(
        weights={"m": 1.0}, l_min_s=0.5, lambda_switch=0.05, **cfg_kw
    )
    ctx = SelectionContext(
        tensor=tensor, beat_times=list(np.arange(0.5, song, 0.5)), config=cfg
    )
    return aligns, song, ctx


def test_default_limit_is_one_and_changes_nothing():
    from muvid.footage.select_score import WeightedSelectionConfig, run_weighted

    assert WeightedSelectionConfig().max_consecutive_from_same_clip == 1
    assert WeightedSelectionConfig().cut_on_beat is True
    aligns, song, ctx = _alternating_fixture()
    edl, _ = run_weighted(aligns, song, ctx)
    assert [(e.song_start, e.song_end, e.clip_id) for e in edl] == [
        (0.0, 4.0, "A"),
        (4.0, 8.0, "B"),
        (8.0, 12.0, "A"),
    ]


def test_a_limit_above_one_lets_neighbours_stay_on_a_clip_and_does_not_merge_them():
    """When the score is flat and one clip is best, a switching penalty of 0 plus an
    l_max overrun penalty can split a long take: with the limit at 2 two neighbours may
    show clip A, and the entries are not coalesced into one."""
    from muvid.footage.select_score import (
        SelectionContext,
        WeightedSelectionConfig,
        run_weighted,
    )

    song, hop = 12.0, 0.1
    n = int(song / hop) + 1
    aligns = [_align("A", 0.0, song, song), _align("B", 0.0, song, song)]
    tensor = make_tensor(
        aligns, {"A": np.full(n, 0.9), "B": np.full(n, 0.1)}, hop=hop, n=n
    )
    beats = list(np.arange(0.5, song, 0.5))

    def solve(k):
        cfg = WeightedSelectionConfig(
            weights={"m": 1.0},
            l_min_s=0.5,
            l_max_s=3.0,
            lambda_switch=0.0,
            l_max_overrun_penalty=0.5,
            max_consecutive_from_same_clip=k,
        )
        ctx = SelectionContext(tensor=tensor, beat_times=beats, config=cfg)
        return run_weighted(aligns, song, ctx)[0]

    with_one = solve(
        1
    )  # never the same clip twice in a row: A, B, A ... around the overrun
    assert all(x.clip_id != y.clip_id for x, y in zip(with_one, with_one[1:]))
    with_none = solve(None)
    assert {e.clip_id for e in with_none} == {"A"} and len(with_none) > 1  # not merged
    run = 0
    longest = 0
    for x, y in zip(with_two := solve(2), with_two[1:]):
        run = run + 1 if x.clip_id == y.clip_id else 0
        longest = max(longest, run + 1)
    assert longest <= 2  # never three in a row on one clip
    assert any(x.clip_id == y.clip_id for x, y in zip(with_two, with_two[1:]))
    # every variant is still a valid, contiguous edit of the whole song
    for edl in (with_one, with_two, with_none):
        validate_edl(edl, aligns, song, allow_unreliable=True)


@pytest.mark.parametrize("bad", [0, -1, 1.5, True, "2"])
def test_a_bad_limit_is_refused(bad):
    from muvid.footage.select_score import WeightedSelectionConfig

    with pytest.raises(ValueError, match="max_consecutive_from_same_clip"):
        WeightedSelectionConfig(max_consecutive_from_same_clip=bad)


def test_the_limit_and_cut_on_beat_come_through_config_and_the_dict():
    from muvid.footage.select_score import resolve_config

    cfg = resolve_config(
        config={"max_consecutive_from_same_clip": None, "cut_on_beat": False}
    )
    assert cfg.max_consecutive_from_same_clip is None and cfg.cut_on_beat is False
    d = cfg.to_dict()
    assert d["max_consecutive_from_same_clip"] is None and d["cut_on_beat"] is False


def test_cut_on_beat_off_lets_a_cut_land_off_the_beat_grid():
    from muvid.footage.select_score import (
        SelectionContext,
        WeightedSelectionConfig,
        run_weighted,
    )

    song, hop = 12.0, 0.1
    n = int(song / hop) + 1
    t = np.arange(n) * hop
    a = np.where(
        t < 3.3, 0.9, 0.1
    )  # A is best until 3.3 s, which is not a beat of 0.5 s
    b = np.where(t < 3.3, 0.1, 0.9)
    aligns = [_align("A", 0.0, song, song), _align("B", 0.0, song, song)]
    tensor = make_tensor(aligns, {"A": a, "B": b}, hop=hop, n=n)
    beats = list(np.arange(0.5, song, 0.5))

    def first_cut(on_beat):
        cfg = WeightedSelectionConfig(
            weights={"m": 1.0},
            l_min_s=0.5,
            lambda_switch=0.05,
            cut_on_beat=on_beat,
            free_cut_step_s=0.1,
        )
        edl, _ = run_weighted(
            aligns, song, SelectionContext(tensor=tensor, beat_times=beats, config=cfg)
        )
        return edl[0].song_end

    assert first_cut(True) in (3.0, 3.5)  # snapped to a beat
    assert abs(first_cut(False) - 3.3) < 0.051  # on the free grid, at the true change


# ---------------------------------------------------------------------------
# muvid#20 item 3: why each cut was chosen
# ---------------------------------------------------------------------------


def test_each_entry_says_why_it_was_chosen_and_the_edl_carries_it():
    from muvid.footage.select_score import run_weighted
    from muvid.mcp.footage_tools import _edl_json

    aligns, song, ctx = _alternating_fixture()
    edl, _ = run_weighted(aligns, song, ctx)
    a1, b, a2 = edl
    assert a1.scores == {"m": pytest.approx(0.9)} and b.scores == {
        "m": pytest.approx(0.9)
    }
    assert a1.reason.startswith("highest-scoring video here (0.90; next B 0.20)")
    assert not a1.coverage_forced and a1.forced_margin is None
    # the explanation survives the returned JSON and reads back to the same entry
    from muvid.footage.edl import _as_entry

    back = _as_entry(_edl_json(b))
    assert back.scores == b.scores and back.reason == b.reason


def test_a_clip_kept_over_a_higher_scoring_one_says_so_with_the_margin():
    """An edit that holds A over a span where B (also covering it) scores higher on average,
    as a person's edit or a held minimum shot does: coverage_forced, by the margin lost."""
    from muvid.footage.edl import EdlEntry
    from muvid.footage.select_score import WeightedSelectionConfig, explain_entries

    song, hop = 12.0, 0.1
    n = int(song / hop) + 1
    aligns = [_align("A", 0.0, song, song), _align("B", 0.0, song, song)]
    tensor = make_tensor(
        aligns, {"A": np.full(n, 0.5), "B": np.full(n, 0.8)}, hop=hop, n=n
    )
    cfg = WeightedSelectionConfig(weights={"m": 1.0})
    (e,) = explain_entries([EdlEntry(0.0, 12.0, "A")], aligns, tensor, cfg)
    assert e.coverage_forced and e.forced_margin == pytest.approx(0.3)
    assert e.reason.startswith("kept over higher-scoring B (0.80 vs 0.50)")
    (gap,) = explain_entries([EdlEntry(0.0, 12.0, "")], aligns, tensor, cfg)
    assert gap.reason == "" and gap.scores is None  # a gap has nothing to explain


def test_the_only_clip_covering_a_stretch_says_so():
    from muvid.footage.select_score import (
        SelectionContext,
        WeightedSelectionConfig,
        run_weighted,
    )

    song, hop = 6.0, 0.1
    n = int(song / hop) + 1
    aligns = [_align("A", 0.0, song, song)]
    tensor = make_tensor(aligns, {"A": np.full(n, 0.5)}, hop=hop, n=n)
    cfg = WeightedSelectionConfig(weights={"m": 1.0}, l_min_s=0.5)
    (e,), _ = run_weighted(
        aligns, song, SelectionContext(tensor=tensor, beat_times=[2.0, 4.0], config=cfg)
    )
    assert e.reason == "the only video covering this stretch" and not e.coverage_forced


def test_the_explanation_is_not_part_of_a_cuts_identity_and_an_old_edl_reads_unchanged():
    from muvid.footage.edl import EdlEntry, _as_entry

    plain = EdlEntry(0.0, 4.0, "A")
    explained = EdlEntry(
        0.0,
        4.0,
        "A",
        scores={"m": 0.5},
        reason="why",
        coverage_forced=True,
        forced_margin=0.1,
    )
    assert plain == explained and hash(plain) == hash(explained)
    old = _as_entry({"song_start": 0.0, "song_end": 4.0, "clip_id": "A"})
    assert (old.scores, old.reason, old.coverage_forced, old.forced_margin) == (
        None,
        "",
        False,
        None,
    )
    junk = _as_entry(
        {
            "song_start": 0.0,
            "song_end": 4.0,
            "clip_id": "A",
            "scores": "x",
            "reason": 3,
            "coverage_forced": "yes",
            "forced_margin": -1,
        }
    )
    assert (junk.scores, junk.reason, junk.coverage_forced, junk.forced_margin) == (
        None,
        "",
        False,
        None,
    )


def test_the_explanation_rides_the_editor_round_trip():
    from muvid.footage.edl import EdlEntry
    from muvid.footage.lacing_bridge import edl_annotations, edl_from_annotations

    e = EdlEntry(
        0.0,
        4.0,
        "A",
        scores={"m": 0.5},
        reason="why",
        coverage_forced=True,
        forced_margin=0.1,
    )
    anns = edl_annotations([e], song_asset_id="song", attributed_to="t")
    (back,) = edl_from_annotations(anns)  # entry dicts, as _as_entry reads them
    assert (
        back["scores"],
        back["reason"],
        back["coverage_forced"],
        back["forced_margin"],
    ) == (
        {"m": 0.5},
        "why",
        True,
        0.1,
    )
