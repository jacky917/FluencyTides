"""後端的假 LLM 服務和真的服務對得上的測試。

Tests that the fake LLM service the backend's tests use (``tests/fake_llm_service.py``) answers as the real
service does, by two files the LLM service publishes and checks against itself:

- ``docs/design/openapi.json``: every answer of the fake has the contract's required fields and no field the
  contract does not have, and every field the backend reads is in the contract.
- ``docs/design/selection_cases.json``: the fake decides the effort and the model label as the service does,
  and so does the label the backend predicts before sending (``Endpoint.effective_effort`` / ``Endpoint.label``).

Together they stand in for most of "run the real service with the backend" (plan §14.2): when the service
changes its contract, a backend test fails instead of the first real request.

後端測試用的假服務（``tests/fake_llm_service.py``）要和真的服務回答得一樣。這裡用 LLM 服務公開、而且自己也拿來
測自己的兩份檔案確認：``openapi.json``（回答的欄位）與 ``selection_cases.json``（effort 與模型標籤的規則）。
服務改了契約時，先壞的是這裡的測試，而不是正式機的第一個請求。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.infrastructure.llm import catalog
from app.infrastructure.llm.endpoints import get_endpoint
from app.infrastructure.llm.remote_client import RemoteLLMClient
from tests.fake_llm_service import WHITELIST_ENDPOINTS, FakeLLMService, endpoint, error_response

_DESIGN = Path(__file__).resolve().parents[2] / "llm-service" / "llm_service" / "docs" / "design"
_OPENAPI = json.loads((_DESIGN / "openapi.json").read_text(encoding="utf-8"))
_SCHEMAS: dict[str, Any] = _OPENAPI["components"]["schemas"]
_SELECTION = json.loads((_DESIGN / "selection_cases.json").read_text(encoding="utf-8"))

#: 後端會讀的欄位（``remote_client``、``catalog``、``service_api``、``health``、``RemoteListenEvaluator``）
#: The fields the backend reads, per contract schema.
_FIELDS_THE_BACKEND_READS: dict[str, set[str]] = {
    "StructuredResponse": {"parsed_data", "raw_content", "model_label", "attempt_count", "request_id"},
    "EndpointsResponse": {"config_version", "endpoints", "skipped"},
    "EndpointInfo": {
        "id", "type", "listed", "models", "audio_models", "audio_transport", "supports_effort", "default_effort",
        "label", "max_duration_seconds", "ready", "problem",
    },
    "LabelRule": {"prefix", "strip_model_prefix"},
    "ModelInfo": {"name", "efforts"},
    "SkippedEndpoint": {"id", "reason"},
    "HealthResponse": {"git_sha"},
    "CheckResponse": {"model_label", "detail"},
    "ErrorResponse": {"error_code", "message", "kind", "retryable"},
    "Body_audio_structured_v1_audio_structured_post": {"request", "audio"},
}


def _resolve(schema: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in schema:
        schema = _SCHEMAS[schema["$ref"].rsplit("/", 1)[-1]]
    if "allOf" in schema and len(schema["allOf"]) == 1:
        return _resolve(schema["allOf"][0])
    return schema


_SCALARS: dict[str, tuple[type, ...]] = {
    "string": (str,), "integer": (int,), "number": (int, float), "boolean": (bool,), "null": (type(None),),
}


def _problems(value: Any, schema: dict[str, Any], where: str) -> list[str]:
    """Return how ``value`` breaks ``schema``; an empty list means it fits.

    回傳 ``value`` 哪裡不合 ``schema``；空串列表示符合。只看這個測試在意的部分：型別、必填、多出來的欄位、enum。
    """
    schema = _resolve(schema)
    if "anyOf" in schema:
        found = [_problems(value, member, where) for member in schema["anyOf"]]
        return [] if any(not problems for problems in found) else [f"{where}：不合任何一個 anyOf（{found}）"]
    if "enum" in schema and value not in schema["enum"]:
        return [f"{where}：{value!r} 不在 {schema['enum']}"]
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        if not isinstance(value, dict):
            return [f"{where}：應該是物件，收到 {value!r}"]
        properties = schema.get("properties", {})
        problems = [f"{where}：少了必填欄位 {name}" for name in schema.get("required", []) if name not in value]
        if properties and schema.get("additionalProperties") is not True:
            problems += [f"{where}：契約沒有欄位 {name}" for name in value if name not in properties]
        for name, member in properties.items():
            if name in value:
                problems += _problems(value[name], member, f"{where}.{name}")
        extra = schema.get("additionalProperties")
        if isinstance(extra, dict):
            for name, member in value.items():
                if name not in properties:
                    problems += _problems(member, extra, f"{where}.{name}")
        return problems
    if kind == "array":
        if not isinstance(value, list):
            return [f"{where}：應該是串列，收到 {value!r}"]
        items = schema.get("items", {})
        return [problem for index, item in enumerate(value) for problem in _problems(item, items, f"{where}[{index}]")]
    if kind in _SCALARS:
        if kind != "boolean" and isinstance(value, bool):
            return [f"{where}：應該是 {kind}，收到 {value!r}"]
        return [] if isinstance(value, _SCALARS[kind]) else [f"{where}：應該是 {kind}，收到 {value!r}"]
    return []


def _response_schema(method: str, path: str, status: int) -> dict[str, Any]:
    operation = _OPENAPI["paths"][path][method.lower()]
    return operation["responses"][str(status)]["content"]["application/json"]["schema"]


def _ask(service: FakeLLMService, method: str, path: str, **kwargs: Any) -> httpx.Response:
    request = httpx.Request(method, f"http://llm-service.test{path}", **kwargs)
    request.read()  # multipart 的 body 是串流，先讀進來，假服務才拆得開
    return service(request)


# ----------------------------------------------------------------------
# 回答的欄位（The fields of the answers）
# ----------------------------------------------------------------------


@pytest.mark.parametrize(("schema", "fields"), sorted(_FIELDS_THE_BACKEND_READS.items()))
def test_every_field_the_backend_reads_is_in_the_contract(schema, fields):
    properties = _resolve(_SCHEMAS[schema]).get("properties", {})

    assert fields <= properties.keys(), f"{schema} 沒有 {sorted(fields - properties.keys())}"


def test_the_structured_request_the_backend_sends_is_in_the_contract():
    """後端送出的 ``POST /v1/structured`` body（含快取旗標）符合契約的 StructuredRequest。"""
    with FakeLLMService().installed() as service:
        asyncio.run(catalog.refresh())
        client = RemoteLLMClient(endpoint_id="claude-code", model="opus", effort="low", metadata={"route_key": "jp"})
        asyncio.run(client.generate_structured_data("S", "U", {"type": "object"}, cache_system_prompt=True))
        (body,) = service.bodies("/v1/structured")

    assert body["cache_system_prompt"] is True
    assert _problems(body, _SCHEMAS["StructuredRequest"], "StructuredRequest") == []


@pytest.mark.parametrize(
    ("method", "path", "request_body"),
    [
        ("GET", "/health", None),
        ("GET", "/v1/endpoints", None),
        ("GET", "/v1/status", None),
        ("POST", "/v1/structured", {"endpoint": "claude-code", "model": "opus", "system_prompt": "S"}),
        ("POST", "/v1/check", {"endpoint": "claude-code", "model": "opus", "effort": "low"}),
    ],
)
def test_the_fake_answers_in_the_contract_format(method, path, request_body):
    service = FakeLLMService()
    service.skipped = [{"id": "broken", "reason": "缺 API_KEY"}]

    response = _ask(service, method, path, json=request_body) if request_body else _ask(service, method, path)

    assert response.status_code == 200
    assert _problems(response.json(), _response_schema(method, path, 200), path) == []


def test_the_endpoints_the_tests_build_are_in_the_contract_format():
    """``endpoint()`` helper 組出來的每一種類型都合契約（包括 N1、N2 加的類型）。"""
    endpoints = [
        *WHITELIST_ENDPOINTS,
        endpoint("claude_api", "anthropic", ("claude-opus-5@low|high",), default_effort="low"),
        endpoint("gpt", "openai-native", ("gpt-5@minimal|high",)),
        endpoint("relay", "openai", ("m1",), audio_models=("m-audio",), audio_transport="input_audio"),
    ]
    service = FakeLLMService(endpoints)

    answer = _ask(service, "GET", "/v1/endpoints").json()

    assert _problems(answer, _response_schema("GET", "/v1/endpoints", 200), "/v1/endpoints") == []


def test_audio_answers_and_errors_are_in_the_contract_format():
    service = FakeLLMService()
    request = {"endpoint": "audio", "model": "gemini-3.5-flash", "system_prompt": "S", "response_schema": {}}

    answer = _ask(
        service, "POST", "/v1/audio/structured",
        data={"request": json.dumps(request)}, files={"audio": ("a.ogg", b"OggS", "audio/ogg")},
    )
    error = error_response(502, "LLM_CONFIG", "設定有誤", "config", False)

    assert _problems(answer.json(), _response_schema("POST", "/v1/audio/structured", 200), "audio") == []
    assert _problems(error.json(), _SCHEMAS["ErrorResponse"], "error") == []


# ----------------------------------------------------------------------
# effort 與模型標籤（Effort and the model label）
# ----------------------------------------------------------------------


@pytest.fixture
def selection_service():
    """照 ``selection_cases.json`` 的端點組出假服務，並把端點清單放進後端的目錄。"""
    endpoints = [
        endpoint(item["id"], item["type"], tuple(item["models"]), default_effort=item["effort"])
        for item in _SELECTION["endpoints"]
    ]
    with FakeLLMService(endpoints).installed() as service:
        service.publish()
        yield service


def _check_body(case: dict[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = {"endpoint": case["endpoint"], "model": case["model"]}
    if case["effort"] is not None:
        body["effort"] = case["effort"]
    if case["omit_effort"]:
        body["omit_effort"] = True
    return body


@pytest.mark.parametrize("case", _SELECTION["cases"], ids=lambda case: case["name"])
def test_the_fake_decides_as_the_service_does(selection_service, case):
    response = _ask(selection_service, "POST", "/v1/check", json=_check_body(case))

    expected = case["expect"]
    if "error_code" in expected:
        assert (response.status_code, response.json()["error_code"]) == (502, expected["error_code"])
        return
    assert response.status_code == 200
    assert (response.json()["effort"], response.json()["model_label"]) == (expected["effort"], expected["model_label"])


@pytest.mark.parametrize(
    "case", [case for case in _SELECTION["cases"] if "error_code" not in case["expect"]], ids=lambda case: case["name"]
)
def test_the_backend_predicts_the_label_the_service_reports(selection_service, case):
    """後端在送出之前算的 effort 與標籤，和服務會回報的一樣（服務會拒絕的組合不在這裡：後端只是預測）。"""
    found = get_endpoint(case["endpoint"])
    assert found is not None

    effort = found.effective_effort(case["model"], case["effort"], omit_effort=case["omit_effort"])

    assert (effort, found.label(case["model"], effort)) == (case["expect"]["effort"], case["expect"]["model_label"])
