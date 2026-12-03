"""預設模型儲存區的測試。

Tests for the default-model store: the three layers a slot is looked up in,
the state file that survives a restart, and what happens when the file is
unreadable or cannot be written.
"""

import json
import logging

import pytest

from app import defaults
from app.config import Settings
from app.defaults import DefaultChoice, DefaultsStore, env_default, get_store


def _choice(model: str = "opus", **fields) -> DefaultChoice:
    """一個合格的預設，可覆寫欄位。A valid default."""
    return DefaultChoice(**{"endpoint": "claude-code", "model": model, **fields})


def test_lookup_goes_app_then_service_then_env(tmp_path, use_settings):
    """查找順序：應用自己的 → 服務共用的 → .env 的初始值；都沒有時為 None。"""
    store = DefaultsStore(tmp_path / "defaults.json")
    assert store.lookup("text", "app") is None

    use_settings(LLMSVC_DEFAULT={"text": {"endpoint": "claude-code", "model": "haiku"}})
    assert store.lookup("text", "app") == (_choice("haiku"), "env")

    store.set("text", _choice("sonnet"), app_name=None)
    assert store.lookup("text", "app") == (_choice("sonnet"), "service")

    store.set("text", _choice("opus"), app_name="app")
    assert store.lookup("text", "app") == (_choice("opus"), "app")
    assert store.lookup("text", "other") == (_choice("sonnet"), "service")
    assert store.lookup("audio", "app") is None


def test_clear_falls_back_to_the_next_layer(tmp_path):
    """拿掉應用自己的預設：退回共用的；本來就沒設時回 False、不寫檔。"""
    path = tmp_path / "defaults.json"
    store = DefaultsStore(path)
    store.set("text", _choice("sonnet"), app_name=None)
    store.set("text", _choice("opus"), app_name="app")

    assert store.clear("text", app_name="app") is True
    assert store.lookup("text", "app") == (_choice("sonnet"), "service")
    version = store.version
    assert store.clear("text", app_name="app") is False
    assert store.clear("audio", app_name=None) is False
    assert store.version == version


def test_version_counts_changes(tmp_path):
    """每次修改版本加一，讀取不會改版本。"""
    store = DefaultsStore(tmp_path / "defaults.json")
    assert store.version == 0

    store.set("text", _choice(), app_name="app")
    store.set("audio", DefaultChoice(endpoint="audio", model="gemini-audio"), app_name="app")
    store.lookup("text", "app")
    store.clear("text", app_name="app")

    assert store.version == 3


def test_state_survives_a_restart(tmp_path):
    """重新開啟同一個狀態檔：預設、版本、設定的人與時間都還在。"""
    path = tmp_path / "state" / "defaults.json"
    first = DefaultsStore(path)
    choice = _choice(effort="high", updated_at="2026-12-02T10:15:00+09:00", updated_by="app")
    first.set("text", choice, app_name="app")
    first.set("audio", DefaultChoice(endpoint="audio", model="gemini-audio"), app_name=None)

    second = DefaultsStore(path)

    assert second.version == 2
    assert second.lookup("text", "app") == (choice, "app")
    assert second.lookup("audio", "anyone") == (DefaultChoice(endpoint="audio", model="gemini-audio"), "service")
    assert not path.with_name("defaults.json.tmp").exists()


def test_state_file_holds_no_secret_and_is_readable_json(tmp_path):
    """狀態檔是人看得懂的 JSON，只有端點 ID、模型名與設定紀錄。"""
    path = tmp_path / "defaults.json"
    DefaultsStore(path).set("text", _choice(effort="high", updated_by="app"), app_name="app")

    data = json.loads(path.read_text(encoding="utf-8"))

    assert data["version"] == 1
    assert data["apps"]["app"]["text"]["model"] == "opus"
    assert data["service"] == {}


@pytest.mark.parametrize("content", ["not json", "[1, 2]", '{"version": "x"}', '{"apps": [1]}'])
def test_unreadable_state_file_starts_empty(tmp_path, caplog, content):
    """狀態檔讀不出來：記 ERROR、從空的開始、說明原因，檔案留在原地。"""
    path = tmp_path / "defaults.json"
    path.write_text(content, encoding="utf-8")

    with caplog.at_level(logging.ERROR, logger=defaults.__name__):
        store = DefaultsStore(path)

    assert store.version == 0 and store.lookup("text", "app") is None
    assert "讀不出來" in caplog.text and store.load_error and str(path) in store.load_error
    assert path.read_text(encoding="utf-8") == content


def test_unreadable_state_file_does_not_fall_back_to_env(tmp_path, use_settings):
    """狀態檔讀不出來時不退回 .env 的初始值：那個檔案裡可能有管理員設的預設，改用 .env 的等於悄悄換模型。"""
    use_settings(LLMSVC_DEFAULT={"text": {"endpoint": "claude-code", "model": "haiku"}})
    path = tmp_path / "defaults.json"
    path.write_text("not json", encoding="utf-8")

    store = DefaultsStore(path)

    assert store.lookup("text", "app") is None
    store.set("text", _choice("sonnet"), app_name=None)
    assert store.lookup("text", "app") == (_choice("sonnet"), "service")


