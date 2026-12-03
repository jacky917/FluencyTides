"""服務骨架的 API 測試：健康檢查、認證、端點清單、狀態、預設模型、錯誤格式。

Tests for the HTTP layer of the service skeleton. Nothing here calls a model
provider: these routes only read settings and the default-model store.
"""

import pytest
from pydantic import SecretStr

from app.config import CONTRACT_VERSION, LLMEndpointSettings
from tests.conftest import ADMIN_KEY, LIMITED_KEY, bearer

_ERROR_FIELDS = {"error_code", "message", "kind", "retryable", "details"}


@pytest.fixture(autouse=True)
def _endpoints(use_settings):
    """一個中轉站（含音訊模型）與 claude-code 的白名單。Shared endpoint settings."""
    use_settings(
        LLM_ENDPOINTS={
            "relay": LLMEndpointSettings(
                base_url="https://relay.example/v1",
                api_key=SecretStr("relay-secret-key"),
                models=("gemini-3.5-flash",),
                audio_models=("gemini-audio",),
            ),
            "broken": LLMEndpointSettings(base_url="https://x.example/v1", models=("m",)),
        },
        LLM_CLAUDE_CODE_MODELS=("opus@low|high", "haiku"),
        LLM_CLAUDE_CODE_EFFORT="high",
    )


# ----------------------------------------------------------------------
# 健康檢查與認證（Health and authentication）
# ----------------------------------------------------------------------


def test_health_needs_no_key(client, monkeypatch):
    """``GET /health`` 不用認證，回報服務名、契約版本與 git commit。"""
    monkeypatch.setenv("APP_GIT_SHA", "abc1234")

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "llm-service",
        "version": "1.0.0",
        "contract_version": CONTRACT_VERSION,
        "git_sha": "abc1234",
    }


def test_health_reports_unknown_sha_for_local_runs(client, monkeypatch):
    """沒有 ``APP_GIT_SHA``（本機執行）：回 unknown。"""
    monkeypatch.delenv("APP_GIT_SHA", raising=False)

    assert client.get("/health").json()["git_sha"] == "unknown"


@pytest.mark.parametrize("path", ["/v1/endpoints", "/v1/status", "/v1/defaults"])
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic x"}])
def test_routes_need_a_valid_key(client, path, headers):
    """沒帶 key 或 key 不對：401，body 是契約的錯誤格式。"""
    response = client.get(path, headers=headers)

    assert response.status_code == 401
    body = response.json()
    assert set(body) == _ERROR_FIELDS
    assert body["error_code"] == "LLM_CONFIG" and body["kind"] == "config" and body["retryable"] is False


def test_unknown_path_and_wrong_method_use_the_error_format(client):
    """路徑不存在、方法不對：仍然是契約的錯誤格式。"""
    for response in (client.get("/v1/nope"), client.post("/health")):
        assert response.status_code in (404, 405)
        assert set(response.json()) == _ERROR_FIELDS
        assert response.json()["error_code"] == "LLM_REJECTED"


# ----------------------------------------------------------------------
# 端點清單與狀態（Endpoint list and status）
# ----------------------------------------------------------------------


def test_endpoints_lists_what_the_key_may_use(client):
    """列出這把 key 可以用的端點：白名單、標籤規則、預設 effort、最久的時間；不含金鑰與網址。"""
    response = client.get("/v1/endpoints", headers=bearer())

    assert response.status_code == 200
    body = response.json()
    by_id = {endpoint["id"]: endpoint for endpoint in body["endpoints"]}
    assert list(by_id) == ["antigravity", "claude-code", "relay"]
    assert by_id["claude-code"] == {
        "id": "claude-code",
        "type": "claude-code",
        "listed": True,
        "models": [{"name": "opus", "efforts": ["low", "high"]}, {"name": "haiku", "efforts": []}],
        "audio_models": [],
        "audio_transport": None,
        "supports_effort": True,
        "supports_text": False,
        "default_effort": "high",
        "label": {"prefix": "(claude-code)", "strip_model_prefix": "claude-"},
        "max_duration_seconds": 1810,
        "ready": True,
        "problem": None,
    }
    assert by_id["antigravity"]["max_duration_seconds"] == 2740
    relay = by_id["relay"]
    assert relay["audio_models"] == [{"name": "gemini-audio", "efforts": []}]
    assert relay["audio_transport"] == "input_audio"
    assert relay["supports_effort"] is False and relay["default_effort"] is None
    assert relay["label"] == {"prefix": "(relay)", "strip_model_prefix": ""}
    assert relay["max_duration_seconds"] == 300
    assert body["skipped"] == [{"id": "broken", "reason": "API_KEY 未設定"}]
    assert "relay-secret-key" not in response.text and "relay.example" not in response.text


