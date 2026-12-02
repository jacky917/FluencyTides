"""執行期設定服務與 config API(唯讀)的單元測試。

Unit tests for the runtime config service and API (read-only).

對應計畫 docs/archive/runtime_config_service_FEAT_2026-08-29.md §3.5。``MODIFY_*`` 白名單設定
已由能力路由取代,這裡只剩 runtime 對帳區塊。模型商的客戶端在 LLM 服務裡執行,所以命令列端點的診斷
(CLI 路徑、版本、帳號、認證實測)是後端轉述服務的試建檢查,這裡用假的服務驗證轉述的內容。
"""

import asyncio
import json
from types import SimpleNamespace
from unittest import mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.config import router as config_router
from app.core.config import settings
from app.services import capability_route_service
from app.services.runtime_config_service import RuntimeConfigService
from tests.fake_llm_service import FakeLLMService, endpoint, error_response

_CLI_DETAIL = {
    "cli_path": "/usr/local/bin/claude",
    "effort": "high",
    "cli_version": "2.1.0 (Claude Code)",
    "oauth_token_configured": True,
    "oauth_token_format_ok": True,
    "oauth_token_format_error": None,
    "account": {
        "status": "ok", "logged_in": True, "subscription_type": None, "auth_method": "oauth_token",
        "api_provider": "firstParty",
    },
}


def _make_app(llm_client=None) -> FastAPI:
    """建立只掛 config router 的最小 app(繞過 lifespan/DB)。

    Build a minimal app with only the config router, bypassing lifespan.
    """
    app = FastAPI()
    app.include_router(config_router, prefix="/api/v1")
    app.state.llm_client = llm_client
    return app


def _info(state=None, **kwargs) -> dict:
    return asyncio.run(RuntimeConfigService().get_runtime_info(state or SimpleNamespace(llm_client=None), **kwargs))


@pytest.fixture
def cli_global(llm_whitelist):
    """.env 那一層指向命令列端點 claude-code / opus,服務的試建檢查回報一組正常的探測結果。"""
    llm_whitelist.check_detail = dict(_CLI_DETAIL)
    with mock.patch.multiple(settings, LLM_PROVIDER="claude-code", LLM_MODEL_NAME="opus"):
        yield llm_whitelist


# ----------------------------------------------------------------------
# 基本區塊（Basic blocks）
# ----------------------------------------------------------------------


def test_runtime_info_reads_live_client_label():
    state = SimpleNamespace(llm_client=SimpleNamespace(model_label="(claude-code)opus-5@medium"))

    info = _info(state)

    assert info["llm_label"] == "(claude-code)opus-5@medium"
    assert info["anki_connect_url"] == settings.ANKI_CONNECT_URL


def test_runtime_info_none_client():
    assert _info()["llm_label"] is None


def test_endpoint_shape():
    """只回 runtime 區塊;舊的 configs(MODIFY_*)與 /config/{key} 已移除。"""
    fake_client = SimpleNamespace(model_label="(claude-code)opus-5@medium")
    client = TestClient(_make_app(llm_client=fake_client))

    resp = client.get("/api/v1/config")

    body = resp.json()
    assert resp.status_code == 200 and set(body) == {"runtime"}
    assert body["runtime"]["llm_label"] == "(claude-code)opus-5@medium"
    assert set(body["runtime"]) == {
        "llm_label", "llm_client_matches_global", "llm_provider", "anki_connect_url", "claude_code",
        "capability_routes", "llm_endpoints", "llm_service",
    }
    assert client.get("/api/v1/config/AUDIO_MODEL_NAME").status_code == 404


# ----------------------------------------------------------------------
# 命令列端點的診斷：轉述 LLM 服務的試建檢查（The CLI block relays the service's check）
# ----------------------------------------------------------------------


