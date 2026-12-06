"""TG 的「AI 語音」流程（tts_voicepeak 計畫書 P3；念法見 tts_emotion 計畫書 P5）：選角色（→ 推薦念法 → 確認念法）→ 生成
→ 試聽 → 存進卡片、換角色、取消、連點、過期與例外。

The Telegram flow of the "AI 語音" button, reading styles included. Engines are fakes, ffmpeg is replaced, the
staging area is a temporary folder, Anki and the note service are mocks. Besides the happy path the tests check that a
double tap never
recommends, synthesizes or writes twice, that a button of an older flow does nothing, and that no exception leaves the
flow stuck in "recommending", "generating" or "saving".
"""

import asyncio
import json
import logging
from unittest import mock

import pytest
from aiogram.exceptions import TelegramBadRequest

from app.bot.handlers import tts as tts_bot
from app.bot.handlers.tts import TTSPhase
from app.bot.state import UserStateManager
from app.bot.utils import audio_previews as previews_module
from app.bot.utils import texts
from app.bot.utils.audio_previews import AudioPreviews, PreviewWithdrawMiddleware
from app.core.exceptions import JsonItemChangedError
from app.infrastructure.anki.client import AnkiConnectError
from app.core.exceptions import FailureKind
from app.infrastructure.tts.errors import TTSEngineError
from app.schemas.tg.deep_link import TTSAudioAction
from app.services import media_service, tts_service
from app.services.media_staging import MediaStaging, media_staging
from tests.test_note_service import _model_note
from tests.tts_fakes import FakeEngine, fake_registry

CHAT = 42
PREVIEW_ID = 99
JPEG = bytes([0xFF, 0xD8, 0xFF, 0xE0]) + b"jpeg"
REFS = json.dumps([{"content": "はじめまして", "audios": []}], ensure_ascii=False)


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def engine(monkeypatch, tmp_path) -> FakeEngine:
    registry = fake_registry()
    monkeypatch.setattr(tts_service, "get_registry", lambda: registry)

    async def to_mp3(self, data, detected, *, purpose="upload"):
        return b"ID3mp3"

    monkeypatch.setattr(media_service.MediaService, "_to_mp3", to_mp3)
    monkeypatch.setattr(media_staging, "root", MediaStaging(tmp_path / "staging").root)
    monkeypatch.setattr(tts_service.avatar_service, "web_avatars", lambda: ["弦巻マキ.jpg"])
    return registry.engine("fake")


@pytest.fixture(autouse=True)
def previews(monkeypatch) -> AudioPreviews:
    """每個測試用自己的試聽登記表（整個 process 共用的那份會跨測試留下試聽）。"""
    registry = AudioPreviews()
    monkeypatch.setattr(tts_bot, "audio_previews", registry)
    return registry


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
    msg.answer_audio = mock.AsyncMock(return_value=mock.MagicMock(message_id=PREVIEW_ID))
    msg.bot.delete_message = mock.AsyncMock()
    msg.bot.edit_message_text = mock.AsyncMock()
    msg.message_id = 50
    msg.edit_text = mock.AsyncMock()
    msg.edit_reply_markup = mock.AsyncMock()
    return msg, status


def sent(method) -> list[str]:
    return [call.args[0] for call in method.await_args_list]


def buttons(markup) -> list[tuple[str, str]]:
    return [(button.text, button.callback_data) for row in markup.inline_keyboard for button in row]


class Flow:
    """One user's flow: starts it, then presses its buttons (``verb`` is for example ``"v:0"`` or ``"pick"``)."""

    def __init__(self, engine, client=None, field="References", index="0"):
        self.engine = engine
        self.client = client or anki()
        self.manager = UserStateManager()
        msg, self.status = message()
        action = TTSAudioAction(action_type="tts_audio", field_name=field, index=index, card_id="SC_1")
        run(tts_bot.start_tts(msg, self.client, self.manager, action))
        self.start_message = msg

    @property
    def state(self):
        return self.manager.get_state(CHAT)

    @property
    def flow_id(self) -> str:
        return self.state.extra["flow"]

    def callback(self, verb: str, flow_id: str | None = None):
        cb = mock.MagicMock()
        cb.data = f"tts:{flow_id or self.flow_id}:{verb}"
        cb.answer = mock.AsyncMock()
        cb.message, _ = message()
        return cb

    def press(self, verb: str):
        cb = self.callback(verb)
        handler = {
            "v": tts_bot.handle_voice,
            "plain": tts_bot.handle_plain,
            "go": tts_bot.handle_go,
            "style": tts_bot.handle_style_switch,
            "pick": tts_bot.handle_pick_again,
            "cancel": tts_bot.handle_cancel,
        }
        run(handler[verb.split(":")[0]](cb, self.manager))
        return cb

    def save(self, service):
        cb = self.callback("save")
        run(tts_bot.handle_save(cb, self.manager, self.client, service))
        return cb

    def clip_name(self) -> str:
        return json.loads(self.state.extra["clip"])["filename"]


def note_service(**kwargs):
    service = mock.MagicMock()
    service.run_action = mock.AsyncMock(**kwargs)
    return service


# ---------------------------------------------------------------- 開始


def test_start_shows_the_text_and_the_voices_default_first(engine):
    flow = Flow(engine)
    (call,) = flow.status.edit_text.await_args_list
    assert "はじめまして" in call.args[0]
    assert "參考範本" in call.args[0]
    fid = flow.flow_id
    # 角色並排在同一排：沒標星號的在左、標星號的在右
    assert [[(b.text, b.callback_data) for b in row] for row in call.kwargs["reply_markup"].inline_keyboard] == [
        [("弦巻マキ", f"tts:{fid}:v:0"), ("⭐ 水奈瀬コウ", f"tts:{fid}:v:1")],
        [("✖️ 取消", f"tts:{fid}:cancel")],
    ]
    assert flow.state.action == TTSPhase.PICK
    assert flow.state.extra["note_id"] == "7"


def test_start_for_a_missing_card(engine):
    flow = Flow(engine, client=anki(note=False))
    assert sent(flow.start_message.answer) == [texts.CARD_NOT_FOUND]
    assert flow.state is None


