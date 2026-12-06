"""Text structured-output client over the native Gemini SDK (google-genai) (plan D7).

Gemini 原生 SDK（google-genai）文字結構化輸出客戶端（計畫 D7）。

An ``openai``-type endpoint pointed at Google goes through Google's OpenAI-compatible endpoint, which does not recognize
``safety_settings`` (sending it gives a straight 400), so the safety thresholds are always Google's defaults;
yet galgame lines are exactly the content most likely to trigger refusals. The native SDK's
``GenerateContentConfig`` accepts ``safety_settings`` directly, and this client sets all four categories to
``BLOCK_NONE``.

Differences from the OpenAI-compatible :class:`~app.providers.client.LLMClient`:

- the system prompt goes through ``system_instruction``, is not merged into contents, and the schema is not
  copied into the prompt (native structured output is enforced server-side, so the relays' second safeguard is
  unnecessary)
- the schema is sent as ``response_json_schema``, flattened first with ``resolve_json_schema``. Tests on
  2026-10-14 (google-genai 2.10.0 / gemini-3.1-pro-preview) of four combinations (``response_json_schema`` /
  ``response_schema`` × raw ``$defs`` / flattened) were all accepted, with output passing Pydantic validation;
  flattening is done to send the same schema as the other providers, ruling out ``$ref`` resolution differences
  as a variable
- transport-level retries (5xx, dropped connections, timeouts) are done by the shared call layer
  (``app.outbound.call``) with the classifier in ``genai_errors``: 3 attempts, waiting 1 then 2
  seconds, 120 seconds per attempt and 300 seconds in all. The SDK's tenacity retry is off by default, but when
  aiohttp is installed the SDK's async requests always go through aiohttp, and the aiohttp path has its own
  built-in retry for connection errors (waiting a random 1–10 seconds first, which cannot be turned off); the
  shared layer's retries stack on top of it
- 429 / RESOURCE_EXHAUSTED is **not** retried here and raises ``LLMQuotaError`` directly: when the quota or the
  per-minute rate is exhausted, second-level backoff cannot outlast the quota window, and the generation scripts'
  grading table pauses for 60 seconds

Content-level failures (empty content, truncation, bad JSON, refusal) use the same retry count and interval as
``LLMClient`` (3 attempts, a fixed 2 seconds), and the last attempt's failure form decides the exception
subclass; when comparing refusal rates against the google path, the retry counts must match to be comparable.
The two sides do not define a refusal exactly the same way (see ``_REFUSAL_REASONS`` and the main loop's
comments), which must be accounted for in the comparison.

Dependencies:
    - google-genai: the native Gemini SDK (this module is loaded only when the factory selects it)
    - aiohttp / httpx: the SDK's two transport layers; their errors are recognized in ``genai_errors``

指向 Google 的 ``openai`` 類端點走的是 Google 的 OpenAI 相容端點，該端點不認識
``safety_settings``（傳了直接 400），安全閾值永遠是 Google 預設——而 galgame
台詞正是最容易觸發拒答的內容。原生 SDK 的 ``GenerateContentConfig`` 直接收
``safety_settings``，本客戶端四類一律 ``BLOCK_NONE``。

與 OpenAI 相容 ``LLMClient`` 的差異：

- system prompt 走 ``system_instruction``，不併入 contents，也不把 schema 抄進
  prompt（原生 structured output 由服務端強制，不需要中轉站那層雙重保險）
- schema 以 ``response_json_schema`` 傳送；先經 ``resolve_json_schema`` 展平。
  2026-10-14 實測（google-genai 2.10.0 / gemini-3.1-pro-preview）四種組合——
  ``response_json_schema`` / ``response_schema`` × 原始 ``$defs`` / 展平——
  全數被接受且輸出通過 Pydantic 驗證；展平是為了與其他 provider 送出同一份
  schema，排除 ``$ref`` 解析差異這個變因
- 網路層的重試（5xx、連線中斷、逾時）由共用呼叫層（``app.outbound.call``）負責，分類器在
  ``genai_errors``：共 3 次嘗試、等 1 秒再等 2 秒、單次 120 秒、總共 300 秒。SDK 的 tenacity 重試預設關閉，
  但環境裝了 aiohttp 時 SDK 的非同步請求一律走 aiohttp，而 aiohttp 路徑對連線錯誤另有一次內建重試
  （先等隨機 1–10 秒，無法關閉），共用層的重試疊在它之上
- 429 / RESOURCE_EXHAUSTED **不**在此重試，直接拋 ``LLMQuotaError``：額度或
  每分鐘速率耗盡時秒級退避撐不過配額窗口，生成腳本的分級表會暫停 60 秒

內容層失敗（空內容、截斷、壞 JSON、拒答）的重試次數與間隔與 ``LLMClient`` 相同
（3 次、固定 2 秒），最後一次的失敗型態決定例外子類——與 google 路徑比對拒答率
時，重試次數須一致才可比。拒答的認定兩邊並不完全相同（見 ``_REFUSAL_REASONS``
與主迴圈的註解），比對時要把這點算進去。

依賴：
    - google-genai：原生 Gemini SDK（本模組只在被工廠選中時才載入）
    - aiohttp / httpx：SDK 的兩種傳輸層；它們的錯誤在 ``genai_errors`` 辨識
"""

