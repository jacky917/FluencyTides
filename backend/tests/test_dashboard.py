"""儀表板 API 與服務的測試（計畫書 docs/archive/dashboard_stats_FEAT_2026-11-28.md）。

Tests for ``GET /api/v1/dashboard`` and ``dashboard_service`` against a fake
AnkiConnect: every section's numbers, the disjoint state searches, sections
failing on their own (Anki down, timeouts), the 60-second cache that keeps
only fully successful responses, the review trend's zero-filling, Anki's
"today" and the streak, and the API key on the real app. Also the
``AnkiClient`` pieces the dashboard relies on: ``multi`` sending v6
envelopes and the last-sync record.
"""

import asyncio
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import dashboard as dashboard_api
from app.core.config import settings
from app.core.dependencies import get_anki_client
from app.infrastructure.anki.client import (
    AnkiActionError,
    AnkiClient,
    AnkiConnectError,
    AnkiConnectTimeoutError,
    SyncRecord,
)
from app.infrastructure.call_record import speech_eval_calls, text_llm_calls
from app.schemas.dashboard import DatabaseStatus
from app.services import dashboard_service
from app.services.create_session import get_create_session
from app.services.dashboard_service import (
    DashboardCache,
    anki_today,
    build_trend,
    read_counts,
)

# 自動套用的 fixture 會把這兩個換成固定值；先留住真的，給測試它們本身的測試用。
# The autouse fixture replaces these two; keep the real ones for their own tests.
real_check_database = dashboard_service.check_database
real_read_llm_settings = dashboard_service.read_llm_settings
from app.services.task_handlers.registry import CreatorNotFoundError

TODAY = date(2026, 11, 28)


class FakeAnki:
    """以搜尋語句對照表回答 AnkiConnect 動作，記下每次 multi。Answers actions from canned data."""

    def __init__(self) -> None:
        self.decks = ["Default", "日本語", "日本語::外語糾錯", "English"]
        self.models = ["Expression_Master_Dark", "Speaking_Coach_Dark", "Basic"]
        # 查詢 → 回傳的 ID 串列（卡片、筆記分開）；沒列到的查詢回空串列
        self.ids: dict[str, list[int]] = {}
        self.note_ids: dict[str, list[int]] = {}
        self.deck_stats = {
            "1": {"deck_id": 1, "name": "Default", "new_count": 0, "learn_count": 0, "review_count": 1,
                  "total_in_deck": 3},
            "2": {"deck_id": 2, "name": "日本語", "new_count": 5, "learn_count": 2, "review_count": 10,
                  "total_in_deck": 40},
            "3": {"deck_id": 3, "name": "English", "new_count": 3, "learn_count": 0, "review_count": 4,
                  "total_in_deck": 9},
        }
        self.reviewed_today = 7
        self.by_day: list[list[object]] = [["2026-11-28", 7], ["2026-11-27", 20], ["2026-11-25", 5]]
        self.fail_with: Exception | None = None
        self.delay = 0.0
        self.multi_calls: list[list[dict]] = []
        self.find_cards_calls: list[str] = []
        self.version_calls = 0
        self.last_sync = None

    async def _maybe_fail(self) -> None:
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail_with:
            raise self.fail_with

    def _answer(self, action: str, params: dict) -> object:
        if action == "deckNames":
            return list(self.decks)
        if action == "modelNames":
            return list(self.models)
        if action == "findCards":
            return self.ids.get(params["query"], [])
        if action == "findNotes":
            return self.note_ids.get(params["query"], [])
        if action == "getDeckStats":
            return {key: row for key, row in self.deck_stats.items() if row["name"] in params["decks"]}
        if action == "getNumCardsReviewedToday":
            return self.reviewed_today
        if action == "getNumCardsReviewedByDay":
            return self.by_day
        raise AssertionError(f"unexpected action {action}")

    async def multi(self, actions: list[dict]) -> list[object]:
        await self._maybe_fail()
        self.multi_calls.append(actions)
        return [self._answer(item["action"], item.get("params") or {}) for item in actions]

    async def get_deck_names(self) -> list[str]:
        await self._maybe_fail()
        return list(self.decks)

    async def find_cards(self, query: str) -> list[int]:
        await self._maybe_fail()
        self.find_cards_calls.append(query)
        return self.ids.get(query, [])

    async def get_version(self) -> int:
        self.version_calls += 1
        await self._maybe_fail()
        return 6


def _handler(name: str, title: str, models: list[str]) -> SimpleNamespace:
    return SimpleNamespace(handler_name=name, title=title, supported_models=models)


class FakeRegistry:
    """只提供儀表板用到的兩個方法。Just the two methods the dashboard uses."""

    def __init__(self) -> None:
        self.handlers = [
            _handler("expression_master", "外語糾錯", ["Expression_Master_Dark"]),
            _handler("speaking_coach", "對話卡", ["Speaking_Coach_Dark"]),
            _handler("empty", "沒有筆記類型", []),
        ]

    def all_handlers(self) -> list[SimpleNamespace]:
        return self.handlers

    def get_creator(self, name: str) -> SimpleNamespace:
        if name == "speaking_coach":
            return SimpleNamespace(title="對話卡")
        raise CreatorNotFoundError(name)


class FakeSession:
    def __init__(self, snapshot: dict | None = None) -> None:
        self.current = snapshot

    def snapshot(self) -> dict | None:
        return self.current


