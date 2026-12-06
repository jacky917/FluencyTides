"""生成與試建檢查的 API 測試。

Tests for ``POST /v1/structured`` and ``POST /v1/check``. No model provider
is called: the client the factory would build is replaced by a fake that
records what it was given, except for one test that drives the real
OpenAI-compatible client against ``httpx.MockTransport``.
"""

import json
from unittest import mock

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic import SecretStr

from app import generation
from app.config import LLMEndpointSettings
from app.errors import FailureKind, LLMQuotaError, LLMRefusalError, LLMRetryExhaustedError, LLMServiceError
from app.providers.base import OMIT_EFFORT
from app.providers.context import current_request
from app.providers.result import LLMGenerateResult
from tests.conftest import LIMITED_KEY, bearer

_ERROR_FIELDS = {"error_code", "message", "kind", "retryable", "details"}
_SCHEMA = {"type": "object", "properties": {"word": {"type": "string"}}, "required": ["word"]}


class FakeClient:
    """記下收到什麼、回固定結果（或拋指定錯誤）的假客戶端。A fake client that records its calls."""

    def __init__(self, label: str, *, error: Exception | None = None) -> None:
        self.model_label = label
        self.error = error
        self.calls: list[tuple[str, str, dict]] = []
        self.cache_flags: list[bool] = []
        self.seen_request = None

    async def generate_structured_data(self, system_prompt, user_prompt, response_schema, *, cache_system_prompt=False):
        self.calls.append((system_prompt, user_prompt, response_schema))
        self.cache_flags.append(cache_system_prompt)
        self.seen_request = current_request()
        if self.error is not None:
            raise self.error
        return LLMGenerateResult(
            raw_content='{"word": "ok"}', parsed_data={"word": "ok"}, model_name=self.model_label, attempt_count=2
        )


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
        },
        LLM_CLAUDE_CODE_MODELS=("opus@low|high", "haiku"),
        LLM_CLAUDE_CODE_EFFORT="high",
    )


@pytest.fixture
def built(monkeypatch):
    """把工廠換成假的：記下每次建客戶端的參數，回傳假客戶端。Replace the factory with a recording fake."""
    record: dict = {"args": [], "error": None, "clients": []}

    def create(*, endpoint, model, effort=None):
        record["args"].append({"endpoint": endpoint, "model": model, "effort": effort})
        selection_effort = None if effort in (None, OMIT_EFFORT) else effort
        prefix = "" if endpoint in ("google", "openai") else f"({endpoint})"
        label = f"{prefix}{model}" + (f"@{selection_effort}" if selection_effort else "")
        client = FakeClient(label, error=record["error"])
        record["clients"].append(client)
        return client

    monkeypatch.setattr(generation, "create_llm_client", create)
    return record


def _body(**fields) -> dict:
    return {"system_prompt": "SYS", "user_prompt": "USER", "response_schema": _SCHEMA, **fields}


# ----------------------------------------------------------------------
# 指定模型的請求（A request that names its model）
# ----------------------------------------------------------------------


