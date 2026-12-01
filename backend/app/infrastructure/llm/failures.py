"""How failed LLM requests are worded and raised, shared by every LLM client.

LLM 請求失敗時怎麼寫成訊息、怎麼拋出；所有 LLM 客戶端共用。

The generation scripts grade a failure by substrings of the error message, so the wording here is a contract:

- a quota or rate-limit message contains ``Quota`` (the scripts pause for 60 seconds);
- no message built here contains the skip-sentence marker (``LLM API 在所有重試後仍回傳空內容``): a failed
  request must not be recorded as a content problem.

生成腳本依錯誤訊息的子字串替失敗分級，所以這裡的措辭是約定：

- 額度與限速的訊息含 ``Quota``（腳本據此暫停 60 秒）；
- 這裡組出的訊息都不含跳句識別字串（``LLM API 在所有重試後仍回傳空內容``）：請求失敗不能被記成內容問題。
"""

from __future__ import annotations

from collections.abc import Callable

from app.core.exceptions import FailureKind, LLMServiceError
from app.infrastructure.outbound import Failure, Target, default_message

_LIMITED = frozenset({FailureKind.QUOTA, FailureKind.RATE_LIMITED})


def llm_target(label: str) -> Target:
    """Return the outbound target of one LLM service.

    回傳一個 LLM 服務的對外呼叫對象。

    Args:
        label: the service's name in logs and messages (``"LLM API"``, ``"Gemini API"``)
            log 與訊息裡的服務名稱（``"LLM API"``、``"Gemini API"``）

    Returns:
        a target that raises :class:`~app.core.exceptions.LLMServiceError` (or the subclass for the kind) with
        the wording the generation scripts rely on
        一個對象：拋 :class:`~app.core.exceptions.LLMServiceError`（或該類型對應的子類別），措辭符合生成腳本的約定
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
