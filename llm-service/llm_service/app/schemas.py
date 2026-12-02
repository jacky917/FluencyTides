"""Request and response models of the API: the single source of the contract.

API 的請求與回應模型：契約的單一來源。

``docs/design/openapi.json`` is exported from these models, and a test keeps the exported file in step with them.
Field descriptions are part of the published contract, so they are written for the people who call this service.

``docs/design/openapi.json`` 由這些模型匯出，有測試確保匯出的檔案和它們一致。欄位的說明是對外契約的一部分，所以是
寫給呼叫這個服務的人看的。
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.errors import FailureKind, ServiceBaseError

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
    type: str = Field(..., description="端點類型：openai、gemini-native、claude-code、antigravity")
    listed: bool = Field(..., description="呼叫端該不該把這個端點列為可選")
    models: list[ModelInfo] = Field(..., description="文字生成的白名單")
    audio_models: list[ModelInfo] = Field(..., description="能聽音檔的模型白名單；空的表示這個端點不能聽音檔")
    audio_transport: str | None = Field(
        default=None,
        description="openai 類送音檔的方式：input_audio 或 image_url；其他類型為 null",
    )
    supports_effort: bool = Field(..., description="這個端點的請求能不能帶 effort")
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


class SetTextDefaultRequest(BaseModel):
    """The body of ``PUT /v1/defaults/text``.

    ``PUT /v1/defaults/text`` 的 body。
    """

    model_config = ConfigDict(extra="forbid")

    endpoint: str = Field(..., min_length=1, description="端點 ID")
    model: str = Field(..., min_length=1, description="模型名；(model, effort) 必須在這個端點的白名單內")
    effort: str | None = Field(default=None, description="effort；沒給時由服務決定，和請求沒給 effort 時相同")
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
    detail: dict[str, str] = Field(default_factory=dict, description="額外的資訊，例如 CLI 的路徑與版本")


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
