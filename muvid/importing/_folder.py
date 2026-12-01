"""``clips_from``: a folder of media as a manifest's clip list (muvid#375).

A production fed by a folder that keeps growing (a phone dump, a synced shared folder)
names the folder once instead of every file::

    "clips_from": [{"dir": "mirror/day-out", "include": [".mp4", ".mov", ".heic", ".jpg"],
                    "id_from": "stem"}]

:func:`expand_clips_from` turns that into the same ``clips`` rows the importer already
imports, so re-running ``python -m muvid.importing MANIFEST PROJECTS_DIR`` is the whole
re-sync.

Two rules carry the design:

- **Clips are keyed by CONTENT, not by name.** The same photo can arrive twice under
  names that differ only in case (``IMG_1.heic`` / ``IMG_1.HEIC``, same bytes), which a
  case-insensitive disk folds and a name-keyed manifest would turn into two clips with
  one id. Byte-identical files become ONE clip (the extra names are reported); different
  files whose ids collide get a content-hash suffix.
- **The caps are said up front.** ``MUVID_FOOTAGE_MAX_CLIPS`` / ``MAX_STILLS`` refuse a
  real folder of 41 photos halfway through an import; the expansion refuses it before
  anything is written.

Stdlib-only at module level, like the rest of the importer's import path.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Mapping

#: What a folder source picks up when ``include`` is not given.
DEFAULT_INCLUDE = (".mp4", ".mov", ".m4v", ".heic", ".heif", ".jpg", ".jpeg", ".png")
#: How a clip id is made from a file; one name per strategy (open-closed: add a row).
ID_FROM = {"stem": lambda path: path.stem, "name": lambda path: path.name}
_ID_MAX = 64
_BAD_ID_CHARS = re.compile(r"[^A-Za-z0-9_-]+")
_HASH_SUFFIX = 8


def _clip_id(raw: str) -> str:
    """``raw`` made a valid clip id (``normalise_id``'s pattern) — runs of other
    characters become one ``_``, the result is at most 64 long."""
    return (_BAD_ID_CHARS.sub("_", raw).strip("_") or "clip")[:_ID_MAX]


def _scan(source: Mapping, resolve) -> list[Path]:
    """The media files of one ``clips_from`` entry, in name order (case-folded)."""
    from muvid.importing import ImportRefused

    if "dir" not in source:
        raise ImportRefused("clips_from: each entry needs a 'dir'")
    folder = resolve(source["dir"])
    if not folder.is_dir():
        raise ImportRefused(f"clips_from: {folder} is not a folder")
    include = {s.lower() for s in source.get("include", DEFAULT_INCLUDE)}
    return sorted(
        (p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in include),
        key=lambda p: (p.name.casefold(), p.name),
    )


def expand_clips_from(manifest: Mapping, resolve) -> dict:
    """``manifest`` with every ``clips_from`` folder expanded into ``clips`` rows.

    Explicit ``clips`` come first and keep their ids. The returned manifest has no
    ``clips_from``; ``folder`` holds the report (``files``, ``duplicates``,
    ``renamed``). A manifest without ``clips_from`` is returned as is.
    """
    from muvid.catalog import hash_file
    from muvid.importing import ImportRefused

    sources = manifest.get("clips_from")
    if not sources:
        return manifest  # type: ignore[return-value]
    clips = [dict(c) for c in manifest.get("clips", [])]
    taken = {c["id"] for c in clips}
    seen_hash = {hash_file(resolve(c["path"])): c["id"] for c in clips}
    duplicates: dict[str, str] = {}
    renamed: dict[str, str] = {}
    for source in sources:
        strategy = source.get("id_from", "stem")
        if strategy not in ID_FROM:
            raise ImportRefused(
                f"clips_from: id_from {strategy!r}; one of {sorted(ID_FROM)}"
            )
        for path in _scan(source, resolve):
            digest = hash_file(path)
            if digest in seen_hash:
                duplicates[str(path)] = seen_hash[digest]
                continue
            cid = _clip_id(ID_FROM[strategy](path))
            if cid in taken:
                cid = f"{cid[: _ID_MAX - _HASH_SUFFIX - 1]}-{digest[:_HASH_SUFFIX]}"
                renamed[str(path)] = cid
            taken.add(cid)
            seen_hash[digest] = cid
            clips.append({"id": cid, "path": str(path), "name": path.name})
    _check_caps(clips)
    expanded = {k: v for k, v in manifest.items() if k != "clips_from"}
    expanded["clips"] = clips
    expanded["folder"] = {
        "files": len(clips),
        "duplicates": duplicates,
        "renamed": renamed,
    }
    return expanded


def _check_caps(clips: list[dict]) -> None:
    """Refuse, before anything is written, a folder the project's caps cannot hold."""
    from muvid.footage import service
    from muvid.importing import ImportRefused

    stills = sum(
        Path(c["path"]).suffix.lower() in service.STILL_SUFFIXES for c in clips
    )
    videos = len(clips) - stills
    if stills > service.MAX_STILLS or videos > service.MAX_CLIPS:
        raise ImportRefused(
            f"the folder holds {videos} video(s) and {stills} photo(s); a project takes "
            f"at most {service.MAX_CLIPS} and {service.MAX_STILLS} "
            "(env MUVID_FOOTAGE_MAX_CLIPS / MUVID_FOOTAGE_MAX_STILLS raise them)"
        )


def vanished(project_clip_ids, manifest: Mapping) -> list[str]:
    """Clips the project holds that the (expanded) manifest no longer lists — reported,
    never removed: a file leaving the folder is not a request to drop its cuts."""
    listed = {c["id"] for c in manifest.get("clips", [])}
    return sorted(set(project_clip_ids) - listed)
