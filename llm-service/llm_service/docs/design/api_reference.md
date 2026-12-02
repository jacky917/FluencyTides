# LLM 服務 API 契約

| 欄位 | 內容 |
|---|---|
| **契約版本** | 1.0（`GET /health` 的 `contract_version`） |
| **機器可讀的規格** | 同目錄的 `openapi.json`，由 `scripts/export_openapi.py` 從程式匯出；有測試確保它和實作一致 |
| **適用對象** | 要呼叫這個服務的應用。這份文件不講服務內部怎麼實作 |

這份文件描述呼叫端可以依賴的行為。文件沒寫的行為都可能改變，不要依賴。

---

## 1. 這個服務做什麼

把「一個已經選好的端點＋模型＋effort，要它生成」這件事做成 HTTP 服務。

- **服務負責的**：模型商的金鑰與命令列工具的登入憑證、各家 SDK 與命令列的呼叫方式、網路層與內容層的重試、結構化輸出的修復重試、失敗的分類與訊息。
- **呼叫端負責的**：提示詞、JSON Schema、要用哪個端點與模型（或設一次預設模型，之後不指定）、生成結果的業務驗證。

名詞：

| 名詞 | 意思 |
|---|---|
| 端點（endpoint） | 一家可以呼叫的服務：一個中轉站、一把 Google 金鑰、一個本機的命令列工具。以唯一的 ID 識別 |
| 白名單 | 每個端點可以選的「模型＋effort」組合，寫在服務的 `.env` |
| effort | 思考深度。只有部分端點類型支援（看 `GET /v1/endpoints` 的 `supports_effort`） |
| 模型標籤 | `(端點)模型@effort` 形式的字串，用來記錄「這是哪個模型生成的」 |
| 應用 | 一個呼叫端。每個應用一把 API key |

---

## 2. 共通約定

### 2.1 位址與版本

- Docker 網路內的位址是 `http://llm-service:8100`。服務不經外網對外。
- 路徑前綴 `/v1`。`GET /health` 沒有前綴。
- **相容的變更**（不升 `contract_version`）：新增端點、新增選填的請求欄位、回應新增欄位、新增錯誤訊息的措辭。呼叫端要忽略不認得的回應欄位。
- **破壞性的變更**（升 `contract_version`，並同步改呼叫端）：欄位改名或移除、收緊可接受的範圍、改狀態碼、改 `error_code` 的規則。

### 2.2 認證

除了 `GET /health`，每個請求都要帶：

```text
Authorization: Bearer <這個應用的 key>
```

- 每個應用一把 key，各自有可以用的端點清單。清單以外的端點，這把 key 看不到也用不了。
- 沒帶 key、格式不對或 key 不正確：`401`。
- 這把 key 不能做這件事（用清單以外的端點、沒有管理權限卻要改共用的預設）：`403`。
- 服務沒有設定任何 key 時，所有需要認證的請求都回 `401`。

### 2.3 內容格式

- 請求與回應都是 UTF-8 的 JSON（`Content-Type: application/json`）。
- 請求 body 有不認得的欄位時回 `422`，避免欄位名拼錯卻被悄悄忽略。

### 2.4 錯誤

**所有**錯誤回應（包含 401、403、404、422、500）都是同一個格式：

```json
{
  "error_code": "LLM_CONFIG",
  "message": "模型 'sonnet' 不在 LLM 端點 'claude-code' 的白名單內（可用：opus@low|high、haiku）。",
  "kind": "config",
  "retryable": false,
  "details": null
}
```

| 欄位 | 說明 |
|---|---|
| `error_code` | 機器可讀的代碼，見 §5 |
| `message` | 人類可讀的訊息。請原樣顯示或記錄，不要改寫、不要加前綴 |
| `kind` | 失敗類型，八種之一（§5.1）；內容問題與沒有分類的失敗為 `null` |
| `retryable` | 同樣的請求稍後再送有沒有機會成功；不知道時為 `null`。**只有 `false` 是可以依賴的訊號** |
| `details` | 除錯用的額外細節，通常是 `null` |

