"""Structured-output LLM client module (OpenAI-compatible HTTP).

LLM 結構化輸出客戶端模組（OpenAI 相容 HTTP）。

This module wraps the interaction with LLMs that follow the OpenAI API format (for example Gemini's
OpenAI-compatible endpoint, official OpenAI, and third-party relays), using Response Format (JSON Schema) to
guarantee the output matches the given format.

Refactored from old/Anki/utils/llm_client.py, keeping these key design points:

- uses the AsyncOpenAI client for asynchronous I/O
- enforces the JSON Schema constraint through the Structured Outputs feature
- built-in retries (at most 3 attempts) and Markdown cleanup
- temperature=0.0 for maximum format stability and fewer hallucinations

Phase 2 improvements:

- the return value became the LLMGenerateResult Pydantic model (with the raw text and retry statistics)
- complete input/output logging was added (per llm-structured-output skill §9)
- exceptions are wrapped as LLMServiceError, keeping the Infrastructure layer's error boundary uniform

2026-09-06 hierarchy: attached to :class:`~app.providers.base.BaseLLMClient`; the schema tools moved to
``schema_utils`` (this class keeps a delegating method of the same name for existing callers); retry exhaustion /
quota / refusal now raise the matching ``LLMServiceError`` subclasses, with unchanged message text.

Design decisions:

- temperature is 0.0 because this LLM's job is "filling JSON fields precisely", not "creative writing", so format
  consistency must be maximized and hallucinations reduced.
- there are two layers of retries, and they do not multiply. Transport failures (unreachable, timeout, 5xx) are
  retried inside each request by the shared call layer (``app.outbound.call``, classifier in
  ``openai_errors``); a request that fails for good raises at once. Content problems (empty content, bad JSON, a
  refusal) are retried by this class's own loop, a fixed 2 seconds apart. The SDK's own retries are off.

Dependencies:
    - openai: the AsyncOpenAI client
    - pydantic: data validation

本模組封裝與 LLM（相容 OpenAI API 格式，例如 Gemini 的 OpenAI 相容端點、
OpenAI 官方、各第三方中轉站）的交互，透過 Response Format (JSON Schema)
強制保證輸出符合指定格式。

重構自 old/Anki/utils/llm_client.py，保留了以下關鍵設計：
- 使用 AsyncOpenAI 客戶端實現非同步 I/O。
- 透過 Structured Outputs 功能強制 JSON Schema 約束。
- 內建重試機制（最多 3 次）與 Markdown 格式清理。
- temperature=0.0 以追求最大的格式穩定性與減少幻覺。

Phase 2 改進：
- 回傳值改為 LLMGenerateResult Pydantic 模型（含原始文字與重試統計）。
- 新增完整的 input/output 日誌記錄（符合 llm-structured-output skill §9）。
- 異常包裝為 LLMServiceError，保持 Infrastructure 層的錯誤邊界統一。

2026-09-06 層級化：掛上 ``BaseLLMClient``；
schema 工具搬到 ``schema_utils``（本類保留同名轉呼方法供既有呼叫端）；
重試耗盡 / 額度 / 拒答改拋 ``LLMServiceError`` 的對應子類，訊息文字不變。

設計決策：
- temperature 設為 0.0 是因為此 LLM 的職責是「精確填充 JSON 欄位」
  而非「創意寫作」，需要最大化格式一致性與減少幻覺。
- 重試有兩層，不會相乘。網路層的失敗（連不上、逾時、5xx）在每個請求裡由共用呼叫層重試
  （``app.outbound.call``，分類器在 ``openai_errors``）；請求最終失敗就直接拋出。內容問題
  （空內容、壞 JSON、拒答）由本類別自己的迴圈重試，固定間隔 2 秒。SDK 自己的重試關閉。

依賴：
    - openai：AsyncOpenAI 客戶端
    - pydantic：資料驗證
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import ClassVar

from openai import AsyncOpenAI
from openai.types.chat import ChatCompletion, ChatCompletionMessageFunctionToolCall
from openai.types.shared_params import ResponseFormatJSONSchema

from app.errors import (
    FailureKind,
    LLMRefusalError,
    LLMRetryExhaustedError,
    LLMServiceError,
)
from app.providers.base import BaseLLMClient, EffortArg
from app.endpoints import TYPE_OPENAI, Endpoint
from app.providers.failures import (
    GENERATION_RETRY_ON,
    generation_started,
    llm_target,
    policy_for_rest_of,
    unexpected_error,
)
from app.providers.openai_errors import classify_openai
from app.outbound import RetryPolicy, call
from app.outbound.failure import DETAIL_LIMIT, scrub_urls
from app.providers.schema_utils import resolve_json_schema, strip_markdown_fences
from app.providers.result import LLMGenerateResult
from app.providers.text_generation import TextReply, generate_text_with_retries

logger = logging.getLogger(__name__)

# 視為安全拒答的 finish_reason（大小寫不敏感比對）。刻意不含 RECITATION：
# 那是版權內容重複輸出而停止，不是安全拒答，歸入重試耗盡，免得灌水拒答率。
# finish_reason values treated as safety refusals (case-insensitive).
# RECITATION is deliberately excluded: it is a copyright stop, not a refusal.
_REFUSAL_FINISH_REASONS: frozenset[str] = frozenset(
    {"CONTENT_FILTER", "SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST"}
)

# 表示回答被輸出上限截斷的 finish_reason（OpenAI 的 length、Gemini 相容端點的 MAX_TOKENS）
# finish_reason values that mean the answer was cut off by the output limit.
_TRUNCATED_FINISH_REASONS: frozenset[str] = frozenset({"LENGTH", "MAX_TOKENS"})

# 給支援的中轉站的 safety_settings：四類可調閾值一律 BLOCK_NONE
# The safety_settings sent to relays that take them: all four adjustable categories at BLOCK_NONE.
_RELAY_SAFETY_BODY: dict[str, object] = {
    "safety_settings": [
        {"category": "HARM_CATEGORY_SEXUALLY_EXPLICIT", "threshold": "BLOCK_NONE"},
        {"category": "HARM_CATEGORY_HATE_SPEECH", "threshold": "BLOCK_NONE"},
        {"category": "HARM_CATEGORY_HARASSMENT", "threshold": "BLOCK_NONE"},
        {"category": "HARM_CATEGORY_DANGEROUS_CONTENT", "threshold": "BLOCK_NONE"},
    ]
}




class LLMClient(BaseLLMClient):
    """Asynchronous client wrapping operations against an LLM compatible with the OpenAI format.

    封裝與 LLM（相容 OpenAI 格式）相關操作的非同步客戶端。

    Uses the OpenAI API's response_format feature to guarantee structured JSON output; together with the JSON
    Schema of the Anki models, this makes sure the data the LLM returns maps directly onto Anki note fields.

    使用 OpenAI API 的 response_format 功能強制保證結構化 JSON 輸出，
    配合 Anki 模型的 JSON Schema 定義，確保 LLM 回傳的資料能直接
    映射到 Anki 筆記的欄位中。

    Attributes:
        MAX_RETRIES: the number of content-level attempts (empty content, bad JSON, a refusal)
            內容層的嘗試次數（空內容、壞 JSON、拒答）
        RETRY_DELAY_SECONDS: the fixed wait between content-level attempts, in seconds
            內容層嘗試之間的固定等待秒數
        REQUEST_POLICY: how a request is retried at the transport level; its ``deadline`` covers one whole
            generation, the content-level retries included
            請求在網路層怎麼重試；``deadline`` 涵蓋一整次生成（含內容層的重試）
        _client: the asynchronous OpenAI API client instance
            非同步的 OpenAI API 客戶端實例
        _supports_safety_settings: whether safety_settings is attached for this endpoint
            是否對此端點附帶 safety_settings
    """

    # 此類別服務多個 provider 值（google / openai / 各中轉站），工廠不以此路由；
    # 標籤前綴由 labels.build_model_label 依實際 provider 決定。
    PROVIDER_NAME: ClassVar[str] = "openai-compatible"
    ENDPOINT_TYPES: ClassVar[frozenset[str]] = frozenset({TYPE_OPENAI})
    SUPPORTS_TEXT: ClassVar[bool] = True

    # 內容層重試（空內容 / 壞 JSON / 拒答 / 回傳格式不對）的總嘗試次數
    MAX_RETRIES = 3

    # 內容層嘗試之間的固定等待秒數
    RETRY_DELAY_SECONDS = 2

    # 網路層（每次內容層嘗試內部）：共 3 次嘗試、等 1 秒再等 2 秒、單次 120 秒。總時限 300 秒涵蓋一次生成的
    # 所有請求（含內容層重試的），不是每個請求各 300 秒（outbound_requests_unify 計畫書 §4.9、§9 D3）。
    # 逾時不重試（GENERATION_RETRY_ON）。只有共用呼叫層會重試：SDK 自己的重試在建構時關掉
    REQUEST_POLICY: ClassVar[RetryPolicy] = RetryPolicy(
        attempts=3, base_delay=1.0, attempt_timeout=120.0, deadline=300.0, retry_on=GENERATION_RETRY_ON
    )

    _TARGET: ClassVar = llm_target("LLM API")

    def __init__(
        self,
        *,
        model: str,
        effort: EffortArg = None,
        endpoint: Endpoint,
    ) -> None:
        """Initialize the AsyncOpenAI client from the endpoint.

        依端點初始化 AsyncOpenAI 客戶端。

        Args:
            model: the model name
                模型名
            effort: not supported by this provider; any value is rejected by the base class
                本 provider 不支援；給值即由基底拋錯
            endpoint: the endpoint, source of the key and the base URL
                端點，金鑰與網址的來源

        Raises:
            LLMServiceError: if the endpoint type mismatches, effort is given, the key or base URL is not set, or
                the model name is empty
                若端點類型不符、effort 給值、金鑰或端點網址未設定，或模型名為空
        """
        self._check_endpoint_type(endpoint)
        api_key = endpoint.api_key.get_secret_value() if endpoint.api_key else None
        base_url = endpoint.base_url
        key_setting, url_setting = endpoint.api_key_setting, endpoint.base_url_setting

        # 檢查順序與層級化前一致：effort（原在工廠）→ API 金鑰 → 端點 → 模型名
        self._reject_unsupported_effort(effort)
        if not api_key:
            raise LLMServiceError.of(FailureKind.CONFIG, f"{key_setting} 未設定，無法初始化 LLM 客戶端。")
        if not base_url:
            raise LLMServiceError.of(FailureKind.CONFIG, f"{url_setting} 未設定，無法初始化 LLM 客戶端。")
        super().__init__(model=model, effort=effort, endpoint=endpoint)

        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=120.0,  # 加入 120 秒的 Timeout，防止中轉站無回應時無限卡死
            # SDK 預設會自己重試 2 次（連線錯誤、逾時、429、5xx）；和共用呼叫層疊起來就是 3 × 3 次
            # The SDK retries twice by default; stacked on the shared call layer that would be 3 × 3 requests.
            max_retries=0,
        )
        self._supports_safety_settings = endpoint.send_safety_settings

        logger.info("LLMClient 初始化完成，目標模型: %s", self.model_label)

    async def generate_structured_data(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict[str, object],
        *,
        cache_system_prompt: bool = False,
    ) -> LLMGenerateResult:
        """Call the LLM and obtain JSON data that strictly conforms to ``response_schema``.

        呼叫 LLM 並取得嚴格符合 response_schema 的 JSON 資料。

        Uses the OpenAI API's response_format feature to guarantee compliant JSON output, together with retries and
        Markdown cleanup, for reliable structured output. The schema is also appended to the system prompt as a
        second safeguard for relays without strict json_schema support.

        利用 OpenAI API 的 response_format 功能保證輸出為合規的 JSON，
        配合重試機制與 Markdown 格式清理，確保可靠的結構化輸出。schema 也會附加在系統提示中，
        作為不支援 strict json_schema 的中轉站的雙重保險。

        Args:
            system_prompt: the system prompt given to the LLM
                指定給 LLM 的系統提示
            user_prompt: the user's input
                使用者的輸入內容
            response_schema: the JSON Schema definition dict
                JSON Schema 定義字典
            cache_system_prompt: ignored; this provider has no explicit prompt caching
                不理會；這個模型商沒有明確的提示快取

        Returns:
            an ``LLMGenerateResult`` Pydantic model instance
            ``LLMGenerateResult`` Pydantic 模型實例

        Raises:
            LLMQuotaError: on a 429: the quota is used up (not retried), or the rate is limited (retried once,
                and only when the service names a short wait)
                429：額度用完（不重試），或被限速（對方指定的等待夠短時才重試一次）
            LLMRefusalError: if the content is still empty after every retry and the last ``finish_reason`` is a
                safety refusal
                若所有重試後仍為空內容，且最後一次的 finish_reason 為安全拒答
            LLMRetryExhaustedError: if empty content or invalid JSON is still returned after every retry
                若多次重試後仍回傳空內容或非有效 JSON
            LLMServiceError: with a failure kind if the request fails for good (``LLM_UNREACHABLE``,
                ``LLM_TIMEOUT``, ``LLM_CONFIG``, ``LLM_REJECTED``, ``LLM_UPSTREAM``); ``LLM_UPSTREAM`` too if
                the API keeps returning text instead of a completion; without a kind only for an unexpected
                exception
                請求最終失敗時帶著失敗類型（``LLM_UNREACHABLE``、``LLM_TIMEOUT``、``LLM_CONFIG``、
                ``LLM_REJECTED``、``LLM_UPSTREAM``）；API 持續回傳文字而不是 completion 時也是
                ``LLM_UPSTREAM``；只有非預期的例外沒有類型
        """
        logger.info(
            "LLM 結構化生成請求 -> model: %s, user_prompt 長度: %d 字元",
            self.model_label,
            len(user_prompt),
        )
        properties = response_schema.get("properties")
        logger.debug(
            "LLM 請求詳情 -> system_prompt: %s, schema_keys: %s",
            system_prompt[:200],
            list(properties.keys()) if isinstance(properties, dict) else "N/A",
        )

        # 某些模型（如 Gemini）不支援 JSON Schema 中的 $defs 與 $ref，必須展開
        resolved_schema = resolve_json_schema(response_schema)

        # 針對第三方中轉站（如 Yinli / DeepSeek），因為他們可能不支援 strict json_schema，
        # 我們必須將 Schema 結構明確寫在 system_prompt 中，作為雙重保險。
        schema_instruction = (
            "\n\n【重要：請嚴格遵守以下 JSON Schema 輸出結構，不要遺漏或隨意改變任何必填欄位】\n"
            "```json\n"
            f"{json.dumps(resolved_schema, ensure_ascii=False, indent=2)}\n"
            "```\n"
        )
        system_prompt_with_schema = system_prompt + schema_instruction

        # 建構 OpenAI Structured Outputs 所需的 response_format 格式
        structured_format: ResponseFormatJSONSchema = {
            "type": "json_schema",
            "json_schema": {
                "name": "structured_output",
                "schema": resolved_schema,
                "strict": True,
            },
        }

        # 只有支援 safety_settings 的中轉站才會附帶此參數（None 即不送，與 SDK 預設相同）
        extra_body: dict[str, object] | None = _RELAY_SAFETY_BODY if self._supports_safety_settings else None

        async def request() -> ChatCompletion:
            return await self._client.chat.completions.create(
                model=self._model_name,
                messages=[
                    {"role": "system", "content": system_prompt_with_schema},
                    {"role": "user", "content": user_prompt},
                ],
                response_format=structured_format,
                # temperature=0.0 以追求最大的格式穩定性與減少幻覺
                temperature=0.0,
                extra_body=extra_body,
            )

        started = generation_started()
        for attempt in range(1, self.MAX_RETRIES + 1):
            # 網路層的失敗由共用呼叫層分類，該重試的重試（連不上、逾時、5xx；限速只在對方指定的等待夠短時），
            # 其餘直接拋出；都不進下面的內容層重試
            # The shared call layer classifies transport failures, retries the ones worth retrying (unreachable,
            # timeout, 5xx; rate limiting only when the wait the service names is short) and raises the rest;
            # none of them reaches the content-level retries below.
            response = await self._request(request, started)

            if isinstance(response, str):
                # 中轉站或代理回了自己的頁面時 SDK 會回傳整段文字：只留開頭，不把整頁放進 log 與錯誤訊息
                # When a relay or a proxy answers with its own page the SDK returns the whole text: keep only
                # the start, out of both the log and the error message.
                snippet = scrub_urls(response)[:DETAIL_LIMIT]
                logger.error("LLM API 回傳了字串而非 ChatCompletion 物件（%d 字元）: %s", len(response), snippet)
                if attempt == self.MAX_RETRIES:
                    raise LLMServiceError.of(
                        FailureKind.UPSTREAM,
                        f"LLM API 回傳的不是預期的格式（可能是中轉站或代理自己的頁面）: {snippet}",
                    )
                await asyncio.sleep(self.RETRY_DELAY_SECONDS)
                continue

            message = response.choices[0].message if hasattr(response, 'choices') and response.choices else None
            response_content = message.content if message else None

            # 處理部分中轉站 (如 New API) 將 json_schema 映射為 tool_calls 的情況
            # SDK 型別另含 custom 工具呼叫（無 .function，內容在 .custom.input）；
            # 中轉站映射出的必為 function 型，其他型別視同空內容、走下方重試
            if not response_content and message and message.tool_calls:
                first_call = message.tool_calls[0]
                if isinstance(first_call, ChatCompletionMessageFunctionToolCall):
                    response_content = first_call.function.arguments

            if not response_content:
                finish_reason = response.choices[0].finish_reason if response.choices else "unknown"
                logger.error(
                    "LLM API 回傳內容為空 (第 %d 次)。原因 (finish_reason): %s", attempt, finish_reason
                )
                if attempt == self.MAX_RETRIES:
                    if str(finish_reason or "").upper() in _REFUSAL_FINISH_REASONS:
                        # 訊息同時帶兩個分級表識別字串：既有腳本視同跳句
                        raise LLMRefusalError(
                            "LLM API 在所有重試後仍回傳空內容"
                            f"（安全拒答 PROHIBITED_CONTENT，finish_reason={finish_reason}）。"
                        )
                    raise LLMRetryExhaustedError(
                        "LLM API 在所有重試後仍回傳空內容。"
                    )
                await asyncio.sleep(self.RETRY_DELAY_SECONDS)
                continue

            # 清理可能的 Markdown 程式碼區塊標記
            cleaned_content = strip_markdown_fences(response_content)

            try:
                parsed_data: dict[str, object] = json.loads(cleaned_content)

                logger.info(
                    "LLM 結構化輸出成功 -> 第 %d 次嘗試, 回傳 %d 個欄位",
                    attempt,
                    len(parsed_data),
                )
                logger.debug(
                    "LLM 回傳原始文字 (前 500 字元): %s",
                    response_content[:500],
                )

                return LLMGenerateResult(
                    raw_content=response_content,
                    parsed_data=parsed_data,
                    model_name=self.model_label,
                    attempt_count=attempt,
                )

            except json.JSONDecodeError as decode_error:
                logger.error(
                    "無法將 LLM API 回傳結果解析為 JSON (第 %d 次)。原始文字: %s",
                    attempt,
                    response_content,
                )
                if attempt == self.MAX_RETRIES:
                    raise LLMRetryExhaustedError(
                        f"LLM 輸出非有效 JSON 格式: {decode_error}"
                    ) from decode_error
                logger.info("準備重啟第 %d 次請求...", attempt + 1)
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
        """Call the LLM without a response format and obtain plain text.

        不帶回應格式呼叫 LLM，取得一段純文字。

        The request is the structured one without ``response_format`` and without the schema in the system
        prompt. ``safety_settings`` is still sent to the endpoints that take it. A refusal or an empty answer is
        asked again, as for structured output.

        請求就是結構化的那一個，少了 ``response_format``，系統提示裡也沒有 schema。收 ``safety_settings`` 的端點
        照樣會送。拒答或空的回答會再問，和結構化輸出相同。

        Args:
            system_prompt: the system prompt; left out of the request when empty
                系統提示；是空的時不放進請求
            user_prompt: the user input
                使用者輸入
            temperature: the sampling temperature; ``None`` sends none
                取樣的 temperature；``None`` 表示不送

        Returns:
            the result: ``raw_content`` is the text, ``parsed_data`` is empty
            結果：``raw_content`` 是文字，``parsed_data`` 是空的

        Raises:
            LLMRefusalError: if the last attempt is still a safety refusal
                若最後一次嘗試仍為安全拒答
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
        options: dict[str, object] = {} if temperature is None else {"temperature": temperature}
        extra_body: dict[str, object] | None = _RELAY_SAFETY_BODY if self._supports_safety_settings else None

        async def request() -> ChatCompletion:
            return await self._client.chat.completions.create(
                model=self._model_name, messages=messages, extra_body=extra_body, **options  # type: ignore[arg-type]
            )

        started = generation_started()

        async def ask() -> TextReply:
            response = await self._request(request, started)
            if isinstance(response, str):
                snippet = scrub_urls(response)[:DETAIL_LIMIT]
                raise LLMServiceError.of(
                    FailureKind.UPSTREAM,
                    f"LLM API 回傳的不是預期的格式（可能是中轉站或代理自己的頁面）: {snippet}",
                )
            choice = response.choices[0] if response.choices else None
            reason = str((choice.finish_reason if choice else None) or "unknown")
            text = (choice.message.content if choice and choice.message else None) or ""
            return TextReply(
                text,
                reason,
                refused=reason.upper() in _REFUSAL_FINISH_REASONS,
                truncated=reason.upper() in _TRUNCATED_FINISH_REASONS,
            )

        return await generate_text_with_retries(
            ask,
            model_label=self.model_label,
            attempts=self.MAX_RETRIES,
            delay=self.RETRY_DELAY_SECONDS,
            refusal_is_final=False,
        )

    async def _request(self, request: Callable[[], Awaitable[ChatCompletion]], started: float) -> ChatCompletion:
        """Send one request through the shared call layer; every failure leaves as an LLMServiceError.

        經共用呼叫層送出一次請求；任何失敗都以 LLMServiceError 族拋出。

        Args:
            request: makes the SDK call; called anew for each attempt
                發出 SDK 呼叫；每次嘗試都重新呼叫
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
                request,
                target=self._TARGET,
                action=f"chat.completions model={self._model_name}",
                classify=classify_openai,
                policy=policy_for_rest_of(self.REQUEST_POLICY, started, "LLM API"),
            )
        except LLMServiceError:
            raise
        except Exception as error:  # noqa: BLE001 - 契約：任何失敗一律以 LLMServiceError 族拋出
            logger.exception("LLM API 呼叫發生非預期錯誤 (model=%s)", self._model_name)
            raise unexpected_error("LLM API", error) from error

    # ------------------------------------------------------------------
    # 既有呼叫端相容的轉呼（Compatibility shim；計畫 §8 移除）
    # ------------------------------------------------------------------

    @classmethod
    def _resolve_json_schema(
        cls, schema: dict[str, object], defs: dict[str, object] | None = None
    ) -> dict[str, object]:
        """Delegate to :func:`schema_utils.resolve_json_schema` (kept for compatibility).

        轉呼 ``schema_utils.resolve_json_schema``（相容保留）。

        Kept for existing callers that reuse the flattener without instantiating a client.

        保留給不建立客戶端、直接重用攤平功能的既有呼叫端。

        Args:
            schema: the Pydantic-generated JSON Schema
                Pydantic 產生的 JSON Schema
            defs: the top-level ``$defs`` dict; ``None`` reads it from ``schema``
                最上層的 ``$defs`` 字典；None 從 ``schema`` 讀取

        Returns:
            the schema with every ``$ref`` inlined and ``$defs`` removed
            展開所有 ``$ref`` 並移除 ``$defs`` 後的 schema
        """
        return resolve_json_schema(schema, defs)
