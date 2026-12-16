"""Karaoke: a song and its lyrics in, a sing-along video and its bundle out.

A thin caller of the lyric-video pipeline, plus the record of what it made:

* timing: :func:`muvid.lyricvid.pipeline.build_timed_text` on the vocal stem when
  one is given, with the ``anchored`` aligner by default
  (:mod:`muvid.lyricvid.anchored`), or a saved timing file;
* the look: a :mod:`muvid.contract` Look (the lyric production settings plus the
  karaoke dials), validated against its JSON Schema when one is given, and mapped
  onto lyric-video's own ``params`` (treatment, canvas, scrim) and its local
  ``background`` input;
* the render: :func:`muvid.lyricvid.pipeline.render` with the ``ass`` renderer, so
  karaoke is a lyric video and not a second render path: one ``\\kf`` event per line
  (muvid#458) over the Look's background (muvid#457);
* the record: a :mod:`muvid.contract` Bundle beside the video, every part
  content-addressed with its provenance, validated before it is written.

What this does NOT do is any Look setting it cannot honour. ``mix``, ``guide``,
``key`` and ``tempo`` are applied to the audio by the stages that make and mix the
stems, outside muvid (muvid#158: muvid imports no separator), and the production
settings other than ``treatment`` belong to the staged lyric production. A Look
that sets any of them is REFUSED, by name, rather than rendered without them: a
video that silently ignores "Key +2" is a plausible artifact nobody re-checks. A
Ken Burns pass or a clip track is made upstream and handed in as a video
(``background=``), so those background kinds are refused by name too.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any, Mapping

__all__ = ["make", "canvas_for", "unapplied_settings", "KARAOKE_TREATMENT", "HONOURED"]

#: The treatment used when the Look names none: two lines low in the frame, the
#: live one wiped word by word.
KARAOKE_TREATMENT: dict[str, Any] = {
    "direction": {"mood": "singalong"},
    "scenes": [
        {
            "archetype": "karaoke_wipe",
            "motion": "wipe",
            "timing": {"quantize_to": "word"},
        }
    ],
}

#: The Look keys :func:`make` applies. Every other key must be absent or at its
#: default (see :func:`unapplied_settings`).
HONOURED = frozenset({"schema", "name", "treatment", "background", "export"})

#: Width units per height unit for each export aspect.
_ASPECTS = {"16:9": (16, 9), "9:16": (9, 16), "1:1": (1, 1)}
#: Frame rate of the export.
EXPORT_FPS = 30
#: Background kinds this renderer burns itself; the others arrive as a video.
_DIRECT_BACKGROUNDS = ("none", "colour", "image", "video")


def canvas_for(export: Mapping[str, Any]) -> tuple[int, int]:
    """``(width, height)`` for a Look's ``export`` dial (width rounded to even, for H.264).

    >>> canvas_for({"aspect": "9:16", "height": 1080})
    (608, 1080)
    >>> canvas_for({"aspect": "16:9", "height": 720})
    (1280, 720)
    """
    w_units, h_units = _ASPECTS[export.get("aspect", "16:9")]
    height = int(export.get("height", 1080))
    return 2 * round(height * w_units / h_units / 2), height


def _is_default(value: Any, default: Any) -> bool:
    return value == default or (default is None and value in (None, {}, [], False, ""))


def unapplied_settings(look: Mapping[str, Any]) -> list[str]:
    """The Look's settings :func:`make` cannot apply that are set away from their default.

    >>> unapplied_settings({"key": 2, "tempo": 1.0})
    ['key']
    >>> unapplied_settings({"mix": {"lead": 0.0}, "guide": {"source": "off", "volume": 0.2}})
    ['mix.lead']
    >>> unapplied_settings({"keep_unsung": True, "emphasis": [], "treatment": {}})
    ['keep_unsung']
    """
    from muvid.contract import look_defaults, look_schema

    defaults = look_defaults()
    props = look_schema()["properties"]
    out = []
    for name, value in look.items():
        if name in HONOURED:
            continue
        if name in ("mix", "guide"):
            if name == "guide" and value.get("source", "off") == "off":
                continue  # an instrument or volume chosen for a guide that is off
            out += [
                f"{name}.{k}" for k, v in value.items() if v != defaults[name].get(k)
            ]
        elif not _is_default(
            value, defaults.get(name, props.get(name, {}).get("default"))
        ):
            out.append(name)
    return out


def _load_look(look: Mapping[str, Any] | str | Path | None) -> tuple[dict, Path | None]:
    """The Look as a dict and the folder its relative refs resolve against."""
    if look is None:
        return {"schema": "muvid.look/1"}, None
    if isinstance(look, Mapping):
        return dict(look), None
    path = Path(look)
    return json.loads(path.read_text(encoding="utf-8")), path.parent


def _background_of(
    look: Mapping[str, Any], base: Path | None
) -> tuple[Path | None, str | None, float | None]:
    """``(file, colour, scrim)`` from the Look's background dial."""
    bg = look.get("background") or {"kind": "none"}
    kind = bg.get("kind", "none")
    if kind not in _DIRECT_BACKGROUNDS:
        raise ValueError(
            f"a {kind!r} background is made upstream (muvid.montage, burns, a clip "
            "stage) and handed in as a video: pass it as background=<video>"
        )
    if kind == "colour":
        return None, bg["colour"], None
    if kind in ("image", "video"):
        ref = bg["ref"]
        if ref.startswith("sha256:") or base is None:
            # seam candidate: a ref resolver (muvid.footage.assets resolves sha256)
            raise ValueError(
                f"background ref {ref!r} cannot be resolved here (a content address, or "
                "a Look given as a dict has no folder): pass background=<path>"
            )
        return base / ref, None, bg.get("scrim")
    return None, None, None


