"""Telegram flow of the card face's "AI 語音" button (``ttsaudio`` links).

卡面「AI 語音」按鈕（``ttsaudio`` 連結）的 TG 流程。

Steps (plan ``tts_voicepeak_FEAT_2026-12-02.md`` §4.7):

1. ``/start ttsaudio-…`` (:func:`start_tts`): find the card, show the text and one button per voice (default first).
2. A voice button: "⏳ 生成語音中…", synthesize into the upload staging area, send the mp3 to listen to, with
   "存進卡片" / "換角色" / "取消".
3. "存進卡片": the staged file is stored in Anki around the shared ``add_audio`` action (``committed_media``: undone
   if the action fails), the speaker is the voice's name and the avatar the voice's built-in avatar if there is one.

The user state moves through ``tts_pick_voice`` → ``tts_generating`` → ``tts_preview`` → ``tts_saving``; a button
pressed in the wrong state is answered with a short alert and does nothing, so double taps never start a second
synthesis or a second write.

步驟（計畫書 ``tts_voicepeak_FEAT_2026-12-02.md`` §4.7）：

1. ``/start ttsaudio-…``（``start_tts``）：找到卡片，顯示要念的文字與每個角色一個按鈕（預設角色排第一）。
2. 按角色：「⏳ 生成語音中…」，合成到上傳暫存區，傳 mp3 試聽，附「存進卡片」「換角色」「取消」。
3. 「存進卡片」：暫存檔包著共用的 ``add_audio`` 動作存進 Anki（``committed_media``：動作失敗就撤回），說話者是角色名，
   有內建頭像就帶上。

使用者狀態依序是 ``tts_pick_voice`` → ``tts_generating`` → ``tts_preview`` → ``tts_saving``；在不對的狀態按按鈕只會
跳出簡短提示、什麼都不做，所以連點不會多合成一次或多寫一次。
"""

import json
import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.bot.state import UserState, UserStateManager
from app.bot.utils.callback_reply import answer_callback
from app.bot.utils.formatting import escape_tg
from app.bot.utils.texts import (
    ANKI_UNREACHABLE,
    CARD_NOT_FOUND,
    error_detail,
    field_label,
    state_minutes,
    sync_suffix,
)
from app.core.exceptions import FluencyTidesError
from app.infrastructure.anki.client import AnkiClient, AnkiConnectError
from app.infrastructure.anki.search import field_term
from app.schemas.tg.deep_link import TTSAudioAction
from app.services import tts_service
from app.services.media_commit import committed_media
from app.services.media_staging import media_staging
from app.services.note_service import NoteService
from app.services.task_handlers.registry import handler_registry
from app.services.task_handlers.shared.tts_source import TTSSource

logger = logging.getLogger(__name__)

router = Router(name="tts_router")

PICK, GENERATING, PREVIEW, SAVING = "tts_pick_voice", "tts_generating", "tts_preview", "tts_saving"
_TTS_STATES = (PICK, GENERATING, PREVIEW, SAVING)

#: The longest text shown above the voice buttons (the whole text is still read).
#: 角色按鈕上方最多顯示幾個字（念的仍是全文）。
_SHOWN_TEXT_CHARS = 300

TTS_EXPIRED_ALERT = "⌛ 已過期，請回 Anki 重新點「AI 語音」。"
TTS_BUSY_ALERT = "⏳ 正在處理，請稍候。"
TTS_RETRY = "請回 Anki 重新點「AI 語音」。"


