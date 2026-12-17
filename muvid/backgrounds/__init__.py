"""Backgrounds: what a lyric or karaoke video plays behind its words (muvid#468).

A Look's ``background`` (:mod:`muvid.contract`) is one of seven kinds. Four are
burnt directly by the renderer (``none``, ``colour``, ``image``, a looping
``video``); three are made into one video first; and one is not media at all:

* :func:`materialize` (:mod:`muvid.backgrounds.render`) turns any concrete kind
  into what the burn takes, a file or a colour, plus the credits of what it used.
  ``kenburns``, ``clips`` and a trimmed or play-once ``video`` become a
  :mod:`muvid.montage` plan, rendered by montage's bounded ffmpeg stages; the
  Ken Burns path itself comes from ``burns``.
* :func:`resolve_background` (:mod:`muvid.backgrounds.source`) turns a ``source``
  (a request: "find footage for these lyrics") into a concrete ``clips``
  background and its credits, through three registries, each one keyword
  argument: **providers** (search and fetch; the default needs no account),
  **terms** (lyrics to search words; the default spends nothing) and **select**
  (which candidate plays where). The resolved plan is data: store it and render
  it again without searching.

Renderers only ever see concrete kinds. ``import muvid.backgrounds`` is light;
the montage renderer, ``burns`` and ``illustration`` load on first use (extra
``muvid[backgrounds]``).
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "Materialized",
    "materialize",
    "ResolvedBackground",
    "resolve_background",
    "register_provider",
    "register_terms",
    "register_select",
    "providers",
    "terms_strategies",
    "select_strategies",
]

_LAZY = {
    "Materialized": "muvid.backgrounds.render",
    "materialize": "muvid.backgrounds.render",
    "ResolvedBackground": "muvid.backgrounds.source",
    "resolve_background": "muvid.backgrounds.source",
    "register_provider": "muvid.backgrounds.source",
    "register_terms": "muvid.backgrounds.source",
    "register_select": "muvid.backgrounds.source",
    "providers": "muvid.backgrounds.source",
    "terms_strategies": "muvid.backgrounds.source",
    "select_strategies": "muvid.backgrounds.source",
}


def __getattr__(name: str) -> Any:
    if name in _LAZY:
        import importlib

        return getattr(importlib.import_module(_LAZY[name]), name)
    raise AttributeError(f"module 'muvid.backgrounds' has no attribute {name!r}")
