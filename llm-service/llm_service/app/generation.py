"""Run one generation: decide the model, wait for a slot, call the client, record what happened.

執行一次生成：決定模型、等空位、呼叫客戶端、記下結果。

The API layer hands over a parsed request; this module is the only place that turns "an endpoint, a model and an
effort (or none of them)" into a client call.

API 層交過來的是解析好的請求；把「一個端點、模型與 effort（或都沒給）」變成一次客戶端呼叫，只在這個模組做。
"""

import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app import defaults
from app.audio.senders import DEFAULT_TEMPERATURE, AudioInput, BaseAudioSender, build_audio_sender
from app.auth import AppKey
from app.errors import FailureKind, LLMServiceError, ServiceBaseError
from app.errors.api import ApiError
from app.factory import create_llm_client
from app.providers.base import OMIT_EFFORT, BaseLLMClient, EffortArg
from app.providers.context import RequestContext, request_scope
from app.providers.result import LLMGenerateResult
from app.runtime import RuntimeState
from app.selection import Selection, check_selection
from app.traits import traits_of

logger = logging.getLogger(__name__)

# 這次的端點與模型是誰決定的
# Who decided the endpoint and the model of a request.
RESOLVED_FROM_REQUEST = "request"
RESOLVED_FROM_APP_DEFAULT = "app_default"
RESOLVED_FROM_SERVICE_DEFAULT = "service_default"

_SLOT_NAMES = {defaults.SLOT_TEXT: "文字", defaults.SLOT_AUDIO: "音訊"}


@dataclass(frozen=True)
class Resolved:
    """The choice a request ends up with, and who made it.

    一個請求最後用的選擇，以及是誰決定的。

    Attributes:
        selection: the checked endpoint, model and effort
            檢查過的端點、模型與 effort
        resolved_from: ``request``, ``app_default`` or ``service_default``
            ``request``、``app_default`` 或 ``service_default``
    """

    selection: Selection
    resolved_from: str


@dataclass(frozen=True)
class Outcome:
    """A finished generation.

    一次完成的生成。

    Attributes:
        request_id: the request ID
            請求 ID
        resolved: the choice that was used
            實際用的選擇
        result: what the client returned
            客戶端回傳的結果
        duration_ms: how long it took, queueing included
            花了多久（含排隊）
    """

    request_id: str
    resolved: Resolved
    result: LLMGenerateResult
    duration_ms: int


def new_request_id(given: str | None) -> str:
    """Return the caller's request ID, or a new one when none was given.

    回傳呼叫端給的請求 ID；沒給時產生一個新的。

    Args:
        given: the caller's request ID, or ``None``
            呼叫端給的請求 ID，或 ``None``

    Returns:
        the ID to use; a UUID when the caller gave none or gave only whitespace
        要用的 ID；呼叫端沒給或只給了空白時是一個 UUID
    """
    return (given or "").strip() or str(uuid.uuid4())


