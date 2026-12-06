"""LLM 模型路由測試（模型路由計畫 D1 / D2 / D4）。

Tests for route-key declaration, the route → global → ``.env`` resolution
order, whitelist enforcement on stored rows (the whitelist is the LLM
service's endpoint list), the in-process cache, the DB-failure fallback
(database errors only), and how resolved settings reach the factory and the
LLM service.
"""

import asyncio
import importlib
import logging
from unittest import mock

import pytest
from sqlalchemy.exc import InvalidRequestError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlmodel import SQLModel

from app.core.config import settings
from app.core.exceptions import FailureKind, LLMServiceError
from app.infrastructure.database.models import CapabilityRouteSetting
from app.infrastructure.llm import catalog, routing
from app.infrastructure.llm.base import OMIT_EFFORT
from app.infrastructure.llm.remote_client import RemoteLLMClient
from app.infrastructure.llm.routing import (
    GLOBAL_ROUTE_KEY,
    Route,
    RouteChoice,
    list_route_keys,
)
from tests.fake_llm_service import FakeLLMService, endpoint, error_response

# conftest 的 autouse fixture 會把 _fetch_choices 換成空結果；真表測試要用原函式
_REAL_FETCH_CHOICES = routing._fetch_choices

# 本計畫為現有呼叫點取的鍵（D2 表）與宣告它們的模組
_PRODUCTION_ROUTES = {
    "expression_correction": "app.services.task_handlers.expression_handler",
    "jp_verb_pair": "app.services.task_handlers.jp_verbs.verb_pair",
    "jp_core_verb": "app.services.task_handlers.jp_verbs.core_verb",
    "jp_verb_reading": "app.services.jp_verb_reading_service",
    "person_profile": "app.services.person_profile_ingest",
    "person_profile.fill": "app.services.person_profile_fill",
    "person_profile.topics": "app.services.person_profile_topics",
    "tts.style": "app.services.tts_style",
}


@pytest.fixture(autouse=True)
def _isolated_declarations():
    """測試中宣告的鍵在結束後移除；正式模組先 import，它們的鍵不會被誤刪。"""
    for module in _PRODUCTION_ROUTES.values():
        importlib.import_module(module)
    before = set(routing._DECLARED)
    yield
    for key in set(routing._DECLARED) - before:
        del routing._DECLARED[key]


def _endpoints() -> list[dict]:
    return [
        endpoint("claude-code", "claude-code", ("opus@low|high", "haiku")),
        endpoint("google", "openai", ("gemini-3.5-flash",)),
        endpoint("yinli", "openai", ("m1", "m2")),
    ]


@pytest.fixture
def whitelist():
    """LLM 服務列出的端點：google（.env 那一層）＋中轉站 yinli＋claude-code 白名單；清單已在後端的端點目錄裡。"""
    service = FakeLLMService(_endpoints())
    with service.installed(), mock.patch.multiple(settings, LLM_PROVIDER="google", LLM_MODEL_NAME="gemini-3.5-flash"):
        service.publish()
        yield service


def _rows(**choices: RouteChoice):
    """以 ``_fetch_choices`` 回傳指定的 ``llm`` 設定列（route_key → 選擇）。

    ``*`` 不是合法的關鍵字參數名，以 ``GLOBAL`` 代表全域。
    """
    stored = {(GLOBAL_ROUTE_KEY if key == "GLOBAL" else key): value for key, value in choices.items()}
    return mock.patch.object(routing, "_fetch_choices", mock.AsyncMock(return_value={"llm": stored}))


def _resolve(key: str):
    return asyncio.run(routing.resolve(key))


# ----------------------------------------------------------------------
# 宣告（Declaration）
# ----------------------------------------------------------------------


@pytest.mark.parametrize("key", ["scenario.ask", "jp_verb-pair.child-card", "A1", "x" * 64])
def test_free_form_keys_are_accepted(key):
    """用途鍵可自由命名，含 . _ -（. 只用來分兩層）。"""
    route = routing.route(key, "測試", {"llm"})
    assert route.key == key
    assert route in list_route_keys()


