"""The HTTP endpoints of the LLM service.

LLM 服務的 HTTP 端點。

Every route except ``GET /health`` needs ``Authorization: Bearer <key>``. Errors are always answered in the
format of :class:`~app.schemas.ErrorResponse`; see ``docs/design/api_reference.md`` for the contract.

除了 ``GET /health``，每個路由都需要 ``Authorization: Bearer <key>``。錯誤一律以
:class:`~app.schemas.ErrorResponse` 的格式回應；契約見 ``docs/design/api_reference.md``。
"""

import logging
import os
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query

from app import defaults
from app.auth import AppKey, authenticate
from app.catalog import describe_endpoint, list_for, usable_endpoints
from app.config import CONTRACT_VERSION, SERVICE_NAME, SERVICE_VERSION
from app.defaults import DefaultChoice
from app.errors import FailureKind, LLMServiceError, ServiceBaseError
from app.errors.api import ApiError
from app.schemas import (
    DefaultSlot,
    DefaultsResponse,
    EndpointsResponse,
    EndpointStatus,
    ErrorResponse,
    HealthResponse,
    SetAudioDefaultRequest,
    SetTextDefaultRequest,
    StatusResponse,
)
from app.selection import check_selection
from app.traits import traits_of

logger = logging.getLogger(__name__)

router = APIRouter()

# 映像建置時由 Dockerfile 的 ARG GIT_SHA 寫入；本機執行或沒有傳入時為 "unknown"
# Baked in at image build time via the Dockerfile's GIT_SHA build arg.
_UNKNOWN_SHA = "unknown"

# 服務啟動的時間，給 /v1/status 用
# When the service started, for /v1/status.
_STARTED_AT = defaults.now_iso()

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
async def list_endpoints(app_key: CurrentKey) -> EndpointsResponse:
    """List the endpoints the calling key may use.

    列出呼叫的 key 可以用的端點。

    Args:
        app_key: the calling application's key
            呼叫的應用的 key

    Returns:
        the endpoints, the skipped ones, and the content hash
        端點、被跳過的端點，以及內容的雜湊
    """
    return list_for(app_key)


@router.get(
    "/v1/status",
    response_model=StatusResponse,
    responses=_ERROR_RESPONSES,
    summary="服務與各端點的狀態",
    description="給儀表板與診斷用：每個端點的靜態檢查結果、進行中的請求數、最近一次成功與失敗。不打任何模型商。",
    tags=["服務"],
)
async def status(app_key: CurrentKey) -> StatusResponse:
    """Report the state of the service and of the endpoints the calling key may use.

    回報服務的狀態，以及呼叫的 key 可以用的各端點的狀態。

    Args:
        app_key: the calling application's key
            呼叫的應用的 key

    Returns:
        the service's build and start time, and one entry per endpoint
        服務的版本與啟動時間，以及每個端點一筆
    """
    endpoints = []
    for endpoint in usable_endpoints(app_key):
        info = describe_endpoint(endpoint)
        endpoints.append(
            EndpointStatus(
                id=endpoint.id,
                type=endpoint.type,
                ready=info.ready,
                problem=info.problem,
                concurrency=traits_of(endpoint).concurrency,
            )
        )
    return StatusResponse(
        service=SERVICE_NAME,
        version=SERVICE_VERSION,
        contract_version=CONTRACT_VERSION,
        git_sha=git_sha(),
        started_at=_STARTED_AT,
        app=app_key.name,
        endpoints=endpoints,
    )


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
    return DefaultsResponse(
        version=defaults.get_store().version,
        text=_slot_view(app_key, defaults.SLOT_TEXT),
        audio=_slot_view(app_key, defaults.SLOT_AUDIO),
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
