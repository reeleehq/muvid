"""The lyric-video pipeline — the one path from a song to a finished video.

    audio (+ optional lyrics / subtitles / project)
        -> TimedText          measured word times  (muvid.lyricvid.timed_text)
        -> TreatmentSpec      the creative decision (muvid.lyricvid.director)
        -> Scene              every number computed (muvid.lyricvid.scene)
        -> mp4                a renderer            (render_ass | render_web)

Each arrow is a seam with a working default, so the whole thing runs on a bare
``song.wav`` with no lyrics, no AI, no API key and no network — and every stage
can be replaced without touching its neighbours.

The renderer seam defaults to ``auto``, which picks **ASS** where this ffmpeg can
burn subtitles in (frame-exact, no browser, and the ``.ass`` file it leaves behind
is an editable deliverable in its own right) and **web** otherwise. Asking for a
backend by name never falls back -- it fails loudly.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Callable

from muvid.lyricvid import spec as spec_mod
from muvid.lyricvid.scene import Canvas, compile_scene
from muvid.lyricvid.timed_text import (
    TimedText,
    from_alignment_store,
    from_lyrics_and_audio,
    from_subtitles,
)
from muvid.subgenres import RenderRequest, RenderResult

__all__ = [
    "RENDERERS",
    "register_renderer",
    "resolve_renderer",
    "select_renderer",
    "build_timed_text",
    "render",
]

#: name -> "module:function", resolved lazily so listing costs no import.
RENDERERS: dict[str, str] = {
    "ass": "muvid.lyricvid.render_ass:render",
    "web": "muvid.lyricvid.render_web:render",
}

DEFAULT_RENDERER = "auto"


#: Resource bounds, env-configurable like ``MUVID_FOOTAGE_*``. These exist
#: because the muvid#75/#76 scar is exactly this shape: an allowlisted operation
#: asked for a 590 MB frame. A caller-supplied ``width``/``height``/``fps`` on a
#: caller-supplied song length is the same lever, and the visualizer already
#: bounds duration (``MUVID_MAX_DURATION_S``) — the lyric video bounded nothing.
MAX_PIXELS = int(os.environ.get("MUVID_LYRICVID_MAX_PIXELS", str(3840 * 2160)))
MAX_FPS = int(os.environ.get("MUVID_LYRICVID_MAX_FPS", "60"))
MAX_DURATION_S = int(os.environ.get("MUVID_MAX_DURATION_S", str(15 * 60)))
#: The web renderer writes one PNG per frame; this bounds the disk it may take.
MAX_FRAMES = int(os.environ.get("MUVID_LYRICVID_MAX_FRAMES", str(15 * 60 * 30)))


def check_render_bounds(canvas: Canvas, duration_s: float) -> None:
    """Refuse a render that would exceed the resource bounds. Refuse, not clamp.

    A clamped request silently produces a different video than the one asked
    for; a refusal tells the caller the bound.

    >>> check_render_bounds(Canvas(width=1920, height=1080, fps=30), 200.0)
    >>> check_render_bounds(Canvas(width=30000, height=30000, fps=30), 10.0)
    Traceback (most recent call last):
    ...
    ValueError: canvas 30000x30000 is 900000000 px/frame; the bound is 8294400 (MUVID_LYRICVID_MAX_PIXELS)
    """
    px = canvas.width * canvas.height
    if canvas.width < 16 or canvas.height < 16:
        raise ValueError(f"canvas {canvas.width}x{canvas.height} is too small")
    if px > MAX_PIXELS:
        raise ValueError(
            f"canvas {canvas.width}x{canvas.height} is {px} px/frame; the bound is "
            f"{MAX_PIXELS} (MUVID_LYRICVID_MAX_PIXELS)"
        )
    if not 1 <= canvas.fps <= MAX_FPS:
        raise ValueError(
            f"fps {canvas.fps} is outside 1..{MAX_FPS} (MUVID_LYRICVID_MAX_FPS)"
        )
    if duration_s > MAX_DURATION_S:
        raise ValueError(
            f"audio is {duration_s:.0f}s; the render limit is {MAX_DURATION_S}s "
            "(MUVID_MAX_DURATION_S)"
        )
    frames = int(round(duration_s * canvas.fps))
    if frames > MAX_FRAMES:
        raise ValueError(
            f"{frames} frames ({duration_s:.0f}s at {canvas.fps} fps) exceeds "
            f"{MAX_FRAMES} (MUVID_LYRICVID_MAX_FRAMES)"
        )


def register_renderer(name: str, target: str) -> None:
    """Register a renderer backend as ``"module:function"``.

    The house lazy-registry idiom (cf. ``muvid.footage.strategy``): the target
    is a string so adding a backend costs the import path nothing.

    >>> register_renderer('doctest-demo', 'muvid.lyricvid.render_ass:render')
    >>> 'doctest-demo' in RENDERERS
    True
    >>> del RENDERERS['doctest-demo']
    """
    if ":" not in target:
        raise ValueError(f"renderer target must be 'module:function', got {target!r}")
    RENDERERS[name] = target


def select_renderer(name: str = "auto") -> str:
    """Resolve ``"auto"`` to a backend that can actually run here.

    ``auto`` is a **selector**, not a registered renderer — the same shape as
    ``visual="auto"`` in :mod:`muvid.visualize`. It picks ``ass`` when this
    ffmpeg can burn subtitles in (it needs a libass-enabled build) and ``web``
    otherwise.

    This is deliberately not a fallback inside ``ass``. Asking for ``ass`` on a
    build without libass **fails loudly**, because a renderer that silently
    produces something other than what was asked for is the exact shape muvid
    has been bitten by before. ``auto`` is the caller opting in to "whichever
    works", and the choice it made is recorded in the result's ``meta``.

    >>> select_renderer('web')
    'web'
    >>> select_renderer('auto') in {'ass', 'web'}
    True
    """
    if name != "auto":
        return name
    from muvid.visualize.ffmpeg import has_filter

    return "ass" if has_filter("subtitles") else "web"


def resolve_renderer(name: str | Callable) -> Callable:
    """Import and return a renderer backend. Accepts a callable unchanged."""
    if callable(name):
        return name
    name = select_renderer(name)
    try:
        target = RENDERERS[name]
    except KeyError:
        raise KeyError(
            f"unknown renderer {name!r}; available: {sorted(RENDERERS)}"
        ) from None
    from importlib import import_module

    module_name, _, func = target.partition(":")
    try:
        return getattr(import_module(module_name), func)
    except ImportError as exc:
        raise ImportError(
            f"renderer {name!r} needs an optional dependency: {exc}. "
            f"Try: pip install 'muvid[lyricvid]' (or 'muvid[lyricvid-web]' for web)."
        ) from exc


def build_timed_text(
    *,
    audio: Path | str,
    lyrics: Path | str | None = None,
    subtitles: Path | str | None = None,
    project: Path | str | None = None,
    aligner: str | None = None,
    timed_text: Path | str | None = None,
    on_progress: Callable[[dict], None] | None = None,
) -> TimedText:
    """Get measured word times from whichever input the caller actually has.

    Order of preference is by how much the input is *trusted*: a saved timing
    file (``TimedText.to_dict`` JSON — e.g. one refined to per-glyph times by
    :mod:`muvid.lyricvid.glyph_align`) is used as is; then an existing muvid
    alignment beats a subtitle file, which beats aligning lyrics ourselves,
    which beats transcribing from nothing.

    ``on_progress`` is called by the ``sung`` aligner with ``{"stage", "fraction"}`` (see
    :func:`muvid.lyricvid.sung.align_sung`) and after each pass of the ``anchored`` one
    with ``{"pass", "lines_done", "lines_total", "t0"}`` (see
    :func:`muvid.lyricvid.anchored.align_anchored`); other inputs never call it.
    """
    if timed_text is not None:
        import json

        from muvid.lyricvid.timed_text import from_dict

        return from_dict(json.loads(Path(timed_text).read_text(encoding="utf-8")))
    if project is not None:
        return from_alignment_store(project)
    if subtitles is not None:
        from muvid.visualize.ffmpeg import media_duration

        return from_subtitles(subtitles, duration=media_duration(Path(audio)))
    return from_lyrics_and_audio(
        audio, lyrics=lyrics, aligner=aligner, on_progress=on_progress
    )


def _lyrics_layout_dropped(inputs: Mapping[str, Any]) -> dict[str, int] | None:
    """The layout the lyrics file lost, only when that file set the word times.

    A saved timing, an alignment or subtitles win over ``lyrics`` in
    :func:`build_timed_text`, so the file was never parsed and nothing was lost.
    """
    lyrics = inputs.get("lyrics")
    if not lyrics or any(inputs.get(k) for k in ("timed_text", "project", "subtitles")):
        return None
    from muvid.lyrics import layout_dropped

    return layout_dropped(Path(lyrics).read_text(encoding="utf-8"))


def render(request: RenderRequest) -> RenderResult:
    """Render one lyric video. Satisfies :class:`muvid.subgenres.Renderer`.

    ``request.inputs`` takes ``audio`` (required) and any of ``lyrics``,
    ``subtitles``, ``project``, and ``background`` (an image or a video the words
    are burned over; ``ass`` renderer only, muvid#457). Over MCP a background is
    fetched as ``x-muvid-kind: visual`` (muvid#461): its bytes must be recognised
    as an image or a video, so a playlist or concat list never reaches ffmpeg, and
    the renderer also refuses any other demuxer and reads it file-protocol only.
    ``params["scrim"]`` sets the band behind the words over a background. ``request.params`` takes ``treatment`` (a
    treatment spec as a mapping, or omitted to have one proposed), ``renderer``,
    ``width``, ``height``, ``fps``, ``aligner`` and ``persona``, and
    ``captions`` — ``{language: transform}`` (see :mod:`muvid.lyricvid.captions`),
    each written beside the video as an ``.srt`` artifact ``captions.<language>``.
    """
    inputs = dict(request.inputs)
    params = dict(request.params)

    audio = inputs.get("audio")
    if not audio:
        raise ValueError("lyric-video needs inputs['audio']")
    audio = Path(audio)
    if not audio.exists():
        raise FileNotFoundError(f"audio not found: {audio}")

    timed = build_timed_text(
        audio=audio,
        lyrics=inputs.get("lyrics"),
        subtitles=inputs.get("subtitles"),
        project=inputs.get("project"),
        aligner=params.get("aligner"),
        timed_text=inputs.get("timed_text"),
    )
    # Read BEFORE the backend runs, so a vanished file fails before any output
    # exists, and the report describes the text that set the timing.
    layout_dropped = _lyrics_layout_dropped(inputs)

    repair_notes: list[str] = []
    treatment_in = params.get("treatment")
    if treatment_in is None:
        from muvid.lyricvid.director import propose_treatments

        persona = params.get("persona")
        treatment = propose_treatments(
            timed,
            n=1,
            song_title=params.get("title", ""),
            personas=[persona] if persona else None,
        )[0]
        treatment_source = "proposed"
    else:
        treatment, repair_notes = spec_mod.coerce(treatment_in)
        treatment_source = "supplied"
        if params.get("strict") and repair_notes:
            # A caller who wants exactly what they asked for, or nothing.
            raise ValueError(
                "treatment needed repairs and strict=True: " + "; ".join(repair_notes)
            )

    canvas = Canvas(
        width=int(params.get("width", 1920)),
        height=int(params.get("height", 1080)),
        fps=int(params.get("fps", 30)),
    )
    check_render_bounds(canvas, timed.duration)
    tracks = None
    if params.get("captions"):
        from muvid.lyricvid.captions import caption_tracks

        # built BEFORE the render: an uncovered line fails now, not after a
        # render the caller then has to redo
        tracks = caption_tracks(timed, params["captions"])
    scene = compile_scene(treatment, timed, canvas=canvas)

    requested = params.get("renderer", DEFAULT_RENDERER)
    backend_name = select_renderer(requested)
    background = inputs.get("background")
    if background and backend_name != "ass":
        # refused, not dropped: a video with the flat colour where a picture was
        # asked for is a plausible artifact nobody would re-check
        raise ValueError(
            f"a background is burned by the 'ass' renderer only, not {backend_name!r}; "
            "pass renderer='ass' (it needs an ffmpeg built with libass)"
        )
    backend = resolve_renderer(backend_name)
    request.workdir.mkdir(parents=True, exist_ok=True)
    request.output.parent.mkdir(parents=True, exist_ok=True)

    extra_kwargs: dict[str, Any] = {}
    if background:
        extra_kwargs["background"] = Path(background)
        if params.get("scrim") is not None:
            extra_kwargs["scrim"] = float(params["scrim"])
    result = backend(
        scene,
        audio=audio,
        output=request.output,
        workdir=request.workdir,
        **extra_kwargs,
    )

    # Keep the treatment alongside the video: a lyric video you cannot re-derive
    # or hand-edit is an opaque artifact, which is the thing this design avoids.
    spec_path = request.workdir / "treatment.json"
    spec_path.write_text(treatment.to_json(), encoding="utf-8")
    caption_paths: dict[str, Path] = {}
    if tracks:
        from muvid.lyricvid.captions import write_caption_tracks

        caption_paths = {
            f"captions.{lang}": path
            for lang, path in write_caption_tracks(tracks, request.workdir).items()
        }

    meta: dict[str, Any] = {
        **dict(result.meta),
        # AFTER the backend's meta, so the choice `auto` made is recorded in one
        # vocabulary ("ass"/"web") rather than whatever the backend calls itself
        "renderer": backend_name,
        "renderer_requested": requested,
        "treatment_source": treatment_source,
        "timing_source": timed.source,
        "timing_measured": timed.measured,
    }
    # A repaired treatment renders something other than what was asked for.
    # That is fine — but only if the caller can SEE it. Omit-when-empty.
    if repair_notes:
        meta["treatment_repairs"] = list(repair_notes)
    if scene.meta.get("uncovered_sections"):
        meta["uncovered_sections"] = scene.meta["uncovered_sections"]
    # Indented lyrics are parsed flat, so a drawn layout does not reach the
    # scene. A Python warning is invisible to an MCP caller; this key is not.
    # Omit-when-absent, and not a treatment repair (strict=True would refuse).
    if layout_dropped:
        meta["lyrics_layout_ignored"] = layout_dropped
    return RenderResult(
        output=result.output,
        duration_s=result.duration_s
        if result.duration_s is not None
        else timed.duration,
        artifacts={**dict(result.artifacts), "treatment": spec_path, **caption_paths},
        meta=meta,
    )
