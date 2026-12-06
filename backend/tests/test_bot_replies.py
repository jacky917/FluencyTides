"""TG bot 回覆文字的測試（docs/archive/tg_bot_copy_review_2026-10-18.md 第 3 節與第 6 節）。

Tests for the Telegram bot replies: dynamic content is escaped so messages
are always deliverable, texts match the actual state, backticks are gone,
buttons always get an answer, and the expression flow no longer reuses
stale data from a previous round.

bot 預設 ``parse_mode=HTML``：每則回覆都以 :func:`_assert_tg_html` 檢查，只允許 Telegram 白名單
標籤，``&`` 一律是實體——不符合的話 Telegram 會拒收那則訊息。
"""

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from unittest import mock

import httpx
import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from app.bot.handlers import callbacks, commands, media, messages, voice
from app.bot.handlers.fsm import expression_fsm, speaking_fsm, vocabulary_fsm
from app.bot.handlers.fsm.expression_fsm import ExpressionStates
from app.bot.state import UserState, UserStateManager
from app.bot.utils import texts
from app.core.config import settings
from app.core.exceptions import (
    AnkiServiceError,
    AudioEvaluatorUnavailableError,
    FailureKind,
    FluencyTidesError,
    LLMServiceError,
    STTServiceError,
)
from app.infrastructure.anki.client import AnkiActionError, AnkiConnectError, AnkiConnectTimeoutError
from app.services import avatar_service
from app.services.task_handlers.registry import handler_registry

CHAT_ID = 7
#: 假訊息共用的訊息 ID：送出的提問與之後按的按鈕預設是同一則（人脈卡只認目前提問訊息上的按鈕）。
#: 要模擬舊訊息或連點，測試自己改 ``query.message.message_id``。
MESSAGE_ID = 100
NASTY = "A<b>&C"  # 含 < 與 &：不轉義的話 Telegram 會拒收整則訊息

_ALLOWED_TAG = re.compile(r"</?(b|i|u|s|code|pre|blockquote|a)( [^<>]*)?>")
_ENTITY = re.compile(r"&(#\d+|#x[0-9a-fA-F]+|[a-zA-Z]+);")


def _assert_tg_html(text: str) -> None:
    """Telegram HTML 模式下送得出去：只有白名單標籤，& 都是實體，沒有字面反引號。"""
    stripped = _ALLOWED_TAG.sub("", text)
    assert "<" not in stripped and ">" not in stripped, text
    assert "&" not in _ENTITY.sub("", stripped), text
    assert "`" not in text, text


def _run(coro):
    return asyncio.run(coro)


def _message(text: str = "", user_id: int = 1):
    message = mock.MagicMock()
    message.text = text
    message.chat.id = CHAT_ID
    message.from_user.id = user_id
    message.message_id = MESSAGE_ID
    status = mock.MagicMock()
    status.message_id = MESSAGE_ID
    status.edit_text = mock.AsyncMock()
    status.delete = mock.AsyncMock()
    message.answer = mock.AsyncMock(return_value=status)
    message.reply = mock.AsyncMock(return_value=status)
    message.edit_reply_markup = mock.AsyncMock()
    message.bot = None
    return message, status


def _callback(data: str, user_id: int = 1):
    query = mock.MagicMock()
    query.data = data
    query.from_user.id = user_id
    query.message.chat.id = CHAT_ID
    query.message.message_id = MESSAGE_ID
    query.message.edit_text = mock.AsyncMock()
    query.message.edit_reply_markup = mock.AsyncMock()
    query.message.delete = mock.AsyncMock()
    query.message.answer = mock.AsyncMock()
    query.message.answer.return_value.message_id = MESSAGE_ID
    query.answer = mock.AsyncMock()
    return query


def _fsm() -> FSMContext:
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=CHAT_ID, user_id=1))


def _sent(mock_method) -> list[str]:
    """一個 AsyncMock（answer / edit_text）送出的所有文字。"""
    return [call.args[0] for call in mock_method.await_args_list]


def _note_service(**overrides):
    """假的 NoteService：寫入成功、同步沒有提醒；``overrides`` 換掉個別屬性。"""
    service = mock.MagicMock()
    service.run_action = mock.AsyncMock(return_value=None)
    service.create = mock.AsyncMock(return_value={"note_ids": [1, 2, 3], "deck": "D", "sync_warning": None})
    service.sync_after_write = mock.AsyncMock(return_value=None)
    for name, value in overrides.items():
        setattr(service, name, value)
    return service


def _reference_fields():
    """兩種口說卡宣告的參考答案欄位（空的）：錄音評分要求宣告的欄位在筆記上。"""
    return {name: {"value": "[]"} for name in ("References", "References_ZH", "References_JA", "References_EN")}


def _anki(**overrides):
    client = mock.MagicMock()
    client.sync = mock.AsyncMock()
    client.find_notes = mock.AsyncMock(return_value=[1])
    # 對話卡：錄音評分依筆記類型找 handler（voice.py 讀 handler 的 RECORDING_EVAL），參考答案欄位要在筆記上
    note = mock.MagicMock(noteId=1, fields=_reference_fields(), modelName="Speaking_Coach_Dark")
    client.get_notes_info = mock.AsyncMock(return_value=[note])
    client.store_media_file = mock.AsyncMock()
    for name, value in overrides.items():
        setattr(client, name, value)
    return client


# ----------------------------------------------------------------------
# 共用文字與同步警告
# ----------------------------------------------------------------------


def test_field_label_and_upload_done_text_are_escaped():
    """欄位名稱用中文（含三語卡的語言）；說話者名稱是使用者輸入，一律轉義。"""
    assert texts.field_label("References") == "參考範本"
    assert texts.field_label("References_JA").startswith("參考範本（")
    done = texts.upload_done_text("Recordings", NASTY, "")
    _assert_tg_html(done)
    assert "A&lt;b&gt;&amp;C" in done and "歷史錄音" in done


@pytest.mark.parametrize(
    ("error", "needs_someone_at_anki"),
    [
        # AnkiConnect 實際的訊息；同步的錯誤是 Anki 有回應、動作回報錯誤（AnkiActionError）
        (AnkiActionError("Sync status 2 not one of [0, 1]"), True),
        (AnkiActionError("Sync status 3 not one of [0, 1]"), True),
        (AnkiActionError("Sync status 4 not one of [0, 1]"), True),
        (AnkiActionError("Sync status 5 not one of [0, 1]"), True),
        (AnkiActionError("ChangesRequired"), True),
        (AnkiActionError("sync: auth not configured"), True),
        (AnkiConnectError("timeout"), False),
        # 只看 sync_issue，不比對訊息文字：訊息裡碰巧有「衝突」不算全量同步
        (AnkiConnectError("牌組名稱衝突"), False),
    ],
    ids=[
        "both-changed", "download-only", "upload-only", "unknown-status", "no-status", "not-logged-in",
        "other", "wording-is-not-a-verdict",
    ],
)
def test_sync_warning_says_data_is_written(error, needs_someone_at_anki):
    """同步失敗時資料其實已寫進 Anki，要說清楚。要人到 Anki 處理時帶上客戶端給的做法（再試也不會好）；其他說會再試。

    做法的措辭由客戶端決定（``test_dashboard`` 管），這裡只看提醒有沒有把它帶出來。
    """
    client = _anki(sync=mock.AsyncMock(side_effect=error))
    warning = _run(callbacks._sync_with_warning(client))
    assert "已寫入 Anki" in warning and "即可解決" not in warning
    assert (error.message in warning) is needs_someone_at_anki
    assert ("下次操作會再試" in warning) is not needs_someone_at_anki
    _assert_tg_html(warning)


# ----------------------------------------------------------------------
# 指令與 Deep Link（commands.py）
# ----------------------------------------------------------------------


def _start(payload: str, anki=None, manager=None):
    message, status = _message(f"/start {payload}")
    _run(commands.command_start_handler(message, anki or _anki(), manager or UserStateManager(), mock.MagicMock()))
    return message, status


def test_unknown_link_does_not_suggest_typing_a_word():
    """無法辨識的連結：不叫使用者「直接傳單字」（那不會建卡），也不回顯未轉義的 payload。"""
    message, _ = _start("weird<&>payload")
    [reply] = _sent(message.answer)
    _assert_tg_html(reply)
    assert "直接傳送單字" not in reply and "weird" not in reply


def test_tts_link_for_a_missing_card_says_so():
    """卡片上的 AI 語音連結：卡片不在了要說原因，不能按了沒反應（完整流程見 test_tts_bot.py）。"""
    message, _ = _start("ttsaudio-Prompt_Audios-0-SC_1", anki=_anki(find_notes=mock.AsyncMock(return_value=[])))
    assert _sent(message.answer) == [texts.CARD_NOT_FOUND]


def test_card_not_found_does_not_blame_anki_being_closed():
    """連得上 Anki 但找不到卡：說可能已刪除或尚未同步，不說「請確認 Anki 是否正在執行」。"""
    message, _ = _start("rec-Recordings-0-SC_1", anki=_anki(find_notes=mock.AsyncMock(return_value=[])))
    assert _sent(message.answer) == [texts.CARD_NOT_FOUND]


def test_add_audio_prompt_says_voice_messages_and_audio_files_work():
    """上傳模式收語音訊息與 mp3 等音檔：明說可以傳哪些與時限，欄位用中文名。"""
    manager = UserStateManager()
    message, _ = _start("addaudio-References-0-SC_1", manager=manager)
    [reply] = _sent(message.answer)
    _assert_tg_html(reply)
    assert "語音訊息" in reply and "mp3" in reply and "不收" not in reply
    assert f"{settings.TG_STATE_EXPIRE_MINUTES} 分鐘" in reply
    assert "參考範本" in reply and "SC_1" not in reply
    assert manager.get_state(CHAT_ID).action == "add_audio"


def _delete_link(items, index="0", field="References", model="Speaking_Coach_Dark", raw=None):
    """點卡面的刪除連結：經真的 NoteService 與對話卡（或三語卡）的 delete_entry；Anki 是假的。"""
    import json

    from tests.test_note_service import SyncingAnki, _model_note, _service

    class CardIdAnki(SyncingAnki):
        """以 Card_ID 找得到這張卡。"""

        async def find_notes(self, query: str) -> list[int]:
            return list(self.notes) if "Card_ID" in query else await super().find_notes(query)

    value = json.dumps(items, ensure_ascii=False) if raw is None else raw
    anki = CardIdAnki([_model_note(1, model, **{field: value})])
    message, _ = _message()
    action = commands.DeepLinkParser.parse(f"del-{field}-{index}-SC_1")
    _run(commands._handle_delete_entry(message, anki, _service(anki), action))
    return _sent(message.answer), anki


