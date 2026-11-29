"""In-memory records of the latest successful and failed calls to the text LLMs and the speech evaluators.

文字 LLM 與語音評分器最近一次成功、失敗呼叫的記憶體紀錄（計畫書 docs/wip/dashboard_health_FEAT_2026-11-29.md D3）。

The dashboard shows whether these are usable from real calls instead of sending test requests. The base classes
wrap their subclasses' entry points with :func:`recorded`, so every call is recorded without touching the
callers. Records live only in this process and are cleared by a restart.

儀表板用真實呼叫的結果判斷能不能用，不另外發測試請求。基底類別以 ``recorded`` 包住子類別的入口，
不必改呼叫端就能記下每一次呼叫。紀錄只存在這個 process，重啟就清空。
"""

from __future__ import annotations

import functools
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypeVar

F = TypeVar("F", bound=Callable[..., Awaitable[Any]])

# Marks a function already wrapped, so a class is never wrapped twice. 標記已經包過的函式，同一個類別不會包兩次。
_WRAPPED_FLAG = "_call_record_wrapped"


@dataclass(frozen=True)
class CallFailure:
    """One failed call.

    一次失敗的呼叫。

    Attributes:
        at: when it failed, as a Unix timestamp in seconds
            失敗的時間，Unix 時間戳（秒）
        error: the first line of the error message, or the exception class name when it is empty
            錯誤訊息的第一行；訊息是空的時為例外類別名稱
    """

    at: float
    error: str


class CallRecord:
    """The latest successful and failed call of one kind (text LLM or speech evaluation).

    某一種呼叫（文字 LLM 或語音評分）最近一次的成功與失敗。

    Not thread-safe, but every caller runs on the event loop of this process, where updates are atomic.

    不是執行緒安全的；但呼叫端都跑在這個 process 的事件迴圈上，更新不會被打斷。
    """

    def __init__(self) -> None:
        """Create an empty record.

        建立空的紀錄。
        """
        self.last_success: float | None = None
        self.last_failure: CallFailure | None = None

    def success(self) -> None:
        """Record a successful call now.

        記下現在的一次成功呼叫。
        """
        self.last_success = time.time()

    def failure(self, exc: BaseException) -> None:
        """Record a failed call now.

        記下現在的一次失敗呼叫。

        Args:
            exc: the exception the call raised
                呼叫拋出的例外
        """
        message = str(exc).strip()
        self.last_failure = CallFailure(at=time.time(), error=message.splitlines()[0] if message else type(exc).__name__)

    def clear(self) -> None:
        """Forget both records (for tests).

        清掉兩筆紀錄（測試用）。
        """
        self.last_success = None
        self.last_failure = None


text_llm_calls = CallRecord()
speech_eval_calls = CallRecord()


def recorded(record: CallRecord, func: F) -> F:
    """Wrap a coroutine function so each call's outcome is written to ``record``.

    包住一個協程函式，把每次呼叫的結果寫進 ``record``。

    The return value and the exception are passed through unchanged. Cancellation is not a failure and is not
    recorded. Wrapping an already wrapped function returns it as it is.

    回傳值與例外原樣傳出。取消不算失敗、不記錄。已經包過的函式直接回傳。

    Args:
        record: where to record
            記到哪裡
        func: the coroutine function to wrap
            要包的協程函式

    Returns:
        the wrapped function
        包好的函式
    """
    if getattr(func, _WRAPPED_FLAG, False):
        return func

    @functools.wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            result = await func(*args, **kwargs)
        except Exception as exc:
            record.failure(exc)
            raise
        record.success()
        return result

    setattr(wrapper, _WRAPPED_FLAG, True)
    return wrapper  # type: ignore[return-value]


def record_subclass_method(cls: type, name: str, record: CallRecord) -> None:
    """Wrap ``cls``'s own implementation of ``name`` with :func:`recorded`, if it defines one.

    若 ``cls`` 自己實作了 ``name``，以 ``recorded`` 包住它。

    Meant for ``__init_subclass__`` of a base class: inherited implementations are already wrapped on the class
    that defines them, and abstract declarations are left alone.

    給基底類別的 ``__init_subclass__`` 用：繼承來的實作已經在定義它的類別上包過，抽象宣告不動。

    Args:
        cls: the new subclass
            新的子類別
        name: the method name
            方法名稱
        record: where to record
            記到哪裡
    """
    impl = cls.__dict__.get(name)
    if impl is None or getattr(impl, "__isabstractmethod__", False):
        return
    setattr(cls, name, recorded(record, impl))
