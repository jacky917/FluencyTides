# FEAT — 亮色／暗色主題切換，並把互動狀態統一成淡藍色系

| 欄位 | 內容 |
|---|---|
| **創建日期** | 2026-11-28 |
| **性質** | 前端：主題機制與切換按鈕、顏色 token 化、互動狀態（焦點、按下、選取、提示）統一 |
| **狀態** | 🚧 實作中（2026-11-28，§8 全部照建議，使用者確認） |
| **範圍** | 前端：`index.html` 首屏腳本、`index.css` 的主題變數與 `dark` 變體、新的主題 hook 與切換按鈕（頂端列、偏好設定頁）、淡藍色與狀態色的 token、全站輸入框／按鈕／選取／提示的樣式、拿掉直接寫死的色階與 `dark:`、知識圖譜跟著網站主題 |
| **不動** | Anki 卡面（筆記類型都是 `_Dark`，iframe 固定 `#121212` 底，兩種主題都一樣）；劇情流程圖自己的遊戲風主題（`storyFlowchart.css`）；後端 |
| **PR / 進度** | 分支 `feat/theme-toggle`（從 `origin/main`，含 PR #66）；第一個 PR 做 P1–P2 |
| **參考** | `C:\Users\forip\Desktop\WorkSpace\Java\subscription\front_end\frontend-angular`：`src/app/core/theme.service.ts`、`src/app/shared/pref-switchers.ts`、`src/index.html` 首屏腳本、`src/styles/themes/{light,dark}.css`、`src/styles/base.css` 的 `html.theme-transition` |
| **關聯** | PR #66（牌組樹的淡藍資料夾按鈕與輸入列動畫，已合併）；牌組樹輸入框的焦點樣式 C（`INPUT_FOCUS`，#66 合併時還沒推上去，改放在本分支的第一個 commit） |

---

## 1. 問題與動機

- **網站只有亮色**：`index.css` 有 shadcn 的 `.dark` 變數，但沒有任何地方加上 `.dark`，所以從來沒生效。
- **`dark:` 跟錯對象**：Tailwind v4 的 `dark:` 預設看系統的 `prefers-color-scheme`，網站卻固定亮色。系統是深色時，13 處 `dark:`（6 個檔案）會在白底上套深色樣式；牌組樹的淡藍按鈕一開始就踩到這個問題。
- **互動狀態不一致**：
  - 輸入框焦點是 2px 近黑框加 2px 間隔、往外凸 4px，在緊湊的清單或 `overflow-hidden` 容器裡會被裁到（卡片頁「進階：Anki 語法」的搜尋框、欄位搜尋的條件列）。有幾個輸入框完全沒有焦點樣式。
  - 「按下／開著」有的變成實心深色（卡片清單的「＋」、知識圖譜的「建立連線」），有的看不出來（牌組樹標題列的「新增」、圖譜的設定齒輪）。
  - 淺色選取用 `border-primary bg-primary/5`，幾乎看不出來。
- **顏色寫死**：約 98 處直接寫色階（`bg-amber-50`、`text-blue-600`…），19 個檔案；加上 67 個十六進位色碼（多半在圖譜主題）。這些在暗色主題下都要另外處理。

## 2. 目標與非目標

**目標**

- G1 頂端列有亮色／暗色切換，選擇記在瀏覽器；沒選過就跟系統。
- G2 切換時整頁淡入淡出，不閃白；重新整理時第一個畫面就是對的主題。
- G3 兩種主題下，所有頁面都看得清楚、沒有錯色。
- G4 互動狀態統一成淡藍色系：焦點、按下／開著、淺色選取、說明提示。暗色主題有對應的值。
- G5 拿掉直接寫死的色階與 `dark:`，改用依主題變化的 token。

**非目標**

- Anki 卡面跟著主題變（卡片本來就是暗色設計）。
- 第三種以上的主題。
- 跨裝置同步主題（只記在這個瀏覽器）。

## 3. 設計決策

### D1 主題掛在 `html[data-theme]`，`dark:` 改看它

- 和參考專案一樣，`<html data-theme="light|dark">`，主題就是一組 CSS 變數的覆寫。
- `index.css` 的 `.dark { … }` 改成 `html[data-theme='dark'] { … }`，並加上 `color-scheme: dark`（原生捲軸、日期選擇器跟著變）。
- 加一行 `@custom-variant dark (&:where([data-theme=dark], [data-theme=dark] *));`，`dark:` 從此看網站主題、不看系統。這一行同時修好 §1 的錯色問題。
- 但本計畫的方向是**不再寫 `dark:`**（D5）：顏色差異放在主題變數裡，元件只用 token。`dark:` 變體留著，給少數真的需要的地方。

### D2 初始化順序：記住的選擇 → 系統 → 亮色

