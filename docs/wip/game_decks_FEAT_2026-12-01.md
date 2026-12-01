# FEAT — 自他動詞、核心動詞的牌組多一層「遊戲」，母卡也每款遊戲各一張

| 欄位 | 內容 |
|---|---|
| **創建日期** | 2026-12-01 |
| **性質** | 產卡與刪除腳本的調整＋一次性的遷移腳本；後端 `app/` 的建卡流程不動 |
| **狀態** | 🚧 實作中（分支 `feat/game-decks`）；這一輪不正式搬全部的卡，只實測搬一張再搬回 |
| **範圍** | `backend/scripts/` 的產卡、母卡建立、刪除與完整性、同形詞表；`backend/app/core/config.py` 的牌組設定；測試 |
| **不動** | `app/` 的 creator（牌組由腳本以 `deck_name` 傳進來，後端照用）、資料庫結構、`rel_links`、劇情流程圖、前端 |
| **前置調查** | 2026-12-01 的唯讀風險評估（見 §2 的結論摘要）；使用者已確認：母卡選 (a)、牌組結構照 §3、日文名稱沿用 `title_ja_jp` |

---

## 1. 目標

Anki 的「自他動詞」與「核心動詞」底下多開一層遊戲，母卡也依遊戲分開，之後每款遊戲各自累積自己的卡，名額也各算各的。

```text
日本語::自他動詞::サノバウィッチ::Master | Context | Cloze
日本語::自他動詞::千恋＊万花::Master     | Context | Cloze
日本語::核心動詞::サノバウィッチ::Master | Context | Cloze
日本語::核心動詞::千恋＊万花::Master     | Context | Cloze
```

遊戲名稱一律用 `game_profiles.title_ja_jp`：

| 遊戲 | `game_id` | 牌組與 `Game::` 標籤用的名稱 | 字元 |
|---|---|---|---|
| 魔女的夜宴 | `SabbatOfTheWitch` | `サノバウィッチ` | `U+30B5 30CE 30D0 30A6 30A3 30C3 30C1`（「バ」是單一字元 U+30D0） |
| 千戀＊萬花 | `SenrenBanka` | `千恋＊万花` | `U+5343 604B FF0A 4E07 82B1`（`＊` 是全形 U+FF0A，不是 Anki 的萬用字元） |

## 2. 現況與風險評估的結論（2026-12-01 唯讀調查）

- Anki 裡 12,024 張子卡全部是魔女的夜宴（`Game::サノバウィッチ`）；千戀＊萬花一張都沒有。
- 資料庫沒有任何欄位存牌組名或標籤；note ID 只存在 `card_gen_log`、`rel_links`、母卡 JSON，連結全靠 note ID，搬牌組不影響。
- 劇情流程圖的卡片註記只讀 `rel_links`，前端沒有寫死牌組名。
- 風險集中在腳本：Anki 的 `deck:A::Master` 不含 `A::遊戲::Master`，舊查詢搬完會悄悄查不到。
- 搬牌組不會改 note ID 與 card ID，這點目前是**推論**，§6 用單張實測驗證。

## 3. 設計決定

### D1 牌組名稱集中在一個模組

