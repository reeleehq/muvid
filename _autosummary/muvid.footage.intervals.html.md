# muvid.footage.intervals

Song time and clip time as two types that cannot be mixed up (muvid#18 items 1 and 2).

A footage clip lives on two clocks. `FootageAlignment.coverage` is a stretch of SONG
time; the adjacent `duration_s` is the clip’s own length in CLIP time; both are bare
floats, and so is every in-point. [`SongInterval`](#muvid.footage.intervals.SongInterval) and [`ClipInterval`](#muvid.footage.intervals.ClipInterval) are the
same pair of numbers with a type, so a function that takes one will not silently accept
the other (they compare unequal, and neither unpacks to a tuple).

The map between them is the clip’s offset: `song = clip + offset_s` (the sign convention
of [`muvid.footage.edl.clip_in_of()`](muvid.footage.edl.html.md#muvid.footage.edl.clip_in_of)). [`subsegment()`](#muvid.footage.intervals.subsegment) applies it to a stretch of
song time and refuses, naming both intervals, a stretch the clip does not hold. It is
pure (no I/O), and TRANSLATION ONLY: a clip whose clock drifts against the song is
outside what this promises; [`muvid.footage.drift`](muvid.footage.drift.html.md#module-muvid.footage.drift) measures that, and retimes an
edit’s cuts around it.

### Functions

| [`clip_extent`](#muvid.footage.intervals.clip_extent)(a)                      | The part of clip `a` a synced cut may read: `[0, synced_length(a)]`.    |
|--------------------------------------------------------------------------------------|-------------------------------------------------------------------------|
| [`song_extent`](#muvid.footage.intervals.song_extent)(a)                      | Where on the song clip `a` plays: its `coverage`, as a type.            |
| [`subsegment`](#muvid.footage.intervals.subsegment)(a, song_start, song_end) | Which part of clip `a` plays under song time `[song_start, song_end]`.  |
| [`to_clip_time`](#muvid.footage.intervals.to_clip_time)(a, song)               | `song` seen from inside clip `a` (`clip = song - offset_s`), unchecked. |

### Classes

| [`ClipInterval`](#muvid.footage.intervals.ClipInterval)(start, end)   | A stretch of one clip's OWN time, in seconds from its first frame.   |
|-----------------------------------------------------------------------------|----------------------------------------------------------------------|
| [`SongInterval`](#muvid.footage.intervals.SongInterval)(start, end)   | A stretch of SONG time, in seconds from the song's start.            |

### *class* muvid.footage.intervals.ClipInterval(start, end)

Bases: `_Interval`

A stretch of one clip’s OWN time, in seconds from its first frame.

### *class* muvid.footage.intervals.SongInterval(start, end)

Bases: `_Interval`

A stretch of SONG time, in seconds from the song’s start.

```pycon
>>> SongInterval(1.0, 3.5).duration_s
2.5
>>> SongInterval(0.0, 1.0) == ClipInterval(0.0, 1.0)
False
```

### muvid.footage.intervals.clip_extent(a)

The part of clip `a` a synced cut may read: `[0, synced_length(a)]`.

* **Return type:**
  [`ClipInterval`](#muvid.footage.intervals.ClipInterval)

### muvid.footage.intervals.song_extent(a)

Where on the song clip `a` plays: its `coverage`, as a type.

* **Return type:**
  [`SongInterval`](#muvid.footage.intervals.SongInterval)

### muvid.footage.intervals.subsegment(a, song_start, song_end)

Which part of clip `a` plays under song time `[song_start, song_end]`.

Returns the interval asked about and the clip-time interval it maps to. Refuses a
stretch outside what the clip covers, naming the requested and the valid interval
(in both clocks).

```pycon
>>> from muvid.footage.edl import FootageAlignment as A
>>> a = A('c', 2.0, 0.9, 10.0, (2.0, 12.0))
>>> subsegment(a, 4.0, 6.0)
(SongInterval(start=4.0, end=6.0), ClipInterval(start=2.0, end=4.0))
>>> subsegment(a, 1.0, 6.0)
Traceback (most recent call last):
ValueError: song [1.000, 6.000] is outside what clip 'c' covers: song [2.000, 12.000] (its own time [0.000, 10.000])
```

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`SongInterval`](#muvid.footage.intervals.SongInterval), [`ClipInterval`](#muvid.footage.intervals.ClipInterval)]

### muvid.footage.intervals.to_clip_time(a, song)

`song` seen from inside clip `a` (`clip = song - offset_s`), unchecked.

* **Return type:**
  [`ClipInterval`](#muvid.footage.intervals.ClipInterval)
