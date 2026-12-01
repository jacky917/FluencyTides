"""Capability routing: obtaining tools by route key.

能力路由：依用途鍵取得工具（能力路由計畫 capability_routing_FEAT_2026-10-19.md；前身為模型路由計畫
llm_model_routing_FEAT_2026-10-15.md D1 / D2 / D4）。

See the capability-routing plan capability_routing_FEAT_2026-10-19.md; its predecessor is the model-routing plan
llm_model_routing_FEAT_2026-10-15.md D1 / D2 / D4.

A module that uses tools declares, at module level, its route key and the capabilities it uses, then obtains the
client through it at call time (see the example in the Chinese section below).

The naming rules for route keys are in §4 of the plan (alphanumerics and ``. _ -``, length ≤ 64, at most two
levels ``<flow>.<branch>``); the dot is only part of the name and no longer means a parent layer. A key is
registered when declared, so :func:`list_route_keys` is the admin UI's list of valid keys. Settings are stored in
``cfg_capability_routes``, each row being one route key's choice for one capability; capabilities and allowlists
are in :mod:`app.infrastructure.llm.capabilities`.

There are two globals (plan docs/wip/recording_eval_settings_FEAT_2026-11-26.md D1–D3): the text global ``*``
and the voice global ``*voice``. ``audio_eval``, ``audio_llm``, and ``stt`` belong to the voice global; ``llm``
belongs to the text global, except on a route declared as a voice use (recording evaluation), whose ``llm`` is the
model that scores transcripts and belongs to the voice global. Each capability resolves **independently** in
three layers::

    the route key itself (DB) → its global (DB) → .env

When a global's switch is on (:data:`SWITCH_CAPABILITY`), every route on that side skips its own layer and uses
the global as a whole; a capability the global does not set falls to ``.env``. Stored values are kept either way.

Every DB layer must be within the allowlist, otherwise it is skipped with a WARNING; the .env layer always
applies. For ``llm``, the .env layer builds the client with ``create_llm_client()`` without any argument, exactly
the same call as before routing was introduced. The .env defaults of the other capabilities are in
:func:`~app.infrastructure.llm.capabilities.env_default`.

A route key may give a capability its own ``.env`` default at declaration (``env_defaults``). The ``llm`` of the
voice side defaults to the audio endpoint plus ``STT_LLM_MODEL_NAME`` (``audio_text_default``), not the
``LLM_PROVIDER`` used for card creation.

The settings rows are cached in-process after being read; once the writer calls :func:`invalidate_cache`, the
next call takes effect (the backend runs only one worker, so cross-process sync is not handled); clients are still
built on every call. When the database is failing, resolution falls back to ``.env``: the start of the outage
logs a WARNING (with traceback), recovery logs INFO, every call retries in between, and the result is marked
``db_unavailable``. "Database failure" means errors the DB reports (``DBAPIError``: connection, missing table,
missing column, including a model changed without running the migration), connection-pool timeouts, and network
errors; programming problems such as ORM configuration errors, import errors, and attribute errors are not
intercepted and propagate as usual.

會用到工具的模組在模組層宣告用途鍵與它用到的能力，呼叫時以它取客戶端::

    CHILD_CARD = route("jp_verb_pair", "自他動詞子卡生成", capabilities={"llm"})
    ...
    llm = await CHILD_CARD.client()

用途鍵的命名規範見計畫書 §4（英數字與 ``. _ -``，長度 ≤ 64，最多兩層 ``<流程>.<分支>``）；
「.」只是名稱的一部分，不再代表上一層。宣告時即登記，``list_route_keys`` 就是管理介面的合法鍵清單。
設定存在 ``cfg_capability_routes``，每列是一個用途鍵在一種能力上的選擇；能力與白名單見
``app.infrastructure.llm.capabilities``。

全域有兩個（計畫書 docs/wip/recording_eval_settings_FEAT_2026-11-26.md D1–D3）：文字全域 ``*`` 與
語音全域 ``*voice``。``audio_eval``、``audio_llm``、``stt`` 歸語音全域；``llm`` 歸文字全域，但宣告為
語音用途的用途鍵（錄音評分）例外：它的 ``llm`` 是看逐字稿評分的模型，歸語音全域。每個能力**各自**
依三層解析::

    用途鍵本身（DB）→ 它的全域（DB）→ .env

全域的開關（``SWITCH_CAPABILITY``）打開時，那一邊的用途都跳過自己那一層、整組用全域；全域沒設到的
能力用 ``.env``。不論開關，存著的設定都保留。

DB 的各層必須在白名單內，否則跳過並記 WARNING；.env 那一層一律生效。``llm`` 的 .env 那一層
以不帶任何參數的 ``create_llm_client()`` 建立客戶端——與導入路由前的呼叫完全相同。其他能力的
.env 預設見 ``capabilities.env_default``。

用途鍵可在宣告時為某個能力另給 ``.env`` 預設（``env_defaults``）。語音那一邊的 ``llm`` 預設為
audio 端點加上 ``STT_LLM_MODEL_NAME``（``audio_text_default``），不跟著建卡用的 ``LLM_PROVIDER``。

設定列讀出後放在程序內快取，寫入方呼叫 ``invalidate_cache`` 後下一次呼叫即
生效（後端只跑一個 worker，不處理跨程序同步）；客戶端仍每次呼叫才建立。資料庫
異常時退回 ``.env``：故障開始記 WARNING（附 traceback）、恢復時記 INFO，期間每次
呼叫都重試，解析結果標上 ``db_unavailable``。「資料庫異常」指 DB 回報的錯誤
（``DBAPIError``：連線、缺表、缺欄位——包括模型改了卻沒跑 migration）、連線池
逾時與網路錯誤；ORM 設定錯誤、import 錯誤、屬性錯誤等程式問題不攔截，照常往上拋。
"""

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.core.config import settings
from app.core.exceptions import FailureKind, LLMServiceError
from app.infrastructure.llm import factory
from app.infrastructure.llm.base import OMIT_EFFORT, BaseLLMClient
from app.infrastructure.llm.capabilities import (
    CAPABILITIES,
    CAPABILITY_AUDIO_EVAL,
    CAPABILITY_AUDIO_LLM,
    CAPABILITY_LLM,
    CAPABILITY_STT,
    STRATEGIES,
    RouteChoice,
    audio_text_default,
    env_default,
)
from app.infrastructure.llm.capabilities import check_choice as check_capability_choice
from app.infrastructure.llm.endpoints import env_endpoint_id