def test_structured_returns_the_result_and_what_was_used(client, built):
    """指定端點、模型與 effort：回傳解析結果，以及實際用的端點、模型、effort 與標籤。"""
    response = client.post(
        "/v1/structured",
        headers=bearer(),
        json=_body(endpoint="Claude-Code", model="opus", effort="LOW", request_id="req-1", metadata={"route_key": "x"}),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["duration_ms"] >= 0
    del body["duration_ms"]
    assert body == {
        "request_id": "req-1",
        "parsed_data": {"word": "ok"},
        "raw_content": '{"word": "ok"}',
        "model_label": "(claude-code)opus@low",
        "endpoint": "claude-code",
        "model": "opus",
        "effort": "low",
        "resolved_from": "request",
        "attempt_count": 2,
    }
    assert response.headers["X-Request-ID"] == "req-1"
    assert built["args"] == [{"endpoint": "claude-code", "model": "opus", "effort": "low"}]
    assert built["clients"][0].calls == [("SYS", "USER", _SCHEMA)]


@pytest.mark.parametrize(
    ("choice", "expected_effort_arg", "expected_effort", "label"),
    [
        ({"endpoint": "claude-code", "model": "opus"}, "high", "high", "(claude-code)opus@high"),
        ({"endpoint": "claude-code", "model": "haiku"}, OMIT_EFFORT, None, "(claude-code)haiku"),
        ({"endpoint": "claude-code", "model": "haiku", "omit_effort": True}, OMIT_EFFORT, None, "(claude-code)haiku"),
        ({"endpoint": "relay", "model": "gemini-3.5-flash"}, None, None, "(relay)gemini-3.5-flash"),
    ],
    ids=["default-effort", "model-without-effort", "explicit-omit", "type-without-effort"],
)
def test_effort_decided_by_the_service(client, built, choice, expected_effort_arg, expected_effort, label):
    """沒給 effort：寫了 effort 的模型用端點的預設；沒寫的不傳（CLI 類以 OMIT_EFFORT 表達）。"""
    response = client.post("/v1/structured", headers=bearer(), json=_body(**choice))

    assert response.status_code == 200
    assert built["args"][0]["effort"] == expected_effort_arg
    assert (response.json()["effort"], response.json()["model_label"]) == (expected_effort, label)


@pytest.mark.parametrize(("fields", "expected"), [({}, False), ({"cache_system_prompt": True}, True)],
                         ids=["default-off", "asked"])
def test_cache_flag_reaches_the_client(client, built, fields, expected):
    """要不要快取系統提示由呼叫端決定，預設不快取，原樣交給客戶端。"""
    response = client.post(
        "/v1/structured", headers=bearer(), json=_body(endpoint="relay", model="gemini-3.5-flash", **fields)
    )

    assert response.status_code == 200, response.text
    assert built["clients"][0].cache_flags == [expected]


def test_request_id_is_generated_when_absent(client, built):
    """沒給 request_id：服務自己產生一個，回應的 body 與標頭一致。"""
    response = client.post("/v1/structured", headers=bearer(), json=_body(endpoint="relay", model="gemini-3.5-flash"))

    request_id = response.json()["request_id"]
    assert len(request_id) == 36 and response.headers["X-Request-ID"] == request_id


@pytest.mark.parametrize(
    "fields",
    [
        {"endpoint": "relay", "model": "gemini-3.5-flash", "effort": ""},
        {"endpoint": "claude-code", "model": "haiku", "effort": "  "},
        {"endpoint": "relay", "model": "gemini-3.5-flash", "request_id": "a/b"},
        {"endpoint": "relay", "model": "gemini-3.5-flash", "request_id": "請求"},
        {"endpoint": "relay", "model": "gemini-3.5-flash", "request_id": ""},
    ],
    ids=["empty-effort", "blank-effort", "slash-in-id", "non-ascii-id", "empty-id"],
)
def test_malformed_effort_or_request_id_is_rejected_up_front(client, built, fields):
    """空的 effort 不能當成「不傳」（那是 omit_effort）；請求 ID 會進網址與標頭，只收安全的字元。"""
    response = client.post("/v1/structured", headers=bearer(), json=_body(**fields))

    assert response.status_code == 422 and response.json()["error_code"] == "LLM_REJECTED"
    assert built["clients"] == []


def test_effort_is_normalised_before_it_is_checked(client, built):
    """effort 前後的空白與大小寫不影響結果。"""
    response = client.post(
        "/v1/structured", headers=bearer(), json=_body(endpoint="claude-code", model="opus", effort=" High ")
    )

    assert response.status_code == 200 and response.json()["effort"] == "high"


def test_client_sees_the_request_context(client, built):
    """客戶端讀得到請求的脈絡（給審計用）：請求 ID、應用、metadata、要不要審計。"""
    client.post(
        "/v1/structured",
        headers=bearer(),
        json=_body(endpoint="relay", model="gemini-3.5-flash", request_id="r-9", metadata={"route_key": "jp"}),
    )
    client.post("/v1/structured", headers=bearer(LIMITED_KEY), json=_body(endpoint="relay", model="gemini-3.5-flash"))

    first, second = (fake.seen_request for fake in built["clients"])
    assert (first.request_id, first.app, dict(first.metadata), first.audit) == ("r-9", "fluencytides", {"route_key": "jp"}, True)
    assert (second.app, second.audit) == ("otherapp", False)
    assert current_request() is None


@pytest.mark.parametrize(
    ("fields", "fragment"),
    [
        ({"endpoint": "relay"}, "endpoint 與 model 要一起給"),
        ({"model": "gemini-3.5-flash"}, "endpoint 與 model 要一起給"),
        ({"effort": "high"}, "沒有指定 model 時不能給 effort"),
        ({"omit_effort": True}, "沒有指定 model 時不能給 effort"),
        ({"endpoint": "claude-code", "model": "opus", "effort": "low", "omit_effort": True}, "不能同時給"),
        ({"endpoint": "relay", "model": "gemini-3.5-flash", "temperature": 0.2}, "temperature"),
        ({"endpoint": "relay", "model": "gemini-3.5-flash", "metadata": {"a": 1}}, "metadata"),
    ],
)
def test_malformed_request_is_rejected_before_anything_is_built(client, built, fields, fragment):
    """請求的格式不對：422、LLM_REJECTED，客戶端沒有被建立。"""
    response = client.post("/v1/structured", headers=bearer(), json=_body(**fields))

    assert response.status_code == 422
    assert response.json()["error_code"] == "LLM_REJECTED" and fragment in response.json()["message"]
    assert built["args"] == []


@pytest.mark.parametrize("missing", ["system_prompt", "user_prompt", "response_schema"])
def test_prompts_and_schema_are_required(client, built, missing):
    body = _body(endpoint="relay", model="gemini-3.5-flash")
    del body[missing]

    response = client.post("/v1/structured", headers=bearer(), json=body)

    assert response.status_code == 422 and missing in response.json()["message"]


def test_combination_outside_the_allowlist_is_a_config_error(client, built):
    """不在白名單內的組合：502、LLM_CONFIG，客戶端沒有被建立。"""
    response = client.post("/v1/structured", headers=bearer(), json=_body(endpoint="claude-code", model="sonnet"))

    assert response.status_code == 502
    assert response.json()["error_code"] == "LLM_CONFIG" and "白名單" in response.json()["message"]
    assert response.headers["X-Request-ID"]
    assert built["args"] == []


def test_endpoint_the_key_may_not_use_is_forbidden(client, built):
    """這把 key 不能用的端點：403。"""
    response = client.post(
        "/v1/structured", headers=bearer(LIMITED_KEY), json=_body(endpoint="claude-code", model="haiku")
    )

    assert response.status_code == 403 and response.json()["error_code"] == "LLM_CONFIG"
    assert built["args"] == []


# ----------------------------------------------------------------------
# 預設模型（The default model）
# ----------------------------------------------------------------------


def test_request_without_a_model_uses_the_apps_default(client, built):
    """沒指定模型：用這把 key 自己設的預設，effort 也跟著預設走；回應說明是誰決定的。"""
    client.put("/v1/defaults/text", headers=bearer(), json={"endpoint": "claude-code", "model": "opus", "effort": "low"})

    response = client.post("/v1/structured", headers=bearer(), json=_body())

    body = response.json()
    assert response.status_code == 200
    assert (body["endpoint"], body["model"], body["effort"]) == ("claude-code", "opus", "low")
    assert (body["model_label"], body["resolved_from"]) == ("(claude-code)opus@low", "app_default")


def test_service_default_and_env_default_are_both_service_default(client, built, use_settings):
    """共用的預設與 .env 的初始值：``resolved_from`` 都是 service_default。"""
    use_settings(LLMSVC_DEFAULT={"text": {"endpoint": "relay", "model": "gemini-3.5-flash"}})
    from_env = client.post("/v1/structured", headers=bearer(LIMITED_KEY), json=_body()).json()
    assert (from_env["model"], from_env["resolved_from"]) == ("gemini-3.5-flash", "service_default")

    client.put("/v1/defaults/text?scope=service", headers=bearer(), json={"endpoint": "claude-code", "model": "haiku"})
    shared = client.post("/v1/structured", headers=bearer(), json=_body()).json()
    assert (shared["model"], shared["resolved_from"]) == ("haiku", "service_default")


def test_no_model_and_no_default_is_a_config_error(client, built):
    """沒指定模型、也沒有任何預設：LLM_CONFIG，訊息說明兩種解法。"""
    response = client.post("/v1/structured", headers=bearer(), json=_body())

    assert response.status_code == 502
    message = response.json()["message"]
    assert response.json()["error_code"] == "LLM_CONFIG"
    assert "沒有設定文字的預設模型" in message and "PUT /v1/defaults/text" in message


def test_broken_default_is_reported_not_replaced(client, built, use_settings):
    """預設的模型被移出白名單：LLM_CONFIG 並說明原因，不會悄悄換成別的模型。"""
    client.put("/v1/defaults/text", headers=bearer(), json={"endpoint": "claude-code", "model": "haiku"})
    use_settings(LLM_CLAUDE_CODE_MODELS=("opus@low|high",))

    response = client.post("/v1/structured", headers=bearer(), json=_body())

    assert response.status_code == 502 and response.json()["error_code"] == "LLM_CONFIG"
    assert "預設模型（claude-code／haiku，來源 app）現在用不了" in response.json()["message"]
    assert built["args"] == []


def test_shared_default_the_key_may_not_use_is_a_config_error(client, built):
    """共用的預設指向這把 key 不能用的端點：不是 403（請求沒有指定端點），而是 LLM_CONFIG。"""
    client.put("/v1/defaults/text?scope=service", headers=bearer(), json={"endpoint": "claude-code", "model": "haiku"})

    response = client.post("/v1/structured", headers=bearer(LIMITED_KEY), json=_body())

    assert response.status_code == 502 and response.json()["error_code"] == "LLM_CONFIG"
    assert "不能使用 LLM 端點 'claude-code'" in response.json()["message"]


# ----------------------------------------------------------------------
# 失敗（Failures）
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "code", "kind", "retryable"),
    [
        (LLMQuotaError("LLM API 回報額度 (Quota)"), "LLM_QUOTA", "quota", False),
        (LLMServiceError.of(FailureKind.RATE_LIMITED, "太頻繁 (Quota)"), "LLM_RATE_LIMITED", "rate_limited", True),
        (LLMServiceError.of(FailureKind.UNREACHABLE, "連不上"), "LLM_UNREACHABLE", "unreachable", True),
        (LLMServiceError.of(FailureKind.TIMEOUT, "逾時"), "LLM_TIMEOUT", "timeout", True),
        (LLMRefusalError("PROHIBITED_CONTENT LLM API 在所有重試後仍回傳空內容"), "LLM_REFUSAL", None, False),
        (LLMRetryExhaustedError("LLM API 在所有重試後仍回傳空內容"), "LLM_RETRY_EXHAUSTED", None, True),
    ],
)
def test_generation_failure_reaches_the_caller_unchanged(client, built, error, code, kind, retryable):
    """生成失敗：502，代碼、類型、能不能再試與訊息都原樣傳回，並帶請求 ID 的標頭。"""
    built["error"] = error

    response = client.post(
        "/v1/structured", headers=bearer(), json=_body(endpoint="relay", model="gemini-3.5-flash", request_id="r-1")
    )

    assert response.status_code == 502
    body = response.json()
    assert set(body) == _ERROR_FIELDS
    assert (body["error_code"], body["kind"], body["retryable"]) == (code, kind, retryable)
    assert body["message"] == error.message
    assert response.headers["X-Request-ID"] == "r-1"


