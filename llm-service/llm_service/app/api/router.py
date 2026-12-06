"""The HTTP endpoints of the LLM service.

LLM 服務的 HTTP 端點。

Every route except ``GET /health`` needs ``Authorization: Bearer <key>``. Errors are always answered in the
format of :class:`~app.schemas.ErrorResponse`; see ``docs/design/api_reference.md`` for the contract.

除了 ``GET /health``，每個路由都需要 ``Authorization: Bearer <key>``。錯誤一律以
:class:`~app.schemas.ErrorResponse` 的格式回應；契約見 ``docs/design/api_reference.md``。
"""

import logging
import os
from collections.abc import Awaitable, Callable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError

from app import defaults, diagnostics, generation
from app.audio.senders import AudioInput, audio_kind
from app.auth import AppKey, authenticate
from app.catalog import describe_endpoint, list_for, usable_endpoints
from app.config import CONTRACT_VERSION, SERVICE_NAME, SERVICE_VERSION, settings
from app.defaults import DefaultChoice
from app.endpoints import Endpoint
from app.errors import FailureKind, LLMServiceError, ServiceBaseError
from app.errors.api import ApiError
from app.readiness import trial_client
from app.runtime import RuntimeState
from app.schemas import (
    AcceptedResponse,
    AudioStructuredRequest,
    CheckRequest,
    CheckResponse,
    DefaultSlot,
    DefaultsResponse,
    EndpointsResponse,
    EndpointStatus,
    ErrorResponse,
    HealthResponse,
    RequestStatusResponse,
    SetAudioDefaultRequest,
    SetTextDefaultRequest,
    StatusResponse,
    StructuredRequest,
    StructuredResponse,
    TextRequest,
    TextResponse,
)
from app.selection import check_selection
from app.traits import default_effort, traits_of

logger = logging.getLogger(__name__)

router = APIRouter()

# 映像建置時由 Dockerfile 的 ARG GIT_SHA 寫入；本機執行或沒有傳入時為 "unknown"
# Baked in at image build time via the Dockerfile's GIT_SHA build arg.
_UNKNOWN_SHA = "unknown"

# 回應帶著請求 ID 的標頭名
# The response header that carries the request ID.
REQUEST_ID_HEADER = "X-Request-ID"

# 每個需要認證的路由都可能回這幾種錯誤
# The error answers every authenticated route can give.
_ERROR_RESPONSES: dict[int | str, dict[str, object]] = {
    401: {"model": ErrorResponse, "description": "沒有帶 API key，或 key 不正確"},
    403: {"model": ErrorResponse, "description": "這把 key 不能做這件事（例如不能用這個端點）"},
    422: {"model": ErrorResponse, "description": "請求的格式不對"},
    502: {"model": ErrorResponse, "description": "生成失敗，或設定有問題（看 error_code 與 kind）"},
}

ScopeQuery = Annotated[
    Literal["app", "service"],
    Query(description="app：這把 key 自己的預設（預設值）；service：整個服務共用的預設，這把 key 要有管理權限"),
]


def git_sha() -> str:
    """Return the git commit the running image was built from.

    回傳執行中的映像是從哪個 git commit 建出來的。

    Returns:
        ``APP_GIT_SHA``, or ``unknown`` when it is unset or empty (local runs)
        ``APP_GIT_SHA``；沒設或是空字串時（本機執行）為 ``unknown``
    """
    return os.getenv("APP_GIT_SHA") or _UNKNOWN_SHA


def current_app_key(authorization: Annotated[str | None, Header()] = None) -> AppKey:
    """Resolve the calling application from the ``Authorization`` header (a FastAPI dependency).

    從 ``Authorization`` 標頭認出呼叫的應用（FastAPI 的依賴）。

    Args:
        authorization: the raw header value
            標頭的原始值

    Returns:
        the application's key
        應用的 key

    Raises:
        ApiError: with status 401 if the key is absent or wrong
            若沒有帶 key 或 key 不對，狀態碼 401
    """
    return authenticate(authorization)


CurrentKey = Annotated[AppKey, Depends(current_app_key)]


def current_runtime(request: Request) -> RuntimeState:
    """Return the live state of the running service (a FastAPI dependency).

    回傳執行中的服務目前的狀態（FastAPI 的依賴）。

    Args:
        request: the request being served
            正在處理的請求

    Returns:
        the state kept on the application object; created on first use when the application was built without
        its lifespan (as some tests do)
        掛在應用物件上的狀態；應用沒有經過 lifespan 建立時（部分測試）在第一次用到時建立
    """
    runtime = getattr(request.app.state, "runtime", None)
    if runtime is None:
        runtime = RuntimeState()
        request.app.state.runtime = runtime
    return runtime


