"""The endpoint list as callers see it (``GET /v1/endpoints``, ``GET /v1/status``).

呼叫端看到的端點清單（``GET /v1/endpoints``、``GET /v1/status``）。

Turns the endpoints loaded from ``.env`` into the published shape: allowlists, the label rule, the default
effort, how long one call can run, and whether the endpoint passes its static checks. Keys and URLs are never
part of it.

把從 ``.env`` 載入的端點轉成對外的形狀：白名單、標籤規則、預設 effort、一次呼叫最久跑多久，以及端點有沒有通過
靜態檢查。金鑰與網址不在其中。
"""

import hashlib
import json

from app.auth import AppKey
from app.endpoints import Endpoint, ModelOption, load_endpoints, skipped_endpoints
from app.readiness import endpoint_problem
from app.runtime import RuntimeState
from app.schemas import EndpointInfo, EndpointsResponse, LabelRule, ModelInfo, SkippedEndpoint
from app.traits import default_effort, label_prefix, max_duration_seconds, traits_of


def _models(options: tuple[ModelOption, ...]) -> list[ModelInfo]:
    """Turn an allowlist into its published form.

    把白名單轉成對外的形狀。
    """
    return [ModelInfo(name=option.name, efforts=list(option.efforts)) for option in options]


def describe_endpoint(endpoint: Endpoint, runtime: RuntimeState | None = None) -> EndpointInfo:
    """Describe one endpoint in its published form.

    把一個端點寫成對外的形狀。

    Args:
        endpoint: the endpoint
            端點
        runtime: the service's live state, used to keep the readiness result for a short while
            服務目前的狀態，用來把靜態檢查的結果保留一小段時間

    Returns:
        the description, without the key or the URL
        端點的描述，不含金鑰與網址
    """
    traits = traits_of(endpoint)
    problem = endpoint_problem(endpoint, runtime)
    return EndpointInfo(
        id=endpoint.id,
        type=endpoint.type,
        listed=endpoint.listed,
        models=_models(endpoint.models),
        audio_models=_models(endpoint.audio_models),
        audio_transport=endpoint.audio_transport,
        supports_effort=traits.supports_effort,
        supports_text=traits.supports_text,
        default_effort=default_effort(endpoint),
        label=LabelRule(prefix=label_prefix(endpoint), strip_model_prefix=traits.strip_model_prefix),
        max_duration_seconds=max_duration_seconds(endpoint),
        ready=problem is None,
        problem=problem,
    )


def usable_endpoints(app_key: AppKey) -> list[Endpoint]:
    """Return the endpoints a key may use, sorted by ID.

    回傳一把 key 可以用的端點，依 ID 排序。

    Args:
        app_key: the application's key
            應用的 key

    Returns:
        the endpoints; may be empty
        端點；可能是空的
    """
    return sorted(
        (endpoint for endpoint in load_endpoints().values() if app_key.may_use(endpoint.id)),
        key=lambda endpoint: endpoint.id,
    )


def list_for(app_key: AppKey, runtime: RuntimeState | None = None) -> EndpointsResponse:
    """Build the answer of ``GET /v1/endpoints`` for a key.

    替一把 key 建立 ``GET /v1/endpoints`` 的回答。

    ``config_version`` is a hash of the listed content, so it changes exactly when something a caller sees
    changes (an allowlist, a default effort, a readiness problem).

    ``config_version`` 是列出的內容的雜湊，所以正好在呼叫端看得到的東西有變時才會變（白名單、預設 effort、靜態檢查
    的結果）。

    Args:
        app_key: the application's key
            應用的 key
        runtime: the service's live state, used to keep the readiness results for a short while
            服務目前的狀態，用來把靜態檢查的結果保留一小段時間

    Returns:
        the endpoints this key may use, the skipped ones among them, and the content hash
        這把 key 可以用的端點、其中被跳過的，以及內容的雜湊
    """
    endpoints = [describe_endpoint(endpoint, runtime) for endpoint in usable_endpoints(app_key)]
    skipped = [
        SkippedEndpoint(id=endpoint_id, reason=reason)
        for endpoint_id, reason in sorted(skipped_endpoints().items())
        if app_key.may_use(endpoint_id)
    ]
    content = json.dumps(
        {
            "endpoints": [info.model_dump(mode="json") for info in endpoints],
            "skipped": [item.model_dump(mode="json") for item in skipped],
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return EndpointsResponse(config_version=f"sha256:{digest}", endpoints=endpoints, skipped=skipped)
