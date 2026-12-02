"""Telegram Bot media file handler module.

Telegram Bot 媒體檔案處理模組。

Handles media files sent by the user, such as photos.

負責處理使用者發送的照片等媒體檔案。
"""

import logging
from io import BytesIO

from aiogram import F, Router
from aiogram.types import Message

from app.bot.state import UserStateManager
from app.infrastructure.anki.client import AnkiClient, AnkiConnectError
from aiogram.exceptions import TelegramAPIError

from app.bot.utils.texts import error_detail
from app.services import avatar_service

logger = logging.getLogger(__name__)

router = Router(name="media_router")


@router.message(F.photo)
async def process_photo_handler(
    message: Message,
    user_state_manager: UserStateManager,
    anki_client: AnkiClient
) -> None:
    """Handle a custom avatar photo uploaded by the user.

    處理使用者上傳的自訂頭像照片。

    Only processed when the state is ``wait_avatar_upload``; photos in any other state are ignored silently. It
    downloads the highest-resolution photo, saves it to the avatar directory (``AVATARS_DIR``) and to Anki Media, then
    advances to the speaker-name input state (``wait_speaker_name``). On a download or save failure the state is not
    advanced, so the user can simply send the photo again.

    僅在狀態為 ``wait_avatar_upload`` 時處理，其他狀態下的照片直接忽略：下載最高解析度照片、
    存到頭像目錄（``AVATARS_DIR``）與 Anki Media，並推進到輸入說話者名稱狀態（``wait_speaker_name``）。
    下載或儲存失敗時狀態不推進，使用者可以直接再傳一次。

    Args:
        message: the Telegram message carrying the photo
            帶有照片的 Telegram 訊息
        user_state_manager: the user state manager
            使用者狀態管理器
        anki_client: the AnkiConnect client
            AnkiConnect 客戶端
    """
    chat_id = message.chat.id
    state = user_state_manager.get_state(chat_id)

    if not state or state.action != "wait_avatar_upload":
        return

    status_msg = await message.reply("⏳ 處理圖片中…")

    try:
        photo = message.photo[-1]  # 取得最高解析度
        bot = message.bot
        if not bot:
            await status_msg.edit_text("❌ 系統錯誤，請稍後再試。")
            return

        file = await bot.get_file(photo.file_id)
        if not file or not file.file_path:
            # 狀態沒變（仍在等圖片），可以直接再傳
            await status_msg.edit_text("❌ 圖片下載失敗，請再傳一次。")
            return

        photo_buffer = BytesIO()
        await bot.download_file(file.file_path, photo_buffer)

        # 存到本地頭像目錄（之後可以當系統頭像再選）與 Anki 媒體（卡片才顯示得出來）
        filename = await avatar_service.save_custom_avatar(anki_client, photo_buffer.getvalue(), chat_id)

        # 推進狀態
        state.extra["avatar"] = filename
        state.action = "wait_speaker_name"
        state.expires_at = None
        user_state_manager.set_state(chat_id, state)

        await status_msg.edit_text("✅ 已收到圖片。請輸入說話者名稱（例如：約翰）：")

    except (TelegramAPIError, AnkiConnectError, IOError) as e:
        logger.error("處理圖片失敗: %s", e)
        # 狀態沒有推進（仍在等圖片），可以直接再傳
        await status_msg.edit_text(f"❌ 圖片處理失敗：{error_detail(e)}\n請再傳一次。")
