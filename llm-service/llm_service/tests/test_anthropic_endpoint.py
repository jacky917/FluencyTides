"""anthropic 類端點的設定與靜態事實，以及 Anthropic SDK 的失敗分類器。

Tests for how an ``anthropic`` endpoint is read from ``.env`` (its own ``EFFORT`` and ``MAX_TOKENS`` fields), what
the service says about the type before any request, and the classifier's branches that the client tests do not
reach.
"""

from __future__ import annotations

import logging
from contextlib import ExitStack
from unittest import mock

import anthropic
import httpx2
import pytest
from pydantic import SecretStr

from app import endpoints, factory
from app.auth import AppKey
from app.catalog import describe_endpoint
from app.config import LLMEndpointSettings, settings
from app.endpoints import DEFAULT_MAX_TOKENS, Endpoint, ModelOption, get_endpoint, load_endpoints, skip_reason
from app.errors import FailureKind, LLMServiceError
from app.providers.anthropic_errors import classify_anthropic
from app.selection import check_selection
from app.traits import TRAITS, default_effort, default_effort_setting, max_duration_seconds
from tests.helpers import anthropic_endpoint

MODELS = ("claude-opus-5-5@low|medium|high|xhigh|max", "claude-haiku-5-5")
APP = AppKey(name="all", key=SecretStr("k"))


def _anthropic(**fields) -> LLMEndpointSettings:
    return LLMEndpointSettings(**{"type": "anthropic", "api_key": SecretStr("sk-ant-x"), "models": MODELS, **fields})


def _with(**custom):
    stack = ExitStack()
    stack.enter_context(mock.patch.object(settings, "LLM_ENDPOINTS", custom))
    return stack


@pytest.fixture(autouse=True)
def _fresh_reports():
    endpoints._reported_problems.clear()
    yield
    endpoints._reported_problems.clear()


# ----------------------------------------------------------------------
# .env → 端點（From .env to an endpoint）
# ----------------------------------------------------------------------


def test_anthropic_endpoint_is_loaded_with_defaults():
    """最少的寫法：TYPE、API_KEY、MODELS。max_tokens 用預設值，沒有預設 effort，不能聽音檔。"""
    with _with(anthropic=_anthropic()):
        endpoint = get_endpoint("anthropic")

    assert endpoint is not None and endpoint.type == "anthropic"
    assert endpoint.models == (
        ModelOption("claude-opus-5-5", ("low", "medium", "high", "xhigh", "max")),
        ModelOption("claude-haiku-5-5"),
    )
    assert (endpoint.default_effort, endpoint.max_tokens) == (None, DEFAULT_MAX_TOKENS)
    assert (endpoint.base_url, endpoint.send_safety_settings, endpoint.audio_models) == (None, False, ())
    assert endpoint.api_key_setting == "LLM_ENDPOINTS__ANTHROPIC__API_KEY"


def test_the_id_anthropic_is_not_reserved_and_several_endpoints_can_coexist():
    """anthropic 類的端點可以叫 anthropic，也可以有好幾個（各用各的金鑰）。"""
    with _with(anthropic=_anthropic(), work=_anthropic(api_key=SecretStr("sk-ant-work"), effort="low")):
        loaded = load_endpoints()

    assert {key: loaded[key].type for key in ("anthropic", "work")} == {"anthropic": "anthropic", "work": "anthropic"}
    assert loaded["work"].api_key.get_secret_value() == "sk-ant-work" and loaded["work"].default_effort == "low"


def test_effort_and_max_tokens_are_read_from_the_endpoint():
    with _with(anthropic=_anthropic(effort=" XHigh ", max_tokens=64000)):
        endpoint = get_endpoint("anthropic")

    assert (endpoint.default_effort, endpoint.max_tokens) == ("xhigh", 64000)


