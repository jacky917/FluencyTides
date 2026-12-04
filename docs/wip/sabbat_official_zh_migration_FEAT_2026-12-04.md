# FEAT — 魔女夜宴改用官方繁體中文：世界觀範本重寫＋既有卡片翻譯遷移

| 欄位 | 內容 |
|---|---|
| **創建日期** | 2026-12-04 |
| **性質** | 範本內容更新＋一次性 Anki 資料遷移（附還原） |
| **狀態** | 世界觀範本與新卡設定已完成（`e0c924d`）；既有卡片遷移不執行（2026-12-04 使用者決定） |
| **前置** | `docs/wip/official_zh_translation_FEAT_2026-12-02.md`（新產的子卡改用官方中文，先只開千恋＊万花） |
| **範圍** | `backend/app/templates/prompts/worldviews/サノバウィッチ.j2`、新遷移腳本與還原腳本、`JP_OFFICIAL_ZH_GAMES` 預設值、測試 |
| **不動** | 其他遊戲的範本、共用提示詞、後端組卡邏輯、Anki 筆記類型與模板、`Summary`／`Conjugation_Explanation`／`Verb_Analysis_JSON` 等 LLM 寫的欄位、`Dialog_JSON` 的說話者與日文 |

---

## 1. 目標

1. 魔女夜宴的世界觀範本照千恋＊万花的格式重寫，加上「繁體中文版の訳名」與劇透段落。所有中文譯名都要能在 `game_lines.text_zh_hant` 找到原文，找不到的保留日文。
2. 已經產出的魔女夜宴子卡，把 LLM 翻的台詞換成官方中文：
   - Context 卡 `Dialog_JSON` 每個 turn 的 `translation`
   - Cloze 卡的 `Translation`

## 2. 世界觀範本

- 劇本依 `story_order` 全部讀完（53,242 句，分 10 段由子代理逐句讀並寫筆記），再彙整成範本。
- 段落：作品概要、用語・世界觀設定、登場人物（口吻、稱呼、一人稱）、【繁體中文版の訳名】（人物／稱呼／用語）、【後半で明かされる設定（ネタバレ）】（最後附相關中文譯名）。
- 譯名逐條用 SQL 到 `text_zh_hant` 查證；查不到的列在回報裡。
- 寫完渲染 `JP_VerbPair_Child.j2`，確認 `prompts/worldviews/サノバウィッチ.j2` 有被 include。
- 範本要部署後才會在正式機（NAS 後端）生效。

## 3. 既有卡片遷移

### 3.1 對應方式

1. 讀 `card_gen_log`（`game_id='SabbatOfTheWitch'`、未軟刪、至少有一張子卡）的 `line_id`、`card_type`、`context_note_id`、`cloze_note_id`。
2. 用 `ContextBuilder.build(..., include_official_zh=True)` 依產卡時的前後文設定重建上下文：自他動詞用 `JP_VERB_PAIR_CONTEXT_PREV/NEXT`，核心動詞用 `JP_CORE_VERB_CONTEXT_PREV/NEXT`（兩支 `generate_child_cards.py` 的做法）。
3. `Dialog_JSON` 是上下文中連續的一段，但舊卡可能少幾句（例如跳過 H 場景）。用保持順序的序列比對逐句比對日文（換行換成空格後完全相同才算對上）。
   - 目標句（`is_target`）是錨點：卡片的目標句沒有對到上下文的目標塊，整張一句都不換。
   - 某句和目標句的距離，跟它對到的塊和目標塊的距離，相差超過 2 句時，只有這句日文在上下文裡只出現一次才換；避免「はい」「……」這類重複短句拿到遠處那句的翻譯（同一句日文在不同位置的官方中文常常不同）。
   - 實際乾跑：相差 0 的 84,479 句、1–2 句的 152 句；相差更大的都是舊卡跳過 H 場景後的長句。
   - 用設定的行數對不上時，改用較寬的前後文（前後各 60 行）再對一次，以免舊卡的前後文邊界不同。
4. Cloze 卡：`Full_Sentence_HTML` 去掉標籤後要和目標塊的日文相同，才換 `Translation`。

### 3.2 規則（和新功能一致，共用 `official_translation.py`）

- 合併塊（旁白接在沒收尾的「」後面）要每一段都有官方中文才串接，缺一段就保留原本的 LLM 翻譯。
- 有官方中文的句子一律換成官方中文；換行換成空格。
- 對不上的 turn、找不到的筆記、筆記類型不符，一律不動，記在報告裡。

### 3.3 安全

- 預設乾跑：只輸出報告（統計、會改哪些卡哪些句、改前／改後對照）。
- `--execute` 才寫入，順序是：
  1. 先把要改的欄位（改前與改後）存成計畫檔，兼作備份。
  2. 和 AnkiWeb 同步，失敗就停、一個都不寫。
  3. 重新讀取筆記，有任一欄位已經不是規劃時的值（例如同步拉下手機上的修改），就一個都不寫。
  4. 分批寫入，記下每個寫入的欄位；某批失敗時讀回這批，記下實際寫入的部分，並印出繼續或還原的指令。
  5. 讀回核對，不符的清單存檔。
  6. 再同步一次；失敗時提示手動同步。
  - 各種失敗有不同的結束碼（`EXIT_*`）。
- 附還原腳本：依備份把欄位寫回改前的值；目前值已經不是遷移寫入的值（之後又被改過）時跳過並列出。預設乾跑；寫入走同一套同步、比對、核對流程。
- 輸出放 `build/sabbat_official_zh_20261204/`（gitignored）。
- 不執行 `check_integrity --execute`（會刪掉魔女夜宴既有的 82 個多餘音檔）。

### 3.4 其他存放翻譯的地方（已查）

- 母卡 JSON（`Intransitive_Data_JSON` 等）只存日文、音檔、note id，沒有翻譯。
- ES 索引只有日文台詞（搜尋用）。
- `card_gen_log`、`rel_links` 沒有翻譯。
- 結論：翻譯只在 Anki 筆記裡。

## 4. 之後新產的卡也用官方中文（2026-12-04 使用者決定）

- `JP_OFFICIAL_ZH_GAMES` 預設改成 `SenrenBanka,SabbatOfTheWitch`（`config.py`、`.env.example`），本機 `.env`（主 checkout 與本 worktree）同步改，改前備份成 `.env.bak_20261204_sabbat_zh`。
- 這個設定只有本機產卡腳本讀；正式機只跑後端、不讀它，正式機 `.env` 不用改。
- `official_translation_FEAT_2026-12-02.md` 的 D1、Q1 改成兩款都開。

## 5. 使用者決定

- 2026-12-04 使用者決定不執行，舊卡維持原狀（使用者原話：「這些卡不管了...維持原狀」）。只做過乾跑，Anki 沒有任何筆記被改動。

## 6. 驗證

```powershell
cd backend; python -m pytest -q tests
```

（部分既有測試用相對路徑開檔，要在 `backend` 目錄下跑。）

```powershell
python -m ruff check
```

- 執行後抽查幾張卡：`Dialog_JSON` 的 `translation` 與 Cloze `Translation` 和 `text_zh_hant`（換行換空格）逐字相同。

## 7. 進度

- [x] 計畫書
- [x] 通讀劇本、整理譯名
- [x] 重寫世界觀範本、渲染驗證
- [x] 遷移腳本、還原腳本、測試
- [x] `JP_OFFICIAL_ZH_GAMES` 加魔女的夜宴
- [x] 乾跑、給使用者看
- [x] ~~依決定執行與驗證~~：使用者決定不執行，舊卡維持原狀
