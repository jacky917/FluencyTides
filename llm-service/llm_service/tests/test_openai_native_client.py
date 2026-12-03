"""OpenAI 官方 API 的客戶端、strict schema 的轉換，以及 openai-native 類端點的設定。

Tests for ``OpenAINativeLLMClient``, the strict-schema conversion it relies on, and how an ``openai-native``
endpoint is read from ``.env``. The real SDK builds every request and parses every response; only the transport
is replaced (``httpx.MockTransport``), so no request leaves the process and no model is called.
"""

from __future__ import annotations

import asyncio
import json
import logging
from unittest import mock

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic import BaseModel, SecretStr

from app import endpoints, factory
from app.audio.senders import OpenAIInputAudioSender, build_audio_sender
from app.catalog import describe_endpoint
from app.config import LLMEndpointSettings
from app.endpoints import get_endpoint, skip_reason
from app.errors import (
    FailureKind,
    LLMQuotaError,
    LLMRefusalError,
    LLMRetryExhaustedError,
    LLMServiceError,
)
from app.providers.base import OMIT_EFFORT
from app.providers.openai_native_client import OpenAINativeLLMClient
from app.providers.openai_strict import NotStrictable, allows_null, drop_added_nulls, to_strict_schema
from app.providers.schema_utils import resolve_json_schema
from app.traits import TRAITS, default_effort_setting, max_duration_seconds
from tests.helpers import openai_endpoint, openai_native_endpoint

MODEL = "gpt-5"


class Detail(BaseModel):
    """巢狀的模型：一個必填、一個選填但不可為 null、一個本來就可為 null。"""

    score: int
    note: str = ""
    source: str | None = None


class Card(BaseModel):
    word: str
    detail: Detail
    tags: list[str] = []
    hints: list[Detail] = []


SCHEMA = Card.model_json_schema()
ANSWER = {
    "word": "ok",
    "detail": {"score": 90, "note": None, "source": None},
    "tags": None,
    "hints": [{"score": 1, "note": "n", "source": None}, {"score": 2, "note": None, "source": "s"}],
}


# ----------------------------------------------------------------------
# strict schema 的轉換（The strict-schema conversion）
# ----------------------------------------------------------------------


def _strict(schema: dict) -> dict:
    return to_strict_schema(resolve_json_schema(schema))


def test_every_object_becomes_closed_with_all_properties_required():
    strict = _strict(SCHEMA)

    assert strict["additionalProperties"] is False and strict["required"] == ["word", "detail", "tags", "hints"]
    detail = strict["properties"]["detail"]
    assert detail["additionalProperties"] is False and detail["required"] == ["score", "note", "source"]
    hint = strict["properties"]["hints"]["anyOf"][0]["items"] if "anyOf" in strict["properties"]["hints"] else (
        strict["properties"]["hints"]["items"]
    )
    assert hint["additionalProperties"] is False
    assert "$ref" not in json.dumps(strict) and "$defs" not in json.dumps(strict)


def test_optional_fields_become_nullable_and_required_ones_do_not():
    strict = _strict(SCHEMA)
    detail = strict["properties"]["detail"]["properties"]

    assert strict["properties"]["word"]["type"] == "string"  # 必填：不動
    assert detail["score"]["type"] == "integer"
    assert detail["note"]["type"] == ["string", "null"]  # 選填、原本不可為 null：改成可為 null
    assert allows_null(detail["source"]) and allows_null(strict["properties"]["tags"])


def test_the_input_schema_is_not_modified():
    resolved = resolve_json_schema(SCHEMA)
    before = json.dumps(resolved, sort_keys=True)

    to_strict_schema(resolved)

    assert json.dumps(resolved, sort_keys=True) == before


def test_keywords_strict_mode_does_not_take_move_into_the_description():
    schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "minLength": 1, "maxLength": 20, "description": "名字"},
            "age": {"type": "integer", "minimum": 0, "maximum": 150},
            "when": {"type": "string", "format": "date"},
            "site": {"type": "string", "format": "uri"},
            "kind": {"oneOf": [{"type": "string"}, {"type": "integer"}]},
        },
        "required": ["name", "age", "when", "site", "kind"],
    }

    properties = to_strict_schema(schema)["properties"]

    assert "minLength" not in properties["name"] and "maxLength" not in properties["name"]
    assert properties["name"]["description"].startswith("名字") and "minLength: 1" in properties["name"]["description"]
    assert (properties["age"]["minimum"], properties["age"]["maximum"]) == (0, 150)  # 數值的限制 strict 模式收
    assert properties["when"]["format"] == "date"
    assert "format" not in properties["site"] and "format: uri" in properties["site"]["description"]
    assert [variant["type"] for variant in properties["kind"]["anyOf"]] == ["string", "integer"]


