"""The interface every speech engine implements.

每個語音引擎都要實作的介面。

An engine module under ``engines/`` defines one subclass of :class:`TTSEngine` named ``ENGINE`` (the module name is
its type) and a settings model derived from :class:`EngineSettings`. The engine only classifies its own failures into
:class:`~app.infrastructure.tts.errors.TTSEngineError`; retrying is done by
:func:`app.infrastructure.tts.retry.run_with_retry` according to :meth:`TTSEngine.retry_policy`.

``engines/`` 底下的引擎模組定義一個名為 ``ENGINE`` 的 ``TTSEngine`` 子類別（模組名就是它的類型），以及一個繼承
``EngineSettings`` 的設定模型。引擎只負責把自己的失敗分類成 ``TTSEngineError``；重試由 ``run_with_retry`` 依
``TTSEngine.retry_policy`` 執行。
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, field_validator

from app.infrastructure.tts.errors import TTSFailureKind

#: The language codes a voice may declare (the same codes as the trilingual cards).
#: 角色可以宣告的語言碼（和三語卡相同）。
LANGUAGES: frozenset[str] = frozenset({"ZH", "JA", "EN"})


@dataclass(frozen=True)
class TTSVoice:
    """One voice of one engine.

    某個引擎的一個角色。

    Attributes:
        engine_id: the engine's ID in ``TTS_ENGINES`` (lowercase)
            引擎在 ``TTS_ENGINES`` 裡的 ID（小寫）
        voice_id: the engine's own ID for the voice
            引擎自己的角色 ID
        name: the display name, also written to the card as the speaker
            顯示名稱，也會寫進卡片當說話者
        languages: the languages this voice may read
            這個角色可以念的語言
    """

    engine_id: str
    voice_id: str
    name: str
    languages: frozenset[str]

    @property
    def full_id(self) -> str:
        """The ID used outside the engine layer: ``<engine_id>:<voice_id>``.

        引擎層以外使用的 ID：``<engine_id>:<voice_id>``。
        """
        return f"{self.engine_id}:{self.voice_id}"


@dataclass(frozen=True)
class TTSAudio:
    """Synthesized audio.

    合成出來的音訊。

    Attributes:
        data: the audio bytes
            音訊的位元組
        format: the file extension of the format, for example ``"wav"``
            格式的副檔名，例如 ``"wav"``
    """

    data: bytes
    format: str


@dataclass(frozen=True)
class RetryPolicy:
    """Which failures to retry, and how.

    要重試哪些失敗，以及怎麼重試。

    Attributes:
        retry_on: the failure kinds worth sending again
            值得再送一次的失敗類型
        max_retries: the number of retries after the first attempt
            第一次之後最多重試幾次
        base_delay: the wait before the first retry in seconds; it doubles each time
            第一次重試前等幾秒；之後每次加倍
    """

    retry_on: frozenset[TTSFailureKind]
    max_retries: int = 2
    base_delay: float = 1.0


class EngineSettings(BaseModel):
    """The settings every engine accepts, read from ``TTS_ENGINES__<ID>__<FIELD>``.

    每個引擎都接受的設定，讀自 ``TTS_ENGINES__<ID>__<欄位>``。

    Subclasses add the engine's own fields. Field names are upper case, as in ``.env``; unknown fields are refused so
    that a typo is reported instead of silently ignored.

    子類別加上引擎自己的欄位。欄位名是大寫，和 ``.env`` 一致；不認得的欄位會被拒絕，打錯字會被回報而不是默默忽略。

    Attributes:
        TYPE: the engine type (module name); blank means the same as the ID
            引擎類型（模組名）；空白代表和 ID 相同
        ENABLED: ``False`` turns this engine off without deleting its settings
            ``False`` 時停用這個引擎，但保留設定
        LANGUAGES: the languages this engine may read, overriding the engine's default; empty means the default
            這個引擎可以念的語言，覆寫引擎的預設；空的代表用預設
    """

    model_config = ConfigDict(extra="forbid")

    TYPE: str = ""
    ENABLED: bool = True
    LANGUAGES: frozenset[str] = frozenset()

    @field_validator("LANGUAGES", mode="before")
    @classmethod
    def _split_languages(cls, value: object) -> object:
        """Accept ``"JA,EN"`` as well as a list, upper-case each code and refuse unknown ones.

        接受 ``"JA,EN"`` 或串列，每個語言碼轉大寫，不認得的拒絕。
        """
        if isinstance(value, str):
            value = [part for part in value.split(",") if part.strip()]
        if isinstance(value, (list, tuple, set, frozenset)):
            codes = {str(part).strip().upper() for part in value}
            unknown = sorted(codes - LANGUAGES)
            if unknown:
                raise ValueError(f"不認得的語言碼 {unknown}，只能是 {sorted(LANGUAGES)}")
            return frozenset(codes)
        return value


class TTSEngine(ABC):
    """A speech engine: lists its voices and synthesizes text with one of them.

    語音引擎：列出自己的角色，並用其中一個角色合成文字。

    Instances are shared by every request of the process, so methods must be safe to call from several tasks at
    once.

    實例由整個行程的所有請求共用，所以方法要能被多個 task 同時呼叫。

    Attributes:
        engine_id: the ID in ``TTS_ENGINES`` (lowercase)
            在 ``TTS_ENGINES`` 裡的 ID（小寫）
        settings: the validated settings
            驗證過的設定
        languages: the languages this engine's voices may read
            這個引擎的角色可以念的語言
    """

    #: The settings model; subclasses replace it with their own.
    #: 設定模型；子類別換成自己的。
    SETTINGS: ClassVar[type[EngineSettings]] = EngineSettings
    #: The languages the engine reads when ``LANGUAGES`` is not set.
    #: 沒有設定 ``LANGUAGES`` 時引擎念的語言。
    DEFAULT_LANGUAGES: ClassVar[frozenset[str]] = frozenset()
    #: The human-readable name used in messages, for example ``"VOICEPEAK"``.
    #: 訊息裡用的名稱，例如 ``"VOICEPEAK"``。
    DISPLAY_NAME: ClassVar[str] = ""

    def __init__(self, engine_id: str, settings: EngineSettings) -> None:
        """Create the engine; no request is sent yet.

        建立引擎；還不送出任何請求。

        Args:
            engine_id: the ID in ``TTS_ENGINES`` (lowercase)
                在 ``TTS_ENGINES`` 裡的 ID（小寫）
            settings: the validated settings, an instance of :attr:`SETTINGS`
                驗證過的設定，是 ``SETTINGS`` 的實例
        """
        self.engine_id = engine_id
        self.settings = settings
        self.languages = settings.LANGUAGES or self.DEFAULT_LANGUAGES

    @property
    def label(self) -> str:
        """The name used in user-facing messages.

        給使用者看的訊息裡用的名稱。
        """
        return self.DISPLAY_NAME or self.engine_id

    @abstractmethod
    def retry_policy(self) -> RetryPolicy:
        """Return which failures of this engine are worth retrying.

        回傳這個引擎的哪些失敗值得重試。

        Returns:
            the policy
            重試政策
        """

    @property
    @abstractmethod
    def deadline(self) -> float:
        """The longest time in seconds one synthesis may take, all retries included.

        一次合成最多可以花幾秒，包含所有重試。
        """

    @abstractmethod
    async def list_voices(self) -> list[TTSVoice]:
        """Return the voices of this engine.

        回傳這個引擎的角色。

        Returns:
            the voices; each declares only languages in :attr:`languages`
            角色；每個角色宣告的語言都在 ``languages`` 之內

        Raises:
            TTSEngineError: if the list cannot be fetched
                若取不到清單
        """

    @abstractmethod
    async def synthesize(self, text: str, voice_id: str, language: str) -> TTSAudio:
        """Synthesize ``text`` with one voice, once (no retry).

        用一個角色合成 ``text``，只送一次（不重試）。

        Args:
            text: the plain text to read; not blank
                要念的純文字，不是空白
            voice_id: the engine's own voice ID
                引擎自己的角色 ID
            language: the language code of ``text``; engines that do not need it ignore it
                ``text`` 的語言碼；不需要的引擎可以忽略

        Returns:
            the audio
            音訊

        Raises:
            TTSEngineError: if the synthesis fails
                若合成失敗
        """

    async def aclose(self) -> None:
        """Release connections; the default does nothing.

        釋放連線；預設什麼都不做。
        """