def _populate(anki: FakeAnki) -> None:
    """總共 10 張卡、6 則筆記；狀態 2+1+3+3+1=10。10 cards, 6 notes; the states add up."""
    scoped = dashboard_service._scoped
    anki.ids.update({
        "deck:*": list(range(1, 11)),
        scoped("is:suspended"): [10],
        scoped("is:new -is:suspended"): [1, 2],
        scoped("is:learn -is:suspended"): [3],
        scoped("is:review -is:learn prop:ivl<21 -is:suspended"): [4, 5, 6],
        scoped("is:review -is:learn prop:ivl>=21 -is:suspended"): [7, 8, 9],
        scoped("added:7"): [1, 2],
        scoped("added:30"): [1, 2, 3, 4],
        scoped("tag:leech"): [9],
        'deck:"Default"': [1],
        'deck:"日本語"': [2, 3, 4, 5, 6, 7],
        'deck:"English"': [8, 9, 10],
        # 各卡片類型的卡片，加起來剛好是整個收藏。Each card type's cards; together they are the whole collection.
        scoped(r'(note:"Expression\_Master\_Dark")'): [1, 2, 3, 4, 7, 8],
        scoped(r'(note:"Speaking\_Coach\_Dark")'): [5, 6],
        scoped(r'(note:"Basic")'): [9, 10],
    })
    anki.note_ids.update({
        "deck:*": [101, 102, 103, 104, 105, 106],
        scoped(r'(note:"Expression\_Master\_Dark")'): [101, 102, 103],
        scoped(r'(note:"Speaking\_Coach\_Dark")'): [104],
        scoped(r'(note:"Basic")'): [105],
    })


@pytest.fixture
def anki() -> FakeAnki:
    fake = FakeAnki()
    _populate(fake)
    return fake


@pytest.fixture
def registry(monkeypatch) -> FakeRegistry:
    fake = FakeRegistry()
    monkeypatch.setattr(dashboard_api, "handler_registry", fake)
    return fake


@pytest.fixture(autouse=True)
def _fresh_cache_and_probes(monkeypatch):
    """每個測試一份新快取；資料庫與模型設定換成固定值（不連 MySQL），模型呼叫紀錄清空。"""
    monkeypatch.setattr(dashboard_api, "dashboard_cache", DashboardCache())

    async def database() -> DatabaseStatus:
        return DatabaseStatus(reachable=True)

    async def llm_settings() -> tuple[str | None, str | None, str | None]:
        return None, None, None

    monkeypatch.setattr(dashboard_service, "check_database", database)
    monkeypatch.setattr(dashboard_service, "read_llm_settings", llm_settings)
    # 模型呼叫紀錄是全域的；每個測試從空的開始。The call records are global: start each test empty.
    text_llm_calls.clear()
    speech_eval_calls.clear()
    monkeypatch.setattr(dashboard_service.clock, "now", lambda: datetime(2026, 11, 28, 12, 0, 0))
    # 時間的格式化依 APP_TIMEZONE；固定下來，不受本機 .env 影響。Pin the time zone used for formatting.
    monkeypatch.setattr(settings, "APP_TIMEZONE", "Asia/Tokyo")


@pytest.fixture
def session() -> FakeSession:
    return FakeSession()


@pytest.fixture
def client(anki, registry, session) -> TestClient:
    app = FastAPI()
    app.include_router(dashboard_api.router, prefix="/api/v1")
    app.dependency_overrides[get_anki_client] = lambda: anki
    app.dependency_overrides[get_create_session] = lambda: session
    return TestClient(app)


# ---------------------------------------------------------------------------
# 整份回應（The whole response）
# ---------------------------------------------------------------------------


def test_today_sums_top_level_decks_after_daily_limits(client):
    """今天到期是頂層牌組的 getDeckStats 加總；子牌組不另外加（Anki 的樹已含子牌組）。"""
    today = client.get("/api/v1/dashboard").json()["today"]

    assert today == {
        "ok": True,
        "data": {
            "new": {"count": 8, "query": "is:new -is:suspended"},
            "learn": {"count": 2, "query": "is:learn is:due"},
            "review": {"count": 15, "query": "is:review is:due -is:learn"},
            "reviewed": {"count": 7, "query": "rated:1"},
        },
        "error": None,
    }


def test_counts_states_add_up_and_carry_their_queries(client):
    counts = client.get("/api/v1/dashboard").json()["counts"]["data"]

    assert (counts["notes"], counts["cards"]) == (6, 10)
    states = counts["states"]
    assert {key: states[key]["count"] for key in ("new", "learn", "young", "mature", "suspended")} == {
        "new": 2, "learn": 1, "young": 3, "mature": 3, "suspended": 1,
    }
    assert states["other"] == 0
    # 回傳給卡片頁的搜尋語句不含 deck:*（卡片頁自己加）
    assert states["mature"]["query"] == "is:review -is:learn prop:ivl>=21 -is:suspended"
    assert counts["added_7"] == {"count": 2, "query": "added:7"}
    assert counts["added_30"]["count"] == 4


def test_counts_by_type_groups_note_types_by_handler_and_others_last(client):
    rows = client.get("/api/v1/dashboard").json()["counts"]["data"]["by_type"]

    assert [(row["handler"], row["title"], row["notes"]["count"]) for row in rows] == [
        ("expression_master", "外語糾錯", 3),
        ("speaking_coach", "對話卡", 1),
        (None, "其他", 1),  # Basic 不屬於任何 handler；沒有筆記類型的 handler 不列
    ]
    assert rows[0]["notes"]["query"] == '(note:"Expression\\_Master\\_Dark")'


def test_counts_by_type_splits_every_card_count(client):
    """每個類型的卡片、狀態與新增數是它的卡片和整個收藏各項計數的交集，各類型加起來等於整個收藏。"""
    counts = client.get("/api/v1/dashboard").json()["counts"]["data"]
    rows = counts["by_type"]

    assert [(row["cards"], row["states"], row["added_7"], row["added_30"]) for row in rows] == [
        (6, {"new": 2, "learn": 1, "young": 1, "mature": 2, "suspended": 0}, 2, 4),
        (2, {"new": 0, "learn": 0, "young": 2, "mature": 0, "suspended": 0}, 0, 0),
        (2, {"new": 0, "learn": 0, "young": 0, "mature": 1, "suspended": 1}, 0, 0),
    ]
    assert sum(row["cards"] for row in rows) == counts["cards"]
    for key in ("new", "learn", "young", "mature", "suspended"):
        assert sum(row["states"][key] for row in rows) == counts["states"][key]["count"]


