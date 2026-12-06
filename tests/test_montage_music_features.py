"""Music features for cutting to the music (muvid#133): ranked beats, structure, Beat This!."""

import pytest

from muvid.montage import analysis as an


def test_cut_rank_is_an_onset_percentile_with_a_downbeat_bonus():
    assert an.cut_rank([0, 0.5, 1, 1.5], [1, 3, 2, 0.5], []) == (0.333, 1.0, 0.667, 0.0)
    boosted = an.cut_rank([0, 0.5, 1, 1.5], [1, 3, 2, 0.5], [1.5])
    assert boosted[3] == pytest.approx(an.DOWNBEAT_RANK_BONUS)
    assert an.cut_rank([], [], []) == ()
    assert an.cut_rank([0, 1], [1], []) == ()  # unmeasured: no invented ranks


def test_ranked_beats_keeps_the_strongest_in_time_order_and_falls_back_unmeasured():
    a = an.Analysis(
        duration=2.0, tempo_bpm=120.0, beats=(0.0, 0.5, 1.0, 1.5), downbeats=(0.0,),
        cut_rank=(0.2, 1.0, 0.1, 0.7),
    )
    assert a.ranked_beats(0.5) == (0.5, 1.5)
    assert a.ranked_beats(1) == a.beats
    bare = an.Analysis(duration=2.0, tempo_bpm=120.0, beats=(0.0, 0.5), downbeats=(0.0,))
    assert bare.ranked_beats(0.5) == bare.beats
    with pytest.raises(ValueError):
        a.ranked_beats(0)


def test_cut_rank_round_trips_through_the_dict():
    a = an.Analysis(
        duration=2.0, tempo_bpm=120.0, beats=(0.0, 0.5), downbeats=(0.0,), cut_rank=(0.0, 1.0)
    )
    assert an.Analysis.from_dict(a.to_dict()) == a
    assert "cut_rank" not in an.Analysis(duration=1, tempo_bpm=120, beats=(), downbeats=()).to_dict()


def test_unknown_section_source_is_refused_before_any_audio_is_read(tmp_path):
    f = tmp_path / "a.wav"
    f.write_bytes(b"")
    with pytest.raises(ValueError, match="section_source"):
        an.analyze(f, section_source="vibes")


def test_structural_labels_name_the_loud_repeat_a_chorus(monkeypatch, tmp_path):
    import mixing.audio as ma

    class S:
        def __init__(self, start, end, label):
            self.start, self.end, self.label = start, end, label

    found = [S(0, 8, "A"), S(8, 16, "B"), S(16, 24, "A"), S(24, 32, "B"), S(32, 40, "C")]
    monkeypatch.setattr(ma, "structural_sections", lambda *a, **k: found, raising=False)
    bars = [(i * 8.0, (i + 1) * 8.0) for i in range(5)]
    energy = [-30.0, -10.0, -30.0, -10.0, -40.0]
    secs = an.structural_sections(tmp_path / "x.wav", [], bars, energy, 40.0)
    assert [s.label for s in secs] == ["verse", "chorus", "verse", "chorus", "outro"]
    assert secs[1].energy_db == pytest.approx(-10.0)


def test_beat_this_source_is_registered_and_carries_downbeats(monkeypatch, tmp_path):
    import numpy as np
    import mixing.audio as ma
    from types import SimpleNamespace

    grid = SimpleNamespace(
        beat_times=np.arange(0.0, 8.0, 0.5), downbeat_times=np.arange(0.0, 8.0, 2.0),
        tempo_bpm=120.0, onset_env=np.ones(100), onset_hop_s=0.08,
    )
    seen = {}
    monkeypatch.setattr(ma, "beat_grid", lambda p, **k: seen.update(k) or grid)
    assert "beat_this" in an.BEAT_SOURCES
    *_, name, _note, down = an.beat_grid(tmp_path / "a.wav", source="beat_this", duration=8.0, with_downbeats=True)
    assert seen == {"backend": "beat_this"} and "beat_this" in name
    assert down == (0.0, 2.0, 4.0, 6.0)


# -- section backends (muvid#275 item 3) ---------------------------------------


