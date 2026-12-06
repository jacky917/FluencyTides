# FEAT — 《ドラクリオット！》加入語料庫與劇情流程圖

| 欄位 | 內容 |
|---|---|
| **創建日期** | 2026-12-06 |
| **性質** | 新增機能（第三款遊戲）＋上線紀錄 |
| **狀態** | 🚧 程式在 PR（`feat/dracu-flowchart`）；資料已上線：語料庫、流程圖版本 4、ES、正式機素材（2026-12-06） |
| **範圍** | 語料庫匯入 `backend/scripts/database/corpus_rebuild/import_dracu_riot.py`（新）；`import_senren_banka.py` 的 `write()` 可指定遊戲；擷取器 `backend/scripts/story/extractors/dracu_riot.py`（新）；適配器 `backend/app/services/story/games/dracu_riot.py`；測試兩個（新） |
| **不動** | 另外兩款遊戲的列；建卡設定（`JP_OFFICIAL_ZH_GAMES`、世界觀提示詞，見 §6） |
| **素材** | `build/story-assets/story/yuzusoft/DracuRiot/`（規格見 `game/ドラクリオット/DR_calib/DR_assets_spec.md`）；校準成果在 `calib/` |
| **關聯文件** | `senren_banka_corpus_import_FEAT_2026-11-08.md`（同樣做法的第二款）、`story_flowchart_FEAT_2026-10-31.md`、`story_assets_vendor_layer_FEAT_2026-12-06.md`、`game_assets_layout_FEAT_2026-12-06.md` |

## 1. 使用者決定（2026-12-06）

- 語料庫**直接寫入** `fluencytides_corpus`（本機與正式機共用同一台 MySQL）。
- **本機＋正式機**都上線：流程圖版本、ES 同步、正式機素材。
- 存檔**不做遊戲內驗證**。
- 主題 `dracu-night`（紅月之夜，PR #88、#89）。

## 2. 和千戀＊萬花不同的地方

| 項目 | 千戀＊萬花 | ドラクリオット！ |
|---|---|---|
| 錨點表 | 一輪 | 繁中、日文兩輪：縮圖、錨定方式取日文輪（`thumb_jp`、`hist_matched_jp`），繁中縮圖放 `attrs.thumb_tw` |
| `hist_matched` | 1、2、4 | 1 backlog、2 backlog_other、**5 probe**（`last_line_probe.py` 讀檔確認的結局最後一句）、0 沒有配對（選項與 3 句收尾） |
| 檔號 | 檔名開頭的數字 | 遊戲內流程圖的檔案代號（`pro01`、`com03`、`miu04`…）；只有選項節點的檔（四個 `★本編－その１４` 臥底檔、`エリナ－その０．５`）用第一個任何種類的節點 |
| 場景連接 | 都在有台詞的場景之間 | 校準的連接照劇本每個標籤走，515 個標籤自己沒有台詞（`Main_part_2`、`select6`、`branch13_1`、`route_azu.ks*start`…）。匯入時**收合**成有台詞的場景之間的直接連接（§3） |
| BGM | 以代號對曲目 | 以封存檔段落對曲目；代號以段落大小對原始 `BGMxx.ogg` 決定（§4.6），38 首都有音檔。標題曲（段 177＝BGM51）不在音樂鑑賞 |
| 存檔 | savestruct，`user` 換成路徑旗標＋路線預設 | PackinOne JPG（同魔女的夜宴）。存檔的 `f` 用預設做法：路徑上選項連接的 `effects`（`com03*select3` 等，和真實存檔同名）。路線計數 `miu_flag` 等與 `sel3_azu`、`sel7_rio` 也在 `f`（校準 `calib_choice_effect_long.jsonl`），但語料庫沒有，存檔不帶；從共通路線後段下載的存檔，後面依計數的分歧（その１５_２ 的路線判定等）可能走預設分支。還沒有路線預設 |
| 分頁 | 檔號百位數 | 檔案在遊戲內流程圖節點的分頁（共通、美羽、莉音、エリナ、ニコラ、梓） |
| after story | 標題選單入口，部分推定 | 五個入口都實測過（`DR_scene_links.json` 的 `menu_entries`）；`unlock` 連接從設定 `clear_*` 的場景出發（尼古拉的檔案在結局後還有只在回想裡的 H 場景，不能用檔案最後一個場景） |

## 3. 中繼標籤的收合（`collapse_relays`）