def _voice_keyboard(voices: list[dict[str, str]], default: str) -> InlineKeyboardMarkup:
    """Build one button per voice (the default marked ⭐) and a cancel button.

    每個角色一個按鈕（預設角色標 ⭐），加一個取消按鈕。
    """
    rows = [
        [InlineKeyboardButton(text=("⭐ " if voice["id"] == default else "") + voice["name"], callback_data=f"tts_v:{i}")]
        for i, voice in enumerate(voices)
    ]
    rows.append([InlineKeyboardButton(text="✖️ 取消", callback_data="tts_cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _preview_keyboard() -> InlineKeyboardMarkup:
    """Build the buttons under the clip to listen to.

    試聽音檔下面的按鈕。
    """
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💾 存進卡片", callback_data="tts_save")],
        [
            InlineKeyboardButton(text="🔄 換角色重新生成", callback_data="tts_pick"),
            InlineKeyboardButton(text="✖️ 取消", callback_data="tts_cancel"),
        ],
    ])


def _failure_keyboard(voice_index: str) -> InlineKeyboardMarkup:
    """Build the buttons after a failed synthesis: try again, another voice, or cancel.

    合成失敗後的按鈕：重試、換角色或取消。
    """
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔁 重試", callback_data=f"tts_v:{voice_index}")],
        [
            InlineKeyboardButton(text="🔄 換角色", callback_data="tts_pick"),
            InlineKeyboardButton(text="✖️ 取消", callback_data="tts_cancel"),
        ],
    ])


def _pick_text(state: UserState) -> str:
    """Return the message above the voice buttons: where the clip goes and the text it reads.

    回傳角色按鈕上方的訊息：音檔要放哪裡、要念的文字。
    """
    text = state.extra["text"]
    shown = text if len(text) <= _SHOWN_TEXT_CHARS else text[:_SHOWN_TEXT_CHARS] + "…"
    return (
        f"🔊 <b>AI 語音：{field_label(state.extra['field_name'])}</b>\n"
        f"<blockquote>{escape_tg(shown, _SHOWN_TEXT_CHARS + 1)}</blockquote>\n"
        f"選一個角色（{state_minutes()} 分鐘內有效）："
    )


def _voices(state: UserState) -> list[dict[str, str]]:
    """Return the voices stored in the state.

    回傳存在狀態裡的角色。
    """
    return json.loads(state.extra["voices"])


def _discard_staged(state: UserState) -> None:
    """Delete the clip waiting in the staging area, if any.

    刪掉在暫存區等著的音檔（如果有）。
    """
    filename = state.extra.pop("filename", "")
    if filename:
        media_staging.discard(filename)


async def start_tts(
    message: Message,
    anki_client: AnkiClient,
    user_state_manager: UserStateManager,
    action: TTSAudioAction,
) -> None:
    """Handle ``/start ttsaudio-…``: show what will be read and the voices to choose from.

    處理 ``/start ttsaudio-…``：顯示要念的文字與可選的角色。

    Every failure is answered with its reason and leaves no state behind.

    所有失敗都回覆原因，不留下狀態。

    Args:
        message: the ``/start`` message
            ``/start`` 訊息
        anki_client: the AnkiConnect client
            AnkiConnect 客戶端
        user_state_manager: the user state manager
            使用者狀態管理器
        action: the parsed link
            解析好的連結
    """
    chat_id = message.chat.id
    try:
        note_ids = await anki_client.find_notes(field_term("Card_ID", action.card_id))
        notes = await anki_client.get_notes_info(notes=note_ids[:1]) if note_ids else []
    except AnkiConnectError as error:
        logger.error("AI 語音：讀取卡片 %s 失敗：%s", action.card_id, error)
        await message.answer(ANKI_UNREACHABLE)
        return
    if not notes:
        await message.answer(CARD_NOT_FOUND)
        return
    note = notes[0]
    handler = handler_registry.handler_for_note_type(note.modelName)
    if handler is None:
        await message.answer(f"❌ 後端不認得這種卡片（筆記類型 {escape_tg(note.modelName)}），無法生成 AI 語音。")
        return
    status = await message.answer("⏳ 讀取卡片中…")
    try:
        source = tts_service.source_for(handler, action.field_name, action.index, note.fields)
        choice = await tts_service.voice_choice(source)
    except FluencyTidesError as error:
        await status.edit_text(f"❌ {escape_tg(error.message)}")
        return
    voices = [{"id": voice.full_id, "name": voice.name} for voice in choice.voices]
    state = UserState(
        action=PICK,
        card_id=action.card_id,
        extra={
            "note_id": str(note.noteId),
            "field_name": action.field_name,
            "index": action.index,
            "text": source.text,
            "language": source.language or "",
            "voices": json.dumps(voices, ensure_ascii=False),
            "default": choice.default_voice,
        },
    )
    user_state_manager.set_state(chat_id, state)
    await status.edit_text(_pick_text(state), reply_markup=_voice_keyboard(voices, choice.default_voice))


