# FEAT — 人脈卡清單的「改時間」與拖動排序

| 欄位 | 內容 |
|---|---|
| **創建日期** | 2026-11-30 |
| **性質** | 後端：新動作 `move_item`、可排序清單與時間欄位的名單；TG：長按選單加「改時間」「上移」「下移」；網頁：排序模式（C 方案）與「改時間」 |
| **狀態** | 🚧 P1–P3 與總結審查的修正完成（2026-11-30，分支 `claude/person-list-reorder-cdc195`，只 commit、未開 PR）。實作紀錄見 §7 |
| **範圍** | 後端 `person_profile_handler.py`、`schemas/person_profile.py`、`capabilities.py`、`note_service.py`、`schemas/notes.py`；TG `bot/handlers/person_profile.py`；前端 `JsonFieldEditor.tsx`、`CardDetailModal.tsx`、`PersonItemMenu.tsx`、`lib/noteActions.ts`、新的排序模式元件 |
| **不做** | 卡面模板不改（Anki 的 iframe 卡面不能拖）；不碰 `feat/fill-diff-style` 改的 `ProposalEditor`、`PersonFillDialog`、`DiffCard` |
| **關聯** | 卡面深連結計畫書 `docs/wip/card_face_deep_links_web_FEAT_2026-11-29.md`（`pitm`、`personItemMenu`）；工作經歷計畫書 §15、§16（事件時間、`edit_item`）；json_field_editor 計畫（整欄編輯） |

---

## 1. 問題

- **改時間太繞**：清單的一筆記錯時間，只能用「修改」。TG 會從頭問一遍（工作經歷要問公司、職稱、起、訖、說明 5 步），只想改年月也得全部按過。
- **排序只能在網頁的編輯器整欄改**：
  - `JsonFieldEditor` 的上移、下移照原始清單的位置移動，按「儲存」才整欄寫回。
  - 卡面卻是分段顯示的：有效的在上、劃掉的在下，每段照清單順序。編輯器裡把一筆移過劃掉的那筆，卡面上看不出變化。
  - TG 不能調順序，後端也沒有「移動一筆」的動作。

## 2. 目標

1. 長按選單有「改時間」：只問時間那幾步，網頁則直接跳到那一筆的時間欄位。
2. 新動作 `move_item`：在同一段裡把一筆移到指定位置，TG 與網頁都用它。
3. 「哪些清單能調順序、怎麼分段」只寫一份，放在後端；前端從 handler 資訊與筆記詳情讀，不自己再寫一份。
4. 網頁有排序模式（C 方案：把手、虛線框標出放下的位置、按「完成」離開），手機觸控與滑鼠都能用。

## 3. 現況

### 3.1 卡面的排序規則（`Person_Profile_Dark_front.html`）

| 清單 | 卡面怎麼排 | 這次能不能調 |
|---|---|---|
| 會變的欄位（興趣、飲食、個性、現居等，`historyRow`） | 有效在上、劃掉在下，各段照清單順序 | ✅ |
| 工作經歷 `Company`（`careerRow`） | 現職在上、以前在下，各段照清單順序 | ✅ |
| 經歷 `Experiences`、學歷 `Education`、讚美素材 `Praise`（`byTime: true`） | 有效的依事件時間新到舊 | ❌ |
| 互動紀錄 `Interactions_JSON` | 依日期新到舊 | ❌ |
| 禮物 `Gifts_JSON` | 想要的在上，其他依日期 | ❌ |
| 目標 `Goals_JSON` | 進行中依目標時間 | ❌ |
| 待追蹤 `Followups_JSON` | 進行中的依種類分三組（下次要問、我答應的、對方答應的）放在「必看」，已完成的放在互動紀錄區；每組照清單順序 | ✅（分四段） |
| 家人、重要日期、聯絡方式 | 照清單順序 | ✅（一段） |

- 格式不對的項目（不是物件；會變的欄位沒有內容）：卡面另外列在最後，不屬於任何一段。
- 隱藏的項目（`hidden: true`）留在原位，變成遮擋塊，排序不受影響。

