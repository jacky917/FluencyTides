# FEAT — 網頁卡面的 TG 按鈕改在網頁處理

| 欄位 | 內容 |
|---|---|
| **創建日期** | 2026-11-29 |
| **性質** | 後端：把 TG 流程裡的卡片操作抽成共用能力並開放網頁 API；前端：可重用的操作元件；最後在卡面 iframe 攔下 TG 深連結，改由網頁處理 |
| **狀態** | 🚧 P1–P3 完成（2026-11-29，分支 `claude/card-face-deep-links-p1-dc2335`，只 commit、未開 PR）；待總結審查與 P4 在真的 Anki、TG 上驗收。實作紀錄見 §12 |
| **範圍** | 後端：具名動作 API、口說卡的刪除與加音檔、人脈卡的標籤開關與 AI 話題、筆記詳情的指紋與開關狀態；TG 對應的流程改呼叫同一份能力。前端：API、編輯視窗定位、人脈卡項目／欄位選單、加音檔、AI 話題對話框；卡面橋接腳本與深連結路由 |
| **不做** | `rec`（錄音評分）：明確不做網頁版，照舊開 TG。`ttsaudio`（AI 語音）：未來和 TG 一起做，這次照舊開 TG。Anki 卡面模板不改 |
| **實作順序** | 先補齊所有能力（P1 後端、P2 前端），能力都能從一般入口使用、驗過之後，才做攔截（P3） |
| **關聯** | 卡面橋接：`frontend/src/lib/ankiFrame.ts`、`frontend/src/components/CardFrame.tsx`；TG 深連結：`backend/app/bot/utils/deep_link_parser.py`、`backend/app/bot/handlers/commands.py`、`backend/app/bot/handlers/person_profile.py`；具名動作：`NoteService.run_action`；人脈卡計畫書（`docs/archive/person_profile_card_FEAT_2026-10-23.md`）、工作經歷計畫書 §5.4、§16、json_field_editor 計畫、media_upload 計畫 |

---

## 1. 問題與動機

- 網頁卡片頁用 Anki 渲染好的卡面（`cardsInfo` 的 `question`／`answer`），放在 sandbox iframe 裡顯示。卡面模板上的「＋」、刪除、劃掉、長按選單、AI 分析等按鈕，都是指向 bot 的 TG 深連結：

  ```text
  https://t.me/<bot>?start=<動作>-<欄位>-<序號>-<Card_ID>
  tg://resolve?domain=<bot>&start=<動作>-<欄位>-<序號>-<Card_ID>   （手機）
  ```

- 在網頁上點這些按鈕，會開新分頁跳到 TG，再由 bot 的 `/start` 處理。人已經在網頁上了，卻要切到 TG 完成操作，再回網頁重新整理才看得到結果。
- 很多操作網頁其實已經有基礎（人脈卡的 JSON 欄位編輯器、照片上傳、`NoteService.run_action` 的具名動作），只是沒有接起來；另一些（口說卡的刪除、加音檔、人脈卡的標籤開關、AI 話題）只存在 TG 的流程裡，網頁 API 沒開放。

## 2. 目標與非目標

**目標**

1. 卡面上除了 `rec`、`ttsaudio` 以外的 TG 按鈕，在網頁上點了都在網頁處理，不跳 TG。
2. 能力只有一份：TG 與網頁呼叫同一個 handler 動作或服務函式，規則（欄位白名單、序號與指紋的比對、寫入後同步）不寫兩次。
3. 能力和攔截分開：每個能力都先有一般的網頁入口（編輯視窗、卡片頁的按鈕），攔截只是多一個入口。
4. 網頁沒有做的動作，點了照舊開 TG，**不提示**，行為和現在完全一樣。

**非目標**

- 錄音評分（`rec`）的網頁版。
- AI 語音（`ttsaudio`）：TG 也還沒開放，之後兩邊一起做。
- 改 Anki 卡面模板。模板同時給 Anki 桌面版與手機版用；攔截完全在網頁的橋接腳本裡做。
- 開放任意改標籤的 API（只開放 handler 宣告的開關，見 D4）。

## 3. 現況

### 3.1 卡面怎麼顯示

- 後端 `card_browse_service.py` 用 `cardsInfo` 取卡面 HTML（含模板腳本）。
- 前端 `CardFrame.tsx` 把卡面放進 iframe：`sandbox="allow-scripts allow-popups allow-popups-to-escape-sandbox"`，不給 `allow-same-origin`；卡面文件的 CSP 是 `connect-src 'none'; form-action 'none'`。
- `ankiFrame.ts` 的橋接腳本注入卡面，目前攔兩類東西，用 postMessage 交給網頁：
  - 媒體檔（`img`／`audio` 的 `src`、`new Audio()`）：由網頁代為下載。
  - 模板對 AnkiConnect 的呼叫：`guiBrowse`（「查看母卡片」）改成網頁內切換卡片；其他動作回覆不支援並顯示提示。
- 深連結是一般的 `<a href>`，iframe 允許開新分頁，所以點了就開 TG。

### 3.2 卡面上的深連結

| 動作 | 卡片 | TG 做什麼 | 目前網頁有的基礎 |
|---|---|---|---|
| `rec` | 口說教練、三語口說 | 等語音、評分 | — |
| `ttsaudio` | 口說教練、三語口說、表達 | 回「尚未開放」 | — |
| `del` | 口說教練、三語口說（`Recordings`、`Recordings_XX`） | 確認後刪一筆（`commands.py` 的 `_handle_delete_entry`，自己讀寫 JSON） | handler 有 `delete_recording` 動作，但只刪錄音；沒有網頁路由 |
| `addaudio` | 口說教練、三語口說（`Prompt_Audios`、`References`、`References_XX`） | 等音檔 → 選頭像（系統頭像或上傳照片）→ 輸入說話者 → `run_action("add_audio")` | `/media` 暫存上傳；handler 有 `add_audio`；沒有網頁路由，也沒有頭像清單 API |
| `padd`、`psec` | 人脈卡 | 新增一筆；`psec` 先問加哪一欄 | ✅ JSON 欄位編輯器可新增一列 |
| `pitm`（長按一筆） | 人脈卡 | 選單：隱藏／顯示、劃掉（職位叫離職）、刪除、修改 | ✅ 編輯器能改內容、勾隱藏、填失效日、刪除；沒有一鍵操作 |
| `pdone` | 人脈卡（待追蹤） | 確認後標成完成 | ✅ 編輯器的狀態欄；`set_followup_status` 動作沒有網頁路由 |
| `pend` | 人脈卡（會變的欄位） | 劃掉，失效日填今天 | ✅ 編輯器可手填；`set_history_status` 沒有網頁路由 |
| `pdel`、`pedit` | 人脈卡（舊卡面） | 刪除、修改 | ✅ 編輯器 |
| `pfld`（長按文字欄位或照片） | 人脈卡 | 選單：修改、卡面隱藏 | ⚠️ 修改有；隱藏存在標籤 `人脈卡隱藏::<欄位>`，網頁不能改既有卡片的標籤 |
| `pview`（改資料） | 人脈卡 | TG 摘要與按鈕 | ✅ 編輯視窗本身 |
| `pphoto` | 人脈卡 | 等照片 | ✅ 照片上傳元件（`MediaField`） |
| `ptopic` | 人脈卡 | LLM 分析與話題，結果只回在 TG 對話裡，不寫入卡片 | 服務 `person_profile_topics.suggest` 不依賴 TG；沒有網頁 API 與畫面 |
| `pmask` | 人脈卡 | 切換標籤 `AI內文不遮名字` | ⚠️ 同 `pfld` 的隱藏，網頁不能改標籤 |

