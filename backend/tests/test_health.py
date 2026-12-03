"""健康檢查端點的測試：回報映像的 git commit，供 CI 確認部署完成；另外回報 LLM 服務的 git commit。

Tests for ``/api/health``: it reports the image's git commit so CI's deploy
job can confirm the new version is live, and the commit the LLM service reports.
"""

import asyncio
from unittest import mock

import httpx
from fastapi.testclient import TestClient

from app.api import health
from app.main import app
from tests.fake_llm_service import FakeLLMService

client = TestClient(app)


def test_health_reports_git_sha_from_env(monkeypatch):
    monkeypatch.setenv("APP_GIT_SHA", "0123abcd")
    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "git_sha": "0123abcd",
        "llm_service": "not_configured",
        "llm_service_error": "LLM_SERVICE_URL 沒有設定",
    }


def test_health_git_sha_unknown_when_unset_or_empty(monkeypatch):
    """未傳 build arg 時 ENV 可能不存在或為空字串，兩者都回 unknown。"""
    monkeypatch.delenv("APP_GIT_SHA", raising=False)
    unset = client.get("/api/health").json()
    monkeypatch.setenv("APP_GIT_SHA", "")
    empty = client.get("/api/health").json()

    assert unset["git_sha"] == empty["git_sha"] == "unknown"


def test_health_needs_no_api_key(monkeypatch):
    """CI 輪詢不帶 X-API-Key：設了 API_SECRET_KEY 時健康檢查仍要可讀。"""
    from app.core.config import settings

    monkeypatch.setattr(settings, "API_SECRET_KEY", "s3cret")
    assert client.get("/api/health").status_code == 200


def test_health_reports_the_llm_service_commit_and_asks_once_per_window():
    """LLM 服務有回應：回報它的 git commit；短時間內再問不會再發請求。"""
    with FakeLLMService().installed() as service:
        service.git_sha = "feedbeef"
        first = client.get("/api/health").json()
        second = client.get("/api/health").json()

    assert first["llm_service"] == second["llm_service"] == "feedbeef" and first["llm_service_error"] is None
    assert service.paths() == ["/health"]


def test_health_stays_ok_when_the_llm_service_is_down(caplog):
    """LLM 服務連不上：後端自己仍然是 ok，llm_service 回報 unreachable 並附上原因；失敗的結果留著不重問，只記一次 log。"""
    import logging

    with FakeLLMService().installed() as service, caplog.at_level(logging.WARNING, logger=health.__name__):
        service.queue("/health", *[httpx.ConnectError("refused")] * 3)
        with mock.patch("asyncio.sleep", new=mock.AsyncMock()):
            with_service_down = client.get("/api/health")
        again = client.get("/api/health").json()

    assert with_service_down.status_code == 200
    assert "連不上" in with_service_down.json()["llm_service_error"]
    assert caplog.text.count("健康檢查問不到 LLM 服務") == 1
    assert with_service_down.json()["status"] == "ok"
    assert with_service_down.json()["llm_service"] == again["llm_service"] == "unreachable"
    assert service.paths() == ["/health"] * 3


def test_health_does_not_wait_for_a_slow_llm_service(monkeypatch):
    """LLM 服務遲遲不回答：等超過上限就回報 unreachable，不讓健康檢查卡住。"""

    async def never_answers() -> dict:
        await asyncio.sleep(60)
        return {}

    monkeypatch.setattr(health, "_LLM_SERVICE_WAIT_SECONDS", 0.05)
    with FakeLLMService().installed():
        monkeypatch.setattr(health.service_api, "fetch_health", never_answers)
        body = client.get("/api/health").json()

    assert body["status"] == "ok" and body["llm_service"] == "unreachable"
    assert "沒有回答" in body["llm_service_error"]


def test_a_wrong_service_address_is_not_reported_as_missing(monkeypatch):
    """網址設了但寫錯（少了 http://）：不是「沒設定」，而是後端的設定有誤，原因寫在回應裡。"""
    from app.core.config import settings

    monkeypatch.setattr(settings, "LLM_SERVICE_URL", "llm-service:8100")
    monkeypatch.setattr(settings, "LLM_SERVICE_API_KEY", "k")

    body = client.get("/api/health").json()

    assert body["llm_service"] == "misconfigured" and body["llm_service_error"]
