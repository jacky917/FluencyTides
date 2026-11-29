"""The web dashboard: card counts, today's reviews, the review trend, and system status.

網頁儀表板：卡片數量、今日複習、複習趨勢與系統狀態（計畫書 docs/archive/dashboard_stats_FEAT_2026-11-28.md、
docs/wip/dashboard_health_FEAT_2026-11-29.md）。

Every section is read in parallel. The three Anki sections and the leech count each have their own timeout,
and a failure only marks that section as failed; the system status and the creation draft catch every error
themselves, so the response is always 200 (plan D1). Anki is queried through ``multi`` so each section costs
one or two round trips to the NAS (D3). The whole response is cached for 60 seconds, but only when nothing
in it failed, so a recovered service shows up on the next request (D5); the in-memory parts (the draft, the
last sync, the model call records) are always read fresh. Everything here only reads, except ``sync_now``,
which syncs with AnkiWeb for the refresh button.

每個區塊平行讀取。三個 Anki 區塊與頑固卡數量各有逾時，失敗只會把那一塊標成失敗；系統狀態與建卡草稿自己
接住所有錯誤，所以回應一定是 200（計畫書 D1）。Anki 透過 ``multi`` 查詢，每個區塊只需要一兩次到 NAS 的
往返（D3）。整份回應快取 60 秒，但只有裡面沒有任何失敗時才快取，服務恢復後下一次請求就看得到（D5）；
記憶體裡的部分（草稿、最後一次同步、模型呼叫紀錄）每次都重新讀。這裡都只讀取，只有 ``sync_now`` 例外，
它為重新整理按鈕和 AnkiWeb 同步。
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
from sqlalchemy.exc import SQLAlchemyError

from app.core import clock
from app.infrastructure.anki.client import (
    AnkiActionError,
    AnkiClient,
    AnkiConnectError,
    AnkiConnectTimeoutError,
    SyncRecord,
)
from app.infrastructure.call_record import CallRecord, speech_eval_calls, text_llm_calls
from app.infrastructure.anki.search import deck_term, note_types_query
from app.infrastructure.llm.routing import GLOBAL_ROUTE_KEY, VOICE_GLOBAL_ROUTE_KEY
from app.schemas.dashboard import (
    AnkiStatus,
    CallStatus,
    CardCounts,
    CardStates,
    Count,
    DashboardResponse,
    DatabaseStatus,
    DeckRow,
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
    TypeStates,
)

if TYPE_CHECKING:
    from app.services.create_session import CreateSession
    from app.services.task_handlers.registry import HandlerRegistry

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Per-section timeout: AnkiConnect on the NAS is sometimes slow, but the page must not wait too long. Longer
# than the plan's first guess of 5 seconds so a large collection's counts are not cut off.
# 每個區塊的逾時：NAS 上的 AnkiConnect 偶爾慢，但不能讓整頁等太久。比計畫書一開始估的 5 秒長，
# 避免收藏很大時數量區塊被截斷。
SECTION_TIMEOUT = 8.0
# Timeout of each probe in the system section (AnkiConnect's version, MySQL's SELECT 1, the route settings).
# 系統狀態裡單項檢查的逾時（AnkiConnect 的 version、MySQL 的 SELECT 1、讀路由設定）。
PROBE_TIMEOUT = 5.0
CACHE_TTL = 60.0
REVIEW_DAYS = 30
# Anki's own definition of a mature card (plan D3). Anki 統計頁對「成熟」的定義（計畫書 D3）。
MATURE_IVL = 21
# Anki's default day cutoff (4 a.m.). Used only when today has no reviews yet, so Anki's data cannot tell which
# day is today; wrong by a day if the user changed the cutoff in Anki.
# Anki 預設的換日時間（凌晨 4 點）。只在今天還沒有複習、無法從 Anki 的資料推出「今天」時使用；
# 使用者在 Anki 改過換日時間時會差一天。
ANKI_DAY_CUTOFF_HOURS = 4

UNKNOWN_SHA = "unknown"
ALL_DECKS = "deck:*"
OTHER_TYPES_TITLE = "其他"

# Disjoint state searches (plan D3). ``is:review`` also matches relearning cards, so young and mature exclude
# ``is:learn``.
# 排程狀態的搜尋語句，彼此互斥（計畫書 D3）。``is:review`` 也含重新學習中的卡，所以年輕、成熟都排除 ``is:learn``。
STATE_QUERIES: dict[str, str] = {
    "suspended": "is:suspended",
    "new": "is:new -is:suspended",
    "learn": "is:learn -is:suspended",
    "young": f"is:review -is:learn prop:ivl<{MATURE_IVL} -is:suspended",
    "mature": f"is:review -is:learn prop:ivl>={MATURE_IVL} -is:suspended",
}
ADDED_7_QUERY = "added:7"
ADDED_30_QUERY = "added:30"
# What today's numbers link to. The lists are not cut by the daily limits, and ``rated:1`` lists distinct cards
# while the number counts reviews (see ``TodayStats``).
# 今日的四個數字點下去列出的卡。清單不套每日上限；``rated:1`` 列的是不重複的卡，數字算的是複習次數
# （見 ``TodayStats``）。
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
    """Return ``query`` with ``deck:*`` in front, exactly as the cards page sends a search without a deck.

    回傳前面加上 ``deck:*`` 的 ``query``，和卡片頁在沒選牌組時送出的搜尋完全相同。

    A non-empty search already covers the whole collection, so ``deck:*`` does not change the count; it is added
    so the count comes from the same query as the list a number links to (``card_browse_service.build_query``).

    非空白的搜尋本來就涵蓋整個收藏，``deck:*`` 不會改變數量；加上它是為了讓數字和點過去的清單來自同一個
    查詢（``card_browse_service.build_query``）。

    Args:
        query: an Anki search
            Anki 搜尋語句

    Returns:
        the scoped search
        加上範圍的搜尋語句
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


