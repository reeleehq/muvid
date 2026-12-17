# muvid.backgrounds.render

Turn a Look `background` of any concrete kind into what the ASS burn takes (muvid#468).

The burn ([`muvid.lyricvid.render_ass`](muvid.lyricvid.render_ass.html.md#module-muvid.lyricvid.render_ass)) reads one thing behind the words: a colour,
a picture, or a video it loops. A Look’s `background` says more than that
(`kenburns` panels, a list of `clips`, a video trimmed or played once), so this
module is the step between the two: [`materialize()`](#muvid.backgrounds.render.materialize) returns a [`Materialized`](#muvid.backgrounds.render.Materialized),
a `file` (or a `colour`) plus the scrim, the credits of what it used and the notes
of anything drawn differently from what was asked.

**One renderer, not a second ffmpeg graph.** `kenburns`, `clips` and a trimmed or
play-once `video` are expressed as a [`muvid.montage.plan.Plan`](muvid.montage.plan.html.md#muvid.montage.plan.Plan) (slots, tiles,
windows, crossfades) and rendered by [`muvid.montage.render.render_plan()`](muvid.montage.render.html.md#muvid.montage.render.render_plan), whose
bounded stages (one ffmpeg per part, a stream-copy concat, one mux) already keep memory
flat in the number of cuts. [`background_plan()`](#muvid.backgrounds.render.background_plan) is the pure half: the plan, no
rendering, so a test or a UI can read it. `burns` owns the camera (`ken_burns_path`
returns a normalised `t -> Rect`); muvid only samples it into montage keyframes, and
the path is a keyword (`kenburns_path`) so a test, or a better camera, plugs in.

**The crossfade arithmetic.** montage centres a `n`-frame blend on the boundary
(`n // 2` frames of the incoming clip before it, the rest of the outgoing one after),
so a clip’s blends read `n_in / 2` frames before its slot and `n_out / 2` after.
A clip’s *footprint* is its `[in, out]` source span, and its slot is that footprint
minus the half-blends (`length = footprint - n_in / 2 - n_out / 2`) with `source_in`
moved to `in + n_in / 2`: the solo part and both blends then read exactly
`[in, out]`, never past it. Blends are even frame counts, at most a quarter of either
neighbour’s footprint, so montage’s own clamp never shortens one behind our back. The
last slot ends at `duration` with no outgoing blend, so the video is as long as the
song. Stills have no source to run out of, so their slot is the full `seconds` asked.

**Trust.** Every file passes `muvid.lyricvid.render_ass.probe_background()` before
it is used (a named still or video demuxer and codec, never a playlist or a concat list
that would make ffmpeg open other files), the same check a fetched background gets. The
frame held after a play-once video is extracted by muvid itself.

Every heavy import (montage, burns, render_ass) is inside a function:
`import muvid.backgrounds` stays light.

### Functions

| [`background_plan`](#muvid.backgrounds.render.background_plan)(background, \*, base, width, ...)   | The montage plan for a `kenburns`, `clips` or trimmed/play-once `video` background.   |
|------------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------|
| [`burns_path`](#muvid.backgrounds.render.burns_path)(index, \*, style, seed, zoom)            | `(camera, note)`: burns' `ken_burns_path` for panel `index`, as `t -> (x, y, w, h)`.  |
| [`materialize`](#muvid.backgrounds.render.materialize)(background, \*, base, width, ...)       | What the burn takes for `background`, rendered into `workdir` when it must be.        |

### Classes

| [`Materialized`](#muvid.backgrounds.render.Materialized)(\*[, file, colour, scrim, ...])   | What the burn takes behind the words, and the record of how it was made.   |
|-------------------------------------------------------------------------------------------------|----------------------------------------------------------------------------|

### *class* muvid.backgrounds.render.Materialized(`*`, file=None, colour=None, scrim=None, credits=(), notes=())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What the burn takes behind the words, and the record of how it was made.

#### colour *: [str](https://docs.python.org/3/builtins/stdtypes.html#str) | [None](https://docs.python.org/3/builtins/constants.html#None)*

`"#rrggbb"` when there is no file.

#### credits *: [tuple](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[dict](https://docs.python.org/3/builtins/stdtypes.html#dict), ...]*

`title?`, `author?`, `licence`, `source_url?` and
`used_s` (`[[in, out], ...]` of the source seconds on screen).

* **Type:**
  One per source used

#### file *: [Path](https://docs.python.org/3/library/pathlib.html#pathlib.Path) | [None](https://docs.python.org/3/builtins/constants.html#None)*

A picture or a video to burn the words over.

#### notes *: [tuple](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), ...]*

What was drawn differently from what was asked, in words.

#### scrim *: [float](https://docs.python.org/3/builtins/functions.html#float) | [None](https://docs.python.org/3/builtins/constants.html#None)*

The background’s own scrim, when it set one.

### muvid.backgrounds.render.background_plan(background, \*, base, width, height, fps, duration, kenburns_path=<function burns_path>, workdir=None)

The montage plan for a `kenburns`, `clips` or trimmed/play-once `video` background.

`None` for every kind that needs none (`none`, `colour`, `image`, a plain
looping `video`). The plan is canvas-independent (windows are normalised), so
`width` and `height` are accepted only to keep one call shape with
[`materialize()`](#muvid.backgrounds.render.materialize). `workdir` is where a play-once video’s held frame goes; it is
required only for that one case. Files named by the background are probed here, and
refused if they are not a picture or a video.

### muvid.backgrounds.render.burns_path(index, `*`, style, seed, zoom)

`(camera, note)`: burns’ `ken_burns_path` for panel `index`, as `t -> (x, y, w, h)`.

The fitted frame is treated as the image (`output_aspect = image_aspect = 1`), so
the window is square in image units and maps straight onto montage’s
square-normalised [`Window`](muvid.montage.plan.html.md#muvid.montage.plan.Window). `push` and `drift` take
no seed. `wander` is a seeded route (reeleehq/burns#52): when the installed burns
does not have it (its `ken_burns_path` takes no `seed`), `push` is drawn and
the note says so. The check is a capability test, not an `except`: an error
raised by a burns that HAS `wander` is burns’ bug and surfaces as one.

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`float`](https://docs.python.org/3/builtins/functions.html#float)], [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`float`](https://docs.python.org/3/builtins/functions.html#float), [`float`](https://docs.python.org/3/builtins/functions.html#float), [`float`](https://docs.python.org/3/builtins/functions.html#float), [`float`](https://docs.python.org/3/builtins/functions.html#float)]], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`None`](https://docs.python.org/3/builtins/constants.html#None)]

### muvid.backgrounds.render.materialize(background, \*, base, width, height, fps, duration, audio, workdir, kenburns_path=<function burns_path>)

What the burn takes for `background`, rendered into `workdir` when it must be.

`none` is black, `colour` its colour (no file). `image` and a plain looping
`video` are the file itself (probed first). `kenburns`, `clips` and a trimmed
or play-once `video` are rendered to `workdir/background.mp4` as a montage plan
over `audio` (`duration` long, at `width` x `height` and `fps`).

* **Raises:**
  [**ValueError**](https://docs.python.org/3/builtins/exceptions.html#ValueError) – a `source` background (a request: resolve it first with
      `muvid.backgrounds.resolve_background()`), an unknown kind, a ref that
      cannot be resolved here, or a file that is not a picture or a video.
* **Return type:**
  [`Materialized`](#muvid.backgrounds.render.Materialized)