def _current(callback: CallbackQuery, user_state_manager: UserStateManager) -> UserState | None:
    """Return the user's TTS state, or ``None`` when the flow has expired or another flow took over.

    回傳使用者的 TTS 狀態；流程過期或換成別的流程時為 ``None``。
    """
    state = user_state_manager.get_state(callback.message.chat.id)
    return state if state is not None and state.action in _TTS_STATES else None


@router.callback_query(F.data.startswith("tts_v:"))
async def handle_voice(callback: CallbackQuery, user_state_manager: UserStateManager) -> None:
    """Synthesize with the chosen voice and send the clip to listen to.

    用選的角色合成，傳音檔試聽。

    Args:
        callback: the voice button
            角色按鈕
        user_state_manager: the user state manager
            使用者狀態管理器
    """
    state = _current(callback, user_state_manager)
    if state is None:
        await answer_callback(callback, TTS_EXPIRED_ALERT, show_alert=True)
        return
    if state.action != PICK:
        await answer_callback(callback, TTS_BUSY_ALERT)
        return
    voice_index = callback.data.removeprefix("tts_v:")
    voices = _voices(state)
    if not voice_index.isdigit() or int(voice_index) >= len(voices):
        await answer_callback(callback, TTS_EXPIRED_ALERT, show_alert=True)
        return
    voice = voices[int(voice_index)]
    state.action = GENERATING
    await answer_callback(callback)
    name = escape_tg(voice["name"])
    await callback.message.edit_text(f"⏳ 生成語音中…（{name}）")

    async def on_retry(attempt: int, total: int) -> None:
        await callback.message.edit_text(f"⏳ 重試中（{attempt}/{total}）…（{name}）")

    source = TTSSource(text=state.extra["text"], language=state.extra["language"] or None)
    try:
        clip = await tts_service.synthesize(source, voice["id"], on_retry=on_retry)
        audio = media_staging.read(clip.filename)
        if audio is None:
            raise FileNotFoundError(clip.filename)
    except FluencyTidesError as error:
        state.action = PICK
        await callback.message.edit_text(f"❌ {escape_tg(error.message)}", reply_markup=_failure_keyboard(voice_index))
        return
    except OSError as error:
        logger.exception("AI 語音：暫存區讀寫失敗")
        state.action = PICK
        await callback.message.edit_text(
            f"❌ 暫存音檔失敗：{error_detail(error)}", reply_markup=_failure_keyboard(voice_index)
        )
        return
    state.extra.update({"filename": clip.filename, "speaker": clip.speaker, "avatar": clip.avatar})
    state.action = PREVIEW
    await callback.message.edit_text(f"✅ 生成好了（{name}），請試聽：")
    await callback.message.answer_audio(
        BufferedInputFile(audio, filename=f"{clip.speaker}.mp3"),
        title=state.extra["text"][:60],
        performer=clip.speaker,
        caption=f"要存進{field_label(state.extra['field_name'])}嗎？",
        reply_markup=_preview_keyboard(),
    )