def test_optional_enum_gets_null_as_a_value_too():
    schema = {"type": "object", "properties": {"level": {"type": "string", "enum": ["a", "b"]}}}

    level = to_strict_schema(schema)["properties"]["level"]

    assert level["type"] == ["string", "null"] and level["enum"] == ["a", "b", None]


def test_single_member_allof_is_inlined():
    """Pydantic 替帶說明的巢狀模型產生單一成員的 allOf：併進來，外層的說明留著。"""
    schema = {
        "type": "object",
        "properties": {
            "detail": {"allOf": [{"type": "object", "properties": {"x": {"type": "string"}}, "required": ["x"]}],
                       "description": "細節"},
        },
        "required": ["detail"],
    }

    detail = to_strict_schema(schema)["properties"]["detail"]

    assert detail["type"] == "object" and detail["description"] == "細節" and detail["required"] == ["x"]


@pytest.mark.parametrize(
    ("schema", "fragment"),
    [
        ({"type": "array", "items": {"type": "string"}}, "最上層必須是 object"),
        ({"type": "object", "properties": {"m": {"type": "object", "additionalProperties": {"type": "string"}}}}, "任意鍵"),
        ({"type": "object", "properties": {"m": {"type": "object"}}}, "任意鍵"),
        ({"type": "object", "properties": {"m": {"allOf": [{"type": "string"}, {"minLength": 1}]}}}, "allOf"),
        ({"type": "object", "properties": {"m": {"not": {"type": "string"}}}}, "not"),
    ],
    ids=["root-not-object", "free-form-dict", "untyped-object", "multi-allof", "not"],
)
def test_schemas_that_cannot_be_made_strict_say_why(schema, fragment):
    with pytest.raises(NotStrictable, match=fragment):
        to_strict_schema(schema)


def test_added_nulls_are_dropped_and_real_nulls_are_kept():
    """模型把選填欄位回答成 null：原本不可為 null 的拿掉（讓呼叫端的預設值生效），本來就可為 null 的留著。"""
    data = json.loads(json.dumps(ANSWER))

    drop_added_nulls(data, resolve_json_schema(SCHEMA))

    assert data == {
        "word": "ok",
        "detail": {"score": 90, "source": None},
        "hints": [{"score": 1, "note": "n", "source": None}, {"score": 2, "source": "s"}],
    }
    assert Card.model_validate(data).detail.note == "" and Card.model_validate(data).tags == []
    with pytest.raises(ValueError):
        Card.model_validate(ANSWER)  # 不拿掉的話，呼叫端自己的驗證會失敗


def test_a_required_null_is_never_dropped():
    schema = {"type": "object", "properties": {"x": {"type": "string"}}, "required": ["x"]}

    assert drop_added_nulls({"x": None}, schema) == {"x": None}


class _Interaction(BaseModel):
    updates: str = ""
    place: str = ""


class _Fill(BaseModel):
    name: str
    interaction: _Interaction | None = None
    history: list[_Interaction] | None = None


def test_nulls_inside_an_optional_nested_model_are_dropped_too():
    """``Model | None`` 的欄位：strict 把它裡面的選填欄位也改成可為 null，回答裡的那些 null 也要拿掉。"""
    schema = resolve_json_schema(_Fill.model_json_schema())
    data = {
        "name": "a",
        "interaction": {"updates": None, "place": "office"},
        "history": [{"updates": None, "place": None}],
    }

    drop_added_nulls(data, schema)

    assert data == {"name": "a", "interaction": {"place": "office"}, "history": [{}]}
    assert _Fill.model_validate(data).interaction.updates == ""
    assert drop_added_nulls({"name": "a", "interaction": None}, schema) == {"name": "a", "interaction": None}


def test_an_any_of_with_several_object_members_is_left_alone():
    """分不出是哪一個物件成員時不猜：原樣保留。"""
    schema = {
        "type": "object",
        "properties": {
            "x": {
                "anyOf": [
                    {"type": "object", "properties": {"a": {"type": "string"}}},
                    {"type": "object", "properties": {"b": {"type": "string"}}},
                ]
            }
        },
        "required": ["x"],
    }

    assert drop_added_nulls({"x": {"a": None}}, schema) == {"x": {"a": None}}


