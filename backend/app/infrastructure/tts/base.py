"""The interface every speech engine implements, and the types shared by the TTS layer.

每個語音引擎都要實作的介面，以及 TTS 這一層共用的型別。

An engine module under ``engines/`` defines one subclass of :class:`TTSEngine` named ``ENGINE`` (the module name is
its type) and a settings model derived from :class:`EngineSettings`. The engine only classifies its own failures into
:class:`~app.infrastructure.tts.errors.TTSEngineError`; retrying is done by
:func:`app.infrastructure.tts.retry.run_with_retry` according to :meth:`TTSEngine.retry_policy`.

``engines/`` 底下的引擎模組定義一個名為 ``ENGINE`` 的 ``TTSEngine`` 子類別（模組名就是它的類型），以及一個繼承
``EngineSettings`` 的設定模型。引擎只負責把自己的失敗分類成 ``TTSEngineError``；重試由 ``run_with_retry`` 依
``TTSEngine.retry_policy`` 執行。
"""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from typing import ClassVar, Literal, get_args

from pydantic import BaseModel, ConfigDict, field_validator

from app.infrastructure.tts.errors import TTSFailureKind

#: A language a voice can read (the same codes as the trilingual cards).
#: 角色可以念的語言（和三語卡相同的語言碼）。
Language = Literal["ZH", "JA", "EN"]

#: Every language code, for validating settings.
#: 所有語言碼，用來驗證設定。
LANGUAGES: frozenset[Language] = frozenset(get_args(Language))

#: The language names used in user-facing messages.
#: 給使用者看的訊息裡用的語言名稱。
LANGUAGE_NAMES: dict[Language, str] = {"JA": "日文", "EN": "英文", "ZH": "中文"}


@dataclass(frozen=True)
class VoiceRef:
    """The full ID of a voice outside the engine layer: ``<engine ID>:<voice ID>``.

    引擎層以外使用的角色完整 ID：``<引擎 ID>:<角色 ID>``。

    The engine ID is case-insensitive (stored lowercase, like the registry); the voice ID is the engine's own and keeps
    its case.

    引擎 ID 不分大小寫（存成小寫，和 registry 一致）；角色 ID 是引擎自己的，保留大小寫。

    Attributes:
        engine_id: the engine's ID in ``TTS_ENGINES``, lowercase
            引擎在 ``TTS_ENGINES`` 裡的 ID，小寫
        voice_id: the engine's own voice ID; not blank
            引擎自己的角色 ID，不是空白
    """

    engine_id: str
    voice_id: str

    def __post_init__(self) -> None:
        """Lower-case the engine ID and refuse blank parts.

        把引擎 ID 轉小寫，拒絕空白的部分。

        Raises:
            ValueError: if either part is blank or the engine ID contains ``:``
                若任一部分是空白，或引擎 ID 含 ``:``
        """
        engine_id = self.engine_id.strip().lower()
        voice_id = self.voice_id.strip()
        if not engine_id or not voice_id or ":" in engine_id:
            raise ValueError(f"角色 ID 要寫成 <引擎 ID>:<角色 ID>，例如 voicepeak:maki（收到 {self.engine_id}:{self.voice_id}）")
        object.__setattr__(self, "engine_id", engine_id)
        object.__setattr__(self, "voice_id", voice_id)

    @classmethod
    def parse(cls, value: str) -> "VoiceRef":
        """Parse ``<engine ID>:<voice ID>``.

        解析 ``<引擎 ID>:<角色 ID>``。

        Args:
            value: the full voice ID
                完整的角色 ID

        Returns:
            the reference
            角色參照

        Raises:
            ValueError: if ``value`` has no ``:`` or a blank part
                若 ``value`` 沒有 ``:`` 或有空白的部分
        """
        engine_id, separator, voice_id = value.strip().partition(":")
        if not separator:
            raise ValueError(f"角色 ID 要寫成 <引擎 ID>:<角色 ID>，例如 voicepeak:maki（收到 {value!r}）")
        return cls(engine_id, voice_id)

    def __str__(self) -> str:
        """Return ``<engine ID>:<voice ID>``.

        回傳 ``<引擎 ID>:<角色 ID>``。
        """
        return f"{self.engine_id}:{self.voice_id}"


