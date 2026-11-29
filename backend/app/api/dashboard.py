"""Web dashboard API.

網頁儀表板 API（計畫書 docs/archive/dashboard_stats_FEAT_2026-11-28.md、docs/wip/dashboard_health_FEAT_2026-11-29.md）。

- ``GET /api/v1/dashboard``: today's reviews, card counts, the review trend, system status, and pending items in
  one response; each section reports its own failure, so the status code is 200 even when Anki is down
- ``POST /api/v1/dashboard/sync``: sync with AnkiWeb right away (the refresh button) and answer with the outcome

- ``GET /api/v1/dashboard``：今日複習、卡片數量、複習趨勢、系統狀態與待處理放在一個回應；每個區塊各自回報失敗，
  所以 Anki 關著時狀態碼仍是 200
- ``POST /api/v1/dashboard/sync``：馬上和 AnkiWeb 同步（重新整理按鈕用），回傳這次的結果
"""

from fastapi import APIRouter, Depends, Query

from app.core.auth import verify_api_key
from app.core.dependencies import get_anki_client
from app.infrastructure.anki.client import AnkiClient
from app.schemas.dashboard import DashboardResponse, SyncStatus
from app.services.create_session import CreateSession, get_create_session
from app.services.dashboard_service import build_dashboard, dashboard_cache, sync_now, with_live_state
from app.services.task_handlers import handler_registry

router = APIRouter(tags=["Dashboard"], dependencies=[Depends(verify_api_key)])


@router.get(
    "/dashboard",
    response_model=DashboardResponse,
    summary="儀表板",
    description=(
        "今日複習、卡片數量、複習趨勢、系統狀態與待處理。每個區塊各自成功或失敗（ok、error），"
        "Anki 連不上時其他區塊照常。整份快取 60 秒（有任何區塊或服務失敗時不快取；草稿、最後一次同步、"
        "模型呼叫紀錄每次重新讀），refresh=true 略過快取。"
    ),
)
async def get_dashboard(
    refresh: bool = Query(False, description="略過快取，重新向 Anki 查"),
    anki: AnkiClient = Depends(get_anki_client),
    session: CreateSession = Depends(get_create_session),
) -> DashboardResponse:
    """Return the dashboard, from the cache when it is fresh, with the in-memory parts always read again.

    回傳儀表板；快取還有效時直接用快取，記憶體裡的部分（草稿、最後一次同步、模型呼叫紀錄）每次重新讀。

    Args:
        refresh: whether to ignore the cache
            是否略過快取
        anki: the AnkiConnect client
            AnkiConnect 客戶端
        session: the site-wide create session
            全站共用的建卡工作階段

    Returns:
        the dashboard
        儀表板
    """
    response = await dashboard_cache.get(lambda: build_dashboard(anki, handler_registry, session), refresh=refresh)
    return with_live_state(response, anki, session, handler_registry)


@router.post(
    "/dashboard/sync",
    response_model=SyncStatus | None,
    summary="馬上同步 AnkiWeb",
    description=(
        "不受 10 秒防抖限制，最長約等 60 秒；結果（kind：ok、full_sync、not_logged_in、unreachable、timeout、"
        "failed）同時記成「最後一次同步」。同步失敗也回 200；什麼都沒記下時（不應發生）回 null。"
    ),
)
async def sync_dashboard(anki: AnkiClient = Depends(get_anki_client)) -> SyncStatus | None:
    """Sync with AnkiWeb right away and return the outcome.

    馬上和 AnkiWeb 同步，回傳結果。

    Args:
        anki: the AnkiConnect client
            AnkiConnect 客戶端

    Returns:
        the outcome; ``None`` only if the client recorded nothing, which should not happen
        結果；只有客戶端什麼都沒記下時為 ``None``（不應發生）
    """
    return await sync_now(anki)
