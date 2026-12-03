"""The classifier for the Anthropic SDK.

Anthropic SDK 的失敗分類器。

Used by :class:`~app.providers.anthropic_client.AnthropicLLMClient`. The SDK's own retries must be off
(``max_retries=0``) wherever this is used: the shared call layer is the only place that retries.

The ``anthropic`` package (1.x) sends its requests with ``httpx2``, not ``httpx``. The two packages have the same
exception names but unrelated classes, so the transport errors the SDK wraps are told apart here, by the
``httpx2`` classes, and not by the shared ``httpx`` classifier.

給 :class:`~app.providers.anthropic_client.AnthropicLLMClient` 用。用到它的地方都要關掉 SDK 自己的重試
（``max_retries=0``）：只有共用呼叫層可以重試。

``anthropic`` 套件（1.x）用 ``httpx2`` 發請求，不是 ``httpx``。這兩個套件的例外名稱相同，但類別互不相干，所以 SDK
包起來的傳輸層錯誤是在這裡依 ``httpx2`` 的類別分辨，不是交給共用的 ``httpx`` 分類器。
"""

from __future__ import annotations

import anthropic
import httpx2

from app.errors.outbound import FailureKind
from app.outbound.failure import DETAIL_LIMIT, Failure, describe_exception, scrub_urls
from app.outbound.httpx_errors import parse_retry_after

#: What to check for each status that means a settings problem.
#: 每個代表設定問題的狀態碼該檢查什麼。
_CONFIG_HINTS: dict[int, str] = {
    401: "金鑰無效或沒有設定",
    403: "金鑰沒有權限使用這個模型或功能",
    404: "模型名稱不存在，或這把金鑰所屬的組織不能用這個模型",
}

#: What the body of a 429 carries when a monthly spend cap, not the rate, was reached. Waiting a few seconds does
#: not help, so it is a used-up quota.
#: 429 的回應內容在「每月的花費上限」而不是「速率」用完時帶的字樣。等幾秒沒有用，所以算額度用完。
_SPEND_LIMIT_MARKER = "enforced_spend_limit_reached"


def classify_anthropic(error: BaseException) -> Failure | None:
    """Describe an Anthropic SDK exception as a failure; ``None`` for anything else.

    把 Anthropic SDK 的例外描述成失敗；其他例外為 ``None``。

    Args:
        error: the exception an SDK call raised
            SDK 呼叫拋出的例外

    Returns:
        the failure, or ``None`` when the exception is neither the SDK's request error nor ``httpx2``'s (it then
        propagates unchanged)
        失敗描述；例外既不是 SDK 的請求錯誤也不是 ``httpx2`` 的時為 ``None``（之後原樣往外拋）
    """
    if isinstance(error, anthropic.APIStatusError):
        return _from_status(error)
    if isinstance(error, anthropic.APIConnectionError):
        # 含 APITimeoutError。SDK 把請求途中的例外包成這兩個；真正的原因在 __cause__，它分得出「沒送到」
        # （連線被拒、連線逾時）和「送到一半」
        # This includes APITimeoutError. The SDK wraps whatever a request raises in these two; the real reason
        # is the cause, which tells "never arrived" from "broke midway".
        cause = error.__cause__
        if cause is None:
            if isinstance(error, anthropic.APITimeoutError):
                return Failure(FailureKind.TIMEOUT, describe_exception(error), may_have_run=True)
            return Failure(FailureKind.UNREACHABLE, describe_exception(error))
        # 原因不是 httpx2 的錯誤（SDK 連程式錯誤也會包進來）：不是對外請求的失敗，不重試、原樣往外拋
        # A cause that is not httpx2's (the SDK wraps programming errors too) is not an outbound failure.
        return _from_transport(cause)
    if isinstance(error, anthropic.APIError):
        # 含 APIResponseValidationError：回應不是 SDK 認得的格式
        # This includes APIResponseValidationError: a reply the SDK does not recognise.
        return Failure(FailureKind.UPSTREAM, describe_exception(error), may_have_run=True)
    return _from_transport(error)


