# FEAT — AI 語音：卡面的「AI 語音」按鈕接上 VoicePeakService，並留好接其他語言引擎的架構

| 欄位 | 內容 |
|---|---|
| **創建日期** | 2026-12-02 |
| **性質** | 新增機能設計 + 實作工作項 |
| **狀態** | 🚧 P1～P5 完成、審查意見全部修正（2026-12-03），待合回 `main` 與上線 |
| **分支** | `feat/tts-voicepeak`（從 `origin/main` `5250610` 開），做完合回 `main` |
| **程式碼基準** | `origin/main` `5250610`（PR #80 頭像搬出版控之後） |
| **範圍** | 後端：TTS 引擎層、VoicePeak 引擎、卡片「這個位置念什麼」、合成到暫存區、API；TG 的 `ttsaudio` 流程；網頁攔截 `ttsaudio` 與生成對話框；清掉舊的 `voicepeak_runner` |
| **不做** | 英文、中文的引擎（只留好架構，§7）；VOICEPEAK 的情緒與細調 job（§5 D6）；收費或用量限制；三語卡題目（`Prompt_Audios`）的 TTS（卡面沒有按鈕） |
| **和 `v2` 的關係** | 不依賴 `v2`。`v2` 的對外請求統一（`outbound_requests_unify_FEAT_2026-12-01.md`）有共用的 `call()` 與八種 `FailureKind`；這裡先自帶一個小的重試層，錯誤類型的名字和值照抄那八種（§4.4），`v2` 合回 `main` 時再把 TTS 換成共用層，衝突到時候處理。**2026-12-05 已在 `v2` 換成共用層**（`main` 合進 `v2` 之後，§11.5） |
| **關聯** | VoicePeakService 的契約 `VoicePeakService/voicepeak_service/docs/design/api_reference.md`；呼叫端範例 `voicepeak_client_example/example_app/voicepeak.py`；`media_upload_FEAT_2026-10-20.md`（暫存區）；`card_face_deep_links_web_FEAT_2026-11-29.md`（網頁攔截） |

---

## 1. 問題與動機

卡面早就有「AI 語音」按鈕（`ttsaudio` 深連結），但點了只會回「🚧 AI 語音生成尚未開放。」（`bot/handlers/commands.py:285-288`）；網頁也還是開 TG。

能念的服務已經做好了：VoicePeakService 跑在 `192.168.50.174:8000`，有三個日文角色（フリモメン、弦巻マキ、水奈瀬コウ），`POST /v1/audio/speech` 同步回 wav。後端裡的 `infrastructure/voice/voicepeak_runner.py` 是更早「在本機跑 VOICEPEAK 命令列」的寫法，沒有任何地方呼叫，後端在 NAS 的容器裡也跑不了 VOICEPEAK。

英文、中文之後會由別的外部服務負責，所以這次要把架構做成「加一個引擎檔案就能多一種語言」。

## 2. 目標與非目標

**目標**

1. TG 與網頁點「AI 語音」：選角色 → 生成 → 試聽 → 存進卡片（或重新生成、取消）。
2. 存進卡片沿用現有的 `add_audio`，說話者寫角色名，有同名頭像就帶頭像。
3. 引擎可插拔：引擎放在 `app/infrastructure/tts/engines/`，檔名就是類型；設定 `TTS_ENGINES__<ID>__<欄位>`；角色依「這段文字的語言」篩選。
4. 錯誤分清楚：服務沒開、等太久、這段文字念不了、設定有誤，各有各的訊息與錯誤代碼。

**非目標**：見表頭「不做」。

## 3. 現況

### 3.1 卡面按鈕與要念的文字

| 卡 | 放音檔的欄位 | 按鈕位置 | 要念的文字 | 語言 |
|---|---|---|---|---|
| 表達母卡 `Expression_Master_Dark` | `Answer_Audios` | `back.html:132`，在 `Reorganized_Expression` 框裡，只有還沒有音檔時才顯示 | `Reorganized_Expression`（§5 D5） | 筆記上沒記（§5 D4） |
| 表達子卡 `Expression_Micro_Dark` | `Phrase_Audios` | `back.html:117`，同上 | `Target_Phrase` | 同上 |
| 口說教練 `Speaking_Coach_Dark` | `Prompt_Audios` | `front.html:166` | `Prompt` | `Target_Language`（BCP-47，`ja-JP` 等） |
| 口說教練 | `References` 第 i 筆 | `back.html:257` | `References[i].content` | 同上 |
| 三語卡 `Speaking_Trilingual_Dark` | `References_ZH/JA/EN` 第 i 筆 | `back.html:356` | `References_XX[i].content` | 欄位後綴（`trilingual_lang.py`） |

深連結的格式是 `ttsaudio-{field}-{index}-{Card_ID}`，表達卡的 index 一律是 `none`（`schemas/tg/deep_link.py:66-75`，`TTSAudioAction`）。

### 3.2 可以重用的

