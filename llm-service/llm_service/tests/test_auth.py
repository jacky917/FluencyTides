"""API key 的載入與認證測試。

Tests for loading the applications' API keys from settings and for
authenticating a request: the nested ``LLMSVC_API_KEYS__<APP>__*`` variables,
the ``ENDPOINTS`` formats, wrong entries that skip only that key, and the
answers for a missing or wrong key.
"""

import logging

import pytest

from app import auth
from app.auth import authenticate, load_app_keys
from app.config import Settings
from app.errors import FailureKind
from app.errors.api import ApiError


def _keys_from_env(tmp_path, use_settings, text: str):
    """寫一份 .env、以它建 Settings，再用其中的 key 設定載入。Load keys the way a real .env would give them."""
    env_file = tmp_path / ".env"
    env_file.write_text(text, encoding="utf-8")
    parsed = Settings(_env_file=env_file)  # 不論內容怎麼寫錯都不該拋錯
    use_settings(LLMSVC_API_KEYS=parsed.LLMSVC_API_KEYS)
    return load_app_keys()


def test_keys_load_from_env_file(tmp_path, use_settings):
    """``LLMSVC_API_KEYS__<應用>__*`` 從 .env 檔載入：應用名轉小寫，ENDPOINTS 可以是 * 或 JSON 陣列。"""
    keys = _keys_from_env(
        tmp_path,
        use_settings,
        "LLMSVC_API_KEYS__FLUENCYTIDES__KEY=ft-key\n"
        "LLMSVC_API_KEYS__FLUENCYTIDES__ENDPOINTS=*\n"
        "LLMSVC_API_KEYS__FLUENCYTIDES__ADMIN=true\n"
        "LLMSVC_API_KEYS__OTHERAPP__KEY=other-key\n"
        'LLMSVC_API_KEYS__OTHERAPP__ENDPOINTS=["Yinli", "gemini"]\n'
        "LLMSVC_API_KEYS__OTHERAPP__AUDIT=false\n",
    )

    first, second = keys["fluencytides"], keys["otherapp"]
    assert first.endpoints is None and first.admin is True and first.audit is True
    assert first.may_use("claude-code")
    assert second.endpoints == frozenset({"yinli", "gemini"})
    assert second.admin is False and second.audit is False
    assert second.may_use("yinli") and not second.may_use("claude-code")


def test_numeric_key_is_kept_as_text(tmp_path, use_settings):
    """純數字的 key 會被巢狀設定解析成數字，載入時要轉回字串。"""
    keys = _keys_from_env(
        tmp_path, use_settings, "LLMSVC_API_KEYS__APP__KEY=123456\nLLMSVC_API_KEYS__APP__ENDPOINTS=*\n"
    )

    assert keys["app"].key.get_secret_value() == "123456"
    assert authenticate("Bearer 123456").name == "app"


def test_missing_endpoints_means_no_endpoint(use_settings, caplog):
    """沒寫 ENDPOINTS：這把 key 還在，但什麼端點都不能用，並提醒一次。"""
    use_settings(LLMSVC_API_KEYS={"app": {"key": "k"}})
    with caplog.at_level(logging.WARNING, logger=auth.__name__):
        keys = load_app_keys()

    assert keys["app"].endpoints == frozenset()
    assert not keys["app"].may_use("relay")
    assert "不能使用任何端點" in caplog.text


@pytest.mark.parametrize(
    ("name", "entry", "fragment"),
    [
        ("bad-name", {"key": "k", "endpoints": "*"}, "不合規"),
        ("app", "just-a-string", "結構錯誤"),
        ("app", {"endpoints": "*"}, "KEY 未設定"),
        ("app", {"key": "  ", "endpoints": "*"}, "KEY 未設定"),
        ("app", {"key": "k", "endpoints": "relay"}, "不是 * 也不是 JSON 陣列"),
        ("app", {"key": "k", "endpoints": "[1, 2]"}, "必須是 * 或字串陣列"),
        ("app", {"key": "k", "endpoints": "*", "admin": "maybe"}, "ADMIN="),
    ],
)
def test_wrong_entry_skips_only_that_key(use_settings, caplog, name, entry, fragment):
    """寫錯的項目只跳過那一把 key 並記 ERROR，其他 key 照常。"""
    use_settings(LLMSVC_API_KEYS={name: entry, "good": {"key": "good-key", "endpoints": "*"}})
    with caplog.at_level(logging.ERROR, logger=auth.__name__):
        keys = load_app_keys()

    assert set(keys) == {"good"}
    assert fragment in caplog.text