def test_cli_probe_relays_what_the_service_found(cli_global):
    """全域端點是命令列類:claude_code 區塊就是服務試建檢查的結果(CLI 路徑、版本、帳號),不含 token 本身。"""
    block = _info()["claude_code"]

    assert block == {
        "client_initialized": True,
        "cli_path": "/usr/local/bin/claude",
        "cli_version": "2.1.0 (Claude Code)",
        "effort": "high",
        "oauth_token_configured": True,
        "oauth_token_format_ok": True,
        "oauth_token_format_error": None,
        "auth_check": {"status": "skipped", "detail": "未要求(check_auth=false)"},
        "account": _CLI_DETAIL["account"],
    }
    [check] = cli_global.bodies("/v1/check")
    # 檢查的是實際會生效的那一組(.env 那一層的 effort 是服務公布的預設);沒有要求認證實測就只做靜態檢查
    assert (check["endpoint"], check["model"], check["effort"], check["probe"]) == (
        "claude-code", "opus", "high", "config",
    )
    assert "omit_effort" not in check


def test_cli_probe_reports_a_version_probe_failure(cli_global):
    """服務執行 claude --version 失敗:錯誤摘要原樣出現在 cli_version_error,其餘欄位照常。"""
    cli_global.check_detail = {"cli_path": "/usr/local/bin/claude", "cli_version_error": "exit=127: not found"}

    block = _info()["claude_code"]

    assert block["client_initialized"] is True and block["cli_version"] is None
    assert block["cli_version_error"] == "exit=127: not found"
    assert block["account"]["status"] == "unknown"


def test_cli_probe_flags_a_token_format_error(cli_global):
    """token 內含空白(複製 setup-token 輸出時被斷行切開):服務的靜態檢查會指出來,後端照轉。"""
    cli_global.check_detail = {
        **_CLI_DETAIL,
        "oauth_token_format_ok": False,
        "oauth_token_format_error": "token 內含空白字元（疑為複製 setup-token 輸出時被斷行切開）",
    }

    block = _info()["claude_code"]

    assert block["oauth_token_configured"] is True and block["oauth_token_format_ok"] is False
    assert "空白" in block["oauth_token_format_error"]
    assert "sk-ant-" not in json.dumps(block, ensure_ascii=False)


@pytest.mark.parametrize(
    ("auth_check", "expected_status"),
    [
        ({"status": "ok", "detail": "最小請求成功（(claude-code)opus@high，第 1 次嘗試）"}, "ok"),
        ({"status": "failed", "detail": "authentication_error: invalid token", "error_code": "LLM_AUTH"}, "failed"),
    ],
)
def test_auth_check_is_done_by_the_service_only_when_asked(cli_global, auth_check, expected_status):
    """check_auth=true:請服務另外送一個最小的真實請求(probe=auth),結果寫在 auth_check。"""
    cli_global.check_detail = {**_CLI_DETAIL, "auth_check": auth_check}

    block = _info(check_auth=True)["claude_code"]

    assert cli_global.bodies("/v1/check")[0]["probe"] == "auth"
    assert block["auth_check"]["status"] == expected_status
    assert block["auth_check"]["detail"] == auth_check["detail"]


def test_cli_probe_reports_a_failed_check_without_raising(cli_global):
    """服務的試建檢查沒通過(找不到執行檔):不拋例外,寫在 cli_version_error——診斷端點要能帶病回報。"""
    cli_global.queue("/v1/check", error_response(502, "LLM_CONFIG", "找不到 claude 執行檔。", "config", False))

    block = _info(check_auth=True)["claude_code"]

    assert block["client_initialized"] is False and block["cli_path"] is None
    assert block["cli_version_error"] == "LLM 服務的試建檢查沒有通過：找不到 claude 執行檔。"
    assert block["auth_check"]["status"] == "failed"


def test_cli_probe_reports_an_unreachable_service(cli_global):
    """連不上 LLM 服務:claude_code 與 llm_service 兩個區塊都說得出來,其餘照常回報。"""
    for path in ("/v1/check", "/v1/status"):
        cli_global.queue(path, *[httpx.ConnectError("refused")] * 3)

    info = _info()

    assert info["claude_code"]["client_initialized"] is False
    assert "LLM 服務" in info["claude_code"]["cli_version_error"]
    assert info["llm_service"]["reachable"] is False and "LLM_UNREACHABLE" in info["llm_service"]["error"]
    assert info["anki_connect_url"] == settings.ANKI_CONNECT_URL