def test_endpoints_are_limited_to_the_keys_list(client):
    """只能用 relay 的 key：看不到其他端點，也看不到別人被跳過的端點。"""
    body = client.get("/v1/endpoints", headers=bearer(LIMITED_KEY)).json()

    assert [endpoint["id"] for endpoint in body["endpoints"]] == ["relay"]
    assert body["skipped"] == []


def test_config_version_changes_exactly_when_the_listed_content_changes(client, use_settings):
    """``config_version`` 是內容的雜湊：內容沒變就不變，白名單或預設 effort 一變就變。"""
    first = client.get("/v1/endpoints", headers=bearer()).json()["config_version"]
    again = client.get("/v1/endpoints", headers=bearer()).json()["config_version"]
    assert first == again and first.startswith("sha256:")

    use_settings(LLM_CLAUDE_CODE_MODELS=("opus@low|high",))
    changed = client.get("/v1/endpoints", headers=bearer()).json()["config_version"]
    use_settings(LLM_CLAUDE_CODE_EFFORT="low")
    changed_again = client.get("/v1/endpoints", headers=bearer()).json()["config_version"]

    assert len({first, changed, changed_again}) == 3


def test_invalid_default_effort_makes_the_endpoint_not_ready(client, use_settings):
    """端點的預設 effort 設成不接受的值：``ready`` 為 false，``problem`` 指出是哪個設定。"""
    use_settings(LLM_CLAUDE_CODE_EFFORT="ultra")

    body = client.get("/v1/endpoints", headers=bearer()).json()
    claude = next(endpoint for endpoint in body["endpoints"] if endpoint["id"] == "claude-code")

    assert claude["ready"] is False and claude["default_effort"] is None
    assert "LLM_CLAUDE_CODE_EFFORT" in claude["problem"]


def test_status_reports_each_usable_endpoint(client):
    """``GET /v1/status``：服務的版本、是哪個應用在問，以及每個可用端點的狀態。"""
    body = client.get("/v1/status", headers=bearer(LIMITED_KEY)).json()

    assert body["service"] == "llm-service" and body["app"] == "otherapp"
    assert body["contract_version"] == CONTRACT_VERSION
    assert [endpoint["id"] for endpoint in body["endpoints"]] == ["relay"]
    assert body["endpoints"][0]["ready"] is True and body["endpoints"][0]["in_flight"] == 0


# ----------------------------------------------------------------------
# 預設模型（Default models）
# ----------------------------------------------------------------------


def test_defaults_are_empty_until_something_sets_them(client):
    """沒有任何一層設定過：兩格都是 null，版本 0。"""
    assert client.get("/v1/defaults", headers=bearer()).json() == {
        "version": 0,
        "text": None,
        "audio": None,
        "problem": None,
    }


def test_unreadable_state_file_is_reported_and_not_replaced_by_env(client, use_settings):
    """狀態檔讀不出來：GET /v1/defaults 的 problem 說明原因；靠預設的請求回 LLM_CONFIG，不改用 .env 的模型。"""
    from pathlib import Path

    from app import defaults
    from app.config import settings

    use_settings(LLMSVC_DEFAULT={"text": {"endpoint": "claude-code", "model": "haiku"}})
    path = Path(settings.LLMSVC_STATE_DIR) / defaults.STATE_FILE_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json", encoding="utf-8")
    defaults._store = None

    shown = client.get("/v1/defaults", headers=bearer()).json()
    generated = client.post(
        "/v1/structured",
        headers=bearer(),
        json={"system_prompt": "S", "user_prompt": "hi", "response_schema": {"type": "object", "properties": {}}},
    )

    assert shown["text"] is None and str(path) in shown["problem"]
    assert generated.status_code == 502 and generated.json()["error_code"] == "LLM_CONFIG"
    assert "狀態檔讀不出來" in generated.json()["message"]


def test_set_text_default_and_read_it_back(client):
    """設定文字的預設：回傳的就是查詢會看到的內容，effort 是實際會用的值。"""
    response = client.put(
        "/v1/defaults/text", headers=bearer(), json={"endpoint": "Claude-Code", "model": "opus", "effort": "LOW"}
    )

    assert response.status_code == 200
    body = response.json()
    assert body == client.get("/v1/defaults", headers=bearer()).json()
    assert body["version"] == 1 and body["audio"] is None
    text = body["text"]
    assert (text["endpoint"], text["model"], text["effort"], text["omit_effort"]) == ("claude-code", "opus", "low", False)
    assert text["model_label"] == "(claude-code)opus@low"
    assert text["source"] == "app" and text["updated_by"] == "fluencytides" and text["problem"] is None
    assert text["updated_at"]


