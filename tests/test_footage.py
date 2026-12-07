"""Tests for the footage-aligned music_video genre (thorwhalen/reelee#229).

Pure tests (strategy/EDL/genre/import-safety) always run; the align + assemble tests need
ffmpeg AND mixing's set-aligner (mixing>=0.0.28) and skip otherwise.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

nw = pytest.importorskip("nw")

from muvid.footage.edl import (  # noqa: E402
    AssemblyCut,
    EdlEntry,
    FootageAlignment,
    derive_cuts,
    validate_edl,
)
from muvid.footage import strategy as S  # noqa: E402

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
try:
    import mixing.audio as _ma

    HAS_ALIGNER = hasattr(_ma, "align_clips_to_reference")
except Exception:
    HAS_ALIGNER = False
needs_pipeline = pytest.mark.skipif(
    not (HAS_FFMPEG and HAS_ALIGNER),
    reason="needs ffmpeg + mixing>=0.0.28 (align_clips_to_reference)",
)
SR = 44100

# 3 overlapping alignments of a 30s song, for the pure strategy/EDL tests.
_ALIGNS = [
    FootageAlignment("A", 0.0, 0.90, 20.0, (0.0, 20.0)),
    FootageAlignment("B", 8.0, 0.70, 22.0, (8.0, 30.0)),
    FootageAlignment("C", 12.0, 0.95, 6.0, (12.0, 18.0)),
]


# -- selection strategies + registry ----------------------------------------


@pytest.mark.parametrize("name", ["best_confidence", "longest_take", "fewest_cuts"])
def test_builtin_strategies_yield_a_valid_edl(name):
    edl = S.select_edl(name, _ALIGNS, 30.0)
    entries = validate_edl(edl, _ALIGNS, 30.0)  # must not raise
    assert entries[0].song_start == pytest.approx(0.0)
    assert entries[-1].song_end == pytest.approx(30.0)
    # in-order, contiguous, non-overlapping (validate_edl enforces; re-assert shape)
    for a, b in zip(entries, entries[1:]):
        assert a.song_end == pytest.approx(b.song_start)


def test_fewest_cuts_makes_the_fewest_switches():
    assert len(S.select_edl("fewest_cuts", _ALIGNS, 30.0)) <= len(
        S.select_edl("best_confidence", _ALIGNS, 30.0)
    )


def test_strategy_registry_register_resolve_list():
    assert set(S.list_strategies()) >= {
        "best_confidence",
        "longest_take",
        "fewest_cuts",
    }

    def mine(aligns, song_duration):
        return [EdlEntry(a.coverage[0], a.coverage[1], a.clip_id) for a in aligns[:1]]

    S.register_selection_strategy("_test_only", mine)
    assert S.resolve_strategy("_test_only") is mine
    assert S.resolve_strategy(mine) is mine  # a bare callable resolves to itself
    with pytest.raises(KeyError):
        S.resolve_strategy("nope")


# -- validate_edl SSOT -------------------------------------------------------


def test_validate_rejects_gap_overlap_and_out_of_coverage():
    with pytest.raises(ValueError, match="gap"):
        validate_edl([EdlEntry(0, 5, "A"), EdlEntry(10, 15, "B")], _ALIGNS, 30.0)
    with pytest.raises(ValueError, match="overlap"):
        validate_edl([EdlEntry(0, 12, "A"), EdlEntry(8, 20, "B")], _ALIGNS, 30.0)
    with pytest.raises(ValueError, match="does not contain"):
        validate_edl([EdlEntry(0, 30, "C")], _ALIGNS, 30.0)  # C only covers 12-18
    with pytest.raises(ValueError, match="unknown clip"):
        validate_edl([EdlEntry(0, 20, "Z")], _ALIGNS, 30.0)
    with pytest.raises(ValueError, match="empty"):
        validate_edl([], _ALIGNS, 30.0)


def test_derive_cuts_centralizes_clip_in():
    cuts = derive_cuts([EdlEntry(12, 18, "B")], _ALIGNS, {"B": "/tmp/b.mp4"})
    assert isinstance(cuts[0], AssemblyCut)
    assert cuts[0].clip_in == pytest.approx(4.0)  # song_start(12) - offset(8)
    assert cuts[0].duration == pytest.approx(6.0)


# -- genre + import safety ---------------------------------------------------


def test_music_video_genre_registered_and_ready():
    import muvid.genre  # registers both genres

    g = nw.get_genre("music_video")
    assert g.status == "available"
    assert g.is_ready() is True
    assert g.list_templates() == ["landscape", "portrait", "square"]
    assert nw.has_genre_project_factory("music_video")


def test_import_genre_is_light():
    # In a CLEAN interpreter (popping numpy/scipy from a live session corrupts them),
    # importing the genre must not pull moviepy/fastmcp/cv2/numpy.
    import sys

    code = (
        "import sys, muvid.genre_music_video as g; import nw; "
        "assert 'music_video' in nw.list_genres(); "
        "heavy=[m for m in ('moviepy','fastmcp','cv2','numpy') if m in sys.modules]; "
        "print(heavy); assert not heavy, heavy"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode == 0, f"import not light / failed:\n{r.stdout}\n{r.stderr}"


# -- workspace ---------------------------------------------------------------


def test_workspace_is_stateful_and_isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path))
    from muvid.footage.workspace import FootageWorkspace

    proj = FootageWorkspace.for_email("a@x.com").create_project("p", canvas="portrait")
    assert proj.canvas() == (1080, 1920)
    proj.save_alignments([FootageAlignment("A", 1.0, 0.9, 5.0, (1.0, 6.0))])
    assert proj.load_alignments()[0].clip_id == "A"
    # another user can't open it
    with pytest.raises(FileNotFoundError):
        FootageWorkspace.for_email("b@x.com").open_project("p")


# -- end-to-end align + assemble (ffmpeg + aligner) --------------------------


def _song(tmp_path) -> tuple[Path, np.ndarray]:
    from scipy.io import wavfile

    t = np.arange(int(20 * SR)) / SR
    x = np.zeros_like(t)
    for f0, f1 in [(180, 520), (440, 130), (700, 900), (110, 250)]:
        x += np.sin(2 * np.pi * (f0 + (f1 - f0) * (t / t[-1])) * t)
    x *= 0.6 + 0.4 * np.sin(2 * np.pi * 1.7 * t)
    x /= np.max(np.abs(x))
    p = tmp_path / "song.wav"
    wavfile.write(str(p), SR, (x * 32767).astype(np.int16))
    return p, x


def _clip(tmp_path, song, name, *, a, b, size="1280x720"):
    """A 'phone recording' of song[a:b]: the noisy segment muxed into a testsrc video."""
    from scipy.io import wavfile

    rng = np.random.default_rng(abs(hash(name)) % (2**32))
    seg = song[int(a * SR) : int(b * SR)]
    seg = seg + rng.normal(0, 0.1, len(seg))
    seg = seg / np.max(np.abs(seg))
    awav = tmp_path / f"{name}_a.wav"
    wavfile.write(str(awav), SR, (seg * 32767).astype(np.int16))
    out = tmp_path / f"{name}.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=size={size}:rate=30:duration={b - a}",
            "-i",
            str(awav),
            "-shortest",
            "-pix_fmt",
            "yuv420p",
            str(out),
        ],
        check=True,
    )
    return out


@needs_pipeline
def test_align_recovers_offsets_with_high_confidence(tmp_path, monkeypatch):
    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path))
    from muvid.footage.align import align_footage
    from muvid.footage.workspace import FootageWorkspace

    song_p, song = _song(tmp_path)
    ca = _clip(tmp_path, song, "A", a=1.0, b=11.0)
    cb = _clip(tmp_path, song, "B", a=8.0, b=19.0)
    proj = FootageWorkspace.for_email("u@x.com").create_project("p")
    proj.set_song(str(song_p), ext="wav")
    proj.add_clip("A", str(ca), ext="mp4")
    proj.add_clip("B", str(cb), ext="mp4")
    aligns = align_footage(
        str(proj.song_path()),
        list(proj.clip_paths().items()),
        song_duration=proj.song_duration(),
    )
    by = {a.clip_id: a for a in aligns}
    assert by["A"].offset_s == pytest.approx(1.0, abs=0.1)
    assert by["B"].offset_s == pytest.approx(8.0, abs=0.1)
    assert by["A"].confidence > 0.5 and by["B"].confidence > 0.5


@needs_pipeline
def test_full_assemble_from_a_strategy(tmp_path, monkeypatch):
    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path))
    from muvid.footage.align import align_footage
    from muvid.footage.assemble import assemble_music_video
    from muvid.footage.edl import derive_cuts, validate_edl
    from muvid.footage.strategy import select_edl
    from muvid.footage.workspace import FootageWorkspace

    song_p, song = _song(tmp_path)
    ca = _clip(tmp_path, song, "A", a=1.0, b=11.0)
    cb = _clip(tmp_path, song, "B", a=8.0, b=19.0, size="1080x1920")  # portrait
    proj = FootageWorkspace.for_email("u@x.com").create_project("p", canvas="landscape")
    proj.set_song(str(song_p), ext="wav")
    proj.add_clip("A", str(ca), ext="mp4")
    proj.add_clip("B", str(cb), ext="mp4")
    aligns = align_footage(
        str(proj.song_path()),
        list(proj.clip_paths().items()),
        song_duration=proj.song_duration(),
    )
    edl = validate_edl(
        select_edl("best_confidence", aligns, proj.song_duration()),
        aligns,
        proj.song_duration(),
    )
    cuts = derive_cuts(edl, aligns, proj.clip_paths())
    out = assemble_music_video(
        cuts,
        str(proj.song_path()),
        str(proj.new_render_dir("r") / "final.mp4"),
        canvas=(1280, 720),
    )
    assert out.exists()
    r = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=width,height,sample_rate,channels",
            "-of",
            "json",
            str(out),
        ],
        capture_output=True,
        text=True,
    )
    import json

    d = json.loads(r.stdout)
    assert float(d["format"]["duration"]) == pytest.approx(
        edl[-1].song_end - edl[0].song_start, abs=0.6
    )
    vs = [s for s in d["streams"] if "width" in s][0]
    assert (vs["width"], vs["height"]) == (
        1280,
        720,
    )  # fixed canvas, not the portrait clip
    # muvid#24 B3: the delivery contract must hold even though the SOURCE song here is
    # 44.1 kHz mono — 48 kHz stereo is the renderer's doing, not the input's.
    audio = [s for s in d["streams"] if "sample_rate" in s][0]
    assert (audio["sample_rate"], audio["channels"]) == ("48000", 2)


# -- tool surface ------------------------------------------------------------


def test_register_tools_includes_footage(tmp_path):
    pytest.importorskip("fastmcp")
    import muvid.mcp as mcp
    from fastmcp import FastMCP

    names = mcp.register_tools(FastMCP(name="t"), prefix="muvid_")
    assert "muvid_assemble_music_video" in names
    assert "muvid_align_footage" in names
    # muvid#22: the clip-lifecycle pair has a transport, not just a function.
    assert "muvid_list_music_video_projects" in names
    assert "muvid_remove_footage" in names
    assert len(names) == len(set(names))
    # The footage tools are ffmpeg-only and spend nothing. This used to assert the
    # GLOBAL `COSTED_TOOLS == []`, which stopped being true when the lyric-video
    # LLM director arrived — and was never this test's business anyway. The
    # partition invariant lives in test_mcp.py; what belongs here is that no
    # footage tool has quietly become costed.
    assert not (set(mcp.FOOTAGE_TOOLS) & set(mcp.COSTED_TOOLS))


def test_music_video_factory_round_trip(tmp_path, monkeypatch):
    import muvid.genre_music_video  # noqa: F401 — register the genre + factory

    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path))
    info = nw.create_genre_project(
        "music_video", "user@example.com", "proj-A", template="portrait"
    )
    assert info["project_id"] == "proj-A"
    assert info["canvas"] == "portrait"
    from muvid.footage.workspace import FootageWorkspace

    proj = FootageWorkspace.for_email("user@example.com").open_project("proj-A")
    assert proj.canvas() == (1080, 1920)


def test_validate_edl_range_and_positive_span():
    with pytest.raises(ValueError, match="non-positive"):
        validate_edl([EdlEntry(5, 5, "A")], _ALIGNS, 30.0)
    with pytest.raises(ValueError, match="outside"):
        validate_edl([EdlEntry(0, 40, "B")], _ALIGNS, 30.0)  # past song end (30)


def test_validate_edl_caps_entry_count(monkeypatch):
    import muvid.footage.edl as E

    monkeypatch.setattr(E, "MAX_EDL_ENTRIES", 3)
    many = [
        EdlEntry(i, i + 1, "A") for i in range(5)
    ]  # A covers 0-20, so 5 contiguous ok
    with pytest.raises(ValueError, match="cut limit"):
        E.validate_edl(many, _ALIGNS, 30.0)


def test_set_song_clears_stale_alignments(tmp_path, monkeypatch):
    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path))
    from muvid.footage.workspace import FootageWorkspace

    proj = FootageWorkspace.for_email("u@x.com").create_project("p")
    proj.save_alignments([FootageAlignment("A", 1.0, 0.9, 5.0, (1.0, 6.0))])
    assert proj.load_alignments()  # present
    song = tmp_path / "s.wav"
    song.write_bytes(b"RIFF")  # a stand-in file
    monkeypatch.setattr("muvid.footage.workspace._probe_duration", lambda p: 30.0)
    proj.set_song(str(song), ext="wav")
    assert proj.load_alignments() == []  # cleared — a new song invalidates offsets


def _fake_state(tmp_path, monkeypatch):
    """Build a project's on-disk state (song + one clip + alignment) WITHOUT ffmpeg."""
    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path))
    from muvid.footage.workspace import FootageWorkspace

    proj = FootageWorkspace.for_email("u@x.com").create_project("p")
    (proj.root / "song").mkdir()
    (proj.root / "song" / "song.wav").write_bytes(b"x")
    (proj.root / "clips").mkdir()
    (proj.root / "clips" / "A.mp4").write_bytes(b"x")
    m = proj.manifest()
    m.update(
        song="song.wav",
        song_duration=30.0,
        clips=[{"clip_id": "A", "file": "A.mp4", "name": "A"}],
    )
    proj._write_manifest(m)
    proj.save_alignments([FootageAlignment("A", 0.0, 0.9, 30.0, (0.0, 30.0))])
    return proj