def test_start_when_anki_is_unreachable(engine):
    client = anki()
    client.find_notes = mock.AsyncMock(side_effect=AnkiConnectError("refused"))
    flow = Flow(engine, client=client)
    assert sent(flow.start_message.answer) == [texts.ANKI_UNREACHABLE]
    assert flow.state is None


def test_start_for_a_note_type_without_a_handler(engine):
    with mock.patch.object(tts_bot.handler_registry, "handler_for_note_type", return_value=None):
        flow = Flow(engine, client=anki(_model_note(7, "Speaking_Coach_Dark")))
    assert "Speaking_Coach_Dark" in sent(flow.start_message.answer)[0]
    assert flow.state is None


def test_start_for_a_language_without_voices(engine):
    note = _model_note(7, "Speaking_Coach_Dark", Prompt="Hi", Target_Language="en-US")
    flow = Flow(engine, client=anki(note), field="Prompt_Audios", index="none")
    assert sent(flow.status.edit_text) == ["❌ 英文還不支援 AI 語音。"]
    assert flow.state is None


def test_start_for_a_stale_reference(engine):
    flow = Flow(engine, index="4")
    assert "沒有這一筆" in sent(flow.status.edit_text)[0]
    assert flow.state is None


def test_start_when_the_service_is_off(monkeypatch, engine):
    async def down(self):
        raise TTSEngineError("連不上語音服務（FAKE），可能沒開機", kind=FailureKind.UNREACHABLE)

    monkeypatch.setattr(FakeEngine, "list_voices", down)
    flow = Flow(engine)
    assert sent(flow.status.edit_text) == ["❌ 連不上語音服務（FAKE），可能沒開機"]


# ---------------------------------------------------------------- 生成與試聽


def test_choosing_a_voice_synthesizes_and_sends_the_clip(engine):
    flow = Flow(engine)
    cb = flow.press("v:0")
    assert engine.calls == [("はじめまして", "maki", "JA")]
    assert sent(cb.message.edit_text) == ["⏳ 生成語音中…（弦巻マキ）", "✅ 生成好了（弦巻マキ），請試聽："]
    (audio_call,) = cb.message.answer_audio.await_args_list
    assert audio_call.args[0].data == b"ID3mp3"
    assert audio_call.kwargs["performer"] == "弦巻マキ"
    fid = flow.flow_id
    assert [data for _, data in buttons(audio_call.kwargs["reply_markup"])] == [
        f"tts:{fid}:save", f"tts:{fid}:pick", f"tts:{fid}:cancel"
    ]
    assert flow.state.action == TTSPhase.PREVIEW
    clip = json.loads(flow.state.extra["clip"])
    assert (clip["speaker"], clip["avatar"]) == ("弦巻マキ", "弦巻マキ.jpg")
    assert media_staging.read(clip["filename"]) == b"ID3mp3"


def test_the_clip_to_listen_to_has_the_voice_avatar_as_its_cover(engine, monkeypatch, tmp_path):
    """試聽音檔用角色頭像當封面，選角色時就看得到存進卡片後的頭像。"""
    folder = tmp_path / "avatars"
    folder.mkdir()
    (folder / "弦巻マキ.jpg").write_bytes(JPEG)
    monkeypatch.setattr(tts_service.avatar_service, "AVATARS_DIR", folder)
    cb = Flow(engine).press("v:0")
    (audio_call,) = cb.message.answer_audio.await_args_list
    assert audio_call.kwargs["thumbnail"].data == JPEG
    assert "弦巻マキ" in audio_call.kwargs["caption"]


def test_a_voice_without_a_usable_avatar_has_no_cover(engine, monkeypatch, tmp_path):
    folder = tmp_path / "avatars"
    folder.mkdir()
    (folder / "弦巻マキ.png").write_bytes(bytes([0x89]) + b"PNG")
    monkeypatch.setattr(tts_service.avatar_service, "AVATARS_DIR", folder)
    monkeypatch.setattr(tts_service.avatar_service, "web_avatars", lambda: ["弦巻マキ.png"])
    cb = Flow(engine).press("v:0")
    assert cb.message.answer_audio.await_args.kwargs["thumbnail"] is None


def test_a_retry_is_shown(engine):
    engine.failures = [TTSEngineError("off", kind=FailureKind.UNREACHABLE)]
    flow = Flow(engine)
    assert "⏳ 重試中（2/3）…（弦巻マキ）" in sent(flow.press("v:0").message.edit_text)


def test_a_failure_offers_retry_another_voice_or_cancel_and_is_logged(engine, caplog):
    engine.failures = [TTSEngineError("這段文字念不了：x", kind=FailureKind.REJECTED, engine_id="fake")]
    flow = Flow(engine)
    with caplog.at_level(logging.WARNING):
        cb = flow.press("v:0")
    last = cb.message.edit_text.await_args_list[-1]
    assert last.args[0] == "❌ 這段文字念不了：x"
    fid = flow.flow_id
    assert [data for _, data in buttons(last.kwargs["reply_markup"])] == [f"tts:{fid}:plain:0", f"tts:{fid}:pick", f"tts:{fid}:cancel"]
    assert flow.state.action == TTSPhase.PICK
    assert "TTS_REJECTED" in caplog.text and "SC_1" in caplog.text
    flow.press("plain:0")  # 重試會再合成一次
    assert len(engine.calls) == 2


def test_after_a_timeout_there_is_no_immediate_retry_button(engine):
    """逾時時服務可能還在排隊：馬上重送只會多排一次，所以不給「重試」，只給換角色與取消。"""
    engine.failures = [TTSEngineError("語音服務超過 600 秒沒有回應", kind=FailureKind.TIMEOUT)]
    flow = Flow(engine)
    last = flow.press("v:0").message.edit_text.await_args_list[-1]
    assert [data.split(":")[2] for _, data in buttons(last.kwargs["reply_markup"])] == ["pick", "cancel"]


