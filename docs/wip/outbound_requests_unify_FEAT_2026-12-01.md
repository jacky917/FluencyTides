# FEAT：對外請求統一底層——共用重試、失敗類型與錯誤代碼

| 欄位 | 內容 |
|---|---|
| **創建日期** | 2026-12-01 |
| **性質** | 底層重構＋行為修正（不改卡片；API 的錯誤回應多兩個欄位） |
| **狀態** | 🚧 §9 已確認（2026-12-01，全部照建議）；P0 已合併（PR #79）；P1～P6 與收尾審查做完（2026-12-02），在整合分支 `v2`，還沒合回 `main` |
| **分支** | P0：`fix/outbound-p0-small-fixes`（PR #79，已合併）；P1～P6：`feat/outbound-unify`，已併入 `v2`。`v2` 是這個大版本的整合分支：LLM 拆成獨立服務的工作也合進 `v2`，功能全部確認完才從 `v2` 合回 `main` |
| **程式碼基準** | `origin/main` `5db90b7` |
| **取代** | 同日的 `llm_retry_unify_FIX`（重試計畫書）與 `outbound_requests_AUDIT`（調查報告）。兩份的內容都重新審過、併進這一份，舊檔已刪 |
| **後續** | AI 語音（TTS）引擎、把 LLM 切成獨立服務，都建立在這一份完成之後（§8） |

---

## 1. 目標

1. **所有對外請求走同一個底層**：重試、逾時、退避、log、失敗時拋什麼錯，只有一份實作。
2. **只重試值得重試的錯誤**，而且整條路上只有一層在重試。
3. **完整的錯誤代碼**：每個對外服務的每一種失敗都有固定的代碼，網頁、TG、腳本看代碼就知道怎麼反應，不再比對訊息字串。
4. **加一個新服務只要寫「怎麼呼叫」和「怎麼分類錯誤」**，其餘沿用（§7）。

### 不做的事

- **不換掉各 SDK 自己的連線方式**。OpenAI、google-genai、aiogram、minio-py、SQLAlchemy 各有自己的連線池與傳輸；「統一底層」統一的是每個請求都經過的那一層（§4.1），不是把它們改寫成同一個 HTTP 客戶端。自己手寫 HTTP 的客戶端（AnkiConnect、告警、之後的 VoicePeak）則共用同一個 httpx 設定（§4.7）。
- 不改「內容不合格」的重試（空內容、壞 JSON、拒答、CLI 的修復重試）。那是另一層，留在原處。
- 不新增 `.env` 設定：各服務的重試參數寫在程式裡（§4.9）。
- 不做用量或費用限制。

---

## 2. 審查結果

這一節是整份重新審過的結果。標「讀過」的是我直接讀程式碼確認的；標「讀過函式庫」的另外對過已安裝套件的原始碼（openai 2.44.0、httpx 0.28.1／httpcore 1.0.9、google-genai 2.10.0、aiogram 3.29.0、minio 7.2.20、aiomysql 0.3.2）。沒有任何一項是實際斷網重現的。

### 2.1 對外請求總表

| # | 目標 | 位置 | 傳輸 | 單次逾時 | 自己的重試 | 函式庫內建的重試 | 拋出的錯誤 |
|---|---|---|---|---|---|---|---|
| 1 | AnkiConnect（前面可有 Cloudflare Access） | `infrastructure/anki/client.py:334`、`:422` | httpx | 30 秒；`sync` 60 秒 | 3 次嘗試、間隔 0.5 秒：`ConnectError` 與其他 `RequestError` | 傳輸層 `retries=3`（共 4 次），只管建立連線 | `AnkiConnectError`／`AnkiConnectTimeoutError`／`AnkiActionError`，代碼都是 `ANKI_SERVICE_ERROR` |
| 2 | OpenAI 相容 LLM（中轉站、Google 相容端點） | `llm/client.py:180`、`:279` | AsyncOpenAI | 120 秒 | 3 次嘗試、固定 2 秒，所有 SDK 錯誤都重試 | **開著**：預設 2 次重試（共 3 次） | `LLMServiceError`、`LLMQuotaError`（只有 `RateLimitError`） |
| 3 | Gemini 原生 LLM | `llm/gemini_native_client.py:467` | google-genai（裝了 aiohttp 就走 aiohttp） | 120 秒 | `_retry_transient` 3 次嘗試、1 秒起加倍；只認 5xx 與連線／逾時類 | tenacity 關閉；aiohttp 路徑對連線錯誤另有一次關不掉的重試（先等 1～10 秒） | `LLMQuotaError`（429，不重試）、`LLMServiceError`（附設定提示） |
| 4 | claude-code／antigravity CLI | `llm/cli_base.py:504`、`:602` | 子程序 | 900 秒 | 2～3 次、帶錯誤回饋；暫時性失敗退避 10、30 秒 | — | `LLMQuotaError`、`LLMServiceUnavailableError`、`LLMRetryExhaustedError`、`LLMServiceError`（未登入、模型錯、逾時） |
| 5 | 錄音評分：Gemini | `audio_evaluator/gemini_client.py:168` | google-genai | 90 秒 | 3 次嘗試；用 `"503" in str(e)` 等字串判斷 | 同 3 | 只有 `LLMServiceError`；非 `APIError` 的傳輸錯誤**沒有攔** |
| 6 | 錄音評分：OpenAI、中轉站 | `audio_evaluator/openai_client.py:192`、`proxy_client.py:194` | AsyncOpenAI | 整體 90 秒 | 無 | **開著**，在 90 秒內默默重試 | `LLMServiceError` |
| 7 | Whisper STT（區網） | `stt/whisper_client.py:172` | AsyncOpenAI | 整體 60 秒 | 無 | **開著** | `STTServiceError` |
| 8 | Telegram 崩潰告警 | `bot/alerts.py:60` | httpx 一次性 | 5 秒 | 無 | 無 | 不拋，只記 log |
| 9 | Telegram Bot API | `bot/dispatcher.py:106` | aiogram（aiohttp） | 60 秒 | 無 | 輪詢模式自己無限重試；其餘沒有 | aiogram 的例外，各 handler 自己接 |
| 10 | MinIO | `infrastructure/storage/minio_client.py:180` | minio-py（urllib3，經 `to_thread`） | 連線與讀取各 5 分鐘 | 無 | 5 次、退避 0.2 秒、只認 500／502／503／504 | 只有 `S3Error` 包成 `MinioStorageError`，網路錯誤原樣拋 |
| 11 | MySQL | `infrastructure/database/corpus_database.py:47` | aiomysql | **沒有連線逾時**（預設 `None`） | 無 | `pool_pre_ping` 重連 | SQLAlchemy 的例外；路由讀取失敗時退回 `.env` |
| 12 | Elasticsearch | `infrastructure/database/elasticsearch_client.py:44` | AsyncElasticsearch | 30 秒 | 無 | 函式庫預設 | 原樣拋；**`app/` 沒有任何地方用它，只有腳本用** |

還沒有網路請求的：`llm/anthropic_client.py`（一律拋「尚未實作」）、`infrastructure/voice/voicepeak_runner.py`（沒有任何地方呼叫；2026-12-02 已由 AI 語音的 `infrastructure/tts/` 取代並刪除，見 `tts_voicepeak_FEAT_2026-12-02.md`）。

### 2.2 重試疊了幾層

重試不只在客戶端裡。把整條路徑上的每一層乘起來：

| 路徑 | 各層 | 最壞情況 |
|---|---|---|
| 網頁／TG 生成 → OpenAI 相容端點，遇到連線錯誤、逾時、429、5xx | 自己 3 × SDK 3 | 9 次請求；逾時時約 18 分鐘才報錯 |
| 生成腳本 → 後端 → OpenAI 相容端點 | 腳本 tenacity 3（`backend_api_client.py:34`，502／503／504 都重試）× 自己 3 × SDK 3 | **27 次請求**。額度用完（也是 502）同樣會被腳本重試 3 次，之後才輪到腳本的「暫停 60 秒」 |
| 任何呼叫 → AnkiConnect，Anki 沒開（連線被拒） | 自己 3 × 傳輸層 4 | 12 次連線，約 5.5 秒才報錯 |
| 網頁查詢 → AnkiConnect，Anki 沒開 | react-query 重試 1 次（`apiError.ts:111`，5xx 就重試）× 12 | 24 次連線 |
| 任何呼叫 → AnkiConnect，主機或網路不通（連線逾時） | 傳輸層 4（自己的迴圈不重試這種） | 4 × 30 秒 ≈ 2 分鐘才報「連不上」；`sync` 是 4 × 60 秒。程式裡的註解寫「不重試，因為每次都可能等滿整個逾時」，實際上傳輸層已經重試了 |
| TG 錄音評分 → OpenAI／中轉站／Whisper | SDK 3 | 90（或 60）秒內重試，log 沒有任何紀錄 |

### 2.3 錯誤是怎麼分類的

| 做法 | 用在哪 |
|---|---|
| 依例外類別或狀態碼（好的做法） | Gemini 原生（`_is_transient`、`error.code`）、AnkiConnect 的三個類別、`person_profile.py:2511`、儀表板 |
| 比對例外訊息的字串 | 錄音評分 Gemini 的重試判斷（`gemini_client.py:198`）、TG 錄音評分回什麼訊息（`voice.py:414`）、TG 同步衝突的提示（`note_service.py:1241`）、兩支生成腳本（`"429"`、`"Quota"`、跳句字串） |
| 比對 CLI 輸出的字串 | 兩個 CLI 客戶端。CLI 沒有結構化的錯誤，只能這樣；但結果已經轉成例外類別 |
| 完全不分 | OpenAI 相容客戶端（什麼都重試）、錄音評分 OpenAI／中轉站、Whisper |

### 2.4 錯誤代碼現況

- 機制已經有了：`FluencyTidesError` 帶 `error_code` 與 `status_code`，全域 handler（`main.py:282`）轉成 `{error_code, message, details}`。`app/` 裡約 80 個代碼。
- **業務錯誤分得細，前端也真的在用**：草稿、重複、關係圖、劇情、提示詞模板都有前端依代碼分支的地方。
- **對外服務的錯誤很粗**：

  | 服務 | 現有代碼 | 分不出來的事 |
  |---|---|---|
  | AnkiConnect | `ANKI_SERVICE_ERROR` 一個 | Anki 沒開、Anki 卡住、Anki 拒絕這個動作 |
  | LLM | `LLM_SERVICE_ERROR`、`LLM_QUOTA`、`LLM_REFUSAL`、`LLM_RETRY_EXHAUSTED`、`LLM_SERVICE_UNAVAILABLE` | 連不上、逾時、金鑰錯、模型名錯，全部是 `LLM_SERVICE_ERROR` |
  | STT | `STT_SERVICE_ERROR` 一個 | 服務沒開、模型沒裝 |
  | 儲存 | `STORAGE_SERVICE_ERROR` 一個 | — |

