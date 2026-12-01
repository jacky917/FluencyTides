"""What a classifier says about a failed outbound request, and the retry policy that acts on it.

分類器對一次失敗的對外請求的描述，以及據此行動的重試政策。
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass, replace

from app.core.exceptions.outbound import FailureKind

#: The kinds that backoff retries can be turned on for: every retryable kind except ``RATE_LIMITED``, which has a
#: rule of its own (:attr:`RetryPolicy.max_retry_after`). These are also the kinds retried by default.
#: 可以開啟退避重試的類型：可重試的類型扣掉 ``RATE_LIMITED``（它有自己的規則，見
#: :attr:`RetryPolicy.max_retry_after`）。預設會重試的也是這些。
DEFAULT_RETRY_ON: frozenset[FailureKind] = frozenset(
    kind for kind in FailureKind if kind.retryable and kind is not FailureKind.RATE_LIMITED
)

#: A URL: the scheme, an optional ``user:password@``, the host, and whatever follows. The credentials and
#: everything after the host (path, query, fragment) may hold secrets or search text.
#: 網址：協定、可有可無的 ``user:password@``、主機名、後面的內容。帳密與主機名之後的部分（路徑、查詢字串、片段）
#: 可能有機密或搜尋內容。
_URL = re.compile(r"(https?://)(?:[^/\s?#@]*@)?([^/\s?#]+)([/?#]\S*)?")

#: The kinds that mean the request was not carried out.
#: 表示請求沒有被執行的類型。
_NEVER_RAN = frozenset(kind for kind in FailureKind if not kind.may_have_run)

#: The longest detail kept from an exception's own text.
#: 例外自己的文字最多留多長。
DETAIL_LIMIT = 300


@dataclass(frozen=True)
class Failure:
    """One failed attempt, as a classifier describes it.

    一次失敗的嘗試，由分類器描述。

    Attributes:
        kind: the failure kind
            失敗類型
        detail: a description safe to put in messages and logs: no keys, no URL beyond the host, no whole
            response body
            可以放進訊息與 log 的說明：不含金鑰、網址只到主機名、不含整包回應
        status: the service's HTTP status code, when there was one (for logs)
            對方的 HTTP 狀態碼（有的話；log 用）
        retry_after: the wait in seconds the service asked for, when it did
            對方指定的等待秒數（有指定的話）
        may_have_run: whether the service may have carried out the request (a timeout after sending, a dropped
            connection, a 5xx)
            對方有沒有可能已經執行了這個請求（送出後逾時、連線中斷、5xx）
    """

    kind: FailureKind
    detail: str
    status: int | None = None
    retry_after: float | None = None
    may_have_run: bool = False

    def __post_init__(self) -> None:
        """Reject a description that contradicts itself.

        拒絕自相矛盾的描述。

        Raises:
            ValueError: if a kind that means "not carried out" is marked as possibly carried out, or an
                ``OUTCOME_UNKNOWN`` is not; or ``retry_after`` is not a finite, non-negative number
                若表示「沒有被執行」的類型被標成可能已執行，或 ``OUTCOME_UNKNOWN`` 沒有標；或 ``retry_after``
                不是有限的非負數
        """
        if self.may_have_run and self.kind in _NEVER_RAN:
            raise ValueError(f"{self.kind.value} 表示請求沒有被執行，不能標成可能已執行")
        if self.kind is FailureKind.OUTCOME_UNKNOWN and not self.may_have_run:
            raise ValueError("outcome_unknown 一定是可能已執行；請用 as_outcome_unknown() 建立")
        if self.retry_after is not None and not (math.isfinite(self.retry_after) and self.retry_after >= 0):
            raise ValueError(f"retry_after 要是有限的非負數：{self.retry_after}")

    def as_outcome_unknown(self) -> Failure:
        """Return this failure as ``OUTCOME_UNKNOWN``: the only way that kind comes into being.

        把這次失敗改成 ``OUTCOME_UNKNOWN``：這種類型只有這一個產生的地方。

        A classifier never returns ``OUTCOME_UNKNOWN``. The call layer makes it from a failure that may have run
        when the action is not safe to send again.

        分類器不會回 ``OUTCOME_UNKNOWN``。呼叫層在動作重送不安全、而失敗可能已執行時，由那次失敗改成它。

        Returns:
            the same failure with the kind changed and no wait to honour
            同一次失敗，類型改掉、不帶要等的秒數

        Raises:
            ValueError: if this failure cannot have run
                若這次失敗不可能已執行
        """
        return replace(self, kind=FailureKind.OUTCOME_UNKNOWN, retry_after=None)


#: Turns an exception into a :class:`Failure`; ``None`` means "not an outbound failure" (a programming error),
#: and the exception propagates unchanged.
#: 把例外變成 :class:`Failure`；``None`` 表示「不是對外請求的失敗」（程式錯誤），例外原樣往外拋。
Classifier = Callable[[BaseException], Failure | None]


@dataclass(frozen=True)
class RetryPolicy:
    """How one kind of outbound call is retried.

    一種對外呼叫怎麼重試。

    Attributes:
        attempts: the total number of attempts, the first included
            總嘗試次數（含第一次）
        base_delay: the first wait in seconds, doubled after each attempt
            第一次等待的秒數，之後每次加倍
        max_delay: the longest single wait in seconds
            單次等待的秒數上限
        attempt_timeout: the limit of one attempt in seconds; ``None`` sets none
            單次嘗試的秒數上限；``None`` 不設
        deadline: the limit of all attempts and waits together in seconds; ``None`` sets none
            所有嘗試加上等待的總秒數上限；``None`` 不設
        retry_on: the kinds retried with backoff. ``RATE_LIMITED`` is never listed here: it is retried by the
            ``max_retry_after`` rule whatever this holds
            以退避重試的類型。``RATE_LIMITED`` 不放這裡：不論這裡列了什麼，它都依 ``max_retry_after`` 的規則重試
        max_retry_after: a rate-limited request is retried (once) only when the service names a wait no longer
            than this many seconds
            被限速的請求只有在對方指定的等待不超過這個秒數時才（等完後）重試一次
    """

    attempts: int = 3
    base_delay: float = 1.0
    max_delay: float = 20.0
    attempt_timeout: float | None = None
    deadline: float | None = None
    retry_on: frozenset[FailureKind] = DEFAULT_RETRY_ON
    max_retry_after: float = 20.0

    def __post_init__(self) -> None:
        """Reject a policy that cannot run.

        拒絕跑不了的政策。

        Raises:
            ValueError: if ``attempts`` is below 1, a delay is negative, ``attempt_timeout`` or ``deadline`` is
                not positive, or ``retry_on`` holds a kind that backoff retries cannot help
                若 ``attempts`` 小於 1、某個等待秒數是負數、``attempt_timeout`` 或 ``deadline`` 不是正數，或
                ``retry_on`` 裡有退避重試幫不上忙的類型
        """
        if self.attempts < 1:
            raise ValueError(f"attempts 至少要 1：{self.attempts}")
        for name in ("base_delay", "max_delay", "max_retry_after"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} 不能是負數：{getattr(self, name)}")
        for name in ("attempt_timeout", "deadline"):
            value = getattr(self, name)
            if value is not None and value <= 0:
                raise ValueError(f"{name} 要大於 0：{value}")
        extra = self.retry_on - DEFAULT_RETRY_ON
        if extra:
            # 設定有誤、額度用完、被拒絕再送也一樣；結果不確定要先確認；被限速由 max_retry_after 控制
            # A wrong setting, a used-up quota or a refusal will not change; an unknown outcome must be checked
            # first; rate limiting is governed by max_retry_after.
            raise ValueError(
                f"retry_on 只能是 {sorted(kind.value for kind in DEFAULT_RETRY_ON)} 的子集，"
                f"多了 {sorted(kind.value for kind in extra)}（被限速由 max_retry_after 控制）"
            )


def scrub_urls(text: str) -> str:
    """Cut every URL in the text down to its scheme and host.

    把文字裡的每個網址都截到只剩協定與主機名。

    Args:
        text: the text, usually an exception's own message
            文字，通常是例外自己的訊息

    Returns:
        the text with each URL's ``user:password@`` removed and its path, query and fragment replaced by ``/…``
        每個網址的 ``user:password@`` 都拿掉，路徑、查詢字串、片段都換成 ``/…`` 的文字
    """
    return _URL.sub(lambda match: f"{match[1]}{match[2]}{'/…' if match[3] else ''}", text)


def describe_exception(error: BaseException) -> str:
    """Return an exception as a short detail: its class name and its text, URLs cut to the host.

    把例外寫成簡短的說明：類別名加上它的文字，網址截到主機名。

    Args:
        error: the exception
            例外

    Returns:
        ``ClassName: text`` (just the class name when the text is empty), at most :data:`DETAIL_LIMIT` characters
        of text
        ``類別名: 文字``（文字為空時只有類別名），文字最多 :data:`DETAIL_LIMIT` 個字元
    """
    text = scrub_urls(str(error))[:DETAIL_LIMIT]
    return f"{type(error).__name__}: {text}" if text else type(error).__name__