- **暫存區**：`MediaService.upload("audio", data)` → `web_audio_…` 檔名，24 小時；網頁存檔時 `committed_media` 才寫進 Anki，失敗會撤回（`media_service.py`、`media_commit.py`）。
- **`add_audio`**：三個 handler 都有，參數 `field_name`、`index`、`audio`、`speaker`、`avatar`（`shared/speaking_actions.py:102-152`）。表達卡的 handler 會忽略 `speaker`、`avatar`。
- **頭像**：`avatar_service` 讀 `AVATARS_DIR`（PR #80），檔名去掉副檔名就是說話者名。
- **TG 的進度訊息**：`voice.py` 的「⏳ …」再 `edit_text`；連點靠 `SimpleEventIsolation` 加狀態檢查。
- **巢狀設定**：pydantic-settings 的 `env_nested_delimiter="__"`；`LLM_ENDPOINTS` 用 `dict[str, Any] | Any` 收原始值，壞掉的一組不讓 `Settings()` 失敗（`config.py:150-157`、`558-561`，驗證在 `llm/endpoints.py`）。

### 3.3 VoicePeakService 的契約（重點）

| 項目 | 內容 |
|---|---|
| 簡單合成 | `POST /v1/audio/speech`，`{input, voice, speed}`，回 `audio/wav`（PCM 單聲道 16-bit 48 kHz）。140 字約 10 秒 |
| 角色清單 | `GET /v1/voicepeak/voices`，`{voices:[{id, name, name_en, emotions}], parameters, limits}`；只有服務升級才會變，可以快取 |
| 排隊 | CLI 不能並行，同時送的請求排隊等，不拒絕；逾時要涵蓋排隊 |
| 重試 | 服務每段失敗已在內部重試 3 次；契約 §2.6 建議呼叫端**關掉自動重試** |
| 錯誤 | 400 念不了（切不出 ≤140 字的段落、沒有可發音的字）；422 欄位不合法；500 合成失敗；`detail` 不保證格式，不能比對字串 |
| 認證 | 無，只在內網 |

## 4. 架構

```
TG handler ─┐                         ┌─ engines/voicepeak.py ── VoicePeakService
            ├─ tts_service ─ registry ┤
網頁 API ───┘   │                      └─ engines/<之後的引擎>.py
               ├─ handler.TTS_SOURCE.resolve(field_name, index, fields) → TTSSource(文字, 語言)
               └─ MediaService.stage_as_mp3（轉 mp3、放暫存區）
```

### 4.1 引擎層 `app/infrastructure/tts/`

| 檔案 | 內容 |
|---|---|
| `base.py` | `Language`（`ZH`／`JA`／`EN`）與 `LANGUAGE_NAMES`；`VoiceRef`（`<引擎ID>:<角色ID>`，只有引擎 ID 轉小寫）；`TTSVoice`（`ref`、`name`、`languages`）；`TTSAudio`；`EngineSettings`（`extra="forbid"`、不可變）；`TTSEngine` 抽象類別：類別屬性 `SETTINGS`、`DEFAULT_LANGUAGES`、`DISPLAY_NAME`，方法 `retry_policy()`（回傳共用層的 `RetryPolicy`，總時限放在它的 `deadline`）、`list_voices()`、`synthesize(text, voice_id, language)`、`aclose()` |
| `errors.py` | `HTTP_STATUS`（每種 `FailureKind` 對到的狀態碼）；`TTSError`（繼承 `FluencyTidesError`，全域例外處理器直接轉成 `ErrorResponse`）；`TTSEngineError(message, *, kind, engine_id)`：同時繼承共用層的 `OutboundError`（`service = "TTS"`，`error_code` 由它組成 `TTS_<類型>`）與 `TTSError`；`TTSNotSupportedError`、`TTSNoTextError` |
| `retry.py` | `run_with_retry(engine, operation, *, action, on_retry)`：讓一次合成經過共用的 `call()`，依 `engine.retry_policy()` 重試；引擎拋的 `TTSEngineError` 原樣當成失敗描述（訊息不變），被總時限切掉時回「語音服務（…）超過 N 秒沒有完成…」；重試前回調 `on_retry(attempt, total)`；`operation` 自己拋的 `TimeoutError` 不會被當成總時限 |
| `registry.py` | 掃 `engines/` 底下的模組；讀 `settings.TTS_ENGINES`；建立啟用的引擎（建構子失敗也只停用那一組）；`EngineStatus`（`reason is None` 才是可用，`disabled` 標出刻意停用）；`voices()`、`voices_with_failures()`、`find_voice()`、`default_voice_id()`、`misconfigured()` |
| `engines/voicepeak.py` | VoicePeak 引擎（§4.3） |

**自動發現**：`registry` 用 `pkgutil.iter_modules` 掃 `engines/`，每個模組宣告一個 `ENGINE` 類別，類型就是模組名。某個模組 import 失敗時，標成「不可用」並記 ERROR log，其他引擎照常；`GET /tts/voices` 的回應會列出每個引擎的狀態與原因。後端啟動時就建立 registry，設定錯誤當場出現在 log。

