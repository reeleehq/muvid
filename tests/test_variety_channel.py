"""The ``variety`` picture channel (muvid#132): what each stretch of a video shows, as image
embeddings from a replaceable embedder, so a cut prefers the stretch that shows least of
what the cut before it showed. A fake embedder throughout: no model is loaded or fetched."""

from __future__ import annotations

import shutil
import subprocess

import numpy as np
import pytest

from muvid.footage import beats as bs
from muvid.footage.music_cut import (
    SEQUENCE_CHANNELS,
    Envelope,
    FreeSource,
    channel_fits,
    choose_source_in,
    fill_spans,
)
from muvid.montage.analysis import Analysis, Section

needs_video = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")

HOP = 0.1
A, B = [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]


def _env(content=None, *, n=100, hits=None):
    """A 10 s video nothing else tells apart, showing ``content`` (one row a second)."""
    return Envelope(
        hop_s=HOP,
        activity=np.full(n, 0.1),
        hits=np.zeros(n) if hits is None else hits,
        content=None if content is None else np.asarray(content, dtype=float),
        content_hop_s=1.0,
    )


def _a_then_b():
    return [A] * 5 + [B] * 5  # scene A for 5 s, then scene B


def test_a_weighted_variety_channel_moves_away_from_what_the_cut_before_showed():
    kw = dict(clip_duration=10.0, length=2.0)
    env = _env(_a_then_b())

    def apart(start, previous):
        return env.variety(np.array([round(start / HOP)]), 2.0, np.array(previous))[0]

    after_a, _ = choose_source_in(
        env, channels={"variety": 1.0}, previous=np.array(A), **kw
    )
    assert apart(after_a, A) == pytest.approx(1.0)  # shows only B
    after_b, _ = choose_source_in(
        env, channels={"variety": 1.0}, previous=np.array(B), **kw
    )
    assert apart(after_b, B) == pytest.approx(1.0)  # shows only A
    plain, _ = choose_source_in(_env(_a_then_b()), **kw)
    # nothing to compare against, or nothing measured: the old choice exactly
    first, _ = choose_source_in(_env(_a_then_b()), channels={"variety": 1.0}, **kw)
    unmeasured, _ = choose_source_in(
        _env(), channels={"variety": 1.0}, previous=np.array(A), **kw
    )
    assert first == plain and unmeasured == plain


def test_off_by_default_changes_nothing():
    kw = dict(clip_duration=10.0, length=2.0, previous=np.array(A))
    measured = _env(_a_then_b())
    assert choose_source_in(measured, **kw) == choose_source_in(_env(), **kw)
    assert choose_source_in(measured, channels={}, **kw) == choose_source_in(
        measured, **kw
    )
    assert choose_source_in(measured, channels={"variety": 0.0}, **kw) == (
        choose_source_in(measured, **kw)
    )


def test_variety_is_one_minus_the_cosine_of_the_stretch_and_the_cut_before():
    env = _env(_a_then_b())
    fits = channel_fits(
        env, 6.0, length=2.0, beat_offsets=[], names=("variety",), previous=A
    )
    assert fits == {"variety": pytest.approx(1.0)}
    same = channel_fits(
        env, 0.0, length=2.0, beat_offsets=[], names=("variety",), previous=A
    )
    assert same == {"variety": pytest.approx(0.0)}
    # a stretch across the change shows half of each
    half = env.variety(np.array([40]), 2.0, np.array(A))[0]
    assert 0.2 < half < 0.4  # 1 - cos(45 deg)
    assert channel_fits(env, 0.0, length=2.0, beat_offsets=[], names=("variety",)) == {}


# -- measuring it ------------------------------------------------------------------


@pytest.fixture
def video(tmp_path):
    pytest.importorskip("cv2")
    out = tmp_path / "v.mp4"
    # 2 s black, then 2 s white
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=black:s=64x36:d=2"]
        + ["-f", "lavfi", "-i", "color=white:s=64x36:d=2", "-filter_complex"]
        + ["[0:v][1:v]concat=n=2:v=1[v]", "-map", "[v]", "-r", "10", str(out)],
        check=True,
    )
    return out


def _brightness_embedder(frames):
    """A fake embedder: dark frames point one way, bright ones the other."""
    return np.array([[0.0, 2.0] if f.mean() > 128 else [3.0, 0.0] for f in frames])


@needs_video
def test_variety_signal_follows_the_embedder_in_batches(video):
    calls = []

    def embedder(frames):
        calls.append(len(frames))
        return _brightness_embedder(frames)

    record = bs.variety_signal(video, embedder=embedder, batch=3)
    sig = record["signals"][bs.PICTURE_CONTENT]
    assert sig["hop_s"] == pytest.approx(1.0) and sig["dim"] == 2
    assert sig["values"][0] == [1.0, 0.0] and sig["values"][-1] == [0.0, 1.0]
    assert max(calls) <= 3 and sum(calls) >= sig["n"]


