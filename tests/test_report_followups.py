"""What two reports now say: why the fingerprint set a span aside (muvid#331), and what
a render sounds like (muvid#381)."""

from __future__ import annotations

import pytest

from muvid.footage.edl import ExcludedSpan


def test_an_excluded_span_names_the_fingerprint_verdict_only_when_there_is_one():
    plain = ExcludedSpan(clip_id="a", song_start=0.0, song_end=1.0)
    assert "song_verdict" not in plain.to_dict()
    heard = ExcludedSpan(
        clip_id="a", song_start=0.0, song_end=1.0, song_verdict="absent"
    )
    assert heard.to_dict()["song_verdict"] == "absent"


def test_the_exclusion_carries_the_verdict_of_the_clip(monkeypatch):
    from muvid.footage import edl

    monkeypatch.setattr(edl, "judge_song_match", lambda match: match and "absent")
    bad = edl.unplaced("bad", 10.0)
    object.__setattr__(bad, "song_match", {"any": 1})
    good = edl.unplaced("good", 1.0)  # too short to stand in for the other
    object.__setattr__(good, "reliable", True)
    entries = [edl.EdlEntry(0.0, 1.0, "good"), edl.EdlEntry(5.0, 6.0, "bad")]
    _, excluded = edl.exclude_unvouched(entries, [good, bad])
    assert [x.song_verdict for x in excluded] == ["absent"]


def test_renders_lists_the_sound_when_there_is_one():
    pytest.importorskip("nw")
    from muvid.footage import service

    class _Project:
        def list_renders(self):
            return [
                {"render_id": "r2", "sound": "song_and_clips"},
                {"render_id": "r1"},
            ]

    mixed, plain = service.renders(_Project())["renders"]
    assert mixed["sound"] == "song_and_clips" and "sound" not in plain
