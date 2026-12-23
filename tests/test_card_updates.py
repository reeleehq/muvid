"""Updating a character or an environment keeps what the call does not give."""

import pytest

from muvid import facade
from muvid.characters import add_character
from muvid.environments import add_environment
from muvid.project import MusicVideoProject


@pytest.fixture
def proj(tmp_path):
    return MusicVideoProject.init(tmp_path / "p")


def test_adding_a_voice_keeps_the_description(proj):
    facade.add_character(proj.root, "maya", description="wary eyes")
    facade.add_character(proj.root, "maya", voice_id="v1")
    card = proj.read_character_card("maya")
    assert card["description"] == "wary eyes"
    assert card["voice"]["voice_id"] == "v1"


def test_changing_the_description_keeps_the_voice(proj):
    add_character(proj, "maya", description="old", voice_id="v1", voice_style="warm")
    out = add_character(proj, "maya", description="new")
    assert out == proj.read_character_card("maya")
    assert out["description"] == "new"
    assert out["voice"] == {
        "voice_id": "v1",
        "reference_audio_url": "",
        "style_notes": "warm",
    }


def test_a_new_voice_replaces_the_other_way_of_naming_it(proj):
    add_character(proj, "maya", reference_audio_url="https://x/a.wav", voice_style="warm")
    voice = add_character(proj, "maya", voice_id="v2")["voice"]
    assert (voice["voice_id"], voice["reference_audio_url"]) == ("v2", "")
    assert voice["style_notes"] == "warm"


def test_a_style_alone_keeps_the_voice(proj):
    add_character(proj, "maya", voice_id="v1")
    voice = add_character(proj, "maya", voice_style="raspy")["voice"]
    assert (voice["voice_id"], voice["style_notes"]) == ("v1", "raspy")


def test_other_fields_of_a_character_card_are_kept(proj):
    add_character(proj, "maya", description="lead")
    card = proj.read_character_card("maya") | {"reference_image_path": "characters/maya/a.png"}
    proj.write_character_card("maya", card)
    assert add_character(proj, "maya") == card


def test_an_environment_keeps_its_picture_light_and_time(proj):
    add_environment(proj, "park", description="field", time_of_day="dusk", lighting="low")
    card = proj.read_environment_card("park") | {
        "reference_image_path": "environments/park/establishing.png"
    }
    proj.write_environment_card("park", card)
    assert add_environment(proj, "park", description="a wide field") == card | {
        "description": "a wide field"
    }
    assert add_environment(proj, "park", lighting="neon")["time_of_day"] == "dusk"


def test_the_project_methods_keep_the_card_and_return_its_description(proj):
    add_character(proj, "maya", description="lead", voice_id="v1")
    add_environment(proj, "park", description="field", lighting="low")
    assert proj.add_character("maya").description == "lead"
    assert proj.add_environment("park").description == "field"
    assert proj.read_character_card("maya")["voice"]["voice_id"] == "v1"
    assert proj.read_environment_card("park")["lighting"] == "low"


def test_a_first_card_has_only_blank_fields(proj):
    assert add_character(proj, "maya") == {"name": "maya", "description": "", "voice": None}
    assert add_environment(proj, "park") == {"name": "park", "description": ""}


def test_a_first_voice_has_its_three_fields(proj):
    assert add_character(proj, "maya", voice_style="warm")["voice"] == {
        "voice_id": "",
        "reference_audio_url": "",
        "style_notes": "warm",
    }


def test_a_new_voice_drops_the_model_of_the_one_it_replaces(proj):
    card = add_character(proj, "maya", voice_id="v1", voice_style="warm")
    card["voice"]["model_id"] = "m1"
    proj.write_character_card("maya", card)
    assert add_character(proj, "maya", voice_style="raspy")["voice"]["model_id"] == "m1"
    voice = add_character(proj, "maya", reference_audio_url="https://x/a.wav")["voice"]
    assert "model_id" not in voice and voice["style_notes"] == "raspy"


@pytest.mark.parametrize("text", ["null", "", "[]", '""', '["ab", "cd"]', "{"])
def test_a_card_that_is_not_an_object_is_named_and_left_alone(proj, text):
    add_character(proj, "maya")
    path = proj.character_dir("maya") / "card.json"
    path.write_text(text)
    with pytest.raises(ValueError, match="card.json"):
        add_character(proj, "maya", description="lead")
    assert path.read_text() == text


def test_a_card_the_project_does_not_list_gives_its_description(proj):
    add_character(proj, "maya", description="lead")
    proj.write_spec(proj.read_spec().with_(characters=()))
    add_character(proj, "maya")
    assert proj.read_spec().character("maya").description == "lead"


def test_a_null_description_reads_as_blank(proj):
    proj.add_character("maya")
    proj.write_character_card("maya", {"name": "maya", "description": None})
    assert proj.add_character("maya").description == ""
