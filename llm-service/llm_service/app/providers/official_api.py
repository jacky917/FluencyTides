"""The official API addresses of the vendor SDKs, given to each SDK explicitly.

各家 SDK 的官方 API 位址，明確交給 SDK。

When no address is passed, each SDK reads one from the environment: ``anthropic`` reads ``ANTHROPIC_BASE_URL``,
``openai`` reads ``OPENAI_BASE_URL``, and ``google-genai`` reads ``GOOGLE_GEMINI_BASE_URL`` (and switches to
Vertex AI when ``GOOGLE_GENAI_USE_VERTEXAI`` or ``GOOGLE_GENAI_USE_ENTERPRISE`` is true). Those variables belong
to the host, not to this service: the Claude Code command line, a proxy or a developer shell may set them, and
the endpoint's API key would then be sent to whatever host they name. The clients for the vendors' own APIs
(``anthropic``, ``openai-native``, ``gemini-native``) therefore always pass the address below, so the endpoint's
settings in ``.env`` are the only thing that decides where its key goes. An endpoint that has to go through
another address is an ``openai`` endpoint with an explicit ``BASE_URL``.

沒有傳位址時，各家 SDK 會從環境變數讀：``anthropic`` 讀 ``ANTHROPIC_BASE_URL``，``openai`` 讀
``OPENAI_BASE_URL``，``google-genai`` 讀 ``GOOGLE_GEMINI_BASE_URL``（``GOOGLE_GENAI_USE_VERTEXAI`` 或
``GOOGLE_GENAI_USE_ENTERPRISE`` 為真時還會改走 Vertex AI）。這些變數屬於主機而不屬於本服務：Claude Code 命令列、
代理程式或開發用的 shell 都可能設定，端點的 API 金鑰就會被送到它們指的主機。所以各家官方 API 的客戶端
（``anthropic``、``openai-native``、``gemini-native``）一律傳入下面的位址，端點的金鑰送去哪裡只由 ``.env`` 裡
該端點的設定決定。要經過其他位址的端點，請用帶明確 ``BASE_URL`` 的 ``openai`` 類端點。
"""

from __future__ import annotations

from google import genai
from google.genai import types

ANTHROPIC_API_URL = "https://api.anthropic.com"
"""The Anthropic API's address. / Anthropic API 的位址。"""

OPENAI_API_URL = "https://api.openai.com/v1"
"""The OpenAI API's address. / OpenAI API 的位址。"""

GEMINI_API_URL = "https://generativelanguage.googleapis.com/"
"""The Gemini API's address (not Vertex AI). / Gemini API 的位址（不是 Vertex AI）。"""


def gemini_client(api_key: str) -> genai.Client:
    """Create a google-genai client bound to the Gemini API, whatever the environment says.

    建立固定連到 Gemini API 的 google-genai 客戶端，不受環境變數影響。

    Args:
        api_key: the endpoint's Gemini API key
            端點的 Gemini API 金鑰

    Returns:
        a client that uses the Gemini API (not Vertex AI) at :data:`GEMINI_API_URL`
        走 :data:`GEMINI_API_URL` 的 Gemini API（不是 Vertex AI）的客戶端

    Raises:
        Exception: whatever ``genai.Client`` raises when it cannot be created; the callers turn it into an
            ``LLMServiceError``
            ``genai.Client`` 建不出來時拋出的例外；由呼叫端轉成 ``LLMServiceError``
    """
    return genai.Client(api_key=api_key, vertexai=False, http_options=types.HttpOptions(base_url=GEMINI_API_URL))
