"""Base module for the unified FluencyTides exception hierarchy.

FluencyTides 統一異常類別基底模組。
"""

from __future__ import annotations

from .failure_kind import FailureKind


class FluencyTidesError(Exception):
    """The top-level base exception for the FluencyTides project.

    FluencyTides 專案頂層異常基類。

    All business-related exceptions inherit from this class so the global
    exception handler can catch them uniformly and format the response.

    所有業務相關異常均繼承此類別，確保全域 Exception Handler
    能統一捕獲並格式化回應。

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
        """The failure kind when a service the backend calls failed; ``None`` for every other error.

        後端呼叫的服務失敗時的失敗類型；其他錯誤一律是 ``None``。

        Every project error answers this, so code that reports an error (the global handler, the create draft,
        the bot's messages) reads it without checking the class first.
        :class:`~app.core.exceptions.outbound.OutboundError` overrides it.

        專案裡的每個錯誤都回答得出這個問題，所以回報錯誤的程式（全域 handler、建卡草稿、bot 的訊息）直接讀，
        不必先看類別。:class:`~app.core.exceptions.outbound.OutboundError` 會覆寫它。
        """
        return None

    @property
    def retryable(self) -> bool | None:
        """Whether sending the same request again later can succeed; ``None`` when unknown.

        同樣的請求稍後再送有沒有機會成功；不知道時為 ``None``。

        ``None`` for every error that is not an outbound failure.
        :class:`~app.core.exceptions.outbound.OutboundError` overrides it.

        不是對外請求失敗的錯誤一律是 ``None``。:class:`~app.core.exceptions.outbound.OutboundError` 會覆寫它。
        """
        return None


class InfrastructureBaseError(FluencyTidesError):
    """The base error for the infrastructure layer.

    基礎設施層的基礎錯誤。
    """
    error_code = "INFRASTRUCTURE_ERROR"
    status_code = 502
