"""The VOICEPEAK engine: VoicePeakService over HTTP, with simple synthesis and fine-tuned jobs.

VOICEPEAK 引擎：透過 HTTP 使用 VoicePeakService，有簡單合成與細調 job 兩條路徑。

Uses these endpoints of the service contract (``VoicePeakService/voicepeak_service/docs/design/api_reference.md``):
``GET /v1/voicepeak/voices`` for the voices, their emotions and the parameter ranges (cached; it only changes when
the service is upgraded); ``POST /v1/audio/speech``, which answers with a wav, for the default reading; and
``POST /v1/voicepeak/jobs`` with polling of ``GET /v1/voicepeak/jobs/{id}`` and ``GET …/audio`` for a reading style
(emotions, speed, pitch, pause and volume per sentence, plan ``tts_emotion_FEAT_2026-12-06.md`` §4.1.2–4.1.4).

使用服務契約裡的這些端點：``GET /v1/voicepeak/voices`` 取角色、各角色的情緒與參數範圍（會快取，只有服務升級才會
變）；預設念法用回傳 wav 的 ``POST /v1/audio/speech``；有念法（每句的情緒、語速、音高、停頓與音量，計畫書
``tts_emotion_FEAT_2026-12-06.md`` §4.1.2–4.1.4）時用 ``POST /v1/voicepeak/jobs``，再輪詢
``GET /v1/voicepeak/jobs/{id}`` 與 ``GET …/audio``。

Design decisions:
- Only a request that never arrived is retried. The service queues requests instead of refusing them and already
  retries each failed segment 3 times, so resending after a read timeout or a 5xx would only queue another synthesis
  (contract §2.5, §2.6). For the same reason the read timeout defaults to 600 seconds, the minimum the contract
  recommends to cover the queue.
- Submitting a job is not idempotent: once it may have arrived, a failure is ``OUTCOME_UNKNOWN``, and nothing after
  it (polling, downloading) is ever classified as ``UNREACHABLE``, so the retry layer can never submit it twice.
- Errors are classified by status code and, for a 422, by the structured ``loc`` of the validation error; the
  human-readable ``detail`` is shown and logged but never matched, because the contract does not keep its format stable
  (§2.2).

設計決策：
- 只重試根本沒送到的請求。服務會讓請求排隊而不是拒絕，而且每段失敗已在內部重試 3 次，所以讀取逾時或 5xx 之後重送
  只會多排一次合成（契約 §2.5、§2.6）。同樣的理由，讀取逾時預設 600 秒，是契約建議涵蓋排隊的最小值。
- 送出 job 不是冪等的：一旦可能已經送到，失敗就是 ``OUTCOME_UNKNOWN``；之後的輪詢、下載也絕不分類成
  ``UNREACHABLE``，重試層因此不可能把它送兩次。
- 錯誤依狀態碼分類，422 另外看驗證錯誤的結構欄位 ``loc``；給人看的 ``detail`` 會顯示也會記 log，但不比對字串，
  因為契約不保證它的格式（§2.2）。
"""

import asyncio
import dataclasses
import logging
import math
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, ClassVar, override

import httpx
from pydantic import Field, field_validator

from app.core.exceptions.failure_kind import FailureKind
from app.infrastructure.outbound.failure import RetryPolicy
from app.infrastructure.outbound.http import CONNECT_TIMEOUT, new_async_client
from app.infrastructure.tts.base import (
    EngineSettings,
    Language,
    OnProgress,
    TTSAudio,
    TTSEngine,
    TTSProgress,
    TTSStyle,
    TTSVoice,
)
from app.infrastructure.tts.errors import TTSEngineError
from app.infrastructure.tts.sentences import break_after, join_sentences

logger = logging.getLogger(__name__)

#: Seconds to wait for the voice list; it is served at once (no queue), so a slow answer means the service is stuck.
#: 角色清單最多等幾秒；它會立刻回應（不排隊），太慢就是服務卡住了。
_VOICES_TIMEOUT = 10.0

# The read timeouts of the requests around a job; none of them queues (submitting answers 202 at once). Together
# with JOB_TIMEOUT they make the deadline of a job (retry_policy), which has to stay under the web's 700 seconds
# with room for the mp3 conversion after it (690 seconds with the defaults).
# job 相關請求的讀取逾時；它們都不排隊（送出 job 會立刻回 202）。它們和 JOB_TIMEOUT 一起決定 job 的總時限
# （retry_policy），總時限要在網頁的 700 秒之內，並留時間給之後的轉 mp3（預設值下是 690 秒）。
#: Seconds to wait for the answer to submitting a job.
#: 送出 job 最多等幾秒。
_JOB_SUBMIT_TIMEOUT = 20.0
#: Seconds to wait for one status poll.
#: 查一次狀態最多等幾秒。
_POLL_TIMEOUT = 10.0
#: Seconds to wait for a finished job's audio (a wav of about a megabyte).
#: 取完成的 job 的音檔最多等幾秒（約 1 MB 的 wav）。
_DOWNLOAD_TIMEOUT = 10.0
#: How many times a finished job's audio is fetched before giving up (a GET may be repeated while the audio is kept).
#: 完成的 job 的音檔最多取幾次（音檔保留期間 GET 可以重複）。
_DOWNLOAD_ATTEMPTS = 2
#: Seconds between two download attempts.
#: 兩次下載之間等幾秒。
_DOWNLOAD_PAUSE = 1.0
#: The statuses of a job that is still waiting or running (contract §3.7); anything else unknown is an error.
#: 還在排隊或處理中的 job 狀態（契約 §3.7）；其他不認得的狀態都算錯誤。
_PENDING_STATUSES = frozenset({"queued", "processing"})

#: Polls in a row that may fail (connection, a status other than 200 or 404, an unreadable body) before giving up
#: on a job; a 404 gives up at once, because the service no longer knows the job.
#: 連續幾次輪詢失敗（連線、200 與 404 以外的狀態碼、看不懂的內容）才放棄這個 job；404 代表服務已經不認得這個 job，
#: 會立刻放棄。
_POLL_FAILURES = 5

#: Margin added to the deadline so the one attempt that does arrive is never cut short by it.
#: 總時限多留的餘裕，避免真正送到的那一次被總時限切掉。
_DEADLINE_MARGIN = 3.0

#: Attempts of one synthesis, the first included, and the wait before the first retry (it doubles each time).
#: 一次合成最多嘗試幾次（含第一次），以及第一次重試前等幾秒（之後每次加倍）。
_ATTEMPTS = 3
_BASE_DELAY = 1.0

_SPEECH_PATH = "/v1/audio/speech"
_JOBS_PATH = "/v1/voicepeak/jobs"

_JOB_ID = re.compile(r"job_id=([0-9a-fA-F-]{8,})")

#: The step a failed job stopped at: ``[read_spec] …``.
#: 失敗的 job 停在哪一步：``[read_spec] …``。
_FAILED_STEP = re.compile(r"^\s*\[(\w+)\]")

