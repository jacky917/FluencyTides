/**
 * 主題樹大綱清單的狀態記憶（`docs/wip/graph_mobile_trilingual_FEAT_2026-12-08.md` D7）：每個範圍（`graphViewScope`）
 * 記下哪些列展開著（localStorage，下次打開同一個牌組時沿用）與捲動位置（sessionStorage，只在這個分頁、
 * 從卡片頁按上一頁回來時用）。與 React 無關；存取失敗（隱私模式、空間不足）時當作沒記。
 *
 * Remembers the outline list's open rows (localStorage) and scroll position (sessionStorage) per scope.
 */

/** 展開狀態的 localStorage 鍵（一個物件，鍵為範圍）。The localStorage key of the open rows. */
export const LIST_OPEN_KEY = 'kg_list_open'
/** 最多記幾個範圍的展開狀態（最近使用的優先）。Max remembered scopes. */
export const MAX_LIST_SCOPES = 20

/**
 * 捲動位置的 sessionStorage 鍵。The sessionStorage key of a scope's scroll position.
 * @param scope - 範圍。The scope.
 * @returns 鍵。The key.
 */
export function listScrollKey(scope: string): string {
  return `kg-list:${scope}`
}

/** 讀出所有範圍的展開狀態（格式不對的略過）。Reads every scope's open rows. */
function readAllOpen(storage: Storage): Record<string, string[]> {
  try {
    const raw: unknown = JSON.parse(storage.getItem(LIST_OPEN_KEY) ?? '{}')
    if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) return {}
    const all: Record<string, string[]> = {}
    for (const [scope, ids] of Object.entries(raw as Record<string, unknown>)) {
      if (Array.isArray(ids)) all[scope] = ids.filter((id): id is string => typeof id === 'string')
    }
    return all
  } catch {
    return {}
  }
}

/**
 * 某個範圍展開著的列。The open rows of a scope.
 * @param scope - 範圍。The scope.
 * @returns 節點 id；沒記過時為空。The node ids.
 */
export function readListOpen(scope: string): string[] {
  try {
    return readAllOpen(window.localStorage)[scope] ?? []
  } catch {
    return []
  }
}

/**
 * 記下某個範圍展開著的列；這個範圍移到最後（最近使用），超過上限時刪掉最舊的。全部收起時刪掉這個範圍。
 * Stores a scope's open rows, keeping the most recent {@link MAX_LIST_SCOPES} scopes.
 * @param scope - 範圍。The scope.
 * @param ids - 展開著的節點 id。The open node ids.
 */
export function writeListOpen(scope: string, ids: readonly string[]): void {
  try {
    const storage = window.localStorage
    const all = readAllOpen(storage)
    delete all[scope]
    if (ids.length > 0) all[scope] = [...ids]
    const scopes = Object.keys(all)
    for (const old of scopes.slice(0, Math.max(0, scopes.length - MAX_LIST_SCOPES))) delete all[old]
    storage.setItem(LIST_OPEN_KEY, JSON.stringify(all))
  } catch {
    // 只影響下次是否從同樣的展開狀態開始
  }
}

/**
 * 某個範圍記下的捲動位置。The remembered scroll position of a scope.
 * @param scope - 範圍。The scope.
 * @returns 捲動位置（px）；沒記過時為 0。The scroll position.
 */
export function readListScroll(scope: string): number {
  try {
    const value = Number(window.sessionStorage.getItem(listScrollKey(scope)))
    return Number.isFinite(value) && value > 0 ? value : 0
  } catch {
    return 0
  }
}

/**
 * 記下某個範圍的捲動位置。Stores a scope's scroll position.
 * @param scope - 範圍。The scope.
 * @param scrollTop - 捲動位置（px）。The scroll position.
 */
export function writeListScroll(scope: string, scrollTop: number): void {
  try {
    window.sessionStorage.setItem(listScrollKey(scope), String(Math.round(scrollTop)))
  } catch {
    // 只影響回來時的捲動位置
  }
}
