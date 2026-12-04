"""Official Chinese translations for verb child cards, with the LLM as fallback.

動詞子卡的官方繁體中文翻譯，LLM 只當保底。

The local card scripts may attach ``official_translation`` (the game's
own Traditional Chinese text) to each ``context_dialogue`` block. These
helpers make sure such text always wins: a block that has one never uses
the LLM's translation, whatever the LLM returns, and only blocks without
one take the LLM's. Blocks from older scripts carry no key at all and
behave exactly as before (everything comes from the LLM).

本機建卡腳本可以在 ``context_dialogue`` 的每一塊附上 ``official_translation``
（遊戲中文版的繁體中文）。這裡的函式保證官方中文一定優先：有官方中文的塊，
不論 LLM 回傳什麼都不採用 LLM 的翻譯，只有沒有官方中文的塊才用 LLM 的。
舊腳本送來的塊沒有這個鍵，行為和以前完全一樣（全部由 LLM 翻）。
"""

import logging
from collections.abc import Iterable
from typing import NamedTuple

from app.services.task_handlers.shared.cloze_positioning import assemble_dialog_turns

logger = logging.getLogger(__name__)

OFFICIAL_TRANSLATION_KEY = "official_translation"


class ChildTranslations(NamedTuple):
    """The translated parts of one pair of verb child cards.

    一組動詞子卡中與翻譯有關的部分。

    Attributes:
        dialog_turns: the Context card's dialog turns, cut to the kept
            range, each with its final translation
            Context 卡的對話回合，已截到保留範圍，每一句都帶最終翻譯
        cloze_translation: the Cloze card's ``Translation`` field, with
            line breaks replaced by spaces; may be empty
            Cloze 卡的 ``Translation`` 欄位，換行已換成空格；可為空字串
    """

    dialog_turns: list[dict]
    cloze_translation: str


def official_text(block: dict) -> str | None:
    """Return the official translation of one dialog block, or ``None``.

    回傳一塊對話的官方中文；沒有時回傳 ``None``。

    Args:
        block: one ``context_dialogue`` item
            ``context_dialogue`` 的一個元素

    Returns:
        the stripped official text; ``None`` when the key is missing, not a
        string, or blank
        去掉前後空白的官方中文；鍵不存在、不是字串或只有空白時為 ``None``
    """
    value = block.get(OFFICIAL_TRANSLATION_KEY)
    if not isinstance(value, str):
        return None
    return value.strip() or None


def official_translations(context_dialogue: list[dict]) -> dict[int, str]:
    """Map each block index that has an official translation to that text.

    把有官方中文的每一塊對應成「索引 → 官方中文」。

    Args:
        context_dialogue: the context dialog blocks
            上下文對話的各塊

    Returns:
        the official texts keyed by 0-based block index; empty when no block
        has one
        以 0-based 塊索引為鍵的官方中文；沒有任何一塊有官方中文時為空字典
    """
    texts: dict[int, str] = {}
    for i, block in enumerate(context_dialogue):
        text = official_text(block)
        if text is not None:
            texts[i] = text
    return texts


def prompt_flags(context_dialogue: list[dict]) -> dict[str, object]:
    """Return the template variables that describe the official translations.

    回傳描述官方中文狀況的範本變數。

    A block whose ``official_translation`` is neither a string nor
    ``None`` is logged as a warning and counted as having none.

    ``official_translation`` 既不是字串也不是 ``None`` 的塊會記一筆
    warning，並視為沒有官方中文。

    Args:
        context_dialogue: the context dialog blocks
            上下文對話的各塊

    Returns:
        ``missing_ids`` (the indexes the LLM must translate),
        ``has_official`` (whether any block has an official translation),
        and ``target_has_official`` (whether the target block has one)
        ``missing_ids``（需要 LLM 翻譯的索引）、``has_official``（是否有任何
        一塊有官方中文）與 ``target_has_official``（目標塊是否有官方中文）
    """
    for i, block in enumerate(context_dialogue):
        value = block.get(OFFICIAL_TRANSLATION_KEY)
        if value is not None and not isinstance(value, str):
            logger.warning(
                "第 %d 塊的 official_translation 不是字串（%s），當成沒有官方中文",
                i, type(value).__name__,
            )
    official = official_translations(context_dialogue)
    target_id = next((i for i, b in enumerate(context_dialogue) if b.get("is_target")), None)
    return {
        "missing_ids": [i for i in range(len(context_dialogue)) if i not in official],
        "has_official": bool(official),
        "target_has_official": target_id in official,
    }


def format_context_line(index: int, block: dict) -> str:
    """Return the prompt text for one dialog block.

    回傳一塊對話在提示詞裡的文字。

    The first line is ``[index] speaker: text``. A block with an official
    translation gets a second, indented line that shows it.

    第一行是 ``[index] 說話者: 日文``。有官方中文的塊多一行縮排的官方中文。

    Args:
        index: the block's 0-based index in ``context_dialogue``
            這一塊在 ``context_dialogue`` 中的 0-based 索引
        block: the dialog block
            對話塊

    Returns:
        one or two lines without a trailing newline
        一到兩行文字，結尾不含換行
    """
    line = f"[{index}] {block.get('speaker', '-')}: {block.get('text', '')}"
    text = official_text(block)
    if text is None:
        return line
    return f"{line}\n    （官方中文：{text}）"