def test_client_that_cannot_be_built_is_a_config_error(client, monkeypatch):
    """客戶端建不出來（例如找不到執行檔）：LLM_CONFIG，並記在端點的狀態裡。"""

    def fail(**_kwargs):
        raise LLMServiceError.of(FailureKind.CONFIG, "找不到 claude 執行檔。")

    monkeypatch.setattr(generation, "create_llm_client", fail)

    response = client.post("/v1/structured", headers=bearer(), json=_body(endpoint="claude-code", model="haiku"))

    assert response.status_code == 502 and response.json()["message"] == "找不到 claude 執行檔。"


def test_status_shows_the_last_success_and_failure(client, built):
    """``GET /v1/status`` 記得每個端點最近一次成功與失敗。"""
    client.post("/v1/structured", headers=bearer(), json=_body(endpoint="relay", model="gemini-3.5-flash"))
    built["error"] = LLMQuotaError("額度用完 (Quota)")
    client.post("/v1/structured", headers=bearer(), json=_body(endpoint="relay", model="gemini-3.5-flash"))

    relay = next(e for e in client.get("/v1/status", headers=bearer()).json()["endpoints"] if e["id"] == "relay")

    assert relay["last_success_at"] and relay["last_failure_at"]
    assert relay["last_failure_code"] == "LLM_QUOTA"
    assert (relay["in_flight"], relay["queued"], relay["concurrency"]) == (0, 0, 8)