@pytest.mark.parametrize(
    "key", ["*", "", "has space", "中文", "x" * 65, "a/b", "a\n", "a.b.c", ".a", "a.", "a..b"]
)
def test_invalid_keys_raise(key):
    """不合規的鍵在宣告當下拋錯；直接建構 Route 也一樣。"""
    with pytest.raises(ValueError, match="不合規"):
        routing.route(key, "測試", {"llm"})
    with pytest.raises(ValueError, match="不合規"):
        Route(key, "測試")


@pytest.mark.parametrize("capabilities", [set(), {"tts"}, {"llm", "image_llm"}])
def test_unknown_or_empty_capabilities_raise(capabilities):
    """能力必須是程式支援的能力的非空子集；直接建構 Route 也一樣。"""
    with pytest.raises(ValueError, match="能力不合規"):
        routing.route("cap.test", "測試", capabilities)
    with pytest.raises(ValueError, match="能力不合規"):
        Route("cap.test", "測試", frozenset(capabilities))


def test_duplicate_key_raises():
    """重複宣告在 import 時就會被發現。"""
    routing.route("dup.key", "第一次", {"llm"})
    with pytest.raises(ValueError, match="重複宣告"):
        routing.route("dup.key", "第二次", {"llm"})


def test_route_is_immutable():
    """用途鍵物件不可變，登記表的鍵與物件不會脫節。"""
    route = routing.route("frozen.key", "測試", {"llm"})
    with pytest.raises(AttributeError):
        route.key = "other"  # type: ignore[misc]


def test_list_route_keys_sorted():
    """清單依鍵排序。"""
    routing.route("zz.test", "z", {"llm"})
    routing.route("aa.test", "a", {"llm"})
    keys = [route.key for route in list_route_keys()]
    assert keys == sorted(keys)


@pytest.mark.parametrize(("key", "module"), sorted(_PRODUCTION_ROUTES.items()))
def test_call_sites_declare_their_keys(key, module):
    """現有呼叫點的模組在模組層宣告各自的用途鍵，且已登記。"""
    declared = [
        value for value in vars(importlib.import_module(module)).values()
        if isinstance(value, Route)
    ]
    assert [route.key for route in declared] == [key]
    assert routing._DECLARED[key] is declared[0]


# ----------------------------------------------------------------------
# 解析順序（Resolution order）
# ----------------------------------------------------------------------


def test_no_rows_resolves_to_env(whitelist):
    """DB 沒有任何設定：走 .env 那一層。"""
    with _rows():
        resolved = _resolve("jp_verb_pair")

    assert resolved.source == "env"
    assert resolved.choice is None
    assert (resolved.endpoint, resolved.model, resolved.effort) == ("google", "gemini-3.5-flash", None)
    assert resolved.rejected == ()
    assert resolved.db_unavailable is False


def test_global_row_applies_when_route_has_none(whitelist):
    """用途沒有設定時用全域。"""
    with _rows(GLOBAL=RouteChoice("yinli", "m1", None)):
        resolved = _resolve("jp_verb_pair")

    assert resolved.source == "global"
    assert (resolved.endpoint, resolved.model) == ("yinli", "m1")


def test_route_row_beats_global(whitelist):
    """用途有設定時優先於全域。"""
    with _rows(
        GLOBAL=RouteChoice("yinli", "m1", None),
        jp_verb_pair=RouteChoice("claude-code", "opus", "high"),
    ):
        resolved = _resolve("jp_verb_pair")
        other = _resolve("expression_correction")

    assert (resolved.source, resolved.endpoint, resolved.effort) == ("route", "claude-code", "high")
    assert other.source == "global"


def test_dotted_key_does_not_fall_back_to_its_prefix(whitelist):
    """三層：``scenario.ask`` 沒設定時直接用全域，不再先找 ``scenario``（「.」只是命名）。"""
    with _rows(scenario=RouteChoice("yinli", "m2", None), GLOBAL=RouteChoice("yinli", "m1", None)):
        resolved = _resolve("scenario.ask")
    assert (resolved.source, resolved.model) == ("global", "m1")

    routing.invalidate_cache()
    with _rows(**{"scenario.ask": RouteChoice("yinli", "m1", None), "scenario": RouteChoice("yinli", "m2", None)}):
        resolved = _resolve("scenario.ask")
    assert (resolved.source, resolved.model) == ("route", "m1")