def test_counts_by_deck_lists_top_level_decks_with_due(client):
    rows = client.get("/api/v1/dashboard").json()["counts"]["data"]["by_deck"]

    assert rows == [
        {"name": "Default", "cards": 1, "due": 1},
        {"name": "日本語", "cards": 6, "due": 17},
        {"name": "English", "cards": 3, "due": 7},
    ]


def test_counts_use_a_single_multi_round_trip_after_listing_names(anki, registry):
    """名稱一次、所有計數一次：兩次 multi，所有卡片計數都限定 deck:*。"""
    asyncio.run(read_counts(anki, registry))

    assert len(anki.multi_calls) == 2
    queries = [item["params"]["query"] for item in anki.multi_calls[1] if item["action"] == "findCards"]
    assert all(query.startswith("deck:") for query in queries)


def test_counts_report_other_when_states_do_not_add_up(anki, registry):
    anki.ids["deck:*"] = list(range(1, 13))  # 多兩張不在任何狀態裡

    counts = asyncio.run(read_counts(anki, registry))

    assert counts.states.other == 2


def test_reviews_section_fills_30_days_and_counts_streak(client):
    reviews = client.get("/api/v1/dashboard").json()["reviews"]["data"]

    assert len(reviews["days"]) == 30
    assert reviews["days"][-1] == {"date": "2026-11-28", "count": 7}
    assert reviews["days"][-2] == {"date": "2026-11-27", "count": 20}
    assert reviews["days"][-3] == {"date": "2026-11-26", "count": 0}
    assert (reviews["total"], reviews["average"], reviews["streak"]) == (32, 1.1, 2)


def test_system_reports_sha_anki_sync_database_and_model_calls(client, anki, monkeypatch):
    monkeypatch.setenv("APP_GIT_SHA", "0123abcdef")
    anki.last_sync = SyncRecord(
        at=datetime(2026, 11, 28, 3, 0, tzinfo=ZoneInfo("Asia/Tokyo")).timestamp(),
        ok=False,
        error="AnkiWeb 拒絕",
        kind="failed",
    )
    text_llm_calls.last_success = datetime(2026, 11, 28, 4, 0, tzinfo=ZoneInfo("Asia/Tokyo")).timestamp()

    system = client.get("/api/v1/dashboard").json()["system"]

    assert system["git_sha"] == "0123abcdef"
    assert system["anki"]["reachable"] is True
    assert system["anki"]["version"] == 6
    assert isinstance(system["anki"]["latency_ms"], int)
    assert system["anki"]["kind"] == "ok"
    assert system["last_sync"] == {
        "at": "2026-11-28T03:00:00+09:00", "ok": False, "kind": "failed", "error": "AnkiWeb 拒絕",
    }
    assert system["database"] == {"reachable": True, "error": None}
    assert system["text_llm"] == {
        "last_success_at": "2026-11-28T04:00:00+09:00", "last_failure_at": None, "last_error": None,
        "last_failure_source": None, "failing": False, "problem": None,
    }
    assert system["speech_eval"]["last_success_at"] is None
    assert system["llm_settings_error"] is None
    assert "models" not in system


def test_pending_shows_draft_with_title_and_leeches(client, session):
    session.current = {"handler": "speaking_coach", "status": "ready"}

    pending = client.get("/api/v1/dashboard").json()["pending"]

    assert pending == {
        "draft": {"handler": "speaking_coach", "title": "對話卡", "status": "ready"},
        "draft_error": None,
        "leeches": {"ok": True, "data": {"count": 1, "query": "tag:leech"}, "error": None},
    }


def test_pending_draft_of_unknown_creator_falls_back_to_its_name(client, session):
    session.current = {"handler": "gone", "status": "failed"}

    assert client.get("/api/v1/dashboard").json()["pending"]["draft"]["title"] == "gone"


# ---------------------------------------------------------------------------
# 區塊各自失敗（Sections fail on their own）
# ---------------------------------------------------------------------------


def test_anki_down_fails_only_the_anki_sections(client, anki, session):
    anki.fail_with = AnkiConnectError("無法連接到 AnkiConnect 伺服器")
    session.current = {"handler": "speaking_coach", "status": "generating"}

    response = client.get("/api/v1/dashboard")
    body = response.json()

    assert response.status_code == 200
    for name in ("today", "counts", "reviews"):
        assert body[name]["ok"] is False
        assert body[name]["data"] is None
        assert body[name]["error"]["code"] == "ANKI_UNREACHABLE"
    assert body["system"]["anki"] == {"reachable": False, "kind": "unreachable", "version": None, "latency_ms": None,
                                      "error": "無法連接到 AnkiConnect 伺服器"}
    assert body["system"]["database"]["reachable"] is True
    assert body["pending"]["draft"]["status"] == "generating"
    assert body["pending"]["leeches"]["ok"] is False
    assert body["pending"]["leeches"]["error"] == {"code": "ANKI_UNREACHABLE", "message": "無法連接到 AnkiConnect 伺服器"}


def test_anki_action_error_is_reported_as_anki_error(client, anki):
    anki.fail_with = AnkiActionError("getDeckStats: unsupported action")

    today = client.get("/api/v1/dashboard").json()["today"]

    assert today["error"]["code"] == "ANKI_ERROR"
    assert "unsupported action" in today["error"]["message"]


def test_slow_anki_times_out_per_section(client, anki, monkeypatch):
    monkeypatch.setattr(dashboard_service, "SECTION_TIMEOUT", 0.05)
    monkeypatch.setattr(dashboard_service, "PROBE_TIMEOUT", 0.05)
    anki.delay = 1.0

    body = client.get("/api/v1/dashboard").json()

    assert body["today"]["error"]["code"] == "TIMEOUT"
    assert body["system"]["anki"]["reachable"] is False
    assert body["system"]["anki"]["kind"] == "timeout"
    assert "沒有回應" in body["system"]["anki"]["error"]


def test_unexpected_error_in_a_section_is_internal_and_others_survive(client, anki):
    anki.deck_stats["2"] = {"name": "日本語"}  # 少了 new_count：KeyError

    body = client.get("/api/v1/dashboard").json()

    assert body["today"]["error"]["code"] == "INTERNAL"
    assert body["reviews"]["ok"] is True


