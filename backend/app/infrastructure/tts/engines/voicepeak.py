"""The VOICEPEAK engine: VoicePeakService's simple synthesis over HTTP.

VOICEPEAK 引擎：透過 HTTP 使用 VoicePeakService 的簡單合成。

Uses two endpoints of the service contract (``VoicePeakService/voicepeak_service/docs/design/api_reference.md``):
``GET /v1/voicepeak/voices`` for the voices (cached; it only changes when the service is upgraded) and
``POST /v1/audio/speech``, which answers with a wav. Emotions and fine-tuning jobs are not used (plan D6).

使用服務契約裡的兩個端點：``GET /v1/voicepeak/voices`` 取角色（會快取，只有服務升級才會變），以及回傳 wav 的
``POST /v1/audio/speech``。不使用情緒與細調 job（計畫書 D6）。

Design decisions:
- Only a request that never arrived is retried. The service queues requests instead of refusing them and already
  retries each failed segment 3 times, so resending after a read timeout or a 5xx would only queue another synthesis
  (contract §2.5, §2.6).
- Errors are classified by status code only; the ``detail`` text is shown to the user but never matched, because the
  contract does not keep its format stable (§2.2).

設計決策：
- 只重試根本沒送到的請求。服務會讓請求排隊而不是拒絕，而且每段失敗已在內部重試 3 次，所以讀取逾時或 5xx 之後重送
  只會多排一次合成（契約 §2.5、§2.6）。
- 錯誤只依狀態碼分類；``detail`` 會顯示給使用者，但不比對字串，因為契約不保證它的格式（§2.2）。
"""

import asyncio
import logging
from typing import ClassVar, override

import httpx
from pydantic import Field, field_validator

from app.infrastructure.tts.base import EngineSettings, RetryPolicy, TTSAudio, TTSEngine, TTSVoice
from app.infrastructure.tts.errors import TTSEngineError, TTSFailureKind

logger = logging.getLogger(__name__)

#: Seconds to wait for the connection itself; the VM is on the LAN, so a few seconds tell it is off.
#: 建立連線最多等幾秒；VM 在區網內，幾秒連不上就是沒開。
_CONNECT_TIMEOUT = 5.0


class VoicePeakSettings(EngineSettings):
    """Settings of one VOICEPEAK engine (``TTS_ENGINES__VOICEPEAK__*``).

    一組 VOICEPEAK 引擎的設定（``TTS_ENGINES__VOICEPEAK__*``）。

    Attributes:
        BASE_URL: the service address, for example ``http://192.168.50.174:8000``
            服務位址，例如 ``http://192.168.50.174:8000``
        TIMEOUT: seconds to wait for one synthesis, queueing included
            等一次合成最多幾秒，包含排隊
        SPEED: the speaking speed, 0.5 to 2.0
            語速，0.5 到 2.0
    """

    BASE_URL: str
    TIMEOUT: float = Field(default=300.0, gt=0)
    SPEED: float = Field(default=1.0, ge=0.5, le=2.0)

    @field_validator("BASE_URL")
    @classmethod
    def _check_url(cls, value: str) -> str:
        """Require an ``http`` or ``https`` URL and drop the trailing slash.

        要求 ``http`` 或 ``https`` 網址，去掉結尾的斜線。
        """
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise ValueError("要是 http:// 或 https:// 開頭的網址")
        return value


