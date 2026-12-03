"""範例客戶端對著假服務的測試：示範呼叫端的單元測試可以怎麼寫。

Tests of the example client against the fake service. They double as an example of how a calling application can
unit-test its own code without a running LLM service.
"""

from __future__ import annotations

import asyncio
from unittest import mock

import httpx
import pytest

from example_app.llm import (
    AUDIO_GENERATION_TIMEOUT,
    FALLBACK_GENERATION_TIMEOUT,
    QUEUE_SLACK_SECONDS,
    LLMService,
    LLMServiceRequestError,
)
from tests.fake_llm_service import FakeLLMService

SCHEMA = {"type": "object", "properties": {"word": {"type": "string"}}, "required": ["word"]}


@pytest.fixture
def service() -> FakeLLMService:
    return FakeLLMService()


@pytest.fixture
def llm(service: FakeLLMService) -> LLMService:
    return LLMService("http://llm-service.test/", "example-key", transport=httpx.MockTransport(service))


@pytest.fixture(autouse=True)
def no_sleep():
    """重試之間的等待不用真的等。Skip the real waits between attempts."""
    with mock.patch("example_app.llm.asyncio.sleep", new=mock.AsyncMock()) as fake:
        yield fake


def run(coroutine):
    return asyncio.run(coroutine)


def _read_timeout(service: FakeLLMService, index: int = -1) -> float:
    return service.requests[index].extensions["timeout"]["read"]


# ----------------------------------------------------------------------
# 生成（Generation）
# ----------------------------------------------------------------------


def test_structured_sends_the_choice_and_returns_what_the_service_used(llm, service):
    result = run(llm.structured("SYS", "USER", SCHEMA, endpoint="claude-code", model="opus", effort="low"))

    [body] = service.bodies("/v1/structured")
    assert (body["endpoint"], body["model"], body["effort"]) == ("claude-code", "opus", "low")
    assert body["request_id"] and service.requests[0].headers["authorization"] == "Bearer example-key"
    assert result.parsed_data == {"word": "ok"} and result.model_label == "(claude-code)opus@low"
    assert result.request_id == body["request_id"]


def test_without_a_model_the_default_model_is_used(llm, service):
    """不指定模型：請求裡沒有 endpoint／model，由服務的預設模型決定；回應說明實際用了哪一個。"""
    run(llm.set_text_default("relay", "m1"))

    result = run(llm.structured("SYS", "USER", SCHEMA))

    body = service.bodies("/v1/structured")[0]
    assert "endpoint" not in body and "model" not in body
    assert (result.model_label, result.raw["resolved_from"]) == ("(relay)m1", "app_default")


def test_read_timeout_follows_the_endpoint_once_the_list_is_known(llm, service):
    """讀取逾時＝端點的 max_duration_seconds＋排隊的餘裕；還沒抓過端點清單時用最壞情況的值。"""
    run(llm.structured("S", "U", SCHEMA, endpoint="claude-code", model="opus"))
    before = _read_timeout(service)
    run(llm.endpoints())
    run(llm.structured("S", "U", SCHEMA, endpoint="claude-code", model="opus"))
    run(llm.structured("S", "U", SCHEMA, endpoint="relay", model="m1"))

    assert before == FALLBACK_GENERATION_TIMEOUT
    assert _read_timeout(service, -2) == 1810 + QUEUE_SLACK_SECONDS
    assert _read_timeout(service, -1) == 300 + QUEUE_SLACK_SECONDS


def test_text_and_the_endpoints_that_do_not_take_it(llm, service):
    answer = run(llm.text("用一句話打招呼", endpoint="relay", model="m1", temperature=0.5))
    with pytest.raises(LLMServiceRequestError) as raised:
        run(llm.text("hi", endpoint="claude-code", model="opus"))

    assert answer.text == "你好" and service.bodies("/v1/text")[0]["temperature"] == 0.5
    assert (raised.value.error_code, raised.value.kind, raised.value.status_code) == ("LLM_CONFIG", "config", 502)


def test_audio_is_sent_as_multipart(llm, service):
    result = run(llm.audio_structured("評分", SCHEMA, b"OggS", endpoint="relay", model="m-audio"))

    request = service.requests[-1]
    assert request.headers["content-type"].startswith("multipart/form-data")
    assert b"OggS" in request.content and result.model_label == "(relay)m-audio"
    assert _read_timeout(service) == AUDIO_GENERATION_TIMEOUT


# ----------------------------------------------------------------------
# 錯誤與重試（Errors and retries）
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "kind", "retryable", "content_problem"),
    [
        ("LLM_QUOTA", "quota", False, False),
        ("LLM_TIMEOUT", "timeout", True, False),
        ("LLM_REFUSAL", None, False, True),
        ("LLM_RETRY_EXHAUSTED", None, True, True),
    ],
)
def test_service_errors_keep_code_kind_and_message(llm, service, code, kind, retryable, content_problem):
    service.fail_next("/v1/structured", 502, code, "服務說的話", kind=kind, retryable=retryable)

    with pytest.raises(LLMServiceRequestError) as raised:
        run(llm.structured("S", "U", SCHEMA, endpoint="relay", model="m1"))

    error = raised.value
    assert (error.error_code, error.kind, error.retryable, error.message) == (code, kind, retryable, "服務說的話")
    assert error.is_content_problem is content_problem and error.request_id == "fake-request"
    assert service.paths() == ["/v1/structured"]  # 服務回了錯誤：不在客戶端這一層重送


