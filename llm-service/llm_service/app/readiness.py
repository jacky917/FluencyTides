"""Static checks of an endpoint: can a request to it work at all, without calling any provider.

端點的靜態檢查：不呼叫任何模型商，先確認對它的請求有沒有可能成功。

The check builds a client for the first model of the allowlist, which runs what a client checks at construction:
the key, the URL, the CLI executable, the token format, the working directory. Nothing is sent to a provider and
no quota is used. Building a client can take a second, so a result is kept for a short while.

檢查的方式是替白名單的第一個模型建一個客戶端，也就是跑一次客戶端在建構時做的檢查：金鑰、網址、CLI 執行檔、token
的格式、工作目錄。不會送任何東西給模型商，也不花額度。建一次客戶端可能要一秒，所以結果會保留一小段時間。
"""

import logging

from app.audio.senders import build_audio_sender
from app.config import settings
from app.endpoints import EFFORT_VALUES, PER_ENDPOINT_EFFORT_TYPES, Endpoint
from app.errors import ServiceBaseError
from app.factory import create_llm_client
from app.providers.base import OMIT_EFFORT, BaseLLMClient
from app.runtime import RuntimeState
from app.traits import default_effort, default_effort_setting, traits_of

logger = logging.getLogger(__name__)

# 各 CLI 類型的設定名前綴：這些設定變了，靜態檢查的結果就要重算
# The settings prefix of each CLI type; a change in them invalidates a readiness result.
_SETTINGS_PREFIX: dict[str, str] = {
    "claude-code": "LLM_CLAUDE_CODE_",
    "antigravity": "LLM_ANTIGRAVITY_",
}


def _cache_key(endpoint: Endpoint) -> object:
    """Return what a readiness result depends on: the endpoint and the settings its client reads.

    回傳靜態檢查的結果取決於什麼：端點本身，以及它的客戶端會讀的設定。
    """
    prefix = _SETTINGS_PREFIX.get(endpoint.type)
    if prefix is None:
        return endpoint
    values = tuple(
        (name, str(getattr(settings, name))) for name in sorted(type(settings).model_fields) if name.startswith(prefix)
    )
    return endpoint, values


def trial_client(endpoint: Endpoint) -> BaseLLMClient | None:
    """Build a client for the endpoint's first model, to inspect it; nothing is sent to a provider.

    替端點的第一個模型建一個客戶端，用來查看它的狀態；不會送任何東西給模型商。

    Args:
        endpoint: the endpoint
            端點

    Returns:
        the client; ``None`` when the endpoint has no text model to build with
        客戶端；端點沒有文字模型可以試建時為 ``None``

    Raises:
        LLMServiceError: with kind ``CONFIG`` if the client cannot be built
            若客戶端建不出來，類型為 ``CONFIG``
    """
    if not endpoint.models:
        return None
    option = endpoint.models[0]
    if option.efforts:
        effort = option.efforts[0]
    else:
        effort = OMIT_EFFORT if traits_of(endpoint).supports_effort else None
    return create_llm_client(endpoint=endpoint.id, model=option.name, effort=effort)


def _empty_allowlist_problem(endpoint: Endpoint) -> str:
    """Describe an endpoint whose allowlists are both empty, and for a CLI endpoint whether its executable exists.

    描述兩份白名單都是空的端點；命令列類另外說明找不找得到執行檔。

    A built-in CLI endpoint is always defined, so an empty allowlist is how "not set up on this host" shows; the
    CLI is still probed (with a placeholder model name) so the reason says whether the executable is missing too.

    內建的命令列端點一定存在，所以「這台主機沒設定它」就是白名單是空的；仍然用一個佔位的模型名試建客戶端，讓原因
    說出執行檔是不是也不在。
    """
    if endpoint.type in _SETTINGS_PREFIX:
        setting = f"{_SETTINGS_PREFIX[endpoint.type]}MODELS"
    else:
        setting = f"{endpoint.api_key_setting.removesuffix('__API_KEY')}__MODELS"
    problem = f"白名單是空的（{setting}），沒有可以用的模型。"
    if traits_of(endpoint).is_cli:
        try:
            create_llm_client(endpoint=endpoint.id, model="readiness-check", effort=None)
        except ServiceBaseError as error:
            problem += error.message
    return problem


def _trial_build(endpoint: Endpoint) -> str | None:
    """Build a client for the endpoint's first model and return why it failed, if it did.

    替端點的第一個模型建一個客戶端；失敗時回傳原因。

    An endpoint that can listen to audio is also checked by building the sender for its first audio model
    (the key, and FFmpeg for the transport that needs it). An endpoint with no model at all is not ready.

    能聽音檔的端點另外替第一個音訊模型建一次送法（金鑰，以及需要轉檔的送法有沒有 FFmpeg）。一個模型都沒有的端點
    不算就緒。
    """
    # 命令列類的預設 effort 一定要有（LLM_*_EFFORT）；每個端點各自設的（EFFORT）是選填，值不合法時端點根本不會建出來
    # The CLI types must have a default effort; the per-endpoint one is optional and validated when it is defined.
    needs_default = traits_of(endpoint).supports_effort and endpoint.type not in PER_ENDPOINT_EFFORT_TYPES
    if needs_default and default_effort(endpoint) is None:
        allowed = ", ".join(sorted(EFFORT_VALUES.get(endpoint.type, frozenset())))
        return f"{default_effort_setting(endpoint)} 的值不是這個端點接受的 effort（可用：{allowed}）。"
    if not endpoint.models and not endpoint.audio_models:
        return _empty_allowlist_problem(endpoint)
    try:
        trial_client(endpoint)
        if endpoint.audio_models:
            build_audio_sender(endpoint, endpoint.audio_models[0].name)
    except ServiceBaseError as error:
        return error.message
    except Exception as error:  # noqa: BLE001 - 靜態檢查不該讓列出端點失敗
        logger.exception("端點 '%s' 的靜態檢查遇到未預期的錯誤", endpoint.id)
        return f"{type(error).__name__}: {error}"[:300]
    return None


def endpoint_problem(endpoint: Endpoint, runtime: RuntimeState | None = None) -> str | None:
    """Return why requests to this endpoint cannot work as configured.

    回傳照目前的設定，對這個端點的請求為什麼不會成功。

    Nothing is sent to a provider and no quota is used.

    不會送任何東西給模型商，也不花額度。

    Args:
        endpoint: the endpoint
            端點
        runtime: the service's live state, used to keep the result for a short while; ``None`` checks every time
            服務目前的狀態，用來把結果保留一小段時間；``None`` 表示每次都重新檢查

    Returns:
        the reason; ``None`` when no problem was found
        原因；沒有發現問題時為 ``None``
    """
    if runtime is None:
        return _trial_build(endpoint)
    key = _cache_key(endpoint)
    found, problem = runtime.cached_readiness(key)
    if not found:
        problem = _trial_build(endpoint)
        runtime.store_readiness(key, problem)
    return problem