def test_non_cli_provider_has_no_probe_block(llm_whitelist):
    info = _info()

    assert info["llm_provider"] == "google" and info["claude_code"] is None
    assert "/v1/check" not in llm_whitelist.paths()


def test_runtime_info_probes_the_global_cli_endpoint(llm_route_db, cli_global):
    """全域 * 設成另一個命令列模型時,診斷跟著全域設定(不是 .env 的那一層);DB 層沒有 effort 就明確不傳。"""
    asyncio.run(capability_route_service.set_route("*", "claude-code", "haiku", None, updated_by="api"))
    cli_global.requests.clear()

    info = _info()

    [check] = cli_global.bodies("/v1/check")
    assert info["llm_provider"] == "claude-code"
    assert (check["model"], check.get("omit_effort")) == ("haiku", True)
    assert info["claude_code"]["client_initialized"] is True


def test_cli_probe_recognises_a_custom_cli_endpoint_by_its_type(llm_route_db):
    """命令列端點不一定叫 claude-code:類型來自服務的端點清單。"""
    service = FakeLLMService([endpoint("my-claude", "claude-code", ("opus@high",))])
    service.check_detail = dict(_CLI_DETAIL)
    with service.installed(), mock.patch.multiple(settings, LLM_PROVIDER="my-claude", LLM_MODEL_NAME="opus"):
        service.publish()
        info = _info()

    assert info["claude_code"]["cli_version"] == "2.1.0 (Claude Code)"


# ----------------------------------------------------------------------
# LLM 服務與端點清單（The LLM service and its endpoint list）
# ----------------------------------------------------------------------


def test_llm_service_block_reports_version_and_endpoint_states(llm_whitelist):
    info = _info()["llm_service"]

    assert info["url"] == "http://llm-service.test" and info["reachable"] is True
    assert (info["version"], info["contract_version"], info["git_sha"], info["app"]) == (
        "1.0.0", "1.0", "fake-sha", "fluencytides",
    )
    assert [item["id"] for item in info["endpoints"]] == ["claude-code", "google", "yinli"]
    assert "backend-key" not in json.dumps(info)


def test_llm_service_block_without_a_configured_url():
    """LLM_SERVICE_URL 沒設:區塊說得出原因,端點清單標成不可用(不是「沒有端點」)。"""
    info = _info()

    assert info["llm_service"]["url"] is None and info["llm_service"]["reachable"] is False
    assert "LLM_SERVICE_URL 未設定" in info["llm_service"]["error"]
    assert info["llm_endpoints"]["available"] is False and info["llm_endpoints"]["endpoints"] == []
    assert "LLM_SERVICE_URL 未設定" in info["llm_endpoints"]["error"]


# ----------------------------------------------------------------------
# 模型路由的診斷（模型路由計畫 D9）
# ----------------------------------------------------------------------


def test_runtime_info_lists_routes_and_endpoints_without_secrets(llm_route_db, llm_whitelist, declare_route_key):
    """runtime 列出各用途生效的設定與來源、端點與白名單（不含金鑰與網址）；全域端點取自全域 * 的設定。"""
    declare_route_key("test.diag", "診斷測試")
    asyncio.run(capability_route_service.set_route("*", "yinli", "m1", None, updated_by="api"))

    info = _info()

    routes = {route["route_key"]: route["capabilities"]["llm"] for route in info["capability_routes"]["routes"]}
    assert info["capability_routes"]["db_unavailable"] is False
    assert (routes["*"]["source"], routes["*"]["label"]) == ("global", "(yinli)m1")
    assert (routes["test.diag"]["source"], routes["test.diag"]["label"]) == ("global", "(yinli)m1")
    assert info["llm_provider"] == "yinli"
    assert info["claude_code"] is None  # 全域端點不是 CLI 型：不探測 claude-code
    assert info["llm_endpoints"]["available"] is True and info["llm_endpoints"]["error"] is None
    endpoints = {item["id"]: item for item in info["llm_endpoints"]["endpoints"]}
    assert endpoints["yinli"] == {
        "id": "yinli", "type": "openai", "listed": True, "ready": True, "problem": None,
        "models": [{"name": "m1", "efforts": []}, {"name": "m2", "efforts": []}],
        "audio_models": [], "audio_transport": None,
    }
    text = json.dumps(info, ensure_ascii=False)
    assert "backend-key" not in text and "base_url" not in text and "api_key" not in text