- 從有台詞的場景出發，沿著連接走到有台詞的場景或劇情結束（`to_scene` 為 null）。
- 一條鏈上有選項就用選項的種類、序號與文字；否則有跳轉就算跳轉，全是順接才是順接。
- 分歧旗標依序串接（`raw_expression` 以 `;` 連起來，`effects` 照順序解析）。
- 每一段都是 `observed` 才算 `observed`，否則 `inferred`。
- 從沒有台詞的場景出發的連接不收（已併進鏈裡）。
- 收合後兩條非選項連接起訖相同：保留跳轉，丟掉跳轉之後的順接。
- 同種類、起訖相同但經過不同中繼的連接是替代的路：條件併成「條件（任一）：A；B…」（去掉 `CheckBranchFlags("…")` 外殼才放得進 255 字）；分歧旗標不同時列為 `conflicts`，不寫入。
- 一條鏈上有兩個以上選項（只會留第一個）列為問題，不寫入。
- 起點格式不對（不是 `<檔名>*<標籤>`）列為問題。沒有任何鏈走到的無台詞場景列為 `orphan_relays`；不在 `MENU_ENTRY_RELAYS`（序章開頭、五個 after story 入口、只在回想出現的 4 個場景）裡就不寫入。
- 走不到有台詞的場景（死路、迴圈）列為問題，不寫入。
- 結果：1,110 條 → 565 條（next 398、choice 114、jump 53；observed 404、inferred 161）；中繼 565 跳，跳轉後的順接 13 條、重複 8 條丟掉，沒有死路、迴圈或旗標衝突；`★本編－その１５_２.ks*Main_part_15_ret → route_jump` 的五條路線條件併成一句；`orphan_relays` 10 個都是選單入口。
- 審查後補上「條件併成一句」之前，資料庫已經匯入：目前這條連接的條件只有第一個（`miu_flag == 0xF`），下次重匯時更正（流程圖要重新擷取才會帶上）。

## 4. 實作紀錄（2026-12-06）

### 4.1 語料庫匯入

```bash
python -m scripts.database.corpus_rebuild.import_dracu_riot --dry-run --material "<repo>/build/story-assets/story/yuzusoft/DracuRiot"
```

```bash
python -m scripts.database.corpus_rebuild.import_dracu_riot --material "<repo>/build/story-assets/story/yuzusoft/DracuRiot"
```

- 在 worktree 跑時 `.env` 不在 worktree：從主 checkout 的 `backend/` 執行 worktree 的腳本（`settings` 依目前目錄找 `.env`）。
- 寫入前查過：資料庫沒有 DracuRiot 的列，紀錄表也沒有引用。
- 結果：`game_lines` id 109013～161750，52,738 句（line 52,685、choice 53）；檔案 70、場景 429、說話者 252、BGM 38 首（當時 4 首 `seg*`，§4.6 已更正）、台詞 BGM 51,308 筆、連接 565 條、注音 572 句；錨定 backlog 52,665、backlog_other 6、probe 11、空 56。

### 4.2 流程圖

```bash
python backend/scripts/story/extractors/dracu_riot.py --out build/dracu_riot --material build/story-assets/story/yuzusoft/DracuRiot --template build/story-assets/story/yuzusoft/DracuRiot/templates/quick.jpg --thumbs build/story-assets/story/yuzusoft/DracuRiot/thumbs --voices build/story-assets/story/yuzusoft/DracuRiot/voices --bgm build/story-assets/story/yuzusoft/DracuRiot/bgm --enable-bgm-audio
```

```bash
python backend/scripts/story/import_story_build.py build/dracu_riot --assets "local:<repo>/build/story-assets"
```

- 360 節點、443 邊、52,738 句；`source_hash` `f49fb8ad…`；**版本 4 上線**。
- 分頁：共通 79 節點／9,291 句、美羽 74／10,262、莉音 29／9,359、エリナ 58／9,097、ニコラ 72／4,275、梓 48／10,454。
- 類型：scene 102、option 114、choice 54、merge 53、condition 31、route_exit 5、ending 1（ノーマルエンド；五條路線的結局接 after story 的 `unlock`，同千戀＊萬花不標成結局）。
- 警告 8 則：尼古拉三段只在回想裡的 H 場景與它們後面的標籤、梓 after story 的 `AEX_anus`（分歧在沒有台詞的選項畫面裡，沒有入邊）。和遊戲一致，不是錯誤。
- 素材：縮圖、語音、BGM 都已在本機素材資料夾（跳過）；當時 BGM 缺 4 首 `seg*`（§4.6 已更正，五個音檔正式機本來就有）。
- 官方標題：場景節點取成員中第一句對得到官方節點的台詞（`fc_node`，沒有時用 `<檔名>*<標籤>`）；檔案第一個節點對不到時取該檔第一個官方場景節點（`★プロローグa` 的台詞都在 `dummy1`）。劇本變體（`variant_kind=variant`）沒有官方節點，標題用檔名＋序號。

### 4.3 ES 與正式機素材

