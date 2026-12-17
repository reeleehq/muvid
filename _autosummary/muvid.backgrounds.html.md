# muvid.backgrounds

Backgrounds: what a lyric or karaoke video plays behind its words (muvid#468).

A Look’s `background` ([`muvid.contract`](muvid.contract.html.md#module-muvid.contract)) is one of seven kinds. Four are
burnt directly by the renderer (`none`, `colour`, `image`, a looping
`video`); three are made into one video first; and one is not media at all:

* `materialize()` ([`muvid.backgrounds.render`](muvid.backgrounds.render.html.md#module-muvid.backgrounds.render)) turns any concrete kind
  into what the burn takes, a file or a colour, plus the credits of what it used.
  `kenburns`, `clips` and a trimmed or play-once `video` become a
  [`muvid.montage`](muvid.montage.html.md#module-muvid.montage) plan, rendered by montage’s bounded ffmpeg stages; the
  > Ken Burns path itself comes from `burns`.
* `resolve_background()` ([`muvid.backgrounds.source`](muvid.backgrounds.source.html.md#module-muvid.backgrounds.source)) turns a `source`
  (a request: “find footage for these lyrics”) into a concrete `clips`
  background and its credits, through three registries, each one keyword
  argument: **providers** (search and fetch; the default needs no account),
  **terms** (lyrics to search words; the default spends nothing) and **select**
  (which candidate plays where). The resolved plan is data: store it and render
  it again without searching.

Renderers only ever see concrete kinds. `import muvid.backgrounds` is light;
the montage renderer, `burns` and `illustration` load on first use (extra
`muvid[backgrounds]`).

### Functions

| `materialize`(background, \*, base, width, ...)   | What the burn takes for `background`, rendered into `workdir` when it must be.   |
|---------------------------------------------------|----------------------------------------------------------------------------------|
| `resolve_background`(background, timed_text, ...) | Resolve a `source` background into a `clips` background and its credits.         |
| `register_provider`(name, factory, \*[, ...])     | Make `name` usable as a `source` provider (replaces an existing one).            |
| `register_terms`(name, fn)                        | Make `name` a terms strategy.                                                    |
| `register_select`(name, fn)                       | Make `name` a select strategy.                                                   |

### Classes

| `Materialized`(\*[, file, colour, scrim, ...])     | What the burn takes behind the words, and the record of how it was made.   |
|----------------------------------------------------|----------------------------------------------------------------------------|
| `ResolvedBackground`(\*, background, credits, ...) | The plan a `source` became.                                                |

### Modules

| [`providers`](muvid.backgrounds.providers.html.md#module-muvid.backgrounds.providers)   | The built-in `source` providers (muvid#468): `illustration`'s sources, and a folder.    |
|-------------------------------------------------------------------------------------------------|-----------------------------------------------------------------------------------------|
| [`render`](muvid.backgrounds.render.html.md#module-muvid.backgrounds.render)         | Turn a Look `background` of any concrete kind into what the ASS burn takes (muvid#468). |
| [`source`](muvid.backgrounds.source.html.md#module-muvid.backgrounds.source)         | Resolve a `source` background into a `clips` background, by the lyrics (muvid#468).     |
