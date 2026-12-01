"""``clips_from`` expands a folder into manifest clips, keyed by content (muvid#375)."""

import pytest

from muvid.importing import ImportRefused
from muvid.importing._folder import expand_clips_from, vanished


def _resolve(p):
    from pathlib import Path

    return Path(p)


def _manifest(folder, **entry):
    return {"kind": "footage", "id": "p", "clips_from": [{"dir": str(folder), **entry}]}


def test_folder_becomes_clips_in_name_order(tmp_path):
    (tmp_path / "b.mp4").write_bytes(b"b")
    (tmp_path / "A.MOV").write_bytes(b"a")
    (tmp_path / "notes.txt").write_bytes(b"x")
    out = expand_clips_from(_manifest(tmp_path), _resolve)
    assert [c["id"] for c in out["clips"]] == ["A", "b"]
    assert "clips_from" not in out and out["folder"]["files"] == 2


def test_identical_bytes_are_one_clip_and_colliding_ids_are_disambiguated(tmp_path):
    (tmp_path / "a.mp4").write_bytes(b"same")
    (tmp_path / "a_copy.MP4").write_bytes(b"same")  # a duplicate by content
    (tmp_path / "IMG_1.mp4").write_bytes(b"one")
    (tmp_path / "IMG 1.mov").write_bytes(b"two")  # a different file, same id
    out = expand_clips_from(_manifest(tmp_path), _resolve)
    ids = [c["id"] for c in out["clips"]]
    assert len(ids) == 3 and len(set(ids)) == 3
    assert len(out["folder"]["duplicates"]) == 1
    assert len(out["folder"]["renamed"]) == 1


def test_explicit_clips_keep_their_ids(tmp_path):
    (tmp_path / "x.mp4").write_bytes(b"x")
    m = _manifest(tmp_path) | {"clips": [{"id": "x", "path": str(tmp_path / "x.mp4")}]}
    out = expand_clips_from(m, _resolve)
    assert [c["id"] for c in out["clips"]] == ["x"]  # the folder's x is the same bytes
    assert len(out["folder"]["duplicates"]) == 1


def test_caps_are_refused_up_front(tmp_path, monkeypatch):
    from muvid.footage import service

    monkeypatch.setattr(service, "MAX_STILLS", 2)
    for i in range(3):
        (tmp_path / f"p{i}.jpg").write_bytes(bytes([i]))
    with pytest.raises(ImportRefused, match="3 photo"):
        expand_clips_from(_manifest(tmp_path), _resolve)


def test_missing_folder_refused_and_no_clips_from_is_identity(tmp_path):
    with pytest.raises(ImportRefused):
        expand_clips_from(_manifest(tmp_path / "nope"), _resolve)
    m = {"kind": "footage", "id": "p"}
    assert expand_clips_from(m, _resolve) is m


def test_vanished_reports_without_removing():
    assert vanished(["a", "b"], {"clips": [{"id": "a"}]}) == ["b"]
