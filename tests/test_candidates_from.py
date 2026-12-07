"""``candidates_from``: the DP's options as an enumerable, id'd, scorable list (muvid#18 items 3, 4)."""

from __future__ import annotations

import pytest

from muvid.footage.select_score import (
    Candidate,
    candidates_from,
    run_weighted,
    span_rewards,
)

from tests.test_scoring_select import _lambda_fixture


def _ctx():
    aligns, song, ctx = _lambda_fixture()
    return aligns, song, ctx(1.0)


def test_every_segment_the_dp_picks_is_a_candidate_with_its_reward():
    aligns, song, ctx = _ctx()
    entries, _meta = run_weighted(aligns, song, ctx)
    cands = candidates_from(aligns, ctx)
    by_id = {c.id: c for c in cands}
    assert entries
    for e in entries:
        key = f"{e.clip_id}@{e.song_start:.3f}-{e.song_end:.3f}"
        assert key in by_id, key
    # the reward is span_rewards' own arithmetic: the two cannot drift
    spans = [(c.clip_id, c.song_start, c.song_end) for c in cands]
    rewards = span_rewards(ctx.tensor, aligns, spans, config=ctx.config)
    assert [c.reward for c in cands] == pytest.approx(rewards)


def test_sorted_best_first_ids_unique_and_top_truncates():
    aligns, _song, ctx = _ctx()
    cands = candidates_from(aligns, ctx)
    assert all(isinstance(c, Candidate) for c in cands)
    assert [c.reward for c in cands] == sorted((c.reward for c in cands), reverse=True)
    assert len({c.id for c in cands}) == len(cands)
    assert candidates_from(aligns, ctx, top=2) == cands[:2]
    assert candidates_from(aligns, ctx, top=0) == []


def test_stride_grid_replaces_the_beats():
    aligns, _song, ctx = _ctx()
    cands = candidates_from(aligns, ctx, stride_s=0.5)
    edges = {round(c.song_start, 3) for c in cands} | {round(c.song_end, 3) for c in cands}
    assert 0.5 in edges and 1.5 in edges  # not beats (1, 2, 3)
    with pytest.raises(ValueError, match="stride_s"):
        candidates_from(aligns, ctx, stride_s=0)


def test_nothing_to_enumerate_is_empty():
    _aligns, _song, ctx = _ctx()
    assert candidates_from([], ctx) == []
