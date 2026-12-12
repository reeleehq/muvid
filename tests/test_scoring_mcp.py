"""Tests for the scoring MCP tools: registration (light) + the async job flow (gated).

The job flow needs the core tier (ffmpeg + cv2 + librosa) and nw.jobs; it exercises
score_footage → footage_score_status (long-poll) → footage_scores → assemble weighted.
"""

from __future__ import annotations

import importlib.util
import json
import time
import shutil
import subprocess

import numpy as np
import pytest

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
HAS_CV2 = importlib.util.find_spec("cv2") is not None
HAS_LIBROSA = importlib.util.find_spec("librosa") is not None
HAS_NW = importlib.util.find_spec("nw") is not None
core = pytest.mark.skipif(
    not (HAS_FFMPEG and HAS_CV2 and HAS_LIBROSA and HAS_NW),
    reason="needs ffmpeg + cv2 + librosa + nw (scoring job)",
)
SR = 44100


def test_register_tools_includes_scoring():
    pytest.importorskip("fastmcp")
    import muvid.mcp as mcp
    from fastmcp import FastMCP

    names = mcp.register_tools(FastMCP(name="t"), prefix="muvid_")
    for t in (
        "muvid_score_footage",
        "muvid_footage_score_status",
        "muvid_footage_scores",
    ):
        assert t in names
    assert len(names) == len(set(names))  # no dup names
    # The scoring tools are ffmpeg-only and spend nothing. This used to assert the
    # GLOBAL `COSTED_TOOLS == []`, which stopped being true when the lyric-video
    # LLM director arrived — and was never this test's business anyway. The
    # partition invariant lives in test_mcp.py; what belongs here is that no
    # scoring tool has quietly become costed.
    assert not (set(mcp.SCORING_TOOLS) & set(mcp.COSTED_TOOLS))


def test_scoring_tools_reject_missing_prereqs(tmp_path, monkeypatch):
    pytest.importorskip("fastmcp")
    pytest.importorskip("nw")
    from fastmcp.exceptions import ToolError

    import muvid.mcp.scoring_tools as st
    from muvid.footage.workspace import FootageWorkspace
    from muvid.mcp.identity import use_email

    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path))
    FootageWorkspace.for_email("u@x.com").create_project("p")
    with use_email("u@x.com"):
        with pytest.raises(ToolError, match="no song"):
            st.score_footage("p")
        with pytest.raises(ToolError, match="no scores yet"):
            st.footage_scores("p")


def _song(tmp_path, dur=6.0):
    from scipy.io import wavfile

    t = np.arange(int(dur * SR)) / SR
    x = np.sin(2 * np.pi * 220 * t) + np.sin(2 * np.pi * 440 * t)
    x *= 0.5 + 0.5 * (np.sin(2 * np.pi * 2.0 * t) > 0.6)
    x /= np.max(np.abs(x))
    p = tmp_path / "song.wav"
    wavfile.write(str(p), SR, (x * 32767).astype(np.int16))
    return p, x


def _clip(tmp_path, song, name, *, a, b, pattern="testsrc"):
    from scipy.io import wavfile

    seg = song[int(a * SR) : int(b * SR)]
    awav = tmp_path / f"{name}_a.wav"
    wavfile.write(str(awav), SR, (seg / np.max(np.abs(seg)) * 32767).astype(np.int16))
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
            f"{pattern}=size=320x240:rate=25:duration={b - a}",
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