def test_deleted_entry_preview_is_escaped():
    """刪除的條目內容是使用者資料：轉義後才送得出去——送不出去的話使用者再點一次會刪到下一筆。"""
    [reply], anki = _delete_link([{"content": NASTY}, {"content": "next"}])
    _assert_tg_html(reply)
    assert "已刪除參考範本" in reply and "A&lt;b&gt;&amp;C" in reply and "剩 1 筆" in reply
    # 經 handler 的 delete_entry 寫回剩下的那一筆，再同步
    [(note_id, fields)] = anki.updated
    assert note_id == 1 and "next" in fields["References"] and "A&lt;b" not in fields["References"]
    assert anki.syncs[-1] == {"raise_errors": True, "force": True}


def test_stale_delete_link_explains_the_entry_is_gone():
    """索引超出範圍（卡片畫面還沒更新）：說這筆已不存在，不顯示索引與欄位英文名。"""
    [reply], anki = _delete_link([{"content": "only"}], index="5")
    assert reply == commands._ENTRY_GONE
    assert anki.updated == []


def test_delete_link_does_not_delete_a_shifted_entry():
    """讀完到刪除之間別處刪了前面一筆（序號指到別筆）：不刪，說這筆已不存在。"""
    from tests.test_note_service import SyncingAnki

    items = [{"content": "first"}, {"content": "second"}]
    original_get = SyncingAnki.get_notes_info
    calls = []

    async def shifting(self, notes):
        result = await original_get(self, notes)
        calls.append(1)
        if len(calls) > 1:  # 刪除時重讀：前面那一筆已經被別處刪掉
            import json

            result[0].fields["References"]["value"] = json.dumps(items[1:])
        return result

    with mock.patch.object(SyncingAnki, "get_notes_info", shifting):
        [reply], anki = _delete_link(items)
    assert reply == commands._ENTRY_GONE
    assert anki.updated == []


def test_delete_link_on_a_card_without_entries_is_unsupported():
    """不是口說卡的刪除連結（以前只要欄位名對得上就刪）：說不支援，什麼都不寫。"""
    from tests.test_handler_base import V2

    [reply], anki = _delete_link([], field="Expression", model=V2, raw="x")
    assert reply == "❌ 這個刪除連結不支援，請回 Anki 重新點。"
    assert anki.updated == []


def test_too_long_speaker_name_asks_again():
    """說話者名稱太長：狀態留著，請使用者再輸入一次，不必重新上傳。"""
    manager = UserStateManager()
    manager.set_state(CHAT_ID, UserState(
        action="wait_speaker_name", card_id="SC_1",
        extra={"field_name": "References", "index": "0", "audio_filename": "a.mp3", "avatar": ""},
    ))
    message, _ = _message("長" * 201)
    service = _note_service()
    _run(messages.process_word_handler(message, service, manager, _anki()))
    assert "太長" in message.reply.await_args.args[0]
    service.run_action.assert_not_awaited()
    assert manager.get_state(CHAT_ID).action == "wait_speaker_name"


def test_delete_last_entry_of_a_trilingual_recording():
    """三語卡的錄音（Recordings_JA）也走同一個動作；last 是最後一筆。"""
    [reply], anki = _delete_link([{"date": "2026-11-01"}, {"date": "2026-11-02"}], index="last",
                                 field="Recordings_JA", model="Speaking_Trilingual_Dark")
    assert "已刪除歷史錄音（日）：2026-11-02" in reply and "剩 1 筆" in reply
    [(_, fields)] = anki.updated
    assert "2026-11-01" in fields["Recordings_JA"] and "2026-11-02" not in fields["Recordings_JA"]


@pytest.mark.parametrize(
    ("field", "raw", "index", "expected"),
    [
        ("References", "", "0", "❌ 參考範本已經沒有資料。"),
        ("References", "[]", "last", "❌ 參考範本已經沒有資料。"),
        ("Context", "x", "0", "❌ 這個刪除連結不支援，請回 Anki 重新點。"),
        ("References", "[]", "first", "❌ 這個刪除連結不支援，請回 Anki 重新點。"),
        ("References", '[{"content": "x"', "0", "❌ 參考範本的資料無法解析："),
    ],
    ids=["blank-field", "last-of-empty", "field-not-deletable", "bad-index", "corrupted"],
)
def test_delete_link_refusals_write_nothing(field, raw, index, expected):
    """沒有資料、不能刪的欄位、序號格式不對、資料壞了：說明原因，什麼都不寫。"""
    [reply], anki = _delete_link([], index=index, field=field, raw=raw)
    assert reply.startswith(expected)
    assert anki.updated == [] and anki.syncs == [{"raise_errors": False, "force": False}]


def test_sync_command_reports_scanned_cards_and_escapes_errors():
    """/sync：說清理失效關聯並顯示掃描張數；錯誤訊息轉義。"""
    from app.services.relation_service import RelationSyncResult

    message, status = _message("/sync")
    result = RelationSyncResult(scanned_notes=3, orphan_notes=1, deleted=2, considered=5, ankiweb_synced=True)
    relations = mock.MagicMock(sync_with_anki=mock.AsyncMock(return_value=result))
    _run(commands.command_sync_handler(message, _anki(), relations))
    assert _sent(status.edit_text) == ["✅ 清理完成：掃描 3 張筆記，移除 2 筆失效關聯。"]

    message, status = _message("/sync")
    relations = mock.MagicMock(sync_with_anki=mock.AsyncMock(side_effect=AnkiConnectError("<Response [500]> & more")))
    _run(commands.command_sync_handler(message, _anki(), relations))
    [failed] = _sent(status.edit_text)
    _assert_tg_html(failed)
    assert failed.startswith("❌ 清理失敗（連不上 Anki，未刪除任何關聯）：")

    # Anki 有回應但回報錯誤（例如收藏未載入）：不說成連不上

    message, status = _message("/sync")
    relations = mock.MagicMock(sync_with_anki=mock.AsyncMock(side_effect=AnkiActionError("collection is not available")))
    _run(commands.command_sync_handler(message, _anki(), relations))
    assert _sent(status.edit_text)[0].startswith("❌ 清理失敗（Anki 回報錯誤，未刪除任何關聯）：")


def test_sync_command_mentions_a_failed_ankiweb_sync():
    """清理前與 AnkiWeb 同步失敗：清理照做，但說明這次以本機收藏為準。"""
    from app.services.relation_service import RelationSyncResult

    message, status = _message("/sync")
    result = RelationSyncResult(scanned_notes=3, orphan_notes=0, deleted=0, considered=5, ankiweb_synced=False)
    relations = mock.MagicMock(sync_with_anki=mock.AsyncMock(return_value=result))
    _run(commands.command_sync_handler(message, _anki(), relations))
    [reply] = _sent(status.edit_text)
    assert reply.startswith("✅ 清理完成") and "AnkiWeb 同步失敗" in reply


def test_sync_command_reports_database_errors():
    """資料庫錯誤（非業務例外）也要更新狀態訊息，不能停在「⏳ 清理中」。"""
    from sqlalchemy.exc import OperationalError

    message, status = _message("/sync")
    error = OperationalError("DELETE", {}, Exception("database is locked"))
    relations = mock.MagicMock(sync_with_anki=mock.AsyncMock(side_effect=error))
    _run(commands.command_sync_handler(message, _anki(), relations))
    [failed] = _sent(status.edit_text)
    _assert_tg_html(failed)
    assert failed.startswith("❌ 清理失敗（資料庫錯誤，未刪除任何關聯）")


def test_sync_command_reports_other_business_errors():
    """拒絕以外的業務錯誤：同樣更新狀態訊息並說明沒有刪除。"""
    message, status = _message("/sync")
    relations = mock.MagicMock(sync_with_anki=mock.AsyncMock(side_effect=FluencyTidesError("<x> & y")))
    _run(commands.command_sync_handler(message, _anki(), relations))
    [failed] = _sent(status.edit_text)
    _assert_tg_html(failed)
    assert failed.startswith("❌ 清理失敗（未刪除任何關聯）：")


def test_sync_command_explains_a_refusal():
    """服務層拒絕清理（Anki 回傳 0 張筆記）：說明沒有清理與原因，不說成失敗。"""
    from app.core.exceptions import RelationSyncEmptyAnkiError

    message, status = _message("/sync")
    error = RelationSyncEmptyAnkiError("Anki 回傳 0 張筆記，為避免誤刪已停止清理。")
    relations = mock.MagicMock(sync_with_anki=mock.AsyncMock(side_effect=error))
    _run(commands.command_sync_handler(message, _anki(), relations))
    [reply] = _sent(status.edit_text)
    _assert_tg_html(reply)
    assert reply.startswith("⚠️ 沒有清理：") and "0 張筆記" in reply and "網頁" not in reply


def test_sync_command_points_to_the_web_for_a_forced_cleanup():
    """要刪超過一半而被擋：TG 不提供強制，指出到網頁確認強制清理。"""
    from app.core.exceptions import RelationSyncNeedsForceError

    message, status = _message("/sync")
    error = RelationSyncNeedsForceError("將刪除 30 / 40 筆關聯（超過一半）", to_delete=30, considered=40)
    relations = mock.MagicMock(sync_with_anki=mock.AsyncMock(side_effect=error))
    _run(commands.command_sync_handler(message, _anki(), relations))
    [reply] = _sent(status.edit_text)
    _assert_tg_html(reply)
    assert reply.startswith("⚠️ 沒有清理：") and "Knowledge Graph" in reply


