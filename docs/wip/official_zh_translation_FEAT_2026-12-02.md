# FEAT — 子卡的台詞翻譯改用遊戲的官方繁體中文

| 欄位 | 內容 |
|---|---|
| **創建日期** | 2026-12-02 |
| **性質** | 產卡流程調整：腳本多送官方中文，後端一律用官方中文組卡，只有缺官方中文的句子才讓 LLM 翻 |
| **狀態** | 🚧 實作中（分支 `feat/game-decks`）；§8 已決定 |
| **範圍** | `scripts/common/database/corpus_repository.py`、`scripts/fastapi_client/JP_VerbPair/pipeline_components/context_builder.py`（兩種卡共用）、`app/services/task_handlers/jp_verbs/{verb_pair,core_verb}.py`、`app/services/task_handlers/shared/cloze_positioning.py`、`app/schemas/llm/{jp_verb_pair,jp_core_verb}.py`、`app/templates/prompts/anki/JP_{VerbPair,CoreVerb}_Child.j2`、測試 |
| **不動** | 資料庫結構、Anki 筆記類型與欄位、卡片模板、故事圖、`Dialog_JSON` 的說話者名稱（維持日文）。魔女的夜宴已產出的卡另由一次性遷移腳本換成官方中文（2026-12-04 已完成，腳本之後移除；`sabbat_official_zh_migration_FEAT_2026-12-04.md`） |
| **前置調查** | 2026-12-02 千恋＊万花試產（`build/senren_trial_20261202/`），使用者選「直接用官方中文」 |

---

## 1. 目標

子卡上的台詞翻譯不再由 LLM 翻，改用 `game_lines.text_zh_hant`（遊戲中文版的官方劇本）。人名、稱呼、用語就和官方完全一致，不會再出現同一個角色有好幾種譯名。

LLM 仍然負責：情境概要（Summary）、要保留哪一段對話、挖空位置、動詞變化說明（自他動詞），以及核心動詞的動詞解析。

## 2. 現況（2026-12-02 調查）

### 2.1 翻譯現在怎麼來

1. 腳本的 `corpus_repository.get_context` 讀前後文時，只讀日文（`ruby_ja_jp`／`text_ja_jp`）、說話者、語音、頭像，**沒有讀 `text_zh_hant`**。
2. `ContextBuilder.build` 把台詞組成 `context_dialogue`。旁白如果接在沒有收尾的「」後面，會合併成同一塊（一塊可能包含好幾句台詞）。
3. 後端把每一塊寫成 `[i] 說話者: 日文` 交給 LLM。LLM 回傳 `context.dialog_translations`（每塊的翻譯）和 `cloze.translation`（目標句的翻譯）。
4. `assemble_dialog_turns` 用 `dialog_translations` 裡**最小到最大的 id 決定保留哪一段對話**，再把翻譯填進 `Dialog_JSON`；缺翻譯的那一句顯示「(翻譯遺失)」。
5. Cloze 的 `Translation` 欄位直接用 `cloze.translation`。

所以 `dialog_translations` 同時有兩個用途：提供翻譯，以及決定保留範圍。拿掉翻譯時，保留範圍要改用別的欄位回傳。

### 2.2 官方中文的資料狀況

| 遊戲 | 語料台詞 | 沒有中文 | 中文和日文相同 | 中文含假名 |
|---|---|---|---|---|
| 魔女的夜宴 | 53,195 | 0 | 315 | 9 |
| 千恋＊万花 | 55,726 | 0 | 303 | 0 |

- 「和日文相同」的都是「………」「―――」「『（笑）』」這類沒有文字的句子，原本就不需要翻譯。
- 「含假名」的 9 句是劇中在講古文、文法的台詞，官方刻意保留日文（例如「這裡的“しかれば”應該怎麼理解呢」）。
- 沒有殘留的標籤或括號標記。

### 2.3 官方中文和 LLM 翻譯的差別（試產的例子）

