"""Response models for the web dashboard.

網頁儀表板的回應模型（計畫書 docs/archive/dashboard_stats_FEAT_2026-11-28.md、
docs/wip/dashboard_health_FEAT_2026-11-29.md）。

The dashboard is one response made of independent sections; each one either carries its data or says why it
could not be read, so Anki being down still leaves the other sections visible (plan D1).

儀表板是一個回應，由幾個各自獨立的區塊組成；每個區塊要嘛帶著資料，要嘛說明為什麼讀不到，
所以 Anki 關著時其他區塊照樣看得到（計畫書 D1）。
"""

import datetime as dt
from typing import Generic, Literal, TypeVar

from pydantic import BaseModel, Field, model_validator

from app.infrastructure.anki.client import SyncKind
from app.services.create_session import DraftStatus

T = TypeVar("T")

SectionErrorCode = Literal["ANKI_UNREACHABLE", "ANKI_ERROR", "TIMEOUT", "INTERNAL"]


class SectionError(BaseModel):
    """Why one dashboard section could not be read.

    儀表板某個區塊讀不到的原因。

    Attributes:
        code: ``ANKI_UNREACHABLE`` (no answer), ``ANKI_ERROR`` (Anki rejected the request), ``TIMEOUT``, or
            ``INTERNAL`` (a bug; details in the backend log)
            ``ANKI_UNREACHABLE``（沒有回應）、``ANKI_ERROR``（Anki 拒絕了請求）、``TIMEOUT`` 或
            ``INTERNAL``（程式錯誤，詳見後端 log）
        message: a message for the user, in Chinese
            給使用者看的中文訊息
    """

    code: SectionErrorCode
    message: str


class Section(BaseModel, Generic[T]):
    """One dashboard section: its data, or why it could not be read.

    儀表板的一個區塊：它的資料，或讀不到的原因。

    Attributes:
        ok: whether the section was read; when ``True`` ``data`` is set, otherwise ``error`` is
            是否讀到；``True`` 時有 ``data``，否則有 ``error``
        data: the section's data
            區塊的資料
        error: why the section could not be read
            讀不到的原因
    """

    ok: bool
    data: T | None = None
    error: SectionError | None = None

    @classmethod
    def success(cls, data: T) -> "Section[T]":
        """Create a section that was read.

        建立讀到的區塊。

        Args:
            data: the section's data
                區塊的資料

        Returns:
            a section with ``ok`` set and no error
            ``ok`` 為真、沒有錯誤的區塊
        """
        return cls(ok=True, data=data)

    @classmethod
    def failure(cls, error: SectionError) -> "Section[T]":
        """Create a section that could not be read.

        建立讀不到的區塊。

        Args:
            error: why it could not be read
                讀不到的原因

        Returns:
            a section without data
            沒有資料的區塊
        """
        return cls(ok=False, error=error)


class Count(BaseModel):
    """A number on the dashboard and the Anki search that lists what it counts.

    儀表板上的一個數字，以及列出這些卡片的 Anki 搜尋語句。

    Attributes:
        count: how many
            數量
        query: the Anki search for the cards page's ``q`` parameter (combined there with ``deck:*``)
            卡片頁 ``q`` 參數用的 Anki 搜尋語句（卡片頁會再加上 ``deck:*``）
    """

    count: int
    query: str


class TodayStats(BaseModel):
    """What is due today and what has been done today.

    今天到期的數量與今天已經做了多少。

    The due counts follow each deck's daily limits, like Anki's deck list; their searches list every matching
    card without the limits, so the cards page can show more.

    到期數量套用每個牌組的每日上限，和 Anki 的牌組清單相同；搜尋語句列出所有符合的卡、不套上限，
    所以卡片頁可能列出更多。

    Attributes:
        new: new cards left for today
            今天還剩的新卡
        learn: learning cards due today
            今天到期的學習中卡片
        review: review cards left for today
            今天還剩的複習卡
        reviewed: reviews done today, by Anki's day cutoff; the search lists the cards answered today
            今天已複習的次數，依 Anki 的換日時間；搜尋語句列出今天答過的卡
    """

    new: Count
    learn: Count
    review: Count
    reviewed: Count