# ---------------------------------------------------------------------------
# 快取（Cache）
# ---------------------------------------------------------------------------


def test_cache_serves_the_second_request_and_refresh_bypasses_it(client, anki):
    first = client.get("/api/v1/dashboard").json()
    calls = anki.version_calls
    second = client.get("/api/v1/dashboard").json()

    assert second == first
    assert anki.version_calls == calls

    client.get("/api/v1/dashboard", params={"refresh": "true"})
    assert anki.version_calls == calls + 1


def test_failed_response_is_not_cached(client, anki):
    anki.fail_with = AnkiConnectError("down")
    assert client.get("/api/v1/dashboard").json()["today"]["ok"] is False

    anki.fail_with = None
    assert client.get("/api/v1/dashboard").json()["today"]["ok"] is True


def _cacheable(value: bool = True) -> SimpleNamespace:
    return SimpleNamespace(cacheable=lambda: value)


def test_cache_expires_after_ttl():
    built: list[int] = []
    now = [0.0]

    async def build():
        built.append(1)
        return _cacheable()

    async def run() -> None:
        cache = DashboardCache(ttl=60)
        with mock.patch.object(dashboard_service.time, "monotonic", side_effect=lambda: now[0]):
            await cache.get(build)
            now[0] = 59.0
            await cache.get(build)
            now[0] = 61.0
            await cache.get(build)

    asyncio.run(run())
    assert len(built) == 2


def test_concurrent_requests_share_one_build():
    built: list[int] = []

    async def build():
        built.append(1)
        await asyncio.sleep(0.01)
        return _cacheable()

    async def run() -> None:
        cache = DashboardCache()
        await asyncio.gather(*(cache.get(build) for _ in range(5)))

    asyncio.run(run())
    assert len(built) == 1


def test_a_failed_refresh_drops_the_previous_cache():
    """重新整理發現失敗後，下一次請求不會再拿到較舊、看起來正常的資料。"""
    results = iter([_cacheable(True), _cacheable(False), _cacheable(True)])
    built: list[int] = []

    async def build():
        built.append(1)
        return next(results)

    async def run() -> None:
        cache = DashboardCache()
        await cache.get(build)
        await cache.get(build, refresh=True)
        await cache.get(build)

    asyncio.run(run())
    assert len(built) == 3


def test_leech_failure_alone_is_not_cached(client, anki):
    real_find_cards = anki.find_cards

    async def failing(query: str) -> list[int]:
        raise AnkiConnectError("down")

    anki.find_cards = failing
    assert client.get("/api/v1/dashboard").json()["pending"]["leeches"]["ok"] is False

    anki.find_cards = real_find_cards
    assert client.get("/api/v1/dashboard").json()["pending"]["leeches"]["data"]["count"] == 1


def test_system_probe_failure_is_not_cached(client, monkeypatch):
    states = iter([False, True])

    async def database() -> DatabaseStatus:
        return DatabaseStatus(reachable=next(states))

    monkeypatch.setattr(dashboard_service, "check_database", database)
    assert client.get("/api/v1/dashboard").json()["system"]["database"]["reachable"] is False
    assert client.get("/api/v1/dashboard").json()["system"]["database"]["reachable"] is True


def test_cached_response_still_shows_the_current_draft(client, anki, session):
    client.get("/api/v1/dashboard")
    calls = anki.version_calls
    session.current = {"handler": "speaking_coach", "status": "generating"}

    body = client.get("/api/v1/dashboard").json()

    assert anki.version_calls == calls  # 來自快取 from the cache
    assert body["pending"]["draft"]["status"] == "generating"


# ---------------------------------------------------------------------------
# 系統狀態與待處理一定回得來（System status and pending always answer）
# ---------------------------------------------------------------------------


def test_unexpected_error_from_the_anki_probe_still_answers_200(client, anki):
    """例如 NAS 的代理回了 200 的 HTML：version 解析失敗，整頁仍是 200，其他區塊照常。"""

    async def broken_version() -> int:
        raise ValueError("Expecting value: line 1 column 1 (char 0)")

    anki.get_version = broken_version

    response = client.get("/api/v1/dashboard")
    body = response.json()

    assert response.status_code == 200
    assert body["system"]["anki"]["reachable"] is False
    assert "ValueError" in body["system"]["anki"]["error"]
    assert body["system"]["anki"]["kind"] == "error"
    assert body["today"]["ok"] is True


def test_broken_draft_still_answers_200(client, session):
    session.current = {"status": "ready"}  # 少了 handler

    body = client.get("/api/v1/dashboard").json()

    assert body["pending"]["draft"] is None
    assert body["pending"]["draft_error"]
    assert body["pending"]["leeches"]["ok"] is True


def _key_view(route_key: str, problems: list[str | None]) -> SimpleNamespace:
    views = [SimpleNamespace(route_key=route_key, capability=f"cap{i}", problem=p) for i, p in enumerate(problems)]
    return SimpleNamespace(route_key=route_key, views=views)


def test_llm_settings_report_the_first_problem_of_each_global(monkeypatch):
    from app.services import capability_route_service

    async def list_routes():
        return [
            _key_view("*", [None]),
            _key_view("*voice", [None, "openai 套件未安裝"]),
            _key_view("jp_verb_pair", ["只看兩個全域，這個不算"]),
        ], True

    monkeypatch.setattr(capability_route_service, "list_routes", list_routes)

    assert asyncio.run(real_read_llm_settings()) == (None, "openai 套件未安裝", None)


@pytest.mark.parametrize(
    ("raised", "expected"),
    [(TimeoutError(), "逾時"), (KeyError("route"), "KeyError")],
)
def test_llm_settings_failure_is_reported(monkeypatch, raised, expected):
    from app.services import capability_route_service

    async def list_routes():
        raise raised

    monkeypatch.setattr(capability_route_service, "list_routes", list_routes)

    text_problem, voice_problem, error = asyncio.run(real_read_llm_settings())

    assert (text_problem, voice_problem) == (None, None)
    assert expected in error


