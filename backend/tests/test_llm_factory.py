"""工廠的測試：後端建立的每個客戶端都是經由 LLM 服務的 ``RemoteLLMClient``。

Tests for ``create_llm_client``: every client the backend builds goes through the LLM service, the ``.env``
layer supplies the endpoint and the model when no override is given, and overrides apply to the returned
instance only. Which provider client handles a request is decided inside the service and is tested there.
"""

from __future__ import annotations

import asyncio

import pytest

from app.core.config import settings
from app.core.exceptions import FailureKind, LLMServiceError
from app.infrastructure.llm import catalog, routing
from app.infrastructure.llm.base import OMIT_EFFORT, BaseLLMClient
from app.infrastructure.llm.factory import (
    ANTIGRAVITY_PROVIDER,
    CLAUDE_CODE_PROVIDER,
    create_llm_client,
    is_cli_provider,
)
from app.infrastructure.llm.remote_client import RemoteLLMClient
from tests.fake_llm_service import FakeLLMService, endpoint

_SCHEMA: dict[str, object] = {"type": "object", "properties": {"word": {"type": "string"}}, "required": ["word"]}


def _generate(client: BaseLLMClient):
    return asyncio.run(client.generate_structured_data("system", "user", _SCHEMA))


def test_env_layer_supplies_endpoint_and_model(monkeypatch):
    """沒有覆寫：端點是正規化後的 LLM_PROVIDER，模型是 LLM_MODEL_NAME；什麼都不會送出去。"""
    monkeypatch.setattr(settings, "LLM_PROVIDER", " YinLi ")
    monkeypatch.setattr(settings, "LLM_MODEL_NAME", "m1")
    with FakeLLMService().installed() as service:
        client = create_llm_client()

        assert isinstance(client, RemoteLLMClient)
        assert (client.provider, client.model_name, client.effort) == ("yinli", "m1", None)
        assert service.requests == []


def test_overrides_apply_to_the_returned_instance_only(monkeypatch):
    """覆寫只作用在回傳的實例：settings 不變，下一個不帶覆寫的客戶端仍是 .env 那一層。"""
    monkeypatch.setattr(settings, "LLM_PROVIDER", "google")
    monkeypatch.setattr(settings, "LLM_MODEL_NAME", "gemini-3.5-flash")

    overridden = create_llm_client(endpoint="claude-code", model="opus", effort="low")
    plain = create_llm_client()

    assert (overridden.provider, overridden.model_name, overridden.effort) == ("claude-code", "opus", "low")
    assert (plain.provider, plain.model_name) == ("google", "gemini-3.5-flash")
    assert (settings.LLM_PROVIDER, settings.LLM_MODEL_NAME) == ("google", "gemini-3.5-flash")


@pytest.mark.parametrize(
    ("model", "effort", "expected_fields"),
    [
        ("opus", "low", {"effort": "low"}),
        ("opus", None, {}),  # 交給服務用端點的預設：兩個欄位都不帶
        # 明確不傳只對白名單沒寫 effort 的模型成立；opus 帶 omit_effort 會被服務拒絕
        ("haiku", OMIT_EFFORT, {"omit_effort": True}),
    ],
    ids=["explicit", "service-default", "omit"],
)
def test_effort_argument_reaches_the_service_in_three_states(model, effort, expected_fields):
    with FakeLLMService().installed() as service:
        _generate(create_llm_client(endpoint="claude-code", model=model, effort=effort))
        body = service.bodies("/v1/structured")[0]

    assert {key: body[key] for key in ("effort", "omit_effort") if key in body} == expected_fields
    assert (body["endpoint"], body["model"]) == ("claude-code", model)


def test_model_override_keeps_the_env_endpoint(monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "yinli")
    monkeypatch.setattr(settings, "LLM_MODEL_NAME", "m1")

    client = create_llm_client(model="m2")

    assert (client.provider, client.model_name) == ("yinli", "m2")


