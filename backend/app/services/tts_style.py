"""Recommend how an AI voice reads a card position: the LLM picks the reading style, the engine interprets it.

推薦 AI 語音念某個卡片位置的方式：LLM 挑念法，引擎解讀。

This layer builds the prompt (the engine's main template plus the note type, language and voice parts), asks the
LLM for JSON in the engine's own style schema and hands the answer back to the engine. It knows no emotion or
parameter of any engine: those live in the engine (:meth:`TTSEngine.style_schema` and friends) and in the templates
under ``prompts/tts/`` (plan ``tts_emotion_FEAT_2026-12-06.md`` §4.4–4.5).

這一層組提示詞（引擎的主模板，加上筆記類型、語言、角色片段），請 LLM 依引擎自己的念法 schema 回 JSON，再把答案
交回引擎。它不知道任何引擎的情緒或參數：那些在引擎（``TTSEngine.style_schema`` 等）與 ``prompts/tts/`` 底下的
模板裡（計畫書 ``tts_emotion_FEAT_2026-12-06.md`` §4.4–4.5）。

How well the style fits is left to the prompts; the answer is only tidied into the engine's format (clamped,
rounded), never checked for content.

念法合不合適交給提示詞；答案只整理成引擎的格式（夾值、取刻度），不另做內容檢查。
"""

import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.core.dependencies import get_template_engine
from app.core.exceptions import LLMGenerationError
from app.infrastructure.llm.routing import route
from app.infrastructure.tts.base import TTSEngine, TTSStyle, TTSVoice
from app.infrastructure.tts.errors import TTSNotSupportedError
from app.services.task_handlers.shared.tts_source import TTSSource

logger = logging.getLogger(__name__)

STYLE_ROUTE = route("tts.style", "AI 語音：念法推薦", capabilities={"llm"})

# The templates keep Jinja's default whitespace (the engine sets no trim_blocks), so block tags leave blank lines.
# 模板沿用 Jinja 預設的空白處理（引擎沒開 trim_blocks），區塊標籤會留下空行。
_BLANK_LINES = re.compile(r"\n[ \t]*(?:\n[ \t]*)+\n")

_SYSTEM_PROMPT = (
    "You are a voice director for a speech synthesizer used in language learning. "
    "Choose how each sentence should be read so it sounds natural in its situation, and answer in strict JSON."
)


@dataclass(frozen=True)
class StyleRecommendation:
    """A reading style the LLM recommended, and why.

    LLM 推薦的念法與理由。

    Attributes:
        style: the style, in the engine's format
            念法，引擎自己的格式
        reason: the LLM's short explanation in Traditional Chinese; may be blank
            LLM 的簡短說明（繁體中文）；可能是空字串
        summary: one line per sentence in the engine's words (:meth:`TTSEngine.style_summary`); blank for a
            sentence read with the defaults
            每句一行、用引擎自己的用語（``style_summary``）；照預設念的句子是空字串
    """

    style: TTSStyle
    reason: str
    summary: tuple[str, ...] = ()


def style_template(engine: TTSEngine) -> str | None:
    """Return the main reading-style template of ``engine``, or ``None`` when it has none.

    回傳 ``engine`` 的念法主模板；沒有時回傳 ``None``。

    The template is ``prompts/tts/<STYLE_KIND>/style.j2``: an engine offers reading styles only when it declares a
    ``STYLE_KIND`` and its template exists.

    模板是 ``prompts/tts/<STYLE_KIND>/style.j2``：引擎宣告了 ``STYLE_KIND`` 而且模板存在，才提供念法。

    Args:
        engine: the engine
            引擎

    Returns:
        the template path relative to the template directory, or ``None``
        相對於模板目錄的路徑，或 ``None``
    """
    if not engine.STYLE_KIND:
        return None
    path = f"prompts/tts/{engine.STYLE_KIND}/style.j2"
    return path if get_template_engine().has_template(path) else None


def supports_style(engine: TTSEngine) -> bool:
    """Return whether ``engine`` offers reading styles (see :func:`style_template`).

    回傳 ``engine`` 是否提供念法（見 ``style_template``）。

    Args:
        engine: the engine
            引擎

    Returns:
        ``True`` when it has a ``STYLE_KIND`` and a main template
        有 ``STYLE_KIND`` 與主模板時為 ``True``
    """
    return style_template(engine) is not None


def build_prompt(
    template: str,
    engine: TTSEngine,
    source: TTSSource,
    field_name: str,
    sentences: Sequence[str],
    voice: TTSVoice,
    controls: Mapping[str, Any],
) -> str:
    """Render the reading-style prompt for one card position and voice.

    渲染某個卡片位置與角色的念法提示詞。

    Args:
        template: the engine's main template (from :func:`style_template`)
            引擎的主模板（來自 ``style_template``）
        engine: the engine
            引擎
        source: the text, its language, the note type and the context fields
            文字、語言、筆記類型與情境欄位
        field_name: the field the audio goes into, for the note type part to branch on
            音檔要放進的欄位，給筆記類型片段分支用
        sentences: the numbered sentences of ``source.text``
            ``source.text`` 編號後的句子
        voice: the voice
            角色
        controls: the engine's :meth:`TTSEngine.style_controls` for the voice
            引擎給這個角色的 ``style_controls``

    Returns:
        the prompt, with runs of blank lines collapsed into one
        提示詞，連續的空行合併成一行

    Raises:
        TemplateEngineError: if a template is broken (a code or deployment error)
            若模板有誤（程式或部署錯誤）
    """
    prompt = get_template_engine().render(
        template,
        engine_type=engine.STYLE_KIND,
        note_type=source.note_type,
        field_name=field_name,
        language=source.language,
        text=source.text,
        sentences=list(sentences),
        context=dict(source.context),
        voice={"id": voice.voice_id, "name": voice.name},
        controls=controls,
    )
    return _BLANK_LINES.sub("\n\n", prompt).strip() + "\n"


