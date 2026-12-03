"""客戶端工廠的測試：端點 → 客戶端。

Tests for the client factory: the endpoint decides the client class, and
the endpoint's own URL, key and safety setting reach the client. Carried
over from the FluencyTides backend, without the cases of the legacy
single-set settings (here a client is always built for a named endpoint).
"""

import asyncio
import json
from unittest import mock

import httpx
import openai
import pytest
from pydantic import SecretStr

from app import factory
from app.config import LLMEndpointSettings
from app.endpoints import get_endpoint
from app.errors import FailureKind, LLMServiceError
from app.factory import create_llm_client
from app.providers.antigravity_client import AntigravityLLMClient
from app.providers.base import OMIT_EFFORT
from app.providers.claude_code_client import ClaudeCodeLLMClient
from app.providers.client import LLMClient
from app.providers.gemini_native_client import GeminiNativeLLMClient

_REGISTERED = list(factory._REGISTRY.items())


@pytest.fixture
def endpoint_env(tmp_path, use_settings):
    """端點測試的設定：中轉站 yinli / or2、google、gemini-native 端點 gem、兩個 CLI 的白名單。

    兩個 CLI 的工作目錄指到暫存目錄、關閉審計與 HOME 隔離，讓 CLI 客戶端可以在測試中建立。
    回傳 ``use_settings``，個別測試可以再覆寫。
    """
    use_settings(
        LLM_ENDPOINTS={
            "yinli": LLMEndpointSettings(
                base_url="https://yinli.example/v1/", api_key=SecretStr("yinli-key"), models=("m1",)
            ),
            "or2": LLMEndpointSettings(
                base_url="https://or2.example/v1/", api_key=SecretStr("or2-key"), models=("m2",)
            ),
            "google": LLMEndpointSettings(
                base_url="https://google.example/v1/", api_key=SecretStr("google-key"), models=("gemini-3.5-flash",)
            ),
            "gem": LLMEndpointSettings(
                type="gemini-native", api_key=SecretStr("gem-key"), models=("gemini-3.5-flash",)
            ),
            "anthropic": LLMEndpointSettings(
                type="anthropic", api_key=SecretStr("anthropic-key"), models=("claude-opus-5-5@low|high",)
            ),
            "oai": LLMEndpointSettings(
                type="openai-native", api_key=SecretStr("oai-key"), models=("gpt-5@low|high",)
            ),
            "broken": LLMEndpointSettings(type="opneai", base_url="https://x.example/v1/", api_key=SecretStr("k")),
        },
        LLM_CLAUDE_CODE_MODELS=("opus@low|high", "haiku"),
        LLM_ANTIGRAVITY_MODELS=("gemini-x@low|high",),
        LLM_CLAUDE_CODE_EFFORT="high",
        LLM_ANTIGRAVITY_EFFORT="high",
        LLM_CLAUDE_CODE_OAUTH_TOKEN="",
        LLM_CLAUDE_CODE_WORKDIR=str(tmp_path / "cc"),
        LLM_CLAUDE_CODE_AUDIT_DIR="",
        LLM_ANTIGRAVITY_WORKDIR=str(tmp_path / "agy"),
        LLM_ANTIGRAVITY_AUDIT_DIR="",
        LLM_ANTIGRAVITY_ISOLATE_HOME=False,
    )
    return use_settings


def test_two_relays_use_their_own_url_and_key(endpoint_env):
    """兩家 openai 類端點同時可用，各自用自己的網址、金鑰，標籤前綴為各自的 ID。"""
    yinli = create_llm_client(endpoint="yinli", model="m1")
    or2 = create_llm_client(endpoint="or2", model="m2")

    assert isinstance(yinli, LLMClient) and isinstance(or2, LLMClient)
    assert str(yinli._client.base_url) == "https://yinli.example/v1/"
    assert yinli._client.api_key == "yinli-key"
    assert str(or2._client.base_url) == "https://or2.example/v1/"
    assert or2._client.api_key == "or2-key"
    assert yinli.model_label == "(yinli)m1"
    assert or2.model_label == "(or2)m2"


def test_google_endpoint_keeps_the_bare_label(endpoint_env):
    """ID 是 google 的端點：標籤不加前綴，預設不送 safety_settings。"""
    client = create_llm_client(endpoint=" Google ", model="gemini-3.5-flash")

    assert client.model_label == "gemini-3.5-flash"
    assert client._supports_safety_settings is False