def resolve(
    app_key: AppKey,
    *,
    endpoint: str | None,
    model: str | None,
    effort: str | None = None,
    omit_effort: bool = False,
    audio: bool = False,
) -> Resolved:
    """Decide which endpoint, model and effort a request uses.

    決定一個請求用哪個端點、模型與 effort。

    A request that names an endpoint and a model uses them. A request that names neither uses the default model:
    the application's own, otherwise the one shared by the whole service. A default that no longer passes the
    checks is reported; it is never replaced by another model.

    指定了端點與模型的請求就用它們。兩個都沒指定的請求用預設模型：先看應用自己的，沒有才看整個服務共用的。不再
    通過檢查的預設會被回報，不會換成別的模型。

    Args:
        app_key: the calling application's key
            呼叫的應用的 key
        endpoint: the endpoint ID from the request, or ``None``
            請求裡的端點 ID，或 ``None``
        model: the model name from the request, or ``None``
            請求裡的模型名，或 ``None``
        effort: the effort from the request, or ``None``
            請求裡的 effort，或 ``None``
        omit_effort: whether the request explicitly asks to send no effort
            請求是否明確要求不傳 effort
        audio: whether this is a request with an audio file (the audio allowlist and the ``audio`` default apply)
            這是不是帶音檔的請求（適用音訊白名單與 ``audio`` 那一格預設）

    Returns:
        the checked choice and who made it
        檢查過的選擇，以及是誰決定的

    Raises:
        ApiError: with status 403 if the request names an endpoint this key may not use
            若請求指定了這把 key 不能用的端點，狀態碼 403
        LLMServiceError: with kind ``CONFIG`` if the combination is not in the allowlist, no default is set, the
            defaults' state file could not be read, or the default no longer works
            若這個組合不在白名單內、沒有設定預設、預設模型的狀態檔讀不出來，或預設現在用不了，類型為 ``CONFIG``
    """
    if endpoint is not None and model is not None:
        selection = check_selection(
            app_key, endpoint, model, effort=effort, omit_effort=omit_effort, audio=audio
        )
        return Resolved(selection, RESOLVED_FROM_REQUEST)

    slot = defaults.SLOT_AUDIO if audio else defaults.SLOT_TEXT
    slot_name = _SLOT_NAMES[slot]
    store = defaults.get_store()
    found = store.lookup(slot, app_key.name)
    if found is None and store.load_error is not None:
        raise LLMServiceError.of(
            FailureKind.CONFIG,
            f"LLM 服務的預設模型狀態檔讀不出來（{store.load_error}），沒辦法決定{slot_name}的預設模型。"
            f"請修好狀態檔後重啟服務、重新設定預設（PUT /v1/defaults/{slot}），或在請求裡帶 endpoint 與 model。",
        )
    if found is None:
        raise LLMServiceError.of(
            FailureKind.CONFIG,
            f"請求沒有指定端點與模型，而 LLM 服務也沒有設定{slot_name}的預設模型。"
            f"請在請求裡帶 endpoint 與 model，或先用 PUT /v1/defaults/{slot} 設定。",
        )
    choice, source = found
    try:
        selection = check_selection(
            app_key,
            choice.endpoint,
            choice.model,
            effort=choice.effort,
            omit_effort=choice.omit_effort,
            audio=audio,
        )
    except (ApiError, ServiceBaseError) as error:
        reason = error.error.message if isinstance(error, ApiError) else error.message
        raise LLMServiceError.of(
            FailureKind.CONFIG,
            f"LLM 服務的{slot_name}預設模型（{choice.endpoint}／{choice.model}，來源 {source}）現在用不了：{reason}"
            f"請改掉預設（PUT /v1/defaults/{slot}），或在請求裡明確帶 endpoint 與 model。",
        ) from error
    resolved_from = RESOLVED_FROM_APP_DEFAULT if source == defaults.SOURCE_APP else RESOLVED_FROM_SERVICE_DEFAULT
    return Resolved(selection, resolved_from)


def effort_argument(selection: Selection) -> EffortArg:
    """Return the ``effort`` argument to build the client with for a checked choice.

    回傳依檢查過的選擇建立客戶端時要給的 ``effort`` 參數。

    Args:
        selection: the checked choice
            檢查過的選擇

    Returns:
        the effort in effect; ``OMIT_EFFORT`` when the endpoint takes efforts and this choice sends none;
        ``None`` for endpoints that take no effort
        生效的 effort；端點收 effort 而這個選擇不傳時是 ``OMIT_EFFORT``；不收 effort 的端點是 ``None``
    """
    if selection.effort is not None:
        return selection.effort
    return OMIT_EFFORT if traits_of(selection.endpoint).supports_effort else None


def build_client(selection: Selection) -> BaseLLMClient:
    """Build the client for a checked choice; nothing is sent to a provider.

    依檢查過的選擇建立客戶端；不會送任何東西給模型商。

    Args:
        selection: the checked choice
            檢查過的選擇

    Returns:
        the client
        客戶端

    Raises:
        LLMServiceError: with kind ``CONFIG`` if the client cannot be built (a missing key, a missing executable,
            a malformed token)
            若客戶端建不出來（金鑰沒設、找不到執行檔、token 格式不對），類型為 ``CONFIG``
    """
    client = create_llm_client(
        endpoint=selection.endpoint.id, model=selection.model, effort=effort_argument(selection)
    )
    if client.model_label != selection.model_label:
        # 兩處算出來的標籤不一樣：以客戶端的為準（它是實際送出請求的那一方），並留下紀錄
        # The two places disagree on the label: the client's wins, and the disagreement is logged.
        logger.error(
            "模型標籤不一致：端點目錄算出 %s，客戶端算出 %s；以客戶端的為準。",
            selection.model_label,
            client.model_label,
        )
    return client


def build_sender(selection: Selection) -> BaseAudioSender:
    """Build the audio sender for a checked choice; nothing is sent to a provider.

    依檢查過的選擇建立送音檔的方式；不會送任何東西給模型商。

    Args:
        selection: a choice checked against the audio allowlist
            對著音訊白名單檢查過的選擇

    Returns:
        the sender
        送法

    Raises:
        LLMServiceError: with kind ``CONFIG`` if the sender cannot be built (a missing key, FFmpeg not installed,
            an endpoint type that takes no audio)
            若送法建不出來（金鑰沒設、沒裝 FFmpeg、端點的類型不能收音檔），類型為 ``CONFIG``
    """
    return build_audio_sender(selection.endpoint, selection.model)


