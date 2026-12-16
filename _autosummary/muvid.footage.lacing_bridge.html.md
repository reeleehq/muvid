# muvid.footage.lacing_bridge

muvid project → lacing standoff records, and the DECISION tier back to an EDL.

The multichannel editor (reeleehq/reelee-web#203) renders three record kinds that
until now existed only as prose in the design docs (muvid#31): `clip-alignment/v1`
(where each clip sits on the song), `clip-score-track/v1` (one (clip, metric) curve on
the shared song-time grid), and `music-video-edl/v1` (the DECISION lane — one entry
per cut, gaps included). This module is the bridge, both directions:

- [`build_document()`](#muvid.footage.lacing_bridge.build_document) (and [`editor_document()`](#muvid.footage.lacing_bridge.editor_document), the in-process entry point
  whose orchestration is the service’s) — a muvid project as `{tiers, annotations}`,
  everything in
  SONG TIME on one shared axis, referenced to the song’s content hash (`MediaRef`), so
  any lacing-native surface (lacing-ui’s multitrack Timeline first) renders it without
  knowing muvid exists.
- [`edl_from_annotations()`](#muvid.footage.lacing_bridge.edl_from_annotations) — the timeline-to-EDL half: a DECISION tier, after human
  edits, exports verbatim as `assemble_music_video(edl=...)` input.

Times quantize to lacing’s rational grid at `TIME_RATE` (μs): far finer than
`validate_edl`’s 1 ms tolerance and the frame grid, so annotate → edit → export →
render reproduces the same cuts.

Score arrays are inlined (a 205 s song at the current hop is ~2k floats per metric);
they move behind a ContentRef when they outgrow JSON — a body-schema major bump.

### Module Attributes

| [`TIME_RATE`](#muvid.footage.lacing_bridge.TIME_RATE)             | microseconds.                                                                                                                           |
|------------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------|
| [`CLIP_ALIGNMENT_SCHEMA`](#muvid.footage.lacing_bridge.CLIP_ALIGNMENT_SCHEMA) | Body-schema URIs this bridge emits (single source of truth for the names).                                                              |
| [`MUSIC_BEAT_SCHEMA`](#muvid.footage.lacing_bridge.MUSIC_BEAT_SCHEMA)     | `{"is_downbeat", "accent", "source"[, "declared"]}` on a zero-length interval at the beat's time.                                       |
| [`DECISION_TIER`](#muvid.footage.lacing_bridge.DECISION_TIER)         | Tier names.                                                                                                                             |
| [`BEAT_TIER`](#muvid.footage.lacing_bridge.BEAT_TIER)             | Every beat of the song, and the top-`ACCENT_KEEP` view of them (the beats an edit is checked against: "is this cut on the tabla hit?"). |
| [`ACCENT_KEEP`](#muvid.footage.lacing_bridge.ACCENT_KEEP)           | The fraction of beats the accent view keeps (`Analysis.ranked_beats`).                                                                  |

### Functions

| [`alignment_annotations`](#muvid.footage.lacing_bridge.alignment_annotations)(aligns, \*, ...[, ...])      | One `clip-alignment/v1` per clip, spanning the clip's coverage of the song.                                                                                                             |
|-----------------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`beat_annotations`](#muvid.footage.lacing_bridge.beat_annotations)(analysis, \*, song_asset_id, ...) | The song's beats as `music-beat/v1` points: one per beat on [`BEAT_TIER`](#muvid.footage.lacing_bridge.BEAT_TIER), and the `accent_keep` strongest of them again on `ACCENT_TIER`. |
| [`build_document`](#muvid.footage.lacing_bridge.build_document)(\*, project_id, song_asset_id, ...) | The lacing-native document from what the service already decided — pure, no project access, no selection.                                                                               |
| [`editor_document`](#muvid.footage.lacing_bridge.editor_document)(proj, \*[, attributed_to, ...])    | The whole project as one lacing-native document for a multitrack editor.                                                                                                                |
| [`edl_annotations`](#muvid.footage.lacing_bridge.edl_annotations)(entries, \*, song_asset_id, ...)   | The DECISION lane: one `music-video-edl/v1` per EDL entry, gaps included.                                                                                                               |
| [`edl_from_annotations`](#muvid.footage.lacing_bridge.edl_from_annotations)(annotations, \*[, ...])       | DECISION-tier annotations → the `edl=` argument, verbatim.                                                                                                                              |
| [`score_track_annotations`](#muvid.footage.lacing_bridge.score_track_annotations)(tensor, \*, ...)           | One `clip-score-track/v1` per (clip, metric): the whole curve as one record.                                                                                                            |

### muvid.footage.lacing_bridge.ACCENT_KEEP *= 0.25*

The fraction of beats the accent view keeps (`Analysis.ranked_beats`).

### muvid.footage.lacing_bridge.BEAT_TIER *= 'BEATS'*

Every beat of the song, and the top-`ACCENT_KEEP` view of them (the beats an edit
is checked against: “is this cut on the tabla hit?”).

### muvid.footage.lacing_bridge.CLIP_ALIGNMENT_SCHEMA *= 'annot://schema/clip-alignment/v1'*

Body-schema URIs this bridge emits (single source of truth for the names).

### muvid.footage.lacing_bridge.DECISION_TIER *= 'DECISION'*

Tier names. Clip lanes are per-clip (`clip:<id>`); these are the shared ones.

### muvid.footage.lacing_bridge.MUSIC_BEAT_SCHEMA *= 'annot://schema/music-beat/v1'*

`{"is_downbeat", "accent", "source"[, "declared"]}`
on a zero-length interval at the beat’s time. muvid-owned for now, like the three
above (a bare string, nothing validates it); lacing can adopt it as a body when a
second music tool needs it, which is why it is named for music and not for muvid.

* **Type:**
  One beat of the song (muvid#377)

### muvid.footage.lacing_bridge.TIME_RATE *= 1000000*

microseconds.

* **Type:**
  Rational-time rate for all bridge annotations

### muvid.footage.lacing_bridge.alignment_annotations(aligns, `*`, song_asset_id, attributed_to, stills=(), roles=None)

One `clip-alignment/v1` per clip, spanning the clip’s coverage of the song.

`stills` names the clips that are photos: a photo has no place on the song (its
record sits at 0, the same zero-length interval an unplaced clip gets), so the body
says `"still": true`. `roles` maps a clip to the `"role"` its body carries;
the caller names only the clips whose role is worth saying (the service: those cut
to the music), so the bridge owns no role vocabulary. Both keys are omitted when
absent, which keeps a synced clip’s body exactly the shape it always had (muvid#138).

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)

### muvid.footage.lacing_bridge.beat_annotations(analysis, `*`, song_asset_id, attributed_to, declared=False, accent_keep=0.25)

The song’s beats as `music-beat/v1` points: one per beat on [`BEAT_TIER`](#muvid.footage.lacing_bridge.BEAT_TIER),
and the `accent_keep` strongest of them again on `ACCENT_TIER`.

`accent` is the per-beat rank in 0..1 (`Analysis.cut_rank`) and is omitted where
none was measured (a declared grid has none: it ranked the estimator’s beats, not a
person’s). `source` says which estimator placed the beat, `declared: true` that a
person did (`set_beat_grid`). The accent view is empty without a rank.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)

### muvid.footage.lacing_bridge.build_document(`*`, project_id, song_asset_id, song_duration, placements, entries, tensor, decision_error, attributed_to, stills=(), roles=None, beats=None, beats_declared=False)

The lacing-native document from what the service already decided — pure, no
project access, no selection.

`beats` is the song’s [`Analysis`](muvid.montage.analysis.html.md#muvid.montage.analysis.Analysis) when the caller has
one: it adds the [`BEAT_TIER`](#muvid.footage.lacing_bridge.BEAT_TIER) and `ACCENT_TIER` lanes (`beats_declared`
marks a person’s grid). Without it the document is byte-identical to before.

Tiers: the DECISION lane plus one lane per placement (alignment record + its score
sub-tracks when `tensor` is given). `entries` is the validated EDL for the
DECISION lane (empty when `decision_error` says why there is none).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.lacing_bridge.editor_document(proj, `*`, attributed_to='', edit_id='')

The whole project as one lacing-native document for a multitrack editor.

A thin in-process entry point: the orchestration (placements, roles, the proposal
or the saved edit `edit_id`, validation, warnings) is
`muvid.footage.service.editor_document`’s, and this module only builds the
records ([`build_document()`](#muvid.footage.lacing_bridge.build_document)). Imported lazily, so the call chain runs one way.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.lacing_bridge.edl_annotations(entries, `*`, song_asset_id, attributed_to)

The DECISION lane: one `music-video-edl/v1` per EDL entry, gaps included.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)

### muvid.footage.lacing_bridge.edl_from_annotations(annotations, `*`, expected_song_asset_id=None)

DECISION-tier annotations → the `edl=` argument, verbatim.

The timeline-to-EDL half: whatever the editor did to the DECISION lane — moved,
split, retargeted, deleted — exports as plain `{song_start, song_end, clip_id}`
dicts (plus `transition`/`crop`/`crop_end`/`look`/`look_time_varying`
where the editor set one) ready for `assemble_music_video`. Sorting and
validation stay the render path’s business (`fill_gaps` + `validate_edl`);
this is a faithful read.

Annotations are untrusted editor input, so anything shaped wrong is SKIPPED rather
than crashing the export: wrong schema/tier, or (an editor could in principle attach
a `music-video-edl/v1` body to an `AnnotationRef`, whose `interval` is
optional) a reference with no interval to read a span from.

`expected_song_asset_id` is the one thing that RAISES instead (muvid#35). A
DECISION record pointing at a different song is not another record to filter past —
it is the whole export being about the wrong project (a stale clipboard, the easy
mistake in a copy-paste editor UI). Skipping it silently yields an empty or
half-empty EDL whose eventual `validate_edl` complaint names a symptom, never the
cause. The check is opt-in and evidence-based: no expected id, or a reference kind
carrying no `asset_id` at all (only `MediaRef` has one), is nothing to
contradict — it reports a WRONG song, it does not demand proof of the right one.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]

### muvid.footage.lacing_bridge.score_track_annotations(tensor, `*`, song_asset_id, attributed_to)

One `clip-score-track/v1` per (clip, metric): the whole curve as one record.

Dense JAMS-style arrays on the shared grid — values normalized to [0,1], `mask`
saying where the clip actually covers the song (blank, never flat-zero, in the UI).

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)
