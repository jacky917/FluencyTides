"""The classifier for clients built on the OpenAI SDK.

以 OpenAI SDK 寫的客戶端的分類器。

In the backend it is used by the Whisper client, the one model the backend still calls itself; the
OpenAI-compatible LLM client and the recording evaluators that used it now live in the LLM service, which has
its own copy (``llm-service/llm_service/app/providers/openai_errors.py``). The SDK's own retries must be off
(``max_retries=0``) wherever this is used: the shared call layer is the only place that retries.

後端只剩 Whisper 客戶端用它（後端唯一還自己呼叫的模型）；以前用它的 OpenAI 相容 LLM 客戶端與錄音評分器已經搬到
LLM 服務，那邊有自己的一份（``llm-service/llm_service/app/providers/openai_errors.py``）。用到它的地方都要關掉 SDK
自己的重試（``max_retries=0``）：只有共用呼叫層可以重試。
"""

from __future__ import annotations

import math

import httpx
import openai

from app.core.exceptions.outbound import FailureKind
from app.infrastructure.outbound.failure import DETAIL_LIMIT, Failure, describe_exception, scrub_urls
from app.infrastructure.outbound.httpx_errors import classify_httpx, parse_retry_after

#: What to check for each status that means a settings problem.
#: 每個代表設定問題的狀態碼該檢查什麼。
_CONFIG_HINTS: dict[int, str] = {
    401: "金鑰無效或沒有設定",
    403: "金鑰沒有權限使用這個模型或端點",
    404: "模型名稱或端點網址不存在",
}

#: The error code or type an OpenAI-style 429 carries when the quota, not the rate, is exhausted.
#: OpenAI 風格的 429 在「額度」而不是「速率」用完時帶的錯誤碼或類型。
_QUOTA_MARKERS = frozenset({"insufficient_quota", "billing_hard_limit_reached"})

#: The status name Google's OpenAI-compatible endpoint puts in the body of a 429. Its body is not OpenAI's shape,
#: so the SDK reads no code or type from it. The native Gemini client (in the LLM service) treats the same 429
#: as a used-up quota, and the two paths must agree.
#: Google 的 OpenAI 相容端點放在 429 回應內容裡的狀態名。它的回應不是 OpenAI 的形狀，SDK 讀不出錯誤碼或類型。
#: Gemini 原生客戶端（在 LLM 服務裡）把同樣的 429 當成額度用完，兩條路要一致。
_GOOGLE_QUOTA_STATUS = "RESOURCE_EXHAUSTED"


def classify_openai(error: BaseException) -> Failure | None:
    """Describe an OpenAI SDK exception as a failure; ``None`` for anything else.

    把 OpenAI SDK 的例外描述成失敗；其他例外為 ``None``。

    Args:
        error: the exception an SDK call raised
            SDK 呼叫拋出的例外

    Returns:
        the failure, or ``None`` when the exception is neither the SDK's request error nor httpx's (it then
        propagates unchanged)
        失敗描述；例外既不是 SDK 的請求錯誤也不是 httpx 的時為 ``None``（之後原樣往外拋）
    """
    if isinstance(error, openai.APIStatusError):
        return _from_status(error)
    if isinstance(error, openai.APIConnectionError):
        # 含 APITimeoutError。SDK 把請求途中的例外都包成這兩個：httpx 的逾時包成 APITimeoutError（連線逾時也是），
        # 其他任何例外包成 APIConnectionError。真正的原因在 __cause__，交給 httpx 的分類器：它分得出「沒送到」
        # （連線被拒、連線逾時）和「送到一半」。
        # This includes APITimeoutError. The SDK wraps whatever a request raises in these two: an httpx timeout
        # (a connect timeout too) becomes APITimeoutError, anything else APIConnectionError. The real reason is
        # the cause, and the httpx classifier tells "never arrived" from "broke midway".
        cause = error.__cause__
        if cause is None:
            if isinstance(error, openai.APITimeoutError):
                return Failure(FailureKind.TIMEOUT, describe_exception(error), may_have_run=True)
            return Failure(FailureKind.UNREACHABLE, describe_exception(error))
        # 原因不是 httpx 的錯誤（SDK 連程式錯誤也會包進來）：不是對外請求的失敗，不重試、原樣往外拋
        # A cause that is not httpx's (the SDK wraps programming errors too) is not an outbound failure: it is
        # not retried and propagates.
        return classify_httpx(cause)
    if isinstance(error, openai.APIResponseValidationError):
        # 回應不是 SDK 認得的格式：多半是中轉站或代理回了自己的頁面
        # The reply is not what the SDK expects: usually a relay's or a proxy's own page.
        return Failure(FailureKind.UPSTREAM, describe_exception(error), may_have_run=True)
    if isinstance(error, openai.APIError):
        return Failure(FailureKind.UPSTREAM, describe_exception(error), may_have_run=True)
    return classify_httpx(error)


def _from_status(error: openai.APIStatusError) -> Failure:
    """Describe an error response.

    描述一個錯誤回應。
    """
    status = error.status_code
    detail = f"HTTP {status}: {_message(error)}"
    retry_after = _retry_after(error.response)
    if status == 429:
        exhausted = bool({str(error.code or ""), str(error.type or "")} & _QUOTA_MARKERS) or (
            _GOOGLE_QUOTA_STATUS in f"{error.body!r}{error.message}"
        )
        kind = FailureKind.QUOTA if exhausted else FailureKind.RATE_LIMITED
        return Failure(kind, detail, status, None if exhausted else retry_after)
    if status in _CONFIG_HINTS:
        return Failure(FailureKind.CONFIG, f"{detail}（{_CONFIG_HINTS[status]}）", status)
    if status in (408, 409) or status >= 500:
        return Failure(FailureKind.UPSTREAM, detail, status, retry_after, may_have_run=True)
    return Failure(FailureKind.REJECTED, detail, status)


def _message(error: openai.APIStatusError) -> str:
    """Return the service's own error message, without the rest of the response body.

    回傳對方自己的錯誤訊息，不含回應內容的其他部分。

    ``str(error)`` embeds the whole body; a relay's HTML error page can be thousands of characters. The body's
    ``message`` field is used when there is one.

    ``str(error)`` 會嵌入整包回應；中轉站回的 HTML 錯誤頁可能有幾千字。回應裡有 ``message`` 欄位就用它。
    """
    body = error.body
    text = body.get("message") if isinstance(body, dict) else None
    if not isinstance(text, str) or not text:
        text = error.message
    return scrub_urls(text)[:DETAIL_LIMIT]


def _retry_after(response: httpx.Response) -> float | None:
    """Read how long the service asks to wait: ``retry-after-ms`` first, then ``retry-after``.

    讀出對方要求等多久：先看 ``retry-after-ms``，再看 ``retry-after``。
    """
    milliseconds = response.headers.get("retry-after-ms")
    if milliseconds:
        try:
            seconds = float(milliseconds) / 1000
        except ValueError:
            pass
        else:
            if math.isfinite(seconds):
                return max(seconds, 0.0)
    return parse_retry_after(response.headers.get("retry-after"))
