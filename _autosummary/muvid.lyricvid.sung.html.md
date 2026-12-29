# muvid.lyricvid.sung

Time the words of any recorded song: hear it, reconcile with the written lyrics, place on the voice.

Written lyrics are often not exactly what is sung: a line comes back once more, a word is
changed, an ad-lib is not written down. And a transcription of singing mishears words. So
neither is the truth here ([`align_sung()`](#muvid.lyricvid.sung.align_sung)):

1. **Hear.** The voice (best a separated vocal stem) is cut where it pauses and each
   piece is transcribed on its own ([`hear()`](#muvid.lyricvid.sung.hear)), so a piece the recogniser loses or
   loops on does not take the rest of the song with it.
2. **Reconcile** ([`reconcile()`](#muvid.lyricvid.sung.reconcile)). The written and the heard words are aligned as two
   sequences. Where they differ, **the written word wins** unless the sound itself clearly
   fits the heard one better, measured by the letter model of step 3 and
   [`WRITTEN_MARGIN`](#muvid.lyricvid.sung.WRITTEN_MARGIN). A repeated or added line is kept by the same rule, and a written
   > word nobody heard stays, marked for review. With no written lyrics, the heard words are
   > the lyrics.
3. **Place.** The reconciled words are forced onto the voice, all at once, by a letter-level
   speech model (CTC forced alignment, [`ctc_align()`](#muvid.lyricvid.sung.ctc_align)), which may pass over sounds
   between lines that no word covers. A word that follows a pause starts where the voice
   does.

A time is never invented silently: a word is `measured` only when the letter model is
sure enough of it ([`MIN_CONFIDENCE`](#muvid.lyricvid.sung.MIN_CONFIDENCE)) or the transcription puts the same word at the
same place ([`AGREE_S`](#muvid.lyricvid.sung.AGREE_S)). The others carry their best estimate with `measured=False`,
for a person to check.

Every model runs locally. The two are seams: `hear` (faster-whisper) and `letters`
([`LETTER_MODELS`](#muvid.lyricvid.sung.LETTER_MODELS), by language). In a language with no letter model the words take the
transcription’s times and the written word always wins.

### Module Attributes

| [`WRITTEN_MARGIN`](#muvid.lyricvid.sung.WRITTEN_MARGIN)   | How much better (log-likelihood, nats) the sound must fit the heard words than the written ones before the written ones give way.                                                   |
|-------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`SWAP_CONFIDENCE`](#muvid.lyricvid.sung.SWAP_CONFIDENCE)  | How much better (log-likelihood, nats) the sound must fit the heard words than the written ones before the written ones give way.                                                   |
| [`ADDED_CONFIDENCE`](#muvid.lyricvid.sung.ADDED_CONFIDENCE) | Words heard where none are written (a line sung once more, an ad-lib) are put in when the transcription is this sure of them (0 to 1, their mean) and there are at least this many. |
| [`ADDED_WORDS`](#muvid.lyricvid.sung.ADDED_WORDS)      | Words heard where none are written (a line sung once more, an ad-lib) are put in when the transcription is this sure of them (0 to 1, their mean) and there are at least this many. |
| [`MIN_CONFIDENCE`](#muvid.lyricvid.sung.MIN_CONFIDENCE)   | The letter model's own confidence (0 to 1) from which a word counts as measured.                                                                                                    |
| [`AGREE_S`](#muvid.lyricvid.sung.AGREE_S)          |                                                                                                                                                                                     |
| [`LETTER_MODELS`](#muvid.lyricvid.sung.LETTER_MODELS)    | `(Hugging Face repo, revision, file)` of an ONNX export of a wav2vec2 CTC model with its `vocab.json`.                                                                              |

### Functions

| [`align_sung`](#muvid.lyricvid.sung.align_sung)(audio, \*[, lyrics, language, ...])   | Time the words sung in `audio`, with or without written `lyrics`.                                                   |
|---------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------|
| [`hear`](#muvid.lyricvid.sung.hear)(pcm, pieces, \*[, language, model_size])    | Transcribe `pieces` (seconds, in order) of 16 kHz mono samples, each on its own, with faster-whisper (local, free). |
| [`reconcile`](#muvid.lyricvid.sung.reconcile)(lines, heard, \*[, gain, margin])      | The words that were sung, from the written `lines` and the `heard` words.                                           |
| [`ctc_align`](#muvid.lyricvid.sung.ctc_align)(log_probs, words, line_of, \*[, ...])  | Force `words` (each a list of token columns) onto the frames, in order.                                             |
| [`letter_model`](#muvid.lyricvid.sung.letter_model)(language)                           | The letter model for `language` (downloaded once, about 95 MB), or None.                                            |
| [`voice_pieces`](#muvid.lyricvid.sung.voice_pieces)(levels, \*[, frame_s, ...])         | Cut a song at its pauses: `(start, end)` seconds, the silence between left out.                                     |
| [`lines_from_heard`](#muvid.lyricvid.sung.lines_from_heard)(heard, \*[, pause_s])           | Lines to sing from, when nobody wrote any: broken at pauses, capitals, punctuation.                                 |

### Classes

| [`Heard`](#muvid.lyricvid.sung.Heard)(text, start, end[, confidence])            | One word of the transcription.                                                     |
|---------------------------------------------------------------------------------------------------|------------------------------------------------------------------------------------|
| [`Hearing`](#muvid.lyricvid.sung.Hearing)(words[, language])                       | What was heard, and in which language (an ISO code, e.g. `"en"`).                  |
| [`SungLine`](#muvid.lyricvid.sung.SungLine)([words, text, label, changed])          | A line of the reconciled lyric; `changed` when it is not the written line.         |
| [`SungWord`](#muvid.lyricvid.sung.SungWord)(text[, written, heard])                 | A word of the reconciled lyric: where it is in the written and in the heard words. |
| [`Placed`](#muvid.lyricvid.sung.Placed)(start, end, confidence)                   | Where a word's letters were found: frames `[start, end)` and how sure (0 to 1).    |
| [`LetterModel`](#muvid.lyricvid.sung.LetterModel)(\*, log_probs, tokens[, blank, ...]) | A CTC model that says, per frame, which letter is being sung.                      |

### muvid.lyricvid.sung.ADDED_CONFIDENCE *= 0.8*

Words heard where none are written (a line sung once more, an ad-lib) are put in when the
transcription is this sure of them (0 to 1, their mean) and there are at least this many.
Leaving a sung line out leaves the singer with no words, and the letter model scores real
ones (held, shouted, hummed) too low to be asked. Fewer words, where a stray one only
distracts, must also fit the sound better than nothing.

### muvid.lyricvid.sung.ADDED_WORDS *= 3*

Words heard where none are written (a line sung once more, an ad-lib) are put in when the
transcription is this sure of them (0 to 1, their mean) and there are at least this many.
Leaving a sung line out leaves the singer with no words, and the letter model scores real
ones (held, shouted, hummed) too low to be asked. Fewer words, where a stray one only
distracts, must also fit the sound better than nothing.

### muvid.lyricvid.sung.AGREE_S *= 0.4*

… or the transcription has the word starting or ending within this of its place.

### *class* muvid.lyricvid.sung.Heard(text, start, end, confidence=1.0)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One word of the transcription.

### *class* muvid.lyricvid.sung.Hearing(words, language='en')

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

What was heard, and in which language (an ISO code, e.g. `"en"`).

### muvid.lyricvid.sung.LETTER_MODELS *: [dict](https://docs.python.org/3/builtins/stdtypes.html#dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [tuple](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [str](https://docs.python.org/3/builtins/stdtypes.html#str), [str](https://docs.python.org/3/builtins/stdtypes.html#str)]]* *= {'en': ('Xenova/wav2vec2-base-960h', 'a19f851', 'onnx/model_quantized.onnx')}*

`(Hugging Face repo, revision, file)` of an ONNX export of a
wav2vec2 CTC model with its `vocab.json`. Permissive licences only (the English one is
a conversion of facebook/wav2vec2-base-960h, Apache-2.0); a language without a row takes the transcription’s times.

* **Type:**
  Letter models by language

### *class* muvid.lyricvid.sung.LetterModel(`*`, log_probs, tokens, blank=0, space=None, frame_s=0.02)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

A CTC model that says, per frame, which letter is being sung.

`log_probs(pcm)` gives `frames x tokens` log-probabilities for 16 kHz mono samples;
`tokens` maps each letter to its column; `blank` is CTC’s “nothing new” column and
`space` the word separator’s (or None).

#### spell(word)

The columns of `word`’s letters; empty when it has none the model knows.

```pycon
>>> m = LetterModel(log_probs=None, tokens={'A': 1, 'E': 2, 'M': 3, "'": 4})
>>> m.spell('même'), m.spell("’am"), m.spell('42')
([3, 2, 3, 2], [1, 3], [])
```

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`int`](https://docs.python.org/3/builtins/functions.html#int)]

### muvid.lyricvid.sung.MIN_CONFIDENCE *= 0.2*

The letter model’s own confidence (0 to 1) from which a word counts as measured.

### *class* muvid.lyricvid.sung.Placed(start, end, confidence)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

Where a word’s letters were found: frames `[start, end)` and how sure (0 to 1).

### muvid.lyricvid.sung.SWAP_CONFIDENCE *= 0.5*

How much better (log-likelihood, nats) the sound must fit the heard words than the
written ones before the written ones give way. A wrong swap puts a misheard word on the
screen in place of the right one, which is worse than leaving a small change unsung, so
this is set above the scores mishearings reach on sung vocals. A transcription that is
itself unsure can still score higher, so it must also be this sure (0 to 1, the mean of
its words).

### *class* muvid.lyricvid.sung.SungLine(words=list(), text='', label='\*', changed=False)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

A line of the reconciled lyric; `changed` when it is not the written line.

### *class* muvid.lyricvid.sung.SungWord(text, written=None, heard=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

A word of the reconciled lyric: where it is in the written and in the heard words.

### muvid.lyricvid.sung.WRITTEN_MARGIN *= 13.0*

How much better (log-likelihood, nats) the sound must fit the heard words than the
written ones before the written ones give way. A wrong swap puts a misheard word on the
screen in place of the right one, which is worse than leaving a small change unsung, so
this is set above the scores mishearings reach on sung vocals. A transcription that is
itself unsure can still score higher, so it must also be this sure (0 to 1, the mean of
its words).

### muvid.lyricvid.sung.align_sung(audio, \*, lyrics=None, language=None, hear=<function hear>, letters=<functools._lru_cache_wrapper object>, margin=13.0, exact=False, duration=None, on_progress=None)

Time the words sung in `audio`, with or without written `lyrics`.

* **Parameters:**
  * **audio** ([`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path) | [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – The recording; a separated vocal stem is much better than a full mix.
  * **lyrics** ([`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path) | [`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – muvid’s lyrics markdown or plain text, one sung line per line: a strong
    second opinion on *which* words these are, not on whether or when they are sung.
  * **language** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – ISO code (default: detected).
  * **hear** ([`Callable`](https://docs.python.org/3/library/collections.abc.html#collections.abc.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), [`Hearing`](#muvid.lyricvid.sung.Hearing)]) – `(pcm, pieces, language=) -> Hearing`: the transcription.
  * **letters** ([`Callable`](https://docs.python.org/3/library/collections.abc.html#collections.abc.Callable)[[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`LetterModel`](#muvid.lyricvid.sung.LetterModel) | [`None`](https://docs.python.org/3/builtins/constants.html#None)]) – `language -> LetterModel | None`: the model that places the words.
  * **margin** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – See [`WRITTEN_MARGIN`](#muvid.lyricvid.sung.WRITTEN_MARGIN).
  * **exact** ([`bool`](https://docs.python.org/3/builtins/functions.html#bool)) – The lyrics are exactly what is sung (a person corrected them): time them as
    they are, changing and adding nothing.
  * **duration** ([`float`](https://docs.python.org/3/builtins/functions.html#float) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – The song’s length in seconds (default: the audio’s).
  * **on_progress** ([`Callable`](https://docs.python.org/3/library/collections.abc.html#collections.abc.Callable)[[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)], [`None`](https://docs.python.org/3/builtins/constants.html#None)] | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – Called with `{"stage", "fraction"}` before each stage and at the end.
* **Return type:**
  [`TimedText`](muvid.lyricvid.timed_text.html.md#muvid.lyricvid.timed_text.TimedText)
* **Returns:**
  A [`TimedText`](muvid.lyricvid.timed_text.html.md#muvid.lyricvid.timed_text.TimedText) of what is sung. A word with
  `measured=False` has an estimated time: check it by ear.

### muvid.lyricvid.sung.ctc_align(log_probs, words, line_of, `*`, blank=0, space=None, letters=None, outside_cost=3.0, near=None)

Force `words` (each a list of token columns) onto the frames, in order.

The best CTC path through every letter of every word. Between two lines, before the
first and after the last, the path may also pass over sounds that are no word of ours,
at `outside_cost` a frame. `near` gives, for the words it is known for, the frames
a word’s letters belong in; outside them each costs `FAR_COST` more.

* **Return type:**
  [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`Placed`](#muvid.lyricvid.sung.Placed) | [`None`](https://docs.python.org/3/builtins/constants.html#None)], [`float`](https://docs.python.org/3/builtins/functions.html#float)]
* **Returns:**
  A [`Placed`](#muvid.lyricvid.sung.Placed) per word (None for a word with no letters), and the path’s
  log-likelihood (`-inf` when the words do not fit in the frames).

```pycon
>>> import numpy as np
>>> p = np.full((8, 3), .05); p[:, 0] = .9          # blank, 'a', 'b'
>>> p[2] = .05, .9, .05
>>> p[5] = .05, .05, .9
>>> got, score = ctc_align(np.log(p), [[1], [], [2]], [0, 0, 1])
>>> [g and (g.start, g.end, round(g.confidence, 2)) for g in got]
[(2, 3, 0.9), None, (5, 6, 0.9)]
```

### muvid.lyricvid.sung.hear(pcm, pieces, `*`, language=None, model_size='large-v3-turbo')

Transcribe `pieces` (seconds, in order) of 16 kHz mono samples, each on its own,
with faster-whisper (local, free).

The written lyrics are not shown to it: prompted with them, it can write lines that
are not sung and skip lines that are.

* **Return type:**
  [`Hearing`](#muvid.lyricvid.sung.Hearing)

### muvid.lyricvid.sung.letter_model(language)

The letter model for `language` (downloaded once, about 95 MB), or None.

* **Return type:**
  [`LetterModel`](#muvid.lyricvid.sung.LetterModel) | [`None`](https://docs.python.org/3/builtins/constants.html#None)

### muvid.lyricvid.sung.lines_from_heard(heard, `*`, pause_s=0.6)

Lines to sing from, when nobody wrote any: broken at pauses, capitals, punctuation.

```pycon
>>> said = "We go down, to the river and I sing Row the boat. Oh".split()
>>> [x.text for x in lines_from_heard([Heard(w, k, k + 1) for k, w in enumerate(said)])]
['We go down', 'to the river and I sing', 'Row the boat', 'Oh']
```

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`SungLine`](#muvid.lyricvid.sung.SungLine)]

### muvid.lyricvid.sung.reconcile(lines, heard, `*`, gain=None, margin=13.0)

The words that were sung, from the written `lines` and the `heard` words.

Both are aligned as sequences. Between two words they agree on, the written words stay
unless `gain` of the heard ones is over `margin`, the transcription is not guessing
([`SWAP_CONFIDENCE`](#muvid.lyricvid.sung.SWAP_CONFIDENCE)) and they sound different (`_sound()`); with no `gain` (no way to ask the sound) they always stay. Heard
words where none are written, also before or after written ones that stay, are put in
as [`ADDED_CONFIDENCE`](#muvid.lyricvid.sung.ADDED_CONFIDENCE) says, in the words of the written line they nearly are
(the same margin decides). Words in brackets (backing vocals) are never given up:
the transcription follows the lead. Written words with nothing heard in their place
stay too.

* **Parameters:**
  * **lines** ([`Sequence`](https://docs.python.org/3/library/collections.abc.html#collections.abc.Sequence)[[`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]) – `(section label, text)` of each written line.
  * **heard** ([`Sequence`](https://docs.python.org/3/library/collections.abc.html#collections.abc.Sequence)[[`Heard`](#muvid.lyricvid.sung.Heard)]) – The transcription.
  * **gain** ([`Callable`](https://docs.python.org/3/library/collections.abc.html#collections.abc.Callable)[[[`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)], [`int`](https://docs.python.org/3/builtins/functions.html#int) | [`None`](https://docs.python.org/3/builtins/constants.html#None), [`int`](https://docs.python.org/3/builtins/functions.html#int) | [`None`](https://docs.python.org/3/builtins/constants.html#None)], [`float`](https://docs.python.org/3/builtins/functions.html#float)] | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – See `Gain`.
  * **margin** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – How much better the heard words must fit to replace written ones.
* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`SungLine`](#muvid.lyricvid.sung.SungLine)]

```pycon
>>> said = [Heard(w, k, k + 1) for k, w in enumerate('so lift it now lift it now'.split())]
>>> written = [('v', 'So, lift that now')]
>>> [x.text for x in reconcile(written, said, gain=lambda h, w, a, b: 0)]
['So, lift that now', 'Lift it now']
>>> [x.text for x in reconcile(written, said, gain=lambda h, w, a, b: 99)]
['So, lift it now', 'Lift it now']
```

### muvid.lyricvid.sung.voice_pieces(levels, `*`, frame_s=0.01, shortest_s=12.0, longest_s=28.0)

Cut a song at its pauses: `(start, end)` seconds, the silence between left out.

A piece longer than `longest_s` is cut at the quietest moment (`PAUSE_S` long)
between `shortest_s` and `longest_s` after its start.

* **Parameters:**
  **levels** ([`Sequence`](https://docs.python.org/3/library/collections.abc.html#collections.abc.Sequence)[[`float`](https://docs.python.org/3/builtins/functions.html#float)]) – The voice’s level per frame of `frame_s`, in dB under its loud level.
* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`float`](https://docs.python.org/3/builtins/functions.html#float), [`float`](https://docs.python.org/3/builtins/functions.html#float)]]

```pycon
>>> levels = [0] * 20 + [-60] * 5 + [0] * 10 + [-60] * 30 + [0] * 8
>>> voice_pieces(levels, frame_s=1.0, shortest_s=15, longest_s=28)
[(0.0, 20.0), (25.0, 35.0), (65.0, 73.0)]
```