**呼叫端一律看 body，不看狀態碼。** 只有 body 不是這個格式時（中間的代理回了錯誤頁、服務崩潰），才看狀態碼。

狀態碼：

| 情況 | 狀態碼 | `error_code` |
|---|---|---|
| 生成失敗、設定有問題（端點不存在、模型不在白名單、金鑰沒設…） | 502 | `LLM_*`，見 §5 |
| 沒帶 key 或 key 不正確 | 401 | `LLM_CONFIG` |
| 這把 key 不能做這件事 | 403 | `LLM_CONFIG` |
| 請求的格式不對 | 422 | `LLM_REJECTED` |
| 路徑不存在、方法不對 | 404／405 | `LLM_REJECTED` |
| 服務內部錯誤 | 500 | `LLM_SERVICE_ERROR` |

---

## 3. 端點一覽

| 方法與路徑 | 用途 | 認證 |
|---|---|---|
| `GET /health` | 行程活著嗎、是哪一版 | 不用 |
| `GET /v1/endpoints` | 列出可以用的端點與白名單 | 要 |
| `GET /v1/status` | 各端點目前的狀態 | 要 |
| `GET /v1/defaults` | 查詢預設模型 | 要 |
| `PUT /v1/defaults/text` | 設定文字生成的預設模型 | 要 |
| `PUT /v1/defaults/audio` | 設定帶音檔的生成的預設模型 | 要 |
| `DELETE /v1/defaults/{slot}` | 拿掉用 API 設定的預設模型 | 要 |

生成用的端點（結構化、純文字、帶音檔）與試建檢查在後續版本加入，屬於相容的變更。

---

## 4. 各端點

### 4.1 `GET /health`

只代表行程活著，不打任何模型商。不用認證。

```json
{
  "status": "ok",
  "service": "llm-service",
  "version": "1.0.0",
  "contract_version": "1.0",
  "git_sha": "c408607"
}
```

`git_sha` 是映像對應的 git commit；本機執行時是 `unknown`。部署腳本用它確認新版已經上線。

### 4.2 `GET /v1/endpoints`

列出這把 key 可以用的端點。**不含金鑰與網址**，不打任何模型商。

```json
{
  "config_version": "sha256:9f2c…",
  "endpoints": [
    {
      "id": "claude-code",
      "type": "claude-code",
      "listed": true,
      "models": [
        { "name": "opus", "efforts": ["low", "high"] },
        { "name": "haiku", "efforts": [] }
      ],
      "audio_models": [],
      "audio_transport": null,
      "supports_effort": true,
      "default_effort": "high",
      "label": { "prefix": "(claude-code)", "strip_model_prefix": "claude-" },
      "max_duration_seconds": 1810,
      "ready": true,
      "problem": null
    }
  ],
  "skipped": [ { "id": "yinli", "reason": "API_KEY 未設定" } ]
}
```

| 欄位 | 說明 |
|---|---|
| `config_version` | 這份清單內容的雜湊。內容沒變就不會變；呼叫端有快取時用它判斷要不要換 |
| `endpoints[].id` | 端點 ID。請求裡的 `endpoint` 就填這個 |
| `endpoints[].type` | 端點類型：`openai`（OpenAI 相容）、`gemini-native`、`claude-code`、`antigravity` |
| `endpoints[].listed` | 呼叫端該不該把這個端點列為可選 |
| `endpoints[].models` | 文字生成的白名單。`efforts` 是空的表示這個模型不使用 effort |
| `endpoints[].audio_models` | 能聽音檔的模型。空的表示這個端點不能聽音檔 |
| `endpoints[].audio_transport` | `openai` 類送音檔的方式（`input_audio` 或 `image_url`）；其他類型為 `null` |
| `endpoints[].supports_effort` | 對這個端點的請求能不能帶 `effort` |
| `endpoints[].default_effort` | 請求沒給 effort、而模型在白名單裡寫了 effort 時會用的值 |
| `endpoints[].label` | 這個端點的標籤規則（§6） |
| `endpoints[].max_duration_seconds` | 一次呼叫最久會跑多久，不含排隊等待。**呼叫端的讀取逾時請設成這個值再加一點餘裕** |
| `endpoints[].ready`、`problem` | 靜態檢查的結果與沒通過的原因 |
| `skipped` | 服務的 `.env` 裡定義了、但設定有誤被跳過的端點（只列這把 key 可以用的） |

