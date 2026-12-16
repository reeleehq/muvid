# muvid.footage.music_cut

Cut footage to the music — the montage half of a music video.

A music video in muvid has always assumed its footage is a RECORDING OF THE SONG — a
concert, a dance, a lip-sync — so every clip is *synced*: placed on the song by
listening to its own soundtrack ([`muvid.footage.align`](muvid.footage.align.html.md#module-muvid.footage.align)) and shown at exactly the
moment it was filmed. That is the right answer for that footage and the wrong one for
the other common case, which is the one phone galleries sell as “memories”: a day out
filmed in short clips and photos, plus a song that was never playing. There is nothing
to sync to, so the aligner rightly cannot place those clips, and an edit built only from
synced clips is mostly black.

This module is the other answer. Footage that does not contain the song is cut TO the
music instead of synced WITH it:

* **where the cuts fall** is the montage planner’s decision
  ([`muvid.montage.plan.plan_montage()`](muvid.montage.plan.html.md#muvid.montage.plan.plan_montage)): every cut on a beat, bar or section
  boundary, denser in loud sections, with the reuse policy that lets a few clips carry a
  whole song and keeps a revisited clip from showing the same stretch twice;
* **which stretch of a video each cut shows** is decided here, by the picture: the
  stretch whose visual hits ([`muvid.footage.beats.activity_signal()`](muvid.footage.beats.html.md#muvid.footage.beats.activity_signal) — the onsets of
  picture change, camera moves included) land on the beats inside the cut, and whose
  liveliness suits the section’s loudness. That is the alignment phone “memories” do
  not do;
* **how a still moves** is a named camera look (push, pull, pan) toward the photo’s
  salient region (`burns.salient_box` when `burns` is installed).

The output is ordinary [`EdlEntry`](muvid.footage.edl.html.md#muvid.footage.edl.EdlEntry) cuts with
[`source_in`](muvid.footage.edl.html.md#muvid.footage.edl.EdlEntry.source_in) set — *free* cuts — so a montage is an
edit like any other: saved, changed cut by cut, rendered by the same assembler over the
clean song. Synced and free cuts mix in one edit: [`fill_spans()`](#muvid.footage.music_cut.fill_spans) fills only the
spans it is given, which the service uses to put free cuts in the gaps a synced edit
leaves.

Pure planning: no file is written; the measurements (song analysis, picture-change
envelopes, salient boxes) come in through keyword seams with working defaults.

### Module Attributes

| [`ARCHETYPE_AUTO`](#muvid.footage.music_cut.ARCHETYPE_AUTO)    | Pick the cutting style from the song (see [`pick_archetype()`](#muvid.footage.music_cut.pick_archetype)).                                                                                                                                    |
|--------------------------------------------------------------------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`CHANNELS`](#muvid.footage.music_cut.CHANNELS)          | The extra picture channels a cut's in-point may be scored on, besides the hits on the beat of the whole picture: `subject` (the part of the change the camera's move does not explain: a person moving) and `camera` (a pan or a whip arriving). |
| [`PRESENCE_CHANNELS`](#muvid.footage.music_cut.PRESENCE_CHANNELS) | the share of a stretch that shows it.                                                                                                                                                                                                            |
| [`SEQUENCE_CHANNELS`](#muvid.footage.music_cut.SEQUENCE_CHANNELS) | `variety`, how little the stretch shows what the previous cut showed (1 - the cosine of their image embeddings), so near-identical shots are not cut next to each other.                                                                         |
| [`ALL_CHANNELS`](#muvid.footage.music_cut.ALL_CHANNELS)      | Every channel a caller may weigh.                                                                                                                                                                                                                |

### Functions

| [`channel_fits`](#muvid.footage.music_cut.channel_fits)(env, s_in, \*, length, beat_offsets)   | The hits-on-the-beat term of each measured channel at `s_in` (what the report's `on_beat_channels` averages), scored as [`choose_source_in()`](#muvid.footage.music_cut.choose_source_in) scores it; for a presence channel, the share of the stretch that shows it; for a sequence channel, how far it is from `previous` (the cut before's content row).   |
|------------------------------------------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`choose_source_in`](#muvid.footage.music_cut.choose_source_in)(env, \*, clip_duration, length)    | Where in a video a cut of `length` seconds should start: `(source_in, fit)`.                                                                                                                                                                                                                                                                                   |
| [`fill_spans`](#muvid.footage.music_cut.fill_spans)(song_path, sources, \*[, spans, ...])    | Free cuts of `sources` covering `spans` of the song (default: all of it).                                                                                                                                                                                                                                                                                      |
| [`pick_archetype`](#muvid.footage.music_cut.pick_archetype)(analysis)                            | The cutting style for a song: a slow dissolve below `SLOW_TEMPO_BPM`, hard cuts on the beat otherwise.                                                                                                                                                                                                                                                         |

### Classes

| [`Envelope`](#muvid.footage.music_cut.Envelope)(hop_s, activity, hits[, sharpness, ...])   | A video's picture-change signal on a regular grid of its own time.                                                                                       |
|------------------------------------------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`FreeSource`](#muvid.footage.music_cut.FreeSource)(clip_id, path[, kind, ...])              | One picture source a montage may cut to: a video (`duration_s` its length) or a still (`kind="still"`, `duration_s=None` — it can be held for any span). |
| [`MusicCut`](#muvid.footage.music_cut.MusicCut)([entries, report])                         | The result: free cuts for the requested spans, and an account of how they were chosen (tempo, style, how well each video's picture landed on the beat).  |

### muvid.footage.music_cut.ALL_CHANNELS *= ('subject', 'camera', 'faces', 'variety')*

Every channel a caller may weigh.

### muvid.footage.music_cut.ARCHETYPE_AUTO *= 'auto'*

Pick the cutting style from the song (see [`pick_archetype()`](#muvid.footage.music_cut.pick_archetype)).

### muvid.footage.music_cut.CHANNELS *= ('subject', 'camera')*

The extra picture channels a cut’s in-point may be scored on, besides the hits on the beat
of the whole picture: `subject` (the part of the change the camera’s move does not
explain: a person moving) and `camera` (a pan or a whip arriving). A channel is on
when `channels` gives it a weight; none is on by default.

### *class* muvid.footage.music_cut.Envelope(hop_s, activity, hits, sharpness=None, cuts=(), subject=None, faces=None, content=None, content_hop_s=0.0)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

A video’s picture-change signal on a regular grid of its own time.

Besides the whole picture’s change (`activity`, `hits`, `sharpness`), two more
channels, each present only when it was measured: `cuts`, the SHOT BOUNDARIES in
source seconds (a cut must not cross one), and `subject`, the motion the camera’s
own move does not explain (`muvid.footage.beats.MOTION`, resampled onto this
grid), from which [`channel_hits()`](#muvid.footage.music_cut.Envelope.channel_hits) separates a camera move from a subject’s.

#### channel_hits(name)

The onsets (positive change) of a channel on this grid, or `None` when it was
not measured: `subject` is the motion the camera’s move does not explain;
`camera` is an ESTIMATE of the change the whole picture shows and the subject’s
motion does not (each scaled by its own 95th percentile, the difference kept
where positive), so a pan arriving and a person moving are separate events.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[`ndarray`]

#### content *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[ndarray]* *= None*

unit embedding rows on their own grid of
`content_hop_s` seconds (`muvid.footage.beats.PICTURE_CONTENT`).

* **Type:**
  What the picture shows

#### content_of(starts, length)

For each in-point (grid step in `starts`), what the next `length` seconds
show: the mean of the content rows in that stretch (the nearest one when none
falls in it), as a unit row; `None` when it was not measured.

```pycon
>>> env = Envelope(hop_s=1.0, activity=np.zeros(4), hits=np.zeros(4),
...                content=np.array([[1.0, 0.0], [1.0, 0.0], [0.0, 1.0]]),
...                content_hop_s=1.0)
>>> env.content_of(np.array([0, 2]), 2.0).round(3).tolist()
[[1.0, 0.0], [0.0, 1.0]]
```

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[`ndarray`]

#### *classmethod* from_signals(record)

From [`muvid.footage.beats.activity_signal()`](muvid.footage.beats.html.md#muvid.footage.beats.activity_signal)’s `signals` mapping, plus,
when it holds them, `shot_cuts`, `motion` (the visual pass),
`face_presence` and `picture_content`.

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Envelope`](#muvid.footage.music_cut.Envelope)]

#### presence(name, starts, length)

For each in-point (grid step in `starts`), the share of the next `length`
seconds that shows what presence channel `name` looks for; `None` when it
was not measured.

```pycon
>>> env = Envelope(hop_s=1.0, activity=np.zeros(4), hits=np.zeros(4),
...                faces=np.array([0.0, 0.0, 1.0, 1.0]))
>>> env.presence("faces", np.array([0, 1, 2]), 2.0).tolist()
[0.0, 0.5, 1.0]
```

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[`ndarray`]

#### shots_crossed(start, length)

How many shot boundaries fall inside `[start, start + length]` (past
`SHOT_MARGIN_S` from either end); `start` may be an array of starts.

#### variety(starts, length, previous)

For each in-point, how little the stretch shows what `previous` (the cut
before’s content row) showed: `1 - cosine`, clipped to [0, 1] (0: the same
picture, 1: nothing in common); `None` when either was not measured. Not
rescaled: SigLIP’s image cosines cluster in a narrow band, so this spreads less
than a `faces` share and its weight may need to be higher to compete.

```pycon
>>> env = Envelope(hop_s=1.0, activity=np.zeros(2), hits=np.zeros(2),
...                content=np.array([[1.0, 0.0], [0.0, 1.0]]), content_hop_s=1.0)
>>> env.variety(np.array([0, 1]), 1.0, np.array([1.0, 0.0])).tolist()
[0.0, 1.0]
```

* **Return type:**
  [`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[`ndarray`]

### *class* muvid.footage.music_cut.FreeSource(clip_id, path, kind='video', duration_s=None, taken_at=None, taken_source='')

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One picture source a montage may cut to: a video (`duration_s` its length) or a
still (`kind="still"`, `duration_s=None` — it can be held for any span).

#### taken_at *: [Optional](https://docs.python.org/3/library/typing.html#typing.Optional)[[float](https://docs.python.org/3/builtins/functions.html#float)]* *= None*

When it was captured (wall-clock seconds, [`muvid.footage.capture_time`](muvid.footage.capture_time.html.md#module-muvid.footage.capture_time));
`None` when the file does not say.

#### taken_source *: [str](https://docs.python.org/3/builtins/stdtypes.html#str)* *= ''*

The tag `taken_at` came from ([`muvid.footage.capture_time`](muvid.footage.capture_time.html.md#module-muvid.footage.capture_time)), for the report.

### *class* muvid.footage.music_cut.MusicCut(entries=list(), report=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

The result: free cuts for the requested spans, and an account of how they were
chosen (tempo, style, how well each video’s picture landed on the beat).

### muvid.footage.music_cut.PRESENCE_CHANNELS *= ('faces',)*

the share of a
stretch that shows it. `faces`: a face is on screen.

* **Type:**
  Channels that are about what is IN the picture, not when it changes

### muvid.footage.music_cut.SEQUENCE_CHANNELS *= ('variety',)*

`variety`, how
little the stretch shows what the previous cut showed (1 - the cosine of their image
embeddings), so near-identical shots are not cut next to each other.

* **Type:**
  Channels about how a cut’s picture differs from the cut before it

### muvid.footage.music_cut.channel_fits(env, s_in, `*`, length, beat_offsets, names=('subject', 'camera'), previous=None)

The hits-on-the-beat term of each measured channel at `s_in` (what the report’s
`on_beat_channels` averages), scored as [`choose_source_in()`](#muvid.footage.music_cut.choose_source_in) scores it; for a
presence channel, the share of the stretch that shows it; for a sequence channel,
how far it is from `previous` (the cut before’s content row).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`float`](https://docs.python.org/3/builtins/functions.html#float)]

### muvid.footage.music_cut.choose_source_in(env, `*`, clip_duration, length, beat_offsets=(), used=(), energy=0.0, room=None, ordinal=0, channels=None, previous=None)

Where in a video a cut of `length` seconds should start: `(source_in, fit)`.

Scores every in-point on the envelope’s grid within `room` — the legal in-points,
`_room()` (a blend-less cut’s when omitted) — by three terms:

* **hits on the beat** — the mean picture-change hit at each `beat_offsets` (beats
  inside the cut, in seconds from its start), relative to the video’s own mean hit:
  above 1 means the picture changes ON the beat more than it does anywhere;
* **liveliness matched to loudness** — `energy` in [-1, 1] (quiet to loud
  section) times how lively the stretch is relative to the whole video;
* **reuse** — the fraction of the stretch already shown by another cut, penalised.

Two more channels, each a seam that does nothing until it is measured or asked for:
**shot boundaries** (`env.cuts`) are a HARD rule: a stretch that crosses one is out
unless every stretch does, and then the one crossing fewest wins; **channels**
(`{"subject": w, "camera": w}`, [`CHANNELS`](#muvid.footage.music_cut.CHANNELS)) add the hits term of that channel
(`env.channel_hits`) times its weight; a presence channel (`faces`) adds the
share of the stretch that shows it (`env.presence`) times its weight; a sequence
channel (`variety`) adds how little the stretch shows what the cut before showed
(`env.variety` against `previous`, that cut’s content row) times its weight.

`fit` is the hits term at the chosen point (0 when there are no inner beats or no
envelope). Without an envelope it falls back to a golden-ratio stride over the
room, the montage planner’s own blind rule, with reuse still avoided.

```pycon
>>> hits = np.zeros(100); hits[[20, 30]] = 1.0   # changes at 2.0 s and 3.0 s
>>> env = Envelope(hop_s=0.1, activity=np.full(100, 0.1), hits=hits)
>>> s, fit = choose_source_in(env, clip_duration=10.0, length=2.0, beat_offsets=[0.5, 1.5])
>>> round(s, 2), fit > 1
(1.5, True)
```

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`float`](https://docs.python.org/3/builtins/functions.html#float), [`float`](https://docs.python.org/3/builtins/functions.html#float)]

### muvid.footage.music_cut.fill_spans(song_path, sources, \*, spans=None, song_duration=None, analysis=None, archetype='auto', cut_feel='', cut_on='', envelope_of=None, anchor_of=<function \_default_anchor>, canvas=(1920, 1080), fps=30.0, fit='cover', size_of=<function display_size>, order='taken', affect_of=<function liveliness>, max_cuts=None, channels=None)

Free cuts of `sources` covering `spans` of the song (default: all of it).

Seams, each with a default that works: `analysis` (the song’s beats, bars and
sections — [`muvid.montage.analysis.analyze()`](muvid.montage.analysis.html.md#muvid.montage.analysis.analyze)), `envelope_of` (a video’s
picture-change [`Envelope`](#muvid.footage.music_cut.Envelope); `None` falls back to the planner’s blind stride),
`anchor_of` (a still’s focal point). `archetype` is a montage archetype with one
picture per slot, or `"auto"`; `cut_feel` a montage pace (`slow`, `steady`,
`driving`, `frantic`); `cut_on` which beats the cuts land on (a key of
[`muvid.montage.spec.CUT_ONS`](muvid.montage.spec.html.md#muvid.montage.spec.CUT_ONS): `grid`, the archetype’s default, or `accents`,
each cut nudged onto the most accented beat near it, `analysis.cut_rank`; same count
and pace). `fit` is one of `FITS`; `size_of` reads a
picture’s displayed size (for `cover`). `order` is one of `ORDERS`: by
default the pictures follow the order they were TAKEN in
(`chronological_picks()`); the report says which order applied and why.
`affect_of` (muvid#134) gives each picture’s feel — `(source, envelope) ->` a
number, higher livelier, or `None` — and the planner then puts lively pictures in
the loud sections and calm ones in the quiet sections (default `liveliness()`;
`None` turns it off). It may return an `AffectProfile` (`liveliness_profile()`)
instead of a number: a slot is then matched against the clip’s best-fitting stretch,
and the whole-clip mean (the number) is the fallback (muvid#262). It reorders pictures, so it acts in the `planner` order
only; `taken` keeps the order they were taken in. The report’s `affect` says
whether it applied. `max_cuts` (default [`MAX_EDL_ENTRIES`](muvid.footage.edl.html.md#muvid.footage.edl.MAX_EDL_ENTRIES))
is the most cuts the plan may make: past it, consecutive slots of a section are held
as one picture (`_hold_slots()`) until it fits, and the report’s `held` and
`cap_note` say so (muvid#228) — so the planner never proposes an edit the gate is
certain to refuse.

`channels` (muvid#132, default off) weighs more picture channels in each cut’s
in-point ([`choose_source_in()`](#muvid.footage.music_cut.choose_source_in)): `{"subject": 0.5, "camera": 0.5}`, and the
presence (`faces`) and sequence (`variety`) channels; the shot
boundaries `envelope_of` carries (`Envelope.cuts`) are a hard rule whenever they
are measured. The report says per video how each channel landed on the beats
(`on_beat_channels`) and how many shot boundaries a cut still crosses
(`shot_crossings`).

Returns [`MusicCut`](#muvid.footage.music_cut.MusicCut) whose `entries` are validated-shape
[`EdlEntry`](muvid.footage.edl.html.md#muvid.footage.edl.EdlEntry) free cuts, contiguous over each span, in song
order (spans with nothing in them are simply not covered — the caller’s
`fill_gaps` makes that explicit).

* **Return type:**
  [`MusicCut`](#muvid.footage.music_cut.MusicCut)

### muvid.footage.music_cut.pick_archetype(analysis)

The cutting style for a song: a slow dissolve below `SLOW_TEMPO_BPM`, hard
cuts on the beat otherwise.

```pycon
>>> class A: tempo_bpm = 80.0
>>> pick_archetype(A())
'ballad_dissolve'
```

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)
