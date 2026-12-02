"""Reading a card position aloud: shared by the Telegram flow and the web API.

朗讀卡片的某個位置：TG 流程與網頁 API 共用。

Three steps (plan ``tts_voicepeak_FEAT_2026-12-02.md`` §4.5):

1. :func:`source_for` asks the card's handler what the position reads and in which language.
2. :func:`voice_choice` lists the voices that read that language, default first.
3. :func:`synthesize` synthesizes with one voice (retrying as the engine allows), converts to mp3 and puts the file
   in the upload staging area. Nothing is written to Anki: saving goes through the existing ``add_audio`` action,
   with the returned speaker and avatar.

三個步驟（計畫書 ``tts_voicepeak_FEAT_2026-12-02.md`` §4.5）：

1. ``source_for`` 問卡片的 handler 這個位置念什麼、是哪種語言。
2. ``voice_choice`` 列出能念這個語言的角色，預設角色排第一。
3. ``synthesize`` 用一個角色合成（依引擎允許的方式重試），轉成 mp3，放進上傳暫存區。不寫進 Anki：存檔走現有的
   ``add_audio`` 動作，帶上回傳的說話者與頭像。
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.infrastructure.tts.base import TTSVoice
from app.infrastructure.tts.errors import TTSEngineError, TTSFailureKind, TTSNotSupportedError
from app.infrastructure.tts.registry import TTSRegistry, get_registry
from app.infrastructure.tts.retry import OnRetry, run_with_retry
from app.services import avatar_service
from app.services.media_service import MediaService
from app.services.task_handlers.base import BaseHandler
from app.services.task_handlers.shared.tts_source import TTSSource

logger = logging.getLogger(__name__)

#: The language names used in messages.
#: 訊息裡用的語言名稱。
LANGUAGE_NAMES: dict[str, str] = {"JA": "日文", "EN": "英文", "ZH": "中文"}


@dataclass(frozen=True)
class VoiceChoice:
    """The voices one card position can be read with.

    某個卡片位置可以用的角色。

    Attributes:
        source: the text and its language
            文字與它的語言
        voices: the voices reading that language, default first; never empty
            能念這個語言的角色，預設角色排第一；不會是空的
        default_voice: the full ID of the default voice (the first of ``voices``)
            預設角色的完整 ID（``voices`` 的第一個）
    """

    source: TTSSource
    voices: list[TTSVoice]
    default_voice: str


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


def source_for(handler: BaseHandler, field_name: str, index: str, fields: Mapping[str, Any]) -> TTSSource:
    """Return what a card position reads aloud.

    回傳某個卡片位置要念的內容。

    Args:
        handler: the handler of the note's type
            這個筆記類型的 handler
        field_name: the field the audio goes into
            音檔要寫進的欄位
        index: the slot index from the link
            連結上的位置
        fields: the note's fields, ``{name: {"value": ...}}``
            筆記欄位，``{名稱: {"value": ...}}``

    Returns:
        the text and its language
        文字與它的語言

    Raises:
        AnkiFieldCorruptedError: if a JSON field cannot be parsed
            若 JSON 欄位解析不了
        JsonItemChangedError: if the position points at an answer that does not exist
            若位置指到不存在的回答
        TTSNoTextError: if the position has no text
            若這個位置沒有文字
        TTSNotSupportedError: if the card type or this position has no AI voice
            若卡片類型或這個位置沒有 AI 語音
    """
    resolver = handler.TTS_SOURCE
    source = resolver(field_name, index, fields) if resolver is not None else None
    if source is None:
        raise TTSNotSupportedError(f"這種卡片的「{field_name}」沒有 AI 語音。")
    return source


async def voice_choice(source: TTSSource, *, registry: TTSRegistry | None = None) -> VoiceChoice:
    """Return the voices that can read ``source``, default first.

    回傳能念 ``source`` 的角色，預設角色排第一。

    Args:
        source: the text and its language
            文字與它的語言
        registry: the engines to use; ``None`` means the process-wide registry
            要用的引擎；``None`` 代表整個行程共用的 registry

    Returns:
        the choice
        可選的角色

    Raises:
        TTSEngineError: if every engine reading the language fails to list its voices
            若能念這個語言的引擎全部取不到角色清單
        TTSNotSupportedError: if the card's language has no voice
            若卡片的語言沒有任何角色
    """
    registry = registry or get_registry()
    if source.language is None:
        raise TTSNotSupportedError("這張卡片的語言還不支援 AI 語音。")
    voices = await registry.voices(source.language)
    if not voices:
        raise TTSNotSupportedError(f"{LANGUAGE_NAMES.get(source.language, source.language)}還不支援 AI 語音。")
    default = registry.default_voice_id(source.language, voices) or voices[0].full_id
    return VoiceChoice(source=source, voices=voices, default_voice=default)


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


async def synthesize(
    source: TTSSource,
    voice_id: str,
    *,
    on_retry: OnRetry | None = None,
    registry: TTSRegistry | None = None,
    media: MediaService | None = None,
) -> SynthesizedAudio:
    """Synthesize ``source`` with one voice and put the mp3 in the staging area.

    用一個角色合成 ``source``，把 mp3 放進暫存區。

    Args:
        source: the text and its language
            文字與它的語言
        voice_id: the full voice ID, ``<engine ID>:<voice ID>``
            完整的角色 ID，``<引擎 ID>:<角色 ID>``
        on_retry: awaited before each retry with (attempt number, total attempts)
            每次重試前以（第幾次、共幾次）呼叫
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
        TTSEngineError: if the synthesis fails after the retries the engine allows
            若引擎允許的重試都用完後仍合成失敗
        TTSNotSupportedError: if the voice does not exist or cannot read the language
            若角色不存在或念不了這個語言
    """
    registry = registry or get_registry()
    language = source.language
    voice = await registry.find_voice(voice_id)
    if voice is None:
        raise TTSNotSupportedError(f"找不到角色 {voice_id}，請重新選擇。")
    if language is None or language not in voice.languages:
        raise TTSNotSupportedError(
            f"{voice.name}念不了{LANGUAGE_NAMES.get(language or '', '這張卡片的語言')}，請換一個角色。"
        )
    engine = registry.engine(voice.engine_id)
    if engine is None:  # find_voice only returns voices of enabled engines. find_voice 只回傳啟用引擎的角色。
        raise TTSEngineError(TTSFailureKind.CONFIG, f"語音引擎 {voice.engine_id} 沒有啟用。")
    audio = await run_with_retry(
        lambda: engine.synthesize(source.text, voice.voice_id, language),
        engine.retry_policy(),
        deadline=engine.deadline,
        on_retry=on_retry,
        engine_id=engine.engine_id,
    )
    staged = await (media or MediaService()).stage_as_mp3(audio.data, audio.format)
    logger.info("AI 語音：%s 念了 %d 字（%s），暫存為 %s", voice.full_id, len(source.text), language, staged["filename"])
    return SynthesizedAudio(
        filename=str(staged["filename"]),
        size=int(staged["size"]),  # type: ignore[call-overload]
        speaker=voice.name,
        avatar=avatar_for(voice),
    )
