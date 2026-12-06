# FEAT — AI 語音的念法推薦：LLM 依引擎推薦念法（VOICEPEAK 是情緒與語速、音高、停頓、音量），用細調合成念出來

| 欄位 | 內容 |
|---|---|
| **創建日期** | 2026-12-06 |
| **性質** | 新增機能設計 + 實作工作項 |
| **狀態** | 🚧 實作中（2026-12-06 開始，決定見 §9） |
| **分支** | `feat/tts-emotion`（從 `v2` `8a8ed1f` 開），做完合回 `v2`，不對 `main` 開 PR |
| **程式碼基準** | `v2` `8a8ed1f`（對外請求統一＋LLM 服務拆分都已在 `v2`） |
| **範圍** | 後端：TTS 引擎層的「念法」（引擎自訂格式）、VOICEPEAK 的逐句情緒與細調合成、念法推薦服務（LLM）、提示詞的模板結構（引擎主模板＋筆記類型、語言、角色片段）、卡片情境、API；網頁 `TtsAudioDialog` 的 VOICEPEAK 念法編輯；TG `ttsaudio` 流程的念法選項 |
| **不做** | 讀音修正、重音高低、逐音節語調（另開計畫，§10）；卡片生成時順便寫語氣提示（§10）；把用過的念法存進卡片（D4）；VOICEPEAK 以外的引擎的念法 |
| **關聯** | `tts_voicepeak_FEAT_2026-12-02.md`（AI 語音第一版，D6「不做情緒」由本計畫接手）；VoicePeakService 契約 `VoicePeakService/voicepeak_service/docs/design/api_reference.md` §2.6、§3.1–3.8、§4.3–4.6；`capability_routing_FEAT_2026-10-19.md`（路由鍵） |

---

## 1. 問題與動機

AI 語音現在一律用 VOICEPEAK 的預設值念：後端只送 `{input, voice, speed, response_format}` 到 `POST /v1/audio/speech`（`backend/app/infrastructure/tts/engines/voicepeak.py` 的 `synthesize`），服務端執行的也只是 `voicepeak -s <文字> -n <角色> --speed <語速>`。音高 0、停頓 1.0、音量 1.0、情緒全 0；`SPEED` 本機沒設，等於 1.0。

對話卡的參考回答很多是有情緒的（安慰、吐槽、抱怨、撒嬌），用平板的語氣念，聽的時候學不到語氣。VOICEPEAK 的角色本來就有情緒，只是第一版刻意不用（`tts_voicepeak_FEAT_2026-12-02.md` D6）。

情緒要怎麼設是個判斷題：要看句子在情境裡是什麼語氣，還要對到**這個角色有的情緒**。所以由 LLM 推薦、使用者確認後再合成。

而且「念法」的形式是跟著引擎走的：VOICEPEAK 是角色專屬的情緒名稱加 0–1 強度；之後的引擎可能是一段自然語言的念法指示，或插在文字裡的標記。所以提示詞、輸出格式與畫面都要以**引擎**為主軸，卡片情境與語言的說明則各引擎共用。

## 2. 目標與非目標

**目標**

1. 網頁與 TG 的 AI 語音可以「帶念法生成」：選好角色 → 請 LLM 推薦這段文字用這個角色該怎麼念（VOICEPEAK：每一句用哪些情緒、多強）→ 使用者確認（網頁可以微調）→ 用細調合成念出來 → 試聽 → 存進卡片（照舊）。
2. 不帶念法時和現在完全一樣（簡單合成，幾秒）。
3. 提示詞依三個方向分開寫、互不波及：**引擎**（主模板，決定任務與輸出）、**筆記類型**（情境怎麼看）、**語言**（語氣線索），另有選擇性的**角色**補充（§4.4）。
4. 推薦失敗（LLM 掛了）不擋住生成：退回「不帶念法」，並說明原因。

**非目標**：見表頭「不做」。

## 3. 現況

### 3.1 AI 語音的分層（`v2`）

| 層 | 檔案 | 做什麼 |
|---|---|---|
| handler | `task_handlers/*_handler.py` 的 `tts_text`、`field_language` | 某個位置念哪段文字、什麼語言 |
| 服務 | `services/tts_service.py` | `source_for` → `voice_choice` → `synthesize`（轉 mp3、放暫存區） |
| 引擎 | `infrastructure/tts/base.py`、`engines/voicepeak.py`、`registry.py`、`retry.py`、`errors.py` | `TTSEngine.list_voices()`、`synthesize(text, voice_id, language)`；錯誤走 `v2` 共用層（`TTSEngineError` 繼承 `OutboundError`，重試走 `call()`） |
| API | `api/handlers.py` 的 `GET/POST /handlers/{handler}/notes/{note_id}/tts`；`note_service.tts_choice`／`tts_synthesize` | 對話框要的文字與角色；生成到暫存區 |
| 網頁 | `frontend/src/components/notes/TtsAudioDialog.tsx`、`lib/tts.ts` | 選角色 → 生成 → 試聽 → `add_audio` |
| TG | `bot/handlers/tts.py`（`TTSPhase`：`PICK` → `GENERATING` → `PREVIEW` → `SAVING`） | 同上 |

### 3.2 各筆記類型要念的文字與可用的情境

| 筆記類型 | 位置（`field_name`） | 念什麼 | 可以當情境的欄位 |
|---|---|---|---|
| `Expression_Master_Dark` | `Answer_Audios` | `Reorganized_Expression`（空時 `Correct_Answer`） | `Context`、`My_Original` |
| `Expression_Micro_Dark` | `Phrase_Audios` | `Target_Phrase` | `Context_Sentence`、`Context_Hint`、`Native_Translation` |
| `Speaking_Coach_Dark` | `Prompt_Audios` | `Prompt`（題目，對方說的話） | `Context` |
| `Speaking_Coach_Dark` | `References` 第 i 筆 | 參考回答 | `Prompt`、`Context` |
| `Speaking_Trilingual_Dark` | `References_ZH/JA/EN` 第 i 筆 | 參考回答 | `Title`、`Prompt`、`Context` |

外語糾錯的 handler 同時負責母卡與子卡，兩者念的東西與情境不同，所以提示詞以**筆記類型**區分，不以 handler 區分。

### 3.3 VoicePeakService 的情緒（契約重點）

| 項目 | 內容 |
|---|---|
| 誰支援情緒 | 只有細調合成 `POST /v1/voicepeak/jobs`；簡單合成只有 `speed`（`GET /v1/voicepeak/voices` 的 `parameters.*.supported_by`） |
| 各角色的情緒 | フリモメン `frimomen`：`happy`、`angry`、`sad`、`ochoushimono`；弦巻マキ `maki`：`tsukkomi`、`amayakashi`、`sekkyou`、`happy`、`teary`；水奈瀬コウ `kou`：`genki`、`happy`、`angry`、`sad`、`sasayaki`。程式從 `GET /v1/voicepeak/voices` 的 `voices[].emotions` 取得 |
| 強度 | 每個情緒 0–1，可以同時給多個；同一區塊的同名情緒合計超過 1.0 時以 1.0 合成 |
| 區塊層級的其他參數 | `speed` 0.5–2.0、`pitch` −300–300、`pause` 0.5–2.0、`volume` 0–2.0（這次一起讓 LLM 推薦，§9 第 4 點） |
| 請求 | `{voice, blocks:[{text, emotions, speed, …}]}`；區塊 1–50 個、每塊 1–500 字；**不接受未知欄位**；情緒不屬於該角色回 422（`loc: ["body"]`） |
| 流程 | `POST` 立即回 202 `{job_id, status_url, audio_url, …}` → 輪詢 `GET /v1/voicepeak/jobs/{id}`（建議 2–5 秒）到 `done`／`failed` → `GET …/audio` 取 wav |
| 速度 | 一次一個 job（GUI daemon，FIFO）；契約的範例裡一個短句處理到快完成約 25 秒（第一版計畫書寫「最少二十幾秒」），P6 實測確認；狀態有 `progress`（排隊前面幾個、估計剩餘秒數） |
| 重試 | `POST` **不是冪等的**，重送會多一個 job；服務內部失敗會自己重試 3 次（等 10／30／60 秒），持續失敗的 job 要幾分鐘到十幾分鐘才變 `failed` |
| 等待上限 | 契約建議單一 job 至少等 1800 秒 |
| 失敗原因 | `failed` 的 `error` 是 `[<步驟>] <錯誤>`；`read_spec`、`patch`、`save`、`verify` 是請求本身的問題，`draft` 是服務的問題，其他是 VM 環境的問題 |

