"""``BaseLLMClient`` 抽象基底的單元測試。

Unit tests for the ``BaseLLMClient`` abstract base: the abstract method is enforced, the public properties and
the label follow the fields a subclass sets, the effort argument's sentinel cannot collide with a string, and
every call of a subclass's ``generate_structured_data`` is recorded for the dashboard.
"""

from __future__ import annotations

import asyncio

import pytest

from app.core.exceptions import FailureKind, LLMServiceError
from app.infrastructure.call_record import text_llm_calls
from app.infrastructure.llm.base import OMIT_EFFORT, BaseLLMClient, EffortMode
from app.schemas.llm.base import LLMGenerateResult


class _Concrete(BaseLLMClient):
    """最小的具體實作，供基底行為測試。Minimal concrete subclass."""

    PROVIDER_NAME = "fake"

    def __init__(self, provider: str = "google", model: str = "gemini-3.5-flash", effort: str | None = None) -> None:
        self._provider = provider
        self._model_name = model
        self._effort = effort
        self.fail = False

    async def generate_structured_data(self, system_prompt, user_prompt, response_schema):
        if self.fail:
            raise LLMServiceError.of(FailureKind.UPSTREAM, "上游壞了")
        return LLMGenerateResult(raw_content="{}", parsed_data={}, model_name=self.model_label, attempt_count=1)


class _Stripping(_Concrete):
    MODEL_LABEL_STRIP_PREFIX = "claude-"


def test_subclass_without_generate_cannot_be_instantiated():
    """漏實作抽象方法 → 實例化即 TypeError，不是呼叫時才炸。"""

    class Incomplete(BaseLLMClient):
        pass

    with pytest.raises(TypeError):
        Incomplete()  # type: ignore[abstract]


def test_public_properties_expose_the_subclass_fields():
    client = _Concrete("yinli", "m1", "low")

    assert (client.provider, client.model_name, client.effort) == ("yinli", "m1", "low")


@pytest.mark.parametrize(
    ("client", "label"),
    [
        (_Concrete("google", "gemini-3.5-flash"), "gemini-3.5-flash"),
        (_Concrete("openai", "gpt-x"), "gpt-x"),
        (_Concrete("yinli", "m1"), "(yinli)m1"),
        (_Stripping("claude-code", "claude-opus-5", "high"), "(claude-code)opus-5@high"),
        (_Concrete("claude-code", "claude-opus-5", "high"), "(claude-code)claude-opus-5@high"),
    ],
)
def test_model_label_follows_the_plain_rule(client, label):
    """基底的標籤是單純的規則：google / openai 不加前綴，其餘加 (端點)；去前綴由子類別的類別變數決定。"""
    assert client.model_label == label


def test_omit_effort_is_not_equal_to_any_string():
    """OMIT_EFFORT 是 Enum 成員：使用者從 API 傳進來的任何字串（包括空字串、"omit"）都不會等於它。"""
    assert OMIT_EFFORT is EffortMode.OMIT
    assert OMIT_EFFORT != "" and OMIT_EFFORT != "omit" and OMIT_EFFORT is not None


def test_every_call_is_recorded_for_the_dashboard():
    """子類別的每次生成都會記下來（成功與失敗各記各的），回傳值與例外不變。"""
    client = _Concrete()
    before_success, before_failure = text_llm_calls.last_success, text_llm_calls.last_failure

    result = asyncio.run(client.generate_structured_data("s", "u", {}))
    after_success = text_llm_calls.last_success
    client.fail = True
    with pytest.raises(LLMServiceError):
        asyncio.run(client.generate_structured_data("s", "u", {}))

    assert result.model_name == "gemini-3.5-flash"
    assert after_success is not None and after_success != before_success
    assert text_llm_calls.last_failure is not None and text_llm_calls.last_failure != before_failure
