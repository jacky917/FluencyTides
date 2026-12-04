"""FluencyTides API application entry point.

FluencyTides API 應用程式進入點。

This module is the root entry point of the FastAPI backend. It:
1. Manages infrastructure client singletons via the lifespan events.
2. Registers global exception handlers returning ErrorResponse JSON.
3. Mounts all API routers (Health, Handlers, Cards, Notes, Storage, Story,
   and the others) plus the Telegram webhook.
4. Configures the CORS middleware and Swagger UI metadata.

本模組是 FastAPI 後端的根進入點，負責：
1. 透過 lifespan 事件管理 Infrastructure Client 的生命週期（Singleton）。
2. 註冊全域 Exception Handler，統一回傳 ErrorResponse JSON。
3. 掛載所有 API 路由（Health、Handlers、Cards、Notes、Storage、Story 等）與 Telegram Webhook。
4. 配置 CORS 中介層與 Swagger UI 元資料。

Phase 2 improvements:
- Added the lifespan context manager initializing AnkiClient, LLMClient
  and MinioClient at startup.
- Added the global FluencyTidesError exception handler.
- Mounted the Cards and Storage routers under the /api/v1/ prefix.
- Enhanced Swagger UI metadata (title, description, version, tags).

Phase 2 改進：
- 新增 lifespan 上下文管理器，啟動時初始化 AnkiClient、LLMClient、MinioClient。
- 新增 FluencyTidesError 全域異常處理器。
- 掛載 /api/v1/ 前綴下的 Cards 與 Storage 路由。
- 增強 Swagger UI 元資料（title、description、version、tags）。
"""

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.infrastructure.tts.registry import close_registry as close_tts_registry
from app.infrastructure.tts.registry import get_registry as get_tts_registry
from app.api import handlers
from app.api.health import router as health_router
from app.api.relations import router as relations_router
from app.api.storage import router as storage_router
from app.api.verb_pair import router as verb_pair_router
from app.api.core_verb import router as core_verb_router
from app.api.webhook import bind_webhook, router as webhook_router
from app.api.config import router as config_router
from app.api.jp_tokenizer import router as jp_tokenizer_router
from app.api.capability_routes import router as capability_routes_router
from app.api.cards import router as cards_router
from app.api.dashboard import router as dashboard_router
from app.api.notes import router as notes_router
from app.api.media import router as media_router
from app.api.avatars import router as avatars_router
from app.api.drafts import router as drafts_router
from app.api.story import router as story_router
from app.api.tts import router as tts_router
from app.api.jp_verb_readings import router as jp_verb_readings_router
from app.bot.dispatcher import create_bot, setup_dispatcher
from app.core.config import settings
from app.core.exceptions import (
    AudioEvaluatorUnavailableError,
    DraftStateError,
    DuplicateFoundError,
    FluencyTidesError,
)
from app.infrastructure.anki.client import AnkiClient
from app.infrastructure.database.corpus_database import dispose_corpus_engine
from app.infrastructure.database.corpus_schema import ensure_site_tables
from app.infrastructure.llm import catalog as llm_catalog
from app.services import capability_route_service
from app.infrastructure.storage.minio_client import MinioClient
from app.schemas.card import ErrorResponse

logger = logging.getLogger(__name__)