```bash
python scripts/database/Elasticsearch/sync_mysql_to_es.py --game DracuRiot
```

- ES `source`＝`ドラクリオット！`，52,685 筆（`in_corpus=1` 的台詞數），其他遊戲不動。
- 正式機素材（`game_assets_layout_FEAT_2026-12-06.md` D4）：只傳正式機用得到的 `voices`、`thumbs`、`bgm`、`templates`、`art`，約 3.2 GB；檔案數和本機相同（25,614／20,855／74／1／4）。

```bash
tar -C build/story-assets -cf - story/yuzusoft/DracuRiot/voices story/yuzusoft/DracuRiot/thumbs story/yuzusoft/DracuRiot/bgm story/yuzusoft/DracuRiot/templates story/yuzusoft/DracuRiot/art | ssh jacky917@192.168.50.172 'tar -C /DATA/AppData/FluencyTides/backend/data/story-assets -xf -'
```

- 正式機根目錄傳完後剩 4.7 GB（95%）。主機上還有舊位置 `story-assets/story/SabbatOfTheWitch`、`story/SenrenBanka`（廠商層之前的複本，等 `game_assets_layout_FEAT_2026-12-06.md` D6 確認後刪）。
- 正式機的程式是 main：DracuRiot 的版本已經看得到，存檔的變數做法和本 PR 相同（預設的 `save_variables`）。

### 4.4 本機驗證

- 後端用 worktree 的程式（`STORY_ASSETS_DIR` 指本機素材）：遊戲清單有 DracuRiot（存檔、縮圖、語音、BGM 能力都開，`route_presets` 關）；manifest 版本 4、主題 `dracu-night`、存檔欄位 `data_quick_01.jpg`／`data_continue.jpg`。
- 語音 `rio003_001` 回 `audio/mpeg`、縮圖回 `image/jpeg`、BGM `BGM18` 回 `audio/ogg`；`seg137` 回 503（沒有音檔）。
- 存檔下載 `data_quick_01.jpg`：JPEG，`scenePlayer` 是 `★本編－その３（初事件）.ks*Main_part_3`、point 26，`user` 是路徑上的分歧旗標，`lastText` 是那句台詞。
- 瀏覽器：總覽 6 個分頁、紅月之夜主題；美羽分頁的章節帶、選項分歧、▲▼ 捲動鈕；抽屜有縮圖、說話者、BGM 曲名、日／繁台詞、注音、語音與存檔按鈕。

### 4.5 測試

- `tests/test_corpus_import_dracu_riot.py`：收合（直接連接、證據、選項經過中繼、分支展開、死路、迴圈、跳轉優先）、檔案代號、標題、欄位對應、BGM 以段落對曲目、`write()` 用 DR 的 profile 且只刪這款遊戲、內容和 profile 不同款時連線前就停、profile 依欄位名取值（缺欄、多欄拒絕）、空內容拒絕、紀錄表引用時拒絕；收合時的替代條件合併、旗標衝突、一條鏈兩個選項、起點格式錯、沒被走到的中繼，以及 `check()` 對這些情況、缺台詞文字、曲目代號重複的阻擋。
- `tests/test_story_extractor_dracu_riot.py`：分頁、after story、章節、官方標題的三層後備、覆蓋警告、設定、節點檔、樣板檢查、分頁不認得時中止、沒有節點的檔案歸到哪個分頁、適配器（存檔帶路徑上的分歧旗標）。擷取時 after story 的補充連接對不到場景會中止（`SystemExit`）。
- 後端全部通過；`ruff check app scripts tests` 通過。

### 4.6 BGM 代號更正（2026-12-06，PR #90 合併後）

- 原因：舊的 `DR_bgm_titles.json` 用「`bgm_BGMxx` 旗標第一次出現時在播哪首」投票定代號。BGM02、BGM51、BGM53 投不出來，而且段 109（Dazzling Sun）被誤標成 BGM18（BGM18 旗標第一次出現時還在播 BGM02）。
- 重新對照（DR 素材提取 session，離線）：data.xp3 的 BGM 依檔名排序連續存放，每段原始大小和 dump 的 `BGMxx.ogg` 一對一相同、且在封存檔內唯一；`DR_point_table` 的 `bgm_script` 和段號也一致。BGM53（片尾曲）和 BGM35（PianoVer.）是不同檔。
- 線上影響：段 109 的 233 句播錯歌（播成 Boke and Tsukkomi）；段 137 的 2,132 句、標題曲的 51 句沒有聲音。
- 更正：台詞對曲目（`game_line_bgm`，以段落對）本來就對，只改 `game_bgm_tracks.code` 五列（單一交易，先讓出 BGM18）；台詞 id、ES、流程圖版本都不動。

