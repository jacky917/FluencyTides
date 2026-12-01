"""Telegram flows of the person profile card (person-card plan §3.12, §3.13).

人脈卡的 Telegram 流程（人脈卡計畫書 §3.12、§3.13）。

- ``/p name``: find a person and reply with the must-see summary and action buttons.
- Summary buttons: log an interaction, follow-ups (mark done, delete), edit data (text fields), each list
  (add, delete; history fields can also be struck out and restored, which for positions are "leave job" and
  "restore current job"), photo, and full data.
- Deep links on the card face (actions in ``deep_link_parser.PERSON_VERBS``) are forwarded by ``/start`` in
  ``commands.py`` to :func:`handle_person_link`. ``psec`` is a section's "+": when the section has several
  fields, it first asks which one to add; ``pend`` is "strike out". Long-pressing a list entry (``pitm``) or a
  text field (``pfld``) first opens a menu: hide or show (affects only the card face), strike out (for
  positions, leave job), delete and edit (every entry's content and time can be edited, work-history plan
  §16); for text fields it is edit, hide or show (§5.4). Telegram's lists and "edit data" have the same hide
  toggle and editing, so there is no need to go back to the card and long-press.
- When "person card" is chosen in ``/newcard``, :func:`start_person_create` creates a new person.
- "AI insight and topics": the LLM analyzes the person from a counselor's perspective and suggests topics;
  names are masked before sending (:mod:`app.services.person_profile_topics`).
- "Record in a paragraph": a typed paragraph is organized by the LLM into interaction, follow-up and field
  proposals, which are written only after being checked (:mod:`app.services.person_profile_ingest`). Only text is
  accepted: voice is only for language practice (recording evaluation), so a voice message here gets a request to
  type instead.

- ``/p 名字``：找人，回覆「見面前必看」摘要與操作按鈕。
- 摘要的按鈕：記一筆互動、待追蹤（標成完成、刪除）、改資料（文字欄位）、各清單（新增、刪除；
  會變的欄位另可劃掉、取消劃掉，職位叫離職、恢復現職）、照片、全部資料。
- 卡面的深連結（動作見 ``deep_link_parser.PERSON_VERBS``）由 ``commands.py`` 的 ``/start`` 轉給
  :func:`handle_person_link`。``psec`` 是區塊的「+」：區塊有多個欄位時先問新增哪一項；``pend`` 是「劃掉」。
  長按清單的一筆（``pitm``）或文字欄位（``pfld``）先開選單：隱藏或顯示（只影響卡面）、劃掉（職位是離職）、
  刪除與修改（每一筆都能改內容與時間，工作經歷計畫書 §16）；文字欄位是修改、隱藏或顯示（§5.4）。TG 的清單與
  「改資料」也有同樣的隱藏開關與修改，不必回卡片長按。
- ``/newcard`` 選「人脈卡」時由 :func:`start_person_create` 建立新的人。
- 「AI 分析與話題」：LLM 以諮商師的角度分析這個人並推薦話題，名字遮起來送出（:mod:`app.services.person_profile_topics`）。
- 「用一段話記錄」：打一段文字，經 LLM 整理成互動、待追蹤與欄位建議，勾選後才寫入
  （:mod:`app.services.person_profile_ingest`）。只收文字：語音只用來練語言（錄音評分），這裡傳語音會請使用者改用打字。

All writes go through ``NoteService`` (named actions or ``update_fields``); the handler validates and syncs
after writing. Callback data starts with ``pp:``; a person is referred to by note ID (only card-face deep links
use ``Card_ID``).

寫入一律經 ``NoteService``（具名動作或 ``update_fields``），由 handler 驗證並在寫入後同步。
callback data 以 ``pp:`` 開頭；用筆記 ID 指人（卡面深連結才用 ``Card_ID``）。
"""

from __future__ import annotations

import base64
import logging
from datetime import date
from io import BytesIO
from typing import Any

from aiogram import F, Router, types
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from pydantic import ValidationError

from app.bot.utils import person_profile_view as view
from app.bot.utils.callback_reply import answer_callback, is_not_modified
from app.bot.utils.formatting import anki_field_to_tg_text, escape_tg
from app.bot.utils.texts import ANKI_UNREACHABLE, CARD_NOT_FOUND, error_detail, sync_suffix
from app.core import clock
from app.core.config import settings
from app.core.exceptions import (
    ActionContractError,
    FailureKind,
    AnkiFieldCorruptedError,
    FluencyTidesError,
    InvalidNoteFieldsError,
    JsonItemChangedError,
    LLMGenerationError,
    LLMQuotaError,
    LLMRefusalError,
    LLMServiceError,
    NoteNotFoundError,
)
from app.core.template_engine import TemplateEngineError
from app.infrastructure.anki.client import AnkiClient, AnkiConnectError
from app.infrastructure.anki.json_modifier import AnkiJsonFieldManager
from app.schemas.anki import AnkiStoreMediaParams
from app.schemas.person_profile import (
    HISTORY_PERIOD_KEYS,
    ITEM_EDIT_KEYS,
    ITEM_TIME_KEYS,
    LIST_SEGMENTS,
    PERSON_HISTORY_FIELDS,
    PERSON_NOTE_TYPE,
    PersonCreateParams,
    active_texts,
    append_field_html,
    hidden_text_fields,
    history_from_text,
    is_active,
    is_hidden,
    item_fingerprint,
    item_error_keys,
    item_model,
    item_segment,
    normalize_period,
    period_order_error,
    segment_indices,
)
from app.schemas.tg.deep_link import PersonLinkAction
from app.services import person_profile_ingest as ingest_service
from app.services import person_profile_topics as topics_service
from app.services.card_service import CardService
from app.services.note_service import NoteService, sync_warning
from app.services.task_handlers.base import SET_TOGGLE
from app.services.task_handlers.person_profile_handler import new_card_id, resolve_index

logger = logging.getLogger(__name__)

router = Router(name="person_profile")

HANDLER_NAME = "person_profile"
#: The deck that people created on Telegram go into.
#: TG 建立的人放在這個牌組。
PERSON_DECK = "人脈"


class PersonStates(StatesGroup):
    """FSM states of the person-card flows.

    人脈卡流程的狀態。
    """

    waiting_search = State()
    create_name = State()
    create_context = State()
    add_step = State()
    add_confirm = State()
    edit_value = State()
    edit_mode = State()
    waiting_photo = State()
    ingest_text = State()
    ingest_confirm = State()
    goal_closed = State()


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


CANCEL_ROW = [_button("取消", "pp:cancel")]


def _today() -> date:
    """Return today's date in the configured time zone (``APP_TIMEZONE``).

    回傳今天（``APP_TIMEZONE``）。
    """
    return clock.today()


# =============================================================================
# 讀取與顯示
# =============================================================================


async def _load(card_service: CardService, note_id: int) -> tuple[dict[str, str], dict[str, list[object]]] | None:
    """Load a person: plain fields and parsed lists; ``None`` when the note is not a person card.

    讀出一個人：一般欄位與解析好的清單；不是人脈卡時為 ``None``。

    The lists include the JSON lists and the history fields (:data:`PERSON_HISTORY_FIELDS`). A list whose
    format is broken (including old text not yet run through ``migrate_history_fields.py``) is treated as
    empty and a warning is logged; display code marks it with ``view.broken_lists``, and the handler refuses
    to write it (no overwrite).

    清單含 JSON 清單與會變的欄位（``PERSON_HISTORY_FIELDS``）。格式壞掉的清單（包括還沒跑
    ``migrate_history_fields.py`` 的舊文字）當成空的，記一筆 warning；顯示的地方以
    ``view.broken_lists`` 標出，寫入時 handler 會拒絕（不覆寫）。
    """
    loaded = await _load_with_tags(card_service, note_id)
    return loaded[:2] if loaded else None


async def _load_with_tags(
    card_service: CardService, note_id: int
) -> tuple[dict[str, str], dict[str, list[object]], list[str]] | None:
    """Load a person like :func:`_load`, also returning the note's tags (``person_profile_ingest.load_person``).

    同 ``_load``，另外帶回筆記的標籤（``person_profile_ingest.load_person``）。
    """
    return await ingest_service.load_person(card_service, note_id)


async def _ensure_ids(card_service: CardService, note_id: int, fields: dict[str, str]) -> None:
    """Backfill ``Card_ID`` and ``TG_Bot`` the first time a person created in the Anki app is found (R7).

    Anki app 建立的人沒有 ``Card_ID``、``TG_Bot``：第一次在 TG 找到時補上（R7）。

    ``fields`` is updated in place with the new values.

    ``fields`` 會就地更新為新的值。
    """
    changes: dict[str, str] = {}
    if not fields.get("Card_ID", "").strip():
        changes["Card_ID"] = new_card_id()
    if not fields.get("TG_Bot", "").strip() and settings.TG_BOT_USERNAME:
        changes["TG_Bot"] = settings.TG_BOT_USERNAME.lstrip("@")
    if changes:
        await card_service.update_note_fields(note_id, changes, model_name=PERSON_NOTE_TYPE)
        fields.update(changes)
        # 同步後手機上的卡面才有 Card_ID，TG 按鈕與長按選單才能用；同步失敗不擋摘要，下次寫入時會再同步
        warning = await sync_warning(card_service.anki_client)
        if warning:
            logger.warning("人脈卡補上 Card_ID 後同步失敗（note %s）: %s", note_id, warning)


def summary_keyboard(note_id: int) -> InlineKeyboardMarkup:
    """Return the action buttons shown under a summary.

    回傳摘要下方的操作按鈕。

    Args:
        note_id: the person's note ID
            人脈卡的筆記 ID

    Returns:
        the inline keyboard
        按鈕鍵盤
    """
    return InlineKeyboardMarkup(inline_keyboard=[
        [_button("用一段話記錄", f"pp:ing:{note_id}")],
        [_button("AI 分析與話題", f"pp:topic:{note_id}")],
        [_button("+ 記一筆互動", f"pp:add:{note_id}:I"), _button("待追蹤", f"pp:ls:{note_id}:F")],
        [_button("改資料", f"pp:edit:{note_id}"), _button("清單", f"pp:lists:{note_id}")],
        [_button("照片", f"pp:photo:{note_id}"), _button("全部資料", f"pp:full:{note_id}")],
    ])


async def send_summary(
    target: types.Message, card_service: CardService, note_id: int, *, prefix: str = "", edit: bool = False
) -> None:
    """Send a person's summary, or edit a message into it.

    送出（或改寫成）某人的摘要。

    Replies with the card-not-found text when the note is not a person card. Backfills ``Card_ID`` and
    ``TG_Bot`` when missing.

    不是人脈卡時回覆找不到卡片。缺 ``Card_ID``、``TG_Bot`` 時會補上。

    Args:
        target: the message to reply to; edited instead when ``edit`` is set
            回覆的訊息；``edit`` 時改寫它
        card_service: the card service
            卡片服務
        note_id: the person's note ID
            人脈卡的筆記 ID
        prefix: a line placed before the summary (for example 「✅ 已儲存」)
            放在摘要前面的一行（例如「✅ 已儲存」）
        edit: edit ``target`` instead of sending a new message
            改寫 ``target`` 而不是送新訊息
    """
    loaded = await _load(card_service, note_id)
    if loaded is None:
        await target.answer(CARD_NOT_FOUND)
        return
    fields, lists = loaded
    await _ensure_ids(card_service, note_id, fields)
    text = (prefix + "\n\n" if prefix else "") + view.summary_text(fields, lists, _today())
    if edit:
        await target.edit_text(view.truncate(text), reply_markup=summary_keyboard(note_id), parse_mode="HTML")
    else:
        await target.answer(view.truncate(text), reply_markup=summary_keyboard(note_id), parse_mode="HTML")


async def _reply_error(target: types.Message, error: Exception) -> None:
    """Reply with a service-layer or Anki error.

    把服務層或 Anki 的錯誤轉成回覆。
    """
    if isinstance(error, FluencyTidesError):
        await target.answer(f"❌ {error_detail(error.message)}", parse_mode="HTML")
    else:
        logger.error("人脈卡操作失敗: %s", error)
        await target.answer(ANKI_UNREACHABLE)


# =============================================================================
# 找人：/p 名字
# =============================================================================


@router.message(Command("p"))
async def command_person(
    message: types.Message,
    command: CommandObject,
    state: FSMContext,
    anki_client: AnkiClient,
    card_service: CardService,
) -> None:
    """Handle ``/p name``: find a person; ask for a name when none is given.

    處理 ``/p 名字``：找人；沒給名字時請使用者輸入。

    Args:
        message: the command message
            指令訊息
        command: the parsed command; its arguments are the name
            解析後的指令，參數是名字
        state: the FSM context; cleared first
            FSM 狀態，會先清除
        anki_client: the AnkiConnect client
            AnkiConnect 客戶端
        card_service: the card service
            卡片服務
    """
    await state.clear()
    if not command.args or not command.args.strip():
        await state.set_state(PersonStates.waiting_search)
        await message.answer("要找誰？輸入名字（稱呼、中文、日文、讀音、英文都可以）：",
                             reply_markup=InlineKeyboardMarkup(inline_keyboard=[CANCEL_ROW]))
        return
    await _search(message, state, anki_client, card_service, command.args.strip())


@router.message(PersonStates.waiting_search, F.text)
async def process_search(
    message: types.Message, state: FSMContext, anki_client: AnkiClient, card_service: CardService
) -> None:
    """Handle the name typed after ``/p`` asked for one.

    處理 ``/p`` 詢問後輸入的名字。

    Args:
        message: the message with the name
            含名字的訊息
        state: the FSM context; cleared first
            FSM 狀態，會先清除
        anki_client: the AnkiConnect client
            AnkiConnect 客戶端
        card_service: the card service
            卡片服務
    """
    await state.clear()
    await _search(message, state, anki_client, card_service, (message.text or "").strip())