def test_the_signal_reaches_the_envelope_on_its_own_grid():
    def sig(values, hop):
        return {"n": len(values), "hop_s": hop, "t0": 0.0, "values": values}

    content = {**sig([[2.0, 0.0], [0.0, 5.0]], 1.0), "dim": 2}
    env = Envelope.from_signals(
        {
            bs.ACTIVITY: sig([0.1] * 8, 0.25),
            bs.ACTIVITY_HITS: sig([0.0] * 8, 0.25),
            bs.PICTURE_CONTENT: content,
        }
    )
    assert env.content.tolist() == [[1.0, 0.0], [0.0, 1.0]]  # unit rows
    assert env.content_hop_s == 1.0
    plain = Envelope.from_signals(
        {bs.ACTIVITY: sig([0.1] * 8, 0.25), bs.ACTIVITY_HITS: sig([0.0] * 8, 0.25)}
    )
    assert plain.content is None


def test_the_cache_key_names_the_model_and_carries_no_path():
    key = bs.cache_key(bs.VARIETY)
    assert "siglip" in key and "/" not in key and f"{bs.VARIETY_FPS:g}fps" in key


# -- the missing dependency --------------------------------------------------------


def _without(monkeypatch, *modules):
    import importlib.util

    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a, **k: None if name in modules else real(name, *a, **k),
    )


def test_without_the_extra_the_error_names_it_and_how_to_install_it(monkeypatch):
    _without(monkeypatch, "torch", "transformers")
    reason = bs.variety_embedder_missing()
    assert "muvid[variety]" in reason and "pip install" in reason
    assert "torch" in reason and "transformers" in reason
    with pytest.raises(bs.EmbedderUnavailable, match=r"muvid\[variety\]"):
        bs.siglip_embedder()


def test_propose_edit_refuses_the_channel_at_the_door_without_the_extra(monkeypatch):
    pytest.importorskip("nw")
    from muvid.footage import service
    from muvid.footage.errors import FootageError

    _without(monkeypatch, "transformers")
    with pytest.raises(FootageError, match=r"pip install 'muvid\[variety\]'"):
        service._checked_channels({"variety": 1.0})
    # the other channels do not need it
    assert service._checked_channels({"faces": 1.0}) == {"faces": 1.0}
    assert service._checked_channels({"variety": 0}) is None


def test_variety_is_a_channel_a_caller_may_weigh_when_the_extra_is_there(monkeypatch):
    pytest.importorskip("nw")
    from muvid.footage import service

    monkeypatch.setattr(bs, "variety_embedder_missing", lambda: None)
    assert service._checked_channels({"variety": 2}) == {"variety": 2.0}


def test_the_default_embedder_never_fetches_weights_unasked(monkeypatch):
    pytest.importorskip("torch")
    pytest.importorskip("transformers")
    monkeypatch.delenv(bs.ALLOW_DOWNLOAD_ENV, raising=False)
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    with pytest.raises(bs.EmbedderUnavailable, match=bs.ALLOW_DOWNLOAD_ENV):
        bs.siglip_embedder(model="muvid-tests/no-such-cached-model")


