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

- 請求與回應都是 UTF-8 的 JSON（`Content-Type: application/json`）。只有帶音檔的生成（§4.7）的請求是 `multipart/form-data`。
- 請求 body 有不認得的欄位時回 `422`，避免欄位名拼錯卻被悄悄忽略。

### 2.4 請求 ID

生成用的請求可以帶 `request_id`（建議用 UUID）。服務的 log、命令列呼叫的審計紀錄與回應都帶著它；沒帶時服務自己產生一個。

`request_id` 只能用英數字與 `. _ : -`，最多 128 個字元；不合的話回 `422`（`LLM_REJECTED`），請求不會開始。它會原樣寫進 log 與審計紀錄，所以不收換行或其他控制字元。

- 成功的回應：body 的 `request_id`，以及 `X-Request-ID` 標頭。
- 錯誤的回應：`X-Request-ID` 標頭（錯誤的 body 格式是固定的，不放請求 ID）。

出問題時，用這個 ID 就能在兩邊的 log 對到同一個請求。

### 2.5 等待時間與排隊

生成預設是**同步**的：連線開著，等到結果回來。沒辦法讓一條連線開這麼久的呼叫端（瀏覽器、中間有代理會切斷長請求）改用非同步模式（§4.9）。

- 一次呼叫最久會跑多久，看 `GET /v1/endpoints` 的 `max_duration_seconds`。HTTP 類的端點約 300 秒；命令列類的端點可以到 1810 秒以上，平常是幾十秒。
- 每個端點同時只跑固定數量的生成（`GET /v1/status` 的 `concurrency`），超過的排隊等，不會被拒絕。排隊的時間不算在 `max_duration_seconds` 裡。
- **呼叫端的讀取逾時請設成 `max_duration_seconds` 再加一點餘裕。** 連線逾時則可以設得很短（幾秒）。
- 同步模式下連線中途斷掉，結果就丟了：服務那邊命令列的呼叫仍然會跑完，但呼叫端拿不到結果。非同步模式沒有這個問題。

### 2.6 重試

服務自己會重試：連不上模型商、逾時、對方出錯時在網路層重試；空內容、壞 JSON、拒答時在內容層重試。這些都做完才會回錯誤。

呼叫端要重試的只有一種情況：**請求根本沒有送到服務**（連線被拒、DNS 失敗、連線階段逾時）。其他情況請不要自動重送：

- 等回應等到逾時、或送出後連線中斷：服務可能還在跑，重送會多花一次額度。
- 服務回了錯誤：照 `retryable` 決定要不要稍後由上層重試，不要在 HTTP 客戶端這一層立刻重送。