@pytest.mark.parametrize(
    ("fields", "fragment"),
    [
        ({"effort": "ultra"}, "EFFORT='ultra' 無效"),
        ({"max_tokens": "lots"}, "MAX_TOKENS='lots' 無效"),
        ({"max_tokens": "0"}, "MAX_TOKENS='0' 無效"),
        ({"max_tokens": "200000"}, "MAX_TOKENS='200000' 無效"),
        ({"api_key": None}, "API_KEY 未設定"),
    ],
)
def test_wrong_settings_skip_the_endpoint_with_a_reason(caplog, fields, fragment):
    with _with(anthropic=_anthropic(**fields)), caplog.at_level(logging.ERROR, logger=endpoints.__name__):
        assert get_endpoint("anthropic") is None
        assert fragment in skip_reason("anthropic")

    assert fragment in caplog.text


def test_fields_that_do_not_apply_are_ignored_with_a_warning(caplog):
    """anthropic 類不用網址、不送 safety_settings、不能聽音檔：設了會被忽略並提醒，端點照樣載入。"""
    config = _anthropic(
        base_url="https://proxy.example", safety_settings="true", audio_models=("claude-opus-5-5",),
        audio_transport="input_audio",
    )
    with _with(anthropic=config), caplog.at_level(logging.WARNING, logger=endpoints.__name__):
        endpoint = get_endpoint("anthropic")

    assert endpoint is not None and (endpoint.base_url, endpoint.audio_models, endpoint.audio_transport) == (None, (), None)
    for name in ("BASE_URL", "SAFETY_SETTINGS", "AUDIO_MODELS"):
        assert f"LLM_ENDPOINTS__ANTHROPIC__{name} 對 anthropic 類無效" in caplog.text


def test_effort_and_max_tokens_do_not_apply_to_other_types(caplog):
    config = LLMEndpointSettings(
        base_url="https://relay.example/v1", api_key=SecretStr("k"), models=("m1",), effort="high", max_tokens=100
    )
    with _with(relay=config), caplog.at_level(logging.WARNING, logger=endpoints.__name__):
        endpoint = get_endpoint("relay")

    assert endpoint is not None and (endpoint.default_effort, endpoint.max_tokens) == (None, None)
    assert "__EFFORT 對 openai 類無效" in caplog.text and "__MAX_TOKENS 對 openai 類無效" in caplog.text


@pytest.mark.parametrize(
    "fields",
    [{"default_effort": "ultra"}, {"max_tokens": 0}, {"max_tokens": 128001}],
)
def test_endpoint_refuses_values_out_of_range(fields):
    with pytest.raises(ValueError):
        Endpoint(id="x", type="anthropic", api_key=SecretStr("k"), **fields)


def test_endpoint_refuses_these_fields_on_a_type_without_them():
    for fields in ({"default_effort": "high"}, {"max_tokens": 100}):
        with pytest.raises(ValueError):
            Endpoint(id="x", type="openai", base_url="https://x", api_key=SecretStr("k"), **fields)


# ----------------------------------------------------------------------
# 靜態事實與請求的檢查（Static facts and the check of a request）
# ----------------------------------------------------------------------


def test_static_facts_of_the_type():
    from app.providers.anthropic_client import AnthropicLLMClient

    traits = TRAITS["anthropic"]
    assert (traits.is_cli, traits.supports_effort, traits.strip_model_prefix) == (False, True, "")
    assert traits.request_deadline == AnthropicLLMClient.REQUEST_DEADLINE_SECONDS == 300.0
    assert max_duration_seconds(anthropic_endpoint()) == 300
    assert factory.is_cli_provider("anthropic") is False
    assert "anthropic" in factory.providers_supporting_effort()


def test_default_effort_comes_from_the_endpoint_itself():
    with_default = anthropic_endpoint("work", default_effort="medium")
    without = anthropic_endpoint("work")

    assert default_effort(with_default) == "medium" and default_effort(without) is None
    assert default_effort_setting(without) == "LLM_ENDPOINTS__WORK__EFFORT"


