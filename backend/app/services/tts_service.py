"""Reading a card position aloud: shared by the Telegram flow and the web API.

朗讀卡片的某個位置：TG 流程與網頁 API 共用。

Three steps (plan ``tts_voicepeak_FEAT_2026-12-02.md`` §4.5):

1. :func:`source_for` asks the card's handler what the position reads (``tts_text``) and in which language
   (``field_language``).
2. :func:`voice_choice` lists the voices that read that language, default first.
3. :func:`synthesize` synthesizes with one voice (retrying as the engine allows), converts to mp3 and puts the file
   in the upload staging area. Nothing is written to Anki: saving goes through the existing ``add_audio`` action,
   with the returned speaker and avatar.

三個步驟（計畫書 ``tts_voicepeak_FEAT_2026-12-02.md`` §4.5）：

1. ``source_for`` 問卡片的 handler 這個位置念什麼（``tts_text``）、是哪種語言（``field_language``）。
2. ``voice_choice`` 列出能念這個語言的角色，預設角色排第一。
3. ``synthesize`` 用一個角色合成（依引擎允許的方式重試），轉成 mp3，放進上傳暫存區。不寫進 Anki：存檔走現有的
   ``add_audio`` 動作，帶上回傳的說話者與頭像。
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.core.exceptions.failure_kind import FailureKind
from app.infrastructure.tts.base import LANGUAGE_NAMES, OnProgress, TTSEngine, TTSStyle, TTSVoice
from app.infrastructure.tts.errors import TTSEngineError, TTSNotSupportedError
from app.infrastructure.tts.registry import TTSRegistry, get_registry
from app.infrastructure.tts.retry import OnRetry, run_with_retry
from app.services import avatar_service, tts_style
from app.services.media_service import MediaService
from app.services.task_handlers.base import BaseHandler
from app.services.task_handlers.shared.field_language import language_of_locale
from app.services.task_handlers.shared.tts_source import TTSSource
from app.infrastructure.tts.sentences import split_sentences
from app.services.tts_style import StyleRecommendation

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class VoiceChoice:
    """The voices one card position can be read with.

    某個卡片位置可以用的角色。

    Attributes:
        source: the text and its language
            文字與它的語言
        voices: the voices reading that language in display order (unstarred first, then starred); never empty
            能念這個語言的角色，依顯示順序（沒標星號的在前、標星號的在後）；不會是空的
        starred: the full IDs of the starred voices in the configured order; empty when none is configured
            標星號的角色完整 ID，照設定的順序；沒有設定時是空的
    """

    source: TTSSource
    voices: tuple[TTSVoice, ...]
    starred: tuple[str, ...]

    def __post_init__(self) -> None:
        """Refuse an empty list of voices, and starred voices that are not in it.

        拒絕空的角色清單，以及不在清單上的星號角色。

        Raises:
            ValueError: if ``voices`` is empty, or a starred voice is not in ``voices``
                若 ``voices`` 是空的，或星號角色不在 ``voices`` 裡
        """
        if not self.voices:
            raise ValueError("VoiceChoice 至少要有一個角色")
        if not set(self.starred) <= {voice.full_id for voice in self.voices}:
            raise ValueError("星號角色要在角色清單裡")

    @property
    def default_voice(self) -> str:
        """The full ID of the default (pre-selected) voice: the first starred one, or the first voice.

        預設（預先選好的）角色的完整 ID：第一個標星號的角色；沒有星號時是第一個角色。
        """
        return self.starred[0] if self.starred else self.voices[0].full_id


@dataclass(frozen=True)
class SynthesizedAudio:
    """A synthesized clip waiting in the staging area, with what ``add_audio`` should record.

    在暫存區等著的合成音檔，以及 ``add_audio`` 要記錄的內容。

    Attributes:
        filename: the staged file name (``web_audio_…mp3``)
            暫存區的檔名（``web_audio_…mp3``）
        size: the size in bytes
            大小，單位位元組
        speaker: the voice's name, written to the card as the speaker
            角色名，寫進卡片當說話者
        avatar: the built-in avatar named after the voice, or blank when there is none
            以角色名命名的內建頭像；沒有時是空字串
    """

    filename: str
    size: int
    speaker: str
    avatar: str


def source_for(
    handler: BaseHandler, field_name: str, index: str, fields: Mapping[str, Any], *, note_type: str
) -> TTSSource:
    """Return what a card position reads aloud, in which language, and the card context for reading styles.

    回傳某個卡片位置要念的內容、語言，以及念法要用的卡片情境。

    The handler's ``tts_text`` gives the text, its ``field_language`` the language tag and its ``tts_context`` the
    context fields; only the languages the AI voice knows (Japanese, English, Chinese) can be read.

    handler 的 ``tts_text`` 給文字、``field_language`` 給語言標籤、``tts_context`` 給情境欄位；只有 AI 語音認得的
    語言（日文、英文、中文）能念。

    Args:
        handler: the handler of the note's type
            這個筆記類型的 handler
        field_name: the field the audio goes into
            音檔要寫進的欄位
        index: the slot index from the link
            連結上的位置
        fields: the note's fields, ``{name: {"value": ...}}``
            筆記欄位，``{名稱: {"value": ...}}``
        note_type: the note's type (Anki ``modelName``), which picks the reading-style prompt's note-type part
            筆記類型（Anki 的 ``modelName``），用來挑念法提示詞的筆記類型片段

    Returns:
        the text, its language, the note type and the context
        文字、語言、筆記類型與情境

    Raises:
        AnkiFieldCorruptedError: if a JSON field cannot be parsed
            若 JSON 欄位解析不了
        JsonItemChangedError: if the position points at an answer that does not exist
            若位置指到不存在的回答
        TTSNoTextError: if the position has no text
            若這個位置沒有文字
        TTSNotSupportedError: if the card type, this position or the card's language has no AI voice
            若卡片類型、這個位置或卡片的語言沒有 AI 語音
    """
    text = handler.tts_text(field_name, index, fields)
    if text is None:
        raise TTSNotSupportedError(f"這種卡片的「{field_name}」沒有 AI 語音。")
    locale = handler.field_language(field_name, fields)
    language = language_of_locale(locale) if locale else None
    if language is None:
        if locale:
            raise TTSNotSupportedError(f"這張卡片的語言是 {locale}，還不支援 AI 語音。")
        raise TTSNotSupportedError("判斷不出這張卡片是什麼語言，還不能用 AI 語音。")
    context = dict(handler.tts_context(field_name, index, fields))
    return TTSSource(text=text, language=language, note_type=note_type, context=context)


async def voice_choice(source: TTSSource, *, registry: TTSRegistry | None = None) -> VoiceChoice:
    """Return the voices that can read ``source``, and which of them are starred.

    回傳能念 ``source`` 的角色，以及哪些標了星號。

    When no voice reads the language and an engine is configured but broken, that is reported as a settings error
    instead of "not supported", so a typo in ``.env`` is not mistaken for a missing feature.

    沒有角色能念這個語言、而且有引擎設定了卻壞掉時，回報成設定錯誤而不是「不支援」，免得把 ``.env`` 打錯字誤會成功能
    還沒有。

    Args:
        source: the text and its language
            文字與它的語言
        registry: the engines to use; ``None`` means the process-wide registry
            要用的引擎；``None`` 代表整個行程共用的 registry

    Returns:
        the choice
        可選的角色

    Raises:
        TTSEngineError: if every engine reading the language fails to list its voices (``UNREACHABLE`` and so on), or
            an engine is misconfigured and no voice reads the language (``CONFIG``)
            若能念這個語言的引擎全部取不到角色清單（``UNREACHABLE`` 等），或有引擎設定錯誤而沒有角色能念這個語言
            （``CONFIG``）
        TTSNotSupportedError: if no engine reads the card's language
            若沒有引擎能念卡片的語言
    """
    registry = registry or get_registry()
    voices = await registry.voices(source.language)
    if not voices:
        broken = registry.misconfigured()
        if broken:
            status = broken[0]
            raise TTSEngineError(
                f"語音引擎 {status.engine_id} 的設定有誤：{status.reason}", kind=FailureKind.CONFIG, engine_id=status.engine_id
            )
        raise TTSNotSupportedError(f"{LANGUAGE_NAMES[source.language]}還不支援 AI 語音。")
    starred = registry.starred_voice_ids(source.language, voices)
    return VoiceChoice(source=source, voices=tuple(voices), starred=tuple(starred))


def avatar_for(voice: TTSVoice) -> str:
    """Return the built-in avatar named after the voice (for example ``弦巻マキ.jpg``), or blank.

    回傳以角色名命名的內建頭像（例如 ``弦巻マキ.jpg``）；沒有就回傳空字串。

    Args:
        voice: the voice
            角色

    Returns:
        the avatar file name, or ``""`` when the avatar folder has none for this voice
        頭像檔名；頭像資料夾裡沒有這個角色的頭像時為 ``""``
    """
    return next((name for name in avatar_service.web_avatars() if avatar_service.speaker_of(name) == voice.name), "")


async def _voice_engine(source: TTSSource, voice_id: str, registry: TTSRegistry) -> tuple[TTSVoice, TTSEngine]:
    """Find a voice that can read ``source``, and its engine.

    找出能念 ``source`` 的角色與它的引擎。

    Raises:
        TTSEngineError: if the engine cannot list its voices or is not enabled
            若引擎取不到角色清單或沒有啟用
        TTSNotSupportedError: if the voice does not exist or cannot read the language
            若角色不存在或念不了這個語言
    """
    voice = await registry.find_voice(voice_id)
    if voice is None:
        raise TTSNotSupportedError(f"找不到角色 {voice_id}，請重新選擇。")
    if source.language not in voice.languages:
        raise TTSNotSupportedError(f"{voice.name}念不了{LANGUAGE_NAMES[source.language]}，請換一個角色。")
    engine = registry.engine(voice.engine_id)
    if engine is None:
        # Defensive: find_voice only returns voices of enabled engines.
        # 防禦性檢查：find_voice 只回傳啟用引擎的角色。
        raise TTSEngineError(f"語音引擎 {voice.engine_id} 沒有啟用。", kind=FailureKind.CONFIG, engine_id=voice.engine_id)
    return voice, engine


def offers_style(voice: TTSVoice, *, registry: TTSRegistry | None = None) -> bool:
    """Return whether ``voice`` can be read with a reading style, without asking its engine anything.

    回傳 ``voice`` 能不能帶念法念，不向引擎發任何請求。

    Unlike :func:`style_info` this only looks at the engine's type, so the Telegram voice list stays as quick as
    before; a voice whose controls turn out to be unreadable fails later, at the recommendation.

    和 ``style_info`` 不同，這裡只看引擎的種類，TG 的角色清單和以前一樣快；控制項讀不到的角色會在推薦時才失敗。

    Args:
        voice: the voice
            角色
        registry: the engines to use; ``None`` means the process-wide registry
            要用的引擎；``None`` 代表整個行程共用的 registry

    Returns:
        ``True`` when the voice's engine is enabled and offers reading styles
        角色的引擎有啟用而且提供念法時為 ``True``
    """
    engine = (registry or get_registry()).engine(voice.engine_id)
    return engine is not None and tts_style.supports_style(engine)


async def style_info(voice: TTSVoice, *, registry: TTSRegistry | None = None) -> dict[str, Any] | None:
    """Return the reading-style controls the web shows for ``voice``, or ``None`` when it has no reading styles.

    回傳網頁要為 ``voice`` 顯示的念法控制項；沒有念法時回傳 ``None``。

    A voice whose controls cannot be read right now (the engine went down after listing its voices) is shown
    without reading styles rather than failing the whole dialog; the failure is logged.

    暫時讀不到控制項的角色（引擎在列出角色之後掛掉）顯示成沒有念法，而不是讓整個對話框失敗；失敗會記在 log。

    Args:
        voice: the voice
            角色
        registry: the engines to use; ``None`` means the process-wide registry
            要用的引擎；``None`` 代表整個行程共用的 registry

    Returns:
        ``{"kind", "controls"}`` (the engine's ``STYLE_KIND`` and :meth:`TTSEngine.style_controls`), or ``None``
        ``{"kind", "controls"}``（引擎的 ``STYLE_KIND`` 與 ``style_controls``），或 ``None``
    """
    engine = (registry or get_registry()).engine(voice.engine_id)
    if engine is None or not tts_style.supports_style(engine):
        return None
    try:
        controls = await engine.style_controls(voice.voice_id)
    except TTSEngineError as error:
        logger.warning("AI 語音：讀不到 %s 的念法控制項（%s），先不提供念法", voice.full_id, error.message)
        return None
    return {"kind": engine.STYLE_KIND, "controls": controls}


async def recommend_style(
    source: TTSSource, field_name: str, voice_id: str, *, registry: TTSRegistry | None = None
) -> StyleRecommendation:
    """Ask the LLM how one voice should read ``source``, sentence by sentence.

    請 LLM 推薦某個角色逐句怎麼念 ``source``。

    Args:
        source: the text, its language, the note type and the context
            文字、語言、筆記類型與情境
        field_name: the field the audio goes into
            音檔要寫進的欄位
        voice_id: the full voice ID, ``<engine ID>:<voice ID>``
            完整的角色 ID，``<引擎 ID>:<角色 ID>``
        registry: the engines to use; ``None`` means the process-wide registry
            要用的引擎；``None`` 代表整個行程共用的 registry

    Returns:
        the recommended style and the LLM's reason
        推薦的念法與 LLM 的理由

    Raises:
        LLMGenerationError: if the LLM's answer has the wrong shape
            若 LLM 的回答格式不對
        LLMServiceError: if the LLM call fails (or a related error)
            若 LLM 呼叫失敗（或同類錯誤）
        TemplateEngineError: if a prompt template is broken
            若提示詞模板有誤
        TTSEngineError: if the engine cannot list its voices or read the voice's controls, or is not enabled
            若引擎取不到角色清單或這個角色的控制項，或沒有啟用
        TTSNotSupportedError: if the voice does not exist, cannot read the language or has no reading styles
            若角色不存在、念不了這個語言，或沒有念法
    """
    voice, engine = await _voice_engine(source, voice_id, registry or get_registry())
    return await tts_style.recommend(source, field_name, split_sentences(source.text), voice, engine)


async def synthesize(
    source: TTSSource,
    voice_id: str,
    *,
    style: TTSStyle | Mapping[str, Any] | None = None,
    on_retry: OnRetry | None = None,
    on_progress: OnProgress | None = None,
    registry: TTSRegistry | None = None,
    media: MediaService | None = None,
) -> SynthesizedAudio:
    """Synthesize ``source`` with one voice and put the mp3 in the staging area.

    用一個角色合成 ``source``，把 mp3 放進暫存區。

    Without ``style`` the engine is called exactly as before reading styles existed. A ``style`` sent by a client
    (a mapping) is first checked by the engine's :meth:`TTSEngine.check_style` against the sentences of
    ``source.text``; a :class:`TTSStyle` (the ``style`` of :func:`recommend_style`'s result) is used as is.

    沒有 ``style`` 時，對引擎的呼叫和有念法之前完全一樣。用戶端送來的 ``style``（字典／mapping）先交給引擎的
    ``check_style`` 對照 ``source.text`` 的句子檢查；``TTSStyle``（``recommend_style`` 結果裡的 ``style``）直接用。

    Args:
        source: the text and its language
            文字與它的語言
        voice_id: the full voice ID, ``<engine ID>:<voice ID>``
            完整的角色 ID，``<引擎 ID>:<角色 ID>``
        style: the reading style; ``None`` reads with the engine's defaults
            念法；``None`` 用引擎的預設念
        on_retry: awaited before each retry with (attempt number, total attempts)
            每次重試前以（第幾次、共幾次）呼叫
        on_progress: awaited with the queue position while a styled synthesis waits (engines that queue); only used
            with ``style``
            帶念法的合成在排隊時以排隊狀況呼叫（會排隊的引擎）；只在有 ``style`` 時使用
        registry: the engines to use; ``None`` means the process-wide registry
            要用的引擎；``None`` 代表整個行程共用的 registry
        media: the media service holding the staging area; ``None`` means a new one
            管理暫存區的媒體服務；``None`` 代表新建一個

    Returns:
        the staged clip, with the speaker and avatar for ``add_audio``
        暫存好的音檔，以及給 ``add_audio`` 的說話者與頭像

    Raises:
        MediaConvertFailedError: if converting to mp3 fails
            若轉 mp3 失敗
        MediaConverterUnavailableError: if the backend cannot find or start ffmpeg
            若後端找不到或無法啟動 ffmpeg
        MediaTooLargeError: if the mp3 exceeds the audio size limit
            若 mp3 超過音檔的大小上限
        OSError: if the staging directory cannot be written
            若暫存目錄寫不進去
        TTSEngineError: if the engine cannot list its voices, is not enabled, rejects ``style`` (``REJECTED``), or
            the synthesis still fails after the retries the engine allows
            若引擎取不到角色清單、沒有啟用、不接受 ``style``（``REJECTED``），或引擎允許的重試都用完後仍合成失敗
        TTSNotSupportedError: if the voice does not exist, cannot read the language, or ``style`` is given for a
            voice without reading styles
            若角色不存在、念不了這個語言，或給了 ``style`` 但角色沒有念法
    """
    voice, engine = await _voice_engine(source, voice_id, registry or get_registry())
    options: dict[str, Any] = {}
    if style is not None:
        if not tts_style.supports_style(engine):
            raise TTSNotSupportedError(f"{voice.name}沒有念法可以選，請重新整理後再試，或改成不帶念法生成。")
        sentences = split_sentences(source.text)
        if not isinstance(style, TTSStyle):
            style = await engine.check_style(voice.voice_id, sentences, style)
        options = {"style": style, "sentences": sentences, "on_progress": on_progress}
    audio = await run_with_retry(
        engine,
        lambda: engine.synthesize(source.text, voice.voice_id, source.language, **options),
        action=f"synthesize voice={voice.voice_id}",
        on_retry=on_retry,
    )
    staged = await (media or MediaService()).stage_as_mp3(audio.data, audio.format)
    logger.info(
        "AI 語音：%s 念了 %d 字（%s%s），暫存為 %s",
        voice.full_id,
        len(source.text),
        source.language,
        f"，念法：{tts_style.describe(engine, options['style'])}" if options else "",
        staged["filename"],
    )
    return SynthesizedAudio(
        filename=staged["filename"], size=staged["size"], speaker=voice.name, avatar=avatar_for(voice)
    )