def test_a_failed_generation_is_logged_with_its_reason(client, built, caplog):
    """生成失敗的 log 一行就看得出是哪個請求、哪一種失敗、模型商說了什麼。"""
    import logging

    built["error"] = LLMQuotaError("額度用完 (Quota)")

    with caplog.at_level(logging.WARNING):
        client.post(
            "/v1/structured",
            headers=bearer(),
            json=_body(endpoint="relay", model="gemini-3.5-flash", request_id="r-log"),
        )

    [line] = [record.getMessage() for record in caplog.records if record.getMessage().startswith("生成失敗")]
    assert "request_id=r-log" in line and "LLM_QUOTA" in line and "kind=quota" in line and "額度用完" in line
    assert any("request_id=r-log POST /v1/structured" in record.getMessage() for record in caplog.records)


def test_no_generation_starts_while_shutting_down(client, built):
    """服務正在關機：503、LLM_UPSTREAM，不開始新的生成。"""
    client.app.state.runtime.closing = True

    response = client.post("/v1/structured", headers=bearer(), json=_body(endpoint="relay", model="gemini-3.5-flash"))

    assert response.status_code == 503 and response.json()["error_code"] == "LLM_UPSTREAM"
    assert built["clients"] == []


def test_real_client_through_the_api(client, monkeypatch):
    """整條路：API → 工廠 → 真的 OpenAI 相容客戶端 → 假的傳輸層。送出的請求帶著端點自己的金鑰與模型。"""
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={
            "id": "c1", "object": "chat.completion", "created": 0, "model": "gemini-3.5-flash",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": '```json\n{"word": "海"}\n```'}}],
        })

    def fake_sdk(**kwargs):
        return AsyncOpenAI(
            **{**kwargs, "http_client": httpx.AsyncClient(transport=httpx.MockTransport(handler))}
        )

    monkeypatch.setattr("app.providers.client.AsyncOpenAI", fake_sdk)

    response = client.post("/v1/structured", headers=bearer(), json=_body(endpoint="relay", model="gemini-3.5-flash"))

    assert response.status_code == 200
    body = response.json()
    assert body["parsed_data"] == {"word": "海"}
    assert (body["model_label"], body["attempt_count"]) == ("(relay)gemini-3.5-flash", 1)
    request = sent[0]
    assert str(request.url) == "https://relay.example/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer relay-secret-key"
    payload = json.loads(request.content)
    assert payload["model"] == "gemini-3.5-flash"
    assert payload["messages"][-1] == {"role": "user", "content": "USER"}
    assert "safety_settings" in payload


