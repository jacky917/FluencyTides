"""The interface every speech engine implements, and the types shared by the TTS layer.

每個語音引擎都要實作的介面，以及 TTS 這一層共用的型別。

An engine module under ``engines/`` defines one subclass of :class:`TTSEngine` named ``ENGINE`` (the module name is
its type) and a settings model derived from :class:`EngineSettings`. The engine only classifies its own failures into
:class:`~app.infrastructure.tts.errors.TTSEngineError`; retrying is done by the shared outbound layer
(:func:`app.infrastructure.tts.retry.run_with_retry`) according to :meth:`TTSEngine.retry_policy`.

``engines/`` 底下的引擎模組定義一個名為 ``ENGINE`` 的 ``TTSEngine`` 子類別（模組名就是它的類型），以及一個繼承
``EngineSettings`` 的設定模型。引擎只負責把自己的失敗分類成 ``TTSEngineError``；重試由共用的對外請求層
（``run_with_retry``）依 ``TTSEngine.retry_policy`` 執行。

An engine may also support a reading style (plan ``tts_emotion_FEAT_2026-12-06.md`` §4.1.1): how to read the text,
in a format of its own (VOICEPEAK: emotions, speed, pitch, pause and volume per sentence). Outside the engine a style
is opaque: :class:`TTSStyle` only offers ``to_json()`` and ``is_default``.

引擎也可以支援念法（計畫書 ``tts_emotion_FEAT_2026-12-06.md`` §4.1.1）：怎麼念這段文字，格式由引擎自訂
（VOICEPEAK：每句的情緒、語速、音高、停頓與音量）。引擎以外把念法當成不透明的資料：``TTSStyle`` 只提供
``to_json()`` 與 ``is_default``。
"""

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, Literal, get_args

from pydantic import BaseModel, ConfigDict, field_validator

from app.infrastructure.outbound.failure import RetryPolicy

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
class TTSProgress:
    """How far a queued synthesis has got, as the engine's service reports it.

    排隊中的合成進行到哪裡，由引擎的服務回報。

    Attributes:
        jobs_ahead: how many jobs will finish before this one (the running one included); 0 while this one runs
            會比這一個先完成的工作數（含正在處理的）；輪到這一個時為 0
        remaining_seconds: the service's estimate of the seconds left, or ``None`` when it gives none
            服務估計還要幾秒；沒有估計時為 ``None``
    """

    jobs_ahead: int
    remaining_seconds: int | None


#: A callback told the progress of a queued synthesis; its own failures are logged and ignored by the engine.
#: 回調：告知排隊中合成的進度；它自己的失敗由引擎記 log 後忽略。
OnProgress = Callable[[TTSProgress], Awaitable[None]]


