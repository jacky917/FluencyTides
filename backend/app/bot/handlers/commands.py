"""Telegram Bot command handler module.

Telegram Bot 命令處理模組。

Handles ``/start`` (with its deep links), ``/help``, and ``/sync``. The deep links of ``/start`` cover these workflows:

- Workflow B: /start rec-{FieldName}-{Index}-{Card_ID} — start the recording evaluation flow
- Workflow C: /start del-{FieldName}-{Index}-{Card_ID} — delete a specific JSON entry
- /start addaudio-{FieldName}-{Index}-{Card_ID} — upload an existing audio file
- /start amenu-{FieldName}-{Index}-{Card_ID} — the more menu of an avatar row (upload, delete a clip)
- Person-card links (pview, padd, …) — handed to ``person_profile.handle_person_link``

Workflow A (/newcard, card creation) lives in ``newcard_menu.py``.

處理 ``/start``（含 Deep Link）、``/help`` 與 ``/sync``。``/start`` 的 Deep Link 涵蓋以下工作流：

- Workflow B: /start rec-{FieldName}-{Index}-{Card_ID} — 啟動錄音評分流程
- Workflow C: /start del-{FieldName}-{Index}-{Card_ID} — 刪除特定 JSON 條目
- /start addaudio-{FieldName}-{Index}-{Card_ID} — 上傳現成音檔
- /start amenu-{FieldName}-{Index}-{Card_ID} — 頭像列的「⋯」選單（上傳、刪除一段語音）
- 人脈卡連結（pview、padd…）— 交給 ``person_profile.handle_person_link``

Workflow A（/newcard 新增卡片）在 ``newcard_menu.py``。
"""

import json
import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING
import pydantic
from sqlalchemy.exc import SQLAlchemyError
from app.infrastructure.anki.search import field_term
from app.core.exceptions import FluencyTidesError

if TYPE_CHECKING:
    from app.services.card_service import CardService
    from app.services.note_service import NoteService

from aiogram import Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from app.bot.state import UserState, UserStateManager
from app.bot.utils.deep_link_parser import DeepLinkParser
from app.bot.utils.formatting import anki_field_to_tg_text, escape_tg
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
    HandlerOperationUnsupportedError,
    InvalidNoteFieldsError,
    JsonItemChangedError,
    JsonListEmptyError,
    RelationSyncNeedsForceError,
    RelationSyncRefusedError,
)
from app.services.task_handlers.shared import speaking_actions
from app.schemas.tg.deep_link import (
    DeleteEntryAction,
    GenerateCardAction,
    PersonLinkAction,
    RecordAudioAction,
    AddAudioAction,
    AudioManageAction,
    TTSAudioAction,
    AudioMenuAction,
)
from app.core.config import settings
from app.infrastructure.anki.client import AnkiActionError, AnkiClient, AnkiConnectError
from app.schemas.anki import AnkiNote, AnkiNoteOptions
from app.schemas.speaking import NewCardPayload, ReferenceItem
from app.services.relation_service import RelationService
logger = logging.getLogger(__name__)

router = Router(name="commands_router")

# 刪除連結指向的那一筆已不存在（多半是卡片畫面還沒更新）
_ENTRY_GONE = "❌ 這筆資料已不存在（卡片畫面可能還沒更新），請在 Anki 同步後再看。"