# ----------------------------------------------------------------------
# 試建檢查（The trial check）
# ----------------------------------------------------------------------


def test_check_config_builds_the_client_without_generating(client, built):
    """``probe=config``：建一次客戶端、不生成，回傳標籤與會生效的 effort。"""
    response = client.post("/v1/check", headers=bearer(), json={"endpoint": "claude-code", "model": "opus"})

    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "model_label": "(claude-code)opus@high",
        "endpoint": "claude-code",
        "model": "opus",
        "effort": "high",
        "detail": {},
    }
    assert built["clients"][0].calls == []


@pytest.mark.parametrize(
    ("body", "status", "fragment"),
    [
        ({"endpoint": "claude-code", "model": "sonnet"}, 502, "白名單"),
        ({"endpoint": "claude-code", "model": "opus", "effort": "max"}, 502, "不接受 effort"),
        ({"endpoint": "missing", "model": "m"}, 502, "不存在"),
        ({"endpoint": "relay", "model": "gemini-3.5-flash", "audio": True}, 502, "音訊白名單"),
        ({"endpoint": "relay"}, 422, "model"),
        ({"endpoint": "relay", "model": "gemini-3.5-flash", "probe": "deep"}, 422, "probe"),
    ],
)
def test_check_reports_a_combination_that_cannot_be_used(client, built, body, status, fragment):
    response = client.post("/v1/check", headers=bearer(), json=body)

    assert response.status_code == status and fragment in response.json()["message"]
    assert set(response.json()) == _ERROR_FIELDS


