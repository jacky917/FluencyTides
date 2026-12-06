"""Split the text an AI voice reads into numbered sentences.

把 AI 語音要念的文字切成編號的句子。

The sentences are shared by the reading-style prompt, the LLM's output schema and the engine that builds its
synthesis blocks, so the LLM answers "sentence 2 is read this way" and never repeats (or rewrites) the text. This
module knows nothing about engines (plan ``tts_emotion_FEAT_2026-12-06.md`` §4.2).

句子給念法的提示詞、LLM 的輸出 schema、引擎組合成區塊共用，所以 LLM 只回「第 2 句這樣念」，不會重寫（或改掉）
原文。這個模組不知道有哪些引擎（計畫書 ``tts_emotion_FEAT_2026-12-06.md`` §4.2）。
"""

_ENDS = frozenset("。！？!?｡")
# Characters that stay with the sentence they follow: more end marks, closing quotes and brackets, ellipses.
# 跟著前一句的字元：連續的句末標點、結尾的引號與括號、刪節號。
_TRAILING = _ENDS | frozenset(".」』）)】〕〉》〙〗”’\"']｝}…‥")


def split_sentences(text: str) -> list[str]:
    """Return the sentences of ``text`` in reading order.

    依朗讀順序回傳 ``text`` 的句子。

    A sentence ends after ``。！？!?``, after a ``.`` followed by whitespace or the end of the text (English), and at
    every line break. Closing quotes and brackets and further end marks stay with the sentence they follow, so
    「そうなの？！」 and 「……だよ。」」 are one sentence each. Each sentence is stripped of surrounding whitespace and
    blank ones are dropped; a piece with no letter or digit (an emoji, a lone ``…``) joins the sentence before it
    (or, at the start, the one after it), because a voice cannot read it on its own. Joining the result therefore
    gives back the text without the whitespace between sentences.

    句子在 ``。！？!?`` 之後、後面接空白或文字結尾的 ``.`` 之後（英文），以及每個換行處結束。結尾的引號、括號與
    連續的句末標點跟著前一句，所以「そうなの？！」與「……だよ。」」各是一句。每句去掉前後空白，空白句丟掉；沒有文字或
    數字的片段（表情符號、單獨的 ``…``）語音念不出來，併進前一句（在最前面時併進後一句）。因此把結果接起來就是去掉
    句子之間空白的原文。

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


def _speakable(text: str) -> bool:
    """Whether ``text`` has a letter or a digit, that is, something a voice can read.

    ``text`` 有沒有文字或數字，也就是語音念得出來的東西。
    """
    return any(char.isalnum() for char in text)
