"""OpenAI 相容 LLM 客戶端的網路層：哪些失敗會重試、各拋什麼錯（outbound_requests_unify 計畫書 §4.4、§5）。

Tests for the transport-level behaviour of the OpenAI-compatible LLM client.

用真的 AsyncOpenAI 加 ``httpx.MockTransport``：SDK 怎麼把回應變成例外也在測試範圍內。
"""

import asyncio
import json
from unittest import mock

import httpx
import openai
import pytest
from openai import AsyncOpenAI

from app.errors import FailureKind, LLMQuotaError, LLMServiceError, LLMServiceUnavailableError
from app.providers import failures as llm_failures
from app.providers.client import LLMClient
from app.providers.openai_errors import classify_openai
from tests.helpers import openai_endpoint

_SKIP_IDENTIFIER = "LLM API 在所有重試後仍回傳空內容"


def _completion(content: str = '{"word": "ok"}') -> dict:
    return {
        "id": "c1", "object": "chat.completion", "created": 0, "model": "m",
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
    }


def _error(status: int, message: str = "nope", code: str | None = None, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": message, "type": code, "code": code}}, headers=headers)


class Server:
    """假的端點：依序回 ``outcomes``（回應，或要拋的傳輸例外）；``requests`` 記收到幾個請求。"""

    def __init__(self, *outcomes) -> None:
        self.outcomes = list(outcomes)
        self.requests = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _client(server: Server) -> LLMClient:
    client = LLMClient(model="m", endpoint=openai_endpoint())
    client._client = AsyncOpenAI(
        api_key="k", base_url="http://llm.test/v1", max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(server)),
    )
    return client


def _generate(client: LLMClient):
    return asyncio.run(client.generate_structured_data("s", "u", {"type": "object"}))


@pytest.fixture
def sleeps():
    """不實際等待；記下每次等了幾秒。"""
    with mock.patch("asyncio.sleep", new=mock.AsyncMock()) as fake:
        yield fake


def _waited(sleeps) -> list[float]:
    return [call.args[0] for call in sleeps.await_args_list]


def test_sdk_retries_are_off():
    """SDK 自己的重試要關掉：只有共用呼叫層可以重試，否則會疊成 3 × 3 次。"""
    client = LLMClient(model="m", endpoint=openai_endpoint())
    assert client._client.max_retries == 0


def test_transient_failure_is_retried_inside_one_content_attempt(sleeps):
    server = Server(_error(503, "overloaded"), httpx.Response(200, json=_completion()))
    result = _generate(_client(server))
    assert result.parsed_data == {"word": "ok"}
    assert result.attempt_count == 1, "網路層的重試不算內容層的嘗試"
    assert server.requests == 2 and _waited(sleeps) == [1.0]


@pytest.mark.parametrize(
    ("status", "code", "fragment"),
    [
        (401, "LLM_CONFIG", "金鑰無效或沒有設定"),
        (403, "LLM_CONFIG", "金鑰沒有權限"),
        (404, "LLM_CONFIG", "模型名稱或端點網址不存在"),
        (400, "LLM_REJECTED", "nope"),
        (413, "LLM_REJECTED", "nope"),
        (422, "LLM_REJECTED", "nope"),
    ],
)
def test_errors_that_will_not_get_better_fail_on_the_first_request(sleeps, status, code, fragment):
    """金鑰錯、模型名錯、參數不被接受：重試也一樣，第一個請求就報錯，而且說得出是哪一種。"""
    server = Server(_error(status))
    with pytest.raises(LLMServiceError) as raised:
        _generate(_client(server))
    assert server.requests == 1 and _waited(sleeps) == []
    assert raised.value.error_code == code and raised.value.retryable is False
    assert f"HTTP {status}" in raised.value.message and fragment in raised.value.message
    assert _SKIP_IDENTIFIER not in raised.value.message


