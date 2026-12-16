"""Scene <-> plain JSON dict, the wire form of :class:`muvid.lyricvid.scene.Scene`.

The dict carries ``"schema": "muvid.scene/1"`` and validates against
``schemas/scene.schema.json``. Times are float seconds, tuples become lists.

``Cue.extra`` and ``Scene.meta`` are free objects; an archetype may put tuples in
them (e.g. ``runs``). Those come back as lists, so ``extra`` round-trips
JSON-equal, and exactly equal whenever its values are already JSON-native.

Import-safe: the scene module is imported inside the functions.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Mapping

SCENE_SCHEMA_ID = "muvid.scene/1"

__all__ = ["SCENE_SCHEMA_ID", "scene_to_dict", "scene_from_dict"]


def _jsonable(value: Any) -> Any:
    """Tuples to lists, recursively; mappings to plain dicts."""
    if isinstance(value, Mapping):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def scene_to_dict(scene: Any) -> dict[str, Any]:
    """The wire form of a :class:`~muvid.lyricvid.scene.Scene`."""
    d = _jsonable(asdict(scene))
    return {"schema": SCENE_SCHEMA_ID, **d}


def scene_from_dict(d: Mapping[str, Any]) -> Any:
    """Inverse of :func:`scene_to_dict` (the ``schema`` key is checked, not kept)."""
    from muvid.lyricvid.scene import Canvas, Cue, Scene
    from muvid.lyricvid.spec import Typography

    if d.get("schema") != SCENE_SCHEMA_ID:
        raise ValueError(f"not a {SCENE_SCHEMA_ID} document: {d.get('schema')!r}")
    return Scene(
        canvas=Canvas(**d["canvas"]),
        duration=d["duration"],
        background=d["background"],
        cues=tuple(Cue(**c) for c in d["cues"]),
        typography=Typography(**d["typography"]),
        meta=dict(d.get("meta", {})),
    )
