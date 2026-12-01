"""The failure kinds of outbound requests.

對外請求的失敗類型。

Kept in a module of its own, with no imports from the rest of the package, so the base error class can name the
type without importing the outbound error classes.

獨立成一個模組、不 import 套件裡的其他東西：這樣基礎錯誤類別可以用這個型別，又不必 import 對外請求的錯誤類別。
"""

from __future__ import annotations

from enum import StrEnum


class FailureKind(StrEnum):
    """Why an outbound request failed; the same eight kinds for every service.

    對外請求失敗的原因；所有服務共用同樣的八種。

    Attributes:
        UNREACHABLE: the request never arrived (refused, DNS failure, timeout while connecting)
            請求沒有送到（連線被拒、DNS 失敗、連線階段逾時）
        TIMEOUT: connected, but no answer in time
            連上了，但等不到回應
        OUTCOME_UNKNOWN: interrupted after sending an action that is not safe to send again
            送出後中斷，而這個動作重送不安全
        RATE_LIMITED: too many requests; waiting a little fixes it
            太頻繁，等一下就好
        QUOTA: the quota is used up
            額度用完
        CONFIG: a key, permission, model name, URL or executable is set wrong
            金鑰、權限、模型名、網址或執行檔設定有誤
        REJECTED: the service understood the request and refused this input
            對方看懂了，但拒絕這個輸入
        UPSTREAM: the service itself failed (5xx, an unreadable reply, a connection dropped midway)
            對方出錯（5xx、看不懂的回應、連線中途斷掉）
    """

    UNREACHABLE = "unreachable"
    TIMEOUT = "timeout"
    OUTCOME_UNKNOWN = "outcome_unknown"
    RATE_LIMITED = "rate_limited"
    QUOTA = "quota"
    CONFIG = "config"
    REJECTED = "rejected"
    UPSTREAM = "upstream"

    @property
    def retryable(self) -> bool:
        """Whether sending the same request again later can succeed.

        同樣的請求稍後再送有沒有機會成功。

        ``OUTCOME_UNKNOWN`` is not retryable: the result has to be checked first.

        ``OUTCOME_UNKNOWN`` 不算：要先確認結果。
        """
        return self in _RETRYABLE

    @property
    def may_have_run(self) -> bool:
        """Whether the service may have carried out the request when it fails this way.

        以這種方式失敗時，對方有沒有可能已經執行了這個請求。

        This is the usual answer for the kind. A classifier may say otherwise for one particular failure (waiting
        for a free connection times out before anything is sent).

        這是這種類型通常的答案。分類器可以對某一次失敗給不同的答案（等不到連線池的空位而逾時，其實還沒送出）。
        """
        return self in _MAY_HAVE_RUN


_RETRYABLE = frozenset(
    {FailureKind.UNREACHABLE, FailureKind.TIMEOUT, FailureKind.RATE_LIMITED, FailureKind.UPSTREAM}
)

_MAY_HAVE_RUN = frozenset({FailureKind.TIMEOUT, FailureKind.OUTCOME_UNKNOWN, FailureKind.UPSTREAM})