**設定**：`TTS_ENGINES__<ID>__<欄位>`。`<ID>` 不分大小寫，轉成小寫；`TYPE` 不寫時等於 ID，所以 `TTS_ENGINES__VOICEPEAK__BASE_URL=…` 就會找到 `voicepeak.py`。同一種服務要開兩組時寫 `TTS_ENGINES__<另一個ID>__TYPE=voicepeak`；轉小寫後重複的 ID 只用第一組。每組先用該引擎的 `SETTINGS` 驗證；驗證失敗的那一組不啟用，log 指出是哪個引擎的哪個欄位。`ENABLED=false` 可以暫時關掉一組（記 INFO，不算設定錯誤）。

**語言**：引擎類別寫自己能念的語言當預設（VoicePeak 是 `JA`）；`TTS_ENGINES__<ID>__LANGUAGES=JA,EN` 可以縮小或改寫。語言碼用三語卡現有的 `ZH`／`JA`／`EN`。

**角色 ID**：對外一律是 `<引擎ID>:<角色ID>`，例如 `voicepeak:maki`。引擎 ID 不分大小寫，角色 ID 照服務原樣。

**星號與預設角色**（2026-12-04 改成可以標多個）：`TTS_DEFAULT_VOICES__JA=voicepeak:maki,voicepeak:kou`，寫在這裡的角色標 ⭐，照寫的順序排在沒標星號的角色右邊；第一個是預先選好的預設角色。在建立 registry 時解析，格式或語言碼錯的記一次 ERROR。只有寫在設定裡、而且在清單上的角色才標星號（結果和角色清單的順序無關）；一個都沒有時不標星號、保持引擎給的順序，預設是第一個角色。寫了清單上沒有的角色時每個語言只記一次 WARNING。

### 4.2 卡片這一層：「這個位置念什麼」

`BaseHandler` 有兩個名稱統一的方法，有 AI 語音按鈕的 handler 覆寫它們（2026-12-03 依使用者的建議從 `TTS_SOURCE` 改成這樣）：

| 方法 | 回答什麼 | 預設 |
|---|---|---|
| `tts_text(field_name, index, fields)` | 音檔要放進 `field_name` 時念哪段文字 | `None`（這個位置沒有 AI 語音） |
| `field_language(field_name, fields)` | 這個欄位的內容是什麼語言，BCP-47 標籤（`ja-JP`） | `None`（不知道） |

`field_language` 不只給 AI 語音用：錄音評分也改成用它決定目標語言（`RecordingTarget` 不再有 `target_language`），所以各種卡的語言規則只寫一次。共用的規則在 `shared/field_language.py`（`guess_language`、`guess_locale`、`language_of_locale`）。`tts_service.source_for` 把兩者組成 `TTSSource(text, language)`，語言標籤換成 AI 語音的 `JA`／`EN`／`ZH`；換不出來時拋 `TTSNotSupportedError`，訊息帶上讀到的標籤。這一層完全不知道有哪些引擎。

- 文字一律先去 HTML、去前後空白；空白時拋 `TTSNoTextError`。`TTSSource` 建立時也拒絕空白文字。
- 各卡的 `field_language`：
  - 口說教練：題目、參考回答、它們的音檔與錄音都是 `Target_Language`。空白時從題目判斷（題目空的話看第一筆參考回答）：2026-12-03 查正式機，63 張裡 62 張沒填，題目與參考回答全是日文。
  - 三語卡：欄位後綴（`References_JA`、`Recordings_JA` → `ja-JP`）；沒有後綴的欄位回 `None`。
  - 表達卡：從答案或片語的文字判斷（§5 D4）。
- 對錄音評分的影響：沒填 `Target_Language` 的口說教練卡，以前評分時沒有目標語言（提示詞沒有「說錯語言最高 20 分」的門檻，Whisper 自動偵測語言），現在會帶上從題目判斷出的 `ja-JP`。

### 4.3 VoicePeak 引擎

- 照搬呼叫端範例 `voicepeak.py` 的做法，但只留這次用得到的兩個呼叫：`GET /v1/voicepeak/voices`（快取在記憶體；失敗或空清單都不快取；讀取逾時 10 秒，因為它不排隊）、`POST /v1/audio/speech`。
- httpx：`retries=0`、連線逾時 5 秒、讀取逾時 `TIMEOUT`（預設 600 秒，契約 §2.6 建議涵蓋排隊的下限）。
- 錯誤分類（依狀態碼與 422 的 `loc`，不比對 `detail`）：

  | 情況 | 類型 | 重試？ |
  |---|---|---|
  | 連線被拒、DNS 失敗、連線逾時 | `UNREACHABLE` | 重試（請求沒送到，重送安全） |
  | 等不到連線池的空位 | `UPSTREAM` | 不重試（再送也是排進同一個滿的連線池） |
  | 讀取逾時 | `TIMEOUT` | 不重試：服務可能還在排隊合成，再送會多排一次；TG 也不提供「馬上重試」 |
  | 400；422 指到 `input` 或沒有 `loc` | `REJECTED` | 不重試；訊息帶上 `detail`（給人看） |
  | 422 指到 `voice` | `CONFIG`（角色已不在服務上；同時丟掉角色快取） | 不重試 |
  | 422 指到其他欄位、401、403、404 | `CONFIG` | 不重試；記 ERROR |
  | 429 | `RATE_LIMITED` | 不重試 |
  | 500、其他 5xx、回應不是 wav、中途斷線 | `UPSTREAM` | 不重試：服務已經在內部重試過 3 次；訊息附上 `job_id`（有的話） |