@dataclass(frozen=True)
class TTSVoice:
    """One voice of one engine.

    某個引擎的一個角色。

    Attributes:
        ref: the full ID
            完整 ID
        name: the display name, also written to the card as the speaker
            顯示名稱，也會寫進卡片當說話者
        languages: the languages this voice may read; not empty
            這個角色可以念的語言，不是空的
    """

    ref: VoiceRef
    name: str
    languages: frozenset[Language]

    @property
    def engine_id(self) -> str:
        """The engine's ID in ``TTS_ENGINES``.

        引擎在 ``TTS_ENGINES`` 裡的 ID。
        """
        return self.ref.engine_id

    @property
    def voice_id(self) -> str:
        """The engine's own voice ID.

        引擎自己的角色 ID。
        """
        return self.ref.voice_id

    @property
    def full_id(self) -> str:
        """The ID used outside the engine layer: ``<engine_id>:<voice_id>``.

        引擎層以外使用的 ID：``<engine_id>:<voice_id>``。
        """
        return str(self.ref)


@dataclass(frozen=True)
class TTSAudio:
    """Synthesized audio.

    合成出來的音訊。

    Attributes:
        data: the audio bytes; not empty
            音訊的位元組，不是空的
        format: the file extension of the format
            格式的副檔名
    """

    data: bytes
    format: Literal["wav"]


@dataclass(frozen=True)
class RetryPolicy:
    """Which failures to retry, and how.

    要重試哪些失敗，以及怎麼重試。

    Attributes:
        retry_on: the failure kinds worth sending again; each must be retryable (``TTSFailureKind.retryable``)
            值得再送一次的失敗類型；每一種都要是可重試的（``TTSFailureKind.retryable``）
        max_retries: the number of retries after the first attempt; not negative
            第一次之後最多重試幾次，不可為負數
        base_delay: the wait before the first retry in seconds; it doubles each time; not negative
            第一次重試前等幾秒，之後每次加倍，不可為負數
    """

    retry_on: frozenset[TTSFailureKind]
    max_retries: int = 2
    base_delay: float = 1.0

    def __post_init__(self) -> None:
        """Refuse negative numbers and kinds that are never safe to retry.

        拒絕負數，以及重送一定不安全的類型。

        Raises:
            ValueError: if a number is negative or a kind in ``retry_on`` is not retryable
                若有負數，或 ``retry_on`` 裡有不可重試的類型
        """
        if self.max_retries < 0 or self.base_delay < 0:
            raise ValueError("max_retries 與 base_delay 不可為負數")
        unsafe = sorted(kind for kind in self.retry_on if not kind.retryable)
        if unsafe:
            raise ValueError(f"這些失敗類型重送不安全，不能放進 retry_on：{unsafe}")

    @property
    def total_backoff(self) -> float:
        """The seconds spent waiting between attempts when every retry is used.

        重試全部用完時，各次嘗試之間總共等了幾秒。
        """
        return sum(self.base_delay * 2**i for i in range(self.max_retries))


