"""Application configuration management module.

應用程式配置管理模組。

Centralizes all environment variables via Pydantic V2 BaseSettings, covering
connection info for AnkiConnect, Cloudflare Access, MinIO, LLM, speech synthesis and
other external services.

使用 Pydantic V2 BaseSettings 集中管理所有環境變數，
涵蓋 AnkiConnect、Cloudflare Access、MinIO、LLM、語音合成
等外部服務的連線資訊。

Refactored from old/Anki/utils/config_manager.py with these improvements:
- Adopted Pydantic V2 syntax (SettingsConfigDict).
- Centralized env vars for all services (previously scattered per module).

重構自 old/Anki/utils/config_manager.py，改進：
- 使用 Pydantic V2 語法（SettingsConfigDict）。
- 集中管理所有服務的環境變數（舊版散落在各模組中）。

Design decisions:
- A global singleton ``settings`` is created when this module is imported,
  so a settings value that fails validation raises at import time.
- extra="ignore" tolerates undefined variables in .env, preventing crashes
  when new env vars are added before Settings is updated.

設計決策：
- 匯入本模組時即建立全域單例 ``settings``，因此設定值驗證失敗時會在 import 時拋出。
- extra="ignore" 允許 .env 中有未定義的環境變數，
  避免新增環境變數時因未同步更新 Settings 而崩潰。
"""

import logging
import sys
from types import FrameType
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class LLMEndpointSettings(BaseModel):
    """Raw, **unvalidated** settings for one custom LLM endpoint in ``.env`` (``LLM_ENDPOINTS__<ID>__<FIELD>``).

    ``.env`` 中一個自訂 LLM 端點的**未驗證**原始設定（``LLM_ENDPOINTS__<ID>__<欄位>``）。

    Deliberately not validated at all, down to the field types (``models`` / ``safety_settings`` are
    ``Any``: values from ``.env`` are raw strings, which pydantic-settings does not try to parse). A
    single bad endpoint must not stop the whole backend from starting: ``MODELS`` that is not JSON,
    ``SAFETY_SETTINGS`` that is not a boolean, and misspelled field names (collected into
    ``model_extra`` by ``extra="allow"``) are all checked when ``app/infrastructure/llm/endpoints.py``
    loads them, which skips that endpoint and logs an ERROR.

    這裡刻意不做任何驗證，連型別都原樣收下（``models`` / ``safety_settings`` 為
    ``Any``：從 ``.env`` 來的是原始字串，pydantic-settings 不會嘗試解析）。寫錯一個
    端點不該讓整個後端起不來——``MODELS`` 不是 JSON、``SAFETY_SETTINGS`` 不是布林、
    欄位名拼錯（``extra="allow"`` 收進 ``model_extra``），都在
    ``app/infrastructure/llm/endpoints.py`` 載入時檢查，跳過該端點並記 ERROR。

    Attributes:
        type: the endpoint type, ``openai`` (OpenAI-compatible) or ``gemini-native``
            ``openai``（OpenAI 相容）或 ``gemini-native``
        base_url: the OpenAI-compatible endpoint URL; not used by ``gemini-native``
            OpenAI 相容端點網址；``gemini-native`` 不使用
        api_key: the API key
            API 金鑰
        models: the whitelist, written in ``.env`` as a JSON array; each item is ``model`` or
            ``model@effort1|effort2``
            白名單，``.env`` 中寫成 JSON 陣列，每項為 ``模型`` 或 ``模型@effort1|effort2``
        safety_settings: whether to send ``safety_settings`` (``true`` / ``false``); when unset,
            endpoints whose ID is google / openai do not send it and the rest do. Only applies to the
            openai type.
            是否送 ``safety_settings``（``true`` / ``false``）；未設時 ID 為 google / openai 者不送、
            其餘送。只對 openai 類有效。
        audio_models: the whitelist of models that can listen to audio (capability routing's
            ``audio_llm``), as a JSON array without efforts
            能聽音檔的模型白名單（能力路由的 ``audio_llm``），JSON 陣列，不帶 effort
        audio_transport: how an openai-type endpoint receives audio: ``input_audio`` (default,
            OpenAI's audio input) or ``image_url`` (disguised as an image, for relays that accept
            only images)
            openai 類送音檔的方式：``input_audio``（預設，OpenAI 的音訊輸入）或 ``image_url``
            （偽裝成圖片，給只收圖片的中轉站）
    """

    model_config = ConfigDict(frozen=True, extra="allow")

    type: str = "openai"
    base_url: str | None = None
    api_key: SecretStr | None = None
    models: Any = ()
    safety_settings: Any = None
    audio_models: Any = ()
    audio_transport: str | None = None