- HTTP 狀態碼幾乎都是 502（評分器建不出來是 503）。
- **誰在看這些對外服務的代碼**（全部搜過 `backend/app`、`backend/tests`、`backend/scripts`、`frontend/src`）：

  | 代碼 | 程式裡的使用者 |
  |---|---|
  | `ANKI_SERVICE_ERROR` | 只有測試（4 處斷言）和 `api/cards.py` 的文件字串 |
  | `LLM_SERVICE_ERROR`、`LLM_SERVICE_UNAVAILABLE`、`LLM_QUOTA`、`LLM_REFUSAL`、`LLM_RETRY_EXHAUSTED` | 只有測試；建卡草稿會把代碼原樣存進草稿給網頁顯示（`create_session.py:349`），網頁不依它分支 |
  | `STT_SERVICE_ERROR`、`STORAGE_SERVICE_ERROR`、`AUDIO_EVALUATOR_UNAVAILABLE` | 沒有 |

  前端對這類錯誤只看 HTTP 狀態碼：5xx 就重試查詢（`apiError.ts:111`）、把 5xx 當「結果未知」（`useNoteAction.ts:57`、`serverDraft.ts:143`）、用「是不是 502」猜是不是 LLM 的錯（`PersonTopicsDialog.tsx:29`）。腳本看 HTTP 狀態碼與訊息字串。所以**改這些代碼的名字不會弄壞任何現有的分支，只要更新測試**。

### 2.5 問題清單

| # | 問題 | 位置 | 確認 |
|---|---|---|---|
| F1 | OpenAI SDK 內建重試沒關，和自己的迴圈疊乘（§2.2） | `llm/client.py:180`、`audio_evaluator/openai_client.py:104`、`proxy_client.py:90`、`stt/whisper_client.py:88` | 讀過函式庫 |
| F2 | OpenAI 相容客戶端連 401／400／404 也重試 3 次 | `llm/client.py:294` | 讀過 |
| F3 | 生成腳本把所有 502 都重試 3 次，包括額度用完和拒答，和後端的重試再疊一層 | `scripts/.../pipeline_components/backend_api_client.py:34` | 讀過 |
| F4 | 前端查詢遇到 5xx 一律再試一次，不管後端是不是已經重試到放棄 | `frontend/src/lib/apiError.ts:111` | 讀過 |
| F5 | AnkiConnect 傳輸層 `retries=3` 的註解說會重試 `ReadError`，實際只重試建立連線；和自己的迴圈疊成 12 次；連線逾時被重試成約 2 分鐘 | `anki/client.py:331-339`、`:433` | 讀過函式庫 |
| F6 | AnkiConnect 在 `ReadError` 等錯誤時不分動作一律重送，`addNote` 這種動作可能其實已經執行，重送後 Anki 回「重複」，結果是卡建好了卻報失敗 | `anki/client.py:461` | 讀過；沒有重現 |
| F7 | AnkiConnect 的回應不是 JSON（例如 Cloudflare 回了頁面）時，解析錯誤沒有包起來，變成 500 | `anki/client.py:472` | 讀過 |
| F8 | 錄音評分 Gemini 用字串判斷要不要重試；429 不是 `LLMQuotaError`；連線類錯誤沒有攔，原樣漏出 | `audio_evaluator/gemini_client.py:189-208` | 讀過 |
| F9 | TG 錄音評分用字串決定回「服務忙碌」還是「額度用完」 | `bot/handlers/voice.py:414` | 讀過 |
| F10 | 對外服務的錯誤代碼太粗（§2.4） | `core/exceptions/infrastructure.py` | 讀過 |
| F11 | 啟動時呼叫 Telegram（綁 webhook、查 webhook、清 webhook）沒有保護，Telegram 連不上後端就起不來 | `main.py:194-208`、`api/webhook.py:56-58` | 讀過 |
| F12 | MySQL 沒有連線逾時；讀路由設定失敗時不快取，資料庫掛掉期間每一次生成都重新連一次 | `corpus_database.py:47`、`llm/routing.py:859` | 讀過函式庫 |

**獨立的小問題**（和統一無關，各自幾行就能修）：

| # | 問題 | 位置 | 嚴重度 |
|---|---|---|---|
| A | bot token 會寫進 log，有三條路：① httpx 自己會以 INFO 記每個請求的完整網址，網址裡有 bot token，所以 `LOG_LEVEL` 是 INFO（預設）或更低時，**每送一次告警、只要有收到回應就寫一次，成功的也算**（P0 實作時實測確認）；② 送失敗時把例外印進 log，httpx 的狀態碼錯誤訊息同樣含完整網址；③ 帶 traceback 的 log 會印出區域變數的值，Bot API 請求失敗時其中有含 token 的網址（P0 審查時發現） | `bot/alerts.py:52`、`:66`、`core/config.py` 的 `setup_logging` | 🔴 憑證寫進 log |
| B | TG 用 `"衝突" in str(exc) or "背景同步" in str(exc)` 判斷同步衝突。「背景同步」在 `app/` 裡沒有任何地方產生；status 2／3／4 的全量同步訊息也不含「衝突」。所以大多數情況回的是一般訊息，沒有「請到電腦版手動同步」的提示。應該看 `exc.sync_issue` | `services/note_service.py:1241` | 🟡 |
| C | `ActionContractError` 一模一樣地定義了兩次 | `core/exceptions/services.py:556`、`:569` | 🟢 |
| D | `except AnkiConnectError` 永遠進不去，前一個 `except FluencyTidesError` 已經攔走；「請確認電腦版 Anki 已開啟」這句永遠不會出現 | `bot/handlers/fsm/vocabulary_fsm.py:160-167` | 🟢 |
| E | 腳本的後端客戶端設了逾時重試，但 `timeout=None`，永遠不會逾時 | `scripts/.../backend_api_client.py:80` | 🟢 |

### 2.6 和上一版調查不一樣的地方

| 上一版說的 | 重新審查後 |
|---|---|
| MinIO 的網路錯誤沒包、會變成 500，要納入 | 唯一有人用的路徑是劇情素材（`services/story/assets.py:182`），它已經攔下所有例外、轉成 `StoryAssetUnavailableError`。會變 500 的是 `/api/v1/storage` 那四個端點，而前端和腳本都沒有呼叫它們。**MinIO 不納入**（§4.11） |
| OpenAI 相容客戶端「401 最多 9 次」 | SDK 不重試 4xx，是 3 次（約 4 秒）。9 次只發生在連線錯誤、逾時、429、5xx |
| 重試只有後端的兩層 | 還有腳本（F3）與前端（F4）兩層 |
| AnkiConnect 連線逾時「不重試」 | 傳輸層會重試（F5） |
| Anthropic 客戶端只靠 SDK 重試 | 還沒實作，沒有請求 |

---

## 3. 設計總覽

```text
呼叫端（服務層、TG、API）
        │  只看例外類別與 .kind，不看訊息字串
        ▼
各服務的客戶端（AnkiClient、LLMClient、WhisperClient、之後的 TTS 引擎…）
        │  只寫兩件事：怎麼呼叫、這個動作重送安不安全
        ▼
outbound.call(...)          ← 唯一的一層：逾時、重試、退避、總時限、log、拋出帶類型的錯誤
        │        ▲
        │        └── 分類器：把這個 SDK 的例外變成「失敗類型」（每種 SDK 一個）
        ▼
各 SDK 自己的傳輸（內建重試一律關掉）
```

三個零件：

| 零件 | 位置 | 內容 |
|---|---|---|
| 失敗類型與例外 | `app/core/exceptions/outbound.py`（新） | `FailureKind`、`OutboundError`；各服務的例外改繼承它（§4.2、§4.3） |
| 共用底層 | `app/infrastructure/outbound/`（新） | `call()`、`RetryPolicy`、各 SDK 的分類器、共用的 httpx 設定（§4.4～§4.8） |
| 錯誤回應 | `app/schemas/card.py` 的 `ErrorResponse` | 多 `kind`、`retryable` 兩個欄位（§4.10） |

---

## 4. 設計

### 4.1 「統一底層」指的是什麼

每一個對外請求都必須經過 `outbound.call()`。它是唯一可以重試、唯一可以設逾時、唯一把 SDK 例外轉成我們自己例外的地方。客戶端不准自己寫重試迴圈，也不准讓 SDK 自己重試。

不把所有 SDK 換成同一個 HTTP 客戶端的原因：SDK 的認證、串流、連線池都綁在它自己的傳輸上，換掉等於重寫 SDK；而且 CLI 子程序、之後可能的 WebSocket 根本不是 HTTP。統一「每個請求都要經過的那一層」可以涵蓋所有情況。

### 4.2 失敗類型

所有對外服務共用，固定 8 種：

| `kind` | 意思 | 同樣的請求稍後再送有沒有機會成功（`retryable`） | 請求有沒有可能已經被執行 |
|---|---|---|---|
| `unreachable` | 連不上：連線被拒、DNS 失敗、連線階段逾時 | 有 | 沒有 |
| `timeout` | 連上了，但等不到回應 | 有 | 有 |
| `outcome_unknown` | 送出後中斷或逾時，而且這個動作重送不安全 | **沒有**（要先確認結果） | 有 |
| `rate_limited` | 太頻繁，等一下就好 | 有 | 沒有 |
| `quota` | 額度用完 | 沒有 | 沒有 |
| `config` | 金鑰、權限、模型名、網址、執行檔等設定有誤 | 沒有 | 沒有 |
| `rejected` | 對方看懂了，但拒絕這個輸入（參數不接受、文字太長、Anki 回報動作錯誤） | 沒有 | 沒有 |
| `upstream` | 對方出錯：5xx、回了看不懂的內容、連線中途斷掉 | 有 | 有 |

`outcome_unknown` 不是分類器給的，是 `call()` 在「可能已執行」又「重送不安全」時改判的（§4.6）。

### 4.3 例外與錯誤代碼

```python
class FailureKind(StrEnum): ...            # §4.2 的 8 種

class OutboundError(InfrastructureBaseError):
    service: ClassVar[str]                 # "ANKI"、"LLM"、"STT"、"TTS"、"STORAGE"
    kind: FailureKind | None               # None＝這個錯誤不是對外請求失敗（見下）

    @property
    def error_code(self) -> str: ...       # 有 kind：f"{service}_{KIND}"；沒有：類別自己的代碼
    @property
    def retryable(self) -> bool | None: ...
```

- **代碼的規則**：`{服務}_{類型}`。有幾個服務就有幾組，不用逐一手寫。
- **既有的類別都留著**，改成繼承 `OutboundError`，所以現有的 `except` 與 `isinstance` 不用改：

  | 類別 | 服務 | 類型 |
  |---|---|---|
  | `LLMServiceError` | `LLM` | 依發生的情況 |
  | `LLMQuotaError` | `LLM` | `quota` 或 `rate_limited`（TG 的訊息本來就寫「額度用完或太頻繁」） |
  | `LLMServiceUnavailableError` | `LLM` | `upstream` |
  | `LLMRefusalError`、`LLMRetryExhaustedError` | `LLM` | 沒有類型：這是內容問題，代碼維持 `LLM_REFUSAL`、`LLM_RETRY_EXHAUSTED` |
  | `AnkiConnectError` | `ANKI` | 依發生的情況 |
  | `AnkiConnectTimeoutError` | `ANKI` | `timeout` |
  | `AnkiActionError` | `ANKI` | `rejected` |
  | `STTServiceError` | `STT` | 依發生的情況 |
  | `AudioEvaluatorUnavailableError` | — | `config`；代碼維持 `AUDIO_EVALUATOR_UNAVAILABLE`、狀態碼維持 503 |
  | `StorageServiceError` | `STORAGE` | 這次不動（§4.11） |

