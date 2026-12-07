"""Remember what an alignment run was computed from, so an unchanged re-run is free (muvid#17).

``align`` listens to every clip against the song, which is the slow step of the footage
pipeline, and it used to repeat that on every call. A run's inputs are the song's content
hash, each clip's content hash (keyed by ``clip_id``: the records are) and the aligner's
tunables; if all three are what the last run recorded AND ``alignments.json`` is still the
very file that run wrote, re-measuring can only reproduce it. That last condition is what
makes this safe next to the other writers (``set_offset``, ``clear_offset``,
``measure_spans``): any of them changes the file's digest, which is a miss.

The record lives in a sidecar, ``alignment-cache.json``, not in ``alignments.json``: that
file is a bare list that every reader parses, so the sidecar keeps it byte-identical. A
missing or unreadable sidecar is a miss, never an error (an old project is recomputed once).

Clip digests are cached by ``(size, mtime_ns)`` per path in the same sidecar, so a large
clip is not re-read on every call.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Callable, Mapping

#: Bump when the aligner's output changes for the same inputs without any tunable moving.
CACHE_VERSION = 1

CACHE_FILE = "alignment-cache.json"


def params_hash(params: Mapping) -> str:
    """Stable digest of the aligner's tunables (a changed threshold is a miss).

    >>> params_hash({"a": 1}) == params_hash({"a": 1}) != params_hash({"a": 2})
    True
    """
    blob = json.dumps({"v": CACHE_VERSION, "p": params}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def run_key(song_hash: str, clip_digests: Mapping[str, str], params: Mapping) -> str:
    """The key of an alignment run: song, ``{clip_id: content hash}``, tunables.

    >>> k = run_key("s", {"a": "1", "b": "2"}, {})
    >>> k == run_key("s", {"b": "2", "a": "1"}, {})
    True
    >>> k != run_key("s", {"a": "1", "b": "3"}, {})
    True
    """
    blob = json.dumps(
        [song_hash, sorted(clip_digests.items()), params_hash(params)], sort_keys=True
    )
    return hashlib.sha256(blob.encode()).hexdigest()


def _read(root: Path) -> dict:
    try:
        d = json.loads((root / CACHE_FILE).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _digest_of_file(path: Path, *, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def file_digests(
    root: Path,
    paths: Mapping[str, str],
    *,
    hash_file: Callable[[Path], str] = _digest_of_file,
) -> dict:
    """``{clip_id: sha256}`` for ``paths``, re-reading a file only if its size or mtime moved.

    The remembered digests are saved back to the sidecar (keeping the rest of it).
    """
    seen = _read(root).get("digests", {})
    out, fresh = {}, {}
    for cid, p in paths.items():
        st = Path(p).stat()
        stamp = [st.st_size, st.st_mtime_ns]
        hit = seen.get(p)
        if hit and hit.get("stamp") == stamp:
            out[cid] = hit["sha256"]
        else:
            out[cid] = hash_file(Path(p))
        fresh[p] = {"stamp": stamp, "sha256": out[cid]}
    if fresh != {p: seen.get(p) for p in fresh}:
        _write(root, {**_read(root), "digests": fresh})
    return out


def _write(root: Path, record: dict) -> None:
    from muvid.footage.workspace import atomic_write_text

    root.mkdir(parents=True, exist_ok=True)
    atomic_write_text(root / CACHE_FILE, json.dumps(record, indent=2))


def alignments_digest(root: Path) -> str:
    """Digest of ``alignments.json`` as it is now (``""`` if there is none)."""
    try:
        return hashlib.sha256((root / "alignments.json").read_bytes()).hexdigest()
    except OSError:
        return ""


def is_hit(root: Path, key: str) -> bool:
    """Does the last recorded run have this ``key`` and still own ``alignments.json``?"""
    rec = _read(root).get("run") or {}
    return rec.get("key") == key and rec.get("alignments") == alignments_digest(root)


def record_run(root: Path, key: str) -> None:
    """Record that ``alignments.json`` (as it is now) was computed under ``key``."""
    _write(
        root,
        {**_read(root), "run": {"key": key, "alignments": alignments_digest(root)}},
    )
