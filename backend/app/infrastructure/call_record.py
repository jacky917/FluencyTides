"""In-memory records of the latest successful and failed calls to the text LLMs and the speech evaluators.

文字 LLM 與語音評分器最近一次成功、失敗呼叫的記憶體紀錄（計畫書 docs/wip/dashboard_health_FEAT_2026-11-29.md D3）。

The dashboard shows whether these are usable from real calls instead of sending test requests. The base classes
wrap their subclasses' entry points with :func:`recorded`, so every call through those entry points is recorded
without touching the callers. One record covers every route and model of its kind. Records live only in this
process (the backend runs a single worker, see ``backend/Dockerfile``) and are cleared by a restart.

儀表板用真實呼叫的結果判斷能不能用，不另外發測試請求。基底類別以 ``recorded`` 包住子類別的入口，
經過這些入口的每一次呼叫都會記下，不必改呼叫端。一筆紀錄涵蓋同一種呼叫的所有用途鍵與模型。紀錄只存在
這個 process（後端只跑一個 worker，見 ``backend/Dockerfile``），重啟就清空。
"""

from __future__ import annotations

import functools
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

F = TypeVar("F", bound=Callable[..., Awaitable[Any]])

# Marks a function already wrapped, so the same function object is never wrapped twice (for example one assigned
# to another class).
# 標記已經包過的函式，同一個函式物件不會被包兩次（例如同一個函式被指派給另一個類別）。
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
        source: what was called, for example the client's model label; ``None`` when unknown
            呼叫的對象，例如客戶端的模型標籤；不知道時為 ``None``
    """

    at: float
    error: str
    source: str | None = None


class CallRecord:
    """The latest successful and failed call of one kind (text LLM or speech evaluation).

    某一種呼叫（文字 LLM 或語音評分）最近一次的成功與失敗。

    Not thread-safe, but every caller runs on the event loop of this process (the web app and the Telegram bot
    share it), where updates are atomic.

    不是執行緒安全的；但呼叫端都跑在這個 process 的事件迴圈上（網站與 Telegram bot 共用），更新不會被打斷。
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

    def failure(self, exc: BaseException, source: str | None = None) -> None:
        """Record a failed call now.

        記下現在的一次失敗呼叫。

        Args:
            exc: the exception the call raised
                呼叫拋出的例外
            source: what was called, for example the client's model label
                呼叫的對象，例如客戶端的模型標籤
        """
        message = str(exc).strip()
        error = message.splitlines()[0] if message else type(exc).__name__
        self.last_failure = CallFailure(at=time.time(), error=error, source=source)

    def clear(self) -> None:
        """Forget both records (for tests).

        清掉兩筆紀錄（測試用）。
        """
        self.last_success = None
        self.last_failure = None


text_llm_calls = CallRecord()
speech_eval_calls = CallRecord()


def _source_of(args: tuple[Any, ...]) -> str | None:
    """Return a short name for what a wrapped method was called on.

    回傳被包住的方法所屬物件的簡短名稱。

    Args:
        args: the call's positional arguments; the first is ``self``
            呼叫的位置參數；第一個是 ``self``

    Returns:
        the object's ``model_label`` when it has one, otherwise its class name; ``None`` without arguments
        物件有 ``model_label`` 時用它，否則用類別名稱；沒有參數時為 ``None``
    """
    if not args:
        return None
    label = getattr(args[0], "model_label", None)
    return label if isinstance(label, str) and label else type(args[0]).__name__


def recorded(record: CallRecord, func: F, *, not_failures: tuple[type[BaseException], ...] = ()) -> F:
    """Wrap a coroutine function so each call's outcome is written to ``record``.

    包住一個協程函式，把每次呼叫的結果寫進 ``record``。

    Only whether the call itself raised counts: any ``Exception`` is a failure, including ones caused by the
    input, except the classes in ``not_failures``, which are expected outcomes and are recorded as neither.
    Cancellation (including a caller's own ``asyncio.wait_for`` timeout) is not recorded. The return value and
    the exception are passed through unchanged, even if recording itself fails. Wrapping an already wrapped
    function returns it as it is.

    只看呼叫本身有沒有拋出例外：任何 ``Exception`` 都算失敗（包括輸入造成的），``not_failures`` 裡的類別
    除外，它們是預期內的結果，成功、失敗都不記。取消（包括呼叫端自己用 ``asyncio.wait_for`` 造成的逾時）
    不記錄。回傳值與例外原樣傳出，記錄本身出錯也一樣。已經包過的函式直接回傳。

    Args:
        record: where to record
            記到哪裡
        func: the coroutine function to wrap; a plain ``async def``, not a static or class method
            要包的協程函式；一般的 ``async def``，不是 static 或 class method
        not_failures: exception classes that are expected outcomes rather than failures
            屬於預期結果、不算失敗的例外類別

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
        except not_failures:
            raise
        except Exception as exc:
            try:
                record.failure(exc, _source_of(args))
            except Exception:  # noqa: BLE001 - recording must never replace the real error 記錄不能取代真正的錯誤
                logger.exception("記錄呼叫失敗時出錯")
            raise
        record.success()
        return result

    setattr(wrapper, _WRAPPED_FLAG, True)
    return wrapper  # type: ignore[return-value]


def record_subclass_method(
    cls: type, name: str, record: CallRecord, *, not_failures: tuple[type[BaseException], ...] = ()
) -> None:
    """Wrap ``cls``'s own implementation of ``name`` with :func:`recorded`, if it defines one.

    若 ``cls`` 自己實作了 ``name``，以 ``recorded`` 包住它。

    Meant for ``__init_subclass__`` of a base class: inherited implementations are already wrapped on the class
    that defines them, and abstract declarations are left alone. An override that calls ``super().<name>()``
    records the same call twice, which gives the same result.

    給基底類別的 ``__init_subclass__`` 用：繼承來的實作已經在定義它的類別上包過，抽象宣告不動。
    覆寫時呼叫 ``super().<name>()`` 的話，同一次呼叫會記兩次，結果相同。

    Args:
        cls: the new subclass
            新的子類別
        name: the method name
            方法名稱
        record: where to record
            記到哪裡
        not_failures: exception classes that are expected outcomes, see :func:`recorded`
            屬於預期結果的例外類別，見 ``recorded``
    """
    impl = cls.__dict__.get(name)
    if impl is None or getattr(impl, "__isabstractmethod__", False):
        return
    setattr(cls, name, recorded(record, impl, not_failures=not_failures))
