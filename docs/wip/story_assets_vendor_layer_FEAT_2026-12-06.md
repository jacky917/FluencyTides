# FEAT — 壓縮後的素材多一層廠商（`story/yuzusoft/<遊戲代號>/…`），資料庫只存相對路徑

| 欄位 | 內容 |
|---|---|
| **創建日期** | 2026-12-06 |
| **性質** | 物件鍵結構調整＋資料庫改存相對路徑（一次性遷移） |
| **狀態** | 🚧 實作中：程式與測試完成（§5 第 1 步）；接著遷移乾跑、主機複製、本機搬移、部署（§8 Q4 待決定） |
| **範圍** | 遊戲適配器（`app/services/story/base.py`、`games/*`）；流程圖讀素材（`app/services/story/service.py`）；`SavesConfig`；流程圖擷取、匯入、宣傳圖腳本（`backend/scripts/story/`）；建卡腳本找素材的方式（`scripts/common/database/corpus_repository.py`）；語料庫 `story_builds.config` 的 `saves.template`、`game_profiles` 的 `voice_dir`／`avatar_dir`；設定 `GAME_ASSETS_ROOT`；本機 `build\story-assets\story` 與正式機主機的素材資料夾 |
| **不動** | 網址（`/api/v1/story/games/{game}/thumbs/{hash}` 等）與前端；檔名與檔案內容；原版的 NAS 結構（`Y:\ゆずソフト - 素材\<遊戲>\`，見 `game_assets_layout_FEAT_2026-12-06.md` D1） |
| **PR / 進度** | 分支 `docs/game-assets-layout`，尚未開 PR |
| **關聯文件** | `docs/wip/game_assets_layout_FEAT_2026-12-06.md`（壓縮後集中在 `build\story-assets\story` 的決定，本計畫改它的 D2、D3）；`docs/wip/story_flowchart_FEAT_2026-10-31.md`（物件鍵的原始設計） |

---

## 1. 問題與動機

壓縮後的素材集中在 `build\story-assets\story\<遊戲代號>\` 之後，遊戲直接放在 `story\` 底下，沒有廠商這一層。原版那邊（`Y:\ゆずソフト - 素材\`）是按廠商分的，之後加別家的遊戲時，壓縮後這邊會全部混在同一層。

這個資料夾的結構就是流程圖的物件鍵（`story/<遊戲代號>/thumbs/<雜湊>.jpg` 等），所以加一層資料夾不只是搬檔。更根本的問題是：**資料庫存的是完整路徑**。存檔樣板存 `story/SabbatOfTheWitch/templates/quick.jpg`，`game_profiles` 存 `yuzusoft/SabbatOfTheWitch/voice`，資料夾結構一改，資料庫就要跟著遷移；這次是第二次（上一次是 `game_assets_layout` 把 `voice` 改成 `voices`），以後再調整還會有第三次。

這次一併把資料庫改成只存「遊戲根目錄底下的相對路徑」，根目錄（廠商＋遊戲代號）只由程式決定。遷移只做這一次，以後結構再變只改程式和搬檔。

物件鍵與路徑現在出現在這些地方（2026-12-06 查證）：

| 位置 | 內容 |
|---|---|
| `app/services/story/service.py` | `thumb_key`、`art_key`、`voice_key`、`bgm_key` 四個函式寫死 `story/{game_id}/…`；存檔下載直接拿 `config.saves.template` 當物件鍵讀 |
| 語料庫 `story_builds.config` 的 `saves.template` | 存檔樣板的完整物件鍵：build 1（魔女夜宴，已退役）與 build 2（魔女夜宴，上線中）是 `story/SabbatOfTheWitch/templates/quick.jpg`，build 3（千戀＊萬花，上線中）是 `story/SenrenBanka/templates/quick.bmp` |
| 語料庫 `game_profiles` 的 `voice_dir`／`avatar_dir` | 相對於 `GAME_ASSETS_ROOT` 的完整路徑：`yuzusoft/<遊戲代號>/voice`、`yuzusoft/<遊戲代號>/avatar`。只有本機的建卡腳本讀，後端 `app/` 沒有用到 |
| `scripts/story/extractors/*.py` | `TEMPLATE_KEY`（完整物件鍵）、manifest 的 `thumbs_prefix`／`voices_prefix`／`bgm_prefix`、`templates` 對照表的鍵 |
| `scripts/story/common/package.py` | 驗證時用 `saves.template` 去 `templates` 對照表找檔案；`source_hash` 算進設定與樣板的鍵 |
| `scripts/story/import_story_build.py` | 上述 prefix 沒給時的預設值，以及建置包 zip 的 `story/{game_id}/builds/…` |
| `scripts/story/make_game_art.py` | 宣傳圖上傳到 `story/{game_id}/art/…` |
| `scripts/common/database/corpus_repository.py` | `assets_dir()` 把 `GAME_ASSETS_ROOT` 接上 `voice_dir`／`avatar_dir` |
| 重建腳本 | `corpus_rebuild/content.py`、`corpus_rebuild/import_senren_banka.py` 寫死 `voice_dir`／`avatar_dir` |
| 測試 | `test_story_api.py`（4 處）、`test_story_game_art.py`（3 處）寫死物件鍵 |
| `app/schemas/story.py` | `SavesConfig` 的錯誤訊息舉例 `story/<遊戲>/templates/quick.jpg` |

## 2. 目標與非目標

**目標**
- G1 壓縮後的素材放在 `build\story-assets\story\<廠商>\<遊戲代號>\`，物件鍵是 `story/<廠商>/<遊戲代號>/…`；目前兩款遊戲的廠商都是 `yuzusoft`。之後的ドラクリオット！也一樣放在 `yuzusoft\` 底下（2026-12-06 使用者決定），遊戲代號是 `DracuRiot`（2026-12-06 使用者決定）。它的成品（`DR_calib\work\build_materials.py --out`）等本計畫的程式改好後，直接產到 `build\story-assets\story\yuzusoft\DracuRiot\`。
- G2 每款遊戲的根目錄（廠商＋遊戲代號）只由遊戲適配器決定，後端和腳本都從那裡取，不在各處寫死 `yuzusoft`。
- G3 資料庫只存遊戲根目錄底下的相對路徑（`templates/quick.jpg`、`voices`、`avatars`）。以後根目錄再變（換廠商名稱、再加一層、改到別的儲存位置），只改程式和搬檔，資料庫不用再遷移。
- G4 切換過程中正式站的縮圖、語音、BGM、宣傳圖都不中斷；存檔下載最多中斷幾分鐘（D6）。

**非目標**
- 不改網址、不改前端：網址用遊戲代號，物件鍵只在後端內部。
- 不重新擷取或重新匯入建置版本：只改既有版本設定裡的 `saves.template`（D5）。
- 不處理 MinIO（D7）。

## 3. 設計決策

### D1 根目錄由遊戲適配器決定

`StoryGame`（`app/services/story/base.py`）加一個類別屬性 `vendor: str`，兩款遊戲的適配器都設成 `"yuzusoft"`。再加一個方法回傳這款遊戲素材的根物件鍵：

```python
def asset_root(self) -> str:
    """story/<vendor>/<game_id>；沒有 vendor 時是 story/<game_id>。"""

def asset_key(self, rel: str) -> str:
    """根物件鍵接上相對路徑：asset_key("thumbs/ab12.jpg") → story/yuzusoft/<game_id>/thumbs/ab12.jpg。"""
```

`service.py` 的四個 `*_key` 和存檔下載都改用 `get_story_game(game_id).asset_key(...)` 組物件鍵（提供素材時沒有適配器的遊戲退回預設，和以前一樣讀 `story/<遊戲代號>`）。寫入或尋找素材檔的地方（匯入、宣傳圖、建卡、擷取器的預設素材資料夾）改用 `require_story_game()`：沒有適配器就報錯，不會默默放到沒有廠商層的位置。

- **選了**：適配器屬性（2026-12-06 使用者決定）。廠商是遊戲的固定屬性，跟分頁、存檔格式放在一起；不用改資料表。
- **放棄**：`game_profiles` 加 `vendor` 欄位。要改語料庫的結構，而且後端每次組物件鍵都要先查資料庫。
- **放棄**：把根物件鍵放進每個建置版本的設定。舊版本要逐一補值，而且同一款遊戲不同版本的素材本來就放在同一處。

基底類別的其他屬性都有預設值，所以只建卡、沒有流程圖的遊戲也只要一個填 `game_id`、`vendor` 的最小適配器。

### D2 資料庫只存相對路徑

| 欄位 | 現在 | 改成 |
|---|---|---|
| `story_builds.config` 的 `saves.template`（build 1、2） | `story/SabbatOfTheWitch/templates/quick.jpg` | `templates/quick.jpg` |
| `story_builds.config` 的 `saves.template`（build 3） | `story/SenrenBanka/templates/quick.bmp` | `templates/quick.bmp` |
| `game_profiles.voice_dir`（兩款） | `yuzusoft/<遊戲代號>/voice` | `voices` |
| `game_profiles.avatar_dir`（兩款） | `yuzusoft/<遊戲代號>/avatar` | `avatars` |

- 相對的基準都是這款遊戲的根目錄（D1 的 `asset_root()`）。
- `SavesConfig` 的檢查維持「相對、不含 `.`／`..`」，說明和錯誤訊息改成「相對於遊戲素材根目錄（例 `templates/quick.jpg`）」。
- 千戀＊萬花的帶背景頭像（`avatars_sky` 等）不在資料庫裡，建卡腳本自己接，不受影響。

### D3 擷取器、建置包、匯入跟著改成相對路徑

- 擷取器的 `TEMPLATE_KEY` 改成 `templates/quick.jpg`（魔女夜宴）、`templates/quick.bmp`（千戀＊萬花）；manifest 的 `templates` 對照表也用這個相對鍵，`package.py` 的驗證不用改（它只比對設定和對照表是否一致）。
- manifest 的 `thumbs_prefix`／`voices_prefix`／`bgm_prefix` 拿掉：匯入一律上傳到 `asset_key("thumbs/")`、`asset_key("voices/")`、`asset_key("bgm/")`。這三個欄位現在存的是完整物件鍵，留著就違反 G3；也沒有哪款遊戲需要放在別的子資料夾。匯入時讀到舊建置包帶這三個欄位就報錯，請重新擷取。
- 存檔樣板上傳到 `asset_key(<相對鍵>)`；建置包 zip 上傳到 `asset_key("builds/<build_id>/package.zip")`。
- `make_game_art.py` 上傳到 `asset_key("art/…")`。

`source_hash` 有算進設定與樣板的鍵（`scripts/story/common/package.py`），改成相對鍵後，就算內容沒變，雜湊也會不同，所以下一次擷取、匯入會被當成新內容，產生一個新版本，而不是「內容沒變、跳過」。這只是多一個版本號，不影響正式站；遷移腳本不重算雜湊，因為重算要重新擷取整個建置包。

### D4 建卡腳本改用 `STORY_ASSETS_DIR`，拿掉 `GAME_ASSETS_ROOT`

建卡腳本找素材的方式改成：

```text
STORY_ASSETS_DIR / asset_root() / voice_dir
例：build\story-assets / story/yuzusoft/SabbatOfTheWitch / voices
```

`asset_root()` 是物件鍵，本來就以 `STORY_ASSETS_DIR` 為根（流程圖的本機素材就是這樣讀的），所以 `GAME_ASSETS_ROOT` 會跟 `STORY_ASSETS_DIR` 指向同一處，留著只會多一個要同步的設定。建議拿掉（§8 Q5）：

- `app/core/config.py` 刪 `GAME_ASSETS_ROOT`；`.env.example` 刪掉那一段，`STORY_ASSETS_DIR` 的說明補「建卡腳本也讀這裡」。
- 本機 `backend/.env`：先備份，再刪 `GAME_ASSETS_ROOT`（`STORY_ASSETS_DIR` 已經是 `build\story-assets`）。正式機的 `.env` 沒有這個欄位（建卡只在本機跑），不用改。
- `corpus_repository.py` 的 `assets_dir()` 改成接 `STORY_ASSETS_DIR`＋`find_story_game(game_id).asset_root()`；沒有適配器的遊戲報錯並說明要加適配器。錯誤訊息裡提到 `GAME_ASSETS_ROOT` 的地方一起改。

### D5 遷移腳本（只做這一次）

寫一支 `scripts/story/migrate_relative_paths.py`，把 D2 的四個欄位改成相對路徑：

- `saves.template`：去掉開頭的 `story/<遊戲代號>/`。
- `game_profiles`：`voice_dir` 改成 `voices`、`avatar_dir` 改成 `avatars`。
- 預設乾跑，列出每一列改前改後的值；`--apply` 才寫入。
- 寫入前把要改的值（改前、改後）存成 JSON 檔，附還原指令；`--restore` 只接受同一個語料庫的備份檔。
- 每次更新都帶「目前的值必須是預期的值」的條件，對不上就整批回滾。
- 有不認得的值時 `--apply` 不寫入、以錯誤結束。
- 已經是相對路徑的跳過，所以重跑沒關係。
- 退役的版本（build 1）也一起改，之後切回去才不會找不到樣板。
- `story_builds` 只改 `saves.template`，`graph`、`stats`、`source_hash` 都不動。

### D6 切換順序：先複製、再部署、立刻遷移、最後刪舊的

1. **主機複製**：把 `/DATA/AppData/FluencyTides/backend/data/story-assets/story/<遊戲代號>/` 複製到 `…/story/yuzusoft/<遊戲代號>/`。用硬連結（`cp -al`），不多佔空間（約 5 GB 的檔案只多目錄項）。這時正式站還是舊程式，讀舊位置，不受影響。
2. **本機搬移**：`build\story-assets\story\<遊戲代號>\` 搬到 `build\story-assets\story\yuzusoft\<遊戲代號>\`。本機的流程圖在第 4 步之前讀不到素材。
3. **合併、部署**：新程式上線，縮圖、語音、BGM、宣傳圖都改讀新位置（第 1 步已經就位）。存檔樣板這時還是舊的完整鍵，新程式會接成 `story/yuzusoft/<遊戲代號>/story/<遊戲代號>/…` 而讀不到，**存檔下載暫時失敗**。
4. **立刻遷移**：部署完成後馬上跑 D5 的遷移腳本（乾跑已在部署前確認過）。存檔下載恢復。第 3～4 步之間只有存檔下載受影響，時間是部署完成到跑完遷移，幾分鐘內。
5. **刪舊位置**：確認正式站的縮圖、語音、BGM、宣傳圖、存檔下載都正常後，刪主機上的 `story/<遊戲代號>/`（硬連結，刪了不影響新位置）。本機舊位置第 2 步已經搬走。

順序反過來（先遷移、再部署）一樣會有空檔：舊程式拿相對鍵當完整鍵讀不到樣板。兩種空檔一樣長，先部署的好處是遷移失敗時可以直接重跑，不用回退程式。不寫「新舊兩種格式都認」的相容程式：空檔只影響存檔下載幾分鐘，相容程式之後還要再拆。

語料庫是本機和正式站共用的。第 4 步之後，本機主目錄（main）如果還是舊程式，建卡腳本會找不到語音、頭像；拉到新程式就好。

### D7 MinIO

不處理（2026-12-06 使用者決定：暫時用不上）。

## 4. 改動清單

### Backend

| 檔案 | 改動 |
|---|---|
| `app/services/story/base.py` | `StoryGame.vendor`、`asset_root()`、`asset_key()` |
| `app/services/story/games/sabbat_of_the_witch.py`、`senren_banka.py` | `vendor = "yuzusoft"` |
| `app/services/story/games/dracu_riot.py`（新） | ドラクリオット！的最小適配器（`vendor = "yuzusoft"`）：還沒有流程圖，但建卡腳本靠它找根目錄 |
| `app/services/story/registry.py` | `find_story_game()`：只回傳註冊過的適配器（不退回預設）；`require_story_game()`：沒有適配器就報錯，給寫入或尋找素材檔的地方用 |
| `app/services/story/service.py` | `thumb_key`、`art_key`、`voice_key`、`bgm_key` 與存檔下載改用 `asset_key()`；說明裡的物件鍵例子 |
| `app/schemas/story.py` | `SavesConfig` 的說明與錯誤訊息（D2） |
| `app/core/config.py` | 刪 `GAME_ASSETS_ROOT`（§8 Q5）；`STORY_ASSETS_DIR` 的說明 |
| `scripts/story/extractors/*.py` | `TEMPLATE_KEY` 改相對鍵；拿掉三個 prefix；用法說明的路徑 |
| `scripts/story/import_story_build.py` | 上傳改用 `asset_key()`；讀到舊 prefix 欄位報錯；要上傳素材但遊戲沒有適配器時不匯入 |
| `scripts/story/make_game_art.py` | 上傳的物件鍵改用 `asset_key()`；沒有適配器時在產生檔案前就報錯；用法說明的路徑 |
| `scripts/story/migrate_relative_paths.py`（新） | D5 的遷移腳本 |
| `scripts/common/database/corpus_repository.py` | `assets_dir()` 改接 `STORY_ASSETS_DIR`＋`asset_root()`（D4）；說明與錯誤訊息 |
| `scripts/database/corpus_rebuild/content.py`、`import_senren_banka.py` | `voice_dir`／`avatar_dir` 改成 `voices`／`avatars`；`DEFAULT_MATERIAL` 多一層 `yuzusoft` |
| `scripts/story/extractors/senren_banka.py` | `DEFAULT_MATERIAL` 多一層 `yuzusoft` |
| `scripts/fastapi_client/JP_CoreVerb/generate_child_cards.py`、`JP_VerbPair/generate_child_cards.py` | 說明裡「相對於 `GAME_ASSETS_ROOT`」的文字 |
| `.env.example` | 刪 `GAME_ASSETS_ROOT` 一段；`STORY_ASSETS_DIR` 的說明 |

`game_assets_layout` 那份已提交（c4710ce）的程式改動把這些值改成了 `SabbatOfTheWitch/voices` 這種沒有廠商的完整相對路徑，這次一併改成上表的值。

### 測試

- `asset_root()`／`asset_key()`：有廠商、沒廠商兩種。
- `service.py`：四種素材和存檔樣板都從 `story/yuzusoft/<遊戲代號>/…` 讀到（改 `test_story_api.py` 既有的 4 處）。
- `SavesConfig`：相對鍵通過，含 `..` 或開頭是 `/` 的拒絕。
- `import_story_build.py`：上傳到新物件鍵；帶舊 prefix 欄位的建置包報錯。
- `make_game_art.py`：上傳到新物件鍵（改 `test_story_game_art.py` 的 3 處）。
- `corpus_repository.assets_dir()`：接出 `STORY_ASSETS_DIR/story/yuzusoft/<遊戲代號>/voices`；沒有適配器的遊戲報錯。
- 遷移腳本：乾跑不寫入；`--apply` 只改 D2 的四個欄位；已經是相對路徑的跳過；備份檔內容正確。

### 文件

- `game_assets_layout_FEAT_2026-12-06.md` 的 D2、D3、§4 改成多一層廠商、資料庫存相對路徑；D3 的 `GAME_ASSETS_ROOT` 改成「拿掉，改用 `STORY_ASSETS_DIR`」。

## 5. 實作順序

1. 程式與測試（§4），開 PR，先不合併。
2. 遷移腳本對正式資料乾跑，使用者確認改前改後的值。
3. 主機複製（D6 第 1 步），依 §8 Q4 的方式執行。
4. 本機搬移（D6 第 2 步）；本機 `.env` 備份後刪 `GAME_ASSETS_ROOT`。
5. 合併、部署（D6 第 3 步），部署完成馬上 `--apply` 遷移（D6 第 4 步），驗收 §6。
6. 刪主機舊位置（D6 第 5 步），使用者確認後才刪。

## 6. 驗收

- 正式站：兩款遊戲的流程圖都看得到縮圖，語音、BGM 能播，遊戲清單的宣傳圖正常，各下載一份存檔，遊戲讀得進去。
- 本機：流程圖同上；建卡腳本乾跑（`--limit 1 --dry-run`，兩款遊戲）找得到語音與頭像。
- 語料庫：三個建置版本的 `saves.template` 都是 `templates/quick.*`；`game_profiles` 兩列是 `voices`／`avatars`。
- 程式裡除了適配器的 `vendor`，找不到寫死的 `yuzusoft`（`grep -rn yuzusoft backend/app backend/scripts`）。

## 7. 風險與擴展性

- **存檔下載的空檔**：D6 第 3～4 步之間存檔下載會失敗，其他素材不受影響。部署前先乾跑確認，部署完成後立刻 `--apply`，把空檔壓在幾分鐘內。
- **快取**：後端把縮圖放在記憶體 LRU 快取，以物件鍵當鍵；換物件鍵後第一次請求會重新讀檔，不會讀到錯的。
- **硬連結**：主機的資料夾在同一個檔案系統上才能用 `cp -al`；不在同一個時退回一般複製（多佔約 5 GB，刪舊位置後收回）。
- **以後還要不要遷移**：根目錄的所有變化（改廠商名稱、加層、搬到別的儲存）只改適配器和搬檔，資料庫不動。只有遊戲根目錄「底下」的資料夾改名（例如 `voices` 改成 `audio`）才要動資料庫，這屬於檔案結構本身的改動，機率很低，而且同樣是改相對值。
- **只建卡的遊戲也要適配器**：建卡腳本靠適配器找根目錄（D4）。基底類別的屬性都有預設值，最小的適配器只有兩行。

## 8. 待決定

- **Q1 廠商放哪裡**：遊戲適配器（已決定，D1）。
- **Q2 資料庫存什麼**：只存遊戲根目錄底下的相對路徑（已決定，D2；2026-12-06 使用者選「A＋相對路徑」）。
- **Q3 MinIO**：不處理（已決定，D7）。
- **Q4 主機上的操作**：D6 第 1、5 步要在 NAS 主機上執行，由我給 sudo 指令你執行，還是你同意後我用 SSH 執行。
- **Q5 `GAME_ASSETS_ROOT`**：拿掉，建卡腳本改讀 `STORY_ASSETS_DIR`（D4）。2026-12-06 使用者說「開始實作」時照建議做；要保留的話，替代方案是改成指向 `build\story-assets`，兩個設定同值。