- **類別和類型不會對不上**：例外一律用 `LLMServiceError.of(kind, message)` 這種建構函式建立，由它挑對的子類別（`of(QUOTA)` 一定是 `LLMQuotaError`）。
- **新的判斷一律看 `.kind`**，不再為每個類型加新的子類別。

**完整的代碼表**（✓＝這個服務會發生；空白＝規則上存在，但目前沒有任何情況會產生）：

| 類型 | `ANKI_` | `LLM_` | `STT_` | `TTS_`（之後） | 會發生在什麼時候（以 LLM 與 Anki 為例） |
|---|---|---|---|---|---|
| `UNREACHABLE` | ✓ | ✓ | ✓ | ✓ | Anki 沒開；中轉站連不上 |
| `TIMEOUT` | ✓ | ✓ | ✓ | ✓ | Anki 卡在對話框；模型 120 秒沒回 |
| `OUTCOME_UNKNOWN` | ✓ | | | ✓ | `addNote` 送出後斷線；VoicePeak 的細調 job 送出後斷線 |
| `RATE_LIMITED` | | ✓ | | ✓ | 429，對方說等幾秒 |
| `QUOTA` | | ✓ | | ✓ | 429 `insufficient_quota`、Gemini `RESOURCE_EXHAUSTED`、CLI 回報用量上限 |
| `CONFIG` | ✓ | ✓ | ✓ | ✓ | 401／403／404；Cloudflare Access 憑證錯；CLI 沒登入；Whisper 模型沒裝 |
| `REJECTED` | ✓ | ✓ | ✓ | ✓ | Anki 回報動作錯誤；400／422 參數或 schema 不被接受；文字念不了 |
| `UPSTREAM` | ✓ | ✓ | ✓ | ✓ | 5xx 重試完仍失敗；回應不是預期的格式 |

另外保留、不屬於這張表的代碼：

| 代碼 | 意思 |
|---|---|
| `LLM_REFUSAL` | 模型因安全政策拒答 |
| `LLM_RETRY_EXHAUSTED` | 重試後仍是空內容或不合格的 JSON |
| `LLM_SERVICE_ERROR`、`ANKI_SERVICE_ERROR`、`STT_SERVICE_ERROR` | 沒有類型時的後備代碼。改完之後不應該再有任何地方拋出它；有的話是漏分類，測試會抓（§6） |
| `AUDIO_EVALUATOR_UNAVAILABLE`、`ANKI_FIELD_CORRUPTED`、`ROUTE_STORE_UNAVAILABLE`、`STORAGE_SERVICE_ERROR` | 不變 |

AnkiConnect 的同步問題（要全量同步、沒登入 AnkiWeb）維持現在的做法：類型是 `rejected`，細節在 `sync_issue` 屬性，儀表板照舊讀它，不另外加代碼。

### 4.4 分類器

每種 SDK 一個函式，把例外變成失敗描述；不是對外請求失敗的例外（程式錯誤）回 `None`，原樣往外拋。

```python
@dataclass(frozen=True)
class Failure:
    kind: FailureKind
    detail: str                       # 可以放進訊息與 log 的說明：不含金鑰、不含帶憑證的網址、不含整包回應
    status: int | None = None         # 對方的 HTTP 狀態碼（log 用）
    retry_after: float | None = None  # 對方指定的等待秒數
    may_have_run: bool = False        # 請求有沒有可能已經被執行

Classifier = Callable[[BaseException], Failure | None]
```

| 分類器 | 給誰用 | 規則 |
|---|---|---|
| `classify_httpx` | AnkiConnect、告警、之後的 VoicePeak | `ConnectError`／`ConnectTimeout` → `unreachable`；其他逾時 → `timeout`；`ReadError`／`RemoteProtocolError`／`WriteError` → `upstream`（可能已執行）；狀態碼 401／403／404 與 3xx → `config`；429 → `rate_limited`；其他 4xx → `rejected`；408 與 5xx → `upstream` |
| `classify_openai` | OpenAI 相容 LLM、錄音評分 OpenAI／中轉站、Whisper | `APITimeoutError` → `timeout`；`APIConnectionError` → `unreachable`；`RateLimitError` 且錯誤碼是 `insufficient_quota` → `quota`，否則 `rate_limited`（讀 `retry-after` 標頭）；401／403／404 → `config`；400／413／422 → `rejected`；408／409／5xx／`APIResponseValidationError` → `upstream` |
| `classify_genai` | Gemini 原生 LLM、錄音評分 Gemini | 沿用現在 `gemini_native_client.py` 的判斷：`ServerError` → `upstream`；429 → `quota`；401／403／404 與金鑰無效（400 帶 `API_KEY_INVALID`）→ `config`；其他 400 → `rejected`；aiohttp／httpx 的連線類 → `unreachable`、逾時類 → `timeout`；代理設定錯、SSL 驗證失敗 → `config` |

CLI 子程序不走分類器（它的重試是修內容用的），只把已經分好的結果對到類型：沒登入、沒有權限用這個模型、模型名錯、執行檔啟動不了 → `config`；用量上限 → `quota`；執行逾時 → `timeout`；暫時性失敗用完次數 → `upstream`。

### 4.5 共用執行函式

```python
@dataclass(frozen=True)
class RetryPolicy:
    attempts: int = 3                    # 總嘗試次數（含第一次）
    base_delay: float = 1.0              # 第一次等待秒數，之後加倍
    max_delay: float = 20.0
    attempt_timeout: float | None = None # 單次嘗試的上限
    deadline: float | None = None        # 所有嘗試加上等待的總上限
    retry_on: frozenset[FailureKind] = frozenset({UNREACHABLE, TIMEOUT, UPSTREAM})
    max_retry_after: float = 20.0        # rate_limited：對方指定的等待不超過這個秒數才等

async def call(
    operation: Callable[[], Awaitable[T]],   # 每次嘗試重新建立
    *,
    target: Target,          # 哪個服務：例外類別、log 用的名稱、怎麼把 Failure 寫成訊息
    action: str,             # log 用："chat.completions"、"addNote"
    classify: Classifier,
    policy: RetryPolicy,
    safe_to_resend: bool = True,
    on_retry: Callable[[RetryNotice], Awaitable[None]] | None = None,  # 給畫面顯示「重試中（2/3）」
) -> T: ...
```

行為：

1. 每次嘗試包在 `attempt_timeout` 裡；到期算 `timeout`。
2. 例外交給分類器。回 `None` 的原樣往外拋。
3. 要不要重試：
   - 類型在 `retry_on` 裡，而且還有次數、沒超過 `deadline`。
   - `rate_limited` 另外規定：對方有給等待秒數、而且不超過 `max_retry_after` 才等、才重試（§9 D2）。
   - `safe_to_resend=False` 時，「可能已執行」的失敗不重試，類型改成 `outcome_unknown`（§4.6）。
4. 等待：`base_delay` 加倍，上限 `max_delay`；對方有指定就照對方的。
5. 不重試或次數用完：用 `target` 的例外類別拋出，帶上類型。訊息由各服務自己寫（生成腳本要比對的字串在這裡保留，§5）。
6. 每次失敗記一行 log（§4.8）；`on_retry` 有給就呼叫。

現有的 `BaseLLMClient._retry_transient` 只有 Gemini 原生在用；它的邏輯搬進 `call()`，之後刪掉，測試跟著搬。

### 4.6 重送安不安全

「送出後才失敗」時能不能再送一次，只有客戶端知道，所以由客戶端在每次呼叫時告訴 `call()`：

| 服務 | 規則 |
|---|---|
| LLM、錄音評分、STT、TTS 的簡單合成 | 一律安全：生成不留下狀態，重送只是多花一次 |
| AnkiConnect | 依動作（下表）。沒列在表裡的動作一律當不安全 |
| VoicePeak 的細調 job（之後） | 不安全：重送會多一個 job |

**AnkiConnect 動作表**（放在 `anki/client.py`，測試會檢查客戶端送出的每一個動作都列在表裡）：

| 分類 | 動作 |
|---|---|
| 讀取（安全） | `version`、`deckNames`、`deckNamesAndIds`、`getDecks`、`getDeckConfig`、`modelNames`、`modelNamesAndIds`、`modelFieldNames`、`modelTemplates`、`findNotes`、`findCards`、`notesInfo`、`cardsInfo`、`getTags`、`getEaseFactors`、`areSuspended`、`canAddNotes`、`getMediaFilesNames`、`getMediaDirPath`、`retrieveMediaFile`、`getProfiles`、`requestPermission`、`guiBrowse` |
| 做兩次結果一樣（安全） | `updateNoteFields`、`updateNote`、`changeDeck`、`addTags`、`removeTags`、`replaceTags`、`replaceTagsInAllNotes`、`clearUnusedTags`、`suspend`、`unsuspend`、`setEaseFactors`、`deleteNotes`、`deleteDecks`、`deleteMediaFile`、`storeMediaFile`、`createDeck`、`updateModelTemplates`、`updateModelStyling`、`modelFieldReposition`、`sync` |
| 不安全 | `addNote`、`addNotes`、`createModel`、`modelFieldAdd`、`modelFieldRename`、`modelFieldRemove`、`modelTemplateRename`、`modelTemplateRemove` |
| `multi` | 裡面每一個動作都安全才算安全（儀表板的 `multi` 全是讀取） |

「做兩次結果一樣」這一欄是照 AnkiConnect 的行為判斷的，實作時每個動作都要對過 AnkiConnect 的文件或原始碼；有疑問的移到不安全。

**為什麼現在的重送沒出事，以及改完怎麼不退步**：現在在 `ReadError` 時重送，主要是為了救「連線閒置太久被對方關掉」——這種情況請求根本沒送到，重送是對的。但從例外看不出是「連線早就斷了」還是「送到一半才斷」。做法：**不安全的動作一律用新的連線送**（不重用閒置連線）。這樣它如果中斷，就一定是送出之後的事，報 `outcome_unknown`、不重送；安全的動作照舊用連線池，中斷就重送。代價是每次 `addNote` 多一次連線建立（§9 D5）。

### 4.7 手寫 HTTP 的客戶端共用同一份 httpx 設定

`outbound/http.py` 提供建立 `httpx.AsyncClient` 的函式，AnkiConnect、告警、之後的 VoicePeak 引擎都用它：

- 傳輸層不重試（`retries=0`），重試只在 `call()`。
- 逾時一定要明確給：連線逾時單獨設短的（例如 5 秒），不要和讀取逾時共用同一個數字。主機不通時 5 秒就知道，不用等 30 秒。
- 可以要一個「不重用連線」的版本，給不安全的動作用（§4.6）。
- 搭配 `classify_httpx`，產生的說明只有例外類別、狀態碼與主機名，不含完整網址。

### 4.8 log 與機密

`call()` 統一記 log，每次失敗一行，欄位固定：

```text
對外請求失敗 service=LLM action=chat.completions attempt=2/3 kind=upstream status=503 wait=2.0s detail=…
```

- 會重試的記 WARNING；最後放棄的記 ERROR；`quota`、`rate_limited` 記 WARNING（預期內的狀況）。
- 成功但重試過的記一行 INFO，之後才查得到「其實重試了幾次」。
- log 與例外訊息只用分類器產生的 `detail`，不直接印 SDK 的例外。問題 A（token 進 log）這一類從結構上就不會再發生。

### 4.9 各服務的參數

寫在各客戶端的類別屬性裡，不進 `.env`：