def test_check_audio_only_looks_at_the_audio_allowlist(client, built):
    """``audio: true``：檢查音訊白名單，不建文字客戶端。"""
    response = client.post(
        "/v1/check", headers=bearer(), json={"endpoint": "relay", "model": "gemini-audio", "audio": True}
    )

    assert response.status_code == 200 and response.json()["model_label"] == "(relay)gemini-audio"
    assert built["args"] == []


def test_check_is_forbidden_for_an_endpoint_the_key_may_not_use(client, built):
    response = client.post("/v1/check", headers=bearer(LIMITED_KEY), json={"endpoint": "claude-code", "model": "haiku"})

    assert response.status_code == 403


def test_check_reports_a_client_that_cannot_be_built(client, monkeypatch):
    """靜態檢查沒通過（客戶端建不出來）：回 LLM_CONFIG 與原因，設定因此不會在沒檢查的情況下被存進去。"""

    def fail(**_kwargs):
        raise LLMServiceError.of(FailureKind.CONFIG, "LLM_ENDPOINTS__RELAY__API_KEY 未設定，無法初始化 LLM 客戶端。")

    monkeypatch.setattr(generation, "create_llm_client", fail)

    response = client.post("/v1/check", headers=bearer(), json={"endpoint": "relay", "model": "gemini-3.5-flash"})

    assert response.status_code == 502 and "API_KEY 未設定" in response.json()["message"]


def test_check_auth_sends_one_minimal_request(client, built):
    """``probe=auth``：真的送一個最小的請求（會花額度），結果寫在 ``detail.auth_check``。"""
    response = client.post(
        "/v1/check", headers=bearer(), json={"endpoint": "relay", "model": "gemini-3.5-flash", "probe": "auth"}
    )

    assert response.status_code == 200
    assert response.json()["detail"]["auth_check"]["status"] == "ok"
    assert len(built["clients"][0].calls) == 1


def test_check_auth_failure_is_reported_in_the_answer(client, built):
    """``probe=auth`` 的請求失敗：仍回 200（靜態檢查通過了），失敗的代碼與訊息寫在 ``detail.auth_check``。"""
    built["error"] = LLMServiceError.of(FailureKind.CONFIG, "金鑰無效（401）")

    response = client.post(
        "/v1/check", headers=bearer(), json={"endpoint": "relay", "model": "gemini-3.5-flash", "probe": "auth"}
    )

    assert response.status_code == 200
    assert response.json()["detail"]["auth_check"] == {
        "status": "failed",
        "detail": "金鑰無效（401）",
        "error_code": "LLM_CONFIG",
    }


# ----------------------------------------------------------------------
# 靜態檢查的結果（Readiness）
# ----------------------------------------------------------------------


def test_endpoint_whose_client_cannot_be_built_is_not_ready(client, use_settings, tmp_path):
    """找不到 CLI 執行檔：端點清單裡 ``ready`` 為 false，``problem`` 是客戶端建構時的訊息。"""
    use_settings(LLM_CLAUDE_CODE_CLI_PATH=str(tmp_path / "nope.exe"))

    endpoints = client.get("/v1/endpoints", headers=bearer()).json()["endpoints"]
    claude = next(endpoint for endpoint in endpoints if endpoint["id"] == "claude-code")
    relay = next(endpoint for endpoint in endpoints if endpoint["id"] == "relay")

    assert claude["ready"] is False and "LLM_CLAUDE_CODE_CLI_PATH 指向的檔案不存在" in claude["problem"]
    assert relay["ready"] is True and relay["problem"] is None


def test_readiness_is_kept_for_a_while_and_follows_the_settings(client, use_settings, tmp_path):
    """靜態檢查的結果會保留一陣子（不必每次都建客戶端）；端點讀的設定一變就重算。"""
    from app import readiness

    with mock.patch.object(readiness, "create_llm_client", wraps=readiness.create_llm_client) as create:
        client.get("/v1/endpoints", headers=bearer())
        first = create.call_count
        client.get("/v1/endpoints", headers=bearer())
        assert create.call_count == first and first >= 2

        use_settings(LLM_CLAUDE_CODE_CLI_PATH=str(tmp_path / "nope.exe"))
        client.get("/v1/endpoints", headers=bearer())
        assert create.call_count == first + 1