#: Steps the contract (§3.7) counts as the request's fault: they are reported as REJECTED and never retried
#: automatically. ``save`` can also fail on a passing GUI hiccup of the service (contract §5.3), so the message
#: leaves the choice to the user instead of blaming the style.
#: 契約（§3.7）算成請求本身有問題的步驟：回報為 REJECTED，不會自動重試。``save`` 也可能因為服務的 GUI 一時卡住而
#: 失敗（契約 §5.3），所以訊息讓使用者自己選，不歸咎於念法。
_REQUEST_STEPS = frozenset({"read_spec", "patch", "save", "verify"})

#: The block parameters a style sets, in display order.
#: 念法設定的區塊參數，依顯示順序。
_PARAMETERS = ("speed", "pitch", "pause", "volume")

#: The step each value is rounded to.
#: 每種數值四捨五入到的刻度。
_STEPS: Mapping[str, float] = MappingProxyType({"speed": 0.05, "pitch": 10.0, "pause": 0.05, "volume": 0.05})
_EMOTION_STEP = 0.05

#: Japanese names shown for emotions and parameters (the engine's own language, plan D9); the emotion names are
#: guessed from VOICEPEAK's romanized IDs. An ID not listed is shown as is.
#: 情緒與參數顯示的日文名稱（引擎的原文語言，計畫書 D9）；情緒名由 VOICEPEAK 的羅馬拼音 ID 推測。表裡沒有的 ID 照原樣
#: 顯示。
_LABELS: Mapping[str, str] = MappingProxyType({
    "happy": "喜び",
    "angry": "怒り",
    "sad": "悲しみ",
    "teary": "涙声",
    "genki": "元気",
    "sasayaki": "ささやき",
    "tsukkomi": "ツッコミ",
    "amayakashi": "甘やかし",
    "sekkyou": "説教",
    "ochoushimono": "お調子者",
    "speed": "話速",
    "pitch": "ピッチ",
    "pause": "ポーズ",
    "volume": "音量",
})


def label_of(item_id: str) -> str:
    """Return the Japanese name shown for an emotion or parameter ID, or the ID itself when it has none.

    回傳情緒或參數 ID 顯示的日文名稱；沒有對應名稱時回傳 ID 本身。

    Args:
        item_id: the emotion or parameter ID, for example ``"tsukkomi"``
            情緒或參數的 ID，例如 ``"tsukkomi"``

    Returns:
        the name to show
        要顯示的名稱
    """
    return _LABELS.get(item_id, item_id)


@dataclass(frozen=True)
class _Range:
    """A numeric range with the value that means "not adjusted".

    一個數值範圍，以及代表「不調整」的值。
    """

    min: float
    max: float
    default: float

    def clamp(self, value: float) -> float:
        """Return ``value`` moved into this range.

        回傳移到這個範圍內的 ``value``。
        """
        return min(max(value, self.min), self.max)

    def __contains__(self, value: object) -> bool:
        """Tell whether a finite number (not a ``bool``) lies in this range, ends included.

        判斷一個有限的數字（不含 ``bool``）是否在這個範圍內（含端點）。
        """
        return _is_number(value) and self.min <= value <= self.max  # type: ignore[operator]


#: The contract's ranges (§3.4), used when the service's catalog does not give them.
#: 契約的範圍（§3.4）；服務的角色清單沒給時使用。
_CONTRACT_RANGES: Mapping[str, _Range] = MappingProxyType({
    "speed": _Range(0.5, 2.0, 1.0),
    "pitch": _Range(-300.0, 300.0, 0.0),
    "pause": _Range(0.5, 2.0, 1.0),
    "volume": _Range(0.0, 2.0, 1.0),
})
_CONTRACT_EMOTION = _Range(0.0, 1.0, 0.0)
_CONTRACT_BLOCK_CHARS = 500
_CONTRACT_BLOCKS_PER_JOB = 50

#: The four parameters as people see them (web sliders, the Telegram summary): every one runs from -100 to +100
#: with 0 at its default, each side scaled to its own end of the engine's range, so the default sits in the middle
#: whatever the range. The LLM and the service keep the engine's own values; only data for clients is converted.
#: 給人看的四個參數（網頁滑桿、Telegram 摘要）：一律 -100～+100、0 是預設值，兩側各自對應到引擎範圍的兩端，
#: 所以不論範圍怎麼不對稱，預設值都在正中間。LLM 與語音服務仍用引擎原本的數值，只有給用戶端的資料會換算。
DISPLAY_LIMIT = 100.0
_DISPLAY_STEP = 1.0
#: Decimal places kept by a conversion (fine enough that a round trip gives the same engine value back).
#: 換算保留的小數位數（夠細，來回換算後引擎值不變）。
_DISPLAY_DIGITS = 8
_ENGINE_DIGITS = 4


def to_display(value: float, span: _Range, default: float) -> float:
    """Convert an engine value of a parameter to the -100～+100 scale people see.

    把參數的引擎值換算成給人看的 -100～+100 刻度。

    Args:
        value: the engine value, inside ``span``
            引擎值，在 ``span`` 之內
        span: the engine's range of the parameter
            這個參數在引擎的範圍
        default: the engine value meaning "not adjusted"; shown as 0
            代表「不調整」的引擎值；顯示為 0

    Returns:
        the shown value: 0 at ``default``, -100 at ``span.min`` and +100 at ``span.max``, linear on each side
        (a side with no room, when ``default`` is an end of ``span``, gives 0)
        顯示值：``default`` 為 0、``span.min`` 為 -100、``span.max`` 為 +100，兩側各自線性
        （``default`` 剛好在範圍端點、那一側沒有空間時為 0）
    """
    end = span.max if value >= default else span.min
    room = abs(end - default)
    if room == 0:
        return 0.0
    shown = (value - default) / room * DISPLAY_LIMIT
    return round(min(max(shown, -DISPLAY_LIMIT), DISPLAY_LIMIT), _DISPLAY_DIGITS)


def from_display(shown: float, span: _Range, default: float) -> float:
    """Convert a value on the -100～+100 scale people see back to the engine value; the inverse of :func:`to_display`.

    把給人看的 -100～+100 刻度換回引擎值；:func:`to_display` 的反向。

    Args:
        shown: the shown value, from -100 to +100
            顯示值，-100～+100
        span: the engine's range of the parameter
            這個參數在引擎的範圍
        default: the engine value shown as 0
            顯示為 0 的引擎值

    Returns:
        the engine value, inside ``span``
        引擎值，在 ``span`` 之內
    """
    end = span.max if shown >= 0 else span.min
    value = default + abs(shown) / DISPLAY_LIMIT * (end - default)
    return round(span.clamp(value), _ENGINE_DIGITS)


@dataclass(frozen=True)
class _Catalog:
    """What the service says about its voices: each voice's emotions, the parameter ranges and the text limits.

    服務對角色的說明：各角色的情緒、參數範圍與文字上限。
    """

    emotions: Mapping[str, tuple[str, ...]]
    ranges: Mapping[str, _Range]
    emotion: _Range
    block_chars: int
    blocks_per_job: int