import asyncio
import json
import logging
from typing import ClassVar

from google.genai import types

from app.errors import (
    FailureKind,
    LLMRefusalError,
    LLMRetryExhaustedError,
    LLMServiceError,
)
from app.providers.base import BaseLLMClient, EffortArg
from app.endpoints import TYPE_GEMINI_NATIVE, Endpoint
from app.providers.failures import (
    GENERATION_RETRY_ON,
    generation_started,
    llm_target,
    policy_for_rest_of,
    unexpected_error,
)
from app.providers.genai_errors import classify_genai
from app.providers.official_api import gemini_client
from app.outbound import RetryPolicy, call
from app.providers.schema_utils import resolve_json_schema, strip_markdown_fences
from app.providers.result import LLMGenerateResult
from app.providers.text_generation import TextReply, generate_text_with_retries

logger = logging.getLogger(__name__)

# 四類可調閾值一律關到 BLOCK_NONE；PROHIBITED_CONTENT 等不可調的封鎖仍會發生
# All four adjustable categories at BLOCK_NONE; non-adjustable blocks remain.
_SAFETY_SETTINGS: list[types.SafetySetting] = [
    types.SafetySetting(category=category, threshold=types.HarmBlockThreshold.BLOCK_NONE)
    for category in (
        types.HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT,
        types.HarmCategory.HARM_CATEGORY_HATE_SPEECH,
        types.HarmCategory.HARM_CATEGORY_HARASSMENT,
        types.HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT,
    )
]

# 視為安全拒答的 finish_reason（候選被中斷）/ block_reason（prompt 被擋）。
# - 與 LLMClient 一樣不含 RECITATION：那是版權重複輸出而停止，不是安全拒答
# - 比 LLMClient 多 SPII（敏感個資）與 JAILBREAK（prompt 被判為越獄）：兩者都是
#   安全類封鎖，只在原生回應出現；LLMClient 的 CONTENT_FILTER 是 OpenAI 端點的值，
#   原生 SDK 不會出現
# - 其餘值（OTHER / LANGUAGE / MODEL_ARMOR …）刻意不算拒答，歸入重試耗盡
# finish/block reasons treated as safety refusals; everything else counts as
# retry exhaustion.
_REFUSAL_REASONS: frozenset[str] = frozenset(
    {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "JAILBREAK"}
)

# 不可用回應寫進 log 的原始文字上限（截斷時可能上萬字）
_LOG_TEXT_LIMIT = 2000