## 4. 架構總覽

三層，下層不知道上層：

```text
┌─ 攔截（P3）────────────────────────────────────────────────┐
│ 卡面 iframe 的橋接腳本：名單內的深連結 → postMessage           │
│ 深連結路由表：動作 → 網頁的處理方式（呼叫下面的元件）             │
└────────────────────────────────────────────────────────────┘
┌─ 前端能力（P2）：一般入口也用 ─────────────────────────────────┐
│ API 方法 │ 編輯視窗定位 │ 項目選單 │ 欄位選單 │ 加音檔 │ AI 話題 │
└────────────────────────────────────────────────────────────┘
┌─ 後端能力（P1）：TG 與網頁共用 ────────────────────────────────┐
│ 具名動作 API │ 口說卡 delete_entry／add_audio │ 頭像 │ 卡面開關 │
│ AI 話題服務與 API │ 筆記詳情帶指紋與開關狀態                      │
└────────────────────────────────────────────────────────────┘
```

- **後端能力**是 handler 的具名動作或服務函式。TG 原本自己寫的流程（`_handle_delete_entry`、`_set_text_mask`、隱藏開關、`_send_topics` 的讀取與呼叫）改成呼叫這些能力，TG 只剩對話與按鈕。
- **前端能力**是可以單獨使用的元件與 API 方法，先從一般入口接上（編輯視窗、卡片頁按鈕）。
- **攔截**只做「認出深連結 → 交給路由表 → 呼叫前端能力」，不含任何業務規則。

## 5. 設計決策

### D1 攔截在 iframe 裡依名單決定，名單由網頁提供

不採用「全部攔下，再由網頁決定要不要開 TG」。原因：

- 攔下之後再開 TG，就要由網頁呼叫 `window.open`。這發生在 postMessage 的非同步處理裡，離開了使用者點擊的那一刻，可能被瀏覽器當成彈出視窗擋掉（Safari 特別嚴格）；手機上的 `tg://` 連結也要另外處理。
- 一旦漏掉某種情況，就會變成「點了沒反應」，比現在更糟。

做法：

1. 網頁的深連結路由表（§7.2）是唯一的決策來源，列出網頁處理的動作。
2. 建立卡面時，網頁把這份動作名單和 nonce 一起注入橋接腳本。
3. 橋接腳本在 capture 階段攔點擊：連結是 `t.me`／`tg://` 而且動作在名單內，才 `preventDefault`，並把 `start` 參數 postMessage 給網頁；不在名單內的完全不碰，瀏覽器照原本的方式開 TG。

所以「網頁沒做就開 TG、不提示」是預設行為，不需要任何程式。之後多做一個動作，只要在路由表加一筆。

### D2 能力只有一份：TG 改呼叫同一個能力

- 口說卡的刪除、加音檔，人脈卡的開關、話題，規則都放在 handler 動作或服務函式，TG 的 handler 只處理對話。
- 這次會改到 TG 的程式，但 TG 的行為不變；用 TG 既有的測試確認。

### D3 具名動作 API 是通用的，不為每個動作開端點

```text
POST /api/v1/handlers/{handler}/notes/{note_id}/actions/{action}
```

- body 是動作參數；經 `NoteService.run_action`（能力檢查、寫入後同步），並和其他端點一樣檢查筆記歸這個 handler。
- 回應是修改後的完整筆記（`GenericNoteDetail`）加同步提醒，網頁直接拿來更新畫面，不必再讀一次。
- 參數驗證用各動作的 Pydantic 模型。人脈卡已經有（`_ActionParams`）；口說卡目前是手寫的 dict 檢查，補上模型。驗證失敗回 422，和建卡一致。
- 動作參數裡的媒體檔：handler 宣告哪些動作的哪些參數是媒體（例如 `add_audio` 的 `audio`、`avatar`），API 沿用 `media_commit`：動作成功才把暫存檔存進 Anki，失敗時 Anki 不變。
- 哪些動作開放給網頁：`GET /handlers` 的 `capabilities.actions` 已經列出，網頁照它決定按鈕是否可用。（實作改看同一個回應的 `action_schemas`：它排除只給 TG 的 `INTERNAL_ACTIONS`，也帶各參數的可選值，見 §12 P1、P2。）

### D4 卡面開關由 handler 宣告，網頁不知道標籤名稱

- 人脈卡的「AI 內文不遮名字」和「卡面隱藏某欄位」都存在標籤裡。網頁如果自己判斷標籤名稱，就會和後端的 `TEXT_UNMASKED_TAG`、`HIDDEN_TAG_PREFIX` 各寫一份。
- 做法：handler 宣告「卡面開關」（名稱、是否針對某個欄位、標籤怎麼對應），由 handler 讀寫標籤：
  - 筆記詳情多一個 `toggles`：每個開關目前是開是關（例如 `{"name": "text_unmasked", "field": null, "on": false}`、`{"name": "hidden", "field": "Nickname", "on": true}`）。
  - 一個具名動作 `set_toggle`（參數 `name`、`field`、`on`）。
- TG 的 `_set_text_mask` 與欄位隱藏開關改呼叫 `set_toggle`。
- 不開放任意改標籤：只能切換 handler 宣告的開關。

### D5 筆記詳情帶 JSON 項目的指紋

- 卡面上的序號可能過時，所以深連結帶「序號＋指紋」，後端用 `resolve_index` 找到同一筆。
- 網頁要「打開編輯視窗並定位到那一筆」時，也要用指紋比對。指紋演算法目前有兩份（後端 `item_fingerprint`、模板的 `itemFingerprint`），不在前端再寫第三份。
- 做法：`JsonFieldState` 多一個 `fingerprints`（和 `items` 一一對應），由後端計算。前端定位與呼叫動作時直接用它。

### D6 AI 話題：同步請求，不佔建卡槽位

