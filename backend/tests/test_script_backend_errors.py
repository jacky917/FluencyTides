"""生成腳本怎麼讀後端的失敗回應、決定下一步（outbound_requests_unify 計畫書 P6；分級表以 §10 收尾審查的為準）。

Tests for how the generation scripts read a failed backend response and decide what to do.
"""

import httpx
import pytest

from app.core.exceptions import (
    FailureKind,
    LLMQuotaError,
    LLMRefusalError,
    LLMRetryExhaustedError,
    LLMServiceError,
)
from app.infrastructure.anki.client import AnkiConnectError
from app.schemas.card import ErrorResponse
from scripts.common.backend_errors import grade, read_failure, stop_reason, worth_resending
from scripts.fastapi_client.JP_VerbPair.pipeline_components.backend_api_client import _should_retry_error


def _response(status: int, body: object) -> httpx.Response:
    request = httpx.Request("POST", "http://backend.test/api/v1/verb-pair/generate-child-cards")
    if isinstance(body, str):
        return httpx.Response(status, text=body, request=request)
    return httpx.Response(status, json=body, request=request)


def _from_error(error) -> httpx.Response:
    """後端全域錯誤處理對這個例外會回的內容（和 ``app.main`` 用同一個建構方法，欄位改了這裡會跟著變）。"""
    return _response(error.status_code, ErrorResponse.from_error(error).model_dump(mode="json"))


def _status_error(response: httpx.Response) -> httpx.HTTPStatusError:
    return httpx.HTTPStatusError("failed", request=response.request, response=response)


@pytest.mark.parametrize(
    ("error", "verdict", "resend"),
    [
        # 額度用完、被限速：暫停，不重送
        (LLMQuotaError("Gemini API 額度或速率限制（Quota）: 429 RESOURCE_EXHAUSTED"), "pause", False),
        (LLMServiceError.of(FailureKind.RATE_LIMITED, "LLM API 額度或速率限制（Quota）: HTTP 429"), "pause", True),
        # 內容問題：跳過這一句，不重送
        (LLMRefusalError("LLM API 在所有重試後仍回傳空內容（安全拒答 PROHIBITED_CONTENT）"), "skip", False),
        (LLMRetryExhaustedError("LLM API 在所有重試後仍回傳空內容。"), "skip", True),
        # 設定有誤：每一句都會一樣失敗，中止
        (LLMServiceError.of(FailureKind.CONFIG, "LLM API 設定有誤（HTTP 401）"), "stop", False),
        (AnkiConnectError.of(FailureKind.CONFIG, "AnkiConnect 拒絕連線（HTTP 403）"), "stop", False),
        # Anki 沒開或卡住：每一句都會一樣失敗，而且不是句子的問題，中止（不能一句一句記成失敗）
        (AnkiConnectError.of(FailureKind.UNREACHABLE, "無法連接到 AnkiConnect 伺服器"), "stop", True),
        (AnkiConnectError.of(FailureKind.TIMEOUT, "AnkiConnect 逾時沒有回應"), "stop", True),
        # 建卡送出後中斷：可能已經建好，不能重送、不能記成這一句的失敗、也不能接著做
        (AnkiConnectError.of(FailureKind.OUTCOME_UNKNOWN, "在送出 addNote 之後中斷"), "stop", False),
        # 其他失敗：記失敗、接著做；暫時性的才重送
        (LLMServiceError.of(FailureKind.UPSTREAM, "LLM API 服務端出錯（HTTP 503），共嘗試 3 次"), "server_error", True),
        (LLMServiceError.of(FailureKind.UNREACHABLE, "LLM API 連不上"), "server_error", True),
        (AnkiConnectError.of(FailureKind.UPSTREAM, "AnkiConnect 服務端出錯（HTTP 500）"), "server_error", True),
        (LLMServiceError.of(FailureKind.REJECTED, "LLM API 拒絕了這個請求（HTTP 400: bad schema）"), "server_error", False),
    ],
)
def test_backend_errors_are_graded_by_their_fields(error, verdict, resend):
    response = _from_error(error)
    assert grade(read_failure(response)) == verdict
    assert worth_resending(response) is resend
    assert _should_retry_error(_status_error(response)) is resend


