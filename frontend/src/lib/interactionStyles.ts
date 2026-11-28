/**
 * 全站共用的互動狀態樣式（`docs/wip/theme_toggle_light_blue_FEAT_2026-11-28.md` D5、D6）：淡藍色系的焦點、
 * 滑過、按下／開著。顏色都是 `index.css` 的主題 token（`tint`、`focus`…），兩種主題各有一組值，這裡不寫色階、
 * 不寫 `dark:`。「目前位置」（選取的牌組、側欄的目前頁面）維持 `bg-primary` 實色，不用這裡的淡藍。
 *
 * Shared interaction styles: the light blue focus, hover and pressed states, built on the
 * theme tokens in index.css so both themes work. "Current location" stays solid primary.
 */

/**
 * 輸入框、textarea、select 聚焦時：藍色邊框加一圈 2px 淡藍光暈，不加間隔。預設的焦點框是 2px 框加 2px
 * 間隔、往外凸 4px，在緊湊的清單或 `overflow-hidden` 容器（Collapsible）裡會被裁到；光暈只凸出 2px。
 * Field focus: a blue border with a 2px halo and no offset, so tight containers do not clip it.
 */
export const FIELD_FOCUS =
  'focus-visible:outline-none focus-visible:border-focus focus-visible:ring-2 focus-visible:ring-focus-ring focus-visible:ring-offset-0'

/**
 * 欄位有錯時：紅色邊框，聚焦時邊框與光暈也維持紅色（放在 {@link FIELD_FOCUS} 後面，`cn` 會蓋掉藍色）。
 * A field in error: red border, and red focus too (put it after FIELD_FOCUS).
 */
export const FIELD_ERROR = 'border-destructive focus-visible:border-destructive focus-visible:ring-danger-ring'

/** 小圖示按鈕滑過時的淡藍底。The light blue hover of small icon buttons. */
export const TINT_HOVER = 'hover:bg-tint hover:text-tint-foreground'

/**
 * 切換類按鈕按下／開著時（`aria-pressed`）的淡藍底，含滑過。
 * The light blue pressed state (`aria-pressed`) of toggle buttons, hover included.
 */
export const TINT_PRESSED = `${TINT_HOVER} aria-pressed:bg-tint aria-pressed:text-tint-foreground`

/**
 * 外框按鈕（`variant="outline"`）按下／開著時：框也換成淡藍，和底色一致。
 * Outline buttons when pressed: the border turns light blue too.
 */
export const TINT_PRESSED_OUTLINE = `${TINT_PRESSED} hover:border-tint-border aria-pressed:border-tint-border`

/**
 * 打開選單的按鈕（`aria-expanded`）選單開著時的淡藍底，含滑過。
 * The light blue state of a menu button while its menu is open (`aria-expanded`).
 */
export const TINT_EXPANDED = `${TINT_HOVER} aria-expanded:bg-tint aria-expanded:text-tint-foreground`
