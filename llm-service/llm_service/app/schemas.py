"""Request and response models of the API: the single source of the contract.

API 的請求與回應模型：契約的單一來源。

``docs/design/openapi.json`` is exported from these models, and a test keeps the exported file in step with them.
Field descriptions are part of the published contract, so they are written for the people who call this service.

``docs/design/openapi.json`` 由這些模型匯出，有測試確保匯出的檔案和它們一致。欄位的說明是對外契約的一部分，所以是
寫給呼叫這個服務的人看的。
"""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.errors import FailureKind, ServiceBaseError

#: An effort as a request gives it: surrounding whitespace is removed and it is lowercased, and an empty value is
#: refused rather than read as "no effort" (``omit_effort`` says that).
#: 請求裡的 effort：去掉前後空白並轉小寫；空字串會被拒絕，不會被當成「不傳 effort」（那要用 ``omit_effort``）。
Effort = Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, min_length=1, max_length=32)]

#: A request ID a caller generates: it appears in a URL path (``/v1/requests/{request_id}``) and in the
#: ``X-Request-ID`` header, so only letters, digits and ``. _ : -`` are allowed. A UUID fits.
#: 呼叫端產生的請求 ID：它會出現在網址路徑（``/v1/requests/{request_id}``）與 ``X-Request-ID`` 標頭，所以只能用
#: 英數字與 ``. _ : -``。UUID 符合。
RequestId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:-]{1,128}$")]

_REQUEST_ID_RULE = "只能用英數字與 . _ : -，最多 128 個字元"

# ============================================================================
# 錯誤
# ============================================================================


class ErrorResponse(BaseModel):
    """The body of every error response.

    所有錯誤回應的 body。

    The same format as the FluencyTides backend's error response, so the backend can rebuild the very error class
    from ``error_code``, ``kind`` and ``message``.

    和 FluencyTides 後端的錯誤回應是同一個格式，後端因此能從 ``error_code``、``kind``、``message`` 還原出同樣的
    錯誤類別。
    """

    error_code: str = Field(
        ...,
        description=(
            "機器可讀的錯誤代碼。請求失敗時是 LLM_{類型}（例如 LLM_CONFIG、LLM_QUOTA）；內容問題是 "
            "LLM_REFUSAL 或 LLM_RETRY_EXHAUSTED；沒有分類時是 LLM_SERVICE_ERROR"
        ),
    )
    message: str = Field(..., description="人類可讀的錯誤訊息。呼叫端請原樣顯示或記錄，不要改寫")
    kind: FailureKind | None = Field(
        default=None,
        description="失敗類型（八種之一）；內容問題（拒答、重試耗盡）與沒有分類的失敗為 null",
    )
    retryable: bool | None = Field(
        default=None,
        description="同樣的請求稍後再送有沒有機會成功；不知道時為 null。只有 false 是可以依賴的訊號",
    )
    details: str | None = Field(default=None, description="除錯用的額外細節；通常是 null")

    @classmethod
    def from_error(cls, error: ServiceBaseError, *, details: str | None = None) -> "ErrorResponse":
        """Build the response for an error: the one place its fields are read off the error.

        依錯誤建立回應：從錯誤讀出各欄位的唯一地方。

        Args:
            error: the error to report
                要回報的錯誤
            details: extra detail for debugging, or ``None``
                除錯用的額外細節，或 ``None``

        Returns:
            the response body
            回應的 body
        """
        return cls(
            error_code=error.error_code,
            message=error.message,
            kind=error.kind,
            retryable=error.retryable,
            details=details,
        )


# ============================================================================
# 健康檢查
# ============================================================================


class HealthResponse(BaseModel):
    """The answer of ``GET /health``: the process is alive, and which build it is.

    ``GET /health`` 的回答：行程活著，以及它是哪一版。
    """

    status: Literal["ok"] = "ok"
    service: str = Field(..., description="服務名，固定是 llm-service")
    version: str = Field(..., description="服務的版本")
    contract_version: str = Field(..., description="契約的版本；有破壞性變更時才會變")
    git_sha: str = Field(..., description="映像對應的 git commit；本機執行或沒有傳入時為 unknown")


# ============================================================================
# 端點清單
# ============================================================================