@pytest.mark.parametrize("status", [500, 502, 503, 408, 409])
def test_upstream_failures_are_retried_three_times_then_raised(sleeps, status):
    server = Server(*[_error(status, "try later")] * 3)
    with pytest.raises(LLMServiceUnavailableError) as raised:
        _generate(_client(server))
    assert server.requests == 3 and _waited(sleeps) == [1.0, 2.0]
    assert raised.value.error_code == "LLM_UPSTREAM" and raised.value.retryable is True
    assert "共嘗試 3 次" in raised.value.message and _SKIP_IDENTIFIER not in raised.value.message


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (httpx.ConnectError("All connection attempts failed"), "LLM_UNREACHABLE"),
        (httpx.ReadError("connection reset"), "LLM_UPSTREAM"),
    ],
    ids=["refused", "dropped"],
)
def test_transport_errors_are_retried_then_named(sleeps, error, code):
    server = Server(*[error] * 3)
    with pytest.raises(LLMServiceError) as raised:
        _generate(_client(server))
    assert server.requests == 3
    assert raised.value.error_code == code and raised.value.retryable is True
    assert _SKIP_IDENTIFIER not in raised.value.message


def test_a_timeout_is_not_retried(sleeps):
    """模型沒回應：同一個模型再等一輪多半也一樣，所以不在這一層重試，呼叫端可以自己決定要不要再送。"""
    server = Server(*[httpx.ReadTimeout("slow")] * 3)
    with pytest.raises(LLMServiceError) as raised:
        _generate(_client(server))
    assert server.requests == 1 and _waited(sleeps) == []
    assert raised.value.error_code == "LLM_TIMEOUT" and raised.value.retryable is True


def test_used_up_quota_is_not_retried(sleeps):
    """額度用完：等也沒用，立刻報錯；訊息含 Quota 與 429，生成腳本據此暫停。"""
    server = Server(_error(429, "You exceeded your current quota", code="insufficient_quota", headers={"retry-after": "1"}))
    with pytest.raises(LLMQuotaError) as raised:
        _generate(_client(server))
    assert server.requests == 1 and _waited(sleeps) == []
    assert raised.value.error_code == "LLM_QUOTA" and raised.value.retryable is False
    assert "Quota" in raised.value.message and "429" in raised.value.message


@pytest.mark.parametrize("headers", [{"retry-after": "3"}, {"retry-after-ms": "3000"}], ids=["seconds", "milliseconds"])
def test_rate_limit_with_a_short_wait_is_retried_once(sleeps, headers):
    server = Server(_error(429, "slow down", headers=headers), httpx.Response(200, json=_completion()))
    assert _generate(_client(server)).parsed_data == {"word": "ok"}
    assert server.requests == 2 and _waited(sleeps) == [3.0]


@pytest.mark.parametrize("headers", [None, {"retry-after": "120"}], ids=["no-wait-named", "wait-too-long"])
def test_rate_limit_without_a_short_wait_fails_at_once(sleeps, headers):
    server = Server(_error(429, "slow down", headers=headers))
    with pytest.raises(LLMQuotaError) as raised:
        _generate(_client(server))
    assert server.requests == 1
    assert raised.value.error_code == "LLM_RATE_LIMITED" and raised.value.retryable is True
    assert "Quota" in raised.value.message, "生成腳本靠這個字暫停"


def test_second_rate_limit_is_final(sleeps):
    server = Server(*[_error(429, "slow down", headers={"retry-after": "1"})] * 2)
    with pytest.raises(LLMQuotaError):
        _generate(_client(server))
    assert server.requests == 2 and _waited(sleeps) == [1.0]


def test_error_message_keeps_the_services_own_words_but_not_the_whole_body(sleeps):
    """對方的說明要留著（中轉站把安全封鎖回成 400 時，腳本靠裡面的字分級），但不嵌整包回應、不超過上限。"""
    body = {"error": {"message": "blocked: PROHIBITED_CONTENT " + "x" * 5000, "code": "bad", "debug": {"secret": "s3cr3t"}}}
    server = Server(httpx.Response(400, json=body))
    with pytest.raises(LLMServiceError) as raised:
        _generate(_client(server))
    assert "PROHIBITED_CONTENT" in raised.value.message
    assert "s3cr3t" not in raised.value.message and len(raised.value.message) < 500