- 話題只讀不寫，不是草稿，不經過全站的建卡槽位（`CreateSession`），也不需要背景工作與輪詢。
- `POST /api/v1/handlers/person_profile/notes/{note_id}/topics`：同步呼叫，約半分鐘，回傳 `LLMPersonTopicsResult`（分析與 3–5 個話題，名字已換回）。
- 讀卡片、依開關決定遮不遮名字、呼叫 `suggest` 抽成一個服務函式，TG 的 `_send_topics` 與 API 共用。
- LLM 失敗的錯誤訊息沿用 TG 的分類（提示詞模板錯誤、LLM 服務失敗、格式不符）。

### D7 深連結的格式只解析一次，兩邊用同一份測試案例

- 前端需要把 `start` 參數拆成動作、欄位、序號、Card_ID（格式見 `DeepLinkParser`）。這是很薄的一層，前端寫一個對應的解析函式。
- 為了不讓兩邊漸行漸遠，把測試案例放在一份共用的 JSON（例如 `shared/deep_link_cases.json`，含各種動作、壞格式、舊版 `gen_`），後端的 pytest 與前端的 vitest 都讀它。CI 的 lint／測試 job 每次都跑（路徑過濾只決定要不要重建映像、部署），所以改這份案例一定會被前後端的測試跑到；不把它加進路徑過濾，免得只改測試案例也重建、部署前後端。動作參數也照同一個做法放一份 `shared/web_action_requests.json`（§12 總結審查）。

## 6. 能力清單

### 6.1 後端（P1）

| # | 能力 | 內容 | 重用／改動 |
|---|---|---|---|
| B1 | 具名動作 API | D3 的端點；動作參數模型；動作的媒體參數經 `media_commit` | 重用 `NoteService.run_action`、`_owning_handler`、`media_commit` |
| B2 | 口說卡 `delete_entry` | 刪一筆：`Recordings`、`References`、`Prompt_Audios` 與三語卡的 `_XX` 欄位；序號是數字或 `last`，越界回明確的錯誤 | 規則從 `_handle_delete_entry` 搬進口說 handler；TG 改呼叫它；`delete_recording` 的呼叫端一併換掉 |
| B3 | 口說卡加音檔 | `add_audio` 的參數模型（`field_name`、`index`、`audio`、`speaker`、`avatar`）；系統頭像清單 `GET /api/v1/avatars` 與頭像圖檔；自訂頭像走暫存上傳 | 重用 `add_audio`；TG 把「存頭像進 Anki 媒體」抽成共用函式 |
| B4 | 卡面開關 | D4：handler 宣告開關、筆記詳情的 `toggles`、`set_toggle` 動作；人脈卡宣告 `text_unmasked`、`hidden`（可隱藏的文字欄位與照片） | TG 的 `_set_text_mask` 與隱藏開關改呼叫它 |
| B5 | AI 話題 | D6：服務函式＋同步 API | 重用 `person_profile_topics.suggest`；TG 的 `_send_topics` 改呼叫服務函式 |
| B6 | 項目指紋 | D5：`JsonFieldState.fingerprints` | 重用 `item_fingerprint` |

人脈卡的一鍵動作（`set_followup_status`、`set_history_status`、`set_hidden`、`remove_item`）已經是具名動作，有了 B1 就能從網頁呼叫，不需要另外做。

### 6.2 前端（P2）

| # | 能力 | 內容 | 一般入口 |
|---|---|---|---|
| F1 | API 方法 | `runNoteAction(handler, noteId, action, params)`、`suggestPersonTopics(noteId)`、`listAvatars()`；型別跟著後端的 schema | — |
| F2 | 編輯視窗定位 | `CardDetailModal` 接受「要定位的欄位與那一筆的指紋」：打開後捲到那一欄、標出那一列；`JsonFieldEditor` 支援標出指定的一列 | 編輯視窗 |
| F3 | 人脈卡項目選單 | 一筆的操作：隱藏／顯示、劃掉／取消劃掉（職位是離職／恢復現職）、標成完成、刪除（`ConfirmDialog`）、修改（交給 F2）。依清單種類只顯示適用的項目，和 TG 的長按選單相同 | 編輯器每一列的「⋯」 |
| F4 | 人脈卡欄位選單 | 修改（交給 F2）、卡面隱藏開關（B4）；照片另有「換照片」（實作沒有選單：欄位本來就能直接修改，旁邊只放隱藏開關，見 §12 P2） | 編輯器的文字欄位與照片 |
| F5 | 加音檔對話框 | 上傳音檔（沿用 `MediaField` 的上傳）、選頭像（系統頭像或上傳圖片）、輸入說話者；送出呼叫 `add_audio` | 口說卡的編輯視窗 |
| F6 | 刪除一筆 | 確認後呼叫 `delete_entry` | 口說卡的錄音清單 |
| F7 | AI 話題對話框 | 等待中的狀態（約半分鐘）、分析與話題、「再想一次」、遮名字開關（B4） | 卡片頁人脈卡的「AI 分析與話題」按鈕（和「AI 整理」並排） |

各元件只依賴 F1 的 API 方法與筆記資料，不知道自己是從卡面還是一般入口打開的。

## 7. 攔截（P3）

### 7.1 橋接腳本

- 建立卡面時把網頁處理的動作名單注入橋接腳本（和 nonce 一起）。
- 在 `window` 的 capture 階段攔 `click`：
  1. 往上找到 `<a href>`；網址是 `t.me/...?start=` 或 `tg://resolve?...&start=` 才處理。
  2. 取出 `start` 參數的動作前綴；不在名單內就什麼都不做。
  3. 在名單內：`preventDefault`、`stopImmediatePropagation`，postMessage `{ type: 'anki-deep-link', start }`。
- 模板的三種跳法都會經過這裡：一般連結、人脈卡長按時的 `a.click()`（程式觸發的點擊一樣有 capture 階段）、口說卡「先存檔再改網址」的 body 監聽器（它在 body 的 capture 階段，`window` 的 capture 比它早）。
- 和 `guiBrowse` 一樣檢查使用者真的點過（`navigator.userActivation`），不接受模板自己發出的跳轉。觸控長按另外處理，見 §12 總結審查。

### 7.2 深連結路由表

- 一個模組（例如 `lib/deepLinks.ts`）：D7 的解析函式，加上「動作 → 處理方式」的表。名單就是這張表的鍵。
- 處理方式只呼叫 P2 的元件，例如下表。**實作以 §12 P3 的表為準**：名單是另一個陣列（型別檢查保證每一個都有處理）；`pfld` 是定位到那一欄（F4 沒有選單）；`pmask` 完成後以提示顯示目前狀態。