### 3.4 `v2` 的 LLM 呼叫與模板慣例

- LLM：模組層宣告 `route("<鍵>", "<中文名>", capabilities={"llm"})` → 呼叫時 `await ROUTE.client()` → `client.generate_structured_data(system_prompt, user_prompt, response_schema)`（`person_profile_fill.py`、`person_profile_ingest.py`）。路由鍵可以在 `/setconfig` 單獨指定模型，模型請求經 LLM 服務。
- 模板：`backend/app/templates/`，`TemplateEngine`（`core/template_engine.py`）用 Jinja2 的 `FileSystemLoader`＋`StrictUndefined`（缺變數立刻報錯），有 `has_template(path)`。卡片生成的提示詞是 `prompts/anki/<筆記類型>.j2`；依來源插入片段的前例是 `JP_CoreVerb_Child.j2` 的 `{% include "prompts/worldviews/" ~ source_game ~ ".j2" ignore missing %}`。

## 4. 架構

```
                       ┌─ handler.tts_text / field_language / tts_context（新）
網頁 API ─┐             │
          ├─ tts_service ┼─ sentences.split（新，切句）
TG ───────┘             │
                       ├─ tts_style.recommend（新）── 引擎主模板 prompts/tts/<引擎類型>/style.j2
                       │                            ├─ 片段：筆記類型、語言、角色
                       │                            └─ route("tts.style") ── LLM 服務
                       │
                       └─ registry ── engines/voicepeak.py
                                        ├─ style_schema / parse_style / check_style（新）
                                        ├─ 沒有念法：POST /v1/audio/speech（照舊）
                                        └─ 有念法：POST /v1/voicepeak/jobs → 輪詢 → GET …/audio
```

職責：

| 層 | 知道什麼 | 不知道什麼 |
|---|---|---|
| handler | 這張卡念哪段文字、情境欄位有哪些 | 引擎、角色、念法、提示詞 |
| `tts_service` | 流程：取文字 → 切句 → 列角色 → 推薦 → 合成 | 念法的具體格式 |
| `tts_style` | 組提示詞（挑模板與片段）、呼叫 LLM、交給引擎解讀 | 任何具體的情緒或參數 |
| 引擎 | 自己的念法格式：給 LLM 的輸出 schema、怎麼解讀與檢查、怎麼合成；畫面要的控制項 | 卡片、LLM |
| 模板 | 怎麼跟 LLM 說（各引擎、各筆記類型、各語言） | — |

### 4.1 引擎層 `app/infrastructure/tts/`

#### 4.1.1 念法的介面（`base.py`）

念法是**引擎自訂的格式**，外層只當成不透明的資料傳遞。`TTSEngine` 新增：

| 成員 | 說明 | 預設 |
|---|---|---|
| `STYLE_KIND: ClassVar[str \| None]` | 念法格式的名字，網頁依它挑編輯元件（VOICEPEAK 是 `"voicepeak"`） | `None`（不支援念法） |
| `style_controls(voice) -> dict` | 畫面要的控制項，例如 VOICEPEAK 的情緒與四個參數（日文名稱、範圍、預設、刻度） | 空 |
| `style_schema(voice, sentences) -> dict` | 給 LLM 的輸出 JSON Schema（依角色與句數動態產生） | — |
| `parse_style(voice, sentences, data) -> TTSStyle` | 把 LLM 的回覆轉成念法，只做格式整理（夾值、刻度），不判斷好壞 | — |
| `check_style(voice, sentences, data) -> TTSStyle` | 檢查網頁送來的念法（可能是使用者改過的），不合規格拋 `TTSEngineError(REJECTED)` | — |
| `synthesize(text, voice_id, language, *, style=None, sentences=None, on_progress=None)` | `style` 是 `None` 時和現在一樣 | — |

`TTSStyle` 是引擎各自的不可變資料類別的共同基底（只有 `kind` 與 `to_json()`），`tts_service` 與 API 不看內容。

**支援念法的條件**：`STYLE_KIND` 不是 `None`，**而且**有主模板 `prompts/tts/<引擎類型>/style.j2`（§4.4）。缺一個就當成不支援：網頁不顯示念法區塊，TG 不顯示「帶念法」開關。缺模板但有 `STYLE_KIND` 時啟動記一次 WARNING。

#### 4.1.2 VOICEPEAK 的念法（`engines/voicepeak.py`）

- **格式**：`VoicePeakStyle(segments: tuple[VoicePeakSegment, ...])`，每句一個 `VoicePeakSegment(emotions: Mapping[str, float], speed: float, pitch: float, pause: float, volume: float)`，句數與 `sentences` 相同。
- **可調的項目**（§9 第 4 點：情緒與四個區塊參數都做）：

  | 項目 | 範圍 | 預設（不調整） | 刻度 |
  |---|---|---|---|
  | 情緒（每個） | 0–1 | 0 | 0.05 |
  | `speed` 語速 | 0.5–2.0 | `SPEED` 設定（本機 1.0） | 0.05 |
  | `pitch` 音高 | −300–300 | 0 | 10 |
  | `pause` 停頓 | 0.5–2.0 | 1.0 | 0.05 |
  | `volume` 音量 | 0–2.0 | 1.0 | 0.05 |

  範圍與預設從 `GET /v1/voicepeak/voices` 的 `parameters`、`emotion` 讀（只用 `supported_by` 含 `jobs` 的），不寫死；語速的預設改用 `SPEED`，兩條路徑一致。只用區塊這一層，不送 `settings`、`voice_settings`，所以 `pitch` 不會有三層相加超出範圍的問題。
- **控制項**：角色清單多讀 `emotions`；畫面上顯示日文名稱（引擎的原文語言，§9 第 3 點、D9），寫在模組裡的 `_LABELS`。名稱由羅馬拼音推測（使用者指示）：

  | ID | 顯示名 |
  |---|---|
  | `happy` | 喜び |
  | `angry` | 怒り |
  | `sad` | 悲しみ |
  | `teary` | 涙声 |
  | `genki` | 元気 |
  | `sasayaki` | ささやき |
  | `tsukkomi` | ツッコミ |
  | `amayakashi` | 甘やかし |
  | `sekkyou` | 説教 |
  | `ochoushimono` | お調子者 |
  | `speed` | 話速 |
  | `pitch` | ピッチ |
  | `pause` | ポーズ |
  | `volume` | 音量 |

  服務新增、表裡沒有的項目，顯示名用 ID。給 LLM 看的說明**不寫在程式裡**，寫在 `prompts/tts/voicepeak/style.j2`，方便調教。
- **LLM 輸出 schema**：`{"segments": [{"index": 0, "emotions": {"<情緒ID>": number, …}, "speed": number, "pitch": number, "pause": number, "volume": number}, …], "reason": string}`；`emotions` 的鍵依角色固定、每個都必填，所以 LLM 給不出清單外的情緒；每個數值都有 `minimum`／`maximum`；`segments` 的長度等於句數。提示詞要求「沒有理由就給預設值」。
- **解讀**：夾到範圍內、依刻度四捨五入、情緒去掉 0；缺的句子當成全部預設。
- **合成**：所有句子都沒有情緒、`pitch`／`pause`／`volume` 都是預設、`speed` 全部相同時，走簡單合成（照舊，`speed` 用那個值）；否則走細調合成（§4.1.3）。

