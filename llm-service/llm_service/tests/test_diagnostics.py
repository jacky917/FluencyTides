"""診斷探測的測試：CLI 的版本、帳號、認證。

Tests for the probes behind ``POST /v1/check`` and ``GET /v1/status``. The
CLI is never really run: ``subprocess.run`` is replaced, and what the probe
was asked to run (and with which environment) is checked.
"""

import asyncio
import json
import subprocess
from unittest import mock

import pytest
from pydantic import SecretStr

from app import diagnostics
from app.config import LLMEndpointSettings
from app.errors import FailureKind, LLMServiceError
from app.providers.antigravity_client import AntigravityLLMClient
from app.providers.claude_code_client import ClaudeCodeLLMClient
from app.providers.client import LLMClient
from app.providers.result import LLMGenerateResult
from tests.conftest import bearer
from tests.helpers import antigravity_endpoint, claude_endpoint, openai_endpoint


def _completed(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout.encode(), stderr=stderr.encode())


def _claude() -> ClaudeCodeLLMClient:
    return ClaudeCodeLLMClient(model="opus", endpoint=claude_endpoint())


def _agy() -> AntigravityLLMClient:
    return AntigravityLLMClient(model="gemini-3.8-flash", endpoint=antigravity_endpoint())


def _relay() -> LLMClient:
    return LLMClient(model="m", endpoint=openai_endpoint("yinli"))


# ----------------------------------------------------------------------
# 靜態描述（Static description）
# ----------------------------------------------------------------------


def test_http_client_has_no_cli_to_describe():
    assert diagnostics.describe_cli(_relay()) == {}
    assert asyncio.run(diagnostics.probe_cli_version(_relay())) == {}


@pytest.mark.parametrize(
    ("token", "configured", "format_ok", "fragment"),
    [
        ("", False, None, None),
        ("sk-ant-oat01-abcdef", True, True, None),
        ("sk-other-abcdef", True, False, "前綴非 sk-ant-"),
    ],
)
def test_claude_description_reports_the_token_without_leaking_it(use_settings, token, configured, format_ok, fragment):
    """只回報 token 有沒有設定與格式對不對，絕不回傳 token 本身。"""
    use_settings(LLM_CLAUDE_CODE_OAUTH_TOKEN=token)

    info = diagnostics.describe_cli(_claude())

    assert info["cli_path"].endswith("claude") and info["effort"] == "high"
    assert (info["oauth_token_configured"], info["oauth_token_format_ok"]) == (configured, format_ok)
    assert (fragment in info["oauth_token_format_error"]) if fragment else info["oauth_token_format_error"] is None
    assert not token or token not in json.dumps(info)


def test_antigravity_description_has_no_token_fields():
    info = diagnostics.describe_cli(_agy())

    assert set(info) == {"cli_path", "effort"}


# ----------------------------------------------------------------------
# 版本（Version）
# ----------------------------------------------------------------------


def test_version_probe_reports_the_version():
    client = _claude()
    with mock.patch.object(subprocess, "run", return_value=_completed("2.1.0 (Claude Code)\n")) as run:
        result = asyncio.run(diagnostics.probe_cli_version(client))

    assert result == {"cli_version": "2.1.0 (Claude Code)"}
    assert run.call_args.args[0] == [client.cli_path, "--version"]


def test_version_probe_runs_with_the_clients_environment():
    """版本探測要帶客戶端的環境：診斷不得成為意外觸發 agy 自動升版的入口。"""
    with mock.patch.object(subprocess, "run", return_value=_completed("1.3.5\n")) as run:
        result = asyncio.run(diagnostics.probe_cli_version(_agy()))

    assert result == {"cli_version": "1.3.5"}
    assert run.call_args.kwargs["env"]["AGY_CLI_DISABLE_AUTO_UPDATE"] == "1"


@pytest.mark.parametrize(
    ("outcome", "fragment"),
    [
        (_completed(stderr="permission denied", returncode=126), "exit=126: permission denied"),
        (_completed(""), "exit=0: （無輸出）"),
        (FileNotFoundError("no such file"), "FileNotFoundError"),
        (subprocess.TimeoutExpired(cmd="claude", timeout=15), "TimeoutExpired"),
    ],
)
def test_version_probe_reports_what_is_broken_instead_of_raising(outcome, fragment):
    """探測失敗不拋例外：把壞在哪寫在結果裡。"""
    side_effect = outcome if isinstance(outcome, BaseException) else None
    return_value = None if side_effect else outcome
    with mock.patch.object(subprocess, "run", side_effect=side_effect, return_value=return_value):
        result = asyncio.run(diagnostics.probe_cli_version(_claude()))

    assert set(result) == {"cli_version_error"} and fragment in result["cli_version_error"]


