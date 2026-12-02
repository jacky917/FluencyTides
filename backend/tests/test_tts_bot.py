"""TG 的「AI 語音」流程（tts_voicepeak 計畫書 P3）：選角色 → 生成 → 試聽 → 存進卡片、換角色、取消、連點。

The Telegram flow of the "AI 語音" button. Engines are fakes, ffmpeg is replaced, the staging area is a temporary
folder, Anki and the note service are mocks: the test checks what is sent, what state is kept, and that a double
tap never synthesizes or writes twice.
"""

import asyncio
import json
from unittest import mock

import pytest

from app.bot.handlers import tts as tts_bot
from app.bot.state import UserStateManager
from app.bot.utils import texts
from app.infrastructure.tts.errors import TTSEngineError, TTSFailureKind
from app.infrastructure.tts.registry import TTSRegistry
from app.schemas.tg.deep_link import TTSAudioAction
from app.services import media_service, tts_service
from app.services.media_staging import MediaStaging, media_staging
from tests.test_note_service import _model_note
from tests.test_tts_service import FakeEngine

CHAT = 42
REFS = json.dumps([{"content": "はじめまして", "audios": []}], ensure_ascii=False)


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def engine():
    FakeEngine.failures = []
    FakeEngine.calls = []
    return FakeEngine


@pytest.fixture(autouse=True)
def environment(engine, tmp_path, monkeypatch):
    registry = TTSRegistry({"fake": {}}, {"JA": "fake:kou"}, engine_types={"fake": engine})
    monkeypatch.setattr(tts_service, "get_registry", lambda: registry)

    async def to_mp3(self, data, detected):
        return b"ID3mp3"

    monkeypatch.setattr(media_service.MediaService, "_to_mp3", to_mp3)
    staging = MediaStaging(tmp_path / "staging")
    monkeypatch.setattr(media_staging, "root", staging.root)
    monkeypatch.setattr(tts_service.avatar_service, "web_avatars", lambda: ["弦巻マキ.jpg"])


def anki(note=None):
    client = mock.MagicMock()
    client.find_notes = mock.AsyncMock(return_value=[7] if note is not False else [])
    note = note or _model_note(7, "Speaking_Coach_Dark", Prompt="自己紹介", References=REFS, Target_Language="ja-JP")
    client.get_notes_info = mock.AsyncMock(return_value=[note])
    client.store_media_file = mock.AsyncMock(side_effect=lambda params: params.filename)
    client.delete_media_file = mock.AsyncMock()
    return client


def message():
    msg = mock.MagicMock()
    msg.chat.id = CHAT
    status = mock.MagicMock()
    status.edit_text = mock.AsyncMock()
    msg.answer = mock.AsyncMock(return_value=status)
    msg.answer_audio = mock.AsyncMock()
    msg.edit_text = mock.AsyncMock()
    msg.edit_reply_markup = mock.AsyncMock()
    return msg, status


def callback(data: str):
    cb = mock.MagicMock()
    cb.data = data
    cb.answer = mock.AsyncMock()
    cb.message, _ = message()
    return cb


def sent(method) -> list[str]:
    return [call.args[0] for call in method.await_args_list]


def start(field="References", index="0", client=None, manager=None):
    manager = manager or UserStateManager()
    msg, status = message()
    action = TTSAudioAction(action_type="tts_audio", field_name=field, index=index, card_id="SC_1")
    run(tts_bot.start_tts(msg, client or anki(), manager, action))
    return manager, msg, status


def buttons(markup) -> list[tuple[str, str]]:
    return [(button.text, button.callback_data) for row in markup.inline_keyboard for button in row]


# ---------------------------------------------------------------- 開始


def test_start_shows_the_text_and_the_voices_default_first():
    manager, _, status = start()
    (call,) = status.edit_text.await_args_list
    assert "はじめまして" in call.args[0]
    assert "參考範本" in call.args[0]
    assert buttons(call.kwargs["reply_markup"]) == [("⭐ 水奈瀬コウ", "tts_v:0"), ("弦巻マキ", "tts_v:1"), ("✖️ 取消", "tts_cancel")]
    state = manager.get_state(CHAT)
    assert state.action == tts_bot.PICK
    assert state.extra["note_id"] == "7"