#### 4.1.3 VOICEPEAK 的細調合成

1. **組區塊**：每句一個區塊；**相鄰而且念法完全相同（情緒與四個參數）的句子併成一個區塊**（減少區塊之間可能的停頓差異）；超過 500 字的區塊再依標點切開，帶同樣的念法。每個區塊都帶 `speed`；`pitch`、`pause`、`volume` 是預設值時不送（省略即 VOICEPEAK 預設）。
2. `POST /v1/voicepeak/jobs`，`{"voice": <角色>, "blocks": [...]}`。
3. 拿到 `job_id` 後每 `JOB_POLL_INTERVAL` 秒（預設 3）查一次狀態；有 `progress` 時回調 `on_progress(jobs_ahead, estimated_remaining_seconds)`，給 TG 更新進度訊息。`progress` 可能是 `null`，要容許。
4. `done` → `GET …/audio`，檢查是 wav（同簡單合成）。
5. 總等待上限 `JOB_TIMEOUT`（預設 600 秒，D5）；超過時拋 `TIMEOUT`，訊息帶 `job_id`，說明「語音服務可能還在處理」。

**重試**：只有 `POST` 之前「連不上」（`UNREACHABLE`）可以重送；`POST` 一旦可能送到（讀取逾時、連線中斷），就是 `OUTCOME_UNKNOWN`，不重送，免得多排一個 job。輪詢本身的單次失敗（連不上、5xx）在總時限內繼續輪詢，連續失敗 5 次才放棄並回 `UPSTREAM`（訊息帶 `job_id`）。

**設定欄位**（`VoicePeakSettings` 新增）：`JOB_TIMEOUT`（預設 600，> 0）、`JOB_POLL_INTERVAL`（預設 3，2–10）。

#### 4.1.4 細調合成的錯誤分類

| 情況 | 類型 |
|---|---|
| `POST` 連不上 | `UNREACHABLE`（重試） |
| `POST` 送出後讀取逾時或中斷 | `OUTCOME_UNKNOWN`（不重試；訊息說明「可能已經排進去了，稍後再試」） |
| `POST` 422 指到 `blocks.*.text`、400 | `REJECTED` |
| `POST` 422 其他（多半是服務升級後情緒清單變了） | `CONFIG`，丟掉角色快取 |
| 輪詢回 404 | `UPSTREAM`（job 不見了，多半是服務重啟），訊息帶 `job_id` |
| `failed`，步驟是 `read_spec`、`patch`、`save`、`verify` | `REJECTED`，訊息帶 `error` |
| `failed`，其他步驟 | `UPSTREAM`，訊息帶 `job_id` 與 `error` 的步驟 |
| 超過 `JOB_TIMEOUT` | `TIMEOUT` |
| 下載音訊 409、內容不是 wav | `UPSTREAM` |

### 4.2 切句 `app/infrastructure/tts/sentences.py`（新，和引擎無關；審查後從 `app/services/tts_sentences.py` 搬來，見 12.5）

把要念的文字切成句子並編號，給提示詞、LLM 的輸出 schema、引擎組區塊共用：

- 在 `。！？!?` 與換行之後切；句末的結尾引號、括號（`」』）)` 等）跟著前一句；連續的標點（`！？`、`……`）不拆開。
- 去掉空白句；只有一句時就是整段。
- 純函式。句子之間的空白（換行、英文句後的空格）切的時候丟掉，引擎組區塊時用 `join_sentences` 補回去（CJK 句末直接接、英文句末補空格、沒有句末標點的補換行），有測試。
- LLM 只回「第幾句用什麼念法」，不回文字，所以不會出現 LLM 改掉原文的問題。

### 4.3 卡片這一層：情境

`BaseHandler` 新增 `tts_context(field_name, index, fields) -> Mapping[str, str]`，預設空的。有 AI 語音按鈕的三個 handler 覆寫，**用欄位名回傳去掉 HTML 的純文字**，依 §3.2（例如口說教練念回答時回 `{"Prompt": …, "Context": …}`）；空的欄位不放。怎麼跟 LLM 解釋這些欄位是筆記類型片段的事（§4.4），handler 不寫任何提示詞文字。

`TTSSource` 多兩個欄位：`note_type: str`（筆記類型名稱，選片段用）、`context: Mapping[str, str]`。`tts_service.source_for` 一併填入。

### 4.4 提示詞的模板結構

```
backend/app/templates/prompts/tts/
├── voicepeak/                           VOICEPEAK 專用
│   ├── style.j2                         主模板：任務、可調參數、各情緒的意思、輸出規則
│   ├── voices/                          角色個性（選擇性）
│   │   ├── frimomen.j2
│   │   ├── maki.j2
│   │   └── kou.j2
│   ├── note/                            （選擇性）VOICEPEAK 對某種筆記要特別說明時才放，蓋過 shared 的同名檔
│   └── language/                        （選擇性）VOICEPEAK 對某種語言要特別說明時才放，蓋過 shared 的同名檔
└── shared/                              各引擎共用
    ├── note/                            筆記類型：情境欄位的意思、念的是題目還是回答、整段一種或逐句換
    │   ├── Expression_Master_Dark.j2
    │   ├── Expression_Micro_Dark.j2
    │   ├── Speaking_Coach_Dark.j2
    │   └── Speaking_Trilingual_Dark.j2
    └── language/                        語言的語氣線索
        └── JA.j2                        第一版只有 VOICEPEAK（日文），只需要這份；EN、ZH 之後接引擎再寫
```

**主模板怎麼挑片段**：Jinja 的 `include` 給一串候選檔，用第一個存在的；都沒有時跳過（`ignore missing`）。

| 片段 | 找的順序 | 都沒有時 |
|---|---|---|
| 筆記類型 | `<引擎>/note/<筆記類型>.j2` → `shared/note/<筆記類型>.j2` | 只用主模板的通用說明 |
| 語言 | `<引擎>/language/<語言>.j2` → `shared/language/<語言>.j2` | 同上 |
| 角色 | `<引擎>/voices/<角色ID>.j2` | 不加角色說明 |

```jinja
{% include ["prompts/tts/voicepeak/note/" ~ note_type ~ ".j2",
            "prompts/tts/shared/note/" ~ note_type ~ ".j2"] ignore missing %}
{% include ["prompts/tts/voicepeak/language/" ~ language ~ ".j2",
            "prompts/tts/shared/language/" ~ language ~ ".j2"] ignore missing %}
{% include "prompts/tts/voicepeak/voices/" ~ voice.id ~ ".j2" ignore missing %}
```

**模板拿到的變數**（`StrictUndefined`，片段裡要用的變數一律由 `tts_style` 傳齊）：

| 變數 | 內容 |
|---|---|
| `engine_type`、`note_type`、`field_name`、`language` | 選片段與分支用。同一種筆記的不同位置（例如口說教練的 `Prompt_Audios` 與 `References`）在片段裡用 `field_name` 分支，不拆檔案 |
| `text`、`sentences` | 原文與編號後的句子 |
| `context` | §4.3 的欄位名 → 文字（沒有的欄位不在裡面，片段用 `context.get("Prompt")`） |
| `voice` | `{id, name}` |
| `controls` | 引擎的 `style_controls(voice)`（VOICEPEAK：這個角色的情緒清單） |

**修改的範圍**（對應「共用提示詞不可波及其他」的原則）：

