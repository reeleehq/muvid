# muvid.footage.gap_fill

What a gap in an edit shows: the assembler’s `gap_fill` seam.

A gap is a span of the song with no footage — an explicit gap entry
(`is_gap`, made by
[`fill_gaps()`](muvid.footage.edl.html.md#muvid.footage.edl.fill_gaps)), which reaches the assembler as an
[`AssemblyCut`](muvid.footage.edl.html.md#muvid.footage.edl.AssemblyCut) with `clip_path == ""`. The SONG plays on
across it either way: the assembler muxes the master over the whole edit, so a filler
only ever chooses the PICTURE.

A filler is a strategy, `GapContext -> AssemblyCut`: it receives one gap and its
neighbours and returns the cut to render in its place. Returning the gap itself keeps it
black; returning a cut with a source makes the gap render exactly like footage — the same
per-cut chain, the same frame grid, the same transitions at its boundaries — so nothing
downstream of this module knows a gap was filled. Built-ins, by name:

- `"black"` (the default) — the gap renders black, as it always has.
- `"hold"` — a freeze of the shot beside it: the previous shot’s last frame, or the
  next shot’s first frame for a gap at the head of the song. A held frame is a cut at
  speed ZERO (`rate=0`): every in-point the assembler derives is `clip_in + k * rate`,
  so the frame stays put across any blend that splits the gap into parts.
- `"visualizer"` — the song’s own audio-reactive picture over the gap
  ([`muvid.visualize.visuals`](muvid.visualize.visuals.html.md#module-muvid.visualize.visuals), `"cqt"` unless told otherwise), rendered once per gap
  from the song alone, so the gap stays a one-decoder part.
  ```pycon
  >>> sorted(list_gap_fills())
  ['black', 'hold', 'visualizer']
  ```

Anything else plugs in as a callable — [`functools.partial()`](https://docs.python.org/3/library/functools.html#functools.partial) of
[`visualizer_fill()`](#muvid.footage.gap_fill.visualizer_fill) with another `visual`, or your own function.

### Module Attributes

| [`HELD_LOOKBACK_S`](#muvid.footage.gap_fill.HELD_LOOKBACK_S)    | A held cut reads a window of source ENDING at its held moment and keeps the last frame decoded (the frame on screen then): this far back, so a frame that started before the moment is in it even at low source rates...                       |
|---------------------------------------------------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`HELD_SLACK_S`](#muvid.footage.gap_fill.HELD_SLACK_S)       | ...and this far past it, so a frame starting exactly AT the moment is too.                                                                                                                                                                     |
| [`VISUAL_PREROLL_S`](#muvid.footage.gap_fill.VISUAL_PREROLL_S)   | A visualizer gap's song input is seeked this far before the window it draws, and the rest is cut by `atrim` on decoded samples: the song is not decoded from 0 for every gap, and the visual's analysis has some audio before its first frame. |
| [`DEFAULT_GAP_VISUAL`](#muvid.footage.gap_fill.DEFAULT_GAP_VISUAL) | needs no cover image.                                                                                                                                                                                                                          |
| [`GapFiller`](#muvid.footage.gap_fill.GapFiller)          | one gap in, the cut to render in its place out.                                                                                                                                                                                                |

### Functions

| [`black_fill`](#muvid.footage.gap_fill.black_fill)(ctx)                                    | The gap as it is: the assembler renders a source-less cut black.                                                                                                                         |
|-----------------------------------------------------------------------------------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`fill_gap_cuts`](#muvid.footage.gap_fill.fill_gap_cuts)(cuts, gap_fill, \*, song_path, ...)  | `cuts` with every gap replaced by what `gap_fill` returns for it.                                                                                                                        |
| [`hold_fill`](#muvid.footage.gap_fill.hold_fill)(ctx)                                     | A freeze of the neighbouring shot: the previous one's last frame, else the next one's first frame; black when neither neighbour is footage.                                              |
| [`list_gap_fills`](#muvid.footage.gap_fill.list_gap_fills)()                                   | The names of every registered gap filler.                                                                                                                                                |
| [`register_gap_fill`](#muvid.footage.gap_fill.register_gap_fill)(name)                            | Register a gap filler under `name` (the open-closed seam).                                                                                                                               |
| [`resolve_gap_fill`](#muvid.footage.gap_fill.resolve_gap_fill)(gap_fill)                         | A filler from a registered name or a callable; a [`ValueError`](https://docs.python.org/3/builtins/exceptions.html#ValueError) otherwise.                                                |
| [`visualizer_fill`](#muvid.footage.gap_fill.visualizer_fill)(ctx, \*[, visual, image, options]) | The song's own visualizer over the gap — `visual` is any [`list_visuals()`](muvid.visualize.visuals.html.md#muvid.visualize.visuals.list_visuals) name or a visual callable. |

### Classes

| [`GapContext`](#muvid.footage.gap_fill.GapContext)(gap, prev, next, index, ...)   | One gap, what surrounds it, and what a filler may need to render its picture.   |
|--------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------|

### muvid.footage.gap_fill.DEFAULT_GAP_VISUAL *= 'cqt'*

needs no cover image.

* **Type:**
  The visual [`visualizer_fill()`](#muvid.footage.gap_fill.visualizer_fill) draws when none is named

### *class* muvid.footage.gap_fill.GapContext(gap, prev, next, index, song_path, edit_span, canvas, fps, workdir, crf, preset)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One gap, what surrounds it, and what a filler may need to render its picture.

#### gap

The gap cut (`clip_path == ""`).

* **Type:**
  [`AssemblyCut`](muvid.footage.edl.html.md#muvid.footage.edl.AssemblyCut)

#### prev

The cut before it, or `None` at the head of the edit.

* **Type:**
  [`AssemblyCut`](muvid.footage.edl.html.md#muvid.footage.edl.AssemblyCut) | [`None`](https://docs.python.org/3/builtins/constants.html#None)

#### next

The cut after it, or `None` at the tail.

* **Type:**
  [`AssemblyCut`](muvid.footage.edl.html.md#muvid.footage.edl.AssemblyCut) | [`None`](https://docs.python.org/3/builtins/constants.html#None)

#### index

The gap’s position in the edit (stable, so a filler can name files by it).

* **Type:**
  [`int`](https://docs.python.org/3/builtins/functions.html#int)

#### song_path

The song the edit is cut to.

* **Type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

#### edit_span

`(start, end)` of the whole edit in song time.

* **Type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`float`](https://docs.python.org/3/builtins/functions.html#float), [`float`](https://docs.python.org/3/builtins/functions.html#float)]

#### canvas

`(width, height)` of the delivery canvas.

* **Type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`int`](https://docs.python.org/3/builtins/functions.html#int), [`int`](https://docs.python.org/3/builtins/functions.html#int)]

#### fps

The render frame rate.

* **Type:**
  [`int`](https://docs.python.org/3/builtins/functions.html#int)

#### workdir

A per-render directory a filler may write intermediates into.

* **Type:**
  [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path)

#### crf

The intermediate encode’s quality, as the assembler’s parts use.

* **Type:**
  [`int`](https://docs.python.org/3/builtins/functions.html#int)

#### preset

The intermediate encode’s x264 preset.

* **Type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

#### *property* lead_s *: [float](https://docs.python.org/3/builtins/functions.html#float)*

Seconds of picture a blend INTO the gap shows before the gap starts.

#### *property* trail_s *: [float](https://docs.python.org/3/builtins/functions.html#float)*

Seconds of picture a blend OUT of the gap shows after the gap ends.

### muvid.footage.gap_fill.GapFiller

one gap in, the cut to render in its place out.

* **Type:**
  A filler

alias of `Callable`[[[`GapContext`](#muvid.footage.gap_fill.GapContext)], [`AssemblyCut`](muvid.footage.edl.html.md#muvid.footage.edl.AssemblyCut)]

### muvid.footage.gap_fill.HELD_LOOKBACK_S *= 0.5*

A held cut reads a window of source ENDING at its held moment and keeps the last
frame decoded (the frame on screen then): this far back, so a frame that started
before the moment is in it even at low source rates…

### muvid.footage.gap_fill.HELD_SLACK_S *= 0.001*

…and this far past it, so a frame starting exactly AT the moment is too.

### muvid.footage.gap_fill.VISUAL_PREROLL_S *= 1.0*

A visualizer gap’s song input is seeked this far before the window it draws, and
the rest is cut by `atrim` on decoded samples: the song is not decoded from 0 for
every gap, and the visual’s analysis has some audio before its first frame.

### muvid.footage.gap_fill.black_fill(ctx)

The gap as it is: the assembler renders a source-less cut black.

* **Return type:**
  [`AssemblyCut`](muvid.footage.edl.html.md#muvid.footage.edl.AssemblyCut)

### muvid.footage.gap_fill.fill_gap_cuts(cuts, gap_fill, , song_path, canvas, fps, workdir, crf, preset, checkpoint=None)

`cuts` with every gap replaced by what `gap_fill` returns for it.

A gap that owns no frame on the render grid and carries no blend is left alone (it
renders nothing). Neighbours are the ORIGINAL cuts, so a filler never holds a frame
of another gap’s filler. Song time is untouched: each returned cut spans exactly the
gap it replaces. `checkpoint(where)` is called before each gap is filled (the
assembler’s cancel check: a filler may encode).

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`AssemblyCut`](muvid.footage.edl.html.md#muvid.footage.edl.AssemblyCut)]

### muvid.footage.gap_fill.hold_fill(ctx)

A freeze of the neighbouring shot: the previous one’s last frame, else the next
one’s first frame; black when neither neighbour is footage.

The held cut keeps the shot’s source, colour, look and framing (its END window for a
moving crop, so the freeze is the frame that was on screen) and the GAP’s own span
and incoming transition. A time-varying look runs its move again over the freeze,
from its start: a look’s clock cannot be stopped from outside the fragment. When the
held frame cannot be read (a clip whose audio outlives its video), the assembler’s
usual fallback renders the gap black and says so in its notes.

* **Return type:**
  [`AssemblyCut`](muvid.footage.edl.html.md#muvid.footage.edl.AssemblyCut)

### muvid.footage.gap_fill.list_gap_fills()

The names of every registered gap filler.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### muvid.footage.gap_fill.register_gap_fill(name)

Register a gap filler under `name` (the open-closed seam).

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`GapContext`](#muvid.footage.gap_fill.GapContext)], [`AssemblyCut`](muvid.footage.edl.html.md#muvid.footage.edl.AssemblyCut)]], [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`GapContext`](#muvid.footage.gap_fill.GapContext)], [`AssemblyCut`](muvid.footage.edl.html.md#muvid.footage.edl.AssemblyCut)]]

### muvid.footage.gap_fill.resolve_gap_fill(gap_fill)

A filler from a registered name or a callable; a [`ValueError`](https://docs.python.org/3/builtins/exceptions.html#ValueError) otherwise.

```pycon
>>> resolve_gap_fill("black") is black_fill
True
>>> resolve_gap_fill("mauve")
Traceback (most recent call last):
  ...
ValueError: unknown gap_fill 'mauve'; registered: black, hold, visualizer (or pass a callable)
```

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`GapContext`](#muvid.footage.gap_fill.GapContext)], [`AssemblyCut`](muvid.footage.edl.html.md#muvid.footage.edl.AssemblyCut)]

### muvid.footage.gap_fill.visualizer_fill(ctx, , visual='cqt', image=None, options=None)

The song’s own visualizer over the gap — `visual` is any
[`list_visuals()`](muvid.visualize.visuals.html.md#muvid.visualize.visuals.list_visuals) name or a visual callable.

Rendered once per gap, from the song alone, as a silent intermediate in
`ctx.workdir` that also covers the blends at the gap’s two boundaries; the gap then
becomes an ordinary cut over that file. The audio driving the picture is cut from
the song by `atrim` on decoded samples, the way the assembler cuts the song it
muxes, so the picture reacts to the music the viewer hears at that moment.
`image`/`options` go to the visual (a cover for `"still"`/`"ken_burns"`, knobs
such as `tint`).

* **Return type:**
  [`AssemblyCut`](muvid.footage.edl.html.md#muvid.footage.edl.AssemblyCut)