def test_invalid_own_row_is_skipped_for_the_global(whitelist):
    """用途自己的設定不在白名單時跳過它、改用全域，並記在 rejected。"""
    with _rows(**{"scenario.ask": RouteChoice("gone", "m2", None)}, GLOBAL=RouteChoice("yinli", "m1", None)):
        resolved = _resolve("scenario.ask")
    assert resolved.source == "global"
    assert [layer.route_key for layer in resolved.rejected] == ["scenario.ask"]


def test_global_key_resolves_global_then_env(whitelist):
    """查 ``*`` 本身：全域 → .env。"""
    with _rows(GLOBAL=RouteChoice("yinli", "m1", None)):
        assert _resolve(GLOBAL_ROUTE_KEY).source == "global"
    routing.invalidate_cache()
    with _rows():
        assert _resolve(GLOBAL_ROUTE_KEY).source == "env"


def test_empty_effort_normalizes_to_none():
    """DB 存的 effort 空字串視同 None（模型不使用 effort）。"""
    assert RouteChoice("yinli", "m1", "").effort is None


# ----------------------------------------------------------------------
# 白名單（Whitelist enforcement）
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("choice", "fragment"),
    [
        (RouteChoice("gone", "m1", None), "端點 'gone' 不存在"),
        (RouteChoice("yinli", "m9", None), "模型 'm9' 不在端點 'yinli' 的白名單"),
        (RouteChoice("claude-code", "opus", "max"), "effort 'max' 不在模型 'opus' 的白名單"),
        (RouteChoice("claude-code", "opus", None), "effort '（未設定）' 不在模型 'opus' 的白名單"),
        (RouteChoice("claude-code", "haiku", "high"), "不使用 effort"),
        (RouteChoice("yinli", "m1", "high"), "不使用 effort"),
        (RouteChoice("", "gemini-3.5-flash", None), "不存在"),
    ],
)
def test_row_outside_whitelist_falls_back(whitelist, choice, fragment, caplog):
    """不在白名單的設定不使用、退回下一層，記 WARNING 並列在 rejected。"""
    with _rows(GLOBAL=RouteChoice("yinli", "m1", None), jp_verb_pair=choice), \
         caplog.at_level(logging.WARNING, logger=routing.__name__):
        resolved = _resolve("jp_verb_pair")

    assert resolved.source == "global"
    assert [layer.route_key for layer in resolved.rejected] == ["jp_verb_pair"]
    assert fragment in resolved.rejected[0].reason
    assert fragment in caplog.text


def test_unlisted_endpoint_is_reported_distinctly(whitelist):
    """服務沒有列為可選的端點與「不存在」分開報，並帶上服務說的原因。"""
    whitelist.endpoints.append(endpoint("hidden", "openai", ("m1",), listed=False, problem="API_KEY 未設定"))
    whitelist.publish()
    with _rows(jp_verb_pair=RouteChoice("hidden", "m1", None)):
        resolved = _resolve("jp_verb_pair")

    assert resolved.source == "env"
    assert "端點 'hidden' 不可選（API_KEY 未設定）" in resolved.rejected[0].reason


def test_without_a_catalog_db_rows_are_used_unchecked():
    """抓不到 LLM 服務的端點清單：DB 的設定不比對白名單就採用（不能因為服務停擺就把設定丟掉）；
    最後把關的是服務。"""
    with _rows(jp_verb_pair=RouteChoice("anything", "any-model", "max")):
        resolved = _resolve("jp_verb_pair")

    assert catalog.current() is None
    assert (resolved.source, resolved.endpoint, resolved.model, resolved.effort) == (
        "route", "anything", "any-model", "max",
    )
    assert resolved.rejected == ()