def test_the_service_envelope_measures_it_once_and_only_when_asked(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    pytest.importorskip("nw")
    from muvid.footage import service
    from muvid.footage.errors import FootageError

    act = {"n": 50, "hop_s": 0.1, "t0": 0.0, "values": [0.1] * 50}
    monkeypatch.setattr(service, "_recorded_clip_hash", lambda fp, cid, path: "h1")
    monkeypatch.setattr(
        bs,
        "activity_signal",
        lambda path: {"signals": {bs.ACTIVITY: act, bs.ACTIVITY_HITS: act}},
    )
    calls = []
    content = {"n": 2, "hop_s": 1.0, "t0": 0.0, "dim": 2, "values": [A[:2], B[:2]]}

    def fake_variety(path, **kw):
        calls.append(path)
        return {"signals": {bs.PICTURE_CONTENT: content}}

    monkeypatch.setattr(bs, "variety_signal", fake_variety)
    fp = SimpleNamespace(root=tmp_path)
    src = FreeSource("c", "/c/c.mp4", duration_s=5.0)
    assert service._activity_envelope(fp, src).content is None and not calls
    assert service._activity_envelope(fp, src, variety=True).content is not None
    service._activity_envelope(fp, src, variety=True)
    assert len(calls) == 1  # measured once and kept

    def unavailable(path, **kw):
        raise bs.EmbedderUnavailable("install the 'variety' extra")

    monkeypatch.setattr(bs, "variety_signal", unavailable)
    other = FreeSource("d", "/c/d.mp4", duration_s=5.0)
    monkeypatch.setattr(service, "_recorded_clip_hash", lambda fp, cid, path: "h2")
    with pytest.raises(FootageError, match="variety"):
        service._activity_envelope(fp, other, variety=True)


# -- the planner -------------------------------------------------------------------


def _analysis(duration=24.0, bpm=120.0) -> Analysis:
    beats = tuple(float(t) for t in np.arange(0.0, duration, 60.0 / bpm))
    return Analysis(
        duration=duration,
        tempo_bpm=bpm,
        beats=beats,
        downbeats=beats[::4],
        sections=(
            Section(label="verse", start=0.0, end=duration / 2, energy_db=-20.0),
            Section(label="chorus", start=duration / 2, end=duration, energy_db=-10.0),
        ),
        beat_source="test",
        section_source="test",
    )


def _plan_envs():
    """Two 20 s videos that both open on scene A and whose picture changes on the beat
    most there, so a cut that ignores variety keeps going back to scene A."""
    n = 200
    hits = np.zeros(n)
    hits[::5] = 0.8  # a change on every beat (0.5 s) ...
    hits[: n // 2 : 5] = 1.0  # ... a little bigger in the first 10 s
    return {
        "c0": _env([A] * 10 + [B] * 10, n=n, hits=hits),
        "c1": _env([A] * 10 + [[0.0, 0.0, 1.0]] * 10, n=n, hits=hits),
    }


def _plan(envs, **kw):
    srcs = [FreeSource(c, f"/c/{c}.mp4", duration_s=20.0) for c in sorted(envs)]
    return fill_spans(
        "/x/song.wav",
        srcs,
        analysis=_analysis(),
        envelope_of=lambda s: envs[s.clip_id],
        anchor_of=lambda s: (0.5, 0.5),
        size_of=lambda p: (1920, 1080),
        canvas=(1920, 1080),
        affect_of=None,
        **kw,
    )


def _mean_variety(entries, envs) -> float:
    """How far each cut is from the one before it, over the plan (measured afterwards)."""
    out = []
    for prev, e in zip(entries, entries[1:]):
        before, now = envs[prev.clip_id], envs[e.clip_id]
        shown = before.content_of(
            np.array([int(round(prev.source_in / HOP))]),
            prev.song_end - prev.song_start,
        )[0]
        start = np.array([int(round(e.source_in / HOP))])
        out.append(float(now.variety(start, e.song_end - e.song_start, shown)[0]))
    return float(np.mean(out))


def test_variety_rises_when_consecutive_cuts_are_kept_apart_and_is_reported():
    envs = _plan_envs()
    plain = _plan(envs)
    varied = _plan(envs, channels={"variety": 5.0})
    assert len(varied.entries) > 2
    assert _mean_variety(varied.entries, envs) > _mean_variety(plain.entries, envs)
    report = varied.report
    assert report["channels"] == {"variety": 5.0}
    per = report["sequence_channels"]
    assert per and all(set(v) == set(SEQUENCE_CHANNELS) for v in per.values())
    assert all(0.0 <= v["variety"] <= 1.0 for v in per.values())
    assert report["variety_measured"] == ["c0", "c1"]
    # an on-the-beat score it is not
    assert all("variety" not in v for v in report["on_beat_channels"].values())


def test_with_the_channel_off_the_plan_is_what_it_was():
    envs = _plan_envs()
    old = {
        cid: Envelope(hop_s=e.hop_s, activity=e.activity, hits=e.hits)
        for cid, e in envs.items()
    }
    base = _plan(old)
    # measured content that nobody weighs changes nothing
    assert _plan(envs).entries == base.entries
    assert _plan(envs, channels={}).entries == base.entries
    assert base.report["sequence_channels"] == {}
    assert base.report["variety_measured"] == []


# -- review fixes: failures say so, the refusal comes first, the model loads once ------


def _fake_installed(monkeypatch, *, version="4.57.0"):
    import importlib.util

    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a, **k: (
            object() if name in ("torch", "transformers") else real(name, *a, **k)
        ),
    )
    monkeypatch.setattr(bs, "_package_version", lambda name: version)
    monkeypatch.delenv(bs.ALLOW_DOWNLOAD_ENV, raising=False)


def test_a_transformers_older_than_siglip_is_named_before_any_work(monkeypatch):
    _fake_installed(monkeypatch, version="4.36.2")
    reason = bs.variety_embedder_missing()
    assert "transformers>=4.37" in reason and "4.36.2" in reason


def test_uncached_weights_are_refused_at_the_door_with_their_own_message(monkeypatch):
    hub = pytest.importorskip("huggingface_hub")
    pytest.importorskip("nw")
    from muvid.footage import service
    from muvid.footage.errors import FootageError

    _fake_installed(monkeypatch)
    monkeypatch.setattr(hub, "try_to_load_from_cache", lambda repo, name: None)
    with pytest.raises(FootageError) as info:
        service._checked_channels({"variety": 1.0})
    assert str(info.value).startswith(
        "the weights of"
    ) and bs.ALLOW_DOWNLOAD_ENV in str(info.value)
    monkeypatch.setattr(hub, "try_to_load_from_cache", lambda repo, name: "/x/config")
    assert bs.variety_embedder_missing() is None
    monkeypatch.setenv(bs.ALLOW_DOWNLOAD_ENV, "1")
    monkeypatch.setattr(hub, "try_to_load_from_cache", lambda repo, name: None)
    assert bs.variety_embedder_missing() is None  # fetching was allowed


@needs_video
def test_an_embedder_failure_is_an_embedder_error_not_an_unmeasured_video(video):
    def broken(frames):
        raise ValueError("model exploded")

    with pytest.raises(bs.EmbedderError, match="model exploded"):
        bs.variety_signal(video, embedder=broken)


def test_the_service_refuses_on_an_embedder_failure_and_skips_an_unreadable_video(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    pytest.importorskip("nw")
    from muvid.footage import service
    from muvid.footage.errors import FootageError

    act = {"n": 50, "hop_s": 0.1, "t0": 0.0, "values": [0.1] * 50}
    monkeypatch.setattr(service, "_recorded_clip_hash", lambda fp, cid, path: "h3")
    monkeypatch.setattr(
        bs,
        "activity_signal",
        lambda path: {"signals": {bs.ACTIVITY: act, bs.ACTIVITY_HITS: act}},
    )
    fp = SimpleNamespace(root=tmp_path)
    src = FreeSource("c", "/c/c.mp4", duration_s=5.0)

    def undecodable(path, **kw):
        raise ValueError(f"cannot open video: {path}")

    monkeypatch.setattr(bs, "variety_signal", undecodable)
    assert service._activity_envelope(fp, src, variety=True).content is None

    def failing(path, **kw):
        raise bs.EmbedderError("cannot load the model: too old")

    monkeypatch.setattr(bs, "variety_signal", failing)
    with pytest.raises(FootageError, match="too old"):
        service._activity_envelope(fp, src, variety=True)


def test_the_default_model_is_loaded_once_for_every_video(monkeypatch):
    pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    loads = []

    class _Net:
        def eval(self):
            return self

    def fake_model(model, **kw):
        loads.append(("model", model, kw))
        return _Net()

    def fake_processor(model, **kw):
        loads.append(("processor", model, kw))
        return object()

    monkeypatch.setattr(bs, "variety_embedder_missing", lambda **kw: None)
    monkeypatch.setattr(transformers.AutoModel, "from_pretrained", fake_model)
    monkeypatch.setattr(
        transformers.AutoImageProcessor, "from_pretrained", fake_processor
    )
    monkeypatch.delenv(bs.ALLOW_DOWNLOAD_ENV, raising=False)
    bs._loaded_siglip.cache_clear()
    try:
        first = bs.siglip_embedder(model="muvid-tests/fake")
        again = bs.siglip_embedder(model="muvid-tests/fake")
    finally:
        bs._loaded_siglip.cache_clear()
    assert first is again and len(loads) == 2  # one model, one processor
    assert all(kw == {"local_files_only": True} for _, _, kw in loads)


def test_a_broken_torch_install_refuses_the_channel_instead_of_measuring_nothing(
    tmp_path, monkeypatch
):
    import builtins
    from types import SimpleNamespace

    pytest.importorskip("nw")
    from muvid.footage import service
    from muvid.footage.errors import FootageError

    real_import = builtins.__import__

    def broken_import(name, *a, **k):
        if name == "torch" or name.startswith("torch."):
            raise OSError("dlopen(libtorch_cpu.dylib): image not found")
        return real_import(name, *a, **k)

    monkeypatch.setattr(bs, "variety_embedder_missing", lambda **kw: None)
    monkeypatch.setattr(builtins, "__import__", broken_import)
    bs._loaded_siglip.cache_clear()
    try:
        with pytest.raises(bs.EmbedderError, match="dlopen"):
            bs.siglip_embedder()
        act = {"n": 50, "hop_s": 0.1, "t0": 0.0, "values": [0.1] * 50}
        monkeypatch.setattr(service, "_recorded_clip_hash", lambda fp, c, p: "h4")
        monkeypatch.setattr(
            bs,
            "activity_signal",
            lambda path: {"signals": {bs.ACTIVITY: act, bs.ACTIVITY_HITS: act}},
        )
        fp = SimpleNamespace(root=tmp_path)
        src = FreeSource("c", "/c/c.mp4", duration_s=5.0)
        with pytest.raises(FootageError, match="dlopen"):
            service._activity_envelope(fp, src, variety=True)
    finally:
        bs._loaded_siglip.cache_clear()