@core
def test_score_job_flow_and_weighted_assemble(tmp_path, monkeypatch):
    pytest.importorskip("fastmcp")
    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("MUVID_SCORING_ENABLE_LIPSYNC", "0")

    import muvid.footage.assemble as A
    import muvid.mcp.footage_tools as ft
    import muvid.mcp.scoring_tools as st
    import muvid.visualize as V
    from muvid.footage.align import align_footage
    from muvid.footage.workspace import FootageWorkspace
    from muvid.mcp.identity import use_email

    song_p, song = _song(tmp_path)
    ca = _clip(tmp_path, song, "A", a=0.0, b=6.0)
    cb = _clip(tmp_path, song, "B", a=0.0, b=6.0, pattern="testsrc2")
    proj = FootageWorkspace.for_email("u@x.com").create_project("p")
    proj.set_song(str(song_p), ext="wav")
    proj.add_clip("A", str(ca), ext="mp4")
    proj.add_clip("B", str(cb), ext="mp4")
    aligns = align_footage(
        str(proj.song_path()),
        list(proj.clip_paths().items()),
        song_duration=proj.song_duration(),
    )
    proj.save_alignments(aligns)

    with use_email("u@x.com"):
        started = st.score_footage("p")
        assert "job_id" in started
        status = st.footage_score_status("p", job_id=started["job_id"], wait_s=25)
        assert status["status"] == "succeeded", status
        # summary (no clip_id) is bounded
        summary = st.footage_scores("p")
        assert "motion_beat_bas" in summary["metrics"]
        assert "selection_margin" in summary
        # muvid#291: the words a screen shows, for exactly the metrics measured
        words = summary["metric_words"]
        assert set(words) <= set(summary["metrics"])
        assert words["motion_beat_bas"]["title"] == "Moves on the beat"
        # per-clip detail: values are null-masked (NaN never on the wire)
        detail = st.footage_scores("p", clip_id="A")
        vals = detail["metrics"]["sharpness"]["values"]
        assert all(v is None or isinstance(v, float) for v in vals)

        # weighted assemble reads the persisted scores (stub the ffmpeg render).
        monkeypatch.setattr(
            A,
            "assemble_music_video",
            lambda cuts, s, out, canvas, on_note=None: (
                __import__("pathlib").Path(out).write_bytes(b"v"),
                __import__("pathlib").Path(out),
            )[1],
        )
        monkeypatch.setattr(V, "verify_video", lambda *a, **k: [])
        monkeypatch.setattr(V, "failures", lambda c: [])
        monkeypatch.setattr(V, "report", lambda c: "ok")
        # `allow_unreliable` because the gate is RIGHT to refuse this fixture, and it is
        # worth knowing why rather than treating the flag as boilerplate. `_song` gates
        # two tones with a 2 Hz square, so the audio is a pulse train that repeats every
        # 0.5 s; the clips are `song[0:6]`, whose true offset is 0.0. Measured, both land
        # on **-1.0 s** — exactly two gate periods out, a repeat — at confidence 0.9989
        # and support 0.49994, a hair under the ballot-only ceiling. That is muvid#59's
        # own failure mode in miniature: a self-similar reference where the correlation
        # ties at musical periods, a near-perfect coefficient on the wrong answer, and a
        # graded vote that declines to vouch for it. This test is about the scoring job
        # and the weighted strategy, so it opts in — but it is opting in to a KNOWN-WRONG
        # offset, not to a good one the gate happens to distrust.
        out = ft.assemble_music_video(
            "p", strategy="weighted", preset="energetic", allow_unreliable=True
        )
        assert out["strategy"] == "weighted" and out["ok"] is True


@core
def test_weighted_assemble_without_scores_is_a_clean_error(tmp_path, monkeypatch):
    pytest.importorskip("fastmcp")
    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path))
    from fastmcp.exceptions import ToolError

    import muvid.mcp.footage_tools as ft
    from muvid.footage.align import align_footage
    from muvid.footage.workspace import FootageWorkspace
    from muvid.mcp.identity import use_email

    song_p, song = _song(tmp_path)
    ca = _clip(tmp_path, song, "A", a=0.0, b=6.0)
    proj = FootageWorkspace.for_email("u@x.com").create_project("p")
    proj.set_song(str(song_p), ext="wav")
    proj.add_clip("A", str(ca), ext="mp4")
    proj.save_alignments(
        align_footage(
            str(proj.song_path()),
            list(proj.clip_paths().items()),
            song_duration=proj.song_duration(),
        )
    )
    with (
        use_email("u@x.com"),
        pytest.raises(ToolError, match="scoring first|valid edit"),
    ):
        ft.assemble_music_video("p", strategy="weighted")