@router.message(CommandStart())
async def command_start_handler(
    message: Message,
    anki_client: AnkiClient,
    user_state_manager: UserStateManager,
    card_service: "CardService",
    state: FSMContext | None = None,
    note_service: "NoteService | None" = None,
) -> None:
    """Handle the /start command and its deep link logic.

    處理 /start 指令與 Deep Link 邏輯。

    Dispatches to different workflows by payload prefix:

    - rec-{FieldName}-{Index}-{Card_ID}: Workflow B, start recording
    - del-{FieldName}-{Index}-{Card_ID}: Workflow C, delete an entry
    - addaudio-{FieldName}-{Index}-{Card_ID}: upload an existing audio file
    - amenu-{FieldName}-{Index}-{Card_ID}: the more menu of an avatar row, handled by ``audio_menu.start_audio_manage``
    - aud-{FieldName}-{Index}-{Card_ID}: one clip's menu (old card faces), handled by ``audio_menu.start_audio_menu``
    - person-card prefixes (pview, padd, …): handled by ``person_profile.handle_person_link``
    - ttsaudio-{FieldName}-{Index}-{Card_ID}: AI voice, handled by ``tts.start_tts``
    - gen_…: reply that the feature is not available yet
    - no payload: generic welcome message

    An unrecognized payload gets a reply asking the user to tap the Anki button again.

    根據 payload 前綴分派到不同工作流：

    - rec-{FieldName}-{Index}-{Card_ID}: Workflow B 啟動錄音
    - del-{FieldName}-{Index}-{Card_ID}: Workflow C 刪除條目
    - addaudio-{FieldName}-{Index}-{Card_ID}: 上傳現成音檔
    - amenu-{FieldName}-{Index}-{Card_ID}: 頭像列的「⋯」選單，交給 ``audio_menu.start_audio_manage``
    - aud-{FieldName}-{Index}-{Card_ID}: 一段語音的選單（舊卡面），交給 ``audio_menu.start_audio_menu``
    - 人脈卡前綴（pview、padd…）: 交給 ``person_profile.handle_person_link``
    - ttsaudio-{FieldName}-{Index}-{Card_ID}: AI 語音，交給 ``tts.start_tts``
    - gen_…: 回覆功能尚未開放
    - 無 payload: 一般歡迎訊息

    無法辨識的 payload 會回覆請使用者回 Anki 重新點按鈕。

    Args:
        message: the Telegram message
            Telegram 訊息物件
        anki_client: the injected AnkiConnect client
            注入的 AnkiClient
        user_state_manager: the injected user state manager
            注入的使用者狀態管理器
        card_service: the injected card service, used for person-card links
            注入的 CardService，供人脈卡連結使用
        state: the aiogram FSM context, needed by person-card links; without it they are refused
            aiogram FSM 上下文，人脈卡連結需要它；沒有時拒絕處理
        note_service: the injected note service, needed by delete and person-card links; without it they are
            refused
            注入的筆記服務，刪除與人脈卡連結需要它；沒有時拒絕處理
    """
    args = message.text.split()[1:] if message.text else []

    if not args:
        # 一般 /start
        await message.answer(
            f"👋 歡迎使用 FluencyTides Bot！\n\n"
            f"請使用 /newcard 指令開啟選單，"
            f"來新增單字、對話或外語糾錯卡片。\n\n"
            f"💡 <i>您可以隨時輸入 /help 了解更多。</i>",
            parse_mode="HTML"
        )
        return

    payload = args[0]
    logger.info(
        "使用者 %d 透過 Deep Link 啟動，Payload: %s",
        message.from_user.id,
        payload,
    )

    action = DeepLinkParser.parse(payload)
    if not action:
        await message.answer("❌ 無法辨識這個連結，請回 Anki 重新點按鈕，或用 /help 查看說明。")
        return

    if isinstance(action, RecordAudioAction):
        # 驗證卡片是否存在於 Anki
        try:
            note_ids = await anki_client.find_notes(field_term("Card_ID", action.card_id))
            if not note_ids:
                await message.answer(CARD_NOT_FOUND)
                return
        except AnkiConnectError as e:
            logger.error("驗證卡片時發生錯誤: %s", e)
            await message.answer(ANKI_UNREACHABLE)
            return

        chat_id = message.chat.id

        # 抓取卡片內容以顯示題目給使用者（取第一個欄位）
        try:
            notes_info = await anki_client.get_notes_info(notes=note_ids[:1])
            if notes_info:
                note_info = notes_info[0]
                fields = note_info.fields
                # 泛用性處理：依據 order 排序欄位，取 order 最小的（通常是第一個欄位）
                sorted_fields = sorted(fields.items(), key=lambda item: int(item[1].get("order", 999)))
                if sorted_fields:
                    display_text = str(sorted_fields[0][1].get("value", ""))
                else:
                    display_text = action.card_id
            else:
                display_text = action.card_id
        except Exception as e:
            logger.error("取得卡片內容時發生錯誤: %s", e)
            display_text = action.card_id

        # S010 修復：Anki 欄位本身含 HTML（<div>/<ruby>/<span>），未經處理直接
        # 插入 Telegram HTML 訊息會拋 TelegramBadRequest。統一以工具函數
        # 去標籤 → 截斷 → 轉義。
        # S010 fix: Anki fields contain HTML (<div>/<ruby>/<span>); embedding
        # them raw in a Telegram HTML message raises TelegramBadRequest. The
        # helper strips tags, truncates, then escapes.
        display_text = anki_field_to_tg_text(display_text, limit=300)

        # S010 修復：狀態改為「提示訊息成功送出後」才設定。原本先設狀態再發訊息，
        # 一旦發送失敗，使用者已進入錄音模式卻收不到任何提示，體感是「按了沒反應」。
        # S010 fix: the state is set only after the prompt is delivered.
        # Previously the state was set first, so a send failure left the user
        # silently in recording mode — it felt like the button did nothing.
        try:
            await message.answer(
                f"🎙️ <b>錄音模式已啟動</b>\n\n"
                f"目標題目：\n<blockquote>{display_text}</blockquote>\n\n"
                f"請直接發送語音訊息，我會進行以下處理：\n"
                f"1️⃣ 語音辨識（逐字稿）\n"
                f"2️⃣ AI 評分（0-100）\n"
                f"3️⃣ 自動寫回 Anki 卡片\n\n"
                f"<i>💡 發送語音後請稍候數秒等待 AI 分析完成。</i>"
            )
        except TelegramAPIError as e:
            # 降級為純文字重試，確保使用者至少知道錄音模式已就緒
            logger.error("錄音提示訊息發送失敗，改以純文字重送: %s", e)
            await message.answer(
                "🎙️ 錄音模式已啟動，請直接發送語音訊息。",
                parse_mode=None,
            )

        # 切換使用者狀態為 Recording
        user_state_manager.set_state(
            chat_id,
            UserState(
                action="recording",
                card_id=action.card_id,
                extra={"field_name": action.field_name, "index": action.index}
            ),
        )
        return

    if isinstance(action, AddAudioAction):
        # 驗證卡片是否存在於 Anki
        try:
            note_ids = await anki_client.find_notes(field_term("Card_ID", action.card_id))
            if not note_ids:
                await message.answer(CARD_NOT_FOUND)
                return
        except AnkiConnectError as e:
            logger.error("驗證卡片時發生錯誤: %s", e)
            await message.answer(ANKI_UNREACHABLE)
            return

        # 切換使用者狀態為 add_audio：收語音訊息，也收 mp3 等音檔（voice.py）
        from app.bot.handlers.audio_menu import begin_add_audio

        await message.answer(
            begin_add_audio(user_state_manager, message.chat.id, action.card_id, action.field_name, action.index)
        )
        return

    if isinstance(action, DeleteEntryAction):
        if note_service is None:
            logger.error("刪除連結沒有注入 note_service（middleware 沒接上）")
            await message.answer("❌ 這個連結暫時無法處理，請稍後再試。")
            return
        await _handle_delete_entry(message, anki_client, note_service, action)
        return

    if isinstance(action, PersonLinkAction):
        if state is None or note_service is None:
            await message.answer("❌ 這個連結暫時無法處理，請稍後再試。")
            return
        from app.bot.handlers.person_profile import handle_person_link

        await handle_person_link(message, state, note_service, card_service, anki_client, action)
        return

    if isinstance(action, GenerateCardAction):
        await message.answer("🚧 這個連結的功能尚未開放。")
        return

    if isinstance(action, AudioManageAction):
        # 卡面頭像列的「⋯」：上傳語音、刪除其中一段
        if note_service is None:
            logger.error("「⋯」連結沒有注入 note_service（middleware 沒接上）")
            await message.answer("❌ 這個連結暫時無法處理，請稍後再試。")
            return
        from app.bot.handlers.audio_menu import start_audio_manage

        await start_audio_manage(message, anki_client, note_service, action)
        return

    if isinstance(action, AudioMenuAction):
        # 卡面長按語音頭像：這段語音的選單（刪除）
        if note_service is None:
            logger.error("語音連結沒有注入 note_service（middleware 沒接上）")
            await message.answer("❌ 這個連結暫時無法處理，請稍後再試。")
            return
        from app.bot.handlers.audio_menu import start_audio_menu

        await start_audio_menu(message, anki_client, note_service, action)
        return

    if isinstance(action, TTSAudioAction):
        # 卡面「AI 語音」：選角色 → 生成 → 試聽 → 存進卡片（tts_voicepeak 計畫書 §4.7）
        from app.bot.handlers.tts import start_tts

        await start_tts(message, anki_client, user_state_manager, action)
        return