CurrentRuntime = Annotated[RuntimeState, Depends(current_runtime)]


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="健康檢查",
    description="只代表行程活著，不打任何模型商。不用認證。",
    tags=["服務"],
)
async def health() -> HealthResponse:
    """Report that the process is alive and which build it is.

    回報行程活著，以及它是哪一版。

    Returns:
        the service name, versions and git commit
        服務名、版本與 git commit
    """
    return HealthResponse(
        service=SERVICE_NAME, version=SERVICE_VERSION, contract_version=CONTRACT_VERSION, git_sha=git_sha()
    )


@router.get(
    "/v1/endpoints",
    response_model=EndpointsResponse,
    responses=_ERROR_RESPONSES,
    summary="列出端點與可選的模型",
    description=(
        "列出這把 key 可以用的端點、各自的白名單、標籤規則、預設 effort 與一次呼叫最久的時間。"
        "不含金鑰與網址。不打任何模型商。"
    ),
    tags=["端點"],
)
async def list_endpoints(app_key: CurrentKey, runtime: CurrentRuntime) -> EndpointsResponse:
    """List the endpoints the calling key may use.

    列出呼叫的 key 可以用的端點。

    Args:
        app_key: the calling application's key
            呼叫的應用的 key
        runtime: the service's live state
            服務目前的狀態

    Returns:
        the endpoints, the skipped ones, and the content hash
        端點、被跳過的端點，以及內容的雜湊
    """
    return list_for(app_key, runtime)


@router.get(
    "/v1/status",
    response_model=StatusResponse,
    responses=_ERROR_RESPONSES,
    summary="服務與各端點的狀態",
    description="給儀表板與診斷用：每個端點的靜態檢查結果、進行中的請求數、最近一次成功與失敗。不打任何模型商。",
    tags=["服務"],
)
async def status(app_key: CurrentKey, runtime: CurrentRuntime) -> StatusResponse:
    """Report the state of the service and of the endpoints the calling key may use.

    回報服務的狀態，以及呼叫的 key 可以用的各端點的狀態。

    Args:
        app_key: the calling application's key
            呼叫的應用的 key
        runtime: the service's live state
            服務目前的狀態

    Returns:
        the service's build and start time, and one entry per endpoint
        服務的版本與啟動時間，以及每個端點一筆
    """
    endpoints = []
    for endpoint in usable_endpoints(app_key):
        info = describe_endpoint(endpoint, runtime)
        state = runtime.state_of(endpoint)
        endpoints.append(
            EndpointStatus(
                id=endpoint.id,
                type=endpoint.type,
                ready=info.ready,
                problem=info.problem,
                in_flight=state.in_flight,
                queued=state.queued,
                concurrency=state.concurrency,
                last_success_at=state.last_success_at,
                last_failure_at=state.last_failure_at,
                last_failure_code=state.last_failure_code,
                detail=await _cli_detail(endpoint, runtime) if info.ready else {},
            )
        )
    return StatusResponse(
        service=SERVICE_NAME,
        version=SERVICE_VERSION,
        contract_version=CONTRACT_VERSION,
        git_sha=git_sha(),
        started_at=runtime.started_at,
        app=app_key.name,
        endpoints=endpoints,
    )


async def _cli_detail(endpoint: Endpoint, runtime: RuntimeState) -> dict[str, object]:
    """Describe the CLI behind an endpoint: its path, settings and version; empty for other endpoints.

    描述端點背後的 CLI：路徑、設定與版本；其他端點為空。

    The version is probed once and remembered until the service restarts; a failed probe is tried again next
    time.

    版本只探測一次，記到服務重啟為止；探測失敗的話下次再試。
    """
    if not traits_of(endpoint).is_cli:
        return {}
    try:
        client = trial_client(endpoint)
    except ServiceBaseError:
        return {}
    if client is None:
        return {}
    detail = diagnostics.describe_cli(client)
    # 試建的客戶端用的是白名單第一個模型的第一個 effort，不是請求沒給 effort 時會用的值；這裡要顯示後者
    # The trial client carries the first effort of the first model, not the default a request gets; show the latter.
    detail["effort"] = default_effort(endpoint)
    cli_path = detail.get("cli_path")
    if isinstance(cli_path, str):
        version = runtime.cli_version(cli_path)
        if version is None:
            version = await diagnostics.probe_cli_version(client)
            if "cli_version" in version:
                runtime.remember_cli_version(cli_path, version)
        detail.update(version)
    return detail


# ============================================================================
# 預設模型
# ============================================================================