def test_assemble_tool_auto_and_validation(tmp_path, monkeypatch):
    pytest.importorskip("fastmcp")
    from fastmcp.exceptions import ToolError

    import muvid.footage.assemble as A
    import muvid.mcp.footage_tools as ft
    import muvid.visualize as V
    from muvid.mcp.identity import use_email

    _fake_state(tmp_path, monkeypatch)
    monkeypatch.setattr(
        A,
        "assemble_music_video",
        lambda cuts, song, out, canvas, on_note=None: (
            Path(out).write_bytes(b"v"),
            Path(out),
        )[1],
    )
    monkeypatch.setattr(V, "verify_video", lambda *a, **k: [])
    monkeypatch.setattr(V, "failures", lambda c: [])
    monkeypatch.setattr(V, "report", lambda c: "ok")

    with use_email("u@x.com"):
        out = ft.assemble_music_video("p", strategy="best_confidence")
    assert out["strategy"] == "best_confidence" and out["ok"] is True
    assert Path(out["video"]).exists()
    # an invalid explicit EDL surfaces as a clean ToolError (not a raw ValueError)
    with use_email("u@x.com"), pytest.raises(ToolError, match="valid edit"):
        ft.assemble_music_video(
            "p", edl=[{"song_start": 0, "song_end": 40, "clip_id": "A"}]
        )


