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
    blank ones are dropped; joining the result therefore gives back the text without the whitespace between
    sentences.

    句子在 ``。！？!?`` 之後、後面接空白或文字結尾的 ``.`` 之後（英文），以及每個換行處結束。結尾的引號、括號與
    連續的句末標點跟著前一句，所以「そうなの？！」與「……だよ。」」各是一句。每句去掉前後空白，空白句丟掉；把結果
    接起來就是去掉句子之間空白的原文。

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
    return [part.strip() for part in parts if part.strip()]