def _slot_view(app_key: AppKey, slot: str) -> DefaultSlot | None:
    """Describe the default the calling application gets for a slot, checking whether it still works.

    描述呼叫的應用在某一格會用到的預設，並檢查它現在還能不能用。
    """
    found = defaults.get_store().lookup(slot, app_key.name)
    if found is None:
        return None
    choice, source = found
    effort, label, problem = choice.effort, None, None
    try:
        selection = check_selection(
            app_key,
            choice.endpoint,
            choice.model,
            effort=choice.effort,
            omit_effort=choice.omit_effort,
            audio=slot == defaults.SLOT_AUDIO,
        )
        effort, label = selection.effort, selection.model_label
    except ApiError as error:
        problem = error.error.message
    except ServiceBaseError as error:
        problem = error.message
    return DefaultSlot(
        endpoint=choice.endpoint,
        model=choice.model,
        effort=effort,
        omit_effort=choice.omit_effort,
        model_label=label,
        source=source,  # type: ignore[arg-type]
        updated_at=choice.updated_at,
        updated_by=choice.updated_by,
        problem=problem,
    )


def _defaults_view(app_key: AppKey) -> DefaultsResponse:
    """Build the answer of ``GET /v1/defaults`` for the calling application.

    替呼叫的應用建立 ``GET /v1/defaults`` 的回答。
    """
    store = defaults.get_store()
    return DefaultsResponse(
        version=store.version,
        text=_slot_view(app_key, defaults.SLOT_TEXT),
        audio=_slot_view(app_key, defaults.SLOT_AUDIO),
        problem=store.load_error,
    )


def _scope_owner(app_key: AppKey, scope: str) -> str | None:
    """Return whose default a change applies to: the application's name, or ``None`` for the shared one.

    回傳這次修改的是誰的預設：應用的名字；共用的那一層為 ``None``。

    Raises:
        ApiError: with status 403 if the shared default is asked for and the key has no admin right
            若要改共用的預設而這把 key 沒有管理權限，狀態碼 403
    """
    if scope != "service":
        return app_key.name
    if not app_key.admin:
        raise ApiError.forbidden(
            f"這把 API key（{app_key.name}）不能修改整個服務共用的預設模型"
            f"（需要 LLMSVC_API_KEYS__{app_key.name.upper()}__ADMIN=true）。"
        )
    return None


def _store_default(app_key: AppKey, slot: str, scope: str, choice: DefaultChoice) -> DefaultsResponse:
    """Write a checked default to the store and answer with the new view.

    把檢查過的預設寫進儲存區，並以新的內容回答。

    Raises:
        ApiError: with status 403 if the key may not change the shared default
            若這把 key 不能改共用的預設，狀態碼 403
        LLMServiceError: with kind ``CONFIG`` if the state file cannot be written
            若寫不進狀態檔，類型為 ``CONFIG``
    """
    owner = _scope_owner(app_key, scope)
    store = defaults.get_store()
    previous = store.lookup(slot, app_key.name)
    try:
        store.set(slot, choice, app_name=owner)
    except OSError as error:
        raise LLMServiceError.of(
            FailureKind.CONFIG,
            f"LLM 服務寫不進預設模型的狀態檔（{store.path}：{type(error).__name__}: {error}），預設沒有改變。"
            "請確認 LLMSVC_STATE_DIR 指向可以寫入的目錄。",
        ) from error
    logger.info(
        "預設模型已修改：應用 %s 把 %s（%s）從 %s 改成 %s",
        app_key.name,
        slot,
        "服務共用" if owner is None else "自己的",
        f"{previous[0].endpoint}/{previous[0].model}" if previous else "（未設定）",
        f"{choice.endpoint}/{choice.model}"
        + (f"@{choice.effort}" if choice.effort else "")
        + ("（不傳 effort）" if choice.omit_effort else ""),
    )
    return _defaults_view(app_key)


@router.get(
    "/v1/defaults",
    response_model=DefaultsResponse,
    responses=_ERROR_RESPONSES,
    summary="查詢預設模型",
    description=(
        "回傳這把 key 在請求沒有指定端點與模型時會用到的預設：先看這把 key 自己設的，沒有才看整個服務共用的，"
        "再沒有才是服務 .env 的初始值。"
    ),
    tags=["預設模型"],
)
async def get_defaults(app_key: CurrentKey) -> DefaultsResponse:
    """Report the default model of each slot for the calling application.

    回報呼叫的應用在每一格的預設模型。

    Args:
        app_key: the calling application's key
            呼叫的應用的 key

    Returns:
        the defaults, with where each comes from and whether it still works
        各格的預設，連同來源與現在還能不能用
    """
    return _defaults_view(app_key)


