# muvid.footage.service

The footage operations — one function per thing you can do to a music-video project.

\*\*This module is the single source of truth for the `music_video` genre’s operations.\*\*
Every surface reaches them from here and lists them from `FOOTAGE_OP_SPECS`, never
again by hand:

- the MCP connector ([`muvid.mcp.footage_tools`](muvid.mcp.footage_tools.html.md#module-muvid.mcp.footage_tools), [`muvid.mcp.scoring_tools`](muvid.mcp.scoring_tools.html.md#module-muvid.mcp.scoring_tools))
  resolves `project_id` to the caller’s workspace project, calls the function, and
  turns a [`FootageError`](muvid.footage.errors.html.md#muvid.footage.errors.FootageError) into a `ToolError`;
- a host that serves the genre (reelee’s studio) reads the catalogue nw holds —
  `nw.genre_ops("music_video")`, registered from `FOOTAGE_OP_SPECS` by
  `muvid.genre_music_video` — and calls the same functions on a host-placed
  `muvid.Project`’s `footage`.

Contract of every operation here:

- the first argument is a [`MusicVideoFootageProject`](muvid.footage.workspace.html.md#muvid.footage.workspace.MusicVideoFootageProject)
  (`fp`), everything else is keyword-only and JSON-able;
- the result is a JSON-able `dict` (no `project_id` — the transport knows which
  project it opened);
- a refusal raises [`FootageError`](#muvid.footage.service.FootageError) with a message naming the next action — never a
  transport’s error type, never a raw traceback for a caller mistake;
- the docstring is **model-facing**: it is what an assistant reads to decide whether and
  how to call the operation, so it says what the operation changes and what to read in
  its reply.

Media arrives as a LOCAL file (`set_song(fp, path=...)`, `add_clip(fp, path=...)`):
fetching a URL is the MCP connector’s business, streaming an upload the host’s. Either
way the file is COPIED into the project, so the caller may delete it afterwards.

**Import-light by design** (stdlib + [`muvid.footage.edl`](muvid.footage.edl.html.md#module-muvid.footage.edl) at module top): a host
imports the genre module, which imports this one to read the operations’ signatures, and
must not pay for numpy/ffmpeg/fastmcp to build a catalogue.

The named-edit operations (`save_edit`, `set_cut`, `split_cut`, `merge_cut`,
`replace_edit`, `render(edit_id=...)`) are what make “change cut 7 and render again”
possible: before them, an EDL was persisted only inside a render’s `meta.json`. An edit
lives at `footage/edits/<edit_id>.json` and every change to it goes through
`validate_edl` — structurally, with `allow_unreliable=True` (an edit is a plan; the
trust refusal belongs where the encode does, in [`render()`](#muvid.footage.service.render)).

### Module Attributes

| [`EDL_OPTIONAL_FIELDS`](#muvid.footage.service.EDL_OPTIONAL_FIELDS)   | Every optional [`EdlEntry`](muvid.footage.edl.html.md#muvid.footage.edl.EdlEntry) field [`edl_json()`](#muvid.footage.service.edl_json) carries, and how to render it.   |
|------------------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|

### Functions

| [`status`](#muvid.footage.service.status)(fp)                                        | Where the music video stands: the song, the videos and where each sits on the song, the saved edits, the finished videos, and the next useful step.                                                                                                                                                                                                                                                                                                    |
|----------------------------------------------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`set_song`](#muvid.footage.service.set_song)(fp, \*, path[, ext, filename, ...])      | Set the project's song — the clean master every video is aligned to and whose audio the finished video uses.                                                                                                                                                                                                                                                                                                                                           |
| [`add_clip`](#muvid.footage.service.add_clip)(fp, \*, path[, name, filename, ...])     | Add one video or photo to the project.                                                                                                                                                                                                                                                                                                                                                                                                                 |
| [`remove_clip`](#muvid.footage.service.remove_clip)(fp, \*, clip_id)                      | Remove one footage video from the project — its stored file and its entry.                                                                                                                                                                                                                                                                                                                                                                             |
| [`add_song_candidate`](#muvid.footage.service.add_song_candidate)(fp, \*, path[, ext, ...])      | Add a song the videos could be cut to instead — a CANDIDATE (muvid#135).                                                                                                                                                                                                                                                                                                                                                                               |
| [`remove_song_candidate`](#muvid.footage.service.remove_song_candidate)(fp, \*, candidate_id)       | Forget a song candidate and its file (the project's own song is untouched).                                                                                                                                                                                                                                                                                                                                                                            |
| [`set_song_sequence`](#muvid.footage.service.set_song_sequence)(fp, \*, candidate_ids[, ...])   | Record the songs the footage is to be cut to ONE AFTER ANOTHER (muvid#136): the song candidates, in order, each blending into the next over `crossfade_s` seconds (default 2; never more than half the shortest song, as `song_sequence` reports).                                                                                                                                                                                                     |
| [`song_sequence`](#muvid.footage.service.song_sequence)(fp)                                 | The song sequence (muvid#136), or `{"songs": []}` when there is none: each song's `candidate_id`, `name` and `duration_s` and where it sits on the joint timeline (`span`), the `crossfade_s` in effect, the whole `duration_s` and the ffmpeg `audio_filtergraph` that joins the songs.                                                                                                                                                               |
| [`use_song_sequence`](#muvid.footage.service.use_song_sequence)(fp)                             | Join the song sequence (`set_song_sequence`) into one audio file, each song blending into the next, and make it the project's song (muvid#136).                                                                                                                                                                                                                                                                                                        |
| [`use_song_candidate`](#muvid.footage.service.use_song_candidate)(fp, \*, candidate_id)          | Make a song candidate the project's song (`rank_songs` says which fits best).                                                                                                                                                                                                                                                                                                                                                                          |
| [`rank_songs`](#muvid.footage.service.rank_songs)(fp)                                    | Which song the videos fit best (muvid#135): every song candidate, and the project's song when it has one, ranked by planning the cut to each — nothing is rendered — on the planner's own terms: the videos' picture changing on the song's beat, their feel (lively or calm) fitting its loud and quiet parts, the song left with no picture, and how many times over the footage must be shown to fill it.                                           |
| [`align`](#muvid.footage.service.align)(fp)                                         | Find where each video sits on the song by listening to its own audio, and save it.                                                                                                                                                                                                                                                                                                                                                                     |
| [`set_offset`](#muvid.footage.service.set_offset)(fp, \*, clip_id, offset_s)             | Place one video on the song BY HAND: the song time at which the video's own first frame plays (negative = the video starts before the song does).                                                                                                                                                                                                                                                                                                      |
| [`clear_offset`](#muvid.footage.service.clear_offset)(fp, \*, clip_id)                     | Forget where I placed this video: remove a hand-declared offset, so the next `align` measures the clip by its audio instead.                                                                                                                                                                                                                                                                                                                           |
| [`measure_spans`](#muvid.footage.service.measure_spans)(fp)                                 | Check, stretch by stretch, which parts of each placed video actually match the song where it is placed, and save what was found (muvid#16).                                                                                                                                                                                                                                                                                                            |
| [`set_has_song`](#muvid.footage.service.set_has_song)(fp, \*, clip_id, has_song)           | Say whether a video has the song in its own sound — overriding what listening found.                                                                                                                                                                                                                                                                                                                                                                   |
| [`timeline`](#muvid.footage.service.timeline)(fp)                                      | Which videos cover which spans of the song (overlaps shown), from the saved alignment — the map for choosing what to cut to.                                                                                                                                                                                                                                                                                                                           |
| [`get_alignment`](#muvid.footage.service.get_alignment)(fp)                                 | Where each video sits on the song, and what part of the song no video covers.                                                                                                                                                                                                                                                                                                                                                                          |
| [`subsegment`](#muvid.footage.service.subsegment)(fp, \*, clip_id, song_start, song_end) | Which part of one video plays under a stretch of the song.                                                                                                                                                                                                                                                                                                                                                                                             |
| [`beat_grid`](#muvid.footage.service.beat_grid)(fp, \*[, shape])                        | The song's beat grid — tempo and beat instants on the song timeline — without looking at the footage.                                                                                                                                                                                                                                                                                                                                                  |
| [`set_beat_grid`](#muvid.footage.service.set_beat_grid)(fp, \*[, tempo_bpm, ...])           | Tell it where the beats are, when the automatic estimate is wrong for this song.                                                                                                                                                                                                                                                                                                                                                                       |
| [`clear_beat_grid`](#muvid.footage.service.clear_beat_grid)(fp)                               | Forget the beat grid I set, so the beat grid is estimated from the song again.                                                                                                                                                                                                                                                                                                                                                                         |
| [`peaks`](#muvid.footage.service.peaks)(fp, \*[, n])                                | The song's waveform, to draw under the timeline: `n` equal slices of the song, each the loudest moment in it (mono), scaled so the loudest slice is 1.0.                                                                                                                                                                                                                                                                                               |
| [`beat_signals`](#muvid.footage.service.beat_signals)(fp, \*[, source, max_points])        | Where the beat is in the song or in one video — CONTINUOUS signals, to look at, threshold and bend, not only beat instants.                                                                                                                                                                                                                                                                                                                            |
| [`filmstrips`](#muvid.footage.service.filmstrips)(fp)                                    | Every video's filmstrip — thumbnails to draw each camera's lane.                                                                                                                                                                                                                                                                                                                                                                                       |
| [`filmstrip`](#muvid.footage.service.filmstrip)(fp, \*, clip_id)                        | One video's filmstrip (the same record `filmstrips` gives per clip, with its `clip_id` and `fps`).                                                                                                                                                                                                                                                                                                                                                     |
| [`score`](#muvid.footage.service.score)(fp, \*[, hop_s, metrics, should_cancel])    | Look at the footage: score every placed video, on the song's own timeline — picture quality and how its movement sits on the beat — and save the curves.                                                                                                                                                                                                                                                                                               |
| [`scores`](#muvid.footage.service.scores)(fp, \*[, clip_id, metrics, ...])           | The saved footage curves — for the lanes under each video, and for inspection.                                                                                                                                                                                                                                                                                                                                                                         |
| [`score_candidates`](#muvid.footage.service.score_candidates)(fp, \*, candidates[, ...])       | How well each candidate stretch of a video scores — to choose between takes.                                                                                                                                                                                                                                                                                                                                                                           |
| [`list_candidates`](#muvid.footage.service.list_candidates)(fp, \*[, stride_s, limit, ...])   | The stretches the `weighted` cut could choose, best first (muvid#18 item 3).                                                                                                                                                                                                                                                                                                                                                                           |
| [`strategies`](#muvid.footage.service.strategies)([fp])                                  | The ways to cut on offer — the selection strategies `propose_edit` accepts (`weighted` reads the footage scores; the rest use only the alignment), with `titles`: each one's name in words, for a screen to label it with; and the `presets` (`{name: {title, description}}`, in order) that `propose_edit(preset=…)` and `scores(preset=…)` accept — a feel, so the cut and the scores a person reads rank the same way.                              |
| [`propose_edit`](#muvid.footage.service.propose_edit)(fp, \*[, strategy, preset, ...])     | Cut it for me: build an edit of the whole song — or of `span` (`[start_s, end_s]`, the part of the song the video covers) — from the placed videos, and (by default) save it as a named edit, without rendering anything.                                                                                                                                                                                                                              |
| [`propose_promo`](#muvid.footage.service.propose_promo)(fp, \*, shots[, length_s, ...])     | Cut a promo: the shots you chose, in your order, each held for a phrase of the music (a class, a studio, an event — not a music video).                                                                                                                                                                                                                                                                                                                |
| [`save_edit`](#muvid.footage.service.save_edit)(fp, \*, edl[, name, how_made, ...])     | Save a cut list as a new named edit.                                                                                                                                                                                                                                                                                                                                                                                                                   |
| [`edits`](#muvid.footage.service.edits)(fp)                                         | The saved edits, oldest first: each one's `edit_id`, `name`, how it was made (`how_made`, a sentence, and `selection` — its `strategy` (with `fallback`/`cause` when the weighted cut could not run), `preset`, `pace`, `order` and `style` as data, and `recut_by_hand` once you changed its cuts; `null` for one made by hand), how many cuts it has, and `problem` — why it would not validate against the current alignment (`null` when it does). |
| [`explain_edit`](#muvid.footage.service.explain_edit)(fp, \*, edit_id[, start_s, end_s])   | Why each cut of an edit is where it is — the post-mortem, in plain words.                                                                                                                                                                                                                                                                                                                                                                              |
| [`get_edit`](#muvid.footage.service.get_edit)(fp, \*, edit_id)                         | One saved edit: its cut list (`edl`, every span of the song, gaps as `clip_id: null`), its name and history, and a `coverage` report.                                                                                                                                                                                                                                                                                                                  |
| [`replace_edit`](#muvid.footage.service.replace_edit)(fp, \*, edit_id, edl)                | Replace a saved edit's whole cut list — the power tool for rewriting an edit at once.                                                                                                                                                                                                                                                                                                                                                                  |
| [`set_cut`](#muvid.footage.service.set_cut)(fp, \*, edit_id, index[, clip_id, ...])   | Change one cut of a saved edit (`index` is its position in `get_edit`'s edl).                                                                                                                                                                                                                                                                                                                                                                          |
| [`split_cut`](#muvid.footage.service.split_cut)(fp, \*, edit_id, at_s)                  | Split the cut playing at song time `at_s` into two cuts of the same video.                                                                                                                                                                                                                                                                                                                                                                             |
| [`merge_cut`](#muvid.footage.service.merge_cut)(fp, \*, edit_id, index[, into])         | Join cut `index` to its neighbour: the neighbour (`into` "previous" or "next") takes over its span, so the neighbour's video must cover it.                                                                                                                                                                                                                                                                                                            |
| [`fit_to_beat`](#muvid.footage.service.fit_to_beat)(fp, \*, edit_id[, indices, ...])      | Fit the moves to the beat: for each cut that shows a video in the part of the song the edit covers (its span) — or the cuts at `indices` — find the slip and speed that put its video's movement accents on the song's beat, and apply it where the evidence is strong.                                                                                                                                                                                |
| [`correct_drift`](#muvid.footage.service.correct_drift)(fp, \*, edit_id)                    | Keep a video in time when its clock runs off the song's (muvid#18): a long take that is right at the start and late (or early) further on.                                                                                                                                                                                                                                                                                                             |
| [`set_span`](#muvid.footage.service.set_span)(fp, \*, edit_id, start_s, end_s)         | Choose which part of the song the video covers — where it starts and ends.                                                                                                                                                                                                                                                                                                                                                                             |
| [`rename_edit`](#muvid.footage.service.rename_edit)(fp, \*, edit_id, name)                | Give an edit a new name — what the edit picker and the renders made from it show.                                                                                                                                                                                                                                                                                                                                                                      |
| [`looks`](#muvid.footage.service.looks)([fp])                                       | The looks a cut can take — camera moves (punch in, slow push, slow pull, pans) and grades (vivid, black and white, posterize, cartoon) — each with its `params_schema`.                                                                                                                                                                                                                                                                                |
| [`luts`](#muvid.footage.service.luts)([fp])                                        | The colour LUTs a look can load, each by the name a look gives it — `set_cut(look="lut3d=file=<name>")` — with its size (`LUT_3D_SIZE`) and whether it can be used (`usable`; `problem` says why not), and `total` (the list is capped).                                                                                                                                                                                                               |
| [`undo_edit`](#muvid.footage.service.undo_edit)(fp, \*, edit_id)                        | Undo the last change to a saved edit (a cut changed, split, joined, the span, a whole replacement — by a person or by the assistant).                                                                                                                                                                                                                                                                                                                  |
| [`redo_edit`](#muvid.footage.service.redo_edit)(fp, \*, edit_id)                        | Redo the change `undo_edit` last took back.                                                                                                                                                                                                                                                                                                                                                                                                            |
| [`delete_edit`](#muvid.footage.service.delete_edit)(fp, \*, edit_id)                      | Delete a saved edit.                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| [`render`](#muvid.footage.service.render)(fp, \*, edit_id[, canvas, ...])            | Make the video: render a saved edit onto the canvas, over the clean song.                                                                                                                                                                                                                                                                                                                                                                              |
| [`renders`](#muvid.footage.service.renders)(fp)                                       | The finished videos, newest first: each one's `render_id`, speakable `ref`, the `edit_id` it was made from, its `label`, canvas, `ok`, the number of `warnings`, and `artifact_id` to play it by when the project is hosted.                                                                                                                                                                                                                           |
| [`editor_document`](#muvid.footage.service.editor_document)(fp, \*[, edit_id])                | The project as lacing-native standoff annotations, for a multitrack editor.                                                                                                                                                                                                                                                                                                                                                                            |
| [`assemble`](#muvid.footage.service.assemble)(fp, \*[, strategy, edl, preset, ...])    | Assemble and render a music video — auto (a `strategy`) or an explicit `edl`.                                                                                                                                                                                                                                                                                                                                                                          |
| [`declared_alignment`](#muvid.footage.service.declared_alignment)(clip_id, offset_s, \*, ...)    | The alignment record of a DECLARED offset — coverage computed, nothing measured.                                                                                                                                                                                                                                                                                                                                                                       |
| [`edl_from_annotations`](#muvid.footage.service.edl_from_annotations)(fp, \*, annotations)         | The editor's DECISION-tier annotations turned back into a cut list (`edl`), ready for `save_edit` / `replace_edit` — a faithful read, not a re-selection.                                                                                                                                                                                                                                                                                              |
| [`edl_json`](#muvid.footage.service.edl_json)(e)                                       | One EDL entry as JSON — full precision (it must feed back verbatim), gaps as null.                                                                                                                                                                                                                                                                                                                                                                     |
| [`coverage_report`](#muvid.footage.service.coverage_report)(entries, aligns, song_dur, ...)   | What the song's timeline looks like under `entries` — covered, weak, MISSING.                                                                                                                                                                                                                                                                                                                                                                          |
| [`exclusion_note`](#muvid.footage.service.exclusion_note)(x)                                 | One `warnings` line per span the auto path set aside (muvid#88).                                                                                                                                                                                                                                                                                                                                                                                       |
| [`assemble_refusal`](#muvid.footage.service.assemble_refusal)(entries, aligns, song_dur, ...)  | `None` if rendering this edit would go ahead; the refusal if it would not — put to the GATE rather than re-implemented here.                                                                                                                                                                                                                                                                                                                           |
| [`resolve_canvas`](#muvid.footage.service.resolve_canvas)(fp, canvas)                        | The render canvas: an explicit per-render override, else the project's.                                                                                                                                                                                                                                                                                                                                                                                |
| [`refresh_cover`](#muvid.footage.service.refresh_cover)(fp)                                 | Take the project's cover frame again — from the newest render, else from the first clip — and register it.                                                                                                                                                                                                                                                                                                                                             |
| [`grab_cover_frame`](#muvid.footage.service.grab_cover_frame)(video, dest)                     | Write one JPEG frame of `video` to `dest` — `COVER_AT_FRACTION` of the way in, `COVER_WIDTH` wide.                                                                                                                                                                                                                                                                                                                                                     |
| [`import_render`](#muvid.footage.service.import_render)(fp, \*, path, render_id[, ...])     | Bring a video finished ELSEWHERE into the project as a render (the importer's).                                                                                                                                                                                                                                                                                                                                                                        |
| [`frame_size`](#muvid.footage.service.frame_size)(video)                                 | `[width, height]` of a video as DISPLAYED (a ±90° rotation swaps them).                                                                                                                                                                                                                                                                                                                                                                                |
| [`frame_rate`](#muvid.footage.service.frame_rate)(video)                                 | A video's average frame rate (frames per second), or `None` if unreadable.                                                                                                                                                                                                                                                                                                                                                                             |
| [`public_render`](#muvid.footage.service.public_render)(fp, meta)                           | A render record as a HOSTED surface may return it: `video` made relative to the project (`renders/<id>/final.mp4`) — never an absolute server path; play it by its `artifact_id`.                                                                                                                                                                                                                                                                      |
| [`require_scorable`](#muvid.footage.service.require_scorable)(fp, \*[, metrics])               | The alignments a scoring run would use; refuses without a song or an alignment, or when `metrics` names one nobody registered.                                                                                                                                                                                                                                                                                                                         |
| [`run_scoring`](#muvid.footage.service.run_scoring)(fp, \*[, hop_s, metrics, ...])        | Score every aligned clip and persist the tensor (the engine behind [`score()`](#muvid.footage.service.score), with the job hooks a background runner passes).                                                                                                                                                                                                                                                                           |

### Classes

| [`OpSpec`](#muvid.footage.service.OpSpec)(name, title, effect[, runs, hide, ...])   | One operation's catalogue row: the function (by `name` in this module), a plain-language `title` (it becomes a button and a command title), what it does to the project (`effect`: read | write | render | destroy) and how a host runs it (`runs`: now | job).   |
|---------------------------------------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|

### Exceptions

| [`FootageError`](#muvid.footage.service.FootageError)     | An operation refused — the message says why and what to do next.   |
|-------------------------------------------------------------------|--------------------------------------------------------------------|
| [`FootageCancelled`](#muvid.footage.service.FootageCancelled) | An operation stopped between steps because its host asked it to.   |

### muvid.footage.service.EDL_OPTIONAL_FIELDS *= (('transition', <function <lambda>>, None), ('crop', <function <lambda>>, None), ('crop_end', <function <lambda>>, None), ('look', <class 'str'>, None), ('look_time_varying', <class 'bool'>, False), ('look_spec', <class 'dict'>, None), ('slip_s', <class 'float'>, 0.0), ('rate', <class 'float'>, 1.0), ('source_in', <class 'float'>, None), ('source_in_by_hand', <class 'bool'>, False), ('source_in_by_cutter', <class 'bool'>, False), ('sound_db', <class 'float'>, None), ('sound_lead_s', <class 'float'>, 0.0), ('sound_tail_s', <class 'float'>, 0.0), ('scores', <class 'dict'>, None), ('reason', <class 'str'>, ''), ('coverage_forced', <class 'bool'>, False), ('forced_margin', <class 'float'>, None))*

Every optional [`EdlEntry`](muvid.footage.edl.html.md#muvid.footage.edl.EdlEntry) field [`edl_json()`](#muvid.footage.service.edl_json) carries,
and how to render it. **The list is the round trip.** `_as_entry` reads all of
these back by name, so a field missing from here is a direction the caller gave, the
renderer honoured, and the returned/persisted edit does not contain. Each row is
`(field, render, absent)`, where `absent` is the value that means “omit this
key” — a column rather than a hardcoded `None` because `look_time_varying`
(muvid#73) is a boolean whose absent value is `False`.

### *exception* muvid.footage.service.FootageCancelled

Bases: [`Exception`](https://docs.python.org/3/builtins/exceptions.html#Exception)

An operation stopped between steps because its host asked it to.

### *exception* muvid.footage.service.FootageError

Bases: [`ValueError`](https://docs.python.org/3/builtins/exceptions.html#ValueError)

An operation refused — the message says why and what to do next.

### *class* muvid.footage.service.OpSpec(name, title, effect, runs='now', hide=(), host_params=(), max_upload_bytes=None, limits=dict(), mcp=True, invalidates=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One operation’s catalogue row: the function (by `name` in this module), a
plain-language `title` (it becomes a button and a command title), what it does to
the project (`effect`: read | write | render | destroy) and how a host runs it
(`runs`: now | job). `hide` names parameters a transport fills that a caller
must not (`duration_s` — a probed fact, not a claim a caller makes; `annotate` —
a transport’s hook).

Host-agnostic data: `muvid.genre_music_video` turns these into `nw.GenreOp`
rows, and [`muvid.mcp`](muvid.mcp.html.md#module-muvid.mcp) derives its footage tools from the same names.

#### host_params *: [tuple](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]* *= ()*

an upload’s
server-side `path` and original `filename`. Never in a client’s schema.

* **Type:**
  Parameters only the HOST supplies (`nw.GenreOp.host_params`)

#### invalidates *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[tuple](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]]* *= None*

The read ops whose answer this op can make stale (`nw.GenreOp.invalidates`,
reelee#750), so a client refreshes only those after it. `None`: not said.

#### limits *: [Mapping](https://docs.python.org/3/library/collections.abc.html#collections.abc.Mapping)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [int](https://docs.python.org/3/builtins/functions.html#int)]*

Count ceilings the op enforces (`max_videos`, `max_photos`), so a client can
show “8 of 12” and refuse the extra files before sending a byte (muvid#170).

#### max_upload_bytes *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[int](https://docs.python.org/3/builtins/functions.html#int)]* *= None*

The op’s own ceiling for a host-streamed upload (`nw.GenreOp.max_upload_bytes`).

#### mcp *: [bool](https://docs.python.org/3/builtins/functions.html#bool)* *= True*

Whether the MCP transport serves it (`muvid.mcp._footage_ops`). `False`
for an op only a host that honours `runs="job"` should run.

### muvid.footage.service.add_clip(fp, `*`, path, name='', filename='', clip_id='', ext='', duration_s=None, link=False)

Add one video or photo to the project.

A video that is a recording of the song (a concert, a dance) is synced to it once
`align` has listened to it; any other video, and every photo, is cut to the music
instead (`propose_edit`). A photo (a file ending in one of
`STILL_SUFFIXES`) is stored upright and at most `STILL_MAX_SIDE` pixels
on its longest side, and moves on screen with a pan or zoom.

The file arrives from the host (an upload): `path` is where the host put it and
`filename` its original name; it is copied into the project. `name` is what the
video is called on screen (default: the original file name without its extension). `clip_id` fixes the id (default: a fresh one); an id already in the
project is refused. Size-, duration- and count-capped.

Run `align` afterwards: listening is how a video with the song in it gets its
place on the song. Returns the `clip_id`, its `name` and `duration` (and
`artifact_id` when hosted); a video also its `asset_id` (the file’s SHA-256: pass
it as `asset_id` to bind this very video into another project without fetching it
again, muvid#22); a photo also `kind: "still"`, `width`, `height`. `link` is
the host’s: `path` is a file already stored in another of the caller’s projects,
so the video is a hardlink of it, not a second copy (a photo is always
re-encoded, so the flag does not apply to one).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.add_song_candidate(fp, `*`, path, ext='', filename='', candidate_id='', duration_s=None)

Add a song the videos could be cut to instead — a CANDIDATE (muvid#135). Bring
two or more, ask `rank_songs` which one the videos fit best, then make it the
song with `use_song_candidate`. A candidate is not the project’s song: nothing is
listened to against it. `candidate_id` defaults to the file’s name (made unique);
an id already in use is refused. Size- and duration-capped like the song.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.align(fp)

Find where each video sits on the song by listening to its own audio, and save it.

Returns each clip’s offset, a confidence in [0,1], its `support` (the fraction of
the clip that agrees on that offset, `null` when the aligner took a single
whole-clip measurement), and its coverage of the song, plus these lists:

- `low_confidence` — clips that matched weakly, for reporting;
- `unreliable` — clips whose offset the aligner will NOT vouch for: most often a
  video that simply does not have the song in it (a day out, b-roll). These stay
  in the project, and `propose_edit` cuts them TO the music instead of syncing
  them (`footage_roles`) — unless listening heard the song in them without being
  able to place it (`heard_the_song`), or a person said they have the song
  (`set_has_song yes`). Those stay synced: the auto path prefers other clips over
  them and sets aside a span only they cover (`coverage.excluded`, muvid#88),
  which is then filled from the footage cut to the music, if there is any. Rendering still REFUSES an explicit edit that cuts to one, and still
  refuses an auto edit when NO clip is trustworthy, unless called with
  `allow_unreliable=true` — because a wrong offset does not fail, it renders a
  video out of sync with the song (muvid#59). Re-align, place the clip by hand
  (`set_offset`), accept the smaller edit, or opt in deliberately;
- `no_consensus` — clips too short to be put to a vote at all (under about 4.5 s).
  **A clip in this list can be marked reliable and still be wrong**, and no other
  field will say so: its offset rests on one measurement, judged by a confidence
  score that does not rank correctness in this band — measured on the muvid#59
  shoot, the WRONG offset scored highest of three (0.834 against 0.566 and 0.621),
  and on a repeating fixture a 4.4 s clip landing 8 s out is vouched at 0.381.
  Nothing is refused on this basis, because refusing would take the correct short
  clips with it. So if a short clip looks out of sync in the render, this list is
  the first place to look — and muvid#91 is where that trade-off is being decided.

A clip whose offset a person DECLARED (`set_offset`) is ALWAYS left alone — a
person placed it, usually because the aligner got it wrong (muvid#59) — and is named
in `kept_declared`. To have one measured again, `clear_offset` it first. Every
measured record says `source: "measured"`. `cleared_meanwhile` names clips whose
declared offset was forgotten (`clear_offset`) while this ran: they were skipped
as declared and now have no place on the song — run align again to measure them.

Run this after adding/removing clips and before cutting.

Re-running with the song, the clips’ bytes and the aligner’s thresholds all unchanged
(and `alignments.json` untouched since) measures nothing and says `"cached": true`
(muvid#17); (the private `_align_run(force=True)` measures anyway).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.assemble(fp, `*`, strategy='', edl=None, preset='', weights=None, config=None, canvas='', allow_unreliable=False, edit_id=None, label='', annotate=None, span=None, should_cancel=None, sound='song', gap_fill='black')

Assemble and render a music video — auto (a `strategy`) or an explicit `edl`.

The engine behind [`render()`](#muvid.footage.service.render) and the MCP `assemble_music_video` tool (whose
docstring is the full caller-facing contract). Validation is the ONE gate
(`validate_edl`), with the trust refusal ON unless `allow_unreliable`. Writes
`renders/<render_id>/final.mp4` + `meta.json` and returns the meta.

`edit_id` / `label` are recorded in the meta; `annotate(render_id, ref_n)` is
the transport’s hook for keys only it can fill (the MCP download claim) — merged into
the meta before it is written. `span` (an explicit `edl`’s part of the song)
renders only that stretch: the video AND the song cut to it, the song faded out over
`TAIL_FADE_S` when the span ends before the song does. `gap_fill` names
what a gap shows ([`muvid.footage.gap_fill.list_gap_fills()`](muvid.footage.gap_fill.html.md#muvid.footage.gap_fill.list_gap_fills); `"black"` by
default) and is recorded in the meta.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.assemble_refusal(entries, aligns, song_dur, canvas)

`None` if rendering this edit would go ahead; the refusal if it would not —
put to the GATE rather than re-implemented here.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]

### muvid.footage.service.beat_grid(fp, `*`, shape=True)

The song’s beat grid — tempo and beat instants on the song timeline — without
looking at the footage.

Computed once on the song (never per clip — clips map to it through their offsets)
and cached under the project keyed on the song’s content hash, so the second call is
a file read; a project that has been scored is served from that run instead.
`source` says which (`computed` | `cache` | `scores`) — or `declared`: a
grid set by hand with `set_beat_grid`, which is returned instead of any estimate
and is never overwritten by one (estimators can be wrong on a song; a person who
fitted it is not guessing).

Needs the `scoring` extra (librosa); without it the refusal names the install.
Needs a song; no alignment is required.

Returns `tempo_bpm`, `beats` (seconds, ascending), `n_beats`,
`song_duration` and `source`, and for numbering bars: `downbeats` (the beats
that start a bar), `downbeats_source` — `measured` (the estimator found them),
`derived` (the beat phase carrying the most onset energy, `beats_per_bar` beats
to a bar — muvid.montage’s rule) or `first_beat` (no onset energy to vote with, so
bars start on the first beat) — `beats_per_bar` and `bar_of_beat` (each beat’s
bar number, 1 for the first bar, 0 for a pickup before it).

And the song’s shape (muvid#316): `sections` (`[{label, start_s, end_s}]` — intro,
verse, chorus … — from the song analysis), with `sections_source` `measured`,
`none` (the analysis found no section: “one section” can be said, not inferred from
an empty list) or `unavailable` (the song could not be analysed here); and
`sections_basis` says how they were derived (`energy` — which bars are louder, so
a ‘chorus’ is only the louder half — `structure` or `supplied`; `mixed` for a
joined song whose songs were read differently; `None` when unavailable), and a
single whole-song section from the `energy` analysis is reported as `none`
(muvid#366; for a joined song, judged song by song); and
`carried` (`[[start_s, end_s], ...]`), the spans where the grid the music cutter
uses (a declared one included) has no measured beat and is carried on at the song’s
own pace. `carried` is read on the analysis’s grid, which is the one the cutter
uses; for a song the estimator finds almost no beat in, that grid is the analysis’s
own fallback, not the `beats` listed here.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.beat_signals(fp, `*`, source='song', max_points=1000)

Where the beat is in the song or in one video — CONTINUOUS signals, to look at,
threshold and bend, not only beat instants.

`source` is `"song"` or a clip id. The song gets its sound (`audio_onset`: the
onset envelope the beat grid is estimated from). A video gets its own soundtrack’s
`audio_onset` when it has one, and three visual signals: `motion` (how much the
people in the picture move, the camera’s own move taken out), `motion_stops` (moves
stopping dead and turning — the movement accents) and `motion_stops_local` (the same,
place by place).

Each signal is in the media’s OWN time: sample `i` is at `t0 + i * hop_s` s of the
song, or of the clip (song time `offset + t`). Values are unnormalised, with
`min`, `max` and `p99` beside them; `None` is a sample that was not measured.
`max_points` pools each signal to at most that many samples by their maximum, so
a peak survives (0 = every sample; an editor drawing it wants that).

Measured once per media and kept (a video’s first call reads every frame and takes
tens of seconds; a second call for the same video waits for the first rather than
measuring again). Needs the `scoring` extra.

Returns `{source, kind: audio|video, duration_s, tempo_bpm, beats, signals:
{name: {name, label, domain, t0, hop_s, n, min, max, p99, values}}}` — `beats`
and `tempo_bpm` are the soundtrack’s (`[]` / `None` without one).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.clear_beat_grid(fp)

Forget the beat grid I set, so the beat grid is estimated from the song again.

Only a grid set by hand can be forgotten; with none set it is refused. (A grid set for
another song is forgotten too: it is still on file.)

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.clear_offset(fp, `*`, clip_id)

Forget where I placed this video: remove a hand-declared offset, so the next
`align` measures the clip by its audio instead.

Only a DECLARED offset can be forgotten (a measured one is replaced by aligning
again); an unknown clip, or one with no declared offset, is refused. Until `align`
runs again the clip has no place on the song, and footage scores made with the old
offset are dropped.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.correct_drift(fp, `*`, edit_id)

Keep a video in time when its clock runs off the song’s (muvid#18): a long take
that is right at the start and late (or early) further on.

Each video the edit cuts to in sync is listened to in short windows spread over it
([`muvid.footage.drift.measure_drift()`](muvid.footage.drift.html.md#muvid.footage.drift.measure_drift)). Where they show the offset moving by a
frame or more, the drift is STORED WITH THE VIDEO’S PLACEMENT (its alignment gets
the clock `rate` and the offset of its first frame), so every edit, every new cut,
`subsegment` and scoring read the video through it: a cut needs no slip or speed
of its own to stay in sync, however late in the take it is. Like `set_offset` it
moves the placement, so footage scores made before are dropped; re-aligning the
video replaces the record, so run this again afterwards. Offsets set by hand,
photos, and videos whose drift is already stored are not listened to.

Cuts that an earlier version of this operation retimed one by one (their
`slip_s` and `rate` exactly what the stored drift asks) are returned to an
ordinary cut in EVERY edit of the project, since the placement now carries the
drift for all of them. An edit made before the drift was stored is gone through
once per stored drift, and any slip added on top of the retiming is kept; in one
made or changed since (an old cut list saved again), only a cut that is the old
retiming to the last digit is returned.

Returns the edit plus `drift`: per video what was found (`status`:
`drifting` (now stored), `in_sync`, `stored` (already), or `unknown` when
the video is too short or its windows do not agree), the `stored` videos, how
many of the edit’s cuts now follow a stored drift (`retimed`), the `skipped`
videos with why (moved while being listened to), and per edit how many per-cut
retimings were `reset`, which cuts they were (`reset_cuts`: each one’s
`index`, `song_start`, and the `slip_s` and `rate` it had, to set again if
that speed was yours) and, under `invalid`, any edit reset that the gate still
refuses for another cut, with why: fix that cut.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.coverage_report(entries, aligns, song_dur, `*`, roles, excluded=(), span=None)

What the song’s timeline looks like under `entries` — covered, weak, MISSING.

Pass only FOOTAGE entries: a gap renders fill, and filled is not covered. Uncovered
audio is named with explicit start/end times; a span whose only footage is weakly
aligned is listed with the numbers that make it weak; `excluded` (muvid#88) names
spans the auto path gave up because only an unvouched clip covered them.
`span` (a trimmed edit’s `(start, end)`) bounds what counts as uncovered.
`weak_segments` is trust alone: every synced cut whose clip the aligner does not
vouch for, whether or not another clip could have covered it. `only_weak_footage`
(muvid#20 clause b) is the narrower list that DOES check: the stretches a synced
cut shows footage whose sync nobody can vouch for there (unvouched, or not confirmed
by its spans) because no other synced clip — `roles` is `footage_roles()`,
required so no caller forgets which clips are cut to the music — covers them in
trustworthy sync; with why, and the number that failed.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.declared_alignment(clip_id, offset_s, `*`, clip_duration, song_duration)

The alignment record of a DECLARED offset — coverage computed, nothing measured.

`confidence` is 1.0 and `reliable` True because a person vouched for the offset;
`support`/`margin` stay `None` because no vote was held. `source` says so.

```pycon
>>> a = declared_alignment("c1", -8.5, clip_duration=260.0, song_duration=249.6)
>>> a.coverage, a.overlaps, a.source
((0.0, 249.6), True, 'declared')
```

* **Return type:**
  [`FootageAlignment`](muvid.footage.edl.html.md#muvid.footage.edl.FootageAlignment)

### muvid.footage.service.delete_edit(fp, `*`, edit_id)

Delete a saved edit. Videos already rendered from it are kept (they still name
the edit they came from). An unknown `edit_id` is refused, naming the edits.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.editor_document(fp, `*`, edit_id='')

The project as lacing-native standoff annotations, for a multitrack editor.

One tier per clip, photos and clips cut to the music included (its
`clip-alignment/v1` and, once scored, its `clip-score-track/v1` curves) plus a
`DECISION` tier holding what `propose_edit` would build now — or the saved edit
`edit_id`, when one is named — as `music-video-edl/v1` entries, free cuts
carrying their `source_in`; everything referenced to the song by content hash, on
one shared song-time axis. Needs the `editor` extra (lacing), a song and a clip.

When the DECISION tier cannot be built, the rest of the document still is, and
`decision_error` says why; `warnings` (present only when there are any) lists
what the proposal set aside. An unknown `edit_id` is a refusal, not a degrade.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.edits(fp)

The saved edits, oldest first: each one’s `edit_id`, `name`, how it was made
(`how_made`, a sentence, and `selection` — its `strategy` (with
`fallback`/`cause` when the weighted cut could not run), `preset`, `pace`,
`order` and `style` as data, and `recut_by_hand` once you changed its cuts;
`null` for one made by hand),
how many cuts it has, and `problem` — why it would not validate against the
current alignment (`null` when it does). `unreliable` names clips it cuts to
whose offsets rendering would refuse.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.edl_from_annotations(fp, `*`, annotations)

The editor’s DECISION-tier annotations turned back into a cut list (`edl`),
ready for `save_edit` / `replace_edit` — a faithful read, not a re-selection.
Annotations referencing another song are refused (muvid#35).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.edl_json(e)

One EDL entry as JSON — full precision (it must feed back verbatim), gaps as null.

Optional fields are emitted ONLY when set ([`EDL_OPTIONAL_FIELDS`](#muvid.footage.service.EDL_OPTIONAL_FIELDS)), which keeps
every existing `renders/*/meta.json` byte-identical and the render -> edit ->
re-render round trip (muvid#21 item 3) exact.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.exclusion_note(x)

One `warnings` line per span the auto path set aside (muvid#88).

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### muvid.footage.service.explain_edit(fp, `*`, edit_id, start_s=None, end_s=None)

Why each cut of an edit is where it is — the post-mortem, in plain words.

For every cut: where it lands (on which beat of which bar, or how far off one),
how the picture changes (a hard cut, or a fade and where that fade really
starts), what picture it shows and why that stretch (its picture changes on the
beats inside the cut; a photo’s camera move; a video synced where it was
filmed), and `flags` for the ones worth a look (`straddles_the_beat`,
`off_the_beat`, `long_hold`, `repeated_stretch`, `only_weak_footage` — a
video whose sync muvid can’t vouch for, shown because no other video covers that
stretch, with what makes it weak and when). Plus a `summary` of the
whole edit (fades vs cuts, the song’s pace and shape, the longest shot).

Every clock time in a sentence is listed in `times` (`{label, s}`) so a screen
can link it to the player. `start_s`/`end_s` keep only the cuts overlapping
that part of the song (the summary stays whole). Explains the edit as it stands
now, hand changes included. Free; reads only.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.filmstrip(fp, `*`, clip_id)

One video’s filmstrip (the same record `filmstrips` gives per clip, with its
`clip_id` and `fps`).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.filmstrips(fp)

Every video’s filmstrip — thumbnails to draw each camera’s lane.

Per clip: sprite sheets of `frame_w` x `frame_h` frames (`cols` x `rows` to
a sheet, left to right then down), sampled at `fps` frames per second of the
CLIP’s own time — frame `i` is the clip at `i / fps` s, which sits at song time
`offset + i / fps`. Each sheet is an `artifact_id` (when the project is hosted),
with its `first_frame` and `n_frames`. Made once per clip and kept; a clip that
has none yet takes a few seconds the first time.

Returns `{fps, clips: {clip_id: {duration_s, n_frames, frame_w, frame_h, sheets:
[{artifact_id, cols, rows, first_frame, n_frames}]}}}`.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.fit_to_beat(fp, `*`, edit_id, indices=None, min_z=2.5, apply=True)

Fit the moves to the beat: for each cut that shows a video in the part of the song
the edit covers (its span) — or the cuts at `indices` — find the slip and speed
that put its video’s movement accents on the song’s beat, and apply it where the
evidence is strong.

Per cut, every slip within +-0.25 s (a frame at 60 fps apart) and every speed from
x0.92 to x1.08 (1 % apart) is tried; the best is scored against a null of the same
search on the video’s accents with their relation to the beat destroyed
(`muvid.footage.beat_fit`), giving a `z`. A cut changes only when `z >= min_z`
AND the fit is better than its current timing — and the video still holds the
footage it then reads. The speed found is the cut’s own, relative to its video’s
clock where a drift is stored (as `set_cut`’s `rate`). Cuts shorter than three beats, gaps and videos with nothing
measurable are left alone, each with its reason. `apply=False` reports without
changing anything. All the changes are ONE step of the edit’s history, so one
`undo_edit` takes them all back.

**How much to expect.** On three phone videos of a crowd dancing, the accents locked
to the beat on one of them only; each video’s own SOUND locked on all three. So on
footage like that most cuts will be left as they are, which is the right answer when
the picture does not show the beat. It works best on a clearly visible dancer.

Needs the `scoring` extra: the first call measures each video’s movement (tens of
seconds a video; kept for next time). Returns the edit (`get_edit`’s shape) plus
`fit`: `cuts` (`{index, slip_s, rate, z, applied, reason}` per cut looked at),
`fitted`, `kept` and `min_z`.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.frame_rate(video)

A video’s average frame rate (frames per second), or `None` if unreadable.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]

### muvid.footage.service.frame_size(video)

`[width, height]` of a video as DISPLAYED (a ±90° rotation swaps them).

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`list`](https://docs.python.org/3/builtins/stdtypes.html#list)]

### muvid.footage.service.get_alignment(fp)

Where each video sits on the song, and what part of the song no video covers.

The saved alignment (run `align` first) with a compact summary: per video its
offset, how it was placed (`source`), its coverage, the number of measured
`spans` and the `unverified` stretches of its clip no span confirms (both
`null` until `measure_spans` has run); then `coverage` — the song’s
`covered` intervals and its `gaps`, each with an explicit `start` and `end` in
song seconds, which together tile the song exactly. Reads only.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.get_edit(fp, `*`, edit_id)

One saved edit: its cut list (`edl`, every span of the song, gaps as
`clip_id: null`), its name and history, and a `coverage` report. Cut indexes in
`set_cut`/`merge_cut` refer to positions in this `edl`.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.grab_cover_frame(video, dest)

Write one JPEG frame of `video` to `dest` — `COVER_AT_FRACTION` of the
way in, `COVER_WIDTH` wide. The cover of every hosted muvid production.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### muvid.footage.service.import_render(fp, `*`, path, render_id, label='', edit_id='')

Bring a video finished ELSEWHERE into the project as a render (the importer’s).

Copied to `renders/<render_id>/final.mp4` with a meta that says it was imported:
`edit_id` names the saved edit it was cut from (when known), and there are no
`checks` — muvid did not make it and does not claim to have verified it.
Idempotent: the same bytes under the same id change nothing. A re-import (even of
different bytes) keeps what a caller set on the render — `organise`’s title, tags
and note — and its ref, `cut N` (muvid#299).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.list_candidates(fp, `*`, stride_s=None, limit=50, weights=None, preset='')

The stretches the `weighted` cut could choose, best first (muvid#18 item 3).

Each candidate is a video held over a stretch of the song, with a stable `id`
(`clip@start-end`), its span (`clip_id`, `song_start`, `song_end`) and the
`reward` the cut would earn for it: the same numbers [`score_candidates()`](#muvid.footage.service.score_candidates)
returns for that span. The cut points are the beats, or, with `stride_s`, a regular
grid of that many seconds (never finer than the scores’ own step). `limit` keeps the
best that many (at most as many as an edit may have cuts). Needs current scores
(`score` first) and placed videos. `total` says how many there were before
`limit`.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.looks(fp=None)

The looks a cut can take — camera moves (punch in, slow push, slow pull, pans)
and grades (vivid, black and white, posterize, cartoon) — each with its
`params_schema`. Give one to `set_cut` as `look={"name": ..., **params}`.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.luts(fp=None)

The colour LUTs a look can load, each by the name a look gives it —
`set_cut(look="lut3d=file=<name>")` — with its size (`LUT_3D_SIZE`) and whether
it can be used (`usable`; `problem` says why not), and `total` (the list is
capped). Empty when none are installed. The LUT is found when the edit is rendered, so a name stays valid in a
saved edit wherever the files are kept.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.measure_spans(fp)

Check, stretch by stretch, which parts of each placed video actually match the
song where it is placed, and save what was found (muvid#16).

`align` places a whole video at ONE offset. This listens to it window by window
(slower: about one measurement per 10 s of video) and records, on each video’s
alignment, the stretches that match the song and at what offset each (`spans`) —
for measured and hand-placed offsets alike. `unverified` then names, per video,
the stretches of its placement no span confirms at its offset: the end of a take
that stopped matching, a dropout, another take. Edges are accurate to about
`span_edge_accuracy_s` (the analysis window), and a shorter stretch may not show.

“Cut it for me” then PREFERS confirmed footage over a long unverified stretch
(a measured, not declared, offset); nothing is refused on it, and scoring and
rendering do not read it. Re-aligning or re-placing a video replaces its record,
so measure again afterwards.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.merge_cut(fp, `*`, edit_id, index, into='previous')

Join cut `index` to its neighbour: the neighbour (`into` “previous” or
“next”) takes over its span, so the neighbour’s video must cover it. The joined
cut keeps the neighbour’s video, framing and look. Returns the changed edit.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.peaks(fp, `*`, n=2000)

The song’s waveform, to draw under the timeline: `n` equal slices of the song,
each the loudest moment in it (mono), scaled so the loudest slice is 1.0.

Returns `{duration_s, n, peaks: [0..1, ...]}`; slice `i` covers song time
`i * duration_s / n` to `(i + 1) * duration_s / n`. Kept per song and `n`.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.propose_edit(fp, `*`, strategy='', preset='', weights=None, config=None, save=True, name='', span=None, pace='', style='auto', order='', cut_on='', channels=None, shots=False)

Cut it for me: build an edit of the whole song — or of `span` (`[start_s,
end_s]`, the part of the song the video covers) — from the placed videos, and (by
default) save it as a named edit, without rendering anything.

`strategy` picks how (see `strategies`; default `best_confidence`). Giving a
`preset` (“energetic”/”contemplative”), per-metric `weights` or a `config`
(`lambda_switch`/`l_min_s`/`l_max_s`/`boundary_mode`) selects the
score-driven `weighted` strategy, which needs `score` first.

Returns the `edl` (spans the WHOLE song; spans no footage covers are explicit gap
entries, `clip_id: null`, rendered as black), the `strategy` used, a
`coverage` report naming every uncovered span and every weakly-aligned segment,
`warnings`, and `assemble_refusal` (non-null when rendering it would be refused
because no clip is trustworthy). With `save` it also returns the `edit_id` to
change it (`set_cut` …) and render it (`render`).

**Footage that does not contain the song is cut to the music.** The strategy cuts
only the videos that are recordings of the song (placed confidently by `align`,
or marked `set_has_song yes`); every span they leave is filled from the other
videos and the photos, cut on the song’s beats and bars, each video shown at the
stretch whose picture changes land on the beat (`music` in the reply says how
that went). With no recording of the song at all, the whole song is cut to the
music — no `align` needed. `pace` (`slow`/`steady`/`driving`/`frantic`)
sets how often those cuts come; `style` how the picture changes: `cuts` (hard,
on the beat), `fades` (each starting on the beat), or `auto` (the song’s
choice — fades for a slow song). `order` is how the pictures follow one another:
`taken` (the default) in the order they were taken, so a day reads as it happened
— by the time their files say, upload order for any that say nothing (`music`
reports which) — or `planner`, the montage planner’s reuse order, which ignores
chronology and matches the videos’ liveliness to the sections’ loudness (lively
pictures in the loud parts; `music.affect` says when it applied, muvid#134).
`cut_on` is which beats those cuts land on: `grid` (the default, every n-th beat
on the bar) or `accents` — the same number of cuts, each moved onto the most
accented beat near it (a drum hit, a tabla phrase; muvid#275), for a song whose
accents are what the picture should lock to.
`channels` (muvid#132, default none) weighs more of what the picture does when a
cut picks where in a video to start: `{"subject": w, "camera": w, "faces": w,
"variety": w}` with weights >= 0 (`subject`: a person moving, the part of the
change the camera’s move does not explain; `camera`: a pan or a whip arriving;
`faces`: prefer the stretches with a face on screen, found by OpenCV’s frontal-face
detector, which misses profiles and distant faces; `variety`: prefer the stretch
that shows least of what the cut before showed, by SigLIP image embeddings, which
needs the `variety` extra and its weights cached, refused at the door when
either is missing; SigLIP’s image cosines sit close together, so its `1 - cos`
spreads less than a face share does and may want a higher weight); `shots`
(default false) holds
every cut to its video’s shot boundaries, so none crosses one (measured once per
video, needs the `scoring-shots` extra; without it no cut is held, and `music`
reports no shot boundaries). Both act only on spans cut to the music.
`explain_edit` says why
each cut is where it is.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.propose_promo(fp, `*`, shots, length_s=None, span=None, name='', phrase_bars=0, dissolve_s=None)

Cut a promo: the shots you chose, in your order, each held for a phrase of the
music (a class, a studio, an event — not a music video). Saves it as a named edit.

`shots` is the ordered list of selects, each `{clip_id}` plus optionally
`source_in` (where in the clip, seconds; default: the stretch whose picture
changes land on the beats), `hold_s` (the length it aims at; default 3.5 s),
`min_s`/`max_s` (bounds — a soundbite’s `min_s` is how long the words take),
`role` (your tag: hook, place, instructor, flow, detail, peak, soundbite, calm,
community, close …), `transition` (`cut`/`dissolve`; default: a hard cut,
and a dissolve of about a beat (`dissolve_s` to change it) into a calm, community
or close shot that starts on a phrase) and `sound_db` (the level of its own sound
under the music; default: full for a `soundbite` or `nat` shot, a quiet -8 dB
room bed for the rest). Any clip can be a shot, listened to or not: a promo
shows each from its own in-point and never needs the song in it.

Every boundary lands on a bar line, phrase starts (every `phrase_bars` bars,
default 4) and accented downbeats preferred, each shot as near its hold as the bars
allow and never past the end of its clip. `length_s` makes the video about that
long, ENDING where the song ends (its own ending, no fade) and starting on a phrase;
`span` (`[start_s, end_s]`) sets the window exactly; neither: the whole song.
Refused, with the reason, when the shots cannot fill the window within their holds.

Render it with `render(edit_id=..., sound="song_and_clips")` to keep the videos’
own sound under the music. Returns the saved edit plus `promo`: per shot its
role, place on the song, hold and transition, and the average shot length.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.public_render(fp, meta)

A render record as a HOSTED surface may return it: `video` made relative to the
project (`renders/<id>/final.mp4`) — never an absolute server path; play it by its
`artifact_id`.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.rank_songs(fp)

Which song the videos fit best (muvid#135): every song candidate, and the
project’s song when it has one, ranked by planning the cut to each — nothing is
rendered — on the planner’s own terms: the videos’ picture changing on the song’s
beat, their feel (lively or calm) fitting its loud and quiet parts, the song left
with no picture, and how many times over the footage must be shown to fill it.

Returns `ranking` (best first): each song’s `candidate_id` (`null` for the
project’s own song), `name`, `score` (higher fits better), the measures, and a
`sentence` saying why; `best` names the first. Every video and photo is cut to
the music for the comparison (a video synced to the project’s song is synced only
to that one); the project’s song is cut on its declared beat grid when it has one.
A candidate that IS the project’s song is ranked once.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.redo_edit(fp, `*`, edit_id)

Redo the change `undo_edit` last took back. A new change after an undo
discards what could be redone. Returns the edit as it now is.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.refresh_cover(fp)

Take the project’s cover frame again — from the newest render, else from the
first clip — and register it. Only for hosted projects (`None` otherwise).

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### muvid.footage.service.remove_clip(fp, `*`, clip_id)

Remove one footage video from the project — its stored file and its entry.

Irreversible for the clip (add it again if it was a mistake); existing renders are
untouched. Removal INVALIDATES every measured offset and every footage score, as
changing the song does — the alignment describes the clip set it was measured on —
so run `align` again before cutting. Offsets a person DECLARED for the remaining
clips are kept. An unknown `clip_id` is refused, naming the project’s clips.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.remove_song_candidate(fp, `*`, candidate_id)

Forget a song candidate and its file (the project’s own song is untouched).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.rename_edit(fp, `*`, edit_id, name)

Give an edit a new name — what the edit picker and the renders made from it show.

Only the name changes; the cuts, the span and the edit’s id stay as they are, and
the rename can be undone like any other change. Returns the edit.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.render(fp, `*`, edit_id, canvas='', allow_unreliable=False, annotate=None, should_cancel=None, sound='song', gap_fill='black')

Make the video: render a saved edit onto the canvas, over the clean song.

Slow (minutes of encoding for a full song), so hosts run it in the background. The
video is exactly as long as the part of the song the edit covers (its `span`,
default the whole song; see `set_span`), with the song cut to match and faded out
at the end when it stops early. Gaps render black unless `gap_fill` says
`"hold"` (a freeze of the shot beside the gap) or `"visualizer"` (the song’s
audio-reactive picture); the song plays across them either way. `canvas` (“landscape” /
“portrait” / “square”) re-renders the same edit in another shape; default: the
project’s.

Refused when the edit cuts to a clip whose offset the aligner will not vouch for —
a wrong offset renders a video out of sync with the song (muvid#59) — unless
`allow_unreliable`; fix it with `set_offset` or by changing those cuts. Returns
the render record: `render_id`, `edit_id`, its `coverage`, `ok` and the
`checks` behind it, `warnings` (read them — they are what the render plan found),
and `artifact_id` to play it by when the project is hosted.

`sound` is what you hear. `song` (the default): the clean song alone, as a music
video has it. `song_and_clips`: the videos’ own sound too (people talking, breath,
the room), each cut’s sound from its own stretch, with the song ducked under it where
someone speaks: for a promo, a class or a trip, where the people in the picture are
part of the story. The music stays removable: that render also writes `stems`
(`music`, `clips`, `mix` as wav, and `no_music`, the same video with only the
clips’ sound), listed in the record, so the song can be replaced later without
losing the voices. The clips’ sound is split by each cut’s `sound_db` into
`dialogue` (cuts at -6 dB or more, meant to be heard: raised toward speech level,
with the song ducked under them alone so the speech sits 12 dB over it) and `nat`
(the room under the other shots: a bed that ducks nothing); `clips` is their sum
as mixed. `mix` in the record says how the mix was made.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.renders(fp)

The finished videos, newest first: each one’s `render_id`, speakable `ref`,
the `edit_id` it was made from, its `label`, canvas, `ok`, the number of
`warnings`, and `artifact_id` to play it by when the project is hosted. `sound`
is there when the video carries more than the song.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.replace_edit(fp, `*`, edit_id, edl)

Replace a saved edit’s whole cut list — the power tool for rewriting an edit at
once. The new list is checked exactly as `save_edit` checks one; on refusal the
edit is left as it was. The previous list is not kept.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.require_scorable(fp, `*`, metrics=None)

The alignments a scoring run would use; refuses without a song or an alignment,
or when `metrics` names one nobody registered.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)

### muvid.footage.service.resolve_canvas(fp, canvas)

The render canvas: an explicit per-render override, else the project’s.

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`int`](https://docs.python.org/3/builtins/functions.html#int), [`int`](https://docs.python.org/3/builtins/functions.html#int)]

### muvid.footage.service.run_scoring(fp, `*`, hop_s=0.1, metrics=None, enable_lipsync=None, progress_cb=None, should_cancel=None)

Score every aligned clip and persist the tensor (the engine behind [`score()`](#muvid.footage.service.score),
with the job hooks a background runner passes).

With no `metrics` named and scores that are stale in only SOME metrics (a beat grid
was declared or cleared, muvid#206), only those are recomputed and the current ones
are kept; the reply’s `rescored` lists them. Anything else re-scores in full.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.save_edit(fp, `*`, edl, name='', how_made='by hand', edit_id='', span=None)

Save a cut list as a new named edit.

`edl` is a list of `{song_start, song_end, clip_id}` spans (plus optional
`transition`/`crop`/`crop_end`/`look`/`look_time_varying`), in the same
form `get_edit` returns and `propose_edit` produces. Holes are filled with gap
entries; the list is checked (order, overlap, every span inside its clip’s coverage)
and refused with the reason if it does not hold. `edit_id` fixes the id (an
existing one is refused — use `replace_edit`). `span` (`[start_s, end_s]`)
makes the edit cover only that part of the song — its render is that long, the song
cut to it; default the whole song. Returns the saved edit.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.score(fp, `*`, hop_s=0.1, metrics=None, should_cancel=None)

Look at the footage: score every placed video, on the song’s own timeline —
picture quality and how its movement sits on the beat — and save the curves.

Slow (it decodes every clip), so hosts run it in the background. Needs a song and an
alignment. Every core metric is computed; weighting happens later, when cutting, so
re-weighting never re-scores. The lip-sync tier is off unless the operator enabled
it. Returns what was scored and what was skipped (and why).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.score_candidates(fp, `*`, candidates, weights=None, preset='')

How well each candidate stretch of a video scores — to choose between takes.

`candidates` are `{clip_id, song_start, song_end}` spans on the song timeline
(seconds), up to as many as an edit may have cuts. Each answer repeats its own span
(match by span, never by position) with `composite` — the mean of the weighted
blend of the scores over the frames where a weighted metric was measured, `null`
when none was — `measured` (the fraction of the span’s frames that were), and
`metrics`, each metric’s mean normalised score over its measured frames (`null`
where it was never measured). Nothing measured is not a low score, so read
`composite` with `measured`.

`reward` is what the `weighted` strategy itself would earn for the span (its own
arithmetic — an unmeasured frame counts 0, a clip no alignment vouches for is
demoted, so is a long stretch its measured spans do not confirm (muvid#16), a span
past the longest shot is penalised), so ranking by it ranks takes
as the selector does; it is `null` where the selector could never choose the span
(the clip does not cover all of it, the span holds no grid frame, or no weighted
metric is in the scores). `reliable` says whether the clip’s alignment is vouched
for and `coverage` how much of the span its placement covers; both are `null`
for a video with no place on the song (one cut to the music). The selector’s
`config=` overrides are not taken here; `weights` / `preset` are.

`weights` / `preset` as for `scores`; the reply’s `weights` says which
applied. Needs current scores (`score` first). A span off the song, or a video the
scores do not hold, is refused.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.scores(fp, `*`, clip_id='', metrics=None, max_points=1500, weights=None, preset='', raw=False)

The saved footage curves — for the lanes under each video, and for inspection.

- no `clip_id` → a SUMMARY (metrics, per-clip coverage, beats, tempo, the decimated
  `selection_margin` — `null` where fewer than two covering videos were
  measured — grid geometry) — bounded, safe as the default;
- `clip_id` → that clip’s curves (values as `null`-masked arrays, decimated to
  `max_points` per metric) and its `composite` lane: the weighted blend the
  `weighted` strategy ranks by, `null` where no metric could be measured.

`weights` / `preset` choose the weighting the composite and the
`selection_margin` are computed under — pass the ones you will cut with, so the
margin you read is the one the edit will see (default: the strategy’s defaults);
the reply’s `weights` says which applied. `raw` also returns each metric’s
un-normalised values (`null` where not measured), so a tooltip can show the real
number beside its score.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.set_beat_grid(fp, `*`, tempo_bpm=None, first_beat_s=None, beats=None, beats_per_bar=4, first_bar_beat=0)

Tell it where the beats are, when the automatic estimate is wrong for this song.

Give EITHER `tempo_bpm` (with `first_beat_s`, default 0: a steady grid, a beat every
`60 / tempo_bpm` seconds to the end of the song) OR an explicit list of `beats`
(seconds, ascending) for a song that drifts. `beats_per_bar` (default 4) and
`first_bar_beat` (which beat, counting from 0, starts the first bar — the beats before
it are a pickup, bar 0) number the bars.

It is recorded as `source: "declared"` and returned by `beat_grid` from then on;
re-estimating never replaces it (`clear_beat_grid` forgets it). The cut-to-the-music
planner, `explain_edit`, `fit_to_beat`, the `weighted` strategy’s beat snap and
footage scoring use it: the beat-derived metrics scored before it are stale (the
others stay current) until `score` runs again, which recomputes only them — and
they are current again if the grid is cleared; `scores_stale: true` says so. A grid belongs to the
song it was set for: with another song set it does not apply (and comes back if that
song is set again). Returns the grid like `beat_grid` does (without the song’s shape; read
`beat_grid` again for it), plus `changed`.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.set_cut(fp, `*`, edit_id, index, clip_id=None, song_start=None, song_end=None, look=None, look_time_varying=None, slip_s=None, rate=None, source_in_s=None)

Change one cut of a saved edit (`index` is its position in `get_edit`’s edl).

- `clip_id`: show another video over this span (`""` makes it a gap). The new
  video must cover the span. Its framing (`crop`) is dropped, since it was chosen
  for the old video’s frame; its `look` is kept. A video cut to the music (or a
  photo) is shown from its start; a video with the song in it, where it was filmed.
- `song_start` / `song_end`: move the cut’s boundaries. The neighbouring cut’s
  boundary moves with it, so the edit stays one continuous timeline; a move that
  would swallow a neighbour whole is refused (join them with `merge_cut`).
- `look`: a NAMED look from `looks` — `{"name": "slow_push", "zoom": 1.08}`,
  compiled for this cut’s length and the project’s canvas and kept on the cut as
  `look_spec` (with every parameter’s value) so it can be shown and changed —
  or, for power users,
  one raw ffmpeg filter chain (allowlisted; set `look_time_varying` for one that
  moves). `""` removes it.
- `slip_s`: show a slightly different moment of the same video over the same
  span — `0.1` reads the footage 0.1 s later — to put a dancer’s moves on the
  beat where the clip’s alignment is right overall but a little off here. At
  most one beat either way (`SLIP_MAX_S`); `0` removes it. A new video
  (`clip_id`) starts unslipped.
- `rate`: play this cut’s video a little faster or slower — `1.03` shows 3 %
  more footage over the same span, so the moves run 3 % faster (the song is never
  touched). Within `1 +- RATE_MAX_DEV`; `1` removes it. The video must hold the
  footage the cut then reads. A new video starts at speed 1. The speed is relative
  to the video’s own clock: on a video whose drift is stored (`correct_drift`),
  `1` already plays it at that clock, in sync, and `1.05` plays 5 % faster than
  that (`1.047` real time on a clock of `0.997`).
- `source_in_s`: for a cut to the music, which part of its video it shows — the
  second of the video it starts at (`40` shows the part 40 s in). Moved as far as
  the video allows (the cut’s footage, and the blends around it, must stay inside the
  video) and the reply’s `source_in_clamped` says when it was. Resets `slip_s`.
  Refused for a video with the song in it (its moment is its place on the song: use
  `slip_s`; a video nobody has listened to yet counts as cut to the music) and for a photo, which is shown whole.

Parameters left out are unchanged. The changed edit is checked and saved; returns it.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.set_has_song(fp, `*`, clip_id, has_song)

Say whether a video has the song in its own sound — overriding what listening found.

`"yes"`: it is a recording of the song (a concert, a dance); it is synced to the
song and never cut freely to the music. `"no"`: it is not (a day out, b-roll); it
is always cut to the music. `"auto"` (the default) believes the listening: a
video `align` placed confidently is synced, any other is cut to the music. A
photo is always cut to the music. Like a hand-placed offset, the choice survives
listening again. Takes effect at the next `propose_edit`.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.set_offset(fp, `*`, clip_id, offset_s)

Place one video on the song BY HAND: the song time at which the video’s own
first frame plays (negative = the video starts before the song does).

Use it when `align` gets a clip wrong — on long, repetitive songs it can land a
whole chorus away (muvid#59) — or when you already know the offset. The offset is
recorded as `source: "declared"` and trusted for rendering (a person vouched for
it); how much of the song the clip covers is computed from the two durations.
`align` keeps it unless told otherwise. Changing an offset makes the footage
scores stale, so they are dropped.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.set_song(fp, `*`, path, ext='', filename='', duration_s=None, notice='', link=False, source_url='')

Set the project’s song — the clean master every video is aligned to and whose
audio the finished video uses. Replaces any previous song.

The file arrives from the host (an upload): `path` is where the host put it and
`filename` its original name, so the song keeps its name and extension; it is
copied into the project, so the host may delete its copy afterwards.
Replacing the song THROWS AWAY every clip’s offset and every footage score, because
they were measured against the old song — re-run `align` afterwards. Size- and
duration-capped.

Returns `song_duration` (seconds), the stored `song` (name, and the
`artifact_id` to play it by when the project is hosted), whether an alignment
was dropped, and its `asset_id` (the file’s SHA-256: pass it as `asset_id` to
bind this very song into another project without fetching it again, muvid#22).
`link` is the host’s: `path` is a file already stored in another of the
caller’s projects, so the song is a hardlink of it, not a second copy.
`source_url` is the host’s too: the page link a song’s audio was taken from, kept
beside its copyright `notice` (muvid#333).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.set_song_sequence(fp, `*`, candidate_ids, crossfade_s=None)

Record the songs the footage is to be cut to ONE AFTER ANOTHER (muvid#136): the
song candidates, in order, each blending into the next over `crossfade_s` seconds
(default 2; never more than half the shortest song, as `song_sequence` reports).
Two songs or more, each named once; an empty list forgets the sequence. This only
records the order: nothing is aligned, scored or rendered, and the project’s own
song is untouched until `use_song_sequence` makes the sequence the song. Removing a candidate takes it out of the sequence.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.set_span(fp, `*`, edit_id, start_s, end_s)

Choose which part of the song the video covers — where it starts and ends.

**Trimming loses nothing.** The span is a window on the edit, not a cut of it: every
cut is kept whole, and only what is RENDERED is limited to `start_s`..\`\`end_s\`\`
(the song cut to match, faded out at the end when it stops before the song does;
cuts across an edge are shortened in the render only). Widening the span again —
`start_s=0` and `end_s` = the song’s length is the whole song — brings back
exactly what was there. Returns the edit, with its `span`.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.song_sequence(fp)

The song sequence (muvid#136), or `{"songs": []}` when there is none: each
song’s `candidate_id`, `name` and `duration_s` and where it sits on the joint
timeline (`span`), the `crossfade_s` in effect, the whole `duration_s` and the
ffmpeg `audio_filtergraph` that joins the songs. `in_use` says the project’s song
is this very sequence, joined (`use_song_sequence`). Nothing is measured or
rendered.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.split_cut(fp, `*`, edit_id, at_s)

Split the cut playing at song time `at_s` into two cuts of the same video.

The two halves keep the cut’s video, framing and look; a moving framing (a pan) is
divided where it was at `at_s`. Refused on a boundary (nothing to split). Returns
the changed edit; `changed` is the index of the second half.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.status(fp)

Where the music video stands: the song, the videos and where each sits on the
song, the saved edits, the finished videos, and the next useful step.

`aligned` lists the clips that have an offset; `alignments` says for each one
whether the offset was `measured` (by `align`) or `declared` (`set_offset`)
and whether it is trusted for rendering (`reliable`). `renders` is newest first
(the same rows `renders` gives — no server paths). `song_candidates` are the
songs it could be cut to instead (`add_song_candidate`; no server paths), so a
screen can list them without a second read.
`next_step` names the operation that moves the project forward and why.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.strategies(fp=None)

The ways to cut on offer — the selection strategies `propose_edit` accepts
(`weighted` reads the footage scores; the rest use only the alignment), with
`titles`: each one’s name in words, for a screen to label it with; and the
`presets` (`{name: {title, description}}`, in order) that
`propose_edit(preset=…)` and `scores(preset=…)` accept — a feel, so the cut and the scores a person reads
rank the same way.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.subsegment(fp, `*`, clip_id, song_start, song_end)

Which part of one video plays under a stretch of the song. Reads only.

Give the `clip_id` and the song time you care about (`song_start` to `song_end`,
seconds); the answer is that stretch in the video’s OWN time (`clip`), so a caller
can look at, trim or re-measure just that part. Both come back labelled
(`song` / `clip`, each `{start, end}`) so the two clocks are never confused.
It uses the saved alignment (run `align_footage` first) and is a pure translation
by the video’s offset: it refuses, naming the requested and the valid interval, a
stretch the video does not cover. It says nothing about how well the video matches
the song there (see `reliable` and `support` on the alignment).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.timeline(fp)

Which videos cover which spans of the song (overlaps shown), from the saved
alignment — the map for choosing what to cut to. Run `align` first.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.undo_edit(fp, `*`, edit_id)

Undo the last change to a saved edit (a cut changed, split, joined, the span, a
whole replacement — by a person or by the assistant). Returns the edit as it now
is; `redo_edit` puts the change back. Up to 100 changes are kept per edit.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.use_song_candidate(fp, `*`, candidate_id)

Make a song candidate the project’s song (`rank_songs` says which fits best).
Exactly as `set_song` with that file: the previous song is REPLACED and every
clip’s offset and footage score measured against it is thrown away — add the
previous song as a candidate first to keep it to come back to. The candidate stays
a candidate.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.service.use_song_sequence(fp)

Join the song sequence (`set_song_sequence`) into one audio file, each song
blending into the next, and make it the project’s song (muvid#136). Everything then
works on the whole: videos are listened to against it, `render` lays it under the
picture, and where no video carries the song `propose_edit` cuts each song’s
stretch on that song’s own beat, giving each its own share of the footage, with a
picture transition at each boundary.

As `set_song` does, this REPLACES the previous song and throws away every offset
and footage score measured against it: run `align` again. The joined length is
capped like any song’s. Returns what `set_song` returns, plus `sequence`.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)
