"""The part of plain-text generation every API client shares: reading a reply and asking again.

純文字生成裡每個 API 類客戶端共用的部分：怎麼看一個回答、什麼時候再問一次。

A client says how to send one request and how to read its reply (:class:`TextReply`); the rules about what
counts as usable are the same for all of them and live here, so the four clients cannot drift apart:

- a refusal raises :class:`~app.errors.LLMRefusalError`. A client whose provider decides refusals by a
  classifier (the same request gets the same answer) raises at once; the others ask again first, as they do for
  structured output
- an answer cut off by the output limit is raised at once: half an answer must not be passed off as the answer
- an empty answer is asked again, up to the client's number of content-level attempts

There is no "bad JSON" here: any non-empty text is the answer.

客戶端說明怎麼送一個請求、怎麼讀它的回答（:class:`TextReply`）；「什麼算可以用」的規則大家都一樣，寫在這裡，四個
客戶端才不會各走各的：

- 拒答拋 :class:`~app.errors.LLMRefusalError`。拒答由分類器判定的模型商（同一個請求會得到同樣的結果）立刻拋出；
  其他的先再問，和結構化輸出的做法相同
- 被輸出上限截斷的回答立刻拋出：半截的回答不能當成完整的回答交出去
- 空的回答會再問，次數是客戶端的內容層嘗試次數

這裡沒有「壞 JSON」這一類：只要不是空的文字就是回答。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.errors import LLMRefusalError, LLMRetryExhaustedError
from app.providers.result import LLMGenerateResult

logger = logging.getLogger(__name__)

_LOG_TEXT_LIMIT = 2000


@dataclass(frozen=True)
class TextReply:
    """What one request for plain text came back with.

    一個純文字請求得到的回答。

    Attributes:
        text: the text the model answered; an empty string when there is none
            模型回答的文字；沒有時為空字串
        reason: why the model stopped, in the provider's own words (for messages and logs)
            模型為什麼停下來，用模型商自己的說法（訊息與 log 用）
        refused: whether the provider declined the request
            模型商是不是拒絕了這個請求
        truncated: whether the answer was cut off by the output limit
            回答是不是被輸出上限截斷
    """

    text: str
    reason: str = ""
    refused: bool = False
    truncated: bool = False


async def generate_text_with_retries(
    ask: Callable[[], Awaitable[TextReply]],
    *,
    model_label: str,
    attempts: int,
    delay: float,
    refusal_is_final: bool,
    truncation_hint: str = "",
) -> LLMGenerateResult:
    """Ask for plain text until a usable answer comes back, or the attempts run out.

    要一段純文字，直到拿到可以用的回答，或嘗試次數用完。

    Args:
        ask: sends one request and reads its reply; a failed request raises from here unchanged
            送出一個請求並讀出回答；請求失敗時從這裡原樣拋出
        model_label: the label of the model, reported with the result
            模型的標籤，隨結果回報
        attempts: the most times to ask
            最多問幾次
        delay: the seconds to wait between two attempts
            兩次嘗試之間等幾秒
        refusal_is_final: whether a refusal is raised at once instead of being asked again
            拒答是不是立刻拋出、不再問
        truncation_hint: what the caller can do about a cut-off answer, appended to the error message
            回答被截斷時呼叫端可以怎麼做，接在錯誤訊息後面

    Returns:
        the result: ``raw_content`` is the text, ``parsed_data`` is empty
        結果：``raw_content`` 是文字，``parsed_data`` 是空的

    Raises:
        LLMRefusalError: if the provider declined (at once, or still on the last attempt)
            若模型商拒絕（立刻，或最後一次仍然拒絕）
        LLMRetryExhaustedError: if the answer was cut off, or is still empty after every attempt
            若回答被截斷，或每次嘗試之後仍是空的
    """
    for attempt in range(1, attempts + 1):
        reply = await ask()
        reason = reply.reason or "UNKNOWN"
        is_last = attempt == attempts
        if reply.truncated:
            logger.error(
                "純文字回答被輸出上限截斷 (model=%s, reason=%s)；原始文字(前 %d 字): %s",
                model_label, reason, _LOG_TEXT_LIMIT, reply.text[:_LOG_TEXT_LIMIT] or "（無）",
            )
            raise LLMRetryExhaustedError(
                f"LLM 輸出被輸出上限截斷（finish_reason={reason}）。{truncation_hint}".rstrip()
            )
        if reply.refused and (refusal_is_final or is_last):
            logger.error("純文字請求被拒絕 (model=%s, reason=%s, 第 %d/%d 次)", model_label, reason, attempt, attempts)
            # 和結構化輸出同一句型：生成腳本以這兩個識別字串把它記成跳過
            # The same wording as structured output: scripts record it as skipped by these two markers.
            raise LLMRefusalError(
                f"LLM API 在所有重試後仍回傳空內容（安全拒答 PROHIBITED_CONTENT，finish_reason={reason}）。"
            )
        if reply.text and not reply.refused:
            logger.info("LLM 純文字輸出成功 -> 第 %d 次嘗試, %d 字元", attempt, len(reply.text))
            return LLMGenerateResult(
                raw_content=reply.text, parsed_data={}, model_name=model_label, attempt_count=attempt
            )
        logger.log(
            logging.ERROR if is_last else logging.WARNING,
            "純文字回答不可用 (model=%s, 第 %d/%d 次, reason=%s, 拒答=%s)",
            model_label, attempt, attempts, reason, reply.refused,
        )
        if is_last:
            raise LLMRetryExhaustedError(f"LLM API 在所有重試後仍回傳空內容（finish_reason={reason}）。")
        await asyncio.sleep(delay)
    raise LLMRetryExhaustedError("LLM 純文字輸出在所有重試後仍然失敗。")
