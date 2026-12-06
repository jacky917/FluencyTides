"""經由 LLM 服務生成的客戶端。

Tests for ``RemoteLLMClient``: what it sends to the LLM service, the label
it computes before any request, how the service's answer and errors come
back, and that it is still a ``BaseLLMClient`` to every caller.
"""

import asyncio
import logging
import uuid

import httpx
import pytest

from app.core.exceptions import (
    FailureKind,
    LLMQuotaError,
    LLMRefusalError,
    LLMRetryExhaustedError,
    LLMServiceError,
)
from app.infrastructure.call_record import text_llm_calls
from app.infrastructure.llm import catalog, remote_client
from app.infrastructure.llm.base import OMIT_EFFORT, BaseLLMClient
from app.infrastructure.llm.remote_client import RemoteLLMClient
from tests.fake_llm_service import FakeLLMService, error_response

_SCHEMA = {"type": "object", "properties": {"word": {"type": "string"}}, "required": ["word"]}


@pytest.fixture
def service():
    """假的 LLM 服務，端點目錄已經抓好。A fake service with the catalog already fetched."""
    with FakeLLMService().installed() as fake:
        asyncio.run(catalog.refresh())
        fake.requests.clear()
        fake.timeouts.clear()
        yield fake


def _generate(client: RemoteLLMClient):
    return asyncio.run(client.generate_structured_data("SYS", "USER", _SCHEMA))


# ----------------------------------------------------------------------
# 送出的請求（What is sent）
# ----------------------------------------------------------------------


def test_generation_sends_one_request_with_the_contract_body(service):
    client = RemoteLLMClient(endpoint_id=" Claude-Code ", model=" opus ", effort=" LOW ", metadata={"route_key": "jp"})

    result = _generate(client)

    (body,) = service.bodies("/v1/structured")
    request_id = body.pop("request_id")
    assert uuid.UUID(request_id)
    assert body == {
        "endpoint": "claude-code",
        "model": "opus",
        "effort": "low",
        "system_prompt": "SYS",
        "user_prompt": "USER",
        "response_schema": _SCHEMA,
        "metadata": {"route_key": "jp"},
    }
    assert result.parsed_data == {"word": "ok"} and result.raw_content == '{"word": "ok"}'
    assert (result.model_name, result.attempt_count) == ("(claude-code)opus@low", 1)


@pytest.mark.parametrize(
    ("model", "effort", "expected_fields"),
    [
        ("opus", "high", {"effort": "high"}),
        # 明確不傳只對白名單沒寫 effort 的模型成立；opus 帶 omit_effort 會被服務拒絕
        ("haiku", OMIT_EFFORT, {"omit_effort": True}),
        ("opus", None, {}),
        ("opus", "  ", {}),
    ],
    ids=["explicit", "omit", "left-to-the-service", "blank"],
)
def test_effort_has_three_states_on_the_wire(service, model, effort, expected_fields):
    """effort 的三種狀態：明確的值、明確不傳、交給服務決定（兩個欄位都不帶）。"""
    _generate(RemoteLLMClient(endpoint_id="claude-code", model=model, effort=effort))

    (body,) = service.bodies("/v1/structured")
    assert {key: body[key] for key in ("effort", "omit_effort") if key in body} == expected_fields
    assert "metadata" not in body


def test_cache_flag_is_sent_only_when_asked(service):
    """只有要快取時才帶 cache_system_prompt：還沒更新的服務不認得這個欄位。"""
    client = RemoteLLMClient(endpoint_id="claude-code", model="opus")

    _generate(client)
    asyncio.run(client.generate_structured_data("SYS", "USER", _SCHEMA, cache_system_prompt=True))

    plain, cached = service.bodies("/v1/structured")
    assert "cache_system_prompt" not in plain
    assert cached["cache_system_prompt"] is True


def test_each_generation_gets_its_own_request_id(service):
    client = RemoteLLMClient(endpoint_id="yinli", model="m1")

    _generate(client)
    _generate(client)

    first, second = (body["request_id"] for body in service.bodies("/v1/structured"))
    assert first != second