### 4.3 `GET /v1/status`

給儀表板與診斷用。不打任何模型商。

```json
{
  "service": "llm-service",
  "version": "1.0.0",
  "contract_version": "1.0",
  "git_sha": "c408607",
  "started_at": "2026-12-02T09:00:00+09:00",
  "app": "fluencytides",
  "endpoints": [
    {
      "id": "claude-code",
      "type": "claude-code",
      "ready": true,
      "problem": null,
      "in_flight": 0,
      "queued": 0,
      "concurrency": 2,
      "last_success_at": null,
      "last_failure_at": null,
      "last_failure_code": null,
      "detail": {}
    }
  ]
}
```

| 欄位 | 說明 |
|---|---|
| `app` | 這把 key 屬於哪個應用 |
| `endpoints[].in_flight`、`queued` | 正在執行與排隊等待的請求數 |
| `endpoints[].concurrency` | 這個端點同時可以跑幾個請求；超過的排隊等，不拒絕 |
| `endpoints[].last_success_at`、`last_failure_at`、`last_failure_code` | 服務啟動以來最近一次成功與失敗；還沒有時為 `null` |
| `endpoints[].detail` | 額外的資訊，例如命令列工具的路徑與版本 |

### 4.4 預設模型

服務記住「請求沒有指定端點與模型時用哪一個」。設一次，之後的請求就可以只帶提示詞。

預設有兩格：

| 格 | 用在哪裡 | 內容 |
|---|---|---|
| `text` | 文字生成（結構化、純文字） | 端點、模型、effort |
| `audio` | 帶音檔的生成 | 端點、模型（必須在音訊白名單內） |

每一格依三層查找，前面的優先：

| 層 | `source` | 怎麼設定 |
|---|---|---|
| 這把 key 自己的預設 | `app` | `PUT /v1/defaults/{slot}` |
| 整個服務共用的預設 | `service` | `PUT /v1/defaults/{slot}?scope=service`，這把 key 要有管理權限 |
| 服務 `.env` 的初始值 | `env` | 服務的管理者在 `.env` 設定 |

#### `GET /v1/defaults`

```json
{
  "version": 7,
  "text": {
    "endpoint": "claude-code",
    "model": "opus",
    "effort": "high",
    "omit_effort": false,
    "model_label": "(claude-code)opus@high",
    "source": "app",
    "updated_at": "2026-12-02T10:15:00+09:00",
    "updated_by": "fluencytides",
    "problem": null
  },
  "audio": null
}
```

| 欄位 | 說明 |
|---|---|
| `version` | 每次有人用 API 改預設就加一。服務 `.env` 的初始值變了不會改它 |
| 整格是 `null` | 這一格沒有任何一層設定過。這時候不指定模型的請求會回 `LLM_CONFIG` |
| `effort` | **實際會用的值**。設定時沒給 effort 的話，這裡顯示端點目前的預設 effort |
| `model_label` | 這個預設的模型標籤；預設現在用不了時為 `null` |
| `updated_at`、`updated_by` | 誰在什麼時候設的；`.env` 的初始值為 `null` |
| `problem` | 這個預設現在用不了的原因；正常為 `null` |

**預設壞掉時，服務不會悄悄換成別的模型。** 例如預設的模型後來被移出白名單：`problem` 會寫原因，靠預設的請求回 `LLM_CONFIG`，直到有人把預設改掉。

#### `PUT /v1/defaults/text`

```json
{ "endpoint": "claude-code", "model": "opus", "effort": "high", "omit_effort": false }
```