@dataclass(frozen=True)
class VoicePeakSegment:
    """How one sentence is read: its emotions and the four block parameters.

    一句話怎麼念：它的情緒與四個區塊參數。

    Attributes:
        emotions: emotion ID → strength; only non-zero strengths are kept (read-only)
            情緒 ID → 強度；只保留不是 0 的（唯讀）
        speed: the speaking speed (話速)
            語速（話速）
        pitch: the pitch offset (ピッチ)
            音高偏移（ピッチ）
        pause: the pause length ratio (ポーズ)
            停頓長度倍率（ポーズ）
        volume: the volume (音量)
            音量
    """

    emotions: Mapping[str, float]
    speed: float
    pitch: float
    pause: float
    volume: float

    def __post_init__(self) -> None:
        """Drop zero emotions, sort them and make the mapping read-only.

        去掉強度為 0 的情緒、排序，並把字典改成唯讀。
        """
        kept = {name: float(value) for name, value in sorted(self.emotions.items()) if value}
        object.__setattr__(self, "emotions", MappingProxyType(kept))

    def parameter(self, name: str) -> float:
        """Return one of the four block parameters by name.

        依名稱回傳四個區塊參數之一。

        Args:
            name: ``"speed"``, ``"pitch"``, ``"pause"`` or ``"volume"``
                ``"speed"``、``"pitch"``、``"pause"`` 或 ``"volume"``

        Returns:
            its value
            它的值
        """
        return float(getattr(self, name))

    def to_json(self) -> dict[str, Any]:
        """Return the segment as JSON-ready data.

        回傳可轉成 JSON 的段落資料。
        """
        return {"emotions": dict(self.emotions), **{name: self.parameter(name) for name in _PARAMETERS}}


@dataclass(frozen=True)
class VoicePeakStyle(TTSStyle):
    """A VOICEPEAK reading style: one segment per sentence.

    VOICEPEAK 的念法：每句一個段落。

    Attributes:
        segments: one per sentence, in order
            每句一個，依序排列
        defaults: the parameter values that mean "not adjusted" (speed is the engine's ``SPEED``); read-only
            代表「不調整」的參數值（語速是引擎的 ``SPEED``）；唯讀
        ranges: the engine's range of each parameter, for converting to the scale people see (:func:`to_display`);
            the contract's ranges when not given; read-only
            各參數在引擎的範圍，換算成給人看的刻度時用（:func:`to_display`）；沒給時用契約的範圍；唯讀
    """

    KIND: ClassVar[str] = "voicepeak"

    segments: tuple[VoicePeakSegment, ...]
    defaults: Mapping[str, float]
    ranges: Mapping[str, _Range] = dataclasses.field(default_factory=lambda: dict(_CONTRACT_RANGES))

    def __post_init__(self) -> None:
        """Make the defaults and the ranges read-only.

        把預設值與範圍改成唯讀。
        """
        object.__setattr__(self, "defaults", MappingProxyType(dict(self.defaults)))
        object.__setattr__(self, "ranges", MappingProxyType(dict(self.ranges)))

    def shown(self, segment: VoicePeakSegment, name: str) -> float:
        """Return one parameter of ``segment`` on the -100～+100 scale people see.

        回傳 ``segment`` 的一個參數換算成給人看的 -100～+100 刻度後的值。

        Args:
            segment: a segment of this style
                這個念法的一個段落
            name: ``"speed"``, ``"pitch"``, ``"pause"`` or ``"volume"``
                ``"speed"``、``"pitch"``、``"pause"`` 或 ``"volume"``

        Returns:
            the shown value, 0 when the parameter is at its default
            顯示值；參數是預設值時為 0
        """
        return to_display(segment.parameter(name), self.ranges[name], self.defaults[name])

    @override
    def to_json(self) -> dict[str, Any]:
        """Return the style for clients: emotions as they are, the four parameters on the -100～+100 scale.

        回傳給用戶端的念法：情緒照原值，四個參數換算成 -100～+100 的刻度。

        :meth:`VoicePeakEngine.check_style` converts the parameters back to engine values.

        :meth:`VoicePeakEngine.check_style` 會把參數換回引擎值。
        """
        return {
            "kind": self.KIND,
            "segments": [
                {"emotions": dict(segment.emotions), **{name: self.shown(segment, name) for name in _PARAMETERS}}
                for segment in self.segments
            ],
        }

    @property
    @override
    def is_default(self) -> bool:
        return all(self.segment_is_default(segment) for segment in self.segments)

    def segment_is_default(self, segment: VoicePeakSegment) -> bool:
        """Tell whether one segment has no emotion and every parameter at its default.

        判斷一個段落是否沒有情緒、所有參數都是預設值。

        Args:
            segment: a segment of this style
                這個念法的一個段落

        Returns:
            ``True`` if it reads the default way
            若它用預設的念法則為 ``True``
        """
        return not segment.emotions and all(
            segment.parameter(name) == self.defaults[name] for name in _PARAMETERS
        )

    def plain_speed(self) -> float | None:
        """Return the one speed of a style that only (perhaps) changes the speed, the same for every sentence.

        若這個念法最多只改了語速、而且每句都一樣，回傳那個語速。

        Such a style needs no job: simple synthesis takes a speed too.

        這種念法不需要 job：簡單合成也能指定語速。

        Returns:
            the speed, or ``None`` if anything else is adjusted or the speeds differ
            語速；若調整了其他項目或各句語速不同，則為 ``None``
        """
        speeds = {segment.speed for segment in self.segments}
        others_default = all(
            not segment.emotions and all(segment.parameter(name) == self.defaults[name] for name in _PARAMETERS[1:])
            for segment in self.segments
        )
        return speeds.pop() if others_default and len(speeds) == 1 else None