logger = logging.getLogger(__name__)

__all__ = [
    "CAPABILITIES",
    "CAPABILITY_LLM",
    "DATABASE_ERRORS",
    "GLOBAL_ROUTE_KEY",
    "GLOBAL_ROUTE_KEYS",
    "SWITCH_CAPABILITY",
    "VOICE_GLOBAL_ROUTE_KEY",
    "RejectedLayer",
    "ResolvedRoute",
    "Route",
    "RouteChoice",
    "RouteSource",
    "Snapshot",
    "route",
]

# Route keys of the two globals: text (``*``) and voice (``*voice``).
# 兩個全域的用途鍵：文字（``*``）與語音（``*voice``）。
GLOBAL_ROUTE_KEY = "*"
VOICE_GLOBAL_ROUTE_KEY = "*voice"
GLOBAL_ROUTE_KEYS: tuple[str, ...] = (GLOBAL_ROUTE_KEY, VOICE_GLOBAL_ROUTE_KEY)

# Capabilities that always belong to the voice global; ``llm`` does only on voice routes.
# 一律歸語音全域的能力；``llm`` 只有在語音用途上才歸語音全域。
VOICE_CAPABILITIES: frozenset[str] = frozenset({CAPABILITY_AUDIO_EVAL, CAPABILITY_AUDIO_LLM, CAPABILITY_STT})

# The pseudo-capability of a global's "global switch" row: ``provider`` is ``on`` while the switch is on; turning
# it off deletes the row. It is stored in the same table so no schema change is needed, and it is never resolved
# as a capability.
# 全域「全局生效」開關那一列的假能力：開著時 ``provider`` 為 ``on``；關掉就刪掉那一列。存在同一張表，
# 不用改資料表；它不會被當成能力解析。
SWITCH_CAPABILITY = "global_switch"
SWITCH_ON = "on"

# 用途鍵規則；長度與 cfg_capability_routes.route_key 欄位一致。最多兩層（<流程>.<分支>）
ROUTE_KEY_MAX_LENGTH = 64
_ROUTE_KEY_PATTERN = re.compile(r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)?$")

# 生效的層：route＝查詢的鍵本身、global＝它的全域（文字 * 或語音 *voice）、env＝.env
RouteSource = Literal["route", "global", "env"]

# 能力 → 用途鍵 → 選擇
Snapshot = dict[str, dict[str, RouteChoice]]

# 用途鍵為某個能力另給的 .env 預設（呼叫時才讀設定；回 None＝沿用該能力的一般預設）
EnvDefault = Callable[[], RouteChoice | None]

# 視為「資料庫異常」的例外（DB 回報的錯誤、連線池逾時、網路錯誤）；其餘是程式錯誤
DATABASE_ERRORS: tuple[type[BaseException], ...] = (DBAPIError, PoolTimeoutError, OSError)

# 同一則「設定已不在白名單」只記一次；快取失效時重置
_reported: set[str] = set()

# 資料庫目前是否處於讀取失敗狀態（只在狀態轉換時記 log，與 _reported 分開）
_db_failing = False


@dataclass(frozen=True)
class RejectedLayer:
    """A skipped layer and the reason.

    被跳過的一層與原因。

    Attributes:
        route_key: the layer's key (a route key or ``*``)
            該層的鍵（用途鍵或 ``*``）
        reason: why it is invalid
            不合格的原因
    """

    route_key: str
    reason: str


@dataclass(frozen=True)
class ResolvedRoute:
    """The setting that actually takes effect for one route key on one capability.

    一個用途鍵在一種能力上實際生效的設定。

    Attributes:
        route_key: the queried route key
            查詢的用途鍵
        source: the layer that took effect: ``route`` (the key itself) / ``global`` (its global, see
            ``global_key``) / ``env``
            生效的層：``route``（用途鍵本身）/ ``global``（它的全域，見 ``global_key``）/ ``env``
        choice: the DB choice that took effect; ``None`` on the ``env`` layer
            生效的 DB 選擇；``env`` 層為 None
        rejected: the skipped layers and reasons (no longer in the allowlist), in the order tried
            被跳過的層與原因（已不在白名單），依嘗試順序
        db_unavailable: the DB read failed and the DB layers took no part in resolution (as distinct from "the DB
            has no settings")
            DB 讀取失敗、DB 的各層沒有參與解析（與「DB 沒有任何設定」區分）
        capability: the resolved capability
            解析的能力
        env_choice: the ``env`` layer's default choice; ``None`` when ``llm`` has no separate default (the client
            reads ``LLM_*``)
            ``env`` 層的預設選擇；``llm`` 沒有另給預設時為 None（客戶端讀 ``LLM_*``）
        global_key: the global this capability of this key falls back to (``*`` or ``*voice``)
            這個鍵的這個能力所屬的全域（``*`` 或 ``*voice``）
        forced: the global's switch is on, so the key's own layer was skipped (always ``False`` for a global key)
            全域的開關開著，用途鍵自己那一層被跳過（全域鍵本身一律為 ``False``）
    """

    route_key: str
    source: RouteSource
    choice: RouteChoice | None
    rejected: tuple[RejectedLayer, ...] = field(default=())
    db_unavailable: bool = False
    capability: str = CAPABILITY_LLM
    env_choice: RouteChoice | None = None
    global_key: str = GLOBAL_ROUTE_KEY
    forced: bool = False

    def __post_init__(self) -> None:
        """Check the layer, the choice, the global, and the switch flag fit together.

        檢查生效的層、選擇、所屬全域與開關旗標彼此一致。

        Only the ``env`` layer lacks a DB choice and DB layers carry no ``env_choice``; ``global_key`` is one of the
        two globals; ``forced`` means the key's own layer was skipped, so it never goes with ``source="route"`` or
        with a global key itself.

        只有 ``env`` 層沒有 DB 選擇，DB 層不帶 ``env_choice``；``global_key`` 是兩個全域之一；``forced`` 表示
        用途鍵自己那一層被跳過，所以不會和 ``source="route"`` 或全域鍵本身同時出現。

        Raises:
            ValueError: if any rule is broken
                若違反任一規則
        """
        if (self.source == "env") != (self.choice is None):
            raise ValueError("只有 env 層沒有 DB 選擇")
        if self.choice is not None and self.env_choice is not None:
            raise ValueError("DB 層不帶 env_choice")
        if self.global_key not in GLOBAL_ROUTE_KEYS:
            raise ValueError(f"global_key {self.global_key!r} 不是全域鍵")
        if self.forced and (self.source == "route" or self.route_key in GLOBAL_ROUTE_KEYS):
            raise ValueError("forced 表示用途鍵自己那一層被跳過：不會由它生效，全域鍵本身也不會被強制")

    @property
    def effective_choice(self) -> RouteChoice | None:
        """The effective choice (a DB layer's, or the ``env`` layer's default); ``None`` for the plain ``llm`` default.

        生效的選擇（DB 層或 ``env`` 層的預設）；``llm`` 的一般 ``.env`` 預設為 None。
        """
        return self.choice if self.choice is not None else self.env_choice

    @property
    def endpoint(self) -> str:
        """The effective provider (an endpoint ID, ``whisper``, or a strategy).

        生效的 provider（端點 ID、``whisper`` 或策略）；``llm`` 的 ``env`` 層為 ``LLM_PROVIDER``。

        For the plain ``llm`` ``env`` layer it is the normalized ``LLM_PROVIDER``.

        ``llm`` 的一般 ``env`` 層為正規化後的 ``LLM_PROVIDER``。
        """
        choice = self.effective_choice
        return choice.endpoint if choice is not None else env_endpoint_id()

    @property
    def provider(self) -> str:
        """Same as :attr:`endpoint`.

        同 ``endpoint``。
        """
        return self.endpoint

    @property
    def model(self) -> str:
        """The effective model name; ``LLM_MODEL_NAME`` for the plain ``llm`` ``env`` layer.

        生效的模型名；``llm`` 的 ``env`` 層為 ``LLM_MODEL_NAME``。
        """
        choice = self.effective_choice
        if choice is not None:
            return choice.model
        return (settings.LLM_MODEL_NAME or "").strip()

    @property
    def effort(self) -> str | None:
        """The effort chosen on a DB layer.

        DB 層選定的 effort。

        ``None`` on the ``env`` layer means "the client keeps the ``.env`` default", not "no effort" (CLI types
        still carry ``LLM_*_EFFORT``). This holds even when the ``env`` layer uses a route key's declared default.

        ``env`` 層為 None——意思是「客戶端沿用 ``.env`` 預設」，
        不是「不使用 effort」（CLI 類仍會帶 ``LLM_*_EFFORT``）。``env`` 層使用用途鍵宣告的預設時也是如此。
        """
        return self.choice.effort if self.choice is not None else None


