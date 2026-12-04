"""Telegram menu of one audio clip on a card (long-pressing its avatar on the card face; ``aud`` links).

卡片上一段語音的 TG 選單（在卡面長按它的頭像；``aud`` 連結）。

``/start aud-{field}-{index}-{Card_ID}`` shows which clip it is (the field, the speaker, the answer it belongs to) with
"🗑️ 刪除這段語音" and "✖️ 關閉". The menu sends no audio of its own: Telegram plays the audio messages of a chat one
after another, which is exactly what the clean-up of the previews avoids.

The button carries the clip's place and a fingerprint of it (``aud:del:{note}:{field}:{index}:{clip}:{fingerprint}``,
within Telegram's 64 bytes); deleting reads the card again and deletes only when the clip there still has that
fingerprint, with the clip itself as ``expected``, so a card changed elsewhere never loses another clip.

``/start aud-{欄位}-{位置}-{Card_ID}`` 顯示是哪一段語音（欄位、說話者、屬於哪一筆回答），附「🗑️ 刪除這段語音」
「✖️ 關閉」。選單本身不傳音檔：Telegram 會把聊天室的音檔接著播，試聽的清理就是為了避免這件事。

按鈕帶語音的位置與指紋（``aud:del:{筆記}:{欄位}:{位置}:{語音}:{指紋}``，在 Telegram 的 64 位元組內）；刪除時重讀
卡片，那個位置上的語音指紋還一樣才刪，並以那段語音當 ``expected``，別處改過的卡片不會被刪錯一段。
"""

import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.bot.utils.callback_reply import answer_callback
from app.bot.utils.formatting import escape_tg
from app.bot.utils.texts import ANKI_UNREACHABLE, CARD_NOT_FOUND, error_detail, sync_suffix
from app.core.exceptions import (
    AnkiFieldCorruptedError,
    FluencyTidesError,
    HandlerOperationUnsupportedError,
    InvalidNoteFieldsError,
    JsonItemChangedError,
    JsonListEmptyError,
)
from app.infrastructure.anki.client import AnkiClient, AnkiConnectError
from app.infrastructure.anki.search import field_term
from app.schemas.tg.deep_link import AudioMenuAction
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
LINK_UNSUPPORTED = "❌ 這個語音連結不支援，請回 Anki 重新長按。"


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
        await callback.message.edit_text(f"❌ 寫回 Anki 失敗：{error_detail(error)}\n語音還在，可回 Anki 再長按一次。")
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