class Settings(BaseSettings):
    """The FluencyTides application settings.

    FluencyTides 應用程式配置管理類別。

    Reads settings from the .env file and system environment variables via
    pydantic-settings, enforcing type and validation checks. Only the main
    fields are listed below; every field also carries its own ``description``.

    透過 pydantic-settings 從 .env 檔案與系統環境變數讀取設定，
    並強制進行型別與驗證檢查。下面只列出主要欄位；每個欄位另有自己的 ``description``。

    Attributes:
        PROJECT_NAME: the project name, used as the FastAPI title
            專案名稱，用於 FastAPI 的 title
        LOG_LEVEL: the system logging level
            系統日誌層級
        ANKI_CONNECT_URL: the full local AnkiConnect endpoint URL
            AnkiConnect 本地端點完整 URL
        ANKI_CONNECT_API_KEY: the AnkiConnect API key (optional)
            AnkiConnect API 金鑰（可選）
        CF_ACCESS_CLIENT_ID: the Cloudflare Access client ID (optional)
            Cloudflare Access Client ID（可選）
        CF_ACCESS_CLIENT_SECRET: the Cloudflare Access client secret (optional)
            Cloudflare Access Client Secret（可選）
        MINIO_HOST: the MinIO server host address
            MinIO 伺服器主機位址
        MINIO_PORT: the MinIO server port
            MinIO 伺服器埠號
        MINIO_ACCESS_KEY: the MinIO access key
            MinIO 存取金鑰
        MINIO_SECRET_KEY: the MinIO secret key
            MinIO 秘密金鑰
        MINIO_SECURE: whether to use HTTPS for MinIO connections
            是否使用 HTTPS 連線 MinIO
        MINIO_DEFAULT_BUCKET: the default MinIO bucket name
            MinIO 預設儲存桶名稱
        LLM_API_KEY: the OpenAI-compatible API key
            OpenAI 相容 API 金鑰
        LLM_BASE_URL: the OpenAI-compatible API base URL
            OpenAI 相容 API 端點 URL
        LLM_MODEL_NAME: the LLM model name
            LLM 模型名稱
        TTS_ENGINES: the speech engines, ``TTS_ENGINES__<ID>__<FIELD>``
            語音引擎，``TTS_ENGINES__<ID>__<欄位>``
        TTS_DEFAULT_VOICES: the starred voices of each language, ``TTS_DEFAULT_VOICES__<LANG>`` (the first is the
            default)
            各語言標星號的角色，``TTS_DEFAULT_VOICES__<語言>``（第一個是預設）
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # LLM_ENDPOINTS__<ID>__<欄位> → LLM_ENDPOINTS[<id>].<欄位>；巢狀欄位只有 LLM_ENDPOINTS、
        # TTS_ENGINES、TTS_DEFAULT_VOICES，其他設定不受影響。此後新增的設定名不可含 "__"
        env_nested_delimiter="__",
    )

    # ====================================================================
    # 應用程式基礎設定
    # ====================================================================
    PROJECT_NAME: str = "FluencyTides"
    LOG_LEVEL: str = Field(
        default="INFO",
        description="系統日誌層級：DEBUG, INFO, WARNING, ERROR, CRITICAL",
    )
    LOG_FILE_PATH: str = Field(
        default="logs/fluencytides.log",
        description="日誌儲存路徑，預設在 backend/logs 目錄下",
    )
    API_SECRET_KEY: str | None = Field(
        default=None,
        description="API 認證金鑰。若未設定或為空字串，則跳過認證（用於開發環境）。",
    )
    APP_TIMEZONE: str = Field(
        default="Asia/Tokyo",
        description=(
            "應用程式的「今天」用哪個時區（IANA 名稱，例如 Asia/Tokyo）：人脈卡的登錄日、失效日、"
            "互動日期等都依它算（app.core.clock）。與容器的 TZ 是兩回事：TZ 仍影響 log 的時間，"
            "以及還沒改用 clock 的地方（例如三語口說卡建卡時的 date.today()）。"
        ),
    )

    # ====================================================================
    # MySQL 語料庫設定（網站唯一的資料庫：卡片關聯、劇情、能力路由設定，以及建卡腳本的語料）
    # ====================================================================
    MYSQL_HOST: str = Field(
        default="127.0.0.1",
        description="MySQL 伺服器位址",
    )
    MYSQL_PORT: int = Field(
        default=3306,
        description="MySQL 伺服器埠號",
    )
    MYSQL_USER: str = Field(
        default="root",
        description="MySQL 使用者名稱",
    )
    MYSQL_PASSWORD: str = Field(
        default="",
        description="MySQL 密碼",
    )
    MYSQL_DATABASE: str = Field(
        default="fluencytides_corpus",
        description="MySQL 語料庫資料庫名稱",
    )

    # ====================================================================
    # Elasticsearch 設定 (NLP 檢索與語料庫)
    # ====================================================================
    ELASTICSEARCH_HOSTS: str = Field(
        default="http://localhost:9200",
        description="Elasticsearch 內部或主要連線位址",
    )
    ELASTICSEARCH_PUBLIC_URL: str | None = Field(
        default=None,
        description="Elasticsearch 外部公開位址 (優先用於本機測試腳本)",
    )
    ELASTICSEARCH_USERNAME: str = Field(
        default="elastic",
        description="Elasticsearch 帳號",
    )
    ELASTICSEARCH_PASSWORD: str = Field(
        default="",
        description="Elasticsearch 密碼",
    )

    # ====================================================================
    # 遊戲素材（建卡管線用；遊戲本身的設定在語料庫的 game_profiles）
    # ====================================================================
    GAME_ASSETS_ROOT: str = Field(
        default="",
        description=(
            "遊戲素材（語音、頭像）的根目錄。各遊戲的資料夾存在語料庫 game_profiles 的 "
            "voice_dir / avatar_dir（相對於這裡），例：<根目錄>/SabbatOfTheWitch/voices（根目錄是 build/story-assets/story）。"
            "只有在本機跑建卡管線時需要；正式機不跑管線，可以不設"
        ),
    )
    JP_OFFICIAL_ZH_GAMES: str = Field(
        default="SenrenBanka,SabbatOfTheWitch",
        description=(
            "子卡台詞翻譯改用官方繁體中文（game_lines.text_zh_hant）的遊戲（逗號分隔的 game_id）；"
            "預設千恋＊万花與魔女的夜宴兩款都開。"
            "列在這裡的遊戲，有官方中文的句子一律用官方中文，缺的才讓 LLM 翻；沒列的遊戲照舊全部由 LLM 翻。"
            "只有本機建卡腳本讀這個設定"
        ),
    )

    @property
    def official_zh_games(self) -> frozenset[str]:
        """The game ids in JP_OFFICIAL_ZH_GAMES, with blanks dropped; empty if unset.

        JP_OFFICIAL_ZH_GAMES 解析成的 game_id 集合，略過空白項；未設定時為空集合。
        """
        return frozenset(g.strip() for g in self.JP_OFFICIAL_ZH_GAMES.split(",") if g.strip())

    # ====================================================================
    # 口說卡的說話者頭像
    # ====================================================================
    AVATARS_DIR: str = Field(
        default="",
        description=(
            "說話者頭像的資料夾（TG 與網頁的頭像清單、TG 傳來的自訂照片都在這裡）。頭像是角色圖，有版權，"
            "不進版控，要自己放進去。留空時用 <backend>/data/avatars（容器裡是 /app/data/avatars，"
            "正式機把主機資料夾掛在這裡，不用設）；相對路徑從 backend 目錄算起。後端要能寫入（存 TG 的自訂照片）"
        ),
    )

    # ====================================================================
    # JP_VerbPair 卡片專屬設定
    # ====================================================================
    JP_VERB_PAIR_CONTEXT_PREV: int = Field(
        default=20,
        description="JP_VerbPair: 目標句往前抓取的對話句數",
    )
    JP_VERB_PAIR_CONTEXT_NEXT: int = Field(
        default=10,
        description="JP_VerbPair: 目標句往後抓取的對話句數",
    )
    JP_VERB_PAIR_ROOT_DECK: str = Field(
        default="日本語::自他動詞",
        description=(
            "自他動詞的根牌組。母卡與子卡放在 <根牌組>::<遊戲日文名稱>::Master／Context／Cloze 底下"
            "（遊戲名稱取自 game_profiles.title_ja_jp）"
        ),
    )
    JP_VERB_PAIR_MAX_CARDS_PER_VERB: int = Field(
        default=20,
        description="單一動詞（自動/他動分開計算）最多生成的子卡片數量",
    )
    JP_VERB_PAIR_FILTER_MOAN_SENTENCES: bool = Field(
        default=True,
        description=(
            "選句時過濾「純呻吟句」（擬態音節密度過高的 R18 台詞——動詞用法"
            "雖正確但教學價值低）。預設開啟；設 false 可保留這類句子"
        ),
    )

    # ====================================================================
    # JP_CoreVerb 卡片專屬設定
    # ====================================================================
    JP_CORE_VERB_CONTEXT_PREV: int = Field(
        default=20,
        description="JP_CoreVerb: 目標句往前抓取的對話句數",
    )
    JP_CORE_VERB_CONTEXT_NEXT: int = Field(
        default=10,
        description="JP_CoreVerb: 目標句往後抓取的對話句數",
    )
    JP_CORE_VERB_MAX_CARDS_PER_VERB: int = Field(
        default=15,
        description="單一核心動詞最多生成的子卡片數量（verb_search_config.json 可 per-verb 覆寫）",
    )
    JP_CORE_VERB_MAX_PER_CHAPTER: int = Field(
        default=2,
        description="同一章節最多取句數（避免語料集中於單一劇情段落）",
    )
    JP_CORE_VERB_FILTER_MOAN_SENTENCES: bool = Field(
        default=True,
        description=(
            "選句時過濾「純呻吟句」（與 JP_VERB_PAIR_FILTER_MOAN_SENTENCES "
            "同一套判定，兩專案各自開關）。預設開啟"
        ),
    )
    JP_CORE_VERB_MIN_SENTENCE_LENGTH: int = Field(
        default=8,
        description="目標句最短長度（字元數），過短的句子缺乏文脈價值",
    )
    JP_CORE_VERB_ROOT_DECK: str = Field(
        default="日本語::核心動詞",
        description=(
            "核心動詞的根牌組。母卡與子卡放在 <根牌組>::<遊戲日文名稱>::Master／Context／Cloze 底下"
            "（遊戲名稱取自 game_profiles.title_ja_jp）"
        ),
    )

    # ====================================================================
    # Speaking_Trilingual_Dark 卡片匯入設定
    # ====================================================================
    SPEAKING_TRILINGUAL_ROOT_DECK: str = Field(
        default="日常會話",
        description=(
            "三語口說卡的根牌組名稱。所有由 jsons/ 匯入的卡片都掛在此牌組之下，"
            "其後的階層由 JSON 的 deckName 與檔案相對路徑決定。改這一處即可整批搬家"
        ),
    )

    # ====================================================================
    # Speaking_Coach_Dark 卡片匯入設定
    # ====================================================================
    SPEAKING_COACH_ROOT_DECK: str = Field(
        default="封存::日本語::AI點評",
        description=(
            "單語口說卡（Speaking_Coach_Dark）的根牌組名稱。與三語卡各自獨立設定，"
            "因為兩者是不同的學習軌道，應能分別搬家而互不影響"
        ),
    )

    @property
    def mysql_async_url(self) -> str:
        """The async MySQL connection URL (using aiomysql, ``utf8mb4``).

        非同步 MySQL 連線字串（使用 aiomysql，``utf8mb4``）。
        """
        return (
            f"mysql+aiomysql://{self.MYSQL_USER}:{self.MYSQL_PASSWORD}"
            f"@{self.MYSQL_HOST}:{self.MYSQL_PORT}/{self.MYSQL_DATABASE}?charset=utf8mb4"
        )

    @field_validator("APP_TIMEZONE")
    @classmethod
    def check_timezone(cls, v: str) -> str:
        """Check that the time zone is an IANA name that ``ZoneInfo`` knows.

        檢查時區名稱是 IANA 的名稱（``ZoneInfo`` 認得）。

        A wrong name fails at startup instead of later when a date is calculated.

        寫錯時啟動就報錯，不要等到算日期才失敗。

        Args:
            v: the raw ``APP_TIMEZONE`` value
                原始的 ``APP_TIMEZONE`` 值

        Returns:
            the time zone name with surrounding whitespace removed
            去掉前後空白的時區名稱

        Raises:
            ValueError: if the time zone is unknown
                若不認得該時區
        """
        name = v.strip()
        try:
            ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError) as e:
            raise ValueError(f"APP_TIMEZONE 不是有效的時區名稱：{v!r}（例如 Asia/Tokyo）") from e
        return name

    # ====================================================================
    # AnkiConnect 設定
    # ====================================================================
    ANKI_MODELS_DIR: str = Field(
        default="app/anki_models",
        description="存放 Anki 模型 JSON 定義檔的相對路徑 (相對於 backend)",
    )
    ANKI_CONNECT_URL: str = Field(
        default="http://127.0.0.1:8765",
        description="AnkiConnect 本地端點完整 URL",
    )
    ANKI_CONNECT_API_KEY: str | None = Field(
        default=None,
        description="AnkiConnect API 金鑰（可選）",
    )

    # ====================================================================
    # Cloudflare Access 設定（用於遠端 AnkiConnect 穿透）
    # ====================================================================
    CF_ACCESS_CLIENT_ID: str | None = Field(
        default=None,
        description="Cloudflare Access Client ID",
    )
    CF_ACCESS_CLIENT_SECRET: str | None = Field(
        default=None,
        description="Cloudflare Access Client Secret",
    )

    # ====================================================================
    # MinIO 物件存儲設定
    # ====================================================================
    MINIO_HOST: str = Field(
        default="127.0.0.1",
        description="MinIO 伺服器主機位址",
    )
    MINIO_PORT: str = Field(
        default="9000",
        description="MinIO 伺服器埠號",
    )
    MINIO_ACCESS_KEY: str = Field(
        default="minioadmin",
        description="MinIO 存取金鑰",
    )
    MINIO_SECRET_KEY: str = Field(
        default="minioadmin",
        description="MinIO 秘密金鑰",
    )
    MINIO_SECURE: bool = Field(
        default=False,
        description="是否使用 HTTPS 連線 MinIO",
    )
    MINIO_DEFAULT_BUCKET: str = Field(
        default="fluencytides-media",
        description="MinIO 預設儲存桶名稱，用於存放媒體檔案",
    )

    # ====================================================================
    # 自訂筆記來源標籤設定
    # ====================================================================
    NOTE_SOURCE_TAGS: str = Field(
        default="",
        description="自訂的筆記來源標籤（逗號分隔），例如 '仕事,GRAVITY,HelloTalk'",
    )

    @property
    def note_source_tags_list(self) -> list[str]:
        """The tags in NOTE_SOURCE_TAGS as a list, with blanks dropped; empty if unset.

        NOTE_SOURCE_TAGS 解析成的字串串列，略過空白項；未設定時為空串列。
        """
        if not self.NOTE_SOURCE_TAGS:
            return []
        return [tag.strip() for tag in self.NOTE_SOURCE_TAGS.split(",") if tag.strip()]

    # ====================================================================
    # Telegram Bot 設定 (Phase 3)
    # ====================================================================
    TG_BOT_TOKEN: str | None = Field(
        default=None,
        description="Telegram Bot Token (向 @BotFather 取得)",
    )
    TG_BOT_USERNAME: str = Field(
        default="",
        description="Telegram Bot 使用者名稱 (例如: Jacky917_bot)，用於生成 Deep Link",
    )
    TG_ADMIN_CHAT_ID: int | None = Field(
        default=None,
        description="管理員的 Telegram Chat ID，用於接收系統未預期崩潰通知",
    )
    TG_ALLOWED_USER_IDS: str = Field(
        default="",
        description="允許使用的 User ID 列表 (逗號分隔)，例如 '12345,67890'",
    )
    TG_WEBHOOK_DOMAIN: str | None = Field(
        default=None,
        description="生產環境 Webhook 網域名稱 (例如: https://your-domain.com)。若留空則預設使用 Long Polling",
    )
    TG_WEBHOOK_PATH: str = Field(
        default="/api/webhook",
        description="Webhook 接收路徑",
    )
    TG_WEBHOOK_SECRET: str | None = Field(
        default=None,
        description=(
            "Webhook 密鑰，用於驗證來自 Telegram 的請求，會在 setWebhook 時帶上。"
            "留空時每次啟動自動產生隨機密鑰（Webhook 一律驗證）。"
        ),
    )
    TG_STATE_EXPIRE_MINUTES: int = Field(
        default=10,
        description="Telegram 使用者狀態過期時間（分鐘）",
    )

    @property
    def tg_webhook_url(self) -> str | None:
        """The full webhook URL built from DOMAIN and PATH; ``None`` if DOMAIN is unset.

        根據 DOMAIN 與 PATH 組裝的完整 Webhook URL；DOMAIN 未設定時為 ``None``。
        """
        if not self.TG_WEBHOOK_DOMAIN:
            return None
        domain = self.TG_WEBHOOK_DOMAIN.rstrip("/")
        path = self.TG_WEBHOOK_PATH.lstrip("/")
        return f"{domain}/{path}"

    @property
    def tg_allowed_users(self) -> set[int]:
        """The allowed user IDs in TG_ALLOWED_USER_IDS, as a set of integers.

        TG_ALLOWED_USER_IDS 解析成的整數集合。

        Empty for an empty string; also empty (with an error logged) if any item is not an integer.

        空字串時為空集合；任何一項不是整數時也是空集合（並記錄錯誤）。
        """
        if not self.TG_ALLOWED_USER_IDS:
            return set()
        try:
            return {
                int(uid.strip())
                for uid in self.TG_ALLOWED_USER_IDS.split(",")
                if uid.strip()
            }
        except ValueError:
            logging.getLogger(__name__).error(
                "解析 TG_ALLOWED_USER_IDS 失敗，請確保為逗號分隔的整數。"
            )
            return set()

    # ====================================================================
    # LLM（文字生成）設定：OpenAI 相容端點與各 provider 共用
    # ====================================================================
    LLM_API_KEY: str | None = Field(
        default=None,
        description="OpenAI 相容 API 金鑰（例如 Gemini API Key）；gemini-native 也用這把",
    )
    LLM_BASE_URL: str | None = Field(
        default=None,
        description="OpenAI 相容 API 端點 URL",
    )
    LLM_MODEL_NAME: str = Field(
        default="gemini-2.0-flash",
        description="LLM 預設模型名稱",
    )
    LLM_PROVIDER: str = Field(
        default="google",
        description=(
            "LLM 服務商名稱：google / openai / 其他中轉名走 OpenAI 相容端點；"
            "claude-code / antigravity / gemini-native 走各自的客戶端（anthropic 目前為佔位，設定即報錯）"
            "（非 google / openai 則會自動在產出結果冠上服務商前綴）"
        ),
    )
    LLM_PARSE_BATCH_SIZE: int = Field(
        default=20,
        description="LLM 進行劇本批次解析時，一次抓取的台詞數量 (預設 20 句)",
    )

    # --- 多端點與白名單（模型路由計畫 llm_model_routing_FEAT_2026-10-15.md D5）---
    # 上方 LLM_PROVIDER / LLM_BASE_URL / LLM_API_KEY / LLM_MODEL_NAME 那組仍是
    # 「.env 那一層」的預設，並自動合成為一個端點；要讓管理介面能選 .env 預設
    # 以外的端點或模型時才需要這裡。三個欄位都原樣收下，格式錯誤由
    # app/infrastructure/llm/endpoints.py 載入時記 ERROR，不會讓後端起不來。
    # 型別刻意寫成 dict[str, Any] | Any：dict 讓巢狀變數照常組成字典；| Any 讓頂層
    # 直接設值（LLM_ENDPOINTS= / =foo / =[]）原樣通過、不讓 Settings() 失敗；值也是
    # Any，LLM_ENDPOINTS__FOO=bar 這類結構錯誤同樣交給 endpoints.py 逐一驗證後跳過
    LLM_ENDPOINTS: dict[str, Any] | Any = Field(
        default_factory=dict,
        description="自訂端點：LLM_ENDPOINTS__<ID>__TYPE / BASE_URL / API_KEY / MODELS / SAFETY_SETTINGS",
    )
    LLM_CLAUDE_CODE_MODELS: Any = Field(
        default=(),
        description='claude-code 端點的白名單（JSON 陣列），每項為 "模型" 或 "模型@low|high"',
    )
    LLM_ANTIGRAVITY_MODELS: Any = Field(
        default=(),
        description='antigravity 端點的白名單（JSON 陣列），每項為 "基底名" 或 "基底名@low|high"',
    )

    # --- claude-code provider 專屬設定 ---
    # 僅在 LLM_PROVIDER=claude-code 時生效；其他 provider 完全不讀取這些值。
    LLM_CLAUDE_CODE_CLI_PATH: str = Field(
        default="",
        description="claude 執行檔的絕對路徑；留空則自動探測（~/.local/bin → PATH → 桌面版路徑）",
    )
    LLM_CLAUDE_CODE_EFFORT: str = Field(
        default="high",
        description=(
            "claude -p 的推理力度，可用 low/medium/high/xhigh/max。"
            "注意 CLI 對非法值會靜默回退，故由 ClaudeCodeLLMClient 於初始化時白名單驗證"
        ),
    )
    LLM_CLAUDE_CODE_WORKDIR: str = Field(
        default="",
        description="CLI 執行時的專用空工作目錄；留空則為 backend/.claude_code_workdir",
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

    # --- antigravity provider 專屬設定 ---
    # 僅在 LLM_PROVIDER=antigravity 時生效；其他 provider 完全不讀取這些值。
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
            "agy 的推理力度，可用 low/medium/high/xhigh/max（agy 1.3.5）。"
            "由 AntigravityLLMClient 於初始化時白名單驗證"
        ),
    )
    LLM_ANTIGRAVITY_WORKDIR: str = Field(
        default="",
        description=(
            "CLI 執行時的專用空工作目錄；留空則為 backend/.antigravity_workdir。"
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

    AUDIO_API_KEY: str | None = Field(
        default=None,
        description="語音處理專用的 API 金鑰（Gemini Native 或 OpenAI 相容皆共用此金鑰）",
    )
    AUDIO_BASE_URL: str | None = Field(
        default=None,
        description="語音處理專用的 API 端點 URL (僅 OpenAI 相容 API 或代理需要)",
    )
    AUDIO_MODEL_NAME: str = Field(
        default="gemini-2.5-flash",
        description="語音評估模型名稱 (Gemini 或 OpenAI 共用)；能力路由 audio_llm 的 .env 預設",
    )
    AUDIO_MODELS: Any = Field(
        default=(),
        description=(
            '內建 audio 端點（由 AUDIO_* 合成）可選的音訊模型白名單（JSON 陣列，例如 ["gemini-3.5-flash"]）；'
            "AUDIO_MODEL_NAME 一律加入。這些模型也可當 audio 端點的文字模型（stt_llm 評分、建卡）"
        ),
    )

    # ====================================================================
    # Audio Evaluator 語音評分設定 (Strategy Pattern)
    # ====================================================================
    AUDIO_EVALUATOR_PROVIDER: str = Field(
        default="gemini_native",
        description=(
            "語音評分器的供應商選擇。"
            "可選值: 'gemini_native' (Google 原生 SDK)、'openai' (OpenAI 相容 API)、"
            "'proxy' (第三方中轉)、'stt_diff' (本地 Whisper + difflib 零成本比對)、"
            "'stt_llm' (本地 Whisper + 純文字 LLM 低成本評分)。"
            "策略模式允許在不修改業務邏輯的前提下切換供應商。"
            "能力路由 audio_eval 的 .env 預設：gemini_native / openai / proxy 對應策略 listen，"
            "其餘照名；也決定內建 audio 端點的類型（見 endpoints.py）"
        ),
    )

    # ====================================================================
    # STT (自架 Whisper / Speaches) 設定
    # ====================================================================
    STT_SERVER_URL: str | None = Field(
        default=None,
        description="自架 Speaches/Whisper 的 OpenAI 相容端點 (含 /v1)",
    )
    STT_MODEL_NAME: str = Field(
        default="Systran/faster-whisper-large-v3",
        description="faster-whisper 模型 ID；能力路由 stt 的 .env 預設",
    )
    STT_MODELS: Any = Field(
        default=(),
        description="whisper 可選的模型白名單（JSON 陣列）；STT_MODEL_NAME 一律加入",
    )
    STT_API_KEY: str = Field(
        default="speaches",
        description="自架 STT 服務金鑰 (OpenAI SDK 要求非空即可)",
    )
    STT_LLM_MODEL_NAME: str = Field(
        default="gemini-2.5-flash",
        description=(
            "stt_llm 模式專用的純文字評分模型 (與多模態 AUDIO_MODEL_NAME 脫鉤)；"
            "錄音評分（語音用途與語音全域 *voice）的 llm 能力在 .env 那一層用 audio 端點加上這個模型"
        ),
    )

    # ====================================================================
    # AI 語音（TTS）：計畫書 tts_voicepeak_FEAT_2026-12-02.md §4.1
    # ====================================================================
    # 型別比照 LLM_ENDPOINTS 寫成 dict[str, Any] | Any：巢狀變數照常組成字典，格式錯誤交給
    # app/infrastructure/tts/registry.py 逐組驗證後停用那一組，不讓 Settings() 失敗
    TTS_ENGINES: dict[str, Any] | Any = Field(
        default_factory=dict,
        description=(
            "語音引擎：TTS_ENGINES__<ID>__<欄位>；TYPE 不寫時等於 ID（對應 app/infrastructure/tts/engines/<TYPE>.py）。"
            "VOICEPEAK：TTS_ENGINES__VOICEPEAK__BASE_URL / TIMEOUT / SPEED / LANGUAGES / ENABLED"
        ),
    )
    TTS_DEFAULT_VOICES: dict[str, Any] | Any = Field(
        default_factory=dict,
        description=(
            "各語言標星號的角色：TTS_DEFAULT_VOICES__<ZH|JA|EN>=<引擎 ID>:<角色 ID>[,…]，例如 voicepeak:maki,voicepeak:kou；"
            "第一個是預先選好的預設角色，標星號的排在沒標的右邊"
        ),
    )

    # ====================================================================
    # Scripts 內部與遠端測試腳本設定
    # ====================================================================
    SCRIPTS_API_BASE_URL: str = Field(
        default="http://127.0.0.1:8000",
        description="Scripts 呼叫 FastAPI 的基礎 URL。若是遠端測試，請填寫含 Cloudflare Access 的完整網域",
    )

    def setup_logging(self) -> None:
        """Configure global logging.

        設定全域日誌 (Global Logging)。

        Uses a Loguru InterceptHandler to take over the standard logging
        module, logging to stdout and to ``LOG_FILE_PATH`` (rotated at 10 MB,
        kept for 30 days, compressed).

        使用 Loguru InterceptHandler 接管標準 logging，輸出到 stdout 與
        ``LOG_FILE_PATH``（10 MB 輪轉、保留 30 天、壓縮）。
        """
        # loguru 保持惰性 import：模組載入期不需要它
        from loguru import logger

        class InterceptHandler(logging.Handler):
            """A handler that intercepts standard logging records and routes them to Loguru.

            攔截標準 logging 訊息並導向 Loguru 的 handler。
            """
            def emit(self, record: logging.LogRecord) -> None:
                # A record whose message cannot be built (a format string that does not match its arguments) must
                # not raise into the code that logged it: report it the standard way and drop the record.
                # 訊息組不出來的紀錄（格式字串和參數對不上）不能把錯誤拋進呼叫 log 的程式：照標準做法回報後丟掉。
                try:
                    message = record.getMessage()
                except Exception:  # noqa: BLE001 - 和內建 handler 一樣交給 handleError
                    self.handleError(record)
                    return

                # 標準層級回名稱，自訂層級（loguru 不認識）回數值
                level: str | int
                try:
                    level = logger.level(record.levelname).name
                except ValueError:
                    level = record.levelno

                frame: FrameType | None = logging.currentframe()
                depth = 2
                while frame and frame.f_code.co_filename == logging.__file__:
                    frame = frame.f_back
                    depth += 1

                logger.opt(depth=depth, exception=record.exc_info).log(level, message)

        # 1. 移除 loguru 預設的 handler (預設是 stderr)
        logger.remove()

        # 2. 依照設定層級添加新的 stdout handler (輸出到終端機)
        level: str = self.LOG_LEVEL.upper()
        log_format = (
            "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
            "<level>{level: <8}</level> | "
            "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - "
            "<level>{message}</level>"
        )
        # diagnose=False on every sink: loguru's default prints the value of each variable under the traceback
        # lines, and those values hold secrets. For example, when a Bot API request fails, aiogram's local
        # ``url`` is the full URL with the bot token, and client objects hold API keys.
        # 每個 sink 都設 diagnose=False：loguru 預設會在 traceback 每一行下面印出變數的值，而這些值裡有機密。
        # 例如 Bot API 請求失敗時，aiogram 的區域變數 ``url`` 就是含 bot token 的完整網址；客戶端物件裡有 API 金鑰。
        logger.add(sys.stdout, level=level, format=log_format, diagnose=False)

        # 3. 新增 File Handler (輸出到檔案，自動輪轉與壓縮)
        logger.add(
            self.LOG_FILE_PATH,
            level=level,           # 檔案記錄的最低層級
            format=log_format,     # 檔案內的格式
            rotation="10 MB",      # 當檔案達到 10MB 時，自動建立新檔案 (也支援 "1 day" 每天輪轉)
            retention="30 days",   # 最多保留 30 天的日誌
            compression="zip",     # 舊的日誌自動壓縮成 .zip 節省空間
            enqueue=True,          # 在異步環境中保證執行緒安全 (重要!)
            encoding="utf-8",
            diagnose=False,
        )

        # 4. 將標準 logging 導向 Loguru
        logging.basicConfig(handlers=[InterceptHandler()], level=0, force=True)

        # 4. 對於一些雜訊較多的套件 (例如 uvicorn, fastapi, httpx)，替換它們的 handlers
        for logger_name in logging.root.manager.loggerDict.keys():
            mod_logger = logging.getLogger(logger_name)
            # 保持它們自己的 level 控制，但修改 handler
            mod_logger.handlers = [InterceptHandler(level=0)]
            mod_logger.propagate = False

        logger.info("系統日誌 (Loguru Intercept) 初始化完成，層級: {}", self.LOG_LEVEL)


# 預設提供一個全域實例
settings = Settings()