@dataclass(frozen=True)
class Route:
    """A declared route key and the capabilities it uses; :meth:`client` obtains the LLM client for the use.

    已宣告的用途鍵與它用到的能力；以 ``client`` 取得該用途的 LLM 客戶端。

    Create it through :func:`route` so the key is registered; the format is also checked here, so a direct
    construction cannot hold an invalid key.

    透過 ``route`` 建立才會登記；格式在這裡也會檢查，直接建構也不可能持有不合規的鍵。

    Attributes:
        key: the route key
            用途鍵
        description: the human-readable description (shown in the admin UI)
            給人看的說明（管理介面顯示）
        capabilities: the capabilities this use needs; settings accept only these capabilities
            這個用途會用到的能力；設定只接受這些能力
        strategies: the recording-evaluation strategies allowed when ``audio_eval`` is declared; ``None`` means all
            宣告 ``audio_eval`` 時允許的評分策略；None 為全部
        env_defaults: capability → the ``.env``-layer default of this key
            能力 → 這個鍵在 ``.env`` 那一層的預設
        voice: whether this is a voice use (recording evaluation): its ``llm`` belongs to the voice global and
            defaults to ``audio_text_default``
            是否為語音用途（錄音評分）：它的 ``llm`` 歸語音全域，預設為 ``audio_text_default``
    """

    key: str
    description: str
    capabilities: frozenset[str] = frozenset({CAPABILITY_LLM})
    strategies: frozenset[str] | None = None
    env_defaults: Mapping[str, EnvDefault] | None = field(default=None, compare=False)
    voice: bool = False

    def __post_init__(self) -> None:
        """Validate the key, the capabilities, the strategy narrowing, and ``env_defaults``.

        檢查用途鍵、能力、策略限縮與 ``env_defaults``。

        ``capabilities`` and ``strategies`` are converted to frozensets.

        ``capabilities`` 與 ``strategies`` 會轉成 frozenset。

        Raises:
            ValueError: if the key is invalid or a global key, the capabilities are empty or unknown, a voice
                capability is declared without ``voice=True``, the strategy narrowing lacks ``audio_eval`` or is not a
                non-empty subset of the strategies, or ``env_defaults`` names an undeclared capability
                若鍵不合規或為全域鍵、能力為空或未知、宣告了語音能力卻沒標 ``voice=True``、策略限縮未宣告
                ``audio_eval`` 或不是策略的非空子集，或 ``env_defaults`` 含未宣告的能力
        """
        if (
            self.key in GLOBAL_ROUTE_KEYS
            or len(self.key) > ROUTE_KEY_MAX_LENGTH
            or not _ROUTE_KEY_PATTERN.fullmatch(self.key)
        ):
            raise ValueError(
                f"用途鍵 {self.key!r} 不合規：只能用英數字與 . _ -、長度 1–{ROUTE_KEY_MAX_LENGTH}、"
                "最多兩層（<流程>.<分支>），且 * 與 *voice 保留給全域。"
            )
        object.__setattr__(self, "capabilities", frozenset(self.capabilities))
        unknown = self.capabilities - CAPABILITIES
        if not self.capabilities or unknown:
            raise ValueError(
                f"用途鍵 {self.key!r} 的能力不合規：{sorted(unknown) or '（空）'}；可用：{sorted(CAPABILITIES)}。"
            )
        # 用到語音能力的用途一定是語音用途：漏標時它的 llm 會改走文字全域（建卡用的模型），語音全域的開關也蓋不到
        if self.capabilities & VOICE_CAPABILITIES and not self.voice:
            raise ValueError(
                f"用途鍵 {self.key!r} 宣告了語音能力 {sorted(self.capabilities & VOICE_CAPABILITIES)}，要加 voice=True。"
            )
        if self.strategies is not None:
            strategies = frozenset(self.strategies)
            object.__setattr__(self, "strategies", strategies)
            if CAPABILITY_AUDIO_EVAL not in self.capabilities or not strategies or not strategies <= set(STRATEGIES):
                raise ValueError(
                    f"用途鍵 {self.key!r} 的策略限縮不合規：需宣告 audio_eval，且為 {list(STRATEGIES)} 的非空子集。"
                )
        if self.env_defaults is not None and not set(self.env_defaults) <= self.capabilities:
            raise ValueError(f"用途鍵 {self.key!r} 的 env_defaults 含未宣告的能力。")

    async def resolve(self, capability: str = CAPABILITY_LLM) -> ResolvedRoute:
        """Return the setting currently in effect for one capability of this use.

        回傳此用途某個能力目前生效的設定。

        Args:
            capability: the capability
                能力

        Returns:
            the effective setting and its source
            生效的設定與來源
        """
        return await resolve(self.key, capability)

    async def client(self) -> BaseLLMClient:
        """Build the LLM client from the setting currently in effect.

        依目前生效的設定建立 LLM 客戶端。

        Returns:
            the LLM client for this use
            此用途的 LLM 客戶端

        Raises:
            LLMServiceError: if client initialization fails (see :func:`client_for`)
                客戶端初始化失敗時（見 ``client_for``）
            ValueError: if this use does not declare the ``llm`` capability (a programming error)
                這個用途沒有宣告 ``llm`` 能力（程式錯誤）
        """
        if CAPABILITY_LLM not in self.capabilities:
            raise ValueError(f"用途鍵 {self.key!r} 沒有宣告 llm 能力，不能取 LLM 客戶端。")
        return await client_for(self.key)