- 讀 `localStorage` 的 `ft_theme`；沒有或讀不到時看 `prefers-color-scheme`；再不行用亮色。
- **沒選過就不寫回**：使用者沒點過時，跟著系統變（參考專案相同）。
- **跟著系統即時變**（參考專案沒做，建議加）：沒選過時監聽 `prefers-color-scheme` 的變化，系統切換時網站跟著切。
- **首屏腳本**：`index.html` 在 React 載入前先套 `data-theme`（照參考專案的寫法，不檢查白名單），避免先閃一下亮色。
- **`<meta name="theme-color">`**：跟著主題換色，手機狀態列、網址列、加到主畫面的 App 都對得上。

### D3 切換動畫

照參考專案的三段：

1. 支援 View Transitions 的瀏覽器：`document.startViewTransition` 整頁交叉淡入。
2. 不支援：`html` 暫時加 `theme-transition` class，背景、文字、框線、陰影 300ms 過渡（class 掛 350ms）。
3. 系統設定減少動態效果：直接切換。

### D4 切換按鈕

- **頂端列右側**（`App.tsx` 的 `h-12` header，每一頁都有）：兩顆分段按鈕「亮色／暗色」，`role="radiogroup"`，選中那顆用淡藍底。寬度夠時顯示文字，窄（手機）時只剩太陽／月亮圖示，完整名稱放在 `aria-label`、`title`。
- **偏好設定頁**另加一區「外觀」，同一個元件，三個選項「跟著系統／亮色／暗色」（頂端列只有兩個，選過一次就不再跟系統；要回到跟著系統得來這裡）。→ Q2
- 狀態放在一個 hook（`useTheme`，`useSyncExternalStore` 訂閱），兩處共用，不需要 context。

### D5 顏色 token：用途命名，兩個主題各給一組值

照參考專案的原則：token 按用途命名、不按顏色；元件不寫色階、不寫 `dark:`。

新增的 token（`html` 與 `html[data-theme='dark']` 各一組，接到 `@theme inline` 讓 Tailwind 產生 `bg-tint`、`text-tint-foreground` 之類的 class）：

| token | 用途 | 亮色（約） | 暗色（約） |
|---|---|---|---|
| `--tint` | 淡藍底：滑過、按下／開著、淺色選取、說明提示 | blue-50 | blue-500 15% |
| `--tint-foreground` | 淡藍底上的圖示與文字 | blue-600／700 | blue-300 |
| `--tint-border` | 淡藍選取、提示的框 | blue-200／300 | blue-400 40% |
| `--focus` | 輸入框聚焦的邊框 | blue-500 | blue-400 |
| `--focus-ring` | 聚焦光暈（2px，不加間隔） | blue-200 | blue-500 35% |
| `--warning`／`-foreground`／`-border` | 警告（現在的 amber） | amber-50／700／300 | 對應暗色 |
| `--success`／… | 成功（現在的 emerald／green） | | |
| `--danger-soft`／… | 錯誤的淡底與淡光暈（輸入框錯誤時） | red-50／200 | |

- 現有的 `--ring`（近黑）改成和 `--focus` 一致，shadcn 元件的焦點框一起變藍。
- 淡藍色的共用 class 字串（`INPUT_FOCUS`、`INPUT_FOCUS_ERROR`、按下樣式、選取樣式）從 `DeckTreePanel.tsx` 搬到共用的 `lib/interactionStyles.ts`，各處引用。

### D6 「目前位置」維持實色

- 選取的牌組（`DeckButton`）、側欄導覽的目前頁面，維持 `bg-primary` 實色（暗色主題下是淺色實底）。
- 淡藍只用在「滑過、按下、編輯中、淺色選取、說明」，兩層才分得開。
- 三個分段切換（卡面正面／背面、劇情台詞語言、偏好設定的速度）改成淡藍，和主題切換按鈕一致。→ Q4

### D7 知識圖譜跟著網站主題

- `useGraphTheme` 現在看系統的 `prefers-color-scheme` 決定沒選過時的圖主題，改看網站主題（`useTheme`）。
- 圖主題是使用者自己選的時候不變。

## 4. 改動清單（依淡藍色盤點，2026-11-28）

**主題機制**

- `index.html`：首屏腳本、`theme-color`。
- `index.css`：`.dark` → `html[data-theme='dark']`、`@custom-variant dark`、新 token、`html.theme-transition`。
- `hooks/useTheme.ts`（新）、`components/shared/ThemeSwitch.tsx`（新）、`App.tsx` 頂端列、`pages/Preferences.tsx`「外觀」。

**輸入框焦點**（共用常數，改一處涵蓋多處）

- `components/ui/input.tsx` 的基底樣式；錯誤時（`aria-invalid` 或 `border-destructive`）保持紅色。
- `components/create/formParts.tsx` 的 `TEXTAREA_CLASS`（人脈卡、三語草稿、建卡表單共用）；`JsonFieldEditor.tsx`、`CardDetailModal.tsx` 各自的 textarea 改用它。
- select：`DeckScopeBar.tsx` 的 `SCOPE_SELECT_CLASS`、`ParentCardSelect.tsx`、`ToolSettings.tsx`、`KnowledgeGraph.tsx`。
- 沒有焦點樣式的：`ProposalEditor.tsx` 的 select、`JsonFieldEditor.tsx` 的 select、`TrilingualDraftPreview.tsx` 的標題輸入框、`StoryGraph.tsx`、`StoryLineDrawer.tsx` 的 select。

