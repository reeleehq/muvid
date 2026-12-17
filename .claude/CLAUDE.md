# muvid — agent & contributor guide

`muvid` makes music videos. It is **four parts** — the "two independent halves" line in
`README.md` and `muvid/__init__.py` predates the footage genre and is stale. Read this
table before touching anything:

| # | part | entry points | state | status |
|---|---|---|---|---|
| 1 | **Visualizer** — ffmpeg-only, deterministic, no AI, no network | `muvid/visualize/`, nw genre `music_visualizer` (`muvid/genre.py`) | stateless | shipped; `yb` publishes through it |
| 2 | **Footage assembly** — align N phone recordings of ONE song, score, select, EDL, assemble | `muvid/footage/` — the operations are `muvid/footage/service.py` (the SSOT); `muvid/genre_music_video.py` (nw genre + its `nw.GenreOp` catalogue); `muvid/mcp/footage_tools.py` + `scoring_tools.py` (MCP transport); `muvid/production.py` (`muvid.Project`, host-placed); `muvid/importing/` | **stateful, on disk** | shipped; **the active workstream**; serves live connector traffic |
| 3 | **Full-AI narrative pipeline** — transcribe → align → cast → environments → script → render → compose | `muvid/facade.py`, `muvid/renderers/`, `muvid/lyrics.py`, `muvid/align.py`, `muvid/script.py`, `muvid/compose.py` | project folder | works end to end; **not** an nw genre; the shrink-toward-nw candidate (issue #4) |
| 4 | **Subgenre plugins** — the surface for "another kind of video", by muvid or anyone. Ships three: **`lyric-video`** (measured word times → treatment → computed scene → ASS or browser render), **`choreo`** (audio only → per-band onset events → objects with persistence, Fischinger/"Star Guitar" visual music, numpy→ffmpeg), **`montage`** (a pool of stills/clips → a planner on the beat grid with a reuse policy → one ffmpeg graph) | `muvid/subgenres/` (the surface), `muvid/lyricvid/`, `muvid/choreo/`, `muvid/montage/`, `muvid/genre_lyric_video.py` + `muvid/genre_subgenres.py` (nw bridges), `muvid/mcp/lyricvid_tools.py` + `subgenre_tools.py` | stateless | shipped; `lyric-video` has the first COSTED tool; `choreo` and `montage` are discovered purely through their entry points — nothing in muvid names them |

Parts 1, 2 and 4 are registered nw genres served over MCP. Part 3 is standalone (CLI +
`.claude/skills/muvid/` + the local FastAPI UI).

### Part 4 is also the plugin surface — read this before adding a fifth part

`muvid/subgenres/` is the answer to "another kind of video", **by anyone**. Three things
about it are load-bearing and easy to undo by accident:

- **It sits BELOW `nw.Genre`, not beside it.** `nw` already owns the cross-package
  catalogue and has no plugin hook; a second registry of "a kind of music video" would
  fight it over slugs, directories and the MCP surface. A subgenre is bridged UP by
  muvid — `muvid/genre_subgenres.py` registers one `nw.Genre` per installed subgenre
  with the manifest's examples as Templates (`params={"subgenre": slug, ...}`), and
  `muvid/mcp/subgenre_tools.py` gives every one of them a free, SSRF-guarded,
  schema-validated `render_subgenre` transport — so a third-party plugin depends on
  `muvid` alone and never imports `nw`. `lyric-video` is bridged by hand
  (`genre_lyric_video.py`, archetype Templates) and the generic bridge defers to it:
  it runs LAST in `muvid/genre.py` and skips any slug already registered, because
  `nw.genres` refuses a collision and has no `replace=`.
- **The entry-point value is a MANIFEST, not a renderer** (`muvid.subgenres.Subgenre`,
  entry-point group `muvid.subgenres.v1`). Listing every installed subgenre imports no
  rendering code, which is what lets an LLM or a UI choose among a dozen of them without
  paying for a dozen dependency trees — and lets one broken plugin be a recorded error
  instead of a dead catalogue. Keep manifest modules stdlib-only.
- **The renderer is handed paths and primitives, never a `MusicVideoProject`.** A plugin
  coupled to muvid's project schema turns every schema change into a breaking plugin-API
  change (Sphinx's `app`, MkDocs' `config`, Datasette's `datasette` are the cautionary
  tales). A plugin needing more asks through a narrow accessor, and that request becomes
  a visible API change.

`muvid.subgenres.testing.check_subgenre_conformance` is the conformance kit a plugin
author runs; keep it honest, because it is the only thing standing between a
third-party plugin and a support request.

**The `lyric-video` slug is hyphenated, knowingly** (see "The slug trap" below): it
was chosen when the visualizer slug was still `music-visualizer` (renamed in #189; this one stays), and it is a persisted
path segment and a live connector contract value from the day it ships.

### The contract (`muvid/contract/`) — the shapes other languages test against

`muvid.contract` holds JSON Schema (draft 2020-12) and golden fixtures for four documents: **Scene** (the compiled `muvid.lyricvid.scene.Scene`, float seconds), **Look** (the lyric production settings plus the karaoke dials), **Bundle** (the content-addressed parts of one item, with provenance) and **Job** (a runner's request and result). A TypeScript package (the browser drawer, an app) tests against the same files, so a shape change is one visible change to a schema and its fixtures. Four rules:

- **The Look schema is GENERATED** from `stages.LYRIC_PRODUCTION_SCHEMA` plus `contract/look.py`'s `KARAOKE_DIALS_SCHEMA`; the checked-in `look.schema.json` must equal `look_schema()` (regenerate with `muvid.contract.write_schemas()`). Never hand-edit it.
- **The Scene schema is pinned to the dataclasses** both ways (a field added to `Cue`/`Canvas`/`Scene`/`Typography` fails the suite until the schema says it), and the scene golden is compiled from stored inputs: after an archetype change, regenerate it with `tests.test_contract._regenerate_scene_fixtures()` and read the diff.
- **Fixtures are invented**: this repo is public. No real song, no person, no local path.
- **A bundle never records where a file sits on one machine**: `part_for_file` writes `path` only under its `root`, and the schema refuses an absolute or `..` path.

`muvid karaoke make` (`muvid/lyricvid/karaoke.py`) is the first producer of a Bundle and consumer of a Look. It is a thin caller of `lyricvid.pipeline.render` (timing measured first, on the vocal stem, and handed in as a saved timing), never a second render path. It REFUSES a Look that sets anything outside `karaoke.HONOURED` away from its default (the audio dials are applied upstream, muvid#158), rather than render a video that silently ignores them.

**A `background` reaches ffmpeg's demuxer, so it is guarded twice** (muvid#457, muvid#461). At the fetch it is `x-muvid-kind: visual`, the one STRICT kind: graze's check passes bytes it does not recognise, and the shapes that matter are exactly those (an HLS playlist, an ffconcat list) plus one it calls an image (an SVG, which can name other files), so `_fetch._visual_checked` admits only a recognised image or video and refuses markup. At the render, `render_ass` probes with `-protocol_whitelist file` and accepts only the demuxers in `BACKGROUND_DEMUXERS` (named still demuxers, never `*_pipe`, since `svg_pipe` is one) and the codecs in `BACKGROUND_CODECS` (`image2` picks its decoder by extension). Loosen either and the other is the only guard left.

**Backgrounds are a seam of their own: `muvid/backgrounds/`** (muvid#468). Renderers only ever see concrete kinds; `materialize` makes any of them into what the burn takes (a colour or a file), rendering `kenburns`, `clips` and a trimmed or play-once `video` as a **montage `Plan`** through `montage.render.render_plan`, never a second ffmpeg graph. Burns owns the camera path (`burns_path`, sampled into montage keyframes); `wander` is used only when the installed burns's `ken_burns_path` takes a `seed` (a capability check, never an `except`: an error inside burns's wander is burns's bug and must surface). A `source` background is resolved first, by `resolve_background`, through three registries (providers, terms, select), into a `clips` plan returned as data. Four things that are easy to undo:

- **muvid adds no scraper.** Search is `illustration`'s (`muvid/backgrounds/providers.py` maps provider names to its sources and turns hits into candidates, `prepare` calling `illustration.resolve` only for the candidates actually tried). Do not pass illustration's `min_duration`: it drops every hit without a recorded length, which is every Internet Archive film; the provider drops only hits KNOWN to be too short, and the probe measures the rest.
- **A fetched file is checked twice**, as a strict `visual` at the fetch and by `probe_background`'s allowlist, like a remote lyric background (muvid#461). A candidate failing either is skipped and named in `notes`; one provider failing never sinks the song.
- **A shot is filled until covered, and a video window is what it shows plus one crossfade** (half for the song's first clip). The clips renderer reads its blends from inside each clip's `[in, out]` and starts the list again when it runs short, so a window exactly as long as its shot, or one video shorter than its shot, replays the first clips at the end and shifts every later section against the lyrics (measured in review: 6.4 s early from one 4 s clip). A clip under `MIN_CLIP_S` is passed over while a shot still has that much to fill.
- **A treatment's own background colour beats the black default.** Black applies when the Look names a background (`none` included) or the treatment has none; otherwise the paper look rendered dark text on black.
- **Notes are scrubbed of local paths** (`_scrub`): they are written into the plan, a bundle part shared with the video. And only a source's trouble is skipped (`OSError`, `ValueError`, `SourceError` from illustration's `ProviderError`, `FfmpegError`); any other error from a provider is a bug and raises.
- **Every ref of a plan is under the plan's folder.** Fetched files go to `<stem>.media/`, and folder-provider files are hardlinked there (copied across filesystems), because a Look ref may not be absolute or contain `..`.

### One level down, the archetypes are a registry too — `calligram` is the newest

Inside part 4, `muvid.lyricvid.scene.register_archetype` is the open-closed seam, the
same house idiom as `register_visual` / `register_aligner` /
`register_selection_strategy`. A new look is a function plus an entry in
`muvid.lyricvid.spec.ARCHETYPES` — the closed vocabulary a model is allowed to choose
from — never a branch and never a fork. `python -m muvid.lyricvid vocabulary` prints the
list off the code, so it cannot drift from what the renderer supports — read it there
rather than pinning a count here. At the time of writing: `one_word_centred`,
`stacked_lines`, `karaoke_wipe`, `concrete_page`, `calligram`, `shape_fill`,
`text_on_path`, `scatter`.

**`calligram`** turns each lyric line into a **slanting streak of upright letters**, one
letter per grid slot, the streaks fanning open as they descend — the Apollinaire *Il
pleut* construction, where the run of the text itself makes the picture. It exists
because the archetype that looks like it should already cover that does not:
`concrete_page` lays each line out as a **centred horizontal row** and cannot slant,
indent or shape anything, and `muvid.lyrics.parse_lyrics_md` strips leading whitespace, so
a hand-drawn ASCII layout pasted into `lyrics.md` is flattened twice and comes out as
centred rows (muvid#109). The parse now *says* so: lines indented differently from one
another raise a `ShapedLyricsWarning`, and `parse_lyrics_md(md, preserve_indent=True)`
keeps the indentation in `LyricLine.text` (no archetype reads it yet). The default output
is pinned byte for byte by `tests/data/lyrics_parse_golden.json`, recorded before the
change, because a live pipeline renders through this parser daily — do not "fix" the
default. (`text_on_path` is not a third
option either — it is a hardcoded sine arc and ignores `shape` entirely.) All of
`calligram`'s geometry is in row-pitch units and fitted to the frame last, so the shape is
identical at any resolution, and its `slants` / `head_offsets` are shape parameters rather
than coordinates, which is what keeps it inside the skill's no-coordinates rule. The art
direction is `muvid-lyric-video`'s; this is only the registry fact.

**A general text/typography animation layer does not belong here.** muvid's archetypes
are lyric-video *layouts* computed from measured word times — a narrow closed vocabulary,
deliberately. Glyphs as first-class animatable objects (arbitrary easing, per-glyph
transforms, a scene graph over text, of which this fan is one preset) is `an`'s to build
— the same package `renderers/animation.py` already bridges to — and is proposed as
**reeleehq/an#155**. If that lands, `calligram` should collapse into a thin caller of
it rather than stand as a second implementation; do not grow a second layout family
here.

**Known gap (muvid#108) — `concrete_page` + `persistence: "dim"` is a silent no-op under
the default renderer.** That pairing signals the dim→bright handover through
`Cue.extra["ignite_at"]`, which only `render_web` reads; the ASS backend implements only
the opposite ramp (`dim_from`, bright→dim). So under `ass` the page comes up bright at
frame 1 and never ignites — no error, no warning, which is the plausible-artifact shape
the rest of this file keeps being about. `calligram` is unaffected: it emits the same
handover as an overlap of two cues, which both backends already understand. The
workaround is `--renderer web`; the fix is teaching the ASS compiler `ignite_at`.

## Start here (AI-first)

Skills in `.claude/skills/` (there are no agents in this repo):

- [`muvid`](skills/muvid/SKILL.md) — drives **part 3**, the eight-stage narrative
  pipeline, interactively. It is also the **router**: it opens by asking which half of
  muvid the user wants, so a lyric-video or calligram request does not get walked into
  `muvid init`, and it says where a song comes from when the user has none.
- [`muvid-visualize`](skills/muvid-visualize/SKILL.md) — **part 1**: render/tune a
  visualizer, add a visual, verify a render.
- [`muvid-choose-footage-segments`](skills/muvid-choose-footage-segments/SKILL.md) —
  **part 2**: the score MENU, the song-time data model, the two-consumer principle,
  the selection strategy. Read this first for footage work.
- [`muvid-score-footage`](skills/muvid-score-footage/SKILL.md) — **part 2**: the
  per-metric scoring recipes and the licence boundary.
- [`muvid-lyric-video`](skills/muvid-lyric-video/SKILL.md) — **part 4**: choosing an
  archetype (including `calligram`, for a concrete poem whose shape is the point), reading
  `timing_measured` before trusting word sync, and the rule that no agent ever writes a
  coordinate or a timestamp. Unlike the others this one is a
  **shipped** skill: the real files live in `muvid/data/skills/` so they reach a wheel,
  and `.claude/skills/muvid-lyric-video` is a symlink to them.

The rest of this file is the contract those skills rely on.

## Capabilities muvid does not have

muvid renders video out of inputs it is handed. Three things an agent working here
will reach for belong to sibling packages, and inlining any of them is the wrong
move — they are what the *caller* runs, not what muvid imports. None is a declared
dependency, in any extra, and none should become one.

| you need | package | its skill |
|---|---|---|
| **a song** — the user has a poem, lyrics or an idea, and no audio | [`arioso`](https://github.com/thorwhalen/arioso) (`$PP/t/arioso`) | none shipped; the working snippet is in `muvid-lyric-video`, under "You need a song first" |
| **the geometry of a printed page** — per-word bounding boxes off a scan | [`ocracy`](https://github.com/thorwhalen/ocracy) (`$PP/t/ocracy`) | ships at `ocracy/data/skills/ocracy/`, so it may not appear in an enabled-skill list |
| **a song from a video or music PAGE link** (`set_song(url)`, muvid#274) | [`yb`](https://github.com/reeleehq/yb) `>=0.1.28` with `yb[download]` | soft import in `muvid/mcp/_audio_link.py`, in no extra; an older yb (no `AudioSourceError`) is refused — it fetches around muvid's SSRF guard |
| **publishing the result to YouTube** | [`yb`](https://github.com/reeleehq/yb) | ships at `yb/data/skills/music2video/`, ditto — reached from `muvid-visualize` |

- **`arioso`** is a facade over 14 AI music-generation backends, Python library only —
  there is no CLI. `audio` is muvid's one hard precondition at both doors (the narrative
  pipeline's `init`, and every subgenre's one required input) and muvid cannot satisfy
  it. Four backends sing lyrics you supply — `sunoapi`, `elevenlabs`, `udio`, `yue`; on
  the other ten `lyrics=` is dropped **silently**, with no warning, so a poem handed to `musicgen`
  comes back as a tune with none of the poem in it. Passing `lyrics=` to Suno also
  switches it into custom mode, where the API documents `title` and `style` as required
  while the adapter writes `title` only when one was passed — so pass `title=` and
  `genre=` alongside `lyrics=`. It spends money and has **no `estimate()` and no cost
  gate**, so the conjunctive-gate rule below does not reach it: quote the call yourself
  before making it.
- **`ocracy`** is a facade over ~17 OCR engines (default `tesseract`) returning a
  normalized `OcrResult` with per-word boxes and confidences — which is how you measure a
  real printed page into `calligram`'s `slants` / `head_offsets`, or threshold a scan into
  a `shape_fill` `mask_image`. Two traps, both of the reports-nothing-and-looks-fine kind
  this file keeps warning about: each backend emits exactly **one** granularity, so
  `.words` is empty on `easyocr`/`rapidocr`/`paddleocr`/`ocrmac` and `.lines` is empty on
  `tesseract`; and its ledger's `bounding_boxes` flag **over-reports** — the
  `claude-vision`, `mathpix` and `mistral-ocr` adapters all end in `OcrResult.from_text()`
  and return `blocks == []`.

## Part 2 — the footage genre (where the work is)

One fixed clean song + N clips, each a *different-device* recording of that same song.
Pipeline: `align → score → select → EDL → assemble`.

| module | owns |
|---|---|
| `muvid/footage/align.py` | thin over `mixing.audio.align_clips_to_reference`; per-clip `offset_s`, `confidence`, `support`, `coverage`, `overlaps`; re-exports `edl.vouches_for` (muvid#59) |
| `muvid/footage/edl.py` | `FootageAlignment`, `EdlEntry`, `AssemblyCut`, `ExcludedSpan`; `fill_gaps`, **`validate_edl`** (the ONE gate), `exclude_unvouched` (the auto path's recovery — a transform, not a second gate), `derive_cuts` (the ONE place `clip_in = song_start - offset_s` is derived) |
| `muvid/footage/strategy.py` | the `SelectionStrategy` registry — `best_confidence` (`DEFAULT_STRATEGY`), `longest_take`, `fewest_cuts`, plus `weighted` registered **lazily** so `import muvid.footage` stays numpy-free; `trust.TRUST_TIERS` is where every strategy ranks trust above its own metric (muvid#88, muvid#255) |
| `muvid/footage/select_score.py` | the `weighted` strategy: beat-snapped semi-Markov Viterbi over the score tensor |
| `muvid/footage/scoring/` | `grid.py` (`ScoreTrack`/`ScoreTensor` + resample + robust-normalize + `.npz` persistence), `frames.py` (ONE decode pass per clip), `quality.py`, `motionbeat.py`, `segment.py`, `lipsync.py`, `orchestrator.py` (`score_project`) |
| `muvid/footage/assemble.py` | three bounded stages (one ffmpeg per cut → concat demuxer stream-copy → mux) — memory O(1) in cut count |
| `muvid/footage/gap_fill.py` | the assembler's `gap_fill` seam: what a gap entry SHOWS (`black` default, `hold` = a cut at `rate=0` on the neighbouring shot, `visualizer` = the song's own visual rendered per gap); the song plays across gaps whatever fills them |
| `muvid/footage/promo.py` | the promo cut (`service.propose_promo`): caller-chosen shots in order, boundaries on bar lines by DP (phrases and accents preferred, holds near target, never past a clip's end); research in `misc/docs/research/general/promo_video_editing_and_music.md`; skill `muvid-promo` |
| `muvid/footage/sound.py` | `render(sound="song_and_clips")`: the clips' own sound as a stem cut for cut with the picture, the song ducked under it (`mixing.audio.duck_audio`), stems + a `no_music.mp4` so the music stays replaceable |
| `muvid/footage/workspace.py` | `FootageWorkspace` / `MusicVideoFootageProject` — the stateful on-disk project |
| `muvid/footage/lacing_bridge.py` | project ⇄ lacing standoff annotations for the multichannel editor |
| `muvid/downloads.py` | `claim()` / `resolve()` — muvid owns *resolution*, the connector owns *transport* |

**Invariants that already cost us a bug each — do not relax them:**

- **A source is never removed by a measurement.** A clip that does not overlap the song
  is recorded with `overlaps=False`, never omitted (`footage/align.py`, `edl.py:40-43`).
- **An offset nobody vouches for is a REFUSAL, not a number** (muvid#59). A wrong offset
  is the one failure that does not present as one: `derive_cuts`, every score track and
  the assembled mp4 are all built on it, nothing re-measures it, and the result is a
  complete plausible video silently out of sync with the song — three clips of one real
  shoot came back 83 s, 174 s and 83 s wrong, each reported at a low-but-unalarming
  confidence and each handed straight back with `overlaps=True`. So `edl.vouches_for`
  is the ONE place the verdict is reached (defined beside the record it judges and the
  gate that enforces it; re-exported from `align.py`), it rides on the record
  (`FootageAlignment.reliable` / `.support`), and `validate_edl` refuses with
  `UnreliableAlignmentError` unless the caller says `allow_unreliable=True`.
  **Do not overclaim this as the budget gate's "unknown must force approval".** It is
  not: where `support` was never measured, `vouches_for` falls back to the confidence
  coefficient — the same instrument muvid#59 was filed about, which catches two of that
  shoot's three wrong offsets and misses the third.
  Since the **`mixing>=0.0.51`** floor that fallback is narrow: the estimator fits its
  window per clip and GRADES each window's evidence, so a vote is held and readable for
  everything except a clip too short for two windows. `support is None` means only that.
  **The gate is `support > 0.5` AND `margin > 0`, and it needs both** — plus, since muvid#251, a third term that can only REFUSE: the song fingerprint (`mixing.audio.fingerprint.contains_song`, judged under `edl.SONG_THRESHOLDS`, calibrated on this shoot; env `MUVID_FOOTAGE_SONG_*`) saying the song is **absent** refuses an offset the vote vouched for, and also makes the clip b-roll (`heard_the_song` False). "contains" and "undecided" change nothing; whether a "contains" may RESCUE a refused offset is the user's decision, muvid#330 — do not add it without that answer. The refusal is explained (`song_verdict`/`song_reason` on the `unreliable` and status rows). `MIN_SUPPORT` is
  a ceiling-of-ballot-only-evidence threshold (a window contributes 1.0 when its own
  argmax reached the offset, at most 0.5 when it was merely on the ballot, so at exactly
  0.5 nothing found it unaided). `MIN_MARGIN` is the SEPARATOR — the same tally minus
  the tally at the best offset outside tolerance — and it is the quantity muvid#59 was
  actually made of, since near-ties (0.993/0.989/0.987) are invisible to any fraction
  that ignores the runner-up.
  **The measurement that nearly went wrong is the one to remember.** On 24 correct real
  alignments against six pure-NOISE clips, `margin > 0` alone scored 24/24 and 0/6 where
  `support > 0.5` scored 18/24 — so dropping the floor to 0.25 looked strictly better.
  It is not: every wrong case in that set was noise, and **none was an ALIAS** (a
  bar-multiple repeat), which is the case this issue is about. On a tiled fixture a 10 s
  clip lands on a repeat 7.97 s out with **support 0.487 and margin +0.115 — both
  positive**, so a 0.25 floor vouches for it while 0.5 refuses it. A second repeat at
  14 s IS caught (margin −0.349), so margin catches some aliases and not others.
  Across both sets: `support > 0.25 and margin > 0` → 11/11 real correct, 0/6 noise, but
  **1 of 2 repeats admitted**; `support > 0.5 and margin > 0` → 5/11, 0/6, **0 of 2**.
  The floor is load-bearing on repeating references. It costs six correct short clips
  (support 0.30-0.38) and that is the safe direction — a refusal is visible and
  recoverable, a repeat rendered as if true is not. **If you re-run this, make sure the
  set contains aliases and not only noise; that omission is what nearly lowered it.**
  **Do not add a window-based guard back.** An earlier revision refused to read a support
  from a fitted window; measured, that guard routes short clips to the confidence
  fallback and VOUCHES for four of six pure-noise clips (0.017-0.173 against a 0.1
  floor), where reading the graded support refuses all six. Grading is what made a fitted
  window usable — the guard is harmful, not merely redundant. `window_s`/`hop_s` are
  still recorded and reported, as diagnostics only.
  Where it does fall back, the coefficient does not rank correctness at all: worst
  correct 0.129 against worst pure-noise 0.139, with WRONG offsets scoring 0.183-0.252,
  above both — so **`MIN_CONFIDENCE` was deliberately NOT re-tuned**, there being no
  value that admits correct footage and refuses noise. If that threshold is ever
  loosened, the fixture to check is the noise clip at **0.33**, which cleared 0.25 both
  before and after grading. A record from disk that predates the fields has its verdict
  **derived** rather than defaulted, for the same reason: a blanket `True` would render
  exactly muvid#59's offsets *and* drop them out of the caller-facing weak list, which
  is quieter than the behaviour the issue was filed against. A refusal is still not a
  removal: the clip keeps its record and stays addressable, and
  the tools that render nothing (`propose_edit`, the lacing editor document, the
  weighted strategy's own structural self-check) pass `allow_unreliable=True` on purpose
  — refusing there would withhold the diagnosis instead of the render.
  **On the AUTO path the refusal was blunter than intended, and the fix is a preference
  plus a transform — never a second check** (muvid#88). One unvouched clip out of five
  failed an edit the other four covered, and the caller's only recoveries were
  `allow_unreliable=True` (render the bad clip) or hand-writing an EDL (the thing the
  auto path exists to prevent). So `reliable` is now read the way `overlaps` already was:
  every built-in runs its `pick` over `trust.prefer_trusted(covering, mid)` (the trust-tier table, muvid#255) and `weighted`
  charges `select_score.UNVOUCHED_REWARD_PENALTY` (3.0 reward-seconds per second, chosen
  to exceed the composite's whole `[0,1]` range — a tensor column would have been
  *commensurate* with sharpness and therefore outbiddable, which is why it is not one).
  A strategy still never drops a source: where nothing else covers a span it proposes the
  unvouched clip, and `edl.exclude_unvouched` — a transform run by the tools, not a gate —
  sets that span aside as a typed `ExcludedSpan` and lets `fill_gaps` make it a gap.
  **Its one refusal to act is what keeps the gate alive**: if every footage entry
  would be excluded it returns the edit unchanged, so `validate_edl` raises exactly the
  same `UnreliableAlignmentError` naming every clip. That case is not a smaller edit — it
  is a black video reported as success, which is muvid#59's plausible-artifact failure one
  level up. `allow_unreliable=True` skips the exclusion entirely (opting in means you want
  that footage, not a gap where it would have been), and the explicit-`edl` path is
  untouched because the caller named the clip.
  **The penalty dominates the METRICS and not the DP, and the difference cost a review
  round.** "No weighting can buy an unvouched clip a span another clip covers" is true of
  the reward integral and false of `weighted` as a whole, because two of the DP's terms
  are not composite reward: `l_max_overrun_penalty` is caller-settable through `config`
  (at 0.9, a lone 40 s vouched take is cut away from at 10-12, 20-22 and 30-32 s), and
  `_viterbi`'s `max_seg_s` transition window (4x `l_max`) is a PERFORMANCE bound that,
  with the different-clip rule, makes a vouched take longer than the cap impossible to
  express as one segment — measured under the DEFAULT config, a 2 s opener plus one 58 s
  vouched clip gives `[(0,2,O),(2,34,V),(34,36,BAD),(36,60,V)]`. Raising the penalty fixes
  neither; they are structural. So **a gap is the recovery's last resort, not its first**:
  `edl._absorb_neighbour` hands such a span back to the vouched cut on either side of it
  when that clip already covers it — lossless, and `validate_edl` re-checks containment
  regardless — and declines only into a cut whose meaning depends on its length or its
  start boundary (`transition` / `crop_end` / `look`), which would otherwise be silently
  re-timed. Without it the recovery punches an avoidable black hole through a continuous
  take and blames an alignment for it, which is why `ExcludedSpan.reason` also separates
  `no_vouched_coverage` (re-align or re-shoot) from `unvouched_selection` (the footage
  exists; the selection did not use it) — one value would tell a caller to re-shoot
  footage they already have. Every set-aside span also gets a line in the tool reply's
  `warnings`, because that list is documented as the whole of a caller's ability to know
  what the render plan found and a hole in the video is the largest such finding there is.
  **`confidence` is the weak instrument, and knowing that is the point**: on repetitive
  music the top two correlation peaks differ by under 1.3%, so a coefficient cannot tell
  a winner from a coin flip. `support` (how much of the clip agrees) can, which is why
  `vouches_for` prefers it and falls back to `confidence` only when the estimator
  measured no support. The estimator itself belongs in `mixing` (mixing#30) — muvid does
  not grow a second one; `align_footage` forwards `**estimator_kwargs` so a window
  parameter the installed `mixing` cannot honour raises rather than being dropped.
- **`validate_edl` is the single gate.** Both the explicit-`edl` path and every strategy
  pass through it before any cutting. Never validate somewhere else.
- **A hole is an explicit gap entry, not an absence.** `EdlEntry.clip_id == ""`
  (`null` over JSON) is a gap; `fill_gaps` makes the edit span `[0, song_duration]`.
  An *implicit* hole is an error.
- **Gate, don't zero.** "no face / no data" is a `mask`=NA, never a 0 score.
- **Compute once on the master.** Beat grid and vocal stem come from the clean song and
  map to each clip through its offset. Never per clip.
- **Scoring is keyed on INPUTS ONLY** — `song_hash` + alignment fingerprint + beat
  fingerprint (the declared grid's beats, `""` for the estimate — muvid#187) + metric set
  + hop. Weights enter at *assemble* time, so one tensor serves every preset. Every reader
  of the tensor asks `service._scores_current`; a stale tensor is never served.
- **The decode pass is clocked by the decoder and says where the frame cap cut it** (muvid#326). A sample's time is `CAP_PROP_POS_MSEC` (the index clock `frame_idx / fps` is wrong on variable-frame-rate phone video, by seconds), and a clip longer than `MUVID_SCORING_MAX_FRAMES` (1200 samples = 240 s at 5 Hz) is cut off: `sampled_to` (`{clip_id: seconds}`, in the `score` reply and the score manifest) names where, for every frame-read metric and not only the shots (`shots_truncated`). The cap is not lowered into a slower sample rate for long clips, because `mixing`'s shot thresholds are calibrated at this rate.

## The slug trap (issue #4) — read before renaming anything

`music_video` is **taken by the footage genre** and is a **persisted on-disk path
segment**. Three facts, each verified:

1. `muvid/genre_music_video.py:20` sets `MUSIC_VIDEO_SLUG = "music_video"` and line 38
   claims it via `register_genre(...)`.
2. `nw.genres` is `Registry(name="nw.genres", on_conflict="error")` (`nw/genres.py:289`)
   and `nw.register_genre` has **no** `replace=`/`force=`. Re-registering the slug raises
   at import time.
3. The slug is a directory name, not just an identifier:
   `{root}/music_video/projects/{email}/{project_id}/manifest.json`
   (`muvid/footage/workspace.py:11`, built at line 250). It is also the value callers
   pass to `create_project(genre='music_video')` on the deployed connector.

So renaming it is **a data migration plus a connector-contract break**, not a rename.

**When issue #4 lands, the full-AI pipeline gets its OWN slug.** The recommended one,
per #4's own restatement, is **`music_video_ai`** — it reads as a sibling of the other
two and names the thing that distinguishes it (generation, keys, cost). Do not attempt
to reuse or reclaim `music_video`. Genre slugs are snake_case (`music_visualizer` was renamed from `music-visualizer` in
muvid#189); `lyric-video` is the one hyphenated holdout.

Also from #4: the new genre must set `cost_profile` **honestly**. The two existing
genres are `cost_profile=None` (genuinely free). An unknown cost must force approval and
must never encode as `0.0`.

## Licence boundary — the scoring tiers

Two tiers, and the line between them is a **licensing** line, not a performance one.

| tier | extra | contents | licence | prod? |
|---|---|---|---|---|
| **core** | `muvid[scoring]` (+ optional `muvid[scoring-shots]`) | quality gates, motion-to-beat, segment boundaries, the Viterbi selector, editor score-tracks | MIT / BSD / Apache / ISC only | **yes** — this is what the connector installs |
| **lip-sync** | `muvid[scoring-lipsync]` | Demucs vocal separation + SyncNet LSE-C | **htdemucs weights are CC-BY-NC — research-only, NOT commercial-clean** | **no** |

Rules:

- The lip-sync tier is **off by default** and **off-prod**. Two independent reasons:
  the CC-BY-NC weights, and Demucs+SyncNet peaking ~2–3 GB on CPU (OOM on the
  memory-fragile box).
- Enabling it takes **three** things, all opt-in:
  `pip install 'muvid[scoring-lipsync]'`, `MUVID_SCORING_ENABLE_LIPSYNC=1`
  (`footage/scoring/orchestrator.py:52`), **and** operator-supplied weights at
  `MUVID_SYNCNET_S3FD_WEIGHTS` + `MUVID_SYNCNET_WEIGHTS`
  (`footage/scoring/lipsync.py:51-54`). muvid **never downloads weights at runtime**.
- Missing any of the three → `lipsync_available()` returns `(False, reason)` and the
  extractor **skips** (returns `[]`) — never a crash, never a silent 0.
- **Do not add** to the core tier: `madmom` (academic-licensed beat models — dropped;
  librosa via `mixing[beats]` is the sole beat backend), Wav2Lip expert weights,
  `pyiqa` NIMA/MUSIQ/TOPIQ, DOVER, VocaLiST. All non-commercial.
- `pi-heif` (iPhone HEIC photos, muvid#140) is in the core tier: BSD-3 itself, with libheif and libde265 (LGPLv3) bundled in its wheels as dynamically linked shared objects. It is the one accepted exception, because HEIC is the iPhone default and a refused photo is a user-visible failure. It is `pi-heif`, never `pillow-heif`: that one's wheels also bundle x265 (GPLv2). The service falls back to `pillow-heif` only if that is what a machine already has.
- A new core-tier dependency must be MIT/BSD/Apache/ISC. If it is not, it belongs behind
  its own opt-in extra with the same three-gate treatment, and the reason goes in the
  module docstring.

## Cross-package duties

### It is an nw plugin

`muvid/genre.py` registers `music_visualizer`; line 37 imports `muvid.genre_music_video`
so **one** `import muvid.genre` surfaces both genres and both project factories.

- Both genre modules must stay **import-safe**: `nw` at module top, everything heavy
  (workspace, align, assemble, numpy, fastmcp) lazy-imported inside function bodies.
  A host imports these to build a catalog; it must not pay for the engine.
- Both genres are deliberately **engine-less at the nw level** — `transform_names=()`,
  `strategy_names=()`, `projection_entrypoint=None`. That combination is what makes
  `is_ready()` True for an `available` genre. Listing muvid's internal strategies in
  `strategy_names` is a wiring bug, not a feature.
- `muvid` CORE never imports `nw`. The floor is pinned in the `[mcp]` extra — read it,
  with each version's reason, in `pyproject.toml` rather than here, where it went stale.
  **Not in the base dependencies, deliberately** (muvid#248): nw brings falaw, lacing and
  pydantic to an ffmpeg-only core. A missing KEYWORD is not an import error, so
  `genre_music_video` asks the installed `GenreOp` through `nw.require_fields` (nw#164,
  never a version number) before anything registers.
- `muvid/mcp/scoring_tools.py:80` uses `nw.jobs` as the durable/cancellable async job
  substrate. Reuse it; do not grow a second job system.

### It ships three lacing body schemas — and what that does NOT mean

`muvid/footage/lacing_bridge.py:34-36` is the SSOT for the names:

```python
CLIP_ALIGNMENT_SCHEMA = "annot://schema/clip-alignment/v1"
CLIP_SCORE_TRACK_SCHEMA = "annot://schema/clip-score-track/v1"
MUSIC_VIDEO_EDL_SCHEMA = "annot://schema/music-video-edl/v1"
```

**Correct these three facts before reasoning about them; an earlier version of this
section got them wrong and the error propagated into issue #34, whose body and its
comment both mis-scoped a one-day change as a federation migration:**

1. **These URIs are bare string literals.** `lacing.schema.register_body_schema` is
   called nowhere in muvid; `lacing/bodies/` registers five schemas and none is
   muvid's. There is no registration, no migration ladder, and no version to bump.
2. **Nothing validates these bodies.** `lacing.schema.validate` is never called from
   muvid, `Annotation.body` is a free `dict` whose only validator requires string keys,
   and no lacing store consults the body registry. A body carrying an unknown key is
   accepted today.
3. **Adding a field to `EdlEntry` does NOT change the body.** `edl_annotations`
   serialises `{"clip_id": ...}` and nothing else — `song_start`/`song_end` live on the
   `MediaRef` interval. A field reaches the body only if someone puts it there.

A fourth, `MUSIC_BEAT_SCHEMA = "annot://schema/music-beat/v1"` (muvid#377), carries the song's cue points on the `BEATS` tier (one point per beat: `is_downbeat`, `accent` 0..1 when ranked, `source`, `declared: true` for a person's `set_beat_grid`) and its top-quarter view on `ACCENTS`. It is muvid-owned and named for music so lacing can adopt it; the document gains the lanes only when the song's analysis is at hand, and a song that cannot be analysed costs the lanes (with a warning), never the document.

So the compatibility surface is **not** a schema version. It is two concrete things:

- **`renders/{render_id}/meta.json["edl"]`** — the only place an EDL is persisted
  (`workspace.py`'s `write_render_meta`, fed by `service.edl_json`) — and, since the named edits, **`edits/{edit_id}.json["edl"]`**, written by the same function. `_as_entry`
  reads three keys by name and ignores the rest, so an old build reading a newer record
  renders hard cuts — degraded, never wrong, in both directions.
- **The live MCP wire.** `footage_editor_document` and `footage_edl_from_annotations` are
  registered tools, and the deployed reelee connector installs `lacing` as a *top-level*
  requirement — so the `editor`-extra guard succeeds in production and these bodies cross
  a real multi-tenant surface. reelee-web#203's editor is still unimplemented, so there
  is no browser consumer yet; the connector is the surface that matters.

The rule for adding a field, therefore, is not "bump the schema" but **omit-when-None +
read-by-name**: emit the key only when it is set (so every existing document and body
stays byte-identical) and read it defensively.

**Emitting is the half that gets forgotten, so it is now a table rather than an `if`.**
`transition` was hand-written into what is now `service.edl_json` and survived; `crop`,
`crop_end` and `look` were each added to `EdlEntry` and *not* — so a caller's framing
and grade were accepted, honoured by the renderer, and absent from both the returned
`edl` and the `meta.json` beside the file they styled, while the tool's own note says
that list "must feed straight back as the edl= argument and reproduce the same render".
`_EDL_OPTIONAL_FIELDS` is the emit table and `lacing_bridge._edl_body` is its editor
twin; the guard is parameterised over `EdlEntry`'s **own dataclass fields** (never over
the tables, which are the things that forget) plus a literal list, so a new field fails
the suite until someone classifies it. **The rule is omit-when-ABSENT, not
omit-when-`None`** — `look_time_varying` (muvid#73) is a `bool` whose absent value is
`False`, and `False is not None`, so the emit table carries the absent value as a column
rather than testing `is not None`. Getting that wrong puts the key in every record ever
written, for a field almost none of them use; it is measured rather than reasoned about
(render the corpus under both revisions and diff the JSON). `EdlEntry.transition`
(muvid#34) is the worked example, and the two read postures there are deliberately opposite —
`edl.py`'s `_as_entry` **raises** on a malformed transition because it reads a caller's
*request*, while `edl_from_annotations` **skips** because it reads a browser's *output*.

- `edl_from_annotations` treats annotations as **untrusted editor input** — anything
  shaped wrong is skipped, never crashed on. Keep it that way.
- Round-trip is a contract: EDL → annotations → EDL must be identity — which is *why*
  a new `EdlEntry` field has to reach the body. A field the bridge does not carry is a
  field the editor silently DROPS on the way back. Times quantize at
  `TIME_RATE = 1_000_000` (µs), far finer than `validate_edl`'s 1 ms tolerance, so
  annotate → edit → export → render reproduces the same cuts. Do not coarsen it.
- Score arrays are inlined today. Moving them behind a `ContentRef` is a body-schema
  major bump, not a quiet optimisation.

### It depends on `mixing`

Core dependency, floor **`mixing>=0.0.51`** — where `ClipAlignment.margin` exists (mixing#47), the
separator the gate needs alongside the graded vote of 0.0.49, which
is what `edl.MIN_SUPPORT`'s exclusive `0.5` is calibrated against (see the invariant
above; the floor and that threshold must move together or the gate reads the bottom half
of a range as if it meant the top). Three superseded floors below it, kept because their
reasons still explain the code — `0.0.46` is where `align_clips_to_reference` puts each
clip's analysis WINDOWS to a vote instead of taking one argmax over the whole clip, and
reports how much of the clip agreed as `ClipAlignment.support` (muvid#59, mixing#30).
Below it there is no support to read and muvid's trust verdict silently falls back to the
confidence coefficient, which is the whole defect. Two superseded floors, kept because
their reasons still explain the code: `0.0.34` scored the confidence on the onset envelope
rather than the raw waveform (below it every clip of a real multi-device shoot fell under
the gate — muvid#15), and `0.0.44` first shipped `support` but still LOCATED on the
waveform, so `feature='envelope'` and `feature='waveform'` returned byte-identical offsets
and a unanimous `support=1.00` could sit on an offset 15 s wrong; and `0.0.48` fits the
window per clip, which is what makes short clips align at all (21/21 correct in the
12-29 s band where 0.0.46 got 7 of 15 wrong). `mixing[beats]>=0.0.30` supplies `beat_grid`
in the `scoring` extra.

**A floor is a claim about what pip resolved, not about what got imported**, and this one
degrades silently rather than crashing: `_as_alignment` reads `support` by name and treats
its absence as "not measured". So `tests/test_ci_extras_canary.py` asserts the CAPABILITY
(`ClipAlignment` has a `support` field) with no skip guard inside CI — same shape as the
extras canary next to it, and for the same reason.

**Never wrap a `mixing` call in a broad `except`.** A `mixing` regression that reaches
muvid must surface as a traceback, not as a silent fallback: muvid#15 (confidence measured
on the wrong feature) and mixing#25 (confidence halved by the decode path) were both
*scoring* bugs whose only symptom was a plausible-looking number. A swallowed exception
turns that class of bug into "the pipeline quietly produced nothing".

- `muvid/footage/align.py:34` is the model: lazy import, no try/except, let it raise.
- **The rule has a live scar.** `trim_video_to_duration` in
  `muvid/renderers/_common.py` used to wrap `from mixing.video import Video` and the
  whole trim/pad body in `except Exception:` and `shutil.copy2` the untrimmed source —
  so any `mixing` failure returned a video at the *source's* length under a filename
  promising `target_s`, reported as success. Nothing downstream re-measures a shot
  (`facade.status` reports the *spec's* `duration_s`; `verify_video` only sees the
  composed master), so the drift only surfaced once the whole video was out of sync
  with the song. That is how an 8s clip stayed 5.87s for months. Removed in muvid#38,
  with regression tests. Do not reintroduce the shape.
- Where a broad except is genuinely correct (an un-probeable song, an unreadable
  intermediate), it carries `# noqa: BLE001` **and a reason** — see
  `footage/assemble.py:158,181`. That is the bar.

### It bridges to `an` for animation

`muvid/renderers/animation.py` hands a synthesized scene to `an.orchestrate`, passing an
`an.audio.WordTimingsLipSync` built from muvid's own `lacing` alignment store so `an`
does **not** re-transcribe the same audio with whisper — muvid owns the word-timing SSOT.
`an` is **not** a declared dependency in any extra; the import is soft and falls back to
the `still` strategy when `an` is unusable.

**An `an` that never ran and an `an` that refused are different facts, and the
renderer no longer decides what to do about either.** `an` states a refusal as
*data* — `OrchestratorReport.success is False` (`an/orchestrate.py`) — not as an
exception, so swallowing it was a single `if`, and that `if` returned a still
image under the shot's own filename (muvid#46). Three things made it worse than a
missing output: the result was *wrong* rather than absent, so a freeze frame read
as a deliberate creative choice; `renderers/__init__.py` journalled
`strategy=shot.render_strategy` — the **requested** one — so the record could not
be used to find the affected shots afterwards; and `still` reaches
`falaw.generate_image`, so the degradation could **bill** while `cost.py` prices
`animation` at nothing and the budget gate had already cleared the shot at $0.00.

The split now:

- **Absent** — `an` is declared in no extra and carries no floor, so a machine
  without it is a *supported* machine. `render_animation` raises
  `RendererUnavailable`; the **dispatcher** degrades to `still`, warns, and
  journals `strategy="still"` plus `requested_strategy` and `fallback_reason`
  (present if and only if a fallback happened, so finding every degraded shot is
  a grep for one key). The fallback is caught **inside** the handler, which is
  what caps it at exactly one level — structurally, not by a check.
- **Refused** — `render_animation` raises `AnimationRenderError`, built by
  `_format_an_failure`, which reads **three** fields because no single one is
  populated in every shape: `an` has five ways to return `success=False` and two
  of them leave `error` as `None` with the only diagnosis in `verifications`.
  Reading `report.error` alone renders those two as an empty string — including
  every `LayoutLintVerifier` refusal, which is the shape muvid can actually
  provoke by synthesizing a bad `scene.md`.
- **A degraded render is not cached, and declining to write the hash is not
  enough to make that true.** `_shot_hash` is computed from the shot alone, so a
  recorded hash would make the still satisfy that shot forever — installing `an`
  later would keep returning the freeze frame without ever retrying. The hash is
  written only when the render did what was asked **and actively unlinked when it
  was not**: `--force` bypasses the cache check, so a shot that rendered once
  successfully still holds a *matching* hash, and a forced re-render after `an`
  disappeared would overwrite `output.mp4` with the freeze frame and leave that
  hash standing. Withholding closes the fresh-project case; unlinking is what
  makes the invariant unconditional.
- The import catch is `except ImportError`, never bare `Exception`. The broad
  form meant an `an` that is *installed but broken* was indistinguishable from an
  absent one and degraded just as quietly.

The same reasoning as the `mixing` rule above, and the same scar: a sibling
package's failure that returns a plausible artifact instead of surfacing is a bug
whose only symptom is a wrong output nobody re-measures.

### The budget gate is conjunctive — a number alone is not a decision

`muvid render --budget=X` refuses on **two** conditions, and the second is the one
muvid#47 was filed about. `muvid/cost.py` is careful: a price it cannot determine goes
into `_Rollup.skipped` and contributes **nothing** to `total_amount`. That is correct
arithmetic and a trap — `facade.render`'s gate compared only the number, so an
unpriceable shot read as free and cleared **any** budget.

`CostRollup.has_unknown_costs` is the flag every gate must read; it is the same
encoding as reelee's `OperationEstimate(estimated_cost_usd, has_unknown_costs)` and the
same rule: **unknown is not zero, and unknown must force approval.**

Three ways the total under-reported, all now routed through `skipped`:

- a model with no `cost_estimate`, or no model in the category (`_price_one`);
- **`falaw` not installed at all** — the worst shape, because the old code returned a
  bare `$0.00` with an **empty** `skipped`, leaving a gate nothing to fail on;
- an **`animation`** shot where `an` is absent. After muvid#46 the renderer degrades
  that to a `still`, and `still` reaches `falaw.generate_image` — so it is now priced as
  the still it will become. `cost.an_available()` is that seam, named rather than
  inlined precisely because the estimate legitimately depends on the environment (the
  *render* does), and a test must be able to pin both branches instead of the answer
  changing with the runner.

Two things adversarial review caught in the first pass at this, both worth keeping in
mind for any future gate:

- **Fail-closed must not mean fail-always.** Seeding the falaw-missing skip *before*
  reading the project could not tell "could not price things" from "there was nothing to
  price", so a project with no pending shots — or an `an`-only animation project, a
  supported state on a machine without the `ai` extra — was refused despite provably
  spending nothing. It now falls through to the normal walk with a `pick_model` that
  explains itself, so a skip is recorded per shot that would actually have reached falaw.
- **`an_available()` must ask the question the RENDERER asks.** It probes
  `an.orchestrate`, not `an`, because that is the module `renderers/animation.py`
  imports: a package that is findable but whose submodule is not importable degrades to a
  paid `still` while the estimate calls it free — the same $0.00-then-bill, one level
  down.

Two rules for anything added here:

- **A threshold is not an approval.** The gate fails closed, and `allow_unpriced=True`
  (CLI `--allow-unpriced`) is the deliberate escape — because a hard refusal with no way
  past it makes `--budget` unusable for a project holding one exotic model. What it must
  never become is a silent default.
- **`--budget=0` is a $0 cap, not an off switch.** The abort message used to advise it,
  so following the advice made the abort repeat. `-1` disables.
- **`muvid render --shot X` REFUSES the budget flags rather than ignoring them.**
  `facade.render_shot` takes no budget and never has, so silently accepting `--budget`
  there would let a caller believe a cap applied to a render that is not capped — worse
  than the gate not existing, and worse still now that the command's own `--help`
  promises it. Gating a single shot needs a per-shot rollup; that is not built.

Still open, deliberately: a **cumulative** bound. A per-run cap does not bound spend
across runs, and no non-monetary destructive gate exists.

**The two packages do not share a camera vocabulary, and the boundary translates.**
`ShotSpec.camera` is free prose a director writes into the script (`**camera**: slow
push-in`); `an`'s `camera.move` is a closed set of named moves, and a name outside it is
a hard refusal at **both** validate and compile. So `animation.an_camera_move` maps
prose → move at the boundary. Never pass the prose through: muvid#44 emitted
`move: static`, which `an` has never implemented, so every animation render failed
validate and fell back to `still` — silently, because nothing in the suite compiled the
synthesized `scene.md`.

**That closed set has two eras, and muvid pins neither.** `hold`, `push_in`, `pull_out`,
`zoom_in` and `zoom_out` have always been there. The four *translating* moves —
`pan_left`, `pan_right`, `tilt_up`, `tilt_down` — arrived with **an#109** and shipped in
**`an` 0.1.65**; on 0.1.64 and below `an` refuses them exactly as it refused `static`.
muvid declares `an` in no extra and no floor (the import is soft by design), so
`an_camera_move` reads the vocabulary the **installed** `an` reports
(`an.ir.camera.CAMERA_MOVES`, the SSOT) and degrades an unavailable move to `hold` with
a warning. That is the floor, enforced where the answer is actually knowable. Do not
write a version number into a doc without checking `git log -S<move> ` in `an` — an
earlier draft of this paragraph said 0.1.58, which is the issue's five-move era.

**A direction the table cannot name warns.** `an`'s strictness exists because a camera
move that silently no-ops is a bug; the translation boundary must not commit that bug on
the way in. `an_camera_move("truck left")` returns `hold` **and** warns. A move the
director explicitly *refused* ("static, no push-in") is obeyed silently — matching is by
word, clause-scoped, and the director's first-written move wins over table order.

**The vocabulary guard runs in CI, and had to be made to.** A guard that imports `an`
skips on every runner (CI installs `ai,mcp`; `an` is in neither), which left the exact
drift muvid#44 was un-gated in the only environment that blocks a merge — measured:
adding a bogus phrase→move pair kept the suite green. So `tests/data/an_camera_moves.json`
**records** `an.ir.camera.CAMERA_MOVES` (generated, never hand-typed), the table is pinned
against the recording in CI, and the imported-`an` tests are the recording's *freshness*
check on a developer machine. Same shape as reelee-web's `schemas/destructive-tools.json`.
Refresh with `tests.test_animation_camera._refresh_snapshot()`. The same recording holds `an`'s **entity kinds** (muvid#277): they are genre-scoped and exist only after `an.genres.load()`, which `an.orchestrate` runs (via `an.project.load`) before it validates — so a test that parses the synthesized `scene.md` directly must validate through `an.orchestrate.validate_project`, the renderer's own path, or every `character` reads as unregistered. `character` is not even `an`'s kind: it is the `cutout_animation` genre's, from the separate `cutan` distribution (`an[cutout]`), so the recording keys kinds by owner, and plain `an` without `cutan` is an ABSENT capability, not a refusal: `render_animation` raises `RendererUnavailable` when a kind the scene names is registered by no installed genre, the dispatcher degrades to `still`, and `cost` prices that still, both through `animation.absent_entity_kinds` (muvid#306).

## The operations — one catalogue, every surface derived from it

`muvid/footage/service.py` is the single source of truth for what can be done to a footage project: plain functions `(fp, *, ...) -> dict` over a `MusicVideoFootageProject`, raising `FootageError` (a `ValueError`, `muvid/footage/errors.py`) on refusal — never a transport's error type — with **model-facing docstrings**. `FOOTAGE_OP_SPECS` at the bottom is the catalogue (name · plain-language title · effect `read|write|render|destroy` · runs `now|job`, plus `hide` for transport-filled parameters like `duration_s`). Three consumers derive from it and list nothing again:

- `muvid/genre_music_video.py` turns each row into an `nw.GenreOp` (`FOOTAGE_OPS`, `nw.register_genre_ops("music_video", …)`) whose `fn` takes the HOST's project and runs the op on its `.footage` — this is what reelee's generic `/api/genre-ops` routes serve. `genre_lyric_video.py` registers one view-only `status` op the same way.
- `muvid/mcp/footage_tools.py` / `scoring_tools.py` are transports: resolve `project_id` to the caller's workspace, call the service, turn `FootageError` into `ToolError` (carrying the root cause). URL fetching, the scoring `nw.jobs` job and the render's download claim are the only logic left there.
- Titles are button and command titles: plain imperative, and never mention money (nothing here spends).

**Three rules the first review of this surface had to add, each a bug it found:**

- **Never write into an existing project media file.** Song, clips, renders, sources and covers are hardlinked into the host catalog as `blobs/<sha256>`; an in-place overwrite (`shutil.copyfile` onto an existing path, `ffmpeg -y` onto one) changes the bytes behind an id that names the old ones. Every (re)write goes through `workspace.replace_file` (temp sibling + `os.replace`, a new inode) or `workspace.fresh_output` (for ffmpeg). `tests/test_footage_service.py` re-hashes every blob after an import → changed-bytes re-import → cover refresh.
- **Ids are names, not patterns.** A clip or edit id is `^[A-Za-z0-9_-]{1,64}$` after stripping (`workspace.normalise_id`), uniqueness is checked on the normalised id, and files are matched by exact stem (`_files_with_stem`) — never a glob. `safe_component` let `*` through to a glob that deleted every clip.
- **Refusal and cancellation are the host's contract, from nw.** `FootageError` derives from `nw.GenreOpRefused` and `FootageCancelled` from `nw.GenreOpCancelled` (when nw is importable; plain `ValueError`/`Exception` otherwise, since core does not depend on nw). `render` and `score` take a host-supplied `should_cancel` (a `host_param`); the assembler polls it before every part and before the mux. `align` is one estimator call with no step to stop between, so it is not cancellable. Upload ops carry `max_upload_bytes` (the song/clip caps) for the host to enforce while streaming.
- **A client never names a server file.** `set_song`/`add_clip` declare `path`/`filename` as `nw.GenreOp.host_params` (`OpSpec.host_params`): absent from the served schema, supplied only by the host through `op.run(project, params, host={...})`.
- **An asset already in one of the caller's projects is bound by its `asset_id`, stored once** (muvid#22). `asset_id` is the file's SHA-256 (the `hash`/`song_hash` the manifest records, = `artifact_id` in a host catalog); `set_song` / `add_footage` accept it instead of `url` and return it. `muvid/footage/assets.py` finds the file through a resolver registry (`register_asset_resolver`; default: the caller's own projects, by RECORDED hashes only), and a `linkable` asset becomes a HARDLINK (`link`, a `host_param` no client can set), which is safe only because nothing writes a stored media file in place — keep it that way. A resolver is the authorization boundary: it finds only what `email` owns.

Also: `muvid.create_project_at(..., genre=, template=)` records the nw genre envelope itself (reelee lists and opens a project by it), reading `Project.footage` creates nothing (its defaults come from the envelope; the first write persists them), edit read-modify-writes run under `edits_lock()` and every writer of `alignments.json` (`align`, `set_offset`, `clear_offset`, `measure_spans`, `remove_clip`, `set_song`) under `alignments_lock()` — measuring outside it, then re-reading and merging inside (muvid#236), every `manifest.json` writer through `update_manifest()` under `manifest_lock()` the same way (muvid#254; the order is alignments then manifest, never the reverse, and every lock is `dol.atomic.file_lock` behind `workspace.file_lock`), hosted replies carry project-relative paths only (`public_render`), and the MCP transport rewrites op names to TOOL names in docstrings, refusals and `next_step` (`footage_tools._as_tool_names`). Named looks (`muvid/footage/named_looks.py`, the `looks` op) are the menu a screen offers; `set_cut(look={"name": ..., **params})` compiles one for the cut, zooms bounded at 1.15, raw filter strings still accepted.

**What the Edit tab draws** (the Edit-tab design note, §5): `filmstrips` / `filmstrip` (per-camera JPEG sprite sheets, `muvid/footage/media_views.py`, cached under `footage/filmstrips/<clip-hash>-<params>-v<format>/` and registered in the host catalog; made at ingest for hosted projects and lazily otherwise), `peaks` (the song's mono waveform peaks, cached per song hash + `n`), bar numbering on the `beat_grid` op (`downbeats`, `downbeats_source` measured | derived | first_beat, `beats_per_bar`, `bar_of_beat` — the connector's `beat_grid` reply stays as pinned, measured downbeats only), and per-edit undo/redo (`undo_edit` / `redo_edit`; every mutating edit op pushes the previous version onto `edits/.history/<id>.json`, bounded by `MUVID_EDIT_HISTORY_LIMIT`, under the edits lock; `can_undo`/`can_redo` on every edit reply). **`-frames:v` counts OUTPUT frames** — tiling with `-frames:v <n>` let the clip's last tile overwrite every sheet; a sheet is `-frames:v 1` from its `-start_number`, and the cache key carries a format version so a wrong cache is never served as a right one.

**Keep the service import-light** (stdlib + `edl` at module top): the genre module imports it at registration to read signatures, and `tests/test_footage.py::test_import_genre_is_light` guards that.

**Named edits** (`save_edit`, `set_cut`, `split_cut`, `merge_cut`, `replace_edit`, `delete_edit`, `render(edit_id=…)`) validate every change through `validate_edl` with `allow_unreliable=True` — an edit is a plan; the trust refusal (muvid#59) stays where the encode is, in `render`/`assemble`. `set_cut` moving a boundary moves the neighbour's, so an edit is always one contiguous timeline. An edit may cover **part** of the song through its optional `span: [start_s, end_s]` (absent = the whole song, one spelling on disk) — and **the span is a render-time WINDOW, never a cut of the edit**: the stored cut list always spans the whole song, `set_span` only records the window, and validation-for-rendering, coverage and the render clip to it (`service._windowed`: cuts across an edge are shortened in what renders only). So trimming loses nothing and widening restores exactly what was there — the first version trimmed the stored edit, and the studio's "Start at the player" wiped every earlier cut. The assembler already muxes the master for `[first cut, last cut]`, so the video AND the song are cut to the window; the song fades out over `service.TAIL_FADE_S` (the assembler's `fade_out_s`, which re-encodes the audio) when the window ends before the song does, and `verify_video(expected_duration=)` checks the render against the window's length. A whole-song render passes neither argument and is byte-for-byte unchanged. **`align` never overwrites a declared offset** (the only correct ones for Que Calor, muvid#59): forgetting one is its own `destroy` op, `clear_offset`; the connector's `align_footage(keep_declared=false)` is that plus `align`. A cut's named look is kept beside its compiled filter as `EdlEntry.look_spec` (`{name, **params}`, omit-when-absent, carried by the lacing bridge) so a screen can show which look is on.

## Connector duty — `muvid_*` tools are live

`muvid/mcp/__init__.py` declares the tool surface a host connector aggregates via
`register_tools(server, prefix="muvid_")`:

- `VISUALIZER_TOOLS` — `muvid/mcp/tools.py`
- `FOOTAGE_TOOLS` — `muvid/mcp/footage_tools.py`
- `SCORING_TOOLS` — `muvid/mcp/scoring_tools.py`

`FOOTAGE_TOOLS` and `SCORING_TOOLS` are **computed, not written**: `muvid/mcp/_footage_ops.py` maps every row of `muvid.footage.service.FOOTAGE_OP_SPECS` to the tool serving it — a hand-written one where the transport differs (URL fetch, the `nw.jobs` scoring job, the download claim on a render, or a name that already shipped) and otherwise a GENERATED `footage_<op>` tool built from the operation's own signature and docstring — plus the named transport-only tools. Adding an operation to the catalogue adds its tool; `tests/test_footage_service.py` asserts the lists are exactly that derivation.

These run on the deployed reelee AV connector against real user projects on disk.
**The package's declared surface and the connector's live surface are two different
numbers** — a server-side `tools/list` returned 14 `muvid_*` tools in Aug 2026 while the
package declared more, because the connector installs muvid from an unversioned git pin
and only picks up changes on a redeploy. Read the current declared count from
`len(muvid.mcp.TOOL_NAMES)`; assume anything in it is, or shortly will be, live.

A test asserts each tool module's public functions equal its declared list, so a tool
cannot be implemented-and-tested yet unreachable — which is what happened to the editor
bridge before muvid#37.

- **A tool signature is a production contract.** Renaming a tool, renaming/removing a
  parameter, or changing a response key breaks live callers. The federation renames
  freely but keeps **no aliases** — so a rename is a deliberate, announced break, and
  `assemble_music_video` keeps its deployed name for exactly that reason (issue #21).
- Every tool is **free** (`FREE_TOOLS == TOOL_NAMES`, `COSTED_TOOLS == []`). If a costed
  tool ever appears here, that fact has to change with it.
- **A free-form tool argument is a trust boundary, and `assemble_music_video`'s `edl`
  is the one that matters.** It is `list | None` — arbitrary dicts a remote OAuth
  caller writes — and `edl.py`'s `_as_entry` reads every field out of them by name. Two
  of those fields (`crop`, `look`) were added after the tool shipped. `look` is
  **executable ffmpeg**, so it is gated by an **allowlist of filter names**
  (`edl.LOOK_FILTERS`), not by refusing characters: measured on the muvid#66 branch
  before the allowlist landed, `look="metadata=mode=print:file=<path>"` passed the gate,
  rendered, returned `ok`, and truncated that file to zero bytes — outside the caller's
  own project tree, so workspace scoping did not contain it. The rule to carry forward:
  **when you widen `_as_entry`, you widen the remote input surface**, and a field whose
  value is interpreted rather than measured needs a curated vocabulary the way
  `TRANSITION_CURVES` and the `an` camera table do.
- **A vocabulary is not a bound on its PARAMETERS, and the second half took a separate
  pass** (muvid#75). `LOOK_FILTERS` closed the filters that write the host's disk; it did
  not stop an allowlisted one being asked for a 64-megapixel frame. Measured from a 64x48
  source: `scale=8000:8000` 328 MB, `zoompan=d=1:s=8000x8000` 313 MB, **`pad=8000:8000`
  307 MB** (the lever the issue itself did not name — `pad` is allowlisted because
  `looks`' `fit` letterboxes with it), against 19 MB at canvas size. So `validate_edl`
  now takes the delivery `canvas` and `_validate_look_size` bounds every declared
  dimension at `MAX_LOOK_SCALE` (4) times it. Two things generalise past this field:
  **the bound has to be relative to something the gate is given** — `_resolve_canvas` had
  to move *above* the validation in `assemble_music_video`, or a `canvas=` override would
  be bounded against the project's canvas — and **an expression is refused rather than
  bounded**, because `iw*80` evaluates against whatever is underneath, `-1` derives from
  an aspect a preceding `crop` can make extreme, and a size *name* resolves through
  ffmpeg's own table (`s=whuxga` is 7680x4800). That costs nothing only because every
  size muvid's own compilers emit is already a literal — swept, not assumed.
- **That first pass listed the options that SET a size and read every other option as
  nothing — a blocklist wearing an allowlist's clothes — and it leaked twice, both
  bigger than the case it refused.** Measured on the production 1920x1080 canvas with
  the exact `-vf` the assembler builds: `pad=w=1920:h=1080:aspect=1/30` renders a
  1920x57600 frame at **590 MB** with w and h sitting AT canvas size, and
  `crop=w=1920:h=200,scale=w=7680:h=4320:force_original_aspect_ratio=increase` renders
  41472x4320 at **941 MB** with both sizes sitting exactly ON the bound — against 110 MB
  at canvas size and 403 MB for the `scale=8000:8000` the bound does refuse. Both were
  accepted end-to-end by the live tool. A third, `force_divisible_by`, does nothing
  *without* `force_original_aspect_ratio`, which is why a one-option-at-a-time sweep
  cannot find it. Three rules carry the fix, and the ordering is the lesson:
  - **The four filters that can change the output geometry (`scale`/`pad`/`crop`/
    `zoompan`) are allowlisted per OPTION and per positional SLOT**
    (`_LOOK_GEOMETRY_FILTERS`). An option muvid has not measured is refused, so the next
    lever nobody thought of is refused by default rather than read as nothing.
  - **A positional argument past the classified prefix is refused, never dropped.**
    `pad`'s `aspect` is its SEVENTH slot, so `pad=1920:1080:0:0:black:init:1/30` reaches
    it without naming it — silently dropping slot 7 was the second half of the leak. The
    prefix stops at what muvid's compilers emit rather than carrying the full order,
    because the two ffmpeg builds this fleet runs do not declare the same option list for
    `scale`.
  - **The census read from the binary is an instrument, not the guard.** ffmpeg 6.1.6's
    `-h filter=scale` omits `s`/`size` while `scale=s=320x240` works there — a table that
    classified only what the help prints would have had a hole on that binary. So the
    recorded census (`tests/data/ffmpeg_filter_options.json`) exists to make a NEW ffmpeg
    option a decision someone records, and `tests/test_edl_look_options.py` drives every
    option of every allowlisted filter through the real binary asserting the gate never
    under-reads a growth. The hand corpus that missed both leaks had exactly the right
    shape and simply did not contain them.
- **A bound on frame SIZE and a bound on link COUNT still did not bound memory**
  (muvid#199). After one resize to the size cap, every following link that makes ffmpeg
  convert between RGB and YUV allocates a frame that size, and those conversions are not
  links: `scale=7680:4320,pad=7680:4320` plus seven `colorchannelmixer,eq` pairs passed
  both caps at **2527 MB**. `edl._look_frames` tracks the frame each link outputs, and
  since muvid#229 ONE memory budget (`MAX_LOOK_COST`, `edl._look_cost`) replaces the
  three counts that each answered a version of the question (resizes, links at a large
  frame, heavy filters): a link costs its allocation at its output's area plus a
  frame-sized RGB<->YUV conversion at its input's area when its pixel family changes —
  the conversion is not a link, and it is where a large frame's memory mostly went. The
  per-filter `(family, frames)` table (`edl._LOOK_FILTER_COSTS`) is a MEASUREMENT:
  `tests/data/ffmpeg_filter_costs.json` records it and `tests/test_edl_look_cost.py`
  re-measures the runner's binary and refuses a table reading any filter cheaper or in
  another family. The worst look found under the budget is measured in CI under a
  ceiling, not asserted.
- **The two ffmpeg builds disagree about what a bare argument after a `key=value` one
  MEANS, and only CI could see it.** `scale=w=8000:100` exits 234 on 9.0.1 ("No option
  name near '100'" — the shorthand is discarded) and renders **8000x100** on 6.1.6, which
  fills the next slot. Both measured; CI installs an ffmpeg 6, so a claim pinned only
  against the local 9.0.1 went red there. Two consequences worth carrying: `fflex.options` (the lexer is `muvid/footage/fflex.py` since muvid#278 — every reader of a look goes through it)
  **refuses** such a fragment rather than reading it, because no single reading is right on
  both binaries; and dropping that rule is a **hole**, not an over-refusal — the trailing
  bare value refills slot 0 and *overwrites* the named `w`, so the gate reads 100 and
  accepts what 6.1.6 renders 8000 px wide. More generally: **run the ffmpeg-dependent
  suite against both binaries before believing a measurement about the binary**
  (`PATH=/…/ffmpeg@6/bin:$PATH pytest -q`); a one-build measurement stated as a fact is how
  this one got in.
- **The seam is a bare string, so anything muvid must know about a look has to be its own
  field.** `EdlEntry.look_time_varying` (muvid#73) is the worked example: a moving look
  restarted its ramp on a transitioned boundary (the blend is a separate input-side-seeked
  invocation, so the filter clock returns to 0 — a 1.12x punch reaching zoom 1.109 on the
  solo part was redrawn at 1.000 on the blend), and muvid cannot tell a punch from a grade
  by looking at the fragment. Rebasing it is refused for `looks`' rule-27 reason. The fix
  (muvid#376) needs no rebasing: every part of a cut the flag (or a moving `crop_end`)
  marks is fed from the cut's FIRST on-screen frame, runs the look, and is trimmed after
  it (`_Part.look_from`, `_part_filter`'s `trim`), so one clock runs through the blend.
  The flag is what keeps static cuts off that path: the outgoing blend of a video cut
  re-decodes the cut's whole on-screen run, about as much work as its solo part (a
  photo's is a looped still and free). So a look that holds still must say `False`:
  `motion()` declares a path with one window static, which is the named `punch_in`. The compilers answer instead — `punch_in`/`motion`/`stylize` return a `LookFragment`, a
  `str` that also carries `.time_varying`, so `punch_in_cuts` *copies* the answer rather
  than hardcoding it. `stylize` derives it from the compiled plan rather than declaring
  itself static: `looks`' `motion` effect and any step with an `at` span both reach the
  clock. Do **not** reach for `ImplRef.timeline` for this — it means "supports `enable=`"
  and classifies every row backwards (`motion` is `False`, the static grades are `True`).
- Tools resolve the caller through `muvid.mcp.identity.current_email()` and scope every
  path by email. Workspace scoping is the authorization model — `downloads.resolve`
  raises `KeyError` (not `PermissionError`) for another user's render, because saying
  which would leak existence.
- Errors reaching a caller should be a clean `fastmcp` `ToolError` with a next action
  ("no song set — call set_song first"), not a raw pydantic or ffmpeg traceback.

**A gap worth remembering, now closed:** `footage_editor_document` and
`footage_edl_from_annotations` were implemented and tested but listed nowhere, so
`register_tools()` never exposed them and the lacing editor bridge had no transport at
all. The tests reached them by direct import, which is exactly why it stayed invisible.
Fixed in muvid#37 along with the drift test above. When you add a tool, adding the
function is half the job.

## On-disk state — treat it as a migration surface

Default root `~/.local/share/muvid`, overridable via `MUVID_DATA_HOME`. **`muvid/paths.py`
is the SSOT** — `data_home()`, `safe_component()` and `project_root()`; both workspace
modules re-export the first two by name (`data_root` is public API of `muvid.mcp`) rather
than carrying the verbatim copies they used to. Never inside the app/deploy tree.

**Part 3 had no default at all, and that is what actually leaked.** `root` is a required
positional on every part-3 CLI verb **except `serve`**, and on `MusicVideoProject`,
deliberately — a pipeline that guessed which project it was operating on would be worse
than one that asks. But required *everywhere* meant no *code* answered where a NEW project
should go, so the only written-down answer was prose — and in **two** places, not one:
`.claude/skills/muvid/SKILL.md` and `README.md`, both saying
`~/muvid/<song-stem>`. **The README is the one that matters most**, because
`pyproject.toml` declares it as the `readme` so it ships to PyPI as the long_description,
while the skill is repo-only and reaches no wheel; the first pass at this fix corrected the
unpublished document and left the published one, which is why `tests/test_paths.py` now
pins both and asserts the `readme =` declaration that makes the README the shipped site.
An agent followed it literally and put 36 MB of a real project —
two generated song takes, three rendered videos, the poem sources — in `~/muvid/il-pleut`,
an app-named directory under `$HOME` that no tool, deploy or backup owns. The fix is
`paths.project_root(name)` → `{root}/projects/{name}`, surfaced as `facade.default_project_root`
and the `muvid project-root` verb, and both prose sites now *call* it instead of restating a
path. **A default stated in prose cannot be tested and drifts from the code; keep this one
computed.**

**`serve` is the exception, and it is the one that actually wrote.** `serve(root=".")` is a
fine default ("the project I am standing in"), but the UI has no create-a-project action and
`set_script` did `mkdir -p` unconditionally — so `muvid serve` in any folder plus one save in
the browser left `script/script.md` and `.muvid/decisions.jsonl` there, neither gitignored,
reported as a 200. `muvid/ui/app.py` now refuses a root with no `project.json`. Note the
shape: the *default* was right and the missing **precondition** was the bug, so the fix
belongs at the consumer, not in `paths.py`.

**Guard the property, and guard it at every site.** `tests/test_paths.py` pins that no
default resolves directly under `$HOME` — not one bad string. The prose guard is worth
reading before you touch it: the first version asserted one byte-sequence including its
three-space indent, and measured against five plausible reintroductions (the sentence
un-wrapped, reordered, re-indented, reworded, or as a `muvid init` example) it passed all
five. The second version exempted every line at or below the cautionary paragraph's marker
— a region-sized hole, and all five passed again simply by sitting lower in the file. What
holds is exempting the **single line** carrying the marker. A region-based exemption is a
hole the size of the rest of the document.

`{email}` is the caller's email **lowercased** (`paths.canonical_email`, muvid#312): the OAuth boundary always did, and `use_email` and every workspace now do too, so one person is one bucket on any filesystem. There is no fallback to a mixed-case folder.

```
{root}/music_video/projects/{email}/{project_id}/manifest.json   title, canvas, song, song_hash, clips
                                              .../song/song.<ext>
                                              .../clips/{clip_id}.<ext>
                                              .../alignments.json
                                              .../score_job.json         (LEGACY, ignored: the last scoring job is nw.jobs.latest_job's answer since muvid#297)
                                              .../beat_grid_declared.json  (a beat grid a person set, keyed on song_hash; muvid#123)
                                              .../scores/                (ScoreTensor .npz + manifest)
                                              .../renders/{render_id}/   (final.mp4 + meta.json)
                                              .../edits/{edit_id}.json   (a named edit: edl + name + how_made + created/modified [+ span])
```

The visualizer's buckets are `{root}/visualizer/projects/{email}/{project_id}/`, and since muvid#103 each **subgenre** (`lyric-video`, and anything `genre_subgenres` bridges) has its own: `{root}/subgenres/{slug}/projects/{email}/{project_id}/` (`muvid.mcp.workspace.SubgenreWorkspace`), so its project ids are its own and `list_projects` labels it `muvid_genre: "<slug>"`. Subgenre projects made before that live in the visualizer drawer and are **never moved**. Every subgenre tool opens through `open_subgenre_project` (its own bucket, else a visualizer bucket of that id). An id can now name a project in several drawers while a download claim names none, so **precedence is applied across drawers, tier by tier**: `downloads.resolve` tries a reference, then a raw render id in *every* drawer, and only then a title; `organise` refuses a title that matches a render id or title in any drawer holding the id; `project_status` adds `also_in`. Trying drawer by drawer let a title in the visualizer drawer serve the wrong file for a claim naming a lyric render's id; the first review caught it. An old bucket is labelled by `workspace.bucket_label`: the single kind of work its *finished* renders' `meta.json` (and a `lyricvid/` inputs folder) show. A render folder with no `meta.json` is a failed render, not evidence. A mixed bucket stays `visualizer`, and a subgenre refuses to re-create an id whose old bucket is its own (no silent fork). A subgenre directory is read from disk, not from the installed plugins, so an uninstalled subgenre's renders stay downloadable.

A **host-placed** production (`muvid.Project`, created with `projects_dir` — the studio's path) is an `nw.Project` folder with the same footage layout one level down at `<project>/footage/` (plus `cover.jpg`), a lyric video's song/sources/renders at `<project>/lyric/`, and the host's artifact catalog at `<project>/.reelee/artifacts/` (every song, clip, render and cover hardlinked there by content hash — `muvid/catalog.py`, a knowing duplicate of braidio's writer that should move into nw). The MCP workspace passes no catalog, so its records carry no `artifact_id` and are byte-identical to before. **muvid's own tools find these too** (muvid#296): the host registers where it keeps a caller's projects (`nw.caller_projects_dir`, placement's dual — reelee does, in `reelee.genres`), and `muvid/mcp/host_workspace.py` turns that into more drawers (`music_video` → `.footage`, `music_visualizer` → `.visualizer`, `lyric-video`), appended LAST to `downloads._sources()` so muvid's own drawers win an id both hold. Every tool opens through `downloads.open_caller_project(email, id, kind=)` — never `FootageWorkspace.for_email(...).open_project` directly, or a host-placed project is invisible to that tool. A child of the bucket that is not a muvid project of that genre, or whose graph cannot be read, is "no such project". A host-placed lyric video is the third (`lyric-video` → a `LyricVideoBucket` over `project.lyric`, whose renders are `final.mp4`, `render_stem`; the lyric tools fall back to it after muvid's own buckets, muvid#310).

Anything that changes the shape of `manifest.json`, `alignments.json`, the score
manifest, or the `music_video` path segment is a **migration**, and existing users'
projects are the thing being migrated. `FootageAlignment.from_dict` carries four
such compatibility reads, and the first three are three DIFFERENT kinds of read. `overlaps`
defaults True (a record was only ever persisted when it overlapped). `support`
defaults `None`, deliberately not `0.0` — a zero would read as a measurement of
total disagreement that nobody made. `reliable` is not defaulted at all: it is
**derived** from the record's own `confidence` via `vouches_for`, because a blanket
`True` would render exactly muvid#59's offsets and drop them out of the weak list
at the same time. When you add a field here, decide which of those three it is. The fourth, `source` (`measured` | `declared`, from `service.set_offset`), is the `overlaps` kind: absent defaults to `measured`, because the aligner was the only writer of `alignments.json` before a person could declare an offset. A declared record carries `reliable=True` (a person vouched) and `confidence=1.0` / `support=None` (nothing was measured) — read `source` before reading either as evidence. `align` keeps declared records unless `keep_declared=False`, and `remove_clip` keeps the remaining clips' declared records while dropping every measured one.

Invalidation is deliberate: `set_song` drops `alignments.json` and every score track
(the song is the alignment reference); `align_footage` only invalidates scores when
`align_fingerprint` actually changed, because the tensor is the most expensive artifact
in the pipeline. `set_beat_grid` / `clear_beat_grid` delete nothing: the manifest's
beat-grid fingerprint makes the metrics measured on the beat grid stale (the scorers that
declare `inputs=(BEATS,)`; see below) while the rest stay served,
the reply says `scores_stale: true`, and a default `score` recomputes only the stale ones
(muvid#206); clearing a grid makes scores measured on the estimate current again
(muvid#187).

**The score manifest keys staleness per INPUT, not per beat grid** (muvid#213):
`input_fingerprints` (`{input: fingerprint}`, `""` = the input's default, omitted) and
`input_metrics` (`{input: [metrics that read it]}`, every keyed input listed). A second
keyed input — a vocal-stem model, a declared section map — is a name in
`scoring.registry.INPUTS`, a `Scorer.inputs` declaration and ONE row in
`service._keyed_inputs` (a `registry.KeyedInput`: `read(project) -> (value,
fingerprint)` for the run, read together, and `fingerprint(project)` for the staleness
readers — muvid#224; scorers get the value as `ClipContext.inputs[name]`). A test fails
while the row is missing, and a run refuses an input with no provider: the orchestrator
defaults only the beat grid (`DEFAULT_INPUTS`), so a bare `score_project` with another
keyed input must be handed it (`inputs={name: read}`). A partial re-score re-checks the
kept metrics' inputs after reading them, and scores in full when one moved. It needs
**no new manifest key**. `grid` stores and compares input names and knows none but the legacy beat grid,
so an input the manifest does not list — one it predates, or a misspelling — reads as
changed and stales every metric (an unknown is not "none of them"). The record is built
from every REGISTERED scorer's declarations over the metric axis, not from the scorers
that ran: a partial re-score must keep a kept metric's inputs. The legacy `beat_fingerprint` /
`beat_metrics` keys are still **written** as a mirror of the beat entry, because a
build before #213 reads only those and, without them, would serve metrics measured on
a declared grid as current once the grid is cleared; readers go through
`grid.recorded_fingerprint`, which falls back to them for a manifest written before.

## Optional extras

`pip install 'muvid[<extra>]'`:

| extra | for | notes |
|---|---|---|
| `ai` | part 3 | `falaw`, `lacing`, `lookbook` |
| `mcp` | serving genres/tools | `fastmcp`, `py2mcp>=0.1.9`, `nw` (floor and reasons in `pyproject.toml`) |
| `scoring` | part 2 core tier | `mediapipe` (also brings the `cv2` the CV kernels use), `mixing[beats]>=0.0.30` |
| `scoring-shots` | frame-accurate shots on request (`shot_strategy="pyscenedetect"`) | `scenedetect`; absent → `[]`. Scoring's default `frames` strategy needs nothing: it reads the decode pass's own frames through `mixing.shot_changes`'s `spike` rule (muvid#259) |
| `scoring-lipsync` | **opt-in, off-prod** | see the licence boundary above |
| `editor` | the lacing bridge | `lacing` |
| `ui` | the local single-page UI | `fastapi`, `uvicorn`, `pydantic` |

Core (`pip install muvid`) is `argh`, `mixing>=0.0.106` (0.0.51 for the alignment gate, below; 0.0.77 for `stream_loudness`, `verify_video`'s bounded-memory meter, muvid#219; 0.0.104 for `shot_changes`, the default shot strategy's stages, muvid#259; 0.0.106 for `SongThresholds.max_absent_vote_rate`, the song fingerprint's bars, muvid#251 — the 0.0.105 wheel lacks it), `numpy`, `graze>=0.1.60` (`guarded_open`, the SSRF guard `mcp/_fetch` fetches through: 0.1.45; its redacted refusals 0.1.56; one answer for an unresolvable redirect hop: 0.1.57; the same for the first hop with `untrusted=True`: 0.1.60), `looks`, and `dol>=0.3.110` (its `atomic.file_lock` is every project lock, muvid#254, and `atomic.update_json` under `workspace.update_json_record` every locked read-modify-write of a record, muvid#280).

**The fetch guard (`muvid/mcp/_fetch.py`) is graze's, and stricter than `urllib` on purpose** (muvid#436). Every media URL goes through `guarded_open` with `untrusted=True`: each hop, the first included, is resolved ONCE and the socket pinned to the checked address, so there is no resolving pre-check (it would be a second lookup whose answer can differ), and any refusal of the caller's own URL reads `_FIRST_HOP_REFUSAL`. Two consequences a deployer sees: **environment proxies (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`) are ignored**, so a host that reaches the internet only through a proxy cannot fetch media; and **a link with userinfo (`http://user@host/`), a backslash, whitespace or a control character is refused at the first hop**, before any lookup. `GUARD_SEAMS` (resolver, address policy, allowed schemes and ports, connector, TLS context) reaches `guarded_open` and `_validate_target`'s `check_target` (the fetch path's form check takes none of them), and an unknown key is a `TypeError`. `_validate_target` (a `check_target` bounded by `CHECK_TIMEOUT_S`) stays for fetchers that cannot pin, i.e. yb's page-link download.

**`import muvid` must never pull any extra** — `muvid/__init__.py` is a PEP 562 lazy
facade, `muvid.footage.scoring.__init__` is lazy the same way, and the genre modules
import only `nw`. This is tested by subprocess import-safety checks that assert the
heavy modules are absent from `sys.modules` afterwards (`tests/test_footage.py:129`
for `moviepy`/`fastmcp`/`cv2`/`numpy`, `tests/test_scoring_extractors.py:35` for
`cv2`/`mediapipe`/`librosa`/`torch`/`numpy`). Keep them green: never add an eager
top-of-module heavy import to anything on an import-safe path.

System requirement: **`ffmpeg` and `ffprobe` on PATH** for essentially all real work.

## Tests

Run `pytest -q` from the repo root. Everything ffmpeg-dependent guards itself through
`tests/ffmpeg_support.py` (`needs_ffmpeg`, `needs_ffmpeg_filter("drawtext", …)`), which
composes the binary check with `muvid.visualize.ffmpeg.has_filter` — so a build missing
`drawtext`/`showcqt` **skips** rather than fails. Locally, missing extras also skip.

**The skip guards are a trap in CI, and there is a canary for it.**
`tests/test_ci_extras_canary.py` has no skip guard: inside CI a missing `nw`/`fastmcp`/
`mixing` is a hard failure, because the footage suite's `pytest.importorskip` once let
`align.py` and `footage_tools.py` sit at 0% coverage for months on a green run
(muvid#24 B5). If you change the installed extras, **three sites must agree**:
`[tool.wads.ci.install] extras` in `pyproject.toml`, and the `extras:` input on **both**
`install-deps-uv` steps in `.github/workflows/ci.yml`.

Do not weaken an assertion to make a refactor pass. If behavior must change, change the
assertion deliberately and say why in the commit.

## Conventions

- Favor functional style; small focused helpers (`_underscore` module-private, inner
  functions for single-use). `dataclasses` (frozen where they are records) for data.
- Arguments beyond the 2nd–3rd position are **keyword-only**.
- No magic numbers. Tunables are module constants, and the operational ones read an
  env var with a documented default (`MUVID_FOOTAGE_MAX_EDL_ENTRIES`,
  `MUVID_FOOTAGE_MAX_LOOK_SCALE`, `MUVID_FOOTAGE_MIN_CONFIDENCE`,
  `MUVID_FFMPEG_TIMEOUT_S`, `MUVID_FETCH_TIMEOUT_S`, `MUVID_SCORING_*`,
  `MUVID_DATA_HOME`).
- **Every module needs a top-level docstring** (auto-extracted for docs; `D100` is the
  one ruff rule selected). muvid's docstrings carry the *why* and the issue number —
  match that; they are the real design record.
- Registries over conditionals: `register_visual`, `register_selection_strategy`,
  `register_lazy_strategy`, `register_aligner`. Adding a metric is a column plus a
  weight, not a branch.
- Time is **seconds** (`float`) on the song timeline everywhere, except lacing
  annotations, which are rational at `TIME_RATE` µs.
- Demos/notes live in `misc/` — never inside the importable package. The LOCKED design
  decisions for part 2 are `misc/docs/footage_scoring_design.md`, with the citations in
  `misc/docs/footage_scoring_research.md`; part 3's rationale is `misc/docs/design.md`.