@router.callback_query(F.data == "tts_save")
async def handle_save(
    callback: CallbackQuery,
    user_state_manager: UserStateManager,
    anki_client: AnkiClient,
    note_service: NoteService,
) -> None:
    """Store the clip in Anki and add it to the card with ``add_audio``.

    把音檔存進 Anki，用 ``add_audio`` 加到卡片上。

    Args:
        callback: the save button
            存檔按鈕
        user_state_manager: the user state manager
            使用者狀態管理器
        anki_client: the AnkiConnect client
            AnkiConnect 客戶端
        note_service: the note service; the write and the sync go through it
            筆記服務；寫入與同步經過它
    """
    state = _current(callback, user_state_manager)
    if state is None:
        await answer_callback(callback, TTS_EXPIRED_ALERT, show_alert=True)
        return
    if state.action != PREVIEW:
        await answer_callback(callback, TTS_BUSY_ALERT)
        return
    state.action = SAVING
    await answer_callback(callback)
    await _remove_buttons(callback)
    chat_id = callback.message.chat.id
    status = await callback.message.answer("⏳ 寫入 Anki 中…")
    field_name, filename = state.extra["field_name"], state.extra["filename"]
    params = {
        "field_name": field_name,
        "index": state.extra["index"],
        "audio": filename,
        "speaker": state.extra["speaker"],
        "avatar": state.extra["avatar"],
    }
    try:
        async with committed_media(anki_client, media_staging, [filename]):
            warning = await note_service.run_action(int(state.extra["note_id"]), "add_audio", params)
    except (AnkiConnectError, FluencyTidesError, OSError) as error:
        logger.error("AI 語音：寫回 Anki 失敗（card %s，欄位 %s）：%s", state.card_id, field_name, error)
        user_state_manager.clear_state(chat_id)
        media_staging.discard(filename)
        await status.edit_text(f"❌ 寫回 Anki 失敗：{error_detail(error)}\n{TTS_RETRY}")
        return
    user_state_manager.clear_state(chat_id)
    await status.edit_text(
        f"✅ 已加入{field_label(field_name)}（說話者：{escape_tg(state.extra['speaker'], 50)}）{sync_suffix(warning)}"
    )


@router.callback_query(F.data == "tts_pick")
async def handle_pick_again(callback: CallbackQuery, user_state_manager: UserStateManager) -> None:
    """Drop the clip and show the voice buttons again.

    丟掉音檔，重新顯示角色按鈕。

    Args:
        callback: the "換角色" button
            「換角色」按鈕
        user_state_manager: the user state manager
            使用者狀態管理器
    """
    state = _current(callback, user_state_manager)
    if state is None:
        await answer_callback(callback, TTS_EXPIRED_ALERT, show_alert=True)
        return
    if state.action not in (PICK, PREVIEW):
        await answer_callback(callback, TTS_BUSY_ALERT)
        return
    _discard_staged(state)
    state.action = PICK
    await answer_callback(callback)
    await _remove_buttons(callback)
    await callback.message.answer(_pick_text(state), reply_markup=_voice_keyboard(_voices(state), state.extra["default"]))


@router.callback_query(F.data == "tts_cancel")
async def handle_cancel(callback: CallbackQuery, user_state_manager: UserStateManager) -> None:
    """Drop the clip and end the flow.

    丟掉音檔，結束流程。

    Args:
        callback: the cancel button
            取消按鈕
        user_state_manager: the user state manager
            使用者狀態管理器
    """
    state = _current(callback, user_state_manager)
    if state is None:
        await answer_callback(callback, TTS_EXPIRED_ALERT, show_alert=True)
        return
    if state.action not in (PICK, PREVIEW):
        await answer_callback(callback, TTS_BUSY_ALERT)
        return
    _discard_staged(state)
    user_state_manager.clear_state(callback.message.chat.id)
    await answer_callback(callback, "已取消")
    await _remove_buttons(callback)
    await callback.message.answer("✖️ 已取消 AI 語音，卡片沒有變動。")


async def _remove_buttons(callback: CallbackQuery) -> None:
    """Remove the buttons of the pressed message; a message that cannot be edited any more is left alone.

    拿掉被按的那則訊息的按鈕；已經不能編輯的訊息就不管它。
    """
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest as error:
        logger.debug("AI 語音：拿掉按鈕失敗（%s）", error)
