"""端點、模型與 effort 的檢查測試。

Tests for the one place that decides whether a key may use an endpoint and
whether a model and effort are in its allowlist, including what happens
when a request gives no effort.
"""

import pytest
from pydantic import SecretStr

from app.auth import AppKey
from app.config import LLMEndpointSettings
from app.errors import FailureKind, LLMServiceError
from app.errors.api import ApiError
from app.selection import check_selection

_ALL = AppKey(name="all", key=SecretStr("k"))
_RELAY_ONLY = AppKey(name="limited", key=SecretStr("k2"), endpoints=frozenset({"relay"}))


@pytest.fixture(autouse=True)
def _endpoints(use_settings):
    """一個中轉站（含音訊模型）、一個寫壞的端點，以及 claude-code 的白名單。Shared endpoint settings."""
    use_settings(
        LLM_ENDPOINTS={
            "relay": LLMEndpointSettings(
                base_url="https://relay.example/v1",
                api_key=SecretStr("relay-key"),
                models=("gemini-3.5-flash",),
                audio_models=("gemini-audio",),
            ),
            "broken": LLMEndpointSettings(base_url="https://x.example/v1", models=("m",)),
        },
        LLM_CLAUDE_CODE_MODELS=("opus@low|high", "haiku"),
        LLM_CLAUDE_CODE_EFFORT="high",
    )


def test_model_without_effort_on_plain_endpoint():
    """不支援 effort 的端點：選到白名單內的模型，effort 為 None，標籤帶端點前綴。"""
    selection = check_selection(_ALL, " Relay ", " gemini-3.5-flash ")

    assert selection.endpoint.id == "relay"
    assert selection.model == "gemini-3.5-flash"
    assert selection.effort is None
    assert selection.model_label == "(relay)gemini-3.5-flash"


def test_explicit_effort_is_normalized():
    """明確給 effort：去空白、轉小寫後比對白名單；標籤去掉 claude- 前綴的規則照舊。"""
    selection = check_selection(_ALL, "claude-code", "opus", effort=" LOW ")

    assert selection.effort == "low"
    assert selection.model_label == "(claude-code)opus@low"


def test_no_effort_uses_the_endpoint_default():
    """沒給 effort、模型在白名單裡寫了 effort：用端點的預設值。"""
    selection = check_selection(_ALL, "claude-code", "opus")

    assert selection.effort == "high"
    assert selection.model_label == "(claude-code)opus@high"


def test_no_effort_on_a_model_listed_without_effort_sends_none():
    """沒給 effort、模型在白名單裡沒寫 effort：就是不傳。"""
    selection = check_selection(_ALL, "claude-code", "haiku")

    assert selection.effort is None
    assert selection.model_label == "(claude-code)haiku"


def test_omit_effort_on_a_model_listed_without_effort():
    """明確不傳 effort：模型在白名單裡沒寫 effort 時合格。"""
    assert check_selection(_ALL, "claude-code", "haiku", omit_effort=True).effort is None


@pytest.mark.parametrize(
    ("kwargs", "fragment"),
    [
        ({"endpoint_id": "claude-code", "model": "opus", "effort": "max"}, "不接受 effort 'max'"),
        ({"endpoint_id": "claude-code", "model": "haiku", "effort": "low"}, "這個模型不使用 effort"),
        ({"endpoint_id": "claude-code", "model": "opus", "omit_effort": True}, "必須帶 effort"),
        ({"endpoint_id": "claude-code", "model": "sonnet"}, "不在 LLM 端點 'claude-code' 的白名單內"),
        ({"endpoint_id": "relay", "model": "gemini-3.5-flash", "effort": "high"}, "不支援 effort"),
        ({"endpoint_id": "relay", "model": "gpt-x"}, "不在 LLM 端點 'relay' 的白名單內"),
        ({"endpoint_id": "missing", "model": "m"}, "未在 LLM 服務的 .env 定義"),
        ({"endpoint_id": "broken", "model": "m"}, "API_KEY 未設定"),
    ],
)
def test_combination_outside_the_allowlist_is_a_config_error(kwargs, fragment):
    """不在白名單內的組合、不存在或寫壞的端點：一律 LLM_CONFIG，訊息說明原因。"""
    with pytest.raises(LLMServiceError) as raised:
        check_selection(_ALL, **kwargs)

    assert raised.value.kind is FailureKind.CONFIG
    assert raised.value.error_code == "LLM_CONFIG"
    assert fragment in raised.value.message


def test_default_effort_outside_the_models_allowlist_is_reported(use_settings):
    """沒給 effort、而端點的預設值不在這個模型的白名單內：要求明確帶 effort，不悄悄換一個。"""
    use_settings(LLM_CLAUDE_CODE_EFFORT="max")

    with pytest.raises(LLMServiceError) as raised:
        check_selection(_ALL, "claude-code", "opus")

    assert "LLM_CLAUDE_CODE_EFFORT" in raised.value.message
    assert "請明確帶 effort" in raised.value.message


def test_key_may_not_use_the_endpoint():
    """這把 key 的清單裡沒有這個端點：403，而且不透露端點存不存在。"""
    for endpoint_id in ("claude-code", "missing"):
        with pytest.raises(ApiError) as raised:
            check_selection(_RELAY_ONLY, endpoint_id, "opus")

        assert raised.value.status_code == 403
        assert "limited" in raised.value.error.message


def test_audio_model_is_checked_against_the_audio_allowlist():
    """聽音檔：模型要在音訊白名單內，文字白名單裡的模型不算。"""
    selection = check_selection(_ALL, "relay", "gemini-audio", audio=True)

    assert selection.audio is True and selection.effort is None
    with pytest.raises(LLMServiceError) as raised:
        check_selection(_ALL, "relay", "gemini-3.5-flash", audio=True)
    assert "音訊白名單" in raised.value.message
    with pytest.raises(LLMServiceError) as raised:
        check_selection(_ALL, "claude-code", "opus", audio=True)
    assert "（空）" in raised.value.message