| 客戶端 | 嘗試次數 | 等待 | 單次逾時 | 總時限 | 會重試的類型 |
|---|---|---|---|---|---|
| OpenAI 相容 LLM | 3 | 1、2 秒 | 120 秒 | 300 秒（§9 D3） | `unreachable`、`timeout`、`upstream`；`rate_limited` 照 D2 |
| Gemini 原生 LLM | 3 | 1、2 秒 | 120 秒 | 300 秒 | 同上（429 一律當 `quota`，不重試，和現在一樣） |
| 錄音評分（三個） | 2 | 1 秒 | 90 秒 | 120 秒 | 同上 |
| Whisper | 2 | 0.5 秒 | 60 秒 | 90 秒 | `unreachable`、`timeout`、`upstream` |
| AnkiConnect | 3 | 0.5、1 秒 | 連線 5 秒；回應 30 秒（`sync` 60 秒） | 不設 | `unreachable`；`upstream`（只有安全的動作）。`timeout` 不重試（Anki 卡住時重試沒用，和現在一樣） |
| Telegram 告警 | 1 | — | 5 秒 | — | 不重試 |

### 4.10 錯誤回應

`ErrorResponse` 多兩個欄位，舊欄位不變：

```json
{
  "error_code": "LLM_CONFIG",
  "message": "LLM API 請求失敗：401（金鑰或權限有誤）",
  "details": null,
  "kind": "config",
  "retryable": false
}
```

- 業務錯誤（草稿、重複、找不到…）兩個欄位都是 `null`。
- `LLM_REFUSAL`：`kind` 是 `null`、`retryable` 是 `false`；`LLM_RETRY_EXHAUSTED`：`kind` 是 `null`、`retryable` 是 `true`。
- HTTP 狀態碼不變（§9 D1）。
- 建卡草稿存錯誤時多存一個 `error_kind`，網頁才能在「生成失敗」的畫面分出「設定有誤」和「稍後再試」。

### 4.11 不走這一層的

| 對象 | 理由 | 這次做什麼 |
|---|---|---|
| Telegram Bot API | aiogram 自己管連線與輪詢重試；失敗時多半也只能記 log | 只修 F11：啟動時連不上 Telegram 不要讓後端起不來（記 ERROR、bot 功能停用或背景重試綁定） |
| MySQL | 交易有自己的語意，不能用重送請求的方式處理 | 只修 F12：加連線逾時；路由讀取失敗後短暫記住（例如 30 秒內不再試） |
| CLI 子程序 | 它的重試是把錯誤回饋給模型修內容 | 只把錯誤對到類型（§4.4） |
| MinIO | 有人用的路徑已經處理好；沒處理的端點沒人呼叫 | 不動。`/api/v1/storage` 是不是死碼、要不要刪，另外決定 |
| Elasticsearch | 只有腳本用 | 不動 |

---

## 5. 相容性

| 對象 | 影響 |
|---|---|
| 現有的 `except`／`isinstance` | 不變：類別都留著，只是多了 `.kind` |
| 錯誤代碼 | 對外服務的代碼變細（`ANKI_SERVICE_ERROR` → `ANKI_UNREACHABLE` 等；`LLM_SERVICE_UNAVAILABLE` → `LLM_UPSTREAM`）。程式裡沒有任何分支依賴舊名（§2.4），要改的只有測試的斷言與文件字串。`LLM_QUOTA`、`LLM_REFUSAL`、`LLM_RETRY_EXHAUSTED` 不變 |
| 生成腳本比對的字串 | 全部保留：額度與太頻繁的訊息含 `429` 與 `Quota`；拒答與內容不合格的訊息含跳句字串；其他失敗的訊息不含跳句字串。有測試固定住（§6） |
| HTTP 狀態碼 | 不變 |
| 已經存在草稿裡的舊代碼 | 草稿只在記憶體，重啟就沒了，不用遷移 |
| 行為 | 會變的是「失敗時多快報錯」和「哪些錯誤會重試」，成功的路徑不變 |

行為的改變：

| 情況 | 現在 | 改完 |
|---|---|---|
| OpenAI 相容：連線錯誤／5xx | 最多 9 次 | 3 次 |
| OpenAI 相容：逾時 | 最多 9 次、約 18 分鐘 | 總時限 300 秒內最多 3 次 |
| OpenAI 相容：401／403／404 | 3 次、約 4 秒後報 `LLM_SERVICE_ERROR` | 立刻報 `LLM_CONFIG` |
| OpenAI 相容：400／422 | 3 次 | 立刻報 `LLM_REJECTED` |
| OpenAI 相容：429 | 最多 9 次後報 `LLM_QUOTA` | 照 D2；額度用完立刻報 |
| Anki 沒開 | 12 次連線、約 5.5 秒 | 3 次、約 1.5 秒，報 `ANKI_UNREACHABLE` |
| Anki 主機不通 | 約 2 分鐘 | 3 次 × 5 秒連線逾時，約 16 秒 |
| `addNote` 送出後斷線 | 重送，可能報「重複」 | 不重送，報 `ANKI_OUTCOME_UNKNOWN` |
| 錄音評分、Whisper | SDK 默默重試 | 最多 2 次，log 看得到 |
| 腳本遇到額度用完 | 先被 tenacity 重試 3 次 | 後端回 `retryable: false`，腳本不重試、直接暫停（P6） |
| 前端查詢遇到 `config`／`quota`／`rejected` | 再查一次 | 不再查（P5） |

---

## 6. 測試

- **`call()`**：不重試的類型立刻拋；可重試的重試到上限；單次逾時；總時限到了不再試；照對方指定的秒數等、超過上限就不等；`safe_to_resend=False` 時改判 `outcome_unknown`；`on_retry` 收到正確的次數；分類器回 `None` 時原樣往外拋。等待用替身，不實際睡。
- **三個分類器**：每一種 SDK 例外、每個狀態碼各一個測例，對照 §4.4 的表。
- **代碼表**：用參數化測試跑過每個服務 × 每種類型，確認 `error_code`、`retryable`、挑到的子類別都對；`of()` 建出來的類別和類型一致。
- **沒有漏分類**：每個客戶端的每一種失敗都有測例，斷言類型不是 `None`（不會掉到 `*_SERVICE_ERROR`）。
- **SDK 重試已關**：每個建 `AsyncOpenAI` 的地方斷言 `max_retries=0`；AnkiConnect 的傳輸層斷言不重試。
- **AnkiConnect**：
  - 動作表涵蓋客戶端送出的每一個動作（從原始碼掃出動作名稱比對）。
  - 用 `httpx.MockTransport` 測：連線被拒重試 3 次；安全動作中斷會重送；`addNote` 中斷不重送、報 `outcome_unknown`；`multi` 依內容決定；回應不是 JSON 報 `upstream`。
- **生成腳本的字串**：各種 LLM 失敗的訊息含或不含識別字串，對照 §5。
- **錯誤回應**：全域 handler 的輸出含 `kind`、`retryable`；業務錯誤是 `null`。
- **呼叫端**：TG 錄音評分、TG 同步衝突各種類型回對的訊息；前端的重試條件與提示（vitest）。

```bash
cd backend
python -m pytest tests -q
ruff check app tests
```

```bash
cd frontend
npx vitest run
npx tsc -b
```

---

## 7. 加一個新的對外服務要做什麼

以之後的 TTS 引擎為例：

1. 寫客戶端：怎麼呼叫（用 §4.7 的 httpx 設定，或該服務的 SDK 並關掉它的重試）。
2. 挑分類器：httpx 或 OpenAI 相容的直接用現成的；全新的 SDK 才要寫一個。
3. 定參數：一個 `RetryPolicy`，以及每種呼叫重送安不安全。
4. 例外：一個繼承 `OutboundError` 的類別，設 `service = "TTS"`。代碼 `TTS_*` 自動就有。
5. 測試：分類器的對照表；其餘共用的測試自動涵蓋。

重試、逾時、log、錯誤回應、前端與 TG 怎麼顯示，都不用再寫。

---

## 8. 實作階段與後續

照「每階段只 commit，全部做完再總結審查」：

| 階段 | 內容 | 完成時 |
|---|---|---|
| P0 | 獨立的 PR（D7）。小修：A（token 不進 log）、B（同步衝突看 `sync_issue`）、C（重複的類別）、D（進不去的 `except`） | 各有測試；不依賴後面的階段 |
| P1 | 核心：`FailureKind`、`OutboundError`、代碼規則、`ErrorResponse` 的新欄位、`call()`、`RetryPolicy`、`classify_httpx`、共用 httpx 設定 | 還沒有任何客戶端改用它；既有測試全過 |
| P2 | LLM 文字：`classify_openai`、`classify_genai`；`client.py`、`gemini_native_client.py` 改走 `call()`；CLI 對到類型；刪 `_retry_transient` | §5 的 LLM 各列都有測試 |
| P3 | 錄音評分三個客戶端、Whisper | 字串判斷拿掉；SDK 重試已關 |
| P4 | AnkiConnect：拿掉傳輸層重試、動作表、不安全動作用新連線、回應解析、連線逾時分開 | §6 的 AnkiConnect 測試 |
| P5 | 呼叫端改看類型：`voice.py`、`person_profile.py` 的訊息、草稿的 `error_kind`；前端的型別、重試條件、錯誤提示 | 前後端測試 |
| P6 | 腳本：`backend_api_client.py` 只在 `retryable` 為真時重試、修 E；兩支生成腳本的分級改讀 `error_code`／`kind`（字串比對留作後備） | 含在這一輪（D6） |
| P7 | Telegram 啟動保護（F11）、MySQL 連線逾時與失敗快取（F12） | 不在這一輪，另開一輪（D6） |
| 收尾 | `/multi-review all`、修正、更新相關文件（這一輪不動 `.env`） | |

後續工作和這一份的關係：

- **AI 語音（TTS）**：引擎直接用 `call()`、`classify_httpx`／`classify_openai` 與 `TTS_*` 代碼；`on_retry` 用來顯示「重試中（2/3）」。2026-12-05 已接上：`main` 的 TTS 合進 `v2` 後，`TTSEngineError` 改成 `service = "TTS"` 的服務根類別、重試走 `call()`、VOICEPEAK 用 `new_async_client`（`tts_voicepeak_FEAT_2026-12-02.md` §11.5）。VOICEPEAK 的錯誤由引擎自己分類（422 要看欄位、訊息要給使用者看），所以用的是一個把 `TTSEngineError` 原樣變成失敗描述的小分類器，不是 `classify_httpx`。
- **LLM 切成獨立服務**：P2 做完後，每個 LLM 客戶端只剩「呼叫 SDK」加「分類器」，可以連同 `outbound/` 整包搬過去；服務的錯誤回應直接沿用 §4.10 的格式，後端收到後還原成同樣的例外。

---

## 9. 已確認的決定

2026-12-01 確認，全部照建議。