def test_footage_tools_reject_another_users_project(tmp_path, monkeypatch):
    pytest.importorskip("fastmcp")
    from fastmcp.exceptions import ToolError

    import muvid.mcp.footage_tools as ft
    from muvid.footage.workspace import FootageWorkspace
    from muvid.mcp.identity import use_email

    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path))
    FootageWorkspace.for_email("owner@x.com").create_project("p")
    with use_email("intruder@x.com"):
        with pytest.raises(ToolError, match="no such project"):
            ft.footage_status("p")
        with pytest.raises(ToolError, match="no such project"):
            ft.align_footage("p")


def test_set_song_duration_cap(tmp_path, monkeypatch):
    pytest.importorskip("fastmcp")
    from fastmcp.exceptions import ToolError

    import muvid.mcp.footage_tools as ft
    from muvid.footage.workspace import FootageWorkspace
    from muvid.mcp import _fetch
    from muvid.mcp.identity import use_email

    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path))
    FootageWorkspace.for_email("u@x.com").create_project("p")
    monkeypatch.setattr(ft, "_SONG_MAX_DURATION_S", 1)
    monkeypatch.setattr(
        _fetch,
        "fetch_to_file_streaming",
        lambda url, dest, *, max_bytes, expect_kind="": (
            Path(dest).write_bytes(b"x"),
            Path(dest),
        )[1],
    )
    monkeypatch.setattr(ft, "_duration", lambda p: 999.0)
    with use_email("u@x.com"), pytest.raises(ToolError, match="limit is exceeded"):
        ft.set_song("p", url="https://example.com/song.mp3")