async def _search(
    message: types.Message, state: FSMContext, anki_client: AnkiClient, card_service: CardService, name: str
) -> None:
    """Search for a person by name.

    依名字找人。

    One match replies with the summary directly; several matches are listed as buttons (too many asks for
    a fuller name); no match offers to create the person.

    一位直接回摘要；多位列按鈕（太多時請打更完整的名字）；找不到時提供建立。
    """
    if not name:
        await message.answer("請輸入名字。")
        return
    try:
        await anki_client.sync(raise_errors=False)
        note_ids = await anki_client.find_notes(view.search_query(name))
        if not note_ids:
            await state.update_data(new_name=name)
            await message.answer(
                f"找不到「{escape_tg(name, 40)}」。",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_button("+ 建立這個人", "pp:new")]]),
                parse_mode="HTML",
            )
            return
        if len(note_ids) == 1:
            await send_summary(message, card_service, note_ids[0])
            return
        if len(note_ids) > view.MAX_SEARCH_RESULTS:
            await message.answer(f"找到 {len(note_ids)} 位，太多了，請打更完整的名字。")
            return
        notes = await anki_client.get_notes_info(notes=note_ids)
        rows = []
        for note in notes:
            fields = {name: str(v.get("value", "")) for name, v in note.fields.items()}
            label = " ".join(filter(None, [fields.get("Display_Name", ""), _active_company(fields.get("Company", ""))]))
            rows.append([_button(escape_tg(label, 40) or str(note.noteId), f"pp:s:{note.noteId}")])
        await message.answer(f"找到 {len(notes)} 位，要看哪一位？", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    except (FluencyTidesError, AnkiConnectError) as e:
        await _reply_error(message, e)


# =============================================================================
# 卡面深連結
# =============================================================================


async def handle_person_link(
    message: types.Message,
    state: FSMContext,
    note_service: NoteService,
    card_service: CardService,
    anki_client: AnkiClient,
    action: PersonLinkAction,
) -> None:
    """Handle a card-face deep link: sync first, find the person by ``Card_ID``, then act on the verb.

    處理卡面深連結：先同步，以 ``Card_ID`` 找到人，再依動作處理。

    Unsupported field names or malformed indexes reply that the link is not supported; service and Anki
    errors are replied to instead of raised.

    不支援的欄位名稱或格式不對的索引會回覆連結不支援；服務層與 Anki 的錯誤以回覆處理，不往外拋。

    Args:
        message: the ``/start`` message carrying the link
            帶著連結的 ``/start`` 訊息
        state: the FSM context; cleared first
            FSM 狀態，會先清除
        note_service: the note service used for writes
            寫入用的筆記服務
        card_service: the card service
            卡片服務
        anki_client: the AnkiConnect client
            AnkiConnect 客戶端
        action: the parsed deep link action
            解析好的深連結動作
    """
    await state.clear()
    try:
        await anki_client.sync(raise_errors=False)
        note_ids = await anki_client.find_notes(view.card_id_query(action.card_id))
    except AnkiConnectError as e:
        await _reply_error(message, e)
        return
    if not note_ids:
        await message.answer(CARD_NOT_FOUND)
        return
    note_id = note_ids[0]
    try:
        if action.verb == "view":
            await send_summary(message, card_service, note_id)
        elif action.verb == "add":
            if action.field_name not in view.CODE_OF_LIST:
                await message.answer("❌ 這個連結不支援，請回 Anki 重新點。")
                return
            await start_add(message, state, note_id, action.field_name)
        elif action.verb == "edit":
            # 舊卡面的長按文字欄位（pedit，重新渲染前仍可用）：直接進「改資料」的那個欄位（會變的欄位走清單）
            if action.field_name not in view.EDITABLE_FIELDS:
                await message.answer("❌ 這個連結不支援，請回 Anki 重新點。")
                return
            await _start_edit(message, state, card_service, note_id, action.field_name)
        elif action.verb == "section":
            if action.field_name not in view.SECTION_FIELDS:
                await message.answer("❌ 這個連結不支援，請回 Anki 重新點。")
                return
            await _send_section_menu(message, note_id, action.field_name)
        elif action.verb == "field":
            # 長按文字欄位：選單（修改、隱藏或顯示）；頭像是照片的選單
            if action.field_name == "Photo":
                await _send_photo_menu(message, card_service, note_id)
                return
            if action.field_name not in view.EDITABLE_FIELDS:
                await message.answer("❌ 這個連結不支援，請回 Anki 重新點。")
                return
            await _send_field_menu(message, card_service, note_id, action.field_name)
        elif action.verb in ("del", "done", "end", "item"):
            index, _, fingerprint = action.index.partition("_")
            known = {"del": view.CODE_OF_LIST, "item": view.CODE_OF_LIST, "done": ("Followups_JSON",),
                     "end": PERSON_HISTORY_FIELDS}[action.verb]
            if action.field_name not in known or not index.isdigit() or not fingerprint:
                await message.answer("❌ 這個連結不支援，請回 Anki 重新點。")
                return
            if action.verb == "item":
                await _send_item_menu(message, card_service, note_id, action.field_name, int(index), fingerprint)
            elif action.verb == "del":
                await _confirm_delete(message, card_service, note_id, action.field_name, int(index), fingerprint)
            elif action.verb == "done":
                # 卡片上點待追蹤：先確認，不直接標成完成（點到不一定是做完了）
                await _confirm_done(message, card_service, note_id, int(index), fingerprint)
            else:
                await _set_history_status(
                    message, note_service, note_id, action.field_name, int(index), fingerprint, ended=True
                )
        elif action.verb == "photo":
            await _start_photo(message, state, note_id)
        elif action.verb == "topic":
            await _send_topics(message, card_service, note_id)
        elif action.verb == "mask":
            if action.index not in ("on", "off"):
                await message.answer("❌ 這個連結不支援，請回 Anki 重新點。")
                return
            await _set_text_mask(message, note_service, card_service, note_id, masked=action.index == "on",
                                 from_button=False)
    except (FluencyTidesError, AnkiConnectError) as e:
        await _reply_error(message, e)


# =============================================================================
# 按鈕
# =============================================================================


@router.callback_query(F.data.startswith("pp:"))
async def on_person_button(
    callback: types.CallbackQuery,
    state: FSMContext,
    note_service: NoteService,
    card_service: CardService,
) -> None:
    """Dispatch the ``pp:`` buttons.

    分派 ``pp:`` 按鈕。

    Buttons on a prompt message that is no longer the current one (a second tap, or an older prompt) are
    ignored with a short hint and their buttons removed.

    不在目前提問訊息上的提問按鈕（連點的第二下或較早的提問）會以短提示忽略，並拿掉按鈕。

    Args:
        callback: the button callback
            按鈕 callback
        state: the FSM context
            FSM 狀態
        note_service: the note service used for writes
            寫入用的筆記服務
        card_service: the card service
            卡片服務
    """
    message = callback.message
    # 太舊的訊息（超過 48 小時）拿不到內容，無法回覆或改寫
    if message is None or isinstance(message, types.InaccessibleMessage):
        await answer_callback(callback)
        return
    parts = (callback.data or "").split(":")
    verb = parts[1] if len(parts) > 1 else ""
    if verb in _PROMPT_VERBS and not await _is_current_prompt(message, state):
        # 連點的第二下（排隊等前一下跑完時，這一步已經前進）或更早的提問訊息：不能拿來回答目前這一步。
        # 用短提示說明（不送聊天訊息，連點也不洗版），並拿掉它的按鈕
        logger.info("人脈卡：忽略不是目前提問訊息上的按鈕 %r（訊息 %s，狀態 %s）",
                    callback.data, message.message_id, await state.get_state())
        await answer_callback(callback, "這個按鈕已經不能用了，請看最新的提問。")
        await _remove_buttons_quietly(message)
        return
    # 回應失敗（例如 Telegram 變慢、太久才處理到的 query is too old）不中斷：取消等操作照樣要做
    await answer_callback(callback)
    try:
        if verb == "cancel":
            await state.clear()
            # 按鈕已經拿掉（連點取消的第二下）：已處理過，不再回覆
            if await _remove_buttons(message):
                await message.answer("已取消。")
        elif verb == "s":
            await state.clear()
            await send_summary(message, card_service, _int_arg(parts, 2))
        elif verb == "full":
            await _send_full(message, card_service, _int_arg(parts, 2))
        elif verb == "lists":
            await _send_lists_menu(message, card_service, _int_arg(parts, 2))
        elif verb == "ls":
            await _send_list(message, card_service, _int_arg(parts, 2), _list_arg(parts, 3))
        elif verb == "add":
            await start_add(message, state, _int_arg(parts, 2), _list_arg(parts, 3))
        elif verb == "del":
            await _confirm_delete(
                message, card_service, _int_arg(parts, 2), _list_arg(parts, 3), _int_arg(parts, 4), _arg(parts, 5)
            )
        elif verb == "delok":
            note_id, field_name = _int_arg(parts, 2), _list_arg(parts, 3)
            index, fingerprint = _int_arg(parts, 4), _arg(parts, 5)
            # 先拿掉按鈕再刪：連點的第二下在這裡結束，不會再刪一次（同內容的兩筆指紋相同，可能刪到另一筆）
            if not await _remove_buttons(message):
                return
            try:
                warning = await note_service.run_action(
                    note_id, "remove_item", {"field": field_name, "index": index, "fingerprint": fingerprint}
                )
            except JsonItemChangedError:
                raise  # 那一筆已經變了：交給外層，請使用者重新打開清單（:func:`_reply_item_changed`）
            except (FluencyTidesError, AnkiConnectError) as e:
                # 確認按鈕已經拿掉了：附上重新打開清單的按鈕，不必回 /p 重找
                await _reply_error(message, e)
                await message.answer("還沒刪除：要再刪一次請重新打開清單。", reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[_button("打開清單", f"pp:ls:{note_id}:{view.CODE_OF_LIST[field_name]}"),
                                      _button("回摘要", f"pp:s:{note_id}")]]))
                return
            await send_summary(message, card_service, note_id, prefix="已刪除。" + sync_suffix(warning))
        elif verb == "hx":
            field_name = _list_arg(parts, 3)
            if field_name not in PERSON_HISTORY_FIELDS:
                raise _StaleButton
            mode = _arg(parts, 6)
            if mode not in ("e", "o"):
                raise _StaleButton
            await _set_history_status(
                message, note_service, _int_arg(parts, 2), field_name, _int_arg(parts, 4), _arg(parts, 5),
                ended=mode == "e",
            )
        elif verb == "hd":
            mode = _arg(parts, 6)
            if mode not in ("h", "s"):
                raise _StaleButton
            await _set_item_hidden(
                message, note_service, _int_arg(parts, 2), _list_arg(parts, 3), _int_arg(parts, 4), _arg(parts, 5),
                hidden=mode == "h",
            )
        elif verb == "hf":
            mode = _arg(parts, 4)
            if mode not in ("h", "s"):
                raise _StaleButton
            field_name = view.EDITABLE_FIELDS[_index_arg(parts, 3, len(view.EDITABLE_FIELDS))]
            await _set_field_hidden(
                message, note_service, card_service, _int_arg(parts, 2), field_name, hidden=mode == "h"
            )
        elif verb == "hp":
            mode = _arg(parts, 3)
            if mode not in ("h", "s"):
                raise _StaleButton
            await _set_field_hidden(message, note_service, card_service, _int_arg(parts, 2), "Photo", hidden=mode == "h")
        elif verb == "gs":
            status = _GOAL_CODES.get(_arg(parts, 5))
            if status is None:
                raise _StaleButton
            note_id, index, fingerprint = _int_arg(parts, 2), _int_arg(parts, 3), _arg(parts, 4)
            if status == "open":
                await _set_goal_status(message, note_service, note_id, index, fingerprint, status)
            else:
                await _ask_goal_closed(message, state, note_id, index, fingerprint, status)
        elif verb == "gc":
            status = _GOAL_CODES.get(_arg(parts, 5))
            offset = _arg(parts, 6)
            if status not in ("done", "dropped") or offset not in ("0", "1"):
                raise _StaleButton
            note_id, index, fingerprint = _int_arg(parts, 2), _int_arg(parts, 3), _arg(parts, 4)
            if not await _remove_buttons(message):
                return
            await _finish_goal_closed(message, state, note_service, note_id, index, fingerprint, status,
                                      view.today_choice(_today(), int(offset)))
        elif verb == "pe":
            # 舊的「修改任職期間／說明」按鈕（聊天紀錄裡的）：進新的修改問答
            await _start_item_edit(
                message, state, card_service, _int_arg(parts, 2), "Company", _int_arg(parts, 3), _arg(parts, 4)
            )
        elif verb in ("te", "ie"):
            # ie 是「修改」，te 是「改時間」（只問時間那幾步，person_list_reorder 計畫書 D8）。聊天紀錄裡舊的「修改時間」
            # 按鈕也是 te：以前進整筆修改，現在一樣只問時間
            await _start_item_edit(
                message, state, card_service, _int_arg(parts, 2), _list_arg(parts, 3), _int_arg(parts, 4), _arg(parts, 5),
                time_only=verb == "te",
            )
        elif verb == "mv":
            # 上移、下移：callback data 的最後兩欄是卡面的哪一段（LIST_SEGMENTS 的序號）與移動後在那一段裡的位置
            # （move_item 的 segment、to，計畫書 D1）
            field_name = _list_arg(parts, 3)
            if field_name not in LIST_SEGMENTS:
                raise _StaleButton
            segment = LIST_SEGMENTS[field_name][_index_arg(parts, 6, len(LIST_SEGMENTS[field_name]))]
            await _move_item(
                message, note_service, card_service, _int_arg(parts, 2), field_name, _int_arg(parts, 4), _arg(parts, 5),
                segment, _int_arg(parts, 7),
            )
        elif verb == "st":
            status = "done" if _arg(parts, 5) == "d" else "open"
            await _set_followup_status(
                message, note_service, card_service, _int_arg(parts, 2), _int_arg(parts, 3), _arg(parts, 4), status
            )
        elif verb == "edit":
            await _send_edit_groups(message, _int_arg(parts, 2))
        elif verb == "eg":
            await _send_edit_fields(message, _int_arg(parts, 2), _index_arg(parts, 3, len(view.FIELD_GROUPS)))
        elif verb == "ef":
            field_name = view.EDITABLE_FIELDS[_index_arg(parts, 3, len(view.EDITABLE_FIELDS))]
            await _start_edit(message, state, card_service, _int_arg(parts, 2), field_name)
        elif verb == "em":
            await _finish_edit(message, state, note_service, card_service, append=_arg(parts, 2) == "a")
        elif verb == "photo":
            await _start_photo(message, state, _int_arg(parts, 2))
        elif verb == "pfm":
            await state.clear()
            await _send_photo_menu(message, card_service, _int_arg(parts, 2))
        elif verb == "phrm":
            await state.clear()
            note_id = _int_arg(parts, 2)
            warning = await note_service.run_action(note_id, "set_photo", {"filename": ""})
            await send_summary(message, card_service, note_id, prefix="已移除照片。" + sync_suffix(warning))
        elif verb == "new":
            data = await state.get_data()
            await start_person_create(message, state, name=str(data.get("new_name") or "") or None)
        elif verb in ("ch", "skip"):
            await _answer_step_button(message, state, note_service, card_service, parts)
        elif verb == "back":
            await _back_to_start(message, state)
        elif verb == "save":
            await _save_item(message, state, note_service, card_service)
        elif verb == "redo":
            await _redo_item_edit(message, state)
        elif verb == "ing":
            await _start_ingest(message, state, card_service, _int_arg(parts, 2))
        elif verb == "ig":
            await _toggle_proposal(message, state, _int_arg(parts, 2))
        elif verb == "igsave":
            await _save_proposals(message, state, note_service, card_service)
        elif verb == "topic":
            await _send_topics(message, card_service, _int_arg(parts, 2))
        elif verb == "mask":
            choice = _arg(parts, 3)
            if choice not in ("on", "off"):
                raise _StaleButton
            await _set_text_mask(message, note_service, card_service, _int_arg(parts, 2), masked=choice == "on")
    except _StaleButton:
        logger.info("人脈卡按鈕的資料解析不了: %r", callback.data)
        await message.answer("❌ 這個按鈕已失效，請用 /p 重新找人。")
    except JsonItemChangedError as e:
        # 清單上的舊按鈕（那一筆被改過內容、刪掉或移動了）：TG 要重新打開清單，不是同步卡片
        target = _button_list(parts)
        logger.info("人脈卡按鈕指向的那一筆已經變了: %r（%s）", callback.data, e)
        if target is None:
            await _reply_error(message, e)
        else:
            # 上移、下移被拒時多半是那一段變了（不是那一筆變了）：附上後端說的原因
            await _reply_item_changed(message, *target, reason=e.message if verb == "mv" else None)
    except (FluencyTidesError, AnkiConnectError) as e:
        await _reply_error(message, e)