def test_start_for_a_missing_card():
    manager, msg, _ = start(client=anki(note=False))
    assert sent(msg.answer) == [texts.CARD_NOT_FOUND]
    assert manager.get_state(CHAT) is None


def test_start_for_a_language_without_voices():
    note = _model_note(7, "Speaking_Coach_Dark", Prompt="Hi", Target_Language="en-US")
    manager, _, status = start(field="Prompt_Audios", index="none", client=anki(note))
    assert sent(status.edit_text) == ["❌ 英文還不支援 AI 語音。"]
    assert manager.get_state(CHAT) is None


def test_start_for_a_stale_reference():
    manager, _, status = start(index="4")
    assert "沒有這一筆" in sent(status.edit_text)[0]
    assert manager.get_state(CHAT) is None


def test_start_when_the_service_is_off(engine, monkeypatch):
    async def down(self):
        raise TTSEngineError(TTSFailureKind.UNREACHABLE, "連不上語音服務（FAKE），可能沒開機")

    monkeypatch.setattr(engine, "list_voices", down)
    _, _, status = start()
    assert sent(status.edit_text) == ["❌ 連不上語音服務（FAKE），可能沒開機"]


# ---------------------------------------------------------------- 生成與試聽


def generate(manager, data="tts_v:1"):
    cb = callback(data)
    run(tts_bot.handle_voice(cb, manager))
    return cb


def test_choosing_a_voice_synthesizes_and_sends_the_clip(engine):
    manager, _, _ = start()
    cb = generate(manager)
    assert engine.calls == [("はじめまして", "maki", "JA")]
    assert sent(cb.message.edit_text) == ["⏳ 生成語音中…（弦巻マキ）", "✅ 生成好了（弦巻マキ），請試聽："]
    (audio_call,) = cb.message.answer_audio.await_args_list
    assert audio_call.args[0].data == b"ID3mp3"
    assert audio_call.kwargs["performer"] == "弦巻マキ"
    assert [data for _, data in buttons(audio_call.kwargs["reply_markup"])] == ["tts_save", "tts_pick", "tts_cancel"]
    state = manager.get_state(CHAT)
    assert state.action == tts_bot.PREVIEW
    assert state.extra["speaker"] == "弦巻マキ"
    assert state.extra["avatar"] == "弦巻マキ.jpg"
    assert media_staging.read(state.extra["filename"]) == b"ID3mp3"


def test_a_retry_is_shown(engine):
    engine.failures = [TTSEngineError(TTSFailureKind.UNREACHABLE, "off")]
    manager, _, _ = start()
    cb = generate(manager)
    assert "⏳ 重試中（2/3）…（弦巻マキ）" in sent(cb.message.edit_text)


def test_a_failure_offers_retry_another_voice_or_cancel(engine):
    engine.failures = [TTSEngineError(TTSFailureKind.REJECTED, "這段文字念不了：x")]
    manager, _, _ = start()
    cb = generate(manager)
    last = cb.message.edit_text.await_args_list[-1]
    assert last.args[0] == "❌ 這段文字念不了：x"
    assert [data for _, data in buttons(last.kwargs["reply_markup"])] == ["tts_v:1", "tts_pick", "tts_cancel"]
    assert manager.get_state(CHAT).action == tts_bot.PICK
    generate(manager)  # 重試會再合成一次
    assert len(engine.calls) == 2


def test_a_voice_button_while_generating_does_nothing(engine):
    manager, _, _ = start()
    manager.get_state(CHAT).action = tts_bot.GENERATING
    cb = generate(manager)
    assert engine.calls == []
    cb.answer.assert_awaited_once_with(tts_bot.TTS_BUSY_ALERT)


def test_a_button_after_the_flow_expired():
    cb = generate(UserStateManager())
    cb.answer.assert_awaited_once_with(tts_bot.TTS_EXPIRED_ALERT, show_alert=True)


def test_a_voice_index_out_of_range():
    manager, _, _ = start()
    cb = generate(manager, "tts_v:9")
    cb.answer.assert_awaited_once_with(tts_bot.TTS_EXPIRED_ALERT, show_alert=True)


