"""Language-neutral contract: JSON Schemas and golden fixtures (Scene, Look, Bundle, Job).

Python tests and a TypeScript package both test against the same files, so a
change to a document shape is one visible change to a schema and its fixtures.

Stdlib-only at import time: ``jsonschema`` is imported inside :func:`validate`.
The Look schema is GENERATED (:func:`look_schema`); the rest are hand-written.
Fixtures: ``fixtures/<name>/*.json`` must validate, ``fixtures/<name>/invalid/*.json``
must each break exactly one rule.
"""

from __future__ import annotations

import json
from functools import lru_cache
from importlib import resources
from pathlib import Path
from typing import Any

from muvid.contract.bundle import bundle, file_id, part_for_file
from muvid.contract.look import (
    KARAOKE_DIALS_SCHEMA,
    LOOK_DEFAULTS,
    look_defaults,
    look_schema,
)
from muvid.contract.scene import scene_from_dict, scene_to_dict

SCHEMA_NAMES = ("scene", "look", "bundle", "job")
#: Schemas written by hand; the others are generated.
GENERATED = {"look": look_schema}

__all__ = [
    "SCHEMA_NAMES",
    "ContractError",
    "schema",
    "validate",
    "fixtures",
    "look_schema",
    "look_defaults",
    "write_schemas",
    "scene_to_dict",
    "scene_from_dict",
    "bundle",
    "part_for_file",
    "file_id",
    "KARAOKE_DIALS_SCHEMA",
    "LOOK_DEFAULTS",
]

_ROOT = resources.files("muvid.contract")


class ContractError(ValueError):
    """A document does not satisfy its schema; the message names the JSON path."""


def _check_name(name: str) -> None:
    if name not in SCHEMA_NAMES:
        raise KeyError(f"unknown schema {name!r}; known: {SCHEMA_NAMES}")


def schema(name: str) -> dict[str, Any]:
    """The JSON Schema called ``name`` (a fresh dict)."""
    _check_name(name)
    return json.loads((_ROOT / "schemas" / f"{name}.schema.json").read_text("utf-8"))


@lru_cache(maxsize=1)
def _validators():
    try:
        from jsonschema import Draft202012Validator
        from referencing import Registry, Resource
    except ImportError as e:  # pragma: no cover
        raise ImportError(
            "muvid.contract.validate needs: pip install jsonschema"
        ) from e
    schemas = {n: schema(n) for n in SCHEMA_NAMES}
    registry = Registry().with_resources(
        (s["$id"], Resource.from_contents(s)) for s in schemas.values()
    )
    return {n: Draft202012Validator(s, registry=registry) for n, s in schemas.items()}


def validate(name: str, obj: Any) -> None:
    """Raise :class:`ContractError` unless ``obj`` satisfies schema ``name``."""
    _check_name(name)
    errors = sorted(_validators()[name].iter_errors(obj), key=lambda e: list(e.path))
    if errors:
        e = errors[0]
        where = "$" + "".join(
            f"[{p!r}]" if isinstance(p, str) else f"[{p}]" for p in e.path
        )
        extra = f" (+{len(errors) - 1} more)" if len(errors) > 1 else ""
        raise ContractError(f"{name} at {where}: {e.message}{extra}")


def fixtures(name: str, *, valid: bool = True) -> list[Path]:
    """The fixture files of ``name``: valid goldens, or the ``invalid/`` ones."""
    _check_name(name)
    d = Path(str(_ROOT)) / "fixtures" / name / ("" if valid else "invalid")
    return sorted(d.glob("*.json"))


def write_schemas(directory: str | Path | None = None) -> list[Path]:
    """Dev helper: regenerate the generated schema files (``look``)."""
    out = Path(directory) if directory else Path(str(_ROOT)) / "schemas"
    written = []
    for n, gen in GENERATED.items():
        p = out / f"{n}.schema.json"
        p.write_text(json.dumps(gen(), indent=2) + "\n", encoding="utf-8")
        written.append(p)
    return written