- 設定欄位：`BASE_URL`（必填，要有主機名稱）、`TIMEOUT`、`SPEED`（0.5–2.0，預設 1.0）、`LANGUAGES`、`ENABLED`。
- 重試政策：只重試 `UNREACHABLE`，最多 2 次重試，退避 1 秒、2 秒。總時限由政策算出：`TIMEOUT` ＋ 重試次數 × 連線逾時 ＋ 退避總和 ＋ 3 秒餘裕（預設 616 秒）。

### 4.4 錯誤代碼與訊息

| 類型 | 錯誤代碼 | HTTP | 使用者看到的 |
|---|---|---|---|
| `UNREACHABLE` | `TTS_UNREACHABLE` | 503 | 「連不上語音服務（{引擎}），可能沒開機」 |
| `TIMEOUT` | `TTS_TIMEOUT` | 504 | 「語音服務（{引擎}）超過 N 秒沒有回應，可能正在排隊，請過一兩分鐘再試」 |
| `REJECTED` | `TTS_REJECTED` | 422 | 「這段文字念不了：{原因}」 |
| `CONFIG` | `TTS_CONFIG` | 503 | 「語音服務（{引擎}）的設定有誤…」「這個角色已經不在語音服務上，請重新選擇角色」「語音引擎 {ID} 的設定有誤：{原因}」 |
| `UPSTREAM` | `TTS_UPSTREAM` | 502 | 「語音服務（{引擎}）出錯（HTTP …），稍後再試」 |
| `RATE_LIMITED` | `TTS_RATE_LIMITED` | 429 | 「語音服務（{引擎}）太忙，稍後再試」 |
| `OUTCOME_UNKNOWN`、`QUOTA` | 同規則 | 503／429 | VoicePeak 不會出現；留給之後的外部服務 |

另外兩個不是對外請求的錯誤：

| 情況 | 錯誤代碼 | HTTP |
|---|---|---|
| 這張卡或這個位置不支援，或這個語言沒有任何角色（而且沒有設定壞掉的引擎） | `TTS_NOT_SUPPORTED` | 422 |
| 這個位置沒有文字 | `TTS_NO_TEXT` | 422 |

有引擎設定了卻壞掉、而這個語言又沒有角色時，回 `TTS_CONFIG`（503），不說成「不支援」。

### 4.5 合成服務 `app/services/tts_service.py`（TG 與網頁共用）

1. `source_for(handler, field_name, index, fields)`：`handler.TTS_SOURCE.resolve` → `TTSSource`。
2. `voice_choice(source)`：這個語言能用的角色（`VoiceChoice`：`voices` 依顯示順序，`starred` 是標星號的角色，`default_voice` 是第一個星號角色，沒有星號時是第一個角色）。
3. `synthesize(source, voice_id, *, on_retry)`：檢查角色能念這個語言 → 引擎合成（走 `run_with_retry`）→ `MediaService.stage_as_mp3`（轉 mp3、放暫存區）→ 回傳 `SynthesizedAudio(filename, size, speaker, avatar)`。
   - `speaker` 是角色名（例如 `弦巻マキ`）；`avatar` 是 `AVATARS_DIR` 裡同名的頭像檔名，沒有就空白。
   - 轉 mp3 用 `MediaService` 現有的轉檔（ffmpeg，90 秒逾時）：16 位元 48 kHz 單聲道的 wav 約是 128 kbps mp3 的六倍大，Anki 同步也快。這條路徑的錯誤訊息不會叫人「改上傳別的檔案」。

### 4.6 API（都在 `/api/v1`、`verify_api_key` 之後）

| 方法與路徑 | 用途 | 回應 |
|---|---|---|
| `GET /handlers/{handler}/notes/{note_id}/tts?field_name=&index=` | 對話框打開時：要念的文字、語言、可選的角色、預設角色 | `{text, language, voices:[{id, name, avatar, starred}], default_voice}` |
| `POST /handlers/{handler}/notes/{note_id}/tts` | 生成：`{field_name, index, voice}`（`voice` 要是 `<引擎ID>:<角色ID>`） | 201 `{filename, kind:"audio", size, speaker, avatar}`；錯誤照 §4.4 |
| `GET /tts/voices` | 診斷：每個引擎的狀態，以及這次取不到角色清單的原因 | `{engines:[{id, type, available, reason, voices_error, error_code}], voices:[{id, name, languages}]}` |

存進卡片沿用 `POST /handlers/{handler}/notes/{note_id}/actions/add_audio`，網頁不需要新的存檔路徑。生成的檔名是暫存區的 `web_audio_…`，所以 `committed_media` 的寫入與撤回都照舊。

