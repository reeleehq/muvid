# muvid.footage.song_sequence

Several songs, one after another: the plan for a footage edit cut to a playlist (muvid#136).

Today a footage project has exactly one song. A longer piece (a playlist, one song per
part of a day) is the same edit over the songs laid end to end, each blending into the
next. This module is the pure half of that, with nothing rendered and no file written:

* [`song_spans()`](#muvid.footage.song_sequence.song_spans): where each song sits on the joint timeline. Song `n + 1` starts
  `crossfade_s` before song `n` ends (the two overlap while the audio crossfades);
  the picture changes at the middle of that overlap, where the picture blend is centred.
* [`plan_sequence()`](#muvid.footage.song_sequence.plan_sequence): the planner run ONCE PER SONG SPAN ([`muvid.footage.music_cut.fill_spans()`](muvid.footage.music_cut.html.md#muvid.footage.music_cut.fill_spans)
  over the part of that song the picture shows, on its own beat grid), on a share of the
  footage that no other song uses (the shared no-reuse rule), the entries shifted onto the
  joint timeline, a picture transition ([`muvid.footage.edl.Transition`](muvid.footage.edl.html.md#muvid.footage.edl.Transition)) on the first
  cut of every song after the first, and the whole edit checked by the edit gate
  ([`muvid.footage.edl.validate_edl()`](muvid.footage.edl.html.md#muvid.footage.edl.validate_edl)); a boundary the gate refuses hard-cuts instead.
* [`sequence_analysis()`](#muvid.footage.song_sequence.sequence_analysis): ONE analysis of the songs laid end to end, each on the grid
  its cuts were placed on, for whatever reads the joined song’s beats (an explanation, an
  editor’s beat lane, a promo).
* [`audio_filtergraph()`](#muvid.footage.song_sequence.audio_filtergraph): the ffmpeg `acrossfade` chain that joins the songs, as a
  string (the render hands it to ffmpeg; nothing here runs it).

The footage is shared out in the order it is given (so a chronological order survives),
contiguous and in proportion to each song’s length, by seconds of footage (a still counts
`STILL_SHARE_S`); with fewer clips than songs there is
nothing to share, every song gets them all, and the report says so.

```pycon
>>> song_spans([10.0, 20.0], crossfade_s=2.0)
[(0.0, 10.0), (8.0, 28.0)]
>>> audio_filtergraph([10.0, 20.0], crossfade_s=2.0)
'[0:a][1:a]acrossfade=d=2.000000:c1=qsin:c2=qsin[aout]'
```

### Module Attributes

| [`DFLT_CROSSFADE_S`](#muvid.footage.song_sequence.DFLT_CROSSFADE_S)      | How long one song blends into the next (seconds); never more than half the shorter song.                                                      |
|------------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------|
| [`DFLT_TRANSITION_CURVE`](#muvid.footage.song_sequence.DFLT_TRANSITION_CURVE) | The picture transition on a song boundary (a [`Transition`](muvid.footage.edl.html.md#muvid.footage.edl.Transition) curve). |
| [`DFLT_AUDIO_CURVE`](#muvid.footage.song_sequence.DFLT_AUDIO_CURVE)      | `qsin` (quarter sine) is the equal-power pair for two unrelated songs (`tri`, ffmpeg's own default, dips about 3 dB in the middle).           |

### Functions

| [`audio_filtergraph`](#muvid.footage.song_sequence.audio_filtergraph)(durations, \*[, ...])          | The ffmpeg `-filter_complex` that joins the songs' audio, `input_offset` (default 0) the index of the first song among ffmpeg's inputs, with an `acrossfade` at each boundary, its result labelled `[aout]`.                                                                                                                                                                                                                                                                                                                |
|---------------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`merged_report`](#muvid.footage.song_sequence.merged_report)(seq)                               | `seq` as ONE music-cut report, in the shape [`fill_spans()`](muvid.footage.music_cut.html.md#muvid.footage.music_cut.fill_spans) reports a single song, so what reads a report need not know there were several: counts added up, per-video measures gathered, times moved onto the joint timeline.                                                                                                                                                                                                             |
| [`mux_sequence_audio`](#muvid.footage.song_sequence.mux_sequence_audio)(songs, out, \*[, ...])        | Join the song FILES `songs` into one audio file `out` (an ffmpeg run of [`audio_filtergraph()`](#muvid.footage.song_sequence.audio_filtergraph)) and return the joint length in seconds: the songs' lengths less one crossfade per boundary, the blend clamped as [`song_spans()`](#muvid.footage.song_sequence.song_spans) clamps it.                                                                                                                                                                                     |
| [`plan_sequence`](#muvid.footage.song_sequence.plan_sequence)(songs, sources, \*[, ...])         | Free cuts of `sources` over `songs` played one after another.                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| [`sequence_analysis`](#muvid.footage.song_sequence.sequence_analysis)(songs, \*[, crossfade_s, ...]) | ONE [`Analysis`](muvid.montage.analysis.html.md#muvid.montage.analysis.Analysis) of the songs played one after another: each song's grid carried on its own (as [`plan_sequence()`](#muvid.footage.song_sequence.plan_sequence)'s planner carries it, `extend_grid()`), moved onto the joint timeline and kept where the picture shows that song, so whatever reads the beats, bars and sections of the joined song (an explanation, an editor's beat lane, a promo) reads the grids the cuts were placed on. |
| [`share_footage`](#muvid.footage.song_sequence.share_footage)(sources, durations)                | `(chunks, note)`: `sources` cut, in the order given, into one contiguous chunk per song, none shared, each in proportion to its song's length by seconds of footage (a still counts `STILL_SHARE_S`); every song keeps at least one clip.                                                                                                                                                                                                                                                                                   |
| [`song_spans`](#muvid.footage.song_sequence.song_spans)(durations, \*[, crossfade_s])         | `(start, end)` of each song on the joint timeline: each starts `crossfade_s` before the one before it ends.                                                                                                                                                                                                                                                                                                                                                                                                                 |

### Classes

| [`Song`](#muvid.footage.song_sequence.Song)(path, duration_s[, analysis])     | One song of the sequence: its file, its length, and (optionally) its analysis ([`muvid.montage.analysis.analyze()`](muvid.montage.analysis.html.md#muvid.montage.analysis.analyze); `None` analyses the file).   |
|-----------------------------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`SongSequence`](#muvid.footage.song_sequence.SongSequence)([entries, spans, report]) | The sequence plan: every cut on the joint timeline, where each song sits, and an account of it (`report`: the crossfade, each song's clips, the transitions).                                                                 |

### muvid.footage.song_sequence.DFLT_AUDIO_CURVE *= 'qsin'*

`qsin` (quarter sine) is the equal-power
pair for two unrelated songs (`tri`, ffmpeg’s own default, dips about 3 dB in the middle).

* **Type:**
  The ffmpeg `acrossfade` curve of both sides

### muvid.footage.song_sequence.DFLT_CROSSFADE_S *= 2.0*

How long one song blends into the next (seconds); never more than half the shorter song.

### muvid.footage.song_sequence.DFLT_TRANSITION_CURVE *= 'fade'*

The picture transition on a song boundary (a [`Transition`](muvid.footage.edl.html.md#muvid.footage.edl.Transition) curve).

### *class* muvid.footage.song_sequence.Song(path, duration_s, analysis=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One song of the sequence: its file, its length, and (optionally) its analysis
([`muvid.montage.analysis.analyze()`](muvid.montage.analysis.html.md#muvid.montage.analysis.analyze); `None` analyses the file).

### *class* muvid.footage.song_sequence.SongSequence(entries=list(), spans=list(), report=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

The sequence plan: every cut on the joint timeline, where each song sits, and an
account of it (`report`: the crossfade, each song’s clips, the transitions).

### muvid.footage.song_sequence.audio_filtergraph(durations, `*`, crossfade_s=2.0, curve='qsin', input_offset=0, input_format=None)

The ffmpeg `-filter_complex` that joins the songs’ audio, `input_offset`
(default 0) the index of the first song among ffmpeg’s inputs, with an `acrossfade`
at each boundary, its result labelled `[aout]`. The durations are the audio FILES’
(`acrossfade` needs each input longer than the fade). `input_format` (an
`aformat` argument) brings every input to one format first.

```pycon
>>> audio_filtergraph([30.0, 30.0, 30.0], crossfade_s=3.0).count("acrossfade")
2
>>> audio_filtergraph([30.0])
'[0:a]anull[aout]'
>>> audio_filtergraph([30.0, 30.0], crossfade_s=2.0, input_offset=1)
'[1:a][2:a]acrossfade=d=2.000000:c1=qsin:c2=qsin[aout]'
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### muvid.footage.song_sequence.merged_report(seq)

`seq` as ONE music-cut report, in the shape
[`fill_spans()`](muvid.footage.music_cut.html.md#muvid.footage.music_cut.fill_spans) reports a single song, so what reads a
report need not know there were several: counts added up, per-video measures
gathered, times moved onto the joint timeline. What differs song by song (tempo,
style, beats) is the first song’s here and each song’s own under `sequence`.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.footage.song_sequence.mux_sequence_audio(songs, out, `*`, crossfade_s=2.0, curve='qsin', durations=None, run=None, output_args=(), input_format='sample_rates=48000:channel_layouts=stereo')

Join the song FILES `songs` into one audio file `out` (an ffmpeg run of
[`audio_filtergraph()`](#muvid.footage.song_sequence.audio_filtergraph)) and return the joint length in seconds: the songs’
lengths less one crossfade per boundary, the blend clamped as [`song_spans()`](#muvid.footage.song_sequence.song_spans)
clamps it.

`durations` (default: probed from the files) are the audio files’ own lengths.
`run` (default [`muvid.visualize.ffmpeg.run_ffmpeg()`](muvid.visualize.ffmpeg.html.md#muvid.visualize.ffmpeg.run_ffmpeg)) takes the argument list
after ffmpeg’s global flags, so a caller or a test can see or replace the run. The
output’s format is its extension’s; `output_args` are ffmpeg’s output options
(codec, bitrate) for it. Raises `ValueError` for no songs, or for
`durations` that do not match them.

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

### muvid.footage.song_sequence.plan_sequence(songs, sources, \*, crossfade_s=2.0, transition_curve='fade', plan=<function fill_spans>, canvas=(1920, 1080), \*\*plan_kw)

Free cuts of `sources` over `songs` played one after another.

Each song is planned by `plan` (default [`fill_spans()`](muvid.footage.music_cut.html.md#muvid.footage.music_cut.fill_spans),
the seam a test or another planner replaces; `plan_kw` go to it, and `canvas`
to it and to the gate) over the part of it the picture shows, on its own beat grid and
its share of the footage ([`share_footage()`](#muvid.footage.song_sequence.share_footage)). The picture changes where the audio
crossfade is centred, so a song’s window starts `crossfade_s / 2` in (but the first’s)
and ends `crossfade_s / 2` early (but the last’s), and the cuts need no trimming. The
first cut of each later song blends in with a [`Transition`](muvid.footage.edl.html.md#muvid.footage.edl.Transition)
of the crossfade’s length, its in-point (and the previous cut’s) kept where the clip
has the room ([`in_point_bounds()`](muvid.footage.edl.html.md#muvid.footage.edl.in_point_bounds)). The whole edit goes through
[`validate_edl()`](muvid.footage.edl.html.md#muvid.footage.edl.validate_edl); when the gate refuses it the transitions
are dropped (hard cuts), and the report’s `gate` says what it said. `max_cuts` is
shared out over the songs by length (the gate’s cap is for the whole edit).

* **Return type:**
  [`SongSequence`](#muvid.footage.song_sequence.SongSequence)

### muvid.footage.song_sequence.sequence_analysis(songs, `*`, crossfade_s=2.0, analyse=None)

ONE [`Analysis`](muvid.montage.analysis.html.md#muvid.montage.analysis.Analysis) of the songs played one after
another: each song’s grid carried on its own (as [`plan_sequence()`](#muvid.footage.song_sequence.plan_sequence)’s planner
carries it, `extend_grid()`), moved onto the joint
timeline and kept where the picture shows that song, so whatever reads the beats,
bars and sections of the joined song (an explanation, an editor’s beat lane, a
promo) reads the grids the cuts were placed on. `parts` keeps each song’s span,
pace and carried spans; `tempo_bpm` is the songs’ tempos weighed by how long each
is shown, and `beats_per_bar` the first song’s (a song’s own: its part). A source
the songs do not share is `MIXED`; a song without a per-beat rank ranks its
beats 0.0, so the others’ accents still count. A song without an analysis is
analysed by `analyse` (default: the music cutter’s own analysis of the file).

```pycon
>>> from muvid.montage.analysis import Analysis
>>> def grid(bpm, d):
...     step = 60.0 / bpm
...     beats = tuple(round(k * step, 4) for k in range(int(d / step) + 1) if k * step < d)
...     return Analysis(duration=d, tempo_bpm=bpm, beats=beats, downbeats=beats[::4])
>>> a = sequence_analysis([Song("/a", 4.0, grid(60, 4.0)), Song("/b", 4.0, grid(120, 4.0))],
...                       crossfade_s=2.0)
>>> a.beats
(0.0, 1.0, 2.0, 3.0, 3.5, 4.0, 4.5, 5.0, 5.5)
>>> [(p.start, p.end, p.tempo_bpm) for p in a.parts], a.tempo_bpm, a.duration
([(0.0, 3.0, 60.0), (3.0, 6.0, 120.0)], 90.0, 6.0)
```

### muvid.footage.song_sequence.share_footage(sources, durations)

`(chunks, note)`: `sources` cut, in the order given, into one contiguous chunk
per song, none shared, each in proportion to its song’s length by seconds of footage
(a still counts `STILL_SHARE_S`); every song keeps at
least one clip. With fewer sources than songs every song gets them all, and `note`
says so.

```pycon
>>> from muvid.footage.music_cut import FreeSource
>>> s = [FreeSource(f"c{i}", f"/{i}.mp4", duration_s=5.0) for i in range(6)]
>>> [[x.clip_id for x in c] for c in share_footage(s, [10.0, 20.0])[0]]
[['c0', 'c1'], ['c2', 'c3', 'c4', 'c5']]
```

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`FreeSource`](muvid.footage.music_cut.html.md#muvid.footage.music_cut.FreeSource)]], [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### muvid.footage.song_sequence.song_spans(durations, `*`, crossfade_s=2.0)

`(start, end)` of each song on the joint timeline: each starts `crossfade_s`
before the one before it ends.

```pycon
>>> song_spans([30.0, 30.0, 30.0], crossfade_s=3.0)
[(0.0, 30.0), (27.0, 57.0), (54.0, 84.0)]
>>> song_spans([30.0])
[(0.0, 30.0)]
```

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`float`](https://docs.python.org/3/builtins/functions.html#float), [`float`](https://docs.python.org/3/builtins/functions.html#float)]]