def test_text_default_without_effort_shows_the_effective_one(client, use_settings):
    """設定時沒給 effort：查詢時顯示端點目前的預設值，端點的預設變了它跟著變。"""
    client.put("/v1/defaults/text", headers=bearer(), json={"endpoint": "claude-code", "model": "opus"})
    assert client.get("/v1/defaults", headers=bearer()).json()["text"]["effort"] == "high"

    use_settings(LLM_CLAUDE_CODE_EFFORT="low")

    text = client.get("/v1/defaults", headers=bearer()).json()["text"]
    assert text["effort"] == "low" and text["model_label"] == "(claude-code)opus@low"


def test_set_audio_default(client):
    """設定音訊的預設：模型要在音訊白名單內。"""
    response = client.put(
        "/v1/defaults/audio", headers=bearer(), json={"endpoint": "relay", "model": "gemini-audio"}
    )

    assert response.status_code == 200
    audio = response.json()["audio"]
    assert (audio["endpoint"], audio["model"], audio["effort"]) == ("relay", "gemini-audio", None)
    assert audio["model_label"] == "(relay)gemini-audio"


@pytest.mark.parametrize(
    ("slot", "body", "status", "code"),
    [
        ("text", {"endpoint": "claude-code", "model": "sonnet"}, 502, "LLM_CONFIG"),
        ("text", {"endpoint": "claude-code", "model": "opus", "effort": "max"}, 502, "LLM_CONFIG"),
        ("text", {"endpoint": "missing", "model": "m"}, 502, "LLM_CONFIG"),
        ("audio", {"endpoint": "relay", "model": "gemini-3.5-flash"}, 502, "LLM_CONFIG"),
        ("text", {"endpoint": "claude-code"}, 422, "LLM_REJECTED"),
        ("text", {"endpoint": "claude-code", "model": "opus", "effort": "low", "omit_effort": True}, 422, "LLM_REJECTED"),
        ("text", {"endpoint": "claude-code", "model": "opus", "temperature": 1}, 422, "LLM_REJECTED"),
        ("audio", {"endpoint": "relay", "model": "gemini-audio", "effort": "low"}, 422, "LLM_REJECTED"),
    ],
)
def test_rejected_default_leaves_the_previous_value(client, slot, body, status, code):
    """不合格的預設：回錯誤，原本的值與版本都不動。"""
    client.put("/v1/defaults/text", headers=bearer(), json={"endpoint": "claude-code", "model": "haiku"})
    before = client.get("/v1/defaults", headers=bearer()).json()

    response = client.put(f"/v1/defaults/{slot}", headers=bearer(), json=body)

    assert response.status_code == status
    assert response.json()["error_code"] == code
    assert set(response.json()) == _ERROR_FIELDS
    assert client.get("/v1/defaults", headers=bearer()).json() == before


def test_each_key_has_its_own_default(client):
    """每把 key 各自一份：一個應用改了，另一個不受影響。"""
    client.put("/v1/defaults/text", headers=bearer(), json={"endpoint": "claude-code", "model": "haiku"})

    assert client.get("/v1/defaults", headers=bearer(LIMITED_KEY)).json()["text"] is None

    client.put("/v1/defaults/text", headers=bearer(LIMITED_KEY), json={"endpoint": "relay", "model": "gemini-3.5-flash"})
    assert client.get("/v1/defaults", headers=bearer()).json()["text"]["model"] == "haiku"
    assert client.get("/v1/defaults", headers=bearer(LIMITED_KEY)).json()["text"]["model"] == "gemini-3.5-flash"


def test_key_cannot_set_a_default_on_an_endpoint_it_may_not_use(client):
    """不能用的端點不能設成預設：403。"""
    response = client.put(
        "/v1/defaults/text", headers=bearer(LIMITED_KEY), json={"endpoint": "claude-code", "model": "haiku"}
    )

    assert response.status_code == 403
    assert response.json()["error_code"] == "LLM_CONFIG"


def test_service_scope_needs_the_admin_right(client):
    """改整個服務共用的預設要有管理權限；沒有的 key 回 403，什麼都不變。"""
    body = {"endpoint": "relay", "model": "gemini-3.5-flash"}

    refused = client.put("/v1/defaults/text?scope=service", headers=bearer(LIMITED_KEY), json=body)
    assert refused.status_code == 403 and "ADMIN" in refused.json()["message"]
    assert client.delete("/v1/defaults/text?scope=service", headers=bearer(LIMITED_KEY)).status_code == 403
    assert client.get("/v1/defaults", headers=bearer()).json()["version"] == 0

    allowed = client.put("/v1/defaults/text?scope=service", headers=bearer(), json=body)
    assert allowed.status_code == 200 and allowed.json()["text"]["source"] == "service"
    assert client.get("/v1/defaults", headers=bearer(LIMITED_KEY)).json()["text"]["source"] == "service"