class CardStates(BaseModel):
    """Cards by scheduling state; the six counts are disjoint and normally add up to the card total.

    依排程狀態分的卡片數；六項互斥，正常情況下加起來等於卡片總數。

    If the five searches ever overlap, ``other`` stays 0 and the backend logs a warning, so the sum is then
    larger than the total.

    五個搜尋語句若出現重疊，``other`` 維持 0、後端記一筆 warning，這時加起來會大於總數。

    Attributes:
        new: new cards that are not suspended
            沒暫停的新卡
        learn: cards in learning or relearning that are not suspended
            沒暫停的學習中（含重新學習）卡片
        young: review cards with an interval under 21 days that are not suspended
            間隔少於 21 天、沒暫停的複習卡
        mature: review cards with an interval of 21 days or more that are not suspended
            間隔 21 天以上、沒暫停的複習卡
        suspended: suspended cards
            暫停的卡
        other: cards in none of the above (the total minus the five counts, never negative); normally 0
            不屬於以上任何一類的卡（總數減去五項，不會是負數）；正常為 0
    """

    new: Count
    learn: Count
    young: Count
    mature: Count
    suspended: Count
    other: int


class TypeStates(BaseModel):
    """One card type's cards by scheduling state, split the same way as :class:`CardStates`.

    一種卡片類型的卡片依排程狀態的數量，分法和 :class:`CardStates` 相同。

    Attributes:
        new: new cards that are not suspended
            沒暫停的新卡
        learn: cards in learning or relearning that are not suspended
            沒暫停的學習中（含重新學習）卡片
        young: review cards with an interval under 21 days that are not suspended
            間隔少於 21 天、沒暫停的複習卡
        mature: review cards with an interval of 21 days or more that are not suspended
            間隔 21 天以上、沒暫停的複習卡
        suspended: suspended cards
            暫停的卡
    """

    new: int
    learn: int
    young: int
    mature: int
    suspended: int


class TypeRow(BaseModel):
    """One card type (handler): its search and its share of every count in :class:`CardCounts`.

    一種卡片類型（handler）：它的搜尋語句，以及它在 :class:`CardCounts` 每一項數量中佔了多少。

    The rows split the collection without overlap (every note type belongs to exactly one row), so adding up
    the rows of the types being counted gives the counts for just those types.

    各列把整個收藏分開、彼此不重疊（每個筆記類型只屬於一列），所以把要算的類型的各列加起來，就是只算這些
    類型時的數量。

    Attributes:
        handler: the handler name; ``None`` for the row of note types no handler owns
            handler 名稱；不屬於任何 handler 的筆記類型那一列為 ``None``
        title: the display name
            顯示名稱
        notes: the number of notes and the search that lists their cards (the type's search)
            筆記數，以及列出它們的卡片的搜尋語句（也就是這個類型的搜尋語句）
        cards: the number of cards
            卡片數
        states: the cards by scheduling state
            依排程狀態分的卡片數
        added_7: cards added in the last 7 days
            最近 7 天新增的卡片數
        added_30: cards added in the last 30 days
            最近 30 天新增的卡片數
    """

    handler: str | None
    title: str
    notes: Count
    cards: int
    states: TypeStates
    added_7: int
    added_30: int


class DeckRow(BaseModel):
    """One top-level deck (sub-decks included).

    一個頂層牌組（含子牌組）。

    Attributes:
        name: the deck name
            牌組名稱
        cards: the number of cards in the deck and its sub-decks
            牌組與子牌組的卡片數
        due: new, learning, and review cards left for today, after the daily limits
            今天還剩的新卡、學習中與複習卡，已套用每日上限
    """

    name: str
    cards: int
    due: int