def test_read_timeout_follows_the_endpoints_limit(service):
    """讀取逾時＝端點一次呼叫最久的時間加上排隊的餘裕；不知道上限時用夠長的後備值。"""
    _generate(RemoteLLMClient(endpoint_id="claude-code", model="opus"))
    _generate(RemoteLLMClient(endpoint_id="yinli", model="m1"))
    service.queue("/v1/structured", error_response(502, "LLM_CONFIG", "端點不存在", "config", False))
    with pytest.raises(LLMServiceError):
        _generate(RemoteLLMClient(endpoint_id="not-listed", model="m"))

    assert [timeout["read"] for timeout in service.timeouts] == [1930.0, 420.0, 2900.0]


def test_metadata_can_be_added_after_construction(service):
    client = RemoteLLMClient(endpoint_id="yinli", model="m1", metadata={"route_key": "a"})

    assert client.with_metadata(route_key="b", source="route") is client
    _generate(client)

    assert service.bodies("/v1/structured")[0]["metadata"] == {"route_key": "b", "source": "route"}
    assert client.metadata == {"route_key": "b", "source": "route"}


# ----------------------------------------------------------------------
# 標籤（The label）
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("endpoint_id", "model", "effort", "label", "effective_effort"),
    [
        ("claude-code", "opus", "low", "(claude-code)opus@low", "low"),
        ("claude-code", "opus", None, "(claude-code)opus@high", "high"),
        ("claude-code", "claude-opus-5", "low", "(claude-code)opus-5@low", "low"),
        ("claude-code", "haiku", None, "(claude-code)haiku", None),
        ("claude-code", "haiku", OMIT_EFFORT, "(claude-code)haiku", None),
        ("google", "gemini-3.5-flash", None, "gemini-3.5-flash", None),
        ("yinli", "m1", None, "(yinli)m1", None),
        ("antigravity", "gemini-x", None, "(antigravity)gemini-x@high", "high"),
    ],
)
def test_label_is_known_before_any_request_and_matches_the_service(service, endpoint_id, model, effort, label, effective_effort):
    """標籤在送出請求之前就算得出來，而且和服務回報的一樣。"""
    client = RemoteLLMClient(endpoint_id=endpoint_id, model=model, effort=effort)

    assert client.model_label == label and client.effort == effective_effort
    assert service.requests == []
    if effort != "low" or model != "claude-opus-5":
        assert _generate(client).model_name == label


def test_label_without_a_catalog_uses_the_plain_rule():
    """端點清單不可用：退回單純的 ``(端點)模型@effort``；請求照樣送得出去。"""
    with FakeLLMService().installed() as service:
        client = RemoteLLMClient(endpoint_id="yinli", model="m1")
        with_effort = RemoteLLMClient(endpoint_id="claude-code", model="opus", effort="low")

        assert catalog.current() is None
        assert client.model_label == "(yinli)m1" and client.catalog_endpoint is None
        assert (with_effort.model_label, with_effort.effort) == ("(claude-code)opus@low", "low")
        assert _generate(client).model_name == "(yinli)m1"
        assert service.paths() == ["/v1/structured"]


def test_label_difference_is_logged_and_the_services_label_wins(service, caplog):
    """兩邊算出來的標籤不一樣（規則漂掉、清單過期）：記 ERROR，結果用服務回報的那一個。"""
    service.endpoints[2]["default_effort"] = "low"
    client = RemoteLLMClient(endpoint_id="claude-code", model="opus")

    with caplog.at_level(logging.ERROR, logger=remote_client.__name__):
        result = _generate(client)

    assert client.model_label == "(claude-code)opus@high"
    assert result.model_name == "(claude-code)opus@low"
    assert "模型標籤不一致" in caplog.text and "(claude-code)opus@low" in caplog.text


# ----------------------------------------------------------------------
# 建構（Construction）
# ----------------------------------------------------------------------


def test_building_a_client_sends_nothing_and_checks_only_what_is_local(service):
    """建客戶端不送任何東西：白名單與金鑰由服務在第一個請求把關。"""
    client = RemoteLLMClient(endpoint_id="claude-code", model="not-in-allowlist", effort="ultra")

    assert service.requests == []
    assert isinstance(client, BaseLLMClient)
    assert (client.provider, client.model_name) == ("claude-code", "not-in-allowlist")


@pytest.mark.parametrize(
    ("kwargs", "fragment"),
    [
        ({"endpoint_id": "yinli", "model": "  "}, "模型名為空"),
        ({"endpoint_id": "  ", "model": "m1"}, "端點 ID 為空"),
    ],
)
def test_empty_model_or_endpoint_is_a_config_error(kwargs, fragment):
    with pytest.raises(LLMServiceError) as raised:
        RemoteLLMClient(**kwargs)

    assert raised.value.kind is FailureKind.CONFIG and fragment in raised.value.message