async def _run(
    runtime: RuntimeState,
    app_key: AppKey,
    resolved: Resolved,
    *,
    request_id: str,
    metadata: dict[str, str],
    produce: Callable[[], Awaitable[LLMGenerateResult]],
) -> Outcome:
    """Run one generation in a slot of its endpoint, and record how it ended.

    在端點的一個位子裡執行一次生成，並記下結果。

    ``produce`` builds what it needs and calls the provider; it runs inside the request's scope, so the clients
    can read the request (for audit records).

    ``produce`` 建好它需要的東西並呼叫模型商；它在請求的範圍內執行，所以客戶端讀得到這個請求（給審計紀錄用）。
    """
    selection = resolved.selection
    endpoint = selection.endpoint
    if runtime.closing:
        raise ApiError(503, LLMServiceError.of(FailureKind.UPSTREAM, "LLM 服務正在關機，請稍後再試。"))
    started = time.monotonic()
    context = RequestContext(request_id=request_id, app=app_key.name, metadata=metadata, audit=app_key.audit)
    labels = " ".join(f"{key}={value}" for key, value in sorted(metadata.items()))
    try:
        async with runtime.slot(endpoint):
            with request_scope(context):
                result = await produce()
    except ServiceBaseError as error:
        runtime.record_failure(endpoint, error.error_code)
        kind = getattr(error, "kind", None)
        logger.warning(
            "生成失敗 request_id=%s app=%s 模型=%s 代碼=%s kind=%s 耗時=%dms %s：%s",
            request_id,
            app_key.name,
            selection.model_label,
            error.error_code,
            kind.value if kind is not None else "-",
            int((time.monotonic() - started) * 1000),
            labels,
            error.message,
        )
        raise
    except Exception as error:
        # traceback 由上一層記（同步請求是例外處理器，非同步是背景工作）；這裡補上是哪個請求
        # The traceback is logged one level up; this line says which request it was.
        runtime.record_failure(endpoint, LLMServiceError.error_code)
        logger.error(
            "生成發生未預期的錯誤 request_id=%s app=%s 模型=%s：%s",
            request_id,
            app_key.name,
            selection.model_label,
            type(error).__name__,
        )
        raise
    duration_ms = int((time.monotonic() - started) * 1000)
    runtime.record_success(endpoint)
    logger.info(
        "生成完成 request_id=%s app=%s 模型=%s 來源=%s 嘗試=%d 耗時=%dms %s",
        request_id,
        app_key.name,
        result.model_name,
        resolved.resolved_from,
        result.attempt_count,
        duration_ms,
        labels,
    )
    return Outcome(request_id=request_id, resolved=resolved, result=result, duration_ms=duration_ms)


async def generate_structured(
    runtime: RuntimeState,
    app_key: AppKey,
    resolved: Resolved,
    *,
    system_prompt: str,
    user_prompt: str,
    response_schema: dict[str, object],
    cache_system_prompt: bool = False,
    request_id: str,
    metadata: dict[str, str],
) -> Outcome:
    """Generate structured JSON with the resolved choice.

    用決定好的選擇生成結構化 JSON。

    Waits for a free slot on the endpoint when it is busy; the wait counts toward the duration.

    端點忙的時候會等空位；等待的時間算在耗時裡。

    Args:
        runtime: the service's live state
            服務目前的狀態
        app_key: the calling application's key
            呼叫的應用的 key
        resolved: the choice to use
            要用的選擇
        system_prompt: the system prompt, passed to the model as it is
            系統提示，原樣交給模型
        user_prompt: the user input, passed to the model as it is
            使用者輸入，原樣交給模型
        response_schema: the JSON Schema the answer must conform to
            回答必須符合的 JSON Schema
        cache_system_prompt: ask the provider to cache the system prompt (see ``StructuredRequest``)
            請模型商快取系統提示（見 ``StructuredRequest``）
        request_id: the request ID
            請求 ID
        metadata: the caller's labels; they only go to logs and audit records
            呼叫端給的標記；只進 log 與審計紀錄

    Returns:
        the finished generation
        完成的生成

    Raises:
        ApiError: with status 503 while the service is shutting down
            若服務正在關機，狀態碼 503
        LLMServiceError: on any failure; the kind and code say which
            任何失敗；類型與代碼說明是哪一種
    """

    async def produce() -> LLMGenerateResult:
        client = build_client(resolved.selection)
        return await client.generate_structured_data(
            system_prompt, user_prompt, response_schema, cache_system_prompt=cache_system_prompt
        )

    return await _run(runtime, app_key, resolved, request_id=request_id, metadata=metadata, produce=produce)


