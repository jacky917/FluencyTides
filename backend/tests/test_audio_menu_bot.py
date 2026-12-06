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


# =============================================================================
# 「⋯」選單（amenu）：上傳、刪除語音的清單、選一段後再確認
# =============================================================================


def open_more_menu(anki, link: str):
    msg = mock.MagicMock()
    msg.answer = mock.AsyncMock()
    run(audio_menu.start_audio_manage(msg, anki, _service(anki), DeepLinkParser.parse(link)))
    (call,) = msg.answer.await_args_list
    return call.args[0], call.kwargs.get("reply_markup")


def tap(handler, data: str, *args):
    cb = mock.MagicMock()
    cb.data = data
    cb.answer = mock.AsyncMock()
    cb.message.chat.id = 42
    cb.message.edit_text = mock.AsyncMock()
    cb.message.edit_reply_markup = mock.AsyncMock()
    run(handler(cb, *args))
    (call,) = cb.message.edit_text.await_args_list
    return call.args[0], call.kwargs.get("reply_markup")


def buttons(markup) -> list[tuple[str, str]]:
    return [(button.text, button.callback_data) for row in markup.inline_keyboard for button in row]


def test_the_more_menu_offers_upload_and_delete():
    anki = fake_anki(Prompt_Audios=json.dumps([MAKI, KOU]))
    text, markup = open_more_menu(anki, "amenu-Prompt_Audios-none-SC_1")
    assert "正面語音" in text and "2 段" in text
    assert [data for _, data in buttons(markup)] == [
        "aum:up:9:Prompt_Audios:none", "aum:del:9:Prompt_Audios:none", "aud:x"
    ]
    assert "mp3" in buttons(markup)[0][0]


def test_a_row_without_clips_offers_only_upload():
    anki = fake_anki(References=json.dumps([{"content": "はじめまして", "audios": []}]))
    text, markup = open_more_menu(anki, "amenu-References-0-SC_1")
    assert "はじめまして" in text and "還沒有語音" in text
    assert [data for _, data in buttons(markup)] == ["aum:up:9:References:0", "aud:x"]


@pytest.mark.parametrize("link", ["amenu-References-none-SC_1", "amenu-Prompt_Audios-0-SC_1", "amenu-Recordings-none-SC_1"])
def test_a_more_link_that_does_not_fit_the_card_is_refused(link):
    anki = fake_anki(References=json.dumps(REFS), Prompt_Audios=json.dumps([MAKI]), Recordings="[]")
    text, markup = open_more_menu(anki, link)
    assert text == audio_menu.LINK_UNSUPPORTED and markup is None


def test_upload_waits_for_the_audio_of_that_row():
    anki = fake_anki(References=json.dumps(REFS))
    states = mock.MagicMock()
    text, _ = tap(audio_menu.handle_upload, "aum:up:9:References:0", anki, states)
    assert "mp3" in text
    ((chat_id, state), _) = states.set_state.call_args
    assert chat_id == 42 and state.action == "add_audio" and state.card_id == "SC_1"
    assert state.extra == {"field_name": "References", "index": "0"}


def test_picking_a_clip_from_the_list_asks_again_then_deletes_only_it():
    anki = fake_anki(References=json.dumps(REFS))
    text, markup = tap(audio_menu.handle_delete_list, "aum:del:9:References:0", anki)
    assert "要刪除哪一段" in text
    picks = buttons(markup)
    assert [label for label, _ in picks] == ["🗑️ 1. 弦巻マキ", "🗑️ 2. 水奈瀬コウ", "✖️ 關閉"]
    assert all(len(data.encode()) <= 64 for _, data in picks)
    text, markup = tap(audio_menu.handle_pick, picks[1][1], anki)
    assert "水奈瀬コウ" in text
    _, reply = press(anki, delete_button(markup))
    assert "已刪除" in reply and "還有 1 段" in reply
    ((_, fields),) = anki.updated
    assert AnkiJsonFieldManager.parse_field_string(fields["References"])[0]["audios"] == [MAKI]


def test_a_clip_changed_after_the_list_is_not_offered():
    anki = fake_anki(Prompt_Audios=json.dumps([MAKI]))
    _, markup = tap(audio_menu.handle_delete_list, "aum:del:9:Prompt_Audios:none", anki)
    anki.notes[9].fields["Prompt_Audios"]["value"] = json.dumps([KOU])
    text, _ = tap(audio_menu.handle_pick, buttons(markup)[0][1], anki)
    assert text == audio_menu.AUDIO_GONE