class VoicePeakSettings(EngineSettings):
    """Settings of one VOICEPEAK engine (``TTS_ENGINES__VOICEPEAK__*``).

    一組 VOICEPEAK 引擎的設定（``TTS_ENGINES__VOICEPEAK__*``）。

    Attributes:
        BASE_URL: the service address, for example ``http://192.168.50.174:8000``
            服務位址，例如 ``http://192.168.50.174:8000``
        TIMEOUT: seconds to wait for one simple synthesis, queueing included; it is also the read, write and pool
            timeout of the HTTP client and, with ``JOB_TIMEOUT``, decides the deadline of
            :meth:`VoicePeakEngine.retry_policy`
            等一次簡單合成最多幾秒，包含排隊；也是 HTTP 客戶端的讀取、寫入與連線池逾時，並和 ``JOB_TIMEOUT`` 一起決定
            ``VoicePeakEngine.retry_policy`` 的總時限
        SPEED: the default speaking speed, 0.5 to 2.0; a style starts from it
            預設語速，0.5 到 2.0；念法從它開始調整
        JOB_TIMEOUT: seconds to wait for a fine-tuned job to finish after it is submitted, queueing included
            送出細調 job 後最多等幾秒讓它完成，包含排隊
        JOB_POLL_INTERVAL: seconds between two status checks of a job, 2 to 10
            兩次查詢 job 狀態之間隔幾秒，2 到 10
    """

    BASE_URL: str
    TIMEOUT: float = Field(default=600.0, gt=0)
    SPEED: float = Field(default=1.0, ge=0.5, le=2.0)
    JOB_TIMEOUT: float = Field(default=600.0, gt=0)
    JOB_POLL_INTERVAL: float = Field(default=3.0, ge=2.0, le=10.0)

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
    """VoicePeakService: simple synthesis for the default reading, fine-tuned jobs for a style; voices read Japanese.

    VoicePeakService：預設念法用簡單合成，有念法時用細調 job；角色念日文。
    """

    SETTINGS: ClassVar[type[EngineSettings]] = VoicePeakSettings
    DEFAULT_LANGUAGES: ClassVar[frozenset[Language]] = frozenset({"JA"})
    DISPLAY_NAME: ClassVar[str] = "VOICEPEAK"
    STYLE_KIND: ClassVar[str | None] = VoicePeakStyle.KIND

    settings: VoicePeakSettings

    def __init__(
        self,
        engine_id: str,
        settings: EngineSettings,
        *,
        http_client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Any] | None = None,
        clock: Callable[[], float] | None = None,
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
            sleep: the coroutine function waiting between polls; ``None`` means ``asyncio.sleep`` (tests replace it)
                輪詢之間等待用的協程函式；``None`` 代表 ``asyncio.sleep``（測試會換掉）
            clock: the monotonic clock measuring ``JOB_TIMEOUT``; ``None`` means ``time.monotonic`` (tests replace it)
                計算 ``JOB_TIMEOUT`` 用的單調時鐘；``None`` 代表 ``time.monotonic``（測試會換掉）

        Raises:
            TypeError: if ``settings`` is not a :class:`VoicePeakSettings`
                若 ``settings`` 不是 ``VoicePeakSettings``
        """
        super().__init__(engine_id, settings)
        self._client: httpx.AsyncClient | None = http_client
        self._sleep = sleep or asyncio.sleep
        self._clock = clock or time.monotonic
        self._voices: tuple[TTSVoice, ...] | None = None
        self._catalog: _Catalog | None = None
        self._voices_lock = asyncio.Lock()

    @override
    def retry_policy(self) -> RetryPolicy:
        # The deadline is the longest one attempt that does arrive may take (a simple synthesis, or a job from its
        # submission to its download), plus the failed connection attempts and the backoff before it.
        # 總時限是真正送到的那一次最久可能花的時間（簡單合成，或 job 從送出到下載），加上它之前連不上的幾次與退避。
        policy = RetryPolicy(attempts=_ATTEMPTS, base_delay=_BASE_DELAY, retry_on=frozenset({FailureKind.UNREACHABLE}))
        retries = range(_ATTEMPTS - 1)
        backoff = sum(min(_BASE_DELAY * 2**i, policy.max_delay) for i in retries)
        # A job attempt: the submission, the wait (one poll interval may start just before JOB_TIMEOUT runs out), the
        # last poll and every download attempt, each with its own connection time.
        # 一次 job：送出、等待（最後一次輪詢間隔可能在 JOB_TIMEOUT 快到時才開始）、最後一次查詢與每一次下載，各自加上連線時間。
        download = _DOWNLOAD_ATTEMPTS * (_DOWNLOAD_TIMEOUT + CONNECT_TIMEOUT) + (_DOWNLOAD_ATTEMPTS - 1) * _DOWNLOAD_PAUSE
        job = (
            _JOB_SUBMIT_TIMEOUT + CONNECT_TIMEOUT
            + self.settings.JOB_TIMEOUT + self.settings.JOB_POLL_INTERVAL
            + _POLL_TIMEOUT + CONNECT_TIMEOUT
            + download
        )
        attempt = max(self.settings.TIMEOUT, job)
        deadline = attempt + len(retries) * CONNECT_TIMEOUT + backoff + _DEADLINE_MARGIN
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
        """Drop the cached voice list and catalog, so the next call fetches them again.

        丟掉快取的角色清單與參數說明，下次會重新取。
        """
        self._voices = None
        self._catalog = None

    # ------------------------------------------------------------------ voices 角色

    @override
    async def list_voices(self) -> Sequence[TTSVoice]:
        return (await self._load())[0]

    async def _load(self) -> tuple[tuple[TTSVoice, ...], _Catalog]:
        """Return the cached voices and catalog, fetching them once.

        回傳快取的角色與參數說明，只取一次。
        """
        voices, catalog = self._voices, self._catalog
        if voices is not None and catalog is not None:
            return voices, catalog
        async with self._voices_lock:
            if self._voices is None or self._catalog is None:
                self._voices, self._catalog = await self._fetch_voices()
            return self._voices, self._catalog

    async def _fetch_voices(self) -> tuple[tuple[TTSVoice, ...], _Catalog]:
        """Fetch the voices and the catalog from the service; a failure or an empty list is not cached.

        向服務取角色與參數說明；失敗或空的清單都不快取。
        """
        response = await self._send(
            "GET", "/v1/voicepeak/voices", timeout=httpx.Timeout(_VOICES_TIMEOUT, connect=CONNECT_TIMEOUT)
        )
        try:
            payload = response.json()
            entries = payload["voices"]
            voices = tuple(self.voice(str(entry["id"]), str(entry.get("name") or entry["id"])) for entry in entries)
            emotions = {
                str(entry["id"]): tuple(str(name) for name in entry.get("emotions") or ()) for entry in entries
            }
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            logger.warning("TTS 引擎 %s 的角色清單格式看不懂：%r", self.engine_id, response.text[:300], exc_info=True)
            raise self._error(FailureKind.UPSTREAM, f"語音服務（{self.label}）的角色清單格式看不懂") from error
        if not voices:
            # Seen while the service is still starting; caching it would hide every voice until a restart.
            # 服務啟動到一半時會這樣；快取起來的話，到重啟前所有角色都不見。
            logger.warning("TTS 引擎 %s 回了空的角色清單", self.engine_id)
            raise self._error(FailureKind.UPSTREAM, f"語音服務（{self.label}）回了空的角色清單，可能還在啟動，稍後再試")
        return voices, self._read_catalog(payload, emotions)

    def _read_catalog(self, payload: Mapping[str, Any], emotions: Mapping[str, tuple[str, ...]]) -> _Catalog:
        """Read the ranges and limits of the catalog, falling back to the contract's values for any it lacks.

        讀取參數說明裡的範圍與上限；缺的項目改用契約的值。
        """
        parameters = payload.get("parameters")
        parameters = parameters if isinstance(parameters, Mapping) else {}
        ranges = {name: self._range(parameters.get(name), _CONTRACT_RANGES[name], name) for name in _PARAMETERS}
        limits = payload.get("limits")
        limits = limits if isinstance(limits, Mapping) else {}
        return _Catalog(
            emotions=MappingProxyType(dict(emotions)),
            ranges=MappingProxyType(ranges),
            emotion=self._range(payload.get("emotion"), _CONTRACT_EMOTION, "emotion"),
            block_chars=_positive_int(limits.get("block_text_chars"), _CONTRACT_BLOCK_CHARS),
            blocks_per_job=_positive_int(limits.get("blocks_per_job"), _CONTRACT_BLOCKS_PER_JOB),
        )

    def _range(self, info: object, fallback: _Range, name: str) -> _Range:
        """Read one ``{min, max, default}`` of the catalog, or return ``fallback`` when it is missing or broken.

        讀取參數說明裡的一組 ``{min, max, default}``；缺少或格式不對時回傳 ``fallback``。
        """
        if isinstance(info, Mapping):
            values = [info.get(key) for key in ("min", "max", "default")]
            if all(_is_number(value) for value in values):
                low, high, default = (float(value) for value in values)  # type: ignore[arg-type]
                if low <= default <= high:
                    return _Range(low, high, default)
        if info is not None:
            logger.warning("TTS 引擎 %s 的 %s 範圍看不懂，改用契約的值：%r", self.engine_id, name, info)
        return fallback

    async def _voice_emotions(self, voice_id: str) -> tuple[tuple[str, ...], _Catalog]:
        """Return a voice's emotions and the catalog.

        回傳某個角色的情緒與參數說明。

        Raises:
            TTSEngineError: if the list cannot be fetched, or the voice is no longer on the service (``CONFIG``)
                若取不到清單，或角色已經不在服務上（``CONFIG``）
        """
        _, catalog = await self._load()
        if voice_id not in catalog.emotions:
            self.forget_voices()
            raise self._error(FailureKind.CONFIG, f"這個角色已經不在語音服務（{self.label}）上，請重新選擇角色")
        return catalog.emotions[voice_id], catalog

    def _defaults(self, catalog: _Catalog) -> dict[str, float]:
        """Return the parameter values meaning "not adjusted"; the speed is ``SPEED``.

        回傳代表「不調整」的參數值；語速是 ``SPEED``。
        """
        return {
            name: (self.settings.SPEED if name == "speed" else catalog.ranges[name].default) for name in _PARAMETERS
        }

    # ------------------------------------------------------------------ styles 念法

    @override
    async def style_controls(self, voice_id: str) -> dict[str, Any]:
        emotions, catalog = await self._voice_emotions(voice_id)
        defaults = self._defaults(catalog)
        return {
            "emotions": [{"id": name, "label": label_of(name)} for name in emotions],
            "emotion_range": {
                "min": catalog.emotion.min,
                "max": catalog.emotion.max,
                "default": catalog.emotion.default,
                "step": _EMOTION_STEP,
            },
            "parameters": [
                {
                    "id": name,
                    "label": label_of(name),
                    "min": catalog.ranges[name].min,
                    "max": catalog.ranges[name].max,
                    "default": defaults[name],
                    "step": _STEPS[name],
                    # The scale of the style's values in to_json and check_style (the sliders use it); min, max,
                    # default and step above are the engine's own values, for the prompt.
                    # to_json 與 check_style 的念法數值所用的刻度（滑桿用它）；上面的 min、max、default、step
                    # 是引擎原本的數值，給提示詞用。
                    "display": {"min": -DISPLAY_LIMIT, "max": DISPLAY_LIMIT, "default": 0.0, "step": _DISPLAY_STEP},
                }
                for name in _PARAMETERS
            ],
        }

    @override
    async def style_schema(self, voice_id: str, sentences: Sequence[str]) -> dict[str, Any]:
        emotions, catalog = await self._voice_emotions(voice_id)
        count = len(sentences)
        properties: dict[str, Any] = {"index": {"type": "integer", "minimum": 0, "maximum": max(count - 1, 0)}}
        if emotions:
            properties["emotions"] = {
                "type": "object",
                "properties": {
                    name: {"type": "number", "minimum": catalog.emotion.min, "maximum": catalog.emotion.max}
                    for name in emotions
                },
                "required": list(emotions),
                "additionalProperties": False,
            }
        for name in _PARAMETERS:
            span = catalog.ranges[name]
            properties[name] = {"type": "number", "minimum": span.min, "maximum": span.max}
        segment = {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        }
        return {
            "type": "object",
            "properties": {"segments": {"type": "array", "items": segment, "minItems": count, "maxItems": count}},
            "required": ["segments"],
            "additionalProperties": False,
        }

    @override
    async def parse_style(self, voice_id: str, sentences: Sequence[str], data: Mapping[str, Any]) -> VoicePeakStyle:
        emotions, catalog = await self._voice_emotions(voice_id)
        defaults = self._defaults(catalog)
        answered: dict[int, Mapping[str, Any]] = {}
        items = data.get("segments") if isinstance(data, Mapping) else None
        for item in items if isinstance(items, list) else ():
            index = item.get("index") if isinstance(item, Mapping) else None
            # The first answer for a sentence wins; an index outside the text is ignored.
            # 同一句以第一個回覆為準；超出句數的編號忽略。
            if isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(sentences):
                answered.setdefault(index, item)
        if not answered:
            raise ValueError(f"念法的回覆沒有任何一句可用的內容（segments：{type(items).__name__}）")
        missing = [position for position in range(len(sentences)) if position not in answered]
        if missing:
            logger.warning(
                "TTS 引擎 %s 的念法回覆缺第 %s 句（從 0 起算），那幾句照預設念", self.engine_id, missing
            )

        def tidy(value: object, span: _Range, step: float, default: float) -> float:
            return _round(span.clamp(float(value)), step) if _is_number(value) else default  # type: ignore[arg-type]

        segments = []
        for position in range(len(sentences)):
            item = answered.get(position, {})
            strengths = item.get("emotions")
            strengths = strengths if isinstance(strengths, Mapping) else {}
            segments.append(
                VoicePeakSegment(
                    emotions={
                        name: tidy(strengths.get(name), catalog.emotion, _EMOTION_STEP, catalog.emotion.default)
                        for name in emotions
                    },
                    **{
                        name: tidy(item.get(name), catalog.ranges[name], _STEPS[name], defaults[name])
                        for name in _PARAMETERS
                    },
                )
            )
        return VoicePeakStyle(tuple(segments), defaults, catalog.ranges)

    @override
    async def check_style(self, voice_id: str, sentences: Sequence[str], data: Mapping[str, Any]) -> VoicePeakStyle:
        emotions, catalog = await self._voice_emotions(voice_id)
        defaults = self._defaults(catalog)
        stale = "請重新整理或重新推薦後再試"
        if not isinstance(data, Mapping) or data.get("kind") != VoicePeakStyle.KIND:
            raise self._error(FailureKind.REJECTED, f"念法的格式不對（不是 {self.label} 的念法），{stale}")
        items = data.get("segments")
        if not isinstance(items, list) or len(items) != len(sentences):
            raise self._error(FailureKind.REJECTED, f"念法的句數和要念的文字對不上，{stale}")
        segments = []
        for position, item in enumerate(items, start=1):
            if not isinstance(item, Mapping):
                raise self._error(FailureKind.REJECTED, f"第 {position} 句的念法格式不對，{stale}")
            strengths = item.get("emotions") or {}
            if not isinstance(strengths, Mapping):
                raise self._error(FailureKind.REJECTED, f"第 {position} 句的情緒格式不對，{stale}")
            for name, value in strengths.items():
                if name not in emotions:
                    raise self._error(FailureKind.REJECTED, f"這個角色沒有「{label_of(str(name))}」這種情緒，{stale}")
                if value not in catalog.emotion:
                    raise self._error(
                        FailureKind.REJECTED,
                        f"第 {position} 句的「{label_of(str(name))}」要在 {catalog.emotion.min:g}～{catalog.emotion.max:g} 之間",
                    )
            values = {}
            for name in _PARAMETERS:
                # Clients send the parameters on the scale people see (to_json); convert them back here.
                # 用戶端送來的參數是給人看的刻度（to_json），在這裡換回引擎值。
                value = item.get(name)
                if value is None:
                    values[name] = defaults[name]
                elif _is_number(value) and -DISPLAY_LIMIT <= value <= DISPLAY_LIMIT:
                    values[name] = from_display(float(value), catalog.ranges[name], defaults[name])
                else:
                    raise self._error(
                        FailureKind.REJECTED,
                        f"第 {position} 句的「{label_of(name)}」要在 {-DISPLAY_LIMIT:g}～{DISPLAY_LIMIT:+g} 之間",
                    )
            segments.append(VoicePeakSegment(emotions={str(k): float(v) for k, v in strengths.items()}, **values))
        return VoicePeakStyle(tuple(segments), defaults, catalog.ranges)

    @override
    def style_summary(self, style: TTSStyle) -> list[str]:
        if not isinstance(style, VoicePeakStyle):
            raise TypeError(f"{self.label} 的念法要是 VoicePeakStyle，收到 {type(style).__name__}")
        lines = []
        for segment in style.segments:
            feelings = sorted(segment.emotions.items(), key=lambda pair: (-pair[1], pair[0]))
            parts = ["、".join(f"{label_of(name)} {value:g}" for name, value in feelings)]
            changed = [name for name in _PARAMETERS if segment.parameter(name) != style.defaults[name]]
            parts.append("、".join(f"{label_of(name)} {_signed(style.shown(segment, name))}" for name in changed))
            lines.append("／".join(part for part in parts if part))
        return lines

    # ------------------------------------------------------------------ synthesis 合成

    @override
    async def synthesize(
        self,
        text: str,
        voice_id: str,
        language: Language,
        *,
        style: TTSStyle | None = None,
        sentences: Sequence[str] = (),
        on_progress: OnProgress | None = None,
    ) -> TTSAudio:
        if style is None:
            return await self._speech(text, voice_id, self.settings.SPEED)
        if not isinstance(style, VoicePeakStyle):
            raise TypeError(f"{self.label} 的念法要是 VoicePeakStyle，收到 {type(style).__name__}")
        if len(sentences) != len(style.segments):
            raise ValueError(f"句數（{len(sentences)}）和念法的段落數（{len(style.segments)}）要一樣")
        speed = style.plain_speed()
        if speed is not None:
            return await self._speech(text, voice_id, speed)
        _, catalog = await self._load()
        blocks = _blocks(sentences, style, catalog.block_chars)
        if len(blocks) > catalog.blocks_per_job:
            raise self._error(
                FailureKind.REJECTED,
                f"這段文字太長：分成 {len(blocks)} 段，超過語音服務（{self.label}）一次最多 {catalog.blocks_per_job} 段",
            )
        return await self._job(voice_id, blocks, on_progress)

    async def _speech(self, text: str, voice_id: str, speed: float) -> TTSAudio:
        """Read ``text`` with simple synthesis at one speed.

        用簡單合成、以一個語速念 ``text``。
        """
        response = await self._send(
            "POST",
            _SPEECH_PATH,
            json={"input": text, "voice": voice_id, "speed": speed, "response_format": "wav"},
            timeout=httpx.Timeout(self.settings.TIMEOUT, connect=CONNECT_TIMEOUT),
        )
        return self._wav(response.content, None)

    async def _job(self, voice_id: str, blocks: list[dict[str, Any]], on_progress: OnProgress | None) -> TTSAudio:
        """Submit a fine-tuned job, wait for it and download its audio.

        送出細調 job，等它完成並下載音訊。
        """
        accepted = await self._send(
            "POST",
            _JOBS_PATH,
            json={"voice": voice_id, "blocks": blocks},
            timeout=httpx.Timeout(_JOB_SUBMIT_TIMEOUT, connect=CONNECT_TIMEOUT),
            submits_job=True,
        )
        body = _json(accepted)
        job_id = body.get("job_id") if isinstance(body, Mapping) else None
        if not isinstance(job_id, str) or not job_id:
            logger.warning("TTS 引擎 %s 送出 job 的回應看不懂：%r", self.engine_id, accepted.text[:300])
            raise self._error(FailureKind.OUTCOME_UNKNOWN, f"語音服務（{self.label}）收下了工作，但回應看不懂，請過一兩分鐘再試")
        logger.info("TTS 引擎 %s 送出 job %s（voice=%s，%d 段）", self.engine_id, job_id, voice_id, len(blocks))
        started = self._clock()
        failures = 0
        while True:
            await self._sleep(self.settings.JOB_POLL_INTERVAL)
            if self._clock() - started > self.settings.JOB_TIMEOUT:
                logger.warning("TTS 引擎 %s 的 job %s 超過 %g 秒沒有完成", self.engine_id, job_id, self.settings.JOB_TIMEOUT)
                raise self._error(
                    FailureKind.TIMEOUT,
                    f"語音服務（{self.label}）超過 {self.settings.JOB_TIMEOUT:g} 秒還沒念完（job_id={job_id}），"
                    "可能正在排隊或處理中，請過幾分鐘再試",
                )
            state = await self._poll(job_id)
            if state is None:
                failures += 1
                if failures >= _POLL_FAILURES:
                    raise self._error(
                        FailureKind.UPSTREAM, f"一直查不到語音服務（{self.label}）的處理進度（job_id={job_id}），稍後再試"
                    )
                continue
            failures = 0
            status = state.get("status")
            if status == "done":
                return await self._download(job_id)
            if status != "failed" and not (isinstance(status, str) and status in _PENDING_STATUSES):
                logger.error("TTS 引擎 %s 的 job %s 回了不認得的狀態 %r：%r", self.engine_id, job_id, status, dict(state))
                raise self._error(
                    FailureKind.UPSTREAM,
                    f"語音服務（{self.label}）回了不認得的工作狀態（{status}，job_id={job_id}），請稍後再試",
                )
            if status == "failed":
                raise self._job_failed(job_id, state.get("error"))
            if on_progress is not None and isinstance(state.get("progress"), Mapping):
                await self._report(on_progress, state["progress"])

    async def _poll(self, job_id: str) -> Mapping[str, Any] | None:
        """Return the job's state, or ``None`` when this poll failed in a way worth polling again.

        回傳 job 的狀態；這次輪詢失敗、但值得再查時回傳 ``None``。

        Raises:
            TTSEngineError: ``UPSTREAM`` if the service no longer knows the job
                若服務已經找不到這個 job，類型為 ``UPSTREAM``
        """
        response = await self._after_submit("GET", f"{_JOBS_PATH}/{job_id}", _POLL_TIMEOUT)
        if response is None:
            return None
        if response.status_code == 404:
            logger.warning("TTS 引擎 %s 找不到 job %s：%s", self.engine_id, job_id, _detail(response))
            raise self._error(
                FailureKind.UPSTREAM,
                f"語音服務（{self.label}）找不到這次的工作（job_id={job_id}），可能重新啟動過，請重新生成",
            )
        body = _json(response) if response.is_success else None
        if not isinstance(body, Mapping):
            logger.warning(
                "TTS 引擎 %s 查詢 job %s → HTTP %s：%r", self.engine_id, job_id, response.status_code, response.text[:200]
            )
            return None
        return body

    async def _download(self, job_id: str) -> TTSAudio:
        """Download a finished job's audio, asking again once after a transient failure.

        下載完成的 job 的音訊；暫時性的失敗會再取一次。

        The job took a minute or more of the service's time, so one dropped connection should not throw it away.

        這個 job 已經花了服務一分鐘以上，一次連線中斷不該讓它白做。
        """
        problem = ""
        for attempt in range(1, _DOWNLOAD_ATTEMPTS + 1):
            response = await self._after_submit("GET", f"{_JOBS_PATH}/{job_id}/audio", _DOWNLOAD_TIMEOUT)
            if response is not None and response.is_success:
                return self._wav(response.content, job_id)
            problem = "連線失敗" if response is None else f"HTTP {response.status_code} {_detail(response)}"
            logger.warning(
                "TTS 引擎 %s 下載 job %s 的音檔失敗（第 %d/%d 次）：%s",
                self.engine_id, job_id, attempt, _DOWNLOAD_ATTEMPTS, problem,
            )
            # 404 (the job is gone) and 409 (no audio) will not change by asking again.
            # 404（job 不見了）與 409（沒有音訊）再問也不會變。
            if response is not None and response.status_code in (404, 409):
                break
            if attempt < _DOWNLOAD_ATTEMPTS:
                await self._sleep(_DOWNLOAD_PAUSE)
        raise self._error(
            FailureKind.UPSTREAM, f"從語音服務（{self.label}）取回音檔失敗（job_id={job_id}，{problem}），請重新生成"
        )

    async def _after_submit(self, method: str, path: str, read_timeout: float) -> httpx.Response | None:
        """Send a request about a submitted job; a transport failure gives ``None`` instead of an error.

        送出和已送出的 job 有關的請求；傳輸失敗時回傳 ``None``，不拋錯。

        Never raises ``UNREACHABLE``: the retry layer would submit the job again.

        絕不拋 ``UNREACHABLE``：重試層會因此再送一次 job。
        """
        try:
            return await self._http().request(
                method, self.settings.BASE_URL + path, timeout=httpx.Timeout(read_timeout, connect=CONNECT_TIMEOUT)
            )
        except httpx.HTTPError as error:
            logger.warning("TTS 引擎 %s %s %s 失敗：%s", self.engine_id, method, path, type(error).__name__)
            return None

    async def _report(self, on_progress: OnProgress, progress: Mapping[str, Any]) -> None:
        """Pass the service's progress to the callback; the callback's own failure is logged and ignored.

        把服務回報的進度交給回調；回調自己的失敗只記 log、不影響合成。
        """
        ahead = progress.get("jobs_ahead")
        remaining = progress.get("estimated_remaining_seconds")
        report = TTSProgress(
            jobs_ahead=ahead if isinstance(ahead, int) and not isinstance(ahead, bool) and ahead > 0 else 0,
            remaining_seconds=int(remaining) if _is_number(remaining) and remaining >= 0 else None,  # type: ignore[operator]
        )
        try:
            await on_progress(report)
        except Exception:
            logger.warning("TTS 引擎 %s 的進度回調失敗", self.engine_id, exc_info=True)

    def _job_failed(self, job_id: str, error: object) -> TTSEngineError:
        """Classify a failed job by the step it stopped at.

        依失敗的 job 停在哪一步分類。
        """
        text = str(error or "").strip()
        match = _FAILED_STEP.match(text)
        step = match.group(1) if match else ""
        logger.warning("TTS 引擎 %s 的 job %s 失敗：%s", self.engine_id, job_id, text[:500])
        if step in _REQUEST_STEPS:
            short = text if len(text) <= 200 else text[:200] + "…"
            # The contract counts these steps as the request's fault, but a GUI hiccup on the service's machine can
            # fail them too (seen on 2026-12-06, plan §12.4: "[save] … TimeoutError"), so the message does not blame
            # the style.
            # 契約把這些步驟算成請求的問題，但服務那台機器的 GUI 狀況也會讓它們失敗（2026-12-06 實測看過
            # 「[save] … TimeoutError」，計畫書 §12.4），所以訊息不歸咎於念法。
            return self._error(
                FailureKind.REJECTED, f"語音服務（{self.label}）帶念法合成失敗：{short}；可以改成不帶念法生成"
            )
        where = f"，在 {step} 這一步" if step else ""
        return self._error(FailureKind.UPSTREAM, f"語音服務（{self.label}）合成失敗（job_id={job_id}{where}），稍後再試")

    def _wav(self, data: bytes, job_id: str | None) -> TTSAudio:
        """Return the audio if ``data`` is a wav.

        若 ``data`` 是 wav 就回傳音訊。

        Raises:
            TTSEngineError: ``UPSTREAM`` if it is not
                若不是 wav，類型為 ``UPSTREAM``
        """
        # A wav starts with "RIFF....WAVE"; anything else (an HTML error page from a proxy, an empty body) is the
        # service's fault, not the text's.
        # wav 以 "RIFF....WAVE" 開頭；其他內容（代理回的 HTML 錯誤頁、空的內容）是服務的問題，不是文字的問題。
        if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
            logger.warning("TTS 引擎 %s 合成回的不是 wav（%d bytes）：%r", self.engine_id, len(data), data[:80])
            reference = f"（job_id={job_id}）" if job_id else ""
            raise self._error(FailureKind.UPSTREAM, f"語音服務（{self.label}）回傳的不是 wav 音檔{reference}")
        return TTSAudio(data=data, format="wav")

    # ------------------------------------------------------------------ transport 傳輸

    async def _send(
        self, method: str, path: str, *, timeout: httpx.Timeout, submits_job: bool = False, **kwargs: Any
    ) -> httpx.Response:
        """Send one request with its own timeout and turn every failure into a classified error.

        以這個請求自己的逾時送出，把所有失敗轉成分類好的錯誤。

        The timeout is given per request rather than taken from the client, so that the voice list and a synthesis
        wait as long as each needs whatever client is used. With ``submits_job``, a failure after the request may have
        arrived is ``OUTCOME_UNKNOWN``, because resending would create a second job.

        逾時是每個請求自己給的，不用客戶端的預設，這樣不管用哪個客戶端，角色清單與合成都各等該等的時間。
        ``submits_job`` 時，請求可能已經送到之後的失敗是 ``OUTCOME_UNKNOWN``，因為重送會多建一個 job。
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
        except (httpx.InvalidURL, httpx.UnsupportedProtocol) as error:
            raise self._error(FailureKind.CONFIG, f"語音服務（{self.label}）的網址設定有誤") from error
        except httpx.HTTPError as error:
            if submits_job:
                raise self._error(
                    FailureKind.OUTCOME_UNKNOWN,
                    f"送出給語音服務（{self.label}）後沒有收到回應，可能已經排進去了，請過一兩分鐘再試",
                ) from error
            if isinstance(error, httpx.TimeoutException):
                raise self._error(
                    FailureKind.TIMEOUT,
                    f"語音服務（{self.label}）超過 {timeout.read:g} 秒沒有回應，可能正在排隊，請過一兩分鐘再試",
                ) from error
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
        loc = _invalid_loc(response) if status == 422 else ()
        field = loc[0] if loc else None
        if path == _JOBS_PATH and status == 422 and (not loc or loc[-1] != "text"):
            # Anything but the text: most likely the service was upgraded and its emotions or ranges changed.
            # 不是文字的問題：多半是服務升級後情緒或範圍變了。
            self.forget_voices()
            kind = FailureKind.CONFIG
            message = f"語音服務（{self.label}）不接受這個念法（可能升級過），請重新整理或重新推薦後再試：{detail}"
        elif status == 400 or (status == 422 and field in (None, "input", "blocks")):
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