# ----------------------------------------------------------------------
# 帳號（Account）
# ----------------------------------------------------------------------


def test_account_probe_keeps_only_non_identifying_fields():
    """只留方案相關的欄位；CLI 同時回傳的 e-mail 與組織一律丟掉。"""
    payload = {
        "loggedIn": True,
        "subscriptionType": "max",
        "authMethod": "claude.ai",
        "apiProvider": "firstParty",
        "email": "someone@example.com",
        "orgId": "org-1",
        "orgName": "Someone's Org",
    }
    client = _claude()
    with mock.patch.object(subprocess, "run", return_value=_completed(json.dumps(payload))) as run:
        result = asyncio.run(diagnostics.probe_account(client))

    assert result == {
        "status": "ok",
        "logged_in": True,
        "subscription_type": "max",
        "auth_method": "claude.ai",
        "api_provider": "firstParty",
    }
    assert run.call_args.args[0] == [client.cli_path, "auth", "status", "--json"]


def test_account_probe_uses_the_injected_token(use_settings):
    """容器以注入的 token 認證：探測要帶客戶端的環境，否則會誤報未登入。"""
    use_settings(LLM_CLAUDE_CODE_OAUTH_TOKEN="sk-ant-oat01-container")
    with mock.patch.object(subprocess, "run", return_value=_completed('{"loggedIn": true}')) as run:
        result = asyncio.run(diagnostics.probe_account(_claude()))

    assert result["logged_in"] is True and result["subscription_type"] is None
    assert run.call_args.kwargs["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-ant-oat01-container"


@pytest.mark.parametrize(
    ("outcome", "fragment"),
    [
        (_completed(stderr="not logged in", returncode=1), "exit=1: not logged in"),
        (_completed("plain text"), "輸出非 JSON"),
        (_completed("[1, 2]"), "輸出 JSON 不是物件"),
        (OSError("cannot run"), "OSError"),
    ],
)
def test_account_probe_failure_is_unknown(outcome, fragment):
    side_effect = outcome if isinstance(outcome, BaseException) else None
    return_value = None if side_effect else outcome
    with mock.patch.object(subprocess, "run", side_effect=side_effect, return_value=return_value):
        result = asyncio.run(diagnostics.probe_account(_claude()))

    assert result["status"] == "unknown" and fragment in result["detail"]


def test_account_probe_is_unsupported_for_other_types():
    with mock.patch.object(subprocess, "run") as run:
        for client in (_agy(), _relay()):
            assert asyncio.run(diagnostics.probe_account(client))["status"] == "unsupported"

    run.assert_not_called()


# ----------------------------------------------------------------------
# 認證（Authentication）
# ----------------------------------------------------------------------


def test_auth_probe_sends_one_minimal_structured_request():
    """認證探測走客戶端平常的生成路徑：一個最小的請求，要求回 ``{"ok": true}``。"""
    client = _relay()
    result = LLMGenerateResult(raw_content='{"ok": true}', parsed_data={"ok": True}, model_name="(yinli)m", attempt_count=1)
    with mock.patch.object(LLMClient, "generate_structured_data", new=mock.AsyncMock(return_value=result)) as generate:
        outcome = asyncio.run(diagnostics.probe_auth(client))

    assert outcome["status"] == "ok" and "(yinli)m" in outcome["detail"]
    system_prompt, user_prompt, schema = generate.await_args.args
    assert "ok" in user_prompt and schema["required"] == ["ok"]
    assert generate.await_count == 1


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (LLMServiceError.of(FailureKind.CONFIG, "金鑰無效（401）"), "LLM_CONFIG"),
        (LLMServiceError.of(FailureKind.QUOTA, "額度用完 (Quota)"), "LLM_QUOTA"),
        (RuntimeError("unexpected"), "LLM_SERVICE_ERROR"),
    ],
)
def test_auth_probe_failure_is_reported_not_raised(error, code):
    with mock.patch.object(LLMClient, "generate_structured_data", new=mock.AsyncMock(side_effect=error)):
        outcome = asyncio.run(diagnostics.probe_auth(_relay()))

    assert (outcome["status"], outcome["error_code"]) == ("failed", code)
    assert outcome["detail"]


# ----------------------------------------------------------------------
# 經由 API（Through the API）
# ----------------------------------------------------------------------


@pytest.fixture
def cli_endpoints(use_settings):
    use_settings(
        LLM_ENDPOINTS={
            "relay": LLMEndpointSettings(base_url="https://relay.example/v1", api_key=SecretStr("k"), models=("m",)),
        },
        LLM_CLAUDE_CODE_MODELS=("opus@low|high",),
        LLM_ANTIGRAVITY_MODELS=("gemini-x@low|high",),
    )


