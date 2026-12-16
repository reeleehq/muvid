# muvid.footage.select_score

The score-driven `weighted` selection strategy: a beat-snapped semi-Markov Viterbi DP.

Given the fused score tensor `S[clip, frame, metric]` (from [`muvid.footage.scoring.grid`](muvid.footage.scoring.grid.html.md#module-muvid.footage.scoring.grid))
and the master beat grid, choose which clip is on-air over each span of the song so that the
weighted composite reward is maximized, cuts land only on beat (or beat∪shot) boundaries,
shot lengths obey `[L_min, L_max]`, and each switch pays a Potts penalty `λ_switch`. The
same optimizer the Phase-2 editor steers (a manual pin becomes a hard constraint a re-solve
fills around).

The recurrence is the corrected form from the design’s algorithm review
(`misc/docs/footage_scoring_design.md` §4c′) — the load-bearing details:

- **Feasibility is CONTINUOUS containment** (`b_i ≥ offset_c − _EPS` and
  `b_j ≤ offset_c + duration_c + _EPS`), the *exact* check `validate_edl` runs — NOT a
  grid-frame mask (a sub-hop overhang would slip past a 10 Hz mask and make `validate_edl`
  raise). So the emitted EDL passes `validate_edl` by construction.
- **Reward is a TIME integral of the normalized composite** `ĝ = Σ_m w_m·S·M / W ∈ [0,1]`:
  `R(c,i,j) = hop_s·(P[c][κ(b_j)] − P[c][κ(b_i)])` (prefix-summed → O(1) per segment,
  hop/tempo-independent). A switch then costs `λ_switch` directly in those units
  (“a cut must earn `λ_switch` seconds of perfect-footage reward”).
- **L_min is relaxed on the first & last segment**; an infeasible timeline is *classified*
  (coverage gap vs dwell-infeasible) and retried with `L_min→0` before any fallback —
  never a silent junk EDL.
- The `allowed(i,j)` clip-domain hook + the injectable boundary set make the Phase-2
  manual-pin re-solve a *pruning*, not a reformulation.
- **An unvouched alignment is a reward penalty, not a pruning** (muvid#88): a clip the
  aligner will not vouch for is charged [`UNVOUCHED_REWARD_PENALTY`](#muvid.footage.select_score.UNVOUCHED_REWARD_PENALTY) reward-seconds
  per second, which is larger than the composite’s whole range and therefore ranks trust
  above every METRIC, while leaving the clip reachable where it is the only coverage.
  Pruning it would be a second trust gate; scoring it as a metric column would let
  sharpness outbid it. It does **not** dominate the DP’s non-composite terms — see the
  constant, which says what it does and does not buy.

numpy only (no cv2/torch): registered LAZILY in [`muvid.footage.strategy`](muvid.footage.strategy.html.md#module-muvid.footage.strategy) so
`import muvid.footage` never pulls numpy.

### Module Attributes

| [`DEFAULT_WEIGHTS`](#muvid.footage.select_score.DEFAULT_WEIGHTS)           | Default per-metric weights.                                                                                                                                                                                                                                                                          |
|----------------------------------------------------------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`PRESETS`](#muvid.footage.select_score.PRESETS)                   | Named presets — a filled-in config.                                                                                                                                                                                                                                                                  |
| [`PRESET_WORDS`](#muvid.footage.select_score.PRESET_WORDS)              | Each preset in plain words — what `strategies()` publishes so a screen can offer a feel without hard-coding the names (muvid#295).                                                                                                                                                                   |
| [`UNVOUCHED_REWARD_PENALTY`](#muvid.footage.select_score.UNVOUCHED_REWARD_PENALTY)  | Reward-seconds per second charged to a clip the aligner will not vouch for.                                                                                                                                                                                                                          |
| [`UNVERIFIED_REWARD_PENALTY`](#muvid.footage.select_score.UNVERIFIED_REWARD_PENALTY) | The charge per second of a clip's UNVERIFIED stretch — footage its measured spans say does not match the song there (muvid#16 slice 2): above the composite's whole range, so a confirmed clip always outranks it on any metric, and below the unvouched charge by more than that range (see above). |
| [`FALLBACK_CAUSES`](#muvid.footage.select_score.FALLBACK_CAUSES)           | Why the `weighted` DP handed the edit to `best_confidence`, in words a person reads (`explain` says them) — every `cause` a fallback can carry, kept beside the code that emits them so a new cause is worded where it is written (muvid#217).                                                       |
| [`RUN_CAUSES`](#muvid.footage.select_score.RUN_CAUSES)                | The causes a run that did NOT fall back carries, in words; `optimal` needs none.                                                                                                                                                                                                                     |

### Functions

| [`candidates_from`](#muvid.footage.select_score.candidates_from)(alignments, context, \*[, ...])   | Every segment the `weighted` DP could choose, as an enumerable list (muvid#18).                                                                                                                                                                                                                                                                                                                                                                                                    |
|----------------------------------------------------------------------------------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`composite_lane`](#muvid.footage.select_score.composite_lane)(tensor, weights, clip_id)          | One clip's weighted composite, frame by frame on the song grid — what the `weighted` strategy ranks it by — with `NaN` where no weighted metric was measured (muvid#184).                                                                                                                                                                                                                                                                                                          |
| [`dp_composite`](#muvid.footage.select_score.dp_composite)(tensor, aligns, \*, config)          | THE per-frame reward the `weighted` DP integrates, one row per alignment: the composite under `config`'s weights (0 where nothing is measured) with the unvouched-clip demotion ([`UNVOUCHED_REWARD_PENALTY`](#muvid.footage.select_score.UNVOUCHED_REWARD_PENALTY)) and the unverified- stretch one ([`UNVERIFIED_REWARD_PENALTY`](#muvid.footage.select_score.UNVERIFIED_REWARD_PENALTY), muvid#16); and the total weight, `0` when no weighted metric is in the tensor (the DP then does not run). |
| [`explain_entries`](#muvid.footage.select_score.explain_entries)(entries, aligns, tensor, cfg)     | `entries` with why each cut was chosen (muvid#20 item 3), by the DP's own arithmetic ([`dp_composite()`](#muvid.footage.select_score.dp_composite)), so the numbers cannot drift from the choice.                                                                                                                                                                                                                                                                               |
| [`resolve_config`](#muvid.footage.select_score.resolve_config)(\*[, preset, weights, config])     | Build a [`WeightedSelectionConfig`](#muvid.footage.select_score.WeightedSelectionConfig) from an optional preset + overrides.                                                                                                                                                                                                                                                                                                                                                              |
| [`run_weighted`](#muvid.footage.select_score.run_weighted)(alignments, song_duration, context)  | Run the DP and return `(edl, meta)`; `meta` carries any fallback + its cause.                                                                                                                                                                                                                                                                                                                                                                                                      |
| [`selection_margin`](#muvid.footage.select_score.selection_margin)(alignments, tensor, \*[, ...])   | Per-frame `best_composite − 2nd_best_composite` over clips COVERING that frame and MEASURED there.                                                                                                                                                                                                                                                                                                                                                                                 |
| [`selection_notice`](#muvid.footage.select_score.selection_notice)(context)                         | What the `weighted` DP did that the caller must be told, or `None`.                                                                                                                                                                                                                                                                                                                                                                                                                |
| [`span_rewards`](#muvid.footage.select_score.span_rewards)(tensor, aligns, spans, \*, config)   | What the `weighted` DP would earn for each `(clip_id, start, end)` span (muvid#207), by its own arithmetic ([`dp_composite()`](#muvid.footage.select_score.dp_composite), `_seg_reward()`; the switch cost `lambda_switch` belongs to a cut between segments, not to one).                                                                                                                                                                                                      |
| [`weighted_selection`](#muvid.footage.select_score.weighted_selection)(alignments, song_duration, \*) | The `weighted` [`SelectionStrategy`](muvid.footage.strategy.html.md#muvid.footage.strategy.SelectionStrategy) (score-driven DP).                                                                                                                                                                                                                                                                                                                                      |

### Classes

| [`Candidate`](#muvid.footage.select_score.Candidate)(id, clip_id, song_start, song_end, ...)   | One segment the `weighted` DP may choose: a clip held over a stretch of the song, with the reward the DP would earn for it (no switch cost: that belongs to a cut between segments).   |
|------------------------------------------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`SelectionContext`](#muvid.footage.select_score.SelectionContext)(tensor[, beat_times, ...])         | Everything the score-driven strategy needs beyond `(alignments, song_duration)`.                                                                                                       |
| [`WeightedSelectionConfig`](#muvid.footage.select_score.WeightedSelectionConfig)([weights, ...])             | The score-driven "strategy" as a pure config object (open-closed).                                                                                                                     |

### *class* muvid.footage.select_score.Candidate(id, clip_id, song_start, song_end, reward)

Bases: [`NamedTuple`](https://docs.python.org/3/library/typing.html#typing.NamedTuple)

One segment the `weighted` DP may choose: a clip held over a stretch of the
song, with the reward the DP would earn for it (no switch cost: that belongs to a
cut between segments). `id` is stable for the same clip and stretch.

#### clip_id *: [str](https://docs.python.org/3/builtins/stdtypes.html#str)*

Alias for field number 1

#### id *: [str](https://docs.python.org/3/builtins/stdtypes.html#str)*

Alias for field number 0

#### reward *: [float](https://docs.python.org/3/builtins/functions.html#float)*

Alias for field number 4

#### song_end *: [float](https://docs.python.org/3/builtins/functions.html#float)*

Alias for field number 3

#### song_start *: [float](https://docs.python.org/3/builtins/functions.html#float)*

Alias for field number 2

### muvid.footage.select_score.DEFAULT_WEIGHTS *: [dict](https://docs.python.org/3/builtins/stdtypes.html#dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [float](https://docs.python.org/3/builtins/functions.html#float)]* *= {'exposure': 0.3, 'face_framing': 0.4, 'lip_sync_lse_c': 1.0, 'motion_beat_bas': 0.8, 'motion_onset_xcorr': 0.5, 'sharpness': 0.4, 'stability_shake': 0.3}*

Default per-metric weights. A metric absent from the tensor collapses to weight 0
(its column simply doesn’t exist), so a project scored without the lip-sync tier still
selects cleanly on the metrics it has.

### muvid.footage.select_score.FALLBACK_CAUSES *= {'coverage_gap': 'the videos leave part of the song uncovered', 'dwell_infeasible': 'a video would have had to hold longer than the longest shot allowed', 'empty_span': 'there was no song to cut', 'infeasible': 'no cut fitted the shot-length limits', 'no_alignments': 'there was no placed video to choose from', 'no_weighted_metrics': 'no score it was asked to weigh was measured', 'reconstruct_failed': 'the cut could not be assembled'}*

Why the `weighted` DP handed the edit to `best_confidence`, in words a person
reads (`explain` says them) — every `cause` a fallback can carry, kept beside the
code that emits them so a new cause is worded where it is written (muvid#217).
`tests/test_scoring_select.py` reads this module’s source for every cause literal
it emits and fails on one that is in neither this table nor [`RUN_CAUSES`](#muvid.footage.select_score.RUN_CAUSES).

### muvid.footage.select_score.PRESETS *: [dict](https://docs.python.org/3/builtins/stdtypes.html#dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [WeightedSelectionConfig](#muvid.footage.select_score.WeightedSelectionConfig)]* *= {'contemplative': WeightedSelectionConfig(weights={'lip_sync_lse_c': 1.0, 'motion_beat_bas': 0.8, 'motion_onset_xcorr': 0.5, 'sharpness': 0.6, 'exposure': 0.3, 'face_framing': 0.6, 'stability_shake': 0.3}, lambda_switch=0.6, l_min_s=3.0, l_max_s=12.0, l_max_overrun_penalty=0.05, boundary_mode='beats', beat_unit='beat', max_consecutive_from_same_clip=1, cut_on_beat=True, free_cut_step_s=0.25), 'energetic': WeightedSelectionConfig(weights={'lip_sync_lse_c': 1.0, 'motion_beat_bas': 1.0, 'motion_onset_xcorr': 0.8, 'sharpness': 0.4, 'exposure': 0.3, 'face_framing': 0.4, 'stability_shake': 0.3}, lambda_switch=0.2, l_min_s=0.8, l_max_s=4.0, l_max_overrun_penalty=0.25, boundary_mode='beats', beat_unit='beat', max_consecutive_from_same_clip=1, cut_on_beat=True, free_cut_step_s=0.25)}*

Named presets — a filled-in config. “energetic” = many short cuts; “contemplative” = long
dwells, few cuts.

### muvid.footage.select_score.PRESET_WORDS *: [dict](https://docs.python.org/3/builtins/stdtypes.html#dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [dict](https://docs.python.org/3/builtins/stdtypes.html#dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [str](https://docs.python.org/3/builtins/stdtypes.html#str)]]* *= {'contemplative': {'description': 'Long, sharp shots and few cuts, favouring large, central faces.', 'title': 'Contemplative'}, 'energetic': {'description': 'Many short shots, favouring footage that moves with the music.', 'title': 'Energetic'}}*

Each preset in plain words — what `strategies()` publishes so a screen can offer a
feel without hard-coding the names (muvid#295). Keys are exactly [`PRESETS`](#muvid.footage.select_score.PRESETS)’.

### muvid.footage.select_score.RUN_CAUSES *= {'dwell_relaxed': 'no cut could keep every shot at least the minimum length, so that minimum was dropped to find one', 'optimal': ''}*

The causes a run that did NOT fall back carries, in words; `optimal` needs none.

### *class* muvid.footage.select_score.SelectionContext(tensor, beat_times=(), downbeat_times=(), shot_boundaries=None, pins=None, config=WeightedSelectionConfig(), report=dict(), stale_metrics=())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Everything the score-driven strategy needs beyond `(alignments, song_duration)`.

`tensor` is the fused [`ScoreTensor`](muvid.footage.scoring.grid.html.md#muvid.footage.scoring.grid.ScoreTensor) (or `None` → the
strategy raises a clear “run scoring first”). `shot_boundaries` (clip_id → song-times)
is consumed only when `config.boundary_mode == "beats+shots"`. `pins` (Phase 2) is a
list of `(song_start, song_end, clip_id)` hard constraints.

#### report *: [dict](https://docs.python.org/3/builtins/stdtypes.html#dict)*

A sink the strategy WRITES its run meta into (`fallback`/`cause`/`config`/
`lambda_effective`), so the caller learns what the DP did without
`SelectionStrategy` changing its `list[EdlEntry]` return type. The context is
frozen; the dict is not, and it is excluded from equality (muvid#19).

#### stale_metrics *: [Sequence](https://docs.python.org/3/library/typing.html#typing.Sequence)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]* *= ()*

`tensor`
reads them as not measured, so the cut ignores them, and the caller is told.

* **Type:**
  Metrics the persisted scores hold but that are STALE (muvid#206)

### muvid.footage.select_score.UNVERIFIED_REWARD_PENALTY *= 1.5*

The charge per second of a clip’s UNVERIFIED stretch — footage its measured spans say
does not match the song there (muvid#16 slice 2): above the composite’s whole range,
so a confirmed clip always outranks it on any metric, and below the unvouched charge
by more than that range (see above). Not a config field, for the same reason.

### muvid.footage.select_score.UNVOUCHED_REWARD_PENALTY *= 3.0*

Reward-seconds per second charged to a clip the aligner will not vouch for. The
composite ĝ is normalized to `[0, 1]`, so anything `> 1.0` dominates it: over the
same span a vouched clip at ĝ=0 outscores an unvouched one at ĝ=1, whatever the
weights say. It is a demotion and not a prohibition — where nothing else covers the
span the DP must still use the clip, pays the penalty on every path equally, and the
choice is unaffected.

**What it does NOT buy, measured rather than assumed.** “No weighting can buy an
unvouched clip a span another clip covers” is true of the reward INTEGRAL and false of
the DP as a whole, because two of the DP’s terms are not composite reward at all:

- `l_max_overrun_penalty` is caller-settable through `config`. At 0.9, a single
  40 s vouched clip is cut away from every 10 s: measured, `BAD` at 10-12, 20-22 and
  30-32 s, all of them spans the vouched clip covers.
- `_viterbi`’s transition window `max_seg_s` (4x `l_max` = 32 s at the defaults)
  is a PERFORMANCE bound, and consecutive segments must be different clips — so a
  vouched take longer than the cap cannot be one segment and the optimizer is forced
  to cut away and back. Measured under the default config, a 2 s opener plus one 58 s
  vouched clip gives `[(0,2,O), (2,34,V), (34,36,BAD), (36,60,V)]`.

Raising the penalty does not fix either: both are structural, not a scoring tie the
penalty is competing in. What repairs them is
`_absorb_neighbour()`, which hands such a span back to the
vouched cut on either side of it — losslessly, because that clip already covers it —
rather than letting the recovery gap footage the shoot actually has. Keep that pairing
in mind before changing either half.

Not a config field, and not a tensor column, deliberately. A column would be
*commensurate* with sharpness and lip-sync — a sharp unvouched clip could outrank a
dull vouched one, which is exactly the trade muvid#88 says must not be available —
and a config field would let the preference be tuned away silently by a caller
passing `config=` to the MCP tool.

**The trust tiers are ORDERED, and the penalties must keep them so** (muvid#16):
unvouched > unverified + the composite’s range, so the DP never takes an unvouched
clip over a vouched one on the strength of the vouched one’s unverified stretch —
[`exclude_unvouched()`](muvid.footage.edl.html.md#muvid.footage.edl.exclude_unvouched) would then black that span out (the
#16 slice-2 review measured exactly that with equal penalties). Raised from 2.0 to
make room for the tier below it; a test pins the ordering.

### *class* muvid.footage.select_score.WeightedSelectionConfig(weights=<factory>, lambda_switch=0.35, l_min_s=1.2, l_max_s=8.0, l_max_overrun_penalty=0.15, boundary_mode='beats', beat_unit='beat', max_consecutive_from_same_clip=1, cut_on_beat=True, free_cut_step_s=0.25)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

The score-driven “strategy” as a pure config object (open-closed).

Adding a metric = a tensor column + a weight; no new strategy code.

`l_max_s` is a SOFT target: a shot longer than it pays `l_max_overrun_penalty` per
second of overrun (in the same “reward-seconds” units as `lambda_switch`), rather than
being forbidden. So a lone/best clip rolls past `l_max_s` when the only alternative is
materially worse (no forced cutaway to bad footage), yet comparable clips still cut around
`l_max_s` for variety. Segments are always different-clip (each = one shot).

#### cut_on_beat *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= True*

`True` (the default) puts cuts only on beats (and shot or pin boundaries, see
`boundary_mode`); `False` lets a cut land anywhere on a regular grid of
`free_cut_step_s` seconds instead (muvid#20).

#### max_consecutive_from_same_clip *: [int](https://docs.python.org/3/builtins/functions.html#int) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= 1*

How many CONSECUTIVE entries may show the same clip (muvid#20). `1` (the default,
and what the DP always did) means every cut switches camera, so a shot is one
unbroken take. `k >= 2` lets up to `k` neighbouring entries stay on one clip, and
`None` removes the limit: the entries are then NOT coalesced, so a later look or
punch-in can make each one a jump cut on the same take. Each extra cut still pays
`lambda_switch`.

### muvid.footage.select_score.candidates_from(alignments, context, `*`, stride_s=None, top=None)

Every segment the `weighted` DP could choose, as an enumerable list (muvid#18).

The boundary set, the feasibility rule and the reward are the DP’s own
(`_boundary_set()`, `_segment_predicates()`, `_seg_reward()`), lifted
out so a caller can see, rank and score the options instead of only the winning
path. `stride_s` replaces the cut grid by a regular one of that step (never finer
than the score hop; item 4) in place of the beats; `top` keeps the best that many
by reward. Sorted by reward, best first, ties by song time. Empty when the scores
hold no weighted metric or nothing is aligned.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`Candidate`](#muvid.footage.select_score.Candidate)]

### muvid.footage.select_score.composite_lane(tensor, weights, clip_id)

One clip’s weighted composite, frame by frame on the song grid — what the
`weighted` strategy ranks it by — with `NaN` where no weighted metric was
measured (muvid#184).

It is the composite BEFORE the unvouched-clip demotion the DP adds on top
([`UNVOUCHED_REWARD_PENALTY`](#muvid.footage.select_score.UNVOUCHED_REWARD_PENALTY)). The DP itself reads 0 at an unmeasured frame (a
cumulative sum cannot hold a NaN); a reader that drew that 0 as a real low score
would be the muvid#19 defect one layer up, hence the NaN. All-NaN when the clip is
not in the tensor or no metric carries weight.

* **Return type:**
  `ndarray`

### muvid.footage.select_score.dp_composite(tensor, aligns, `*`, config)

THE per-frame reward the `weighted` DP integrates, one row per alignment: the
composite under `config`’s weights (0 where nothing is measured) with the
unvouched-clip demotion ([`UNVOUCHED_REWARD_PENALTY`](#muvid.footage.select_score.UNVOUCHED_REWARD_PENALTY)) and the unverified-
stretch one ([`UNVERIFIED_REWARD_PENALTY`](#muvid.footage.select_score.UNVERIFIED_REWARD_PENALTY), muvid#16); and the total weight,
`0` when no weighted metric is in the tensor (the DP then does not run).

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[`ndarray`, [`float`](https://docs.python.org/3/builtins/functions.html#float)]

### muvid.footage.select_score.explain_entries(entries, aligns, tensor, cfg)

`entries` with why each cut was chosen (muvid#20 item 3), by the DP’s own
arithmetic ([`dp_composite()`](#muvid.footage.select_score.dp_composite)), so the numbers cannot drift from the choice.

Per entry: `scores` (each measured metric’s mean normalised score over the span for
the chosen clip), `reason` (one sentence), and, when another clip that covers the
whole span scored higher, `coverage_forced` with `forced_margin` (the mean composite
it lost by). A gap entry, or a span holding no grid frame, is returned as it was.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`EdlEntry`](muvid.footage.edl.html.md#muvid.footage.edl.EdlEntry)]

### muvid.footage.select_score.resolve_config(`*`, preset=None, weights=None, config=None)

Build a [`WeightedSelectionConfig`](#muvid.footage.select_score.WeightedSelectionConfig) from an optional preset + overrides.

Precedence: preset (or the default) < `config` dict fields < explicit `weights`.

* **Return type:**
  [`WeightedSelectionConfig`](#muvid.footage.select_score.WeightedSelectionConfig)

### muvid.footage.select_score.run_weighted(alignments, song_duration, context)

Run the DP and return `(edl, meta)`; `meta` carries any fallback + its cause.

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`EdlEntry`](muvid.footage.edl.html.md#muvid.footage.edl.EdlEntry)], [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]

### muvid.footage.select_score.selection_margin(alignments, tensor, `*`, weights=None)

Per-frame `best_composite − 2nd_best_composite` over clips COVERING that frame
and MEASURED there.

A LOCAL “where a human should decide” proxy (small margin = a toss-up), distinct from the
DP’s global path optimality. `NaN` where fewer than 2 covering clips were measured:
an unmeasured clip’s composite is the DP’s 0, not a score, so two unmeasured clips
are not a toss-up, and one measured beside one unmeasured is not a lead (muvid#294).

* **Return type:**
  `ndarray`

### muvid.footage.select_score.selection_notice(context)

What the `weighted` DP did that the caller must be told, or `None`.

Reads the `report` sink [`weighted_selection()`](#muvid.footage.select_score.weighted_selection) filled. A DP that deferred to
`best_confidence` hands back a plausible edit that is NOT the score-optimal one,
and `strategy: weighted` alone would be a lie about it (muvid#19). `fallback`
names what ran instead; `dwell_relaxed` is the milder case where the minimum shot
length had to be dropped to find any edit. Nothing to say when there was nothing to
select from (`empty`: a project with no placed footage is cut to the music).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict) | [`None`](https://docs.python.org/3/builtins/constants.html#None)

### muvid.footage.select_score.span_rewards(tensor, aligns, spans, `*`, config)

What the `weighted` DP would earn for each `(clip_id, start, end)` span
(muvid#207), by its own arithmetic ([`dp_composite()`](#muvid.footage.select_score.dp_composite), `_seg_reward()`; the
switch cost `lambda_switch` belongs to a cut between segments, not to one). The
rewards are built once per call, so many spans cost one composite.

`None` where the DP could never choose the span: the clip’s placement does not
cover all of it (the DP refuses a segment its clip does not contain), it holds no
grid frame, or no weighted metric is in the scores.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`float`](https://docs.python.org/3/builtins/functions.html#float) | [`None`](https://docs.python.org/3/builtins/constants.html#None)]

### muvid.footage.select_score.weighted_selection(alignments, song_duration, `*`, context=None)

The `weighted` [`SelectionStrategy`](muvid.footage.strategy.html.md#muvid.footage.strategy.SelectionStrategy) (score-driven DP).

Requires a [`SelectionContext`](#muvid.footage.select_score.SelectionContext) carrying a score tensor. Raises a clear error if
scores are absent so the MCP layer can say “run muvid_score_footage first”.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`EdlEntry`](muvid.footage.edl.html.md#muvid.footage.edl.EdlEntry)]