@pytest.mark.parametrize(
    ("error", "says"),
    [
        (AnkiConnectError.of(FailureKind.OUTCOME_UNKNOWN, "在送出 addNote 之後中斷"), "請先到 Anki 確認"),
        (AnkiConnectError.of(FailureKind.UNREACHABLE, "無法連接到 AnkiConnect 伺服器"), "請確認電腦版 Anki 已開啟"),
        (LLMServiceError.of(FailureKind.CONFIG, "LLM API 設定有誤（HTTP 401）"), "請修正設定"),
    ],
    ids=["outcome-unknown", "anki-down", "config"],
)
def test_the_stop_reason_says_what_to_do_first(error, says):
    """中止的三種原因各有各的下一步：只有設定有誤才叫人改設定。"""
    failure = read_failure(_from_error(error))
    assert grade(failure) == "stop"
    reason = stop_reason(failure)
    assert says in reason
    assert ("設定有誤" in reason) == (failure.kind == "config")


def test_a_coded_error_is_not_paused_on_for_a_429_in_its_message():
    """有代碼、又不是額度的錯誤，不能因為訊息裡碰巧有 429 就暫停。"""
    response = _from_error(LLMServiceError.of(FailureKind.UPSTREAM, "上游回 HTTP 500，request id 4290-Quota"))
    assert grade(read_failure(response)) == "server_error"


def test_a_safety_block_inside_another_error_is_still_skipped():
    """中轉站把安全封鎖回成一般的 400：訊息裡有 PROHIBITED_CONTENT，仍然是要跳過的句子。"""
    response = _from_error(LLMServiceError.of(FailureKind.REJECTED, "LLM API 拒絕了這個請求（HTTP 400: PROHIBITED_CONTENT）"))
    assert grade(read_failure(response)) == "skip"


@pytest.mark.parametrize(
    ("status", "body", "verdict"),
    [
        # 沒有錯誤代碼的回應（代理的錯誤頁、還沒有這些欄位的舊後端）：照舊看訊息裡的字
        (502, "<html>429 Too Many Requests</html>", "pause"),
        (502, {"message": "Quota exceeded"}, "pause"),
        (502, {"message": "LLM API 在所有重試後仍回傳空內容。"}, "skip"),
        (502, "<html>Bad Gateway</html>", "server_error"),
        (504, "", "server_error"),
        (400, {"detail": "bad request"}, "unexpected"),
        (404, "Not Found", "unexpected"),
    ],
)
def test_replies_without_error_fields_fall_back_to_the_text(status, body, verdict):
    failure = read_failure(_response(status, body))
    assert (failure.error_code, failure.kind, failure.retryable) == (None, None, None)
    assert grade(failure) == verdict


def test_read_failure_ignores_fields_of_the_wrong_type():
    failure = read_failure(_response(502, {"error_code": 5, "kind": ["quota"], "retryable": "no"}))
    assert (failure.error_code, failure.kind, failure.retryable) == (None, None, None)
    assert read_failure(_response(502, ["not", "an", "object"])).error_code is None


@pytest.mark.parametrize(
    ("status", "body", "resend"),
    [
        # 閘道類的狀態碼、後端沒說能不能再試（代理自己的錯誤頁）：重送
        (502, "<html>Bad Gateway</html>", True),
        (503, "", True),
        (504, {"message": "timeout"}, True),
        # 不是閘道類的狀態碼：不重送
        (500, {"error_code": "INTERNAL_ERROR", "message": "m"}, False),
        (422, {"error_code": "CLOZE_POSITIONING_FAILED", "message": "m"}, False),
        (409, {"error_code": "DUPLICATE_CARD", "message": "m"}, False),
    ],
)
def test_only_gateway_statuses_are_resent(status, body, resend):
    assert worth_resending(_response(status, body)) is resend


@pytest.mark.parametrize(
    ("error", "resend"),
    [
        # 連不上後端：請求沒送到，重送安全
        (httpx.ConnectError("refused"), True),
        (httpx.ConnectTimeout("timed out"), True),
        # 送出之後才逾時或中斷：這個請求會建卡，後端可能還在處理，不重送
        (httpx.ReadTimeout("slow"), False),
        (httpx.ReadError("reset"), False),
        (ValueError("not a transport error"), False),
    ],
)
def test_transport_errors(error, resend):
    assert _should_retry_error(error) is resend