def require_text_support(resolved: Resolved) -> None:
    """Refuse a choice whose endpoint type cannot generate plain text.

    拒絕端點類型不能生成純文字的選擇。

    Called before a slot of the endpoint is taken (and before an async request is accepted): plain text from the
    command-line types has not been verified yet, so those types say no.

    在佔用端點的位子之前（以及接受非同步請求之前）呼叫：命令列類的純文字輸出還沒有實測過，所以那幾種類型會拒絕。

    Args:
        resolved: the choice to check
            要檢查的選擇

    Raises:
        LLMServiceError: with kind ``CONFIG`` if the endpoint's type has no plain-text generation
            若這個端點的類型沒有純文字生成，類型為 ``CONFIG``
    """
    endpoint = resolved.selection.endpoint
    if not traits_of(endpoint).supports_text:
        raise LLMServiceError.of(
            FailureKind.CONFIG,
            f"LLM 端點 '{endpoint.id}'（{endpoint.type}）還不支援純文字生成；"
            "可用的端點看 GET /v1/endpoints 的 supports_text。",
        )


async def generate_text(
    runtime: RuntimeState,
    app_key: AppKey,
    resolved: Resolved,
    *,
    system_prompt: str,
    user_prompt: str,
    temperature: float | None,
    request_id: str,
    metadata: dict[str, str],
) -> Outcome:
    """Generate plain text with the resolved choice.

    用決定好的選擇生成純文字。

    Args:
        runtime: the service's live state
            服務目前的狀態
        app_key: the calling application's key
            呼叫的應用的 key
        resolved: the choice to use
            要用的選擇
        system_prompt: the system prompt, passed to the model as it is; may be empty
            系統提示，原樣交給模型；可以是空的
        user_prompt: the user input, passed to the model as it is
            使用者輸入，原樣交給模型
        temperature: the sampling temperature; ``None`` sends none
            取樣的 temperature；``None`` 表示不送
        request_id: the request ID
            請求 ID
        metadata: the caller's labels; they only go to logs
            呼叫端給的標記；只進 log

    Returns:
        the finished generation; the text is ``result.raw_content``
        完成的生成；文字在 ``result.raw_content``

    Raises:
        ApiError: with status 503 while the service is shutting down
            若服務正在關機，狀態碼 503
        LLMServiceError: with kind ``CONFIG`` if the endpoint's type cannot generate plain text; otherwise on
            any failure, the kind and code say which
            若這個端點的類型不能生成純文字，類型為 ``CONFIG``；其他失敗由類型與代碼說明是哪一種
    """
    require_text_support(resolved)

    async def produce() -> LLMGenerateResult:
        client = build_client(resolved.selection)
        return await client.generate_text(system_prompt, user_prompt, temperature=temperature)

    return await _run(runtime, app_key, resolved, request_id=request_id, metadata=metadata, produce=produce)


async def generate_with_audio(
    runtime: RuntimeState,
    app_key: AppKey,
    resolved: Resolved,
    *,
    system_prompt: str,
    user_prompt: str | None,
    response_schema: dict[str, object],
    audio: AudioInput,
    temperature: float = DEFAULT_TEMPERATURE,
    request_id: str,
    metadata: dict[str, str],
) -> Outcome:
    """Generate structured JSON about an audio file with the resolved choice.

    用決定好的選擇，就一段音檔生成結構化 JSON。

    Args:
        runtime: the service's live state
            服務目前的狀態
        app_key: the calling application's key
            呼叫的應用的 key
        resolved: the choice to use (checked against the audio allowlist)
            要用的選擇（對著音訊白名單檢查過）
        system_prompt: the instructions for the model, passed as they are
            給模型的指示，原樣傳遞
        user_prompt: an optional user message that goes with the audio
            搭配音檔的使用者訊息（選填）
        response_schema: the JSON Schema of the answer
            回答的 JSON Schema
        audio: the audio file
            音檔
        temperature: the sampling temperature
            取樣的 temperature
        request_id: the request ID
            請求 ID
        metadata: the caller's labels; they only go to logs
            呼叫端給的標記；只進 log

    Returns:
        the finished generation
        完成的生成

    Raises:
        ApiError: with status 503 while the service is shutting down
            若服務正在關機，狀態碼 503
        LLMServiceError: on any failure; the kind and code say which
            任何失敗；類型與代碼說明是哪一種
    """

    async def produce() -> LLMGenerateResult:
        sender = build_sender(resolved.selection)
        return await sender.generate(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_schema=response_schema,
            audio=audio,
            temperature=temperature,
        )

    return await _run(runtime, app_key, resolved, request_id=request_id, metadata=metadata, produce=produce)
