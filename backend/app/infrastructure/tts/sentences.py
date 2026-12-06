"""Split the text an AI voice reads into numbered sentences, and join them back for synthesis.

把 AI 語音要念的文字切成編號的句子，合成時再接回去。

The sentences are shared by the reading-style prompt, the LLM's output schema and the engine that builds its
synthesis blocks, so the LLM answers "sentence 2 is read this way" and never repeats (or rewrites) the text. The
module knows no engine; it sits with the engines because they join sentences back with :func:`join_sentences`
(plan ``tts_emotion_FEAT_2026-12-06.md`` §4.2).

句子給念法的提示詞、LLM 的輸出 schema、引擎組合成區塊共用，所以 LLM 只回「第 2 句這樣念」，不會重寫（或改掉）
原文。這個模組不知道有哪些引擎；放在引擎旁邊，是因為引擎要用 ``join_sentences`` 把句子接回去（計畫書
``tts_emotion_FEAT_2026-12-06.md`` §4.2）。
"""

import unicodedata
from collections.abc import Sequence

_ENDS = frozenset("。！？!?｡")
# Characters that stay with the sentence they follow: more end marks, closing quotes and brackets, ellipses.
# Straight quotes count as closing ones here.
# 跟著前一句的字元：連續的句末標點、結尾的引號與括號、刪節號。直引號在這裡一律當成結尾的引號。
_TRAILING = _ENDS | frozenset(".」』）)】〕〉》〙〗”’\"']｝}…‥")
# Half-width end marks: in English text a space follows them; Japanese text may use ``!`` and ``?`` with nothing
# after them (a ``.`` only ends a sentence when whitespace follows it, see split_sentences).
# 半形的句末標點：英文在後面接空白；日文也可能用 ``!`` ``?``，後面直接接下一句（``.`` 只有後面接空白時才算句尾，見
# split_sentences）。
_SPACED_ENDS = frozenset(".!?")


def split_sentences(text: str) -> list[str]:
    """Return the sentences of ``text`` in reading order.

    依朗讀順序回傳 ``text`` 的句子。

    A sentence ends after ``。！？｡!?``, after a ``.`` followed by whitespace or the end of the text (English), and
    at every line break. Closing quotes and brackets and further end marks stay with the sentence they follow, so
    「そうなの？！」 and 「……だよ。」」 are one sentence each. Each sentence is stripped of surrounding whitespace and
    blank ones are dropped; a piece with no letter or digit (an emoji, a lone ``…``) joins the sentence before it
    (or, at the start, the one after it), because a voice cannot read it on its own. The whitespace between
    sentences (line breaks, the space after an English sentence) is dropped, so rebuild the text with
    :func:`join_sentences`, never a plain ``"".join``.

    句子在 ``。！？｡!?`` 之後、後面接空白或文字結尾的 ``.`` 之後（英文），以及每個換行處結束。結尾的引號、括號與
    連續的句末標點跟著前一句，所以「そうなの？！」與「……だよ。」」各是一句。每句去掉前後空白，空白句丟掉；沒有文字或
    數字的片段（表情符號、單獨的 ``…``）語音念不出來，併進前一句（在最前面時併進後一句）。句子之間的空白（換行、英文
    句子後面的空格）會被丟掉，所以要接回文字時用 ``join_sentences``，不要直接 ``"".join``。

    Args:
        text: the plain text to read
            要念的純文字

    Returns:
        the sentences, none blank; empty when ``text`` is blank, one element when it has a single sentence
        句子，沒有空白句；``text`` 是空白時為空串列，只有一句時只有一個元素
    """
    parts: list[str] = []
    start = 0
    position = 0
    length = len(text)
    while position < length:
        char = text[position]
        if char == "\n":
            parts.append(text[start:position])
            position += 1
            start = position
            continue
        ends_english = char == "." and (position + 1 == length or text[position + 1].isspace())
        if char in _ENDS or ends_english:
            position += 1
            while position < length and text[position] in _TRAILING:
                position += 1
            parts.append(text[start:position])
            start = position
            continue
        position += 1
    parts.append(text[start:])
    sentences: list[str] = []
    for part in (part.strip() for part in parts):
        if not part:
            continue
        if sentences and not _speakable(part):
            # Nothing to read on its own (an emoji, a lone mark): it stays with the sentence before it.
            # 單獨沒東西可念（表情符號、單獨的符號）：跟著前一句。
            sentences[-1] += part
        elif sentences and not _speakable(sentences[-1]):
            sentences[-1] += part
        else:
            sentences.append(part)
    return sentences


def join_sentences(sentences: Sequence[str]) -> str:
    """Join sentences from :func:`split_sentences` back into one text to read, with the breaks they had.

    把 ``split_sentences`` 切出來的句子接回一段要念的文字，句子之間的分隔照原本的樣子補回去。

    A sentence that ended with a Japanese or Chinese end mark is followed directly by the next one; one that ended
    with an English end mark gets a space; one without an end mark ended at a line break, so it gets a line break.
    Without this, two lines such as ``A: おはよう`` and ``B: 元気`` would be read as one sentence.

    以日文或中文句末標點結尾的句子直接接下一句；以英文句末標點結尾的補一個空格；沒有句末標點的句子原本是在換行處
    結束，補一個換行。不這樣做的話，``A: おはよう`` 與 ``B: 元気`` 兩行會被念成一句。

    Args:
        sentences: consecutive sentences, as :func:`split_sentences` returned them
            連續的句子，照 ``split_sentences`` 回傳的樣子

    Returns:
        the text; blank when ``sentences`` is empty
        文字；``sentences`` 是空的時為空字串
    """
    text = ""
    for position, sentence in enumerate(sentences):
        if position:
            text += break_after(sentences[position - 1])
        text += sentence
    return text


def break_after(sentence: str) -> str:
    """Return what separated ``sentence`` from the next one in the original text.

    回傳原文裡 ``sentence`` 與下一句之間的分隔。

    Args:
        sentence: a sentence from :func:`split_sentences` that is not the last one
            ``split_sentences`` 切出來、不是最後一句的句子

    Returns:
        a line break when it ended at one (no end mark); ``" "`` after an English end mark (a ``.``, or a
        half-width ``!`` or ``?`` in a sentence without Japanese or Chinese); otherwise ``""``
        沒有句末標點（在換行處結束）時為換行；英文的句末標點（``.``，或沒有日文、中文的句子裡的半形
        ``!`` ``?``）之後為 ``" "``；其他為 ``""``
    """
    end = len(sentence)
    while end and sentence[end - 1] in _TRAILING:
        end -= 1
    marks = sentence[end:]
    if not any(mark in _ENDS or mark == "." for mark in marks):
        return "\n"
    if "." in marks:
        return " "
    if any(mark in _SPACED_ENDS for mark in marks) and not _has_cjk(sentence):
        return " "
    return ""


def _has_cjk(text: str) -> bool:
    """Whether ``text`` has a full-width letter, such as kana, kanji or hangul.

    ``text`` 有沒有全形的文字，例如假名、漢字或諺文。
    """
    return any(char.isalpha() and unicodedata.east_asian_width(char) in "WF" for char in text)


def _speakable(text: str) -> bool:
    """Whether ``text`` has a letter or a digit, that is, something a voice can read.

    ``text`` 有沒有文字或數字，也就是語音念得出來的東西。
    """
    return any(char.isalnum() for char in text)