@router.put(
    "/v1/defaults/text",
    response_model=DefaultsResponse,
    responses=_ERROR_RESPONSES,
    summary="設定文字生成的預設模型",
    description=(
        "寫入前會做和 POST /v1/check（probe=config）一樣的檢查，不花額度；沒通過就回 LLM_CONFIG，原本的值不動。"
        "之後才到的請求用新的預設，已經在跑的不受影響。"
    ),
    tags=["預設模型"],
)
async def put_text_default(
    body: SetTextDefaultRequest, app_key: CurrentKey, scope: ScopeQuery = "app"
) -> DefaultsResponse:
    """Set the default model for text generation.

    設定文字生成的預設模型。

    Args:
        body: the endpoint, model and effort to use
            要用的端點、模型與 effort
        app_key: the calling application's key
            呼叫的應用的 key
        scope: ``app`` for the application's own default, ``service`` for the shared one
            ``app`` 是應用自己的預設，``service`` 是共用的

    Returns:
        the defaults after the change
        修改之後的預設

    Raises:
        ApiError: with status 403 if the key may not use the endpoint or change the shared default
            若這把 key 不能用這個端點或不能改共用的預設，狀態碼 403
        LLMServiceError: with kind ``CONFIG`` if the combination is not in the allowlist or the state file cannot
            be written
            若這個組合不在白名單內或寫不進狀態檔，類型為 ``CONFIG``
    """
    selection = check_selection(
        app_key, body.endpoint, body.model, effort=body.effort, omit_effort=body.omit_effort
    )
    choice = DefaultChoice(
        endpoint=selection.endpoint.id,
        model=selection.model,
        effort=body.effort.strip().lower() if body.effort else None,
        omit_effort=body.omit_effort,
        updated_at=defaults.now_iso(),
        updated_by=app_key.name,
    )
    return _store_default(app_key, defaults.SLOT_TEXT, scope, choice)


@router.put(
    "/v1/defaults/audio",
    response_model=DefaultsResponse,
    responses=_ERROR_RESPONSES,
    summary="設定帶音檔的生成的預設模型",
    description="模型必須在端點的音訊白名單內。檢查的方式與生效的時機和文字那一格相同。",
    tags=["預設模型"],
)
async def put_audio_default(
    body: SetAudioDefaultRequest, app_key: CurrentKey, scope: ScopeQuery = "app"
) -> DefaultsResponse:
    """Set the default model for generation with an audio file.

    設定帶音檔的生成的預設模型。

    Args:
        body: the endpoint and model to use
            要用的端點與模型
        app_key: the calling application's key
            呼叫的應用的 key
        scope: ``app`` for the application's own default, ``service`` for the shared one
            ``app`` 是應用自己的預設，``service`` 是共用的

    Returns:
        the defaults after the change
        修改之後的預設

    Raises:
        ApiError: with status 403 if the key may not use the endpoint or change the shared default
            若這把 key 不能用這個端點或不能改共用的預設，狀態碼 403
        LLMServiceError: with kind ``CONFIG`` if the model is not in the audio allowlist or the state file cannot
            be written
            若模型不在音訊白名單內或寫不進狀態檔，類型為 ``CONFIG``
    """
    selection = check_selection(app_key, body.endpoint, body.model, audio=True)
    choice = DefaultChoice(
        endpoint=selection.endpoint.id,
        model=selection.model,
        updated_at=defaults.now_iso(),
        updated_by=app_key.name,
    )
    return _store_default(app_key, defaults.SLOT_AUDIO, scope, choice)


@router.delete(
    "/v1/defaults/{slot}",
    response_model=DefaultsResponse,
    responses=_ERROR_RESPONSES,
    summary="拿掉用 API 設定的預設模型",
    description="拿掉這把 key 自己設的值（或 scope=service 時共用的值），退回下一層。本來就沒設也回 200。",
    tags=["預設模型"],
)
async def delete_default(
    slot: Literal["text", "audio"], app_key: CurrentKey, scope: ScopeQuery = "app"
) -> DefaultsResponse:
    """Remove a default set through the API, falling back to the next layer.

    拿掉一個經由 API 設定的預設，退回下一層。

    Args:
        slot: ``text`` or ``audio``
            ``text`` 或 ``audio``
        app_key: the calling application's key
            呼叫的應用的 key
        scope: ``app`` for the application's own default, ``service`` for the shared one
            ``app`` 是應用自己的預設，``service`` 是共用的

    Returns:
        the defaults after the change
        修改之後的預設

    Raises:
        ApiError: with status 403 if the key may not change the shared default
            若這把 key 不能改共用的預設，狀態碼 403
        LLMServiceError: with kind ``CONFIG`` if the state file cannot be written
            若寫不進狀態檔，類型為 ``CONFIG``
    """
    owner = _scope_owner(app_key, scope)
    store = defaults.get_store()
    try:
        removed = store.clear(slot, app_name=owner)
    except OSError as error:
        raise LLMServiceError.of(
            FailureKind.CONFIG,
            f"LLM 服務寫不進預設模型的狀態檔（{store.path}：{type(error).__name__}: {error}），預設沒有改變。",
        ) from error
    if removed:
        scope_name = "服務共用" if owner is None else "自己的"
        logger.info("預設模型已拿掉：應用 %s 拿掉 %s（%s）", app_key.name, slot, scope_name)
    return _defaults_view(app_key)