def test_llm_settings_error_is_shown_and_not_cached(client, monkeypatch):
    async def llm_settings():
        return None, None, "讀取模型設定逾時（超過 5 秒）"

    monkeypatch.setattr(dashboard_service, "read_llm_settings", llm_settings)
    system = client.get("/api/v1/dashboard").json()["system"]

    assert system["llm_settings_error"] == "讀取模型設定逾時（超過 5 秒）"
    assert dashboard_api.dashboard_cache._value is None


def test_llm_settings_problem_reaches_the_call_status(client, monkeypatch):
    async def llm_settings():
        return "claude CLI 找不到", None, None

    monkeypatch.setattr(dashboard_service, "read_llm_settings", llm_settings)

    assert client.get("/api/v1/dashboard").json()["system"]["text_llm"]["problem"] == "claude CLI 找不到"


# ---------------------------------------------------------------------------
# 模型呼叫紀錄（Model call records）
# ---------------------------------------------------------------------------


def test_call_status_is_failing_only_when_the_failure_is_newest():
    from app.infrastructure.call_record import CallRecord, CallFailure

    record = CallRecord()
    assert dashboard_service.call_status(record, None).failing is False

    record.last_failure = CallFailure(at=100.0, error="認證過期")
    assert dashboard_service.call_status(record, None).failing is True

    record.last_success = 200.0
    status = dashboard_service.call_status(record, None)
    assert (status.failing, status.last_error) == (False, "認證過期")


def test_llm_clients_record_success_and_failure_without_changing_the_result():
    from app.core.exceptions import LLMServiceError
    from app.infrastructure.llm.base import BaseLLMClient

    class FakeClient(BaseLLMClient):
        PROVIDER_NAME = "fake"

        def __init__(self, fail: bool) -> None:
            self.fail = fail

        async def generate_structured_data(self, system_prompt, user_prompt, response_schema):
            if self.fail:
                raise LLMServiceError("上游 500\n細節")
            return "result"

    assert asyncio.run(FakeClient(False).generate_structured_data("s", "u", {})) == "result"
    assert text_llm_calls.last_success is not None and text_llm_calls.last_failure is None

    with pytest.raises(LLMServiceError):
        asyncio.run(FakeClient(True).generate_structured_data("s", "u", {}))
    assert text_llm_calls.last_failure.error == "上游 500"


def test_an_inheriting_llm_client_is_recorded_once(monkeypatch):
    from app.infrastructure.call_record import recorded
    from app.infrastructure.llm.base import BaseLLMClient

    calls: list[float] = []

    class Parent(BaseLLMClient):
        PROVIDER_NAME = "parent"

        def __init__(self) -> None:
            pass

        async def generate_structured_data(self, system_prompt, user_prompt, response_schema):
            return "ok"

    class Child(Parent):
        PROVIDER_NAME = "child"

    monkeypatch.setattr(text_llm_calls, "success", lambda: calls.append(1))
    asyncio.run(Child().generate_structured_data("s", "u", {}))

    assert calls == [1]
    assert recorded(text_llm_calls, Parent.generate_structured_data) is Parent.generate_structured_data


def test_speech_evaluators_record_their_calls():
    from app.infrastructure.audio_evaluator.base import BaseAudioEvaluator

    class FakeEvaluator(BaseAudioEvaluator):
        async def evaluate_audio(self, *args, **kwargs):
            raise RuntimeError("audio too short")

    with pytest.raises(RuntimeError):
        asyncio.run(FakeEvaluator().evaluate_audio(b"", "a.ogg", "p", "c", []))

    assert speech_eval_calls.last_failure.error == "audio too short"
    assert text_llm_calls.last_failure is None


def test_cached_response_shows_the_latest_calls_and_sync(client, anki):
    client.get("/api/v1/dashboard")
    calls = anki.version_calls
    text_llm_calls.success()
    anki.last_sync = SyncRecord(at=1.0, ok=True, kind="ok")

    system = client.get("/api/v1/dashboard").json()["system"]

    assert anki.version_calls == calls  # 來自快取 from the cache
    assert system["text_llm"]["last_success_at"] is not None
    assert system["last_sync"]["ok"] is True


# ---------------------------------------------------------------------------
# 手動同步（Sync now）
# ---------------------------------------------------------------------------


class SyncingAnki(FakeAnki):
    """sync 依 raises 的設定成功或失敗，像真的客戶端一樣記下結果。Records the outcome like the real client."""

    def __init__(self, raises: Exception | None = None) -> None:
        super().__init__()
        self.raises = raises
        self.sync_calls: list[tuple[bool, bool]] = []

    async def sync(self, raise_errors: bool = False, force: bool = False) -> None:
        from app.infrastructure.anki.client import sync_failure_kind

        self.sync_calls.append((raise_errors, force))
        if self.raises is None:
            self.last_sync = SyncRecord(at=1.0, ok=True, kind="ok")
        else:
            self.last_sync = SyncRecord(at=1.0, ok=False, error=str(self.raises), kind=sync_failure_kind(self.raises))


@pytest.mark.parametrize(
    ("raises", "kind"),
    [
        (None, "ok"),
        (AnkiActionError("Sync status 3 not one of [0, 1] - see SyncCollectionResponse.ChangesRequired"), "full_sync"),
        (AnkiActionError("sync: auth not configured"), "not_logged_in"),
        (AnkiConnectTimeoutError("AnkiConnect 請求超時（60.0秒），action: sync"), "timeout"),
        (AnkiConnectError("無法連接到 AnkiConnect 伺服器"), "unreachable"),
        (AnkiActionError("network error"), "failed"),
    ],
)
def test_sync_endpoint_forces_a_sync_and_classifies_the_outcome(registry, session, raises, kind):
    anki = SyncingAnki(raises)
    app = FastAPI()
    app.include_router(dashboard_api.router, prefix="/api/v1")
    app.dependency_overrides[get_anki_client] = lambda: anki

    response = TestClient(app).post("/api/v1/dashboard/sync")

    assert response.status_code == 200
    assert response.json()["kind"] == kind
    assert anki.sync_calls == [(False, True)]