_DECLARED: dict[str, Route] = {}


def route(
    key: str,
    description: str,
    capabilities: set[str] | frozenset[str],
    *,
    strategies: set[str] | frozenset[str] | None = None,
    env_defaults: Mapping[str, EnvDefault] | None = None,
    voice: bool = False,
) -> Route:
    """Declare and register a route key and the capabilities it uses.

    宣告並登記一個用途鍵與它用到的能力。

    Call it at module level: the key is registered at import time, and an invalid format or a duplicate
    declaration raises on the spot (a misspelled but well-formed key only registers one more new key, whose DB
    settings never take effect; the admin UI lists it). Re-importing the same module (for example
    ``importlib.reload``) also raises because of the duplicate declaration.

    在模組層呼叫：import 時即登記，格式不合規或重複宣告當場拋錯（拼錯但格式合規的鍵
    只會多登記一個新鍵，對應的 DB 設定不會生效——管理介面會列出它）。重新 import
    同一模組（如 ``importlib.reload``）也會因重複宣告拋錯。

    Args:
        key: the route key (alphanumerics and ``. _ -``, length ≤ 64, at most two levels, not a global key)
            用途鍵（英數字與 ``. _ -``，長度 ≤ 64，最多兩層，不可為全域鍵）
        description: the human-readable description
            給人看的說明
        capabilities: the capabilities used (a non-empty subset of :data:`CAPABILITIES`)
            用到的能力（``CAPABILITIES`` 的非空子集）
        strategies: the recording-evaluation strategies allowed when ``audio_eval`` is declared (``None`` means all)
            宣告 ``audio_eval`` 時允許的評分策略（None 為全部）
        env_defaults: capability → the ``.env``-layer default
            能力 → ``.env`` 那一層的預設
        voice: whether this is a voice use (recording evaluation), whose ``llm`` belongs to the voice global
            是否為語音用途（錄音評分），它的 ``llm`` 歸語音全域

    Returns:
        the route object
        用途鍵物件

    Raises:
        ValueError: if the key or capabilities are invalid, or the key is already declared
            鍵或能力不合規，或鍵已被宣告
    """
    declared = Route(
        key,
        description,
        frozenset(capabilities),
        frozenset(strategies) if strategies is not None else None,
        dict(env_defaults) if env_defaults is not None else None,
        voice,
    )
    if key in _DECLARED:
        raise ValueError(f"用途鍵 {key!r} 重複宣告。")
    _DECLARED[key] = declared
    return declared


def list_route_keys() -> list[Route]:
    """Return every declared route key, sorted by key.

    回傳所有已宣告的用途鍵，依鍵排序。

    Returns:
        the declared routes
        已宣告的用途鍵
    """
    return [_DECLARED[key] for key in sorted(_DECLARED)]


def get_route(key: str) -> Route | None:
    """Return the declared route key.

    回傳已宣告的用途鍵。

    Args:
        key: the route key
            用途鍵

    Returns:
        the route; ``None`` when it is not declared
        用途鍵；未宣告時為 None
    """
    return _DECLARED.get(key)


def global_capabilities(global_key: str) -> frozenset[str]:
    """Return the capabilities a global key can be set for.

    回傳全域鍵可設定的能力。

    The text global sets only ``llm``; the voice global sets every voice capability plus the ``llm`` that scores
    transcripts.

    文字全域只設 ``llm``；語音全域設所有語音能力，加上看逐字稿評分的 ``llm``。

    Args:
        global_key: ``*`` or ``*voice``
            ``*`` 或 ``*voice``

    Returns:
        the capabilities
        可設定的能力

    Raises:
        ValueError: if ``global_key`` is not a global key
            若 ``global_key`` 不是全域鍵
    """
    if global_key == GLOBAL_ROUTE_KEY:
        return frozenset({CAPABILITY_LLM})
    if global_key == VOICE_GLOBAL_ROUTE_KEY:
        return VOICE_CAPABILITIES | {CAPABILITY_LLM}
    raise ValueError(f"{global_key!r} 不是全域鍵")


def global_key_for(route_key: str, capability: str) -> str:
    """Return the global a capability of a route key falls back to.

    回傳用途鍵的某個能力所屬的全域。

    Voice capabilities, and ``llm`` of a route declared as a voice use, belong to the voice global; everything else
    belongs to the text global. A global key belongs to itself. An undeclared (orphan) key is treated as a text use.

    語音能力，以及宣告為語音用途的鍵的 ``llm``，歸語音全域；其他都歸文字全域。全域鍵屬於自己。
    未宣告（孤兒）的鍵當成文字用途。

    Args:
        route_key: the route key, or a global key
            用途鍵，或全域鍵
        capability: the capability
            能力

    Returns:
        ``*`` or ``*voice``
        ``*`` 或 ``*voice``
    """
    if route_key in GLOBAL_ROUTE_KEYS:
        return route_key
    declared = _DECLARED.get(route_key)
    if capability in VOICE_CAPABILITIES or (declared is not None and declared.voice):
        return VOICE_GLOBAL_ROUTE_KEY
    return GLOBAL_ROUTE_KEY