@pytest.mark.parametrize(
    ("safety", "expect_in_body"),
    [(None, True), (False, False), ("true", True)],
    ids=["default-relay", "override-off", "override-on"],
)
def test_safety_settings_reach_request_body(endpoint_env, safety, expect_in_body):
    """端點的 safety_settings 設定實際反映在送出的請求 body（傳輸層驗證）。"""
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(200, json={
            "id": "x", "object": "chat.completion", "created": 0, "model": "m1",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": '{"ok": true}'}}],
        })

    endpoint_env(
        LLM_ENDPOINTS={
            "relay": LLMEndpointSettings(
                base_url="https://relay.example/v1/", api_key=SecretStr("k"), models=("m1",), safety_settings=safety
            ),
        }
    )
    client = create_llm_client(endpoint="relay", model="m1")
    client._client = openai.AsyncOpenAI(
        api_key="k", base_url="https://relay.example/v1/", max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    asyncio.run(client.generate_structured_data("SYS", "USER", {"type": "object", "properties": {}}))

    assert ("safety_settings" in captured[0]) is expect_in_body


def test_gemini_native_endpoint_uses_its_own_key(endpoint_env):
    """gemini-native 端點用自己的金鑰。"""
    with mock.patch("google.genai.Client") as fake_sdk:
        client = create_llm_client(endpoint="gem", model="gemini-3.5-flash")

    fake_sdk.assert_called_once()
    assert fake_sdk.call_args.kwargs["api_key"] == "gem-key"
    assert isinstance(client, GeminiNativeLLMClient)
    assert client.model_label == "(gem)gemini-3.5-flash"


def test_unknown_endpoint_raises(endpoint_env):
    """端點未定義時拋 LLM_CONFIG，說明未在服務的 .env 定義。"""
    with pytest.raises(LLMServiceError, match="未在 LLM 服務的 .env 定義") as raised:
        create_llm_client(endpoint="missing", model="x")

    assert raised.value.kind is FailureKind.CONFIG


def test_skipped_endpoint_error_carries_the_reason(endpoint_env):
    """端點因為設定有誤被跳過：錯誤直接說明原因，不必去翻啟動 log。"""
    with pytest.raises(LLMServiceError) as raised:
        create_llm_client(endpoint="broken", model="x")

    assert "LLM_ENDPOINTS__BROKEN 設定有誤已被跳過" in str(raised.value)
    assert "TYPE='opneai' 無效" in str(raised.value)


def test_missing_key_or_url_error_names_the_setting():
    """端點缺金鑰或網址（工廠之外直接建構時）：錯誤訊息點名是哪個設定。"""
    from tests.helpers import openai_endpoint

    with pytest.raises(LLMServiceError, match="LLM_ENDPOINTS__YINLI__API_KEY 未設定"):
        LLMClient(model="m", endpoint=openai_endpoint("yinli", api_key=None))
    with pytest.raises(LLMServiceError, match="LLM_ENDPOINTS__YINLI__BASE_URL 未設定"):
        LLMClient(model="m", endpoint=openai_endpoint("yinli", base_url=None))


@pytest.mark.parametrize(("endpoint_type", "entry"), _REGISTERED, ids=[key for key, _ in _REGISTERED])
def test_registered_class_receives_the_endpoint(endpoint_env, endpoint_type, entry):
    """每個註冊類別的建構子都收得到端點、模型與 effort（日後新增的類別忘了收會在此失敗）。"""
    endpoint_id = {"openai": "yinli", "gemini-native": "gem", "openai-native": "oai"}.get(
        endpoint_type, endpoint_type
    )
    target = f"app.providers.{entry.module}.{entry.class_name}"
    with mock.patch(target) as fake_cls:
        client = create_llm_client(endpoint=endpoint_id, model="x", effort=None)

    assert client is fake_cls.return_value
    kwargs = fake_cls.call_args.kwargs
    assert (kwargs["model"], kwargs["effort"]) == ("x", None)
    assert (kwargs["endpoint"].id, kwargs["endpoint"].type) == (endpoint_id, endpoint_type)


def test_client_rejects_endpoint_of_another_type(endpoint_env):
    """客戶端只接受自己類型的端點：Gemini 客戶端不會拿中轉站的金鑰去打 Google。"""
    with pytest.raises(LLMServiceError, match="不能使用 openai 類端點 'yinli'"):
        GeminiNativeLLMClient(model="m1", endpoint=get_endpoint("yinli"))
    with pytest.raises(LLMServiceError, match="不能使用 gemini-native 類端點 'gem'"):
        LLMClient(model="m1", endpoint=get_endpoint("gem"))


@pytest.mark.parametrize(("endpoint_id", "model"), [("yinli", "m1"), ("claude-code", "opus")])
def test_empty_effort_string_still_rejected(endpoint_env, endpoint_id, model):
    """空字串 effort 照舊被拒；「不傳」只能用 OMIT_EFFORT 表達。"""
    with mock.patch.object(ClaudeCodeLLMClient, "_resolve_cli_path", return_value="/fake/claude"), \
         pytest.raises(LLMServiceError):
        create_llm_client(endpoint=endpoint_id, model=model, effort="")


@pytest.mark.parametrize(
    ("endpoint_id", "cli_cls", "model"),
    [
        ("claude-code", ClaudeCodeLLMClient, "opus"),
        ("antigravity", AntigravityLLMClient, "gemini-x"),
    ],
)
@pytest.mark.parametrize(
    ("effort", "expected_effort", "label_suffix"),
    [("low", "low", "@low"), (None, "high", "@high"), (OMIT_EFFORT, None, "")],
    ids=["with-effort", "default-effort", "omit-effort"],
)
def test_cli_endpoint_effort_default_or_none(endpoint_env, endpoint_id, cli_cls, model, effort, expected_effort, label_suffix):
    """CLI 端點：給 effort 時帶 --effort；沒給時用端點的預設；OMIT_EFFORT 時省略，標籤也不帶 @。"""
    with mock.patch.object(cli_cls, "_resolve_cli_path", return_value="/fake/cli"):
        client = create_llm_client(endpoint=endpoint_id, model=model, effort=effort)
        command = client._build_command("SYS", "{}")

    if expected_effort is None:
        assert "--effort" not in command
    else:
        assert command[command.index("--effort") + 1] == expected_effort
    assert client.model_label == f"({endpoint_id}){model}{label_suffix}"


def test_omit_effort_accepted_by_providers_without_effort(endpoint_env):
    """不支援 effort 的 provider 收到 OMIT_EFFORT 視同 None，不拋錯。"""
    client = create_llm_client(endpoint="yinli", model="m1", effort=OMIT_EFFORT)

    assert client.effort is None


def test_effort_on_a_provider_without_effort_is_rejected(endpoint_env):
    """不支援 effort 的 provider 給了 effort：LLM_CONFIG。"""
    with pytest.raises(LLMServiceError, match="effort 僅 claude-code, antigravity.* 類端點支援（openai-compatible 不支援）"):
        create_llm_client(endpoint="yinli", model="m1", effort="high")