| 動作 | 網頁的處理 |
|---|---|
| `padd` | F2：打開編輯視窗，定位到那一欄並新增一列 |
| `psec` | 區塊只有一欄時同 `padd`；多欄時先選要加哪一欄 |
| `pitm` | F3：打開那一筆的項目選單 |
| `pdone`、`pend` | F3 的對應操作，確認方式和 TG 相同 |
| `pdel`、`pedit` | F3 的刪除、修改 |
| `pfld` | F4：打開欄位選單 |
| `pview` | F2：打開編輯視窗 |
| `pphoto` | F2：定位到照片欄 |
| `ptopic` | F7 |
| `pmask` | B4 的 `set_toggle`，完成後顯示目前狀態 |
| `del` | F6 |
| `addaudio` | F5 |

- `rec`、`ttsaudio` 不在表裡，所以不攔。

### 7.3 網頁收到之後

- `CardFrame` 收到 `anki-deep-link` → `CardViewPanel` 的 `onDeepLink` → 路由表。
- 網頁本來就知道目前顯示的是哪張筆記，不用 Card_ID 去查；只比對 Card_ID 和目前筆記的一致，不一致時顯示錯誤（這時已經攔下來了，不能再改開 TG）。
- 操作完成後重新讀這張卡片，卡面跟著更新。

## 8. 實作順序

| 階段 | 內容 | 完成的樣子 |
|---|---|---|
| P1 | 後端能力 B1–B6；TG 對應流程改呼叫它們 | 新 API 有測試；TG 的既有測試全過，行為不變 |
| P2 | 前端能力 F1–F7，接上一般入口 | 不經過卡面也能完成每一種操作；元件有測試 |
| P3 | 橋接腳本與路由表（§7） | 卡面上的按鈕在網頁處理；`rec`、`ttsaudio` 照舊開 TG |
| P4 | 驗收（§10） | 逐一點過每種按鈕 |

P1、P2 可以各自一個 PR；P3 在 P1、P2 合併後開始。

## 9. 風險與未知

- **TG 行為回歸**：P1 會改 TG 的刪除、開關、話題流程。靠既有測試與 P4 在 TG 上實際點過確認。
- **改 Anki 的資料**：驗收要在真的 Anki 上新增、刪除、切換開關，動手前先問使用者用哪張卡（或先建測試卡）。
- **話題請求的時間**：同步請求約半分鐘；Cloudflare 的回應上限是 100 秒。LLM 異常慢時可能被切斷，到時再考慮改成背景執行。
- **卡面序號過時**：卡面和資料不同步時（別處剛改過），後端的 `resolve_index` 會回「這一筆已經變了」，網頁顯示錯誤並重新讀卡片。
- **模板之後新增的深連結**：不在路由表就照舊開 TG，不會壞；要搬到網頁時再加一筆。

## 10. 驗收

- [x] P1：新 API 的測試（成功、參數錯誤 422、筆記不歸這個 handler、動作不開放、媒體檔在失敗時不寫入）
- [ ] P1：TG 的刪除錄音、加音檔、遮名字開關、欄位隱藏、AI 話題，行為和改之前一樣（既有測試全過，改寫的 TG 測試改成經過真的 NoteService；還沒在 TG 上實際點過，見 §12 的行為差異）
- [x] P2：每個前端能力從一般入口完成一次（接假 Anki 的真實後端，在瀏覽器點過；見 §12）
- [ ] P3：卡面上每種網頁處理的動作各點一次，結果正確，沒有開 TG（假後端的卡面已點過主要幾種，見 §12；真的模板要在 P4 點）
- [x] P3：`rec`、`ttsaudio` 點了照舊開 TG，沒有提示（假卡面的 `rec` 照舊送出 t.me 連結；`ttsaudio` 同樣不在名單）
- [x] P3：手機寬度（`tg://` 連結）同樣正確（假卡面的 `tg://` 連結在手機寬度攔下、打開加音檔）
- [x] 前後端測試、型別檢查、建置全過

## 11. 已決定（2026-11-29，全部照建議）

| # | 問題 | 決定 |
|---|---|---|
| Q1 | 攔截方式：iframe 依名單決定（D1），還是全部攔下再由網頁決定開不開 TG | D1 |
| Q2 | 能力是否都要有一般入口（§6.2 最右欄），還是只從卡面用 | 都要：P2 才能單獨驗收，也才是真的重用 |
| Q3 | `pend`、`pdone`、項目選單的刪除，網頁要不要和 TG 一樣先確認 | 和 TG 一致：刪除、標成完成先確認（TG 的 `_confirm_delete`、`_confirm_done`）；劃掉直接做（TG 的 `_set_history_status` 不確認，可以取消劃掉） |
| Q4 | 加音檔對話框只收上傳檔案，還是也能直接用麥克風錄（TG 可以傳語音訊息） | 只收上傳檔案；網頁的麥克風留給發音評分 |
| Q5 | 深連結的共用測試案例放哪裡（D7） | 根目錄 `shared/deep_link_cases.json`，前後端的測試都讀它 |
| Q6 | 口說卡的 `delete_recording` 要不要由 `delete_entry` 完全取代 | 取代，呼叫端一併改掉，不留兩個做同一件事的動作 |

## 12. 實作紀錄

### P1 後端能力（2026-11-29，分支 `claude/card-face-deep-links-p1-dc2335`）

**做了什麼**

| # | 內容 | 位置 |
|---|---|---|
| B1 | `POST /api/v1/handlers/{handler}/notes/{note_id}/actions/{action}`，body 是動作參數，回 `NoteActionResponse`（`GenericNoteDetail` 加 `sync_warning`） | `api/handlers.py`、`NoteService.run_note_action` |
| B1 | handler 宣告 `ACTION_PARAMS`（每個動作一個 `ActionParams` 子類別，handler 經 `parse_action` 用同一個模型）與 `ACTION_MEDIA`（媒體參數 → `audio`／`image`／`avatar`）；registry 的檢查見 `registry._action_problems` | `task_handlers/base.py`、`registry.py` |
| B2 | 口說卡 `delete_entry`（對話卡：`Recordings`、`References`、`Prompt_Audios`；三語卡：`Prompt_Audios`、`Recordings_XX`、`References_XX`），取代 `delete_recording`；規則在 `speaking_actions.locate_entry` | `task_handlers/shared/speaking_actions.py` |
| B3 | `add_audio` 的參數模型（兩種口說卡各自檢查欄位與位置）；`GET /api/v1/avatars`、`GET /api/v1/avatars/{filename}`；`avatar_service`（內建頭像清單、存進 Anki、TG 自訂照片存檔） | `api/avatars.py`、`services/avatar_service.py` |
| B4 | `CardToggle` 宣告、筆記詳情的 `toggles`、基底的 `set_toggle` 動作；人脈卡宣告 `text_unmasked`（`AI內文不遮名字`）與 `hidden`（`人脈卡隱藏::<欄位>`，只有 `HIDEABLE_TEXT_FIELDS`） | `capabilities.py`、`base.py`、`person_profile_handler.py` |
| B5 | `person_profile_topics.prepare`（讀卡片、決定遮不遮名字）與 `TopicsRequest.suggest`；`POST /api/v1/handlers/person_profile/notes/{note_id}/topics`，回 `LLMPersonTopicsResult`；LLM 錯誤照原本的例外種類回 422／500／502 | `services/person_profile_topics.py`、`api/handlers.py` |
| B6 | `JsonFieldState.fingerprints`（和 `items` 一一對應） | `note_service.json_field_state` |

