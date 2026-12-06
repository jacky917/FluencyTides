"""Abstract base for LLM clients.

LLM 客戶端抽象基底。

What every caller of a text LLM relies on:

- ``generate_structured_data`` is the only public generation method (``@abstractmethod``)
- the public properties ``model_label`` / ``provider`` / ``model_name`` / ``effort``
- every call of a subclass's ``generate_structured_data`` is recorded for the dashboard

每個文字 LLM 的呼叫端依賴的東西：

- ``generate_structured_data`` 為唯一公開生成方法（``@abstractmethod``）
- 公開屬性 ``model_label`` / ``provider`` / ``model_name`` / ``effort``
- 子類別 ``generate_structured_data`` 的每次呼叫都會被記下來，給儀表板用

The backend has one implementation, :class:`~app.infrastructure.llm.remote_client.RemoteLLMClient`, which sends
each generation to the LLM service. The provider clients themselves (SDKs, command-line tools, retries) live in
the service. The base stays abstract because tests and the service layer replace the client with their own
stand-ins, and ``isinstance`` checks need one common type.

後端只有一個實作：:class:`~app.infrastructure.llm.remote_client.RemoteLLMClient`，把每一次生成交給 LLM 服務。各家
模型商的客戶端本身（SDK、命令列工具、重試）都在服務那邊。基底維持抽象，是因為測試與服務層會用自己的替身換掉
客戶端，而 ``isinstance`` 的判斷需要一個共同的型別。
"""

import abc
import enum
import logging
from typing import ClassVar, Final, TypeAlias

from app.infrastructure.call_record import record_subclass_method, text_llm_calls
from app.infrastructure.llm.labels import build_model_label
from app.schemas.llm.base import LLMGenerateResult

logger = logging.getLogger(__name__)


class EffortMode(enum.Enum):
    """Special values for the effort argument.

    effort 參數的特殊值。
    """

    OMIT = "omit"


# 明確「不使用 effort」（白名單中不帶 @effort 的模型）。與 None 不同：None 是「交給
# LLM 服務用該端點的預設」，OMIT_EFFORT 是「不傳」。刻意用 Enum 而非空字串：使用者從
# API 傳進來的任何字串（包括 ""）都不可能等於它。
# Explicit "no effort", distinct from None ("let the service use the endpoint's default").
# An Enum member, so no user-supplied string (not even "") can collide with it.
OMIT_EFFORT: Final = EffortMode.OMIT

# effort 參數的型別：明確值、OMIT_EFFORT（不傳），或 None（交給服務用預設）
EffortArg: TypeAlias = str | EffortMode | None


class BaseLLMClient(abc.ABC):
    """Abstract base for text LLM clients.

    文字 LLM 客戶端的抽象基底。

    Attributes:
        PROVIDER_NAME: the name of the client class in logs
            這個客戶端類別在 log 裡的名字
        MODEL_LABEL_STRIP_PREFIX: the model-name prefix removed in labels
            標籤中要去掉的模型名前綴
        _model_name: the model name actually sent upstream
            實際送出的模型名
        _provider: the endpoint ID, source of the label prefix
            端點 ID，標籤前綴的來源
        _effort: the effective effort; ``None`` when no effort is used
            生效的 effort；不使用 effort 時為 None
    """

    PROVIDER_NAME: ClassVar[str] = ""
    MODEL_LABEL_STRIP_PREFIX: ClassVar[str] = ""

    _provider: str
    _model_name: str
    _effort: str | None

    def __init_subclass__(cls, **kwargs: object) -> None:
        """Record every call of the subclass's ``generate_structured_data`` for the dashboard.

        把子類別 ``generate_structured_data`` 的每次呼叫記下來，給儀表板看能不能用。

        See ``app.infrastructure.call_record``; return values and exceptions are unchanged.

        見 ``app.infrastructure.call_record``；回傳值與例外不變。

        Args:
            **kwargs: passed on to ``object.__init_subclass__``
                原樣交給 ``object.__init_subclass__``
        """
        super().__init_subclass__(**kwargs)
        record_subclass_method(cls, "generate_structured_data", text_llm_calls)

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

    @property
    def provider(self) -> str:
        """The endpoint ID, source of the label prefix (google / openai / empty string add no prefix).

        端點 ID，標籤前綴的來源（google / openai / 空字串不加前綴）。
        """
        return self._provider

    @property
    def model_name(self) -> str:
        """The model name actually sent upstream.

        實際送出的模型名。
        """
        return self._model_name

    @property
    def effort(self) -> str | None:
        """The effective effort; ``None`` when no effort is used.

        生效的 effort；不使用 effort 時為 None。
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
            cache_system_prompt: ask the model provider to cache ``system_prompt`` for a few minutes; only worth it
                when many calls share the same long system prompt, and providers without explicit caching ignore it
                請模型商把 ``system_prompt`` 快取幾分鐘；只有許多呼叫共用同一段長系統提示時才划算，沒有明確快取的
                模型商會不理會

        Returns:
            an ``LLMGenerateResult`` instance
            ``LLMGenerateResult`` 實例

        Raises:
            LLMServiceError: on any failure; every failure is raised as this class or a subclass
                任何失敗一律以此類（或其子類）拋出
        """
