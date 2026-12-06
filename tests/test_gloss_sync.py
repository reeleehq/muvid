"""Gloss rows lit with the glyphs they translate (glyph_pages, ``params.gloss_sync``)."""

from muvid.lyricvid.render_ass import _run_text
from muvid.lyricvid.scene import _gloss_row_cues

KW = dict(x=0.5, y=0.6, size=0.04, shown=0.0, turn=4.0, colour="#cccccc", lit_colour="#f2b134",
          unlit_colour="#666666", extra={"page": 0, "gloss": 0})


def test_segments_light_one_after_another_and_keep_one_layout():
    cues = _gloss_row_cues([["Nǐ ", 1], ["hǎo", 1]], sync=True, glyph_lit=[1.0, 2.0], **KW)
    assert [(c.t_in, c.t_out, c.extra["lit"]) for c in cues] == [(0.0, 1.0, 0), (1.0, 2.0, 1), (2.0, 4.0, 2)]
    assert {c.text for c in cues} == {"Nǐ hǎo"}  # same text, same centre: nothing moves
    assert cues[1].extra["runs"] == [("Nǐ ", "#f2b134"), ("hǎo", "#666666")]
    assert _run_text(cues[1]).count("\\c") == 2


def test_a_sentence_without_segments_lights_whole_with_the_line():
    cues = _gloss_row_cues("Bonjour !", sync=True, glyph_lit=[1.5, 2.0], **KW)
    assert [(c.t_in, c.extra["lit"]) for c in cues] == [(0.0, 0), (1.5, 1)]


def test_without_sync_a_row_is_one_static_cue():
    (cue,) = _gloss_row_cues("Bonjour !", sync=False, glyph_lit=[1.0], **KW)
    assert cue.colour == "#cccccc" and "runs" not in cue.extra