外語糾錯卡的 `add_audio` 也補了參數模型（`Answer_Audios`、`Phrase_Audios`），因為 registry 要求每個動作都有模型。

和 D3 的差別：網頁走 `NoteService.run_note_action`（另外檢查筆記歸屬、媒體參數的種類，並經 `media_commit`），TG 仍走 `run_action`；兩者執行的是同一個 handler 動作。REST 層先以 `validate_note_action` 驗證，只有這一步轉成帶 `loc` 的 422，寫入之後才拋的 `ValidationError` 照樣是 500。

網頁的媒體參數只收那個種類的上傳（`POST /media`）、頭像另收內建頭像，或空白；其他名稱回 422 `MEDIA_FIELD_INVALID`。`delete_entry` 帶 `expected`（看到的那一筆），序號指到別筆時不刪（409）；網頁一定要帶（`WEB_REQUIRED_PARAMS`，少了回 422），TG 可以省略。`add_recording` 只給 TG 的評分流程（`INTERNAL_ACTIONS`），網頁呼叫回 400。網頁的動作 API 先檢查筆記存在、歸這個 handler，才檢查參數：筆記有問題時一律回 404／400，不會因為 body 不對而先回 422。

**TG 改成呼叫同一份能力**

- 刪除連結（`commands._handle_delete_entry`）：先以 `NoteService.check_action` 確認這張卡能刪這一欄、序號格式對，再用 `locate_entry` 找出那一筆（刪完要顯示），最後 `run_action("delete_entry")`。
- 加音檔：`callbacks._execute_final_update` 不再自己存頭像，改由 `add_audio` 動作呼叫 `avatar_service.store_avatar`；頭像清單與 TG 自訂照片存檔改用 `avatar_service`。
- 遮名字（`_set_text_mask`）、卡面隱藏（`_set_field_hidden`）：改呼叫 `run_action("set_toggle")`。
- AI 話題（`_send_topics`）：改用 `topics_service.prepare` 與 `request.suggest`。

**和改之前不同的地方（都是格式不對或卡片過時的邊緣情況）**

- `add_audio` 加到不存在的參考回答（`References` 空的或序號超出範圍）：以前默默什麼都沒寫、TG 照樣回「已上傳」；現在回「那一筆不在了」（409），TG 顯示寫回失敗。
- `add_audio` 的欄位不認得：以前把清單原樣寫回；現在參數錯誤。外語糾錯卡的欄位限定為 `Answer_Audios`、`Phrase_Audios`。
- TG 刪除連結的序號不是數字也不是 `last`、或欄位不是這種卡能刪的（例如對話卡的 `Recordings_JA`）、或不是口說卡：以前分別回「這筆資料已不存在」「已經沒有資料」或照樣刪；現在都回「這個刪除連結不支援，請回 Anki 重新點」。模板產生的連結不會有這幾種情況。
- TG 刪除時帶上剛讀到的那一筆：讀完到刪除之間別處刪過前面一筆、序號指到別筆時，以前會刪到下一筆，現在回「這筆資料已不存在」。
- `add_recording` 的錄音改以 `RecordingItem` 驗證：沒有 `recording` 以前原樣寫回、`{}` 以前略過，現在都是參數錯誤（TG 的語音流程本來就送完整的 `RecordingItem`）。
- 對話卡 `Prompt_Audios` 的位置不是數字、`last`、`none`：以前接在最後，現在是參數錯誤。數字超過筆數仍接在最後（`list.insert`）。
- 對話卡與三語卡的 `execute_update` 不再處理 `update_fields`（能力本來就沒開放，只是直接呼叫的路徑拿掉了）。
- TG `add_audio` 參數錯誤以前是 `ValueError`（接不住、往上拋），現在是 `InvalidNoteFieldsError`，顯示「寫回失敗」。
- 說話者名稱最長 200 字；TG 超過時請使用者再輸入一次（狀態留著，不必重新上傳）。
- 內建頭像讀不到時，TG 回「頭像檔讀取失敗」並記下堆疊。
- 頭像目錄裡檔名含空白、括號等卡片存不下的圖，不再列在 TG 與 `GET /avatars`（會記 warning）；以前列得出來，選了也能寫。
- TG 的自訂照片會存進 Anki 兩次（存檔一次，`add_audio` 再一次，內容相同）。
- 頭像目錄改成以模組位置算出的絕對路徑（`app/assets/avatars`）：舊的相對路徑在工作目錄不是 `backend/` 時找不到頭像。
- 網頁上傳的自訂頭像只經暫存區存進 Anki，不像 TG 的照片那樣加進頭像清單。
- TG 使用者的自訂照片（`avatar_<chat_id>_<時間>.jpg`）只在 TG 能選：`GET /avatars` 不列、不給圖，網頁加音檔也不能用（`avatar_service.web_avatars`）。
- 外語糾錯卡的 `add_audio` 收下 TG 上傳流程另外送的 `index`、`speaker`、`avatar`（不使用），和以前一樣能寫。
- 人脈卡切換開關不更新 `Updated_At`（和 TG 原本一樣，只加減標籤）。

**驗證**

```powershell
cd backend
python -m ruff check app scripts tests
python -m pytest tests -q
```

- 後端 2844 項測試通過（原本 2747 項；新增 `tests/test_note_actions_api.py`；TG 刪除連結、說話者名稱、registry 的動作宣告與卡面開關的檢查另補）。
- 改寫的 TG 測試（刪除連結、遮名字、卡面隱藏）改成經過真的 `NoteService` 與 handler，檢查最後加減的標籤、寫回的 JSON 與同步。
- 沒有連真的 Anki，也沒有呼叫 LLM（話題的測試把 `suggest` 換掉）。

**多面向審查（code、tests、errors、comments、types）後的修正**

