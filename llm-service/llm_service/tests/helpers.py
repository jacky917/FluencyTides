"""測試共用的端點建構函式。Endpoint builders shared by the tests.

The clients here are always built from an endpoint and a model, so the tests
carried over from the FluencyTides backend (which patched the legacy
single-set settings) build these endpoints instead.
"""

from pydantic import SecretStr

from app.endpoints import (
    TYPE_ANTHROPIC,
    TYPE_ANTIGRAVITY,
    TYPE_CLAUDE_CODE,
    TYPE_GEMINI_NATIVE,
    TYPE_OPENAI,
    TYPE_OPENAI_NATIVE,
    Endpoint,
)


def openai_endpoint(
    endpoint_id: str = "google",
    *,
    api_key: str | None = "test-key",
    base_url: str | None = "http://llm.test/v1",
    send_safety_settings: bool | None = None,
) -> Endpoint:
    """一個 OpenAI 相容的端點；``send_safety_settings`` 沒給時照 ID 的預設規則。An OpenAI-compatible endpoint."""
    if send_safety_settings is None:
        send_safety_settings = endpoint_id not in ("google", "openai")
    return Endpoint(
        id=endpoint_id,
        type=TYPE_OPENAI,
        base_url=base_url,
        api_key=SecretStr(api_key) if api_key else None,
        send_safety_settings=send_safety_settings,
        api_key_setting=f"LLM_ENDPOINTS__{endpoint_id.upper()}__API_KEY",
        base_url_setting=f"LLM_ENDPOINTS__{endpoint_id.upper()}__BASE_URL",
    )


def gemini_endpoint(endpoint_id: str = "gemini-native", *, api_key: str | None = "test-key") -> Endpoint:
    """一個 Gemini 原生的端點。A Gemini-native endpoint."""
    return Endpoint(
        id=endpoint_id,
        type=TYPE_GEMINI_NATIVE,
        api_key=SecretStr(api_key) if api_key else None,
        api_key_setting=f"LLM_ENDPOINTS__{endpoint_id.upper().replace('-', '_')}__API_KEY",
    )


def claude_endpoint() -> Endpoint:
    """內建的 claude-code 端點。The built-in claude-code endpoint."""
    return Endpoint(id=TYPE_CLAUDE_CODE, type=TYPE_CLAUDE_CODE)


def antigravity_endpoint() -> Endpoint:
    """內建的 antigravity 端點。The built-in antigravity endpoint."""
    return Endpoint(id=TYPE_ANTIGRAVITY, type=TYPE_ANTIGRAVITY)


def anthropic_endpoint(
    endpoint_id: str = "anthropic",
    *,
    api_key: str | None = "test-key",
    default_effort: str | None = None,
    max_tokens: int | None = 16000,
) -> Endpoint:
    """一個 Anthropic API 的端點。An Anthropic API endpoint."""
    return Endpoint(
        id=endpoint_id,
        type=TYPE_ANTHROPIC,
        api_key=SecretStr(api_key) if api_key else None,
        api_key_setting=f"LLM_ENDPOINTS__{endpoint_id.upper()}__API_KEY",
        default_effort=default_effort,
        max_tokens=max_tokens,
    )


def openai_native_endpoint(
    endpoint_id: str = "openai",
    *,
    api_key: str | None = "test-key",
    default_effort: str | None = None,
    audio_models: tuple[str, ...] = (),
) -> Endpoint:
    """一個 OpenAI 官方 API 的端點。An endpoint of OpenAI's own API."""
    from app.endpoints import ModelOption

    return Endpoint(
        id=endpoint_id,
        type=TYPE_OPENAI_NATIVE,
        api_key=SecretStr(api_key) if api_key else None,
        api_key_setting=f"LLM_ENDPOINTS__{endpoint_id.upper()}__API_KEY",
        default_effort=default_effort,
        audio_models=tuple(ModelOption(name) for name in audio_models),
    )