def test_add_footage_stores_the_clip_without_samefile_error(tmp_path, monkeypatch):
    # Regression: add_footage fetches into a tempdir then add_clip copies into clips/ —
    # previously both used the same path → shutil.SameFileError on every real upload.
    pytest.importorskip("fastmcp")
    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path))
    import muvid.mcp.footage_tools as ft
    from muvid.footage.workspace import FootageWorkspace
    from muvid.mcp import _fetch
    from muvid.mcp.identity import use_email

    monkeypatch.setattr(
        _fetch,
        "fetch_to_file_streaming",
        lambda url, dest, *, max_bytes, expect_kind="": (
            Path(dest).write_bytes(b"video-bytes"),
            Path(dest),
        )[1],
    )
    monkeypatch.setattr(ft, "_duration", lambda p: 10.0)
    proj = FootageWorkspace.for_email("u@x.com").create_project("p")
    with use_email("u@x.com"):
        out = ft.add_footage("p", url="https://example.com/clip.mp4", name="phone A")
    cid = out["clip_id"]
    stored = proj.clip_paths()
    assert cid in stored and Path(stored[cid]).read_bytes() == b"video-bytes"
    assert Path(stored[cid]).suffix == ".mp4"


def test_assemble_pins_the_delivery_audio_contract_in_its_args(monkeypatch):
    # muvid#24 B3: 48 kHz / 2ch / no edit lists must be properties of the RENDERER.
    # Without -ar/-ac the aac encoder inherits the master's rate/channels, so the verify
    # verdict silently depends on which song the user brought.
    import muvid.visualize.ffmpeg as F
    from muvid.footage.assemble import assemble_music_video

    calls = []
    monkeypatch.setattr(F, "require_ffmpeg", lambda *a, **k: None)
    monkeypatch.setattr(
        F, "probe", lambda *a, **k: {}
    )  # un-probeable song → encode path
    monkeypatch.setattr(F, "run_ffmpeg", lambda args, **k: calls.append(args))
    assemble_music_video(
        [AssemblyCut(0.0, 5.0, "A", 0.0, "/tmp/a.mp4")],
        "/tmp/song.wav",
        "/tmp/out/final.mp4",
    )
    args = calls[-1]  # the mux pass — where audio + container flags live
    for flag, value in [("-ar", "48000"), ("-ac", "2"), ("-use_editlist", "0")]:
        i = args.index(flag)
        assert args[i + 1] == value, (flag, args[i : i + 2])