def test_a_second_tap_while_generating_does_nothing(engine):
    """真的並行：第一次還在合成時，第二次點擊只回「正在處理」，只合成一次。"""
    flow = Flow(engine)

    async def both():
        engine.gate = asyncio.Event()
        first = asyncio.create_task(tts_bot.handle_voice(flow.callback("v:0"), flow.manager))
        await asyncio.sleep(0.01)
        second = flow.callback("v:1")
        await tts_bot.handle_voice(second, flow.manager)
        engine.gate.set()
        await first
        return second

    second = run(both())
    second.answer.assert_awaited_once_with(tts_bot.TTS_BUSY_ALERT)
    assert len(engine.calls) == 1


def test_a_button_of_an_older_flow_does_nothing(engine):
    """先後開兩張卡：前一張卡訊息上的按鈕不能作用在新的流程上。"""
    flow = Flow(engine)
    old_id = flow.flow_id
    action = TTSAudioAction(action_type="tts_audio", field_name="Prompt_Audios", index="none", card_id="SC_1")
    msg, _ = message()
    run(tts_bot.start_tts(msg, flow.client, flow.manager, action))
    assert flow.flow_id != old_id
    cb = flow.callback("v:0", flow_id=old_id)
    run(tts_bot.handle_voice(cb, flow.manager))
    cb.answer.assert_awaited_once_with(tts_bot.TTS_EXPIRED_ALERT, show_alert=True)
    assert engine.calls == []


def test_a_button_after_the_flow_expired(engine):
    flow = Flow(engine)
    flow.manager.clear_state(CHAT)
    cb = flow.callback("v:0", flow_id="abcdef")
    run(tts_bot.handle_voice(cb, flow.manager))
    cb.answer.assert_awaited_once_with(tts_bot.TTS_EXPIRED_ALERT, show_alert=True)


def test_a_voice_index_out_of_range(engine):
    cb = Flow(engine).press("v:9")
    cb.answer.assert_awaited_once_with(tts_bot.TTS_EXPIRED_ALERT, show_alert=True)


def test_an_unexpected_error_while_synthesizing_does_not_leave_the_flow_stuck(engine):
    flow = Flow(engine)
    engine.failures = [RuntimeError("bug")]
    with pytest.raises(RuntimeError):
        flow.press("v:0")
    assert flow.state.action == TTSPhase.PICK
    flow.press("v:0")  # 之後照常能用
    assert flow.state.action == TTSPhase.PREVIEW


def test_a_telegram_error_before_synthesizing_does_not_leave_the_flow_stuck(engine):
    flow = Flow(engine)
    cb = flow.callback("v:0")
    cb.message.edit_text = mock.AsyncMock(side_effect=TelegramBadRequest(mock.MagicMock(), "message is not modified"))
    with pytest.raises(TelegramBadRequest):
        run(tts_bot.handle_voice(cb, flow.manager))
    assert flow.state.action == TTSPhase.PICK
    assert engine.calls == []


def test_a_clip_that_cannot_be_sent_is_dropped_and_the_flow_goes_back(engine):
    flow = Flow(engine)
    cb = flow.callback("v:0")
    cb.message.answer_audio = mock.AsyncMock(side_effect=TelegramBadRequest(mock.MagicMock(), "file too big"))
    with pytest.raises(TelegramBadRequest):
        run(tts_bot.handle_voice(cb, flow.manager))
    assert flow.state.action == TTSPhase.PICK
    assert "clip" not in flow.state.extra
    assert list(media_staging.root.glob("*.mp3")) == []


def test_a_flow_replaced_during_synthesis_drops_the_clip(engine):
    """合成期間使用者開了另一張卡的 AI 語音：舊的結果不能套到新的流程上，暫存檔要丟掉。"""
    flow = Flow(engine)
    cb = flow.callback("v:0")

    async def replaced():
        engine.gate = asyncio.Event()
        task = asyncio.create_task(tts_bot.handle_voice(cb, flow.manager))
        await asyncio.sleep(0.01)
        msg, _ = message()
        action = TTSAudioAction(action_type="tts_audio", field_name="Prompt_Audios", index="none", card_id="SC_1")
        await tts_bot.start_tts(msg, flow.client, flow.manager, action)
        engine.gate.set()
        await task

    run(replaced())
    assert "過期或被新的取代" in sent(cb.message.edit_text)[-1]
    cb.message.answer_audio.assert_not_awaited()
    assert flow.state.action == TTSPhase.PICK
    assert list(media_staging.root.glob("*.mp3")) == []


# ---------------------------------------------------------------- 存進卡片


def test_save_stores_the_clip_and_runs_add_audio(engine):
    flow = Flow(engine)
    flow.press("v:0")
    filename = flow.clip_name()
    service = note_service(return_value=None)
    cb = flow.save(service)
    stored = flow.client.store_media_file.await_args.args[0]
    assert stored.filename == filename
    service.run_action.assert_awaited_once_with(
        7, "add_audio",
        {"field_name": "References", "index": "0", "audio": filename, "speaker": "弦巻マキ", "avatar": "弦巻マキ.jpg"},
    )
    status = cb.message.answer.return_value
    assert sent(status.edit_text) == ["✅ 已加入參考範本（說話者：弦巻マキ）"]
    assert flow.state is None
    assert media_staging.read(filename) is None


def test_a_second_save_tap_while_saving_does_not_write_twice(engine):
    flow = Flow(engine)
    flow.press("v:0")

    async def both():
        gate = asyncio.Event()

        async def slow_write(*args):
            await gate.wait()

        service = note_service(side_effect=slow_write)
        first = asyncio.create_task(tts_bot.handle_save(flow.callback("save"), flow.manager, flow.client, service))
        await asyncio.sleep(0.01)
        second = flow.callback("save")
        await tts_bot.handle_save(second, flow.manager, flow.client, service)
        gate.set()
        await first
        return second, service

    second, service = run(both())
    second.answer.assert_awaited_once_with(tts_bot.TTS_BUSY_ALERT)
    service.run_action.assert_awaited_once()
    flow.client.store_media_file.assert_awaited_once()


def test_an_expired_clip_asks_to_generate_again(engine):
    flow = Flow(engine)
    flow.press("v:0")
    media_staging.discard(flow.clip_name())
    service = note_service(return_value=None)
    cb = flow.save(service)
    status = cb.message.answer.return_value
    last = status.edit_text.await_args_list[-1]
    assert "已經過期" in last.args[0] and "重新選角色" in last.args[0]
    assert buttons(last.kwargs["reply_markup"])[0][1].endswith(":v:0")
    service.run_action.assert_not_awaited()
    flow.client.store_media_file.assert_not_awaited()
    assert flow.state.action == TTSPhase.PICK