| 想調整的 | 改哪裡 | 影響 |
|---|---|---|
| VOICEPEAK 的整體念法 | `voicepeak/style.j2` | 只有 VOICEPEAK |
| 某種筆記在所有引擎的情境解讀 | `shared/note/<筆記類型>.j2` | 那種筆記，所有引擎 |
| 某種筆記只在 VOICEPEAK 的念法 | 新增 `voicepeak/note/<筆記類型>.j2`（先複製 shared 那份再改） | 那種筆記，只有 VOICEPEAK |
| 某個角色 | `voicepeak/voices/<角色>.j2` | 只有那個角色 |
| 日文的語氣線索 | `shared/language/JA.j2` | 所有念日文的引擎 |

### 4.5 念法推薦服務 `app/services/tts_style.py`（新）

```python
STYLE_ROUTE = route("tts.style", "AI 語音：念法推薦", capabilities={"llm"})

async def recommend(source: TTSSource, sentences: Sequence[str], voice: TTSVoice) -> StyleRecommendation: ...
```

1. 找到角色的引擎；不支援念法（§4.1.1）時拋 `TTSNotSupportedError`（「這個角色沒有念法可以選」）。
2. 渲染 `prompts/tts/<引擎類型>/style.j2`（§4.4 的變數）。
3. `generate_structured_data(..., response_schema=engine.style_schema(voice, sentences))`。
4. `engine.parse_style(voice, sentences, data)` → 回傳 `StyleRecommendation(style: TTSStyle, reason: str)`。
5. LLM 失敗照 `v2` 的 `LLMServiceError`（帶 `FailureKind` 與錯誤代碼）往外拋，由呼叫端退回「不帶念法」（D6）。

推薦得準不準靠提示詞，不另加內容檢查（`parse_style` 只做格式整理）。

### 4.6 合成服務 `app/services/tts_service.py`

1. `source_for`：多填 `note_type`、`context`。
2. `voice_choice`：不變；`TTSVoice` 帶得到引擎的 `STYLE_KIND` 與 `style_controls`。
3. 新增 `recommend_style(source, voice_id)`：找角色 → 檢查能念這個語言 → 切句 → `tts_style.recommend`。
4. `synthesize(source, voice_id, *, style=None, on_retry=None, on_progress=None)`：`style` 是網頁或 TG 送來的原始資料時，先切句再交給 `engine.check_style` 檢查（不合規格回 422 `TTS_REJECTED`，多半是畫面過時），再交給引擎合成。

### 4.7 API（都在 `/api/v1`、`verify_api_key` 之後）

| 方法與路徑 | 改動 |
|---|---|
| `GET /handlers/{handler}/notes/{note_id}/tts` | 多 `sentences: string[]`；`voices[]` 每個角色多 `style: {kind, controls} \| null`（不支援念法是 `null`） |
| `POST /handlers/{handler}/notes/{note_id}/tts/style`（新） | body `{field_name, index, voice}` → 200 `{style: {kind, …}, reason}`。LLM 失敗回 `v2` 現有的 LLM 錯誤代碼與狀態碼 |
| `POST /handlers/{handler}/notes/{note_id}/tts` | body 多一個選填的 `style: {kind, …}`；沒給時和現在一樣；`kind` 和角色的引擎對不上回 422 |

VOICEPEAK 的 `style` 是 `{"kind": "voicepeak", "segments": [{"emotions": {"tsukkomi": 0.6}, "speed": 1.0, "pitch": 0, "pause": 1.0, "volume": 1.0}, …]}`；網頁送來時四個參數可以省略（＝預設）。`controls` 是 `{"emotions": [{id, label}], "parameters": [{id, label, min, max, default, step}], "emotion_range": {min, max, step}}`。

細調合成最久 `JOB_TIMEOUT`（600 秒）＋輪詢的最後一次，仍在前端 700 秒、nginx 720 秒之內，不用改。

### 4.8 網頁 `TtsAudioDialog`

- 角色選擇下面多一個「念法」區塊，只在選中的角色有 `style` 時出現；依 `style.kind` 挑編輯元件，第一版只有 `VoicePeakStyleEditor`：
  - 一組念法＝這個角色的情緒滑桿（日文名稱，預設 0）＋話速、ピッチ、ポーズ、音量四條滑桿（預設各自的預設值，範圍與刻度照 `controls`）；四個參數放在可展開的「詳細」裡，有不是預設的值時自動展開。
  - 四個參數的滑桿一律是 -100～+100、0 是預設（2026-12-06 依實測回饋補正）：引擎的範圍不對稱（話速、ポーズ 0.5～2.0、預設 1.0；ピッチ −300～+300；音量 0～2.0），照原值顯示時預設位置各不相同、ピッチ 也沒有小數，看起來不一致。換算在後端：預設值兩側各自線性對到引擎範圍的兩端（`to_display`／`from_display`）；`controls.parameters[].display` 給滑桿刻度，`to_json` 給網頁與 TG 的念法、`check_style` 收回來的念法都用這個刻度，摘要顯示帶正負號的整數（`±0`、`+10`）。LLM 的提示詞、結構化輸出與送給 VoicePeakService 的數值仍是引擎原值。
  - 只有一句：一組念法。
  - 多句：每句一列（句子文字＋該句的念法，可以收合）。
- 「✨ AI 推薦」：呼叫 `…/tts/style`，把結果填進滑桿，下面顯示理由。推薦中按鈕停用並顯示「推薦中…」；失敗時顯示原因，滑桿保持原樣。「全部重設」把每條滑桿回到預設。
- 換角色時清掉念法與理由（各角色的情緒不同）。
- 「生成」：有任何滑桿不是預設就帶 `style`；按鈕旁提示「帶念法，約需一分鐘」（P6 實測後由「半分鐘以上」改成一分鐘）（只改了語速、全部句子相同時其實走簡單合成，提示照樣顯示，不另判斷）。
- 其餘（試聽、存進卡片、錯誤處理）不變。

### 4.9 TG

TG 沒有滑桿，所以只做「用推薦的」或「不用」，要細調請到網頁。

1. 選角色的訊息多一排按鈕「🎭 帶念法：關」，按了切成「🎭 帶念法：開」（只改按鈕文字，存在 `_TTSFlow`）。關的時候流程和現在一樣。角色不支援念法時不顯示這排。
2. 開的時候按角色：訊息改成「⏳ 推薦念法中…（弦巻マキ）」→ `recommend_style` → 改成推薦內容（一句時「ツッコミ 0.6、喜び 0.2／話速 1.1、ピッチ +30」，只列不是預設的項目；多句時逐句列出），加上理由；按鈕「▶️ 用這個生成」「➖ 不帶念法生成」「🔄 換角色」「✖️ 取消」。新階段 `TTSPhase.CONFIRM_STYLE`。推薦結果全是預設時直接說「這段照預設念就好」，按鈕同上。
3. 推薦失敗：訊息說明原因，按鈕「➖ 不帶念法生成」「🔁 再推薦一次」「✖️ 取消」。
4. 生成時用 `on_progress` 更新訊息：「⏳ 生成中（前面還有 2 個）…約 40 秒」；最多每 5 秒更新一次，避免撞到 Telegram 的編輯限制。
5. 之後的試聽、存進卡片、換角色、取消都照現在的流程；「🔄 換角色重新生成」回到第 1 步，「帶念法」的開關保留。

## 5. 設計決策（2026-12-06 確認）

### D1 推薦放在「選好角色之後」，不放卡片生成時
念法要依角色決定（各角色的情緒不同），而角色是生成語音時才選；很多參考回答是使用者自己打的、或之後被編輯過、或是舊卡，生成卡片時寫的提示照顧不到。卡片生成時順便寫通用語氣提示列為之後的輔助（§10）。