def test_duplicate_key_value_is_skipped(use_settings, caplog):
    """兩個應用用同一個 key：服務分不出是誰，後面那一把跳過。"""
    use_settings(
        LLMSVC_API_KEYS={"first": {"key": "same", "endpoints": "*"}, "second": {"key": "same", "endpoints": "*"}}
    )
    with caplog.at_level(logging.ERROR, logger=auth.__name__):
        keys = load_app_keys()

    assert set(keys) == {"first"}
    assert "和 'first' 的 key 相同" in caplog.text


def test_unknown_field_is_reported_and_ignored(use_settings, caplog):
    """欄位名拼錯：提醒並忽略，這把 key 照常載入。"""
    use_settings(LLMSVC_API_KEYS={"app": {"key": "k", "endpoints": "*", "endpoint": "relay"}})
    with caplog.at_level(logging.WARNING, logger=auth.__name__):
        keys = load_app_keys()

    assert "app" in keys
    assert "LLMSVC_API_KEYS__APP__ENDPOINT 不是已知欄位" in caplog.text


@pytest.mark.parametrize("top_line", ["LLMSVC_API_KEYS=", "LLMSVC_API_KEYS=foo", "LLMSVC_API_KEYS=[]"])
def test_top_level_value_does_not_break_settings(tmp_path, use_settings, caplog, top_line):
    """頂層直接設值：Settings() 不拋錯，所有 key 都忽略並記錄。"""
    with caplog.at_level(logging.ERROR, logger=auth.__name__):
        keys = _keys_from_env(tmp_path, use_settings, f"{top_line}\n")

    assert keys == {}
    assert "LLMSVC_API_KEYS 不應直接設值" in caplog.text


def test_authenticate_accepts_the_right_key(use_settings):
    """帶對的 key：回傳對應的應用；Bearer 不分大小寫。"""
    use_settings(LLMSVC_API_KEYS={"app": {"key": "secret", "endpoints": "*"}})

    assert authenticate("Bearer secret").name == "app"
    assert authenticate("bearer   secret ").name == "app"


@pytest.mark.parametrize("header", [None, "", "secret", "Basic secret", "Bearer ", "Bearer wrong"])
def test_authenticate_rejects_missing_or_wrong_key(use_settings, header):
    """沒帶、格式不對或 key 不對：一律 401，代碼 LLM_CONFIG，訊息不含正確的 key。"""
    use_settings(LLMSVC_API_KEYS={"app": {"key": "secret", "endpoints": "*"}})

    with pytest.raises(ApiError) as raised:
        authenticate(header)

    assert raised.value.status_code == 401
    assert raised.value.error.error_code == "LLM_CONFIG"
    assert raised.value.error.kind is FailureKind.CONFIG
    assert "secret" not in raised.value.error.message


def test_authenticate_fails_closed_without_any_key():
    """服務沒有設定任何 key：所有請求都被拒絕，訊息指向設定名。"""
    with pytest.raises(ApiError) as raised:
        authenticate("Bearer anything")

    assert raised.value.status_code == 401
    assert "LLMSVC_API_KEYS" in raised.value.error.message


def test_key_is_not_exposed_in_repr(use_settings):
    """key 不會出現在 repr 裡（避免被記進 log）。"""
    use_settings(LLMSVC_API_KEYS={"app": {"key": "sk-secret", "endpoints": "*"}})

    assert "sk-secret" not in repr(load_app_keys()["app"])
