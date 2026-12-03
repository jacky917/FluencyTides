"""What is known about each endpoint type without loading its client.

不用載入客戶端就知道的各端點類型的事實。

Listing the endpoints (``GET /v1/endpoints``) must work when a provider's package is missing, and must not import
openai / google-genai / jsonschema just to answer. So the facts a caller needs before a request (whether the
type takes an effort, the label rule, how long one call can run) are declared here. The client classes hold the
same facts as class attributes; a test checks that the two agree.

列出端點（``GET /v1/endpoints``）在某個模型商的套件沒裝時也要能用，而且不該為了回答就 import openai /
google-genai / jsonschema。所以呼叫端在發請求之前需要的事實（這個類型收不收 effort、標籤的規則、一次呼叫最久跑
多久）宣告在這裡。客戶端類別以類別屬性持有同樣的事實；有測試確認兩邊一致。
"""

from dataclasses import dataclass

from app.config import settings
from app.endpoints import (
    EFFORT_VALUES,
    PER_ENDPOINT_EFFORT_TYPES,
    TYPE_ANTHROPIC,
    TYPE_ANTIGRAVITY,
    TYPE_CLAUDE_CODE,
    TYPE_GEMINI_NATIVE,
    TYPE_OPENAI,
    TYPE_OPENAI_NATIVE,
    Endpoint,
)
from app.labels import NO_PREFIX_PROVIDERS


@dataclass(frozen=True)
class TypeTraits:
    """The static facts of one endpoint type.

    一種端點類型的靜態事實。

    Attributes:
        is_cli: whether the type runs a command-line tool as a subprocess
            這個類型是不是以子程序跑命令列工具
        supports_effort: whether requests to this type may carry an effort
            對這個類型的請求能不能帶 effort
        strip_model_prefix: the model-name prefix removed in labels (``claude-`` for claude-code)
            標籤裡要從模型名去掉的前綴（claude-code 是 ``claude-``）
        supports_text: whether the type can generate plain text (``POST /v1/text``)
            這個類型能不能生成純文字（``POST /v1/text``）
        attempts: the most content-level attempts one generation makes
            一次生成在內容層最多試幾次
        transient_backoff: the seconds waited between attempts after a transient CLI failure, in order
            CLI 暫時性失敗之後、兩次嘗試之間等待的秒數，依序
        request_deadline: for HTTP types, the seconds one whole generation may take; ``None`` for CLI types,
            whose limit comes from the per-call timeout setting
            HTTP 類：一整次生成最多可以花的秒數；CLI 類為 ``None``，它的上限來自單次逾時的設定
        concurrency: how many generations may run at once on one endpoint of this type
            這個類型的一個端點同時可以跑幾個生成
    """

    is_cli: bool
    supports_effort: bool
    strip_model_prefix: str = ""
    supports_text: bool = False
    attempts: int = 3
    transient_backoff: tuple[float, ...] = ()
    request_deadline: float | None = 300.0
    concurrency: int = 8


TRAITS: dict[str, TypeTraits] = {
    TYPE_OPENAI: TypeTraits(is_cli=False, supports_effort=False, supports_text=True),
    TYPE_GEMINI_NATIVE: TypeTraits(is_cli=False, supports_effort=False, supports_text=True),
    TYPE_CLAUDE_CODE: TypeTraits(
        is_cli=True,
        supports_effort=True,
        strip_model_prefix="claude-",
        attempts=2,
        transient_backoff=(10.0, 30.0),
        request_deadline=None,
        concurrency=2,
    ),
    TYPE_ANTIGRAVITY: TypeTraits(
        is_cli=True,
        supports_effort=True,
        attempts=3,
        transient_backoff=(10.0, 30.0),
        request_deadline=None,
        concurrency=2,
    ),
    TYPE_ANTHROPIC: TypeTraits(is_cli=False, supports_effort=True, supports_text=True),
    TYPE_OPENAI_NATIVE: TypeTraits(is_cli=False, supports_effort=True, supports_text=True),
}

