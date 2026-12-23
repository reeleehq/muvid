# muvid.align

Lyric → audio alignment.

We have:

- a transcript (Scribe / faster-whisper) with word-level (text, start, end)
- a user-edited `LyricsDoc` with section labels + line text + optional
  manual line-start anchors

We want a `lacing` store with three tiers (sections, lines, words) so
the rest of the system can ask “which lines fall in shot X” without
re-implementing interval math.

Strategy (greedy token-match):

1. Tokenize each lyric line into normalized words.
2. Walk the transcript word stream once, assigning each transcript word
   to the next unmatched lyric word that matches (case- and
   punctuation-insensitive). Tolerate small mismatches (transcript
   word missing in lyrics, vice versa) with a small lookahead window.
3. From the matched words, derive line `[start, end]` as
   `(first_matched_word.start, last_matched_word.end)`. If a line has
   *no* matched words, fall back to the user’s manual anchor (if any),
   then to a linear interpolation between neighboring anchored lines.
4. Sections inherit `[start, end]` from the union of their lines;
   if the user provided explicit `start_s` / `end_s` on a section,
   those win.

The result is written as a `lacing.SqliteStore` so it round-trips and
can be edited by other tools.

### Module Attributes

| [`AlignerName`](#muvid.align.AlignerName)              | Built-in aligner names.                                                                                                                                                                                                    |
|---------------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`MAX_SUNG_WORDS_PER_S`](#muvid.align.MAX_SUNG_WORDS_PER_S)     | The fastest a lyric is sung, in words a second — the bound that tells a late match from a right one without ground truth (muvid#101).                                                                                      |
| [`WHISPERX_LITE_MODEL_SIZE`](#muvid.align.WHISPERX_LITE_MODEL_SIZE) | `tiny` is fast but, on sung/repetitive audio, produces a transcript so garbled that the greedy matcher walks past whole minutes before finding a plausible match (muvid#101: measured 53 s late on a repeated-word lyric). |

### Functions

| [`align_lyrics`](#muvid.align.align_lyrics)(lyrics, transcript, \*[, ...])        | Align a `LyricsDoc` to a transcript.                                                                                                                                                                                                              |
|-----------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`align_scribe_greedy`](#muvid.align.align_scribe_greedy)(lyrics, transcript, \*[, ...]) | Greedy token-match against a word-timestamped transcript.                                                                                                                                                                                         |
| [`align_stars`](#muvid.align.align_stars)(lyrics, transcript, \*[, duration_s])  | Singing-specific alignment (STARS / similar).                                                                                                                                                                                                     |
| [`align_token_match`](#muvid.align.align_token_match)(lyrics, transcript, \*[, ...])   | `lacing.align.token_match()` on the same transcript `scribe-greedy` reads.                                                                                                                                                                        |
| [`align_user_provided`](#muvid.align.align_user_provided)(lyrics, transcript, \*[, ...]) | Use line-level timings the caller has already determined.                                                                                                                                                                                         |
| [`align_whisperx_lite`](#muvid.align.align_whisperx_lite)(lyrics, transcript, \*[, ...]) | Local-only aligner that re-uses `faster-whisper` (no API).                                                                                                                                                                                        |
| `aligner_info`(name)                                                                                |                                                                                                                                                                                                                                                   |
| [`drop_infeasible_matches`](#muvid.align.drop_infeasible_matches)(words_by_line, \*, ...)    | The matched words the song has time for: a word at `t` whose `words_after` lyric words cannot be sung in `duration_s - t` at `max_words_per_s` is dropped (muvid#101) — the lyric left cannot fit, so the match is wrong, however good the token. |
| [`list_aligners`](#muvid.align.list_aligners)()                                    | Return all registered aligner names, sorted.                                                                                                                                                                                                      |
| [`register_aligner`](#muvid.align.register_aligner)(name, fn, \*, description[, ...]) | Register an aligner under `name`.                                                                                                                                                                                                                 |
| [`transcribe_words`](#muvid.align.transcribe_words)(audio_path, \*[, model_size])     | Word-timestamped transcript of `audio_path`: `[{text, start, end, type, confidence}]`.                                                                                                                                                            |
| [`write_alignment_store`](#muvid.align.write_alignment_store)(alignment, \*, path[, ...])  | Write alignment to a `lacing.SqliteStore` file (.annot).                                                                                                                                                                                          |

### Classes

| [`AlignerSpec`](#muvid.align.AlignerSpec)(\*, name, description, fn[, requires])   | One row in the aligner registry.                           |
|-------------------------------------------------------------------------------------------------------|------------------------------------------------------------|
| [`AlignmentResult`](#muvid.align.AlignmentResult)(\*, sections)                        |                                                            |
| [`LineAlignment`](#muvid.align.LineAlignment)(\*, line_index, section_label, ...)    |                                                            |
| [`SectionAlignment`](#muvid.align.SectionAlignment)(\*, label, title, start_s, ...)     |                                                            |
| [`WordAlignment`](#muvid.align.WordAlignment)(\*, line_index, token_index, ...)      | One alignment between a lyric token and a transcript word. |

### muvid.align.AlignerName

Built-in aligner names. `align_lyrics(aligner=...)` accepts these
plus any name added later via [`register_aligner()`](#muvid.align.register_aligner).

### *class* muvid.align.AlignerSpec(`*`, name, description, fn, requires=())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One row in the aligner registry.

### *class* muvid.align.AlignmentResult(`*`, sections)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

#### lines_in(start_s, end_s)

Lines that fall (at least partially) inside `[start_s, end_s]`.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`LineAlignment`](#muvid.align.LineAlignment)]

### *class* muvid.align.LineAlignment(`*`, line_index, section_label, text, start_s, end_s, word_alignments)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

### muvid.align.MAX_SUNG_WORDS_PER_S *= 8.0*

The fastest a lyric is sung, in words a second — the bound that tells a late match
from a right one without ground truth (muvid#101). A matched word at `t` that
leaves more lyric after it than the rest of the song could hold at this rate is
refused: the lyric left CANNOT be sung in the time left, so the match is wrong,
however good the token. On the issue’s song (212 tokens, 77.7 s) the first line
matched at 60.26 s would leave 208 words for 17.4 s, 12 a second. Eight is above
the fastest rap verses (about 6.5 words a second); for a faster lyric, pass
`max_words_per_s=None` or set the env var.

### *class* muvid.align.SectionAlignment(`*`, label, title, start_s, end_s, lines)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

### muvid.align.WHISPERX_LITE_MODEL_SIZE *= 'small'*

`tiny` is fast but, on sung/repetitive audio, produces a transcript so
garbled that the greedy matcher walks past whole minutes before finding a
plausible match (muvid#101: measured 53 s late on a repeated-word lyric).
The lyric-video path is happy to wait, so default to a materially more
accurate size; override per call or via this env var.

### *class* muvid.align.WordAlignment(`*`, line_index, token_index, text, start_s, end_s, confidence=1.0)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One alignment between a lyric token and a transcript word.

### muvid.align.align_lyrics(lyrics, transcript, `*`, duration_s=0.0, aligner='scribe-greedy', \*\*aligner_kwargs)

Align a `LyricsDoc` to a transcript.

* **Parameters:**
  * **lyrics** ([`LyricsDoc`](muvid.lyrics.html.md#muvid.lyrics.LyricsDoc)) – User-edited lyrics document (the ground-truth text).
  * **transcript** ([`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)) – Aligner-specific input. For `"scribe-greedy"`
    this is a Scribe / faster-whisper response with
    `words: [...]`. For `"user"` this can be empty if you
    pass `user_line_timings=...`. For `"whisperx-lite"` the
    transcript is ignored — the aligner runs on the audio
    directly (path passed via `audio_path=`).
  * **duration_s** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – Used to extrapolate end times for lines with no
    matched words and no later anchor.
  * **aligner** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str)) – Name of a registered aligner. See [`list_aligners()`](#muvid.align.list_aligners).
  * **\*\*aligner_kwargs** – Forwarded to the aligner.
* **Return type:**
  [`AlignmentResult`](#muvid.align.AlignmentResult)
* **Returns:**
  [`AlignmentResult`](#muvid.align.AlignmentResult).

### muvid.align.align_scribe_greedy(lyrics, transcript, `*`, duration_s=0.0, lookahead=6, max_words_per_s=8.0)

Greedy token-match against a word-timestamped transcript.

Cheap, network-only (assumes the transcript came from Scribe or
similar). Tolerates 1-character mishears between sung and written
text. `duration_s` is used when extrapolating end times and, when known,
to refuse the matches the song has no time for ([`drop_infeasible_matches()`](#muvid.align.drop_infeasible_matches),
`max_words_per_s=None` turns it off) — AFTER the walk, which it leaves
untouched (muvid#101). A refused word’s line, if it is left with none, is
interpolated and reads as not measured; consecutive such lines share the span
between their neighbours’ anchors.

* **Return type:**
  [`AlignmentResult`](#muvid.align.AlignmentResult)

### muvid.align.align_stars(lyrics, transcript, `*`, duration_s=0.0, \*\*kwargs)

Singing-specific alignment (STARS / similar). Not yet implemented.

See `misc/docs/alignment_references.md` for the literature
motivating this aligner. The slot exists so callers can already
write `aligner="stars"` and get a clear NotImplementedError.

* **Return type:**
  [`AlignmentResult`](#muvid.align.AlignmentResult)

### muvid.align.align_token_match(lyrics, transcript, `*`, duration_s=0.0, max_words_per_s=8.0, \*\*options)

`lacing.align.token_match()` on the same transcript `scribe-greedy` reads.

It matches the whole lyric at once instead of walking it, so an extra or missing
transcript word does not pull later words onto the wrong one, and with a known
`duration_s` a repeated chorus goes to the occurrence that fits its time. Only the
words it measured are kept; the rest are interpolated as for every other aligner.
`options` are `token_match`’s own (`lookahead`, `max_word_s`). Placing the
chorus needs lacing 0.0.151; 0.0.146 to 0.0.150 align without it.

* **Return type:**
  [`AlignmentResult`](#muvid.align.AlignmentResult)

### muvid.align.align_user_provided(lyrics, transcript, `*`, duration_s=0.0, user_line_timings=None)

Use line-level timings the caller has already determined.

Useful when the user has hand-anchored every line, or when an
external aligner has produced `line_index → (start, end)`
timings and you don’t want any token-matching.

`user_line_timings` is a list of `{"line_index": int,
"start_s": float, "end_s": float}`. If omitted, this aligner
falls back to the manual anchors already on `lyrics` (the
`// 12.5` end-of-line markers in `lyrics.md`).

* **Return type:**
  [`AlignmentResult`](#muvid.align.AlignmentResult)

### muvid.align.align_whisperx_lite(lyrics, transcript, `*`, duration_s=0.0, audio_path=None, model_size='small', lookahead=6, max_words_per_s=8.0)

Local-only aligner that re-uses `faster-whisper` (no API).

The `transcript` argument is ignored when `audio_path` is given:
we re-transcribe locally with faster-whisper and then run the same
greedy match used by `scribe-greedy`. When `audio_path` is not
given, we fall through and just use the supplied `transcript`.

Trade-offs vs `scribe-greedy`: free + offline; slower; less
accurate on singing; needs torch + faster-whisper installed.

`model_size` defaults to [`WHISPERX_LITE_MODEL_SIZE`](#muvid.align.WHISPERX_LITE_MODEL_SIZE) (`"small"`,
overridable via `MUVID_WHISPERX_LITE_MODEL_SIZE`) rather than
faster-whisper’s own `"tiny"` default — see muvid#101.

* **Return type:**
  [`AlignmentResult`](#muvid.align.AlignmentResult)

### muvid.align.drop_infeasible_matches(words_by_line, `*`, words_after, duration_s, max_words_per_s)

The matched words the song has time for: a word at `t` whose
`words_after` lyric words cannot be sung in `duration_s - t` at
`max_words_per_s` is dropped (muvid#101) — the lyric left cannot fit, so the
match is wrong, however good the token.

A pass over an aligner’s FINISHED matches, not a step of its walk: refusing
inside the walk left the cursor behind, so the next token re-matched an early
word that belonged to another, and the first match it let through was by
construction the least plausible one (the #101 review: 31 wrong measured words
instead of 14). Here a match is only ever removed, never moved. Assumes the
lyric is what the audio contains: an excerpt loses its anchors near the end,
which then read as not measured.

```pycon
>>> def at(t):
...     return {0: [WordAlignment(line_index=0, token_index=0, text="la",
...                               start_s=t, end_s=t + 0.1)]}
>>> kw = dict(words_after={(0, 0): 40}, duration_s=10.0, max_words_per_s=8.0)
>>> len(drop_infeasible_matches(at(1.0), **kw)), len(drop_infeasible_matches(at(6.0), **kw))
(1, 0)
```

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)[[`int`](https://docs.python.org/3/builtins/functions.html#int), [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`WordAlignment`](#muvid.align.WordAlignment)]]

### muvid.align.list_aligners()

Return all registered aligner names, sorted.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### muvid.align.register_aligner(name, fn, `*`, description, requires=())

Register an aligner under `name`.

The function should accept `(lyrics, transcript, *, duration_s,
\*\*kw) -> AlignmentResult`. Extra keyword arguments forwarded by
[`align_lyrics()`](#muvid.align.align_lyrics) are passed through.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### muvid.align.transcribe_words(audio_path, `*`, model_size='small')

Word-timestamped transcript of `audio_path`: `[{text, start, end, type, confidence}]`.

The transcription `whisperx-lite` aligns against, on its own so a caller
that aligns the same audio many times (`align_anchored`) can transcribe it once.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)]

### muvid.align.write_alignment_store(alignment, `*`, path, asset_id='song:audio', rate=1000)

Write alignment to a `lacing.SqliteStore` file (.annot).

Uses `lacing.tracks.subtitle.SubtitleBuilder` for the
standard `(sections, lines, words)` tier set.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)
