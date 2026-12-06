"""Telegram menus of the audio clips on a card: the more button (⋯) of an avatar row, and one clip's menu.

卡片上語音的 TG 選單：頭像列的「⋯」（更多）按鈕，以及一段語音的選單。

The more button (``/start amenu-{field}-{index}-{Card_ID}``, the same field and index as the old "＋") opens the row's
menu: "📤 上傳語音" waits for a voice message or an audio file such as mp3 (the ``add_audio`` state, as "＋" did),
"🗑️ 刪除語音" lists the row's clips. Picking a clip opens that clip's menu, which asks once more ("🗑️ 刪除這段語音").
Old card faces still link one clip directly (``/start aud-{field}-{index}-{Card_ID}``, from long-pressing an avatar).
The menus send no audio of their own: Telegram plays the audio messages of a chat one after another, which is exactly
what the clean-up of the previews avoids.

The buttons carry the clip's place and a fingerprint of it (``aud:del:{note}:{field}:{index}:{clip}:{fingerprint}``,
within Telegram's 64 bytes); deleting reads the card again and deletes only when the clip there still has that
fingerprint, with the clip itself as ``expected``, so a card changed elsewhere never loses another clip.

「⋯」（``/start amenu-{欄位}-{位置}-{Card_ID}``，欄位與位置和舊的「＋」相同）開這一列的選單：「📤 上傳語音」等使用者傳
語音訊息或 mp3 等音檔（``add_audio`` 狀態，和「＋」相同），「🗑️ 刪除語音」列出這一列的語音；選一段後開那段語音的選單，
再確認一次（「🗑️ 刪除這段語音」）。舊卡面仍可直接連到一段語音（``/start aud-{欄位}-{位置}-{Card_ID}``，長按頭像）。
選單本身不傳音檔：Telegram 會把聊天室的音檔接著播，試聽的清理就是為了避免這件事。

按鈕帶語音的位置與指紋（``aud:del:{筆記}:{欄位}:{位置}:{語音}:{指紋}``，在 Telegram 的 64 位元組內）；刪除時重讀
卡片，那個位置上的語音指紋還一樣才刪，並以那段語音當 ``expected``，別處改過的卡片不會被刪錯一段。
"""

import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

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
from app.core.exceptions import (
    AnkiFieldCorruptedError,
    FluencyTidesError,
    HandlerOperationUnsupportedError,
    InvalidNoteFieldsError,
    JsonItemChangedError,
    JsonListEmptyError,
)
from app.infrastructure.anki.client import AnkiClient, AnkiConnectError
from app.infrastructure.anki.json_modifier import AnkiJsonFieldManager
from app.infrastructure.anki.search import field_term
from app.schemas.tg.deep_link import AudioManageAction, AudioMenuAction
from app.services.note_service import NoteService
from app.schemas.anki import AnkiNoteInfo
from app.services.task_handlers.shared.audio_actions import (
    DELETE_AUDIO,
    audio_field_title,
    audio_fingerprint,
    in_references,
    locate_audio,
)

logger = logging.getLogger(__name__)

router = Router(name="audio_menu_router")

#: The reply when the clip is no longer where the card showed it.
#: 語音已經不在卡片顯示的位置時的回覆。
AUDIO_GONE = "❌ 這段語音已經不在了（卡片畫面可能還沒更新），請在 Anki 同步後再看。"

#: The reply when the link does not fit this card.
#: 連結不適用這張卡片時的回覆。
LINK_UNSUPPORTED = "❌ 這個語音連結不支援，請回 Anki 重新點頭像列最右邊的「⋯」。"


def _place(field_name: str, index: str) -> tuple[int, int | None] | None:
    """Read the link's position: ``k`` for an audio list, ``{answer}_{clip}`` for a reference field.

    讀連結上的位置：音檔清單是 ``k``，參考回答的欄位是 ``{回答}_{語音}``。

    Returns:
        (index, audio index), or ``None`` when the position does not fit the field
        （位置、語音位置）；位置和欄位對不上時為 ``None``
    """
    first, sep, second = index.partition("_")
    if not (first.isascii() and first.isdigit()):
        return None
    if in_references(field_name):
        if not (sep and second.isascii() and second.isdigit()):
            return None
        return int(first), int(second)
    return (int(first), None) if not sep else None


