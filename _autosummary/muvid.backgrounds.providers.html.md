# muvid.backgrounds.providers

The built-in `source` providers (muvid#468): `illustration`’s sources, and a folder.

muvid adds no scraper. Searching stock and open-media archives is `illustration`’s
job (reeleehq/illustration): one `search()` over Wikimedia Commons, the Internet
Archive, Pexels, Pixabay, Openverse and more, every hit carrying its licence,
attribution and whether its bytes may be downloaded. A provider here only names
which of its sources serve each medium and turns a hit into a `Candidate`.

* `wikimedia` (video and images) and `internet_archive` (films) need no account;
  they are [`DEFAULT_PROVIDERS`](muvid.backgrounds.source.html.md#muvid.backgrounds.source.DEFAULT_PROVIDERS).
* `pexels` and `pixabay` are usable only when `illustration` has their key
  (its credentials: `PEXELS_API_KEY`, `PIXABAY_API_KEY` or its config store);
  without one they are skipped, and the resolver says so.
* `openverse` serves images, keyless.
* `folder` is a local folder (`ref`, relative to the Look’s folder) whose files
  all carry the `licence` the Look states: footage the caller owns.

Licences: by default only hits `illustration` classes as commercially safe are kept
(`license_allow=True`: CC0, public domain, CC BY, CC BY-SA, the Pexels licence), a
hit with no recorded licence or one marked not cacheable is dropped, and an entry’s
`params` go to the source untouched (`{"license_allow": [...]}` widens or narrows
the gate).

### Module Attributes

| [`ILLUSTRATION_SOURCES`](#muvid.backgrounds.providers.ILLUSTRATION_SOURCES)   | Our provider name -> `{medium: illustration source}`.   |
|-------------------------------------------------------------------------|---------------------------------------------------------|

### Classes

| [`IllustrationProvider`](#muvid.backgrounds.providers.IllustrationProvider)(name, sources[, params])   | One of `illustration`'s sources per medium, as a `source` provider.             |
|--------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------|
| [`FolderProvider`](#muvid.backgrounds.providers.FolderProvider)(folder, licence[, name])         | The media files of one folder, ranked by how many query words their names hold. |

### *class* muvid.backgrounds.providers.FolderProvider(folder, licence, name='folder')

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

The media files of one folder, ranked by how many query words their names hold.

Every file is offered for every query (a folder is a pool the caller chose);
a name that shares words with the query comes first.

### muvid.backgrounds.providers.ILLUSTRATION_SOURCES *: [dict](https://docs.python.org/3/builtins/stdtypes.html#dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [dict](https://docs.python.org/3/builtins/stdtypes.html#dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [str](https://docs.python.org/3/builtins/stdtypes.html#str)]]* *= {'internet_archive': {'video': 'internet_archive_video'}, 'openverse': {'image': 'openverse'}, 'pexels': {'image': 'pexels', 'video': 'pexels_video'}, 'pixabay': {'image': 'pixabay', 'video': 'pixabay_video'}, 'wikimedia': {'image': 'wikimedia', 'video': 'wikimedia_video'}}*

Our provider name -> `{medium: illustration source}`.

### *class* muvid.backgrounds.providers.IllustrationProvider(name, sources, params=dict())

Bases: [`object`](https://docs.python.org/3/builtins/functions.html#object)

One of `illustration`’s sources per medium, as a `source` provider.

#### prepare(candidate)

Complete a hit through `illustration.resolve` (an archive film’s MP4,
its licence re-read from the item). Raises `ValueError` when it then has
no licence or no playable file.

* **Return type:**
  [`Candidate`](muvid.backgrounds.source.html.md#muvid.backgrounds.source.Candidate)
