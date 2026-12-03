"""Errors of speech synthesis, with one error code per kind of failure.

語音合成的錯誤，每一種失敗各有一個錯誤代碼。

The eight failure kinds have the same names and values as ``FailureKind`` of the outbound-request unification on the
``v2`` branch (``docs/wip/outbound_requests_unify_FEAT_2026-12-01.md``), so that when ``v2`` reaches ``main`` the
TTS errors can become subclasses of its ``OutboundError`` without changing any error code.

八種失敗類型的名字與值和 ``v2`` 分支上對外請求統一的 ``FailureKind`` 相同
（``docs/wip/outbound_requests_unify_FEAT_2026-12-01.md``），所以 ``v2`` 合回 ``main`` 時，TTS 的錯誤可以直接
改成它的 ``OutboundError`` 子類別，錯誤代碼不用變。
"""

from enum import StrEnum
from types import MappingProxyType

from app.core.exceptions.base import FluencyTidesError


class TTSFailureKind(StrEnum):
    """Why a request to a speech engine failed.

    向語音引擎請求失敗的原因。

    Attributes:
        UNREACHABLE: the request never arrived (refused, DNS failure, timeout while connecting)
            請求沒有送到（連線被拒、DNS 失敗、連線階段逾時）
        TIMEOUT: connected, but no answer in time
            連上了，但等不到回應
        OUTCOME_UNKNOWN: interrupted after sending an action that is not safe to send again
            送出後中斷，而這個動作重送不安全
        RATE_LIMITED: too many requests; waiting a little fixes it
            太頻繁，等一下就好
        QUOTA: the quota is used up
            額度用完
        CONFIG: a key, permission or URL is set wrong
            金鑰、權限或網址設定有誤
        REJECTED: the service understood the request and refused this input
            對方看懂了，但拒絕這個輸入
        UPSTREAM: the service itself failed (5xx, an unreadable reply, a connection dropped midway)
            對方出錯（5xx、看不懂的回應、連線中途斷掉）
    """

    UNREACHABLE = "unreachable"
    TIMEOUT = "timeout"
    OUTCOME_UNKNOWN = "outcome_unknown"
    RATE_LIMITED = "rate_limited"
    QUOTA = "quota"
    CONFIG = "config"
    REJECTED = "rejected"
    UPSTREAM = "upstream"

    @property
    def retryable(self) -> bool:
        """Whether sending the same request again later can succeed.

        同樣的請求稍後再送有沒有機會成功。

        ``OUTCOME_UNKNOWN`` is not retryable: the result has to be checked first. The same set as ``v2``.

        ``OUTCOME_UNKNOWN`` 不算：要先確認結果。和 ``v2`` 是同一組。
        """
        return self in _RETRYABLE

    @property
    def may_have_run(self) -> bool:
        """Whether the service may have carried out the request when it fails this way.

        以這種方式失敗時，對方有沒有可能已經執行了這個請求。
        """
        return self in _MAY_HAVE_RUN


_RETRYABLE = frozenset(
    {TTSFailureKind.UNREACHABLE, TTSFailureKind.TIMEOUT, TTSFailureKind.RATE_LIMITED, TTSFailureKind.UPSTREAM}
)
_MAY_HAVE_RUN = frozenset({TTSFailureKind.TIMEOUT, TTSFailureKind.OUTCOME_UNKNOWN, TTSFailureKind.UPSTREAM})


#: The HTTP status the API answers with for each kind (read-only; covers every kind).
#: API 對每種類型回應的 HTTP 狀態碼（唯讀；涵蓋每一種類型）。
HTTP_STATUS = MappingProxyType({
    TTSFailureKind.UNREACHABLE: 503,
    TTSFailureKind.TIMEOUT: 504,
    TTSFailureKind.OUTCOME_UNKNOWN: 503,
    TTSFailureKind.RATE_LIMITED: 429,
    TTSFailureKind.QUOTA: 429,
    TTSFailureKind.CONFIG: 503,
    TTSFailureKind.REJECTED: 422,
    TTSFailureKind.UPSTREAM: 502,
})
if set(HTTP_STATUS) != set(TTSFailureKind):  # pragma: no cover - a programming error caught at import
    raise RuntimeError("HTTP_STATUS 要涵蓋每一種 TTSFailureKind")


class TTSError(FluencyTidesError):
    """A speech-synthesis failure that the API and the bot report to the user as is.

    API 與 bot 會原樣告訴使用者的語音合成失敗。

    ``message`` is the user-facing text (Traditional Chinese, never containing a key). The global exception handler
    turns it into an ``ErrorResponse`` with ``error_code`` and ``status_code``.

    ``message`` 是給使用者看的文字（繁體中文，不含任何金鑰）。全域的例外處理器會把它轉成帶 ``error_code`` 與
    ``status_code`` 的 ``ErrorResponse``。
    """

    error_code = "TTS_ERROR"
    status_code = 500


class TTSEngineError(TTSError):
    """A request to a speech engine failed.

    向語音引擎的請求失敗。

    Attributes:
        kind: why it failed; decides ``error_code``, ``status_code`` and whether it may be retried
            失敗的原因；決定 ``error_code``、``status_code`` 與能不能重試
        engine_id: the engine that failed, or ``None`` when not known yet
            失敗的引擎；還不知道時為 ``None``
    """

    def __init__(self, kind: TTSFailureKind, message: str, *, engine_id: str | None = None) -> None:
        """Create the error.

        建立錯誤。

        Args:
            kind: why it failed
                失敗的原因
            message: the user-facing message
                給使用者看的訊息
            engine_id: the engine that failed
                失敗的引擎
        """
        super().__init__(message)
        self.kind = kind
        self.engine_id = engine_id
        self.error_code = f"TTS_{kind.name}"
        self.status_code = HTTP_STATUS[kind]


class TTSNotSupportedError(TTSError):
    """This card position cannot be read aloud: the card type, the position or its language has no voice.

    這個卡片位置無法朗讀：卡片類型、位置或它的語言沒有可用的角色。
    """

    error_code = "TTS_NOT_SUPPORTED"
    status_code = 422


class TTSNoTextError(TTSError):
    """The card position has no text to read.

    這個卡片位置沒有可以念的文字。
    """

    error_code = "TTS_NO_TEXT"
    status_code = 422