@pytest.fixture
def clean_backends(monkeypatch):
    """Registrations made by a test vanish with it."""
    monkeypatch.setattr(an, "_SECTION_BACKENDS", dict(an._SECTION_BACKENDS))


def test_msaf_ships_registered_and_off_by_default(clean_backends):
    assert an.section_sources() == (*an.SECTION_SOURCES, "msaf")
    assert an._SECTION_BACKENDS["msaf"].requires == ("msaf",)


def test_a_backend_cannot_shadow_a_builtin_or_another_backend(clean_backends):
    detect = lambda audio, downbeats: []  # noqa: E731
    with pytest.raises(ValueError, match="built-in"):
        an.register_section_backend("energy", detect)
    an.register_section_backend("mine", detect)
    with pytest.raises(ValueError, match="already registered"):
        an.register_section_backend("mine", detect)
    assert an.register_section_backend("mine", detect, replace=True).name == "mine"


def test_an_absent_backend_says_what_to_install_before_reading_any_audio(
    clean_backends, tmp_path
):
    an.register_section_backend(
        "ghost", lambda a, d: [], requires=("no_such_pkg_xyz",), install_hint="pip install ghost"
    )
    f = tmp_path / "a.wav"
    f.write_bytes(b"")
    with pytest.raises(an.SectionBackendUnavailable, match="no_such_pkg_xyz.*pip install ghost"):
        an.analyze(f, section_source="ghost")


def test_an_unknown_source_lists_the_registered_ones(clean_backends, tmp_path):
    f = tmp_path / "a.wav"
    f.write_bytes(b"")
    with pytest.raises(ValueError, match="msaf"):
        an.analyze(f, section_source="vibes")


def test_msaf_segments_come_from_its_boundaries_and_labels(monkeypatch, tmp_path):
    import sys
    import types

    seen = {}
    fake = types.ModuleType("msaf")

    def process(path, **kw):
        seen.update(path=path, **kw)
        return [0.0, 8.0, 16.0, 16.0, 24.0], [0, 1, 9, 0]

    fake.process = process
    monkeypatch.setitem(sys.modules, "msaf", fake)
    segs = an._msaf_detect(tmp_path / "a.wav", [])
    assert [(s.start, s.end, s.label) for s in segs] == [
        (0.0, 8.0, "0"), (8.0, 16.0, "1"), (16.0, 24.0, "0"),
    ]  # the zero-length segment is dropped
    assert seen["boundaries_id"] == "scluster" and seen["path"].endswith("a.wav")


def test_clusters_from_any_backend_are_named_by_energy():
    from types import SimpleNamespace as S

    found = [S(start=0, end=8, label="x"), S(start=8, end=16, label="y"),
             S(start=16, end=24, label="x"), S(start=24, end=32, label="y")]
    bars = [(i * 8.0, (i + 1) * 8.0) for i in range(4)]
    secs = an.name_clusters(found, bars, [-30.0, -10.0, -30.0, -10.0], 32.0)
    assert [s.label for s in secs] == ["verse", "chorus", "verse", "chorus"]
    assert an.name_clusters([], bars, [-30.0] * 4, 32.0) == an.derive_sections([-30.0] * 4, bars, 32.0)


def test_analyze_uses_a_registered_backend_and_labels_the_source(clean_backends, tmp_path):
    from tests.ffmpeg_support import needs_ffmpeg  # noqa: F401 - skips below if absent

    import shutil
    import subprocess

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not on PATH")
    wav = tmp_path / "s.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=220:duration=6",
         "-ac", "1", "-ar", "22050", str(wav)], check=True)
    calls = []

    def detect(audio, downbeats):
        from types import SimpleNamespace as S

        calls.append(audio)
        return [S(start=0.0, end=3.0, label="a"), S(start=3.0, end=6.0, label="b")]

    an.register_section_backend("fake", detect)
    a = an.analyze(wav, section_source="fake")
    assert a.section_source == "fake" and calls == [wav]
    assert a.sections[0].start == 0.0 and a.sections[-1].end == pytest.approx(6.0, abs=0.2)
