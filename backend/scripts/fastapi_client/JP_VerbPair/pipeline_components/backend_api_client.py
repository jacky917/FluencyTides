"""後端管線 API 呼叫器。

Backend pipeline API caller: sends HTTP requests to the FastAPI card
generation endpoint, resending with tenacity-based backoff when the backend
could not be reached or answered with a gateway error that may pass.

專責發送 HTTP 請求至 FastAPI 的卡片生成端點；連不上後端、或後端回了可能會過去的閘道類錯誤時，
用 tenacity 退避後重送。

The backend already retries its own calls to the LLM and to Anki. This outer layer is for a longer time scale
(seconds to tens of seconds) and resends only what can still succeed: see ``_should_retry_error``.

後端對 LLM、Anki 的呼叫自己已經會重試。這一層是更長的時間尺度（幾秒到幾十秒），而且只重送還有機會成功的請求：
見 ``_should_retry_error``。
"""

import logging
import httpx
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception

from scripts.common.backend_errors import worth_resending

#: How long to wait for the connection to the backend to open, in seconds. There is no limit on waiting for the
#: reply: a generation can take minutes.
#: 等後端連線建立的秒數。等回應沒有上限：一次生成可能要幾分鐘。
_CONNECT_TIMEOUT = 10.0

logger = logging.getLogger(__name__)

def _should_retry_error(exception: Exception) -> bool:
    """自訂判斷是否該重試的邏輯。

    Custom retry predicate. Resend when the request never reached the backend, or when the backend answered
    502/503/504 without saying that trying again cannot help. Other timeouts are not resent: the request creates
    cards and the backend may still be working on it, so resending would generate once more.

    - 連不上後端（連線被拒、連線逾時）：請求沒送到，重送安全
    - HTTP 502／503／504：重送，除非後端明說再試也沒用（``retryable: false``：額度用完、設定有誤、內容被拒、
      寫入的結果不確定）
    - 其他逾時不重送：這個請求會建卡，後端可能還在處理，重送會多生成一次

    Args:
        exception: 待判斷的例外。The exception to evaluate.

    Returns:
        bool: 是否應重試。Whether the call should be retried.
    """
    if isinstance(exception, (httpx.ConnectError, httpx.ConnectTimeout)):
        return True
    if isinstance(exception, httpx.HTTPStatusError):
        return worth_resending(exception.response)
    return False

class BackendAPIClient:
    """後端卡片生成 API 的薄封裝（含退避重試）。

    Thin wrapper around the backend card-generation API with backoff retry.
    """

    def __init__(self, api_url: str, headers: dict | None = None):
        """初始化呼叫器。

        Initialize the client.

        Args:
            api_url: 生成端點完整 URL。Full URL of the generation endpoint.
            headers: 附加 HTTP 標頭（如 CF Access）。Extra HTTP headers.
        """
        self.api_url = api_url
        self.headers = headers or {}

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=4, max=15),
        retry=retry_if_exception(_should_retry_error),
        before_sleep=lambda retry_state: logger.warning(
            f"⚠️ API 呼叫失敗，準備進行第 {retry_state.attempt_number} 次重試... "
            f"原因: {retry_state.outcome.exception()}"
        )
    )
    async def invoke_generation_pipeline(self, payload: dict) -> dict:
        """觸發後端的卡片生成管線。

        Invoke the backend card-generation pipeline.

        Args:
            payload: 送給 /api/v1/verb-pair/generate-child-cards 的請求主體。
                Request body for the generation endpoint.

        Returns:
            dict: API 的 json 回應。The API's JSON response.
        """
        logger.info(f"🚀 準備發送 Payload 至 FastAPI 後端管線 ({self.api_url})...")
        
        # 等回應不設上限（LLM 生成可能需要數分鐘）；連線逾時要設，後端沒開才不會一直卡著
        timeout = httpx.Timeout(None, connect=_CONNECT_TIMEOUT)
        async with httpx.AsyncClient(headers=self.headers, timeout=timeout) as client:
            response = await client.post(self.api_url, json=payload)
            
            # 如果發生 4xx 或 5xx 錯誤，這會拋出 httpx.HTTPStatusError
            response.raise_for_status()
            
            logger.info("✅ API 請求處理成功！")
            return response.json()