def _button_list(parts: list[str]) -> tuple[int, str] | None:
    """Return the person and list a per-item button points at; ``None`` for other buttons.

    回傳清單一筆的按鈕指向的人與清單；不是這種按鈕時為 ``None``。

    Used to offer "open list" when that entry has already changed.

    用於那一筆已經變了時給「打開清單」。
    """
    verb = parts[1] if len(parts) > 1 else ""
    try:
        if verb in ("del", "delok", "hx", "hd", "te", "ie", "mv"):
            return _int_arg(parts, 2), _list_arg(parts, 3)
        if verb == "pe":
            return _int_arg(parts, 2), "Company"
        if verb == "st":
            return _int_arg(parts, 2), "Followups_JSON"
        if verb in ("gs", "gc"):
            return _int_arg(parts, 2), "Goals_JSON"
    except _StaleButton:
        return None
    return None


async def _reply_item_changed(
    message: types.Message, note_id: int, field_name: str, *, unsaved: str | None = None, reason: str | None = None
) -> None:
    """Ask the user to reopen the list because the entry has changed or is gone.

    那一筆已經改過或不在了：請使用者重新打開清單。

    Buttons on old messages carry the old index and fingerprint. ``unsaved`` is the preview of an edit in
    progress (escaped): the text just typed is attached so the user can redo the edit after reopening the
    list.

    舊訊息的按鈕帶的是舊的序號與指紋。``unsaved`` 是修改到一半的預覽（已轉義）：附上剛才輸入的內容，
    使用者重新打開清單後可以照著再改。``reason`` 是後端說的原因（未轉義），有給時取代「已經改過或不在了」。
    """
    title = escape_tg(view.list_title(field_name))
    if reason:
        text = f"❌ {escape_tg(reason)}"
    elif unsaved:
        text = (f"❌ 剛才的修改沒有儲存：這一筆{title}已經改過或不在了。以下是剛才輸入的內容，重新打開清單後可以照著再改："
                f"\n\n{unsaved}")
    else:
        text = f"❌ 這一筆{title}已經改過或不在了，請重新打開清單再操作。"
    await message.answer(
        text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            _button("打開清單", f"pp:ls:{note_id}:{view.CODE_OF_LIST[field_name]}"), _button("回摘要", f"pp:s:{note_id}"),
        ]]),
        parse_mode="HTML",
    )


class _StaleButton(Exception):
    """Raised when a button's callback data cannot be parsed (an old button version or a bad format).

    按鈕的 callback data 解析不了（舊版本的按鈕、格式不對）。

    Used only while parsing callback data: runtime errors are not turned into this, so they are not
    reported as "the button has expired".

    只用在解析 callback data：執行時的錯誤不轉成這個，免得被說成「按鈕已失效」。
    """


#: Button verbs accepted only on the current step's prompt message: choices, today / yesterday, skip, restart
#: input, save, redo the edit, replace / append, toggle a proposal, and save the selected proposals. The prompt
#: message's ID is kept in the FSM data as ``prompt_id`` (:func:`_remember_prompt`).
#: 只認「目前這一步的提問訊息」上的按鈕：選項、今天／昨天、略過、重新輸入開始、儲存、重新修改、取代／接在後面、勾選、
#: 儲存勾選的。提問訊息的 ID 記在 FSM 資料的 ``prompt_id``（:func:`_remember_prompt`）。
_PROMPT_VERBS = frozenset({"ch", "skip", "back", "save", "redo", "em", "ig", "igsave"})


async def _remember_prompt(state: FSMContext, sent: types.Message) -> None:
    """Remember the current step's prompt message; buttons on earlier prompts are ignored from now on.

    記下目前這一步的提問訊息：之後只有它上面的按鈕有效，更早的提問訊息上的按鈕都忽略。
    """
    await state.update_data(prompt_id=sent.message_id)


async def _is_current_prompt(message: types.Message, state: FSMContext) -> bool:
    """Return whether the button's message is the current step's prompt message.

    回傳按鈕所在的訊息是不是目前這一步的提問訊息。
    """
    return message.message_id == (await state.get_data()).get("prompt_id")


async def _remove_buttons(message: types.Message) -> bool:
    """Remove a message's buttons.

    拿掉訊息的按鈕。

    Returns ``False`` when the buttons were already gone (``message is not modified``, the second tap of a
    double tap); the caller should then stop.

    按鈕早就拿掉了（``message is not modified``，連點的第二下）時回傳 ``False``，呼叫端直接結束。
    """
    return await _edit_buttons(message, None)


async def _edit_buttons(message: types.Message, markup: InlineKeyboardMarkup | None) -> bool:
    """Edit a message's buttons; return ``False`` when nothing changed (already handled).

    改訊息的按鈕；內容沒變時回傳 ``False``（已處理過）。
    """
    try:
        await message.edit_reply_markup(reply_markup=markup)
    except TelegramBadRequest as e:
        if not is_not_modified(e):
            raise
        logger.info("人脈卡：訊息 %s 的按鈕已處理過，這次略過", message.message_id)
        return False
    return True


async def _remove_buttons_quietly(message: types.Message) -> None:
    """Remove a message's buttons on a best-effort basis (stale prompts, previews already written).

    盡力拿掉訊息的按鈕（過時的提問、已經寫入完成的預覽）。

    A failure does not affect the result and is only logged.

    失敗不影響結果，只記 log。
    """
    try:
        await message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest as e:
        if is_not_modified(e):
            return  # 已經拿掉了（連點的第二下）
        logger.info("人脈卡：拿掉訊息 %s 的按鈕失敗（不影響結果）: %s", message.message_id, e.message)


def _arg(parts: list[str], index: int) -> str:
    if index >= len(parts):
        raise _StaleButton
    return parts[index]


def _int_arg(parts: list[str], index: int) -> int:
    value = _arg(parts, index)
    if not value.isdigit():
        raise _StaleButton
    return int(value)


def _index_arg(parts: list[str], index: int, size: int) -> int:
    value = _int_arg(parts, index)
    if value >= size:
        raise _StaleButton
    return value


def _list_arg(parts: list[str], index: int) -> str:
    field_name = view.LIST_CODES.get(_arg(parts, index))
    if field_name is None:
        raise _StaleButton
    return field_name


async def _send_full(message: types.Message, card_service: CardService, note_id: int) -> None:
    loaded = await _load(card_service, note_id)
    if loaded is None:
        await message.answer(CARD_NOT_FOUND)
        return
    await message.answer(
        view.full_text(*loaded),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_button("回摘要", f"pp:s:{note_id}")]]),
        parse_mode="HTML",
    )


def _active_company(raw: str) -> str:
    """Return the currently valid positions in a raw ``Company`` field value.

    回傳 ``Company`` 欄位原始值裡目前有效的職位。

    Used for search-result buttons; empty when the format is broken.

    搜尋結果的按鈕用；格式壞了時為空字串。
    """
    try:
        items = AnkiJsonFieldManager.parse_field_string(raw)
    except AnkiFieldCorruptedError:
        return ""
    return "／".join(active_texts("Company", items))


async def _send_lists_menu(message: types.Message, card_service: CardService, note_id: int) -> None:
    """Send the buttons of every list, two per row.

    送出各清單的按鈕，兩個一排。

    The count in parentheses is the number of entries; for history fields it is the number of valid
    entries, except that work history also counts past jobs.

    括號是筆數；會變的欄位是有效的筆數，工作經歷含以前的工作。
    """
    loaded = await _load(card_service, note_id)
    if loaded is None:
        await message.answer(CARD_NOT_FOUND)
        return
    fields, lists = loaded
    broken = view.broken_lists(fields)
    buttons = []
    for code, name in view.LIST_CODES.items():
        items = lists.get(name, [])
        # 工作經歷的以前的工作也是經歷（不是作廢的資料），所以算全部
        count = sum(1 for item in items if is_active(item)) if view.is_history(name) and name != "Company" else len(items)
        label = "格式壞了" if name in broken else str(count)
        buttons.append(_button(f"{view.list_title(name)}（{label}）", f"pp:ls:{note_id}:{code}"))
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([_button("回摘要", f"pp:s:{note_id}")])
    await message.answer("要看哪一個清單？", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


async def _send_section_menu(message: types.Message, note_id: int, section: str) -> None:
    """Ask which field to add to when a card section's "+" maps to several fields.

    卡片區塊的「+」對應多個欄位時：先問要新增哪一項。
    """
    rows = []
    for name in view.SECTION_FIELDS[section]:
        if name in view.CODE_OF_LIST:
            rows.append([_button(f"+ {view.list_title(name)}", f"pp:add:{note_id}:{view.CODE_OF_LIST[name]}")])
        else:
            # 文字欄位（例如生日）：進改資料的那個欄位
            rows.append([_button(view.field_title(name), f"pp:ef:{note_id}:{view.EDITABLE_FIELDS.index(name)}")])
    rows.append(CANCEL_ROW)
    await message.answer("要新增哪一項？", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


async def _send_list(message: types.Message, card_service: CardService, note_id: int, field_name: str) -> None:
    """Send one list's entries with their buttons.

    送出一個清單的每一筆與按鈕。

    Each entry gets delete (plus done for follow-ups, strike out for history fields, and status for goals),
    hide or show on the card, and "edit" (content and time, §16). Only the latest 20 entries are listed.

    每一筆附刪除（與待追蹤的完成、會變的欄位的劃掉、目標的狀態）、在卡面隱藏或顯示，以及「改」
    （內容與時間，§16）的按鈕。只列最近 20 筆。
    """
    loaded = await _load(card_service, note_id)
    if loaded is None:
        await message.answer(CARD_NOT_FOUND)
        return
    items = loaded[1].get(field_name, [])
    code = view.CODE_OF_LIST[field_name]
    title = view.list_title(field_name)
    lines = [f"<b>{title}</b>"]
    rows: list[list[InlineKeyboardButton]] = []
    shown = list(enumerate(items))[-20:]
    for index, item in shown:
        lines.append(f"{index + 1}. {view.item_line(field_name, item)}")
        fp = item_fingerprint(item)
        row = [_button(f"刪 {index + 1}", f"pp:del:{note_id}:{code}:{index}:{fp}")]
        if field_name == "Followups_JSON" and isinstance(item, dict):
            done = item.get("status") == "done"
            row.append(_button(f"{'復原' if done else '完成'} {index + 1}", f"pp:st:{note_id}:{index}:{fp}:{'o' if done else 'd'}"))
        elif view.is_history(field_name) and isinstance(item, dict):
            active = is_active(item)
            row.append(_button(f"{view.history_toggle_label(field_name, active)} {index + 1}",
                               f"pp:hx:{note_id}:{code}:{index}:{fp}:{'e' if active else 'o'}"))
        elif field_name == "Goals_JSON" and isinstance(item, dict):
            for label, goal_code in view.goal_buttons(str(item.get("status") or "open")):
                row.append(_button(f"{label} {index + 1}", f"pp:gs:{note_id}:{index}:{fp}:{goal_code}"))
        if isinstance(item, dict):
            hidden = is_hidden(item)
            row.append(_button(f"{'顯示' if hidden else '隱藏'} {index + 1}",
                               f"pp:hd:{note_id}:{code}:{index}:{fp}:{'s' if hidden else 'h'}"))
            row.append(_button(f"改 {index + 1}", _edit_data(note_id, field_name, index, fp)))
        rows.append(row)
    if field_name in view.broken_lists(loaded[0]):
        lines.append(escape_tg(view.BROKEN_NOTE))
    elif not items:
        lines.append("（還沒有）")
    elif len(items) > len(shown):
        lines.insert(1, f"<i>只列最近 {len(shown)} 筆</i>")
    if items and field_name not in view.broken_lists(loaded[0]):
        lines.append("<i>隱藏只影響卡面（變成遮擋塊，點一下才看得到）。</i>")
    rows.append([_button("+ 新增", f"pp:add:{note_id}:{code}"), _button("回摘要", f"pp:s:{note_id}")])
    await message.answer(view.truncate("\n".join(lines)), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
                         parse_mode="HTML")


async def _confirm_delete(
    message: types.Message, card_service: CardService, note_id: int, field_name: str, index: int, fingerprint: str
) -> None:
    """Show the entry and ask the user to confirm before deleting it.

    刪除前顯示那一筆並請使用者確認。

    When the fingerprint does not match at ``index``, the single entry with that fingerprint is used; if
    there is not exactly one, the user is told.

    指紋對不上時找同一筆（必須剛好一筆），找不到就說明。
    """
    loaded = await _load(card_service, note_id)
    if loaded is None:
        await message.answer(CARD_NOT_FOUND)
        return
    items = loaded[1].get(field_name, [])
    matches = [i for i, item in enumerate(items) if item_fingerprint(item) == fingerprint]
    if not (0 <= index < len(items) and item_fingerprint(items[index]) == fingerprint):
        if len(matches) != 1:
            await message.answer("❌ 這一筆已經變了或不在了（卡片畫面可能還沒更新），請在 Anki 同步後再看。")
            return
        index = matches[0]
    code = view.CODE_OF_LIST[field_name]
    await message.answer(
        f"要刪除這一筆{view.list_title(field_name)}嗎？\n\n{view.item_line(field_name, items[index])}"
        + (f"\n\n<i>只是不再適用的話，用「{view.history_toggle_label(field_name, True)}」保留紀錄就好；刪除是給打錯的。</i>"
           if view.is_history(field_name) else ""),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            _button("確認刪除", f"pp:delok:{note_id}:{code}:{index}:{fingerprint}"),
            _button("取消", f"pp:s:{note_id}"),
        ]]),
        parse_mode="HTML",
    )


async def _confirm_done(
    message: types.Message, card_service: CardService, note_id: int, index: int, fingerprint: str
) -> None:
    """Show a follow-up tapped on the card and ask whether to mark it done.

    卡片上點了待追蹤：顯示那一筆，問要不要標成完成。

    Tells the user when it is already done or cannot be found.

    已經完成或找不到時說明。
    """
    loaded = await _load(card_service, note_id)
    if loaded is None:
        await message.answer(CARD_NOT_FOUND)
        return
    items = loaded[1].get("Followups_JSON", [])
    if not (0 <= index < len(items) and item_fingerprint(items[index]) == fingerprint):
        matches = [i for i, item in enumerate(items) if item_fingerprint(item) == fingerprint]
        if len(matches) != 1:
            await message.answer("❌ 這一筆已經變了或不在了（卡片畫面可能還沒更新），請在 Anki 同步後再看。")
            return
        index = matches[0]
    item = items[index]
    line = view.item_line("Followups_JSON", item)
    if isinstance(item, dict) and item.get("status") == "done":
        await message.answer(f"這一筆已經是完成的了。\n\n{line}",
                             reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_button("回摘要", f"pp:s:{note_id}")]]),
                             parse_mode="HTML")
        return
    await message.answer(
        f"要把這一筆待追蹤標成完成嗎？\n\n{line}",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            _button("標成完成", f"pp:st:{note_id}:{index}:{fingerprint}:d"),
            _button("還沒，回摘要", f"pp:s:{note_id}"),
        ]]),
        parse_mode="HTML",
    )