async def _handle_delete_entry(
    message: Message,
    anki_client: AnkiClient,
    note_service: "NoteService",
    action: DeleteEntryAction,
) -> None:
    """Handle the Workflow C deletion: confirm the link, show what goes, and delete through the card's handler.

    處理 Workflow C 的刪除：確認連結、找出要刪的那一筆，經卡片的 handler 刪除。

    The rules (which fields may be deleted from, how the index is read, when the entry counts as gone) belong to
    the speaking handlers' ``delete_entry`` action and ``speaking_actions.locate_entry``, shared with the web
    (card_face_deep_links plan B2); this function only finds the card and words the replies. The index is a
    number or ``last``; an out-of-range index means the card display is probably stale.

    規則（哪些欄位能刪、序號怎麼讀、什麼時候算這一筆不在了）屬於口說 handler 的 ``delete_entry`` 動作與
    ``speaking_actions.locate_entry``，和網頁共用（card_face_deep_links 計畫書 B2）；這裡只找卡片、組回覆。
    索引為數字或 ``last``；越界多半代表卡片畫面還沒更新。

    Args:
        message: the Telegram message
            Telegram 訊息物件
        anki_client: the injected AnkiConnect client
            注入的 AnkiClient
        note_service: the note service; the deletion and the sync go through it
            筆記服務；刪除與同步經過它
        action: the delete-entry action model
            刪除條目的動作模型
    """
    field_name = action.field_name
    section_name = field_label(field_name)

    # 查詢 Anki 卡片
    try:
        # 取前同步 (有防抖)
        await anki_client.sync(raise_errors=False)

        note_ids = await anki_client.find_notes(field_term("Card_ID", action.card_id))
        if not note_ids:
            await message.answer(CARD_NOT_FOUND)
            return

        notes_info = await anki_client.get_notes_info(notes=note_ids[:1])
        if not notes_info:
            await message.answer(CARD_NOT_FOUND)
            return

        note_info = notes_info[0]
        note_id = note_info.noteId
    except AnkiConnectError as e:
        logger.error("查詢 Anki 卡片失敗: %s", e)
        await message.answer(ANKI_UNREACHABLE)
        return

    # 這種卡片能不能刪這一欄、序號格式對不對：由 handler 的動作模型決定
    index: int | str = int(action.index) if action.index.isascii() and action.index.isdigit() else action.index
    try:
        note_service.check_action(note_info.modelName, "delete_entry", {"field_name": field_name, "index": index})
    except (HandlerOperationUnsupportedError, InvalidNoteFieldsError) as e:
        logger.info("刪除連結被拒（%s, %s, %s）：%s", note_info.modelName, field_name, action.index, e)
        await message.answer("❌ 這個刪除連結不支援，請回 Anki 重新點。")
        return

    # 先找出要刪的那一筆（刪完要顯示它）；和刪除用同一份規則。刪除時帶上這一筆（expected），
    # 讀完到刪除之間別處改過、序號指到別筆時就不刪，顯示的一定是真正刪掉的那一筆
    raw_json = str(note_info.fields.get(field_name, {}).get("value", ""))
    try:
        items, position = speaking_actions.locate_entry(raw_json, field_name, index)
    except JsonListEmptyError:
        await message.answer(f"❌ {section_name}已經沒有資料。")
        return
    except JsonItemChangedError:
        # 最常見的原因是卡片畫面還沒更新（剛刪過一筆，索引已位移）
        await message.answer(_ENTRY_GONE)
        return
    except AnkiFieldCorruptedError as e:
        await message.answer(f"❌ {section_name}的資料無法解析：{error_detail(e)}")
        return

    params = {"field_name": field_name, "index": position}
    if isinstance(items[position], dict):
        params["expected"] = items[position]
    try:
        warning = await note_service.run_action(note_id, "delete_entry", params)
    except JsonItemChangedError:
        # 讀完到刪除之間別處改過：那一筆不在了，或序號已經指到別筆
        await message.answer(_ENTRY_GONE)
        return
    except AnkiFieldCorruptedError as e:
        await message.answer(f"❌ {section_name}的資料無法解析：{error_detail(e)}")
        return
    except (AnkiConnectError, FluencyTidesError) as e:
        logger.error("更新 Anki 卡片欄位失敗: %s", e)
        # 寫回失敗代表沒有刪到、索引也沒位移：可以直接再點一次同一個刪除按鈕
        await message.answer(f"❌ 寫回 Anki 失敗：{error_detail(e)}\n可回 Anki 再點一次刪除。")
        return

    removed_preview = speaking_actions.entry_preview(items[position])
    # 內容是使用者資料（References 已被 parse_field_string 還原過實體）：不轉義的話含 < 或 & 時
    # 這則確認送不出去，使用者以為沒刪而再點一次，就會刪到下一筆
    await message.answer(
        f"✅ 已刪除{section_name}：{escape_tg(removed_preview, 100)}\n"
        f"剩 {len(items) - 1} 筆。{sync_suffix(warning)}"
    )


