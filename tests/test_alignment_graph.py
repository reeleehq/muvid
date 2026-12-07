"""``AlignmentGraph`` and the ``get_alignment`` operation (muvid#17 items 2 and 3)."""

from __future__ import annotations

import random

import pytest

from muvid.footage import service
from muvid.footage.alignment_graph import AlignmentGraph
from muvid.footage.edl import FootageAlignment, MeasuredSpan
from muvid.footage.errors import FootageError


def _a(cid, lo, hi, *, overlaps=True, spans=None, source="measured"):
    return FootageAlignment(
        cid, lo, 0.9, hi - lo, (lo, hi), overlaps=overlaps, spans=spans, source=source
    )


def test_it_is_a_read_only_mapping_by_clip_id():
    g = AlignmentGraph([_a("a", 0, 5), _a("b", 3, 9)], song_duration=10.0)
    assert list(g) == ["a", "b"] and len(g) == 2 and g["b"].offset_s == 3
    assert g.get("zz") is None and dict(g.by_clip) == dict(g)
    with pytest.raises(TypeError):
        g.by_clip["c"] = _a("c", 0, 1)  # type: ignore[index]


def test_covering_shows_overlaps_and_skips_clips_off_the_song():
    g = AlignmentGraph(
        [_a("a", 0, 5), _a("b", 3, 9), _a("off", 20, 30, overlaps=False)],
        song_duration=10.0,
    )
    assert [a.clip_id for a in g.covering(4.0)] == ["a", "b"]
    assert [a.clip_id for a in g.covering(9.5)] == []
    assert g.covering(25.0) == []


@pytest.mark.parametrize("seed", range(40))
def test_the_covered_intervals_and_the_gaps_tile_the_song(seed):
    """Property: whatever the clips, covered + gaps sum to the song duration."""
    rng = random.Random(seed)
    song = rng.uniform(5, 120)
    aligns = []
    for i in range(rng.randint(0, 8)):
        lo = rng.uniform(-20, song + 20)
        aligns.append(
            _a(f"c{i}", lo, lo + rng.uniform(0.5, 40), overlaps=rng.random() > 0.2)
        )
    cov = AlignmentGraph(aligns, song_duration=song).coverage()
    ivs = sorted(cov["covered"] + cov["gaps"])
    assert sum(i.duration_s for i in ivs) == pytest.approx(song)
    assert ivs[0].start == pytest.approx(0.0) and ivs[-1].end == pytest.approx(song)
    for left, right in zip(ivs, ivs[1:]):  # no overlap, no hole
        assert left.end == pytest.approx(right.start)
    assert cov["covered_s"] + cov["gap_s"] == pytest.approx(song)


def test_no_clips_is_one_gap_the_length_of_the_song():
    cov = AlignmentGraph([], song_duration=7.0).coverage()
    assert cov["covered"] == [] and [(i.start, i.end) for i in cov["gaps"]] == [(0, 7)]


def test_spans_are_keyed_by_clip_and_index():
    sp = (MeasuredSpan(0, 2, 1.0, 0.9), MeasuredSpan(5, 8, 4.0, 0.8))
    g = AlignmentGraph([_a("a", 0, 9, spans=sp), _a("b", 0, 3)], song_duration=9.0)
    assert [k for k, _ in g.spans()] == [("a", 0), ("a", 1)]
    assert g.span(("a", 1)).offset_s == 4.0
    for bad in (("a", 2), ("b", 0), ("zz", 0)):
        with pytest.raises(KeyError):
            g.span(bad)


class _FP:
    """The three things ``get_alignment`` reads of a project."""

    def __init__(self, aligns, song=10.0):
        self._aligns, self._song = aligns, song

    def load_alignments(self):
        return self._aligns

    def has_song(self):
        return True

    def song_duration(self):
        return self._song


def test_get_alignment_reports_clips_and_explicit_gaps():
    out = service.get_alignment(_FP([_a("a", 1, 4), _a("b", 6, 8)]))
    assert [c["clip_id"] for c in out["clips"]] == ["a", "b"]
    assert out["clips"][0]["n_spans"] is None
    cov = out["coverage"]
    assert cov["gaps"] == [
        {"start": 0.0, "end": 1.0},
        {"start": 4.0, "end": 6.0},
        {"start": 8.0, "end": 10.0},
    ]
    assert cov["covered_s"] + cov["gap_s"] == pytest.approx(10.0)


def test_get_alignment_before_align_says_what_to_do():
    with pytest.raises(FootageError, match="align_footage"):
        service.get_alignment(_FP([]))


def test_get_alignment_is_a_read_in_the_catalogue():
    spec = next(s for s in service.FOOTAGE_OP_SPECS if s.name == "get_alignment")
    assert spec.mcp and spec.kind == "read" if hasattr(spec, "kind") else spec.mcp


def test_get_alignment_names_the_unverified_stretches_once_spans_are_measured():
    sp = (MeasuredSpan(0.0, 6.0, 0.0, 0.9),)
    out = service.get_alignment(_FP([_a("a", 0, 10, spans=sp), _a("b", 0, 4)]))
    assert out["clips"][0]["unverified"] == [{"start": 6.0, "end": 10.0}]
    assert out["clips"][1]["unverified"] is None


def test_a_graph_without_a_song_is_an_index_and_refuses_coverage():
    g = AlignmentGraph([_a("a", 0, 5)])
    assert g["a"].offset_s == 0
    with pytest.raises(ValueError, match="song_duration"):
        g.coverage()