### 2.7 錯誤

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
| 音檔太大 | 413 | `LLM_REJECTED` |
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
| `POST /v1/structured` | 結構化 JSON 生成 | 要 |
| `POST /v1/text` | 純文字生成 | 要 |
| `POST /v1/audio/structured` | 帶音檔的結構化 JSON 生成 | 要 |
| `GET /v1/requests/{request_id}` | 查非同步請求的結果 | 要 |
| `POST /v1/check` | 試建檢查：這個組合能不能用 | 要 |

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
| `endpoints[].type` | 端點類型：`openai`（OpenAI 相容）、`openai-native`（OpenAI 官方 API）、`gemini-native`、`anthropic`（Anthropic API）、`claude-code`、`antigravity`。之後可能再增加，呼叫端遇到不認得的類型時照一般的端點處理 |
| `endpoints[].listed` | 呼叫端該不該把這個端點列為可選 |
| `endpoints[].models` | 文字生成的白名單。`efforts` 是空的表示這個模型不使用 effort |
| `endpoints[].audio_models` | 能聽音檔的模型。空的表示這個端點不能聽音檔 |
| `endpoints[].audio_transport` | `openai` 類送音檔的方式（`input_audio` 或 `image_url`）；其他類型為 `null`（`openai-native` 固定用 `input_audio`、`gemini-native` 用 inline data，不需要這個欄位） |
| `endpoints[].supports_effort` | 對這個端點的請求能不能帶 `effort` |
| `endpoints[].supports_text` | 這個端點能不能用 `POST /v1/text` 生成純文字。目前命令列類的端點（`claude-code`、`antigravity`）是 `false` |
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
  "audio": null,
  "problem": null
}
```

| 欄位 | 說明 |
|---|---|
| `version` | 每次有人用 API 改預設就加一。服務 `.env` 的初始值變了不會改它 |
| 整格是 `null` | 這一格沒有任何一層設定過。這時候不指定模型的請求會回 `LLM_CONFIG` |
| `effort` | **實際會用的值**。設定時沒給 effort 的話，這裡顯示端點目前的預設 effort |
| `model_label` | 這個預設的模型標籤；預設現在用不了時為 `null` |
| `updated_at`、`updated_by` | 誰在什麼時候設的；`.env` 的初始值為 `null` |
| `problem`（格裡的） | 這個預設現在用不了的原因；正常為 `null` |
| `problem`（最外層的） | 服務的預設模型狀態檔讀不出來時的原因；正常為 `null`。這時每一格都是空的，而且**不會退回 `.env` 的初始值**：那份檔案裡可能有管理員設的預設，改用 `.env` 等於悄悄換模型。靠預設的請求回 `LLM_CONFIG`，直到狀態檔修好（重啟服務），或有人重新設定預設（寫入前，讀不出來的檔案會先複製一份 `defaults.json.unreadable-<時間>`） |

**預設壞掉時，服務不會悄悄換成別的模型。** 例如預設的模型後來被移出白名單：`problem` 會寫原因，靠預設的請求回 `LLM_CONFIG`，直到有人把預設改掉。

#### `PUT /v1/defaults/text`

```json
{ "endpoint": "claude-code", "model": "opus", "effort": "high", "omit_effort": false }
```

| 欄位 | 必填 | 說明 |
|---|---|---|
| `endpoint` | 是 | 端點 ID |
| `model` | 是 | 模型名。`(model, effort)` 必須在這個端點的白名單內 |
| `effort` | 否 | 沒給時由服務決定：白名單寫了 effort 的模型用端點的預設 effort，沒寫的就不傳。會去掉前後空白、轉成小寫；空字串回 `422` |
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

### 4.5 `POST /v1/structured`

用指定的端點、模型與 effort（或預設模型）生成一份符合 JSON Schema 的 JSON。

請求：

```json
{
  "endpoint": "claude-code",
  "model": "opus",
  "effort": "high",
  "omit_effort": false,
  "system_prompt": "你是一位專業的日語教師……",
  "user_prompt": "……",
  "response_schema": { "type": "object", "properties": { "word": { "type": "string" } }, "required": ["word"] },
  "request_id": "5b0c5a0e-0d1c-4f0a-9a43-1f0e8a6f0c11",
  "metadata": { "route_key": "jp_verb_pair" }
}
```

| 欄位 | 必填 | 說明 |
|---|---|---|
| `endpoint` | 否 | 端點 ID。**和 `model` 一起給，或兩個都不給**：都不給就用預設模型（§4.4）；只給一個是 422 |
| `model` | 否 | 模型名。`(model, effort)` 必須在這個端點的白名單內，否則 `LLM_CONFIG` |
| `effort` | 否 | 思考深度。有給 `model` 時才能給。會去掉前後空白、轉成小寫再比對；空字串或超過 32 個字元回 `422`。沒給時由服務決定（見下） |
| `omit_effort` | 否 | `true` 表示明確不傳 effort。有給 `model` 時才能給，而且不能和 `effort` 同時給 |
| `system_prompt` | 是 | 系統提示，原樣交給模型 |
| `user_prompt` | 是 | 使用者輸入，原樣交給模型 |
| `response_schema` | 是 | JSON Schema。可以直接給 Pydantic 的 `model_json_schema()`；`$defs`／`$ref` 由服務展平 |
| `request_id` | 否 | 見 §2.4 |
| `metadata` | 否 | 字串對字串的標記，只進 log 與審計紀錄，不影響生成 |
| `mode` | 否 | `sync`（預設）：連線開著等結果。`async`：立刻回 202，之後用 `GET /v1/requests/{request_id}` 查結果（§4.9） |

**effort 的規則**

| 請求 | 模型在白名單裡的寫法 | 結果 |
|---|---|---|
| 給了 `effort` | 寫了 effort（`opus@low\|high`） | 用請求的值；不在清單裡回 `LLM_CONFIG` |
| 給了 `effort` | 沒寫 effort（`haiku`） | `LLM_CONFIG`：這個模型不使用 effort |
| `omit_effort: true` | 沒寫 effort | 不傳 effort |
| `omit_effort: true` | 寫了 effort | `LLM_CONFIG`：這個模型必須帶 effort |
| 都沒給 | 寫了 effort | 用端點的預設 effort（`GET /v1/endpoints` 的 `default_effort`）；它不在這個模型的清單裡時回 `LLM_CONFIG` |
| 都沒給 | 沒寫 effort | 不傳 effort |
| 給了 `effort` | 端點不支援 effort | `LLM_CONFIG` |

回應 200：

```json
{
  "request_id": "5b0c5a0e-0d1c-4f0a-9a43-1f0e8a6f0c11",
  "parsed_data": { "word": "海" },
  "raw_content": "{\"word\": \"海\"}",
  "model_label": "(claude-code)opus@high",
  "endpoint": "claude-code",
  "model": "opus",
  "effort": "high",
  "resolved_from": "request",
  "attempt_count": 1,
  "duration_ms": 35120
}
```

| 欄位 | 說明 |
|---|---|
| `parsed_data` | 解析後的 JSON |
| `raw_content` | 模型回傳的原始文字 |
| `model_label` | 實際用的模型的標籤（§6） |
| `endpoint`、`model`、`effort` | **實際用的值**。`effort` 沒有傳給模型時為 `null` |
| `resolved_from` | 這次的端點與模型是誰決定的：`request`（請求自己給的）、`app_default`（這把 key 設的預設）、`service_default`（整個服務共用的預設，或服務 `.env` 的初始值） |
| `attempt_count` | 內容層一共試了幾次，從 1 起算 |
| `duration_ms` | 服務處理這個請求花的毫秒數，含排隊等待 |

不管模型是誰決定的，回應裡的 `endpoint`、`model`、`effort`、`model_label` 都是實際用的值。要記錄「這是哪個模型生成的」，請用回應裡的值，不要用送出前查到的預設。

服務對模型的輸出做什麼檢查，取決於端點類型：

| 端點類型 | 服務做的檢查 |
|---|---|
| `claude-code`、`antigravity` | 命令列工具自己強制 schema，服務再用 JSON Schema 複核一次；不合格時把原因附回提示再試 |
| `openai`、`openai-native`、`gemini-native`、`anthropic` | 請模型商依 schema 輸出，服務只確認回來的是合法的 JSON 物件，不再對照 schema 複核 |

所以**呼叫端仍然要自己驗證 `parsed_data`**（例如用 Pydantic 模型）。

`anthropic` 類另外有一點要知道：Anthropic 的結構化輸出不收數值與字串長度的限制（`minimum`、`maximum`、`minLength`、`maxLength`…）。服務送出之前會把這些限制從 schema 移到欄位的說明文字裡，模型多半會照做，但不保證；這些限制要靠呼叫端自己的驗證把關。這類端點被安全分類器拒絕（`LLM_REFUSAL`）或輸出被 `max_tokens` 截斷時不會重試，直接回錯誤。

`openai-native` 類用的是 OpenAI 的 strict 模式，它要求每個欄位都是必填，選填的欄位只能寫成「必填但可為 null」。服務會替你做這個轉換，並在回答回來之後把因此多出來的 `null` 拿掉：schema 裡是選填、而且本來不允許 `null` 的欄位，模型回答 `null` 時，`parsed_data` 裡就沒有那個鍵（`raw_content` 是模型的原文，不會改）。strict 模式不收的限制（`minLength`、`maxLength`、不認得的 `format`…）會被移到欄位的說明文字。轉不成 strict 的 schema（某個物件接受任意的鍵、用了多個成員的 `allOf`）會改以非 strict 的方式送出，這時 OpenAI 只是盡量照著 schema 回答。拒答與被輸出上限截斷同樣不重試。

失敗時的狀態碼與代碼：

| 情況 | 狀態碼 | `error_code` |
|---|---|---|
| 端點不存在、模型或 effort 不在白名單、金鑰沒設、找不到命令列工具 | 502 | `LLM_CONFIG` |
| 沒有指定模型，服務也沒有設定預設模型；或預設模型現在用不了 | 502 | `LLM_CONFIG` |
| 請求指定了這把 key 不能用的端點 | 403 | `LLM_CONFIG` |
| `endpoint` 與 `model` 只給了一個、少了必填欄位、有不認得的欄位 | 422 | `LLM_REJECTED` |
| 模型商那邊的失敗 | 502 | `LLM_UNREACHABLE`、`LLM_TIMEOUT`、`LLM_RATE_LIMITED`、`LLM_QUOTA`、`LLM_REJECTED`、`LLM_UPSTREAM` |
| 模型拒答 | 502 | `LLM_REFUSAL` |
| 重試用完仍沒有合格的輸出 | 502 | `LLM_RETRY_EXHAUSTED` |
| 服務正在關機 | 503 | `LLM_UPSTREAM` |

### 4.6 `POST /v1/check`

確認一個端點、模型與 effort 的組合能不能用。適合在「把這個組合存成設定」之前呼叫。

```json
{ "endpoint": "claude-code", "model": "opus", "effort": "high", "omit_effort": false, "audio": false, "probe": "config" }
```

| 欄位 | 必填 | 說明 |
|---|---|---|
| `endpoint`、`model` | 是 | 要檢查的組合 |
| `effort`、`omit_effort` | 否 | 規則同 §4.5 |
| `audio` | 否 | `true` 表示檢查的是音訊白名單 |
| `probe` | 否 | `config`（預設）或 `auth`，見下 |

| `probe` | 做什麼 | 花不花額度 |
|---|---|---|
| `config` | 靜態檢查：端點存在、這把 key 可以用、組合在白名單內、金鑰有設、命令列工具找得到、token 的格式、工作目錄建得出來 | 不花 |
| `auth` | 靜態檢查之外，再用這個模型送一個最小的真實請求，確認真的能通過認證 | **花**。只在使用者明確要求時用 |

回應 200：

```json
{
  "ok": true,
  "model_label": "(claude-code)opus@high",
  "endpoint": "claude-code",
  "model": "opus",
  "effort": "high",
  "detail": {
    "cli_path": "/home/apiuser/.local/bin/claude",
    "effort": "high",
    "oauth_token_configured": true,
    "oauth_token_format_ok": true,
    "oauth_token_format_error": null,
    "cli_version": "2.1.0 (Claude Code)",
    "account": { "status": "ok", "logged_in": true, "subscription_type": null, "auth_method": "oauth_token", "api_provider": "firstParty" }
  }
}
```

- **靜態檢查沒通過時回錯誤**（幾乎都是 `LLM_CONFIG`），不是 `ok: false`。
- `detail` 的內容依端點類型而不同，呼叫端不該依賴特定的鍵一定存在：
  - 命令列類端點：`cli_path`、`effort`、`cli_version`（讀不到時是 `cli_version_error`）、`account`。
  - `claude-code` 另有 `oauth_token_configured`、`oauth_token_format_ok`、`oauth_token_format_error`。**不含 token 本身。**
  - `account` 只有不會識別身分的欄位。以 token 認證時 `subscription_type` 是 `null`，而且 `logged_in: true` 只代表「token 有設定」；要確認 token 真的有效，用 `probe=auth`。
  - HTTP 類端點：`probe=config` 時 `detail` 是空的。
- `probe=auth` 時 `detail` 多一個 `auth_check`。那個請求失敗時**仍然回 200**（靜態檢查通過了），結果寫在裡面：

```json
{ "auth_check": { "status": "failed", "detail": "金鑰無效（401）", "error_code": "LLM_CONFIG" } }
```

### 4.7 `POST /v1/audio/structured`

把提示詞與一段音檔交給能聽音檔的模型，拿回一份符合 JSON Schema 的 JSON。

這個端點是通用的「提示詞＋音檔 → 結構化 JSON」：它不認識「評分」，也不渲染任何樣板。要拿它來評分錄音，由呼叫端自己寫好評分的提示詞、給出分數的 schema，再自己驗證回來的 JSON。

請求是 `multipart/form-data`，兩個部分：

| 部分 | 內容 |
|---|---|
| `request` | 一份 JSON 文件（欄位見下表） |
| `audio` | 音檔本體，帶檔名與 `Content-Type` |

```bash
curl -X POST http://llm-service:8100/v1/audio/structured -H "Authorization: Bearer $LLM_SERVICE_API_KEY" -F 'request={"endpoint":"audio","model":"gemini-3.5-flash","system_prompt":"…","response_schema":{"type":"object"}};type=application/json' -F 'audio=@rec_123.ogg;type=audio/ogg'
```

`request` 部分的欄位：

| 欄位 | 必填 | 說明 |
|---|---|---|
| `endpoint` | 否 | 端點 ID。和 `model` 一起給，或兩個都不給（都不給就用預設模型的 `audio` 那一格，§4.4） |
| `model` | 否 | 模型名。必須在這個端點的**音訊白名單**（`audio_models`）內；只在文字白名單裡的模型不能用 |
| `system_prompt` | 是 | 給模型的指示，原樣交給模型 |
| `user_prompt` | 否 | 搭配音檔的使用者訊息。沒給時，各種送法用自己固定的那一句（見下） |
| `response_schema` | 是 | 回答必須符合的 JSON Schema；`$defs`／`$ref` 由服務展平 |
| `temperature` | 否 | 0～2，預設 0.3 |
| `request_id` | 否 | 見 §2.4 |
| `metadata` | 否 | 字串對字串的標記，只進 log |

沒有 `effort`：音訊模型不帶 effort，給了是 422。

`audio` 部分：

| 項目 | 規則 |
|---|---|
| 格式 | OGG、WAV、MP3。先看 `Content-Type`（`audio/ogg`、`audio/wav`、`audio/mpeg`），看不出來才看副檔名；都看不出來是 422 |
| 大小 | 預設上限 20 MB（服務的 `LLMSVC_MAX_AUDIO_BYTES`）。超過是 413、`LLM_REJECTED` |
| 空檔 | 422 |

音檔怎麼交給模型，由端點決定，呼叫端不用管：

| 端點類型／`audio_transport` | 服務做的事 |
|---|---|
| `gemini-native` | 音檔以 inline data 送出。`system_prompt`（有 `user_prompt` 的話接在後面）當成內容的第一段文字，不是 system instruction |
| `openai`／`input_audio` | 音檔以 base64 的 `input_audio` 送出；`system_prompt` 當系統提示；回應格式是 strict 的 `json_schema`。`user_prompt` 沒給時用「請評估以下語音回覆：」 |
| `openai`／`image_url` | 給只收圖片的中轉站：音檔偽裝成 `image_url` 的 data URI，OGG 會先轉成 MP3。回應格式是 `json_object`，所以服務會在 `system_prompt` 後面接一段「必須包含以下欄位」的說明（由 `response_schema` 產生）。`user_prompt` 沒給時用「請評估附帶的語音回覆：」 |

**寫提示詞時要知道的差別**：同一份提示詞在 `gemini-native` 是使用者內容的一部分，在 `openai` 類是系統提示。呼叫端如果想依端點類型調整提示詞（例如要不要用 Markdown），用 `GET /v1/endpoints` 的 `type` 判斷。

回應 200 和 §4.5 的形狀相同；`effort` 一律是 `null`，`attempt_count` 一律是 1。

重試與等待：

- 最多試兩次（連不上、逾時、對方 5xx 才會重試），單次 90 秒，總共 120 秒。
- **回答不能用時不會再問一次**：空內容、不是 JSON 物件、少了 `response_schema` 最上層 `required` 列的欄位，都直接回 `LLM_UPSTREAM`（`retryable` 是 `true`，要不要再送由呼叫端決定）。
- 服務只檢查最上層的 `required`，不做完整的 schema 複核；呼叫端仍然要自己驗證 `parsed_data`。
- 呼叫端的讀取逾時建議設 300 秒：兩次嘗試之外，可能還有轉檔與排隊的時間。

這個端點特有的失敗：

| 情況 | 狀態碼 | `error_code` |
|---|---|---|
| 模型不在端點的音訊白名單、端點不能聽音檔 | 502 | `LLM_CONFIG` |
| 沒有指定模型，也沒有設定 `audio` 那一格的預設 | 502 | `LLM_CONFIG` |
| 服務沒有裝 FFmpeg 或啟動不了（`image_url` 的送法需要） | 502 | `LLM_CONFIG` |
| 這段音檔轉不成中轉站收的格式 | 502 | `LLM_REJECTED` |
| 回答不能用（空的、不是 JSON 物件、少了必填欄位） | 502 | `LLM_UPSTREAM` |
| `request` 部分不是合法的 JSON 或欄位不對、少了任一部分、音檔是空的或看不出格式 | 422 | `LLM_REJECTED` |
| 音檔太大 | 413 | `LLM_REJECTED` |

`POST /v1/check` 帶 `"audio": true` 時，檢查的是音訊白名單，並確認送音檔的方式建得出來（金鑰；`image_url` 的送法另外確認有 FFmpeg）。

### 4.8 `POST /v1/text`

用指定的端點、模型與 effort（或預設模型）生成一段純文字，不要求格式。給不需要 JSON 的應用用。

請求：

```json
{
  "endpoint": "anthropic",
  "model": "claude-opus-5-5",
  "effort": "medium",
  "system_prompt": "你是一位日語教師。",
  "user_prompt": "用一句話解釋「は」和「が」的差別。",
  "temperature": null,
  "request_id": "0a6d1f3e-7c2b-4e55-9d0a-3f1b7a2c9e10",
  "metadata": { "feature": "explain" }
}
```

| 欄位 | 必填 | 說明 |
|---|---|---|
| `endpoint`、`model`、`effort`、`omit_effort` | 否 | 和 `POST /v1/structured` 相同：`endpoint` 與 `model` 一起給，或兩個都不給（用文字生成的預設模型） |
| `system_prompt` | 否 | 系統提示，原樣交給模型；沒給就不送 |
| `user_prompt` | 是 | 使用者輸入，原樣交給模型；不能是空的 |
| `temperature` | 否 | 0 到 2。沒給就不傳，用模型商的預設。**有些模型不接受這個參數**（OpenAI 的推理模型、Anthropic 現行的模型），給了會回 `LLM_REJECTED` |
| `request_id`、`metadata` | 否 | 同 `POST /v1/structured` |
| `mode` | 否 | `sync`（預設）或 `async`（§4.9） |

回應：

```json
{
  "request_id": "0a6d1f3e-7c2b-4e55-9d0a-3f1b7a2c9e10",
  "text": "「は」標示話題，「が」標示主語或新資訊。",
  "model_label": "(anthropic)claude-opus-5-5@medium",
  "endpoint": "anthropic",
  "model": "claude-opus-5-5",
  "effort": "medium",
  "resolved_from": "request",
  "attempt_count": 1,
  "duration_ms": 2140
}
```

要知道的事：

- **不是每個端點都能用**：先看 `GET /v1/endpoints` 的 `supports_text`。對不支援的端點發請求會回 `LLM_CONFIG`（502）。目前支援的是 `openai`、`openai-native`、`gemini-native`、`anthropic` 四種類型；命令列類的兩種（`claude-code`、`antigravity`）還沒有驗證過純文字的輸出，所以不開放。
- `text` 是模型的原文，服務不會修剪或改寫。
- 失敗的規則和結構化生成相同，只是沒有「不是合法的 JSON」這一種：空的回答會重試，重試完仍然是空的回 `LLM_RETRY_EXHAUSTED`；被拒絕回 `LLM_REFUSAL`；被輸出上限截斷回 `LLM_RETRY_EXHAUSTED`（半截的回答不會當成成功交給你）。

### 4.9 非同步模式與 `GET /v1/requests/{request_id}`

`POST /v1/structured` 與 `POST /v1/text` 的請求帶 `"mode": "async"` 時，服務立刻回 **202**，生成在背景執行：

```json
{ "request_id": "0a6d1f3e-7c2b-4e55-9d0a-3f1b7a2c9e10", "status": "running", "status_url": "/v1/requests/0a6d1f3e-7c2b-4e55-9d0a-3f1b7a2c9e10" }
```

之後用 `GET /v1/requests/{request_id}` 查：

```json
{
  "request_id": "0a6d1f3e-7c2b-4e55-9d0a-3f1b7a2c9e10",
  "kind": "structured",
  "status": "done",
  "created_at": "2026-12-03T10:15:02+09:00",
  "finished_at": "2026-12-03T10:15:41+09:00",
  "http_status": 200,
  "result": { "request_id": "…", "parsed_data": { "word": "食べる" }, "model_label": "(claude-code)opus@high", "…": "…" },
  "error": null
}
```

| 欄位 | 說明 |
|---|---|
| `kind` | `structured` 或 `text` |
| `status` | `running`（還在跑）、`done`（成功）、`failed`（失敗） |
| `http_status` | 同一個請求用同步模式會得到的狀態碼；還在跑時為 `null` |
| `result` | `done` 時：同步模式會回的 body，一字不差；其他時候為 `null` |
| `error` | `failed` 時：同步模式會回的錯誤 body（§2.7 的格式）；其他時候為 `null` |

查詢的選項：`?wait=<秒>`（0 到 60）。請求還在跑的話，服務會等到它結束或時間到才回答，所以不用自己密集輪詢——每次帶 `wait=30` 就好。

要知道的事：

- **哪些錯誤是立刻回、哪些是之後才查得到**：請求的格式不對（422）、這把 key 不能用這個端點（403）、端點或模型不在白名單、端點不支援純文字（502 `LLM_CONFIG`）都是送出的當下就回錯誤，不會有 202。生成過程中的失敗（模型商出錯、拒答、逾時…）才會出現在 `error`。
- **同一個 `request_id` 不會跑兩次**：用已經送過的 `request_id` 再送一次非同步請求，服務不會重新生成，而是回 202 與那一次目前的 `status`。所以送出之後沒收到 202（連線斷了）可以放心用同一個 ID 再送。要重新生成請換一個 `request_id`。
- **`request_id` 請自己產生**（UUID）。沒給的話服務會產生一個並放在 202 的回應裡，但那樣連線一斷你就不知道 ID 是什麼。
- **結果只保留一段時間**：做完之後保留 `LLMSVC_ASYNC_RESULT_TTL_SECONDS` 秒（預設一小時），之後查詢會回 404。
- **服務重啟會遺失**：全部都在記憶體。重啟之後查詢回 404（`LLM_REJECTED`），執行中的請求也沒了；這時請重新送出。
- **只查得到自己送出的請求**：用另一把 key 查會得到 404。
- 背景執行的請求和同步的請求共用同一組排隊的位子（§2.5），不會因為非同步就跑得比較快。同時保留的非同步請求有上限（`LLMSVC_ASYNC_MAX_JOBS`，預設 200），滿了之後新的非同步請求回 503（`LLM_UPSTREAM`，`retryable: true`）。
- 帶音檔的生成（`POST /v1/audio/structured`）沒有非同步模式：它最久兩分鐘。
- 同步模式的請求不會被記下來，沒辦法事後用 `request_id` 查。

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