def _blocks(sentences: Sequence[str], style: VoicePeakStyle, limit: int) -> list[dict[str, Any]]:
    """Build the job's blocks: adjacent sentences read the same way share one, long ones are cut at ``limit``.

    組出 job 的區塊：相鄰而且念法相同的句子併成一個，太長的在 ``limit`` 字內切開。

    A sentence that ended at a line break always ends its block, because a line break inside a block's text is not
    in the contract (VOICEPEAK's editor treats it as a new block). Sentences that do share a block are joined with
    :func:`join_sentences`, so the space between English sentences is kept.

    在換行處結束的句子一定是區塊的最後一句，因為契約沒有說區塊文字可以有換行（VOICEPEAK 的編輯畫面會把它當成新的
    區塊）。同一個區塊的句子用 ``join_sentences`` 接起來，保留英文句子之間的空格。

    A parameter at its default is left out, which the service reads as VOICEPEAK's own default; the speed is always
    sent, because its default here is ``SPEED``.

    參數是預設值時不送，服務會當成 VOICEPEAK 自己的預設；語速一律送，因為這裡的預設是 ``SPEED``。
    """
    groups: list[tuple[VoicePeakSegment, list[str]]] = []
    for sentence, segment in zip(sentences, style.segments, strict=True):
        if groups and groups[-1][0] == segment and break_after(groups[-1][1][-1]) != "\n":
            groups[-1][1].append(sentence)
        else:
            groups.append((segment, [sentence]))
    blocks = []
    for segment, members in groups:
        settings: dict[str, Any] = {"speed": segment.speed}
        if segment.emotions:
            settings["emotions"] = dict(segment.emotions)
        for name in _PARAMETERS[1:]:
            if segment.parameter(name) != style.defaults[name]:
                settings[name] = segment.parameter(name)
        blocks.extend({"text": chunk, **settings} for chunk in _chunks(join_sentences(members), limit))
    return blocks


