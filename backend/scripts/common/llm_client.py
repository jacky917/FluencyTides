"""The LLM client for scripts that generate on this machine.

在本機生成的腳本用的 LLM 客戶端。

Scripts that call the model themselves (instead of calling the backend's API) go through the LLM service like the
backend does: this machine's ``.env`` names the service (``LLM_SERVICE_URL``, ``LLM_SERVICE_API_KEY``) and the
endpoint and model to ask for (``LLM_PROVIDER``, ``LLM_MODEL_NAME``). The backend's ``/setconfig`` route settings
(DB) do not apply to these scripts.

自己呼叫模型的腳本（不是呼叫後端 API 的那些）和後端一樣經由 LLM 服務：本機的 ``.env`` 指出服務在哪裡
（``LLM_SERVICE_URL``、``LLM_SERVICE_API_KEY``），以及要用的端點與模型（``LLM_PROVIDER``、``LLM_MODEL_NAME``）。
後端 ``/setconfig``（DB）的用途設定對這些腳本無效。
"""

import logging

from app.infrastructure.llm import catalog
from app.infrastructure.llm.base import BaseLLMClient
from app.infrastructure.llm.factory import create_llm_client

logger = logging.getLogger(__name__)


async def create_script_llm_client() -> BaseLLMClient:
    """Fetch the LLM service's endpoint list, then build the client of this machine's ``.env`` layer.

    先抓 LLM 服務的端點清單，再依本機 ``.env`` 那一層建立客戶端。

    The endpoint list is what the client's ``model_label`` is computed from (the prefix, the model-name prefix to
    strip, the default effort); scripts record that label before the first answer comes back. When the list
    cannot be fetched a warning is logged and the client is still returned: its label then follows the plain rule
    ``(endpoint)model``, and each answer carries the label the service really used.

    客戶端的 ``model_label`` 是依端點清單算的（前綴、要從模型名去掉的前綴、預設 effort）；腳本在第一個回答回來
    之前就會記下這個標籤。抓不到清單時記一則警告、照樣回傳客戶端：這時標籤依單純的 ``(端點)模型``，而每個回答
    都帶著服務實際用的標籤。

    Returns:
        the client
        客戶端

    Raises:
        LLMServiceError: with kind ``CONFIG`` if ``LLM_PROVIDER`` or ``LLM_MODEL_NAME`` is empty
            若 ``LLM_PROVIDER`` 或 ``LLM_MODEL_NAME`` 是空的，類型為 ``CONFIG``
    """
    if await catalog.refresh(force=True) is None:
        logger.warning(
            "⚠️ 抓不到 LLM 服務的端點清單（%s）；模型標籤先依單純的規則顯示，生成時若仍連不上服務會直接失敗。"
            "請檢查本機 .env 的 LLM_SERVICE_URL 與 LLM_SERVICE_API_KEY。",
            catalog.last_error(),
        )
    return create_llm_client()
