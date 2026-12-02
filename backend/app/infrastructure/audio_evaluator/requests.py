"""The error for an evaluation answer that cannot be used as a score.

「回答不能當成評分結果」的錯誤。

The request itself (retries, timeouts, classifying failures) now happens in the LLM service; what is left here
is the one error the backend's own evaluators raise after the answer came back.

請求本身（重試、逾時、失敗的分類）現在都在 LLM 服務那邊；留在這裡的只有回答回來之後、後端自己的評分器會拋的這
一種錯誤。
"""

from app.core.exceptions import FailureKind, LLMServiceError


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