### D2 推薦由使用者觸發，不自動
網頁按「✨ AI 推薦」、TG 打開「帶念法」才呼叫 LLM。換角色不會自動推薦：每次推薦都是一次 LLM 呼叫，而很多句子不需要情緒，不帶念法的生成也快得多。

### D3 逐句：後端切句、LLM 只回編號
一段文字裡不同句子可以有不同情緒。切句由後端做（§4.2），LLM 只回每句的念法、不回文字；只有一句時自然就是一組。整段一種還是逐句換，由筆記類型片段給傾向（例如外語糾錯「整段同一種就好」、對話卡「語氣轉折時可以換」）。相鄰而且念法相同的句子在合成時併成一個區塊。

### D4 用過的念法不存進卡片
`add_audio` 與卡片 schema 不動。之後要「重念時沿用」再加到 `ReferenceAudioItem`。

### D5 細調合成同步等，上限 600 秒
和簡單合成一樣讓 HTTP 請求等結果，前端 700 秒、nginx 720 秒都不用改。契約建議等 1800 秒是為了涵蓋服務內部重試到底；互動情境等十分鐘已經太久，超過就回 `TIMEOUT`（帶 `job_id`），請使用者稍後再試。不做背景 job 與前端輪詢：多一套狀態，而卡片的句子短，正常半分鐘左右完成。

### D6 推薦失敗退回「不帶念法」
LLM 出錯不擋住語音：網頁滑桿保持原樣、可以直接生成；TG 提供「不帶念法生成」。

### D7 引擎為主模板，筆記類型、語言、角色是片段
不同引擎要 LLM 產出的東西形式不同（情緒強度、自然語言指示、文字標記），任務描述、輸出格式與調教都跟著引擎走，所以主模板與輸出 schema 屬於引擎。筆記類型的情境解讀與語言的語氣線索和引擎無關，放 `shared/` 共用，引擎需要不同說法時在自己的目錄放同名檔覆蓋（§4.4）。筆記類型片段以筆記類型命名（不是 handler），和卡片生成的 `prompts/anki/<筆記類型>.j2` 一致。

### D8 念法是引擎自訂的格式
`tts_service`、`tts_style`、API 都只傳遞，不認得情緒。之後接別的引擎，只要那個引擎實作 §4.1.1、寫自己的主模板與畫面元件。

### D9 畫面上的名稱用引擎的原文語言，給 LLM 的說明寫在模板
畫面顯示引擎原文語言的名稱，不翻成中文（使用者決定，2026-12-06）：VOICEPEAK 是日文，情緒名由羅馬拼音推測（`tsukkomi` → ツッコミ），參數用 VOICEPEAK 畫面上的叫法（話速、ピッチ、ポーズ、音量），寫在引擎的 `_LABELS`（§4.1.2 的表）；表裡沒有的項目顯示 ID。給 LLM 的說明要常調整，放 `voicepeak/style.j2`，改起來不用動程式。

### D10 路由鍵 `tts.style` 預設用文字全域
沒設定時和其他文字功能一樣走 `.env` 的預設模型；要省錢可以在 `/setconfig` 指定便宜的模型。

## 6. 測試

- 引擎：`VoicePeakStyle` 的建立檢查；`style_schema` 的鍵等於角色情緒、四個參數的範圍取自服務、`segments` 長度等於句數；`parse_style` 的格式整理（夾值、各自的刻度、情緒去 0、缺的句子）；`check_style` 拒絕清單外的情緒、超出範圍、句數不對、`kind` 不對，省略的參數補預設；角色清單讀出情緒與參數範圍、日文名稱、表裡沒有的項目用 ID；走哪條路徑（全預設、只改語速且全部相同 → 簡單合成；其他 → jobs）；jobs（假服務 `httpx.MockTransport`）：組區塊（相鄰念法相同合併、超過 500 字切開、預設參數不送）、輪詢到 `done` 下載 wav、`progress` 為 `null`、`on_progress` 的參數；§4.1.4 每一列的類型；`POST` 送出後逾時不重送；輪詢連續失敗的上限；超過 `JOB_TIMEOUT`。
- 切句：日文句號、問號、驚嘆號、換行、結尾引號、連續標點、只有一句、空白；串接回原文。
- 卡片：四種筆記類型每個位置的 `tts_context`，空欄位不出現。
- 模板：每種筆記類型 × 位置都渲染得出來（`StrictUndefined` 不報錯）；片段的挑選順序（引擎覆寫 → shared → 沒有）；缺主模板的引擎當成不支援念法。
- 推薦服務：用假的 LLM 客戶端，檢查送出的 schema 與提示詞裡有對的片段；LLM 失敗原樣往外拋；不支援念法的角色。不打真的模型。
- 合成服務與 API：`GET …/tts` 的 `sentences` 與 `style`；`POST …/tts/style` 成功與每種錯誤；`POST …/tts` 帶不合規格的念法回 422；不帶 `style` 時對 VoicePeakService 的請求與現在逐字相同。
- TG：開關切換、推薦成功／全是預設／失敗三種畫面、只列出非預設的項目、`CONFIRM_STYLE` 的每個按鈕、舊按鈕過期、進度訊息的節流。
- 網頁：念法區塊只在有 `style` 的角色出現、一句與多句的畫面、「詳細」有非預設值時自動展開、推薦填值與理由、換角色清空、「全部重設」、全是預設時不送 `style`。
- 不呼叫真的 VoicePeakService 與 LLM；實機驗證另外做（§8 P6），不寫進真的卡片，除非你同意。

## 7. 之後的引擎要支援念法時

1. 引擎類別實作 §4.1.1：`STYLE_KIND`、`style_controls`、`style_schema`、`parse_style`、`check_style`，`synthesize` 處理 `style`。
2. 寫 `prompts/tts/<引擎類型>/style.j2`；需要時在 `<引擎類型>/note/`、`<引擎類型>/language/` 放覆寫，或補 `shared/language/<語言>.j2`。
3. 網頁加這個 `kind` 的編輯元件（例如文字指示型的引擎是一個文字框）。

卡片、`tts_service`、`tts_style`、API、TG 都不用改。

## 8. 實作階段

照「每階段只 commit，全部做完再總結審查」。

| 階段 | 內容 | 驗收 |
|---|---|---|
| **P1 引擎層** | 念法介面（§4.1.1）；VOICEPEAK 的念法格式、情緒清單、細調合成；設定欄位；本機 `.env`（先備份）與 `.env.example` | 單元測試；ruff |
| **P2 切句、情境與推薦服務** | `tts_sentences`；四種筆記類型的 `tts_context`；`tts_style`、路由鍵；模板（`voicepeak/style.j2`、四份 `shared/note/`、`shared/language/JA.j2`、三份角色）；`tts_service` 的 `recommend_style` 與 `synthesize(style=…)` | 單元測試 |
| **P3 API** | `GET …/tts` 的 `sentences` 與 `style`、`POST …/tts/style`、`POST …/tts` 的 `style` | 單元測試 |
| **P4 網頁** | `TtsAudioDialog` 的念法區塊、`VoicePeakStyleEditor`、API client、型別 | vitest、型別檢查、瀏覽器實際操作到「生成」前 |
| **P5 TG** | 「帶念法」開關、`CONFIRM_STYLE`、進度訊息 | 單元測試 |
| **P6 驗證與審查** | 對 VoicePeakService 實際送一個多句、多情緒的 job（不寫進卡片）；拿每種筆記類型幾張真卡片的文字實際請 LLM 推薦，結果貼進本文件給你看、調提示詞；`/multi-review`；修正；合回 `v2` | 審查沒有 Critical；全部測試通過 |

## 9. 已決定

2026-12-06，使用者決定：