def switch_enabled(choices: Snapshot, global_key: str) -> bool:
    """Return whether a global's "global switch" is on in a settings snapshot.

    回傳設定快照中某個全域的「全局生效」開關是否開著。

    Args:
        choices: capability → route key → choice
            能力 → 用途鍵 → 選擇
        global_key: ``*`` or ``*voice``
            ``*`` 或 ``*voice``

    Returns:
        ``True`` if the switch row exists and is on; an unrecognised value counts as off, with a warning
        開關那一列存在而且是開著時為 ``True``；值無法辨識時視為關閉並記警告
    """
    row = choices.get(SWITCH_CAPABILITY, {}).get(global_key)
    if row is None:
        return False
    if row.endpoint != SWITCH_ON:
        # 只有程式寫的 on；其他值是手動改壞或格式改過，當成關掉但要看得到
        warn_once(f"全局生效開關 '{global_key}' 的值 {row.endpoint!r} 無法辨識，視為關閉。")
        return False
    return True


def route_layers(route_key: str, capability: str, choices: Snapshot) -> list[tuple[str, RouteSource]]:
    """Return the DB layers queried in order during resolution (excluding ``.env``).

    解析時依序查的 DB 層（不含 ``.env``）。

    A route key queries itself, then its global; while the global's switch is on, only the global. A global key
    queries only itself.

    用途鍵先查自己、再查它的全域；全域的開關開著時只查全域。全域鍵只查自己。

    Args:
        route_key: the route key, or a global key
            用途鍵，或全域鍵
        capability: the capability
            能力
        choices: the settings snapshot (read for the switch)
            設定快照（用來看開關）

    Returns:
        ``(key, source)`` pairs in query order
        依查詢順序排列的 ``(鍵, 來源)``
    """
    global_key = global_key_for(route_key, capability)
    if route_key == global_key or switch_enabled(choices, global_key):
        return [(global_key, "global")]
    return [(route_key, "route"), (global_key, "global")]


GLOBAL_TITLES: dict[str, str] = {GLOBAL_ROUTE_KEY: "全域（文字）", VOICE_GLOBAL_ROUTE_KEY: "全域（語音）"}


def source_label(resolved: ResolvedRoute) -> str:
    """Return a short human-readable name for the layer that took effect.

    回傳生效那一層的簡短名稱。

    For example ``用途``, ``全域（語音）``, ``全域（語音，全局生效）``, ``.env``, or ``.env（全局生效）`` (the
    switch is on but the global does not set this capability).

    例如 ``用途``、``全域（語音）``、``全域（語音，全局生效）``、``.env``，或 ``.env（全局生效）``（開關開著、
    但全域沒有設這個能力）。

    Args:
        resolved: the resolution result
            解析結果

    Returns:
        the name, in Chinese (shown to the user)
        名稱（給使用者看的中文）
    """
    if resolved.source == "route":
        return "用途"
    if resolved.source == "env":
        return ".env（全局生效）" if resolved.forced else ".env"
    title = GLOBAL_TITLES[resolved.global_key]
    return title.replace("）", "，全局生效）") if resolved.forced else title


def allowed_strategies(route_key: str) -> frozenset[str] | None:
    """Return the recording-evaluation strategies a route key allows.

    回傳用途鍵允許的評分策略。

    Only the key's own narrowing counts; a global key and an undeclared key allow every strategy.

    只看鍵本身的限縮；全域鍵與未宣告的鍵允許所有策略。

    Args:
        route_key: the route key
            用途鍵

    Returns:
        the allowed strategies; ``None`` (all) when the key does not narrow them
        允許的策略；鍵沒有限縮時為 None（全部）
    """
    declared = _DECLARED.get(route_key)
    return declared.strategies if declared is not None else None


def declared_default_for(route_key: str, capability: str) -> RouteChoice | None:
    """Return the ``.env``-layer default of a capability of a route key, when it differs from the general one.

    回傳用途鍵某個能力在 ``.env`` 那一層的預設（與一般預設不同時）。

    The key's own ``env_defaults`` come first. Otherwise ``llm`` on the voice side (a voice route or the voice
    global) defaults to ``audio_text_default``. A default function returning ``None`` (not applicable right now) is
    skipped.

    鍵本身的 ``env_defaults`` 優先；沒有時，語音那一邊（語音用途或語音全域）的 ``llm`` 預設為
    ``audio_text_default``。預設函式回 None（目前不適用）時跳過。

    Args:
        route_key: the route key, or a global key
            用途鍵，或全域鍵
        capability: the capability
            能力

    Returns:
        the default; ``None`` when there is no special default or it does not currently apply
        預設；沒有特別的預設、或目前不適用時為 None
    """
    declared = _DECLARED.get(route_key)
    default = (declared.env_defaults or {}).get(capability) if declared is not None else None
    if default is not None:
        choice = default()
        if choice is not None:
            return choice
    if capability == CAPABILITY_LLM and global_key_for(route_key, capability) == VOICE_GLOBAL_ROUTE_KEY:
        return audio_text_default()
    return None


# ----------------------------------------------------------------------
# DB 讀取與快取（DB access and cache）
# ----------------------------------------------------------------------

_choices_cache: Snapshot | None = None

# 快取世代：每次 invalidate_cache 遞增。讀取開始後世代變了（期間有寫入），讀到的就可能是
# 寫入前的舊快照，不能放進快取——否則舊值會一直留到下次寫入或重啟
_cache_generation = 0


def invalidate_cache() -> None:
    """Clear the settings cache; call after writing or deleting settings.

    清空設定快取；寫入或刪除設定後呼叫。

    Also increments the cache generation, so a read that started before the write and finished after it cannot write
    the old snapshot back into the cache. The once-only warning record is reset too.

    同時遞增快取世代，讓寫入前就開始、寫入後才讀完的讀取不會把舊快照寫回快取。只記一次的警告紀錄也一併重置。
    """
    global _choices_cache, _cache_generation
    _choices_cache = None
    _cache_generation += 1
    _reported.clear()


