"""LLM client factory.

LLM 客戶端工廠。

Every client the backend builds is a :class:`~app.infrastructure.llm.remote_client.RemoteLLMClient`: the
provider clients themselves live in the LLM service, and which one handles a request is decided there, from the
endpoint the request names. This module keeps the one entry point every caller already uses,
:func:`create_llm_client`, and the small static question "is this endpoint a command-line tool".

後端建立的每個客戶端都是 :class:`~app.infrastructure.llm.remote_client.RemoteLLMClient`：各家模型商的客戶端本身
在 LLM 服務那邊，由服務依請求指定的端點決定用哪一個。這個模組保留每個呼叫端已經在用的唯一入口
:func:`create_llm_client`，以及「這個端點是不是命令列工具」這個小問題。

Building a client sends nothing to the service. A wrong setting (a missing key, an effort outside the allowlist,
a missing executable) is reported by the service on the first request, with the same error code and message as
when the clients ran in this process.

建立客戶端不會送任何東西給服務。設定有誤（金鑰沒設、effort 不在白名單、找不到執行檔）由服務在第一個請求回報，
錯誤代碼與訊息和客戶端還在這個行程裡執行時相同。
"""

import logging

from app.core.config import settings
from app.infrastructure.llm.base import BaseLLMClient, EffortArg
from app.infrastructure.llm.endpoints import TYPE_ANTIGRAVITY, TYPE_CLAUDE_CODE, get_endpoint
from app.infrastructure.llm.labels import normalize_provider
from app.infrastructure.llm.remote_client import RemoteLLMClient

logger = logging.getLogger(__name__)

# 內建命令列端點的 ID（也是它們的類型名）
# The IDs of the built-in command-line endpoints, which are also their type names.
CLAUDE_CODE_PROVIDER = TYPE_CLAUDE_CODE
ANTIGRAVITY_PROVIDER = TYPE_ANTIGRAVITY

# 命令列類的端點類型；LLM 服務的端點清單不可用時，以端點 ID 對照這份清單
# The command-line endpoint types; used by ID when the service's endpoint list is unavailable.
_CLI_TYPES: frozenset[str] = frozenset({TYPE_CLAUDE_CODE, TYPE_ANTIGRAVITY, "codex"})


def is_cli_provider(provider: str | None) -> bool:
    """Return whether an endpoint runs a command-line tool (a subscription account, not an API key).

    回傳一個端點是不是跑命令列工具（訂閱帳號，不是 API 金鑰）。

    The endpoint's type comes from the LLM service's endpoint list. When the list is unavailable or does not
    name the endpoint, the ID itself is compared with the known command-line types (the built-in command-line
    endpoints use their type name as ID).

    端點的類型來自 LLM 服務的端點清單。清單不可用或沒有這個端點時，直接拿 ID 和已知的命令列類型比對（內建的
    命令列端點以類型名當 ID）。

    Args:
        provider: the endpoint ID or type; case and surrounding whitespace are ignored
            端點 ID 或類型；忽略大小寫與前後空白

    Returns:
        ``True`` if the endpoint is a command-line type
        端點是命令列類時為 ``True``
    """
    key = normalize_provider(provider)
    endpoint = get_endpoint(key) if key else None
    return (endpoint.type if endpoint is not None else key) in _CLI_TYPES


def create_llm_client(
    *,
    endpoint: str | None = None,
    model: str | None = None,
    effort: EffortArg = None,
) -> BaseLLMClient:
    """Create an LLM client (optionally naming an endpoint or overriding model / effort).

    建立 LLM 客戶端（可指定端點、覆寫模型 / 思考深度）。

    Nothing is sent to the LLM service here. Overrides apply only to the returned instance (request scope);
    settings and ``app.state.llm_client`` are not changed.

    這裡不會送任何東西給 LLM 服務。覆寫只作用在回傳的這個實例（請求範圍），不改 settings、不動
    ``app.state.llm_client``。

    Args:
        endpoint: the endpoint ID as the LLM service knows it; ``None`` uses the ``.env`` layer's
            ``LLM_PROVIDER``
            LLM 服務認得的端點 ID；None 用 ``.env`` 那一層的 ``LLM_PROVIDER``
        model: the model name; ``None`` uses the ``.env`` layer's ``LLM_MODEL_NAME``
            模型名；None 用 ``.env`` 那一層的 ``LLM_MODEL_NAME``
        effort: the thinking depth; ``None`` lets the service use the endpoint's default, ``OMIT_EFFORT`` means
            not sending one
            思考深度；None 交給服務用該端點的預設，``OMIT_EFFORT`` 表示不傳

    Returns:
        the client
        客戶端

    Raises:
        LLMServiceError: with kind ``CONFIG`` if no endpoint or no model can be decided (``LLM_PROVIDER`` or
            ``LLM_MODEL_NAME`` is empty and no override is given)
            若決定不出端點或模型（``LLM_PROVIDER`` 或 ``LLM_MODEL_NAME`` 是空的，又沒有覆寫），類型為 ``CONFIG``
    """
    endpoint_id = endpoint if endpoint is not None else normalize_provider(settings.LLM_PROVIDER)
    model_name = model if model is not None else (settings.LLM_MODEL_NAME or "")
    client = RemoteLLMClient(endpoint_id=endpoint_id, model=model_name, effort=effort)
    logger.debug("LLM 端點 = %s，模型 = %s（經 LLM 服務）。", client.provider, client.model_name)
    return client