1. D1～D10 照建議。
2. TG 一起做（P5）。
3. 情緒等名稱用引擎的原文語言（這次是日文），不翻成中文；由羅馬拼音推測日文（`tsukkomi` → ツッコミ），見 D9 與 §4.1.2。
4. 語速、音高、停頓、音量一起做：LLM 推薦、網頁可以調、TG 顯示，見 §4.1.2。

## 10. 之後再說

- **讀音與重音校正（另開計畫）**：VOICEPEAK 的讀音修正（`readings`）、重音高低（`accent`）、逐音節語調（`intonation`）要先送 `analyze_only` 取得斷詞與音節編號，再請 LLM 指定，最後才合成，流程是三步。它的本質是「校正發音」而不是「判斷語氣」，自己一個路由鍵、自己一套模板；而且 LLM 對日文重音高低不可靠，要先評估準確度，可能需要搭配重音辭典。
- **卡片生成時寫語氣提示**：生成卡片的 LLM 本來就知道完整情境，可以在參考回答旁邊寫一個不分角色的語氣（例如「吐槽」「安慰」），推薦時當參考。要改生成用的提示詞與卡片 schema；改共用範本時其他遊戲要逐字維持原樣。
- **存下用過的念法**（D4）、**一次推薦整張卡的所有位置**。

## 11. 風險與未知

| # | 風險 | 對策 |
|---|---|---|
| R1 | 細調合成依賴 VM 上的 GUI，環境問題（解析度、Caps Lock、console 視窗）會讓 job 一直失敗 | 失敗訊息帶 `job_id` 與步驟；不帶念法的簡單合成不受影響，可以退回 |
| R2 | 細調 job 一次一個，連續生成時排隊很久 | TG 顯示前面還有幾個與估計秒數；網頁提示「約需一分鐘」；超過 600 秒回 `TIMEOUT` |
| R3 | VOICEPEAK 升級後情緒清單變了 | 角色清單是從服務取的；`POST` 回 422 時丟掉快取並回「請重新選擇角色」；表裡沒有的新情緒顯示 ID；模板裡還沒寫說明時 LLM 只看得到名稱，推薦仍可用，之後補說明即可 |
| R4 | LLM 推薦得不準（太常給情緒、強度太重） | 靠模板調整（P6 用真卡片試），可以只改某種筆記或某個角色的片段；網頁可以微調、TG 可以選不帶念法；路由鍵可以換模型 |
| R5 | 放棄等待（`TIMEOUT`）後 job 仍在服務上跑完 | 只是浪費一次合成，不影響正確性；訊息請使用者稍後再試 |
| R6 | 一句一個區塊時，區塊之間的停頓和整段一起念不同 | 相鄰而且念法相同的句子併成一個區塊；P6 實際聽多句、多情緒的結果，不自然時再調（例如區塊的 `pause` 或 `start`） |
| R7 | 切句規則對某些文字切得不好（例如引號裡有句號） | 切句有獨立測試；P6 用真卡片檢查；切錯的後果只是情緒的範圍不準，文字本身不受影響 |

## 12. 實作紀錄（2026-12-06）

分支 `feat/tts-emotion`（從 `v2` 的 `8a8ed1f` 開出）。

| 階段 | commit | 內容 |
|---|---|---|
| P1 | `52223a9` | 引擎層念法介面、VOICEPEAK 細調 job、設定欄位 |
| P2 | `f5bbf43` | 切句、四種筆記類型的情境、`tts_style`、模板 |
| P3 | `0d09bdd` | API |
| P4 | `11b9a59` | 網頁念法編輯區 |
| P5 | `5a0d78d` | TG「🎭 帶念法」 |
| P6 | （本次） | 實測、提示詞調整、切句修正 |

### 12.1 和計畫不同或計畫沒寫到的地方

- **TG 多一個階段 `RECOMMENDING`**：等 LLM 推薦時的階段，連點時回「正在處理」，和 `GENERATING` 一樣防止重複送出。
- **TG 的按鈕**：「➖ 不帶念法生成」是 `plain:<角色>`，「▶️ 用這個生成」是 `go`。沒帶念法的「🔁 重試」從 `v:<角色>` 改成 `plain:<角色>`，因為開著帶念法時按 `v` 會重新推薦；帶念法的生成失敗時流程回到 `CONFIRM_STYLE`，「🔁 重試」沿用同一個念法（`go`），另外給「➖ 不帶念法生成」。推薦失敗時除了計畫寫的三個按鈕，也給「🔄 換角色」。
- **TG 判斷角色有沒有念法**用 `tts_service.offers_style`，只看引擎種類、不向服務要控制項，角色清單和以前一樣快；控制項讀不到的角色在推薦時才失敗（訊息說明原因，可以不帶念法生成）。
- **TG 的流程狀態一併存筆記類型與情境**（`note_type`、`context`），推薦時提示詞拿得到；部署前留下的舊狀態（角色只有三個欄位）照樣讀得回來。
- **`StyleRecommendation` 加 `summary`**（逐句摘要，引擎自己的用語），TG 顯示與 log 共用。
- **切句**：英文的「.」只在後面接空白或文字結尾時才算句尾（`3.5` 不切）；P6 另外加了「沒有文字或數字的片段（表情符號、單獨的 `…`）併進前一句」，見 12.3。
- **VOICEPEAK 細調 job 失敗在 `read_spec`、`patch`、`save`、`verify`**：分類照契約仍是 `REJECTED`（不自動重試），但訊息從「念不了這樣的設定」改成「帶念法合成失敗：…；可以改成不帶念法生成」，見 12.4。
- **網頁的提示**從「約需半分鐘以上」改成「約需一分鐘」（12.4 的實測）。

### 12.2 真卡片的推薦（P6）

做法：從 Anki 讀各筆記類型最近的卡片（只讀，不寫入），用真的 VoicePeakService 取角色控制項，請 LLM 推薦；角色輪流用三位。模型用 LLM 服務的 `google:gemini-3.5-flash` 與 `anthropic:claude-sonnet-5-5`（effort `low`）比較。腳本放在 scratchpad，沒有進版控。

第一輪（調整提示詞之前）看到的問題：

1. 「お疲れ様でした！😵‍💫」的表情符號被切成獨立一句，VOICEPEAK 單獨念不出來。
2. 幾乎每句都順手加「ピッチ +10」，聽不出差別。
3. 口說教練卡的題目常常只是主題（「開発で何を重視するかの判断軸」），卻被加上「元気 0.2」。
4. 面試回答（說明自己的信念）被加上マキ的「説教」。
5. 客套的道歉（「すみません、急かしてしまって…」）被加上「悲しみ 0.25」。

對應的調整：

| 問題 | 改了哪裡 | 影響範圍 |
|---|---|---|
| 1 | `split_sentences`（當時在 `tts_sentences`）：沒有文字或數字的片段併進前一句 | 網頁、TG 的句子 |
| 2 | `voicepeak/style.j2` 原則 4：「音高要動就至少 ±20、語速至少差 0.05，否則留預設；不要每句都順手加一點音高」 | 只有 VOICEPEAK |
| 3 | `shared/note/Speaking_Coach_Dark.j2` 題目的說明：「只是主題或名詞片語時平穩、清楚，不加情緒」 | 只有念法推薦（所有引擎） |
| 4 | `voicepeak/voices/maki.j2`：`sekkyou` 是對別人說教，說明自己的想法或信念時不要用 | 只有マキ |
| 5 | `shared/language/JA.j2`：客套的道歉是禮貌不是難過，放慢、放柔就好 | 只有念法推薦（所有念日文的引擎） |

調整後的第二輪：

