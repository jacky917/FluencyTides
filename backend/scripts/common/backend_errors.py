"""How the generation scripts read a failed response from the backend and decide what to do next.

生成腳本怎麼讀後端的失敗回應、決定下一步。

The backend's error body carries ``error_code``, and for failures of the services it calls (the LLM, AnkiConnect)
also ``kind`` and ``retryable`` (``docs/wip/outbound_requests_unify_FEAT_2026-12-01.md`` §4.10). The scripts decide
from those fields. Substring matching on the message is kept only as a fallback, for a reply that has no error
code (a proxy's own error page, or a backend older than these fields) and for a safety block a relay reports
inside another error's message.

後端的錯誤回應帶 ``error_code``；它呼叫的服務（LLM、AnkiConnect）失敗時另外帶 ``kind`` 與 ``retryable``
（``docs/wip/outbound_requests_unify_FEAT_2026-12-01.md`` §4.10）。腳本依這些欄位決定。比對訊息的子字串只留作
後備：回應沒有錯誤代碼時（代理自己的錯誤頁，或還沒有這些欄位的舊後端），以及中轉站把安全封鎖寫在別種錯誤的
訊息裡時。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import httpx

from app.core.exceptions import FailureKind

#: What a script does after a failed generation request.
#:
#: - ``pause``: the quota or the rate limit was hit; wait, then go on with the next sentence
#: - ``skip``: this sentence cannot be generated (a refusal, unusable output); record the failure and go on
#: - ``stop``: going on would repeat the failure or make things worse (wrong settings, Anki not reachable, a
#:   write whose result is unknown); stop the script. :func:`stop_reason` says which
#: - ``server_error``: a 5xx that is none of the above; record the failure and go on
#: - ``unexpected``: anything else; stop the script
#:
#: 生成請求失敗後腳本要做什麼。
#:
#: - ``pause``：撞到額度或速率限制；等一下，接著做下一句
#: - ``skip``：這一句生成不了（拒答、輸出不能用）；記失敗，接著做
#: - ``stop``：接著做只會重複失敗或把事情弄糟（設定有誤、連不上 Anki、寫入的結果不確定）；中止腳本。是哪一種由
#:   :func:`stop_reason` 說明
#: - ``server_error``：不屬於以上的 5xx；記失敗，接著做
#: - ``unexpected``：其他；中止腳本
Verdict = Literal["pause", "skip", "stop", "server_error", "unexpected"]

_LIMITED_KINDS = frozenset({FailureKind.QUOTA, FailureKind.RATE_LIMITED})
_CONTENT_CODES = frozenset({"LLM_REFUSAL", "LLM_RETRY_EXHAUSTED"})

#: Failure kinds of AnkiConnect that mean Anki itself is not answering: every sentence would fail the same way,
#: and none of them is the sentence's fault.
#: AnkiConnect 的這幾種失敗表示 Anki 本身沒有回應：每一句都會一樣失敗，而且都不是句子的問題。
_ANKI_DOWN_KINDS = frozenset({FailureKind.UNREACHABLE, FailureKind.TIMEOUT})
_ANKI_CODE_PREFIX = "ANKI_"

#: Message substrings from before the error fields existed (see the module docstring for when they still apply).
#: 錯誤欄位出現之前的訊息子字串（什麼時候還會用到見模組說明）。
_LIMITED_MARKERS = ("429", "Quota")
_CONTENT_MARKERS = ("LLM API 在所有重試後仍回傳空內容", "PROHIBITED_CONTENT")


@dataclass(frozen=True)
class BackendFailure:
    """A failed response from the backend, as the scripts read it.

    後端的失敗回應（腳本讀到的樣子）。

    Attributes:
        status: the HTTP status code
            HTTP 狀態碼
        error_code: the backend's error code; ``None`` when the body is not the backend's error JSON
            後端的錯誤代碼；回應不是後端的錯誤 JSON 時為 ``None``
        kind: the failure kind of a service the backend calls (``quota``, ``config``, ...); ``None`` otherwise
            後端呼叫的服務失敗時的失敗類型（``quota``、``config`` 等）；其他情況為 ``None``
        retryable: whether sending the same request again later can succeed; ``None`` when the backend does not say
            同樣的請求稍後再送有沒有機會成功；後端沒說時為 ``None``
        text: the raw response text
            回應的原始文字
    """

    status: int
    error_code: str | None
    kind: str | None
    retryable: bool | None
    text: str


def read_failure(response: httpx.Response) -> BackendFailure:
    """Read a failed response from the backend.

    讀後端的失敗回應。

    Args:
        response: the response with an error status
            狀態碼是錯誤的回應

    Returns:
        the failure; its error fields are ``None`` when the body is not a JSON object (a proxy's HTML page, for
        example)
        失敗的內容；回應不是 JSON 物件時（例如代理的 HTML 頁面）各錯誤欄位為 ``None``
    """
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        body = {}
    code, kind, retryable = body.get("error_code"), body.get("kind"), body.get("retryable")
    return BackendFailure(
        status=response.status_code,
        error_code=code if isinstance(code, str) else None,
        kind=kind if isinstance(kind, str) else None,
        retryable=retryable if isinstance(retryable, bool) else None,
        text=response.text,
    )


def grade(failure: BackendFailure) -> Verdict:
    """Decide what a script does after a failed generation request.

    決定生成請求失敗後腳本要做什麼。

    The error fields decide first. A relay can report a safety block as a plain 400 whose message holds
    ``PROHIBITED_CONTENT``; that is still a sentence to skip, so the content markers are checked for every reply.
    The quota markers are checked only when the reply has no error code: a coded error that is not about the
    quota must not be paused on because its message happens to contain ``429``.

    先看錯誤欄位。中轉站可能把安全封鎖回成一般的 400、訊息裡帶 ``PROHIBITED_CONTENT``，那仍然是要跳過的句子，所以
    內容類的識別字串每個回應都檢查。額度類的識別字串只在回應沒有錯誤代碼時才檢查：有代碼、又不是額度的錯誤，不能
    因為訊息裡碰巧有 ``429`` 就暫停。

    Args:
        failure: the failed response, from :func:`read_failure`
            失敗回應，來自 :func:`read_failure`

    Returns:
        the verdict (see :data:`Verdict`)
        判定（見 :data:`Verdict`）
    """
    if failure.kind in _LIMITED_KINDS:
        return "pause"
    if failure.kind == FailureKind.OUTCOME_UNKNOWN:
        # 寫入可能已經發生：不能記成這一句的失敗，也不能接著做（下一句會在不確定的狀態上繼續寫）
        # The write may have happened: this is not the sentence's failure, and going on would write more on top
        # of an unknown state.
        return "stop"
    if failure.error_code in _CONTENT_CODES or any(marker in failure.text for marker in _CONTENT_MARKERS):
        return "skip"
    if failure.kind == FailureKind.CONFIG or _anki_is_down(failure):
        return "stop"
    if failure.error_code is None and any(marker in failure.text for marker in _LIMITED_MARKERS):
        return "pause"
    if failure.status >= 500:
        return "server_error"
    return "unexpected"


def _anki_is_down(failure: BackendFailure) -> bool:
    code = failure.error_code or ""
    return code.startswith(_ANKI_CODE_PREFIX) and failure.kind in _ANKI_DOWN_KINDS


def stop_reason(failure: BackendFailure) -> str:
    """Return what to tell the person running the script when the verdict is ``stop``.

    回傳判定是 ``stop`` 時要告訴執行腳本的人的話。

    Args:
        failure: the failed response whose verdict is ``stop``
            判定為 ``stop`` 的失敗回應

    Returns:
        one sentence: what happened and what to do before running the script again
        一句話：發生了什麼，以及再執行腳本之前要做什麼
    """
    if failure.kind == FailureKind.OUTCOME_UNKNOWN:
        return "寫入 Anki 的請求送出後中斷，不確定有沒有成功：請先到 Anki 確認這一句的卡片有沒有建立，再重新執行。"
    if _anki_is_down(failure):
        return "連不上 Anki 或 Anki 沒有回應，每一句都會一樣失敗：請確認電腦版 Anki 已開啟、沒有卡在對話框，再重新執行。"
    return "後端回報設定有誤，每一句都會一樣失敗：請修正設定後再執行。"


def worth_resending(response: httpx.Response) -> bool:
    """Return whether a script should send the same request again after this failed response.

    回傳收到這個失敗回應之後，腳本該不該把同一個請求再送一次。

    Only a gateway-type status (502, 503, 504) is ever resent, and not when the backend says that trying again
    cannot help (``retryable: false``): the quota is used up, the settings are wrong, the content was refused, or
    the result of a write is unknown. The backend has already retried what could be retried, so resending those
    only repeats the failure.

    只有閘道類的狀態碼（502、503、504）才可能重送；後端明說再試也沒用（``retryable: false``）時不重送：額度用完、
    設定有誤、內容被拒、寫入的結果不確定。能重試的後端自己已經重試過了，這些再送一次只是重複同樣的失敗。

    Args:
        response: the response with an error status
            狀態碼是錯誤的回應

    Returns:
        whether to resend
        要不要重送
    """
    if response.status_code not in (502, 503, 504):
        return False
    return read_failure(response).retryable is not False
