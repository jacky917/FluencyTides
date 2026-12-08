/**
 * 大綱樣式的設定（`docs/wip/outline_shared_component_FEAT_2026-12-08.md` D6）：每個頁面、每種裝置各選一個樣式，
 * 存在這個瀏覽器。與 React 無關，方便測試。做法比照卡面動畫的「每種情境各選一種」（`faceTransitions.ts`）。
 * 樣式、頁面、裝置的型別都由下面的目錄陣列推導，目錄是唯一的來源：新增一項後，預設設定與各元件的樣式
 * 對照表（`Record<OutlineStyleId, …>`）沒補上時編譯器會報錯。
 *
 * The outline style settings: one style per page and device, stored in this browser. React-free.
 */

import type { SplitMode } from './splitLayout'

/** 目錄的一項：代號、標題與說明（設定頁顯示）。A catalogue entry. */
interface CatalogueEntry {
  readonly id: string
  readonly label: string
  readonly description: string
}

/** 所有樣式，依設定頁的顯示順序。The styles, in display order. */
export const OUTLINE_STYLES = [
  { id: 'default', label: '預設', description: '原本的樣子' },
  {
    id: 'cards',
    label: '卡片',
    description: '清單每一列是一張卡片：卡片列尾有學習狀態；牌組樹顯示子牌組數；三語牌組照主題層級排',
  },
] as const satisfies readonly CatalogueEntry[]

/** 有大綱的頁面（設定頁表格的列）。Pages with outlines. */
export const OUTLINE_PAGES = [
  { id: 'graph', label: '知識圖譜', description: '牌組樹與主題大綱' },
  { id: 'cards', label: '卡片', description: '牌組樹與卡片清單' },
] as const satisfies readonly CatalogueEntry[]

/** 裝置（設定頁表格的欄）：疊成一欄算手機，並排算電腦。Devices: stacked counts as mobile. */
export const OUTLINE_DEVICES = [
  { id: 'mobile', label: '手機', description: '畫面疊成一欄時' },
  { id: 'desktop', label: '電腦', description: '畫面並排時' },
] as const satisfies readonly CatalogueEntry[]

/** 樣式代號。Style identifiers. */
export type OutlineStyleId = (typeof OUTLINE_STYLES)[number]['id']

/** 有大綱的頁面。Pages with outlines. */
export type OutlinePage = (typeof OUTLINE_PAGES)[number]['id']

/** 裝置。Devices. */
export type OutlineDevice = (typeof OUTLINE_DEVICES)[number]['id']

/** 使用者的設定：每個頁面、每種裝置各一個樣式。The user's settings. */
export type OutlineStyleSettings = Readonly<Record<OutlinePage, Readonly<Record<OutlineDevice, OutlineStyleId>>>>

/** 預設設定：全部是預設樣式（和原本一樣）。The defaults: the original look everywhere. */
export const DEFAULT_OUTLINE_STYLE_SETTINGS: OutlineStyleSettings = Object.freeze({
  graph: Object.freeze({ mobile: 'default', desktop: 'default' }),
  cards: Object.freeze({ mobile: 'default', desktop: 'default' }),
} satisfies OutlineStyleSettings)

/** 是不是認得的樣式代號。Whether a value is a known style id. */
const isStyleId = (value: unknown): value is OutlineStyleId =>
  OUTLINE_STYLES.some((option: CatalogueEntry) => option.id === value)

/** 物件自己有這個鍵（`in` 會找到原型上的 `constructor` 等）。Own-key check, unlike `in`. */
const ownValue = (object: unknown, key: string): unknown =>
  typeof object === 'object' && object !== null && Object.prototype.hasOwnProperty.call(object, key)
    ? (object as Record<string, unknown>)[key]
    : undefined

/**
 * 存下來的設定：缺的、壞掉的、不認得的值用預設補上。A stored setting, with defaults for anything unusable.
 * @param raw - 存下來的值。The stored value.
 * @returns 完整、可用的設定。Complete, usable settings.
 */
export function sanitizeOutlineStyleSettings(raw: unknown): OutlineStyleSettings {
  const cell = (page: OutlinePage, device: OutlineDevice): OutlineStyleId => {
    const value = ownValue(ownValue(raw, page), device)
    return isStyleId(value) ? value : DEFAULT_OUTLINE_STYLE_SETTINGS[page][device]
  }
  // 頁面、裝置逐一寫出（不是由陣列迴圈填）：新增時這裡少了鍵，編譯器會報錯
  const row = (page: OutlinePage) => ({ mobile: cell(page, 'mobile'), desktop: cell(page, 'desktop') })
  return { graph: row('graph'), cards: row('cards') }
}

/**
 * 版面模式算哪種裝置：疊成一欄算手機，其餘（全部並排、部分並排）與還沒量到時算電腦。
 * The device of a layout mode: stacked is mobile; anything else, or not measured yet, is desktop.
 * @param mode - `SplitLayout` 的版面模式；還沒量到時為 null。The layout mode, or null.
 * @returns 裝置。The device.
 */
export function outlineDevice(mode: SplitMode | null): OutlineDevice {
  return mode === 'stacked' ? 'mobile' : 'desktop'
}

/**
 * 某個頁面在某個版面模式下的樣式。The style of a page in a layout mode.
 * @param settings - 使用者的設定。The settings.
 * @param page - 頁面。The page.
 * @param mode - 版面模式；還沒量到時為 null。The layout mode, or null.
 * @returns 樣式代號。The style id.
 */
export function pickOutlineStyle(
  settings: OutlineStyleSettings,
  page: OutlinePage,
  mode: SplitMode | null,
): OutlineStyleId {
  return settings[page][outlineDevice(mode)]
}