生成最久約 10 分鐘（服務排隊時），所以前端 `synthesizeTts` 的逾時是 700 秒，nginx 的 `/api/` `proxy_read_timeout` 是 720 秒。

### 4.7 TG 流程

1. `/start ttsaudio-…`：找卡片 → `tts_service.source_for` → `voice_choice`。不支援、沒有角色或連不上時直接回原因，不留下狀態。
2. 回一則訊息：要念的文字（太長就截斷顯示），加角色按鈕（並排，一排最多 3 個；沒標星號的在左、標 ⭐ 的在右，和網頁相同）與「取消」。階段 `TTSPhase.PICK` 存在 `UserState.action`，其餘內容（`_TTSFlow`：流程 ID、筆記、欄位、位置、文字與語言、角色清單、試聽檔）存在 `extra`。每個按鈕的 callback data 都是 `tts:{流程ID}:{動作}`，前一張卡的舊按鈕按了只會回「已過期」。
3. 按角色：同一則訊息改成「⏳ 生成語音中…（弦巻マキ）」，重試時改成「⏳ 重試中（2/3）…」。階段先改成 `GENERATING`（在第一個 `await` 之前），並重新計算有效期限；這段期間再按任何按鈕都回「正在處理，請稍候」。
4. 生成成功：用 `answer_audio` 傳 mp3 試聽（角色頭像是 320×320 的 JPEG 時當封面，說明裡寫出說話者與頭像），附按鈕「💾 存進卡片」「🔄 換角色重新生成」「✖️ 取消」。階段 `PREVIEW`。合成期間流程過期或被另一張卡取代時，丟掉剛合成的檔案並告知。
5. 「存進卡片」：階段 `SAVING` → `committed_media` 把暫存檔存進 Anki，包住 `run_action("add_audio", …)`（失敗就撤回）→ 成功訊息，清掉狀態與暫存檔。
   - 試聽檔已經過期：回「已經過期，請重新選角色生成」，附角色按鈕。
   - Anki 暫時連不上：保留試聽檔，附「💾 再存一次」。
   - 其他失敗：撤回、丟掉暫存檔、結束流程。
6. 「換角色重新生成」回到第 2 步（舊的暫存檔丟掉）；「取消」丟掉暫存檔、清狀態。
   - 試聽訊息用完就刪：存進卡片、換角色、取消、試聽檔過期，以及開始另一張卡的 AI 語音時，都刪掉那則試聽訊息（Telegram 會把聊天室裡的音檔訊息接著播，留著舊的試聽會一起被播）。只有 Anki 暫時連不上、可以再存一次時留著。
7. 生成失敗：訊息改成 §4.4 的文字，附「重試」「換角色」「取消」；逾時（可能還在排隊）不附「重試」。每次失敗都記 log（設定與服務本身的錯是 ERROR，其他是 WARNING）。
8. 任何未預期的例外（Telegram 的錯誤、程式錯誤）都會把流程放回 `PICK`（生成時）或結束流程（存檔時），不會卡在「生成中」「存檔中」，再交給全域錯誤處理。

### 4.8 網頁

- `ttsaudio` 加進 `WEB_DEEP_LINK_ACTIONS`；`planDeepLink` 新增 `tts-audio` 的計畫，`useCardDeepLinks` 打開 `TtsAudioDialog`。
- `TtsAudioDialog`：顯示要念的文字 → 角色選擇（每個角色顯示頭像，和「加音檔」的頭像選項同一個元件；標星號的角色加 ⭐、排在右邊，預設角色先選好）→「生成」→ `<audio>` 試聽 →「存進卡片」（`add_audio`，參數由 `lib/tts.ts` 的 `ttsSaveParams` 組）／「重新生成」。生成中按鈕停用並顯示「生成中…」。
- 錯誤：讀不到角色時顯示原因與「重試」；前端自己等太久（`ECONNABORTED`）時說「語音服務可能還在排隊」，不說連不到後端；試聽檔讀不到時顯示原因、停用「存進卡片」；存檔時試聽檔已過期就清掉試聽、請使用者重新生成。
- 表達卡的 `index` 是 `none`：送 `add_audio` 時照送（handler 忽略）。

## 5. 設計決策

### D1 試聽後再存（照建議）
生成的音檔先放暫存區，使用者聽過按「存進卡片」才寫進 Anki。聽了不滿意直接放棄，Anki 不會被動到。

### D2 每次選角色，預設角色排第一（照建議）
TG 與網頁都列出能念這個語言的角色，預設角色排第一、先選好。不做「一鍵用預設角色生成」的捷徑：多按一下成本很低，而且能看到要念的文字。

### D3 同步等結果（照建議）
卡片上的句子都短，簡單合成幾秒到十幾秒會回來（實測一句約 5 秒）。直接等，不做背景 job；服務排隊時最多約 10 分鐘，超過照 §4.4 給 `TTS_TIMEOUT`。