class CardCounts(BaseModel):
    """How many notes and cards there are, and how they split up.

    筆記與卡片的數量，以及怎麼分布。

    Attributes:
        notes: the number of notes in the collection
            收藏中的筆記數
        cards: the number of cards in the collection
            收藏中的卡片數
        states: cards by scheduling state
            依排程狀態分的卡片數
        added_7: cards added in the last 7 days (Anki's days)
            最近 7 天（Anki 的日子）新增的卡片
        added_30: cards added in the last 30 days
            最近 30 天新增的卡片
        by_type: the counts per card type, in handler registration order, with note types no handler owns last
            每種卡片類型的數量，依 handler 註冊順序，不屬於任何 handler 的排最後
        by_deck: cards per top-level deck, in Anki's name order
            每個頂層牌組的卡片數，依 Anki 的名稱順序
    """

    notes: int
    cards: int
    states: CardStates
    added_7: Count
    added_30: Count
    by_type: list[TypeRow]
    by_deck: list[DeckRow]


class ReviewDay(BaseModel):
    """The number of reviews on one day.

    某一天的複習次數。

    Attributes:
        date: the day, serialized as ``YYYY-MM-DD``
            日期，序列化成 ``YYYY-MM-DD``
        count: the number of reviews
            複習次數
    """

    date: dt.date
    count: int


class ReviewTrend(BaseModel):
    """Reviews per day over the last days, ending today.

    最近幾天每天的複習次數，最後一天是今天。

    Attributes:
        days: one entry per day, oldest first, today last; days without reviews have ``0``
            每天一筆，舊的在前、今天在最後；沒有複習的日子為 ``0``
        total: the sum over ``days``
            ``days`` 的合計
        average: ``total`` divided by the number of days, rounded to one decimal
            ``total`` 除以天數，四捨五入到小數一位
        streak: consecutive days with reviews, ending today (or yesterday while today has none yet)
            連續有複習的天數，算到今天（今天還沒複習時算到昨天）
    """

    days: list[ReviewDay]
    total: int
    average: float
    streak: int


AnkiProbeKind = Literal["ok", "unreachable", "timeout", "error"]


class AnkiStatus(BaseModel):
    """Whether AnkiConnect answers.

    AnkiConnect 有沒有回應。

    ``reachable`` and ``kind`` must agree: ``reachable`` exactly when ``kind`` is ``ok``.

    ``reachable`` 與 ``kind`` 必須一致：``kind`` 是 ``ok`` 時 ``reachable`` 才為真。

    Attributes:
        reachable: whether the ``version`` action succeeded
            ``version`` 動作是否成功
        kind: ``ok``; ``unreachable`` (no connection, or a transport or HTTP error such as a proxy's 502);
            ``timeout`` (connected but no answer in time: Anki is busy or stuck on a dialog); ``error`` (it
            answered with something unexpected)
            ``ok``；``unreachable``（連線建立不起來，或傳輸、HTTP 錯誤，例如代理回 502）；``timeout``（連上了但
            沒有在時間內回應：Anki 忙碌中或卡在對話框）；``error``（有回應但內容不對）
        version: the AnkiConnect API version
            AnkiConnect API 版本
        latency_ms: the round trip of that call in milliseconds
            這次呼叫的往返時間（毫秒）
        error: why it could not be reached
            連不上的原因
    """

    reachable: bool
    kind: AnkiProbeKind
    version: int | None = None
    latency_ms: int | None = None
    error: str | None = None

    @model_validator(mode="after")
    def _reachable_matches_kind(self) -> "AnkiStatus":
        if self.reachable != (self.kind == "ok"):
            raise ValueError(f"AnkiStatus 的 reachable={self.reachable} 與 kind={self.kind} 不一致")
        return self


