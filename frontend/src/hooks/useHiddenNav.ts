import { useLocalStorage } from './useStoredState'
import { sanitizeHiddenNav, type HideableNavPath } from '../lib/navMenu'

/** 存隱藏側欄項目的 localStorage 鍵。The localStorage key. */
const HIDDEN_NAV_KEY = 'pref_hidden_nav'

/**
 * 側欄隱藏的頁面（存在 localStorage，其他分頁改了也會同步）。只影響側欄，路由照常可用。
 * The sidebar pages hidden in Preferences; routes are unaffected.
 * @returns 隱藏的路徑與切換函式。The hidden paths and a setter.
 */
export function useHiddenNav() {
  const [stored, setStored] = useLocalStorage<HideableNavPath[]>(HIDDEN_NAV_KEY, [])
  const hidden = sanitizeHiddenNav(stored)
  const setHidden = (path: HideableNavPath, hide: boolean) =>
    setStored(hide ? [...hidden.filter((p) => p !== path), path] : hidden.filter((p) => p !== path))
  return { hidden, setHidden }
}