### D4 表達卡的語言用文字判斷
筆記上沒記目標語言（`target_language` 只進提示詞）。判斷規則：文字裡有平假名或片假名 → `JA`；沒有假名、有拉丁字母、沒有漢字 → `EN`；只有漢字 → `JA`（母卡牌組固定在 `日本語::外語糾錯`）。之後要更準可以加欄位，這裡先不改模板。

### D5 表達母卡念 `Reorganized_Expression`
按鈕與頭像列都在 `Reorganized_Expression` 的框裡（`Expression_Master_Dark_back.html:14-20`、`132`），所以念它。`Reorganized_Expression` 是空的時候退回 `Correct_Answer`。

### D6 只用簡單合成，不做情緒
情緒只有細調 job 支援，要輪詢、最少二十幾秒。第一版只用簡單合成與 `SPEED`；之後要情緒再在引擎裡加，外層不用動。

### D7 自帶小重試層，錯誤類型照抄 `v2`
`main` 上沒有共用的重試層。這裡的 `TTSFailureKind` 名字、值、`retryable`、`may_have_run` 與 `v2` 的 `FailureKind` 一致（`test_tts_engines.py` 有測），合併時 `TTSError` 可以直接換成 `v2` 的 `OutboundError` 子類別，`run_with_retry` 換成 `call()`。

**已完成（2026-12-05，`v2`）**：`TTSFailureKind` 刪掉，一律用 `FailureKind`；`TTSEngineError` 改成共用層的 TTS 服務根類別；重試改走 `call()`；VOICEPEAK 改用共用工廠建 httpx 客戶端。錯誤代碼與狀態碼都沒變。細節與行為差異見 §11.5。

### D8 舊的 `voicepeak_runner` 刪掉
連同 `schemas/voice.py` 的兩個 VOICEPEAK 模型、`config.py` 的三個 `VOICEPEAK_*` 欄位、`.env.example` 第 14 節的 VOICEPEAK 部分、README 的那一句。`schemas/voice.py` 的 `FfmpegMerge*` 還有人用，保留。

## 6. 測試

- 引擎層：假的 VoicePeakService（`httpx.MockTransport`）測每個狀態碼對到的類型、只有 `UNREACHABLE` 重試、角色清單快取、回應不是 wav 時是 `UPSTREAM`。
- 登錄：檔名即類型、`TYPE` 覆寫、ID 不分大小寫、設定驗證失敗只停用那一組、引擎模組 import 失敗不拖垮其他、`LANGUAGES` 覆寫、預設角色的退回規則。
- 重試：退避、總時限、`on_retry` 的次數、用完後拋最後一次的錯。
- 卡片：每種卡每個位置的文字與語言、HTML 去除、空白、表達卡的語言判斷。
- 合成服務與 API：成功時的暫存檔與說話者、頭像；每種錯誤的代碼與 HTTP 狀態；角色念不了這個語言時 422。
- TG：`ttsaudio` 的每一步、生成中連點、取消與重新生成會丟暫存檔、存進卡片失敗會撤回。
- 網頁：`deepLinks` 的攔截與計畫、`TtsAudioDialog` 的生成、試聽、存檔、錯誤。
- 不呼叫真的 VoicePeakService；實機驗證另外做（§8 P5），且不寫進真的卡片，除非你同意。

## 7. 之後加一個引擎要做什麼（以 OpenAI TTS 為例）

1. 在 `app/infrastructure/tts/engines/` 加 `openai.py`：`ENGINE` 類別（`DEFAULT_LANGUAGES`、`DISPLAY_NAME`、固定角色清單、`retry_policy()`（含總時限）、合成、錯誤分類；httpx 客戶端用 `outbound.http.new_async_client` 建）與它的設定模型（繼承 `EngineSettings`，指定給 `SETTINGS`；`API_KEY`、`MODEL`…；要借用 LLM 端點的金鑰時加一個 `ENDPOINT` 欄位，在引擎裡讀 `LLM_ENDPOINTS`）。
2. 本機 `.env`（先備份）與 `.env.example` 加 `TTS_ENGINES__OPENAI__*`；正式機 `.env` 給 sudo 指令。
3. 補它自己特有的測試。`test_every_discovered_engine_builds_from_its_own_settings` 會自動套到每個找到的引擎（設定模型建得起來、有能念的語言、重試政策只放可重試的類型）；它要的必填欄位寫進那個測試的 `required`。

卡片、合成服務、API、TG、網頁、模板都不用動。

## 8. 實作階段

照「每階段只 commit，全部做完再總結審查」。

| 階段 | 內容 | 驗收 |
|---|---|---|
| **P1 引擎層** | `tts/` 的 base、errors、retry、registry、VoicePeak 引擎；設定欄位；刪掉舊 runner 與 `VOICEPEAK_*`；本機 `.env`（先備份）、`.env.example` | 單元測試；ruff |
| **P2 卡片與合成服務、API** | 三個 handler 的 `tts_source`；`tts_service`；三個 API | 單元測試 |
| **P3 TG** | `ttsaudio` 的完整流程；`commands.py` 的「尚未開放」拿掉 | 單元測試 |
| **P4 網頁** | 攔截 `ttsaudio`、`TtsAudioDialog`、API client | vitest、型別檢查、瀏覽器實際操作到「生成」前 |
| **P5 驗證與審查** | 對 VoicePeakService 實際合成一句（不寫進卡片）；確認 NAS 的後端容器連得到 `192.168.50.174:8000`；`/multi-review`；修正；開 PR 合到 `main` | 審查沒有 Critical；全部測試通過 |

