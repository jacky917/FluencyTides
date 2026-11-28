# FEAT — 儀表板加上卡片數量統計、今日複習、複習趨勢與系統狀態

| 欄位 | 內容 |
|---|---|
| **創建日期** | 2026-11-28 |
| **性質** | 新增機能設計 + 實作工作項（後端一個彙整端點、前端改寫儀表板頁） |
| **狀態** | 🚧 實作中（2026-11-28，§8 全部照建議，使用者確認） |
| **範圍** | 後端：新端點 `GET /api/v1/dashboard`（各區塊分開成功／失敗）、`AnkiClient` 補上統計用的 AnkiConnect 動作、短效快取、記住最後一次 AnkiWeb 同步結果。前端：`pages/Dashboard.tsx` 改寫成數個區塊（今日、卡片數量、複習趨勢、系統狀態、待處理），數字磚點下去帶查詢跳到卡片頁，手刻 SVG 長條圖 |
| **不動** | Anki 的筆記類型、欄位與卡片（只讀不寫）；資料庫（不新增資料表）；TG；卡片頁本身的行為（只用它現有的 `deck`、`q` 網址參數）；`GET /api/health` 的回應形狀（CI 部署輪詢依賴它） |
| **PR / 進度** | 分支 `feat/dashboard-stats`（從 `origin/main`）；第一個 PR 做 P1–P3（MVP），口說統計（P4）另開 |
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
- 口說練習統計放第二階段（P4），MVP 不做。

## 3. 設計決策

### D1 一個彙整端點，每個區塊各自成功或失敗

- `GET /api/v1/dashboard`（掛 `verify_api_key`，和 `/cards` 相同），回傳：

  ```json
  {
    "generated_at": "2026-11-28T09:12:03+09:00",
    "today":   { "ok": true,  "data": { … } },
    "counts":  { "ok": true,  "data": { … } },
    "reviews": { "ok": true,  "data": { … } },
    "system":  { "ok": true,  "data": { … } },
    "pending": { "ok": false, "error": { "code": "ANKI_UNREACHABLE", "message": "AnkiConnect 連不上" } }
  }
  ```

- 各區塊用 `asyncio.gather(..., return_exceptions=True)` 平行查，每個區塊各自加逾時（建議 5 秒）。一個區塊出錯只把那塊標成 `ok: false`，HTTP 仍是 200。
- `system` 區塊永遠回得來：它本身就是在報告 Anki、資料庫通不通，連不到時寫在 `data` 裡（`anki: {reachable: false, error: …}`），不是整塊失敗。
- `/api/health` 不動：CI 的部署輪詢讀它，而且它不需要 API key。
- **為什麼不拆成每區塊一個端點**：前端只要一個 query、一次 loading；Anki 的查詢可以合併成一兩個 `multi` 請求（D3），拆開反而多次往返 NAS。缺點是最慢的區塊決定整體回應時間，靠各區塊逾時壓住。口說統計比較重，P4 另開端點（D10）。→ Q1

### D2 回應以 Pydantic schema 定義

- `backend/app/schemas/dashboard.py`：每個區塊一個 model，外層用泛型的 `Section[T]`（`ok`、`data: T | None`、`error: SectionError | None`）。
- 前端 `api/client.ts` 加 `getDashboard()` 與對應型別，手寫（和現有其他端點相同做法）。

### D3 Anki 的查詢：用 `multi` 一次送出

AnkiConnect 是 NAS 上的 HTTP，往返一次就有延遲，所以每個區塊需要的動作合併進 `multi`。

| 用途 | AnkiConnect 動作 | 說明 |
|---|---|---|
| 今天到期（依每日上限） | `getDeckStats`（頂層牌組） | 回傳每個牌組的 `new_count`、`learn_count`、`review_count`、`total_in_deck`；前三個和 Anki 主畫面看到的一樣（套用每日上限） |
| 今天已複習 | `getNumCardsReviewedToday` | 依 Anki 自己的換日時間 |
| 每天複習數 | `getNumCardsReviewedByDay` | 回傳全部歷史的 `[日期, 數量]`，後端只取最近 30 天、沒複習的日子補 0 |
| 各種數量 | `findCards` / `findNotes` | 只取回傳 ID 的個數（見下表） |
| AnkiConnect 版本 | `version` | 順便量往返時間 |

`AnkiClient` 補 `get_deck_stats`、`get_num_cards_reviewed_today`、`get_num_cards_reviewed_by_day` 三個方法；計數走現有的 `multi`。

