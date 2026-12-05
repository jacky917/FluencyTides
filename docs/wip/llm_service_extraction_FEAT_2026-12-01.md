# FEAT：把 LLM 層拆成獨立服務（獨立容器），讓其他應用也能呼叫

| 欄位 | 內容 |
|---|---|
| **創建日期** | 2026-12-01 |
| **性質** | 架構調整的計畫書與實作紀錄。調查與設計階段沒有改任何程式；實作從 2026-12-02 開始，進度見 §14。全程不呼叫真的 LLM、不動 Anki |
| **狀態** | 🚧 實作中（2026-12-02 你說「開始實作」）。分支 `feat/llm-service`，從 `v2` 開出。§12 還沒有另外指定的項目，一律照「建議」欄做 |
| **修訂** | 2026-12-02：依你的回饋補上兩件事。①服務記住預設模型，可以用 API 查、可以設；請求沒給模型就用它（§4.10）。②三家模型商各有命令列與 API 金鑰兩種接法，加上自訂的 OpenAI 契約中轉，共七種（§2.1.1、§9.1 的 N 階段）。新增 D17～D20，改寫 D9、D10、D11。同日再改：基準換成整合分支 `v2`，分支、PR 與上線順序照「做完合回 `v2`、`v2` 確認完才合回 `main`」重寫（§9.0），新增 D21、D22，改寫 D16；受 `v2` 審查修正影響的引用一併更正（300 秒總時限涵蓋整次生成，§4.8 的最壞情況從約 904 秒變成約 300 秒）。第三次：你決定把刪掉後端舊程式（L4）也放進 `v2`（D21 已決定）；§9.0 的上線順序重排成兩種排法，並補上「還原 `main` 時什麼會受影響」的表；D22 改成選排法；新增 R16。第四次：你決定 `v2` 用 `deploy_remote.sh` 手動 SSH 布建、不走 CI（D22 已決定）；§9.0 改寫成「先在正式機試 `v2`、確認完才合回 `main`」，退回改用腳本的回滾點；`deploy_remote.sh` 要加上服務這個目標（算在 L1） |
| **程式碼基準** | 整合分支 `v2`（`52cce21`）：對外請求統一的 P1～P6，加上兩個審查修正。文件裡的行號已經對到這個版本 |
| **分支策略** | 從 `v2` 開分支實作，做完合回 `v2`，**不對 `main` 開 PR**。`v2` 全部功能確認完才合回 `main`，正式機在那之前不會變（§9.0） |
| **前置** | `docs/wip/outbound_requests_unify_FEAT_2026-12-01.md` 的 P1～P6 已經在 `v2` 裡。該文件 §8 把這次拆分列為後續 |
| **參照** | `VoicePeakService`（服務本體＋契約文件＋呼叫端範例的形狀，見 §8.1） |

**這份文件裡每個結論後面的標記**

| 標記 | 意思 |
|---|---|
| 〔讀〕 | 我直接讀程式碼或 repo 內文件確認的，附檔案與行號 |
| 〔代〕 | 子代理盤點回報的；標 〔代・已抽查〕 的是我另外對過原始碼的 |
| 〔算〕 | 由讀到的數字算出來的 |
| 〔查〕 | 這次做了一次網路搜尋得到的，沒有實測 |
| 〔推〕 | 推測，沒有驗證。實作前要確認 |

---

## 0. 一頁摘要

**建議的形狀**

```text
現在
  網頁／TG／腳本 ──HTTP──▶ 後端（FastAPI＋aiogram，一個行程）
                            ├─ 路由：用途鍵 → 端點／模型／effort（DB＋.env）
                            ├─ LLM 客戶端 ×4：OpenAI 相容、Gemini 原生、claude CLI、agy CLI
                            ├─ 聽音檔的評分器 ×3
                            ├─ Whisper 客戶端 ──▶ Speaches（區網）
                            └─ 金鑰、CLI token、CLI 執行檔都在這個容器

拆完
  網頁／TG／腳本 ──HTTP──▶ 後端
                            ├─ 路由（不變，留在後端）
                            ├─ 一個走 HTTP 的 LLM 客戶端 ──────────▶ LLM 服務（新容器）
                            │                                        ├─ 端點、白名單、金鑰、CLI token
                            │                                        ├─ 客戶端：現有 4 種＋新寫 3 種，送音檔的方式 ×3
                            │                                        ├─ 預設模型（可以查、可以設）
                            │                                        ├─ 重試、修復重試、審計、失敗分類
                            │                                        └─▶ 中轉站／Google／OpenAI／Anthropic／claude／agy／codex
                            └─ Whisper 客戶端 ──▶ Speaches（不變）
  其他應用 ──HTTP──▶ LLM 服務（各自的 API key；自己指定端點與模型，或不指定、用設好的預設）
```

**七個重點**

1. **切在「一個已經選好的端點＋模型＋effort，要它生成」這一層。** 這一層以下（金鑰、SDK、CLI、重試、修復重試、審計、各家的特殊行為）搬到服務；這一層以上（用途鍵、三層解析、DB 設定、`/setconfig`、工具設定頁、提示詞、評分策略）留在後端。現有的服務層呼叫端一行都不用改：它們全部只呼叫 `generate_structured_data(系統提示, 使用者輸入, schema)`，而且只傳這三個參數（§2.5）。
2. **服務的契約有七組端點**：結構化生成、純文字生成、帶音檔的結構化生成、列出端點與模型、查詢與設定預設模型、試建檢查、健康檢查（§4）。錯誤格式直接沿用後端現在的 `ErrorResponse`（`error_code`／`kind`／`retryable`），後端收到後能還原成一模一樣的例外類別（§5）。
3. **同步為主。** 後端和服務在同一個 Docker 網路，中間沒有代理，長連線可行；CLI 最壞情況很長（§4.8），但那是現在就有的等待，沒有變長。契約先留好非同步的位置，等有應用需要再做。
4. **Whisper 不搬。** 它已經是一個獨立服務（Speaches），後端的 `WhisperClient` 只是 200 行的包裝；搬過去只多一跳，而且會讓「零成本的 stt_diff 評分」跟著 LLM 服務一起停擺（§2.3）。
5. **有三件事不是寫程式能解決的，要先決定**：訂閱 CLI 做成常駐的網路服務是否在你要的使用邊界內（§10 R1）；antigravity 在 Linux 容器裡能不能認證（現在的映像根本沒裝它，§2.6）；程式放同一個 repo 還是獨立 repo（§8）。

6. **服務記住預設模型。** `GET /v1/defaults` 查現在的預設，`PUT /v1/defaults/text` 設定；請求沒給端點與模型時就用它，回應一律帶實際用的模型。每個應用各自一份，沒設才用整個服務共用的（§4.10）。FluencyTides 自己建議先不用它，照舊每個請求都明確帶模型（§7.1）。
7. **七種接法：四種現成的搬過去，三種要新寫。** Anthropic、OpenAI、Google 各有命令列（訂閱）與 API 金鑰兩種，加上自訂的 OpenAI 契約中轉。要新寫的是 Anthropic API、OpenAI 官方 API、Codex 命令列（§2.1.1）。新寫的三種只動服務，和搬遷互不相依（§9.1 的 N 階段）。

**代價一句話**：多一個容器、多一份 `.env`、多一份契約要維護、多一跳；LLM 服務掛了，所有要模型的功能一起停。換到的是：金鑰與 CLI 只在一個地方、其他應用不用重寫這些客戶端與它們的特殊行為、後端映像變小。

---

## 1. 目標與不做的事

### 目標

1. 三家模型商（Anthropic、OpenAI、Google）各有命令列（訂閱帳號）與 API 金鑰兩種接法，加上「OpenAI 契約＋自訂網址與金鑰」的中轉，共七種，全部在服務裡（§2.1.1）。其中四種現在已經實作（OpenAI 相容、Gemini 原生、claude-code CLI、antigravity CLI），完整搬過去，後端不再持有這些客戶端、SDK 與金鑰；另外三種要新寫。
2. 文字與多模態（模型聽音檔）都涵蓋。
3. 命令列（訂閱帳號）與 API 金鑰兩種接法都在同一個契約後面，呼叫端不用知道差別。
4. 其他應用可以直接呼叫，包含不要 JSON、只要純文字的情況。
5. 每一個遷移階段都是可以單獨驗證、單獨還原的一組 commit。`v2` 是完整拆出去的版本，用 `deploy_remote.sh` 手動布建到正式機確認，確認完才合回 `main`；出問題時用腳本的回滾點退回，資料庫與卡片不受影響（§9.0）。
6. 服務記住預設模型，可以用 API 查詢與設定；請求沒指定模型時就用它（§4.10）。

### 不做的事

- **不改提示詞、不改生成品質的機制。** 內容層的重試次數、修復重試的回饋文字、拒答的判定、`temperature`，都逐字搬過去。也不替 OpenAI 相容與 Gemini 加上 jsonschema 複核（現在只有 CLI 類有，§2.2）。
- **不搬路由。** 用途鍵、`cfg_capability_routes`、三層解析、全域開關都留在後端（§7.1）。
- **不搬 Whisper**（§2.3）。
- **不做模型別名、用量統計、費用限制、串流回應**（§6.4、§11）。
- **不改卡片**：卡片標籤 `(端點)模型@effort` 的字串逐位元不變（§7.4）。

---

## 2. 現況盤點

### 2.1 模型商與接法總表

| # | 接法 | 類別 | 端點類型 | 認證 | 單次逾時 | 網路層重試 | 內容層重試 |
|---|---|---|---|---|---|---|---|
| 1 | OpenAI 相容（中轉站、Google 相容端點、OpenAI 官方） | `LLMClient` | `openai` | API 金鑰＋網址 | 120 秒 | 共用呼叫層：3 次、等 1 與 2 秒。**總時限 300 秒涵蓋整次生成**（含內容層的重試），不是每個請求各 300 秒 | 3 次、固定 2 秒 |
| 2 | Gemini 原生 SDK | `GeminiNativeLLMClient` | `gemini-native` | API 金鑰 | 120 秒 | 同上 | 3 次、固定 2 秒 |
| 3 | Claude Code CLI（訂閱帳號） | `ClaudeCodeLLMClient` | `claude-code` | 桌機：落盤的登入；容器：`LLM_CLAUDE_CODE_OAUTH_TOKEN` | 900 秒（設定值） | 無（子程序） | 2 次，帶錯誤回饋；暫時性失敗退避 10、30 秒 |
| 4 | Antigravity CLI（訂閱帳號） | `AntigravityLLMClient` | `antigravity` | 桌機的系統 keyring | 900 秒（設定值） | 無 | 3 次，其餘同上 |
| 5 | Anthropic 官方 API | `AnthropicLLMClient` | `anthropic` | — | — | — | **佔位，任何實例化都拋「尚未實作」** |

來源 〔讀〕：`llm/client.py:143-151`、`llm/gemini_native_client.py:167-182`、`llm/failures.py` 的 `policy_for_rest_of`、`llm/cli_base.py:156-157`、`llm/claude_code_client.py:101`、`llm/antigravity_client.py:165`、`llm/anthropic_client.py:1-11`、`llm/factory.py:98-112`。

所有客戶端只有一個公開的生成方法 `generate_structured_data(system_prompt, user_prompt, response_schema) -> LLMGenerateResult` 〔讀：`llm/base.py:237-263`〕。回傳四個欄位：`raw_content`、`parsed_data`、`model_name`（其實是標籤）、`attempt_count` 〔讀：`schemas/llm/base.py`〕。**目前沒有任何一個客戶端能回純文字**，純文字生成是新功能（§4.3）。

### 2.1.1 目標：三家各兩種接法，加上自訂中轉，共七種

| # | 服務商 | 接法 | 服務裡的端點類型 | 現況 | 要做的事 |
|---|---|---|---|---|---|
| 1 | Anthropic | 命令列（訂閱） | `claude-code` | 已實作；容器裡用 token 認證，正式機在用 | 搬 |
| 2 | Anthropic | API 金鑰 | `anthropic` | **佔位**：一建構就拋「尚未實作」；檔案裡有一份實作指引 〔讀：`anthropic_client.py:111-180`〕 | **新寫**（N1） |
| 3 | OpenAI | 命令列（訂閱） | `codex`（新） | **沒有** | **新寫**（N3） |
| 4 | OpenAI | API 金鑰 | `openai-native`（新） | 現在是把官方的網址填進「OpenAI 相容」那一類來用：沒有 effort，而且帶著給中轉站用的保險 | **新寫，很薄**（N2） |
| 5 | Google | 命令列（訂閱） | `antigravity` | 已實作，但只在桌機能用（§2.6） | 搬；容器內的認證另外解決（§12 D11） |
| 6 | Google | API 金鑰 | `gemini-native` | 已實作 | 搬 |
| 7 | 自訂 | OpenAI 契約＋自訂網址與金鑰 | `openai`（現在的名字，不改） | 已實作 | 搬 |

**類型名**：`openai` 這個類型名現在指的是「OpenAI 相容」（#7）〔讀：`endpoints.py:106-113`〕。叫 `openai-compatible` 比較準，但改名的話現有 `.env` 每一行 `TYPE=openai` 都要跟著改；所以保留原名，官方的那一種另外叫 `openai-native`，和 `gemini-native` 對稱（§12 D18）。

**各自支援什麼**

| 類型 | 結構化 JSON | 純文字 | 聽音檔 | effort |
|---|---|---|---|---|
| `claude-code` | 有 | 要實測（§4.3） | 不支援 | 有 |
| `anthropic` | 新寫 | 新寫 | 不支援：Messages API 不收音檔 〔推〕 | 有（`output_config.effort`）〔讀：`anthropic_client.py:132-135`、`:159-163`〕 |
| `codex` | 新寫 | 新寫 | 不支援 | 有 〔推〕 |
| `openai-native` | 新寫 | 新寫 | 有（`input_audio`，現在 OpenAI 評分器的送法） | 有（`reasoning_effort`）〔推〕 |
| `antigravity` | 有 | 可能做不到（§4.3） | 不支援 | 有 |
| `gemini-native` | 有 | 新寫 | 有（`inline_data`） | 沒有 〔讀：`factory.py:105-107`〕 |
| `openai` | 有 | 新寫 | 有（`input_audio` 或偽裝成圖片） | 沒有 |

不支援的組合由服務擋下：`GET /v1/endpoints` 的 `audio_models` 是空的，請求打過去回 `LLM_CONFIG`。

**要新寫的三種，各自要做什麼**

`anthropic`（API 金鑰，N1）

- `anthropic` 套件的 `AsyncAnthropic`，Messages API。結構化輸出用 `output_config.format`（`type: json_schema`），是正式功能、不用 beta 標頭 〔讀：`anthropic_client.py:121-138`；〔查〕〕。
- schema 送出前要展平 `$defs`／`$ref`，並補齊 `additionalProperties: false` 與 `required`（Pydantic 不會自動加）〔讀：`:140-145`〕。
- 拒答是 HTTP 200＋`stop_reason == "refusal"`，讀內容之前要先檢查，否則會被當成空內容 〔讀：`:147-154`〕。對應 `LLM_REFUSAL`。
- `max_tokens` 是必填，要一個設定值 〔讀：`:129`〕。
- 新的失敗分類器 `classify_anthropic`，接上共用呼叫層；重試政策比照另外兩種 API（3 次、單次 120 秒、整次生成總共 300 秒）。
- 指引裡提到的 Batch API 與 prompt caching 這次不做 〔讀：`:104-109`〕。
- 指引原本打算用單組的 `LLM_ANTHROPIC_API_KEY` 〔讀：`:116-117`〕；這裡改成和其他 API 類一樣用 `LLM_ENDPOINTS__<ID>__*` 定義，可以有多個（§6.1）。

`openai-native`（OpenAI 官方 API，N2）

- 重用 `LLMClient` 的 SDK、分類器、網路層政策。差別只有四點 〔推〕：不需要 `BASE_URL`；永遠不送 `safety_settings`；effort 對到 `reasoning_effort`；`response_format` 用 strict 的 `json_schema`，不把 schema 抄進系統提示，也不走 `tool_calls` 那條後備（那兩樣是給中轉站的保險，§2.2）。
- strict 模式對 schema 有要求（每個屬性都要在 `required`、`additionalProperties: false`）〔推〕。聽音檔的 OpenAI 評分器現在就是用 strict `json_schema` 〔讀：`audio_evaluator/openai_client.py:51`、`:190-194`〕，做法可以沿用。
- 聽音檔：送法固定是 `input_audio`。
- 用 Chat Completions，不用 Responses API：現有的程式與分類器都能重用 〔推〕。

`codex`（OpenAI 的命令列，N3）

- 非互動模式是 `codex exec`。`--output-schema <檔案>` 約束最後的回答，`-o <檔案>` 把最後的回答寫到檔案，`--json` 另外輸出 JSONL 事件流 〔查〕。官方文件分開介紹這幾個旗標，沒有查到一起用的說明，要實測。
- 套進現有的 `HeadlessCliLLMClient`：子程序、`jsonschema` 複核、修復重試、暫時性失敗的退避、審計、effort 白名單都在基底類別 〔讀：`cli_base.py`〕。新類別要寫的是命令列、環境隔離、輸出解析、失敗分流。現有兩個 CLI 客戶端各 414 與 609 行（§13.1），估計差不多 〔推〕。
- 認證：訂閱登入的憑證在 `~/.codex/auth.json`。官方的做法是在有瀏覽器的機器上 `codex login`，再把這個檔搬到沒有瀏覽器的主機；另有 `codex login --device-auth` 〔查〕。
- **和 claude 的 token 不一樣**：`auth.json` 會被 CLI 自己更新。官方的 CI 指引說，同一份 `auth.json` 只能給一台機器、或一串依序執行的工作用，同時跑會互相蓋掉更新後的 token 〔查〕。所以這個檔要放在掛進容器的可寫 volume；`codex` 端點的併發上限預設 1（§4.9）；桌機和容器不能共用同一份登入。
- 模型、effort、沙箱、工作目錄的旗標實作時對官方文件並實測 〔推〕。
- 映像要多裝 Codex CLI。

**Google 的命令列用現有的 antigravity，不另外接 Gemini CLI**（§12 D20）。Gemini CLI 也有非互動模式（`gemini -p … --output-format json`），但它的官方文件頁面上有公告，說未付費與 Google One 的使用者會被換到 Antigravity CLI；而它在容器裡不靠瀏覽器的認證方式是 API 金鑰，那就等於 #6 〔查〕。

