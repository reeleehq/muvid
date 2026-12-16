"""The web drawer is TypeScript now (``ts/``); these pin its seams with Python.

muvid#459: the page the server screenshots loads the committed bundle
``muvid/lyricvid/web/lyric_scene.iife.js`` instead of an inline script. Three
things must stay true: the TS package's default constants are the Python module
constants (one source), a bad colour still raises in Python before any page is
built, and a real browser drawing the golden scene wipes the karaoke word across
its window. ``_regenerate_drawer_constants()`` (not a test) rewrites the JSON:
``python -c "import tests.test_lyricvid_web_drawer as t; t._regenerate_drawer_constants()"``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import muvid.contract as contract
from muvid.lyricvid import render_web

ROOT = Path(__file__).resolve().parent.parent
CONSTANTS_JSON = ROOT / "ts" / "src" / "generated" / "constants.json"
GOLDEN = Path(contract.__file__).parent / "fixtures" / "scene" / "karaoke-two-lines.json"


def _regenerate_drawer_constants() -> Path:
    """Rewrite the TS package's constants from the Python module (dev helper)."""
    CONSTANTS_JSON.write_text(
        json.dumps(render_web.drawer_constants(), indent=2) + "\n", "utf-8"
    )
    return CONSTANTS_JSON


def _golden_scene():
    return contract.scene_from_dict(json.loads(GOLDEN.read_text("utf-8")))


def test_ts_default_constants_are_the_python_constants():
    assert json.loads(CONSTANTS_JSON.read_text("utf-8")) == render_web.drawer_constants()


def test_bundle_is_packaged_and_has_its_header():
    text = render_web._bundle_js()
    assert text.startswith("/* generated from ts/ by `npm run build`; do not edit */")
    assert "muvidLyricScene" in text


def test_a_bad_colour_raises_in_python_before_a_page_exists():
    scene = _golden_scene()
    from dataclasses import replace

    with pytest.raises(ValueError, match="#rrggbb"):
        render_web.scene_to_html(replace(scene, background="red"))


def test_page_carries_the_scene_and_the_bootstrap():
    page = render_web.scene_to_html(_golden_scene())
    assert '<div id="root"></div>' in page
    assert "window.__SCENE" in page and "window.__CONST" in page
    assert "window.setTime = function" in page and "window.__ready" in page
    assert '"text":"paper"' in page


def _chromium_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            pw.chromium.launch().close()
        return True
    except Exception:  # noqa: BLE001 - any failure to launch means "skip"
        return False


def test_browser_draws_the_karaoke_wipe_advancing():
    pytest.importorskip("playwright")
    if not _chromium_available():
        pytest.skip("Playwright is installed but Chromium is not")
    from playwright.sync_api import sync_playwright

    scene = _golden_scene()
    page_html = render_web.scene_to_html(scene)
    # the "paper" word wipes over 1.0-1.4 s at x=0.23, y=0.8 on a 1280x720 canvas
    widths: list[int] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=list(render_web.CHROMIUM_ARGS))
        try:
            tab = browser.new_page(viewport={"width": 640, "height": 360})
            tab.set_content(page_html)
            tab.wait_for_function("window.__ready === true")
            assert tab.evaluate("window.__cue_count") == len(scene.cues)
            for t in (1.0, 1.1, 1.2, 1.3, 1.4):
                tab.evaluate("t => window.setTime(t)", t)
                widths.append(
                    tab.evaluate(
                        """() => {
                          const el = [...document.querySelectorAll('.cue')]
                            .find(e => e.textContent === 'paper');
                          const r = el.getBoundingClientRect();
                          const clip = el.style.clipPath;  // inset(0 X% 0 0)
                          const hidden = parseFloat(clip.split(' ')[1]);
                          return Math.round(r.width * (1 - hidden / 100));
                        }"""
                    )
                )
        finally:
            browser.close()
    assert widths[0] == 0
    assert widths == sorted(widths) and widths[-1] > widths[1] > 0, widths
