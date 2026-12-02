"""後端與 LLM 服務之間的 HTTP 層：認證、錯誤還原、只在連不上時重試。

Tests for the HTTP layer between the backend and the LLM service: the API
key, rebuilding the service's errors as the classes the backend raised
in-process, and the one-layer retry rule (only a request that never arrived
is sent again).
"""

import asyncio
import json
from pathlib import Path
from unittest import mock

import httpx
import pytest

from app.core import exceptions
from app.core.config import settings
from app.core.exceptions import (
    FailureKind,
    LLMQuotaError,
    LLMRefusalError,
    LLMRetryExhaustedError,
    LLMServiceError,
    LLMServiceUnavailableError,
)
from app.infrastructure.llm import service_api
from app.infrastructure.outbound.http import CONNECT_TIMEOUT
from app.schemas.card import ErrorResponse
from tests.fake_llm_service import FakeLLMService, error_response

#: 契約的錯誤案例：服務自己的測試確認「這個錯誤會產生這個回應」，這裡確認反方向
_CASES_FILE = (
    Path(__file__).resolve().parents[2] / "llm-service" / "llm_service" / "docs" / "design" / "error_cases.json"
)
_DOCUMENT = json.loads(_CASES_FILE.read_text(encoding="utf-8"))
_CASES = _DOCUMENT["cases"]


@pytest.fixture
def service():
    with FakeLLMService().installed() as fake:
        yield fake


@pytest.fixture
def sleeps():
    """不實際等待；記下每次等了幾秒。"""
    with mock.patch("asyncio.sleep", new=mock.AsyncMock()) as fake:
        yield fake


def _waited(sleeps) -> list[float]:
    return [call.args[0] for call in sleeps.await_args_list]


def _generate(**kwargs):
    payload = {"endpoint": "yinli", "model": "m1", "system_prompt": "s", "user_prompt": "u", "response_schema": {}}
    return asyncio.run(service_api.generate_structured(payload, **{"read_timeout": 420.0, **kwargs}))


def _raised(call) -> LLMServiceError:
    with pytest.raises(LLMServiceError) as raised:
        call()
    return raised.value


# ----------------------------------------------------------------------
# 契約的錯誤案例：回應 → 例外（Contract cases: answer → error）
# ----------------------------------------------------------------------


@pytest.mark.parametrize("case", _CASES, ids=[case["name"] for case in _CASES])
def test_error_response_becomes_the_same_error_again(case):
    """服務的錯誤回應還原成後端原本就在拋的那個類別：類別、類型、代碼、能不能再試、訊息都一樣。"""
    error = service_api.error_from_response(case["body"])

    assert type(error) is getattr(exceptions, case["error"]["class"])
    assert (error.kind.value if error.kind else None) == case["error"]["kind"]
    assert error.error_code == case["body"]["error_code"]
    assert error.retryable is case["body"]["retryable"]
    assert error.message == case["body"]["message"]


@pytest.mark.parametrize("case", _CASES, ids=[case["name"] for case in _CASES])
def test_backend_answers_its_own_callers_with_the_same_fields(case):
    """還原之後的錯誤再經後端自己的錯誤回應：腳本與前端看到的代碼、類型、能不能再試、訊息，和服務回的相同。"""
    rebuilt = ErrorResponse.from_error(service_api.error_from_response(case["body"])).model_dump(mode="json")

    for field in ("error_code", "message", "kind", "retryable"):
        assert rebuilt[field] == case["body"][field]
    for fragment in case["must_contain"]:
        assert fragment in rebuilt["message"]
    for fragment in case["must_not_contain"]:
        assert fragment not in rebuilt["message"]


@pytest.mark.parametrize("case", _CASES, ids=[case["name"] for case in _CASES])
def test_error_response_over_http_raises_that_error_once(service, sleeps, case):
    """經 HTTP 收到契約的錯誤回應：拋出還原後的錯誤，而且不重送（服務已經重試過了）。"""
    service.queue("/v1/structured", httpx.Response(case["status"], json=case["body"]))

    error = _raised(_generate)

    assert type(error) is getattr(exceptions, case["error"]["class"])
    assert (error.error_code, error.message) == (case["body"]["error_code"], case["body"]["message"])
    assert service.paths() == ["/v1/structured"] and _waited(sleeps) == []