| 筆記類型／位置 | 角色 | 文字（切好的句子） | 模型 | 推薦（逐句） | 理由 | 秒 |
|---|---|---|---|---|---|---|
| Expression_Master_Dark／Answer_Audios | 弦巻マキ | 0. 一緒ですね！<br>1. どんな風に過ごすのが好きですか？<br>2. 列に並んででも、できるだけたくさんアトラクションに乗るタイプですか？ | Gemini 3.5 Flash | 0. 喜び 0.4／話速 1.05、ピッチ +20<br>1. 喜び 0.3／ピッチ +10<br>2. 喜び 0.2 | 對方提到也是跟別人去，發現共通點後感到親切與開心，並興致勃勃地詢問對方的遊玩風格。整體語氣親切、明亮且充滿好奇心。 | 6.8 |
| 〃 | 〃 | 〃 | Sonnet 5.5（low） | 0. 喜び 0.45<br>1. 喜び 0.25<br>2. 喜び 0.25／話速 0.95 | 對方說兩次都和家人去，學習者親切地回應「一緒ですね！」再友善地問對方喜好。整體是輕鬆好奇的提問，第0句稍微開心，後兩句保持自然，不吐槽、不說教。 | 9.2 |
| Expression_Master_Dark／Answer_Audios | 水奈瀬コウ | 0. お疲れ様でした！😵‍💫<br>1. 吹雪の中での移動は大変だったと思いますが、函館で何か美味しいものを食べたり、楽しい思い出はできましたか？ | Gemini 3.5 Flash | 0. 元気 0.2、喜び 0.1、悲しみ 0.1／話速 0.95、ピッチ +20<br>1. 元気 0.3、喜び 0.3／話速 0.95、ピッチ +20 | 聽到對方在暴風雪中帶小孩移動的辛苦經歷，第一句先表達同理與慰勞（語氣關切略帶溫和感），第二句前半段體諒艱辛、後半段親切關心是否有美食或美好回憶，語氣轉為溫暖爽朗。 | 5.3 |
| 〃 | 〃 | 〃 | Sonnet 5.5（low） | 0. 悲しみ 0.15、喜び 0.1／話速 0.95<br>1. 喜び 0.3、元気 0.1／話速 0.95 | 對方說因為雪牆和暴風雪，帶孩子走路很可憐。學習者以體貼慰勞開場，之後轉為關心地詢問是否有開心的回憶。整體語氣柔和有禮，語速稍慢，第二句帶一點輕快的期待。 | 4.4 |
| Expression_Micro_Dark／Phrase_Audios | フリモメン | 0. アトラクションに乗る | Gemini 3.5 Flash | 0. 預設 | 這是標準的短語動詞學習片語（搭乘遊樂設施），語氣維持中立客觀、清晰自然即可，無須疊加特殊情緒。 | 4.8 |
| 〃 | 〃 | 〃 | Sonnet 5.5（low） | 0. 話速 0.95 | 這是中性的短語「アトラクションに乗る」，不帶特別情緒。作為學習示範，情緒全部為 0，語速略慢以便清楚聽辨和跟讀，其餘維持預設。 | 3.6 |
| Expression_Micro_Dark／Phrase_Audios | 弦巻マキ | 0. 列に並んででも | Gemini 3.5 Flash | 0. 喜び 0.2／ピッチ +10 | 這是在輕鬆聊天詢問去遊樂園玩耍的習慣，語氣自然且稍微帶點親切愉快的感覺，因此稍微加入輕微的 happy 情緒，保持清晰自然的發音。 | 5.3 |
| 〃 | 〃 | 〃 | Sonnet 5.5（low） | 0. 喜び 0.15 | 這是詢問對方玩遊樂園時是否願意排隊的友善提問片語，沒有強烈情緒，以清楚、自然的語氣示範，略帶親切的輕快感，參數維持預設。 | 3.8 |
| Speaking_Coach_Dark／Prompt_Audios | 水奈瀬コウ | 0. 開発で何を重視するかの判断軸 | Gemini 3.5 Flash | 0. 預設 | 此句為主題名詞片語，並非對話中的實際發言，因此採用平穩、清楚且無附加情緒的預設語調朗讀。 | 4.3 |
| 〃 | 〃 | 〃 | Sonnet 5.5（low） | 0. 預設 | 這是一個名詞片語式的題目（開發時重視什麼的判斷軸），不是對話句，所以像念題目一樣平穩清楚，不加情緒，參數用預設。 | 3.3 |
| Speaking_Coach_Dark／Prompt_Audios | フリモメン | 0. 入社後に取り組みたいこと（配属希望や貢献アイデア） | Gemini 3.5 Flash | 0. 預設 | 這是一道面試主題的題目片語，非對話句子，因此以平穩、清晰且不帶情緒的方式朗讀，適合學習者聆聽與跟讀。 | 4.8 |
| 〃 | 〃 | 〃 | Sonnet 5.5（low） | 0. 預設 | 這是主題式的題目，是名詞片語而非對話句，所以像念題目一樣平穩清楚，不加情緒，參數維持預設。 | 2.9 |
| Speaking_Coach_Dark／References | 弦巻マキ | 0. 私が開発において最も重視する判断軸は、『安定性と品質』です。<br>1. 理由は、御社のような宿泊予約システムでは、データの連携ミスが『オーバーブッキング（超賣）』といった顧客の致命的な損失に直結するからです。<br>2. 外部連携では通信エラーがつきものです。<br>3. そのため、リトライ処理を徹底して、『絶対にデータを取りこぼさない設計』を最優先します。<br>4. もし納期が厳しい状況になっても、この『安定性』を妥協してスピードを上げることは絶対にしない、というのが私のエンジニアとしての信念です。 | Gemini 3.5 Flash | 0. 喜び 0.15／ピッチ +20、音量 1.05<br>1. ポーズ 1.05<br>2. 預設<br>3. 喜び 0.1／ピッチ +20、音量 1.05<br>4. 喜び 0.15／話速 0.95、ピッチ +20、音量 1.1 | 這是一段面試或工作簡報中闡述個人開發理念的專業回答。語氣需要展現自信、邏輯清晰且堅定，適合稍微提高音高與音量來強調核心信念與對品質的堅持。 | 6.3 |
| 〃 | 〃 | 〃 | Sonnet 5.5（low） | 0. 喜び 0.2<br>1. 話速 0.95<br>2. 話速 0.95<br>3. 喜び 0.1／話速 0.95<br>4. 喜び 0.2／話速 0.9 | 這是面試風格的回答，說話者陳述自己的判斷軸與信念，語氣穩重有禮、清楚。不使用說教與吐槽，只在最後一句表達信念時略放慢並加一點點開朗感，其餘維持預設。 | 4.9 |
| Speaking_Coach_Dark／References | 水奈瀬コウ | 0. 台湾出身の強みを活かして、台湾市場の開拓と、御社がまだ連携していない台湾で有名な『予約サイト』や現地の『ホテル管理システム』とのAPI連携の開発で貢献したいと考えています。 | Gemini 3.5 Flash | 0. 元気 0.35、喜び 0.15／話速 0.95、ピッチ +20 | 這是求職面接中回答入社後想發揮的長處與具體貢獻，語氣需展現專業、自信與積極熱情。設定適度的 genki 與微幅升高的音高，語速保持清晰適中以利學習者模仿。 | 5.1 |
| 〃 | 〃 | 〃 | Sonnet 5.5（low） | 0. 元気 0.25、喜び 0.1／話速 0.95、ポーズ 1.1 | 這是面試中回答「入社後想做的事」的參考回答，語氣要穩重有禮、帶一點自信與熱忱。句子很長且含專有名詞，所以語速略慢、逗號停頓稍長，方便學習者跟讀。 | 3.1 |
| Speaking_Trilingual_Dark／References_JA | フリモメン | 0. すみません、急かしてしまって…。<br>1. お手数おかけします。 | Gemini 3.5 Flash | 0. 悲しみ 0.15／話速 0.95、ピッチ -20<br>1. 預設 | 入職第二天對幫忙處理的人事表達抱歉與感謝，語氣客氣有禮且帶有微欠意。第一句帶著不好意思的猶豫放慢語速，第二句則以穩重的禮貌語氣表達感謝。 | 7.5 |
| 〃 | 〃 | 〃 | Sonnet 5.5（low） | 0. 話速 0.95、ポーズ 1.2、音量 0.95<br>1. 話速 0.95、音量 0.95 | 入職第二天向不太熟的人事道歉，是客套且帶歉意的禮貌表達，不是難過。兩句都放慢、放柔，音量略小，第一句「…」稍留停頓，情緒維持零。 | 4.2 |
| Speaking_Trilingual_Dark／References_JA | 弦巻マキ | 0. お世話になっております。<br>1. 面接の時はありがとうございました。<br>2. 失礼ですが、林さんでよろしかったでしょうか。 | Gemini 3.5 Flash | 0. 喜び 0.15／ピッチ +10<br>1. 喜び 0.2／ピッチ +20<br>2. 喜び 0.1／話速 0.95 | 第一天入職遇到面試的人事，表達客氣禮貌與感謝，並委婉確認對方姓氏。整體語氣需保持專業、有禮且帶著微微的親切笑意。 | 8.5 |
| 〃 | 〃 | 〃 | Sonnet 5.5（low） | 0. 喜び 0.2／話速 0.95<br>1. 喜び 0.25／話速 0.95<br>2. 喜び 0.1／話速 0.9、ポーズ 1.1 | 入職第一天遇到面試過自己的人事，禮貌打招呼並確認名字。整體用穩重有禮、略帶親切的語氣，語速稍慢以利跟讀；前兩句只加少量開朗感，第三句確認名字時放柔放慢。 | 4.0 |

