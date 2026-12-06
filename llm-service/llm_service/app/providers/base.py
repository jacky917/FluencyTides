"""Abstract base for LLM clients.

LLM 客戶端抽象基底。

The shared contract and shared logic of every text LLM provider:

- two public generation methods: ``generate_structured_data`` (``@abstractmethod``, every client) and
  ``generate_text`` (only the clients whose ``SUPPORTS_TEXT`` is true)
- the endpoint and the model are always given by the caller; effort support is checked here
- the public ``model_label`` property is the label reported with every result
- transport-level retries are not here: HTTP-based providers go through the shared call layer
  (``app.outbound.call``)

所有文字 LLM provider 的共同契約與共用邏輯：

- 兩個公開生成方法：``generate_structured_data``（``@abstractmethod``，每個客戶端都有）與 ``generate_text``
  （只有 ``SUPPORTS_TEXT`` 為真的客戶端）
- 端點與模型一律由呼叫端指定；effort 是否受支援在這裡檢查
- ``model_label`` 公開屬性是每個結果都會回報的標籤
- 網路層的重試不在這裡：HTTP 類 provider 走共用呼叫層（``app.outbound.call``）

Unlike the FluencyTides backend this module came from, a client here is never built from the legacy single-set
settings (``LLM_PROVIDER`` / ``LLM_MODEL_NAME``): the request names the endpoint and the model, or the service's
default model does.

和這個模組的來源（FluencyTides 後端）不同，這裡的客戶端不會由舊式單組設定（``LLM_PROVIDER`` /
``LLM_MODEL_NAME``）建立：端點與模型由請求指定，或由服務的預設模型指定。

This module deliberately has zero third-party dependencies (it imports neither openai, jsonschema, nor
google-genai), so no provider's dependency becomes a startup prerequisite of another provider through the base.

本模組刻意零第三方依賴（不 import openai / jsonschema / google-genai），
確保任何 provider 的依賴都不會因為基底而變成其他 provider 的啟動前提。
"""

import abc
import enum
import logging
from typing import ClassVar, Final, TypeAlias

from app.errors import FailureKind, LLMServiceError
from app.endpoints import Endpoint
from app.labels import build_model_label
from app.providers.result import LLMGenerateResult

logger = logging.getLogger(__name__)


class EffortMode(enum.Enum):
    """Special values for the effort argument.

    effort 參數的特殊值。
    """

    OMIT = "omit"


# 明確「不使用 effort」（白名單中不帶 @effort 的模型）。與 None 不同：None 是「沿用
# 該端點在 .env 的預設」，OMIT_EFFORT 是「不傳」——CLI 類收到時命令列省略
# --effort，不支援 effort 的 provider 視同 None。刻意用 Enum 而非空字串：使用者從
# API 傳進來的任何字串（包括 ""）都不可能等於它，照舊走 effort 驗證並被拒絕。
# Explicit "no effort", distinct from None ("use the configured default").
# An Enum member, so no user-supplied string (not even "") can collide with it.
OMIT_EFFORT: Final = EffortMode.OMIT

# effort 參數的型別：明確值、OMIT_EFFORT（不傳），或 None（沿用預設）
EffortArg: TypeAlias = str | EffortMode | None