# ============================================================================
# 生成與試建檢查
# ============================================================================


@router.post(
    "/v1/structured",
    response_model=StructuredResponse,
    responses={
        **_ERROR_RESPONSES,
        202: {"model": AcceptedResponse, "description": "mode=async：已經開始在背景執行"},
        503: {"model": ErrorResponse, "description": "服務正在關機"},
    },
    summary="結構化 JSON 生成",
    description=(
        "用指定的端點、模型與 effort（或預設模型）生成一份符合 response_schema 的 JSON。"
        "連線會開著等到結果回來；最久等多久看 GET /v1/endpoints 的 max_duration_seconds。"
        "回應與錯誤回應都帶 X-Request-ID 標頭。"
    ),
    tags=["生成"],
)
async def structured(
    body: StructuredRequest, request: Request, response: Response, app_key: CurrentKey, runtime: CurrentRuntime
) -> StructuredResponse | JSONResponse:
    """Generate structured JSON.

    生成結構化 JSON。

    Args:
        body: the choice of model, the prompts and the schema
            模型的選擇、提示詞與 schema
        request: the request being served (the request ID is noted on it for the error handlers)
            正在處理的請求（請求 ID 記在上面，給錯誤處理用）
        response: the response being built (the request ID header is set on it)
            正在建立的回應（請求 ID 的標頭設在上面）
        app_key: the calling application's key
            呼叫的應用的 key
        runtime: the service's live state
            服務目前的狀態

    Returns:
        the parsed JSON, the raw text, and which model really produced it; with ``"mode": "async"``, a 202
        answer that says where to ask for the result
        解析後的 JSON、原始文字，以及實際是哪個模型生成的；帶 ``"mode": "async"`` 時是一個 202 的回答，說明
        去哪裡查結果

    Raises:
        ApiError: with status 403 if the request names an endpoint this key may not use, or 503 while the
            service is shutting down
            若請求指定了這把 key 不能用的端點（403），或服務正在關機（503）
        LLMServiceError: on any failed generation or configuration problem
            任何生成失敗或設定問題
    """
    request_id = generation.new_request_id(body.request_id)
    request.state.request_id = request_id
    response.headers[REQUEST_ID_HEADER] = request_id
    # 端點、模型與權限在這裡就檢查：非同步的請求有這類問題時也是立刻回錯誤，不用等到查結果才知道
    # The choice is checked here, so an async request with such a problem fails at once as well.
    resolved = generation.resolve(
        app_key, endpoint=body.endpoint, model=body.model, effort=body.effort, omit_effort=body.omit_effort
    )

    async def run() -> StructuredResponse:
        outcome = await generation.generate_structured(
            runtime,
            app_key,
            resolved,
            system_prompt=body.system_prompt,
            user_prompt=body.user_prompt,
            response_schema=body.response_schema,
            cache_system_prompt=body.cache_system_prompt,
            request_id=request_id,
            metadata=body.metadata,
        )
        selection = resolved.selection
        return StructuredResponse(
            request_id=request_id,
            parsed_data=outcome.result.parsed_data,
            raw_content=outcome.result.raw_content,
            model_label=outcome.result.model_name,
            endpoint=selection.endpoint.id,
            model=selection.model,
            effort=selection.effort,
            resolved_from=resolved.resolved_from,  # type: ignore[arg-type]
            attempt_count=outcome.result.attempt_count,
            duration_ms=outcome.duration_ms,
        )

    if body.mode == "async":
        return _accept(runtime, app_key, request_id, "structured", run)
    return await run()


def _accept(
    runtime: RuntimeState,
    app_key: AppKey,
    request_id: str,
    kind: str,
    run: Callable[[], Awaitable[BaseModel]],
) -> JSONResponse:
    """Start a generation in the background and answer 202 with where to ask for the result.

    在背景開始一次生成，回 202 並說明去哪裡查結果。

    Raises:
        ApiError: with status 503 if the service is shutting down or already holds too many background requests
            若服務正在關機，或背景執行的請求已經太多，狀態碼 503
    """
    if runtime.closing:
        raise ApiError(503, LLMServiceError.of(FailureKind.UPSTREAM, "LLM 服務正在關機，請稍後再試。"))

    async def produce() -> dict[str, object]:
        return (await run()).model_dump(mode="json")

    job, created = runtime.jobs.submit(app_key.name, request_id, kind, produce)
    if not created:
        logger.info("非同步請求 request_id=%s 已經存在（%s），沒有重新執行。", request_id, job.status)
    accepted = AcceptedResponse(request_id=request_id, status=job.status, status_url=f"/v1/requests/{request_id}")
    return JSONResponse(
        status_code=202, content=accepted.model_dump(mode="json"), headers={REQUEST_ID_HEADER: request_id}
    )