| # | 問題 | 決定 | 沒有採用的選項 |
|---|---|---|---|
| D1 | HTTP 狀態碼要不要跟著類型變 | **不變**：對外服務的失敗維持 502，語意交給 `kind`／`retryable`。腳本和前端現在依狀態碼的分支都不受影響 | `unreachable` 改 503、`timeout` 改 504：比較符合慣例，但 `PersonTopicsDialog` 用「是不是 502」判斷、腳本的 tenacity 認 502／503／504，要一起改 |
| D2 | 429「太頻繁」要不要重試 | 對方有指定等待秒數、而且不超過 20 秒時，等完重試一次；沒有指定、太久、或是額度用完，立刻報錯。Gemini 的 429 維持現在的做法（一律當額度用完、不重試） | 完全不重試：中轉站短暫的 429 會直接失敗；照舊重試 3 次：額度用完時白等 |
| D3 | LLM 文字生成的總時限 | **300 秒**：單次 120 秒，純逾時最多跑到第 3 次的一半就停。網頁草稿與 TG 最久等 5 分鐘 | 不設（最壞 6 分鐘多）；更短，例如 180 秒 |
| D4 | 舊代碼要不要留別名 | **不留**：`ANKI_SERVICE_ERROR` 等只當後備，正常不再出現；程式裡沒有分支依賴它們 | 回應裡多一個 `legacy_code` 欄位：沒有使用者，只是多維護一個欄位 |
| D5 | AnkiConnect 不安全的動作 | 照 §4.6：用新連線送，中斷就報「結果不確定」、不重送 | 維持現在的重送：F6 的風險留著 |
| D6 | 這一輪的範圍 | **P6（腳本）含**：F3 是疊乘最嚴重的一層。**P7（Telegram、MySQL）另開一輪**：和「統一底層」沒有共用的程式 | 都含；都不含 |
| D7 | P0 四個小修 | **先獨立出一個 PR**：A 是憑證進 log，不該等整個重構 | 跟著這一輪一起 |

---

## 10. 實作紀錄

### P0 獨立小修（分支 `fix/outbound-p0-small-fixes`）

| # | 改了什麼 | 檔案 |
|---|---|---|
| A | bot token 不再進 log，三條路都擋：① 在 `httpx` 這個 logger 上加過濾器，把訊息裡的 `/bot<id>:<密鑰>` 換成 `/bot<redacted>`。過濾器掛在 logger 上，不論 logging 怎麼設定都會先執行；它自己保證不拋錯。② 告警送失敗時改記「狀態碼＋Telegram 回應內容的開頭」，其他例外記類別名與遮過的訊息，不再把例外原樣印出來；同時記下送給哪個 chat、原本要通知哪個請求（只記到路徑，不含查詢字串）。③ 兩個 log sink 都設 `diagnose=False` | `backend/app/bot/alerts.py`、`backend/app/core/config.py` |
| B | 同步失敗的提醒改看 `exc.sync_issue`，不比對訊息文字。要人到電腦版 Anki 處理時（需要全量同步、沒登入 AnkiWeb），提醒直接帶上客戶端給的做法；其他失敗維持「下次操作會再試」。這一行 log 多記 `sync_issue` | `backend/app/services/note_service.py` |
| C | 刪掉重複的那一份 `ActionContractError` | `backend/app/core/exceptions/services.py` |
| 另 | 第二輪審查（`/code-review`）確認後一起修的三個既有問題：① 專案的 log handler（`InterceptHandler`）遇到格式和參數對不上的紀錄會把錯誤拋回呼叫 log 的程式，改成照標準做法回報、不拋錯（否則 A 的過濾器「不打斷請求」的保證不成立）。② 背景發告警的 task 沒有人持有、可能做到一半被回收：新增 `spawn_crash_alert`，持有到完成，兩個呼叫端改用它。③ 寫入後同步丟出不是 `AnkiConnectError` 的錯時，`sync_warning` 接不到，卡片已經寫入卻回報失敗：改成也回一般的提醒並記 traceback | `backend/app/core/config.py`、`backend/app/bot/alerts.py`、`backend/app/main.py`、`backend/app/services/create_session.py`、`backend/app/services/note_service.py` |
| D | `except AnkiConnectError` 移到 `except FluencyTidesError` 前面，提示依 Anki 的狀態分三種：連不上 →「請確認電腦版 Anki 已開啟」；接受連線但沒回應（逾時）→「請看電腦版 Anki 是否卡在對話框」；Anki 有回應、回報錯誤 → 不提示。三種都附上怎麼重新開始（流程在這裡結束） | `backend/app/bot/handlers/fsm/vocabulary_fsm.py` |

和原本設計不同的地方：

- **A 比審查時寫的嚴重**：不是只有送失敗才洩漏。`LOG_LEVEL` 是 INFO（預設）或更低時，httpx 對每個收到回應的請求都會記一行完整網址，成功的也算。所以光是不印例外不夠，要加過濾器。
- **A 多了第三條路（實作後的審查發現，已重現）**：帶 traceback 的 log 會在每一行下面印出區域變數的值。Bot API 請求失敗時，aiogram 的區域變數 `url` 就是含 token 的完整網址。這條路不經過 httpx，過濾器擋不到；而且 Telegram 逾時比崩潰告警常見。關掉 `diagnose` 之後 traceback 還在，只是不再列出變數的值；LLM、STT 客戶端物件裡的 API 金鑰也一併不會被印出來。
- **過濾器的範圍**：它在 `app.bot.alerts` 第一次被 import 時裝上（第一次發告警之前；用 httpx 帶 token 的只有這個模組），而且對整個行程所有 httpx 請求都有效。
- **B 多處理了「沒登入 AnkiWeb」**：它和全量同步是同一個欄位（`sync_issue`），原本一樣被當成「下次會再試」，但再試也不會好。
- **B 的提醒文字改了**：原本固定寫「同步衝突…選『上傳』會以電腦版覆蓋 AnkiWeb」。現在用客戶端依 AnkiConnect 的狀態給的說明，因為三種狀態要做的事不一樣（確認保留哪一邊、只能下載、只能上傳）。提醒是純文字、不含 HTML 特殊字元，這一點靠「`sync_issue` 有值時客戶端把訊息換成自己固定的說明」成立，已寫進 `sync_warning` 的 docstring。
- **D 多分出逾時**：逾時代表 Anki 開著但忙碌或卡在對話框，叫使用者「確認 Anki 已開啟」方向不對。
- **D 的 log 等級**：原本那段進不去的程式寫的是 `logger.exception`；現在是 WARNING、不帶 traceback，並記下例外類別。AnkiConnect 失敗是預期內的狀況。

審查做了兩輪（`/multi-review`：程式碼、錯誤處理、測試、註解；`/code-review`），沒有嚴重問題，提出的改善都已處理。兩輪提到的既有問題逐一確認後：

| 既有問題 | 確認結果 | 處理 |
|---|---|---|
| log handler 遇到格式壞掉的紀錄會拋錯 | 成立（實測：自訂 handler 的 `emit` 沒有 try，錯誤會拋回呼叫端） | 已修（上表「另」①） |
| 發告警的 task 沒有保留參照 | 成立（事件迴圈只有弱參照，Python 文件明文要求保留）；實務上少見 | 已修（「另」②） |
| 同步丟出意外錯誤時卡片已寫入卻回報失敗 | 成立；P4 把回應解析的錯誤包成 `AnkiConnectError` 之後會更少見 | 已修（「另」③） |
| `main.py:370` 的 `logger.exception(f"…")` 遇到 `{`、`}` 會出錯 | **不成立**：那裡用的是標準 logging，訊息經 handler 轉給 loguru 時沒有帶參數，loguru 不會把它當格式字串（實測路徑含 `{id}` 正常） | 不用改 |
| 建單字卡遇到不是 `FluencyTidesError` 的例外時，畫面停在「⏳ 建立中…」 | 部分成立：全域錯誤處理（`bot/handlers/errors.py`）會另外送一則「發生未預期的錯誤」，使用者有被通知，只是原本那則沒有更新 | 這次不改 |

測試（都在 `backend/tests/`）：

- `test_bot_replies.py`
  - 告警送出、被 Telegram 拒絕、連不上、例外訊息本身帶網址四種情況，`httpx` 與告警模組的 log 裡都沒有 token；網址有進 log 時還在，只是 token 被遮掉；失敗的原因留在 log 裡。
  - 送失敗的 log 有狀態碼、Telegram 的回應、送給誰、原本要通知哪個請求。
  - 遮罩涵蓋下載檔案的網址，不會動到不是 Bot API 網址的文字。
  - 過濾器掛在 `httpx` logger 上；遇到格式壞掉的紀錄不拋錯、原樣放行。
  - 同步提醒：全量同步的各種訊息（三種狀態、不認得的狀態、沒有狀態）、沒登入、其他失敗；訊息裡碰巧有「衝突」不算。只檢查提醒有沒有帶出客戶端的說明，措辭由 `test_dashboard.py` 管。
  - 單字卡：連不上、沒回應、Anki 回報錯誤各回對的提示。
- `test_note_service.py`：全量同步與沒登入的提醒。
- `test_logging_setup.py`（新）：每個 sink 都是 `diagnose=False`；另有對照組證明 `diagnose` 開著時變數的值真的會進 log；handler 遇到格式壞掉的紀錄走 `handleError`、不拋錯。
- 另外：告警失敗的 log 不含查詢字串；背景告警的 task 持有到完成、沒有事件迴圈時拋 `RuntimeError`；同步丟出意外錯誤時仍回提醒。
- 關鍵的新測試都確認過「把修正拿掉就會失敗」。

```bash
cd backend
python -m pytest tests -q
python -m ruff check app tests
```

### P1 核心（分支 `feat/outbound-unify`）

還沒有任何客戶端改用共用層；這一階段只放進零件，並讓現有的錯誤帶上類型。

| 零件 | 位置 | 內容 |
|---|---|---|
| 失敗類型與基礎錯誤 | `backend/app/core/exceptions/outbound.py` | `FailureKind`（8 種，`retryable`）；`OutboundError`：`service`、`kind`、`retryable`、`of(kind, message)` |
| 服務的錯誤類別 | `backend/app/core/exceptions/infrastructure.py`、`backend/app/infrastructure/anki/client.py` | `LLMServiceError`、`AnkiServiceError`、`STTServiceError` 改成 `OutboundError` 的子類別；既有的子類別宣告自己代表的類型 |
| 錯誤回應 | `backend/app/schemas/card.py`、`backend/app/main.py` | `ErrorResponse` 多 `kind`、`retryable` |
| 共用呼叫層 | `backend/app/infrastructure/outbound/calls.py` | `call()`、`Target`、`RetryNotice`、`default_message()` |
| 失敗描述與政策 | `backend/app/infrastructure/outbound/failure.py` | `Failure`、`Classifier`、`RetryPolicy`、`scrub_urls()`、`describe_exception()` |
| httpx 分類器 | `backend/app/infrastructure/outbound/httpx_errors.py` | `classify_httpx()`、`parse_retry_after()` |
| 共用 httpx 設定 | `backend/app/infrastructure/outbound/http.py` | `new_async_client()`：傳輸層不重試、連線逾時 5 秒、可以要求不重用連線 |

和設計書寫的不同或補充的地方：