def test_resolution_fetches_the_catalog_when_there_is_none():
    """解析之前會先確定端點清單夠新：沒有清單就去抓，抓到之後白名單立刻生效。"""
    service = FakeLLMService(_endpoints())
    with service.installed(), _rows(jp_verb_pair=RouteChoice("yinli", "m9", None)):
        resolved = _resolve("jp_verb_pair")
        again = _resolve("jp_verb_pair")

    assert service.paths() == ["/v1/endpoints"]
    assert resolved.source == again.source == "env"
    assert "模型 'm9' 不在端點 'yinli' 的白名單" in resolved.rejected[0].reason


def test_both_layers_invalid_fall_back_to_env(whitelist):
    """用途與全域都失效時退回 .env，兩則原因依嘗試順序列出。"""
    with _rows(GLOBAL=RouteChoice("gone", "x", None), jp_verb_pair=RouteChoice("yinli", "m9", None)):
        resolved = _resolve("jp_verb_pair")

    assert resolved.source == "env"
    assert [layer.route_key for layer in resolved.rejected] == ["jp_verb_pair", "*"]


def test_env_layer_choice_is_always_whitelisted(whitelist):
    """「.env 那一層」的組合自動在白名單內，可被 DB 選用。"""
    with _rows(jp_verb_pair=RouteChoice("google", "gemini-3.5-flash", None)):
        assert _resolve("jp_verb_pair").source == "route"


def test_rejection_warned_once(whitelist, caplog):
    """同一則失效警告只記一次（每次生成都會解析）。"""
    with _rows(jp_verb_pair=RouteChoice("gone", "x", None)), \
         caplog.at_level(logging.WARNING, logger=routing.__name__):
        for _ in range(3):
            _resolve("jp_verb_pair")

    assert caplog.text.count("已不在白名單") == 1


# ----------------------------------------------------------------------
# 快取與 DB 失敗（Cache and DB failure）
# ----------------------------------------------------------------------


def _db_error() -> OperationalError:
    return OperationalError("SELECT ...", {}, Exception("no such table: capability_routes"))


def test_rows_cached_until_invalidated(whitelist):
    """設定讀一次後快取；invalidate_cache 後重新讀取。"""
    fetch = mock.AsyncMock(return_value={"llm": {"jp_verb_pair": RouteChoice("yinli", "m1", None)}})
    with mock.patch.object(routing, "_fetch_choices", fetch):
        _resolve("jp_verb_pair")
        _resolve("expression_correction")
        assert fetch.await_count == 1

        fetch.return_value = {"llm": {"jp_verb_pair": RouteChoice("yinli", "m2", None)}}
        routing.invalidate_cache()
        assert _resolve("jp_verb_pair").model == "m2"
        assert fetch.await_count == 2


@pytest.mark.parametrize(
    "error",
    [PoolTimeoutError("QueuePool limit reached"), ConnectionRefusedError("connection refused")],
    ids=["pool-timeout", "os-error"],
)
def test_other_db_errors_also_fall_back(whitelist, error):
    """連線池逾時與網路錯誤同樣視為 DB 異常，退回 .env 並標記 db_unavailable。"""
    with mock.patch.object(routing, "_fetch_choices", mock.AsyncMock(side_effect=error)):
        resolved = _resolve("jp_verb_pair")

    assert (resolved.source, resolved.db_unavailable) == ("env", True)


def test_db_failure_falls_back_to_env_and_retries(whitelist, caplog):
    """DB 異常：退回 .env、只在故障開始時記 WARNING（附 traceback）；失敗不快取，下次重試。"""
    fetch = mock.AsyncMock(side_effect=_db_error())
    with mock.patch.object(routing, "_fetch_choices", fetch), \
         caplog.at_level(logging.WARNING, logger=routing.__name__):
        first = _resolve("jp_verb_pair")
        assert _resolve("jp_verb_pair").source == "env"

    assert (first.source, first.db_unavailable) == ("env", True)
    assert fetch.await_count == 2
    warnings = [record for record in caplog.records if "讀取能力路由設定" in record.getMessage()]
    assert len(warnings) == 1
    assert warnings[0].exc_info is not None
    assert "capability_routes" in warnings[0].getMessage()