**按下／開著**

- 牌組樹標題列的「新增」與同步按鈕；卡片清單的「＋」（實心深色 → 淡藍）；知識圖譜的「建立連線」（加 `aria-pressed`）與設定齒輪；建卡快選列；劇情 BGM 與語音按鈕。

**淺色選取**

- 選取的卡片列、建卡的卡片類型、勾選的參考卡（外語糾錯、三語）、選取的提案、拖曳放置區、圖譜的主題與字級選單。

**小圖示按鈕滑過**

- 「＋ 欄位」、建卡選項的「＋」、標籤的 ×、條件與列的刪除、上移／下移、編輯／復原、劇情的上一個／下一個與存檔。關閉（X）按鈕維持灰色。

**提示**

- 建卡面板的「用一段話建立」提示、建立中狀態、其他草稿提示；偏好設定的減少動態效果說明（現在是黃色）。

**寫死的顏色**

- 約 98 處色階換成 token；13 處 `dark:` 拿掉。
- 警告、成功、錯誤的意思不變，只是換成 token（暗色下才看得清楚）。
- 十六進位色碼（67 個）多半是圖譜主題本身的顏色，逐一確認，不在主題範圍的不動。

## 5. 實作順序（草案）

| 階段 | 內容 | 完成後 |
|---|---|---|
| P1 | 主題機制（D1–D3）、`useTheme`、頂端列與偏好設定的切換（D4）、token 定義（D5） | 可以切換；還沒改的地方暗色下可能不對 |
| P2 | 輸入框焦點（共用常數）、按下／開著 | 全站焦點一致，被裁的問題修好 |
| P3 | 淺色選取、分段切換、小圖示按鈕、提示 | 淡藍色系統一 |
| P4 | 寫死的色階與 `dark:` 換成 token；知識圖譜跟著主題（D7） | 暗色主題完整 |
| P5 | 每一頁兩種主題各截圖檢查（電腦、手機）；修細節 | 可以上線 |

每個階段一個 commit；整份一個 PR，或 P1–P2、P3–P5 兩個 PR。→ Q5

## 6. 風險與未知

- **暗色要每頁看過**：寫死顏色的地方多，漏掉的會在暗色下變成白底或看不清的字。P5 逐頁截圖，兩種主題、兩種寬度。
- **View Transitions 與路由切換撞在一起**：參考專案的做法是接住 `ready` 的 rejection，主題已經套用，只是少了動畫。
- **圖譜的十六進位色碼**：圖主題本身就有亮暗版本（「平台預設」「經典白」），要確認哪些是主題的一部分、哪些是寫死的 UI 色。
- **Anki 卡面**：固定暗色，在亮色主題裡也是暗色框，這是現況，不改。

## 7. 驗收

- [ ] 頂端列切換亮色／暗色，整頁淡入淡出；重新整理後第一個畫面就是選的主題。
- [ ] 沒選過時跟著系統，系統切換時網站跟著變；選過之後不再跟。
- [ ] 手機狀態列顏色跟著主題。
- [ ] 系統是深色、網站選亮色時，沒有任何地方出現深色樣式（`dark:` 不再看系統）。
- [ ] 所有輸入框、textarea、select 的焦點都是藍框加淡藍光暈，不會被裁到；錯誤時是紅色。
- [ ] 按下／開著、淺色選取、說明提示都是淡藍色系；目前位置（選取的牌組、側欄）維持實色。
- [ ] 每一頁在兩種主題、電腦與手機寬度下都看得清楚。
- [ ] 前端 tsc、eslint、vitest、build 通過。

## 8. 已決定（2026-11-28，全部照建議）

| # | 事項 | 決定 |
|---|---|---|
| Q1 | 牌組樹輸入框的焦點樣式 C 要先放進 PR #66，還是併進這份計畫 | 照建議先 commit 進 #66；但 #66 在推上去前已經合併，所以改放在本分支的第一個 commit，P2 再搬到共用常數 |
| Q2 | 偏好設定要不要有「跟著系統」第三個選項 | 要：頂端列只有亮／暗，選過就不再跟系統，要回去得有地方 |
| Q3 | 切換按鈕放哪 | 頂端列右側（每頁都看得到）＋偏好設定頁；不放側欄（手機要先打開選單） |
| Q4 | 三個分段切換（正面／背面、台詞語言、速度）要改淡藍還是維持實心深色 | 改淡藍，和主題切換一致；實色只留給「目前位置」 |
| Q5 | 一個 PR 還是兩個 | 兩個：P1–P2（主題機制＋焦點，風險集中）、P3–P5（大量樣式替換） |
| Q6 | 暗色的配色方向：shadcn 預設的深藍灰（`222 84% 4.9%`），還是參考專案的 `#0b0e14` 系 | shadcn 預設：`.dark` 變數已經在，改動最少；之後想調再調 |