def test_content_retries_still_work_after_a_transport_retry(sleeps):
    """兩層重試各管各的：網路層救回來之後，內容不合格照樣由內容層重試。"""
    server = Server(
        _error(503), httpx.Response(200, json=_completion("not json")), httpx.Response(200, json=_completion()),
    )
    result = _generate(_client(server))
    assert result.attempt_count == 2 and server.requests == 3


def test_unexpected_exception_is_wrapped_without_a_kind(sleeps):
    client = _client(Server())
    client._client.chat.completions.create = mock.AsyncMock(side_effect=KeyError("choices"))
    with pytest.raises(LLMServiceError) as raised:
        asyncio.run(client.generate_structured_data("s", "u", {"type": "object"}))
    assert raised.value.error_code == "LLM_SERVICE_ERROR" and raised.value.kind is None
    assert "KeyError" in raised.value.message


# ----------------------------------------------------------------------
# 分類器本身
# ----------------------------------------------------------------------


def _status_error(status: int, body: dict | None = None, headers: dict | None = None) -> openai.APIStatusError:
    request = httpx.Request("POST", "http://llm.test/v1/chat/completions")
    response = httpx.Response(status, request=request, headers=headers, content=json.dumps(body or {}).encode())
    error_body = (body or {}).get("error")
    return openai.APIStatusError("Error code", response=response, body=error_body)


def test_connection_error_is_classified_by_its_cause():
    """SDK 把傳輸錯誤都包成 APIConnectionError：靠原因分出「沒送到」和「送到一半斷掉」。"""
    request = httpx.Request("POST", "http://llm.test/v1/chat/completions")
    refused = openai.APIConnectionError(request=request)
    refused.__cause__ = httpx.ConnectError("refused")
    dropped = openai.APIConnectionError(request=request)
    dropped.__cause__ = httpx.RemoteProtocolError("Server disconnected")
    bare = openai.APIConnectionError(request=request)

    assert (classify_openai(refused).kind, classify_openai(refused).may_have_run) == (FailureKind.UNREACHABLE, False)
    assert (classify_openai(dropped).kind, classify_openai(dropped).may_have_run) == (FailureKind.UPSTREAM, True)
    assert classify_openai(bare).kind is FailureKind.UNREACHABLE


def test_timeout_and_validation_errors():
    request = httpx.Request("POST", "http://llm.test/v1/chat/completions")
    timeout = classify_openai(openai.APITimeoutError(request=request))
    assert (timeout.kind, timeout.may_have_run) == (FailureKind.TIMEOUT, True)
    invalid = classify_openai(
        openai.APIResponseValidationError(response=httpx.Response(200, request=request), body="<html>")
    )
    assert invalid.kind is FailureKind.UPSTREAM


def test_quota_marker_can_be_in_code_or_type():
    by_code = _status_error(429, {"error": {"message": "m", "code": "insufficient_quota"}})
    by_type = _status_error(429, {"error": {"message": "m", "type": "insufficient_quota"}})
    plain = _status_error(429, {"error": {"message": "m", "code": "rate_limit_exceeded"}}, {"retry-after": "4"})
    assert classify_openai(by_code).kind is FailureKind.QUOTA
    assert classify_openai(by_type).kind is FailureKind.QUOTA
    assert (classify_openai(plain).kind, classify_openai(plain).retry_after) == (FailureKind.RATE_LIMITED, 4.0)


def test_things_that_are_not_request_errors_are_left_alone():
    assert classify_openai(KeyError("bug")) is None
    assert classify_openai(openai.OpenAIError("not a request error")) is None
    # httpx 的錯誤直接漏出來時（沒被 SDK 包起來）也認得
    assert classify_openai(httpx.ConnectError("refused")).kind is FailureKind.UNREACHABLE


