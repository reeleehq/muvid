"""A kind whose genre is not installed makes ``animation`` *absent*, not *refused* (muvid#306).

``character`` is the ``cutout_animation`` genre's, from the separate ``cutan``
distribution. With plain ``an`` the scene muvid synthesizes is refused for a reason
that is a missing capability, not a bug in the scene. So the renderer raises
``RendererUnavailable`` (the dispatcher degrades to ``still`` and journals it) and
the cost estimate prices the still. Both ask ``an.genres`` for the kind, never
``cutan`` by name.

Driven through a fake ``an`` in ``sys.modules`` so it holds on runners without ``an``.
"""

from __future__ import annotations

import sys
import types

import pytest

from muvid.renderers._errors import RendererUnavailable
from muvid.renderers.animation import (
    absent_entity_kinds,
    render_animation,
    shot_entity_kinds,
)
from muvid.schema import ShotSpec


def _install_fake_an(monkeypatch, *, registered, providers=None, orchestrate=None):
    """A fake ``an`` whose registry holds ``registered`` entity kinds."""
    for name in [n for n in sys.modules if n == "an" or n.startswith("an.")]:
        monkeypatch.delitem(sys.modules, name)
    providers = providers or {}
    pkg = types.ModuleType("an")
    genres = types.ModuleType("an.genres")
    registry = types.ModuleType("an.genres.registry")
    orch = types.ModuleType("an.orchestrate")
    genres.load = lambda: ()
    genres.providers_of = lambda kind, *, registry="action kinds": tuple(
        providers.get(kind, ())
    )
    registry.entity_kind_names = lambda *, owner=None: tuple(registered)
    orch.orchestrate = orchestrate or (lambda *a, **k: pytest.fail("must not run"))
    pkg.genres, pkg.orchestrate = genres, orch
    genres.registry = registry
    for name, mod in {
        "an": pkg,
        "an.genres": genres,
        "an.genres.registry": registry,
        "an.orchestrate": orch,
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)


def _shot(**kw) -> ShotSpec:
    return ShotSpec(
        id="s1", start_s=0.0, end_s=4.0, render_strategy="animation", **kw
    )


def test_the_kinds_a_scene_names_follow_the_shot():
    assert shot_entity_kinds(_shot()) == ()
    assert shot_entity_kinds(_shot(environment="park")) == ("environment",)
    assert shot_entity_kinds(_shot(characters=("a",), environment="p")) == (
        "environment",
        "character",
    )


def test_a_kind_without_its_genre_is_absent_and_names_the_provider(monkeypatch):
    _install_fake_an(
        monkeypatch,
        registered=("environment",),
        providers={"character": ("cutout_animation (cutan)",)},
    )
    assert absent_entity_kinds(_shot(characters=("a",), environment="p")) == {
        "character": ("cutout_animation (cutan)",)
    }


def test_nothing_is_absent_when_the_genre_is_installed(monkeypatch):
    _install_fake_an(monkeypatch, registered=("environment", "character"))
    assert absent_entity_kinds(_shot(characters=("a",), environment="p")) == {}


def test_a_shot_without_characters_does_not_need_cutan(monkeypatch):
    _install_fake_an(monkeypatch, registered=("environment",))
    assert absent_entity_kinds(_shot(environment="park")) == {}


def test_without_an_nothing_is_reported_here(monkeypatch):
    """A missing `an` is the other absence; the import in the renderer reports it."""
    for name in [n for n in sys.modules if n == "an" or n.startswith("an.")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "an", None)
    assert absent_entity_kinds(_shot(characters=("a",))) == {}


def test_render_animation_raises_unavailable_for_an_absent_genre(monkeypatch, tmp_path):
    _install_fake_an(
        monkeypatch,
        registered=("environment",),
        providers={"character": ("cutout_animation (cutan)",)},
    )
    from muvid.renderers import RenderContext

    shot_dir = tmp_path / "s1"
    shot_dir.mkdir()
    ctx = RenderContext(
        project=None,
        shot=_shot(characters=("alice",), environment="park"),
        shot_dir=shot_dir,
        audio_slice_path=tmp_path / "a.wav",
        character_image_paths={},
        environment_image_path=None,
        lyric_lines=[],
        global_style="",
    )
    with pytest.raises(RendererUnavailable) as e:
        render_animation(ctx)
    assert e.value.strategy == "animation" and e.value.fallback == "still"
    assert "character" in str(e.value) and "cutan" in str(e.value)
    assert not (shot_dir / "an_scene").exists()  # nothing was synthesized


def test_the_estimate_prices_the_still_when_a_genre_is_absent(monkeypatch, tmp_path):
    """`animation` is free only where the genre its scene needs is installed."""
    from muvid import facade
    from muvid.project import MusicVideoProject

    from tests.test_cost import _force_falaw_costs

    _force_falaw_costs(monkeypatch)
    monkeypatch.setattr("muvid.cost.an_available", lambda: True)
    facade.init_project(tmp_path / "p")
    p = MusicVideoProject(tmp_path / "p")
    p.upsert_shot(_shot(characters=("alice",)))

    _install_fake_an(monkeypatch, registered=("character",))
    assert facade.estimate_render_cost(tmp_path / "p").total_amount == 0.0

    _install_fake_an(
        monkeypatch,
        registered=("environment",),
        providers={"character": ("cutout_animation (cutan)",)},
    )
    rollup = facade.estimate_render_cost(tmp_path / "p")
    assert rollup.total_amount == pytest.approx(0.04, abs=0.001)
    assert any("degraded to still" in ln.note for ln in rollup.lines)