class BaseLLMClient(abc.ABC):
    """Abstract base for text LLM clients.

    文字 LLM 客戶端的抽象基底。

    Attributes:
        PROVIDER_NAME: the factory registry key, also the ``(provider)`` part of the label
            工廠註冊鍵，也是標籤的 ``(provider)`` 段
        SUPPORTS_EFFORT: whether an ``effort`` override is accepted; when ``False``, giving a value raises.
            ``app.traits.TRAITS`` holds a separate static declaration, which the factory checks against the
            class when it loads it.
            是否接受 ``effort`` 覆寫；False 時給值即拋錯。``app.traits.TRAITS`` 另有一份靜態宣告，工廠載入類別時
            核對必須一致。
        MODEL_LABEL_STRIP_PREFIX: the model-name prefix removed in labels
            標籤中要去掉的模型名前綴
        SUPPORTS_TEXT: whether :meth:`generate_text` is implemented; ``app.traits`` holds the same fact for
            listing endpoints without loading the class
            有沒有實作 :meth:`generate_text`；``app.traits`` 另存一份同樣的事實，列端點時不用載入類別
        ENDPOINT_TYPES: the endpoint types this class accepts (see ``endpoints.ALL_TYPES``); checked at
            construction
            本類可接受的端點類型（見 ``endpoints.ALL_TYPES``）；建構時檢查
        _model_name: the model name actually sent upstream
            實際送給後端的模型名
        _provider: the endpoint ID
            端點 ID
        _endpoint: the endpoint given at construction
            建立時指定的端點
        _effort: the effective effort; ``None`` for providers without that notion
            生效的 effort；無此概念的 provider 為 None
    """

    PROVIDER_NAME: ClassVar[str] = ""
    SUPPORTS_EFFORT: ClassVar[bool] = False
    MODEL_LABEL_STRIP_PREFIX: ClassVar[str] = ""
    SUPPORTS_TEXT: ClassVar[bool] = False
    # 本類可接受的端點類型（見 endpoints.ALL_TYPES）；建構時檢查，避免例如
    # Gemini 客戶端拿到中轉站端點、用錯金鑰打錯服務
    ENDPOINT_TYPES: ClassVar[frozenset[str]] = frozenset()

    def __init__(
        self,
        *,
        model: str,
        effort: EffortArg = None,
        endpoint: Endpoint,
    ) -> None:
        """Take the endpoint and the model, and validate effort support.

        收下端點與模型，並檢查 effort 是否受支援。

        Args:
            model: the model name; surrounding whitespace is ignored
                模型名；忽略前後空白
            effort: the thinking depth; giving a value to an unsupported provider raises;
                :data:`OMIT_EFFORT` means not sending one
                思考深度；不支援的 provider 給值即拋錯；``OMIT_EFFORT`` 表示不傳
            endpoint: the endpoint (source of the URL, the key, and the label prefix); its type must be in
                ``ENDPOINT_TYPES``
                端點（網址、金鑰、標籤前綴的來源），類型須在 ``ENDPOINT_TYPES`` 內

        Raises:
            LLMServiceError: if the endpoint type mismatches, effort is unsupported, or the model name is empty
                若端點類型不符、effort 不受支援、或模型名為空
        """
        self._check_endpoint_type(endpoint)
        self._endpoint = endpoint
        self._provider = endpoint.id
        self._reject_unsupported_effort(effort)

        self._model_name = (model or "").strip()
        if not self._model_name:
            raise LLMServiceError.of(FailureKind.CONFIG, "模型名為空：請求沒有指定模型。")

        # 支援 effort 的子類在自己的驗證後填入
        # Subclasses that support effort assign this after validation.
        self._effort: str | None = None

    # ------------------------------------------------------------------
    # 公開屬性（Public attributes）
    # ------------------------------------------------------------------

    @property
    def model_label(self) -> str:
        """The label written to Anki tags and dedup records.

        寫入 Anki tag 與去重紀錄的標籤。
        """
        return build_model_label(
            self._provider,
            self._model_name,
            self._effort,
            strip_prefix=self.MODEL_LABEL_STRIP_PREFIX,
        )

    @classmethod
    def default_effort(cls) -> str | None:
        """Return the provider's default effort when no override is given.

        回傳未帶覆寫時該 provider 的預設 effort。

        Returns:
            the default effort; ``None`` for providers without that notion
            預設 effort；無此概念回 None
        """
        return None

    @property
    def provider(self) -> str:
        """The endpoint ID, source of the label prefix (google / openai / empty string add no prefix).

        端點 ID，標籤前綴的來源（google / openai / 空字串不加前綴）。
        """
        return self._provider

    @property
    def endpoint(self) -> Endpoint:
        """The endpoint given at construction.

        建立時指定的端點。
        """
        return self._endpoint

    @property
    def model_name(self) -> str:
        """The model name actually sent upstream.

        實際送給後端的模型名。
        """
        return self._model_name

    @property
    def effort(self) -> str | None:
        """The effective effort; ``None`` for providers without that notion.

        生效的 effort；無此概念的 provider 為 None。
        """
        return self._effort

    # ------------------------------------------------------------------
    # 抽象契約（Abstract contract）
    # ------------------------------------------------------------------

    @abc.abstractmethod
    async def generate_structured_data(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict[str, object],
        *,
        cache_system_prompt: bool = False,
    ) -> LLMGenerateResult:
        """Call the LLM and obtain JSON data that strictly conforms to ``response_schema``.

        呼叫 LLM 並取得嚴格符合 ``response_schema`` 的 JSON 資料。

        Args:
            system_prompt: the system prompt
                系統提示
            user_prompt: the user input
                使用者輸入
            response_schema: the JSON Schema definition dict
                JSON Schema 定義字典
            cache_system_prompt: ask the provider to cache the system prompt, for callers that send the same
                long system prompt many times; providers without explicit prompt caching ignore it
                請模型商快取系統提示，給多次送出同一段長系統提示的呼叫端用；沒有明確提示快取的模型商不理會

        Returns:
            an ``LLMGenerateResult`` instance
            ``LLMGenerateResult`` 實例

        Raises:
            LLMServiceError: on any failure; every failure is raised as this class or a subclass
                任何失敗一律以此類（或其子類）拋出
        """

    async def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float | None = None,
    ) -> LLMGenerateResult:
        """Call the LLM and obtain plain text.

        呼叫 LLM 並取得一段純文字。

        The base implementation refuses: a client supports this only when it sets ``SUPPORTS_TEXT`` and
        overrides the method.

        基底的實作是拒絕：客戶端要設 ``SUPPORTS_TEXT`` 並覆寫這個方法才算支援。

        Args:
            system_prompt: the system prompt; may be empty
                系統提示；可以是空的
            user_prompt: the user input
                使用者輸入
            temperature: the sampling temperature; ``None`` sends none and the provider's default applies
                取樣的 temperature；``None`` 表示不送，用模型商的預設

        Returns:
            the result: ``raw_content`` is the text, ``parsed_data`` is empty
            結果：``raw_content`` 是文字，``parsed_data`` 是空的

        Raises:
            LLMServiceError: with kind ``CONFIG`` if this endpoint type has no plain-text generation; otherwise
                on any failure, as :meth:`generate_structured_data`
                若這個端點類型沒有純文字生成，類型為 ``CONFIG``；其他失敗同 :meth:`generate_structured_data`
        """
        raise LLMServiceError.of(
            FailureKind.CONFIG,
            f"LLM 端點 '{self._endpoint.id}'（{self._endpoint.type}）還不支援純文字生成。",
        )

    # ------------------------------------------------------------------
    # 共用 helper（Shared helpers）
    # ------------------------------------------------------------------

    @classmethod
    def _check_endpoint_type(cls, endpoint: Endpoint) -> None:
        """Raise when the endpoint's type is not in ``ENDPOINT_TYPES``.

        端點類型不在 ``ENDPOINT_TYPES`` 內時拋錯（工廠之外直接建構時的防線）。

        This is the guard for direct construction outside the factory.

        這是工廠之外直接建構時的防線。

        Args:
            endpoint: the endpoint to check
                要檢查的端點

        Raises:
            LLMServiceError: if the type does not match
                若類型不符
        """
        if endpoint.type not in cls.ENDPOINT_TYPES:
            raise LLMServiceError.of(
                FailureKind.CONFIG,
                f"{cls.__name__} 不能使用 {endpoint.type} 類端點 '{endpoint.id}'"
                f"（可接受：{', '.join(sorted(cls.ENDPOINT_TYPES)) or '無'}）。"
            )

    @classmethod
    def _reject_unsupported_effort(cls, effort: EffortArg) -> None:
        """Raise when ``SUPPORTS_EFFORT`` is ``False`` but an effort is given.

        ``SUPPORTS_EFFORT`` 為 False 卻收到 effort 時拋錯。

        It is a classmethod so subclasses can call it **before** their other checks (the effort is refused before
        the key is even looked at); the base ``__init__`` calling it again is idempotent. The supported list
        (for the error message) comes from the types with ``supports_effort=True`` in ``app.traits.TRAITS``,
        without importing any provider module. ``None`` and ``OMIT_EFFORT`` are not overrides; an empty string is still
        an invalid override.

        做成 classmethod 是為了讓子類能在自己的其他檢查**之前**先呼叫（還沒看金鑰就先拒絕 effort），基底
        ``__init__`` 再呼叫一次是冪等的。支援清單（給錯誤訊息用）取自 ``app.traits.TRAITS`` 中 ``supports_effort=True`` 的類型，
        不 import 任何 provider 模組。None 與 ``OMIT_EFFORT`` 不算覆寫；空字串仍視為非法覆寫。

        Args:
            effort: the effort argument to check
                要檢查的 effort 參數

        Raises:
            LLMServiceError: if effort is not supported but a value is given
                若不支援 effort 卻收到值
        """
        # None 與 OMIT_EFFORT 都不算 effort 覆寫；空字串照舊視為非法覆寫
        if effort is None or effort is OMIT_EFFORT or cls.SUPPORTS_EFFORT:
            return
        # 延遲 import：factory 於模組層 import 本模組，反向必須惰性以免循環；
        # providers_supporting_effort 是純查表，不會載入 provider 模組。
        from app.factory import providers_supporting_effort

        supported = ", ".join(providers_supporting_effort()) or "（無）"
        raise LLMServiceError.of(
            FailureKind.CONFIG,
            f"effort 僅 {supported} 類端點支援（{cls.PROVIDER_NAME or cls.__name__} 不支援）。"
        )