def test_a_cause_that_is_not_a_transport_error_is_not_an_outbound_failure():
    """SDK 連程式錯誤也包成 APIConnectionError：原因不是 httpx 的錯誤時不分類（不重試、原樣往外拋）。"""
    request = httpx.Request("POST", "http://llm.test/v1/chat/completions")
    wrapped = openai.APIConnectionError(request=request)
    wrapped.__cause__ = TypeError("Object of type bytes is not JSON serializable")
    assert classify_openai(wrapped) is None

    # 逾時的原因是 httpx 的連線逾時：請求沒送到
    connect_timeout = openai.APITimeoutError(request=request)
    connect_timeout.__cause__ = httpx.ConnectTimeout("timed out")
    failure = classify_openai(connect_timeout)
    assert (failure.kind, failure.may_have_run) == (FailureKind.UNREACHABLE, False)

    read_timeout = openai.APITimeoutError(request=request)
    read_timeout.__cause__ = httpx.ReadTimeout("slow")
    failure = classify_openai(read_timeout)
    assert (failure.kind, failure.may_have_run) == (FailureKind.TIMEOUT, True)


def test_googles_resource_exhausted_is_a_used_up_quota():
    """Google 的 OpenAI 相容端點回的 429 不是 OpenAI 的形狀：內容裡有 RESOURCE_EXHAUSTED 就是額度用完。

    和 Gemini 原生客戶端同一個判斷：兩條路對同一個 429 的結論要一樣（不重試）。
    """
    body = [{"error": {"code": 429, "message": "You exceeded your current quota", "status": "RESOURCE_EXHAUSTED"}}]
    request = httpx.Request("POST", "http://llm.test/v1/chat/completions")
    response = httpx.Response(429, request=request, headers={"retry-after": "3"}, content=json.dumps(body).encode())
    failure = classify_openai(openai.APIStatusError("Error code: 429", response=response, body=body))
    assert (failure.kind, failure.retry_after) == (FailureKind.QUOTA, None)


def test_resource_exhausted_is_not_retried_through_the_client(sleeps):
    body = [{"error": {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED"}}]
    server = Server(httpx.Response(429, json=body, headers={"retry-after": "1"}))
    with pytest.raises(LLMQuotaError) as raised:
        _generate(_client(server))
    assert server.requests == 1 and _waited(sleeps) == []
    assert raised.value.error_code == "LLM_QUOTA" and "Quota" in raised.value.message


@pytest.mark.parametrize("value", ["nan", "inf"])
def test_a_retry_after_ms_that_is_not_finite_is_ignored(value):
    error = _status_error(429, {"error": {"message": "m"}}, {"retry-after-ms": value, "retry-after": "2"})
    assert classify_openai(error).retry_after == 2.0


def test_the_deadline_covers_every_request_of_one_generation(sleeps):
    """一次生成的 300 秒總時限涵蓋內容層的每一次重試：時限過了就不再送請求，報逾時（不是內容問題）。"""
    clock = {"now": 1000.0}

    def responder(request: httpx.Request) -> httpx.Response:
        # 每個請求花掉 200 秒，而且內容都不合格（要內容層重試）
        clock["now"] += 200.0
        return httpx.Response(200, json=_completion("not json"))

    server = mock.Mock(side_effect=responder)
    client = _client(Server())
    client._client = AsyncOpenAI(
        api_key="k", base_url="http://llm.test/v1", max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(server)),
    )
    fake_time = mock.Mock(monotonic=lambda: clock["now"])
    with mock.patch.object(llm_failures, "time", fake_time), pytest.raises(LLMServiceError) as raised:
        _generate(client)

    # 第 1 個請求在 200 秒時回來、第 2 個在 400 秒時回來；第 3 次嘗試時總時限已過，不送
    assert server.call_count == 2
    assert raised.value.error_code == "LLM_TIMEOUT"
    assert _SKIP_IDENTIFIER not in raised.value.message