def test_a_request_that_never_arrived_is_sent_again(llm, service, no_sleep):
    service.queue("/v1/structured", httpx.ConnectError("refused"), httpx.ConnectTimeout("slow"))

    result = run(llm.structured("S", "U", SCHEMA, endpoint="relay", model="m1"))

    assert result.parsed_data == {"word": "ok"} and service.paths() == ["/v1/structured"] * 3
    assert [call.args[0] for call in no_sleep.await_args_list] == [0.5, 1.0]


def test_giving_up_on_an_unreachable_service(llm, service):
    service.queue("/v1/structured", *[httpx.ConnectError("refused")] * 3)

    with pytest.raises(LLMServiceRequestError) as raised:
        run(llm.structured("S", "U", SCHEMA, endpoint="relay", model="m1"))

    assert (raised.value.error_code, raised.value.retryable, raised.value.status_code) == ("CLIENT_UNREACHABLE", True, None)


@pytest.mark.parametrize(
    ("failure", "code"),
    [(httpx.ReadTimeout("slow"), "CLIENT_TIMEOUT"), (httpx.RemoteProtocolError("dropped"), "CLIENT_BAD_RESPONSE")],
)
def test_a_request_that_may_have_run_is_never_sent_again(llm, service, failure, code):
    """送出之後才逾時或中斷：服務可能還在生成，重送會多花一次額度。"""
    service.queue("/v1/structured", failure)

    with pytest.raises(LLMServiceRequestError) as raised:
        run(llm.structured("S", "U", SCHEMA, endpoint="relay", model="m1"))

    error = raised.value
    assert error.error_code == code and service.paths() == ["/v1/structured"]
    assert error.retryable is None  # 不知道服務做到哪裡：不要告訴呼叫端「可以再試」


@pytest.mark.parametrize(
    "choice",
    [{"endpoint": "relay"}, {"model": "m1"}, {"effort": "low"}, {"endpoint": "relay", "effort": "low"}],
)
def test_half_a_choice_is_refused_before_anything_is_sent(llm, service, choice):
    """只給一半的模型選擇：直接拋 ValueError，不會悄悄改用預設模型。"""
    with pytest.raises(ValueError):
        run(llm.structured("S", "U", SCHEMA, **choice))

    assert service.requests == []


@pytest.mark.parametrize("choice", [{"endpoint": "relay"}, {"model": "m-audio"}])
def test_half_a_choice_is_refused_for_audio_too(llm, service, choice):
    with pytest.raises(ValueError):
        run(llm.audio_structured("S", SCHEMA, b"OggS", **choice))

    assert service.requests == []


def test_an_answer_that_is_not_the_contract_format(llm, service):
    service.queue("/v1/endpoints", httpx.Response(502, text="<html>Bad Gateway</html>"))

    with pytest.raises(LLMServiceRequestError) as raised:
        run(llm.endpoints())

    assert (raised.value.error_code, raised.value.status_code, raised.value.retryable) == ("CLIENT_BAD_RESPONSE", 502, True)


# ----------------------------------------------------------------------
# 查詢、預設模型與非同步模式（Queries, defaults and the async mode）
# ----------------------------------------------------------------------


def test_queries(llm, service):
    health = run(llm.health())
    listed = run(llm.endpoints())
    status = run(llm.status())
    checked = run(llm.check("claude-code", "opus", effort="low"))

    assert health["status"] == "ok" and [item["id"] for item in listed["endpoints"]] == ["claude-code", "relay"]
    assert status["app"] == "example" and checked["model_label"] == "(claude-code)opus@low"
    assert "authorization" in service.requests[1].headers


def test_defaults_can_be_set_read_and_cleared(llm, service):
    run(llm.set_text_default("claude-code", "opus", effort="high"))
    shown = run(llm.defaults())
    run(llm.clear_default("text"))

    assert shown["text"]["model_label"] == "(claude-code)opus@high" and run(llm.defaults())["text"] is None


def test_the_audio_default_can_be_set_and_cleared_too(llm, service):
    run(llm.set_audio_default("relay", "m-audio"))
    shown = run(llm.defaults())
    run(llm.clear_default("audio"))

    assert shown["audio"]["model_label"] == "(relay)m-audio" and run(llm.defaults())["audio"] is None
    assert service.bodies("/v1/defaults/audio") == [{"endpoint": "relay", "model": "m-audio"}]


def test_background_request_is_polled_until_it_ends(llm, service):
    service.polls_before_done = 2

    request_id = run(llm.structured_in_background("S", "U", SCHEMA, endpoint="relay", model="m1"))
    result = run(llm.wait_for_result(request_id))

    assert service.bodies("/v1/structured")[0]["mode"] == "async"
    assert service.paths().count(f"/v1/requests/{request_id}") == 3
    assert result["parsed_data"] == {"word": "ok"} and result["request_id"] == request_id
    assert service.requests[-1].url.params["wait"] == "30"


def test_a_background_request_the_service_no_longer_knows(llm):
    with pytest.raises(LLMServiceRequestError) as raised:
        run(llm.wait_for_result("lost-in-a-restart"))

    assert (raised.value.error_code, raised.value.status_code) == ("LLM_REJECTED", 404)
