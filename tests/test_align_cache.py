"""``service.align`` skips the aligner when nothing it depends on changed (muvid#17 item 1)."""

from __future__ import annotations

import pytest

import muvid.footage.align as AL
from muvid.footage import service
from muvid.footage.edl import FootageAlignment
from muvid.footage.workspace import FootageWorkspace


@pytest.fixture
def proj(tmp_path, monkeypatch):
    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path))
    p = FootageWorkspace.for_email("u@x.com").create_project("p")
    for sub in ("song", "clips"):
        (p.root / sub).mkdir()
    (p.root / "song" / "song.wav").write_bytes(b"song-1")
    (p.root / "clips" / "A.mp4").write_bytes(b"clip-A")
    (p.root / "clips" / "B.mp4").write_bytes(b"clip-B")
    m = p.manifest()
    m.update(
        song="song.wav",
        song_duration=30.0,
        song_hash=None,
        clips=[
            {"clip_id": "A", "file": "A.mp4", "name": "A"},
            {"clip_id": "B", "file": "B.mp4", "name": "B"},
        ],
    )
    p._write_manifest(m)
    return p


@pytest.fixture
def aligner(monkeypatch):
    calls = []

    def fake(song, clips, **k):
        calls.append([cid for cid, _ in clips])
        return [FootageAlignment(cid, 0.0, 0.9, 30.0, (0.0, 30.0)) for cid, _ in clips]

    monkeypatch.setattr(AL, "align_footage", fake)
    return calls


def test_an_unchanged_second_call_measures_nothing_and_says_so(proj, aligner):
    first = service.align(proj)
    second = service.align(proj)
    assert (first["cached"], second["cached"]) == (False, True)
    assert len(aligner) == 1
    assert second["alignments"] == first["alignments"]


def test_force_measures_anyway(proj, aligner):
    service.align(proj)
    assert service._align_run(proj, force=True)["cached"] is False
    assert len(aligner) == 2


def test_replacing_the_song_invalidates(proj, aligner):
    service.align(proj)
    (proj.root / "song" / "song.wav").write_bytes(b"song-2")
    m = proj.manifest()
    m["song_hash"] = None
    proj._write_manifest(m)
    assert service.align(proj)["cached"] is False
    assert len(aligner) == 2


def test_changing_a_clips_bytes_under_a_stable_id_invalidates(proj, aligner):
    service.align(proj)
    (proj.root / "clips" / "A.mp4").write_bytes(b"clip-A-but-different")
    assert service.align(proj)["cached"] is False
    assert len(aligner) == 2


def test_changing_a_parameter_invalidates(proj, aligner, monkeypatch):
    service.align(proj)
    monkeypatch.setattr(service, "MIN_SUPPORT", service.MIN_SUPPORT + 0.1)
    assert service.align(proj)["cached"] is False


def test_an_old_project_without_the_cache_is_recomputed_once(proj, aligner):
    service.align(proj)
    (proj.root / "alignment-cache.json").unlink()
    assert service.align(proj)["cached"] is False
    assert service.align(proj)["cached"] is True
    assert len(aligner) == 2


def test_a_hand_placement_in_between_is_a_miss(proj, aligner):
    service.align(proj)
    # what ``set_offset`` leaves behind (it probes real media, which this fixture lacks)
    kept = [a for a in proj.load_alignments() if a.clip_id != "A"]
    proj.save_alignments(
        [FootageAlignment("A", 2.0, 1.0, 30.0, (2.0, 30.0), source="declared")] + kept
    )
    out = service.align(proj)
    assert out["cached"] is False
    assert out["kept_declared"] == ["A"]


def test_a_clip_is_not_reread_while_its_size_and_mtime_hold(proj, aligner, monkeypatch):
    from muvid.footage import align_cache

    service.align(proj)
    monkeypatch.setattr(
        align_cache, "_digest_of_file", lambda *a, **k: pytest.fail("re-read a clip")
    )
    assert service.align(proj)["cached"] is True