# ============================================================================
# Lifespan 事件管理器（Singleton 初始化與銷毀）
# ============================================================================


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Manage the FastAPI application lifespan events.

    管理 FastAPI 應用程式的生命週期事件。

    Startup (before yield):
        - Initialize global logging.
        - Create the AnkiClient singleton (httpx.AsyncClient connection pool).
        - Create the website's own tables in the corpus database.
        - Load and log the LLM endpoints and whitelists.
        - Build the global LLM client for the diagnostics endpoint (``None``
          if it cannot be built).
        - Try building the recording evaluator once, logging a warning on
          failure.
        - Create the MinioClient singleton (MinIO SDK client; ``None`` if it
          fails).
        - Bind the Telegram webhook, or start polling, if a token is
          configured.
        - Store the singletons in app.state.

    Startup（yield 之前）：
        - 初始化全域日誌系統。
        - 建立 AnkiClient Singleton（httpx.AsyncClient 連線池）。
        - 在語料庫建立網站自己的表。
        - 載入並記錄 LLM 端點與白名單。
        - 建立診斷端點用的全域 LLM 客戶端（建不出來時為 ``None``）。
        - 試建一次錄音評分器，失敗時記警告。
        - 建立 MinioClient Singleton（MinIO SDK 客戶端；失敗時為 ``None``）。
        - 綁定 Telegram Webhook 或啟動 Polling（若有設定 TOKEN）。
        - 將 Singleton 存入 app.state。

    Shutdown (after yield):
        - Shut down the web create session (cancel background generation).
        - Remove the Telegram webhook, or stop polling, and close the bot
          session.
        - Release the AnkiClient httpx connection pool.
        - Dispose of the corpus database engine.

    Shutdown（yield 之後）：
        - 關閉網頁的建卡工作階段（取消背景生成）。
        - 移除 Telegram Webhook 或停止 Polling，並關閉 Bot 連線。
        - 釋放 AnkiClient 的 httpx 連線池。
        - 釋放語料庫資料庫引擎。

    Args:
        app: the FastAPI application
            FastAPI 應用程式

    Yields:
        nothing; the application runs while suspended here
        不產出值；應用程式在此暫停期間運作
    """
    # === Startup ===
    settings.setup_logging()
    logger.info("🚀 FluencyTides API 正在啟動...")

    # 初始化 Infrastructure Clients 為 Singleton
    app.state.anki_client = AnkiClient()
    logger.info("✅ AnkiClient Singleton 已初始化。")

    # AI 語音的引擎在啟動時建立：設定錯誤當場記進 log，不必等第一次有人按「AI 語音」（不送任何請求）
    tts_statuses = get_tts_registry().statuses
    if tts_statuses:
        logger.info(
            "AI 語音引擎：%s",
            "、".join(f"{s.engine_id}（{'可用' if s.available else s.reason}）" for s in tts_statuses),
        )
    else:
        logger.info("AI 語音引擎：沒有設定（TTS_ENGINES__<ID>__*），卡面的 AI 語音按鈕會回「還不支援」")

    # 語料庫裡網站自己的設定表（已存在就略過；失敗只記 ERROR，能力路由退回 .env）
    if await ensure_site_tables():
        logger.info("✅ 資料庫初始化完成。")

    # LLM 端點與白名單定義在 LLM 服務：啟動時向它要一次清單。服務還沒起來不會讓啟動失敗（只記 WARNING），
    # 之後每次解析路由都會再試；清單不可用的期間，DB 裡的路由設定不比對白名單就採用
    # The endpoints and allowlists live in the LLM service; ask for them once at startup. A service that is not
    # up yet does not fail the startup, and every later route resolution tries again.
    if await llm_catalog.refresh(force=True) is None:
        logger.warning("⚠️ 啟動時抓不到 LLM 服務的端點清單（%s）；服務起來之後會自動重抓。", llm_catalog.last_error())

    # 全域 LLM 客戶端依「全域 *（DB）→ .env」建立，只給診斷端點用（標籤，模型路由計畫 D9）；各用途的生成
    # 每次依自己的用途鍵建立。建立客戶端不會送任何東西給 LLM 服務；只有決定不出端點或模型時才會失敗，
    # 那不阻止啟動：設為 None 並記 WARNING
    await capability_route_service.refresh_global_client(app.state)

    # 錄音評分器每次評分時依能力路由建立（見 app/services/recording_eval.py）；這裡先為每個宣告了
    # 錄音評分的卡片類型試建一次，設定有誤時在啟動 log 就看得到，不阻止啟動
    from app.infrastructure.audio_evaluator.factory import evaluator_for
    from app.services.task_handlers.registry import handler_registry

    for handler in handler_registry.all_handlers():
        spec = handler.RECORDING_EVAL
        if spec is None:
            continue
        try:
            _, plan = await evaluator_for(spec.route.key)
            logger.info("✅ 錄音評分器可用（%s → %s）。", spec.route.key, plan.strategy_name)
        except AudioEvaluatorUnavailableError as e:
            logger.warning("⚠️ %s 的錄音評分器目前無法建立（改設定後即可）：%s", spec.route.key, e.message)
        except Exception:  # noqa: BLE001 - 不阻止啟動；評分時會再建一次並回報給使用者
            logger.exception("⚠️ 試建 %s 的錄音評分器時發生非預期錯誤", spec.route.key)

    # MinioClient 初始化同理，不應阻止應用啟動。
    try:
        app.state.minio_client = MinioClient()
        logger.info("✅ MinioClient Singleton 已初始化。")
    except Exception as e:
        logger.warning(
            "⚠️ MinioClient 初始化失敗（Storage 相關端點將不可用）: %s", e
        )
        app.state.minio_client = None

    # 初始化並啟動 Telegram Bot (Polling)
    bot = create_bot()
    dp = None
    polling_task = None
    if bot:
        dp = setup_dispatcher()
        # 將 FastAPI app 注入 Dispatcher，供 Middleware 使用
        dp["app"] = app
        
        if settings.tg_webhook_url:
            # 以密鑰綁定 Webhook，並把密鑰存進 app.state 供端點比對（見 app/api/webhook.py）
            await bind_webhook(bot, dp, app.state)

            # 驗證綁定結果
            current_webhook = await bot.get_webhook_info()
            if current_webhook.url == settings.tg_webhook_url:
                logger.info("✅ Telegram Webhook 綁定成功！")
            else:
                logger.error("❌ Telegram Webhook 綁定失敗！(目前: %s)", current_webhook.url)
                
            # 將 bot 與 dp 存入 app.state，以便外部的 webhook endpoint 可呼叫
            app.state.bot = bot
            app.state.dp = dp
        else:
            # 啟動前先清除 Webhook，避免衝突
            await bot.delete_webhook(drop_pending_updates=True)
            # 在背景啟動 Polling
            polling_task = asyncio.create_task(dp.start_polling(bot))
            logger.info("🤖 Telegram Bot Polling 已在背景啟動。")

    logger.info("🎉 FluencyTides API 啟動完成！")

    yield

    # === Shutdown ===
    logger.info("🛑 FluencyTides API 正在關閉...")

    # 網頁的建卡草稿只在記憶體（server_drafts 計畫書 R1）：取消背景生成，重啟後槽位本來就是空的
    from app.services.create_session import create_session

    await create_session.shutdown()
    
    # 停止 Telegram Bot
    if bot:
        # 試聽音檔的流程只在記憶體裡、跟著關閉一起結束：先撤回，免得留在聊天室和之後的音檔接著播
        from app.bot.utils.audio_previews import audio_previews

        await audio_previews.shutdown()
        if settings.tg_webhook_url:
            logger.info("刪除 Telegram Webhook...")
            await bot.delete_webhook(drop_pending_updates=True)
            await bot.session.close()
            logger.info("🤖 Telegram Webhook 已移除，連線已關閉。")
        elif polling_task and dp:
            logger.info("停止 Telegram Bot Polling...")
            await dp.stop_polling()
            await polling_task
            await bot.session.close()
            logger.info("🤖 Telegram Bot Polling 已停止。")

    await app.state.anki_client.close()
    logger.info("✅ AnkiClient 連線池已釋放。")

    await close_tts_registry()
    
    await dispose_corpus_engine()
    
    logger.info("🏁 FluencyTides API 已關閉。")


# ============================================================================
# FastAPI 應用實例
# ============================================================================

app = FastAPI(
    title="FluencyTides API",
    description=(
        "Anki 卡片自動生成與管理系統 API。\n\n"
        "透過 LLM 結構化輸出自動生成 Anki 學習卡片，"
        "提供雙端介面（Web + Telegram）共用的核心服務。"
    ),
    version="0.2.0",
    lifespan=lifespan,
    openapi_tags=[
        {
            "name": "Health",
            "description": "應用程式健康檢查端點。",
        },
        {
            "name": "Cards",
            "description": "Anki 卡片生成、模型查詢、牌組列表等核心功能。",
        },
        {
            "name": "Storage",
            "description": "MinIO 媒體檔案上傳、下載、列表、刪除功能。",
        },
    ],
)


# ============================================================================
# 全域異常處理器
# ============================================================================


@app.exception_handler(FluencyTidesError)
async def fluencytides_error_handler(
    request: Request,
    exc: FluencyTidesError,
) -> JSONResponse:
    """Uniformly handle all FluencyTidesError subclasses.

    統一處理所有 FluencyTidesError 子類別的異常。

    Converts business exceptions into the unified ErrorResponse JSON
    format, per 03_Acceptance_Criteria.md §2.

    將業務異常轉換為統一的 ErrorResponse JSON 格式回傳，
    符合 03_Acceptance_Criteria.md §2 的要求。

    Args:
        request: the FastAPI request
            FastAPI Request 物件
        exc: the FluencyTidesError instance
            FluencyTidesError 異常實例

    Returns:
        a JSONResponse with the ErrorResponse structure and the error's status code; a draft state
        409 (``DraftStateError``) also carries ``draft`` (the current draft or null), and a duplicate
        found before generation (``DuplicateFoundError``) also carries ``duplicate`` (the old card's
        summary)
        JSONResponse 包含 ErrorResponse 結構；建卡草稿狀態的 409（``DraftStateError``）另帶 ``draft``
        （目前的草稿或 null），生成前發現重複（``DuplicateFoundError``）另帶 ``duplicate``（舊卡摘要）
    """
    logger.warning(
        "業務異常 [%s] -> %s (HTTP %d)",
        exc.error_code,
        exc.message,
        exc.status_code,
    )

    # 對外服務的失敗帶上類型與能不能再試，前端與腳本不必認識每個代碼（outbound_requests_unify 計畫書 §4.10）
    content = ErrorResponse.from_error(exc).model_dump(mode="json")
    # 草稿狀態的 409 附上目前的草稿，網頁不必再讀一次（server_drafts 計畫書 D6）
    if isinstance(exc, DraftStateError):
        content["draft"] = exc.draft
    # 生成前發現重複：附上舊卡，網頁讓使用者選覆蓋、允許重複或取消（D10.2）
    if isinstance(exc, DuplicateFoundError):
        content["duplicate"] = exc.duplicate

    return JSONResponse(
        status_code=exc.status_code,
        content=content,
    )


# ============================================================================
# 全域未知崩潰攔截 (Global Crash Middleware)
# ============================================================================

from fastapi import Request, Response
from fastapi.responses import JSONResponse

@app.middleware("http")
async def global_crash_middleware(request: Request, call_next) -> Response:
    """Intercept every uncaught exception as the ultimate safety net (HTTP 500).

    作為終極安全網攔截所有未捕捉的 Exception (500 Error)。

    1. Logs at ERROR level with the traceback.
    2. Sends a Telegram alert asynchronously.
    3. Returns a standard 500 JSON that masks the real system error.

    1. 記錄 ERROR 級別日誌並輸出 Traceback。
    2. 非同步發送 Telegram 警報。
    3. 回傳標準 500 JSON (遮蔽系統真實錯誤)。

    Args:
        request: the incoming request
            收到的請求
        call_next: the next handler in the middleware chain
            中介層鏈中的下一個處理者

    Returns:
        the normal response, or a standard 500 JSON if an exception escaped
        正常的回應；有例外漏出時為標準 500 JSON
    """
    try:
        return await call_next(request)
    except Exception as exc:
        logger.exception(f"系統發生未預期崩潰: {request.url.path}")
        
        # 觸發 TG 警報 (非同步背景執行，不阻塞當前回應)
        from app.bot.alerts import spawn_crash_alert
        spawn_crash_alert(url=str(request.url), method=request.method, error_msg=repr(exc))
        
        # 回傳給前端，絕對不可暴露 Traceback
        error_response = ErrorResponse(
            error_code="INTERNAL_SERVER_ERROR",
            message="系統發生未預期錯誤，已通知工程團隊處理"
        )
        return JSONResponse(
            status_code=500,
            content=error_response.model_dump()
        )

# ============================================================================
# CORS 中介層
# ============================================================================

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ============================================================================
# 路由註冊
# ============================================================================

# Health Check（不受 API Key 認證保護，確保監控系統可正常運作）
app.include_router(health_router, prefix="/api", tags=["Health"])

# Phase 2 核心路由（多數受 API Key 認證保護；verb_pair、core_verb、config、jp_verb_readings、
# jp_tokenizer 的 router 沒有掛 verify_api_key）
app.include_router(handlers.router, prefix="/api/v1")
app.include_router(storage_router, prefix="/api/v1")
app.include_router(relations_router, prefix="/api/v1")
app.include_router(verb_pair_router, prefix="/api/v1")
app.include_router(core_verb_router, prefix="/api/v1")
app.include_router(config_router, prefix="/api/v1")
app.include_router(jp_verb_readings_router, prefix="/api/v1")
app.include_router(jp_tokenizer_router, prefix="/api/v1")
app.include_router(capability_routes_router, prefix="/api/v1")
app.include_router(cards_router, prefix="/api/v1")
app.include_router(dashboard_router, prefix="/api/v1")
app.include_router(notes_router, prefix="/api/v1")
app.include_router(media_router, prefix="/api/v1")
app.include_router(avatars_router, prefix="/api/v1")
app.include_router(drafts_router, prefix="/api/v1")
app.include_router(story_router, prefix="/api/v1")
app.include_router(tts_router, prefix="/api/v1")

# 註冊 Webhook Router路由 (不受 prefix 限制，完全依照 TG_WEBHOOK_PATH 設定)
app.include_router(webhook_router)


@app.get("/", include_in_schema=False)
async def root() -> dict[str, str]:
    """Return the root-path welcome message.

    回傳根路徑歡迎訊息。

    Returns:
        a dict containing the welcome message
        包含歡迎訊息的字典
    """
    return {"message": "Welcome to FluencyTides API v0.2.0"}