def test_manual_sync_errors_get_friendly_messages():
    login = AnkiActionError("sync: auth not configured")

    assert login.sync_issue == "not_logged_in"
    assert "登入" in str(login)
    assert AnkiConnectError("無法連接").sync_issue is None


@pytest.mark.parametrize(
    ("message", "advice"),
    [
        ("Sync status 2 not one of [0, 1] - see SyncCollectionResponse.ChangesRequired", "保留哪一邊"),
        ("Sync status 3 not one of [0, 1]", "從 AnkiWeb 下載"),
        ("Sync status 4 not one of [0, 1]", "上傳到 AnkiWeb"),
        ("Sync status 9 not one of [0, 1]", "確認要保留"),
        ("ChangesRequired", "確認要保留"),
    ],
)
def test_full_sync_advice_follows_the_direction_anki_asks_for(message, advice):
    """選錯方向會蓋掉另一邊的複習紀錄，所以依狀態碼給出指示，並保留狀態碼。"""
    error = AnkiActionError(message)

    assert error.sync_issue == "full_sync"
    assert advice in str(error)
    if "Sync status" in message:
        assert f"status={message.split()[2]}" in str(error)


def test_sync_records_the_kind_on_the_real_client():
    anki = AnkiClient(url="http://anki.test")
    with mock.patch.object(anki, "_invoke", mock.AsyncMock(side_effect=AnkiActionError("Sync status 3 not one of"))):
        asyncio.run(anki.sync(force=True))
    assert anki.last_sync.kind == "full_sync"

    with mock.patch.object(anki, "_invoke", mock.AsyncMock(side_effect=AnkiConnectTimeoutError("逾時"))):
        asyncio.run(anki.sync(force=True))
    assert anki.last_sync.kind == "timeout"


def test_probe_tells_refused_from_no_answer(client, anki):
    anki.fail_with = AnkiConnectTimeoutError("AnkiConnect 請求超時（30.0秒），action: version")

    assert client.get("/api/v1/dashboard").json()["system"]["anki"]["kind"] == "timeout"


def test_probe_reports_an_action_error_as_error(client, anki):
    async def rejected() -> int:
        raise AnkiActionError("unsupported action")

    anki.get_version = rejected

    assert client.get("/api/v1/dashboard").json()["system"]["anki"]["kind"] == "error"


def test_database_not_configured_is_unreachable_with_a_message(monkeypatch):
    from app.infrastructure.database import corpus_database

    monkeypatch.setattr(corpus_database, "corpus_async_session_factory", None)

    status = asyncio.run(real_check_database())

    assert status.reachable is False
    assert "MySQL" in status.error


def test_database_timeout_is_unreachable(monkeypatch):
    from app.infrastructure.database import corpus_database

    class SlowSession:
        async def __aenter__(self):
            await asyncio.sleep(1)

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(corpus_database, "corpus_async_session_factory", SlowSession)
    monkeypatch.setattr(dashboard_service, "PROBE_TIMEOUT", 0.05)

    status = asyncio.run(real_check_database())

    assert status.reachable is False
    assert "逾時" in status.error


# ---------------------------------------------------------------------------
# 趨勢與「今天」（Trend and today）
# ---------------------------------------------------------------------------


def test_trend_uses_reviewed_today_for_today_and_zero_fills():
    trend = build_trend(4, {TODAY: 99, TODAY - timedelta(days=2): 3}, TODAY, days=3)

    assert [(day.date.isoformat(), day.count) for day in trend.days] == [
        ("2026-11-26", 3), ("2026-11-27", 0), ("2026-11-28", 4),
    ]
    assert (trend.total, trend.average) == (7, 2.3)


@pytest.mark.parametrize(
    ("reviewed_today", "history", "expected"),
    [
        (5, {TODAY: 5, TODAY - timedelta(days=1): 1, TODAY - timedelta(days=2): 1}, 3),
        (0, {TODAY - timedelta(days=1): 1, TODAY - timedelta(days=2): 1}, 2),  # 今天還沒複習不算中斷
        (0, {TODAY - timedelta(days=2): 1}, 0),
        (0, {}, 0),
    ],
)
def test_streak(reviewed_today, history, expected):
    assert build_trend(reviewed_today, history, TODAY).streak == expected


def test_anki_today_is_newest_history_day_when_there_are_reviews_today():
    history = {date(2026, 11, 29): 3}  # Anki 主機的時區比 APP_TIMEZONE 快

    assert anki_today(3, history, datetime(2026, 11, 28, 23, 0)) == date(2026, 11, 29)


@pytest.mark.parametrize(
    ("now", "history", "expected"),
    [
        (datetime(2026, 11, 28, 12, 0), {date(2026, 11, 27): 1}, date(2026, 11, 28)),
        (datetime(2026, 11, 28, 3, 0), {date(2026, 11, 26): 1}, date(2026, 11, 27)),  # 凌晨 4 點前算前一天
        (datetime(2026, 11, 28, 12, 0), {date(2026, 11, 28): 1}, date(2026, 11, 29)),  # 最新那天不會是今天
        (datetime(2026, 11, 28, 12, 0), {}, date(2026, 11, 28)),
    ],
)
def test_anki_today_without_reviews_today_is_estimated(now, history, expected):
    assert anki_today(0, history, now) == expected


# ---------------------------------------------------------------------------
# 真實 app（Real application）
# ---------------------------------------------------------------------------


def test_real_app_requires_api_key(anki, registry):
    from app.main import app

    app.dependency_overrides[get_anki_client] = lambda: anki
    try:
        client = TestClient(app)
        with mock.patch.object(settings, "API_SECRET_KEY", "s3cret"):
            missing = client.get("/api/v1/dashboard")
            ok = client.get("/api/v1/dashboard", headers={"X-API-Key": "s3cret"})
            # 同步會寫入 AnkiWeb：沒有金鑰時不能觸發。Syncing writes to AnkiWeb: never without the key.
            sync_missing = client.post("/api/v1/dashboard/sync")
    finally:
        app.dependency_overrides.pop(get_anki_client, None)

    assert (missing.status_code, ok.status_code, sync_missing.status_code) == (401, 200, 401)