# ----------------------------------------------------------------------
# 兜底文字（messages.py）與說話者名稱
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        (None, "💡 用 /newcard 新增卡片，/help 查看說明。"),
        ("recording", "🎙️ 正在等語音訊息，文字不會被處理。"),
        ("add_audio", "🎙️ 正在等語音訊息，文字不會被處理。"),
        ("wait_avatar_selection", "請點上方按鈕選擇頭像。"),
        ("wait_avatar_upload", "🖼️ 請傳一張照片。"),
    ],
)
def test_fallback_reply_matches_the_waiting_state(action, expected):
    """沒被接住的文字：依目前在等什麼回覆，不說成「不在任何流程中」，也不用 ❌。"""
    manager = UserStateManager()
    if action:
        manager.set_state(CHAT_ID, UserState(action=action, card_id="SC_1"))
    message, _ = _message("hello")
    _run(messages.process_word_handler(message, _note_service(), manager, _anki()))
    assert _sent(message.reply) == [expected]


def test_speaker_name_is_escaped_in_the_confirmation():
    """說話者名稱含 < 或 & 時確認訊息仍送得出去（否則已寫入卻停在「寫入中」）。"""
    manager = UserStateManager()
    manager.set_state(CHAT_ID, UserState(action="wait_speaker_name", card_id="SC_1", extra={"field_name": "References"}))
    service = _note_service()
    message, status = _message(NASTY)
    _run(messages.process_word_handler(message, service, manager, _anki()))
    [done] = _sent(status.edit_text)
    _assert_tg_html(done)
    assert "A&lt;b&gt;&amp;C" in done
    # 經服務層的 add_audio 動作寫回（由筆記類型找 handler，三語卡不會再寫錯 handler）
    note_id, action, params = service.run_action.await_args.args
    assert (note_id, action) == (1, "add_audio")
    assert params["speaker"] == NASTY and params["field_name"] == "References"
    assert manager.get_state(CHAT_ID) is None


def test_speaker_name_write_back_when_card_vanished():
    """寫回前卡片剛好被刪（notes_info 為空）：回「找不到卡片」並清狀態，不會 IndexError 卡在「寫入中」。"""
    manager = UserStateManager()
    manager.set_state(CHAT_ID, UserState(action="wait_speaker_name", card_id="SC_1", extra={"field_name": "References"}))
    message, status = _message("John")
    anki = _anki(get_notes_info=mock.AsyncMock(return_value=[]))
    service = _note_service()
    _run(messages.process_word_handler(message, service, manager, anki))
    assert _sent(status.edit_text) == [texts.CARD_NOT_FOUND]
    service.run_action.assert_not_awaited()
    assert manager.get_state(CHAT_ID) is None


def test_write_back_failure_says_how_to_retry():
    """寫回失敗（狀態已清）：附重新進入的入口，錯誤訊息轉義。"""
    manager = UserStateManager()
    manager.set_state(CHAT_ID, UserState(action="wait_speaker_name", card_id="SC_1", extra={"field_name": "References"}))
    service = _note_service(run_action=mock.AsyncMock(side_effect=AnkiConnectError("<bad> & worse")))
    message, status = _message("John")
    _run(messages.process_word_handler(message, service, manager, _anki()))
    [failed] = _sent(status.edit_text)
    _assert_tg_html(failed)
    assert texts.UPLOAD_RETRY in failed


def test_error_detail_never_empty():
    """例外字串是空的（例如 TimeoutError()）時退回類別名，免得「失敗：」後面什麼都沒有。"""
    assert texts.error_detail(TimeoutError()) == "TimeoutError"


# ----------------------------------------------------------------------
# 頭像按鈕（callbacks.py）
# ----------------------------------------------------------------------


def test_expired_avatar_buttons_say_how_to_restart():
    """頭像流程已過期的按鈕：提示回 Anki 重新點「＋」，不是籠統的「請重新操作」。"""
    query = _callback("avatar_upload")
    _run(callbacks.handle_avatar_upload(query, UserStateManager()))
    query.answer.assert_awaited_once_with(texts.UPLOAD_EXPIRED_ALERT, show_alert=True)


def test_system_avatar_buttons_use_indices_within_64_bytes(tmp_path):
    """系統頭像的 callback data 用序號：中文或長檔名也不會超過 64 bytes（超過整個鍵盤會被拒收）；
    按鈕會被 answer，不會一直轉圈。"""
    (tmp_path / ("很長的中文頭像檔名" * 4 + ".png")).write_bytes(b"x")
    (tmp_path / "coach.jpg").write_bytes(b"x")
    manager = UserStateManager()
    manager.set_state(CHAT_ID, UserState(action="wait_avatar_selection", card_id="SC_1"))
    query = _callback("avatar_sys")
    with mock.patch.object(avatar_service, "AVATARS_DIR", tmp_path):
        _run(callbacks.handle_avatar_sys(query, manager))

    query.answer.assert_awaited_once_with()
    markup = query.message.edit_text.await_args.kwargs["reply_markup"]
    data = [button.callback_data for row in markup.inline_keyboard for button in row]
    assert data == ["avatar_sel_0", "avatar_sel_1", "avatar_back"]
    assert all(len(item.encode("utf-8")) <= 64 for item in data)


def test_avatar_choice_survives_directory_changes(tmp_path):
    """顯示選單後目錄多了一張排序在前面的頭像（別人剛上傳的自訂頭像也存在這裡）：
    按原本的按鈕仍選到使用者看到的那一張，不會因序號位移選錯。"""
    (tmp_path / "coach.jpg").write_bytes(b"x")
    manager = UserStateManager()
    manager.set_state(CHAT_ID, UserState(action="wait_avatar_selection", card_id="SC_1"))
    with mock.patch.object(avatar_service, "AVATARS_DIR", tmp_path):
        _run(callbacks.handle_avatar_sys(_callback("avatar_sys"), manager))
        (tmp_path / "avatar_1_20261018.jpg").write_bytes(b"x")  # 排在 coach.jpg 前面
        query = _callback("avatar_sel_0")
        with mock.patch.object(callbacks, "_execute_final_update", mock.AsyncMock()) as final:
            _run(callbacks.handle_avatar_sys_select(query, manager, _anki(), _note_service()))

    filename, speaker = final.await_args.args[4], final.await_args.args[5]
    assert (filename, speaker) == ("coach.jpg", "coach")


@pytest.mark.parametrize("data", ["avatar_sel_9", "avatar_sel_coach.jpg"], ids=["out-of-range", "old-filename-format"])
def test_stale_system_avatar_selection_is_expired(tmp_path, data):
    """頭像目錄變了、或舊格式（以檔名當 callback data）的按鈕：當成過期，不會選錯頭像。"""
    (tmp_path / "coach.jpg").write_bytes(b"x")
    manager = UserStateManager()
    manager.set_state(CHAT_ID, UserState(action="wait_avatar_selection", card_id="SC_1"))
    query = _callback(data)
    with mock.patch.object(avatar_service, "AVATARS_DIR", tmp_path):
        _run(callbacks.handle_avatar_sys_select(query, manager, _anki(), _note_service()))
    query.answer.assert_awaited_once_with(texts.UPLOAD_EXPIRED_ALERT, show_alert=True)


# ----------------------------------------------------------------------
# 圖片與崩潰警報（media.py、alerts.py）
# ----------------------------------------------------------------------


def test_photo_failure_is_escaped_and_says_send_again():
    """圖片處理失敗（狀態沒推進）：錯誤訊息轉義，並說「請再傳一次」。"""
    from aiogram.exceptions import TelegramBadRequest

    manager = UserStateManager()
    manager.set_state(CHAT_ID, UserState(action="wait_avatar_upload", card_id="SC_1"))
    message, status = _message()
    message.bot = mock.MagicMock()
    message.bot.get_file = mock.AsyncMock(side_effect=TelegramBadRequest(method=mock.MagicMock(), message="<bad> & worse"))
    _run(media.process_photo_handler(message, manager, _anki()))
    [failed] = _sent(status.edit_text)
    _assert_tg_html(failed)
    assert "請再傳一次" in failed


def test_crash_alert_is_escaped_and_bounded():
    """崩潰警報：repr(exc) 常含 <…>、URL 含 &——轉義並限制長度，否則警報常被 Telegram 拒收。"""
    from app.bot import alerts

    post = mock.AsyncMock(return_value=mock.MagicMock())
    client = mock.MagicMock()
    client.__aenter__ = mock.AsyncMock(return_value=mock.MagicMock(post=post))
    client.__aexit__ = mock.AsyncMock(return_value=False)
    with mock.patch.object(settings, "TG_BOT_TOKEN", "t"), mock.patch.object(settings, "TG_ADMIN_CHAT_ID", 1), \
         mock.patch.object(alerts.httpx, "AsyncClient", return_value=client):
        _run(alerts.send_crash_alert("https://x/api?a=1&b=2", "POST", "<Response [500]>" + "x" * 5000))

    text = post.await_args.kwargs["json"]["text"]
    _assert_tg_html(text)
    assert len(text) < 4096


class _Records(logging.Handler):
    """收下 log 紀錄的 handler（直接掛在 logger 上，不受全域 logging 設定影響）。"""

    def __init__(self) -> None:
        super().__init__(level=0)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def _send_crash_alert_through(respond, token: str, url: str = "https://x/api") -> None:
    """送一次崩潰警報：用真的 httpx 客戶端（它自己的 log 才會出現），回應由 ``respond`` 決定，不連網路。"""
    from app.bot import alerts

    real_client = httpx.AsyncClient

    def client(**kwargs):
        return real_client(transport=httpx.MockTransport(respond), **kwargs)

    with (
        mock.patch.object(settings, "TG_BOT_TOKEN", token),
        mock.patch.object(settings, "TG_ADMIN_CHAT_ID", 1),
        mock.patch.object(alerts.httpx, "AsyncClient", client),
    ):
        _run(alerts.send_crash_alert(url, "POST", "boom"))


def _fails_naming_the_url(request: httpx.Request) -> httpx.Response:
    """假的傳輸層錯誤，訊息裡有完整網址（含 token）：不是狀態碼錯誤的例外也可能帶網址。"""
    raise RuntimeError(f"cannot send to {request.url}")