def test_realign_with_unchanged_offsets_keeps_the_scores(tmp_path, monkeypatch):
    # muvid#24 B4: a no-op re-align must not destroy the most expensive artifact in the
    # pipeline. Only an alignment whose fingerprint moved invalidates persisted scores.
    pytest.importorskip("fastmcp")
    import muvid.footage.align as AL
    import muvid.mcp.footage_tools as ft
    from muvid.mcp.identity import use_email

    proj = _fake_state(tmp_path, monkeypatch)
    scores = proj.root / "scores"
    scores.mkdir()
    sentinel = scores / "A.npz"
    sentinel.write_bytes(b"expensive")

    aligned = [FootageAlignment("A", 0.0, 0.9, 30.0, (0.0, 30.0))]
    monkeypatch.setattr(AL, "align_footage", lambda *a, **k: aligned)
    with use_email("u@x.com"):
        ft.align_footage("p")
    assert sentinel.exists(), "same offsets — scores must survive the re-align"

    moved = [FootageAlignment("A", 1.5, 0.9, 30.0, (1.5, 30.0))]
    monkeypatch.setattr(AL, "align_footage", lambda *a, **k: moved)
    # an unchanged re-align is now answered from the cache (muvid#17), so the clip's
    # bytes change for the aligner to run again
    (proj.root / "clips" / "A.mp4").write_bytes(b"xy")
    with use_email("u@x.com"):
        ft.align_footage("p")
    assert not sentinel.exists(), "offsets moved — stale scores must be invalidated"


def test_assemble_meta_edl_round_trips_at_full_precision(tmp_path, monkeypatch):
    # muvid#21 item 3: meta['edl'] must feed straight back as edl= and reproduce the same
    # cut. round(x, 2) perturbed boundaries past validate_edl's 1 ms tolerance.
    pytest.importorskip("fastmcp")
    import muvid.footage.assemble as A
    import muvid.mcp.footage_tools as ft
    import muvid.visualize as V
    from muvid.mcp.identity import use_email

    _fake_state(tmp_path, monkeypatch)
    monkeypatch.setattr(
        A,
        "assemble_music_video",
        lambda cuts, song, out, canvas, on_note=None: (
            Path(out).write_bytes(b"v"),
            Path(out),
        )[1],
    )
    monkeypatch.setattr(V, "verify_video", lambda *a, **k: [])
    monkeypatch.setattr(V, "failures", lambda c: [])
    monkeypatch.setattr(V, "report", lambda c: "ok")

    edl = [
        {"song_start": 0.0, "song_end": 10.123456789, "clip_id": "A"},
        {"song_start": 10.123456789, "song_end": 30.0, "clip_id": "A"},
    ]
    with use_email("u@x.com"):
        meta = ft.assemble_music_video("p", edl=edl)
        assert meta["edl"] == edl  # byte-for-byte the caller's precision, not 2 dp
        again = ft.assemble_music_video("p", edl=meta["edl"])  # must not raise
    assert again["edl"] == edl