def test_db_recovery_logged_and_next_failure_warned_again(whitelist, caplog):
    """故障 → 恢復記 INFO；恢復後再故障會再記 WARNING。"""
    fetch = mock.AsyncMock(side_effect=[_db_error(), {}])
    with mock.patch.object(routing, "_fetch_choices", fetch), \
         caplog.at_level(logging.INFO, logger=routing.__name__):
        _resolve("jp_verb_pair")
        _resolve("jp_verb_pair")
        routing.invalidate_cache()
        fetch.side_effect = _db_error()
        _resolve("jp_verb_pair")

    messages = [record.getMessage() for record in caplog.records]
    assert sum("讀取能力路由設定" in message for message in messages) == 2
    assert sum("已恢復讀取" in message for message in messages) == 1


@pytest.mark.parametrize(
    "error",
    [
        AttributeError("'CapabilityRouteSetting' object has no attribute 'effort'"),
        InvalidRequestError("mapper 設定錯誤"),
        ModuleNotFoundError("app.infrastructure.database.models"),
    ],
    ids=["attribute", "orm-config", "import"],
)
def test_programming_error_is_not_swallowed(whitelist, error):
    """程式錯誤（屬性、ORM 設定、import）不當成 DB 故障，照常往上拋。"""
    fetch = mock.AsyncMock(side_effect=error)
    with mock.patch.object(routing, "_fetch_choices", fetch), pytest.raises(type(error)):
        _resolve("jp_verb_pair")


# ----------------------------------------------------------------------
# 交給工廠（Handing off to the factory）
# ----------------------------------------------------------------------


def test_env_layer_calls_factory_without_arguments(whitelist):
    """.env 那一層以不帶參數的 create_llm_client() 建立——與導入路由前相同。"""
    route = routing.route("test.env", "測試", {"llm"})
    with _rows(), mock.patch.object(routing.factory, "create_llm_client") as create:
        client = asyncio.run(route.client())

    create.assert_called_once_with()
    assert client is create.return_value


@pytest.mark.parametrize(
    ("choice", "expected_effort"),
    [
        (RouteChoice("claude-code", "opus", "low"), "low"),
        (RouteChoice("claude-code", "haiku", None), OMIT_EFFORT),
        (RouteChoice("yinli", "m1", None), OMIT_EFFORT),
    ],
)
def test_db_layer_passes_endpoint_model_effort(whitelist, choice, expected_effort):
    """DB 層傳端點、模型與 effort；模型不使用 effort 時傳 OMIT_EFFORT。"""
    route = routing.route("test.db", "測試", {"llm"})
    with _rows(**{"test.db": choice}), \
         mock.patch.object(routing.factory, "create_llm_client") as create:
        asyncio.run(route.client())

    create.assert_called_once_with(
        endpoint=choice.endpoint, model=choice.model, effort=expected_effort
    )


def test_db_layer_construction_failure_raises_with_context(whitelist, caplog):
    """DB 層建立失敗（存的模型是空的）不退回 .env：記 ERROR 補路由脈絡後原樣拋出。"""
    route = routing.route("test.fail", "測試", {"llm"})
    error = LLMServiceError("模型名為空")
    with _rows(**{"test.fail": RouteChoice("claude-code", "opus", "high")}), \
         mock.patch.object(routing.factory, "create_llm_client", side_effect=error), \
         caplog.at_level(logging.ERROR, logger=routing.__name__), \
         pytest.raises(LLMServiceError) as exc_info:
        asyncio.run(route.client())

    assert exc_info.value is error
    assert "LLM 用途 'test.fail' 依 route 層設定" in caplog.text
    # 脈絡也跟著例外走（handler / TG 回報時看得到是哪個設定造成的）
    assert any("test.fail" in note for note in getattr(exc_info.value, "__notes__", []))


# ----------------------------------------------------------------------
# 真實資料表（Real table, in-memory SQLite）
# ----------------------------------------------------------------------


