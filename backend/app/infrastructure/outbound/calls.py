"""The one place an outbound request is timed, retried, logged and turned into the project's errors.

對外請求唯一計時、重試、記 log、轉成專案自己的錯誤的地方。

Every client goes through :func:`call`. A client writes only how to make the request and whether it is safe to
send again; it must not loop on its own, and the SDK's built-in retries are turned off, so a request is retried in
exactly one layer. See ``docs/wip/outbound_requests_unify_FEAT_2026-12-01.md`` §4.5 and §4.6.

每個客戶端都經過 :func:`call`。客戶端只寫怎麼發請求、重送安不安全；不准自己寫迴圈，SDK 內建的重試也要關掉，
這樣一個請求只在一層重試。見 ``docs/wip/outbound_requests_unify_FEAT_2026-12-01.md`` §4.5、§4.6。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeVar

from app.core.exceptions.outbound import FailureKind, OutboundError
from app.infrastructure.outbound.failure import Classifier, Failure, RetryPolicy

logger = logging.getLogger(__name__)

T = TypeVar("T")

#: What each kind means to a reader, used in the default error message.
#: 每種類型給人看的說法，用在預設的錯誤訊息。
KIND_TEXT: dict[FailureKind, str] = {
    FailureKind.UNREACHABLE: "連不上",
    FailureKind.TIMEOUT: "逾時沒有回應",
    FailureKind.OUTCOME_UNKNOWN: "送出後中斷，不確定有沒有執行",
    FailureKind.RATE_LIMITED: "請求太頻繁",
    FailureKind.QUOTA: "額度用完",
    FailureKind.CONFIG: "設定有誤",
    FailureKind.REJECTED: "拒絕了這個請求",
    FailureKind.UPSTREAM: "服務端出錯",
}

#: The kinds logged at WARNING even when they end the call: expected conditions, not faults.
#: 就算讓呼叫結束也只記 WARNING 的類型：預期內的狀況，不是故障。
_EXPECTED = frozenset({FailureKind.QUOTA, FailureKind.RATE_LIMITED})


@dataclass(frozen=True)
class Target:
    """The service a call goes to: which error it raises and how failures are worded.

    一次呼叫的對象：拋哪個錯誤、失敗怎麼寫成訊息。

    Attributes:
        error: the service's error class; the raised error is ``error.of(kind, message)``
            這個服務的錯誤類別；拋出的錯誤是 ``error.of(kind, message)``
        label: the service's name in logs and default messages (``"LLM API"``, ``"AnkiConnect"``)
            log 與預設訊息裡的服務名稱（``"LLM API"``、``"AnkiConnect"``）
        describe: builds the error message from the final failure and the number of attempts made; ``None`` uses
            :func:`default_message`. A service whose messages are matched elsewhere (the generation scripts match
            substrings of LLM messages) keeps that wording here.
            由最後一次失敗與已嘗試的次數組出錯誤訊息；``None`` 用 :func:`default_message`。訊息會被別處比對的
            服務（生成腳本比對 LLM 訊息的子字串）在這裡維持那些措辭。
    """

    error: type[OutboundError]
    label: str
    describe: Callable[[Failure, int], str] | None = None

    def __post_init__(self) -> None:
        """Reject an error class that cannot carry every kind.

        拒絕不能帶所有類型的錯誤類別。

        Raises:
            ValueError: if ``error`` is not a service root (it has no ``service``, stands for particular kinds, or
                is a content class): ``error.of(kind, …)`` could then fail or pick another service's class
                若 ``error`` 不是服務根類別（沒有 ``service``、只代表特定類型，或是內容類別）：這樣
                ``error.of(kind, …)`` 可能失敗，或挑到別的服務的類別
        """
        error = self.error
        if not error.service or error.kinds or error.content_retryable is not None:
            raise ValueError(f"Target.error 要是服務根類別（例如 LLMServiceError），不是 {error.__name__}")

    def message(self, failure: Failure, attempts_made: int) -> str:
        """Return the error message for the final failure.

        回傳最後一次失敗的錯誤訊息。

        Args:
            failure: the final failure
                最後一次失敗
            attempts_made: how many attempts were made
                一共試了幾次

        Returns:
            what ``describe`` builds, or :func:`default_message` when there is none
            ``describe`` 組出的訊息；沒有 ``describe`` 時是 :func:`default_message` 的
        """
        if self.describe is not None:
            return self.describe(failure, attempts_made)
        return default_message(self.label, failure, attempts_made)


@dataclass(frozen=True)
class RetryNotice:
    """What a caller is told before a retry, so it can show progress.

    重試之前告訴呼叫端的內容，讓它可以顯示進度。

    Attributes:
        attempt: the attempt that just failed, counted from 1
            剛失敗的是第幾次嘗試（從 1 起算）
        attempts: the total number of attempts allowed
            總共可以嘗試幾次
        failure: why that attempt failed
            那一次失敗的原因
        delay: the wait before the next attempt, in seconds
            下一次嘗試之前要等的秒數
    """

    attempt: int
    attempts: int
    failure: Failure
    delay: float


def default_message(label: str, failure: Failure, attempts_made: int) -> str:
    """Return the default error message: the service, what went wrong, the detail, and the attempts made.

    回傳預設的錯誤訊息：服務、出了什麼事、細節、試了幾次。

    Args:
        label: the service's name
            服務名稱
        failure: the final failure
            最後一次失敗
        attempts_made: how many attempts were made
            一共試了幾次

    Returns:
        the message, for example ``AnkiConnect 連不上（ConnectError: …），共嘗試 3 次``
        訊息，例如 ``AnkiConnect 連不上（ConnectError: …），共嘗試 3 次``
    """
    tried = f"，共嘗試 {attempts_made} 次" if attempts_made > 1 else ""
    return f"{label} {KIND_TEXT[failure.kind]}（{failure.detail}）{tried}"


async def call(
    operation: Callable[[], Awaitable[T]],
    *,
    target: Target,
    action: str,
    classify: Classifier,
    policy: RetryPolicy,
    safe_to_resend: bool = True,
    on_retry: Callable[[RetryNotice], Awaitable[None]] | None = None,
) -> T:
    """Make an outbound request, retrying it as the policy allows.

    發一個對外請求，依政策重試。

    Each attempt runs under ``policy.attempt_timeout`` (cut short by what is left of ``policy.deadline``). A failed
    attempt is classified; an exception the classifier does not recognise propagates unchanged. The attempt is
    retried when its kind is in ``policy.retry_on``, attempts and the deadline allow, and sending again is safe. A
    rate-limited attempt is retried once, and only when the service named a wait no longer than
    ``policy.max_retry_after``. Otherwise the target's error is raised with the failure's kind.

    每次嘗試都在 ``policy.attempt_timeout`` 之內（``policy.deadline`` 剩下的時間更短時以它為準）。失敗的嘗試交給分類
    器；分類器不認得的例外原樣往外拋。類型在 ``policy.retry_on`` 裡、次數與總時限還夠、而且重送安全時才重試。被限速
    的嘗試只重試一次，而且對方指定的等待不超過 ``policy.max_retry_after`` 才重試。否則拋出對象的錯誤，帶著失敗類型。

    Args:
        operation: makes the request; called anew for each attempt
            發請求；每次嘗試都重新呼叫
        target: the service: its error class, name and message wording
            對象服務：錯誤類別、名稱、訊息的寫法
        action: what is being done, for logs (``"chat.completions"``, ``"addNote"``)
            在做什麼，log 用（``"chat.completions"``、``"addNote"``）
        classify: turns this SDK's exceptions into failures
            把這個 SDK 的例外變成失敗描述
        policy: the retry policy
            重試政策
        safe_to_resend: whether sending the request a second time is harmless when the first may have been carried
            out. When ``False``, a failure that may have run is not retried and its kind becomes
            ``OUTCOME_UNKNOWN``.
            第一次可能已經被執行時，再送一次有沒有害。``False`` 時，可能已執行的失敗不重試，類型改成
            ``OUTCOME_UNKNOWN``。
        on_retry: awaited before each wait, so the caller can show progress; its own errors are logged and ignored
            每次等待之前呼叫，讓呼叫端顯示進度；它自己出錯只記 log、不影響呼叫

    Returns:
        the result of ``operation``
        ``operation`` 的結果

    Raises:
        OutboundError: the target's error (``target.error.of(kind, message)``) when the request fails for good
            請求最終失敗時，對象的錯誤（``target.error.of(kind, message)``）
    """
    started = _now()
    rate_limit_retried = False
    attempt = 0
    while True:
        attempt += 1
        try:
            result = await _attempt(operation, _attempt_timeout(policy, started))
        except Exception as error:  # noqa: BLE001 - 交給分類器；認不得的原樣往外拋
            failure = error.failure if isinstance(error, _AttemptTimedOut) else classify(error)
            if failure is None:
                raise
            cause = error.__cause__ if isinstance(error, _AttemptTimedOut) else error
        else:
            if attempt > 1:
                logger.info("對外請求在第 %d 次嘗試成功 service=%s action=%s", attempt, target.label, action)
            return result

        if not safe_to_resend and failure.may_have_run:
            raise _final(target, action, failure.as_outcome_unknown(), attempt, policy, cause) from cause

        delay = _retry_delay(failure, attempt, policy, started, rate_limit_retried)
        if delay is None:
            raise _final(target, action, failure, attempt, policy, cause) from cause

        rate_limit_retried = rate_limit_retried or failure.kind is FailureKind.RATE_LIMITED
        _log(logging.WARNING, target, action, failure, attempt, policy, f" wait={delay:.1f}s")
        if on_retry is not None:
            try:
                await on_retry(RetryNotice(attempt, policy.attempts, failure, delay))
            except Exception:  # noqa: BLE001 - 顯示進度失敗不能讓請求失敗
                logger.warning("回報重試進度時出錯 service=%s action=%s", target.label, action, exc_info=True)
        await _sleep(delay)


class _AttemptTimedOut(Exception):
    """An attempt ran past its own limit (as opposed to a timeout the SDK raised).

    一次嘗試超過了這一層給它的時間（不是 SDK 自己拋的逾時）。
    """

    def __init__(self, seconds: float) -> None:
        super().__init__(f"{seconds:g} 秒內沒有回應")
        self.failure = Failure(FailureKind.TIMEOUT, f"{seconds:g} 秒內沒有回應", may_have_run=True)


async def _attempt(operation: Callable[[], Awaitable[T]], timeout: float | None) -> T:
    """Run one attempt, raising :class:`_AttemptTimedOut` when this layer's own limit expires.

    跑一次嘗試；這一層自己的時限到期時拋 :class:`_AttemptTimedOut`。

    A ``TimeoutError`` the operation raises by itself (a socket or SDK timeout) is not this layer's: it goes to
    the classifier like any other exception. Since Python 3.11 ``asyncio.TimeoutError`` is the built-in
    ``TimeoutError``, so the two cannot be told apart by type; the timeout scope is asked instead.

    operation 自己拋的 ``TimeoutError``（socket 或 SDK 的逾時）不算這一層的：它和其他例外一樣交給分類器。
    Python 3.11 起 ``asyncio.TimeoutError`` 就是內建的 ``TimeoutError``，靠型別分不出來，所以問逾時範圍。
    """
    if timeout is None:
        return await operation()
    scope: asyncio.Timeout | None = None
    try:
        async with asyncio.timeout(timeout) as scope:
            return await operation()
    except TimeoutError as error:
        if scope is not None and scope.expired():
            raise _AttemptTimedOut(timeout) from error
        raise


def _attempt_timeout(policy: RetryPolicy, started: float) -> float | None:
    """Return the limit of the next attempt: the attempt timeout, or what is left of the deadline if shorter.

    回傳下一次嘗試的時限：單次時限，或總時限剩下的時間（比較短時）。
    """
    if policy.deadline is None:
        return policy.attempt_timeout
    remaining = max(policy.deadline - (_now() - started), 0.001)
    return remaining if policy.attempt_timeout is None else min(policy.attempt_timeout, remaining)


def _retry_delay(
    failure: Failure, attempt: int, policy: RetryPolicy, started: float, rate_limit_retried: bool
) -> float | None:
    """Return how long to wait before retrying, or ``None`` when the failure is final.

    回傳重試之前要等多久；這次失敗就是結果時為 ``None``。
    """
    if attempt >= policy.attempts:
        return None
    if failure.kind is FailureKind.RATE_LIMITED:
        # 被限速：對方有說等多久、而且不太久才等；只等一次（計畫書 §9 D2）
        # Rate-limited: wait only when the service says how long and it is short; once (plan §9 D2).
        if rate_limit_retried or failure.retry_after is None or failure.retry_after > policy.max_retry_after:
            return None
        delay = failure.retry_after
    elif failure.kind in policy.retry_on:
        backoff = min(policy.base_delay * 2 ** (attempt - 1), policy.max_delay)
        delay = min(failure.retry_after, policy.max_delay) if failure.retry_after is not None else backoff
    else:
        return None
    if policy.deadline is not None and (_now() - started) + delay >= policy.deadline:
        return None
    return delay


def _final(
    target: Target,
    action: str,
    failure: Failure,
    attempts_made: int,
    policy: RetryPolicy,
    cause: BaseException | None,
) -> OutboundError:
    """Log the final failure and build the error to raise.

    記下最後的失敗，建立要拋的錯誤。

    The log line ends with the classes of the whole exception chain: the detail names only the outermost one, and
    the root cause (a certificate error under a connection error, for example) is often what explains the failure.

    log 那一行最後列出整條例外鏈的類別：說明裡只有最外層的，而真正說明原因的常是最底下那一個（例如連線錯誤底下的
    憑證錯誤）。
    """
    level = logging.WARNING if failure.kind in _EXPECTED else logging.ERROR
    _log(level, target, action, failure, attempts_made, policy, f" 放棄 chain={_chain(cause)}")
    return target.error.of(failure.kind, target.message(failure, attempts_made))


def _chain(error: BaseException | None, limit: int = 5) -> str:
    """Return the class names along an exception's cause chain, outermost first.

    回傳一個例外的原因鏈上各例外的類別名，最外層在前。
    """
    names: list[str] = []
    while error is not None and len(names) < limit:
        names.append(type(error).__name__)
        error = error.__cause__ or error.__context__
    return "<".join(names) or "-"


def _log(
    level: int, target: Target, action: str, failure: Failure, attempt: int, policy: RetryPolicy, suffix: str
) -> None:
    """Write the one log line of a failed attempt, with the same fields for every service.

    記一次失敗嘗試的那一行 log；每個服務的欄位都一樣。
    """
    logger.log(
        level,
        "對外請求失敗 service=%s action=%s attempt=%d/%d kind=%s status=%s detail=%s%s",
        target.label, action, attempt, policy.attempts, failure.kind.value, failure.status, failure.detail, suffix,
    )


def _now() -> float:
    """Return the clock used for deadlines (a function so tests can replace it).

    回傳算總時限用的時鐘（寫成函式讓測試可以替換）。
    """
    return time.monotonic()


async def _sleep(seconds: float) -> None:
    """Wait between attempts (a function so tests can replace it without patching asyncio).

    兩次嘗試之間的等待（寫成函式讓測試可以替換，不必動 asyncio）。
    """
    await asyncio.sleep(seconds)