| 原文 | 官方 | LLM（現在的卡） |
|---|---|---|
| 熱は苦痛に変わり、身体全体に広がって… | 熱度轉變為痛苦並擴散至全身，一種好像全身都被燒傷的疼痛朝我襲來。 | 熱度轉為痛苦，蔓延到全身，彷彿整個人都被燙傷了一般的感覺襲來。 |
| そ……そうだ、ＤＶＤ！　なに観よう？ | 對……對了，我們要看哪部電影？ | 那、那個，對了，DVD！要看什麼好呢？ |
| マサオミ（レナ的叫法） | 將臣 | 馬薩歐米 |

官方中文有時候譯得比較意譯，不一定能和原文的字詞一一對上，例如上表的「ＤＶＤ」就被省略了。這是選擇方案 2 本來就會有的取捨。

## 3. 設計決定

### D1 哪款遊戲用官方中文：設定 `JP_OFFICIAL_ZH_GAMES`

- 新設定 `JP_OFFICIAL_ZH_GAMES`（逗號分隔的 `game_id`），預設 `SenrenBanka,SabbatOfTheWitch`。原本先只改千恋＊万花，2026-12-04 起魔女的夜宴也開（Q1），只改設定，不用改程式。
- 只有本機產卡腳本讀這個設定，正式機 `.env` 不用改；本機 `.env` 與 `.env.example` 一併加上。

### D2 腳本把官方中文跟著每一塊對話一起送

- `CorpusLine` 多一個 `text_zh_hant`，`get_context` 一起讀出來。
- `ContextBuilder.build` 多一個參數 `include_official_zh`。開啟時，每一塊加上 `official_translation`。
- 合併的塊：每一句都有中文時，照同樣順序串接；只要其中一句沒有中文，整塊就當作沒有官方中文（`None`），交給 LLM 翻。
- `DedupManager` 依 D1 的設定決定要不要開啟。
- 後端 API 的型別是 `list[dict[str, Any]]`，舊後端收到多的鍵會忽略，所以先用新腳本也不會壞（只是照舊由 LLM 翻）。

### D3 後端在程式裡強制用官方中文，缺的才用 LLM（Q2）

- 有 `official_translation` 的塊：`Dialog_JSON` 的翻譯**一律用官方中文**，LLM 回傳的同一句翻譯直接丟掉不用。
- 沒有官方中文的塊：用 LLM 的 `dialog_translations`；LLM 也沒給，就沿用現在的「(翻譯遺失)」。
- Cloze 的 `Translation`：目標塊有官方中文就用官方中文，否則用 LLM 的 `cloze.translation`。
- 這些都在組卡的程式裡決定，不靠提示詞，所以 LLM 不可能蓋掉官方中文。

### D4 保留範圍改用新欄位 `kept_range`

現在的保留範圍是用 `dialog_translations` 的最小到最大 id 推出來的。改成只翻缺的句子之後，這個推法就不成立，所以 LLM 的 Context 結果多一個：

```text
context.kept_range: { start_id: int, end_id: int }   # 要保留的連續對話區間（含頭尾）
```

- `assemble_dialog_turns` 改吃 `kept_range`，目標句仍然一定保留，超出範圍的 id 會被夾回合法範圍（沿用現在的保護邏輯）。
- `kept_range` 的起點大於終點時，直接對調兩端並記 warning（2026-12-02 審查後決定）。翻譯只是保底，LLM 只翻缺官方中文的句子，用翻譯的 id 推範圍可能只剩一兩句，所以不再拿它當退回依據。
- 範圍被擴展到目標句、被夾回、或保留範圍內有句子缺翻譯時，各記一筆 warning。
- `dialog_translations` 與 `cloze.translation` 維持必填，但允許空值（`[]`、`""`）：LLM 漏掉欄位時照舊直接報錯，並把原始回應寫進 `*_failures.jsonl`。
- 魔女的夜宴（沒開官方中文）也改用 `kept_range` 決定範圍，翻譯照舊由 LLM 翻每一句。

### D5 提示詞附上官方中文，並依缺漏情況調整指示（Q3）