#: Where a too long block may be cut: after a comma, a semicolon or a space.
#: 太長的區塊可以在哪裡切：逗號、分號或空白之後。
_SOFT_BREAKS = "、，,；; 　"


def _chunks(text: str, limit: int) -> list[str]:
    """Cut ``text`` into pieces of at most ``limit`` characters, preferably after a comma or a space.

    把 ``text`` 切成每段最多 ``limit`` 字，盡量切在逗號或空白之後。
    """
    pieces = []
    while len(text) > limit:
        cut = max(text.rfind(mark, 0, limit) for mark in _SOFT_BREAKS) + 1
        if cut <= 0:
            cut = limit
        piece, text = text[:cut].strip(), text[cut:].lstrip()
        if piece:
            pieces.append(piece)
    if text.strip():
        pieces.append(text.strip())
    return pieces


def _round(value: float, step: float) -> float:
    """Round ``value`` to a multiple of ``step``, without float noise.

    把 ``value`` 四捨五入到 ``step`` 的倍數，去掉浮點誤差。
    """
    return round(math.floor(value / step + 0.5) * step, 6)


def _signed(shown: float) -> str:
    """Format a parameter on the scale people see: a whole number with its sign (``+10``, ``-5``, ``±0``).

    把給人看的刻度上的參數格式化：帶正負號的整數（``+10``、``-5``、``±0``）。
    """
    whole = round(shown)
    return "±0" if whole == 0 else f"{whole:+d}"