新增 `scripts/common/game_decks.py`，提供 `game_root_deck(root, title)`、`master_deck(root, title)`、`game_tag(title)`，各腳本不再自己拼牌組字串。名稱含 `::`、`"`、`\`、ASCII 的 `*` 或 `_`，或前後有空白時直接報錯（這些在 Anki 的牌組與搜尋語法裡有特殊意義）。

### D2 設定欄位

| 舊 | 新 | 預設 |
|---|---|---|
| `JP_CORE_VERB_MASTER_DECK` | `JP_CORE_VERB_ROOT_DECK` | `日本語::核心動詞` |
| （寫死在腳本） | `JP_VERB_PAIR_ROOT_DECK` | `日本語::自他動詞` |

只有本機腳本讀這兩個設定，後端 `app/` 不讀，所以**正式機的 `.env` 不用改**。舊的 `JP_CORE_VERB_MASTER_DECK` 在 `.env` 裡留著不會報錯（`extra="ignore"`），但已無作用，本機 `.env` 與 `.env.example` 一併換成新欄位。

### D3 產卡腳本依 `--game` 找該遊戲的母卡

兩支 `generate_child_cards.py` 與 `mark_skipped_es_data.py` 先讀 `game_profiles` 取得 `title_ja_jp`，再用 `master_deck(root, title)` 找母卡、用 `game_root_deck(root, title)` 當 `deck_name` 傳給後端。後端 creator 本來就是 `f"{deck_name}::Context"`、`f"{deck_name}::Cloze"`，所以不用改。

### D4 母卡建立腳本支援遊戲，並打 `Game::` 標籤

- 自他動詞：`create_master_card.py` 加 `--game`（預設 `SabbatOfTheWitch`）；`-d` 仍可覆寫牌組。
- 核心動詞：加 `--game`。`core_verbs.json` 的 `note_id` 是魔女的夜宴母卡的綁定，千戀＊萬花不能共用，否則快路徑會把「別款遊戲的母卡」當成已建立而跳過。改成 `note_ids: {game_id: note_id}`，讀到舊的 `note_id` 視為預設遊戲的綁定，回寫時改成新格式；已提交的 `core_verbs.json` 在這次一併轉成新格式（只是格式轉換，ID 不變）。
- 母卡標籤：`["CoreVerb"|"VerbPair", "ManualCreated", "Game::<title_ja_jp>"]`。

### D5 刪除工具改成「根牌組＋筆記類型」

`cleanup.py` 原本寫死 `根牌組::Context/Cloze/Master`。改成在根牌組底下（含所有遊戲子牌組）依筆記類型找：子卡 = `JP_Context_Dark` 與該專案的 Cloze 類型，母卡 = 該專案的 Master 類型。這樣舊結構與新結構都找得到，遷移中途也不會漏。`ProjectProfile.master_deck` 屬性移除，改提供 `game_master_deck(title)`。

### D6 同形詞表看全部遊戲的母卡

`jp_homograph_table.load_homograph_table` 改成根牌組下所有母卡（依筆記類型）。同一個動詞在兩款遊戲各有一張母卡，讀音相同，不會被當成多讀（建表本來就只收「讀音數 ≥ 2」），兩個 note ID 都會列進該讀音的清單，下游只用它做「母卡 ID → 讀音」的對照。

### D7 遷移腳本

`scripts/local_anki/common/migrate_to_game_decks.py`：

- 預設乾跑；`--execute` 才寫入。
- 子卡依自己的 `Game::` 標籤決定去哪款遊戲；沒有標籤的不搬並列出。母卡沒有遊戲標籤，目前全是魔女的夜宴的母卡，用 `--master-game`（預設 `SabbatOfTheWitch`）指定，搬進該遊戲牌組並補上 `Game::` 標籤。
- 乾跑與正式執行都輸出回滾檔：`{card_id: 原牌組}` 與每張卡所屬 note ID，放 `build/game_decks_migration/`（已被版控忽略）。
- `--only-note-ids` 只動指定的筆記，用於單張實測。
- `--rollback 檔案` 依回滾檔把卡搬回去（同樣預設乾跑）。
- 不刪任何牌組；搬空的舊牌組由使用者決定。

### D8 不需要先部署後端

牌組由腳本以 `deck_name` 傳入，後端 creator 不變，所以這個分支**沒有需要先部署到正式機的後端改動**。唯一的順序要求是：本機腳本要用新版（本分支）才找得到遊戲層的母卡。

## 4. 進度

- [x] 計畫書
- [x] S1 `game_decks.py`、設定欄位、`ProjectProfile`
- [x] S2 產卡腳本（兩支 `generate_child_cards.py`、`mark_skipped_es_data.py`）
- [x] S3 母卡建立腳本、`core_verbs.json` 轉格式
- [x] S4 刪除工具、同形詞表
- [x] S5 遷移腳本與乾跑
- [x] S6 測試補齊、pytest（3011 passed）與 ruff 通過
- [x] S7 單張實測（搬一張有複習紀錄的 Cloze 卡再搬回）與劇情流程圖跳轉檢查，結果見 §7
- [ ] 正式搬全部的卡（使用者確認後才做）、之後建千戀＊萬花的母卡

## 5. 驗證計畫

| 項目 | 方法 |
|---|---|
| 單元測試 | `game_decks`、profile、`core_verbs.json` 轉格式、遷移腳本的規劃邏輯（不連 Anki） |
| 乾跑 | 遷移腳本乾跑，列出每個「來源牌組 → 目標牌組」的卡數；產卡腳本 `--dry-run` 讀得到遊戲層的母卡 |
| 單張實測 | 搬之前、搬之後、搬回之後，各讀一次 note ID、card ID、複習次數、到期日、間隔、ease、暫停、標籤、母卡連結欄位、`rel_links`、`card_gen_log`，比對 |
| 劇情流程圖 | 卡片在新牌組時，在網頁點流程圖上的卡片註記，確認能跳到卡片頁；從卡片定位回台詞 |

## 6. 回滾

- 單張實測：搬回原牌組。
- 全部遷移（之後才做）：`migrate_to_game_decks.py --rollback <回滾檔> --execute`；資料庫沒有被動過，不需要回滾。

## 7. 單張實測結果（2026-12-01）

測試的卡：自他動詞 Cloze，card ID = note ID = `1782225504030`（`溜まる`，第 108 句，魔女的夜宴）；已複習 8 次、間隔 8 天、ease 2050，沒有暫停。

用遷移腳本只搬這一張（`--only-note-ids`），搬到 `日本語::自他動詞::サノバウィッチ::Cloze`，比對之後再用計畫檔搬回 `日本語::自他動詞::Cloze`。

| 項目 | 搬之前 | 在新牌組 | 搬回之後 |
|---|---|---|---|
| 牌組 | `日本語::自他動詞::Cloze` | `日本語::自他動詞::サノバウィッチ::Cloze` | `日本語::自他動詞::Cloze` |
| card ID／note ID | 1782225504030／1782225504030 | 相同 | 相同 |
| 複習次數 reps／interval／ease／due／lapses | 8／8／2050／140／0 | 相同 | 相同 |
| queue／type／暫停 | 2／2／[False] | 相同 | 相同 |
| 標籤與全部欄位（含 `Master_Note_ID`、`Context_Note_ID`） | 與左欄相同 | 相同 | 相同 |
| 母卡與 Context 卡（牌組、排程、標籤、欄位） | 與左欄相同 | 相同 | 相同 |
| `card_gen_log`（1 筆）與 `rel_links`（25 筆，涉及這三個 note） | 與左欄相同 | 相同 | 相同 |
| 母卡 JSON 裡指向這張卡的項目 | 1 筆 | 相同 | 相同 |

唯一會變的是卡片的修改時間 `mod`（搬一次就更新一次），這是 AnkiWeb 同步會把它當成已修改的依據，預期如此。「推論：note ID、card ID、排程不變」因此成為**已驗證的事實**（至少對這張卡與 `changeDeck` 是如此）。

劇情流程圖（本機後端＋前端，連真的 Anki，卡片在新牌組時）：

- 流程圖 → 卡片：在 `sw:001` 第 108 句點「自他動詞：溜まる」，導到 `/cards?q=nid:…&card=1782225504030`，卡片頁顯示該卡，牌組欄位是 `日本語::自他動詞::サノバウィッチ::Cloze`。
- 卡片 → 流程圖：卡片頁按「流程圖」，導回 `/story/SabbatOfTheWitch?tab=common&node=sw:001&line=108`。
- `GET /story/games/SabbatOfTheWitch/locate?note_id=1782225504030` 搬之前與搬之後的回應完全一樣（`line_id` 108、`node_key` `sw:001`）。

搬完留下空的 `日本語::自他動詞::サノバウィッチ` 與 `日本語::自他動詞::サノバウィッチ::Cloze` 兩個牌組（各 0 張卡），由使用者決定要不要刪。

## 8. 部署與切換順序

- 後端 `app/` 沒有改建卡邏輯，**不需要先部署**；產卡腳本打正式機後端時，`deck_name` 由本機腳本帶入（`<根牌組>::<遊戲>`），正式機的 `.env` 不用動。
- 本機腳本一換成這個分支，產卡腳本就會去找 `<根牌組>::<遊戲>::Master`，所以**必須先跑遷移腳本把牌組搬好**，順序是：同步手機 → 遷移腳本（乾跑 → 確認 → `--execute`）→ 同步 → 才跑產卡腳本。
- 千戀＊萬花的母卡要另外建：核心動詞用 `create_master_card.py --game SenrenBanka`（讀 `core_verbs.json`，`note_ids` 會多一個 `SenrenBanka`）；自他動詞的 `create_master_card.py` 一次建一對。
