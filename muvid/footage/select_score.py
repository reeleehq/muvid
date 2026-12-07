"""The score-driven ``weighted`` selection strategy: a beat-snapped semi-Markov Viterbi DP.

Given the fused score tensor ``S[clip, frame, metric]`` (from :mod:`muvid.footage.scoring.grid`)
and the master beat grid, choose which clip is on-air over each span of the song so that the
weighted composite reward is maximized, cuts land only on beat (or beat∪shot) boundaries,
shot lengths obey ``[L_min, L_max]``, and each switch pays a Potts penalty ``λ_switch``. The
same optimizer the Phase-2 editor steers (a manual pin becomes a hard constraint a re-solve
fills around).

The recurrence is the corrected form from the design's algorithm review
(``misc/docs/footage_scoring_design.md`` §4c′) — the load-bearing details:

- **Feasibility is CONTINUOUS containment** (``b_i ≥ offset_c − _EPS`` and
  ``b_j ≤ offset_c + duration_c + _EPS``), the *exact* check ``validate_edl`` runs — NOT a
  grid-frame mask (a sub-hop overhang would slip past a 10 Hz mask and make ``validate_edl``
  raise). So the emitted EDL passes ``validate_edl`` by construction.
- **Reward is a TIME integral of the normalized composite** ``ĝ = Σ_m w_m·S·M / W ∈ [0,1]``:
  ``R(c,i,j) = hop_s·(P[c][κ(b_j)] − P[c][κ(b_i)])`` (prefix-summed → O(1) per segment,
  hop/tempo-independent). A switch then costs ``λ_switch`` directly in those units
  ("a cut must earn ``λ_switch`` seconds of perfect-footage reward").
- **L_min is relaxed on the first & last segment**; an infeasible timeline is *classified*
  (coverage gap vs dwell-infeasible) and retried with ``L_min→0`` before any fallback —
  never a silent junk EDL.
- The ``allowed(i,j)`` clip-domain hook + the injectable boundary set make the Phase-2
  manual-pin re-solve a *pruning*, not a reformulation.
- **An unvouched alignment is a reward penalty, not a pruning** (muvid#88): a clip the
  aligner will not vouch for is charged :data:`UNVOUCHED_REWARD_PENALTY` reward-seconds
  per second, which is larger than the composite's whole range and therefore ranks trust
  above every METRIC, while leaving the clip reachable where it is the only coverage.
  Pruning it would be a second trust gate; scoring it as a metric column would let
  sharpness outbid it. It does **not** dominate the DP's non-composite terms — see the
  constant, which says what it does and does not buy.

numpy only (no cv2/torch): registered LAZILY in :mod:`muvid.footage.strategy` so
``import muvid.footage`` never pulls numpy.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Mapping, NamedTuple, Sequence

import numpy as np

from muvid.footage.edl import (
    MAX_EDL_ENTRIES,
    EdlEntry,
    FootageAlignment,
    _EPS,
    synced_length,
    validate_edl,
)
from muvid.footage.trust import TRUST_TIERS, UNVERIFIED, UNVOUCHED

_NEG_INF = float("-inf")

#: Default per-metric weights. A metric absent from the tensor collapses to weight 0
#: (its column simply doesn't exist), so a project scored without the lip-sync tier still
#: selects cleanly on the metrics it has.
DEFAULT_WEIGHTS: dict[str, float] = {
    "lip_sync_lse_c": 1.0,
    "motion_beat_bas": 0.8,
    "motion_onset_xcorr": 0.5,
    "sharpness": 0.4,
    "exposure": 0.3,
    "face_framing": 0.4,
    "stability_shake": 0.3,
}


@dataclass(frozen=True)
class WeightedSelectionConfig:
    """The score-driven "strategy" as a pure config object (open-closed).

    Adding a metric = a tensor column + a weight; no new strategy code.

    ``l_max_s`` is a SOFT target: a shot longer than it pays ``l_max_overrun_penalty`` per
    second of overrun (in the same "reward-seconds" units as ``lambda_switch``), rather than
    being forbidden. So a lone/best clip rolls past ``l_max_s`` when the only alternative is
    materially worse (no forced cutaway to bad footage), yet comparable clips still cut around
    ``l_max_s`` for variety. Segments are always different-clip (each = one shot).
    """

    weights: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    lambda_switch: float = 0.35  # seconds of perfect-footage reward a cut must earn
    l_min_s: float = 1.2  # min shot length (relaxed on the first & last segment)
    l_max_s: float = 8.0  # soft max shot length (overrun is penalized, not forbidden)
    l_max_overrun_penalty: float = 0.15  # reward-seconds lost per second past l_max_s
    boundary_mode: str = "beats"  # "beats" | "beats+shots"
    beat_unit: str = "beat"  # "beat" | "downbeat"
    #: How many CONSECUTIVE entries may show the same clip (muvid#20). ``1`` (the default,
    #: and what the DP always did) means every cut switches camera, so a shot is one
    #: unbroken take. ``k >= 2`` lets up to ``k`` neighbouring entries stay on one clip, and
    #: ``None`` removes the limit: the entries are then NOT coalesced, so a later look or
    #: punch-in can make each one a jump cut on the same take. Each extra cut still pays
    #: ``lambda_switch``.
    max_consecutive_from_same_clip: int | None = 1
    #: ``True`` (the default) puts cuts only on beats (and shot or pin boundaries, see
    #: ``boundary_mode``); ``False`` lets a cut land anywhere on a regular grid of
    #: ``free_cut_step_s`` seconds instead (muvid#20).
    cut_on_beat: bool = True
    free_cut_step_s: float = (
        0.25  # the grid a cut may land on when ``cut_on_beat`` is off
    )

    def __post_init__(self):
        k = self.max_consecutive_from_same_clip
        if k is not None and (isinstance(k, bool) or not isinstance(k, int) or k < 1):
            raise ValueError(
                "max_consecutive_from_same_clip must be a whole number >= 1, or None "
                f"for no limit: {k!r}"
            )
        if not isinstance(self.cut_on_beat, bool):
            raise ValueError(f"cut_on_beat must be true or false: {self.cut_on_beat!r}")
        if not self.free_cut_step_s > 0:
            raise ValueError(
                f"free_cut_step_s must be above zero: {self.free_cut_step_s!r}"
            )

    def to_dict(self) -> dict:
        return {
            "weights": dict(self.weights),
            "lambda_switch": self.lambda_switch,
            "l_min_s": self.l_min_s,
            "l_max_s": self.l_max_s,
            "l_max_overrun_penalty": self.l_max_overrun_penalty,
            "boundary_mode": self.boundary_mode,
            "beat_unit": self.beat_unit,
            "max_consecutive_from_same_clip": self.max_consecutive_from_same_clip,
            "cut_on_beat": self.cut_on_beat,
            "free_cut_step_s": self.free_cut_step_s,
        }


#: Named presets — a filled-in config. "energetic" = many short cuts; "contemplative" = long
#: dwells, few cuts.
PRESETS: dict[str, WeightedSelectionConfig] = {
    "energetic": WeightedSelectionConfig(
        weights={**DEFAULT_WEIGHTS, "motion_beat_bas": 1.0, "motion_onset_xcorr": 0.8},
        lambda_switch=0.2,
        l_min_s=0.8,
        l_max_s=4.0,
        l_max_overrun_penalty=0.25,  # push cuts (short energetic shots)
    ),
    "contemplative": WeightedSelectionConfig(
        weights={**DEFAULT_WEIGHTS, "sharpness": 0.6, "face_framing": 0.6},
        lambda_switch=0.6,
        l_min_s=3.0,
        l_max_s=12.0,
        l_max_overrun_penalty=0.05,  # tolerate long dwells
    ),
}


#: Each preset in plain words — what ``strategies()`` publishes so a screen can offer a
#: feel without hard-coding the names (muvid#295). Keys are exactly :data:`PRESETS`'.
PRESET_WORDS: dict[str, dict[str, str]] = {
    "energetic": {
        "title": "Energetic",
        "description": "Many short shots, favouring footage that moves with the music.",
    },
    "contemplative": {
        "title": "Contemplative",
        "description": "Long, sharp shots and few cuts, favouring large, central faces.",
    },
}


def resolve_config(
    *,
    preset: str | None = None,
    weights: Mapping[str, float] | None = None,
    config: Mapping | None = None,
) -> WeightedSelectionConfig:
    """Build a :class:`WeightedSelectionConfig` from an optional preset + overrides.

    Precedence: preset (or the default) < ``config`` dict fields < explicit ``weights``.
    """
    base = PRESETS.get(preset) if preset else None
    cfg = base or WeightedSelectionConfig()
    if config:
        known = {
            k: config[k]
            for k in (
                "lambda_switch",
                "l_min_s",
                "l_max_s",
                "l_max_overrun_penalty",
                "boundary_mode",
                "beat_unit",
                "max_consecutive_from_same_clip",
                "cut_on_beat",
                "free_cut_step_s",
            )
            if k in config
        }
        if "weights" in config and config["weights"]:
            known["weights"] = {**cfg.weights, **dict(config["weights"])}
        cfg = replace(cfg, **known)
    if weights:
        cfg = replace(cfg, weights={**cfg.weights, **dict(weights)})
    return cfg


@dataclass(frozen=True)
class SelectionContext:
    """Everything the score-driven strategy needs beyond ``(alignments, song_duration)``.

    ``tensor`` is the fused :class:`~muvid.footage.scoring.grid.ScoreTensor` (or ``None`` → the
    strategy raises a clear "run scoring first"). ``shot_boundaries`` (clip_id → song-times)
    is consumed only when ``config.boundary_mode == "beats+shots"``. ``pins`` (Phase 2) is a
    list of ``(song_start, song_end, clip_id)`` hard constraints.
    """

    tensor: (
        object | None
    )  # ScoreTensor (typed loosely to avoid importing grid eagerly here)
    beat_times: Sequence[float] = ()
    downbeat_times: Sequence[float] = ()
    shot_boundaries: Mapping[str, Sequence[float]] | None = None
    pins: Sequence[tuple] | None = None
    config: WeightedSelectionConfig = field(default_factory=WeightedSelectionConfig)
    #: A sink the strategy WRITES its run meta into (``fallback``/``cause``/``config``/
    #: ``lambda_effective``), so the caller learns what the DP did without
    #: ``SelectionStrategy`` changing its ``list[EdlEntry]`` return type. The context is
    #: frozen; the dict is not, and it is excluded from equality (muvid#19).
    report: dict = field(default_factory=dict, compare=False, repr=False)
    #: Metrics the persisted scores hold but that are STALE (muvid#206): ``tensor``
    #: reads them as not measured, so the cut ignores them, and the caller is told.
    stale_metrics: Sequence[str] = ()


# ---------------------------------------------------------------------------
# The registered strategy
# ---------------------------------------------------------------------------


def weighted_selection(
    alignments: Sequence[FootageAlignment],
    song_duration: float,
    *,
    context: SelectionContext | None = None,
) -> list[EdlEntry]:
    """The ``weighted`` :data:`~muvid.footage.strategy.SelectionStrategy` (score-driven DP).

    Requires a :class:`SelectionContext` carrying a score tensor. Raises a clear error if
    scores are absent so the MCP layer can say "run muvid_score_footage first".
    """
    if context is None or context.tensor is None:
        raise ValueError(
            "the 'weighted' strategy needs score tracks — run scoring first "
            "(muvid_score_footage), then assemble with strategy='weighted'"
        )
    entries, meta = run_weighted(alignments, song_duration, context)
    context.report.clear()  # a reused context must not carry the last run's fallback
    context.report.update(meta)
    return entries


def selection_notice(context) -> dict | None:
    """What the ``weighted`` DP did that the caller must be told, or ``None``.

    Reads the ``report`` sink :func:`weighted_selection` filled. A DP that deferred to
    ``best_confidence`` hands back a plausible edit that is NOT the score-optimal one,
    and ``strategy: weighted`` alone would be a lie about it (muvid#19). ``fallback``
    names what ran instead; ``dwell_relaxed`` is the milder case where the minimum shot
    length had to be dropped to find any edit. Nothing to say when there was nothing to
    select from (``empty``: a project with no placed footage is cut to the music).
    """
    report = getattr(context, "report", None) or {}
    stale = list(getattr(context, "stale_metrics", ()) or ())
    if report.get("fallback") and report["fallback"] != "empty":
        notice = {
            "fallback": report["fallback"],
            "cause": report.get("cause"),
            "message": f"the weighted strategy could not optimise this edit "
            f"({report.get('cause')}) and used {report['fallback']} instead — "
            "the cuts are not score-driven",
        }
    elif report.get("cause") == "dwell_relaxed":
        notice = {
            "cause": "dwell_relaxed",
            "message": "no edit satisfied the minimum shot length; it was dropped "
            "(l_min_s=0) to find one",
        }
    elif stale:
        notice = {"message": ""}
    else:
        return None
    if stale:  # the cut ran without these (muvid#206): never silently
        said = (
            f"the scores of {', '.join(stale)} are stale (the beat grid changed) and "
            "were left out of the cut — re-run score_footage"
        )
        notice["stale_metrics"] = stale
        notice["message"] = (
            f"{notice['message']}; {said}" if notice["message"] else said
        )
    return notice


def run_weighted(
    alignments: Sequence[FootageAlignment],
    song_duration: float,
    context: SelectionContext,
) -> tuple[list[EdlEntry], dict]:
    """Run the DP and return ``(edl, meta)``; ``meta`` carries any fallback + its cause."""
    tensor = context.tensor
    cfg = context.config
    aligns = list(alignments)
    if not aligns:
        return [], {"fallback": "empty", "cause": "no_alignments"}
    # v1 grids are t0=0 (the persistence + _kappa handle t0, but the boundary set and
    # margins assume it); assert rather than silently mis-map a non-zero-origin grid.
    assert tensor.t0 == 0.0, (
        f"weighted selector assumes a t0=0 grid; got t0={tensor.t0}"
    )

    boundaries = _boundary_set(aligns, tensor, context, cfg)
    composite, W = dp_composite(tensor, aligns, config=cfg)
    if W <= 0:
        # No weighted metric present in the tensor → nothing to optimize; defer to the
        # alignment-only default rather than emit an arbitrary path.
        return _fallback(aligns, song_duration, cause="no_weighted_metrics")

    entries, cause, objective = _viterbi(aligns, boundaries, composite, tensor, cfg)
    solved_cfg = cfg  # the config that actually produced `entries` (escalate on THIS)
    if entries is None:
        # Infeasible: classify, retry with the L_min floor dropped, then fall back.
        if cause == "coverage_gap":
            # best_confidence will surface the same gap via validate_edl — keep the UX identical.
            return _fallback(aligns, song_duration, cause="coverage_gap")
        # Drop L_min (a required mid-song short segment can be < L_min). L_max is already
        # soft, so this is the only shot-length relaxation needed. Guaranteed feasible for a
        # gapless timeline, so this is the real safety net — best_confidence is last resort.
        relaxed = replace(cfg, l_min_s=0.0)
        entries, cause2, objective = _viterbi(
            aligns, boundaries, composite, tensor, relaxed
        )
        if entries is None:
            return _fallback(aligns, song_duration, cause=cause2 or "infeasible")
        solved_cfg = relaxed
        cause = "dwell_relaxed"

    # Escalate lambda_switch (on the config that solved) if the cut count blows the cap.
    # `lam` moves only with a solve that succeeded, so `lambda_effective` is always the
    # λ that `entries` and `objective` were solved at; λ = 0 cannot be escalated.
    lam = solved_cfg.lambda_switch
    tries = 0
    while len(entries) > MAX_EDL_ENTRIES and tries < 6 and lam > 0:
        trial = lam * 2.0
        escalated = _viterbi(
            aligns,
            boundaries,
            composite,
            tensor,
            replace(solved_cfg, lambda_switch=trial),
        )
        if escalated.entries is None:  # feasibility is λ-independent: shouldn't happen
            break  # keep the last good `entries`
        entries, objective, lam = escalated.entries, escalated.objective, trial
        tries += 1
    if len(entries) > MAX_EDL_ENTRIES:
        raise ValueError(
            f"the weighted edit needs {len(entries)} cuts (> the {MAX_EDL_ENTRIES} cap); "
            "raise lambda_switch or l_min_s"
        )

    # Tautology by construction — a self-check that what this solver just emitted is
    # structurally valid. `allow_unreliable=True` because the trust question is not
    # this call's to answer: a strategy PROPOSES, and the refusal belongs at the gate
    # the render passes through (muvid#59). Refusing here would also make the weighted
    # strategy behave differently from every other one, which all return their proposal
    # and are gated by the caller.
    validated = validate_edl(entries, aligns, song_duration, allow_unreliable=True)
    validated = explain_entries(validated, aligns, tensor, solved_cfg)
    meta = {
        "strategy": "weighted",
        "cuts": len(validated),
        "cause": cause,
        "config": cfg.to_dict(),
        "lambda_effective": lam,
        # the DP's best total: the summed segment rewards (`span_rewards` of the edit)
        # minus `lambda_effective` per cut — pinned by a test, so a reader of either
        # can trust it is the other's arithmetic (muvid#217)
        "objective": objective,
    }
    return validated, meta


def explain_entries(entries, aligns, tensor, cfg) -> list[EdlEntry]:
    """``entries`` with why each cut was chosen (muvid#20 item 3), by the DP's own
    arithmetic (:func:`dp_composite`), so the numbers cannot drift from the choice.

    Per entry: ``scores`` (each measured metric's mean normalised score over the span for
    the chosen clip), ``reason`` (one sentence), and, when another clip that covers the
    whole span scored higher, ``coverage_forced`` with ``forced_margin`` (the mean composite
    it lost by). A gap entry, or a span holding no grid frame, is returned as it was.
    """
    rows, total = dp_composite(tensor, aligns, config=cfg)
    if total <= 0:
        return list(entries)
    by_id = {a.clip_id: (i, a) for i, a in enumerate(aligns)}
    weights = {m: w for m, w in cfg.weights.items() if w > 0 and m in tensor.metrics}
    out = []
    for e in entries:
        ki = _kappa(e.song_start, tensor.hop_s, tensor.n, tensor.t0)
        kj = _kappa(e.song_end, tensor.hop_s, tensor.n, tensor.t0)
        if e.is_gap or e.clip_id not in by_id or kj <= ki:
            out.append(e)
            continue
        ci, _ = by_id[e.clip_id]
        mean = lambda row: float(np.mean(row[ki:kj]))  # noqa: E731
        chosen = mean(rows[ci])
        rivals = [
            (mean(rows[i]), a.clip_id)
            for i, a in enumerate(aligns)
            if a.clip_id != e.clip_id
            and e.song_start >= a.offset_s - _EPS
            and e.song_end <= a.offset_s + synced_length(a) + _EPS
        ]
        best_rival, rival_id = max(rivals, default=(None, None))
        scores = _mean_scores(tensor, e.clip_id, ki, kj, weights)
        forced = best_rival is not None and best_rival > chosen + 1e-9
        if best_rival is None:
            reason = "the only video covering this stretch"
        elif forced:
            reason = (
                f"kept over higher-scoring {rival_id} ({best_rival:.2f} vs {chosen:.2f}): "
                "the minimum shot length, the cost of a cut or the run limit held it"
            )
        else:
            reason = (
                f"highest-scoring video here ({chosen:.2f}; next {rival_id} "
                f"{best_rival:.2f})"
            )
        out.append(
            replace(
                e,
                scores=scores or None,
                reason=reason,
                coverage_forced=forced,
                forced_margin=round(best_rival - chosen, 4) if forced else None,
            )
        )
    return out


def _mean_scores(tensor, clip_id, ki, kj, weights) -> dict:
    """Each weighted metric's mean normalised score for ``clip_id`` over frames
    ``[ki, kj)`` where it was measured; a metric never measured there is left out."""
    ci = tensor.clip_ids.index(clip_id) if clip_id in tensor.clip_ids else None
    if ci is None:
        return {}
    out = {}
    for m in weights:
        mi = tensor.metric_index(m)
        valid = np.asarray(tensor.M[ci, ki:kj, mi], dtype=bool)
        if valid.any():
            out[m] = round(
                float(np.mean(np.asarray(tensor.S[ci, ki:kj, mi])[valid])), 4
            )
    return out


# ---------------------------------------------------------------------------
# Boundaries, composite, prefix sums
# ---------------------------------------------------------------------------


def _cover_span(aligns: Sequence[FootageAlignment]) -> tuple[float, float]:
    return (
        min(a.coverage[0] for a in aligns),
        max(a.coverage[1] for a in aligns),
    )


def _boundary_set(
    aligns, tensor, context: SelectionContext, cfg, *, stride_s: float | None = None
) -> list[float]:
    cover_start, cover_end = _cover_span(aligns)
    beats = context.beat_times
    if cfg.beat_unit == "downbeat" and len(context.downbeat_times):
        beats = context.downbeat_times
    pts = {round(cover_start, 6), round(cover_end, 6)}
    if cfg.cut_on_beat and stride_s is None:
        for b in beats:
            if cover_start - _EPS <= b <= cover_end + _EPS:
                pts.add(round(float(b), 6))
    else:  # a cut may land anywhere on a regular grid (never finer than the score hop)
        step = max(stride_s or cfg.free_cut_step_s, tensor.hop_s)
        t = cover_start + step
        while t < cover_end - _EPS:
            pts.add(round(t, 6))
            t += step
    if cfg.boundary_mode == "beats+shots" and context.shot_boundaries:
        for _cid, shots in context.shot_boundaries.items():
            for s in shots:
                if cover_start - _EPS <= s <= cover_end + _EPS:
                    pts.add(round(float(s), 6))
    if context.pins:
        for ps, pe, _cid in context.pins:
            for p in (ps, pe):
                if cover_start - _EPS <= p <= cover_end + _EPS:
                    pts.add(round(float(p), 6))
    hop = tensor.hop_s
    B = _dedup(sorted(pts), tol=hop / 2.0)
    # Pin the exact endpoints (invariant: b_0=cover_start, b_m=cover_end). _dedup keeps the
    # rightmost of a near-tie, so a beat just after cover_start would otherwise replace it and
    # drop the head span; a beat just before cover_end would drop the tail.
    if B:
        B[0] = round(cover_start, 6)
        B[-1] = round(cover_end, 6)
    return B


def _segment_predicates(aligns, B, *, l_min: float):
    """``(contains, feasible)`` over segment ``[B_i, B_j)`` on clip index ``c`` — THE
    rule for which segments exist, shared by the DP and :func:`candidates_from` so the
    two cannot drift (muvid#18 item 3)."""
    m = len(B) - 1

    def contains(c, i, j):
        a = aligns[c]
        return (
            B[i] >= a.offset_s - _EPS and B[j] <= a.offset_s + synced_length(a) + _EPS
        )

    def feasible(c, i, j):
        length = B[j] - B[i]
        if length <= _EPS:  # l_max is SOFT (penalized in seg_reward), not a hard cap
            return False
        l_min_eff = 0.0 if (i == 0 or j == m) else l_min
        if length < l_min_eff - _EPS:
            return False
        return contains(c, i, j)

    return contains, feasible


class Candidate(NamedTuple):
    """One segment the ``weighted`` DP may choose: a clip held over a stretch of the
    song, with the reward the DP would earn for it (no switch cost: that belongs to a
    cut between segments). ``id`` is stable for the same clip and stretch."""

    id: str
    clip_id: str
    song_start: float
    song_end: float
    reward: float


def candidates_from(
    alignments: Sequence[FootageAlignment],
    context: SelectionContext,
    *,
    stride_s: float | None = None,
    top: int | None = None,
) -> list[Candidate]:
    """Every segment the ``weighted`` DP could choose, as an enumerable list (muvid#18).

    The boundary set, the feasibility rule and the reward are the DP's own
    (:func:`_boundary_set`, :func:`_segment_predicates`, :func:`_seg_reward`), lifted
    out so a caller can see, rank and score the options instead of only the winning
    path. ``stride_s`` replaces the cut grid by a regular one of that step (never finer
    than the score hop; item 4) in place of the beats; ``top`` keeps the best that many
    by reward. Sorted by reward, best first, ties by song time. Empty when the scores
    hold no weighted metric or nothing is aligned.
    """
    aligns = list(alignments)
    tensor = context.tensor
    if not aligns or tensor is None:
        return []
    if stride_s is not None and not stride_s > 0:
        raise ValueError(f"stride_s must be above zero: {stride_s!r}")
    cfg = context.config
    composite, total = dp_composite(tensor, aligns, config=cfg)
    if total <= 0:
        return []
    B = _boundary_set(aligns, tensor, context, cfg, stride_s=stride_s)
    _contains, feasible = _segment_predicates(aligns, B, l_min=cfg.l_min_s)
    prefixes = [_prefix(row) for row in composite]
    hop, n, t0 = tensor.hop_s, tensor.n, tensor.t0
    kap = [_kappa(b, hop, n, t0) for b in B]
    max_seg_s = max(4.0 * cfg.l_max_s, cfg.l_max_s + 8.0)  # the DP's transition window
    out: list[Candidate] = []
    for i in range(len(B) - 1):
        for j in range(i + 1, len(B)):
            if B[j] - B[i] > max_seg_s + _EPS and i > 0:
                break
            for c, a in enumerate(aligns):
                if feasible(c, i, j):
                    r = _seg_reward(
                        prefixes[c], kap[i], kap[j], B[j] - B[i], hop=hop, cfg=cfg
                    )
                    cid = a.clip_id
                    out.append(
                        Candidate(f"{cid}@{B[i]:.3f}-{B[j]:.3f}", cid, B[i], B[j], r)
                    )
    out.sort(key=lambda x: (-x.reward, x.song_start, x.clip_id))
    return out if top is None else out[: max(0, top)]


def _dedup(xs: Sequence[float], *, tol: float) -> list[float]:
    out: list[float] = []
    for x in xs:
        if not out or x - out[-1] > tol:
            out.append(x)
        else:
            out[-1] = x  # keep the later (rightmost) of a near-tie
    return out


def _composite(
    tensor, weights: Mapping[str, float], aligns
) -> tuple[np.ndarray, float]:
    """``ĝ[clip_in_align_order, frame]`` = Σ_m w_m·S·M / Σ_m w_m·M ∈ [0,1]; also returns W.

    Rows are ordered to match ``aligns`` (the selector indexes clips by alignment order).
    Metrics in ``weights`` but absent from the tensor contribute nothing (weight → 0).

    **The denominator is the weight actually AVAILABLE at that frame, not the fixed
    total.** A masked metric contributes 0 to the numerator, so dividing by the total
    would score "we could not measure this" identically to "we measured it and it is
    the worst possible" — which is how an unavailable metric silently drags a clip
    down. Renormalising over available weight makes an absent metric *not counted*
    rather than *counted as zero* (muvid#19).

    Where NO metric is available for a frame, ``g`` is 0 rather than NaN: ``_prefix``
    takes a cumulative sum over this array, and a single NaN would poison every
    downstream segment reward. A frame with nothing measured is genuinely unusable, so
    0 is also the right ranking; the distinction that matters is the one above.
    """
    return _composite_rows(tensor, weights, [a.clip_id for a in aligns])


def _weight_vector(tensor, weights: Mapping[str, float]) -> np.ndarray:
    return np.array(
        [max(0.0, float(weights.get(m, 0.0))) for m in tensor.metrics],
        dtype=np.float64,
    )


def _composite_rows(
    tensor, weights: Mapping[str, float], clip_ids: Sequence[str]
) -> tuple[np.ndarray, float]:
    """:func:`_composite` for a list of clip ids, in that order."""
    w = _weight_vector(tensor, weights)
    W = float(w.sum())
    g = np.zeros((len(clip_ids), tensor.n), dtype=np.float64)
    if W <= 0:
        return g, 0.0
    S = np.nan_to_num(np.asarray(tensor.S, dtype=np.float64), nan=0.0)
    M = np.asarray(tensor.M, dtype=np.float64)
    num = (S * M) @ w  # [n_clips_tensor, n]
    den = M @ w  # per-frame available weight
    contrib = np.divide(num, den, out=np.zeros_like(num), where=den > 0)
    for ai, cid in enumerate(clip_ids):
        if cid in tensor.clip_ids:
            g[ai] = contrib[tensor.clip_ids.index(cid)]
    return g, W


def composite_lane(tensor, weights: Mapping[str, float], clip_id: str) -> np.ndarray:
    """One clip's weighted composite, frame by frame on the song grid — what the
    ``weighted`` strategy ranks it by — with ``NaN`` where no weighted metric was
    measured (muvid#184).

    It is the composite BEFORE the unvouched-clip demotion the DP adds on top
    (:data:`UNVOUCHED_REWARD_PENALTY`). The DP itself reads 0 at an unmeasured frame (a
    cumulative sum cannot hold a NaN); a reader that drew that 0 as a real low score
    would be the muvid#19 defect one layer up, hence the NaN. All-NaN when the clip is
    not in the tensor or no metric carries weight.
    """
    if clip_id not in tensor.clip_ids:
        return np.full(tensor.n, np.nan)
    g, total = _composite_rows(tensor, weights, [clip_id])
    if total <= 0:
        return np.full(tensor.n, np.nan)
    return np.where(_measured_rows(tensor, weights, [clip_id])[0], g[0], np.nan)


def _measured_rows(
    tensor, weights: Mapping[str, float], clip_ids: Sequence[str]
) -> np.ndarray:
    """``measured[clip, frame]``: some WEIGHTED metric was measured there, so the
    composite is a score and not :func:`_composite_rows`'s 0 for "nothing to go on"
    (muvid#184, muvid#294). False for a clip absent from the tensor."""
    w = _weight_vector(tensor, weights)
    out = np.zeros((len(clip_ids), tensor.n), dtype=bool)
    for ai, cid in enumerate(clip_ids):
        if cid in tensor.clip_ids:
            out[ai] = (tensor.M[tensor.clip_index(cid)].astype(float) @ w) > 0
    return out


#: Reward-seconds per second charged to a clip the aligner will not vouch for. The
#: composite ĝ is normalized to ``[0, 1]``, so anything ``> 1.0`` dominates it: over the
#: same span a vouched clip at ĝ=0 outscores an unvouched one at ĝ=1, whatever the
#: weights say. It is a demotion and not a prohibition — where nothing else covers the
#: span the DP must still use the clip, pays the penalty on every path equally, and the
#: choice is unaffected.
#:
#: **What it does NOT buy, measured rather than assumed.** "No weighting can buy an
#: unvouched clip a span another clip covers" is true of the reward INTEGRAL and false of
#: the DP as a whole, because two of the DP's terms are not composite reward at all:
#:
#: - ``l_max_overrun_penalty`` is caller-settable through ``config``. At 0.9, a single
#:   40 s vouched clip is cut away from every 10 s: measured, ``BAD`` at 10-12, 20-22 and
#:   30-32 s, all of them spans the vouched clip covers.
#: - ``_viterbi``'s transition window ``max_seg_s`` (4x ``l_max`` = 32 s at the defaults)
#:   is a PERFORMANCE bound, and consecutive segments must be different clips — so a
#:   vouched take longer than the cap cannot be one segment and the optimizer is forced
#:   to cut away and back. Measured under the default config, a 2 s opener plus one 58 s
#:   vouched clip gives ``[(0,2,O), (2,34,V), (34,36,BAD), (36,60,V)]``.
#:
#: Raising the penalty does not fix either: both are structural, not a scoring tie the
#: penalty is competing in. What repairs them is
#: :func:`~muvid.footage.edl._absorb_neighbour`, which hands such a span back to the
#: vouched cut on either side of it — losslessly, because that clip already covers it —
#: rather than letting the recovery gap footage the shoot actually has. Keep that pairing
#: in mind before changing either half.
#:
#: Not a config field, and not a tensor column, deliberately. A column would be
#: *commensurate* with sharpness and lip-sync — a sharp unvouched clip could outrank a
#: dull vouched one, which is exactly the trade muvid#88 says must not be available —
#: and a config field would let the preference be tuned away silently by a caller
#: passing ``config=`` to the MCP tool.
#:
#: **The trust tiers are ORDERED, and the penalties must keep them so** (muvid#16):
#: unvouched > unverified + the composite's range, so the DP never takes an unvouched
#: clip over a vouched one on the strength of the vouched one's unverified stretch —
#: :func:`~muvid.footage.edl.exclude_unvouched` would then black that span out (the
#: #16 slice-2 review measured exactly that with equal penalties). Raised from 2.0 to
#: make room for the tier below it; a test pins the ordering.
UNVOUCHED_REWARD_PENALTY = UNVOUCHED.penalty  # the table is the SSOT
#: The charge per second of a clip's UNVERIFIED stretch — footage its measured spans say
#: does not match the song there (muvid#16 slice 2): above the composite's whole range,
#: so a confirmed clip always outranks it on any metric, and below the unvouched charge
#: by more than that range (see above). Not a config field, for the same reason.
UNVERIFIED_REWARD_PENALTY = UNVERIFIED.penalty


def _demote_distrusted(composite: np.ndarray, aligns, tensor) -> np.ndarray:
    """Charge each trust tier's penalty per second on the grid frames where a clip is
    in that tier (:data:`muvid.footage.trust.TRUST_TIERS`: unvouched clips, muvid#88;
    unverified stretches, muvid#16) — the ``weighted`` form of the same preference the
    alignment-only built-ins apply in :func:`muvid.footage.trust.prefer_trusted`.

    Applied to the composite the DP integrates rather than inside ``feasible()``, so it
    demotes without pruning: the clip stays reachable where it is the only coverage,
    which is what keeps a refusal a refusal and not a silently missing source. And not
    inside :func:`_composite`, because that also feeds :func:`selection_margin`, a
    diagnostic about how close two clips are on SCORE: trust is not a score.
    """

    def frame(t: float) -> int:
        if math.isinf(t):
            return 0 if t < 0 else tensor.n
        return _kappa(t, tensor.hop_s, tensor.n, tensor.t0)

    for tier in TRUST_TIERS:
        for ai, a in enumerate(aligns):
            for start, end in tier.intervals(a):
                composite[ai, frame(start) : frame(end)] -= tier.penalty
    return composite


def _prefix(g_row: np.ndarray) -> np.ndarray:
    """P[k] = Σ_{k'<k} g_row[k'] with a leading 0 (length n+1)."""
    p = np.empty(g_row.shape[0] + 1, dtype=np.float64)
    p[0] = 0.0
    np.cumsum(g_row, out=p[1:])
    return p


def _seg_reward(prefix, ki: int, kj: int, length: float, *, hop: float, cfg) -> float:
    """A segment's reward: the time-integral of the composite over grid frames
    ``[ki, kj)`` MINUS the soft penalty for exceeding ``l_max`` — THE arithmetic, shared
    by the DP and :func:`span_rewards` so the two cannot drift."""
    r = hop * float(prefix[kj] - prefix[ki])
    return r - cfg.l_max_overrun_penalty * max(0.0, length - cfg.l_max_s)


def dp_composite(tensor, aligns, *, config) -> "tuple[np.ndarray, float]":
    """THE per-frame reward the ``weighted`` DP integrates, one row per alignment: the
    composite under ``config``'s weights (0 where nothing is measured) with the
    unvouched-clip demotion (:data:`UNVOUCHED_REWARD_PENALTY`) and the unverified-
    stretch one (:data:`UNVERIFIED_REWARD_PENALTY`, muvid#16); and the total weight,
    ``0`` when no weighted metric is in the tensor (the DP then does not run)."""
    composite, total = _composite(tensor, config.weights, aligns)
    return _demote_distrusted(composite, aligns, tensor), total


def span_rewards(tensor, aligns, spans, *, config) -> "list[float | None]":
    """What the ``weighted`` DP would earn for each ``(clip_id, start, end)`` span
    (muvid#207), by its own arithmetic (:func:`dp_composite`, :func:`_seg_reward`; the
    switch cost ``lambda_switch`` belongs to a cut between segments, not to one). The
    rewards are built once per call, so many spans cost one composite.

    ``None`` where the DP could never choose the span: the clip's placement does not
    cover all of it (the DP refuses a segment its clip does not contain), it holds no
    grid frame, or no weighted metric is in the scores.
    """
    rows, total = dp_composite(tensor, aligns, config=config)
    by_id = {a.clip_id: (a, _prefix(row)) for a, row in zip(aligns, rows)}
    out: "list[float | None]" = []
    for cid, start, end in spans:
        placed = by_id.get(cid)
        ki = _kappa(start, tensor.hop_s, tensor.n, tensor.t0)
        kj = _kappa(end, tensor.hop_s, tensor.n, tensor.t0)
        if placed is None or total <= 0 or kj <= ki:
            out.append(None)
            continue
        a, prefix = placed
        if start < a.offset_s - _EPS or end > a.offset_s + synced_length(a) + _EPS:
            out.append(None)
            continue
        out.append(
            _seg_reward(prefix, ki, kj, end - start, hop=tensor.hop_s, cfg=config)
        )
    return out


def _kappa(b: float, hop_s: float, n: int, t0: float = 0.0) -> int:
    """First grid index ≥ (b − t0)/hop_s, clamped to [0, n]."""
    return int(min(max(0, int(np.ceil((b - t0) / hop_s - 1e-9))), n))


# ---------------------------------------------------------------------------
# The DP
# ---------------------------------------------------------------------------


class _Solved(NamedTuple):
    """What one DP solve found: the edit, or ``None`` when infeasible (``cause`` says
    why); ``objective`` is the edit's total (rewards minus a switch cost per cut)."""

    entries: "list[EdlEntry] | None"
    cause: str
    objective: "float | None" = None


def _viterbi(aligns, boundaries, composite, tensor, cfg) -> _Solved:
    """Solve the DP once (see :class:`_Solved`).

    A *segment* is one shot on one clip spanning boundaries ``[B_i, B_j)``, length in
    ``[L_min_eff, L_max]``. **Consecutive segments must be DIFFERENT clips** (same-clip
    adjacency would just be one longer shot), so ``L_max`` is a true max-shot-length and
    every segment boundary is a real cut costing ``λ_switch``. ``max_{c'≠c}`` is O(1) via a
    per-boundary top-2 of ``best[i][·]``.
    """
    B = boundaries
    m = len(B) - 1  # intervals [B_0,B_1) .. [B_{m-1},B_m)
    if m < 1:
        return _Solved(None, cause="empty_span")
    K = len(aligns)
    hop, n = tensor.hop_s, tensor.n
    l_min, l_max = cfg.l_min_s, cfg.l_max_s
    lam = cfg.lambda_switch
    # Bound the transition window for performance; the base case (i=0) is uncapped so a
    # lone clip can still cover the whole span as one (overrun-penalized) segment.
    max_seg_s = max(4.0 * l_max, l_max + 8.0)

    prefixes = [_prefix(composite[c]) for c in range(K)]
    kap = [_kappa(b, hop, n, tensor.t0) for b in B]

    def seg_reward(c, i, j):
        return _seg_reward(prefixes[c], kap[i], kap[j], B[j] - B[i], hop=hop, cfg=cfg)

    contains, feasible = _segment_predicates(aligns, B, l_min=l_min)

    # coverage-gap classification: an interval no clip continuously contains.
    for p in range(m):
        if not any(contains(c, p, p + 1) for c in range(K)):
            return _Solved(None, cause="coverage_gap")

    # State: (boundary j, clip c, run r) = the best total of a timeline whose last segment
    # ends at B[j] on clip c and is the (r+1)-th consecutive segment on c. With the default
    # limit of 1 there is one run state and a cut always changes clip (the original DP).
    k_max = cfg.max_consecutive_from_same_clip
    runs = k_max if k_max is not None else 1
    same_clip_ok = k_max is None or k_max >= 2
    best = [[[_NEG_INF] * runs for _ in range(K)] for _ in range(m + 1)]
    back = [[[None] * runs for _ in range(K)] for _ in range(m + 1)]
    # per boundary and clip, the best over runs; its per-boundary top-2 over clips gives
    # max over clips != c in O(1)
    best_c = [[_NEG_INF] * K for _ in range(m + 1)]
    top = [(_NEG_INF, -1, _NEG_INF)] * (m + 1)

    def best_other(i, c):
        v1, a1, v2 = top[i]
        return v2 if a1 == c else v1

    def best_run(i, c):
        row = best[i][c]
        return max(range(runs), key=lambda r: row[r])

    for j in range(1, m + 1):
        # Base case: the FIRST segment [B_0, B_j) — no cut, L_min relaxed via i==0.
        for c in range(K):
            if feasible(c, 0, j):
                r = seg_reward(c, 0, j)
                if r > best[j][c][0]:
                    best[j][c][0] = r
                    back[j][c][0] = (0, None, None)
        # Transitions: a cut at boundary i (i≥1), to a DIFFERENT clip, or (when the limit
        # allows) to the same clip as the segment that ended there.
        i = j - 1
        while i >= 1 and (B[j] - B[i]) <= max_seg_s + _EPS:
            for c in range(K):
                if not feasible(c, i, j):
                    continue
                reward = seg_reward(c, i, j)
                prev = best_other(i, c)  # best segment ending at i on a clip ≠ c
                if prev != _NEG_INF:
                    cand = prev + reward - lam
                    if cand > best[j][c][0] + 1e-12:
                        best[j][c][0] = cand
                        pc = _arg_other(best_c[i], c)
                        back[j][c][0] = (i, pc, best_run(i, pc))
                if same_clip_ok:
                    for r in range(runs):
                        v = best[i][c][r]
                        nr = r + 1 if k_max is not None else 0
                        if v == _NEG_INF or nr >= runs:
                            continue
                        cand = v + reward - lam
                        if cand > best[j][c][nr] + 1e-12:
                            best[j][c][nr] = cand
                            back[j][c][nr] = (i, c, r)
            i -= 1
        best_c[j] = [max(best[j][c]) for c in range(K)]
        top[j] = _top2(best_c[j])

    v1, a1, _ = top[m]
    if v1 == _NEG_INF:
        return _Solved(None, cause="dwell_infeasible")

    # Reconstruct segments (last → first) via back-pointers.
    segments: list[tuple[float, float, str]] = []
    j, c, r = m, a1, best_run(m, a1)
    while j > 0:
        bp = back[j][c][r]
        if bp is None:
            return _Solved(None, cause="reconstruct_failed")
        i, prev_c, prev_r = bp
        segments.append((B[i], B[j], aligns[c].clip_id))
        if prev_c is None:
            break
        j, c, r = i, prev_c, prev_r
    segments.reverse()
    entries = [EdlEntry(s, e, cid) for s, e, cid in segments]
    if not same_clip_ok:  # neighbours are different clips already: nothing to merge
        entries = _coalesce(entries)
    return _Solved(entries, cause="optimal", objective=v1)


def _top2(row):
    """(max, argmax_lowest_index, second_max) of a list (−inf-safe)."""
    v1, a1, v2 = _NEG_INF, -1, _NEG_INF
    for c, v in enumerate(row):
        if v > v1:
            v2, v1, a1 = v1, v, c
        elif v > v2:
            v2 = v
    return v1, a1, v2


def _arg_other(row, c):
    """Lowest-index argmax of ``row`` over clips != c (the predecessor of a cut into c)."""
    best_c, best_v = -1, _NEG_INF
    for cc, v in enumerate(row):
        if cc != c and v > best_v:
            best_v, best_c = v, cc
    return best_c


def _coalesce(entries: list[EdlEntry]) -> list[EdlEntry]:
    out: list[EdlEntry] = []
    for e in entries:
        if (
            out
            and out[-1].clip_id == e.clip_id
            and abs(out[-1].song_end - e.song_start) <= 1e-3
        ):
            out[-1] = EdlEntry(out[-1].song_start, e.song_end, e.clip_id)
        else:
            out.append(e)
    return out


#: Why the ``weighted`` DP handed the edit to ``best_confidence``, in words a person
#: reads (``explain`` says them) — every ``cause`` a fallback can carry, kept beside the
#: code that emits them so a new cause is worded where it is written (muvid#217).
#: ``tests/test_scoring_select.py`` reads this module's source for every cause literal
#: it emits and fails on one that is in neither this table nor :data:`RUN_CAUSES`.
FALLBACK_CAUSES = {
    # travels with `fallback: "empty"`, which is never said (nothing to select from),
    # but worded so that no cause the DP emits is without words
    "no_alignments": "there was no placed video to choose from",
    "no_weighted_metrics": "no score it was asked to weigh was measured",
    "coverage_gap": "the videos leave part of the song uncovered",
    # both come after the minimum shot length was already dropped: what is left that
    # can fail is a video having to hold longer than the longest shot the cut allows
    "infeasible": "no cut fitted the shot-length limits",
    "dwell_infeasible": "a video would have had to hold longer than the longest shot allowed",
    "empty_span": "there was no song to cut",
    "reconstruct_failed": "the cut could not be assembled",
}
#: The causes a run that did NOT fall back carries, in words; ``optimal`` needs none.
RUN_CAUSES = {
    "optimal": "",
    "dwell_relaxed": "no cut could keep every shot at least the minimum length, so "
    "that minimum was dropped to find one",
}


def _fallback(aligns, song_duration, *, cause: str):
    """Defer to the alignment-only default, tagging the reason (never silent)."""
    from muvid.footage.strategy import best_confidence

    entries = best_confidence(aligns, song_duration)
    meta = {"strategy": "weighted", "fallback": "best_confidence", "cause": cause}
    return entries, meta


# ---------------------------------------------------------------------------
# selection_margin — a separate O(n·K) per-frame diagnostic (NOT the DP path margin)
# ---------------------------------------------------------------------------


def selection_margin(
    alignments: Sequence[FootageAlignment],
    tensor,
    *,
    weights: Mapping[str, float] | None = None,
) -> np.ndarray:
    """Per-frame ``best_composite − 2nd_best_composite`` over clips COVERING that frame
    and MEASURED there.

    A LOCAL "where a human should decide" proxy (small margin = a toss-up), distinct from the
    DP's global path optimality. ``NaN`` where fewer than 2 covering clips were measured:
    an unmeasured clip's composite is the DP's 0, not a score, so two unmeasured clips
    are not a toss-up, and one measured beside one unmeasured is not a lead (muvid#294).
    """
    aligns = list(alignments)
    weights = weights or DEFAULT_WEIGHTS
    g, W = _composite(tensor, weights, aligns)
    n = tensor.n
    hop = tensor.hop_s
    out = np.full(n, np.nan, dtype=np.float32)
    if W <= 0 or not aligns:
        return out
    times = np.arange(n) * hop
    covered = np.zeros((len(aligns), n), dtype=bool)
    for ai, a in enumerate(aligns):
        covered[ai] = (times >= a.coverage[0] - _EPS) & (times < a.coverage[1] + _EPS)
    covered &= _measured_rows(tensor, weights, [a.clip_id for a in aligns])
    for k in range(n):
        vals = g[covered[:, k], k]
        if vals.size >= 2:
            top2 = np.partition(vals, -2)[-2:]
            out[k] = float(np.max(top2) - np.min(top2))
    return out
