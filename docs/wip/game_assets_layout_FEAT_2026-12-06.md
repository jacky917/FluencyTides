# FEAT — 遊戲素材的存放位置：原版集中在 NAS，壓縮後的集中在 build\story-assets

| 欄位 | 內容 |
|---|---|
| **創建日期** | 2026-12-06 |
| **性質** | 素材整理（搬檔、改設定）＋存放規則 |
| **狀態** | 🚧 整理中：原版已複製到 NAS、壓縮後的已併進 `build\story-assets\story`；多一層廠商、`game_profiles` 改相對路徑、拿掉 `GAME_ASSETS_ROOT` 由 `story_assets_vendor_layer_FEAT_2026-12-06.md` 實作中；舊位置還沒刪（§5） |
| **範圍** | 遊戲素材的兩個存放位置；`.env` 的 `GAME_ASSETS_ROOT`（已拿掉，改讀 `STORY_ASSETS_DIR`）；語料庫 `game_profiles` 的 `voice_dir`／`avatar_dir`；寫死這兩欄的匯入腳本 |
| **不動** | 劇情流程圖的物件鍵與後端讀素材的程式（之後由 `story_assets_vendor_layer_FEAT_2026-12-06.md` 改成 `story/<廠商>/<遊戲>/...`）；口說卡的說話者頭像（`AVATARS_DIR`，VOICEPEAK 等，見 `.env.example` 8c）；校準工作區 `game\<遊戲>\<代號>_calib`（只複製存檔，見 D5） |
| **PR / 進度** | 尚未開 PR |
| **關聯文件** | `docs/archive/senren_banka_materials_FEAT_2026-11-08.md`（千戀＊萬花的成品結構）；`docs/wip/story_flowchart_FEAT_2026-10-31.md`（流程圖素材的物件鍵）；`docs/wip/corpus_db_rebuild_FEAT_2026-10-31.md`（`game_profiles`） |

---

## 1. 問題與動機

素材分散在五個地方，同一份檔案有兩三個複本，也分不清哪裡是原版、哪裡是壓縮過的：

| 位置 | 內容 | 性質 |
|---|---|---|
| `C:\Users\forip\Desktop\WorkSpace\material\yuzusoft\SenrenBanka\` | 千戀＊萬花完整解包（57,515 個檔，約 18 GB） | 原版 |
| `Y:\ゆずソフト\千戀＊萬花\SB_thumbs\` | 千戀＊萬花存檔縮圖（無損 WebP，496×279） | 原版，放在遊戲本體旁邊 |
| `C:\Users\forip\Desktop\WorkSpace\game\サノバウイッチ\SW_calib\thumbs\`、`thumbs.tar.xz` | 魔女夜宴存檔縮圖（JPEG，230×129） | 原版，放在校準工作區 |
| `C:\Users\forip\Desktop\WorkSpace\game\ドラクリオット\DR_thumbs\` | ドラクリオット！存檔縮圖（無損 WebP，496×279） | 原版，放在校準工作區 |
| `Y:\material\yuzusoft\<遊戲>\` 與本機複本 `build\game-assets\yuzusoft\<遊戲>\` | 建卡用的語音、頭像、劇本文字、校準資料 | 壓縮後（`GAME_ASSETS_ROOT` 指這裡） |
| `build\story-assets\story\<遊戲>\` | 流程圖用的縮圖、語音、BGM、存檔樣板、宣傳圖 | 壓縮後（`STORY_ASSETS_DIR` 指這裡），和上一列有約 5 GB 重複 |

## 2. 目標與非目標

**目標**
- G1 原版（解包、存檔縮圖、存檔與存檔樣板、頭像與宣傳圖原圖）集中放在 NAS 的 `Y:\ゆずソフト - 素材\<遊戲>\`。
- G2 壓縮過的（建卡與流程圖用的）只放一處：`build\story-assets\story\<廠商>\<遊戲代號>\`（廠商這一層見 `story_assets_vendor_layer_FEAT_2026-12-06.md`）；建卡管線和流程圖都從 `STORY_ASSETS_DIR` 讀。
- G3 正式機部署時把 `build\story-assets\story` 複製一份到主機，結構不變。

**非目標**
- 不改流程圖的物件鍵，也不改後端讀素材的程式：`build\story-assets\story` 本來就是流程圖的結構，只是多放幾個建卡用的資料夾。
- 不搬校準工作區（D5）。
- 不處理口說卡的說話者頭像（`AVATARS_DIR`），它不是遊戲素材的一部分。

## 3. 設計決策

### D1 原版：`Y:\ゆずソフト - 素材\<遊戲>\`

遊戲資料夾沿用 NAS 上 `Y:\ゆずソフト\` 的名稱（`千戀＊萬花`、`サノバウィッチ`、`ドラクリオット`），底下固定四類：

```text
Y:\ゆずソフト - 素材\<遊戲>\
  unpack\                  解包原檔（整包，唯讀；目前只有千戀＊萬花）
  thumbs\<雜湊前兩碼>\<雜湊>.<副檔名>   存檔縮圖原檔，一律分 00～ff 共 256 個子資料夾
  saves\
    template\              存檔樣板（「縮圖＋存檔資料」的合體檔，不能轉檔）
    savedata_*\            校準用的存檔（從校準工作區複製）
  avatars\
    avatar\                說話者頭像的最高畫質版（透明背景 png，256×256）
    avatar_<背景>\         帶背景的版本（jpg 品質 90；千戀＊萬花 sky／shrine／place，魔女夜宴 sky／school／place）
    avatar_anki\           換新頭像前 Anki 裡的舊頭像（魔女夜宴，備份）
    art\                   宣傳圖原圖
  fglayers\                立繪的圖層表（.json）、衣裝與表情定義（.sinfo）、.stand；從遊戲的加密 .pbd 匯出，
                           合成頭像用（目前只有魔女夜宴，2026-12-06）
