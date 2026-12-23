# muvid.footage.edl

EDL data types + the `validate_edl` single-source-of-truth gate.

An **EDL** (edit decision list) says which clip covers which span of the SONG timeline:
an ordered list of [`EdlEntry`](#muvid.footage.edl.EdlEntry) `{song_start, song_end, clip_id}`, where an empty/
null `clip_id` is an explicit **gap** (no footage — rendered as fill). A strategy or a
caller produces one; [`fill_gaps()`](#muvid.footage.edl.fill_gaps) pads it to the full song (head/tail/interior holes
become gap entries); [`validate_edl()`](#muvid.footage.edl.validate_edl) is the ONE gate every path (explicit and
auto/strategy) passes before any cutting, and [`derive_cuts()`](#muvid.footage.edl.derive_cuts) centralizes the sign
convention (`clip_in = song_start - offset_s`) so no third-party strategy can desync the
result. Times are seconds (float).

The gate is a TRUST gate as well as a structural one: an alignment the aligner could
not vouch for (`FootageAlignment.reliable` False) is refused here with
[`UnreliableAlignmentError`](#muvid.footage.edl.UnreliableAlignmentError) rather than quietly cut to, because a wrong offset
does not fail — it renders a video out of sync with the song (muvid#59).

That refusal is right when the CALLER named the clip, and used to be blunt on the auto
path, where one badly-aligned clip out of five failed an edit the other four could have
covered (muvid#88). The auto path now recovers in two steps that leave the single gate
alone: a strategy treats `reliable` as a **preference** (it ranks a vouched clip above
an unvouched one for the same span, and falls back to unvouched only where nothing else
covers it), and [`exclude_unvouched()`](#muvid.footage.edl.exclude_unvouched) sets those forced spans aside as reported
[`ExcludedSpan`](#muvid.footage.edl.ExcludedSpan) records, gap-filled like any other hole. What reaches the gate is
therefore a smaller edit; the gate still refuses, with the same error, when the recovery
would leave no footage at all.

An entry may carry an optional [`Transition`](#muvid.footage.edl.Transition) — a blend IN from its predecessor
instead of a hard cut (muvid#34). It is an annotation on a boundary that already exists
implicitly, so spans stay one-per-song-span and nothing about reading an EDL changes.

### Module Attributes

| [`COINCIDENT_S`](#muvid.footage.edl.COINCIDENT_S)               | Spans shorter than this (seconds) are treated as coincident / zero — guards float noise.                                                                                                                                                                        |
|-----------------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`MAX_EDL_ENTRIES`](#muvid.footage.edl.MAX_EDL_ENTRIES)            | Cap on EDL entries (env-tunable), on BOTH the auto and the explicit-`edl` paths.                                                                                                                                                                                |
| [`SONG_END_TOLERANCE_S`](#muvid.footage.edl.SONG_END_TOLERANCE_S)       | How far past the song's end an entry may run and still be read as ending AT it (seconds, env-tunable).                                                                                                                                                          |
| [`MAX_LOOK_SCALE`](#muvid.footage.edl.MAX_LOOK_SCALE)             | How many times the delivery canvas a `look` may ask for, PER DIMENSION (env-tunable).                                                                                                                                                                           |
| [`MAX_LOOK_LINKS`](#muvid.footage.edl.MAX_LOOK_LINKS)             | How many filter links one look may carry.                                                                                                                                                                                                                       |
| [`MAX_LOOK_COST`](#muvid.footage.edl.MAX_LOOK_COST)              | The memory a look may cost, in canvas-sized YUV frames (`_look_cost()`) — ONE budget in place of the three counts of muvid#196/#199 (resizes, links holding a large frame, heavy filters), which each answered one version of this question (#229).             |
| [`DFLT_LOOK_CANVAS`](#muvid.footage.edl.DFLT_LOOK_CANVAS)           | The canvas [`validate_edl()`](#muvid.footage.edl.validate_edl) bounds a look against when its caller names none: the element-wise maximum of `workspace.CANVASES`, so the default is the LOOSEST bound that is still a bound — never an absent one. |
| [`TRANSITION_SPLIT`](#muvid.footage.edl.TRANSITION_SPLIT)           | the fraction taken from BEFORE the boundary.                                                                                                                                                                                                                    |
| [`MIN_TRANSITION_S`](#muvid.footage.edl.MIN_TRANSITION_S)           | Shortest transition that is not a lie.                                                                                                                                                                                                                          |
| [`TRANSITION_CURVES`](#muvid.footage.edl.TRANSITION_CURVES)          | The transition curves muvid offers.                                                                                                                                                                                                                             |
| [`MIN_CONFIDENCE`](#muvid.footage.edl.MIN_CONFIDENCE)             | Below this, a whole-clip correlation coefficient does not vouch for its offset (env `MUVID_FOOTAGE_MIN_CONFIDENCE`).                                                                                                                                            |
| [`MIN_SUPPORT`](#muvid.footage.edl.MIN_SUPPORT)                | Support must EXCEED this for an offset to be vouched for (env `MUVID_FOOTAGE_MIN_SUPPORT`).                                                                                                                                                                     |
| [`MIN_MARGIN`](#muvid.footage.edl.MIN_MARGIN)                 | Margin must EXCEED this for an offset to be vouched for (env `MUVID_FOOTAGE_MIN_MARGIN`).                                                                                                                                                                       |
| [`SONG_ABSENT`](#muvid.footage.edl.SONG_ABSENT)                | The fingerprint verdict that refuses an offset (`mixing.audio.fingerprint`).                                                                                                                                                                                    |
| [`SONG_THRESHOLDS`](#muvid.footage.edl.SONG_THRESHOLDS)            | The bars `mixing.audio.fingerprint.song_verdict` judges a clip's song match by, calibrated on the muvid#59 shoot (muvid#251): 9774 clip-song cases, phone recordings of one track against 19 songs, 10 s windows to whole files.                                |
| [`MEASURED`](#muvid.footage.edl.MEASURED)                   | the aligner found the offset, or a person set it.                                                                                                                                                                                                               |
| [`UNPLACED`](#muvid.footage.edl.UNPLACED)                   | Two more `source` values, for records that are NEVER persisted.                                                                                                                                                                                                 |
| [`STILL_DURATION_S`](#muvid.footage.edl.STILL_DURATION_S)           | it can be held for any span of song, so its duration is a bound rather than a measurement — longer than any song muvid takes.                                                                                                                                   |
| [`SPAN_OFFSET_TOLERANCE_S`](#muvid.footage.edl.SPAN_OFFSET_TOLERANCE_S)    | How far a measured span's offset may sit from its clip's offset and still be read as THAT placement (seconds) — `mixing`'s own span tolerance (`SPAN_OFFSET_TOLERANCE_S`), restated so this module stays import-light.                                          |
| [`SPAN_EDGE_ACCURACY_S`](#muvid.footage.edl.SPAN_EDGE_ACCURACY_S)       | How accurate a measured span's edges are, in seconds — `mixing`'s span window (`SPAN_WINDOW_S`), restated so this module stays import-light (a test pins it).                                                                                                   |
| [`SELECTION_MIN_UNVERIFIED_S`](#muvid.footage.edl.SELECTION_MIN_UNVERIFIED_S) | half the span window.                                                                                                                                                                                                                                           |
| [`UNVOUCHED_STRETCH`](#muvid.footage.edl.UNVOUCHED_STRETCH)          | Why a stretch of a cut is weak footage ([`weak_stretches()`](#muvid.footage.edl.weak_stretches)).                                                                                                                                                     |
| [`UNVERIFIED_STRETCH`](#muvid.footage.edl.UNVERIFIED_STRETCH)         | Why a stretch of a cut is weak footage ([`weak_stretches()`](#muvid.footage.edl.weak_stretches)).                                                                                                                                                     |
| [`SLIP_MAX_S`](#muvid.footage.edl.SLIP_MAX_S)                 | about one beat at 128 BPM.                                                                                                                                                                                                                                      |
| [`RATE_MAX_DEV`](#muvid.footage.edl.RATE_MAX_DEV)               | 8 %, a nudge that keeps a dancer looking like themselves.                                                                                                                                                                                                       |
| [`EDGE_S`](#muvid.footage.edl.EDGE_S)                     | phone clips start and stop with the shake of a thumb on the button.                                                                                                                                                                                             |
| [`SOUND_DB_RANGE`](#muvid.footage.edl.SOUND_DB_RANGE)             | from silent to a modest boost.                                                                                                                                                                                                                                  |
| [`SOUND_OVERLAP_MAX_S`](#muvid.footage.edl.SOUND_OVERLAP_MAX_S)        | The longest a cut's sound may lead or trail its picture (seconds).                                                                                                                                                                                              |
| [`NO_VOUCHED_COVERAGE`](#muvid.footage.edl.NO_VOUCHED_COVERAGE)        | nothing the aligner vouches for covers it at all.                                                                                                                                                                                                               |
| [`UNVOUCHED_SELECTION`](#muvid.footage.edl.UNVOUCHED_SELECTION)        | A vouched clip DOES cover the span and the strategy cut to an unvouched one anyway — so the loss is the SELECTOR's, not the footage's.                                                                                                                          |
| [`EXCLUSION_REASONS`](#muvid.footage.edl.EXCLUSION_REASONS)          | Every reason [`exclude_unvouched()`](#muvid.footage.edl.exclude_unvouched) can give, for a caller matching on the value.                                                                                                                                 |
| [`LOOK_FILTERS`](#muvid.footage.edl.LOOK_FILTERS)               | The filters a `look` may name.                                                                                                                                                                                                                                  |
| [`LOOKS_EFFECTS_NOT_OFFERED`](#muvid.footage.edl.LOOKS_EFFECTS_NOT_OFFERED)  | `looks` effects muvid's gate does not offer, each with why.                                                                                                                                                                                                     |

### Functions

| [`blend_lead`](#muvid.footage.edl.blend_lead)(t)                                      | Seconds a transition reads BEFORE its own cut's start (in that cut's source).                                                                                                                                                                                                                                                                                                                                                     |
|-----------------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`blend_reads`](#muvid.footage.edl.blend_reads)(transition, next_transition, \*)       | `(lead, trail)`: clip seconds a cut's blends read before its in-point (its own `transition`) and past its end (the FOLLOWING cut's), at the cut's `rate` — as `_validate_transition()` scales them.                                                                                                                                                                                                                               |
| [`blend_trail`](#muvid.footage.edl.blend_trail)(t)                                     | Seconds a transition reads PAST the end of the PREVIOUS cut (in its source).                                                                                                                                                                                                                                                                                                                                                      |
| [`clamp_in_point`](#muvid.footage.edl.clamp_in_point)(bounds, asked)                      | `asked` moved into `bounds` ([`in_point_bounds()`](#muvid.footage.edl.in_point_bounds)), rounded to the clock muvid keeps; `(used, None)` when it already fit, else `(used, {asked, used})`.                                                                                                                                                                                                                             |
| [`clip_in_of`](#muvid.footage.edl.clip_in_of)(e, a)                                   | Where cut `e` starts in its clip `a`'s own time — THE sign convention: `song_to_clip(a, song_start) + slip` (`song_start - offset + slip` when no drift is stored) — or, for a free cut, `source_in + slip`, the alignment playing no part.                                                                                                                                                                                       |
| [`clip_rate_of`](#muvid.footage.edl.clip_rate_of)(e, a)                                 | Seconds of clip `a` cut `e` plays per second of song — what it renders at.                                                                                                                                                                                                                                                                                                                                                        |
| [`clip_time_at`](#muvid.footage.edl.clip_time_at)(e, a, t)                              | The moment of clip `a` cut `e` shows at song time `t` — the cut's affine map, `clip_in_of(e) + rate * (t - song_start)` (`rate`: [`clip_rate_of()`](#muvid.footage.edl.clip_rate_of)).                                                                                                                                                                                                                                |
| [`clip_to_song`](#muvid.footage.edl.clip_to_song)(a, clip_t)                            | The song time at which clip `a`'s own time `clip_t` plays — the inverse of [`song_to_clip()`](#muvid.footage.edl.song_to_clip), `offset_s + clip_t / rate`.                                                                                                                                                                                                                                                           |
| [`derive_cuts`](#muvid.footage.edl.derive_cuts)(edl, alignments, clip_paths)           | Turn a *validated* EDL into render-ready cuts — the ONE place `clip_in` is derived.                                                                                                                                                                                                                                                                                                                                               |
| [`exclude_unvouched`](#muvid.footage.edl.exclude_unvouched)(edl, alignments)                 | Set aside the spans of an AUTO edit whose only footage is unvouched (muvid#88).                                                                                                                                                                                                                                                                                                                                                   |
| [`fill_gaps`](#muvid.footage.edl.fill_gaps)(entries, song_duration, \*[, start])     | Make an edit span the WHOLE song by inserting explicit gap entries.                                                                                                                                                                                                                                                                                                                                                               |
| [`fit_to_song_end`](#muvid.footage.edl.fit_to_song_end)(entries, song_duration, \*[, ...]) | `entries` with every end that overruns `song_duration` by at most `tolerance_s` snapped back to it (muvid#388).                                                                                                                                                                                                                                                                                                                   |
| [`free_length`](#muvid.footage.edl.free_length)(a)                                     | How much of clip `a` a FREE cut may read: its picture's own length where that is recorded, else the placement's `duration_s`.                                                                                                                                                                                                                                                                                                     |
| [`in_point_bounds`](#muvid.footage.edl.in_point_bounds)(cut, \*, clip_duration_s[, ...])   | The legal `source_in` values `(lo, hi)` for free cut `cut` in a clip of `clip_duration_s` seconds — THE owner of that arithmetic (muvid#192), so every writer that picks an in-point asks the question `_validate_transition()` and the containment check enforce.                                                                                                                                                                |
| [`judge_song_match`](#muvid.footage.edl.judge_song_match)(song_match)                       | The verdict of [`song_opinion()`](#muvid.footage.edl.song_opinion), or `None` when there is no record.                                                                                                                                                                                                                                                                                                                |
| [`longest_span`](#muvid.footage.edl.longest_span)(clip_duration_s, \*[, rate, ...])     | The longest span (song seconds) a free cut can take from a clip of `clip_duration_s` seconds with these blends and `edge_s` kept at BOTH ends — the question "can this clip hold this piece" asked in [`in_point_bounds()`](#muvid.footage.edl.in_point_bounds)' own terms (muvid#203), so a planner deciding to split a piece and the in-point it then picks cannot disagree.                                           |
| [`look_may_resize`](#muvid.footage.edl.look_may_resize)(look)                              | Whether `look` can end at a frame size other than the one it is handed.                                                                                                                                                                                                                                                                                                                                                           |
| [`looks_effects_offered`](#muvid.footage.edl.looks_effects_offered)()                            | The `looks` effects a look can reach through this gate, sorted.                                                                                                                                                                                                                                                                                                                                                                   |
| [`offset_at`](#muvid.footage.edl.offset_at)(a, clip_t)                               | `song - clip` at clip time `clip_t`: `offset_s` everywhere for a clip with no drift, moving along a drifting one.                                                                                                                                                                                                                                                                                                                 |
| [`only_weak_footage`](#muvid.footage.edl.only_weak_footage)(e, a, alternatives)              | The [`weak_stretches()`](#muvid.footage.edl.weak_stretches) of cut `e` that no OTHER clip among `alternatives` could have shown in trustworthy sync ([`trusted_cover()`](#muvid.footage.edl.trusted_cover), unioned — two cameras can cover one stretch between them): the cut is there only because nothing better covers that part of the song (muvid#20 clause b).                                        |
| [`placed_as`](#muvid.footage.edl.placed_as)(e, a)                                    | The placement cut `e` reads its clip `a` through — THE free-cut rule.                                                                                                                                                                                                                                                                                                                                                             |
| [`selection_unverified_stretches`](#muvid.footage.edl.selection_unverified_stretches)(a)                  | The unverified stretches SELECTION acts on (muvid#16 slice 2, muvid#241): those at least [`SELECTION_MIN_UNVERIFIED_S`](#muvid.footage.edl.SELECTION_MIN_UNVERIFIED_S) long — a shorter one is below what the measurement resolves, and preferring away from it cut a 0.6 s flash into a confirmed take — and none on a DECLARED offset, which a person vouched for, usually because the windows land on an alias there (muvid#59). |
| [`song_opinion`](#muvid.footage.edl.song_opinion)(song_match)                           | `(verdict, reason)` that `song_match` reaches under [`SONG_THRESHOLDS`](#muvid.footage.edl.SONG_THRESHOLDS) (`"contains"` / `"absent"` / `"undecided"`, and the evidence in words), or `None` when there is no record.                                                                                                                                                                                                   |
| [`song_to_clip`](#muvid.footage.edl.song_to_clip)(a, song_t)                            | Where in clip `a` the song time `song_t` is — THE map from song time to the clip's own time, `(song_t - offset_s) * rate` (muvid#18).                                                                                                                                                                                                                                                                                             |
| [`still_in_point`](#muvid.footage.edl.still_in_point)(cut)                                | Where a free cut on a STILL starts: the lowest `source_in` the gate accepts — the blend's lead — the same rule as a video's in-point minus the edge margin a still does not need (it has no thumb on the button).                                                                                                                                                                                                                 |
| [`synced_length`](#muvid.footage.edl.synced_length)(a)                                   | How much of clip `a` a SYNCED cut may read: no more than the audio the aligner measured and no more than the picture (a cut reads only the picture, `-an`, so past its last frame it would freeze, muvid#344).                                                                                                                                                                                                                    |
| [`synced_song_span`](#muvid.footage.edl.synced_song_span)(a)                                | The song times a SYNCED cut on clip `a` may cover: the first and last moment of [`synced_length()`](#muvid.footage.edl.synced_length) mapped onto the song through its placement ([`clip_to_song()`](#muvid.footage.edl.clip_to_song), so a drifting clock is followed), unclamped.                                                                                                                        |
| [`trusted_cover`](#muvid.footage.edl.trusted_cover)(a)                                   | The song-time stretches clip `a` could show in TRUSTWORTHY sync: its placement minus its unverified stretches, and nothing at all when the aligner does not vouch for it or it does not overlap the song.                                                                                                                                                                                                                         |
| [`unplaced`](#muvid.footage.edl.unplaced)(clip_id, duration_s)                      | The record of a clip with no place on the song: usable by free cuts only.                                                                                                                                                                                                                                                                                                                                                         |
| [`unverified_in_cut`](#muvid.footage.edl.unverified_in_cut)(e, a)                            | The song-time stretches of cut `e` that show its clip `a` where [`selection_unverified_stretches()`](#muvid.footage.edl.selection_unverified_stretches) says the clip does not match the song (muvid#241).                                                                                                                                                                                                                              |
| [`unverified_song_stretches`](#muvid.footage.edl.unverified_song_stretches)(a, \*[, tolerance_s])    | [`unverified_stretches()`](#muvid.footage.edl.unverified_stretches) on the SONG timeline (`song = clip + offset_s`): where this clip's placement shows footage its measured spans do not confirm (muvid#16 slice 2).                                                                                                                                                                                                          |
| [`unverified_stretches`](#muvid.footage.edl.unverified_stretches)(a, \*[, tolerance_s])         | The clip-time stretches of `a`'s placement on the song that no measured span confirms AT `a.offset_s` (muvid#16 slice 1): the part of the clip the single offset says is in sync and the window-by-window measurement could not verify there — the last 18 s of a 78 s clip that stopped matching, a dropout, another take.                                                                                                       |
| [`validate_edl`](#muvid.footage.edl.validate_edl)(edl, alignments, song_duration, \*)   | Validate an EDL (from a strategy OR a caller) — the ONE gate before any cutting.                                                                                                                                                                                                                                                                                                                                                  |
| [`vouches_for`](#muvid.footage.edl.vouches_for)(\*, confidence, support[, ...])        | Does the aligner vouch for this offset? The ONE place that verdict is reached.                                                                                                                                                                                                                                                                                                                                                    |
| [`weak_stretches`](#muvid.footage.edl.weak_stretches)(e, a)                               | Where synced cut `e` shows its clip `a` with sync nobody can vouch for: the whole cut when `a` is not [`reliable`](#muvid.footage.edl.FootageAlignment.reliable), else its unverified stretches ([`unverified_in_cut()`](#muvid.footage.edl.unverified_in_cut)) longer than `_weak_floor()`.                                                                                                                                |
| [`with_pictures`](#muvid.footage.edl.with_pictures)(aligns, clips)                       | `aligns` with each video's recorded PICTURE length (`picture_s`, from its manifest row's `picture_duration`) — what a free cut is bounded by (muvid#322).                                                                                                                                                                                                                                                                         |
| [`with_start`](#muvid.footage.edl.with_start)(e, start, \*[, bounded])                | `e` starting at song time `start` and showing, at every moment it still covers, exactly the footage it showed before — its map from song time to clip time kept.                                                                                                                                                                                                                                                                  |

### Classes

| [`AssemblyCut`](#muvid.footage.edl.AssemblyCut)(song_start, song_end, clip_id, ...)   | A validated cut ready to render: the EDL span + the derived in-point + clip path.                                                                                                                                                                                                                                                                                                                                              |
|----------------------------------------------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`CropWindow`](#muvid.footage.edl.CropWindow)(x, y, w, h)                            | A rectangle to take from the source frame, as fractions of its width/height.                                                                                                                                                                                                                                                                                                                                                   |
| [`EdlEntry`](#muvid.footage.edl.EdlEntry)(song_start, song_end, clip_id[, ...])    | One cut: show `clip_id` over the song span `[song_start, song_end]`.                                                                                                                                                                                                                                                                                                                                                           |
| [`ExcludedSpan`](#muvid.footage.edl.ExcludedSpan)(clip_id, song_start, song_end)       | One span an AUTO-selected edit gave up rather than cut to unvouched footage (muvid#88).                                                                                                                                                                                                                                                                                                                                        |
| [`FootageAlignment`](#muvid.footage.edl.FootageAlignment)(clip_id, offset_s, ...[, ...])   | Where one uploaded clip sits on the song timeline (muvid's per-clip record).                                                                                                                                                                                                                                                                                                                                                   |
| [`HeldFrame`](#muvid.footage.edl.HeldFrame)([index, rate, source_s, after_look])    | Which frame a held cut (`AssemblyCut.rate == 0`) freezes: output frame `index` of a shot read from the cut's `clip_in` for `source_s` seconds at speed `rate`.                                                                                                                                                                                                                                                                 |
| [`MeasuredSpan`](#muvid.footage.edl.MeasuredSpan)(clip_start_s, clip_end_s, ...)       | One stretch of a clip that aligns to the song, measured window by window (`mixing.audio.aligned_spans`; muvid#16 slice 1).                                                                                                                                                                                                                                                                                                     |
| [`Transition`](#muvid.footage.edl.Transition)(duration_s[, curve])                   | How this entry blends IN from its predecessor.                                                                                                                                                                                                                                                                                                                                                                                 |
| [`WeakStretch`](#muvid.footage.edl.WeakStretch)(song_start, song_end, why[, measure]) | A stretch of a synced cut showing footage whose sync is not trustworthy there (muvid#20 clause b): `why` is [`UNVOUCHED_STRETCH`](#muvid.footage.edl.UNVOUCHED_STRETCH) (the aligner does not vouch for the clip's offset — `measure` names the number that failed, with its threshold) or [`UNVERIFIED_STRETCH`](#muvid.footage.edl.UNVERIFIED_STRETCH) (the measured spans do not confirm the placement there). |

### Exceptions

| [`UnreliableAlignmentError`](#muvid.footage.edl.UnreliableAlignmentError)(unvouched)   | An edit cuts to a clip whose OFFSET the aligner could not vouch for (muvid#59).   |
|----------------------------------------------------------------------------------------|-----------------------------------------------------------------------------------|

### *class* muvid.footage.edl.AssemblyCut(song_start, song_end, clip_id, clip_in, clip_path, transition=None, crop=None, crop_end=None, look=None, look_time_varying=False, rate=1.0, clock=1.0, held=None, source_colour=None, source_tonemap=None, sound_db=None, sound_lead_s=0.0, sound_tail_s=0.0)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

A validated cut ready to render: the EDL span + the derived in-point + clip path.

#### *property* clip_interval *: [ClipInterval](muvid.footage.intervals.html.md#muvid.footage.intervals.ClipInterval)*

What this cut reads of its clip, as a labelled clip-time interval.

#### *property* clip_out *: [float](https://docs.python.org/3/builtins/functions.html#float)*

`clip_in` plus the source it
reads (`duration * rate`). Derived, so it cannot disagree with `clip_in`.

* **Type:**
  Seconds into the clip where this span ends

#### clock *: [float](https://docs.python.org/3/builtins/functions.html#float)* *= 1.0*

The part of `rate` that is its video’s clock (`FootageAlignment.rate`,
muvid#18), `1.0` for a free cut or a video with no drift stored. A cut whose
`rate` is only its clock was not retimed by anyone: its own sound still plays,
at that clock ([`muvid.footage.sound`](muvid.footage.sound.html.md#module-muvid.footage.sound)).

#### crop *: [CropWindow](#muvid.footage.edl.CropWindow) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

Carried through from the EDL entry, unchanged — the assembler compiles these
to a `crop` filter, because normalised fractions only become pixels once
you know the source dimensions, which only ffmpeg knows.

#### held *: [HeldFrame](#muvid.footage.edl.HeldFrame) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

for a held cut (`rate == 0`,
[`muvid.footage.gap_fill.hold_fill()`](muvid.footage.gap_fill.html.md#muvid.footage.gap_fill.hold_fill)), the frame it freezes. `None` on a
held cut means the first frame at or after `clip_in`.

* **Type:**
  NOT from the EDL

#### look *: [str](https://docs.python.org/3/builtins/stdtypes.html#str) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

Carried through from the EDL entry, unchanged and already validated — the
`looks` seam. The assembler splices it into the ONE filter template both
of its render sites share, so a look lands identically on a solo cut and on
each side of a blended boundary. See [`EdlEntry.look`](#muvid.footage.edl.EdlEntry.look).

#### look_time_varying *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= False*

only it
knows which boundaries become a separate invocation, which is where a
moving look’s clock must be carried across (muvid#73, muvid#376). See
[`EdlEntry.look_time_varying`](#muvid.footage.edl.EdlEntry.look_time_varying) for the measurement.

* **Type:**
  Carried through unchanged, and the assembler is its ONE consumer

#### rate *: [float](https://docs.python.org/3/builtins/functions.html#float)* *= 1.0*

the assembler reads `duration * rate`
seconds of source and retimes it (`setpts`, before `fps`) onto the span.
What the cut plays at ([`clip_rate_of()`](#muvid.footage.edl.clip_rate_of)): its own speed plus its video’s clock.

* **Type:**
  Carried through from the EDL entry

#### sound_db *: [float](https://docs.python.org/3/builtins/functions.html#float) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

this cut’s own sound level in a render
that keeps the clips’ sound ([`EdlEntry.sound_db`](#muvid.footage.edl.EdlEntry.sound_db)); `None` = default.

* **Type:**
  Carried through from the EDL entry

#### sound_lead_s *: [float](https://docs.python.org/3/builtins/functions.html#float)* *= 0.0*

see [`EdlEntry.sound_lead_s`](#muvid.footage.edl.EdlEntry.sound_lead_s).

* **Type:**
  Carried through from the EDL entry (J/L-cut)

#### source_colour *: [Any](https://docs.python.org/3/library/typing.html#typing.Any)* *= None*

this cut’s source’s colour as the assembler probed it once per
render ([`muvid.footage.colour.SourceColour`](muvid.footage.colour.html.md#muvid.footage.colour.SourceColour) — the matrix to convert FROM
when the source’s tag cannot be trusted, an HDR transfer and its missing tags).
`None`: `scale` reads the frame’s own tags.

* **Type:**
  NOT from the EDL

#### *property* source_duration *: [float](https://docs.python.org/3/builtins/functions.html#float)*

Seconds of the clip this cut consumes — its span at its rate.

#### source_tonemap *: [ToneMap](muvid.footage.colour.html.md#muvid.footage.colour.ToneMap) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

how the assembler tone-maps this cut’s HDR source
(a [`muvid.footage.colour.ToneMap`](muvid.footage.colour.html.md#muvid.footage.colour.ToneMap), the render’s `tone_map`), set when the
probe says HDR AND this ffmpeg can ([`muvid.footage.colour.can_tonemap()`](muvid.footage.colour.html.md#muvid.footage.colour.can_tonemap));
falsy (`None`) when it does not tone-map.

* **Type:**
  NOT from the EDL

#### transition *: [Transition](#muvid.footage.edl.Transition) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

Carried through from the EDL entry, unchanged. `derive_cuts` gains no
transition arithmetic: the extra source material a blend needs is measured
in FRAMES at the render fps, which only the assembler knows.

### muvid.footage.edl.COINCIDENT_S *= 0.001*

Spans shorter than this (seconds) are treated as coincident / zero — guards float
noise. Public because a planner must agree with the gate on which two moments are
one: comparing at a finer tolerance, it can emit a span the gate calls zero
(muvid#210: a beat 60 us before a piece’s end left a 60 us take-over).

### *class* muvid.footage.edl.CropWindow(x, y, w, h)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

A rectangle to take from the source frame, as fractions of its width/height.

Normalised rather than pixels so one window is valid for every clip in a
multi-device edit regardless of its resolution, and so an EDL survives a source
being re-encoded at a different size. `(0, 0, 1, 1)` is the whole frame.

The convention is `burns.Rect`’s, deliberately — top-left origin, window
fraction — so a crop authored here and a Ken Burns path computed there
interoperate with no rename table.

This is the spatial half the EDL lacked: without it every source is letterboxed
onto the canvas, so a portrait clip in a landscape edit is ~68% black bars and a
caller has no way to say which two-thirds of the frame to keep. That choice is
editorial — on a real 478x850 clip of dancers a whole body does not fit in a
full-width 16:9 window at all (315-380px of subject into 269px), so “heads or
feet” is a decision per cut, not a default.

### muvid.footage.edl.DFLT_LOOK_CANVAS *= (1920, 1920)*

The canvas [`validate_edl()`](#muvid.footage.edl.validate_edl) bounds a look against when its caller names
none: the element-wise maximum of `workspace.CANVASES`, so the default is
the LOOSEST bound that is still a bound — never an absent one.

A `None` default would have been the smaller diff and the wrong shape: it
makes “nobody threaded the canvas through” indistinguishable from “this look
is fine”, which is the silent no-op this module refuses everywhere else. The
default only covers a direct caller of [`validate_edl()`](#muvid.footage.edl.validate_edl).

**Every muvid path that can carry a caller’s look passes the real canvas, and
that is asserted by an AST scan of the call sites** rather than by behaviour.
The distinction is load-bearing and an earlier version of this comment glossed
it: three of the five sites validate machine-generated entries from
`select_edl`, which has no `look`, so deleting `canvas=` from any of
them left the whole suite green — the claim was true of one site and prose
about the rest. The scan holds all five (it found the fifth, in
`select_score`), and the one site that deliberately passes no canvas is
recorded with its reason plus a test of the premise that reason rests on. See
`tests/test_edl_look_size_bound.py`. Pinned against
`workspace.CANVASES` by a test rather than imported from it, because
`muvid.footage.edl` is on the import-safe path and `workspace` is not on
it for free.

### muvid.footage.edl.EDGE_S *= 0.25*

phone clips start and
stop with the shake of a thumb on the button. Lives here, with the other cut bounds,
so the genre can publish all three without importing the cutter (numpy).

* **Type:**
  Keep this far (seconds) from a video’s first and last frame

### muvid.footage.edl.EXCLUSION_REASONS *= ('no_vouched_coverage', 'unvouched_selection')*

Every reason [`exclude_unvouched()`](#muvid.footage.edl.exclude_unvouched) can give, for a caller matching on the value.

### *class* muvid.footage.edl.EdlEntry(song_start, song_end, clip_id, transition=None, crop=None, crop_end=None, look=None, look_time_varying=False, look_spec=None, slip_s=0.0, rate=1.0, source_in=None, source_in_by_hand=False, source_in_by_cutter=False, sound_db=None, sound_lead_s=0.0, sound_tail_s=0.0, scores=None, reason='', coverage_forced=False, forced_margin=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One cut: show `clip_id` over the song span `[song_start, song_end]`.

`clip_id == ""` is a **gap entry** — no footage covers this span, and the renderer
fills it (black in v1). Gaps are explicit entries rather than absences so that an EDL
is always contiguous over its span, every span of the song is accounted for by
exactly one entry, and “no clip here” survives a JSON round trip (`clip_id: null`).

#### coverage_forced *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= False*

`True` when the selection took this clip although another covering clip scored
higher over the span (a minimum shot length, a switching cost or the run limit
held it), and `forced_margin` is by how much (composite, `0..1`) it lost
to that best alternative. Omit-when-False / omit-when-None.

#### crop *: [CropWindow](#muvid.footage.edl.CropWindow) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

Take only this rectangle of the source frame. `None` keeps the whole frame
letterboxed onto the canvas, which is what every EDL written before this
field existed means — additive in both directions, like `transition`.

#### crop_end *: [CropWindow](#muvid.footage.edl.CropWindow) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

With `crop`, makes the window MOVE linearly from `crop` to `crop_end`
across the cut — a pan. Same size as `crop` (see [`validate_edl()`](#muvid.footage.edl.validate_edl)): a
window that changes size mid-cut resizes the filter’s output every frame,
which is a different and much less robust thing than a pan. A push-in is
expressed as a *different* fixed window on the *next* cut, or — since the
`looks` seam below — as a `look` carrying a `zoompan` ramp, which is
the one filter that CAN resize its window mid-cut (muvid#66).

#### *property* is_free *: [bool](https://docs.python.org/3/builtins/functions.html#bool)*

A free cut ([`source_in`](#muvid.footage.edl.EdlEntry.source_in) set) — cut to the music, not synced to it.

#### look *: [str](https://docs.python.org/3/builtins/stdtypes.html#str) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

\*\*The `looks` seam.\*\* A compiled ffmpeg filter-chain fragment applied to
this cut’s picture once it has been normalised onto the canvas. `None`
(the default) emits nothing at all, so an EDL written before this field
existed renders byte-identically — additive in both directions, like
`transition` and `crop`.

muvid does not author this string: [`muvid.footage.look`](muvid.footage.look.html.md#module-muvid.footage.look) compiles it
from a `looks.Look` or from a punch-in request. That split is the
whole point of the seam — `looks` decides what a pixel becomes, muvid
keeps `-c:v` and the process shape.

**A caller may still hand one over, so this field is a trust boundary.**
`assemble_music_video` is a live per-caller MCP tool taking free-form
`edl` dicts, and this string becomes ffmpeg the renderer runs. So
`_validate_look()` gates it against the ALLOWLIST
[`LOOK_FILTERS`](#muvid.footage.edl.LOOK_FILTERS) — not against a list of refusals — and also refuses a
fragment that names a container input, that is more than ONE linear chain,
that is not lexically closed, that sets an option muvid has not classified
on one of the four filters that can change the output geometry, or that
asks for a frame more than [`MAX_LOOK_SCALE`](#muvid.footage.edl.MAX_LOOK_SCALE) times the delivery
canvas. The first two of those would break the bounded-memory invariant
the assembler rests on; the allowlist is what keeps a look from writing
this machine’s disk; and the last two are what keep an allowlisted filter
from spending 900 MB of it (muvid#75).

#### look_spec *: [dict](https://docs.python.org/3/builtins/stdtypes.html#dict) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

WHICH named look produced [`look`](#muvid.footage.edl.EdlEntry.look) — `{"name": "slow_push", "zoom": 1.08}`
([`muvid.footage.named_looks`](muvid.footage.named_looks.html.md#module-muvid.footage.named_looks)) — so a screen can show and re-edit the choice
rather than a filter string. Descriptive only: `look` is what renders, and the
two are set together by `service.set_cut`. `None` (the default, and always
for a hand-written filter) emits nothing — additive in both directions. Excluded
from the hash because a dict is not hashable; equality still compares it.

#### look_time_varying *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= False*

Whether [`look`](#muvid.footage.edl.EdlEntry.look) READS THE FILTER CLOCK — a punch-in, a pan, anything
whose expressions mention `t` / `in_time` / `n`. `False` (the
default) means a grade, a LUT, a posterise: a look that draws every frame
the same way and is therefore unaffected by where the clock starts.

**It exists because the string throws that answer away** (muvid#73). A
transitioned boundary renders as a separate two-input invocation whose
inputs are input-side-seeked to the blend window, and input-side `-ss`
rebases the filter timeline to 0 — so a moving look **restarts its ramp**
for the length of the blend. Measured on a 3.0 s cut at 25 fps with a
0.4 s fade and `punch_in(zoom=1.12)`: the solo part’s last frame is
drawn at zoom 1.109 (mean 

```
|diff|
```

 28.1/255 against the same frame rendered
with no look), the blend part’s first frame at zoom 1.000 (0.7/255 —
indistinguishable from no punch at all). muvid cannot rebase the fragment
without rewriting an arbitrary ffmpeg expression, which is exactly what
`looks` refuses to do for itself (its rule 27). The assembler first WARNED
about it; since muvid#376 it renders such a cut’s every part from the cut’s
first on-screen frame through the look and trims afterwards, so the clock
runs on across the blend and the fragment is never touched
(`muvid.footage.assemble._part_plan()`). This flag is what tells it
which cuts need that (a static look would pay the extra decode for nothing).

\*\*A caller-supplied look defaults to `False`, so an UNDECLARED moving
look still restarts on a blend.\*\* That is the known limit of the chosen shape, not an
oversight: the alternative is muvid deciding by reading the fragment,
which is the same rewriting-an-arbitrary-expression problem one step
earlier. muvid’s own compilers declare it for you —
[`muvid.footage.look.punch_in()`](muvid.footage.look.html.md#muvid.footage.look.punch_in) and
[`motion()`](muvid.footage.look.html.md#muvid.footage.look.motion) return a fragment that says `True`,
[`stylize()`](muvid.footage.look.html.md#muvid.footage.look.stylize) one that answers from the compiled
plan, and [`punch_in_cuts()`](muvid.footage.look.html.md#muvid.footage.look.punch_in_cuts) sets this field FROM
the fragment rather than hardcoding it.

#### rate *: [float](https://docs.python.org/3/builtins/functions.html#float)* *= 1.0*

how fast this cut plays its video — `1.03` shows 3 % more footage
over the same span of song, so the dancers move 3 % faster; the song is never
touched. With [`slip_s`](#muvid.footage.edl.EdlEntry.slip_s) it makes the cut’s footage time an AFFINE map of
song time, `clip_in_of(e) + rate * (t - song_start)` ([`clip_time_at()`](#muvid.footage.edl.clip_time_at));
short cuts, each with its own, make a piecewise-linear time-warp. Bounded to
`1 +- RATE_MAX_DEV`; `1.0` (the default) emits nothing.

* **Type:**
  **Speed**

#### reason *: [str](https://docs.python.org/3/builtins/stdtypes.html#str)* *= ''*

the best-scoring video here, the only one covering the
stretch, or kept over a higher-scoring one and why. `""` = none given.

* **Type:**
  One sentence in words

#### scores *: [dict](https://docs.python.org/3/builtins/stdtypes.html#dict) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

**Why this cut** (muvid#20 item 3) — what the `weighted` selection knew when it
chose this clip, so a screen can say why and a person can overrule it. Descriptive
only and absent from equality and the hash (they describe how a cut was chosen,
not the cut); every one omits when unset, so an old EDL and an old reader are
unaffected. [`scores`](#muvid.footage.edl.EdlEntry.scores): the mean normalised score of each measured metric over
the span, `{metric: 0..1}`.

#### slip_s *: [float](https://docs.python.org/3/builtins/functions.html#float)* *= 0.0*

shift WHICH moment of the video this cut shows, by `slip_s`
seconds, without moving the cut on the song. The clip’s alignment offset is
the coarse sync (measured from its own soundtrack); a slip is the local
correction on top of it, per cut — a dancer who is a little late on this
stretch, shown a little earlier (`slip_s > 0` reads LATER footage). A jump
in footage time at a cut boundary is invisible, which is why this is a cut
property and needs no speed change. Bounded by [`SLIP_MAX_S`](#muvid.footage.edl.SLIP_MAX_S); `0.0`
(the default) emits nothing — additive in both directions, like the rest.

* **Type:**
  **Slip**

#### sound_db *: [float](https://docs.python.org/3/builtins/functions.html#float) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

**Sound level** of this cut’s OWN audio (dB), heard only in a render that keeps
the clips’ sound (`render(sound="song_and_clips")`): `0` as recorded, `-12`
a quiet room bed under the music, `-60` silent. `None` (the default) is the
render’s default level. A promo plays a soundbite at full level and the rest of
its shots as a bed, so the chatter behind a pose does not compete with the
instructor. Within [`SOUND_DB_RANGE`](#muvid.footage.edl.SOUND_DB_RANGE); omit-when-None, like the rest.

#### sound_lead_s *: [float](https://docs.python.org/3/builtins/functions.html#float)* *= 0.0*

this cut’s own sound starts [`sound_lead_s`](#muvid.footage.edl.EdlEntry.sound_lead_s)
seconds BEFORE its picture (a J-cut: the voice is heard, then seen) and runs
`sound_tail_s` seconds AFTER it (an L-cut: the picture moves on, the voice
stays). The extra sound is the clip’s own, from before `clip_in` and past the
cut’s end, laid over the neighbouring cuts’ sound; only a render that keeps the
clips’ sound hears it. Within `0..SOUND_OVERLAP_MAX_S`; omit-when-0.

* **Type:**
  **J-cut / L-cut** (promo rule 21)

#### source_in *: [float](https://docs.python.org/3/builtins/functions.html#float) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

**Free placement** — the cut shows its clip from `source_in` seconds of the
clip’s OWN time, whatever the clip’s alignment says. `None` (the default) is an
ANCHORED cut: footage time follows from where the clip sits on the song
(`song_start - offset + slip`), which is what a recording of the song needs.
A free cut is what footage that does NOT contain the song needs — holiday clips,
b-roll, stills — cut to the music rather than synced to it: its map is
`source_in + slip + rate * (t - song_start)` ([`clip_in_of()`](#muvid.footage.edl.clip_in_of)), and since it
claims no sync there is nothing for the aligner to vouch for (see
[`placed_as()`](#muvid.footage.edl.placed_as)). Additive in both directions, like the rest: an EDL without it
means what it always meant.

#### source_in_by_cutter *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= False*

the CUTTER chose [`source_in`](#muvid.footage.edl.EdlEntry.source_in)
(set when `music_cut` fills a free video cut). `explain_edit` gives its
beat-change rationale only for an in-point that says so; a record without it, a
swap, a `save_edit` write or an editor move gets a neutral sentence (less
detail, never false). Cleared with [`source_in_by_hand`](#muvid.footage.edl.EdlEntry.source_in_by_hand) whenever a person
sets or the swap re-picks the in-point. Omit-when-False.

* **Type:**
  The other half of the provenance (muvid#357)

#### source_in_by_hand *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= False*

a person CHOSE which part of the video this cut
shows (`set_cut(source_in_s=)`), as opposed to the cutter picking it. Only
`explain_edit` reads it (so it does not invent a rationale for a hand-picked
part, muvid#342); it changes no pixels. Cleared when the cut is given another
video. Omit-when-False, like [`look_time_varying`](#muvid.footage.edl.EdlEntry.look_time_varying).

* **Type:**
  Provenance of [`source_in`](#muvid.footage.edl.EdlEntry.source_in)

#### transition *: [Transition](#muvid.footage.edl.Transition) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

Blend in from the predecessor rather than hard-cutting. `None` (the
default) is a hard cut, so an EDL written before this field existed is a
valid EDL now, and one written with it, read by older code, renders hard
cuts — degraded, never wrong, in both directions.

### *class* muvid.footage.edl.ExcludedSpan(clip_id, song_start, song_end, reason='no_vouched_coverage', confidence=0.0, support=None, margin=None, song_verdict=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One span an AUTO-selected edit gave up rather than cut to unvouched footage (muvid#88).

A typed record, not a log line: it is returned to the caller (and over the MCP wire),
because “your video is shorter than the song” is only actionable next to *which* clip
was set aside, *where*, and *on what numbers*. The numbers are the same three
[`vouches_for()`](#muvid.footage.edl.vouches_for) reached its verdict on, so the report and the gate can never
disagree about why. `song_verdict` is the fingerprint’s second opinion (muvid#251),
which can set a span aside while those three numbers pass (judged when reported).

#### to_dict()

JSON-ready. `support`/`margin` stay `None` — “not measured” is not zero;
`song_verdict` is left out when there is no fingerprint.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### *class* muvid.footage.edl.FootageAlignment(clip_id, offset_s, confidence, duration_s, coverage, overlaps=True, support=None, reliable=True, window_s=None, hop_s=None, margin=None, source='measured', spans=None, song_match=None, picture_s=None, rate=1.0, drift=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Where one uploaded clip sits on the song timeline (muvid’s per-clip record).

Mirrors `mixing.audio.ClipAlignment` but keyed by the caller-facing `clip_id` and
JSON-round-trippable (persisted in the project manifest).

#### drift *: [dict](https://docs.python.org/3/builtins/stdtypes.html#dict) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

the slope,
the windows, their scatter), kept so a report can say why; `None` when no
drift was stored. Never compared, and omitted from `to_dict()` when `None`.

* **Type:**
  How `rate` was found (`muvid.footage.drift.Drift.to_dict()`

#### margin *: [float](https://docs.python.org/3/builtins/functions.html#float) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

How far `support`’s tally for this offset sits ABOVE the tally for the best
offset outside the tolerance — `None` on the same quorum as `support`.

`support` says how much evidence reaches this offset; this says whether
anything disputes it, and they are different questions. A NEGATIVE value means
the clip’s own evidence prefers somewhere else, which is a refusal rather than a
weak endorsement. See [`MIN_MARGIN`](#muvid.footage.edl.MIN_MARGIN) — this is the number muvid#59 was
actually missing, since its near-ties (0.993/0.989/0.987) are invisible to any
fraction that does not look at the runner-up.

#### overlaps *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= True*

Whether the clip intersects the song timeline at all. A clip that does NOT is
still recorded — a source must never leave the addressable set as a side effect
of being measured. Selection filters on this; reporting shows it with a reason.

#### picture_s *: [float](https://docs.python.org/3/builtins/functions.html#float) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

How long the clip’s PICTURE runs, when that was probed (`None` = not recorded:
the audio-measured `duration_s` stands). Derived from the manifest on load
(`service._aligned` / `_placements`), never persisted here and never compared:
a free cut reads only the picture, so [`placed_as()`](#muvid.footage.edl.placed_as) bounds it by this
(muvid#322).

#### rate *: [float](https://docs.python.org/3/builtins/functions.html#float)* *= 1.0*

seconds of video per second of
song. `1.0` (the default, and every record from before it existed) is a pure
translation, `song = clip + offset_s`; otherwise `offset_s` is the song time
of the video’s FIRST frame and `song = offset_s + clip / rate`. Read it only
through [`song_to_clip()`](#muvid.footage.edl.song_to_clip) / [`clip_to_song()`](#muvid.footage.edl.clip_to_song), never beside `offset_s`
by hand. Omitted from `to_dict()` at `1.0`, so those records stay
byte-identical.

* **Type:**
  The video’s clock against the song’s (muvid#18)

#### reliable *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= True*

Whether the aligner VOUCHES for `offset_s`. False means “measured, recorded,
and not to be cut to without the caller saying so” — see
[`UnreliableAlignmentError`](#muvid.footage.edl.UnreliableAlignmentError), which [`validate_edl()`](#muvid.footage.edl.validate_edl) raises.

Defaults True for a record built in code; a record read from disk that predates
the field gets its verdict DERIVED instead (see `from_dict()`), never
assumed.

#### song_match *: [dict](https://docs.python.org/3/builtins/stdtypes.html#dict) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

The fingerprint second opinion’s record (`SongMatch.to_dict()`, muvid#251) —
whether the clip’s audio contains the song at all, and the evidence (votes,
ratio, hashes, the bars it was judged under), kept so a report can say WHY a
clip was refused. Its verdict was folded into `reliable` when it was measured;
a stored `reliable` is never re-judged (re-aligning is how you re-judge, as
for the vote). `None` when not measured (a declared offset, a record from
before it existed); omitted from `to_dict()` then, so those records stay
byte-identical.

#### source *: [str](https://docs.python.org/3/builtins/stdtypes.html#str)* *= 'measured'*

[`MEASURED`](#muvid.footage.edl.MEASURED) (the aligner found it by audio) or
`DECLARED` (a person set it — `muvid.footage.service.set_offset`). A
declared record carries `reliable=True` because a person vouched for it, and
`confidence=1.0` / `support=None` because no measurement was made; read
`source` before reading either as evidence. Records on disk that predate the
field were all written by the aligner, so it defaults to measured.

* **Type:**
  How the offset is KNOWN

#### spans *: [tuple](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[MeasuredSpan](#muvid.footage.edl.MeasuredSpan), ...] | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

The clip’s stretches measured window by window, at whatever offset each aligns
([`MeasuredSpan`](#muvid.footage.edl.MeasuredSpan), muvid#16 slice 1) — `None` when not measured (the
default: it costs a correlation per window), `()` when nothing in the clip
aligns. Selection refuses on it (slice 2) and frame-timed scoring maps clip time to
song time piecewise over it (slice 3, [`clip_to_song_times()`](muvid.footage.scoring.grid.html.md#muvid.footage.scoring.grid.clip_to_song_times)),
so [`align_fingerprint()`](muvid.footage.scoring.grid.html.md#muvid.footage.scoring.grid.align_fingerprint) hashes it when present;
shot boundaries and lip-sync still use the single `offset_s`.
Omitted from `to_dict()` when `None`, so records without it stay
byte-identical.

#### support *: [float](https://docs.python.org/3/builtins/functions.html#float) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

Fraction of the clip’s independent analysis windows that agree on `offset_s`.
`None` means no vote was held — since `mixing>=0.0.48` fits the window to the
clip, that is now only a clip shorter than `window_floor + hop` = 4.5 s
(measured: 4.4 s unvoted, 4.5 s the first with a number). It is a different fact from “the windows disagreed”,
which is why it is not 0.0. `window_s` records the grid it was measured on and
is reported as a diagnostic; it does NOT qualify the number — see the note above
[`MIN_SUPPORT`](#muvid.footage.edl.MIN_SUPPORT) for why a window-based qualifier was removed rather than
re-tuned.

\*\*This, not `confidence`, is the honest number\*\* (muvid#59). A correlation
coefficient says how well the winning lag scored; it cannot say whether the
runner-up scored the same, which is the entire failure mode on repetitive
music. A support fraction says how much of the clip actually agrees — on the
shoot that produced this issue the three correct offsets carried 10/24, 17/37
and 45/61, while the confidently-wrong ones the old estimator returned had no
agreement to speak of at all.

#### window_s *: [float](https://docs.python.org/3/builtins/functions.html#float) | [None](https://docs.python.org/3/builtins/constants.html#None)* *= None*

The analysis grid `support` was measured on — `None` in exactly the cases
`support` is. Recorded because since `mixing>=0.0.48` the estimator fits the
window to the clip, so the SCALE of `support` is a per-clip quantity: without
these, comparing two clips’ support means comparing numbers that answer different
questions. [`vouches_for()`](#muvid.footage.edl.vouches_for) reads `window_s`; `hop_s` is carried because
the pair is what makes a support fraction reproducible (which windows were
eligible to agree depends on the hop), and a record that cannot reproduce its own
measurement is a record you have to take on faith.

### *class* muvid.footage.edl.HeldFrame(index=0, rate=1.0, source_s=0.5, after_look=False)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Which frame a held cut (`AssemblyCut.rate == 0`) freezes: output frame
`index` of a shot read from the cut’s `clip_in` for `source_s` seconds at
speed `rate`. The assembler replays that shot’s own decode and frame grid, so the
freeze is the very frame the moving cut showed (muvid#443).

`after_look` counts that frame at the END of the cut’s look instead of before it:
the look runs over the replayed shot and stops on its framing at that frame, for a
look that moves (muvid#449). A held cut whose own look is declared time-varying (a
gap filler’s) runs that look over the freeze instead.

### muvid.footage.edl.LOOKS_EFFECTS_NOT_OFFERED *= {'curves': '\`curves\` has \`plot=\`, which WRITES a script to a path the caller names (the \`metadata=file=\` class this allowlist exists to stop), and \`psfile=\`, which reads one. Never allow it by name', 'gate_weave': 'compiles to \`crop=...:exact=1\`, an option the geometry table does not classify, and to \`setsar\`, which is not offered; its \`scale=w=iw+4\` is a size expression the frame bound refuses besides', 'halation': 'compiles to split/blend with pad labels, which the one-linear-chain rule refuses', 'region': "compiles to split/pixelize/blend with pad labels (looks 0.0.44), which the one-linear-chain rule refuses; the tracked box it needs is not something a cut's look can carry yet", 'ripple': 'compiles to split/blend with pad labels around a \`geq\` (looks 0.0.38), which the one-linear-chain rule refuses; \`geq\` is a per-pixel expression, not yet costed in the memory budget'}*

`looks` effects muvid’s gate does not offer, each with why. A look naming one
is refused at the gate by filter name; the drift tests read this table so the
omission is recorded rather than a failure. Revisit with a person (muvid#180).

### muvid.footage.edl.LOOK_FILTERS *= frozenset({'bilateral', 'boxblur', 'colorbalance', 'colorchannelmixer', 'colorlevels', 'crop', 'eq', 'gblur', 'hue', 'lut3d', 'lutrgb', 'lutyuv', 'noise', 'null', 'pad', 'scale', 'setpts', 'unsharp', 'vignette', 'zoompan'})*

The filters a `look` may name. **An allowlist, because a look is executable
ffmpeg arriving from a remote caller.**

`assemble_music_video` is a live MCP tool on the per-caller reelee AV
connector and its `edl` argument is free-form dicts, so this string is
attacker-supplied input to a process that can write the host’s filesystem.
Measured, on this branch before the allowlist existed: a look of
`metadata=mode=print:file=<any path the renderer can write>` passed the gate,
rendered normally, returned a success payload, and truncated the named file to
zero bytes. `deshake=filename=` is a second, structurally different write
primitive; `movie=`/`amovie=` open an unaccounted container; `sendcmd`,
`signature`, `ssim` and `psnr` each name a file of their own.

A blocklist cannot close that — there are ~481 filters and the dangerous ones
have nothing lexical in common. So the rule is the one this module already uses
for [`TRANSITION_CURVES`](#muvid.footage.edl.TRANSITION_CURVES) and that `an`’s camera table uses for moves:
**a curated vocabulary we own, refused at the gate rather than discovered as an
ffmpeg side effect three stages later.**

Two groups, and the split is the maintenance rule:

- **Compiled** — every filter the two compilers on this seam can emit:
  [`muvid.footage.look`](muvid.footage.look.html.md#module-muvid.footage.look) (`zoompan`/`crop`/`scale`/`setpts`, via
  > `looks.compile_motion`) and `looks`’ registered ffmpeg implementations
  > (their declared `ImplRef.requires_filters`). This set is \*pinned against
  > `looks` by a test\*, deliberately rather than derived from it at import
  > time: deriving would let a new `looks` effect widen muvid’s remote-input
  > surface silently, where the test makes it a decision someone records here.
- **Hand-authored** — `hue`, the one filter this repo’s own docstrings reach
  for and nothing compiles. It is LGPL, takes no path, and is what a person
  writes when they want “desaturate that shot”.

**What earns a place here**, and it is checked by
`tests/test_edl_look.py::test_no_allowlisted_filter_can_name_a_file`: the
filter must declare no filesystem-path option at all. `lut3d`’s `file` is
the single recorded exception (`_LOOK_FILE_OPTIONS`) — it *loads* a
`.cube`, which is how `looks`’ flagship grade reaches its LUT, and it reads
rather than writes (a cube `looks.materialize` builds must land in
[`muvid.paths.lut_dir()`](muvid.paths.html.md#muvid.paths.lut_dir) — pass `into=` — and be named relative to it, to pass
muvid#252’s rule). Nothing
else may name a path, so adding a filter here is a
two-place edit and the second place is a measurement of the real binary.

**The frame size an allowlisted filter may ask for is bounded separately**
(muvid#75) — see `_LOOK_GEOMETRY_FILTERS` and [`MAX_LOOK_SCALE`](#muvid.footage.edl.MAX_LOOK_SCALE).
The allowlist is a vocabulary; it says nothing about the PARAMETERS a member
is given, and one of those parameters is memory. Nor is a size bound a bound
on the OPTIONS that set a size: `pad`’s `aspect` and `scale`’s
`force_original_aspect_ratio` both move the frame while declaring no
dimension a bound can read, so the four filters that can change the output
geometry are allowlisted per OPTION as well as by name.

**\`\`lut3d=file=\`\` is confined separately** (muvid#244, muvid#252): before that it
would *attempt* to open any path the renderer could read, and load a cube of any
size. `_validate_look_luts()` now allows only a LUT NAME — the cube’s path
relative to [`muvid.paths.lut_dir()`](muvid.paths.html.md#muvid.paths.lut_dir) — and the assembler resolves it there and
checks `LUT_3D_SIZE` at most [`muvid.footage.luts.MAX_LUT_SIZE`](muvid.footage.luts.html.md#muvid.footage.luts.MAX_LUT_SIZE) ([`muvid.footage.luts`](muvid.footage.luts.html.md#module-muvid.footage.luts)).

### muvid.footage.edl.MAX_EDL_ENTRIES *= 500*

Cap on EDL entries (env-tunable), on BOTH the auto and the explicit-`edl` paths. The
assembler runs one bounded ffmpeg per PART (memory O(1) in cut count), so this caps
total WORK — N encoder invocations on a shared box — not a single command’s inputs.
It counts footage CUTS, and parts are no longer one-per-cut: a transitioned boundary
adds a part, so a fully-transitioned edit approaches `2 * cuts` invocations. The cap
stays on cuts deliberately — it is the number the caller wrote and can act on — but
read it as bounding work only to within that factor.

### muvid.footage.edl.MAX_LOOK_COST *= 150.0*

The memory a look may cost, in canvas-sized YUV frames (`_look_cost()`) — ONE
budget in place of the three counts of muvid#196/#199 (resizes, links holding a large
frame, heavy filters), which each answered one version of this question (#229).

Calibrated against measurements (ffmpeg 8.0.1, a 1920x1080 canvas, peak RSS):

| look                                                           | cost   | peak RSS   |
|----------------------------------------------------------------|--------|------------|
| the worst look the three caps kept (zoompan to 16x, vignette…) | ~121   | 649 MB     |
| `bilateral` at 16x the canvas (the #199 review)                | ~284   | 940 MB     |
| `scale,pad` to 16x + 7x (colorchannelmixer, eq) (muvid#199)    | ~819   | 2527 MB    |

150 keeps the first with room and refuses the others. Encoding (libx264, the
assembler’s shape), the worst of 230 looks a search found under it measured 1084 MB,
against 1034 for the worst look the three caps kept and 640 with no look: the budget
holds memory where the caps did. That look is measured in CI under a ceiling
(`test_the_worst_look_the_budget_keeps_...`). `bilateral` keeps its count
(`MAX_LOOK_HEAVY_LINKS`): its working set follows the format, which no flat
price bounds.

### muvid.footage.edl.MAX_LOOK_LINKS *= 16*

How many filter links one look may carry. **Bounding the frame does not bound the
memory** — that is the half [`MAX_LOOK_SCALE`](#muvid.footage.edl.MAX_LOOK_SCALE) misses: thirty-two links of
`scale=7680:4320` on a 1920x1080 canvas measured 1648 MB, every one inside the
size cap. This total bounds the GRAPH; what bounds the memory is
[`MAX_LOOK_COST`](#muvid.footage.edl.MAX_LOOK_COST) below. muvid’s own compilers emit 1 link for `punch_in` and at
most 7 for a `stylize` (the named look `cartoon`).

### muvid.footage.edl.MAX_LOOK_SCALE *= 4*

How many times the delivery canvas a `look` may ask for, PER DIMENSION
(env-tunable). So the area bound is `MAX_LOOK_SCALE ** 2` — 16x the canvas.

**Four, chosen against measurements rather than taste.** Three of them:

- `2` is the standard supersample and would be the tempting answer, but it
  REFUSES a look muvid itself compiles: `stylize(fill, target="1080x1080")`
  on a 640x360 canvas emits `scale=1920:1080,crop=1080:1080:420:0`, which is
  exactly 3x linear. A bound that refuses the seam it protects is not a bound,
  it is an outage.
- `3` accepts that one *exactly on the boundary*, which is one rounding away
  from the same outage.
- `4` caps the worst case at 4x muvid’s largest canvas — 7680x4320 — which
  measures **184.8 MB** peak RSS, against **327.6 MB** for the
  `scale=8000:8000` this closes and the ~2 GB `scale=20000:20000`
  extrapolates to. (ffmpeg 9.0.1, three frames from a 64x48 source,
  `/usr/bin/time -l`; the same harness reads 18.8 MB for `scale=64:48` and
  32.8 MB for `scale=1920:1080`.)

Bigger than the canvas is never useful — the delivered frame IS the canvas, so
anything past it is resampled straight back down — which is why a *small*
multiple is the whole of the legitimate range.

### muvid.footage.edl.MEASURED *= 'measured'*

the aligner found the offset, or a person set it.

* **Type:**
  `FootageAlignment.source` values

### muvid.footage.edl.MIN_CONFIDENCE *= 0.1*

Below this, a whole-clip correlation coefficient does not vouch for its offset
(env `MUVID_FOOTAGE_MIN_CONFIDENCE`). Calibrated for the clean-master-vs-phone
regime the connector actually sees, on the onset-envelope feature (muvid#15):
measured against a studio master, four provably-correct clips scored 0.173-0.603
while the one genuinely unrelated clip scored 0.021 — so 0.1 separates them ~2x/5x,
where the old 0.3 (a defensible number for the EASIER clip-to-clip regime) flagged
five of six correct alignments as suspect.

**Read it as the weak instrument it is.** muvid#59 is the demonstration: on a
repetitive track the three wrong offsets scored 0.086, 0.121 and 0.086, so this
threshold catches two of the three and lets the third — 83 s wrong — through. A
coefficient cannot see the runner-up peak that makes it a coin flip; only
[`FootageAlignment.support`](#muvid.footage.edl.FootageAlignment.support) can. This is the fallback for an aligner that
reports no support, not the measure of record.

**0.1 is kept, not re-derived, and that is a deliberate refusal to invent a number.**
The consensus estimator changed what the coefficient IS — a median over the winning
window group rather than one whole-clip argmax’s score — so the muvid#15 calibration
no longer describes it, and 8 s of white noise that used to fall under 0.1 now scores
0.102-0.139 across ten seeds. The obvious response is to raise the threshold past
that floor. **It does not work**, measured on clips of the muvid#59 master under the
30 s vote boundary: worst CORRECT alignment 0.129, worst NOISE 0.139. The two
distributions overlap, so every threshold either admits noise or refuses correct
footage, and one picked to pass a noise-floor test would refuse real clips while
looking green. See [`vouches_for()`](#muvid.footage.edl.vouches_for) for the rest of the evidence and muvid#91 for
the decision this leaves open.

### muvid.footage.edl.MIN_MARGIN *= 0.0*

Margin must EXCEED this for an offset to be vouched for (env
`MUVID_FOOTAGE_MIN_MARGIN`). This is the SEPARATOR, and zero is the meaningful
value rather than a tunable one: `mixing`’s margin is the graded tally at the
chosen offset minus the tally at the best offset outside the tolerance, so
`> 0` means “the clip’s own evidence prefers THIS offset over every other one it
considered”, `== 0` means it is indifferent, and `< 0` means **the evidence
actually prefers somewhere else**.

A negative margin is therefore a refusal in its own right, not merely a failure to
endorse — and it is the cleanest signal measured anywhere in muvid#59: five of six
pure-noise clips came back negative (-0.167, -0.172, -0.176, -0.218, -0.317) and not
one correct alignment did.

**Why this is the quantity that was missing.** muvid#59’s diagnosis was near-tied
peaks — the second-to-first ratios on that shoot measured 0.993, 0.989 and 0.987 —
and no support fraction, however graded, can see a runner-up at all. Three scalars
failed to separate this population before this one: the raw coefficient, the
envelope coefficient, and support.

One boundary worth knowing before tuning it: a rival closer than `mixing`’s
`offset_tolerance_s` is the same hypothesis by construction and never subtracts
(measured upstream: a rival 0.20 s away leaves the margin at 1.000, one 0.30 s away
takes it to 0.505). **Margin separates different offsets; it is not a precision
claim about the one it chose.**

### muvid.footage.edl.MIN_SUPPORT *= 0.5*

Support must EXCEED this for an offset to be vouched for (env
`MUVID_FOOTAGE_MIN_SUPPORT`). Strictly greater, and the value is the meaning:
`mixing` grades a window 1.0 when its own argmax reached the offset and at most
`BALLOT_VOTE_WEIGHT` (0.5) when the offset was merely on its ballot, so **0.5 is
exactly the ceiling of ballot-only evidence** — at 0.5 nothing found the offset
unaided; above it, something did.

**This nearly went to 0.25, and the measurement that stopped it is the one worth
keeping.** On the muvid#59 master — 24 correct alignments against six pure-noise
clips — `margin > 0` alone scored 24/24 and 0/6 where this threshold scores 18/24,
so dropping the floor and letting [`MIN_MARGIN`](#muvid.footage.edl.MIN_MARGIN) separate looked strictly better.
It is not. **Every wrong case in that set was pure NOISE; not one was an ALIAS** — a
bar-multiple repeat of the true offset — which is the case muvid#59 is actually made
of. Measured on a tiled fixture, clips of the same source at a true offset of 28.0 s:

| clip     | offset     | correct?   | support   | margin     |
|----------|------------|------------|-----------|------------|
| 8 s      | 27.988     | yes        | 0.572     | +0.237     |
| **10 s** | **35.974** | **NO**     | **0.487** | **+0.115** |
| 12 s     | 27.990     | yes        | 0.659     | +0.217     |
| **14 s** | **11.956** | **NO**     | 0.451     | **-0.349** |
| 16 s     | 27.986     | yes        | 0.722     | +0.353     |
| 20 s     | 27.990     | yes        | 0.638     | +0.197     |

The 10 s clip lands on a repeat with BOTH numbers positive, so a 0.25 floor vouches
for an offset 7.97 s wrong that this one refuses. The 14 s repeat *is* caught by a
negative margin — margin catches some aliases and not others, which is worse than a
clean signal because it looks like one. Across both data sets:

So the floor is load-bearing on repeating references, which is the material this
whole issue is about, and it costs six correct short clips (support 0.30-0.38) to
keep. That is the safe direction: a refusal is visible and recoverable, a repeat
rendered as if true is the failure muvid#59 exists to prevent.

Thirty real cases and six synthetic ones is encouraging and not proof. Re-run BOTH
tables before moving this — and make sure the set you re-run contains aliases, not
only noise, which is the mistake that nearly lowered it.

### muvid.footage.edl.MIN_TRANSITION_S *= 0.04*

Shortest transition that is not a lie. Below roughly one frame the xfade emits
no blended frames at all and the “transition” is a hard cut wearing a label —
the same class of silent no-op as muvid#44’s `camera: {move: static}`, which
`an` refused precisely so it could not happen quietly. The renderer ALSO warns
if a transition rounds to zero frames at the actual render fps, which this
song-time floor cannot know.

### *class* muvid.footage.edl.MeasuredSpan(clip_start_s, clip_end_s, offset_s, confidence, support=None, margin=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One stretch of a clip that aligns to the song, measured window by window
(`mixing.audio.aligned_spans`; muvid#16 slice 1).

`clip_start_s`/`clip_end_s` are clip time; `offset_s` places the stretch on
the song (`song = clip + offset_s`). A clip whose parts sit at different offsets
(a take stopped and restarted) has several; material the song does not contain has
none. Edges are accurate to about the analysis window, which is enough to tell two
takes apart and NOT enough to cut on: selection only PREFERS away from a long
unverified stretch ([`selection_unverified_stretches()`](#muvid.footage.edl.selection_unverified_stretches)), never cuts at an edge.

### muvid.footage.edl.NO_VOUCHED_COVERAGE *= 'no_vouched_coverage'*

nothing the aligner vouches for covers it at all. The
honest answer is a gap, and the remedy is to re-align or re-shoot.

* **Type:**
  The span had no alternative

### muvid.footage.edl.RATE_MAX_DEV *= 0.08*

8 %, a nudge that keeps a
dancer looking like themselves. A larger change is a slow-motion or fast-forward
effect, a different tool.

* **Type:**
  How far a cut’s speed may move from 1, either way

### muvid.footage.edl.SELECTION_MIN_UNVERIFIED_S *= 10.0*

half the span
window. A whole window (the first threshold) dropped stretches the measurement does
see — #16’s own example, the 18 s end of a 78 s take that stopped matching, no longer
steered — while the 0.6 s flash it was raised against is far below this. It equals
mixing’s span HOP, so the shortest inner dropout it reports (two failed windows, one
hop) sits exactly on it: compared with a `_EPS` tolerance, so it counts.

* **Type:**
  The shortest unverified stretch SELECTION steers away from (muvid#241)

### muvid.footage.edl.SLIP_MAX_S *= 0.5*

about one beat at 128 BPM. A
slip is a local correction on top of the clip’s measured alignment; a shift
larger than a beat is a different alignment, which is `set_offset`’s job.

* **Type:**
  The largest slip a cut may carry, either way (s)

### muvid.footage.edl.SONG_ABSENT *= 'absent'*

The fingerprint verdict that refuses an offset (`mixing.audio.fingerprint`).

### muvid.footage.edl.SONG_END_TOLERANCE_S *= 0.05*

How far past the song’s end an entry may run and still be read as ending AT it
(seconds, env-tunable). A song’s duration is a measurement, and measuring the same
song again moves it: re-setting an identical song re-measured 63.624 s as 63.620 s,
and a saved edit whose last cut ended at the old end was refused as “outside the
song” by 4 ms (muvid#388). Within this band an entry is SNAPPED to the song’s end
([`fit_to_song_end()`](#muvid.footage.edl.fit_to_song_end)), never refused; beyond it the refusal stands, because a
cut that far past the end was made against a different song. 50 ms is above any
re-measure seen and below a frame at 20 fps, so the snap is never visible.

### muvid.footage.edl.SONG_THRESHOLDS *= {'max_absent_vote_rate': 0.0013, 'max_absent_votes': 19, 'min_query_hashes': 1500, 'min_ratio': 4.0, 'min_votes': 20}*

The bars `mixing.audio.fingerprint.song_verdict` judges a clip’s song match by,
calibrated on the muvid#59 shoot (muvid#251): 9774 clip-song cases, phone
recordings of one track against 19 songs, 10 s windows to whole files. Under them,
0 of 8953 negatives read “contains” and 0 of 561 positives read “absent”; negatives
read “absent” 8 % of the time at 10 s, rising to 97 % at 60 s and 100 % on whole
files. `max_absent_votes` caps chance coincidences; `max_absent_vote_rate` is
the floor on hashes a PRESENT song keeps (0.15-2 % on those recordings), so a short
clip under the cap is not called absent. Caveat, stated where the numbers are: one track,
one shoot, so a second unrelated shoot should be measured before these are trusted
further. A plain mapping (not `SongThresholds`) so this module stays numpy-free.
Each bar is env-tunable (`MUVID_FOOTAGE_SONG_<NAME>`), the hedge against a false
“absent” in production, as `MUVID_FOOTAGE_MIN_SUPPORT` is for the vote.

### muvid.footage.edl.SOUND_DB_RANGE *= (-60.0, 12.0)*

from silent to a modest boost.

* **Type:**
  The levels a cut’s own sound may be set to (dB)

### muvid.footage.edl.SOUND_OVERLAP_MAX_S *= 3.0*

The longest a cut’s sound may lead or trail its picture (seconds). Research rule 21
puts a J/L-cut at 0.5-1.5 s; past a few seconds it is a different edit.

### muvid.footage.edl.SPAN_EDGE_ACCURACY_S *= 20.0*

How accurate a measured span’s edges are, in seconds — `mixing`’s span window
(`SPAN_WINDOW_S`), restated so this module stays import-light (a test pins it).

### muvid.footage.edl.SPAN_OFFSET_TOLERANCE_S *= 0.25*

How far a measured span’s offset may sit from its clip’s offset and still be read
as THAT placement (seconds) — `mixing`’s own span tolerance
(`SPAN_OFFSET_TOLERANCE_S`), restated so this module stays import-light.

### muvid.footage.edl.STILL_DURATION_S *= 3600.0*

it can be held for any span of song, so
its duration is a bound rather than a measurement — longer than any song muvid takes.

* **Type:**
  How long a still image “lasts” as a source

### muvid.footage.edl.TRANSITION_CURVES *= frozenset({'circleclose', 'circleopen', 'dissolve', 'fade', 'fadeblack', 'fadewhite', 'slidedown', 'slideleft', 'slideright', 'slideup', 'smoothleft', 'smoothright', 'wipedown', 'wipeleft', 'wiperight', 'wipeup'})*

The transition curves muvid offers. A curated subset of ffmpeg’s 58 `xfade`
transitions, not all of them: this is a vocabulary we own and must keep working
across ffmpeg builds, and an unrecognised name is refused at
[`validate_edl()`](#muvid.footage.edl.validate_edl) rather than discovered as an ffmpeg error three stages
later. Same posture as the `an` camera-move table — translate at the boundary,
never pass a name through and hope.

### muvid.footage.edl.TRANSITION_SPLIT *= 0.5*

the fraction taken from
BEFORE the boundary. `0.5` is centred — each side supplies `duration/2` of
extra source, and the perceptual midpoint of the blend lands exactly on the
authored boundary.

Not a tuning knob. A trailing transition (`1.0`) would need spare coverage on
only one side and is therefore satisfiable at more boundaries — but it puts the
perceived cut `duration/2` LATE on every transition, which is precisely what
the beat-snapped Viterbi selector in [`muvid.footage.select_score`](muvid.footage.select_score.html.md#module-muvid.footage.select_score) exists to
prevent. Centring is also the NLE convention (“centered on cut”).

* **Type:**
  Where a transition sits relative to the cut it is on

### *class* muvid.footage.edl.Transition(duration_s, curve='fade')

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

How this entry blends IN from its predecessor.

A small frozen record rather than a bare float, so `curve` (and anything
after it) is an additive field rather than another shape change on a wire
record.

The transition belongs to the entry it is *on* — an annotation of that entry’s
**entrance**. That is what keeps the EDL’s defining invariant intact: spans
stay one-per-song-span, so the thing you can read is still the thing that
renders. (The two rejected shapes both break it: silently widening a span
makes the EDL stop meaning what it says, and a synthetic third entry between
two real ones makes authoring one transition a three-entry edit — the class of
mistake muvid#35 was filed about — while doubling the wire record count of a
heavily-cut edit for a purely presentational reason.)

A transition on the FIRST entry is rejected, not ignored: there is no
predecessor to blend from, so it is a request that cannot be honoured, and
honouring nothing quietly is how a direction gets lost.

### muvid.footage.edl.UNPLACED *= 'unplaced'*

Two more `source` values, for records that are NEVER persisted. `UNPLACED` stands
for a clip (or a still) nobody has placed on the song — [`unplaced()`](#muvid.footage.edl.unplaced) — so that a
free cut ([`EdlEntry.source_in`](#muvid.footage.edl.EdlEntry.source_in)) can still find its clip’s duration through the
same table every other cut uses. `FREE` is what [`placed_as()`](#muvid.footage.edl.placed_as) derives for one
free cut: the placement the cut itself implies.

### muvid.footage.edl.UNVERIFIED_STRETCH *= 'unverified'*

Why a stretch of a cut is weak footage ([`weak_stretches()`](#muvid.footage.edl.weak_stretches)).

### muvid.footage.edl.UNVOUCHED_SELECTION *= 'unvouched_selection'*

A vouched clip DOES cover the span and the strategy cut to an unvouched one anyway —
so the loss is the SELECTOR’s, not the footage’s. The two are separate values because
they were measured to be separate events and they have different remedies: this one
says try another strategy or another selection config. `weighted` produces it
structurally — see `_absorb_neighbour()`, which repairs the repairable half.

### muvid.footage.edl.UNVOUCHED_STRETCH *= 'unvouched'*

Why a stretch of a cut is weak footage ([`weak_stretches()`](#muvid.footage.edl.weak_stretches)).

### *exception* muvid.footage.edl.UnreliableAlignmentError(unvouched)

Bases: [`ValueError`](https://docs.python.org/3/builtins/exceptions.html#ValueError)

An edit cuts to a clip whose OFFSET the aligner could not vouch for (muvid#59).

The defect this exists to make impossible: on a rigidly programmed, repetitive
track, a whole-clip cross-correlation surface has near-tied peaks spaced at
musical periods (measured on one real shoot: second-peak-to-first ratios of
0.993, 0.989, 0.987), so the estimator picks the argmax of a coin-flip and
reports the coefficient of whichever side it landed on. That number is *low*
but never looks like failure — and every stage after it (`derive_cuts`, the
score tracks, the assembled mp4) is built on the offset, so the failure
presented as a silently desynced video rather than as an error. Three clips
came back 83 s, 174 s and 83 s wrong, all with `overlaps=True`.

So an offset the aligner will not vouch for is a **refusal**, not a number: a
caller who renders anyway must say so with `allow_unreliable=True`, exactly
as an unpriceable shot must be passed with `--allow-unpriced` rather than
being read as free.

Note what this does NOT yet claim. The verdict is only as good as
[`vouches_for()`](#muvid.footage.edl.vouches_for), which falls back to the confidence coefficient wherever
`support` was never measured — which is every alignment today’s `mixing`
produces. That fallback would have caught two of muvid#59’s three wrong
offsets and missed the third. The refusal is the half that makes a bad
measurement stop being silent; the half that makes the measurement good is
the windowed consensus in reeleehq/mixing#30.

A refusal is NOT a removal: the clip keeps its record, its coverage and its
place in the project (see [`FootageAlignment`](#muvid.footage.edl.FootageAlignment)). What it loses is the
right to be cut to without the caller saying so.

#### alignments

The offending clips, in EDL order — so a caller can re-align exactly these.

### *class* muvid.footage.edl.WeakStretch(song_start, song_end, why, measure=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

A stretch of a synced cut showing footage whose sync is not trustworthy there
(muvid#20 clause b): `why` is [`UNVOUCHED_STRETCH`](#muvid.footage.edl.UNVOUCHED_STRETCH) (the aligner does not
vouch for the clip’s offset — `measure` names the number that failed, with its
threshold) or [`UNVERIFIED_STRETCH`](#muvid.footage.edl.UNVERIFIED_STRETCH) (the measured spans do not confirm the
placement there). Song-time seconds.

### muvid.footage.edl.blend_lead(t)

Seconds a transition reads BEFORE its own cut’s start (in that cut’s source).

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

### muvid.footage.edl.blend_reads(transition, next_transition, `*`, rate=1.0)

`(lead, trail)`: clip seconds a cut’s blends read before its in-point (its own
`transition`) and past its end (the FOLLOWING cut’s), at the cut’s `rate` — as
`_validate_transition()` scales them.

```pycon
>>> blend_reads(Transition(duration_s=1.0, curve="fade"), None, rate=2.0)
(1.0, 0.0)
```

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`float`](https://docs.python.org/3/builtins/functions.html#float), [`float`](https://docs.python.org/3/builtins/functions.html#float)]

### muvid.footage.edl.blend_trail(t)

Seconds a transition reads PAST the end of the PREVIOUS cut (in its source).

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

### muvid.footage.edl.clamp_in_point(bounds, asked)

`asked` moved into `bounds` ([`in_point_bounds()`](#muvid.footage.edl.in_point_bounds)), rounded to the clock
muvid keeps; `(used, None)` when it already fit, else `(used, {asked, used})`.

```pycon
>>> clamp_in_point((0.5, 7.5), 4.0)
(4.0, None)
>>> clamp_in_point((0.5, 7.5), 40.0)
(7.5, {'asked': 40.0, 'used': 7.5})
>>> clamp_in_point((0.5, 7.5), 0.0)
(0.5, {'asked': 0.0, 'used': 0.5})
```

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`float`](https://docs.python.org/3/builtins/functions.html#float), [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict) | [`None`](https://docs.python.org/3/builtins/constants.html#None)]

### muvid.footage.edl.clip_in_of(e, a)

Where cut `e` starts in its clip `a`’s own time — THE sign convention:
`song_to_clip(a, song_start) + slip` (`song_start - offset + slip` when no
drift is stored) — or, for a free cut, `source_in + slip`, the alignment playing
no part. UNCLAMPED (a caller checking containment must see a negative in-point);
[`derive_cuts()`](#muvid.footage.edl.derive_cuts) clamps for the renderer.

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

### muvid.footage.edl.clip_rate_of(e, a)

Seconds of clip `a` cut `e` plays per second of song — what it renders at.

A cut’s own `rate` is a nudge relative to staying in sync: `1.0` follows its
clip’s placement, which on a video whose clock drifts (`a.rate`, muvid#18) is not
quite real time. The two add: `rate + (a.rate - 1)`, so moving a cut’s start
([`with_start()`](#muvid.footage.edl.with_start)) keeps its footage map without reading the placement. A free cut
is cut to the music, not to the song’s clock: its own rate alone.

```pycon
>>> a = FootageAlignment("c", 0.0, 0.9, 300.0, (0.0, 300.0), rate=0.999)
>>> round(clip_rate_of(EdlEntry(0.0, 4.0, "c"), a), 6)
0.999
>>> clip_rate_of(EdlEntry(0.0, 4.0, "c", source_in=1.0), a)
1.0
```

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

### muvid.footage.edl.clip_time_at(e, a, t)

The moment of clip `a` cut `e` shows at song time `t` — the cut’s affine
map, `clip_in_of(e) + rate * (t - song_start)` (`rate`: [`clip_rate_of()`](#muvid.footage.edl.clip_rate_of)).

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

### muvid.footage.edl.clip_to_song(a, clip_t)

The song time at which clip `a`’s own time `clip_t` plays — the inverse of
[`song_to_clip()`](#muvid.footage.edl.song_to_clip), `offset_s + clip_t / rate`.

```pycon
>>> a = FootageAlignment("c", 10.0, 0.9, 300.0, (10.0, 310.0), rate=0.5)
>>> clip_to_song(a, 100.0)
210.0
```

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

### muvid.footage.edl.derive_cuts(edl, alignments, clip_paths)

Turn a *validated* EDL into render-ready cuts — the ONE place `clip_in` is derived.

Strategies emit only `{song_start, song_end, clip_id}`; the sign convention
`clip_in = song_start - offset + slip` lives in [`clip_in_of()`](#muvid.footage.edl.clip_in_of) (SSOT), so no
strategy can desync the cut.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`AssemblyCut`](#muvid.footage.edl.AssemblyCut)]

### muvid.footage.edl.exclude_unvouched(edl, alignments)

Set aside the spans of an AUTO edit whose only footage is unvouched (muvid#88).

The auto path’s recovery, and deliberately NOT a second gate. A strategy already
prefers a vouched clip wherever one covers the span (see
[`muvid.footage.strategy`](muvid.footage.strategy.html.md#module-muvid.footage.strategy)), so an unvouched entry surviving into its output means
exactly one thing: **nothing else covered that span**. This drops those entries, which
[`fill_gaps()`](#muvid.footage.edl.fill_gaps) then turns into explicit gap entries — the encoding muvid already
uses for “no footage here” — and returns them as [`ExcludedSpan`](#muvid.footage.edl.ExcludedSpan) records so the
loss is reported rather than silent.

Run it BEFORE [`fill_gaps()`](#muvid.footage.edl.fill_gaps) and pass the result through [`validate_edl()`](#muvid.footage.edl.validate_edl) as
usual. It is a transform, not a verdict: it re-decides nothing about trust (it reads
`FootageAlignment.reliable`, which [`vouches_for()`](#muvid.footage.edl.vouches_for) set) and it refuses nothing —
[`validate_edl()`](#muvid.footage.edl.validate_edl) remains the ONE gate.

**It declines to empty the edit, and that is what keeps the refusal alive.** If every
footage entry would be excluded, the original list is returned unchanged with an empty
excluded list, so [`validate_edl()`](#muvid.footage.edl.validate_edl) sees an edit that still cuts to unvouched clips
and raises [`UnreliableAlignmentError`](#muvid.footage.edl.UnreliableAlignmentError) exactly as before. A shoot where nothing
is trustworthy must not come back as a black video reported as success — that is the
plausible-artifact failure muvid#59 is about, one level up. A *smaller* edit is a
recovery; an *empty* one is the same wrong answer wearing a coverage report.

**A gap is the last resort, not the first.** Before dropping an entry it is offered
to its neighbours: if the cut on either side is a vouched clip that ALREADY covers the
span, the span is absorbed into that cut instead. That case is not hypothetical and it
is not the aligner’s fault — `weighted`’s DP produces it structurally. Its
transition window is capped at `max_seg_s` (4x `l_max`, a performance bound) and
consecutive segments must be different clips, so a single vouched take longer than the
cap CANNOT be one segment and the optimizer is forced to cut away and back. Measured
on a 60 s song under the DEFAULT config, a 2 s opener plus one 58 s vouched clip
yields `[(0,2,O), (2,34,V), (34,36,BAD), (36,60,V)]` — and gapping that 2 s would
punch an avoidable black hole through the middle of a continuous take, blamed on an
alignment that had nothing to do with it. A caller-raised `l_max_overrun_penalty`
does the same thing at every `l_max` boundary. Absorbing loses nothing: the frames
come from a clip the aligner vouches for, which the caller’s own edit already used on
both sides, and `validate_edl` re-checks containment afterwards either way.

Absorption is refused into a cut whose meaning depends on its length or on the
boundary it starts at — one carrying a `transition`, a `crop_end` pan or a
`look` — and across a following `transition`, since the blend’s other side would
change clip underneath it. Strategies emit none of those, so the auto path always
absorbs; a hand-written EDL degrades to the gap rather than to a silently restretched
pan.

Returns `(entries, excluded)`.

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`EdlEntry`](#muvid.footage.edl.EdlEntry)], [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`ExcludedSpan`](#muvid.footage.edl.ExcludedSpan)]]

### muvid.footage.edl.fill_gaps(entries, song_duration, `*`, start=0.0)

Make an edit span the WHOLE song by inserting explicit gap entries.

`start` (default 0) and `song_duration` bound the span being filled: an edit
that covers only PART of the song (a named edit’s `span`) fills `[start,
song_duration]` with `song_duration` passed as the span’s END, and an entry
outside that span is refused like one outside the song.

Three holes become gap entries (muvid#21 items 1+2, one mechanism): the head
(`[0, first.song_start]` — without this, footage starting at t=5 s silently loses
the intro), interior holes between consecutive entries, and the tail
(`[last.song_end, song_duration]`). Entries are sorted by start; overlap and
containment stay [`validate_edl()`](#muvid.footage.edl.validate_edl)’s business — call this BEFORE it, never after.

An empty selection stays empty (an all-black video is not a first cut worth
rendering silently — the caller decides what “no usable footage” means).

**A transition blends in from whatever precedes it on the timeline, which after
this function may be an inserted gap** — i.e. a fade from black. That is a
consequence worth stating rather than a bug to guard: a transition annotates its
entry’s ENTRANCE, and the entrance is wherever the entry actually starts once the
edit spans the whole song. So a transition on the caller’s first entry is
REJECTED when footage starts at t=0 (nothing precedes it) and becomes a fade-in
from black when it does not (the head gap precedes it). Both follow from the same
rule; the tests pin both so the coherence stays deliberate.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`EdlEntry`](#muvid.footage.edl.EdlEntry)]

### muvid.footage.edl.fit_to_song_end(entries, song_duration, `*`, tolerance_s=0.05)

`entries` with every end that overruns `song_duration` by at most
`tolerance_s` snapped back to it (muvid#388).

An entry left with no length by the snap (it lay wholly in the band past the
song’s end, where there is no song to cut to) is dropped. Anything else is
returned as it was, in order: an entry further out is [`validate_edl()`](#muvid.footage.edl.validate_edl)’s and
[`fill_gaps()`](#muvid.footage.edl.fill_gaps)’s to refuse, by name. Both of them call this first, so a stored
edit and a fresh one are read the same way against the song as it measures now.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`EdlEntry`](#muvid.footage.edl.EdlEntry)]

### muvid.footage.edl.free_length(a)

How much of clip `a` a FREE cut may read: its picture’s own length where that
is recorded, else the placement’s `duration_s`. A free cut reads the picture alone
(`-an`), so the audio-measured length is the wrong bound for it (muvid#322) — and
the ONE rule the gate ([`placed_as()`](#muvid.footage.edl.placed_as)), the planner and the in-point swap share.

```pycon
>>> free_length(unplaced('c1', 10.0))
10.0
>>> free_length(replace(unplaced('c1', 10.0), picture_s=6.0))
6.0
```

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

### muvid.footage.edl.in_point_bounds(cut, `*`, clip_duration_s, next_transition=None, edge_s=0.0)

The legal `source_in` values `(lo, hi)` for free cut `cut` in a clip of
`clip_duration_s` seconds — THE owner of that arithmetic (muvid#192), so every
writer that picks an in-point asks the question `_validate_transition()` and
the containment check enforce.

Read from `cut`: its span, which reads `span * rate` of the clip; its own
`transition`, which reads [`blend_lead()`](#muvid.footage.edl.blend_lead) before the in-point; its `slip_s`,
which the gate adds to `source_in` ([`clip_in_of()`](#muvid.footage.edl.clip_in_of)). `next_transition` is
the FOLLOWING cut’s blend, which reads [`blend_trail()`](#muvid.footage.edl.blend_trail) past this cut’s end in
this clip. Both blends scale by this cut’s rate, as the gate scales them.

`edge_s` keeps a margin from each end of the clip (a thumb on the button,
[`EDGE_S`](#muvid.footage.edl.EDGE_S)) when there is room for it, and gives it up symmetrically when there
is not: the margin is a preference, the gate’s bounds are not. `None` when the
clip cannot hold the span and both blends at all.

```pycon
>>> t = Transition(duration_s=1.0, curve="fade")
>>> cut = EdlEntry(10.0, 12.0, "c", transition=t)
>>> in_point_bounds(cut, clip_duration_s=10.0, next_transition=t)
(0.5, 7.5)
>>> in_point_bounds(cut, clip_duration_s=10.0, edge_s=0.25)
(0.75, 7.75)
>>> in_point_bounds(cut, clip_duration_s=3.25, next_transition=t, edge_s=0.25)
(0.625, 0.625)
>>> in_point_bounds(replace(cut, slip_s=-0.25), clip_duration_s=10.0, next_transition=t)
(0.75, 7.75)
>>> in_point_bounds(cut, clip_duration_s=2.9, next_transition=t) is None
True
```

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`float`](https://docs.python.org/3/builtins/functions.html#float), [`float`](https://docs.python.org/3/builtins/functions.html#float)] | [`None`](https://docs.python.org/3/builtins/constants.html#None)

### muvid.footage.edl.judge_song_match(song_match)

The verdict of [`song_opinion()`](#muvid.footage.edl.song_opinion), or `None` when there is no record.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`None`](https://docs.python.org/3/builtins/constants.html#None)

### muvid.footage.edl.longest_span(clip_duration_s, `*`, rate=1.0, transition=None, next_transition=None, edge_s=0.0)

The longest span (song seconds) a free cut can take from a clip of
`clip_duration_s` seconds with these blends and `edge_s` kept at BOTH ends — the
question “can this clip hold this piece” asked in [`in_point_bounds()`](#muvid.footage.edl.in_point_bounds)’ own terms
(muvid#203), so a planner deciding to split a piece and the in-point it then picks
cannot disagree. `0.0` when nothing fits. Slip is left out: it moves where a cut
reads, not how much it can read, and no planner sets it.

```pycon
>>> t = Transition(duration_s=1.0, curve="fade")
>>> longest_span(10.0, transition=t, next_transition=t, edge_s=0.25)
8.5
>>> cut = EdlEntry(0.0, 8.5, "c", transition=t)
>>> in_point_bounds(cut, clip_duration_s=10.0, next_transition=t, edge_s=0.25)
(0.75, 0.75)
```

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

### muvid.footage.edl.look_may_resize(look)

Whether `look` can end at a frame size other than the one it is handed.

`crop` and `zoompan` always may (an expression crop, `zoompan`’s hd720
default); `scale` / `pad` only when they declare a size — a colour-matrix
`scale` (`looks`’ RGB wrapper) or a bare `pad` keeps the frame. The assembler
conforms such a look’s output back to the canvas (muvid#244), so this errs towards
True: a conform on a frame already at canvas size passes it through unchanged.

```pycon
>>> look_may_resize("eq=gamma=1.1,scale=in_color_matrix=bt709:out_color_matrix=bt709")
False
>>> look_may_resize("scale=7680:4320")
True
>>> look_may_resize("crop=w='iw*0.9':h=ih")
True
```

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

### muvid.footage.edl.looks_effects_offered()

The `looks` effects a look can reach through this gate, sorted.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### muvid.footage.edl.offset_at(a, clip_t)

`song - clip` at clip time `clip_t`: `offset_s` everywhere for a clip
with no drift, moving along a drifting one.

```pycon
>>> a = FootageAlignment("c", 10.0, 0.9, 300.0, (10.0, 310.0))
>>> offset_at(a, 100.0), offset_at(replace(a, rate=0.5), 100.0)
(10.0, 110.0)
```

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

### muvid.footage.edl.only_weak_footage(e, a, alternatives)

The [`weak_stretches()`](#muvid.footage.edl.weak_stretches) of cut `e` that no OTHER clip among
`alternatives` could have shown in trustworthy sync ([`trusted_cover()`](#muvid.footage.edl.trusted_cover),
unioned — two cameras can cover one stretch between them): the cut is there only
because nothing better covers that part of the song (muvid#20 clause b). Pass the
synced clips as `alternatives`; a clip cut to the music claims no sync to offer.

```pycon
>>> weak = FootageAlignment("A", 0.0, 0.9, 40.0, (0.0, 40.0), support=0.3, margin=0.1,
...                         reliable=False)
>>> b = FootageAlignment("B", 0.0, 0.9, 20.0, (0.0, 20.0), support=0.9, margin=0.5)
>>> c = FootageAlignment("C", 20.0, 0.9, 20.0, (20.0, 40.0), support=0.9, margin=0.5)
>>> only_weak_footage(EdlEntry(0.0, 40.0, "A"), weak, [b, c])  # B and C cover it
[]
>>> [(w.song_start, w.song_end) for w in only_weak_footage(EdlEntry(0.0, 40.0, "A"), weak, [b])]
[(20.0, 40.0)]
```

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`WeakStretch`](#muvid.footage.edl.WeakStretch)]

### muvid.footage.edl.placed_as(e, a)

The placement cut `e` reads its clip `a` through — THE free-cut rule.

An anchored cut reads the clip’s own alignment, unchanged. A free cut reads the
placement it implies itself — offset `song_start - source_in` — which it vouches
for by construction (it claims no sync with the song), so every containment and
blend check below applies to it with no second code path, and the trust gate has
nothing to refuse.

```pycon
>>> a = unplaced('c1', 10.0)
>>> e = EdlEntry(song_start=30.0, song_end=34.0, clip_id='c1', source_in=2.0)
>>> p = placed_as(e, a)
>>> p.offset_s, p.reliable, p.source, p.duration_s
(28.0, True, 'free', 10.0)
```

A clip whose picture is shorter than its audio bounds a free cut by the picture:

```pycon
>>> placed_as(e, replace(a, picture_s=6.0)).duration_s
6.0
>>> clip_in_of(e, a)
2.0
```

* **Return type:**
  [`FootageAlignment`](#muvid.footage.edl.FootageAlignment)

### muvid.footage.edl.selection_unverified_stretches(a)

The unverified stretches SELECTION acts on (muvid#16 slice 2, muvid#241): those
at least [`SELECTION_MIN_UNVERIFIED_S`](#muvid.footage.edl.SELECTION_MIN_UNVERIFIED_S) long — a shorter one is below what the
measurement resolves, and preferring away from it cut a 0.6 s flash into a confirmed
take — and none on a DECLARED offset, which a person vouched for, usually because the
windows land on an alias there (muvid#59). The report (`measure_spans`) still lists
every stretch.

```pycon
>>> a = FootageAlignment("c", 0.0, 0.9, 78.0, (0.0, 78.0),
...     spans=(MeasuredSpan(0.0, 60.0, 0.0, 0.8),))
>>> selection_unverified_stretches(a)  # the 18 s end that stopped matching
[(60.0, 78.0)]
```

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`float`](https://docs.python.org/3/builtins/functions.html#float), [`float`](https://docs.python.org/3/builtins/functions.html#float)]]

### muvid.footage.edl.song_opinion(song_match)

`(verdict, reason)` that `song_match` reaches under [`SONG_THRESHOLDS`](#muvid.footage.edl.SONG_THRESHOLDS)
(`"contains"` / `"absent"` / `"undecided"`, and the evidence in words), or
`None` when there is no record. `mixing` is imported only when there IS one,
so a record without one stays numpy-free.

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)] | [`None`](https://docs.python.org/3/builtins/constants.html#None)

### muvid.footage.edl.song_to_clip(a, song_t)

Where in clip `a` the song time `song_t` is — THE map from song time to the
clip’s own time, `(song_t - offset_s) * rate` (muvid#18). With no drift stored
(`rate == 1`) it is exactly `song_t - offset_s`. Unclamped.

```pycon
>>> a = FootageAlignment("c", 10.0, 0.9, 300.0, (10.0, 310.0))
>>> song_to_clip(a, 110.0)
100.0
>>> song_to_clip(replace(a, rate=0.999), 110.0)
99.9
```

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

### muvid.footage.edl.still_in_point(cut)

Where a free cut on a STILL starts: the lowest `source_in` the gate accepts —
the blend’s lead — the same rule as a video’s in-point minus the edge margin a still
does not need (it has no thumb on the button). muvid#203.

```pycon
>>> still_in_point(EdlEntry(0.0, 2.0, "p", transition=Transition(1.0, "fade")))
0.5
```

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

### muvid.footage.edl.synced_length(a)

How much of clip `a` a SYNCED cut may read: no more than the audio the aligner
measured and no more than the picture (a cut reads only the picture, `-an`, so
past its last frame it would freeze, muvid#344). [`free_length()`](#muvid.footage.edl.free_length) is the free
cut’s: the picture alone.

```pycon
>>> synced_length(replace(unplaced('c1', 10.0), picture_s=6.0))
6.0
>>> synced_length(replace(unplaced('c1', 10.0), picture_s=12.0))
10.0
```

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

### muvid.footage.edl.synced_song_span(a)

The song times a SYNCED cut on clip `a` may cover: the first and last moment of
[`synced_length()`](#muvid.footage.edl.synced_length) mapped onto the song through its placement
([`clip_to_song()`](#muvid.footage.edl.clip_to_song), so a drifting clock is followed), unclamped.

```pycon
>>> synced_song_span(replace(unplaced('c1', 10.0), offset_s=5.0))
(5.0, 15.0)
```

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`float`](https://docs.python.org/3/builtins/functions.html#float), [`float`](https://docs.python.org/3/builtins/functions.html#float)]

### muvid.footage.edl.trusted_cover(a)

The song-time stretches clip `a` could show in TRUSTWORTHY sync: its placement
minus its unverified stretches, and nothing at all when the aligner does not vouch
for it or it does not overlap the song.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`float`](https://docs.python.org/3/builtins/functions.html#float), [`float`](https://docs.python.org/3/builtins/functions.html#float)]]

### muvid.footage.edl.unplaced(clip_id, duration_s)

The record of a clip with no place on the song: usable by free cuts only.

Not vouched (an anchored cut to it is refused exactly like a cut to a clip the
aligner could not place), never overlapping, never persisted.

```pycon
>>> a = unplaced('c1', 12.0)
>>> a.reliable, a.overlaps, a.source
(False, False, 'unplaced')
```

* **Return type:**
  [`FootageAlignment`](#muvid.footage.edl.FootageAlignment)

### muvid.footage.edl.unverified_in_cut(e, a)

The song-time stretches of cut `e` that show its clip `a` where
[`selection_unverified_stretches()`](#muvid.footage.edl.selection_unverified_stretches) says the clip does not match the song
(muvid#241). Read in the clip’s own time through [`clip_in_of()`](#muvid.footage.edl.clip_in_of), so a slipped or
retimed cut is judged by what it shows; `[]` for a gap and for a free cut (cut to
the music, it claims no sync for the stretch to contradict).

```pycon
>>> a = FootageAlignment("A", 0.0, 0.9, 40.0, (0.0, 40.0),
...     spans=(MeasuredSpan(0.0, 15.0, 0.0, 0.8),))
>>> unverified_in_cut(EdlEntry(0.0, 40.0, "A"), a)
[(15.0, 40.0)]
>>> unverified_in_cut(EdlEntry(0.0, 10.0, "A", slip_s=10.0), a)  # shows clip 10-20
[(5.0, 10.0)]
```

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`float`](https://docs.python.org/3/builtins/functions.html#float), [`float`](https://docs.python.org/3/builtins/functions.html#float)]]

### muvid.footage.edl.unverified_song_stretches(a, `*`, tolerance_s=0.25)

[`unverified_stretches()`](#muvid.footage.edl.unverified_stretches) on the SONG timeline (`song = clip + offset_s`):
where this clip’s placement shows footage its measured spans do not confirm
(muvid#16 slice 2). `[]` when spans were not measured — no measurement is not
evidence against the placement.

```pycon
>>> a = FootageAlignment("c", 10.0, 0.9, 78.0, (10.0, 88.0),
...     spans=(MeasuredSpan(0.0, 60.0, 10.0, 0.8),))
>>> unverified_song_stretches(a)
[(70.0, 88.0)]
```

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`float`](https://docs.python.org/3/builtins/functions.html#float), [`float`](https://docs.python.org/3/builtins/functions.html#float)]]

### muvid.footage.edl.unverified_stretches(a, `*`, tolerance_s=0.25)

The clip-time stretches of `a`’s placement on the song that no measured span
confirms AT `a.offset_s` (muvid#16 slice 1): the part of the clip the single
offset says is in sync and the window-by-window measurement could not verify there
— the last 18 s of a 78 s clip that stopped matching, a dropout, another take.

`None` when spans were not measured; `[]` when every placed second is confirmed.
Edges inherit the spans’ resolution (about the analysis window).

```pycon
>>> a = FootageAlignment("c", 0.0, 0.9, 78.0, (0.0, 78.0),
...     spans=(MeasuredSpan(0.0, 60.0, 0.01, 0.8),))
>>> unverified_stretches(a)
[(60.0, 78.0)]
```

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`float`](https://docs.python.org/3/builtins/functions.html#float), [`float`](https://docs.python.org/3/builtins/functions.html#float)]] | [`None`](https://docs.python.org/3/builtins/constants.html#None)

### muvid.footage.edl.validate_edl(edl, alignments, song_duration, `*`, canvas=(1920, 1920), allow_unreliable=False)

Validate an EDL (from a strategy OR a caller) — the ONE gate before any cutting.

Enforces, raising `ValueError` with a specific message otherwise:

- non-empty; every non-gap `clip_id` is a known alignment;
- each span is positive and lies within `[0, song_duration]` — an end at most
  [`SONG_END_TOLERANCE_S`](#muvid.footage.edl.SONG_END_TOLERANCE_S) past it is first snapped to it
  > ([`fit_to_song_end()`](#muvid.footage.edl.fit_to_song_end), muvid#388), so the RETURNED entries can end earlier
  > than the ones passed in;
- spans are in ascending order and **non-overlapping**;
- spans are **contiguous** (gapless) — a hole must be an explicit gap entry
  (`clip_id` empty/null, rendered as fill), which [`fill_gaps()`](#muvid.footage.edl.fill_gaps) inserts; an
  *implicit* hole is still an error, so nothing goes missing silently;
- each non-gap span lies within its clip’s aligned coverage, AND the derived
  `clip_in = song_start - offset` satisfies `0 <= clip_in` and
  `clip_in + span_duration <= clip_duration` (the clip actually contains that span);
- a `look` (the `looks` seam) names only filters in [`LOOK_FILTERS`](#muvid.footage.edl.LOOK_FILTERS),
  is ONE lexically-closed linear filter chain, names no container input, is
  not on a gap, sets only options `_LOOK_GEOMETRY_FILTERS` classifies on
  the four filters that can change the output frame, and asks for a frame no
  more than [`MAX_LOOK_SCALE`](#muvid.footage.edl.MAX_LOOK_SCALE) times `canvas` — see
  `_validate_look()`, which is the trust boundary for a caller-supplied
  > filter string;
- `look_time_varying` is a boolean, and is not set on an entry with no
  `look` (a declaration about a look that is not there is a request that
  cannot be honoured);
- every non-gap entry cuts to a clip whose alignment the aligner VOUCHES for
  (`FootageAlignment.reliable`), unless `allow_unreliable=True` — see
  [`UnreliableAlignmentError`](#muvid.footage.edl.UnreliableAlignmentError). This is a trust check rather than a
  > structural one, so it runs LAST: an EDL that does not even parse should be
  > reported as the malformed EDL it is, not blamed on the footage;
- a [`Transition`](#muvid.footage.edl.Transition) is on an entry that HAS a predecessor, names a known curve,
  is at least [`MIN_TRANSITION_S`](#muvid.footage.edl.MIN_TRANSITION_S) long, fits in song time counting BOTH
  transitions an entry can carry, and fits in each side’s aligned coverage — see
  `_validate_transition()`.

`canvas` is the DELIVERY canvas the assembler will render onto — the only
thing a look’s output frame can honestly be bounded against, since the look is
spliced after the assembler’s own `scale`/`pad` onto it. Every muvid path
passes the real one; [`DFLT_LOOK_CANVAS`](#muvid.footage.edl.DFLT_LOOK_CANVAS) covers a direct caller and is
the loosest bound rather than an absent one.

Returns the normalized list of [`EdlEntry`](#muvid.footage.edl.EdlEntry).

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`EdlEntry`](#muvid.footage.edl.EdlEntry)]

### muvid.footage.edl.vouches_for(`*`, confidence, support, margin=None, window_s=None, song_verdict=None, derived=False)

Does the aligner vouch for this offset? The ONE place that verdict is reached.

**A fresh offset nobody could vote on is never vouched for** (muvid#91): when
`support is None` the clip was too short to hold a vote, the coefficient cannot
tell a correct offset from noise there (measured: worst correct 0.129, worst noise
0.139, wrong offsets scoring higher than correct ones), so the answer is False and
the caller’s escape is `allow_unreliable=True`. A record read back from disk
that predates the vote fields (`derived=True`, `FootageAlignment.from_dict()`)
keeps the coefficient fallback, so existing projects are not locked out of their
own renders (muvid#87).

Lives here, beside the record it judges and the gate that enforces it, rather than
with the aligner: `FootageAlignment.from_dict()` has to reach it to derive a
verdict for a record written before the field existed, and a module that owns a
dataclass should not need its own consumer to interpret one.

`support` (how much of the clip agrees) decides when the aligner measured it,
because it is the only one of the two numbers that can tell a clear winner from a
coin flip — see [`FootageAlignment.support`](#muvid.footage.edl.FootageAlignment.support).

\*\*When support is absent, this falls back to `confidence`, and that fallback is
known to be inadequate.\*\* It is the same instrument muvid#59 was filed about: on
that shoot it would have refused two of the three wrong offsets and passed the
third, which was 83 s out. So this is not “unknown forces approval” — an unmeasured
support is judged by the weaker test rather than refused outright.

The estimator fits its window to the clip and grades each window’s evidence, so a
vote is held and is READABLE for almost everything — `support is None` now only
for a clip too short to hold two windows at the 3 s floor (measured: 4 s yes, 6 s
no). The support is used **at whatever window it was measured at**, which is a
deliberate reversal: an earlier revision of this function refused to read a support
from a fitted window, on the reasoning that an argmax headcount over few short
windows is a weaker statistic than the same fraction at 20 s. That was true of the
ungraded tally and is now actively wrong — see the note above
[`MIN_SUPPORT`](#muvid.footage.edl.MIN_SUPPORT). Measured on six pure-noise clips at a fitted 6.67 s window,
the window guard vouches for FOUR of them by routing to the coefficient, while
reading the graded support refuses all six.

**Where it still falls back to the coefficient, it is guessing, and the
measurements say so plainly.** On heavily degraded cross-device clips of the
muvid#59 master, the worst CORRECT alignment scored 0.129 while the worst pure-noise
clip scored 0.139 — the distributions overlap, so no threshold admits the correct
ones and refuses the noise. Worse, the wrong offsets scored 0.183-0.252, *higher*
than the correct ones. The real material agrees: of the three 10 s excerpts, the
WRONG one carried the highest coefficient of the three (0.834 against 0.566 and
0.621).

So [`MIN_CONFIDENCE`](#muvid.footage.edl.MIN_CONFIDENCE) was deliberately NOT re-tuned. There is no value to tune it
to: raising it past the noise floor refuses correct footage, and a number chosen to
make a noise-floor test pass would hide that behind a green run. That fallback is now
reached only by a clip too short to vote at all, which is the narrowest it has been.

**Two numbers, asking different questions, and BOTH are required.**
[`MIN_SUPPORT`](#muvid.footage.edl.MIN_SUPPORT) asks whether enough of the clip’s evidence reached this offset;
[`MIN_MARGIN`](#muvid.footage.edl.MIN_MARGIN) asks whether that evidence prefers this offset over every other
one it considered. Neither subsumes the other, and the measurement that proves it is
in [`MIN_SUPPORT`](#muvid.footage.edl.MIN_SUPPORT)’s note: margin alone scores 24/24 on real material where the
support threshold scores 18/24, and then vouches for a bar-multiple REPEAT that the
support threshold refuses. Aliases and noise fail differently; margin catches noise
and only some aliases.

So this is a strict tightening of what muvid 0.0.53 shipped — it can only refuse
more, never less.

**What muvid#91 becomes.** Since the estimator fits its window down to a 3 s floor,
the regime with no vote at all is now exactly clips shorter than
`window_floor + hop` — measured, **4.5 s**: 4.4 s gives `support is None` and
4.5 s is the first with a number. Those still fall back to the coefficient, which
produces an inversion worth naming: a 4.4 s clip is VOUCHED while a 4.5 s one is
refused, because falling off the bottom of the vote hands the decision to the weaker
instrument. That is not defensible on its own terms, and it is left alone HERE only
because changing it means separating a fresh verdict from a DERIVED one — a record
predating these fields also has `support is None`, and refusing those would
re-break what muvid#87 fixed. muvid#91 is now that specific decision, over a band too
short to be usable music-video footage, rather than the open question about a third
of a shoot that it started as.

* **Parameters:**
  * **confidence** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – The estimator’s correlation coefficient at the chosen lag.
  * **support** ([`float`](https://docs.python.org/3/builtins/functions.html#float) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – Graded fraction of window evidence reaching the offset, or `None`
    when no vote could be held.
  * **margin** ([`float`](https://docs.python.org/3/builtins/functions.html#float) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – That tally minus the tally at the best offset outside the tolerance.
    `None` on exactly the same quorum as `support`. Required to vouch when a
    vote WAS held: an aligner reporting support without it has not answered the
    separating question, and unknown does not vouch. The `mixing>=0.0.51` floor
    guarantees both, and `tests/test_ci_extras_canary.py` asserts the
    capability so a mis-resolved floor fails loudly rather than quietly refusing
    every clip.
  * **window_s** ([`float`](https://docs.python.org/3/builtins/functions.html#float) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – The window support was measured at. Recorded and reported as a
    diagnostic; it does **not** enter the verdict, for the reason above.
  * **song_verdict** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – An INDEPENDENT second opinion (muvid#251): whether the clip’s
    audio contains the song at all, from landmark hashes rather than
    correlation (`mixing.audio.fingerprint`, judged under
    [`SONG_THRESHOLDS`](#muvid.footage.edl.SONG_THRESHOLDS)). It can only REFUSE: `"absent"` refuses an
    offset the vote vouched for, and `"contains"`, `"undecided"` and
    `None` (not measured) change nothing. Whether a “contains” may also
    rescue an offset the vote refuses is the user’s decision (muvid#330).
* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)
* **Returns:**
  True when the offset may be cut to without the caller opting in.

### muvid.footage.edl.weak_stretches(e, a)

Where synced cut `e` shows its clip `a` with sync nobody can vouch for: the
whole cut when `a` is not [`reliable`](#muvid.footage.edl.FootageAlignment.reliable), else its unverified
stretches ([`unverified_in_cut()`](#muvid.footage.edl.unverified_in_cut)) longer than `_weak_floor()`. `[]` for a
gap and a free cut (cut to the music, it claims no sync).

```pycon
>>> a = FootageAlignment("A", 0.0, 0.9, 40.0, (0.0, 40.0), support=0.8, margin=-0.1,
...                      reliable=False)
>>> [(w.why, w.measure) for w in weak_stretches(EdlEntry(0.0, 40.0, "A"), a)]
[('unvouched', {'margin': -0.1, 'threshold': 0.0})]
```

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`WeakStretch`](#muvid.footage.edl.WeakStretch)]

### muvid.footage.edl.with_pictures(aligns, clips)

`aligns` with each video’s recorded PICTURE length (`picture_s`, from its
manifest row’s `picture_duration`) — what a free cut is bounded by (muvid#322).
A clip with none recorded is returned unchanged.

```pycon
>>> a = unplaced('c1', 10.0)
>>> with_pictures([a], [{'clip_id': 'c1', 'picture_duration': 6.0}])[0].picture_s
6.0
>>> with_pictures([a], [{'clip_id': 'c1'}])[0].picture_s is None
True
```

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`FootageAlignment`](#muvid.footage.edl.FootageAlignment)]

### muvid.footage.edl.with_start(e, start, `*`, bounded=True)

`e` starting at song time `start` and showing, at every moment it still
covers, exactly the footage it showed before — its map from song time to clip
time kept. At speed 1 that is only the new start (the slip carries over); at any
other speed the slip absorbs `(rate - 1) * (start - song_start)`. Raises when
that would take the slip past [`SLIP_MAX_S`](#muvid.footage.edl.SLIP_MAX_S) — unless `bounded=False`, for a
render-time window that is never stored.

* **Return type:**
  [`EdlEntry`](#muvid.footage.edl.EdlEntry)