| 段 | 曲目 | 舊代號 | 新代號 |
|---|---|---|---|
| 109 | Dazzling Sun | BGM18 | BGM02 |
| 137 | Boke and Tsukkomi | seg137 | BGM18 |
| 177 | 標題曲 | seg177 | BGM51 |
| 179 | Scarlet (ShortVer.) | seg179 | BGM52 |
| 182 | 只屬於你的我 (ShortVer.) | seg182 | BGM53 |

- 本機素材的 `calib/DR_bgm_titles.json` 換成新版（`MANIFEST.json` 的大小一併更新），之後重匯結果相同。
- 驗證：正式機五個音檔大小和本機相同；正式 API `/api/v1/story/games/DracuRiot/bgm/{BGM02,18,51,52,53}` 都回 200 `audio/ogg`；標題曲的台詞（line 117586，`dr:com14m`）的 `bgm` 是 `BGM51`。
- 曲名（同日）：標題曲 BGM51 遊戲裡沒有自己的曲名。音樂鑑賞定義 `data\soundlist.csv` 的「BGM52,Scarlet (ShortVer.),,bgm_BGM51」表示聽過 bgm51 就解鎖鑑賞的 Scarlet (ShortVer.)（鑑賞播 BGM52）；播放時的曲名圖集 `bgmtitle_*.pbd` 也沒有 bgm51。波形和 BGM52 前奏相同、之後少一軌人聲，判定是伴奏版，曲名照鑑賞填「Scarlet (ShortVer.)」。同時依 `soundlist.csv` 補上 3 個日文曲名（BGM15 きっと大丈夫 (Inst.Ver.)、BGM35 君だけの僕 (PianoVer.)、BGM53 君だけの僕 (ShortVer.)）。`game_bgm_tracks` 這 4 列的曲名已更新（單一交易），其餘 34 首和新表逐筆相同；正式 API 的標題曲台詞回 `titles` = Scarlet (ShortVer.)。

## 5. 驗收

- [x] `game_lines` 中 DracuRiot 有 52,738 列，`story_order` 連號，`(scene, point)` 不重複（匯入的 `check()`）。
- [x] 流程圖版本 4 上線，六個分頁；after story 從通關場景解鎖。
- [x] ES 52,685 筆。
- [x] 正式機素材檔案數和本機相同。
- [x] 本機 API 與瀏覽器檢查（§4.4）。
- [ ] 正式站頁面檢查（PR 合併、CI 部署後）。
- [ ] 下載的存檔在遊戲內讀得到（使用者決定這次不驗證）。

## 6. 後續（不在本計畫）

- ~~建卡：`JP_OFFICIAL_ZH_GAMES` 加 `DracuRiot`（官方繁中已在 `text_zh_hant`）、世界觀提示詞 `app/templates/prompts/worldviews/ドラクリオット！.j2`。~~ 完成（2026-12-07）：
  - 母卡：自他動詞 248 張（動詞對清單同千恋＊万花），核心動詞 344 張（`core_verbs.json` 回寫 `DracuRiot` 的 note id）。兩個 `…::ドラクリオット！::Master` 牌組原本不存在，先用 AnkiConnect `createDeck` 建立，否則 `addNotes` 回 `deck was not found`。
  - 本機 `.env` 與 `.env.example` 的 `JP_OFFICIAL_ZH_GAMES` 加 `DracuRiot`（正式機不讀這個設定）。
  - 世界觀提示詞：分段通讀全部 70 個劇本檔後撰寫；用語與人名的繁中表記取自官方繁中台詞。
  - 世界觀提示詞要部署到正式機才生效：腳本呼叫正式機後端，提示詞在後端組；沒部署時模板 `ignore missing`，卡照樣產但沒有世界觀。
  - dry-run（`--limit 0 --dry-run --game DracuRiot`）：自他動詞 248 張母卡、預計 4,197 張；核心動詞 344 張母卡、預計 4,241 張；兩支都走官方繁中翻譯。正式產卡（呼叫模型）由使用者決定。
- 遊戲的繁中標題（`game_profiles.title_zh_hant` 目前和日文相同）。
- 錯誤處理審查中沒在這次處理的：`NO_ANCHOR`（沒有回想配對的台詞）沒有數量上限；`chapter_label` 沿用前一句時會跨檔；官方標題對不到的節點沒有列出；`packinone.load` 遇到截斷的樣板會丟 `struct.error`／`IndexError` 而不是 `PackError`；省略 `--template`、`--voices` 等時沒有提示。
- 存檔的路線計數：要讓共通路線後段的存檔走對分歧，需要各選項對 `*_flag`、`sel*` 的影響（可由校準的 `calib_choice_effect*.jsonl` 推），或各路線的路線預設；做完後在遊戲內驗證。