def _from_transport(error: BaseException) -> Failure | None:
    """Describe an ``httpx2`` exception; ``None`` when it is not one.

    描述一個 ``httpx2`` 的例外；不是的話為 ``None``。

    The mapping is the same as the shared ``httpx`` classifier's.

    對應方式和共用的 ``httpx`` 分類器相同。
    """
    if isinstance(error, (httpx2.ConnectError, httpx2.ConnectTimeout)):
        # 連線沒有建立：請求一定沒送到
        # The connection was never made, so the request never arrived.
        return Failure(FailureKind.UNREACHABLE, describe_exception(error))
    if isinstance(error, httpx2.PoolTimeout):
        # 等不到連線池的空位：請求還沒送
        # No free connection in the pool: the request was not sent.
        return Failure(FailureKind.TIMEOUT, describe_exception(error))
    if isinstance(error, httpx2.TimeoutException):
        return Failure(FailureKind.TIMEOUT, describe_exception(error), may_have_run=True)
    if isinstance(error, (httpx2.UnsupportedProtocol, httpx2.ProxyError, httpx2.TooManyRedirects)):
        # 網址的協定不對、代理設定錯、一直被轉址：再送也一樣
        # A wrong scheme, a bad proxy setting, an endless redirect: sending again changes nothing.
        return Failure(FailureKind.CONFIG, describe_exception(error))
    if isinstance(error, httpx2.RequestError):
        # 讀寫中斷、協定錯誤、內容解不開：連線建立之後才出事，對方可能已經執行
        # A broken read or write, a protocol error, undecodable content: the service may have run the request.
        return Failure(FailureKind.UPSTREAM, describe_exception(error), may_have_run=True)
    return None


def _from_status(error: anthropic.APIStatusError) -> Failure:
    """Describe an error response.

    描述一個錯誤回應。
    """
    status = error.status_code
    detail = f"HTTP {status}: {_message(error)}"
    retry_after = parse_retry_after(error.response.headers.get("retry-after"))
    if status == 429:
        # 花費上限的 429 沒有 retry-after，重試也不會過；其餘的 429 是速率，照對方指定的時間等
        # A spend-cap 429 carries no retry-after and retrying fails; any other 429 is a rate limit.
        exhausted = _SPEND_LIMIT_MARKER in f"{error.body!r}"
        kind = FailureKind.QUOTA if exhausted else FailureKind.RATE_LIMITED
        return Failure(kind, detail, status, None if exhausted else retry_after)
    if status == 402:
        # billing_error：帳務或付款的問題，和額度用完一樣要人處理
        # A billing or payment problem; like a used-up quota, a person has to deal with it.
        return Failure(FailureKind.QUOTA, detail, status)
    if status in _CONFIG_HINTS:
        return Failure(FailureKind.CONFIG, f"{detail}（{_CONFIG_HINTS[status]}）", status)
    if status in (408, 409) or status >= 500:
        # 含 529 overloaded_error
        # This includes 529 overloaded_error.
        return Failure(FailureKind.UPSTREAM, detail, status, retry_after, may_have_run=True)
    return Failure(FailureKind.REJECTED, detail, status)


def _message(error: anthropic.APIStatusError) -> str:
    """Return the API's own error message, without the rest of the response body.

    回傳 API 自己的錯誤訊息，不含回應內容的其他部分。

    The body has the shape ``{"type": "error", "error": {"type": …, "message": …}}``; the inner message is used
    when there is one, with its type in front (``invalid_request_error: …``).

    回應內容的形狀是 ``{"type": "error", "error": {"type": …, "message": …}}``；有內層的 message 就用它，前面
    加上它的 type（``invalid_request_error: …``）。
    """
    body = error.body
    inner = body.get("error") if isinstance(body, dict) else None
    text = inner.get("message") if isinstance(inner, dict) else None
    if isinstance(text, str) and text:
        kind = inner.get("type") if isinstance(inner, dict) else None
        text = f"{kind}: {text}" if isinstance(kind, str) and kind else text
    else:
        text = error.message
    return scrub_urls(text)[:DETAIL_LIMIT]
