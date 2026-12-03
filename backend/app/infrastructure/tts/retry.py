"""Retrying a synthesis according to the engine's policy, within one deadline.

依引擎的重試政策重試合成，所有嘗試共用一個總時限。

The engine classifies failures; this module only executes the policy: exponential backoff, a total deadline, a log
line per retry and on giving up, and an optional callback so the caller can report progress (the Telegram flow edits
its message to "重試中（2/3）"; the web API answers one synchronous request and has no progress channel, so it passes
none). Once ``v2`` reaches ``main`` this is replaced by its shared ``call()`` (plan D7).

引擎負責分類失敗；這個模組只執行政策：指數退避、總時限、每次重試與最後放棄時各記一行 log，以及可選的回調讓呼叫端回報
進度（TG 流程把訊息改成「重試中（2/3）」；網頁 API 是一個同步請求，沒有回報進度的管道，所以不傳）。``v2`` 合回
``main`` 之後由它共用的 ``call()`` 取代（計畫書 D7）。
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

from app.infrastructure.tts.base import RetryPolicy
from app.infrastructure.tts.errors import TTSEngineError, TTSFailureKind

logger = logging.getLogger(__name__)

T = TypeVar("T")

#: A callback told that attempt ``attempt`` of ``total`` is coming (``attempt`` is at least 2); it is awaited before
#: the backoff wait.
#: 回調：第 ``attempt`` 次嘗試（共 ``total`` 次）即將進行（``attempt`` 至少是 2）；在退避等待之前呼叫。
OnRetry = Callable[[int, int], Awaitable[None]]


async def run_with_retry(
    operation: Callable[[], Awaitable[T]],
    policy: RetryPolicy,
    *,
    deadline: float,
    on_retry: OnRetry | None = None,
    engine_id: str | None = None,
) -> T:
    """Run ``operation``, retrying the failures ``policy`` allows, all within ``deadline`` seconds.

    執行 ``operation``，重試 ``policy`` 允許的失敗，全部在 ``deadline`` 秒內完成。

    A failure whose kind is not in ``policy.retry_on``, or the failure of the last attempt, is raised unchanged.
    Running past the deadline raises a ``TIMEOUT`` error even if the current attempt has not failed yet; a
    ``TimeoutError`` raised by ``operation`` itself is not mistaken for it and propagates unchanged.

    類型不在 ``policy.retry_on`` 的失敗，或最後一次嘗試的失敗，原樣拋出。超過總時限時，即使目前這次還沒失敗，也拋出
    ``TIMEOUT``；``operation`` 自己拋出的 ``TimeoutError`` 不會被當成總時限到了，原樣往外拋。

    Args:
        operation: one attempt; raises ``TTSEngineError`` on failure (other exceptions propagate unchanged)
            一次嘗試；失敗時拋出 ``TTSEngineError``（其他例外原樣往外拋）
        policy: which kinds to retry, how many times, and the first backoff
            重試哪些類型、幾次、第一次的退避
        deadline: the total time limit in seconds; must be positive
            總時限，單位秒，必須為正數
        on_retry: awaited before each retry with (attempt number, total attempts); its own failures are logged and
            ignored
            每次重試前以（第幾次、共幾次）呼叫；它自己的失敗只記 log、不影響重試
        engine_id: the engine, for the log and the timeout error
            引擎，用在 log 與逾時的錯誤

    Returns:
        the result of the first successful attempt
        第一次成功的結果

    Raises:
        TTSEngineError: if an attempt fails in a way not retried, the retries run out, or the deadline passes
            若某次失敗不在重試範圍、重試次數用完，或超過總時限
    """
    total = policy.max_retries + 1
    attempt = 1
    try:
        async with asyncio.timeout(deadline) as scope:
            while True:
                try:
                    return await operation()
                except TTSEngineError as error:
                    if error.kind not in policy.retry_on:
                        raise
                    if attempt >= total:
                        logger.error(
                            "TTS 引擎 %s 重試 %d 次後仍失敗（%s）：%s",
                            engine_id or error.engine_id, policy.max_retries, error.kind, error.message,
                        )
                        raise
                    delay = policy.base_delay * 2 ** (attempt - 1)
                    attempt += 1
                    logger.warning(
                        "TTS 引擎 %s 失敗（%s：%s），%.1f 秒後重試（%d/%d）",
                        engine_id or error.engine_id, error.kind, error.message, delay, attempt, total,
                    )
                    if on_retry is not None:
                        try:
                            await on_retry(attempt, total)
                        except Exception:
                            # Showing the progress must never stop the retry itself.
                            # 顯示進度失敗不能讓重試停下來。
                            logger.warning("TTS 重試的進度回調失敗", exc_info=True)
                    await asyncio.sleep(delay)
    except TimeoutError:
        if not scope.expired():
            raise
        logger.warning("TTS 引擎 %s 超過總時限 %g 秒（第 %d 次嘗試）", engine_id, deadline, attempt)
        raise TTSEngineError(
            TTSFailureKind.TIMEOUT,
            f"語音服務超過 {deadline:g} 秒沒有完成，可能正在排隊，請過一兩分鐘再試",
            engine_id=engine_id,
        ) from None
