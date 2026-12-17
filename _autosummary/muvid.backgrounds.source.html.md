# muvid.backgrounds.source

Resolve a `source` background into a `clips` background, by the lyrics (muvid#468).

A `source` background is a REQUEST (“footage for these lyrics, from these places,
feeling like this brief”), not media. Renderers only know concrete kinds, so it is
resolved first, into a `clips` background whose every clip carries its credit,
and the result is returned as data: the caller stores it, and the same plan renders
again without a second search (searches drift; a stored plan does not).

Three registries, each one keyword argument of [`resolve_background()`](#muvid.backgrounds.source.resolve_background), each with
a default that works with no account and spends nothing:

`providers`
: search (and, for remote media, a URL the resolver fetches) per named source.
  Registered in [`muvid.backgrounds.providers`](muvid.backgrounds.providers.html.md#module-muvid.backgrounds.providers): `wikimedia` and
  `internet_archive` (keyless; the default pair), `pexels` and `pixabay`
  (usable only when their key is set), `openverse` (images) and `folder` (a
  local folder, with the licence its owner states). Searching is
  `illustration`’s: muvid adds no scraper.

`terms`
: the lyrics of each timed section (plus the brief) to search queries. The
  default, `keywords`, ranks each section’s content words by how particular
  they are to it (no model, no network); an LLM strategy registers beside it.

`select`
: for one shot, the candidates in the order to try them. The default,
  `spread`, never repeats a clip in a song while an unused one is left, and
  varies its first pick by the seed.

Every fetched file is checked twice before it is used: as a strict image or video
at the fetch (`muvid.mcp._fetch`, kind `visual`) and by the background probe’s
demuxer and codec allowlist (`render_ass.probe_background`). A candidate that
fails either is skipped, and said so in `notes`.

### Module Attributes

| [`DEFAULT_PROVIDERS`](#muvid.backgrounds.source.DEFAULT_PROVIDERS)   | no account needed.                                                                                                                                                                                |
|----------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`providers`](#muvid.backgrounds.source.providers)           | name -> [`ProviderSpec`](#muvid.backgrounds.source.ProviderSpec); filled by [`muvid.backgrounds.providers`](muvid.backgrounds.providers.html.md#module-muvid.backgrounds.providers). |
| [`terms_strategies`](#muvid.backgrounds.source.terms_strategies)    | name -> `terms(texts, *, brief) -> [[query, ...] per section]`.                                                                                                                                   |
| [`select_strategies`](#muvid.backgrounds.source.select_strategies)   | name -> `select(shot, pools, *, used, seed) -> [Candidate, ...]`.                                                                                                                                 |

### Functions

| [`register_provider`](#muvid.backgrounds.source.register_provider)(name, factory, \*[, ...])     | Make `name` usable as a `source` provider (replaces an existing one).        |
|--------------------------------------------------------------------------------------------------|------------------------------------------------------------------------------|
| [`register_terms`](#muvid.backgrounds.source.register_terms)(name, fn)                        | Make `name` a terms strategy.                                                |
| [`register_select`](#muvid.backgrounds.source.register_select)(name, fn)                       | Make `name` a select strategy.                                               |
| [`song_sections`](#muvid.backgrounds.source.song_sections)(timed_text, \*[, duration, ...])  | The song cut where its timed sections start, covering `[0, duration]`.       |
| [`shots_for`](#muvid.backgrounds.source.shots_for)(sections, \*[, shot_s])               | Each section cut into equal shots about `shot_s` long (at least one).        |
| [`keyword_terms`](#muvid.backgrounds.source.keyword_terms)(texts, \*[, brief, per_query])    | Search queries per section, best first: the section's most particular words. |
| [`spread_select`](#muvid.backgrounds.source.spread_select)(shot, pools, \*, used[, seed])    | The candidates to try for `shot`, in order.                                  |
| [`resolve_background`](#muvid.backgrounds.source.resolve_background)(background, timed_text, ...) | Resolve a `source` background into a `clips` background and its credits.     |

### Classes

| [`Candidate`](#muvid.backgrounds.source.Candidate)(\*, provider, id, media, credit[, ...])   | One piece of media a provider offers: where it is, what it is, whose it is.                                                                        |
|------------------------------------------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------------------------------------|
| [`Provider`](#muvid.backgrounds.source.Provider)(\*args, \*\*kwargs)                        | Search one source.                                                                                                                                 |
| [`ProviderSpec`](#muvid.backgrounds.source.ProviderSpec)(factory[, unavailable, media])         | A registered provider: `factory(entry, base)` builds it from a Look entry; `unavailable()` says why it cannot run here (a key not set), or `None`. |
| [`ResolvedBackground`](#muvid.backgrounds.source.ResolvedBackground)(\*, background, credits, ...)    | The plan a `source` became.                                                                                                                        |
| [`Shot`](#muvid.backgrounds.source.Shot)(index, section, start, end)                    | One clip's place in the song: `section` indexes [`song_sections()`](#muvid.backgrounds.source.song_sections).                                  |
| [`SongSection`](#muvid.backgrounds.source.SongSection)(label, start, end, text)                | A stretch of the song and the words sung in it.                                                                                                    |

### *class* muvid.backgrounds.source.Candidate(`*`, provider, id, media, credit, url='', path='', duration_s=None, query='', raw=None)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One piece of media a provider offers: where it is, what it is, whose it is.

Exactly one of `url` (remote: the resolver fetches it) and `path` (local:
used in place) is set. `credit` is a Look clip credit (`licence` required).

#### raw *: [Any](https://docs.python.org/3/library/typing.html#typing.Any)*

The provider’s own record, for its `prepare` (never compared or stored).

### muvid.backgrounds.source.DEFAULT_PROVIDERS *: [tuple](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[Mapping](https://docs.python.org/3/library/typing.html#typing.Mapping)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [Any](https://docs.python.org/3/library/typing.html#typing.Any)], ...]* *= ({'name': 'wikimedia'}, {'name': 'internet_archive'})*

no account needed.

* **Type:**
  What a `source` asks of when a caller has nothing to say

### *class* muvid.backgrounds.source.Provider(\*args, \*\*kwargs)

Bases: [`Protocol`](https://docs.python.org/3/library/typing.html#typing.Protocol)

Search one source. `media` is `"video"` or `"image"`.

A provider may also define `prepare(candidate) -> Candidate`: the second call
a search hit needs before it can be fetched (a film’s playable file, its
licence re-read from the item). The resolver calls it only on the candidates
it tries, never on every hit, and skips one it raises for.

### *class* muvid.backgrounds.source.ProviderSpec(factory, unavailable=<function ProviderSpec.<lambda>>, media=('video', 'image'))

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

A registered provider: `factory(entry, base)` builds it from a Look entry;
`unavailable()` says why it cannot run here (a key not set), or `None`.

### *class* muvid.backgrounds.source.ResolvedBackground(`*`, background, credits, sections, notes=(), request=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

The plan a `source` became. `background` is a Look `clips` background.

### *class* muvid.backgrounds.source.Shot(index, section, start, end)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One clip’s place in the song: `section` indexes [`song_sections()`](#muvid.backgrounds.source.song_sections).

### *class* muvid.backgrounds.source.SongSection(label, start, end, text)

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

A stretch of the song and the words sung in it.

### muvid.backgrounds.source.keyword_terms(texts, `*`, brief='', per_query=2)

Search queries per section, best first: the section’s most particular words.

A word scores its count in the section times how few sections share it
(tf-idf), ties broken by first appearance. Each section gets its top words
together, then each alone, then the brief (with the top word, then alone).

```pycon
>>> keyword_terms(["the river runs to the river sea", "fire in the night"])
[['river runs', 'river', 'runs'], ['fire night', 'fire', 'night']]
>>> keyword_terms(["", "stars"], brief="night city")
[['night city'], ['night city stars', 'stars', 'night city']]
```

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]

### muvid.backgrounds.source.providers *: [dict](https://docs.python.org/3/builtins/stdtypes.html#dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [ProviderSpec](#muvid.backgrounds.source.ProviderSpec)]* *= {'folder': ProviderSpec(factory=<function \_folder>, unavailable=<function <lambda>>, media=('video', 'image')), 'internet_archive': ProviderSpec(factory=<function <lambda>>, unavailable=<function \_no_illustration>, media=('video',)), 'openverse': ProviderSpec(factory=<function <lambda>>, unavailable=<function \_no_illustration>, media=('image',)), 'pexels': ProviderSpec(factory=<function <lambda>>, unavailable=<function \_key_missing.<locals>.unavailable>, media=('video', 'image')), 'pixabay': ProviderSpec(factory=<function <lambda>>, unavailable=<function \_key_missing.<locals>.unavailable>, media=('video', 'image')), 'wikimedia': ProviderSpec(factory=<function <lambda>>, unavailable=<function \_no_illustration>, media=('video', 'image'))}*

name -> [`ProviderSpec`](#muvid.backgrounds.source.ProviderSpec); filled by [`muvid.backgrounds.providers`](muvid.backgrounds.providers.html.md#module-muvid.backgrounds.providers).

### muvid.backgrounds.source.register_provider(name, factory, \*, unavailable=<function <lambda>>, media=('video', 'image'))

Make `name` usable as a `source` provider (replaces an existing one).

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### muvid.backgrounds.source.register_select(name, fn)

Make `name` a select strategy.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### muvid.backgrounds.source.register_terms(name, fn)

Make `name` a terms strategy.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### muvid.backgrounds.source.resolve_background(background, timed_text, `*`, base, media_dir=None, source_base=None, duration=None, providers=None, terms='keywords', select='spread', fetch=None, probe=None, shot_s=10.0, max_section_s=40.0, per_query=8, crossfade_s=None)

Resolve a `source` background into a `clips` background and its credits.

* **Parameters:**
  * **background** ([`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Any`](https://docs.python.org/3/library/typing.html#typing.Any)]) – The Look’s `source` background.
  * **timed_text** ([`Any`](https://docs.python.org/3/library/typing.html#typing.Any)) – The song’s timing (a `TimedText`, its dict, or a JSON file).
  * **base** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path)) – The folder the resolved refs are relative to (where the plan is kept).
  * **media_dir** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – Where fetched files go; under `base` (default `base/media`).
    A file already there is reused, so re-resolving fetches nothing new. A
    local file (the folder provider) is linked in, so every ref is under
    `base`.
  * **source_base** ([`str`](https://docs.python.org/3/builtins/stdtypes.html#str) | [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – The folder a provider’s own `ref` resolves against (the
    Look’s folder; default `base`).
  * **duration** ([`float`](https://docs.python.org/3/builtins/functions.html#float) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – The song’s length (default: the timing’s).
  * **providers** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Mapping`](https://docs.python.org/3/library/typing.html#typing.Mapping)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`ProviderSpec`](#muvid.backgrounds.source.ProviderSpec)]]) – The provider registry (default [`providers`](#muvid.backgrounds.source.providers), filled by
    [`muvid.backgrounds.providers`](muvid.backgrounds.providers.html.md#module-muvid.backgrounds.providers)).
  * **terms** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]]]]) – A registered strategy name or the callable itself.
  * **select** ([`Union`](https://docs.python.org/3/library/typing.html#typing.Union)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`Candidate`](#muvid.backgrounds.source.Candidate)]]]) – A registered strategy name or the callable itself.
  * **fetch** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Candidate`](#muvid.backgrounds.source.Candidate), [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path)], [`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path)]]) – How a remote candidate is fetched (default
    `fetch_checked()`), and how a file is checked (default
    `probe_checked()`: `(still, duration)`, raising to refuse it).
  * **probe** ([`Optional`](https://docs.python.org/3/library/typing.html#typing.Optional)[[`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[[`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path)], [`tuple`](https://docs.python.org/3/builtins/stdtypes.html#tuple)[[`bool`](https://docs.python.org/3/builtins/functions.html#bool), [`float`](https://docs.python.org/3/builtins/functions.html#float) | [`None`](https://docs.python.org/3/builtins/constants.html#None)]]]) – How a remote candidate is fetched (default
    `fetch_checked()`), and how a file is checked (default
    `probe_checked()`: `(still, duration)`, raising to refuse it).
  * **shot_s** ([`float`](https://docs.python.org/3/builtins/functions.html#float)) – The target shot length; sections are cut into shots about this long.
  * **crossfade_s** ([`float`](https://docs.python.org/3/builtins/functions.html#float) | [`None`](https://docs.python.org/3/builtins/constants.html#None)) – The crossfade the clips renderer draws between clips (default
    `muvid.backgrounds.render.CLIPS_CROSSFADE_S`); a video’s window
    is its shot plus this, so the crossfades do not eat into the song.
* **Return type:**
  [`ResolvedBackground`](#muvid.backgrounds.source.ResolvedBackground)
* **Returns:**
  A [`ResolvedBackground`](#muvid.backgrounds.source.ResolvedBackground); `background` validates as a Look `clips`.
* **Raises:**
  [**ValueError**](https://docs.python.org/3/builtins/exceptions.html#ValueError) – Not a `source`; no usable provider; nothing found or usable.

### muvid.backgrounds.source.select_strategies *: [dict](https://docs.python.org/3/builtins/stdtypes.html#dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [Callable](https://docs.python.org/3/library/typing.html#typing.Callable)[..., [list](https://docs.python.org/3/builtins/stdtypes.html#list)[[Candidate](#muvid.backgrounds.source.Candidate)]]]* *= {'spread': <function spread_select>}*

name -> `select(shot, pools, *, used, seed) -> [Candidate, ...]`.

### muvid.backgrounds.source.shots_for(sections, `*`, shot_s=10.0)

Each section cut into equal shots about `shot_s` long (at least one).

```pycon
>>> [(s.section, s.start, s.end) for s in shots_for([SongSection("v", 0, 25, "")])]
[(0, 0.0, 12.5), (0, 12.5, 25.0)]
```

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`Shot`](#muvid.backgrounds.source.Shot)]

### muvid.backgrounds.source.song_sections(timed_text, `*`, duration=None, max_section_s=40.0)

The song cut where its timed sections start, covering `[0, duration]`.

The time before the first sung word belongs to the first section and an
instrumental gap to the section before it. A section longer than
`max_section_s` is split at line starts. A song with no timed words is one
section with no text.

```pycon
>>> from muvid.lyricvid.timed_text import from_words
>>> tt = from_words([("rain", 2, 3), ("falls", 3, 4), ("sun", 30, 31)], line_gap_s=5)
>>> [(s.start, s.end, s.text) for s in song_sections(tt, duration=40)]
[(0.0, 40.0, 'rain falls sun')]
>>> [(s.start, s.end, s.text) for s in song_sections(tt, duration=40, max_section_s=20)]
[(0.0, 30.0, 'rain falls'), (30.0, 40.0, 'sun')]
```

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`SongSection`](#muvid.backgrounds.source.SongSection)]

### muvid.backgrounds.source.spread_select(shot, pools, `*`, used, seed=0)

The candidates to try for `shot`, in order.

Unused candidates of the shot’s own section first (the first pick drawn from
the best `SELECT_WINDOW` by `seed`), then unused ones of the other
sections nearest first, then repeats, least used first. So a clip plays twice
in a song only when the pool is too small.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`Candidate`](#muvid.backgrounds.source.Candidate)]

### muvid.backgrounds.source.terms_strategies *: [dict](https://docs.python.org/3/builtins/stdtypes.html#dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [Callable](https://docs.python.org/3/library/typing.html#typing.Callable)[..., [list](https://docs.python.org/3/builtins/stdtypes.html#list)[[list](https://docs.python.org/3/builtins/stdtypes.html#list)[[str](https://docs.python.org/3/builtins/stdtypes.html#str)]]]]* *= {'keywords': <function keyword_terms>}*

name -> `terms(texts, *, brief) -> [[query, ...] per section]`.
