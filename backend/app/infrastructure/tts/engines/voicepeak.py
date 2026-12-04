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
  (contract §2.5, §2.6). For the same reason the read timeout defaults to 600 seconds, the minimum the contract
  recommends to cover the queue.
- Errors are classified by status code and, for a 422, by the structured ``loc`` of the validation error; the
  human-readable ``detail`` is shown and logged but never matched, because the contract does not keep its format stable
  (§2.2).

設計決策：
- 只重試根本沒送到的請求。服務會讓請求排隊而不是拒絕，而且每段失敗已在內部重試 3 次，所以讀取逾時或 5xx 之後重送
  只會多排一次合成（契約 §2.5、§2.6）。同樣的理由，讀取逾時預設 600 秒，是契約建議涵蓋排隊的最小值。
- 錯誤依狀態碼分類，422 另外看驗證錯誤的結構欄位 ``loc``；給人看的 ``detail`` 會顯示也會記 log，但不比對字串，
  因為契約不保證它的格式（§2.2）。
"""

import asyncio
import dataclasses
import logging
import re
from collections.abc import Sequence
from typing import Any, ClassVar, override

import httpx
from pydantic import Field, field_validator

from app.core.exceptions.failure_kind import FailureKind
from app.infrastructure.outbound.failure import RetryPolicy
from app.infrastructure.outbound.http import CONNECT_TIMEOUT, new_async_client
from app.infrastructure.tts.base import EngineSettings, Language, TTSAudio, TTSEngine, TTSVoice
from app.infrastructure.tts.errors import TTSEngineError

logger = logging.getLogger(__name__)

#: Seconds to wait for the voice list; it is served at once (no queue), so a slow answer means the service is stuck.
#: 角色清單最多等幾秒；它會立刻回應（不排隊），太慢就是服務卡住了。
_VOICES_TIMEOUT = 10.0

#: Margin added to the deadline so the one attempt that does arrive is never cut short by it.
#: 總時限多留的餘裕，避免真正送到的那一次被總時限切掉。
_DEADLINE_MARGIN = 3.0

#: Attempts of one synthesis, the first included, and the wait before the first retry (it doubles each time).
#: 一次合成最多嘗試幾次（含第一次），以及第一次重試前等幾秒（之後每次加倍）。
_ATTEMPTS = 3
_BASE_DELAY = 1.0

_JOB_ID = re.compile(r"job_id=([0-9a-fA-F-]{8,})")


class VoicePeakSettings(EngineSettings):
    """Settings of one VOICEPEAK engine (``TTS_ENGINES__VOICEPEAK__*``).

    一組 VOICEPEAK 引擎的設定（``TTS_ENGINES__VOICEPEAK__*``）。

    Attributes:
        BASE_URL: the service address, for example ``http://192.168.50.174:8000``
            服務位址，例如 ``http://192.168.50.174:8000``
        TIMEOUT: seconds to wait for one synthesis, queueing included; it is also the read, write and pool timeout of
            the HTTP client and decides the deadline of :meth:`VoicePeakEngine.retry_policy`
            等一次合成最多幾秒，包含排隊；也是 HTTP 客戶端的讀取、寫入與連線池逾時，並決定
            ``VoicePeakEngine.retry_policy`` 的總時限
        SPEED: the speaking speed, 0.5 to 2.0
            語速，0.5 到 2.0
    """

    BASE_URL: str
    TIMEOUT: float = Field(default=600.0, gt=0)
    SPEED: float = Field(default=1.0, ge=0.5, le=2.0)

    @field_validator("BASE_URL")
    @classmethod
    def _check_url(cls, value: str) -> str:
        """Require an ``http`` or ``https`` URL with a host, and drop the trailing slash.

        要求有主機名稱的 ``http`` 或 ``https`` 網址，去掉結尾的斜線。
        """
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise ValueError("要是 http:// 或 https:// 開頭的網址")
        try:
            host = httpx.URL(value).host
        except httpx.InvalidURL as error:
            raise ValueError(f"網址格式不對：{error}") from error
        if not host:
            raise ValueError("網址沒有主機名稱")
        return value


class VoicePeakEngine(TTSEngine):
    """VoicePeakService's simple synthesis; its voices read Japanese.

    VoicePeakService 的簡單合成；角色念日文。
    """

    SETTINGS: ClassVar[type[EngineSettings]] = VoicePeakSettings
    DEFAULT_LANGUAGES: ClassVar[frozenset[Language]] = frozenset({"JA"})
    DISPLAY_NAME: ClassVar[str] = "VOICEPEAK"

    settings: VoicePeakSettings

    def __init__(
        self, engine_id: str, settings: EngineSettings, *, http_client: httpx.AsyncClient | None = None
    ) -> None:
        """Create the engine; the HTTP client is created on first use.

        建立引擎；HTTP 客戶端在第一次使用時才建立。

        Args:
            engine_id: the ID in ``TTS_ENGINES`` (lowercase)
                在 ``TTS_ENGINES`` 裡的 ID（小寫）
            settings: a :class:`VoicePeakSettings`
                ``VoicePeakSettings`` 的實例
            http_client: the client to use instead of one from the shared factory (tests); the engine closes it in
                :meth:`aclose`
                取代共用工廠建立的客戶端（測試用）；引擎在 ``aclose`` 時關閉它

        Raises:
            TypeError: if ``settings`` is not a :class:`VoicePeakSettings`
                若 ``settings`` 不是 ``VoicePeakSettings``
        """
        super().__init__(engine_id, settings)
        self._client: httpx.AsyncClient | None = http_client
        self._voices: tuple[TTSVoice, ...] | None = None
        self._voices_lock = asyncio.Lock()

    @override
    def retry_policy(self) -> RetryPolicy:
        # The deadline is the read timeout of the one attempt that does arrive, plus the failed connection attempts
        # and the backoff before it.
        # 總時限是真正送到的那一次的讀取逾時，加上它之前連不上的幾次與退避。
        policy = RetryPolicy(attempts=_ATTEMPTS, base_delay=_BASE_DELAY, retry_on=frozenset({FailureKind.UNREACHABLE}))
        retries = range(_ATTEMPTS - 1)
        backoff = sum(min(_BASE_DELAY * 2**i, policy.max_delay) for i in retries)
        deadline = self.settings.TIMEOUT + len(retries) * CONNECT_TIMEOUT + backoff + _DEADLINE_MARGIN
        return dataclasses.replace(policy, deadline=deadline)

    def _http(self) -> httpx.AsyncClient:
        """Return the client, creating it with the shared factory on first use.

        回傳客戶端；第一次使用時用共用工廠建立。
        """
        if self._client is None:
            self._client = new_async_client(timeout=self.settings.TIMEOUT)
        return self._client

    @override
    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def forget_voices(self) -> None:
        """Drop the cached voice list, so the next call fetches it again.

        丟掉快取的角色清單，下次會重新取。
        """
        self._voices = None

    @override
    async def list_voices(self) -> Sequence[TTSVoice]:
        voices = self._voices
        if voices is not None:
            return voices
        async with self._voices_lock:
            if self._voices is None:
                self._voices = await self._fetch_voices()
            return self._voices

    async def _fetch_voices(self) -> tuple[TTSVoice, ...]:
        """Fetch the voices from the service; a failure or an empty list is not cached.

        向服務取角色；失敗或空的清單都不快取。
        """
        response = await self._send(
            "GET", "/v1/voicepeak/voices", timeout=httpx.Timeout(_VOICES_TIMEOUT, connect=CONNECT_TIMEOUT)
        )
        try:
            entries = response.json()["voices"]
            voices = tuple(self.voice(str(entry["id"]), str(entry.get("name") or entry["id"])) for entry in entries)
        except (ValueError, KeyError, TypeError) as error:
            logger.warning("TTS 引擎 %s 的角色清單格式看不懂：%r", self.engine_id, response.text[:300], exc_info=True)
            raise self._error(FailureKind.UPSTREAM, f"語音服務（{self.label}）的角色清單格式看不懂") from error
        if not voices:
            # Seen while the service is still starting; caching it would hide every voice until a restart.
            # 服務啟動到一半時會這樣；快取起來的話，到重啟前所有角色都不見。
            logger.warning("TTS 引擎 %s 回了空的角色清單", self.engine_id)
            raise self._error(FailureKind.UPSTREAM, f"語音服務（{self.label}）回了空的角色清單，可能還在啟動，稍後再試")
        return voices

    @override
    async def synthesize(self, text: str, voice_id: str, language: Language) -> TTSAudio:
        response = await self._send(
            "POST",
            "/v1/audio/speech",
            json={"input": text, "voice": voice_id, "speed": self.settings.SPEED, "response_format": "wav"},
            timeout=httpx.Timeout(self.settings.TIMEOUT, connect=CONNECT_TIMEOUT),
        )
        data = response.content
        # A wav starts with "RIFF....WAVE"; anything else (an HTML error page from a proxy, an empty body) is the
        # service's fault, not the text's.
        # wav 以 "RIFF....WAVE" 開頭；其他內容（代理回的 HTML 錯誤頁、空的內容）是服務的問題，不是文字的問題。
        if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
            logger.warning("TTS 引擎 %s 合成回的不是 wav（%d bytes）：%r", self.engine_id, len(data), data[:80])
            raise self._error(FailureKind.UPSTREAM, f"語音服務（{self.label}）回傳的不是 wav 音檔")
        return TTSAudio(data=data, format="wav")

    async def _send(self, method: str, path: str, *, timeout: httpx.Timeout, **kwargs: Any) -> httpx.Response:
        """Send one request with its own timeout and turn every failure into a classified error.

        以這個請求自己的逾時送出，把所有失敗轉成分類好的錯誤。

        The timeout is given per request rather than taken from the client, so that the voice list and a synthesis
        wait as long as each needs whatever client is used.

        逾時是每個請求自己給的，不用客戶端的預設，這樣不管用哪個客戶端，角色清單與合成都各等該等的時間。
        """
        try:
            response = await self._http().request(method, self.settings.BASE_URL + path, timeout=timeout, **kwargs)
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            raise self._error(
                FailureKind.UNREACHABLE, f"連不上語音服務（{self.label}），可能沒開機"
            ) from error
        except httpx.PoolTimeout as error:
            # Every pooled connection is busy: the request was never sent, but resending into the same full pool
            # would not help either.
            # 連線池的連線都在用：請求還沒送出，但再送也是排進同一個滿的連線池。
            raise self._error(
                FailureKind.UPSTREAM, f"後端同時連到語音服務（{self.label}）的請求太多，稍後再試"
            ) from error
        except httpx.TimeoutException as error:
            limit = timeout.read
            raise self._error(
                FailureKind.TIMEOUT,
                f"語音服務（{self.label}）超過 {limit:g} 秒沒有回應，可能正在排隊，請過一兩分鐘再試",
            ) from error
        except (httpx.InvalidURL, httpx.UnsupportedProtocol) as error:
            raise self._error(FailureKind.CONFIG, f"語音服務（{self.label}）的網址設定有誤") from error
        except httpx.HTTPError as error:
            raise self._error(
                FailureKind.UPSTREAM, f"和語音服務（{self.label}）的連線中斷（{type(error).__name__}），稍後再試"
            ) from error
        if response.is_success:
            return response
        raise self._status_error(method, path, response)

    def _status_error(self, method: str, path: str, response: httpx.Response) -> TTSEngineError:
        """Classify a non-2xx response by its status code (and, for a 422, by the field it points at).

        依狀態碼分類非 2xx 的回應（422 另外看它指到哪個欄位）。
        """
        status = response.status_code
        detail = _detail(response)
        field = _invalid_field(response) if status == 422 else None
        if status == 400 or (status == 422 and field in (None, "input")):
            kind, message = FailureKind.REJECTED, f"這段文字念不了：{detail}" if detail else "這段文字念不了"
        elif status == 422 and field == "voice":
            # The cached voice list is out of date (the service was upgraded); fetch it again next time.
            # 快取的角色清單過時了（服務升級過）；下次重新取。
            self.forget_voices()
            kind, message = FailureKind.CONFIG, f"這個角色已經不在語音服務（{self.label}）上，請重新選擇角色"
        elif status in (401, 403, 404, 422):
            kind, message = FailureKind.CONFIG, f"語音服務（{self.label}）的設定有誤（HTTP {status}）：{detail}"
        elif status == 429:
            kind, message = FailureKind.RATE_LIMITED, f"語音服務（{self.label}）太忙，稍後再試"
        else:
            job = _JOB_ID.search(detail)
            reference = f"（job_id={job.group(1)}）" if job else ""
            kind = FailureKind.UPSTREAM
            message = f"語音服務（{self.label}）出錯（HTTP {status}），稍後再試{reference}"
        level = logging.ERROR if kind is FailureKind.CONFIG else logging.WARNING
        logger.log(level, "TTS 引擎 %s %s %s → HTTP %s（%s）：%s", self.engine_id, method, path, status, kind, detail)
        return self._error(kind, message)

    def _error(self, kind: FailureKind, message: str) -> TTSEngineError:
        """Build an error that names this engine.

        建立標明這個引擎的錯誤。
        """
        return TTSEngineError(message, kind=kind, engine_id=self.engine_id)


def _json(response: httpx.Response) -> Any:
    """Return the response body as JSON, or ``None`` when it is not JSON.

    回傳回應內容的 JSON；不是 JSON 時回傳 ``None``。
    """
    try:
        return response.json()
    except ValueError:
        return None


def _detail(response: httpx.Response) -> str:
    """Return the service's human-readable ``detail``, shortened; blank if there is none.

    回傳服務給人看的 ``detail``（截短）；沒有就是空字串。

    A 422 has a list of validation errors; their ``msg`` values are joined.

    422 的內容是驗證錯誤的串列，把各項的 ``msg`` 串起來。
    """
    body = _json(response)
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, list):
        detail = "；".join(str(item.get("msg", item)) if isinstance(item, dict) else str(item) for item in detail)
    text = str(detail or "").strip()
    return text if len(text) <= 200 else text[:200] + "…"


def _invalid_field(response: httpx.Response) -> str | None:
    """Return the body field a 422 points at (``loc`` is ``["body", <field>, …]``), or ``None``.

    回傳 422 指到的 body 欄位（``loc`` 是 ``["body", <欄位>, …]``）；沒有就回傳 ``None``。
    """
    body = _json(response)
    items = body.get("detail") if isinstance(body, dict) else None
    if not isinstance(items, list):
        return None
    for item in items:
        loc = item.get("loc") if isinstance(item, dict) else None
        if isinstance(loc, list) and len(loc) >= 2 and loc[0] == "body":
            return str(loc[1])
    return None


#: The engine class this module provides (the registry looks for this name).
#: 這個模組提供的引擎類別（registry 找的就是這個名字）。
ENGINE = VoicePeakEngine
