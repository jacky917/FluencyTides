"""Plan how existing verb child cards switch to the official Chinese text.

規劃既有動詞子卡的台詞翻譯怎麼換成官方繁體中文。

Cards made before ``JP_OFFICIAL_ZH_GAMES`` covered a game have LLM
translations. These pure helpers compare a card with the context rebuilt
by ``ContextBuilder.build(..., include_official_zh=True)`` and decide which
translations to replace, using the same rules as new cards
(``app/services/task_handlers/shared/official_translation.py``): a block
with an official translation always uses it, line breaks become spaces,
and a merged block that is only partly translated keeps the LLM's text.
Turns whose Japanese does not match the rebuilt context are left alone and
reported. Nothing here reads Anki or the database.

``JP_OFFICIAL_ZH_GAMES`` 涵蓋某款遊戲之前產的卡，翻譯是 LLM 寫的。這裡的純函式拿卡片
和 ``ContextBuilder.build(..., include_official_zh=True)`` 重建的上下文比對，決定哪些
翻譯要換掉，規則和新產的卡相同（``app/services/task_handlers/shared/official_translation.py``）：
有官方中文的塊一律用官方中文、換行換成空格、只有部分句子有官方中文的合併塊保留 LLM 翻譯。
日文和重建的上下文對不上的句子不動，並列入報告。這裡不讀 Anki 也不讀資料庫。

See docs/wip/sabbat_official_zh_migration_FEAT_2026-12-04.md.
詳見 docs/wip/sabbat_official_zh_migration_FEAT_2026-12-04.md。
"""

from __future__ import annotations

import html
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from app.services.task_handlers.shared.official_translation import official_text

# Why a turn keeps its LLM translation: the block has no official text,
# either because the line has none or because a merged block has a gap.
# 句子保留 LLM 翻譯的原因：這一塊沒有官方中文（台詞本身沒有，或合併塊缺一段）。
KEEP_NO_OFFICIAL = "沒有官方中文（或合併塊缺一段）"

# How far a turn's distance from the target may differ from its block's
# distance from the target before its text must be unique in the context.
# A real dry run of SabbatOfTheWitch had 84,479 turns at 0 and 152 at 1–2.
# 某句和目標句的距離，跟它對到的塊和目標塊的距離，最多可差幾句；超過時這句日文必須在上下文
# 裡只出現一次。魔女夜宴實際乾跑時差 0 的有 84,479 句、差 1–2 的有 152 句。
MAX_DRIFT = 2

_TAG_RE = re.compile(r"<[^>]+>")


def normalize_ja(text: str) -> str:
    """Return Japanese text the way ``Dialog_JSON`` stores it.

    回傳 ``Dialog_JSON`` 儲存日文的形式。

    Line breaks become spaces, as in ``assemble_dialog_turns``.

    換行換成空格，和 ``assemble_dialog_turns`` 相同。

    Args:
        text: the Japanese text; may be empty
            日文，可為空字串

    Returns:
        the text with every ``"\\n"`` replaced by a space
        把所有 ``"\\n"`` 換成空格後的文字
    """
    return text.replace("\n", " ")


def official_for_card(block: dict) -> str | None:
    """Return the official translation of a block as it goes on a card.

    回傳一塊對話放上卡片時的官方中文。

    Args:
        block: one rebuilt ``context_dialogue`` block
            重建的 ``context_dialogue`` 的一塊

    Returns:
        the stripped official text with line breaks replaced by spaces;
        ``None`` when the block has none
        去掉前後空白、換行換成空格的官方中文；沒有官方中文時為 ``None``
    """
    text = official_text(block)
    return None if text is None else text.replace("\n", " ")


def _target_index(items: list[dict]) -> int | None:
    """Return the index of the first item marked ``is_target``, or ``None``.

    回傳第一個標成 ``is_target`` 的元素索引；沒有時回傳 ``None``。
    """
    return next((i for i, item in enumerate(items) if item.get("is_target")), None)