def test_unknown_kind_becomes_an_unclassified_error(caplog):
    """服務比後端新、回了後端不認得的類型：當成沒有分類的失敗，訊息照舊，並留下紀錄。"""
    error = service_api.error_from_response({"error_code": "LLM_NEW_KIND", "message": "新的失敗", "kind": "new_kind"})

    assert type(error) is LLMServiceError and error.kind is None
    assert (error.error_code, error.message) == ("LLM_SERVICE_ERROR", "新的失敗")
    assert "new_kind" in caplog.text


def test_content_codes_win_over_a_kind():
    """內容問題看代碼：拒答與重試耗盡沒有類型，就算 body 多帶了類型也一樣。"""
    refusal = service_api.error_from_response({"error_code": "LLM_REFUSAL", "message": "m", "kind": "rejected"})
    exhausted = service_api.error_from_response({"error_code": "LLM_RETRY_EXHAUSTED", "message": "m", "kind": None})

    assert type(refusal) is LLMRefusalError and refusal.kind is None
    assert type(exhausted) is LLMRetryExhaustedError and exhausted.retryable is True


# ----------------------------------------------------------------------
# 請求怎麼送（How a request is sent）
# ----------------------------------------------------------------------


def test_request_carries_the_api_key_and_goes_to_the_service_url(service):
    body = _generate()

    request = service.requests[0]
    assert str(request.url) == "http://llm-service.test/v1/structured"
    assert request.headers["authorization"] == "Bearer backend-key"
    assert body["model_label"] == "(yinli)m1"


def test_trailing_slash_in_the_url_is_ignored():
    with FakeLLMService().installed(url="http://llm-service.test/ ") as service:
        asyncio.run(service_api.fetch_endpoints())

    assert str(service.requests[0].url) == "http://llm-service.test/v1/endpoints"


def test_generation_waits_as_long_as_the_endpoint_may_take(service):
    """生成的讀取逾時由呼叫端給（端點的上限加餘裕）；連線逾時維持很短。"""
    _generate(read_timeout=1930.0)
    asyncio.run(service_api.fetch_endpoints())

    assert service.timeouts[0] == {"connect": CONNECT_TIMEOUT, "read": 1930.0, "write": 1930.0, "pool": 1930.0}
    assert service.timeouts[1]["read"] == service_api.QUICK_TIMEOUT


@pytest.mark.parametrize(
    ("max_duration", "expected"),
    [(300, 420.0), (1810.0, 1930.0), (None, service_api.FALLBACK_GENERATION_TIMEOUT), (0, service_api.FALLBACK_GENERATION_TIMEOUT)],
)
def test_generation_timeout_adds_slack_for_queueing(max_duration, expected):
    assert service_api.generation_timeout(max_duration) == expected


def test_missing_service_url_is_a_config_error():
    """沒有設定 ``LLM_SERVICE_URL``：設定有誤，一個請求都不送。"""
    with mock.patch.object(settings, "LLM_SERVICE_URL", "  "):
        error = _raised(lambda: asyncio.run(service_api.fetch_endpoints()))

    assert error.error_code == "LLM_CONFIG" and "LLM_SERVICE_URL 未設定" in error.message


def test_check_sends_the_three_effort_states(service):
    """試建檢查：明確的 effort、明確不傳、交給服務決定，各是不同的 body。"""
    asyncio.run(service_api.check(endpoint="claude-code", model="opus", effort="low"))
    asyncio.run(service_api.check(endpoint="claude-code", model="haiku", omit_effort=True))
    asyncio.run(service_api.check(endpoint="yinli", model="m-audio", audio=True))

    assert service.bodies("/v1/check") == [
        {"endpoint": "claude-code", "model": "opus", "audio": False, "probe": "config", "effort": "low"},
        {"endpoint": "claude-code", "model": "haiku", "audio": False, "probe": "config", "omit_effort": True},
        {"endpoint": "yinli", "model": "m-audio", "audio": True, "probe": "config"},
    ]


def test_health_and_status_are_read_as_they_are(service):
    assert asyncio.run(service_api.fetch_health())["git_sha"] == "fake-sha"
    assert asyncio.run(service_api.fetch_status())["app"] == "fluencytides"


# ----------------------------------------------------------------------
# 重試只在一層（Retries happen in one layer）
# ----------------------------------------------------------------------


