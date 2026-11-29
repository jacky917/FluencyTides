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
from app.infrastructure.anki.client import AnkiActionError, AnkiClient, AnkiConnectError
from app.schemas.dashboard import DatabaseStatus, ModelStatus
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
real_read_global_models = dashboard_service.read_global_models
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
    """每個測試一份新快取；資料庫與模型設定換成固定值（不連 MySQL）。"""
    monkeypatch.setattr(dashboard_api, "dashboard_cache", DashboardCache())

    async def database() -> DatabaseStatus:
        return DatabaseStatus(reachable=True)

    async def models() -> tuple[list[ModelStatus], bool, str | None]:
        return [ModelStatus(route_key="*", capability="llm", label="claude-code/sonnet")], True, None

    monkeypatch.setattr(dashboard_service, "check_database", database)
    monkeypatch.setattr(dashboard_service, "read_global_models", models)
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


def test_system_reports_sha_anki_sync_database_and_models(client, anki, monkeypatch):
    monkeypatch.setenv("APP_GIT_SHA", "0123abcdef")
    anki.last_sync = SimpleNamespace(
        at=datetime(2026, 11, 28, 3, 0, tzinfo=ZoneInfo("Asia/Tokyo")).timestamp(), ok=False, error="AnkiWeb 拒絕"
    )

    system = client.get("/api/v1/dashboard").json()["system"]

    assert system["git_sha"] == "0123abcdef"
    assert system["anki"]["reachable"] is True
    assert system["anki"]["version"] == 6
    assert isinstance(system["anki"]["latency_ms"], int)
    assert system["last_sync"] == {"at": "2026-11-28T03:00:00+09:00", "ok": False, "error": "AnkiWeb 拒絕"}
    assert system["database"] == {"reachable": True, "error": None}
    assert system["models"] == [{"route_key": "*", "capability": "llm", "label": "claude-code/sonnet",
                                 "problem": None}]
    assert system["models_db_ok"] is True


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
    assert body["system"]["anki"] == {"reachable": False, "version": None, "latency_ms": None,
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
    assert "逾時" in body["system"]["anki"]["error"]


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
    assert body["today"]["ok"] is True


def test_broken_draft_still_answers_200(client, session):
    session.current = {"status": "ready"}  # 少了 handler

    body = client.get("/api/v1/dashboard").json()

    assert body["pending"]["draft"] is None
    assert body["pending"]["draft_error"]
    assert body["pending"]["leeches"]["ok"] is True


def _key_view(route_key: str, labels: list[str]) -> SimpleNamespace:
    views = [
        SimpleNamespace(route_key=route_key, capability=f"cap{index}", label=label, problem=None)
        for index, label in enumerate(labels)
    ]
    return SimpleNamespace(route_key=route_key, views=views)


def test_global_models_keep_only_the_two_globals(monkeypatch):
    from app.services import capability_route_service

    async def list_routes():
        return [_key_view("*", ["text"]), _key_view("*voice", ["eval", "stt"]), _key_view("jp_verb_pair", ["x"])], True

    monkeypatch.setattr(capability_route_service, "list_routes", list_routes)

    models, read_ok, error = asyncio.run(real_read_global_models())

    assert [(m.route_key, m.label) for m in models] == [("*", "text"), ("*voice", "eval"), ("*voice", "stt")]
    assert (read_ok, error) == (True, None)


@pytest.mark.parametrize(
    ("raised", "expected"),
    [(TimeoutError(), "逾時"), (KeyError("route"), "KeyError")],
)
def test_global_models_failure_is_reported(monkeypatch, raised, expected):
    from app.services import capability_route_service

    async def list_routes():
        raise raised

    monkeypatch.setattr(capability_route_service, "list_routes", list_routes)

    models, read_ok, error = asyncio.run(real_read_global_models())

    assert (models, read_ok) == ([], False)
    assert expected in error


def test_models_error_is_shown_and_not_cached(client, monkeypatch):
    async def models():
        return [], False, "讀取模型設定逾時（超過 5 秒）"

    monkeypatch.setattr(dashboard_service, "read_global_models", models)
    system = client.get("/api/v1/dashboard").json()["system"]

    assert system["models"] == []
    assert system["models_error"] == "讀取模型設定逾時（超過 5 秒）"
    assert dashboard_api.dashboard_cache._value is None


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
    finally:
        app.dependency_overrides.pop(get_anki_client, None)

    assert (missing.status_code, ok.status_code) == (401, 200)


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