def test_delete_falls_back_through_the_layers(client, use_settings):
    """拿掉自己的預設：退回共用的，再退回 .env 的初始值；本來就沒設也回 200。"""
    use_settings(LLMSVC_DEFAULT={"text": {"endpoint": "claude-code", "model": "haiku"}})
    client.put("/v1/defaults/text?scope=service", headers=bearer(), json={"endpoint": "claude-code", "model": "opus"})
    client.put("/v1/defaults/text", headers=bearer(), json={"endpoint": "relay", "model": "gemini-3.5-flash"})

    assert client.delete("/v1/defaults/text", headers=bearer()).json()["text"]["source"] == "service"
    assert client.delete("/v1/defaults/text?scope=service", headers=bearer()).json()["text"]["source"] == "env"
    version = client.get("/v1/defaults", headers=bearer()).json()["version"]
    again = client.delete("/v1/defaults/text", headers=bearer())
    assert again.status_code == 200 and again.json()["version"] == version
    assert again.json()["text"]["model"] == "haiku" and again.json()["text"]["updated_by"] is None


def test_delete_rejects_an_unknown_slot(client):
    """格名只有 text 與 audio：其他的是 422。"""
    response = client.delete("/v1/defaults/video", headers=bearer())

    assert response.status_code == 422 and response.json()["error_code"] == "LLM_REJECTED"


def test_broken_default_is_reported_not_replaced(client, use_settings):
    """預設的模型後來被移出白名單：``problem`` 寫明原因，值不會悄悄換成別的。"""
    client.put("/v1/defaults/text", headers=bearer(), json={"endpoint": "claude-code", "model": "haiku"})

    use_settings(LLM_CLAUDE_CODE_MODELS=("opus@low|high",))
    text = client.get("/v1/defaults", headers=bearer()).json()["text"]

    assert (text["endpoint"], text["model"]) == ("claude-code", "haiku")
    assert text["model_label"] is None
    assert "不在 LLM 端點 'claude-code' 的白名單內" in text["problem"]


def test_shared_default_the_key_may_not_use_is_reported(client):
    """共用的預設指向這把 key 不能用的端點：``problem`` 說明，這把 key 靠預設的請求會失敗。"""
    client.put("/v1/defaults/text?scope=service", headers=bearer(), json={"endpoint": "claude-code", "model": "haiku"})

    text = client.get("/v1/defaults", headers=bearer(LIMITED_KEY)).json()["text"]

    assert text["source"] == "service" and "不能使用 LLM 端點 'claude-code'" in text["problem"]


def test_unwritable_state_file_is_a_config_error(client, monkeypatch):
    """狀態檔寫不進去：回 LLM_CONFIG 並說明是哪個目錄，預設沒有改變。"""
    from app import defaults

    def refuse(*_args, **_kwargs):
        raise OSError("read-only file system")

    monkeypatch.setattr(defaults.os, "replace", refuse)

    response = client.put("/v1/defaults/text", headers=bearer(), json={"endpoint": "claude-code", "model": "haiku"})

    assert response.status_code == 502
    assert response.json()["error_code"] == "LLM_CONFIG"
    assert "LLMSVC_STATE_DIR" in response.json()["message"]
    assert client.get("/v1/defaults", headers=bearer()).json()["text"] is None


def test_unexpected_error_is_answered_in_the_error_format(use_settings, monkeypatch):
    """沒有人預期的錯誤：500，仍然是契約的錯誤格式，訊息不含內部細節。"""
    from fastapi.testclient import TestClient

    from app import catalog
    from app.main import create_app
    from tests.conftest import TEST_API_KEYS

    use_settings(LLMSVC_API_KEYS=TEST_API_KEYS)

    def explode(_app_key):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(catalog, "load_endpoints", explode)
    monkeypatch.setattr("app.api.router.list_for", explode)
    with TestClient(create_app(), raise_server_exceptions=False) as test_client:
        response = test_client.get("/v1/endpoints", headers={"Authorization": f"Bearer {ADMIN_KEY}"})

    assert response.status_code == 500
    assert set(response.json()) == _ERROR_FIELDS
    assert response.json()["error_code"] == "LLM_SERVICE_ERROR"
    assert "secret internal detail" not in response.text