def test_confidence_threshold_is_calibrated_for_the_clean_master_regime(
    tmp_path, monkeypatch
):
    """muvid#15: the gate must separate real clips from unrelated ones on the numbers the
    connector actually sees — a studio master vs one phone in a room.

    The confidences below are the MEASURED values from the real 6-clip shoot (issue #15's
    table, envelope feature, ffmpeg-decode path). Under the old 0.3 default, five of six
    correct alignments were flagged suspect; the calibrated default must flag ONLY the
    clip that is genuinely unrelated material.
    """
    pytest.importorskip("fastmcp")
    import muvid.footage.align as AL
    import muvid.mcp.footage_tools as ft
    from muvid.mcp.identity import use_email

    proj = _fake_state(tmp_path, monkeypatch)
    m = proj.manifest()
    measured = {  # clip_id -> (offset, confidence): the real shoot, muvid#15
        "A": (-1.20, 0.603),
        "B": (-2.41, 0.474),
        "C": (-2.41, 0.341),
        "D": (-2.75, 0.300),
        "E": (
            -2.34,
            0.173,
        ),  # correctly aligned (offset inside the cluster), weak score
        "F": (+76.65, 0.021),  # a different take — the one genuine outlier
    }
    m["clips"] = [{"clip_id": c, "file": "A.mp4", "name": c} for c in measured]
    proj._write_manifest(m)
    aligned = [
        FootageAlignment(c, off, conf, 30.0, (0.0, 30.0))
        for c, (off, conf) in measured.items()
    ]
    monkeypatch.setattr(AL, "align_footage", lambda *a, **k: aligned)
    with use_email("u@x.com"):
        out = ft.align_footage("p")
    flagged = {d["clip_id"] for d in out["low_confidence"]}
    assert flagged == {"F"}, (
        f"the gate flagged {sorted(flagged)} — it must flag exactly the unrelated clip, "
        f"not correctly-aligned footage (threshold {out['confidence_threshold']})"
    )
    # And the response says what produced the number and what it was judged against.
    assert out["confidence_metric"] and out["confidence_threshold"] == 0.1
    # The outlier is ALSO named by offset consensus — the evidence a per-clip score
    # cannot give (five clips within 1.6 s; F sits 79 s away).
    assert [o["clip_id"] for o in out["offset_consensus"]["outliers"]] == ["F"]


def test_add_footage_enforces_the_clip_cap(tmp_path, monkeypatch):
    pytest.importorskip("fastmcp")
    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path))
    import muvid.mcp.footage_tools as ft
    from fastmcp.exceptions import ToolError
    from muvid.footage.workspace import FootageWorkspace
    from muvid.mcp.identity import use_email

    monkeypatch.setattr(ft, "_MAX_CLIPS", 1)
    proj = FootageWorkspace.for_email("u@x.com").create_project("p")
    (tmp_path / "x").write_bytes(b"\x00")  # a source file for the pre-fill copy
    proj.add_clip("existing", str(tmp_path / "x"), ext="mp4")  # pre-fill to the cap
    with use_email("u@x.com"), pytest.raises(ToolError, match=r"most videos it can \(1 of 1\)"):
        ft.add_footage("p", url="https://example.com/clip.mp4")


# -- clip lifecycle: remove_footage + list_music_video_projects (muvid#22) ----


def _add_fake_clip(proj, clip_id: str, *, ext: str = "mp4", name: str = "") -> None:
    """A second clip on a ``_fake_state`` project, still without ffmpeg."""
    (proj.root / "clips" / f"{clip_id}.{ext}").write_bytes(b"x")
    m = proj.manifest()
    m["clips"].append(
        {"clip_id": clip_id, "file": f"{clip_id}.{ext}", "name": name or clip_id}
    )
    proj._write_manifest(m)


def test_workspace_remove_clip_drops_file_manifest_alignment_and_scores(
    tmp_path, monkeypatch
):
    """The on-disk half of muvid#22, at the workspace level.

    The acceptance criterion is "removing a clip invalidates the alignment
    artifact"; the scores go with it because they are keyed on that alignment's
    fingerprint — the same pair ``set_song`` drops, for the same reason.
    """
    proj = _fake_state(tmp_path, monkeypatch)
    _add_fake_clip(proj, "B", ext="mov", name="phone B")
    scores = proj.root / "scores"
    scores.mkdir()
    (scores / "A.npz").write_bytes(b"expensive")
    assert proj.load_alignments() and (proj.root / "alignments.json").exists()

    with pytest.raises(KeyError):
        proj.remove_clip("nope")
    # A refusal is not a partial removal: nothing moved.
    assert (proj.root / "alignments.json").exists() and scores.exists()
    assert {c["clip_id"] for c in proj.list_clips()} == {"A", "B"}

    out = proj.remove_clip("B")
    assert out == {
        "clip_id": "B",
        "name": "phone B",
        "files": ["B.mov"],
        "alignment_invalidated": True,
        "scores_invalidated": True,
    }
    assert not (proj.root / "clips" / "B.mov").exists()
    assert (proj.root / "clips" / "A.mp4").exists(), "only the named clip goes"
    assert proj.list_clips() == [{"clip_id": "A", "name": "A"}]
    assert proj.clip_paths() == {"A": str(proj.root / "clips" / "A.mp4")}
    assert proj.load_alignments() == [], "removal invalidates the alignment"
    assert not (proj.root / "alignments.json").exists()
    assert not scores.exists(), "and the score tensor keyed on it"

    # Removing the last clip, with nothing left to invalidate, says so honestly.
    out = proj.remove_clip("A")
    assert out["alignment_invalidated"] is False and out["scores_invalidated"] is False
    assert proj.list_clips() == [] and proj.manifest()["clips"] == []


