"""The language-neutral contract: schemas, golden fixtures, drift guards.

``_regenerate_scene_fixtures()`` (not a test) rewrites the scene golden from its
stored inputs; run it after an archetype change:
``python -c "import tests.test_contract as t; t._regenerate_scene_fixtures()"``.
"""

from __future__ import annotations

import dataclasses
import json
import subprocess
import sys
from pathlib import Path

import jsonschema  # noqa: F401  (a hard CI dependency, see test_ci_extras_canary)
import pytest

import muvid.contract as contract
from muvid.contract import ContractError, SCHEMA_NAMES

FIXTURES = Path(contract.__file__).parent / "fixtures" / "scene"
GOLDEN = FIXTURES / "karaoke-two-lines.json"
FLOAT_TOL = 1e-9


def _scene_from_inputs():
    from muvid.lyricvid import spec, timed_text
    from muvid.lyricvid.scene import Canvas, compile_scene

    tt = timed_text.from_dict(
        json.loads((FIXTURES / "inputs/karaoke-two-lines.timed.json").read_text())
    )
    treatment, _ = spec.coerce(
        json.loads((FIXTURES / "inputs/karaoke-two-lines.treatment.json").read_text())
    )
    return compile_scene(treatment, tt, canvas=Canvas(width=1280, height=720, fps=30))


def _regenerate_scene_fixtures() -> Path:
    """Rewrite the scene golden from the stored inputs (a dev helper, not a test)."""
    d = contract.scene_to_dict(_scene_from_inputs())
    GOLDEN.write_text(json.dumps(d, indent=2, ensure_ascii=False) + "\n", "utf-8")
    contract.validate("scene", d)
    return GOLDEN


def _close(a, b, path="$"):
    if isinstance(a, dict) and isinstance(b, dict):
        assert a.keys() == b.keys(), f"{path}: keys {sorted(a)} != {sorted(b)}"
        for k in a:
            _close(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, list) and isinstance(b, list):
        assert len(a) == len(b), f"{path}: length {len(a)} != {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            _close(x, y, f"{path}[{i}]")
    elif isinstance(a, float) or isinstance(b, float):
        assert abs(a - b) <= FLOAT_TOL, f"{path}: {a} != {b}"
    else:
        assert a == b, f"{path}: {a!r} != {b!r}"


def _all(valid):
    return [
        p
        for n in SCHEMA_NAMES
        for p in contract.fixtures(n, valid=valid)
        if not p.parent.name == "inputs"
    ]


def _schema_of(p: Path) -> str:
    return p.parent.parent.name if p.parent.name == "invalid" else p.parent.name


@pytest.mark.parametrize("path", _all(True), ids=lambda p: f"{_schema_of(p)}/{p.name}")
def test_valid_fixtures_validate(path):
    contract.validate(_schema_of(path), json.loads(path.read_text("utf-8")))


@pytest.mark.parametrize("path", _all(False), ids=lambda p: f"{_schema_of(p)}/{p.name}")
def test_invalid_fixtures_are_refused(path):
    with pytest.raises(ContractError):
        contract.validate(_schema_of(path), json.loads(path.read_text("utf-8")))


def test_every_schema_has_valid_and_invalid_fixtures():
    for n in SCHEMA_NAMES:
        assert contract.fixtures(n), n
        assert contract.fixtures(n, valid=False), n


def test_error_names_the_path():
    d = json.loads((Path(contract.__file__).parent / "fixtures/look/liner-notes.json").read_text())
    d["key"] = 99
    with pytest.raises(ContractError, match=r"\['key'\]"):
        contract.validate("look", d)


def test_look_schema_file_is_fresh():
    stored = contract.schema("look")
    assert stored == contract.look_schema(), (
        "look.schema.json is stale; run: python -c "
        "'import muvid.contract as c; c.write_schemas()'"
    )


def test_look_defaults_validate_and_are_copies():
    d = contract.look_defaults()
    contract.validate("look", {"schema": "muvid.look/1", **d})
    d["mix"]["lead"] = 0
    assert contract.look_defaults()["mix"]["lead"] == 1.0