def test_anki_unreachable_keeps_the_clip_so_saving_can_be_retried(engine):
    flow = Flow(engine)
    flow.press("v:0")
    filename = flow.clip_name()
    flow.client.find_notes = mock.AsyncMock(return_value=[])  # 撤回前會查「有沒有筆記在用這個檔」
    cb = flow.save(note_service(side_effect=AnkiConnectError("refused")))
    status = cb.message.answer.return_value
    last = status.edit_text.await_args_list[-1]
    assert "音檔還在" in last.args[0]
    assert buttons(last.kwargs["reply_markup"])[0] == ("💾 再存一次", f"tts:{flow.flow_id}:save")
    assert flow.state.action == TTSPhase.PREVIEW
    assert media_staging.read(filename) == b"ID3mp3"
    flow.save(note_service(return_value=None))
    assert flow.state is None


def test_a_failed_save_undoes_the_stored_clip(engine):
    flow = Flow(engine)
    flow.press("v:0")
    filename = flow.clip_name()
    flow.client.find_notes = mock.AsyncMock(return_value=[])
    cb = flow.save(note_service(side_effect=JsonItemChangedError("參考範本沒有這一筆，請重新整理卡片後再試。")))
    flow.client.delete_media_file.assert_awaited_once_with(filename)
    status = cb.message.answer.return_value
    assert sent(status.edit_text)[0].startswith("❌ 寫回 Anki 失敗：")
    assert flow.state is None
    assert media_staging.read(filename) is None


def test_an_unexpected_error_while_saving_ends_the_flow(engine):
    flow = Flow(engine)
    flow.press("v:0")
    filename = flow.clip_name()
    flow.client.find_notes = mock.AsyncMock(return_value=[])
    with pytest.raises(RuntimeError):
        flow.save(note_service(side_effect=RuntimeError("bug")))
    flow.client.delete_media_file.assert_awaited_once_with(filename)
    assert flow.state is None
    assert media_staging.read(filename) is None


# ---------------------------------------------------------------- 換角色與取消


def test_pick_again_drops_the_clip_and_shows_the_voices(engine):
    flow = Flow(engine)
    flow.press("v:0")
    filename = flow.clip_name()
    cb = flow.press("pick")
    assert media_staging.read(filename) is None
    assert flow.state.action == TTSPhase.PICK
    assert "clip" not in flow.state.extra
    (call,) = cb.message.answer.await_args_list
    assert buttons(call.kwargs["reply_markup"])[:2] == [("弦巻マキ", f"tts:{flow.flow_id}:v:0"), ("⭐ 水奈瀬コウ", f"tts:{flow.flow_id}:v:1")]


def test_cancel_drops_the_clip_and_ends_the_flow(engine):
    flow = Flow(engine)
    flow.press("v:0")
    filename = flow.clip_name()
    cb = flow.press("cancel")
    assert media_staging.read(filename) is None
    assert flow.state is None
    assert sent(cb.message.answer) == ["✖️ 已取消 AI 語音，卡片沒有變動。"]


def test_cancel_while_saving_does_nothing(engine):
    flow = Flow(engine)
    flow.press("v:0")
    flow.state.action = TTSPhase.SAVING
    cb = flow.press("cancel")
    assert flow.state is not None
    cb.answer.assert_awaited_once_with(tts_bot.TTS_BUSY_ALERT)


# ---------------------------------------------------------------- 試聽訊息用完就刪


def deleted(callback) -> list[int]:
    return [call.kwargs["message_id"] for call in callback.message.bot.delete_message.await_args_list]


def test_the_preview_message_is_remembered(engine):
    flow = Flow(engine)
    flow.press("v:0")
    assert flow.state.extra["preview"] == str(PREVIEW_ID)


def test_saving_deletes_the_preview_so_old_clips_do_not_play_along(engine):
    """Telegram 會把聊天室裡的音檔接著播：存進卡片後刪掉試聽訊息，聊天室只留目前這一條。"""
    flow = Flow(engine)
    flow.press("v:0")
    cb = flow.save(note_service(return_value=None))
    assert deleted(cb) == [PREVIEW_ID]


@pytest.mark.parametrize("verb", ["pick", "cancel"])
def test_another_voice_or_cancel_deletes_the_preview(engine, verb):
    flow = Flow(engine)
    flow.press("v:0")
    cb = flow.press(verb)
    assert deleted(cb) == [PREVIEW_ID]
    if verb == "pick":
        assert "preview" not in flow.state.extra


def test_the_preview_stays_when_anki_is_unreachable_so_it_can_be_saved_again(engine):
    flow = Flow(engine)
    flow.press("v:0")
    flow.client.find_notes = mock.AsyncMock(return_value=[])
    cb = flow.save(note_service(side_effect=AnkiConnectError("refused")))
    assert deleted(cb) == []
    assert flow.state.extra["preview"] == str(PREVIEW_ID)


def test_a_new_card_deletes_the_previous_preview(engine):
    flow = Flow(engine)
    flow.press("v:0")
    old_clip = flow.clip_name()
    msg, _ = message()
    action = TTSAudioAction(action_type="tts_audio", field_name="Prompt_Audios", index="none", card_id="SC_1")
    run(tts_bot.start_tts(msg, flow.client, flow.manager, action))
    msg.bot.delete_message.assert_awaited_once_with(chat_id=CHAT, message_id=PREVIEW_ID)
    assert media_staging.read(old_clip) is None
    assert "preview" not in flow.state.extra


def test_a_preview_that_cannot_be_deleted_is_left_alone(engine):
    flow = Flow(engine)
    flow.press("v:0")
    cb = flow.callback("cancel")
    cb.message.bot.delete_message = mock.AsyncMock(side_effect=TelegramBadRequest(mock.MagicMock(), "message can't be deleted"))
    run(tts_bot.handle_cancel(cb, flow.manager))
    assert flow.state is None