# ---------------------------------------------------------------------------
# AnkiClient：multi 與同步紀錄（multi and the sync record）
# ---------------------------------------------------------------------------


def test_multi_sends_v6_envelopes_with_key_and_unwraps_results():
    anki = AnkiClient(url="http://anki.test", api_key="k")
    replies = [{"result": ["Default"], "error": None}, {"result": 6, "error": None}]
    with mock.patch.object(anki, "_invoke", mock.AsyncMock(return_value=replies)) as invoke:
        results = asyncio.run(anki.multi([{"action": "deckNames"}, {"action": "version", "params": {}}]))

    assert results == [["Default"], 6]
    assert invoke.await_args.kwargs["actions"] == [
        {"action": "deckNames", "version": 6, "key": "k"},
        {"action": "version", "version": 6, "key": "k"},
    ]


@pytest.mark.parametrize(
    "replies",
    [
        [{"result": None, "error": "bad query"}],
        ["legacy-raw-result"],
        [],
    ],
)
def test_multi_raises_on_sub_action_error_or_bad_shape(replies):
    anki = AnkiClient(url="http://anki.test")
    with mock.patch.object(anki, "_invoke", mock.AsyncMock(return_value=replies)):
        with pytest.raises(AnkiActionError):
            asyncio.run(anki.multi([{"action": "findCards", "params": {"query": "x"}}]))


def test_sync_records_success_and_failure_but_not_debounced_calls():
    anki = AnkiClient(url="http://anki.test")
    assert anki.last_sync is None

    with mock.patch.object(anki, "_invoke", mock.AsyncMock(side_effect=AnkiConnectError("AnkiWeb 拒絕"))):
        asyncio.run(anki.sync())
    assert (anki.last_sync.ok, anki.last_sync.error) == (False, "AnkiWeb 拒絕")

    with mock.patch.object(anki, "_invoke", mock.AsyncMock(return_value=None)):
        asyncio.run(anki.sync())
    first = anki.last_sync
    assert (first.ok, first.error) == (True, None)

    with mock.patch.object(anki, "_invoke", mock.AsyncMock(side_effect=AnkiConnectError("x"))):
        asyncio.run(anki.sync())  # 10 秒內，被防抖略過
    assert anki.last_sync is first


def test_multi_sends_params_and_leaves_out_a_missing_key():
    anki = AnkiClient(url="http://anki.test")
    anki._api_key = None
    replies = [{"result": [1, 2], "error": None}]
    with mock.patch.object(anki, "_invoke", mock.AsyncMock(return_value=replies)) as invoke:
        asyncio.run(anki.multi([{"action": "findCards", "params": {"query": "deck:*"}}]))

    assert invoke.await_args.kwargs["actions"] == [{"action": "findCards", "version": 6, "params": {"query": "deck:*"}}]


def test_multi_error_names_the_sub_action():
    anki = AnkiClient(url="http://anki.test")
    replies = [{"result": [], "error": None}, {"result": None, "error": "bad query"}]
    actions = [{"action": "findCards", "params": {"query": "a"}}, {"action": "findNotes", "params": {"query": "b"}}]
    with mock.patch.object(anki, "_invoke", mock.AsyncMock(return_value=replies)):
        with pytest.raises(AnkiActionError, match=r"multi\[1\] findNotes params=\{'query': 'b'\}: bad query"):
            asyncio.run(anki.multi(actions))


def test_multi_debug_log_does_not_contain_the_api_key(caplog):
    """multi 的子動作都帶金鑰：debug log 只能記動作名稱。"""
    anki = AnkiClient(url="http://anki.test", api_key="s3cret-key")
    response = mock.Mock(status_code=200)
    response.raise_for_status = mock.Mock()
    response.json = mock.Mock(return_value={"result": [{"result": 6, "error": None}], "error": None})
    with mock.patch.object(anki._client, "post", mock.AsyncMock(return_value=response)) as post:
        with caplog.at_level("DEBUG", logger="app.infrastructure.anki.client"):
            asyncio.run(anki.multi([{"action": "version"}]))

    assert "s3cret-key" in str(post.await_args.kwargs["json"])  # 金鑰照樣送出 the key is still sent
    assert "s3cret-key" not in caplog.text
    assert "version" in caplog.text


def test_sync_records_an_unexpected_failure_and_still_raises():
    anki = AnkiClient(url="http://anki.test")
    with mock.patch.object(anki, "_invoke", mock.AsyncMock(side_effect=ValueError("not json"))):
        with pytest.raises(ValueError):
            asyncio.run(anki.sync())

    assert anki.last_sync.ok is False
    assert anki.last_sync.error == "ValueError: not json"
    assert anki.last_sync.kind == "failed"


def test_every_count_links_to_the_query_it_was_counted_with(anki, registry):
    """每個數字的搜尋語句（加上卡片頁的 deck:*）就是實際拿去計數的那一個。"""
    counts = asyncio.run(read_counts(anki, registry))
    sent = {item["params"]["query"] for item in anki.multi_calls[1] if "query" in (item.get("params") or {})}

    linked = [*(getattr(counts.states, key) for key in ("new", "learn", "young", "mature", "suspended")),
              counts.added_7, counts.added_30, *(row.notes for row in counts.by_type)]
    assert all(dashboard_service._scoped(item.query) in sent for item in linked)


def test_overlapping_states_keep_other_at_zero_and_warn(anki, registry, caplog):
    anki.ids["deck:*"] = list(range(1, 9))  # 比五項加總少兩張

    with caplog.at_level("WARNING", logger="app.services.dashboard_service"):
        counts = asyncio.run(read_counts(anki, registry))

    assert counts.states.other == 0
    assert "不再互斥" in caplog.text


def test_trend_only_sums_the_window_but_the_streak_uses_the_whole_history():
    history = {TODAY - timedelta(days=offset): 1 for offset in range(1, 40)}

    trend = build_trend(1, history, TODAY, days=3)

    assert trend.total == 3
    assert trend.streak == 40