async def _set_followup_status(
    message: types.Message,
    note_service: NoteService,
    card_service: CardService,
    note_id: int,
    index: int,
    fingerprint: str,
    status: str,
) -> None:
    """Mark a follow-up done (or open again), with a button that reverses it.

    把待追蹤標成完成（或復原），附反向的按鈕。
    """
    warning = await note_service.run_action(
        note_id, "set_followup_status", {"index": index, "fingerprint": fingerprint, "status": status}
    )
    undo = "o" if status == "done" else "d"
    await message.answer(
        ("✅ 已標成完成。" if status == "done" else "已改回未完成。") + sync_suffix(warning),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            _button("復原" if status == "done" else "標成完成", f"pp:st:{note_id}:{index}:{fingerprint}:{undo}"),
            _button("回摘要", f"pp:s:{note_id}"),
        ]]),
    )


async def _set_history_status(
    message: types.Message,
    note_service: NoteService,
    note_id: int,
    field_name: str,
    index: int,
    fingerprint: str,
    *,
    ended: bool,
) -> None:
    """Strike out (date ended = today) or restore one history entry, with a button that reverses it.

    劃掉（失效日＝今天）或取消劃掉會變的欄位的一筆，附反向的按鈕。
    """
    warning = await note_service.run_action(
        note_id, "set_history_status",
        {"field": field_name, "index": index, "fingerprint": fingerprint, "ended": ended},
    )
    code = view.CODE_OF_LIST[field_name]
    title = escape_tg(view.list_title(field_name))
    if field_name == "Company":
        text = "已標成離職（保留在工作經歷裡）。" if ended else "已恢復成現職。"
    else:
        text = f"已劃掉這筆{title}（保留在紀錄裡）。" if ended else f"已取消劃掉，這筆{title}恢復有效。"
    await message.answer(
        text + sync_suffix(warning),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            _button("復原" if ended else view.history_toggle_label(field_name, True),
                    f"pp:hx:{note_id}:{code}:{index}:{fingerprint}:{'o' if ended else 'e'}"),
            _button("看清單", f"pp:ls:{note_id}:{code}"),
            _button("回摘要", f"pp:s:{note_id}"),
        ]]),
        parse_mode="HTML",
    )


# =============================================================================
# 長按的選單：隱藏或顯示（只影響卡面）、劃掉、刪除；文字欄位是修改、隱藏或顯示
# =============================================================================


async def _send_item_menu(
    message: types.Message,
    card_service: CardService,
    note_id: int,
    field_name: str,
    index: int,
    fingerprint: str,
    *,
    prefix: str = "",
) -> None:
    """Send the long-press menu of one list entry: the entry and what can be done with it.

    長按清單的一筆：顯示那一筆與能做的事。

    Lists with time keys get 「改時間」 (only the time steps); lists whose order can be changed by hand get
    「上移」「下移」 within the entry's card-face segment, left out at the segment's top and bottom
    (person_list_reorder plan D1, D8).

    有時間欄位的清單有「改時間」（只問時間那幾步）；能手動調順序的清單有「上移」「下移」，在卡面的同一段裡移動，
    在段頭、段尾不顯示（person_list_reorder 計畫書 D1、D8）。

    Args:
        prefix: a line shown above the entry (for example the result of the move just made); already HTML-escaped
            顯示在那一筆上面的一行（例如剛才移動的結果）；已經轉義成 HTML
    """
    loaded = await _load(card_service, note_id)
    if loaded is None:
        await message.answer(prefix + CARD_NOT_FOUND, parse_mode="HTML")
        return
    fields, lists = loaded
    if field_name in view.broken_lists(fields):
        # 壞掉的清單讀成空的：不要說成「這一筆變了」，同步再多次也不會好
        await message.answer(prefix + f"❌ 這張卡的「{escape_tg(view.list_title(field_name))}」資料格式壞了，請在網頁或 Anki 修正。",
                             parse_mode="HTML")
        return
    items = lists.get(field_name, [])
    found = resolve_index(items, index, fingerprint)  # 找不到時 JsonItemChangedError，交給外層回覆
    item = items[found]
    code = view.CODE_OF_LIST[field_name]
    ref = f"{note_id}:{code}:{found}:{fingerprint}"
    hidden = is_hidden(item)
    row = []
    # 不是物件的項目（格式不對）只能刪除：隱藏、劃掉、修改都要改那一筆的鍵
    if isinstance(item, dict):
        row.append(_button("在卡面顯示" if hidden else "在卡面隱藏", f"pp:hd:{ref}:{'s' if hidden else 'h'}"))
    if view.is_history(field_name) and isinstance(item, dict):
        active = is_active(item)
        row.append(_button(view.history_toggle_label(field_name, active), f"pp:hx:{ref}:{'e' if active else 'o'}"))
    if field_name == "Goals_JSON" and isinstance(item, dict):
        for label, goal_code in view.goal_buttons(str(item.get("status") or "open")):
            row.append(_button(label, f"pp:gs:{note_id}:{found}:{fingerprint}:{goal_code}"))
    edit_row = []
    if isinstance(item, dict):
        edit_row.append(_button("修改", _edit_data(note_id, field_name, found, fingerprint)))
        if field_name in ITEM_TIME_KEYS:
            edit_row.append(_button("改時間", f"pp:te:{ref}"))
    rows = [r for r in (row, edit_row, _move_row(ref, field_name, items, found),
                        [_button("刪除", f"pp:del:{ref}"), _button("回摘要", f"pp:s:{note_id}")]) if r]
    state = "（目前在卡面隱藏）" if hidden else ""
    await message.answer(
        prefix
        + f"<b>{escape_tg(view.list_title(field_name))}</b>{state}\n\n{view.item_line(field_name, item)}\n\n"
        "<i>隱藏只影響卡面（變成遮擋塊，點一下才看得到），AI 分析照樣讀得到。</i>"
        + ("\n<i>修改＝更正記錯的內容或時間；事情變了（搬家、不玩了）請用「劃掉」，舊的會留成過去的紀錄。</i>"
           if view.is_history(field_name) else ""),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )


def _move_row(ref: str, field_name: str, items: list[object], index: int) -> list[InlineKeyboardButton]:
    """Return the 「上移」「下移」 buttons of an entry: within its card-face segment, none at the top or bottom.

    回傳一筆的「上移」「下移」：在卡面的同一段裡移動，段頭沒有上移、段尾沒有下移。

    Args:
        ref: the entry's button reference (``{note_id}:{code}:{index}:{fingerprint}``)
            那一筆的按鈕參照（``{note_id}:{code}:{index}:{fingerprint}``）
        field_name: the list
            清單
        items: the current list
            目前的清單
        index: the entry's index
            那一筆的序號

    Returns:
        the buttons (``pp:mv:{ref}:{segment}:{to}``: ``segment`` is the index of the entry's segment in
        :data:`LIST_SEGMENTS`, ``to`` the position within it after the move); empty when the list's order cannot be
        changed by hand, the entry belongs to no segment, or it is alone in its segment
        按鈕（``pp:mv:{ref}:{segment}:{to}``：``segment`` 是那一段在 ``LIST_SEGMENTS`` 裡的序號，``to`` 是移動後在那一段
        裡的位置）；清單不能手動調順序、那一筆不屬於任何一段，或那一段只有它一筆時為空
    """
    if field_name not in LIST_SEGMENTS:
        return []
    segment = item_segment(field_name, items[index])
    if segment is None:
        return []
    peers = segment_indices(field_name, items, segment)
    position = peers.index(index)
    code = LIST_SEGMENTS[field_name].index(segment)
    row = []
    if position > 0:
        row.append(_button("上移", f"pp:mv:{ref}:{code}:{position - 1}"))
    if position < len(peers) - 1:
        row.append(_button("下移", f"pp:mv:{ref}:{code}:{position + 1}"))
    return row


async def _move_item(
    message: types.Message,
    note_service: NoteService,
    card_service: CardService,
    note_id: int,
    field_name: str,
    index: int,
    fingerprint: str,
    segment: str,
    to: int,
) -> None:
    """Move one entry within its card-face segment (``move_item``), then show its menu again.

    在卡面的同一段裡移動一筆（``move_item``），之後再顯示它的選單。

    The old menu loses its buttons first: they carry absolute positions, so pressing one later would move the
    entry back. Showing the menu again lets the user keep pressing 「上移」「下移」 until the entry is in place.
    Once written, the move is reported as done even if showing the menu again fails.

    先拿掉舊選單的按鈕：它們帶的是絕對位置，晚點再按會把那一筆移回去。再顯示一次選單，使用者可以一直按到位置對
    為止。寫入之後，就算重新顯示選單失敗，也照樣說已經移好。

    Args:
        segment: the segment the entry was in when the menu was shown
            顯示選單時那一筆所在的段
        to: the entry's position within the segment after the move (0-based)
            移動後在那一段裡的位置（0 起算）
    """
    await _remove_buttons_quietly(message)
    warning = await note_service.run_action(note_id, "move_item", {
        "field": field_name, "index": index, "fingerprint": fingerprint, "segment": segment, "to": to,
    })
    done = f"已移到「{segment}」的第 {to + 1} 筆（卡面同步後更新）。" + sync_suffix(warning)
    try:
        # 移動後它是那一段的第 to 筆：用那個序號找（同內容的兩筆指紋相同，只靠指紋會找不到）
        loaded = await _load(card_service, note_id)
        items = loaded[1].get(field_name, []) if loaded else []
        peers = segment_indices(field_name, items, segment)
        new_index = peers[to] if to < len(peers) else index
        await _send_item_menu(message, card_service, note_id, field_name, new_index, fingerprint,
                              prefix=escape_tg(done) + "\n\n")
    except (FluencyTidesError, AnkiConnectError) as e:
        # 已經寫入：不能報成失敗，只是重新顯示選單失敗（別處剛改過、Anki 暫時連不上）
        logger.warning("人脈卡 note %s：%s 已移到「%s」第 %s 筆，重新顯示選單失敗: %s", note_id, field_name, segment,
                       to + 1, e)
        await message.answer(escape_tg(done) + "\n要繼續調整請重新打開清單。", reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[_button("打開清單", f"pp:ls:{note_id}:{view.CODE_OF_LIST[field_name]}"),
                              _button("回摘要", f"pp:s:{note_id}")]],
        ), parse_mode="HTML")


async def _set_item_hidden(
    message: types.Message,
    note_service: NoteService,
    note_id: int,
    field_name: str,
    index: int,
    fingerprint: str,
    *,
    hidden: bool,
) -> None:
    """Hide or show one list entry on the card face, with a button that reverses it.

    在卡面隱藏或顯示清單的一筆，附反向的按鈕。
    """
    warning = await note_service.run_action(
        note_id, "set_hidden", {"field": field_name, "index": index, "fingerprint": fingerprint, "hidden": hidden}
    )
    code = view.CODE_OF_LIST[field_name]
    await message.answer(
        ("已在卡面隱藏這一筆（同步後卡面會變成遮擋塊）。" if hidden else "已在卡面顯示這一筆。") + sync_suffix(warning),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            _button("復原", f"pp:hd:{note_id}:{code}:{index}:{fingerprint}:{'s' if hidden else 'h'}"),
            _button("回摘要", f"pp:s:{note_id}"),
        ]]),
    )


async def _send_field_menu(message: types.Message, card_service: CardService, note_id: int, field_name: str) -> None:
    """Send the long-press menu of a text field: its current content, with edit and hide on the card.

    長按文字欄位：顯示目前的內容，可以修改或在卡面隱藏。
    """
    loaded = await _load_with_tags(card_service, note_id)
    if loaded is None:
        await message.answer(CARD_NOT_FOUND)
        return
    fields, _, tags = loaded
    current = fields.get(field_name, "")
    hidden = field_name in hidden_text_fields(tags)
    field_index = view.EDITABLE_FIELDS.index(field_name)
    shown = anki_field_to_tg_text(current, 600) if current else "（空白）"
    state = "（目前在卡面隱藏）" if hidden else ""
    first = [_button("修改", f"pp:ef:{note_id}:{field_index}")]
    if view.is_hideable_field(field_name):
        first.append(_hide_toggle(note_id, field_name, hidden))
    await message.answer(
        f"<b>{escape_tg(view.field_title(field_name))}</b>{state}\n\n{shown}",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[first, [_button("回摘要", f"pp:s:{note_id}")]]),
        parse_mode="HTML",
    )


def _hide_toggle(note_id: int, field_name: str, hidden: bool) -> InlineKeyboardButton:
    """Return the "hide / show on card" button of a text field (including the photo).

    回傳文字欄位（含照片）的「在卡面隱藏／顯示」按鈕。
    """
    mode = "s" if hidden else "h"
    data = (f"pp:hp:{note_id}:{mode}" if field_name == "Photo"
            else f"pp:hf:{note_id}:{view.EDITABLE_FIELDS.index(field_name)}:{mode}")
    return _button("在卡面顯示" if hidden else "在卡面隱藏", data)


async def _send_photo_menu(message: types.Message, card_service: CardService, note_id: int) -> None:
    """Send the long-press menu of the photo on the card: replace, remove, hide or show on the card.

    長按卡面的頭像：換照片、移除、在卡面隱藏或顯示。
    """
    loaded = await _load_with_tags(card_service, note_id)
    if loaded is None:
        await message.answer(CARD_NOT_FOUND)
        return
    fields, _, tags = loaded
    hidden = "Photo" in hidden_text_fields(tags)
    has_photo = bool((fields.get("Photo") or "").strip())
    first = [_button("換照片" if has_photo else "加照片", f"pp:photo:{note_id}")]
    if has_photo:
        first.append(_button("移除照片", f"pp:phrm:{note_id}"))
    await message.answer(
        "<b>照片</b>" + ("（目前在卡面隱藏）" if hidden else "") + ("" if has_photo else "\n\n（還沒有照片）"),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            first, [_hide_toggle(note_id, "Photo", hidden), _button("回摘要", f"pp:s:{note_id}")],
        ]),
        parse_mode="HTML",
    )


async def _set_field_hidden(
    message: types.Message,
    note_service: NoteService,
    card_service: CardService,
    note_id: int,
    field_name: str,
    *,
    hidden: bool,
) -> None:
    """Hide or show a text field on the card face with the ``hidden`` card switch, then sync.

    以卡面開關 ``hidden`` 在卡面隱藏或顯示文字欄位，並同步。

    The switch is the handler's ``set_toggle`` action, shared with the web (card_face_deep_links plan D4); it keeps
    the tag (``人脈卡隱藏::field name``) to itself and does not change the note type.

    開關是 handler 的 ``set_toggle`` 動作，和網頁共用（card_face_deep_links 計畫書 D4）；標籤
    （``人脈卡隱藏::欄位名``）由它處理，不改筆記類型。
    """
    if await _load(card_service, note_id) is None:
        await message.answer(CARD_NOT_FOUND)
        return
    warning = await note_service.run_action(note_id, SET_TOGGLE, {"name": "hidden", "field": field_name, "on": hidden})
    titles = {"Photo": "照片", "Display_Name": "名字"}
    title = escape_tg(titles.get(field_name) or view.field_title(field_name))
    undo = _hide_toggle(note_id, field_name, hidden)
    await message.answer(
        (f"已在卡面隱藏「{title}」（同步後卡面會變成遮擋塊）。" if hidden else f"已在卡面顯示「{title}」。")
        + sync_suffix(warning),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            _button("復原", undo.callback_data or ""),
            _button("回摘要", f"pp:s:{note_id}"),
        ]]),
        parse_mode="HTML",
    )


#: Goal status codes used by the buttons.
#: 目標狀態按鈕的代碼。
_GOAL_CODES = {"d": "done", "x": "dropped", "o": "open"}