def cache_generation() -> int:
    """Return the current cache generation, which changes on every write or deletion of settings.

    回傳目前的快取世代：每次寫入或刪除設定都會變。

    Objects built from the settings, such as evaluators, use it to clear their own caches.

    評分器等依設定建立的物件據此清快取。

    Returns:
        the generation number
        世代編號
    """
    return _cache_generation


def copy_snapshot(snapshot: Snapshot) -> Snapshot:
    """Return a copy of a snapshot (both levels are copied).

    快照的複本（兩層都複製）。

    Args:
        snapshot: the snapshot to copy
            要複製的快照

    Returns:
        the copy
        複本
    """
    return {capability: dict(rows) for capability, rows in snapshot.items()}


def warn_once(message: str) -> None:
    """Log the same warning only once (reset when the cache is invalidated, so it reminds again after a change).

    同一則警告只記一次（快取失效時重置，設定改過後會再提醒）。

    Args:
        message: the warning message
            警告訊息
    """
    if message in _reported:
        return
    _reported.add(message)
    logger.warning(message)


async def _fetch_choices() -> Snapshot:
    """Read every setting from ``cfg_capability_routes`` (capability → route key → choice).

    從 ``cfg_capability_routes`` 讀出全部設定（能力 → 用途鍵 → 選擇）。

    The ``model`` column may be empty (strategy capabilities) and is read as an empty string; for capabilities that
    need a model, an empty one is skipped by the allowlist check.

    The database modules are imported lazily: the engine is created only when first needed, and the LLM layer
    itself does not depend on the DB. Without a corpus connection this raises ``ConnectionError`` (an
    ``OSError``), so the caller falls back to ``.env`` as for any other database failure.

    ``model`` 欄位可為空（策略類能力），讀成空字串；需要模型的能力若是空的，比對白名單時會被
    跳過。

    延遲 import 資料庫模組：只在第一次需要時才建立引擎，LLM 層本身不依賴 DB。沒有語料庫連線時拋
    ``ConnectionError``（屬於 ``OSError``），呼叫端和其他資料庫故障一樣退回 ``.env``。
    """
    from sqlalchemy import select

    from app.infrastructure.database.corpus_database import require_corpus_session_factory
    from app.infrastructure.database.models import CapabilityRouteSetting

    async with require_corpus_session_factory()() as session:
        result = await session.execute(select(CapabilityRouteSetting))
        rows = result.scalars().all()
    snapshot: Snapshot = {}
    for row in rows:
        snapshot.setdefault(row.capability, {})[row.route_key] = RouteChoice(row.provider, row.model or "", row.effort)
    return snapshot


async def _fetch_and_cache() -> Snapshot:
    """Read the DB; on success end the failure state and cache the result (not if a write happened meanwhile).

    讀 DB，成功時結束故障狀態並放進快取（讀取期間有寫入則不放）。

    Raises:
        DBAPIError: if the DB cannot be read (see :data:`DATABASE_ERRORS`); the cache and failure state are left
            unchanged
            讀不到 DB 時（見 ``DATABASE_ERRORS``），快取與故障狀態都不動
        OSError: likewise, on a network error
            同上，網路錯誤時
        sqlalchemy.exc.TimeoutError: likewise, on a connection-pool timeout
            同上，連線池逾時
    """
    global _choices_cache, _db_failing
    generation = _cache_generation
    choices = await _fetch_choices()
    if _db_failing:
        logger.info("能力路由設定（cfg_capability_routes）已恢復讀取，DB 設定重新生效。")
        _db_failing = False
    if generation == _cache_generation:
        _choices_cache = choices
    return choices


async def _load_choices() -> tuple[Snapshot, bool]:
    """Get the settings (from the cache when cached).

    取設定（有快取用快取）。

    Only database failures (``DBAPIError``, connection-pool timeouts, ``OSError``) are intercepted: an empty result
    is returned and not cached (retried next time), with a WARNING plus traceback logged only on "normal →
    failing" and INFO on "failing → recovered". Other exceptions (programming errors) propagate as usual.

    只攔資料庫異常（``DBAPIError``、連線池逾時、``OSError``）：回空、不快取（下次
    重試），只在「正常 → 故障」時記 WARNING 附 traceback、「故障 → 恢復」時記 INFO。
    其他例外（程式錯誤）照常往上拋。

    Returns:
        ``(choices, read_ok)``
        ``(設定, 是否讀取成功)``
    """
    global _db_failing
    if _choices_cache is not None:
        return _choices_cache, True
    try:
        return await _fetch_and_cache(), True
    except DATABASE_ERRORS as error:  # D4：只有 DB 異常才退回 .env
        if not _db_failing:
            logger.warning(
                "讀取能力路由設定（cfg_capability_routes）失敗，改用 .env 設定直到 DB 恢復：%s: %s",
                type(error).__name__,
                error,
                exc_info=True,
            )
        _db_failing = True
        return {}, False


async def stored_choices() -> tuple[Snapshot, bool]:
    """Return every setting currently stored in the DB, sharing the cache with resolution.

    DB 中目前存的全部設定（含不在白名單、或用途鍵已不存在的孤兒列），與解析共用快取。

    This includes rows outside the allowlist and orphan rows whose route key no longer exists. On a read failure it
    returns ``({}, False)``, the generation path's "do not interrupt" fallback; **management paths must check
    ``read_ok``** and must not treat the empty dict as "no settings". The result is a copy, so changes by the caller
    do not affect the cache.

    讀取失敗時回 ``({}, False)``——那是生成路徑「不中斷」的退回，**管理路徑必須檢查
    ``read_ok``**，不能把空字典當成「沒有設定」。回傳的是複本，呼叫端改了也不影響快取。

    Returns:
        ``(capability → route key → choice, read_ok)``
        ``(能力 → 用途鍵 → 選擇, 是否讀取成功)``
    """
    choices, read_ok = await _load_choices()
    return copy_snapshot(choices), read_ok


