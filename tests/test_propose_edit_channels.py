"""``propose_edit`` exposes the picture channels and the shot rule (muvid#132): the
arguments are checked at the door and reach the music half unchanged."""

from __future__ import annotations

import pytest

pytest.importorskip("nw")

from muvid.footage import service  # noqa: E402
from muvid.footage.errors import FootageError  # noqa: E402


def test_no_channels_is_none_and_zero_weights_are_dropped():
    assert service._checked_channels(None) is None
    assert service._checked_channels({}) is None
    assert service._checked_channels({"subject": 0}) is None
    assert service._checked_channels({"subject": 2, "camera": 0}) == {"subject": 2.0}


@pytest.mark.parametrize(
    "bad, match",
    [
        ({"smiles": 1.0}, "unknown channel"),
        ({"subject": -1}, "weight"),
        ({"subject": "x"}, "weight"),
        ({"subject": True}, "weight"),
        (["subject"], "object"),
    ],
)
def test_bad_channels_are_refused(bad, match):
    with pytest.raises(FootageError, match=match):
        service._checked_channels(bad)


def test_the_auto_path_hands_channels_and_shots_to_the_music_half(monkeypatch):
    seen = {}

    def fake_fill(fp, entries, sources, song_dur, **kw):
        seen.update(kw)
        return [object()], {"n_cuts": 0}

    monkeypatch.setattr(service, "footage_roles", lambda fp: {})
    monkeypatch.setattr(service, "_free_sources", lambda fp, placements: ["x"])
    monkeypatch.setattr(service, "_music_fill", fake_fill)
    monkeypatch.setattr(
        service, "_auto_edl", lambda *a, **k: ([object()], [])
    )
    service._auto_edit(
        None,
        [],
        10.0,
        strategy="best_confidence",
        context=None,
        recover=False,
        channels={"camera": 1.0},
        shots=True,
    )
    assert seen["channels"] == {"camera": 1.0} and seen["shots"] is True
    seen.clear()
    service._auto_edit(
        None, [], 10.0, strategy="best_confidence", context=None, recover=False
    )
    assert seen["channels"] is None and seen["shots"] is False  # off by default