def test_endpoint_list_describes_the_type(use_settings):
    use_settings(LLM_ENDPOINTS={"anthropic": _anthropic(effort="high")})

    info = describe_endpoint(get_endpoint("anthropic"))

    assert (info.type, info.supports_effort, info.default_effort) == ("anthropic", True, "high")
    assert (info.label.prefix, info.label.strip_model_prefix) == ("(anthropic)", "")
    assert info.audio_models == [] and info.ready is True and info.max_duration_seconds == 300


def test_request_without_effort_uses_the_endpoint_default(use_settings):
    use_settings(LLM_ENDPOINTS={"anthropic": _anthropic(effort="medium")})

    listed = check_selection(APP, "anthropic", "claude-opus-5-5")
    plain = check_selection(APP, "anthropic", "claude-haiku-5-5")

    assert (listed.effort, listed.model_label) == ("medium", "(anthropic)claude-opus-5-5@medium")
    assert (plain.effort, plain.model_label) == (None, "(anthropic)claude-haiku-5-5")


def test_request_without_effort_and_without_a_default_names_the_setting(use_settings):
    """白名單寫了 effort 的模型、請求沒給、端點也沒設預設：說明要設哪個設定，不猜一個值。"""
    use_settings(LLM_ENDPOINTS={"anthropic": _anthropic()})

    with pytest.raises(LLMServiceError) as raised:
        check_selection(APP, "anthropic", "claude-opus-5-5")

    assert raised.value.kind is FailureKind.CONFIG and "LLM_ENDPOINTS__ANTHROPIC__EFFORT" in raised.value.message


# ----------------------------------------------------------------------
# 分類器（The classifier）
# ----------------------------------------------------------------------


def _wrapped(cause: BaseException | None, *, timeout: bool = False) -> anthropic.APIConnectionError:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    error = anthropic.APITimeoutError(request) if timeout else anthropic.APIConnectionError(request=request)
    error.__cause__ = cause
    return error


@pytest.mark.parametrize(
    ("error", "kind", "may_have_run"),
    [
        (_wrapped(httpx2.ConnectError("refused")), FailureKind.UNREACHABLE, False),
        (_wrapped(httpx2.ConnectTimeout("slow"), timeout=True), FailureKind.UNREACHABLE, False),
        (_wrapped(httpx2.PoolTimeout("busy"), timeout=True), FailureKind.TIMEOUT, False),
        (_wrapped(httpx2.ReadTimeout("slow"), timeout=True), FailureKind.TIMEOUT, True),
        (_wrapped(httpx2.RemoteProtocolError("dropped")), FailureKind.UPSTREAM, True),
        (_wrapped(httpx2.UnsupportedProtocol("ftp")), FailureKind.CONFIG, False),
        (_wrapped(None, timeout=True), FailureKind.TIMEOUT, True),
        (_wrapped(None), FailureKind.UNREACHABLE, False),
        (httpx2.ConnectError("bare"), FailureKind.UNREACHABLE, False),
    ],
)
def test_transport_errors_tell_never_arrived_from_broke_midway(error, kind, may_have_run):
    failure = classify_anthropic(error)

    assert failure is not None and (failure.kind, failure.may_have_run) == (kind, may_have_run)


def test_a_programming_error_wrapped_by_the_sdk_is_not_an_outbound_failure():
    """SDK 連程式錯誤也會包成 APIConnectionError：那不是對外請求的失敗，不重試、原樣往外拋。"""
    assert classify_anthropic(_wrapped(TypeError("bug"))) is None
    assert classify_anthropic(ValueError("not ours")) is None


def test_httpx_errors_of_the_other_package_are_not_recognised():
    """anthropic 用的是 httpx2；另一個套件 httpx 的例外不是它會拋的，不認。"""
    import httpx

    assert classify_anthropic(httpx.ConnectError("other package")) is None