def test_status_without_job_id_reads_the_newest_scoring_job(tmp_path, monkeypatch):
    """muvid#264 / #297: the status without a ``job_id`` is nw's newest scoring job —
    never another kind's, and still found once the run is archived (``list_jobs``
    stops listing it 30 days after it ends, nw#169)."""
    pytest.importorskip("fastmcp")
    pytest.importorskip("nw")
    from nw import jobs as nw_jobs

    import muvid.mcp.scoring_tools as st
    from muvid.footage import service
    from muvid.footage.workspace import FootageWorkspace, MusicVideoFootageProject
    from muvid.mcp.identity import use_email

    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(service, "require_scorable", lambda fp, metrics=None: [])
    monkeypatch.setattr(service, "run_scoring", lambda fp, **kw: {"scored": True})
    monkeypatch.setattr(MusicVideoFootageProject, "song_hash", lambda self: "h")
    proj = FootageWorkspace.for_email("u@x.com").create_project("p")

    def finished(job_id):
        return st.footage_score_status("p", job_id=job_id, wait_s=25)["status"]

    with use_email("u@x.com"):
        first = st.score_footage("p")["job_id"]
        assert finished(first) == "succeeded"
        newer = st.score_footage("p", hop_s=0.2)["job_id"]
        assert newer != first and finished(newer) == "succeeded"
        other = nw_jobs.enqueue(
            proj, "other.kind", {}, dispatch={"other.kind": lambda *a, **k: {}}
        ).job_id  # a newer job of another kind is not the scoring job
        # let it settle first: on Windows, reading a job record nw is replacing that
        # instant is a sharing violation nw does not retry yet (reeleehq/nw#225)
        deadline = time.monotonic() + 25
        while nw_jobs.get_job(proj, other).status not in {"succeeded", "failed"}:
            assert time.monotonic() < deadline
            time.sleep(0.1)
        assert st.footage_score_status("p")["job_id"] == newer
        # an old build's record is ignored, even naming the older run
        (proj.root / "score_job.json").write_text(json.dumps({"job_id": first}))
        assert st.footage_score_status("p")["job_id"] == newer

        nw_jobs.archive_finished_runs(
            proj, config=nw_jobs.JobsConfig(index_retention_s=0, heartbeat_stale_s=0)
        )
        assert not [j for j in nw_jobs.list_jobs(proj) if j.kind == st._SCORE_KIND]
        assert st.footage_score_status("p")["job_id"] == newer
        # and score_footage no longer writes one
        assert json.loads((proj.root / "score_job.json").read_text()) == {"job_id": first}


@pytest.mark.parametrize("caller, expected", [("Ann@X.com", "ann@x.com"), (None, None)])
def test_a_scoring_job_records_who_submitted_it(monkeypatch, caller, expected):
    """muvid#451: the verified caller goes to ``nw.jobs.enqueue`` as ``submitted_by``;
    without one it is None, as before."""
    pytest.importorskip("fastmcp")
    pytest.importorskip("nw")
    from types import SimpleNamespace

    import muvid.footage.scoring.grid as grid
    import muvid.mcp.scoring_tools as st
    from muvid.mcp.identity import use_email
    from nw import jobs as nw_jobs

    seen = {}

    def fake_enqueue(project, kind, params, **kw):
        seen.update(kw)
        return SimpleNamespace(job_id="j", status="queued")

    proj = SimpleNamespace(root="/p", song_hash=lambda: "h")
    monkeypatch.setattr(st, "_open", lambda project_id: proj)
    monkeypatch.setattr(st.service, "require_scorable", lambda p, metrics=None: [])
    monkeypatch.setattr(grid, "align_fingerprint", lambda aligns: "fp")
    monkeypatch.setattr(nw_jobs, "enqueue", fake_enqueue)
    if caller:
        with use_email(caller):
            st.score_footage("p")
    else:
        monkeypatch.setattr("muvid.mcp.identity.token_email", lambda: None)
        st.score_footage("p")
    assert seen["submitted_by"] == expected
