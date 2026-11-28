"""The web dashboard: card counts, today's reviews, the review trend, and system status.

網頁儀表板：卡片數量、今日複習、複習趨勢與系統狀態（計畫書 docs/wip/dashboard_stats_FEAT_2026-11-28.md）。

Every section is read in parallel with its own timeout, and a failing section only marks itself as failed
(plan D1). Anki is queried through ``multi`` so each section costs one or two round trips to the NAS (D3). The
whole response is cached for 60 seconds, but only when every Anki section succeeded, so a recovered Anki shows
up on the next request (D5).

每個區塊平行讀取、各自有逾時，一個區塊失敗只會把自己標成失敗（計畫書 D1）。Anki 透過 ``multi`` 查詢，
每個區塊只需要一兩次到 NAS 的往返（D3）。整份回應快取 60 秒，但只有 Anki 的區塊全部成功時才快取，
Anki 恢復後下一次請求就看得到（D5）。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, TypeVar

from sqlalchemy import text

from app.core import clock
from app.infrastructure.anki.client import AnkiActionError, AnkiClient, AnkiConnectError
from app.infrastructure.anki.search import deck_term, note_types_query
from app.infrastructure.llm.routing import GLOBAL_ROUTE_KEY, VOICE_GLOBAL_ROUTE_KEY
from app.schemas.dashboard import (
    AnkiStatus,
    CardCounts,
    CardStates,
    Count,
    DashboardResponse,
    DatabaseStatus,
    DeckRow,
    ModelStatus,
    PendingDraft,
    PendingItems,
    ReviewDay,
    ReviewTrend,
    Section,
    SectionError,
    SyncStatus,
    SystemStatus,
    TodayStats,
    TypeRow,
)

if TYPE_CHECKING:
    from app.services.create_session import CreateSession
    from app.services.task_handlers.registry import HandlerRegistry

logger = logging.getLogger(__name__)

T = TypeVar("T")

# 每個區塊的逾時：NAS 上的 AnkiConnect 偶爾慢，但不能讓整頁等太久（計畫書 D1）。
# Per-section timeout: AnkiConnect on the NAS is sometimes slow, but the page must not wait too long.
SECTION_TIMEOUT = 8.0
# 系統狀態裡單項檢查的逾時（AnkiConnect 的 version、MySQL 的 SELECT 1、讀路由設定）。
# Timeout of each probe in the system section.
PROBE_TIMEOUT = 5.0
CACHE_TTL = 60.0
REVIEW_DAYS = 30
# Anki 統計頁對「成熟」的定義（計畫書 D3）。Anki's own definition of a mature card.
MATURE_IVL = 21
# Anki 預設的換日時間（凌晨 4 點）；只在今天還沒有複習、無法從 Anki 的資料推出「今天」時使用。
# Anki's default day cutoff (4 a.m.); used only when today has no reviews yet, so Anki's data cannot tell
# which day is today.
ANKI_DAY_CUTOFF_HOURS = 4

UNKNOWN_SHA = "unknown"
ALL_DECKS = "deck:*"
OTHER_TYPES_TITLE = "其他"

# 排程狀態的搜尋語句，彼此互斥（計畫書 D3）。``is:review`` 也含重新學習中的卡，所以年輕、成熟都排除 ``is:learn``。
# Disjoint state searches. ``is:review`` also matches relearning cards, so young and mature exclude ``is:learn``.
STATE_QUERIES: dict[str, str] = {
    "suspended": "is:suspended",
    "new": "is:new -is:suspended",
    "learn": "is:learn -is:suspended",
    "young": f"is:review -is:learn prop:ivl<{MATURE_IVL} -is:suspended",
    "mature": f"is:review -is:learn prop:ivl>={MATURE_IVL} -is:suspended",
}
ADDED_7_QUERY = "added:7"
ADDED_30_QUERY = "added:30"
# 今日的四個數字點下去列出的卡（不套每日上限）。What today's numbers link to (without the daily limits).
TODAY_NEW_QUERY = "is:new -is:suspended"
TODAY_LEARN_QUERY = "is:learn is:due"
TODAY_REVIEW_QUERY = "is:review is:due -is:learn"
REVIEWED_TODAY_QUERY = "rated:1"
LEECH_QUERY = "tag:leech"


def git_sha() -> str:
    """Return the commit the running image was built from.

    回傳執行中映像對應的 commit。

    Returns:
        ``APP_GIT_SHA``, or ``unknown`` when it is unset or empty (local runs)
        ``APP_GIT_SHA``；沒設或是空字串時（本機執行）為 ``unknown``
    """
    return os.getenv("APP_GIT_SHA") or UNKNOWN_SHA


def _scoped(query: str) -> str:
    """Return ``query`` limited to all decks, as the cards page searches.

    回傳加上全部牌組條件的 ``query``，和卡片頁的搜尋相同。

    An Anki search is not limited to the current deck through AnkiConnect, but the cards page always adds
    ``deck:*``, so the counts here use the same scope as the list a number links to.

    透過 AnkiConnect 搜尋不會只限目前牌組，但卡片頁一律加上 ``deck:*``，這裡用同樣的範圍，
    數字和點過去看到的清單才會一致。

    Args:
        query: an Anki search
            Anki 搜尋語句

    Returns:
        the search with ``deck:*`` in front
        前面加上 ``deck:*`` 的搜尋語句
    """
    return f"{ALL_DECKS} ({query})"


def _top_level(deck_names: list[str]) -> list[str]:
    """Return the decks that are not sub-decks, in the given order.

    回傳不是子牌組的牌組，依原本的順序。

    Args:
        deck_names: every deck's full name
            每個牌組的完整名稱

    Returns:
        the names without ``::``
        不含 ``::`` 的名稱
    """
    return [name for name in deck_names if "::" not in name]


def _section_error(exc: BaseException) -> SectionError:
    """Turn an exception from reading a section into the error shown on the dashboard.

    把讀取區塊時的例外轉成儀表板上顯示的錯誤。

    Args:
        exc: the exception
            例外

    Returns:
        the error code and message
        錯誤代碼與訊息
    """
    if isinstance(exc, TimeoutError):
        return SectionError(code="TIMEOUT", message=f"讀取逾時（超過 {SECTION_TIMEOUT:g} 秒）")
    if isinstance(exc, AnkiActionError):
        return SectionError(code="ANKI_ERROR", message=f"Anki 回報錯誤：{exc}")
    if isinstance(exc, AnkiConnectError):
        return SectionError(code="ANKI_UNREACHABLE", message=str(exc))
    return SectionError(code="INTERNAL", message="讀取時發生未預期的錯誤，詳見後端 log")


async def _section(name: str, read: Callable[[], Awaitable[T]]) -> Section[T]:
    """Read one section with the section timeout, turning a failure into a failed section.

    以區塊逾時讀取一個區塊，失敗時轉成失敗的區塊。

    Args:
        name: the section name, for the log
            區塊名稱，寫 log 用
        read: reads the section's data
            讀取區塊資料

    Returns:
        the section with its data, or with the error when reading failed or timed out
        帶資料的區塊；讀取失敗或逾時時帶錯誤
    """
    try:
        return Section(ok=True, data=await asyncio.wait_for(read(), SECTION_TIMEOUT))
    except Exception as exc:  # noqa: BLE001 - 一個區塊的任何失敗都不能拖垮整個儀表板
        if isinstance(exc, (AnkiConnectError, TimeoutError)):
            logger.warning("儀表板區塊 %s 讀不到: %s", name, exc)
        else:
            logger.exception("儀表板區塊 %s 發生未預期的錯誤", name)
        return Section(ok=False, error=_section_error(exc))


# =============================================================================
# 今日 Today
# =============================================================================


async def read_today(anki: AnkiClient) -> TodayStats:
    """Read what is due today (after the daily limits) and how many reviews were done today.

    讀取今天到期的數量（已套用每日上限）與今天的複習次數。

    The due counts are those of the top-level decks added up, which is what Anki's deck list shows as the total.

    到期數量是頂層牌組加總，也就是 Anki 牌組清單顯示的合計。

    Args:
        anki: the AnkiConnect client
            AnkiConnect 客戶端

    Returns:
        today's numbers
        今天的數字

    Raises:
        AnkiConnectError: if Anki cannot be read
            若讀不到 Anki
    """
    top = _top_level(await anki.get_deck_names())
    stats, reviewed = await anki.multi([
        {"action": "getDeckStats", "params": {"decks": top}},
        {"action": "getNumCardsReviewedToday"},
    ])
    rows = list(dict(stats).values()) if top else []  # type: ignore[call-overload]
    return TodayStats(
        new=Count(count=sum(int(row["new_count"]) for row in rows), query=TODAY_NEW_QUERY),
        learn=Count(count=sum(int(row["learn_count"]) for row in rows), query=TODAY_LEARN_QUERY),
        review=Count(count=sum(int(row["review_count"]) for row in rows), query=TODAY_REVIEW_QUERY),
        reviewed=Count(count=int(reviewed), query=REVIEWED_TODAY_QUERY),  # type: ignore[call-overload]
    )


# =============================================================================
# 卡片數量 Card counts
# =============================================================================


async def read_counts(anki: AnkiClient, registry: HandlerRegistry) -> CardCounts:
    """Read the note and card counts, by state, by card type, and by top-level deck.

    讀取筆記與卡片數量，依狀態、卡片類型與頂層牌組分。

    Args:
        anki: the AnkiConnect client
            AnkiConnect 客戶端
        registry: the handler registry, for grouping note types into card types
            handler 註冊表，用來把筆記類型歸到卡片類型

    Returns:
        the counts
        各種數量

    Raises:
        AnkiConnectError: if Anki cannot be read
            若讀不到 Anki
    """
    deck_names, model_names = await anki.multi([{"action": "deckNames"}, {"action": "modelNames"}])
    top = _top_level(list(deck_names))  # type: ignore[call-overload]

    owned: set[str] = set()
    type_rows: list[tuple[str | None, str, str]] = []
    for handler in registry.all_handlers():
        note_types = list(handler.supported_models)
        if not note_types:
            continue
        owned.update(note_types)
        type_rows.append((handler.handler_name, handler.title, note_types_query(note_types)))
    others = [name for name in model_names if name not in owned]  # type: ignore[union-attr]
    if others:
        type_rows.append((None, OTHER_TYPES_TITLE, note_types_query(others)))

    # 一次 multi 送出所有計數；結果依這個順序對回去。
    # One multi with every count; the results are matched back in this order.
    card_queries = {
        "cards": ALL_DECKS,
        **{key: _scoped(query) for key, query in STATE_QUERIES.items()},
        "added_7": _scoped(ADDED_7_QUERY),
        "added_30": _scoped(ADDED_30_QUERY),
    }
    actions: list[dict[str, object]] = [{"action": "findNotes", "params": {"query": ALL_DECKS}}]
    actions += [{"action": "findCards", "params": {"query": query}} for query in card_queries.values()]
    actions += [{"action": "findNotes", "params": {"query": query}} for _, _, query in type_rows]
    actions += [{"action": "findCards", "params": {"query": deck_term(name)}} for name in top]
    if top:
        actions.append({"action": "getDeckStats", "params": {"decks": top}})
    results = await anki.multi(actions)

    notes_total = len(results[0])  # type: ignore[arg-type]
    card_counts = {key: len(ids) for key, ids in zip(card_queries, results[1:])}  # type: ignore[arg-type]
    rest = results[1 + len(card_queries):]
    type_counts = rest[: len(type_rows)]
    deck_counts = rest[len(type_rows): len(type_rows) + len(top)]
    due_by_name: dict[str, int] = {}
    if top:
        for row in dict(rest[-1]).values():  # type: ignore[call-overload]
            due_by_name[str(row["name"])] = (
                int(row["new_count"]) + int(row["learn_count"]) + int(row["review_count"])
            )

    states = {key: Count(count=card_counts[key], query=query) for key, query in STATE_QUERIES.items()}
    return CardCounts(
        notes=notes_total,
        cards=card_counts["cards"],
        states=CardStates(
            **states,
            other=max(0, card_counts["cards"] - sum(item.count for item in states.values())),
        ),
        added_7=Count(count=card_counts["added_7"], query=ADDED_7_QUERY),
        added_30=Count(count=card_counts["added_30"], query=ADDED_30_QUERY),
        by_type=[
            TypeRow(handler=handler, title=title, notes=Count(count=len(ids), query=query))  # type: ignore[arg-type]
            for (handler, title, query), ids in zip(type_rows, type_counts)
        ],
        by_deck=[
            DeckRow(name=name, cards=len(ids), due=due_by_name.get(name, 0))  # type: ignore[arg-type]
            for name, ids in zip(top, deck_counts)
        ],
    )


# =============================================================================
# 複習趨勢 Review trend
# =============================================================================


def anki_today(reviewed_today: int, history: dict[date, int], now: datetime) -> date:
    """Return which day Anki considers today.

    回傳 Anki 認定的「今天」是哪一天。

    Anki dates its days by its own day cutoff and the Anki host's time zone, which this backend does not know.
    When there are reviews today, the newest day in the history is today. Otherwise the day is estimated from
    ``now`` and Anki's default cutoff, moved past the newest day in the history if needed (that day cannot be
    today, since today has no reviews).

    Anki 以自己的換日時間與 Anki 主機的時區決定日期，這個後端不知道這兩者。今天有複習時，歷史中最新的
    那天就是今天。否則依 ``now`` 與 Anki 預設的換日時間推算，必要時移到歷史中最新那天的後一天
    （今天沒有複習，所以最新那天不會是今天）。

    Args:
        reviewed_today: the number of reviews today, from Anki
            Anki 回報的今天複習次數
        history: reviews per day; days without reviews are absent
            每天的複習次數；沒有複習的日子不在其中
        now: the current time in ``APP_TIMEZONE``
            ``APP_TIMEZONE`` 的現在時間

    Returns:
        Anki's today
        Anki 的今天
    """
    newest = max(history) if history else None
    if reviewed_today > 0 and newest is not None:
        return newest
    estimated = (now - timedelta(hours=ANKI_DAY_CUTOFF_HOURS)).date()
    if newest is not None and estimated <= newest:
        return newest + timedelta(days=1)
    return estimated


def build_trend(reviewed_today: int, history: dict[date, int], today: date, days: int = REVIEW_DAYS) -> ReviewTrend:
    """Build the per-day review counts of the last ``days`` days, ending ``today``.

    組出到 ``today`` 為止最近 ``days`` 天每天的複習次數。

    Today's count is ``reviewed_today`` rather than the history's entry, because Anki reports it directly.

    今天的數量用 ``reviewed_today``，不用歷史中的那一筆，因為 Anki 直接回報了今天的數字。

    Args:
        reviewed_today: the number of reviews today
            今天的複習次數
        history: reviews per day; days without reviews are absent
            每天的複習次數；沒有複習的日子不在其中
        today: Anki's today
            Anki 的今天
        days: how many days, at least 1
            天數，至少 1

    Returns:
        the trend, oldest day first
        趨勢，舊的日子在前
    """
    counts = dict(history)
    counts[today] = reviewed_today
    window = [today - timedelta(days=offset) for offset in range(days - 1, -1, -1)]
    entries = [ReviewDay(date=day.isoformat(), count=counts.get(day, 0)) for day in window]
    total = sum(entry.count for entry in entries)

    # 今天還沒複習不算中斷，從昨天往回數。Today without reviews yet does not break the streak.
    streak = 0
    day = today if counts.get(today, 0) > 0 else today - timedelta(days=1)
    while counts.get(day, 0) > 0:
        streak += 1
        day -= timedelta(days=1)
    return ReviewTrend(days=entries, total=total, average=round(total / days, 1), streak=streak)


async def read_reviews(anki: AnkiClient) -> ReviewTrend:
    """Read the reviews per day of the last 30 days.

    讀取最近 30 天每天的複習次數。

    Args:
        anki: the AnkiConnect client
            AnkiConnect 客戶端

    Returns:
        the trend
        趨勢

    Raises:
        AnkiConnectError: if Anki cannot be read
            若讀不到 Anki
    """
    by_day, reviewed = await anki.multi([
        {"action": "getNumCardsReviewedByDay"},
        {"action": "getNumCardsReviewedToday"},
    ])
    history = {date.fromisoformat(str(day)): int(count) for day, count in by_day}  # type: ignore[union-attr]
    reviewed_today = int(reviewed)  # type: ignore[call-overload]
    today = anki_today(reviewed_today, history, clock.now())
    return build_trend(reviewed_today, history, today)


# =============================================================================
# 系統狀態 System status
# =============================================================================


async def _probe_anki(anki: AnkiClient) -> AnkiStatus:
    """Call AnkiConnect's ``version`` and time the round trip.

    呼叫 AnkiConnect 的 ``version`` 並量往返時間。

    Args:
        anki: the AnkiConnect client
            AnkiConnect 客戶端

    Returns:
        whether it answered, its version, and the round trip
        有沒有回應、版本與往返時間
    """
    started = time.perf_counter()
    try:
        version = await asyncio.wait_for(anki.get_version(), PROBE_TIMEOUT)
    except TimeoutError:
        return AnkiStatus(reachable=False, error=f"逾時（超過 {PROBE_TIMEOUT:g} 秒）")
    except AnkiConnectError as exc:
        return AnkiStatus(reachable=False, error=str(exc))
    return AnkiStatus(reachable=True, version=version, latency_ms=round((time.perf_counter() - started) * 1000))


async def check_database() -> DatabaseStatus:
    """Run ``SELECT 1`` on the corpus database.

    在語料資料庫執行 ``SELECT 1``。

    Returns:
        whether it answered, and why not
        有沒有回應，以及沒有的原因
    """
    from app.infrastructure.database.corpus_database import require_corpus_session_factory

    try:
        factory = require_corpus_session_factory()

        async def ping() -> None:
            async with factory() as session:
                await session.execute(text("SELECT 1"))

        await asyncio.wait_for(ping(), PROBE_TIMEOUT)
    except TimeoutError:
        return DatabaseStatus(reachable=False, error=f"逾時（超過 {PROBE_TIMEOUT:g} 秒）")
    except Exception as exc:  # noqa: BLE001 - 驅動的錯誤種類很多，全部當成連不上
        logger.warning("儀表板：語料資料庫連不上: %s", exc)
        return DatabaseStatus(reachable=False, error=str(exc) or type(exc).__name__)
    return DatabaseStatus(reachable=True)


async def read_global_models() -> tuple[list[ModelStatus], bool]:
    """Read the models in effect for the text and voice globals.

    讀取文字與語音全域目前生效的模型。

    Returns:
        ``(models, whether the stored settings were read)``; ``([], False)`` when they could not be listed
        ``(模型, 是否讀到存的設定)``；列不出來時為 ``([], False)``
    """
    from app.services import capability_route_service

    try:
        key_views, read_ok = await asyncio.wait_for(capability_route_service.list_routes(), PROBE_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - 讀不到模型只少一行，不影響其他狀態
        logger.warning("儀表板：讀不到全域模型設定: %s", exc)
        return [], False
    models = [
        ModelStatus(route_key=view.route_key, capability=view.capability, label=view.label, problem=view.problem)
        for key_view in key_views
        if key_view.route_key in (GLOBAL_ROUTE_KEY, VOICE_GLOBAL_ROUTE_KEY)
        for view in key_view.views
    ]
    return models, read_ok


async def read_system(anki: AnkiClient) -> SystemStatus:
    """Read the state of the backend and its services; every probe reports its own failure.

    讀取後端與各服務的狀態；每一項檢查自己回報失敗。

    Args:
        anki: the AnkiConnect client
            AnkiConnect 客戶端

    Returns:
        the system status
        系統狀態
    """
    anki_status, database, (models, models_db_ok) = await asyncio.gather(
        _probe_anki(anki), check_database(), read_global_models()
    )
    record = anki.last_sync
    last_sync = None
    if record is not None:
        at = datetime.fromtimestamp(record.at, clock.app_timezone()).isoformat(timespec="seconds")
        last_sync = SyncStatus(at=at, ok=record.ok, error=record.error)
    return SystemStatus(
        git_sha=git_sha(),
        anki=anki_status,
        last_sync=last_sync,
        database=database,
        models=models,
        models_db_ok=models_db_ok,
    )


# =============================================================================
# 待處理 Pending
# =============================================================================


def _draft(session: CreateSession, registry: HandlerRegistry) -> PendingDraft | None:
    """Return the current card-creation draft with its display name.

    回傳目前的建卡草稿與它的顯示名稱。

    Args:
        session: the site-wide create session
            全站共用的建卡工作階段
        registry: the handler registry, for the creator's title
            handler 註冊表，用來取 creator 的標題

    Returns:
        the draft, or ``None`` when there is none
        草稿；沒有時為 ``None``
    """
    from app.services.task_handlers.registry import CreatorNotFoundError

    snapshot = session.snapshot()
    if snapshot is None:
        return None
    name = str(snapshot["handler"])
    try:
        title = registry.get_creator(name).title
    except CreatorNotFoundError:
        title = name
    return PendingDraft(handler=name, title=title, status=str(snapshot["status"]))


async def read_pending(anki: AnkiClient, session: CreateSession, registry: HandlerRegistry) -> PendingItems:
    """Read what is waiting for the user: the creation draft and leech cards.

    讀取等著使用者處理的事：建卡草稿與頑固卡。

    The draft lives in memory and is always readable; the leech count needs Anki and is ``None`` when it fails.

    草稿在記憶體裡，一定讀得到；頑固卡數量要讀 Anki，失敗時為 ``None``。

    Args:
        anki: the AnkiConnect client
            AnkiConnect 客戶端
        session: the site-wide create session
            全站共用的建卡工作階段
        registry: the handler registry
            handler 註冊表

    Returns:
        the pending items
        待處理的事
    """
    leeches = await _section("pending.leeches", lambda: anki.find_cards(_scoped(LEECH_QUERY)))
    return PendingItems(
        draft=_draft(session, registry),
        leeches=Count(count=len(leeches.data), query=LEECH_QUERY) if leeches.ok and leeches.data is not None else None,
        leeches_error=leeches.error.message if leeches.error else None,
    )


# =============================================================================
# 整份與快取 The whole dashboard and its cache
# =============================================================================


async def build_dashboard(anki: AnkiClient, registry: HandlerRegistry, session: CreateSession) -> DashboardResponse:
    """Read every section in parallel.

    平行讀取所有區塊。

    Args:
        anki: the AnkiConnect client
            AnkiConnect 客戶端
        registry: the handler registry
            handler 註冊表
        session: the site-wide create session
            全站共用的建卡工作階段

    Returns:
        the dashboard; sections that could not be read carry their error
        儀表板；讀不到的區塊帶著錯誤
    """
    today, counts, reviews, system, pending = await asyncio.gather(
        _section("today", lambda: read_today(anki)),
        _section("counts", lambda: read_counts(anki, registry)),
        _section("reviews", lambda: read_reviews(anki)),
        read_system(anki),
        read_pending(anki, session, registry),
    )
    return DashboardResponse(
        generated_at=clock.now().isoformat(timespec="seconds"),
        today=today,
        counts=counts,
        reviews=reviews,
        system=system,
        pending=pending,
    )


def _all_anki_sections_ok(response: DashboardResponse) -> bool:
    """Return whether every section that reads Anki succeeded.

    回傳讀 Anki 的區塊是否全部成功。

    Args:
        response: the dashboard
            儀表板

    Returns:
        ``True`` if the response may be cached
        回應可以快取時為 ``True``
    """
    return response.today.ok and response.counts.ok and response.reviews.ok and response.pending.leeches is not None


class DashboardCache:
    """A short-lived cache of the whole dashboard, shared by every request in this process.

    整份儀表板的短效快取，這個 process 內的所有請求共用。

    Concurrent requests while the cache is being filled wait for that one computation instead of querying Anki
    again. A response in which some Anki section failed is returned but not kept.

    快取重算期間同時進來的請求，會等那一次的結果，不會再查一次 Anki。有 Anki 區塊失敗的回應照常回傳，但不留下。
    """

    def __init__(self, ttl: float = CACHE_TTL) -> None:
        """Create an empty cache.

        建立空的快取。

        Args:
            ttl: how long a response stays fresh, in seconds
                回應保持有效的秒數
        """
        self._ttl = ttl
        self._lock = asyncio.Lock()
        self._value: DashboardResponse | None = None
        self._stored_at = 0.0

    def clear(self) -> None:
        """Forget the cached response.

        丟掉快取的回應。
        """
        self._value = None

    async def get(self, build: Callable[[], Awaitable[DashboardResponse]], *, refresh: bool = False) -> DashboardResponse:
        """Return the cached dashboard, or build and cache a new one.

        回傳快取的儀表板，或重新組一份並快取。

        Args:
            build: builds a new dashboard
                組一份新的儀表板
            refresh: whether to ignore the cached response
                是否略過快取

        Returns:
            the dashboard
            儀表板
        """
        async with self._lock:
            fresh = self._value is not None and time.monotonic() - self._stored_at < self._ttl
            if fresh and not refresh:
                return self._value  # type: ignore[return-value]
            response = await build()
            if _all_anki_sections_ok(response):
                self._value, self._stored_at = response, time.monotonic()
            else:
                self._value = None
            return response


dashboard_cache = DashboardCache()
