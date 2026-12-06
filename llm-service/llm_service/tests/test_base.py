"""客戶端抽象基底與靜態宣告的測試。

Tests for the abstract base of the clients (the endpoint and the model are
always given, effort support is checked, the label rule) and for the static
facts in ``app.traits``, which must agree with what the client classes
declare. Carried over from the FluencyTides backend, without the cases of
the legacy single-set settings.
"""

import asyncio
import subprocess
import sys
from unittest import mock

import pytest

from app import factory
from app.config import settings
from app.endpoints import Endpoint
from app.errors import FailureKind, LLMServiceError
from app.providers.base import OMIT_EFFORT, BaseLLMClient
from app.providers.result import LLMGenerateResult
from app.traits import TRAITS, TypeTraits
from tests.helpers import claude_endpoint, openai_endpoint


class _Concrete(BaseLLMClient):
    """最小的具體實作，供基底行為測試。Minimal concrete subclass."""

    PROVIDER_NAME = "fake"
    ENDPOINT_TYPES = frozenset({"openai", "claude-code"})

    async def generate_structured_data(self, system_prompt, user_prompt, response_schema, *, cache_system_prompt=False):
        return LLMGenerateResult(
            raw_content="{}", parsed_data={}, model_name=self.model_label, attempt_count=1
        )


class _EffortAware(_Concrete):
    SUPPORTS_EFFORT = True
    MODEL_LABEL_STRIP_PREFIX = "claude-"

    def __init__(self, *, model, effort=None, endpoint):
        super().__init__(model=model, effort=effort, endpoint=endpoint)
        self._effort = effort


def _concrete(**kwargs) -> _Concrete:
    """以 google 端點建立最小實作。Build the minimal subclass on the google endpoint."""
    values = {"model": "gemini-3.5-flash", "endpoint": openai_endpoint(), **kwargs}
    return _Concrete(**values)


# ----------------------------------------------------------------------
# 抽象契約與建構（Abstract contract and construction）
# ----------------------------------------------------------------------


def test_subclass_without_generate_cannot_be_instantiated():
    """漏實作抽象方法 → 實例化即 TypeError，不是呼叫時才炸。"""

    class Incomplete(BaseLLMClient):
        pass

    with pytest.raises(TypeError):
        Incomplete(model="m", endpoint=openai_endpoint())


def test_concrete_subclass_takes_the_endpoint_and_the_model():
    client = _concrete(model="  padded  ")

    assert client.model_name == "padded"
    assert client.provider == "google" and client.endpoint.id == "google"
    assert client.effort is None


@pytest.mark.parametrize("model", ["", "   "])
def test_empty_model_raises(model):
    """模型名是空的：LLM_CONFIG，一個請求都不送。"""
    with pytest.raises(LLMServiceError) as raised:
        _concrete(model=model)

    assert raised.value.kind is FailureKind.CONFIG and "模型名為空" in raised.value.message


def test_endpoint_of_another_type_is_rejected():
    """端點類型不在 ``ENDPOINT_TYPES`` 內：拒絕，訊息列出可接受的類型。"""
    gemini = Endpoint(id="gem", type="gemini-native")

    with pytest.raises(LLMServiceError, match="不能使用 gemini-native 類端點 'gem'（可接受：claude-code, openai）"):
        _Concrete(model="m", endpoint=gemini)


# ----------------------------------------------------------------------
# effort
# ----------------------------------------------------------------------


def test_effort_rejected_when_unsupported():
    """SUPPORTS_EFFORT=False 給 effort → 拋錯；支援清單取自註冊表（依註冊順序）。"""
    with pytest.raises(LLMServiceError) as raised:
        _concrete(effort="high")

    supported = ", ".join(factory.providers_supporting_effort())
    assert supported.startswith("claude-code, antigravity")
    assert str(raised.value) == f"effort 僅 {supported} 類端點支援（fake 不支援）。"
    assert raised.value.kind is FailureKind.CONFIG


def test_empty_effort_string_is_still_an_override():
    """空字串不是「不傳」：照樣被拒；「不傳」只能用 OMIT_EFFORT 表達。"""
    with pytest.raises(LLMServiceError):
        _concrete(effort="")


def test_unsupported_effort_message_does_not_import_providers():
    """組錯誤訊息只查靜態註冊表，不得順手把 provider 模組（含 jsonschema）拉進來。"""
    with mock.patch.dict(sys.modules):
        for name in list(sys.modules):
            if name.startswith("app.providers.claude_code_client") or name == "jsonschema":
                del sys.modules[name]
        with mock.patch("importlib.import_module", side_effect=AssertionError("不得 import")):
            with pytest.raises(LLMServiceError):
                _concrete(effort="high")


def test_effort_accepted_when_supported():
    assert _EffortAware(model="opus", effort="high", endpoint=claude_endpoint()).effort == "high"


@pytest.mark.parametrize("effort", [None, OMIT_EFFORT])
def test_no_effort_is_always_fine(effort):
    """None 與 OMIT_EFFORT 都不算 effort 覆寫，不支援 effort 的 provider 也接受。"""
    assert _concrete(effort=effort).effort is None


# ----------------------------------------------------------------------
# 標籤（Labels）
# ----------------------------------------------------------------------


def test_label_bare_for_google():
    assert _concrete().model_label == "gemini-3.5-flash"


def test_label_prefixed_for_other_endpoint_ids():
    assert _concrete(endpoint=openai_endpoint("yinli")).model_label == "(yinli)gemini-3.5-flash"