# ---------------------------------------------------------------------------
# 審查後補的測試（Tests added after review）
# ---------------------------------------------------------------------------


def test_sync_record_and_statuses_reject_ok_that_disagrees_with_kind():
    from pydantic import ValidationError

    from app.schemas.dashboard import AnkiStatus, SyncStatus

    with pytest.raises(ValueError):
        SyncRecord(at=1.0, ok=False, kind="ok")
    with pytest.raises(ValueError):
        SyncRecord(at=1.0, ok=True, kind="failed")
    with pytest.raises(ValidationError):
        SyncStatus(at="x", ok=False, kind="ok")
    with pytest.raises(ValidationError):
        AnkiStatus(reachable=False, kind="ok")


def _real_client(handler) -> AnkiClient:
    """接上 httpx.MockTransport 的真 AnkiClient，連傳輸層的例外轉換一起測。A real client over a mock transport."""
    import httpx

    anki = AnkiClient(url="http://anki.test")
    anki._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return anki


@pytest.mark.parametrize(
    ("handler_kind", "kind"),
    [
        ("read_timeout", "timeout"),
        ("connect_timeout", "unreachable"),
        ("connect_error", "unreachable"),
        ("http_502", "unreachable"),
        ("not_logged_in", "not_logged_in"),
        ("full_sync", "full_sync"),
        ("ok", "ok"),
    ],
)
def test_real_client_sync_classifies_transport_errors(handler_kind, kind):
    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        if handler_kind == "read_timeout":
            raise httpx.ReadTimeout("no answer", request=request)
        if handler_kind == "connect_timeout":
            raise httpx.ConnectTimeout("no route", request=request)
        if handler_kind == "connect_error":
            raise httpx.ConnectError("refused", request=request)
        if handler_kind == "http_502":
            return httpx.Response(502, request=request)
        if handler_kind == "not_logged_in":
            return httpx.Response(200, json={"result": None, "error": "sync: auth not configured"})
        if handler_kind == "full_sync":
            return httpx.Response(200, json={"result": None, "error": "Sync status 3 not one of [0, 1]"})
        return httpx.Response(200, json={"result": None, "error": None})

    anki = _real_client(handler)
    with mock.patch("asyncio.sleep", mock.AsyncMock()):  # 連線重試不要真的等 no real waits between retries
        asyncio.run(anki.sync(force=True))

    assert anki.last_sync.kind == kind
    assert anki.last_sync.ok is (kind == "ok")


def test_sync_endpoint_answers_even_when_sync_raises(registry):
    class BrokenSync(FakeAnki):
        async def sync(self, raise_errors: bool = False, force: bool = False) -> None:
            self.last_sync = SyncRecord(at=1.0, ok=False, kind="failed", error="ValueError: boom")
            raise ValueError("boom")

    anki = BrokenSync()
    app = FastAPI()
    app.include_router(dashboard_api.router, prefix="/api/v1")
    app.dependency_overrides[get_anki_client] = lambda: anki

    response = TestClient(app).post("/api/v1/dashboard/sync")

    assert response.status_code == 200
    assert response.json()["kind"] == "failed"


def test_a_recording_that_cannot_be_scored_is_not_a_failure():
    from app.infrastructure.audio_evaluator.base import AudioNotScoredError, BaseAudioEvaluator

    class SilentEvaluator(BaseAudioEvaluator):
        async def evaluate_audio(self, *args, **kwargs):
            raise AudioNotScoredError("沒有偵測到語音。")

    with pytest.raises(AudioNotScoredError):
        asyncio.run(SilentEvaluator().evaluate_audio(b"", "a.ogg", "p", "c", []))

    assert speech_eval_calls.last_failure is None
    assert speech_eval_calls.last_success is None


def test_cancellation_is_not_recorded():
    from app.infrastructure.call_record import CallRecord, recorded

    record = CallRecord()

    async def cancelled():
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(recorded(record, cancelled)())

    assert (record.last_success, record.last_failure) == (None, None)


def test_a_failing_record_does_not_replace_the_real_error():
    from app.infrastructure.call_record import CallRecord, recorded

    class BrokenRecord(CallRecord):
        def failure(self, exc, source=None):
            raise RuntimeError("record broke")

    async def failing():
        raise KeyError("real problem")

    with pytest.raises(KeyError, match="real problem"):
        asyncio.run(recorded(BrokenRecord(), failing)())


def test_failure_records_what_was_called():
    from app.core.exceptions import LLMServiceError
    from app.infrastructure.llm.base import BaseLLMClient

    class LabelledClient(BaseLLMClient):
        PROVIDER_NAME = "fake"

        def __init__(self) -> None:
            pass

        @property
        def model_label(self) -> str:
            return "(fake) tiny"

        async def generate_structured_data(self, system_prompt, user_prompt, response_schema):
            raise LLMServiceError("認證過期")

    with pytest.raises(LLMServiceError):
        asyncio.run(LabelledClient().generate_structured_data("s", "u", {}))

    assert text_llm_calls.last_failure.source == "(fake) tiny"
    assert dashboard_service.call_status(text_llm_calls, None).last_failure_source == "(fake) tiny"


def test_concurrent_manual_syncs_run_once_and_share_the_result():
    """兩個分頁同時按重新整理：只同步一次，後到的拿到同一個結果。Two tabs at once: one sync, one result."""

    class SlowSync(FakeAnki):
        def __init__(self) -> None:
            super().__init__()
            self.sync_calls = 0

        async def sync(self, raise_errors: bool = False, force: bool = False) -> None:
            self.sync_calls += 1
            await asyncio.sleep(0.05)
            self.last_sync = SyncRecord(at=float(self.sync_calls), ok=True, kind="ok")

    anki = SlowSync()

    async def run():
        return await asyncio.gather(dashboard_service.sync_now(anki), dashboard_service.sync_now(anki))

    first, second = asyncio.run(run())

    assert anki.sync_calls == 1
    assert first == second
    assert first.kind == "ok"