# ----------------------------------------------------------------------
# 失敗（Failures）
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("response", "error_class", "code"),
    [
        (error_response(502, "LLM_QUOTA", "LLM API 回報額度 (Quota)", "quota", False), LLMQuotaError, "LLM_QUOTA"),
        (
            error_response(502, "LLM_REFUSAL", "PROHIBITED_CONTENT LLM API 在所有重試後仍回傳空內容", None, False),
            LLMRefusalError,
            "LLM_REFUSAL",
        ),
        (
            error_response(502, "LLM_RETRY_EXHAUSTED", "LLM API 在所有重試後仍回傳空內容", None, True),
            LLMRetryExhaustedError,
            "LLM_RETRY_EXHAUSTED",
        ),
        (error_response(502, "LLM_CONFIG", "模型 'x' 不在白名單內", "config", False), LLMServiceError, "LLM_CONFIG"),
        (error_response(403, "LLM_CONFIG", "這把 key 不能用這個端點", "config", False), LLMServiceError, "LLM_CONFIG"),
    ],
)
def test_service_errors_keep_their_class_code_and_message(service, response, error_class, code):
    """服務回報的失敗維持原本的類別、代碼與訊息：呼叫端（服務層、TG、腳本）的處理不用改。"""
    message = response.json()["message"]
    service.queue("/v1/structured", response)

    with pytest.raises(LLMServiceError) as raised:
        _generate(RemoteLLMClient(endpoint_id="yinli", model="m1"))

    assert type(raised.value) is error_class
    assert (raised.value.error_code, raised.value.message) == (code, message)


def test_unreachable_service_is_an_llm_error_about_the_service(service):
    service.queue("/v1/structured", *[httpx.ConnectError("refused")] * 3)

    with pytest.raises(LLMServiceError) as raised:
        from unittest import mock

        with mock.patch("asyncio.sleep", new=mock.AsyncMock()):
            _generate(RemoteLLMClient(endpoint_id="yinli", model="m1"))

    assert raised.value.error_code == "LLM_UNREACHABLE" and raised.value.message.startswith("LLM 服務")


@pytest.mark.parametrize(
    "answer",
    [
        {"model_label": "(yinli)m1"},
        {"parsed_data": {"word": "ok"}},
        {"parsed_data": [1, 2], "model_label": "(yinli)m1"},
        {"parsed_data": {"word": "ok"}, "model_label": ""},
    ],
)
def test_success_answer_without_the_result_fields_is_not_a_result(service, answer):
    """200 的回答缺了結果欄位：不當成結果，回報服務的回答不是契約的格式。"""
    service.queue("/v1/structured", httpx.Response(200, json=answer))

    with pytest.raises(LLMServiceError) as raised:
        _generate(RemoteLLMClient(endpoint_id="yinli", model="m1"))

    assert raised.value.error_code == "LLM_UPSTREAM" and "不是契約的格式" in raised.value.message


def test_odd_attempt_count_falls_back_to_one(service):
    good = {"parsed_data": {"word": "ok"}, "model_label": "(yinli)m1", "raw_content": None, "attempt_count": 0}
    service.queue("/v1/structured", httpx.Response(200, json=good))

    result = _generate(RemoteLLMClient(endpoint_id="yinli", model="m1"))

    assert (result.attempt_count, result.raw_content) == (1, "")


# ----------------------------------------------------------------------
# 呼叫紀錄（The call record）
# ----------------------------------------------------------------------


def test_generations_are_recorded_for_the_dashboard(service):
    """儀表板的「最近一次成功／失敗」掛在基底類別上：走 HTTP 的客戶端照樣被記到。"""
    text_llm_calls.clear()
    client = RemoteLLMClient(endpoint_id="yinli", model="m1")

    _generate(client)
    assert text_llm_calls.last_success is not None and text_llm_calls.last_failure is None

    service.queue("/v1/structured", error_response(502, "LLM_QUOTA", "額度用完 (Quota)", "quota", False))
    with pytest.raises(LLMQuotaError):
        _generate(client)

    failure = text_llm_calls.last_failure
    assert failure is not None and "Quota" in failure.error
    assert failure.source == "(yinli)m1"
    text_llm_calls.clear()
