"""How the recording evaluators that listen with a model send their request.

用模型聽音檔的錄音評分器怎麼發請求。

The three evaluators (Gemini, OpenAI, relay) differ only in the SDK call and its classifier; the retry policy, the
error class and the wording are the same, so they live here.

三個評分器（Gemini、OpenAI、中轉站）只有 SDK 呼叫與分類器不同；重試政策、錯誤類別、措辭都一樣，所以放在這裡。
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

from app.core.exceptions import FailureKind, LLMServiceError
from app.infrastructure.llm.failures import llm_target, unexpected_error
from app.infrastructure.outbound import Classifier, RetryPolicy, call

logger = logging.getLogger(__name__)

T = TypeVar("T")

#: One evaluation request: 2 attempts, 90 seconds each, 120 seconds in all. The user is waiting in Telegram for the
#: score, so the total is kept to two minutes (plan §4.9).
#: 一次評分請求：共 2 次嘗試、單次 90 秒、總共 120 秒。使用者在 Telegram 等分數，所以總時間壓在兩分鐘內
#: （計畫書 §4.9）。
EVALUATION_POLICY = RetryPolicy(attempts=2, base_delay=1.0, attempt_timeout=90.0, deadline=120.0)


async def send_evaluation(
    operation: Callable[[], Awaitable[T]], *, label: str, model: str, classify: Classifier
) -> T:
    """Send one evaluation request through the shared call layer; every failure leaves as an LLMServiceError.

    經共用呼叫層送出一次評分請求；任何失敗都以 LLMServiceError 族拋出。

    Args:
        operation: makes the SDK call; called anew for each attempt
            發出 SDK 呼叫；每次嘗試都重新呼叫
        label: the evaluator's name in logs and messages
            log 與訊息裡的評分器名稱
        model: the model name, for logs
            模型名稱，log 用
        classify: the classifier of the SDK in use
            所用 SDK 的分類器

    Returns:
        the SDK response
        SDK 回應

    Raises:
        LLMServiceError: with a failure kind when the request fails for good; without one for an unexpected
            exception (the message carries the type name, the log carries the traceback)
            請求最終失敗時帶著失敗類型；非預期例外則沒有類型（訊息帶型別名，log 帶 traceback）
    """
    try:
        return await call(
            operation,
            target=llm_target(label),
            action=f"evaluate model={model}",
            classify=classify,
            policy=EVALUATION_POLICY,
        )
    except LLMServiceError:
        raise
    except Exception as error:  # noqa: BLE001 - 契約：任何失敗一律以 LLMServiceError 族拋出
        logger.exception("%s 呼叫發生非預期錯誤 (model=%s)", label, model)
        raise unexpected_error(label, error) from error


def unusable_result(label: str, problem: str) -> LLMServiceError:
    """Return the error for a reply that cannot be used as a score: empty, not JSON, or missing fields.

    回傳「回應不能當成評分結果」的錯誤：空的、不是 JSON、或缺欄位。

    The model answered, but with something unusable; asking again may give a valid score, so the kind is
    ``UPSTREAM``.

    模型有回應，但內容不能用；再問一次有機會得到合格的分數，所以類型是 ``UPSTREAM``。

    Args:
        label: the evaluator's name
            評分器名稱
        problem: what is wrong with the reply
            回應哪裡不對

    Returns:
        the error to raise
        要拋的錯誤
    """
    return LLMServiceError.of(FailureKind.UPSTREAM, f"{label} {problem}")
