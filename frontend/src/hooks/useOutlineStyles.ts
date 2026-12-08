import { useLocalStorage } from './useStoredState'
import {
  DEFAULT_OUTLINE_STYLE_SETTINGS,
  pickOutlineStyle,
  sanitizeOutlineStyleSettings,
  type OutlineDevice,
  type OutlinePage,
  type OutlineStyleId,
  type OutlineStyleSettings,
} from '../lib/outlineStyles'
import type { SplitMode } from '../lib/splitLayout'

/** 存大綱樣式設定的 localStorage 鍵。The localStorage key. */
const OUTLINE_STYLES_KEY = 'pref_outline_styles'

/**
 * 大綱樣式的設定（存在 localStorage，其他分頁改了也會同步）。The outline style settings.
 * @returns 設定值與設定某一格的函式。The settings and a setter for one cell.
 */
export function useOutlineStyleSettings() {
  const [stored, setStored] = useLocalStorage<OutlineStyleSettings>(
    OUTLINE_STYLES_KEY,
    DEFAULT_OUTLINE_STYLE_SETTINGS as OutlineStyleSettings,
  )
  const settings = sanitizeOutlineStyleSettings(stored)
  const setStyle = (page: OutlinePage, device: OutlineDevice, style: OutlineStyleId) =>
    setStored({ ...settings, [page]: { ...settings[page], [device]: style } })
  const reset = () => setStored(DEFAULT_OUTLINE_STYLE_SETTINGS as OutlineStyleSettings)
  return { settings, setStyle, reset }
}

/**
 * 這個頁面在目前版面模式下的大綱樣式（`outline_shared_component` D6）。The page's outline style.
 * @param page - 頁面。The page.
 * @param mode - `SplitLayout` 的版面模式；還沒量到時為 null。The layout mode, or null.
 * @returns 樣式代號。The style id.
 */
export function useOutlineStyle(page: OutlinePage, mode: SplitMode | null): OutlineStyleId {
  const { settings } = useOutlineStyleSettings()
  return pickOutlineStyle(settings, page, mode)
}
