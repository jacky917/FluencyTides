/**
 * 知識圖譜頁的網址參數（`docs/wip/graph_mobile_trilingual_FEAT_2026-12-08.md` D6，比照 `storyParams.ts`）：
 * `/graph?deck=<牌組>&view=list|graph`。
 *
 * - `deck`：空字串＝全部牌組；沒有這個參數＝從側邊欄進來，由頁面以記住的牌組補上（取代目前的歷史）。換牌組
 *   新增一筆歷史，所以上一頁（手機的返回手勢、滑鼠側鍵）回到上一個牌組，從卡片頁回來也停在原本的牌組。
 * - `view`：樹狀圖譜用清單或圖呈現；切換時取代目前的歷史。沒有這個參數時由頁面決定預設。
 *
 * URL parameters of the knowledge graph page: the deck (pushes history) and the tree view (replaces).
 */

/** 樹狀圖譜的呈現方式。How a tree graph is shown. */
export type TreeView = 'list' | 'graph'

const DECK = 'deck'
const VIEW = 'view'

/**
 * 讀出網址的牌組。Reads the deck from the URL.
 * @param params - 網址參數。The URL parameters.
 * @returns 牌組；null＝全部牌組；undefined＝網址沒有指定。The deck, null for all, undefined when absent.
 */
export function readGraphDeck(params: URLSearchParams): string | null | undefined {
  const value = params.get(DECK)
  if (value === null) return undefined
  return value === '' ? null : value
}

/**
 * 換成另一個牌組的網址參數（其他參數保留）。The parameters with another deck.
 * @param params - 目前的網址參數。The current parameters.
 * @param deck - 牌組；null 為全部牌組。The deck, or null for all.
 * @returns 新的網址參數。The new parameters.
 */
export function withGraphDeck(params: URLSearchParams, deck: string | null): URLSearchParams {
  const next = new URLSearchParams(params)
  next.set(DECK, deck ?? '')
  return next
}

/**
 * 讀出網址的呈現方式；不認得的值當作沒有指定。Reads the view.
 * @param params - 網址參數。The URL parameters.
 * @returns 呈現方式，或 null。The view, or null.
 */
export function readTreeView(params: URLSearchParams): TreeView | null {
  const value = params.get(VIEW)
  return value === 'list' || value === 'graph' ? value : null
}

/**
 * 換成另一個呈現方式的網址參數（其他參數保留）。The parameters with another view.
 * @param params - 目前的網址參數。The current parameters.
 * @param view - 呈現方式。The view.
 * @returns 新的網址參數。The new parameters.
 */
export function withTreeView(params: URLSearchParams, view: TreeView): URLSearchParams {
  const next = new URLSearchParams(params)
  next.set(VIEW, view)
  return next
}

/**
 * 主題樹的鏡頭記在哪個鍵（`lib/graphView.ts`）：同一個牌組在不同層數、窄版與一般版面的座標都不同，分開記。
 * The storage scope of a topic tree camera.
 * @param viewScope - `graphViewScope` 的結果。The graph scope.
 * @param depth - 展開層數。The depth.
 * @param narrow - 是否窄版版面。Whether the narrow layout is used.
 * @returns 鍵。The scope.
 */
export function treeCameraScope(viewScope: string, depth: number, narrow: boolean): string {
  return `tree|${narrow ? 'narrow' : 'wide'}|${depth}|${viewScope}`
}