- Critical：動作 API 的 `except ValidationError` 包住整個流程，寫入之後的解析錯誤會被報成「參數錯了」的 422，使用者可能重送：拆成 `validate_note_action`，只有它轉成 422。
- 媒體參數不檢查種類（音檔欄可以填圖片）、網頁可以填不存在的檔名：`ACTION_MEDIA` 改成參數 → 種類，網頁入口檢查。
- `delete_entry` 只看序號，連點或別處刪過會刪到下一筆：加選填的 `expected`；TG 也帶上，回覆顯示的一定是真正刪掉的那一筆。
- 網頁話題 API 的模板錯誤只有一行 warning：記下堆疊。OpenAPI 的錯誤碼寫錯（應為 `LLM_GENERATION_FAILED`）。
- 型別：handler 經 `parse_action` 用宣告的模型（不會和事前驗證不同步）；body 帶 `action` 回 422；`CardToggle` 建立時擋空白（AnkiConnect 以空白切標籤）、registry 擋兩個開關共用標籤；`fingerprints` 改成必填；`LangCode` 改成正式的 `Literal`；`index` 只收真的整數；位置規則只剩 `AUDIO_SLOT_PATTERN` 一份；媒體檔名規則只剩 `MEDIA_FILE_NAME_PATTERN` 一份，也不收 `.`、`..`。
- 錯誤處理：TG 讀頭像失敗分開處理、刪除連結被拒時記 log、刪除時欄位壞掉回「資料無法解析」、外語糾錯卡不支援的動作改成業務錯誤、頭像在列出到讀檔之間被刪回 404。
- 註解：`execute_update`、`run_note_action` 的契約與 Raises 補齊；拿掉指向已不存在的 `delete_recording` 與「以前」的說法。
- 測試補強：媒體種類錯配、四種加音檔位置都會存內建頭像、每個宣告的開關都能切換、帶 `expected` 連刪兩次、TG 讀完到刪除之間被改、非口說卡的刪除連結、寫入後的 `ValidationError` 是 500、模板錯誤 500 並記堆疊、`avatar_path` 只認清單上的名稱。
- 沒有採納：speaking 卡的項目指紋（`item_fingerprint` 是人脈卡的鍵，改用 `expected`）。

**`/code-review` 後的修正**

- 網頁可以不經評分寫入錄音：handler 宣告 `INTERNAL_ACTIONS`，口說卡的 `add_recording` 只給 TG，網頁呼叫回 400。
- 網頁刪除不帶 `expected` 時可能刪到位移後的別筆：handler 宣告 `WEB_REQUIRED_PARAMS`，口說卡的 `delete_entry` 在網頁一定要帶 `expected`。
- 外語糾錯卡的 TG 上傳語音被新模型擋下：模型收下 `index`、`speaker`、`avatar`（不使用）。
- 參數錯誤的 422 比筆記不存在、不歸這個 handler 先回：`validate_note_action` 先查筆記，再查參數。
- 頭像 API 會列出 TG 使用者的照片（檔名帶 chat ID）：網頁只用 `web_avatars`。
- registry 另外檢查 `INTERNAL_ACTIONS`、`WEB_REQUIRED_PARAMS` 宣告的動作與參數存在；補對應的測試。

### P2 前端能力（2026-11-29，同一個分支）

**做了什麼**

| # | 內容 | 位置 |
|---|---|---|
| F1 | `runNoteAction`、`suggestPersonTopics`（逾時 100 秒，對齊 Cloudflare 的上限）、`listAvatars`、`getAvatar`；型別 `NoteActionResponse`、`CardToggleState`、`AvatarInfo`、`PersonTopicsResult`，`JsonFieldState.fingerprints`、`GenericNoteDetail.toggles`、`HandlerInfo.action_schemas` | `api/client.ts`、`types/api.ts` |
| — | `useNoteAction`：執行動作，成功時把回應的筆記放進 `['note', id]` 的快取（編輯視窗直接換成新內容），重新整理卡面與清單，提示同步失敗；409 時重新讀筆記 | `hooks/useNoteAction.ts` |
| — | 網頁的規則集中在一個 lib，並有測試：`locateItem`（和後端 `resolve_index` 相同的判斷）、`personItemMenu`、`audioTargets`、`deletableEntries`、`insightSections`、`findToggle` | `lib/noteActions.ts` |
| F2 | `CardDetailModal` 多一個 `focus`（欄位、序號、指紋、是否新增一筆）：打開後捲到那一欄、文字欄位放上游標；`JsonFieldEditor` 標出那一筆（`highlightIndex`），或打開時新增一筆（`addOnOpen`）。指紋對不上時提醒「卡面上的這一筆已經變了」。卡片頁保留 `fieldsFocus`，P3 的路由表直接用 | `CardDetailModal.tsx`、`JsonFieldEditor.tsx`、`CardViewPanel.tsx` |
| F3 | 人脈卡每一筆的「⋯」：和 TG 長按一筆相同的選單（在卡面隱藏／顯示、劃掉／取消劃掉、職位的離職／恢復現職、待追蹤的標成完成／改回進行中、目標的達成／放棄／重開、修改、刪除）。刪除與標成完成先確認；清單有未儲存的修改時先不能用 | `components/notes/PersonItemMenu.tsx` |
| F4 | 能在卡面隱藏的欄位（後端的 `toggles`）旁邊有「在卡面隱藏／顯示」；照片也有。欄位有未儲存的修改時先不能按（動作會把整張筆記換成回應） | `components/notes/CardToggleButton.tsx` |
| F5 | 加音檔對話框：選位置（正面語音；三語卡每個語言一條；每一筆參考範本）、上傳音檔（`MediaField` 新增 `recordable={false}`，不顯示錄音，計畫書 Q4）、選內建頭像（有縮圖）或上傳圖片、說話者（選內建頭像時預設是它的名字） | `components/notes/AddAudioDialog.tsx` |
| F6 | 口說卡的清單（錄音、參考範本、正面語音）：每一筆可刪（先確認，帶 `expected`），參考範本旁有「加音檔」；空的清單合併成一行；這些欄位的原始 JSON 不再顯示 | `components/notes/SpeakingLists.tsx` |
| F7 | 卡片頁人脈卡多一個「AI 分析與話題」按鈕：側邊對話框，打開就分析（約半分鐘），顯示分析與話題（標題和 TG 相同），「再想一次」，遮名字開關（`text_unmasked`，下次分析生效）。開發模式的 StrictMode 不會因此呼叫兩次 LLM | `components/notes/PersonTopicsDialog.tsx` |

**後端的小補充**（讓網頁不必自己寫規則）

- `GET /handlers` 帶 `action_schemas`：網頁能呼叫的動作的參數 JSON Schema（不含 `action`、不含只給 TG 的動作；`WEB_REQUIRED_PARAMS` 列為必填）。網頁從這裡讀 `delete_entry`、`add_audio` 能用哪些欄位。
- 筆記詳情的 `json_fields` 帶所有 JSON 欄位（handler 的 `JSON_FIELDS`）解析好的內容，不只能以表單編輯的那些；口說卡宣告了 `JSON_FIELDS`（錄音、參考範本、正面語音），網頁才列得出清單。能不能以表單編輯仍看 `json_field_specs`。

**驗證**