@router.message(Command("help"))
async def command_help_handler(message: Message) -> None:
    """Handle the /help command.

    處理 /help 指令。

    Args:
        message: the Telegram message
            Telegram 訊息物件
    """
    help_text = (
        "📚 <b>FluencyTides 使用指南</b>\n\n"
        "1️⃣ <b>新增卡片（統一入口）</b>\n"
        "輸入 /newcard ，Bot 會彈出選單讓您選擇要新增的卡片類型：\n"
        "  • 📚 單字卡 — 輸入單字自動查字典並建立卡片\n"
        "  • 🎙️ 對話卡 — 以問答方式建立口說練習情境卡片\n"
        "  • 📝 外語糾錯 — AI 糾錯並拆解成原子化知識點\n\n"
        "2️⃣ <b>錄音評分</b>\n"
        "點擊 Anki 卡片上的 🎤 提交新錄音 按鈕，跳轉到此 Bot，"
        "發送語音即可獲得 AI 評分。\n\n"
        "3️⃣ <b>刪除條目</b>\n"
        "點擊 Anki 卡片上的刪除按鈕，即可遠端刪除特定的參考範本或歷史錄音。\n\n"
        "4️⃣ <b>人脈卡</b>\n"
        "輸入 /p 名字 找人，看「見面前必看」，並可記一筆互動、待追蹤、改資料、換照片；"
        "卡片上的「＋」與長按 3 秒的選單也會開到這裡。/newcard 可以建立新的人。\n\n"
        "5️⃣ <b>同步清理</b>\n"
        "輸入 /sync 手動清理資料庫中已不存在於 Anki 的孤兒關聯。\n\n"
        "6️⃣ <b>工具設定（管理員限定）</b>\n"
        "輸入 /setconfig 為每個用途（例如自他動詞子卡、錄音評分）或全域指定要用的工具：\n"
        "  • <b>文字 LLM</b>：端點、模型與思考深度\n"
        "  • <b>評分策略</b>（錄音評分）：\n"
        "    ├ <code>listen</code> — 多模態模型直接聽音檔\n"
        "    ├ <code>stt_diff</code> — 本地 Whisper 轉文字＋逐字比對，零 API 費用、秒回\n"
        "    └ <code>stt_llm</code> — 本地 Whisper 轉文字＋輕量 LLM 評分，低成本\n"
        "  • <b>聽音檔的模型</b>、<b>語音轉文字</b>：評分策略用到的模型\n"
        "每個用途依序看：自己的設定 → 它的全域（文字用途看「全域（文字）」、錄音評分看「全域（語音）」）→ .env 預設。"
        "全域可以打開「全局生效」，那一邊的用途就都改用全域，自己的設定保留但不生效。"
        "選項來自 .env 的白名單；<b>設定存在資料庫，重啟後仍有效</b>。"
    )
    await message.answer(help_text)