class TTSStyle(ABC):
    """How to read a text, in the format of one engine.

    怎麼念一段文字，用某個引擎自己的格式。

    Each engine that supports styles defines an immutable subclass. Code outside the engine passes a style along
    without looking inside: it only needs :meth:`to_json` (for the API and the bot's state) and :attr:`is_default`.

    支援念法的引擎各自定義一個不可變的子類別。引擎以外的程式只轉交念法、不看內容：只需要 ``to_json``（給 API 與 bot
    的狀態）與 ``is_default``。
    """

    @abstractmethod
    def to_json(self) -> dict[str, Any]:
        """Return the style as JSON-ready data, with its ``kind``.

        回傳可轉成 JSON 的念法資料，含 ``kind``。

        Returns:
            the data; :meth:`TTSEngine.check_style` accepts it back
            念法資料；``TTSEngine.check_style`` 可以把它讀回來
        """

    @property
    @abstractmethod
    def is_default(self) -> bool:
        """Whether this style changes nothing from the engine's default reading.

        這個念法是否和引擎預設的念法完全相同。
        """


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
    #: The name of this engine's style format (the web picks its editor by it); ``None`` means no style support.
    #: 這個引擎的念法格式名稱（網頁依它挑編輯元件）；``None`` 代表不支援念法。
    STYLE_KIND: ClassVar[str | None] = None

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
        """Return which failures of this engine are worth retrying, how often, and the total deadline.

        回傳這個引擎的哪些失敗值得重試、重試幾次，以及總時限。

        The deadline (``RetryPolicy.deadline``) is the longest time one synthesis may take, all retries and backoff
        included; set it, so that a stuck service cannot hold a request forever.

        總時限（``RetryPolicy.deadline``）是一次合成最多可以花的時間，包含所有重試與退避；請設定它，服務卡住時請求
        才不會一直掛著。

        Returns:
            the policy of the shared outbound layer
            共用對外請求層的重試政策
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
        """Synthesize ``text`` with one voice, once (no retry).

        用一個角色合成 ``text``，只送一次（不重試）。

        Args:
            text: the plain text to read; not blank
                要念的純文字，不是空白
            voice_id: the engine's own voice ID
                引擎自己的角色 ID
            language: the language of ``text``; engines that do not need it ignore it
                ``text`` 的語言；不需要的引擎可以忽略
            style: how to read it, made by this engine's :meth:`parse_style` or :meth:`check_style`; ``None`` means
                the default reading. Only given to engines whose :attr:`STYLE_KIND` is set.
                怎麼念，由這個引擎的 ``parse_style`` 或 ``check_style`` 產生；``None`` 代表預設的念法。只會傳給有設定
                ``STYLE_KIND`` 的引擎。
            sentences: ``text`` split into the sentences ``style`` was made for; given together with ``style``
                ``text`` 切成的句子，``style`` 就是依它們產生的；和 ``style`` 一起給
            on_progress: awaited while the synthesis is queued or running on the service (engines without a queue
                never call it)
                合成在服務上排隊或執行中時呼叫（沒有佇列的引擎不會呼叫）

        Returns:
            the audio
            音訊

        Raises:
            TTSEngineError: if the synthesis fails
                若合成失敗
        """

    async def style_controls(self, voice_id: str) -> dict[str, Any]:
        """Return what the web shows to edit a style of one voice, for example its emotions and their ranges.

        回傳網頁編輯某個角色的念法時要顯示的控制項，例如它的情緒與範圍。

        Args:
            voice_id: the engine's own voice ID
                引擎自己的角色 ID

        Returns:
            JSON-ready data in this engine's own format
            這個引擎自訂格式、可轉成 JSON 的資料

        Raises:
            NotImplementedError: if this engine has no :attr:`STYLE_KIND`
                若這個引擎沒有 ``STYLE_KIND``
            TTSEngineError: if the engine cannot tell (its service is off, or the voice is gone)
                若引擎無法得知（服務沒開，或角色已經不在）
        """
        raise NotImplementedError(f"{type(self).__name__} 不支援念法")

    async def style_schema(self, voice_id: str, sentences: Sequence[str]) -> dict[str, Any]:
        """Return the JSON Schema an LLM must follow to recommend a style for these sentences.

        回傳 LLM 推薦這些句子的念法時要遵守的 JSON Schema。

        Args:
            voice_id: the engine's own voice ID
                引擎自己的角色 ID
            sentences: the sentences of the text, in order; not empty
                文字的句子，依序排列，不是空的

        Returns:
            the schema of the style part of the answer
            回覆裡念法那一部分的 schema

        Raises:
            NotImplementedError: if this engine has no :attr:`STYLE_KIND`
                若這個引擎沒有 ``STYLE_KIND``
            TTSEngineError: if the engine cannot tell (its service is off, or the voice is gone)
                若引擎無法得知（服務沒開，或角色已經不在）
        """
        raise NotImplementedError(f"{type(self).__name__} 不支援念法")

    async def parse_style(self, voice_id: str, sentences: Sequence[str], data: Mapping[str, Any]) -> TTSStyle:
        """Turn an LLM's answer (following :meth:`style_schema`) into a style, tidying values into range.

        把 LLM 依 ``style_schema`` 給的回覆轉成念法，把數值整理到範圍內。

        Only the format is tidied (clamped, rounded, missing parts filled with defaults); whether the reading suits the
        text is the prompt's job. An answer with nothing usable for any sentence is not tidied into "all defaults":
        that would pass a broken answer off as "read it plainly".

        只整理格式（夾到範圍內、四捨五入、缺的補預設）；念法適不適合這段文字由提示詞負責。任何一句都沒有可用內容的
        回覆不會被整理成「全部預設」：那會把壞掉的回覆當成「照預設念」。

        Args:
            voice_id: the engine's own voice ID
                引擎自己的角色 ID
            sentences: the sentences the answer is about
                回覆針對的句子
            data: the style part of the answer
                回覆裡念法那一部分

        Returns:
            the style
            念法

        Raises:
            NotImplementedError: if this engine has no :attr:`STYLE_KIND`
                若這個引擎沒有 ``STYLE_KIND``
            TTSEngineError: if the engine cannot tell (its service is off, or the voice is gone)
                若引擎無法得知（服務沒開，或角色已經不在）
            ValueError: if the answer has nothing usable for any sentence
                若回覆裡任何一句都沒有可用的內容
        """
        raise NotImplementedError(f"{type(self).__name__} 不支援念法")

    async def check_style(self, voice_id: str, sentences: Sequence[str], data: Mapping[str, Any]) -> TTSStyle:
        """Validate a style sent by a client (``to_json()`` data, possibly edited by the user).

        驗證用戶端送來的念法（``to_json()`` 的資料，可能被使用者改過）。

        Unlike :meth:`parse_style`, nothing out of range is corrected: the client is told, because its screen is
        probably out of date.

        和 ``parse_style`` 不同，超出範圍的值不會被修正，而是告訴用戶端，因為它的畫面多半過時了。

        Args:
            voice_id: the engine's own voice ID
                引擎自己的角色 ID
            sentences: the sentences of the text the style is for
                念法對應的文字的句子
            data: the style data
                念法資料

        Returns:
            the style
            念法

        Raises:
            NotImplementedError: if this engine has no :attr:`STYLE_KIND`
                若這個引擎沒有 ``STYLE_KIND``
            TTSEngineError: with kind ``REJECTED`` if the data does not fit this engine, voice or text; another kind if
                the engine cannot tell
                若資料不符合這個引擎、角色或文字，類型為 ``REJECTED``；引擎無法得知時為其他類型
        """
        raise NotImplementedError(f"{type(self).__name__} 不支援念法")

    def style_summary(self, style: TTSStyle) -> list[str]:
        """Describe a style of this engine in short lines for people, one per sentence.

        用簡短的文字描述這個引擎的念法，每句一行，給人看。

        Args:
            style: a style made by this engine
                這個引擎產生的念法

        Returns:
            one line per sentence; blank for a sentence read the default way
            每句一行；用預設念法的句子是空字串

        Raises:
            NotImplementedError: if this engine has no :attr:`STYLE_KIND`
                若這個引擎沒有 ``STYLE_KIND``
        """
        raise NotImplementedError(f"{type(self).__name__} 不支援念法")

    async def aclose(self) -> None:
        """Release connections; the default does nothing.

        釋放連線；預設什麼都不做。
        """
