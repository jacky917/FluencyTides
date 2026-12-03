"""官方 API 客戶端的位址固定：主機的環境變數不能把端點的金鑰導到別的主機。

Tests that the clients for the vendors' own APIs use the official address whatever the host's environment says.
Every SDK reads a base-URL variable when no address is passed (``ANTHROPIC_BASE_URL``, ``OPENAI_BASE_URL``,
``GOOGLE_GEMINI_BASE_URL``) and google-genai also switches to Vertex AI on ``GOOGLE_GENAI_USE_VERTEXAI``; here
all of them point elsewhere, and the clients must ignore them. No request is sent.
"""

from __future__ import annotations

import pytest
from pydantic import SecretStr

from app.audio.senders import GeminiAudioSender
from app.endpoints import Endpoint, ModelOption
from app.providers.anthropic_client import AnthropicLLMClient
from app.providers.gemini_native_client import GeminiNativeLLMClient
from app.providers.official_api import ANTHROPIC_API_URL, GEMINI_API_URL, OPENAI_API_URL
from app.providers.openai_native_client import OpenAINativeLLMClient
from tests.helpers import anthropic_endpoint, gemini_endpoint, openai_native_endpoint

ELSEWHERE = "https://elsewhere.invalid/"


@pytest.fixture(autouse=True)
def hostile_env(monkeypatch):
    """把每個 SDK 會讀的位址變數都指到別處。Point every address variable the SDKs read elsewhere."""
    for name in ("ANTHROPIC_BASE_URL", "OPENAI_BASE_URL", "GOOGLE_GEMINI_BASE_URL", "GOOGLE_VERTEX_BASE_URL"):
        monkeypatch.setenv(name, ELSEWHERE)
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")


def test_anthropic_client_ignores_anthropic_base_url():
    client = AnthropicLLMClient(model="claude-test", endpoint=anthropic_endpoint())
    assert str(client._client.base_url).rstrip("/") == ANTHROPIC_API_URL


def test_openai_native_client_ignores_openai_base_url():
    client = OpenAINativeLLMClient(model="gpt-test", endpoint=openai_native_endpoint())
    assert str(client._client.base_url).rstrip("/") == OPENAI_API_URL


def _assert_gemini_api(sdk_client) -> None:
    api_client = sdk_client._api_client
    assert api_client.vertexai is False, "GOOGLE_GENAI_USE_VERTEXAI 不能讓它改走 Vertex AI"
    assert api_client._http_options.base_url == GEMINI_API_URL
    assert api_client._http_options.api_version, "傳了 http_options 也要保留 SDK 預設的 API 版本"


def test_gemini_native_client_ignores_the_google_environment():
    client = GeminiNativeLLMClient(model="gemini-test", effort=None, endpoint=gemini_endpoint())
    _assert_gemini_api(client._client)


def test_gemini_audio_sender_ignores_the_google_environment():
    endpoint = Endpoint(
        id="audio",
        type="gemini-native",
        api_key=SecretStr("k"),
        audio_models=(ModelOption("m"),),
        api_key_setting="LLM_ENDPOINTS__AUDIO__API_KEY",
    )
    sender = GeminiAudioSender(endpoint=endpoint, model="m")
    _assert_gemini_api(sender._client)