**數量的搜尋語句**（互斥，加起來等於總卡片數）：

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
- 後端算出五類的和；和總數不一致時（例如 Anki 有我們沒想到的狀態）多回一個「其他」，不硬塞。
- **大量 ID 的代價**：`findCards` 回傳整串 ID 只為了數個數；幾萬張卡時一次 `multi` 約數百 KB，NAS 上可接受，再加上 D5 的快取。若實測太慢，改成只對總數查、其他項用 `getDeckStats` 的 `total_in_deck` 推算。→ 風險 §6

### D4 統計哪些牌組、怎麼分組

- **範圍**：全部牌組（`deck:*`）。總數就是 Anki 收藏的總數，和 Anki 自己顯示的一致。→ Q2（要不要排除某些牌組，例如 `Default` 或測試用的）
- **依頂層牌組**：`get_deck_names` 取出沒有 `::` 的牌組名，每個一行：卡片數、今天到期（`getDeckStats`）。子牌組不展開（卡片頁的牌組樹已經有完整樹狀）。
- **依卡片類型**：`GET /handlers` 的每個 handler 有 `note_types`；每個 handler 一行，數 `note:"A" or note:"B"` 的**筆記數**（一張筆記在三語卡等類型會產生多張卡，用筆記數比較接近「做了幾張」的直覺）。不屬於任何 handler 的筆記類型合併成「其他」。→ Q3（筆記數還是卡片數）
- 數字旁邊標單位（「筆記」「卡」），避免兩種數字混在一起看不懂。

### D5 快取：後端 60 秒，前端手動重新整理

- 後端在記憶體裡快取整個回應 60 秒（一個 `asyncio.Lock` 防止同時多次打 Anki；過期後第一個請求重算）。`?refresh=true` 略過快取。
- 只快取成功的區塊；失敗的區塊下次請求重查（Anki 剛恢復時不必等 60 秒）。
- 前端 React Query：`staleTime` 60 秒、切回分頁時重抓；頁首一顆「重新整理」按鈕帶 `refresh=true`，旁邊顯示「更新於 HH:MM」（`generated_at`）。
- 建卡、刪卡後不主動讓快取失效：最多晚 60 秒，儀表板不是即時看板。→ Q4

### D6 系統狀態區塊

| 項目 | 來源 | 顯示 |
|---|---|---|
| 後端 | 端點本身回得來 | 正常 |
| 部署版本 | `APP_GIT_SHA`（和 `/api/health` 同一個） | 短 sha（7 碼）；`unknown` 時顯示「本機」 |
| AnkiConnect | `version` 動作 | 連得到／連不到、版本、往返毫秒 |
| 最後一次 AnkiWeb 同步 | `AnkiClient` 新增的記憶體紀錄（見下） | 「3 分鐘前成功」／「失敗：…」／「後端啟動後還沒同步過」 |
| 語料資料庫（MySQL） | `SELECT 1` | 連得到／連不到 |
| 全域模型 | 能力路由的兩個全域鍵 `*`（文字）、`*voice`（語音）目前生效的設定（`capability_route_service`，和工具設定頁同一個來源） | 文字、語音各顯示目前的模型名稱，點下去到工具設定頁 |

- **同步紀錄**：`AnkiClient.sync` 現在只在成功時記 `_last_sync_time`。改成另外記 `last_sync: {at, ok, error}`，成功、失敗都寫（只存記憶體，重啟就沒有，接受）。防抖略過的那次不算。
- **Elasticsearch 不列**：網站後端執行時沒有用到 ES（只有 `backend/scripts/` 的本機腳本用），列了也只是多一個不相關的紅燈。→ Q5
- TG Bot 狀態：P1 不列（webhook 是否註冊要打 Telegram API，有額外的外部呼叫）。→ Q5

### D7 待處理區塊

- **建卡草稿**：`CreateSession.snapshot()`，全站最多一份。有的話顯示卡片類型與狀態（生成中／待確認／建立中），點下去開卡片頁的建卡面板（`/cards?new=1`）。
- **頑固卡**：`tag:leech` 的數量，點下去到 `/cards?q=tag:leech`。
- **暫停的卡**：和卡片數量區塊的「暫停」是同一個數字，這裡不重複列。
- 都沒有時整塊顯示「沒有待處理的事」，不藏起來（讓人知道有這個區塊）。