class ModelInfo(BaseModel):
    """One model in an allowlist.

    白名單中的一個模型。
    """

    name: str = Field(..., description="模型名")
    efforts: list[str] = Field(default_factory=list, description="可以用的 effort；空的表示這個模型不使用 effort")


class LabelRule(BaseModel):
    """How a model label is built for an endpoint.

    一個端點的模型標籤怎麼組。

    The label is ``prefix`` + the model name without ``strip_model_prefix`` + ``@effort`` when an effort is in
    effect.

    標籤是 ``prefix``＋去掉 ``strip_model_prefix`` 的模型名＋（有 effort 時）``@effort``。
    """

    prefix: str = Field(..., description="加在模型名前面的字串，例如 (claude-code)；空字串表示不加")
    strip_model_prefix: str = Field(..., description="要從模型名開頭去掉的字串，例如 claude-；空字串表示不去")


class EndpointInfo(BaseModel):
    """One endpoint this key may use.

    這把 key 可以用的一個端點。

    Keys and URLs are never included.

    不含金鑰與網址。
    """

    id: str = Field(..., description="端點 ID；請求裡的 endpoint 就填這個")
    type: str = Field(
        ...,
        description="端點類型：openai、openai-native、gemini-native、anthropic、claude-code、antigravity；之後可能再增加",
    )
    listed: bool = Field(..., description="呼叫端該不該把這個端點列為可選")
    models: list[ModelInfo] = Field(..., description="文字生成的白名單")
    audio_models: list[ModelInfo] = Field(..., description="能聽音檔的模型白名單；空的表示這個端點不能聽音檔")
    audio_transport: str | None = Field(
        default=None,
        description="openai 類送音檔的方式：input_audio 或 image_url；其他類型為 null",
    )
    supports_effort: bool = Field(..., description="這個端點的請求能不能帶 effort")
    supports_text: bool = Field(
        default=False,
        description="這個端點能不能用 POST /v1/text 生成純文字；false 時那個端點會回 LLM_CONFIG",
    )
    default_effort: str | None = Field(
        default=None,
        description="請求沒給 effort、而模型在白名單裡寫了 effort 時會用的值；不支援 effort 或沒有可用的預設時為 null",
    )
    label: LabelRule = Field(..., description="這個端點的標籤規則，讓呼叫端在呼叫之前就能算出標籤")
    max_duration_seconds: int = Field(
        ...,
        description="一次呼叫最久會跑多久（秒），不含排隊等待。呼叫端的讀取逾時請設成這個值再加一點餘裕",
    )
    ready: bool = Field(..., description="靜態檢查有沒有通過（金鑰、CLI 執行檔、token 格式）。不打任何 API")
    problem: str | None = Field(default=None, description="靜態檢查沒通過的原因；通過時為 null")


class SkippedEndpoint(BaseModel):
    """An endpoint defined in ``.env`` that was skipped because its settings are wrong.

    ``.env`` 裡定義了、但因為設定有誤被跳過的端點。
    """

    id: str = Field(..., description="端點 ID")
    reason: str = Field(..., description="被跳過的原因")


class EndpointsResponse(BaseModel):
    """The answer of ``GET /v1/endpoints``.

    ``GET /v1/endpoints`` 的回答。
    """

    config_version: str = Field(
        ...,
        description="這份清單內容的雜湊（sha256:…）。內容沒變就不會變，呼叫端用它判斷快取要不要換",
    )
    endpoints: list[EndpointInfo] = Field(..., description="這把 key 可以用的端點，依 ID 排序")
    skipped: list[SkippedEndpoint] = Field(..., description="設定有誤被跳過的端點（只列這把 key 可以用的），給診斷用")


# ============================================================================
# 預設模型
# ============================================================================


class DefaultSlot(BaseModel):
    """The default model of one slot, as the calling application gets it.

    某一格的預設模型，也就是呼叫的應用實際會用到的那一個。
    """

    endpoint: str = Field(..., description="端點 ID")
    model: str = Field(..., description="模型名")
    effort: str | None = Field(default=None, description="實際會用的 effort；不傳給模型時為 null")
    omit_effort: bool = Field(default=False, description="這個預設是否明確不傳 effort")
    model_label: str | None = Field(default=None, description="這個預設的模型標籤；預設現在用不了時為 null")
    source: Literal["app", "service", "env"] = Field(
        ...,
        description=(
            "這一格的值是哪一層給的：app（這把 key 自己設的）、service（整個服務共用的）、"
            "env（服務 .env 的初始值）"
        ),
    )
    updated_at: str | None = Field(default=None, description="設定的時間（ISO 8601）；.env 的初始值為 null")
    updated_by: str | None = Field(default=None, description="設定它的應用；.env 的初始值為 null")
    problem: str | None = Field(
        default=None,
        description="這個預設現在用不了的原因（例如模型已經不在白名單）；正常為 null。有值時，靠預設的請求會失敗",
    )