@router.post(
    "/v1/text",
    response_model=TextResponse,
    responses={
        **_ERROR_RESPONSES,
        202: {"model": AcceptedResponse, "description": "mode=async：已經開始在背景執行"},
        503: {"model": ErrorResponse, "description": "服務正在關機"},
    },
    summary="純文字生成",
    description=(
        "用指定的端點、模型與 effort（或預設模型）生成一段純文字，不要求格式。"
        "只有 GET /v1/endpoints 的 supports_text 為 true 的端點可以用。"
        "回應與錯誤回應都帶 X-Request-ID 標頭。"
    ),
    tags=["生成"],
)
async def text(
    body: TextRequest, request: Request, response: Response, app_key: CurrentKey, runtime: CurrentRuntime
) -> TextResponse | JSONResponse:
    """Generate plain text.

    生成純文字。

    Args:
        body: the choice of model and the prompts
            模型的選擇與提示詞
        request: the request being served (the request ID is noted on it for the error handlers)
            正在處理的請求（請求 ID 記在上面，給錯誤處理用）
        response: the response being built (the request ID header is set on it)
            正在建立的回應（請求 ID 的標頭設在上面）
        app_key: the calling application's key
            呼叫的應用的 key
        runtime: the service's live state
            服務目前的狀態

    Returns:
        the text and which model really produced it; with ``"mode": "async"``, a 202 answer that says where to
        ask for the result
        文字，以及實際是哪個模型生成的；帶 ``"mode": "async"`` 時是一個 202 的回答，說明去哪裡查結果

    Raises:
        ApiError: with status 403 if the request names an endpoint this key may not use, or 503 while the
            service is shutting down
            若請求指定了這把 key 不能用的端點（403），或服務正在關機（503）
        LLMServiceError: with kind ``CONFIG`` if the endpoint's type cannot generate plain text; otherwise on any
            failed generation or configuration problem
            若這個端點的類型不能生成純文字，類型為 ``CONFIG``；其他是生成失敗或設定問題
    """
    request_id = generation.new_request_id(body.request_id)
    request.state.request_id = request_id
    response.headers[REQUEST_ID_HEADER] = request_id
    resolved = generation.resolve(
        app_key, endpoint=body.endpoint, model=body.model, effort=body.effort, omit_effort=body.omit_effort
    )
    generation.require_text_support(resolved)

    async def run() -> TextResponse:
        outcome = await generation.generate_text(
            runtime,
            app_key,
            resolved,
            system_prompt=body.system_prompt,
            user_prompt=body.user_prompt,
            temperature=body.temperature,
            request_id=request_id,
            metadata=body.metadata,
        )
        selection = resolved.selection
        return TextResponse(
            request_id=request_id,
            text=outcome.result.raw_content,
            model_label=outcome.result.model_name,
            endpoint=selection.endpoint.id,
            model=selection.model,
            effort=selection.effort,
            resolved_from=resolved.resolved_from,  # type: ignore[arg-type]
            attempt_count=outcome.result.attempt_count,
            duration_ms=outcome.duration_ms,
        )

    if body.mode == "async":
        return _accept(runtime, app_key, request_id, "text", run)
    return await run()


@router.get(
    "/v1/requests/{request_id}",
    response_model=RequestStatusResponse,
    responses={**_ERROR_RESPONSES, 404: {"model": ErrorResponse, "description": "沒有這個請求（沒送過、過期了，或服務重啟過）"}},
    summary="查非同步請求的結果",
    description=(
        "查一個以 mode=async 送出的請求。status 是 running 時可以帶 wait（秒，最多 60）讓服務等到它結束或時間到才回答，"
        "不用自己密集輪詢。結果做完之後保留一段時間（預設一小時），服務重啟會遺失。只查得到自己這把 key 送出的請求。"
    ),
    tags=["生成"],
)
async def request_status(
    request_id: str,
    app_key: CurrentKey,
    runtime: CurrentRuntime,
    wait: Annotated[
        float, Query(ge=0, le=60, description="還在跑的話，最多等幾秒才回答（0 表示立刻回答）")
    ] = 0,
) -> RequestStatusResponse:
    """Report how an async request stands, waiting for it to end when asked to.

    回報一個非同步請求的狀態；有要求時會等它結束。

    Args:
        request_id: the request ID the request was submitted with (or the one the service generated)
            送出請求時用的請求 ID（或服務產生的那一個）
        app_key: the calling application's key; only its own requests are visible
            呼叫的應用的 key；只看得到它自己的請求
        runtime: the service's live state
            服務目前的狀態
        wait: the longest to wait for a running request, in seconds
            請求還在跑的話最久等幾秒

    Returns:
        the status, with the result or the error once the request has ended
        狀態；請求結束之後帶著結果或錯誤

    Raises:
        ApiError: with status 404 if this application has no such request
            若這個應用沒有這個請求，狀態碼 404
    """
    job = runtime.jobs.get(app_key.name, request_id)
    if job is None:
        raise ApiError(
            404,
            LLMServiceError.of(
                FailureKind.REJECTED,
                f"LLM 服務：沒有請求 '{request_id}'（沒有用 mode=async 送過、結果已經過期，或服務重啟過）。",
            ),
        )
    await runtime.jobs.wait(job, wait)
    return RequestStatusResponse(
        request_id=job.request_id,
        kind=job.kind,  # type: ignore[arg-type]
        status=job.status,
        created_at=job.created_at,
        finished_at=job.finished_at,
        http_status=job.http_status,
        result=job.result,
        error=ErrorResponse.from_error(job.error) if job.error is not None else None,
    )


