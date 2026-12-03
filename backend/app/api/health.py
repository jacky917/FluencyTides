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

#: What ``llm_service`` reports when the LLM service could not be reached or did not answer in time.
#: 連不上 LLM 服務、或它沒有及時回答時，``llm_service`` 回報的值。
LLM_SERVICE_UNREACHABLE = "unreachable"

#: What ``llm_service`` reports when the service answered but the backend's settings for it are wrong (for
#: example ``LLM_SERVICE_URL`` without ``http://``, or an API key the service refuses).
#: 服務有回應、但後端對它的設定有誤時（例如 ``LLM_SERVICE_URL`` 少了 ``http://``，或服務不收這把 API key），
#: ``llm_service`` 回報的值。
LLM_SERVICE_MISCONFIGURED = "misconfigured"

#: What ``llm_service`` reports when ``LLM_SERVICE_URL`` is not set.
#: ``LLM_SERVICE_URL`` 沒有設定時，``llm_service`` 回報的值。
LLM_SERVICE_NOT_CONFIGURED = "not_configured"

# 健康檢查會被 CI 與部署腳本頻繁輪詢：問 LLM 服務最多等這麼久，問到的結果（含失敗）留這麼久
# This endpoint is polled often by CI and the deploy script: bound how long the LLM service is asked, and keep the
# answer (failures too).
_LLM_SERVICE_WAIT_SECONDS = 2.0
_LLM_SERVICE_CACHE_SECONDS = 10.0

_llm_service_answer: tuple[str, str | None] | None = None
_llm_service_asked_at: float | None = None
_last_logged_error: str | None = None


def reset_llm_service_cache() -> None:
    """Forget the cached answer of the LLM service (for tests).

    忘掉快取的 LLM 服務回答（測試用）。
    """
    global _llm_service_answer, _llm_service_asked_at, _last_logged_error
    _llm_service_answer = None
    _llm_service_asked_at = None
    _last_logged_error = None


async def llm_service_state() -> tuple[str, str | None]:
    """Return the git commit the running LLM service reports and, when it could not be asked, why.

    回傳執行中的 LLM 服務回報的 git commit；問不到時另外回傳原因。

    The answer is cached for a short time, failures included, and one question waits at most two seconds: this
    endpoint is polled by CI and by the deploy script, and a stopped LLM service must not make the backend look
    unhealthy. A failure is logged as a WARNING when its reason differs from the previous one's.

    回答會快取一小段時間（失敗也一樣），而且一次最多等兩秒：這個端點會被 CI 與部署腳本輪詢，LLM 服務停擺不該讓
    後端看起來不健康。失敗的原因和上一次不同時記一則 WARNING。

    Returns:
        ``(state, error)``: ``state`` is the service's ``git_sha``, :data:`LLM_SERVICE_NOT_CONFIGURED` when
        ``LLM_SERVICE_URL`` is empty, :data:`LLM_SERVICE_MISCONFIGURED` when the backend's settings for the service
        are wrong, or :data:`LLM_SERVICE_UNREACHABLE` otherwise; ``error`` is why it could not be asked, ``None``
        when it answered
        ``(狀態, 原因)``：狀態是服務的 ``git_sha``；``LLM_SERVICE_URL`` 是空的時為 ``LLM_SERVICE_NOT_CONFIGURED``；
        後端對服務的設定有誤時為 ``LLM_SERVICE_MISCONFIGURED``；其他情況為 ``LLM_SERVICE_UNREACHABLE``。原因是問不到
        的理由；服務有回答時為 ``None``
    """
    global _llm_service_answer, _llm_service_asked_at, _last_logged_error
    now = time.monotonic()
    if (
        _llm_service_answer is not None
        and _llm_service_asked_at is not None
        and now - _llm_service_asked_at < _LLM_SERVICE_CACHE_SECONDS
    ):
        return _llm_service_answer
    error: str | None = None
    if not service_api.service_url():
        state = LLM_SERVICE_NOT_CONFIGURED
        error = "LLM_SERVICE_URL 沒有設定"
    else:
        try:
            body = await asyncio.wait_for(service_api.fetch_health(), timeout=_LLM_SERVICE_WAIT_SECONDS)
            state = str(body.get("git_sha") or _UNKNOWN_SHA)
        except TimeoutError:
            state = LLM_SERVICE_UNREACHABLE
            error = f"LLM 服務 {_LLM_SERVICE_WAIT_SECONDS:g} 秒內沒有回答健康檢查"
        except LLMServiceError as failure:
            state = LLM_SERVICE_MISCONFIGURED if failure.kind is FailureKind.CONFIG else LLM_SERVICE_UNREACHABLE
            error = failure.message
        if error is not None and error != _last_logged_error:
            logger.warning("健康檢查問不到 LLM 服務（%s）：%s", state, error)
        _last_logged_error = error
    _llm_service_answer = (state, error)
    _llm_service_asked_at = time.monotonic()
    return _llm_service_answer


@router.get("/health", summary="Health Check")
async def health_check() -> dict[str, str | None]:
    """Check that the API is running and report the git commits of this image and of the LLM service.

    檢查 API 是否正常運作，並回報這個映像與 LLM 服務對應的 git commit。

    ``status`` is about the backend only: it stays ``ok`` while the LLM service is down; ``llm_service`` then
    says ``unreachable`` (or ``misconfigured``) and ``llm_service_error`` says why.

    ``status`` 只說後端自己：LLM 服務停擺時仍然是 ``ok``；這時 ``llm_service`` 是 ``unreachable``（或
    ``misconfigured``），``llm_service_error`` 說明原因。

    Returns:
        the status dict ``{"status": "ok", "git_sha": "<commit sha or unknown>", "llm_service": "<the LLM
        service's commit sha, unknown, unreachable, misconfigured or not_configured>", "llm_service_error":
        "<why the LLM service could not be asked, or null>"}``
        狀態字典 ``{"status": "ok", "git_sha": "<commit sha 或 unknown>", "llm_service": "<LLM 服務的 commit
        sha、unknown、unreachable、misconfigured 或 not_configured>", "llm_service_error": "<問不到 LLM 服務的
        原因，或 null>"}``
    """
    state, error = await llm_service_state()
    return {
        "status": "ok",
        "git_sha": os.getenv("APP_GIT_SHA") or _UNKNOWN_SHA,
        "llm_service": state,
        "llm_service_error": error,
    }