async def stored_choices_strict() -> Snapshot:
    """Return the stored settings like :func:`stored_choices`, but raise the original DB error instead of falling back.

    與 ``stored_choices`` 共用快取，但讀不到時拋出原始的資料庫例外（不退回）。

    This lets management callers log the real cause. A successful read likewise writes the cache and ends the "DB
    failing" state; a failure logs nothing and does not enter the failure state (the caller records the cause), so
    it does not disturb the generation path's rhythm of "WARNING only when the failure starts". The result is a copy.

    讀取成功時同樣寫入快取並結束「DB 故障」狀態；失敗時不記 log、也不進入故障狀態
    （原因交給呼叫端記錄），所以不影響生成路徑「故障開始才記 WARNING」的節奏。
    回傳的是複本。

    Returns:
        capability → route key → choice
        能力 → 用途鍵 → 選擇

    Raises:
        DBAPIError: if the DB cannot be read (see :data:`DATABASE_ERRORS`)
            讀不到 DB 時（見 ``DATABASE_ERRORS``）
        OSError: likewise, on a network error
            同上，網路錯誤時
        sqlalchemy.exc.TimeoutError: likewise, on a connection-pool timeout
            同上，連線池逾時
    """
    if _choices_cache is not None:
        return copy_snapshot(_choices_cache)
    return copy_snapshot(await _fetch_and_cache())


# ----------------------------------------------------------------------
# 客戶端模組 import 失敗的分類（Import failures；生成路徑與管理介面共用）
# ----------------------------------------------------------------------


def is_internal_import(error: ImportError) -> bool:
    """Return whether the failed import is one of the project's own modules (``app.*``).

    回傳 import 失敗的是否為專案自己的模組（``app.*``）。

    That is a programming error (a mistyped registry module name or import name, a renamed provider), not a missing
    package or version mismatch in the deployment. ``name`` is filled in by the import machinery (the missing
    module, or ``X`` when ``from X import Y`` fails); ``None`` means the exception was raised by hand, usually a
    third-party package saying "a dependency is missing", which is treated as a deployment problem.

    那是程式錯誤（註冊表模組名、import 名稱打錯、provider 改名），不是部署少裝套件或版本不符。
    ``name`` 由 import 機制填入（缺的模組，或 ``from X import Y`` 失敗時的 ``X``）；為 None 表示
    例外是手動拋出的——通常是第三方套件自己說「缺某個依賴」，視為部署問題。

    Args:
        error: the import failure
            import 失敗的例外

    Returns:
        ``True`` if the failing module is under ``app``
        失敗的模組屬於 ``app`` 時為 ``True``
    """
    return (error.name or "").split(".")[0] == "app"


def describe_import_error(endpoint_id: str, error: ImportError) -> str:
    """Describe a third-party import failure: not installed, or an incompatible / unloadable version.

    第三方套件 import 失敗的說明：沒裝（``ModuleNotFoundError``），或版本不符、無法載入。

    "Not installed" is a ``ModuleNotFoundError``; any other ``ImportError`` (for example
    ``cannot import name 'X' from 'google.genai'``) counts as an incompatible or unloadable version.

    沒裝為 ``ModuleNotFoundError``；其他 ``ImportError``（例如 ``cannot import name 'X' from 'google.genai'``）
    視為版本不符或無法載入。

    Args:
        endpoint_id: the endpoint ID, for the message
            端點 ID（訊息用）
        error: the import failure
            import 失敗的例外

    Returns:
        the description
        說明文字
    """
    if isinstance(error, ModuleNotFoundError):
        return f"端點 '{endpoint_id}' 需要的套件未安裝（{error.name or error}）"
    return f"端點 '{endpoint_id}' 需要的套件版本不符或無法載入（{error}）"


# ----------------------------------------------------------------------
# 解析（Resolution）
# ----------------------------------------------------------------------


def check_choice(
    choice: RouteChoice, capability: str = CAPABILITY_LLM, *, route_key: str = GLOBAL_ROUTE_KEY
) -> str | None:
    """Check whether a choice is within the allowlist (for ``audio_eval``, also the route key's allowed strategies).

    檢查一組選擇是否在白名單內（``audio_eval`` 另檢查用途鍵允許的策略）。

    Args:
        choice: the choice
            選擇
        capability: the capability
            能力
        route_key: the route key whose strategy narrowing applies
            套用其策略限縮的用途鍵

    Returns:
        the reason it is invalid; ``None`` when valid
        不合格的原因；合格時為 None
    """
    return check_capability_choice(capability, choice, strategies=allowed_strategies(route_key))


async def resolve(route_key: str, capability: str = CAPABILITY_LLM) -> ResolvedRoute:
    """Resolve the setting in effect for one capability of a route key: the key → its global → .env.

    依「用途鍵 → 它的全域 → .env」解析用途鍵某個能力實際生效的設定。

    Rows outside the allowlist are skipped with a warning. While the global's switch is on, the key's own layer is
    skipped (see :func:`route_layers`).

    不在白名單的列會被跳過並記警告。全域的開關開著時，跳過用途鍵自己那一層（見 ``route_layers``）。

    Args:
        route_key: the route key (a global key queries that global)
            用途鍵（全域鍵查該全域）
        capability: the capability
            能力

    Returns:
        the effective setting and its source
        生效的設定與來源
    """
    choices, read_ok = await _load_choices()
    return resolve_with(route_key, choices, read_ok, capability)


def resolve_with(
    route_key: str, choices: Snapshot, read_ok: bool, capability: str = CAPABILITY_LLM
) -> ResolvedRoute:
    """Resolve against an already-read settings snapshot (without touching the DB).

    以一份已讀出的設定快照解析（不碰 DB）。

    When the admin UI lists every use at once it uses the same snapshot: the DB is read only once, and no row comes
    from a different read than the others.

    管理介面一次列出所有用途時用同一份快照，DB 只讀一次，各列也不會來自不同次讀取。

    Args:
        route_key: the route key (a global key queries that global)
            用途鍵（全域鍵查該全域）
        choices: capability → route key → choice
            能力 → 用途鍵 → 選擇
        read_ok: whether the snapshot was read successfully (on failure the result is marked ``db_unavailable``)
            該快照是否讀取成功（失敗時結果標上 ``db_unavailable``）
        capability: the capability
            能力

    Returns:
        the effective setting and its source
        生效的設定與來源
    """
    rows = choices.get(capability, {})
    rejected: list[RejectedLayer] = []
    global_key = global_key_for(route_key, capability)
    forced = route_key != global_key and switch_enabled(choices, global_key)
    for key, source in route_layers(route_key, capability, choices):
        choice = rows.get(key)
        if choice is None:
            continue
        problem = check_choice(choice, capability, route_key=route_key)
        if problem is not None:
            warn_once(f"能力路由設定 '{key}' 的 {capability} 已不在白名單（{problem}），改用下一層。")
            rejected.append(RejectedLayer(key, problem))
            continue
        return ResolvedRoute(
            route_key, source, choice, tuple(rejected), capability=capability, global_key=global_key, forced=forced
        )

    declared_default = declared_default_for(route_key, capability)
    return ResolvedRoute(
        route_key,
        "env",
        None,
        tuple(rejected),
        db_unavailable=not read_ok,
        capability=capability,
        env_choice=declared_default if declared_default is not None else env_default(capability),
        global_key=global_key,
        forced=forced,
    )


