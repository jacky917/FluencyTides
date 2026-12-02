"""The errors of a failed generation.

生成失敗時的錯誤。

Every one is an :class:`~.outbound.OutboundError`: a failed request carries a failure kind and its code is
``LLM_{KIND}``; a content problem (a refusal, retries used up) has no kind and its own code. The classes, their
codes and the wording they require are the same as in the FluencyTides backend, because the backend rebuilds
these very classes from the error response (``error_code``, ``kind``, ``message``).

每一個都是 :class:`~.outbound.OutboundError`：請求失敗時帶著失敗類型，代碼是 ``LLM_{類型}``；內容問題（拒答、重試
耗盡）沒有類型、有自己的代碼。這些類別、代碼與它們要求的措辭都和 FluencyTides 後端相同，因為後端就是從錯誤回應
（``error_code``、``kind``、``message``）還原出同樣的類別。
"""

from .outbound import FailureKind, OutboundError

__all__ = [
    "LLMServiceError",
    "LLMRetryExhaustedError",
    "LLMQuotaError",
    "LLMRefusalError",
    "LLMServiceUnavailableError",
]


class LLMServiceError(OutboundError):
    """An LLM service error.

    LLM 服務異常。

    Raised when an LLM API request fails, returns empty content, or
    structured-output parsing fails. A failed request carries a failure kind (``LLM_UNREACHABLE``,
    ``LLM_CONFIG`` and so on); the content problems are the subclasses without a kind.

    當 LLM API 請求失敗、回傳空內容、或結構化輸出解析失敗時拋出。請求失敗時帶著失敗類型
    （``LLM_UNREACHABLE``、``LLM_CONFIG`` 等）；內容問題是沒有類型的那幾個子類別。
    """
    service = "LLM"
    error_code = "LLM_SERVICE_ERROR"


class LLMRetryExhaustedError(LLMServiceError):
    """The error raised when every LLM retry still yields no valid output (empty, bad JSON, schema mismatch).

    LLM 重試耗盡仍無合規輸出（空內容 / 壞 JSON / schema 不符）。

    The generation scripts grade by ``error_code``: this one means "record the failure and skip this sentence"
    (``scripts/common/backend_errors.py``). The message must still contain
    ``"LLM API 在所有重試後仍回傳空內容"``: the scripts match that substring too, for a reply that reaches them
    without an error code.

    生成腳本依 ``error_code`` 分級：這個代碼表示「記錄失敗並跳過此句」（``scripts/common/backend_errors.py``）。
    訊息仍須含 ``"LLM API 在所有重試後仍回傳空內容"``：腳本也比對這個子字串，給沒有帶錯誤代碼就到它手上的回應用。
    """
    error_code = "LLM_RETRY_EXHAUSTED"
    # 內容問題，沒有失敗類型；再生成一次有機會合格
    # A content problem with no failure kind; generating again may give a valid result.
    content_retryable = True


class LLMQuotaError(LLMServiceError):
    """The error raised on LLM quota exhaustion or rate limiting (429 / usage limit).

    LLM 額度耗盡或速率限制（429 / usage limit）。

    The message must contain ``"Quota"``: the generation scripts use it to take the "pause for 60
    seconds" path. The kind is ``QUOTA`` (the default) or ``RATE_LIMITED``, so the code is ``LLM_QUOTA`` or
    ``LLM_RATE_LIMITED``.

    訊息須含 ``"Quota"``：生成腳本據此走「暫停 60 秒」路徑。類型是 ``QUOTA``（預設）或 ``RATE_LIMITED``，所以代碼是
    ``LLM_QUOTA`` 或 ``LLM_RATE_LIMITED``。
    """
    error_code = "LLM_QUOTA"
    kinds = frozenset({FailureKind.QUOTA, FailureKind.RATE_LIMITED})
    default_kind = FailureKind.QUOTA


class LLMRefusalError(LLMServiceError):
    """The error raised when the LLM refuses on safety grounds.

    LLM 因安全政策拒答。

    Covers Gemini SAFETY / PROHIBITED_CONTENT and Anthropic refusals. The message must contain both
    ``"PROHIBITED_CONTENT"`` and ``"LLM API 在所有重試後仍回傳空內容"``: the generation scripts skip the
    sentence on this ``error_code``, and match those substrings for a reply without an error code.

    涵蓋 Gemini SAFETY / PROHIBITED_CONTENT、Anthropic refusal。訊息須同時含 ``"PROHIBITED_CONTENT"`` 與
    ``"LLM API 在所有重試後仍回傳空內容"``：生成腳本依這個 ``error_code`` 跳過此句，回應沒有錯誤代碼時則比對
    這兩個子字串。
    """
    error_code = "LLM_REFUSAL"
    # 內容問題，沒有失敗類型；同樣的內容再送一次還是會被拒
    # A content problem with no failure kind; the same content will be refused again.
    content_retryable = False


class LLMServiceUnavailableError(LLMServiceError):
    """The error raised when transient failures persist through every attempt.

    暫時性失敗在所有嘗試後仍未恢復。

    For example the service is unavailable or the CLI exits midway. Kept separate from content
    problems (``LLMRetryExhaustedError``): the message **deliberately does not contain** the
    skip-sentence marker string, because an infrastructure failure should not be recorded by the
    generation scripts as "blocked by safety review". To the scripts this is a 502 that is none of their
    special cases, so they record a plain server failure for the sentence (``scripts/common/backend_errors.py``).

    例如服務端不可用、CLI 中途結束。與內容問題（``LLMRetryExhaustedError``）分開：訊息**刻意不含**
    跳句識別字串，基礎設施故障不該被生成腳本記成「安全審查攔截」。對腳本來說這是不屬於任何特殊情況的 502，
    所以把那一句記成一般的伺服器失敗（``scripts/common/backend_errors.py``）。
    """
    error_code = "LLM_UPSTREAM"
    kinds = frozenset({FailureKind.UPSTREAM})
    default_kind = FailureKind.UPSTREAM
