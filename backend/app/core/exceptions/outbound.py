"""Failure kinds and the base error of outbound requests.

對外請求的失敗類型與基礎錯誤。

An outbound request is any call the backend makes to another service (AnkiConnect, an LLM endpoint, the STT
server, and so on). Every such failure is described by a service and a kind; the error code is built from the
two (``ANKI_UNREACHABLE``, ``LLM_CONFIG``), so callers can react to the kind without knowing each service's
codes. See ``docs/wip/outbound_requests_unify_FEAT_2026-12-01.md`` §4.2 and §4.3.

對外請求是後端對其他服務的呼叫（AnkiConnect、LLM 端點、STT 伺服器等）。每一次失敗都用「服務＋類型」描述，錯誤
代碼由兩者組成（``ANKI_UNREACHABLE``、``LLM_CONFIG``），呼叫端看類型就能反應，不必認識每個服務的代碼。見
``docs/wip/outbound_requests_unify_FEAT_2026-12-01.md`` §4.2、§4.3。
"""

from __future__ import annotations

from enum import StrEnum
from typing import ClassVar, Self, TypeVar

from .base import InfrastructureBaseError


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


_RETRYABLE = frozenset(
    {FailureKind.UNREACHABLE, FailureKind.TIMEOUT, FailureKind.RATE_LIMITED, FailureKind.UPSTREAM}
)


class OutboundError(InfrastructureBaseError):
    """The base error of a failed outbound request: a service plus a failure kind.

    對外請求失敗的基礎錯誤：服務加上失敗類型。

    Each service has one subclass that sets ``service``. A subclass may also stand for particular kinds
    (``kinds``) and default to one (``default_kind``); :meth:`of` picks the right class for a kind, so the class
    and the kind of an error never disagree. Build errors with :meth:`of` when the kind is known.

    每個服務有一個子類別設定 ``service``。子類別還可以代表特定的類型（``kinds``）並預設其中一種
    （``default_kind``）；:meth:`of` 依類型挑對的類別，所以一個錯誤的類別和類型不會對不上。知道類型時用
    :meth:`of` 建立錯誤。

    Attributes:
        service: the code prefix of the service (``"ANKI"``, ``"LLM"``); empty for an error that keeps its own
            code whatever the kind
            服務的代碼前綴（``"ANKI"``、``"LLM"``）；空字串表示不論類型都用自己的代碼
        kinds: the kinds this class stands for; :meth:`of` returns this class for them
            這個類別代表的類型；:meth:`of` 對這些類型回傳這個類別
        default_kind: the kind used when none is given
            沒有給類型時用的類型
        content_retryable: for an error without a kind (a content problem), whether trying again can help;
            ``None`` when that is unknown
            沒有類型的錯誤（內容問題）再試一次有沒有用；不知道時為 ``None``
        kind: this error's failure kind; ``None`` when the failure is not classified
            這個錯誤的失敗類型；沒有分類時為 ``None``
        error_code: ``{service}_{KIND}`` when both are set, otherwise the class's own code
            兩者都有時是 ``{service}_{KIND}``，否則是類別自己的代碼
    """

    service: ClassVar[str] = ""
    kinds: ClassVar[frozenset[FailureKind]] = frozenset()
    default_kind: ClassVar[FailureKind | None] = None
    content_retryable: ClassVar[bool | None] = None

    def __init__(self, message: str, *, kind: FailureKind | None = None) -> None:
        """Create the error with a message and, when known, its failure kind.

        以訊息建立錯誤；知道失敗類型時一併給。

        Args:
            message: the human-readable error message
                人類可讀的錯誤訊息
            kind: the failure kind; ``None`` uses the class's ``default_kind``
                失敗類型；``None`` 用類別的 ``default_kind``
        """
        super().__init__(message)
        self.kind: FailureKind | None = kind if kind is not None else self.default_kind
        if self.kind is not None and self.service:
            # 實例屬性蓋過類別的後備代碼；類別層級讀 error_code 仍是後備代碼
            # The instance attribute shadows the class's fallback code.
            self.error_code = f"{self.service}_{self.kind.upper()}"

    @property
    def retryable(self) -> bool | None:
        """Whether sending the same request again later can succeed; ``None`` when unknown.

        同樣的請求稍後再送有沒有機會成功；不知道時為 ``None``。
        """
        return self.kind.retryable if self.kind is not None else self.content_retryable

    @classmethod
    def of(cls, kind: FailureKind, message: str) -> Self:
        """Create the error for a failure kind, as the subclass that stands for that kind.

        依失敗類型建立錯誤，用代表那個類型的子類別。

        Args:
            kind: the failure kind
                失敗類型
            message: the human-readable error message
                人類可讀的錯誤訊息

        Returns:
            an instance of the subclass of ``cls`` whose ``kinds`` holds ``kind`` (searched depth-first), or of
            ``cls`` itself when none does
            ``kinds`` 含 ``kind`` 的那個 ``cls`` 子類別的實例（深度優先尋找）；沒有的話就是 ``cls`` 自己的
        """
        return _class_for(cls, kind)(message, kind=kind)


_E = TypeVar("_E", bound=OutboundError)


def _class_for(cls: type[_E], kind: FailureKind) -> type[_E]:
    """Return the subclass of ``cls`` that stands for ``kind``, or ``cls`` itself.

    回傳 ``cls`` 底下代表 ``kind`` 的子類別；沒有就是 ``cls`` 自己。
    """
    for subclass in cls.__subclasses__():
        found = _class_for(subclass, kind)
        if kind in found.kinds:
            return found
    return cls
