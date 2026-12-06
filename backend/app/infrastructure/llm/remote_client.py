"""The LLM client that generates through the LLM service.

經由 LLM 服務生成的 LLM 客戶端。

``RemoteLLMClient`` keeps the contract every caller already uses
(``generate_structured_data(system_prompt, user_prompt, response_schema)`` returning an ``LLMGenerateResult``),
and does the work with one HTTP request to the LLM service instead of an SDK or a command-line tool in this
process. The keys, the retries against the model provider, the repair retries and the audit records all live in
the service.

``RemoteLLMClient`` 維持每個呼叫端已經在用的契約
（``generate_structured_data(system_prompt, user_prompt, response_schema)``，回傳 ``LLMGenerateResult``），
但實際的工作是對 LLM 服務發一個 HTTP 請求，而不是在這個行程裡用 SDK 或命令列工具。金鑰、對模型商的重試、修復
重試與審計紀錄都在服務那邊。

Two things differ from the in-process clients:

- A wrong setting (a missing key, a missing executable, an effort outside the allowlist) is no longer reported
  when the client is built: building it sends nothing. The service reports it on the first request, with the
  same error code and message.
- The model label is computed here before any request (callers show and record it up front), from what the
  service's endpoint list says about the endpoint. Every answer also carries the label the service used; when the
  two differ the service's wins and the difference is logged as an error.

和行程內的客戶端有兩點不同：

- 設定有誤（金鑰沒設、找不到執行檔、effort 不在白名單）不再是建客戶端的時候報：建客戶端不會送出任何東西。改由服務
  在第一個請求回報，錯誤代碼與訊息相同。
- 模型標籤在任何請求之前就在這裡算好（呼叫端會先顯示、先記錄），依據是服務的端點清單對這個端點的描述。每個回答也
  帶著服務實際用的標籤；兩者不一樣時以服務的為準，並把差異記成錯誤。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from typing import Any, ClassVar

from app.core.exceptions import FailureKind, LLMServiceError
from app.infrastructure.llm import catalog, service_api
from app.infrastructure.llm.base import OMIT_EFFORT, BaseLLMClient, EffortArg
from app.infrastructure.llm.catalog import CatalogEndpoint
from app.infrastructure.llm.labels import build_model_label, normalize_provider
from app.schemas.llm.base import LLMGenerateResult

logger = logging.getLogger(__name__)


class RemoteLLMClient(BaseLLMClient):
    """A text LLM client that sends each generation to the LLM service.

    把每一次生成交給 LLM 服務的文字 LLM 客戶端。

    Instances hold no connection and no key; building one sends nothing. They are safe to build per request and
    to use from several tasks at once.

    實例不持有連線，也不持有金鑰；建立時不會送出任何東西。可以每個請求建一個，也可以同時給多個 task 使用。

    Attributes:
        PROVIDER_NAME: the name of this client class in logs
            這個客戶端類別在 log 裡的名字
        config_failure_note: what to log and attach (``add_note``) to a failure of kind ``CONFIG``: where the
            setting in use came from, so the reader knows which setting to fix; ``None`` attaches nothing
            發生 ``CONFIG`` 類的失敗時要記進 log、並以 ``add_note`` 附在例外上的說明：這組設定是哪裡來的，讀的人
            才知道要改哪一個設定；``None`` 表示不附
    """

    PROVIDER_NAME: ClassVar[str] = "llm-service"

    config_failure_note: str | None = None

    def __init__(
        self,
        *,
        endpoint_id: str,
        model: str,
        effort: EffortArg = None,
        metadata: Mapping[str, str] | None = None,
    ) -> None:
        """Remember which endpoint, model and effort to ask the service for.

        記下要向服務要求的端點、模型與 effort。

        Args:
            endpoint_id: the endpoint ID as the service knows it; case and surrounding whitespace are ignored
                服務認得的端點 ID；忽略大小寫與前後空白
            model: the model name; surrounding whitespace is ignored
                模型名；忽略前後空白
            effort: the thinking depth: a value, ``None`` to let the service use the endpoint's default, or
                :data:`OMIT_EFFORT` to explicitly send none
                思考深度：一個值；``None`` 讓服務用端點的預設；``OMIT_EFFORT`` 明確不傳
            metadata: labels sent with every request for the service's logs and audit records (for example the
                route key); they do not affect generation
                每個請求都帶上的標記，給服務的 log 與審計紀錄用（例如用途鍵）；不影響生成

        Raises:
            LLMServiceError: with kind ``CONFIG`` if the endpoint ID or the model name is empty
                若端點 ID 或模型名是空的，類型為 ``CONFIG``
        """
        self._provider = normalize_provider(endpoint_id)
        self._model_name = (model or "").strip()
        if not self._provider:
            raise LLMServiceError.of(FailureKind.CONFIG, "端點 ID 為空：沒有指定要用 LLM 服務的哪一個端點。")
        if not self._model_name:
            raise LLMServiceError.of(FailureKind.CONFIG, "模型名為空：LLM_MODEL_NAME 未設定且未提供覆寫。")
        self._omit_effort = effort is OMIT_EFFORT
        given = effort.strip().lower() if isinstance(effort, str) else ""
        self._requested_effort: str | None = given or None
        self._metadata: dict[str, str] = dict(metadata or {})

    # ------------------------------------------------------------------
    # 公開屬性（Public attributes）
    # ------------------------------------------------------------------

    @property
    def catalog_endpoint(self) -> CatalogEndpoint | None:
        """What the service's endpoint list says about this client's endpoint.

        服務的端點清單對這個客戶端的端點的描述。

        ``None`` when the endpoint is not listed or the list could not be fetched; the client still works, and
        the service decides whether the request is valid.

        端點沒有被列出、或抓不到清單時為 ``None``；客戶端照樣能用，請求合不合格由服務決定。
        """
        return catalog.find(self._provider)

    @property
    def effort(self) -> str | None:
        """The effort that takes effect, as far as the backend can tell before asking the service.

        生效的 effort（後端在詢問服務之前能判斷的範圍內）。

        It follows :meth:`CatalogEndpoint.effective_effort` of the service's endpoint list: ``None`` for an endpoint that
        takes no effort (even when one is given) or when effort is explicitly omitted; a given effort, normalised;
        with none given, the endpoint's default for a model whose allowlist entry has efforts. When the list is
        unavailable the given effort is returned as it is (``None`` if none was given).

        依服務端點清單的 ``CatalogEndpoint.effective_effort``：不收 effort 的端點（就算有給）或明確不傳時為 ``None``；有給
        effort 就是它（正規化後）；沒給時，白名單寫了 effort 的模型用端點的預設值。清單不可用時原樣回傳有給的 effort
        （沒給就是 ``None``）。
        """
        if self._omit_effort:
            return None
        entry = self.catalog_endpoint
        if entry is None:
            return self._requested_effort
        return entry.effective_effort(self._model_name, self._requested_effort)

    @property
    def _effort(self) -> str | None:  # type: ignore[override]
        """The base class reads ``_effort`` to build the label; here it is computed, not stored.

        基底類別以 ``_effort`` 組標籤；這裡是算出來的，不是存起來的。
        """
        return self.effort

    @property
    def model_label(self) -> str:
        """The label this client expects the service to report, computed before any request.

        這個客戶端預期服務會回報的標籤，在任何請求之前就算得出來。

        What is written to Anki tags and generation records after a request is the label the service reports
        (``LLMGenerateResult.model_name``); this one is for logs and for places that need a label before asking.

        請求之後寫進 Anki tag 與生成紀錄的，是服務回報的標籤（``LLMGenerateResult.model_name``）；這一個是給 log
        與「詢問之前就需要標籤」的地方用的。

        It follows the label rule the service publishes for the endpoint (its prefix, the model-name prefix to
        strip, the default effort). When the endpoint list is unavailable it falls back to the plain rule
        ``(endpoint)model@effort``, which is right for every endpoint that strips nothing and is given an
        explicit effort.

        依服務替這個端點公布的標籤規則（前綴、要從模型名去掉的前綴、預設 effort）。端點清單不可用時退回單純的
        ``(端點)模型@effort``，這對「不去前綴、而且明確給了 effort」的端點都是對的。
        """
        entry = self.catalog_endpoint
        if entry is None:
            return build_model_label(self._provider, self._model_name, self._requested_effort)
        return entry.label(self._model_name, self.effort)

    @property
    def metadata(self) -> dict[str, str]:
        """The labels sent with every request.

        每個請求都帶上的標記。
        """
        return dict(self._metadata)

    def with_metadata(self, **labels: str) -> RemoteLLMClient:
        """Add labels that are sent with every request, and return this client.

        加上每個請求都會帶的標記，並回傳這個客戶端。

        Args:
            **labels: the labels to add; a label given again replaces the earlier value
                要加的標記；同名的標記以後給的為準

        Returns:
            this client
            這個客戶端
        """
        self._metadata.update({key: str(value) for key, value in labels.items()})
        return self

    # ------------------------------------------------------------------
    # 生成（Generation）
    # ------------------------------------------------------------------

    def _payload(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict[str, object],
        *,
        cache_system_prompt: bool = False,
    ) -> dict[str, Any]:
        """Build the body of ``POST /v1/structured`` for one generation.

        組出一次生成的 ``POST /v1/structured`` body。
        """
        payload: dict[str, Any] = {
            "endpoint": self._provider,
            "model": self._model_name,
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
            "response_schema": response_schema,
            "request_id": str(uuid.uuid4()),
        }
        # effort 有三種狀態：明確的值、明確不傳、交給服務決定（兩個欄位都不帶）
        # Three states: an explicit value, explicitly none, or left to the service (neither field sent).
        if self._omit_effort:
            payload["omit_effort"] = True
        elif self._requested_effort is not None:
            payload["effort"] = self._requested_effort
        # 只在要快取時才帶這個欄位：還沒更新的 LLM 服務不認得它（extra="forbid"）
        # Sent only when caching is wanted: an LLM service not yet updated rejects the field (extra="forbid").
        if cache_system_prompt:
            payload["cache_system_prompt"] = True
        if self._metadata:
            payload["metadata"] = dict(self._metadata)
        return payload

    async def generate_structured_data(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict[str, object],
        *,
        cache_system_prompt: bool = False,
    ) -> LLMGenerateResult:
        """Ask the LLM service for JSON data that conforms to ``response_schema``.

        向 LLM 服務要一份符合 ``response_schema`` 的 JSON 資料。

        One request is sent and the connection stays open until the service answers; the service does every
        retry against the model provider itself. The request is sent again only when it never reached the
        service.

        只發一個請求，連線開著等到服務回答；對模型商的重試都由服務自己做。只有請求根本沒送到服務時才會重送。

        Args:
            system_prompt: the system prompt
                系統提示
            user_prompt: the user input
                使用者輸入
            response_schema: the JSON Schema definition dict
                JSON Schema 定義字典
            cache_system_prompt: ask the service to cache ``system_prompt`` at the model provider (Anthropic
                endpoints only; others ignore it)
                請服務在模型商那邊快取 ``system_prompt``（只有 Anthropic 端點會用，其他端點不理會）

        Returns:
            the result; ``model_name`` is the label of the model the service really used
            結果；``model_name`` 是服務實際用的模型的標籤

        Raises:
            LLMServiceError: on any failure. Failures the service reports keep their class, code and message
                (``LLMQuotaError``, ``LLMRefusalError``, ``LLMRetryExhaustedError``, …); failures of the link to
                the service carry a message that starts with "LLM 服務".
                任何失敗。服務回報的失敗維持原本的類別、代碼與訊息（``LLMQuotaError``、``LLMRefusalError``、
                ``LLMRetryExhaustedError``…）；和服務之間的連線失敗，訊息以「LLM 服務」開頭。
        """
        entry = self.catalog_endpoint
        expected_label = self.model_label
        payload = self._payload(system_prompt, user_prompt, response_schema, cache_system_prompt=cache_system_prompt)
        read_timeout = service_api.generation_timeout(entry.max_duration_seconds if entry is not None else None)
        logger.info(
            "LLM 結構化生成請求 → LLM 服務 model: %s，request_id: %s，user_prompt 長度: %d 字元",
            expected_label,
            payload["request_id"],
            len(user_prompt),
        )
        try:
            body = await service_api.generate_structured(payload, read_timeout=read_timeout)
        except LLMServiceError as error:
            # 服務說設定有誤（端點不存在、模型不在白名單、金鑰沒設）：補上這組設定是哪裡來的
            # The service says the setting is wrong: add where this setting came from.
            if error.kind is FailureKind.CONFIG and self.config_failure_note:
                logger.error(self.config_failure_note)
                error.add_note(self.config_failure_note)
            raise

        parsed = body.get("parsed_data")
        label = body.get("model_label")
        if not isinstance(parsed, dict) or not isinstance(label, str) or not label:
            raise LLMServiceError.of(
                FailureKind.UPSTREAM,
                f"{service_api.SERVICE_LABEL} 的回應不是契約的格式"
                "（結構化生成的回答缺少 parsed_data 或 model_label）。",
            )
        if label != expected_label:
            # 兩邊的標籤規則漂掉了（或端點清單還沒更新）：卡片上記的要是實際生成的那個模型
            # The two label rules drifted, or the endpoint list is stale: the card must name the real model.
            logger.error(
                "模型標籤不一致：後端算出 %s，LLM 服務回報 %s（request_id=%s）；以服務的為準。",
                expected_label,
                label,
                payload["request_id"],
            )
        attempts = body.get("attempt_count")
        return LLMGenerateResult(
            raw_content=str(body.get("raw_content") or ""),
            parsed_data=parsed,
            model_name=label,
            attempt_count=attempts if isinstance(attempts, int) and attempts >= 1 else 1,
        )
