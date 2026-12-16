"""Karaoke: a song and its lyrics in, a sing-along video and its bundle out.

A thin facade over parts muvid already has, composed in one place:

* timing: :func:`muvid.lyricvid.pipeline.build_timed_text` with the ``anchored``
  aligner by default (:mod:`muvid.lyricvid.anchored`), or a saved timing file;
* the look: a :mod:`muvid.contract` Look (the lyric production settings plus the
  karaoke dials), validated against its JSON Schema when one is given;
* the scene: :func:`muvid.lyricvid.scene.compile_scene` with the ``karaoke_wipe``
  archetype unless the Look names a treatment;
* the picture: :func:`muvid.lyricvid.render_ass.render`, over the Look's background
  (``background=``, muvid#457), one ``\\kf`` event per line (muvid#458);
* the record: a :mod:`muvid.contract` Bundle beside the video, every part
  content-addressed with its provenance.

What this does NOT do is the audio side of a Look: ``mix``, ``guide``, ``key`` and
``tempo`` are applied by the stages that make and mix the stems, which live outside
muvid (muvid#158: muvid imports no separator). A Look that sets any of them away
from its default is REFUSED here rather than rendered without them, because a
video that silently ignores "Key +2" is a plausible artifact nobody re-checks.
A Ken Burns pass or a clip track is likewise made upstream and handed in as a
video (``background=``), so those background kinds are refused by name too.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any, Mapping

__all__ = ["make", "canvas_for", "unapplied_dials", "KARAOKE_TREATMENT"]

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

#: Width units per height unit for each export aspect.
_ASPECTS = {"16:9": (16, 9), "9:16": (9, 16), "1:1": (1, 1)}
#: Frame rate of the export.
EXPORT_FPS = 30
#: Background kinds this renderer burns itself; the others arrive as a video.
_DIRECT_BACKGROUNDS = ("none", "colour", "image", "video")


def canvas_for(export: Mapping[str, Any]):
    """The :class:`~muvid.lyricvid.scene.Canvas` for a Look's ``export`` dial.

    Widths are rounded to an even number, which H.264 in yuv420p needs.

    >>> c = canvas_for({"aspect": "9:16", "height": 1080})
    >>> (c.width, c.height)
    (608, 1080)
    >>> c = canvas_for({"aspect": "16:9", "height": 720})
    >>> (c.width, c.height)
    (1280, 720)
    """
    from muvid.lyricvid.scene import Canvas

    w_units, h_units = _ASPECTS[export.get("aspect", "16:9")]
    height = int(export.get("height", 1080))
    width = 2 * round(height * w_units / h_units / 2)
    return Canvas(width=width, height=height, fps=EXPORT_FPS)


def unapplied_dials(look: Mapping[str, Any]) -> list[str]:
    """The Look's audio dials set away from their default (this renderer cannot apply them).

    >>> unapplied_dials({"key": 2, "tempo": 1.0})
    ['key']
    >>> unapplied_dials({"mix": {"lead": 0.0}, "guide": {"source": "off"}})
    ['mix.lead']
    """
    from muvid.contract import look_defaults

    defaults = look_defaults()
    out = []
    for name in ("mix", "guide"):
        for key, value in (look.get(name) or {}).items():
            default = defaults[name].get(key)
            if name == "guide" and key != "source" and look[name].get("source", "off") == "off":
                continue  # an instrument or volume chosen for a guide that is off
            if value != default:
                out.append(f"{name}.{key}")
    for name in ("key", "tempo"):
        if name in look and look[name] != defaults[name]:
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


def _background_of(look: Mapping[str, Any], base: Path | None) -> tuple[Path | None, str | None, float | None]:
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
        if ref.startswith("sha256:"):
            raise ValueError(
                f"background ref {ref!r} is a content address; resolve it to a file "
                "and pass background=<path>"
            )
        return (base or Path.cwd()) / ref, None, bg.get("scrim")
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
        lyrics: The lyrics (muvid's lyrics markdown or plain text). Aligned to the
            audio with ``aligner`` unless ``timed_text`` is given.
        vocals: The sung voice alone (a lead-vocal stem), to align the lyrics on
            while ``audio`` (the accompaniment) plays. Default: ``audio``.
        timed_text: A saved timing file (``TimedText.to_dict`` JSON), used as is.
        output: The mp4 (default ``<audio stem>.karaoke.mp4`` beside the audio).
            The ``.ass``, the timing, the look and the bundle are written beside it.
        look: A Look (a dict or a JSON file; see :mod:`muvid.contract`). Its
            relative background ``ref`` resolves against the file's folder.
        background: An image or a video to burn the words over; overrides the
            Look's background.
        aligner: Registered aligner, or ``anchored[:<name>]`` (the default) to
            re-align after the last line a pass placed well.
        title: The item's title, for the bundle.
        workdir: Intermediates (default: a temporary directory).

    Returns:
        A JSON-ready dict: ``output``, ``ass``, ``timing``, ``look``, ``bundle``,
        ``duration_s``, ``canvas``, ``timing_source``, ``timing_measured`` and the
        renderer's ``meta``.

    Raises:
        ValueError: The Look fails its schema, sets an audio dial this renderer
            cannot apply, or asks for a background kind made upstream.
    """
    from muvid.contract import bundle as make_bundle
    from muvid.contract import look_defaults, part_for_file
    from muvid.lyricvid import spec as spec_mod
    from muvid.lyricvid.pipeline import build_timed_text, check_render_bounds
    from muvid.lyricvid.render_ass import SCRIM_OPACITY, render
    from muvid.lyricvid.scene import compile_scene

    audio = Path(audio)
    if not audio.is_file():
        raise FileNotFoundError(f"audio not found: {audio}")
    if lyrics is None and timed_text is None:
        raise ValueError("karaoke needs lyrics= (to align) or timed_text= (already timed)")

    look_dict, look_base = _load_look(look)
    if look is not None:
        from muvid.contract import validate

        look_dict.setdefault("schema", "muvid.look/1")
        validate("look", look_dict)
    if bad := unapplied_dials(look_dict):
        raise ValueError(
            f"this Look sets {', '.join(bad)}, which muvid's renderer does not apply: "
            "mix, guide, key and tempo are applied by the stages that make the audio "
            "(stems, pitch, tempo), before the song reaches muvid. Reset them, or "
            "render the processed audio with a Look that leaves them at default."
        )
    resolved = {**look_defaults(), **look_dict}

    bg_file, bg_colour, bg_scrim = _background_of(resolved, look_base)
    if background is not None:
        bg_file, bg_scrim = Path(background), None

    output = Path(output) if output else audio.with_name(f"{audio.stem}.karaoke.mp4")
    output.parent.mkdir(parents=True, exist_ok=True)
    root = output.parent
    wd = Path(workdir) if workdir else Path(tempfile.mkdtemp(prefix="muvid-karaoke-"))

    if vocals is not None and not Path(vocals).is_file():
        raise FileNotFoundError(f"vocals not found: {vocals}")
    timed = build_timed_text(
        audio=Path(vocals) if vocals is not None else audio,
        lyrics=lyrics,
        aligner=aligner,
        timed_text=timed_text,
    )
    treatment_in = dict(resolved.get("treatment") or KARAOKE_TREATMENT)
    if bg_colour:
        direction = dict(treatment_in.get("direction") or {})
        direction["palette"] = {**(direction.get("palette") or {}), "bg": bg_colour}
        treatment_in["direction"] = direction
    treatment, repairs = spec_mod.coerce(treatment_in)
    canvas = canvas_for(resolved["export"])
    check_render_bounds(canvas, timed.duration)
    scene = compile_scene(treatment, timed, canvas=canvas)

    stem = output.stem
    ass_path = root / f"{stem}.ass"
    result = render(
        scene,
        audio=audio,
        output=output,
        workdir=wd,
        ass_path=ass_path,
        background=bg_file,
        scrim=SCRIM_OPACITY if bg_scrim is None else float(bg_scrim),
    )

    timing_path = root / f"{stem}.timing.json"
    timing_path.write_text(
        json.dumps(timed.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8"
    )
    look_path = root / f"{stem}.look.json"
    look_path.write_text(json.dumps(look_dict, ensure_ascii=False, indent=1), encoding="utf-8")

    version = _muvid_version()

    def part(path: Path, kind: str, step: str, **kw) -> dict:
        return part_for_file(path, kind=kind, tool="muvid", version=version, step=step,
                             root=root, **kw)

    song = part(audio, "song", "input")
    parts = [song]
    inputs = [song["id"]]
    if lyrics is not None:
        lyr = part(Path(lyrics), "lyrics", "input")
        parts.append(lyr)
        inputs.append(lyr["id"])
    if vocals is not None and timed_text is None:
        voc = part(Path(vocals), "stem.vocals", "input")
        parts.append(voc)
        inputs = [voc["id"], *inputs[1:]]  # the timing was measured on the voice
    timing_params = {"source": timed.source}
    if timed_text is None:
        timing_params["aligner"] = aligner
    timing = part(timing_path, "timing", "timing", params=timing_params, inputs=inputs)
    look_part = part(look_path, "look", "input")
    parts += [timing, look_part]
    render_inputs = [song["id"], timing["id"], look_part["id"]]
    if bg_file is not None:
        bg_part = part(bg_file, "background", "input")
        parts.append(bg_part)
        render_inputs.append(bg_part["id"])
    parts.append(part(ass_path, "subtitles", "render", inputs=render_inputs))
    parts.append(part(output, "export", "render",
                      params={"canvas": [canvas.width, canvas.height], "renderer": "ass"},
                      inputs=render_inputs))
    bundle_path = root / f"{stem}.bundle.json"
    bundle_doc = make_bundle(parts, item=stem, title=title)
    bundle_path.write_text(json.dumps(bundle_doc, ensure_ascii=False, indent=1), encoding="utf-8")

    out = {
        "output": str(output),
        "ass": str(ass_path),
        "timing": str(timing_path),
        "look": str(look_path),
        "bundle": str(bundle_path),
        "duration_s": result.duration_s,
        "canvas": [canvas.width, canvas.height],
        "timing_source": timed.source,
        "timing_measured": timed.measured,
        "meta": dict(result.meta),
    }
    if repairs:
        out["treatment_repairs"] = list(repairs)
    return out


def _muvid_version() -> str | None:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("muvid")
    except PackageNotFoundError:  # pragma: no cover - a source tree never installed
        return None