async def _set_goal_status(
    message: types.Message,
    note_service: NoteService,
    note_id: int,
    index: int,
    fingerprint: str,
    status: str,
    closed: str | None = None,
) -> None:
    """Mark a goal achieved, abandoned or reopened, with an "undo" button (back to in progress).

    把目標標成達成、放棄或重開，附「復原」（改回進行中）。

    ``closed`` is the day it ended; when omitted, today is used.

    ``closed`` 是那天，沒給就是今天。
    """
    warning = await _write_goal_status(note_service, note_id, index, fingerprint, status, closed)
    await _send_goal_status(message, note_id, index, fingerprint, status, closed, warning)


async def _write_goal_status(
    note_service: NoteService, note_id: int, index: int, fingerprint: str, status: str, closed: str | None
) -> object:
    """Write a goal's status (and end date) and return the sync warning.

    寫入目標的狀態（與結束日），回傳同步警告。
    """
    params: dict[str, object] = {"index": index, "fingerprint": fingerprint, "status": status}
    if closed:
        params["closed"] = closed
    return await note_service.run_action(note_id, "set_goal_status", params)


async def _send_goal_status(
    message: types.Message,
    note_id: int,
    index: int,
    fingerprint: str,
    status: str,
    closed: str | None,
    warning: object,
) -> None:
    """Send the reply after a goal's status is set, with "undo" and "view goals" buttons.

    送出改好目標狀態後的回覆，附「復原」、「看目標」。
    """
    when = f"（{closed}）" if closed else ""
    text = {"done": f"🎉 已標成達成{when}。", "dropped": f"已標成放棄{when}（保留在目標裡）。", "open": "已改回進行中。"}[status]
    buttons = [_button("復原", f"pp:gs:{note_id}:{index}:{fingerprint}:o")] if status != "open" else []
    buttons += [_button("看目標", f"pp:ls:{note_id}:GL"), _button("回摘要", f"pp:s:{note_id}")]
    await message.answer(text + sync_suffix(warning), reply_markup=InlineKeyboardMarkup(inline_keyboard=[buttons]))


def _goal_day_rows(note_id: int, index: int, fingerprint: str, status: str) -> list[list[InlineKeyboardButton]]:
    """Return the "today", "yesterday" and "cancel" buttons for a goal's closing day.

    回傳目標結束日的「今天」「昨天」「取消」按鈕。

    Each button carries the goal it belongs to, so tapping buttons of two goals in a row cannot apply the
    day to the wrong one.

    按鈕自己帶著是哪一個目標（連按兩個目標時不會套錯）。
    """
    code = {value: key for key, value in _GOAL_CODES.items()}[status]
    ref = f"{note_id}:{index}:{fingerprint}:{code}"
    return [[_button("今天", f"pp:gc:{ref}:0"), _button("昨天", f"pp:gc:{ref}:1")], CANCEL_ROW]


async def _ask_goal_closed(
    message: types.Message, state: FSMContext, note_id: int, index: int, fingerprint: str, status: str
) -> None:
    """Ask which day a goal was achieved or abandoned (today, yesterday, or a typed date).

    達成、放棄先問是哪一天（今天、昨天，或輸入日期）。

    When the button is pressed a few days late, the end date is still recorded correctly (work-history plan
    §15).

    晚幾天才按時，結束日才不會記錯（工作經歷計畫書 §15）。
    """
    await state.clear()
    await state.set_state(PersonStates.goal_closed)
    await state.update_data(nid=note_id, index=index, fingerprint=fingerprint, status=status)
    question = "什麼時候達成的？" if status == "done" else "什麼時候放棄的？"
    await message.answer(
        f"{question}（點按鈕，或輸入日期，例如 12-07 或 2026-12-07）",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=_goal_day_rows(note_id, index, fingerprint, status)),
    )


@router.message(PersonStates.goal_closed, F.text)
async def process_goal_closed(message: types.Message, state: FSMContext, note_service: NoteService) -> None:
    """Handle the typed closing day of a goal.

    處理輸入的目標結束日。

    A month-day alone that falls after today is taken as last year; a date that is still in the future or
    cannot be understood is rejected and asked again.

    只寫月日、算出來在今天之後時當成去年；還沒到或看不懂的日期會拒絕並重問。

    Args:
        message: the message with the date
            含日期的訊息
        state: the FSM context holding the goal being closed
            記著要結束哪個目標的 FSM 狀態
        note_service: the note service used for writes
            寫入用的筆記服務
    """
    today = _today()
    value = view.parse_past_date_input((message.text or "").strip(), today)
    if value is None:
        await message.answer("❌ 日期看不懂，請用 YYYY-MM-DD 或 MM-DD，例如 2026-12-07。")
        return
    if value > today.isoformat():
        await message.answer(f"❌ {value} 還沒到，請輸入今天以前的日期。")
        return
    data = await state.get_data()
    await _finish_goal_closed(message, state, note_service, int(data["nid"]), int(data["index"]),
                              str(data["fingerprint"]), str(data["status"]), value)


async def _finish_goal_closed(
    message: types.Message,
    state: FSMContext,
    note_service: NoteService,
    note_id: int,
    index: int,
    fingerprint: str,
    status: str,
    closed: str,
) -> None:
    """Write the goal's status and closing day.

    寫入目標的狀態與結束日。

    - The entry was changed elsewhere, or the parameters are invalid: retrying cannot succeed, so this step
      ends, with a "view goals" button.
    - Other failures (Anki unreachable and so on): stay in this step and attach the day buttons again; the
      date can also be typed again.
    - Write succeeded: end this step before replying (so if the reply fails, later typing is not taken as a
      date and applied again).

    - 這一筆在別處被改過、或參數不對：再試也不會成功，結束這一步，附「看目標」。
    - 其他失敗（Anki 連不上等）：留在這一步，重新附上日子的按鈕，也可以再輸入一次日期。
    - 寫入成功：先結束這一步再回覆（回覆失敗時，之後打的字不會被當成日期再改一次）。
    """
    try:
        warning = await _write_goal_status(note_service, note_id, index, fingerprint, status, closed)
    except (JsonItemChangedError, InvalidNoteFieldsError) as e:
        await state.clear()
        await _reply_error(message, e)
        await message.answer("請重新打開目標清單再標一次。", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            _button("看目標", f"pp:ls:{note_id}:GL"), _button("回摘要", f"pp:s:{note_id}"),
        ]]))
        return
    except (FluencyTidesError, AnkiConnectError) as e:
        await state.set_state(PersonStates.goal_closed)
        await state.update_data(nid=note_id, index=index, fingerprint=fingerprint, status=status)
        await _reply_error(message, e)
        await message.answer(
            "還沒存：要再試一次就點日子或再輸入一次日期，不改了就按「取消」。",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=_goal_day_rows(note_id, index, fingerprint, status)),
        )
        return
    await state.clear()
    await _send_goal_status(message, note_id, index, fingerprint, status, closed, warning)


# =============================================================================
# 新增一筆（各清單的問答）
# =============================================================================


def _edit_data(note_id: int, field_name: str, index: int, fingerprint: str) -> str:
    """Return the callback data of the 「改 N」 and 「修改」 buttons (§16).

    回傳「改 N」「修改」按鈕的 callback data（§16）。
    """
    return f"pp:ie:{note_id}:{view.CODE_OF_LIST[field_name]}:{index}:{fingerprint}"


async def _start_item_edit(
    message: types.Message,
    state: FSMContext,
    card_service: CardService,
    note_id: int,
    field_name: str,
    index: int,
    fingerprint: str,
    *,
    time_only: bool = False,
) -> None:
    """Start editing one entry (work-history plan §16) through the adding steps.

    開始修改一筆（工作經歷計畫書 §16），沿用新增的問答。

    Uses ``edit`` mode (:func:`view.edit_steps`): each step shows the current value, and skipping keeps it.
    「改時間」 (``time_only``, person_list_reorder plan D8) asks only the steps of :data:`ITEM_TIME_KEYS`; the other
    keys keep their values and are sent as they are, so saving is still a whole ``edit_item``. When a key outside
    the time is malformed, every step is asked instead (otherwise saving could never succeed).

    以 ``edit`` 模式（``view.edit_steps``）進行：每一步顯示目前的值，略過＝保留。「改時間」（``time_only``，
    person_list_reorder 計畫書 D8）只問 ``ITEM_TIME_KEYS`` 那幾步，其他鍵保留原值照樣送出，所以儲存仍是完整的
    ``edit_item``。時間以外的鍵格式不對時改成整筆都問（不然儲存永遠不會成功）。
    """
    loaded = await _load(card_service, note_id)
    if loaded is None:
        await message.answer(CARD_NOT_FOUND)
        return
    fields, lists = loaded
    title = view.list_title(field_name)
    if field_name in view.broken_lists(fields):
        await message.answer(f"❌ 這張卡的「{title}」資料格式壞了，請在網頁或 Anki 修正。")
        return
    items = lists.get(field_name, [])
    found = resolve_index(items, index, fingerprint)  # 找不到時 JsonItemChangedError，交給外層回覆
    entry = items[found]
    if not isinstance(entry, dict):
        await message.answer(f"❌ 這一筆{title}的格式不對，請在網頁修正。")
        return
    keys = ITEM_EDIT_KEYS[field_name]
    # 卡上手改壞的值先找出來（儲存時整筆會再經模型驗證）：能改的鍵那一步不能略過；改不到的鍵（登錄日等）
    # 修改也救不了，請使用者到網頁修正。整筆層級的錯（""）要放行，修改是修正它的路：起訖先後由問到結束那一步時的
    # 檢查處理，其他（例如工作經歷全空）到儲存時才擋（給「重新修改」）
    errors = item_error_keys(field_name, entry)
    locked = sorted(errors - set(keys) - {""})
    if locked:
        model_fields = item_model(field_name).model_fields
        names = "、".join(str(model_fields[key].title or key) if key in model_fields else key for key in locked)
        logger.warning("人脈卡 note %s %s #%s 有修改改不到的壞值: %r", note_id, field_name, found + 1,
                       {key: entry.get(key) for key in locked})
        await message.answer(f"❌ 這一筆{title}的「{names}」格式不對，修改改不到，請在網頁修正。")
        return
    # 整筆帶進來：預覽要看得到其他鍵（職位是否現職、目標的狀態等）；儲存時只送能改的鍵（ITEM_EDIT_KEYS）
    prefill = dict(entry)
    # 卡上手改留下的年月（2021/4）先整理，比較先後才不會比錯；整理不了的（2021年春）照原文顯示，
    # 那一步不能略過（保留了儲存時一定失敗）
    for key in HISTORY_PERIOD_KEYS.get(field_name, ()):
        normalized = normalize_period(str(entry.get(key) or ""), allow_unknown=field_name == "Company" and key == "end")
        if normalized is None:
            errors.add(key)
        else:
            prefill[key] = normalized
    invalid = [key for key in keys if key in errors]
    if invalid:
        logger.info("人脈卡 note %s %s #%s 的 %s 格式不對: %r", note_id, field_name, found + 1, invalid,
                    {key: entry.get(key) for key in invalid})
    time_keys = ITEM_TIME_KEYS.get(field_name, ()) if time_only else ()
    fallback = ""
    if time_keys and set(invalid) - set(time_keys):
        logger.info("人脈卡 note %s %s #%s 改時間：時間以外有格式不對的值 %s，改成整筆修改", note_id, field_name,
                    found + 1, invalid)
        time_keys = ()
        fallback = "\n<i>這一筆還有時間以外格式不對的值，要一起修正才能儲存，所以每一步都會問。</i>"
    await state.clear()
    await state.set_state(PersonStates.add_step)
    # edit 帶原值（儲存時比對：同內容的兩筆指紋相同，序號過時可能對到另一筆）；only＝改時間只問的鍵，空的＝整筆都問
    await state.update_data(nid=note_id, field=field_name, step=0, item=prefill, edit={
        "index": found, "fingerprint": item_fingerprint(entry), "invalid": invalid,
        "expected": {key: entry.get(key) for key in keys}, "only": list(time_keys),
    })
    heading = f"改{escape_tg(title)}的時間" if time_keys else f"修改{escape_tg(title)}"
    await message.answer(f"<b>{heading}</b>\n{view.item_line(field_name, entry)}{fallback}", parse_mode="HTML")
    await _ask_step(message, state)


async def start_add(message: types.Message, state: FSMContext, note_id: int, field_name: str) -> None:
    """Start adding an entry to a list, asking the list's steps one by one.

    開始新增一筆：依清單的步驟逐一詢問。

    Args:
        message: the message to reply to
            回覆的訊息
        state: the FSM context; cleared first
            FSM 狀態，會先清除
        note_id: the person's note ID
            人脈卡的筆記 ID
        field_name: the list to add to; must be a key of ``view.ADD_STEPS``
            要新增的清單；必須是 ``view.ADD_STEPS`` 的鍵
    """
    await state.clear()
    await state.set_state(PersonStates.add_step)
    await state.update_data(nid=note_id, field=field_name, step=0, item={})
    await message.answer(f"<b>新增{escape_tg(view.list_title(field_name))}</b>", parse_mode="HTML")
    await _ask_step(message, state)


def _steps(data: dict[str, Any]) -> tuple[view.Step, ...]:
    """Return the steps of the flow in progress.

    回傳這次問答的步驟。

    Editing (``edit``) uses :func:`view.edit_steps`, only the time steps for 「改時間」 (``edit["only"]``);
    otherwise the list's adding steps.

    修改（``edit``）是 ``view.edit_steps``，「改時間」（``edit["only"]``）只取時間那幾步；否則是那個清單的新增步驟。
    """
    edit = data.get("edit")
    if not edit:
        return view.ADD_STEPS[data["field"]]
    steps = view.edit_steps(data["field"])
    only = edit.get("only") or []
    return tuple(step for step in steps if step.key in only) if only else steps


