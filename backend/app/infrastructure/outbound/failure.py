"""What a classifier says about a failed outbound request, and the retry policy that acts on it.

分類器對一次失敗的對外請求的描述，以及據此行動的重試政策。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from app.core.exceptions.outbound import FailureKind

#: The kinds retried by default: the request can be sent again and may succeed.
#: 預設會重試的類型：請求可以再送一次，而且有機會成功。
DEFAULT_RETRY_ON: frozenset[FailureKind] = frozenset(
    {FailureKind.UNREACHABLE, FailureKind.TIMEOUT, FailureKind.UPSTREAM}
)

#: A URL with anything after the host: path, query and fragment may hold tokens or search text.
#: 主機名之後還有內容的網址：路徑、查詢字串、片段裡可能有 token 或搜尋內容。
_URL_TAIL = re.compile(r"(https?://[^/\s?#]+)[/?#]\S*")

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
        retry_on: the kinds that are retried
            會重試的類型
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
            ValueError: if ``attempts`` is below 1, or a delay or limit is negative
                若 ``attempts`` 小於 1，或某個等待、上限是負數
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
        if FailureKind.OUTCOME_UNKNOWN in self.retry_on:
            raise ValueError("outcome_unknown 不能重試：要先確認結果")


def scrub_urls(text: str) -> str:
    """Cut every URL in the text down to its scheme and host.

    把文字裡的每個網址都截到只剩協定與主機名。

    Args:
        text: the text, usually an exception's own message
            文字，通常是例外自己的訊息

    Returns:
        the text with each URL's path, query and fragment replaced by ``/…``
        每個網址的路徑、查詢字串、片段都換成 ``/…`` 的文字
    """
    return _URL_TAIL.sub(r"\1/…", text)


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
