# muvid.footage.drift

A video whose clock runs a little off the song’s (muvid#18): measure it, and map around it.

`align` places a video at ONE offset (`song = clip + offset_s`), which holds only when
the recorder’s clock agrees with the song’s. When it does not, the offset itself changes
with time, `offset(clip_t) = offset_0 + k * clip_t`, and a cut late in a long take is
out of sync although its early cuts are right. The window-by-window spans (muvid#16)
cannot show this (a drifting take reads as one span at an average offset, or as none),
so [`measure_drift()`](#muvid.footage.drift.measure_drift) listens to short windows spread over the video, each placed by
`mixing`’s own estimator, and [`fit_drift()`](#muvid.footage.drift.fit_drift) draws the line through them.

Nothing here changes a placement or an edit: [`Drift`](#muvid.footage.drift.Drift) says where in the video a
song time really is ([`Drift.clip_time()`](#muvid.footage.drift.Drift.clip_time)) and how fast to play it
([`Drift.rate`](#muvid.footage.drift.Drift.rate)), which an edit’s `slip_s` and `rate` already express.

```pycon
>>> d = fit_drift([(5.0, 10.005), (65.0, 10.065), (125.0, 10.125)])
>>> round(d.k, 6), round(d.offset_s, 6), round(d.rate, 6)
(0.001, 10.0, 0.999001)
>>> round(d.clip_time(110.1), 6)
100.0
```

### Functions

| [`fit_drift`](#muvid.footage.drift.fit_drift)(points, \*[, min_points, ...])     | The line through `(clip_time, offset)` points, robust to a few wrong ones (Theil-Sen: the median of the pairwise slopes), or `None` when they do not make one: too few, too close together, scattered more than `max_residual_s`, or with any point further than `max_outlier_s` off (a jump, not a clock).   |
|-----------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`measure_drift`](#muvid.footage.drift.measure_drift)(song_path, clip_path, \*, ...) | The drift of a video placed at `offset_s`, or `None` when it cannot be told: too short for `MIN_SPREAD_S`, or the windows that land near the offset do not make a line.                                                                                                                                       |

### Classes

| [`Drift`](#muvid.footage.drift.Drift)(k, offset_s, residual_s, n)   | `song - clip = offset_s + k * clip` (`offset_s`: the offset at the video's first frame), from `n` windows scattering `residual_s` about that line.   |
|--------------------------------------------------------------------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------|

### *class* muvid.footage.drift.Drift(k, offset_s, residual_s, n)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

`song - clip = offset_s + k * clip` (`offset_s`: the offset at the video’s
first frame), from `n` windows scattering `residual_s` about that line.

#### clip_time(song_t)

Where in the video the song time `song_t` really is.

* **Return type:**
  [`float`](https://docs.python.org/3/builtins/functions.html#float)

#### *property* rate *: [float](https://docs.python.org/3/builtins/functions.html#float)*

what a cut plays at to stay in sync.

* **Type:**
  Seconds of video per second of song

### muvid.footage.drift.fit_drift(points, `*`, min_points=3, min_spread_s=30.0, max_residual_s=0.012, max_outlier_s=0.035)

The line through `(clip_time, offset)` points, robust to a few wrong ones
(Theil-Sen: the median of the pairwise slopes), or `None` when they do not make
one: too few, too close together, scattered more than `max_residual_s`, or with
any point further than `max_outlier_s` off (a jump, not a clock).

```pycon
>>> fit_drift([(0.0, 1.0), (10.0, 1.0)]) is None  # too few, too close
True
```

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Drift`](#muvid.footage.drift.Drift)]

### muvid.footage.drift.measure_drift(song_path, clip_path, \*, clip_duration_s, offset_s, song_duration_s=None, window_s=10.0, n_windows=8, max_deviation_s=1.0, place=<function \_window_offsets>)

The drift of a video placed at `offset_s`, or `None` when it cannot be told:
too short for `MIN_SPREAD_S`, or the windows that land near the offset do not make
a line. Only the part of the video that lies on the song (`song_duration_s`, when
given) is listened to. `place`
(`(song, clip, starts, window_s) -> offsets`) is the estimator seam.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Drift`](#muvid.footage.drift.Drift)]
