"""pytest 共用設定。Shared pytest configuration.

- 確保服務的根目錄在 sys.path 中
- 預設隔離設定：不讀開發機 .env 的端點、API key 與預設模型，狀態檔寫到暫存目錄
- 共用 fixture：``use_settings``（測試期間覆寫設定）、``client``（FastAPI 測試客戶端）

Ensures the service root is on sys.path, isolates every test from the
developer's .env (endpoints, API keys, default models) and from the real
state directory, and provides the shared fixtures.
"""

import sys
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

import pytest

# tests/ 的上一層即為服務的根目錄
# The parent of tests/ is the service root.
_SERVICE_DIR = Path(__file__).resolve().parent.parent
if str(_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(_SERVICE_DIR))

from app import auth, defaults, endpoints  # noqa: E402 - 須在 sys.path 設定之後
from app.config import Settings, settings  # noqa: E402

# 測試用的兩把 key：一把什麼都能用且有管理權限，一把只能用 relay
# Two keys for tests: one that may use everything and is an admin, one limited to "relay".
ADMIN_KEY = "test-admin-key"
LIMITED_KEY = "test-limited-key"
TEST_API_KEYS = {
    "fluencytides": {"key": ADMIN_KEY, "endpoints": "*", "admin": "true"},
    "otherapp": {"key": LIMITED_KEY, "endpoints": '["relay"]', "audit": "false"},
}


@pytest.fixture(autouse=True)
def _isolated_settings(tmp_path):
    """Reset every setting to its declared default and point the state directory at a temporary one.

    把每個設定還原成宣告的預設值，並把狀態目錄指到暫存目錄。

    The developer's ``.env`` must never decide a test result, and no test may touch the real state file, the real
    CLI executables or a working directory inside the repository. The "reported once" memories are cleared too,
    so every test can observe a configuration error again.

    開發機的 ``.env`` 不能決定測試結果，測試也不能碰到真的狀態檔、真的 CLI 執行檔，或 repo 裡的工作目錄。「只記
    一次」的紀錄一併清掉，每個測試都能再觀察到設定錯誤。
    """
    # 假的 CLI 執行檔：測試不探測、也不執行開發機上真的 claude / agy；工作目錄不落在 repo 裡
    # Fake CLI executables: no test probes or runs the developer's real claude / agy.
    fake_cli = tmp_path / "fake_cli"
    fake_cli.mkdir()
    for name in ("claude", "agy"):
        (fake_cli / name).write_text("", encoding="utf-8")
    isolated = {
        "LLMSVC_STATE_DIR": str(tmp_path / "state"),
        "LOG_FILE_PATH": "",
        "LLM_CLAUDE_CODE_CLI_PATH": str(fake_cli / "claude"),
        "LLM_CLAUDE_CODE_WORKDIR": str(tmp_path / "claude_workdir"),
        "LLM_CLAUDE_CODE_AUDIT_DIR": "",
        "LLM_ANTIGRAVITY_CLI_PATH": str(fake_cli / "agy"),
        "LLM_ANTIGRAVITY_WORKDIR": str(tmp_path / "agy_workdir"),
        "LLM_ANTIGRAVITY_AUDIT_DIR": "",
    }
    with ExitStack() as stack:
        for name, field in Settings.model_fields.items():
            value = isolated[name] if name in isolated else field.get_default(call_default_factory=True)
            stack.enter_context(mock.patch.object(settings, name, value))
        for module in (endpoints, auth, defaults):
            module._reported_problems.clear()
        yield
        for module in (endpoints, auth, defaults):
            module._reported_problems.clear()


@pytest.fixture
def use_settings():
    """Return a function that overrides settings until the test ends.

    回傳一個函式，用來在測試結束前覆寫設定。
    """
    with ExitStack() as stack:

        def apply(**overrides):
            for name, value in overrides.items():
                stack.enter_context(mock.patch.object(settings, name, value))

        yield apply


@pytest.fixture
def client(use_settings):
    """A test client with the two test API keys configured.

    設定了兩把測試用 API key 的測試客戶端。
    """
    from fastapi.testclient import TestClient

    from app.main import create_app

    use_settings(LLMSVC_API_KEYS=TEST_API_KEYS)
    with TestClient(create_app()) as test_client:
        yield test_client


def bearer(key: str = ADMIN_KEY) -> dict[str, str]:
    """Return the ``Authorization`` header for a key.

    回傳帶著某把 key 的 ``Authorization`` 標頭。
    """
    return {"Authorization": f"Bearer {key}"}