@pytest.mark.parametrize(
    ("respond", "url_is_logged", "failure"),
    [
        (lambda request: httpx.Response(200, json={"ok": True}), True, None),
        (lambda request: httpx.Response(401, json={"ok": False, "description": "Unauthorized"}), True, "HTTP 401"),
        # httpx 只在收到回應時記請求那一行；連不上時 log 裡沒有網址
        (mock.Mock(side_effect=httpx.ConnectError("All connection attempts failed")), False, "ConnectError"),
        (_fails_naming_the_url, True, "RuntimeError"),
    ],
    ids=["sent", "rejected", "unreachable", "error-text-has-the-url"],
)
def test_crash_alert_keeps_the_bot_token_out_of_the_logs(respond, url_is_logged, failure):
    """bot token 在 Bot API 的網址裡：httpx 自己的請求 log、失敗時的錯誤訊息都不能把它寫進 log。"""
    from app.bot import alerts

    token = "123456789:AAFakeTokenFakeTokenFakeTokenFakeTok"
    records = _Records()
    watched = [logging.getLogger("httpx"), logging.getLogger(alerts.__name__)]
    levels = [watched_logger.level for watched_logger in watched]
    for watched_logger in watched:
        watched_logger.addHandler(records)
        watched_logger.setLevel(logging.DEBUG)
    try:
        _send_crash_alert_through(respond, token)
    finally:
        for watched_logger, level in zip(watched, levels):
            watched_logger.removeHandler(records)
            watched_logger.setLevel(level)

    logged = " | ".join(records.messages)
    assert logged, "這個測試要看得到 log 才有意義"
    assert token not in logged and "AAFakeToken" not in logged
    # 網址有進 log 的情況：網址還在，只是 token 被遮掉
    assert ("api.telegram.org/bot<redacted>/sendMessage" in logged) is url_is_logged
    if failure:
        assert failure in logged, "失敗的原因要留在 log 裡"


def test_crash_alert_failure_log_says_why_and_which_alert():
    """送不出去時 log 要留得下原因（狀態碼與 Telegram 的回應）、送給誰、原本要通知哪個請求：這是沒通知到的唯一紀錄。"""
    from app.bot import alerts

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"ok": False, "description": "Bad Request: chat not found"})

    with mock.patch.object(alerts.logger, "error") as error:
        _send_crash_alert_through(respond, "1:t", url="https://x/api?q=private-search")

    message = error.call_args.args[0] % error.call_args.args[1:]
    assert "HTTP 400" in message and "chat not found" in message
    assert "chat_id=1" in message and "POST https://x/api" in message
    # 查詢字串不進 log（崩潰本身的 log 也只記路徑）
    assert "private-search" not in message


def test_spawned_crash_alert_is_held_until_it_finishes():
    """背景發送的警報要有人持有到完成：事件迴圈對 task 只有弱參照，沒人持有的可能做到一半被回收。"""
    from app.bot import alerts

    async def scenario() -> tuple[int, int]:
        started, release = asyncio.Event(), asyncio.Event()

        async def slow_send(**kwargs) -> None:
            started.set()
            await release.wait()

        with mock.patch.object(alerts, "send_crash_alert", slow_send):
            alerts.spawn_crash_alert("https://x/api", "POST", "boom")
            await started.wait()
            held_while_running = len(alerts._pending_alerts)
            release.set()
            for _ in range(3):
                await asyncio.sleep(0)
        return held_while_running, len(alerts._pending_alerts)

    assert _run(scenario()) == (1, 0)


def test_spawning_a_crash_alert_needs_a_running_loop():
    """沒有事件迴圈時拋 RuntimeError（呼叫端據此改記 log），而且不留下沒被 await 的 coroutine。"""
    from app.bot import alerts

    with mock.patch.object(alerts, "send_crash_alert") as send, pytest.raises(RuntimeError):
        alerts.spawn_crash_alert("https://x/api", "POST", "boom")
    send.assert_not_called()


def test_redact_bot_token_leaves_other_text_alone():
    from app.bot.alerts import redact_bot_token

    assert redact_bot_token("POST https://api.telegram.org/bot1:Ab_-9/sendMessage 200") == (
        "POST https://api.telegram.org/bot<redacted>/sendMessage 200"
    )
    # 下載檔案的網址（/file/bot…）也遮
    assert redact_bot_token("https://api.telegram.org/file/bot1:Ab_-9/photos/x.jpg") == (
        "https://api.telegram.org/file/bot<redacted>/photos/x.jpg"
    )
    # 不是 Bot API 網址的 /bot… 路徑不動（後面沒有 <數字>:<密鑰>）
    assert redact_bot_token("GET http://anki/bots/1 and /bot-status") == "GET http://anki/bots/1 and /bot-status"


def test_bot_token_filter_is_on_the_httpx_logger():
    """過濾器要掛在 httpx 的 logger 上才擋得到 httpx 自己的請求 log；import 這個模組就要裝好。"""
    from app.bot import alerts

    assert any(isinstance(item, alerts._RedactBotToken) for item in logging.getLogger("httpx").filters)


def test_bot_token_filter_never_raises():
    """過濾器在呼叫端的 log 呼叫裡執行：訊息組不出來（格式和參數對不上）也不能拋錯，否則會打斷那個 httpx 請求。"""
    from app.bot import alerts

    broken = logging.LogRecord("httpx", logging.INFO, __file__, 1, "HTTP Request: %d %d", ("only-one",), None)
    assert alerts._RedactBotToken().filter(broken) is True
    # 原樣放行，交給 handler 回報格式錯誤
    assert broken.msg == "HTTP Request: %d %d" and broken.args == ("only-one",)


# ----------------------------------------------------------------------
# 語音與評分（voice.py、stt_diff）
# ----------------------------------------------------------------------


def _plan():
    """真的評分計畫：.env 那一層的 listen，沒有其他能力（``evaluation_metadata`` 讀的是實際的欄位）。"""
    from app.infrastructure.audio_evaluator.factory import EvaluatorPlan
    from app.infrastructure.llm.routing import ResolvedRoute, RouteChoice

    strategy = ResolvedRoute(
        "recording_eval.speaking_coach", "env", None, capability="audio_eval", env_choice=RouteChoice("listen", "", None)
    )
    return EvaluatorPlan("recording_eval.speaking_coach", strategy, {})


def _evaluator_patch(evaluator):
    """讓 voice 依 handler 的用途鍵取得的評分器是 ``evaluator``；None＝依設定建不出評分器。"""
    if evaluator is None:
        side_effect = AudioEvaluatorUnavailableError("錄音評分器無法建立：AUDIO_API_KEY 未設定")
        return mock.patch.object(voice, "evaluator_for", mock.AsyncMock(side_effect=side_effect))
    return mock.patch.object(voice, "evaluator_for", mock.AsyncMock(return_value=(evaluator, _plan())))


def _voice(manager, evaluator=None, anki=None, note_service=None):
    message, status = _message()
    message.voice = mock.MagicMock(file_id="f")
    message.bot = mock.MagicMock()
    message.bot.get_file = mock.AsyncMock(return_value=mock.MagicMock(file_path="p"))
    message.bot.download_file = mock.AsyncMock()
    with _evaluator_patch(evaluator):
        _run(voice.process_voice_handler(message, anki or _anki(), note_service or _note_service(), manager))
    return message, status


def _recording_state():
    manager = UserStateManager()
    manager.set_state(CHAT_ID, UserState(action="recording", card_id="SC_1", extra={"field_name": "Recordings"}))
    return manager


def test_voice_without_task_mentions_the_time_limit():
    message, _ = _voice(UserStateManager())
    [reply] = _sent(message.reply)
    assert reply.startswith("⌛ 沒有等待中的錄音") and f"{settings.TG_STATE_EXPIRE_MINUTES} 分鐘" in reply


def test_missing_evaluator_keeps_recording_mode_and_says_so():
    """依設定建不出評分器：狀態沒清，說明原因，改好設定後可在時限內重傳；音檔還沒存進 Anki。"""
    manager = _recording_state()
    anki = _anki()
    _, status = _voice(manager, evaluator=None, anki=anki)
    anki.store_media_file.assert_not_called()
    last = _sent(status.edit_text)[-1]
    _assert_tg_html(last)
    assert "AUDIO_API_KEY 未設定" in last and "改好設定後" in last
    assert manager.get_state(CHAT_ID) is not None


def test_unexpected_error_while_building_the_evaluator_is_reported():
    """建評分器時的非預期錯誤：照實回覆（不停在「讀取卡片中…」），狀態保留可重傳。"""
    manager = _recording_state()
    message, status = _message()
    message.voice = mock.MagicMock(file_id="f")
    message.bot = mock.MagicMock()
    message.bot.get_file = mock.AsyncMock(return_value=mock.MagicMock(file_path="p"))
    message.bot.download_file = mock.AsyncMock()
    lookup = mock.AsyncMock(side_effect=RuntimeError("boom"))
    with mock.patch.object(voice, "evaluator_for", lookup):
        _run(voice.process_voice_handler(message, _anki(), _note_service(), manager))
    assert "語音評分服務發生錯誤" in _sent(status.edit_text)[-1]
    assert manager.get_state(CHAT_ID) is not None


def _voice_on(note_type: str, field_name: str, fields=None):
    """對某種筆記類型的某個欄位錄音（評分器在評分時拋錯，到此為止）；回傳評分器的取得方式與狀態訊息。"""
    manager = UserStateManager()
    manager.set_state(CHAT_ID, UserState(action="recording", card_id="SC_1", extra={"field_name": field_name}))
    evaluator = mock.MagicMock()
    evaluator.evaluate_audio = mock.AsyncMock(side_effect=FluencyTidesError("boom"))
    lookup = mock.AsyncMock(return_value=(evaluator, _plan()))
    message, status = _message()
    message.voice = mock.MagicMock(file_id="f")
    message.bot = mock.MagicMock()
    message.bot.get_file = mock.AsyncMock(return_value=mock.MagicMock(file_path="p"))
    message.bot.download_file = mock.AsyncMock()
    note = mock.MagicMock(noteId=1, fields=_reference_fields() if fields is None else fields, modelName=note_type)
    anki = _anki(get_notes_info=mock.AsyncMock(return_value=[note]))
    with mock.patch.object(voice, "evaluator_for", lookup):
        _run(voice.process_voice_handler(message, anki, _note_service(), manager))
    _ANKIS.append(anki)
    return lookup, status, evaluator, manager


# _voice_on 用過的假 Anki（最後一個是剛才那次），讓測試檢查音檔有沒有被存進去
_ANKIS: list = []