- **`error_code` 的做法**：類別上的 `error_code` 保留成後備代碼；有類型時在建構時設成實例屬性（`{service}_{KIND}`）。這樣類別層級讀 `error_code` 仍是字串，既有的寫法不受影響。
- **類別代表哪些類型**：`LLMQuotaError`＝`quota`、`rate_limited`；`LLMServiceUnavailableError`＝`upstream`；`AnkiConnectTimeoutError`＝`timeout`；`AnkiActionError`＝`rejected`。這些類別不給類型時用各自的預設，所以現有的 `AnkiActionError("…")`、`AnkiConnectTimeoutError("…")` 這一階段就有新代碼（`ANKI_REJECTED`、`ANKI_TIMEOUT`）；`LLM_SERVICE_UNAVAILABLE` 改名成 `LLM_UPSTREAM`。
- **`InfrastructureBaseError` 搬到 `exceptions/base.py`**：`outbound.py` 與 `infrastructure.py` 都要用它，放在 `infrastructure.py` 會循環 import。匯出的位置不變。
- **`AudioEvaluatorUnavailableError`**：沒有服務前綴，代碼與 503 都不變，只多了 `kind=config`。
- **模組名是 `calls.py` 不是 `call.py`**：套件匯出函式 `call`，模組同名的話 `import …outbound.call` 會拿到函式而不是模組。
- **`call()` 的細節**：
  - 單次逾時由這一層計時；operation 自己拋的 `TimeoutError` 交給分類器，不當成這一層的逾時。
  - 有總時限時，單次時限取「單次逾時」和「總時限剩下的時間」比較短的那個；下一次等待會超過總時限就不再試。
  - 被限速只重試一次；其他類型如果對方有指定等待秒數，照對方的，但不超過 `max_delay`。
  - 分類器不認得的例外原樣往外拋；取消（`CancelledError`）不會被攔。
  - `on_retry` 自己出錯只記 log，不影響請求。
- **分類器產生的說明不含網址的路徑與查詢字串**：`describe_exception()` 把例外文字裡的網址截到主機名。

測試（`backend/tests/`）：

- `test_outbound_errors.py`：每個服務 × 每種類型的代碼、`retryable`、挑到的類別；不給類型時的代碼；錯誤回應的 `kind`、`retryable`。
- `test_outbound_calls.py`：重試與不重試、等待的加倍與上限、限速、單次逾時、總時限、重送安不安全、訊息、進度回報、log、取消、政策的檢查。
- `test_outbound_httpx.py`：每種 httpx 例外與狀態碼的分類、`Retry-After`、說明不含網址、共用客戶端的設定。
- 更新了三個因代碼改名而變的舊斷言（`test_antigravity_client.py`、`test_llm_exceptions.py`、`test_card_browse_api.py`）。

### P2 LLM 文字客戶端

| 改了什麼 | 位置 |
|---|---|
| OpenAI SDK 的分類器 `classify_openai`：`APIConnectionError` 依它的原因（`__cause__`）分出「沒送到」與「送到一半斷掉」；429 的錯誤碼或類型是 `insufficient_quota` 時算額度用完，否則算限速並讀 `retry-after-ms`／`retry-after`；401／403／404 附上該檢查什麼 | `backend/app/infrastructure/llm/openai_errors.py`（新） |
| google-genai 的分類器 `classify_genai` 與 `api_error_summary`：從 Gemini 客戶端搬出來，判斷規則不變 | `backend/app/infrastructure/llm/genai_errors.py`（新） |
| LLM 共用的對象與訊息：`llm_target(label)`（額度與限速的訊息含 `Quota`）、`unexpected_error()` | `backend/app/infrastructure/llm/failures.py`（新） |
| OpenAI 相容客戶端：`AsyncOpenAI(max_retries=0)`；請求改走 `call()`（3 次、等 1 與 2 秒、單次 120 秒、總共 300 秒）；內容層的迴圈只剩空內容、壞 JSON、拒答、回傳格式不對 | `backend/app/infrastructure/llm/client.py` |
| Gemini 原生客戶端：請求改走 `call()`，多了 300 秒的總時限；其餘行為不變 | `backend/app/infrastructure/llm/gemini_native_client.py` |
| 刪掉 `BaseLLMClient._retry_transient` 與它的測試（邏輯已經在 `call()`） | `backend/app/infrastructure/llm/base.py`、`backend/tests/test_llm_base.py` |
| CLI 客戶端與建構時的錯誤都帶上類型（見下表） | `cli_base.py`、`claude_code_client.py`、`antigravity_client.py`、`base.py`、`factory.py`、`routing.py`、`anthropic_client.py` |

CLI 與建構時的錯誤對到的類型：

| 情況 | 類型 |
|---|---|
| 金鑰、網址、模型名沒設定；端點不存在；端點類型不合；effort 值無效；provider 還沒實作 | `config` |
| CLI 執行檔找不到、啟動不了、工作目錄建不出來；沒登入；帳號不能用這個模型；模型名不認得；套件沒裝 | `config` |
| Antigravity 的輸出格式和預期不同（版本變了）、完全沒有輸出事件（用法錯誤） | `config`（確定性的，重試也一樣） |
| 傳給 Claude Code 的 JSON Schema 無效 | `rejected` |
| CLI 執行逾時、Antigravity 自己逾時 | `timeout` |
| Claude Code 沒回 JSON 信封、信封解不開；OpenAI 相容端點一直回字串而不是物件 | `upstream` |
| 用量上限（原本就是 `LLMQuotaError`） | `quota` |
| 暫時性失敗用完次數（原本就是 `LLMServiceUnavailableError`） | `upstream` |

和設計書寫的不同或補充的地方：

- **對方的錯誤訊息留在說明裡，但不嵌整包回應**：OpenAI 相容端點取回應裡的 `message`，截到 300 字。中轉站把安全封鎖回成 400 時，生成腳本靠訊息裡的 `PROHIBITED_CONTENT` 分級，這個行為維持不變。
- **Gemini 的訊息措辭變了**（代碼與腳本要比對的字串都不變）：例如「LLM API 瞬時錯誤在 3 次重試後仍失敗: …」變成「Gemini API 服務端出錯（…），共嘗試 3 次」。
- **5xx 重試完仍失敗現在是 `LLMServiceUnavailableError`**（`LLM_UPSTREAM`）；原本 Gemini 拋的是沒有子類別的 `LLMServiceError`。
- **代理設定錯、SSL 驗證失敗、協定不支援是 `config`**：原本 Gemini 把其中的 `UnsupportedProtocol` 當成「非預期錯誤」。
- **守門測試**：`test_outbound_coverage.py` 掃 `app/infrastructure/llm/`，不准出現沒有類型的 `LLMServiceError(…)`，也不准有沒關重試的 `AsyncOpenAI(…)`。之後每接上一個資料夾就加進清單。

測試（`backend/tests/`）：

- `test_llm_client_network.py`（新）：OpenAI 相容客戶端的網路層以前完全沒有測試。用真的 `AsyncOpenAI` 加 `httpx.MockTransport`，涵蓋 §5 表裡 LLM 的每一列：不會好的錯誤只送一次、5xx 與傳輸錯誤送三次、額度用完不重試、限速只在對方指定短等待時重試一次、兩層重試不相乘。
- `test_genai_errors.py`（新）：每種 API 錯誤與兩種傳輸層錯誤的分類。
- `test_gemini_native_client.py`：既有 64 個測試只改了斷言（新的類別與代碼），行為的期待不變。

### P3 錄音評分器與 Whisper

| 改了什麼 | 位置 |
|---|---|
| 三個聽音檔的評分器共用的發請求方式：`send_evaluation()`（2 次嘗試、單次 90 秒、總共 120 秒）、`unusable_result()` | `backend/app/infrastructure/audio_evaluator/requests.py`（新） |
| Gemini 評分器：刪掉自己的迴圈與 `"503" in str(e)` 這類字串判斷，改用 `classify_genai` | `backend/app/infrastructure/audio_evaluator/gemini_client.py` |
| OpenAI、中轉站評分器：`AsyncOpenAI(max_retries=0)`，改用 `classify_openai` | `openai_client.py`、`proxy_client.py` |
| Whisper：`AsyncOpenAI(max_retries=0)`，改走 `call()`（2 次嘗試、單次 60 秒、總共 90 秒），錯誤是帶類型的 `STTServiceError` | `backend/app/infrastructure/stt/whisper_client.py` |
| 建構時缺金鑰、缺模型、缺伺服器網址 → `config` | 四個客戶端 |

行為的改變：

| 情況 | 原本 | 現在 |
|---|---|---|
| Gemini 評分器遇到 429 | 當成暫時性錯誤重試 3 次，最後是沒有類型的 `LLMServiceError` | 不重試，`LLMQuotaError`（`LLM_QUOTA`） |
| Gemini 評分器遇到連線類例外（不是 `APIError`） | 沒有攔，原樣漏出去 | 重試一次，仍失敗是帶類型的 `LLMServiceError` |
| Gemini 評分器判斷要不要重試 | 看例外文字裡有沒有 `503`、`429`、`UNAVAILABLE`、`high demand` | 看狀態碼與例外類別 |
| OpenAI、中轉站評分器、Whisper 的重試 | SDK 默默重試 2 次，log 沒有紀錄 | 共用呼叫層重試 1 次，每次失敗一行 log |
| 評分器的嘗試次數 | Gemini 3 次、其他靠 SDK | 都是 2 次 |
| 模型回了不能當分數的內容（空的、不是 JSON、缺欄位） | 沒有類型的 `LLMServiceError` | `LLM_UPSTREAM`（可以再試） |
| Whisper 的模型沒裝（服務回 404） | `STT_SERVICE_ERROR`，訊息一律附安裝方式 | `STT_CONFIG`，只有這種情況附安裝方式；連不上與逾時改附「請確認 Speaches 服務狀態」 |
| 中轉站評分器的音檔轉檔失敗 | 沒有類型 | `LLM_REJECTED`（重送同一段音檔也一樣） |

守門測試的清單加了 `infrastructure/audio_evaluator` 與 `infrastructure/stt`。

測試：`backend/tests/test_audio_eval_network.py`（新）。OpenAI 與中轉站評分器用同一組測試跑兩遍；Gemini 評分器另外測 429、看狀態碼不看字、連線類例外有被包起來；Whisper 測每種失敗的代碼、嘗試次數與提示。

TG 錄音評分回什麼訊息（`bot/handlers/voice.py`）還是用字串判斷，留到 P5 和其他呼叫端一起改。

### P4 AnkiConnect

| 改了什麼 | 位置 |
|---|---|
| 動作表與 `safe_to_resend(action, params)`：讀取、做兩次結果一樣、只能做一次三組；沒列的動作當成不能重送 | `backend/app/infrastructure/anki/resend.py`（新） |
| 客戶端改用共用的 httpx 設定：傳輸層不重試、連線逾時 5 秒；多一個不重用連線的客戶端給不能重送的動作用 | `backend/app/infrastructure/anki/client.py` |
| `_invoke` 改走 `call()`：3 次嘗試、等 0.5 秒再等 1 秒；會重試的是「連不上」與「送出後中斷或 5xx」（後者只限可以重送的動作）；等不到回應不重試 | 同上 |
| 回應不是 AnkiConnect 的 JSON 時拋 `ANKI_UPSTREAM`，不再讓解析錯誤原樣漏出去 | 同上 |
| 服務層替 Anki 錯誤補脈絡時沿用原本的類型（`kind=e.kind`） | `card_service.py`、`person_profile_fill.py`、`anki_model_manager.py`、`card_browse_service.py`、`media_commit.py` |

行為的改變：

