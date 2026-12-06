"""Text structured-output client for OpenAI's own API (Chat Completions).

OpenAI 官方 API（Chat Completions）的文字結構化輸出客戶端。

This is the type for OpenAI itself (``LLM_ENDPOINTS__<ID>__TYPE=openai-native``). The ``openai`` type
(:class:`~app.providers.client.LLMClient`) is for anything that merely speaks OpenAI's format (relays, Google's
compatible endpoint) and carries safeguards those need. Against OpenAI itself those safeguards are noise, and
two things the official API offers are missing there. So this client differs from ``LLMClient`` in four ways:

- no ``BASE_URL``: the SDK's default address is used
- ``safety_settings`` is never sent (it is a Gemini field relays pass on)
- an effort is sent as ``reasoning_effort``
- the schema is sent as a **strict** ``json_schema`` response format, so the API guarantees the answer's shape.
  The schema is not copied into the system prompt and ``tool_calls`` is not read as a fallback. Strict mode takes
  only a subset of JSON Schema; the conversion and its one side effect (optional fields come back as ``null``)
  are handled in :mod:`app.providers.openai_strict`. A schema that cannot be made strict (an object with
  arbitrary keys, a multi-member ``allOf``) is sent as a non-strict ``json_schema`` instead, with a warning in
  the log: the model then follows it on a best-effort basis

No sampling parameter is sent: reasoning models reject a ``temperature`` other than the default.

The SDK, the failure classifier and the transport-level policy are the ones ``LLMClient`` uses: 3 attempts,
waiting 1 then 2 seconds, 120 seconds per attempt and 300 seconds for one whole generation. Content problems
(empty content, text that is not a JSON object) are asked again, 3 attempts with 2 seconds between them. A
refusal (``message.refusal``, or ``finish_reason == "content_filter"``) and an answer cut off by the output limit
(``finish_reason == "length"``) are raised at once.

Chat Completions is used, not the Responses API: everything above is shared with the compatible client.

這是給 OpenAI 自己的類型（``LLM_ENDPOINTS__<ID>__TYPE=openai-native``）。``openai`` 類
（:class:`~app.providers.client.LLMClient`）是給「只是講 OpenAI 格式」的對象用的（中轉站、Google 的相容端點），帶著
它們需要的保險。對 OpenAI 自己來說那些保險是多餘的，而官方 API 有的兩樣東西那邊沒有。所以這個客戶端和
``LLMClient`` 有四點不同：

- 不需要 ``BASE_URL``：用 SDK 預設的位址
- 永遠不送 ``safety_settings``（那是 Gemini 的欄位，由中轉站轉交）
- effort 以 ``reasoning_effort`` 送出
- schema 以 **strict** 的 ``json_schema`` 回應格式送出，由 API 保證回答的形狀。不把 schema 抄進系統提示，也不讀
  ``tool_calls`` 當後備。strict 模式只收 JSON Schema 的一部分；轉換與它唯一的副作用（選填欄位會以 ``null`` 回來）
  在 ``app.providers.openai_strict`` 處理。轉不成 strict 的 schema（接受任意鍵的物件、多個成員的 ``allOf``）改以
  非 strict 的 ``json_schema`` 送出，並在 log 留一則警告：這時模型只是盡量照著做

不送取樣參數：推理模型不接受預設值以外的 ``temperature``。

SDK、失敗分類器與網路層的政策都和 ``LLMClient`` 相同：共 3 次嘗試、等 1 秒再等 2 秒、單次 120 秒、一整次生成總共
300 秒。內容問題（空內容、文字不是 JSON 物件）會再問：共 3 次、間隔 2 秒。拒答（``message.refusal``，或
``finish_reason == "content_filter"``）與被輸出上限截斷的回答（``finish_reason == "length"``）立刻拋出。

用的是 Chat Completions，不是 Responses API：上面這些都能和相容類的客戶端共用。

Dependencies:
    - openai: the official SDK

依賴：
    - openai：官方 SDK
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, ClassVar

from openai import AsyncOpenAI
from openai.types.chat import ChatCompletion

from app.endpoints import EFFORT_VALUES, TYPE_OPENAI_NATIVE, Endpoint
from app.errors import (
    FailureKind,
    LLMRefusalError,
    LLMRetryExhaustedError,
    LLMServiceError,
)
from app.outbound import RetryPolicy, call
from app.providers.base import OMIT_EFFORT, BaseLLMClient, EffortArg
from app.providers.failures import (
    GENERATION_RETRY_ON,
    generation_started,
    llm_target,
    policy_for_rest_of,
    unexpected_error,
)
from app.providers.official_api import OPENAI_API_URL
from app.providers.openai_errors import classify_openai
from app.providers.openai_strict import NotStrictable, drop_added_nulls, to_strict_schema
from app.providers.result import LLMGenerateResult
from app.providers.schema_utils import resolve_json_schema, strip_markdown_fences
from app.providers.text_generation import TextReply, generate_text_with_retries

logger = logging.getLogger(__name__)

_LABEL = "OpenAI API"
_LOG_TEXT_LIMIT = 2000


class OpenAINativeLLMClient(BaseLLMClient):
    """Structured-output client that uses OpenAI's own Chat Completions API.

    使用 OpenAI 官方 Chat Completions API 的結構化輸出客戶端。

    Attributes:
        VALID_EFFORTS: the values ``reasoning_effort`` takes; which model takes which is checked by the API
            ``reasoning_effort`` 接受的值；哪個模型收哪幾個由 API 把關
        MAX_RETRIES: the number of content-level attempts (empty content, text that is not a JSON object)
            內容層的嘗試次數（空內容、文字不是 JSON 物件）
        RETRY_DELAY_SECONDS: the fixed wait between content-level attempts, in seconds
            內容層嘗試之間的固定等待秒數
        REQUEST_POLICY: how a request is retried at the transport level; its ``deadline`` covers one whole
            generation, the content-level retries included
            請求在網路層怎麼重試；``deadline`` 涵蓋一整次生成（含內容層的重試）
    """

    PROVIDER_NAME: ClassVar[str] = TYPE_OPENAI_NATIVE
    SUPPORTS_EFFORT: ClassVar[bool] = True
    SUPPORTS_TEXT: ClassVar[bool] = True
    ENDPOINT_TYPES: ClassVar[frozenset[str]] = frozenset({TYPE_OPENAI_NATIVE})
    VALID_EFFORTS: ClassVar[frozenset[str]] = EFFORT_VALUES[TYPE_OPENAI_NATIVE]

    MAX_RETRIES = 3
    RETRY_DELAY_SECONDS = 2
    # 逾時不重試（GENERATION_RETRY_ON）
    REQUEST_POLICY: ClassVar[RetryPolicy] = RetryPolicy(
        attempts=3, base_delay=1.0, attempt_timeout=120.0, deadline=300.0, retry_on=GENERATION_RETRY_ON
    )

    _TARGET: ClassVar = llm_target(_LABEL)

    def __init__(
        self,
        *,
        model: str,
        effort: EffortArg = None,
        endpoint: Endpoint,
    ) -> None:
        """Create the SDK client with the endpoint's key, and decide the effort.

        以端點的金鑰建立 SDK 客戶端，並決定 effort。

        Nothing is sent to the API here.

        這裡不會送任何東西給 API。

        Args:
            model: the model name
                模型名
            effort: the reasoning effort; ``None`` uses the endpoint's default (``LLM_ENDPOINTS__<ID>__EFFORT``;
                when that is not set either, none is sent and the model's own default applies),
                :data:`~app.providers.base.OMIT_EFFORT` sends none
                推理深度；``None`` 用端點的預設（``LLM_ENDPOINTS__<ID>__EFFORT``；那個也沒設時不傳，由模型自己的
                預設決定），``OMIT_EFFORT`` 表示不傳
            endpoint: the endpoint, source of the key and the default effort
                端點，金鑰與預設 effort 的來源

        Raises:
            LLMServiceError: with kind ``CONFIG`` if the endpoint type mismatches, the key is not set, the model
                name is empty, or the effort is not a value ``reasoning_effort`` takes
                若端點類型不符、金鑰未設定、模型名為空，或 effort 不是 ``reasoning_effort`` 接受的值，類型為
                ``CONFIG``
        """
        self._check_endpoint_type(endpoint)
        api_key = endpoint.api_key.get_secret_value() if endpoint.api_key else None
        if not api_key:
            raise LLMServiceError.of(
                FailureKind.CONFIG, f"{endpoint.api_key_setting} 未設定，無法初始化 OpenAI 客戶端。"
            )
        super().__init__(model=model, effort=effort, endpoint=endpoint)
        self._effort = self._resolve_effort(effort, endpoint)
        # max_retries=0：重試只在共用呼叫層做，否則會疊成 3 × 3 次。位址明確給：否則 SDK 會讀 OPENAI_BASE_URL
        # max_retries=0: only the shared call layer retries. The address is given explicitly: otherwise the SDK
        # reads OPENAI_BASE_URL (see app.providers.official_api).
        self._client = AsyncOpenAI(api_key=api_key, base_url=OPENAI_API_URL, max_retries=0)
        logger.info("OpenAINativeLLMClient 初始化完成，目標模型: %s", self.model_label)

    @classmethod
    def _resolve_effort(cls, effort: EffortArg, endpoint: Endpoint) -> str | None:
        """Decide the effort that is sent: the override, the endpoint's default, or none.

        決定要送的 effort：覆寫的值、端點的預設，或不傳。

        Raises:
            LLMServiceError: with kind ``CONFIG`` if the value is not in ``VALID_EFFORTS``
                若值不在 ``VALID_EFFORTS`` 內，類型為 ``CONFIG``
        """
        if effort is OMIT_EFFORT:
            return None
        if effort is None:
            return endpoint.default_effort
        value = str(effort).strip().lower()
        if value not in cls.VALID_EFFORTS:
            raise LLMServiceError.of(
                FailureKind.CONFIG,
                f"effort 覆寫值 '{effort}' 無效。可用值：{', '.join(sorted(cls.VALID_EFFORTS))}。",
            )
        return value

    async def generate_structured_data(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict[str, object],
        *,
        cache_system_prompt: bool = False,
    ) -> LLMGenerateResult:
        """Call Chat Completions and obtain JSON data that conforms to ``response_schema``.

        呼叫 Chat Completions 並取得符合 ``response_schema`` 的 JSON 資料。

        Args:
            system_prompt: the system prompt; left out of the request when empty
                系統提示；是空的時不放進請求
            user_prompt: the user input
                使用者輸入
            response_schema: the JSON Schema definition dict
                JSON Schema 定義字典
            cache_system_prompt: ignored; this provider has no explicit prompt caching
                不理會；這個模型商沒有明確的提示快取

        Returns:
            an ``LLMGenerateResult`` instance. Fields the schema calls optional that the model answered as
            ``null`` are left out of ``parsed_data`` (see :mod:`app.providers.openai_strict`).
            ``LLMGenerateResult`` 實例。schema 說是選填、而模型回答成 ``null`` 的欄位，不會出現在 ``parsed_data``
            裡（見 ``app.providers.openai_strict``）。

        Raises:
            LLMQuotaError: on a 429: the quota is used up (not retried), or the rate limit outlasts the retries
                429：額度用完（不重試），或限速撐過了重試
            LLMRefusalError: if the model refused or the content filter stopped it
                若模型拒答，或被內容過濾擋下
            LLMRetryExhaustedError: if the output was cut off by the output limit, or is still empty or not a
                JSON object after every attempt
                若輸出被輸出上限截斷，或每次嘗試之後仍是空的、不是 JSON 物件
            LLMServiceError: on other failures (transport failures that outlast the retries, timeouts, a wrong
                key or model, a request the API refuses)
                其他失敗（撐過重試的網路層失敗、逾時、金鑰或模型有誤、API 不接受的請求）
        """
        logger.info(
            "LLM 結構化生成請求 -> model: %s, user_prompt 長度: %d 字元",
            self.model_label,
            len(user_prompt),
        )
        resolved = resolve_json_schema(response_schema)
        request = self._request_arguments(system_prompt, user_prompt, resolved)
        strict = request["response_format"]["json_schema"]["strict"]

        started = generation_started()
        for attempt in range(1, self.MAX_RETRIES + 1):
            response = await self._request(request, started)
            choice = response.choices[0] if response.choices else None
            message = choice.message if choice else None
            finish_reason = (choice.finish_reason if choice else None) or "unknown"
            text = (message.content if message else None) or ""

            # 讀內容之前先看拒答與截斷：這兩種回答可能帶半截 JSON，一律不送解析
            # Refusals and cut-off answers are never parsed.
            refusal = getattr(message, "refusal", None) if message else None
            if refusal or finish_reason == "content_filter":
                logger.error(
                    "OpenAI 拒絕了這個請求 (id=%s, model=%s)。finish_reason=%s, refusal=%s",
                    response.id, response.model, finish_reason, str(refusal or "（無）")[:_LOG_TEXT_LIMIT],
                )
                raise LLMRefusalError(
                    "LLM API 在所有重試後仍回傳空內容"
                    f"（安全拒答 PROHIBITED_CONTENT，finish_reason={finish_reason}）。"
                )
            if finish_reason == "length":
                logger.error(
                    "OpenAI 的輸出被輸出上限截斷 (id=%s, model=%s)；原始文字(前 %d 字): %s",
                    response.id, response.model, _LOG_TEXT_LIMIT, text[:_LOG_TEXT_LIMIT] or "（無）",
                )
                raise LLMRetryExhaustedError(
                    "LLM 輸出非有效 JSON 格式: 被模型的輸出上限截斷（finish_reason=length）。"
                    "推理與回答共用這個上限，可以降低 effort。"
                )

            failure: str | None = None
            parsed_data: dict[str, object] | None = None
            if not text:
                failure = "empty"
            else:
                try:
                    decoded = json.loads(strip_markdown_fences(text))
                except json.JSONDecodeError as decode_error:
                    failure = f"非有效 JSON 格式: {decode_error}"
                else:
                    if isinstance(decoded, dict):
                        parsed_data = decoded
                    else:
                        failure = f"非有效 JSON 格式: 頂層為 {type(decoded).__name__} 而非 object"

            if parsed_data is not None:
                if strict:
                    # strict 模式把選填欄位改成「必填但可為 null」；把因此多出來的 null 拿掉
                    # Strict mode turned optional fields into nullable ones; drop the nulls that came from it.
                    drop_added_nulls(parsed_data, resolved)
                logger.info(
                    "LLM 結構化輸出成功 -> 第 %d 次嘗試, 回傳 %d 個欄位",
                    attempt,
                    len(parsed_data),
                )
                logger.debug("LLM 回傳原始文字 (前 500 字元): %s", text[:500])
                return LLMGenerateResult(
                    raw_content=text,
                    parsed_data=parsed_data,
                    model_name=self.model_label,
                    attempt_count=attempt,
                )

            is_last = attempt == self.MAX_RETRIES
            logger.log(
                logging.ERROR if is_last else logging.WARNING,
                "OpenAI 回傳不可用 (第 %d/%d 次, id=%s, model=%s)。finish_reason=%s, 失敗型態=%s；原始文字(前 %d 字): %s",
                attempt,
                self.MAX_RETRIES,
                response.id,
                response.model,
                finish_reason,
                failure,
                _LOG_TEXT_LIMIT,
                text[:_LOG_TEXT_LIMIT] or "（無）",
            )
            if is_last:
                if failure == "empty":
                    raise LLMRetryExhaustedError(
                        f"LLM API 在所有重試後仍回傳空內容（finish_reason={finish_reason}）。"
                    )
                raise LLMRetryExhaustedError(f"LLM 輸出{failure}（finish_reason={finish_reason}）")
            await asyncio.sleep(self.RETRY_DELAY_SECONDS)

        # 理論上不會執行到這裡，但為了型別安全加上保底
        raise LLMRetryExhaustedError("LLM 結構化輸出在所有重試後仍然失敗。")

    async def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float | None = None,
    ) -> LLMGenerateResult:
        """Call Chat Completions without a response format and obtain plain text.

        不帶回應格式呼叫 Chat Completions，取得一段純文字。

        Args:
            system_prompt: the system prompt; left out of the request when empty
                系統提示；是空的時不放進請求
            user_prompt: the user input
                使用者輸入
            temperature: the sampling temperature; ``None`` sends none. Reasoning models refuse a value other
                than their default (``LLM_REJECTED``).
                取樣的 temperature；``None`` 表示不送。推理模型不接受預設值以外的值（``LLM_REJECTED``）。

        Returns:
            the result: ``raw_content`` is the text, ``parsed_data`` is empty
            結果：``raw_content`` 是文字，``parsed_data`` 是空的

        Raises:
            LLMRefusalError: if the model refused or the content filter stopped it (raised at once)
                若模型拒答，或被內容過濾擋下（立刻拋出）
            LLMRetryExhaustedError: if the answer was cut off, or is still empty after every attempt
                若回答被截斷，或每次嘗試之後仍是空的
            LLMServiceError: on a failed request, as :meth:`generate_structured_data`
                請求失敗時，同 :meth:`generate_structured_data`
        """
        logger.info("LLM 純文字生成請求 -> model: %s, user_prompt 長度: %d 字元", self.model_label, len(user_prompt))
        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": user_prompt})
        arguments: dict[str, Any] = {"model": self._model_name, "messages": messages}
        if self._effort:
            arguments["reasoning_effort"] = self._effort
        if temperature is not None:
            arguments["temperature"] = temperature
        started = generation_started()

        async def ask() -> TextReply:
            response = await self._request(arguments, started)
            choice = response.choices[0] if response.choices else None
            message = choice.message if choice else None
            reason = (choice.finish_reason if choice else None) or "unknown"
            refusal = getattr(message, "refusal", None) if message else None
            return TextReply(
                (message.content if message else None) or "",
                reason,
                refused=bool(refusal) or reason == "content_filter",
                truncated=reason == "length",
            )

        return await generate_text_with_retries(
            ask,
            model_label=self.model_label,
            attempts=self.MAX_RETRIES,
            delay=self.RETRY_DELAY_SECONDS,
            refusal_is_final=True,
            truncation_hint="推理與回答共用這個上限，可以降低 effort。",
        )

    # ------------------------------------------------------------------
    # 內部 helper（Internal helpers）
    # ------------------------------------------------------------------

    def _request_arguments(
        self, system_prompt: str, user_prompt: str, resolved_schema: dict[str, Any]
    ) -> dict[str, Any]:
        """Build the arguments of the Chat Completions request.

        組出 Chat Completions 請求的參數。

        Args:
            system_prompt: the system prompt; left out when empty
                系統提示；是空的時不放
            user_prompt: the user input
                使用者輸入
            resolved_schema: the caller's schema with every ``$ref`` inlined
                呼叫端的 schema，``$ref`` 都已展開

        Returns:
            the keyword arguments for ``chat.completions.create``; the response format is strict whenever the
            schema can be made strict
            給 ``chat.completions.create`` 的關鍵字參數；只要 schema 轉得成 strict，回應格式就是 strict 的
        """
        try:
            schema, strict = to_strict_schema(resolved_schema), True
        except NotStrictable as reason:
            logger.warning(
                "這份 response_schema 轉不成 OpenAI 的 strict 模式（%s）；改以非 strict 的 json_schema 送出，"
                "模型只會盡量照著做。",
                reason,
            )
            schema, strict = resolved_schema, False
        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": user_prompt})
        arguments: dict[str, Any] = {
            "model": self._model_name,
            "messages": messages,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "structured_output", "schema": schema, "strict": strict},
            },
        }
        if self._effort:
            arguments["reasoning_effort"] = self._effort
        return arguments

    async def _request(self, request: dict[str, Any], started: float) -> ChatCompletion:
        """Send one request through the shared call layer; every failure leaves as an LLMServiceError.

        經共用呼叫層送出一次請求；任何失敗都以 LLMServiceError 族拋出。

        Args:
            request: the arguments from :meth:`_request_arguments`
                ``_request_arguments`` 組出的參數
            started: when this generation started; the deadline counts from there
                這次生成開始的時刻；總時限從那時起算

        Returns:
            the SDK response
            SDK 回應

        Raises:
            LLMQuotaError: on a 429, whether the quota is used up or the rate is limited
                429：額度用完或被限速
            LLMServiceError: with a failure kind when the request fails for good; without one for an unexpected
                exception (the message carries the type name, the log carries the traceback)
                請求最終失敗時帶著失敗類型；非預期例外則沒有類型（訊息帶型別名，log 帶 traceback）
        """
        try:
            return await call(
                lambda: self._client.chat.completions.create(**request),
                target=self._TARGET,
                action=f"chat.completions model={self._model_name}",
                classify=classify_openai,
                policy=policy_for_rest_of(self.REQUEST_POLICY, started, _LABEL),
            )
        except LLMServiceError:
            raise
        except Exception as error:  # noqa: BLE001 - 契約：任何失敗一律以 LLMServiceError 族拋出
            logger.exception("%s 呼叫發生非預期錯誤 (model=%s)", _LABEL, self._model_name)
            raise unexpected_error(_LABEL, error) from error
