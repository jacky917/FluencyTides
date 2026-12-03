"""The classifier for clients built on the google-genai SDK.

以 google-genai SDK 寫的客戶端的分類器。

Used by the native Gemini LLM client and the Gemini recording evaluator. The SDK sends requests through aiohttp
when it is installed (as in production) and through httpx otherwise, so both families of transport errors are
recognised.

Gemini 原生 LLM 客戶端與 Gemini 錄音評分器用它。SDK 在裝了 aiohttp 時（正式環境即此）走 aiohttp，否則走 httpx，
所以兩邊的傳輸錯誤都要認得。

About the SDK's own retries: its tenacity retry is off by default, but the aiohttp path retries connection errors
once by itself (after a random 1–10 second wait) and that cannot be turned off; the shared call layer's retries
stack on top of that one.

關於 SDK 自己的重試：tenacity 重試預設關閉，但 aiohttp 路徑對連線錯誤另有一次內建重試（先等隨機 1–10 秒），關不
掉；共用呼叫層的重試疊在它之上。
"""

from __future__ import annotations

import aiohttp
from google.genai import errors

from app.errors.outbound import FailureKind
from app.outbound.failure import Failure, describe_exception
from app.outbound.httpx_errors import classify_httpx

#: The longest API error message kept: a proxy's HTML error page arrives as the whole page.
#: API 錯誤說明最多留多長：代理回 HTML 錯誤頁時 message 是整頁內容。
ERROR_MESSAGE_LIMIT = 500

#: What to check for each status that means a settings problem.
#: 每個代表設定問題的狀態碼該檢查什麼。
_CONFIG_HINTS: dict[int, str] = {
    401: "請檢查這個端點的 LLM_ENDPOINTS__<ID>__API_KEY 是否有效",
    403: "請檢查這個端點的 LLM_ENDPOINTS__<ID>__API_KEY 的權限，或專案是否已啟用 Generative Language API",
    404: "模型不存在，請檢查請求或預設模型指定的模型名，以及這個端點的 MODELS 白名單",
}

#: The hint for a 400 that is not about the key.
#: 和金鑰無關的 400 的提示。
_REJECTED_HINT = "請求被拒，多半是 schema 或參數不被接受"

#: Gemini reports an invalid or expired key as 400, not 401; it is recognised by ErrorInfo.reason.
#: Gemini 對無效或過期的金鑰回 400 而不是 401，要從 details 的 ErrorInfo.reason 認。
_API_KEY_ERROR_REASONS: frozenset[str] = frozenset({"API_KEY_INVALID", "API_KEY_EXPIRED"})

#: aiohttp errors that are deterministic although they belong to the connection family: a wrong proxy setting, a
#: failed SSL or certificate check (a company MITM proxy, for example), a fingerprint mismatch (a security
#: signal that must not be retried away).
#: 同屬 aiohttp 連線類、但是確定性的錯誤：代理設定錯、SSL 或憑證驗證失敗（例如公司的 MITM 代理）、憑證指紋不符
#: （安全訊號，更不該被重試掉）。
_AIOHTTP_CONFIG_ERRORS: tuple[type[BaseException], ...] = (
    aiohttp.ClientProxyConnectionError,
    aiohttp.ClientSSLError,
    aiohttp.ServerFingerprintMismatch,
)