def make(
    audio: str | Path,
    *,
    lyrics: str | Path | None = None,
    vocals: str | Path | None = None,
    timed_text: str | Path | None = None,
    output: str | Path | None = None,
    look: Mapping[str, Any] | str | Path | None = None,
    background: str | Path | None = None,
    aligner: str = "anchored",
    title: str = "",
    workdir: str | Path | None = None,
) -> dict[str, Any]:
    """Make a karaoke video of ``audio`` with ``lyrics``, and its bundle manifest.

    Args:
        audio: The song to play under the words (an instrumental, for karaoke).
        lyrics: The lyrics (muvid's lyrics markdown or plain text). Aligned with
            ``aligner`` unless ``timed_text`` is given.
        vocals: The sung voice alone (a lead-vocal stem), to align the lyrics on
            while ``audio`` (the accompaniment) plays. Default: ``audio``.
        timed_text: A saved timing file (``TimedText.to_dict`` JSON), used as is.
        output: The mp4 (default ``<audio stem>.karaoke.mp4`` beside the audio).
            The ``.ass``, the timing, the look and the bundle are written beside it.
        look: A Look (a dict or a JSON file; see :mod:`muvid.contract`). A
            relative background ``ref`` resolves against the Look file's folder.
        background: An image or a video to burn the words over; overrides the
            Look's background.
        aligner: Registered aligner, or ``anchored[:<name>]`` (the default) to
            re-align after the last line a pass placed well.
        title: The item's title, for the bundle.
        workdir: Intermediates (default: a temporary directory).

    Returns:
        A JSON-ready dict: ``output``, ``ass``, ``timing``, ``look``, ``bundle``,
        ``duration_s``, ``canvas``, ``timing_source``, ``timing_measured`` and the
        render's ``meta``.

    Raises:
        ValueError: The Look fails its schema, sets something this cannot apply,
            or asks for a background kind made upstream.
    """
    from muvid.contract import bundle as make_bundle
    from muvid.contract import look_defaults, part_for_file, validate
    from muvid.lyricvid.pipeline import build_timed_text
    from muvid.lyricvid.pipeline import render as render_lyric_video
    from muvid.subgenres import RenderRequest

    audio = Path(audio)
    if not audio.is_file():
        raise FileNotFoundError(f"audio not found: {audio}")
    if lyrics is None and timed_text is None:
        raise ValueError(
            "karaoke needs lyrics= (to align) or timed_text= (already timed)"
        )
    if vocals is not None and not Path(vocals).is_file():
        raise FileNotFoundError(f"vocals not found: {vocals}")

    look_dict, look_base = _load_look(look)
    look_dict.setdefault("schema", "muvid.look/1")
    validate("look", look_dict)
    if bad := unapplied_settings(look_dict):
        raise ValueError(
            f"this Look sets {', '.join(bad)}, which karaoke make does not apply. mix, "
            "guide, key and tempo are applied to the audio (stems, pitch, tempo) before "
            "it reaches muvid; the other production settings belong to the staged lyric "
            "production. Reset them, or render the processed audio with a Look that "
            "leaves them at default."
        )
    resolved = {**look_defaults(), **look_dict}
    bg_file, bg_colour, bg_scrim = _background_of(resolved, look_base)
    if background is not None:
        bg_file = Path(background)

    output = Path(output) if output else audio.with_name(f"{audio.stem}.karaoke.mp4")
    root = output.parent
    root.mkdir(parents=True, exist_ok=True)
    stem = output.stem
    wd = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="muvid-karaoke-"))

    # Timing is measured here, on the voice, and handed to the pipeline as a saved
    # timing: the pipeline would otherwise align on the audio it plays.
    timing_path = root / f"{stem}.timing.json"
    if timed_text is not None:
        timing_path.write_bytes(Path(timed_text).read_bytes())
    else:
        timed = build_timed_text(
            audio=Path(vocals) if vocals is not None else audio,
            lyrics=lyrics,
            aligner=aligner,
        )
        timing_path.write_text(
            json.dumps(timed.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8"
        )

    treatment = json.loads(json.dumps(resolved.get("treatment") or KARAOKE_TREATMENT))
    if bg_colour:
        direction = treatment.setdefault("direction", {})
        direction["palette"] = {**(direction.get("palette") or {}), "bg": bg_colour}
    width, height = canvas_for(resolved["export"])
    inputs: dict[str, Any] = {"audio": str(audio), "timed_text": str(timing_path)}
    params: dict[str, Any] = {
        "treatment": treatment,
        "renderer": "ass",
        "width": width,
        "height": height,
        "fps": EXPORT_FPS,
    }
    if bg_file is not None:
        inputs["background"] = str(bg_file)
        if bg_scrim is not None and background is None:
            params["scrim"] = bg_scrim
    result = render_lyric_video(
        RenderRequest(
            subgenre="lyric-video",
            inputs=inputs,
            params=params,
            workdir=wd,
            output=output,
        )
    )
    ass_path = root / f"{stem}.ass"
    shutil.copy2(result.artifacts["ass"], ass_path)
    look_path = root / f"{stem}.look.json"
    look_path.write_text(
        json.dumps(look_dict, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    bundle_doc = _bundle(
        root=root,
        stem=stem,
        title=title,
        audio=audio,
        lyrics=lyrics,
        vocals=vocals,
        timed_text=timed_text,
        aligner=aligner,
        timing_path=timing_path,
        timing_source=result.meta.get("timing_source"),
        look_path=look_path,
        bg_file=bg_file,
        ass_path=ass_path,
        output=output,
        canvas=(width, height),
        part_for_file=part_for_file,
        make_bundle=make_bundle,
    )
    validate("bundle", bundle_doc)
    bundle_path = root / f"{stem}.bundle.json"
    bundle_path.write_text(
        json.dumps(bundle_doc, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    meta = dict(result.meta)
    out = {
        "output": str(output),
        "ass": str(ass_path),
        "timing": str(timing_path),
        "look": str(look_path),
        "bundle": str(bundle_path),
        "duration_s": result.duration_s,
        "canvas": [width, height],
        "timing_source": meta.get("timing_source"),
        "timing_measured": meta.get("timing_measured"),
        "meta": meta,
    }
    return out


def _bundle(
    *,
    root,
    stem,
    title,
    audio,
    lyrics,
    vocals,
    timed_text,
    aligner,
    timing_path,
    timing_source,
    look_path,
    bg_file,
    ass_path,
    output,
    canvas,
    part_for_file,
    make_bundle,
) -> dict:
    """The Bundle naming every part :func:`make` read or wrote, with provenance."""
    version = _muvid_version()

    def part(path: Path, kind: str, step: str, **kw) -> dict:
        return part_for_file(
            path, kind=kind, tool="muvid", version=version, step=step, root=root, **kw
        )

    song = part(audio, "song", "input")
    parts, timing_inputs = [song], []
    if vocals is not None and timed_text is None:
        voc = part(Path(vocals), "stem.vocals", "input")
        parts.append(voc)
        timing_inputs.append(voc["id"])
    else:
        timing_inputs.append(song["id"])
    if lyrics is not None:
        lyr = part(Path(lyrics), "lyrics", "input")
        parts.append(lyr)
        timing_inputs.append(lyr["id"])
    timing_params = {"source": timing_source} if timing_source else {}
    if timed_text is None:
        timing_params["aligner"] = aligner
    timing = part(
        timing_path,
        "timing",
        "timing" if timed_text is None else "input",
        params=timing_params,
        inputs=timing_inputs if timed_text is None else (),
    )
    look_part = part(look_path, "look", "input")
    parts += [timing, look_part]
    render_inputs = [song["id"], timing["id"], look_part["id"]]
    if bg_file is not None:
        bg_part = part(bg_file, "background", "input")
        parts.append(bg_part)
        render_inputs.append(bg_part["id"])
    parts.append(part(ass_path, "subtitles", "render", inputs=render_inputs))
    parts.append(
        part(
            output,
            "export",
            "render",
            params={"canvas": list(canvas), "renderer": "ass"},
            inputs=render_inputs,
        )
    )
    return make_bundle(parts, item=stem, title=title)


def _muvid_version() -> str | None:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("muvid")
    except PackageNotFoundError:  # pragma: no cover - a source tree never installed
        return None
