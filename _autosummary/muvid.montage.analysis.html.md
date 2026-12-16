# muvid.montage.analysis

Measure the song and the pool: beat grid, bars, sections, and media strength.

Everything the planner needs is MEASURED here, once, and handed over as plain
records — the planner ([`muvid.montage.plan`](muvid.montage.plan.html.md#module-muvid.montage.plan)) is pure and never touches a
file. Three measurements:

**Beat grid.** `mixing.audio.beat_grid` (librosa, ISC) is the house beat
backend and is used when it is importable; `mixing` is a core dependency but
its `[beats]` extra is not, so on a bare install this module falls back to
its own small numpy estimator — spectral-flux onset strength, an
autocorrelation tempo with a log-normal prior around 120 BPM, and a comb-filter
phase search — which yields a **fixed-tempo** grid. That is honest for the
material montages are cut to and it is recorded in `Analysis.beat_source` so
nobody mistakes it for a tracked grid. Only `ImportError` is caught, and only
on the `auto` path: a `mixing` regression must surface as a traceback, not
as a quietly different grid (the `mixing` rule in the design record).

**Bars and sections.** librosa has no downbeat tracker, so downbeats are the
beat phase (0..beats_per_bar-1) with the most onset energy — a closed-form vote.
Sections, when the caller does not supply them, are derived from per-bar RMS
energy: a stretch louder than the median is a chorus, quieter is a verse, the
leading and trailing quiet runs are intro/outro. Coarse, deterministic, and
labelled `section_source="energy"` so a caller knows what it got.

**Media strength.** A photo’s strength is a closed-form function of its pixel
count and luma contrast (a 64x64 grey thumbnail decoded by ffmpeg — no Pillow).
The reuse policy reserves the strongest for the final chorus.

Module scope is stdlib-only; numpy and ffmpeg are reached inside functions.

### Functions

| [`analyze`](#muvid.montage.analysis.analyze)(audio, \*[, beats, beats_per_bar, ...])    | Measure `audio`: duration, beat grid, downbeats, bar energy, sections.                                                                                                                                  |
|-----------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`beat_grid`](#muvid.montage.analysis.beat_grid)(audio, \*[, source, duration, ...])      | `(beats, tempo_bpm, onset_env, onset_hop_s, source_name, note)`.                                                                                                                                        |
| [`derive_sections`](#muvid.montage.analysis.derive_sections)(bar_energy_db, bars, duration, \*) | Coarse sections from per-bar energy.                                                                                                                                                                    |
| [`downbeats_from_beats`](#muvid.montage.analysis.downbeats_from_beats)(beats, onset_at_beats, ...)   | Downbeats as the beat phase carrying the most onset energy.                                                                                                                                             |
| [`probe_media`](#muvid.montage.analysis.probe_media)(paths, \*, kind[, start_index])        | Measure each file: dimensions, duration (clips) and strength.                                                                                                                                           |
| [`register_section_backend`](#muvid.montage.analysis.register_section_backend)(name, detect, \*[, ...])  | Make `section_source=name` available to [`analyze()`](#muvid.montage.analysis.analyze).                                                                                                     |
| [`section_sources`](#muvid.montage.analysis.section_sources)()                                  | Every `section_source` [`analyze()`](#muvid.montage.analysis.analyze) accepts: the built-ins, then the registered backends (installed or not — an absent one refuses with what to install). |
| [`sections_from_labels`](#muvid.montage.analysis.sections_from_labels)(raw, duration)                | Caller-supplied sections, clamped to the song and gap-filled with verses.                                                                                                                               |

### Classes

| [`Analysis`](#muvid.montage.analysis.Analysis)(\*, duration, tempo_bpm, beats, ...)      | What the planner knows about the song.                                                                                                                                                                                                                                                                       |
|-----------------------------------------------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`Media`](#muvid.montage.analysis.Media)(\*, index, path, kind, width, height[, ...]) | One pool item, measured.                                                                                                                                                                                                                                                                                     |
| [`Part`](#muvid.montage.analysis.Part)(\*, start, end, tempo_bpm[, ...])             | One song of a sequence inside a joined song's analysis (muvid#136): where the picture shows it on the joint timeline (`start` to `end`, seconds), its own pace, and where its own beat grid was carried on (`carried`, joint seconds) with the note saying so (`grid_note`, its times in joint seconds too). |
| [`Section`](#muvid.montage.analysis.Section)(\*, label, start, end[, energy_db])        | A labelled stretch of the song, in seconds.                                                                                                                                                                                                                                                                  |

### Exceptions

| [`SectionBackendUnavailable`](#muvid.montage.analysis.SectionBackendUnavailable)   | A registered section backend was asked for but its package is not installed.   |
|------------------------------------------------------------------------------|--------------------------------------------------------------------------------|

### *class* muvid.montage.analysis.Analysis(`*`, duration, tempo_bpm, beats, downbeats, beats_per_bar=4, sections=(), beat_source='', section_source='', bar_energy_db=(), cut_rank=(), notes=tuple(), parts=())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What the planner knows about the song.

#### *property* beat_s *: [float](https://docs.python.org/3/builtins/functions.html#float)*

Seconds per beat at the estimated tempo.

#### cut_rank *: [tuple](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[float](https://docs.python.org/3/builtins/functions.html#float), ...]*

how worth cutting on (onset strength rank; `()` if unmeasured).

* **Type:**
  Per beat, 0..1

#### *classmethod* from_dict(d)

The inverse of `to_dict()` (as rounded) — so a measured song can be kept.

```pycon
>>> a = Analysis(duration=4.0, tempo_bpm=120.0, beats=(0.0, 0.5), downbeats=(0.0,),
...              sections=(Section(label='verse', start=0.0, end=4.0),))
>>> Analysis.from_dict(a.to_dict()) == a
True
```

* **Return type:**
  [`Analysis`](#muvid.montage.analysis.Analysis)

#### parts *: [tuple](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[Part](#muvid.montage.analysis.Part), ...]*

the
beats above are theirs, laid end to end, and `tempo_bpm` their mean weighed by
how long each is shown; `beats_per_bar` is then the FIRST song’s. A reader that
needs a song’s own pace or bar reads its part (or [`tempo_at()`](#muvid.montage.analysis.Analysis.tempo_at)).

* **Type:**
  The songs of a joined song, each on its own grid (`()` for one song)

#### ranked_beats(keep=0.5)

The `keep` fraction of beats most worth cutting on, in time order.

```pycon
>>> a = Analysis(duration=2.0, tempo_bpm=120.0, beats=(0.0, 0.5, 1.0, 1.5),
...              downbeats=(0.0,), cut_rank=(0.2, 1.0, 0.1, 0.7))
>>> a.ranked_beats(0.5)
(0.5, 1.5)
```

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`float`](https://docs.python.org/3/builtins/functions.html#float), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]

#### tempo_at(t)

The pace at `t` seconds: the tempo of the part playing then, or the song’s.

```pycon
>>> a = Analysis(duration=8.0, tempo_bpm=90.0, beats=(), downbeats=(),
...              parts=(Part(start=0.0, end=4.0, tempo_bpm=60.0),
...                     Part(start=4.0, end=8.0, tempo_bpm=120.0)))
>>> a.tempo_at(1.0), a.tempo_at(4.0), a.tempo_at(9.0)
(60.0, 120.0, 120.0)
>>> Analysis(duration=8.0, tempo_bpm=90.0, beats=(), downbeats=()).tempo_at(1.0)
90.0
```

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

### *class* muvid.montage.analysis.Media(`*`, index, path, kind, width, height, duration=None, strength=0.0, taken_at=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One pool item, measured.

`kind` is `photo`, `clip` or `cover`; `duration` is `None` for
a still; `strength` is the closed-form score the reuse policy ranks on.

#### taken_at *: [float](https://docs.python.org/3/builtins/functions.html#float) | [None](https://docs.python.org/3/builtins/constants.html#None)*

When it was captured (wall-clock seconds); `None` when unknown. Read by the
`chronological` reuse order (muvid#137).

### *class* muvid.montage.analysis.Part(`*`, start, end, tempo_bpm, beats_per_bar=4, carried=(), grid_note='', section_source='', n_sections=0)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One song of a sequence inside a joined song’s analysis (muvid#136): where the
picture shows it on the joint timeline (`start` to `end`, seconds), its own pace,
and where its own beat grid was carried on (`carried`, joint seconds) with the
note saying so (`grid_note`, its times in joint seconds too). Its beats are already
carried: nothing is carried across a part boundary. `section_source` and
`n_sections` say how its own sections were found and how many, so “no shape
found” is judged per song.

### *class* muvid.montage.analysis.Section(`*`, label, start, end, energy_db=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

A labelled stretch of the song, in seconds.

#### energy_db *: [float](https://docs.python.org/3/builtins/functions.html#float) | [None](https://docs.python.org/3/builtins/constants.html#None)*

Mean bar energy in dB (relative), when measured.

### *exception* muvid.montage.analysis.SectionBackendUnavailable

Bases: [`RuntimeError`](https://docs.python.org/3/builtins/exceptions.html#RuntimeError)

A registered section backend was asked for but its package is not installed.

### muvid.montage.analysis.analyze(audio, `*`, beats='auto', beats_per_bar=4, sections=None, section_source='energy')

Measure `audio`: duration, beat grid, downbeats, bar energy, sections.

`section_source` picks how sections are derived when none are supplied:
`"energy"` (loud bars are the chorus), `"structure"` (what repeats; one
song read as a single 230 s “chorus” by the energy rule gets real sections) or a
backend added by [`register_section_backend()`](#muvid.montage.analysis.register_section_backend) (`"msaf"` ships, off until
`msaf` is installed).
`beats="beat_this"` measures downbeats instead of voting for them.

* **Return type:**
  [`Analysis`](#muvid.montage.analysis.Analysis)

### muvid.montage.analysis.beat_grid(audio, `*`, source='auto', duration=None, with_downbeats=False)

`(beats, tempo_bpm, onset_env, onset_hop_s, source_name, note)`.

`source="beat_this"` (Beat This!, MIT; needs the `beat_this` package) also
measures downbeats: `with_downbeats=True` appends them (`()` for a source
with none) as a seventh item.

`source="auto"` tries `mixing.audio.beat_grid` and falls back to the
numpy estimator only on [`ImportError`](https://docs.python.org/3/builtins/exceptions.html#ImportError) (librosa absent). Naming a
source never falls back.

### muvid.montage.analysis.derive_sections(bar_energy_db, bars, duration, `*`, min_section_bars=4)

Coarse sections from per-bar energy. Loud = chorus, quiet = verse.

The threshold splits the bar energies in two (`_two_means_threshold()`);
interior runs shorter than `min_section_bars` (scaled down for short
songs) are absorbed into the longer neighbour; a leading/trailing quiet run
of at most `MAX_INTRO_BARS` bars is an intro/outro. A dynamically
flat song is one verse — reported as such rather than invented.

```pycon
>>> bars = [(i * 2.0, (i + 1) * 2.0) for i in range(8)]
>>> e = [-20, -20, -20, -20, -10, -10, -20, -20]
>>> [(s.label, s.start, s.end) for s in derive_sections(e, bars, 16.0)]
[('intro', 0.0, 8.0), ('chorus', 8.0, 12.0), ('outro', 12.0, 16.0)]
>>> [s.label for s in derive_sections([-20] * 8, bars, 16.0)]
['verse']
```

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`Section`](#muvid.montage.analysis.Section), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]

### muvid.montage.analysis.downbeats_from_beats(beats, onset_at_beats, beats_per_bar)

Downbeats as the beat phase carrying the most onset energy.

A closed-form vote over `beats_per_bar` candidate phases; ties go to
phase 0 (the first beat), which is also the answer when there is nothing
to vote with.

```pycon
>>> downbeats_from_beats([0, .5, 1, 1.5, 2, 2.5, 3, 3.5], [1, 0, 0, 0, 1, 0, 0, 0], 4)
(0, 2)
>>> downbeats_from_beats([0, .5, 1, 1.5, 2, 2.5, 3, 3.5], [0, 0, 1, 0, 0, 0, 1, 0], 4)
(1, 3)
```

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`float`](https://docs.python.org/3/builtins/functions.html#float), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]

### muvid.montage.analysis.probe_media(paths, `*`, kind, start_index=0)

Measure each file: dimensions, duration (clips) and strength.

A file with no video stream is refused with its path in the message — a
montage that silently skipped a photo would be a different montage.

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`Media`](#muvid.montage.analysis.Media), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]

### muvid.montage.analysis.register_section_backend(name, detect, `*`, requires=(), install_hint='', replace=False)

Make `section_source=name` available to [`analyze()`](#muvid.montage.analysis.analyze).

```pycon
>>> backend = register_section_backend("doc-demo", lambda audio, downbeats: [])
>>> "doc-demo" in section_sources()
True
>>> _ = _SECTION_BACKENDS.pop("doc-demo")
```

* **Return type:**
  `SectionBackend`

### muvid.montage.analysis.section_sources()

Every `section_source` [`analyze()`](#muvid.montage.analysis.analyze) accepts: the built-ins, then the registered
backends (installed or not — an absent one refuses with what to install).

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]

### muvid.montage.analysis.sections_from_labels(raw, duration)

Caller-supplied sections, clamped to the song and gap-filled with verses.

```pycon
>>> [(s.label, s.start, s.end) for s in sections_from_labels(
...     [{'label': 'chorus', 'start': 4, 'end': 8}], 10.0)]
[('verse', 0.0, 4.0), ('chorus', 4.0, 8.0), ('verse', 8.0, 10.0)]
```

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`Section`](#muvid.montage.analysis.Section), [`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis)]