def classify_genai(error: BaseException) -> Failure | None:
    """Describe a google-genai exception as a failure; ``None`` for anything else.

    把 google-genai 的例外描述成失敗；其他例外為 ``None``。

    A 429 is always ``QUOTA`` and so is never retried: when the quota or the per-minute rate is exhausted, a
    backoff of seconds cannot outlast the quota window (plan §9 D2).

    429 一律是 ``QUOTA``，所以不會重試：額度或每分鐘速率用完時，秒級的退避撐不過配額窗口（計畫書 §9 D2）。

    Args:
        error: the exception an SDK call raised
            SDK 呼叫拋出的例外

    Returns:
        the failure, or ``None`` when the exception is not the SDK's API error, a transport error of either
        backend, or a built-in connection or timeout error (it then propagates unchanged)
        失敗描述；例外不是 SDK 的 API 錯誤、兩種傳輸層的錯誤、或內建的連線與逾時錯誤時為 ``None``（之後原樣往外拋）
    """
    if isinstance(error, errors.APIError):
        return _from_api_error(error)
    if isinstance(error, _AIOHTTP_CONFIG_ERRORS):
        return Failure(FailureKind.CONFIG, describe_exception(error))
    if isinstance(error, aiohttp.ClientConnectorError):
        # 連線沒有建立：請求一定沒送到
        # The connection was never made, so the request never arrived.
        return Failure(FailureKind.UNREACHABLE, describe_exception(error))
    if isinstance(error, TimeoutError):
        # 含 aiohttp.ServerTimeoutError（它同時是 TimeoutError 與連線類的子類別）
        # Includes aiohttp.ServerTimeoutError, a subclass of both TimeoutError and the connection family.
        return Failure(FailureKind.TIMEOUT, describe_exception(error), may_have_run=True)
    if isinstance(error, (aiohttp.ClientConnectionError, aiohttp.ClientPayloadError)):
        return Failure(FailureKind.UPSTREAM, describe_exception(error), may_have_run=True)
    if isinstance(error, (ConnectionRefusedError,)):
        return Failure(FailureKind.UNREACHABLE, describe_exception(error))
    if isinstance(error, ConnectionError):
        return Failure(FailureKind.UPSTREAM, describe_exception(error), may_have_run=True)
    return classify_httpx(error)


def api_error_summary(error: errors.APIError) -> str:
    """Return a compact description of an APIError: status code, status name, and the human-readable message.

    APIError 的精簡描述：狀態碼、狀態名、人看的訊息。

    ``str(error)`` is deliberately not used: it embeds the whole response JSON, and the generation scripts grade
    by substring matching (``"429"`` / ``"PROHIBITED_CONTENT"``), so these strings appearing by chance in the
    details would cause misjudgments. The message is truncated to :data:`ERROR_MESSAGE_LIMIT` characters.

    刻意不用 ``str(error)``：它會嵌入整包回應 JSON，而生成腳本以子字串比對分級（``"429"`` /
    ``"PROHIBITED_CONTENT"``），details 裡碰巧出現這些字就會誤判。訊息截斷到 :data:`ERROR_MESSAGE_LIMIT` 字元。

    Args:
        error: the SDK's API error
            SDK 的 API 錯誤

    Returns:
        ``<code> <status>: <message>``
        ``<狀態碼> <狀態名>: <訊息>``
    """
    message = (error.message or "（無訊息）")[:ERROR_MESSAGE_LIMIT]
    return f"{error.code} {error.status or 'UNKNOWN'}: {message}"


def _from_api_error(error: errors.APIError) -> Failure:
    """Describe an API error response.

    描述一個 API 錯誤回應。
    """
    summary = api_error_summary(error)
    code = error.code
    if code == 429:
        return Failure(FailureKind.QUOTA, summary, code)
    if isinstance(error, errors.ServerError) or (isinstance(code, int) and code >= 500):
        return Failure(FailureKind.UPSTREAM, summary, code, may_have_run=True)
    if _has_key_error(error):
        return Failure(FailureKind.CONFIG, f"{summary}（這個端點的 LLM_ENDPOINTS__<ID>__API_KEY 無效或已過期）", code)
    if code in _CONFIG_HINTS:
        return Failure(FailureKind.CONFIG, f"{summary}（{_CONFIG_HINTS[code]}）", code)
    hint = f"（{_REJECTED_HINT}）" if code == 400 else ""
    return Failure(FailureKind.REJECTED, f"{summary}{hint}", code)


def _has_key_error(error: errors.APIError) -> bool:
    """Return whether the details name an invalid or expired API key.

    回傳 details 是否指出 API 金鑰無效或過期。
    """
    body = error.details if isinstance(error.details, dict) else {}
    error_body = body.get("error")
    details = error_body.get("details") if isinstance(error_body, dict) else None
    reasons = {
        item.get("reason") for item in (details if isinstance(details, list) else []) if isinstance(item, dict)
    }
    return bool(reasons & _API_KEY_ERROR_REASONS)