# ----------------------------------------------------------------------
# 假的 Chat Completions（A fake Chat Completions API）
# ----------------------------------------------------------------------


def _completion(content: str | None = json.dumps(ANSWER), *, finish_reason: str = "stop", refusal: str | None = None):
    message = {"role": "assistant", "content": content, "refusal": refusal}
    return httpx.Response(200, json={
        "id": "chatcmpl-test", "object": "chat.completion", "created": 0, "model": MODEL,
        "choices": [{"index": 0, "finish_reason": finish_reason, "message": message}],
    })


def _error(status: int, message: str = "nope", code: str | None = None, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": message, "code": code, "type": code}}, headers=headers)


class Server:
    """假的 API：依序回 ``outcomes``；``bodies`` 記下每個請求的 JSON，``urls`` 記下打到哪裡。"""

    def __init__(self, *outcomes) -> None:
        self.outcomes = list(outcomes)
        self.bodies: list[dict] = []
        self.urls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(request.content))
        self.urls.append(str(request.url))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _client(server: Server, **kwargs) -> OpenAINativeLLMClient:
    endpoint = kwargs.pop("endpoint", None) or openai_native_endpoint()
    client = OpenAINativeLLMClient(model=kwargs.pop("model", MODEL), endpoint=endpoint, **kwargs)
    assert client._client.max_retries == 0, "SDK 自己的重試要關掉"
    assert str(client._client.base_url).startswith("https://api.openai.com/"), "沒有 BASE_URL：用官方的位址"
    client._client = AsyncOpenAI(
        api_key="test-key", max_retries=0, http_client=httpx.AsyncClient(transport=httpx.MockTransport(server))
    )
    return client


def _generate(client: OpenAINativeLLMClient, system: str = "SYSTEM", user: str = "USER", schema: dict | None = None):
    return asyncio.run(client.generate_structured_data(system, user, schema or SCHEMA))


@pytest.fixture
def no_sleep():
    with mock.patch("asyncio.sleep", new=mock.AsyncMock()) as fake:
        yield fake


# ----------------------------------------------------------------------
# 請求與回答（The request and the answer）
# ----------------------------------------------------------------------


def test_request_is_a_strict_json_schema_without_the_relay_safeguards(no_sleep):
    """和 OpenAI 相容類的差別：strict 的 json_schema、不把 schema 抄進系統提示、不送 safety_settings 與取樣參數。"""
    server = Server(_completion())

    result = _generate(_client(server))

    [body] = server.bodies
    assert server.urls == ["https://api.openai.com/v1/chat/completions"]
    assert body["model"] == MODEL
    assert body["messages"] == [{"role": "system", "content": "SYSTEM"}, {"role": "user", "content": "USER"}]
    spec = body["response_format"]["json_schema"]
    assert (body["response_format"]["type"], spec["name"], spec["strict"]) == ("json_schema", "structured_output", True)
    assert spec["schema"] == _strict(SCHEMA)
    assert not {"temperature", "safety_settings", "reasoning_effort", "tools", "extra_body"} & set(body)
    assert result.model_name == MODEL  # 端點 ID 是 openai：標籤不加前綴


def test_nulls_the_strict_schema_introduced_do_not_reach_the_caller(no_sleep):
    result = _generate(_client(Server(_completion())))

    assert result.parsed_data["detail"] == {"score": 90, "source": None} and "tags" not in result.parsed_data
    assert Card.model_validate(result.parsed_data).tags == []
    assert json.loads(result.raw_content) == ANSWER  # 原始文字不動


def test_schema_that_cannot_be_strict_is_sent_non_strict_with_a_warning(no_sleep, caplog):
    """轉不成 strict 的 schema（接受任意鍵的物件）：改以非 strict 送出原本的 schema，並留一則警告。"""
    schema = {"type": "object", "properties": {"extra": {"type": "object", "additionalProperties": {"type": "string"}}}}
    server = Server(_completion('{"extra": null}'))

    with caplog.at_level(logging.WARNING):
        result = _generate(_client(server), schema=schema)

    spec = server.bodies[0]["response_format"]["json_schema"]
    assert spec["strict"] is False and spec["schema"] == schema
    assert "轉不成 OpenAI 的 strict 模式" in caplog.text
    assert result.parsed_data == {"extra": None}  # 非 strict：回答原樣交給呼叫端