def _field_value(note: AnkiNoteInfo, field_name: str) -> str:
    """Return a field's raw value, blank when the note has no such field.

    回傳欄位的原始值；筆記沒有這個欄位時是空字串。
    """
    return str(note.fields.get(field_name, {}).get("value", ""))


def _describe(field_name: str, items: list[object], index: int, audio_index: int | None, clip: dict) -> str:
    """Return the text that tells the person which clip the menu is about.

    回傳讓使用者知道選單是哪一段語音的文字。
    """
    lines = [f"🔊 <b>{escape_tg(audio_field_title(field_name))}的語音</b>", f"說話者：{escape_tg(str(clip.get('speaker') or '（未填）'), 50)}"]
    if audio_index is not None:
        reference = items[index]
        content = reference.get("content", "") if isinstance(reference, dict) else ""
        lines.append(f"回答 {index + 1}：{escape_tg(str(content), 80)}")
    else:
        lines.append(f"第 {index + 1} 段")
    return "\n".join(lines)


def _menu(note_id: int, field_name: str, index: int, audio_index: int | None, clip: object) -> InlineKeyboardMarkup:
    """Build the menu's buttons.

    組選單的按鈕。
    """
    place = f"{note_id}:{field_name}:{index}:{'' if audio_index is None else audio_index}:{audio_fingerprint(clip)}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🗑️ 刪除這段語音", callback_data=f"aud:del:{place}")],
            [InlineKeyboardButton(text="✖️ 關閉", callback_data="aud:x")],
        ]
    )


async def start_audio_menu(
    message: Message, anki_client: AnkiClient, note_service: NoteService, action: AudioMenuAction
) -> None:
    """Show the menu of the clip the link points at.

    顯示連結指的那段語音的選單。

    Args:
        message: the ``/start`` message
            ``/start`` 訊息
        anki_client: the AnkiConnect client
            AnkiConnect 客戶端
        note_service: the note service; checks that the card allows deleting from the field
            筆記服務；檢查這張卡片能不能刪這一欄的語音
        action: the parsed link
            解析好的連結
    """
    field_name = action.field_name
    place = _place(field_name, action.index)
    if place is None:
        await message.answer(LINK_UNSUPPORTED)
        return
    index, audio_index = place
    try:
        await anki_client.sync(raise_errors=False)
        note_ids = await anki_client.find_notes(field_term("Card_ID", action.card_id))
        notes = await anki_client.get_notes_info(notes=note_ids[:1]) if note_ids else []
    except AnkiConnectError as error:
        logger.error("語音選單：查詢 Anki 卡片失敗：%s", error)
        await message.answer(ANKI_UNREACHABLE)
        return
    if not notes:
        await message.answer(CARD_NOT_FOUND)
        return
    note = notes[0]
    try:
        note_service.check_action(
            note.modelName, DELETE_AUDIO, {"field_name": field_name, "index": index, "audio_index": audio_index}
        )
    except (HandlerOperationUnsupportedError, InvalidNoteFieldsError) as error:
        logger.info("語音連結被拒（%s, %s, %s）：%s", note.modelName, field_name, action.index, error)
        await message.answer(LINK_UNSUPPORTED)
        return
    raw = _field_value(note, field_name)
    try:
        items, holder, position = locate_audio(raw, field_name, index, audio_index)
    except (JsonItemChangedError, JsonListEmptyError):
        await message.answer(AUDIO_GONE)
        return
    except AnkiFieldCorruptedError as error:
        await message.answer(f"❌ {escape_tg(audio_field_title(field_name))}的資料無法解析：{error_detail(error)}")
        return
    clip = holder[position]
    await message.answer(
        _describe(field_name, items, index, audio_index, clip),  # type: ignore[arg-type]
        reply_markup=_menu(note.noteId, field_name, index, audio_index, clip),
    )


