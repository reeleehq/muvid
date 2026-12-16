# muvid.contract

Language-neutral contract: JSON Schemas and golden fixtures (Scene, Look, Bundle, Job).

Python tests and a TypeScript package both test against the same files, so a
change to a document shape is one visible change to a schema and its fixtures.

Stdlib-only at import time: `jsonschema` is imported inside [`validate()`](#muvid.contract.validate).
The Look schema is GENERATED ([`look_schema()`](#muvid.contract.look_schema)); the rest are hand-written.
Fixtures: `fixtures/<name>/*.json` must validate, `fixtures/<name>/invalid/*.json`
must each break exactly one rule.

### Functions

| [`schema`](#muvid.contract.schema)(name)                               | The JSON Schema called `name` (a fresh dict).                                                                        |
|---------------------------------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------|
| [`validate`](#muvid.contract.validate)(name, obj)                        | Raise [`ContractError`](#muvid.contract.ContractError) unless `obj` satisfies schema `name`.           |
| [`fixtures`](#muvid.contract.fixtures)(name, \*[, valid])                | The fixture files of `name`: valid goldens, or the `invalid/` ones.                                                  |
| [`look_schema`](#muvid.contract.look_schema)()                              | Generate the Look schema: production settings + karaoke dials.                                                       |
| [`look_defaults`](#muvid.contract.look_defaults)()                            | A deep copy of `LOOK_DEFAULTS`.                                                                                      |
| [`write_schemas`](#muvid.contract.write_schemas)([directory])                 | Dev helper: regenerate the generated schema files (`look`).                                                          |
| [`scene_to_dict`](#muvid.contract.scene_to_dict)(scene)                       | The wire form of a [`Scene`](muvid.lyricvid.scene.html.md#muvid.lyricvid.scene.Scene).                |
| [`scene_from_dict`](#muvid.contract.scene_from_dict)(d)                         | Inverse of [`scene_to_dict()`](#muvid.contract.scene_to_dict) (the `schema` key is checked, not kept). |
| [`bundle`](#muvid.contract.bundle)(parts, \*, item[, title])           | A bundle document over `parts`.                                                                                      |
| [`part_for_file`](#muvid.contract.part_for_file)(path, \*, kind, tool[, ...]) | A bundle part describing `path` (hash, size, media type, provenance).                                                |
| [`file_id`](#muvid.contract.file_id)(path)                              | `sha256:<hex>` of a file, streamed.                                                                                  |

### Exceptions

| [`ContractError`](#muvid.contract.ContractError)   | A document does not satisfy its schema; the message names the JSON path.   |
|------------------------------------------------------------------|----------------------------------------------------------------------------|

### *exception* muvid.contract.ContractError

Bases: [`ValueError`](https://docs.python.org/3/builtins/exceptions.html#ValueError)

A document does not satisfy its schema; the message names the JSON path.

### muvid.contract.bundle(parts, `*`, item, title='')

A bundle document over `parts`.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)

### muvid.contract.file_id(path)

`sha256:<hex>` of a file, streamed.

* **Return type:**
  [`str`](https://docs.python.org/3/builtins/stdtypes.html#str)

### muvid.contract.fixtures(name, `*`, valid=True)

The fixture files of `name`: valid goldens, or the `invalid/` ones.

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path)]

### muvid.contract.look_defaults()

A deep copy of `LOOK_DEFAULTS`.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Any`](https://docs.python.org/3/library/typing.html#typing.Any)]

### muvid.contract.look_schema()

Generate the Look schema: production settings + karaoke dials.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Any`](https://docs.python.org/3/library/typing.html#typing.Any)]

### muvid.contract.part_for_file(path, `*`, kind, tool, version=None, step=None, model=None, params=None, inputs=(), root=None)

A bundle part describing `path` (hash, size, media type, provenance).

The part’s `path` is written only for a file under `root`, relative to it:
a bundle never records where a file sits on one machine (the content address
is its identity), and the schema refuses an absolute or `..` path.

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Any`](https://docs.python.org/3/library/typing.html#typing.Any)]

### muvid.contract.scene_from_dict(d)

Inverse of [`scene_to_dict()`](#muvid.contract.scene_to_dict) (the `schema` key is checked, not kept).

* **Return type:**
  [`Any`](https://docs.python.org/3/library/typing.html#typing.Any)

### muvid.contract.scene_to_dict(scene)

The wire form of a [`Scene`](muvid.lyricvid.scene.html.md#muvid.lyricvid.scene.Scene).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Any`](https://docs.python.org/3/library/typing.html#typing.Any)]

### muvid.contract.schema(name)

The JSON Schema called `name` (a fresh dict).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Any`](https://docs.python.org/3/library/typing.html#typing.Any)]

### muvid.contract.validate(name, obj)

Raise [`ContractError`](#muvid.contract.ContractError) unless `obj` satisfies schema `name`.

* **Return type:**
  [`None`](https://docs.python.org/3/builtins/constants.html#None)

### muvid.contract.write_schemas(directory=None)

Dev helper: regenerate the generated schema files (`look`).

* **Return type:**
  [`list`](https://docs.python.org/3/builtins/stdtypes.html#list)[[`Path`](https://docs.python.org/3/library/pathlib.html#pathlib.Path)]

### Modules

| [`look`](muvid.contract.look.html.md#module-muvid.contract.look)   | The Look document: lyric production settings plus the karaoke dials.                                                                                |
|------------------------------------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------|
| [`scene`](muvid.contract.scene.html.md#module-muvid.contract.scene) | Scene <-> plain JSON dict, the wire form of [`muvid.lyricvid.scene.Scene`](muvid.lyricvid.scene.html.md#muvid.lyricvid.scene.Scene). |
