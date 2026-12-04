"""How failed LLM requests are worded and raised, shared by every LLM client.

LLM 請求失敗時怎麼寫成訊息、怎麼拋出；所有 LLM 客戶端共用。

The generation scripts grade a failure by its ``kind`` and ``error_code``, and fall back to substrings of the
message for a reply that has no error code (``scripts/common/backend_errors.py``). So the wording here is still a
contract:

- a quota or rate-limit message contains ``Quota`` (the scripts pause for 60 seconds);
- no message built here contains the skip-sentence marker (``LLM API 在所有重試後仍回傳空內容``): a failed
  request must not be recorded as a content problem.

生成腳本依 ``kind`` 與 ``error_code`` 替失敗分級；回應沒有錯誤代碼時退回比對訊息的子字串
（``scripts/common/backend_errors.py``）。所以這裡的措辭仍然是約定：

- 額度與限速的訊息含 ``Quota``（腳本據此暫停 60 秒）；
- 這裡組出的訊息都不含跳句識別字串（``LLM API 在所有重試後仍回傳空內容``）：請求失敗不能被記成內容問題。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace

from app.errors import FailureKind, LLMServiceError
from app.outbound import Failure, RetryPolicy, Target, default_message
from app.outbound.failure import DEFAULT_RETRY_ON

#: The kinds a generation request is retried on: everything retryable except a timeout. A model that has not
#: answered within one attempt's limit seldom answers the next time either, and retrying it made a caller wait for
#: the whole deadline (300 seconds, seen with ``gemini-4-neon`` in the 2026-12-03 test on the production host).
#: A timeout still reaches the caller as ``LLM_TIMEOUT``, which says it may be retried.
#: 生成請求會重試的類型：可重試的類型扣掉逾時。一次嘗試的時限內沒回應的模型，再送一次多半也不會回；重試會讓呼叫端
#: 等滿整個總時限（300 秒，2026-12-03 在正式機實測 ``gemini-4-neon`` 時看到）。逾時仍以 ``LLM_TIMEOUT`` 回給呼叫端，
#: 它會說可以重試。
GENERATION_RETRY_ON: frozenset[FailureKind] = DEFAULT_RETRY_ON - {FailureKind.TIMEOUT}

_LIMITED = frozenset({FailureKind.QUOTA, FailureKind.RATE_LIMITED})


def llm_target(label: str) -> Target:
    """Return the outbound target of one LLM service.

    回傳一個 LLM 服務的對外呼叫對象。

    Args:
        label: the service's name in logs and messages (``"LLM API"``, ``"Gemini API"``)
            log 與訊息裡的服務名稱（``"LLM API"``、``"Gemini API"``）

    Returns:
        a target that raises :class:`~app.errors.LLMServiceError` (or the subclass for the kind) with
        the wording the generation scripts rely on
        一個對象：拋 :class:`~app.errors.LLMServiceError`（或該類型對應的子類別），措辭符合生成腳本的約定
    """
    return Target(error=LLMServiceError, label=label, describe=_describe(label))


def _describe(label: str) -> Callable[[Failure, int], str]:
    def describe(failure: Failure, attempts_made: int) -> str:
        if failure.kind in _LIMITED:
            # 訊息含 Quota：生成腳本據此走「暫停 60 秒」
            # The message holds "Quota": the generation scripts pause for 60 seconds on it.
            return f"{label} 額度或速率限制（Quota）: {failure.detail}"
        return default_message(label, failure, attempts_made)

    return describe


def generation_started() -> float:
    """Return the moment a generation starts, for :func:`policy_for_rest_of`.

    回傳一次生成開始的時刻，給 :func:`policy_for_rest_of` 用。
    """
    return time.monotonic()


def policy_for_rest_of(policy: RetryPolicy, started: float, label: str) -> RetryPolicy:
    """Return the policy for the next request of a generation, with what is left of the generation's deadline.

    回傳一次生成的下一個請求要用的政策：總時限是這次生成還剩下的時間。

    A generation can send several requests: the content is retried when it is empty or not valid JSON. The
    policy's deadline covers all of them together, so the caller never waits longer than the deadline however
    the retries fall (plan §9 D3).

    一次生成可能送出好幾個請求：內容是空的或不是合法 JSON 時會重試。政策的總時限涵蓋全部的請求，所以不論重試怎麼
    發生，呼叫端等的時間都不會超過總時限（計畫書 §9 D3）。

    Args:
        policy: the client's request policy; returned unchanged when it has no deadline
            客戶端的請求政策；沒有總時限時原樣回傳
        started: when the generation started, from :func:`generation_started`
            這次生成開始的時刻，來自 :func:`generation_started`
        label: the service's name, for the error message
            服務名稱，錯誤訊息用

    Returns:
        the policy with ``deadline`` set to the time left
        ``deadline`` 設成剩餘時間的政策

    Raises:
        LLMServiceError: with kind ``TIMEOUT`` if the deadline has already passed
            若總時限已經過了（類型是 ``TIMEOUT``）
    """
    if policy.deadline is None:
        return policy
    remaining = policy.deadline - (time.monotonic() - started)
    if remaining <= 0:
        raise LLMServiceError.of(
            FailureKind.TIMEOUT, f"{label} 逾時沒有回應（{policy.deadline:g} 秒的總時限內沒有得到可用的結果）"
        )
    return replace(policy, deadline=remaining)


def unexpected_error(label: str, error: BaseException) -> LLMServiceError:
    """Wrap an exception no classifier recognised, so every LLM failure is an ``LLMServiceError``.

    把分類器都不認得的例外包起來，讓 LLM 的每一種失敗都是 ``LLMServiceError``。

    The class name and the repr are both in the message: exceptions such as ``TimeoutError()`` have an empty
    ``str``. The error has no failure kind, so its code is the fallback ``LLM_SERVICE_ERROR``.

    訊息帶類別名與 repr：``TimeoutError()`` 這類例外的 ``str`` 是空的。這個錯誤沒有失敗類型，代碼是後備的
    ``LLM_SERVICE_ERROR``。

    Args:
        label: the service's name
            服務名稱
        error: the unexpected exception
            非預期的例外

    Returns:
        the error to raise (``from error``)
        要拋的錯誤（配合 ``from error``）
    """
    return LLMServiceError(f"{label} 呼叫發生非預期錯誤: {type(error).__name__}: {error!r}")
