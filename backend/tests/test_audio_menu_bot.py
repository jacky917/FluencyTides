"""卡面長按語音頭像的 TG 選單（``aud`` 連結）：顯示是哪一段、刪除前重讀卡片確認還是同一段、各種失敗的回覆。

The Telegram menu of one audio clip. Anki is a mock; deleting goes through the real ``delete_audio`` action of the
note service on a fake Anki, so the field written back is checked too.
"""

import asyncio
import json
from unittest import mock

import pytest

from app.bot.handlers import audio_menu
from app.bot.utils.deep_link_parser import DeepLinkParser
from app.infrastructure.anki.client import AnkiConnectError
from app.infrastructure.anki.json_modifier import AnkiJsonFieldManager
from app.services.task_handlers.shared.audio_actions import audio_fingerprint
from tests.test_note_service import SyncingAnki, _model_note, _service

MAKI = {"audio": "maki.mp3", "speaker": "弦巻マキ", "avatar": "弦巻マキ.jpg"}
KOU = {"audio": "kou.mp3", "speaker": "水奈瀬コウ", "avatar": ""}
REFS = [{"content": "はじめまして", "audios": [MAKI, KOU]}]


def run(coro):
    return asyncio.run(coro)


def fake_anki(model="Speaking_Coach_Dark", **values):
    anki = SyncingAnki([_model_note(9, model, Card_ID="SC_1", **values)])
    anki.find_notes = mock.AsyncMock(return_value=[9])  # type: ignore[method-assign]
    return anki


def open_menu(anki, link: str):
    msg = mock.MagicMock()
    msg.answer = mock.AsyncMock()
    action = DeepLinkParser.parse(link)
    run(audio_menu.start_audio_menu(msg, anki, _service(anki), action))
    (call,) = msg.answer.await_args_list
    return call.args[0], call.kwargs.get("reply_markup")


def press(anki, data: str):
    cb = mock.MagicMock()
    cb.data = data
    cb.answer = mock.AsyncMock()
    cb.message.edit_text = mock.AsyncMock()
    cb.message.edit_reply_markup = mock.AsyncMock()
    cb.message.delete = mock.AsyncMock()
    run(audio_menu.handle_delete(cb, anki, _service(anki)))
    (call,) = cb.message.edit_text.await_args_list
    return cb, call.args[0]


def delete_button(markup) -> str:
    return markup.inline_keyboard[0][0].callback_data


def test_a_reference_clip_shows_who_speaks_and_which_answer():
    anki = fake_anki(References=json.dumps(REFS))
    text, markup = open_menu(anki, "aud-References-0_1-SC_1")
    assert "水奈瀬コウ" in text and "はじめまして" in text and "參考範本" in text
    assert delete_button(markup) == f"aud:del:9:References:0:1:{audio_fingerprint(KOU)}"
    assert len(delete_button(markup).encode()) <= 64


def test_deleting_removes_only_that_clip():
    anki = fake_anki(References=json.dumps(REFS))
    _, markup = open_menu(anki, "aud-References-0_1-SC_1")
    cb, reply = press(anki, delete_button(markup))
    assert "已刪除" in reply and "水奈瀬コウ" in reply and "還有 1 段" in reply
    cb.message.edit_reply_markup.assert_awaited_once_with(reply_markup=None)
    ((_, fields),) = anki.updated
    assert AnkiJsonFieldManager.parse_field_string(fields["References"])[0]["audios"] == [MAKI]


def test_a_clip_changed_since_the_menu_is_not_deleted():
    anki = fake_anki(Prompt_Audios=json.dumps([MAKI]))
    _, markup = open_menu(anki, "aud-Prompt_Audios-0-SC_1")
    anki.notes[9].fields["Prompt_Audios"]["value"] = json.dumps([KOU])
    _, reply = press(anki, delete_button(markup))
    assert reply == audio_menu.AUDIO_GONE
    assert anki.updated == []


def test_an_expression_card_clip_can_be_deleted():
    anki = fake_anki("Expression_Master_Dark", Answer_Audios=json.dumps([MAKI]))
    _, markup = open_menu(anki, "aud-Answer_Audios-0-SC_1")
    _, reply = press(anki, delete_button(markup))
    assert "改寫後說法的語音" in reply and "還有 0 段" in reply


@pytest.mark.parametrize(
    "link",
    ["aud-References-0-SC_1", "aud-Prompt_Audios-0_1-SC_1", "aud-Prompt_Audios-x-SC_1", "aud-Recordings-0-SC_1"],
)
def test_a_link_that_does_not_fit_the_card_is_refused(link):
    anki = fake_anki(References=json.dumps(REFS), Prompt_Audios=json.dumps([MAKI]), Recordings="[]")
    text, markup = open_menu(anki, link)
    assert text == audio_menu.LINK_UNSUPPORTED
    assert markup is None


def test_a_clip_that_is_gone_is_reported():
    anki = fake_anki(References=json.dumps(REFS))
    text, _ = open_menu(anki, "aud-References-0_5-SC_1")
    assert text == audio_menu.AUDIO_GONE


def test_anki_unreachable_while_deleting_keeps_the_clip():
    anki = fake_anki(Prompt_Audios=json.dumps([MAKI]))
    _, markup = open_menu(anki, "aud-Prompt_Audios-0-SC_1")
    anki.get_notes_info = mock.AsyncMock(side_effect=AnkiConnectError("refused"))  # type: ignore[method-assign]
    _, reply = press(anki, delete_button(markup))
    assert "寫回 Anki 失敗" in reply and "語音還在" in reply


def test_close_deletes_the_menu():
    cb = mock.MagicMock()
    cb.answer = mock.AsyncMock()
    cb.message.delete = mock.AsyncMock()
    run(audio_menu.handle_close(cb))
    cb.message.delete.assert_awaited_once()