這一小節標 〔查〕 的事實各只做過一次網路搜尋，沒有實測。來源：[Codex 非互動模式](https://developers.openai.com/codex/noninteractive)、[Codex 認證](https://developers.openai.com/codex/auth)、[Codex 在 CI 用訂閱登入](https://developers.openai.com/codex/auth/ci-cd-auth)、[Anthropic 結構化輸出](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)、[Gemini CLI 非互動模式](https://geminicli.com/docs/cli/headless/)、[Gemini CLI 自動化教學](https://geminicli.com/docs/cli/tutorials/automation/)。

### 2.2 各家的特殊行為，以及搬到哪裡

「去處」欄：**服**＝搬到服務；**後**＝留在後端；**兩**＝兩邊各要一份。

| 行為 | 位置 〔讀〕 | 去處 |
|---|---|---|
| **OpenAI 相容：把 schema 再抄一份進系統提示**，給不支援 strict `json_schema` 的中轉站當雙重保險 | `client.py:274-282` | 服 |
| **OpenAI 相容：中轉站把 `json_schema` 轉成 `tool_calls`** 時，從第一個 function 呼叫的 `arguments` 取內容 | `client.py:343-349` | 服 |
| **OpenAI 相容：`safety_settings` 四類 `BLOCK_NONE` 經 `extra_body` 送出**，但只對該送的端點送（Google 相容端點與 OpenAI 官方收到會 400） | `client.py:294-302`、`endpoints.py:149-153` | 服 |
| OpenAI 相容：API 回字串而不是物件時視為 `upstream`；訊息與 log 只留開頭一段，不放整頁 | `client.py:326-338` | 服 |
| OpenAI 相容：拒答只在「空內容」時才看 `finish_reason`；不含 `RECITATION` | `client.py:98-104`、`:351-365` | 服 |
| **Gemini 原生：安全設定四類全關**（`BLOCK_NONE`） | `gemini_native_client.py:99-107` | 服 |
| Gemini 原生：系統提示走 `system_instruction`，schema 走 `response_json_schema`、不抄進提示 | `gemini_native_client.py:279-286` | 服 |
| Gemini 原生：被安全中斷的候選就算帶了完整 JSON 也不採用（比 OpenAI 相容嚴）；拒答原因多 `SPII`、`JAILBREAK` | `gemini_native_client.py:117-119`、`:294-300` | 服 |
| Gemini 原生：429 一律當額度用完、不重試 | `gemini_native_client.py:59-60`、`genai_errors.py` | 服 |
| **所有接法：送出前把 `$defs`／`$ref` 展平；回應先去掉 Markdown 圍欄** | `schema_utils.py:20-101` | 服 |
| **CLI：三道防線**——CLI 自己強制 schema、`jsonschema` 複核、失敗時把原因附回提示再試一次 | `cli_base.py:458-569`、`:637-678` | 服 |
| CLI：暫時性失敗與內容問題分開：前者耗盡報「服務不可用」，後者報「重試耗盡」 | `cli_base.py:559-569` | 服 |
| **CLI：審計**——每次成功的呼叫寫 `prompt.md`、`answer.json`、`meta.json` 到審計目錄 | `cli_base.py:680-721` | 服 |
| **CLI：effort**——以白名單攔截非法值（claude 對非法值會靜默退回預設）；`OMIT_EFFORT` 表示不傳 `--effort` | `cli_base.py:323-362`、`base.py:49-67` | 服（值域檢查）；後（把「不傳」這個意思帶到請求裡，§4.2） |
| CLI：專用的空工作目錄，避免載入專案脈絡 | `cli_base.py:418-434` | 服 |
| CLI：必須用 `asyncio.to_thread`＋同步 `subprocess.run`，不可改 `create_subprocess_exec` | `cli_base.py:38-41` | 服（原樣保留） |
| claude：`--safe-mode`、`--tools ""`、`--no-session-persistence`、`--output-format json`、`--json-schema` | `claude_code_client.py:220-232` | 服 |
| claude：子程序環境剔除 `CLAUDE_CODE_OAUTH_TOKEN`、`ANTHROPIC_*`；有設定 token 時改為注入；token 含空白在建構時就拒絕 | `claude_code_client.py:110-114`、`:171-192`、`:234-258` | 服 |
| claude：信封解析與失敗分流（未登入、無權限的模型、額度、結構化重試耗盡） | `claude_code_client.py:289-414` | 服 |
| agy：`stream-json` 進出、系統提示併入 stdin、讀 `structured_output` | `antigravity_client.py:271-310`、`:369-423` | 服 |
| agy：隔離 `HOME`／`USERPROFILE`、剔除 `ANTIGRAVITY_*`、關閉自動更新、檢查工作目錄殘留檔 | `antigravity_client.py:312-367` | 服 |
| agy：依 gRPC 狀態名分流；`--print-timeout` 比子程序逾時早觸發 | `antigravity_client.py:429-442`、`:528-609` | 服 |
| **模型標籤** `(端點)模型@effort`：`google`／`openai` 不加前綴；claude 去掉 `claude-` 前綴 | `labels.py:43-94`、`claude_code_client.py:97` | 兩（§7.4） |
| **給生成腳本的約定**：腳本先看 `kind` 與 `error_code`，回應沒有錯誤代碼時才退回比對訊息的子字串。所以措辭仍然要守：額度類含 `Quota`；跳句類含「LLM API 在所有重試後仍回傳空內容」；拒答另含 `PROHIBITED_CONTENT`；請求失敗的訊息不能含跳句的字串 | `failures.py:1-18`、`exceptions/infrastructure.py:47-99` | 服（產生代碼與訊息）；後（原樣傳回，不改寫） |
| 端點與白名單的解析（`LLM_ENDPOINTS__<ID>__*`、CLI 白名單、寫錯只跳過那一個） | `endpoints.py`（1012 行） | 服；後端改成向服務要清單（§7.2） |
| 失敗分類器 `classify_openai`、`classify_genai` | `openai_errors.py`、`genai_errors.py` | 服；後端的 Whisper 還要用 `classify_openai`（兩） |
| 共用呼叫層 `outbound/`、`FailureKind`、`OutboundError` | `infrastructure/outbound/`、`core/exceptions/outbound.py` | 兩（§8.2）：後端的 AnkiConnect 與 Whisper 也在用 |
| 呼叫紀錄（儀表板的「最近一次成功／失敗」） | `call_record.py`、`base.py:104-118` | 後：它掛在基底類別上，後端換成走 HTTP 的客戶端後照樣記得到 |
| 路由：用途鍵、三層解析、全域開關、DB 異常退回 `.env` | `routing.py`（1196 行） | 後 |
| 能力與策略：`llm`／`audio_llm`／`stt`／`audio_eval` | `capabilities.py` | 後 |

### 2.3 聽音檔的評分與 Whisper

**三個「模型直接聽音檔」的評分器**，差別只在怎麼把音檔交給模型 〔讀〕：

| 評分器 | 怎麼送音檔 | 結構化輸出 | 提示詞怎麼擺 | 位置 |
|---|---|---|---|---|
| Gemini 原生 | `inline_data`；MIME 依副檔名：`.wav`、`.mp3`，其餘一律 `audio/ogg` | `response_schema=AudioEvaluationResult`（Pydantic 類別） | 整份評分提示當成內容的第一段文字，**沒有用系統提示**；樣板以 `disable_markdown=True` 渲染 | `audio_evaluator/gemini_client.py:147-188` |
| OpenAI 相容 | base64，`input_audio`；`.ogg` 送 `ogg`，其餘送 `wav` | strict `json_schema` | 評分提示當系統提示；使用者訊息固定是「請評估以下語音回覆：」；`disable_markdown=False` | `audio_evaluator/openai_client.py:164-211` |
| 中轉站 | **偽裝成 `image_url` 的 data URI**；`.ogg` 先用 FFmpeg 轉成 MP3 | `json_object`，並在系統提示後面加一段寫死三個欄位的 JSON 說明 | 使用者訊息固定是「請評估附帶的語音回覆：」；`disable_markdown=False` | `audio_evaluator/proxy_client.py:153-225`。FFmpeg 沒裝或啟動不了回 `LLM_CONFIG`，這段音檔轉不了回 `LLM_REJECTED` |

三者共用：2 次嘗試、單次 90 秒、總共 120 秒；`temperature=0.3`；回應不能當分數時是 `LLM_UPSTREAM` 〔讀：`audio_evaluator/requests.py:25-93`〕。

**這裡有一個會影響契約的事實**：三個評分器都在基礎設施層裡面自己渲染 Jinja 樣板（`get_template_engine().render(template_name, …)`）〔讀：`gemini_client.py:147-156`、`openai_client.py:166-175`、`proxy_client.py:178-187`〕。樣板是 FluencyTides 的東西（三語卡各有一份），不能搬到服務。所以服務的音檔端點不是「評分」，而是通用的「提示詞＋音檔 → 結構化 JSON」；樣板渲染、`AudioEvaluationResult`、`evaluator_label` 留在後端（§4.4、§7.5）。

**另外兩個策略不直接聽音檔** 〔讀〕：

- `stt_diff`：Whisper 轉文字後和參考答案逐字比對。除了 Whisper 沒有任何網路呼叫，不用 LLM（`stt_diff_evaluator.py:1-32`）。
- `stt_llm`：Whisper 轉文字後，交給文字 LLM 用同一份樣板評分（`stt_llm_evaluator.py:146-178`）。它用的就是一般的 `generate_structured_data`。

**呼叫端只有一個**：Telegram 的語音訊息處理 `bot/handlers/voice.py`。音檔是從 Telegram 下載的 bytes，檔名 `rec_{卡片ID}_{時間}.ogg`；沒有任何 HTTP API 會評分或轉錄，程式裡也沒有大小檢查 〔代〕。Telegram 語音是 opus，一分鐘大約幾百 KB 〔推〕；`gemini_client.py:22-23` 的註解寫「語音檔案通常很小（<5MB）」〔讀〕。

**Whisper 該不該一起搬：建議不搬。**

| 考量 | 說明 |
|---|---|
| 它已經是獨立服務 | Speaches 自己就是一個 OpenAI 相容的服務。後端的 `WhisperClient` 只做三件事：把 locale 換成 ISO 639-1、呼叫 `/v1/audio/transcriptions`、把錯誤分類成 `STT_*` 〔讀：`stt/whisper_client.py`，219 行〕 |
| 搬了只多一跳 | 音檔會變成 Telegram → 後端 → LLM 服務 → Speaches，多複製一次，沒有換到任何共用的邏輯 |
| 故障範圍 | 不搬的話，LLM 服務停擺時 `stt_diff`（零成本的那個策略）還能評分；搬了就一起停 |
| 錯誤代碼 | Whisper 的錯誤是 `STT_*`，和 `LLM_*` 是兩組。搬過去等於服務要管兩個服務前綴 |
| 其他應用要不要 | 其他應用可以直接打 Speaches，它的契約就是 OpenAI 的 |

要搬的理由只有一個：讓其他應用「只認一個網址、一把 key」。如果之後真的需要，在服務加一個轉發到 Speaches 的端點就好，不影響這次的設計（§12 D6）。

### 2.4 路由、白名單與設定介面

- 用途鍵共 10 個，全部宣告在 `app/services/` 底下：8 個只用 `llm`，2 個是錄音評分（`recording_eval.speaking_trilingual`、`recording_eval.speaking_coach`，四種能力都用）〔代〕。
- 每個能力各自解析：用途鍵本身（DB）→ 它的全域（`*` 或 `*voice`，DB）→ `.env` 〔讀：`routing.py:58-80`〕。
- 設定存在 MySQL 的 `cfg_capability_routes`，每列是「用途鍵 × 能力 → provider、模型、effort」。**`provider` 欄存的是端點 ID**（`claude-code`、`audio`、自訂的中轉站名…）〔讀：`capabilities.py:104-122`；表結構 〔代〕〕。
- 白名單全部來自 `.env`，不在 DB 〔讀：`endpoints.py:50-53`〕。DB 的每一層都要在白名單內，否則跳過；`.env` 那一層一律生效 〔讀：`routing.py:68-70`〕。
- 寫入設定前會「試建」一次、不打 API：`llm` 建一個客戶端、`audio_llm` 建一個聽音檔的評分器、`stt` 建一個 Whisper 客戶端 〔讀：`capability_route_service.py:776-796`〕。
- 設定介面有三個：TG 的 `/setconfig`（`bot/handlers/models_menu.py`）、網頁的工具設定頁（`frontend/src/pages/ToolSettings.tsx`，走 `/api/v1/capability-routes`）、診斷端點 `GET /api/v1/config`（`runtime_config_service.py`，會跑 `claude --version`、`claude auth status`，帶 `check_auth` 時真的送一個最小的請求）〔代〕。
- `app.state.llm_client` 只給診斷端點用；各用途生成時每次都重新建客戶端 〔讀：`capability_route_service.py:1257-1304`〕。

### 2.5 呼叫端

- **服務層的 7 個生成呼叫點全部只傳三個參數** 〔代・已抽查：`jp_verb_reading_service.py:114`、`person_profile_ingest.py:525`、`person_profile_topics.py:424`、`speaking_trilingual_generate.py:176`、`expression_handler.py:451`、`core_verb.py:275`、`verb_pair.py:236`〕。沒有任何呼叫帶 `temperature`、逾時或其他參數。
- 取客戶端的方式都是模組層宣告的 `Route` 物件的 `.client()` 〔代〕。
- 回傳值用到的只有 `.parsed_data`、`.model_name`、`.raw_content` 〔代〕。
- 測試替換 LLM 的方式：服務層測試把模組層的 `Route` 常數換成假的；路由與設定的測試 patch `factory.create_llm_client` 或 `routing.client_for` 〔代〕。**這些接縫拆完之後都還在**，所以服務層的測試不用動（§9.3）。
- 直接 import LLM 層的腳本：`scripts/database/MySQL/JP_VerbPair/build_llm_index.py`、`build_llm_index_no_context.py`、`analyze_pairs.py`（都用 `create_llm_client()`），以及 `scripts/common/llm_label.py`（HTTP 取不到標籤時，用 `resolve_client_class`＋`build_model_label` 在本機推算）〔代〕。
- 其餘生成腳本都是經 HTTP 打後端，不直接碰 LLM 層 〔代〕。

### 2.6 部署現況

- 後端映像 `python:3.13-slim`，裝了 `curl`、`ffmpeg`，以非 root 的 `apiuser` 安裝 **Claude Code CLI**（native installer，版本可用 build arg 釘住），關閉自動更新 〔讀：`backend/Dockerfile:14-51`〕。
- **映像裡沒有 antigravity CLI** 〔讀：`backend/Dockerfile` 全文沒有 `agy`〕。它的憑證在 Windows 的系統 keyring 〔讀：`antigravity_client.py:24-26`〕，所以目前只能在桌機上的後端使用。**在 Linux 容器裡能不能認證，沒有任何紀錄** 〔推〕。
- 只能跑一個 worker：草稿、建卡鎖、呼叫紀錄都在行程的記憶體 〔讀：`backend/Dockerfile:69-73`〕。
- 正式站由 Portainer 的 Git stack 部署，compose 取自本 repo 的 `main`；機密在主機的 `/DATA/AppData/FluencyTides/backend/.env`，`env_file` 只在建立容器時讀 〔讀：`backend/docker-compose.yml:10-21`〕。
- CI：`backend/**` 有變更才建後端映像（amd64＋arm64），推到 GHCR，觸發 Portainer webhook，再輪詢 `/api/health` 的 `git_sha` 確認上線 〔讀：`.github/workflows/main.yml`〕。
- FFmpeg 除了中轉站評分器，媒體上傳也在用（`services/media_service.py`）〔讀〕，所以後端映像的 `ffmpeg` 拆完還要留著。

### 2.7 從盤點得到的設計前提

這幾點決定了後面的設計，先集中寫出來：

1. **對上只有一個方法、三個參數。** 所以後端只要換掉「客戶端是誰」，呼叫端不用知道。
2. **設定錯誤現在是在「建客戶端」的時候報的**（金鑰沒設、找不到 CLI、effort 不合法、token 含空白）〔讀：各客戶端的 `__init__`〕。拆開後，後端建的只是一個 HTTP 客戶端，這些錯誤會延後到「第一次呼叫」才出現。試建檢查因此要變成服務的一個端點（§4.6），行為的差別列在 §7.6。
3. **標籤在呼叫之前就要拿得到。** `model_label` 是客戶端的屬性，啟動 log、`/setconfig` 的預覽、腳本標記 DB 紀錄都在生成之前用它 〔讀：`base.py:168-179`；`capability_route_service.preview_label` 〔代〕〕。所以後端要能自己算標籤，不能等服務回應（§7.4）。
4. **端點 ID 是資料的一部分。** 它寫在 DB 的設定列裡，也寫在已經建好的卡片標籤與 `card_gen_log` 裡 〔讀：`labels.py:5-22`〕。服務的端點 ID 必須和現在完全一樣。
5. **聽音檔的提示詞有一個依模型商而變的開關**（`disable_markdown`）。後端渲染樣板時要知道端點的類型（§7.5）。
6. **CLI 類客戶端的說明寫著使用邊界**：「僅供使用者手動發起、有始有終的自有批次任務。禁止形態：常駐 daemon、對外網路 endpoint、供第三方使用、接入多用戶生產路徑」〔讀：`claude_code_client.py:33-36`、`antigravity_client.py:48`〕。把它做成一個常駐、給其他應用呼叫的 HTTP 服務，離這段話比現在更近（§10 R1）。

---

## 3. 設計總覽

### 3.1 切在哪裡

```text
        後端（每個應用自己的）                     LLM 服務（共用）
 ┌────────────────────────────────┐      ┌──────────────────────────────────┐
 │ 提示詞、樣板、Pydantic 驗證      │      │ 端點定義：網址、金鑰、白名單       │
 │ 用途鍵 → 端點／模型／effort      │ HTTP │ 七種接法的客戶端、三種送音檔的方式 │
 │ DB 設定、/setconfig、工具設定頁  │─────▶│ 網路層重試、內容層重試、修復重試   │
 │ 評分策略、Whisper               │      │ CLI：執行檔、token、工作目錄、審計 │
 │ 呼叫紀錄（儀表板）               │      │ 失敗分類與訊息措辭                │
 └────────────────────────────────┘      └──────────────────────────────────┘
      請求：端點 ID、模型、effort、系統提示、使用者輸入、schema（＋音檔）
            端點與模型可以都不給，服務就用設好的預設模型（§4.10）
      回應：解析後的 JSON、原始文字、實際用的模型與標籤、嘗試次數；或 ErrorResponse
```

判斷一個東西該放哪邊的規則：**換一個應用還會一樣的，放服務；跟著應用變的，留在應用。** 中轉站怎麼把 `json_schema` 轉成 `tool_calls`，換哪個應用都一樣；「自他動詞子卡用哪個模型」只有 FluencyTides 在乎。

### 3.2 為什麼自己寫，不用現成的閘道

共用的價值不在「轉發請求」，而在這些已經踩過坑的邏輯：

- 用訂閱帳號跑 CLI（兩種 CLI 的命令列、環境隔離、信封解析、失敗分流）；
- 中轉站的特殊行為（`tool_calls`、schema 抄進提示、`safety_settings` 只對某些端點送、音檔偽裝成圖片）；
- Gemini 安全設定全關，以及兩條路徑對「拒答」的不同判定；
- 結構化輸出的修復重試，以及「內容問題」和「基礎設施故障」分開回報；
- 八種失敗類型與 `{服務}_{類型}` 的代碼，連同生成腳本依賴的訊息措辭。

現成的閘道做的是另一件事：統一各家 API 的格式、管金鑰與用量。上面這些它都沒有，要嘛寫成它的外掛，要嘛在它前面再包一層，兩種都還是要自己維護這些邏輯，卻多了一個不小的依賴（§11.1）。

代價也要寫清楚：**自己寫，就是自己維護一份契約、一個容器、兩邊的測試。** 如果之後不會有第二個應用來用，這些成本換到的只有「金鑰集中」與「後端映像變小」，不划算。這是 §12 D1 要你確認的事。

---

## 4. 服務的 API 契約

### 4.1 共通約定

| 項目 | 內容 |
|---|---|
| 位址 | Docker 網路內 `http://llm-service:8100`（8000 被後端與 Speaches 的預設值用掉了） |
| 版本 | 路徑前綴 `/v1`；`GET /health` 回 `contract_version`。新增選填欄位或端點算相容；改名、移除、收緊範圍、改狀態碼算破壞，要升版並同步改呼叫端（比照 VoicePeakService 契約的維護原則 〔代〕） |
| 認證 | `Authorization: Bearer <應用的 key>`。每個應用一把，各自有可用的端點清單（§6.3）。`/health` 不用認證 |
| 內容 | 請求與回應都是 UTF-8 的 JSON；只有音檔端點的請求是 `multipart/form-data` |
| 追蹤 | 請求可帶 `request_id`（呼叫端產生的 UUID）；服務的 log、審計、回應都帶著它。沒帶時服務自己產生 |
| 錯誤 | 一律是 §5 的格式。呼叫端看 body，不看狀態碼 |
| 行程 | 服務只跑一個 worker：併發限制與狀態都在記憶體（§4.9）。唯一落盤的狀態是預設模型（§4.10） |
| 機器可讀的規格 | `docs/design/openapi.json`，由腳本從程式匯出，測試確保它和實作一致（比照 VoicePeakService 的 `test_openapi_contract.py` 〔代〕） |

### 4.2 `POST /v1/structured` — 結構化 JSON 生成

對應現在的 `generate_structured_data`。

請求：

```json
{
  "endpoint": "claude-code",
  "model": "opus",
  "effort": "high",
  "omit_effort": false,
  "system_prompt": "你是一位專業的日語教師……",
  "user_prompt": "……",
  "response_schema": { "type": "object", "properties": { } },
  "request_id": "5b0c5a0e-0d1c-4f0a-9a43-1f0e8a6f0c11",
  "metadata": { "route_key": "jp_verb_pair" }
}
```

| 欄位 | 必填 | 說明 |
|---|---|---|
| `endpoint` | 否 | 端點 ID。必須存在，而且這把 key 可以用。**和 `model` 一起給，或兩個都不給**：都不給就用預設模型（§4.10）；只給一個是 422 |
| `model` | 否 | 模型名。`(model, effort)` 必須在這個端點的白名單內，否則 `LLM_CONFIG` |
| `effort` | 否 | 思考深度。有給 `model` 時：沒給＝用服務端這個端點的預設（現在的 `None`）。沒給 `model` 時不能給：effort 跟著預設模型走 |
| `omit_effort` | 否 | `true`＝明確不傳 `--effort`（現在的 `OMIT_EFFORT`）。和 `effort` 同時給是 422。不支援 effort 的端點給了 `effort` 是 `LLM_CONFIG` |
| `system_prompt`、`user_prompt` | 是 | 原樣交給模型。服務不加任何東西，除了 §2.2 各家本來就會做的事（例如 OpenAI 相容把 schema 抄進系統提示） |
| `response_schema` | 是 | JSON Schema。可以直接給 Pydantic 的 `model_json_schema()`，`$defs`／`$ref` 由服務展平 |
| `request_id` | 否 | 見 §4.1 |
| `metadata` | 否 | 字串對字串，只進 log 與審計，不影響生成。後端會帶用途鍵，出問題時兩邊的 log 對得起來 |

`effort` 用兩個欄位表達三種狀態，而不是用保留字串（例如 `"omit"`）：現在刻意用 Enum 當「不傳」的記號，就是為了不和任何使用者給的字串相撞 〔讀：`base.py:58-64`〕，契約沿用同一個想法。

回應 200：

```json
{
  "request_id": "5b0c5a0e-0d1c-4f0a-9a43-1f0e8a6f0c11",
  "parsed_data": { "…": "…" },
  "raw_content": "{\"…\": \"…\"}",
  "model_label": "(claude-code)opus@high",
  "endpoint": "claude-code",
  "model": "opus",
  "effort": "high",
  "resolved_from": "request",
  "attempt_count": 1,
  "duration_ms": 35120
}
```

`parsed_data`、`raw_content`、`model_label`、`attempt_count` 對應 `LLMGenerateResult` 的四個欄位。`effort` 是實際生效的值（用了預設時回預設值，沒傳時回 `null`）。

`resolved_from` 說明這次的端點與模型是誰決定的：`request`（請求自己給的）、`app_default`（這把 key 設的預設）、`service_default`（整個服務共用的預設）。不管是哪一種，`endpoint`、`model`、`effort`、`model_label` 回的都是**實際用的值**，呼叫端永遠知道這次是哪個模型生成的。

行為：和現在逐字相同。服務**不**替 OpenAI 相容與 Gemini 多做 schema 複核（§1）。

### 4.3 `POST /v1/text` — 純文字生成

給不要 JSON 的應用。請求和 §4.2 一樣，但沒有 `response_schema`，多一個選填的 `temperature`；回應把 `parsed_data`、`raw_content` 換成一個 `text`。

**這是新功能，現在四個客戶端都沒有。** 各自要補的東西：

| 接法 | 要做的事 | 確定程度 |
|---|---|---|
| OpenAI 相容 | 不帶 `response_format`，取 `message.content` | 〔推〕直接可行 |
| Gemini 原生 | 不帶 `response_mime_type` 與 schema，取 `response.text` | 〔推〕直接可行 |
| claude-code | 不帶 `--json-schema`，取信封的 `result` | 〔推〕信封的形狀要實測 |
| antigravity | 不帶 `--json-schema`。現在刻意不讀 `response`，因為它「混有散文與 `toolAction` 等額外欄位」〔讀：`antigravity_client.py:57-59`〕；純文字模式下 `response` 乾不乾淨沒有測過 | 〔推〕**要實測，可能做不到** |

CLI 兩項要呼叫真的 CLI 才能確認，所以放在最後一個階段（§9 L5），而且要你同意才會跑。FluencyTides 自己不需要這個端點。

三種新寫的接法（`anthropic`、`openai-native`、`codex`，§2.1.1）沒有舊程式要顧，寫的時候就把結構化與純文字一起做。`/v1/text` 這個端點本身如果還沒做（L5 之前），純文字那一半就先不開放。

拒答與空內容的處理沿用結構化的規則（空內容重試、最後一次是安全拒答就報 `LLM_REFUSAL`）；沒有 JSON 可解析，所以沒有「壞 JSON」這一類。

### 4.4 `POST /v1/audio/structured` — 帶音檔的結構化生成

通用的「提示詞＋一段音檔 → 結構化 JSON」。錄音評分是它的一個用法；評分的樣板與結果的型別在後端。

請求是 `multipart/form-data`，兩個部分：

| 部分 | 內容 |
|---|---|
| `request` | `application/json`。欄位同 §4.2，但沒有 `effort`（音訊模型不帶 effort 〔讀：`endpoints.py:303-305`〕）；`user_prompt` 選填；多一個選填的 `temperature`（預設 0.3，和現在一樣）。`endpoint` 與 `model` 都不給時，用預設模型的 `audio` 那一格（§4.10） |
| `audio` | 音檔本體，帶檔名與 `Content-Type` |

```bash
curl -X POST http://llm-service:8100/v1/audio/structured \
  -H "Authorization: Bearer $LLM_SERVICE_API_KEY" \
  -F 'request={"endpoint":"audio","model":"gemini-3.5-flash","system_prompt":"…","response_schema":{…}};type=application/json' \
  -F 'audio=@rec_123.ogg;type=audio/ogg'
```

| 問題 | 決定 | 理由 |
|---|---|---|
| 音檔怎麼傳 | 直接放在請求裡（multipart），**不先上傳** | 唯一的來源是 Telegram 語音，很小（§2.3）；先上傳要多管一份檔案的生命週期；Gemini 這邊本來就是 `inline_data` |
| 為什麼不用 JSON＋base64 | multipart 不會膨脹三分之一，也和 OpenAI 的轉錄端點、Whisper 現在的送法一致 | |
| 大小上限 | 預設 20 MB（設定 `LLMSVC_MAX_AUDIO_BYTES`），超過回 413、`LLM_REJECTED` | Telegram Bot API 下載的上限大約也是這個數字 〔推〕；現在程式沒有任何檢查 〔代〕 |
| 接受的格式 | `audio/ogg`、`audio/wav`、`audio/mpeg`。依 `Content-Type` 判斷，沒有才看副檔名 | 現在三個評分器只認這三種 〔讀〕 |
| 模型的限制 | `model` 必須在端點的**音訊白名單**（`AUDIO_MODELS`）內 | 現在的規則 〔讀：`endpoints.py:28-31`〕 |
| 重試 | 2 次、單次 90 秒、總共 120 秒；回應不能用時不重試，報 `LLM_UPSTREAM` | 和現在一樣（使用者在 TG 等分數） |

各種送法的行為逐字保留：

| 端點類型／`audio_transport` | 服務做的事 |
|---|---|
| `gemini-native` | `inline_data`；`system_prompt`（後面接 `user_prompt`，有給的話）當成內容的第一段文字，不用 `system_instruction` |
| `openai`／`input_audio` | base64 `input_audio`；`system_prompt` 當系統提示；`user_prompt` 沒給時用現在那句固定的話 |
| `openai`／`image_url` | `.ogg` 先轉 MP3（**服務的映像要裝 FFmpeg**）；偽裝成 `image_url`；`json_object` 模式，並在系統提示後面加 JSON 結構的說明 |

有兩處沒辦法逐字保留，要你知道（§12 D13）：

1. Gemini 評分器現在把 Pydantic 類別交給 SDK 的 `response_schema`；經過 HTTP 之後只剩 JSON Schema，要改用 `response_json_schema`（文字客戶端現在的做法）。模型看到的約束應該相同 〔推〕。
2. 中轉站評分器的 JSON 說明現在寫死三個欄位（`score`、`feedback`、`transcript`）；通用的端點要改成由 schema 產生這段說明，文字會變。

這兩處都可以用「同樣的輸入，送給 SDK 的參數有沒有變」的測試固定住（假的 SDK，不打真的 API）。

### 4.5 `GET /v1/endpoints` — 列出端點與可選的模型

後端的白名單、`/setconfig` 的選項、工具設定頁、標籤的計算，都從這裡來。只列這把 key 可以用的端點，**不含金鑰與網址**。

```json
{
  "config_version": "sha256:9f2c…",
  "endpoints": [
    {
      "id": "claude-code",
      "type": "claude-code",
      "listed": true,
      "models": [ { "name": "opus", "efforts": ["low", "medium", "high"] }, { "name": "haiku", "efforts": [] } ],
      "audio_models": [],
      "audio_transport": null,
      "default_effort": "high",
      "label": { "prefix": "(claude-code)", "strip_model_prefix": "claude-" },
      "max_duration_seconds": 1810,
      "ready": true,
      "problem": null
    },
    {
      "id": "audio",
      "type": "gemini-native",
      "listed": true,
      "models": [ { "name": "gemini-3.5-flash", "efforts": [] } ],
      "audio_models": [ { "name": "gemini-3.5-flash", "efforts": [] } ],
      "audio_transport": null,
      "default_effort": null,
      "label": { "prefix": "(audio)", "strip_model_prefix": "" },
      "max_duration_seconds": 300,
      "ready": true,
      "problem": null
    }
  ],
  "skipped": [ { "id": "yinli", "reason": "API_KEY 未設定" } ]
}
```

| 欄位 | 用途 |
|---|---|
| `config_version` | 設定內容的雜湊。後端用它判斷快取要不要換，`/setconfig` 的選單版本也可以沿用 |
| `models`、`audio_models` | 白名單，形狀和現在的 `ModelOption` 一樣 |
| `default_effort` | 沒給 `effort` 時會用的值。後端算標籤要用（§7.4） |
| `label` | 這個端點的標籤規則。讓後端不用寫死「claude 要去掉 `claude-`」 |
| `max_duration_seconds` | 這個端點一次呼叫最久會跑多久（§4.8 的最壞情況）。呼叫端據此設自己的讀取逾時，不用寫死 900 |
| `ready`、`problem` | 靜態檢查的結果（金鑰有沒有、CLI 找不找得到、token 格式）。不打 API |
| `skipped` | 設定寫錯被跳過的端點與原因，給診斷用 |

這裡列的是「可以選哪些」。「現在預設用哪一個」另外用 `GET /v1/defaults` 查（§4.10）。

### 4.6 `POST /v1/check` — 試建檢查

對應現在「寫入設定前試建一次」與診斷端點的 CLI 探測。

```json
{ "endpoint": "claude-code", "model": "opus", "effort": "high", "omit_effort": false, "audio": false, "probe": "config" }
```

| `probe` | 做什麼 | 花不花額度 |
|---|---|---|
| `config`（預設） | 跑一次和現在建構子一樣的檢查：端點存在、白名單、effort、金鑰、CLI 執行檔、token 格式、工作目錄建得出來 | 不花 |
| `auth` | 另外送一個最小的請求確認真的能認證。對應現在診斷端點的 `?check_auth=true` 〔代〕 | **花**，只在使用者明確要求時用 |

成功回 `{ "ok": true, "model_label": "…", "detail": { "cli_path": "…", "cli_version": "…" } }`；失敗回 §5 的格式（幾乎都是 `LLM_CONFIG`）。`audio: true` 時檢查的是音訊白名單。

### 4.7 `GET /health` 與 `GET /v1/status`

`GET /health`（不用認證）只代表行程活著：

```json
{ "status": "ok", "service": "llm-service", "version": "1.0.0", "contract_version": "1.0", "git_sha": "c408607" }
```

`GET /v1/status`（要認證）給儀表板與診斷：每個端點的 `ready`、進行中的請求數、最近一次成功與失敗的時間與代碼、CLI 的版本。不打任何 API。

### 4.8 同步還是非同步

一次呼叫最久會跑多久 〔算〕：

| 接法 | 最壞情況 | 怎麼算的 | 平常 |
|---|---|---|---|
| OpenAI 相容、Gemini 原生（文字） | 約 300 秒 | 總時限 300 秒從這次生成開始起算，涵蓋所有請求與內容層的重試；用完就報 `LLM_TIMEOUT` 〔讀：`llm/failures.py` 的 `policy_for_rest_of`〕 | 幾秒到幾十秒 |
| claude-code | 約 1810 秒 | 2 次 × 900 秒＋暫時性失敗退避 10 秒。第一次自己逾時的話在 900 秒就報錯，不重試 | 約 35 秒一張 〔讀：`docs/archive/claude_cli_in_container_FEAT_2026-08-29.md` §7〕 |
| antigravity | 約 2740 秒 | 3 次 × 900 秒＋退避 10、30 秒 | 8～163 秒 〔讀：`.env.example` 第 11-B 區〕 |
| 聽音檔 | 120 秒 | 總時限 | 幾秒 |

**建議：同步。** 一個請求開著連線等到結果回來。

| 理由 | 說明 |
|---|---|
| 和現在一樣 | 現在就是在行程裡 `await` 這麼久。使用者等的時間沒有變長 |
| 中間沒有代理 | 後端和服務在同一個 Docker 網路，沒有 Cloudflare 那種 100 秒的限制。腳本到後端這一段本來就等這麼久 |
| 簡單 | 沒有 job 的狀態、保留期限、輪詢；服務重啟時也沒有「做到一半的 job」要處理 |

同步的代價：

- **連線中途斷掉，結果就丟了。** 後端重啟或網路閃斷時，服務那邊的 CLI 還會跑完（`subprocess.run` 在執行緒裡，取消不了 〔讀：`cli_base.py:606-617`〕），白花一次額度，後端拿不到結果。
- **瀏覽器或外網的應用不能直接這樣用**：中間有代理的話會被切斷。

**契約先留非同步的位置，等有應用需要再實作**（§9 L5）：

```text
POST /v1/structured         帶 "mode": "async" → 202，回 { request_id, status_url }
GET  /v1/requests/{id}      → { status: "running" | "done" | "failed", result | error }
                              可帶 ?wait=30 長輪詢；結果在記憶體保留一段時間
```

同一套機制也能讓同步的呼叫在斷線後用 `request_id` 把結果查回來。現在不做的原因：FluencyTides 用不到，而「記憶體裡的結果表」是一份新的狀態，要處理過期、重啟、同一個 `request_id` 重送，沒有使用者就不值得先寫。

### 4.9 併發與排隊

- 每個端點一個併發上限（設定值）：CLI 類預設 2（每次一個數百 MB 的行程 〔讀：`claude_cli_in_container` §6〕），HTTP 類預設 8。`codex` 例外，預設 1：它的登入憑證不能同時被兩個行程更新（§2.1.1）。
- 超過上限的請求排隊等，不拒絕。排隊的時間算在呼叫端的等待裡，`max_duration_seconds` 不含它，所以呼叫端的讀取逾時要再加一點餘裕。
- 這是新的行為：現在除了網頁的全站建卡鎖，沒有任何併發限制 〔代〕。預設值刻意放寬，不會讓現在跑得動的情況變慢。

### 4.10 預設模型：查詢、設定，請求沒給模型就用它

服務記住「現在預設用哪個模型」。應用可以查、可以改；請求沒有指定端點與模型時，服務就用它。這是給不想自己管模型設定的應用用的：設一次，之後每個請求只帶提示詞。

預設有兩格。聽音檔的模型必須在音訊白名單內，和文字的不能共用：

| 格 | 哪些端點會用到 | 內容 |
|---|---|---|
| `text` | `/v1/structured`、`/v1/text` | 端點、模型、effort（或明確不傳） |
| `audio` | `/v1/audio/structured` | 端點、模型 |

**查詢**

```text
GET /v1/defaults
```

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
| `source` | 這一格的值是哪一層給的：`app`（這把 key 自己設的）、`service`（整個服務共用的）、`env`（服務 `.env` 的初始值） |
| `effort` | 實際會用的值。設定時沒給，就是該端點的預設 effort |
| `problem` | 這個預設現在用不了的原因（例如模型已經不在白名單）；正常是 `null` |
| `version` | 每次有人改就加一。呼叫端有快取的話，用它判斷要不要重抓 |
| 整格是 `null` | 這一格沒有任何一層設定過 |

**設定**

```text
PUT    /v1/defaults/text     body：{ "endpoint", "model", "effort"（選填）, "omit_effort"（選填） }
PUT    /v1/defaults/audio    body：{ "endpoint", "model" }
DELETE /v1/defaults/text     拿掉這把 key 自己設的值，退回下一層（audio 同理）
```

```bash
curl -X PUT http://llm-service:8100/v1/defaults/text \
  -H "Authorization: Bearer $LLM_SERVICE_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"endpoint":"claude-code","model":"opus","effort":"high"}'
```

- 寫入前跑一次和 `/v1/check`（`probe=config`）一樣的檢查：端點存在、這把 key 可以用、模型與 effort 在白名單內、金鑰或 CLI 都在。不過就回 `LLM_CONFIG`，原本的值不動。這個檢查不花額度。
- 成功回 200，body 和 `GET /v1/defaults` 一樣。
- 改了之後，之後才到的請求用新的；已經在跑的不受影響。
- 每次修改記一行 log：誰、從什麼改成什麼。
- 加 `?scope=service` 時，改的是整個服務共用的那一層，這把 key 要有管理權限（§6.3）。

**請求沒給模型時怎麼決定**

```text
請求有給 endpoint 與 model          → 用請求的                    resolved_from = request
否則，這把 key 自己設過預設          → 用它                        resolved_from = app_default
否則，服務共用的預設                 → 用它                        resolved_from = service_default
      （用 API 設過的優先，沒有就用 .env 的初始值）
否則                                → LLM_CONFIG「沒有指定模型，服務也沒有設定預設模型」
```

- `endpoint` 與 `model` 要一起給，或都不給。只給一個是 422（`LLM_REJECTED`），服務不猜。
- 用預設時，effort 也跟著預設走，請求不能只換 effort。要用不同的 effort，就把三個都寫出來。
- **預設壞掉時，不會悄悄換成別的模型。** 例如預設的模型後來被移出白名單：`GET /v1/defaults` 的 `problem` 會寫原因，靠預設的請求回 `LLM_CONFIG`，直到有人把預設改掉。
- 回應一律帶實際用的 `endpoint`、`model`、`effort`、`model_label` 與 `resolved_from`（§4.2）。

**存在哪裡**

- 初始值寫在服務的 `.env`（§6.1），可以不設。
- 用 API 改過的值存在一個狀態檔（例如 `/app/state/defaults.json`，掛到主機，§9.5），服務重啟後還在。寫入時先寫暫存檔再改名；服務只有一個 worker，不會有兩個行程同時寫。
- 這是服務唯一落盤的狀態。它是一個小檔案，不是資料庫。

**範圍：每個應用各自一份，沒設才用共用的**（§12 D17）

| | 每把 key 各自一份＋共用的當後備（建議） | 只有一份共用的 |
|---|---|---|
| 一個應用改了預設 | 只影響自己 | 其他應用的下一個請求就換了模型，而且不會收到通知 |
| 複雜度 | 狀態檔多一層，以 key 的名字為鍵 | 最簡單 |
| 只有一個應用時 | 兩者沒有差別 | 兩者沒有差別 |

**和模型別名的差別**（§6.4）：預設只回答「沒指定時用哪一個」，每格只有一個，回應裡回的是實際的值。別名是替好幾組取名字，這次仍然不做。

FluencyTides 自己用不用這個預設，見 §7.1。

---

## 5. 錯誤契約

### 5.1 格式

服務的錯誤回應就是後端現在的 `ErrorResponse`，由 `ErrorResponse.from_error()` 從例外讀出各欄位 〔讀：`schemas/card.py:119-174`；設計書 §4.10〕：

```json
{
  "error_code": "LLM_CONFIG",
  "message": "Claude Code CLI 未認證或憑證失效。請在終端執行 `claude auth login` 後重試（可用 `claude auth status` 確認）。",
  "kind": "config",
  "retryable": false,
  "details": null
}
```

`kind` 是設計書 §4.2 的八種之一，或 `null`（內容問題）。`error_code` 是 `LLM_{類型}`，加上三個沒有類型的代碼：`LLM_REFUSAL`、`LLM_RETRY_EXHAUSTED`、`LLM_SERVICE_ERROR`（後備，正常不該出現）。

HTTP 狀態碼：

| 情況 | 狀態碼 | 說明 |
|---|---|---|
| 生成失敗（任何 `LLM_*`） | 502 | 和後端現在一樣（設計書 §9 D1：對外服務的失敗維持 502，語意交給 `kind`） |
| key 不對、這把 key 不能用這個端點 | 401／403 | body 仍是上面的格式，`kind` 是 `config` |
| 請求格式不對（包含 `endpoint` 與 `model` 只給了一個） | 422 | `LLM_REJECTED` |
| 沒給模型，服務也沒有可用的預設（§4.10） | 502 | `LLM_CONFIG`，和其他設定問題一樣 |
| 音檔太大 | 413 | `LLM_REJECTED` |
| 服務正在關機 | 503 | `LLM_UPSTREAM` |

**呼叫端一律看 body。** 只有 body 不是這個格式時（代理的錯誤頁、服務崩潰）才看狀態碼。

### 5.2 後端怎麼還原成同樣的例外

`(error_code, kind, message)` 三個值就足以決定例外的類別，因為現在的例外本來就是用 `of(kind, message)` 依類型挑類別的 〔讀：`core/exceptions/outbound.py:148-169`〕。類別和類型對不上時，直接建立會拋 `ValueError` 〔讀：`outbound.py:99-127`〕，所以還原時有類型的一律走 `of()`，內容類別（拒答、重試耗盡）不帶類型、直接建立：

```python
def error_from_response(body: ErrorBody) -> LLMServiceError:
    if body.error_code == "LLM_REFUSAL":
        return LLMRefusalError(body.message)
    if body.error_code == "LLM_RETRY_EXHAUSTED":
        return LLMRetryExhaustedError(body.message)
    if body.kind is not None:
        # of() 會挑對的子類別：quota／rate_limited → LLMQuotaError；upstream → LLMServiceUnavailableError
        return LLMServiceError.of(FailureKind(body.kind), body.message)
    return LLMServiceError(body.message)          # 後備：LLM_SERVICE_ERROR
```

| 服務回的 | 後端還原成 | `error_code` | `retryable` |
|---|---|---|---|
| `LLM_QUOTA`／`LLM_RATE_LIMITED` | `LLMQuotaError` | 不變 | `False`／`True` |
| `LLM_UPSTREAM` | `LLMServiceUnavailableError` | 不變 | `True` |
| `LLM_UNREACHABLE`、`LLM_TIMEOUT`、`LLM_CONFIG`、`LLM_REJECTED` | `LLMServiceError`（帶類型） | 不變 | 依類型 |
| `LLM_REFUSAL` | `LLMRefusalError` | 不變 | `False` |
| `LLM_RETRY_EXHAUSTED` | `LLMRetryExhaustedError` | 不變 | `True` |

**訊息原樣傳回，後端不改寫、不加前綴。** 生成腳本現在先看 `kind` 與 `error_code`，回應沒有錯誤代碼時才比對三個字串（`Quota`、「LLM API 在所有重試後仍回傳空內容」、`PROHIBITED_CONTENT`）〔讀：`failures.py:4-17`〕。代碼、類型、訊息都是服務那邊同一份程式產生的，原樣傳回就都還在。這一點用兩邊共用的測試資料固定住（§9.3）。

路由的脈絡（「LLM 用途 'jp_verb_pair' 依 route 層設定…建立客戶端失敗」）現在是用 `add_note` 附在例外上 〔讀：`routing.py:1169-1178`〕，還是由後端附，只是時機從「建客戶端」變成「呼叫失敗且類型是 `config`」（§7.6）。

### 5.3 後端自己會產生的錯誤

只有「和服務之間」出問題時，才由後端產生錯誤。服務前綴仍然是 `LLM`：對呼叫端來說就是「模型用不了」，TG 與網頁依類型顯示的訊息已經都寫好了。

| 情況 | 代碼 | 後端重試嗎 |
|---|---|---|
| 連不上服務（連線被拒、DNS、連線階段逾時） | `LLM_UNREACHABLE` | **重試**，共 3 次、等 0.5 與 1 秒、連線逾時 5 秒。請求沒送到，重送安全 |
| 送出後等不到回應（超過 `max_duration_seconds`＋餘裕） | `LLM_TIMEOUT` | 不重試：服務可能還在跑 |
| 送出後連線中斷 | `LLM_UPSTREAM` | 不重試：同上 |
| 回應不是契約的格式（代理的錯誤頁、服務崩潰） | `LLM_UPSTREAM` | 不重試 |
| 401／403 而且 body 不是契約格式 | `LLM_CONFIG`，訊息指向 `LLM_SERVICE_API_KEY` | 不重試 |

訊息要讓人分得出是「服務本身」還是「服務後面的模型商」：後端產生的訊息一律以「LLM 服務」開頭（例如「LLM 服務 連不上（ConnectError: …），共嘗試 3 次」），`details` 填 `origin=gateway`。

### 5.4 重試只在一層

| 層 | 重試什麼 | 次數 |
|---|---|---|
| 生成腳本 | 後端回的失敗裡 `retryable` 為真的 | 3（等 4～15 秒，不變） |
| 後端 → 服務 | **只有「連不上服務」** | 3 |
| 服務：內容層 | 空內容、壞 JSON、拒答；CLI 的修復重試 | 2～3（不變） |
| 服務：網路層 | 連不上模型商、逾時、5xx；限速照對方指定的秒數等一次 | 3（不變） |

和現在比，只多了「後端 → 服務」這一層，而它只在請求根本沒送到時才動，不會和下面兩層相乘。實作上是後端的 `outbound.call()` 配一個 `retry_on={UNREACHABLE}` 的政策；服務回的契約錯誤在分類器之前就已經還原成 `LLMServiceError`，`call()` 對不認得的例外原樣往外拋 〔讀：`outbound/calls.py:206-209`〕，所以不會被重試。

用守門測試固定住（比照現在的 `test_outbound_coverage.py`）：後端不准出現 SDK 的匯入，走 HTTP 的客戶端的政策不准含 `TIMEOUT` 或 `UPSTREAM`。

---

## 6. 設定與機密

### 6.1 哪些設定搬到服務

服務有自己的 `.env`，放在主機上（建議 `/DATA/AppData/LLMService/.env`，`chmod 600`）。鍵名盡量不改，搬的時候就是把那幾行移過去。

| 現在在後端 `.env` 的鍵 | 去處 | 說明 |
|---|---|---|
| `LLM_ENDPOINTS__<ID>__TYPE／BASE_URL／API_KEY／MODELS／SAFETY_SETTINGS／AUDIO_MODELS／AUDIO_TRANSPORT` | 服務 | 原樣 |
| `LLM_CLAUDE_CODE_MODELS`、`LLM_ANTIGRAVITY_MODELS` | 服務 | CLI 端點的白名單 |
| `LLM_CLAUDE_CODE_CLI_PATH／EFFORT／WORKDIR／TIMEOUT_SECONDS／AUDIT_DIR／OAUTH_TOKEN` | 服務 | `EFFORT` 變成這個端點的預設 effort |
| `LLM_ANTIGRAVITY_CLI_PATH／EFFORT／WORKDIR／TIMEOUT_SECONDS／AUDIT_DIR／ISOLATE_HOME` | 服務 | |
| `LLM_API_KEY`、`LLM_BASE_URL`（舊式單組） | 服務，**改寫成一個明確的端點** | 見下面的對照 |
| `AUDIO_API_KEY`、`AUDIO_BASE_URL`、`AUDIO_MODELS` | 服務，**改寫成名為 `audio` 的端點** | 見下面的對照 |
| `LLM_PROVIDER`、`LLM_MODEL_NAME` | **留在後端**，意思變成「`.env` 那一層預設的端點 ID 與模型」 | 路由的第三層是應用自己的事 |
| `AUDIO_EVALUATOR_PROVIDER` | 留在後端，只剩「預設的評分策略」這個意思 | 它現在同時決定策略、端點類型、送法 〔讀：`endpoints.py:559-605`、`capabilities.py:87-94`〕；後兩者搬到服務的 `audio` 端點定義 |
| `AUDIO_MODEL_NAME`、`STT_LLM_MODEL_NAME` | 留在後端 | `.env` 那一層的預設模型 |
| `STT_SERVER_URL`、`STT_MODEL_NAME`、`STT_MODELS`、`STT_API_KEY` | 留在後端 | Whisper 不搬 |
| `LLM_PARSE_BATCH_SIZE` | 留在後端 | 和模型商無關 |

後端新增兩個鍵：

```dotenv
# LLM 服務的位址與這個應用的 key
LLM_SERVICE_URL=http://llm-service:8100
LLM_SERVICE_API_KEY=
```

服務新增的鍵，預設模型的初始值（§4.10）：

```dotenv
# 可以都不設。用 API 改過之後以狀態檔為準
LLMSVC_DEFAULT__TEXT__ENDPOINT=claude-code
LLMSVC_DEFAULT__TEXT__MODEL=opus
LLMSVC_DEFAULT__TEXT__EFFORT=high
LLMSVC_DEFAULT__AUDIO__ENDPOINT=audio
LLMSVC_DEFAULT__AUDIO__MODEL=gemini-3.5-flash
LLMSVC_STATE_DIR=/app/state
```

服務新增的鍵，三種新的接法（§2.1.1；做到 N1～N3 時才加，`<ID>` 是你取的端點 ID，白名單的格式比照現有的）：

```dotenv
# Anthropic 的 API 金鑰
LLM_ENDPOINTS__<ID>__TYPE=anthropic
LLM_ENDPOINTS__<ID>__API_KEY=
LLM_ENDPOINTS__<ID>__MODELS=
LLM_ENDPOINTS__<ID>__MAX_TOKENS=16000
```

```dotenv
# OpenAI 官方的 API 金鑰（不用 BASE_URL）
LLM_ENDPOINTS__<ID>__TYPE=openai-native
LLM_ENDPOINTS__<ID>__API_KEY=
LLM_ENDPOINTS__<ID>__MODELS=
LLM_ENDPOINTS__<ID>__AUDIO_MODELS=
```

```dotenv
# OpenAI 的命令列（內建端點 codex，鍵名比照另外兩種命令列）
LLM_CODEX_MODELS=
LLM_CODEX_CLI_PATH=
LLM_CODEX_EFFORT=
LLM_CODEX_WORKDIR=
LLM_CODEX_TIMEOUT_SECONDS=900
LLM_CODEX_AUDIT_DIR=
LLM_CODEX_HOME=/app/state/codex
```

新端點的 ID 不要取 `google` 或 `openai`：這兩個 ID 現在有特殊規則（標籤不加前綴、不送 `safety_settings`）〔讀：`endpoints.py:153`；`labels.py:43-94`〕，而且舊的卡片標籤可能已經在用。

**舊式單組設定與內建的 `audio` 端點，在服務裡都改成明確定義。** 現在它們是由好幾個鍵「合成」出來的 〔讀：`endpoints.py:55-70`、`:816-882`〕，這是為了相容舊的 `.env`；新服務沒有舊檔要相容，不必帶著這段。對照：

```dotenv
# 後端現在（舊式單組）
LLM_PROVIDER=google
LLM_API_KEY=AIza…
LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
LLM_MODEL_NAME=gemini-3.1-pro-preview
```

```dotenv
# 服務的 .env：同一個端點，ID 仍是 google（標籤不加前綴的規則因此不變）
LLM_ENDPOINTS__GOOGLE__TYPE=openai
LLM_ENDPOINTS__GOOGLE__BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
LLM_ENDPOINTS__GOOGLE__API_KEY=AIza…
LLM_ENDPOINTS__GOOGLE__MODELS=["gemini-3.1-pro-preview"]
```

```dotenv
# 後端現在（內建 audio 端點）
AUDIO_EVALUATOR_PROVIDER=gemini_native
AUDIO_API_KEY=AIza…
AUDIO_MODEL_NAME=gemini-3.5-flash
AUDIO_MODELS=["gemini-3.1-flash-lite", "gemini-3.5-flash"]
STT_LLM_MODEL_NAME=gemini-3.1-flash-lite
```

```dotenv
# 服務的 .env：ID 必須仍是 audio（DB 的設定列用這個 ID）
LLM_ENDPOINTS__AUDIO__TYPE=gemini-native
LLM_ENDPOINTS__AUDIO__API_KEY=AIza…
LLM_ENDPOINTS__AUDIO__AUDIO_MODELS=["gemini-3.1-flash-lite", "gemini-3.5-flash"]
LLM_ENDPOINTS__AUDIO__MODELS=["gemini-3.1-flash-lite", "gemini-3.5-flash"]
```

`STT_LLM_MODEL_NAME` 原本是 `gemini-2.5-flash`。Google 已經不讓新使用者用這個模型（§14.4），所以改成 `gemini-3.1-flash-lite`，它本來就在 audio 端點的音訊白名單裡，文字白名單因此不必另外加。

要注意的規則：

- `google`／`openai` 這兩個 ID 預設不送 `safety_settings` 〔讀：`endpoints.py:153`、`:693-696`〕，改成明確定義後規則仍然成立，行為不變。
- `audio` 現在是保留的 ID，自訂端點不能用 〔讀：`endpoints.py:126-130`〕；服務要把它從保留清單拿掉。
- `.env` 那一層的組合現在「一律生效、自動加進白名單」〔讀：`endpoints.py:608-636`〕。拆開後白名單由服務把關，所以**後端 `.env` 預設的模型也要寫進服務的 `MODELS`**，否則會被服務拒絕。遷移時用 `GET /v1/endpoints` 對一次（§9 L2）。

沒有採用的做法：把 `endpoints.py` 連同「舊式合成」原樣搬過去，服務的 `.env` 就是後端那幾區整段複製。改動最少，但服務會永遠帶著 `LLM_PROVIDER` 這個只對 FluencyTides 有意義的概念。

依你的規範，正式機的 `.env` 不直接改；`v2` 第一次布建到正式機之前我會給完整的 sudo 指令（§9.0 的第 2 步）。正式機後端的 `.env` 在上線時只加不刪，搬走的舊鍵等跑穩才清。形狀大概是這樣（實際的鍵值到時候才填）：

建服務的資料夾：

```bash
sudo install -d -m 755 /DATA/AppData/LLMService
```

建 `.env`，擁有者與權限比照後端的 `.env`。`deploy_remote.sh` 是以登入的使用者執行 `docker compose`，由它讀 `env_file`，所以這個檔要和後端的 `.env` 一樣讀得到（不能是只有 root 能讀的 600）：

```bash
sudo install -m "$(stat -c %a /DATA/AppData/FluencyTides/backend/.env)" -o "$(stat -c %u /DATA/AppData/FluencyTides/backend/.env)" -g "$(stat -c %g /DATA/AppData/FluencyTides/backend/.env)" /dev/null /DATA/AppData/LLMService/.env
```

建 log 與狀態目錄。容器以 uid 1000 執行，這兩個目錄要讓它可以寫；狀態目錄之後會放 Codex 的登入憑證，權限收緊：

```bash
sudo install -d -m 755 -o 1000 -g 1000 /DATA/AppData/LLMService/logs
```

```bash
sudo install -d -m 700 -o 1000 -g 1000 /DATA/AppData/LLMService/state
```

備份後端的 `.env`（之後只加不刪）：

```bash
sudo cp -p /DATA/AppData/FluencyTides/backend/.env /DATA/AppData/FluencyTides/backend/.env.bak-20261203
```

`.env` 的內容照 `llm-service/llm_service/.env.example` 填；要填哪些值，等 L2 做完、後端的設定確定之後我會列出完整的對照。

本機的 `backend/.env`（先備份）與 `backend/.env.example` 會在同一個階段一起改。

### 6.2 CLI 的 token、工作目錄與審計

| 東西 | 放哪裡 | 說明 |
|---|---|---|
| Claude Code CLI 執行檔 | 服務的映像 | 把 `backend/Dockerfile:37-51` 那一段搬過去；後端的映像拿掉 |
| `LLM_CLAUDE_CODE_OAUTH_TOKEN` | 服務的 `.env` | 等同訂閱憑證。**只放在這一個地方**，後端的 `.env` 刪掉 |
| `~/.claude` | 不掛 volume | 用 token 認證是無狀態的 〔讀：`claude_cli_in_container` §3 D4〕 |
| CLI 工作目錄 | 容器內的專用空目錄，不掛 volume | 現在預設在 `backend/.claude_code_workdir` 〔讀：`cli_base.py:418-434`〕；服務裡改成自己的路徑 |
| 審計目錄 | 掛到主機 `/DATA/AppData/LLMService/logs/` | 三個檔的內容不變；`meta.json` 多記 `request_id`、呼叫的應用、`metadata`（多欄位，舊欄位不動） |
| antigravity | 服務的映像；登入憑證在 `state/` 底下（§14.6） | 2026-12-04 實測容器裡可以用訂閱帳號登入，憑證以檔案存在 `LLM_ANTIGRAVITY_WORKDIR` 旁的 HOME 裡，要你在每台主機登入一次 |
| Codex CLI 執行檔（N3） | 服務的映像 | 安裝方式實作時確認 |
| Codex 的登入憑證 `auth.json`（N3） | 掛進容器的可寫 volume（`LLM_CODEX_HOME`） | 內容等同訂閱憑證。CLI 會自己更新這個檔，所以不能唯讀，也不能和桌機共用同一份登入（§2.1.1） |
| 預設模型的狀態檔 | 掛到主機 `/DATA/AppData/LLMService/state/` | 沒有機密，只有端點 ID 與模型名（§4.10） |

審計檔裡是完整的提示詞與回答。其他應用也用這個服務之後，它們的內容也會落在同一個目錄；每個應用的 key 可以設定要不要審計（§6.3）。

### 6.3 存取控制

**建議：每個應用一把 key，各自列出可以用的端點。**

```dotenv
LLMSVC_API_KEYS__FLUENCYTIDES__KEY=…
LLMSVC_API_KEYS__FLUENCYTIDES__ENDPOINTS=*
LLMSVC_API_KEYS__FLUENCYTIDES__AUDIT=true
LLMSVC_API_KEYS__FLUENCYTIDES__ADMIN=true

LLMSVC_API_KEYS__OTHERAPP__KEY=…
LLMSVC_API_KEYS__OTHERAPP__ENDPOINTS=["yinli", "gemini"]
LLMSVC_API_KEYS__OTHERAPP__AUDIT=false
```

| 理由 | 說明 |
|---|---|
| 這個服務握有所有金鑰與訂閱 token | 沒有認證的話，同一個網路上任何東西都能花你的額度 |
| CLI 端點可以只開給特定應用 | 訂閱帳號的使用邊界（§10 R1）可以用這份清單落實：預設只有 FluencyTides 能用 `claude-code`、`antigravity`、`codex` |
| log 分得出是誰呼叫的 | 出問題時知道是哪個應用 |
| 預設模型分得出是誰的 | 每把 key 都可以查、可以改自己的預設，範圍限於自己可以用的端點；`ADMIN=true` 的 key 才能改整個服務共用的那一層（§4.10）。沒寫 `ADMIN` 就是 `false` |

另外不管有沒有 key：服務**不經 Cloudflare Tunnel 對外**，compose 預設不把埠開到主機（只在 Docker 網路內）。其他主機上的應用要用時，才開到區網。

沒有採用的做法：完全不認證、只靠內網（VoicePeakService 的做法 〔代〕）。VoicePeakService 沒有握任何金鑰，被亂用的後果只是佔用合成時間；這個服務不一樣。

### 6.4 模型別名

**建議不做。** 別名是指服務這邊定義 `fast`、`smart` 之類的名字，對到某個（端點、模型、effort）。

- FluencyTides 用不到：它的設定列存的就是端點、模型、effort 三個實際的值，卡片標籤也要記實際的模型。
- CLI 自己已經有別名（`opus`、`sonnet` 會跟著 CLI 版本指向新模型 〔讀：`.env.example` 第 11 區〕），再疊一層更難知道實際跑的是什麼。
- 換模型這件事，現在是在各應用的路由設定裡做的，不需要服務代勞。

如果之後某個應用想要，規則是：別名一定要解析成一組明確的值，而且回應裡回的是實際的值，不是別名。

預設模型（§4.10）不是別名：它只回答「請求沒指定時用哪一個」，每格只有一個，而且遵守同一條規則，回應裡回的是實際的值。

---

## 7. 後端怎麼接

### 7.1 路由留在後端

| | 留在後端（建議） | 搬到服務 |
|---|---|---|
| 用途鍵是誰的 | 各應用自己的。「自他動詞子卡」只有 FluencyTides 懂 | 服務要認識每個應用的用途鍵，或做成通用的「應用 × 鍵」設定表 |
| DB | 沿用 `cfg_capability_routes`（已經在 MySQL 語料庫），不用遷移 | 服務要有自己的 DB，或連 FluencyTides 的 MySQL；設定列要搬 |
| `/setconfig`、工具設定頁 | 幾乎不動，只是白名單的來源換成服務 | 兩個介面都要改成呼叫服務的管理 API；服務要多一組寫入的端點與權限 |
| 錄音評分 | 策略、Whisper、樣板都在後端，四種能力照舊一起解析 | `stt` 與 `audio_eval` 不是 LLM 的事，服務要嘛也管它們，要嘛路由被切成兩半 |
| 服務的複雜度 | 只有設定檔，加上一個存預設模型的小狀態檔（§4.10） | 有狀態（DB、快取失效、遷移） |
| 代價 | 每個應用要自己寫「用哪個模型」的設定方式。小的應用可以只在自己的設定檔寫死 | 換模型可以在一個地方做，不用進每個應用 |

結論：路由綁著應用的概念與應用的 DB，搬過去會把服務變成有狀態的、而且要懂 FluencyTides。留在後端。

**服務有了預設模型（§4.10）之後，FluencyTides 用不用它？** 建議先不用，照舊每個請求都明確帶端點、模型、effort。`/setconfig` 與工具設定頁寫的仍然是後端 DB 的設定列。理由：

- FluencyTides 的預設不只一個。文字生成、聽音檔、`stt_llm` 用的文字模型，在 `.env` 那一層各有自己的預設（`LLM_MODEL_NAME`、`AUDIO_MODEL_NAME`、`STT_LLM_MODEL_NAME`，§6.1），服務只有 `text` 與 `audio` 兩格，對不齊。
- 標籤要在呼叫之前算好（§2.7 第 3 點）。請求不帶模型的話，後端算標籤時看到的預設，和服務實際用的可能已經不一樣（中間有人改過），標籤就會標錯。
- 開發期間 L2、L3 有開關可以切回本機的客戶端（§9.1），那段期間還需要後端自己的 `.env` 預設。

之後如果想讓後端 `.env` 那一層改讀服務的預設（少一個要對齊的地方），做法是：後端解析到第三層時先 `GET /v1/defaults`，**再把讀到的值明確帶在請求裡**，而不是送一個不帶模型的請求。這樣標籤和實際用的模型一定一致。這是 §12 D9 的另一個選項。

### 7.2 白名單與端點清單改由服務提供

現在 `endpoints.py` 讀 `.env` 組出端點；拆完後端沒有這些設定了，改成向服務要（§4.5）。

- 後端新增一個「端點目錄」：啟動時抓一次，之後放在記憶體；`config_version` 變了才換。管理介面開啟時、寫入設定前會再抓一次。
- `get_endpoint()`、`list_endpoints()`、`list_audio_endpoints()` 的簽名不變，改成讀這份快取。它們是同步函式，被同步的檢查呼叫（`resolve_with`、`check_choice`）〔讀：`capabilities.py:241-280`、`routing.py:1029-1083`〕，所以抓取要放在另一個非同步的入口，不能塞進這幾個函式。
- **服務連不上、快取又是空的時候**（後端比服務早起來）：DB 那幾層不比對白名單、直接採用，解析結果標上 `catalog_unavailable`（比照現在的 `db_unavailable`）。理由：白名單的最終把關在服務，不合格的組合服務會回 `LLM_CONFIG`；為了一份暫時拿不到的清單把設定全部退回 `.env`，反而會悄悄換模型。
- 後端啟動不能因為服務沒起來而失敗（和現在「設定寫錯只跳過那個端點」同一個原則）。

### 7.3 一個走 HTTP 的客戶端

```text
backend/app/infrastructure/llm/
  base.py            留著，變薄：BaseLLMClient、OMIT_EFFORT、呼叫紀錄的掛鉤
  remote_client.py   新：RemoteLLMClient(BaseLLMClient)，generate_structured_data 打 /v1/structured
  service_api.py     新：httpx 客戶端、認證、錯誤還原（§5.2）、重試政策（§5.4）
  catalog.py         新：端點目錄（§7.2）；取代 endpoints.py 裡讀 .env 的部分
  factory.py         留著，變薄：create_llm_client() 的簽名不變，一律回 RemoteLLMClient
  labels.py          留著（§7.4）
  capabilities.py、routing.py   留著，只改白名單的來源
  failures.py        留著（後端自己產生的錯誤的措辭）
  刪掉：client.py、gemini_native_client.py、cli_base.py、claude_code_client.py、
        antigravity_client.py、anthropic_client.py、genai_errors.py、schema_utils.py
  openai_errors.py   Whisper 還在用 classify_openai，留著（或搬到 stt/）
```

`RemoteLLMClient` 用後端現成的零件：`outbound.http.new_async_client()`（連線逾時 5 秒、傳輸層不重試）與 `outbound.call()` 〔讀：設計書 §4.7、`outbound/calls.py`〕。不需要任何 SDK。

**現有呼叫端要不要改：**

| 呼叫端 | 要改嗎 |
|---|---|
| 服務層 7 個生成呼叫點 | **不用**。`Route.client()` 回的還是 `BaseLLMClient`，方法與回傳型別不變 |
| `stt_llm` 評分器 | 不用。它拿到的是注入的 `BaseLLMClient` |
| `voice.py` | 不用。它只認 `BaseAudioEvaluator` 與 `evaluator_for` |
| `capability_route_service` | 要：`_trial_build` 改呼叫 `/v1/check`；端點相關的匯入改讀目錄 |
| `runtime_config_service`（診斷端點） | 要：CLI 探測（`claude --version`、`auth status`、最小請求）改成轉述服務的 `/v1/status` 與 `/v1/check` |
| `models_menu.py`、`api/capability_routes.py` | 幾乎不用：它們用的 `list_providers`、`ModelOption`、`ProviderOption` 都還在 |
| `main.py` | 要：啟動時的 `log_endpoint_summary` 改成抓端點目錄；試建評分器那一段改成呼叫 `/v1/check` 或拿掉 |
| `dashboard_service` | 不用：呼叫紀錄掛在 `BaseLLMClient`／`BaseAudioEvaluator` 的子類別上，新的兩個類別照樣被記到 |
| 直接 import LLM 層的腳本（`build_llm_index*.py`、`analyze_pairs.py`） | 不用改程式，但本機 `.env` 要有 `LLM_SERVICE_URL` 與 key，而且要連得到一個服務 |
| `scripts/common/llm_label.py` | 要：本機推算標籤那條後備路徑用到 `resolve_client_class`，改成讀端點目錄 |
| 前端 | 不用。`/api/v1/capability-routes` 的回應形狀不變 |

### 7.4 模型標籤

標籤要在呼叫之前算得出來（§2.7 第 3 點），而且字串不能變（它已經寫在卡片與 `card_gen_log` 裡）。

- `labels.py` 是只依賴標準庫的 94 行 〔讀〕，**兩邊各留一份**。
- 後端算標籤需要三樣現在藏在客戶端類別裡的東西：端點 ID、要不要去掉模型名的前綴（claude 的 `claude-`）、沒給 effort 時的預設值。三樣都由 `GET /v1/endpoints` 提供（`label`、`default_effort`）。
- 服務每次回應也帶 `model_label`。後端的客戶端比對兩邊算的是否一樣，不一樣就記 ERROR 並以服務回的為準。這能擋住「兩邊的規則漂掉」，也就是 2026-08-28 誤標 190 筆紀錄那一類事故 〔讀：`labels.py:24-30`〕。

### 7.5 聽音檔的評分器

後端三個評分器合併成一個 `RemoteListenEvaluator(BaseAudioEvaluator)`：

```text
evaluate_audio(audio_data, audio_filename, prompt_text, context_text, reference_answers, …)
  1. 從端點目錄查出這個端點的類型
  2. 渲染樣板：disable_markdown = (類型是 gemini-native)        ← 和現在三個評分器各自的寫法相同
  3. POST /v1/audio/structured：system_prompt＝渲染結果、audio、response_schema＝三個欄位的 schema
  4. AudioEvaluationResult(**parsed_data)；evaluator_label＝模型名
```

- `stt_diff`、`stt_llm`、`AudioNotScoredError`、評分器的快取、`EvaluatorPlan`、`evaluation_metadata` 都不動。
- `build_listen_evaluator(endpoint, model)` 的簽名不變，回的是新的類別。
- 中轉站的 FFmpeg 轉檔搬到服務；後端的 `FfmpegClient` 留著（媒體上傳在用）。

### 7.6 行為的改變

拆完之後使用者看得到的差別，全部列在這裡：

| 情況 | 現在 | 拆完 |
|---|---|---|
| 金鑰沒設、找不到 CLI、effort 不合法 | 建客戶端時就報 `LLM_CONFIG`，一個請求都沒送 | 第一次呼叫時由服務報 `LLM_CONFIG`。代碼、類型、訊息相同，只是晚一步 |
| 錄音評分器建不出來（端點或金鑰的問題） | `AUDIO_EVALUATOR_UNAVAILABLE`（503），訊息說明是哪個用途的哪個能力 | 屬於 LLM 端點的問題改在評分時由服務報 `LLM_CONFIG`（502）。TG 依類型顯示的訊息一樣指向 `/setconfig`。Whisper 與策略的問題仍是 `AUDIO_EVALUATOR_UNAVAILABLE` |
| 寫入設定前的試建 | 在行程內建一次客戶端 | 呼叫 `/v1/check`。服務連不上時，寫入要失敗並說明原因（不能在沒檢查的情況下存進去） |
| 白名單 | `.env` 那一層的組合自動算進白名單 | 服務的白名單要明確包含它（§6.1） |
| LLM 服務停擺 | 不存在這種情況 | 所有要模型的功能回 `LLM_UNREACHABLE`；`stt_diff` 評分、所有不用模型的功能照常 |
| 後端重啟時正在跑的 CLI 生成 | 跟著行程一起結束 | 服務那邊會跑完，結果丟掉（§4.8） |
| 併發 | 沒有限制 | 每個端點有上限，超過的排隊（§4.9） |
| 診斷端點的 CLI 資訊 | 後端自己跑 `claude --version` | 轉述服務的回答 |

成功路徑的結果（生成的內容、標籤、嘗試次數）不變。

---

## 8. 程式放哪裡

### 8.1 比照 VoicePeakService 的形狀

VoicePeakService 的 repo 是兩個並列的子專案：服務本體與呼叫端範例；範例不 import 服務的程式，只經 HTTP 呼叫。契約是一份 Markdown（1329 行）加一份由程式匯出的 `openapi.json`，有測試確保兩者和實作一致；範例裡有一個照契約回應的假服務，給呼叫端的單元測試用 〔代〕。

新服務照同一個形狀：

```text
llm-service/                         ← 不論放哪個 repo，這個資料夾的內容都長這樣
├─ README.md                         子專案表、各自怎麼跑測試
├─ llm_service/                      服務本體
│  ├─ app/
│  │  ├─ main.py                     FastAPI 進入點
│  │  ├─ config.py                   設定（端點、CLI、key）
│  │  ├─ api/router.py               §4 的端點
│  │  ├─ auth.py                     應用的 key 與可用端點
│  │  ├─ errors.py                   FailureKind、OutboundError、LLM* 例外（§8.2）
│  │  ├─ outbound/                   共用呼叫層（§8.2）
│  │  ├─ providers/                  client.py、gemini_native_client.py、cli_base.py、
│  │  │                              claude_code_client.py、antigravity_client.py、
│  │  │                              openai_errors.py、genai_errors.py、schema_utils.py、failures.py
│  │  ├─ audio/                      三種送音檔的方式、ffmpeg
│  │  ├─ endpoints.py、labels.py、factory.py
│  │  └─ schemas.py                  請求與回應的 Pydantic 模型（契約的單一來源）
│  ├─ docs/design/api_reference.md   契約文件
│  ├─ docs/design/openapi.json       機器可讀的規格（腳本匯出）
│  ├─ docs/design/usage_examples.md  調用範例
│  ├─ tests/                         unit/（不打真的 API）、live/（預設不跑）
│  ├─ Dockerfile、docker-compose.yml、requirements.txt、requirements.lock、.env.example
└─ llm_client_example/               呼叫端範例
   ├─ example_app/llm.py             一個只依賴 httpx 的 async 客戶端：涵蓋所有端點與錯誤還原
   ├─ tests/fake_llm_service.py      照契約回應的假服務（httpx.MockTransport）
   └─ README.md                      「接這個服務要注意的事」
```

範例的客戶端不做成可安裝的套件，讓人直接複製（VoicePeakService 的做法 〔代〕）。FluencyTides 後端的 `RemoteLLMClient` 是另一份實作，因為它要接後端自己的 `outbound.call()`、例外與呼叫紀錄。

### 8.2 共用的程式怎麼處理

`outbound/`（約 640 行）與 `core/exceptions/outbound.py`（167 行）兩邊都要：後端的 AnkiConnect 與 Whisper 在用，服務的客戶端也在用 〔讀；行數見盤點〕。

| 做法 | 好處 | 代價 |
|---|---|---|
| **A. 各留一份**（建議） | 兩邊沒有任何建置上的關聯；搬到獨立 repo 時不用動 | 約 800 行有兩份，之後改其中一邊不會自動同步 |
| B. 抽成一個小套件，兩邊安裝 | 只有一份 | 多一個要發版的東西；後端的 Docker 建置範圍是 `./backend` 〔讀：`main.yml:158`〕，同 repo 也要改建置方式；獨立 repo 則要用 git 依賴 |
| C. 服務放在 `backend/` 裡面、共用同一份程式與映像 | 最少的搬動 | 不是獨立的服務：映像、依賴、發版都綁在一起，其他應用等於依賴整個 FluencyTides 後端 |

選 A 的理由：真正要保持一致的不是這 800 行程式，而是**線上的格式**（八種類型的字串、代碼的規則、錯誤回應的欄位）。那是契約，用兩邊共用的一份測試資料固定（§9.3），不靠共用程式。這 800 行本身已經穩定，設計書也寫了它是「連同 `outbound/` 整包搬過去」〔讀：設計書 §8〕。等出現第三個使用者再考慮 B。

### 8.3 同一個 repo 還是獨立的 repo

| | 同一個 repo 的頂層資料夾 `llm-service/` | 獨立的 repo |
|---|---|---|
| 遷移期間 | 「服務加一個功能」與「後端改用它」可以在同一個分支、同一次 CI 裡 | 兩個 repo 兩個 PR，要自己顧先後順序 |
| 搬程式 | `git mv`，歷史留著 | 複製過去，歷史斷掉（或用 `git filter-repo` 帶過去） |
| CI 與部署 | 在現有的 workflow 加一組工作；Portainer 加一個 stack，compose 取自同一個 repo | 新的 workflow、新的 secrets、新的 GHCR 套件、新的 webhook |
| 其他應用看契約 | 要到 FluencyTides 的 repo 裡找 | 契約就在服務自己的 repo |
| 獨立性 | 靠紀律：`llm-service/` 與 `backend/` 互不 import（加一個守門測試） | 結構上保證 |
| 版本 | 跟著 FluencyTides 的 commit | 自己的版本號與發版節奏 |

**建議：先放同一個 repo 的 `llm-service/`，等遷移做完、契約穩定後再搬到獨立的 repo。** 遷移的每一階段都是兩邊一起動（§9），放在一起可以讓每個階段是一個原子的變更。資料夾內部從第一天就照 §8.1 的形狀，而且不 import `backend/` 的任何東西，之後要搬就是把這個資料夾拿出去。

如果你確定短期內就有第二個應用要接，或是希望它從一開始就和 FluencyTides 的發版脫鉤，那就直接開獨立的 repo；多的是前面表格裡那些設定工作（§12 D3）。

---

## 9. 遷移步驟

### 9.0 分支與上線順序

你已經決定這次做成一個大版本：對外請求統一、LLM 拆分都先進整合分支 `v2`，功能全部確認完才合回 `main`。

```text
main ─────────────────────────────────────────────────────────●  CI 與 Portainer 只部署這裡
        \                                                    /
         v2 ──（對外請求統一 P1～P6）──●────────────────────●   用 deploy_remote.sh 手動布建到正式機，確認完才合回 main
                                        \                  /
                                         feat/llm-service ●     每階段只 commit，做完合回 v2
```

| 事項 | 做法 |
|---|---|
| 實作分支 | 從 `v2` 開（例如 `feat/llm-service`）。每個階段只 commit，全部做完再總結審查 |
| 合併 | 合回 `v2`。**不對 `main` 開 PR** |
| 上正式機 | `v2` 用 `deploy_remote.sh` 手動布建到正式機來確認，不走 CI（已決定，§12 D22）。確認完才合回 `main`，那時 CI 與 Portainer 才接手 |
| `v2` 現在的狀態 | 已經在 `origin/v2`（`52cce21`）〔讀：`git branch -r`〕。之後的 push 仍然要你說了才做 |

**CI 幫不上 `v2` 的忙。** CI 只在 `main` 的 push 與對 `main` 的 PR 自動跑；其他分支只能手動觸發，而且只跑 lint 與測試，不建映像、不部署 〔讀：`main.yml:31-36`、`:60`、`:220-223`〕。所以在 `v2` 上的每個階段：

| 能確認的 | 怎麼確認 |
|---|---|
| 程式與契約 | 測試（§9.2），本機跑或手動觸發 CI |
| 整條路真的通 | 開發期間：在桌機上把服務跑起來（直接跑或本機容器），後端開關切到 `service`，由你實際生成一次、評一次錄音。全部做完之後：手動布建到正式機再做一次（見下） |
| **容器層面的東西** | 服務的映像建不建得起來、映像裡的 Claude Code CLI 用 token 能不能認證、FFmpeg、compose 的網路。這些要有映像才驗得到。`deploy_remote.sh` 直接在正式機上建映像，所以合併之前就能在正式機上驗（見下） |

**`v2` 怎麼上正式機：手動 SSH 布建，不走 CI**

你已經決定兩件事（§12 D21、D22）：

- 刪掉後端舊的那套 LLM 程式（L4）也放進 `v2`。`v2` 的後端沒有本機的客戶端，也沒有切換用的開關。
- `v2` 用 repo 根目錄的 `deploy_remote.sh` 手動布建到正式機，不走 CI。

`deploy_remote.sh` 在開發機上執行：把指定的分支傳到正式機、在正式機上建映像、只重建指定的容器、確認容器回報的 commit 對得上 〔讀：`docs/archive/ssh_manual_deploy_FEAT_2026-10-20.md`、`deploy_remote.sh`〕。用它布建 `v2`，前一版計畫書擔心的兩件事就不存在了：

| 前一版的問題 | 用 `deploy_remote.sh` 之後 |
|---|---|
| 服務的映像要等 `main` 的 CI 才建得出來，所以服務沒辦法在合併之前先放上正式機 | 映像直接在正式機上建，不需要 CI，也不需要 GHCR |
| 退回要還原 `main` 再等 CI 重建，約 11～12 分鐘 | 腳本每次部署前自動把正在用的映像標成 `pre-<舊 commit>`，退回是一行指令，不用重建 〔讀：`deploy_remote.sh:222-231`、`:246-259`〕 |

所以 `v2` 可以先在正式機上跑到你確認完。在那之前 `main`、CI、Portainer 的 stack 設定都不動。

**腳本要先認得服務這個目標**（算在 L1，§9.1）。它現在只認得 `frontend`、`backend`、`all` 〔讀：`deploy_remote.sh:87`〕：

| 要改的 | 現在的寫法 | 改成 |
|---|---|---|
| 目標 | `frontend`、`backend`、`all` | 多一個 `llm-service`；`all` 的順序是服務 → 後端 → 前端 |
| 建置路徑與 compose 檔 | 寫死成 `$SRC/<目標>` 與 `$SRC/<目標>/docker-compose.yml` 〔讀：`:239-240`、`:257`〕 | 每個目標各自查。服務的在 `llm-service/llm_service/`（§8） |
| 映像名 | `ghcr.io/jacky917/fluencytides-<目標>` 〔讀：`:50`、`:240`〕 | 服務的映像名要和它的 compose 檔、CI（§9.4）三邊一致 |
| 容器名 | 假設是 `fluencytides-<目標>` 〔讀：`:217`、`:225`〕 | 每個目標各自查 |
| 確認上線 | 在主機上打 localhost 的埠 〔讀：`:173-178`〕 | 服務不開埠到主機（§9.5），改成用 `docker exec` 進容器打 `/health`，比對 `git_sha` |
| 回滾 | 只接受 `frontend`、`backend` 〔讀：`:81`〕 | 也接受 `llm-service` |

**第一段：在正式機上試 `v2`（合併之前）**

1. 在本機跑檢查。腳本不跑任何檢查，要自己先跑 〔讀：`ssh_manual_deploy` §2〕。

   ```bash
   cd backend && python -m ruff check app scripts tests && python -m pytest tests -q
   ```

   ```bash
   cd llm-service/llm_service && ruff check app tests && python -m pytest tests -q
   ```

   ```bash
   cd frontend && npm run lint && npm test && npm run build
   ```

2. 主機上建好服務的目錄與 `.env`（§6.1 的 sudo 指令）。後端的 `.env` **只加不刪**：加上 `LLM_SERVICE_URL`、`LLM_SERVICE_API_KEY`，舊的金鑰與端點設定先留著。舊後端不認得新的鍵，會直接忽略 〔讀：`config.py:150-153` 的 `extra="ignore"`〕。

3. 先只部署服務。這時候舊後端照常運作，還沒有人呼叫服務。

   ```bash
   ./deploy_remote.sh llm-service --ref v2
   ```

   部署完確認 `GET /v1/endpoints` 的清單和預期一致、`POST /v1/check`（`probe=config`）對每個端點都過。

4. （要你同意）對 `claude-code` 端點跑一次 `probe=auth`，確認映像裡的 CLI 真的能認證。會花一點額度。

5. 部署後端與前端。`v2` 的前端也有改 〔代：`git diff --name-only main v2` 有 76 個前端的檔案〕。腳本會自動留下回滾點。

   ```bash
   ./deploy_remote.sh all --ref v2
   ```

6. 你實際生成一張卡、評一次錄音。

7. 出問題時把後端退回去（前端同理）。退回的是舊映像，加上沒有刪過鍵的 `.env`，也就是原本自己呼叫模型的後端。服務的容器可以留著，沒有人會呼叫它。

   ```bash
   ./deploy_remote.sh rollback backend
   ```

   ```bash
   ./deploy_remote.sh rollback frontend
   ```

**試跑期間要記得的事**

- **腳本繞過 Portainer。** 這段期間只要 `main` 有後端或前端的 push（CI 會部署），或在 Portainer 按「Pull and redeploy」，正式機就會被 `main` 的映像蓋回去 〔讀：`ssh_manual_deploy` §2〕。蓋回去的是舊的後端，`.env` 沒刪過所以能正常運作，只是 `v2` 不見了；再跑一次第 5 步就回來。
- **改了後端 `.env` 之後，用腳本重新部署後端才會生效。** 不要用 Portainer 的重新部署，那會拉回 `main` 的映像。
- 映像建在正式機上，只有它的架構（amd64），不會推到 GHCR 〔讀：`ssh_manual_deploy` §2〕。
- 回滾時重建容器用的 compose 檔，是正式機上那份原始碼目前的版本，也就是 `v2` 的 〔讀：`deploy_remote.sh:257-258`〕。所以 `v2` 不要拿掉後端 compose 檔裡舊映像還需要的東西（掛載、`env_file`）。
- 回滾指令有沒有實際執行過，文件裡找不到紀錄；2026-10-20 的驗收清單這一項沒有打勾 〔讀：`ssh_manual_deploy` §8〕。退路只有這一條，建議在第 5 步之前先對前端演練一次回滾。

**第二段：`v2` 合回 `main`（你確認完之後）**

8. `v2` 合回 `main`。CI 建後端、前端、服務三個映像並推到 GHCR，再呼叫後端與前端 stack 的 webhook。正式機換成 GHCR 的映像，程式和第 5 步跑的是同一版。服務這時候仍然是腳本建的那個容器在跑，不會停。
9. 在 Portainer 建服務的 Git stack（§9.5）。stack 的名稱要和 compose 檔的 `name:` 相同，它接手的才是腳本建的那個容器 〔推：後端現在就是這樣同時被 Portainer 與腳本管理，`backend/docker-compose.yml:1`；服務的沒有試過〕。把 Portainer 給的 webhook 網址加進 GitHub 的 secret。
10. 第一次 CI 跑到部署時，服務的 stack 還不存在。部署工作在沒有那個 secret 時要跳過服務那一步，不能讓整個部署失敗（§9.4）。
11. 跑穩之後，才把正式機後端 `.env` 裡搬走的舊鍵清掉（到時候給 sudo 指令）。清掉之後，`pre-*` 的舊映像就不能直接拿來退回了。

**退回的時候，什麼會受影響**

合併之前的退回是第 7 步的回滾指令。合併之後，`pre-*` 的回滾點還在主機上，緊急時同一行指令仍然可以用 〔推〕，但下一次 CI 部署會再蓋掉它；要長期退回得還原 `main`。

| 項目 | 會不會受影響 | 依據 |
|---|---|---|
| MySQL 的表結構 | 不會。`v2` 相對 `main` 沒有改資料庫層的任何檔案；LLM 拆分也不改表、不加表（設定仍然存在 `cfg_capability_routes`，§7.1） | 〔代：`git diff main v2 -- backend/app/infrastructure/database backend/scripts/database` 沒有輸出〕 |
| 語料庫、卡片 | 不會。服務不連 MySQL、不連 Anki，只收提示詞、回結果（§3.1）。寫資料的仍然是後端；服務出錯時後端拿到的是例外，和現在模型商出錯時走同一條路 | 〔推：依本計畫的設計〕 |
| `cfg_capability_routes` 裡的設定 | 資料不會壞，但有一種情況要知道：`v2` 在正式機上跑的期間如果把某個用途指到新的端點（例如 `codex`），退回之後舊程式不認得它，會跳過那一列、記一則警告、改用下一層設定（最後是 `.env`）。那一列還在，再升上去就恢復 | 〔讀：`main` 的 `routing.py:1065`〕 |
| 正式機後端的 `.env` | 舊程式要用舊的金鑰與端點設定。所以只加不刪（第 2 步），到第 11 步才清；在那之前退回都不用動 `.env` | 〔讀：`config.py:150-153`〕 |
| 服務的狀態檔與 log | 留在主機的資料夾，舊後端用不到，也不會被刪 | §6.2 |
| git 的歷史 | 合併之前的退回不動 git。合併之後如果還原 `main`，下次要再把 `v2` 合回來，得先把「那一次還原」也還原。動 `main` 之前我會先問你 | |

### 9.1 階段

照「每階段只 commit，全部做完再總結審查」。每一階段都是一組可以單獨驗證、單獨還原的 commit，全部在從 `v2` 開的分支上（§9.0）。

| 階段 | 內容 | 做完後的狀態 | 怎麼退回 |
|---|---|---|---|
| **L0 契約與骨架** | 服務的骨架：設定、認證、錯誤格式、`/health`、`/v1/endpoints`、`/v1/status`、`/v1/defaults`（含狀態檔）；契約文件第一版與 `openapi.json`；CI 加 lint 與測試（還不建映像） | 後端完全沒動 | 不用退 |
| **L1 服務的文字生成** | 把四個客戶端、`outbound/`、分類器、`schema_utils`、`endpoints.py`、`labels.py` **複製**到服務（後端的先留著）；`/v1/structured`、`/v1/check`；Dockerfile（含 Claude Code CLI）與 compose 檔；`deploy_remote.sh` 加上 `llm-service` 這個目標（§9.0）；CI 加上建映像與部署的工作（合回 `main` 才會跑到） | 服務可以在桌機上跑起來，但沒有人呼叫它。後端沒動 | 還原這組 commit |
| **L2 後端加上走 HTTP 的客戶端（有開關）** | `RemoteLLMClient`、`service_api.py`、端點目錄、標籤比對；開關 `LLM_BACKEND_MODE=local\|service`，預設 `local`；`_trial_build` 與診斷端點在 `service` 模式下改走服務 | `local` 時行為不變；在桌機上切到 `service` 驗證。這個開關只在開發期間存在：L4 會把它刪掉，正式機不會看到它（§9.0） | 把開關改回 `local` |
| **L3 聽音檔的評分** | 服務：`/v1/audio/structured`、三種送法、映像加 FFmpeg。後端：`RemoteListenEvaluator`；開關 `AUDIO_LLM_MODE=local\|service` | 同 L2 的做法，另一個開關 | 同 L2 |
| **L4 刪掉後端舊的那套** | 後端刪掉本機的客戶端、三個聽音檔的評分器、兩個開關、相關的設定欄位與測試；`requirements` 拿掉 `google-genai`、`anthropic`、`jsonschema`、`aiohttp`（先確認沒有別處在用）；Dockerfile 拿掉 Claude Code CLI；本機的 `.env`（先備份）與 `.env.example` 清掉搬走的鍵。**在 `v2` 裡做**（已決定，§12 D21） | 後端不再持有任何模型商的客戶端。合回 `main` 的就是這個狀態 | 在 `v2` 上：還原這個 commit，並把備份的 `.env` 放回去。在正式機上：`deploy_remote.sh` 的回滾點（§9.0）。正式機後端的 `.env` 不在這個階段清，等跑穩才清 |
| **L5 給其他應用的部分** | `/v1/text`；非同步模式與 `/v1/requests/{id}`；呼叫端範例與假服務；`usage_examples.md` | FluencyTides 不受影響 | 各自獨立 |
| **L6（如果決定）搬到獨立 repo** | 把 `llm-service/` 拿出去；新的 CI 與 webhook | | |
| **N1 `anthropic`（API 金鑰）** | 服務：`AnthropicLLMClient` 的本體、`classify_anthropic`、`anthropic` 套件、端點類型；測試用假的 SDK | 服務多一種端點類型。沒有人把設定指過去之前，什麼都不變 | 服務的 `.env` 拿掉那個端點 |
| **N2 `openai-native`（API 金鑰）** | 服務：`LLMClient` 的薄變體（strict `json_schema`、`reasoning_effort`、不送 `safety_settings`）；聽音檔走 `input_audio` | 同上 | 同上 |
| **N3 `codex`（命令列）** | 服務：`CodexLLMClient(HeadlessCliLLMClient)`；映像加 Codex CLI；`auth.json` 的 volume；併發上限 1 | 同上 | 同上；映像多的那一層可以留著 |

**L 階段是搬，N 階段是新寫，兩者互不相依。** N1～N3 只動服務，L1 之後任何時候都可以做，建議的順序是由易到難：N1 → N2 → N3（§12 D19）。後端原則上不用改：新的端點會出現在 `GET /v1/endpoints`，`/setconfig` 與工具設定頁就選得到 〔推〕。

N 階段和搬遷分開的理由：搬的部分可以用「搬之前與搬之後，送給 SDK 的參數一樣」來驗證，不用呼叫真的模型（§9.2）；新寫的沒有「之前」可以比，每一種都要真的呼叫一次才算驗收，要你來做或明確同意。N3 另外要你在桌機登入一次 Codex，把 `auth.json` 放到主機。兩種工作混在同一個階段，出問題時會分不出是搬壞了還是新寫的有問題。

`openai` 這個套件後端在 L4 之後還要留著：Whisper 的客戶端用它 〔讀：`stt/whisper_client.py:36`〕。

L1 用「複製」而不是「搬」，是為了讓 L2、L3 的開關兩邊都有完整的實作可以切。同一份程式有兩份的期間（L1 到 L4），原則是**只修服務那一份**；後端那一份凍結，除非是安全性的修正。

### 9.2 每個階段怎麼驗證（不呼叫真的 LLM）

| 驗證 | 做法 |
|---|---|
| 服務的客戶端行為沒變 | 測試跟著程式一起搬（§9.3）；它們本來就用假的 SDK、`httpx.MockTransport`、patch `subprocess.run` 〔代〕 |
| 契約 | `openapi.json` 與實作一致的測試；兩邊共用的錯誤案例（§9.3） |
| 送給 SDK 的參數沒變 | 對同一組輸入，比較搬之前與搬之後送進假 SDK 的參數。聽音檔的三種送法尤其需要（§4.4） |
| 後端 → 服務 | 後端的測試用一個照契約回應的假服務（`httpx.MockTransport`）：每一種錯誤代碼還原成對的類別、只有連不上會重試、訊息原樣傳回 |
| 布建到正式機之後 | `GET /health` 的 `git_sha`（`deploy_remote.sh` 會自動比對）；`GET /v1/endpoints` 的清單和預期一致；`POST /v1/check`（`probe=config`）對每個端點都過 |
| **真的生成一次** | **需要你來做或明確同意**：在 `v2` 上是桌機切到 `service` 之後（L4 之後就只有這一條路）生成一張卡、評一次錄音；布建到正式機之後再做一次（§9.0 第 6 步）。或同意我跑一次 `probe=auth`（會花一點額度）。我不會自己呼叫真的模型 |

### 9.3 測試怎麼搬

現有測試的數量見 §2.5 的盤點 〔代〕。

| 測試 | 去處 |
|---|---|
| `test_llm_client_network`、`test_gemini_native_client`、`test_claude_code_client`、`test_antigravity_client`、`test_genai_errors`、`test_llm_base`、`test_llm_factory`、`test_llm_endpoints`（約 250 個） | 跟著程式搬到服務。L1 時複製，L4 時從後端刪掉 |
| `test_audio_eval_network` | 三個聽音檔的評分器那部分搬到服務（L3）；Whisper 那部分留在後端 |
| `test_outbound_calls`、`test_outbound_httpx`、`test_outbound_errors`、`test_outbound_coverage` | 兩邊各一份（§8.2） |
| `test_llm_labels` | 兩邊各一份，另加「兩邊對同一組輸入算出一樣的標籤」 |
| `test_llm_routing`、`test_capability_route_service`、`test_capability_routes_api`、`test_models_menu`、`test_recording_eval_routing`、`test_stt_dual_mode` | 留在後端。`conftest.py` 裡清空端點的那個自動 fixture 改成提供一份假的端點目錄 |
| `test_runtime_config_read` | 留在後端，改寫（診斷端點改成轉述服務） |
| 服務層的測試（人脈卡、三語卡、讀音判斷…） | **不用動**：它們替換的是模組層的 `Route` 常數 |
| `test_script_backend_errors` | 不用動：腳本打的是後端 |
| 新：後端 `test_remote_llm_client`、`test_remote_listen_evaluator` | 新增 |
| 新：服務的 API、認證、併發、`openapi` 一致性 | 新增 |

**兩邊共用的契約測試資料**：一個 JSON 檔列出每一種錯誤回應（代碼、類型、`retryable`、訊息裡必須有與不能有的字串），服務的測試確認「這種失敗會產生這個回應」，後端的測試確認「這個回應會還原成這個例外」。repo 已經有這種做法：`shared/deep_link_cases.json`、`shared/web_action_requests.json` 〔讀：`shared/`〕。

```bash
cd llm-service/llm_service
python -m pytest tests -q
ruff check app tests
```

```bash
cd backend
python -m pytest tests -q
ruff check app scripts tests
```

### 9.4 CI

在 `.github/workflows/main.yml` 加（放同一個 repo 的情況）。這些工作寫在 `v2` 的分支裡。lint 與測試那一項在 `v2` 上可以手動觸發。建映像與部署照現有的規則只在 `main` 跑，要等合回 `main` 才會第一次跑到；`v2` 上正式機不靠 CI，用 `deploy_remote.sh`（§9.0）：

| 工作 | 內容 |
|---|---|
| `detect-changes` | 多一個 filter：`llm-service/**` |
| `llm-service-lint-test` | 比照 `backend-lint-test`：Python 3.13、`requirements.lock`、ruff、pytest |
| `llm-service-docker` | 比照 `backend-docker`：建 `ghcr.io/jacky917/fluencytides-llm-service`，amd64＋arm64，帶 `GIT_SHA`。Claude Code CLI 的安裝層放在複製原始碼之前，和現在一樣吃快取 |
| `deploy` | 多一個 webhook（secret `PORTAINER_WEBHOOK_LLM_SERVICE`）與上線確認。這個 secret 還沒設定時跳過服務那一步，不讓整個部署失敗：合回 `main` 的第一次，服務的 stack 還不存在（§9.0 第 10 步） |

上線確認的問題：服務不對外，CI 打不到它的 `/health`。做法是讓後端的 `/api/health` 多回一個 `llm_service.git_sha`（後端即時去問服務），CI 輪詢這個值。服務單獨部署時也適用。

另外加一個守門測試：`llm-service/` 與 `backend/` 互不匯入對方的模組（兩邊的頂層套件名都叫 `app`，所以檢查的是建置範圍與 `sys.path`，各自的測試只看得到自己的資料夾）。

部署時間：`ci-pipeline-durations` 記的是 main 部署約 4 分（有快取）到 11～12 分（後端重建）。L4 之後後端的映像少了 CLI 那一層與幾個 SDK，重建應該會快一些 〔推〕；服務的映像則接手那一層。

### 9.5 Portainer

- 建 stack 的時機是 `v2` 合回 `main` 之後（§9.0 第 9 步）。在那之前服務由 `deploy_remote.sh` 建的容器在跑，不經 Portainer。stack 的名稱要和 compose 檔的 `name:` 相同，Portainer 接手的才是同一個容器。
- 新增一個 Git stack（例如 `llm-service`），compose 路徑 `llm-service/llm_service/docker-compose.yml`，設定比照現有兩個 stack：Webhook＋Re-pull image＋Force redeployment 〔讀：`main.yml:21-24`〕。
- 加入同一個外部網路 `fluencytides_net`，後端用服務名 `llm-service` 連。
- `env_file: /DATA/AppData/LLMService/.env`。這個路徑要以相同的路徑掛進 Portainer，它才讀得到（和後端的 `.env` 同一個限制 〔讀：`backend/docker-compose.yml:11-12`〕）。
- volumes：log 與審計目錄、狀態目錄。狀態目錄放預設模型的狀態檔（§4.10）；N3 之後 Codex 的 `auth.json` 也在裡面，所以目錄權限要收緊（`chmod 700`）。
- 預設不開埠到主機。
- 建議加記憶體上限：每個 CLI 行程數百 MB，上限要配合 §4.9 的併發數。

compose 的形狀：

```yaml
name: llm-service
services:
  llm-service:
    image: ghcr.io/jacky917/fluencytides-llm-service:latest
    container_name: llm-service
    restart: unless-stopped
    env_file:
      - /DATA/AppData/LLMService/.env
    environment:
      - TZ=Asia/Tokyo
    volumes:
      - /DATA/AppData/LLMService/logs:/app/logs
      - /DATA/AppData/LLMService/state:/app/state
    networks:
      - fluencytides_net
networks:
  fluencytides_net:
    external: true
```

---

## 10. 風險與代價

| # | 風險 | 嚴重度 | 說明與對策 |
|---|---|---|---|
| R1 | **訂閱 CLI 的使用邊界** | 高 | 程式自己的說明把「常駐 daemon、對外網路 endpoint、供第三方使用」列為禁止形態（§2.7 第 6 點）。現在的容器版後端已經是常駐的；拆成獨立服務、開給其他應用，會更靠近那段話。官方文件說 `setup-token` 的用途是 CI 與腳本 〔讀：`claude_cli_in_container` §5.5；〔查〕〕，但「排程或常駐的自動化算不算在訂閱條款內」這次查不到明確的答案 〔查〕。**這要你自己看過目前的條款再決定。** N3 之後，同樣的問題也適用在用 ChatGPT 訂閱登入的 Codex CLI：官方有一份在 CI 用訂閱登入的指引 〔查〕，但那不等於條款允許把它放在常駐的共用服務後面，同樣要你自己確認。設計上的對策：CLI 端點預設只開給 FluencyTides 的 key（§6.3）；服務不對外；只接你自己的應用 |
| R2 | **服務掛了，所有要模型的功能一起停** | 高 | 現在模型的呼叫在後端行程裡，故障範圍就是後端本身；拆完多一個會壞的東西。對策：`restart: unless-stopped`；後端啟動不依賴服務；錯誤是 `LLM_UNREACHABLE`，TG 與網頁已經有對應的訊息；儀表板顯示服務的狀態；Whisper 不搬，所以 `stt_diff` 還能評分 |
| R3 | antigravity 在容器裡不能用 | 中 | 現在就不能（映像沒裝，憑證在 Windows keyring）。拆完之後要用它，得在桌機上跑一份服務，或確認 Linux 上的認證方式。不解決也不會比現在差；但你要的是三家的命令列都能用（§2.1.1），所以這一項要排時間實測，不能一直放著（§12 D11）。**2026-12-04 已解決**：agy 裝進映像、在容器裡登入並實測成功（§14.6） |
| R4 | 兩邊版本不一致 | 中 | 服務先部署、後端後部署時，中間有一段新舊混用。對策：契約只做相容的變更；後端啟動時讀 `contract_version`，太舊就記 ERROR；有破壞性變更時先讓服務同時支援新舊 |
| R5 | 多一跳 | 低 | 延遲：同一個 Docker 網路內是毫秒級，模型本身是秒到分鐘。音檔會多複製一次（幾百 KB）。真正的代價是連線：長連線中斷結果就丟（§4.8） |
| R6 | 兩份 `.env` | 中 | 機密分在兩個檔，改設定要想清楚是哪一邊。2026-08-28 的事故就是兩份 `.env` 不一致造成的 〔讀：`claude_cli_in_container` §1〕。對策：金鑰只在服務那一份；後端那一份只剩端點 ID 與模型名；`/v1/endpoints` 讓後端看得到服務實際的設定，標籤每次比對（§7.4） |
| R7 | 除錯要看兩份 log | 低 | 對策：`request_id` 與用途鍵（`metadata`）兩邊都記 |
| R8 | 設定錯誤晚一步才出現 | 低 | §7.6。寫入設定前仍然會檢查（`/v1/check`） |
| R9 | 搬的過程把某個特殊行為弄丟 | 中 | 這些行為多半有實測的來歷（§2.2）。對策：L1 是複製不是重寫，測試一起搬；送給 SDK 的參數用快照測試固定；開發期間 L2、L3 有開關可以在桌機上兩邊對照（正式機沒有這個開關，見 R16） |
| R10 | 審計檔混進其他應用的內容 | 低 | 每把 key 可以關掉審計（§6.3） |
| R11 | 同一份程式有兩份的期間（L1～L4） | 低 | 只修服務那一份；這段期間盡量短 |
| R12 | 自己維護一份契約的長期成本 | 中 | 每加一個模型商的功能都要想契約怎麼表達。只有 FluencyTides 一個使用者的話，這份成本換到的東西有限（§3.2） |
| R13 | Codex 的登入憑證會被 CLI 自己改寫 | 中 | 和 claude 的 token（一個不變的字串）不同：`auth.json` 要放在可寫的 volume，同一份登入不能同時給兩個行程或兩台機器用 〔查〕。對策：`codex` 端點的併發上限 1；桌機與容器各登入一次；憑證過期時服務回 `LLM_CONFIG`，訊息寫明要重新登入並放回檔案 |
| R14 | 預設模型是共用的狀態 | 低 | 只有一份共用的預設時，一個應用改了，其他應用跟著換模型。對策：每把 key 各自一份（§4.10）；預設壞掉時回 `LLM_CONFIG`，不悄悄換模型；回應一律帶實際用的模型。另外，請求不帶模型的應用，自己記錄「這是哪個模型生成的」時要用回應裡的值，不能用送出前查到的 |
| R15 | 範圍變大：多了三種新的接法 | 中 | 新寫的三種都沒有現成的實測經驗可以搬（§2.2 那些特殊行為都是踩過坑才有的），要預期上線後還會補。對策：N 階段和搬遷分開、每一種都能單獨從 `.env` 拿掉；每一種各做一次真的呼叫再算完成（要你同意）；Codex 的旗標與輸出格式先在桌機上手動試過再寫 |
| R16 | **`v2` 的後端沒有開關可以退** | 低 | 你決定把刪舊程式（L4）放進 `v2`，所以 `v2` 的後端只能走服務。對策：`v2` 用 `deploy_remote.sh` 手動布建，服務先上、驗過才換後端；腳本自動留回滾點，退回是一行指令；正式機後端的 `.env` 只加不刪，退回之後不用動設定；資料庫與卡片不受影響（§9.0）。要注意的是回滾指令沒有實際演練過的紀錄，以及試跑期間 `main` 的 CI 部署會把 `v2` 蓋掉 |

---

## 11. 沒有採用的做法

### 11.1 現成的閘道（LiteLLM Proxy 之類）

| 需要的東西 | 現成閘道的情況 |
|---|---|
| 用訂閱帳號跑 `claude -p`、`agy` | LiteLLM 可以用 Python 類別註冊自訂的 provider（`CustomLLM`）；官方另有一份讓 Claude Code 經過 proxy、沿用訂閱登入的教學，那是反過來的方向（CLI 是呼叫端，不是被包起來的模型）〔查〕。沒有查到官方把「子程序跑 CLI」當成 provider 的做法；有一個第三方套件走這個方向，沒有看它的原始碼 〔查〕。所以要嘛自己寫外掛，要嘛依賴第三方 |
| 中轉站的特殊行為、Gemini 安全設定、音檔偽裝成圖片 | 都要自己寫成外掛或前後處理 〔推〕 |
| 修復重試、內容問題與基礎設施故障分開、八種失敗類型、腳本依賴的措辭 | 閘道的錯誤是 OpenAI 的格式，沒有 `kind`／`retryable`；要在它前面再包一層 〔推〕 |
| 代價 | 多一個功能很多、握有全部金鑰的元件要部署與更新；我們只用到它一小部分 |

結論：要共用的邏輯它都沒有，還是要自己寫，只是變成寫在別人的框架裡。如果之後的需求變成「接很多家標準的 API、要用量統計與預算」，那時再把它放在這個服務的**後面**當其中一種端點，兩者不衝突。

這一段的事實只做過一次網路搜尋，沒有實際裝起來試。來源：[LiteLLM 自訂 provider](https://docs.litellm.ai/docs/providers/custom_llm_server)、[LiteLLM 的 Claude Code 訂閱教學](https://docs.litellm.ai/docs/tutorials/claude_code_max_subscription)、[claude-ccproxy](https://pypi.org/project/claude-ccproxy/)。

### 11.2 其他

| 做法 | 為什麼不採用 |
|---|---|
| **做成 Python 套件，各應用自己安裝** | 不用多一個容器、沒有多一跳，是最便宜的共用方式。但每個應用都要自己放金鑰、自己裝 CLI、自己登入訂閱帳號，而且只有 Python 的應用能用。不符合「獨立容器」的要求，但如果 §12 D1 的答案是「其實沒有第二個應用」，這是值得考慮的替代方案 |
| **讓服務講 OpenAI 的格式**（`/v1/chat/completions`） | 其他應用可以直接用 OpenAI 的 SDK。但 effort、CLI 的審計、修復重試、`kind`／`retryable` 都要塞進非標準的欄位，錯誤格式也會變成兩套。可以之後在這個服務上加一層相容的入口，給不想寫客戶端的工具用 |
| **路由也搬到服務** | §7.1 |
| **只做非同步的 job** | 所有呼叫端都要改成送出後輪詢；FluencyTides 的每個呼叫點都是 `await` 一個結果。§4.8 |
| **Whisper 一起搬** | §2.3 |
| **服務直接連 FluencyTides 的 MySQL 讀設定** | 服務會依賴某一個應用的資料庫，不再是共用的 |
| **維持現狀** | 完全可行。現在的結構在一個應用裡運作得很好；拆的理由只有「其他應用也要用」與「金鑰集中」 |

---

## 12. 要你決定的事

2026-12-02 開始實作。D16、D21、D22 是你明確決定的；其餘沒有另外指定的項目照「建議」欄做，實作中如果發現建議行不通，會在 §14 記下改成什麼、為什麼。

| # | 問題 | 建議 | 其他選項 |
|---|---|---|---|
| D1 | **要不要做** | 做，前提是確實會有第二個應用來用，而且 D10 你可以接受 | 做成 Python 套件（§11.2）；維持現狀 |
| D2 | 路由放哪裡 | **留在後端**（§7.1） | 搬到服務：換模型只要在一個地方做，但服務要有 DB、要懂每個應用的用途鍵 |
| D3 | 程式放哪裡 | **先放本 repo 的 `llm-service/`**，契約穩定後再搬出去（§8.3） | 一開始就開獨立的 repo：結構上獨立，但每個遷移階段都要兩個 repo 配合 |
| D4 | 共用的 `outbound/` 與例外 | **兩邊各留一份**，用共用的契約測試資料固定線上的格式（§8.2） | 抽成小套件；等第三個使用者出現再說 |
| D5 | 同步還是非同步 | **同步**；契約留非同步的位置，L5 再做（§4.8） | 一開始就做 job；或只做同步、契約也不留 |
| D6 | Whisper | **不搬**（§2.3） | 搬；或之後在服務加一個轉發的端點 |
| D7 | 存取控制 | **每個應用一把 key＋可用端點清單**（§6.3） | 不認證、只靠內網（VoicePeakService 的做法）；只有一把共用的 key |
| D8 | 模型別名 | **不做**（§6.4） | 做，但別名一定解析成明確的值並在回應裡回實際的值 |
| D9 | FluencyTides 的 `.env` 那一層預設放哪 | **先留在後端**：`LLM_PROVIDER`、`LLM_MODEL_NAME` 的意思變成預設的端點 ID 與模型（§6.1）。服務的預設模型（§4.10）先給其他應用用，FluencyTides 照舊每個請求都明確帶模型（§7.1） | 後端的第三層改讀服務的預設（先 `GET /v1/defaults`，再把值明確帶在請求裡）：少一個要對齊的地方，但 FluencyTides 的三個預設對不上服務的兩格，要先整理 |
| D10 | **訂閱 CLI 的端點開給誰**（`claude-code`、`antigravity`、N3 之後的 `codex`） | 預設**只開給 FluencyTides**；服務不對外。請你先看過 Anthropic 與 OpenAI 目前的訂閱條款（§10 R1） | CLI 端點不放進服務、留在後端（那就不是「完整拆出去」）；開給所有自己的應用 |
| D11 | antigravity 怎麼部署 | 服務的程式照搬、照樣支援它。**有服務的映像之後實測一次**容器裡能不能認證（只確認登入狀態、不生成；要你同意，也要你配合登入）。映像什麼時候有，看 D22。不行的話，要用它時在桌機上跑一份服務。**2026-12-04 實測可行**：裝進服務的映像，你在每台主機用 Google OAuth 登入一次，憑證存在 `state/` 底下（§14.6） | 先不管，維持「只在桌機能用」；或這次不搬 antigravity |
| D12 | 純文字生成何時做 | **L5**，而且 CLI 兩項要實測後才知道做不做得到（§4.3） | 提前；或等真的有應用要用再做 |
| D13 | 聽音檔的三種送法之間的差異 | **逐字保留**現在的擺法，只接受 §4.4 列的兩處不得不變的地方 | 趁機統一（例如 Gemini 也改用系統提示）：比較乾淨，但評分的結果可能跟著變，要另外比對 |
| D14 | 設定錯誤從「建客戶端時」變成「呼叫時」才出現（§7.6） | **接受**；寫入設定前仍然用 `/v1/check` 檢查 | 每次建客戶端都先打一次 `/v1/check`：行為和現在完全一樣，但每次生成多一個請求 |
| D15 | 名稱與埠 | 服務名 `llm-service`、埠 8100、主機目錄 `/DATA/AppData/LLMService`。映像實作時改成 `ghcr.io/jacky917/fluencytides-llm-service`（§14.1） | 你有偏好的名字就換 |
| D16 | 分支與順序 | **已決定**：以整合分支 `v2` 為基準，從 `v2` 開分支、做完合回 `v2`，不對 `main` 開 PR；`v2` 全部確認完才合回 `main`（§9.0） | — |
| D17 | 預設模型的範圍（§4.10） | **每把 key 各自一份，沒設才用整個服務共用的**；改共用的那一層要管理權限 | 只有一份共用的：最簡單，但一個應用改了，其他應用跟著換模型 |
| D18 | OpenAI 官方 API 的類型名（§2.1.1） | **新增 `openai-native`**，`openai` 保留原意（OpenAI 相容），現有 `.env` 的行不用改 | 把 `openai` 改名成 `openai-compatible`、官方的用 `openai`：名字最準，但現有的每一行都要改；或不另開類型，官方的繼續當成相容端點用（那就沒有 effort，也不是你說的七種） |
| D19 | 三種新接法什麼時候做（§9.1） | **L1 之後、和 L2～L4 平行**，順序 N1（Anthropic API）→ N2（OpenAI 官方 API）→ N3（Codex 命令列） | 全部搬完（L4）之後才做：最穩，但其他應用要等；先在後端寫好再一起搬：同一份程式要搬兩次，不建議 |
| D20 | Google 的命令列用哪一個（§2.1.1） | **現有的 antigravity** | 另外接 Gemini CLI：它在容器裡不靠瀏覽器的認證是 API 金鑰，等於 `gemini-native`；官方頁面也公告部分使用者會被換到 Antigravity CLI 〔查〕 |
| D21 | 刪掉後端舊的那套 LLM 程式（L4）放不放進這個大版本（§9.0） | **已決定（2026-12-02）：放進 `v2`**。合回 `main` 的就是完整拆出去的版本，後端沒有本機的客戶端、沒有開關。合併之前出問題用 `deploy_remote.sh` 的回滾點退回，合併之後才需要還原 `main`；資料庫與卡片不受影響 | 沒有採用：L4 留到正式機跑過之後才做。上線時有開關可以立刻退回，代價是兩套程式並存一陣子、之後要再刪一次 |
| D22 | `v2` 怎麼上正式機（§9.0） | **已決定（2026-12-02）：用 `deploy_remote.sh` 手動 SSH 布建，不走 CI**。服務先上、驗過才換後端與前端；退回用腳本的回滾點。確認完才合回 `main`，那時才在 Portainer 建服務的 stack | 沒有採用：改 CI 讓 `v2` 也能建映像、Portainer 的 stack 先指 `v2`；或合回 `main` 之後才第一次上正式機 |

---

## 13. 附錄

### 13.1 檔案去處對照

| 現在的檔案（`backend/app/`） | 行數 | 去處 |
|---|---|---|
| `infrastructure/llm/client.py` | 453 | 服務 |
| `infrastructure/llm/gemini_native_client.py` | 464 | 服務 |
| `infrastructure/llm/cli_base.py` | 721 | 服務 |
| `infrastructure/llm/claude_code_client.py` | 414 | 服務 |
| `infrastructure/llm/antigravity_client.py` | 609 | 服務 |
| `infrastructure/llm/anthropic_client.py` | 307 | 服務：L1 先原樣搬（佔位），N1 換成實作；後端刪掉 |
| `infrastructure/llm/openai_errors.py` | 118 | 服務；後端留一份給 Whisper |
| `infrastructure/llm/genai_errors.py` | 155 | 服務 |
| `infrastructure/llm/schema_utils.py` | 101 | 服務 |
| `infrastructure/llm/failures.py` | 76 | 兩邊 |
| `infrastructure/llm/labels.py` | 94 | 兩邊 |
| `infrastructure/llm/endpoints.py` | 1012 | 服務（拿掉舊式合成）；後端換成端點目錄 |
| `infrastructure/llm/factory.py` | 305 | 服務（註冊表）；後端留薄的一層 |
| `infrastructure/llm/base.py` | 333 | 兩邊（後端的變薄） |
| `infrastructure/llm/capabilities.py` | 402 | 後端 |
| `infrastructure/llm/routing.py` | 1196 | 後端 |
| `infrastructure/audio_evaluator/gemini_client.py`、`openai_client.py`、`proxy_client.py`、`requests.py` | 796 | 送音檔的部分到服務；樣板渲染與結果型別併成後端的一個類別 |
| `infrastructure/audio_evaluator/base.py`、`factory.py`、`stt_diff_evaluator.py`、`stt_llm_evaluator.py` | 1020 | 後端 |
| `infrastructure/stt/whisper_client.py` | 219 | 後端 |
| `infrastructure/outbound/*` | 642 | 兩邊 |
| `core/exceptions/outbound.py`、`infrastructure.py` 裡的 `LLM*` | — | 兩邊 |
| `infrastructure/call_record.py` | — | 後端；服務另寫自己的狀態 |
| `infrastructure/ffmpeg/client.py` | — | 後端留著；服務要一份轉 MP3 的 |

服務裡新增、後端沒有對應檔案的（檔名是建議）：

| 新檔案 | 階段 | 內容 |
|---|---|---|
| `defaults.py` | L0 | 預設模型的解析順序與狀態檔（§4.10） |
| `anthropic_errors.py` | N1 | `classify_anthropic` |
| `openai_native_client.py` | N2 | OpenAI 官方 API 的客戶端 |
| `codex_client.py` | N3 | Codex 命令列的客戶端 |

### 13.2 順便看到、但不在這次範圍的事

列出來供你決定要不要另外處理，這次都沒有動：

- `GET /api/v1/config` 沒有 API key 的檢查，回應裡含每個端點的 `base_url` 〔代，我沒有覆核〕。
- `backend/scripts/local_anki/import_cards_with_llm.py` 呼叫的 `CardService.generate_card` 找不到，看起來已經失效 〔代，推測〕。
- `backend/analyze_pairs.py` 把 Pydantic 類別（不是 dict）傳給 `response_schema`，和其他呼叫不一致 〔代〕。

---

## 14. 實作紀錄

分支 `feat/llm-service`（從 `v2` 的 `52cce21` 開出）。每個階段只 commit，不 push、不開 PR；全部做完再總結審查。

| 階段 | 狀態 | commit | 備註 |
|---|---|---|---|
| L0 契約與骨架 | ✅ 完成（2026-12-02） | `47d9a36` | 167 個測試；後端沒有動 |
| L1 服務的文字生成 | ✅ 完成（2026-12-03） | `c952d52` | 745 個測試；後端沒有動。映像還沒有實際建過（見 §14.2） |
| L2 後端加上走 HTTP 的客戶端 | ✅ 完成（2026-12-03） | `4ef5d43` | 後端 3680 個測試、服務 792 個。新模組還沒有接上任何呼叫點，後端的行為不變 |
| L3 聽音檔的評分 | ✅ 完成（2026-12-03） | `dcae277` | 服務多了 `POST /v1/audio/structured`；後端多了 `RemoteListenEvaluator`，還沒有接上 |
| L4 刪掉後端舊的那套 | ✅ 完成（2026-12-03） | `be6f7d3` | 後端 3361 個測試、服務 905 個。後端不再 import 任何模型商的 SDK、不再執行命令列工具；映像不再裝 Claude Code CLI。**從這個 commit 起，後端沒有 LLM 服務就不能生成** |
| N1 `anthropic` | ✅ 完成（2026-12-03）；桌機真的呼叫過（見 §14.4） | `9363edf` | 服務 975 個測試（用真的 SDK 組請求、解析回應，只把傳輸層換成假的）。沒有把設定指過去之前，什麼都不變 |
| N2 `openai-native` | ✅ 程式完成（2026-12-03），**還沒有真的呼叫過** | `b1cb341` | 服務 1017 個測試。strict schema 的規則依 OpenAI 官方文件（2026-12-03 查閱） |
| N3 `codex` | **沒有做，等你決定**（見 §14.3） | | 開發機沒有 Codex CLI，官方文件也沒有寫清楚模型與 effort 的旗標、失敗時的輸出；不實際執行就寫，等於用猜的 |
| L5 給其他應用的部分 | ✅ 完成（2026-12-03）；命令列類的純文字還沒開放 | `eb93273` | 服務 1052 個測試、範例 18 個。FluencyTides 後端沒有動 |
| 總結審查的修正 | ✅ 完成（2026-12-03） | `a95b1f1` | 審查（五個面向）的 Critical 2 項、Important 16 項（編號 3–18）全部修掉；行為的變化見 §14.1 的「審查」列。後端 3418 個測試、服務 1088 個、範例 25 個 |
| 跟上 `main` | ✅ 完成（2026-12-05） | `9f46d3a`、`b425790`（`v2`）；`99cb34a`（本分支） | `main` 領先的 PR #80–#86（含 AI 語音）先合進 `v2`，TTS 照它的 D7 換成共用層，再把 `v2` 合進本分支。後端 3769 個測試、服務 1095 個。見 §14.8 |

### 14.1 和計畫不同的地方

| 階段 | 和計畫不同的地方 | 為什麼 |
|---|---|---|
| L0 | 端點定義（`endpoints.py`）、標籤規則（`labels.py`）與錯誤類別在 L0 就搬進服務，不是等 L1 | `GET /v1/endpoints` 與「設定預設模型前的檢查」需要它們。客戶端本體仍然是 L1 |
| L0 | 多一個 `app/traits.py`：各端點類型的靜態事實（收不收 effort、標籤要去掉的前綴、最多試幾次） | 列出端點時不該為了回答就載入各家 SDK。L1 會加測試，確認它和客戶端類別的宣告一致 |
| L0 | `GET /v1/endpoints` 的每個端點多一個 `supports_effort` 欄位 | 呼叫端要先知道能不能帶 effort，不必從白名單反推 |
| L0 | 請求沒給 effort 時的規則寫明了：白名單寫了 effort 的模型用端點的預設 effort；沒寫 effort 的模型就不傳 | 計畫書 §4.2 只寫「用服務端這個端點的預設」，沒有說模型本身不使用 effort 時怎麼辦 |
| L0 | API key 沒寫 `ENDPOINTS` 時，這把 key 什麼端點都不能用（要開放全部得明確寫 `*`） | 這個服務握有訂閱 token，預設不該是全部開放 |
| L0 | 路徑不存在、方法不對、服務內部錯誤（404／405／500）也用契約的錯誤格式回應 | 呼叫端一律看 body，不該有例外 |
| L0 | `requirements.lock` 是從後端的鎖定檔取出服務需要的套件與版本，不是用 `uv` 重新解析 | 開發機沒有裝 `uv`。版本和後端完全相同；之後要升級時照 `requirements.txt` 開頭的指令重產 |
| L1 | 客戶端一律由「端點＋模型」建立：`model` 與 `endpoint` 變成必填，拿掉讀 `LLM_PROVIDER`／`LLM_API_KEY`／`LLM_BASE_URL`／`LLM_MODEL_NAME` 的那條路 | 服務沒有後端那套舊式單組設定（§6.1）。生成、重試、分類的程式沒有動；搬過來的測試改成用端點建客戶端 |
| L1 | 三則訊息的措辭變了：不支援 effort 時是「effort 僅 claude-code, antigravity 類端點支援（… 不支援）」；claude 不認得模型時把「請確認 LLM_MODEL_NAME 為…」改成「請確認模型名為…」 | 原本的句子提到後端的設定名，服務裡沒有那些設定。生成腳本比對的三個字串（`Quota`、跳句的識別字串、`PROHIBITED_CONTENT`）都沒有動 |
| L1 | `anthropic` 的佔位客戶端沒有搬 | 服務裡還不能定義 `anthropic` 類的端點，佔位搬過來也走不到。N1 直接寫實作 |
| L1 | 映像叫 `ghcr.io/jacky917/fluencytides-llm-service`，容器與 stack 叫 `fluencytides-llm-service`（計畫書 D15 原本寫 `ghcr.io/jacky917/llm-service`）。後端連的位址仍是 `http://llm-service:8100`（網路別名） | `deploy_remote.sh` 的映像名與容器名都是 `fluencytides-<目標>`，照這個規則就不用替服務另外寫一套；搬到獨立 repo 時再改名 |
| L1 | 生成的回應與錯誤回應都帶 `X-Request-ID` 標頭 | 錯誤的 body 格式是固定的，放不進請求 ID；出問題時要能用它對兩邊的 log |
| L1 | 併發上限的設定是兩個鍵（`LLMSVC_CLI_CONCURRENCY`、`LLMSVC_HTTP_CONCURRENCY`），不是每個端點各一個 | 端點 ID 可以有 `-`（`claude-code`），不適合當環境變數名的一部分；兩個鍵已經夠用 |
| L1 | `POST /v1/check` 的 `probe=auth` 失敗時回 200，結果寫在 `detail.auth_check` | 靜態檢查通過了才會走到這一步；呼叫端要的是「探測的結果」，不是把探測失敗當成這個請求失敗 |
| L1 | 主機上 `.env` 的權限不能是只有 root 能讀的 600（§6.1 的指令已更正） | `deploy_remote.sh` 是以登入的使用者執行 `docker compose`，由它讀 `env_file`；後端的 `.env` 現在就是這樣讀的 |
| L1 | CI 部署服務時不輪詢版本 | 服務不對外，CI 打不到它的 `/health`。L2 會讓後端的 `/api/health` 回報服務的版本 |
| L2、L3 | **不做 `LLM_BACKEND_MODE`／`AUDIO_LLM_MODE` 這兩個開關。** L2 只把後端呼叫服務要用的模組寫好、測好（`service_api.py`、`catalog.py`、`remote_client.py`），不接上任何呼叫點；L3 同理；L4 一次接上並刪掉舊的 | 你決定刪掉舊程式也放進 `v2`（D21），開關最後一定會被刪掉。照原計畫做的話，路由、白名單、試建、診斷都要先寫成「兩種模式都能跑」，再在兩個階段之後刪掉一半。代價是沒辦法在桌機上用開關對照新舊兩條路；改成 L4 做完之後，在桌機把服務和後端一起跑起來驗證 |
| L2 | 契約的錯誤案例放在服務的 `docs/design/error_cases.json`，不是 repo 根目錄的 `shared/` | 這份檔案是契約的一部分，要跟著服務走（之後搬到獨立的 repo 也一樣）。服務的測試確認「這個錯誤會產生這個回應」，後端的測試讀同一份檔案確認反方向 |
| L2 | 後端每個請求用一個新的 httpx 客戶端，不共用連線 | 同一個 Docker 網路內建立連線只要幾毫秒，而共用的客戶端會綁在建立它的事件迴圈上（腳本與測試會開好幾個迴圈） |
| L2 | 生成的讀取逾時＝端點的 `max_duration_seconds`＋120 秒；不知道端點的上限時用 2900 秒 | 計畫書只寫「再加一點餘裕」。排隊的時間不算在 `max_duration_seconds` 裡，120 秒是給排隊用的 |
| L3 | 三種送法在錯誤訊息裡的名字少了「Evaluator」：`Gemini Native Audio`、`OpenAI Audio`、`Proxy Audio`；「評分結果格式錯誤」改成「回答格式錯誤」 | 服務的這個端點是通用的「提示詞＋音檔 → JSON」，不認識評分。分數欄位不對時，由後端回報「LLM 服務 回的評分結果格式錯誤」 |
| L3 | `audio_transport=image_url` 那段接在系統提示後面的 JSON 說明，改成由 schema 產生（§4.4 預告過的第 2 點）。對錄音評分的 schema，文字從「必須包含以下三個欄位…`"score": <整數型別 0-100>`…」變成「必須包含以下欄位…`"score": <integer，總分 0-100>`…」 | 通用的端點不能寫死三個欄位。評分的結果可能因此有細微差異，只影響用中轉站聽音檔的設定 |
| L3 | Gemini 的 schema 改用 `response_json_schema`（§4.4 預告過的第 1 點）；另外，原本只認 `.ogg` 與 `.wav` 的兩種 OpenAI 送法，現在 MP3 會照 MP3 送（以前會被當成 WAV） | 經過 HTTP 之後只剩 JSON Schema。MP3 那一點是順手修正：Telegram 的語音都是 OGG，不影響現有的使用方式 |
| L3 | `image_url` 的送法在建立時就檢查有沒有 FFmpeg | 這樣端點清單的 `ready`／`problem` 與 `POST /v1/check` 就看得到，不必等到有人錄音才發現 |
| L3 | FFmpeg 轉檔加了 60 秒的上限 | 原本沒有上限。卡住的 FFmpeg 不該永遠佔著一個請求的位子 |
| L3 | 服務只檢查回答有沒有 schema 最上層 `required` 的欄位，不做完整的 schema 複核 | 和原本一樣：三個評分器本來就是把欄位交給 Pydantic 驗證。完整的驗證留在後端（`AudioEvaluationResult`） |
| L4 | 端點清單（白名單）抓不到的時候，後端**不比對白名單**就採用資料庫裡的路由設定，並在每一列標上「連不上 LLM 服務」 | 計畫書沒有寫這個情況。後端比服務早起來、或服務重啟的那幾秒，如果照舊「不在白名單就跳過」，所有用途都會掉回 `.env` 那一層、用錯模型。服務在每個請求都會再檢查白名單，所以放行不會讓不合格的設定真的被用到 |
| L4 | 寫入路由設定時，連不上 LLM 服務就**不寫入**，回 503（`ROUTE_STORE_UNAVAILABLE`，訊息寫明「沒有寫入」） | 新的值沒辦法檢查。沿用既有的錯誤代碼，TG 選單與網頁原本就會把這個代碼的訊息原樣顯示 |
| L4 | 「試建客戶端」改成問服務（`POST /v1/check`），不再在後端建一個客戶端 | 客戶端在服務裡。檢查的內容相同（白名單、金鑰、找不找得到命令列工具），訊息是服務回的 |
| L4 | 設定有誤（金鑰沒設、找不到執行檔）不再是「建客戶端」時報，而是第一次生成時由服務回報；路由的脈絡（哪個用途、哪一層）改成在那時候附到例外上 | 建客戶端不會送任何東西給服務。錯誤代碼與訊息不變 |
| L4 | `GET /api/v1/config` 的 `claude_code` 區塊改成轉述服務的試建檢查；欄位名稱不變，`client_initialized` 的意思變成「服務的檢查有沒有通過」。另外多了 `llm_service` 區塊（服務的版本與各端點的狀態），`llm_endpoints` 的每個端點少了 `base_url`、多了 `ready` 與 `problem` | 命令列工具在服務的容器裡，後端沒辦法自己執行 `claude --version`。`query_backend_model.py` 已經跟著改 |
| L4 | `/api/health` 多一個 `llm_service` 欄位（服務的 git commit；問不到時是 `unreachable`，沒設定網址時是 `not_configured`）。最多等 2 秒、結果留 10 秒；`status` 仍然只代表後端自己 | 健康檢查會被頻繁輪詢，服務停擺不該讓後端看起來不健康 |
| L4 | 錄音評分器的快取多看用途鍵：設定相同的兩種卡片各有自己的評分器 | 每個請求要帶自己的用途鍵（給服務的 log 與審計紀錄用），共用就會帶錯 |
| L4 | `AUDIO_EVALUATOR_PROVIDER` 的 `gemini_native`／`openai`／`proxy` 三個值現在效果相同（都是「直接聽音檔」） | 用哪一家、怎麼送音檔，改由服務裡 `audio` 端點的 `TYPE` 與 `AUDIO_TRANSPORT` 決定 |
| L4 | 後端的 `requirements.lock` 是從原本的鎖定檔移除 `google-genai`、`anthropic`、`jsonschema` 與只有它們用到的套件（共 14 個），不是用 `uv` 重新解析 | 開發機沒有裝 `uv`。留下來的套件版本完全沒變 |
| L4 | 本機的腳本（`build_llm_index*.py`、`import_cards_with_llm.py`、`test_llm.py`）改用 `scripts/common/llm_client.py` 建客戶端：先抓一次端點清單再建 | 腳本會在第一個回答回來之前就記下模型標籤，而標籤的規則在端點清單裡 |
| L4 | `scripts/local_anki/test_llm.py` 改成經由服務問模型的身分（結構化的回答），不再直接用 `LLM_API_KEY` 打 OpenAI 相容端點 | 後端的 `.env` 已經沒有金鑰 |
| N1 | `anthropic` 類的端點多兩個自己的設定：`LLM_ENDPOINTS__<ID>__EFFORT`（請求沒給 effort 時用的值）與 `LLM_ENDPOINTS__<ID>__MAX_TOKENS`（預設 16000） | 這類端點可以有好幾個，預設 effort 不能像命令列類那樣放在一個全域設定；`max_tokens` 是 Messages API 的必填參數（計畫書 §2.1.1 說「要一個設定值」） |
| N1 | 端點 ID 可以叫 `anthropic`（原本是保留字） | 最自然的寫法就是 `LLM_ENDPOINTS__ANTHROPIC__TYPE=anthropic`；標籤是 `(anthropic)claude-opus-5-5@high`，不像 `claude-code` 那樣去掉 `claude-` 前綴 |
| N1 | 請求一律用串流送出，再從串流讀出完整的訊息 | `max_tokens` 大的時候 SDK 不接受非串流的請求；統一用串流就不用分兩條路 |
| N1 | 被安全分類器拒絕（`stop_reason=refusal`）與輸出被截斷（`stop_reason=max_tokens`）**不重試**，直接回錯誤 | 另外兩種 API 客戶端會把拒答重試到 3 次；Anthropic 的拒答是分類器的判定，同一個請求再送一次結果相同，重試只是多花錢。截斷同理：用同樣的上限再問還是截斷，錯誤訊息指出要調高哪個設定 |
| N1 | **沒有啟用**伺服器端的拒答後備（API 可以把被拒絕的請求自動改交給另一個模型） | 這個服務的每個結果都標明是哪個模型產生的，後端會把標籤寫到卡片上；後備會讓回答的模型和請求指定的不一樣。之後要用的話，可以做成端點的選項，並把實際回答的模型寫進標籤 |
| N1 | schema 送出前經過 SDK 的 `transform_schema`：API 不收的限制（`minimum`、`maxLength`…）會被移到欄位的說明文字 | 計畫書只寫「展平 `$ref`、補 `additionalProperties: false`」。這些限制不移走的話 API 會直接回 400；移走之後要靠後端自己的 Pydantic 驗證把關（契約文件已寫明） |
| N2 | strict 模式要求「每個欄位都必填」，所以選填的欄位會被改成「必填但可為 null」。服務在回答回來之後，把因此多出來的 `null` 拿掉（`app/providers/openai_strict.py`） | 計畫書只寫「strict 模式對 schema 有要求」，沒有處理這個副作用。不處理的話，後端的 Pydantic 模型只要有「選填但不可為 null」的欄位（`note: str = ""`），驗證就會失敗 |
| N2 | 轉不成 strict 的 schema 改以非 strict 的 `json_schema` 送出，並記一則警告；不是直接拒絕 | 後端的 schema 是各種卡片類型自己定義的，不該因為其中一個用了 strict 不支援的寫法（例如接受任意鍵的物件）就完全不能用這個端點 |
| N2 | 不送 `temperature` | 計畫書沒有提。推理模型不接受預設值以外的 `temperature`，而這個類型的重點就是能帶 `reasoning_effort` |
| N2 | effort 的值域是 `none`／`minimal`／`low`／`medium`／`high`／`xhigh`／`max`；預設值和 `anthropic` 類一樣寫在端點自己的 `EFFORT` | 值域依官方文件。哪個模型收哪幾個值由 API 把關，服務不維護對照表 |
| N2 | 拒答（`message.refusal` 或 `finish_reason=content_filter`）與被輸出上限截斷（`finish_reason=length`）不重試 | 理由同 N1 |
| L5 | `POST /v1/text` 只開放四種 API 類的端點（`openai`、`openai-native`、`gemini-native`、`anthropic`）；`claude-code` 與 `antigravity` 回 `LLM_CONFIG`。`GET /v1/endpoints` 多一個 `supports_text` 讓呼叫端知道 | 計畫書 §4.3 說命令列的兩種要呼叫真的 CLI 才知道做不做得到。先開放確定的，CLI 的等實測之後再開 |
| L5 | 純文字的回答被輸出上限截斷時回錯誤，不把半截的文字當成成功 | 計畫書沒有寫。結構化輸出被截斷時 JSON 解析會失敗，自然是錯誤；純文字沒有這層保護，所以明確擋下 |
| L5 | 非同步模式只有 `POST /v1/structured` 與 `POST /v1/text`；帶音檔的生成沒有 | 帶音檔的生成最久兩分鐘，而且請求是 multipart，沒有必要 |
| L5 | 同步的請求不會被記下來，沒辦法事後用 `request_id` 查 | 計畫書 §4.8 提到「同一套機制也能讓同步的呼叫在斷線後把結果查回來」。那要讓每個同步請求都在背景執行、斷線也不取消，會改變現有同步請求的行為；先不做 |
| L5 | 端點、模型、權限的問題在送出非同步請求的當下就回錯誤，不會先回 202 | 這類問題不用等生成就知道，讓呼叫端立刻看到比較好 |
| L5 | 非同步的結果保留一小時、最多同時 200 個，兩個都是設定（`LLMSVC_ASYNC_RESULT_TTL_SECONDS`、`LLMSVC_ASYNC_MAX_JOBS`） | 計畫書只寫「保留一段時間」 |
| L5 | 範例專案的測試加進 CI 的 `llm-service-lint-test` | 範例是給別人複製的，壞掉要看得到 |
| 審查 | 預設模型的狀態檔讀不出來時，**不退回 `.env` 的初始值**：靠預設的請求回 `LLM_CONFIG`（訊息寫明狀態檔的路徑與原因），`GET /v1/defaults` 多一個最外層的 `problem`。之後第一次寫入前，先把讀不出來的檔案複製成 `defaults.json.unreadable-<時間>`；複製不了就不寫 | 原本是當成空的、改用 `.env` 的初始值，第一次有人設定預設就把唯一的一份覆蓋掉。狀態檔裡可能有管理員設的預設，悄悄換成 `.env` 的模型等於換了生成卡片的模型 |
| 審查 | 後端讀端點清單：回答不是 `{endpoints: [...]}` 時當成「抓不到」（照舊用上一次的清單），讀不懂的單一端點略過並寫進 `skipped`；同時有好幾個請求要更新清單時只抓一次（強制更新也一樣） | 原本格式不對會在後端啟動時拋出未處理的例外；並發的強制更新會各自打一次服務 |
| 審查 | `effort` 去前後空白、轉小寫，空字串與超過 32 個字元回 `422`；`request_id` 只能用英數字與 `. _ : -`、最多 128 個字元 | `request_id` 會原樣寫進 log 與審計紀錄，不能收換行；空字串的 effort 以前會被當成「沒給」，和呼叫端的意思不一樣 |
| 審查 | FFmpeg 轉檔超時回 `LLM_TIMEOUT`（可重試），不是 `LLM_CONFIG` | Python 3.13 的 `TimeoutError` 也是 `OSError`，原本被當成「找不到 FFmpeg」 |
| 審查 | `anthropic`、`openai-native` 沒設 `EFFORT` 時端點仍然 `ready`；白名單寫了 effort 的模型，請求要自己帶 effort（沒帶回 `LLM_CONFIG`） | 原本整個端點被標成不能用，連明確帶了 effort 的請求都不能送 |
| 審查 | strict 模式加上的 `null`，在選填的巢狀模型（`anyOf`）裡也會拿掉 | 原本只處理最上層與直接的巢狀物件，`Optional[子模型]` 裡多出來的 `null` 會讓後端的驗證失敗 |
| 審查 | 生成失敗、非同步請求失敗、API 錯誤的 log 都帶 `request_id`、應用名、路徑與錯誤訊息 | 原本非同步請求的失敗原因只留在結果裡，結果過期（一小時）之後就查不到 |
| 審查 | 後端的 `/api/health` 多一個 `llm_service_error`（問不到服務的原因），`llm_service` 多一種值 `misconfigured`（後端對服務的設定有誤，例如網址少了 `http://`）；同一個原因只記一次 WARNING | 原本所有設定錯誤都回 `not_configured`，看起來像「沒設定」；逾時完全不記 log |
| 審查 | 範例客戶端：送出之後才逾時或斷線時 `retryable` 是 `null`（不知道服務做到哪裡，不能叫呼叫端立刻重送）；只給端點或只給模型時拋 `ValueError`；多了 `set_audio_default` | 原本 `retryable=true` 會讓照著它重送的呼叫端多花一次額度；只給一半的選擇會被悄悄換成預設模型 |
| 審查 | 新增 `docs/design/selection_cases.json`（端點＋請求 → 生效的 effort 與標籤，或 `LLM_CONFIG`）：服務的測試對自己的規則跑，後端的測試對假服務與後端預測的標籤跑。後端另外加了一個測試，用 `openapi.json` 檢查假服務的每種回答（必填欄位、沒有契約以外的欄位）與後端會讀的欄位 | 後端的假服務原本和真的服務已經不一致（不收 effort 的端點帶 effort、`anthropic`／`openai-native` 被當成不收 effort）。對齊之後，有三個後端測試原本對 `opus` 送 `omit_effort`（真的服務會拒絕），改成用白名單沒寫 effort 的 `haiku` |

### 14.2 還沒有驗證的事

| 事項 | 為什麼還沒驗證 | 什麼時候會知道 |
|---|---|---|
| ~~服務的映像建不建得起來~~ | 2026-12-03 已在正式機上建起來，跑成測試容器 `fluencytides-v2-llm-service`（§14.5） | |
| ~~映像裡的 Claude Code CLI 能不能用 token 認證~~ | 2026-12-03 在測試容器裡真的生成過 70 次（§14.5） | |
| ~~antigravity 在容器裡能不能認證（D11）~~ | 2026-12-04 把 agy 裝進映像、你在測試容器裡登入，20 種組合都生成成功（§14.6） | |
| `deploy_remote.sh` 新加的 `llm-service` 目標 | 只做過語法檢查（`bash -n`）與 `--help`。§14.5 的測試容器是另外用 compose 建的，沒有經過這支腳本 | 第一次用它部署正式的服務容器時（§9.0 第 3 步） |
| CI 的 `llm-service-docker` 與部署步驟 | 這兩項只在 `main` 跑 | `v2` 合回 `main` 的那一次 |
| Portainer 接手腳本建的服務容器（stack 名稱和 compose 的 `name:` 相同） | 沒有試過 | `v2` 合回 `main` 之後建 stack 時 |
| ~~後端與服務在容器裡接起來跑~~ | 2026-12-04 在正式機的測試容器接起來（§14.5），2026-12-05 經後端把不寫資料的功能走了一輪，9 項全過（§14.7） | |
| `anthropic` 類端點的拒答與高 effort（N1） | 2026-12-03 在桌機與正式機的測試容器真的呼叫過（§14.4、§14.5），14 個模型的每種 effort 都試過；拒答、被截斷、高 effort 跑很久的情況沒有遇到 | 實際使用時。特別要看：拒答時 `stop_details` 有沒有帶到、單次 120 秒的上限在高 effort 下夠不夠 |
| `openai-native` 類端點真的呼叫一次（N2） | 需要 OpenAI 的 API 金鑰，而且會花錢 | 你定義一個 `openai-native` 端點之後實際生成一張卡。特別要看：後端各種卡片的 schema 是不是都轉得成 strict（轉不成的會在服務的 log 留警告）、推理模型在單次 120 秒內回不回得來 |
| 後端的映像（拿掉 Claude Code CLI 之後）建不建得起來 | 開發機沒有裝 Docker | `./deploy_remote.sh backend` 時；Dockerfile 這次只有刪除，沒有新增步驟 |

### 14.4 桌機的實際生成測試（2026-12-03）

在桌機用 uvicorn 起服務與這個分支的後端（沒有用容器）。後端的 Telegram 關掉，MySQL、MinIO、AnkiConnect 指到不存在的位址，所以沒有碰到正式的 bot、資料庫與卡片。每次生成都是很短的提示詞。

| 種類 | 端點（模型） | 測了什麼 | 結果 |
|---|---|---|---|
| Google・OpenAI 相容 API | `google`（`gemini-3.5-flash`） | 結構化、純文字、非同步模式 | 都成功，3–4 秒 |
| Google・原生 SDK | `audio`（`gemini-3.1-flash-lite`） | 結構化、純文字、帶音檔（`example2.wav`） | 都成功；音檔聽寫出「おはよう」 |
| Google・Antigravity 命令列 | `antigravity`（`gemini-4-neon@low`） | 結構化 | 成功，8.5 秒 |
| Anthropic・Claude Code 命令列 | `claude-code`（`haiku`、`sonnet@low`） | 結構化 | 都成功，約 5 秒；純文字照設計回 `LLM_CONFIG` |
| Anthropic・Messages API | `anthropic`（`claude-haiku-5-5`、`claude-sonnet-5-5@low`） | 結構化、純文字 | 都成功，1.4–5 秒 |
| 經後端 | `scripts/local_anki/test_llm.py`（google、anthropic 各一次）、`RemoteListenEvaluator`（audio） | 後端 → 服務 → 模型 | 都成功；評分結果的 `evaluator_label` 照舊是裸模型名 |

每次都一次就成功（`attempt_count` 1），回報的模型標籤和預期相同。`openai-native` 類沒有測（沒有 OpenAI 的金鑰）。

測出來、已經處理的事：

| 事項 | 怎麼處理 |
|---|---|
| Google 已經不讓新使用者用 `gemini-2.5-flash`（回 404，服務正確地回成 `LLM_CONFIG`）。後端 `.env` 的 `STT_LLM_MODEL_NAME` 是它，錄音評分走 `stt_llm` 策略時會失敗；服務 `.env` 的 `audio` 白名單也還列著它 | 後端 `STT_LLM_MODEL_NAME` 的預設與 `.env.example` 改成 `gemini-3.1-flash-lite`，`AUDIO_MODEL_NAME` 的程式預設改成和 `.env.example` 一樣的 `gemini-3.5-flash`；服務 `.env.example` 的 `audio` 白名單拿掉它。桌機的兩份 `.env` 已改（先備份），正式機的 `.env` 要照下面的指令自己改 |
| 服務呼叫各家官方 API 的客戶端沒有寫死位址。沒給位址時，`anthropic` SDK 讀 `ANTHROPIC_BASE_URL`、`openai` SDK 讀 `OPENAI_BASE_URL`、`google-genai` 讀 `GOOGLE_GEMINI_BASE_URL`（`GOOGLE_GENAI_USE_VERTEXAI` 為真時還會改走 Vertex AI），主機的這些環境變數就能把請求連同金鑰帶到別的地方 | 新增 `app/providers/official_api.py`，`anthropic`、`openai-native`、`gemini-native` 三類客戶端與 Gemini 的音檔送法一律明確傳入官方位址（Gemini 另外固定不走 Vertex AI）。`tests/test_official_api.py` 把這些環境變數都指到別處，確認位址不變。`openai` 類端點本來就用 `.env` 裡明確的 `BASE_URL`，不受影響 |

正式機要改的 `.env`（後端那份）：把 `STT_LLM_MODEL_NAME` 改成 `gemini-3.1-flash-lite`。先備份：

```bash
sudo cp -p /DATA/AppData/FluencyTides/backend/.env /DATA/AppData/FluencyTides/backend/.env.bak_$(date +%Y%m%d_%H%M%S)
```

改值（只動這一行）：

```bash
sudo sed -i 's/^STT_LLM_MODEL_NAME=gemini-2\.5-flash$/STT_LLM_MODEL_NAME=gemini-3.1-flash-lite/' /DATA/AppData/FluencyTides/backend/.env
```

確認：

```bash
sudo grep -n '^STT_LLM_MODEL_NAME=' /DATA/AppData/FluencyTides/backend/.env
```

改完要重建後端容器才會讀到新值（`./deploy_remote.sh backend`，或在 Portainer 重新部署 stack）。服務上了正式機之後，它的 `.env` 照 §6.1 的形狀寫，`audio` 白名單不要再列 `gemini-2.5-flash`。

測出來、還沒處理的事：

| 事項 | 影響 |
|---|---|
| `/v1/status` 的 `claude-code` 細節裡的 `effort` 是試建客戶端用的值（白名單第一個模型的第一個 effort），不是預設 effort | 只是顯示容易誤會，生成照預設 effort 走 |
| 預設 effort 沒有設定時，錯誤訊息寫「預設值（`LLM_ENDPOINTS__ANTHROPIC__EFFORT`）不在白名單內」 | 措辭容易誤會成「設了一個錯的值」 |

### 14.5 正式機上的測試容器與全模型實測（2026-12-03）

**測試容器**

在正式機上另外建了一個服務的容器，用 `c35a664` 的程式在正式機上建映像。正式的 `fluencytides-backend`、`fluencytides-frontend` 兩個容器沒有動，`main` 也沒有動。這次沒有用 `deploy_remote.sh`：它會建 `:latest` 標籤、用正式的容器名，跟「不影響現有容器」衝突。

| 項目 | 測試容器 | 正式的（之後才建） |
|---|---|---|
| 容器名 | `fluencytides-v2-llm-service` | `fluencytides-llm-service` |
| 映像 | `fluencytides-v2/llm-service:c35a664`（只在正式機本機，不推 GHCR） | `ghcr.io/jacky917/fluencytides-llm-service:latest` |
| 網路 | 新建的 `fluencytides_v2_net`，別名 `llm-service`；不接 `fluencytides_net` | `fluencytides_net` |
| 埠 | 不開到主機 | 不開到主機 |
| 設定與資料 | `/DATA/AppData/FluencyTides-v2/llm-service/`（`.env` 權限 600，`logs`、`state` 歸 uid 1000） | `/DATA/AppData/LLMService/` |
| compose 檔 | 正式機的 `/root/fluencytides-v2/compose-llm-service.yml`（不在 repo） | `llm-service/llm_service/docker-compose.yml` |

`.env` 是用桌機服務的 `.env` 產生的：同一把服務 key 與模型商金鑰，白名單換成下面測的全部模型，拿掉只在本機用的路徑與 `antigravity` 的設定（映像裡沒有 Antigravity 命令列）。

之後要接後端與前端的測試容器時，也接在 `fluencytides_v2_net` 上：前端的 nginx 寫死轉給 `fluencytides-backend`，只要測試用的後端在這個網路上用這個別名，就不會和正式的混在一起。

收掉測試容器：

```bash
cd /root/fluencytides-v2 && GIT_SHA=c35a664 docker compose -f compose-llm-service.yml down
```

**測試用的後端與前端（2026-12-04 22:24 起）**

在同一台主機上另外跑 `d31ff00` 的後端與前端，接在 `fluencytides_v2_net` 上，正式站（8000、8080）不受影響。依你的決定，資料全部和正式站共用：MySQL、MinIO、AnkiConnect 都是同一份，所以從測試站建的卡會進正式的 Anki。

| 項目 | 後端 | 前端 |
|---|---|---|
| 容器 | `fluencytides-v2-backend` | `fluencytides-v2-frontend` |
| 映像 | `fluencytides-v2/backend:d31ff00` | `fluencytides-v2/frontend:d31ff00` |
| 網址（區網） | `http://192.168.50.172:18000` | `http://192.168.50.172:18080` |
| 網址（外網） | 沒有開 | `https://ft-dev.jacky917.com`（2026-12-05 加的 Cloudflare 隧道紀錄，指到 `localhost:18080`，前面有 Zero Trust） |
| 設定 | 正式的 `backend/.env`（只讀，不改）加上 `/DATA/AppData/FluencyTides-v2/backend/override.env` | `API_SECRET_KEY` 從 2026-12-05 起有值（見 §14.7 最後），前端由 `/DATA/AppData/FluencyTides-v2/frontend/api-key.env` 帶同一把 |
| log | `/DATA/AppData/FluencyTides-v2/backend/logs` | |

`override.env` 蓋掉的鍵：`TG_BOT_TOKEN`、`TG_WEBHOOK_DOMAIN` 設成空的（有 token 就會改到正式 bot 的 webhook）；`LLM_SERVICE_URL=http://llm-service:8100`、`LLM_SERVICE_API_KEY` 指到測試用的 LLM 服務；`STT_LLM_MODEL_NAME=gemini-3.1-flash-lite`。`TG_ADMIN_CHAT_ID` 不能設成空字串（是整數欄位，後端會起不來），token 空著就不會發警報，所以沒有蓋它。

前端的 nginx 寫死轉給 `fluencytides-backend`；測試後端在 `fluencytides_v2_net` 上的別名就是這個，所以測試前端只會轉到測試後端。

外網只開前端：網頁打的 `/api` 由前端的 nginx 轉給測試後端，和網頁同一個網址，後端不需要自己的隧道紀錄。加 `ft-dev.jacky917.com` 時伺服器上沒有要改的設定：nginx 不看 Host，後端沒有檢查 Host，CORS 只放行 `localhost:5173`（同網址的請求用不到），`TG_WEBHOOK_DOMAIN` 是空的。

驗過的：

| 檢查 | 結果 |
|---|---|
| 測試前端 `/version.json`、`/api/health` | `d31ff00`；`/api/health` 回 `llm_service: c35a664`，前端 → 測試後端 → 測試服務是通的 |
| 正式站 8080 的 `/api/health` | 仍是 `main` 的 `e54c8a5`，沒有 `llm_service` 欄位 |
| 測試後端啟動 log | Telegram 沒有啟動；從服務載入 5 個端點；錄音評分器建好 |
| 經後端真的生成一次（容器裡跑 `scripts/local_anki/test_llm.py`） | 成功，`(claude-code)opus-5@medium` |

收掉測試用的後端與前端：

```bash
cd /root/fluencytides-v2 && GIT_SHA=d31ff00 docker compose -f compose-app.yml down
```

**測了什麼**

白名單是各家 API 實際列出的模型（Anthropic 的 `GET /v1/models`、Gemini 的 `models.list` 裡支援 `generateContent` 的），不是原本 `.env` 寫的那幾個。Gemini 列出 49 個，扣掉語音合成、圖片、音樂（lyria）、機器人、電腦操作、deep-research、`antigravity-preview` 這些不做一般文字生成的，剩 26 個。

測試腳本在容器裡讀 `GET /v1/endpoints`，每個端點、每個模型、白名單上的每個 effort 都送一次：結構化輸出一次；支援純文字的端點另送一次純文字（帶白名單上的第一個 effort）；`audio` 端點的每個音訊模型另送一次帶音檔（`example2.wav`，「おはよう」）；`google` 的 `gemini-3.5-flash` 另測一次非同步模式。共 305 筆，228 筆成功；Fable 的 20 筆在用量重置後重測都成功，所以最後是 248 筆成功。成功的每一筆都是一次就成功（`attempt_count` 1），模型標籤都對。

| 端點 | 成功 | 失敗 |
|---|---|---|
| `anthropic`（14 個模型 × 5 種 effort，加純文字） | 74／84 | 10 |
| `claude-code`（4 個別名 + 14 個完整 ID，× 5 種 effort） | 70／90，重測 Fable 後 90／90 | 20（重測後 0） |
| `google`（26 個，結構化與純文字；加非同步一次） | 35／53 | 18 |
| `audio`（26 個，結構化、純文字、帶音檔） | 49／78 | 29 |

**每個模型的結果**

模型列表會一直變，這張表只代表下面這個時間點：

| 項目 | 時間（台灣時間，UTC+8） |
|---|---|
| 抓模型列表（Anthropic `GET /v1/models`、Gemini `models.list`） | 2026-12-03 23:40 左右 |
| 實測 | 2026-12-03 23:51:54 – 23:58:33 |
| 重測 `claude-code` 的 Fable 20 筆（用量重置之後） | 2026-12-04 22:26:30 – 22:27:22 |

✅ 每次都成功；⚠️ 部分 effort 被 API 拒絕（列出不收的值），其他都成功；❌ 全部失敗（寫原因）；— 沒有測（那個端點不提供這個模型）。effort 都是 `low`、`medium`、`high`、`xhigh`、`max` 五種各送一次；純文字帶白名單上的第一個 effort（`low`）。

**Anthropic（`anthropic` 端點用 API 金鑰；`claude-code` 端點用訂閱的命令列）**

| 模型 | `anthropic` 結構化（5 種 effort） | `anthropic` 純文字 | `claude-code` 結構化（5 種 effort） |
|---|---|---|---|
| `opus` | — | — | ✅ |
| `sonnet` | — | — | ✅ |
| `haiku` | — | — | ✅ |
| `fable` | — | — | ✅（2026-12-04 22:26 重測；第一次是 ❌ 訂閱的 Fable 用量到上限） |
| `claude-fable-5` | ✅ | ✅ | ✅（2026-12-04 22:26 重測；第一次是 ❌ 訂閱的 Fable 用量到上限） |
| `claude-fable-5-1` | ✅ | ✅ | ✅（2026-12-04 22:26 重測；第一次是 ❌ 訂閱的 Fable 用量到上限） |
| `claude-fable-5-2` | ✅ | ✅ | ✅（2026-12-04 22:26 重測；第一次是 ❌ 訂閱的 Fable 用量到上限） |
| `claude-haiku-4-5-20251001` | ❌ 不收 effort | ❌ 不收 effort | ✅ |
| `claude-haiku-5-5` | ✅ | ✅ | ✅ |
| `claude-opus-4-5-20251101` | ⚠️ 不收 `xhigh`、`max` | ✅ | ✅ |
| `claude-opus-4-6` | ⚠️ 不收 `xhigh` | ✅ | ✅ |
| `claude-opus-4-7` | ✅ | ✅ | ✅ |
| `claude-opus-4-8` | ✅ | ✅ | ✅ |
| `claude-opus-5` | ✅ | ✅ | ✅ |
| `claude-opus-5-5` | ✅ | ✅ | ✅ |
| `claude-sonnet-4-6` | ⚠️ 不收 `xhigh` | ✅ | ✅ |
| `claude-sonnet-5` | ✅ | ✅ | ✅ |
| `claude-sonnet-5-5` | ✅ | ✅ | ✅ |

**Google（`google` 是 OpenAI 相容 API；`audio` 是原生 SDK）**

| 模型 | `google` 結構化 | `google` 純文字 | `audio` 結構化 | `audio` 純文字 | `audio` 帶音檔 |
|---|---|---|---|---|---|
| `gemini-2.5-flash` | ❌ 已不對新使用者開放（404） | ❌ 已不對新使用者開放（404） | ❌ 已不對新使用者開放（404） | ❌ 已不對新使用者開放（404） | ❌ 已不對新使用者開放（404） |
| `gemini-2.5-flash-lite` | ❌ 已不對新使用者開放（404） | ❌ 已不對新使用者開放（404） | ❌ 已不對新使用者開放（404） | ❌ 已不對新使用者開放（404） | ❌ 已不對新使用者開放（404） |
| `gemini-2.5-pro` | ❌ 已不對新使用者開放（404） | ❌ 已不對新使用者開放（404） | ❌ 已不對新使用者開放（404） | ❌ 已不對新使用者開放（404） | ❌ 已不對新使用者開放（404） |
| `gemini-3-flash-preview` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `gemini-3.1-flash-lite` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `gemini-3.1-flash-lite-preview` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `gemini-3.1-pro-preview` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `gemini-3.1-pro-preview-customtools` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `gemini-3.5-flash` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `gemini-3.5-flash-lite` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `gemini-3.5-transcribe` | ❌ 不收系統提示詞 | ❌ 不收系統提示詞 | ❌ 不收系統提示詞 | ❌ 不收系統提示詞 | ❌ 不收 JSON 模式 |
| `gemini-3.6-flash` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `gemini-3.7-flash` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `gemini-3.8-flash` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `gemini-4-argon` | ❌ 已不對新使用者開放（404） | ❌ 已不對新使用者開放（404） | ❌ 已不對新使用者開放（404） | ❌ 已不對新使用者開放（404） | ❌ 已不對新使用者開放（404） |
| `gemini-4-carbon` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `gemini-4-hydrogen` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `gemini-4-neon` | ❌ 沒有回應（逾時） | ❌ 沒有回應（逾時） | ❌ 沒有回應（逾時） | ❌ 沒有回應（逾時） | ❌ 沒有回應（逾時） |
| `gemini-flash-latest` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `gemini-flash-lite-latest` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `gemini-omni-1.1-flash` | ❌ 只能用 Interactions API | ❌ 只能用 Interactions API | ❌ 只能用 Interactions API | ❌ 只能用 Interactions API | ❌ 只能用 Interactions API |
| `gemini-omni-1.2-flash` | ❌ 只能用 Interactions API | ❌ 只能用 Interactions API | ❌ 只能用 Interactions API | ❌ 只能用 Interactions API | ❌ 只能用 Interactions API |
| `gemini-omni-flash-preview` | ❌ 只能用 Interactions API | ❌ 只能用 Interactions API | ❌ 只能用 Interactions API | ❌ 只能用 Interactions API | ❌ 只能用 Interactions API |
| `gemini-pro-latest` | ✅ | ✅ | ✅ | ✅ | ✅ |
| `gemma-4-26b-a4b-it` | ✅ | ✅ | ✅ | ✅ | ❌ 不收音檔 |
| `gemma-4-31b-it` | ✅ | ✅ | ✅ | ✅ | ❌ 不收音檔 |

Gemini 列表裡沒有測的 23 個（不是一般的文字生成，放進白名單也用不了）：

| 類別 | 模型 |
|---|---|
| 語音合成 | `gemini-2.5-flash-preview-tts`、`gemini-2.5-pro-preview-tts`、`gemini-3.1-flash-tts-preview`、`gemini-3.8-flash-tts`、`gemini-3.8-flash-lite-tts` |
| 圖片 | `gemini-2.5-flash-image`、`gemini-3-pro-image-preview`、`gemini-3-pro-image`、`gemini-3.1-flash-image-preview`、`gemini-3.1-flash-image`、`gemini-3.1-flash-lite-image`、`nano-banana-pro-preview`、`gemini-nano-banana-2.1` |
| 音樂 | `lyria-3-clip-preview`、`lyria-3-pro-preview`、`lyria-3.5` |
| 機器人、電腦操作 | `gemini-robotics-er-2-preview`、`gemini-2.5-computer-use-preview-10-2025` |
| 代理與研究（只走 Interactions API） | `antigravity-preview-05-2026`、`antigravity-preview-09-2026`、`antigravity-preview-latest`、`deep-research-max-preview-04-2026`、`deep-research-preview-04-2026` |

讀表時要注意：

- ❌ 的原因都在模型商那邊，服務回的錯誤碼是對的：404 回 `LLM_CONFIG`，參數或功能不被接受回 `LLM_REJECTED`，不回應回 `LLM_TIMEOUT`。
- `claude-haiku-4-5-20251001` 經 `anthropic` 端點不收 effort，白名單要寫成不帶 effort 的 `claude-haiku-4-5-20251001`；經命令列帶 effort 卻都成功。
- `claude-code` 的 Fable 第一次全部失敗，是因為這個訂閱的 Fable 用量到上限（CLI 說台灣時間 04:00 重置）。用量重置後在 2026-12-04 22:26 重測，4 個模型 × 5 種 effort 的 20 筆都一次成功。
- `gemini-4-neon` 經 API 每次嘗試約 57 秒沒有回應，試 3 次共 300 秒；用 Antigravity 命令列時能用（§14.4）。
- 帶音檔的 15 個 ✅ 裡，14 個聽寫出「おはよう」（日文），`gemini-3.5-flash-lite` 聽成「早安」（中文）：請求成功，但不適合評日文錄音。
- `gemini-3.7-flash`、`gemini-3.8-flash` 的結構化輸出要 30 秒左右，其他多半在 10 秒內。

**測出來、服務這邊要處理的事**

| 事項 | 影響 | 處理（2026-12-04） |
|---|---|---|
| `claude-code` 的 Fable（`fable` 與三個 `claude-fable-*`）全部失敗，原因是訂閱的 Fable 用量到上限（CLI 回「You've hit your Fable limit · resets 5am」）。服務把它歸成 `LLM_RETRY_EXHAUSTED`，訊息寫「在所有嘗試後仍回傳空內容」，而且照樣重試 | 用量上限應該歸成限流類、不重試，訊息要帶 CLI 的原文與重置時間。Fable 經 `anthropic` 端點（API 金鑰）都成功，所以模型本身沒問題 | 已修：CLI 錯誤裡出現「hit your … limit」就歸成 `LLM_QUOTA`、不重試，訊息帶 CLI 原文（含重置時間）（`claude_code_client.py`） |
| `gemini-4-neon` 這種不回應的模型，要等滿 300 秒才失敗 | 逾時照樣重試 3 次。同步請求的呼叫端會卡 5 分鐘 | 已修：四個 API 客戶端與音訊送法的網路層都不再重試逾時（`failures.GENERATION_RETRY_ON`）。每次請求的上限仍是 120 秒（音訊 90 秒），逾時直接回 `LLM_TIMEOUT`（`retryable: true`），要不要再送由呼叫端決定。連不上、5xx 照舊重試 |
| `antigravity` 端點在映像裡沒有命令列、白名單也是空的，`GET /v1/endpoints` 與 `/v1/status` 卻回 `ready: true` | 呼叫端會以為它能用。應該和 `claude-code` 一樣檢查命令列找不找得到 | 已修：白名單是空的端點一律 `ready: false`，原因寫出要設哪個設定；命令列類另外說明找不找得到執行檔（`readiness.py`） |
| `/v1/status` 的 `claude-code` 細節裡 `effort` 是 `low` | 和 §14.4 的第 3 點相同：那是試建客戶端用的值，不是預設的 `medium` | 已修：`effort` 改成顯示端點的預設值（`router.py` 的 `_cli_detail`） |

完整的結果（一筆一行）在正式機的 `/DATA/AppData/FluencyTides-v2/llm-service/logs/matrix-20261204-005154.jsonl`。

### 14.6 Antigravity 命令列裝進映像、在容器裡登入與實測（2026-12-04）

你說「裝進映像測試」之後做的。結論：**容器裡可以用訂閱帳號登入，20 種模型與 effort 的組合全部生成成功**。

**怎麼裝**

服務的 `Dockerfile` 多了一層，用官方安裝腳本以 `apiuser` 裝到 `~/.local/bin/agy`。裝到的是 1.5.24，執行檔約 290 MB。官方沒有提供指定版本的方式，所以每次重建映像都會裝到當下的最新版。映像另外設 `AGY_CLI_DISABLE_AUTO_UPDATE=true`，避免它在容器裡自己升級。

```dockerfile
RUN curl -fsSL https://antigravity.google/cli/install.sh | bash
ENV AGY_CLI_DISABLE_AUTO_UPDATE=true
```

**登入憑證放哪裡**

官方文件說 Linux 上的憑證存在系統 keyring（D-Bus 的 Secret Service）。容器裡沒有 D-Bus，實測 agy 會自己改用檔案，log 裡寫的是：

```text
Using file-based token storage because no D-Bus session bus detected
```

服務呼叫 agy 時會把 HOME 換成 `<LLM_ANTIGRAVITY_WORKDIR>_home`（避免讀到主機使用者的設定），憑證檔就寫在這個 HOME 裡。所以 `docker-compose.yml` 把工作目錄固定成掛出去的 `/app/state/antigravity_workdir`。這樣憑證在主機上，重建容器不必重新登入。登入後的憑證檔（權限都是 600）：

```text
<state>/antigravity_workdir_home/.gemini/antigravity-cli/antigravity-oauth-token
<state>/antigravity_workdir_home/.config/antigravity/credential-user-scope
```

`<state>` 在測試容器是 `/DATA/AppData/FluencyTides-v2/llm-service/state`，正式的服務是 `/DATA/AppData/LLMService/state`。這兩個檔等同訂閱憑證，`state/` 目錄要維持只有 uid 1000 能讀。

**怎麼登入（要你自己做，一台主機一次）**

在自己的電腦上用 SSH 連進容器，以服務用的那個 HOME 啟動 agy。測試容器的指令是：

```powershell
ssh -t -o IdentitiesOnly=yes -i "C:\Users\forip\Desktop\WorkSpace\key\192.168.50.172\private(openssh).ppk" root@192.168.50.172 docker exec -it -e HOME=/app/state/antigravity_workdir_home fluencytides-v2-llm-service agy
```

正式的服務把容器名換成 `fluencytides-llm-service`。畫面上選 `1. Google OAuth`，agy 會印出一個網址；在自己的瀏覽器打開、登入 Google 帳號，再把瀏覽器顯示的授權碼貼回終端機。看到登入成功就可以離開。

`/app/state/antigravity_workdir_home` 不存在時，先在容器裡建好它：

```bash
docker exec fluencytides-v2-llm-service mkdir -p /app/state/antigravity_workdir /app/state/antigravity_workdir_home
```

確認登入狀態、看額度用的兩個指令都不會生成內容：

```bash
docker exec -e HOME=/app/state/antigravity_workdir_home fluencytides-v2-llm-service sh -c "cd /app/state/antigravity_workdir && agy models && agy usage"
```

**實測結果**

時間是台灣時間 2026-12-04 22:54:12 到 22:55:47。模型清單是同一天 22:50 左右 `agy models` 列出來的；清單會變，要加模型前先重跑一次 `agy models`。每一筆都是 `/v1/structured` 生成同一張單字卡（猫／ねこ／貓）。`--model` 給基底名，effort 另外傳（§D8 的實測紀錄）。三個 orchestrator 在 `agy models` 裡沒有 effort 的後綴，所以白名單不寫 effort，呼叫時也不傳 `--effort`。

| 模型 | low | medium | high | xhigh | 不傳 effort |
|---|---|---|---|---|---|
| `gemini-4-neon` | ✅ 6.9 秒 | ✅ 11.0 秒 | ✅ 7.2 秒 | ✅ 11.0 秒 | |
| `gemini-4-carbon` | ✅ 6.5 秒 | ✅ 8.3 秒 | ✅ 47.8 秒 | （沒有這一檔） | |
| `gemini-4-hydrogen` | ✅ 5.7 秒 | ✅ 5.0 秒 | ✅ 6.5 秒 | ✅ 8.0 秒 | |
| `gemini-pro-orchestrator-neon` | | | | | ✅ 10.9 秒 |
| `gemini-pro-orchestrator` | | | | | ✅ 13.2 秒 |
| `gemini-pro-orchestrator-argon` | | | | | ✅ 11.2 秒 |
| `claude-opus-5-5` | ✅ 4.5 秒 | ✅ 4.3 秒 | ✅ 4.7 秒 | （沒有這一檔） | |
| `claude-sonnet-5-5` | ✅ 4.1 秒 | ✅ 4.6 秒 | ✅ 4.3 秒 | （沒有這一檔） | |

20 筆全部成功。`gemini-4-neon` 經 Gemini API 金鑰會逾時（§14.5），經 antigravity 則四檔都正常。工作目錄沒有留下檔案，log 沒有 antigravity 的警告，審計紀錄 20 筆。

額度（`agy usage`，測試前 → 測試後）：

| 額度 | 測試前 | 測試後 |
|---|---|---|
| Gemini 模型，每週 | 剩 51% | 剩 44% |
| Gemini 模型，每 5 小時 | 剩 100% | 剩 93% |
| Claude 與 GPT 模型，每週 | 剩 50% | 剩 45% |
| Claude 與 GPT 模型，每 5 小時 | 剩 100% | 剩 91% |

測試容器的 `.env` 現在的白名單（改之前備份成 `.env.bak_20261204_agy`）：

```text
LLM_ANTIGRAVITY_MODELS=["gemini-4-neon@low|medium|high|xhigh", "gemini-4-carbon@low|medium|high", "gemini-4-hydrogen@low|medium|high|xhigh", "gemini-pro-orchestrator-neon", "gemini-pro-orchestrator", "gemini-pro-orchestrator-argon", "claude-opus-5-5@low|medium|high", "claude-sonnet-5-5@low|medium|high"]
LLM_ANTIGRAVITY_EFFORT=high
```

完整的結果在正式機的 `/DATA/AppData/FluencyTides-v2/llm-service/logs/matrix-20261204-235413.jsonl`。

**還要注意的事**

- 靜態檢查（`ready`）只看得出執行檔在不在，看不出有沒有登入。沒登入時第一次生成才會失敗。
- 測試容器的映像已換成用 commit `8006734` 建的 `fluencytides-v2/llm-service:8006734`。重建容器後不必重新登入，`agy models` 照樣列得出模型。

### 14.7 經測試後端把會呼叫模型的功能走一輪（2026-12-05）

你說「測一輪」之後做的。在測試後端的容器裡跑一支腳本，經後端自己的 HTTP API 把每個會呼叫模型的功能各走一次。後端是 `d31ff00`（之後後端沒有改過），服務是 `8006734`。

**怎麼選測試項目**

測試站和正式站共用 MySQL、MinIO 與 Anki，所以只測不寫入資料的路徑：

- 會建卡的功能只建草稿、拿到結果後刪掉草稿，不套用。
- 不改用途路由（`cfg_capability_routes`）。這張表正式站也在讀，改了會連正式站的模型一起換，所以每個功能都用 `.env` 的預設：文字類是 `(claude-code)opus-5@medium`，語音類是 `audio` 端點的 `gemini-3.5-flash`（策略 `listen`）。
- 錄音評分只有 Telegram bot 會觸發，網頁沒有入口。這裡直接呼叫後端的評分器（`evaluator_for`），和 bot 走的是同一段程式，只是不上傳音檔、不寫回卡片。音檔是 repo 裡的 `scripts/common/template_validators/assets/example2.wav`（內容是「おはよう」）。

**結果**（台灣時間 2026-12-05 00:20:14 到 00:22:32，9 項全部成功）

| 功能 | 怎麼觸發 | 結果 | 秒數 |
|---|---|---|---|
| 健康檢查 | `GET /api/health` | ✅ 後端 `d31ff00`、服務 `8006734` | 0.0 |
| 認證檢查 | `GET /api/v1/config?check_auth=true` | ✅ 全域是 `claude-code`，最小請求成功 | 4.4 |
| 外語糾錯 | `POST /api/v1/handlers/expression_correction/drafts` | ✅ 抓到「難しいでした」的錯誤，給了修正與重組 | 43.0 |
| 三語說法 | `POST /api/v1/handlers/speaking_trilingual/drafts` | ✅ 標題、情境、中日英參考說法都有 | 39.1 |
| 人脈卡 AI 整理（新建模式） | `POST /api/v1/handlers/person_profile/fill` | ✅ 拆出姓名、互動紀錄、工作、興趣等提案 | 9.0 |
| 人脈卡話題 | `POST /api/v1/handlers/person_profile/notes/{id}/topics` | ✅ 讀一張現有的人脈卡，回了個性、價值觀、溝通方式的分析 | 25.7 |
| 動詞讀音判斷 | `POST /api/v1/jp/verb-readings/judge` | ✅ 「名誉を汚す」判成「けがす」 | 4.1 |
| 錄音評分（口說教練） | `evaluator_for("recording_eval.speaking_coach")`，樣板 `prompts/audio_evaluator.j2` | ✅ 聽出「おはよう」，25 分，指出和題目不符 | 8.5 |
| 錄音評分（三語說法） | `evaluator_for("recording_eval.speaking_trilingual")`，樣板 `prompts/anki/Speaking_Trilingual_JA.j2` | ✅ 聽出「おはよう」，40 分，日文回饋 | 4.8 |

三份草稿都刪掉了（`DELETE /api/v1/drafts/{id}` 回 204）。這段時間後端沒有錯誤，服務的 log 也沒有警告或錯誤。每項的完整結果在正式機的 `/DATA/AppData/FluencyTides-v2/backend/logs/backend-e2e-20261205-002232.json`。

**沒有測的**

| 功能 | 為什麼沒測 |
|---|---|
| 核心動詞、自他動詞的子卡片（`POST /api/v1/core-verb/generate-child-cards`、`POST /api/v1/verb-pair/generate-child-cards`） | 沒有只預覽的模式：一定會在正式的主卡片底下新增兩張卡、改主卡片的 JSON 欄位，並寫兩筆 `rel_links`。生成的程式和上面幾項走同一個客戶端，差別只在用途鍵與提示詞 |
| Telegram 的「一則訊息記錄人脈」與糾錯流程 | 測試站的 bot 關著（開了會改到正式 bot 的 webhook）。模型呼叫和上面的人脈卡 AI 整理是同一段程式 |
| 錄音評分的 `stt_llm`、`stt_diff` 策略 | 目前所有用途都設成 `listen`，要改策略得寫路由表 |
| 經前端網頁操作 | 這次直接打後端的 API；前端只是把同樣的請求送過來（前端 → 後端 → 服務之前驗過是通的，§14.5） |
| 指定 `antigravity` 或其他端點給某個功能 | 要寫路由表。各端點本身都直接測過（§14.5、§14.6） |

**順帶看到的**

後端的 log 每個請求都警告 `API_SECRET_KEY` 沒有設定、跳過認證檢查。測試後端讀的是正式站的 `.env`，所以正式站的後端也是這樣，這和這次的拆分無關。

2026-12-05 已補上（和這次的拆分無關，順手處理）：

| 項目 | 怎麼做的 |
|---|---|
| 正式的後端 | 你在 `/DATA/AppData/FluencyTides/backend/.env` 填了一把隨機的 64 字元金鑰，在 Portainer 重新部署 |
| 正式的前端 | 你在 Portainer 的 `fluencytides-frontend` stack 設了同一把 `API_SECRET_KEY`，nginx 轉發時代為帶上 |
| 桌機的 `backend/.env` | 換成同一把，舊檔備份成 `backend/.env.bak_20261204_234032_apikey`；生成腳本用它當 `X-API-Key` |
| 測試站 | 測試前端改從 `/DATA/AppData/FluencyTides-v2/frontend/api-key.env`（權限 600，只有這一行）讀同一把；正式那把換了要重新複製。`compose-app.yml` 改之前備份成 `compose-app.yml.bak_20261205_apikey` |

驗過的：正式與測試的後端，不帶金鑰或帶錯的金鑰都回 401，經前端回 200；桌機用腳本的標頭連正式後端回 200，拿掉金鑰回 401；正式後端重新部署後 Telegram webhook 照常綁定，測試後端的 Telegram 仍然關著。

### 14.8 跟上 `main`：先合進 `v2`，再合進本分支（2026-12-05）

`v2` 從 `main` 的 `45c59f0` 開出之後，`main` 又多了 40 個 commit（PR #80–#86，主要是 AI 語音）。為了不改動既有 commit 的編號，用 merge 而不是 rebase：

| 步驟 | 分支 | commit | 內容 |
|---|---|---|---|
| 1 | `v2` | `9f46d3a` | `main` 合進 `v2`；沒有文字衝突，但 TTS 的 51 個測試失敗（見下） |
| 2 | `v2` | `b425790` | TTS 換成 `v2` 的共用對外請求層（`tts_voicepeak_FEAT_2026-12-02.md` D7、§11.5）。後端 3904 個測試全過 |
| 3 | `feat/llm-service` | `99cb34a` | `v2` 合進本分支；衝突只有 `backend/app/core/config.py` |

步驟 1 為什麼會壞：`main` 上的 TTS 自帶錯誤類型與重試層，等著 `v2` 合回時再換。`v2` 的 `FluencyTidesError.kind` 是唯讀 property，TTS 的錯誤設 `self.kind` 就失敗；VOICEPEAK 自己建 httpx 客戶端，也違反 `v2`「httpx 客戶端只在共用工廠建立」的守門測試。步驟 2 照 D7 換掉：`TTSEngineError` 改成共用層裡 `service = "TTS"` 的服務根類別，重試走 `call()`，VOICEPEAK 用 `new_async_client`。錯誤代碼與 HTTP 狀態碼都沒變。

步驟 3 的 `config.py` 怎麼解：

| 地方 | 本分支 | `v2` | 結果 |
|---|---|---|---|
| 類別說明的欄位清單 | `LLM_SERVICE_URL`、`LLM_SERVICE_API_KEY`、`LLM_PROVIDER`、`LLM_MODEL_NAME`（`VOICEPEAK_*` 還在） | `LLM_API_KEY`、`LLM_BASE_URL`（已拆走）、`TTS_ENGINES`、`TTS_DEFAULT_VOICES` | 留本分支的 LLM 欄位，加上 TTS 兩個；`VOICEPEAK_*`、`LLM_API_KEY`、`LLM_BASE_URL` 都不留 |
| `env_nested_delimiter="__"` | 拿掉（`LLM_ENDPOINTS` 搬到服務） | 留著（TTS 也要用） | 留著，註解改成只有 `TTS_ENGINES`、`TTS_DEFAULT_VOICES` |

驗過的：

- `TTS_ENGINES__VOICEPEAK__BASE_URL` 照樣組成 `{"voicepeak": {"base_url": …}}`
- 後端 3769 passed、8 skipped；`ruff check` 通過
- LLM 服務 1095 passed

沒做的：

- 都只在本機 commit，`v2` 與本分支都沒有 push
- 正式機的測試容器還是舊的映像（後端 `d31ff00`），沒有用合併後的程式重建
- 沒有連真的 VoicePeakService 測 TTS

### 14.3 N3（Codex 命令列）為什麼沒有做，以及要做的話需要什麼

N3 是唯一沒有動工的階段。原因不是時間，而是**沒有辦法在不實際執行 Codex CLI 的情況下把它寫對**：

| 需要知道的事 | 現在知道多少 |
|---|---|
| 非互動模式的基本用法 | 官方文件有：`codex exec`、`--json`、`--output-schema <檔案>`、`-o <檔案>`、`--sandbox read-only`、`--skip-git-repo-check`、`--ephemeral`、`--ignore-user-config`（2026-12-03 查閱） |
| 怎麼指定模型與 effort | 非互動模式那一頁沒有寫 |
| 失敗時的輸出長什麼樣（額度用完、登入過期、模型不存在） | 文件只列了事件的名字（`turn.failed`、`error`），沒有欄位。現有兩個命令列客戶端各有幾百行是在分辨這些情況，全部來自實際跑出來的輸出 |
| `--output-schema` 對 schema 有什麼要求 | 沒有寫。OpenAI 的 strict 模式要求每個欄位必填（N2 處理過），Codex 很可能一樣，但要實測 |
| 結束碼 | 沒有寫 |
| 認證 | 文件有：憑證在 `$CODEX_HOME/auth.json`，CLI 會自己更新它；同一份 `auth.json` 不能給兩台機器或兩個同時執行的工作用 |

要做的話需要你做三件事：

1. 在開發機裝 Codex CLI 並登入一次（`codex login`）。我沒有自己下載安裝，也不會替你登入。
2. 同意我實際執行幾次 `codex exec`（會花訂閱的額度）：成功一次、故意用錯的模型名一次、schema 不合格一次，把輸出的形狀記下來。
3. 決定正式機的 `auth.json` 怎麼放：它要在掛進容器的可寫目錄裡（`/DATA/AppData/LLMService/state/`），而且不能和開發機共用同一份登入。

服務這邊已經準備好的部分：命令列客戶端的共用基底（子程序、schema 複核、修復重試、審計）、每個端點的併發上限（Codex 要設成 1）、`state/` 目錄的掛載。新的客戶端要寫的是命令列怎麼組、輸出怎麼讀、失敗怎麼分類，估計和現有兩個命令列客戶端差不多大。