### D8 前端版面與互動

- 頁首：標題「總覽」、一行說明、右側「更新於 HH:MM」與重新整理按鈕。側欄導覽的「Dashboard」名稱不動（整個導覽列都是英文，另外處理）。→ Q6
- 區塊順序（由上到下，電腦寬度兩欄、手機一欄）：
  1. **今日**：三個大數字「新卡／學習／複習」（今天到期，依每日上限）＋「今天已複習」。
  2. **複習趨勢**：最近 30 天長條圖，下方小字「30 天合計」「平均每天」「連續複習 N 天」。
  3. **卡片數量**：總筆記、總卡片；狀態分布（一條堆疊橫條＋五個數字）；依卡片類型、依頂層牌組兩張小表；最近 7／30 天新增。
  4. **待處理**。
  5. **系統狀態**：放最下面（平常都是綠的，看數字比看狀態頻繁）。
- **數字磚跳轉**：用卡片頁現有的網址參數。例如「成熟」→ `/cards?q=is:review -is:learn prop:ivl>=21 -is:suspended`；頂層牌組那一列 → `/cards?deck=<牌組>`；卡片類型 → `/cards?q=note:"A" or note:"B"`。今天到期的數字跳 `is:due`（不套每日上限，數量可能比磚上的多，磚上加註「依每日上限」）。
- **讀取中**：每個區塊各自的骨架（`Skeleton`），區塊大小固定，資料回來時版面不跳。
- **區塊失敗**：區塊內顯示錯誤訊息與「重試」（重新整理整個儀表板）；其他區塊照常。
- **顏色**：只用 token。主題計畫 D5 的 `--success`、`--warning` 若還沒加（P4 未做），這裡照同樣的名稱與值先加，主題 P4 直接沿用；長條圖用新的 `--chart-bar`（亮暗各一組）。不寫色階、不寫 `dark:`。
- **元件**：`components/dashboard/` 下每個區塊一個元件，加上 `StatTile`（數字磚，可帶連結）、`ReviewBarChart`。

### D9 長條圖：手刻 SVG，不加圖表函式庫

- 只有一張 30 根長條的圖，手刻 SVG 約 80 行：`viewBox` 固定、寬度 100% 縮放；每根長條 `<title>` 顯示「11/27：123 張」；滑過時用 `--tint` 標出那一根。
- 加函式庫（例如 Recharts，壓縮後約 100 KB）只為一張圖不划算；之後真的要多種圖再評估。→ Q7
- 無障礙：SVG 加 `role="img"` 與 `aria-label`（「最近 30 天複習數，合計 N 張」），另外有一個視覺隱藏的表格給螢幕閱讀器。
- 今天那一根用比較深的顏色，標出「今天還在進行中」。

### D10 口說練習統計（P4，另開端點）

- `GET /api/v1/dashboard/speaking?days=30`：找出有錄音的筆記（口說類卡片的 `Recordings`、`Recordings_ZH/JA/EN` 欄位不是空的），`notesInfo` 讀出欄位，解析 JSON 成 `RecordingItem`，依 `date` 篩出最近 N 天。
- 統計：每個語言的錄音數、平均分數、最近 7 天與前 7 天的平均比較；每天的錄音數。
- 語言：三語卡看欄位後綴；沒有後綴的舊欄位看筆記類型所屬 handler 的語言。
- 代價：要讀所有口說卡的完整欄位，比 P1 重很多，快取 10 分鐘；`evaluated_at` 只有新的錄音才有，所以統一用 `date`。
- 放在第二個 PR：先確認 MVP 的版面與速度，再決定這塊要不要做、要顯示到多細。→ Q8

## 4. 改動清單

**後端**

- `backend/app/infrastructure/anki/client.py`：`get_deck_stats`、`get_num_cards_reviewed_today`、`get_num_cards_reviewed_by_day`；`sync` 記錄 `last_sync`（成功、失敗）。
- `backend/app/schemas/dashboard.py`（新）：`Section[T]`、`SectionError`、`TodayStats`、`CardCounts`、`ReviewTrend`、`SystemStatus`、`PendingItems`。
- `backend/app/services/dashboard_service.py`（新）：各區塊的查詢、`multi` 組裝、逾時、60 秒快取。
- `backend/app/api/dashboard.py`（新）：`GET /dashboard`；`backend/app/main.py` 以 `/api/v1` 掛上。
- 測試：`backend/tests/` 下的服務與端點測試（假 Anki：各區塊成功、Anki 連不到時其他區塊照常、逾時、快取命中與 `refresh`、搜尋語句互斥的計數加總、30 天補 0、同步紀錄）。