### 3.2 其他現況

- 長按一筆的深連結是 `pitm`：
  - 網頁攔下後打開編輯視窗，定位到那一筆並打開選單（`personItemMenu`）。
  - Anki 手機版打開 TG 的 `_send_item_menu`。
- `edit_item` 能改 `ITEM_EDIT_KEYS` 的每個鍵，包含事件時間（`HISTORY_PERIOD_KEYS`）。TG 的修改流程是 `_start_item_edit`，照 `edit_steps(field)` 一步一步問。
- `JsonFieldEditor` 是通用元件，口說卡等其他 handler 也用；上移、下移是整欄編輯的一部分。

## 4. 決策

### D1 `move_item` 的參數：目標位置是「段內的位置」

```json
{ "field": "Interests", "index": 4, "fingerprint": "ab12…", "segment": "有效", "to": 0 }
```

- `field`、`index`、`fingerprint`：和其他動作相同，用 `resolve_index` 找到那一筆。`fingerprint` 必填（重送不多移要靠它找到同一筆）。
- `segment`：呼叫端看到那一筆時它所在的段，必填（總結審查後加上）。
  - 指紋不含劃掉日與待追蹤的狀態，那一筆在別處被劃掉或標成完成後指紋照樣對得上。不比對的話，`to` 會被套用在它新的那一段裡，回應卻是成功。
  - 不符時回 `JsonItemChangedError`（409）；段名不是那個清單的段時是 `ActionContractError`。
- `to`：移動後那一筆**在它那一段裡**的位置（0 起算）。
  - 能一次移動多格：網頁拖放直接送放下的位置。
  - TG 的上移、下移送「目前位置 ± 1」，位置在顯示選單時算好。
- 為什麼用段內的絕對位置，不用「移幾格」：
  - **重送不會多移**：回應沒送到又按一次時，那一筆已經在 `to`，就不再寫入。用「移幾格」會再移一次。
  - **跨段在參數上就表達不出來**：位置只在同一段裡算，不必另外檢查「有沒有移到別段」。
- 拒絕的情況：
  - 那一筆不屬於任何一段（格式不對）：`InvalidNoteFieldsError`。
  - `to` 超出那一段的範圍：`JsonItemChangedError`（多半是清單在別處改過，請同步後再試）。
  - 清單不開放排序：`ActionContractError`（呼叫端的錯）。
- 怎麼移：段內的其他項目、別段的項目相對順序都不變。
  - 往上移：放到段內第 `to` 筆的前面。
  - 往下移：放到段內第 `to` 筆的後面。
  - 別段的項目在原始清單裡的位置不動（例如劃掉的穿插在有效的中間，也照樣留在原處）。

### D2 可排序清單與分段只放在後端一份

- `schemas/person_profile.py` 新增：
  - `TIME_ORDERED_LISTS`：卡面依時間排的清單（經歷、學歷、讚美素材、互動紀錄、禮物、目標）。
  - `LIST_SEGMENTS`：每個可排序清單的段名，依卡面的順序。
    - 會變的欄位：`有效`、`已劃掉`；工作經歷：`現職`、`以前`。
    - 待追蹤：`下次要問`、`我答應的`、`對方答應的`、`已完成`。
    - 家人、重要日期、聯絡方式：一段 `全部`。
  - `item_segment(field, item)`：那一筆屬於哪一段，不屬於任何一段時是 `None`。
    - 會變的欄位用 `is_active`，和卡面的 `isActiveEntry` 相同；沒有內容的（`entry_text` 是空的）為 `None`。
    - 待追蹤：已完成的是 `已完成`；進行中的依種類（沒有種類的當成 `ask`），種類不認得時為 `None`（卡面也不顯示）。
  - `ITEM_TIME_KEYS`：每個清單的時間欄位。會變的欄位就是 `HISTORY_PERIOD_KEYS`；其他清單是互動 `date`、待追蹤 `due`、禮物 `date`、重要日期 `date`、目標 `target`。都必須是 `ITEM_EDIT_KEYS` 的子集，順序也相同。