# ---------------------------------------------------------------- 存進卡片


def save(manager, client, service):
    cb = callback("tts_save")
    run(tts_bot.handle_save(cb, manager, client, service))
    return cb


def note_service(**kwargs):
    service = mock.MagicMock()
    service.run_action = mock.AsyncMock(**kwargs)
    return service


def test_save_stores_the_clip_and_runs_add_audio():
    client = anki()
    manager, _, _ = start(client=client)
    generate(manager)
    filename = manager.get_state(CHAT).extra["filename"]
    service = note_service(return_value=None)
    cb = save(manager, client, service)
    stored = client.store_media_file.await_args.args[0]
    assert stored.filename == filename
    service.run_action.assert_awaited_once_with(
        7, "add_audio",
        {"field_name": "References", "index": "0", "audio": filename, "speaker": "弦巻マキ", "avatar": "弦巻マキ.jpg"},
    )
    status = cb.message.answer.return_value
    assert sent(status.edit_text) == ["✅ 已加入參考範本（說話者：弦巻マキ）"]
    assert manager.get_state(CHAT) is None
    assert media_staging.read(filename) is None


def test_a_second_save_tap_does_not_write_twice():
    client = anki()
    manager, _, _ = start(client=client)
    generate(manager)
    manager.get_state(CHAT).action = tts_bot.SAVING
    service = note_service(return_value=None)
    cb = save(manager, client, service)
    service.run_action.assert_not_awaited()
    cb.answer.assert_awaited_once_with(tts_bot.TTS_BUSY_ALERT)


def test_a_failed_save_undoes_the_stored_clip():
    from app.core.exceptions import JsonItemChangedError

    client = anki()
    manager, _, _ = start(client=client)
    generate(manager)
    filename = manager.get_state(CHAT).extra["filename"]
    client.find_notes = mock.AsyncMock(return_value=[])  # 撤回前會查「有沒有筆記在用這個檔」
    service = note_service(side_effect=JsonItemChangedError("參考範本沒有這一筆，請重新整理卡片後再試。"))
    cb = save(manager, client, service)
    client.delete_media_file.assert_awaited_once_with(filename)
    status = cb.message.answer.return_value
    assert sent(status.edit_text)[0].startswith("❌ 寫回 Anki 失敗：")
    assert manager.get_state(CHAT) is None
    assert media_staging.read(filename) is None


# ---------------------------------------------------------------- 換角色與取消


def test_pick_again_drops_the_clip_and_shows_the_voices():
    manager, _, _ = start()
    generate(manager)
    filename = manager.get_state(CHAT).extra["filename"]
    cb = callback("tts_pick")
    run(tts_bot.handle_pick_again(cb, manager))
    assert media_staging.read(filename) is None
    state = manager.get_state(CHAT)
    assert state.action == tts_bot.PICK
    assert "filename" not in state.extra
    (call,) = cb.message.answer.await_args_list
    assert buttons(call.kwargs["reply_markup"])[0] == ("⭐ 水奈瀬コウ", "tts_v:0")


def test_cancel_drops_the_clip_and_ends_the_flow():
    manager, _, _ = start()
    generate(manager)
    filename = manager.get_state(CHAT).extra["filename"]
    cb = callback("tts_cancel")
    run(tts_bot.handle_cancel(cb, manager))
    assert media_staging.read(filename) is None
    assert manager.get_state(CHAT) is None
    assert sent(cb.message.answer) == ["✖️ 已取消 AI 語音，卡片沒有變動。"]


def test_cancel_while_saving_does_nothing():
    manager, _, _ = start()
    generate(manager)
    manager.get_state(CHAT).action = tts_bot.SAVING
    cb = callback("tts_cancel")
    run(tts_bot.handle_cancel(cb, manager))
    assert manager.get_state(CHAT) is not None
    cb.answer.assert_awaited_once_with(tts_bot.TTS_BUSY_ALERT)


def test_the_router_is_registered():
    from app.bot.dispatcher import setup_dispatcher

    dispatcher = setup_dispatcher()
    assert "tts_router" in [router.name for router in dispatcher.sub_routers]
