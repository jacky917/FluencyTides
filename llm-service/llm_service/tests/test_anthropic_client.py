"""Anthropic API 客戶端的測試：請求怎麼組、回答怎麼讀、各種失敗各拋什麼。

Tests for ``AnthropicLLMClient``. The real SDK builds every request and parses every response; only the
transport is replaced (``httpx2.MockTransport``), so no request leaves the process and no model is called.
What the fake server answers follows the Messages API's streaming format.
"""

from __future__ import annotations

import asyncio
import json
import logging
from unittest import mock

import anthropic
import httpx2
import pytest
from pydantic import SecretStr

from app import factory
from app.config import LLMEndpointSettings
from app.endpoints import get_endpoint
from app.errors import (
    FailureKind,
    LLMQuotaError,
    LLMRefusalError,
    LLMRetryExhaustedError,
    LLMServiceError,
    LLMServiceUnavailableError,
)
from app.providers.anthropic_client import AnthropicLLMClient
from app.providers.base import OMIT_EFFORT
from tests.helpers import anthropic_endpoint, openai_endpoint

MODEL = "claude-opus-5-5"
SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "word": {"type": "string", "minLength": 1},
        "detail": {"$ref": "#/$defs/Detail"},
    },
    "required": ["word", "detail"],
    "$defs": {
        "Detail": {
            "type": "object",
            "properties": {"score": {"type": "integer", "minimum": 0, "maximum": 100}},
            "required": ["score"],
        }
    },
}
ANSWER = {"word": "ok", "detail": {"score": 90}}


# ----------------------------------------------------------------------
# 假的 Messages API（A fake Messages API）
# ----------------------------------------------------------------------


def _sse(events: list[dict]) -> httpx2.Response:
    body = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
    return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode())


def _message(
    text: str | None = json.dumps(ANSWER),
    *,
    stop_reason: str = "end_turn",
    stop_details: dict | None = None,
    thinking: bool = False,
) -> httpx2.Response:
    """一個串流的回答：可選的思考區塊、可選的文字區塊，最後是 stop_reason。A streamed answer."""
    events: list[dict] = [
        {
            "type": "message_start",
            "message": {
                "id": "msg_test", "type": "message", "role": "assistant", "model": MODEL, "content": [],
                "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 1},
            },
        }
    ]
    index = 0
    if thinking:
        events += [
            {"type": "content_block_start", "index": index,
             "content_block": {"type": "thinking", "thinking": "", "signature": ""}},
            {"type": "content_block_delta", "index": index, "delta": {"type": "signature_delta", "signature": "sig"}},
            {"type": "content_block_stop", "index": index},
        ]
        index += 1
    if text is not None:
        events += [
            {"type": "content_block_start", "index": index, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": index, "delta": {"type": "text_delta", "text": text}},
            {"type": "content_block_stop", "index": index},
        ]
    delta: dict = {"stop_reason": stop_reason, "stop_sequence": None}
    if stop_details is not None:
        delta["stop_details"] = stop_details
    events += [
        {"type": "message_delta", "delta": delta, "usage": {"output_tokens": 20}},
        {"type": "message_stop"},
    ]
    return _sse(events)


def _error(status: int, error_type: str, message: str = "nope", headers: dict | None = None, **extra) -> httpx2.Response:
    body = {"type": "error", "error": {"type": error_type, "message": message, **extra}}
    return httpx2.Response(status, json=body, headers=headers)


class Server:
    """假的 API：依序回 ``outcomes``（回應，或要拋的傳輸例外）；``bodies`` 記下每個請求的 JSON。"""

    def __init__(self, *outcomes) -> None:
        self.outcomes = list(outcomes)
        self.bodies: list[dict] = []
        self.headers: list[httpx2.Headers] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.bodies.append(json.loads(request.content))
        self.headers.append(request.headers)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _client(server: Server, **kwargs) -> AnthropicLLMClient:
    endpoint = kwargs.pop("endpoint", None) or anthropic_endpoint()
    client = AnthropicLLMClient(model=kwargs.pop("model", MODEL), endpoint=endpoint, **kwargs)
    assert client._client.max_retries == 0, "SDK 自己的重試要關掉"
    client._client = anthropic.AsyncAnthropic(
        api_key="test-key", max_retries=0, http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(server))
    )
    return client


