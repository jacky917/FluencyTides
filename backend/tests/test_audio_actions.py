"""刪掉卡片上的一段語音（長按卡面頭像）：``delete_audio`` 的位置規則、預期內容的檢查與寫回。

The ``delete_audio`` action: how a clip is found (directly in an audio list, or in one reference answer's ``audios``),
that a clip changed elsewhere is never deleted, and that only that clip leaves the field.
"""

import asyncio
import json

import pytest

from app.core.exceptions import AnkiFieldCorruptedError, InvalidNoteFieldsError, JsonItemChangedError, JsonListEmptyError
from app.infrastructure.anki.json_modifier import AnkiJsonFieldManager
from app.services.task_handlers.shared import audio_actions
from app.services.task_handlers.shared.audio_actions import DeleteAudioParams, audio_fingerprint, locate_audio
from tests.test_note_service import SyncingAnki, _model_note, _service

MAKI = {"audio": "maki.mp3", "speaker": "弦巻マキ", "avatar": "弦巻マキ.jpg"}
KOU = {"audio": "kou.mp3", "speaker": "水奈瀬コウ", "avatar": ""}
REFS = [{"content": "はじめまして", "audios": [MAKI, KOU]}, {"content": "よろしく", "audios": []}]


def run(coro):
    return asyncio.run(coro)


def written(anki: SyncingAnki, field: str):
    ((_, fields),) = anki.updated
    return AnkiJsonFieldManager.parse_field_string(fields[field])


def act(model: str, values: dict[str, str], params: dict):
    anki = SyncingAnki([_model_note(9, model, **values)])
    run(_service(anki).run_action(9, "delete_audio", params))
    return anki


def test_a_reference_clip_is_deleted_and_the_answer_stays():
    anki = act("Speaking_Coach_Dark", {"References": json.dumps(REFS)},
               {"field_name": "References", "index": 0, "audio_index": 0, "expected": MAKI})
    refs = written(anki, "References")
    assert refs[0]["content"] == "はじめまして"
    assert refs[0]["audios"] == [KOU]
    assert refs[1] == REFS[1]


def test_a_prompt_clip_is_deleted():
    anki = act("Speaking_Coach_Dark", {"Prompt_Audios": json.dumps([MAKI, KOU])},
               {"field_name": "Prompt_Audios", "index": 1, "expected": KOU})
    assert written(anki, "Prompt_Audios") == [MAKI]


def test_a_trilingual_reference_clip_is_deleted():
    anki = act("Speaking_Trilingual_Dark", {"References_JA": json.dumps(REFS)},
               {"field_name": "References_JA", "index": 0, "audio_index": 1})
    assert written(anki, "References_JA")[0]["audios"] == [MAKI]


def test_an_expression_clip_is_deleted():
    anki = act("Expression_Master_Dark", {"Answer_Audios": json.dumps([MAKI])},
               {"field_name": "Answer_Audios", "index": 0, "expected": MAKI})
    assert written(anki, "Answer_Audios") == []


def test_a_clip_changed_elsewhere_is_not_deleted():
    anki = SyncingAnki([_model_note(9, "Speaking_Coach_Dark", Prompt_Audios=json.dumps([KOU]))])
    with pytest.raises(JsonItemChangedError):
        run(_service(anki).run_action(9, "delete_audio", {"field_name": "Prompt_Audios", "index": 0, "expected": MAKI}))
    assert anki.updated == []


@pytest.mark.parametrize(("index", "audio_index"), [(2, 0), (0, 2), (1, 0)])
def test_a_place_with_no_clip_is_stale(index, audio_index):
    with pytest.raises(JsonItemChangedError):
        locate_audio(json.dumps(REFS), "References", index, audio_index)


def test_a_blank_field_has_no_clips():
    with pytest.raises(JsonListEmptyError):
        locate_audio("", "Prompt_Audios", 0, None)


def test_an_answer_that_is_not_an_object_is_reported():
    with pytest.raises(AnkiFieldCorruptedError):
        locate_audio(json.dumps(["oops"]), "References", 0, 0)


@pytest.mark.parametrize(
    ("field", "audio_index"), [("References", None), ("References_JA", None), ("Prompt_Audios", 0), ("Answer_Audios", 1)]
)
def test_audio_index_is_given_exactly_for_reference_fields(field, audio_index):
    with pytest.raises(ValueError):
        DeleteAudioParams(field_name=field, index=0, audio_index=audio_index)


def test_each_card_lists_its_own_fields():
    anki = SyncingAnki([_model_note(9, "Expression_Master_Dark", Answer_Audios=json.dumps([MAKI]))])
    with pytest.raises(InvalidNoteFieldsError):
        run(_service(anki).run_action(9, "delete_audio", {"field_name": "Prompt_Audios", "index": 0}))


def test_the_fingerprint_follows_the_content_not_the_key_order():
    assert audio_fingerprint(MAKI) == audio_fingerprint(dict(reversed(list(MAKI.items()))))
    assert audio_fingerprint(MAKI) != audio_fingerprint(KOU)
    assert len(audio_fingerprint(MAKI)) == 8


def test_field_titles():
    assert audio_actions.audio_field_title("References_JA") == "參考範本（日）"
    assert audio_actions.audio_field_title("Answer_Audios") == "改寫後說法的語音"
