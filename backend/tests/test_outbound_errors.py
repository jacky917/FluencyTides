"""失敗類型、對外服務的錯誤類別與錯誤代碼的測試（outbound_requests_unify 計畫書 §4.2、§4.3、§4.10）。

Tests for failure kinds, outbound error classes and their codes.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.exceptions import (
    AnkiServiceError,
    AudioEvaluatorUnavailableError,
    DuplicateCardError,
    FailureKind,
    FluencyTidesError,
    InfrastructureBaseError,
    LLMQuotaError,
    LLMRefusalError,
    LLMRetryExhaustedError,
    LLMServiceError,
    LLMServiceUnavailableError,
    OutboundError,
    STTServiceError,
)
from app.infrastructure.anki.client import AnkiActionError, AnkiConnectError, AnkiConnectTimeoutError

RETRYABLE = {FailureKind.UNREACHABLE, FailureKind.TIMEOUT, FailureKind.RATE_LIMITED, FailureKind.UPSTREAM}

#: 每個服務的基底類別與代碼前綴
SERVICES = [(LLMServiceError, "LLM"), (AnkiConnectError, "ANKI"), (STTServiceError, "STT")]

#: 代表特定類型的子類別：(服務基底, 類型) → 類別；沒列的組合用基底類別
SPECIFIC = {
    (LLMServiceError, FailureKind.QUOTA): LLMQuotaError,
    (LLMServiceError, FailureKind.RATE_LIMITED): LLMQuotaError,
    (LLMServiceError, FailureKind.UPSTREAM): LLMServiceUnavailableError,
    (AnkiConnectError, FailureKind.TIMEOUT): AnkiConnectTimeoutError,
    (AnkiConnectError, FailureKind.REJECTED): AnkiActionError,
}


@pytest.mark.parametrize("kind", list(FailureKind))
def test_only_kinds_that_can_get_better_are_retryable(kind):
    assert kind.retryable is (kind in RETRYABLE)


@pytest.mark.parametrize(("base", "prefix"), SERVICES)
@pytest.mark.parametrize("kind", list(FailureKind))
def test_every_service_has_a_code_for_every_kind(base, prefix, kind):
    """代碼照規則產生：{服務}_{類型}；類別和類型不會對不上。"""
    error = base.of(kind, "msg")
    assert error.error_code == f"{prefix}_{kind.upper()}"
    assert error.kind is kind and error.retryable is kind.retryable
    assert type(error) is SPECIFIC.get((base, kind), base)
    assert isinstance(error, InfrastructureBaseError) and error.status_code == 502 and error.message == "msg"


def test_of_on_a_subclass_stays_within_that_subclass():
    """從哪個類別呼叫 of()，就在那個類別底下找；找不到就是它自己。"""
    assert type(AnkiConnectError.of(FailureKind.TIMEOUT, "m")) is AnkiConnectTimeoutError
    assert type(AnkiServiceError.of(FailureKind.TIMEOUT, "m")) is AnkiConnectTimeoutError
    assert type(LLMQuotaError.of(FailureKind.RATE_LIMITED, "m")) is LLMQuotaError


@pytest.mark.parametrize(
    ("error", "code", "kind", "retryable"),
    [
        # 沒有分類：後備代碼，類型與能不能再試都不知道
        (LLMServiceError("m"), "LLM_SERVICE_ERROR", None, None),
        (AnkiConnectError("m"), "ANKI_SERVICE_ERROR", None, None),
        (STTServiceError("m"), "STT_SERVICE_ERROR", None, None),
        # 代表特定類型的類別：不給類型時用預設
        (LLMQuotaError("m"), "LLM_QUOTA", FailureKind.QUOTA, False),
        (LLMServiceUnavailableError("m"), "LLM_UPSTREAM", FailureKind.UPSTREAM, True),
        (AnkiConnectTimeoutError("m"), "ANKI_TIMEOUT", FailureKind.TIMEOUT, True),
        (AnkiActionError("m"), "ANKI_REJECTED", FailureKind.REJECTED, False),
        # 內容問題：沒有類型，但說得出再試有沒有用
        (LLMRefusalError("m"), "LLM_REFUSAL", None, False),
        (LLMRetryExhaustedError("m"), "LLM_RETRY_EXHAUSTED", None, True),
        # 沒有服務前綴：不論類型都用自己的代碼
        (AudioEvaluatorUnavailableError("m"), "AUDIO_EVALUATOR_UNAVAILABLE", FailureKind.CONFIG, False),
    ],
)
def test_codes_without_an_explicit_kind(error, code, kind, retryable):
    assert (error.error_code, error.kind, error.retryable) == (code, kind, retryable)


def test_class_level_code_is_the_fallback():
    """類別層級讀 error_code 仍是字串（後備代碼）。"""
    assert LLMServiceError.error_code == "LLM_SERVICE_ERROR"
    assert AnkiConnectError.error_code == "ANKI_SERVICE_ERROR"


def test_sync_issue_survives_alongside_the_kind():
    error = AnkiActionError("Sync status 2 not one of [0, 1]")
    assert error.sync_issue == "full_sync" and error.kind is FailureKind.REJECTED
    assert "AnkiConnect sync status=2" in error.message


def _client() -> TestClient:
    from app.main import fluencytides_error_handler

    app = FastAPI()
    app.add_exception_handler(FluencyTidesError, fluencytides_error_handler)

    @app.get("/boom/{which}")
    async def boom(which: str):
        raise {
            "config": LLMServiceError.of(FailureKind.CONFIG, "金鑰有誤"),
            "unknown": AnkiConnectError.of(FailureKind.OUTCOME_UNKNOWN, "不確定"),
            "refusal": LLMRefusalError("拒答"),
            "unclassified": STTServiceError("沒有分類"),
            "business": DuplicateCardError("重複"),
        }[which]

    return TestClient(app)


@pytest.mark.parametrize(
    ("which", "status", "code", "kind", "retryable"),
    [
        ("config", 502, "LLM_CONFIG", "config", False),
        ("unknown", 502, "ANKI_OUTCOME_UNKNOWN", "outcome_unknown", False),
        ("refusal", 502, "LLM_REFUSAL", None, False),
        ("unclassified", 502, "STT_SERVICE_ERROR", None, None),
        # 業務錯誤：兩個欄位都是 null
        ("business", 409, "DUPLICATE_CARD", None, None),
    ],
)
def test_error_response_carries_kind_and_retryable(which, status, code, kind, retryable):
    response = _client().get(f"/boom/{which}")
    assert response.status_code == status
    body = response.json()
    assert (body["error_code"], body["kind"], body["retryable"]) == (code, kind, retryable)
    assert body["message"]


def test_service_errors_are_outbound_errors():
    assert issubclass(LLMServiceError, OutboundError) and issubclass(AnkiConnectError, OutboundError)