# ---------------------------------------------------------------- 試聽自動撤回（最長 10 分鐘、做了別的操作就撤回）


def update_from(chat_id: int, callback_data: str | None = None):
    """一個 update，以及中介層從 aiogram 拿到的 data（只用到 event_chat）。"""
    from aiogram.types import CallbackQuery, Update

    event = mock.MagicMock(spec=Update)
    event.callback_query = None
    if callback_data is not None:
        event.callback_query = mock.MagicMock(spec=CallbackQuery)
        event.callback_query.data = callback_data
    chat = mock.MagicMock()
    chat.id = chat_id
    return event, {"event_chat": chat}


def generated(engine, previews) -> tuple[Flow, mock.MagicMock]:
    """生成好一段試聽：回傳流程，以及傳出試聽的那個按鈕（試聽登記的 bot 是它的）。"""
    flow = Flow(engine)
    cb = flow.press("v:0")
    assert previews.message_id(CHAT) == PREVIEW_ID
    return flow, cb


def notice(cb) -> str:
    (call,) = cb.message.bot.edit_message_text.await_args_list
    assert call.kwargs["message_id"] == cb.message.message_id
    return call.args[0]


def test_another_action_in_the_chat_withdraws_the_preview_and_ends_the_flow(engine, previews):
    flow, cb = generated(engine, previews)
    clip = flow.clip_name()
    handler = mock.AsyncMock(return_value="handled")
    event, data = update_from(CHAT)
    assert run(PreviewWithdrawMiddleware(previews)(handler, event, data)) == "handled"
    assert deleted(cb) == [PREVIEW_ID]
    assert flow.state is None
    assert media_staging.read(clip) is None
    assert "做了別的操作" in notice(cb)
    assert previews.message_id(CHAT) is None


def test_the_flows_own_buttons_keep_the_preview(engine, previews):
    flow, cb = generated(engine, previews)
    event, data = update_from(CHAT, f"tts:{flow.flow_id}:save")
    run(PreviewWithdrawMiddleware(previews)(mock.AsyncMock(), event, data))
    assert deleted(cb) == []
    assert flow.state.action == TTSPhase.PREVIEW


def test_a_button_of_another_menu_withdraws_the_preview(engine, previews):
    flow, cb = generated(engine, previews)
    event, data = update_from(CHAT, "pp:s:7")
    run(PreviewWithdrawMiddleware(previews)(mock.AsyncMock(), event, data))
    assert deleted(cb) == [PREVIEW_ID]
    assert flow.state is None


def test_another_chat_does_not_touch_the_preview(engine, previews):
    flow, cb = generated(engine, previews)
    event, data = update_from(CHAT + 1)
    run(PreviewWithdrawMiddleware(previews)(mock.AsyncMock(), event, data))
    assert deleted(cb) == []


def test_an_unattended_preview_is_withdrawn_after_the_time_limit(engine, previews, monkeypatch):
    monkeypatch.setattr(previews_module, "preview_seconds", lambda: 0.01)
    flow = Flow(engine)
    cb = flow.callback("v:0")

    async def scenario():
        await tts_bot.handle_voice(cb, flow.manager)
        await asyncio.sleep(0.1)

    run(scenario())
    assert deleted(cb) == [PREVIEW_ID]
    assert flow.state is None
    assert "超過" in notice(cb)


def test_the_time_limit_is_ten_minutes_at_most(monkeypatch):
    monkeypatch.setattr(previews_module.settings, "TG_STATE_EXPIRE_MINUTES", 30)
    assert previews_module.preview_seconds() == 600
    monkeypatch.setattr(previews_module.settings, "TG_STATE_EXPIRE_MINUTES", 5)
    assert previews_module.preview_seconds() == 300


def test_a_withdrawal_while_saving_leaves_the_flow_to_the_save(engine, previews):
    flow, cb = generated(engine, previews)
    flow.state.action = TTSPhase.SAVING
    run(previews.withdraw(CHAT, previews_module.TIMEOUT))
    assert deleted(cb) == [PREVIEW_ID]
    assert flow.state.action == TTSPhase.SAVING
    cb.message.bot.edit_message_text.assert_not_awaited()


def test_saving_forgets_the_preview_so_nothing_is_withdrawn_later(engine, previews):
    flow, _ = generated(engine, previews)
    flow.save(note_service(return_value=None))
    assert previews.message_id(CHAT) is None


def test_shutdown_withdraws_the_preview(engine, previews):
    flow, cb = generated(engine, previews)
    run(previews.shutdown())
    assert deleted(cb) == [PREVIEW_ID]
    assert "重新啟動" in notice(cb)


def test_the_router_is_registered():
    from app.bot.dispatcher import setup_dispatcher

    dispatcher = setup_dispatcher()
    assert "tts_router" in [router.name for router in dispatcher.sub_routers]
    # 試聽撤回的中介層也要接上（setup_dispatcher 每個 process 只能呼叫一次，所以在這裡一起檢查）
    assert any(isinstance(m, PreviewWithdrawMiddleware) for m in dispatcher.update.outer_middleware)


# ---------------------------------------------------------------- 念法（tts_emotion 計畫書 §4.9）

from app.core.exceptions import LLMServiceError  # noqa: E402
from app.infrastructure.tts.base import TTSProgress  # noqa: E402
from app.services import tts_style  # noqa: E402
from tests.test_tts_style import llm_route, voicepeak_registry  # noqa: E402
from tests.test_tts_voicepeak_style import JobService  # noqa: E402

TWO_SENTENCES = json.dumps([{"content": "もう、何やってるの！仕方ないなあ。", "audios": []}], ensure_ascii=False)
ONE_ANSWER = {
    "reason": "初次見面，帶點開心。",
    "style": {"segments": [{"index": 0, "emotions": {"happy": 0.4}, "speed": 1.05, "pitch": 20}]},
}