def test_voice_builds_the_evaluator_from_the_cards_handler():
    """依筆記類型找到 handler，用它宣告的用途鍵取評分器（三語卡與對話卡可以設不同策略）。"""
    for note_type, field_name, route_key in (
        ("Speaking_Coach_Dark", "Recordings", "recording_eval.speaking_coach"),
        ("Speaking_Trilingual_Dark", "Recordings_JA", "recording_eval.speaking_trilingual"),
    ):
        lookup, _, evaluator, _ = _voice_on(note_type, field_name)
        lookup.assert_awaited_once_with(route_key)
        assert evaluator.evaluate_audio.await_count == 1


def test_trilingual_target_comes_from_the_handler_declaration():
    """三語卡的錄音欄位決定語言、評分提示詞與參考答案欄位（由 handler 宣告，不在 voice.py 猜）。"""
    _, _, evaluator, _ = _voice_on("Speaking_Trilingual_Dark", "Recordings_EN")
    kwargs = evaluator.evaluate_audio.await_args.kwargs
    assert kwargs["target_language"] == "en-US"
    assert kwargs["template_name"] == "prompts/anki/Speaking_Trilingual_EN.j2"


@pytest.mark.parametrize(
    ("note_type", "field_name", "fragment"),
    [
        ("Unknown_Type", "Recordings", "後端不認得這種卡片"),  # 沒有 handler（筆記類型改名、沒註冊）
        ("Person_Profile_Dark", "Recordings", "這種卡片不支援錄音評分"),  # handler 沒宣告錄音評分
        ("Speaking_Trilingual_Dark", "Recordings", "欄位 Recordings 不支援錄音評分"),  # 欄位不能錄音
    ],
)
def test_card_that_cannot_be_recorded_is_rejected_before_uploading(note_type, field_name, fragment):
    """不能錄音評分的三種原因各自說明；都清掉狀態、不取評分器，也還沒把音檔存進 Anki。"""
    lookup, status, _, manager = _voice_on(note_type, field_name)
    lookup.assert_not_awaited()
    _ANKIS[-1].store_media_file.assert_not_awaited()
    last = _sent(status.edit_text)[-1]
    _assert_tg_html(last)
    assert fragment in last
    assert manager.get_state(CHAT_ID) is None


def test_declared_reference_field_missing_is_an_error_not_an_empty_list(caplog):
    """handler 宣告的參考答案欄位不在筆記上：是宣告錯誤，記 ERROR 並拒絕評分，不當成「沒有參考答案」照樣評。"""
    lookup, status, evaluator, manager = _voice_on("Speaking_Coach_Dark", "Recordings", fields={})
    lookup.assert_not_awaited()
    evaluator.evaluate_audio.assert_not_awaited()
    assert "找不到參考答案欄位" in _sent(status.edit_text)[-1]
    assert "'References'" in caplog.text and manager.get_state(CHAT_ID) is None


def test_target_resolver_crash_is_reported_and_clears_the_state():
    """handler 的 target_for 回調拋錯：不能停在「讀取卡片中…」，也不留錄音狀態。"""
    from app.services.task_handlers.shared.recording_spec import RecordingEvaluation

    handler = handler_registry.handler_for_note_type("Speaking_Coach_Dark")
    broken = RecordingEvaluation(handler.RECORDING_EVAL.route, mock.MagicMock(side_effect=KeyError("x")))
    with mock.patch.object(type(handler), "RECORDING_EVAL", broken):
        lookup, status, _, manager = _voice_on("Speaking_Coach_Dark", "Recordings")
    lookup.assert_not_awaited()
    assert "讀取這張卡片的錄音設定失敗" in _sent(status.edit_text)[-1]
    assert manager.get_state(CHAT_ID) is None


def test_evaluation_info_that_does_not_fit_the_format_stops_before_upload(caplog):
    """評分資訊不符合存進卡片的格式（例如新策略忘了加進 RecordingStrategy）：在上傳音檔之前就停下、清掉狀態，
    不會評完分才說「寫回 Anki 失敗」，也不會在 Anki 留下沒有紀錄引用的音檔。"""
    with mock.patch.object(voice, "evaluation_metadata", side_effect=ValueError("strategy 不在可記的策略裡")):
        _, status, evaluator, manager = _voice_on("Speaking_Coach_Dark", "Recordings")
    evaluator.evaluate_audio.assert_not_awaited()
    _ANKIS[-1].store_media_file.assert_not_awaited()
    assert "錄音評分發生程式錯誤" in _sent(status.edit_text)[-1]
    assert "組錄音評分資訊失敗" in caplog.text and manager.get_state(CHAT_ID) is None


def test_coach_card_scores_with_its_language_prompt_and_references():
    """對話卡：目標語言取 Target_Language、用共用的評分提示詞、參考答案讀 References（與改之前相同）。"""
    fields = {
        "Target_Language": {"value": "ja-JP"},
        "References": {"value": '[{"content": "よろしく", "status": 1}, {"content": "停用", "status": 0}]'},
    }
    _, _, evaluator, _ = _voice_on("Speaking_Coach_Dark", "Recordings", fields=fields)
    kwargs = evaluator.evaluate_audio.await_args.kwargs
    assert kwargs["template_name"] == "prompts/audio_evaluator.j2"
    assert kwargs["target_language"] == "ja-JP"
    assert kwargs["reference_answers"] == ["よろしく"]


@pytest.mark.parametrize(
    ("error", "fragment"),
    [
        (LLMServiceError.of(FailureKind.UNREACHABLE, "連不上"), "AI 評分服務連不上"),
        (LLMServiceError.of(FailureKind.TIMEOUT, "逾時"), "太久沒有回應"),
        (LLMServiceError.of(FailureKind.UPSTREAM, "503 UNAVAILABLE"), "暫時有問題"),
        (LLMServiceError.of(FailureKind.RATE_LIMITED, "429"), "太頻繁"),
        (LLMServiceError.of(FailureKind.QUOTA, "429 Quota"), "額度已用完"),
        (LLMServiceError.of(FailureKind.CONFIG, "401"), "/setconfig"),
        (LLMServiceError.of(FailureKind.REJECTED, "400"), "不接受這段錄音"),
        (STTServiceError.of(FailureKind.UNREACHABLE, "STT 連不上"), "AI 評分服務連不上"),
        (STTServiceError.of(FailureKind.CONFIG, "模型沒裝"), "/setconfig"),
        (AudioEvaluatorUnavailableError("金鑰未設定"), "/setconfig"),
        # 看類型，不看字：訊息裡有 429、quota、503 也不會被當成額度或忙碌
        (LLMServiceError.of(FailureKind.CONFIG, "429 quota 503 UNAVAILABLE"), "/setconfig"),
        # 沒有類型的錯誤：通用訊息
        (FluencyTidesError("503 UNAVAILABLE"), "詳見伺服器日誌"),
    ],
)
def test_scoring_failure_message_follows_the_failure_kind(error, fragment):
    """評分失敗：依失敗類型說明原因。狀態已清，所以每一種都要說「回 Anki 重新點錄音按鈕」，不能只說「稍後再試」。"""
    manager = _recording_state()
    evaluator = mock.MagicMock()
    evaluator.evaluate_audio = mock.AsyncMock(side_effect=error)
    _, status = _voice(manager, evaluator=evaluator)
    last = _sent(status.edit_text)[-1]
    _assert_tg_html(last)
    assert fragment in last and "重新點錄音按鈕" in last and "請稍後再試。" not in last
    assert manager.get_state(CHAT_ID) is None


def test_unreadable_card_error_is_escaped():
    manager = _recording_state()
    anki = _anki(get_notes_info=mock.AsyncMock(side_effect=AnkiConnectError("<html> & stuff")))
    _, status = _voice(manager, anki=anki)
    last = _sent(status.edit_text)[-1]
    _assert_tg_html(last)
    assert "請回 Anki 卡片重新點按鈕" in last


def test_unscored_recording_is_not_written_or_reported_as_scored():
    """沒有評分（沒偵測到語音、沒有參考答案）：不寫入 0 分紀錄、不說「評分完成」，說明原因與入口。"""
    from app.infrastructure.audio_evaluator.base import AudioNotScoredError

    manager = _recording_state()
    evaluator = mock.MagicMock()
    evaluator.evaluate_audio = mock.AsyncMock(side_effect=AudioNotScoredError("沒有偵測到<語音>。"))
    service = _note_service()
    _, status = _voice(manager, evaluator=evaluator, note_service=service)

    last = _sent(status.edit_text)[-1]
    _assert_tg_html(last)
    assert last.startswith("❌ 這次沒有評分：") and "評分完成" not in last and "/ 100" not in last
    assert "請回 Anki 卡片重新點按鈕" in last
    service.run_action.assert_not_called()  # 沒有寫入任何紀錄
    assert manager.get_state(CHAT_ID) is None


# ----------------------------------------------------------------------
# 外語糾錯（expression_fsm.py）
# ----------------------------------------------------------------------


def test_expression_flow_starts_from_clean_data():
    """第 6 節：上一輪選了「覆蓋」但沒完成就重開，殘留的舊卡 ID 不能帶到新一輪（會刪錯卡）。"""
    state = _fsm()
    _run(state.update_data(old_master_note_id=123, duplicate_decision="overwrite", llm_result={"x": 1}))
    message, _ = _message()
    _run(expression_fsm.start_expression_flow(message, state))

    assert _run(state.get_data()) == {}
    assert _run(state.get_state()) == ExpressionStates.waiting_for_lang.state
    [prompt] = _sent(message.answer)
    _assert_tg_html(prompt)
    assert "/skip" in prompt
    markup = message.answer.await_args.kwargs["reply_markup"]
    assert [button.callback_data for row in markup.inline_keyboard for button in row] == ["expr_cancel"]


def test_no_duplicate_resets_previous_decision():
    """這一輪沒有重複時，不沿用先前的「覆蓋」決策。"""
    state = _fsm()
    _run(state.set_state(ExpressionStates.waiting_for_reorganization))
    _run(state.update_data(original_text="x", old_master_note_id=123, duplicate_decision="overwrite"))
    service = mock.MagicMock(find_notes=mock.AsyncMock(return_value=[]))
    with mock.patch.object(expression_fsm, "_generate_and_preview", mock.AsyncMock()) as generate:
        _run(expression_fsm._check_duplicate_before_generate(_message()[0], state, service))

    generate.assert_awaited_once()
    data = _run(state.get_data())
    assert (data["duplicate_decision"], data["old_master_note_id"]) == (None, None)


