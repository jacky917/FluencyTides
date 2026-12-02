"""The error classes of the LLM service.

LLM 服務的錯誤類別。
"""

from .base import InfrastructureBaseError, ServiceBaseError
from .failure_kind import FailureKind
from .llm import (
    LLMQuotaError,
    LLMRefusalError,
    LLMRetryExhaustedError,
    LLMServiceError,
    LLMServiceUnavailableError,
)
from .outbound import OutboundError

__all__ = [
    "FailureKind",
    "InfrastructureBaseError",
    "LLMQuotaError",
    "LLMRefusalError",
    "LLMRetryExhaustedError",
    "LLMServiceError",
    "LLMServiceUnavailableError",
    "OutboundError",
    "ServiceBaseError",
]
