# FEAT — 儀表板加上卡片數量統計、今日複習、複習趨勢與系統狀態

| 欄位 | 內容 |
|---|---|
| **創建日期** | 2026-11-28 |
| **性質** | 新增機能設計 + 實作工作項（後端一個彙整端點、前端改寫儀表板頁） |
| **狀態** | ✅ 完成（2026-11-29）。P1–P3 已合併並部署（PR #68）；頁首小改（拿掉說明、後端燈號綠／黃／紅）在分支 `feat/dashboard-polish`；P4（口說統計）不做，見 Q8。§7 有幾項沒在正式機逐項核對，使用者看過正式站後決定收尾。實作紀錄見 §10 |
| **範圍** | 後端：新端點 `GET /api/v1/dashboard`（各區塊分開成功／失敗）、`AnkiClient.multi` 改成 v6 子動作、短效快取、記住最後一次 AnkiWeb 同步結果。前端：`pages/Dashboard.tsx` 改寫成數個區塊（今日、卡片數量、複習趨勢、系統狀態、待處理），數字點下去帶查詢跳到卡片頁，手刻 SVG 長條圖；卡片頁多認一個 `from=dashboard` 參數 |
| **不動** | Anki 的筆記類型、欄位與卡片（只讀不寫）；資料庫（不新增資料表）；TG；卡片頁其他行為（沿用現有的 `deck`、`q` 網址參數）；`GET /api/health` 的回應形狀（CI 部署輪詢依賴它） |
| **PR / 進度** | PR [#68](https://github.com/jacky917/FluencyTides/pull/68)（P1–P3，分支 `feat/dashboard-stats`，2026-11-29 合併並部署）；頁首小改在分支 `feat/dashboard-polish`；口說統計（P4）不做 |
| **關聯** | `docs/wip/theme_toggle_light_blue_FEAT_2026-11-28.md`（D5 的狀態色 token；新 UI 只用 token，不寫色階、不寫 `dark:`）；`docs/wip/server_drafts_FEAT_2026-11-04.md`（全站一份的建卡草稿，「待處理」區塊讀它）；`docs/wip/handler_note_type_split_FEAT_2026-11-28.md`（handler 與筆記類型一對一，依卡片類型統計時依它分組）；`docs/wip/recording_eval_settings_FEAT_2026-11-26.md`（錄音評分的 `evaluated_at`、`strategy`、`models`） |

---

## 1. 問題與動機

- **儀表板只有一張卡**：`frontend/src/pages/Dashboard.tsx`（54 行）只顯示 `GET /api/health` 的 `status`，`git_sha` 拿到了也沒顯示。註解寫著「More cards can be added here for stats」，從沒加過。
- **英文佔位文字**：標題「Dashboard」、說明「Overview of your FluencyTides system status.」、「System Health」「Backend API Connection」，和其他頁的中文介面不一致。
- **要知道卡片數量得去別處**：總共幾張卡、各類型各幾張、今天要複習幾張、最近有沒有在複習，現在只能打開 Anki 或在卡片頁自己下搜尋語句。
- **系統狀態只看得到後端活著**：AnkiConnect（NAS 上）連不連得到、最後一次 AnkiWeb 同步有沒有成功、語料資料庫通不通，出問題時要到建卡失敗才發現。
- **寫死的顏色**：在線的綠燈用 `text-green-500`、`bg-green-500`，暗色主題（PR #67）下沒有對應值。

## 2. 目標與非目標

**目標**

- G1 打開網站第一頁就看得到：今天要複習多少、今天複習了多少。
- G2 卡片數量：總筆記數、總卡片數；依卡片類型（handler）、依頂層牌組；新卡／學習中／年輕／成熟／暫停；最近 7、30 天新增。
- G3 最近 30 天每天的複習數（小長條圖）。
- G4 系統狀態：後端與部署的 commit、AnkiConnect、最後一次 AnkiWeb 同步、語料資料庫、目前全域的文字／語音模型。
- G5 某一項讀不到（例如 Anki 關著）時，其他區塊照常顯示，讀不到的那塊說明原因。
- G6 數字點下去跳到卡片頁，帶好牌組與 Anki 搜尋語句。
- G7 兩種主題都正確（只用 token）、手機寬度可用。

**非目標**

- 取代 Anki 的統計頁（保留率曲線、預測、FSRS 參數、每張卡的複習歷程）。
- 寫入任何東西到 Anki（不提供「立刻複習」「解除暫停」等操作）。
- 長期歷史保存：統計都是當下向 Anki 查，不另外存快照。
- 多使用者：全站一個 Anki 帳號，和現況相同。
- 口說練習統計（D10 原本的 P4；2026-11-29 決定不做）。

## 3. 設計決策

### D1 一個彙整端點，每個區塊各自成功或失敗

- `GET /api/v1/dashboard`（掛 `verify_api_key`，和 `/cards` 相同），回傳：

  ```json
  {
    "generated_at": "2026-11-28T09:12:03+09:00",
    "today":   { "ok": true,  "data": { … }, "error": null },
    "counts":  { "ok": true,  "data": { … }, "error": null },
    "reviews": { "ok": false, "data": null,  "error": { "code": "ANKI_UNREACHABLE", "message": "無法連接到 AnkiConnect 伺服器…" } },
    "system":  { "git_sha": "…", "anki": { "reachable": false, "error": "…" }, "database": { … }, "models": [ … ], … },
    "pending": { "draft": { … }, "draft_error": null, "leeches": { "ok": true, "data": { … }, "error": null } }
  }
  ```

- 今日、數量、趨勢三塊與頑固卡各包在一個「區塊」裡（`ok`、`data`、`error`），各自 8 秒逾時（`SECTION_TIMEOUT`；一開始估 5 秒，改長一點避免收藏大時被截斷）。一塊出錯只把那塊標成 `ok: false` 加錯誤代碼，HTTP 仍是 200。
- 錯誤代碼四種：`ANKI_UNREACHABLE`（沒有回應）、`ANKI_ERROR`（Anki 拒絕了請求，多半是查詢語句或版本問題）、`TIMEOUT`、`INTERNAL`（程式錯誤，畫面只說「詳見後端 log」）。
- `system` 與 `pending` 不包成區塊、一定回得來：每一項檢查自己接住所有錯誤，連不到的服務寫在各自的欄位（`anki: {reachable: false, error: …}`），每項檢查 5 秒逾時（`PROBE_TIMEOUT`）。
- `/api/health` 不動：CI 的部署輪詢讀它，而且它不需要 API key。
- **為什麼不拆成每區塊一個端點**：前端只要一個 query、一次 loading；每個區塊的 Anki 查詢合併成一兩個 `multi`（D3），整份約 7 次往返、平行送出。缺點是最慢的區塊決定整體回應時間，靠各區塊逾時壓住。口說統計比較重，P4 另開端點（D10）。→ Q1

### D2 回應以 Pydantic schema 定義

- `backend/app/schemas/dashboard.py`：每個區塊一個 model，外層用泛型的 `Section[T]`，只經 `Section.success(data)`、`Section.failure(error)` 建立。
- 數字一律是 `Count`（`count` 加上列出那些卡的 `query`）：卡片頁的連結直接用後端給的語句，前端不另外組。
- 前端 `types/api.ts` 手寫對應型別（和現有其他端點相同做法）；區塊寫成「讀到時有 `data`、讀不到時有 `error`」的聯集型別，元件依 `ok` 分支。

### D3 Anki 的查詢：用 `multi` 一次送出

AnkiConnect 是 NAS 上的 HTTP，往返一次就有延遲，所以每個區塊需要的動作合併進 `multi`。

| 用途 | AnkiConnect 動作 | 說明 |
|---|---|---|
| 今天到期（依每日上限） | `getDeckStats`（頂層牌組） | 每個牌組的 `new_count`、`learn_count`、`review_count`，和 Anki 主畫面看到的一樣（套用每日上限）；父牌組已含子牌組，只加頂層 |
| 今天已複習 | `getNumCardsReviewedToday` | 依 Anki 自己的換日時間 |
| 每天複習數 | `getNumCardsReviewedByDay` | 回傳全部歷史的 `[日期, 數量]`，後端只取最近 30 天、沒複習的日子補 0 |
| 各種數量 | `findCards` / `findNotes` | 只取回傳 ID 的個數（見下表） |
| AnkiConnect 版本 | `version` | 順便量往返時間 |

- `AnkiClient.multi` 改成每個子動作都帶 `version` 6 與 API 金鑰，逐一拆開 `{result, error}`；子動作出錯時拋 `AnkiActionError`，訊息寫出第幾個子動作、動作名稱與參數，並記 error log。原本的 `multi` 沒有人用。
- 服務直接把動作名稱送進 `multi`，不另外在 `AnkiClient` 包統計方法。
- `getDeckStats` 只送剛從 `deckNames` 讀到的名稱：它遇到不存在的名稱可能會建立牌組。
- debug log 裡 `multi` 只記子動作名稱：每個子動作都帶著金鑰。

**數量的搜尋語句**（互斥，正常情況下加起來等於總卡片數）：

| 項目 | 搜尋語句 |
|---|---|
| 暫停 | `is:suspended` |
| 新卡 | `is:new -is:suspended` |
| 學習中（含重新學習） | `is:learn -is:suspended` |
| 年輕（間隔 < 21 天） | `is:review -is:learn prop:ivl<21 -is:suspended` |
| 成熟（間隔 ≥ 21 天） | `is:review -is:learn prop:ivl>=21 -is:suspended` |
| 最近 7 / 30 天新增 | `added:7`、`added:30` |
| 頑固卡（待處理） | `tag:leech` |

- 「21 天」是 Anki 統計頁對「成熟」的定義，固定不做成設定。
- 計數時前面加 `deck:*`，和卡片頁沒選牌組時送出的查詢完全相同（非空白的搜尋本來就涵蓋整個收藏，數量不變）；回給前端的 `query` 不含 `deck:*`，卡片頁自己會加。
- 後端算出五類的和；比總數少時多回一個「其他」。比總數多（五類出現重疊）時「其他」維持 0，並記一筆 warning。
- **大量 ID 的代價**：`findCards` 回傳整串 ID 只為了數個數；幾萬張卡時一次 `multi` 約數百 KB，NAS 上可接受，再加上 D5 的快取。若實測太慢，改成只對總數查、其他項用 `getDeckStats` 的 `total_in_deck` 推算。→ 風險 §6

### D4 統計哪些牌組、怎麼分組

- **範圍**：全部牌組（`deck:*`）。總數就是 Anki 收藏的總數，和 Anki 自己顯示的一致。→ Q2（要不要排除某些牌組，例如 `Default` 或測試用的）
- **依頂層牌組**：`get_deck_names` 取出沒有 `::` 的牌組名，每個一行：卡片數、今天到期（`getDeckStats`）。子牌組不展開（卡片頁的牌組樹已經有完整樹狀）。
- **依卡片類型**：handler 註冊表的每個 handler 有它的筆記類型；每個 handler 一行，數 `note:"A" OR note:"B"` 的**筆記數**（一張筆記在三語卡等類型會產生多張卡，用筆記數比較接近「做了幾張」的直覺）。不屬於任何 handler 的筆記類型合併成「其他」。→ Q3（筆記數還是卡片數）
- 數字旁邊標單位（「筆記」「卡」），避免兩種數字混在一起看不懂。

### D5 快取：後端 60 秒，前端手動重新整理

- 後端在記憶體裡快取整個回應 60 秒（一個 `asyncio.Lock`，同一時間只算一次；過期後第一個請求重算）。`?refresh=true` 略過快取。
- **有任何失敗就不快取**：三個 Anki 區塊、頑固卡、AnkiConnect 探測、資料庫、模型設定，只要有一項失敗，這份回應照常回傳但不留下（服務恢復後下一次請求就看得到），也會丟掉先前的快取（重新整理發現失敗之後，不會再拿到較舊、看起來正常的資料）。判斷寫在 `DashboardResponse.cacheable()`，和欄位定義放在一起。
- 不可快取時，等鎖的請求會依序各自重算；Anki 關著時連續的請求各等一次逾時。
- **建卡草稿每次重新讀**：狀態變得比快取過期還快（生成中 → 待確認），而且在記憶體裡，讀起來不花成本；快取命中時換上目前的草稿。
- 前端 React Query：`staleTime` 60 秒、切回分頁時重抓；頁首一顆「重新整理」按鈕帶 `refresh=true`，旁邊顯示「更新於 HH:MM」（`generated_at`）。背景重抓失敗時照樣顯示舊資料，旁邊加註「自動更新失敗，顯示的是舊資料」。
- 建卡、刪卡後不主動讓快取失效：最多晚 60 秒，儀表板不是即時看板。→ Q4

### D6 系統狀態區塊

| 項目 | 來源 | 顯示 |
|---|---|---|
| 後端 | 端點本身回得來 | 正常；整頁讀不到時寫「連不上」或「回應錯誤（HTTP 500）」 |
| 部署版本 | `APP_GIT_SHA`（和 `/api/health` 同一個） | 短 sha（7 碼）；`unknown` 時顯示「本機執行」 |
| AnkiConnect | `version` 動作 | 連得到／連不上、版本、往返毫秒（和 Anki 區塊同時送出，可能含排隊時間） |
| 最後一次 AnkiWeb 同步 | `AnkiClient.last_sync`（記憶體紀錄，見下） | 「3 分鐘前成功」／「3 分鐘前失敗」加訊息／「還沒同步過」 |
| 語料資料庫（MySQL） | `SELECT 1` | 連得到／連不上（只顯示錯誤的第一行，完整的寫在 log） |
| 全域模型 | 能力路由的兩個全域鍵 `*`（文字）、`*voice`（語音）目前生效的設定（`capability_route_service.list_routes`，和工具設定頁同一個來源） | 每個能力一列，點下去到工具設定頁；列不出來時說明原因（`models_error`） |

- **同步紀錄**：`AnkiClient.sync` 原本只在成功時記 `_last_sync_time`（防抖用）。另外記 `last_sync: {at, ok, error}`，每次沒被防抖略過的嘗試都寫，包括回應無法解讀之類的意外錯誤（照樣往外拋）。只存記憶體，重啟就沒有，接受。
- **Elasticsearch 不列**：網站後端執行時沒有用到 ES（只有 `backend/scripts/` 的本機腳本用），列了也只是多一個不相關的紅燈。→ Q5
- TG Bot 狀態：P1 不列（webhook 是否註冊要打 Telegram API，有額外的外部呼叫）。→ Q5

### D7 待處理區塊

- **建卡草稿**：`CreateSession.snapshot()`，全站最多一份。有的話顯示卡片類型與狀態（生成中／等你確認／生成失敗／建立中），點下去開卡片頁的建卡畫面（`createFormPath`，回到上次在卡片頁的位置再加 `new=1`）。草稿讀不到時說明原因，creator 已不在註冊表時用名稱並記 warning。
- **頑固卡**：`tag:leech` 的數量，點下去到卡片頁列出那些卡；讀不到 Anki 時說明原因。
- **暫停的卡**：和卡片數量區塊的「暫停」是同一個數字，這裡不重複列。
- 都沒有時整塊顯示「沒有待處理的事」，不藏起來（讓人知道有這個區塊）。

### D8 前端版面與互動

- 頁首：標題「總覽」；右側依序是狀態燈號、「更新於 HH:MM」與重新整理按鈕。原本標題下的一行說明拿掉（2026-11-29）。燈號（滑過時有說明，另有給螢幕閱讀器的隱藏文字）：
  - 閃爍的紅燈：最近一次讀取失敗（整頁讀不到、背景重抓或按「重新整理」失敗）。
  - 黃燈：後端讀得到，但裡面有部分服務出問題（Anki 區塊、頑固卡、建卡草稿、AnkiConnect、最後一次 AnkiWeb 同步、語料資料庫、模型設定），滑過時列出是哪些。
  - 綠燈：全部正常；灰燈：第一次讀取中。
- 區塊排列（電腦寬度兩欄、手機一欄）：
  1. **今日**與**複習趨勢**並排。今日：「新卡／學習中／複習」（今天到期，依每日上限）＋「今天已複習」。趨勢：最近 30 天長條圖，說明列寫「30 天合計」「平均每天」「連續複習 N 天」。
  2. **卡片數量**跨兩欄：總筆記、總卡片、最近 7／30 天新增；狀態分布（一條堆疊橫條＋每一段的名稱、數量與比例）；依卡片類型、依頂層牌組兩張小表。
  3. **待處理**與**系統狀態**並排（系統狀態平常都是綠的，放最下面）。
- **跳轉**：數字磚、表格的數字與名稱、狀態圖例都是連結，帶後端給的 `query` 或牌組，加上 `from=dashboard`：
  - 卡片頁看到這個標記時，這一次不套存在瀏覽器裡的卡片類型、筆記類型與層數（從第一次渲染就不套），並把它們重設、把標記從網址拿掉；否則留著的篩選會讓清單比數字少（例如層數 1 會排除所有子牌組）。
  - 網址不是空的，卡片頁也不會跳回上次的位置；「卡片」總數連到 `/cards?from=dashboard`，列出整個收藏。
  - 今日四格各自連到不套每日上限的清單：新卡 `is:new -is:suspended`、學習中 `is:learn is:due`、複習 `is:review is:due -is:learn`、今天已複習 `rated:1`（列出今天答過的卡，數字是次數）；滑過時的說明寫清楚數量可能不同。
- **讀取中**：每個區塊各自的骨架（`Skeleton`），區塊大小固定，資料回來時版面不跳。
- **區塊失敗**：區塊內顯示錯誤訊息與「重試」（重新整理整個儀表板）；其他區塊照常。整個儀表板讀不到時只顯示錯誤與系統狀態的「後端」一列。
- **顏色**：只用 token，不寫色階、不寫 `dark:`。新增 `--success`、`--warning`（名稱照主題計畫 D5，主題 P4 直接沿用）、`--chart-bar`、`--chart-bar-today`、五個 `--state-*`，亮暗各一組；狀態色只給圖示，文字用一般文字色。
- **元件**：`components/dashboard/` 下每個區塊一個檔案，共用的小元件（區塊外框、骨架、錯誤說明、數字磚、狀態列）放在 `parts.tsx`；長條圖 `ReviewBarChart` 寫在 `ReviewTrendSection.tsx` 裡。純函式（連結、時間、狀態分段、長條圖幾何）在 `lib/dashboard.ts`。

### D9 長條圖：手刻 SVG，不加圖表函式庫

- 只有一張 30 根長條的圖，手刻 SVG：量容器寬度後以像素繪製（圓角不會被拉伸）；上方兩角 4px 圓角、長條間隔 2px、有數量時最矮 2px；最大值畫一條虛線格線並標數字。
- 滑鼠滑過一欄時以 `--tint` 標出整欄，顯示自訂提示「11/27：123 次」；數量為 0 的日子也滑得到。
- 加函式庫（例如 Recharts，壓縮後約 100 KB）只為一張圖不划算；之後真的要多種圖再評估。→ Q7
- 無障礙：SVG 加 `role="img"` 與 `aria-label`（「最近 30 天的複習次數，合計 N 次」），另外有一個視覺隱藏的表格給鍵盤與螢幕閱讀器（30 根長條不各自成為 Tab 停靠點）。
- 今天那一根用和背景對比較低的同色（亮色主題較淡、暗色主題較暗），表示「今天還在進行中」，圖例也寫出來。
- 配色依 dataviz 預設色盤，亮暗兩組都用驗證腳本檢查過（卡片狀態五色依類別色盤的固定順序：藍、橘、青、紫、黃；亮色底有兩色對比低於 3:1，所以旁邊一定有名稱與數字）。

### D10 口說練習統計（P4，另開端點）— 不做

> 2026-11-29 使用者決定不做 P4，改為優化目前的 MVP。以下保留當時的設計供日後參考；若要重新啟動，語言判斷要改成沿用各 handler 的錄音評分宣告（對話卡看每張卡的 `Target_Language` 欄位，三語卡看欄位後綴），不是「看 handler 的語言」。

- `GET /api/v1/dashboard/speaking?days=30`：找出有錄音的筆記（口說類卡片的 `Recordings`、`Recordings_ZH/JA/EN` 欄位不是空的），`notesInfo` 讀出欄位，解析 JSON 成 `RecordingItem`，依 `date` 篩出最近 N 天。
- 統計：每個語言的錄音數、平均分數、最近 7 天與前 7 天的平均比較；每天的錄音數。
- 語言：三語卡看欄位後綴；沒有後綴的舊欄位看筆記類型所屬 handler 的語言。
- 代價：要讀所有口說卡的完整欄位，比 P1 重很多，快取 10 分鐘；`evaluated_at` 只有新的錄音才有，所以統一用 `date`。
- 放在第二個 PR：先確認 MVP 的版面與速度，再決定這塊要不要做、要顯示到多細。→ Q8

## 4. 改動清單

**後端**

- `backend/app/infrastructure/anki/client.py`：`multi` 改成 v6 子動作（帶金鑰、逐一拆開、錯誤寫出位置與參數）；debug log 不記 `multi` 的金鑰；`SyncRecord` 與 `last_sync`，`sync` 每次嘗試都記錄。
- `backend/app/schemas/dashboard.py`（新）：`Section[T]`、`SectionError`、`Count`、`TodayStats`、`CardStates`、`CardCounts`、`TypeRow`、`DeckRow`、`ReviewDay`、`ReviewTrend`、`AnkiStatus`、`SyncStatus`、`DatabaseStatus`、`ModelStatus`、`SystemStatus`、`PendingDraft`、`PendingItems`、`DashboardResponse`（含 `cacheable()`）。
- `backend/app/services/dashboard_service.py`（新）：各區塊的查詢、`multi` 組裝、逾時與錯誤分流、「今天」的推算與趨勢、系統探測、草稿、60 秒快取。
- `backend/app/api/dashboard.py`（新）：`GET /dashboard`；`backend/app/main.py` 以 `/api/v1` 掛上。
- 測試：`backend/tests/test_dashboard.py`（假 Anki：各區塊的數字與搜尋語句、互斥與「其他」、每個數字的語句就是計數用的語句、Anki 關著／Anki 拒絕／逾時／未預期錯誤時其他照常、系統探測與草稿出意外錯誤時仍是 200、快取命中與 `refresh`、各種失敗都不快取、快取命中時草稿仍是最新、30 天補 0、連續天數、「今天」的推算、`multi` 的封裝與錯誤、log 不含金鑰、同步紀錄、真實 app 要 API key）。

**前端**

- `frontend/src/api/client.ts`：`getDashboard(refresh?)`；`frontend/src/types/api.ts`：`Dashboard*` 型別。
- `frontend/src/pages/Dashboard.tsx`：改寫成頁首＋五個區塊；背景重抓失敗的提示。
- `frontend/src/components/dashboard/`（新）：`parts.tsx`、`TodaySection`、`ReviewTrendSection`（含 `ReviewBarChart`）、`CardCountsSection`、`PendingSection`、`SystemSection`。
- `frontend/src/lib/dashboard.ts`（新）：卡片頁連結（加 `from=dashboard`）、短 sha、相對時間、狀態分段、長條圖幾何；`lib/dashboard.test.ts`。
- `frontend/src/lib/cardBrowse.ts`：`DASHBOARD_ENTRY_PARAM`、`isDashboardEntry`；`frontend/src/pages/Cards.tsx`：從儀表板進來時不套、並重設記住的篩選。
- `frontend/src/index.css`：狀態色與圖表色 token。
- 沒有元件測試（前端只有純函式的 vitest）；元件層靠瀏覽器實測（§10）。

## 5. 實作順序

| 階段 | 內容 | 完成後 | 狀態 |
|---|---|---|---|
| P1 | 後端：`AnkiClient`、schema、服務、端點、快取、同步紀錄、測試 | `curl` 拿得到完整回應；Anki 關掉時其他區塊照常 | ✅ |
| P2 | 前端：頁首、今日、卡片數量、系統狀態、待處理，跳轉到卡片頁 | MVP 可用（G1、G2、G4–G7） | ✅ |
| P3 | 前端：複習趨勢長條圖；兩種主題、兩種寬度截圖檢查；正式機實測速度 | 第一個 PR | ✅（正式機速度待部署後量） |
| P4 | 口說練習統計（D10） | — | ❌ 不做（2026-11-29） |

P1、P2–P3 各一個 commit，審查修正另一個 commit。

## 6. 風險與未知

- **NAS 上的 AnkiConnect 速度**：`findCards` 回傳整串 ID，卡片多時 `multi` 的回應變大。部署後先在正式機量一次（目前卡片數、回應時間）；接近 8 秒的逾時就改用 `getDeckStats` 的 `total_in_deck` 減少查詢，或把快取拉長。
- **`getDeckStats` 的語意**：`new_count` 等是「今天依每日上限還能做的」，和點進去的清單數量不同；滑過時的說明有寫，但仍可能讓人困惑。
- **換日時間與「今天」**：「今天已複習」與每日複習數用 Anki 的換日時間與 Anki 主機的時區。今天有複習時，「今天」就是 Anki 歷史中最新的那天；今天還沒複習時，用 `APP_TIMEZONE` 加 Anki 預設的凌晨 4 點推算。使用者在 Anki 改過換日時間，或 Anki 主機的時區和 `APP_TIMEZONE` 不同時，趨勢的最後一根與連續天數可能差一天。
- **同步紀錄只在記憶體**：後端重啟後顯示「還沒同步過」，不是錯誤。
- **Anki 主程式沒開或正在同步**：AnkiConnect 可能逾時；Anki 區塊 8 秒、探測 5 秒，最壞情況整頁約 8 秒後顯示。失敗的回應不快取，Anki 關著時每次打開儀表板都會再等一次，log 也會每次記一輪（`_invoke` 的重試與錯誤加上各區塊的 warning）。
- **主題 P4 與本計畫都加狀態色 token**：本計畫先加了 `--success`、`--warning`，名稱與值照主題計畫 D5，主題 P4 沿用，避免兩套。

## 7. 驗收

> 收尾時（2026-11-29）未勾的五項沒有在正式機逐項和 Anki 核對；使用者看過部署後的正式站，決定收尾。之後發現數字對不上，另開 FIX。

- [ ] 儀表板顯示今天到期（新卡／學習／複習）與今天已複習，數字和 Anki 主畫面一致。（未逐項核對）
- [ ] 總筆記、總卡片和 Anki 瀏覽器搜尋 `deck:*` 一致；五類狀態加起來等於總卡片。（未逐項核對）
- [ ] 依卡片類型、依頂層牌組的數量正確；不屬於任何 handler 的歸到「其他」。（未逐項核對；假 Anki 測試通過）
- [ ] 最近 30 天複習長條圖和 Anki 統計頁的每日複習數一致，沒複習的日子是 0。（未逐項核對；補 0 有測試）
- [ ] 系統狀態顯示部署的短 sha、AnkiConnect 版本與往返時間、最後一次同步、語料資料庫、全域模型。（未逐項核對；假後端實測過）
- [x] Anki 關掉時：今日、卡片數量、趨勢區塊顯示錯誤與重試，系統狀態寫 AnkiConnect 連不上，其他照常。
- [x] 60 秒內重新打開不再查 Anki；按「重新整理」會重查並更新時間。
- [x] 每個數字點下去到卡片頁，帶的牌組或搜尋語句正確；卡片頁記住的篩選不會套上去。
- [x] 亮色、暗色主題下都看得清楚；手機寬度一欄排列、沒有橫向捲動；沒有寫死的色階與 `dark:`。
- [x] 後端 pytest、前端 tsc、eslint、vitest、build 通過。

## 8. 已決定（2026-11-28，全部照建議）

| # | 事項 | 決定 |
|---|---|---|
| Q1 | 一個彙整端點還是每區塊一個端點 | 一個 `GET /dashboard`，區塊各自成功／失敗；口說統計另開端點（D10） |
| Q2 | 統計範圍要不要排除某些牌組 | 全部牌組，和 Anki 一致；有測試牌組干擾時再加排除清單 |
| Q3 | 依卡片類型時數筆記還是卡片 | 筆記數；總數那一行筆記、卡片都列 |
| Q4 | 建卡、刪卡後要不要讓快取立刻失效 | 不要，最多晚 60 秒；有重新整理按鈕 |
| Q5 | 系統狀態要不要列 Elasticsearch、TG Bot | 都不列 |
| Q6 | 儀表板頁的文字語言 | 頁內改中文，側欄名稱不動 |
| Q7 | 長條圖手刻 SVG 還是加函式庫 | 手刻 SVG |
| Q8 | 口說練習統計要不要做、什麼時候做 | 原定第二個 PR 做（D10）；2026-11-29 改為不做 |
| Q9 | 「連續複習 N 天」要不要顯示 | 顯示 |

## 9. 討論時的選項（留存）

| # | 事項 | 選項 | 建議 |
|---|---|---|---|
| Q1 | 一個彙整端點還是每區塊一個端點 | A. 一個 `GET /dashboard`，區塊各自成功／失敗；B. 每區塊一個端點，前端各自查 | **A**：一次載入、Anki 查詢合併成 `multi`；口說統計較重，另開端點（D10） |
| Q2 | 統計範圍要不要排除某些牌組 | A. 全部牌組；B. 排除 `Default` 等清單（寫在設定） | **A**：數字和 Anki 一致最不會困惑；若有測試牌組干擾再加排除清單 |
| Q3 | 依卡片類型時數筆記還是卡片 | A. 筆記數；B. 卡片數；C. 兩個都顯示 | **A**：三語卡一張筆記多張卡，筆記數比較接近「做了幾張」；總數那一行兩個都列 |
| Q4 | 建卡、刪卡後要不要讓儀表板快取立刻失效 | A. 不要，最多晚 60 秒；B. 建卡、刪卡成功後清快取 | **A**：儀表板不是即時看板，少一個跨模組的耦合；有重新整理按鈕 |
| Q5 | 系統狀態要不要列 Elasticsearch、TG Bot | A. 都不列；B. 列 TG webhook 狀態；C. 都列 | **A**：網站後端執行時沒用到 ES；TG 狀態要額外打 Telegram API，之後有需要再加 |
| Q6 | 儀表板頁的文字語言 | A. 頁內改中文，側欄名稱不動；B. 頁內與側欄都改中文；C. 維持英文 | **A**：和其他頁一致；側欄整排是英文，要改另外一起處理 |
| Q7 | 長條圖手刻 SVG 還是加函式庫 | A. 手刻 SVG；B. Recharts 之類的函式庫 | **A**：只有一張 30 根長條的圖，不值得加約 100 KB 的依賴 |
| Q8 | 口說練習統計要不要做、什麼時候做 | A. 第二個 PR 做（D10）；B. 併進 MVP；C. 不做 | **A**：比 MVP 重很多（要讀全部口說卡的欄位），先看 MVP 的速度與版面 |
| Q9 | 「連續複習 N 天」要不要顯示 | A. 顯示；B. 不顯示 | **A**：`getNumCardsReviewedByDay` 已經有全部歷史，算起來不花額外查詢，對每天複習有激勵作用 |

## 10. 實作紀錄

**P1–P3（2026-11-28～29，分支 `feat/dashboard-stats`）**

- commit：計畫書；P1 後端；P2–P3 前端；多面向審查後的修正。
- 驗證：後端 2747 項、前端 488 項測試與 tsc、eslint、build 通過。用接了假 Anki 的模擬後端（儀表板的真實路由）在瀏覽器看過亮色、暗色、手機寬度、Anki 關掉、點數字到卡片頁（記住的層數與筆記類型被重設、標記從網址拿掉）。沒有連正式機的 Anki。
- 配色：dataviz 的驗證腳本對亮色底（白）與暗色底（`#020817`）檢查卡片狀態五色，都通過（亮色底兩色對比低於 3:1，旁邊有名稱與數字）。
- 多面向審查（code、errors、tests、comments、types）的修正：
  - 系統探測與草稿遇到意外錯誤時整頁 500：每項探測與草稿都自己接住所有錯誤（記完整堆疊），補測試。
  - 讀模型設定失敗時只有一行沒有堆疊的 warning、畫面只是灰色「讀不到」：逾時與程式錯誤分開記，原因帶到 `models_error` 顯示。
  - `multi` 把金鑰寫進 debug log：只記子動作名稱，補測試。
  - 子動作錯誤：記 error log，訊息寫出位置、動作與參數；區塊的 log 依錯誤種類分 warning／error／堆疊，逾時寫出秒數。
  - 卡片頁記住的篩選會讓清單比數字少、「卡片」總數會跳回上次的位置：連結加 `from=dashboard`（D8）。
  - 快取只看 Anki 區塊：改成 `DashboardResponse.cacheable()`，系統探測、資料庫、模型設定失敗也不快取；草稿每次重新讀。
  - 型別：`Section.success/failure`、錯誤代碼與草稿狀態用 `Literal`、頑固卡改成區塊、前端改成聯集型別；`ReviewDay.date` 改成日期型別。
  - 狀態重疊時「其他」被壓成 0 沒有訊號：記 warning；資料庫錯誤只顯示第一行。
  - 背景重抓失敗沒有提示；整頁讀不到時一律寫「連不上」：分別加上提示與 HTTP 狀態。
  - 沒人用的 `AnkiClient` 統計方法與 `DashboardCache.clear()` 拿掉；註解與計畫書改成和實作一致。
  - 測試補強：`multi` 送出參數、沒有金鑰時不送 `key`、各種失敗不快取、模型只取兩個全域、資料庫未設定與逾時、30 天外的複習不算進合計、連續天數超過 30 天；快取過期的測試改用可變的假時鐘、時區固定成 `Asia/Tokyo`。
- 已知限制：數字與 Anki 是否一致、NAS 上的速度，要部署後在正式機確認（§7 未勾的項目）。

**頁首小改（2026-11-29，分支 `feat/dashboard-polish`）**

- 拿掉標題下的說明「今天的複習、卡片數量與系統狀態。數字點下去會到卡片頁列出那些卡。」
- 「更新於 HH:MM」左邊加回舊版的燈號，並分成三種（D8）：
  - 綠燈（新 token `--status-good`）、黃燈（`--status-warning`），都是 dataviz 狀態色、兩種主題同值；紅燈用 `--destructive`，閃爍。
  - 一開始只有綠、紅兩種，而且只看後端有沒有回應：後端正常但 Anki 連不上時，畫面一片錯誤，燈號卻是綠的。改成後端讀得到時再看裡面的每一項（`lib/dashboard.ts` 的 `failedParts`，條件和後端的 `cacheable()` 相同，另加草稿與最後一次同步），有問題就是黃燈。
  - 按「重新整理」失敗原本只跳提示，燈號照樣綠；改成看最近一次讀取：失敗晚於最後一次拿到資料就是紅燈。
- 用假後端截圖確認：正常（綠）、有資料後重新整理失敗（紅＋提示）、一進來就讀不到後端（紅）、後端正常但 Anki 連不上（黃，滑過列出「今日、複習趨勢、卡片數量、頑固卡、AnkiConnect」）。
- P4 不做；D10 留著當時的設計與語言判斷的更正。計畫書收尾，移到 `docs/archive/`。
