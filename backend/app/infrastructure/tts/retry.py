"""Running one engine request through the shared outbound layer, retried as the engine's policy allows.

讓引擎的一個請求經過共用的對外請求層，依引擎的重試政策重試。

The engine classifies its own failures into :class:`~app.infrastructure.tts.errors.TTSEngineError` with a message
already worded for the user; :func:`app.infrastructure.outbound.calls.call` does the rest like for every other
service: the backoff, the total deadline, one log line per failed attempt, and the final ``TTS_<KIND>`` error. The
optional callback lets the caller report progress (the Telegram flow edits its message to "重試中（2/3）"; the web
API answers one synchronous request and has no progress channel, so it passes none). See plan
``tts_voicepeak_FEAT_2026-12-02.md`` D7.

引擎自己把失敗分類成 ``TTSEngineError``，訊息已經寫成給使用者看的樣子；其餘和其他服務一樣交給共用的 ``call()``：
退避、總時限、每次失敗一行 log，以及最後的 ``TTS_<類型>`` 錯誤。可選的回調讓呼叫端回報進度（TG 流程把訊息改成
「重試中（2/3）」；網頁 API 是一個同步請求，沒有回報進度的管道，所以不傳）。見計畫書
``tts_voicepeak_FEAT_2026-12-02.md`` D7。
"""

from collections.abc import Awaitable, Callable
from typing import TypeVar

from app.core.exceptions.failure_kind import FailureKind
from app.infrastructure.outbound.calls import RetryNotice, Target, call, default_message
from app.infrastructure.outbound.failure import Failure
from app.infrastructure.tts.base import TTSEngine
from app.infrastructure.tts.errors import TTSEngineError

T = TypeVar("T")

#: A callback told that attempt ``attempt`` of ``total`` is coming (``attempt`` is at least 2); it is awaited before
#: the backoff wait, and its own failures are logged and ignored.
#: 回調：第 ``attempt`` 次嘗試（共 ``total`` 次）即將進行（``attempt`` 至少是 2）；在退避等待之前呼叫，它自己的失敗
#: 只記 log、不影響重試。
OnRetry = Callable[[int, int], Awaitable[None]]


class _EngineFailure(Failure):
    """A failure the engine classified itself; its ``detail`` is the user-facing message.

    引擎自己分類的失敗；``detail`` 就是給使用者看的訊息。

    Told apart from the failures the outbound layer makes on its own (an attempt cut short by the deadline), whose
    detail is not written for the user.

    用來和對外請求層自己產生的失敗（被總時限切掉的嘗試）區分；那些失敗的說明不是寫給使用者看的。
    """


def _classify(error: BaseException) -> Failure | None:
    """Return the failure of an engine error that carries a kind, or ``None`` for anything else.

    回傳帶類型的引擎錯誤的失敗描述；其他例外回傳 ``None``（原樣往外拋）。
    """
    if isinstance(error, TTSEngineError) and error.kind is not None:
        return _EngineFailure(error.kind, error.message, may_have_run=error.kind.may_have_run)
    return None


async def run_with_retry(
    engine: TTSEngine,
    operation: Callable[[], Awaitable[T]],
    *,
    action: str,
    on_retry: OnRetry | None = None,
) -> T:
    """Run ``operation`` through ``call()``, retrying the failures ``engine.retry_policy()`` allows.

    讓 ``operation`` 經過 ``call()``，重試 ``engine.retry_policy()`` 允許的失敗。

    The final error keeps the engine's own message. Running past the policy's deadline raises a ``TIMEOUT`` error
    even if the current attempt has not failed yet; a ``TimeoutError`` raised by ``operation`` itself is not mistaken
    for it and propagates unchanged.

    最後的錯誤沿用引擎自己的訊息。超過政策的總時限時，即使目前這次還沒失敗，也拋出 ``TIMEOUT``；``operation`` 自己
    拋出的 ``TimeoutError`` 不會被當成總時限到了，原樣往外拋。

    Args:
        engine: the engine; gives the policy, the name in messages, and the ID put on the error
            引擎；提供重試政策、訊息裡的名稱，以及標在錯誤上的 ID
        operation: one attempt; raises ``TTSEngineError`` with a kind on failure (other exceptions propagate
            unchanged)
            一次嘗試；失敗時拋出帶類型的 ``TTSEngineError``（其他例外原樣往外拋）
        action: what is being done, for logs (``"synthesize voice=maki"``)
            在做什麼，log 用（``"synthesize voice=maki"``）
        on_retry: awaited before each retry with (attempt number, total attempts)
            每次重試前以（第幾次、共幾次）呼叫

    Returns:
        the result of the first successful attempt
        第一次成功的結果

    Raises:
        TTSEngineError: if an attempt fails in a way not retried, the retries run out, or the deadline passes
            若某次失敗不在重試範圍、重試次數用完，或超過總時限
    """
    policy = engine.retry_policy()

    def describe(failure: Failure, attempts_made: int) -> str:
        if isinstance(failure, _EngineFailure):
            return failure.detail
        if failure.kind is FailureKind.TIMEOUT and policy.deadline is not None:
            return f"語音服務（{engine.label}）超過 {policy.deadline:g} 秒沒有完成，可能正在排隊，請過一兩分鐘再試"
        return default_message(f"語音服務（{engine.label}）", failure, attempts_made)

    async def notify(notice: RetryNotice) -> None:
        # RetryNotice names the attempt that just failed; the callback is told the one that comes next.
        # RetryNotice 給的是剛失敗的那一次；回調要的是接下來那一次。
        if on_retry is not None:
            await on_retry(notice.attempt + 1, notice.attempts)

    try:
        return await call(
            operation,
            target=Target(error=TTSEngineError, label=f"TTS {engine.engine_id}", describe=describe),
            action=action,
            classify=_classify,
            policy=policy,
            on_retry=notify if on_retry is not None else None,
        )
    except TTSEngineError as error:
        # call() builds the final error from the kind and the message alone; the engine ID is added here.
        # call() 只用類型與訊息組出最後的錯誤，引擎 ID 在這裡補上。
        if error.engine_id is None:
            error.engine_id = engine.engine_id
        raise