- 段名直接當成段的鍵，網頁也直接顯示。
- 測試 `test_person_profile_template.py` 比對卡面模板：
  - `historyRow(…, { byTime: true })` 的欄位，加上用 `.sort(` 排的 JSON 清單，正好是 `TIME_ORDERED_LISTS`。
  - 其他清單在模板裡都沒有排序。

### D3 前端怎麼拿到

- handler 資訊（`GET /handlers` 的 `json_field_specs`），每個清單多三個鍵：
  - `reorder`：
    - `"manual"`：預設值。編輯器的上移、下移，按儲存整欄寫回。口說卡等其他 handler 照舊。
    - `"segmented"`：用排序模式，每次放開就呼叫 `move_item`。
    - `"fixed"`：卡面自己排（依時間），編輯器不顯示上移、下移。
  - `segments`：段名，依卡面順序；不是 `segmented` 時為空。
  - `time_keys`：時間欄位；沒有時為空，網頁就不顯示「改時間」。
- 筆記詳情的每個 JSON 欄位（`json_fields[field]`）多 `segments`：每一筆屬於哪一段，和 `items` 一一對應，不屬於任何一段的為 `null`。不是 `segmented` 的清單為 `null`。
  - 規則因此只有後端一份，網頁不必再寫一份 `is_active`。
- 後端的做法：
  - `JsonFieldSpec` 多 `reorder`、`segments`、`time_keys` 三個屬性。
  - `BaseHandler` 多 `item_segments(field, items)`，預設回 `None`；人脈卡實作。
  - `json_field_state` 多收一個參數，算出 `segments`。

### D4 寫入時機：每次放開就寫

- 每次放開就呼叫 `move_item`：
  - 畫面先換成新順序。
  - 成功時換成回應的筆記。
  - 失敗時恢復原本的順序，並顯示後端的原因（沿用 `useNoteAction`）。
- 送出期間把手停用，一次只移一筆。
- 編輯器有未儲存的修改時不能進排序模式，提示先儲存或放棄（排序會換掉這一欄的內容）。

### D5 編輯器的上移、下移：人脈卡改用排序模式取代

- 選的是「改用排序模式取代」，不是「上移、下移改成分段規則」：
  - 編輯器的上移、下移是整欄編輯，要按儲存才寫回。排序模式是每次放開就寫。兩種並存，容易搞不清楚哪個存了、哪個還沒存。
  - 分段規則只在排序模式寫一次，不必在編輯器再實作一次。
- 依 `reorder` 決定：
  - `segmented`：不顯示上移、下移，標題列有「調整順序」按鈕。
  - `fixed`：不顯示上移、下移（卡面依時間排，調了也看不出來）。
  - `manual`：照舊（其他 handler）。

### D6 進入排序模式的方式

- 編輯視窗裡長按一筆的標題列（約 0.5 秒）。
- 那一筆的選單（`personItemMenu`）選「調整順序」。卡面長按（`pitm`）會打開這份選單，所以從卡面也是兩步：長按、選「調整順序」。
  - 卡面長按本來的作用是「帶到那一筆」。直接進排序模式會讓隱藏、劃掉等常用操作多一步，所以不改。
- 清單標題列的「調整順序」按鈕：進入第一個有兩筆以上的段。
- 進入時，長按或選單的那一筆所在的段可以拖。其他段變淡，每段有「排這一段」可以切換。

### D7 排序模式的樣子（C 方案）

- 排序模式取代那一欄的表單，只顯示每一筆的摘要，讓整段一眼看得完。
- 正在排的那一段：每一筆左邊有把手 ⠿。
- 拖動：
  - 拖的那一筆跟著手指或滑鼠走，稍微浮起（陰影）。
  - 放下的位置顯示淡藍虛線空框（`--tint` 底、`--tint-border` 虛線框），一開始在原位，跟著移到放下的位置；其他列用位移讓出位置。
- 其他段變淡，標示「不能拖進來」。不屬於任何一段的（格式不對）列在最後，也變淡。
- 標題列有「完成」，按了離開排序模式，回到表單。
- 觸控與滑鼠都用 Pointer Events：
  - 把手設 `touch-action: none`，拖的時候頁面不會捲動。
  - 用 `setPointerCapture`，手指移出那一列也追得到。
