"""The entry point of the LLM service.

LLM 服務的進入點。

Builds the FastAPI application, turns every error into the contract's error body, and logs a summary of the
configured endpoints and API keys at startup. Start it with a single worker: the concurrency limits and the
default-model store live in this process's memory.

建立 FastAPI 應用、把所有錯誤轉成契約的錯誤 body，並在啟動時記下端點與 API key 的摘要。只能用一個 worker 啟動：
併發限制與預設模型的儲存區都在這個行程的記憶體裡。

.. code-block:: bash

    uvicorn app.main:app --host 0.0.0.0 --port 8100
"""

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import defaults
from app.api.router import REQUEST_ID_HEADER, router
from app.auth import load_app_keys
from app.config import CONTRACT_VERSION, SERVICE_NAME, SERVICE_VERSION, settings
from app.endpoints import log_endpoint_summary
from app.errors import FailureKind, LLMServiceError, ServiceBaseError
from app.errors.api import ApiError
from app.runtime import RuntimeState
from app.schemas import ErrorResponse

logger = logging.getLogger(__name__)

_LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def setup_logging() -> None:
    """Send logs to the terminal and, when ``LOG_FILE_PATH`` is set, to a rotating file.

    把 log 輸出到終端機；有設定 ``LOG_FILE_PATH`` 時另外寫進輪替的檔案。

    An unknown ``LOG_LEVEL`` falls back to ``INFO``. A log file that cannot be opened is reported and skipped;
    the service still starts.

    ``LOG_LEVEL`` 不認得時退回 ``INFO``。開不了 log 檔時記一則警告並略過，服務照常啟動。
    """
    level = logging.getLevelName(str(settings.LOG_LEVEL).strip().upper())
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    problem: str | None = None
    path = (settings.LOG_FILE_PATH or "").strip()
    if path:
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            handlers.append(RotatingFileHandler(path, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"))
        except OSError as error:
            problem = f"開不了 log 檔 {path}（{type(error).__name__}: {error}），只輸出到終端機。"
    logging.basicConfig(
        level=level if isinstance(level, int) else logging.INFO, format=_LOG_FORMAT, handlers=handlers, force=True
    )
    if problem:
        logger.warning(problem)


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncGenerator[None, None]:
    """Log what the service was configured with when it starts.

    服務啟動時記下它載入了哪些設定。

    Configuration errors (a wrong endpoint, a wrong API key entry) are logged here and never stop the service
    from starting.

    設定錯誤（寫錯的端點、寫錯的 API key 項目）在這裡記錄，不會讓服務起不來。

    Yields:
        nothing; the service runs while suspended here
        沒有值；服務在這裡暫停的期間運作
    """
    setup_logging()
    logger.info("%s %s（契約 %s）啟動", SERVICE_NAME, SERVICE_VERSION, CONTRACT_VERSION)
    log_endpoint_summary()
    keys = load_app_keys()
    if keys:
        logger.info(
            "API key：%s",
            "、".join(
                f"{key.name}[{'所有端點' if key.endpoints is None else f'{len(key.endpoints)} 個端點'}"
                f"{'，管理權限' if key.admin else ''}]"
                for key in keys.values()
            ),
        )
    else:
        logger.warning("沒有設定任何 API key（LLMSVC_API_KEYS__<應用>__KEY），所有需要認證的請求都會被拒絕。")
    store = defaults.get_store()
    logger.info("預設模型的狀態檔：%s（版本 %d）", store.path, store.version)
    runtime = RuntimeState()
    application.state.runtime = runtime
    yield
    runtime.closing = True
    await runtime.jobs.close()
    logger.info("%s 關閉", SERVICE_NAME)


def _where(request: Request) -> str:
    """Describe a request for the log: its ID when it has one, its method and its path.

    替 log 描述一個請求：有 ID 時帶上 ID，以及方法與路徑。
    """
    request_id = getattr(request.state, "request_id", None)
    return f"{f'request_id={request_id} ' if request_id else ''}{request.method} {request.url.path}"


def _error_json(request: Request, status_code: int, error: ServiceBaseError) -> JSONResponse:
    """Build the JSON response for an error, with the request ID header when the request has one.

    替一個錯誤建立 JSON 回應；請求有 ID 時帶上請求 ID 的標頭。
    """
    body = ErrorResponse.from_error(error)
    request_id = getattr(request.state, "request_id", None)
    headers = {REQUEST_ID_HEADER: request_id} if request_id else None
    return JSONResponse(status_code=status_code, content=body.model_dump(mode="json"), headers=headers)


def create_app() -> FastAPI:
    """Build the FastAPI application with its routes and error handlers.

    建立 FastAPI 應用，連同路由與錯誤處理。

    Returns:
        the application
        應用
    """
    application = FastAPI(
        title="LLM Service",
        version=SERVICE_VERSION,
        description=(
            "把「一個已經選好的端點＋模型＋effort，要它生成」這件事做成 HTTP 服務。"
            "契約說明見 docs/design/api_reference.md。"
        ),
        lifespan=lifespan,
    )
    application.include_router(router)

    @application.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        """Answer a request the API layer turned down, with the status code it chose.

        回應被 API 層擋下的請求，用它選的狀態碼。
        """
        logger.warning(
            "請求被拒絕 %s（%d %s）：%s", _where(request), exc.status_code, exc.error.error_code, exc.error.message
        )
        return _error_json(request, exc.status_code, exc.error)

    @application.exception_handler(ServiceBaseError)
    async def _service_error(request: Request, exc: ServiceBaseError) -> JSONResponse:
        """Answer a failed generation or a configuration problem with the error's own status code.

        回應生成失敗或設定問題，用錯誤本身的狀態碼。
        """
        logger.warning("請求失敗 %s（%s）：%s", _where(request), exc.error_code, exc.message)
        return _error_json(request, exc.status_code, exc)

    @application.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        """Answer a malformed request with 422 and ``LLM_REJECTED``.

        以 422 與 ``LLM_REJECTED`` 回應格式不對的請求。
        """
        problems = "；".join(
            f"{'.'.join(str(part) for part in error.get('loc', ()) if part != 'body') or '請求'}：{error.get('msg')}"
            for error in exc.errors()
        )
        message = f"LLM 服務：請求的格式不對（{problems}）。"
        return _error_json(request, 422, LLMServiceError.of(FailureKind.REJECTED, message))

    @application.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        """Answer framework-level errors (an unknown path, a wrong method) in the contract's format.

        以契約的格式回應框架層的錯誤（路徑不存在、方法不對）。
        """
        message = f"LLM 服務：{exc.status_code} {exc.detail}。"
        return _error_json(request, exc.status_code, LLMServiceError.of(FailureKind.REJECTED, message))

    @application.exception_handler(Exception)
    async def _unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        """Answer an error nobody expected with 500, keeping the traceback in the log only.

        以 500 回應沒有人預期的錯誤；traceback 只留在 log。
        """
        logger.exception("未預期的錯誤 %s", _where(request))
        message = f"LLM 服務內部錯誤（{type(exc).__name__}），詳見服務的 log。"
        return _error_json(request, 500, LLMServiceError(message))

    return application


app = create_app()