## 9. 已決定

2026-12-02，使用者說「寫完以後自動開始實作」，D1～D8 全部照建議。

## 10. 風險與未知

| # | 風險 | 對策 |
|---|---|---|
| R1 | NAS 的容器連不到 VoicePeak 的 VM（不同網段或防火牆） | P5 從容器裡實際打 `/health`；連不到時 TG／網頁會回 `TTS_UNREACHABLE`，其他功能不受影響 |
| R2 | 正式機的 `.env` 沒設 `TTS_ENGINES__VOICEPEAK__BASE_URL` | 沒設時沒有任何引擎，按鈕回「日文還不支援 AI 語音」；設了但寫錯時回「語音引擎 … 的設定有誤」；上線前給 sudo 指令 |
| R3 | 三個角色的頭像不在 NAS 上 | 已放上（2026-12-03）；之後有新角色時，頭像資料夾裡沒有同名頭像就是 `avatar` 空白，照樣能存 |
| R4 | 暫存區在 `/tmp`，重新部署會清掉 | 和網頁上傳一樣；試聽後過久才按「存進卡片」，TG 回「試聽的音檔已經過期…請重新選角色生成」並附角色按鈕，網頁清掉試聽、請使用者重新生成 |
| R5 | `v2` 合回 `main` 時的衝突 | D7；預期衝突在 `config.py`、`.env.example`，以及 TTS 換成共用層。2026-12-05 `main` 合進 `v2`：文字衝突只有 `config.py`，TTS 換成共用層見 §11.5 |

## 11. 實作紀錄

分支 `feat/tts-voicepeak`，照「每階段只 commit，全部做完再總結審查」。

| 階段 | commit | 內容 |
|---|---|---|
| 計畫書 | `06944a1` | 本文件 |
| P1 | `afe06a1` | 引擎層、VoicePeak 引擎、設定欄位；刪掉 `voicepeak_runner` 與 `VOICEPEAK_*`；本機 `.env`（備份為 `backend/.env.bak-20261202-tts`）與 `.env.example` |
| P2 | `a636407` | 三種卡的 `TTS_SOURCE`、`tts_service`、`MediaService.stage_as_mp3`、兩條 `/tts` 路由與 `GET /tts/voices` |
| P3 | `73bb07e` | TG 的 `ttsaudio` 流程 |
| P4 | `dd51090` | 網頁攔截 `ttsaudio`、`TtsAudioDialog` |
| P5 | `34d1b92` | 實機驗證、`/multi-review`、審查意見全部修正 |
| 頭像 | `7828598` | 選角色時顯示頭像（網頁的角色選擇、TG 試聽音檔的封面）；三張頭像放上 NAS |
| 語言 | `1fb6bfb` | 口說教練卡沒填 `Target_Language` 時從文字判斷 |
| 統一方法 | `3a346d9` | `BaseHandler.field_language`／`tts_text`；AI 語音與錄音評分都改用 `field_language` |
| 上線後調整 | （PR 2，2026-12-04） | TG 的試聽訊息用完就刪（Telegram 會把聊天室裡的音檔接著播）；星號可以標多個，沒標星號的在左 |

### 11.1 驗證

- 網頁：用假 Anki（記憶體）＋真的 VoicePeakService 走完「點卡面 → 生成（約 5 秒）→ 試聽 → 存進卡片」，卡片寫入的音檔、說話者、頭像都對；英文卡回「英文還不支援 AI 語音」；指到卡片上沒有的欄位時提示卡面過時。沒有寫進真的 Anki。
- NAS：正式機的後端容器連得到 `192.168.50.174:8000`（`/health` 200、三個角色），容器裡有 ffmpeg，頭像資料夾已掛載（PR #80）。
- TG 只有單元測試，沒有在真的 Telegram 上試過。

### 11.2 審查（`/multi-review`，五個面向）與修正