class SyncStatus(BaseModel):
    """The most recent AnkiWeb sync attempt since the backend started.

    後端啟動以來最近一次 AnkiWeb 同步。

    ``ok`` and ``kind`` must agree: ``ok`` exactly when ``kind`` is ``ok``.

    ``ok`` 與 ``kind`` 必須一致：``kind`` 是 ``ok`` 時 ``ok`` 才為真。

    Attributes:
        at: when it finished, ISO 8601 in ``APP_TIMEZONE``
            結束時間，ISO 8601，``APP_TIMEZONE`` 時區
        ok: whether it succeeded
            是否成功
        kind: why it failed (``full_sync``, ``not_logged_in``, ``unreachable``, ``timeout``, ``failed``); ``ok``
            when it succeeded; see ``app.infrastructure.anki.client.SyncRecord``
            失敗的原因（``full_sync``、``not_logged_in``、``unreachable``、``timeout``、``failed``）；成功時為
            ``ok``；見 ``app.infrastructure.anki.client.SyncRecord``
        error: the error message when it failed
            失敗時的錯誤訊息
    """

    at: str
    ok: bool
    kind: SyncKind
    error: str | None = None

    @model_validator(mode="after")
    def _ok_matches_kind(self) -> "SyncStatus":
        if self.ok != (self.kind == "ok"):
            raise ValueError(f"SyncStatus 的 ok={self.ok} 與 kind={self.kind} 不一致")
        return self


class DatabaseStatus(BaseModel):
    """Whether the corpus database (MySQL) answers.

    語料資料庫（MySQL）有沒有回應。

    Attributes:
        reachable: whether ``SELECT 1`` succeeded
            ``SELECT 1`` 是否成功
        error: why it could not be reached
            連不上的原因
    """

    reachable: bool
    error: str | None = None


class CallStatus(BaseModel):
    """Whether one kind of model call (text LLM or speech evaluation) works, from real calls.

    某一種模型呼叫（文字 LLM 或語音評分）能不能用，依真實呼叫的結果。

    No test request is sent; the times come from the in-memory records of real calls since the backend
    started (``app.infrastructure.call_record``). The record covers every route key and model of this kind
    (a rarely used route failing also counts, until any call succeeds again), while ``problem`` only checks
    the global setting.

    不另外發測試請求；時間來自後端啟動以來真實呼叫的記憶體紀錄（``app.infrastructure.call_record``）。
    紀錄涵蓋這一種呼叫的所有用途鍵與模型（冷門用途鍵失敗也算，直到任何一次呼叫又成功），``problem``
    則只檢查全域設定。

    Attributes:
        last_success_at: the latest successful call, ISO 8601 in ``APP_TIMEZONE``; ``None`` if none yet
            最近一次成功的時間，ISO 8601，``APP_TIMEZONE`` 時區；還沒有時為 ``None``
        last_failure_at: the latest failed call; ``None`` if none yet
            最近一次失敗的時間；還沒有時為 ``None``
        last_error: the first line of the latest failure's error
            最近一次失敗的錯誤訊息第一行
        last_failure_source: what failed, for example the client's model label; shown only on hover
            失敗的對象，例如客戶端的模型標籤；只在滑過時顯示
        failing: whether the latest call failed (a failure later than the latest success)
            最近一次呼叫是否失敗（失敗晚於最近一次成功）
        problem: why the global setting cannot be used right now (a package missing, ``.env`` misconfigured);
            ``None`` when no problem was detected
            全域設定目前不能用的原因（套件沒裝、``.env`` 設定錯誤）；沒偵測到問題時為 ``None``
    """

    last_success_at: str | None = None
    last_failure_at: str | None = None
    last_error: str | None = None
    last_failure_source: str | None = None
    failing: bool = False
    problem: str | None = None


