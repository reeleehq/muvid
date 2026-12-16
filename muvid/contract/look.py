"""The Look document: lyric production settings plus the karaoke dials.

One SSOT, generated: ``look.schema.json`` is :func:`look_schema`, which is the
lyric production settings schema (``muvid.lyricvid.stages``) plus
:data:`KARAOKE_DIALS_SCHEMA`. Regenerate with
``python -c "import muvid.contract as c; c.write_schemas()"``.
"""

from __future__ import annotations

import copy
from typing import Any

LOOK_SCHEMA_ID = "muvid.look/1"
#: A content address or a relative path (no leading slash, no ``..`` segment).
REF_PATTERN = r"^(sha256:[0-9a-f]{64}|(?!/)(?!.*(^|/)\.\.(/|$)).+)$"
COLOUR_PATTERN = "^#[0-9a-fA-F]{6}$"

_REF = {"type": "string", "pattern": REF_PATTERN}
_SCRIM = {"type": "number", "minimum": 0, "maximum": 1, "default": 0.45}
_CREDIT = {
    "type": "object",
    "additionalProperties": False,
    "required": ["licence"],
    "properties": {
        "title": {"type": "string"},
        "author": {"type": "string"},
        "licence": {"type": "string", "minLength": 1},
        "source_url": {"type": "string"},
    },
}


def _variant(kind: str, props: dict[str, Any], *, required=(), scrim=True):
    properties = {"kind": {"const": kind}, **props}
    if scrim:
        properties["scrim"] = _SCRIM
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["kind", *required],
        "properties": properties,
    }


def _gain(default: float = 1.0) -> dict[str, Any]:
    return {"type": "number", "minimum": 0, "maximum": 2, "default": default}


#: The karaoke dials, merged into the Look's ``properties``.
KARAOKE_DIALS_SCHEMA: dict[str, Any] = {
    "schema": {"const": LOOK_SCHEMA_ID},
    "name": {"type": "string"},
    "mix": {
        "type": "object",
        "description": "Gains, 1 = as separated.",
        "additionalProperties": False,
        "properties": {k: _gain() for k in ("lead", "backing", "band")},
    },
    "guide": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "source": {"enum": ["off", "voice", "instrument"], "default": "off"},
            "instrument": {
                "type": "string",
                "description": "A General MIDI program name.",
            },
            "volume": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.5},
        },
    },
    "key": {
        "type": "integer",
        "minimum": -12,
        "maximum": 12,
        "default": 0,
        "description": "Semitones.",
    },
    "tempo": {
        "type": "number",
        "minimum": 0.5,
        "maximum": 2.0,
        "default": 1.0,
        "description": "Ratio; word times are divided by it.",
    },
    "background": {
        "oneOf": [
            _variant("none", {}, scrim=False),
            _variant(
                "colour",
                {"colour": {"type": "string", "pattern": COLOUR_PATTERN}},
                required=["colour"],
                scrim=False,
            ),
            _variant("image", {"ref": _REF}, required=["ref"]),
            _variant(
                "kenburns",
                {
                    "refs": {"type": "array", "items": _REF, "minItems": 1},
                    "zoom_max": {
                        "type": "number",
                        "minimum": 1,
                        "maximum": 1.12,
                        "default": 1.12,
                    },
                    "seconds_per_image": {
                        "type": "number",
                        "minimum": 8,
                        "default": 8,
                    },
                },
                required=["refs"],
            ),
            _variant("video", {"ref": _REF}, required=["ref"]),
            _variant(
                "clips",
                {
                    "clips": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["ref", "credit"],
                            "properties": {
                                "ref": _REF,
                                "in": {"type": "number", "minimum": 0},
                                "out": {"type": "number", "minimum": 0},
                                "credit": _CREDIT,
                            },
                        },
                    }
                },
                required=["clips"],
            ),
        ]
    },
    "export": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "aspect": {"enum": ["16:9", "9:16", "1:1"], "default": "16:9"},
            "height": {"enum": [720, 1080], "default": 1080},
        },
    },
}

#: The defaults as a plain dict (what an absent dial means).
LOOK_DEFAULTS: dict[str, Any] = {
    "mix": {"lead": 1.0, "backing": 1.0, "band": 1.0},
    "guide": {"source": "off", "volume": 0.5},
    "key": 0,
    "tempo": 1.0,
    "background": {"kind": "none"},
    "export": {"aspect": "16:9", "height": 1080},
}


def look_defaults() -> dict[str, Any]:
    """A deep copy of :data:`LOOK_DEFAULTS`."""
    return copy.deepcopy(LOOK_DEFAULTS)


def look_schema() -> dict[str, Any]:
    """Generate the Look schema: production settings + karaoke dials."""
    from muvid.lyricvid.stages import LYRIC_PRODUCTION_SCHEMA

    props = copy.deepcopy(LYRIC_PRODUCTION_SCHEMA["properties"])
    if clash := sorted(set(props) & set(KARAOKE_DIALS_SCHEMA)):
        # the two are flattened into one object: a shared name would silently
        # replace one setting with the other, and change the TS type's shape
        raise ValueError(f"production settings and karaoke dials both define {clash}")
    props.update(copy.deepcopy(KARAOKE_DIALS_SCHEMA))
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://reeleehq.github.io/muvid/contract/look.schema.json",
        "title": "muvid look",
        "type": "object",
        "additionalProperties": False,
        "required": ["schema"],
        "properties": props,
    }