def test_schema_ids_and_draft():
    for n in SCHEMA_NAMES:
        s = contract.schema(n)
        assert s["$id"] == f"https://reeleehq.github.io/muvid/contract/{n}.schema.json"
        assert s["$schema"] == "https://json-schema.org/draft/2020-12/schema"


def test_scene_schema_matches_dataclass_fields():
    from muvid.lyricvid.scene import Canvas, Cue, Scene
    from muvid.lyricvid.spec import Typography

    s = contract.schema("scene")

    def names(cls):
        return {f.name for f in dataclasses.fields(cls)}

    assert set(s["properties"]) - {"schema"} == names(Scene)
    assert set(s["properties"]["canvas"]["properties"]) == names(Canvas)
    assert set(s["properties"]["typography"]["properties"]) == names(Typography)
    assert set(s["$defs"]["cue"]["properties"]) == names(Cue)


def test_scene_golden_matches_compiled_inputs():
    golden = json.loads(GOLDEN.read_text("utf-8"))
    _close(contract.scene_to_dict(_scene_from_inputs()), golden)


def test_scene_round_trip_is_exact():
    from muvid.lyricvid.scene import Canvas, Cue, Scene
    from muvid.lyricvid.spec import Typography

    scene = Scene(
        canvas=Canvas(width=640, height=360, fps=24),
        duration=3.5,
        background="#101010",
        cues=(
            Cue(text="hi", x=0.5, y=0.5, size=0.1, t_in=0.0, t_full=0.2,
                t_out=2.0, t_gone=2.2, dim_colour="#444444", dim_from=1.0,
                extra={"wipe": [0.0, 1.0], "n": 2}),
            Cue(text="there", x=0.5, y=0.7, size=0.1, t_in=1.0, t_full=1.0),
        ),
        typography=Typography(),
        meta={"source": "unit"},
    )
    d = contract.scene_to_dict(scene)
    contract.validate("scene", d)
    assert contract.scene_from_dict(json.loads(json.dumps(d))) == scene


def test_golden_scene_round_trips_json_equal():
    golden = json.loads(GOLDEN.read_text("utf-8"))
    back = contract.scene_to_dict(contract.scene_from_dict(golden))
    assert back == golden


def test_part_for_file_validates_inside_a_bundle(tmp_path):
    import hashlib

    f = tmp_path / "sub" / "words.ass"
    f.parent.mkdir()
    f.write_bytes(b"[Script Info]\n" * 5000)
    part = contract.part_for_file(
        f, kind="subtitles", tool="demo", step="render", root=tmp_path
    )
    assert part["id"] == "sha256:" + hashlib.sha256(f.read_bytes()).hexdigest()
    assert part["bytes"] == f.stat().st_size
    assert part["path"] == "sub/words.ass"
    assert part["media_type"] == "text/x-ass"
    contract.validate("bundle", contract.bundle([part], item="x", title="X"))


def test_import_is_light():
    code = (
        "import muvid.contract, sys; "
        "assert 'jsonschema' not in sys.modules and 'numpy' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_scrim_default_is_the_renderers():
    """The Look's scrim default and the ASS renderer's are one number, read twice."""
    from muvid.lyricvid.render_ass import SCRIM_OPACITY

    bg = contract.look_schema()["properties"]["background"]
    scrims = {
        v["properties"]["scrim"].get("default")
        for v in bg["oneOf"]
        if "scrim" in v.get("properties", {})
    }
    assert scrims == {SCRIM_OPACITY}


def test_the_scene_golden_carries_the_karaoke_rule_a_ts_drawer_needs():
    golden = json.loads(next(p for p in contract.fixtures("scene")).read_text())
    lines = [c for c in golden["cues"] if "karaoke" in c["extra"]]
    parts = [c for c in golden["cues"] if c["extra"].get("karaoke_part")]
    assert lines and parts
    assert sum(len(c["extra"]["karaoke"]["words"]) for c in lines) == len(parts)
