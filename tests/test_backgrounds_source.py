"""The ``source`` background resolver (muvid#468): sections, terms, select, and the plan.

Offline: providers, fetch and probe are fakes; the live keyless search is checked by
hand, never here.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from muvid.backgrounds import source as src
from muvid.backgrounds.source import Candidate, ProviderSpec, resolve_background
from muvid.contract import validate
from muvid.lyricvid.timed_text import from_words


def _song():
    # two sections: a river verse, then a fire chorus (60 s)
    words = [("river", 2, 3), ("runs", 3, 4), ("river", 10, 11), ("deep", 11, 12)]
    words += [("fire", 32, 33), ("burns", 33, 34), ("fire", 40, 41)]
    return from_words(words, duration=60, line_gap_s=5)


class _Fake:
    """A provider with N clips per query word, each `length` seconds long."""

    def __init__(self, name="fake", n=4, length=30.0, fail=False):
        self.name, self.n, self.length, self.fail = name, n, length, fail
        self.queries: list[tuple[str, str]] = []

    def search(self, query, *, media, n, min_duration_s=None):
        self.queries.append((query, media))
        if self.fail:
            raise ConnectionError("offline")
        if media != "video":
            return []
        word = query.split()[0]
        return [
            Candidate(
                provider=self.name,
                id=f"{word}-{i}",
                media="video",
                url=f"https://example.org/{word}-{i}.mp4",
                credit={"licence": "CC0", "title": f"{word} {i}"},
                query=query,
            )
            for i in range(self.n)
        ]


def _table(*fakes):
    return {f.name: ProviderSpec(lambda entry, base, _f=f: _f) for f in fakes}


def _fetch(c, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b"x")
    return dest


def _probe(length=30.0):
    return lambda path: (False, length)


def _resolve(tmp_path, *, fakes=None, **kw):
    fakes = fakes or (_Fake(),)
    bg = {"kind": "source", "providers": [{"name": f.name} for f in fakes], **kw.pop("bg", {})}
    return resolve_background(
        bg,
        _song(),
        base=tmp_path,
        providers=_table(*fakes),
        fetch=kw.pop("fetch", _fetch),
        probe=kw.pop("probe", _probe()),
        **kw,
    )


def test_sections_follow_the_timing_and_cover_the_song():
    secs = src.song_sections(_song(), max_section_s=20)
    assert [(s.start, s.end) for s in secs] == [(0.0, 32.0), (32.0, 60.0)]
    assert "river" in secs[0].text and "fire" in secs[1].text


def test_terms_rank_the_words_particular_to_each_section():
    q = src.keyword_terms(["the river runs, the river", "fire burns fire"])
    assert q[0][0].startswith("river") and q[1][0].startswith("fire")


def test_the_plan_is_a_valid_clips_background_covering_the_song(tmp_path):
    r = _resolve(tmp_path, max_section_s=20, bg={"scrim": 0.3})
    bg = r.background
    validate("look", {"schema": "muvid.look/1", "background": bg})
    assert bg["kind"] == "clips" and bg["scrim"] == 0.3
    # each video window is what it shows plus one crossfade (the renderer's blends),
    # half for the song's first clip, which has no incoming blend
    shown = sum(c["out"] - c["in"] - 0.8 for c in bg["clips"]) + 0.4
    assert shown == pytest.approx(60.0, abs=0.01)
    # each section searched by its own words
    assert [s["queries"][0] for s in r.sections] == ["river runs", "fire burns"]
    # refs are relative to base and point at the fetched files
    for c in bg["clips"]:
        assert not c["ref"].startswith("/") and (tmp_path / c["ref"]).is_file()


def test_no_clip_repeats_while_the_pool_has_unused_ones(tmp_path):
    r = _resolve(tmp_path, max_section_s=20, shot_s=5)
    refs = [c["ref"] for c in r.background["clips"]]
    assert len(refs) == 12 and len(set(refs)) == len(refs)


def test_a_small_pool_repeats_least_used_first(tmp_path):
    r = _resolve(tmp_path, fakes=(_Fake(n=1),), shot_s=5)
    refs = [c["ref"] for c in r.background["clips"]]
    assert len(refs) == 12 and len(set(refs)) < len(refs)
    counts = {x: refs.count(x) for x in refs}
    assert max(counts.values()) - min(counts.values()) <= 1


def test_the_seed_varies_the_picks_and_the_plan_is_deterministic(tmp_path):
    a = _resolve(tmp_path / "a", bg={"seed": 1}).background
    b = _resolve(tmp_path / "b", bg={"seed": 1}).background
    c = _resolve(tmp_path / "c", bg={"seed": 2}).background
    assert a == b
    assert [x["in"] for x in a["clips"]] != [x["in"] for x in c["clips"]]


def test_windows_stay_inside_the_clip(tmp_path):
    for c in _resolve(tmp_path, probe=_probe(25.0)).background["clips"]:
        assert 0 <= c["in"] < c["out"] <= 25.0


def test_a_refused_candidate_is_skipped_and_named(tmp_path):
    bad = {"https://example.org/river-0.mp4"}

    def fetch(c, dest):
        if c.url in bad:
            raise ValueError("expected an image or a video, got markup")
        return _fetch(c, dest)

    r = _resolve(tmp_path, fetch=fetch, bg={"seed": 0})
    assert all("river-0" not in c["ref"] for c in r.background["clips"])
    assert any("river-0" in n and "markup" in n for n in r.notes)


def test_credits_keep_licence_and_the_spans_used(tmp_path):
    r = _resolve(tmp_path)
    assert r.credits and all(c["licence"] == "CC0" and c["used_s"] for c in r.credits)
    assert sum(len(c["used_s"]) for c in r.credits) == len(r.background["clips"])


def test_one_provider_down_does_not_sink_the_song(tmp_path):
    r = _resolve(tmp_path, fakes=(_Fake("down", fail=True), _Fake("up")))
    assert r.background["clips"]
    assert any("down" in n and "offline" in n for n in r.notes)


def test_an_unavailable_provider_is_skipped_and_said(tmp_path):
    table = {
        "keyed": ProviderSpec(lambda e, b: _Fake("keyed"), lambda: "no key"),
        "fake": ProviderSpec(lambda e, b: _Fake()),
    }
    bg = {"kind": "source", "providers": [{"name": "keyed"}, {"name": "fake"}]}
    r = resolve_background(bg, _song(), base=tmp_path, providers=table, fetch=_fetch, probe=_probe())
    assert any("keyed" in n and "no key" in n for n in r.notes)


def test_refusals(tmp_path):
    with pytest.raises(ValueError, match="not a source"):
        resolve_background({"kind": "clips"}, _song(), base=tmp_path)
    with pytest.raises(ValueError, match="no usable provider"):
        _resolve(tmp_path, bg={"providers": [{"name": "nobody"}]})
    with pytest.raises(ValueError, match="no usable footage"):
        _resolve(tmp_path, fetch=lambda c, d: (_ for _ in ()).throw(ValueError("x")))
    with pytest.raises(ValueError, match="not under"):
        _resolve(tmp_path, media_dir=tmp_path.parent / "elsewhere")
    with pytest.raises(ValueError, match="nothing to search"):
        resolve_background(
            {"kind": "source", "providers": [{"name": "fake"}]},
            from_words([], duration=30),
            base=tmp_path,
            providers=_table(_Fake()),
        )


def test_a_brief_alone_is_enough(tmp_path):
    fake = _Fake()
    bg = {"kind": "source", "providers": [{"name": "fake"}], "brief": "harbour"}
    r = resolve_background(
        bg, from_words([], duration=20), base=tmp_path,
        providers=_table(fake), fetch=_fetch, probe=_probe(),
    )
    assert r.background["clips"] and fake.queries[0][0] == "harbour"


def test_the_folder_provider_ranks_by_name_and_states_the_licence(tmp_path):
    from muvid.backgrounds.providers import _folder

    d = tmp_path / "mine"
    d.mkdir()
    for name in ("city-lights.mp4", "fire-pit.mp4", "notes.txt", ".hidden.mp4"):
        (d / name).write_bytes(b"x")
    p = _folder({"name": "folder", "ref": "mine", "licence": "own footage"}, tmp_path)
    hits = p.search("fire night", media="video", n=5)
    assert [h.id for h in hits] == ["fire-pit.mp4", "city-lights.mp4"]
    assert hits[0].credit["licence"] == "own footage" and Path(hits[0].path).is_file()
    with pytest.raises(ValueError, match="licence"):
        _folder({"name": "folder", "ref": "mine"}, tmp_path)


def test_keyed_providers_say_why_they_are_skipped(monkeypatch):
    pytest.importorskip("illustration")
    from muvid.backgrounds.source import _ensure_providers, providers

    _ensure_providers()
    monkeypatch.delenv("PEXELS_API_KEY", raising=False)
    import illustration.credentials as cred

    monkeypatch.setattr(cred, "resolve_api_key", lambda *a, **k: None)
    reason = providers["pexels"].unavailable()
    assert reason and "PEXELS_API_KEY" in reason
    assert providers["wikimedia"].unavailable() is None


def test_illustration_hits_become_candidates_with_credits(monkeypatch):
    pytest.importorskip("illustration")
    from illustration.schema import Rendition, VideoResult

    from muvid.backgrounds import providers as prov

    def hit(i, **kw):
        return VideoResult(
            provider="wikimedia_video", id=str(i), url=f"https://x.test/{i}.webm",
            title=f"waves {i}", license="cc0", source_page_url=f"https://x.test/p/{i}",
            cacheable=True,
            **kw,
        )

    hits = [
        hit(1, duration_s=30.0, renditions=[
            Rendition(url="https://x.test/1-1080.webm", mime_type="video/webm", height=1080),
            Rendition(url="https://x.test/1-720.webm", mime_type="video/webm", height=720),
        ]),
        hit(2, duration_s=3.0),  # too short for a shot
        VideoResult(provider="wikimedia_video", id="3", url="https://x.test/3.webm"),  # no licence
    ]
    import illustration

    monkeypatch.setattr(illustration, "search", lambda *a, **k: hits)
    p = prov.IllustrationProvider("wikimedia", prov.ILLUSTRATION_SOURCES["wikimedia"])
    out = p.search("waves", media="video", n=3, min_duration_s=10)
    assert [c.id for c in out] == ["1"]
    assert out[0].url.endswith("1-720.webm")
    assert out[0].credit["licence"] and out[0].credit["source_url"] == "https://x.test/p/1"


def test_folder_files_are_linked_under_the_plan_folder(tmp_path):
    look_dir, out = tmp_path / "look", tmp_path / "out"
    (look_dir / "mine").mkdir(parents=True)
    (look_dir / "mine" / "river-bank.mp4").write_bytes(b"x")
    bg = {"kind": "source", "providers": [{"name": "folder", "ref": "mine", "licence": "own"}]}
    src._ensure_providers()
    r = resolve_background(
        bg, _song(), base=out, source_base=look_dir, probe=_probe(), duration=20
    )
    refs = {c["ref"] for c in r.background["clips"]}
    assert refs == {"media/folder-river-bank.mp4"}
    assert (out / "media" / "folder-river-bank.mp4").samefile(look_dir / "mine" / "river-bank.mp4")
    assert (look_dir / "mine" / "river-bank.mp4").exists()


def test_a_short_video_never_leaves_its_shot_unfilled(tmp_path):
    lengths = {"river-0": 4.5, "fire-0": 4.5}  # each shorter than a 10 s shot

    def probe(path):
        name = path.name.split("-", 1)[1].rsplit("-", 1)[0]
        return False, lengths.get(name, 30.0)

    r = _resolve(tmp_path, probe=probe, bg={"seed": 0})
    clips = r.background["clips"]
    shown = sum(c["out"] - c["in"] - 0.8 for c in clips) + 0.4
    assert shown == pytest.approx(60.0, abs=0.01)  # covered by more clips, not wrapped
    for c in clips:
        assert c["out"] - c["in"] <= lengths.get(c["ref"].split("-", 1)[1].rsplit("-", 1)[0], 30.0)


def test_skip_notes_carry_no_local_path(tmp_path):
    def fetch(c, dest):
        raise ValueError(f"refused {dest}: markup")

    with pytest.raises(ValueError, match="markup") as refused:
        _resolve(tmp_path, fetch=fetch)
    assert str(tmp_path) not in str(refused.value)


def test_two_ids_that_clean_alike_get_two_files(tmp_path):
    a = Candidate(provider="p", id="é/1", media="video", url="https://x.test/a.mp4", credit={"licence": "CC0"})
    b = Candidate(provider="p", id="è/1", media="video", url="https://x.test/b.mp4", credit={"licence": "CC0"})
    assert src._dest_for(a, tmp_path) != src._dest_for(b, tmp_path)


def test_a_bug_in_a_provider_is_not_swallowed(tmp_path):
    class Broken(_Fake):
        def search(self, *a, **k):
            raise TypeError("search() got an unexpected keyword argument")

    with pytest.raises(TypeError):
        _resolve(tmp_path, fakes=(Broken("broken"),))