class DefaultsResponse(BaseModel):
    """The answer of ``GET /v1/defaults`` and of every change to the defaults.

    ``GET /v1/defaults`` 與每一次修改預設的回答。
    """

    version: int = Field(..., description="每次有人用 API 改預設就加一；呼叫端有快取時用它判斷要不要重抓")
    text: DefaultSlot | None = Field(default=None, description="文字生成的預設；每一層都沒設時為 null")
    audio: DefaultSlot | None = Field(default=None, description="帶音檔的生成的預設；每一層都沒設時為 null")
    problem: str | None = Field(
        default=None,
        description=(
            "預設模型的狀態檔讀不出來時的原因；正常為 null。有值時 text 與 audio 只會是這把 key 或服務在這之後重新設的值，"
            "不會退回 .env 的初始值，靠預設的請求會失敗"
        ),
    )


class SetTextDefaultRequest(BaseModel):
    """The body of ``PUT /v1/defaults/text``.

    ``PUT /v1/defaults/text`` 的 body。
    """

    model_config = ConfigDict(extra="forbid")

    endpoint: str = Field(..., min_length=1, description="端點 ID")
    model: str = Field(..., min_length=1, description="模型名；(model, effort) 必須在這個端點的白名單內")
    effort: Effort | None = Field(
        default=None, description="effort；沒給時由服務決定，和請求沒給 effort 時相同。不能是空字串"
    )
    omit_effort: bool = Field(default=False, description="true 表示明確不傳 effort；不能和 effort 同時給")

    @model_validator(mode="after")
    def _effort_or_omit(self) -> "SetTextDefaultRequest":
        """Refuse a body that gives both ``effort`` and ``omit_effort``.

        拒絕同時給了 ``effort`` 與 ``omit_effort`` 的 body。

        Raises:
            ValueError: if both are given
                若兩個都給了
        """
        if self.omit_effort and self.effort:
            raise ValueError("effort 與 omit_effort 不能同時給")
        return self


class SetAudioDefaultRequest(BaseModel):
    """The body of ``PUT /v1/defaults/audio``.

    ``PUT /v1/defaults/audio`` 的 body。
    """

    model_config = ConfigDict(extra="forbid")

    endpoint: str = Field(..., min_length=1, description="端點 ID")
    model: str = Field(..., min_length=1, description="模型名；必須在這個端點的音訊白名單內")


# ============================================================================
# 狀態
# ============================================================================


class EndpointStatus(BaseModel):
    """The current state of one endpoint, for dashboards and diagnostics.

    一個端點目前的狀態，給儀表板與診斷用。
    """

    id: str = Field(..., description="端點 ID")
    type: str = Field(..., description="端點類型")
    ready: bool = Field(..., description="靜態檢查有沒有通過")
    problem: str | None = Field(default=None, description="靜態檢查沒通過的原因")
    in_flight: int = Field(default=0, description="正在執行的請求數")
    queued: int = Field(default=0, description="排隊等待的請求數")
    concurrency: int = Field(..., description="這個端點同時可以跑幾個請求")
    last_success_at: str | None = Field(default=None, description="最近一次成功的時間（ISO 8601）")
    last_failure_at: str | None = Field(default=None, description="最近一次失敗的時間（ISO 8601）")
    last_failure_code: str | None = Field(default=None, description="最近一次失敗的錯誤代碼")
    detail: dict[str, Any] = Field(default_factory=dict, description="額外的資訊，例如命令列工具的路徑與版本")