#: The close button shared by the menus.
#: 選單共用的關閉按鈕。
_CLOSE = InlineKeyboardButton(text="✖️ 關閉", callback_data="aud:x")


def begin_add_audio(
    user_state_manager: UserStateManager, chat_id: int, card_id: str, field_name: str, index: str
) -> str:
    """Wait for the audio to add to a card, and return the text that asks for it.

    開始等使用者傳要加到卡片上的語音，並回傳請對方傳檔的文字。

    The next voice message or audio file of the chat is stored and the avatar choice follows (``voice.py``).

    聊天室的下一則語音訊息或音檔會被存起來，接著選頭像（``voice.py``）。

    Args:
        user_state_manager: the user state manager
            使用者狀態管理器
        chat_id: the chat
            聊天室
        card_id: the card's Card_ID
            卡片的 Card_ID
        field_name: the audio field
            音檔欄位
        index: the position on the card's link (``none``, an answer's index or a language code)
            卡面連結上的位置（``none``、回答的位置或語言代碼）

    Returns:
        the text that asks for the audio
        請對方傳檔的文字
    """
    user_state_manager.set_state(
        chat_id, UserState(action="add_audio", card_id=card_id, extra={"field_name": field_name, "index": index})
    )
    return (
        f"📤 <b>上傳到{field_label(field_name)}</b>\n"
        f"請傳一則語音訊息，或 mp3、m4a 等音檔（{state_minutes()} 分鐘內有效）。"
    )


def _row_clips(raw: str, field_name: str, index: int | None) -> tuple[list[object], list[object]]:
    """Read the clips of an avatar row: the parsed field and the row's clips.

    讀一列頭像的語音：解析好的欄位，以及這一列的語音。

    Args:
        raw: the field's raw value
            欄位的原始值
        field_name: the audio field
            音檔欄位
        index: the answer's position for a reference field; ``None`` for an audio list
            參考回答的欄位是回答的位置；音檔清單是 ``None``

    Returns:
        (items, clips); for a reference field the clips are the answer's ``audios``
        （欄位內容、語音）；參考回答的欄位是那筆回答的 ``audios``

    Raises:
        AnkiFieldCorruptedError: if the field cannot be parsed
            若欄位無法解析
        JsonItemChangedError: if the answer is no longer there
            若那筆回答已經不在
    """
    items = AnkiJsonFieldManager.parse_field_string(raw)
    if index is None:
        return items, items
    if index >= len(items) or not isinstance(items[index], dict):
        raise JsonItemChangedError(f"{field_name} 第 {index + 1} 筆回答不在了")
    audios = items[index].get("audios")
    return items, audios if isinstance(audios, list) else []


def _row_index(field_name: str, index: str) -> tuple[bool, int | None]:
    """Read the more link's position: an answer's index for a reference field, ``none`` for an audio list.

    讀「⋯」連結上的位置：參考回答的欄位是回答的位置，音檔清單是 ``none``。

    Returns:
        (whether it fits the field, the answer's index or ``None``)
        （是否和欄位對得上、回答的位置或 ``None``）
    """
    if in_references(field_name):
        return (True, int(index)) if index.isascii() and index.isdigit() else (False, None)
    return index == "none", None


def _row_title(field_name: str, items: list[object], index: int | None) -> str:
    """Return the heading of a row's menu: the field, and the answer for a reference field.

    回傳一列頭像選單的標題：欄位，參考回答的欄位再加上那筆回答。
    """
    lines = [f"⋯ <b>{escape_tg(audio_field_title(field_name))}的語音</b>"]
    if index is not None:
        reference = items[index]
        content = reference.get("content", "") if isinstance(reference, dict) else ""
        lines.append(f"回答 {index + 1}：{escape_tg(str(content), 80)}")
    return "\n".join(lines)


