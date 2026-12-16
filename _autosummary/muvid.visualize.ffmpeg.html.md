# muvid.visualize.ffmpeg

Low-level ffmpeg/ffprobe primitives shared across [`muvid.visualize`](muvid.visualize.html.md#module-muvid.visualize).

Thin, dependency-free wrappers around the `ffmpeg`/`ffprobe` binaries that
`muvid.visualize` assumes on the PATH: running a command with a readable
error, probing duration and streams, checking that an optional filter was
compiled in, decoding raw PCM for an analysis pass, and measuring loudness
(EBU R128) for two-pass normalization.

Nothing here knows about music or a destination platform — it is the shared
substrate under [`muvid.visualize.canvas`](muvid.visualize.canvas.html.md#module-muvid.visualize.canvas), [`muvid.visualize.visuals`](muvid.visualize.visuals.html.md#module-muvid.visualize.visuals),
[`muvid.visualize.reactive`](muvid.visualize.reactive.html.md#module-muvid.visualize.reactive), and [`muvid.visualize.video`](muvid.visualize.video.html.md#module-muvid.visualize.video).

### Module Attributes

| [`FFMPEG_TIMEOUT_ENV_VAR`](#muvid.visualize.ffmpeg.FFMPEG_TIMEOUT_ENV_VAR)   | Env var bounding a single ffmpeg invocation's wall-clock (seconds).                                                                                                  |
|---------------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`FFMPEG_ENV_VAR`](#muvid.visualize.ffmpeg.FFMPEG_ENV_VAR)           | Env vars naming the binaries (muvid#380).                                                                                                                            |
| [`DEFAULT_LOUDNESS_I`](#muvid.visualize.ffmpeg.DEFAULT_LOUDNESS_I)       | Loudness targets, in the units EBU R128 / ffmpeg `loudnorm` uses.                                                                                                    |
| [`PCM_SAMPLE_FORMAT`](#muvid.visualize.ffmpeg.PCM_SAMPLE_FORMAT)        | little-endian 32-bit float, which is exactly `numpy.float32`'s memory layout, so an analysis pass can read the bytes straight into an array with no conversion step. |
| [`PCM_STREAM_CHUNK_S`](#muvid.visualize.ffmpeg.PCM_STREAM_CHUNK_S)       | Seconds of raw PCM each chunk of [`stream_pcm()`](#muvid.visualize.ffmpeg.stream_pcm) holds.                                                                |

### Functions

| [`apply_loudness`](#muvid.visualize.ffmpeg.apply_loudness)(audio, loudness, out)           | Write `audio` brought to `loudness` (loudnorm pass 2) as a wav at `out`.                                                                                                                                                                                                                   |
|-------------------------------------------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`binary`](#muvid.visualize.ffmpeg.binary)([tool])                                 | The command that runs `tool` (`"ffmpeg"` or `"ffprobe"`): its env override ([`FFMPEG_ENV_VAR`](#muvid.visualize.ffmpeg.FFMPEG_ENV_VAR), `FFPROBE_ENV_VAR`), else the bare name on PATH.                                                                                               |
| [`decode_pcm`](#muvid.visualize.ffmpeg.decode_pcm)(audio, \*, sample_rate[, channels]) | Decode `audio` to raw [`PCM_SAMPLE_FORMAT`](#muvid.visualize.ffmpeg.PCM_SAMPLE_FORMAT) samples on stdout.                                                                                                                                                                                |
| [`filters_of`](#muvid.visualize.ffmpeg.filters_of)(ffmpeg)                             | The filter names the `ffmpeg` binary has (cached per binary, so an env override is read for what it is and never answered with another build's filters).                                                                                                                                   |
| [`find_ffmpeg_with`](#muvid.visualize.ffmpeg.find_ffmpeg_with)(\*filters)                    | An ffmpeg on this machine that has every one of `filters`, else `None`.                                                                                                                                                                                                                    |
| [`has_filter`](#muvid.visualize.ffmpeg.has_filter)(name)                               | Whether this ffmpeg build has the `name` filter compiled in.                                                                                                                                                                                                                               |
| [`measure_loudness`](#muvid.visualize.ffmpeg.measure_loudness)(audio[, target])              | Analyse `audio` (loudnorm pass 1) and return `target` with the result.                                                                                                                                                                                                                     |
| [`media_duration`](#muvid.visualize.ffmpeg.media_duration)(media)                          | Duration of `media` in seconds.                                                                                                                                                                                                                                                            |
| [`picture_duration`](#muvid.visualize.ffmpeg.picture_duration)(media)                        | Duration of `media`'s first VIDEO stream in seconds, or `None` when none can be told.                                                                                                                                                                                                      |
| [`probe`](#muvid.visualize.ffmpeg.probe)(media)                                   | Return `ffprobe`'s `format` + `streams` JSON for `media`.                                                                                                                                                                                                                                  |
| [`require_ffmpeg`](#muvid.visualize.ffmpeg.require_ffmpeg)(\*tools)                        | Raise a helpful [`FfmpegError`](#muvid.visualize.ffmpeg.FfmpegError) if any of `tools` is not on PATH.                                                                                                                                                                             |
| [`require_filter`](#muvid.visualize.ffmpeg.require_filter)(name, \*, needed_for)           | Raise unless this ffmpeg build has the `name` filter.                                                                                                                                                                                                                                      |
| [`run_ffmpeg`](#muvid.visualize.ffmpeg.run_ffmpeg)(args, \*[, overwrite])              | Run `ffmpeg` with `args`, raising a readable error on failure.                                                                                                                                                                                                                             |
| [`stream_pcm`](#muvid.visualize.ffmpeg.stream_pcm)(audio, \*, sample_rate, channels)   | Decode `audio` to raw [`PCM_SAMPLE_FORMAT`](#muvid.visualize.ffmpeg.PCM_SAMPLE_FORMAT) samples, yielded `chunk_s` at a time — [`decode_pcm()`](#muvid.visualize.ffmpeg.decode_pcm)'s streaming twin, for a pass that must not hold a whole track (a loudness meter, muvid#219). |

### Classes

| [`Loudness`](#muvid.visualize.ffmpeg.Loudness)([integrated, true_peak, lra, measured])   | An EBU R128 loudness target, plus the measurement of a specific track.   |
|-----------------------------------------------------------------------------------------------------|--------------------------------------------------------------------------|

### Exceptions

| [`FfmpegError`](#muvid.visualize.ffmpeg.FfmpegError)   | An ffmpeg/ffprobe invocation failed, or a needed tool/filter is absent.   |
|----------------------------------------------------------------|---------------------------------------------------------------------------|

### muvid.visualize.ffmpeg.DEFAULT_LOUDNESS_I *= -14.0*

Loudness targets, in the units EBU R128 / ffmpeg `loudnorm` uses.
The defaults match what YouTube normalizes playback to, so a track mastered
here is neither turned down nor left quiet relative to the rest of a playlist.

### muvid.visualize.ffmpeg.FFMPEG_ENV_VAR *= 'MUVID_FFMPEG'*

Env vars naming the binaries (muvid#380). Unset = the `ffmpeg` / `ffprobe` on PATH,
so nothing changes. A seam rather than a PATH edit because the HDR-capable ffmpeg a
machine already holds (imageio-ffmpeg’s bundled one) is often not the one every OTHER
tool in the process should start using.

### muvid.visualize.ffmpeg.FFMPEG_TIMEOUT_ENV_VAR *= 'MUVID_FFMPEG_TIMEOUT_S'*

Env var bounding a single ffmpeg invocation’s wall-clock (seconds). Unset =
no timeout (the historical behaviour). A long-running host (the reelee MCP
connector renders synchronously over HTTP) sets this so an oversized or
adversarial input can’t pin a worker indefinitely — a belt-and-braces bound
on top of the caller’s own input-duration cap.

### *exception* muvid.visualize.ffmpeg.FfmpegError

Bases: [`RuntimeError`](https://docs.python.org/3/builtins/exceptions.html#RuntimeError)

An ffmpeg/ffprobe invocation failed, or a needed tool/filter is absent.

### *class* muvid.visualize.ffmpeg.Loudness(integrated=-14.0, true_peak=-1.0, lra=11.0, measured=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

An EBU R128 loudness target, plus the measurement of a specific track.

`measured` is the `loudnorm` analysis pass output (`None` until
[`measure_loudness()`](#muvid.visualize.ffmpeg.measure_loudness) has run). Carrying both lets [`filter_spec()`](#muvid.visualize.ffmpeg.Loudness.filter_spec)
emit the accurate two-pass filter when a measurement exists and fall back
to the (less accurate) single-pass form when it does not.

#### filter_spec()

The `loudnorm` filter string for this target.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### muvid.visualize.ffmpeg.PCM_SAMPLE_FORMAT *= 'f32le'*

little-endian 32-bit float, which is
exactly `numpy.float32`’s memory layout, so an analysis pass can read the
bytes straight into an array with no conversion step.

* **Type:**
  Sample format the raw-PCM decode emits

### muvid.visualize.ffmpeg.PCM_STREAM_CHUNK_S *= 10.0*

Seconds of raw PCM each chunk of [`stream_pcm()`](#muvid.visualize.ffmpeg.stream_pcm) holds.

### muvid.visualize.ffmpeg.apply_loudness(audio, loudness, out)

Write `audio` brought to `loudness` (loudnorm pass 2) as a wav at `out`.

A step of its own, never a link in a render’s filtergraph: `loudnorm` emits
its output late, and a render whose picture ends (`trim`, `-frames:v`,
`-t`) stopped the graph before that tail was flushed, so a normalized song
lost its last 65-130 ms (muvid#393). Run alone, it flushes at its own EOF and
the song is whole. 32-bit float, so nothing is clipped or requantized on the
way to the AAC encoder; at `AAC_SAMPLE_RATE`, because `loudnorm`
otherwise hands on its internal 192 kHz; stereo, which is what the delivery
encode downmixes to after the loudness pass anyway.

* **Return type:**
  [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path)

### muvid.visualize.ffmpeg.binary(tool='ffmpeg')

The command that runs `tool` (`"ffmpeg"` or `"ffprobe"`): its env override
([`FFMPEG_ENV_VAR`](#muvid.visualize.ffmpeg.FFMPEG_ENV_VAR), `FFPROBE_ENV_VAR`), else the bare name on PATH.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### muvid.visualize.ffmpeg.decode_pcm(audio, `*`, sample_rate, channels=1)

Decode `audio` to raw [`PCM_SAMPLE_FORMAT`](#muvid.visualize.ffmpeg.PCM_SAMPLE_FORMAT) samples on stdout.

Analysis passes (loudness envelopes, onset detection) want *samples*, not a
container. This is the single place muvid turns a media file into raw PCM,
so `$MUVID_FFMPEG_TIMEOUT_S` bounds that decode like every other one.

* **Parameters:**
  * **audio** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path)) – The media file to decode.
  * **sample_rate** ([`int`](https://docs.python.org/3/builtins/functions.html#int)) – Resample to this rate. Analysis rarely needs full quality,
    and a low rate keeps a long track’s decode cheap.
  * **channels** ([`int`](https://docs.python.org/3/builtins/functions.html#int)) – Downmix to this many channels (1 = mono).
* **Return type:**
  [`bytes`](https://docs.python.org/3/builtins/stdtypes.html#bytes)
* **Returns:**
  The raw PCM bytes — empty when ffmpeg could not decode `audio`.
  Returning empty rather than raising lets a caller treat “no usable
  audio” as “no effect” (see [`muvid.visualize.reactive.flash_filter()`](muvid.visualize.reactive.html.md#muvid.visualize.reactive.flash_filter)).

### muvid.visualize.ffmpeg.filters_of(ffmpeg)

The filter names the `ffmpeg` binary has (cached per binary, so an env override
is read for what it is and never answered with another build’s filters).

* **Return type:**
  [`frozenset`](https://docs.python.org/3/builtins/stdtypes.html#frozenset)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### muvid.visualize.ffmpeg.find_ffmpeg_with(\*filters)

An ffmpeg on this machine that has every one of `filters`, else `None`.

Looks only where an ffmpeg is already installed for another reason —
`imageio-ffmpeg`’s bundled binary — and never imports it eagerly (it is in no
extra of muvid’s). Used to turn “this ffmpeg lacks zscale” into “this one has it”.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`None`](https://docs.python.org/3/builtins/constants.html#None)

### muvid.visualize.ffmpeg.has_filter(name)

Whether this ffmpeg build has the `name` filter compiled in.

* **Return type:**
  [`bool`](https://docs.python.org/3/builtins/functions.html#bool)

### muvid.visualize.ffmpeg.measure_loudness(audio, target=None)

Analyse `audio` (loudnorm pass 1) and return `target` with the result.

Two-pass `loudnorm` is the only accurate way to hit a loudness target:
pass 1 measures the program loudness, pass 2 applies a *linear* gain from
that measurement. Single-pass loudnorm is a dynamic normalizer and will
both miss the target and squash the dynamics of music.

* **Parameters:**
  * **audio** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path)) – The audio (or video) file to measure.
  * **target** ([`Loudness`](#muvid.visualize.ffmpeg.Loudness) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – The loudness target; a default one is used when omitted.
* **Return type:**
  [`Loudness`](#muvid.visualize.ffmpeg.Loudness)
* **Returns:**
  A new [`Loudness`](#muvid.visualize.ffmpeg.Loudness) with `measured` populated.

### muvid.visualize.ffmpeg.media_duration(media)

Duration of `media` in seconds.

Falls back to the longest stream duration when the container has none.

* **Raises:**
  [**FfmpegError**](#muvid.visualize.ffmpeg.FfmpegError) – The duration could not be determined.
* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

### muvid.visualize.ffmpeg.picture_duration(media)

Duration of `media`’s first VIDEO stream in seconds, or `None` when none can
be told.

Not [`media_duration()`](#muvid.visualize.ffmpeg.media_duration): that is the container’s, normally its longest stream,
and a phone video’s audio track is often shorter or longer than its picture. A cut
that reads only the picture (`-an`) is bounded by this one (muvid#322). Matroska
and WebM give a stream no `duration` of its own, so the stream’s `DURATION` tag
(`HH:MM:SS.ffffff`) and then `nb_frames / r_frame_rate` stand in; cover art
(`attached_pic`) is not a picture track.

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float) | [`None`](https://docs.python.org/3/builtins/constants.html#None)

### muvid.visualize.ffmpeg.probe(media)

Return `ffprobe`’s `format` + `streams` JSON for `media`.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.visualize.ffmpeg.require_ffmpeg(\*tools)

Raise a helpful [`FfmpegError`](#muvid.visualize.ffmpeg.FfmpegError) if any of `tools` is not on PATH.

* **Parameters:**
  **\*tools** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Binaries to require (defaults to `ffmpeg` and `ffprobe`).
* **Raises:**
  [**FfmpegError**](#muvid.visualize.ffmpeg.FfmpegError) – With per-platform install instructions.
* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### muvid.visualize.ffmpeg.require_filter(name, `*`, needed_for)

Raise unless this ffmpeg build has the `name` filter.

Filters like `drawtext` (libfreetype) and `showcqt` (libfftw/avfilter
extras) are build-time options, so a working ffmpeg is not enough — the
specific filter has to be there.

* **Raises:**
  [**FfmpegError**](#muvid.visualize.ffmpeg.FfmpegError) – Naming the filter, the feature that needs it, and the fix.
* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### muvid.visualize.ffmpeg.run_ffmpeg(args, `*`, overwrite=True)

Run `ffmpeg` with `args`, raising a readable error on failure.

* **Parameters:**
  * **args** ([`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]) – Arguments after the global flags (inputs, filters, output).
  * **overwrite** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – Pass `-y` (overwrite the output without prompting).
* **Return type:**
  [`CompletedProcess`](https://docs.python.org/3/library/subprocess.html#subprocess.CompletedProcess)
* **Returns:**
  The completed process.
* **Raises:**
  [**FfmpegError**](#muvid.visualize.ffmpeg.FfmpegError) – ffmpeg exited non-zero; the message carries the tail of
      stderr and the full command, which is what you actually need to
      debug a filtergraph.

### muvid.visualize.ffmpeg.stream_pcm(audio, `*`, sample_rate, channels, chunk_s=10.0)

Decode `audio` to raw [`PCM_SAMPLE_FORMAT`](#muvid.visualize.ffmpeg.PCM_SAMPLE_FORMAT) samples, yielded `chunk_s` at
a time — [`decode_pcm()`](#muvid.visualize.ffmpeg.decode_pcm)’s streaming twin, for a pass that must not hold a whole
track (a loudness meter, muvid#219).

Bounded by `$MUVID_FFMPEG_TIMEOUT_S` like every other decode (`_run_bounded()`):
the whole decode, not each read — a watchdog kills ffmpeg when it runs out, and the
generator raises [`FfmpegError`](#muvid.visualize.ffmpeg.FfmpegError). A failed decode raises too, with ffmpeg’s
message; unlike [`decode_pcm()`](#muvid.visualize.ffmpeg.decode_pcm) there is no “no effect” to fall back on. Closing
the generator early stops ffmpeg.

* **Return type:**
  [`Iterator`](https://docs.python.org/3/library/typing.html#typing.Iterator)[[`bytes`](https://docs.python.org/3/builtins/stdtypes.html#bytes)]