async def client_for(route_key: str) -> BaseLLMClient:
    """Build the LLM client for a route key.

    依用途鍵建立 LLM 客戶端。

    The ``env`` layer builds it with ``create_llm_client()`` without arguments, exactly as before routing was
    introduced (when the route key declares its own ``.env`` default, that default's endpoint and model are used
    instead); a DB layer names the endpoint, model, and effort (passing ``OMIT_EFFORT`` when the model takes no
    effort). When building from a DB layer (or a route key's declared ``.env`` default) fails, it does not fall
    back to the next layer (that would hide the configuration error): it logs an ERROR, attaches the routing
    context to the exception with ``add_note``, and raises it with type and message unchanged.

    When the third-party package an endpoint needs is missing or has the wrong version (``ImportError``), or the CLI
    working directory cannot be created (``OSError``), the error is converted to ``LLMServiceError`` on any layer,
    with a message giving the use, the layer, and the reason, so the generation side can tell which setting it is
    and how to fix it, and it takes the same handling as other LLM errors. If the failing import is one of the
    project's own modules (a programming error), it propagates as usual.

    ``env`` 層以不帶參數的 ``create_llm_client()`` 建立，與導入路由前完全相同（用途鍵另給了
    ``.env`` 預設時改用它的端點與模型）；DB 層指定端點、模型與 effort（模型不使用 effort 時
    傳 ``OMIT_EFFORT``）。DB 層（或用途鍵宣告的 ``.env`` 預設）建立失敗時不退回下一層
    （那會把設定錯誤藏起來）：記 ERROR，並以 ``add_note`` 把路由脈絡附在例外上，型別與訊息不變地拋出。

    端點需要的第三方套件沒裝或版本不符（``ImportError``）、CLI 工作目錄建不起來（``OSError``）
    時，不論哪一層都轉成 ``LLMServiceError``，訊息帶用途、層與原因——生成端才看得出是哪個
    設定、能怎麼修，也走與其他 LLM 錯誤相同的處理。import 失敗的若是專案自己的模組（程式
    錯誤）照常拋出。

    Args:
        route_key: the route key
            用途鍵

    Returns:
        the LLM client
        LLM 客戶端

    Raises:
        LLMServiceError: if client initialization fails, a third-party package the endpoint needs cannot be loaded,
            or the CLI working directory cannot be created
            若客戶端初始化失敗、端點需要的第三方套件無法載入，或 CLI 工作目錄建不起來
    """
    return client_from(await resolve(route_key))


def client_from(resolved: ResolvedRoute) -> BaseLLMClient:
    """Build the client from a resolution result of the ``llm`` capability (error handling: see :func:`client_for`).

    依 ``llm`` 能力的解析結果建立客戶端（錯誤處理見 ``client_for``）。

    Args:
        resolved: the resolution result of the ``llm`` capability
            ``llm`` 能力的解析結果

    Returns:
        the LLM client
        LLM 客戶端

    Raises:
        LLMServiceError: same as :func:`client_for`
            同 ``client_for``
        ValueError: if the resolution result is not for the ``llm`` capability (a programming error)
            解析結果不是 ``llm`` 能力（程式錯誤）
    """
    if resolved.capability != CAPABILITY_LLM:
        raise ValueError(f"解析結果是 {resolved.capability}，不是 llm，不能建立 LLM 客戶端。")
    route_key = resolved.route_key
    logger.debug(
        "LLM 用途 %s → %s（%s / %s / %s），跳過：%s，DB 不可用：%s",
        route_key, resolved.source, resolved.endpoint, resolved.model, resolved.effort,
        resolved.rejected or "無", resolved.db_unavailable,
    )
    choice = resolved.effective_choice
    try:
        if choice is None:
            return factory.create_llm_client()
        if resolved.choice is None:
            # 用途鍵宣告的 .env 預設：effort 沿用該 provider 的預設
            return factory.create_llm_client(endpoint=choice.endpoint, model=choice.model)
        return factory.create_llm_client(
            endpoint=choice.endpoint,
            model=choice.model,
            effort=choice.effort if choice.effort is not None else OMIT_EFFORT,
        )
    except LLMServiceError as error:
        if choice is None:
            raise
        context = (
            f"LLM 用途 '{route_key}' 依 {resolved.source} 層設定（{choice.endpoint} / {choice.model} / "
            f"{choice.effort}）建立客戶端失敗；可到管理介面改設或恢復預設。"
        )
        logger.error(context)
        error.add_note(context)
        raise
    except ImportError as error:
        if is_internal_import(error):
            raise
        context = (
            f"LLM 用途 '{route_key}' 依 {resolved.source} 層設定（{resolved.endpoint} / {resolved.model}）"
            f"無法建立客戶端：{describe_import_error(resolved.endpoint, error)}；"
            "請補裝套件，或到管理介面改用其他端點。"
        )
        logger.error(context, exc_info=True)
        raise LLMServiceError.of(FailureKind.CONFIG, context) from error
    except OSError as error:
        # CLI 類客戶端建構時會建立工作目錄（cli_base），掛載或權限有誤時拋 OSError
        context = (
            f"LLM 用途 '{route_key}' 依 {resolved.source} 層設定（{resolved.endpoint} / {resolved.model}）"
            f"無法建立客戶端：無法建立 CLI 工作目錄或檔案（{error}）；請檢查工作目錄的路徑與權限。"
        )
        logger.error(context, exc_info=True)
        raise LLMServiceError.of(FailureKind.CONFIG, context) from error