class StatusResponse(BaseModel):
    """The answer of ``GET /v1/status``.

    ``GET /v1/status`` 的回答。
    """

    service: str = Field(..., description="服務名")
    version: str = Field(..., description="服務的版本")
    contract_version: str = Field(..., description="契約的版本")
    git_sha: str = Field(..., description="映像對應的 git commit")
    started_at: str = Field(..., description="服務啟動的時間（ISO 8601）")
    app: str = Field(..., description="這把 key 屬於哪個應用")
    endpoints: list[EndpointStatus] = Field(..., description="這把 key 可以用的端點的狀態，依 ID 排序")


# ============================================================================
# 生成
# ============================================================================


class ModelChoice(BaseModel):
    """Which endpoint, model and effort a request asks for; shared by every request that names a model.

    一個請求要用哪個端點、模型與 effort；所有指定模型的請求共用。
    """

    model_config = ConfigDict(extra="forbid")

    endpoint: str | None = Field(
        default=None,
        min_length=1,
        description="端點 ID。和 model 一起給，或兩個都不給（都不給就用預設模型）",
    )
    model: str | None = Field(
        default=None,
        min_length=1,
        description="模型名。(model, effort) 必須在這個端點的白名單內",
    )
    effort: Effort | None = Field(
        default=None,
        description=(
            "思考深度。有給 model 時才能給；沒給時由服務決定（白名單寫了 effort 的模型用端點的預設 effort，"
            "沒寫的就不傳）。不能是空字串：要明確不傳請用 omit_effort"
        ),
    )
    omit_effort: bool = Field(
        default=False,
        description="true 表示明確不傳 effort。有給 model 時才能給，而且不能和 effort 同時給",
    )

    @model_validator(mode="after")
    def _consistent_choice(self) -> "ModelChoice":
        """Refuse a choice that is only half given, or an effort without a model.

        拒絕只給一半的選擇，或沒有模型卻給了 effort。

        Raises:
            ValueError: if only one of ``endpoint`` and ``model`` is given, ``effort`` and ``omit_effort`` are
                both given, or an effort is given while the default model is used
                若 ``endpoint`` 與 ``model`` 只給了一個、``effort`` 與 ``omit_effort`` 同時給，或用預設模型時
                卻給了 effort
        """
        if (self.endpoint is None) != (self.model is None):
            raise ValueError("endpoint 與 model 要一起給，或兩個都不給（都不給就用預設模型）")
        if self.omit_effort and self.effort:
            raise ValueError("effort 與 omit_effort 不能同時給")
        if self.model is None and (self.effort or self.omit_effort):
            raise ValueError("沒有指定 model 時不能給 effort 或 omit_effort：effort 跟著預設模型走")
        return self


class StructuredRequest(ModelChoice):
    """The body of ``POST /v1/structured``.

    ``POST /v1/structured`` 的 body。
    """

    system_prompt: str = Field(..., description="系統提示，原樣交給模型")
    user_prompt: str = Field(..., description="使用者輸入，原樣交給模型")
    response_schema: dict[str, Any] = Field(
        ...,
        description="回答必須符合的 JSON Schema。可以直接給 Pydantic 的 model_json_schema()，$defs／$ref 由服務展平",
    )
    cache_system_prompt: bool = Field(
        default=False,
        description=(
            "true 表示請模型商快取系統提示：多次請求送同一段長系統提示時用（例如每次都帶同一份世界觀），"
            "之後 5 分鐘內系統提示、schema 與 effort 都相同的請求，這一段改按快取讀取計價。"
            "只用一次的系統提示不要開：寫入快取比一般輸入貴。目前只有 anthropic 類型的端點會用，其他端點不理會"
        ),
    )
    request_id: RequestId | None = Field(
        default=None,
        description="呼叫端產生的請求 ID（建議 UUID）；服務的 log、審計與回應都帶著它。沒給時服務自己產生。" + _REQUEST_ID_RULE,
    )
    metadata: dict[str, str] = Field(
        default_factory=dict,
        description="呼叫端給的標記（字串對字串），只進 log 與審計，不影響生成。例如 {\"route_key\": \"jp_verb_pair\"}",
    )
    mode: Literal["sync", "async"] = Field(
        default="sync",
        description=(
            "sync（預設）：連線開著等到結果回來。async：立刻回 202，生成在背景執行，"
            "之後用 GET /v1/requests/{request_id} 查結果"
        ),
    )


