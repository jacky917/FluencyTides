"""The classifier for clients written directly on httpx.

直接用 httpx 寫的客戶端的分類器。

Used by the AnkiConnect client and any other hand-written HTTP client. The detail it produces never holds a URL
beyond the host: httpx puts the full request URL in the text of a status error, and a URL can carry a token.

AnkiConnect 客戶端與其他手寫的 HTTP 客戶端用它。它產生的說明裡，網址最多只到主機名：httpx 會把完整的請求網址放進
狀態碼錯誤的文字，而網址裡可能有 token。
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx

from app.core.exceptions.outbound import FailureKind
from app.infrastructure.outbound.failure import Failure, describe_exception

#: Status codes that mean the request is set up wrong: bad credentials, no permission, wrong URL.
#: 表示請求本身設定有誤的狀態碼：憑證錯、沒有權限、網址不對。
_CONFIG_STATUSES = frozenset({401, 403, 404, 407})


def classify_httpx(error: BaseException) -> Failure | None:
    """Describe an httpx exception as a failure; ``None`` for anything that is not an httpx error.

    把 httpx 的例外描述成失敗；不是 httpx 的錯誤時為 ``None``。

    Args:
        error: the exception an httpx request raised
            httpx 請求拋出的例外

    Returns:
        the failure, or ``None`` when the exception is not httpx's (it then propagates unchanged)
        失敗描述；例外不是 httpx 的時為 ``None``（之後原樣往外拋）
    """
    if isinstance(error, httpx.HTTPStatusError):
        return _from_status(error.response)
    if isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout)):
        # 連線沒有建立：請求一定沒送到
        # The connection was never made, so the request never arrived.
        return Failure(FailureKind.UNREACHABLE, describe_exception(error))
    if isinstance(error, httpx.PoolTimeout):
        # 等不到連線池的空位：請求還沒送
        # No free connection in the pool: the request was not sent.
        return Failure(FailureKind.TIMEOUT, describe_exception(error))
    if isinstance(error, httpx.TimeoutException):
        return Failure(FailureKind.TIMEOUT, describe_exception(error), may_have_run=True)
    if isinstance(error, (httpx.UnsupportedProtocol, httpx.ProxyError, httpx.TooManyRedirects)):
        # 網址的協定不對、代理設定錯、一直被轉址：再送也一樣
        # A wrong scheme, a bad proxy setting, an endless redirect: sending again changes nothing.
        return Failure(FailureKind.CONFIG, describe_exception(error))
    if isinstance(error, httpx.RequestError):
        # 讀寫中斷、協定錯誤、內容解不開：連線建立之後才出事，對方可能已經執行
        # A broken read or write, a protocol error, undecodable content: the connection existed, so the
        # service may have carried the request out.
        return Failure(FailureKind.UPSTREAM, describe_exception(error), may_have_run=True)
    return None


def _from_status(response: httpx.Response) -> Failure:
    """Describe a response with an error status.

    描述一個狀態碼是錯誤的回應。
    """
    status = response.status_code
    detail = f"HTTP {status} {response.reason_phrase}".strip()
    retry_after = parse_retry_after(response.headers.get("retry-after"))
    if status == 429:
        return Failure(FailureKind.RATE_LIMITED, detail, status, retry_after)
    if status in _CONFIG_STATUSES or 300 <= status < 400:
        # 3xx：httpx 預設不跟轉址，多半是被導去登入頁（例如 Cloudflare Access 憑證沒過）
        # 3xx: httpx does not follow redirects by default; usually a redirect to a login page.
        return Failure(FailureKind.CONFIG, detail, status)
    if status == 408 or status >= 500:
        return Failure(FailureKind.UPSTREAM, detail, status, retry_after, may_have_run=True)
    return Failure(FailureKind.REJECTED, detail, status)


def parse_retry_after(value: str | None) -> float | None:
    """Read a ``Retry-After`` header as seconds from now.

    把 ``Retry-After`` 標頭讀成從現在起算的秒數。

    Args:
        value: the header value: a number of seconds or an HTTP date; ``None`` when the header is absent
            標頭的值：秒數或 HTTP 日期；沒有這個標頭時為 ``None``

    Returns:
        the wait in seconds (finite, never negative), or ``None`` when absent or unreadable
        要等的秒數（有限、不會是負數）；沒有或讀不懂時為 ``None``
    """
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        pass
    else:
        # "nan"、"inf" 也轉得成 float：不是能等的秒數
        # "nan" and "inf" parse as floats too, but are not a wait.
        return max(seconds, 0.0) if math.isfinite(seconds) else None
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max((when - datetime.now(timezone.utc)).total_seconds(), 0.0)