```powershell
cd frontend
npx tsc -b
npx vitest run
npx eslint .
npm run build
```

```powershell
cd backend
python -m ruff check app scripts tests
python -m pytest tests -q
```

- 前端 509 項測試（新增 `lib/noteActions.test.ts` 19 項）、tsc、build 通過，eslint 沒有錯誤（18 個既有的 warning，沒有新增）；後端 2846 項測試通過。
- 用真實的 FastAPI app、只把 AnkiConnect 換成記憶體裡的假 Anki（AI 話題回固定的假結果，不呼叫 LLM）在瀏覽器點過：人脈卡的卡面隱藏開關、待追蹤的「⋯」→ 標成完成（確認後狀態變成已完成）、對話卡的清單與刪除、加音檔（選位置、上傳、選內建頭像、說話者自動帶入，寫入的內容正確）、三語卡的清單與刪除、AI 話題與遮名字開關（切換後再分析，後端收到不遮）。
- 點的時候抓到一個錯：待追蹤與目標的動作不收 `field`，網頁原本有送，被後端 422 擋下；已修正並補測試。
- 沒有連真的 Anki；F2 的定位在 P2 當時還沒有實際的入口（只有 `focus` 參數），P3 的卡面連結才用到它。

### P3 攔截（2026-11-29，同一個分支）

**做了什麼**

- **解析與路由**（`frontend/src/lib/deepLinks.ts`，有測試）：
  - `deepLinkStart`：從 `https://t.me/…?start=`（也收 `telegram.me`）或 `tg://resolve?…&start=` 取出 `start` 參數；會原樣注入卡面 iframe。
  - `parseDeepLink`：和後端 `DeepLinkParser` 相同（Card_ID 可以含 `-`、舊版 `gen_`、不認得的前綴回 null）。
  - `WEB_DEEP_LINK_ACTIONS`：§7.2 的名單（不含 `rec`、`ttsaudio`）。
  - `planDeepLink`：每種動作對到 P2 的能力，見下表；Card_ID 對不上目前的筆記時是錯誤。
- **D7 共用案例**：`shared/deep_link_cases.json`。後端 `tests/test_deep_link_cases.py` 與前端 `src/lib/deepLinks.test.ts` 都讀它；後端另外檢查每個認得的前綴都有案例。
- **橋接腳本**（`lib/ankiFrame.ts`）：建立卡面時注入名單（只收英數字）。在 `window` 的 capture 階段攔點擊，往上找到 `<a href>`，符合下面三個條件才 `preventDefault`、`stopImmediatePropagation`，並送出 `anki-deep-link`：
  - 是 TG 連結。
  - 動作在名單內。
  - 使用者真的點過（`navigator.userActivation`；沒有這個 API 的瀏覽器照樣攔）。總結審查後另外接受「手指或滑鼠此刻還按在卡面上」，見下方總結審查。

  其他連結完全不碰。網頁端只收不超過 256 字元的 `start`。`CardFrame` 有 `onDeepLink` 才交出名單，沒有時卡面照舊。
- **卡片頁**（`hooks/useCardDeepLinks.tsx`）：收到連結後流程如下：
  1. 重新讀這張筆記（卡面可能過時）。
  2. 比對 Card_ID。
  3. 依計畫打開編輯視窗定位、執行動作（需要時先確認）、打開加音檔或 AI 話題。
  4. 動作完成後，卡面跟著重新讀取（`useNoteAction`）。

| 動作 | 網頁的處理 |
|---|---|
| `pview` | 打開編輯視窗 |
| `padd` | 打開編輯視窗、在那一欄新增一列並標出 |
| `psec` | 區塊只有一欄時同 `padd`（文字欄位是放上游標修改）；多欄時先選（`FieldChooser`，標題用清單的中文名） |
| `pitm` | 定位到那一筆、標出並展開它的選單 |
| `pdone` | 確認後標成完成 |
| `pend` | 直接劃掉（職位是標成離職） |
| `pdel` | 確認後刪除 |
| `pedit`、`pfld`、`pphoto` | 定位到那一欄（欄位旁有卡面隱藏開關；照片欄可以換照片） |
| `pmask` | 切換內文遮名字（連結的 `on` 是切換後要遮） |
| `ptopic` | AI 分析與話題 |
| `del` | 確認後刪掉那一筆（`last` 換成實際序號，帶上看到的那一筆） |
| `addaudio` | 加音檔對話框，預選那個位置（`none` 是正面語音最後） |

**後端的小補充**：`psec` 的區塊 → 欄位對照原本只在 TG（`view.SECTION_FIELDS`）。現在搬到 `schemas/person_profile.PERSON_CARD_SECTIONS`：人脈卡 handler 宣告 `CARD_SECTIONS`，經 `GET /handlers` 的 `card_sections` 給網頁，TG 沿用同一份。

**修掉的問題**：卡面的「＋」新增一列原本用「只跑一次」的 effect。開發模式 StrictMode 把 effect 跑兩次時，第二次「回到讀取時的內容」會蓋掉那一列，筆記重新讀取時也會。改成在「回到讀取時的內容」裡就接上那一列，直到儲存或放棄修改為止。

**驗證**

```powershell
cd frontend
npx tsc -b
npx vitest run
npx eslint .
npm run build
```

```powershell
cd backend
python -m ruff check app scripts tests
python -m pytest tests -q
```

- 前端 554 項測試（`deepLinks.test.ts` 43 項，`ankiFrame.test.ts` 新增 2 項）、tsc、build 通過，eslint 沒有新增 warning；後端 2871 項測試通過。
- 用 P2 的假後端（真的 app，只換掉 AnkiConnect；卡面加上和模板相同寫法的連結）在瀏覽器點過：
  - 人脈卡：
    - `pdone`：確認後標成完成。
    - `pitm`：捲到職位、標出並展開選單，顯示「離職」。
    - `psec`：多欄時先選，選學歷後新增一列。
    - Card_ID 不同：提示對不上，沒有開 TG。
    - 模板的 `a.click()`：一樣被攔下，打開待追蹤那一筆的選單（桌機滑鼠；觸控長按見總結審查）。
  - 對話卡：
    - `del`：確認對話框，內容是那一筆。
    - `tg://` 的 `addaudio`：加音檔對話框，預選正面語音。
    - `rec`：沒被攔，照舊送出 t.me 連結。
  - 手機寬度：`tg://` 連結同樣攔下。
- 沒有在真的 Anki 卡面、TG 上驗收（P4）。`pmask`、`ptopic`、`pend`、`pdel`、`pedit`、`pfld`、`pphoto`、`padd` 只有單元測試，沒有在瀏覽器逐一點過。

### 總結審查（2026-11-29，P1–P3 做完後，同一個分支）

