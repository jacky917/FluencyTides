"""Errors of speech synthesis, with one error code per kind of failure.

語音合成的錯誤，每一種失敗各有一個錯誤代碼。

A failed request to an engine is a :class:`TTSEngineError`, the ``TTS`` service of the shared outbound layer: its
error code is ``TTS_<KIND>`` (``TTS_UNREACHABLE``), built by
:class:`~app.core.exceptions.outbound.OutboundError` from :class:`~app.core.exceptions.failure_kind.FailureKind`.
The other errors here (no voice for the card, no text) are not outbound failures and keep their own codes.

向引擎的請求失敗是 ``TTSEngineError``，也就是共用對外請求層裡的 ``TTS`` 服務：錯誤代碼是 ``TTS_<類型>``
（``TTS_UNREACHABLE``），由 ``OutboundError`` 依 ``FailureKind`` 組成。這裡其他的錯誤（卡片沒有角色可念、沒有
文字）不是對外請求的失敗，用自己的代碼。
"""

from types import MappingProxyType

from app.core.exceptions.base import FluencyTidesError
from app.core.exceptions.failure_kind import FailureKind
from app.core.exceptions.outbound import OutboundError

#: The HTTP status the API answers with for each kind (read-only; covers every kind).
#: API 對每種類型回應的 HTTP 狀態碼（唯讀；涵蓋每一種類型）。
HTTP_STATUS = MappingProxyType({
    FailureKind.UNREACHABLE: 503,
    FailureKind.TIMEOUT: 504,
    FailureKind.OUTCOME_UNKNOWN: 503,
    FailureKind.RATE_LIMITED: 429,
    FailureKind.QUOTA: 429,
    FailureKind.CONFIG: 503,
    FailureKind.REJECTED: 422,
    FailureKind.UPSTREAM: 502,
})
if set(HTTP_STATUS) != set(FailureKind):  # pragma: no cover - a programming error caught at import
    raise RuntimeError("HTTP_STATUS 要涵蓋每一種 FailureKind")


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


class TTSEngineError(OutboundError, TTSError):
    """A request to a speech engine failed: the service root of ``TTS`` in the shared outbound layer.

    向語音引擎的請求失敗：共用對外請求層裡 ``TTS`` 的服務根類別。

    It is both an :class:`~app.core.exceptions.outbound.OutboundError` (so ``call()`` raises it and code that reads
    ``kind`` and ``retryable`` understands it) and a :class:`TTSError` (so ``except TTSError`` still covers every
    TTS failure). Build it with ``kind=``; the kind decides ``error_code`` (``TTS_<KIND>``) and ``status_code``
    (:data:`HTTP_STATUS`).

    它同時是 ``OutboundError``（``call()`` 拋的就是它，讀 ``kind``、``retryable`` 的程式看得懂）與 ``TTSError``
    （``except TTSError`` 仍涵蓋所有 TTS 失敗）。建立時給 ``kind=``；類型決定 ``error_code``（``TTS_<類型>``）與
    ``status_code``（``HTTP_STATUS``）。

    Attributes:
        engine_id: the engine that failed, or ``None`` when not known yet
            失敗的引擎；還不知道時為 ``None``
    """

    service = "TTS"
    error_code = "TTS_ERROR"
    status_code = 502

    def __init__(self, message: str, *, kind: FailureKind | None = None, engine_id: str | None = None) -> None:
        """Create the error.

        建立錯誤。

        Args:
            message: the user-facing message
                給使用者看的訊息
            kind: why it failed; ``None`` only for a failure nobody classified
                失敗的原因；只有沒人分類的失敗才是 ``None``
            engine_id: the engine that failed
                失敗的引擎
        """
        super().__init__(message, kind=kind)
        self.engine_id = engine_id
        if self.kind is not None:
            self.status_code = HTTP_STATUS[self.kind]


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