def test_request_that_never_arrived_is_sent_again(service, sleeps):
    """連不上服務（連線被拒）：請求沒送到，重送安全。等 0.5 與 1 秒，第三次成功。"""
    service.queue("/v1/structured", httpx.ConnectError("refused"), httpx.ConnectTimeout("slow"))

    body = _generate()

    assert body["parsed_data"] == {"word": "ok"}
    assert service.paths() == ["/v1/structured"] * 3
    assert _waited(sleeps) == [0.5, 1.0]


def test_unreachable_service_is_reported_after_three_attempts(service, sleeps):
    """三次都連不上：``LLM_UNREACHABLE``，訊息以「LLM 服務」開頭並說明該檢查什麼。"""
    service.queue("/v1/structured", *[httpx.ConnectError("refused")] * 3)

    error = _raised(_generate)

    assert (error.error_code, error.kind, error.retryable) == ("LLM_UNREACHABLE", FailureKind.UNREACHABLE, True)
    assert error.message.startswith("LLM 服務 連不上")
    assert "共嘗試 3 次" in error.message and "LLM_SERVICE_URL（http://llm-service.test）" in error.message
    assert len(service.requests) == 3
    assert _DOCUMENT["skip_marker"] not in error.message and "Quota" not in error.message


@pytest.mark.parametrize(
    ("failure", "code", "error_class"),
    [
        (httpx.ReadTimeout("no answer"), "LLM_TIMEOUT", LLMServiceError),
        (httpx.ReadError("connection reset"), "LLM_UPSTREAM", LLMServiceUnavailableError),
        (httpx.RemoteProtocolError("server disconnected"), "LLM_UPSTREAM", LLMServiceUnavailableError),
    ],
)
def test_request_that_was_sent_is_never_sent_again(service, sleeps, failure, code, error_class):
    """送出之後才逾時或中斷：服務可能還在跑，重送會多花一次額度，所以不重送。"""
    service.queue("/v1/structured", failure)

    error = _raised(_generate)

    assert type(error) is error_class and error.error_code == code
    assert error.message.startswith("LLM 服務")
    assert service.paths() == ["/v1/structured"] and _waited(sleeps) == []


def test_rate_limited_answer_from_the_service_is_not_waited_out(service, sleeps):
    """服務回報被限速（契約的錯誤回應）：服務已經等過、試過了，後端不在這一層再等一次。"""
    limited = error_response(502, "LLM_RATE_LIMITED", "太頻繁 (Quota)", "rate_limited", True)
    limited.headers["retry-after"] = "1"
    service.queue("/v1/structured", limited)

    error = _raised(_generate)

    assert type(error) is LLMQuotaError and error.error_code == "LLM_RATE_LIMITED"
    assert len(service.requests) == 1 and _waited(sleeps) == []


# ----------------------------------------------------------------------
# 不是契約格式的回答（Answers that are not in the contract's format）
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("response", "code", "fragment"),
    [
        (httpx.Response(502, text="<html>Bad Gateway</html>"), "LLM_UPSTREAM", "不是契約的格式（結構化生成，HTTP 502）"),
        (httpx.Response(500, json={"detail": "Internal Server Error"}), "LLM_UPSTREAM", "HTTP 500"),
        (httpx.Response(200, text="not json"), "LLM_UPSTREAM", "不是契約的格式（結構化生成，HTTP 200）"),
        (httpx.Response(200, json=[1, 2]), "LLM_UPSTREAM", "HTTP 200"),
        (httpx.Response(401, text="<html>login</html>"), "LLM_CONFIG", "LLM_SERVICE_API_KEY"),
        (httpx.Response(403, json={"detail": "Forbidden"}), "LLM_CONFIG", "LLM_SERVICE_API_KEY"),
    ],
)
def test_answer_outside_the_contract_is_worded_by_the_backend(service, sleeps, response, code, fragment):
    """代理的錯誤頁、服務崩潰：body 不是契約格式時才看狀態碼，訊息由後端自己寫並以「LLM 服務」開頭。"""
    service.queue("/v1/structured", response)

    error = _raised(_generate)

    assert error.error_code == code and fragment in error.message
    assert error.message.startswith("LLM 服務")
    assert len(service.requests) == 1


def test_success_status_with_an_error_body_is_not_taken_as_a_result(service):
    """狀態碼是 200、body 卻是錯誤格式：不當成結果。"""
    service.queue("/v1/structured", error_response(200, "LLM_CONFIG", "怪回應", "config", False))

    assert _raised(_generate).error_code == "LLM_UPSTREAM"