def test_runtime_info_still_reports_when_routes_fail(llm_route_db, llm_whitelist, caplog):
    """組各用途清單時發生非預期錯誤：該區塊帶錯誤說明並記 traceback，其餘照常回報（帶病回報）。"""
    with mock.patch.object(capability_route_service, "list_routes", side_effect=RuntimeError("boom")):
        info = _info()

    assert info["capability_routes"] == {"error": "RuntimeError: boom"}
    assert info["anki_connect_url"] == settings.ANKI_CONNECT_URL
    assert info["llm_endpoints"]["endpoints"]
    assert "診斷端點組 capability_routes 失敗" in caplog.text


def test_runtime_info_lists_skipped_endpoints(llm_route_db, llm_whitelist):
    """LLM 服務因為設定有誤而跳過的端點列在 llm_endpoints.skipped，附原因。"""
    llm_whitelist.skipped = [{"id": "bad", "reason": "API_KEY 未設定"}]
    llm_whitelist.publish()

    assert _info()["llm_endpoints"]["skipped"] == {"bad": "API_KEY 未設定"}


def test_refresh_global_client_follows_the_global_route(llm_route_db, llm_whitelist):
    """全域客戶端依全域 * 建立：設了 * 就用它，沒設就用 .env。"""
    state = SimpleNamespace()
    asyncio.run(capability_route_service.refresh_global_client(state))
    assert state.llm_client.model_label == "gemini-3.5-flash"

    asyncio.run(capability_route_service.set_route("*", "yinli", "m2", None, updated_by="api"))
    asyncio.run(capability_route_service.refresh_global_client(state))
    assert state.llm_client.model_label == "(yinli)m2"


def test_refresh_global_client_failure_leaves_none_and_logs(llm_route_db, llm_whitelist, caplog):
    """全域客戶端建不起來（例如模型沒設）：不拋出（不影響啟動與寫入），設為 None 並記 WARNING。"""
    state = SimpleNamespace(llm_client=object())
    with mock.patch.object(settings, "LLM_MODEL_NAME", ""):
        asyncio.run(capability_route_service.refresh_global_client(state))

    assert state.llm_client is None
    assert "全域 LLM 客戶端建立失敗" in caplog.text and "模型名為空" in caplog.text


def test_runtime_info_flags_a_global_client_out_of_sync(llm_route_db, llm_whitelist, caplog):
    """全域客戶端與全域 * 目前的設定不一致（例如啟動時讀不到 DB 而用了 .env、之後 DB 恢復）：
    llm_client_matches_global 為 False 並記 WARNING，不讓標籤與端點互相矛盾而沒有提示。"""
    state = SimpleNamespace(llm_client=None)
    asyncio.run(capability_route_service.refresh_global_client(state))  # 依 .env 建立
    info = _info(state)
    assert info["llm_client_matches_global"] is True

    asyncio.run(capability_route_service.set_route("*", "yinli", "m1", None, updated_by="api"))  # 沒有重建
    info = _info(state)

    assert info["llm_client_matches_global"] is False
    assert (info["llm_label"], info["llm_provider"]) == ("gemini-3.5-flash", "yinli")
    assert "不一致" in caplog.text


def test_runtime_info_cannot_compare_when_routes_fail(llm_route_db, llm_whitelist):
    """組不出清單時無法比對：llm_client_matches_global 為 None，llm_provider 退回 .env 的 LLM_PROVIDER。"""
    with mock.patch.object(capability_route_service, "list_routes", side_effect=RuntimeError("boom")):
        info = _info()

    assert info["llm_client_matches_global"] is None
    assert info["llm_provider"] == "google"
