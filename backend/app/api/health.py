"""Health check API router module.

健康檢查 API 路由模組。
"""

import asyncio
import logging
import os
import time

from fastapi import APIRouter

from app.core.exceptions import FailureKind, LLMServiceError
from app.infrastructure.llm import service_api

logger = logging.getLogger(__name__)

router = APIRouter()

# 映像建置時由 Dockerfile 的 ARG GIT_SHA 寫入；本機開發或未傳入時為 "unknown"。
# CI 的 deploy job 輪詢此值，等它變成本次 commit 才算部署完成。
# Baked in at image build time via the Dockerfile's GIT_SHA build arg;
# "unknown" for local runs. CI's deploy job polls it to confirm the new
# image is actually live.
_UNKNOWN_SHA = "unknown"

#: What ``llm_service`` reports when the LLM service did not answer in time, or answered with an error.
#: LLM 服務沒有及時回答、或回了錯誤時，``llm_service`` 回報的值。
LLM_SERVICE_UNREACHABLE = "unreachable"

#: What ``llm_service`` reports when ``LLM_SERVICE_URL`` is not set.
#: ``LLM_SERVICE_URL`` 沒有設定時，``llm_service`` 回報的值。
LLM_SERVICE_NOT_CONFIGURED = "not_configured"

# 健康檢查會被容器的 HEALTHCHECK 與部署腳本頻繁輪詢：問 LLM 服務最多等這麼久，問到的結果（含失敗）留這麼久
# This endpoint is polled often: bound how long the LLM service is asked, and keep the answer (failures too).
_LLM_SERVICE_WAIT_SECONDS = 2.0
_LLM_SERVICE_CACHE_SECONDS = 10.0

_llm_service_sha: str | None = None
_llm_service_asked_at: float | None = None


def reset_llm_service_cache() -> None:
    """Forget the cached answer of the LLM service (for tests).

    忘掉快取的 LLM 服務回答（測試用）。
    """
    global _llm_service_sha, _llm_service_asked_at
    _llm_service_sha = None
    _llm_service_asked_at = None


async def llm_service_sha() -> str:
    """Return the git commit the running LLM service reports, asking it at most once every few seconds.

    回傳執行中的 LLM 服務回報的 git commit；每隔幾秒最多問一次。

    The answer is cached for a short time, failures included, and one question waits at most two seconds: this
    endpoint is polled by the container health check and by the deploy script, and a stopped LLM service must not
    make the backend look unhealthy.

    回答會快取一小段時間（失敗也一樣），而且一次最多等兩秒：這個端點會被容器的健康檢查與部署腳本輪詢，LLM 服務
    停擺不該讓後端看起來不健康。

    Returns:
        the service's ``git_sha``; :data:`LLM_SERVICE_NOT_CONFIGURED` when ``LLM_SERVICE_URL`` is empty;
        :data:`LLM_SERVICE_UNREACHABLE` when the service did not answer in time or answered with an error
        服務的 ``git_sha``；``LLM_SERVICE_URL`` 是空的時為 ``LLM_SERVICE_NOT_CONFIGURED``；服務沒有及時回答或
        回了錯誤時為 ``LLM_SERVICE_UNREACHABLE``
    """
    global _llm_service_sha, _llm_service_asked_at
    now = time.monotonic()
    if (
        _llm_service_sha is not None
        and _llm_service_asked_at is not None
        and now - _llm_service_asked_at < _LLM_SERVICE_CACHE_SECONDS
    ):
        return _llm_service_sha
    if not service_api.service_url():
        answer = LLM_SERVICE_NOT_CONFIGURED
    else:
        try:
            body = await asyncio.wait_for(service_api.fetch_health(), timeout=_LLM_SERVICE_WAIT_SECONDS)
            answer = str(body.get("git_sha") or _UNKNOWN_SHA)
        except TimeoutError:
            answer = LLM_SERVICE_UNREACHABLE
        except LLMServiceError as error:
            answer = LLM_SERVICE_NOT_CONFIGURED if error.kind is FailureKind.CONFIG else LLM_SERVICE_UNREACHABLE
            logger.debug("健康檢查問不到 LLM 服務：%s", error.message)
    _llm_service_sha = answer
    _llm_service_asked_at = time.monotonic()
    return answer


@router.get("/health", summary="Health Check")
async def health_check() -> dict[str, str]:
    """Check that the API is running and report the git commits of this image and of the LLM service.

    檢查 API 是否正常運作，並回報這個映像與 LLM 服務對應的 git commit。

    ``status`` is about the backend only: it stays ``ok`` while the LLM service is down, and ``llm_service`` then
    says ``unreachable``.

    ``status`` 只說後端自己：LLM 服務停擺時仍然是 ``ok``，這時 ``llm_service`` 是 ``unreachable``。

    Returns:
        the status dict ``{"status": "ok", "git_sha": "<commit sha or unknown>", "llm_service": "<the LLM
        service's commit sha, unknown, unreachable or not_configured>"}``
        狀態字典 ``{"status": "ok", "git_sha": "<commit sha 或 unknown>", "llm_service": "<LLM 服務的 commit
        sha、unknown、unreachable 或 not_configured>"}``
    """
    return {
        "status": "ok",
        "git_sha": os.getenv("APP_GIT_SHA") or _UNKNOWN_SHA,
        "llm_service": await llm_service_sha(),
    }