def _reason_name(reason: object) -> str:
    """Convert an SDK enum to its upper-case name; ``None`` gives an empty string.

    把 SDK 的 enum 轉成大寫名稱；None 回空字串。

    Plain strings are normalized too (defensively).

    純字串也能正規化（防禦性）。
    """
    if reason is None:
        return ""
    return str(getattr(reason, "name", reason)).upper()


class GeminiNativeLLMClient(BaseLLMClient):
    """Structured-output client that uses the native google-genai SDK.

    使用 google-genai 原生 SDK 的結構化輸出客戶端。

    Attributes:
        MAX_RETRIES: the number of content-level attempts (empty content / truncation / bad JSON / refusal), the
            same as ``LLMClient``
            內容層重試次數（空內容 / 截斷 / 壞 JSON / 拒答），與 LLMClient 相同
        RETRY_DELAY_SECONDS: the fixed wait between content-level attempts, in seconds
            內容層嘗試之間的固定等待秒數
        TRANSIENT_MAX_RETRIES: the number of transport-level transient attempts inside each content-level attempt
            每次內容層嘗試內部的網路層瞬時錯誤重試次數
        TRANSIENT_BASE_DELAY_SECONDS: the first transport-level backoff in seconds, doubled each time
            網路層首次退避秒數，之後每次加倍
        REQUEST_TIMEOUT_SECONDS: the limit of a single request (including SDK-internal behavior), applied by the
            shared call layer with ``asyncio.timeout`` around the whole call
            單次請求（含 SDK 內部行為）的上限，由共用呼叫層以 ``asyncio.timeout`` 包住整次呼叫
        REQUEST_DEADLINE_SECONDS: the limit of one whole generation: every request, the content-level retries
            included, and the waits between them
            一整次生成的上限：所有請求（含內容層重試的）加上中間的等待
        _client: the google-genai Client instance
            google-genai Client 實例
    """

    PROVIDER_NAME: ClassVar[str] = "gemini-native"
    ENDPOINT_TYPES: ClassVar[frozenset[str]] = frozenset({TYPE_GEMINI_NATIVE})
    SUPPORTS_TEXT: ClassVar[bool] = True

    # 內容層重試（空內容 / 截斷 / 壞 JSON / 拒答）：與 LLMClient 相同
    MAX_RETRIES = 3
    RETRY_DELAY_SECONDS = 2

    # 網路層重試（每次內容層嘗試內部）：共 3 次嘗試，指數退避 1s → 2s
    TRANSIENT_MAX_RETRIES = 3
    TRANSIENT_BASE_DELAY_SECONDS = 1.0

    # 一次生成的總上限：涵蓋所有請求（含內容層重試的）與等待，不是每個請求各一份
    # （outbound_requests_unify 計畫書 §9 D3）
    REQUEST_DEADLINE_SECONDS = 300.0

    _TARGET: ClassVar = llm_target("Gemini API")

    # 單次請求（含 SDK 內部行為）的上限，由共用呼叫層以 asyncio.timeout 包住整次呼叫；總時限剩下的時間比它短時
    # 以剩下的時間為準。和 LLMClient.REQUEST_POLICY 的 attempt_timeout 相同
    REQUEST_TIMEOUT_SECONDS = 120.0

    def __init__(
        self,
        *,
        model: str,
        effort: EffortArg = None,
        endpoint: Endpoint,
    ) -> None:
        """Create the google-genai Client with the endpoint's key.

        以端點的金鑰建立 google-genai Client。

        A URL means nothing for this provider.

        網址對此 provider 無意義。

        Args:
            model: the model name
                模型名
            effort: not supported by this provider; giving a value raises
                本 provider 不支援；給值即拋錯
            endpoint: the endpoint, source of the key
                端點，金鑰的來源

        Raises:
            LLMServiceError: if the endpoint type mismatches, effort is given, the key is not set, the model name is
                empty, or creating the SDK Client fails
                若端點類型不符、effort 給值、金鑰未設定、模型名為空，或 SDK Client 建立失敗
        """
        self._check_endpoint_type(endpoint)
        api_key = endpoint.api_key.get_secret_value() if endpoint.api_key else None
        key_setting = endpoint.api_key_setting

        # 檢查順序與 LLMClient 一致：effort → API 金鑰 → 模型名
        self._reject_unsupported_effort(effort)
        if not api_key:
            raise LLMServiceError.of(FailureKind.CONFIG, f"{key_setting} 未設定，無法初始化 Gemini 原生客戶端。")
        super().__init__(model=model, effort=effort, endpoint=endpoint)

        try:
            # 位址與 Gemini API（非 Vertex AI）明確給：否則 SDK 會讀主機的環境變數，見 official_api
            # The address and the Gemini API (not Vertex AI) are given explicitly: otherwise the SDK reads the
            # host's environment (see app.providers.official_api).
            self._client = gemini_client(api_key)
        except Exception as error:  # noqa: BLE001 - 契約：建構失敗一律以 LLMServiceError 拋出
            logger.exception("google-genai Client 建立失敗")
            raise LLMServiceError.of(
                FailureKind.CONFIG,
                f"無法初始化 Gemini 原生客戶端: {type(error).__name__}: {error!r}"
            ) from error
        logger.info("GeminiNativeLLMClient 初始化完成，目標模型: %s", self.model_label)

    async def generate_structured_data(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict[str, object],
        *,
        cache_system_prompt: bool = False,
    ) -> LLMGenerateResult:
        """Call Gemini and obtain JSON data that strictly conforms to ``response_schema``.

        呼叫 Gemini 並取得嚴格符合 ``response_schema`` 的 JSON 資料。

        Args:
            system_prompt: the system prompt, sent as ``system_instruction``
                系統提示，走 ``system_instruction``
            user_prompt: the user input
                使用者輸入
            response_schema: the JSON Schema definition dict
                JSON Schema 定義字典
            cache_system_prompt: ignored; this provider has no explicit prompt caching
                不理會；這個模型商沒有明確的提示快取

        Returns:
            an ``LLMGenerateResult`` instance
            ``LLMGenerateResult`` 實例

        Raises:
            LLMQuotaError: on 429 / exhausted quota
                429 / 額度耗盡
            LLMRefusalError: if the last attempt is still a safety refusal
                若最後一次嘗試仍為安全拒答
            LLMRetryExhaustedError: if empty content, truncation, or invalid JSON persists after every retry
                若多次重試後仍為空內容、截斷或非有效 JSON
            LLMServiceError: on other API failures (including exhausted transient retries, timeouts, configuration
                errors)
                其他 API 失敗（含瞬時錯誤重試耗盡、逾時、設定錯誤）
        """
        logger.info(
            "LLM 結構化生成請求 -> model: %s, user_prompt 長度: %d 字元",
            self.model_label,
            len(user_prompt),
        )

        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            # temperature=0.0 以追求最大的格式穩定性與減少幻覺（與 LLMClient 一致）
            temperature=0.0,
            response_mime_type="application/json",
            response_json_schema=resolve_json_schema(response_schema),
            safety_settings=_SAFETY_SETTINGS,
        )

        started = generation_started()
        for attempt in range(1, self.MAX_RETRIES + 1):
            response = await self._request(user_prompt, config, started)
            reason = self._refusal_or_finish_reason(response)
            text = response.text or ""

            # 失敗型態："refusal" / "empty" / 壞 JSON 的說明文字；None 為成功。
            # 被安全中斷的候選可能帶半截、甚至完整合法的 JSON——一律不送解析，
            # 直接按拒答處理（LLMClient 只在空內容時才看 finish_reason，這裡更嚴）。
            failure: str | None = None
            parsed_data: dict[str, object] | None = None
            if reason in _REFUSAL_REASONS:
                failure = "refusal"
            elif not text:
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
                "Gemini 回傳不可用 (第 %d/%d 次, response_id=%s, model_version=%s)。"
                "reason=%s (%s), 失敗型態=%s；原始文字(前 %d 字): %s",
                attempt,
                self.MAX_RETRIES,
                response.response_id,
                response.model_version,
                reason or "UNKNOWN",
                self._reason_message(response) or "Google 未附說明",
                failure,
                _LOG_TEXT_LIMIT,
                text[:_LOG_TEXT_LIMIT] or "（無）",
            )
            if is_last:
                self._raise_final(reason, failure or "empty")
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
        """Call Gemini without a response schema and obtain plain text.

        不帶回應 schema 呼叫 Gemini，取得一段純文字。

        The safety settings are the same as for structured output (all four adjustable categories at
        ``BLOCK_NONE``). A refusal or an empty answer is asked again, as for structured output.

        安全設定和結構化輸出相同（四類可調閾值一律 ``BLOCK_NONE``）。拒答或空的回答會再問，和結構化輸出相同。

        Args:
            system_prompt: the system prompt, sent as ``system_instruction``; left out when empty
                系統提示，走 ``system_instruction``；是空的時不放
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
        config = types.GenerateContentConfig(
            system_instruction=system_prompt or None,
            temperature=temperature,
            safety_settings=_SAFETY_SETTINGS,
        )
        started = generation_started()

        async def ask() -> TextReply:
            response = await self._request(user_prompt, config, started)
            reason = self._refusal_or_finish_reason(response)
            return TextReply(
                response.text or "",
                reason,
                refused=reason in _REFUSAL_REASONS,
                truncated=reason == "MAX_TOKENS",
            )

        return await generate_text_with_retries(
            ask,
            model_label=self.model_label,
            attempts=self.MAX_RETRIES,
            delay=self.RETRY_DELAY_SECONDS,
            refusal_is_final=False,
        )

    # ------------------------------------------------------------------
    # 內部 helper（Internal helpers）
    # ------------------------------------------------------------------

    async def _request(
        self, user_prompt: str, config: types.GenerateContentConfig, started: float
    ) -> types.GenerateContentResponse:
        """Send one request through the shared call layer; every failure leaves as an LLMServiceError.

        經共用呼叫層送出一次請求；任何失敗都以 LLMServiceError 族拋出。

        Args:
            user_prompt: the user prompt to send
                要送出的使用者提示詞
            config: the generation config (system instruction, schema, safety settings)
                生成設定（系統指示、schema、安全設定）
            started: when this generation started (``generation_started()``); the deadline counts from it
                這次生成開始的時刻（``generation_started()``）；總時限從它起算

        Returns:
            the SDK response
            SDK 回應

        Raises:
            LLMQuotaError: on 429 / RESOURCE_EXHAUSTED (not retried)
                429 / RESOURCE_EXHAUSTED（不重試）
            LLMServiceError: with a failure kind when the request fails for good (retries exhausted, a timeout, a
                4xx with a configuration hint, or ``LLM_TIMEOUT`` without sending when the generation's deadline
                has already passed); without one for an unexpected exception (the message carries the type name,
                the log carries the traceback)
                請求最終失敗時帶著失敗類型（重試耗盡、逾時、附設定提示的 4xx；這次生成的總時限已過時不送出、
                直接是 ``LLM_TIMEOUT``）；非預期例外則沒有類型（訊息帶型別名，log 帶 traceback）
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
        # 總時限從這次生成開始起算（started），已經用掉的時間要扣掉
        # The deadline counts from the start of this generation, so the time already spent is taken off.
        policy = policy_for_rest_of(policy, started, "Gemini API")
        try:
            return await call(
                lambda: self._client.aio.models.generate_content(
                    model=self._model_name,
                    contents=user_prompt,
                    config=config,
                ),
                target=self._TARGET,
                action=f"generate_content model={self._model_name}",
                classify=classify_genai,
                policy=policy,
            )
        except LLMServiceError:
            # 共用呼叫層已經分類、記 log、帶上失敗類型；原樣上拋，不讓下方的 Exception 分支再包一層
            # Already classified and logged by the shared call layer; re-raise as is.
            raise
        except Exception as error:  # noqa: BLE001 - 契約：任何失敗一律以 LLMServiceError 族拋出
            # 型別名與 repr 必帶：TimeoutError() 之類的例外 str 是空字串
            logger.exception("Gemini API 呼叫發生非預期錯誤 (model=%s)", self._model_name)
            raise unexpected_error("Gemini API", error) from error

    @staticmethod
    def _refusal_or_finish_reason(response: types.GenerateContentResponse) -> str:
        """Return the stop reason: block_reason when the prompt was blocked, otherwise the first finish_reason.

        取出停止原因：prompt 被擋時回 block_reason，否則回首個候選的 finish_reason。

        The value is the upper-case name; an empty string when there is no candidate.

        值為大寫名稱；沒有候選時為空字串。
        """
        feedback = response.prompt_feedback
        block_reason = _reason_name(feedback.block_reason if feedback else None)
        if block_reason and block_reason != "BLOCKED_REASON_UNSPECIFIED":
            return block_reason
        candidates = response.candidates or []
        return _reason_name(candidates[0].finish_reason) if candidates else ""

    @staticmethod
    def _reason_message(response: types.GenerateContentResponse) -> str:
        """Return Google's human-readable reason (block_reason_message / finish_message), for the log.

        Google 附的人讀原因（block_reason_message / finish_message），供 log 用。

        For blocks such as JAILBREAK / OTHER / LANGUAGE, the reason code alone does not explain the cause; these two
        fields are the only explanation Google gives. An empty string when neither is present.

        JAILBREAK / OTHER / LANGUAGE 等封鎖只有 reason 代碼時無從判斷原因，
        這兩個欄位是 Google 給的唯一解釋。兩者皆無時為空字串。
        """
        feedback = response.prompt_feedback
        if feedback and feedback.block_reason_message:
            return feedback.block_reason_message
        candidates = response.candidates or []
        return (candidates[0].finish_message or "") if candidates else ""

    @staticmethod
    def _raise_final(reason: str, failure: str) -> None:
        """Raise the subclass matching the last attempt's failure form; every message carries the finish_reason.

        依最後一次嘗試的失敗型態拋出對應子類，訊息一律帶 finish_reason。

        The refusal and empty-content messages contain the skip-sentence marker string of the generation scripts'
        grading table; bad JSON (including half JSON from truncation) keeps LLMClient's original wording without the
        marker and takes the scripts' general failure path.

        拒答與空內容的訊息含生成腳本分級表的跳句識別字串；壞 JSON（含截斷造成的
        半截 JSON）沿用 LLMClient 的原句，不含識別字串，走腳本的一般失敗路徑。

        Raises:
            LLMRefusalError: on a safety refusal
                安全拒答
            LLMRetryExhaustedError: on empty content, truncation, or bad JSON
                空內容、截斷或壞 JSON
        """
        reason_text = reason or "UNKNOWN"
        if failure == "refusal":
            # 與 LLMClient 同一句型：兩個分級表識別字串皆含，既有腳本視同跳句
            raise LLMRefusalError(
                "LLM API 在所有重試後仍回傳空內容"
                f"（安全拒答 PROHIBITED_CONTENT，finish_reason={reason_text}）。"
            )
        if failure == "empty":
            raise LLMRetryExhaustedError(
                f"LLM API 在所有重試後仍回傳空內容（finish_reason={reason_text}）。"
            )
        raise LLMRetryExhaustedError(f"LLM 輸出{failure}（finish_reason={reason_text}）")
