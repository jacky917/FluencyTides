"""Text structured-output client over the Anthropic API (the ``anthropic`` SDK, Messages API).

Anthropic API（``anthropic`` SDK，Messages API）的文字結構化輸出客戶端。

This is the API-key way to reach Claude; the subscription way is the command-line client
(:mod:`app.providers.claude_code_client`). An endpoint of this type is defined in ``.env`` like the other
API types (``LLM_ENDPOINTS__<ID>__TYPE=anthropic``), so there can be several, each with its own key.

How a request is built:

- the system prompt goes in ``system``, the user prompt is the only message
- when the caller asks to cache the system prompt (``cache_system_prompt``), it is sent as one text block with
  ``cache_control`` (5-minute cache): the system prompt is the part the requests share
- the schema is sent as ``output_config.format`` (``type: json_schema``), the API's structured-output feature.
  It is first flattened with ``resolve_json_schema`` (the same schema every provider is given) and then passed
  through the SDK's ``transform_schema``, which adds ``additionalProperties: false`` to every object and moves
  the constraints the API does not accept (``minimum``, ``maxLength``, …) into the descriptions
- the effort, when there is one, goes in ``output_config.effort``
- ``thinking`` is not sent: the current models think adaptively by default, and the depth is the effort's job.
  No sampling parameter (``temperature`` …) is sent either: the current models reject them
- ``max_tokens`` is required by the API; it comes from the endpoint (``LLM_ENDPOINTS__<ID>__MAX_TOKENS``,
  16000 when not set)
- the request is streamed and the final message is read from the stream: the SDK refuses a non-streaming
  request whose ``max_tokens`` is large, and a streamed request has no such limit

How the answer is read:

- ``stop_reason`` is checked before the content. ``refusal`` (the safety classifiers declined; HTTP 200) raises
  :class:`~app.errors.LLMRefusalError` at once, without asking again: the same request gets the same decision.
  ``max_tokens`` (the output was cut off) raises at once too, because asking again with the same limit cuts it
  off again
- empty content or text that is not a JSON object is asked again, 3 attempts with 2 seconds between them, the
  same as the other API clients

Transport-level retries (5xx, 529, dropped connections, timeouts) are done by the shared call layer
(``app.outbound.call``) with the classifier in ``anthropic_errors``: 3 attempts, waiting 1 then 2 seconds, 120
seconds per attempt and 300 seconds for one whole generation. The SDK's own retries are turned off.

Server-side refusal fallbacks (the API can re-run a declined request on another model) are deliberately not
used: every result of this service names the model that produced it, and callers write that label onto what
they generate. A fallback would answer with a different model than the one the request named.

這是用 API 金鑰呼叫 Claude 的接法；用訂閱帳號的接法是命令列客戶端（``app.providers.claude_code_client``）。這個
類型的端點和其他 API 類一樣定義在 ``.env``（``LLM_ENDPOINTS__<ID>__TYPE=anthropic``），可以有好幾個，各用各的金鑰。

請求怎麼組：

- 系統提示放在 ``system``，使用者提示是唯一的一則訊息
- 呼叫端要求快取系統提示（``cache_system_prompt``）時，系統提示以一個帶 ``cache_control`` 的文字區塊送出（快取 5
  分鐘）：系統提示是各請求共用的部分
- schema 以 ``output_config.format``（``type: json_schema``）送出，這是 API 的結構化輸出功能。送出之前先用
  ``resolve_json_schema`` 展平（每個 provider 拿到的是同一份 schema），再經過 SDK 的 ``transform_schema``：它替
  每個物件補上 ``additionalProperties: false``，並把 API 不收的限制（``minimum``、``maxLength``…）移進說明文字
- 有 effort 時放在 ``output_config.effort``
- 不送 ``thinking``：現行的模型預設就是自適應思考，深度交給 effort。也不送取樣參數（``temperature``…）：現行的
  模型會拒絕
- ``max_tokens`` 是 API 的必填參數；值來自端點的設定（``LLM_ENDPOINTS__<ID>__MAX_TOKENS``，沒設時是 16000）
- 請求以串流送出，再從串流讀出完整的訊息：``max_tokens`` 很大時 SDK 不接受非串流的請求，串流沒有這個限制

回答怎麼讀：

- 讀內容之前先看 ``stop_reason``。``refusal``（安全分類器拒絕；HTTP 200）立刻拋
  :class:`~app.errors.LLMRefusalError`，不再問一次：同一個請求會得到同樣的判定。``max_tokens``（輸出被截斷）也
  立刻拋出，因為用同樣的上限再問一次還是會被截斷
- 空內容，或文字不是 JSON 物件時再問一次：共 3 次、間隔 2 秒，和其他 API 類的客戶端相同

網路層的重試（5xx、529、連線中斷、逾時）由共用呼叫層（``app.outbound.call``）負責，分類器在
``anthropic_errors``：共 3 次嘗試、等 1 秒再等 2 秒、單次 120 秒、一整次生成總共 300 秒。SDK 自己的重試關掉。

刻意不用伺服器端的拒答後備（API 可以把被拒絕的請求改交給另一個模型）：這個服務的每個結果都會說明是哪個模型產生
的，呼叫端會把那個標籤寫到它生成的東西上。用了後備，回答的就不是請求指定的那個模型。

Dependencies:
    - anthropic: the official SDK (this module is loaded only when the factory selects it)

依賴：
    - anthropic：官方 SDK（本模組只在被工廠選中時才載入）
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, ClassVar

import anthropic

from app.endpoints import DEFAULT_MAX_TOKENS, EFFORT_VALUES, TYPE_ANTHROPIC, Endpoint
from app.errors import (
    FailureKind,
    LLMRefusalError,
    LLMRetryExhaustedError,
    LLMServiceError,
)
from app.outbound import RetryPolicy, call
from app.providers.anthropic_errors import classify_anthropic
from app.providers.base import OMIT_EFFORT, BaseLLMClient, EffortArg
from app.providers.official_api import ANTHROPIC_API_URL
from app.providers.failures import (
    GENERATION_RETRY_ON,
    generation_started,
    llm_target,
    policy_for_rest_of,
    unexpected_error,
)
from app.providers.result import LLMGenerateResult
from app.providers.schema_utils import resolve_json_schema, strip_markdown_fences
from app.providers.text_generation import TextReply, generate_text_with_retries

logger = logging.getLogger(__name__)

# 不可用回應寫進 log 的原始文字上限
# How much of an unusable reply's text goes into the log.
_LOG_TEXT_LIMIT = 2000

_LABEL = "Anthropic API"


class AnthropicLLMClient(BaseLLMClient):
    """Structured-output client that uses the Anthropic Messages API.

    使用 Anthropic Messages API 的結構化輸出客戶端。

    Attributes:
        VALID_EFFORTS: the effort values the API takes (``output_config.effort``)
            API 接受的 effort 值（``output_config.effort``）
        MAX_RETRIES: the number of content-level attempts (empty content, text that is not a JSON object)
            內容層的嘗試次數（空內容、文字不是 JSON 物件）
        RETRY_DELAY_SECONDS: the fixed wait between content-level attempts, in seconds
            內容層嘗試之間的固定等待秒數
        TRANSIENT_MAX_RETRIES: the number of transport-level attempts inside each content-level attempt
            每次內容層嘗試內部的網路層嘗試次數
        TRANSIENT_BASE_DELAY_SECONDS: the first transport-level backoff in seconds, doubled each time
            網路層首次退避秒數，之後每次加倍
        REQUEST_TIMEOUT_SECONDS: the limit of a single request, the whole stream included
            單次請求的上限，含讀完整個串流
        REQUEST_DEADLINE_SECONDS: the limit of one whole generation: every request, the content-level retries
            included, and the waits between them
            一整次生成的上限：所有請求（含內容層重試的）加上中間的等待
    """

    PROVIDER_NAME: ClassVar[str] = TYPE_ANTHROPIC
    SUPPORTS_EFFORT: ClassVar[bool] = True
    SUPPORTS_TEXT: ClassVar[bool] = True
    ENDPOINT_TYPES: ClassVar[frozenset[str]] = frozenset({TYPE_ANTHROPIC})
    VALID_EFFORTS: ClassVar[frozenset[str]] = EFFORT_VALUES[TYPE_ANTHROPIC]

    MAX_RETRIES = 3
    RETRY_DELAY_SECONDS = 2

    TRANSIENT_MAX_RETRIES = 3
    TRANSIENT_BASE_DELAY_SECONDS = 1.0
    REQUEST_TIMEOUT_SECONDS = 120.0
    REQUEST_DEADLINE_SECONDS = 300.0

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
            model: the model name, for example ``claude-opus-5-5``
                模型名，例如 ``claude-opus-5-5``
            effort: the thinking depth; ``None`` uses the endpoint's default (``LLM_ENDPOINTS__<ID>__EFFORT``;
                when that is not set either, none is sent and the model's own default applies),
                :data:`~app.providers.base.OMIT_EFFORT` sends none
                思考深度；``None`` 用端點的預設（``LLM_ENDPOINTS__<ID>__EFFORT``；那個也沒設時不傳，由模型自己的
                預設決定），``OMIT_EFFORT`` 表示不傳
            endpoint: the endpoint, source of the key, the default effort and ``max_tokens``
                端點，金鑰、預設 effort 與 ``max_tokens`` 的來源

        Raises:
            LLMServiceError: with kind ``CONFIG`` if the endpoint type mismatches, the key is not set, the model
                name is empty, the effort is not a value the API takes, or creating the SDK client fails
                若端點類型不符、金鑰未設定、模型名為空、effort 不是 API 接受的值，或 SDK 客戶端建立失敗，類型為
                ``CONFIG``
        """
        self._check_endpoint_type(endpoint)
        api_key = endpoint.api_key.get_secret_value() if endpoint.api_key else None
        if not api_key:
            raise LLMServiceError.of(
                FailureKind.CONFIG, f"{endpoint.api_key_setting} 未設定，無法初始化 Anthropic 客戶端。"
            )
        super().__init__(model=model, effort=effort, endpoint=endpoint)
        self._effort = self._resolve_effort(effort, endpoint)
        self._max_tokens = endpoint.max_tokens or DEFAULT_MAX_TOKENS

        try:
            # max_retries=0：重試只在共用呼叫層做，否則會疊成 3 × 3 次。位址明確給：否則 SDK 會讀 ANTHROPIC_BASE_URL
            # max_retries=0: the shared call layer is the only place that retries. The address is given explicitly:
            # otherwise the SDK reads ANTHROPIC_BASE_URL (see app.providers.official_api).
            self._client = anthropic.AsyncAnthropic(api_key=api_key, base_url=ANTHROPIC_API_URL, max_retries=0)
        except Exception as error:  # noqa: BLE001 - 契約：建構失敗一律以 LLMServiceError 拋出
            logger.exception("Anthropic SDK 客戶端建立失敗")
            raise LLMServiceError.of(
                FailureKind.CONFIG, f"無法初始化 Anthropic 客戶端: {type(error).__name__}: {error!r}"
            ) from error
        logger.info("AnthropicLLMClient 初始化完成，目標模型: %s", self.model_label)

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
        """Call the Messages API and obtain JSON data that conforms to ``response_schema``.

        呼叫 Messages API 並取得符合 ``response_schema`` 的 JSON 資料。

        Args:
            system_prompt: the system prompt, sent as ``system``
                系統提示，以 ``system`` 送出
            user_prompt: the user input, sent as the only message
                使用者輸入，是唯一的一則訊息
            response_schema: the JSON Schema definition dict
                JSON Schema 定義字典
            cache_system_prompt: mark the system prompt with ``cache_control`` (5-minute cache), so later requests
                with the same system prompt, schema and effort read it from the cache
                在系統提示加上 ``cache_control``（快取 5 分鐘），之後系統提示、schema 與 effort 相同的請求從快取讀

        Returns:
            an ``LLMGenerateResult`` instance
            ``LLMGenerateResult`` 實例

        Raises:
            LLMQuotaError: on a rate limit that outlasts the retries, a monthly spend cap, or a billing problem
                限速撐過了重試、每月花費上限，或帳務問題
            LLMRefusalError: if the safety classifiers declined the request (``stop_reason == "refusal"``)
                若安全分類器拒絕了這個請求（``stop_reason == "refusal"``）
            LLMRetryExhaustedError: if the output was cut off by ``max_tokens``, or is still empty or not a JSON
                object after every attempt
                若輸出被 ``max_tokens`` 截斷，或每次嘗試之後仍是空的、不是 JSON 物件
            LLMServiceError: on other failures (a schema the API cannot take, transport failures that outlast the
                retries, timeouts, configuration errors)
                其他失敗（API 不收的 schema、撐過重試的網路層失敗、逾時、設定錯誤）
        """
        logger.info(
            "LLM 結構化生成請求 -> model: %s, user_prompt 長度: %d 字元",
            self.model_label,
            len(user_prompt),
        )
        request = self._request_arguments(
            system_prompt, user_prompt, response_schema, cache_system_prompt=cache_system_prompt
        )

        started = generation_started()
        for attempt in range(1, self.MAX_RETRIES + 1):
            message = await self._request(request, started)
            stop_reason = message.stop_reason or ""
            text = next((block.text for block in message.content if block.type == "text"), "")

            # 讀內容之前先看 stop_reason：被拒絕或被截斷的回答可能帶半截 JSON，一律不送解析
            # The stop reason is checked before the content: a declined or cut-off answer is never parsed.
            if stop_reason == "refusal":
                self._raise_refusal(message)
            if stop_reason == "max_tokens":
                self._raise_truncated(message, text)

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
                usage = message.usage
                logger.info(
                    "LLM 結構化輸出成功 -> 第 %d 次嘗試, 回傳 %d 個欄位；token：輸入 %s、快取讀 %s、快取寫 %s、輸出 %s",
                    attempt,
                    len(parsed_data),
                    getattr(usage, "input_tokens", None),
                    getattr(usage, "cache_read_input_tokens", None),
                    getattr(usage, "cache_creation_input_tokens", None),
                    getattr(usage, "output_tokens", None),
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
                "Anthropic 回傳不可用 (第 %d/%d 次, message_id=%s, model=%s)。stop_reason=%s, 失敗型態=%s；"
                "原始文字(前 %d 字): %s",
                attempt,
                self.MAX_RETRIES,
                message.id,
                message.model,
                stop_reason or "UNKNOWN",
                failure,
                _LOG_TEXT_LIMIT,
                text[:_LOG_TEXT_LIMIT] or "（無）",
            )
            if is_last:
                if failure == "empty":
                    raise LLMRetryExhaustedError(
                        f"LLM API 在所有重試後仍回傳空內容（stop_reason={stop_reason or 'UNKNOWN'}）。"
                    )
                raise LLMRetryExhaustedError(f"LLM 輸出{failure}（stop_reason={stop_reason or 'UNKNOWN'}）")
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
        """Call the Messages API without an output format and obtain plain text.

        不帶輸出格式呼叫 Messages API，取得一段純文字。

        Args:
            system_prompt: the system prompt; left out of the request when empty
                系統提示；是空的時不放進請求
            user_prompt: the user input
                使用者輸入
            temperature: the sampling temperature; ``None`` sends none. The current models refuse this
                parameter (``LLM_REJECTED``); it is passed on only because older models take it.
                取樣的 temperature；``None`` 表示不送。現行的模型不接受這個參數（``LLM_REJECTED``）；會照送只是
                因為較舊的模型收。

        Returns:
            the result: ``raw_content`` is the text, ``parsed_data`` is empty
            結果：``raw_content`` 是文字，``parsed_data`` 是空的

        Raises:
            LLMRefusalError: if the safety classifiers declined the request (raised at once)
                若安全分類器拒絕了這個請求（立刻拋出）
            LLMRetryExhaustedError: if the answer was cut off by ``max_tokens``, or is still empty after every
                attempt
                若回答被 ``max_tokens`` 截斷，或每次嘗試之後仍是空的
            LLMServiceError: on a failed request, as :meth:`generate_structured_data`
                請求失敗時，同 :meth:`generate_structured_data`
        """
        logger.info("LLM 純文字生成請求 -> model: %s, user_prompt 長度: %d 字元", self.model_label, len(user_prompt))
        arguments: dict[str, Any] = {
            "model": self._model_name,
            "max_tokens": self._max_tokens,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        if system_prompt:
            arguments["system"] = system_prompt
        if self._effort:
            arguments["output_config"] = {"effort": self._effort}
        if temperature is not None:
            arguments["temperature"] = temperature
        started = generation_started()

        async def ask() -> TextReply:
            message = await self._request(arguments, started)
            reason = message.stop_reason or ""
            text = next((block.text for block in message.content if block.type == "text"), "")
            return TextReply(text, reason, refused=reason == "refusal", truncated=reason == "max_tokens")

        setting = f"{self._endpoint.api_key_setting.removesuffix('__API_KEY')}__MAX_TOKENS"
        return await generate_text_with_retries(
            ask,
            model_label=self.model_label,
            attempts=self.MAX_RETRIES,
            delay=self.RETRY_DELAY_SECONDS,
            refusal_is_final=True,
            truncation_hint=f"思考與回答共用 max_tokens（{self._max_tokens}），可以調高 {setting} 或降低 effort。",
        )

    # ------------------------------------------------------------------
    # 內部 helper（Internal helpers）
    # ------------------------------------------------------------------

    def _request_arguments(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict[str, object],
        *,
        cache_system_prompt: bool = False,
    ) -> dict[str, Any]:
        """Build the arguments of the Messages API request.

        組出 Messages API 請求的參數。

        Args:
            system_prompt: the system prompt; left out of the request when empty
                系統提示；是空的時不放進請求
            user_prompt: the user input
                使用者輸入
            response_schema: the JSON Schema the answer must conform to
                回答必須符合的 JSON Schema
            cache_system_prompt: send the system prompt as a text block marked with ``cache_control``; ignored
                when the system prompt is empty
                以帶 ``cache_control`` 的文字區塊送出系統提示；系統提示是空的時不理會

        Returns:
            the keyword arguments for ``messages.stream``
            給 ``messages.stream`` 的關鍵字參數

        Raises:
            LLMServiceError: with kind ``REJECTED`` if the schema cannot be turned into one the API takes (for
                example a property with neither ``type`` nor ``anyOf``)
                若 schema 轉不成 API 收的形式（例如某個屬性既沒有 ``type`` 也沒有 ``anyOf``），類型為
                ``REJECTED``
        """
        try:
            schema = anthropic.transform_schema(resolve_json_schema(response_schema))
        except (ValueError, TypeError, AssertionError) as error:
            raise LLMServiceError.of(
                FailureKind.REJECTED, f"{_LABEL} 不接受這份 response_schema：{error}"
            ) from error
        output_config: dict[str, Any] = {"format": {"type": "json_schema", "schema": schema}}
        if self._effort:
            output_config["effort"] = self._effort
        arguments: dict[str, Any] = {
            "model": self._model_name,
            "max_tokens": self._max_tokens,
            "messages": [{"role": "user", "content": user_prompt}],
            "output_config": output_config,
        }
        if system_prompt and cache_system_prompt:
            # The breakpoint sits at the end of the system prompt, the part shared by the requests; the user
            # prompt that follows differs every time and is never cached.
            # 快取斷點放在系統提示結尾，也就是各請求共用的部分；後面的使用者提示每次都不同，不快取。
            arguments["system"] = [
                {"type": "text", "text": system_prompt, "cache_control": {"type": "ephemeral"}}
            ]
        elif system_prompt:
            arguments["system"] = system_prompt
        return arguments

    async def _send(self, request: dict[str, Any]) -> anthropic.types.Message:
        """Stream one request and return the complete message.

        以串流送出一個請求，回傳完整的訊息。
        """
        async with self._client.messages.stream(**request) as stream:
            return await stream.get_final_message()

    async def _request(self, request: dict[str, Any], started: float) -> anthropic.types.Message:
        """Send one request through the shared call layer; every failure leaves as an LLMServiceError.

        經共用呼叫層送出一次請求；任何失敗都以 LLMServiceError 族拋出。

        Args:
            request: the arguments from :meth:`_request_arguments`
                ``_request_arguments`` 組出的參數
            started: when this generation started (``generation_started()``); the deadline counts from it
                這次生成開始的時刻（``generation_started()``）；總時限從它起算

        Returns:
            the complete message
            完整的訊息

        Raises:
            LLMQuotaError: on a spend cap or a billing problem (not retried), or a rate limit that outlasts the
                retries
                花費上限或帳務問題（不重試），或撐過重試的限速
            LLMServiceError: with a failure kind when the request fails for good (retries exhausted, a timeout,
                a 4xx, or ``LLM_TIMEOUT`` without sending when the generation's deadline has already passed);
                without one for an unexpected exception
                請求最終失敗時帶著失敗類型（重試耗盡、逾時、4xx；這次生成的總時限已過時不送出、直接是
                ``LLM_TIMEOUT``）；非預期例外則沒有類型
        """
        # 每次呼叫才組政策：測試或執行期改了類別上的數字，下一次呼叫即生效
        # The policy is built per call, so a changed class attribute takes effect on the next call.
        policy = RetryPolicy(
            attempts=self.TRANSIENT_MAX_RETRIES,
            base_delay=self.TRANSIENT_BASE_DELAY_SECONDS,
            attempt_timeout=self.REQUEST_TIMEOUT_SECONDS,
            deadline=self.REQUEST_DEADLINE_SECONDS,
            retry_on=GENERATION_RETRY_ON,  # 逾時不重試 / a timeout is not retried
        )
        policy = policy_for_rest_of(policy, started, _LABEL)
        try:
            return await call(
                lambda: self._send(request),
                target=self._TARGET,
                action=f"messages.stream model={self._model_name}",
                classify=classify_anthropic,
                policy=policy,
            )
        except LLMServiceError:
            # 共用呼叫層已經分類、記 log、帶上失敗類型；原樣上拋
            # Already classified and logged by the shared call layer; re-raise as is.
            raise
        except Exception as error:  # noqa: BLE001 - 契約：任何失敗一律以 LLMServiceError 族拋出
            logger.exception("%s 呼叫發生非預期錯誤 (model=%s)", _LABEL, self._model_name)
            raise unexpected_error(_LABEL, error) from error

    @staticmethod
    def _raise_refusal(message: anthropic.types.Message) -> None:
        """Raise the refusal error, with the classifier's category and explanation in the log.

        拋出拒答的錯誤，並把分類器給的類別與說明記進 log。

        The message contains both marker strings of the generation scripts' grading table, so existing scripts
        record the sentence as skipped, the same as a refusal from the other providers.

        訊息含生成腳本分級表的兩個識別字串，既有的腳本會把這一句記成跳過，和其他 provider 的拒答相同。

        Raises:
            LLMRefusalError: always
                一律拋出
        """
        details = message.stop_details
        category = getattr(details, "category", None) or "未分類"
        logger.error(
            "Anthropic 拒絕了這個請求 (message_id=%s, model=%s)。category=%s, explanation=%s",
            message.id,
            message.model,
            category,
            getattr(details, "explanation", None) or "（無）",
        )
        raise LLMRefusalError(
            "LLM API 在所有重試後仍回傳空內容"
            f"（安全拒答 PROHIBITED_CONTENT，stop_reason=refusal，category={category}）。"
        )

    def _raise_truncated(self, message: anthropic.types.Message, text: str) -> None:
        """Raise the error for an answer cut off by ``max_tokens``.

        拋出「回答被 ``max_tokens`` 截斷」的錯誤。

        Raises:
            LLMRetryExhaustedError: always; the message names the setting to raise
                一律拋出；訊息指出要調高哪個設定
        """
        setting = f"{self._endpoint.api_key_setting.removesuffix('__API_KEY')}__MAX_TOKENS"
        logger.error(
            "Anthropic 的輸出被 max_tokens 截斷 (message_id=%s, model=%s, max_tokens=%d)；原始文字(前 %d 字): %s",
            message.id,
            message.model,
            self._max_tokens,
            _LOG_TEXT_LIMIT,
            text[:_LOG_TEXT_LIMIT] or "（無）",
        )
        raise LLMRetryExhaustedError(
            f"LLM 輸出非有效 JSON 格式: 被 max_tokens（{self._max_tokens}）截斷"
            f"（stop_reason=max_tokens）。思考與回答共用這個上限，可以調高 {setting} 或降低 effort。"
        )
