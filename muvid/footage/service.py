"""The footage operations — one function per thing you can do to a music-video project.

**This module is the single source of truth for the ``music_video`` genre's operations.**
Every surface reaches them from here and lists them from :data:`FOOTAGE_OP_SPECS`, never
again by hand:

- the MCP connector (:mod:`muvid.mcp.footage_tools`, :mod:`muvid.mcp.scoring_tools`)
  resolves ``project_id`` to the caller's workspace project, calls the function, and
  turns a :class:`~muvid.footage.errors.FootageError` into a ``ToolError``;
- a host that serves the genre (reelee's studio) reads the catalogue nw holds —
  ``nw.genre_ops("music_video")``, registered from :data:`FOOTAGE_OP_SPECS` by
  :mod:`muvid.genre_music_video` — and calls the same functions on a host-placed
  :class:`muvid.Project`'s ``footage``.

Contract of every operation here:

- the first argument is a :class:`~muvid.footage.workspace.MusicVideoFootageProject`
  (``fp``), everything else is keyword-only and JSON-able;
- the result is a JSON-able ``dict`` (no ``project_id`` — the transport knows which
  project it opened);
- a refusal raises :class:`FootageError` with a message naming the next action — never a
  transport's error type, never a raw traceback for a caller mistake;
- the docstring is **model-facing**: it is what an assistant reads to decide whether and
  how to call the operation, so it says what the operation changes and what to read in
  its reply.

Media arrives as a LOCAL file (``set_song(fp, path=...)``, ``add_clip(fp, path=...)``):
fetching a URL is the MCP connector's business, streaming an upload the host's. Either
way the file is COPIED into the project, so the caller may delete it afterwards.

**Import-light by design** (stdlib + :mod:`muvid.footage.edl` at module top): a host
imports the genre module, which imports this one to read the operations' signatures, and
must not pay for numpy/ffmpeg/fastmcp to build a catalogue.

The named-edit operations (``save_edit``, ``set_cut``, ``split_cut``, ``merge_cut``,
``replace_edit``, ``render(edit_id=...)``) are what make "change cut 7 and render again"
possible: before them, an EDL was persisted only inside a render's ``meta.json``. An edit
lives at ``footage/edits/<edit_id>.json`` and every change to it goes through
``validate_edl`` — structurally, with ``allow_unreliable=True`` (an edit is a plan; the
trust refusal belongs where the encode does, in :func:`render`).
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
import time
import uuid
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, Optional, Union

try:  # pydantic (which describes the ops for hosts) refuses typing.TypedDict below 3.12
    from typing_extensions import TypedDict
except ImportError:  # core-only install: no host builds a schema from it
    from typing import TypedDict

from muvid.footage.edl import (
    DECLARED,
    MEASURED,
    MIN_CONFIDENCE,
    MIN_MARGIN,
    MIN_SUPPORT,
    SONG_THRESHOLDS,
    FootageAlignment,
    offset_at,
    song_to_clip,
    unverified_stretches,
)
from muvid.footage.errors import FootageCancelled, FootageError

# -- resource caps (env-tunable) ----------------------------------------------
#: Most clips one project may hold (env ``MUVID_FOOTAGE_MAX_CLIPS``).
MAX_CLIPS = int(os.environ.get("MUVID_FOOTAGE_MAX_CLIPS", "8"))
#: How many songs a project may hold as candidates to choose between (muvid#135): each
#: is a full beat analysis and a planned cut when they are ranked.
MAX_SONG_CANDIDATES = int(os.environ.get("MUVID_FOOTAGE_MAX_SONG_CANDIDATES", "5"))
#: Most photos one project may hold (env ``MUVID_FOOTAGE_MAX_STILLS``) — separate from
#: :data:`MAX_CLIPS`: a photo costs no decode at cut time and a day out is dozens of them.
MAX_STILLS = int(os.environ.get("MUVID_FOOTAGE_MAX_STILLS", "40"))


def clip_limit_message(*, kind: str, limit: int, given: int) -> str:
    """The refusal for a project already holding its most ``kind`` (``video`` | ``photo``).

    One wording for every site that enforces the cap (the service and the URL-fetch
    transports), so a person reads the same plain sentence wherever they hit it: it names
    the limit, says how many the project holds and what to do next (muvid#170).
    """
    return (
        f"This project already holds the most {kind}s it can ({given} of {limit}). "
        f"Remove a {kind} to add another."
    )


from muvid.footage.media_types import (  # noqa: E402  (re-exported: public names)
    AUDIO_SUFFIXES,
    MEDIA_SUFFIXES,
    STILL_SUFFIXES,
    VIDEO_SUFFIXES,
)

#: How much of a song listening must have heard in a video — its windowed-vote support —
#: for an UNPLACEABLE video to count as "has the song, place it by hand" rather than "has
#: no song in it, cut it to the music" (env ``MUVID_HEARD_SUPPORT``). Below
#: :data:`~muvid.footage.edl.MIN_SUPPORT` (which places a video); measured: b-roll with
#: no song in it scored at most 0.33 with a positive margin (eight phone clips of a day
#: out; a 6 s one reached 0.5 at margin 0.0 — hence the margin condition too), while an
#: off-by-a-bar alias of a real recording scored 0.487 at margin +0.115 (muvid#59). A
#: first cut, not a calibration — the independent second opinion is reeleehq/mixing#55.
HEARD_SUPPORT = float(os.environ.get("MUVID_HEARD_SUPPORT", "0.4"))
#: ...and how many windows that vote must have had. A short clip votes with two or three
#: windows, where support moves in steps of a third or a half: measured, one of six 6 s
#: pure-NOISE clips against a click track scored support 0.5, margin +0.167 on a 3-window
#: vote. Below this many windows "couldn't place it" means "couldn't hear it".
MIN_HEARD_WINDOWS = int(os.environ.get("MUVID_MIN_HEARD_WINDOWS", "4"))
#: A stored photo's longest side, pixels: enough for a 4K canvas with a Ken Burns zoom,
#: small enough that a 48-megapixel phone photo does not cost every cut a big decode.
STILL_MAX_SIDE = 3840
#: What a clip's ``has_song`` may say: ``auto`` (the default — believe the listening),
#: ``yes`` (it is a recording of the song: sync it, never cut it to the music) or ``no``
#: (it is not: always cut it to the music).
HAS_SONG_CHOICES = ("auto", "yes", "no")
#: Largest clip file accepted, bytes (env ``MUVID_FOOTAGE_MAX_BYTES``).
CLIP_MAX_BYTES = int(os.environ.get("MUVID_FOOTAGE_MAX_BYTES", str(400 * 1024 * 1024)))
#: Longest clip accepted, seconds (env ``MUVID_FOOTAGE_MAX_CLIP_DURATION_S``).
CLIP_MAX_DURATION_S = int(
    os.environ.get("MUVID_FOOTAGE_MAX_CLIP_DURATION_S", str(12 * 60))
)
#: Largest song file accepted, bytes (env ``MUVID_FOOTAGE_SONG_MAX_BYTES``).
SONG_MAX_BYTES = int(
    os.environ.get("MUVID_FOOTAGE_SONG_MAX_BYTES", str(100 * 1024 * 1024))
)
#: Longest song accepted, seconds (env ``MUVID_FOOTAGE_MAX_SONG_DURATION_S``).
SONG_MAX_DURATION_S = int(
    os.environ.get("MUVID_FOOTAGE_MAX_SONG_DURATION_S", str(12 * 60))
)
#: Default cap on points-per-(clip, metric) a ``scores`` reply carries.
MAX_WIRE_POINTS = int(os.environ.get("MUVID_SCORING_MAX_POINTS_WIRE", "1500"))
#: The scoring grid step the connector and the studio default to (10 Hz).
DEFAULT_SCORE_HOP_S = 0.1

#: How far from the median offset a clip must sit to be named an outlier: several
#: devices recording one performance land within a second or two of each other.
OUTLIER_FROM_MEDIAN_S = 5.0
#: Spans shorter than this (seconds) are float noise, as in :mod:`muvid.footage.edl`.
_EPS = 1e-3
#: How long the song fades out at the end of a render that stops before the song does
#: (a trimmed edit's ``span``) — long enough not to cut the music off mid-note, short
#: enough not to eat the last bar the edit chose to end on.
TAIL_FADE_S = 1.5
#: Where in its source the cover frame is taken, as a fraction of the duration — past
#: the opening (often black or a count-in), well before the end.
COVER_AT_FRACTION = 0.25
#: Width of the cover frame, pixels (height follows the aspect).
COVER_WIDTH = 640
#: Lengths of the generated ids (hex characters).
_CLIP_ID_HEX, _EDIT_ID_HEX, _RENDER_ID_HEX = 8, 8, 12
#: Re-exported: the calibrated constants live with the aligner so that what the tools
#: REPORT and what ``validate_edl`` REFUSES cannot drift apart (muvid#59).
_MIN_CONFIDENCE = MIN_CONFIDENCE


# =============================================================================
# media: the song and the clips
# =============================================================================


def set_song(
    fp,
    *,
    path: str,
    ext: str = "",
    filename: str = "",
    duration_s: Optional[float] = None,
    notice: str = "",
    link: bool = False,
    source_url: str = "",
) -> dict:
    """Set the project's song — the clean master every video is aligned to and whose
    audio the finished video uses. Replaces any previous song.

    The file arrives from the host (an upload): ``path`` is where the host put it and
    ``filename`` its original name, so the song keeps its name and extension; it is
    copied into the project, so the host may delete its copy afterwards.
    Replacing the song THROWS AWAY every clip's offset and every footage score, because
    they were measured against the old song — re-run ``align`` afterwards. Size- and
    duration-capped.

    Returns ``song_duration`` (seconds), the stored ``song`` (name, and the
    ``artifact_id`` to play it by when the project is hosted), whether an alignment
    was dropped, and its ``asset_id`` (the file's SHA-256: pass it as ``asset_id`` to
    bind this very song into another project without fetching it again, muvid#22).
    ``link`` is the host's: ``path`` is a file already stored in another of the
    caller's projects, so the song is a hardlink of it, not a second copy.
    ``source_url`` is the host's too: the page link a song's audio was taken from, kept
    beside its copyright ``notice`` (muvid#333).
    """
    src = _existing_file(path, what="song")
    _refuse_oversize(src, cap=SONG_MAX_BYTES, what="song")
    dur = float(duration_s) if duration_s is not None else _probe_duration(src)
    if dur > SONG_MAX_DURATION_S:
        raise FootageError(
            f"song is {dur:.0f}s; the {SONG_MAX_DURATION_S}s limit is exceeded"
        )
    return _install_song(
        fp,
        src,
        ext=_ext_of(ext, filename, src),
        name=Path(filename).name if filename else "",
        duration_s=dur,
        notice=notice,
        link=link,
        source_url=source_url,
    )


def _install_song(fp, src: Path, **stored) -> dict:
    """Store ``src`` as the song (``stored`` goes to the workspace) and reply as
    ``set_song`` does."""
    had_alignment = bool(fp.load_alignments())
    fp.set_song(str(src), **stored)
    _warm(song_analysis, fp)  # the beat and sections, while the person waits anyway
    return {
        "song_duration": round(stored["duration_s"], 2),
        "song": fp.song_info(),
        "alignment_invalidated": had_alignment,
        "asset_id": fp.song_hash(),
    }


def add_song_candidate(
    fp,
    *,
    path: str,
    ext: str = "",
    filename: str = "",
    candidate_id: str = "",
    duration_s: Optional[float] = None,
) -> dict:
    """Add a song the videos could be cut to instead — a CANDIDATE (muvid#135). Bring
    two or more, ask ``rank_songs`` which one the videos fit best, then make it the
    song with ``use_song_candidate``. A candidate is not the project's song: nothing is
    listened to against it. ``candidate_id`` defaults to the file's name (made unique);
    an id already in use is refused. Size- and duration-capped like the song."""
    from muvid.catalog import hash_file

    src = _existing_file(path, what="song")
    _refuse_oversize(src, cap=SONG_MAX_BYTES, what="song")
    dur = float(duration_s) if duration_s is not None else _probe_duration(src)
    if dur > SONG_MAX_DURATION_S:
        raise FootageError(
            f"song is {dur:.0f}s; the {SONG_MAX_DURATION_S}s limit is exceeded"
        )
    taken = {c["candidate_id"] for c in fp.song_candidates()}
    if len(taken) >= MAX_SONG_CANDIDATES:
        raise FootageError(
            f"{MAX_SONG_CANDIDATES} song candidates at most — remove one first"
        )
    name = Path(filename).name if filename else src.name
    if candidate_id:
        cid = _normalised_id(candidate_id, label="candidate_id")
        if cid in taken:
            raise FootageError(
                f"song candidate {cid!r} already exists — remove it first, or pick "
                "another candidate_id"
            )
    else:
        cid = _unique_id(_id_from_name(name, fallback="song"), taken)
    cid = fp.add_song_candidate(
        cid,
        str(src),
        ext=_ext_of(ext, filename, src),
        name=name,
        duration_s=round(dur, 2),
        song_hash=hash_file(src),
    )
    _warm(_candidate_analysis, fp, cid)  # measured while the person waits anyway
    return {"candidate_id": cid, "candidates": fp.song_candidates()}


def remove_song_candidate(fp, *, candidate_id: str) -> dict:
    """Forget a song candidate and its file (the project's own song is untouched)."""
    cid = _normalised_id(candidate_id, label="candidate_id")
    if not fp.remove_song_candidate(cid):
        raise FootageError(_unknown_candidate_message(fp, cid))
    return {"removed": cid, "candidates": fp.song_candidates()}


def set_song_sequence(
    fp, *, candidate_ids: list[str], crossfade_s: Optional[float] = None
) -> dict:
    """Record the songs the footage is to be cut to ONE AFTER ANOTHER (muvid#136): the
    song candidates, in order, each blending into the next over ``crossfade_s`` seconds
    (default 2; never more than half the shortest song, as ``song_sequence`` reports).
    Two songs or more, each named once; an empty list forgets the sequence. This only
    records the order: nothing is aligned, scored or rendered, and the project's own
    song is untouched until ``use_song_sequence`` makes the sequence the song. Removing a candidate takes it out of the sequence."""
    from muvid.footage.song_sequence import DFLT_CROSSFADE_S

    ids = [_normalised_id(c, label="candidate_id") for c in candidate_ids]
    if ids:
        known = {c["candidate_id"] for c in fp.song_candidates()}
        for cid in ids:
            if cid not in known:
                raise FootageError(_unknown_candidate_message(fp, cid))
        if len(set(ids)) != len(ids):
            raise FootageError("a song can be in the sequence once; got a repeat")
        if len(ids) < 2:
            raise FootageError(
                "a sequence needs two songs or more (an empty list forgets it)"
            )
    xf = DFLT_CROSSFADE_S if crossfade_s is None else float(crossfade_s)
    if xf < 0:
        raise FootageError(f"crossfade_s must be >= 0, got {xf}")
    fp.set_song_sequence(ids, crossfade_s=xf)
    return song_sequence(fp)


def song_sequence(fp) -> dict:
    """The song sequence (muvid#136), or ``{"songs": []}`` when there is none: each
    song's ``candidate_id``, ``name`` and ``duration_s`` and where it sits on the joint
    timeline (``span``), the ``crossfade_s`` in effect, the whole ``duration_s`` and the
    ffmpeg ``audio_filtergraph`` that joins the songs. ``in_use`` says the project's song
    is this very sequence, joined (``use_song_sequence``). Nothing is measured or
    rendered."""
    from muvid.footage.song_sequence import audio_filtergraph, song_spans

    row = fp.song_sequence()
    if not row:
        return {"songs": []}
    by_id = {c["candidate_id"]: c for c in fp.song_candidates()}
    songs = [by_id[c] for c in row["candidate_ids"] if c in by_id]
    durations = [
        float(c["duration_s"])
        if c.get("duration_s")
        else _probe_duration(fp.song_candidate_path(c["candidate_id"]))
        for c in songs
    ]
    xf = row["crossfade_s"]
    spans = song_spans(durations, crossfade_s=xf)
    return {
        "songs": [
            {
                "candidate_id": c["candidate_id"],
                "name": c["name"],
                "duration_s": d,
                "span": list(sp),
            }
            for c, d, sp in zip(songs, durations, spans)
        ],
        # the blend as the timeline has it: clamped to half the shortest song
        "crossfade_s": round(durations[0] - spans[1][0], 6),
        "duration_s": spans[-1][1],
        "audio_filtergraph": audio_filtergraph(durations, crossfade_s=xf),
        "in_use": _sequence_in_use(fp, songs, xf),
    }


def _sequence_in_use(fp, rows: list[dict], crossfade_s: float) -> bool:
    mux = fp.song_sequence_mux()
    return bool(mux) and (
        [s["song_hash"] for s in mux["songs"]] == [c.get("song_hash") for c in rows]
        and mux["crossfade_s"] == crossfade_s
    )


#: How the joined song of a sequence is encoded (the render re-encodes it, so the bit
#: rate is kept high; a 12-minute join stays far inside the song's size cap).
SEQUENCE_AUDIO_EXT = ".m4a"
SEQUENCE_AUDIO_ARGS = ("-c:a", "aac", "-b:a", "256k")


def use_song_sequence(fp) -> dict:
    """Join the song sequence (``set_song_sequence``) into one audio file, each song
    blending into the next, and make it the project's song (muvid#136). Everything then
    works on the whole: videos are listened to against it, ``render`` lays it under the
    picture, and where no video carries the song ``propose_edit`` cuts each song's
    stretch on that song's own beat, giving each its own share of the footage, with a
    picture transition at each boundary.

    As ``set_song`` does, this REPLACES the previous song and throws away every offset
    and footage score measured against it: run ``align`` again. The joined length is
    capped like any song's. Returns what ``set_song`` returns, plus ``sequence``."""
    from muvid.footage.song_sequence import mux_sequence_audio, song_spans

    row = fp.song_sequence()
    if not row:
        raise FootageError("no song sequence: call set_song_sequence first")
    by_id = {c["candidate_id"]: c for c in fp.song_candidates()}
    songs = [by_id[c] for c in row["candidate_ids"] if c in by_id]
    paths = [fp.song_candidate_path(c["candidate_id"]) for c in songs]
    durations = [_probe_duration(p) for p in paths]
    xf = row["crossfade_s"]
    total = song_spans(durations, crossfade_s=xf)[-1][1]
    if total > SONG_MAX_DURATION_S:
        raise FootageError(
            f"the songs joined are {total:.0f}s; the {SONG_MAX_DURATION_S}s limit is "
            "exceeded: take a song out of the sequence"
        )
    with tempfile.TemporaryDirectory(prefix="muvid-sequence-") as tmp:
        joined = Path(tmp) / f"sequence{SEQUENCE_AUDIO_EXT}"
        mux_sequence_audio(
            paths,
            joined,
            crossfade_s=xf,
            durations=durations,
            output_args=SEQUENCE_AUDIO_ARGS,
        )
        _refuse_oversize(joined, cap=SONG_MAX_BYTES, what="song")
        name = " + ".join(Path(c["name"]).stem for c in songs)[:100]
        out = _install_song(
            fp,
            joined,
            ext=SEQUENCE_AUDIO_EXT,
            name=name + SEQUENCE_AUDIO_EXT,
            # the length of the timeline the cuts are planned on, not the padding
            duration_s=total,
            joined_from={
                "crossfade_s": xf,
                "songs": [
                    {"song_hash": c.get("song_hash"), "duration_s": d}
                    for c, d in zip(songs, durations)
                ],
            },
        )
    return {**out, "sequence": song_sequence(fp)}


def _joined_songs(fp) -> "tuple[Optional[list], float, str]":
    """``(songs, crossfade_s, note)``: the parts of a joined song, as
    :class:`~muvid.footage.song_sequence.Song` each with its own analysis, or ``None``
    when the project's song is not a join or cannot be planned song by song (``note``
    says why)."""
    from muvid.footage.song_sequence import Song

    mux = fp.song_sequence_mux()
    if not mux:
        return None, 0.0, ""
    if declared_beat_grid(fp) is not None:
        return None, 0.0, "the beat grid you declared is used for the whole sequence"
    by_hash = {c.get("song_hash"): c for c in fp.song_candidates()}
    parts = []
    for s in mux["songs"]:
        row = by_hash.get(s["song_hash"])
        if row is None:
            return (
                None,
                0.0,
                (
                    "a song of the sequence is no longer among the songs to choose from, "
                    "so the whole is cut as one song"
                ),
            )
        cid = row["candidate_id"]
        parts.append(
            Song(
                str(fp.song_candidate_path(cid)),
                s["duration_s"],
                _candidate_analysis(fp, cid),
            )
        )
    return parts, mux["crossfade_s"], ""


def use_song_candidate(fp, *, candidate_id: str) -> dict:
    """Make a song candidate the project's song (``rank_songs`` says which fits best).
    Exactly as ``set_song`` with that file: the previous song is REPLACED and every
    clip's offset and footage score measured against it is thrown away — add the
    previous song as a candidate first to keep it to come back to. The candidate stays
    a candidate."""
    cid = _normalised_id(candidate_id, label="candidate_id")
    row = next((c for c in fp.song_candidates() if c["candidate_id"] == cid), None)
    if row is None:
        raise FootageError(_unknown_candidate_message(fp, cid))
    path = fp.song_candidate_path(cid)
    filename = row["name"] if Path(row["name"]).suffix else row["name"] + path.suffix
    return set_song(
        fp, path=str(path), filename=filename, duration_s=row.get("duration_s")
    )


def rank_songs(fp) -> dict:
    """Which song the videos fit best (muvid#135): every song candidate, and the
    project's song when it has one, ranked by planning the cut to each — nothing is
    rendered — on the planner's own terms: the videos' picture changing on the song's
    beat, their feel (lively or calm) fitting its loud and quiet parts, the song left
    with no picture, and how many times over the footage must be shown to fill it.

    Returns ``ranking`` (best first): each song's ``candidate_id`` (``null`` for the
    project's own song), ``name``, ``score`` (higher fits better), the measures, and a
    ``sentence`` saying why; ``best`` names the first. Every video and photo is cut to
    the music for the comparison (a video synced to the project's song is synced only
    to that one); the project's song is cut on its declared beat grid when it has one.
    A candidate that IS the project's song is ranked once.
    """
    from muvid.footage.music_cut import song_fit, song_fit_sentence

    songs = []
    if fp.has_song():
        songs.append((None, fp.song_info()["name"], fp.song_path(), song_analysis(fp)))
    ours = fp.song_hash() if fp.has_song() else None
    for c in fp.song_candidates():
        if c.get("song_hash") and c.get("song_hash") == ours:
            continue
        cid = c["candidate_id"]
        songs.append(
            (cid, c["name"], fp.song_candidate_path(cid), _candidate_analysis(fp, cid))
        )
    if len(songs) < 2:
        raise FootageError(
            "nothing to choose between — add song candidates (add_song_candidate)"
        )
    sources = _ranking_sources(fp)
    if not sources:
        raise FootageError("no videos or photos to cut to the songs — add some first")
    rows = []
    for candidate_id, name, path, analysis in songs:
        fit = song_fit(
            str(path),
            sources,
            analysis=analysis,
            envelope_of=lambda s: _activity_envelope(fp, s),
            canvas=fp.canvas(),
        )
        rows.append(
            {
                "candidate_id": candidate_id,
                "name": name,
                **fit,
                "sentence": song_fit_sentence(name, fit),
            }
        )
    rows.sort(key=lambda r: -r["score"])
    return {"ranking": rows, "best": rows[0]["candidate_id"]}


def _unknown_candidate_message(fp, cid: str) -> str:
    return (
        f"no song candidate {cid!r}; candidates: "
        f"{[c['candidate_id'] for c in fp.song_candidates()]}"
    )


def _id_from_name(name: str, *, fallback: str) -> str:
    """A file's name made an id: anything but letters, digits, _ and - becomes _."""
    return re.sub(r"[^A-Za-z0-9_-]+", "_", Path(name).stem).strip("_")[:60] or fallback


def _unique_id(base: str, taken: set) -> str:
    """``base``, or ``base_2``, ``base_3``... — the first not in ``taken``."""
    cid, n = base, 1
    while cid in taken:
        n += 1
        cid = f"{base}_{n}"
    return cid


def _ranking_sources(fp) -> list:
    """Every video and photo as a free source — the footage cut to each song."""
    from muvid.footage.music_cut import STILL, VIDEO, FreeSource

    paths = fp.clip_paths()
    return [
        FreeSource(
            clip_id=c["clip_id"],
            path=paths[c["clip_id"]],
            kind=STILL if c.get("kind") == STILL_KIND else VIDEO,
            duration_s=None
            if c.get("kind") == STILL_KIND
            else _clip_duration(fp, c["clip_id"]),
            taken_at=c.get("taken_at"),
            taken_source=c.get("taken_source", ""),
        )
        for c in fp.manifest().get("clips", [])
    ]


def _candidate_analysis(fp, candidate_id: str):
    """A candidate's beats, bars and sections, measured once and kept by its hash."""
    row = next(c for c in fp.song_candidates() if c["candidate_id"] == candidate_id)
    return _measured_song_analysis(
        fp, path=fp.song_candidate_path(candidate_id), key=row.get("song_hash")
    )


def add_clip(
    fp,
    *,
    path: str,
    name: str = "",
    filename: str = "",
    clip_id: str = "",
    ext: str = "",
    duration_s: Optional[float] = None,
    link: bool = False,
) -> dict:
    """Add one video or photo to the project.

    A video that is a recording of the song (a concert, a dance) is synced to it once
    ``align`` has listened to it; any other video, and every photo, is cut to the music
    instead (``propose_edit``). A photo (a file ending in one of
    :data:`STILL_SUFFIXES`) is stored upright and at most :data:`STILL_MAX_SIDE` pixels
    on its longest side, and moves on screen with a pan or zoom.

    The file arrives from the host (an upload): ``path`` is where the host put it and
    ``filename`` its original name; it is copied into the project. ``name`` is what the
    video is called on screen (default: the original file name without its extension). ``clip_id`` fixes the id (default: a fresh one); an id already in the
    project is refused. Size-, duration- and count-capped.

    Run ``align`` afterwards: listening is how a video with the song in it gets its
    place on the song. Returns the ``clip_id``, its ``name`` and ``duration`` (and
    ``artifact_id`` when hosted); a video also its ``asset_id`` (the file's SHA-256: pass
    it as ``asset_id`` to bind this very video into another project without fetching it
    again, muvid#22); a photo also ``kind: "still"``, ``width``, ``height``. ``link`` is
    the host's: ``path`` is a file already stored in another of the caller's projects,
    so the video is a hardlink of it, not a second copy (a photo is always
    re-encoded, so the flag does not apply to one).
    """
    rows = fp.list_clips()
    known = {c["clip_id"] for c in rows}
    still = _is_still_name(filename or str(path), ext)
    n_stills = sum(1 for c in rows if c.get("kind") == STILL_KIND)
    if still and n_stills >= MAX_STILLS:
        raise FootageError(
            clip_limit_message(kind="photo", limit=MAX_STILLS, given=n_stills)
        )
    if not still and len(known) - n_stills >= MAX_CLIPS:
        raise FootageError(
            clip_limit_message(
                kind="video", limit=MAX_CLIPS, given=len(known) - n_stills
            )
        )
    clip_id = _normalised_id(clip_id, label="clip_id") if clip_id else ""
    if clip_id and clip_id in known:
        raise FootageError(
            f"clip {clip_id!r} is already in the project — remove it first, or add this "
            "one under another id"
        )
    src = _existing_file(path, what="clip")
    _refuse_oversize(src, cap=CLIP_MAX_BYTES, what="clip")
    if still:
        return _add_still(fp, src, clip_id=clip_id, name=name, filename=filename)
    dur = float(duration_s) if duration_s is not None else _probe_duration(src)
    if dur > CLIP_MAX_DURATION_S:
        raise FootageError(
            f"clip is {dur:.0f}s; the {CLIP_MAX_DURATION_S}s limit is exceeded"
        )
    cid = clip_id or uuid.uuid4().hex[:_CLIP_ID_HEX]
    label = name or (Path(filename).stem if filename else "") or cid
    from muvid.footage.capture_time import video_capture_time

    taken, taken_source = video_capture_time(src)
    fp.add_clip(
        cid,
        str(src),
        ext=_ext_of(ext, filename, src),
        name=label,
        taken_at=taken,
        taken_source=taken_source,
        link=link,
    )
    _record_clip_duration(fp, cid, dur)
    _picture_length(fp, cid)
    digest = _record_clip_hash(fp, cid)
    _warm(_warm_activity, fp, cid)
    _ensure_cover(fp)
    _prepare_filmstrip(fp, cid)
    out = {
        "clip_id": cid,
        "name": label,
        "duration": round(dur, 2),
        "asset_id": digest,
    }
    row = next((c for c in fp.list_clips() if c["clip_id"] == cid), {})
    if row.get("artifact_id"):
        out["artifact_id"] = row["artifact_id"]
    return out


STILL_KIND = "still"


def _is_still_name(name: str, ext: str = "") -> bool:
    suffix = ("." + ext.lstrip(".")) if ext else Path(name or "").suffix
    return suffix.lower() in STILL_SUFFIXES


def _heif_opener():
    """The HEIC reader registration: ``pi-heif`` (the `scoring` extra: decode-only, no
    GPL x265 in its wheels), else ``pillow-heif`` if that is what the machine has. Both
    apply the file's own rotation on decode and reset the EXIF tag (muvid#140)."""
    try:
        from pi_heif import register_heif_opener
    except ImportError:
        from pillow_heif import register_heif_opener  # raises the ImportError we report
    return register_heif_opener


def _add_still(fp, src: Path, *, clip_id: str, name: str, filename: str) -> dict:
    """Store a photo upright (its EXIF orientation applied — a phone portrait is stored
    sideways otherwise, and ffmpeg does not turn it), RGB, as JPEG, bounded in size."""
    import tempfile

    from muvid.catalog import hash_file

    try:
        from PIL import Image, ImageOps
    except ImportError as e:  # pragma: no cover - pillow ships with the scoring extra
        raise FootageError(f"adding photos needs Pillow ({e})") from e
    if src.suffix.lower() in (".heic", ".heif"):
        try:
            register_heif_opener = _heif_opener()
        except ImportError as e:
            raise FootageError(
                f"{src.name!r} is an iPhone HEIC photo, which this server cannot read yet "
                "— export it as JPEG (on the iPhone: Settings > Camera > Formats > Most "
                "Compatible) and add it again"
            ) from e
        register_heif_opener()
    try:
        with Image.open(src) as im:
            from muvid.footage.capture_time import photo_capture_time

            taken, taken_source = photo_capture_time(
                im
            )  # before the re-save drops EXIF
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((STILL_MAX_SIDE, STILL_MAX_SIDE))
            with tempfile.TemporaryDirectory() as tmp:
                normalised = Path(tmp) / "still.jpg"
                im.save(normalised, "JPEG", quality=92)
                width, height = im.size
                cid = clip_id or uuid.uuid4().hex[:_CLIP_ID_HEX]
                label = name or (Path(filename).stem if filename else "") or cid
                fp.add_clip(
                    cid,
                    str(normalised),
                    ext="jpg",
                    name=label,
                    kind=STILL_KIND,
                    taken_at=taken,
                    taken_source=taken_source,
                    source_hash=hash_file(src),
                )
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        # PIL's "cannot identify image file" is an OSError; a huge photo is a bomb error
        raise FootageError(f"could not read {src.name!r} as a photo: {e}") from e
    _ensure_cover(fp)
    out = {
        "clip_id": cid,
        "name": label,
        "kind": STILL_KIND,
        "duration": None,
        "width": width,
        "height": height,
    }
    row = next((c for c in fp.list_clips() if c["clip_id"] == cid), {})
    if row.get("artifact_id"):
        out["artifact_id"] = row["artifact_id"]
    return out


def set_has_song(fp, *, clip_id: str, has_song: Literal["auto", "yes", "no"]) -> dict:
    """Say whether a video has the song in its own sound — overriding what listening found.

    ``"yes"``: it is a recording of the song (a concert, a dance); it is synced to the
    song and never cut freely to the music. ``"no"``: it is not (a day out, b-roll); it
    is always cut to the music. ``"auto"`` (the default) believes the listening: a
    video ``align`` placed confidently is synced, any other is cut to the music. A
    photo is always cut to the music. Like a hand-placed offset, the choice survives
    listening again. Takes effect at the next ``propose_edit``.
    """
    cid = _normalised_id(clip_id, label="clip_id")
    if has_song not in HAS_SONG_CHOICES:
        raise FootageError(
            f"has_song must be one of {list(HAS_SONG_CHOICES)}, got {has_song!r}"
        )

    def choose(m) -> dict:
        row = next((c for c in m.get("clips", []) if c.get("clip_id") == cid), None)
        if row is None:
            raise FootageError(_unknown_clip_message(cid, fp.list_clips()))
        if row.get("kind") == STILL_KIND and has_song != "auto":
            raise FootageError("a photo has no sound — it is always cut to the music")
        if has_song == "auto":
            row.pop("has_song", None)
        else:
            row["has_song"] = has_song
        return row

    row = fp.update_manifest(choose)
    placements = _alignment_graph(fp)
    return {
        "clip_id": cid,
        "has_song": has_song,
        "role": _role_of(row, placements.get(cid)),
    }


#: A clip's role in the edit: SYNCED to the song where it was filmed, cut FREEly to the
#: music (:mod:`muvid.footage.music_cut`), or NOT YET LISTENED to (a video ``align`` has
#: not heard, which nothing may guess about: a concert cut to the music is a desynced
#: concert, the muvid#59 failure by another road).
SYNCED, FREE_ROLE, UNHEARD = "synced", "to_the_music", "not_listened"


def heard_the_song(alignment) -> bool:
    """Did listening hear the song in this video, placed or not? ``True`` when the
    aligner vouches for its place, and ALSO when it could not place it but enough of the
    clip agreed on some offset (:data:`HEARD_SUPPORT`) — the repetitive-song case of
    muvid#59, where the song is plainly there and its place is ambiguous. ``False`` is
    "couldn't hear the song in it": the video is cut to the music. A song fingerprint
    that says the song is ABSENT (muvid#251) settles it the same way: that video is
    b-roll, cut to the music, not a synced clip that failed to place."""
    from muvid.footage.edl import SONG_ABSENT, judge_song_match

    if judge_song_match(getattr(alignment, "song_match", None)) == SONG_ABSENT:
        return False
    if alignment.reliable:
        return True
    # Both, because support alone is coarse on a short clip (a 6 s clip votes with two
    # or three windows: 0.33, 0.5) — measured, a 6 s b-roll clip at support 0.5 had a
    # margin of 0.0, while the muvid#59 alias was 0.487 with a margin of +0.115.
    return (
        alignment.support is not None
        and alignment.support >= HEARD_SUPPORT
        and alignment.margin is not None
        and alignment.margin > 0.0
        and _vote_windows(alignment) >= MIN_HEARD_WINDOWS
    )


def _vote_windows(alignment) -> int:
    """How many windows the aligner's vote had (0 when it does not say)."""
    w, h = alignment.window_s, alignment.hop_s
    if not w or not h or alignment.duration_s < w:
        return 0
    return 1 + int((alignment.duration_s - w) // h)


def _role_of(row: dict, alignment) -> str:
    """The one rule that decides how a clip is used: a photo is cut to the music; what a
    person said (``set_has_song``) holds; a video nobody has listened to is UNHEARD; a
    video listening heard the song in is synced (placed, or set aside until placed by
    hand when its place is unsure); any other is cut to the music."""
    if row.get("kind") == STILL_KIND:
        return FREE_ROLE
    has = row.get("has_song", "auto")
    if has == "yes":
        return SYNCED
    if has == "no":
        return FREE_ROLE
    if alignment is None:
        return UNHEARD
    return SYNCED if heard_the_song(alignment) else FREE_ROLE


def _aligned(fp) -> list:
    """The saved alignments as the planner and the gate read them: each overlapping
    video's coverage ends at its picture's last frame (:func:`~muvid.footage.edl.
    with_pictures`, muvid#344). For the READERS of a placement — never for a writer,
    which would persist the clamped coverage."""
    from muvid.footage.edl import with_pictures

    return with_pictures(fp.load_alignments(), fp.manifest().get("clips", []))


def _alignment_graph(fp, *, song_duration: "float | None" = None):
    """The saved alignments as an :class:`~muvid.footage.alignment_graph.AlignmentGraph`
    (the index every reader of a placement used to build by hand, muvid#17). Give
    ``song_duration`` to also ask it for the coverage."""
    from muvid.footage.alignment_graph import AlignmentGraph

    return AlignmentGraph(fp.load_alignments(), song_duration=song_duration)


def get_alignment(fp) -> dict:
    """Where each video sits on the song, and what part of the song no video covers.

    The saved alignment (run ``align`` first) with a compact summary: per video its
    offset, how it was placed (``source``), its coverage, the number of measured
    ``spans`` and the ``unverified`` stretches of its clip no span confirms (both
    ``null`` until ``measure_spans`` has run); then ``coverage`` — the song's
    ``covered`` intervals and its ``gaps``, each with an explicit ``start`` and ``end`` in
    song seconds, which together tile the song exactly. Reads only.
    """
    graph = _alignment_graph(
        fp, song_duration=fp.song_duration() if fp.has_song() else 0.0
    )
    if not len(graph):
        raise FootageError("no alignment yet — call align_footage first")
    cov = graph.coverage()
    return {
        "alignments": [a.to_dict() for a in graph.values()],
        "clips": [
            {
                "clip_id": a.clip_id,
                "offset_s": a.offset_s,
                "source": a.source,
                "overlaps": a.overlaps,
                "coverage": list(a.coverage),
                "n_spans": None if a.spans is None else len(a.spans),
                # clip-time stretches of its placement no span confirms (None: not measured)
                "unverified": _unverified_rows(a),
            }
            for a in graph.values()
        ],
        "coverage": {
            "song_duration": cov["song_duration"],
            "covered": [i.to_dict() for i in cov["covered"]],
            "gaps": [i.to_dict() for i in cov["gaps"]],
            "covered_s": round(cov["covered_s"], 3),
            "gap_s": round(cov["gap_s"], 3),
        },
    }


def subsegment(fp, *, clip_id: str, song_start: float, song_end: float) -> dict:
    """Which part of one video plays under a stretch of the song. Reads only.

    Give the ``clip_id`` and the song time you care about (``song_start`` to ``song_end``,
    seconds); the answer is that stretch in the video's OWN time (``clip``), so a caller
    can look at, trim or re-measure just that part. Both come back labelled
    (``song`` / ``clip``, each ``{start, end}``) so the two clocks are never confused.
    It uses the saved alignment (run ``align_footage`` first) and is a pure translation
    by the video's offset: it refuses, naming the requested and the valid interval, a
    stretch the video does not cover. It says nothing about how well the video matches
    the song there (see ``reliable`` and ``support`` on the alignment).
    """
    from muvid.footage.intervals import subsegment as _subsegment

    by_id = {a.clip_id: a for a in _aligned(fp)}
    if clip_id not in by_id:
        raise FootageError(
            f"no alignment for clip {clip_id!r}"
            + (
                f" (aligned: {sorted(by_id)})"
                if by_id
                else " — call align_footage first"
            )
        )
    try:
        song, clip = _subsegment(by_id[clip_id], song_start, song_end)
    except ValueError as e:
        raise FootageError(str(e)) from e
    return {"clip_id": clip_id, "song": song.to_dict(), "clip": clip.to_dict()}


def _unverified_rows(a) -> "list[dict] | None":
    gaps = unverified_stretches(a)
    return None if gaps is None else [{"start": lo, "end": hi} for lo, hi in gaps]


def _placements(fp, *, on_unreadable=None) -> list:
    """A placement for EVERY clip: its alignment where it has one, else an UNPLACED
    record (never persisted) carrying its duration — what a free cut needs to be
    validated and rendered. A photo's duration is the bound
    :data:`~muvid.footage.edl.STILL_DURATION_S`.

    A video whose length cannot be read is a refusal, unless ``on_unreadable`` is given:
    then it is called with ``(clip_id, error)`` and the clip gets a zero-length unplaced
    record, so one bad file does not cost every other clip its place (the editor
    document's lanes, muvid#138)."""
    from muvid.footage.edl import STILL_DURATION_S, unplaced, with_pictures

    aligns = fp.load_alignments()
    have = {a.clip_id for a in aligns}
    out = list(aligns)
    for c in fp.manifest().get("clips", []):
        cid = c["clip_id"]
        if cid in have:
            continue
        if c.get("kind") == STILL_KIND:
            out.append(unplaced(cid, STILL_DURATION_S))
            continue
        try:
            out.append(unplaced(cid, _clip_duration(fp, cid)))
        except FootageError as e:
            if on_unreadable is None:
                raise
            on_unreadable(cid, e)
            out.append(unplaced(cid, 0.0))
    return with_pictures(out, _with_recorded_pictures(fp))


def footage_roles(fp) -> dict:
    """``{clip_id: "synced" | "to_the_music"}`` — how ``propose_edit`` will use each clip."""
    by_id = _alignment_graph(fp)
    return {
        c["clip_id"]: _role_of(c, by_id.get(c["clip_id"]))
        for c in fp.manifest().get("clips", [])
    }


def _free_sources(fp, placements) -> list:
    """The clips and photos to cut to the music, as :class:`music_cut.FreeSource`.

    A video's ``duration_s`` is the length the planner may read, which is the length the
    gate checks a free cut against (:func:`~muvid.footage.edl.free_length`, muvid#322:
    the picture's own).
    A phone video whose audio track is shorter than its picture otherwise got in-points
    the gate then refused (muvid#290: "does not contain song span", on a 21.6 s video
    with 20 s of audio)."""
    from muvid.footage.edl import free_length
    from muvid.footage.music_cut import STILL, VIDEO, FreeSource

    by_id = _alignment_graph(fp)
    placed = {a.clip_id: a for a in placements}
    paths = fp.clip_paths()
    out = []
    for c in fp.manifest().get("clips", []):
        cid = c["clip_id"]
        if _role_of(c, by_id.get(cid)) != FREE_ROLE:
            continue
        still = c.get("kind") == STILL_KIND
        out.append(
            FreeSource(
                clip_id=cid,
                path=paths[cid],
                kind=STILL if still else VIDEO,
                duration_s=None if still else free_length(placed[cid]),
                taken_at=c.get("taken_at"),
                taken_source=c.get("taken_source", ""),
            )
        )
    return out


def _activity_envelope(
    fp, source, *, shots: bool = False, faces: bool = False, variety: bool = False
):
    """A video's picture-change envelope, measured once and kept (``beats/``).

    It carries the video's subject motion when the visual pass already measured it (read,
    never measured here: that pass runs optical flow), and, with ``shots=True``, its shot
    boundaries (measured once with PySceneDetect, the optional ``shots`` extra; without it
    the envelope has none and no cut is held to them). With ``faces=True`` it also says
    where a face is on screen (measured once, OpenCV's own cascade), and with
    ``variety=True`` what the picture shows (SigLIP embeddings, measured once; the
    ``variety`` extra and cached weights, else a :class:`FootageError` that says how)."""
    from muvid.footage import beats as bs
    from muvid.footage.music_cut import Envelope

    path = Path(source.path)
    media_hash = _recorded_clip_hash(fp, source.clip_id, path)
    try:
        record = bs.cached_signals(
            fp.root,
            media_hash,
            bs.ACTIVITY,
            lambda: bs.activity_signal(path),
        )
    except Exception:  # noqa: BLE001 — cv2.error, a decoder's own: unmeasured, never fatal
        return None  # the planner's blind stride
    signals = dict(record.get("signals") or {})
    seen = bs.peek_signals(fp.root, media_hash, "video")
    if seen and bs.MOTION in (seen.get("signals") or {}):
        signals[bs.MOTION] = seen["signals"][bs.MOTION]
    if shots:
        try:
            found = bs.cached_signals(
                fp.root, media_hash, bs.SHOTS, lambda: bs.shot_signal(path)
            )
            signals.update(found.get("signals") or {})
        except Exception:  # noqa: BLE001 — scenedetect missing or a decoder's own: no boundaries
            pass
    if faces:
        try:
            found = bs.cached_signals(
                fp.root, media_hash, bs.FACES, lambda: bs.face_signal(path)
            )
            signals.update(found.get("signals") or {})
        except Exception:  # noqa: BLE001 — no cascade or a decoder's own: unmeasured
            pass
    if variety:
        try:
            found = bs.cached_signals(
                fp.root, media_hash, bs.VARIETY, lambda: bs.variety_signal(path)
            )
            signals.update(found.get("signals") or {})
        except bs.EmbedderError as e:  # asked for and cannot run: say so, and how
            raise FootageError(str(e)) from e
        except Exception:  # noqa: BLE001 — this video's decoder: it alone is unmeasured
            # (variety_signal raises everything else as EmbedderError, above)
            pass
    return Envelope.from_signals(signals)


def song_analysis(fp):
    """The song's beats, bars and sections for cutting to the music
    (:func:`muvid.montage.analysis.analyze`), measured once per song and kept beside the
    other per-media measurements (``beats/``), keyed on the song's hash.

    For a song joined from a sequence (``use_song_sequence``) that ``propose_edit`` cuts
    song by song, it is each song's own analysis (measured once per song) laid onto the
    joint timeline (:func:`~muvid.footage.song_sequence.sequence_analysis`, its
    ``parts`` saying each song's span and pace): the very grids the cuts were placed on,
    so every reader (``explain_edit``, the editor's beat lane, ``propose_promo``) sees
    them. Otherwise (one song, a declared grid, a song of the sequence gone) it is what
    it always was (muvid#136)."""
    parts, crossfade_s, _ = _joined_songs(fp)
    if parts:
        from muvid.footage.song_sequence import sequence_analysis

        return sequence_analysis(parts, crossfade_s=crossfade_s)
    return _with_declared_grid(fp, _measured_song_analysis(fp))


#: Bumped when the montage analysis gains a field a cut depends on, so a cache written
#: before it is measured once more rather than read forever: ``-v2`` is the per-beat
#: accent rank (``cut_rank``, muvid#272), without which ``cut_on="accents"`` silently
#: cut on the grid. An absent field cannot be told from an empty one (``to_dict`` drops
#: an empty rank), hence a key, not a check.
_ANALYSIS_CACHE_TAG = "-v2"


def _measured_song_analysis(fp, *, path=None, key=None):
    """The estimator's analysis of the song (or of the song file at ``path``, keyed by
    its content hash ``key`` — a candidate, muvid#135), cached; a declared grid is NOT
    in it."""
    from muvid.catalog import hash_file
    from muvid.footage import music_cut
    from muvid.footage.media_views import read_json, write_json
    from muvid.montage.analysis import Analysis

    song = Path(path) if path is not None else fp.song_path()
    key = key or (fp.song_hash() if path is None else hash_file(song))
    cache = (
        Path(fp.root)
        / "beats"
        / f"{key[:16]}-montage-analysis{_ANALYSIS_CACHE_TAG}.json"
    )
    cached = read_json(cache)
    if cached is not None:
        try:
            return Analysis.from_dict(cached)
        except (KeyError, TypeError, ValueError):
            pass  # an older shape: measure again
    analysis = music_cut._default_analysis(str(song))
    write_json(cache, analysis.to_dict())
    return analysis


def _with_declared_grid(fp, analysis):
    """``analysis`` with a person's declared beats and bars in place of the estimate's
    (never persisted: clearing the grid must bring the estimate back). The per-bar
    energies and the per-beat cut rank belonged to the estimator's bars and beats, so
    they are dropped."""
    from dataclasses import replace

    declared = declared_beat_grid(fp)
    if declared is None:
        return analysis
    from muvid.footage.beats import fitted_tempo

    beats = declared["beat_times"]
    return replace(
        analysis,
        tempo_bpm=declared.get("tempo_bpm")
        or fitted_tempo(beats)
        or analysis.tempo_bpm,
        beats=tuple(beats),
        downbeats=tuple(declared["downbeat_times"]),
        beats_per_bar=declared["beats_per_bar"],
        beat_source=DECLARED,
        bar_energy_db=(),
        cut_rank=(),  # ranked the estimator's beats, not these (muvid#275 review)
    )


def _warm(fn, *args) -> None:
    """Measure now what "Cut it for me" would otherwise measure on the spot — at upload,
    where a person already waits. Best-effort: a failure here is measured (and reported)
    again when it is needed."""
    try:
        fn(*args)
    except Exception:  # noqa: BLE001
        pass


def _set_aside_unvouched(entries, alignments):
    """Turn every anchored cut to an unvouched clip into a gap, reported as
    :class:`~muvid.footage.edl.ExcludedSpan` — the muvid#88 recovery, without its
    "keep the edit non-empty" clause, for when the music can fill what it leaves."""
    from muvid.footage.edl import ExcludedSpan, _exclusion_reason, judge_song_match

    by_id = {a.clip_id: a for a in alignments}
    kept, excluded = [], []
    for e in entries:
        a = None if e.is_gap or e.is_free else by_id.get(e.clip_id)
        if a is None or a.reliable:
            kept.append(e)
            continue
        excluded.append(
            ExcludedSpan(
                clip_id=e.clip_id,
                song_start=e.song_start,
                song_end=e.song_end,
                reason=_exclusion_reason(e, alignments),
                confidence=a.confidence,
                support=a.support,
                margin=a.margin,
                song_verdict=judge_song_match(a.song_match),
            )
        )
    return [e for e in kept if not e.is_gap], excluded


#: How the cuts to the music change picture — the person's words for the montage
#: archetypes (``muvid.montage.spec.ARCHETYPES``): hard cuts on the beat, fades that
#: start on the beat, or the song's choice (a slow song: fades). The flip-book
#: archetype (``stop_motion``) is not offered: a hold every half beat is 1,400 cuts on
#: a four-minute song, past the edit's cut limit — it is for short songs and photos.
STYLES = {
    "auto": "auto",
    "cuts": "beat_cut",
    "fades": "ballad_dissolve",
}


def _music_fill(
    fp,
    entries,
    sources,
    song_dur,
    *,
    pace: str = "",
    style: str = "auto",
    canvas=None,
    order: str = "",
    cut_on: str = "",
    channels=None,
    shots: bool = False,
):
    """Replace the gap entries of ``entries`` with free cuts of ``sources`` cut to the
    music; ``(entries, report)``. The synced cuts are untouched. ``channels`` weighs the
    subject/camera/faces picture channels and ``shots`` holds every cut to its video's shot
    boundaries (muvid#132; both off by default, so a plan is what it was)."""
    from muvid.footage.assemble import DEFAULT_FPS
    from muvid.footage.edl import MAX_EDL_ENTRIES, fill_gaps
    from muvid.footage.music_cut import DEFAULT_ORDER, fill_spans
    from muvid.footage.song_sequence import merged_report, plan_sequence

    entries = fill_gaps(entries, song_dur) if entries else []
    gaps = (
        [(e.song_start, e.song_end) for e in entries if e.is_gap]
        if entries
        else [(0.0, song_dur)]
    )
    if not gaps or not sources:
        return entries, None
    how = dict(
        archetype=STYLES[style or "auto"],
        cut_feel=pace,
        cut_on=cut_on,
        order=order or DEFAULT_ORDER,
        envelope_of=lambda s: _activity_envelope(
            fp,
            s,
            shots=shots,
            faces=bool((channels or {}).get("faces")),
            variety=bool((channels or {}).get("variety")),
        ),
        channels=channels,
        canvas=canvas or fp.canvas(),
        fps=DEFAULT_FPS,
        # the synced cuts count against the same cap (muvid#228)
        # (at least 1: past the cap already, the gate refuses the edit and says why)
        max_cuts=max(1, MAX_EDL_ENTRIES - sum(1 for e in entries if not e.is_gap)),
    )
    parts, crossfade_s, note = _joined_songs(fp)
    if parts and any(not e.is_gap for e in entries):
        note = (
            "videos synced to the song break it up, so the rest is cut as one song "
            "(on each song's own beat), not song by song"
        )
    elif parts:
        # footage is shared out over the songs in the order the pictures will follow
        if how["order"] == "taken":
            sources = sorted(
                sources, key=lambda s: (s.taken_at is None, s.taken_at or 0.0)
            )
        seq = plan_sequence(parts, sources, crossfade_s=crossfade_s, **how)
        return fill_gaps(seq.entries, song_dur), merged_report(seq)
    cut = fill_spans(
        str(fp.song_path()),
        sources,
        analysis=song_analysis(fp),
        spans=gaps,
        song_duration=song_dur,
        **how,
    )
    if note:
        cut.report["sequence_note"] = note
    kept = [e for e in entries if not e.is_gap]
    return fill_gaps(
        sorted(kept + cut.entries, key=lambda e: e.song_start), song_dur
    ), cut.report


def remove_clip(fp, *, clip_id: str) -> dict:
    """Remove one footage video from the project — its stored file and its entry.

    Irreversible for the clip (add it again if it was a mistake); existing renders are
    untouched. Removal INVALIDATES every measured offset and every footage score, as
    changing the song does — the alignment describes the clip set it was measured on —
    so run ``align`` again before cutting. Offsets a person DECLARED for the remaining
    clips are kept. An unknown ``clip_id`` is refused, naming the project's clips.
    """
    known = fp.list_clips()
    if clip_id not in {c["clip_id"] for c in known}:
        raise FootageError(_unknown_clip_message(clip_id, known))
    try:
        removed = fp.remove_clip(clip_id)
    except KeyError:  # removed meanwhile: the workspace re-checks under the lock (#236)
        raise FootageError(_unknown_clip_message(clip_id, fp.list_clips())) from None
    return {
        "removed": {"clip_id": removed["clip_id"], "name": removed["name"]},
        "clips": fp.list_clips(),
        "alignment_invalidated": removed["alignment_invalidated"],
        "scores_invalidated": removed["scores_invalidated"],
    }


def _normalised_id(value: str, *, label: str) -> str:
    """A caller's id, stripped and checked (letters, digits, ``_``, ``-``; ≤64)."""
    from muvid.footage.workspace import normalise_id

    try:
        return normalise_id(value, label=label)
    except ValueError as e:
        raise FootageError(str(e)) from e


def _unknown_clip_message(clip_id: str, known: list[dict]) -> str:
    if not known:
        return f"unknown clip_id {clip_id!r} — this project has no clips (add_footage first)"
    listed = ", ".join(
        (
            c["clip_id"]
            if c.get("name", c["clip_id"]) == c["clip_id"]
            else f"{c['clip_id']} ({c['name']})"
        )
        for c in known
    )
    return f"unknown clip_id {clip_id!r} — this project's clips are: {listed}"


# =============================================================================
# the state of the project
# =============================================================================


#: What ``status`` says of a song candidate: never its file or its content hash
#: (a cache key), as ``song_info`` says neither of the song.
_CANDIDATE_FIELDS = ("candidate_id", "name", "duration_s", "artifact_id")


def status(fp) -> dict:
    """Where the music video stands: the song, the videos and where each sits on the
    song, the saved edits, the finished videos, and the next useful step.

    ``aligned`` lists the clips that have an offset; ``alignments`` says for each one
    whether the offset was ``measured`` (by ``align``) or ``declared`` (``set_offset``)
    and whether it is trusted for rendering (``reliable``). ``renders`` is newest first
    (the same rows ``renders`` gives — no server paths). ``song_candidates`` are the
    songs it could be cut to instead (``add_song_candidate``; no server paths), so a
    screen can list them without a second read.
    ``next_step`` names the operation that moves the project forward and why.
    """
    m = fp.manifest()
    aligns = _aligned(fp)
    render_rows = renders(fp)["renders"]
    edit_rows = [_edit_summary(fp, rec) for rec in fp.list_edit_records()]
    out = {
        "title": m.get("title", fp.project_id),
        "canvas": m.get("canvas"),
        "has_song": fp.has_song(),
        "song_duration": round(fp.song_duration(), 2) if fp.has_song() else None,
        "clips": fp.list_clips(),
        "aligned": [a.clip_id for a in aligns],
        "renders": render_rows,
        "song": fp.song_info(),
        "song_candidates": [
            {k: c[k] for k in _CANDIDATE_FIELDS if k in c} for c in fp.song_candidates()
        ],
        "alignments": [_alignment_row(a) for a in aligns],
        # how "Cut it for me" will use each clip: synced, or cut to the music
        "roles": footage_roles(fp),
        "edits": edit_rows,
        "next_step": _next_step(fp, aligns, edit_rows, render_rows),
        "limits": dict(FOOTAGE_LIMITS),
    }
    cover = fp.cover_info()
    if cover and cover.get("artifact_id"):
        out["cover_artifact_id"] = cover["artifact_id"]
    return out


def status_summary(fp) -> dict:
    """Where the music video stands, COUNTED (muvid#232): what a host's status door
    serves (``muvid.Project.genre_status``) and an agent reads first. Built from cheap
    reads only — the manifest, the alignments, the edit records, the finished render
    folders — so a polled endpoint never validates an edit, probes a file or writes a
    render's metadata; no paths, no per-item lists.

    ``placed`` counts videos whose offset is trusted and on the song; ``unplaced_synced``
    the ones that should be synced (they have the song in them) and could not be
    placed — the number that means a problem, unlike a video cut to the music.
    """
    m = fp.manifest()
    aligns = _aligned(fp)
    roles = footage_roles(fp)
    clips = m.get("clips", [])
    stills = sum(1 for c in clips if c.get("kind") == STILL_KIND)
    n_edits = len(fp.list_edit_records())
    rdir = fp.renders_dir
    n_renders = (
        sum(1 for d in rdir.iterdir() if (d / "meta.json").is_file())
        if rdir.is_dir()
        else 0
    )
    duration = m.get("song_duration")
    return {
        "has_song": fp.has_song(),
        "song_duration_s": None if duration is None else round(float(duration), 2),
        "videos": len(clips) - stills,
        "photos": stills,
        "placed": sum(1 for a in aligns if a.reliable and a.overlaps),
        "unplaced_synced": sum(
            1 for a in aligns if not a.reliable and roles.get(a.clip_id) == SYNCED
        ),
        "edits": n_edits,
        "renders": n_renders,
        # its checks only ask whether there are edits / renders, so counts serve
        "next_step": _next_step(fp, aligns, n_edits, n_renders),
    }


def _alignment_row(a: FootageAlignment) -> dict:
    return {
        "clip_id": a.clip_id,
        "offset_s": a.offset_s,
        "source": a.source,
        "reliable": a.reliable,
        "overlaps": a.overlaps,
        "coverage": list(a.coverage),
        "duration_s": a.duration_s,
        # the video's clock, when a drift is stored (muvid#18)
        **({"rate": a.rate} if a.rate != 1.0 else {}),
        **_song_opinion_row(a),
    }


def _song_opinion_row(a: FootageAlignment) -> dict:
    """``{song_verdict, song_reason}`` from the clip's song fingerprint (muvid#251), or
    ``{}`` when it was not measured (omit-when-absent: replies stay as they were)."""
    from muvid.footage.edl import song_opinion

    opinion = song_opinion(getattr(a, "song_match", None))
    if opinion is None:
        return {}
    return {"song_verdict": opinion[0], "song_reason": opinion[1]}


def _next_step(fp, aligns, edit_rows, render_rows) -> dict:
    """The one operation that moves the project forward, and why — in workflow order."""
    rows = fp.list_clips()
    clip_ids = {c["clip_id"] for c in rows}
    video_ids = {c["clip_id"] for c in rows if c.get("kind") != STILL_KIND}
    said_yes = {c["clip_id"] for c in rows if c.get("has_song") == "yes"}
    aligned = {a.clip_id for a in aligns}
    steps = (
        (not fp.has_song(), "set_song", "there is no song yet"),
        (not clip_ids, "add_clip", "there are no videos or photos yet"),
        (
            not video_ids <= aligned,
            "align",
            "some videos have not been listened to yet — listening is how a video "
            "with the song in it gets synced (the others are cut to the music)",
        ),
        (
            any(not a.reliable and a.clip_id in said_yes for a in aligns),
            "set_offset",
            "a video you said has the song in it could not be placed by listening — "
            "place it by hand",
        ),
        (not edit_rows, "propose_edit", "there is no edit yet"),
        (not render_rows, "render", "no edit has been made into a video yet"),
    )
    for condition, op, why in steps:
        if condition:
            return {"op": op, "why": why}
    return {
        "op": "set_cut",
        "why": "the video is made — watch it, change a cut, and make it again",
    }


# =============================================================================
# where each clip sits on the song
# =============================================================================


@contextmanager
def _alignments_merge(
    fp, *, song_hash: Optional[str] = None, song_changed_message: str = ""
):
    """Hold the alignments lock for one read-modify-write of ``alignments.json``.

    Every service writer (``align``, ``set_offset``, ``clear_offset``,
    ``measure_spans``) measures outside the lock and merges inside it, against what is
    on disk NOW (muvid#236). Given the ``song_hash`` the caller measured against, this
    refuses with ``song_changed_message`` when the song was replaced meanwhile. It
    yields ``(previous, commit)``: the records on disk, and ``commit(aligns) -> stale``,
    which saves and drops the scores when ``align_fingerprint`` moved.

    Scores are keyed to the offsets they were computed under (``align_fingerprint`` is
    that key's SSOT), so a write that reproduces the same offsets — a re-align landing
    where it was, or spans attached by ``measure_spans`` — must not throw away the most
    expensive artifact in the pipeline (muvid#24 B4). Correctness does not depend on
    deleting here — the read path refuses stale scores via ``manifest_is_current`` —
    this only reclaims storage the moment the scores are known to be stale. The import
    is lazy because ``scoring.grid`` pulls numpy and this module stays import-light.
    """
    from muvid.footage.scoring.grid import align_fingerprint

    with fp.alignments_lock():
        if song_hash is not None and fp.song_hash() != song_hash:
            raise FootageError(song_changed_message)
        previous = fp.load_alignments()

        def commit(aligns: list[FootageAlignment]) -> bool:
            fp.save_alignments(aligns)
            stale = align_fingerprint(aligns) != align_fingerprint(previous)
            if stale:
                fp.invalidate_scores()
            return stale

        yield previous, commit


def align(fp) -> dict:
    """Find where each video sits on the song by listening to its own audio, and save it.

    Returns each clip's offset, a confidence in [0,1], its ``support`` (the fraction of
    the clip that agrees on that offset, ``null`` when the aligner took a single
    whole-clip measurement), and its coverage of the song, plus these lists:

    - ``low_confidence`` — clips that matched weakly, for reporting;
    - ``unreliable`` — clips whose offset the aligner will NOT vouch for: most often a
      video that simply does not have the song in it (a day out, b-roll). These stay
      in the project, and ``propose_edit`` cuts them TO the music instead of syncing
      them (``footage_roles``) — unless listening heard the song in them without being
      able to place it (``heard_the_song``), or a person said they have the song
      (``set_has_song yes``). Those stay synced: the auto path prefers other clips over
      them and sets aside a span only they cover (``coverage.excluded``, muvid#88),
      which is then filled from the footage cut to the music, if there is any. Rendering still REFUSES an explicit edit that cuts to one, and still
      refuses an auto edit when NO clip is trustworthy, unless called with
      ``allow_unreliable=true`` — because a wrong offset does not fail, it renders a
      video out of sync with the song (muvid#59). Re-align, place the clip by hand
      (``set_offset``), accept the smaller edit, or opt in deliberately;
    - ``no_consensus`` — clips too short to be put to a vote at all (under about 4.5 s).
      **A clip in this list can be marked reliable and still be wrong**, and no other
      field will say so: its offset rests on one measurement, judged by a confidence
      score that does not rank correctness in this band — measured on the muvid#59
      shoot, the WRONG offset scored highest of three (0.834 against 0.566 and 0.621),
      and on a repeating fixture a 4.4 s clip landing 8 s out is vouched at 0.381.
      Nothing is refused on this basis, because refusing would take the correct short
      clips with it. So if a short clip looks out of sync in the render, this list is
      the first place to look — and muvid#91 is where that trade-off is being decided.

    A clip whose offset a person DECLARED (``set_offset``) is ALWAYS left alone — a
    person placed it, usually because the aligner got it wrong (muvid#59) — and is named
    in ``kept_declared``. To have one measured again, ``clear_offset`` it first. Every
    measured record says ``source: "measured"``. ``cleared_meanwhile`` names clips whose
    declared offset was forgotten (``clear_offset``) while this ran: they were skipped
    as declared and now have no place on the song — run align again to measure them.

    Run this after adding/removing clips and before cutting.

    Re-running with the song, the clips' bytes and the aligner's thresholds all unchanged
    (and ``alignments.json`` untouched since) measures nothing and says ``"cached": true``
    (muvid#17); (the private ``_align_run(force=True)`` measures anyway).
    """
    return _align_run(fp, force=False)


def _align_run(fp, *, force: bool) -> dict:
    """:func:`align`, with ``force`` to measure even when the cache holds (muvid#17)."""
    from muvid.footage import align_cache
    from muvid.footage.align import align_footage as _align

    if not fp.has_song():
        raise FootageError("no song set — call set_song first")
    stills = {c["clip_id"] for c in fp.list_clips() if c.get("kind") == STILL_KIND}
    clips = [(cid, p) for cid, p in fp.clip_paths().items() if cid not in stills]
    if not clips:
        raise FootageError(
            "no videos to listen to — add a video (photos have no sound to place them by)"
        )
    song_hash = fp.song_hash()
    key = align_cache.run_key(
        song_hash,
        align_cache.file_digests(fp.root, dict(clips)),
        {
            "min_support": MIN_SUPPORT,
            "min_margin": MIN_MARGIN,
            "song_thresholds": dict(SONG_THRESHOLDS),
        },
    )
    if not force and align_cache.is_hit(fp.root, key):
        on_disk = {a.clip_id: a for a in fp.load_alignments()}
        if all(cid in on_disk for cid, _ in clips):
            aligns = [on_disk[cid] for cid, _ in clips]
            report = _align_report(
                aligns,
                clips,
                set(),
                [],
                {a.clip_id: a for a in aligns if a.source == DECLARED},
            )
            return {**report, "cached": True}
    declared_before = {a.clip_id for a in fp.load_alignments() if a.source == DECLARED}
    to_measure = [(cid, p) for cid, p in clips if cid not in declared_before]
    measured = (
        _align(str(fp.song_path()), to_measure, song_duration=fp.song_duration())
        if to_measure
        else []
    )
    # The measurement took a while, so merge against what is on disk NOW (muvid#236): an
    # offset declared meanwhile wins over the one just measured, and a clip removed
    # meanwhile gets no record.
    with _alignments_merge(
        fp,
        song_hash=song_hash,
        song_changed_message=(
            "the song changed while the videos were being placed — run align again"
        ),
    ) as (previous, commit):
        declared = {a.clip_id: a for a in previous if a.source == DECLARED}
        present = fp.clip_paths()
        clips = [(cid, p) for cid, p in clips if cid in present]
        by_id = {a.clip_id: a for a in measured} | declared
        aligns = [by_id[cid] for cid, _ in clips if cid in by_id]
        commit(aligns)
        align_cache.record_run(fp.root, key)
    # Every clip has a record now, so "did not overlap" is a REPORTED PROPERTY of a clip
    # that is still there, not an inference from something missing. A clip is never removed
    # from the project or from the alignment artifact by anything but an explicit request.
    aligned_ids = {a.clip_id for a in aligns}
    # Declared when this run started (so not measured), forgotten before it saved.
    cleared_meanwhile = sorted(
        cid for cid, _ in clips if cid in declared_before and cid not in aligned_ids
    )
    return {
        **_align_report(aligns, clips, declared_before, cleared_meanwhile, declared),
        "cached": False,
    }


def _align_report(aligns, clips, declared_before, cleared_meanwhile, declared) -> dict:
    """The reply of :func:`align`, from the records it settled on (a fresh run or a hit)."""
    aligned_ids = {a.clip_id for a in aligns}
    return {
        "alignments": [a.to_dict() for a in aligns],
        "low_confidence": [
            {"clip_id": a.clip_id, "confidence": round(a.confidence, 3)}
            for a in aligns
            if a.confidence < _MIN_CONFIDENCE
        ],
        # The list that has TEETH, kept separate from `low_confidence` because they
        # answer different questions: one is a number to look at, the other is what
        # the render will refuse (muvid#59).
        "unreliable": [
            {
                "clip_id": a.clip_id,
                "confidence": round(a.confidence, 3),
                "support": _round_opt(a.support),
                # The separator, and the one to read first: negative means the clip's
                # own evidence prefers a DIFFERENT offset, which is why it was refused.
                "margin": _round_opt(a.margin),
                "window_s": _round_opt(a.window_s),
                # the song fingerprint's verdict and why (muvid#251): "absent" refuses
                # an offset the vote vouched for, so it is the reason when the vote
                # above looks fine
                **_song_opinion_row(a),
            }
            for a in aligns
            if not a.reliable
        ],
        # REPORTED, never enforced. `support: null` means the estimator could not hold a
        # vote at all (a clip shorter than ~4.5 s): the offset rests on one measurement
        # and the verdict falls back to the confidence coefficient, which does not rank
        # correctness in this band — so a clip in here can be `reliable: true` AND WRONG
        # (muvid#91 owns that decision). Declared records are not in it: nobody voted.
        "no_consensus": [
            a.clip_id for a in aligns if a.support is None and a.source == MEASURED
        ],
        "confidence_metric": "onset-envelope correlation at the waveform's lag",
        "confidence_threshold": _MIN_CONFIDENCE,
        # the bars the song fingerprint was judged by (muvid#251)
        "song_thresholds": dict(SONG_THRESHOLDS),
        # Support must EXCEED this: at exactly this value every window had the offset on
        # its ballot and none found it unaided. A FLOOR on how much evidence reached it...
        "support_threshold": MIN_SUPPORT,
        "support_threshold_is_exclusive": True,
        # ...and the SEPARATOR, which does the work: negative margin = the evidence
        # prefers elsewhere (muvid#59: margin>0 passes 24/24 correct and 0/6 noise).
        "margin_threshold": MIN_MARGIN,
        "margin_threshold_is_exclusive": True,
        "offset_consensus": _offset_consensus(aligns),
        # Usable-for-an-edit, not present-in-the-project: these clips are still here.
        "no_overlap_with_song": [a.clip_id for a in aligns if not a.overlaps],
        # Should always be empty; non-empty is a bug upstream, not a verdict on footage.
        "unrecorded": [
            cid
            for cid, _ in clips
            if cid not in aligned_ids and cid not in cleared_meanwhile
        ],
        "kept_declared": sorted(declared),
        "cleared_meanwhile": cleared_meanwhile,
    }


def measure_spans(fp) -> dict:
    """Check, stretch by stretch, which parts of each placed video actually match the
    song where it is placed, and save what was found (muvid#16).

    ``align`` places a whole video at ONE offset. This listens to it window by window
    (slower: about one measurement per 10 s of video) and records, on each video's
    alignment, the stretches that match the song and at what offset each (``spans``) —
    for measured and hand-placed offsets alike. ``unverified`` then names, per video,
    the stretches of its placement no span confirms at its offset: the end of a take
    that stopped matching, a dropout, another take. Edges are accurate to about
    ``span_edge_accuracy_s`` (the analysis window), and a shorter stretch may not show.

    "Cut it for me" then PREFERS confirmed footage over a long unverified stretch
    (a measured, not declared, offset); nothing is refused on it, and scoring and
    rendering do not read it. Re-aligning or re-placing a video replaces its record,
    so measure again afterwards.
    """
    from muvid.footage.align import measure_spans as _measure

    if not fp.has_song():
        raise FootageError("no song set — call set_song first")
    song_hash = fp.song_hash()
    stills = {c["clip_id"] for c in fp.list_clips() if c.get("kind") == STILL_KIND}
    paths = fp.clip_paths()
    # photos have no sound to listen to (as in `align`), and a record whose file is
    # gone is kept as it is
    placed = {
        a.clip_id: a
        for a in fp.load_alignments()
        if a.clip_id in paths and a.clip_id not in stills
    }
    if not placed:
        raise FootageError("no video is placed yet — call align (or set_offset) first")
    spans, window_s = _measure(
        str(fp.song_path()),
        [(cid, paths[cid]) for cid in placed],
        song_duration=fp.song_duration(),
    )

    # Minutes may have passed: re-read, and attach spans only where the song and the
    # placement are still the ones measured — never write back a stale copy (an offset
    # set meanwhile would be reverted, an old song's offsets brought back; muvid#59)
    def same(a, b):
        return (a.clip_id, a.offset_s, a.source) == (b.clip_id, b.offset_s, b.source)

    # Spans are not a scoring input, so the fingerprint stays put and commit keeps scores.
    with _alignments_merge(
        fp,
        song_hash=song_hash,
        song_changed_message=(
            "the song changed while the videos were being checked — run "
            "measure_spans again"
        ),
    ) as (previous, commit):
        aligns = [
            replace(a, spans=spans[a.clip_id])
            if a.clip_id in placed and same(a, placed[a.clip_id])
            else a
            for a in previous
        ]
        commit(aligns)
    rows = []
    for a in aligns:
        gaps = unverified_stretches(a)
        if gaps:
            rows.append(
                {
                    "clip_id": a.clip_id,
                    "stretches": [[round(s, 3), round(e, 3)] for s, e in gaps],
                    "seconds": round(sum(e - s for s, e in gaps), 3),
                }
            )
    return {
        "spans": {
            a.clip_id: [s.to_dict() for s in a.spans]
            for a in aligns
            if a.spans is not None
        },
        "unverified": rows,
        "span_edge_accuracy_s": window_s,
    }


def set_offset(fp, *, clip_id: str, offset_s: float) -> dict:
    """Place one video on the song BY HAND: the song time at which the video's own
    first frame plays (negative = the video starts before the song does).

    Use it when ``align`` gets a clip wrong — on long, repetitive songs it can land a
    whole chorus away (muvid#59) — or when you already know the offset. The offset is
    recorded as ``source: "declared"`` and trusted for rendering (a person vouched for
    it); how much of the song the clip covers is computed from the two durations.
    ``align`` keeps it unless told otherwise. Changing an offset makes the footage
    scores stale, so they are dropped.
    """
    known = fp.list_clips()
    if clip_id not in {c["clip_id"] for c in known}:
        raise FootageError(_unknown_clip_message(clip_id, known))
    if not fp.has_song():
        raise FootageError("no song set — call set_song first")
    offset = float(offset_s)
    if not math.isfinite(offset):
        raise FootageError(
            f"offset_s must be a finite number of seconds, got {offset_s}"
        )
    song_hash = fp.song_hash()
    record = declared_alignment(
        clip_id,
        offset,
        clip_duration=_clip_duration(fp, clip_id),
        song_duration=fp.song_duration(),
    )
    with _alignments_merge(
        fp,
        song_hash=song_hash,
        song_changed_message="the song changed meanwhile — place the video again",
    ) as (previous, commit):
        known = fp.list_clips()  # again: the clip may have been removed meanwhile
        order = [c["clip_id"] for c in known]
        if clip_id not in order:
            raise FootageError(_unknown_clip_message(clip_id, known))
        by_id = {a.clip_id: a for a in previous} | {clip_id: record}
        stale = commit([by_id[cid] for cid in order if cid in by_id])
    return {"alignment": record.to_dict(), "scores_invalidated": stale}


def clear_offset(fp, *, clip_id: str) -> dict:
    """Forget where I placed this video: remove a hand-declared offset, so the next
    ``align`` measures the clip by its audio instead.

    Only a DECLARED offset can be forgotten (a measured one is replaced by aligning
    again); an unknown clip, or one with no declared offset, is refused. Until ``align``
    runs again the clip has no place on the song, and footage scores made with the old
    offset are dropped.
    """
    known = fp.list_clips()
    if clip_id not in {c["clip_id"] for c in known}:
        raise FootageError(_unknown_clip_message(clip_id, known))
    with _alignments_merge(fp) as (previous, commit):
        record = next((a for a in previous if a.clip_id == clip_id), None)
        if record is None or record.source != DECLARED:
            raise FootageError(
                f"clip {clip_id!r} has no offset placed by hand — nothing to forget"
            )
        stale = commit([a for a in previous if a.clip_id != clip_id])
    return {
        "cleared": clip_id,
        "offset_s": record.offset_s,
        "scores_invalidated": stale,
    }


def declared_alignment(
    clip_id: str, offset_s: float, *, clip_duration: float, song_duration: float
) -> FootageAlignment:
    """The alignment record of a DECLARED offset — coverage computed, nothing measured.

    ``confidence`` is 1.0 and ``reliable`` True because a person vouched for the offset;
    ``support``/``margin`` stay ``None`` because no vote was held. ``source`` says so.

    >>> a = declared_alignment("c1", -8.5, clip_duration=260.0, song_duration=249.6)
    >>> a.coverage, a.overlaps, a.source
    ((0.0, 249.6), True, 'declared')
    """
    lo = max(0.0, offset_s)
    hi = min(song_duration, offset_s + clip_duration)
    overlaps = hi - lo > _EPS
    return FootageAlignment(
        clip_id=clip_id,
        offset_s=offset_s,
        confidence=1.0,
        duration_s=clip_duration,
        coverage=(lo, hi) if overlaps else (lo, lo),
        overlaps=overlaps,
        support=None,
        reliable=True,
        source=DECLARED,
    )


def _offset_consensus(aligns) -> dict:
    """How well the clips AGREE on their offsets — evidence a per-clip score cannot give.

    Several devices recording one performance land at nearly the same offset, so a clip
    far from the cluster is the suspect one regardless of its confidence. Reported, never
    enforced: a signal for the caller, not another silent gate.
    """
    if len(aligns) < 2:
        return {"median_offset": None, "outliers": []}
    offsets = sorted(a.offset_s for a in aligns)
    median = offsets[len(offsets) // 2]
    return {
        "median_offset": round(median, 3),
        "outliers": [
            {
                "clip_id": a.clip_id,
                "offset_s": round(a.offset_s, 2),
                "from_median": round(abs(a.offset_s - median), 2),
            }
            for a in aligns
            if abs(a.offset_s - median) > OUTLIER_FROM_MEDIAN_S
        ],
    }


def timeline(fp) -> dict:
    """Which videos cover which spans of the song (overlaps shown), from the saved
    alignment — the map for choosing what to cut to. Run ``align`` first."""
    aligns = _aligned(fp)
    if not aligns:
        raise FootageError("no alignment yet — call align_footage first")
    song_dur = fp.song_duration()
    boundaries = sorted({0.0, song_dur} | {b for a in aligns for b in a.coverage})
    spans = []
    for lo, hi in zip(boundaries, boundaries[1:]):
        if hi - lo <= _EPS:
            continue
        mid = (lo + hi) / 2
        covering = [
            {"clip_id": a.clip_id, "confidence": round(a.confidence, 3)}
            for a in aligns
            if a.coverage[0] - 1e-6 <= mid < a.coverage[1] + 1e-6
        ]
        spans.append(
            {
                "song_start": round(lo, 2),
                "song_end": round(hi, 2),
                "covered_by": covering,
            }
        )
    return {
        "song_duration": round(song_dur, 2),
        "spans": spans,
        "uncovered": [s for s in spans if not s["covered_by"]],
    }


# =============================================================================
# the song's beat grid (muvid#18 item 5)
# =============================================================================

#: Where the song's beat grid is cached: beside the score tensor it feeds, under the
#: project's ``scores/`` dir, so it shares that dir's lifecycle. Keyed on ``song_hash``
#: on top of that, so a record is never served for a song it was not measured on.
_BEAT_GRID_CACHE_NAME = "beat_grid.json"
#: Rounded exactly as ``grid.save_scores`` rounds a scoring run's manifest.
_BEAT_TIME_DECIMALS = 4
_TEMPO_DECIMALS = 3
#: The ``source`` vocabulary of a ``beat_grid`` reply, cheapest first.
_BEAT_GRID_FROM_CACHE = "cache"
_BEAT_GRID_FROM_SCORES = "scores"
_BEAT_GRID_COMPUTED = "computed"


def beat_grid(fp, *, shape: bool = True) -> dict:
    """The song's beat grid — tempo and beat instants on the song timeline — without
    looking at the footage.

    Computed once on the song (never per clip — clips map to it through their offsets)
    and cached under the project keyed on the song's content hash, so the second call is
    a file read; a project that has been scored is served from that run instead.
    ``source`` says which (``computed`` | ``cache`` | ``scores``) — or ``declared``: a
    grid set by hand with ``set_beat_grid``, which is returned instead of any estimate
    and is never overwritten by one (estimators can be wrong on a song; a person who
    fitted it is not guessing).

    Needs the ``scoring`` extra (librosa); without it the refusal names the install.
    Needs a song; no alignment is required.

    Returns ``tempo_bpm``, ``beats`` (seconds, ascending), ``n_beats``,
    ``song_duration`` and ``source``, and for numbering bars: ``downbeats`` (the beats
    that start a bar), ``downbeats_source`` — ``measured`` (the estimator found them),
    ``derived`` (the beat phase carrying the most onset energy, ``beats_per_bar`` beats
    to a bar — muvid.montage's rule) or ``first_beat`` (no onset energy to vote with, so
    bars start on the first beat) — ``beats_per_bar`` and ``bar_of_beat`` (each beat's
    bar number, 1 for the first bar, 0 for a pickup before it).

    And the song's shape (muvid#316): ``sections`` (``[{label, start_s, end_s}]`` — intro,
    verse, chorus ... — from the song analysis), with ``sections_source`` ``measured``,
    ``none`` (the analysis found no section: "one section" can be said, not inferred from
    an empty list) or ``unavailable`` (the song could not be analysed here); and
    ``sections_basis`` says how they were derived (``energy`` — which bars are louder, so
    a 'chorus' is only the louder half — ``structure`` or ``supplied``; ``mixed`` for a
    joined song whose songs were read differently; ``None`` when unavailable), and a
    single whole-song section from the ``energy`` analysis is reported as ``none``
    (muvid#366; for a joined song, judged song by song); and
    ``carried`` (``[[start_s, end_s], ...]``), the spans where the grid the music cutter
    uses (a declared one included) has no measured beat and is carried on at the song's
    own pace. ``carried`` is read on the analysis's grid, which is the one the cutter
    uses; for a song the estimator finds almost no beat in, that grid is the analysis's
    own fallback, not the ``beats`` listed here.
    """
    if not fp.has_song():
        raise FootageError("no song set — call set_song first")
    song_hash = fp.song_hash()
    source, record = _beat_grid_record(fp, song_hash=song_hash)
    beats = list(record.get("beat_times") or [])
    from muvid.footage.beats import fitted_tempo

    reply = {
        # Fitted to the beats, not the estimator's own figure (which can be biased by
        # a couple of percent — see `fitted_tempo`); the estimator's when too few.
        "tempo_bpm": (record.get("tempo_bpm") if source == DECLARED else None)
        or fitted_tempo(beats)
        or record.get("tempo_bpm"),
        "beats": beats,
        "n_beats": len(beats),
        "song_duration": fp.song_duration(),
        "source": source,
    }
    reply.update(_bars(beats, record))
    if shape:
        reply.update(_song_shape(fp))
    return reply


def _song_shape(fp) -> dict:
    """``beat_grid``'s ``sections``, ``sections_source`` and ``carried`` (muvid#316).

    Both come from :func:`song_analysis` (cached per song, a declared grid swapped in
    for the estimate) — the very grid :func:`~muvid.footage.music_cut.extend_grid`
    carries, so ``carried`` is what the music cutter will actually carry (a test pins the
    two against each other). Not computed for the connector's pinned reply
    (``beat_grid(shape=False)``) nor for callers that only want the beats.
    """
    from muvid.footage.music_cut import analysis_carried_spans
    from muvid.visualize.ffmpeg import FfmpegError

    try:
        analysis = song_analysis(fp)
    # only what makes the song unreadable here (a file or probe). A missing optional package is not among them: the
    # analysis falls back to its numpy estimator rather than refusing, and anything else
    # is a regression that propagates.
    except (FfmpegError, OSError):
        return {
            "sections": [],
            "sections_source": "unavailable",
            "sections_basis": None,
            "carried": [],
        }
    sections = [
        {"label": x.label, "start_s": x.start, "end_s": x.end}
        for x in analysis.sections
    ]
    basis = analysis.section_source or None
    # The energy analysis always returns at least one section, so a flat song comes
    # back as ONE whole-song 'verse': that is the analysis not finding a shape, and it
    # is reported as such (muvid#366). A single SUPPLIED or structural section stands.
    # A joined song is judged song by song: two flat songs are not a shape (muvid#136).

    def shaped(n, source):
        return n > 1 or (n == 1 and source != "energy")

    parts = getattr(analysis, "parts", ())
    found = (
        any(shaped(p.n_sections, p.section_source or None) for p in parts)
        if parts
        else shaped(len(sections), basis)
    )
    return {
        "sections": sections,
        "sections_source": "measured" if found else "none",
        "sections_basis": basis,
        "carried": analysis_carried_spans(analysis, fp.song_duration()),
    }


#: Where a DECLARED beat grid lives: beside the manifest, NOT under ``scores/`` (whose
#: lifecycle is "dropped when the song or the offsets change"). It records the song it
#: was set for, and a record for another song is simply not served.
_DECLARED_BEAT_GRID_NAME = "beat_grid_declared.json"
#: Beats to a bar when the estimator does not say (4/4, as muvid.montage assumes).
BEATS_PER_BAR = 4
#: A tempo outside this is a typo, not a song (BPM).
MIN_TEMPO_BPM, MAX_TEMPO_BPM = 20.0, 400.0
MAX_BEATS_PER_BAR = 16
#: The most beats one declared grid may hold (a 4-hour song at the top tempo).
MAX_DECLARED_BEATS = 100_000
#: A declared beat may sit this far (seconds) past the song's end: probed durations
#: are rounded.
_SONG_END_SLACK_S = 1e-3
#: ``beat_grid``'s ``source`` for a grid a person set, and the key it is recorded under.
DECLARED = "declared"


def declared_beat_grid(fp) -> Optional[dict]:
    """The beat grid a person declared for THIS song, or ``None``.

    ``None`` when there is none, when it was set for another song, or when the file does
    not have the shape :func:`set_beat_grid` writes (it is on-disk state, so it is read
    defensively — an unreadable grid is an absent one, never a crash).
    """
    if not fp.has_song():
        return None
    try:
        record = json.loads((fp.root / _DECLARED_BEAT_GRID_NAME).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("song_hash") != fp.song_hash():
        return None
    beats, downs = record.get("beat_times"), record.get("downbeat_times")
    per_bar = record.get("beats_per_bar")
    if (
        not _numbers(beats, minimum=2)
        or not _numbers(downs, minimum=0)
        or isinstance(per_bar, bool)
        or not isinstance(per_bar, int)
        or not 1 <= per_bar <= MAX_BEATS_PER_BAR
    ):
        return None
    return record


def _numbers(value, *, minimum: int) -> bool:
    """A list of at least ``minimum`` finite non-bool numbers."""
    return (
        isinstance(value, list)
        and len(value) >= minimum
        and all(
            isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
            for x in value
        )
    )


def _finite(value, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FootageError(f"{name} must be a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise FootageError(f"{name} must be a finite number, got {value!r}")
    return number


def _whole(value, name: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise FootageError(f"{name} must be a whole number {lo}..{hi}, got {value!r}")
    return value


def _declared_beats(
    *, tempo_bpm, first_beat_s, beats, duration: float
) -> tuple[list[float], Optional[float]]:
    """``(beat times, declared tempo or None)`` from either spelling, validated.

    Rounded FIRST and checked after, so what is stored is what was checked (two beats
    a tenth of a millisecond apart must not become one).
    """
    if (tempo_bpm is None) == (beats is None):
        raise FootageError(
            "give either tempo_bpm (with first_beat_s) or beats, not both"
        )
    if tempo_bpm is not None:
        tempo = _finite(tempo_bpm, "tempo_bpm")
        first = _finite(0.0 if first_beat_s is None else first_beat_s, "first_beat_s")
        if not MIN_TEMPO_BPM <= tempo <= MAX_TEMPO_BPM:
            raise FootageError(
                f"tempo_bpm must be {MIN_TEMPO_BPM:g}..{MAX_TEMPO_BPM:g}, got {tempo}"
            )
        if not 0.0 <= first < duration:
            raise FootageError(
                f"first_beat_s must be inside the song (0..{duration:g} s), got {first}"
            )
        period = 60.0 / tempo
        count = int((duration - first) / period) + 1  # <= MAX_TEMPO_BPM * duration / 60
        grid = [first + k * period for k in range(count)]
        declared = tempo
    else:
        if first_beat_s is not None:
            raise FootageError(
                "first_beat_s goes with tempo_bpm; beats name their own times"
            )
        if not isinstance(beats, (list, tuple)):
            raise FootageError(
                f"beats must be a list of seconds, got {type(beats).__name__}"
            )
        if not 2 <= len(beats) <= MAX_DECLARED_BEATS:
            raise FootageError(
                f"beats needs 2..{MAX_DECLARED_BEATS} entries, got {len(beats)}"
            )
        grid = [_finite(b, "beats[]") for b in beats]
        declared = None
    grid = [round(t, _BEAT_TIME_DECIMALS) for t in grid]
    if len(grid) < 2 or len(grid) > MAX_DECLARED_BEATS:
        raise FootageError(
            f"that is {len(grid)} beats; a grid needs 2..{MAX_DECLARED_BEATS}"
        )
    if grid[0] < 0 or grid[-1] > duration + _SONG_END_SLACK_S:
        raise FootageError(f"beats must lie inside the song (0..{duration:g} s)")
    if any(b <= a for a, b in zip(grid, grid[1:])):
        raise FootageError("beats must be strictly ascending")
    return grid, declared


def set_beat_grid(
    fp,
    *,
    tempo_bpm: Optional[float] = None,
    first_beat_s: Optional[float] = None,
    beats: Optional[list[float]] = None,
    beats_per_bar: int = BEATS_PER_BAR,
    first_bar_beat: int = 0,
) -> dict:
    """Tell it where the beats are, when the automatic estimate is wrong for this song.

    Give EITHER ``tempo_bpm`` (with ``first_beat_s``, default 0: a steady grid, a beat every
    ``60 / tempo_bpm`` seconds to the end of the song) OR an explicit list of ``beats``
    (seconds, ascending) for a song that drifts. ``beats_per_bar`` (default 4) and
    ``first_bar_beat`` (which beat, counting from 0, starts the first bar — the beats before
    it are a pickup, bar 0) number the bars.

    It is recorded as ``source: "declared"`` and returned by ``beat_grid`` from then on;
    re-estimating never replaces it (``clear_beat_grid`` forgets it). The cut-to-the-music
    planner, ``explain_edit``, ``fit_to_beat``, the ``weighted`` strategy's beat snap and
    footage scoring use it: the beat-derived metrics scored before it are stale (the
    others stay current) until ``score`` runs again, which recomputes only them — and
    they are current again if the grid is cleared; ``scores_stale: true`` says so. A grid belongs to the
    song it was set for: with another song set it does not apply (and comes back if that
    song is set again). Returns the grid like ``beat_grid`` does (without the song's shape; read
    ``beat_grid`` again for it), plus ``changed``.
    """
    if not fp.has_song():
        raise FootageError("no song set — call set_song first")
    grid, declared_tempo = _declared_beats(
        tempo_bpm=tempo_bpm,
        first_beat_s=first_beat_s,
        beats=beats,
        duration=fp.song_duration(),
    )
    per_bar = _whole(beats_per_bar, "beats_per_bar", 1, MAX_BEATS_PER_BAR)
    first_bar = _whole(first_bar_beat, "first_bar_beat", 0, per_bar - 1)
    if first_bar >= len(grid):
        raise FootageError("first_bar_beat is past the last beat")
    record = {
        "song_hash": fp.song_hash(),
        "source": DECLARED,
        "tempo_bpm": declared_tempo,
        "beat_times": grid,
        "downbeat_times": grid[first_bar::per_bar],
        "beats_per_bar": per_bar,
        "first_bar_beat": first_bar,
    }
    before = declared_beat_grid(fp)
    changed = before is None or any(before.get(k) != v for k, v in record.items())
    if changed:
        _write_declared(fp, {**record, "declared_at": time.time()})
    return {**beat_grid(fp, shape=False), "changed": changed, **_stale_flag(fp)}


def _write_declared(fp, record: dict) -> None:
    """Atomic: a unique temp beside the target, then ``os.replace``."""
    import tempfile

    path = fp.root / _DECLARED_BEAT_GRID_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".beat_grid.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(record, f)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def clear_beat_grid(fp) -> dict:
    """Forget the beat grid I set, so the beat grid is estimated from the song again.

    Only a grid set by hand can be forgotten; with none set it is refused. (A grid set for
    another song is forgotten too: it is still on file.)
    """
    path = fp.root / _DECLARED_BEAT_GRID_NAME
    if not path.exists():
        raise FootageError("no beat grid was set by hand — nothing to forget")
    path.unlink(missing_ok=True)
    return {"cleared": True, **_stale_flag(fp)}


def _bars(beats: list, record: dict) -> dict:
    """The bar numbering of a grid: measured downbeats when there are any, else the
    onset-energy vote over the beat phases, else the first beat (said which)."""
    import bisect

    per_bar = int(record.get("beats_per_bar") or BEATS_PER_BAR)
    measured = list(record.get("downbeat_times") or [])
    if record.get("source") == DECLARED:
        downbeats, source = measured, DECLARED
    elif measured:
        downbeats, source = measured, "measured"
    else:
        from muvid.montage.analysis import downbeats_from_beats

        energy = list(record.get("onset_at_beats") or [])
        downbeats = list(downbeats_from_beats(beats, energy, per_bar))
        source = "derived" if energy else "first_beat"
    return {
        "downbeats": downbeats,
        "downbeats_source": source,
        "beats_per_bar": per_bar,
        "bar_of_beat": [bisect.bisect_right(downbeats, t + 1e-9) for t in beats],
    }


def _beat_grid_record(fp, *, song_hash: str) -> tuple[str, dict]:
    """``(source, record)`` from the cheapest source that can answer for THIS song."""
    from muvid.footage.scoring.grid import scores_dir

    cache_path = scores_dir(fp.root) / _BEAT_GRID_CACHE_NAME
    sources = (
        (DECLARED, lambda: declared_beat_grid(fp)),
        (_BEAT_GRID_FROM_CACHE, lambda: _read_beat_grid_cache(cache_path, song_hash)),
        (_BEAT_GRID_FROM_SCORES, lambda: _beat_grid_from_scores(fp, song_hash)),
        (
            _BEAT_GRID_COMPUTED,
            lambda: _compute_beat_grid(fp, cache_path=cache_path, song_hash=song_hash),
        ),
    )
    for source, load in sources:
        record = load()
        if record is not None:
            return source, record
    raise AssertionError("the computed source never declines")  # pragma: no cover


def _read_beat_grid_cache(path: Path, song_hash: str) -> Optional[dict]:
    """The cached record if it was measured on THIS song, else ``None`` (a miss)."""
    try:
        record = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("song_hash") != song_hash:
        return None
    return record


def _beat_grid_from_scores(fp, song_hash: str) -> Optional[dict]:
    """Lift the grid out of a scoring run's manifest when one exists for THIS song."""
    from muvid.footage.scoring.grid import load_manifest, recorded_fingerprint
    from muvid.footage.scoring.registry import BEATS

    manifest = load_manifest(fp.root)
    if not manifest or manifest.get("song_hash") != song_hash:
        return None
    if recorded_fingerprint(manifest, BEATS):
        # measured on a DECLARED grid (muvid#187): served as the estimate, it would bring
        # a forgotten declaration back under another name
        return None
    beats = manifest.get("beats")
    if not isinstance(beats, dict) or not isinstance(beats.get("beat_times"), list):
        return None
    return {
        "song_hash": song_hash,
        "tempo_bpm": manifest.get("tempo_bpm"),
        "beat_times": beats["beat_times"],
        "downbeat_times": beats.get("downbeat_times") or [],
    }


def _compute_beat_grid(fp, *, cache_path: Path, song_hash: str) -> dict:
    """Run ``mixing.audio.beat_grid`` on the song and cache the record.

    The ONLY exception translated is ``ImportError`` (a missing optional package);
    whatever else the estimator raises is a ``mixing`` regression and propagates.
    """
    try:
        from mixing.audio import beat_grid as estimate

        grid = estimate(str(fp.song_path()))
    except ImportError as e:
        raise FootageError(
            "the beat grid needs librosa, which the 'scoring' extra provides — "
            f"pip install 'muvid[scoring]' ({e})"
        ) from e
    tempo = float(grid.tempo_bpm)
    record = {
        "song_hash": song_hash,
        "tempo_bpm": round(tempo, _TEMPO_DECIMALS) if math.isfinite(tempo) else None,
        "beat_times": [round(float(t), _BEAT_TIME_DECIMALS) for t in grid.beat_times],
        "downbeat_times": [
            round(float(t), _BEAT_TIME_DECIMALS) for t in grid.downbeat_times
        ],
        # the onset energy AT each beat — what the downbeat vote reads (bar numbers)
        "onset_at_beats": _onset_at_beats(grid),
        "computed_at": time.time(),
    }
    _write_json_quietly(cache_path, record)
    return record


def _onset_at_beats(grid) -> list:
    """The estimator's onset envelope sampled at each beat (``[]`` when it has none)."""
    env = getattr(grid, "onset_env", None)
    hop = getattr(grid, "onset_hop_s", None)
    if env is None or not hop or not len(env):
        return []
    last = len(env) - 1
    return [
        round(float(env[min(last, max(0, round(float(t) / hop)))]), 4)
        for t in grid.beat_times
    ]


def _write_json_quietly(path: Path, record: dict) -> None:
    """tmp + ``os.replace``; a cache that cannot be written costs the NEXT call a
    recompute, nothing more — the reply is already correct."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(record, indent=2))
        os.replace(tmp, path)
    except OSError:
        pass


# =============================================================================
# scoring the footage (muvid#13)
# =============================================================================


def require_scorable(fp, *, metrics: Optional[list] = None) -> list:
    """The alignments a scoring run would use; refuses without a song or an alignment,
    or when ``metrics`` names one nobody registered."""
    if metrics:
        from muvid.footage.scoring.registry import default_metrics

        known = default_metrics(include_lipsync=True)
        unknown = sorted(set(metrics) - set(known))
        if unknown:
            raise FootageError(f"unknown metric(s) {unknown}; registered: {known}")
    if not fp.has_song():
        raise FootageError("no song set — call set_song first")
    aligns = fp.load_alignments()
    if not aligns:
        raise FootageError("no alignment — call align_footage first")
    return aligns


def run_scoring(
    fp,
    *,
    hop_s: float = DEFAULT_SCORE_HOP_S,
    metrics: Optional[list] = None,
    enable_lipsync: Optional[bool] = None,
    progress_cb=None,
    should_cancel=None,
) -> dict:
    """Score every aligned clip and persist the tensor (the engine behind :func:`score`,
    with the job hooks a background runner passes).

    With no ``metrics`` named and scores that are stale in only SOME metrics (a beat grid
    was declared or cleared, muvid#206), only those are recomputed and the current ones
    are kept; the reply's ``rescored`` lists them. Anything else re-scores in full."""
    from muvid.footage.scoring import score_project

    keep = _kept_scores(fp, hop_s=hop_s) if metrics is None else None
    out = score_project(
        fp,
        metrics=metrics,
        hop_s=hop_s,
        enable_lipsync=enable_lipsync,
        progress_cb=progress_cb,
        should_cancel=should_cancel,
        inputs={name: k.read for name, k in _keyed_inputs().items()},
        keep=keep,
    )
    return out


def _kept_scores(fp, *, hop_s: float):
    """The partial re-score worth doing, or ``None`` (score in full): the scores are
    stale in SOME metrics only, on the same grid step, and every aligned clip has
    tracks to keep (a clip skipped last time is scored in full, or it would get only
    the stale metrics)."""
    from muvid.footage.scoring.grid import (
        load_manifest,
        load_tensor,
        recorded_fingerprint,
        tracks_of,
    )
    from muvid.footage.scoring.orchestrator import KeptScores
    from muvid.footage.scoring.registry import INPUTS

    manifest = load_manifest(fp.root)
    stale = _stale_metrics(fp, manifest) if manifest else None
    if not stale or len(stale) >= len(manifest.get("metrics") or []):
        return None
    tensor = load_tensor(fp.root)
    if tensor is None or abs(tensor.hop_s - hop_s) > 1e-9:
        return None
    aligns = fp.load_alignments()
    if {a.clip_id for a in aligns} - set(tensor.clip_ids):
        return None
    current = [m for m in tensor.metrics if m not in set(stale)]
    return KeptScores(
        tracks=tracks_of(tensor, current, manifest.get("directions", {})),
        recompute=tuple(stale),
        # what the kept tracks were MEASURED under, from the manifest itself — never a
        # second read of the project, which an offset could move in between
        song_hash=manifest.get("song_hash", ""),
        align_fingerprint=manifest.get("align_fingerprint", ""),
        input_fingerprints={
            name: recorded_fingerprint(manifest, name) for name in INPUTS
        },
        # a re-score that decodes no frames keeps these rather than losing them (#259)
        shots=manifest.get("shot_boundaries") or {},
        shot_strategies=manifest.get("shot_strategies") or {},
        shots_truncated=manifest.get("shots_truncated") or {},
        sampled_to=manifest.get("sampled_to") or {},
    )


def _master_beats(fp):
    """THE beat grid scoring measures on (muvid#187), read once with its name: the
    estimator's analysis of the song, with a declared grid's beats, downbeats and tempo
    in place of the estimated ones.

    The onset envelope stays the estimator's, deliberately: it is a measurement of where
    the song has onsets, which a person declaring where the BEATS are does not correct. So
    ``motion_beat_bas`` (picture changes on the beats) follows the declared grid, and
    ``motion_onset_xcorr`` (picture energy against onset energy) does not depend on it."""
    from mixing.audio import beat_grid as estimate

    from muvid.footage.beats import fitted_tempo
    from muvid.footage.scoring.registry import MasterBeats

    bg = estimate(str(fp.song_path()))
    declared = declared_beat_grid(fp)
    if declared is None:
        return MasterBeats.estimated(bg)
    beats = declared["beat_times"]
    return MasterBeats(
        beat_times=beats,
        downbeat_times=declared["downbeat_times"],
        tempo_bpm=float(
            declared.get("tempo_bpm") or fitted_tempo(beats) or bg.tempo_bpm
        ),
        onset_env=bg.onset_env,
        onset_hop_s=bg.onset_hop_s,
        fingerprint=_beat_fingerprint(declared),
    )


def _beat_fingerprint(declared: Optional[dict]) -> str:
    """Names a declared grid's BEATS — the only part the beat metrics read, so renumbering
    the bars (``beats_per_bar``, ``first_bar_beat``) does not make scores stale; ``""``
    for none (the estimator's grid, which ``song_hash`` already keys)."""
    if declared is None:
        return ""
    import hashlib

    blob = json.dumps(declared["beat_times"]).encode()
    return hashlib.sha256(blob).hexdigest()[:16]


def _keyed_inputs() -> dict:
    """How this service provides every keyed master input scores are measured on
    (``registry.INPUTS``), by name (muvid#224): THE table both the scoring run (value and
    fingerprint, read together) and the staleness readers (the fingerprint alone) use,
    so the two cannot compute an input's key two ways. A new keyed input is a name in
    ``registry.INPUTS``, a ``Scorer.inputs`` declaration and a row here — and a test
    fails while the row is missing. Built per call so each row reads this module's
    functions at call time."""
    from muvid.footage.scoring.registry import BEATS, KeyedInput

    def beats(fp):
        master = _master_beats(fp)
        return master, master.fingerprint

    return {
        BEATS: KeyedInput(
            read=beats,
            fingerprint=lambda fp: _beat_fingerprint(declared_beat_grid(fp)),
        )
    }


def _input_fingerprints(fp) -> dict:
    """The CURRENT fingerprint of every keyed input, by name (muvid#213, #224)."""
    return {name: k.fingerprint(fp) for name, k in _keyed_inputs().items()}


def _stale_metrics(fp, manifest: Optional[dict]) -> Optional[list]:
    """THE staleness question every reader of the score tensor asks: which persisted
    metrics no longer match the song, the alignments and the keyed inputs they were
    measured on (:func:`muvid.footage.scoring.grid.stale_metrics`). ``None``: no scores."""
    from muvid.footage.scoring.grid import align_fingerprint, stale_metrics

    return stale_metrics(
        manifest,
        song_hash=fp.song_hash() if fp.has_song() else "",
        align_fingerprint=align_fingerprint(fp.load_alignments()),
        input_fingerprints=_input_fingerprints(fp),
    )


def _usable_tensor(fp, manifest):
    """``(tensor, stale metrics)``: the persisted tensor with its stale metrics read as
    not measured, or ``(None, stale)`` when none is current (or there are no scores)."""
    from muvid.footage.scoring.grid import load_tensor, mask_metrics

    stale = _stale_metrics(fp, manifest)
    if stale is None:  # no scores, or none current and nothing measured to name
        return None, None
    if stale and len(stale) >= len(manifest.get("metrics") or []):
        return None, stale
    tensor = load_tensor(fp.root)
    if tensor is None:
        return None, stale
    return mask_metrics(tensor, stale), stale


def _current_tensor(fp):
    """The score tensor with stale metrics masked (never served as measured), or
    ``None`` when no metric is current."""
    from muvid.footage.scoring.grid import load_manifest

    return _usable_tensor(fp, load_manifest(fp.root))[0]


def _stale_flag(fp) -> dict:
    """``{"scores_stale": True}`` when the change just made left the scores stale, else
    ``{}`` (omit-when-absent: a reply with no scores to speak of is unchanged)."""
    return {"scores_stale": True} if _scores_stale(fp) else {}


def _scores_stale(fp) -> bool:
    """Scores exist and some metric no longer matches the project — ``score`` must run
    again (it recomputes only those)."""
    from muvid.footage.scoring.grid import load_manifest

    manifest = load_manifest(fp.root)
    if manifest is None:
        return False
    stale = _stale_metrics(fp, manifest)
    return stale is None or bool(stale)


def score(
    fp,
    *,
    hop_s: float = DEFAULT_SCORE_HOP_S,
    metrics: Optional[list[str]] = None,
    should_cancel=None,
) -> dict:
    """Look at the footage: score every placed video, on the song's own timeline —
    picture quality and how its movement sits on the beat — and save the curves.

    Slow (it decodes every clip), so hosts run it in the background. Needs a song and an
    alignment. Every core metric is computed; weighting happens later, when cutting, so
    re-weighting never re-scores. The lip-sync tier is off unless the operator enabled
    it. Returns what was scored and what was skipped (and why).
    """
    require_scorable(fp, metrics=metrics)
    out = run_scoring(fp, hop_s=hop_s, metrics=metrics, should_cancel=should_cancel)
    if out.get("status") == "cancelled":  # score_project polls between clips/stages
        raise FootageCancelled(f"scoring stopped at {out.get('stage')}")
    return out


def scores(
    fp,
    *,
    clip_id: str = "",
    metrics: Optional[list[str]] = None,
    max_points: int = MAX_WIRE_POINTS,
    weights: Optional[dict[str, float]] = None,
    preset: str = "",
    raw: bool = False,
) -> dict:
    """The saved footage curves — for the lanes under each video, and for inspection.

    - no ``clip_id`` → a SUMMARY (metrics, per-clip coverage, beats, tempo, the decimated
      ``selection_margin`` — ``null`` where fewer than two covering videos were
      measured — grid geometry) — bounded, safe as the default;
    - ``clip_id`` → that clip's curves (values as ``null``-masked arrays, decimated to
      ``max_points`` per metric) and its ``composite`` lane: the weighted blend the
      ``weighted`` strategy ranks by, ``null`` where no metric could be measured.

    ``weights`` / ``preset`` choose the weighting the composite and the
    ``selection_margin`` are computed under — pass the ones you will cut with, so the
    margin you read is the one the edit will see (default: the strategy's defaults);
    the reply's ``weights`` says which applied. ``raw`` also returns each metric's
    un-normalised values (``null`` where not measured), so a tooltip can show the real
    number beside its score.
    """
    manifest, tensor, stale = _current_scores(fp)
    grid = {
        "t0": manifest["t0"],
        "hop_s": manifest["hop_s"],
        "n": manifest["n"],
        "song_duration": round(manifest["n"] * manifest["hop_s"], 3),
    }
    applied = _applied_weights(preset, weights)
    if not clip_id:
        out = _scores_summary(fp, tensor, manifest, grid, max_points, applied)
    else:
        out = _clip_scores(
            fp, tensor, manifest, grid, clip_id, metrics, max_points, applied, raw
        )
    # omit-when-absent: a stale metric is served as not measured, and named here
    return {**out, **({"stale_metrics": stale} if stale else {})}


def _current_scores(fp):
    """``(manifest, tensor, stale metrics)`` of the scores still current — the stale
    metrics masked — or a refusal naming the next step."""
    from muvid.footage.scoring.grid import load_manifest

    manifest = load_manifest(fp.root)
    if manifest is None:
        raise FootageError("no scores yet — call score_footage first")
    tensor, stale = _usable_tensor(fp, manifest)
    if tensor is None and (stale is None or stale):
        raise FootageError(
            "scores are stale (the song, an alignment or the beat grid changed) — "
            "re-run score_footage"
        )
    if tensor is None:
        raise FootageError("scores are present but unreadable — re-run score_footage")
    return manifest, tensor, stale


def _applied_weights(preset: str, weights: Optional[dict]) -> dict:
    """The weights a composite is computed under: a ``preset`` and/or explicit ones."""
    from muvid.footage.select_score import resolve_config

    try:
        applied = {
            m: float(w)
            for m, w in resolve_config(
                preset=preset or None, weights=weights
            ).weights.items()
        }
        if not all(math.isfinite(w) for w in applied.values()):
            raise ValueError("weights must be finite numbers")
    except (TypeError, ValueError) as e:
        raise FootageError(f"bad weights/preset: {e}") from e
    return applied


class CandidateSpan(TypedDict):
    """One candidate stretch for :func:`score_candidates`: a video and a song span."""

    clip_id: str
    song_start: float
    song_end: float


def score_candidates(
    fp,
    *,
    candidates: list[CandidateSpan],
    weights: Optional[dict[str, float]] = None,
    preset: str = "",
) -> dict:
    """How well each candidate stretch of a video scores — to choose between takes.

    ``candidates`` are ``{clip_id, song_start, song_end}`` spans on the song timeline
    (seconds), up to as many as an edit may have cuts. Each answer repeats its own span
    (match by span, never by position) with ``composite`` — the mean of the weighted
    blend of the scores over the frames where a weighted metric was measured, ``null``
    when none was — ``measured`` (the fraction of the span's frames that were), and
    ``metrics``, each metric's mean normalised score over its measured frames (``null``
    where it was never measured). Nothing measured is not a low score, so read
    ``composite`` with ``measured``.

    ``reward`` is what the ``weighted`` strategy itself would earn for the span (its own
    arithmetic — an unmeasured frame counts 0, a clip no alignment vouches for is
    demoted, so is a long stretch its measured spans do not confirm (muvid#16), a span
    past the longest shot is penalised), so ranking by it ranks takes
    as the selector does; it is ``null`` where the selector could never choose the span
    (the clip does not cover all of it, the span holds no grid frame, or no weighted
    metric is in the scores). ``reliable`` says whether the clip's alignment is vouched
    for and ``coverage`` how much of the span its placement covers; both are ``null``
    for a video with no place on the song (one cut to the music). The selector's
    ``config=`` overrides are not taken here; ``weights`` / ``preset`` are.

    ``weights`` / ``preset`` as for ``scores``; the reply's ``weights`` says which
    applied. Needs current scores (``score`` first). A span off the song, or a video the
    scores do not hold, is refused.
    """
    import numpy as np

    from muvid.footage.edl import MAX_EDL_ENTRIES
    from muvid.footage.select_score import composite_lane, resolve_config, span_rewards

    if not isinstance(candidates, list) or not candidates:
        raise FootageError("candidates must be a non-empty list of spans")
    if len(candidates) > MAX_EDL_ENTRIES:
        raise FootageError(
            f"at most {MAX_EDL_ENTRIES} candidates per call, got {len(candidates)}"
        )
    _manifest, tensor, stale = _current_scores(fp)
    applied = _applied_weights(preset, weights)
    config = resolve_config(preset=preset or None, weights=weights)
    placed = {a.clip_id: a for a in _aligned(fp) if a.overlaps}
    song_end = tensor.t0 + tensor.n * tensor.hop_s
    spans = [_candidate(c, i, song_end=song_end) for i, c in enumerate(candidates)]
    rewards = span_rewards(tensor, list(placed.values()), spans, config=config)
    lanes: dict[str, "np.ndarray"] = {}
    out = []
    for i, (cid, start, end) in enumerate(spans):
        if cid not in tensor.clip_ids:
            raise FootageError(
                f"candidate {i}: the scores hold no video {cid!r} — "
                "scores lists the ones they hold"
            )
        lo, hi = _span_frames(tensor, start, end)
        if cid not in lanes:
            lanes[cid] = composite_lane(tensor, applied, cid)
        lane = lanes[cid][lo:hi]
        ci = tensor.clip_index(cid)
        S, M = tensor.S[ci, lo:hi], tensor.M[ci, lo:hi]
        measured = ~np.isnan(lane)
        out.append(
            {
                "clip_id": cid,
                "song_start": start,
                "song_end": end,
                "composite": round(float(lane[measured].mean()), 4)
                if measured.any()
                else None,
                "measured": round(float(measured.mean()), 4),
                "metrics": {
                    m: (
                        round(float(S[M[:, mi], mi].mean()), 4)
                        if M[:, mi].any()
                        else None
                    )
                    for mi, m in enumerate(tensor.metrics)
                },
                "reward": None if rewards[i] is None else round(rewards[i], 4),
                **_placement_fields(placed.get(cid), start, end),
            }
        )
    return {
        "candidates": out,
        "weights": applied,
        **({"stale_metrics": stale} if stale else {}),
    }


def _placement_fields(alignment, start, end) -> dict:
    """``reliable`` / ``coverage`` of one candidate (:func:`score_candidates`) — ``null``
    for a video with no place on the song."""
    if alignment is None:
        return {"reliable": None, "coverage": None}
    lo, hi = alignment.coverage
    inside = max(0.0, min(end, hi) - max(start, lo))
    return {
        "reliable": bool(alignment.reliable),
        "coverage": round(inside / (end - start), 4),
    }


def _span_frames(tensor, start: float, end: float) -> "tuple[int, int]":
    """``[lo, hi)``: the grid frames whose instant falls in ``[start, end)`` (the
    selector's own ``_kappa``), or — for a span shorter than a hop that holds no frame
    instant — the one frame it sits on.

    >>> from types import SimpleNamespace
    >>> grid = SimpleNamespace(t0=0.0, hop_s=0.1, n=300)
    >>> _span_frames(grid, 20.0, 25.0), _span_frames(grid, 20.01, 20.06)
    ((200, 250), (200, 201))
    """
    from muvid.footage.select_score import _kappa

    lo = _kappa(start, tensor.hop_s, tensor.n, tensor.t0)
    hi = _kappa(end, tensor.hop_s, tensor.n, tensor.t0)
    if hi > lo:
        return lo, hi
    at = min(
        tensor.n - 1, max(0, math.floor((start - tensor.t0) / tensor.hop_s + 1e-9))
    )
    return at, at + 1


def list_candidates(
    fp,
    *,
    stride_s: Optional[float] = None,
    limit: int = 50,
    weights: Optional[dict[str, float]] = None,
    preset: str = "",
) -> dict:
    """The stretches the ``weighted`` cut could choose, best first (muvid#18 item 3).

    Each candidate is a video held over a stretch of the song, with a stable ``id``
    (``clip@start-end``), its span (``clip_id``, ``song_start``, ``song_end``) and the
    ``reward`` the cut would earn for it: the same numbers :func:`score_candidates`
    returns for that span. The cut points are the beats, or, with ``stride_s``, a regular
    grid of that many seconds (never finer than the scores' own step). ``limit`` keeps the
    best that many (at most as many as an edit may have cuts). Needs current scores
    (``score`` first) and placed videos. ``total`` says how many there were before
    ``limit``.
    """
    from muvid.footage.edl import MAX_EDL_ENTRIES
    from muvid.footage.select_score import candidates_from

    if not isinstance(limit, int) or isinstance(limit, bool) or not 0 < limit:
        raise FootageError(f"limit must be a positive whole number: {limit!r}")
    if stride_s is not None and not (
        isinstance(stride_s, (int, float)) and math.isfinite(stride_s) and stride_s > 0
    ):
        raise FootageError(f"stride_s must be above zero: {stride_s!r}")
    _current_scores(fp)  # refuse with the next step when scores are absent or stale
    context = _selection_context(fp, "weighted", preset, weights, None)
    placed = [a for a in _aligned(fp) if a.overlaps]
    found = candidates_from(placed, context, stride_s=stride_s)
    return {
        "total": len(found),
        "candidates": [
            {
                "id": c.id,
                "clip_id": c.clip_id,
                "song_start": c.song_start,
                "song_end": c.song_end,
                "reward": round(c.reward, 4),
            }
            for c in found[: min(limit, MAX_EDL_ENTRIES)]
        ],
    }


def _candidate(c, i: int, *, song_end: float) -> "tuple[str, float, float]":
    """``(clip_id, song_start, song_end)`` of candidate ``i``, checked, or a refusal."""
    if not isinstance(c, dict):
        raise FootageError(f"candidate {i} must be {{clip_id, song_start, song_end}}")
    cid = _normalised_id(c.get("clip_id"), label=f"candidate {i} clip_id")
    start = _finite(c.get("song_start"), f"candidate {i} song_start")
    end = _finite(c.get("song_end"), f"candidate {i} song_end")
    if not 0.0 <= start < end <= song_end + _SONG_END_SLACK_S:
        raise FootageError(
            f"candidate {i} must satisfy 0 <= song_start < song_end <= the song's "
            f"{song_end:g} s, got [{start:g}, {end:g}]"
        )
    return cid, start, end


def _scores_summary(fp, tensor, manifest, grid, max_points, weights) -> dict:
    from muvid.footage.scoring.grid import recorded_fingerprint
    from muvid.footage.scoring.registry import BEATS, metric_words
    from muvid.footage.select_score import selection_margin

    margin = selection_margin(fp.load_alignments(), tensor, weights=weights)
    beats = manifest.get("beats", {}).get("beat_times", [])
    sampled_to = manifest.get("sampled_to") or {}
    warnings = [
        f"clip {cid!r} was read only up to {end:g} s of its own time (the frame cap): its "
        "frame-based scores end there, so nothing is known about it past that point"
        for cid, end in sampled_to.items()
        if cid in tensor.clip_ids
    ]
    return {
        "project_id": fp.project_id,
        "metrics": tensor.metrics,
        # each metric in plain words, where its scorer gives them (muvid#291)
        "metric_words": {
            m: w for m, w in metric_words().items() if m in tensor.metrics
        },
        "clips": [
            {
                "clip_id": cid,
                "coverage": round(
                    float(tensor.M[tensor.clip_index(cid)].any(axis=1).mean()), 4
                ),
                # omit-when-absent: the clip's own time its frame pass stopped at (#326)
                **({"sampled_to": sampled_to[cid]} if cid in sampled_to else {}),
            }
            for cid in tensor.clip_ids
        ],
        **({"warnings": warnings} if warnings else {}),
        "metric_coverage": manifest.get("coverage", {}),
        "beats": {
            "count": len(beats),
            "times": _decimate_list(beats, max_points),
            # the grid the beat metrics were measured on (muvid#187)
            "source": DECLARED
            if recorded_fingerprint(manifest, BEATS)
            else "estimated",
        },
        "tempo_bpm": manifest.get("tempo_bpm"),
        "selection_margin": _decimate_values(margin, max_points, pool="min"),
        "weights": weights,
        "grid": grid,
        "lipsync_enabled": manifest.get("lipsync_enabled", False),
    }


def _clip_scores(
    fp, tensor, manifest, grid, clip_id, metrics, max_points, weights, raw
) -> dict:
    if clip_id not in tensor.clip_ids:
        raise FootageError(f"unknown clip {clip_id!r}; scored: {tensor.clip_ids}")
    ci = tensor.clip_index(clip_id)
    want = [m for m in tensor.metrics if not metrics or m in set(metrics)]
    out_metrics = {}
    for m in want:
        mi = tensor.metric_index(m)
        out_metrics[m] = {
            "values": _decimate_values(tensor.S[ci, :, mi], max_points),
            "mask": _decimate_bool(tensor.M[ci, :, mi], max_points),
            "direction": manifest.get("directions", {}).get(m, "higher_better"),
            "norm": manifest.get("norms", {}).get(m),
        }
        if raw:
            out_metrics[m]["raw"] = _decimate_values(tensor.raw[ci, :, mi], max_points)
    return {
        "clip_id": clip_id,
        "metrics": out_metrics,
        "composite": _composite_lane(fp, tensor, clip_id, weights, max_points),
        "weights": weights,
        "grid": grid,
    }


def _composite_lane(fp, tensor, clip_id, weights, max_points) -> dict:
    """The clip's weighted composite — what ``weighted`` ranks it by — as a lane
    (:func:`muvid.footage.select_score.composite_lane`): ``null`` where no weighted
    metric could be measured for the frame."""
    from muvid.footage.select_score import composite_lane

    if not any(a.clip_id == clip_id for a in fp.load_alignments()):
        return {"values": None, "reason": "clip has no placement"}
    if not any(float(weights.get(m, 0.0)) > 0 for m in tensor.metrics):
        return {"values": None, "reason": "no weighted metric is in the scores"}
    return {
        "values": _decimate_values(composite_lane(tensor, weights, clip_id), max_points)
    }


def _stride(n: int, max_points: int) -> int:
    return max(1, math.ceil(n / max(1, max_points)))


def _decimate_values(arr, max_points: int, *, pool: str = "stride") -> list:
    """Decimate a float array to ≤max_points; NaN → ``null`` (never a NaN JSON token)."""
    import numpy as np

    a = np.asarray(arr, dtype=float)
    s = _stride(len(a), max_points)
    if s == 1:
        picked = a
    elif pool == "min":  # preserve toss-up minima (selection_margin)
        picked = np.array(
            [
                np.nanmin(a[i : i + s]) if np.isfinite(a[i : i + s]).any() else np.nan
                for i in range(0, len(a), s)
            ]
        )
    else:
        picked = a[::s]
    return [None if not math.isfinite(x) else round(float(x), 4) for x in picked]


def _decimate_bool(arr, max_points: int) -> list:
    import numpy as np

    a = np.asarray(arr, dtype=bool)
    return [bool(x) for x in a[:: _stride(len(a), max_points)]]


def _decimate_list(xs, max_points: int) -> list:
    return [round(float(x), 4) for x in xs[:: _stride(len(xs), max_points)]]


# =============================================================================
# making an edit
# =============================================================================


def strategies(fp=None) -> dict:
    """The ways to cut on offer — the selection strategies ``propose_edit`` accepts
    (``weighted`` reads the footage scores; the rest use only the alignment), with
    ``titles``: each one's name in words, for a screen to label it with; and the
    ``presets`` (``{name: {title, description}}``, in order) that
    ``propose_edit(preset=…)`` and ``scores(preset=…)`` accept — a feel, so the cut and the scores a person reads
    rank the same way."""
    from muvid.footage.strategy import (
        DEFAULT_STRATEGY,
        list_parameterised_strategies,
        list_strategies,
        strategy_title,
    )

    slugs = list_strategies()
    return {
        "strategies": slugs,
        "default": DEFAULT_STRATEGY,
        "titles": {s: strategy_title(s) for s in slugs},
        # keys that take a parameter, as the form to write: {prefix: "prefix:<parameter>"}
        "parameterised": list_parameterised_strategies(),
        "presets": _preset_rows(),
    }


def _preset_rows() -> dict:
    """The named presets as ``{name: {title, description}}`` — the shape ``scores``'
    ``metric_words`` has — in their declared order. Imported lazily:
    :mod:`~muvid.footage.select_score` pulls numpy."""
    from muvid.footage.select_score import PRESET_WORDS, PRESETS

    return {name: dict(PRESET_WORDS.get(name, {})) for name in PRESETS}


#: Every optional :class:`~muvid.footage.edl.EdlEntry` field :func:`edl_json` carries,
#: and how to render it. **The list is the round trip.** ``_as_entry`` reads all of
#: these back by name, so a field missing from here is a direction the caller gave, the
#: renderer honoured, and the returned/persisted edit does not contain. Each row is
#: ``(field, render, absent)``, where ``absent`` is the value that means "omit this
#: key" — a column rather than a hardcoded ``None`` because ``look_time_varying``
#: (muvid#73) is a boolean whose absent value is ``False``.
EDL_OPTIONAL_FIELDS = (
    ("transition", lambda v: v.to_dict(), None),
    ("crop", lambda v: v.to_dict(), None),
    ("crop_end", lambda v: v.to_dict(), None),
    ("look", str, None),
    ("look_time_varying", bool, False),
    ("look_spec", dict, None),
    ("slip_s", float, 0.0),
    ("rate", float, 1.0),
    ("source_in", float, None),
    ("source_in_by_hand", bool, False),
    ("source_in_by_cutter", bool, False),
    ("sound_db", float, None),
    ("sound_lead_s", float, 0.0),
    ("sound_tail_s", float, 0.0),
    # why the weighted selection chose the clip (muvid#20 item 3); descriptive
    ("scores", dict, None),
    ("reason", str, ""),
    ("coverage_forced", bool, False),
    ("forced_margin", float, None),
)


def edl_json(e) -> dict:
    """One EDL entry as JSON — full precision (it must feed back verbatim), gaps as null.

    Optional fields are emitted ONLY when set (:data:`EDL_OPTIONAL_FIELDS`), which keeps
    every existing ``renders/*/meta.json`` byte-identical and the render -> edit ->
    re-render round trip (muvid#21 item 3) exact.
    """
    out = {
        "song_start": e.song_start,
        "song_end": e.song_end,
        "clip_id": e.clip_id or None,
    }
    for field_name, render_value, absent in EDL_OPTIONAL_FIELDS:
        v = getattr(e, field_name, absent)
        if v != absent:
            out[field_name] = render_value(v)
    return out


def _round_opt(x: Optional[float]) -> Optional[float]:
    """``None`` stays ``None`` over the wire — "not measured" is not "measured zero"."""
    return None if x is None else round(float(x), 3)


def coverage_report(
    entries, aligns, song_dur: float, *, roles, excluded=(), span=None
) -> dict:
    """What the song's timeline looks like under ``entries`` — covered, weak, MISSING.

    Pass only FOOTAGE entries: a gap renders fill, and filled is not covered. Uncovered
    audio is named with explicit start/end times; a span whose only footage is weakly
    aligned is listed with the numbers that make it weak; ``excluded`` (muvid#88) names
    spans the auto path gave up because only an unvouched clip covered them.
    ``span`` (a trimmed edit's ``(start, end)``) bounds what counts as uncovered.
    ``weak_segments`` is trust alone: every synced cut whose clip the aligner does not
    vouch for, whether or not another clip could have covered it. ``only_weak_footage``
    (muvid#20 clause b) is the narrower list that DOES check: the stretches a synced
    cut shows footage whose sync nobody can vouch for there (unvouched, or not confirmed
    by its spans) because no other synced clip — ``roles`` is :func:`footage_roles`,
    required so no caller forgets which clips are cut to the music — covers them in
    trustworthy sync; with why, and the number that failed.
    """
    from muvid.footage.edl import only_weak_footage

    by_id = {a.clip_id: a for a in aligns}
    lo_bound, hi_bound = span if span is not None else (0.0, song_dur)
    covered = sorted((e.song_start, e.song_end) for e in entries)
    gaps, cursor = [], float(lo_bound)
    for lo, hi in covered:
        if lo - cursor > _EPS:
            gaps.append({"song_start": round(cursor, 2), "song_end": round(lo, 2)})
        cursor = max(cursor, hi)
    if hi_bound - cursor > _EPS:
        gaps.append({"song_start": round(cursor, 2), "song_end": round(hi_bound, 2)})
    # `reliable`, not a bare confidence comparison: the verdict is the aligner's, so this
    # report says exactly what validate_edl will refuse.
    weak = [
        {
            "song_start": round(e.song_start, 2),
            "song_end": round(e.song_end, 2),
            "clip_id": e.clip_id,
            "confidence": round(by_id[e.clip_id].confidence, 3),
            "support": _round_opt(by_id[e.clip_id].support),
            "margin": _round_opt(by_id[e.clip_id].margin),
        }
        for e in entries
        # a free cut claims no sync, so its clip's placement cannot make it weak
        if e.clip_id in by_id and not by_id[e.clip_id].reliable and not e.is_free
    ]
    synced = [a for a in aligns if roles.get(a.clip_id) == SYNCED]
    only_weak = [
        {"clip_id": e.clip_id, **w.to_dict()}
        for e in entries
        if e.clip_id in by_id
        for w in only_weak_footage(e, by_id[e.clip_id], synced)
    ]
    covered_s = sum(hi - lo for lo, hi in covered)
    length = hi_bound - lo_bound
    report = {
        "song_duration": round(song_dur, 2),
        "covered_seconds": round(covered_s, 2),
        "coverage_fraction": round(covered_s / length, 4) if length else 0.0,
        "uncovered": gaps,
        "weak_segments": weak,
        "only_weak_footage": only_weak,
        "excluded": [x.to_dict() for x in excluded],
        "confidence_threshold": _MIN_CONFIDENCE,
    }
    if span is not None:
        report["span"] = [lo_bound, hi_bound]
    return report


def exclusion_note(x) -> str:
    """One ``warnings`` line per span the auto path set aside (muvid#88)."""
    from muvid.footage.edl import UNVOUCHED_SELECTION

    why = (
        "a clip the aligner vouches for covers that span, but the selection did not use "
        "it — try another strategy or selection config"
        if x.reason == UNVOUCHED_SELECTION
        else "no clip the aligner vouches for covers that span — re-align or re-shoot"
    )
    numbers = f"confidence {x.confidence:.3f}"
    if x.support is not None:
        numbers += f", support {x.support:.2f}"
    if x.margin is not None:
        numbers += f", margin {x.margin:+.2f}"
    return (
        f"set aside {x.song_end - x.song_start:.1f} s of clip {x.clip_id!r} at "
        f"{x.song_start:.1f}-{x.song_end:.1f} s ({numbers}): {why}. It renders as a gap."
    )


def _unverified_notes(entries, aligns) -> list[str]:
    """One ``warnings`` line per cut that shows a clip's unverified stretch (muvid#241) —
    footage its measured spans say does not match the song there
    (:func:`~muvid.footage.edl.unverified_in_cut`). Selection prefers away from such a
    stretch (muvid#16), so on the auto path one that survives had no better cover; on a
    caller's own edit it is what they chose. Either way this line is the only signal.
    A declared offset is never flagged: a person placed it."""
    from muvid.footage.edl import unverified_in_cut

    by_id = {a.clip_id: a for a in aligns}
    return [
        f"uses {hi - lo:.1f} s of clip {e.clip_id!r} at {lo:.1f}-{hi:.1f} s that its "
        "measured spans do not confirm matches the song there. Watch that stretch; if "
        "it is out of sync, place the clip by hand or cut that stretch out."
        for e in entries
        if e.clip_id in by_id
        for lo, hi in unverified_in_cut(e, by_id[e.clip_id])
    ]


def _auto_edl(aligns, song_dur: float, *, strategy, context, recover: bool):
    """The auto path, in one place: select -> set aside -> gap-fill (muvid#88).

    Both paths that build an edit from a strategy go through this, so ``propose_edit``
    cannot propose an edit :func:`assemble` would not produce. ``recover=False`` (the
    caller passed ``allow_unreliable``) skips the exclusion entirely. Returns
    ``(entries, excluded)``; ``validate_edl`` stays the ONE gate.
    """
    from muvid.footage.edl import exclude_unvouched, fill_gaps
    from muvid.footage.strategy import select_edl

    selected = select_edl(strategy, aligns, song_dur, context=context)
    excluded = []
    if recover:
        selected, excluded = exclude_unvouched(selected, aligns)
    return fill_gaps(selected, song_dur), excluded


def _require_song_and_alignment(fp) -> list:
    """The song is set and there is footage; returns a placement for EVERY clip
    (:func:`_placements`) — an edit may cut a clip to the music without its ever having
    been placed on the song."""
    if not fp.has_song():
        raise FootageError("no song set — call set_song first")
    if not fp.list_clips():
        raise FootageError("no footage added — call add_clip first")
    return _placements(fp)


def _checked_channels(channels) -> Optional[dict[str, float]]:
    """``channels`` as ``{name: weight}`` of known channels with weights >= 0 (zeros
    dropped), or ``None`` when none is on; a bad name or weight is refused (muvid#132)."""
    from muvid.footage.music_cut import ALL_CHANNELS

    if not channels:
        return None
    if not isinstance(channels, dict):
        raise FootageError('channels must be an object like {"subject": 1.0}')
    bad = sorted(set(channels) - set(ALL_CHANNELS))
    if bad:
        raise FootageError(
            f"unknown channel(s) {bad}; channels are {list(ALL_CHANNELS)}"
        )
    out = {}
    for name, w in channels.items():
        if isinstance(w, bool) or not isinstance(w, (int, float)) or not w >= 0:
            raise FootageError(f"channel {name!r} needs a weight >= 0, got {w!r}")
        if w:
            out[name] = float(w)
    if "variety" in out:
        from muvid.footage.beats import variety_embedder_missing

        missing = variety_embedder_missing()
        if missing:
            raise FootageError(missing)
    return out or None


def _auto_edit(
    fp,
    placements,
    song_dur,
    *,
    strategy,
    context,
    recover,
    pace="",
    style="auto",
    canvas=None,
    order="",
    cut_on="",
    channels=None,
    shots: bool = False,
):
    """The auto path, synced half then music half: the strategy cuts the clips that
    carry the song (:func:`_role_of`); every span it leaves empty is cut to the music
    from the rest and the photos (:func:`_music_fill`). ``(entries, excluded, music)``
    where ``music`` is the music-cut report (``None`` when nothing was cut to it)."""
    roles = footage_roles(fp)
    unheard = [cid for cid, r in roles.items() if r == UNHEARD]
    if unheard:
        raise FootageError(
            f"{len(unheard)} video(s) have not been listened to yet ({', '.join(unheard)}) — "
            "run align first: listening is how a video with the song in it gets synced "
            "and one without it gets cut to the music. Or say which it is with "
            "set_has_song."
        )
    synced = [a for a in placements if roles.get(a.clip_id) == SYNCED]
    # A score-driven strategy is asked even with nothing to sync, so a missing scoring
    # run is still reported as one rather than quietly bypassed.
    if synced or context is not None:
        entries, excluded = _auto_edl(
            synced, song_dur, strategy=strategy, context=context, recover=recover
        )
    else:
        entries, excluded = [], []
    free = _free_sources(fp, placements)
    if free and recover:
        # `exclude_unvouched` keeps an unvouched cut rather than empty the edit, so the
        # refusal stays alive when nothing else could fill it. Here something can: set
        # those spans aside too, and let the music fill them.
        entries, more = _set_aside_unvouched(entries, synced)
        excluded = list(excluded) + more
    try:
        entries, music = _music_fill(
            fp,
            entries,
            free,
            song_dur,
            pace=pace,
            style=style,
            canvas=canvas,
            order=order,
            cut_on=cut_on,
            channels=channels,
            shots=shots,
        )
    except (ImportError, OSError) as e:
        # The music half needs the montage analysis (librosa, ffmpeg). Without it the
        # synced half still stands; the spans it leaves stay gaps, and the reply says why.
        from muvid.footage.edl import fill_gaps

        entries = fill_gaps(entries, song_dur) if entries else []
        music = {"error": f"could not cut to the music: {e}", "n_cuts": 0}
    if not entries:
        raise FootageError(
            "nothing to cut: no video has a confident place on the song, and there are "
            "no other videos or photos to cut to the music"
        )
    return entries, excluded, music


def _check_span(fp, span) -> Optional[tuple[float, float]]:
    """``span`` as ``(start, end)`` inside the song, or ``None`` for the whole song.

    A span equal to the whole song is normalised to ``None``, so "the whole song" has
    one spelling on disk and follows the song if its length is ever re-probed. An end
    at most :data:`~muvid.footage.edl.SONG_END_TOLERANCE_S` past the song is its end,
    as for an edit's cuts: a span saved at the end of a song that re-measures a few
    ms shorter still renders (muvid#388).
    """
    from muvid.footage.edl import SONG_END_TOLERANCE_S

    if span is None:
        return None
    try:
        start, end = (float(x) for x in span)
    except (TypeError, ValueError) as e:
        raise FootageError(f"span must be [start_s, end_s], got {span!r}") from e
    song_dur = fp.song_duration()
    if not (0.0 - _EPS <= start < end <= song_dur + SONG_END_TOLERANCE_S) or (
        min(song_dur, end) - start <= _EPS
    ):
        raise FootageError(
            f"span [{start:g}, {end:g}] is not a stretch of the song [0, {song_dur:.3f}]"
        )
    start, end = max(0.0, start), min(song_dur, end)
    if start <= _EPS and song_dur - end <= _EPS:
        return None
    return start, end


def _span_of(record: dict) -> Optional[tuple[float, float]]:
    span = record.get("span")
    return (float(span[0]), float(span[1])) if span else None


def _windowed(entries, span) -> list:
    """What of a whole-song edit renders inside ``span``: its cuts clipped to the window
    and gap-filled across it. The edit itself is never changed by this — a span is a
    render-time WINDOW, so trimming to it loses nothing and widening it restores
    exactly what was there."""
    from muvid.footage.edl import fill_gaps

    if span is None:
        return list(entries)
    kept = _trim_to_span([e for e in entries if not e.is_gap], span)
    return fill_gaps(kept, span[1], start=span[0])


def _trim_to_span(entries, span) -> list:
    """Entries clipped to ``span``: whole entries outside it dropped, straddling ones
    cut at its boundaries (a pan re-derived where it was at the cut), and the blend of an
    entry that now opens the span dropped — nothing precedes it to blend from."""
    from muvid.footage.edl import with_start

    if span is None:
        return list(entries)
    start, end = span
    out = []
    for e in entries:
        if e.song_end <= start + _EPS or e.song_start >= end - _EPS:
            continue
        lo, hi = max(e.song_start, start), min(e.song_end, end)
        changes = {"song_end": hi}
        if e.crop_end is not None:
            changes.update(crop=_crop_at(e, lo), crop_end=_crop_at(e, hi))
        if lo <= start + _EPS:
            changes["transition"] = None
        # A window, never stored: the trimmed head keeps the cut's footage map even
        # where that needs a slip no stored cut may carry.
        out.append(replace(with_start(e, lo, bounded=False), **changes))
    return out


def _selection_context(fp, strat, preset, weights, config):
    """A ``SelectionContext`` from persisted scores, for the ``weighted`` strategy only.

    When scores are absent, or stale in every metric, the tensor is ``None`` and
    ``weighted_selection`` raises a clear "run scoring first". When only SOME metrics
    are stale (a beat grid changed, muvid#206) the tensor reads them as not measured,
    the cut runs on the rest, and ``stale_metrics`` makes the reply say so.
    """
    if strat != "weighted":
        return None
    from muvid.footage.scoring.grid import load_manifest
    from muvid.footage.select_score import SelectionContext, resolve_config

    manifest = load_manifest(fp.root) or {}
    beats = manifest.get("beats", {})
    # a stale metric reads as not measured (muvid#206): the composite renormalises over
    # the weight that IS available, so the current ones still cut
    tensor, stale = _usable_tensor(fp, manifest) if manifest else (None, [])
    cfg = resolve_config(preset=preset or None, weights=weights, config=config)
    beat_times, downbeat_times = (
        beats.get("beat_times", []),
        beats.get("downbeat_times", []),
    )
    declared = declared_beat_grid(fp)
    if declared is not None:  # a person's grid beats the estimator's (muvid#123)
        beat_times, downbeat_times = declared["beat_times"], declared["downbeat_times"]
    return SelectionContext(
        tensor=tensor,
        beat_times=beat_times,
        downbeat_times=downbeat_times,
        shot_boundaries=manifest.get("shot_boundaries"),
        config=cfg,
        # only what the cut WOULD have used: a stale metric weighing 0 changes nothing
        stale_metrics=tuple(m for m in stale or () if cfg.weights.get(m, 0) > 0)
        if tensor is not None
        else (),
    )


def assemble_refusal(entries, aligns, song_dur: float, canvas) -> Optional[dict]:
    """``None`` if rendering this edit would go ahead; the refusal if it would not —
    put to the GATE rather than re-implemented here."""
    from muvid.footage.edl import UnreliableAlignmentError, validate_edl

    try:
        validate_edl(entries, aligns, song_dur, canvas=canvas)
    except UnreliableAlignmentError as e:
        return {
            "error": "unreliable_alignment",
            "clip_ids": e.clip_ids,
            "message": str(e),
        }
    return None


def propose_edit(
    fp,
    *,
    strategy: str = "",
    preset: str = "",
    weights: Optional[dict[str, float]] = None,
    config: Optional[dict] = None,
    save: bool = True,
    name: str = "",
    span: Optional[tuple[float, float]] = None,
    pace: Literal["", "slow", "steady", "driving", "frantic"] = "",
    style: Literal["auto", "cuts", "fades"] = "auto",
    order: Literal["", "taken", "planner"] = "",
    cut_on: Literal["", "grid", "accents"] = "",
    channels: Optional[dict[str, float]] = None,
    shots: bool = False,
) -> dict:
    """Cut it for me: build an edit of the whole song — or of ``span`` (``[start_s,
    end_s]``, the part of the song the video covers) — from the placed videos, and (by
    default) save it as a named edit, without rendering anything.

    ``strategy`` picks how (see ``strategies``; default ``best_confidence``). Giving a
    ``preset`` ("energetic"/"contemplative"), per-metric ``weights`` or a ``config``
    (``lambda_switch``/``l_min_s``/``l_max_s``/``boundary_mode``) selects the
    score-driven ``weighted`` strategy, which needs ``score`` first.

    Returns the ``edl`` (spans the WHOLE song; spans no footage covers are explicit gap
    entries, ``clip_id: null``, rendered as black), the ``strategy`` used, a
    ``coverage`` report naming every uncovered span and every weakly-aligned segment,
    ``warnings``, and ``assemble_refusal`` (non-null when rendering it would be refused
    because no clip is trustworthy). With ``save`` it also returns the ``edit_id`` to
    change it (``set_cut`` …) and render it (``render``).

    **Footage that does not contain the song is cut to the music.** The strategy cuts
    only the videos that are recordings of the song (placed confidently by ``align``,
    or marked ``set_has_song yes``); every span they leave is filled from the other
    videos and the photos, cut on the song's beats and bars, each video shown at the
    stretch whose picture changes land on the beat (``music`` in the reply says how
    that went). With no recording of the song at all, the whole song is cut to the
    music — no ``align`` needed. ``pace`` (``slow``/``steady``/``driving``/``frantic``)
    sets how often those cuts come; ``style`` how the picture changes: ``cuts`` (hard,
    on the beat), ``fades`` (each starting on the beat), or ``auto`` (the song's
    choice — fades for a slow song). ``order`` is how the pictures follow one another:
    ``taken`` (the default) in the order they were taken, so a day reads as it happened
    — by the time their files say, upload order for any that say nothing (``music``
    reports which) — or ``planner``, the montage planner's reuse order, which ignores
    chronology and matches the videos' liveliness to the sections' loudness (lively
    pictures in the loud parts; ``music.affect`` says when it applied, muvid#134).
    ``cut_on`` is which beats those cuts land on: ``grid`` (the default, every n-th beat
    on the bar) or ``accents`` — the same number of cuts, each moved onto the most
    accented beat near it (a drum hit, a tabla phrase; muvid#275), for a song whose
    accents are what the picture should lock to.
    ``channels`` (muvid#132, default none) weighs more of what the picture does when a
    cut picks where in a video to start: ``{"subject": w, "camera": w, "faces": w,
    "variety": w}`` with weights >= 0 (``subject``: a person moving, the part of the
    change the camera's move does not explain; ``camera``: a pan or a whip arriving;
    ``faces``: prefer the stretches with a face on screen, found by OpenCV's frontal-face
    detector, which misses profiles and distant faces; ``variety``: prefer the stretch
    that shows least of what the cut before showed, by SigLIP image embeddings, which
    needs the ``variety`` extra and its weights cached, refused at the door when
    either is missing; SigLIP's image cosines sit close together, so its ``1 - cos``
    spreads less than a face share does and may want a higher weight); ``shots``
    (default false) holds
    every cut to its video's shot boundaries, so none crosses one (measured once per
    video, needs the ``scoring-shots`` extra; without it no cut is held, and ``music``
    reports no shot boundaries). Both act only on spans cut to the music.
    ``explain_edit`` says why
    each cut is where it is.
    """
    from muvid.footage.edl import validate_edl
    from muvid.footage.strategy import DEFAULT_STRATEGY

    aligns = _require_song_and_alignment(fp)
    song_dur = fp.song_duration()
    span = _check_span(fp, span)
    has_selection_config = bool(preset or weights or config)
    strat = strategy or ("weighted" if has_selection_config else DEFAULT_STRATEGY)
    if style not in STYLES:
        raise FootageError(f"style must be one of {sorted(STYLES)}, got {style!r}")
    from muvid.montage.spec import CUT_ONS

    if cut_on and cut_on not in CUT_ONS:
        raise FootageError(f"cut_on must be one of {sorted(CUT_ONS)}, got {cut_on!r}")
    from muvid.footage.music_cut import ORDERS

    if order and order not in ORDERS:
        raise FootageError(f"order must be one of {list(ORDERS)}, got {order!r}")
    channels = _checked_channels(channels)
    try:
        context = _selection_context(fp, strat, preset, weights, config)
        proposal, excluded, music = _auto_edit(
            fp,
            aligns,
            song_dur,
            strategy=strat,
            context=context,
            recover=True,
            pace=pace,
            style=style,
            order=order,
            cut_on=cut_on,
            channels=channels,
            shots=shots,
        )
        if span is not None:
            excluded = [
                x for x in excluded if x.song_end > span[0] and x.song_start < span[1]
            ]
        # This renders nothing; refusing here would deny the diagnosis the caller came
        # for — the refusal belongs where the encode does (muvid#59).
        entries = validate_edl(
            proposal, aligns, song_dur, canvas=fp.canvas(), allow_unreliable=True
        )
        # The edit is the whole song; the span is the window that renders.
        window = validate_edl(
            _windowed(entries, span),
            aligns,
            song_dur,
            canvas=fp.canvas(),
            allow_unreliable=True,
        )
    except (ValueError, KeyError) as e:
        raise FootageError(f"could not build a valid edit: {e}") from e
    roles = footage_roles(fp)
    out = {
        "strategy": strat,
        "music": music,
        "roles": roles,
        "edl": [edl_json(e) for e in entries],
        "assemble_refusal": assemble_refusal(window, aligns, song_dur, fp.canvas()),
        "coverage": coverage_report(
            [e for e in window if not e.is_gap],
            aligns,
            song_dur,
            excluded=excluded,
            span=span,
            roles=roles,
        ),
        "warnings": [exclusion_note(x) for x in excluded]
        + _unverified_notes(window, aligns),
    }
    from muvid.footage.explain import SONG_BY_SONG, STYLE_TEMPOS, STYLES_PICKED
    from muvid.footage.select_score import selection_notice

    notice = selection_notice(context)
    if notice:
        out["selection_report"] = notice
        out["warnings"].append(notice["message"])
    if span is not None:
        out["span"] = list(span)
    if save:
        selection = {"strategy": strat}
        if notice:
            selection.update({k: v for k, v in notice.items() if k != "message"})
        # pace, order and style act only where a span was actually cut to the music
        # (``_music_fill``); recorded for an edit made wholly of synced recordings, or
        # whose music half could not run (a report with ``n_cuts`` 0), they would
        # describe something that did nothing (muvid#314).
        cut_to_music = bool(music and music.get("n_cuts"))
        for key, value in (
            ("preset", preset),
            ("weights", weights),
            ("config", config),
            ("pace", pace if cut_to_music else ""),
            ("order", music.get("order", "") if cut_to_music else ""),
            ("style", style if cut_to_music and style != "auto" else ""),
            # what APPLIED (accents with no per-beat rank is the grid), as for order
            ("cut_on", music.get("cut_on", "") if cut_to_music and cut_on else ""),
            ("channels", channels if cut_to_music else None),
            ("shots", True if cut_to_music and shots else None),
            # each song of a joined song cut with its own style (explain says so)
            (SONG_BY_SONG, True if cut_to_music and music.get("sequence") else None),
        ):
            if value:
                selection[key] = value
        if cut_to_music:
            songs = (music.get("sequence") or {}).get("songs") or [music]
            tempos = [s.get("tempo_bpm") for s in songs]
            if all(tempos):
                selection[STYLE_TEMPOS] = tempos
                selection[STYLES_PICKED] = [s.get("style") for s in songs]
        how = f"cut automatically ({strat}{', ' + preset if preset else ''}"
        how += ", the rest cut to the music)" if cut_to_music else ")"
        record = _new_edit_record(
            fp, out["edl"], name=name or _default_edit_name(fp), how_made=how, span=span
        )
        record["selection"] = selection
        lock = getattr(fp, "edits_lock", None)
        if lock is None:
            fp.write_edit(record["edit_id"], record)
        else:
            with lock():
                fp.write_edit(record["edit_id"], record)
        out["edit_id"] = record["edit_id"]
        out["name"] = record["name"]
    return out


# -- named edits -------------------------------------------------------------


def _edits_locked(fn):
    """Run an edit mutation under the project's edits lock (read-modify-write of
    ``edits/<id>.json`` is serialised; each write is atomic besides)."""
    import functools

    @functools.wraps(fn)
    def locked(fp, **params):
        lock = getattr(fp, "edits_lock", None)
        if lock is None:
            return fn(fp, **params)
        with lock():
            return fn(fp, **params)

    return locked


def propose_promo(
    fp,
    *,
    shots: list[dict],
    length_s: Optional[float] = None,
    span: Optional[tuple[float, float]] = None,
    name: str = "",
    phrase_bars: int = 0,
    dissolve_s: Optional[float] = None,
) -> dict:
    """Cut a promo: the shots you chose, in your order, each held for a phrase of the
    music (a class, a studio, an event — not a music video). Saves it as a named edit.

    ``shots`` is the ordered list of selects, each ``{clip_id}`` plus optionally
    ``source_in`` (where in the clip, seconds; default: the stretch whose picture
    changes land on the beats), ``hold_s`` (the length it aims at; default 3.5 s),
    ``min_s``/``max_s`` (bounds — a soundbite's ``min_s`` is how long the words take),
    ``role`` (your tag: hook, place, instructor, flow, detail, peak, soundbite, calm,
    community, close ...), ``transition`` (``cut``/``dissolve``; default: a hard cut,
    and a dissolve of about a beat (``dissolve_s`` to change it) into a calm, community
    or close shot that starts on a phrase) and ``sound_db`` (the level of its own sound
    under the music; default: full for a ``soundbite`` or ``nat`` shot, a quiet -8 dB
    room bed for the rest). Any clip can be a shot, listened to or not: a promo
    shows each from its own in-point and never needs the song in it.

    Every boundary lands on a bar line, phrase starts (every ``phrase_bars`` bars,
    default 4) and accented downbeats preferred, each shot as near its hold as the bars
    allow and never past the end of its clip. ``length_s`` makes the video about that
    long, ENDING where the song ends (its own ending, no fade) and starting on a phrase;
    ``span`` (``[start_s, end_s]``) sets the window exactly; neither: the whole song.
    Refused, with the reason, when the shots cannot fill the window within their holds.

    Render it with ``render(edit_id=..., sound="song_and_clips")`` to keep the videos'
    own sound under the music. Returns the saved edit plus ``promo``: per shot its
    role, place on the song, hold and transition, and the average shot length.
    """
    from muvid.footage import promo as pr
    from muvid.footage.edl import fill_gaps, free_length
    from muvid.footage.music_cut import (
        FreeSource,
        choose_source_in,
        cover_crop,
        display_size,
        extend_grid,
    )

    if not isinstance(shots, list) or not shots:
        raise FootageError("shots must be a non-empty list of {clip_id, ...}")
    try:
        plan_shots = [pr.Shot.from_dict(s) for s in shots]
    except (TypeError, ValueError) as e:
        raise FootageError(f"bad shot: {e}") from None
    placements = {a.clip_id: a for a in _require_song_and_alignment(fp)}
    rows = {c["clip_id"]: c for c in fp.manifest().get("clips", [])}
    unknown = sorted({s.clip_id for s in plan_shots} - set(rows))
    if unknown:
        raise FootageError(
            f"unknown clip(s) {unknown}; this project's clips: {sorted(rows)[:20]}..."
        )
    song_dur = fp.song_duration()
    analysis, _ = extend_grid(song_analysis(fp), song_dur)
    bars = phrase_bars or pr.PHRASE_BARS
    if length_s is not None and float(length_s) <= 0:
        raise FootageError(f"length_s must be positive, got {length_s}")
    if span is not None:
        window = _check_span(fp, span) or (0.0, song_dur)
    elif length_s:
        window = pr.ending_span(
            analysis, length_s=float(length_s), duration=song_dur, phrase_bars=bars
        )
        window = _check_span(fp, window) or (0.0, song_dur)
    else:
        window = (0.0, song_dur)
    durations = {
        cid: (
            None
            if rows[cid].get("kind") == STILL_KIND
            else free_length(placements[cid])
        )
        for cid in {s.clip_id for s in plan_shots}
    }
    paths = fp.clip_paths()
    canvas = fp.canvas()

    def choose_in(shot, start, end, room):
        length = end - start
        env = _activity_envelope(fp, FreeSource(shot.clip_id, paths[shot.clip_id]))
        inner = [b - start for b in analysis.beats if start < b < end]
        s_in, _ = choose_source_in(
            env,
            clip_duration=durations[shot.clip_id],
            length=length,
            beat_offsets=inner,
            room=room,
        )
        return s_in

    def crop_of(clip_id):
        return cover_crop(display_size(paths[clip_id]), canvas)

    try:
        plan = pr.plan_promo(
            analysis,
            plan_shots,
            clip_durations=durations,
            span=window,
            phrase_bars=bars,
            choose_in=choose_in,
            crop_of=crop_of,
            dissolve_s=dissolve_s,
        )
    except ValueError as e:
        raise FootageError(str(e)) from None
    entries = fill_gaps(plan.entries, song_dur)
    saved = save_edit(
        fp,
        edl=[edl_json(e) for e in entries],
        name=name or _default_edit_name(fp),
        how_made="promo cut",
        span=None if window == (0.0, song_dur) else window,
    )
    return {**saved, "promo": plan.report}


def explain_edit(
    fp,
    *,
    edit_id: str,
    start_s: Optional[float] = None,
    end_s: Optional[float] = None,
) -> dict:
    """Why each cut of an edit is where it is — the post-mortem, in plain words.

    For every cut: where it lands (on which beat of which bar, or how far off one),
    how the picture changes (a hard cut, or a fade and where that fade really
    starts), what picture it shows and why that stretch (its picture changes on the
    beats inside the cut; a photo's camera move; a video synced where it was
    filmed), and ``flags`` for the ones worth a look (``straddles_the_beat``,
    ``off_the_beat``, ``long_hold``, ``repeated_stretch``, ``only_weak_footage`` — a
    video whose sync muvid can't vouch for, shown because no other video covers that
    stretch, with what makes it weak and when). Plus a ``summary`` of the
    whole edit (fades vs cuts, the song's pace and shape, the longest shot).

    Every clock time in a sentence is listed in ``times`` (``{label, s}``) so a screen
    can link it to the player. ``start_s``/``end_s`` keep only the cuts overlapping
    that part of the song (the summary stays whole). Explains the edit as it stands
    now, hand changes included. Free; reads only.
    """
    from muvid.footage.explain import explain
    from muvid.footage.music_cut import extend_grid

    record = _read_edit(fp, edit_id)
    try:
        entries = _validated_entries(fp, record.get("edl") or [])
    except FootageError:
        # An edit that no longer fits (a clip removed, the song changed) is still
        # worth explaining — it is the one a person wonders about.
        from muvid.footage.edl import _as_entry

        entries = [_as_entry(e) for e in record.get("edl") or []]
    analysis, grid_note = extend_grid(song_analysis(fp), fp.song_duration())
    rows = {c["clip_id"]: c for c in fp.manifest().get("clips", [])}
    aligns = {a.clip_id: a for a in _aligned(fp)}
    paths = fp.clip_paths()
    roles = footage_roles(fp)
    clips = {
        cid: {
            "name": r.get("name", cid),
            "kind": r.get("kind") or "video",
            "role": roles.get(cid),
        }
        for cid, r in rows.items()
    }

    def envelope_of(clip_id: str):
        from muvid.footage.music_cut import FreeSource

        if (
            not clip_id
            or clip_id not in paths
            or rows.get(clip_id, {}).get("kind") == STILL_KIND
        ):
            return None
        return _activity_envelope(fp, FreeSource(clip_id, paths[clip_id]))

    window = None
    if start_s is not None or end_s is not None:
        window = (
            float(start_s or 0.0),
            float(end_s if end_s is not None else fp.song_duration()),
        )
    out = explain(
        entries,
        analysis=analysis,
        song_duration=fp.song_duration(),
        clips=clips,
        alignments=aligns,
        envelope_of=envelope_of,
        selection=record.get("selection") or {},
        grid_note=grid_note,
        window=window,
        scope=_span_of(record),
    )
    return {"edit_id": edit_id, "name": record.get("name"), **out}


@_edits_locked
def save_edit(
    fp,
    *,
    edl: list[dict],
    name: str = "",
    how_made: str = "by hand",
    edit_id: str = "",
    span: Optional[tuple[float, float]] = None,
) -> dict:
    """Save a cut list as a new named edit.

    ``edl`` is a list of ``{song_start, song_end, clip_id}`` spans (plus optional
    ``transition``/``crop``/``crop_end``/``look``/``look_time_varying``), in the same
    form ``get_edit`` returns and ``propose_edit`` produces. Holes are filled with gap
    entries; the list is checked (order, overlap, every span inside its clip's coverage)
    and refused with the reason if it does not hold. ``edit_id`` fixes the id (an
    existing one is refused — use ``replace_edit``). ``span`` (``[start_s, end_s]``)
    makes the edit cover only that part of the song — its render is that long, the song
    cut to it; default the whole song. Returns the saved edit.
    """
    span = _check_span(fp, span)
    entries = _validated_entries(fp, edl)
    edit_id = _normalised_id(edit_id, label="edit_id") if edit_id else ""
    if edit_id and fp.has_edit(edit_id):
        raise FootageError(
            f"edit {edit_id!r} already exists — use replace_edit to change it"
        )
    record = _new_edit_record(
        fp,
        [edl_json(e) for e in entries],
        name=name or _default_edit_name(fp),
        how_made=how_made,
        edit_id=edit_id,
        span=span,
    )
    fp.write_edit(record["edit_id"], record)
    return _edit_reply(fp, record)


def edits(fp) -> dict:
    """The saved edits, oldest first: each one's ``edit_id``, ``name``, how it was made
    (``how_made``, a sentence, and ``selection`` — its ``strategy`` (with
    ``fallback``/``cause`` when the weighted cut could not run), ``preset``, ``pace``,
    ``order`` and ``style`` as data, and ``recut_by_hand`` once you changed its cuts;
    ``null`` for one made by hand),
    how many cuts it has, and ``problem`` — why it would not validate against the
    current alignment (``null`` when it does). ``unreliable`` names clips it cuts to
    whose offsets rendering would refuse."""
    return {"edits": [_edit_summary(fp, rec) for rec in fp.list_edit_records()]}


def get_edit(fp, *, edit_id: str) -> dict:
    """One saved edit: its cut list (``edl``, every span of the song, gaps as
    ``clip_id: null``), its name and history, and a ``coverage`` report. Cut indexes in
    ``set_cut``/``merge_cut`` refer to positions in this ``edl``."""
    return _edit_reply(fp, _read_edit(fp, edit_id))


@_edits_locked
def replace_edit(fp, *, edit_id: str, edl: list[dict]) -> dict:
    """Replace a saved edit's whole cut list — the power tool for rewriting an edit at
    once. The new list is checked exactly as ``save_edit`` checks one; on refusal the
    edit is left as it was. The previous list is not kept."""
    record = _read_edit(fp, edit_id)
    entries = _validated_entries(fp, edl)
    return _store_changed(fp, record, entries)


@_edits_locked
def set_cut(
    fp,
    *,
    edit_id: str,
    index: int,
    clip_id: Optional[str] = None,
    song_start: Optional[float] = None,
    song_end: Optional[float] = None,
    look: Optional[Union[str, dict]] = None,
    look_time_varying: Optional[bool] = None,
    slip_s: Optional[float] = None,
    rate: Optional[float] = None,
    source_in_s: Optional[float] = None,
) -> dict:
    """Change one cut of a saved edit (``index`` is its position in ``get_edit``'s edl).

    - ``clip_id``: show another video over this span (``""`` makes it a gap). The new
      video must cover the span. Its framing (``crop``) is dropped, since it was chosen
      for the old video's frame; its ``look`` is kept. A video cut to the music (or a
      photo) is shown from its start; a video with the song in it, where it was filmed.
    - ``song_start`` / ``song_end``: move the cut's boundaries. The neighbouring cut's
      boundary moves with it, so the edit stays one continuous timeline; a move that
      would swallow a neighbour whole is refused (join them with ``merge_cut``).
    - ``look``: a NAMED look from ``looks`` — ``{"name": "slow_push", "zoom": 1.08}``,
      compiled for this cut's length and the project's canvas and kept on the cut as
      ``look_spec`` (with every parameter's value) so it can be shown and changed —
      or, for power users,
      one raw ffmpeg filter chain (allowlisted; set ``look_time_varying`` for one that
      moves). ``""`` removes it.
    - ``slip_s``: show a slightly different moment of the same video over the same
      span — ``0.1`` reads the footage 0.1 s later — to put a dancer's moves on the
      beat where the clip's alignment is right overall but a little off here. At
      most one beat either way (``SLIP_MAX_S``); ``0`` removes it. A new video
      (``clip_id``) starts unslipped.
    - ``rate``: play this cut's video a little faster or slower — ``1.03`` shows 3 %
      more footage over the same span, so the moves run 3 % faster (the song is never
      touched). Within ``1 +- RATE_MAX_DEV``; ``1`` removes it. The video must hold the
      footage the cut then reads. A new video starts at speed 1. The speed is relative
      to the video's own clock: on a video whose drift is stored (``correct_drift``),
      ``1`` already plays it at that clock, in sync, and ``1.05`` plays 5 % faster than
      that (``1.047`` real time on a clock of ``0.997``).
    - ``source_in_s``: for a cut to the music, which part of its video it shows — the
      second of the video it starts at (``40`` shows the part 40 s in). Moved as far as
      the video allows (the cut's footage, and the blends around it, must stay inside the
      video) and the reply's ``source_in_clamped`` says when it was. Resets ``slip_s``.
      Refused for a video with the song in it (its moment is its place on the song: use
      ``slip_s``; a video nobody has listened to yet counts as cut to the music) and for a photo, which is shown whole.

    Parameters left out are unchanged. The changed edit is checked and saved; returns it.
    """
    from muvid.footage.edl import EdlEntry

    if source_in_s is not None and slip_s is not None:
        raise FootageError(
            "slip_s nudges the part a cut shows and source_in_s chooses it: pass one"
        )
    record, entries = _edit_entries(fp, edit_id)
    i = _check_index(entries, index)
    e: EdlEntry = entries[i]
    changes: dict = {}
    swapped = False
    if clip_id is not None and (clip_id or "") != e.clip_id:
        changes.update(
            clip_id=clip_id or "",
            crop=None,
            crop_end=None,
            slip_s=0.0,
            rate=1.0,
            source_in=None,  # set below, from the cut as it will finally be
            source_in_by_hand=False,  # the new video's part is the backend's pick
            source_in_by_cutter=False,  # ...by the swap, not by the cutter (muvid#357)
        )
        swapped = True
        if not clip_id:  # a gap carries no picture, so no look either
            changes.update(
                look=None, look_time_varying=False, look_spec=None, transition=None
            )
    if isinstance(look, dict):
        spec, fragment = _named_look(fp, look, duration_s=e.song_end - e.song_start)
        changes["look"] = str(fragment)
        changes["look_time_varying"] = bool(fragment.time_varying)
        changes["look_spec"] = spec  # so a screen can show and re-edit the choice
    elif look is not None:
        changes["look"] = look or None
        changes["look_spec"] = None  # a hand-written filter names no look
        if not look:
            changes["look_time_varying"] = False
    if look_time_varying is not None:
        changes["look_time_varying"] = bool(look_time_varying)
    if slip_s is not None:
        from muvid.footage.edl import _as_slip

        try:
            changes["slip_s"] = _as_slip(slip_s)
        except ValueError as err:
            raise FootageError(str(err)) from err
    if rate is not None:
        from muvid.footage.edl import _as_rate

        try:
            changes["rate"] = _as_rate(rate)
        except ValueError as err:
            raise FootageError(str(err)) from err
    if song_start is not None:
        if i > 0:
            prev = entries[i - 1]
            if float(song_start) <= prev.song_start + _EPS:
                raise FootageError(
                    f"moving cut {i}'s start to {song_start:.3f}s would swallow cut "
                    f"{i - 1} entirely — join them with merge_cut instead"
                )
            entries[i - 1] = replace(prev, song_end=float(song_start))
    if song_end is not None:
        changes["song_end"] = float(song_end)
        if i + 1 < len(entries):
            nxt = entries[i + 1]
            if float(song_end) >= nxt.song_end - _EPS:
                raise FootageError(
                    f"moving cut {i}'s end to {song_end:.3f}s would swallow cut "
                    f"{i + 1} entirely — join them with merge_cut instead"
                )
            entries[i + 1] = _moved_start(nxt, float(song_end))
    e = replace(e, **changes)
    if song_start is not None:
        # The cut keeps showing the footage it showed where it still plays: at a speed
        # other than 1, moving its start moves its slip too.
        e = _moved_start(e, float(song_start))
    if swapped:
        # the in-point depends on the cut's FINAL span, rate and neighbour, so it is
        # chosen after everything else in this call has been applied (muvid#181)
        e = replace(
            e,
            source_in=_swap_in_point(
                fp, clip_id or "", e, entries[i + 1] if i + 1 < len(entries) else None
            ),
        )
    clamped = None
    if source_in_s is not None:
        following = entries[i + 1] if i + 1 < len(entries) else None
        chosen, clamped = _chosen_in_point(fp, e, source_in_s, following)
        e = replace(
            e,
            source_in=chosen,
            slip_s=0.0,
            source_in_by_hand=True,
            source_in_by_cutter=False,
        )
    entries[i] = e
    reply = _store_changed(fp, record, entries, changed=i)
    if clamped:
        reply["source_in_clamped"] = clamped
        reply.setdefault("warnings", []).append(
            f"the video holds the cut only from {clamped['used']:g}s, so it starts there "
            f"rather than at the {clamped['asked']:g}s asked"
        )
    return reply


def _in_point_room(fp, clip_id: str, e, following=None, *, edge_s: float):
    """``(kind, bounds)`` of where cut ``e`` may start in clip ``clip_id`` — the one
    reading of the clip every in-point picker shares (the swap's default and a person's
    choice), so the clip's ROLE is decided once.

    ``kind`` is ``"unknown"`` (no such clip: the edit gate names it), ``"synced"`` (the
    song is in it: its moment is its place on the song), ``"still"`` (a photo) or
    ``"free"`` (cut to the music), and ``bounds`` is the legal ``(lo, hi)`` range for a
    free one (:func:`muvid.footage.edl.in_point_bounds`, ``edge_s`` the margin kept), else
    ``None``. A free clip too short for the cut and the blends around it is refused here,
    plainly, with what it needs (muvid#181).
    """
    from muvid.footage.edl import blend_reads, free_length, in_point_bounds

    row = next(
        (c for c in fp.manifest().get("clips", []) if c.get("clip_id") == clip_id), None
    )
    if row is None:
        return "unknown", None
    aligns = _alignment_graph(fp)
    if _role_of(row, aligns.get(clip_id)) == SYNCED:
        return "synced", None
    if row.get("kind") == STILL_KIND:
        return "still", None
    following_t = following.transition if following is not None else None
    # the length the gate checks the cut against, as the planner uses (muvid#322)
    placed = {a.clip_id: a for a in _placements(fp)}
    duration = free_length(placed[clip_id])
    span = e.song_end - e.song_start
    bounds = in_point_bounds(
        e, clip_duration_s=duration, next_transition=following_t, edge_s=edge_s
    )
    if bounds is None:
        before, after = blend_reads(e.transition, following_t, rate=e.rate)
        raise FootageError(
            f"clip {clip_id!r} is {duration:.2f}s, too short for this {span:.2f}s cut"
            + (f" with {before:.2f}s of its own blend before" if before else "")
            + (f" and {after:.2f}s of the next cut's blend after" if after else "")
            + f" — it needs {span * e.rate + before + after:.2f}s"
        )
    return "free", bounds


def _chosen_in_point(fp, e, asked, following=None) -> tuple[float, Optional[dict]]:
    """``(source_in, clamped)`` for a cut whose part of its video a person chose.

    Only a cut on a video cut to the music has one to choose (an anchored cut on such a
    video becomes a free one — its moment is then the person's, not an offset's). The
    range is the room :func:`_in_point_room` reads with no edge margin (the person chose
    the spot; the gate's bounds are the only limit) and a reset slip. ``clamped`` is
    ``{asked, used}`` when the ask was moved into range, else ``None``.
    """
    from muvid.footage.edl import _as_source_in, clamp_in_point

    if e.is_gap:
        raise FootageError("a gap has no picture to choose a part of")
    try:
        want = _as_source_in(asked)
    except ValueError as err:
        raise FootageError(
            f"source_in_s={asked!r} must be a number of seconds into the video, 0 or more"
        ) from err
    kind, bounds = _in_point_room(
        fp, e.clip_id, replace(e, slip_s=0.0), following, edge_s=0.0
    )
    if kind == "synced":
        raise FootageError(
            f"clip {e.clip_id!r} has the song in it, so a cut's moment is its place on "
            "the song — nudge it with slip_s, or fix the video's offset"
        )
    if kind == "still":
        raise FootageError(
            f"{e.clip_id!r} is a photo: shown whole, with no part to choose"
        )
    if kind == "unknown":
        raise FootageError(f"no clip {e.clip_id!r} in the project")
    used, clamped = clamp_in_point(bounds, want)
    return used, clamped


def _swap_in_point(fp, clip_id: str, e, following=None) -> Optional[float]:
    """Where a cut swapped onto ``clip_id`` starts in it: ``None`` (synced, follows the
    clip's place) for a clip with the song in it; for a clip cut to the music, the start
    of the clip — just past a thumb on the button, and far enough in for the cut's blend
    — so a swap never inherits another clip's in-point (47 s into a 10 s clip).

    The in-point also leaves room AFTER the cut: the next cut's blend (``following``) reads
    its trail past this cut's end in this clip, and ``validate_edl`` requires it
    (muvid#181). The bounds are :func:`muvid.footage.edl.in_point_bounds`', the same ones
    the music cutter picks within (muvid#192)."""
    from muvid.footage.edl import EDGE_S, still_in_point

    if not clip_id:
        return None
    kind, bounds = _in_point_room(fp, clip_id, e, following, edge_s=EDGE_S)
    if kind == "still":
        try:
            return round(still_in_point(e), 4)
        except ValueError as exc:
            raise FootageError(str(exc)) from exc
    if kind != "free":
        return None  # unknown (the edit gate names it) or synced (follows its place)
    return round(bounds[0], 4)


def _moved_start(e, start: float):
    """``e`` starting at ``start``, its footage map kept (``edl.with_start``) — the
    one way this module moves a cut's start."""
    from muvid.footage.edl import with_start

    try:
        return with_start(e, start)
    except ValueError as err:
        raise FootageError(str(err)) from err


def _named_look(fp, spec: dict, *, duration_s: float):
    from muvid.footage.assemble import DEFAULT_FPS
    from muvid.footage.look import LookError
    from muvid.footage.named_looks import (
        NamedLookError,
        compile_named_look,
        resolve_named_look,
    )

    try:
        resolved = resolve_named_look(spec)
        fragment = compile_named_look(
            resolved, canvas=fp.canvas(), fps=DEFAULT_FPS, duration_s=duration_s
        )
    except (NamedLookError, LookError) as e:
        raise FootageError(str(e)) from e
    return resolved, fragment


def filmstrips(fp) -> dict:
    """Every video's filmstrip — thumbnails to draw each camera's lane.

    Per clip: sprite sheets of ``frame_w`` x ``frame_h`` frames (``cols`` x ``rows`` to
    a sheet, left to right then down), sampled at ``fps`` frames per second of the
    CLIP's own time — frame ``i`` is the clip at ``i / fps`` s, which sits at song time
    ``offset + i / fps``. Each sheet is an ``artifact_id`` (when the project is hosted),
    with its ``first_frame`` and ``n_frames``. Made once per clip and kept; a clip that
    has none yet takes a few seconds the first time.

    Returns ``{fps, clips: {clip_id: {duration_s, n_frames, frame_w, frame_h, sheets:
    [{artifact_id, cols, rows, first_frame, n_frames}]}}}``.
    """
    from muvid.footage.media_views import FILMSTRIP_FPS

    return {
        "fps": FILMSTRIP_FPS,
        "clips": {c["clip_id"]: _filmstrip(fp, c["clip_id"]) for c in fp.list_clips()},
    }


def filmstrip(fp, *, clip_id: str) -> dict:
    """One video's filmstrip (the same record ``filmstrips`` gives per clip, with its
    ``clip_id`` and ``fps``)."""
    from muvid.footage.media_views import FILMSTRIP_FPS

    known = fp.list_clips()
    if clip_id not in {c["clip_id"] for c in known}:
        raise FootageError(_unknown_clip_message(clip_id, known))
    return {"clip_id": clip_id, "fps": FILMSTRIP_FPS, **_filmstrip(fp, clip_id)}


def _filmstrip(fp, clip_id: str) -> dict:
    from muvid.footage.media_views import clip_filmstrip
    from muvid.visualize.ffmpeg import FfmpegError

    try:
        return clip_filmstrip(fp, clip_id)
    except (FfmpegError, ValueError) as e:
        raise FootageError(
            f"could not read video {clip_id!r} for its filmstrip: {e}"
        ) from e


def peaks(fp, *, n: int = 2000) -> dict:
    """The song's waveform, to draw under the timeline: ``n`` equal slices of the song,
    each the loudest moment in it (mono), scaled so the loudest slice is 1.0.

    Returns ``{duration_s, n, peaks: [0..1, ...]}``; slice ``i`` covers song time
    ``i * duration_s / n`` to ``(i + 1) * duration_s / n``. Kept per song and ``n``.
    """
    from muvid.footage.media_views import PEAKS_MAX_N, PEAKS_MIN_N, song_peaks
    from muvid.visualize.ffmpeg import FfmpegError

    if not fp.has_song():
        raise FootageError("no song set — call set_song first")
    if not PEAKS_MIN_N <= int(n) <= PEAKS_MAX_N:
        raise FootageError(
            f"n must be between {PEAKS_MIN_N} and {PEAKS_MAX_N}, got {n}"
        )
    try:
        return song_peaks(fp, n=int(n))
    except FfmpegError as e:
        raise FootageError(f"could not read the song for its waveform: {e}") from e


#: The ``source`` that names the song in :func:`beat_signals` (anything else is a clip id).
SONG_SOURCE = "song"


#: ``beat_signals``' default pooling: enough to see a beat across a whole song, small
#: enough for a caller that reads the numbers (the co-director). The editor asks for 0.
BEAT_SIGNALS_DEFAULT_POINTS = 1000


def beat_signals(
    fp, *, source: str = SONG_SOURCE, max_points: int = BEAT_SIGNALS_DEFAULT_POINTS
) -> dict:
    """Where the beat is in the song or in one video — CONTINUOUS signals, to look at,
    threshold and bend, not only beat instants.

    ``source`` is ``"song"`` or a clip id. The song gets its sound (``audio_onset``: the
    onset envelope the beat grid is estimated from). A video gets its own soundtrack's
    ``audio_onset`` when it has one, and three visual signals: ``motion`` (how much the
    people in the picture move, the camera's own move taken out), ``motion_stops`` (moves
    stopping dead and turning — the movement accents) and ``motion_stops_local`` (the same,
    place by place).

    Each signal is in the media's OWN time: sample ``i`` is at ``t0 + i * hop_s`` s of the
    song, or of the clip (song time ``offset + t``). Values are unnormalised, with
    ``min``, ``max`` and ``p99`` beside them; ``None`` is a sample that was not measured.
    ``max_points`` pools each signal to at most that many samples by their maximum, so
    a peak survives (0 = every sample; an editor drawing it wants that).

    Measured once per media and kept (a video's first call reads every frame and takes
    tens of seconds; a second call for the same video waits for the first rather than
    measuring again). Needs the ``scoring`` extra.

    Returns ``{source, kind: audio|video, duration_s, tempo_bpm, beats, signals:
    {name: {name, label, domain, t0, hop_s, n, min, max, p99, values}}}`` — ``beats``
    and ``tempo_bpm`` are the soundtrack's (``[]`` / ``None`` without one).
    """
    from muvid.footage import beats as bs

    if max_points and int(max_points) < 2:
        raise FootageError(
            f"max_points must be 0 (all) or at least 2, got {max_points}"
        )
    if source == SONG_SOURCE:
        if not fp.has_song():
            raise FootageError("no song set — call set_song first")
        path, media_hash, kind = fp.song_path(), fp.song_hash(), "audio"
        duration, what = fp.song_duration(), "the song"
    else:
        known = fp.list_clips()
        if source not in {c["clip_id"] for c in known}:
            raise FootageError(_unknown_clip_message(source, known))
        path = Path(fp.clip_paths()[source])
        media_hash, kind = _recorded_clip_hash(fp, source, path), "video"
        duration, what = _clip_duration(fp, source), f"video {source!r}"

    def measured(which: str, compute) -> dict:
        def checked() -> dict:
            record = compute()
            if not bs.has_signal(record):
                raise FootageError(
                    f"could not measure the beat of {what}: nothing in it could be read"
                )
            return record

        try:
            return bs.cached_signals(fp.root, media_hash, which, checked)
        except FootageError:
            raise  # already a refusal (and a ValueError — keep it off the clause below)
        except ImportError as e:
            raise FootageError(
                "measuring the beat needs librosa and opencv, which the 'scoring' extra "
                f"provides — pip install 'muvid[scoring]' ({e})"
            ) from e
        except (ValueError, OSError, EOFError) as e:
            # An unreadable or truncated file (a decoder's ValueError / EOFError, an
            # OSError from the file itself) is the media's fault, said as a refusal.
            raise FootageError(f"could not read {what} to measure its beat: {e}") from e

    sound = (
        measured("audio", lambda: _audio_signals_of(bs, path))
        if kind == "audio" or bs.has_audio(path)
        else {"signals": {}, "beats": [], "tempo_bpm": None}
    )
    signals = dict(sound["signals"])
    if kind == "audio":
        # Section changes are a second opinion on the song, not the answer to this
        # request: if they cannot be measured, the beat still is — the signal is
        # simply absent (a screen says "not measured"), never a refusal of the song.
        try:
            signals.update(
                measured("structure", lambda: bs.novelty_signal(path))["signals"]
            )
        except FootageError:
            pass
    if kind == "video":
        signals.update(measured("video", lambda: bs.visual_signals(path))["signals"])
    return {
        "source": source,
        "kind": kind,
        "duration_s": round(float(duration), 3),
        "tempo_bpm": sound.get("tempo_bpm"),
        "beats": sound.get("beats") or [],
        "signals": {
            name: bs.decimated(rec, int(max_points or 0))
            for name, rec in signals.items()
        },
    }


def _audio_signals_of(bs, path) -> dict:
    """``beats.audio_signals``, with a decoder's own "cannot decode" said as a
    ``ValueError`` (pydub's ``CouldntDecodeError`` is not one)."""
    try:
        from pydub.exceptions import CouldntDecodeError
    except ImportError:  # pragma: no cover — pydub comes with mixing
        CouldntDecodeError = ()  # noqa: N806
    try:
        return bs.audio_signals(path)
    except CouldntDecodeError as e:  # type: ignore[misc]
        raise ValueError(str(e)) from e


def _recorded_clip_hash(fp, clip_id: str, path: Path) -> str:
    """A clip's content hash WITHOUT writing the manifest: the recorded one when it is
    for this file, else hashed now. A read op must not read-modify-write the manifest —
    several of these run at once (one per video) beside ``add_clip`` / ``remove_clip``,
    and an unlocked write-back of a stale copy would drop a clip or revive a removed
    one."""
    from muvid.catalog import hash_file

    for c in fp.manifest().get("clips", []):
        if c.get("clip_id") == clip_id and c.get("hash") and c.get("file") == path.name:
            return c["hash"]
    return hash_file(path)


def looks(fp=None) -> dict:
    """The looks a cut can take — camera moves (punch in, slow push, slow pull, pans)
    and grades (vivid, black and white, posterize, cartoon) — each with its
    ``params_schema``. Give one to ``set_cut`` as ``look={"name": ..., **params}``."""
    from muvid.footage.named_looks import named_look_catalogue

    return {"looks": named_look_catalogue()}


def luts(fp=None) -> dict:
    """The colour LUTs a look can load, each by the name a look gives it —
    ``set_cut(look="lut3d=file=<name>")`` — with its size (``LUT_3D_SIZE``) and whether
    it can be used (``usable``; ``problem`` says why not), and ``total`` (the list is
    capped). Empty when none are installed. The LUT is found when the edit is rendered, so a name stays valid in a
    saved edit wherever the files are kept."""
    from muvid.footage.luts import list_luts

    return list_luts()


#: The confidence a fitted cut must reach to be applied (a z against the null of
#: ``beat_fit``): 2.5 is about 1 in 160 by chance, per cut.
FIT_MIN_Z = 2.5
#: How much better than the cut's current timing a fit must score to replace it.
FIT_MIN_GAIN = 0.02


@_edits_locked
def fit_to_beat(
    fp,
    *,
    edit_id: str,
    indices: Optional[list[int]] = None,
    min_z: float = FIT_MIN_Z,
    apply: bool = True,
) -> dict:
    """Fit the moves to the beat: for each cut that shows a video in the part of the song
    the edit covers (its span) — or the cuts at ``indices`` — find the slip and speed
    that put its video's movement accents on the song's beat, and apply it where the
    evidence is strong.

    Per cut, every slip within +-0.25 s (a frame at 60 fps apart) and every speed from
    x0.92 to x1.08 (1 % apart) is tried; the best is scored against a null of the same
    search on the video's accents with their relation to the beat destroyed
    (``muvid.footage.beat_fit``), giving a ``z``. A cut changes only when ``z >= min_z``
    AND the fit is better than its current timing — and the video still holds the
    footage it then reads. The speed found is the cut's own, relative to its video's
    clock where a drift is stored (as ``set_cut``'s ``rate``). Cuts shorter than three beats, gaps and videos with nothing
    measurable are left alone, each with its reason. ``apply=False`` reports without
    changing anything. All the changes are ONE step of the edit's history, so one
    ``undo_edit`` takes them all back.

    **How much to expect.** On three phone videos of a crowd dancing, the accents locked
    to the beat on one of them only; each video's own SOUND locked on all three. So on
    footage like that most cuts will be left as they are, which is the right answer when
    the picture does not show the beat. It works best on a clearly visible dancer.

    Needs the ``scoring`` extra: the first call measures each video's movement (tens of
    seconds a video; kept for next time). Returns the edit (``get_edit``'s shape) plus
    ``fit``: ``cuts`` (``{index, slip_s, rate, z, applied, reason}`` per cut looked at),
    ``fitted``, ``kept`` and ``min_z``.
    """
    import numpy as np

    from muvid.footage import beats as bs
    from muvid.footage.beat_fit import FIT_MIN_BEATS, BeatGrid, fit_cut
    from muvid.footage.edl import _clip_contains, placed_as

    record, entries = _edit_entries(fp, edit_id)
    grid = BeatGrid.fitted(beat_grid(fp, shape=False)["beats"])
    if grid is None:
        raise FootageError(
            "the song has no steady beat to fit to (too few beats found, or the tempo "
            "changes) — set the cuts' timing by hand with set_cut's slip_s and rate"
        )
    span = _span_of(record)
    wanted = (
        [
            i
            for i, e in enumerate(entries)
            if not e.is_gap
            and (
                span is None
                or (e.song_end > span[0] + _EPS and e.song_start < span[1] - _EPS)
            )
        ]
        if indices is None
        else sorted({_check_index(entries, int(i)) for i in indices})
    )
    aligns = {a.clip_id: a for a in _placements(fp)}
    accents: dict = {}

    def accents_of(clip_id: str):
        if clip_id not in accents:
            try:
                sig = beat_signals(fp, source=clip_id, max_points=0)["signals"]
                rec = sig.get(bs.MOTION_STOPS)
            except FootageError:
                rec = None
            if not rec or not rec.get("n"):
                accents[clip_id] = None
            else:
                v = np.array(
                    [np.nan if x is None else x for x in rec["values"]], dtype=float
                )
                accents[clip_id] = (rec["t0"] + rec["hop_s"] * np.arange(v.size), v)
        return accents[clip_id]

    report, changed = [], {}
    for i in wanted:
        e = entries[i]
        row = {
            "index": i,
            "slip_s": e.slip_s,
            "rate": e.rate,
            "z": None,
            "applied": False,
        }
        if e.is_gap:
            report.append(row | {"reason": "a gap — no video to fit"})
            continue
        if e.song_end - e.song_start < FIT_MIN_BEATS * grid.period - _EPS:
            report.append(
                row | {"reason": "shorter than three beats — too short to judge by"}
            )
            continue
        a = aligns.get(e.clip_id)
        # a free cut is fitted through the placement its own in-point implies
        a = placed_as(e, a) if a is not None else None
        sig = accents_of(e.clip_id)
        if a is None or sig is None:
            report.append(
                row | {"reason": "this video's movement could not be measured"}
            )
            continue
        fit = fit_cut(
            sig[0],
            sig[1],
            song_start=e.song_start,
            song_end=e.song_end,
            # the offset where the cut starts: a drifting placement's moves along the
            # take (muvid#18); its clock inside one cut is below what the fit resolves
            offset=offset_at(a, song_to_clip(a, e.song_start)),
            current_slip=e.slip_s,
            current_rate=e.rate,
            grid=grid,
            feasible=lambda slip, rate, a=a, e=e: _clip_contains(
                a, e.song_start, e.song_end, slip, rate
            ),
        )
        if fit is None:
            report.append(row | {"reason": "no movement to go by in this stretch"})
            continue
        row["z"] = round(fit.z, 2)
        better = not np.isfinite(fit.current_score) or (
            fit.score > fit.current_score + FIT_MIN_GAIN
        )
        same = abs(fit.slip_s - e.slip_s) < 1e-6 and abs(fit.rate - e.rate) < 1e-6
        if fit.z < min_z:
            report.append(
                row
                | {
                    "reason": "the movement does not follow the beat clearly enough here"
                }
            )
        elif same or not better:
            report.append(row | {"reason": "already on the beat"})
        else:
            row.update(slip_s=round(fit.slip_s, 4), rate=round(fit.rate, 3))
            row.update(applied=bool(apply), reason="fitted" if apply else "would fit")
            report.append(row)
            if apply:
                changed[i] = replace(e, slip_s=row["slip_s"], rate=row["rate"])
    if changed:
        for i, e in changed.items():
            entries[i] = e
        reply = _store_changed(fp, record, entries)
    else:
        reply = _edit_reply(fp, record)
    fitted = sum(1 for r in report if r["applied"])
    reply["fit"] = {
        "cuts": report,
        "fitted": fitted,
        "kept": len(report) - fitted,
        "min_z": float(min_z),
    }
    return reply


@_edits_locked
def split_cut(fp, *, edit_id: str, at_s: float) -> dict:
    """Split the cut playing at song time ``at_s`` into two cuts of the same video.

    The two halves keep the cut's video, framing and look; a moving framing (a pan) is
    divided where it was at ``at_s``. Refused on a boundary (nothing to split). Returns
    the changed edit; ``changed`` is the index of the second half.
    """
    record, entries = _edit_entries(fp, edit_id)
    at = float(at_s)
    i = next(
        (
            k
            for k, e in enumerate(entries)
            if e.song_start + _EPS < at < e.song_end - _EPS
        ),
        None,
    )
    if i is None:
        raise FootageError(
            f"no cut plays across {at:.3f}s with room to split (it is on a boundary or "
            "outside the edit)"
        )
    e = entries[i]
    mid = _crop_at(e, at)
    first = replace(e, song_end=at, crop_end=mid if e.crop_end else None)
    second = replace(
        _moved_start(e, at), transition=None, crop=mid if e.crop_end else e.crop
    )
    entries[i : i + 1] = [first, second]
    reply = _store_changed(fp, record, entries, changed=i + 1)
    if e.look_time_varying:
        reply.setdefault("warnings", []).append(
            f"cut {i}'s look moves over time; the second half starts its move again"
        )
    return reply


@_edits_locked
def merge_cut(
    fp,
    *,
    edit_id: str,
    index: int,
    into: Literal["previous", "next"] = "previous",
) -> dict:
    """Join cut ``index`` to its neighbour: the neighbour (``into`` "previous" or
    "next") takes over its span, so the neighbour's video must cover it. The joined
    cut keeps the neighbour's video, framing and look. Returns the changed edit."""
    record, entries = _edit_entries(fp, edit_id)
    i = _check_index(entries, index)
    e = entries[i]
    if into == "previous":
        if i == 0:
            raise FootageError("cut 0 has no previous cut to join — use into='next'")
        entries[i - 1 : i + 1] = [replace(entries[i - 1], song_end=e.song_end)]
        changed = i - 1
    elif into == "next":
        if i + 1 >= len(entries):
            raise FootageError(
                f"cut {i} is the last cut and has no next cut to join — use "
                "into='previous'"
            )
        nxt = entries[i + 1]
        # The joined cut's entrance is now this cut's entrance, so its blend comes too.
        entries[i : i + 2] = [
            replace(_moved_start(nxt, e.song_start), transition=e.transition)
        ]
        changed = i
    else:
        raise FootageError(f"into must be 'previous' or 'next', got {into!r}")
    return _store_changed(fp, record, entries, changed=changed)


@_edits_locked
def delete_edit(fp, *, edit_id: str) -> dict:
    """Delete a saved edit. Videos already rendered from it are kept (they still name
    the edit they came from). An unknown ``edit_id`` is refused, naming the edits."""
    _read_edit(fp, edit_id)  # refuses with the known ids
    fp.delete_edit(edit_id)
    return {"deleted": edit_id, "edits": [r["edit_id"] for r in fp.list_edit_records()]}


@_edits_locked
def set_span(fp, *, edit_id: str, start_s: float, end_s: float) -> dict:
    """Choose which part of the song the video covers — where it starts and ends.

    **Trimming loses nothing.** The span is a window on the edit, not a cut of it: every
    cut is kept whole, and only what is RENDERED is limited to ``start_s``..``end_s``
    (the song cut to match, faded out at the end when it stops before the song does;
    cuts across an edge are shortened in the render only). Widening the span again —
    ``start_s=0`` and ``end_s`` = the song's length is the whole song — brings back
    exactly what was there. Returns the edit, with its ``span``.
    """
    record, _entries = _edit_entries(fp, edit_id)
    span = _check_span(fp, (start_s, end_s))
    previous = record
    record = dict(record, modified=time.time())
    _set_or_pop(record, "span", list(span) if span else None)
    _commit(fp, previous, record)
    return _edit_reply(fp, record)


@_edits_locked
def rename_edit(fp, *, edit_id: str, name: str) -> dict:
    """Give an edit a new name — what the edit picker and the renders made from it show.

    Only the name changes; the cuts, the span and the edit's id stay as they are, and
    the rename can be undone like any other change. Returns the edit.
    """
    record, _entries = _edit_entries(fp, edit_id)
    name = (name or "").strip()
    if not name:
        raise FootageError("an edit's name cannot be empty")
    if len(name) > EDIT_NAME_MAX_LEN:
        raise FootageError(
            f"an edit's name can be at most {EDIT_NAME_MAX_LEN} characters, "
            f"got {len(name)}"
        )
    previous = record
    record = dict(record, name=name, modified=time.time())
    _commit(fp, previous, record)
    return _edit_reply(fp, record)


#: The longest name an edit may carry — long enough for a description, short enough
#: to fit a picker.
EDIT_NAME_MAX_LEN = 120


#: How many earlier versions of one edit are kept for ``undo_edit`` (env-tunable).
EDIT_HISTORY_LIMIT = int(os.environ.get("MUVID_EDIT_HISTORY_LIMIT", "100"))


def _commit(fp, previous: dict, record: dict) -> None:
    """Write ``record`` over ``previous``, keeping ``previous`` for undo (and clearing
    redo — a new change forks the history). Callers hold the edits lock."""
    history = fp.read_edit_history(record["edit_id"])
    history["undo"] = (history["undo"] + [previous])[-EDIT_HISTORY_LIMIT:]
    history["redo"] = []
    fp.write_edit_history(record["edit_id"], history)
    fp.write_edit(record["edit_id"], record)


def _step_history(fp, edit_id: str, *, back: bool) -> dict:
    current = _read_edit(fp, edit_id)
    history = fp.read_edit_history(edit_id)
    source, dest = ("undo", "redo") if back else ("redo", "undo")
    if not history[source]:
        raise FootageError(
            f"nothing to {'undo' if back else 'redo'} on edit {edit_id!r}"
        )
    restored = dict(history[source].pop(), edit_id=edit_id)
    _set_or_pop(restored, DRIFT_SWEPT_KEY, _swept_after_step(fp, current, restored))
    history[dest] = (history[dest] + [current])[-EDIT_HISTORY_LIMIT:]
    fp.write_edit_history(edit_id, history)
    fp.write_edit(edit_id, restored)
    return _edit_reply(fp, restored)


@_edits_locked
def undo_edit(fp, *, edit_id: str) -> dict:
    """Undo the last change to a saved edit (a cut changed, split, joined, the span, a
    whole replacement — by a person or by the assistant). Returns the edit as it now
    is; ``redo_edit`` puts the change back. Up to 100 changes are kept per edit."""
    return _step_history(fp, edit_id, back=True)


@_edits_locked
def redo_edit(fp, *, edit_id: str) -> dict:
    """Redo the change ``undo_edit`` last took back. A new change after an undo
    discards what could be redone. Returns the edit as it now is."""
    return _step_history(fp, edit_id, back=False)


def _set_or_pop(d: dict, key: str, value) -> None:
    if value is None:
        d.pop(key, None)
    else:
        d[key] = value


def _new_edit_record(
    fp,
    edl: list[dict],
    *,
    name: str,
    how_made: str,
    edit_id: str = "",
    span: Optional[tuple[float, float]] = None,
) -> dict:
    now = time.time()
    eid = _normalised_id(edit_id, label="edit_id") if edit_id else _fresh_edit_id(fp)
    record = {
        "edit_id": eid,
        "name": name,
        "how_made": how_made,
        "created": now,
        "modified": now,
        "edl": edl,
    }
    # Absent = the whole song: one spelling on disk, and every edit saved before spans
    # existed reads as what it was.
    if span is not None:
        record["span"] = [span[0], span[1]]
    return record


def _fresh_edit_id(fp) -> str:
    while True:
        eid = uuid.uuid4().hex[:_EDIT_ID_HEX]
        if not fp.has_edit(eid):
            return eid


def _default_edit_name(fp) -> str:
    return f"Edit {len(fp.list_edit_records()) + 1}"


def _read_edit(fp, edit_id: str) -> dict:
    try:
        return fp.read_edit(edit_id)
    except (KeyError, ValueError):
        known = [r["edit_id"] for r in fp.list_edit_records()]
        raise FootageError(
            f"unknown edit {edit_id!r} — this project's edits are: {known or 'none yet'}"
        ) from None


def _edit_entries(fp, edit_id: str):
    """``(record, entries)`` of a saved edit, the entries as :class:`EdlEntry` records."""
    from muvid.footage.edl import _as_entry

    record = _read_edit(fp, edit_id)
    try:
        return record, [_as_entry(e) for e in record.get("edl") or []]
    except (ValueError, KeyError, TypeError) as e:
        raise FootageError(f"edit {edit_id!r} is unreadable: {e}") from e


def _check_index(entries, index: int) -> int:
    i = int(index)
    if not 0 <= i < len(entries):
        raise FootageError(
            f"cut index {index} is out of range — this edit has cuts 0..{len(entries) - 1}"
        )
    return i


def _validated_entries(fp, edl) -> list:
    """``edl`` gap-filled over the whole song and checked against the current alignment
    — structurally. (An edit's ``span`` never trims what is stored: it is a window.)

    ``allow_unreliable=True``: an edit is a plan, and the trust refusal belongs where the
    encode does (:func:`render`); ``edits`` reports which clips it would refuse.
    """
    from muvid.footage.edl import fill_gaps, validate_edl

    aligns = _require_song_and_alignment(fp)
    song_dur = fp.song_duration()
    try:
        return validate_edl(
            fill_gaps(edl, song_dur),
            aligns,
            song_dur,
            canvas=fp.canvas(),
            allow_unreliable=True,
        )
    except (ValueError, KeyError, TypeError) as e:
        raise FootageError(f"not a valid edit: {e}") from e


def _store_changed(fp, record: dict, entries, *, changed: Optional[int] = None) -> dict:
    validated = _validated_entries(fp, entries)
    previous = record
    record = dict(record, edl=[edl_json(e) for e in validated], modified=time.time())
    if record.get("selection"):
        # The cuts are no longer only what the selection made (muvid#281). Marked,
        # not dropped: explain_edit reads the selection as provenance, and undo
        # restores the whole record, mark included.
        record["recut_by_hand"] = True
    _commit(fp, previous, record)
    reply = _edit_reply(fp, record)
    if changed is not None:
        reply["changed"] = changed
    return reply


def _edit_check(fp, record: dict) -> tuple[Optional[str], list, list]:
    """``(problem, unreliable_clip_ids, entries)`` of a record against the alignment now."""
    from muvid.footage.edl import UnreliableAlignmentError, validate_edl

    if not fp.has_song():
        return "no song set", [], []
    try:
        aligns = _placements(fp)
    except FootageError as e:
        return str(e), [], []
    try:
        entries = validate_edl(
            record.get("edl") or [],
            aligns,
            fp.song_duration(),
            canvas=fp.canvas(),
            allow_unreliable=True,
        )
        # what renders: the window (the whole song unless the edit has a span)
        entries = validate_edl(
            _windowed(entries, _span_of(record)),
            aligns,
            fp.song_duration(),
            canvas=fp.canvas(),
            allow_unreliable=True,
        )
    except (ValueError, KeyError, TypeError) as e:
        return str(e), [], []
    try:
        validate_edl(entries, aligns, fp.song_duration(), canvas=fp.canvas())
    except UnreliableAlignmentError as e:
        return None, list(e.clip_ids), entries
    except (ValueError, KeyError):
        pass
    return None, [], entries


#: What of an edit's stored ``selection`` its summary row carries (muvid#281): how it
#: was cut, in the words a screen shows ("63 cuts · steady · fades"). ``fallback`` and
#: ``cause`` ride with ``strategy`` because a weighted cut that fell back is NOT
#: score-driven, and a row saying "weighted" without them is muvid#19's lie on a chip;
#: ``stale_metrics`` names what the cut ran without. Not ``weights`` or ``config``,
#: which are inputs to replay, not a description.
EDIT_SUMMARY_SELECTION_KEYS = (
    "strategy",
    "fallback",
    "cause",
    "stale_metrics",
    "preset",
    "pace",
    "order",
    "style",
    "cut_on",
)


def _summary_selection(record: dict) -> Optional[dict]:
    """The edit's ``selection`` as its summary shows it, plus ``recut_by_hand`` once a
    person changed its cuts (so "steady · fades" is no longer the whole story);
    ``None`` for an edit nothing selected (imported, hand-made)."""
    selection = record.get("selection")
    if not isinstance(selection, dict):
        return None
    shown = {k: selection[k] for k in EDIT_SUMMARY_SELECTION_KEYS if k in selection}
    if record.get("recut_by_hand"):
        shown["recut_by_hand"] = True
    return shown


def _edit_summary(fp, record: dict) -> dict:
    problem, unreliable, _ = _edit_check(fp, record)
    edl = record.get("edl") or []
    return {
        "edit_id": record["edit_id"],
        "name": record.get("name") or record["edit_id"],
        "how_made": record.get("how_made"),
        "selection": _summary_selection(record),
        "created": record.get("created"),
        "modified": record.get("modified"),
        "n_cuts": sum(1 for e in edl if e.get("clip_id")),
        "n_entries": len(edl),
        "span": _effective_span(fp, record),
        "problem": problem,
        "unreliable": unreliable,
        **_history_flags(fp, record["edit_id"]),
    }


def _history_flags(fp, edit_id: str) -> dict:
    read = getattr(fp, "read_edit_history", None)
    history = read(edit_id) if read is not None else {"undo": [], "redo": []}
    return {"can_undo": bool(history["undo"]), "can_redo": bool(history["redo"])}


def _effective_span(fp, record: dict) -> Optional[list]:
    """The part of the song an edit covers: its ``span``, else the whole song."""
    span = _span_of(record)
    if span is not None:
        return list(span)
    return [0.0, fp.song_duration()] if fp.has_song() else None


def _edit_reply(fp, record: dict) -> dict:
    problem, unreliable, entries = _edit_check(fp, record)
    reply = _edit_summary(fp, record) | {"edl": record.get("edl") or []}
    if entries:
        reply["coverage"] = coverage_report(
            [e for e in entries if not e.is_gap],
            _placements(fp),
            fp.song_duration(),
            span=_span_of(record),
            roles=footage_roles(fp),
        )
    return reply


#: Drift smaller than this over a whole video is not worth storing: one frame.
DRIFT_WORTH_FIXING_S = 1.0 / 30.0
#: How close a cut's own ``rate`` must be to a measured drift's for it to be read as
#: the per-cut retiming ``correct_drift`` used to write (before the drift was stored on
#: the placement), and so returned to 1: well under any speed a person would set.
PER_CUT_RATE_TOLERANCE = 1e-4
#: The decimals ``correct_drift`` wrote those retimings to. A cut whose ``rate`` AND
#: ``slip_s`` are the stored drift's to these is that retiming, whenever its edit was made.
PER_CUT_RATE_DECIMALS, PER_CUT_SLIP_DECIMALS = 6, 4


def correct_drift(fp, *, edit_id: str) -> dict:
    """Keep a video in time when its clock runs off the song's (muvid#18): a long take
    that is right at the start and late (or early) further on.

    Each video the edit cuts to in sync is listened to in short windows spread over it
    (:func:`muvid.footage.drift.measure_drift`). Where they show the offset moving by a
    frame or more, the drift is STORED WITH THE VIDEO'S PLACEMENT (its alignment gets
    the clock ``rate`` and the offset of its first frame), so every edit, every new cut,
    ``subsegment`` and scoring read the video through it: a cut needs no slip or speed
    of its own to stay in sync, however late in the take it is. Like ``set_offset`` it
    moves the placement, so footage scores made before are dropped; re-aligning the
    video replaces the record, so run this again afterwards. Offsets set by hand,
    photos, and videos whose drift is already stored are not listened to.

    Cuts that an earlier version of this operation retimed one by one (their
    ``slip_s`` and ``rate`` exactly what the stored drift asks) are returned to an
    ordinary cut in EVERY edit of the project, since the placement now carries the
    drift for all of them. An edit made before the drift was stored is gone through
    once per stored drift, and any slip added on top of the retiming is kept; in one
    made or changed since (an old cut list saved again), only a cut that is the old
    retiming to the last digit is returned.

    Returns the edit plus ``drift``: per video what was found (``status``:
    ``drifting`` (now stored), ``in_sync``, ``stored`` (already), or ``unknown`` when
    the video is too short or its windows do not agree), the ``stored`` videos, how
    many of the edit's cuts now follow a stored drift (``retimed``), the ``skipped``
    videos with why (moved while being listened to), and per edit how many per-cut
    retimings were ``reset``, which cuts they were (``reset_cuts``: each one's
    ``index``, ``song_start``, and the ``slip_s`` and ``rate`` it had, to set again if
    that speed was yours) and, under ``invalid``, any edit reset that the gate still
    refuses for another cut, with why: fix that cut."""
    from muvid.footage.drift import measure_drift
    from muvid.footage.edl import DECLARED

    _record, entries = _edit_entries(fp, edit_id)
    aligns = {a.clip_id: a for a in _require_song_and_alignment(fp)}
    song_hash, song_duration = fp.song_hash(), fp.song_duration()
    paths = fp.clip_paths()
    stills = {c["clip_id"] for c in fp.list_clips() if c.get("kind") == STILL_KIND}

    def synced(e) -> bool:
        a = aligns.get(e.clip_id)
        return (
            not e.is_gap
            and not e.is_free
            and a is not None
            and a.reliable
            and a.source != DECLARED
            and e.clip_id not in stills
        )

    videos = {
        cid: {"status": "stored", "rate": aligns[cid].rate}
        for cid in sorted({e.clip_id for e in entries if synced(e)})
        if aligns[cid].rate != 1.0
    }
    # measured outside every lock: listening takes a while
    found = {
        cid: measure_drift(
            str(fp.song_path()),
            str(paths[cid]),
            clip_duration_s=aligns[cid].duration_s,
            offset_s=aligns[cid].offset_s,
            song_duration_s=song_duration,
        )
        for cid in sorted({e.clip_id for e in entries if synced(e)} - set(videos))
    }
    for cid, d in found.items():
        if d is None:
            videos[cid] = {"status": "unknown"}
            continue
        moved = abs(d.k) * aligns[cid].duration_s
        status = "drifting" if moved >= DRIFT_WORTH_FIXING_S else "in_sync"
        videos[cid] = {"status": status, "moved_s": round(moved, 3), **d.to_dict()}
    drifting = {c: found[c] for c, v in videos.items() if v["status"] == "drifting"}
    stored, skipped, reset = _store_drift_and_reset(
        fp,
        drifting=drifting,
        measured_on=aligns,
        song_hash=song_hash,
        song_duration=song_duration,
    )
    reply = _edit_reply(fp, _read_edit(fp, edit_id))
    placed = {a.clip_id: a for a in _require_song_and_alignment(fp)}
    retimed = sum(
        1
        for e in _edit_entries(fp, edit_id)[1]
        if not e.is_gap
        and not e.is_free
        and e.clip_id in placed
        and placed[e.clip_id].rate != 1.0
    )
    return {
        **reply,
        "drift": {
            "videos": videos,
            "stored": sorted(stored),
            "retimed": retimed,
            "skipped": skipped,
            # cuts an earlier run retimed one by one, returned to ordinary cuts in
            # every edit of the project, by edit
            **reset,
        },
    }


def placement_with_drift(a: FootageAlignment, d, *, song_duration: float):
    """``a`` with the drift ``d`` (:class:`muvid.footage.drift.Drift`) stored: the
    offset of its FIRST frame, its clock ``rate``, the coverage that follows from them,
    and ``d``'s evidence (``drift``, plus the offset it was measured from).

    >>> from muvid.footage.drift import Drift
    >>> a = FootageAlignment('c', 10.15, 0.9, 100.0, (10.15, 110.15))
    >>> p = placement_with_drift(a, Drift(0.003, 10.0, 0.001, 8), song_duration=200.0)
    >>> p.offset_s, round(p.rate, 6), [round(t, 6) for t in p.coverage]
    (10.0, 0.997009, [10.0, 110.3])
    """
    from muvid.footage.edl import clip_to_song

    moved = replace(a, offset_s=float(d.offset_s), rate=float(d.rate))
    lo = max(0.0, clip_to_song(moved, 0.0))
    hi = min(float(song_duration), clip_to_song(moved, moved.duration_s))
    overlaps = hi - lo > _EPS
    return replace(
        moved,
        coverage=(lo, hi) if overlaps else (lo, lo),
        overlaps=overlaps,
        # when: an edit made after it cannot hold a cut retimed for it one by one
        drift={
            **d.to_dict(),
            "measured_offset_s": a.offset_s,
            "stored_at": time.time(),
        },
    )


@_edits_locked
def _store_drift_and_reset(fp, **drift) -> tuple[set, list, dict]:
    """:func:`_store_drift` then :func:`_reset_per_cut_drift` under ONE hold of the
    edits lock: a speed a person sets between the two would be read as the old per-cut
    retiming and taken back (muvid#444). The alignments lock is taken inside it; no
    writer takes the two the other way round.

    ``(stored clip ids, skipped, what was reset)``."""
    stored, skipped = _store_drift(fp, **drift)
    return stored, skipped, _reset_per_cut_drift(fp)


def _store_drift(fp, *, drifting, measured_on, song_hash, song_duration):
    """Store each drift on its video's placement, where the song and the placement are
    still the ones listened to — never write back a stale copy (muvid#59).
    ``(stored clip ids, skipped)``."""

    def placement(a):
        return a and (a.offset_s, a.source, a.reliable, a.rate)

    if not drifting:
        return set(), []
    stored, skipped = set(), []
    with _alignments_merge(
        fp,
        song_hash=song_hash,
        song_changed_message=(
            "the song changed while the videos were being listened to: run "
            "correct_drift again"
        ),
    ) as (previous, commit):
        out = []
        for a in previous:
            d = drifting.get(a.clip_id)
            if d is None:
                out.append(a)
            elif placement(a) != placement(measured_on[a.clip_id]):
                why = "the video was moved while it was being listened to: run it again"
                skipped.append({"clip_id": a.clip_id, "why": why})
                out.append(a)
            else:
                out.append(placement_with_drift(a, d, song_duration=song_duration))
                stored.add(a.clip_id)
        if stored:
            commit(out)
    return stored, skipped


#: The key, on an edit record, naming the stored drifts its cuts were already checked
#: against (``{clip_id: stored_at}``): each edit is swept once per stored drift.
DRIFT_SWEPT_KEY = "drift_swept"


def _swept_after_step(fp, current: dict, restored: dict) -> Optional[dict]:
    """The :data:`DRIFT_SWEPT_KEY` mark of a version ``undo_edit`` or ``redo_edit``
    brings back: its own, and for each video ``current`` was swept for and on which
    this version has nothing to sweep, ``current``'s. Without it a speed set after the
    undo would be taken back as an old retiming (muvid#444). A version with a cut at
    the video's stored clock may still carry the old retiming, so it stays due."""
    clock = {a.clip_id: a.rate for a in fp.load_alignments()}
    due = {
        e.get("clip_id")
        for e in restored.get("edl") or []
        if abs((e.get("rate") or 1.0) - clock.get(e.get("clip_id"), 1.0))
        <= PER_CUT_RATE_TOLERANCE
        and clock.get(e.get("clip_id"), 1.0) != 1.0
    }
    carried = {
        cid: at
        for cid, at in (current.get(DRIFT_SWEPT_KEY) or {}).items()
        if cid not in due
    }
    return {**(restored.get(DRIFT_SWEPT_KEY) or {}), **carried} or None


def _reset_per_cut_drift(fp) -> dict:
    """Return to an ordinary cut every cut, in EVERY edit of the project, that still
    carries the per-cut retiming ``correct_drift`` wrote before the drift was stored
    on its placement: left as it is, the stored drift would be applied twice. A drift
    is shared by every edit, so one edit's run must not leave the others doubled.
    The caller holds the edits lock.

    A cut's ``rate`` goes back to 1 and the slip that retiming added is taken out of
    its ``slip_s``. Which cuts are read as one depends on the edit:

    - made BEFORE the drift was stored, and not swept against it yet (marked under
      :data:`DRIFT_SWEPT_KEY`): the cut's ``rate`` is the stored clock (within
      :data:`PER_CUT_RATE_TOLERANCE`); a slip a person added on top is kept;
    - any other (made since, or already swept): the ``rate`` AND the slip are the old
      retiming's to the digits it was written with, as in a cut list copied from the
      history and saved again. The slip has to match too, so that a speed a person
      set is not taken back; a cut whose old slip was 0, where it says nothing, is
      left alone, and so is a retiming written for another placement or slope than
      the one the drift was stored with.

    Returns ``{edit_id: number of cuts reset}`` under ``"reset"``, those cuts as they
    were under ``"reset_cuts"``, and under ``"invalid"`` ``{edit_id: why}`` for an edit
    reset that the gate refuses for another reason (a cut the stored drift put past its
    video's end): fix that cut."""
    drifted = {
        a.clip_id: a
        for a in fp.load_alignments()
        if a.rate != 1.0
        and isinstance(a.drift, dict)
        and isinstance(a.drift.get("measured_offset_s"), (int, float))
    }
    out, cuts, invalid = {}, {}, {}
    reply = {"reset": out, "reset_cuts": cuts, "invalid": invalid}
    if not drifted:
        return reply

    def stamp(p):
        return p.drift.get("stored_at", "unstamped")

    def due(record) -> set:
        """The drifted clips this edit has not been swept against yet."""
        swept = record.get(DRIFT_SWEPT_KEY) or {}
        created = record.get("created")
        return {
            cid
            for cid, p in drifted.items()
            if swept.get(cid) != stamp(p)
            and not (
                isinstance(created, (int, float))
                and isinstance(stamp(p), (int, float))
                and created > stamp(p)
            )
        }

    def unretimed(e, p, *, exactly: bool):
        """``e`` without the per-cut retiming of ``p``'s drift, or ``None``."""
        if e.is_gap or e.is_free or abs(e.rate - p.rate) > PER_CUT_RATE_TOLERANCE:
            return None
        old = song_to_clip(p, e.song_start) - (
            e.song_start - p.drift["measured_offset_s"]
        )
        slip = e.slip_s - old
        # as written: rounded, so within one unit of the last digit
        slip_unit, rate_unit = 10**-PER_CUT_SLIP_DECIMALS, 10**-PER_CUT_RATE_DECIMALS
        if exactly and not (
            abs(e.rate - p.rate) < rate_unit
            and abs(slip) < slip_unit
            and abs(old) >= slip_unit
        ):
            return None
        slip = 0.0 if abs(slip) < slip_unit else round(slip, PER_CUT_SLIP_DECIMALS)
        return replace(e, slip_s=slip, rate=1.0)

    for previous in fp.list_edit_records():
        edit_id = previous["edit_id"]
        clips = due(previous)
        try:
            _, entries = _edit_entries(fp, edit_id)
        except FootageError:
            continue  # an unreadable edit is the edit tools' to report
        changed, hits = list(entries), []
        for i, e in enumerate(entries):
            if e.clip_id not in drifted:
                continue
            fixed = unretimed(e, drifted[e.clip_id], exactly=e.clip_id not in clips)
            if fixed is not None:
                changed[i] = fixed
                was = {"song_start": e.song_start, "slip_s": e.slip_s, "rate": e.rate}
                hits.append({"index": i, **was})
        record = dict(previous)
        if clips:
            swept = dict(previous.get(DRIFT_SWEPT_KEY) or {})
            swept.update({cid: stamp(drifted[cid]) for cid in clips})
            record[DRIFT_SWEPT_KEY] = swept
        if not hits:
            if clips:  # only the mark: not a step of its history
                fp.write_edit(edit_id, record)
            continue
        try:
            edl = [
                edl_json(e)
                for e in _validated_entries(fp, [edl_json(x) for x in changed])
            ]
        except FootageError as why:
            # reset anyway: left doubled, the cut shows the wrong footage either way
            invalid[edit_id] = str(why)
            edl = [edl_json(e) for e in changed]
        _commit(fp, previous, dict(record, edl=edl, modified=time.time()))
        out[edit_id], cuts[edit_id] = len(hits), hits
    return reply


def _crop_at(e, at_s: float):
    """The crop window of a PANNING cut at song time ``at_s`` (linear, as it renders)."""
    from muvid.footage.edl import CropWindow

    if e.crop is None or e.crop_end is None:
        return None
    f = (at_s - e.song_start) / (e.song_end - e.song_start)

    def lerp(a: float, b: float) -> float:
        return a + (b - a) * f

    return CropWindow(
        x=lerp(e.crop.x, e.crop_end.x),
        y=lerp(e.crop.y, e.crop_end.y),
        w=e.crop.w,
        h=e.crop.h,
    )


# =============================================================================
# rendering
# =============================================================================


def resolve_canvas(fp, canvas: str) -> tuple[int, int]:
    """The render canvas: an explicit per-render override, else the project's."""
    from muvid.footage.workspace import CANVASES

    if not canvas:
        return fp.canvas()
    if canvas not in CANVASES:
        raise FootageError(
            f"unknown canvas {canvas!r}; choose one of {sorted(CANVASES)}"
        )
    return CANVASES[canvas]


#: What a render's audio is: the song alone (a music video), or the song over the
#: videos' own sound, with stems so the music can be replaced (``render(sound=)``).
SOUNDS = ("song", "song_and_clips")


def _with_clip_sound(
    fp,
    render_dir: Path,
    video: Path,
    cuts,
    *,
    fade_out_s: float = 0.0,
    should_cancel=None,
) -> tuple[dict, dict]:
    """Build the stems of a ``song_and_clips`` render and put the mix on ``video``.

    The music stem is cut from the song itself (the render's window and tail fade), not
    decoded back out of ``video``; a clip that carries the song (a synced recording)
    stays silent unless its cut names a ``sound_db``, since under the master it would
    double the song. Returns ``(stems, mix)``: the absolute paths ``{music, clips, mix,
    no_music}`` (plus ``dialogue`` and ``nat``, the clips' sound split by each cut's
    level, which ``clips`` sums at the mix's dialogue gain) and the mix's parameters."""
    from muvid.footage import sound as _sound
    from muvid.footage.workspace import fresh_output

    def stop_if_asked(where: str) -> None:
        if should_cancel is not None and should_cancel():
            from muvid.footage.errors import FootageCancelled

            raise FootageCancelled(f"render stopped {where}")

    stems_dir = render_dir / "stems"
    stems_dir.mkdir(parents=True, exist_ok=True)
    start, total = cuts[0].song_start, cuts[-1].song_end - cuts[0].song_start
    synced = {cid for cid, role in footage_roles(fp).items() if role == SYNCED}
    cuts = _sound.silent_unless_set(cuts, synced)
    stop_if_asked("before the music stem")
    music = _sound.song_stem(
        fp.song_path(),
        stems_dir / "music.wav",
        start_s=start,
        duration_s=total,
        fade_out_s=fade_out_s,
    )
    stop_if_asked("before the clips' sound")
    dialogue = _sound.clip_sound_track(
        cuts, stems_dir / "dialogue.wav", keep=_sound.is_dialogue
    )
    nat = _sound.clip_sound_track(cuts, stems_dir / "nat.wav", keep=_sound.is_nat)
    stop_if_asked("before the mix")
    mix, clips = stems_dir / "mix.wav", stems_dir / "clips.wav"
    measured = _sound.mix_under(music, dialogue, nat, mix, clips_out=clips)
    no_music = render_dir / "no_music.mp4"
    with fresh_output(no_music) as tmp:
        _sound.mux_audio(video, clips, tmp)
    with fresh_output(video) as tmp:
        _sound.mux_audio(video, mix, tmp)
    stems = {
        "music": str(music),
        "dialogue": str(dialogue),
        "nat": str(nat),
        "clips": str(clips),
        "mix": str(mix),
        "no_music": str(no_music),
    }
    return stems, _sound.mix_params(**measured)


def assemble(
    fp,
    *,
    strategy: str = "",
    edl: Optional[list] = None,
    preset: str = "",
    weights: Optional[dict] = None,
    config: Optional[dict] = None,
    canvas: str = "",
    allow_unreliable: bool = False,
    edit_id: Optional[str] = None,
    label: str = "",
    annotate=None,
    span: Optional[tuple[float, float]] = None,
    should_cancel=None,
    sound: str = "song",
    gap_fill: str = "black",
) -> dict:
    """Assemble and render a music video — auto (a ``strategy``) or an explicit ``edl``.

    The engine behind :func:`render` and the MCP ``assemble_music_video`` tool (whose
    docstring is the full caller-facing contract). Validation is the ONE gate
    (``validate_edl``), with the trust refusal ON unless ``allow_unreliable``. Writes
    ``renders/<render_id>/final.mp4`` + ``meta.json`` and returns the meta.

    ``edit_id`` / ``label`` are recorded in the meta; ``annotate(render_id, ref_n)`` is
    the transport's hook for keys only it can fill (the MCP download claim) — merged into
    the meta before it is written. ``span`` (an explicit ``edl``'s part of the song)
    renders only that stretch: the video AND the song cut to it, the song faded out over
    :data:`TAIL_FADE_S` when the span ends before the song does. ``gap_fill`` names
    what a gap shows (:func:`muvid.footage.gap_fill.list_gap_fills`; ``"black"`` by
    default) and is recorded in the meta.
    """
    from muvid.footage.assemble import assemble_music_video as _assemble
    from muvid.footage.gap_fill import list_gap_fills

    if sound not in SOUNDS:
        raise FootageError(f"sound must be one of {list(SOUNDS)}, got {sound!r}")
    if gap_fill not in list_gap_fills():
        raise FootageError(
            f"gap_fill must be one of {list_gap_fills()}, got {gap_fill!r}"
        )
    from muvid.footage.edl import (
        UnreliableAlignmentError,
        derive_cuts,
        fill_gaps,
        validate_edl,
    )
    from muvid.footage.strategy import DEFAULT_STRATEGY
    from muvid.visualize import failures, report, verify_video

    aligns = _require_song_and_alignment(fp)
    song_dur = fp.song_duration()
    # Resolved BEFORE validation: a caller's `look` is bounded against the canvas it will
    # be rendered onto (muvid#75), which is also what a `canvas=` override changes.
    canvas_wh = resolve_canvas(fp, canvas)
    has_selection_config = bool(preset or weights or config)
    try:
        if edl is not None:
            if has_selection_config:
                raise ValueError(
                    "selection config (preset/weights/config) can't accompany an "
                    "explicit edl"
                )
            span = _check_span(fp, span)
            # The edit over the whole song (structure only), then the window that
            # renders — where the trust gate applies: a clip outside the span is not
            # rendered, so it is not refused.
            whole = validate_edl(
                fill_gaps(edl, song_dur),
                aligns,
                song_dur,
                canvas=canvas_wh,
                allow_unreliable=True,
            )
            entries = validate_edl(
                _windowed(whole, span),
                aligns,
                song_dur,
                canvas=canvas_wh,
                allow_unreliable=allow_unreliable,
            )
            used_strategy = None
            selection_report = None
            excluded = []  # the caller named these clips; nothing is set aside for them
        else:
            strat = strategy or (
                "weighted" if has_selection_config else DEFAULT_STRATEGY
            )
            if has_selection_config and strat != "weighted":
                raise ValueError(
                    f"selection config only applies to strategy='weighted' (got {strat!r})"
                )
            context = _selection_context(fp, strat, preset, weights, config)
            proposal, excluded, _music = _auto_edit(
                fp,
                aligns,
                song_dur,
                strategy=strat,
                context=context,
                recover=not allow_unreliable,
                canvas=canvas_wh,
            )
            entries = validate_edl(
                proposal,
                aligns,
                song_dur,
                canvas=canvas_wh,
                allow_unreliable=allow_unreliable,
            )
            used_strategy = strat
            from muvid.footage.select_score import selection_notice

            selection_report = selection_notice(context)
    except UnreliableAlignmentError as e:
        # A different remedy in kind from a malformed EDL: the OFFSETS are not
        # trustworthy — re-align, drop those clips, or say you want them anyway.
        raise FootageError(f"{e} (clips: {', '.join(e.clip_ids)})") from e
    except (ValueError, KeyError) as e:
        raise FootageError(f"could not build a valid edit: {e}") from e

    cuts = derive_cuts(entries, aligns, fp.clip_paths())
    # The LUTs the looks name must exist here — refused before a render id or a
    # reference number is spent; the assembler resolves them again to encode (#252).
    from muvid.footage.luts import LutError, check_look_luts

    try:
        for c in cuts:
            check_look_luts(c.look)
    except LutError as e:
        raise FootageError(f"cannot render this edit: {e}") from e
    render_id = uuid.uuid4().hex[:_RENDER_ID_HEX]
    # The reference a human can say, assigned at creation so it never renumbers.
    ref_n = fp.next_render_ref()
    render_dir = fp.new_render_dir(render_id)
    # The render-plan findings, on their way to the CALLER (who has no stderr).
    notes: list[str] = [exclusion_note(x) for x in excluded]
    notes += _unverified_notes(
        entries, aligns
    )  # both paths: a warning transforms nothing
    if selection_report:
        notes.append(selection_report["message"])
    # A render that covers only part of the song is that part's length, and its music
    # stops early — so the check is told the length, and the song fades out. Neither
    # argument is passed for a whole-song render, which is byte-for-byte what it was.
    rendered = entries[-1].song_end - entries[0].song_start
    partial = rendered < song_dur - _EPS
    tail = {"fade_out_s": TAIL_FADE_S} if entries[-1].song_end < song_dur - _EPS else {}
    if should_cancel is not None:
        # polled between cuts by the assembler, which raises FootageCancelled
        tail["should_cancel"] = should_cancel
    if gap_fill != "black":  # passed only when asked: a black render is what it was
        tail["gap_fill"] = gap_fill
    try:
        out = _assemble(
            cuts,
            str(fp.song_path()),
            str(render_dir / "final.mp4"),
            canvas=canvas_wh,
            on_note=notes.append,
            **tail,
        )
        # audio= arms the duration-match check (muvid#24 B3); expected_canvas keeps the
        # aspect checks honest for a deliberate portrait/square render.
        checks = verify_video(
            out,
            audio=str(fp.song_path()),
            expected_canvas=canvas_wh,
            **({"expected_duration": rendered} if partial else {}),
        )
        stems = mix = None
        if sound != "song":
            stems, mix = _with_clip_sound(
                fp,
                render_dir,
                out,
                cuts,
                fade_out_s=tail.get("fade_out_s", 0.0),
                should_cancel=should_cancel,
            )
            # the checks describe the file that ships: the one with the mix on it
            checks = verify_video(
                out,
                audio=str(fp.song_path()),
                expected_canvas=canvas_wh,
                **({"expected_duration": rendered} if partial else {}),
            )
    except Exception:
        import shutil

        shutil.rmtree(render_dir, ignore_errors=True)
        raise

    meta = {
        "render_id": render_id,
        "ref_n": ref_n,
        **_ref_label(ref_n),
        "video": str(out),
        "strategy": used_strategy,
        "canvas": list(canvas_wh),
        "gap_fill": gap_fill,
        # "rendered", not "covered": after gap-filling this is the edit's whole span
        # (the whole song unless the edit was trimmed).
        "rendered_span": [
            round(entries[0].song_start, 2),
            round(entries[-1].song_end, 2),
        ],
        # Full precision, NOT rounded: this list must feed straight back as edl= and
        # reproduce the same render (muvid#21 item 3).
        "edl": [edl_json(e) for e in entries],
        "coverage": coverage_report(
            [e for e in entries if not e.is_gap],
            aligns,
            song_dur,
            excluded=excluded,
            span=span,
            roles=footage_roles(fp),
        ),
        "ok": not failures(checks),
        "checks": report(checks),
        # ALWAYS present, empty when clean: what the render PLAN found (muvid#73).
        "warnings": notes,
    }
    if annotate is not None:
        meta.update(annotate(render_id, ref_n))
    if selection_report:  # omit-when-absent: a clean run's record is unchanged
        meta["selection_report"] = selection_report
    if edit_id:
        meta["edit_id"] = edit_id
    if label:
        meta["label"] = label
    if stems is not None:  # omit-when-absent: a song-only render's record is unchanged
        meta["sound"] = sound
        meta["stems"] = stems
        meta["mix"] = mix
        ids = {}
        for k, path in stems.items():
            aid = _register_media(
                fp, Path(path), kind="video" if k == "no_music" else "audio"
            )
            if aid:
                ids[k] = aid
        if ids:  # hosted: what each stem is fetched by
            meta["stem_artifact_ids"] = ids
    if span is not None:
        # With the edl, what re-renders this exact video: `assemble(edl=, span=)`.
        meta["span"] = [span[0], span[1]]
    artifact_id = _register_media(fp, out, kind="video", duration_s=song_dur)
    if artifact_id:
        meta["artifact_id"] = artifact_id
    fp.write_render_meta(render_id, meta)
    if artifact_id:
        refresh_cover(fp)
    return meta


def render(
    fp,
    *,
    edit_id: str,
    canvas: str = "",
    allow_unreliable: bool = False,
    annotate=None,
    should_cancel=None,
    sound: Literal["song", "song_and_clips"] = "song",
    gap_fill: str = "black",
) -> dict:
    """Make the video: render a saved edit onto the canvas, over the clean song.

    Slow (minutes of encoding for a full song), so hosts run it in the background. The
    video is exactly as long as the part of the song the edit covers (its ``span``,
    default the whole song; see ``set_span``), with the song cut to match and faded out
    at the end when it stops early. Gaps render black unless ``gap_fill`` says
    ``"hold"`` (a freeze of the shot beside the gap) or ``"visualizer"`` (the song's
    audio-reactive picture); the song plays across them either way. ``canvas`` ("landscape" /
    "portrait" / "square") re-renders the same edit in another shape; default: the
    project's.

    Refused when the edit cuts to a clip whose offset the aligner will not vouch for —
    a wrong offset renders a video out of sync with the song (muvid#59) — unless
    ``allow_unreliable``; fix it with ``set_offset`` or by changing those cuts. Returns
    the render record: ``render_id``, ``edit_id``, its ``coverage``, ``ok`` and the
    ``checks`` behind it, ``warnings`` (read them — they are what the render plan found),
    and ``artifact_id`` to play it by when the project is hosted.

    ``sound`` is what you hear. ``song`` (the default): the clean song alone, as a music
    video has it. ``song_and_clips``: the videos' own sound too (people talking, breath,
    the room), each cut's sound from its own stretch, with the song ducked under it where
    someone speaks: for a promo, a class or a trip, where the people in the picture are
    part of the story. The music stays removable: that render also writes ``stems``
    (``music``, ``clips``, ``mix`` as wav, and ``no_music``, the same video with only the
    clips' sound), listed in the record, so the song can be replaced later without
    losing the voices. The clips' sound is split by each cut's ``sound_db`` into
    ``dialogue`` (cuts at -6 dB or more, meant to be heard: raised toward speech level,
    with the song ducked under them alone so the speech sits 12 dB over it) and ``nat``
    (the room under the other shots: a bed that ducks nothing); ``clips`` is their sum
    as mixed. ``mix`` in the record says how the mix was made.
    """
    record = _read_edit(fp, edit_id)
    meta = assemble(
        fp,
        edl=record.get("edl") or [],
        canvas=canvas,
        allow_unreliable=allow_unreliable,
        edit_id=edit_id,
        label=record.get("name") or "",
        annotate=annotate,
        span=_span_of(record),
        should_cancel=should_cancel,
        sound=sound,
        gap_fill=gap_fill,
    )
    return public_render(fp, meta)


def public_render(fp, meta: dict) -> dict:
    """A render record as a HOSTED surface may return it: ``video`` made relative to the
    project (``renders/<id>/final.mp4``) — never an absolute server path; play it by its
    ``artifact_id``."""
    out = dict(meta)
    video = out.get("video")
    if video:
        try:
            out["video"] = Path(video).relative_to(fp.root).as_posix()
        except ValueError:
            out.pop("video")
    if out.get("stems"):
        stems = {}
        for k, v in out["stems"].items():
            try:
                stems[k] = Path(v).relative_to(fp.root).as_posix()
            except ValueError:
                pass
        out["stems"] = stems
    return out


def renders(fp) -> dict:
    """The finished videos, newest first: each one's ``render_id``, speakable ``ref``,
    the ``edit_id`` it was made from, its ``label``, canvas, ``ok``, the number of
    ``warnings``, and ``artifact_id`` to play it by when the project is hosted. ``sound``
    is there when the video carries more than the song."""
    rows = []
    for meta in fp.list_renders():
        row = {
            "render_id": meta.get("render_id"),
            "ref_n": meta.get("ref_n"),
            "ref": meta.get("ref") or _ref_label(meta.get("ref_n")).get("ref"),
            "edit_id": meta.get("edit_id"),
            "label": meta.get("label"),
            "strategy": meta.get("strategy"),
            "canvas": meta.get("canvas"),
            "rendered_span": meta.get("rendered_span"),
            "ok": meta.get("ok"),
            "n_warnings": len(meta.get("warnings") or []),
            "artifact_id": meta.get("artifact_id"),
        }
        if meta.get("sound"):  # omit-when-absent: a song-only row is unchanged
            row["sound"] = meta["sound"]
        rows.append(row)
    return {"renders": rows}


#: The render ``meta.json`` keys a CALLER owns (``downloads.organise``'s ``organise``:
#: title, tags, note), which a re-import must carry over rather than reset (muvid#299).
CALLER_OWNED_RENDER_KEYS = ("organise",)


def import_render(
    fp, *, path: str, render_id: str, label: str = "", edit_id: str = ""
) -> dict:
    """Bring a video finished ELSEWHERE into the project as a render (the importer's).

    Copied to ``renders/<render_id>/final.mp4`` with a meta that says it was imported:
    ``edit_id`` names the saved edit it was cut from (when known), and there are no
    ``checks`` — muvid did not make it and does not claim to have verified it.
    Idempotent: the same bytes under the same id change nothing. A re-import (even of
    different bytes) keeps what a caller set on the render — ``organise``'s title, tags
    and note — and its ref, ``cut N`` (muvid#299).
    """
    from muvid.catalog import hash_file
    from muvid.footage.workspace import read_json_dict, replace_file

    src = _existing_file(path, what="render")
    render_dir = fp.new_render_dir(render_id)
    dest = render_dir / "final.mp4"
    meta_path = render_dir / "meta.json"
    if meta_path.exists() and read_json_dict(meta_path) is None:
        # refused BEFORE the video is swapped in, so a refusal changes nothing
        raise FootageError(
            f"render {render_id!r} has a meta.json that is not valid JSON, so the "
            "import would destroy what it held; restore it or import under a new id"
        )
    if not (dest.exists() and hash_file(dest) == hash_file(src)):
        replace_file(src, dest)  # a new inode: the old bytes' catalog blob stays intact
    # a candidate only: the ref the render already holds wins, under the lock below
    candidate_ref = fp.next_render_ref()
    duration = _probe_duration(dest)
    # Where on the song the video sits: its edit's span when it names one, else the
    # opening of the song (a video made elsewhere starts where its song starts).
    span = _span_of(fp.read_edit(edit_id)) if edit_id and fp.has_edit(edit_id) else None
    meta = {
        "render_id": render_id,
        "video": str(dest),
        "strategy": None,
        "canvas": frame_size(dest),
        "rendered_span": (
            [round(span[0], 2), round(span[1], 2)]
            if span
            else [0.0, round(duration, 2)]
        ),
        "imported": True,
        "warnings": [],
    }
    if edit_id:
        meta["edit_id"] = edit_id
    if label:
        meta["label"] = label
    artifact_id = _register_media(fp, dest, kind="video", duration_s=duration)
    if artifact_id:
        meta["artifact_id"] = artifact_id

    def rewrite(record):
        """The import's own fields replace the old ones; what a CALLER set on the
        render (organise's title/tags/note) and the ref it already holds stay, under
        the meta's lock against a concurrent organise or ref backfill (muvid#299)."""
        kept = {k: record[k] for k in CALLER_OWNED_RENDER_KEYS if k in record}
        held = record.get("ref_n")
        ref_n = held if isinstance(held, int) else candidate_ref
        record.clear()
        record.update(meta, ref_n=ref_n, **_ref_label(ref_n), **kept)
        return dict(record)

    from dol.atomic import InvalidJSONError

    from muvid.footage.workspace import update_json_record

    try:
        written = update_json_record(meta_path, rewrite)
    except InvalidJSONError as e:
        raise FootageError(
            f"render {render_id!r} has a meta.json that is not valid JSON, so the "
            "import would destroy what it held; restore it or import under a new id"
        ) from e
    return public_render(fp, written)


def frame_rate(video) -> Optional[float]:
    """A video's average frame rate (frames per second), or ``None`` if unreadable."""
    from muvid.visualize.ffmpeg import FfmpegError, probe

    try:
        info = probe(Path(video))
    except FfmpegError:
        return None
    for stream in info.get("streams", []):
        if stream.get("codec_type") == "video":
            num, _, den = str(stream.get("avg_frame_rate") or "0/0").partition("/")
            try:
                rate = float(num) / float(den or 1)
            except (ValueError, ZeroDivisionError):
                return None
            return rate or None
    return None


def frame_size(video) -> Optional[list]:
    """``[width, height]`` of a video as DISPLAYED (a ±90° rotation swaps them)."""
    from muvid.visualize.ffmpeg import FfmpegError, probe

    try:
        info = probe(Path(video))
    except FfmpegError:
        return None
    for stream in info.get("streams", []):
        if stream.get("codec_type") == "video":
            w, h = int(stream["width"]), int(stream["height"])
            rotation = next(
                (
                    int(d.get("rotation", 0))
                    for d in stream.get("side_data_list") or []
                    if "rotation" in d
                ),
                0,
            )
            return [h, w] if abs(rotation) % 180 == 90 else [w, h]
    return None


def _ref_label(ref_n) -> dict:
    """``{"ref": "cut 4"}`` spelled by ``nw.delivery`` (the one place the word lives);
    ``{}`` when nw is absent — ``ref_n`` is the durable fact, core muvid does not need nw."""
    if not isinstance(ref_n, int):
        return {}
    try:
        from nw.delivery import format_ref
    except ImportError:
        return {}
    return {"ref": format_ref(ref_n)}


# =============================================================================
# the lacing-native editor bridge (muvid#31)
# =============================================================================

_EDITOR_EXTRA_HINT = "the lacing-native editor bridge needs the 'editor' extra (pip install 'muvid[editor]')"


def editor_document(fp, *, edit_id: str = "") -> dict:
    """The project as lacing-native standoff annotations, for a multitrack editor.

    One tier per clip, photos and clips cut to the music included (its
    ``clip-alignment/v1`` and, once scored, its ``clip-score-track/v1`` curves) plus a
    ``DECISION`` tier holding what ``propose_edit`` would build now — or the saved edit
    ``edit_id``, when one is named — as ``music-video-edl/v1`` entries, free cuts
    carrying their ``source_in``; everything referenced to the song by content hash, on
    one shared song-time axis. Needs the ``editor`` extra (lacing), a song and a clip.

    When the DECISION tier cannot be built, the rest of the document still is, and
    ``decision_error`` says why; ``warnings`` (present only when there are any) lists
    what the proposal set aside. An unknown ``edit_id`` is a refusal, not a degrade.
    """
    return _editor_document(fp, edit_id=edit_id)


def _project_relative(fp, message: str) -> str:
    """``message`` with the project's absolute root stripped (hosted replies carry
    project-relative paths only)."""
    root = str(fp.root)
    return message.replace(root + os.sep, "").replace(root, ".")


def _editor_document(fp, *, edit_id: str = "", attributed_to: str = "") -> dict:
    """:func:`editor_document`, with the provenance agent open to in-process callers
    (``lacing_bridge.editor_document``) but not to the served operation."""
    try:
        import lacing  # noqa: F401 — the bridge imports it lazily; ask here, up front

        from muvid.footage.lacing_bridge import build_document
    except ImportError as e:
        raise FootageError(_EDITOR_EXTRA_HINT) from e
    from muvid.footage.edl import fill_gaps, validate_edl
    from muvid.footage.scoring.grid import load_manifest
    from muvid.footage.strategy import DEFAULT_STRATEGY
    from muvid.visualize.ffmpeg import FfmpegError

    if not fp.manifest().get("clips"):
        raise FootageError(
            "no footage yet — add clips (add_clip), then align_footage to place them"
        )
    if not fp.has_song():
        raise FootageError("no song set — call set_song first")
    # Read before anything can degrade: a wrong edit id is the caller's mistake, and
    # answering it with the default proposal would show them an edit they did not ask for.
    record, saved = _edit_entries(fp, edit_id) if edit_id else (None, None)

    unreadable = []
    placements = _placements(
        fp, on_unreadable=lambda cid, e: unreadable.append(f"clip {cid!r}: {e}")
    )
    roles = footage_roles(fp)
    song_dur = fp.song_duration()
    warnings = [f"could not read {p}" for p in unreadable]
    decision_error = None
    entries = []
    try:
        if saved is not None:
            proposal = fill_gaps(saved, song_dur)
        elif unreadable:
            # The auto path measures every free video; it would only fail on these again.
            raise FootageError(
                "no proposal: " + "; ".join(warnings) + " — remove or re-add it"
            )
        else:
            proposal, excluded, music = _auto_edit(
                fp,
                placements,
                song_dur,
                strategy=DEFAULT_STRATEGY,
                context=None,
                recover=True,
            )
            warnings += [exclusion_note(x) for x in excluded]
            warnings += _unverified_notes(proposal, placements)
            if music and music.get("error"):
                warnings.append(music["error"])
        entries = validate_edl(
            proposal,
            placements,
            song_dur,
            canvas=fp.canvas(),
            # This builds the DECISION tier an editor opens and edits; it renders
            # nothing, so the trust refusal happens where the encode does, when that
            # decision comes back to be rendered (muvid#59). An unvouched offset is
            # still visible in the clip lanes, where a human fixes it; the proposal
            # sets its span aside (a gap, and a warning), exactly as propose_edit does.
            allow_unreliable=True,
        )
    except (ValueError, KeyError, FfmpegError) as e:
        # Everything else in the document is independently good — only the proposal
        # failed (a self-inconsistent persisted alignment, a video nobody has listened
        # to yet, a selection past MAX_EDL_ENTRIES, a song or clip ffprobe cannot read:
        # an FfmpegError is a RuntimeError, not a ValueError). An editor can still open
        # it and place its own DECISION entries.
        decision_error, entries = _project_relative(fp, str(e)), []
    stale = _stale_metrics(fp, load_manifest(fp.root))
    if stale:
        warnings.append(
            f"stale score lanes, shown as not measured: {', '.join(stale)} (the "
            "song, an alignment or the beat grid changed) — re-run score_footage"
        )
    beats = None
    try:
        beats = song_analysis(fp)  # cached once measured; the editor's cue points
    except (ValueError, KeyError, FfmpegError, ImportError) as e:
        warnings.append(f"no beat lane: the song could not be analysed ({e})")
    doc = build_document(
        beats=beats,
        beats_declared=declared_beat_grid(fp) is not None,
        project_id=fp.project_id,
        song_asset_id=fp.song_hash(),
        song_duration=song_dur,
        placements=placements,
        entries=entries,
        # never a stale tensor: a beat grid change deletes nothing (muvid#187), so the
        # read path is the only thing standing between old lanes and the editor
        tensor=_current_tensor(fp),
        decision_error=decision_error,
        attributed_to=attributed_to or f"user:{fp.email}",
        stills={
            c["clip_id"]
            for c in fp.manifest().get("clips", [])
            if c.get("kind") == STILL_KIND
        },
        roles={cid: r for cid, r in roles.items() if r == FREE_ROLE},
    )
    # Additive keys, omit-when-absent: a default-proposal reply with nothing to warn
    # about is byte-identical to one written before they existed.
    if record is not None:
        doc["edit_id"] = record["edit_id"]
    if warnings:
        doc["warnings"] = [_project_relative(fp, w) for w in warnings]
    return doc


def edl_from_annotations(fp, *, annotations: list[dict]) -> dict:
    """The editor's DECISION-tier annotations turned back into a cut list (``edl``),
    ready for ``save_edit`` / ``replace_edit`` — a faithful read, not a re-selection.
    Annotations referencing another song are refused (muvid#35)."""
    try:
        from lacing.model import Annotation

        from muvid.footage.lacing_bridge import edl_from_annotations as _read
    except ImportError as e:
        raise FootageError(_EDITOR_EXTRA_HINT) from e
    try:
        parsed = [Annotation.model_validate(a) for a in annotations]
    except Exception as e:  # noqa: BLE001 — a clean refusal, not a raw pydantic trace
        raise FootageError(f"could not read annotations: {e}") from e
    try:
        edl = _read(
            parsed,
            # No song set yet — nothing to cross-check against, so stay permissive.
            expected_song_asset_id=fp.song_hash() if fp.has_song() else None,
        )
    except ValueError as e:
        raise FootageError(str(e)) from e
    return {"edl": edl}


# =============================================================================
# media helpers: files, durations, the host catalog, the cover
# =============================================================================


def _existing_file(path: str, *, what: str) -> Path:
    p = Path(path).expanduser()
    if not p.is_file():
        raise FootageError(f"the {what} file {p.name!r} is not there to read")
    return p


def _refuse_oversize(path: Path, *, cap: int, what: str) -> None:
    size = path.stat().st_size
    if size > cap:
        mb = 1024 * 1024
        raise FootageError(
            f"{what} file is {size / mb:.0f} MB; the {cap / mb:.0f} MB limit is exceeded"
        )


def _ext_of(ext: str, filename: str, path: Path) -> str:
    """The stored file's extension: explicit, else the original name's, else the path's.

    Only a :data:`MEDIA_SUFFIXES` extension is ever kept: the caller chooses each
    candidate, and the extension steers which demuxer ffmpeg uses on the stored file.

    >>> _ext_of("m3u8", "x.MP4", Path("t"))
    'mp4'
    >>> _ext_of("", "list.ffconcat", Path("t.m3u8"))
    ''
    """
    for candidate in (ext, Path(filename).suffix if filename else "", path.suffix):
        e = (candidate or "").strip().lstrip(".").lower()
        if e and f".{e}" in MEDIA_SUFFIXES:
            return e
    return ""


def _probe_duration(path: Path) -> float:
    """Media duration via ffprobe; an unreadable file is a refusal, not a traceback.

    The refusal names the file, never its absolute path: ffprobe's own message carries
    the full server path, and a hosted reply carries project-relative paths only."""
    from muvid.visualize.ffmpeg import FfmpegError, media_duration

    try:
        return float(media_duration(path))
    except FfmpegError as e:
        why = str(e).replace(str(path), path.name)
        raise FootageError(f"could not read {path.name!r} as media: {why}") from e


def _clip_duration(fp, clip_id: str) -> float:
    """A clip's duration: recorded at add time, else measured (and then recorded)."""
    from muvid.footage.edl import STILL_DURATION_S

    for c in fp.manifest().get("clips", []):
        if c.get("clip_id") == clip_id and c.get("kind") == STILL_KIND:
            return STILL_DURATION_S  # a photo can be held for any span
        if c.get("clip_id") == clip_id and c.get("duration") is not None:
            return float(c["duration"])
    from muvid.footage.workspace import file_identity

    path = Path(fp.clip_paths()[clip_id])
    measured = (path, file_identity(path))  # before measuring (#254)
    dur = _probe_duration(path)
    _set_clip_field(fp, clip_id, "duration", dur, measured=measured)
    return dur


def _record_clip_hash(fp, clip_id: str) -> str:
    """Record a just-stored clip's content hash, so the measurements keyed on it
    (``beats/``) never re-hash a 400 MB file per request (``_recorded_clip_hash``), and
    return it: it is the clip's ``asset_id`` (muvid#22)."""
    from muvid.catalog import hash_file

    from muvid.footage.workspace import file_identity

    path = Path(fp.clip_paths()[clip_id])
    measured = (path, file_identity(path))
    digest = hash_file(path)
    _set_clip_field(fp, clip_id, "hash", digest, measured=measured)
    return digest


def _warm_activity(fp, clip_id: str) -> None:
    from muvid.footage.music_cut import FreeSource

    _activity_envelope(
        fp,
        FreeSource(
            clip_id, fp.clip_paths()[clip_id], duration_s=_clip_duration(fp, clip_id)
        ),
    )


def _record_clip_duration(fp, clip_id: str, duration_s: float) -> None:
    _set_clip_field(fp, clip_id, "duration", duration_s)


def _picture_length(fp, clip_id: str) -> "float | None":
    """A video's PICTURE length (muvid#322): recorded at add time, else measured (and
    then recorded) like :func:`_clip_duration`. ``None`` when the file reports none —
    nothing is recorded, and the clip keeps the container's duration as its bound.
    A caller-supplied ``duration_s`` may sit on a file ffprobe will not read; that too
    is ``None``, not a refusal."""
    from muvid.footage.workspace import file_identity
    from muvid.visualize.ffmpeg import FfmpegError, picture_duration

    for c in fp.manifest().get("clips", []):
        if c.get("clip_id") == clip_id and c.get("kind") == STILL_KIND:
            return None
        if c.get("clip_id") == clip_id and c.get("picture_duration") is not None:
            return float(c["picture_duration"])
    path = Path(fp.clip_paths()[clip_id])
    measured = (path, file_identity(path))  # before measuring (#254)
    try:
        picture = picture_duration(path)
    except FfmpegError:
        return None
    if picture is not None:
        _set_clip_field(fp, clip_id, "picture_duration", picture, measured=measured)
    return picture


def _with_recorded_pictures(fp) -> list:
    """The manifest's clip rows, each video's ``picture_duration`` filled in (measured
    once and kept) — what :func:`~muvid.footage.edl.with_pictures` overlays."""
    for c in fp.manifest().get("clips", []):
        if c.get("kind") != STILL_KIND and c.get("picture_duration") is None:
            _picture_length(fp, c["clip_id"])
    return fp.manifest().get("clips", [])


def _set_clip_field(fp, clip_id: str, key: str, value, *, measured=None) -> None:
    """Record ``value`` as clip ``clip_id``'s ``key`` in the manifest, under its lock —
    whatever produced it ran before, outside the lock (muvid#254).

    ``measured`` is ``(path, file_identity(path))`` taken BEFORE measuring the file:
    the value is then recorded only if the clip still is that very file. A name is
    not enough — a re-upload under the same id lands under the same name (``A.mp4``,
    ``A.jpg``) — and absence is not enough either: a re-added photo records no hash
    of its own, so a late write of the OLD one's would stand forever (#254 review)."""
    from muvid.footage.workspace import file_identity

    def record(m):
        for c in m.get("clips", []):
            if c.get("clip_id") != clip_id:
                continue
            if measured is not None:
                path, identity = measured
                if c.get("file") != path.name or file_identity(path) != identity:
                    continue  # the clip changed while it was measured
            c[key] = value

    fp.update_manifest(record)


def _register_media(fp, path, *, kind: str, **meta) -> Optional[str]:
    """Register ``path`` in the project's host catalog; ``None`` without one."""
    catalog = getattr(fp, "media_catalog", None)
    if catalog is None:
        return None
    return catalog.register(path, kind=kind, **meta)


def refresh_cover(fp) -> Optional[str]:
    """Take the project's cover frame again — from the newest render, else from the
    first clip — and register it. Only for hosted projects (``None`` otherwise)."""
    if getattr(fp, "media_catalog", None) is None:
        return None
    source = _cover_source(fp)
    if source is None:
        return None
    from muvid.footage.workspace import fresh_output

    path, taken_from = source
    with fresh_output(fp.root / ".cover.frame.jpg") as tmp:
        grab_cover_frame(path, tmp)
        # set_cover puts it at cover.jpg as a NEW file (the old cover's blob stays)
        return fp.set_cover(tmp, taken_from=taken_from)


def _prepare_filmstrip(fp, clip_id: str) -> None:
    """Make a hosted clip's filmstrip at ingest, so the Edit tab opens with it.

    Only where a host will draw it (a catalog), and a clip ffmpeg cannot sample is
    left without one — ``filmstrips`` retries and reports it then; failing an upload
    over thumbnails would lose the clip for the sake of its preview.
    """
    if getattr(fp, "media_catalog", None) is None:
        return
    from muvid.footage.media_views import clip_filmstrip
    from muvid.visualize.ffmpeg import FfmpegError

    try:
        clip_filmstrip(fp, clip_id)
    except (FfmpegError, ValueError):  # retried, and reported, by `filmstrips`
        pass


def _ensure_cover(fp) -> None:
    """A cover as soon as there is a picture to take it from, and not replaced after."""
    if getattr(fp, "media_catalog", None) is not None and fp.cover_info() is None:
        refresh_cover(fp)


def _cover_source(fp) -> Optional[tuple[Path, str]]:
    for meta in fp.list_renders():  # newest first
        video = Path(meta.get("video") or "")
        if video.is_file():
            return video, f"render:{meta.get('render_id')}"
    for cid, p in fp.clip_paths().items():
        if Path(p).is_file():
            return Path(p), f"clip:{cid}"
    return None


def grab_cover_frame(video, dest) -> None:
    """Write one JPEG frame of ``video`` to ``dest`` — :data:`COVER_AT_FRACTION` of the
    way in, :data:`COVER_WIDTH` wide. The cover of every hosted muvid production."""
    from muvid.visualize.ffmpeg import run_ffmpeg

    video, dest = Path(video), Path(dest)
    # a photo is its own cover: no duration to seek a fraction into, and NO `-ss` at all
    # — ffmpeg 9 encodes nothing for `-ss 0` before a still input and still exits 0, so
    # a photo-only project failed its first import with a missing cover frame
    seek = (
        []
        if _is_still_name(video.name)
        else ["-ss", f"{max(0.0, _probe_duration(video) * COVER_AT_FRACTION):.3f}"]
    )
    run_ffmpeg(
        [
            *seek,
            "-i",
            str(video),
            "-frames:v",
            "1",
            "-vf",
            f"scale={COVER_WIDTH}:-2",
            str(dest),
        ]
    )
    if not dest.is_file() or dest.stat().st_size == 0:
        from muvid.visualize.ffmpeg import FfmpegError

        raise FfmpegError(f"ffmpeg wrote no cover frame for {video.name!r}")


# =============================================================================
# the catalogue — one row per operation; every surface derives from this
# =============================================================================


@dataclass(frozen=True)
class OpSpec:
    """One operation's catalogue row: the function (by ``name`` in this module), a
    plain-language ``title`` (it becomes a button and a command title), what it does to
    the project (``effect``: read | write | render | destroy) and how a host runs it
    (``runs``: now | job). ``hide`` names parameters a transport fills that a caller
    must not (``duration_s`` — a probed fact, not a claim a caller makes; ``annotate`` —
    a transport's hook).

    Host-agnostic data: :mod:`muvid.genre_music_video` turns these into ``nw.GenreOp``
    rows, and :mod:`muvid.mcp` derives its footage tools from the same names.
    """

    name: str
    title: str
    effect: str
    runs: str = "now"
    hide: tuple[str, ...] = ()
    #: Parameters only the HOST supplies (``nw.GenreOp.host_params``): an upload's
    #: server-side ``path`` and original ``filename``. Never in a client's schema.
    host_params: tuple[str, ...] = ()
    #: The op's own ceiling for a host-streamed upload (``nw.GenreOp.max_upload_bytes``).
    max_upload_bytes: Optional[int] = None
    #: Count ceilings the op enforces (``max_videos``, ``max_photos``), so a client can
    #: show "8 of 12" and refuse the extra files before sending a byte (muvid#170).
    limits: Mapping[str, int] = field(default_factory=dict, hash=False)
    #: Whether the MCP transport serves it (:mod:`muvid.mcp._footage_ops`). ``False``
    #: for an op only a host that honours ``runs="job"`` should run.
    mcp: bool = True
    #: The read ops whose answer this op can make stale (``nw.GenreOp.invalidates``,
    #: reelee#750), so a client refreshes only those after it. ``None``: not said.
    invalidates: Optional[tuple[str, ...]] = None


#: The reads that answer from the beat grid a person set (:func:`declared_beat_grid`):
#: what setting or forgetting it makes stale. ``test_beat_grid_invalidations`` derives
#: the same set from the code, so a read that starts using the grid must join it.
BEAT_GRID_READS: tuple[str, ...] = (
    "beat_grid",
    "rank_songs",
    "scores",
    "list_candidates",
    "score_candidates",
    "explain_edit",
    "editor_document",
)


#: The reads that answer from the score tensor or its manifest (``beat_grid`` lifts the
#: grid a scoring run measured): what ``score`` makes stale (muvid#286).
#: ``test_score_and_alignment_invalidations`` derives the same set from the code.
#: ``explain_edit`` is NOT here, deliberately: it reads the edit's stored selection and
#: the song's own beat analysis, never the scores, so a score run cannot change it.
SCORE_READS: tuple[str, ...] = (
    "beat_grid",
    "editor_document",
    "list_candidates",
    "score_candidates",
    "scores",
)

#: The reads that answer from where the videos sit on the song (the alignments) and
#: are not already score reads.
PLACEMENT_READS: tuple[str, ...] = (
    "edits",
    "explain_edit",
    "get_edit",
    "get_alignment",
    "status",
    "subsegment",
    "timeline",
)

#: The reads that show a placement's measured SPANS (the unverified stretches): what
#: ``measure_spans`` makes stale (muvid#318). Not the score tensor's reads — spans are
#: not a scoring input — but ``score_candidates`` is here: the planner's trust tiers
#: demote a stretch the spans do not confirm (``select_score._demote_distrusted``), so
#: a candidate's reward moves with them. Derived from the code by
#: ``test_beat_grid_invalidations``.
SPAN_READS: tuple[str, ...] = (
    "editor_document",
    "explain_edit",
    "get_alignment",
    "get_edit",
    "list_candidates",
    "score_candidates",
)

#: The reads that sort the videos into synced and to-the-music (``footage_roles``): what
#: ``set_has_song`` makes stale (muvid#318).
ROLE_READS: tuple[str, ...] = ("editor_document", "explain_edit", "get_edit", "status")

#: What ``align`` / ``set_offset`` / ``clear_offset`` make stale (muvid#286): the
#: placement reads, plus the score reads, since moving a video makes the scores
#: measured on it stale (and the score reads answer from the placements too).
ALIGNMENT_READS: tuple[str, ...] = tuple(sorted({*PLACEMENT_READS, *SCORE_READS}))


#: The count ceilings a project is held to — the SSOT for ``add_clip``'s spec and ``status``.
FOOTAGE_LIMITS: Mapping[str, int] = {
    "max_videos": MAX_CLIPS,
    "max_photos": MAX_STILLS,
}

FOOTAGE_OP_SPECS: tuple[OpSpec, ...] = (
    OpSpec("status", "Show where the video stands", "read"),
    OpSpec(
        "set_song",
        "Set the song",
        "destroy",
        hide=("duration_s", "ext"),
        # ``notice`` is the host's: a page link's copyright notice (muvid#274) is
        # stated by whoever fetched the page, never by the client.
        host_params=("path", "filename", "notice", "link", "source_url"),
        max_upload_bytes=SONG_MAX_BYTES,
    ),
    OpSpec(
        "add_clip",
        "Add a video or photo",
        "write",
        hide=("duration_s", "ext"),
        host_params=("path", "filename", "link"),
        max_upload_bytes=CLIP_MAX_BYTES,
        limits=FOOTAGE_LIMITS,
    ),
    OpSpec("remove_clip", "Remove a video", "destroy"),
    # song candidates (muvid#135): a host's upload and job runner serve them; the MCP
    # transport has neither an upload path for them nor a job for the ranking yet
    OpSpec(
        "add_song_candidate",
        "Add a song to choose from",
        "write",
        hide=("duration_s", "ext"),
        host_params=("path", "filename"),
        max_upload_bytes=SONG_MAX_BYTES,
        mcp=False,
    ),
    OpSpec(
        "remove_song_candidate", "Remove a song to choose from", "destroy", mcp=False
    ),
    OpSpec("set_song_sequence", "Play these songs in order", "write", mcp=False),
    OpSpec("song_sequence", "Show the song order", "read", mcp=False),
    # replaces the song with the joined sequence (an ffmpeg run)
    OpSpec(
        "use_song_sequence", "Use these songs as one", "destroy", runs="job", mcp=False
    ),
    # replaces the song (as set_song does): its offsets and scores go with it
    OpSpec("use_song_candidate", "Use this song", "destroy", mcp=False),
    OpSpec(
        "rank_songs", "Find the song the videos fit best", "read", runs="job", mcp=False
    ),
    OpSpec(
        "align",
        "Listen to the videos",
        "write",
        runs="job",
        invalidates=ALIGNMENT_READS,
    ),
    OpSpec(
        "set_offset",
        "Place a video on the song by hand",
        "write",
        invalidates=ALIGNMENT_READS,
    ),
    OpSpec(
        "clear_offset",
        "Forget where I placed this video",
        "destroy",
        invalidates=ALIGNMENT_READS,
    ),
    OpSpec(
        "measure_spans",
        "Check which parts of each video match the song",
        "write",
        runs="job",
        invalidates=SPAN_READS,
        # minutes per project (about align's cost): a host runs it as a job; the MCP
        # transport would block a request on it, so it waits for a job-backed tool
        # (muvid#16's latency decision)
        mcp=False,
    ),
    OpSpec(
        "set_has_song",
        "Say whether a video has the song in it",
        "write",
        invalidates=ROLE_READS,
    ),
    OpSpec("timeline", "Show which videos cover which parts of the song", "read"),
    OpSpec("get_alignment", "Show where each video sits on the song", "read"),
    OpSpec("subsegment", "Find which part of a video plays at a song time", "read"),
    OpSpec("beat_grid", "Find the beat", "read", hide=("shape",)),
    OpSpec(
        "set_beat_grid", "Set the beat by hand", "write", invalidates=BEAT_GRID_READS
    ),
    OpSpec(
        "clear_beat_grid",
        "Forget the beat I set",
        "destroy",
        invalidates=BEAT_GRID_READS,
    ),
    OpSpec("peaks", "Show the song's waveform", "read"),
    OpSpec("beat_signals", "Show where the beat is in the song or a video", "read"),
    OpSpec("filmstrips", "Show the videos' filmstrips", "read"),
    OpSpec("filmstrip", "Show one video's filmstrip", "read"),
    OpSpec(
        "score",
        "Look at the footage",
        "write",
        runs="job",
        host_params=("should_cancel",),
        invalidates=SCORE_READS,
    ),
    OpSpec("scores", "Show how each video scores over the song", "read"),
    OpSpec("score_candidates", "Compare how stretches of the videos score", "read"),
    OpSpec("list_candidates", "List the stretches a cut could choose", "read"),
    OpSpec("strategies", "List the ways to cut", "read"),
    OpSpec("propose_edit", "Cut it for me", "write"),
    OpSpec("propose_promo", "Cut a promo from chosen shots", "write"),
    OpSpec("save_edit", "Save a cut list as a new edit", "write"),
    OpSpec("edits", "List the edits", "read"),
    OpSpec("explain_edit", "Explain the cuts", "read"),
    OpSpec("get_edit", "Open an edit", "read"),
    OpSpec("replace_edit", "Replace an edit's whole cut list", "destroy"),
    OpSpec("set_cut", "Change a cut", "write"),
    OpSpec("split_cut", "Split a cut here", "write"),
    OpSpec("merge_cut", "Join a cut to its neighbour", "write"),
    OpSpec("fit_to_beat", "Fit the moves to the beat", "write"),
    OpSpec(
        "correct_drift",
        "Keep a drifting video in time",
        "write",
        runs="job",
        mcp=False,
    ),
    OpSpec("set_span", "Choose which part of the song the video covers", "write"),
    OpSpec("rename_edit", "Rename an edit", "write"),
    OpSpec("looks", "List the looks", "read"),
    OpSpec("luts", "List the colour LUTs", "read"),
    OpSpec("undo_edit", "Undo", "write"),
    OpSpec("redo_edit", "Redo", "write"),
    OpSpec("delete_edit", "Delete an edit", "destroy"),
    OpSpec(
        "render",
        "Make the video",
        "render",
        runs="job",
        hide=("annotate",),
        host_params=("should_cancel",),
    ),
    OpSpec("renders", "List the finished videos", "read"),
    OpSpec("editor_document", "Open the project in the timeline editor", "read"),
)


__all__ = [spec.name for spec in FOOTAGE_OP_SPECS] + [
    "FOOTAGE_OP_SPECS",
    "OpSpec",
    "FootageError",
    "FootageCancelled",
    "assemble",
    "declared_alignment",
    "edl_from_annotations",
    "edl_json",
    "coverage_report",
    "exclusion_note",
    "assemble_refusal",
    "resolve_canvas",
    "refresh_cover",
    "grab_cover_frame",
    "import_render",
    "frame_size",
    "frame_rate",
    "public_render",
    "require_scorable",
    "run_scoring",
    "EDL_OPTIONAL_FIELDS",
]