def _fake_cli(command, **_kwargs) -> subprocess.CompletedProcess:
    """依指令回應的假 CLI。A fake CLI that answers by command."""
    if command[1:] == ["--version"]:
        return _completed("9.9.9 (fake)\n")
    if command[1:] == ["auth", "status", "--json"]:
        return _completed('{"loggedIn": true, "subscriptionType": "max", "email": "someone@example.com"}')
    raise AssertionError(f"不該執行：{command}")


def test_check_reports_the_cli_behind_the_endpoint(client, cli_endpoints):
    """``POST /v1/check`` 對命令列類端點：回 CLI 的路徑、版本與帳號，不含 e-mail。"""
    with mock.patch.object(subprocess, "run", side_effect=_fake_cli):
        response = client.post("/v1/check", headers=bearer(), json={"endpoint": "claude-code", "model": "opus"})

    assert response.status_code == 200
    detail = response.json()["detail"]
    assert detail["cli_version"] == "9.9.9 (fake)" and detail["effort"] == "high"
    assert detail["account"] == {
        "status": "ok", "logged_in": True, "subscription_type": "max", "auth_method": None, "api_provider": None,
    }
    assert detail["oauth_token_configured"] is False
    assert "someone@example.com" not in response.text


def test_check_on_an_http_endpoint_runs_no_command(client, cli_endpoints):
    with mock.patch.object(subprocess, "run") as run:
        response = client.post("/v1/check", headers=bearer(), json={"endpoint": "relay", "model": "m"})

    assert response.status_code == 200 and response.json()["detail"] == {}
    run.assert_not_called()


def test_status_probes_each_cli_version_once(client, cli_endpoints):
    """``GET /v1/status``：每個 CLI 的版本只探測一次，之後用記住的結果。"""
    with mock.patch.object(subprocess, "run", side_effect=_fake_cli) as run:
        first = client.get("/v1/status", headers=bearer()).json()
        second = client.get("/v1/status", headers=bearer()).json()

    by_id = {endpoint["id"]: endpoint for endpoint in first["endpoints"]}
    assert by_id["claude-code"]["detail"]["cli_version"] == "9.9.9 (fake)"
    assert by_id["antigravity"]["detail"]["cli_version"] == "9.9.9 (fake)"
    assert by_id["relay"]["detail"] == {}
    assert second["endpoints"] == first["endpoints"]
    assert run.call_count == 2


def test_status_shows_the_default_effort_not_the_trial_clients(client, cli_endpoints, use_settings):
    """``GET /v1/status`` 的 ``effort`` 是請求沒給 effort 時會用的值，不是試建客戶端用的白名單第一個值。"""
    use_settings(LLM_CLAUDE_CODE_EFFORT="high")
    with mock.patch.object(subprocess, "run", side_effect=_fake_cli):
        body = client.get("/v1/status", headers=bearer()).json()

    claude = next(e for e in body["endpoints"] if e["id"] == "claude-code")["detail"]
    assert claude["effort"] == "high"  # 白名單是 opus@low|high：試建的客戶端拿的是 low


def test_cli_endpoint_with_an_empty_allowlist_is_not_ready(client, cli_endpoints, use_settings, tmp_path):
    """命令列類端點的白名單是空的、執行檔也不在（2026-12-03 正式機的 antigravity）：不算就緒，原因兩個都說。"""
    use_settings(LLM_ANTIGRAVITY_MODELS=(), LLM_ANTIGRAVITY_CLI_PATH=str(tmp_path / "missing" / "agy"))
    body = client.get("/v1/endpoints", headers=bearer()).json()

    antigravity = next(e for e in body["endpoints"] if e["id"] == "antigravity")
    assert antigravity["ready"] is False
    assert "LLM_ANTIGRAVITY_MODELS" in antigravity["problem"]
    assert "LLM_ANTIGRAVITY_CLI_PATH" in antigravity["problem"]


def test_status_retries_a_failed_version_probe(client, cli_endpoints):
    """版本探測失敗不會被記住：下一次再試。"""
    with mock.patch.object(subprocess, "run", side_effect=OSError("cannot run")):
        broken = client.get("/v1/status", headers=bearer()).json()
    with mock.patch.object(subprocess, "run", side_effect=_fake_cli):
        fixed = client.get("/v1/status", headers=bearer()).json()

    claude = lambda body: next(e for e in body["endpoints"] if e["id"] == "claude-code")["detail"]  # noqa: E731
    assert "cli_version_error" in claude(broken) and "cli_version" not in claude(broken)
    assert claude(fixed)["cli_version"] == "9.9.9 (fake)"
