"""Errors the API layer answers with a status code other than the error's own.

API 層要用「不是錯誤本身的狀態碼」回應的錯誤。

A failed generation is an :class:`~.llm.LLMServiceError` and is answered with 502. A request the service turns
down before any generation starts (a wrong key, an endpoint this key may not use, a malformed request, an audio
file that is too large) carries the same body format and a status code of its own.

生成失敗是 :class:`~.llm.LLMServiceError`，以 502 回應。還沒開始生成就被服務擋下的請求（key 不對、這把 key 不能用
這個端點、請求格式不對、音檔太大），body 的格式相同，狀態碼各自不同。
"""

from .failure_kind import FailureKind
from .llm import LLMServiceError


class ApiError(Exception):
    """A request turned down by the API layer: an error body plus the status code to send it with.

    被 API 層擋下的請求：錯誤的 body，加上回應要用的狀態碼。

    Attributes:
        status_code: the HTTP status code of the response
            回應的 HTTP 狀態碼
        error: the error whose code, kind and message make up the body
            組成 body 的錯誤（代碼、類型、訊息）
    """

    def __init__(self, status_code: int, error: LLMServiceError) -> None:
        """Create the error from a status code and the error to report.

        以狀態碼與要回報的錯誤建立。

        Args:
            status_code: the HTTP status code of the response
                回應的 HTTP 狀態碼
            error: the error whose code, kind and message make up the body
                組成 body 的錯誤
        """
        super().__init__(error.message)
        self.status_code = status_code
        self.error = error

    @classmethod
    def unauthorized(cls, message: str) -> "ApiError":
        """Create the 401 answer for a missing or wrong API key.

        建立「沒有帶 key 或 key 不對」的 401 回應。

        Args:
            message: the human-readable error message
                人類可讀的錯誤訊息

        Returns:
            the error, with code ``LLM_CONFIG``
            錯誤，代碼為 ``LLM_CONFIG``
        """
        return cls(401, LLMServiceError.of(FailureKind.CONFIG, message))

    @classmethod
    def forbidden(cls, message: str) -> "ApiError":
        """Create the 403 answer for something this API key is not allowed to do.

        建立「這把 key 不能做這件事」的 403 回應。

        Args:
            message: the human-readable error message
                人類可讀的錯誤訊息

        Returns:
            the error, with code ``LLM_CONFIG``
            錯誤，代碼為 ``LLM_CONFIG``
        """
        return cls(403, LLMServiceError.of(FailureKind.CONFIG, message))

    @classmethod
    def rejected(cls, message: str, *, status_code: int = 422) -> "ApiError":
        """Create the answer for a request the service understood and refuses as given.

        建立「服務看懂了，但拒絕這個請求」的回應。

        Args:
            message: the human-readable error message
                人類可讀的錯誤訊息
            status_code: the HTTP status code; 422 for a malformed request, 413 for an oversized upload
                HTTP 狀態碼；格式不對是 422，上傳的檔案太大是 413

        Returns:
            the error, with code ``LLM_REJECTED``
            錯誤，代碼為 ``LLM_REJECTED``
        """
        return cls(status_code, LLMServiceError.of(FailureKind.REJECTED, message))
