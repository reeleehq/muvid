# muvid.footage.strategy

The pluggable `SelectionStrategy` registry — alignments → an EDL.

The user-extensible strategy pattern behind full-auto assembly: a strategy turns a set of
[`FootageAlignment`](muvid.footage.edl.html.md#muvid.footage.edl.FootageAlignment)s (which clip covers which span of the
song, with a confidence) into an EDL (which clip to SHOW for each span). Strategies emit
only `{song_start, song_end, clip_id}` — the `clip_in` sign convention lives in
[`muvid.footage.edl.derive_cuts()`](muvid.footage.edl.html.md#muvid.footage.edl.derive_cuts) (SSOT), so a third-party strategy can’t desync the
cut. Every strategy’s output still passes [`validate_edl()`](muvid.footage.edl.html.md#muvid.footage.edl.validate_edl) before
any cutting, so a strategy that leaves a gap fails loudly with the exact uncovered span.

\*\*A strategy sees `reliable` the way it already sees `overlaps`: as a preference\*\*
(muvid#88). Every built-in ranks a vouched clip above an unvouched one for the same span
via [`muvid.footage.trust.prefer_trusted()`](muvid.footage.trust.html.md#muvid.footage.trust.prefer_trusted), and falls back to an unvouched clip only where nothing else
covers the span — so one badly-aligned clip in a shoot costs the spans only it covered,
not the whole edit. The strategies still decide nothing about trust: they never drop a
source, and the verdict they read (`FootageAlignment.reliable`) is
[`vouches_for()`](muvid.footage.edl.html.md#muvid.footage.edl.vouches_for)’s. A third-party strategy that ranks clips itself
should carry the same preference; `weighted` does it as a reward penalty rather than a
special case (see [`muvid.footage.select_score`](muvid.footage.select_score.html.md#module-muvid.footage.select_score)).

Registry idiom mirrors `mixing.audio.segmentation` (a `strategy: str | callable` param

+ a `_STRATEGIES` dict + [`resolve_strategy()`](#muvid.footage.strategy.resolve_strategy)) — the federation’s established shape.

Register your own with [`register_selection_strategy()`](#muvid.footage.strategy.register_selection_strategy).

**A key may carry a parameter** (muvid#20): `"prefer_clip:cam2"` is the strategy that
shows clip `cam2` wherever it covers, `"round_robin:3"` rotates the cameras every 3
seconds. The registry’s exact-match lookup is untouched; a key with a colon whose prefix
was registered with [`register_parameterised_strategy()`](#muvid.footage.strategy.register_parameterised_strategy) is built on resolution by the
prefix’s factory (`factory(argument) -> SelectionStrategy`, which raises `ValueError`
for an argument it refuses). [`list_parameterised_strategies()`](#muvid.footage.strategy.list_parameterised_strategies) names the forms on offer.

### Module Attributes

| [`SelectionStrategy`](#muvid.footage.strategy.SelectionStrategy)   | alignments + song duration → an EDL (built-ins ignore song_duration but it is passed so a strategy MAY reason about the full timeline).   |
|----------------------------------------------------------------------|-------------------------------------------------------------------------------------------------------------------------------------------|
| [`ROUND_ROBIN_SHOT_S`](#muvid.footage.strategy.ROUND_ROBIN_SHOT_S)  | How long `round_robin` stays on one camera before the next (seconds, env-tunable).                                                        |
| [`DEFAULT_STRATEGY`](#muvid.footage.strategy.DEFAULT_STRATEGY)    | The default auto-strategy when none is chosen.                                                                                            |

### Functions

| [`best_confidence`](#muvid.footage.strategy.best_confidence)(alignments, song_duration)         | For each covered span, show the highest-confidence clip (ties: longest coverage).                                                                                    |
|-----------------------------------------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [`fewest_cuts`](#muvid.footage.strategy.fewest_cuts)(alignments, song_duration)             | Stay on the current clip as long as it covers; only switch when it runs out (then to the clip extending furthest).                                                   |
| [`list_parameterised_strategies`](#muvid.footage.strategy.list_parameterised_strategies)()                    | The keys that take a parameter, as `{prefix: "prefix:<parameter>"}`, sorted.                                                                                         |
| [`list_strategies`](#muvid.footage.strategy.list_strategies)()                                  | All strategy slugs (eager + lazy), sorted.                                                                                                                           |
| [`longest_take`](#muvid.footage.strategy.longest_take)(alignments, song_duration)            | Prefer the clip that keeps rolling longest — pick the one whose coverage extends furthest forward (ties: higher confidence).                                         |
| [`prefer_clip_strategy`](#muvid.footage.strategy.prefer_clip_strategy)(clip_id)                      | A strategy that shows `clip_id` wherever it covers (trusted, else where no trusted clip does) and the best-aligned clip elsewhere.                                   |
| [`register_lazy_strategy`](#muvid.footage.strategy.register_lazy_strategy)(slug, target_ref, \*)       | Register a strategy by a `"module:func"` reference, imported only on first use.                                                                                      |
| [`register_parameterised_strategy`](#muvid.footage.strategy.register_parameterised_strategy)(prefix, ...)       | Register `"<prefix>:<argument>"` keys: `factory(argument)` builds the strategy.                                                                                      |
| [`register_selection_strategy`](#muvid.footage.strategy.register_selection_strategy)(slug, fn, \*[, title]) | Register a selection strategy under `slug` (returns it, for inline use).                                                                                             |
| [`resolve_strategy`](#muvid.footage.strategy.resolve_strategy)(strategy)                         | Resolve a strategy name OR a bare callable to a [`SelectionStrategy`](#muvid.footage.strategy.SelectionStrategy).                                                  |
| [`round_robin_strategy`](#muvid.footage.strategy.round_robin_strategy)([shot_s])                     | A strategy that rotates through the clips that cover each moment, `shot_s` seconds at a time, in clip-id order: the camera after the one just shown, else the first. |
| [`select_edl`](#muvid.footage.strategy.select_edl)(strategy, alignments, ...[, context])   | Run `strategy` (name or callable) to produce an EDL from `alignments`.                                                                                               |
| [`strategy_title`](#muvid.footage.strategy.strategy_title)(slug)                               | `slug`'s name in words: its registered `title`, else the slug made readable (`"my_rule"` -> `"My rule"`), so every listed strategy has one.                          |

### muvid.footage.strategy.DEFAULT_STRATEGY *= 'best_confidence'*

The default auto-strategy when none is chosen.

### muvid.footage.strategy.ROUND_ROBIN_SHOT_S *= 4.0*

How long `round_robin` stays on one camera before the next (seconds, env-tunable).

### muvid.footage.strategy.SelectionStrategy

alignments + song duration → an EDL (built-ins ignore song_duration but it
is passed so a strategy MAY reason about the full timeline).

**Score-driven opt-in (progressive disclosure).** A strategy that needs the score tensor

+ beats declares a keyword-only `context` parameter (or `**kwargs`); [`select_edl()`](#muvid.footage.strategy.select_edl)
  then passes a `SelectionContext` (defined in [`muvid.footage.select_score`](muvid.footage.select_score.html.md#module-muvid.footage.select_score)) as
  `context=`. The built-ins take only `(alignments, song_duration)` and never see it —
  the exact same dispatch idiom as `nw.jobs._call_dispatch`. The magic parameter name is
  literally `context`.

* **Type:**
  A strategy

alias of `Callable`[[…], `list[EdlEntry]`]

### muvid.footage.strategy.best_confidence(alignments, song_duration)

For each covered span, show the highest-confidence clip (ties: longest coverage).

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`EdlEntry`](muvid.footage.edl.html.md#muvid.footage.edl.EdlEntry)]

### muvid.footage.strategy.fewest_cuts(alignments, song_duration)

Stay on the current clip as long as it covers; only switch when it runs out
(then to the clip extending furthest). Minimizes the number of cuts.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`EdlEntry`](muvid.footage.edl.html.md#muvid.footage.edl.EdlEntry)]

### muvid.footage.strategy.list_parameterised_strategies()

The keys that take a parameter, as `{prefix: "prefix:<parameter>"}`, sorted.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### muvid.footage.strategy.list_strategies()

All strategy slugs (eager + lazy), sorted. Lazy slugs are NOT imported to list them.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str)]

### muvid.footage.strategy.longest_take(alignments, song_duration)

Prefer the clip that keeps rolling longest — pick the one whose coverage extends
furthest forward (ties: higher confidence). Yields long, continuous takes.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`EdlEntry`](muvid.footage.edl.html.md#muvid.footage.edl.EdlEntry)]

### muvid.footage.strategy.prefer_clip_strategy(clip_id)

A strategy that shows `clip_id` wherever it covers (trusted, else where no
trusted clip does) and the best-aligned clip elsewhere. Raises `ValueError`, naming
the clips there are, when no alignment is `clip_id`: a typo must not read as
“preferred nothing”.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`EdlEntry`](muvid.footage.edl.html.md#muvid.footage.edl.EdlEntry)]]

### muvid.footage.strategy.register_lazy_strategy(slug, target_ref, `*`, title=None)

Register a strategy by a `"module:func"` reference, imported only on first use.

Lets a heavy strategy (numpy DP, cv2, …) be *listed* and *named* without importing its
module at registration time — the import happens in [`resolve_strategy()`](#muvid.footage.strategy.resolve_strategy).

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### muvid.footage.strategy.register_parameterised_strategy(prefix, factory, `*`, parameter, title=None)

Register `"<prefix>:<argument>"` keys: `factory(argument)` builds the strategy.

`parameter` is the argument’s placeholder in words (`"<clip_id>"`), what
[`list_parameterised_strategies()`](#muvid.footage.strategy.list_parameterised_strategies) shows; `title` may use `{argument}`.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### muvid.footage.strategy.register_selection_strategy(slug, fn, `*`, title=None)

Register a selection strategy under `slug` (returns it, for inline use).

`title` is its name in words (default: from the slug, see [`strategy_title()`](#muvid.footage.strategy.strategy_title)).

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`EdlEntry`](muvid.footage.edl.html.md#muvid.footage.edl.EdlEntry)]]

### muvid.footage.strategy.resolve_strategy(strategy)

Resolve a strategy name OR a bare callable to a [`SelectionStrategy`](#muvid.footage.strategy.SelectionStrategy).

A lazy slug is imported here (and cached into the eager table) on first resolution.

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`EdlEntry`](muvid.footage.edl.html.md#muvid.footage.edl.EdlEntry)]]

### muvid.footage.strategy.round_robin_strategy(shot_s=4.0)

A strategy that rotates through the clips that cover each moment, `shot_s`
seconds at a time, in clip-id order: the camera after the one just shown, else the
first. Deterministic, no scores; trust still ranks first (`_build()`).

* **Return type:**
  [`Callable`](https://docs.python.org/3/library/typing.html#typing.Callable)[[`...`](https://docs.python.org/3/builtins/constants.html#Ellipsis), [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`EdlEntry`](muvid.footage.edl.html.md#muvid.footage.edl.EdlEntry)]]

### muvid.footage.strategy.select_edl(strategy, alignments, song_duration, `*`, context=None)

Run `strategy` (name or callable) to produce an EDL from `alignments`.

`context` (a `SelectionContext`) is passed to score-driven strategies that declare it;
the alignment-only built-ins ignore it. See [`SelectionStrategy`](#muvid.footage.strategy.SelectionStrategy).

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`EdlEntry`](muvid.footage.edl.html.md#muvid.footage.edl.EdlEntry)]

### muvid.footage.strategy.strategy_title(slug)

`slug`’s name in words: its registered `title`, else the slug made readable
(`"my_rule"` -> `"My rule"`), so every listed strategy has one.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)