def test_remove_footage_refuses_an_unknown_clip_naming_the_known_ones(
    tmp_path, monkeypatch
):
    pytest.importorskip("fastmcp")
    from fastmcp.exceptions import ToolError

    import muvid.mcp.footage_tools as ft
    from muvid.mcp.identity import use_email

    proj = _fake_state(tmp_path, monkeypatch)
    _add_fake_clip(proj, "B", name="phone B")
    with use_email("u@x.com"), pytest.raises(ToolError) as ei:
        ft.remove_footage("p", clip_id="zz")
    msg = str(ei.value)
    assert "unknown clip_id 'zz'" in msg
    assert "A" in msg and "B (phone B)" in msg, msg
    # The refusal changed nothing: clips, files and the alignment are all still there.
    assert {c["clip_id"] for c in proj.list_clips()} == {"A", "B"}
    assert (proj.root / "clips" / "A.mp4").exists()
    assert proj.load_alignments(), "an unknown id must not invalidate anything"

    # Another caller's project is "no such project", never a clip listing.
    with use_email("intruder@x.com"), pytest.raises(ToolError, match="no such project"):
        ft.remove_footage("p", clip_id="A")

    # A project with no clips says what to do instead of listing nothing.
    from muvid.footage.workspace import FootageWorkspace

    FootageWorkspace.for_email("u@x.com").create_project("empty")
    with use_email("u@x.com"), pytest.raises(ToolError, match="has no clips"):
        ft.remove_footage("empty", clip_id="A")


def test_remove_footage_tool_deletes_the_clip_and_invalidates_alignment(
    tmp_path, monkeypatch
):
    pytest.importorskip("fastmcp")
    import muvid.mcp.footage_tools as ft
    from muvid.mcp.identity import use_email

    proj = _fake_state(tmp_path, monkeypatch)
    _add_fake_clip(proj, "B", name="phone B")
    (proj.root / "scores").mkdir()
    (proj.root / "scores" / "A.npz").write_bytes(b"expensive")

    with use_email("u@x.com"):
        out = ft.remove_footage("p", clip_id="A")
        status = ft.footage_status("p")
    assert out == {
        "project_id": "p",
        "removed": {"clip_id": "A", "name": "A"},
        "clips": [{"clip_id": "B", "name": "phone B"}],
        "alignment_invalidated": True,
        "scores_invalidated": True,
    }
    assert not (proj.root / "clips" / "A.mp4").exists()
    assert (proj.root / "clips" / "B.mp4").exists()
    # What the caller sees next: the clip is gone AND the project reads as unaligned,
    # so the next action (align_footage) is visible rather than a stale offset.
    assert status["clips"] == [{"clip_id": "B", "name": "phone B"}]
    assert status["aligned"] == []
    assert not (proj.root / "scores").exists()


def test_list_music_video_projects_recovers_a_lost_project_id(tmp_path, monkeypatch):
    """muvid#22 acceptance: a caller can list their music_video projects, and the row
    says where each one is in the workflow — so the next call reads off the listing."""
    pytest.importorskip("fastmcp")
    import muvid.mcp.footage_tools as ft
    from muvid.footage.workspace import FootageWorkspace
    from muvid.mcp.identity import use_email

    with use_email("nobody@x.com"):
        assert ft.list_music_video_projects() == {"projects": []}

    proj = _fake_state(tmp_path, monkeypatch)  # u@x.com / "p": song + clip A + aligned
    proj.new_render_dir("r1")
    proj.write_render_meta("r1", {"render_id": "r1"})
    FootageWorkspace.for_email("u@x.com").create_project("q", title="Bare")
    FootageWorkspace.for_email("other@x.com").create_project("theirs")

    with use_email("u@x.com"):
        rows = ft.list_music_video_projects()["projects"]
    by = {r["project_id"]: r for r in rows}
    assert set(by) == {"p", "q"}, "only the caller's projects, both of them"
    assert by["p"]["title"] == "p"
    assert by["p"]["has_song"] is True
    assert by["p"]["n_clips"] == 1
    assert by["p"]["aligned"] is True
    assert by["p"]["n_renders"] == 1
    assert by["q"] == {
        "project_id": "q",
        "title": "Bare",
        "has_song": False,
        "n_clips": 0,
        "aligned": False,
        "n_renders": 0,
        "created": by["q"]["created"],
        "modified": by["q"]["modified"],
    }
    assert by["q"]["created"] is not None and by["q"]["modified"] is not None

    # `aligned` is a claim about the clip SET: a clip added after align_footage has no
    # offset, so the row must flip to false until a re-align covers it.
    _add_fake_clip(proj, "B")
    with use_email("u@x.com"):
        row = {r["project_id"]: r for r in ft.list_music_video_projects()["projects"]}
    assert row["p"]["n_clips"] == 2 and row["p"]["aligned"] is False

    # Scoping is the authorization model: the other caller sees only their own.
    with use_email("other@x.com"):
        theirs = ft.list_music_video_projects()["projects"]
    assert [r["project_id"] for r in theirs] == ["theirs"]