async def _ask_step(message: types.Message, state: FSMContext) -> None:
    """Ask the current step, or show the preview once every step is answered.

    問目前這一步；全部問完時顯示預覽。

    When editing (``edit``), the current value is shown (skipping keeps it); when adding, the time steps
    that :func:`view.skip_detail_step` says need not be asked are skipped.

    修改（``edit``）時附上目前的值（略過＝保留）；新增時跳過 ``view.skip_detail_step`` 說不用問的時間。
    """
    data = await state.get_data()
    steps = _steps(data)
    editing = bool(data.get("edit"))
    if not editing:
        step_index = data["step"]
        while step_index < len(steps) and view.skip_detail_step(data["field"], data["item"], steps[step_index]):
            step_index += 1
        if step_index != data["step"]:
            await state.update_data(step=step_index)
            data["step"] = step_index
    if data["step"] >= len(steps):
        await state.set_state(PersonStates.add_confirm)
        sent = await message.answer(
            view.preview_item(data["field"], data["item"], editing=editing),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_button("儲存", "pp:save"), *CANCEL_ROW]]),
            parse_mode="HTML",
        )
        await _remember_prompt(state, sent)
        return
    step = steps[data["step"]]
    prompt = step.prompt
    if editing:
        # 目前的值是使用者打的字，bot 預設用 HTML 送出：一定要轉義（說明裡的「<3 年」會讓 Telegram 拒收）
        edit = data["edit"]
        current = escape_tg(view.current_value_text(step, data["item"].get(step.key)), 300) or "（空白）"
        if step.key in edit.get("invalid", []):
            hint = "這個值的格式不對，請重新輸入。" + ("" if step.required else "或輸入「清空」清除。")
        elif data["field"] == "Company" and step.key == "end" and edit.get("expected", {}).get("end"):
            hint = "略過＝保留目前的值；輸入「清空」＝改回現職。"
        elif step.required:
            hint = "略過＝保留目前的值。"
        else:
            hint = "略過＝保留目前的值；輸入「清空」清除。"
        prompt += f"\n\n目前：{current}\n{hint}"
    else:
        prompt += "".join(f"\n{hint}" for hint in (step.add_hint, "" if step.required else step.skip_hint) if hint)
    rows: list[list[InlineKeyboardButton]] = []
    if step.choices:
        buttons = [_button(label, f"pp:ch:{i}") for i, (_, label) in enumerate(step.choices)]
        rows.extend(buttons[i:i + 3] for i in range(0, len(buttons), 3))
    if step.default_today:
        rows.append([_button("今天", "pp:ch:t0"), _button("昨天", "pp:ch:t1")])
    # 修改時必填的也能略過（＝保留目前的值）；原值格式不對的那一步不能保留，所以不給略過
    invalid = editing and step.key in data["edit"].get("invalid", [])
    last = [_button("略過", "pp:skip")] if not invalid and (editing or not step.required) else []
    rows.append(last + CANCEL_ROW)
    sent = await message.answer(prompt, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await _remember_prompt(state, sent)


async def _store_answer(message: types.Message, state: FSMContext, raw: str | None) -> None:
    """Store this step's answer (``None`` means skip) and ask the next step; ask again on a bad format.

    記下這一步的回答（``None`` 為略過）並問下一步；格式不對時重問。

    When editing (``edit``): skipping keeps the value (a value with a bad format cannot be kept); 「清空」
    clears the value (required steps cannot be cleared). When a position's existing end date is cleared, the
    date ended is cleared too (back to the current job, the same as the handler's ``edit_item``, so the
    preview is not wrong). For a splittable field, changed content may only be a single value (unchanged old
    data may contain 、).

    修改（``edit``）時：略過＝保留（原值格式不對的不能保留）；「清空」清掉這個值（必填的不能清空）。職位清掉的是
    原本有的離職年月時一併清掉失效日（改回現職，和 handler 的 ``edit_item`` 相同，預覽才不會說錯）。可切的欄位
    改了內容時只能改成一個值（沒改的舊資料可以含頓號）。

    For fields with a start and an end (:data:`view.PERIOD_PAIRS`), the end step (skipping included) checks
    that the end is not before the start; otherwise this step is asked again with a 「重新輸入」 button named
    after the start (「重新輸入到職」, 「重新輸入入學」; the start is often the wrong one). The user is not told to skip or
    clear: for positions, both would turn a past job into the current job.

    有起訖的欄位（:data:`view.PERIOD_PAIRS`）問到結束那一步時（略過也算）檢查不早於開始，不對就重問
    這一步，並提供以開始命名的「重新輸入」（「重新輸入到職」「重新輸入入學」；錯的常是開始）；不叫使用者略過或清空：職位的那兩個都會讓以前的工作
    變成現職。
    """
    data = await state.get_data()
    step = _steps(data)[data["step"]]
    item = dict(data["item"])
    edit = data.get("edit")
    if edit:
        edit = dict(edit)
    invalid = bool(edit) and step.key in edit.get("invalid", [])
    if raw is None and invalid:
        await message.answer("❌ 目前的值格式不對，不能保留：請重新輸入" + ("。" if step.required else "，或輸入「清空」清除。"))
        return
    if raw is not None and edit and raw.strip() == "清空":
        if step.required:
            keep = "" if invalid else "，或按「略過」保留目前的值"
            await message.answer(f"這一項必填，不能清空：請輸入新的內容{keep}。")
            return
        item[step.key] = None if step.kind == "int" else ""
        if data["field"] == "Company" and step.key == "end" and edit.get("expected", {}).get("end"):
            item["ended"] = ""
    elif raw is not None:
        if step.kind == "date":
            value = view.parse_date_input(raw, _today())
            if value is None:
                await message.answer("❌ 日期看不懂，請用 YYYY-MM-DD 或 MM-DD，例如 2026-10-01。")
                return
            item[step.key] = value
        elif step.kind == "period":
            value = view.parse_period_input(raw, allow_unknown=step.allow_unknown)
            if value is None:
                hint = "離職了但不知道時間就寫 ?。" if step.allow_unknown else ""
                hint += "略過＝保留目前的值。" if edit else step.skip_hint
                await message.answer(f"❌ 看不懂或不是真的日期，請寫 2021、2021-04 或 2021-04-01（年份 1900–2100）。{hint}")
                return
            item[step.key] = value
        elif step.kind == "lines":
            item[step.key] = [line.strip() for line in raw.splitlines() if line.strip()]
        else:
            try:
                item[step.key] = view.coerce_answer(step, raw)
            except ValueError as e:
                await message.answer(f"❌ {escape_tg(str(e) or '格式不對', 80)}，請重新輸入。", parse_mode="HTML")
                return
            if step.required and item[step.key] in ("", None):
                await message.answer("這一項必填，請輸入內容。")
                return
            if edit and step.key == "value" and view.is_history(data["field"]) \
                    and PERSON_HISTORY_FIELDS[data["field"]].split \
                    and str(item[step.key]) != str(edit.get("expected", {}).get("value") or "") \
                    and len(history_from_text(data["field"], str(item[step.key]), "")) > 1:
                await message.answer("修改時只能改成一個；要新增好幾個請用「新增」。請重新輸入。")
                return
    pair = view.PERIOD_PAIRS.get(data["field"])
    if pair and step.key == pair[1]:
        start_key, end_key, start_label, end_label = pair
        error = period_order_error(str(item.get(start_key) or ""), str(item.get(end_key) or ""),
                                   labels=(start_label, end_label))
        if error:
            unknown = "不知道離職時間就寫 ?。" if data["field"] == "Company" else ""
            sent = await message.answer(
                f"❌ {escape_tg(error)}。請重新輸入{end_label}的時間；{unknown}{start_label}打錯的話按「重新輸入{start_label}」。",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [_button(f"重新輸入{start_label}", "pp:back"), *CANCEL_ROW]
                ]),
                parse_mode="HTML",
            )
            # 之後只認這一則（重新輸入開始、取消）：原提問上的「略過」對職位等於改成現職，不該再用
            await _remember_prompt(state, sent)
            return
    if edit and raw is not None and step.key in edit.get("invalid", []):
        # 重新輸入過了：之後再回到這一步（重新輸入到職）可以略過
        edit["invalid"] = [key for key in edit["invalid"] if key != step.key]
        await state.update_data(edit=edit)
    await state.update_data(item=item, step=data["step"] + 1)
    await _ask_step(message, state)


async def _back_to_start(message: types.Message, state: FSMContext) -> None:
    """Handle 「重新輸入到職／入學」: go back to the start step.

    「重新輸入到職／入學」：問答回到開始那一步。

    When the end is earlier than the start, the wrong one is often the start just typed.

    結束早於開始時，錯的常是剛輸入的開始。
    """
    if await state.get_state() != PersonStates.add_step.state:
        await message.answer("⌛ 這個步驟已結束，請重新開始。")
        return
    data = await state.get_data()
    keys = [step.key for step in _steps(data)]
    pair = view.PERIOD_PAIRS.get(str(data.get("field")))
    if pair is None or pair[0] not in keys:
        raise _StaleButton
    if not await _remove_buttons(message):
        return
    await state.update_data(step=keys.index(pair[0]))
    await _ask_step(message, state)


@router.message(PersonStates.add_step, F.text)
async def process_add_text(message: types.Message, state: FSMContext) -> None:
    """Handle text typed while adding or editing an entry.

    處理新增或修改一筆時輸入的文字。

    For a choice step, the text is matched against each choice's value or button text; otherwise the user
    is asked to tap a button.

    選擇題會拿文字比對選項的值或按鈕文字，比對不到時請使用者點按鈕。

    Args:
        message: the message with the answer
            含回答的訊息
        state: the FSM context of the flow
            問答的 FSM 狀態
    """
    data = await state.get_data()
    step = _steps(data)[data["step"]]
    text = (message.text or "").strip()
    if step.kind == "choice":
        # 選擇題也接受打字：比對值或按鈕文字
        for value, label in step.choices:
            if text in (value, label) or text in label:
                await _store_answer(message, state, value)
                return
        await message.answer("請點上面的按鈕選一個。")
        return
    await _store_answer(message, state, text)


async def _answer_step_button(
    message: types.Message, state: FSMContext, note_service: NoteService, card_service: CardService, parts: list[str]
) -> None:
    """Handle the step buttons: choices, today / yesterday and skip; also "skip" when creating a person.

    處理問答的按鈕：選項、今天／昨天、略過；建立新的人時的「略過」。
    """
    current = await state.get_state()
    if current == PersonStates.create_context.state and parts[1] == "skip":
        if not await _remove_buttons(message):
            return
        await _create_person(message, state, note_service, card_service, context="")
        return
    if current != PersonStates.add_step.state:
        await message.answer("⌛ 這個步驟已結束，請重新開始。")
        return
    data = await state.get_data()
    step = _steps(data)[data["step"]]
    # 先解析按鈕，確定有效才拿掉按鈕：失效的按鈕不該讓這一步的其他按鈕跟著消失
    if parts[1] == "skip":
        answer = None
    else:
        choice = _arg(parts, 2)
        if choice.startswith("t"):
            if not choice[1:].isdigit():
                raise _StaleButton
            answer = view.today_choice(_today(), int(choice[1:]))
        else:
            answer = step.choices[_index_arg(parts, 2, len(step.choices))][0]
    if not await _remove_buttons(message):
        return
    await _store_answer(message, state, answer)


async def _save_item(
    message: types.Message, state: FSMContext, note_service: NoteService, card_service: CardService
) -> None:
    """Save the new entry, or the edited one (:func:`_save_item_edit`).

    儲存新增的一筆，或修改的一筆（``_save_item_edit``）。

    Each "ask next time" line attached to an interaction is saved as its own follow-up.

    互動紀錄附帶的「下次要問」各存成一筆待追蹤。
    """
    if await state.get_state() != PersonStates.add_confirm.state:
        await message.answer("⌛ 這個步驟已結束，請重新開始。")
        return
    data = await state.get_data()
    note_id, field_name = int(data["nid"]), str(data["field"])
    item = {k: v for k, v in dict(data["item"]).items() if not k.startswith("_")}
    if not await _remove_buttons(message):
        return
    if data.get("edit"):
        await _save_item_edit(message, state, note_service, card_service, note_id, field_name, data["edit"], item)
        return
    await state.clear()
    if field_name == "Interactions_JSON":
        warning = await note_service.run_action(note_id, "add_interaction", {"item": item})
        for line in data["item"].get("_followups") or []:
            warning = await note_service.run_action(note_id, "add_followup", {"item": {"item": line, "type": "ask"}})
    elif field_name == "Followups_JSON":
        warning = await note_service.run_action(note_id, "add_followup", {"item": item})
    elif view.is_history(field_name):
        warning = await note_service.run_action(note_id, "add_history", {"field": field_name, "item": item})
    else:
        warning = await note_service.run_action(note_id, "add_item", {"field": field_name, "item": item})
    await send_summary(message, card_service, note_id, prefix="✅ 已儲存。" + sync_suffix(warning))


async def _save_item_edit(
    message: types.Message,
    state: FSMContext,
    note_service: NoteService,
    card_service: CardService,
    note_id: int,
    field_name: str,
    edit: dict[str, Any],
    item: dict[str, object],
) -> None:
    """Write the edited entry (``edit_item``, §16); a failure is handled according to its cause.

    寫入修改的一筆（``edit_item``，§16）；失敗時依原因處理。

    - The entry was changed elsewhere or is gone: end this step, attach the text just typed, and ask the user
      to reopen the list (pressing save again cannot succeed).
    - The parameters do not match the backend (:class:`ActionContractError`, a programming error): end this
      step and log an error without asking the user to retry.
    - The card is gone or the list format is broken: end this step and explain (it must be fixed on the web
      or in Anki first).
    - Rejected (duplicates another entry, content does not fit the format): keep the answers and offer
      「重新修改」 to edit again from the first step (pressing save again gives the same result, so it is not
      offered).
    - Anki unreachable: stay in the confirm step so save can be pressed again.
    - Other errors: retrying does not help, so end this step and explain.

    If the write succeeded and only reading the summary failed, it still says the entry was updated.

    - 這一筆在別處被改過或不在了：結束這一步，附上剛才輸入的內容，請使用者重新打開清單（再按儲存也不會成功）。
    - 參數和後端對不上（:class:`ActionContractError`，程式錯誤）：結束這一步、記 error，不叫使用者重試。
    - 卡片不在、清單格式壞了：結束這一步並說明（要先在網頁或 Anki 處理）。
    - 被擋下（和另一筆重複、內容不合格式）：回答留著，提供「重新修改」從第一步再改（再按儲存結果一樣，所以不給）。
    - Anki 連不上：留在確認這一步，可以再按一次儲存。
    - 其他錯誤：重試也沒用，結束這一步並說明。

    寫入成功、只是讀摘要失敗時照樣說已更新。
    """
    index = int(edit["index"])
    try:
        warning = await note_service.run_action(note_id, "edit_item", {
            "field": field_name, "index": index, "fingerprint": str(edit["fingerprint"]),
            "values": {key: item.get(key) for key in ITEM_EDIT_KEYS[field_name]},
            "expected": dict(edit.get("expected") or {}),
        })
    except JsonItemChangedError as e:
        logger.info("人脈卡 note %s：修改 %s #%s 時那一筆已經變了: %s", note_id, field_name, index + 1, e)
        await state.clear()
        await _reply_item_changed(message, note_id, field_name,
                                  unsaved=view.preview_item(field_name, item, editing=True))
        return
    except ActionContractError as e:
        logger.error("人脈卡 note %s：修改 %s #%s 的參數和後端對不上: %s", note_id, field_name, index + 1, e)
        await state.clear()
        await message.answer("❌ 這次修改沒有儲存（程式內部錯誤，已記錄）。請重新打開清單再試。")
        return
    except (NoteNotFoundError, AnkiFieldCorruptedError) as e:
        logger.warning("人脈卡 note %s：修改 %s #%s 時卡片或清單讀不到: %s", note_id, field_name, index + 1, e)
        await state.clear()
        await _reply_error(message, e)
        return
    except InvalidNoteFieldsError as e:
        logger.info("人脈卡 note %s：修改 %s #%s 被擋下: %s", note_id, field_name, index + 1, e)
        await _reply_error(message, e)
        sent = await message.answer(
            "回答都還在：按「重新修改」從第一步再改一次（略過＝保留剛才的回答），不改了就按「取消」。",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_button("重新修改", "pp:redo"), *CANCEL_ROW]]),
        )
        await _remember_prompt(state, sent)
        return
    except AnkiConnectError as e:
        logger.warning("人脈卡 note %s：修改 %s #%s 寫入失敗（Anki 連不上）: %s", note_id, field_name, index + 1, e,
                       exc_info=e)
        await message.answer(ANKI_UNREACHABLE)
        sent = await message.answer(
            "回答都還在：要再試一次就按「儲存」，不改了就按「取消」。",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_button("儲存", "pp:save"), *CANCEL_ROW]]),
        )
        await _remember_prompt(state, sent)
        return
    except FluencyTidesError as e:
        logger.warning("人脈卡 note %s：修改 %s #%s 寫入失敗: %s", note_id, field_name, index + 1, e)
        await state.clear()
        await _reply_error(message, e)
        return
    await state.clear()
    prefix = f"✅ 已修改這一筆{view.list_title(field_name)}。" + sync_suffix(warning)
    try:
        await send_summary(message, card_service, note_id, prefix=prefix)
    except (FluencyTidesError, AnkiConnectError) as e:
        logger.warning("人脈卡 note %s：已更新 %s，但讀摘要失敗: %s", note_id, field_name, e)
        await message.answer(prefix + "\n（摘要暫時讀不到，稍後用 /p 再看。）", parse_mode="HTML")