def test_label_prefixed_with_effort_and_strip():
    client = _EffortAware(model="claude-opus-5", effort="medium", endpoint=claude_endpoint())

    assert client.model_label == "(claude-code)opus-5@medium"


# ----------------------------------------------------------------------
# 靜態宣告與類別一致（Static facts agree with the classes）
# ----------------------------------------------------------------------


def test_every_registered_type_matches_its_class():
    """註冊表與 ``app.traits`` 的每一列都和類別的宣告一致（不一致時解析就會拋 RuntimeError）。"""
    from app.providers.cli_base import HeadlessCliLLMClient

    assert set(factory._REGISTRY) <= set(TRAITS)
    for key in factory._REGISTRY:
        cls = factory.resolve_client_class(key)
        traits = TRAITS[key]
        assert key in cls.ENDPOINT_TYPES
        assert issubclass(cls, HeadlessCliLLMClient) is traits.is_cli
        assert cls.SUPPORTS_EFFORT is traits.supports_effort
        assert cls.MODEL_LABEL_STRIP_PREFIX == traits.strip_model_prefix
        assert cls.MAX_RETRIES == traits.attempts, key
        assert factory.is_cli_provider(key) is traits.is_cli
        if traits.is_cli:
            assert cls.TRANSIENT_BACKOFF_SECONDS == traits.transient_backoff, key
            assert traits.request_deadline is None


def test_http_types_declare_the_deadline_of_one_generation():
    """HTTP 類的總時限和客戶端的重試政策相同：``max_duration_seconds`` 就是從這裡來的。"""
    from app.providers.client import LLMClient
    from app.providers.gemini_native_client import GeminiNativeLLMClient

    assert TRAITS["openai"].request_deadline == LLMClient.REQUEST_POLICY.deadline
    assert TRAITS["gemini-native"].request_deadline == GeminiNativeLLMClient.REQUEST_DEADLINE_SECONDS
    from app.providers.anthropic_client import AnthropicLLMClient

    assert TRAITS["anthropic"].request_deadline == AnthropicLLMClient.REQUEST_DEADLINE_SECONDS
    from app.providers.openai_native_client import OpenAINativeLLMClient

    assert TRAITS["openai-native"].request_deadline == OpenAINativeLLMClient.REQUEST_POLICY.deadline


def test_mismatch_is_rejected_on_load():
    """靜態宣告和類別對不上：載入時就拋 RuntimeError，並指出是哪一項。"""

    class Impostor(BaseLLMClient):
        PROVIDER_NAME = "someone-else"

        async def generate_structured_data(self, *a, **k):  # pragma: no cover
            raise NotImplementedError

    entry = factory._ProviderEntry("x", "Impostor", "claude-code")
    traits = TypeTraits(is_cli=True, supports_effort=True, strip_model_prefix="claude-")
    with pytest.raises(RuntimeError) as raised:
        factory._verify_entry("claude-code", entry, traits, Impostor)

    message = str(raised.value)
    for fragment in ("PROVIDER_NAME", "ENDPOINT_TYPES", "is_cli", "supports_effort", "strip_model_prefix"):
        assert fragment in message


def test_only_registered_cli_types_are_cli():
    for value in ("google", "openai", "yinli", "", None, "gemini-native"):
        assert factory.is_cli_provider(value) is False
    for value in ("claude-code", "  Claude-Code ", "antigravity"):
        assert factory.is_cli_provider(value) is True


def test_unregistered_type_is_a_config_error():
    """沒有註冊客戶端的類型：LLM_CONFIG，不會悄悄用另一種客戶端頂替。"""
    with pytest.raises(LLMServiceError) as raised:
        factory.resolve_client_class("no-such-type")

    assert raised.value.kind is FailureKind.CONFIG and "no-such-type" in raised.value.message


# ----------------------------------------------------------------------
# CLI 逾時（CLI timeout）
# ----------------------------------------------------------------------


def test_cli_timeout_is_read_on_every_call(tmp_path, use_settings):
    """CLI 逾時每次呼叫才讀設定：建好的客戶端之後也會用到新的值。"""
    from app.providers.claude_code_client import ClaudeCodeLLMClient

    fake_cli = tmp_path / "claude.exe"
    fake_cli.write_text("", encoding="utf-8")
    use_settings(
        LLM_CLAUDE_CODE_EFFORT="high",
        LLM_CLAUDE_CODE_CLI_PATH=str(fake_cli),
        LLM_CLAUDE_CODE_WORKDIR=str(tmp_path / "workdir"),
        LLM_CLAUDE_CODE_AUDIT_DIR="",
        LLM_CLAUDE_CODE_TIMEOUT_SECONDS=30.0,
        LLM_CLAUDE_CODE_OAUTH_TOKEN="",
    )
    client = ClaudeCodeLLMClient(model="opus", endpoint=claude_endpoint())
    use_settings(LLM_CLAUDE_CODE_TIMEOUT_SECONDS=600.0)

    completed = subprocess.CompletedProcess(args=[], returncode=0, stdout=b"{}", stderr=b"")
    with mock.patch.object(subprocess, "run", return_value=completed) as fake_run:
        asyncio.run(client._invoke_cli("sys", "user", "{}"))

    assert fake_run.call_args.kwargs["timeout"] == 600.0
    assert settings.LLM_CLAUDE_CODE_TIMEOUT_SECONDS == 600.0