**前端**

- `frontend/src/api/client.ts`：`getDashboard(refresh?)` 與型別。
- `frontend/src/pages/Dashboard.tsx`：改寫成頁首＋五個區塊。
- `frontend/src/components/dashboard/`（新）：`TodaySection`、`ReviewTrendSection`、`CardCountsSection`、`PendingSection`、`SystemSection`、`StatTile`、`ReviewBarChart`、`SectionError`。
- `frontend/src/lib/dashboardLinks.ts`（新）：各數字對應的卡片頁網址（搜尋語句集中一處，和後端的語句對照測試）。
- `frontend/src/index.css`：`--chart-bar`；`--success`、`--warning`（若主題 P4 尚未加）。
- 測試：vitest（區塊失敗時其他照常、骨架、跳轉網址、長條圖的補 0 與今天標示、兩種主題下沒有寫死的色階）。

## 5. 實作順序

| 階段 | 內容 | 完成後 |
|---|---|---|
| P1 | 後端：`AnkiClient` 新方法、schema、服務、端點、快取、同步紀錄、測試 | `curl` 拿得到完整回應；Anki 關掉時其他區塊照常 |
| P2 | 前端：頁首、今日、卡片數量、系統狀態、待處理，跳轉到卡片頁 | MVP 可用（G1、G2、G4–G7） |
| P3 | 前端：複習趨勢長條圖；兩種主題、兩種寬度截圖檢查；正式機實測速度 | 第一個 PR |
| P4 | 口說練習統計（D10） | 第二個 PR（Q8 決定要不要做） |

每個階段一個 commit。

## 6. 風險與未知

- **NAS 上的 AnkiConnect 速度**：`findCards` 回傳整串 ID，卡片多時 `multi` 的回應變大。P1 先在正式機量一次（目前卡片數、回應時間）；超過 2 秒就改用 `getDeckStats` 的 `total_in_deck` 減少查詢，或把快取拉長。
- **`getDeckStats` 的語意**：`new_count` 等是「今天依每日上限還能做的」，和 `is:due` 的數量不同；磚上要寫清楚，否則點進卡片頁看到的數字對不上會困惑。
- **換日時間**：「今天已複習」用 Anki 的換日時間（預設凌晨 4 點），`APP_TIMEZONE` 的「今天」不一定相同；趨勢圖的日期也是 Anki 給的。全部照 Anki，不自己算。
- **同步紀錄只在記憶體**：後端重啟後顯示「還沒同步過」，不是錯誤。
- **Anki 主程式沒開或正在同步**：AnkiConnect 可能逾時；各區塊逾時 5 秒，最壞情況整頁 5 秒後顯示，系統狀態寫「逾時」。
- **主題 P4 與本計畫都加狀態色 token**：誰先做誰加，名稱與值照主題計畫 D5，避免兩套。

## 7. 驗收

- [ ] 儀表板顯示今天到期（新卡／學習／複習）與今天已複習，數字和 Anki 主畫面一致。
- [ ] 總筆記、總卡片和 Anki 瀏覽器搜尋 `deck:*` 一致；五類狀態加起來等於總卡片。
- [ ] 依卡片類型、依頂層牌組的數量正確；不屬於任何 handler 的歸到「其他」。
- [ ] 最近 30 天複習長條圖和 Anki 統計頁的每日複習數一致，沒複習的日子是 0。
- [ ] 系統狀態顯示部署的短 sha、AnkiConnect 版本與往返時間、最後一次同步、語料資料庫、全域模型。
- [ ] Anki 關掉時：今日、卡片數量、趨勢區塊顯示錯誤與重試，系統狀態寫 AnkiConnect 連不上，其他照常。
- [ ] 60 秒內重新打開不再查 Anki；按「重新整理」會重查並更新時間。
- [ ] 每個數字點下去到卡片頁，帶的牌組或搜尋語句正確。
- [ ] 亮色、暗色主題下都看得清楚；手機寬度一欄排列、沒有橫向捲動；沒有寫死的色階與 `dark:`。
- [ ] 後端 pytest、前端 tsc、eslint、vitest、build 通過。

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
| Q8 | 口說練習統計要不要做、什麼時候做 | 第二個 PR 做（D10） |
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
