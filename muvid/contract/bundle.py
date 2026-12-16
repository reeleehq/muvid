"""The Bundle document (the parts of one karaoke item) and helpers to build parts.

A part is content-addressed (``sha256:<hex>``) and carries provenance. The schema
is hand-written (``schemas/bundle.schema.json``); Job refers to its ``$defs.part``.
"""

from __future__ import annotations

import hashlib
import mimetypes
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

BUNDLE_SCHEMA_ID = "muvid.bundle/1"
HASH_CHUNK_BYTES = 1 << 20
#: Media types the stdlib does not know (or answers differently).
MEDIA_TYPE_OVERRIDES = {".ass": "text/x-ass", ".json": "application/json"}
DEFAULT_MEDIA_TYPE = "application/octet-stream"


def file_id(path: str | Path) -> str:
    """``sha256:<hex>`` of a file, streamed."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(HASH_CHUNK_BYTES):
            h.update(chunk)
    return f"sha256:{h.hexdigest()}"


def part_for_file(
    path: str | Path,
    *,
    kind: str,
    tool: str,
    version: str | None = None,
    step: str | None = None,
    model: str | None = None,
    params: Mapping[str, Any] | None = None,
    inputs: Iterable[str] = (),
    root: str | Path | None = None,
) -> dict[str, Any]:
    """A bundle part describing ``path`` (hash, size, media type, provenance).

    The part's ``path`` is written only for a file under ``root``, relative to it:
    a bundle never records where a file sits on one machine (the content address
    is its identity), and the schema refuses an absolute or ``..`` path.
    """
    p = Path(path)
    suffix = p.suffix.lower()
    media = (
        MEDIA_TYPE_OVERRIDES.get(suffix)
        or mimetypes.guess_type(p.name)[0]
        or DEFAULT_MEDIA_TYPE
    )
    shown = None
    if root is not None:
        try:
            shown = p.resolve().relative_to(Path(root).resolve())
        except ValueError:  # outside root: identified by its hash alone
            shown = None
    prov: dict[str, Any] = {"tool": tool}
    for key, val in (("version", version), ("step", step), ("model", model)):
        if val is not None:
            prov[key] = val
    if params:
        prov["params"] = dict(params)
    prov["created"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if ins := list(inputs):
        prov["inputs"] = ins
    part: dict[str, Any] = {"id": file_id(p), "kind": kind, "media_type": media}
    if shown is not None:
        part["path"] = shown.as_posix()
    part["bytes"] = p.stat().st_size
    part["provenance"] = prov
    return part


def bundle(parts: Iterable[Mapping[str, Any]], *, item: str, title: str = "") -> dict:
    """A bundle document over ``parts``."""
    return {
        "schema": BUNDLE_SCHEMA_ID,
        "item": item,
        "title": title,
        "parts": [dict(p) for p in parts],
    }