def test_empty_system_prompt_is_left_out(no_sleep):
    server = Server(_completion())

    _generate(_client(server), system="")

    assert server.bodies[0]["messages"] == [{"role": "user", "content": "USER"}]


@pytest.mark.parametrize(
    ("effort", "default_effort", "sent", "label"),
    [
        (" Minimal ", None, "minimal", f"{MODEL}@minimal"),
        (None, "high", "high", f"{MODEL}@high"),
        (None, None, None, MODEL),
        (OMIT_EFFORT, "high", None, MODEL),
    ],
    ids=["override", "endpoint-default", "nothing-set", "omit"],
)
def test_effort_is_sent_as_reasoning_effort(no_sleep, effort, default_effort, sent, label):
    server = Server(_completion())
    client = _client(server, effort=effort, endpoint=openai_native_endpoint(default_effort=default_effort))

    result = _generate(client)

    assert server.bodies[0].get("reasoning_effort") == sent
    assert client.effort == sent and result.model_name == label


def test_invalid_effort_is_a_config_error():
    with pytest.raises(LLMServiceError) as raised:
        OpenAINativeLLMClient(model=MODEL, effort="ultra", endpoint=openai_native_endpoint())

    assert raised.value.kind is FailureKind.CONFIG and "effort 覆寫值" in raised.value.message


@pytest.mark.parametrize(
    "response",
    [_completion(None, refusal="I can't help with that."), _completion(None, finish_reason="content_filter")],
    ids=["model-refusal", "content-filter"],
)
def test_refusal_is_raised_at_once(no_sleep, response):
    server = Server(response)

    with pytest.raises(LLMRefusalError) as raised:
        _generate(_client(server))

    assert len(server.bodies) == 1
    assert "LLM API 在所有重試後仍回傳空內容" in str(raised.value) and "PROHIBITED_CONTENT" in str(raised.value)


def test_truncated_output_is_raised_at_once(no_sleep):
    server = Server(_completion('{"word": "ha', finish_reason="length"))

    with pytest.raises(LLMRetryExhaustedError) as raised:
        _generate(_client(server))

    assert len(server.bodies) == 1 and "finish_reason=length" in str(raised.value)
    assert "LLM API 在所有重試後仍回傳空內容" not in str(raised.value)


def test_empty_then_success_counts_attempts(no_sleep):
    server = Server(_completion(None), _completion())

    assert _generate(_client(server)).attempt_count == 2


@pytest.mark.parametrize(
    ("content", "fragment"),
    [(None, "LLM API 在所有重試後仍回傳空內容（finish_reason=stop）"), ("nope", "非有效 JSON 格式"), ("[1]", "頂層為 list")],
)
def test_unusable_content_after_every_attempt_is_retry_exhausted(no_sleep, content, fragment):
    server = Server(*[_completion(content)] * 3)

    with pytest.raises(LLMRetryExhaustedError) as raised:
        _generate(_client(server))

    assert len(server.bodies) == 3 and fragment in str(raised.value)


# ----------------------------------------------------------------------
# 請求失敗（Failed requests）：分類器與重試政策和 OpenAI 相容類共用
# ----------------------------------------------------------------------


def test_transient_failure_is_retried_at_the_transport_level(no_sleep):
    server = Server(_error(500), _completion())

    result = _generate(_client(server))

    assert len(server.bodies) == 2 and result.attempt_count == 1


def test_used_up_quota_is_not_retried(no_sleep):
    server = Server(_error(429, "You exceeded your current quota", code="insufficient_quota"))

    with pytest.raises(LLMQuotaError) as raised:
        _generate(_client(server))

    assert len(server.bodies) == 1 and raised.value.kind is FailureKind.QUOTA
    assert raised.value.message.startswith("OpenAI API")


@pytest.mark.parametrize(("status", "kind"), [(401, FailureKind.CONFIG), (404, FailureKind.CONFIG), (400, FailureKind.REJECTED)])
def test_key_model_and_request_problems_are_not_retried(no_sleep, status, kind):
    server = Server(_error(status, "Unsupported value: 'reasoning_effort'"))

    with pytest.raises(LLMServiceError) as raised:
        _generate(_client(server))

    assert len(server.bodies) == 1 and raised.value.kind is kind


# ----------------------------------------------------------------------
# 端點（The endpoint type）
# ----------------------------------------------------------------------