- 上下文的每一塊在有官方中文時，多一行「（官方中文：…）」，並說明這是遊戲中文版的正式翻譯：用來理解劇情，情境概要提到人名、稱呼、專有名詞時沿用官方寫法。
- 保留區間：一律請 LLM 填 `kept_range`。
- 翻譯：
  - 全部都有官方中文時，請 LLM 讓 `dialog_translations` 回傳空陣列、`cloze.translation` 填空字串。
  - 有缺的時候，列出缺官方中文的 id，只請它翻「落在保留區間內」的那幾句；目標句缺官方中文時才翻 `cloze.translation`。原本的翻譯品質要求只留在這個情況。
- 兩份範本（自他動詞、核心動詞）都改。

### D6 部署順序

1. 先改並部署後端（能處理 `official_translation`、`kept_range`、新提示詞）。
2. 再用新腳本產卡。
3. 刪掉千恋＊万花試產的 20 套（Q4），重產並驗證。

順序反過來也不會壞：舊後端會忽略 `official_translation`，照舊讓 LLM 翻。

## 4. 影響

- **輸出變少**：全部都有官方中文時，LLM 不必逐句翻譯，每張卡的輸出 token 會明顯變少，產卡速度應該也會變快。
- **輸入變多**：每塊多一行官方中文。
- **世界觀裡的譯名表**（2026-12-02 加的）：情境概要和缺官方中文時的保底翻譯還是會用到它。
- **魔女的夜宴**：翻譯照舊；只有保留範圍改由 `kept_range` 決定。

## 5. 驗證計畫

1. 單元測試：
   - `ContextBuilder`：開啟時每塊帶官方中文、合併的塊中文串接、其中一句缺中文就整塊為 `None`、沒開啟時不帶。
   - `assemble_dialog_turns`：用 `kept_range` 截斷、目標句一定保留、範圍夾回、`kept_range` 寫反時對調。
   - 兩個 creator：有官方中文時 LLM 的翻譯被忽略、缺的才用 LLM、Cloze 翻譯同樣規則。
2. 本機套範本，確認三種情況（全有、部分缺、全缺）的提示詞。
3. 部署後，千恋＊万花兩種卡各試產幾套：`Dialog_JSON` 和 Cloze `Translation` 的每一句都要和 `game_lines.text_zh_hant` 逐字相同，保留範圍合理，情境概要用官方譯名。
4. 魔女的夜宴試產 1～2 套，確認翻譯照舊、範圍正常。

## 6. 回滾

- 程式：revert 這個分支的 commit 並重新部署。
- 試產的卡：照 `build/senren_trial_20261202/ROLLBACK.md` 第一步的方式，用 `delete_child_cards.py --master-nid <母卡> --allow-regen` 刪掉。

## 7. 進度

- [x] §8 的決定（2026-12-02）
- [x] 實作與測試（2026-12-02；多面向審查後補上 warning、schema 必填、共用組卡函式與測試）
- [ ] 部署後刪掉 20 套試產卡、重產並驗證

## 8. 決定（2026-12-02 使用者確認）

| # | 問題 | 決定 |
|---|---|---|
| Q1 | 兩款遊戲都改用官方中文嗎？ | **兩款都改**（2026-12-04；原本先只改千恋＊万花）。用設定控制（D1） |
| Q2 | 某一塊沒有官方中文時怎麼辦？ | **缺的走 LLM 保底；有的在程式裡強制用官方中文**，LLM 沒有機會蓋掉（D3） |
| Q3 | 提示詞要不要附上官方中文給 LLM 參考？ | **要附**（D5） |
| Q4 | 已經產出的卡要不要回填？ | 千恋＊万花試產的 20 套刪掉、部署後重產；魔女的夜宴既有的卡（2026-12-04 決定）由遷移腳本換成官方中文，見 [sabbat_official_zh_migration_FEAT_2026-12-04.md](sabbat_official_zh_migration_FEAT_2026-12-04.md) |
| Q5 | `Dialog_JSON` 的說話者名稱要不要改成中文？ | **繼續用日文** |