def _generate(client: AnthropicLLMClient, system: str = "SYSTEM", user: str = "USER", *, cache: bool = False):
    return asyncio.run(client.generate_structured_data(system, user, SCHEMA, cache_system_prompt=cache))


@pytest.fixture
def no_sleep():
    with mock.patch("asyncio.sleep", new=mock.AsyncMock()) as fake:
        yield fake


# ----------------------------------------------------------------------
# 請求（The request）
# ----------------------------------------------------------------------


def test_happy_path_returns_parsed_data_and_label(no_sleep):
    server = Server(_message(thinking=True))

    result = _generate(_client(server))

    assert result.parsed_data == ANSWER and result.raw_content == json.dumps(ANSWER)
    assert (result.model_name, result.attempt_count) == (f"(anthropic){MODEL}", 1)


def test_request_carries_system_user_schema_and_max_tokens(no_sleep):
    """請求的形狀：system 與唯一的一則使用者訊息、output_config.format 的 json_schema、端點的 max_tokens、串流。
    不送 thinking、不送取樣參數。"""
    server = Server(_message())

    _generate(_client(server, endpoint=anthropic_endpoint(max_tokens=4096)))

    [body] = server.bodies
    assert (body["model"], body["max_tokens"], body["stream"]) == (MODEL, 4096, True)
    assert body["system"] == "SYSTEM"
    assert body["messages"] == [{"role": "user", "content": "USER"}]
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert "effort" not in body["output_config"]
    assert not {"thinking", "temperature", "top_p", "top_k", "tools", "tool_choice"} & set(body)
    assert server.headers[0]["x-api-key"] == "test-key"


def test_schema_is_flattened_and_made_acceptable_to_the_api(no_sleep):
    """schema 送出之前：$ref 展平、每個物件補上 additionalProperties: false、API 不收的限制移進說明文字。"""
    server = Server(_message())

    _generate(_client(server))

    schema = server.bodies[0]["output_config"]["format"]["schema"]
    text = json.dumps(schema)
    assert "$ref" not in text and "$defs" not in text
    assert schema["additionalProperties"] is False and schema["required"] == ["word", "detail"]
    detail = schema["properties"]["detail"]
    assert detail["additionalProperties"] is False and detail["required"] == ["score"]
    score = detail["properties"]["score"]
    assert score["type"] == "integer" and "minimum" not in score and "maximum" not in score
    assert "minimum" in score["description"] and "100" in score["description"]
    assert "minLength" not in schema["properties"]["word"]


def test_empty_system_prompt_is_left_out(no_sleep):
    server = Server(_message())

    _generate(_client(server), system="")

    assert "system" not in server.bodies[0]


def test_cached_system_prompt_is_one_block_with_a_breakpoint(no_sleep):
    """要快取時，system 改成一個文字區塊並在結尾放快取斷點；使用者訊息不變。"""
    server = Server(_message())

    _generate(_client(server), cache=True)

    [body] = server.bodies
    assert body["system"] == [{"type": "text", "text": "SYSTEM", "cache_control": {"type": "ephemeral"}}]
    assert body["messages"] == [{"role": "user", "content": "USER"}]


def test_cache_with_an_empty_system_prompt_sends_no_system(no_sleep):
    server = Server(_message())

    _generate(_client(server), system="", cache=True)

    assert "system" not in server.bodies[0]


def test_schema_the_api_cannot_take_is_rejected_before_sending(no_sleep):
    """轉不成 API 收的 schema（屬性既沒有 type 也沒有 anyOf）：不送請求，回報是 schema 的問題。"""
    server = Server()
    client = _client(server)

    with pytest.raises(LLMServiceError) as raised:
        asyncio.run(client.generate_structured_data("s", "u", {"type": "object", "properties": {"x": {}}}))

    assert raised.value.kind is FailureKind.REJECTED and "response_schema" in raised.value.message
    assert server.bodies == []