@pytest.mark.parametrize(
    ("provider", "model", "fragment"),
    [("", "m1", "端點 ID 為空"), ("google", "", "模型名為空"), ("google", "   ", "模型名為空")],
)
def test_empty_env_layer_is_a_config_error(monkeypatch, provider, model, fragment):
    """決定不出端點或模型：建客戶端的時候就報設定有誤（這是唯一在這裡就能發現的錯）。"""
    monkeypatch.setattr(settings, "LLM_PROVIDER", provider)
    monkeypatch.setattr(settings, "LLM_MODEL_NAME", model)

    with pytest.raises(LLMServiceError) as raised:
        create_llm_client()

    assert raised.value.kind is FailureKind.CONFIG and fragment in raised.value.message


def test_a_wrong_setting_is_reported_by_the_service_on_the_first_request():
    """服務不認得的端點：建客戶端不會失敗，第一個請求才由服務回報，錯誤代碼與訊息照轉。"""
    with FakeLLMService().installed():
        client = create_llm_client(endpoint="nowhere", model="m1")

        with pytest.raises(LLMServiceError) as raised:
            _generate(client)

    assert raised.value.kind is FailureKind.CONFIG and "'nowhere' 不存在" in raised.value.message


def test_labels_come_from_the_catalog(llm_whitelist):
    """標籤依服務公布的規則：claude-code 加前綴、帶預設 effort；google 不加前綴。"""
    assert create_llm_client().model_label == "gemini-3.5-flash"
    assert create_llm_client(endpoint="claude-code", model="opus").model_label == "(claude-code)opus@high"
    assert create_llm_client(endpoint="claude-code", model="haiku").model_label == "(claude-code)haiku"
    assert create_llm_client(endpoint="yinli", model="m1").model_label == "(yinli)m1"


# ----------------------------------------------------------------------
# is_cli_provider
# ----------------------------------------------------------------------


def test_cli_provider_follows_the_type_in_the_catalog():
    """端點的類型來自服務的端點清單：自訂 ID 的命令列端點也認得，非命令列的不會被 ID 騙到。"""
    catalog.install(
        catalog.parse_catalog(
            {
                "config_version": "v1",
                "endpoints": [
                    endpoint("my-claude", "claude-code", ("opus@high",)),
                    endpoint("yinli", "openai", ("m1",)),
                    endpoint("agy", "antigravity", ("gemini-x@high",)),
                ],
                "skipped": [],
            }
        )
    )

    assert is_cli_provider("my-claude") and is_cli_provider(" AGY ")
    assert not is_cli_provider("yinli")


def test_cli_provider_falls_back_to_the_id_without_a_catalog():
    """端點清單不可用：內建的命令列端點以類型名當 ID，直接比對 ID。"""
    assert catalog.current() is None
    assert is_cli_provider(CLAUDE_CODE_PROVIDER) and is_cli_provider(ANTIGRAVITY_PROVIDER)
    assert not is_cli_provider("google") and not is_cli_provider("") and not is_cli_provider(None)


# ----------------------------------------------------------------------
# 與路由一起（Together with routing）
# ----------------------------------------------------------------------


def test_routes_use_three_endpoints_at_once(declare_route_key, llm_whitelist, llm_route_db):
    """三個用途各用一個端點：各自的客戶端指向各自的端點與模型，並帶著自己的用途鍵。"""
    from app.services import capability_route_service

    keys = {"t_a": ("yinli", "m1", None), "t_b": ("claude-code", "opus", "low"), "t_c": ("google", "gemini-3.5-flash", None)}
    for key, (provider, model, effort) in keys.items():
        declare_route_key(key)
        asyncio.run(capability_route_service.set_route(key, provider, model, effort, updated_by="test"))

    clients = {key: asyncio.run(routing.client_for(key)) for key in keys}

    assert {key: (c.provider, c.model_name, c.model_label) for key, c in clients.items()} == {
        "t_a": ("yinli", "m1", "(yinli)m1"),
        "t_b": ("claude-code", "opus", "(claude-code)opus@low"),
        "t_c": ("google", "gemini-3.5-flash", "gemini-3.5-flash"),
    }
    assert {key: c.metadata for key, c in clients.items()} == {key: {"route_key": key} for key in keys}