@pytest.fixture
def vp(monkeypatch, tmp_path) -> JobService:
    """VOICEPEAK（真的引擎類別，接假服務）加上假引擎；回傳假的 VoicePeakService。"""
    service = JobService()
    registry = voicepeak_registry(service)
    monkeypatch.setattr(tts_service, "get_registry", lambda: registry)

    async def to_mp3(self, data, detected, *, purpose="upload"):
        return b"ID3mp3"

    monkeypatch.setattr(media_service.MediaService, "_to_mp3", to_mp3)
    monkeypatch.setattr(media_staging, "root", MediaStaging(tmp_path / "staging").root)
    monkeypatch.setattr(tts_service.avatar_service, "web_avatars", lambda: ["弦巻マキ.jpg"])
    return service


def answer_with(monkeypatch, parsed=None, error=None):
    route, client = llm_route(parsed, error=error)
    monkeypatch.setattr(tts_style, "STYLE_ROUTE", route)
    return client


def voice_index(flow: Flow, voice_id: str) -> str:
    return str([voice[0] for voice in json.loads(flow.state.extra["voices"])].index(voice_id))


def styled_flow(note=None) -> tuple[Flow, str]:
    """開好「🎭 帶念法」的流程，與 VOICEPEAK 弦巻マキ的按鈕位置。"""
    flow = Flow(None, client=anki(note))
    flow.press("style")
    return flow, voice_index(flow, "voicepeak:maki")


def test_no_style_switch_without_a_voice_that_offers_styles(engine):
    flow = Flow(engine)
    markup = flow.status.edit_text.await_args.kwargs["reply_markup"]
    assert not any("帶念法" in text for text, _ in buttons(markup))


def test_the_style_switch_turns_on_and_off(vp):
    flow = Flow(None)
    markup = flow.status.edit_text.await_args.kwargs["reply_markup"]
    assert ("🎭 帶念法：關", f"tts:{flow.flow_id}:style") in buttons(markup)
    cb = flow.press("style")
    assert flow.state.extra["style_on"] == "1" and flow.state.action == TTSPhase.PICK
    edited = cb.message.edit_text.await_args
    assert "帶念法開著" in edited.args[0]
    assert ("🎭 帶念法：開", f"tts:{flow.flow_id}:style") in buttons(edited.kwargs["reply_markup"])
    flow.press("style")
    assert "style_on" not in flow.state.extra


def test_a_voice_without_styles_is_synthesized_at_once_even_with_the_switch_on(vp, monkeypatch):
    client = answer_with(monkeypatch, ONE_ANSWER)
    flow, _ = styled_flow()
    flow.press(f"v:{voice_index(flow, 'fake:maki')}")
    client.generate_structured_data.assert_not_awaited()
    assert flow.state.action == TTSPhase.PREVIEW


def test_a_recommendation_is_shown_and_then_used(vp, monkeypatch):
    answer_with(monkeypatch, ONE_ANSWER)
    flow, maki = styled_flow()
    cb = flow.press(f"v:{maki}")
    texts_sent = sent(cb.message.edit_text)
    assert texts_sent[0] == "⏳ 推薦念法中…（弦巻マキ）"
    shown = cb.message.edit_text.await_args
    assert "念法建議（弦巻マキ）" in shown.args[0]
    # The LLM's speed 1.05 and pitch 20 are shown on the -100～+100 scale (+5, +6.67 → +7).
    # LLM 給的語速 1.05、音高 20 以 -100～+100 的刻度顯示（+5、+6.67 → +7）。
    assert "喜び 0.4／話速 +5、ピッチ +7" in shown.args[0] and "💬 初次見面，帶點開心。" in shown.args[0]
    fid = flow.flow_id
    assert [data for _, data in buttons(shown.kwargs["reply_markup"])] == [
        f"tts:{fid}:go", f"tts:{fid}:plain:{maki}", f"tts:{fid}:pick", f"tts:{fid}:cancel"
    ]
    assert flow.state.action == TTSPhase.CONFIRM_STYLE
    assert json.loads(flow.state.extra["style"])["segments"][0]["emotions"] == {"happy": 0.4}

    cb = flow.press("go")
    assert sent(cb.message.edit_text)[0] == "⏳ 生成語音中…（弦巻マキ，帶念法）"
    [job] = vp.bodies("/v1/voicepeak/jobs")
    assert job["voice"] == "maki"
    # The stored style went through the shown scale and back: the job reads the LLM's own values.
    # 存著的念法經過顯示刻度再換回來：job 念的是 LLM 原本的數值。
    assert {key: job["blocks"][0][key] for key in ("speed", "pitch")} == {"speed": 1.05, "pitch": 20.0}
    assert vp.count("/v1/audio/speech") == 0
    assert flow.state.action == TTSPhase.PREVIEW
    assert "style" not in flow.state.extra and flow.state.extra["style_on"] == "1"


def test_a_recommendation_that_changes_nothing_says_so(vp, monkeypatch):
    answer_with(monkeypatch, {"reason": "平鋪直敘就好。", "style": {"segments": [{"index": 0, "emotions": {}}]}})
    flow, maki = styled_flow()
    shown = flow.press(f"v:{maki}").message.edit_text.await_args.args[0]
    assert "這段照預設念就好。" in shown and "💬 平鋪直敘就好。" in shown


def test_several_sentences_list_only_what_changes(vp, monkeypatch):
    answer_with(monkeypatch, {
        "reason": "",
        "style": {"segments": [{"index": 0, "emotions": {"tsukkomi": 0.6}}, {"index": 1, "emotions": {}}]},
    })
    note = _model_note(7, "Speaking_Coach_Dark", Prompt="財布忘れた", References=TWO_SENTENCES, Target_Language="ja-JP")
    flow, maki = styled_flow(note)
    shown = flow.press(f"v:{maki}").message.edit_text.await_args.args[0]
    assert "1. もう、何やってるの！\n　→ ツッコミ 0.6" in shown
    assert "2." not in shown and "其他句照預設念。" in shown and "💬" not in shown


def test_the_flow_keeps_the_note_type_and_context_for_the_prompt(vp, monkeypatch):
    client = answer_with(monkeypatch, ONE_ANSWER)
    note = _model_note(7, "Speaking_Coach_Dark", Prompt="自己紹介", Context="新しい職場で", References=REFS, Target_Language="ja-JP")
    flow, maki = styled_flow(note)
    flow.press(f"v:{maki}")
    assert "新しい職場で" in client.generate_structured_data.await_args.kwargs["user_prompt"]