# ----------------------------------------------------------------------
# effort
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("effort", "default_effort", "sent", "label"),
    [
        (" XHigh ", None, "xhigh", f"(anthropic){MODEL}@xhigh"),
        (None, "medium", "medium", f"(anthropic){MODEL}@medium"),
        (None, None, None, f"(anthropic){MODEL}"),
        (OMIT_EFFORT, "medium", None, f"(anthropic){MODEL}"),
    ],
    ids=["override", "endpoint-default", "nothing-set", "omit"],
)
def test_effort_goes_in_output_config_and_the_label(no_sleep, effort, default_effort, sent, label):
    """effort：覆寫的值 > 端點的預設（LLM_ENDPOINTS__<ID>__EFFORT）> 不傳（由模型自己的預設決定）。"""
    server = Server(_message())
    client = _client(server, effort=effort, endpoint=anthropic_endpoint(default_effort=default_effort))

    result = _generate(client)

    assert server.bodies[0]["output_config"].get("effort") == sent
    assert client.effort == sent and result.model_name == label


@pytest.mark.parametrize("effort", ["ultra", "", "  "])
def test_invalid_effort_is_a_config_error(effort):
    with pytest.raises(LLMServiceError) as raised:
        AnthropicLLMClient(model=MODEL, effort=effort, endpoint=anthropic_endpoint())

    assert raised.value.kind is FailureKind.CONFIG and "effort 覆寫值" in raised.value.message


# ----------------------------------------------------------------------
# 回答（The answer）
# ----------------------------------------------------------------------


def test_refusal_is_raised_at_once_without_asking_again(no_sleep, caplog):
    """stop_reason=refusal：讀內容之前就擋下，立刻拋 LLMRefusalError（不重試），訊息含腳本分級表的兩個識別字串。"""
    details = {"type": "refusal", "category": "cyber", "explanation": "declined by policy"}
    server = Server(_message('{"word": "half', stop_reason="refusal", stop_details=details))

    with caplog.at_level(logging.ERROR), pytest.raises(LLMRefusalError) as raised:
        _generate(_client(server))

    assert len(server.bodies) == 1
    assert "LLM API 在所有重試後仍回傳空內容" in str(raised.value) and "PROHIBITED_CONTENT" in str(raised.value)
    assert "stop_reason=refusal" in str(raised.value)
    assert raised.value.kind is None and raised.value.error_code == "LLM_REFUSAL"
    assert "Anthropic 拒絕了這個請求" in caplog.text


def test_refusal_with_complete_json_is_still_a_refusal(no_sleep):
    """被拒絕的回答就算帶著完整的 JSON 也不算成功。"""
    server = Server(_message(json.dumps(ANSWER), stop_reason="refusal"))

    with pytest.raises(LLMRefusalError):
        _generate(_client(server))


def test_truncated_output_is_raised_at_once_and_names_the_setting(no_sleep):
    """stop_reason=max_tokens：用同樣的上限再問一次還是會被截斷，所以不重試；訊息指出要調高哪個設定。"""
    server = Server(_message('{"word": "ha', stop_reason="max_tokens"))

    with pytest.raises(LLMRetryExhaustedError) as raised:
        _generate(_client(server, endpoint=anthropic_endpoint("claude_api", max_tokens=512)))

    assert len(server.bodies) == 1
    message = str(raised.value)
    assert "max_tokens（512）" in message and "LLM_ENDPOINTS__CLAUDE_API__MAX_TOKENS" in message
    # 截斷不是「跳過這一句」的那一類：不含跳句的識別字串
    assert "LLM API 在所有重試後仍回傳空內容" not in message


def test_empty_then_success_counts_attempts(no_sleep):
    server = Server(_message(None), _message())

    result = _generate(_client(server))

    assert result.attempt_count == 2 and len(server.bodies) == 2
    no_sleep.assert_awaited_once_with(AnthropicLLMClient.RETRY_DELAY_SECONDS)