| 情況 | 原本 | 現在 |
|---|---|---|
| Anki 沒開（連線被拒） | 自己 3 次 × 傳輸層 4 次 = 12 次連線，約 5.5 秒 | 3 次，約 1.5 秒；`ANKI_UNREACHABLE` |
| 主機或網路不通（連線逾時） | 傳輸層重試成 4 × 30 秒（`sync` 是 4 × 60 秒） | 3 次 × 5 秒；`ANKI_UNREACHABLE` |
| `addNote` 等不能重送的動作，送出後中斷、逾時或回 5xx | 中斷會重送（可能其實已經建好卡，重送後 Anki 回「重複」）；逾時是 `AnkiConnectTimeoutError` | 不重送；`ANKI_OUTCOME_UNKNOWN`，訊息請使用者先到 Anki 確認 |
| 可以重送的動作，送出後中斷或回 5xx | 中斷重送 3 次；5xx 不重試 | 都重試，共 3 次 |
| 等不到回應（可以重送的動作） | 不重試，`AnkiConnectTimeoutError` | 不變；代碼是 `ANKI_TIMEOUT` |
| HTTP 401／403／404／被轉址 | 「AnkiConnect HTTP 錯誤」 | `ANKI_CONFIG`，訊息指向 `ANKI_CONNECT_URL` 與 Cloudflare Access 的憑證 |
| 回應不是 AnkiConnect 的 JSON | 解析錯誤漏出去，變成 500 | `ANKI_UPSTREAM`（502） |
| Anki 回報動作錯誤 | `ANKI_SERVICE_ERROR` | `ANKI_REJECTED`（P1 起） |

和設計書寫的不同或補充的地方：

- **`storeMediaFile` 不是無條件可重送**：只有在會蓋掉同名檔案時（`deleteExisting`，預設值）才算；不蓋掉的話 Anki 會替第二次寫入另取檔名，多出一個檔案。
- **`multi` 看它包的動作**：每個子動作都可以重送才可以重送；巢狀的 `multi`、空的、格式不對的都當成不能。儀表板的 `multi` 全是讀取，所以照常重試。
- **不能重送的動作等不到回應時是 `ANKI_OUTCOME_UNKNOWN`，不是 `ANKI_TIMEOUT`**：兩者對使用者的意思不同（前者要先確認，後者可以直接再試）。所以這種情況拋的是 `AnkiConnectError`，不是 `AnkiConnectTimeoutError`。
- **HTTP 4xx（401／403／404 以外）對到 `rejected`，類別因此是 `AnkiActionError`**：例如代理因為檔案太大回 413。
- **告警（`bot/alerts.py`）沒有改用共用的 httpx 設定**：它只送一次、不重試，P0 已經把它的 log 處理好；現在的寫法沒有問題，就不動它。
- **儀表板與同步紀錄的分類不變**：`sync_failure_kind` 與儀表板的 `ANKI_UNREACHABLE`／`ANKI_ERROR`／`TIMEOUT` 仍依例外類別判斷。

守門測試的清單加了 `infrastructure/anki` 與 `services` 裡的 Anki 錯誤；補脈絡時用 `kind=` 沿用類型的寫法算合格。

測試：`backend/tests/test_anki_client_network.py`（新）。`_invoke` 的網路層以前沒有測試（既有測試都把 `_invoke` 整個換掉）。涵蓋：

- 客戶端送出的每個動作都列在動作表裡（從原始碼掃出動作名稱比對）。
- 可以重送的動作走連線池、不能重送的走新連線。
- 連不上：任何動作都重試。送出後中斷：可以重送的重試；不能重送的只送一次、報「結果不確定」。
- 逾時不重試；各種 HTTP 狀態碼的代碼；回應不是 JSON；`multi` 依子動作決定；`sync_issue` 仍然認得出來。

### P5 呼叫端改看失敗類型

後端：

| 改了什麼 | 位置 |
|---|---|
| TG 錄音評分失敗的訊息改依失敗類型（一張對照表），不再比對 `503`、`429`、`quota` 這些字；設定有誤時指向 `/setconfig` | `backend/app/bot/handlers/voice.py` |
| TG 人脈卡 LLM 失敗的訊息多三種：設定有誤（叫使用者改設定，不是再按一次）、模型不接受這個請求、暫時連不上或沒有回應 | `backend/app/bot/handlers/person_profile.py` |
| TG 建單字卡的提示改看失敗類型：連不上才說「確認 Anki 已開啟」，等不到回應說「是否卡在對話框」，其他類型不加提示（「結果不確定」的訊息自己會請使用者先到 Anki 確認） | `backend/app/bot/handlers/fsm/vocabulary_fsm.py` |
| 建卡草稿的失敗多記 `kind`、`retryable` | `backend/app/services/create_session.py`、`backend/app/schemas/drafts.py` |

前端：

| 改了什麼 | 位置 |
|---|---|
| `describeApiError()` 帶出 `kind`、`retryable`；新增 `failureAdvice(kind)`：每種失敗類型的下一步 | `frontend/src/lib/apiError.ts` |
| 查詢的重試條件：後端說再試也沒用（`retryable: false`）時不重試 | 同上（`retryTransient`） |
| 寫入失敗的標題：後端說了失敗類型時以它為準。連不上、設定有誤、額度用完、被限速、被拒絕都是「無法○○」（確定沒寫入）；逾時、對方出錯、送出後中斷才是「結果未知」 | 同上（`failureTitle`），六個呼叫端多傳 `info.kind` |
| 面板裡的錯誤提示多一行下一步 | `frontend/src/components/shared/ErrorNote.tsx` |
| 建卡草稿生成失敗：有失敗類型時顯示該類型的下一步，不再一律寫「可以直接重試」 | `frontend/src/components/create/PreviewCreate.tsx` |
| 人脈卡「AI 分析與話題」失敗的提示：模型設定有誤或不接受請求時叫使用者換模型；額度用完、暫時性的問題各有說法。原本用「是不是 502」猜是不是 LLM 的錯 | `frontend/src/components/notes/PersonTopicsDialog.tsx` |
| 型別：`ErrorResponse` 與草稿的 `error` 多 `kind`、`retryable` | `frontend/src/types/api.ts` |

和設計書寫的不同或補充的地方：

- **TG 錄音評分的字串判斷整個拿掉了**，沒有留後備：三個評分器與 Whisper 在 P3 都已經改成帶類型的錯誤，沒有類型的錯誤就顯示通用訊息。
- **`useNoteAction` 失敗後照樣重新讀筆記**：就算確定沒寫入也重讀，多讀一次無害，省得分情況。
- **自動存檔失敗的分類（`classifySaveError`）沒有動**：存草稿狀態不經過對外服務。

測試：

- `backend/tests/test_bot_replies.py`：錄音評分每種失敗類型的訊息（含「訊息裡有 429、quota、503 也只看類型」）；建單字卡多了「結果不確定」與「設定有誤」。
- `backend/tests/test_person_profile_topics.py`：LLM 失敗的訊息依類型。
- `backend/tests/test_drafts.py`：草稿記下 `kind`、`retryable`。
- `frontend/src/lib/apiError.test.ts`：`kind`、`retryable` 的整理；`retryable: false` 不重試；哪些類型算「確定沒寫入」；每種類型都有下一步。

### P6 生成腳本

| 改了什麼 | 位置 |
|---|---|
| 腳本怎麼讀後端的失敗回應、決定下一步：`read_failure()`、`grade()`、`worth_resending()` | `backend/scripts/common/backend_errors.py`（新） |
| 後端呼叫器的重送條件改用 `worth_resending()`；連線逾時 10 秒（等回應仍然不設上限） | `backend/scripts/fastapi_client/JP_VerbPair/pipeline_components/backend_api_client.py` |
| 兩支生成腳本的分級改用 `grade()` | `JP_VerbPair/generate_child_cards.py`、`JP_CoreVerb/generate_child_cards.py` |

`grade()` 的規則（由上往下，先符合的算）：

| 判定 | 條件 | 腳本做什麼 |
|---|---|---|
| `pause` | `kind` 是 `quota` 或 `rate_limited` | 暫停 60 秒，做下一句（不變） |
| `skip` | `error_code` 是 `LLM_REFUSAL` 或 `LLM_RETRY_EXHAUSTED`，或訊息裡有跳句識別字串、`PROHIBITED_CONTENT` | 記失敗，做下一句（不變） |
| `stop` | `kind` 是 `config` | **中止腳本**（新） |
| `pause` | 回應沒有錯誤代碼，而且訊息裡有 `429` 或 `Quota` | 同上面的 `pause` |
| `server_error` | 狀態碼 ≥ 500 | 記失敗、等 3 秒，做下一句（不變） |
| `unexpected` | 其他 | 中止腳本（不變） |

行為的改變：

| 情況 | 原本 | 現在 |
|---|---|---|
| 後端回 502，而且說再試也沒用（額度用完、設定有誤、拒答、建卡結果不確定） | tenacity 重送 3 次（等 4～15 秒），之後才輪到腳本的分級 | 不重送，直接分級 |
| 後端回 502／503／504，沒說再試沒用（暫時性的失敗、代理自己的錯誤頁） | 重送 3 次 | 不變 |
| 連不上後端 | 沒有連線逾時，會一直卡著；`ConnectError` 不重送 | 連線逾時 10 秒；重送 3 次（請求沒送到，重送安全） |
| 設定有誤（金鑰錯、模型名錯、Cloudflare Access 憑證沒過） | 當成一般的 5xx：每一句都記成失敗、跳過 | 中止腳本，請使用者修正設定 |
| 有錯誤代碼、又不是額度的錯誤，訊息裡碰巧有 `429` | 暫停 60 秒 | 照它的類型處理 |

和設計書寫的不同或補充的地方：

- **問題 E 的修法**：原本「逾時會重送」那一條因為 `timeout=None` 永遠不會觸發。沒有改成「等回應也設上限」：這個請求會建卡，後端可能還在處理，逾時後重送會多生成一次。改成只設連線逾時，並只在「連不上」時重送。
- **暫時性的失敗腳本還是會重送**：後端的重試是秒級的；腳本這一層等 4～15 秒，是更長的時間尺度，留著。最壞情況從 27 次請求降到 9 次（腳本 3 次 × 後端 3 次），而且只發生在真的可能恢復的失敗。
- **字串比對留作後備**：回應沒有錯誤代碼時（代理的錯誤頁、舊版後端）才看額度類的字；內容類的字每個回應都看，因為中轉站可能把安全封鎖寫在別種錯誤的訊息裡。
- **`feat/game-decks` 分支也改了這兩支生成腳本**（加 `--game` 等）：兩邊改的區段不同，但合併時要留意。

測試：`backend/tests/test_script_backend_errors.py`（新）。用後端真的會拋的例外組出回應，確認每一種的判定與要不要重送；另外測沒有錯誤欄位的回應、欄位型別不對的回應、傳輸層的例外。

### 收尾審查（P1～P6 全部做完之後）

P1～P6 的 6 個 commit 一起審：程式碼、靜默失敗、測試、型別設計四個面向各一位審查者，修完之後再審註解。以下是照審查修的地方。前面各階段的紀錄和這裡不同時，以這裡為準。

**錯誤類別（改了 P1 的做法）**