- 鍵盤：把手是按鈕，聚焦時上、下方向鍵一次移一格（同樣呼叫 `move_item`）。

### D8 「改時間」

- 只在有時間欄位的清單出現（`time_keys` 不是空的）。
- 網頁：
  - `personItemMenu` 加「改時間」。
  - 選了之後跳到那一筆的表單，聚焦第一個時間欄位。
  - 按儲存整欄寫回，和「修改」相同。
- TG：
  - 長按選單加「改時間」。
  - 沿用 `_start_item_edit`，只問 `ITEM_TIME_KEYS` 那幾步。其他鍵帶原值送出，所以仍然呼叫 `edit_item`，`values` 還是完整的 `ITEM_EDIT_KEYS`。

## 5. 實作階段

### P1 基礎設施（後端）

1. `schemas/person_profile.py`：`TIME_ORDERED_LISTS`、`LIST_SEGMENTS`、`item_segment`、`ITEM_TIME_KEYS`，附一致性的 `assert`。
2. `person_profile_handler.py`：
   - `_MoveItem` 參數模型（`field`、`index`、`fingerprint`、`to`）。
   - `move_item` 函式與動作分支，登記進 `ACTIONS`、`ACTION_PARAMS`。
   - `item_segments` 覆寫。
   - `JSON_FIELD_SPECS` 帶 `reorder`、`segments`、`time_keys`。
3. `capabilities.py`、`base.py`、`note_service.py`、`schemas/notes.py`：`JsonFieldSpec` 與輸出模型的新鍵，`json_field_state` 的 `segments`。
4. `shared/web_action_requests.json` 補 `reorder.move`；前端 `actionContract.test.ts` 用 `moveItemParams` 產生同一份。
5. 測試：
   - `move_item` 的上移、下移、一次多格、穿插別段、重送不多移、超出範圍、不開放的清單、格式不對的一筆。
   - 卡面模板的排序規則和 `TIME_ORDERED_LISTS` 一致。
   - handler 資訊與筆記詳情帶出新鍵。

### P2 TG（手機 Anki）——開始前先問使用者這一輪要不要做

1. `_send_item_menu`：
   - 有時間欄位時加「改時間」。
   - 可排序清單加「上移」「下移」：在段頭不顯示上移，在段尾不顯示下移。
2. 「改時間」：`_start_item_edit` 多一個「只問時間」的模式，步驟取 `edit_steps(field)` 裡 `ITEM_TIME_KEYS` 的那幾步，其他鍵帶原值。
3. 上移、下移：callback 帶段內的目標位置，呼叫 `move_item`。成功後重送那一筆的選單，可以連續按。
4. callback data 長度要在 64 bytes 內（沿用現有的 `ref` 格式，再加一個位置）。
5. 測試：選單的按鈕、只問時間的步驟、上移與下移的參數。

### P3 網頁（UI 用 C 方案）

1. `types/api.ts`：`JsonFieldSpec` 加 `reorder`、`segments`、`time_keys`；`JsonFieldState` 加 `segments`。
2. `lib/listReorder.ts`（純函式，附 vitest）：
   - 分段：依 `segments` 把清單分成各段。
   - 放下位置：依指標的 y 與各列的中線算出段內位置。
   - 樂觀更新後的順序。
   - `move_item` 的參數。
3. 新元件 `components/ListReorder.tsx`：排序模式（D7）。
4. `JsonFieldEditor.tsx`：
   - 依 `reorder` 決定要不要顯示上移、下移，以及標題列的「調整順序」。
   - 長按一筆的標題列進入排序模式。
   - `onEdit` 可以指定要聚焦的欄位（改時間用）。
