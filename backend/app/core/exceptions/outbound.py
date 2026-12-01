"""The base error of outbound requests.

對外請求的基礎錯誤。

An outbound request is any call the backend makes to another service (AnkiConnect, an LLM endpoint, the STT
server, and so on). Every such failure is described by a service and a kind; the error code is built from the
two (``ANKI_UNREACHABLE``, ``LLM_CONFIG``), so callers can react to the kind without knowing each service's
codes. See ``docs/wip/outbound_requests_unify_FEAT_2026-12-01.md`` §4.2 and §4.3.

對外請求是後端對其他服務的呼叫（AnkiConnect、LLM 端點、STT 伺服器等）。每一次失敗都用「服務＋類型」描述，錯誤
代碼由兩者組成（``ANKI_UNREACHABLE``、``LLM_CONFIG``），呼叫端看類型就能反應，不必認識每個服務的代碼。見
``docs/wip/outbound_requests_unify_FEAT_2026-12-01.md`` §4.2、§4.3。
"""

from __future__ import annotations

from typing import ClassVar, Self, TypeVar

from .base import InfrastructureBaseError
from .failure_kind import FailureKind

__all__ = ["FailureKind", "OutboundError"]


class OutboundError(InfrastructureBaseError):
    """The base error of a failed outbound request: a service plus a failure kind.

    對外請求失敗的基礎錯誤：服務加上失敗類型。

    There are three sorts of subclass, and the class and the kind of an error always agree:

    - a **service root** (``LLMServiceError``, ``AnkiServiceError``) sets ``service`` and declares no ``kinds``. It
      carries any kind that none of its subclasses stands for, or no kind at all (an unclassified failure). A
      subclass that declares no ``kinds`` either (``AnkiConnectError``) is a service root too.
    - a **kind class** (``LLMQuotaError``, ``AnkiActionError``) declares the ``kinds`` it stands for and a
      ``default_kind`` among them. It carries only those kinds.
    - a **content class** (``LLMRefusalError``) sets ``content_retryable`` and never carries a kind: the request
      worked, the content is the problem.

    Build an error with :meth:`of` when the kind is known, and with :meth:`rewrap` to add context to another
    outbound error. Building one directly with a kind that belongs to a different class raises ``ValueError``; the
    declarations themselves are checked when the class is defined.

    子類別分三種，而一個錯誤的類別和類型一定對得上：

    - **服務根類別**（``LLMServiceError``、``AnkiServiceError``）設定 ``service``，不宣告 ``kinds``。它帶的類型是
      它的子類別都不代表的那些，或沒有類型（沒有分類的失敗）。同樣不宣告 ``kinds`` 的子類別
      （``AnkiConnectError``）也是服務根類別。
    - **類型類別**（``LLMQuotaError``、``AnkiActionError``）宣告它代表的 ``kinds``，以及其中一個當
      ``default_kind``。它只帶這些類型。
    - **內容類別**（``LLMRefusalError``）設定 ``content_retryable``，永遠不帶類型：請求成功了，出問題的是內容。

    知道類型時用 :meth:`of` 建立錯誤；替另一個對外請求的錯誤補脈絡時用 :meth:`rewrap`。直接建立時給了屬於別的
    類別的類型會拋 ``ValueError``；宣告本身在定義類別時檢查。

    Attributes:
        service: the code prefix of the service (``"ANKI"``, ``"LLM"``); empty for an error that keeps its own
            code whatever the kind
            服務的代碼前綴（``"ANKI"``、``"LLM"``）；空字串表示不論類型都用自己的代碼
        kinds: the kinds this class stands for; :meth:`of` returns the class that declares a kind itself
            這個類別代表的類型；:meth:`of` 回傳自己宣告了那個類型的類別
        default_kind: the kind used when none is given
            沒有給類型時用的類型
        content_retryable: for a content class, whether trying again can help
            內容類別：再試一次有沒有用
        error_code: ``{service}_{KIND}`` when both are set, otherwise the class's own code
            兩者都有時是 ``{service}_{KIND}``，否則是類別自己的代碼
    """

    service: ClassVar[str] = ""
    kinds: ClassVar[frozenset[FailureKind]] = frozenset()
    default_kind: ClassVar[FailureKind | None] = None
    content_retryable: ClassVar[bool | None] = None

    def __init_subclass__(cls, **kwargs: object) -> None:
        """Check the subclass's declarations when it is defined.

        定義子類別時檢查它的宣告。

        Raises:
            TypeError: if ``default_kind`` is not among ``kinds``, a content class declares a kind, or a sibling
                class already stands for one of the kinds
                若 ``default_kind`` 不在 ``kinds`` 裡、內容類別宣告了類型，或同一個父類別底下已經有類別代表
                其中一個類型
        """
        super().__init_subclass__(**kwargs)
        name = cls.__name__
        if cls.content_retryable is not None and (cls.kinds or cls.default_kind is not None):
            raise TypeError(f"{name}：內容類別（content_retryable）不能宣告 kinds 或 default_kind")
        if cls.default_kind is not None and cls.kinds and cls.default_kind not in cls.kinds:
            raise TypeError(f"{name}：default_kind 要在 kinds 裡")
        own = _own_kinds(cls)
        for parent in cls.__bases__:
            for sibling in parent.__subclasses__():
                shared = own & _own_kinds(sibling) if sibling is not cls else frozenset()
                if shared:
                    raise TypeError(f"{name} 與 {sibling.__name__} 都宣告了 {sorted(shared)}")

    def __init__(self, message: str, *, kind: FailureKind | None = None) -> None:
        """Create the error with a message and, when known, its failure kind.

        以訊息建立錯誤；知道失敗類型時一併給。

        Args:
            message: the human-readable error message
                人類可讀的錯誤訊息
            kind: the failure kind; ``None`` uses the class's ``default_kind``
                失敗類型；``None`` 用類別的 ``default_kind``

        Raises:
            ValueError: if this class cannot carry the kind (see the class docstring); use :meth:`of`
                若這個類別不能帶這個類型（見類別說明）；請改用 :meth:`of`
        """
        super().__init__(message)
        resolved = kind if kind is not None else self.default_kind
        cls = type(self)
        if resolved is not None:
            if cls.content_retryable is not None:
                raise ValueError(f"{cls.__name__} 是內容問題，不帶失敗類型（給了 {resolved.value}）")
            if cls.kinds and resolved not in cls.kinds:
                raise ValueError(f"{cls.__name__} 不代表 {resolved.value}；請用 .of() 建立")
            if not cls.kinds and _class_for(cls, resolved) is not cls:
                raise ValueError(
                    f"{resolved.value} 由 {_class_for(cls, resolved).__name__} 代表；請用 {cls.__name__}.of() 建立"
                )
        self._kind: FailureKind | None = resolved
        if resolved is not None and self.service:
            # 實例屬性蓋過類別的後備代碼；類別層級讀 error_code 仍是後備代碼
            # The instance attribute shadows the class's fallback code.
            self.error_code = f"{self.service}_{resolved.upper()}"

    @property
    def kind(self) -> FailureKind | None:
        """This error's failure kind; ``None`` when the failure is not classified or is a content problem.

        這個錯誤的失敗類型；沒有分類或是內容問題時為 ``None``。
        """
        return self._kind

    @property
    def retryable(self) -> bool | None:
        """Whether sending the same request again later can succeed; ``None`` when unknown.

        同樣的請求稍後再送有沒有機會成功；不知道時為 ``None``。
        """
        return self._kind.retryable if self._kind is not None else self.content_retryable

    @classmethod
    def of(cls, kind: FailureKind, message: str) -> Self:
        """Create the error for a failure kind, as the class that stands for that kind.

        依失敗類型建立錯誤，用代表那個類型的類別。

        Args:
            kind: the failure kind
                失敗類型
            message: the human-readable error message
                人類可讀的錯誤訊息

        Returns:
            an instance of the subclass of ``cls`` that itself declares ``kind`` (searched depth-first), or of
            ``cls`` when none does
            自己宣告了 ``kind`` 的那個 ``cls`` 子類別的實例（深度優先尋找）；沒有的話就是 ``cls`` 的

        Raises:
            ValueError: if ``cls`` is a kind class or a content class that cannot carry ``kind``
                若 ``cls`` 是不能帶 ``kind`` 的類型類別或內容類別
        """
        return _class_for(cls, kind)(message, kind=kind)

    @classmethod
    def rewrap(cls, original: OutboundError, message: str) -> Self:
        """Create an error that adds context to another outbound error, keeping its failure kind.

        建立一個替另一個對外請求錯誤補脈絡的錯誤，沿用它的失敗類型。

        Args:
            original: the error being given context
                要補脈絡的那個錯誤
            message: the new message (usually a prefix plus the original's text)
                新的訊息（通常是前綴加上原本的文字）

        Returns:
            ``cls.of(original.kind, message)``, or a plain ``cls(message)`` when the original has no kind
            ``cls.of(original.kind, message)``；原本的錯誤沒有類型時是一般的 ``cls(message)``
        """
        return cls.of(original.kind, message) if original.kind is not None else cls(message)


_E = TypeVar("_E", bound=OutboundError)


def _own_kinds(cls: type) -> frozenset[FailureKind]:
    """Return the kinds a class declares itself (not the ones it inherits).

    回傳一個類別自己宣告的類型（不含繼承來的）。
    """
    return cls.__dict__.get("kinds", frozenset())


def _class_for(cls: type[_E], kind: FailureKind) -> type[_E]:
    """Return the subclass of ``cls`` that itself declares ``kind``, or ``cls``.

    回傳 ``cls`` 底下自己宣告了 ``kind`` 的子類別；沒有就是 ``cls``。

    Only a class's own declaration counts: a subclass of a kind class that declares nothing does not take its
    parent's place.

    只看類別自己的宣告：類型類別底下沒有宣告任何東西的子類別，不會取代它的父類別。
    """
    for subclass in cls.__subclasses__():
        found = _class_for(subclass, kind)
        if kind in _own_kinds(found):
            return found
    return cls