def _native(**fields) -> LLMEndpointSettings:
    values = {"type": "openai-native", "api_key": SecretStr("sk-x"), "models": ("gpt-5@minimal|low|high", "gpt-4o"), **fields}
    return LLMEndpointSettings(**values)


@pytest.fixture(autouse=True)
def _fresh_reports():
    endpoints._reported_problems.clear()
    yield
    endpoints._reported_problems.clear()


def test_endpoint_is_loaded_and_described(use_settings):
    use_settings(LLM_ENDPOINTS={"openai": _native(effort="low", audio_models=("gpt-4o-audio-preview",))})
    endpoint = get_endpoint("openai")

    info = describe_endpoint(endpoint)

    assert (endpoint.type, endpoint.base_url, endpoint.default_effort, endpoint.max_tokens) == ("openai-native", None, "low", None)
    assert endpoint.audio_transport is None and [m.name for m in endpoint.audio_models] == ["gpt-4o-audio-preview"]
    assert (info.type, info.supports_effort, info.default_effort, info.label.prefix) == ("openai-native", True, "low", "")
    assert [m.name for m in info.audio_models] == ["gpt-4o-audio-preview"] and info.ready is True
    assert default_effort_setting(endpoint) == "LLM_ENDPOINTS__OPENAI__EFFORT"


def test_fields_of_the_compatible_type_are_ignored_with_a_warning(use_settings, caplog):
    use_settings(LLM_ENDPOINTS={"oai": _native(base_url="https://proxy", safety_settings="true", audio_transport="image_url")})

    with caplog.at_level(logging.WARNING, logger=endpoints.__name__):
        endpoint = get_endpoint("oai")

    assert endpoint is not None and (endpoint.base_url, endpoint.send_safety_settings) == (None, False)
    assert "__BASE_URL 對 openai-native 類無效" in caplog.text
    assert "__SAFETY_SETTINGS 對 openai-native 類無效" in caplog.text


def test_wrong_effort_skips_the_endpoint(use_settings):
    use_settings(LLM_ENDPOINTS={"oai": _native(effort="ultra")})

    assert get_endpoint("oai") is None and "EFFORT='ultra' 無效" in skip_reason("oai")


def test_static_facts_and_factory(use_settings):
    use_settings(LLM_ENDPOINTS={"oai": _native()})

    client = factory.create_llm_client(endpoint="oai", model="gpt-5", effort="high")

    traits = TRAITS["openai-native"]
    assert isinstance(client, OpenAINativeLLMClient) and client.model_label == "(oai)gpt-5@high"
    assert (traits.is_cli, traits.supports_effort, traits.request_deadline) == (False, True, 300.0)
    assert max_duration_seconds(get_endpoint("oai")) == 300
    assert "openai-native" in factory.providers_supporting_effort()


def test_client_rejects_an_endpoint_of_the_compatible_type():
    with pytest.raises(LLMServiceError, match="不能使用 openai 類端點 'yinli'"):
        OpenAINativeLLMClient(model=MODEL, endpoint=openai_endpoint("yinli"))


def test_missing_key_names_the_setting():
    with pytest.raises(LLMServiceError, match="LLM_ENDPOINTS__OAI__API_KEY 未設定"):
        OpenAINativeLLMClient(model=MODEL, endpoint=openai_native_endpoint("oai", api_key=None))


def test_audio_goes_through_the_input_audio_sender_at_the_official_address():
    """聽音檔：送法固定是 input_audio，打官方的位址。"""
    sender = build_audio_sender(openai_native_endpoint(audio_models=("gpt-4o-audio-preview",)), "gpt-4o-audio-preview")

    assert type(sender) is OpenAIInputAudioSender
    assert str(sender._client.base_url).startswith("https://api.openai.com/") and sender._client.max_retries == 0


@pytest.mark.parametrize("endpoint_type", ["openai-native", "anthropic"])
def test_an_endpoint_without_a_default_effort_is_still_ready(use_settings, endpoint_type):
    """每個端點各自設的 EFFORT 是選填：沒設時端點照樣可以用（白名單裡帶 effort 的模型由請求指定）。"""
    from app.readiness import endpoint_problem

    use_settings(
        LLM_ENDPOINTS={
            "x": LLMEndpointSettings(type=endpoint_type, api_key=SecretStr("k"), models=("m", "o@high"))
        }
    )

    assert endpoint_problem(get_endpoint("x")) is None
