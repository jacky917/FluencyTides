"""失敗類型、錯誤類別與錯誤代碼的測試。

Tests for failure kinds, the LLM error classes and their codes, and for how
they reach the error response. Carried over from the FluencyTides backend,
keeping the cases that concern the LLM service (the backend's copy also
covers AnkiConnect and speech-to-text). The backend rebuilds these very
classes from ``error_code`` / ``kind`` / ``message``, so the table here is
the wire contract.
"""

import re

import pytest
from fastapi.testclient import TestClient

from app.errors import (
    FailureKind,
    InfrastructureBaseError,
    LLMQuotaError,
    LLMRefusalError,
    LLMRetryExhaustedError,
    LLMServiceError,
    LLMServiceUnavailableError,
    OutboundError,
    ServiceBaseError,
)
from app.errors.api import ApiError
from app.main import create_app

RETRYABLE = {FailureKind.UNREACHABLE, FailureKind.TIMEOUT, FailureKind.RATE_LIMITED, FailureKind.UPSTREAM}

#: 代表特定類型的子類別：類型 → 類別；沒列的類型用基底類別
SPECIFIC = {
    FailureKind.QUOTA: LLMQuotaError,
    FailureKind.RATE_LIMITED: LLMQuotaError,
    FailureKind.UPSTREAM: LLMServiceUnavailableError,
}


@pytest.mark.parametrize("kind", list(FailureKind))
def test_only_kinds_that_can_get_better_are_retryable(kind):
    assert kind.retryable is (kind in RETRYABLE)


@pytest.mark.parametrize("kind", list(FailureKind))
def test_there_is_a_code_for_every_kind(kind):
    """代碼照規則產生：LLM_{類型}；類別和類型不會對不上。"""
    error = LLMServiceError.of(kind, "msg")
    assert error.error_code == f"LLM_{kind.upper()}"
    assert error.kind is kind and error.retryable is kind.retryable
    assert type(error) is SPECIFIC.get(kind, LLMServiceError)
    assert isinstance(error, InfrastructureBaseError) and error.status_code == 502 and error.message == "msg"


def test_of_on_a_subclass_stays_within_that_subclass():
    """從哪個類別呼叫 of()，就在那個類別底下找；找不到就是它自己。"""
    assert type(LLMQuotaError.of(FailureKind.RATE_LIMITED, "m")) is LLMQuotaError
    assert type(LLMServiceError.of(FailureKind.RATE_LIMITED, "m")) is LLMQuotaError


@pytest.mark.parametrize(
    ("build", "fragment"),
    [
        (lambda: LLMServiceError("m", kind=FailureKind.QUOTA), "請用 LLMServiceError.of() 建立"),
        (lambda: LLMQuotaError("m", kind=FailureKind.CONFIG), "不代表 config"),
        (lambda: LLMRefusalError("m", kind=FailureKind.REJECTED), "是內容問題"),
    ],
)
def test_class_and_kind_that_disagree_are_refused(build, fragment):
    """類別和類型對不上：直接建立會拋 ValueError，要用 of()。"""
    with pytest.raises(ValueError, match=re.escape(fragment)):
        build()


def test_rewrap_keeps_the_kind():
    """補脈絡時沿用原本的類型；原本沒有類型就是一般的錯誤。"""
    original = LLMServiceError.of(FailureKind.QUOTA, "額度用完 (Quota)")
    rewrapped = LLMServiceError.rewrap(original, "用途 x：額度用完 (Quota)")
    assert type(rewrapped) is LLMQuotaError and rewrapped.kind is FailureKind.QUOTA
    assert LLMServiceError.rewrap(LLMServiceError("m"), "n").kind is None