def test_empty_content_after_every_attempt_is_retry_exhausted(no_sleep):
    server = Server(*[_message(None)] * 3)

    with pytest.raises(LLMRetryExhaustedError) as raised:
        _generate(_client(server))

    assert len(server.bodies) == 3
    assert "LLM API 在所有重試後仍回傳空內容（stop_reason=end_turn）" in str(raised.value)
    assert not isinstance(raised.value, LLMRefusalError)


@pytest.mark.parametrize(
    ("text", "fragment"),
    [("not json at all", "非有效 JSON 格式"), ("[1, 2]", "頂層為 list 而非 object")],
)
def test_bad_json_after_every_attempt_is_retry_exhausted(no_sleep, text, fragment):
    server = Server(*[_message(text)] * 3)

    with pytest.raises(LLMRetryExhaustedError) as raised:
        _generate(_client(server))

    assert fragment in str(raised.value) and "LLM API 在所有重試後仍回傳空內容" not in str(raised.value)


def test_fenced_json_is_cleaned(no_sleep):
    server = Server(_message(f"```json\n{json.dumps(ANSWER)}\n```"))

    assert _generate(_client(server)).parsed_data == ANSWER


# ----------------------------------------------------------------------
# 請求失敗（Failed requests）
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "failure",
    [
        _error(529, "overloaded_error", "Overloaded"),
        _error(500, "api_error", "Internal server error"),
        httpx2.ConnectError("refused"),
    ],
    ids=["overloaded", "server-error", "connect-error"],
)
def test_transient_failures_are_retried_then_succeed(no_sleep, failure):
    server = Server(failure, _message())

    result = _generate(_client(server))

    assert result.parsed_data == ANSWER and len(server.bodies) == 2
    # 這是網路層的重試，不是內容層的：成功的那次仍然是第 1 次嘗試
    assert result.attempt_count == 1


def test_a_timeout_is_not_retried(no_sleep):
    """模型沒回應就不再等第二輪：2026-12-03 實測一個不回應的模型讓呼叫端等滿 300 秒。"""
    server = Server(httpx2.ReadTimeout("slow"), _message())

    with pytest.raises(LLMServiceError) as raised:
        _generate(_client(server))

    assert len(server.bodies) == 1 and raised.value.error_code == "LLM_TIMEOUT"


def test_server_errors_that_outlast_the_retries_are_an_upstream_failure(no_sleep):
    server = Server(*[_error(529, "overloaded_error", "Overloaded")] * 3)

    with pytest.raises(LLMServiceUnavailableError) as raised:
        _generate(_client(server))

    assert len(server.bodies) == 3
    assert raised.value.kind is FailureKind.UPSTREAM and "overloaded_error: Overloaded" in raised.value.message
    assert raised.value.message.startswith("Anthropic API")


def test_rate_limit_waits_as_long_as_the_api_asks(no_sleep):
    """429（速率）：照 retry-after 等了再送。"""
    server = Server(_error(429, "rate_limit_error", "slow down", headers={"retry-after": "3"}), _message())

    _generate(_client(server))

    assert len(server.bodies) == 2
    no_sleep.assert_awaited_once_with(3.0)


def test_rate_limit_that_outlasts_the_retries_is_a_quota_error(no_sleep):
    server = Server(*[_error(429, "rate_limit_error", "slow down")] * 3)

    with pytest.raises(LLMQuotaError) as raised:
        _generate(_client(server))

    assert raised.value.kind is FailureKind.RATE_LIMITED and "Quota" in raised.value.message


@pytest.mark.parametrize(
    "response",
    [
        _error(429, "rate_limit_error", "spend cap", details={"error_code": "enforced_spend_limit_reached"}),
        _error(402, "billing_error", "payment required"),
    ],
    ids=["spend-cap", "billing"],
)
def test_spend_cap_and_billing_problems_are_quota_and_not_retried(no_sleep, response):
    server = Server(response)

    with pytest.raises(LLMQuotaError) as raised:
        _generate(_client(server))

    assert len(server.bodies) == 1
    assert raised.value.kind is FailureKind.QUOTA and "Quota" in raised.value.message