@pytest.mark.parametrize(
    ("original", "expected"),
    [
        ('He said "hi"', '"My_Original:He said \\"hi\\""'),
        ("50% off_*", '"My_Original:50% off\\_\\*"'),
        ("C:\\path", '"My_Original:C\\:\\\\path"'),
        ("第一行\n第二行", '"My_Original:第一行\n第二行"'),
    ],
    ids=["quote", "wildcards", "backslash", "newline"],
)
def test_duplicate_check_matches_the_original_literally(original, expected):
    """重複檢查：原文照字面比對——引號以 \\" 跳脫（原本的 "" 會靜默地找不到），* _ 不當萬用字元，: 不當欄位分隔。"""
    state = _fsm()
    _run(state.set_state(ExpressionStates.waiting_for_reorganization))
    _run(state.update_data(original_text=original))
    service = mock.MagicMock(find_notes=mock.AsyncMock(return_value=[]))
    with mock.patch.object(expression_fsm, "_generate_and_preview", mock.AsyncMock()):
        _run(expression_fsm._check_duplicate_before_generate(_message()[0], state, service))

    query = service.find_notes.await_args.args[0]
    assert query.endswith(" " + expected)
    assert query.startswith('deck:"日本語\\:\\:外語糾錯\\:\\:母卡片" note:"Expression\\_Master\\_Dark" ')


def test_duplicate_check_without_original_text_ends_the_flow():
    """流程狀態遺失原文（重啟、逾時）：當成流程失效，不拿空字串去查而比對到錯的卡。"""
    state = _fsm()
    _run(state.set_state(ExpressionStates.waiting_for_reorganization))
    service = mock.MagicMock(find_notes=mock.AsyncMock(return_value=[]))
    message, _ = _message()
    with mock.patch.object(expression_fsm, "_generate_and_preview", mock.AsyncMock()) as generate:
        _run(expression_fsm._check_duplicate_before_generate(message, state, service))

    generate.assert_not_awaited()
    service.find_notes.assert_not_awaited()
    assert _sent(message.answer) == [expression_fsm._FLOW_EXPIRED]
    assert _run(state.get_state()) is None


def test_duplicate_check_failure_is_announced_before_generating():
    """查不到 Anki：明講跳過了重複檢查再生成，不默默略過。"""
    state = _fsm()
    _run(state.set_state(ExpressionStates.waiting_for_reorganization))
    _run(state.update_data(original_text="x"))
    service = mock.MagicMock(find_notes=mock.AsyncMock(side_effect=AnkiConnectError("<Response [500]> & more")))
    message, _ = _message()
    with mock.patch.object(expression_fsm, "_generate_and_preview", mock.AsyncMock()) as generate:
        _run(expression_fsm._check_duplicate_before_generate(message, state, service))

    generate.assert_awaited_once()
    [warning] = _sent(message.answer)
    _assert_tg_html(warning)
    assert warning.startswith("⚠️ 無法確認 Anki 是否已有相同原文的卡")


def test_duplicate_check_programming_errors_are_not_swallowed():
    """程式錯誤不被當成「查不到」：照常拋出，不默默略過重複檢查去生成。"""
    state = _fsm()
    _run(state.set_state(ExpressionStates.waiting_for_reorganization))
    _run(state.update_data(original_text="x"))
    service = mock.MagicMock(find_notes=mock.AsyncMock(side_effect=KeyError("fields")))
    generate = mock.AsyncMock()
    with mock.patch.object(expression_fsm, "_generate_and_preview", generate), pytest.raises(KeyError):
        _run(expression_fsm._check_duplicate_before_generate(_message()[0], state, service))
    generate.assert_not_awaited()


def test_duplicate_warning_escapes_old_card_fields():
    """重複警告：原文與舊卡欄位（常帶 <div>、&nbsp;）都要轉義，否則警告送不出去、重複檢查被默默跳過。"""
    state = _fsm()
    _run(state.set_state(ExpressionStates.waiting_for_reorganization))
    _run(state.update_data(original_text=NASTY))
    fields = {"Correct_Answer": {"value": "<div>a&nbsp;b</div>"}, "Reorganized_Expression": {"value": "<b>c</b> & d"}}
    service = mock.MagicMock(
        find_notes=mock.AsyncMock(return_value=[9]),
        get_notes_info=mock.AsyncMock(return_value=[{"fields": fields}]),
    )
    message, _ = _message()
    _run(expression_fsm._check_duplicate_before_generate(message, state, service))

    [warning] = _sent(message.answer)
    _assert_tg_html(warning)
    assert "A&lt;b&gt;&amp;C" in warning and "a b" in warning
    assert _run(state.get_state()) == ExpressionStates.waiting_for_duplicate_decision.state


def test_preview_escapes_llm_text_but_keeps_underline():
    """LLM 內容一律轉義，只保留錯誤對比的 <u>（加粗）。"""
    from app.schemas.llm.expression import LLMExpressionCorrectionResult

    result = LLMExpressionCorrectionResult.model_validate({
        "error_comparison": "我<u>去</u> & <script>",
        "grammar_correction": "<div>g</div>",
        "reorganized_expression": "r & s",
        "grammar_micro_points": [{
            "original_phrase": "<a>", "target_phrase": "b&", "error_hint": "<i",
            "native_translation": "", "context_hint": "", "context_sentence": "",
        }],
        "reorganized_micro_points": [],
    })
    preview = expression_fsm._format_preview(result)
    _assert_tg_html(preview)
    assert "<u><b>去</b></u>" in preview and "&lt;script&gt;" in preview


def _creation(decision=None, *, create=None, delete=None, resync_text=""):
    """跑一次 _execute_card_creation（選子卡後的寫入），回傳 (訊息, card_service, state, note_service, 再同步)。"""
    state = _fsm()
    _run(state.set_state(ExpressionStates.waiting_for_card_selection))
    _run(state.update_data(
        original_text="x", llm_result={"k": 1}, duplicate_decision=decision,
        old_master_note_id=77 if decision == "overwrite" else None,
    ))
    service = mock.MagicMock()
    service.find_notes = mock.AsyncMock(return_value=[78, 79])
    service.anki_client.delete_notes = delete or mock.AsyncMock()
    note_service = _note_service(**({"create": create} if create else {}))
    message, _ = _message()
    message.bot = None
    with mock.patch.object(callbacks, "_sync_with_warning", mock.AsyncMock(return_value=resync_text)) as resync:
        _run(expression_fsm._execute_card_creation(message, state, service, note_service, selected_indices=None))
    return _sent(message.answer), service, state, note_service, resync


def test_creation_without_overwrite_never_deletes():
    """沒有選「覆蓋」時絕不刪卡（第 6 節：殘留的舊卡 ID 不能讓新一輪刪錯卡）。"""
    sent, service, state, _, resync = _creation(None)
    service.anki_client.delete_notes.assert_not_awaited()
    assert sent[-1] == "✅ 已寫入 Anki：母卡 1 張＋子卡 2 張"
    assert _run(state.get_state()) is None
    resync.assert_not_awaited()  # 服務層建卡後已同步，不覆蓋時不再同步第二次


def test_creation_goes_through_the_service_layer():
    """建卡經 NoteService.create：參數與 TG 原本傳的相同，tg_bot 以關鍵字傳入，提醒取服務層的。"""
    warning = "⚠️ 已寫入 Anki，但同步 AnkiWeb 失敗；下次操作會再試。"
    create = mock.AsyncMock(return_value={"note_ids": [1, 2], "deck": "D", "sync_warning": warning})
    sent, _, _, note_service, _ = _creation(None, create=create)

    kwargs = note_service.create.await_args.kwargs
    assert note_service.create.await_args.args == ("expression_correction",)
    assert kwargs["note_type"] == "Expression_Master_Dark"
    assert kwargs["tg_bot"] == ""  # message.bot 為 None
    assert kwargs["params"] == {
        "original_text": "x", "context": "", "source_tag": "", "llm_result": {"k": 1},
        "selected_indices": None, "allow_duplicate": False,
    }
    assert sent[-1] == "✅ 已寫入 Anki：母卡 1 張＋子卡 1 張\n\n" + warning


def test_overwrite_creates_first_then_deletes_old_cards():
    """覆蓋：先建新卡（繞過重複檢查，舊卡還在），成功後才刪舊母卡與子卡。"""
    order: list[str] = []
    created = {"note_ids": [1, 2], "deck": "D", "sync_warning": None}
    create = mock.AsyncMock(side_effect=lambda *a, **kw: order.append("create") or created)
    delete = mock.AsyncMock(side_effect=lambda ids: order.append("delete"))
    sent, service, _, note_service, resync = _creation(
        "overwrite", create=create, delete=delete, resync_text="\n\n⚠️ x"
    )

    assert order == ["create", "delete"]
    assert note_service.create.await_args.kwargs["params"]["allow_duplicate"] is True
    # 刪舊卡後再同步一次，把刪除推上 AnkiWeb；提醒取這一次的
    resync.assert_awaited_once()
    service.anki_client.delete_notes.assert_awaited_once_with([77, 78, 79])
    assert service.find_notes.await_args.args[0] == 'note:"Expression\\_Micro\\_Dark" "Master_Note_ID:77"'
    assert sent[-1].endswith("（已刪除舊卡）\n\n⚠️ x")


def test_overwrite_keeps_old_cards_when_creation_fails():
    """覆蓋時建立新卡失敗：舊卡不動（不會兩張都沒了），訊息明說舊卡未變動，並附重新開始的方法。"""
    create = mock.AsyncMock(side_effect=AnkiConnectError("<dup> & more"))
    sent, service, state, _, _ = _creation("overwrite", create=create)

    service.anki_client.delete_notes.assert_not_awaited()
    _assert_tg_html(sent[-1])
    assert "舊卡未變動" in sent[-1] and "/newcard" in sent[-1]
    assert _run(state.get_state()) is None


def test_overwrite_says_the_new_card_may_exist_when_the_outcome_is_unknown():
    """覆蓋時建立新卡的請求送出後中斷：新卡可能已經寫入，不說「失敗」，請使用者先到 Anki 確認；舊卡一樣不動。"""
    error = AnkiServiceError.of(FailureKind.OUTCOME_UNKNOWN, "建立卡片的結果不確定: 在送出 addNote 之後中斷 <x>")
    sent, service, state, _, _ = _creation("overwrite", create=mock.AsyncMock(side_effect=error))

    service.anki_client.delete_notes.assert_not_awaited()
    _assert_tg_html(sent[-1])
    assert sent[-1].startswith("⚠️ 卡片可能已經建立") and "失敗" not in sent[-1]
    assert "請先到 Anki 搜尋確認" in sent[-1] and sent[-1].endswith("舊卡未變動。")
    assert _run(state.get_state()) is None


