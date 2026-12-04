"""Telegram Bot dispatcher configuration module.

Telegram Bot Dispatcher 配置模組。

This module initializes the aiogram Dispatcher and Bot instances,
and registers all routers (handlers) and middlewares.

本模組負責初始化 aiogram 的 Dispatcher 與 Bot 實例，
並註冊所有的 Router (Handlers) 與 Middlewares。
"""

import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import SimpleEventIsolation

from app.bot.dependencies import ServiceInjectionMiddleware, WhitelistMiddleware
from app.bot.utils.audio_previews import PreviewWithdrawMiddleware
from app.core.config import settings

logger = logging.getLogger(__name__)


def setup_dispatcher() -> Dispatcher:
    """Initialize and configure the aiogram Dispatcher.

    初始化並配置 aiogram Dispatcher。

    Registers global middlewares, all business handlers, and the global
    error handler. Updates from the same person are processed one at a time.

    註冊全域的 Middlewares、所有業務 Handlers 與全域錯誤處理。同一個人的 update 排隊處理。

    Returns:
        the configured Dispatcher instance
        配置好的 Dispatcher 實例
    """
    # 同一個人（bot＋聊天室＋使用者）的 update 排隊處理，不同人互不影響。
    # 沒有它時，Telegram 變慢、使用者連點按鈕，同一個人的多個 update 會並行執行，
    # 一個 handler 還在等送訊息時，另一個就把 FSM 狀態清掉或改掉（例如讀回時少了 field 而 KeyError）。
    # - 鎖是記憶體裡的 asyncio.Lock，和 MemoryStorage 的 FSM 狀態一樣只在單一 process 有效（不能加 --workers）。
    # - 代價：handler 在跑長的工作時（例如人脈卡「用一段話記錄」直接等 LLM 整理），同一個人按的其他按鈕都要等它跑完。
    dp = Dispatcher(events_isolation=SimpleEventIsolation())

    # 1. 註冊 Middlewares (全域)
    # WhitelistMiddleware 必須在最外層，阻擋未授權者
    dp.update.outer_middleware(WhitelistMiddleware())
    # 聊天室裡的試聽音檔（AI 語音）在使用者做別的事時立刻撤回，免得 Telegram 把它和之後的音檔接著播
    dp.update.outer_middleware(PreviewWithdrawMiddleware())
    # ServiceInjectionMiddleware 確保 Handler 擁有 CardService
    dp.update.middleware(ServiceInjectionMiddleware())

    # 2. 註冊 Routers (Handlers)
    # 這裡採用延遲匯入，避免模組循環依賴
    from app.bot.handlers import audio_menu, commands, messages, voice, callbacks, media, person_profile, tts
    from app.bot.handlers.fsm import expression_fsm, speaking_fsm, vocabulary_fsm
    from app.bot.handlers import models_menu, newcard_menu
    
    dp.include_router(commands.router)
    dp.include_router(models_menu.router)  # /setconfig：各用途的工具設定（管理員）
    dp.include_router(newcard_menu.router)  # 統一 /newcard 入口與卡片類型選單
    # 人脈卡（/p、pp: 按鈕、等照片）：要在 callbacks 與 media 之前——media 的照片處理不看狀態，
    # 放在它後面就收不到照片
    dp.include_router(person_profile.router)
    dp.include_router(callbacks.router) # 回呼處理
    dp.include_router(tts.router)       # 卡面「AI 語音」（tts_ 開頭的按鈕）
    dp.include_router(audio_menu.router)  # 卡面長按語音頭像的選單（aud: 開頭的按鈕）
    dp.include_router(media.router)     # 圖片處理
    dp.include_router(voice.router)     # 語音處理必須在文字訊息之前註冊
    
    # 註冊所有 FSM 狀態機流程 (必須在 messages 之前)
    dp.include_router(expression_fsm.router)
    dp.include_router(speaking_fsm.router)
    dp.include_router(vocabulary_fsm.router)
    
    dp.include_router(messages.router)

    # 3. 全域錯誤處理：handler 沒攔下的例外也要通知使用者，不能只留在 log
    from app.bot.handlers.errors import on_unhandled_error

    dp.errors.register(on_unhandled_error)

    logger.info("Telegram Bot Dispatcher 初始化完成。")
    return dp


def create_bot() -> Bot | None:
    """Create the aiogram Bot instance, with HTML as the default parse mode.

    建立 aiogram Bot 實例，預設解析模式為 HTML。

    Returns ``None`` when TG_BOT_TOKEN is not set in the environment,
    meaning the bot service is disabled.

    若環境變數中未設定 TG_BOT_TOKEN，將回傳 ``None``，
    表示不啟用 Bot 服務。

    Returns:
        the Bot instance, or ``None`` if no token is set
        Bot 實例；未設定 token 時為 ``None``
    """
    token = settings.TG_BOT_TOKEN
    if not token:
        logger.warning(
            "TG_BOT_TOKEN 未設定，Telegram Bot 服務將不會啟動。"
        )
        return None

    bot = Bot(
        token=token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    return bot
