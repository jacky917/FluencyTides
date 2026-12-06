# 劇情流程圖：依遊戲與節點自動播放 BGM（附帶：台詞抽屜縮圖放大）

- 日期：2026-12-06
- 狀態：**已實作（分支 `feat/story-bgm-playback`）；§6 依遊戲原版決定；正式機要放音檔、打開魔女的夜宴的 `bgm_audio`（D7）**
- 分支（實作時開）：從 `main` 開 `feat/story-bgm-playback`，PR 合回 `main`
- 相關文件：`story_flowchart_FEAT_2026-10-31.md` §12「BGM 預留」、`game_assets_layout_FEAT_2026-12-06.md`、`dracu_riot_flowchart_FEAT_2026-12-06.md`（PR #92 的 BGM 代號更正）

## 1. 現況調查（2026-12-06）

### 1.1 三個遊戲的 BGM 狀態

正式站資料用區網直連正式機後端（`192.168.50.172:8000`，`git_sha` cff18b0）逐首請求 `GET /api/v1/story/games/{game}/bgm/{code}` 確認；語料庫是本機與正式站共用的那一份。

| | 魔女的夜宴（SabbatOfTheWitch，build 2） | 千戀＊萬花（SenrenBanka，build 3） | ドラクリオット！（DracuRiot，build 4） |
|---|---|---|---|
| `game_bgm_tracks` 曲目數 | 50 | 54 | 38 |
| 有日文／中文曲名 | 49／49（缺 `BGM51`，0 句用到） | 53／53（缺 `BGM01I`，154 句用到） | 38／38（PR #92 已補齊） |
| 台詞有 BGM 的比例 | 49,472／53,242 | 54,584／55,770 | 51,262／52,738 |
| 上線版本設定 `bgm_audio` | **沒有這個欄位（＝false）** | true | true |
| `capabilities.bgm` | **false** | true | true |
| 正式站音檔 | **全部 404（50 首都沒有）** | 54／54 拿得到（`audio/ogg`） | 38／38 拿得到（`audio/ogg`） |
| 本機 `build/story-assets/story/yuzusoft/<遊戲>/bgm/` | **沒有這個資料夾** | 55 個 `.ogg`（多一首 `BGM61`，語料庫沒有）＋48 個 `.sli` | 38 個 `.ogg`＋36 個 `.sli` |
| 循環點檔 `.sli` 沒有的曲子 | （原檔）`BGM37`、`BGM40`、`bgm01`、`BGM51v`、`BGM52`～`BGM57` | `SONGOP`、`SONGED1`～`SONGED6`（歌曲短版） | `BGM52`、`BGM53`（歌曲短版） |