def test_a_failed_recommendation_offers_reading_without_a_style(vp, monkeypatch, caplog):
    answer_with(monkeypatch, error=LLMServiceError("模型逾時"))
    flow, maki = styled_flow()
    with caplog.at_level(logging.WARNING):
        cb = flow.press(f"v:{maki}")
    last = cb.message.edit_text.await_args
    assert last.args[0] == "❌ 念法推薦失敗：模型逾時"
    fid = flow.flow_id
    assert [data for _, data in buttons(last.kwargs["reply_markup"])] == [
        f"tts:{fid}:plain:{maki}", f"tts:{fid}:v:{maki}", f"tts:{fid}:pick", f"tts:{fid}:cancel"
    ]
    assert flow.state.action == TTSPhase.PICK
    assert "模型逾時" in caplog.text
    flow.press(f"plain:{maki}")
    assert vp.count("/v1/audio/speech") == 1 and vp.count("/v1/voicepeak/jobs") == 0
    assert flow.state.action == TTSPhase.PREVIEW


def test_reading_without_the_recommended_style(vp, monkeypatch):
    answer_with(monkeypatch, ONE_ANSWER)
    flow, maki = styled_flow()
    flow.press(f"v:{maki}")
    cb = flow.press(f"plain:{maki}")
    assert sent(cb.message.edit_text)[0] == "⏳ 生成語音中…（弦巻マキ）"
    assert vp.count("/v1/audio/speech") == 1 and vp.count("/v1/voicepeak/jobs") == 0


def test_another_voice_after_a_recommendation_keeps_the_switch_on(vp, monkeypatch):
    answer_with(monkeypatch, ONE_ANSWER)
    flow, maki = styled_flow()
    flow.press(f"v:{maki}")
    cb = flow.press("pick")
    assert flow.state.action == TTSPhase.PICK
    assert "style" not in flow.state.extra and flow.state.extra["style_on"] == "1"
    markup = cb.message.answer.await_args.kwargs["reply_markup"]
    assert any(text == "🎭 帶念法：開" for text, _ in buttons(markup))


def test_cancel_while_confirming_a_style(vp, monkeypatch):
    answer_with(monkeypatch, ONE_ANSWER)
    flow, maki = styled_flow()
    flow.press(f"v:{maki}")
    flow.press("cancel")
    assert flow.state is None


@pytest.mark.parametrize("verb", ["go", "style"])
def test_style_buttons_in_the_wrong_phase_do_nothing(vp, monkeypatch, verb):
    """「用這個生成」只在確認念法時有效，「帶念法」開關只在選角色時有效。"""
    answer_with(monkeypatch, ONE_ANSWER)
    flow, maki = styled_flow()
    if verb == "style":
        flow.press(f"v:{maki}")
    phase = flow.state.action
    cb = flow.press(verb)
    cb.answer.assert_awaited_once_with(tts_bot.TTS_BUSY_ALERT)
    assert flow.state.action == phase
    assert vp.count("/v1/voicepeak/jobs") == 0


def test_a_style_button_of_an_older_flow_does_nothing(vp, monkeypatch):
    answer_with(monkeypatch, ONE_ANSWER)
    flow, maki = styled_flow()
    flow.press(f"v:{maki}")
    cb = flow.callback("go", flow_id="abcdef")
    run(tts_bot.handle_go(cb, flow.manager))
    cb.answer.assert_awaited_once_with(tts_bot.TTS_EXPIRED_ALERT, show_alert=True)
    assert flow.state.action == TTSPhase.CONFIRM_STYLE


def test_a_failed_styled_synthesis_keeps_the_style_for_a_retry(vp, monkeypatch):
    answer_with(monkeypatch, ONE_ANSWER)
    flow, maki = styled_flow()
    flow.press(f"v:{maki}")
    vp.states = [{"status": "failed", "error": "VOICEPEAK が落ちました", "progress": None}]
    cb = flow.press("go")
    last = cb.message.edit_text.await_args
    assert last.args[0].startswith("❌ ")
    assert flow.state.action == TTSPhase.CONFIRM_STYLE and "style" in flow.state.extra
    fid = flow.flow_id
    assert [data for _, data in buttons(last.kwargs["reply_markup"])] == [
        f"tts:{fid}:go", f"tts:{fid}:v:{maki}", f"tts:{fid}:plain:{maki}", f"tts:{fid}:pick", f"tts:{fid}:cancel"
    ]
    vp.states = [{"status": "done", "error": None, "progress": None}]
    flow.press("go")
    assert flow.state.action == TTSPhase.PREVIEW


def test_a_styled_synthesis_that_timed_out_offers_no_immediate_retry(vp, monkeypatch):
    """job 不是冪等的：逾時後服務可能還在念，馬上用同一個念法重送只會多排一個 job。"""
    answer_with(monkeypatch, ONE_ANSWER)
    flow, maki = styled_flow()
    flow.press(f"v:{maki}")
    vp.states = [{"status": "queued", "error": None, "progress": None}]
    last = flow.press("go").message.edit_text.await_args
    fid = flow.flow_id
    assert [data for _, data in buttons(last.kwargs["reply_markup"])] == [
        f"tts:{fid}:v:{maki}", f"tts:{fid}:plain:{maki}", f"tts:{fid}:pick", f"tts:{fid}:cancel"
    ]
    assert vp.count("/v1/voicepeak/jobs") == 1


def test_asking_again_from_the_style_screen_recommends_anew(vp, monkeypatch):
    client = answer_with(monkeypatch, ONE_ANSWER)
    flow, maki = styled_flow()
    flow.press(f"v:{maki}")
    cb = flow.press(f"v:{maki}")
    assert client.generate_structured_data.await_count == 2
    assert flow.state.action == TTSPhase.CONFIRM_STYLE
    assert sent(cb.message.edit_text)[0] == "⏳ 推薦念法中…（弦巻マキ）"