async def _redo_item_edit(message: types.Message, state: FSMContext) -> None:
    """Handle 「重新修改」: after an edit is rejected, go back to the first step.

    「重新修改」：修改被擋下後回到第一步。

    The previous answers are kept (skipping keeps the answer just given).

    剛才的回答留著（略過＝保留剛才的回答）。
    """
    data = await state.get_data()
    if await state.get_state() != PersonStates.add_confirm.state or not data.get("edit"):
        await message.answer("⌛ 這個步驟已結束，請重新開始。")
        return
    if not await _remove_buttons(message):
        return
    await state.set_state(PersonStates.add_step)
    await state.update_data(step=0)
    await _ask_step(message, state)


# =============================================================================
# 改資料（一般欄位）
# =============================================================================


async def _send_edit_groups(message: types.Message, note_id: int) -> None:
    rows = [[_button(name, f"pp:eg:{note_id}:{i}")] for i, (name, _) in enumerate(view.FIELD_GROUPS)]
    rows.append([_button("回摘要", f"pp:s:{note_id}")])
    await message.answer("要改哪一類？", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


async def _send_edit_fields(message: types.Message, note_id: int, group_index: int) -> None:
    _, names = view.FIELD_GROUPS[group_index]
    buttons = [_button(view.field_title(name), f"pp:ef:{note_id}:{view.EDITABLE_FIELDS.index(name)}") for name in names]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([_button("回上一層", f"pp:edit:{note_id}")])
    await message.answer("要改哪一個欄位？", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


async def _start_edit(
    message: types.Message, state: FSMContext, card_service: CardService, note_id: int, field_name: str
) -> None:
    """Start editing a text field: show its current content and wait for the user's input.

    改一個文字欄位：顯示目前的內容，等使用者輸入。

    A "hide / show on card" button is attached; pressing it does not affect this edit.

    附「在卡面隱藏／顯示」（按了不影響這次修改）。
    """
    loaded = await _load_with_tags(card_service, note_id)
    if loaded is None:
        await message.answer(CARD_NOT_FOUND)
        return
    fields, _, tags = loaded
    current = fields.get(field_name, "")
    hidden = field_name in hidden_text_fields(tags)
    await state.clear()
    await state.set_state(PersonStates.edit_value)
    await state.update_data(nid=note_id, field=field_name)
    info = PersonCreateParams.model_fields[field_name]
    hint = f"\n<i>{escape_tg(info.description, 120)}</i>" if info.description else ""
    shown = anki_field_to_tg_text(current, 600) if current else "（空白）"
    first = [_hide_toggle(note_id, field_name, hidden)] if view.is_hideable_field(field_name) else []
    if field_name == "Display_Name":
        hint += "\n<i>在卡面隱藏的是整個名字區（各語言的名字、讀音、敬稱、名字記法）。</i>"
    await message.answer(
        f"<b>{escape_tg(view.field_title(field_name))}</b>{'（目前在卡面隱藏）' if hidden else ''}{hint}\n\n"
        f"目前：{shown}\n\n輸入新的內容（輸入「清空」清除）：",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[*first, *CANCEL_ROW]]),
        parse_mode="HTML",
    )


@router.message(PersonStates.edit_value, F.text)
async def process_edit_value(
    message: types.Message, state: FSMContext, note_service: NoteService, card_service: CardService
) -> None:
    """Handle the new value typed in "edit data".

    處理改資料時輸入的內容。

    「清空」 clears the field (not allowed for ``Display_Name``). Single-line fields are validated and
    normalized like on creation; for a multi-line text section that already has content, the user is asked
    whether to replace it or append.

    「清空」會清除欄位（``Display_Name`` 不可）。單行欄位與建立時同樣驗證並整理寫法；文字區段且原本有內容時，
    問要取代還是接在後面。

    Args:
        message: the message with the new value
            含新內容的訊息
        state: the FSM context holding the field being edited
            記著正在改哪個欄位的 FSM 狀態
        note_service: the note service used for writes
            寫入用的筆記服務
        card_service: the card service
            卡片服務
    """
    data = await state.get_data()
    field_name = str(data["field"])
    text = (message.text or "").strip()
    value = "" if text == "清空" else text
    if value and not view.is_multiline(field_name):
        try:
            # 格式檢查與建立時相同（日期等）；稱呼以外的欄位搭配假的稱呼。存整理過的寫法（例如生日 3/15 → --03-15）
            validated = PersonCreateParams.model_validate({"Display_Name": "x", field_name: value})
            value = str(getattr(validated, field_name))
        except ValidationError as e:
            detail = str(e.errors()[0].get("msg", ""))
            await message.answer(f"❌ 格式不對：{escape_tg(detail, 120)}，請重新輸入。", parse_mode="HTML")
            return
    if field_name == "Display_Name" and not value:
        await message.answer("稱呼不能是空的，請重新輸入。")
        return
    loaded = await _load(card_service, int(data["nid"]))
    current = loaded[0].get(field_name, "") if loaded else ""
    await state.update_data(value=value)
    if value and view.is_multiline(field_name) and current.strip():
        await state.set_state(PersonStates.edit_mode)
        sent = await message.answer(
            "要取代原本的內容，還是接在後面？",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [_button("取代", "pp:em:r"), _button("接在後面", "pp:em:a")], CANCEL_ROW,
            ]),
        )
        await _remember_prompt(state, sent)
        return
    await _finish_edit(message, state, note_service, card_service, append=False)


async def _finish_edit(
    message: types.Message, state: FSMContext, note_service: NoteService, card_service: CardService, *, append: bool
) -> None:
    """Write the edited field, replacing or appending to the current content, then send the summary.

    寫入改好的欄位（取代或接在原本內容後面），再送出摘要。
    """
    current_state = await state.get_state()
    if current_state not in (PersonStates.edit_value.state, PersonStates.edit_mode.state):
        await message.answer("⌛ 這個步驟已結束，請重新開始。")
        return
    data = await state.get_data()
    await state.clear()
    note_id, field_name, value = int(data["nid"]), str(data["field"]), str(data.get("value", ""))
    new_value = view.text_to_field_html(value)
    if append:
        loaded = await _load(card_service, note_id)
        current = loaded[0].get(field_name, "") if loaded else ""
        new_value = append_field_html(current, new_value)
    result = await note_service.update_fields(HANDLER_NAME, note_id, {field_name: new_value})
    await send_summary(message, card_service, note_id,
                       prefix=f"✅ 已更新「{escape_tg(view.field_title(field_name))}」。" +
                       sync_suffix(result.get("sync_warning")))  # type: ignore[arg-type]


# =============================================================================
# 照片
# =============================================================================


async def _start_photo(message: types.Message, state: FSMContext, note_id: int) -> None:
    await state.clear()
    await state.set_state(PersonStates.waiting_photo)
    await state.update_data(nid=note_id)
    await message.answer(
        "傳一張照片（會放在卡面的頭像；要練認人可以在卡面隱藏）：",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [_button("移除照片", f"pp:phrm:{note_id}"), _button("在卡面隱藏／顯示", f"pp:pfm:{note_id}")],
            CANCEL_ROW,
        ]),
    )


@router.message(PersonStates.waiting_photo, F.photo)
async def process_photo(
    message: types.Message,
    state: FSMContext,
    note_service: NoteService,
    card_service: CardService,
    anki_client: AnkiClient,
) -> None:
    """Handle a received photo: store it in Anki media, then set it as this person's photo.

    收到照片：存進 Anki 媒體，再設成這個人的照片。

    A Telegram or I/O failure keeps the state so the photo can be sent again; service and Anki errors end
    the flow.

    Telegram 或 I/O 失敗時保留狀態，可以再傳一次；服務層與 Anki 的錯誤會結束流程。

    Args:
        message: the message with the photo
            含照片的訊息
        state: the FSM context holding the person
            記著是哪個人的 FSM 狀態
        note_service: the note service used for writes
            寫入用的筆記服務
        card_service: the card service
            卡片服務
        anki_client: the AnkiConnect client used to store the media file
            存媒體檔用的 AnkiConnect 客戶端
    """
    data = await state.get_data()
    note_id = int(data["nid"])
    status = await message.reply("⏳ 處理照片中…")
    try:
        bot = message.bot
        photo = message.photo[-1] if message.photo else None
        file = await bot.get_file(photo.file_id) if bot and photo else None
        if not bot or not file or not file.file_path:
            await status.edit_text("❌ 照片下載失敗，請再傳一次。")
            return
        buffer = BytesIO()
        await bot.download_file(file.file_path, buffer)
        loaded = await _load(card_service, note_id)
        card_id = (loaded[0].get("Card_ID") if loaded else "") or str(note_id)
        filename = f"person_{card_id}_{clock.now().strftime('%Y%m%d_%H%M%S')}.jpg"
        await anki_client.store_media_file(
            params=AnkiStoreMediaParams(filename=filename, data=base64.b64encode(buffer.getvalue()).decode("ascii"))
        )
        warning = await note_service.run_action(note_id, "set_photo", {"filename": filename})
        await state.clear()
        await status.delete()
        await send_summary(message, card_service, note_id, prefix="✅ 已更新照片。" + sync_suffix(warning))
    except (TelegramAPIError, IOError) as e:
        logger.error("人脈卡照片處理失敗: %s", e)
        await status.edit_text(f"❌ 照片處理失敗：{error_detail(e)}\n請再傳一次。", parse_mode="HTML")
    except (FluencyTidesError, AnkiConnectError) as e:
        await state.clear()
        await _reply_error(message, e)


# =============================================================================
# 用一段話記錄（LLM 整理，勾選後才寫入）
# =============================================================================


async def _start_ingest(message: types.Message, state: FSMContext, card_service: CardService, note_id: int) -> None:
    loaded = await _load(card_service, note_id)
    if loaded is None:
        await message.answer(CARD_NOT_FOUND)
        return
    await state.clear()
    await state.set_state(PersonStates.ingest_text)
    await state.update_data(nid=note_id)
    name = escape_tg(ingest_service.plain_text(loaded[0].get("Display_Name", ""), 40)) or "他"
    await message.answer(
        f"剛剛和 <b>{name}</b> 聊了什麼？打一段話，隨意寫就好：\n"
        "聊了哪些話題、他的近況、答應了什麼、下次要問什麼、新知道的興趣或家人…\n\n"
        "<i>整理好會先給你看，勾選後才會寫入。</i>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[CANCEL_ROW]),
        parse_mode="HTML",
    )


@router.message(PersonStates.ingest_text, F.text)
async def process_ingest_text(message: types.Message, state: FSMContext, card_service: CardService) -> None:
    """Handle the typed paragraph of "record in a paragraph".

    用一段話記錄：處理收到的文字。

    Args:
        message: the message with the paragraph
            含那段話的訊息
        state: the FSM context holding the person
            記著是哪個人的 FSM 狀態
        card_service: the card service
            卡片服務
    """
    text = (message.text or "").strip()
    if not text:
        await message.answer("請輸入一段話。")
        return
    status = await message.reply("⏳ 整理中…")
    await _run_ingest(message, status, state, card_service, text)


@router.message(PersonStates.ingest_text, F.voice)
async def reject_ingest_voice(message: types.Message) -> None:
    """Ask for typed text when a voice message arrives while recording in a paragraph.

    用一段話記錄時收到語音：請使用者改用打字。

    Voice is only used for language practice (recording evaluation), not as an input method
    (docs/wip/recording_eval_settings_FEAT_2026-11-26.md D6). The state is kept, so the user can type right away.

    語音只用來練語言（錄音評分），不當成輸入方式（docs/wip/recording_eval_settings_FEAT_2026-11-26.md D6）。
    狀態保留，使用者可以直接改用打字。

    Args:
        message: the voice message
            語音訊息
    """
    await message.reply("這裡只收文字，請用打字輸入剛剛聊了什麼。")


async def _run_ingest(
    message: types.Message, status: types.Message, state: FSMContext, card_service: CardService, text: str
) -> None:
    """Ask the LLM to organize the text, then list the proposals for the user to select.

    請 LLM 整理，列出建議讓使用者勾選。

    When the LLM fails or Anki is temporarily unreachable, the state is kept so the user can simply send
    again. When the card is gone or the prompt template is broken (resending cannot help), the state is
    cleared.

    LLM 失敗或暫時連不上 Anki 時保留狀態，可以直接再傳一次；卡片不在或提示詞模板有誤（重傳也沒用）時清除狀態。
    """
    note_id = int((await state.get_data())["nid"])
    try:
        loaded = await _load(card_service, note_id)
    except NoteNotFoundError:
        loaded = None
    except AnkiConnectError as e:
        # 暫時連不上 Anki：保留狀態，連上後直接再傳即可
        await status.delete()
        await _reply_error(message, e)
        return
    if loaded is None:
        await state.clear()
        await status.edit_text(CARD_NOT_FOUND)
        return
    fields, lists = loaded
    try:
        result = await ingest_service.ingest(fields, lists, text, _today())
    except TemplateEngineError:
        # 程式或部署錯誤：重傳也沒用
        logger.exception("人脈卡整理：提示詞模板有誤（note %s）", note_id)
        await state.clear()
        await status.edit_text("❌ 系統錯誤（提示詞模板），重傳也沒有用，請通知管理員查看伺服器日誌。")
        return
    except (LLMServiceError, LLMGenerationError) as e:
        logger.warning("人脈卡整理失敗（note %s）: %s", note_id, e)
        await status.edit_text(_ingest_failure(e), parse_mode="HTML")
        return
    proposals = [
        {"kind": p.kind, "data": p.data} for p in ingest_service.proposals_from(result, fields, lists, _today())
    ]
    if not proposals:
        await status.edit_text("這段話裡沒有整理出可以記下的內容。可以再說具體一點後重傳，或按取消。",
                               reply_markup=InlineKeyboardMarkup(inline_keyboard=[CANCEL_ROW]))
        return
    # 一則訊息放不下的建議不列出、也不提供勾選：沒給使用者看過的不寫入
    shown = view.fitting_count(proposals)
    overflow = len(proposals) - shown
    if overflow:
        logger.info("人脈卡整理：%d 項建議放不下預覽，未列出（note %s）", overflow, note_id)
    proposals = proposals[:shown]
    await state.set_state(PersonStates.ingest_confirm)
    await state.update_data(proposals=proposals, selected=[True] * len(proposals), saved=[], overflow=overflow)
    await status.delete()
    text, keyboard = _proposal_view(await state.get_data())
    sent = await message.answer(text, reply_markup=keyboard, parse_mode="HTML")
    await _remember_prompt(state, sent)


def _ingest_failure(error: LLMServiceError | LLMGenerationError) -> str:
    """Return the message shown to the user when organizing a paragraph fails.

    回傳整理一段話失敗時給使用者的訊息。
    """
    return _llm_failure(error, task="整理", setting=ingest_service.INGEST_ROUTE.description, retry="再傳")