class EngineSettings(BaseModel):
    """The settings every engine accepts, read from ``TTS_ENGINES__<ID>__<FIELD>``.

    每個引擎都接受的設定，讀自 ``TTS_ENGINES__<ID>__<欄位>``。

    Subclasses add the engine's own fields. Field names are upper case, as in ``.env``; unknown fields are refused so
    that a typo is reported instead of silently ignored. Instances are immutable, because one engine is shared by the
    whole process.

    子類別加上引擎自己的欄位。欄位名是大寫，和 ``.env`` 一致；不認得的欄位會被拒絕，打錯字會被回報而不是默默忽略。
    實例不可變，因為一個引擎由整個行程共用。

    Attributes:
        TYPE: the engine type (module name); blank means the same as the ID
            引擎類型（模組名）；空白代表和 ID 相同
        ENABLED: ``False`` turns this engine off without deleting its settings
            ``False`` 時停用這個引擎，但保留設定
        LANGUAGES: the languages this engine may read, overriding the engine's default; empty means the default
            這個引擎可以念的語言，覆寫引擎的預設；空的代表用預設
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    TYPE: str = ""
    ENABLED: bool = True
    LANGUAGES: frozenset[Language] = frozenset()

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
        settings: the validated settings, an instance of :attr:`SETTINGS`
            驗證過的設定，是 ``SETTINGS`` 的實例
        languages: the languages this engine's voices may read; not empty
            這個引擎的角色可以念的語言，不是空的
    """

    #: The settings model; subclasses replace it with their own.
    #: 設定模型；子類別換成自己的。
    SETTINGS: ClassVar[type[EngineSettings]] = EngineSettings
    #: The languages the engine reads when ``LANGUAGES`` is not set.
    #: 沒有設定 ``LANGUAGES`` 時引擎念的語言。
    DEFAULT_LANGUAGES: ClassVar[frozenset[Language]] = frozenset()
    #: The human-readable name used in messages, for example ``"VOICEPEAK"``.
    #: 訊息裡用的名稱，例如 ``"VOICEPEAK"``。
    DISPLAY_NAME: ClassVar[str] = ""

    def __init__(self, engine_id: str, settings: EngineSettings) -> None:
        """Create the engine; no request is sent yet.

        建立引擎；還不送出任何請求。

        Args:
            engine_id: the ID in ``TTS_ENGINES`` (lowercase)
                在 ``TTS_ENGINES`` 裡的 ID（小寫）
            settings: the validated settings
                驗證過的設定

        Raises:
            TypeError: if ``settings`` is not an instance of :attr:`SETTINGS`
                若 ``settings`` 不是 ``SETTINGS`` 的實例
            ValueError: if the engine would read no language (neither ``LANGUAGES`` nor a default)
                若引擎沒有任何可以念的語言（既沒設定 ``LANGUAGES`` 也沒有預設）
        """
        if not isinstance(settings, self.SETTINGS):
            raise TypeError(f"{type(self).__name__} 的設定要是 {self.SETTINGS.__name__}，收到 {type(settings).__name__}")
        self.engine_id = engine_id
        self.settings = settings
        self.languages: frozenset[Language] = settings.LANGUAGES or self.DEFAULT_LANGUAGES
        if not self.languages:
            raise ValueError("這個引擎沒有可以念的語言：請設定 LANGUAGES")

    @property
    def label(self) -> str:
        """The name used in user-facing messages.

        給使用者看的訊息裡用的名稱。
        """
        return self.DISPLAY_NAME or self.engine_id

    def voice(self, voice_id: str, name: str) -> TTSVoice:
        """Build a voice of this engine that reads this engine's languages.

        建立這個引擎的一個角色，可以念這個引擎的語言。

        Args:
            voice_id: the engine's own voice ID
                引擎自己的角色 ID
            name: the display name
                顯示名稱

        Returns:
            the voice
            角色
        """
        return TTSVoice(ref=VoiceRef(self.engine_id, voice_id), name=name, languages=self.languages)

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
        """The longest time in seconds one synthesis may take, all retries and backoff included.

        一次合成最多可以花幾秒，包含所有重試與退避。
        """

    @abstractmethod
    async def list_voices(self) -> Sequence[TTSVoice]:
        """Return the voices of this engine.

        回傳這個引擎的角色。

        Returns:
            the voices, not empty; each declares only languages in :attr:`languages`
            角色，不是空的；每個角色宣告的語言都在 ``languages`` 之內

        Raises:
            TTSEngineError: if the list cannot be fetched or is empty
                若取不到清單，或清單是空的
        """

    @abstractmethod
    async def synthesize(self, text: str, voice_id: str, language: Language) -> TTSAudio:
        """Synthesize ``text`` with one voice, once (no retry).

        用一個角色合成 ``text``，只送一次（不重試）。

        Args:
            text: the plain text to read; not blank
                要念的純文字，不是空白
            voice_id: the engine's own voice ID
                引擎自己的角色 ID
            language: the language of ``text``; engines that do not need it ignore it
                ``text`` 的語言；不需要的引擎可以忽略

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