def match_turns(turns: list[dict], blocks: list[dict]) -> dict[int, int]:
    """Map each card turn to the rebuilt block with the same Japanese text.

    把卡片的每一句對應到重建上下文中日文相同的那一塊。

    ``Dialog_JSON`` was cut from the context of its time, which older
    cards built from a different line window, so a few lines may be
    missing or extra on either side. The turns are therefore aligned with
    an order-preserving sequence match (``difflib.SequenceMatcher``) on
    the exact Japanese texts, and only turns inside a matching run are
    mapped.

    ``Dialog_JSON`` 是從當時的上下文截出來的；舊卡取前後文的範圍不同，兩邊可能多幾句或
    少幾句。所以用保持順序的序列比對（``difflib.SequenceMatcher``）比對完全相同的日文，
    只有落在相同段落裡的句子才對應。

    The target turn is the anchor. Nothing is mapped unless the card's
    target turn maps to the context's target block. A turn whose
    distance from the target differs from its block's distance from the
    target by more than ``MAX_DRIFT`` is mapped only when its Japanese
    text occurs exactly once in the context, so a short line repeated
    elsewhere (「はい」, 「……」) never picks up a far-away line's
    translation. Larger drifts do occur when an old card skipped
    lines, for example H scenes, and those lines are long and unique.

    目標句是錨點：卡片的目標句沒有對到上下文的目標塊時，一句都不對應。某句和目標句的距離，
    跟它對到的塊和目標塊的距離，相差超過 ``MAX_DRIFT`` 時，只有這句日文在上下文裡只出現一次
    才對應；這樣別處重複出現的短句（「はい」「……」）不會拿到遠處那句的翻譯。舊卡跳過部分
    台詞（例如 H 場景）時確實會有較大的差距，但那些都是又長又不重複的句子。

    Args:
        turns: the card's dialog turns (from ``Dialog_JSON``)
            卡片的對話回合（來自 ``Dialog_JSON``）
        blocks: the rebuilt context blocks
            重建的上下文各塊

    Returns:
        turn index mapped to block index; empty when nothing can be matched
        句子索引對應塊索引；沒有任何可對應的句子時為空字典
    """
    if not turns or not blocks:
        return {}
    texts = [normalize_ja(b.get("text", "")) for b in blocks]
    matcher = SequenceMatcher(None, [t.get("text", "") for t in turns], texts, autojunk=False)
    mapping = {a + k: b + k for a, b, size in matcher.get_matching_blocks() for k in range(size)}
    turn_target, block_target = _target_index(turns), _target_index(blocks)
    if turn_target is None or block_target is None or mapping.get(turn_target) != block_target:
        return {}
    counts = Counter(texts)
    return {
        i: b for i, b in mapping.items()
        if abs((b - block_target) - (i - turn_target)) <= MAX_DRIFT or counts[texts[b]] == 1
    }


@dataclass(frozen=True)
class TurnChange:
    """One dialog turn whose translation is replaced.

    一句要換掉翻譯的對話回合。

    Attributes:
        index: the turn's 0-based index in ``Dialog_JSON``
            這一句在 ``Dialog_JSON`` 中的 0-based 索引
        speaker: the turn's speaker
            這一句的說話者
        text: the turn's Japanese text
            這一句的日文
        old: the current (LLM) translation
            目前的（LLM）翻譯
        new: the official translation that replaces it
            取代它的官方中文
    """

    index: int
    speaker: str
    text: str
    old: str
    new: str


@dataclass
class ContextPlan:
    """What the migration does to one Context note.

    遷移對一張 Context 筆記要做的事。

    Attributes:
        changes: the turns whose translation is replaced
            要換掉翻譯的句子
        unchanged: the number of turns that already have the official text
            已經是官方中文的句數
        kept: ``(turn index, reason)`` for turns that keep the LLM's
            translation
            保留 LLM 翻譯的句子與原因
        unmatched: ``(turn index, Japanese text)`` for turns whose text does
            not match the rebuilt context; they are left alone
            日文和重建的上下文對不上的句子；這些句子不動
        new_dialog_json: the new ``Dialog_JSON`` value; ``None`` when
            nothing changes
            新的 ``Dialog_JSON``；沒有任何變更時為 ``None``
        skip_reason: why the whole note is left alone; ``None`` when it is
            planned normally
            整張筆記不動的原因；正常規劃時為 ``None``
    """

    changes: list[TurnChange] = field(default_factory=list)
    unchanged: int = 0
    kept: list[tuple[int, str]] = field(default_factory=list)
    unmatched: list[tuple[int, str]] = field(default_factory=list)
    new_dialog_json: str | None = None
    skip_reason: str | None = None