def describe(engine: TTSEngine, style: TTSStyle) -> str:
    """Return a one-line summary of ``style`` for the log, sentence by sentence.

    回傳給 log 用的一行念法摘要，逐句列出。

    Args:
        engine: the engine the style belongs to
            念法所屬的引擎
        style: the style
            念法

    Returns:
        for example ``1. ツッコミ 0.6／話速 1.1；2. 預設``
        例如 ``1. ツッコミ 0.6／話速 1.1；2. 預設``
    """
    return _describe(engine.style_summary(style))


def _describe(summary: Sequence[str]) -> str:
    """Join the per-sentence summary lines of a style into one log line.

    把念法逐句的摘要串成一行 log。
    """
    return "；".join(f"{number}. {line or '預設'}" for number, line in enumerate(summary, 1))


async def recommend(
    source: TTSSource, field_name: str, sentences: Sequence[str], voice: TTSVoice, engine: TTSEngine
) -> StyleRecommendation:
    """Ask the LLM how ``voice`` should read ``source``, sentence by sentence.

    請 LLM 推薦 ``voice`` 逐句怎麼念 ``source``。

    The LLM answers ``{"reason", "style"}`` where ``style`` follows the engine's :meth:`TTSEngine.style_schema`;
    the engine then tidies ``style`` with :meth:`TTSEngine.parse_style`. Uses the model of the ``tts.style`` route.

    LLM 回 ``{"reason", "style"}``，``style`` 照引擎的 ``style_schema``；再由引擎的 ``parse_style`` 整理。用
    ``tts.style`` 用途鍵的模型。

    Args:
        source: the text, its language, the note type and the context fields
            文字、語言、筆記類型與情境欄位
        field_name: the field the audio goes into
            音檔要放進的欄位
        sentences: the numbered sentences of ``source.text``; not empty
            ``source.text`` 編號後的句子；不是空的
        voice: the voice; it must belong to ``engine``
            角色；要屬於 ``engine``
        engine: the voice's engine
            角色的引擎

    Returns:
        the recommended style, the LLM's reason and the per-sentence summary
        推薦的念法、LLM 的理由與逐句摘要

    Raises:
        LLMGenerationError: if the LLM's answer is not an object holding a ``style`` object, or the style has nothing
            usable for any sentence
            若 LLM 的回答不是帶 ``style`` 物件的物件，或念法裡任何一句都沒有可用的內容
        LLMServiceError: if the LLM call fails (or a related error)
            若 LLM 呼叫失敗（或同類錯誤）
        TemplateEngineError: if a template is broken
            若模板有誤
        TTSEngineError: if the engine cannot read the voice's controls (``UNREACHABLE``, ``CONFIG`` and so on)
            若引擎讀不到這個角色的控制項（``UNREACHABLE``、``CONFIG`` 等）
        TTSNotSupportedError: if the engine offers no reading styles
            若引擎不提供念法
    """
    template = style_template(engine)
    if template is None:
        raise TTSNotSupportedError(f"{voice.name}沒有念法可以選。")
    controls = await engine.style_controls(voice.voice_id)
    schema = {
        "type": "object",
        "properties": {
            "reason": {"type": "string"},
            "style": await engine.style_schema(voice.voice_id, sentences),
        },
        "required": ["reason", "style"],
        "additionalProperties": False,
    }
    prompt = build_prompt(template, engine, source, field_name, sentences, voice, controls)
    client = await STYLE_ROUTE.client()
    result = await client.generate_structured_data(
        system_prompt=_SYSTEM_PROMPT, user_prompt=prompt, response_schema=schema
    )
    data = result.parsed_data
    style_data = data.get("style") if isinstance(data, Mapping) else None
    if not isinstance(style_data, Mapping):
        logger.warning("念法推薦：%s 回傳的格式不對；原始輸出：%.500s", result.model_name, result.raw_content)
        raise LLMGenerationError(f"模型 {result.model_name} 回傳的格式不對，請再試一次。")
    reason = data.get("reason")
    try:
        style = await engine.parse_style(voice.voice_id, sentences, style_data)
    except ValueError as error:
        logger.warning("念法推薦：%s 的回覆不能用（%s）；原始輸出：%.500s", result.model_name, error, result.raw_content)
        raise LLMGenerationError(f"模型 {result.model_name} 回傳的念法缺少逐句內容，請再試一次。") from error
    summary = tuple(engine.style_summary(style))
    logger.info(
        "念法推薦：%s 念 %s（%d 句），模型 %s：%s",
        voice.full_id,
        source.note_type or "?",
        len(sentences),
        result.model_name,
        _describe(summary),
    )
    return StyleRecommendation(style=style, reason=reason.strip() if isinstance(reason, str) else "", summary=summary)
