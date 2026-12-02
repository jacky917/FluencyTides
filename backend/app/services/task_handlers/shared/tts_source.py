"""What a card's "AI 語音" button reads aloud, and in which language.

卡片的「AI 語音」按鈕要念什麼文字、是哪種語言。

A handler whose cards have the button declares ``TTS_SOURCE``: given the field the audio goes into, the slot index
from the link and the note's fields, it returns a :class:`TTSSource`. This layer knows nothing about engines, so
adding an engine never touches the handlers (plan ``tts_voicepeak_FEAT_2026-12-02.md`` §4.2).

卡面有這個按鈕的 handler 宣告 ``TTS_SOURCE``：依音檔要寫進的欄位、連結上的位置與筆記欄位，回傳 ``TTSSource``。
這一層完全不知道有哪些引擎，所以加引擎不會動到 handler（計畫書 ``tts_voicepeak_FEAT_2026-12-02.md`` §4.2）。
"""

import html
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from app.core.exceptions import AnkiFieldCorruptedError, JsonItemChangedError
from app.infrastructure.anki.json_modifier import AnkiJsonFieldManager
from app.infrastructure.tts.errors import TTSNoTextError

_BREAK = re.compile(r"<\s*br\s*/?\s*>|</\s*(div|p|li)\s*>", re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")
_KANA = re.compile(r"[぀-ヿㇰ-ㇿｦ-ﾟ]")
_HAN = re.compile(r"[㐀-䶿一-鿿豈-﫿]")
_LATIN = re.compile(r"[A-Za-z]")


@dataclass(frozen=True)
class TTSSource:
    """The text one card position reads, and its language.

    某個卡片位置要念的文字與它的語言。

    Attributes:
        text: the plain text; not blank
            純文字，不是空白
        language: ``ZH``, ``JA`` or ``EN``; ``None`` when the card's language is none of them
            ``ZH``、``JA`` 或 ``EN``；卡片的語言不是這三種時為 ``None``
    """

    text: str
    language: str | None


#: Given the audio field, the slot index from the link (``none``/``last``/a number/a language code) and the note's
#: fields (``{name: {"value": ...}}``), return the source, or ``None`` when that position has no TTS.
#: 依音檔欄位、連結上的位置（``none``／``last``／數字／語言碼）與筆記欄位（``{名稱: {"value": ...}}``）回傳來源；
#: 那個位置沒有 TTS 時回 ``None``。
TTSSourceResolver = Callable[[str, str, Mapping[str, Any]], TTSSource | None]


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


def language_of_locale(locale: str) -> str | None:
    """Return the language code of a BCP-47 tag such as ``ja-JP``.

    回傳 BCP-47 語言標籤（例如 ``ja-JP``）的語言碼。

    Args:
        locale: the tag; case-insensitive
            語言標籤，不分大小寫

    Returns:
        ``JA``, ``EN`` or ``ZH``; ``None`` for any other or blank tag
        ``JA``、``EN`` 或 ``ZH``；其他語言或空白時為 ``None``
    """
    primary = locale.strip().replace("_", "-").split("-")[0].lower()
    return {"ja": "JA", "en": "EN", "zh": "ZH"}.get(primary)


def guess_language(text: str) -> str:
    """Guess whether an expression card's text is Japanese or English (plan D4).

    猜表達卡的文字是日文還是英文（計畫書 D4）。

    Text with kana is Japanese. Text with Latin letters and neither kana nor kanji is English. Anything else
    (kanji only, digits) is Japanese, because the expression decks are Japanese.

    有假名就是日文。有拉丁字母、沒有假名也沒有漢字就是英文。其他（只有漢字、數字）算日文，因為表達卡的牌組是日文。

    Args:
        text: the plain text
            純文字

    Returns:
        ``JA`` or ``EN``
        ``JA`` 或 ``EN``
    """
    if _KANA.search(text):
        return "JA"
    if _LATIN.search(text) and not _HAN.search(text):
        return "EN"
    return "JA"