def plan_context(dialog_json: str, blocks: list[dict]) -> ContextPlan:
    """Decide which translations of a Context note become official ones.

    決定一張 Context 筆記的哪些翻譯換成官方中文。

    Only the ``translation`` of turns that ``match_turns`` maps to a block
    with the same Japanese text is touched; every other key and turn is
    kept.
    The new value is serialized like the card handlers do
    (``json.dumps(..., ensure_ascii=False)``). A field that does not
    survive that round trip unchanged is skipped, so the rewrite can never
    alter anything but the translations.

    只會改 ``match_turns`` 對應到日文相同的塊的句子的 ``translation``，其他鍵與句子都保留。新值的序列化
    方式和建卡 handler 相同（``json.dumps(..., ensure_ascii=False)``）。欄位經過這樣的
    來回轉換後若和原值不同，就整張跳過，確保改寫除了翻譯以外什麼都不會動到。

    Args:
        dialog_json: the note's current ``Dialog_JSON`` field
            筆記目前的 ``Dialog_JSON`` 欄位
        blocks: the context rebuilt with ``include_official_zh=True``; may
            be empty
            以 ``include_official_zh=True`` 重建的上下文，可為空

    Returns:
        the plan; ``skip_reason`` is set when the field is not valid JSON,
        not a list of turns, not round-trip stable, or cannot be aligned
        規劃結果；欄位不是合法 JSON、不是回合串列、來回轉換不穩定或無法對齊時，會設定
        ``skip_reason``
    """
    plan = ContextPlan()
    try:
        turns = json.loads(dialog_json)
    except (json.JSONDecodeError, TypeError):
        plan.skip_reason = "Dialog_JSON 不是合法的 JSON"
        return plan
    if not isinstance(turns, list) or not all(isinstance(t, dict) for t in turns):
        plan.skip_reason = "Dialog_JSON 不是對話回合的串列"
        return plan
    if json.dumps(turns, ensure_ascii=False) != dialog_json:
        plan.skip_reason = "Dialog_JSON 重新序列化後和原值不同（避免改到翻譯以外的內容）"
        return plan
    if not blocks:
        plan.skip_reason = "重建的上下文是空的（台詞不在語料庫）"
        return plan
    mapping = match_turns(turns, blocks)
    if not mapping:
        plan.skip_reason = "卡片對話和重建的上下文對不起來"
        return plan

    for k, turn in enumerate(turns):
        j = mapping.get(k)
        text = turn.get("text", "")
        if j is None:
            plan.unmatched.append((k, text))
            continue
        new = official_for_card(blocks[j])
        if new is None:
            plan.kept.append((k, KEEP_NO_OFFICIAL))
            continue
        old = turn.get("translation", "")
        if new == old:
            plan.unchanged += 1
            continue
        plan.changes.append(TurnChange(k, turn.get("speaker", ""), text, old, new))
        turn["translation"] = new

    if plan.changes:
        plan.new_dialog_json = json.dumps(turns, ensure_ascii=False)
    return plan


def html_to_text(value: str) -> str:
    """Return the plain text of a card field that holds a little HTML.

    回傳含少量 HTML 的卡片欄位的純文字。

    Args:
        value: the field value, for example ``Full_Sentence_HTML``
            欄位值，例如 ``Full_Sentence_HTML``

    Returns:
        the value with tags removed and HTML entities decoded
        去掉標籤並解碼 HTML 實體後的文字
    """
    return html.unescape(_TAG_RE.sub("", value))


@dataclass
class ClozePlan:
    """What the migration does to one Cloze note.

    遷移對一張 Cloze 筆記要做的事。

    Attributes:
        old: the current ``Translation``
            目前的 ``Translation``
        new: the official translation that replaces it; ``None`` when the
            field stays as it is
            取代它的官方中文；欄位不變時為 ``None``
        status: ``"change"``, ``"unchanged"`` (already official),
            ``"kept"`` (no official text), or ``"skip"`` (left alone)
            ``"change"``、``"unchanged"``（已經是官方中文）、``"kept"``（沒有官方
            中文）或 ``"skip"``（不動）
        reason: the keep or skip reason; ``None`` otherwise
            保留或跳過的原因；其他情況為 ``None``
    """

    old: str
    new: str | None = None
    status: str = "skip"
    reason: str | None = None


def plan_cloze(translation: str, full_sentence_html: str, blocks: list[dict]) -> ClozePlan:
    """Decide whether a Cloze note's ``Translation`` becomes the official one.

    決定一張 Cloze 筆記的 ``Translation`` 是否換成官方中文。

    The target block's Japanese must equal ``Full_Sentence_HTML`` without
    its tags (line breaks compared as spaces); otherwise the note is
    skipped.

    目標塊的日文必須和去掉標籤的 ``Full_Sentence_HTML`` 相同（換行當成空格比較），
    否則跳過這張筆記。

    Args:
        translation: the note's current ``Translation`` field
            筆記目前的 ``Translation`` 欄位
        full_sentence_html: the note's ``Full_Sentence_HTML`` field
            筆記的 ``Full_Sentence_HTML`` 欄位
        blocks: the context rebuilt with ``include_official_zh=True``; may
            be empty
            以 ``include_official_zh=True`` 重建的上下文，可為空

    Returns:
        the plan for the note
        這張筆記的規劃結果
    """
    plan = ClozePlan(old=translation)
    target = _target_index(blocks)
    if target is None:
        plan.reason = "重建的上下文沒有目標句（台詞不在語料庫）"
        return plan
    block = blocks[target]
    card_text = normalize_ja(html_to_text(full_sentence_html)).strip()
    if normalize_ja(block.get("text", "")).strip() != card_text:
        plan.reason = "Full_Sentence_HTML 和目標句的日文對不上"
        return plan
    new = official_for_card(block)
    if new is None:
        plan.status, plan.reason = "kept", KEEP_NO_OFFICIAL
    elif new == translation:
        plan.status = "unchanged"
    else:
        plan.status, plan.new = "change", new
    return plan