@router.message(Command("sync"))
async def command_sync_handler(
    message: Message,
    anki_client: AnkiClient,
    relation_service: RelationService,
) -> None:
    """Handle the /sync command: sync with Anki and prune orphan relations.

    處理 /sync 指令，同步並清理孤兒關聯。

    Forced cleanup is not offered on TG; when the service layer refuses, the reply points to the web Knowledge Graph.
    Every failure is reported as "nothing deleted", because all deletions run in one transaction.

    TG 不提供強制清理；服務層拒絕時，回覆會指向網頁的 Knowledge Graph。所有刪除在同一個 transaction 裡，
    所以任何失敗都回報「未刪除任何關聯」。

    Args:
        message: the Telegram message
            Telegram 訊息物件
        anki_client: the injected AnkiConnect client
            注入的 AnkiClient
        relation_service: the injected relation service
            注入的 RelationService
    """
    # 掃描 Anki 現有筆記、清掉指向已刪筆記的關聯（服務層會先與 AnkiWeb 同步一次）。
    # Anki 回 0 張、或要刪超過一半時服務層會拒絕；TG 不提供強制清理，需要時改用網頁知識圖譜的「同步」。
    # 所有刪除在同一個 transaction 裡，任何失敗都不會留下刪到一半的結果，所以失敗時可以說「沒有刪除」
    status_msg = await message.answer("⏳ 清理失效關聯中…")

    try:
        result = await relation_service.sync_with_anki(anki_client)
        note = "" if result.ankiweb_synced else "\n⚠️ 與 AnkiWeb 同步失敗，這次以本機 Anki 的收藏為準。"
        await status_msg.edit_text(
            f"✅ 清理完成：掃描 {result.scanned_notes} 張筆記，移除 {result.deleted} 筆失效關聯。{note}"
        )
    except RelationSyncNeedsForceError as e:
        await status_msg.edit_text(
            f"⚠️ 沒有清理：{error_detail(e)}\n確認 Anki 已完整載入後，可在網頁「Knowledge Graph」按同步並確認強制清理。"
        )
    except RelationSyncRefusedError as e:
        await status_msg.edit_text(f"⚠️ 沒有清理：{error_detail(e)}")
    except AnkiConnectError as e:
        # Anki 連不上或回報錯誤（例如收藏未載入）是預期內的狀況，不是程式錯誤：記 WARNING，不附 traceback
        reason = "Anki 回報錯誤" if isinstance(e, AnkiActionError) else "連不上 Anki"
        logger.warning("/sync：%s，未刪除任何關聯：%s", reason, e)
        await status_msg.edit_text(f"❌ 清理失敗（{reason}，未刪除任何關聯）：{error_detail(e)}")
    except FluencyTidesError as e:
        logger.exception("/sync 發生業務錯誤，未刪除任何關聯")
        await status_msg.edit_text(f"❌ 清理失敗（未刪除任何關聯）：{error_detail(e)}")
    except SQLAlchemyError as e:
        logger.exception("/sync 資料庫錯誤：transaction 未提交，session 結束時回復，未刪除任何關聯")
        await status_msg.edit_text(f"❌ 清理失敗（資料庫錯誤，未刪除任何關聯）：{error_detail(e)}")
