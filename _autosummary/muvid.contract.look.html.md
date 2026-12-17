# muvid.contract.look

The Look document: lyric production settings plus the karaoke dials.

One SSOT, generated: `look.schema.json` is [`look_schema()`](#muvid.contract.look.look_schema), which is the
lyric production settings schema (`muvid.lyricvid.stages`) plus
[`KARAOKE_DIALS_SCHEMA`](#muvid.contract.look.KARAOKE_DIALS_SCHEMA). Regenerate with
`python -c "import muvid.contract as c; c.write_schemas()"`.

### Module Attributes

| [`REF_PATTERN`](#muvid.contract.look.REF_PATTERN)          | A content address or a relative path (no leading slash, no `..` segment).   |
|-----------------------------------------------------------------------|-----------------------------------------------------------------------------|
| [`KENBURNS_STYLES`](#muvid.contract.look.KENBURNS_STYLES)      | The styles of a Ken Burns path (burns' `ken_burns_path`).                   |
| [`SOURCE_MEDIA`](#muvid.contract.look.SOURCE_MEDIA)         | What a `source` background may bring back, in the order it is preferred.    |
| [`KARAOKE_DIALS_SCHEMA`](#muvid.contract.look.KARAOKE_DIALS_SCHEMA) | The karaoke dials, merged into the Look's `properties`.                     |
| [`LOOK_DEFAULTS`](#muvid.contract.look.LOOK_DEFAULTS)        | The defaults as a plain dict (what an absent dial means).                   |

### Functions

| [`look_defaults`](#muvid.contract.look.look_defaults)()   | A deep copy of [`LOOK_DEFAULTS`](#muvid.contract.look.LOOK_DEFAULTS).   |
|--------------------------------------------------------------------|----------------------------------------------------------------------------------|
| [`look_schema`](#muvid.contract.look.look_schema)()     | Generate the Look schema: production settings + karaoke dials.                   |

### muvid.contract.look.KARAOKE_DIALS_SCHEMA *: [dict](https://docs.python.org/3/builtins/stdtypes.html#dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [Any](https://docs.python.org/3/library/typing.html#typing.Any)]* *= {'background': {'oneOf': [{'additionalProperties': False, 'properties': {'kind': {'const': 'none'}}, 'required': ['kind'], 'type': 'object'}, {'additionalProperties': False, 'properties': {'colour': {'pattern': '^#[0-9a-fA-F]{6}$', 'type': 'string'}, 'kind': {'const': 'colour'}}, 'required': ['kind', 'colour'], 'type': 'object'}, {'additionalProperties': False, 'properties': {'kind': {'const': 'image'}, 'ref': {'pattern': '^(sha256:[0-9a-f]{64}|(?!/)(?!.\*(^|/)\\\\.\\\\.(/|$)).+)$', 'type': 'string'}, 'scrim': {'default': 0.45, 'maximum': 1, 'minimum': 0, 'type': 'number'}}, 'required': ['kind', 'ref'], 'type': 'object'}, {'additionalProperties': False, 'properties': {'kind': {'const': 'kenburns'}, 'path': {'additionalProperties': False, 'properties': {'seed': {'default': 0, 'minimum': 0, 'type': 'integer'}, 'style': {'default': 'push', 'enum': ['push', 'drift', 'wander']}}, 'type': 'object'}, 'refs': {'items': {'pattern': '^(sha256:[0-9a-f]{64}|(?!/)(?!.\*(^|/)\\\\.\\\\.(/|$)).+)$', 'type': 'string'}, 'minItems': 1, 'type': 'array'}, 'scrim': {'default': 0.45, 'maximum': 1, 'minimum': 0, 'type': 'number'}, 'seconds_per_image': {'default': 8, 'minimum': 8, 'type': 'number'}, 'zoom_max': {'default': 1.12, 'maximum': 1.12, 'minimum': 1, 'type': 'number'}}, 'required': ['kind', 'refs'], 'type': 'object'}, {'additionalProperties': False, 'properties': {'in': {'minimum': 0, 'type': 'number'}, 'kind': {'const': 'video'}, 'loop': {'default': True, 'description': 'Replay until the song ends; false plays it once and holds its last frame.', 'type': 'boolean'}, 'out': {'minimum': 0, 'type': 'number'}, 'ref': {'pattern': '^(sha256:[0-9a-f]{64}|(?!/)(?!.\*(^|/)\\\\.\\\\.(/|$)).+)$', 'type': 'string'}, 'scrim': {'default': 0.45, 'maximum': 1, 'minimum': 0, 'type': 'number'}}, 'required': ['kind', 'ref'], 'type': 'object'}, {'additionalProperties': False, 'properties': {'clips': {'items': {'additionalProperties': False, 'properties': {'credit': {'additionalProperties': False, 'properties': {'author': {'type': 'string'}, 'licence': {'minLength': 1, 'type': 'string'}, 'source_url': {'type': 'string'}, 'title': {'type': 'string'}}, 'required': ['licence'], 'type': 'object'}, 'in': {'minimum': 0, 'type': 'number'}, 'out': {'minimum': 0, 'type': 'number'}, 'ref': {'pattern': '^(sha256:[0-9a-f]{64}|(?!/)(?!.\*(^|/)\\\\.\\\\.(/|$)).+)$', 'type': 'string'}}, 'required': ['ref', 'credit'], 'type': 'object'}, 'minItems': 1, 'type': 'array'}, 'kind': {'const': 'clips'}, 'scrim': {'default': 0.45, 'maximum': 1, 'minimum': 0, 'type': 'number'}}, 'required': ['kind', 'clips'], 'type': 'object'}, {'additionalProperties': False, 'properties': {'brief': {'description': 'What the pictures should feel like, added to the words the lyrics give.', 'type': 'string'}, 'kind': {'const': 'source'}, 'media': {'default': ['video', 'image'], 'items': {'enum': ['video', 'image']}, 'minItems': 1, 'type': 'array', 'uniqueItems': True}, 'providers': {'description': 'Where to look, in order of preference.', 'items': {'additionalProperties': False, 'properties': {'licence': {'description': "The licence of a folder's files.", 'minLength': 1, 'type': 'string'}, 'name': {'description': 'A registered provider (muvid.backgrounds.providers).', 'minLength': 1, 'type': 'string'}, 'params': {'description': "The provider's own search parameters.", 'type': 'object'}, 'ref': {'description': 'A folder, for the folder provider.', 'pattern': '^(sha256:[0-9a-f]{64}|(?!/)(?!.\*(^|/)\\\\.\\\\.(/|$)).+)$', 'type': 'string'}}, 'required': ['name'], 'type': 'object'}, 'minItems': 1, 'type': 'array'}, 'scrim': {'default': 0.45, 'maximum': 1, 'minimum': 0, 'type': 'number'}, 'seed': {'default': 0, 'minimum': 0, 'type': 'integer'}}, 'required': ['kind', 'providers'], 'type': 'object'}]}, 'export': {'additionalProperties': False, 'properties': {'aspect': {'default': '16:9', 'enum': ['16:9', '9:16', '1:1']}, 'height': {'default': 1080, 'enum': [720, 1080]}}, 'type': 'object'}, 'guide': {'additionalProperties': False, 'properties': {'instrument': {'description': 'A General MIDI program name.', 'type': 'string'}, 'source': {'default': 'off', 'enum': ['off', 'voice', 'instrument']}, 'volume': {'default': 0.5, 'maximum': 1, 'minimum': 0, 'type': 'number'}}, 'type': 'object'}, 'key': {'default': 0, 'description': 'Semitones.', 'maximum': 12, 'minimum': -12, 'type': 'integer'}, 'mix': {'additionalProperties': False, 'description': 'Gains, 1 = as separated.', 'properties': {'backing': {'default': 1.0, 'maximum': 2, 'minimum': 0, 'type': 'number'}, 'band': {'default': 1.0, 'maximum': 2, 'minimum': 0, 'type': 'number'}, 'lead': {'default': 1.0, 'maximum': 2, 'minimum': 0, 'type': 'number'}}, 'type': 'object'}, 'name': {'type': 'string'}, 'schema': {'const': 'muvid.look/1'}, 'tempo': {'default': 1.0, 'description': 'Ratio; word times are divided by it.', 'maximum': 2.0, 'minimum': 0.5, 'type': 'number'}}*

The karaoke dials, merged into the Look’s `properties`.

### muvid.contract.look.KENBURNS_STYLES *= ('push', 'drift', 'wander')*

The styles of a Ken Burns path (burns’ `ken_burns_path`). `wander` is a
seeded travelling path (burns>=0.0.34); an older burns draws `push` and says so.

### muvid.contract.look.LOOK_DEFAULTS *: [dict](https://docs.python.org/3/builtins/stdtypes.html#dict)[[str](https://docs.python.org/3/builtins/stdtypes.html#str), [Any](https://docs.python.org/3/library/typing.html#typing.Any)]* *= {'background': {'colour': '#000000', 'kind': 'colour'}, 'export': {'aspect': '16:9', 'height': 1080}, 'guide': {'source': 'off', 'volume': 0.5}, 'key': 0, 'mix': {'backing': 1.0, 'band': 1.0, 'lead': 1.0}, 'tempo': 1.0}*

The defaults as a plain dict (what an absent dial means).

### muvid.contract.look.REF_PATTERN *= '^(sha256:[0-9a-f]{64}|(?!/)(?!.\*(^|/)\\\\.\\\\.(/|$)).+)$'*

A content address or a relative path (no leading slash, no `..` segment).

### muvid.contract.look.SOURCE_MEDIA *= ('video', 'image')*

What a `source` background may bring back, in the order it is preferred.

### muvid.contract.look.look_defaults()

A deep copy of [`LOOK_DEFAULTS`](#muvid.contract.look.LOOK_DEFAULTS).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Any`](https://docs.python.org/3/library/typing.html#typing.Any)]

### muvid.contract.look.look_schema()

Generate the Look schema: production settings + karaoke dials.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Any`](https://docs.python.org/3/library/typing.html#typing.Any)]