async def start_audio_manage(
    message: Message, anki_client: AnkiClient, note_service: NoteService, action: AudioManageAction
) -> None:
    """Show the more menu of an avatar row: upload, and delete when the row has clips.

    顯示一列頭像的「⋯」選單：上傳；這一列有語音時再加上刪除。

    Args:
        message: the ``/start`` message
            ``/start`` 訊息
        anki_client: the AnkiConnect client
            AnkiConnect 客戶端
        note_service: the note service; checks that the card has this audio field
            筆記服務；檢查這張卡片有這個音檔欄位
        action: the parsed link
            解析好的連結
    """
    field_name = action.field_name
    fits, index = _row_index(field_name, action.index)
    if not fits:
        await message.answer(LINK_UNSUPPORTED)
        return
    try:
        await anki_client.sync(raise_errors=False)
        note_ids = await anki_client.find_notes(field_term("Card_ID", action.card_id))
        notes = await anki_client.get_notes_info(notes=note_ids[:1]) if note_ids else []
    except AnkiConnectError as error:
        logger.error("「⋯」選單：查詢 Anki 卡片失敗：%s", error)
        await message.answer(ANKI_UNREACHABLE)
        return
    if not notes:
        await message.answer(CARD_NOT_FOUND)
        return
    note = notes[0]
    try:
        note_service.check_action(
            note.modelName,
            DELETE_AUDIO,
            {"field_name": field_name, "index": index or 0, "audio_index": 0 if index is not None else None},
        )
    except (HandlerOperationUnsupportedError, InvalidNoteFieldsError) as error:
        logger.info("「⋯」連結被拒（%s, %s, %s）：%s", note.modelName, field_name, action.index, error)
        await message.answer(LINK_UNSUPPORTED)
        return
    try:
        items, clips = _row_clips(_field_value(note, field_name), field_name, index)
    except JsonItemChangedError:
        await message.answer(AUDIO_GONE)
        return
    except AnkiFieldCorruptedError as error:
        await message.answer(f"❌ {escape_tg(audio_field_title(field_name))}的資料無法解析：{error_detail(error)}")
        return
    row = f"{note.noteId}:{field_name}:{action.index}"
    buttons = [[InlineKeyboardButton(text="📤 上傳語音（語音訊息或 mp3）", callback_data=f"aum:up:{row}")]]
    if clips:
        buttons.append([InlineKeyboardButton(text=f"🗑️ 刪除語音（{len(clips)} 段）", callback_data=f"aum:del:{row}")])
    buttons.append([_CLOSE])
    count = f"目前有 {len(clips)} 段語音。" if clips else "目前還沒有語音。"
    await message.answer(
        f"{_row_title(field_name, items, index)}\n{count}", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)
    )


@router.callback_query(F.data.regexp(r"^aum:up:\d+:[A-Za-z_]+:\w+$"))
async def handle_upload(callback: CallbackQuery, anki_client: AnkiClient, user_state_manager: UserStateManager) -> None:
    """Start waiting for the audio to add to the row ("📤 上傳語音").

    開始等使用者傳要加到這一列的語音（「📤 上傳語音」）。

    Args:
        callback: the upload button
            上傳按鈕
        anki_client: the AnkiConnect client; reads the card's Card_ID
            AnkiConnect 客戶端；讀卡片的 Card_ID
        user_state_manager: the user state manager
            使用者狀態管理器
    """
    _, _, note_text, field_name, index = (callback.data or "").split(":")
    await answer_callback(callback)
    try:
        notes = await anki_client.get_notes_info(notes=[int(note_text)])
    except AnkiConnectError as error:
        logger.error("「⋯」選單：讀卡片失敗（note %s）：%s", note_text, error)
        await callback.message.edit_text(ANKI_UNREACHABLE)
        return
    card_id = _field_value(notes[0], "Card_ID").strip() if notes else ""
    if not card_id:
        await callback.message.edit_text(CARD_NOT_FOUND)
        return
    await callback.message.edit_text(
        begin_add_audio(user_state_manager, callback.message.chat.id, card_id, field_name, index)
    )


