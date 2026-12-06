"""The song sequence kept in the project (muvid#136): the candidates to play one after
another, recorded in the manifest and shown with their joint timeline. Nothing is
measured or rendered here."""

from __future__ import annotations

import pytest

pytest.importorskip("nw")

from muvid.footage import service  # noqa: E402
from muvid.footage.errors import FootageError  # noqa: E402
from muvid.footage.workspace import FootageWorkspace  # noqa: E402


@pytest.fixture
def fp(tmp_path, monkeypatch):
    monkeypatch.setenv("MUVID_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(service, "_warm", lambda *a, **k: None)  # no analysis
    proj = FootageWorkspace.for_email("u@x.com").create_project("p")
    for cid, dur in (("a", 30.0), ("b", 20.0), ("c", 3.0)):
        f = tmp_path / f"{cid}.mp3"
        f.write_bytes(b"ID3-" + cid.encode())
        service.add_song_candidate(
            proj, path=str(f), filename=f.name, candidate_id=cid, duration_s=dur
        )
    return proj


def test_no_sequence_by_default(fp):
    assert service.song_sequence(fp) == {"songs": []}
    assert fp.song_sequence() is None


def test_a_sequence_is_recorded_with_its_joint_timeline(fp):
    out = service.set_song_sequence(fp, candidate_ids=["b", "a"], crossfade_s=2.0)
    assert [s["candidate_id"] for s in out["songs"]] == ["b", "a"]
    assert [s["span"] for s in out["songs"]] == [[0.0, 20.0], [18.0, 48.0]]
    assert out["duration_s"] == 48.0 and out["crossfade_s"] == 2.0
    assert out["audio_filtergraph"].count("acrossfade") == 1
    assert service.song_sequence(fp) == out  # kept in the manifest
    assert "song_sequence" in fp.manifest()


def test_the_blend_is_clamped_to_half_the_shortest_song(fp):
    out = service.set_song_sequence(fp, candidate_ids=["a", "c"], crossfade_s=10.0)
    assert out["crossfade_s"] == 1.5


def test_default_crossfade(fp):
    out = service.set_song_sequence(fp, candidate_ids=["a", "b"])
    assert out["crossfade_s"] == 2.0


@pytest.mark.parametrize(
    "ids, kw, match",
    [
        (["a", "zzz"], {}, "no song candidate"),
        (["a", "a"], {}, "once"),
        (["a"], {}, "two songs"),
        (["a", "b"], {"crossfade_s": -1}, "crossfade_s"),
    ],
)
def test_refusals_record_nothing(fp, ids, kw, match):
    with pytest.raises(FootageError, match=match):
        service.set_song_sequence(fp, candidate_ids=ids, **kw)
    assert fp.song_sequence() is None


def test_an_empty_list_forgets_the_sequence(fp):
    service.set_song_sequence(fp, candidate_ids=["a", "b"])
    assert service.set_song_sequence(fp, candidate_ids=[]) == {"songs": []}
    assert "song_sequence" not in fp.manifest()


def test_removing_a_candidate_takes_it_out_of_the_sequence(fp):
    service.set_song_sequence(fp, candidate_ids=["a", "b", "c"])
    service.remove_song_candidate(fp, candidate_id="b")
    assert fp.song_sequence()["candidate_ids"] == ["a", "c"]
    service.remove_song_candidate(fp, candidate_id="c")  # one song is no sequence
    assert fp.song_sequence() is None


def test_it_does_not_touch_the_project_song_or_measurements(fp, tmp_path):
    before = fp.manifest().get("song")
    service.set_song_sequence(fp, candidate_ids=["a", "b"])
    assert fp.manifest().get("song") == before