def _is_number(value: object) -> bool:
    """Tell whether ``value`` is a finite int or float (``bool`` excluded).

    判斷 ``value`` 是否為有限的 int 或 float（不含 ``bool``）。
    """
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _positive_int(value: object, fallback: int) -> int:
    """Return ``value`` if it is a positive int, otherwise ``fallback``.

    ``value`` 是正整數就回傳它，否則回傳 ``fallback``。
    """
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else fallback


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


def _invalid_loc(response: httpx.Response) -> tuple[str, ...]:
    """Return where in the body a 422 points (``loc`` without its leading ``"body"``), or ``()``.

    回傳 422 指到 body 的哪裡（去掉開頭 ``"body"`` 的 ``loc``）；沒有就回傳 ``()``。
    """
    body = _json(response)
    items = body.get("detail") if isinstance(body, dict) else None
    if not isinstance(items, list):
        return ()
    for item in items:
        loc = item.get("loc") if isinstance(item, dict) else None
        if isinstance(loc, list) and len(loc) >= 2 and loc[0] == "body":
            return tuple(str(part) for part in loc[1:])
    return ()


#: The engine class this module provides (the registry looks for this name).
#: 這個模組提供的引擎類別（registry 找的就是這個名字）。
ENGINE = VoicePeakEngine