```

- 縮圖的檔名是存檔縮圖位元組的 MD5 前 16 字元，畫面相同的台詞共用一張。分 256 個子資料夾，是為了不讓兩萬多個檔擠在同一層（列資料夾、走 SMB 都慢）；這是校準程式 `advlib.ThumbWriter` 的寫法，不是遊戲的格式。
- 三款遊戲的校準程式寫縮圖的方式不同，集中到這裡時統一成上面的結構：

  | 遊戲 | 校準程式寫出的樣子 | 格式 |
  |---|---|---|
  | 魔女夜宴 | 平放 `SW_calib\thumbs\<雜湊>.jpg`，另打包成 `thumbs.tar.xz`（`calib_run.py`、`thumbpack.py`，最早寫的） | 遊戲寫出的 JPEG 原樣 |
  | 千戀＊萬花 | `SB_thumbs\<前兩碼>\<雜湊>.webp`（`advlib.ThumbWriter`） | 存檔裡的 BMP 轉無損 WebP |
  | ドラクリオット！ | 同千戀＊萬花（沿用同一套 `advlib`） | 同千戀＊萬花 |

  魔女夜宴是在 NAS 這份上搬進子資料夾（檔名、內容不變）；校準工作區的 `SW_calib\thumbs` 仍是平放，它的校準程式照常可用。
- 壓縮後的 `thumbs\` 維持平放（`<雜湊>.jpg`），那是流程圖物件鍵的結構。
- 魔女夜宴的存檔縮圖本來就是 JPEG（遊戲存檔內建的格式），所以原版和壓縮後是同一份檔案；仍然放一份在這裡，讓原版齊全。
- 魔女夜宴的完整解包目前不在任何地方（最初的語音與頭像是從 Anki 媒體資料夾取的），之後解包時放進 `unpack\`。

### D2 壓縮後：`build\story-assets\story\<廠商>\<遊戲代號>\`

流程圖的物件鍵（2026-12-06 起多一層廠商，見 `story_assets_vendor_layer_FEAT_2026-12-06.md`），再加上建卡和語料庫匯入要用的資料夾：

```text
build\story-assets\story\yuzusoft\<遊戲代號>\      （遊戲代號：SenrenBanka、SabbatOfTheWitch、DracuRiot）
  voices\<voice_file>.mp3    台詞語音（48 kHz、單聲道、128 kbps）       流程圖、建卡
  thumbs\<雜湊>.jpg          存檔縮圖（JPEG，各遊戲格式見下表）         流程圖
  bgm\<代號>.ogg、.sli       BGM 與循環點                               流程圖
  templates\quick.*          存檔樣板（原樣複製）                       流程圖
  art\                       宣傳圖（webp）                             流程圖
  art\source\                宣傳圖原圖的複本（make_game_art.py 的輸入；正本在 NAS）
  builds\                    建置包 zip（保存用）                       流程圖
  avatars\                   說話者頭像（jpg，place 背景版）             建卡
  avatars_<背景>\            帶背景的頭像三組（jpg）                     建卡（備用）
  text\                      劇本文字（script_lines.jsonl 等）          語料庫匯入
  calib\                     校準成果（錨點表、場景連接、曲名）         語料庫匯入、流程圖擷取
  MANIFEST.json              成品清單                                   make_game_art.py