# 各 CLI 類型的單次逾時與預設 effort 來自哪個設定
# The settings that hold each CLI type's per-call timeout and default effort.
_CLI_TIMEOUT_SETTING: dict[str, str] = {
    TYPE_CLAUDE_CODE: "LLM_CLAUDE_CODE_TIMEOUT_SECONDS",
    TYPE_ANTIGRAVITY: "LLM_ANTIGRAVITY_TIMEOUT_SECONDS",
}
_DEFAULT_EFFORT_SETTING: dict[str, str] = {
    TYPE_CLAUDE_CODE: "LLM_CLAUDE_CODE_EFFORT",
    TYPE_ANTIGRAVITY: "LLM_ANTIGRAVITY_EFFORT",
}


def traits_of(endpoint: Endpoint) -> TypeTraits:
    """Return the static facts of the endpoint's type.

    回傳這個端點所屬類型的靜態事實。

    Args:
        endpoint: the endpoint
            端點

    Returns:
        the facts of ``endpoint.type``
        ``endpoint.type`` 的事實
    """
    return TRAITS[endpoint.type]


def default_effort_setting(endpoint: Endpoint) -> str | None:
    """Return the name of the setting that holds the endpoint's default effort.

    回傳存放這個端點預設 effort 的設定名。

    Args:
        endpoint: the endpoint
            端點

    Returns:
        the setting name (``LLM_ENDPOINTS__<ID>__EFFORT`` for the types that set it per endpoint); ``None`` when
        the type takes no effort
        設定名（預設值是每個端點各自設定的類型為 ``LLM_ENDPOINTS__<ID>__EFFORT``）；這個類型不收 effort 時為
        ``None``
    """
    if endpoint.type in PER_ENDPOINT_EFFORT_TYPES:
        return f"{endpoint.api_key_setting.removesuffix('__API_KEY')}__EFFORT"
    return _DEFAULT_EFFORT_SETTING.get(endpoint.type)


def default_effort(endpoint: Endpoint) -> str | None:
    """Return the effort used when a request to this endpoint gives none.

    回傳對這個端點的請求沒給 effort 時會用的值。

    Args:
        endpoint: the endpoint
            端點

    Returns:
        the configured default, stripped and lowercased; ``None`` when the type takes no effort, the endpoint
        sets none, or the configured value is not one the type accepts (a request that relies on it is then
        refused)
        設定的預設值（去空白、小寫）；這個類型不收 effort、端點沒有設定，或設定值不是這個類型接受的值時為
        ``None``（這時候靠預設值的請求會被拒絕）
    """
    if endpoint.type in PER_ENDPOINT_EFFORT_TYPES:
        return endpoint.default_effort
    setting = _DEFAULT_EFFORT_SETTING.get(endpoint.type)
    if setting is None:
        return None
    value = str(getattr(settings, setting) or "").strip().lower()
    return value if value in EFFORT_VALUES.get(endpoint.type, frozenset()) else None


def max_duration_seconds(endpoint: Endpoint) -> int:
    """Return the longest one call to this endpoint can run, not counting time spent waiting in the queue.

    回傳對這個端點的一次呼叫最久會跑多久，不含排隊等待的時間。

    Callers set their read timeout from this value plus some slack for queueing.

    呼叫端據此設定自己的讀取逾時，再加一點排隊的餘裕。

    Args:
        endpoint: the endpoint
            端點

    Returns:
        the seconds, rounded up. For HTTP types this is the deadline of one whole generation. For CLI types it is
        every attempt running into its timeout plus the waits between attempts.
        秒數（無條件進位）。HTTP 類是一整次生成的總時限；CLI 類是每次嘗試都跑到逾時，加上兩次嘗試之間的等待。
    """
    traits = traits_of(endpoint)
    if traits.request_deadline is not None:
        return int(-(-traits.request_deadline // 1))
    timeout = float(getattr(settings, _CLI_TIMEOUT_SETTING[endpoint.type]))
    waits = sum(traits.transient_backoff[: traits.attempts - 1])
    return int(-(-(traits.attempts * timeout + waits) // 1))


def label_prefix(endpoint: Endpoint) -> str:
    """Return the ``(prefix)`` this endpoint puts in front of a model label.

    回傳這個端點加在模型標籤前面的 ``(前綴)``。

    Args:
        endpoint: the endpoint
            端點

    Returns:
        ``(id)``; an empty string for the IDs whose labels stay the bare model name (``google``, ``openai``)
        ``(id)``；標籤維持裸模型名的 ID（``google``、``openai``）為空字串
    """
    return "" if endpoint.id in NO_PREFIX_PROVIDERS else f"({endpoint.id})"