@pytest.mark.parametrize(
    ("error", "code", "kind", "retryable"),
    [
        # 沒有分類：後備代碼，類型與能不能再試都不知道
        (LLMServiceError("m"), "LLM_SERVICE_ERROR", None, None),
        # 代表特定類型的類別：不給類型時用預設
        (LLMQuotaError("m"), "LLM_QUOTA", FailureKind.QUOTA, False),
        (LLMServiceUnavailableError("m"), "LLM_UPSTREAM", FailureKind.UPSTREAM, True),
        # 內容問題：沒有類型，但說得出再試有沒有用
        (LLMRefusalError("m"), "LLM_REFUSAL", None, False),
        (LLMRetryExhaustedError("m"), "LLM_RETRY_EXHAUSTED", None, True),
    ],
)
def test_codes_without_an_explicit_kind(error, code, kind, retryable):
    assert (error.error_code, error.kind, error.retryable) == (code, kind, retryable)
    assert isinstance(error, LLMServiceError) and error.status_code == 502


def test_class_level_code_is_the_fallback():
    """類別層級讀 error_code 仍是字串（後備代碼）。"""
    assert LLMServiceError.error_code == "LLM_SERVICE_ERROR"


def test_service_errors_are_outbound_errors():
    assert issubclass(LLMServiceError, OutboundError) and issubclass(OutboundError, ServiceBaseError)


def _client() -> TestClient:
    """加一條會拋出指定錯誤的路由，經服務真正的錯誤處理回應。A route that raises, answered by the real handlers."""
    app = create_app()

    @app.get("/boom/{which}")
    async def boom(which: str):
        raise {
            "config": LLMServiceError.of(FailureKind.CONFIG, "金鑰有誤"),
            "quota": LLMQuotaError("LLM API 回報額度 (Quota)"),
            "rate": LLMServiceError.of(FailureKind.RATE_LIMITED, "太頻繁 (Quota)"),
            "upstream": LLMServiceUnavailableError("服務不可用"),
            "timeout": LLMServiceError.of(FailureKind.TIMEOUT, "逾時"),
            "refusal": LLMRefusalError("拒答 PROHIBITED_CONTENT"),
            "exhausted": LLMRetryExhaustedError("LLM API 在所有重試後仍回傳空內容"),
            "unclassified": LLMServiceError("沒有分類"),
            "forbidden": ApiError.forbidden("不能用"),
            "too-large": ApiError.rejected("太大", status_code=413),
        }[which]

    return TestClient(app)


@pytest.mark.parametrize(
    ("which", "status", "code", "kind", "retryable"),
    [
        ("config", 502, "LLM_CONFIG", "config", False),
        ("quota", 502, "LLM_QUOTA", "quota", False),
        ("rate", 502, "LLM_RATE_LIMITED", "rate_limited", True),
        ("upstream", 502, "LLM_UPSTREAM", "upstream", True),
        ("timeout", 502, "LLM_TIMEOUT", "timeout", True),
        ("refusal", 502, "LLM_REFUSAL", None, False),
        ("exhausted", 502, "LLM_RETRY_EXHAUSTED", None, True),
        ("unclassified", 502, "LLM_SERVICE_ERROR", None, None),
        # API 層擋下的請求：格式相同，狀態碼各自不同
        ("forbidden", 403, "LLM_CONFIG", "config", False),
        ("too-large", 413, "LLM_REJECTED", "rejected", False),
    ],
)
def test_error_response_carries_code_kind_and_retryable(which, status, code, kind, retryable):
    """錯誤經全域 handler 回應：代碼、類型、能不能再試都原樣出現，訊息不改寫。"""
    response = _client().get(f"/boom/{which}")
    assert response.status_code == status
    body = response.json()
    assert (body["error_code"], body["kind"], body["retryable"]) == (code, kind, retryable)
    assert body["message"] and body["details"] is None


def test_message_reaches_the_response_unchanged():
    """訊息原樣傳回：呼叫端依賴其中的字串（Quota、跳句的識別字串、PROHIBITED_CONTENT）。"""
    client = _client()
    assert client.get("/boom/quota").json()["message"] == "LLM API 回報額度 (Quota)"
    assert client.get("/boom/exhausted").json()["message"] == "LLM API 在所有重試後仍回傳空內容"
    assert client.get("/boom/refusal").json()["message"] == "拒答 PROHIBITED_CONTENT"
