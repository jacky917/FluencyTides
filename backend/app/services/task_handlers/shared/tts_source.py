"""What a card's "AI 語音" button reads aloud: the shared pieces of every handler's ``tts_text``.

卡片的「AI 語音」按鈕要念什麼：各 handler 的 ``tts_text`` 共用的部分。

A handler whose cards have the button overrides :meth:`BaseHandler.tts_text` (which text a position reads) and
:meth:`BaseHandler.field_language` (what language it is in, see ``field_language.py``); ``tts_service`` combines the
two into a :class:`TTSSource`. This layer knows nothing about engines, so adding an engine never touches the handlers
(plan ``tts_voicepeak_FEAT_2026-12-02.md`` §4.2).

卡面有這個按鈕的 handler 覆寫 ``BaseHandler.tts_text``（某個位置念哪段文字）與 ``BaseHandler.field_language``
（那段文字是什麼語言，見 ``field_language.py``）；``tts_service`` 把兩者組成 ``TTSSource``。這一層完全不知道有哪些
引擎，所以加引擎不會動到 handler（計畫書 ``tts_voicepeak_FEAT_2026-12-02.md`` §4.2）。
"""

import html
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from app.core.exceptions import AnkiFieldCorruptedError, JsonItemChangedError
from app.infrastructure.anki.json_modifier import AnkiJsonFieldManager
from app.infrastructure.tts.base import Language
from app.infrastructure.tts.errors import TTSNoTextError

_BREAK = re.compile(r"<\s*br\s*/?\s*>|</\s*(div|p|li)\s*>", re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class TTSSource:
    """The text one card position reads, its language, and what the reading-style prompt knows about the card.

    某個卡片位置要念的文字、它的語言，以及念法提示詞可以知道的卡片內容。

    Attributes:
        text: the plain text; not blank
            純文字，不是空白
        language: the language of the text
            文字的語言
        note_type: the card's note type (for example ``Speaking_Coach_Dark``), which picks the prompt's note-type
            part; blank when not known
            卡片的筆記類型（例如 ``Speaking_Coach_Dark``），用來挑提示詞的筆記類型片段；不知道時是空字串
        context: field name to plain text of the fields that tell how the text is meant (see
            ``BaseHandler.tts_context``); no blank values
            說明這段文字語氣的欄位，欄位名對純文字（見 ``BaseHandler.tts_context``）；沒有空白的值
    """

    text: str
    language: Language
    note_type: str = ""
    context: Mapping[str, str] = field(default_factory=dict, hash=False)

    def __post_init__(self) -> None:
        """Refuse blank text.

        拒絕空白的文字。

        Raises:
            ValueError: if ``text`` is blank
                若 ``text`` 是空白
        """
        if not self.text.strip():
            raise ValueError("TTSSource 的文字不可為空白")


def plain_text(value: object) -> str:
    """Convert a field value (HTML) into plain text for reading aloud.

    把欄位值（HTML）轉成要念的純文字。

    Line breaks and block ends become newlines, other tags are removed, entities are decoded and surrounding
    whitespace is stripped.

    換行與區塊結尾換成換行，其他標籤去掉，跳脫字元還原，去掉前後空白。

    Args:
        value: the field value; ``None`` counts as empty
            欄位值；``None`` 視為空

    Returns:
        the plain text
        純文字
    """
    if value is None:
        return ""
    return html.unescape(_TAG.sub("", _BREAK.sub("\n", str(value)))).strip()


def field_plain_text(fields: Mapping[str, Any], name: str) -> str:
    """Return the plain text of one note field; empty when the field is missing.

    回傳筆記某個欄位的純文字；沒有這個欄位時是空字串。

    Args:
        fields: the note's fields, ``{name: {"value": ...}}``
            筆記欄位，``{名稱: {"value": ...}}``
        name: the field name
            欄位名

    Returns:
        the plain text
        純文字
    """
    field = fields.get(name)
    return plain_text(field.get("value") if isinstance(field, Mapping) else None)


def context_fields(fields: Mapping[str, Any], names: Iterable[str]) -> dict[str, str]:
    """Return the plain text of the named fields, leaving out missing and blank ones.

    回傳指定欄位的純文字，沒有或空白的欄位不放。

    Args:
        fields: the note's fields, ``{name: {"value": ...}}``
            筆記欄位，``{名稱: {"value": ...}}``
        names: the field names, in the order the prompt should show them
            欄位名，依提示詞要顯示的順序

    Returns:
        field name to plain text
        欄位名對純文字
    """
    texts = {name: field_plain_text(fields, name) for name in names}
    return {name: text for name, text in texts.items() if text}


def require_text(text: str, what: str) -> str:
    """Return ``text``, refusing a blank one.

    回傳 ``text``；空白就拒絕。

    Args:
        text: the plain text
            純文字
        what: what the text is, for the message (for example 「題目」)
            這段文字是什麼，用在訊息裡（例如「題目」）

    Returns:
        ``text`` unchanged
        原樣的 ``text``

    Raises:
        TTSNoTextError: if ``text`` is blank
            若 ``text`` 是空白
    """
    if not text.strip():
        raise TTSNoTextError(f"{what}是空的，沒有文字可以念。")
    return text


def reference_text(fields: Mapping[str, Any], field_name: str, index: str, what: str) -> str:
    """Return the ``content`` of one answer in a references field (a JSON list).

    回傳參考回答欄位（JSON 串列）裡某一筆的 ``content``。

    ``none`` and ``last`` mean the last answer, as for ``add_audio``.

    ``none`` 與 ``last`` 代表最後一筆，和 ``add_audio`` 相同。

    Args:
        fields: the note's fields
            筆記欄位
        field_name: the references field, for example ``References`` or ``References_JA``
            參考回答的欄位，例如 ``References`` 或 ``References_JA``
        index: the slot index from the link
            連結上的位置
        what: what the field is, for the messages (for example 「參考回答」)
            欄位是什麼，用在訊息裡（例如「參考回答」）

    Returns:
        the plain text of that answer
        那一筆的純文字

    Raises:
        AnkiFieldCorruptedError: if the field cannot be parsed, or that answer is not an object
            若欄位解析不了，或那一筆不是物件
        JsonItemChangedError: if there is no such answer (the card view is probably stale)
            若沒有那一筆（多半是卡片畫面還沒更新）
        TTSNoTextError: if that answer has no text
            若那一筆沒有文字
    """
    field = fields.get(field_name)
    raw = field.get("value") if isinstance(field, Mapping) else ""
    items = AnkiJsonFieldManager.parse_field_string(str(raw or ""))
    if index in ("none", "last"):
        position = len(items) - 1
    elif index.isdigit():
        position = int(index)
    else:
        position = -1
    if not 0 <= position < len(items):
        raise JsonItemChangedError(f"{what}沒有這一筆，請重新整理卡片後再試。")
    item = items[position]
    if not isinstance(item, Mapping):
        raise AnkiFieldCorruptedError(f"{what}第 {position + 1} 筆的格式不對（不是物件），請在 Anki 修正。")
    return require_text(plain_text(item.get("content")), f"{what}第 {position + 1} 筆")
