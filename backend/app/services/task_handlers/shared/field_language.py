"""Rules for telling what language a card field is in, shared by every handler's ``field_language``.

判斷卡片欄位是什麼語言的規則，供各 handler 的 ``field_language`` 共用。

Each note type stores its language differently (a ``Target_Language`` field, a field-name suffix, or nothing at all),
so each handler answers :meth:`BaseHandler.field_language` itself; this module holds the pieces they share. Languages
are BCP-47 tags (``ja-JP``), the form recording evaluation and Whisper already use; the AI voice maps them to its own
codes with :func:`language_of_locale`.

各種卡存語言的方式不同（``Target_Language`` 欄位、欄位名稱後綴，或根本沒存），所以由各 handler 自己回答
``BaseHandler.field_language``；這個模組放它們共用的部分。語言一律是 BCP-47 標籤（``ja-JP``），也就是錄音評分與
Whisper 本來就在用的形式；AI 語音再用 ``language_of_locale`` 換成自己的代碼。
"""

import re

from app.infrastructure.tts.base import Language
from app.services.task_handlers.shared.trilingual_lang import LANG_TO_LOCALE

# Hiragana and katakana (U+3040–30FF), katakana phonetic extensions (U+31F0–31FF), half-width katakana (U+FF66–FF9F).
# 平假名與片假名（U+3040–30FF）、片假名音標擴充（U+31F0–31FF）、半形片假名（U+FF66–FF9F）。
_KANA = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff\uff66-\uff9f]")
# CJK extension A (U+3400–4DBF), unified ideographs (U+4E00–9FFF), compatibility ideographs (U+F900–FAFF).
# 中日韓擴充 A（U+3400–4DBF）、統一漢字（U+4E00–9FFF）、相容漢字（U+F900–FAFF）。
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_LATIN = re.compile(r"[A-Za-z]")


def guess_language(text: str) -> Language:
    """Guess whether a card's text is Japanese or English, for cards that do not record their language.

    猜卡片的文字是日文還是英文，給沒有記錄語言的卡用。

    Text with kana is Japanese. Text with Latin letters and neither kana nor kanji is English. Anything else (kanji
    only, digits) is Japanese, because the cards without a language field are in Japanese decks. Chinese is never
    guessed: it shares its characters with Japanese, so only a card that says so is Chinese.

    有假名就是日文。有拉丁字母、沒有假名也沒有漢字就是英文。其他（只有漢字、數字）算日文，因為沒有語言欄位的卡都在日文
    牌組裡。不會猜成中文：中文和日文共用漢字，只有卡片自己寫明的才算中文。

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


def guess_locale(text: str) -> str | None:
    """Guess the language tag of a card's text (see :func:`guess_language`).

    猜卡片文字的語言標籤（規則見 ``guess_language``）。

    Args:
        text: the plain text
            純文字

    Returns:
        ``ja-JP`` or ``en-US``; ``None`` when the text is blank (nothing to judge by)
        ``ja-JP`` 或 ``en-US``；文字是空白時（沒有東西可以判斷）為 ``None``
    """
    return LANG_TO_LOCALE[guess_language(text)] if text.strip() else None


def language_of_locale(locale: str) -> Language | None:
    """Return the AI voice's language code of a language tag such as ``ja-JP``.

    回傳語言標籤（例如 ``ja-JP``）對應的 AI 語音語言碼。

    Args:
        locale: the tag; case-insensitive, ``_`` is accepted for ``-``
            語言標籤，不分大小寫，``_`` 視同 ``-``

    Returns:
        ``JA``, ``EN`` or ``ZH``; ``None`` for any other or blank tag
        ``JA``、``EN`` 或 ``ZH``；其他語言或空白時為 ``None``
    """
    primary = locale.strip().replace("_", "-").split("-")[0].lower()
    return {"ja": "JA", "en": "EN", "zh": "ZH"}.get(primary)