def test_overwrite_reports_failed_deletion_honestly():
    """新卡已建、但刪舊卡失敗：不寫「已刪除舊卡」，明說現在有兩張、請手動刪舊的。"""
    delete = mock.AsyncMock(side_effect=AnkiConnectError("locked"))
    sent, _, _, _, _ = _creation("overwrite", delete=delete)
    assert "已刪除舊卡" not in sent[-1]
    assert "兩張相同原文的卡" in sent[-1] and sent[-1].startswith("✅ 已寫入 Anki")


def test_preview_send_failure_keeps_result_and_shows_plain_text():
    """生成成功、但 HTML 預覽送不出去：改送純文字（子卡編號看得到），保留 LLM 結果並停在選子卡這一步。"""
    from aiogram.exceptions import TelegramBadRequest

    from app.schemas.llm.expression import LLMExpressionCorrectionResult

    point = {
        "original_phrase": "a", "target_phrase": "b", "error_hint": "h",
        "native_translation": "", "context_hint": "", "context_sentence": "",
    }
    result = LLMExpressionCorrectionResult.model_validate({
        "error_comparison": "e", "grammar_correction": "g", "reorganized_expression": "r",
        "grammar_micro_points": [point], "reorganized_micro_points": [],
    })
    state = _fsm()
    _run(state.update_data(native_language="中文", target_language="日文", original_text="x"))
    creator = mock.MagicMock(execute_generate=mock.AsyncMock(return_value=result))
    message, _ = _message()

    async def answer(text, **kwargs):
        if kwargs.get("parse_mode") == "HTML" and text.startswith("🔍"):
            raise TelegramBadRequest(method=mock.MagicMock(), message="can't parse entities")
        return mock.MagicMock(delete=mock.AsyncMock())

    message.answer = mock.AsyncMock(side_effect=answer)
    with mock.patch.object(expression_fsm.handler_registry, "get_creator", return_value=creator):
        _run(expression_fsm._generate_and_preview(message, state, mock.MagicMock()))

    plain = [call for call in message.answer.await_args_list if call.kwargs.get("parse_mode") is None
             and call.args[0].startswith("🔍")]
    assert plain and "1. a → b" in plain[0].args[0]
    assert _run(state.get_state()) == ExpressionStates.waiting_for_card_selection.state
    assert _run(state.get_data())["llm_result"]


def test_reentered_step_keeps_the_step_number_first():
    """從返回回到某一步：「重新」放在步驟編號之後（「（3/6）重新輸入…」），不是「重新（3/6）」。"""
    again = expression_fsm._again(expression_fsm._CONTEXT_PROMPT, True)
    assert again.startswith("（3/6）重新輸入")
    assert speaking_fsm._again(speaking_fsm._BACK_PROMPT, True).startswith("重新輸入")


def test_long_preview_is_split_under_telegram_limit():
    chunks = expression_fsm._split_message("\n".join(["x" * 100] * 100), limit=1000)
    assert len(chunks) > 1 and all(len(chunk) <= 1000 for chunk in chunks)
    assert "\n".join(chunks) == "\n".join(["x" * 100] * 100)


@pytest.mark.parametrize("data", ["expr_back_text", "expr_cancel"])
@pytest.mark.parametrize("other_state", [speaking_fsm.SpeakingStates.waiting_for_front, None], ids=["in-other-flow", "no-flow"])
def test_expression_old_buttons_after_flow_ended_are_expired(data, other_state):
    """流程結束後點舊訊息上的返回／取消：提示已結束，不把 FSM 拉回中間某步、也不動到其他流程。"""
    state = _fsm()
    if other_state is not None:
        _run(state.set_state(other_state))
    query = _callback(data)
    handler = expression_fsm.process_go_back if data.startswith("expr_back") else expression_fsm.process_cancel
    _run(handler(query, state))

    query.answer.assert_awaited_once_with(texts.FLOW_ENDED_ALERT, show_alert=True)
    assert _run(state.get_state()) == (other_state.state if other_state is not None else None)
    query.message.delete.assert_not_awaited()


def test_expression_cancel_inside_flow_clears_state():
    state = _fsm()
    _run(state.set_state(ExpressionStates.waiting_for_context))
    query = _callback("expr_cancel")
    _run(expression_fsm.process_cancel(query, state))
    assert _run(state.get_state()) is None
    assert _sent(query.message.answer) == ["🗑️ 已取消。"]


def test_expression_language_step_escapes_input():
    state = _fsm()
    _run(state.set_state(ExpressionStates.waiting_for_lang))
    message, _ = _message(f"{NASTY} 日文")
    _run(expression_fsm.process_lang(message, state))
    [prompt] = _sent(message.answer)
    _assert_tg_html(prompt)


def test_expression_generation_failure_is_escaped_and_says_restart():
    state = _fsm()
    _run(state.update_data(native_language="中文", target_language="日文", original_text="x"))
    creator = mock.MagicMock(execute_generate=mock.AsyncMock(side_effect=ValueError("<u>bad</u> & worse")))
    message, _ = _message()
    with mock.patch.object(expression_fsm.handler_registry, "get_creator", return_value=creator):
        _run(expression_fsm._generate_and_preview(message, state, mock.MagicMock()))
    failed = _sent(message.answer)[-1]
    _assert_tg_html(failed)
    assert "/newcard" in failed


# ----------------------------------------------------------------------
# 對話卡與單字卡
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "data", ["speak_cancel", "speak_back_deck", "speak_back_lang", "speak_back_front", "speak_back_back"]
)
@pytest.mark.parametrize("other_state", [ExpressionStates.waiting_for_card_selection, None], ids=["in-other-flow", "no-flow"])
def test_speaking_old_buttons_do_not_touch_another_flow(data, other_state):
    """對話卡的取消／返回鈕（舊訊息上）：在別的流程中或沒有流程時按到，提示已結束，不清掉、也不改寫
    別條流程的狀態（例如正在選子卡的外語糾錯，那份 LLM 結果會再也用不到）。"""
    state = _fsm()
    if other_state is not None:
        _run(state.set_state(other_state))
    query = _callback(data)
    handler = speaking_fsm.process_speak_cancel if data == "speak_cancel" else speaking_fsm.process_go_back
    _run(handler(query, state))

    query.answer.assert_awaited_once_with(texts.FLOW_ENDED_ALERT, show_alert=True)
    assert _run(state.get_state()) == (other_state.state if other_state is not None else None)
    query.message.delete.assert_not_awaited()


def test_speaking_steps_have_cancel_and_escape_deck():
    """第 2 步以後也能直接取消；牌組名是使用者輸入，要轉義。"""
    state = _fsm()
    _run(state.set_state(speaking_fsm.SpeakingStates.waiting_for_deck))
    message, _ = _message(NASTY)
    _run(speaking_fsm.process_deck(message, state))
    [prompt] = _sent(message.answer)
    _assert_tg_html(prompt)
    markup = message.answer.await_args.kwargs["reply_markup"]
    assert "speak_cancel" in [button.callback_data for row in markup.inline_keyboard for button in row]


def test_speaking_back_to_front_shows_the_language():
    """從返回回到提示句：顯示的是語言（與正向進入時一致），不是牌組。"""
    state = _fsm()
    _run(state.set_state(speaking_fsm.SpeakingStates.waiting_for_back))
    _run(state.update_data(deck="Deck", target_language="ko-KR"))
    query = _callback("speak_back_front")
    _run(speaking_fsm.process_go_back(query, state))
    [prompt] = _sent(query.message.answer)
    assert "ko-KR" in prompt and "牌組" not in prompt


def test_speaking_card_created_message_is_escaped():
    """對話卡建立成功：牌組與提示句轉義（否則卡片已建、畫面卻停在「建立中」）。"""
    state = _fsm()
    _run(state.set_state(speaking_fsm.SpeakingStates.waiting_for_answers))
    _run(state.update_data(deck=NASTY, front=NASTY, target_language="en-US"))
    message, status = _message("answer one")
    anki = _anki(add_note=mock.AsyncMock(return_value=42))
    with mock.patch.object(callbacks, "_sync_with_warning", mock.AsyncMock(return_value="")):
        _run(speaking_fsm.process_answers(message, state, anki))
    [done] = _sent(status.edit_text)
    _assert_tg_html(done)
    assert done.startswith("✅ <b>對話卡已建立</b>")


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (AnkiConnectError.of(FailureKind.UNREACHABLE, "無法連接 <x>"), "❌ 建立失敗："),
        (AnkiConnectError.of(FailureKind.OUTCOME_UNKNOWN, "在送出 addNote 之後中斷 <x>"), "⚠️ 卡片可能已經建立"),
    ],
    ids=["unreachable", "outcome-unknown"],
)
def test_speaking_card_failure_follows_the_failure_kind(error, expected):
    """對話卡建立失敗：和單字卡用同一套文案；送出後中斷時不說「建立失敗」。"""
    state = _fsm()
    _run(state.set_state(speaking_fsm.SpeakingStates.waiting_for_answers))
    _run(state.update_data(deck="Deck", front="front", target_language="en-US"))
    message, status = _message("answer one")
    anki = _anki(add_note=mock.AsyncMock(side_effect=error))
    _run(speaking_fsm.process_answers(message, state, anki))

    [text] = _sent(status.edit_text)
    _assert_tg_html(text)
    assert text.startswith(expected) and "/newcard" in text
    assert ("建立失敗" in text) == (expected == "❌ 建立失敗：")
    assert _run(state.get_state()) is None