def _run_against_sqlite(rows: list[CapabilityRouteSetting], key: str, *, create_table: bool = True):
    """建一個記憶體 SQLite（可選擇不建表），寫入設定列，讓路由模組以原函式讀它。"""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def scenario():
        if create_table:
            async with engine.begin() as conn:
                await conn.run_sync(
                    lambda sync_conn: SQLModel.metadata.create_all(
                        sync_conn, tables=[CapabilityRouteSetting.__table__]
                    )
                )
            async with session_factory() as session:
                session.add_all(rows)
                await session.commit()
        try:
            return await routing.resolve(key)
        finally:
            await engine.dispose()

    routing.invalidate_cache()
    with mock.patch.object(routing, "_fetch_choices", _REAL_FETCH_CHOICES), \
         mock.patch("app.infrastructure.database.corpus_database.corpus_async_session_factory", session_factory):
        return asyncio.run(scenario())


def test_reads_rows_from_real_table(whitelist):
    """從真實的 capability_routes 讀出設定並解析；effort 空字串視同 None。"""
    rows = [
        CapabilityRouteSetting(capability="llm", route_key="*", provider="yinli", model="m1", effort="", updated_by="api"),
        CapabilityRouteSetting(
            capability="llm", route_key="jp_verb_pair", provider="claude-code", model="opus", effort="high", updated_by="tg:1"
        ),
    ]
    resolved = _run_against_sqlite(rows, "jp_verb_pair")
    fallback = _run_against_sqlite(
        [CapabilityRouteSetting(capability="llm", route_key="*", provider="yinli", model="m1", effort="", updated_by="api")],
        "expression_correction",
    )

    assert (resolved.source, resolved.endpoint, resolved.model, resolved.effort) == (
        "route", "claude-code", "opus", "high",
    )
    assert (fallback.source, fallback.endpoint, fallback.effort) == ("global", "yinli", None)


def test_missing_table_falls_back_to_env(whitelist, caplog):
    """資料表不存在（例如尚未建表）：退回 .env，警告點出 cfg_capability_routes。"""
    with caplog.at_level(logging.WARNING, logger=routing.__name__):
        resolved = _run_against_sqlite([], "jp_verb_pair", create_table=False)

    assert resolved.source == "env"
    assert "no such table: cfg_capability_routes" in caplog.text


def test_no_corpus_connection_falls_back_to_env(whitelist, caplog):
    """語料庫連線沒建起來（設定是空的）：和其他資料庫故障一樣退回 .env、標記 db_unavailable。"""
    routing.invalidate_cache()
    with mock.patch.object(routing, "_fetch_choices", _REAL_FETCH_CHOICES), \
         mock.patch("app.infrastructure.database.corpus_database.corpus_async_session_factory", None), \
         caplog.at_level(logging.WARNING, logger=routing.__name__):
        resolved = _resolve("jp_verb_pair")

    assert (resolved.source, resolved.db_unavailable) == ("env", True)
    assert "MySQL 語料庫連線尚未設定" in caplog.text


# ----------------------------------------------------------------------
# 端到端：DB 選擇 → 用途鍵 → 真實工廠與客戶端 → 假的 LLM 服務（不 mock 工廠）
# ----------------------------------------------------------------------

_SCHEMA: dict[str, object] = {"type": "object", "properties": {"word": {"type": "string"}}, "required": ["word"]}


def _generate(client):
    return asyncio.run(client.generate_structured_data("system", "user", _SCHEMA))


def test_db_choice_builds_a_client_for_that_endpoint(whitelist):
    """DB 選了中轉站：route.client() 建出指向該端點與模型的客戶端，標籤前綴為端點 ID，請求帶著用途鍵。"""
    route = routing.route("test.e2e_relay", "測試", {"llm"})
    with _rows(**{"test.e2e_relay": RouteChoice("yinli", "m1", None)}):
        client = asyncio.run(route.client())
        result = _generate(client)

    body = whitelist.bodies("/v1/structured")[0]
    assert isinstance(client, RemoteLLMClient)
    assert client.model_label == result.model_name == "(yinli)m1"
    assert (body["endpoint"], body["model"], body["metadata"]) == ("yinli", "m1", {"route_key": "test.e2e_relay"})