def _parse_audio_request(raw: str) -> AudioStructuredRequest:
    """Read the ``request`` part of a multipart request.

    讀出 multipart 請求的 ``request`` 部分。

    Raises:
        ApiError: with status 422 if the part is not valid JSON or does not match the contract
            若這個部分不是合法的 JSON，或不符合契約，狀態碼 422
    """
    try:
        return AudioStructuredRequest.model_validate_json(raw)
    except ValidationError as error:
        problems = "；".join(
            f"{'.'.join(str(part) for part in item.get('loc', ())) or 'request'}：{item.get('msg')}"
            for item in error.errors()
        )
        raise ApiError.rejected(f"LLM 服務：請求的格式不對（request 部分——{problems}）。") from error


async def _read_audio(upload: UploadFile) -> AudioInput:
    """Read the uploaded audio, refusing what is too large, empty, or of an unknown kind.

    讀出上傳的音檔；太大、空的或看不出格式的都拒絕。

    Raises:
        ApiError: with status 413 if the audio is larger than ``LLMSVC_MAX_AUDIO_BYTES``; with status 422 if it
            is empty or neither its ``Content-Type`` nor its file name says OGG, WAV or MP3
            若音檔超過 ``LLMSVC_MAX_AUDIO_BYTES``，狀態碼 413；若是空的，或 ``Content-Type`` 與檔名都看不出是
            OGG、WAV 或 MP3，狀態碼 422
    """
    limit = settings.LLMSVC_MAX_AUDIO_BYTES
    data = await upload.read(limit + 1)
    if len(data) > limit:
        raise ApiError.rejected(
            f"LLM 服務：音檔太大（上限 {limit / 1024 / 1024:g} MB，由 LLMSVC_MAX_AUDIO_BYTES 設定）。",
            status_code=413,
        )
    if not data:
        raise ApiError.rejected("LLM 服務：音檔是空的。")
    kind = audio_kind(upload.content_type, upload.filename)
    if kind is None:
        raise ApiError.rejected(
            f"LLM 服務：看不出音檔的格式（Content-Type={upload.content_type!r}，檔名={upload.filename!r}）；"
            "可以用的是 audio/ogg、audio/wav、audio/mpeg。"
        )
    return AudioInput(data=data, kind=kind, filename=upload.filename or "")