觀察：

- 題目型的主題四次都回「預設」，表情符號併進前一句，客套道歉不再用難過的情緒（Sonnet 改用放慢、放柔、音量略小）。
- Sonnet（low）比較守原則：沒有聽不出差別的音高微調，情緒合計多在 0.1～0.45。Gemini Flash 仍偶爾加「ピッチ +10」，其他大致合理。
- 一次推薦 3～10 秒。
- 建議 `/setconfig` 把 `tts.style` 指定為 Sonnet 5.5（low）；沒指定時用文字全域的模型（D10）。

### 12.3 切句的修正

```text
「お疲れ様でした！😵‍💫\n吹雪の中、大変でしたね。」 → ["お疲れ様でした！😵‍💫", "吹雪の中、大変でしたね。"]
「🎉\nおめでとう！」 → ["🎉おめでとう！"]
「……\nそうですか。」 → ["……そうですか。"]
```

只有符號的整段文字（「👍」）仍是一句，交給引擎處理（和不帶念法時一樣）。

### 12.4 VoicePeakService 實際的細調 job

對 `http://192.168.50.174:8000` 送了兩段第二輪的推薦（Sonnet 的マキ 3 句、フリモメン 2 句），也各用簡單合成念一次對照，音檔存在 scratchpad，沒有寫進卡片。

- 第一次送出時，マキ那段在服務端失敗：

  ```text
  [save] ExportError: [save] TimeoutError: 按了 3 次 Ctrl+S，draft.vpp 都沒有被覆寫，也沒有看到存檔對話框（共嘗試 4 次，各次失敗的步驟：save、save、save、save）
  ```

  這是服務那台 VM 上 GUI 存檔的問題，不是念法本身；同一時間簡單合成正常（3.1 秒）。重送一次就成功了。契約把 `save` 算成請求的問題，所以後端分類成 `REJECTED`、不自動重試（服務內部已經試了 4 次），但訊息改成不歸咎於念法，並提示可以不帶念法生成。服務端的分類要不要改，留給 VoicePeakService。
- 第二次兩段都成功。フリモメン 2 句的 job 約 69 秒（簡單合成 2.7 秒）；マキ那段的秒數沒記到。進度回報是「前面還有 0 個，約 11 → 3 秒」逐步減少，TG 的進度訊息格式可以直接用。
- 一個帶念法的 job 約一分鐘，比計畫估的「半分鐘以上」久，網頁提示改成「約需一分鐘」。最壞情況 600 秒 job 上限加送出、輪詢、下載約 660 秒，加上轉 mp3 仍在前端 700 秒、nginx 720 秒之內；job 逾時是 `TIMEOUT`，不會再重試（12.5 加了下載重試之後，重試政策的總時限是 690 秒，留 10 秒給轉 mp3）。

聽音檔（帶念法／不帶念法對照）之後再決定角色片段（`voicepeak/voices/*.j2`）要不要調，這部分還沒做。

### 12.5 審查後的修正

P1–P6 做完後跑了多面向審查（/multi-review），修正其中 Important 的 1–9 項：

| # | 問題 | 修正 |
|---|---|---|
| 1 | 同一個區塊裡的句子直接 `"".join`，換行與英文句後的空格不見，「A: おはよう」「B: 元気」兩行被念成一句 | 切句模組搬到 `app/infrastructure/tts/sentences.py`，新增 `join_sentences` 依句末補回分隔（日文裡的半形 `!` `?` 不補空格）；在換行處結束的句子一定是區塊的最後一句，區塊文字不會有換行（契約沒有說可以，VOICEPEAK 的編輯畫面會把換行當成新區塊） |
| 2 | LLM 回的念法完全沒有可用的逐句內容時，被默默補成全部預設 | `parse_style` 對「沒有任何一句」拋 `ValueError`，推薦服務轉成 `LLMGenerationError`（請再試一次）；只缺部分句子時補預設並記 warning，列出缺哪幾句 |
| 3 | 用戶端送來的念法超出範圍時，訊息沒說是哪一句 | 檢查的訊息帶「第 N 句的…」，422 的訊息提示重新整理或重新推薦 |
| 4 | job 回了契約沒有的狀態時會一直輪詢到逾時 | 不認得的狀態記 error，回 `UPSTREAM` |
| 5 | 已經花了一分鐘的 job，下載音檔一次連線失敗就整個白做 | 下載最多取 2 次（404、409 不重取）；重試政策的總時限算進去；下載逾時從 30 秒改成 10 秒，預設的總時限是 690 秒，留 10 秒給轉 mp3 |
| 6 | TG 推薦或生成到一半，流程被新的取代或過期時，失敗與成功都可能改寫到別人的畫面或什麼都不說 | 這兩種情況都改寫成「已經過期或被新的取代」，不動目前的流程 |
| 7 | 提示詞模板壞了時，TG 只記一行、還提供「再推薦」 | 記下完整堆疊，畫面說明已記錄，不提供再推薦 |
| 8 | 帶念法生成失敗後只能重試或不帶念法 | 多一個「🔄 重新推薦」；帶念法逾時或設定錯誤不提供立刻重試 |
| 9 | 在念法確認畫面按其他角色沒有反應 | `PICK` 與 `CONFIRM_STYLE` 都能選角色，選了就丟掉舊的念法 |

另外依註解審查修正了引擎、TG 流程、API 說明、`.env.example` 與測試模組的說明；角色片段的註解改成「待實際聽帶念法的音檔後評估（12.4）」。補了對應的測試（下載重試、不認得的狀態、`[save]` 逾時、送出後沒有 job_id、推薦中連點、流程被取代、模板壞掉等）。

第二輪審查（/code-review）再修：區塊文字不放換行（見上表第 1 項）、總時限留時間給轉 mp3（第 5 項）、日文的半形 `!` `?` 不補空格、job 狀態不是字串時照樣回 `UPSTREAM`、TG 改寫過期流程的訊息失敗時不再丟出例外。前端註解說轉 mp3 最多 90 秒（簡單合成也一樣），極端情況仍可能超過前端的 700 秒；要完全涵蓋得一起調前端與 nginx 的逾時，這次沒動。
