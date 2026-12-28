# muvid.lyricvid.anchored

Anchor-and-continue alignment: keep what was measured, re-align the rest after it.

A word aligner run once over a whole sung song often loses track part way through:
the opening lines come back measured, and every line after some point is
interpolated or wrong (the “bad tail”). Re-running it on the remainder fixes most of
that, because the aligner starts again from a clean slate on audio it has not yet
mis-matched. This module does that, as a wrapper over any aligner:

1. align the remaining lines against the audio from `t0` on;
2. keep the leading run of lines that were measured well enough
   ([`MIN_MEASURED`](#muvid.lyricvid.anchored.MIN_MEASURED) of their words measured, not interpolated);
3. move `t0` to just before the last kept word’s end and go to 1;
4. when a pass keeps nothing (an instrumental before the next line), slide `t0`
   on by [`SLIDE_S`](#muvid.lyricvid.anchored.SLIDE_S) and retry the same line;
5. when the slide for one line passes [`MAX_SLIDE_S`](#muvid.lyricvid.anchored.MAX_SLIDE_S) past where its search
   began (the line is sung differently from its text: an ad-lib, a changed word, a
   skipped line), give up on THAT line, go back to where its search began and go
   on with the next one (muvid#462). Without this bound one unplaceable line slid
   past every later line and lost them all.

It is a wrapper, not an aligner, so it is not an entry in [`muvid.align`](muvid.align.html.md#module-muvid.align)’s
registry: any aligner registered there (`whisperx-lite` by default) is the
per-pass measure, and a better one registered later improves this for free. The
pass is the one seam (`align_pass`); the default cuts the audio from `t0` with
ffmpeg and runs [`muvid.lyricvid.timed_text.from_lyrics_and_audio()`](muvid.lyricvid.timed_text.html.md#muvid.lyricvid.timed_text.from_lyrics_and_audio) on it.

A line the passes never place well is NOT dropped: it is given the gap between
its placed neighbours, its written words spread evenly over it with
`Word.measured=False`, so the renderer shows it and a timing editor can flag it
for correction. When passes run out ([`MAX_PASSES`](#muvid.lyricvid.anchored.MAX_PASSES)), the remaining lines are
kept as the last pass returned them (interpolated words say so too). The result
has every lyric line, and `TimedText.measured` stays the honest flag.

Last, a line’s first word is taken off the pause before it. A transcription often
starts the first word after a pause where the word before it ended, so the line lights
up while nobody sings. [`start_on_the_voice()`](#muvid.lyricvid.anchored.start_on_the_voice) moves such a start to where the voice
comes back; nothing else moves.

### Module Attributes

| [`MIN_MEASURED`](#muvid.lyricvid.anchored.MIN_MEASURED)   | A line counts as placed when at least this fraction of its words was measured.                                                                                                                                                        |
|-----------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`PAD_S`](#muvid.lyricvid.anchored.PAD_S)          | The next pass starts this long before the last kept word ends, so a word sung straight after it is not cut at its attack.                                                                                                             |
| [`SLIDE_S`](#muvid.lyricvid.anchored.SLIDE_S)        | How far `t0` slides when a pass places nothing, before the same line is retried.                                                                                                                                                      |
| [`MAX_SLIDE_S`](#muvid.lyricvid.anchored.MAX_SLIDE_S)    | How far past where its search began `t0` may slide for ONE line before that line is given up on (and filled from its neighbours).                                                                                                     |
| [`SEGMENT_RATE`](#muvid.lyricvid.anchored.SEGMENT_RATE)   | Sample rate of the cut segments (speech aligners resample to 16 kHz anyway).                                                                                                                                                          |
| [`MAX_PASSES`](#muvid.lyricvid.anchored.MAX_PASSES)     | The most passes one alignment may run.                                                                                                                                                                                                |
| [`MIN_PAUSE_S`](#muvid.lyricvid.anchored.MIN_PAUSE_S)    | A line's first word is taken off the pause before it when it spans at least this much unbroken quiet: longer than the closed consonants inside a word.                                                                                |
| [`QUIET_DB`](#muvid.lyricvid.anchored.QUIET_DB)       | A frame is quiet this far under the voice's own loud level.                                                                                                                                                                           |
| [`MIN_VOICE_S`](#muvid.lyricvid.anchored.MIN_VOICE_S)    | Sound shorter than this inside a pause (a click, a lip noise) is not the voice, and a dip shorter than this inside the voice (a creaky or wavering one) is not quiet.                                                                 |
| [`AlignPass`](#muvid.lyricvid.anchored.AlignPass)      | `(audio, t0, lyrics_file, aligner, workdir) -> TimedText` for the audio from `t0` on, with times on that SEGMENT's clock (`0` = `t0`); [`align_anchored()`](#muvid.lyricvid.anchored.align_anchored) shifts them onto the song's. |

### Functions

| [`align_anchored`](#muvid.lyricvid.anchored.align_anchored)(audio, \*, lyrics[, aligner, ...])   | Align `lyrics` to `audio` in passes, each starting after the last line placed well.   |
|------------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------|
| [`start_on_the_voice`](#muvid.lyricvid.anchored.start_on_the_voice)(lines, levels, \*[, ...])        | `lines`, each first word that was stretched back over a pause cut to its voice.       |

### muvid.lyricvid.anchored.AlignPass

`(audio, t0, lyrics_file, aligner, workdir) -> TimedText` for the audio from
`t0` on, with times on that SEGMENT’s clock (`0` = `t0`);
[`align_anchored()`](#muvid.lyricvid.anchored.align_anchored) shifts them onto the song’s.

alias of `Callable`[[[`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path), [`float`](https://docs.python.org/3/builtins/functions.html#float), [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path), `str | None`, [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path)], [`TimedText`](muvid.lyricvid.timed_text.html.md#muvid.lyricvid.timed_text.TimedText)]

### muvid.lyricvid.anchored.MAX_PASSES *= 128*

The most passes one alignment may run. Each pass runs the inner aligner once,
so this bounds the work a long song full of ad-libs can cost (and what a remote
caller choosing `aligner="anchored"` can ask for); each unplaceable line costs
up to `MAX_SLIDE_S / SLIDE_S + 1` passes. Past it, the remaining lines are
kept as the last pass gave them.

### muvid.lyricvid.anchored.MAX_SLIDE_S *= 20.0*

How far past where its search began `t0` may slide for ONE line before that
line is given up on (and filled from its neighbours). 20 s spans an instrumental
break; on a real song it is what let every line after an ad-lib be placed.

### muvid.lyricvid.anchored.MIN_MEASURED *= 0.6*

A line counts as placed when at least this fraction of its words was measured.

### muvid.lyricvid.anchored.MIN_PAUSE_S *= 0.3*

A line’s first word is taken off the pause before it when it spans at least this
much unbroken quiet: longer than the closed consonants inside a word.

### muvid.lyricvid.anchored.MIN_VOICE_S *= 0.05*

Sound shorter than this inside a pause (a click, a lip noise) is not the voice, and a
dip shorter than this inside the voice (a creaky or wavering one) is not quiet.

### muvid.lyricvid.anchored.PAD_S *= 0.25*

The next pass starts this long before the last kept word ends, so a word sung
straight after it is not cut at its attack.

### muvid.lyricvid.anchored.QUIET_DB *= -35.0*

A frame is quiet this far under the voice’s own loud level. Lower, and what leaks into
a separated voice counts as singing; higher, and a softly sung word counts as quiet
(so does one sung this far under the loudest passages of its song).

### muvid.lyricvid.anchored.SEGMENT_RATE *= 16000*

Sample rate of the cut segments (speech aligners resample to 16 kHz anyway).

### muvid.lyricvid.anchored.SLIDE_S *= 2.0*

How far `t0` slides when a pass places nothing, before the same line is retried.

### muvid.lyricvid.anchored.align_anchored(audio, \*, lyrics, aligner=None, align_pass=<function default_pass>, min_measured=0.6, pad_s=0.25, slide_s=2.0, max_slide_s=20.0, duration=None, workdir=None, transcribe_once=None, min_pause_s=0.3, on_progress=None)

Align `lyrics` to `audio` in passes, each starting after the last line placed well.

* **Parameters:**
  * **audio** ([`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path) | [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – The sung audio (a lead-vocal stem aligns best).
  * **lyrics** ([`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path) | [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – muvid’s lyrics markdown or plain text, one sung line per line.
    Section labels are kept on the result.
  * **aligner** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – Registered aligner for each pass (`None`: the installed default).
  * **align_pass** ([`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path), [`float`](https://docs.python.org/3/builtins/functions.html#float), [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`None`](https://docs.python.org/3/builtins/constants.html#None), [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path)], [`TimedText`](muvid.lyricvid.timed_text.html.md#muvid.lyricvid.timed_text.TimedText)]) – The per-pass measure ([`AlignPass`](#muvid.lyricvid.anchored.AlignPass)). Default:
    `default_pass()`.
  * **min_measured** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – Fraction of a line’s words that must be measured for the
    line to be kept from a pass.
  * **pad_s** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – The next pass starts this long before the last kept word’s end.
  * **slide_s** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – Where a pass keeps nothing, the start moves on by this much.
  * **max_slide_s** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – How far the start may slide for one line before that line
    is given up on and filled from its neighbours.
  * **duration** ([`float`](https://docs.python.org/3/builtins/functions.html#float) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – The song’s length in seconds (default: measured with ffprobe).
  * **workdir** ([`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path) | [`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – Where the passes’ files go (default: a temporary directory).
  * **transcribe_once** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – With the default pass and a faster-whisper aligner, transcribe
    the whole song once and let each pass re-run only the matcher on the words
    after its `t0` (`transcript_pass()`). Faster (66 s against about
    5 min on one 155 s song) but measured WORSE: 213 of 251 words measured
    against 234 per pass, because a transcription started at `t0` hears
    the tail afresh. Default off; `None` reads the environment variable
    `MUVID_ANCHORED_TRANSCRIBE_ONCE` (`1` turns it on). A custom
    `align_pass` is never replaced.
  * **min_pause_s** ([`float`](https://docs.python.org/3/builtins/functions.html#float) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – The shortest quiet a line’s first word is taken off
    ([`start_on_the_voice()`](#muvid.lyricvid.anchored.start_on_the_voice)); `None` leaves the passes’ starts as they are.
  * **on_progress** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)], [`None`](https://docs.python.org/3/builtins/constants.html#None)]]) – Called after every pass with `{"pass": n, "lines_done": k,
    "lines_total": N, "t0": seconds}` (`lines_done` counts lines placed or
    given up on), and once more at the end with `lines_done == lines_total`.
    An exception it raises stops the alignment.
* **Return type:**
  [`TimedText`](muvid.lyricvid.timed_text.html.md#muvid.lyricvid.timed_text.TimedText)
* **Returns:**
  A [`TimedText`](muvid.lyricvid.timed_text.html.md#muvid.lyricvid.timed_text.TimedText) holding EVERY lyric line,
  on the song’s clock, `source` `"anchored:<the last pass's source>"`. A
  line’s first word that was stretched back over the pause before it starts where
  the voice comes back ([`start_on_the_voice()`](#muvid.lyricvid.anchored.start_on_the_voice)).

### Examples

A fake pass that measures only the first remaining line, one second into
whatever segment it is given, and interpolates the rest:

```pycon
>>> from muvid.lyricvid.timed_text import Word
>>> def first_only(audio, t0, lyrics, aligner, workdir):
...     first, *rest = [r for r in lyrics.read_text().split('\n') if r]
...     lines = [Line(words=(Word(text=first, start=1.0, end=1.5),))]
...     lines += [Line(words=(Word(text=r, start=9.0, end=9.5, measured=False),))
...               for r in rest]
...     return TimedText(sections=(Section(label='*', lines=tuple(lines)),),
...                      duration=10.0, source='fake')
>>> d = Path(tempfile.mkdtemp())
>>> _ = (d / 'l.txt').write_text('One\ntwo\nthree\n')
>>> tt = align_anchored(d / 'song.wav', lyrics=d / 'l.txt',
...                     align_pass=first_only, duration=20.0, workdir=d)
>>> [(l.text, l.start) for l in tt.lines()]
[('One', 1.0), ('two', 2.25), ('three', 3.5)]
>>> tt.source, tt.measured
('anchored:fake', True)
```

### muvid.lyricvid.anchored.start_on_the_voice(lines, levels, `*`, frame_s=0.01, min_pause_s=0.3, quiet_db=-35.0)

`lines`, each first word that was stretched back over a pause cut to its voice.

A line’s first word that starts where the word before it ends and spans
`min_pause_s` or more of quiet starts where the voice comes back after the last
such quiet. A word after which the voice does not come back is left alone (it was
sung before the quiet, or its place is a guess). A return in the word’s last
`MIN_FILL_WORD_S` is taken for the next word’s attack, and does not count; an
earlier one does, even if it was a breath: levels cannot tell. A word that
carries glyph times is left alone too. Ends never move.

* **Parameters:**
  * **lines** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`Line`](muvid.lyricvid.timed_text.html.md#muvid.lyricvid.timed_text.Line)]) – The timed lines, in order.
  * **levels** ([`Sequence`](https://docs.python.org/3/library/typing.html#typing.Sequence)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – The voice’s level per frame of `frame_s`, in dB relative to its loud
    level ([`muvid.lyricvid.glyph_align.levels_db()`](muvid.lyricvid.glyph_align.html.md#muvid.lyricvid.glyph_align.levels_db)).
  * **frame_s** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – Seconds per level.
  * **min_pause_s** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – The shortest quiet that counts as a pause.
  * **quiet_db** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – A frame under this level is quiet.
* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`Line`](muvid.lyricvid.timed_text.html.md#muvid.lyricvid.timed_text.Line)]

```pycon
>>> w = lambda t, a, b: Word(text=t, start=a, end=b)
>>> lines = [Line(words=(w('one', 0.0, 1.0),)), Line(words=(w('two', 1.0, 3.0),))]
>>> sung = [0.0] * 10 + [-60.0] * 15 + [0.0] * 5  # quiet from 1.0 s to 2.5 s
>>> [x.start for x in start_on_the_voice(lines, sung, frame_s=0.1)]
[0.0, 2.5]
```
