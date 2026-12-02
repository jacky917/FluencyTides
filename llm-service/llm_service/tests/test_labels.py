"""模型標籤規則的參數化測試。

Parametrized tests for the model label rule. The label strings are already
written on existing cards and log records, so each case must stay exactly
as it is; the FluencyTides backend keeps the same table for its own copy of
the rule.
"""

import pytest

from app.labels import build_model_label


@pytest.mark.parametrize(
    ("provider", "model", "effort", "strip", "expected"),
    [
        ("google", "gemini-3.1-pro-preview", None, "", "gemini-3.1-pro-preview"),
        ("openai", "gpt-5", None, "", "gpt-5"),
        ("", "gemini-3.5-flash", None, "", "gemini-3.5-flash"),
        ("yinli", "deepseek-chat", None, "", "(yinli)deepseek-chat"),
        ("claude-code", "claude-opus-5", "medium", "claude-", "(claude-code)opus-5@medium"),
        ("claude-code", "opus", "high", "claude-", "(claude-code)opus@high"),
        ("gemini-native", "gemini-3.5-pro", None, "", "(gemini-native)gemini-3.5-pro"),
        ("antigravity", "gemini-3.5-pro", "high", "", "(antigravity)gemini-3.5-pro@high"),
        ("  Claude-Code  ", "claude-opus-5", "low", "claude-", "(claude-code)opus-5@low"),
        # effort 大小寫 / 空白不敏感——與 CLI 客戶端驗證後的值一致
        ("claude-code", "claude-opus-5", " High ", "claude-", "(claude-code)opus-5@high"),
        ("claude-code", "claude-opus-5", "", "claude-", "(claude-code)opus-5"),
    ],
)
def test_build_model_label(provider, model, effort, strip, expected):
    assert build_model_label(provider, model, effort, strip_prefix=strip) == expected
