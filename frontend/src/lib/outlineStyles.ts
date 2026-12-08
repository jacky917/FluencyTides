/**
 * 大綱樣式的設定（`docs/wip/outline_shared_component_FEAT_2026-12-08.md` D6）：每個頁面、每種裝置各選一個樣式，
 * 存在這個瀏覽器。與 React 無關，方便測試。做法比照卡面動畫的「每種情境各選一種」（`faceTransitions.ts`）：
 * 頁面與裝置是型別的鍵，新增時編譯器會要求補上。
 *
 * The outline style settings: one style per page and device, stored in this browser. React-free.
 */

import type { SplitMode } from './splitLayout'

/** 樣式代號。Style identifiers. */
export type OutlineStyleId = 'default' | 'cards'

/** 有大綱的頁面。Pages with outlines. */
export type OutlinePage = 'graph' | 'cards'

/** 裝置：疊成一欄算手機，並排算電腦。Devices: stacked counts as mobile. */
export type OutlineDevice = 'mobile' | 'desktop'

/** 一種樣式的說明。A style in the catalogue. */
export interface OutlineStyleOption {
  id: OutlineStyleId
  label: string
  description: string
}

/** 所有樣式，依設定頁的顯示順序。The catalogue, in display order. */
export const OUTLINE_STYLES: readonly OutlineStyleOption[] = [
  { id: 'default', label: '預設', description: '原本的樣子' },
  {
    id: 'cards',
    label: '卡片',
    description: '每一列是一張卡片：卡片列尾有學習狀態、牌組顯示子牌組數，三語牌組照主題層級排',
  },
]

/** 頁面的標題與說明（設定頁的表格）。Page titles for the settings table. */
export const OUTLINE_PAGES: readonly { id: OutlinePage; label: string; description: string }[] = [
  { id: 'graph', label: '知識圖譜', description: '牌組樹與主題大綱' },
  { id: 'cards', label: '卡片', description: '牌組樹與卡片清單' },
]

/** 裝置的標題（設定頁的表格）。Device titles for the settings table. */
export const OUTLINE_DEVICES: readonly { id: OutlineDevice; label: string; description: string }[] = [
  { id: 'mobile', label: '手機', description: '畫面疊成一欄時' },
  { id: 'desktop', label: '電腦', description: '畫面並排時' },
]

/** 使用者的設定：每個頁面、每種裝置各一個樣式。The user's settings. */
export type OutlineStyleSettings = Record<OutlinePage, Record<OutlineDevice, OutlineStyleId>>

/** 預設設定：全部是預設樣式（和原本一樣）。The defaults: the original look everywhere. */
export const DEFAULT_OUTLINE_STYLE_SETTINGS: Readonly<OutlineStyleSettings> = Object.freeze({
  graph: Object.freeze({ mobile: 'default', desktop: 'default' }),
  cards: Object.freeze({ mobile: 'default', desktop: 'default' }),
}) as Readonly<OutlineStyleSettings>

/** 是不是認得的樣式代號。Whether a value is a known style id. */
const isStyleId = (value: unknown): value is OutlineStyleId => OUTLINE_STYLES.some((option) => option.id === value)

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
  const result = {} as OutlineStyleSettings
  for (const { id: page } of OUTLINE_PAGES) {
    const stored = ownValue(raw, page)
    result[page] = {} as Record<OutlineDevice, OutlineStyleId>
    for (const { id: device } of OUTLINE_DEVICES) {
      const value = ownValue(stored, device)
      result[page][device] = isStyleId(value) ? value : DEFAULT_OUTLINE_STYLE_SETTINGS[page][device]
    }
  }
  return result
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
