"""The shared layer every outbound request goes through.

所有對外請求都經過的共用層。

- :mod:`.calls`: :func:`~.calls.call` times, retries and logs a request and raises the service's error with a
  failure kind.
- :mod:`.failure`: what a classifier returns (:class:`~.failure.Failure`) and the retry policy
  (:class:`~.failure.RetryPolicy`).
- :mod:`.httpx_errors` and :mod:`.http`: the classifier and the client setup for clients written on httpx.

- :mod:`.calls`：:func:`~.calls.call` 替一個請求計時、重試、記 log，並拋出帶失敗類型的服務錯誤。
- :mod:`.failure`：分類器回傳的內容（:class:`~.failure.Failure`）與重試政策（:class:`~.failure.RetryPolicy`）。
- :mod:`.httpx_errors`、:mod:`.http`：直接用 httpx 寫的客戶端的分類器與客戶端設定。
"""

from app.infrastructure.outbound.calls import RetryNotice, Target, call, default_message
from app.infrastructure.outbound.failure import Classifier, Failure, RetryPolicy

__all__ = ["Classifier", "Failure", "RetryNotice", "RetryPolicy", "Target", "call", "default_message"]