5. `noteActions.ts`：`personItemMenu` 加「改時間」「調整順序」。`PersonItemMenu.tsx` 處理這兩種新的項目。
6. `JsonFieldEditor.tsx` 記住目前在排序的是哪一段（`Sorting`）；`CardDetailModal.tsx` 把「調整順序」接到每一筆的選單。
7. 測試：`listReorder` 的純函式、`personItemMenu` 的新項目、`actionContract` 的 `reorder.move`。
8. 瀏覽器實測（假後端）：手機寬度與桌面、亮暗兩種主題，拖動、失敗恢復、完成離開，並附截圖。

## 6. 完成的樣子

- 每個階段完成就 commit；三個階段都做完，再跑 `/multi-review` 總結審查，修完 Critical、Important。
- 後端 `pytest`；前端 `tsc`、`vitest`、`npm run build` 都通過。
- push、開 PR 之前先問使用者。

## 7. 實作紀錄

### P1 後端

- `schemas/person_profile.py`：`TIME_ORDERED_LISTS`、`LIST_SEGMENTS`、`item_segment`、`ITEM_TIME_KEYS`，附一致性的 `assert`。
- `move_item`：`person_profile_handler.move_item`（純函式）與動作分支。那一筆已經在 `to` 時不寫入。
- `JsonFieldSpec` 多 `reorder`、`segments`、`time_keys`，建立時檢查形狀；註冊表檢查 `segmented` 的清單要開放 `move_item`。
- `BaseHandler.item_segments`；`json_field_state(raw, handler, field)` 帶出 `segments`。
- 共用的網頁動作案例：`reorder.move`。
- 測試：`tests/test_person_list_reorder.py`；卡面模板的排序規則比對在 `test_person_profile_template.py::TestConstants::test_time_ordered_lists_match`。

### P2 TG

- 「改時間」沿用 `pp:te`：聊天紀錄裡舊的「修改時間」按鈕原本就是它，原本會進整筆修改，現在只問時間。
  - 狀態存 `edit["only"]`，`_steps` 依它篩選；「重新修改」照樣只問時間。
  - 時間以外的鍵格式不對時，改成整筆修改（不然儲存永遠不會成功）。
- 上移、下移：`pp:mv:{note}:{code}:{index}:{fp}:{to}`，移完重送那一筆的選單（第一行是「已移到這一段的第 N 筆」）。
- 長按選單的「改時間」和「修改」放同一列；上移、下移自己一列，在「刪除」那一列上面。

### P3 網頁

- 新檔：
  - `lib/listReorder.ts`：分段、放下位置、讓位、樂觀順序、`move_item` 參數（附 vitest）。
  - `components/ListReorder.tsx`：排序模式。
  - `hooks/useLongPress.ts`：長按（Pointer Events，0.5 秒，移動超過 8px 取消）。
- `JsonFieldEditor`：依 `reorder` 決定上移、下移與「調整順序」按鈕；長按一筆的標題進入排序模式；`onEdit` 可以指定要聚焦的鍵。
- `personItemMenu`：「改時間」（`kind: 'edit'` 帶 `focus`）、「調整順序」（`kind: 'reorder'`）。
- 瀏覽器實測時找到並修正的問題：
  - 拖動時把拖的那一列換成虛線框，那一列被卸載，把手失去 pointer capture、收不到放開，卡在拖動中。改成每一列一直掛在原處，用位移讓位，虛線框另外畫。
  - 移動、放開、取消改掛在 `window` 上，拿不到 capture 時也不會卡住。
  - 列的 React 鍵原本是序號：新順序一到，同一個 DOM 元素換成另一筆，鍵盤移動後焦點跑到別筆。改用「指紋＋第幾個同指紋的」。
  - 進入排序模式時那一欄縮成摘要，畫面停在別處：進入時捲到排序模式的開頭。
  - 長按或選單進來的那一筆用指紋標出（移動後序號會變）。
