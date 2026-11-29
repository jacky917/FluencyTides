/**
 * 側欄選單可以隱藏的頁面（偏好設定）。只是不出現在側欄，路由照常可用：從主頁、卡面或其他頁面的連結
 * 跳過去都不擋。
 *
 * Sidebar pages the user may hide in Preferences. Hiding only removes the
 * sidebar entry; the routes stay reachable from links elsewhere.
 */

/** 可以隱藏的側欄項目。Hideable sidebar entries. */
export const HIDEABLE_NAV_ITEMS = [
  { path: '/cards', label: 'Cards', description: '卡片瀏覽' },
  { path: '/graph', label: 'Knowledge Graph', description: '知識圖譜' },
  { path: '/story', label: 'Story Flowchart', description: '劇情流程圖' },
] as const

/** 可以隱藏的路徑。A hideable path. */
export type HideableNavPath = (typeof HIDEABLE_NAV_ITEMS)[number]['path']

const HIDEABLE = new Set<string>(HIDEABLE_NAV_ITEMS.map((item) => item.path))

/**
 * 整理存的值：只留可以隱藏的路徑、去掉重複；格式壞掉時當作都不隱藏。
 * Keeps known hideable paths only, without duplicates; anything malformed means none hidden.
 * @param raw - localStorage 讀出的值。The stored value.
 * @returns 要隱藏的路徑。The hidden paths.
 */
export function sanitizeHiddenNav(raw: unknown): HideableNavPath[] {
  if (!Array.isArray(raw)) return []
  return [...new Set(raw.filter((p): p is HideableNavPath => typeof p === 'string' && HIDEABLE.has(p)))]
}

/**
 * 側欄要顯示的項目：去掉被隱藏的。The sidebar items left after hiding.
 * @param items - 全部的側欄項目。All sidebar items.
 * @param hidden - 要隱藏的路徑。The hidden paths.
 * @returns 要顯示的項目，順序不變。The visible items, in order.
 */
export function visibleNavItems<T extends { path: string }>(items: readonly T[], hidden: readonly string[]): T[] {
  return items.filter((item) => !hidden.includes(item.path))
}
