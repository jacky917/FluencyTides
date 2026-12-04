# FEAT — 魔女夜宴改用官方繁體中文：世界觀範本重寫＋既有卡片翻譯遷移

| 欄位 | 內容 |
|---|---|
| **創建日期** | 2026-12-04 |
| **性質** | 範本內容更新＋一次性 Anki 資料遷移（附還原） |
| **狀態** | ✅ 完成：世界觀範本與新卡設定（`e0c924d`）；既有卡片已遷移（2026-12-04 寫入 Anki）；遷移與還原腳本確認無誤後已移除（2026-12-05，見 §9） |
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

- 2026-12-04 使用者一度決定不執行，舊卡維持原狀（使用者原話：「這些卡不管了...維持原狀」）。
- 同日稍後使用者改為要遷移：對不上的句子逐張看過、判斷該用哪一句官方翻譯後手動指定，其餘用腳本完成（使用者原話：「這些卡片你一張一張看幫我判斷要挑哪一句翻譯..然後手動塞進去(剩下的用腳本完成)」）。寫入前再跟使用者確認一次。

### 5.1 對不上的句子與手動指定

- 154 句對不上的原因：這批舊卡產生時，前後文是「台詞 id 前後各取幾句、依 id 排序」。有些台詞 id 相鄰，劇情上卻差 100–800 句（別的場景），所以依劇情順序重建的上下文找不到它們。
- 用舊方式（依 id）重建上下文、以目標句為錨點比對：151 句準確對上，每句的官方中文都只有一種。
- 剩下 3 句，以及整張跳過的 2 張卡（各一張 Context 和 Cloze），都是台詞 id 9516。語料庫後來改過這句的日文（拿掉一個空格、が→か），所以依台詞 id 用 9516 的官方中文；這 2 張 Context 卡以 `card_gen_log` 記錄的目標句為錨，其餘 14 句照常比對。
- 共 186 筆手動項目（Context 184 句、Cloze 2 張），逐筆看過日文、官方中文、原本的 LLM 翻譯；都是同一句台詞的官方中文。官方中文本身意譯較多的例子（照「官方中文一律優先」仍用官方）：note 1787869694785 第 3 句「いいよ、そのままで……」官方是「好吧，那就拿下眼鏡……」。
- 手動項目檔：`build/sabbat_official_zh_20261204/manual_translations.json`，用 `--manual` 帶入。每筆要指定日文，必須和卡片那句完全相同，而且只能補自動比對沒改的句子，寫錯會整個中止。
- 這 50 張卡的對話裡混了別的場景的台詞；換翻譯不會修正這點（要重產對話，不在範圍內）。
- 帶手動項目的乾跑：要改 12,017 張（另 7 張 Cloze 已是官方），對不上 0、整張不動 0。獨立核對：89,097 個新翻譯都等於某一句官方中文或相鄰幾句串接，翻譯以外的內容都沒變。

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
- [x] 對不上的句子逐張審閱、手動指定
- [x] 使用者確認後寫入、抽查

## 8. 執行結果（2026-12-04）

- 使用者確認「以官方台詞優先」後執行：

```powershell
cd backend; python scripts/local_anki/common/migrate_official_zh.py --game SabbatOfTheWitch --manual ../build/sabbat_official_zh_20261204/manual_translations.json --out ../build/sabbat_official_zh_20261204 --execute
```

- 寫入、讀回核對並同步 12,017 個欄位（Context 6,012、Cloze 6,005），結束碼 0。
- 備份（計畫檔）：`build/sabbat_official_zh_20261204/plan_20261204_234238.json`；要還原時先取回腳本（見 §9），再乾跑：

```powershell
cd backend; python scripts/local_anki/common/restore_official_zh.py --backup ../build/sabbat_official_zh_20261204/plan_20261204_234238.json
```

- 抽查（直接從 Anki 讀）：隨機 40 張 Context、40 張 Cloze，加上全部 52 張有手動項目的筆記。Context 92 張共 1,280 句，每句翻譯都等於 `text_zh_hant`（換行換空格；合併塊為相鄰幾句串接）；Cloze 42 張都等於目標句的官方中文。

## 9. 移除遷移腳本（2026-12-05）

- 使用者要求確認遷移沒問題後移除腳本（使用者原話：「確認遷移沒問題的話幫我移除掉」）。
- 移除前全量核對（直接從 Anki 讀全部 12,017 個欄位）：
  - 12,017 個欄位都和計畫檔的寫入值相同。
  - Context 84,262 句全部是官方中文（單句，或合併塊的相鄰幾句串接）；說話者、日文等翻譯以外的內容都沒變。
  - Cloze 6,005 張都等於目標句的官方中文。
- 移除的檔案：`backend/scripts/local_anki/common/migrate_official_zh.py`、`official_zh_migration.py`、`restore_official_zh.py`、`backend/tests/test_official_zh_migration.py`。
- 之後要還原或給其他遊戲用時，從 `9123f37` 取回：

```powershell
git checkout 9123f37 -- backend/scripts/local_anki/common/migrate_official_zh.py backend/scripts/local_anki/common/official_zh_migration.py backend/scripts/local_anki/common/restore_official_zh.py backend/tests/test_official_zh_migration.py
```