class StructuredResponse(BaseModel):
    """The answer of ``POST /v1/structured``.

    ``POST /v1/structured`` 的回答。

    Whoever decided the model, ``endpoint``, ``model``, ``effort`` and ``model_label`` are always the values
    that were really used.

    不管模型是誰決定的，``endpoint``、``model``、``effort``、``model_label`` 回的都是實際用的值。
    """

    request_id: str = Field(..., description="請求 ID")
    parsed_data: dict[str, Any] = Field(..., description="解析後的 JSON")
    raw_content: str = Field(..., description="模型回傳的原始文字")
    model_label: str = Field(..., description="實際用的模型的標籤，例如 (claude-code)opus@high")
    endpoint: str = Field(..., description="實際用的端點 ID")
    model: str = Field(..., description="實際用的模型名")
    effort: str | None = Field(default=None, description="實際生效的 effort；沒有傳給模型時為 null")
    resolved_from: Literal["request", "app_default", "service_default"] = Field(
        ...,
        description=(
            "這次的端點與模型是誰決定的：request（請求自己給的）、app_default（這把 key 設的預設）、"
            "service_default（整個服務共用的預設或 .env 的初始值）"
        ),
    )
    attempt_count: int = Field(..., description="內容層一共試了幾次（從 1 起算）")
    duration_ms: int = Field(..., description="服務處理這個請求花的毫秒數，含排隊等待")


class TextRequest(ModelChoice):
    """The body of ``POST /v1/text``.

    ``POST /v1/text`` 的 body。
    """

    system_prompt: str = Field(default="", description="系統提示，原樣交給模型；可以不給")
    user_prompt: str = Field(..., min_length=1, description="使用者輸入，原樣交給模型")
    temperature: float | None = Field(
        default=None,
        ge=0.0,
        le=2.0,
        description=(
            "取樣的 temperature。沒給時不傳，用模型商的預設。有些模型不接受這個參數"
            "（推理模型、Anthropic 現行的模型），給了會回 LLM_REJECTED"
        ),
    )
    request_id: RequestId | None = Field(
        default=None,
        description="呼叫端產生的請求 ID（建議 UUID）；服務的 log 與回應都帶著它。沒給時服務自己產生。" + _REQUEST_ID_RULE,
    )
    metadata: dict[str, str] = Field(
        default_factory=dict,
        description="呼叫端給的標記（字串對字串），只進 log，不影響生成",
    )
    mode: Literal["sync", "async"] = Field(
        default="sync",
        description=(
            "sync（預設）：連線開著等到結果回來。async：立刻回 202，生成在背景執行，"
            "之後用 GET /v1/requests/{request_id} 查結果"
        ),
    )


class TextResponse(BaseModel):
    """The answer of ``POST /v1/text``.

    ``POST /v1/text`` 的回答。
    """

    request_id: str = Field(..., description="請求 ID")
    text: str = Field(..., description="模型回答的文字，原樣回傳")
    model_label: str = Field(..., description="實際用的模型的標籤")
    endpoint: str = Field(..., description="實際用的端點 ID")
    model: str = Field(..., description="實際用的模型名")
    effort: str | None = Field(default=None, description="實際生效的 effort；沒有傳給模型時為 null")
    resolved_from: Literal["request", "app_default", "service_default"] = Field(
        ..., description="這次的端點與模型是誰決定的，同 POST /v1/structured"
    )
    attempt_count: int = Field(..., description="內容層一共試了幾次（從 1 起算）")
    duration_ms: int = Field(..., description="服務處理這個請求花的毫秒數，含排隊等待")


class AcceptedResponse(BaseModel):
    """The answer to a request sent with ``"mode": "async"`` (HTTP 202).

    帶 ``"mode": "async"`` 的請求得到的回答（HTTP 202）。
    """

    request_id: str = Field(..., description="請求 ID；用它查結果")
    status: Literal["running", "done", "failed"] = Field(
        ..., description="這個請求目前的狀態。同一個 request_id 重送時，回的是已經存在的那一次的狀態"
    )
    status_url: str = Field(..., description="查結果的路徑：/v1/requests/{request_id}")


