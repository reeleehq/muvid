"""A Look background over MCP: every kind, fetched through the guarded intake (muvid#470).

The lyric render tool took ``background`` as one link to an image or a video. A
caller can now pass the Look's own background object (``none``, ``colour``, ``image``,
``kenburns``, ``video`` with a span or play-once, ``clips``, ``source``), validated
against the contract's Look schema. Four rules make that safe on a connector:

* **Every ref is a link** the caller owns, fetched as kind ``visual`` (the one STRICT
  kind, muvid#461) into the project's own folder and probed by the renderer; the
  rewritten ref is relative to that folder, so nothing names a host path.
* **A ``source`` is resolved on the song's timing** with the project's folder as the
  plan's folder; the plan and credits are returned and kept beside the render.
* **The ``folder`` provider and any provider ``ref`` are refused**: they name a folder
  on the host.
* **The cost stays free.** A keyed provider (``pexels``, ``pixabay``) is unavailable
  unless the host has supplied its key; that is the registry's own answer
  (``ProviderSpec.unavailable``), which a source is refused on rather than skipped.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from muvid.mcp.tools import _resolve_input, _tool_error

__all__ = ["PreparedBackground", "prepare_background"]

#: The Look's schema id, for validating a background on its own.
_LOOK_SCHEMA = "muvid.look/1"
#: Providers that read a folder of the host, never reachable from a caller.
_HOST_PROVIDERS = frozenset({"folder"})


@dataclass(frozen=True)
class PreparedBackground:
    """What the render takes, and the records to return beside it."""

    file: Path | None = None
    colour: str | None = None
    scrim: float | None = None
    timed_text: Path | None = None
    plan: Path | None = None
    credits: tuple[Mapping[str, Any], ...] = ()
    notes: tuple[str, ...] = ()
    kind: str = "none"
    extra: dict = field(default_factory=dict)


def validate_background(background: Any) -> dict:
    """The background as the Look's schema reads it, or a refusal naming what is wrong."""
    from muvid.contract import ContractError, validate

    if not isinstance(background, dict):
        raise _tool_error("background must be a link or a Look background object")
    try:
        validate("look", {"schema": _LOOK_SCHEMA, "background": background})
    except ContractError as exc:
        raise _tool_error(f"background is not a Look background: {exc}") from exc
    for entry in background.get("providers") or ():
        if entry["name"] in _HOST_PROVIDERS or "ref" in entry:
            raise _tool_error(
                "a source background may not name a folder here (the 'folder' "
                "provider reads the host's disk); use a search provider"
            )
    return json.loads(json.dumps(background))


def _fetch_refs(bg: dict, base: Path) -> dict:
    """``bg`` with every link fetched (strict ``visual``) and replaced by a path under ``base``."""
    media = base / "media"
    counter = iter(range(10_000))

    def fetch(link: str) -> str:
        n = next(counter)
        got = _resolve_input(
            link, media / f"{n:03d}", label="background", kind="visual"
        )
        return Path(got).relative_to(base).as_posix()

    out = dict(bg)
    if "ref" in out and out.get("kind") != "source":
        out["ref"] = fetch(out["ref"])
    if "refs" in out:
        out["refs"] = [fetch(r) for r in out["refs"]]
    if "clips" in out:
        out["clips"] = [{**c, "ref": fetch(c["ref"])} for c in out["clips"]]
    return out


def prepare_background(
    background: Mapping[str, Any],
    *,
    base: Path,
    audio: Path,
    lyrics: Path | None,
    subtitles: Path | None,
    width: int,
    height: int,
    fps: int,
    stem: str,
) -> PreparedBackground:
    """Make ``background`` into what the burn takes, keeping its records under ``base``."""
    from muvid.backgrounds import materialize, resolve_background
    from muvid.lyricvid.pipeline import build_timed_text
    from muvid.visualize.ffmpeg import media_duration

    bg = validate_background(background)
    base.mkdir(parents=True, exist_ok=True)
    timing: Path | None = None
    plan_path: Path | None = None
    credits: tuple = ()
    notes: tuple = ()
    duration = float(media_duration(audio))
    if bg["kind"] == "source":
        _require_available(bg)
        timed = build_timed_text(audio=audio, lyrics=lyrics, subtitles=subtitles)
        timing = base / f"{stem}.timing.json"
        timing.write_text(
            json.dumps(timed.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8"
        )
        try:
            plan = resolve_background(
                bg,
                timing,
                base=base,
                media_dir=base / f"{stem}.media",
                source_base=base,
                duration=duration,
            )
        except (ValueError, OSError) as exc:
            raise _tool_error(f"background source refused: {exc}") from exc
        plan_path = base / f"{stem}.background.json"
        plan_path.write_text(
            json.dumps(plan.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8"
        )
        bg, credits, notes = dict(plan.background), plan.credits, tuple(plan.notes)
        scrim = background.get("scrim")
        if scrim is not None:
            bg["scrim"] = scrim
    elif bg["kind"] not in ("none", "colour"):
        bg = _fetch_refs(bg, base)

    work = base / f"{stem}.background-work"
    try:
        made = materialize(
            bg,
            base=base,
            width=width,
            height=height,
            fps=fps,
            duration=duration,
            audio=audio,
            workdir=work,
        )
    except (ValueError, OSError) as exc:
        raise _tool_error(f"background refused: {exc}") from exc
    file = made.file
    if file is not None and work in file.parents:
        kept = base / f"{stem}.background{file.suffix}"
        shutil.move(str(file), kept)
        file = kept
    shutil.rmtree(work, ignore_errors=True)
    credits = credits or made.credits
    credits_path = None
    if credits:
        credits_path = base / f"{stem}.credits.json"
        credits_path.write_text(
            json.dumps(
                {"credits": [dict(c) for c in credits]}, ensure_ascii=False, indent=1
            ),
            encoding="utf-8",
        )
    return PreparedBackground(
        file=file,
        colour=made.colour,
        scrim=made.scrim,
        timed_text=timing,
        plan=plan_path,
        credits=tuple(credits),
        notes=notes + tuple(made.notes),
        kind=background["kind"],
        extra={"credits_file": credits_path},
    )


def _require_available(bg: Mapping[str, Any]) -> None:
    """Refuse a source whose providers are ALL unavailable here (a key the host lacks)."""
    from muvid.backgrounds import source as _src

    _src._ensure_providers()
    why = []
    for entry in bg["providers"]:
        spec = _src.providers.get(entry["name"])
        if spec is None:
            why.append(f"{entry['name']}: not a known provider")
        elif reason := spec.unavailable():
            why.append(f"{entry['name']}: {reason}")
        else:
            return
    raise _tool_error("no provider in this source is available here: " + "; ".join(why))