class VoicePeakEngine(TTSEngine):
    """VoicePeakService's simple synthesis; its voices read Japanese.

    VoicePeakService 的簡單合成；角色念日文。
    """

    SETTINGS: ClassVar[type[EngineSettings]] = VoicePeakSettings
    DEFAULT_LANGUAGES: ClassVar[frozenset[str]] = frozenset({"JA"})
    DISPLAY_NAME: ClassVar[str] = "VOICEPEAK"

    settings: VoicePeakSettings

    def __init__(
        self, engine_id: str, settings: EngineSettings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        """Create the engine; the HTTP client is created on first use.

        建立引擎；HTTP 客戶端在第一次使用時才建立。

        Args:
            engine_id: the ID in ``TTS_ENGINES`` (lowercase)
                在 ``TTS_ENGINES`` 裡的 ID（小寫）
            settings: a :class:`VoicePeakSettings`
                ``VoicePeakSettings`` 的實例
            transport: the transport to use instead of the network (tests)
                取代網路的 transport（測試用）
        """
        super().__init__(engine_id, settings)
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._voices: list[TTSVoice] | None = None
        self._voices_lock = asyncio.Lock()

    @override
    def retry_policy(self) -> RetryPolicy:
        return RetryPolicy(retry_on=frozenset({TTSFailureKind.UNREACHABLE}), max_retries=2, base_delay=1.0)

    @property
    @override
    def deadline(self) -> float:
        # The read timeout of the one attempt that does arrive, plus the short failed connection attempts and their
        # backoff before it.
        # 真正送到的那一次的讀取逾時，加上它之前幾次很快就失敗的連線與退避。
        return self.settings.TIMEOUT + 3 * _CONNECT_TIMEOUT + 3.0

    def _http(self) -> httpx.AsyncClient:
        """Return the shared client, creating it on first use.

        回傳共用的客戶端，第一次使用時建立。
        """
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.settings.BASE_URL,
                timeout=httpx.Timeout(self.settings.TIMEOUT, connect=_CONNECT_TIMEOUT),
                # Retrying is decided by the policy above, never by the transport.
                # 要不要重試由上面的政策決定，transport 不重試。
                transport=self._transport or httpx.AsyncHTTPTransport(retries=0),
            )
        return self._client

    @override
    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @override
    async def list_voices(self) -> list[TTSVoice]:
        if self._voices is not None:
            return self._voices
        async with self._voices_lock:
            if self._voices is None:
                self._voices = await self._fetch_voices()
        return self._voices

    async def _fetch_voices(self) -> list[TTSVoice]:
        """Fetch the voices from the service; a failure is not cached.

        向服務取角色；失敗不會被快取。
        """
        response = await self._send("GET", "/v1/voicepeak/voices")
        try:
            entries = response.json()["voices"]
            voices = [
                TTSVoice(
                    engine_id=self.engine_id,
                    voice_id=str(entry["id"]),
                    name=str(entry.get("name") or entry["id"]),
                    languages=self.languages,
                )
                for entry in entries
            ]
        except (ValueError, KeyError, TypeError) as error:
            raise self._error(TTSFailureKind.UPSTREAM, f"角色清單的格式看不懂（{type(error).__name__}）") from error
        return voices

    @override
    async def synthesize(self, text: str, voice_id: str, language: str) -> TTSAudio:
        response = await self._send(
            "POST",
            "/v1/audio/speech",
            json={"input": text, "voice": voice_id, "speed": self.settings.SPEED, "response_format": "wav"},
        )
        data = response.content
        # A wav starts with "RIFF....WAVE"; anything else (an HTML error page from a proxy, an empty body) is the
        # service's fault, not the text's.
        # wav 以 "RIFF....WAVE" 開頭；其他內容（代理回的 HTML 錯誤頁、空的內容）是服務的問題，不是文字的問題。
        if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
            raise self._error(TTSFailureKind.UPSTREAM, "語音服務回傳的不是 wav 音檔")
        return TTSAudio(data=data, format="wav")

    async def _send(self, method: str, path: str, **kwargs: object) -> httpx.Response:
        """Send one request and turn every failure into a classified error.

        送出一個請求，把所有失敗轉成分類好的錯誤。
        """
        try:
            response = await self._http().request(method, path, **kwargs)  # type: ignore[arg-type]
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as error:
            raise self._error(
                TTSFailureKind.UNREACHABLE, f"連不上語音服務（{self.label}），可能沒開機"
            ) from error
        except httpx.TimeoutException as error:
            raise self._error(
                TTSFailureKind.TIMEOUT,
                f"語音服務（{self.label}）超過 {self.settings.TIMEOUT:g} 秒沒有回應，可能正在排隊，稍後再試",
            ) from error
        except (httpx.InvalidURL, httpx.UnsupportedProtocol) as error:
            raise self._error(TTSFailureKind.CONFIG, f"語音服務（{self.label}）的網址設定有誤") from error
        except httpx.HTTPError as error:
            raise self._error(
                TTSFailureKind.UPSTREAM, f"和語音服務（{self.label}）的連線中斷（{type(error).__name__}），稍後再試"
            ) from error
        if response.is_success:
            return response
        raise self._status_error(response)

    def _status_error(self, response: httpx.Response) -> TTSEngineError:
        """Classify a non-2xx response by its status code.

        依狀態碼分類非 2xx 的回應。
        """
        status = response.status_code
        detail = _detail(response)
        if status in (400, 422):
            return self._error(TTSFailureKind.REJECTED, f"這段文字念不了：{detail}" if detail else "這段文字念不了")
        if status in (401, 403, 404):
            return self._error(TTSFailureKind.CONFIG, f"語音服務（{self.label}）的設定有誤（HTTP {status}）")
        if status == 429:
            return self._error(TTSFailureKind.RATE_LIMITED, f"語音服務（{self.label}）太忙，稍後再試")
        logger.warning("VOICEPEAK 合成失敗：HTTP %s %s", status, detail)
        return self._error(TTSFailureKind.UPSTREAM, f"語音服務（{self.label}）出錯（HTTP {status}），稍後再試")

    def _error(self, kind: TTSFailureKind, message: str) -> TTSEngineError:
        """Build an error that names this engine.

        建立標明這個引擎的錯誤。
        """
        return TTSEngineError(kind, message, engine_id=self.engine_id)


def _detail(response: httpx.Response) -> str:
    """Return the service's human-readable ``detail``, shortened; blank if there is none.

    回傳服務給人看的 ``detail``（截短）；沒有就是空字串。

    A 422 has a list of validation errors; their ``msg`` values are joined.

    422 的內容是驗證錯誤的串列，把各項的 ``msg`` 串起來。
    """
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        return ""
    if isinstance(detail, list):
        detail = "；".join(str(item.get("msg", item)) if isinstance(item, dict) else str(item) for item in detail)
    text = str(detail or "").strip()
    return text if len(text) <= 200 else text[:200] + "…"


#: The engine class this module provides (the registry looks for this name).
#: 這個模組提供的引擎類別（registry 找的就是這個名字）。
ENGINE = VoicePeakEngine