@router.post(
    "/v1/audio/structured",
    response_model=StructuredResponse,
    responses={
        **_ERROR_RESPONSES,
        413: {"model": ErrorResponse, "description": "音檔太大"},
        503: {"model": ErrorResponse, "description": "服務正在關機"},
    },
    summary="帶音檔的結構化 JSON 生成",
    description=(
        "把提示詞與一段音檔交給能聽音檔的模型，拿回一份符合 response_schema 的 JSON。"
        "請求是 multipart/form-data：request 部分是 JSON（欄位見契約文件），audio 部分是音檔本體。"
        "模型必須在端點的音訊白名單內；endpoint 與 model 都不給時用預設模型的 audio 那一格。"
        "最多試兩次、總共 120 秒；不能用的回答不會再問一次。"
    ),
    tags=["生成"],
)
async def audio_structured(
    request: Request,
    response: Response,
    app_key: CurrentKey,
    runtime: CurrentRuntime,
    request_part: Annotated[
        str, Form(alias="request", description="JSON：endpoint、model、system_prompt、response_schema 等")
    ],
    audio: Annotated[UploadFile, File(description="音檔本體（audio/ogg、audio/wav 或 audio/mpeg）")],
) -> StructuredResponse:
    """Generate structured JSON about an audio file.

    就一段音檔生成結構化 JSON。

    Args:
        request: the request being served (the request ID is noted on it for the error handlers)
            正在處理的請求（請求 ID 記在上面，給錯誤處理用）
        response: the response being built (the request ID header is set on it)
            正在建立的回應（請求 ID 的標頭設在上面）
        app_key: the calling application's key
            呼叫的應用的 key
        runtime: the service's live state
            服務目前的狀態
        request_part: the ``request`` part: a JSON document with the choice of model, the prompt and the schema
            ``request`` 部分：一份 JSON，內容是模型的選擇、提示詞與 schema
        audio: the ``audio`` part: the audio file
            ``audio`` 部分：音檔

    Returns:
        the parsed JSON, the raw text, and which model really produced it; ``effort`` is always ``null``
        解析後的 JSON、原始文字，以及實際是哪個模型生成的；``effort`` 一律是 ``null``

    Raises:
        ApiError: with status 422 for a malformed request or an unusable audio file, 413 for an oversized one,
            403 for an endpoint this key may not use, 503 while the service is shutting down
            請求的格式不對或音檔不能用（422）、音檔太大（413）、這把 key 不能用這個端點（403）、服務正在關機（503）
        LLMServiceError: on any failed generation or configuration problem
            任何生成失敗或設定問題
    """
    body = _parse_audio_request(request_part)
    request_id = generation.new_request_id(body.request_id)
    request.state.request_id = request_id
    response.headers[REQUEST_ID_HEADER] = request_id
    audio_input = await _read_audio(audio)
    resolved = generation.resolve(app_key, endpoint=body.endpoint, model=body.model, audio=True)
    outcome = await generation.generate_with_audio(
        runtime,
        app_key,
        resolved,
        system_prompt=body.system_prompt,
        user_prompt=body.user_prompt,
        response_schema=body.response_schema,
        audio=audio_input,
        temperature=body.temperature,
        request_id=request_id,
        metadata=body.metadata,
    )
    selection = resolved.selection
    return StructuredResponse(
        request_id=request_id,
        parsed_data=outcome.result.parsed_data,
        raw_content=outcome.result.raw_content,
        model_label=outcome.result.model_name,
        endpoint=selection.endpoint.id,
        model=selection.model,
        effort=None,
        resolved_from=resolved.resolved_from,  # type: ignore[arg-type]
        attempt_count=outcome.result.attempt_count,
        duration_ms=outcome.duration_ms,
    )


@router.post(
    "/v1/check",
    response_model=CheckResponse,
    responses=_ERROR_RESPONSES,
    summary="試建檢查",
    description=(
        "確認一個端點、模型與 effort 的組合能不能用。probe=config（預設）只做靜態檢查，不花額度："
        "端點存在、這把 key 可以用、組合在白名單內、金鑰與命令列工具都在。"
        "probe=auth 另外送一個最小的真實請求，會花額度。"
        "靜態檢查沒通過時回錯誤；probe=auth 的請求失敗時仍回 200，結果寫在 detail.auth_check。"
    ),
    tags=["生成"],
)
async def check(body: CheckRequest, app_key: CurrentKey, runtime: CurrentRuntime) -> CheckResponse:
    """Check that a combination of endpoint, model and effort can be used.

    確認一個端點、模型與 effort 的組合能不能用。

    Args:
        body: the combination to check and how far to probe
            要檢查的組合，以及要探測到什麼程度
        app_key: the calling application's key
            呼叫的應用的 key
        runtime: the service's live state
            服務目前的狀態

    Returns:
        the label of the combination and what the probes found
        這個組合的標籤，以及探測的結果

    Raises:
        ApiError: with status 403 if this key may not use the endpoint
            若這把 key 不能用這個端點，狀態碼 403
        LLMServiceError: with kind ``CONFIG`` if a static check fails
            若靜態檢查沒通過，類型為 ``CONFIG``
    """
    selection = check_selection(
        app_key, body.endpoint, body.model, effort=body.effort, omit_effort=body.omit_effort, audio=body.audio
    )
    detail: dict[str, object] = {}
    if selection.audio:
        # 靜態檢查：送音檔的方式建不建得出來（金鑰；需要轉檔的送法有沒有 FFmpeg）。不送任何請求
        # A static check: can the audio sender be built. Nothing is sent.
        generation.build_sender(selection)
    else:
        client = generation.build_client(selection)
        detail.update(diagnostics.describe_cli(client))
        if "cli_path" in detail:
            detail.update(await diagnostics.probe_cli_version(client))
            detail["account"] = await diagnostics.probe_account(client)
        if body.probe == "auth":
            logger.info("認證探測（會花額度）：應用 %s，%s", app_key.name, selection.model_label)
            async with runtime.slot(selection.endpoint):
                detail["auth_check"] = await diagnostics.probe_auth(client)
    return CheckResponse(
        model_label=selection.model_label,
        endpoint=selection.endpoint.id,
        model=selection.model,
        effort=selection.effort,
        detail=detail,
    )
