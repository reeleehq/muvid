# muvid.footage.assemble

Assemble validated cuts into a music video, in BOUNDED memory.

The previous shape — one ffmpeg `-filter_complex` pass with one input per cut — held a
decoder context and inter-filter queues for EVERY cut at once, so peak RSS grew roughly
linearly with cut count: a real 30-cut weighted edit needed >2.3 GB and was OOM-killed on
the 3.7 GB production box, while 15 cuts only just fit (muvid#21/#24). Score-driven edits
routinely produce 30-70 cuts, so that shape caps exactly the edits the scoring layer
exists to make.

Now three bounded stages, memory O(1) in cut count:

1. **One intermediate per PART** — a single-input ffmpeg run per cut (input-side `-ss`,
   so a late cut no longer decodes the whole head of its clip), scaled+padded onto the
   fixed canvas at a constant `fps`. A gap entry (`clip_path == ""` — a span of the
   song with no footage) renders as black from a `color` source, which is what makes
   partial-coverage edits renderable at all — or, by `gap_fill`, as a freeze of the
   shot beside it or the song’s visualizer ([`muvid.footage.gap_fill`](muvid.footage.gap_fill.html.md#module-muvid.footage.gap_fill)), which turns
   the gap into an ordinary one-decoder cut before planning. Each intermediate is cut to an EXACT frame
   count derived from the shared song-time grid (`round(end*fps) - round(start*fps)`);
   sub-frame cuts (0 grid frames) are dropped, an exhausted source clones its last frame
   up to the count (`tpad`), and a cut whose source yields no frames at all falls back
   to black — so total frames equals `round(song_duration*fps)` by construction,
   whatever the cut count, source rates, or a clip whose audio outlives its video.

   A boundary carrying a [`Transition`](muvid.footage.edl.html.md#muvid.footage.edl.Transition) contributes a fourth
   kind of part: a **two-input** `xfade`, sitting between the two solos it blends,
   each of which is correspondingly shortened (see `_part_plan()`). TWO is the
   number that matters — the bounded-memory guarantee is O(1) in CUT count, and a
   constant number of decoders per invocation keeps it. Reaching for one filtergraph
   over all parts is exactly how the OOM below comes back. The counts still telescope:
   the `pre`/`post` terms cancel against the transition length, so the total is
   `round(song_duration*fps)` with or without transitions.
2. **Concat by stream copy** (concat demuxer) — no re-encode, no filtergraph.
3. **Mux the clean song** in the same final pass. When the master already IS the delivery
   contract (aac, 48 kHz stereo), it is still re-encoded, always: a copied AAC master
   plays its priming (22 ms late) under the contract’s “no edit list” rule (muvid#383).
   The song is encoded to the contract (aac 192k, 48 kHz stereo — verify_video’s audio check
   must be a property of the renderer, not of which song the user brought: muvid#24 B3),
   with the encoder’s priming trimmed so the song stays on its picture (muvid#379).

ffmpeg auto-applies each clip’s rotation metadata on decode (default `-autorotate 1`),
so a display-matrix portrait clip lands upright and pillarboxed, never stretched.

A cut may also carry a **look** — a compiled `looks` filter fragment
([`muvid.footage.look`](muvid.footage.look.html.md#module-muvid.footage.look)) spliced into the per-part chain by `_part_filter()`.
It is the federation seam and it is deliberately the cheapest possible one: a `-vf`
fragment adds no `-i`, so it cannot move the invariant above. That is enforced rather
than trusted, and by an ALLOWLIST rather than by refusals —
`_validate_look()` accepts only the filters
[`LOOK_FILTERS`](muvid.footage.edl.html.md#muvid.footage.edl.LOOK_FILTERS) names, and refuses a fragment that names a
container input, that is more than one linear chain, or that is not lexically closed.
The allowlist is what closes `movie=`/`amovie=` (a second container opened from
*inside* the fragment, which is the invariant leaving by the back door) and, because
`assemble_music_video` is a live per-caller MCP tool whose `edl` argument is
free-form, the filters that write the host’s disk (`metadata=…:file=`,
`deshake=filename=`, `sendcmd`, `signature`). The allowlist is a
vocabulary and bounds no PARAMETER, so the frame size a look asks for is bounded
separately against the delivery canvas (muvid#75) — `scale=8000:8000` peaks at
328 MB from a 64x48 source against 19 MB for a look that stays at canvas size,
and `pad`/`zoompan` reach the same magnitude. **Nor is a size bound a bound on
the OPTIONS that set one**: `pad`’s `aspect` and `scale`’s
`force_original_aspect_ratio` both move the frame while declaring no dimension
a bound can read, and on the production canvas both are larger than the case the
size bound refuses (590 MB and 941 MB against 403 MB). So the four filters that
can change the output geometry are allowlisted per OPTION and per positional
slot — see `_LOOK_GEOMETRY_FILTERS`.

A cut whose look is **time-varying** — a punch-in, a pan, a photo’s Ken Burns move,
anything reading the filter clock — keeps ONE clock across the parts its
transitions split it into (muvid#376). Each part is an invocation whose timeline
starts at 0, so the move used to start again at every blend (muvid#73 only warned);
now such a part is fed from the cut’s first on-screen frame, runs the look over
that whole run and is trimmed to its window afterwards (`_part_filter()`’s
`trim`), so muvid never rewrites the fragment. The EDL says which kind a look is
([`look_time_varying`](muvid.footage.edl.html.md#muvid.footage.edl.EdlEntry.look_time_varying)) because the fragment is a
bare string muvid did not author.

**:func:\`_part_plan\`’s findings go to two places**, and the second half
was missing until now: a [`AssemblyWarning`](#muvid.footage.assemble.AssemblyWarning) on stderr, *and* the `on_note`
sink the caller’s reply is built from. `assemble_music_video` is a live
per-caller MCP tool and its caller has no stderr, so a warning that reached only
stderr was a hitch the caller was billed for and never told about — the silent
no-op this module refuses everywhere else. See `_emit()`.

Deliberately NOT moviepy (its `write_videofile` runs in-process and would escape the
`$MUVID_FFMPEG_TIMEOUT_S` worker guard). Every stage runs through
[`muvid.visualize.ffmpeg.run_ffmpeg()`](muvid.visualize.ffmpeg.html.md#muvid.visualize.ffmpeg.run_ffmpeg); note the guard is **per invocation** now, so a
render’s wall-clock bound is `(parts + 1) * MUVID_FFMPEG_TIMEOUT_S` — the env var bounds
a hang, not the total render. Parts equal cuts for an untransitioned edit and approach
`2 * cuts` when every boundary is transitioned.

### Module Attributes

| [`DEFAULT_FPS`](#muvid.footage.assemble.DEFAULT_FPS)            | Default output frame rate for the assembled video.                                                                                                                                                                           |
|-------------------------------------------------------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`DEFAULT_CANVAS`](#muvid.footage.assemble.DEFAULT_CANVAS)         | 9 1080p) when the caller/genre gives none.                                                                                                                                                                                   |
| [`SHARED_HOLD_MIN_READ_S`](#muvid.footage.assemble.SHARED_HOLD_MIN_READ_S) | A held cut that several parts show (its solo and the blends beside it) and that reads more than this many seconds of source is read ONCE into a one-frame file (muvid#449): a shorter read costs less than the extra encode. |

### Functions

| [`assemble_music_video`](#muvid.footage.assemble.assemble_music_video)(cuts, song_path, ...[, ...])   | Render `cuts` (a validated, contiguous, gap-filled EDL) into `out_path`.   |
|------------------------------------------------------------------------------------------------------|----------------------------------------------------------------------------|

### Exceptions

| [`AssemblyWarning`](#muvid.footage.assemble.AssemblyWarning)   | A render-plan finding the caller should see — not an error, not silence.   |
|--------------------------------------------------------------------|----------------------------------------------------------------------------|

### *exception* muvid.footage.assemble.AssemblyWarning

Bases: [`RuntimeWarning`](https://docs.python.org/3/builtins/exceptions.html#RuntimeWarning)

A render-plan finding the caller should see — not an error, not silence.

A `RuntimeWarning` subclass, so every existing `pytest.warns(RuntimeWarning)`
and every stderr reader keeps working. It exists so the *reply* half can pick
these out: `warnings.warn` reaches a developer’s stderr and nothing else, and
[`assemble_music_video()`](muvid.mcp.footage_tools.html.md#muvid.mcp.footage_tools.assemble_music_video) is a live per-caller MCP
tool whose caller has no stderr. A warning the caller cannot see is the silent
no-op this module refuses everywhere else — so [`assemble_music_video()`](#muvid.footage.assemble.assemble_music_video)
takes an `on_note` sink and the tool returns what it collects.

A distinct class rather than a stderr filter or a `catch_warnings` block:
`catch_warnings` mutates process-global state and the connector serves
concurrent callers, so one render could swallow or steal another’s warnings.

### muvid.footage.assemble.DEFAULT_CANVAS *= (1920, 1080)*

9 1080p) when the caller/genre gives none.

* **Type:**
  Default canvas (16

### muvid.footage.assemble.DEFAULT_FPS *= 30*

Default output frame rate for the assembled video.

### muvid.footage.assemble.SHARED_HOLD_MIN_READ_S *= 1.0*

A held cut that several parts show (its solo and the blends beside it) and that reads
more than this many seconds of source is read ONCE into a one-frame file (muvid#449):
a shorter read costs less than the extra encode.

### muvid.footage.assemble.assemble_music_video(cuts, song_path, out_path, `*`, canvas=(1920, 1080), fps=30, crf=20, preset='veryfast', on_note=None, fade_out_s=0.0, should_cancel=None, tone_map=ToneMap(curve='mobius', param=None, reference_white_nits=203.0), gap_fill='black')

Render `cuts` (a validated, contiguous, gap-filled EDL) into `out_path`.

Bounded stages: one single-input ffmpeg run per cut (gaps render black unless
`gap_fill` says otherwise), a stream-copy
concat, and a final mux of the clean song for `[cuts[0].song_start,
cuts[-1].song_end]` — which, for EDLs produced by `fill_gaps`, is the whole song.
Returns `out_path`.

* **Parameters:**
  * **on_note** – optional `str -> None` sink for the render-plan findings
    `_part_plan()` raises (a transition that rounds to zero frames).
    They are ALWAYS
    raised as [`AssemblyWarning`](#muvid.footage.assemble.AssemblyWarning) as well; this is the additional
    path, and the only one a remote caller can see. `assemble_music_video`
    is a live per-caller MCP tool, so a finding that reaches only the
    server’s stderr is a hitch the caller is billed for and never told
    about. A callback rather than a changed return type, because the
    return type is a public contract and because `catch_warnings`
    mutates process-global state that concurrent renders would share.
  * **fade_out_s** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – fade the song out over this many seconds at the END of the
    render. For an edit that stops before the song does (a trimmed
    `span`), so the music does not stop dead mid-bar; `0` (the default)
    keeps the master untouched — and, for an aac/48k/2ch master, stream-copied
    bit for bit. A fade re-encodes the audio (a filter cannot run on a copy).
  * **should_cancel** – a zero-argument callable polled before every part and before the
    mux; when it returns True the render stops there (its parts are removed)
    and [`FootageCancelled`](muvid.footage.errors.html.md#muvid.footage.errors.FootageCancelled) is raised — so a
    cancelled render ends within one cut’s encode rather than minutes later.
  * **tone_map** ([`ToneMap`](muvid.footage.colour.html.md#muvid.footage.colour.ToneMap)) – how an HDR (HLG/PQ) source is brought to the SDR delivery — a
    [`ToneMap`](muvid.footage.colour.html.md#muvid.footage.colour.ToneMap) (curve, its parameter, the HDR
    luminance that becomes SDR white). The default is the measured choice of
    muvid#201; an SDR source never reads it.
  * **gap_fill** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`GapContext`](muvid.footage.gap_fill.html.md#muvid.footage.gap_fill.GapContext)], [`AssemblyCut`](muvid.footage.edl.html.md#muvid.footage.edl.AssemblyCut)]]) – what a gap entry (a span with no footage) shows — `"black"` (the
    default), `"hold"` (a freeze of the neighbouring shot), `"visualizer"`
    (the song’s audio-reactive picture), or any
    [`GapFiller`](muvid.footage.gap_fill.html.md#muvid.footage.gap_fill.GapFiller) callable. Only the picture: the
    song plays across a gap whatever fills it. See [`muvid.footage.gap_fill`](muvid.footage.gap_fill.html.md#module-muvid.footage.gap_fill).
* **Return type:**
  [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path)