class SystemStatus(BaseModel):
    """The state of the backend and the services it depends on.

    後端與它依賴的服務的狀態。

    Attributes:
        git_sha: the commit the running image was built from; ``unknown`` for local runs
            執行中映像對應的 commit；本機執行時為 ``unknown``
        anki: whether AnkiConnect answers
            AnkiConnect 有沒有回應
        last_sync: the most recent AnkiWeb sync; ``None`` if none since the backend started
            最近一次 AnkiWeb 同步；後端啟動後還沒同步過時為 ``None``
        database: whether the corpus database answers
            語料資料庫有沒有回應
        text_llm: whether the text LLMs work
            文字 LLM 能不能用
        speech_eval: whether speech evaluation works
            語音評分能不能用
        llm_settings_error: why the model settings could not be read for the ``problem`` checks; ``None``
            normally
            讀不到模型設定（無法做 ``problem`` 檢查）的原因；正常為 ``None``
    """

    git_sha: str
    anki: AnkiStatus
    last_sync: SyncStatus | None
    database: DatabaseStatus
    text_llm: CallStatus
    speech_eval: CallStatus
    llm_settings_error: str | None = None


class PendingDraft(BaseModel):
    """The site-wide card-creation draft.

    全站共用的建卡草稿。

    Attributes:
        handler: the handler name
            handler 名稱
        title: the handler's display name
            handler 的顯示名稱
        status: the draft status
            草稿狀態
    """

    handler: str
    title: str
    status: DraftStatus


class PendingItems(BaseModel):
    """Things that are waiting for the user.

    等著使用者處理的事。

    Attributes:
        draft: the current card-creation draft; ``None`` when there is none or it could not be read
            目前的建卡草稿；沒有或讀不到時為 ``None``
        draft_error: why the draft could not be read; ``None`` normally
            草稿讀不到的原因；正常為 ``None``
        leeches: cards tagged ``leech``, a section of its own because it needs Anki
            標了 ``leech`` 的卡；要讀 Anki，所以自己是一個區塊
    """

    draft: PendingDraft | None
    draft_error: str | None = None
    leeches: Section[Count]


class DashboardResponse(BaseModel):
    """The whole dashboard.

    整個儀表板。

    Attributes:
        generated_at: when this response was computed (it may come from the cache), ISO 8601 in
            ``APP_TIMEZONE``
            這份回應算出的時間（可能來自快取），ISO 8601，``APP_TIMEZONE`` 時區
        today: what is due and done today
            今天到期與已做的數量
        counts: note and card counts
            筆記與卡片數量
        reviews: reviews per day over the last 30 days
            最近 30 天每天的複習次數
        system: the state of the backend and its services; always readable
            後端與服務的狀態；一定讀得到
        pending: things waiting for the user
            等著使用者處理的事
    """

    generated_at: str
    today: Section[TodayStats]
    counts: Section[CardCounts]
    reviews: Section[ReviewTrend]
    system: SystemStatus = Field(description="一定讀得到：連不上的服務寫在各自的欄位裡")
    pending: PendingItems

    def cacheable(self) -> bool:
        """Return whether nothing in this response failed, so it may be cached.

        回傳這份回應是否沒有任何失敗、可以快取。

        Every section that can fail is listed here, next to the fields themselves, so a new section is not
        forgotten. The in-memory parts (the draft, the last sync, the model call records) do not count: they are
        read again for every request.

        所有可能失敗的部分都列在這裡、緊鄰欄位定義，新增區塊時比較不會漏掉。記憶體裡的部分（草稿、最後一次
        同步、模型呼叫紀錄）不算：每次請求都會重新讀。

        Returns:
            ``True`` if every Anki section, the leech count, AnkiConnect, the database, and the model settings
            were read
            Anki 區塊、頑固卡、AnkiConnect、資料庫與模型設定都讀到時為 ``True``
        """
        return (
            self.today.ok
            and self.counts.ok
            and self.reviews.ok
            and self.pending.leeches.ok
            and self.system.anki.reachable
            and self.system.database.reachable
            and self.system.llm_settings_error is None
        )