def _first_line(exc: BaseException) -> str:
    """Return the first line of an exception's message, or its class name when the message is empty.

    回傳例外訊息的第一行；訊息是空的時回傳類別名稱。

    Driver errors (SQLAlchemy) append background links and SQL on later lines; the dashboard shows only the
    first line, and the full error goes to the log.

    驅動的錯誤（SQLAlchemy）會在後面幾行附上說明連結與 SQL；儀表板只顯示第一行，完整的錯誤寫在 log。

    Args:
        exc: the exception
            例外

    Returns:
        a short message
        簡短的訊息
    """
    message = str(exc).strip()
    return message.splitlines()[0] if message else type(exc).__name__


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

    Unreachable Anki and timeouts are logged as warnings (the Anki client has already logged the transport
    error). An error Anki reports for the request itself is logged as an error, because on the dashboard it
    almost always means a bad query or an unsupported AnkiConnect version. Anything else gets a traceback.

    Anki 連不上與逾時記成 warning（Anki 客戶端已經記過傳輸層的錯誤）。Anki 對請求本身回報的錯誤記成 error，
    因為在儀表板上它幾乎都代表查詢語句有錯或 AnkiConnect 版本不支援。其他錯誤記下完整的堆疊。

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
        return Section.success(await asyncio.wait_for(read(), SECTION_TIMEOUT))
    except Exception as exc:  # noqa: BLE001 - one section's failure must not take down the dashboard 一個區塊的任何失敗都不能拖垮整個儀表板
        if isinstance(exc, TimeoutError):
            logger.warning("儀表板區塊 %s 逾時（超過 %g 秒）", name, SECTION_TIMEOUT)
        elif isinstance(exc, AnkiActionError):
            logger.error("儀表板區塊 %s：Anki 拒絕了請求（多半是查詢語句或版本問題）: %s", name, exc)
        elif isinstance(exc, AnkiConnectError):
            logger.warning("儀表板區塊 %s 讀不到 Anki: %s", name, exc)
        else:
            logger.exception("儀表板區塊 %s 發生未預期的錯誤", name)
        return Section.failure(_section_error(exc))