| 審查者 | 主要發現 | 處理 |
|---|---|---|
| code-reviewer | 沒有 ≥80 分的問題；參考：nginx `/api/` 180 秒比合成逾時短 | nginx 改 720 秒、前端 700 秒、`TIMEOUT` 預設 600 秒 |
| silent-failure-hunter | TG 遇到未預期例外時狀態卡住；TG 合成失敗沒記 log；422 指到 `voice` 被說成「文字念不了」；設定錯誤被說成「不支援」；暫存檔過期的訊息錯；ffmpeg 訊息叫人改上傳；空角色清單被永久快取；`except TimeoutError` 太寬；試聽讀取失敗被吞掉 | 全部照修（§4.3、§4.4、§4.7、§4.8） |
| type-design-analyzer | 舊流程的按鈕會作用在新流程上（可能存錯卡）；角色 ID 與語言碼是裸字串；`TTS_SOURCE` 用 `staticmethod` 容易出錯 | 按鈕帶流程 ID；`VoiceRef`、`Language`；`TTSSourceSpec`；`EngineStatus`、`VoiceChoice`、`RetryPolicy` 在建立時檢查 |
| pr-test-analyzer | 缺真正的並行連點測試、未預期例外、暫存檔過期、`stage_as_mp3` 實際走轉檔器、引擎串上重試層 | 都補上 |
| comment-analyzer | `retry.py` 說網頁會顯示重試（實際沒有）；對話框說 GET 已在後端重試（實際沒有）；README 拿掉了「尚未接線」；計畫書與實作對不上 | 都改了，本文件 §4 依實作重寫 |

### 11.3 和原本設計不同的地方

- `TIMEOUT` 預設從 300 秒改成 600 秒（契約建議的下限），nginx 的 `/api/` 讀取逾時隨之放到 720 秒（只有一個 `location`，另開一個要重複注入 API 金鑰的設定，風險較大）。
- TG 狀態除了階段字串，其他內容改成 `_TTSFlow` 一次讀寫；按鈕格式改成 `tts:{流程ID}:{動作}`。
- `GET /tts/voices` 改成逐引擎回報取不到角色清單的原因。

### 11.4 上線前要做的

- 正式機後端的 `.env` 加 `TTS_ENGINES__VOICEPEAK__BASE_URL`（與 `TTS_DEFAULT_VOICES__JA`），sudo 指令另外給。
- 三個角色的頭像（`フリモメン.jpg`、`弦巻マキ.jpg`、`水奈瀬コウ.jpg`，由 VOICEPEAK 立繪裁成 320×320）已在 2026-12-03 照使用者指示放上 NAS 的頭像資料夾（`/DATA/AppData/FluencyTides/backend/data/avatars`，不進版控；授權只限個人使用）。

### 11.5 換成 `v2` 的共用層（2026-12-05，`v2` 分支）

`main` 合進 `v2` 之後，TTS 自帶的錯誤與重試和 `v2` 的對外請求統一（`outbound_requests_unify_FEAT_2026-12-01.md`）對不上：`v2` 的 `FluencyTidesError.kind` 是唯讀 property，`TTSEngineError` 設 `self.kind` 會失敗（51 個測試掛掉），而且 VOICEPEAK 自己建 httpx 客戶端，違反「httpx 客戶端只在共用工廠建立」的守門測試。照 D7 換成共用層：

| 項目 | 原本（`main`） | 現在（`v2`） |
|---|---|---|
| 失敗類型 | `TTSFailureKind`（照抄的八種） | 刪掉，一律用 `FailureKind` |
| 引擎錯誤 | `TTSEngineError(kind, message, *, engine_id)`，自己組 `TTS_<類型>` | `TTSEngineError(message, *, kind, engine_id)`，同時繼承 `OutboundError`（`service = "TTS"`）與 `TTSError`；代碼與狀態碼不變，守門測試把它列為服務根類別 |
| 重試 | `run_with_retry(operation, policy, *, deadline, on_retry, engine_id)` 自己寫迴圈 | `run_with_retry(engine, operation, *, action, on_retry)` 走 `call()`；引擎的訊息原樣保留；log 改成共用格式（`對外請求失敗 service=TTS voicepeak …`） |
| 重試政策 | TTS 自己的 `RetryPolicy(retry_on, max_retries, base_delay)`，另有 `TTSEngine.deadline` | 共用層的 `RetryPolicy`；總時限放在 `deadline`，`TTSEngine.deadline` 刪掉。VOICEPEAK：3 次、第一次等 1 秒、只重試 `UNREACHABLE`，總時限 = `TIMEOUT` + 2 × 5 + 3 + 3 秒，和原本一樣 |
| VOICEPEAK 的客戶端 | 自己建 `httpx.AsyncClient(base_url=…, transport=…)` | 共用工廠 `new_async_client(timeout=TIMEOUT)`；請求帶完整網址；每個請求自己給逾時（角色清單 10 秒、合成 `TIMEOUT`）；測試改注入 `http_client` |

行為上的差異（都是共用層本來的規則）：

- 退避等待會超過總時限時不再等，直接以那次的失敗結束；原本是等到總時限到了才拋 `TIMEOUT`。VOICEPEAK 的總時限比所有退避加起來長很多，實際上碰不到。
- 被總時限切掉的那次，訊息從「語音服務超過 N 秒沒有完成…」改成「語音服務（VOICEPEAK）超過 N 秒沒有完成…」，多了引擎名。
- 最後拋出的是 `call()` 新建的錯誤（類型、訊息與原本相同，`__cause__` 是引擎拋的那一個），不再是同一個物件。

驗證：後端全部測試 3904 passed、8 skipped（合併後原本有 51 個失敗）；`ruff check` 通過。沒有連真的 VoicePeakService。