@pytest.mark.parametrize(
    ("status", "error_type", "hint"),
    [
        (401, "authentication_error", "金鑰無效或沒有設定"),
        (403, "permission_error", "金鑰沒有權限"),
        (404, "not_found_error", "模型名稱不存在"),
    ],
)
def test_key_and_model_problems_are_config_errors_with_a_hint(no_sleep, status, error_type, hint):
    server = Server(_error(status, error_type, "nope"))

    with pytest.raises(LLMServiceError) as raised:
        _generate(_client(server))

    assert len(server.bodies) == 1
    assert raised.value.kind is FailureKind.CONFIG and hint in raised.value.message
    assert f"HTTP {status}: {error_type}: nope" in raised.value.message


@pytest.mark.parametrize(("status", "error_type"), [(400, "invalid_request_error"), (413, "request_too_large")])
def test_a_request_the_api_refuses_is_rejected_and_not_retried(no_sleep, status, error_type):
    """400（例如這個模型不收某個 effort、schema 不合格）與 413：再送也一樣，不重試。"""
    server = Server(_error(status, error_type, "output_config.effort: xhigh is not supported"))

    with pytest.raises(LLMServiceError) as raised:
        _generate(_client(server))

    assert len(server.bodies) == 1
    assert raised.value.kind is FailureKind.REJECTED and "xhigh is not supported" in raised.value.message


def test_error_message_never_carries_the_key(no_sleep):
    server = Server(_error(401, "authentication_error", "invalid x-api-key"))

    with pytest.raises(LLMServiceError) as raised:
        _generate(_client(server))

    assert "test-key" not in raised.value.message


def test_unexpected_exception_is_wrapped_with_its_type(no_sleep, caplog):
    client = _client(Server())
    client._send = mock.AsyncMock(side_effect=RuntimeError("boom"))

    with caplog.at_level(logging.ERROR), pytest.raises(LLMServiceError) as raised:
        _generate(client)

    assert raised.value.kind is None and "RuntimeError" in raised.value.message
    assert isinstance(raised.value.__cause__, RuntimeError)


# ----------------------------------------------------------------------
# 建構與端點（Construction and endpoints）
# ----------------------------------------------------------------------


def test_missing_api_key_names_the_setting():
    with pytest.raises(LLMServiceError) as raised:
        AnthropicLLMClient(model=MODEL, endpoint=anthropic_endpoint("claude_api", api_key=None))

    assert raised.value.kind is FailureKind.CONFIG
    assert "LLM_ENDPOINTS__CLAUDE_API__API_KEY 未設定" in raised.value.message


def test_client_rejects_an_endpoint_of_another_type():
    with pytest.raises(LLMServiceError, match="不能使用 openai 類端點 'yinli'"):
        AnthropicLLMClient(model=MODEL, endpoint=openai_endpoint("yinli"))


def test_sdk_client_gets_the_endpoint_key_and_no_retries():
    client = AnthropicLLMClient(model=MODEL, endpoint=anthropic_endpoint(api_key="sk-ant-test"))

    assert client._client.api_key == "sk-ant-test" and client._client.max_retries == 0


def test_factory_builds_this_client_for_an_anthropic_endpoint(use_settings):
    """.env 定義的 anthropic 類端點：工廠建出這個客戶端，預設 effort 與 max_tokens 來自端點自己的設定。"""
    use_settings(
        LLM_ENDPOINTS={
            "anthropic": LLMEndpointSettings(
                type="anthropic", api_key=SecretStr("sk-ant-x"), models=("claude-opus-5-5@medium|high",),
                effort="High", max_tokens="32000",
            )
        }
    )
    endpoint = get_endpoint("anthropic")

    client = factory.create_llm_client(endpoint="anthropic", model=MODEL)

    assert isinstance(client, AnthropicLLMClient)
    assert (endpoint.default_effort, endpoint.max_tokens) == ("high", 32000)
    assert (client.effort, client._max_tokens, client.model_label) == ("high", 32000, f"(anthropic){MODEL}@high")