def test_a_second_tap_while_recommending_does_nothing(vp, monkeypatch):
    flow, maki = styled_flow()
    second = flow.callback(f"v:{maki}")
    calls = []

    async def recommend(source, field_name, voice_id):
        calls.append(voice_id)
        await tts_bot.handle_voice(second, flow.manager)
        raise LLMServiceError("模型逾時")

    monkeypatch.setattr(tts_service, "recommend_style", recommend)
    flow.press(f"v:{maki}")
    assert calls == ["voicepeak:maki"]
    second.answer.assert_awaited_once_with(tts_bot.TTS_BUSY_ALERT)


@pytest.mark.parametrize("fails", [False, True])
def test_a_flow_replaced_while_recommending_is_left_alone(vp, monkeypatch, fails):
    """推薦期間開了別張卡（或流程過期）：舊流程不能蓋掉新的狀態，訊息要說清楚。"""
    flow, maki = styled_flow()
    real_recommend = tts_service.recommend_style

    async def recommend(source, field_name, voice_id):
        flow.manager.set_state(CHAT, newer)
        if fails:
            raise LLMServiceError("模型逾時")
        return await real_recommend(source, field_name, voice_id)

    answer_with(monkeypatch, ONE_ANSWER)
    newer = tts_bot.UserState(action=TTSPhase.PICK, card_id="SC_2", extra={"flow": "beef01"})
    monkeypatch.setattr(tts_service, "recommend_style", recommend)
    cb = flow.press(f"v:{maki}")
    assert flow.manager.get_state(CHAT) is newer and newer.action == TTSPhase.PICK
    assert "過期或被新的取代" in cb.message.edit_text.await_args.args[0]


def test_a_stale_message_that_cannot_be_edited_is_left_alone(vp, monkeypatch):
    """流程被取代後，舊訊息改寫失敗（例如被刪掉）也只是記 log，不會變成未處理的例外。"""
    from aiogram.exceptions import TelegramBadRequest

    flow, maki = styled_flow()
    newer = tts_bot.UserState(action=TTSPhase.PICK, card_id="SC_2", extra={"flow": "beef01"})

    async def recommend(source, field_name, voice_id):
        flow.manager.set_state(CHAT, newer)
        raise LLMServiceError("模型逾時")

    async def edit_text(text, **kwargs):
        if "過期" in text:
            raise TelegramBadRequest(method=None, message="message to edit not found")

    monkeypatch.setattr(tts_service, "recommend_style", recommend)
    cb = flow.callback(f"v:{maki}")
    cb.message.edit_text.side_effect = edit_text
    run(tts_bot.handle_voice(cb, flow.manager))
    assert flow.manager.get_state(CHAT) is newer
    assert "過期" in cb.message.edit_text.await_args.args[0]


def test_a_broken_prompt_template_is_logged_with_its_traceback_and_not_offered_again(vp, monkeypatch, caplog):
    from app.core.template_engine import TemplateEngineError

    async def recommend(source, field_name, voice_id):
        raise TemplateEngineError("模板 prompts/tts/voicepeak/style.j2 渲染失敗：'x' is undefined")

    monkeypatch.setattr(tts_service, "recommend_style", recommend)
    flow, maki = styled_flow()
    with caplog.at_level(logging.ERROR):
        last = flow.press(f"v:{maki}").message.edit_text.await_args
    assert last.args[0] == "❌ 念法推薦失敗：念法的提示詞有誤，已經記錄下來"
    assert "再推薦" not in str(buttons(last.kwargs["reply_markup"]))
    [record] = [r for r in caplog.records if "模板有誤" in r.getMessage()]
    assert record.levelno == logging.ERROR and record.exc_info is not None


def test_a_queued_styled_synthesis_shows_its_position(vp, monkeypatch):
    answer_with(monkeypatch, ONE_ANSWER)
    flow, maki = styled_flow()
    flow.press(f"v:{maki}")
    vp.states = [
        {"status": "queued", "error": None, "progress": {"jobs_ahead": 2, "estimated_remaining_seconds": 70}},
        {"status": "done", "error": None, "progress": None},
    ]
    cb = flow.press("go")
    assert "⏳ 生成中（前面還有 2 個）…約 70 秒（弦巻マキ，帶念法）" in sent(cb.message.edit_text)


def test_progress_is_shown_at_most_every_few_seconds():
    msg, _ = message()
    now = [0.0]
    report = tts_bot._progress_reporter(msg, "弦巻マキ", clock=lambda: now[0])
    for at, progress in [(0, (2, 60)), (2, (1, 40)), (6, (1, 40)), (12, (1, 40)), (13, (0, 10)), (14, (0, None))]:
        now[0] = at
        run(report(TTSProgress(*progress)))
    assert sent(msg.edit_text) == [
        "⏳ 生成中（前面還有 2 個）…約 60 秒（弦巻マキ）",
        "⏳ 生成中（前面還有 1 個）…約 40 秒（弦巻マキ）",
        "⏳ 生成中…約 10 秒（弦巻マキ）",
    ]


def test_a_state_written_before_styles_still_reads():
    """部署前寫下的狀態：角色只有三個欄位、沒有筆記類型與情境。"""
    state = mock.MagicMock(extra={
        "flow": "abc123", "note_id": "7", "field_name": "References", "index": "0", "text": "はじめまして",
        "language": "JA", "voices": json.dumps([["fake:maki", "弦巻マキ", False]]),
    })
    flow = tts_bot._TTSFlow.from_state(state)
    assert flow.voices == (("fake:maki", "弦巻マキ", False, False),)
    assert flow.source.note_type == "" and dict(flow.source.context) == {} and not flow.style_on


def test_a_second_tap_while_generating_with_a_style_does_nothing(vp, monkeypatch):
    answer_with(monkeypatch, ONE_ANSWER)
    flow, maki = styled_flow()
    flow.press(f"v:{maki}")
    second = flow.callback(f"plain:{maki}")
    real_synthesize = tts_service.synthesize

    async def synthesize(source, voice_id, **kwargs):
        await tts_bot.handle_plain(second, flow.manager)
        return await real_synthesize(source, voice_id, **kwargs)

    monkeypatch.setattr(tts_service, "synthesize", synthesize)
    flow.press("go")
    second.answer.assert_awaited_once_with(tts_bot.TTS_BUSY_ALERT)
    assert vp.count("/v1/voicepeak/jobs") + vp.count("/v1/audio/speech") == 1