def _llm_failure(error: LLMServiceError | LLMGenerationError, *, task: str, setting: str, retry: str) -> str:
    """Return the message shown to the user when the LLM fails, with a next step for each cause.

    回傳 LLM 失敗時給使用者的訊息：依原因給下一步。

    Args:
        error: the LLM error
            LLM 的錯誤
        task: what failed (for example 「整理」)
            做什麼失敗（例如「整理」）
        setting: the route key's description (the name shown in ``/setconfig``)
            用途鍵的說明（``/setconfig`` 上看到的名稱）
        retry: the retry action (「再傳」, 「再按」)
            重試的動作（「再傳」「再按」）

    Returns:
        the message in Telegram HTML
        Telegram HTML 格式的訊息
    """
    detail = error_detail(error.message)
    change = f"用 /setconfig 替「{setting}」換一個模型"
    if isinstance(error, LLMQuotaError):
        return f"❌ LLM 額度用完或太頻繁：{detail}\n請稍後{retry}，或{change}。"
    if isinstance(error, LLMRefusalError):
        return f"❌ 模型拒絕處理這段內容：{detail}\n可以換個說法{retry}，或{change}。"
    if isinstance(error, LLMGenerationError):
        return f"❌ {task}失敗：{detail}\n直接{retry}一次即可。"
    kind = getattr(error, "kind", None)
    if kind is FailureKind.CONFIG:
        # 金鑰、模型名、端點有誤：再試也一樣，要改設定
        return f"❌ 「{setting}」的模型設定有誤：{detail}\n請{change}，或檢查它的設定。"
    if kind is FailureKind.REJECTED:
        return f"❌ 模型不接受這個請求：{detail}\n請{change}。"
    if kind is not None and kind.retryable:
        return f"❌ LLM 服務暫時連不上或沒有回應：{detail}\n請稍後{retry}；一直失敗的話，{change}。"
    return f"❌ {task}失敗：{detail}\n請{retry}一次；一直失敗的話，{change}或檢查它的設定。"


# =============================================================================
# AI 分析與話題（不寫入，只回覆）
# =============================================================================


async def _send_topics(message: types.Message, card_service: CardService, note_id: int) -> None:
    """Ask the LLM to analyze this person from a counselor's perspective and suggest topics.

    請 LLM 以諮商師的角度分析這個人並推薦話題。

    Names are masked before sending and restored in the reply.

    名字遮起來送出，回來再換回。
    """
    status = await message.answer("⏳ 分析中…（約需半分鐘）")
    try:
        # 讀卡片、決定內文遮不遮名字：和網頁 API 共用（topics_service.prepare）
        request = await topics_service.prepare(card_service, note_id)
    except NoteNotFoundError:
        request = None
    except AnkiConnectError as e:
        await status.delete()
        await _reply_error(message, e)
        return
    if request is None:
        await status.edit_text(CARD_NOT_FOUND)
        return
    fields, masked = request.fields, request.masked
    try:
        result = await request.suggest(_today())
    except TemplateEngineError:
        logger.exception("人脈卡話題：提示詞模板有誤（note %s）", note_id)
        await status.edit_text("❌ 系統錯誤（提示詞模板），重試也沒有用，請通知管理員查看伺服器日誌。")
        return
    except (LLMServiceError, LLMGenerationError) as e:
        logger.warning("人脈卡話題失敗（note %s）: %s", note_id, e)
        await status.edit_text(
            _llm_failure(e, task="分析", setting=topics_service.TOPICS_ROUTE.description, retry="再按"),
            reply_markup=_topics_keyboard(note_id, masked),
            parse_mode="HTML",
        )
        return
    await status.edit_text(
        view.topics_text(fields, result), reply_markup=_topics_keyboard(note_id, masked), parse_mode="HTML"
    )


def _topics_keyboard(note_id: int, masked: bool) -> InlineKeyboardMarkup:
    """Return the topics buttons: think again, back to summary, and the name-masking toggle for the text.

    回傳話題的按鈕：再想一次、回摘要，以及內文遮名字的開關（按了切換）。
    """
    toggle = (_button("內文名字：遮（按此改成不遮）", f"pp:mask:{note_id}:off") if masked
              else _button("內文名字：不遮（按此改成遮）", f"pp:mask:{note_id}:on"))
    return InlineKeyboardMarkup(inline_keyboard=[
        [_button("再想一次", f"pp:topic:{note_id}"), _button("回摘要", f"pp:s:{note_id}")],
        [toggle],
    ])


async def _set_text_mask(
    message: types.Message,
    note_service: NoteService,
    card_service: CardService,
    note_id: int,
    masked: bool,
    *,
    from_button: bool = True,
) -> None:
    """Toggle name masking in the text with the ``text_unmasked`` card switch, then sync.

    以卡面開關 ``text_unmasked`` 切換內文遮名字，並同步。

    The switch is the handler's ``set_toggle`` action, shared with the web (card_face_deep_links plan D4); it keeps
    the tag (:data:`TEXT_UNMASKED_TAG`) to itself and does not change the note type.

    開關是 handler 的 ``set_toggle`` 動作，和網頁共用（card_face_deep_links 計畫書 D4）；標籤
    （``TEXT_UNMASKED_TAG``）由它處理，不改筆記類型。

    Args:
        message: the message to reply to (and, from a button, whose buttons are updated)
            回覆的訊息（從按鈕切換時也更新它的按鈕）
        note_service: the note service; the switch and the sync go through it
            筆記服務；切換與同步經過它
        card_service: the card service
            卡片服務
        note_id: the person's note ID
            人脈卡的筆記 ID
        masked: whether names in the text should be masked
            內文是否要遮名字
        from_button: toggled from the topics message's button (that message's buttons are updated);
            ``False`` for the toggle icon on the card face (deep link)
            從分析結果的按鈕切換（更新那則訊息的按鈕）；卡面的開關圖示（深連結）為 ``False``
    """
    loaded = await _load(card_service, note_id)
    if loaded is None:
        await message.answer(CARD_NOT_FOUND)
        return
    # 開關是「不遮」：遮名字＝關掉它
    warning = await note_service.run_action(note_id, SET_TOGGLE, {"name": "text_unmasked", "on": not masked})
    # 按鈕已經是切換後的樣子（連點的第二下）：已處理過，不再回覆一次
    if from_button and not await _edit_buttons(message, _topics_keyboard(note_id, masked)):
        return
    await message.answer(
        ("已改成：送給 AI 的內文遮名字（預設）。" if masked
         else "已改成：送給 AI 的內文不遮名字（姓名欄位照樣不送）。")
        + "下次分析時生效。" + sync_suffix(warning)
    )


def _proposal_view(data: dict[str, object]) -> tuple[str, InlineKeyboardMarkup]:
    """Build the proposal preview and its buttons from the FSM data (saved proposals are marked 「已存」).

    依 FSM 資料畫出預覽與按鈕（已儲存的項目標「已存」）。
    """
    proposals = list(data["proposals"])  # type: ignore[call-overload]
    selected = [bool(x) for x in data["selected"]]  # type: ignore[attr-defined]
    saved = frozenset(int(i) for i in data.get("saved") or [])  # type: ignore[attr-defined]
    text = view.ingest_preview(proposals, selected, saved=saved, overflow=int(data.get("overflow") or 0))  # type: ignore[call-overload]
    marks = [view.SAVED if i in saved else (view.CHECKED if chosen else "") for i, chosen in enumerate(selected)]
    toggles = [_button(f"{mark} {i + 1}".strip(), f"pp:ig:{i}") for i, mark in enumerate(marks)]
    rows = [toggles[i:i + 5] for i in range(0, len(toggles), 5)]
    rows.append([_button("儲存勾選的", "pp:igsave"), *CANCEL_ROW])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


async def _toggle_proposal(message: types.Message, state: FSMContext, index: int) -> None:
    if await state.get_state() != PersonStates.ingest_confirm.state:
        await message.answer("⌛ 這個步驟已結束，請重新開始。")
        return
    data = await state.get_data()
    selected = [bool(x) for x in data["selected"]]
    if index >= len(selected):
        raise _StaleButton
    if index in (data.get("saved") or []):
        await message.answer(f"第 {index + 1} 項已經存了。")
        return
    selected[index] = not selected[index]
    await state.update_data(selected=selected)
    text, keyboard = _proposal_view(await state.get_data())
    await message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")


async def _save_proposals(
    message: types.Message, state: FSMContext, note_service: NoteService, card_service: CardService
) -> None:
    """Write the selected proposals.

    寫入勾選的建議。

    The writing itself is ``person_profile_ingest.apply_proposals`` (shared with the web): each proposal with its
    own action, text fields combined into one ``update_fields``. When it fails midway, the state is kept and the
    written proposals are recorded (marked 「已存」 in the preview), so pressing save again writes only the rest
    without duplicating.

    寫入本身是 ``person_profile_ingest.apply_proposals``（與網頁共用）：各項以自己的動作寫入，文字欄位合成一次
    ``update_fields``。中途失敗時保留狀態並記下已寫入的項目（預覽標「已存」），再按一次儲存只補存其他的，
    不會重複寫入。
    """
    if await state.get_state() != PersonStates.ingest_confirm.state:
        await message.answer("⌛ 這個步驟已結束，請重新開始。")
        return
    data = await state.get_data()
    if data.get("saving"):
        await message.answer("⏳ 儲存中，請稍候。")
        return
    note_id = int(data["nid"])
    proposals = list(data["proposals"])
    saved = {int(i) for i in data.get("saved") or []}
    pending = [i for i, chosen in enumerate(data["selected"]) if chosen and i not in saved]
    if not pending and not saved:
        await message.answer("沒有勾選任何項目；要放棄請按取消。")
        return
    await state.update_data(saving=True)
    warning: str | None = None
    try:
        warning = await ingest_service.apply_proposals(note_service, card_service, note_id, proposals, pending, saved)
    except (FluencyTidesError, AnkiConnectError) as e:
        await state.update_data(saved=sorted(saved), saving=False)
        logger.error("人脈卡整理：寫入中斷（note %s，已寫 %d/%d 項）: %s", note_id, len(saved), len(saved) + len(pending), e)
        text, keyboard = _proposal_view(await state.get_data())
        try:
            await message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
        except TelegramBadRequest as edit_error:
            # 第一項就失敗時預覽沒有變（message is not modified）；改不了預覽也一樣：照樣要告訴使用者還沒存
            if not is_not_modified(edit_error):
                logger.warning("人脈卡整理：更新預覽失敗（訊息 %s）", message.message_id, exc_info=True)
        reason = error_detail(e.message if isinstance(e, FluencyTidesError) else e)
        await message.answer(
            f"❌ 已記下 {len(saved)} 項，其餘還沒存：{reason}\n再按一次「儲存勾選的」只會補存還沒存的項目。",
            parse_mode="HTML",
        )
        return
    except BaseException:
        # 程式錯誤交給全域處理；先記下已寫入的，免得狀態卡在「儲存中」或之後重複寫入
        await state.update_data(saved=sorted(saved), saving=False)
        raise
    await state.clear()
    # 已經寫入了：拿不掉按鈕也照樣回覆結果（不然使用者以為沒存到而重做）
    await _remove_buttons_quietly(message)
    prefix = f"✅ 已記下 {len(saved)} 項。" + sync_suffix(warning)
    try:
        await send_summary(message, card_service, note_id, prefix=prefix)
    except (FluencyTidesError, AnkiConnectError) as e:
        # 已經寫入了，只是讀不到摘要：不要讓使用者以為沒存到
        logger.warning("人脈卡整理：已寫入，但讀摘要失敗（note %s）: %s", note_id, e)
        await message.answer(prefix + "\n（摘要暫時讀不到，稍後用 /p 再看。）", parse_mode="HTML")


# =============================================================================
# 建立新的人（/newcard → 人脈卡、/p 找不到時）
# =============================================================================


async def start_person_create(message: types.Message, state: FSMContext, *, name: str | None = None) -> None:
    """Start creating a person: ask the display name (skipped when known) and where you met.

    開始建立一個人：問稱呼（已知時跳過）與認識場合。

    Args:
        message: the message to reply to
            回覆的訊息
        state: the FSM context; cleared first
            FSM 狀態，會先清除
        name: the display name, when already known (for example from a failed ``/p`` search)
            已知的稱呼（例如 ``/p`` 找不到時的名字）
    """
    await state.clear()
    if name:
        await state.set_state(PersonStates.create_context)
        await state.update_data(name=name)
        await _ask_context(message, state, name)
        return
    await state.set_state(PersonStates.create_name)
    await message.answer(
        "<b>人脈卡</b>\n\n他的稱呼是？（例如「田中さん」）",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[CANCEL_ROW]),
        parse_mode="HTML",
    )


async def _ask_context(message: types.Message, state: FSMContext, name: str) -> None:
    sent = await message.answer(
        f"在哪裡認識「{escape_tg(name, 40)}」的？（例如「Geekly 面談」）",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_button("略過", "pp:skip"), *CANCEL_ROW]]),
        parse_mode="HTML",
    )
    await _remember_prompt(state, sent)


@router.message(PersonStates.create_name, F.text)
async def process_create_name(message: types.Message, state: FSMContext) -> None:
    """Handle the display name typed when creating a person, then ask where you met.

    處理建立新的人時輸入的稱呼，接著問認識場合。

    Args:
        message: the message with the name
            含稱呼的訊息
        state: the FSM context of the creation flow
            建立流程的 FSM 狀態
    """
    name = (message.text or "").strip()
    if not name:
        await message.answer("請輸入稱呼。")
        return
    await state.set_state(PersonStates.create_context)
    await state.update_data(name=name)
    await _ask_context(message, state, name)


@router.message(PersonStates.create_context, F.text)
async def process_create_context(
    message: types.Message, state: FSMContext, note_service: NoteService, card_service: CardService
) -> None:
    """Handle where you met, typed when creating a person, then create the person.

    處理建立新的人時輸入的認識場合，接著建立這個人。

    Args:
        message: the message with where you met
            含認識場合的訊息
        state: the FSM context of the creation flow
            建立流程的 FSM 狀態
        note_service: the note service used to create the note
            建立筆記用的筆記服務
        card_service: the card service
            卡片服務
    """
    try:
        await _create_person(message, state, note_service, card_service, context=(message.text or "").strip())
    except (FluencyTidesError, AnkiConnectError) as e:
        await _reply_error(message, e)


async def _create_person(
    message: types.Message,
    state: FSMContext,
    note_service: NoteService,
    card_service: CardService,
    *,
    context: str,
) -> None:
    """Create the person and reply with the summary; when where you met is given, the met date is today.

    建立並回覆摘要；有認識場合時認識日期記為今天。
    """
    data = await state.get_data()
    await state.clear()
    params = {"Display_Name": str(data.get("name", "")), "Met_Where": context}
    if context:
        params["Met_Date"] = _today().isoformat()
    result = await note_service.create(HANDLER_NAME, deck=PERSON_DECK, note_type=PERSON_NOTE_TYPE, params=params)
    note_id = int(result["note_ids"][0])  # type: ignore[index]
    await send_summary(
        message, card_service, note_id,
        prefix=f"✅ 已建立，放在 <code>{PERSON_DECK}</code> 牌組。" + sync_suffix(result.get("sync_warning")),  # type: ignore[arg-type]
    )