def merge_translations(
    context_dialogue: list[dict],
    llm_translations: Iterable[tuple[int, str]],
) -> dict[int, str]:
    """Combine official and LLM translations, official always winning.

    合併官方中文與 LLM 翻譯，官方中文一律優先。

    An LLM translation is used only for an index inside ``context_dialogue``
    whose block has no official translation; every other LLM entry is
    dropped.

    只有落在 ``context_dialogue`` 範圍內、而且該塊沒有官方中文的索引，才採用
    LLM 的翻譯；其餘的 LLM 項目一律丟棄。

    Args:
        context_dialogue: the context dialog blocks
            上下文對話的各塊
        llm_translations: ``(index, translation)`` pairs returned by the LLM;
            may be empty
            LLM 回傳的 ``(索引, 翻譯)``，可為空

    Returns:
        the translations keyed by 0-based block index
        以 0-based 塊索引為鍵的翻譯
    """
    official = official_translations(context_dialogue)
    merged = {
        index: text
        for index, text in llm_translations
        if 0 <= index < len(context_dialogue) and index not in official
    }
    merged.update(official)
    return merged


def target_translation(context_dialogue: list[dict], llm_translation: str) -> str:
    """Return the translation for the cloze card's target sentence.

    回傳克漏字卡目標句的翻譯。

    Args:
        context_dialogue: the context dialog blocks
            上下文對話的各塊
        llm_translation: the LLM's translation of the target sentence; may
            be empty
            LLM 對目標句的翻譯，可為空字串

    Returns:
        the target block's official translation when it has one, otherwise
        ``llm_translation``
        目標塊有官方中文時回傳官方中文，否則回傳 ``llm_translation``
    """
    for block in context_dialogue:
        if block.get("is_target"):
            text = official_text(block)
            if text is not None:
                return text
            break
    return llm_translation


def normalize_kept_range(start_id: int, end_id: int) -> tuple[int, int]:
    """Return the LLM's kept range with its ends in order.

    回傳兩端順序正確的 LLM 保留範圍。

    A range whose start is after its end is swapped and logged as a
    warning. Ends outside the dialog are clamped later by
    ``assemble_dialog_turns``.

    起點在終點之後的範圍會對調兩端，並記一筆 warning。超出對話範圍的端點
    之後由 ``assemble_dialog_turns`` 夾回。

    Args:
        start_id: the first kept block index from the LLM, inclusive
            LLM 回傳的保留起點索引，含
        end_id: the last kept block index from the LLM, inclusive
            LLM 回傳的保留終點索引，含

    Returns:
        ``(start, end)`` with ``start <= end``
        ``start <= end`` 的 ``(起點, 終點)``
    """
    if start_id <= end_id:
        return start_id, end_id
    logger.warning("LLM 回傳的 kept_range 起點 %d 大於終點 %d，已對調兩端", start_id, end_id)
    return end_id, start_id


def assemble_child_translations(
    context_dialogue: list[dict],
    llm_translations: Iterable[tuple[int, str]],
    kept_range: tuple[int, int],
    llm_cloze_translation: str,
) -> ChildTranslations:
    """Build the translated parts of the Context and Cloze cards.

    組出 Context 卡與 Cloze 卡中與翻譯有關的部分。

    Official translations always win; the LLM's are used only for blocks
    without one. The dialog is cut to ``kept_range`` (swapped if
    reversed, widened to the target, and clamped to the dialog). An empty
    Cloze translation is logged as a warning.

    官方中文一律優先，只有沒有官方中文的塊才用 LLM 的翻譯。對話截到
    ``kept_range``（寫反時對調、擴展到包含目標句、夾回對話範圍內）。
    Cloze 翻譯是空字串時記一筆 warning。

    Args:
        context_dialogue: the context dialog blocks
            上下文對話的各塊
        llm_translations: ``(index, translation)`` pairs returned by the LLM;
            may be empty
            LLM 回傳的 ``(索引, 翻譯)``，可為空
        kept_range: ``(start_id, end_id)`` returned by the LLM, both
            inclusive
            LLM 回傳的 ``(start_id, end_id)``，含頭尾
        llm_cloze_translation: the LLM's translation of the target
            sentence; may be empty
            LLM 對目標句的翻譯，可為空字串

    Returns:
        the Context card's dialog turns and the Cloze card's translation
        Context 卡的對話回合與 Cloze 卡的翻譯
    """
    llm_pairs = list(llm_translations)
    translation_map = merge_translations(context_dialogue, llm_pairs)
    start_id, end_id = normalize_kept_range(*kept_range)
    dialog_turns = assemble_dialog_turns(context_dialogue, translation_map, (start_id, end_id))

    cloze_translation = target_translation(context_dialogue, llm_cloze_translation).replace("\n", " ")
    if not cloze_translation.strip():
        logger.warning("目標句沒有官方中文，LLM 也沒有給翻譯；克漏字卡的 Translation 會是空白")

    official_count = len(official_translations(context_dialogue))
    logger.info(
        "台詞翻譯：官方中文 %d 塊、LLM 翻譯 %d 塊（共 %d 塊），LLM 保留範圍 %d～%d",
        official_count, len(translation_map) - official_count, len(context_dialogue), start_id, end_id,
    )
    return ChildTranslations(dialog_turns, cloze_translation)
