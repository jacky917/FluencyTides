"""純文字生成（POST /v1/text）與非同步模式（mode=async、GET /v1/requests/{id}）。

Tests for plain-text generation and for the async mode. The factory is replaced by a recording fake, so no
provider is called; the clients' own ``generate_text`` is tested against stubbed replies.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest import mock

import pytest
from pydantic import SecretStr

from app import generation
from app.config import LLMEndpointSettings
from app.errors import FailureKind, LLMQuotaError, LLMRefusalError, LLMRetryExhaustedError, LLMServiceError
from app.jobs import JobStore
from app.providers.base import OMIT_EFFORT
from app.providers.result import LLMGenerateResult
from app.providers.text_generation import TextReply, generate_text_with_retries
from tests.conftest import LIMITED_KEY, bearer
from tests.helpers import anthropic_endpoint, gemini_endpoint, openai_endpoint, openai_native_endpoint

_SCHEMA = {"type": "object", "properties": {"word": {"type": "string"}}, "required": ["word"]}


class FakeClient:
    """記下收到什麼的假客戶端；``delay`` 讓它慢一點回答，``error`` 讓它失敗。A recording fake client."""

    def __init__(self, label: str, record: dict) -> None:
        self.model_label = label
        self.record = record

    async def _answer(self) -> None:
        self.record["calls"] += 1
        if self.record["delay"]:
            await asyncio.sleep(self.record["delay"])
        if self.record["error"] is not None:
            raise self.record["error"]

    async def generate_structured_data(self, system_prompt, user_prompt, response_schema, *, cache_system_prompt=False):
        await self._answer()
        return LLMGenerateResult(
            raw_content='{"word": "ok"}', parsed_data={"word": "ok"}, model_name=self.model_label, attempt_count=1
        )

    async def generate_text(self, system_prompt, user_prompt, *, temperature=None):
        self.record["text_args"].append((system_prompt, user_prompt, temperature))
        await self._answer()
        return LLMGenerateResult(raw_content="こんにちは", parsed_data={}, model_name=self.model_label, attempt_count=2)


@pytest.fixture(autouse=True)
def _endpoints(use_settings):
    use_settings(
        LLM_ENDPOINTS={
            "relay": LLMEndpointSettings(
                base_url="https://relay.example/v1", api_key=SecretStr("relay-secret-key"), models=("m1",)
            ),
        },
        LLM_CLAUDE_CODE_MODELS=("opus@low|high",),
        LLM_CLAUDE_CODE_EFFORT="high",
    )


@pytest.fixture
def built(monkeypatch):
    """把工廠換成假的。Replace the factory with a recording fake."""
    record: dict = {"calls": 0, "delay": 0.0, "error": None, "text_args": [], "built": 0}

    def create(*, endpoint, model, effort=None):
        record["built"] += 1
        shown = None if effort in (None, OMIT_EFFORT) else effort
        return FakeClient(f"({endpoint}){model}" + (f"@{shown}" if shown else ""), record)

    monkeypatch.setattr(generation, "create_llm_client", create)
    return record


def _structured(**fields) -> dict:
    return {"endpoint": "relay", "model": "m1", "system_prompt": "S", "user_prompt": "U", "response_schema": _SCHEMA, **fields}


def _text(**fields) -> dict:
    return {"endpoint": "relay", "model": "m1", "system_prompt": "S", "user_prompt": "U", **fields}


# ----------------------------------------------------------------------
# POST /v1/text
# ----------------------------------------------------------------------


def test_text_returns_the_text_and_what_was_used(client, built):
    response = client.post("/v1/text", headers=bearer(), json=_text(temperature=0.7, request_id="t-1"))

    body = response.json()
    assert response.status_code == 200 and response.headers["x-request-id"] == "t-1"
    assert body.pop("duration_ms") >= 0
    assert body == {
        "request_id": "t-1", "text": "こんにちは", "model_label": "(relay)m1", "endpoint": "relay", "model": "m1",
        "effort": None, "resolved_from": "request", "attempt_count": 2,
    }
    assert built["text_args"] == [("S", "U", 0.7)]


def test_text_system_prompt_and_temperature_are_optional(client, built):
    response = client.post("/v1/text", headers=bearer(), json={"endpoint": "relay", "model": "m1", "user_prompt": "U"})

    assert response.status_code == 200 and built["text_args"] == [("", "U", None)]


def test_text_on_an_endpoint_type_without_it_is_a_config_error(client, built):
    """命令列類的端點還不支援純文字：回 LLM_CONFIG，不建客戶端、不佔端點的位子。"""
    response = client.post(
        "/v1/text", headers=bearer(), json={"endpoint": "claude-code", "model": "opus", "user_prompt": "U"}
    )

    body = response.json()
    assert (response.status_code, body["error_code"], body["kind"]) == (502, "LLM_CONFIG", "config")
    assert "還不支援純文字生成" in body["message"] and "supports_text" in body["message"]
    assert built["built"] == 0


@pytest.mark.parametrize(
    "fields",
    [{"user_prompt": ""}, {"temperature": 2.5}, {"temperature": -0.1}, {"response_schema": {}}, {"mode": "later"}],
)
def test_text_malformed_request_is_422(client, built, fields):
    response = client.post("/v1/text", headers=bearer(), json=_text(**fields))

    assert (response.status_code, response.json()["error_code"]) == (422, "LLM_REJECTED")


def test_text_failure_keeps_its_code(client, built):
    built["error"] = LLMRefusalError("LLM API 在所有重試後仍回傳空內容（安全拒答 PROHIBITED_CONTENT）。")

    response = client.post("/v1/text", headers=bearer(), json=_text())

    assert (response.status_code, response.json()["error_code"]) == (502, "LLM_REFUSAL")


def test_endpoint_list_says_which_endpoints_take_text(client):
    by_id = {item["id"]: item for item in client.get("/v1/endpoints", headers=bearer()).json()["endpoints"]}

    assert by_id["relay"]["supports_text"] is True and by_id["claude-code"]["supports_text"] is False


# ----------------------------------------------------------------------
# 非同步模式（The async mode）
# ----------------------------------------------------------------------


def _wait_until_done(client, request_id: str, key=None) -> dict:
    headers = bearer(key) if key else bearer()
    for _ in range(50):
        body = client.get(f"/v1/requests/{request_id}", headers=headers, params={"wait": 1}).json()
        if body.get("status") != "running":
            return body
    raise AssertionError("背景的請求一直沒有結束")


def test_async_structured_answers_202_then_the_result_is_the_sync_body(client, built):
    """mode=async：立刻回 202；做完之後 result 就是同步模式會回的 body。"""
    built["delay"] = 0.2
    accepted = client.post("/v1/structured", headers=bearer(), json=_structured(mode="async", request_id="a-1"))
    running = client.get("/v1/requests/a-1", headers=bearer()).json()
    done = _wait_until_done(client, "a-1")

    assert accepted.status_code == 202 and accepted.headers["x-request-id"] == "a-1"
    assert accepted.json() == {"request_id": "a-1", "status": "running", "status_url": "/v1/requests/a-1"}
    assert (running["status"], running["result"], running["error"], running["http_status"]) == ("running", None, None, None)
    assert (done["status"], done["kind"], done["http_status"], done["error"]) == ("done", "structured", 200, None)
    assert done["finished_at"] is not None
    result = done["result"]
    assert result.pop("duration_ms") >= 0
    assert result == {
        "request_id": "a-1", "parsed_data": {"word": "ok"}, "raw_content": '{"word": "ok"}',
        "model_label": "(relay)m1", "endpoint": "relay", "model": "m1", "effort": None,
        "resolved_from": "request", "attempt_count": 1,
    }


def test_async_text_works_the_same_way(client, built):
    accepted = client.post("/v1/text", headers=bearer(), json=_text(mode="async", request_id="a-text"))
    done = _wait_until_done(client, "a-text")

    assert accepted.status_code == 202
    assert (done["kind"], done["status"], done["result"]["text"]) == ("text", "done", "こんにちは")


def test_wait_returns_as_soon_as_the_request_ends(client, built):
    """帶 wait 的查詢：請求一結束就回答，不會等滿。"""
    built["delay"] = 0.2
    client.post("/v1/structured", headers=bearer(), json=_structured(mode="async", request_id="a-wait"))

    started = time.monotonic()
    body = client.get("/v1/requests/a-wait", headers=bearer(), params={"wait": 30}).json()

    assert body["status"] == "done" and time.monotonic() - started < 10


def test_async_failure_is_kept_with_the_status_the_sync_call_would_get(client, built):
    built["error"] = LLMQuotaError.of(FailureKind.QUOTA, "LLM API 額度或速率限制（Quota）: HTTP 429")
    client.post("/v1/structured", headers=bearer(), json=_structured(mode="async", request_id="a-fail"))

    done = _wait_until_done(client, "a-fail")

    assert (done["status"], done["http_status"], done["result"]) == ("failed", 502, None)
    assert (done["error"]["error_code"], done["error"]["kind"], done["error"]["retryable"]) == ("LLM_QUOTA", "quota", False)
    assert "Quota" in done["error"]["message"]


def test_async_failure_reaches_the_log(client, built, caplog):
    """結果只在記憶體留一段時間：非同步請求失敗的原因也要進 log。"""
    import logging

    built["error"] = LLMQuotaError.of(FailureKind.QUOTA, "LLM API 額度或速率限制（Quota）: HTTP 429")

    with caplog.at_level(logging.WARNING, logger="app.jobs"):
        client.post("/v1/structured", headers=bearer(), json=_structured(mode="async", request_id="a-log"))
        _wait_until_done(client, "a-log")

    assert any(
        "非同步請求失敗 request_id=a-log" in record.getMessage() and "HTTP 429" in record.getMessage()
        for record in caplog.records
    )


def test_same_request_id_is_not_run_twice(client, built):
    """同一個 request_id 再送一次：不重新生成，回的是已經存在的那一次的狀態。"""
    first = client.post("/v1/structured", headers=bearer(), json=_structured(mode="async", request_id="a-dup"))
    _wait_until_done(client, "a-dup")
    again = client.post("/v1/structured", headers=bearer(), json=_structured(mode="async", request_id="a-dup"))

    assert (first.status_code, again.status_code) == (202, 202)
    assert again.json()["status"] == "done" and built["calls"] == 1


def test_problems_with_the_choice_fail_at_once_instead_of_202(client, built):
    """選擇本身有問題（這把 key 不能用、模型不在白名單）：送出的當下就回錯誤，沒有背景的請求。"""
    forbidden = client.post(
        "/v1/structured", headers=bearer(LIMITED_KEY),
        json=_structured(endpoint="claude-code", model="opus", effort="low", mode="async", request_id="a-403"),
    )
    not_listed = client.post(
        "/v1/structured", headers=bearer(), json=_structured(model="nope", mode="async", request_id="a-502")
    )

    assert forbidden.status_code == 403 and (not_listed.status_code, not_listed.json()["error_code"]) == (502, "LLM_CONFIG")
    assert client.get("/v1/requests/a-502", headers=bearer()).status_code == 404
    assert built["calls"] == 0


def test_a_request_is_only_visible_to_the_key_that_sent_it(client, built, use_settings):
    use_settings(LLM_ENDPOINTS={
        "relay": LLMEndpointSettings(base_url="https://relay.example/v1", api_key=SecretStr("k"), models=("m1",)),
    })
    client.post("/v1/structured", headers=bearer(), json=_structured(mode="async", request_id="a-mine"))
    _wait_until_done(client, "a-mine")

    other = client.get("/v1/requests/a-mine", headers=bearer(LIMITED_KEY))

    assert (other.status_code, other.json()["error_code"]) == (404, "LLM_REJECTED")


def test_unknown_request_is_404_and_needs_a_key(client):
    unknown = client.get("/v1/requests/never-sent", headers=bearer())

    assert (unknown.status_code, unknown.json()["error_code"]) == (404, "LLM_REJECTED")
    assert "沒有請求 'never-sent'" in unknown.json()["message"]
    assert client.get("/v1/requests/never-sent").status_code == 401
    assert client.get("/v1/requests/x", headers=bearer(), params={"wait": 61}).status_code == 422


def test_sync_requests_are_not_recorded(client, built):
    client.post("/v1/structured", headers=bearer(), json=_structured(request_id="s-1"))

    assert client.get("/v1/requests/s-1", headers=bearer()).status_code == 404


def test_async_without_a_request_id_gets_one(client, built):
    accepted = client.post("/v1/text", headers=bearer(), json=_text(mode="async")).json()

    assert accepted["request_id"] and accepted["status_url"] == f"/v1/requests/{accepted['request_id']}"
    assert _wait_until_done(client, accepted["request_id"])["status"] == "done"


# ----------------------------------------------------------------------
# JobStore
# ----------------------------------------------------------------------


def test_store_forgets_finished_jobs_after_the_retention_time():
    async def scenario() -> tuple[bool, bool]:
        store = JobStore(ttl_seconds=100, max_jobs=10)

        async def run() -> dict:
            return {"ok": True}

        job, _ = store.submit("app", "r1", "text", run)
        await store.wait(job, 5)
        kept = store.get("app", "r1") is not None
        job._finished_monotonic -= 101  # 假裝已經過了保留時間
        return kept, store.get("app", "r1") is None

    assert asyncio.run(scenario()) == (True, True)


def test_store_refuses_new_jobs_when_full_and_frees_room_as_results_expire():
    from app.errors.api import ApiError

    async def scenario() -> tuple[int, str, bool]:
        store = JobStore(ttl_seconds=100, max_jobs=1)

        async def run() -> dict:
            return {}

        job, _ = store.submit("app", "r1", "text", run)
        await store.wait(job, 5)
        with pytest.raises(ApiError) as raised:
            store.submit("app", "r2", "text", run)
        job._finished_monotonic -= 101
        _, created = store.submit("app", "r2", "text", run)
        await store.close()
        return raised.value.status_code, raised.value.error.error_code, created

    assert asyncio.run(scenario()) == (503, "LLM_UPSTREAM", True)


def test_store_cancels_running_jobs_on_close():
    async def scenario() -> tuple[str, int | None]:
        store = JobStore(ttl_seconds=100, max_jobs=10)

        async def run() -> dict:
            await asyncio.sleep(60)
            return {}

        job, _ = store.submit("app", "r1", "structured", run)
        await asyncio.sleep(0)
        await store.close()
        return job.status, job.http_status

    assert asyncio.run(scenario()) == ("failed", 503)


def test_store_keeps_an_unexpected_error_as_a_500(caplog):
    async def scenario() -> tuple[str, int | None, str]:
        store = JobStore(ttl_seconds=100, max_jobs=10)

        async def run() -> dict:
            raise RuntimeError("boom")

        job, _ = store.submit("app", "r1", "structured", run)
        await store.wait(job, 5)
        return job.status, job.http_status, job.error.message

    status, http_status, message = asyncio.run(scenario())
    assert (status, http_status) == ("failed", 500) and "RuntimeError" in message
    assert "背景生成發生未預期的錯誤" in caplog.text


# ----------------------------------------------------------------------
# 純文字的共用規則（The rules every client shares）
# ----------------------------------------------------------------------


def _ask(*replies: TextReply):
    queue = list(replies)

    async def ask() -> TextReply:
        return queue.pop(0)

    return ask


def _run_text(*replies: TextReply, refusal_is_final: bool = False, hint: str = ""):
    with mock.patch("asyncio.sleep", new=mock.AsyncMock()):
        return asyncio.run(
            generate_text_with_retries(
                _ask(*replies), model_label="(x)m", attempts=3, delay=2, refusal_is_final=refusal_is_final,
                truncation_hint=hint,
            )
        )


def test_text_rules_first_usable_answer_wins():
    result = _run_text(TextReply(""), TextReply("hello", "stop"))

    assert (result.raw_content, result.parsed_data, result.attempt_count, result.model_name) == ("hello", {}, 2, "(x)m")


def test_text_rules_empty_after_every_attempt():
    with pytest.raises(LLMRetryExhaustedError, match="LLM API 在所有重試後仍回傳空內容（finish_reason=stop）"):
        _run_text(*[TextReply("", "stop")] * 3)


def test_text_rules_refusal_is_asked_again_unless_it_is_final():
    recovered = _run_text(TextReply("", "SAFETY", refused=True), TextReply("ok"))
    with pytest.raises(LLMRefusalError) as raised:
        _run_text(TextReply("partial", "refusal", refused=True), TextReply("ok"), refusal_is_final=True)
    with pytest.raises(LLMRefusalError):
        _run_text(*[TextReply("", "SAFETY", refused=True)] * 3)

    assert recovered.attempt_count == 2
    assert "PROHIBITED_CONTENT" in str(raised.value) and "finish_reason=refusal" in str(raised.value)


def test_text_rules_a_cut_off_answer_is_never_passed_on():
    with pytest.raises(LLMRetryExhaustedError) as raised:
        _run_text(TextReply("half an ans", "length", truncated=True), TextReply("ok"), hint="可以降低 effort。")

    assert "被輸出上限截斷（finish_reason=length）" in str(raised.value) and "可以降低 effort" in str(raised.value)
    assert "LLM API 在所有重試後仍回傳空內容" not in str(raised.value)


# ----------------------------------------------------------------------
# 四個客戶端各自怎麼組請求、怎麼讀回答（How each client sends and reads）
# ----------------------------------------------------------------------


def _completion(content, finish_reason="stop", refusal=None):
    message = SimpleNamespace(content=content, refusal=refusal)
    return SimpleNamespace(choices=[SimpleNamespace(finish_reason=finish_reason, message=message)], id="c", model="m")


def test_openai_compatible_client_sends_no_response_format():
    from app.providers.client import LLMClient

    client = LLMClient(model="m1", endpoint=openai_endpoint("yinli"))
    create = mock.AsyncMock(return_value=_completion("hello"))
    client._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    result = asyncio.run(client.generate_text("SYS", "USER", temperature=0.3))

    kwargs = create.await_args.kwargs
    assert result.raw_content == "hello" and result.model_name == "(yinli)m1"
    assert kwargs["messages"] == [{"role": "system", "content": "SYS"}, {"role": "user", "content": "USER"}]
    assert kwargs["temperature"] == 0.3 and "response_format" not in kwargs
    assert kwargs["extra_body"] is not None  # 中轉站照樣收到 safety_settings


def test_openai_compatible_client_reads_refusal_and_truncation():
    from app.providers.client import LLMClient

    client = LLMClient(model="m1", endpoint=openai_endpoint("google"))
    create = mock.AsyncMock(return_value=_completion("half", finish_reason="length"))
    client._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    with pytest.raises(LLMRetryExhaustedError, match="截斷"):
        asyncio.run(client.generate_text("", "USER"))

    kwargs = create.await_args.kwargs
    assert kwargs["messages"] == [{"role": "user", "content": "USER"}] and "temperature" not in kwargs
    assert kwargs["extra_body"] is None  # google：不送 safety_settings


def test_openai_native_client_sends_reasoning_effort_and_stops_on_refusal():
    from app.providers.openai_native_client import OpenAINativeLLMClient

    client = OpenAINativeLLMClient(model="gpt-5", effort="low", endpoint=openai_native_endpoint())
    create = mock.AsyncMock(return_value=_completion(None, refusal="I can't help with that."))
    client._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    with pytest.raises(LLMRefusalError):
        asyncio.run(client.generate_text("SYS", "USER"))

    kwargs = create.await_args.kwargs
    assert create.await_count == 1 and kwargs["reasoning_effort"] == "low"
    assert "response_format" not in kwargs and "temperature" not in kwargs


def test_anthropic_client_sends_effort_without_an_output_format():
    from app.providers.anthropic_client import AnthropicLLMClient

    client = AnthropicLLMClient(model="claude-opus-5-5", effort="medium", endpoint=anthropic_endpoint(max_tokens=2048))
    message = SimpleNamespace(
        stop_reason="end_turn", id="msg", model="claude-opus-5-5",
        content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text="hello")],
    )
    client._send = mock.AsyncMock(return_value=message)

    result = asyncio.run(client.generate_text("SYS", "USER"))

    request = client._send.await_args.args[0]
    assert result.raw_content == "hello" and result.model_name == "(anthropic)claude-opus-5-5@medium"
    assert request == {
        "model": "claude-opus-5-5", "max_tokens": 2048, "messages": [{"role": "user", "content": "USER"}],
        "system": "SYS", "output_config": {"effort": "medium"},
    }


def test_anthropic_client_names_the_setting_when_text_is_cut_off():
    from app.providers.anthropic_client import AnthropicLLMClient

    client = AnthropicLLMClient(model="claude-opus-5-5", endpoint=anthropic_endpoint("work", max_tokens=64))
    message = SimpleNamespace(stop_reason="max_tokens", id="msg", model="m", content=[SimpleNamespace(type="text", text="ha")])
    client._send = mock.AsyncMock(return_value=message)

    with pytest.raises(LLMRetryExhaustedError, match="LLM_ENDPOINTS__WORK__MAX_TOKENS"):
        asyncio.run(client.generate_text("", "USER"))


def test_gemini_client_sends_no_schema_and_keeps_the_safety_settings():
    from app.providers.gemini_native_client import GeminiNativeLLMClient

    with mock.patch("google.genai.Client"):
        client = GeminiNativeLLMClient(model="gemini-x", endpoint=gemini_endpoint("gem"))
    response = SimpleNamespace(
        text="hello", prompt_feedback=None, candidates=[SimpleNamespace(finish_reason="STOP")],
        response_id="r", model_version="v",
    )
    client._request = mock.AsyncMock(return_value=response)

    result = asyncio.run(client.generate_text("SYS", "USER", temperature=0.5))

    user_prompt, config, _started = client._request.await_args.args
    assert result.raw_content == "hello" and user_prompt == "USER"
    assert (config.system_instruction, config.temperature) == ("SYS", 0.5)
    assert config.response_mime_type is None and config.response_json_schema is None
    assert len(config.safety_settings) == 4


def test_a_client_without_text_refuses_with_a_config_error():
    """命令列類的客戶端沒有覆寫 generate_text：基底的實作回 LLM_CONFIG。"""
    from app.providers.base import BaseLLMClient

    class Plain(BaseLLMClient):
        ENDPOINT_TYPES = frozenset({"openai"})

        async def generate_structured_data(self, system_prompt, user_prompt, response_schema, *, cache_system_prompt=False):
            raise NotImplementedError

    client = Plain(model="m", endpoint=openai_endpoint("yinli"))

    with pytest.raises(LLMServiceError) as raised:
        asyncio.run(client.generate_text("", "U"))

    assert raised.value.kind is FailureKind.CONFIG and "還不支援純文字生成" in raised.value.message