def _due_total(row: dict[str, object]) -> int:
    """Return the new, learning, and review cards left today in one ``getDeckStats`` row.

    回傳 ``getDeckStats`` 一列今天還剩的新卡、學習中與複習卡合計。

    Args:
        row: one deck's stats
            一個牌組的統計

    Returns:
        the sum of the three counts
        三項的合計
    """
    return int(row["new_count"]) + int(row["learn_count"]) + int(row["review_count"])  # type: ignore[call-overload]


# =============================================================================
# 今日 Today
# =============================================================================


async def read_today(anki: AnkiClient) -> TodayStats:
    """Read what is due today (after the daily limits) and how many reviews were done today.

    讀取今天到期的數量（已套用每日上限）與今天的複習次數。

    Only the top-level decks are added up: a parent deck's counts already include its sub-decks. Only names
    just read from ``deckNames`` are sent, because ``getDeckStats`` may create a deck for an unknown name.

    只加總頂層牌組：父牌組的數字已經含子牌組。只送剛從 ``deckNames`` 讀到的名稱，因為 ``getDeckStats``
    遇到不存在的名稱可能會建立牌組。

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
    rows = list(dict(stats).values())  # type: ignore[call-overload]
    return TodayStats(
        new=Count(count=sum(int(row["new_count"]) for row in rows), query=TODAY_NEW_QUERY),
        learn=Count(count=sum(int(row["learn_count"]) for row in rows), query=TODAY_LEARN_QUERY),
        review=Count(count=sum(int(row["review_count"]) for row in rows), query=TODAY_REVIEW_QUERY),
        reviewed=Count(count=int(reviewed), query=REVIEWED_TODAY_QUERY),  # type: ignore[call-overload]
    )


# =============================================================================
# 卡片數量 Card counts
# =============================================================================


def _type_row(
    handler: str | None,
    title: str,
    query: str,
    note_ids: list[int],
    type_cards: set[int],
    card_ids: dict[str, set[int]],
) -> TypeRow:
    """Build one card type's row by intersecting its cards with every collection-wide card count.

    把一種卡片類型的卡片和整個收藏的每一項卡片計數取交集，組成這個類型的那一列。

    Args:
        handler: the handler name, or ``None`` for note types no handler owns
            handler 名稱；不屬於任何 handler 的為 ``None``
        title: the display name
            顯示名稱
        query: the type's search
            這個類型的搜尋語句
        note_ids: the type's notes
            這個類型的筆記
        type_cards: the type's cards
            這個類型的卡片
        card_ids: the cards of every collection-wide count, keyed like ``card_queries`` in :func:`read_counts`
            整個收藏每一項計數的卡片，鍵和 :func:`read_counts` 的 ``card_queries`` 相同

    Returns:
        the row
        這一列
    """
    def within(key: str) -> int:
        return len(type_cards & card_ids[key])

    return TypeRow(
        handler=handler,
        title=title,
        notes=Count(count=len(note_ids), query=query),
        cards=len(type_cards),
        states=TypeStates(**{key: within(key) for key in STATE_QUERIES}),
        added_7=within("added_7"),
        added_30=within("added_30"),
    )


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

    # One multi with every count, matched back by position: notes, the card counts, each type's notes, each
    # type's cards, the decks, and getDeckStats last.
    # 一次 multi 送出所有計數，依位置對回去：筆記、卡片計數、各類型的筆記、各類型的卡片、牌組，getDeckStats
    # 一定在最後。
    card_queries = {
        "cards": ALL_DECKS,
        **{key: _scoped(query) for key, query in STATE_QUERIES.items()},
        "added_7": _scoped(ADDED_7_QUERY),
        "added_30": _scoped(ADDED_30_QUERY),
    }
    actions: list[dict[str, object]] = [{"action": "findNotes", "params": {"query": ALL_DECKS}}]
    actions += [{"action": "findCards", "params": {"query": query}} for query in card_queries.values()]
    actions += [{"action": "findNotes", "params": {"query": _scoped(query)}} for _, _, query in type_rows]
    actions += [{"action": "findCards", "params": {"query": _scoped(query)}} for _, _, query in type_rows]
    actions += [{"action": "findCards", "params": {"query": deck_term(name)}} for name in top]
    actions.append({"action": "getDeckStats", "params": {"decks": top}})
    results = await anki.multi(actions)

    notes_total = len(results[0])  # type: ignore[arg-type]
    card_ids = {key: set(ids) for key, ids in zip(card_queries, results[1:])}  # type: ignore[call-overload]
    card_counts = {key: len(ids) for key, ids in card_ids.items()}
    rest = results[1 + len(card_queries):]
    type_notes = rest[: len(type_rows)]
    type_cards = rest[len(type_rows): 2 * len(type_rows)]
    deck_counts = rest[2 * len(type_rows): 2 * len(type_rows) + len(top)]
    due_by_name = {str(row["name"]): _due_total(row) for row in dict(rest[-1]).values()}  # type: ignore[call-overload]

    states = {key: Count(count=card_counts[key], query=query) for key, query in STATE_QUERIES.items()}
    other = card_counts["cards"] - sum(item.count for item in states.values())
    if other < 0:
        # 互斥的前提被打破（Anki 的搜尋語意變了，或計數之間卡片剛好換了狀態）：照樣顯示，但要看得到。
        # The disjointness assumption broke (Anki's search semantics changed, or cards moved between counts).
        logger.warning(
            "儀表板：卡片狀態加總 %d 超過總數 %d，STATE_QUERIES 可能不再互斥",
            card_counts["cards"] - other,
            card_counts["cards"],
        )
    return CardCounts(
        notes=notes_total,
        cards=card_counts["cards"],
        states=CardStates(**states, other=max(0, other)),
        added_7=Count(count=card_counts["added_7"], query=ADDED_7_QUERY),
        added_30=Count(count=card_counts["added_30"], query=ADDED_30_QUERY),
        by_type=[
            _type_row(handler, title, query, notes, set(cards), card_ids)  # type: ignore[arg-type,call-overload]
            for (handler, title, query), notes, cards in zip(type_rows, type_notes, type_cards)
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
    ``now`` and Anki's default cutoff, assuming the Anki host uses ``APP_TIMEZONE``, and moved past the newest
    day in the history if needed (that day cannot be today, since today has no reviews). A wrong estimate
    shifts the trend's last bar and the streak by one day.

    Anki 以自己的換日時間與 Anki 主機的時區決定日期，這個後端不知道這兩者。今天有複習時，歷史中最新的
    那天就是今天。否則依 ``now`` 與 Anki 預設的換日時間推算（假設 Anki 主機的時區就是 ``APP_TIMEZONE``），
    必要時移到歷史中最新那天的後一天（今天沒有複習，所以最新那天不會是今天）。推算錯時，趨勢的最後一根
    與連續天數會差一天。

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

    Today's count is ``reviewed_today`` rather than the history's entry, so the trend's last bar always matches
    "reviewed today" in the today section; the two AnkiConnect actions can disagree around the day cutoff. The
    streak looks at the whole history, so it can be longer than ``days``.

    今天的數量用 ``reviewed_today``，不用歷史中的那一筆，讓趨勢的最後一根一定和「今日」區塊的「今天已複習」
    相同；兩個 AnkiConnect 動作在換日前後可能不一致。連續天數看整段歷史，所以可能超過 ``days``。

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
    entries = [ReviewDay(date=day, count=counts.get(day, 0)) for day in window]
    total = sum(entry.count for entry in entries)

    # Today without reviews yet does not break the streak: count back from yesterday.
    # 今天還沒複習不算中斷，從昨天往回數。
    streak = 0
    day = today if counts.get(today, 0) > 0 else today - timedelta(days=1)
    while counts.get(day, 0) > 0:
        streak += 1
        day -= timedelta(days=1)
    return ReviewTrend(days=entries, total=total, average=round(total / days, 1), streak=streak)


async def read_reviews(anki: AnkiClient) -> ReviewTrend:
    """Read the reviews per day of the last ``REVIEW_DAYS`` days.

    讀取最近 ``REVIEW_DAYS`` 天每天的複習次數。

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
    """Call AnkiConnect's ``version`` and time the round trip; never raises.

    呼叫 AnkiConnect 的 ``version`` 並量往返時間；不會拋出例外。

    It runs alongside the Anki sections, and AnkiConnect answers one request at a time, so the round trip can
    include waiting behind them.

    它和 Anki 區塊同時送出，而 AnkiConnect 一次只處理一個請求，所以往返時間可能包含排在它們後面的等待。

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
    except (TimeoutError, AnkiConnectTimeoutError):
        logger.warning("儀表板：AnkiConnect 的 version 探測逾時（超過 %g 秒）", PROBE_TIMEOUT)
        return AnkiStatus(reachable=False, kind="timeout", error=f"沒有回應（超過 {PROBE_TIMEOUT:g} 秒）")
    except AnkiActionError as exc:
        return AnkiStatus(reachable=False, kind="error", error=str(exc))
    except AnkiConnectError as exc:
        # Refused, HTTP errors (a proxy's 502), a dropped network: all unreachable.
        # 連線被拒、HTTP 錯誤（例如代理回 502）、網路中斷：都是連不上。
        return AnkiStatus(reachable=False, kind="unreachable", error=str(exc))
    except Exception as exc:  # noqa: BLE001 - the system section must always answer (plan D1) 系統狀態一定要回得來
        logger.exception("儀表板：AnkiConnect 的 version 探測發生未預期的錯誤")
        return AnkiStatus(
            reachable=False, kind="error", error=f"AnkiConnect 的回應無法解讀（{type(exc).__name__}），詳見後端 log"
        )
    return AnkiStatus(
        reachable=True, kind="ok", version=version, latency_ms=round((time.perf_counter() - started) * 1000)
    )


async def check_database() -> DatabaseStatus:
    """Run ``SELECT 1`` on the corpus database; never raises.

    在語料資料庫執行 ``SELECT 1``；不會拋出例外。

    Returns:
        whether it answered, and why not
        有沒有回應，以及沒有的原因
    """
    from app.infrastructure.database.corpus_database import require_corpus_session_factory

    async def ping() -> None:
        async with require_corpus_session_factory()() as session:
            await session.execute(text("SELECT 1"))

    try:
        await asyncio.wait_for(ping(), PROBE_TIMEOUT)
    except TimeoutError:
        logger.warning("儀表板：語料資料庫的 SELECT 1 逾時（超過 %g 秒）", PROBE_TIMEOUT)
        return DatabaseStatus(reachable=False, error=f"逾時（超過 {PROBE_TIMEOUT:g} 秒）")
    except (SQLAlchemyError, OSError) as exc:
        # 連不上或沒設定（ConnectionError 是 OSError）：預期內的狀況。Unreachable or not configured: expected.
        logger.warning("儀表板：語料資料庫連不上: %s", exc)
        return DatabaseStatus(reachable=False, error=_first_line(exc))
    except Exception as exc:  # noqa: BLE001 - the system section must always answer 系統狀態一定要回得來
        logger.exception("儀表板：檢查語料資料庫時發生未預期的錯誤")
        return DatabaseStatus(reachable=False, error=f"檢查時發生未預期的錯誤（{type(exc).__name__}），詳見後端 log")
    return DatabaseStatus(reachable=True)


async def read_llm_settings() -> tuple[str | None, str | None, str | None]:
    """Check whether the text and voice global settings can be used; never raises.

    檢查文字與語音全域設定能不能用；不會拋出例外。

    Uses the same check as the tool settings page (``RouteView.problem``: a package the endpoint needs is
    missing, or the ``.env`` layer is misconfigured). ``list_routes`` handles an unreadable database itself
    (it returns the ``.env`` defaults), so only a timeout or a bug ends up in the error.

    沿用工具設定頁的檢查（``RouteView.problem``：端點需要的套件沒裝、``.env`` 那一層設定錯誤）。
    ``list_routes`` 自己會處理資料庫讀不到的情況（回傳 ``.env`` 預設），所以只有逾時或程式錯誤會成為錯誤訊息。

    Returns:
        ``(the first problem among the text global's capabilities, the same for the voice global, why the
        settings could not be read)``; each is ``None`` when fine
        ``(文字全域各能力中的第一個問題, 語音全域的同上, 讀不到設定的原因)``；沒有問題時各為 ``None``
    """
    from app.services import capability_route_service

    try:
        # Whether the stored settings were read does not matter here: unreadable stored settings fall back to
        # the .env defaults, which are what is in effect, and the database line shows the database itself.
        # 有沒有讀到存的設定在這裡不重要：讀不到時回到 .env 預設，那正是目前生效的設定；資料庫那一列會顯示資料庫本身。
        key_views, _ = await asyncio.wait_for(capability_route_service.list_routes(), PROBE_TIMEOUT)
    except TimeoutError:
        logger.warning("儀表板：讀取全域模型設定逾時（超過 %g 秒）", PROBE_TIMEOUT)
        return None, None, f"讀取模型設定逾時（超過 {PROBE_TIMEOUT:g} 秒）"
    except Exception as exc:  # noqa: BLE001 - a settings problem must not hide the other statuses 不能影響其他狀態
        logger.exception("儀表板：讀取全域模型設定時發生未預期的錯誤")
        return None, None, f"讀取模型設定失敗（{type(exc).__name__}），詳見後端 log"

    def first_problem(route_key: str) -> str | None:
        for key_view in key_views:
            if key_view.route_key == route_key:
                return next((view.problem for view in key_view.views if view.problem), None)
        logger.warning("儀表板：能力路由清單裡沒有全域鍵 %s，無法檢查它的設定", route_key)
        return None

    return first_problem(GLOBAL_ROUTE_KEY), first_problem(VOICE_GLOBAL_ROUTE_KEY), None


def _iso(timestamp: float) -> str:
    """Format a Unix timestamp as ISO 8601 in ``APP_TIMEZONE``.

    把 Unix 時間戳格式化成 ``APP_TIMEZONE`` 的 ISO 8601。

    Args:
        timestamp: seconds since the epoch
            自 epoch 起的秒數

    Returns:
        the time to the second
        到秒的時間
    """
    return datetime.fromtimestamp(timestamp, clock.app_timezone()).isoformat(timespec="seconds")


def call_status(record: CallRecord, problem: str | None) -> CallStatus:
    """Summarize the in-memory record of one kind of model call.

    整理某一種模型呼叫的記憶體紀錄。

    Args:
        record: the call record
            呼叫紀錄
        problem: the settings problem, from ``read_llm_settings``
            設定的問題，來自 ``read_llm_settings``

    Returns:
        the status; ``failing`` when the latest failure is later than the latest success
        狀態；最近一次失敗晚於最近一次成功時 ``failing`` 為真
    """
    failure = record.last_failure
    failing = failure is not None and (record.last_success is None or failure.at > record.last_success)
    return CallStatus(
        last_success_at=_iso(record.last_success) if record.last_success is not None else None,
        last_failure_at=_iso(failure.at) if failure else None,
        last_error=failure.error if failure else None,
        last_failure_source=failure.source if failure else None,
        failing=failing,
        problem=problem,
    )


def sync_status(record: SyncRecord | None) -> SyncStatus | None:
    """Convert the Anki client's last sync record for the dashboard.

    把 Anki 客戶端最後一次同步的紀錄轉成儀表板的格式。

    Args:
        record: the record, or ``None`` if no sync since the backend started
            紀錄；後端啟動後還沒同步過時為 ``None``

    Returns:
        the sync status, or ``None``
        同步狀態，或 ``None``
    """
    if record is None:
        return None
    return SyncStatus(at=_iso(record.at), ok=record.ok, kind=record.kind, error=record.error)


async def read_system(anki: AnkiClient) -> SystemStatus:
    """Read the state of the backend and its services; every probe reports its own failure, so this never raises.

    讀取後端與各服務的狀態；每一項檢查自己回報失敗，所以這裡不會拋出例外。

    Args:
        anki: the AnkiConnect client
            AnkiConnect 客戶端

    Returns:
        the system status
        系統狀態
    """
    anki_status, database, (text_problem, voice_problem, settings_error) = await asyncio.gather(
        _probe_anki(anki), check_database(), read_llm_settings()
    )
    return SystemStatus(
        git_sha=git_sha(),
        anki=anki_status,
        last_sync=sync_status(anki.last_sync),
        database=database,
        text_llm=call_status(text_llm_calls, text_problem),
        speech_eval=call_status(speech_eval_calls, voice_problem),
        llm_settings_error=settings_error,
    )


# =============================================================================
# 待處理 Pending
# =============================================================================


def read_draft(session: CreateSession, registry: HandlerRegistry) -> tuple[PendingDraft | None, str | None]:
    """Return the current card-creation draft with its display name; never raises.

    回傳目前的建卡草稿與它的顯示名稱；不會拋出例外。

    The draft lives in memory, so this is cheap and is read again even when the rest of the dashboard comes
    from the cache.

    草稿在記憶體裡，讀起來不花成本，所以儀表板其他部分來自快取時也會重新讀。

    Args:
        session: the site-wide create session
            全站共用的建卡工作階段
        registry: the handler registry, for the creator's title
            handler 註冊表，用來取 creator 的標題

    Returns:
        ``(the draft or None when there is none, why it could not be read)``
        ``(草稿；沒有時為 None, 讀不到的原因)``
    """
    from app.services.task_handlers.registry import CreatorNotFoundError

    try:
        snapshot = session.snapshot()
        if snapshot is None:
            return None, None
        name = str(snapshot["handler"])
        try:
            title = registry.get_creator(name).title
        except CreatorNotFoundError:
            logger.warning("儀表板：建卡草稿的 creator %s 已不在註冊表，標題改用名稱", name)
            title = name
        return PendingDraft(handler=name, title=title, status=snapshot["status"]), None  # type: ignore[arg-type]
    except Exception:  # noqa: BLE001 - the pending section must always answer 待處理一定要回得來
        logger.exception("儀表板：讀取建卡草稿時發生未預期的錯誤")
        return None, "讀取建卡草稿時發生未預期的錯誤，詳見後端 log"


async def read_pending(anki: AnkiClient, session: CreateSession, registry: HandlerRegistry) -> PendingItems:
    """Read what is waiting for the user: the creation draft and leech cards; never raises.

    讀取等著使用者處理的事：建卡草稿與頑固卡；不會拋出例外。

    Args:
        anki: the AnkiConnect client
            AnkiConnect 客戶端
        session: the site-wide create session
            全站共用的建卡工作階段
        registry: the handler registry
            handler 註冊表

    Returns:
        the pending items; the leech count is a section of its own because it needs Anki
        待處理的事；頑固卡數量要讀 Anki，所以自己是一個區塊
    """

    async def leeches() -> Count:
        return Count(count=len(await anki.find_cards(_scoped(LEECH_QUERY))), query=LEECH_QUERY)

    draft, draft_error = read_draft(session, registry)
    return PendingItems(draft=draft, draft_error=draft_error, leeches=await _section("pending.leeches", leeches))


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


def with_live_state(
    response: DashboardResponse, anki: AnkiClient, session: CreateSession, registry: HandlerRegistry
) -> DashboardResponse:
    """Return ``response`` with the in-memory parts read again: the draft, the last sync, and the model calls.

    回傳重新讀過記憶體部分的 ``response``：草稿、最後一次同步與模型呼叫紀錄。

    They change faster than the cache expires (a sync from the refresh button, a draft finishing) and cost
    nothing to read; the settings problems come from the cached response. ``generated_at`` keeps the cached
    value, so these times can be later than it (by up to the cache's 60 seconds).

    它們變得比快取過期還快（按重新整理的同步、草稿生成完成），而且讀起來不花成本；設定的問題沿用快取的回應。
    ``generated_at`` 維持快取的值，所以這些時間可能比它晚（最多快取的 60 秒）。

    Args:
        response: the dashboard, possibly from the cache
            儀表板，可能來自快取
        anki: the AnkiConnect client, for its last sync record
            AnkiConnect 客戶端，取它最後一次同步的紀錄
        session: the site-wide create session
            全站共用的建卡工作階段
        registry: the handler registry
            handler 註冊表

    Returns:
        a copy with the current values; ``response`` itself is not changed
        換上目前狀態的副本；``response`` 本身不變
    """
    draft, draft_error = read_draft(session, registry)
    system = response.system
    return response.model_copy(
        update={
            "pending": response.pending.model_copy(update={"draft": draft, "draft_error": draft_error}),
            "system": system.model_copy(
                update={
                    "last_sync": sync_status(anki.last_sync),
                    "text_llm": call_status(text_llm_calls, system.text_llm.problem),
                    "speech_eval": call_status(speech_eval_calls, system.speech_eval.problem),
                }
            ),
        }
    )


# One manual sync at a time: the refresh button is disabled only in its own page, so two tabs or devices could
# otherwise start overlapping forced syncs, and the later one could fail and overwrite the real result.
# 同一時間只有一次手動同步：重新整理按鈕只在自己那一頁停用，不擋的話兩個分頁或裝置會同時強制同步，
# 後到的那次可能失敗，蓋掉真正的結果。
_manual_sync_lock = asyncio.Lock()


async def sync_now(anki: AnkiClient) -> SyncStatus | None:
    """Sync with AnkiWeb right away, ignoring the debounce; never raises.

    馬上和 AnkiWeb 同步，不受防抖限制；不會拋出例外。

    When a manual sync is already running, this waits for it and returns its outcome instead of starting
    another one.

    已經有一次手動同步在跑時，等它結束並回傳它的結果，不另外再同步一次。

    For the dashboard's refresh button (plan D1). Waits about ``AnkiClient.SYNC_TIMEOUT`` at most (a dropped
    connection is retried); the outcome is recorded on the client either way, so the dashboard shows it.

    給儀表板的重新整理按鈕用（計畫書 D1）。最長大約等 ``AnkiClient.SYNC_TIMEOUT``（連線中斷會重試）；
    結果不論成敗都記在客戶端，儀表板會顯示。

    Args:
        anki: the AnkiConnect client
            AnkiConnect 客戶端

    Returns:
        the latest recorded sync, normally this one (a sync triggered elsewhere at the same moment may have
        finished later); ``None`` only if nothing was recorded
        最近一次記下的同步，通常就是這一次（同一時間別處觸發的同步可能比較晚結束）；什麼都沒記下時為 ``None``
    """
    if _manual_sync_lock.locked():
        async with _manual_sync_lock:
            # 只是等前一次結束，不再同步。Only waits for the running sync to finish.
            logger.info("儀表板：已經有一次手動同步在跑，等它結束並沿用結果")
        return sync_status(anki.last_sync)
    async with _manual_sync_lock:
        try:
            await anki.sync(raise_errors=False, force=True)
        except Exception:  # noqa: BLE001 - recorded on the client; the button must get an answer 客戶端已記錄，按鈕要拿到結果
            logger.exception("儀表板：手動同步時發生未預期的錯誤")
    return sync_status(anki.last_sync)


class DashboardCache:
    """A short-lived cache of the whole dashboard, shared by every request in this process.

    整份儀表板的短效快取，這個 process 內的所有請求共用。

    One computation runs at a time. Requests that arrive meanwhile wait for it and share its result when that
    result was kept; when it was not (something failed, see ``DashboardResponse.cacheable``), each waiting
    request computes again in turn. A result that is not kept also drops the previous one, so a refresh that
    finds a failure is not followed by older, healthier data.

    同一時間只有一次計算。期間進來的請求會等它，結果被留下時就共用；沒被留下時（有東西失敗，見
    ``DashboardResponse.cacheable``），等待中的請求會依序各自重算。沒被留下的結果也會丟掉先前的快取，
    重新整理發現失敗之後，不會再拿到較舊、看起來正常的資料。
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

    async def get(
        self, build: Callable[[], Awaitable[DashboardResponse]], *, refresh: bool = False
    ) -> DashboardResponse:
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
            if response.cacheable():
                self._value, self._stored_at = response, time.monotonic()
            else:
                self._value = None
            return response


dashboard_cache = DashboardCache()