```

- 語音以 `build\game-assets` 的為準補齊：流程圖匯入時只放了台詞用得到的語音，千戀＊萬花少了 121 個；建卡可能用到，所以補成全部。
- 資料夾名稱用複數（`avatars`）和既有的 `voices`、`thumbs` 一致；舊的 `avatar`、`voice` 不保留。

#### 各遊戲的格式（2026-12-06 實測）

縮圖抽 2,000 張、語音抽 300 個，BGM、宣傳圖、樣板、頭像全看。JPEG 品質由量化表推回（標準表按 libjpeg 公式縮放後比對），ドラクリオット！還沒產出，列的是 `DR_calib\work\build_materials.py`／`build_avatars.py` 的設定。

| 素材 | 魔女夜宴 | 千戀＊萬花 | ドラクリオット！（設定） | 統一 |
|---|---|---|---|---|
| 語音 | MP3 48 kHz 單聲道 128 kbps | 同左 | 同左（`VOICE_ARGS`） | ✅ |
| BGM | 沒有 | Ogg Vorbis 48 kHz 立體聲，品質 6（約 192 kbps），55 首 | Ogg Vorbis 品質 6（`BGM_ARGS`） | ✅（魔女夜宴流程圖沒有 BGM） |
| 縮圖 | JPEG 230×129，品質約 90（遊戲存檔縮圖原樣複製） | JPEG 496×279，品質 85（BMP 轉檔） | JPEG 496×279，品質 85（無損 WebP 轉檔） | 格式統一；尺寸是遊戲原生的存檔縮圖，魔女夜宴本來就只有 230×129 |
| 存檔樣板 | `quick.jpg` | `quick.bmp` | `quick.jpg` | 跟著遊戲的存檔格式，不能轉檔 |
| 宣傳圖 | WebP：cover 1280×720、640×360；original 1920×1080 | 同左；original 1438×810 | 還沒做 | cover 統一；original 是原圖尺寸 |
| 頭像（建卡） | JPEG 256×256 品質 90，place 背景（2026-12-06 從立繪重新合成；柊史、子供寧々從 CG 裁） | 同左（2026-12-06 起 png 只留在 NAS） | 製作中 | ✅（實測時魔女夜宴還是 Anki 原檔照抄的非正方形 JPEG，已換掉） |

### D3 拿掉 `GAME_ASSETS_ROOT`，`game_profiles` 改存相對路徑

（2026-12-06 依 `story_assets_vendor_layer_FEAT_2026-12-06.md` D2、D4 改寫；原本的做法是讓 `GAME_ASSETS_ROOT` 改指 `build\story-assets\story`、`game_profiles` 存 `<遊戲代號>/voices`。）

建卡腳本找素材改成 `STORY_ASSETS_DIR`＋遊戲適配器的 `asset_root()`＋`game_profiles` 的相對資料夾，例 `build\story-assets` / `story/yuzusoft/SabbatOfTheWitch` / `voices`。`game_profiles` 從 `yuzusoft/<遊戲代號>/voice`、`yuzusoft/<遊戲代號>/avatar` 改成：

| game_id | voice_dir | avatar_dir |
|---|---|---|
| SabbatOfTheWitch | `voices` | `avatars` |
| SenrenBanka | `voices` | `avatars` |

由一次性遷移腳本 `scripts/story/migrate_relative_paths.py` 改。

- 語料庫是正式站共用的 MySQL，但只有本機的建卡腳本讀這兩欄（後端 `app/` 沒有用到），改了不影響正式站。
- 重建語料庫的腳本把這兩欄寫死（`corpus_rebuild/content.py`、`corpus_rebuild/import_senren_banka.py`），要一起改，不然重建後又變回舊值。

### D4 部署：把 `build\story-assets\story` 複製到主機

正式機的後端唯讀掛載主機的 `/DATA/AppData/FluencyTides/backend/data/story-assets`（`backend/docker-compose.yml`）。部署時把本機的 `build\story-assets\story` 整個複製到主機的 `/DATA/AppData/FluencyTides/backend/data/story-assets/story`（多一層廠商時的切換順序見 `story_assets_vendor_layer_FEAT_2026-12-06.md` D6）：

- 結構和本機相同，容器不用重啟（後端每次請求才讀檔；已經快取的縮圖要等快取過期）。
- 正式機只用得到 `voices`、`thumbs`、`bgm`、`templates`、`art`；`avatars`、`text`、`calib` 一起複製也沒關係（約 100 MB），但可以不複製。

### D5 校準工作區留在原地

`game\<遊戲>\<代號>_calib` 是校準程式和它的資料，會繼續被拿來跑校準，不搬。只把裡面的存檔（`savedata_*`）和存檔樣板複製到 NAS 的 `saves\`，NAS 那份是保存用。

ドラクリオット！的 `DR_calib\work\build_materials.py` 是從千戀＊萬花整份複製的，`THUMBS_SRC` 還指著千戀＊萬花的 `SB_thumbs`（2026-12-06 發現）。這個檔不在 repo 裡，交給ドラクリオット！的工作階段修正，改成讀 `Y:\ゆずソフト - 素材\ドラクリオット\thumbs`。

### D6 舊位置確認後才刪

複製並驗證完，舊位置才刪；刪除前逐一列出，由使用者確認（§5 第 5 步）。

## 4. 改動清單

### 設定與資料

| 位置 | 改動 |
|---|---|
| 本機 `backend\.env` | 刪 `GAME_ASSETS_ROOT`（改前先備份）；`STORY_ASSETS_DIR` 已是 `build\story-assets` |
| 語料庫 `game_profiles` | 兩列的 `voice_dir`、`avatar_dir` 改成 D3 的值 |

### Backend

| 檔案 | 改動 |
|---|---|
| `backend/.env.example` | 拿掉 `GAME_ASSETS_ROOT`，說明改成從 `STORY_ASSETS_DIR` 讀；`STORY_ASSETS_DIR` 說明補上原版在 NAS 的位置 |
| `backend/app/core/config.py` | 刪 `GAME_ASSETS_ROOT` 欄位 |
| `backend/scripts/database/corpus_rebuild/content.py` | 魔女夜宴的 `voice_dir`／`avatar_dir` 改新值 |
| `backend/scripts/database/corpus_rebuild/import_senren_banka.py` | 千戀＊萬花的 `voice_dir`／`avatar_dir` 改新值；`DEFAULT_MATERIAL`（現在指 NAS 的 `material`）改成 `build/story-assets/story/SenrenBanka` |
| `backend/scripts/story/extractors/senren_banka.py` | `DEFAULT_MATERIAL` 同上；用法說明的 `--template`／`--thumbs`／`--voices`／`--bgm` 改成新路徑 |
| `backend/scripts/story/extractors/sabbat_of_the_witch.py` | 用法說明的路徑改成新路徑 |
| `backend/scripts/story/make_game_art.py` | 說明與用法的遊戲資料夾改成 `build/story-assets/story/<遊戲代號>` |

### 測試

- `test_corpus_repository.py` 改成 `voices`／`avatars` 與 `STORY_ASSETS_DIR`；`test_story_savestruct.py` 的 `SENREN_MATERIAL` 說明例子改成新路徑。

## 5. 實作順序

1. [x] 原版複製到 `Y:\ゆずソフト - 素材\`（§7.1）。
2. [x] `build\game-assets` 獨有的檔案併進 `build\story-assets\story`，語音與 BGM 補齊（§7.2）。
3. [ ] 改 `game_profiles`、本機 `.env`、§4 的程式與說明；用建卡腳本乾跑確認找得到語音與頭像（併入 `story_assets_vendor_layer_FEAT_2026-12-06.md` §5）。
4. [ ] 正式機：把 `build\story-assets\story` 複製到主機（D4）。
5. [ ] 刪舊位置（逐一確認）：
   - `Y:\material\`（NAS 上的壓縮後複本）
   - `build\game-assets\yuzusoft\`（本機的壓縮後複本）
   - `C:\Users\forip\Desktop\WorkSpace\material\yuzusoft\SenrenBanka\`（解包，已在 NAS `unpack\`）
   - `Y:\ゆずソフト\千戀＊萬花\SB_thumbs\`、`game\サノバウイッチ\SW_calib\thumbs\`（含 `thumbs.tar.xz`）、`game\ドラクリオット\DR_thumbs\`（已在 NAS `thumbs\`）

## 6. 驗收

- 原版：每一類的檔案數和來源相同（§7.1）。
- 壓縮後：`build\story-assets\story\<遊戲代號>\` 的語音、縮圖、BGM 檔名集合和 `build\game-assets` 相同；`avatars`、`text`、`calib` 都在。
- 建卡腳本乾跑時，`require_media_dirs` 找得到兩款遊戲的語音與頭像資料夾。
- 流程圖照常讀得到縮圖、語音、存檔樣板（物件鍵沒變）。

## 7. 執行紀錄

### 7.1 原版複製（2026-12-06）

用 `robocopy /E /COPY:DAT /DCOPY:T` 複製，只複製、不刪來源。

每一項複製後的檔數都和來源相同（robocopy 結束碼 1：有檔案複製、沒有錯誤）：

| 來源 | NAS（`Y:\ゆずソフト - 素材\…`） | 檔數 |
|---|---|---|
| `C:\…\WorkSpace\material\yuzusoft\SenrenBanka` | `千戀＊萬花\unpack` | 57,515 |
| `Y:\ゆずソフト\千戀＊萬花\SB_thumbs` | `千戀＊萬花\thumbs` | 21,238 |
| `game\サノバウイッチ\SW_calib\thumbs` | `サノバウィッチ\thumbs`（之後搬進 256 個子資料夾） | 18,092 |
| `game\ドラクリオット\DR_thumbs` | `ドラクリオット\thumbs` | 21,292 |
| `game\千戀＊萬花\SB_calib\savedata_base`、`savedata_orig_backup_20261107-170259` | `千戀＊萬花\saves\` | 6、9 |
| `game\ドラクリオット\DR_calib\savedata_*`（5 個資料夾） | `ドラクリオット\saves\` | 7、5、7、5、8 |
| 存檔樣板（千戀＊萬花 `quick.bmp`、魔女夜宴 `quick_template.jpg`） | `<遊戲>\saves\template` | 各 1 |
| 頭像（千戀＊萬花 12、魔女夜宴 13）與宣傳圖原圖 | `<遊戲>\avatars\avatar`、`avatars\art` | 12＋1、13＋1 |

- 魔女夜宴的解包（`game\SW_dump`，49,671 個檔）要照千戀＊萬花的樣子，每個 xp3 封包一個子資料夾。`SW_dump` 大多平放，看不出來源封包，等解包的工作階段提供「檔案 → 封包」對照後再複製。
- 第一次搬縮圖進子資料夾時，和上面的大量複製同時跑，SMB 搶不到，25 分鐘沒有進度，所以停掉了，等複製完再重跑。

### 7.2 壓縮後合併（2026-12-06）

從 `build\game-assets\yuzusoft\<遊戲代號>\` 複製到 `build\story-assets\story\<遊戲代號>\`：

| 遊戲 | 加進來的 | 補齊的 |
|---|---|---|
| SenrenBanka | `avatars`（12）、`avatars_sky`／`avatars_shrine`／`avatars_place`（各 12）、`text`、`calib`、`MANIFEST.json`、`bgm\*.sli`（48）、`art\source` | 語音 24,861 → 24,982；BGM ogg 54 → 55 |
| SabbatOfTheWitch | `avatars`（13）、`text`、`calib`、`MANIFEST.json`、`art\source` | 無（語音 23,491、縮圖 18,069 本來就齊） |

合併後兩邊的語音、縮圖、BGM 檔名集合相同。
