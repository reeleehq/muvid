# muvid.contract.scene

Scene <-> plain JSON dict, the wire form of [`muvid.lyricvid.scene.Scene`](muvid.lyricvid.scene.html.md#muvid.lyricvid.scene.Scene).

The dict carries `"schema": "muvid.scene/1"` and validates against
`schemas/scene.schema.json`. Times are float seconds, tuples become lists.

`Cue.extra` and `Scene.meta` are free objects; an archetype may put tuples in
them (e.g. `runs`). Those come back as lists, so `extra` round-trips
JSON-equal, and exactly equal whenever its values are already JSON-native.

Import-safe: the scene module is imported inside the functions.

### Functions

| [`scene_to_dict`](#muvid.contract.scene.scene_to_dict)(scene)   | The wire form of a [`Scene`](muvid.lyricvid.scene.html.md#muvid.lyricvid.scene.Scene).                |
|-------------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------|
| [`scene_from_dict`](#muvid.contract.scene.scene_from_dict)(d)     | Inverse of [`scene_to_dict()`](#muvid.contract.scene.scene_to_dict) (the `schema` key is checked, not kept). |

### muvid.contract.scene.scene_from_dict(d)

Inverse of [`scene_to_dict()`](#muvid.contract.scene.scene_to_dict) (the `schema` key is checked, not kept).

* **Return type:**
  [`Any`](https://docs.python.org/3/library/typing.html#typing.Any)

### muvid.contract.scene.scene_to_dict(scene)

The wire form of a [`Scene`](muvid.lyricvid.scene.html.md#muvid.lyricvid.scene.Scene).

* **Return type:**
  [`dict`](https://docs.python.org/3/builtins/stdtypes.html#dict)[[`str`](https://docs.python.org/3/builtins/stdtypes.html#str), [`Any`](https://docs.python.org/3/library/typing.html#typing.Any)]