**魔女的夜宴缺的東西**：音檔已經解包在 NAS `Y:\ゆずソフト - 素材\サノバウィッチ\unpack\bgm\`，50 首和語料庫代號一一對上（Opus 48 kHz 立體聲約 128 kbps，共 223 MB，41 個 `.opus.sli`）。只要：

1. 轉成和另外兩款一致的 Ogg Vorbis 品質 6（`game_assets_layout` §各遊戲格式），檔名統一成語料庫代號（`bgm01.opus` → `BGM01.ogg`、`BGM51v` → `BGM51V`），`.sli` 一起改名複製。
2. 放到本機 `build/story-assets/story/yuzusoft/SabbatOfTheWitch/bgm/` 與正式機 `/DATA/AppData/FluencyTides/backend/data/story-assets/story/yuzusoft/SabbatOfTheWitch/bgm/`。
3. 把上線版本（build 2）的 `config.bgm_audio` 設成 true（見 D7）。

### 1.2 前端目前用到 BGM 的地方

- `components/story/StoryLineDrawer.tsx`：台詞抽屜每句說話者旁顯示曲名（`lib/storyBgm.ts` 決定語言與提示框），`capabilities.bgm` 為 true 時曲名是播放鍵；它自己開一個 `useVoicePlayer`（`loop: true, volume: 0.5`），換節點或關抽屜時停止。
- `lib/storyGames.ts`：遊戲卡片的功能標籤顯示「BGM」。
- `api/story.ts`：`bgmUrl`、`probeBgm`。
- 沒有任何「進遊戲就播」「換節點換曲」的邏輯；音量固定 0.5，不記住設定。

### 1.3 後端

- `GET /story/games/{game}/bgm/{code}`：只回音檔（`.ogg` 優先、`.mp3` 次之），`bgm_audio` 關閉時一律 404。`.sli` 不提供。
- 沒有「節點 → BGM」的資料：前端要等抽屜載入台詞才知道曲子。

## 2. 目標與非目標

**目標**
- G1 從遊戲清單點進某個遊戲（`/story/:gameId`），開始播放這款遊戲的「進場曲」。
- G2 點選流程圖節點（場景、選項等）時，改播這個節點對應的 BGM；同一首就不重播。
- G3 一次只有一首在播（包含台詞抽屜的曲名播放鍵）。
- G4 符合瀏覽器自動播放限制：沒有使用者手勢時不強播，改顯示「點一下開始播放」。
- G5 離開遊戲頁（換頁、回遊戲清單）就停止。
- G6 有靜音與音量控制，記在瀏覽器（`localStorage`），三款遊戲共用。
- G7 三款遊戲都能播（魔女的夜宴要先補音檔）。
- G8（附帶）台詞抽屜的存檔縮圖放大，見 §7。

**非目標**
- 不做播放清單、上一首／下一首、鑑賞模式。
- 不改語料庫的 BGM 資料（代號、曲名維持 PR #92 之後的狀態）。
- 不處理 `BGM61`（千戀＊萬花本機多出來、語料庫沒有的一首）。

## 3. 設計

### D1 節點對應的 BGM：後端算好，一次給前端

新增端點 `GET /story/games/{game}/bgm-map`（`capabilities.bgm` 為 false 時 404）：

```json
{
  "build_id": 4,
  "entry": "BGM51",
  "nodes": {"dr:com01_part001": "BGM28", "dr:com03_part003_01B": "BGM19", "dr:com02": null},
  "tracks": {
    "BGM28": {"code": "BGM28", "titles": {"ja-JP": "Awakening of the Twilight"}, "gallery_no": 2,
              "loop": {"start": 1393088, "end": 4879760}},
    "BGM51": {"code": "BGM51", "titles": {"ja-JP": "Scarlet (ShortVer.)"}, "gallery_no": null,
              "loop": {"start": 735744, "end": 4062432}}
  }
}
```

- **節點的 BGM** ＝ 這個節點第一句的 `ord = 0` 那首（進這個場景時遊戲正在播的曲子）；第一句沒有 BGM 時值是 `null`（遊戲在那裡靜音）。一次 SQL：`story_node_lines` 取每個節點最小 `seq` 那句，left join `game_line_bgm`（`ord = 0`）、`game_bgm_tracks`。
- 沒有台詞的節點（合流、條件分歧等）不出現在 `nodes` 裡，前端沿用上一首（§6 Q1）。
- **`entry`（進場曲）**：各遊戲的標題畫面 BGM，寫在遊戲適配器的 `title_bgm`（`base.py` 預設 None，§6 Q3）；不在語料庫的（千戀＊萬花 `BGM61`）也放進 `tracks`，沒有曲名時前端顯示「標題畫面」。
- **`loop`**：讀 `bgm/<代號>.sli` 的 `Link { From=…; To=… }`（取樣點位置），沒有 `.sli` 時是 null。單位是原檔的取樣點；音檔保留原本的取樣率（ドラクリオット！44.1 kHz、另外兩款 48 kHz），前端從檔頭（Vorbis 識別標頭）讀取樣率換算成秒，所以回應不帶 `sample_rate`。
- 所有 `.sli` 同時讀，每個最多等 3 秒：本機沒有 `.sli` 的曲子會改問 MinIO，MinIO 連不上時每次要等用戶端重試約 15 秒（2026-12-07 本機實測：整張表 18 秒 → 3 秒）。逾時當成沒有循環點（整首循環）。
- `.sli` 用 UTF-16（有 BOM）或 UTF-8 解碼，壞掉的位元組換成替代字元；解不出 `Link` 時 `loop` 為 null 並記警告，不會讓整張表失敗。
- 結果以 `build_id` 為鍵放在記憶體（最多 8 個版本，和劇情圖一樣每個版本算一次）。有 `.sli` 因為來源出錯或逾時沒讀到時**不快取**，下次請求重讀；`.sli` 確定不存在則照常快取。回應不加 `Cache-Control`（表只有幾 KB，前端以 `build_id` 為查詢鍵、不會重抓）。

為什麼不讓前端從抽屜的台詞自己推：點節點當下抽屜的台詞還在載入，曲子會晚一拍才換；而且合流、條件分歧這類沒有台詞的節點完全拿不到資料。一次拿整張表只有幾 KB（節點 255～360 個）。

統計（上線版本）：

| | 魔女的夜宴 | 千戀＊萬花 | ドラクリオット！ |
|---|---|---|---|
| 節點總數 | 331 | 255 | 360 |
| 有台詞的節點 | 276 | 240 | 270 |
| 其中整個節點沒有 BGM | 1 | 0 | 2 |
| 其中第一句沒有 BGM（值為 null，靜音） | 10 | 30 | 19 |
| 沒有台詞的節點（合流、條件、路線出口等）→ 沒有對應 | 55 | 15 | 90 |
| 節點內 BGM 不只一首 | 128 | 126 | 106 |

### D2 前端播放器：頁面層級一個、用 Web Audio API

- 新增 `lib/bgmPlayer.ts`（純邏輯，可測）與 `hooks/useStoryBgm.ts`，掛在 `pages/StoryGraph.tsx`。頁面卸載＝停止（G5）。
- 用 Web Audio API（`AudioContext`＋`AudioBufferSourceNode`），因為：
  - 遊戲的 BGM 是「前奏播一次、之後在循環段反覆」：`.sli` 的循環點可以直接設成 `loopStart`／`loopEnd`，接縫無聲隙；`<audio loop>` 只能整首重頭播，每次都會重聽前奏。
  - 切換時用 `GainNode` 做淡出，不會兩首疊在一起（G3）。
- 切換流程：淡出目前那首（約 0.4 秒）→ 停止並釋放 → 開始新的一首（淡入約 0.4 秒）。新曲子還在下載時按下別的節點，以最後一次為準（每次切換帶遞增的序號，舊的下載回來就丟掉）。
- 解碼後的音訊只留目前那首與上一首（解碼後是 32-bit 浮點，3 分鐘立體聲約 70 MB），不做大量快取；音檔本身靠瀏覽器 HTTP 快取（後端已給一年 `immutable`）。
- 循環段的取樣率從音檔檔頭讀（Vorbis 識別標頭；Opus 一律 48 kHz）；讀不出來（例：MP3）時忽略循環段、整首循環並在主控台警告。
- 換曲時顯示「♪ 曲名」浮窗（`StoryBgmIndicator`，4 秒後淡出，§6）。
- 沒有 `loop`（歌曲短版等）：見 §6 Q4。

### D3 自動播放限制

- 從遊戲清單點卡片進來：同一個頁面（SPA）已有使用者手勢，`AudioContext.resume()` 會成功，直接開始播。
- 直接開網址、重新整理：`resume()` 後狀態仍是 `suspended`，就不播，在頁首的 BGM 控制顯示「▶ 點一下播放 BGM」，並在頁面上第一次 `pointerdown`／`keydown` 時自動開始（只聽一次）。
- 使用者設成靜音時完全不建 `AudioContext`、不下載音檔。

### D4 音量與靜音

- 頁首（遊戲標題旁）放一個 BGM 控制：喇叭圖示（點一下靜音／取消）、滑桿（0–100%）、目前曲名（跟著台詞語言，用 `lib/storyBgm` 的 `bgmTrackTitle`）。
- 設定存 `localStorage` 鍵 `pref_story_bgm`：`{"enabled": true, "volume": 0.5}`，三款遊戲共用；讀不到或格式不對就用預設值。預設值見 §6 Q5。
- 分頁切到背景時：見 §6 Q6。

### D5 台詞抽屜的曲名播放鍵

抽屜不再自己開 BGM 播放器，改呼叫頁面播放器的「指定播放某首」（G3）。按下的那首會蓋掉節點的曲子，直到下一次切換節點。抽屜裡標示「播放中」的依據改成頁面播放器目前的代號。

### D6 換路線分頁（tab）

切換上方的路線分頁、但還沒點節點時，曲子不變（分頁沒有對應曲）。

### D7 魔女的夜宴補音檔

- 轉檔腳本 `backend/scripts/story/convert_bgm.py`（新）：讀解包資料夾的 `*.opus`／`*.ogg`，用 ffmpeg 轉成 Ogg Vorbis 品質 6（保留原本的取樣率，`.sli` 的取樣點才對得上），檔名改成語料庫代號的大小寫，`.sli` 一起複製改名；以語料庫 `game_bgm_tracks` 的代號清單核對，多的、少的都列出來。

```powershell
python backend/scripts/story/convert_bgm.py SabbatOfTheWitch "Y:\ゆずソフト - 素材\サノバウィッチ\unpack\bgm" --sli-dir "Y:\ゆずソフト - 素材\サノバウィッチ\unpack\data" --sli-dir "Y:\ゆずソフト - 素材\サノバウィッチ\unpack\adult" --out build\story-assets\story\yuzusoft\SabbatOfTheWitch\bgm --apply
```

- 預設乾跑（只列出對照結果），`--apply` 才呼叫 ffmpeg。轉檔先寫 `<代號>.ogg.part`、成功才改名；有曲子失敗時其他照樣轉完，最後列出失敗的曲子並以非 0 結束。

- build 2 的設定加上 `bgm_audio: true`：`backend/scripts/story/set_bgm_audio.py`（新），只改 `story_builds.config` 這一個鍵，預設乾跑、`--apply` 才寫，寫入時要求值沒被別人改過。不重新擷取。擷取器 `sabbat_of_the_witch.py` 原本就有 `--enable-bgm-audio`，下次擷取時加上即可。
- **轉檔結果（2026-12-07）**：50 首全部對上，43 首有循環點（`BGM51V`、`BGM52`～`BGM57` 沒有 `.sli`，整首循環），Ogg Vorbis 48 kHz 立體聲共 224 MB，在本機 `build\story-assets\story\yuzusoft\SabbatOfTheWitch\bgm\`。
- 正式機放檔：把本機的 `SabbatOfTheWitch/bgm/` 整個資料夾複製到正式機 `…/story-assets/story/yuzusoft/SabbatOfTheWitch/bgm/`（約 224 MB）。圖片和音檔都不進 git。
- `capabilities.bgm` 是每次請求依設定算的，改完設定、放好檔案就生效，後端不用重啟（劇情圖快取不受影響）。

## 4. 影響範圍

| 檔案 | 變更 |
|---|---|
| `backend/app/api/story.py` | 新增 `GET /games/{game}/bgm-map` |
| `backend/app/services/story/service.py` | `bgm_map()`：查詢、讀 `.sli`、以 `build_id` 快取 |
| `backend/app/services/story/repository.py` | 每個節點第一首 BGM 的查詢 |
| `backend/app/services/story/base.py`、`games/*.py` | 適配器的 `title_bgm`：每款遊戲的進場曲代號（§6 Q3） |
| `backend/app/schemas/story.py` | `StoryBgmMap`、`StoryBgmTrack`、`StoryBgmLoop` |
| `backend/scripts/story/convert_bgm.py`（新） | D7 轉檔 |
| `backend/scripts/story/set_bgm_audio.py`（新） | 上線版本的 `bgm_audio` 開關 |
| `frontend/src/lib/bgmPlayer.ts`（新） | Web Audio 播放器：切換、淡出淡入、循環點、序號 |
| `frontend/src/lib/storyBgm.ts` | `pref_story_bgm` 的預設值與清理、進場曲／節點曲／台詞曲的規則 |
| `frontend/src/hooks/useStoryBgm.ts`（新） | 頁面層級播放、手勢解鎖、卸載停止 |
| `frontend/src/components/story/StoryBgmControl.tsx`（新） | 頁首的靜音、音量、曲名；換曲時的「♪ 曲名」浮窗（`StoryBgmIndicator`） |
| `frontend/src/pages/StoryGraph.tsx` | 掛播放器，節點選取時切曲 |
| `frontend/src/components/story/StoryLineDrawer.tsx` | 曲名播放鍵改用頁面播放器（D5）；縮圖尺寸（§7） |
| `frontend/src/api/story.ts`、`types/story.ts` | `getBgmMap` API 與型別 |

## 5. 測試

**後端**（`backend/tests/test_story_api.py`、`test_story_convert_bgm.py`、`test_story_set_bgm_audio.py`）
- `bgm-map`：節點的曲子與第一句沒有 BGM 時的 null、進場曲不在語料庫時也放進 `tracks`、`bgm_audio` 關閉時 404、以 `build_id` 快取。
- `.sli` 解析：正常檔（UTF-8、UTF-16）、沒有檔（`loop: null`、照常快取）、截斷的 UTF-16 與孤立 surrogate（`loop: null`，不是 500）、來源出錯（`loop: null`、不快取，來源恢復後讀得到）、讀太久（每個最多等設定的秒數）。
- 轉檔腳本：代號大小寫對應、在其他資料夾找 `.sli`、ffmpeg 指令（不重新取樣、明確指定 `-f ogg`）；不實際轉檔。
- `bgm_audio` 開關腳本：JSON 值的讀法（true／false／null、無法辨識的值要人工檢查）、寫入條件含 JSON null、值被改過時回滾（假連線）。

**前端**（Vitest，假的 `AudioContext`）
- `bgmPlayer`：檔頭取樣率、循環段換算與夾住、換曲時舊的先淡出新的等淡出結束才開始、同一首不重播、快速連換以最後一次為準、null 靜音、關掉時不建環境不下載、擋下自動播放時等 `running`（中途換曲只播最後那首）、讀取失敗回報與 retry、開始播放時出錯、讀不出取樣率時整首循環、新曲子音量從 0 開始、解碼只留兩首、音量夾住、dispose。
- `storyBgm`：曲名的語言退回、進場曲／節點曲／台詞曲（含選項列沿用）、設定的清理。
- `useStoryBgm` 與抽屜沒有元件測試（專案的 Vitest 是 node 環境），以實機驗證。

**實機**（本機前後端）
- 三款遊戲：進場曲、點不同曲子的節點會換、點同曲節點不中斷、沒有對應的節點依 Q1、離開頁面停止、重新整理後要點一下才播、靜音與音量重新整理後還在。
- Chrome 與 Edge；iPhone Safari 播 Ogg Vorbis 要另外實測（見 §8）。

完成標準：三款遊戲都能依遊戲與節點播放、切換正確；`pytest`、`ruff`、`npm test`、`tsc`、`lint` 通過；從 `main` 開分支、開 PR 合回 `main`。

## 6. 決定（2026-12-06：使用者指示「有疑問就參考遊戲原版怎麼做」）

依據是三款遊戲解包後的設定檔（`Y:\ゆずソフト - 素材\<遊戲>\unpack\data\…\default.tjs`、`custom.ks`）與校準紀錄（`SW_calib/README.md`）。

| | 決定 | 遊戲原版的依據 |
|---|---|---|
| Q1 沒有台詞的節點（合流、條件分歧、路線出口） | **沿用上一首** | 這類節點在遊戲裡是腳本內部跳轉，不會換曲 |
| Q1' 有台詞、但那句遊戲沒有 BGM | **淡出靜音**；選項列沒有 BGM 時沿用（選項不是讀到的位置） | 魔女的夜宴的「沒有 BGM」是逐句實測（`bgmverify.py`）確認遊戲當下沒有在播；千戀＊萬花、ドラクリオット！是存檔裡讀到沒有 BGM（這兩款 `bgm_detect` 一律 NULL） |
| Q2 節點裡曲子會換 | **點節點播該節點第一句的 BGM；點選台詞（或播那句語音）時改播那句的 BGM** | 遊戲的 BGM 跟著讀到的位置走，抽屜裡「讀到哪」就是選取或播放的那句。取 `ord = 0`（在那句讀檔時正在播的曲子）。不做捲動跟隨（捲動不是閱讀位置，會一直換） |
| Q3 進場曲 | **各遊戲的標題畫面 BGM**（沒有曲名時顯示「標題畫面」）：魔女的夜宴 `BGM51`（校準實測：標題畫面的檔案 85）、千戀＊萬花 `BGM61`（`default.tjs`：`.TitleBGM = "bgm61"`）、ドラクリオット！ `BGM51`（`default.tjs`：`.TitleBGM = "bgm51"`）。網址帶 `node=` 時直接播該節點 | 進遊戲先到標題畫面 |
| Q4 沒有循環點的曲子 | **整首循環** | KAG 的 BGM 預設循環播放，`.sli` 只是指定循環段 |
| Q5 預設 | **開啟、音量 50%** | 三款 `default.tjs` 都是 `bgmvolume = 50` |
| Q6 切到背景分頁 | **繼續播** | 三款都是 `setSysArgMenuItem("stopdeactive", "no")`（非作用中時不停止） |
| 加：換曲時顯示曲名 | **畫面角落淡入「♪ 曲名」，幾秒後淡出** | 遊戲有 `bgmtitleindicator`（換曲時左上角的曲名浮窗） |
| Q7 縮圖 | **統一 230×129**（方案 D）；魔女的夜宴的 496×279 版由 `GameThumbUpscale` 專案產出後，再用 `srcset` 補上 | — |

因此 D1 的 `nodes` 改成：有台詞的節點都列出，值是第一句 `ord = 0` 的曲目代號，第一句沒有 BGM 時是 `null`（＝靜音）；沒有台詞的節點不列（＝沿用）。`entry` 寫在各遊戲適配器（`games/*.py`）。

**標題曲要補的素材**
- 千戀＊萬花 `BGM61`：本機有 `.ogg` 與 `.sli`，語料庫沒有這首，正式站也沒有這個檔（2026-12-06 請求回 503，見下）。要放到正式機的 `bgm/`；`SB_bgm_titles.json` 沒有這首，顯示「標題畫面」。`bgm-map` 的 `tracks` 要能放語料庫以外的進場曲。
- 魔女的夜宴 `BGM51`：在 D7 的轉檔範圍內。`BGM37`、`BGM40` 的 `.sli` 在 `unpack\data\`，`bgm01` 的在 `unpack\adult\`，轉檔腳本要一起找。

**順便發現的問題**：正式站請求不存在的 BGM（例 `SenrenBanka/bgm/BGM61`、`NOPE99`）回 **503**「素材讀取失敗」，而不是 404。

**原因（2026-12-07 本機重現）**：素材讀取是「本機資料夾 → MinIO」，本機資料夾沒有的檔案會改問 MinIO。本機的 MinIO（`127.0.0.1:9000`）沒開，用戶端重試約 15 秒後連線失敗，依設計當成「來源出錯」回 503（`assets.py`：來源本身出問題不偽裝成不存在）。正式站很可能是同一件事：後端的 MinIO 設定指到連不上的位址，所以任何缺檔（縮圖、語音、BGM）都要等十幾秒才回 503。程式的判斷是對的，要修的是正式站的設定：
- 正式站的素材已經全部改放主機資料夾的話，把故事素材的 MinIO 來源關掉（或讓 MinIO 連得上），缺檔就會立刻回 404。
- 要先看正式站後端的記錄確認，見交付時給的指令。
- 這次只處理 `bgm-map` 會被拖慢的部分（`.sli` 同時讀、每個最多 3 秒，見 D1），共用的素材讀取不動。

## 7. 附帶：台詞抽屜縮圖放大

現在是 `92×52`（`StoryLineDrawer.tsx` 的 `h-[52px] w-[92px]`），抽屜寬 440px。預覽頁在本機 `.claude/thumb_preview/`（不進 git），用 ドラクリオット！的實際台詞與縮圖比較四種：

| 方案 | 尺寸 | 每句佔高 | 備註 |
|---|---|---|---|
| 現在 | 92×52 | 小 | |
| A | 160×90 | 約 1.7 倍 | 文字欄還有約 250px，日文一行約 15 字 |
| B | 224×126 | 約 2.4 倍 | 文字欄約 190px，長句會折成 4～5 行 |
| C | 整列寬（約 416×234），圖在文字上方 | 約 4 倍 | 一屏只看得到 2～3 句 |
| D | 230×129（三款統一成魔女的夜宴的原尺寸） | 約 2.5 倍 | 魔女的夜宴 1:1、另外兩款縮小，一般螢幕三款都清楚；高解析螢幕（2x）上千戀＊萬花、ドラクリオット！仍清楚（原圖 496 ≥ 需要的 460），魔女的夜宴放大 2 倍稍軟。文字欄剩約 178px，日文一行約 12 字，長句折成 5～6 行。預覽 `.claude/thumb_preview/u.html` |

**三款遊戲的清晰度**（縮圖都是遊戲原生的存檔縮圖，不能重抽更大的）：

| 遊戲 | 原圖 | 方案 C 一般螢幕 | 方案 C 高解析螢幕（2x） | 方案 B 一般螢幕 |
|---|---|---|---|---|
| 魔女的夜宴 | 230×129 | 放大 1.8 倍，**明顯糊** | 只有需要的 28%，很糊 | 0.97 倍，清楚 |
| 千戀＊萬花 | 496×279 | 縮小，清楚 | 只有需要的 60%，略軟 | 清楚 |
| ドラクリオット！ | 496×279 | 縮小，清楚 | 只有需要的 60%，略軟 | 清楚 |

建議：方案 B（224×126）三款都清楚；若要方案 C，魔女的夜宴維持方案 B 的大小（依縮圖原寬設上限 `max-width: 原寬`），另外兩款才放滿。

### 7.1 魔女的夜宴補成 496×279 的難度

魔女的夜宴的 230×129 是遊戲寫進快速存檔的原生縮圖（`SW_calib/README.md`：校準繁中輪每次探測讀檔再 Q.Save，從存檔取出縮圖，去重後 18,069 張）。三條路：

| 做法 | 工作量 | 畫質 | 牽動 |
|---|---|---|---|
| ① 改遊戲設定讓它存大縮圖，重拍 | **高**：先要實驗這版引擎能不能把存檔縮圖改成 496×279（改設定或做 patch.xp3，未驗證）；可行的話，每張不同的縮圖找一句重拍約 18,069 次，4 開每次約 2.5 秒，約 3～4 小時 | 真正的遊戲畫面 | 縮圖雜湊全變：53,242 句的 `game_lines.thumb` 要重對、重新上傳；下載的存檔裡嵌的縮圖也會變大，原版遊戲讀不讀得進要測 |
| ② AI 放大 2.16 倍（例：Real-ESRGAN 動畫模型） | **低**：一次批次，GPU 約 1 小時內 | 線條、色塊乾淨，細節是推出來的 | 另放 `thumbs@2x/`，前端用 `srcset` 挑；原檔、雜湊、存檔都不動 |
| ③ 從解包的背景與立繪重新合成 | **很高**：要重建每句的畫面狀態 | 最清楚 | 等於重寫一套渲染，不建議 |

建議先試 ②：抽幾十張放大後放進預覽頁和千戀＊萬花並排比較，效果可以接受就整批做；不行再評估 ①。

**② 試做（2026-12-06）**：用 Real-ESRGAN 官方 Windows 執行檔（`realesrgan-ncnn-vulkan-20220424`，放在工作階段暫存資料夾，不進 repo）在 GTX 1060 上放大 8 張不同場景的縮圖，再縮成 496×279、JPEG 品質 85。8 張約 3 秒，整批 18,069 張估計 1～2 小時。預覽 `.claude/thumb_preview/ai.html`，三欄並排：
- 一般放大（雙三次）：整體糊，眼鏡、髮絲邊緣暈開。
- `realesr-animevideov3`：線條變乾淨，質感保留較多，比較自然。
- `realesrgan-x4plus-anime`：線條最銳利，但背景的書架、地板紋理被抹平，有一點「重畫過」的感覺。

**後續移到獨立專案**（2026-12-06 使用者決定）：`C:\Users\forip\Desktop\WorkSpace\Python\GameThumbUpscale\`，工具、試做結果與下一步（評分基準、用三款遊戲的資料微調、CG／背景直接用原圖替換）都在它的 `README.md`。FluencyTides 這邊只負責最後的 `thumbs@2x` 端點與前端 `srcset`。

## 8. 風險

- **Safari 與 Ogg Vorbis**：三款音檔都是 Ogg Vorbis。桌面 Chrome、Edge、Firefox 沒問題；iPhone／Mac Safari 是否能 `decodeAudioData` Ogg Vorbis 要實測。不行的話，另轉一份 AAC（`.m4a`）並讓端點依 `Accept` 選檔，這會是另一個工作項目，先不做。
- **正式機的 `.sli`**：端點不提供 `.sli` 本身；放檔後請求 `bgm-map`，看有 `.sli` 的曲子 `loop` 是否不是 null（魔女的夜宴應有 43 首有循環段）。缺的話補複製，缺的期間只是退回整首循環。
- **記憶體**：Web Audio 解碼後是 32-bit 浮點，3 分鐘立體聲約 70 MB，只留兩首。
- **魔女的夜宴 build 2 的設定**：直接改上線版本的 `config`；改前輸出備份，出錯可以還原。

## 9. 追加（2026-12-07 使用者要求）：語音與 BGM 分開調音量、自動播放

依據同樣是遊戲原版（ドラクリオット！`default.tjs`、`config.tjs`）：`voicevolume = 100`、`bgmvolume = 50`；オート模式的「頁尾等待」從 0.8 秒（短い）到 4 秒（遅い），普通是 2 秒，文字顯示「普通」每字 25 毫秒；有語音時等語音播完。

### 9.1 音量

- 設定分兩個鍵，三款遊戲共用：`pref_story_voice`（新）`{"enabled": true, "volume": 1}`、`pref_story_bgm`（沿用）`{"enabled": true, "volume": 0.5}`。讀不到或格式不對用預設值。
- **流程圖頁首**：原本的 BGM 控制改成一個音量圖示，點開是小面板：「人物語音」「背景音樂」各一列（開關＋滑桿＋百分比）；這款遊戲不能播 BGM 時只有語音那列。圖示旁照舊顯示目前曲名、被瀏覽器擋下時的「點一下播放 BGM」。
- **偏好設定頁**：新增「劇情流程圖」區塊，同樣兩列音量，加上自動播放的等待時間（9.2）。兩邊改的是同一個設定，即時同步。
- 語音音量即時套用到正在播的那句；關掉語音＝靜音（手動播放仍會播，只是聽不到；自動播放改用沒有語音的等待時間，見下）。

### 9.2 自動播放

- 台詞抽屜的工具列加「自動播放」鍵（再按一次停止）。從選取的台詞開始；沒有選取時從第一句開始。
- 每一句：選取並捲到畫面中間（平滑捲動），BGM 照 §6 換成那句的曲子；
  - 有語音（而且語音沒關）：播語音，**播完後再等「語音後等待」秒數**（預設 0.5 秒）。語音讀取失敗時改用下面的等待時間。
  - 沒有語音：等 **「基本等待」＋「每字等待」× 日文字數**（預設 2 秒＋0.025 秒／字，照遊戲的普通速度）。
  - 背景語音（`bgv`）列直接跳過（遊戲裡它不是一頁）。
- 讀完載入的台詞會自動讀下一頁。節點讀完後：只有一條出路的節點（含沒有台詞的合流節點）自動接著播下一個節點；遇到**選項**、條件分歧、多條出路或路線出口就停下並提示（遊戲在選項也會停下等玩家選）。
- 停止條件：再按一次自動播放、手動按語音播放鍵、關閉抽屜、換遊戲。手動點別句不停止，從點的那句接著播。
- 三個等待時間在偏好設定頁調整，存在 `pref_story_auto`：`{"voiceGap": 0.5, "baseWait": 2, "perChar": 0.025}`（秒）。

### 9.3 影響範圍與測試

| 檔案 | 變更 |
|---|---|
| `frontend/src/lib/storyAudio.ts`（新） | 語音音量與自動播放設定的預設值與清理、自動播放的等待時間、下一步與下一個節點的規則 |
| `frontend/src/hooks/useStoryAudioPrefs.ts`（新） | 三個設定的讀寫（流程圖頁與偏好設定頁共用） |
| `frontend/src/lib/voicePlayer.ts`、`hooks/useVoicePlayer.ts` | 播完通知（`onEnded`）、音量與靜音即時套用 |
| `frontend/src/components/story/StoryAudioSettings.tsx`（新） | 音量列與自動播放等待時間的表單（兩頁共用） |
| `frontend/src/components/story/StoryBgmControl.tsx` | 頁首改成音量圖示＋面板 |
| `frontend/src/components/story/StoryLineDrawer.tsx` | 自動播放 |
| `frontend/src/pages/Preferences.tsx` | 「劇情流程圖」區塊 |

測試：`storyAudio`（設定清理、等待時間、下一步：下一句／讀下一頁／選項／節點結束、下一個節點：單一出路、合流、條件與多出路停下）、`voicePlayer`（播完才通知、手動停止不通知）。抽屜的自動播放以實機驗證（三款遊戲：有語音、沒語音、跨頁、跨節點、遇到選項停下）。