def test_vocabulary_card_text_matches_what_happens():
    """單字卡：沒有呼叫 LLM，不說「查字典並生成」；單字轉義；不顯示易與 /models 混淆的「模型」。"""
    state = _fsm()
    _run(state.set_state(vocabulary_fsm.VocabularyStates.waiting_for_word))
    message, status = _message(NASTY)
    service = _note_service(registry=handler_registry)
    _run(vocabulary_fsm.process_word(message, state, service))

    assert _sent(message.reply) == ["⏳ 建立中…"]
    [done] = _sent(status.edit_text)
    _assert_tg_html(done)
    assert "釋義尚未自動產生" in done and "模型" not in done
    # 經服務層建立：Default 牌組、_v2，只傳 Expression（handlers 計畫書 §7）
    service.create.assert_awaited_once_with(
        "vocabulary_mining", deck="Default", note_type="TOEIC_Coach_Dark_v2", params={"Expression": NASTY}
    )
    assert _run(state.get_state()) is None


def test_vocabulary_card_shows_the_service_sync_warning():
    state = _fsm()
    _run(state.set_state(vocabulary_fsm.VocabularyStates.waiting_for_word))
    message, status = _message("allocate")
    warning = "⚠️ 已寫入 Anki，但同步 AnkiWeb 失敗；下次操作會再試。"
    service = _note_service(
        registry=handler_registry,
        create=mock.AsyncMock(return_value={"note_ids": [9], "deck": "Default", "sync_warning": warning}),
    )
    _run(vocabulary_fsm.process_word(message, state, service))
    [done] = _sent(status.edit_text)
    assert done.endswith("\n\n" + warning)


def test_vocabulary_duplicate_word():
    from app.core.exceptions import DuplicateCardError

    state = _fsm()
    _run(state.set_state(vocabulary_fsm.VocabularyStates.waiting_for_word))
    message, status = _message("allocate")
    service = _note_service(registry=handler_registry, create=mock.AsyncMock(side_effect=DuplicateCardError("dup")))
    _run(vocabulary_fsm.process_word(message, state, service))
    assert _sent(status.edit_text) == ["🔁 已有相同單字的卡片，未建立。"]
    assert _run(state.get_state()) is None


@pytest.mark.parametrize(
    ("error", "hint"),
    [
        # 訊息裡的 < 與 & 是為了一併驗證轉義
        (
            AnkiConnectError.of(FailureKind.UNREACHABLE, "無法連接到 AnkiConnect 伺服器 <http://anki> & more"),
            "請確認電腦版 Anki 已開啟",
        ),
        (AnkiConnectTimeoutError("AnkiConnect 請求超時（30秒），action: <findNotes>"), "是否卡在對話框"),
        (AnkiActionError("model was not found: <x>"), None),
        (AnkiConnectError.of(FailureKind.CONFIG, "AnkiConnect 拒絕連線（HTTP 403）"), None),
        # 服務層補過脈絡的錯誤不是 AnkiConnectError，類型還在，提示要一樣
        (AnkiServiceError.of(FailureKind.UNREACHABLE, "建立卡片失敗: 無法連接 <x>"), "請確認電腦版 Anki 已開啟"),
    ],
    ids=["unreachable", "no-answer", "anki-answered-with-an-error", "config", "rewrapped-unreachable"],
)
def test_vocabulary_anki_failure(error, hint):
    """提示依失敗類型：連不上才說「確認已開啟」；沒回應是開著但卡住；其他類型訊息自己就夠了。流程已結束，都要說怎麼重來。"""
    state = _fsm()
    _run(state.set_state(vocabulary_fsm.VocabularyStates.waiting_for_word))
    message, status = _message("allocate")
    service = _note_service(registry=handler_registry, create=mock.AsyncMock(side_effect=error))
    _run(vocabulary_fsm.process_word(message, state, service))

    [failed] = _sent(status.edit_text)
    _assert_tg_html(failed)
    assert failed.startswith("❌ 建立失敗：") and texts.NEWCARD_RESTART in failed
    hints = ("請確認電腦版 Anki 已開啟", "是否卡在對話框")
    assert [text for text in hints if text in failed] == ([hint] if hint else [])
    assert _run(state.get_state()) is None


@pytest.mark.parametrize(
    "error",
    [
        AnkiConnectError.of(FailureKind.OUTCOME_UNKNOWN, "在送出 addNote 之後中斷 <x>，不確定有沒有執行"),
        AnkiServiceError.of(FailureKind.OUTCOME_UNKNOWN, "建立卡片的結果不確定: 在送出 addNote 之後中斷 <x>"),
    ],
    ids=["from-the-client", "rewrapped-by-the-service"],
)
def test_vocabulary_outcome_unknown_is_not_worded_as_a_failure(error):
    """送出後中斷時卡片可能已經建好：不能說「建立失敗」，要先請使用者到 Anki 確認，否則照著重來會建出重複的卡。"""
    state = _fsm()
    _run(state.set_state(vocabulary_fsm.VocabularyStates.waiting_for_word))
    message, status = _message("allocate")
    service = _note_service(registry=handler_registry, create=mock.AsyncMock(side_effect=error))
    _run(vocabulary_fsm.process_word(message, state, service))

    [text] = _sent(status.edit_text)
    _assert_tg_html(text)
    assert text.startswith("⚠️ 卡片可能已經建立") and "建立失敗" not in text
    assert text.index("請先到 Anki 搜尋確認") < text.index("/newcard")
    assert "請確認電腦版 Anki 已開啟" not in text
    assert _run(state.get_state()) is None


def test_vocabulary_blank_word_keeps_waiting():
    """只有空白：不建卡（Anki 不允許第一個欄位為空），維持在輸入單字這一步。"""
    state = _fsm()
    _run(state.set_state(vocabulary_fsm.VocabularyStates.waiting_for_word))
    message, _ = _message("   ")
    service = _note_service(registry=handler_registry)
    _run(vocabulary_fsm.process_word(message, state, service))
    service.create.assert_not_awaited()
    assert _sent(message.reply) == ["請輸入外語單字或片語："]
    assert _run(state.get_state()) == vocabulary_fsm.VocabularyStates.waiting_for_word.state


def test_voice_writes_the_recording_through_the_service_layer():
    """錄音評分後經服務層的 add_recording 動作寫回；三語卡帶語言，提醒取服務層的；紀錄帶上評分方式（D5）。"""
    for note_type, field_name, extra in (
        ("Speaking_Coach_Dark", "Recordings", {}),
        ("Speaking_Trilingual_Dark", "Recordings_JA", {"lang": "JA"}),
    ):
        manager = UserStateManager()
        manager.set_state(CHAT_ID, UserState(action="recording", card_id="SC_1", extra={"field_name": field_name}))
        evaluator = mock.MagicMock()
        evaluator.evaluate_audio = mock.AsyncMock(return_value=mock.MagicMock(
            transcript="hi", feedback="ok", feedback_anki_html=None, score=95, evaluator_label="listen",
        ))
        service = _note_service(run_action=mock.AsyncMock(return_value="⚠️ 同步失敗"))
        note = mock.MagicMock(noteId=1, fields=_reference_fields(), modelName=note_type)
        anki = _anki(get_notes_info=mock.AsyncMock(return_value=[note]))
        _, status = _voice(manager, evaluator=evaluator, anki=anki, note_service=service)

        note_id, action, params = service.run_action.await_args.args
        assert (note_id, action) == (1, "add_recording")
        assert {k: v for k, v in params.items() if k != "recording"} == extra
        recording = params["recording"]
        assert recording["score"] == 95
        assert recording["strategy"] == "listen" and recording["evaluated_at"].endswith("Z")
        assert recording["settings"] == {"audio_eval": ".env"} and recording["models"] == {}
        last = _sent(status.edit_text)[-1]
        _assert_tg_html(last)
        assert last.startswith("✅ <b>錄音評分完成！</b>") and last.endswith("\n\n⚠️ 同步失敗")
        assert manager.get_state(CHAT_ID) is None


def test_avatar_skip_writes_audio_through_the_service_layer():
    """系統頭像流程（跳過頭像）經服務層的 add_audio 寫回，不再自己猜三語卡。"""
    manager = UserStateManager()
    manager.set_state(CHAT_ID, UserState(
        action="wait_avatar_selection", card_id="SC_1",
        extra={"field_name": "Prompt_Audios", "index": "JA", "audio_filename": "a.mp3"},
    ))
    service = _note_service()
    query = _callback("avatar_skip")
    _run(callbacks.handle_avatar_skip(query, manager, _anki(), service))

    note_id, action, params = service.run_action.await_args.args
    assert (note_id, action) == (1, "add_audio")
    assert params == {
        "field_name": "Prompt_Audios", "index": "JA", "audio": "a.mp3", "avatar": "", "speaker": "User",
    }
    assert manager.get_state(CHAT_ID) is None


def test_service_injection_provides_note_service():
    """middleware 把 NoteService 注入給 TG handler，且與注入的 CardService、RelationService 是同一組。"""
    from app.bot.dependencies import ServiceInjectionMiddleware
    from app.services.note_service import NoteService

    captured: dict = {}

    async def handler(event, data):
        captured.update(data)

    app = mock.MagicMock()
    _run(ServiceInjectionMiddleware()(handler, mock.MagicMock(), {"app": app}))

    service = captured["note_service"]
    assert isinstance(service, NoteService)
    assert service.card_service is captured["card_service"]
    assert service.relation_service is captured["relation_service"]
    assert service.anki_client is app.state.anki_client


def test_every_tg_handler_dependency_is_injected():
    """每個 TG handler 要的參數都有人提供（middleware 注入、aiogram 的 FSM、dispatcher 的 app）。

    改 handler 的參數或 middleware 時，少注入一個只會在實際收到訊息時才爆（TypeError），測試要先抓到。
    """
    import inspect

    from app.bot.dependencies import ServiceInjectionMiddleware
    from app.bot.handlers import models_menu, newcard_menu

    captured: dict = {}

    async def handler(event, data):
        captured.update(data)

    _run(ServiceInjectionMiddleware()(handler, mock.MagicMock(), {"app": mock.MagicMock()}))
    provided = set(captured) | {"state", "bot", "event_from_user", "event_chat"}

    modules = (commands, models_menu, newcard_menu, callbacks, media, voice,
               expression_fsm, speaking_fsm, vocabulary_fsm, messages)
    missing = {}
    for module in modules:
        for observer in module.router.observers.values():
            for registered in observer.handlers:
                wanted = list(inspect.signature(registered.callback).parameters)[1:]  # 第一個是事件本身
                lacking = [name for name in wanted if name not in provided]
                if lacking:
                    missing[f"{module.__name__}.{registered.callback.__name__}"] = lacking
    assert missing == {}