| 改了什麼 | 位置 |
|---|---|
| `FailureKind` 搬到自己的檔案，多了 `may_have_run`（逾時、對方出錯、送出後中斷這三種，請求可能已經被執行） | `backend/app/core/exceptions/failure_kind.py`（新） |
| 每個專案錯誤都讀得到 `kind` 與 `retryable`（不是對外服務的失敗時是 `None`）。原本四個地方用 `getattr(x, "kind", None)`，都改成直接讀 | `core/exceptions/base.py`、`main.py`、`create_session.py`、`voice.py`、`person_profile.py` |
| 類別和類型對不上時直接報錯：`LLMServiceError("…", kind=QUOTA)` 拋 `ValueError`（要用 `.of()`，它會挑 `LLMQuotaError`）；內容類別（拒答、重試用盡）不能帶類型 | `core/exceptions/outbound.py` |
| 類別的宣告在定義時檢查：`default_kind` 不在 `kinds` 裡、內容類別宣告了類型、同一層有兩個類別代表同一種類型，都是 `TypeError` | 同上 |
| 替另一個錯誤補脈絡改用 `X.rewrap(原錯誤, 訊息)`，取代 P4 的 `X(訊息, kind=e.kind)`：類型和代表它的類別一起沿用 | `card_service.py`、`person_profile_fill.py` |
| `ErrorResponse.from_error()` 是把錯誤變成回應的唯一地方；`kind` 欄位的型別是 `FailureKind` | `schemas/card.py`、`main.py` |

**呼叫層與分類器**

| 改了什麼 | 位置 |
|---|---|
| `Failure` 不接受自相矛盾的描述：「沒有被執行」的類型不能標成可能已執行；`OUTCOME_UNKNOWN` 只能由 `as_outcome_unknown()` 產生；等待秒數要是有限的非負數 | `infrastructure/outbound/failure.py` |
| `RetryPolicy.retry_on` 只能是「連不上、逾時、對方出錯」的子集（設定有誤、額度用完再送也一樣；被限速由 `max_retry_after` 管） | 同上 |
| `Target` 只收服務根類別（`LLMServiceError` 這一層） | `infrastructure/outbound/calls.py` |
| 放棄的那一行 log 多了 `chain=…`：整條原因鏈的類別名（SDK 會把 httpx 的例外包起來，真正的原因在裡面） | 同上 |
| 訊息裡的網址連 `user:password@` 也拿掉 | `infrastructure/outbound/failure.py` |
| `Retry-After: nan`、`inf` 當成沒有指定（NaN 和任何數比較都是 False，會繞過 20 秒的上限） | `httpx_errors.py`、`openai_errors.py` |
| OpenAI SDK 的連線錯誤依原因分類；原因不是 httpx 的錯誤時（SDK 連程式錯誤也會包進來）不分類、不重試 | `llm/openai_errors.py` |
| Google 的 OpenAI 相容端點回的 429 裡有 `RESOURCE_EXHAUSTED` 時算額度用完（和 Gemini 原生客戶端一致，D2） | 同上 |

**LLM 的 300 秒總時限涵蓋整次生成（D3）**

原本總時限是「每一次內容層嘗試」各 300 秒：內容是空的或不是合法 JSON 時會重試 3 次，最壞要等 900 秒。現在從這次生成開始起算，每個請求拿到的是剩下的時間；時限過了就不再送請求，報 `LLM_TIMEOUT`（訊息不含跳句識別字串，也不含 `Quota`）。

位置：`llm/failures.py` 的 `generation_started()`、`policy_for_rest_of()`；`llm/client.py`、`llm/gemini_native_client.py`。

**AnkiConnect**

| 改了什麼 | 位置 |
|---|---|
| 儀表板用 `multi` 送的三個統計動作（`getDeckStats`、`getNumCardsReviewedToday`、`getNumCardsReviewedByDay`）漏列在重送表：整批被當成不能重送，中斷後不重試，還改走不重用連線的客戶端。已補上 | `anki/resend.py` |
| 沒列在表上的動作送出時記一行 WARNING（行為不變：當成不能重送） | `anki/client.py`、`resend.py` 的 `unknown_actions()` |
| Cloudflare 的 521／522／523／530（連不上來源）算 `unreachable`：請求沒送到 Anki，任何動作都可以再送，建卡也不會被說成「結果不確定」 | `anki/client.py` 的 `classify_anki()` |
| 502／503／504 的訊息加一句「多半是電腦版 Anki 沒開，或通道中斷」 | 同上 |
| 不能重送的動作得到看不懂的 200（代理自己的頁面）：原本是 `ANKI_UPSTREAM`（可以再試），現在是 `ANKI_OUTCOME_UNKNOWN` | 同上 |
| 「結果不確定」的訊息把「請先到 Anki 確認結果」放在最前面（這則訊息常被截短或加前綴） | 同上 |
| `storeMediaFile` 的 `deleteExisting` 照 AnkiConnect 的看法用真假值判斷 | `anki/resend.py` |

**「結果不確定」不再被說成失敗**

建卡的請求送出後才中斷時，卡片可能已經建好。原本這種情況一路被寫成「建立失敗，請用 /newcard 重新開始」，照著做會多一張卡。

| 地方 | 現在 |
|---|---|
| `card_service.create_note` | 訊息開頭是「建立卡片的結果不確定」；類型一路保留到 API 回應 |
| TG 單字卡、對話卡、糾錯卡 | 「⚠️ 卡片可能已經建立…請先到 Anki 搜尋確認；沒有的話再用 /newcard 重新開始」。三個流程共用 `bot/utils/texts.py` 的 `create_failure_text()`；對話卡原本只接 `AnkiConnectError`，服務層補過脈絡的錯誤會漏掉 |
| 生成腳本 | `grade()` 判成 `stop`（見下表） |
| 網頁 | `failureAdvice()`：「不確定有沒有寫入：請先到 Anki 確認結果，不要直接重做」 |

**生成腳本的分級（取代 P6 的表）**

| 判定 | 條件 | 腳本做什麼 |
|---|---|---|
| `pause` | `kind` 是 `quota` 或 `rate_limited` | 暫停 60 秒，做下一句 |
| `stop` | `kind` 是 `outcome_unknown` | **中止**：請先到 Anki 確認這一句的卡片有沒有建立 |
| `skip` | `error_code` 是 `LLM_REFUSAL` 或 `LLM_RETRY_EXHAUSTED`，或訊息裡有跳句識別字串、`PROHIBITED_CONTENT` | 記失敗，做下一句 |
| `stop` | `kind` 是 `config`；或代碼是 `ANKI_` 開頭而且 `kind` 是 `unreachable`、`timeout` | **中止**：設定有誤，或 Anki 沒開、卡住。每一句都會一樣失敗，而且不是句子的問題，不能一句一句記成失敗 |
| `pause` | 回應沒有錯誤代碼，而且訊息裡有 `429` 或 `Quota` | 同上面的 `pause` |
| `server_error` | 狀態碼 ≥ 500 | 記失敗、等 3 秒，做下一句 |
| `unexpected` | 其他 | 中止 |

中止時印的原因由 `stop_reason()` 給，三種各有各的下一步。

**其他呼叫端**

| 改了什麼 | 位置 |
|---|---|
| 草稿的失敗原因收成一個物件（`Draft.error`），狀態和原因一起改（`fail()`、`begin_generation()`），取代 P5 的四個分開的欄位 | `services/create_session.py` |
| 錄音評分失敗是「設定有誤」或「請求被拒」時附上原因（金鑰、模型名、端點，還是這段錄音的問題） | `bot/handlers/voice.py` |
| Whisper 回 401／403 時不再叫人去裝模型（只有 404 才是模型沒裝），改說檢查 `STT_SERVER_URL` 與金鑰 | `stt/whisper_client.py` |
| 中轉站評分器：FFmpeg 啟動不了是 `LLM_CONFIG`（伺服器的設定問題），不是「這段音訊轉不了」 | `audio_evaluator/proxy_client.py` |

**前端**

| 改了什麼 | 位置 |
|---|---|
| 後端送來這個版本的網頁不認得的失敗類型時，當成沒有類型（退回看狀態碼）。原本不認得的類型會被當成「確定沒有寫入」 | `lib/apiError.ts` 的 `isFailureKind()` |
| 「下一步」和「請求有沒有可能已執行」放在同一張表，加一種類型時型別會要求兩個都填 | 同上 |
| 下一步依服務不同：設定有誤時只有 LLM 叫人去工具設定頁；Anki 說檢查 `ANKI_CONNECT_URL`，語音轉文字說檢查後端的 STT 設定 | `failureAdvice(kind, errorCode)` |
| 生成失敗的「可以直接重試」：後端明說再試也沒用時（例如內容被模型拒絕）改成「請改了輸入再試」 | `generationRetryHint()`、`PreviewCreate.tsx` |
| `FailureKind` 型別搬到 `types/api.ts`；草稿的 `error` 用 `ErrorResponse` 的同名欄位 | `types/api.ts` |

**沒有照改的**

- `FieldMismatchError`（寫入模型沒有的欄位，400）繼承 `AnkiServiceError`，但不是對外請求的失敗。它沒有類型、代碼維持 `FIELD_MISMATCH`，這次不動它的繼承關係。
- 當機告警（`bot/alerts.py`）自己建 httpx 客戶端：它要在其他元件都壞掉時也送得出去，留到 P7 一起看。守門測試把它列在允許清單，附原因。

**測試**

- `backend/tests/test_outbound_coverage.py`（重寫）：守門測試改用 `ast` 掃整個 `app/`，不再靠資料夾清單與正規表示式。檢查：服務根類別都帶著類型建立；OpenAI SDK 客戶端都是 `max_retries=0`；httpx 客戶端只在共用工廠建立；app 裡每個 AnkiConnect 動作（含服務層 `multi` 的子動作）都在重送表；儀表板的 `multi` 可以重送；前端的 `FailureKind` 與 `mayHaveRun` 和後端一致。
- `backend/tests/test_outbound_invariants.py`（新）：每個類別 × 每種類型能不能建立；宣告寫錯在定義時報錯；`Failure`、`RetryPolicy`、`Target` 的規則；各服務的政策數值（改數字要回頭改 §9）；300 秒總時限。
- `test_anki_client_network.py`：Cloudflare 狀態碼、閘道訊息、看不懂的 200、沒列的動作、建卡經服務層仍是「結果不確定」。
- `test_llm_client_network.py`：連線錯誤依原因分類、`RESOURCE_EXHAUSTED`、總時限涵蓋內容層重試（真的走客戶端）。
- `test_audio_eval_network.py`：Whisper 401／403 的訊息、FFmpeg 啟動不了。
- `test_claude_code_client.py`、`test_antigravity_client.py`：既有的失敗測試多驗錯誤代碼（原本只驗訊息）。
- `test_bot_replies.py`、`test_script_backend_errors.py`、`frontend/src/lib/apiError.test.ts`：上面各項的行為。

**註解審查（上面都修完之後）**

- 中轉站評分器：FFmpeg 完全沒裝時，`FfmpegClient()` 拋的是 `FileNotFoundError`，原本沒有被接住、會原樣漏出去；現在和「啟動不了」一樣是 `LLM_CONFIG`。
- 其餘是說明和程式對不上的地方，只改文字：`AnkiActionError` 也涵蓋代理回的 4xx（401／403／404／407／429 以外）；`_invoke` 會拋的代碼補上 `ANKI_RATE_LIMITED` 與 407；`RetryPolicy.retry_on` 不管限速；腳本現在先看 `error_code`、子字串只是後備；錯誤回應有五個欄位；LLM 的 `deadline` 涵蓋整次生成。

後端 3553 個測試通過，前端 635 個通過。
