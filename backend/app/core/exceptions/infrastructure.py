"""Exception definitions for the infrastructure layer.

基礎設施層 (Infrastructure Layer) 的異常定義。

The errors of outbound services (LLM, AnkiConnect, STT) are :class:`~.outbound.OutboundError` subclasses: each
carries a failure kind, and its code is ``{service}_{KIND}`` when the kind is known. The ``*_SERVICE_ERROR``
codes below are only the fallback for a failure that was not classified.

對外服務（LLM、AnkiConnect、STT）的錯誤是 :class:`~.outbound.OutboundError` 的子類別：各自帶著失敗類型，知道類型
時代碼是 ``{service}_{KIND}``。下面的 ``*_SERVICE_ERROR`` 只是沒有分類時的後備代碼。
"""

from .base import InfrastructureBaseError
from .outbound import FailureKind, OutboundError

__all__ = [
    "InfrastructureBaseError",
    "LLMServiceError",
    "LLMRetryExhaustedError",
    "LLMQuotaError",
    "LLMRefusalError",
    "LLMServiceUnavailableError",
    "AnkiServiceError",
    "AnkiFieldCorruptedError",
    "STTServiceError",
    "AudioEvaluatorUnavailableError",
    "StorageServiceError",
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


class AnkiServiceError(OutboundError):
    """An Anki service error.

    Anki 服務異常。

    Raised when an AnkiConnect API request fails for reasons other than
    duplicate cards or a missing deck.

    當 AnkiConnect API 請求失敗（非重複卡片、非牌組不存在）時拋出。
    """
    service = "ANKI"
    error_code = "ANKI_SERVICE_ERROR"


class AnkiFieldCorruptedError(InfrastructureBaseError):
    """An Anki JSON field corruption error.

    Anki JSON 欄位內容損毀異常。

    Raised when the JSON array stored in a note field cannot be parsed
    (or is not a list), preventing subsequent write operations from
    silently wiping existing data.

    當卡片欄位中儲存的 JSON 陣列無法解析（或非陣列型別）時拋出，
    以阻止後續寫入操作靜默清空既有資料。
    """
    error_code = "ANKI_FIELD_CORRUPTED"


class STTServiceError(OutboundError):
    """A self-hosted STT (Whisper/Speaches) service error.

    自架 STT (Whisper/Speaches) 服務異常。

    Raised when the STT service is unreachable, times out, the model is
    not installed, or the transcription request fails.

    當 STT 服務連線失敗、逾時、模型未安裝或轉錄請求失敗時拋出。
    """
    service = "STT"
    error_code = "STT_SERVICE_ERROR"


class AudioEvaluatorUnavailableError(OutboundError):
    """The error raised when no audio evaluator can be built from the current capability route settings.

    依目前的能力路由設定建不出錄音評分器。

    For example a missing key or server, a missing package, or an invalid strategy. Kept separate
    from failures during evaluation (``LLMServiceError`` / ``STTServiceError``): this is a settings
    problem, fixed by changing the settings (Telegram ``/setconfig`` or the web page's tool settings).

    例如金鑰或伺服器未設定、套件未安裝、策略無效。與評分途中的失敗（``LLMServiceError`` /
    ``STTServiceError``）分開：這是設定問題，改設定（TG ``/setconfig`` 或網頁的工具設定）就能修。
    """
    error_code = "AUDIO_EVALUATOR_UNAVAILABLE"
    status_code = 503
    # 沒有 service：不論類型都用自己的代碼；類型固定是設定問題
    # No service, so it keeps its own code; the kind is always a settings problem.
    kinds = frozenset({FailureKind.CONFIG})
    default_kind = FailureKind.CONFIG


class StorageServiceError(InfrastructureBaseError):
    """An object storage service error.

    物件存儲服務異常。

    Raised when a MinIO operation (upload, download, delete, and so on)
    fails.

    當 MinIO 操作失敗（上傳、下載、刪除等）時拋出。
    """
    error_code = "STORAGE_SERVICE_ERROR"