def test_db_choice_without_effort_tells_the_service_to_send_none(whitelist):
    """DB 選了不帶 effort 的 CLI 模型：請求明確要求不傳 effort，標籤沒有 @。"""
    route = routing.route("test.e2e_cli", "測試", {"llm"})
    with _rows(**{"test.e2e_cli": RouteChoice("claude-code", "haiku", None)}):
        client = asyncio.run(route.client())
        _generate(client)

    body = whitelist.bodies("/v1/structured")[0]
    assert body.get("omit_effort") is True and "effort" not in body
    assert client.model_label == "(claude-code)haiku"


def test_env_layer_lets_the_service_pick_the_default_effort(whitelist):
    """.env 那一層：請求不帶 effort 也不帶 omit_effort，由服務用端點的預設；標籤已經算進那個預設。"""
    route = routing.route("test.e2e_env", "測試", {"llm"})
    with _rows(), mock.patch.multiple(settings, LLM_PROVIDER="claude-code", LLM_MODEL_NAME="opus"):
        client = asyncio.run(route.client())
        result = _generate(client)

    body = whitelist.bodies("/v1/structured")[0]
    assert "effort" not in body and "omit_effort" not in body
    assert client.model_label == result.model_name == "(claude-code)opus@high"


def test_config_failure_at_generation_carries_the_route_context(whitelist, caplog):
    """服務在生成時回報設定有誤（例如金鑰沒設）：不退回下一層，例外原樣拋出、補上是哪個用途的哪一層設定。"""
    route = routing.route("test.cfgfail", "測試", {"llm"})
    whitelist.queue("/v1/structured", error_response(502, "LLM_CONFIG", "API_KEY 未設定。", "config", False))
    with _rows(**{"test.cfgfail": RouteChoice("yinli", "m1", None)}), \
         caplog.at_level(logging.ERROR, logger="app.infrastructure.llm.remote_client"):
        client = asyncio.run(route.client())
        with pytest.raises(LLMServiceError) as exc_info:
            _generate(client)

    assert exc_info.value.kind is FailureKind.CONFIG and exc_info.value.message == "API_KEY 未設定。"
    assert any("LLM 用途 'test.cfgfail' 依 route 層設定" in note for note in exc_info.value.__notes__)
    assert "LLM 用途 'test.cfgfail' 依 route 層設定（yinli / m1 / None）" in caplog.text


def test_other_failures_at_generation_get_no_route_context(whitelist):
    """不是設定的問題（額度、上游錯誤）：不附路由脈絡，改設定也沒有用。"""
    route = routing.route("test.quota", "測試", {"llm"})
    whitelist.queue("/v1/structured", error_response(502, "LLM_QUOTA_EXCEEDED", "Quota exceeded", "quota", False))
    with _rows(**{"test.quota": RouteChoice("yinli", "m1", None)}):
        client = asyncio.run(route.client())
        with pytest.raises(LLMServiceError) as exc_info:
            _generate(client)

    assert not getattr(exc_info.value, "__notes__", [])


def test_env_layer_config_failure_gets_no_route_context(whitelist):
    """.env 那一層的設定有誤：原樣拋出，不加路由脈絡（那不是管理介面改得到的設定）。"""
    route = routing.route("test.envcfg", "測試", {"llm"})
    whitelist.queue("/v1/structured", error_response(502, "LLM_CONFIG", "API_KEY 未設定。", "config", False))
    with _rows():
        client = asyncio.run(route.client())
        with pytest.raises(LLMServiceError) as exc_info:
            _generate(client)

    assert not getattr(exc_info.value, "__notes__", [])


def test_env_layer_construction_failure_is_raised_unchanged(whitelist):
    """.env 那一層建立失敗（LLM_MODEL_NAME 是空的）：原樣拋出同一個 LLMServiceError，
    不加路由脈絡（沒有 DB 設定可改），也不會因為沒有選擇而變成 AttributeError。"""
    route = routing.route("test.envfail", "測試", {"llm"})
    error = LLMServiceError("模型名為空")
    with _rows(), \
         mock.patch.object(routing.factory, "create_llm_client", side_effect=error), \
         pytest.raises(LLMServiceError) as exc_info:
        asyncio.run(route.client())

    assert exc_info.value is error
    assert not getattr(exc_info.value, "__notes__", [])
