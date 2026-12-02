"""Base module for the error hierarchy of the LLM service.

LLM 服務錯誤類別的基底模組。
"""

from __future__ import annotations

from .failure_kind import FailureKind


class ServiceBaseError(Exception):
    """The top-level base error of the LLM service.

    LLM 服務的頂層錯誤基類。

    Every error the service reports inherits from this class, so the global handler turns them all into the same
    error response.

    服務回報的所有錯誤都繼承這個類別，全域 handler 因此把它們都轉成同一種錯誤回應。

    Attributes:
        error_code: the machine-readable error code string
            機器可讀的錯誤代碼字串
        status_code: the corresponding HTTP status code
            對應的 HTTP 狀態碼
        message: the human-readable error message
            人類可讀的錯誤訊息
    """

    error_code: str = "INTERNAL_ERROR"
    status_code: int = 500

    def __init__(self, message: str) -> None:
        """Create the error with a human-readable message.

        以人類可讀的錯誤訊息建立此錯誤。

        Args:
            message: the human-readable error message
                人類可讀的錯誤訊息
        """
        super().__init__(message)
        self.message = message

    @property
    def kind(self) -> FailureKind | None:
        """The failure kind when a request to a model provider failed; ``None`` for every other error.

        對模型商的請求失敗時的失敗類型；其他錯誤一律是 ``None``。

        :class:`~app.errors.outbound.OutboundError` overrides it.

        :class:`~app.errors.outbound.OutboundError` 會覆寫它。
        """
        return None

    @property
    def retryable(self) -> bool | None:
        """Whether sending the same request again later can succeed; ``None`` when unknown.

        同樣的請求稍後再送有沒有機會成功；不知道時為 ``None``。

        :class:`~app.errors.outbound.OutboundError` overrides it.

        :class:`~app.errors.outbound.OutboundError` 會覆寫它。
        """
        return None


class InfrastructureBaseError(ServiceBaseError):
    """The base error of a failed call to something outside this process.

    呼叫這個行程以外的東西失敗時的基礎錯誤。
    """

    error_code = "INFRASTRUCTURE_ERROR"
    status_code = 502