`/multi-review all` 審 `origin/main...HEAD`，五個面向（code、tests、errors、comments、types）。這次修了全部的 Critical 與 Important；Medium 與建議留著（見最後）。

**卡面連結攔下後不能靜默**（攔下就不會再開 TG，做不到時一定要說）：

- `useCardDeepLinks`：
  - 整段處理包在 `try` 裡。網頁自己的錯會記到主控台，並提示「網頁處理這個按鈕時出錯」。
  - 讀筆記時一併讀 handler 清單（`ensureQueryData`，沿用快取，暫時性錯誤會重試）。讀不到、這種卡片沒有 handler、清單裡沒有它，各有自己的提示。原本 handler 清單還沒讀到時，會誤說成「卡面可能還沒更新」。
  - 讀取期間換了卡片時不執行，並提示。
  - 卡片還沒讀好時也提示。
- `planDeepLink`：
  - 需要 handler 的動作改成一定拿得到 handler，由呼叫端先確認。
  - 欄位壞掉時說「資料格式壞了，請在 Anki 修正」，不說成「卡面過時」或「沒有資料」。編輯視窗的定位也一樣。
- AI 話題的錯誤看 `error_code`：只有 `TEMPLATE_ENGINE_ERROR`／`TEMPLATE_NOT_FOUND` 說「提示詞模板，重試沒用」。其他 5xx 說可以稍後再試，LLM 的錯誤照舊建議重試或換模型。

**型別**：

- `WEB_DEEP_LINK_ACTIONS` 與 `planDeepLink` 用窮舉檢查綁在一起：名單加了動作卻漏寫處理，型別檢查不過。
- `DeepLink` 加上 `kind`。
- `NoteFocus` 帶 `noteId`：編輯視窗顯示的不是那張筆記時不定位。
- 確認中的動作，型別保證有確認內容。
- 不是物件的舊資料沒有 `expected` 可送，網頁送出一定回 422：
  - 清單上改寫「網頁不能刪」。
  - 卡面的 `del` 直接說明。
- 沒有指紋的一筆不給選單。
- 後端 `CARD_SECTIONS` 進啟動檢查：區塊不能沒有欄位，欄位要在定義檔裡。

**觸控長按**：

- 問題：人脈卡長按是 `pointerdown` 後 3 秒才 `a.click()`。依規範，觸控的 `pointerdown` 不算 user activation，要放開才算，所以手機上長按時 `isActive` 多半是 false，連結會照舊開 TG。
- 修法：橋接腳本記下瀏覽器發出的 `pointerdown`（`isTrusted`，模板做不出來），放開或取消時清掉。手指此刻還按著（10 秒內）也算使用者按的。
- 驗證：沒有在真的手機上驗證，P4 要試。

**測試**：

- 新增 `shared/web_action_requests.json`，作法同 D7：
  - 前端 `actionContract.test.ts` 檢查每個產生參數的函式產生的正好是這些。這些函式有選單、深連結，還有新抽出的 `addAudioParams`、`deleteEntryParams`、`toggleParams`。
  - 後端 `test_web_action_contract.py` 用各 handler 的 `ACTION_PARAMS`（`extra="forbid"`）驗證每一筆，並檢查 `WEB_REQUIRED_PARAMS` 有帶、動作有開放給網頁。
  - P2 那次「多送 `field` 被 422 擋下」這一類錯誤，現在兩邊的測試都會抓到。
- 送到後端的參數斷言改用 `toEqual`。
- 名單內的每個動作都有路由、也在共用案例裡。
- 補了測試：
  - 三語卡的 `addaudio`。
  - 壞掉的欄位。
  - 不能刪的一筆。
  - `GET /handlers` 的 `card_sections`。
- 注入 iframe 的 `deepLinkStart` 在隔離的環境（`new Function`）用共用案例執行一次。它一旦參照模組裡的其他名稱，這個測試就會失敗。

**註解與文件**：

- 改正的註解：
  - `base.py` 的 Attributes 中英對錯位。
  - `deletableEntries` 的 `@returns`。
  - 指紋只對人脈卡有意義（後端 docstring 與前端型別）。
  - 動作 API 的說明（改指向 `action_schemas`）。
  - 橋接腳本的 D1 說明（後備路徑、長按）。
  - `PERSON_CARD_SECTIONS` 的 `EDITABLE_FIELDS` 參照。
  - `FIELD_TITLES` 有三份。
- 本計畫書：
  - D3、D7、F4、§7.1、§7.2 註明實作的做法。
  - P2 末段的「目前」改成「P2 當時」。

**留著沒做**（Medium 與建議，之後視需要）：

- `useNoteAction`：具名動作的 422 沒有記到主控台。（成功後回調丟錯被報成失敗、結果未知時不重讀筆記，已在之後的 code review 修正，見下方。）
- 逾時被說成「連不到後端」。
- 頭像圖讀取失敗時一直顯示讀取中。
- 加音檔選的位置不在了，送出鈕只灰掉、不說明。
- `padd` 指到不能編輯的欄位時，沒有說明。
- 停用原因只放在 `title`，觸控裝置看不到。
- `pdel` 的確認沒有寫出是哪一筆。
- 網頁做不到時，沒有「改用 TG」的退路。
- 讀卡時壞掉的 JSON 欄位，log 沒有 note_id。
- 橋接腳本的攔截條件、hook 的分派還沒抽成純函式測試。

**驗證**

```powershell
cd frontend
npx tsc -b
npx vitest run
npx eslint .
npm run build
```

```powershell
cd backend
python -m ruff check app scripts tests
python -m pytest tests -q
```

- 前端：575 項測試、tsc、build 通過，eslint 沒有新增 warning。
- 後端：2894 項測試通過，ruff 沒有問題。
- 用 P2 的假後端在瀏覽器點過：
  - `pdone`：出現確認。
  - Card_ID 不同：出現新的提示。
  - 模板的 `a.click()`（`pitm`）：定位帶 `noteId` 後，照樣標出並展開那一筆的選單。
- 觸控長按沒有在真的手機上試（P4）。

**總結審查後的 code review**（`/code-review`，只修重要的兩項，都在 `useNoteAction`）：

- 結果未知（5xx、沒有回應）時也重新讀筆記。原本只有 409 會重讀，寫入其實成功時，畫面還是舊內容，使用者可能再加一次音檔。
- 動作成功後，更新畫面或呼叫端的回調丟錯時只記到主控台，不再被報成失敗。react-query 把 `onSuccess` 和寫入放在同一個 try 裡，原本會接著跑 `onError`。
- 沒修的小問題：
  - `pdone`／`pend` 不限欄位，TG 有限制；模板不會產生這種連結。
  - 滑鼠在卡面外放開時，按住的狀態最多留 10 秒。
  - 人脈卡欄位壞掉的提示用原始欄位名。
  - AI 話題遇到 503／504 時提示通知管理員。
