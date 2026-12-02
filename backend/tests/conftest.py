"""
pytest 共用設定。Shared pytest configuration.

- 確保 backend 根目錄在 sys.path 中
- 預設隔離 LLM 路由：不連開發機 .env 指的 LLM 服務、不讀真實 DB
- 共用 fixture：``llm_route_db``（暫存 ``cfg_capability_routes`` 表）、``llm_whitelist``（常用白名單）、
  ``declare_route_key``（測試期間宣告用途鍵）

Ensures the backend root is on sys.path, isolates LLM routing from the
developer's .env and database by default, and provides shared fixtures for
route tests.
"""

import asyncio
import sys
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

import pytest

# tests/ 的上一層即為 backend/ 根目錄
# The parent of tests/ is the backend/ root.
_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.infrastructure.llm import routing as _routing  # noqa: E402 - 須在 sys.path 設定之後

# _no_real_llm_routes_db 會把 _fetch_choices 換成空結果；在任何 patch 之前留一份原函式給
# 需要真表的 fixture
_REAL_FETCH_CHOICES = _routing._fetch_choices


@pytest.fixture(autouse=True)
def _no_local_llm_endpoints():
    """Keep the developer's LLM settings out of the tests, and never reach a real LLM service.

    不讓開發機 .env 的 LLM 設定影響測試，也絕不連到真的 LLM 服務。

    ``LLM_SERVICE_URL`` and ``LLM_SERVICE_API_KEY`` are emptied, so a request to the LLM service fails at once
    with "not configured" instead of reaching whatever the local ``.env`` points to; the endpoint catalog starts
    empty (unavailable). Every ``AUDIO_*`` / ``STT_*`` setting goes back to its declared default, the same as CI,
    which has no ``.env``. Tests that need endpoints use :func:`llm_whitelist` or install a
    ``tests.fake_llm_service.FakeLLMService`` themselves.

    ``LLM_SERVICE_URL`` 與 ``LLM_SERVICE_API_KEY`` 清空，所以對 LLM 服務的請求會立刻以「未設定」失敗，不會連到
    本機 ``.env`` 指的那個服務；端點目錄從空的（不可用）開始。所有 ``AUDIO_*`` / ``STT_*`` 設定還原成宣告的
    預設值，和沒有 ``.env`` 的 CI 相同。需要端點的測試用 ``llm_whitelist``，或自己裝一個
    ``tests.fake_llm_service.FakeLLMService``。
    """
    from app.api import health
    from app.core.config import Settings, settings
    from app.infrastructure.llm import catalog

    with ExitStack() as stack:
        for name in ("LLM_SERVICE_URL", "LLM_SERVICE_API_KEY"):
            stack.enter_context(mock.patch.object(settings, name, ""))
        for name, field in Settings.model_fields.items():
            if name.startswith(("AUDIO_", "STT_")):
                stack.enter_context(mock.patch.object(settings, name, field.default))
        catalog.reset()
        health.reset_llm_service_cache()
        yield
        catalog.reset()
        health.reset_llm_service_cache()


@pytest.fixture(autouse=True)
def _no_real_llm_routes_db():
    """LLM 路由預設讀到「沒有任何設定」，不碰 .env 指向的真實語料庫。

    handler 或服務層的測試走到 ``await XXX_LLM.client()`` 時，否則會讀開發機的真實 DB。
    一般需要真表的測試用 :func:`llm_route_db`；記憶體 SQLite、缺表等特殊情境見
    ``test_llm_routing.py``。

    By default routing sees no stored settings and never opens the real
    database.
    """
    with mock.patch.object(_routing, "_fetch_choices", mock.AsyncMock(return_value={})):
        _routing.invalidate_cache()
        _routing._db_failing = False
        yield
        _routing.invalidate_cache()
        _routing._db_failing = False


@pytest.fixture
def llm_route_db(tmp_path):
    """建一個只有 ``cfg_capability_routes`` 表的暫存 SQLite，讓路由與寫入服務都讀寫它。

    以 ``NullPool`` 每次操作都開新連線，可跨 ``asyncio.run`` 與 TestClient 的事件迴圈使用。

    A temporary SQLite database holding only ``cfg_capability_routes``, used by both the
    resolver and the write service; ``NullPool`` lets it span event loops.

    Yields:
        session 工廠。The session factory.
    """
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool
    from sqlmodel import SQLModel

    from app.infrastructure.database.models import CapabilityRouteSetting

    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'routes.db').as_posix()}", poolclass=NullPool)

    async def create_table() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(
                lambda sync_conn: SQLModel.metadata.create_all(sync_conn, tables=[CapabilityRouteSetting.__table__])
            )

    asyncio.run(create_table())
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    with mock.patch("app.infrastructure.database.corpus_database.corpus_async_session_factory", session_factory), \
         mock.patch.object(_routing, "_fetch_choices", _REAL_FETCH_CHOICES):
        _routing.invalidate_cache()
        yield session_factory
    asyncio.run(engine.dispose())


@pytest.fixture
def llm_whitelist():
    """常用的白名單：google（.env 那一層）＋中轉站 yinli（m1, m2）＋ claude-code（opus@low|high、sonnet@high、haiku）。

    端點定義在 LLM 服務，所以這裡裝的是一個照契約回應的假服務，並把它的端點清單放進後端的端點目錄；``.env``
    那一層指向 google / gemini-3.5-flash。「試建檢查」（``POST /v1/check``）由假服務回答，不會呼叫任何模型。

    A typical allowlist, served by a fake LLM service whose endpoint list is already in the backend's catalog.

    Yields:
        假服務（可以改它的 ``endpoints`` 再 ``publish()``，或用 ``queue()`` 排下一個回應）。The fake service.
    """
    from app.core.config import settings
    from tests.fake_llm_service import WHITELIST_ENDPOINTS, FakeLLMService

    service = FakeLLMService(WHITELIST_ENDPOINTS)
    with service.installed(), mock.patch.multiple(settings, LLM_PROVIDER="google", LLM_MODEL_NAME="gemini-3.5-flash"):
        service.publish()
        yield service


@pytest.fixture
def declare_route_key():
    """在測試期間宣告用途鍵，結束時移除（不動正式模組宣告的鍵）。

    Declare route keys for the duration of a test.

    Yields:
        ``declare(key, description)`` 函式。A function declaring a key.
    """
    added: list[str] = []

    def declare(key: str, description: str = "測試用途"):
        route = _routing.route(key, description, {"llm"})
        added.append(key)
        return route

    yield declare
    for key in added:
        _routing._DECLARED.pop(key, None)


@pytest.fixture(autouse=True)
def draft_slot():
    """每個測試都從空的建卡槽位開始；背景生成改成收集起來，由測試自己執行（server_drafts 計畫書）。

    Start every test with an empty create slot; background generations are
    collected for the test to run.

    TestClient 每個請求各用一個事件迴圈，請求結束時留在上面的 task 會被丟掉，所以不用 ``create_task``。

    Yields:
        還沒執行的背景生成（coroutine）清單。The pending background generations.
    """
    from app.services.create_session import create_session

    pending: list = []
    create_session.current = None
    create_session._task = None
    # 每個 asyncio.run 都是新的事件迴圈：換一把新鎖，避免鎖綁在舊迴圈上
    create_session._lock = asyncio.Lock()
    create_session._spawn = pending.append
    yield pending
    for coro in pending:
        coro.close()
    create_session.current = None
    create_session._task = None
    create_session._spawn = asyncio.create_task