@router.callback_query(F.data.regexp(r"^aum:del:\d+:[A-Za-z_]+:\w+$"))
async def handle_delete_list(callback: CallbackQuery, anki_client: AnkiClient) -> None:
    """List the row's clips to pick the one to delete ("🗑️ 刪除語音").

    列出這一列的語音，選要刪除的那段（「🗑️ 刪除語音」）。

    Args:
        callback: the delete button of the more menu
            「⋯」選單的刪除按鈕
        anki_client: the AnkiConnect client
            AnkiConnect 客戶端
    """
    _, _, note_text, field_name, index_text = (callback.data or "").split(":")
    note_id = int(note_text)
    await answer_callback(callback)
    fits, index = _row_index(field_name, index_text)
    try:
        if not fits:
            raise JsonItemChangedError("連結的位置和欄位對不上")
        notes = await anki_client.get_notes_info(notes=[note_id])
        raw = _field_value(notes[0], field_name) if notes else ""
        items, clips = _row_clips(raw, field_name, index)
    except AnkiConnectError as error:
        logger.error("「⋯」選單：讀卡片失敗（note %d）：%s", note_id, error)
        await callback.message.edit_text(ANKI_UNREACHABLE)
        return
    except JsonItemChangedError:
        await callback.message.edit_text(AUDIO_GONE)
        return
    except AnkiFieldCorruptedError as error:
        await callback.message.edit_text(
            f"❌ {escape_tg(audio_field_title(field_name))}的資料無法解析：{error_detail(error)}"
        )
        return
    if not clips:
        await callback.message.edit_text(f"{_row_title(field_name, items, index)}\n已經沒有語音了。")
        return
    buttons = []
    for number, clip in enumerate(clips):
        # 參考回答的欄位：位置是回答、語音是第幾段；音檔清單：位置就是第幾段
        place = f"{index}:{number}" if index is not None else f"{number}:"
        speaker = str(clip.get("speaker") or "（未填）") if isinstance(clip, dict) else "（未填）"
        buttons.append([InlineKeyboardButton(
            text=f"🗑️ {number + 1}. {speaker[:30]}",
            callback_data=f"aud:pick:{note_id}:{field_name}:{place}:{audio_fingerprint(clip)}",
        )])
    buttons.append([_CLOSE])
    await callback.message.edit_text(
        f"{_row_title(field_name, items, index)}\n要刪除哪一段語音？",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


@router.callback_query(F.data.regexp(r"^aud:pick:\d+:[A-Za-z_]+:\d+:\d*:[0-9a-f]{8}$"))
async def handle_pick(callback: CallbackQuery, anki_client: AnkiClient) -> None:
    """Open the menu of the clip picked from the list, which asks once more before deleting.

    打開從清單選的那段語音的選單；刪除前會再確認一次。

    Args:
        callback: the clip's button in the list
            清單裡那段語音的按鈕
        anki_client: the AnkiConnect client
            AnkiConnect 客戶端
    """
    _, _, note_text, field_name, index_text, audio_text, fingerprint = (callback.data or "").split(":")
    note_id, index = int(note_text), int(index_text)
    audio_index = int(audio_text) if audio_text else None
    await answer_callback(callback)
    try:
        notes = await anki_client.get_notes_info(notes=[note_id])
        raw = _field_value(notes[0], field_name) if notes else ""
        items, holder, position = locate_audio(raw, field_name, index, audio_index)
        clip = holder[position]
        if audio_fingerprint(clip) != fingerprint:
            raise JsonItemChangedError("指紋不同")
    except AnkiConnectError as error:
        logger.error("「⋯」選單：讀卡片失敗（note %d）：%s", note_id, error)
        await callback.message.edit_text(ANKI_UNREACHABLE)
        return
    except (JsonItemChangedError, JsonListEmptyError):
        await callback.message.edit_text(AUDIO_GONE)
        return
    except AnkiFieldCorruptedError as error:
        await callback.message.edit_text(
            f"❌ {escape_tg(audio_field_title(field_name))}的資料無法解析：{error_detail(error)}"
        )
        return
    await callback.message.edit_text(
        _describe(field_name, items, index, audio_index, clip),  # type: ignore[arg-type]
        reply_markup=_menu(note_id, field_name, index, audio_index, clip),
    )


@router.callback_query(F.data == "aud:x")
async def handle_close(callback: CallbackQuery) -> None:
    """Close the menu (delete it; a message that cannot be deleted any more just loses its buttons).

    關閉選單（刪掉它；已經不能刪的訊息就只拿掉按鈕）。
    """
    await answer_callback(callback)
    try:
        await callback.message.delete()
    except TelegramAPIError:
        await _remove_buttons(callback)


@router.callback_query(F.data.regexp(r"^aud:del:\d+:[A-Za-z_]+:\d+:\d*:[0-9a-f]{8}$"))
async def handle_delete(callback: CallbackQuery, anki_client: AnkiClient, note_service: NoteService) -> None:
    """Delete the clip, provided the card still has it where the menu saw it.

    刪掉那段語音，前提是卡片上那個位置還是選單看到的那段。

    Args:
        callback: the delete button
            刪除按鈕
        anki_client: the AnkiConnect client
            AnkiConnect 客戶端
        note_service: the note service; the deletion and the sync go through it
            筆記服務；刪除與同步經過它
    """
    _, _, note_text, field_name, index_text, audio_text, fingerprint = (callback.data or "").split(":")
    note_id, index = int(note_text), int(index_text)
    audio_index = int(audio_text) if audio_text else None
    # Remove the buttons first, so a double tap cannot delete the next clip.
    # 先拿掉按鈕，連點也不會刪到下一段。
    await answer_callback(callback)
    await _remove_buttons(callback)
    title = escape_tg(audio_field_title(field_name))
    try:
        notes = await anki_client.get_notes_info(notes=[note_id])
        raw = _field_value(notes[0], field_name) if notes else ""
        items, holder, position = locate_audio(raw, field_name, index, audio_index)
        clip = holder[position]
        if audio_fingerprint(clip) != fingerprint:
            raise JsonItemChangedError("指紋不同")
        params = {"field_name": field_name, "index": index, "audio_index": audio_index, "expected": clip}
        warning = await note_service.run_action(note_id, DELETE_AUDIO, params)
    except (JsonItemChangedError, JsonListEmptyError):
        await callback.message.edit_text(AUDIO_GONE)
        return
    except AnkiFieldCorruptedError as error:
        await callback.message.edit_text(f"❌ {title}的資料無法解析：{error_detail(error)}")
        return
    except (AnkiConnectError, FluencyTidesError) as error:
        logger.error("語音選單：刪除失敗（note %d，%s，%s，%s）：%s", note_id, field_name, index, audio_index, error)
        await callback.message.edit_text(f"❌ 寫回 Anki 失敗：{error_detail(error)}\n語音還在，可回 Anki 再點一次頭像列最右邊的「⋯」。")
        return
    left = len(holder) - 1
    speaker = escape_tg(str(clip.get("speaker") or "（未填）"), 50)  # type: ignore[union-attr]
    await callback.message.edit_text(f"✅ 已刪除{title}的語音（{speaker}），這裡還有 {left} 段。{sync_suffix(warning)}")


async def _remove_buttons(callback: CallbackQuery) -> None:
    """Remove the buttons of the pressed message; a message that cannot be edited any more is left alone.

    拿掉被按的那則訊息的按鈕；已經不能編輯的訊息就不管它。
    """
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except TelegramAPIError as error:
        logger.debug("語音選單：拿掉按鈕失敗（%s）", error)