class RequestStatusResponse(BaseModel):
    """The answer of ``GET /v1/requests/{request_id}``.

    ``GET /v1/requests/{request_id}`` 的回答。
    """

    request_id: str = Field(..., description="請求 ID")
    kind: Literal["structured", "text"] = Field(..., description="這個請求要的是什麼")
    status: Literal["running", "done", "failed"] = Field(..., description="running：還在跑；done：成功；failed：失敗")
    created_at: str = Field(..., description="送出的時間（ISO 8601）")
    finished_at: str | None = Field(default=None, description="結束的時間（ISO 8601）；還在跑時為 null")
    http_status: int | None = Field(
        default=None, description="同一個請求用同步模式會得到的 HTTP 狀態碼；還在跑時為 null"
    )
    result: dict[str, Any] | None = Field(
        default=None,
        description="status 是 done 時：同步模式會回的 body（POST /v1/structured 或 POST /v1/text 的回答）；其他時候為 null",
    )
    error: ErrorResponse | None = Field(
        default=None, description="status 是 failed 時：同步模式會回的錯誤 body；其他時候為 null"
    )


class AudioStructuredRequest(BaseModel):
    """The ``request`` part of ``POST /v1/audio/structured``.

    ``POST /v1/audio/structured`` 的 ``request`` 部分。

    Audio models take no effort, so there is no ``effort`` field.

    音訊模型不帶 effort，所以沒有 ``effort`` 欄位。
    """

    model_config = ConfigDict(extra="forbid")

    endpoint: str | None = Field(
        default=None,
        min_length=1,
        description="端點 ID。和 model 一起給，或兩個都不給（都不給就用預設模型的 audio 那一格）",
    )
    model: str | None = Field(
        default=None,
        min_length=1,
        description="模型名。必須在這個端點的音訊白名單（audio_models）內",
    )
    system_prompt: str = Field(..., description="給模型的指示，原樣交給模型")
    user_prompt: str | None = Field(
        default=None,
        description="搭配音檔的使用者訊息（選填）。沒給時，各種送法用自己固定的那一句",
    )
    response_schema: dict[str, Any] = Field(..., description="回答必須符合的 JSON Schema")
    temperature: float = Field(default=0.3, ge=0.0, le=2.0, description="取樣的 temperature，預設 0.3")
    request_id: RequestId | None = Field(
        default=None, description="呼叫端產生的請求 ID；沒給時服務自己產生。" + _REQUEST_ID_RULE
    )
    metadata: dict[str, str] = Field(default_factory=dict, description="呼叫端給的標記（字串對字串），只進 log")

    @model_validator(mode="after")
    def _both_or_neither(self) -> "AudioStructuredRequest":
        """Refuse a request that gives only one of ``endpoint`` and ``model``.

        拒絕 ``endpoint`` 與 ``model`` 只給了一個的請求。

        Raises:
            ValueError: if only one of the two is given
                若兩個只給了一個
        """
        if (self.endpoint is None) != (self.model is None):
            raise ValueError("endpoint 與 model 要一起給，或兩個都不給（都不給就用預設模型）")
        return self


# ============================================================================
# 試建檢查
# ============================================================================


class CheckRequest(ModelChoice):
    """The body of ``POST /v1/check``.

    ``POST /v1/check`` 的 body。
    """

    endpoint: str = Field(..., min_length=1, description="端點 ID")
    model: str = Field(..., min_length=1, description="模型名")
    audio: bool = Field(default=False, description="true 表示檢查的是音訊白名單（帶音檔的生成要用的模型）")
    probe: Literal["config", "auth"] = Field(
        default="config",
        description=(
            "config（預設）：只做靜態檢查，不花額度。auth：另外送一個最小的真實請求確認真的能認證，"
            "會花額度，只在使用者明確要求時用"
        ),
    )


class CheckResponse(BaseModel):
    """The answer of ``POST /v1/check`` when the static checks pass.

    靜態檢查通過時 ``POST /v1/check`` 的回答。
    """

    ok: Literal[True] = True
    model_label: str = Field(..., description="這個組合的模型標籤")
    endpoint: str = Field(..., description="端點 ID")
    model: str = Field(..., description="模型名")
    effort: str | None = Field(default=None, description="會生效的 effort；不傳給模型時為 null")
    detail: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "額外的資訊。命令列類端點有 cli_path、cli_version（或 cli_version_error）、account；"
            "claude-code 另有 oauth_token_configured 等。probe=auth 時多一個 auth_check"
            "（status 是 ok 或 failed）"
        ),
    )