| 欄位 | 必填 | 說明 |
|---|---|---|
| `endpoint` | 是 | 端點 ID |
| `model` | 是 | 模型名。`(model, effort)` 必須在這個端點的白名單內 |
| `effort` | 否 | 沒給時由服務決定：白名單寫了 effort 的模型用端點的預設 effort，沒寫的就不傳 |
| `omit_effort` | 否 | `true` 表示明確不傳 effort。不能和 `effort` 同時給（422） |

- 寫入前會做靜態檢查（端點存在、這把 key 可以用、模型與 effort 在白名單內），不花額度。沒通過回 `LLM_CONFIG`（502）或 403，**原本的值不動**。
- 成功回 200，body 和 `GET /v1/defaults` 相同。
- 之後才到的請求用新的預設；已經在跑的不受影響。
- 查詢參數 `scope`：`app`（預設值）改這把 key 自己的；`service` 改整個服務共用的，沒有管理權限時回 403。

#### `PUT /v1/defaults/audio`

```json
{ "endpoint": "audio", "model": "gemini-3.5-flash" }
```

模型必須在端點的音訊白名單（`audio_models`）內。其餘和文字那一格相同。

#### `DELETE /v1/defaults/{slot}`

`slot` 是 `text` 或 `audio`。拿掉這把 key 自己設的值（`scope=service` 時拿掉共用的值），退回下一層。本來就沒設也回 200。服務 `.env` 的初始值不能用 API 拿掉。

---

## 5. 錯誤代碼

### 5.1 請求失敗：`LLM_{類型}`

| `kind` | `error_code` | 意思 | `retryable` |
|---|---|---|---|
| `unreachable` | `LLM_UNREACHABLE` | 請求沒有送到模型商（連線被拒、DNS、連線階段逾時） | `true` |
| `timeout` | `LLM_TIMEOUT` | 連上了，但等不到回應 | `true` |
| `outcome_unknown` | `LLM_OUTCOME_UNKNOWN` | 送出後中斷，而這個動作重送不安全 | `false` |
| `rate_limited` | `LLM_RATE_LIMITED` | 太頻繁，等一下就好 | `true` |
| `quota` | `LLM_QUOTA` | 額度用完 | `false` |
| `config` | `LLM_CONFIG` | 金鑰、權限、模型名、網址、執行檔或白名單設定有誤 | `false` |
| `rejected` | `LLM_REJECTED` | 對方看懂了，但拒絕這個輸入 | `false` |
| `upstream` | `LLM_UPSTREAM` | 模型商出錯（5xx、看不懂的回應、連線中途斷掉） | `true` |

### 5.2 內容問題：沒有類型

| `error_code` | 意思 | `kind` | `retryable` |
|---|---|---|---|
| `LLM_REFUSAL` | 模型因為安全政策拒答。同樣的內容再送還是會被拒 | `null` | `false` |
| `LLM_RETRY_EXHAUSTED` | 重試用完了，還是沒有合格的輸出（空內容、壞 JSON、不符合 schema）。再生成一次有機會合格 | `null` | `true` |
| `LLM_SERVICE_ERROR` | 沒有分類的失敗。正常不該出現 | `null` | `null` |

---

## 6. 模型標籤

標籤的規則是：`label.prefix`＋去掉 `label.strip_model_prefix` 的模型名＋（有 effort 生效時）`@effort`。

| 端點 ID | 模型 | 生效的 effort | 標籤 |
|---|---|---|---|
| `claude-code` | `opus` | `high` | `(claude-code)opus@high` |
| `claude-code` | `claude-opus-5` | `medium` | `(claude-code)opus-5@medium` |
| `claude-code` | `haiku` | 沒有 | `(claude-code)haiku` |
| `yinli` | `deepseek-chat` | 沒有 | `(yinli)deepseek-chat` |
| `google` | `gemini-3.1-pro-preview` | 沒有 | `gemini-3.1-pro-preview` |

- ID 是 `google` 或 `openai` 的端點不加前綴（`prefix` 是空字串）。
- 呼叫端需要在呼叫之前就知道標籤時，用 `GET /v1/endpoints` 的 `label` 與 `default_effort` 自己算；需要記錄「實際是哪個模型生成的」時，用生成回應裡的 `model_label`。
