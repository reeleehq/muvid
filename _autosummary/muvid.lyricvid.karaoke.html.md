# muvid.lyricvid.karaoke

Karaoke: a song and its lyrics in, a sing-along video and its bundle out.

A thin caller of the lyric-video pipeline, plus the record of what it made:

* timing: [`muvid.lyricvid.pipeline.build_timed_text()`](muvid.lyricvid.pipeline.html.md#muvid.lyricvid.pipeline.build_timed_text) on the vocal stem when
  one is given, with the `sung` aligner by default
  ([`muvid.lyricvid.sung`](muvid.lyricvid.sung.html.md#module-muvid.lyricvid.sung)), or a saved timing file;
* the look: a [`muvid.contract`](muvid.contract.html.md#module-muvid.contract) Look (the lyric production settings plus the
  karaoke dials), validated against its JSON Schema when one is given, and mapped
  onto lyric-video’s own `params` (treatment, canvas, scrim) and its local
  `background` input;
* the render: [`muvid.lyricvid.pipeline.render()`](muvid.lyricvid.pipeline.html.md#muvid.lyricvid.pipeline.render) with the `ass` renderer, so
  karaoke is a lyric video and not a second render path: one `\kf` event per line
  (muvid#458) over the Look’s background (muvid#457);
* the record: a [`muvid.contract`](muvid.contract.html.md#module-muvid.contract) Bundle beside the video, every part
  content-addressed with its provenance, validated before it is written.

What this does NOT do is any Look setting it cannot honour. `mix`, `guide`,
`key` and `tempo` are applied to the audio by the stages that make and mix the
stems, outside muvid (muvid#158: muvid imports no separator), and the production
settings other than `treatment` belong to the staged lyric production. A Look
that sets any of them is REFUSED, by name, rather than rendered without them: a
video that silently ignores “Key +2” is a plausible artifact nobody re-checks.

Every background kind is honoured (muvid#468, [`muvid.backgrounds`](muvid.backgrounds.html.md#module-muvid.backgrounds)): a
`source` is resolved first, on the timing, into a `clips` plan kept beside the
video (`<stem>.background.json`, with the fetched files in `<stem>.media/`),
then any kind is materialized into what the burn takes; a Ken Burns pass, a clip
track or a trimmed video is rendered to `<stem>.background.mp4`, and whatever it
used is credited in `<stem>.credits.json`.

### Module Attributes

| [`KARAOKE_TREATMENT`](#muvid.lyricvid.karaoke.KARAOKE_TREATMENT)   | two lines low in the frame, the live one wiped word by word.                   |
|----------------------------------------------------------------------|--------------------------------------------------------------------------------|
| [`HONOURED`](#muvid.lyricvid.karaoke.HONOURED)            | The Look keys [`make()`](#muvid.lyricvid.karaoke.make) applies. |

### Functions

| [`make`](#muvid.lyricvid.karaoke.make)(audio, \*[, lyrics, vocals, timed_text, ...])   | Make a karaoke video of `audio` with `lyrics`, and its bundle manifest.                                                        |
|-------------------------------------------------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------------------|
| [`canvas_for`](#muvid.lyricvid.karaoke.canvas_for)(export)                                   | `(width, height)` for a Look's `export` dial (width rounded to even, for H.264).                                               |
| [`unapplied_settings`](#muvid.lyricvid.karaoke.unapplied_settings)(look)                             | The Look's settings [`make()`](#muvid.lyricvid.karaoke.make) cannot apply that are set away from their default. |

### muvid.lyricvid.karaoke.HONOURED *= frozenset({'background', 'export', 'name', 'schema', 'treatment'})*

The Look keys [`make()`](#muvid.lyricvid.karaoke.make) applies. Every other key must be absent or at its
default (see [`unapplied_settings()`](#muvid.lyricvid.karaoke.unapplied_settings)).

### muvid.lyricvid.karaoke.KARAOKE_TREATMENT *: [dict](https://docs.python.org/3/builtins/stdtypes.html#dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [Any](https://docs.python.org/3/library/typing.html#typing.Any)]* *= {'direction': {'mood': 'singalong'}, 'scenes': [{'archetype': 'karaoke_wipe', 'motion': 'wipe', 'timing': {'quantize_to': 'word'}}]}*

two lines low in the frame, the
live one wiped word by word.

* **Type:**
  The treatment used when the Look names none

### muvid.lyricvid.karaoke.canvas_for(export)

`(width, height)` for a Look’s `export` dial (width rounded to even, for H.264).

```pycon
>>> canvas_for({"aspect": "9:16", "height": 1080})
(608, 1080)
>>> canvas_for({"aspect": "16:9", "height": 720})
(1280, 720)
```

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`int`](https://docs.python.org/3/builtins/functions.html#int), [`int`](https://docs.python.org/3/builtins/functions.html#int)]

### muvid.lyricvid.karaoke.make(audio, `*`, lyrics=None, vocals=None, timed_text=None, output=None, look=None, background=None, aligner='sung', title='', workdir=None)

Make a karaoke video of `audio` with `lyrics`, and its bundle manifest.

* **Parameters:**
  * **audio** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path)) – The song to play under the words (an instrumental, for karaoke).
  * **lyrics** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – The lyrics (muvid’s lyrics markdown or plain text). Aligned with
    `aligner` unless `timed_text` is given.
  * **vocals** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – The sung voice alone (a lead-vocal stem), to align the lyrics on
    while `audio` (the accompaniment) plays. Default: `audio`.
  * **timed_text** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – A saved timing file (`TimedText.to_dict` JSON), used as is.
  * **output** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – The mp4 (default `<audio stem>.karaoke.mp4` beside the audio).
    The `.ass`, the timing, the look and the bundle are written beside it.
  * **look** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path), [`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Any`](https://docs.python.org/3/library/typing.html#typing.Any)], [`None`](https://docs.python.org/3/builtins/constants.html#None)]) – A Look (a dict or a JSON file; see [`muvid.contract`](muvid.contract.html.md#module-muvid.contract)). A
    relative background `ref` resolves against the Look file’s folder.
  * **background** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – An image or a video to burn the words over; overrides the
    Look’s background.
  * **aligner** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – `sung` (the default) follows what is sung, with the lyrics as a
    strong second opinion (`sung:exact` never changes them); `anchored[:<name>]` re-aligns after the last line a
    pass placed well; or a registered aligner.
  * **title** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – The item’s title, for the bundle.
  * **workdir** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – Intermediates (default: a temporary directory).
* **Returns:**
  `output`, `ass`, `timing`, `look`, `bundle`,
  `duration_s`, `canvas`, `timing_source`, `timing_measured`, the
  render’s `meta`, and for the background `background` (the file burnt
  under the words, if any), `background_plan` and `credits` (paths, when
  written) and `background_notes`.
* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Any`](https://docs.python.org/3/library/typing.html#typing.Any)]
* **Raises:**
  [**ValueError**](https://docs.python.org/3/builtins/exceptions.html#ValueError) – The Look fails its schema, sets something this cannot apply,
      or its background cannot be made (a ref with no folder, a `source`
      with nothing usable found).

### muvid.lyricvid.karaoke.unapplied_settings(look)

The Look’s settings [`make()`](#muvid.lyricvid.karaoke.make) cannot apply that are set away from their default.

```pycon
>>> unapplied_settings({"key": 2, "tempo": 1.0})
['key']
>>> unapplied_settings({"mix": {"lead": 0.0}, "guide": {"source": "off", "volume": 0.2}})
['mix.lead']
>>> unapplied_settings({"keep_unsung": True, "emphasis": [], "treatment": {}})
['keep_unsung']
```

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]