def test_writing_after_an_unreadable_file_keeps_a_copy_of_it(tmp_path):
    """讀不出來之後第一次寫入：先把原檔複製一份，再寫新的；之後恢復正常（load_error 清掉、.env 層回來）。"""
    path = tmp_path / "defaults.json"
    path.write_text("not json", encoding="utf-8")
    store = DefaultsStore(path)

    store.set("text", _choice(), app_name="app")

    [backup] = tmp_path.glob("defaults.json.unreadable-*")
    assert backup.read_text(encoding="utf-8") == "not json"
    assert store.load_error is None
    assert DefaultsStore(path).lookup("text", "app") == (_choice(), "app")
    store.set("text", _choice("sonnet"), app_name="app")
    assert len(list(tmp_path.glob("defaults.json.unreadable-*"))) == 1


def test_a_backup_that_cannot_be_made_stops_the_write(tmp_path, monkeypatch):
    """複製不了讀不出來的檔案時不寫入：寧可設定失敗，也不毀掉唯一的一份。"""
    path = tmp_path / "defaults.json"
    path.write_text("not json", encoding="utf-8")
    store = DefaultsStore(path)

    def refuse(*_args, **_kwargs):
        raise OSError("read-only")

    monkeypatch.setattr(defaults.shutil, "copy2", refuse)

    with pytest.raises(OSError):
        store.set("text", _choice(), app_name="app")
    assert path.read_text(encoding="utf-8") == "not json" and store.load_error is not None
    assert store.lookup("text", "app") is None


def test_failed_write_keeps_the_previous_default(tmp_path, monkeypatch):
    """寫檔失敗：拋 OSError，記憶體裡的預設與版本都不變。"""
    store = DefaultsStore(tmp_path / "defaults.json")
    store.set("text", _choice("sonnet"), app_name="app")

    def refuse(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(defaults.os, "replace", refuse)

    with pytest.raises(OSError):
        store.set("text", _choice("opus"), app_name="app")
    with pytest.raises(OSError):
        store.set("audio", DefaultChoice(endpoint="audio", model="m"), app_name="app")
    with pytest.raises(OSError):
        store.clear("text", app_name="app")

    assert store.version == 1
    assert store.lookup("text", "app") == (_choice("sonnet"), "app")
    assert store.lookup("audio", "app") is None


def test_env_default_reads_nested_variables(tmp_path, use_settings):
    """``LLMSVC_DEFAULT__<格>__*`` 從 .env 檔載入：端點轉小寫，effort 轉小寫，OMIT_EFFORT 認 true。"""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "LLMSVC_DEFAULT__TEXT__ENDPOINT=Claude-Code\n"
        "LLMSVC_DEFAULT__TEXT__MODEL=opus\n"
        "LLMSVC_DEFAULT__TEXT__EFFORT=HIGH\n"
        "LLMSVC_DEFAULT__AUDIO__ENDPOINT=audio\n"
        "LLMSVC_DEFAULT__AUDIO__MODEL=gemini-3.5-flash\n",
        encoding="utf-8",
    )
    use_settings(LLMSVC_DEFAULT=Settings(_env_file=env_file).LLMSVC_DEFAULT)

    assert env_default("text") == DefaultChoice(endpoint="claude-code", model="opus", effort="high")
    assert env_default("audio") == DefaultChoice(endpoint="audio", model="gemini-3.5-flash")

    use_settings(LLMSVC_DEFAULT={"text": {"endpoint": "claude-code", "model": "haiku", "omit_effort": "true"}})
    assert env_default("text") == DefaultChoice(endpoint="claude-code", model="haiku", omit_effort=True)


@pytest.mark.parametrize(
    ("value", "fragment"),
    [
        ({"text": {"endpoint": "claude-code"}}, "要同時給 ENDPOINT 與 MODEL"),
        ({"text": {"model": "opus"}}, "要同時給 ENDPOINT 與 MODEL"),
        ({"text": "claude-code"}, "要同時給 ENDPOINT 與 MODEL"),
        ("claude-code", "LLMSVC_DEFAULT 不應直接設值"),
    ],
)
def test_incomplete_env_default_is_ignored_and_reported(use_settings, caplog, value, fragment):
    """.env 的初始值只給一半或寫錯結構：忽略那一格並記 ERROR，服務照常。"""
    use_settings(LLMSVC_DEFAULT=value)

    with caplog.at_level(logging.ERROR, logger=defaults.__name__):
        assert env_default("text") is None
        assert env_default("text") is None

    assert caplog.text.count(fragment) == 1


def test_get_store_follows_the_state_directory(tmp_path, use_settings):
    """狀態目錄變了就開新的儲存區；沒變時是同一個。"""
    first = get_store()
    assert get_store() is first

    use_settings(LLMSVC_STATE_DIR=str(tmp_path / "elsewhere"))
    second = get_store()

    assert second is not first
    assert second.path == tmp_path / "elsewhere" / "defaults.json"