- 瀏覽器實測（假後端：真的 app，只換掉 AnkiConnect；「不喜歡的事」的 `move_item` 一律回 409）：
  - 卡面的 `pitm` → 選單有「改時間」「調整順序」；「改時間」聚焦那一筆的 `since`。
  - 滑鼠拖動：寫入正確、提示「已移到「有效」的第 1 筆」。
  - 失敗：恢復原順序，顯示後端的原因。
  - 工作經歷的標題列「調整順序」：現職只有一筆，從「以前」開始。
  - 鍵盤上、下方向鍵：寫入正確，焦點跟著那一筆。
  - 編輯器長按一筆的標題：進入排序模式並標出那一筆；清單有未儲存的修改時不進入，提示先儲存。
  - 手機寬度（375×812）亮、暗兩種主題、桌面暗色的拖動中截圖。拖動中的畫面是用 JS 送 Pointer Events 拍的（工具的拖動不能停在中途）。
- 沒有驗證：真的手機上的觸控拖動（模擬器的點擊是滑鼠事件）、真的 Anki 與 TG。

### 總結審查（`/multi-review all`）後的修正

六個面向（code、tests、errors、types、comments，最後 simplify）。code-reviewer 沒有信心分數 80 以上的問題；其他面向指出的重要問題都已修正：

- **換了段的那一筆**：`move_item` 加必填的 `segment`，`fingerprint` 改必填。那一筆在別處被劃掉、標成完成後再移，回 409，不會在新的那一段裡排。
  - TG 的按鈕多一欄段的序號：`pp:mv:{note}:{code}:{index}:{fp}:{segment}:{to}`。
  - 網頁按下時就記住那一筆的序號與指紋（拖動中清單重新讀取時，放開才查會送出換到那個位置的另一筆）。
- **TG 移動成功卻報失敗**：
  - 移完用「那一段的第 `to` 筆」找新位置，同內容的兩筆也找得到。
  - 重新顯示選單失敗時，照樣說已經移好，附「打開清單」。
  - 先拿掉舊選單的按鈕：它們帶的是絕對位置，晚點再按會把那一筆移回去。
- **知識圖譜頁打開的編輯視窗不會更新**：那裡的筆記快取是 `['note', 'handler', …]`，具名動作之後也一起重新讀（既有的問題，排序模式的樂觀更新讓它最明顯：移好後畫面跳回舊順序）。
- **訊息與檢查**：
  - 那一段變短、移不到時的訊息改成「請照最新的清單再移一次」；TG 上移、下移被拒時附上這個原因，不再說成「這一筆已經改過」。
  - 「改時間」因時間以外的值格式不對而改成整筆修改時，標題下說明原因。
  - 待追蹤的段名與 `LIST_SEGMENTS` 互相檢查；會變的欄位一定兩段。
  - 註冊表檢查分段排序的 handler 有覆寫 `item_segments`（沒覆寫時網頁的排序模式會靜靜地不出現）。
  - 「改時間」的鍵對不上表單欄位時記 warning、改聚焦第一個；排序位置對不上清單時記 error。
- **註解**：`item_segment`（不認得種類的待追蹤卡面不顯示，不是「另外列出」）、`ListReorder` 的虛線框位置等和實作不符的描述。
- **測試**：換段被拒、必填參數、段名不存在、註冊表的兩項檢查、TG 移動後依新位置顯示選單、同內容兩筆、重新顯示失敗、被拒時的原因、改時間的「重新修改」、時間本身格式不對時仍只問時間、`rowKeys`。

之後的 `/code-review`（只修重要的一項）：

- **別處有未儲存的修改時，排序會蓋掉它們**：每移一次都把整張筆記換成回應，編輯視窗的文字欄位與其他清單都回到讀取時的內容。選單本來就擋了，但標題列的按鈕與長按沒擋。
  - `CardDetailModal` 把原因（欄位有修改、其他清單有修改）傳給 `JsonFieldEditor` 的 `reorderBlockedReason`。
  - 這時不能進排序模式；已經在排序模式時，把手停用並顯示原因。
  - 瀏覽器實測過三種情況：文字欄位未儲存、進排序模式後才改欄位、其他清單未儲存。

沒有修的小問題：

- 拖動中自動捲動只在指標移動時捲一步，停在邊緣不動不會繼續捲。
- 卡面模板的排序規則測試用正規表示式比對原始碼，模板重構時可能要跟著改。
- TG 測試從其他測試模組 import helper（既有寫法）。