def test_list_clips_surfaces_picture_duration_only_when_recorded(tmp_path):
    """muvid#367: the row carries the manifest's picture_duration; absent stays absent."""
    from muvid.footage.workspace import MusicVideoFootageProject as FootagePaths

    class _P(FootagePaths):
        def __init__(self, clips):
            self._clips = clips

        def manifest(self):
            return {"clips": self._clips}

    rows = _P(
        [
            {"clip_id": "A", "picture_duration": 12.5},
            {"clip_id": "B"},
        ]
    ).list_clips()
    assert rows[0]["picture_duration"] == 12.5
    assert "picture_duration" not in rows[1]


# -- parameterised strategy keys (muvid#20 item 6) ---------------------------


def test_round_robin_rotates_the_covering_clips_every_shot():
    edl = S.select_edl("round_robin:3", _ALIGNS, 30.0)
    validate_edl(edl, _ALIGNS, 30.0)
    ids = [e.clip_id for e in edl]
    assert ids[0] == "A"  # starts on the first covering clip
    # a rotation never stays: each shot is another camera than the one before it, and
    # where A, B and C all cover (12-18) it steps through them one shot at a time
    assert all(x.clip_id != y.clip_id for x, y in zip(edl, edl[1:]))
    inside = [e for e in edl if e.song_start >= 12.0 - 1e-6 and e.song_end <= 18.0 + 1e-6]
    assert [e.clip_id for e in inside] == ["B", "C"] and all(e.song_end - e.song_start <= 3.0 + 1e-6 for e in inside)
    assert {e.clip_id for e in edl} == {"A", "B", "C"}
    # the plain key is the same strategy at its default shot length, and is listed
    assert "round_robin" in S.list_strategies()
    validate_edl(S.select_edl("round_robin", _ALIGNS, 30.0), _ALIGNS, 30.0)


def test_round_robin_is_deterministic_and_keeps_trust_first():
    assert S.select_edl("round_robin:2", _ALIGNS, 30.0) == S.select_edl("round_robin:2", _ALIGNS, 30.0)
    unvouched = [
        FootageAlignment("A", 0.0, 0.9, 30.0, (0.0, 30.0)),
        FootageAlignment("B", 0.0, 0.9, 30.0, (0.0, 30.0), reliable=False),
    ]
    assert {e.clip_id for e in S.select_edl("round_robin:3", unvouched, 30.0)} == {"A"}


def test_prefer_clip_shows_the_clip_where_it_covers_and_best_elsewhere():
    edl = S.select_edl("prefer_clip:B", _ALIGNS, 30.0)
    validate_edl(edl, _ALIGNS, 30.0)
    for e in edl:
        if e.song_start >= 8.0 - 1e-6:  # B covers 8-30
            assert e.clip_id == "B"
        else:
            assert e.clip_id == "A"  # elsewhere: the best-aligned that covers


def test_prefer_clip_refuses_an_unknown_clip_naming_the_known_ones():
    with pytest.raises(ValueError, match=r"no clip 'Z'.*\['A', 'B', 'C'\]"):
        S.select_edl("prefer_clip:Z", _ALIGNS, 30.0)


def test_a_parameterised_key_needs_its_parameter_and_a_good_one():
    with pytest.raises(ValueError, match=r"prefer_clip:<clip_id>"):
        S.resolve_strategy("prefer_clip:")
    with pytest.raises(ValueError, match="seconds per shot"):
        S.resolve_strategy("round_robin:fast")
    with pytest.raises(ValueError, match="above zero"):
        S.resolve_strategy("round_robin:0")
    with pytest.raises(KeyError, match="prefer_clip:<clip_id>"):  # the error lists the forms
        S.resolve_strategy("nope:x")


def test_parameterised_keys_are_listed_and_titled():
    from muvid.footage import service

    out = service.strategies()
    assert out["parameterised"]["prefer_clip"] == "prefer_clip:<clip_id>"
    assert S.strategy_title("prefer_clip:cam2") == "Prefer cam2"
    assert S.strategy_title("round_robin:3") == "Rotate through the videos every 3 s"
    assert S.strategy_title("round_robin") == "Rotate through the videos"
    assert set(out["titles"]) == set(out["strategies"])  # plain keys only


def test_register_parameterised_strategy_is_open_for_a_third_party():
    S.register_parameterised_strategy(
        "_only_clip", lambda arg: (lambda aligns, dur: [EdlEntry(0.0, dur, arg)]), parameter="<id>"
    )
    assert S.select_edl("_only_clip:A", _ALIGNS, 30.0)[0].clip_id == "A"
    with pytest.raises(ValueError):
        S.register_parameterised_strategy("bad:prefix", lambda a: None, parameter="<x>")
