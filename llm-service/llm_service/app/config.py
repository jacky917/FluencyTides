"""Settings of the LLM service, read from ``.env`` and the environment.

LLM 服務的設定，從 ``.env`` 與環境變數讀取。

The endpoint settings (``LLM_ENDPOINTS__*``, ``LLM_CLAUDE_CODE_*``, ``LLM_ANTIGRAVITY_*``) keep the names they
had in the FluencyTides backend, so moving an endpoint here means moving its lines. The settings that exist only
in this service start with ``LLMSVC_``.

端點的設定（``LLM_ENDPOINTS__*``、``LLM_CLAUDE_CODE_*``、``LLM_ANTIGRAVITY_*``）沿用它們在 FluencyTides 後端的
名字，所以把一個端點搬過來就是把那幾行搬過來。只有這個服務才有的設定以 ``LLMSVC_`` 開頭。

Nested settings (``LLM_ENDPOINTS``, ``LLMSVC_API_KEYS``, ``LLMSVC_DEFAULT``) are taken as raw values and checked
where they are used: one wrong entry must not keep the whole service from starting.

巢狀的設定（``LLM_ENDPOINTS``、``LLMSVC_API_KEYS``、``LLMSVC_DEFAULT``）原樣收下，用到的地方才檢查：寫錯一項
不該讓整個服務起不來。
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVICE_NAME = "llm-service"
SERVICE_VERSION = "1.0.0"
# 契約的版本。新增選填欄位或端點不用改；改名、移除、收緊範圍、改狀態碼才升版
# The contract version; only a breaking change raises it.
CONTRACT_VERSION = "1.0"


class LLMEndpointSettings(BaseModel):
    """Raw, **unvalidated** settings for one custom LLM endpoint (``LLM_ENDPOINTS__<ID>__<FIELD>``).

    一個自訂 LLM 端點的**未驗證**原始設定（``LLM_ENDPOINTS__<ID>__<欄位>``）。

    Deliberately not validated at all, down to the field types (``models`` / ``safety_settings`` are ``Any``).
    ``MODELS`` that is not JSON, ``SAFETY_SETTINGS`` that is not a boolean and misspelled field names (collected
    into ``model_extra`` by ``extra="allow"``) are all checked when ``app/endpoints.py`` loads them, which skips
    that endpoint and logs an ERROR.

    這裡刻意不做任何驗證，連型別都原樣收下（``models`` / ``safety_settings`` 為 ``Any``）。``MODELS`` 不是 JSON、
    ``SAFETY_SETTINGS`` 不是布林、欄位名拼錯（``extra="allow"`` 收進 ``model_extra``），都在 ``app/endpoints.py``
    載入時檢查，跳過該端點並記 ERROR。

    Attributes:
        type: the endpoint type: ``openai`` (OpenAI-compatible), ``gemini-native``, ``anthropic`` (the Messages
            API) or ``openai-native`` (OpenAI's own API)
            端點類型：``openai``（OpenAI 相容）、``gemini-native``、``anthropic``（Messages API）或
            ``openai-native``（OpenAI 官方 API）
        base_url: the OpenAI-compatible endpoint URL; only the ``openai`` type uses it (the others call their
            provider's own address)
            OpenAI 相容端點網址；只有 ``openai`` 類使用（其他類型呼叫各自服務商的固定網址）
        api_key: the API key
            API 金鑰
        models: the allowlist, written in ``.env`` as a JSON array; each item is ``model`` or
            ``model@effort1|effort2``
            白名單，``.env`` 中寫成 JSON 陣列，每項為 ``模型`` 或 ``模型@effort1|effort2``
        safety_settings: whether to send ``safety_settings`` (``true`` / ``false``); when unset, endpoints whose
            ID is google / openai do not send it and the rest do. Only applies to the openai type.
            是否送 ``safety_settings``（``true`` / ``false``）；未設時 ID 為 google / openai 者不送、其餘送。
            只對 openai 類有效。
        audio_models: the allowlist of models that can listen to audio, as a JSON array without efforts
            能聽音檔的模型白名單，JSON 陣列，不帶 effort
        audio_transport: how an openai-type endpoint receives audio: ``input_audio`` (default) or ``image_url``
            (disguised as an image, for relays that accept only images)
            openai 類送音檔的方式：``input_audio``（預設）或 ``image_url``（偽裝成圖片，給只收圖片的中轉站）
        effort: the effort used when a request gives none, for the types whose default effort is set per endpoint
            (``anthropic``, ``openai-native``); when unset, a request for a model listed with efforts must give one
            請求沒給 effort 時用的值；給「預設 effort 是每個端點各自設定」的類型用（``anthropic``、
            ``openai-native``）；沒設時，白名單寫了 effort 的模型，請求必須明確帶 effort
        max_tokens: the most output tokens one request may produce (``anthropic`` only, where it is a required
            request parameter)
            一個請求最多可以產生多少輸出 token（只有 ``anthropic`` 類用到，那裡它是請求的必填參數）
    """

    model_config = ConfigDict(frozen=True, extra="allow")

    type: str = "openai"
    base_url: str | None = None
    api_key: SecretStr | None = None
    models: Any = ()
    safety_settings: Any = None
    audio_models: Any = ()
    audio_transport: str | None = None
    effort: Any = None
    max_tokens: Any = None


class Settings(BaseSettings):
    """The settings of the LLM service.

    LLM 服務的設定。

    Every field carries its own ``description``.

    每個欄位都有自己的 ``description``。
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # LLM_ENDPOINTS__<ID>__<欄位> → LLM_ENDPOINTS[<id>].<欄位>；LLMSVC_API_KEYS、LLMSVC_DEFAULT 同理。
        # 其他設定名不可含 "__"
        env_nested_delimiter="__",
    )

    # ====================================================================
    # 服務本身
    # ====================================================================
    LOG_LEVEL: str = Field(default="INFO", description="日誌層級：DEBUG, INFO, WARNING, ERROR, CRITICAL")
    LOG_FILE_PATH: str = Field(default="logs/llm-service.log", description="日誌檔路徑；留空則只輸出到終端機")
    LLMSVC_API_KEYS: dict[str, Any] | Any = Field(
        default_factory=dict,
        description=(
            "各應用的 key：LLMSVC_API_KEYS__<應用>__KEY / ENDPOINTS / AUDIT / ADMIN。"
            "ENDPOINTS 為 * 或端點 ID 的 JSON 陣列；沒有任何一把 key 時所有需要認證的請求都會被拒絕"
        ),
    )
    LLMSVC_DEFAULT: dict[str, Any] | Any = Field(
        default_factory=dict,
        description=(
            "預設模型的初始值：LLMSVC_DEFAULT__TEXT__ENDPOINT / MODEL / EFFORT / OMIT_EFFORT、"
            "LLMSVC_DEFAULT__AUDIO__ENDPOINT / MODEL。可以都不設；用 API 改過之後以狀態檔為準"
        ),
    )
    LLMSVC_STATE_DIR: str = Field(
        default="state",
        description="狀態目錄（預設模型的狀態檔放這裡）；容器內建議 /app/state 並掛到主機",
    )
    LLMSVC_CLI_CONCURRENCY: int = Field(
        default=0,
        description=(
            "命令列類端點（claude-code、antigravity）每個端點同時可以跑幾個生成；超過的排隊等。"
            "0 表示用預設值 2（每次呼叫是一個數百 MB 的行程）"
        ),
    )
    LLMSVC_HTTP_CONCURRENCY: int = Field(
        default=0,
        description="HTTP 類端點每個端點同時可以跑幾個生成；超過的排隊等。0 表示用預設值 8",
    )
    LLMSVC_MAX_AUDIO_BYTES: int = Field(
        default=20 * 1024 * 1024,
        description="帶音檔的請求裡，音檔最大可以多大（位元組）；超過回 413。預設 20 MB",
    )
    LLMSVC_ASYNC_RESULT_TTL_SECONDS: int = Field(
        default=3600,
        ge=60,
        description="非同步請求（mode=async）做完之後，結果在記憶體保留幾秒；過了就查不到。預設一小時",
    )
    LLMSVC_ASYNC_MAX_JOBS: int = Field(
        default=200,
        ge=1,
        description="最多同時保留幾個非同步請求（執行中與還沒過期的結果合計）；滿了之後新的非同步請求回 503",
    )

    # ====================================================================
    # 端點與白名單（鍵名沿用 FluencyTides 後端）
    # ====================================================================
    # 型別刻意寫成 dict[str, Any] | Any：dict 讓巢狀變數照常組成字典；| Any 讓頂層直接設值
    # （LLM_ENDPOINTS= / =foo / =[]）原樣通過、不讓 Settings() 失敗；格式錯誤交給 endpoints.py 逐一驗證後跳過
    LLM_ENDPOINTS: dict[str, Any] | Any = Field(
        default_factory=dict,
        description=(
            "自訂端點：LLM_ENDPOINTS__<ID>__TYPE / BASE_URL / API_KEY / MODELS / SAFETY_SETTINGS / "
            "AUDIO_MODELS / AUDIO_TRANSPORT / EFFORT / MAX_TOKENS"
        ),
    )
    LLM_CLAUDE_CODE_MODELS: Any = Field(
        default=(),
        description='claude-code 端點的白名單（JSON 陣列），每項為 "模型" 或 "模型@low|high"',
    )
    LLM_ANTIGRAVITY_MODELS: Any = Field(
        default=(),
        description='antigravity 端點的白名單（JSON 陣列），每項為 "基底名" 或 "基底名@low|high"',
    )

    # --- claude-code 端點 ---
    LLM_CLAUDE_CODE_CLI_PATH: str = Field(
        default="",
        description="claude 執行檔的絕對路徑；留空則自動探測（~/.local/bin → PATH → 桌面版路徑）",
    )
    LLM_CLAUDE_CODE_EFFORT: str = Field(
        default="high",
        description=(
            "請求沒給 effort 時 claude -p 用的推理力度，可用 low/medium/high/xhigh/max。"
            "CLI 對非法值會靜默回退，故由 ClaudeCodeLLMClient 於初始化時白名單驗證"
        ),
    )
    LLM_CLAUDE_CODE_WORKDIR: str = Field(
        default="",
        description="CLI 執行時的專用空工作目錄；留空則為服務根目錄下的 .claude_code_workdir",
    )
    LLM_CLAUDE_CODE_TIMEOUT_SECONDS: float = Field(
        default=900.0,
        description="單次 claude -p 呼叫的超時秒數（CLI 內建結構化重試最壞情況約 190 秒）",
    )
    LLM_CLAUDE_CODE_AUDIT_DIR: str = Field(
        default="logs/claude_code_audit",
        description="每次呼叫的 prompt/answer/meta 落盤目錄；留空則關閉審計",
    )
    LLM_CLAUDE_CODE_OAUTH_TOKEN: str = Field(
        default="",
        description=(
            "headless 環境（容器/伺服器）用的長效 OAuth token（由已登入機器執行 "
            "`claude setup-token` 產生）。留空＝桌機模式：剔除環境中的 "
            "CLAUDE_CODE_OAUTH_TOKEN、強制走落盤憑證；非空＝注入此值供 CLI 認證。"
            "token 等同訂閱憑證，務必只放在部署主機的 .env 並限制檔案權限"
        ),
    )

    # --- antigravity 端點 ---
    LLM_ANTIGRAVITY_CLI_PATH: str = Field(
        default="",
        description=(
            "agy 執行檔的絕對路徑；留空則自動探測"
            "（~/.local/bin → PATH → Windows 的 %LOCALAPPDATA%\\agy\\bin）"
        ),
    )
    LLM_ANTIGRAVITY_EFFORT: str = Field(
        default="high",
        description=(
            "請求沒給 effort 時 agy 用的推理力度，可用 low/medium/high/xhigh/max（agy 1.3.5）。"
            "由 AntigravityLLMClient 於初始化時白名單驗證"
        ),
    )
    LLM_ANTIGRAVITY_WORKDIR: str = Field(
        default="",
        description=(
            "CLI 執行時的專用空工作目錄；留空則為服務根目錄下的 .antigravity_workdir。"
            "必須與 claude-code 的分開：agy 在 workspace 內寫檔不需許可，"
            "留下的檔案會污染共用者依賴的空 cwd"
        ),
    )
    LLM_ANTIGRAVITY_TIMEOUT_SECONDS: float = Field(
        default=900.0,
        description=(
            "單次 agy 呼叫的超時秒數；--print-timeout 設為此值減 30 秒，讓 CLI 先以結構化錯誤結束。"
            "每次呼叫整體耗時實測 8–163 秒（模型本身只佔 2–4 秒），不宜調低"
        ),
    )
    LLM_ANTIGRAVITY_AUDIT_DIR: str = Field(
        default="logs/antigravity_audit",
        description="每次呼叫的 prompt/answer/meta 落盤目錄；留空則關閉審計",
    )
    LLM_ANTIGRAVITY_ISOLATE_HOME: bool = Field(
        default=True,
        description=(
            "是否把 agy 的 HOME / USERPROFILE 指向專用目錄（工作目錄旁的 *_home，"
            "每次呼叫累積一個會話檔、不自動清理）。"
            "agy 的 print 模式會讀 ~/.gemini/GEMINI.md 並把會話存在 ~/.gemini 下，"
            "隔離可避免使用者層級規則污染生成。Windows 實測憑證在系統 keyring、"
            "隔離後認證照常；若在其他平台隔離後無法認證，設為 false"
        ),
    )


settings = Settings()
