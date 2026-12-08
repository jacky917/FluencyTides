/**
 * 主題樹的版面（`docs/wip/trilingual_topic_tree_FEAT_2026-11-22.md` D3）：由左往右的樹，每一層一欄、每個葉節點一列，
 * 父節點對齊在它第一個與最後一個子節點的中間。座標固定，不跑力導向排版，同一層節點多時也不會重疊。
 * 手機用的窄版間距、鏡頭與點擊判定見 `docs/wip/graph_mobile_trilingual_FEAT_2026-12-08.md` D3、D4。
 *
 * The topic tree layout: one column per level, one row per leaf, parents centred on their children; fixed
 * coordinates instead of a force simulation.
 */

import type { TopicTreeLink, TopicTreeNode } from './types'

/** 一欄的寬度（圖的座標單位）。The column width, in graph units. */
export const LEVEL_GAP = 240
/** 一列的高度。The row height. */
export const ROW_GAP = 52
/** 節點框的寬度與高度。The node box size. */
export const NODE_WIDTH = 170
export const NODE_HEIGHT = 34

/** 版面的間距與框的大小（圖的座標單位）。Spacing and box size, in graph units. */
export interface TreeSpacing {
  /** 一欄的寬度。The column width. */
  levelGap: number
  /** 一列的高度。The row height. */
  rowGap: number
  nodeWidth: number
  nodeHeight: number
}

/** 一般寬度的版面。The default spacing. */
export const WIDE_SPACING: Readonly<TreeSpacing> = Object.freeze({ levelGap: LEVEL_GAP, rowGap: ROW_GAP, nodeWidth: NODE_WIDTH, nodeHeight: NODE_HEIGHT })

/**
 * 窄螢幕（手機）的版面（`docs/wip/graph_mobile_trilingual_FEAT_2026-12-08.md` D3）：框窄一點、欄距短一點，
 * 縮放 100% 時根節點與第一層的子節點剛好放得進 375px 寬的手機。
 * The narrow-screen spacing: at 100% the root and its children fit a 375px phone.
 */
export const NARROW_SPACING: Readonly<TreeSpacing> = Object.freeze({ levelGap: 170, rowGap: 46, nodeWidth: 140, nodeHeight: 34 })

/** 畫布寬度小於這個值（px）時用窄版版面與可讀縮放。Below this canvas width the narrow layout is used. */
export const NARROW_MAX_WIDTH = 600

/**
 * 這個畫布寬度要不要用窄版版面；還沒量到大小（0 或沒有）時當一般寬度。圖與頁面（記視角的鍵）共用這個判斷，
 * 兩邊才不會一邊用窄版座標、一邊記成一般版面。
 * Whether a canvas width uses the narrow layout; unmeasured counts as wide.
 * @param width - 畫布寬度（px）。The canvas width.
 * @returns 窄版時為 true。True for the narrow layout.
 */
export function isNarrowWidth(width: number | undefined): boolean {
  return width !== undefined && width > 0 && width < NARROW_MAX_WIDTH
}

/** 根節點的 id（後端 `topic_tree.build_graph`）。The root node id. */
export const ROOT_ID = 'root'

/** 一個節點的座標（框的中心）。A node position, at the box centre. */
export interface TreePosition {
  x: number
  y: number
}

/**
 * 連線的端點：後端給的是 id；交給 react-force-graph 之後會被換成節點物件。
 * A link end, either the id from the API or the node object force-graph swaps in.
 */
export function linkEnd(end: TopicTreeLink['source'] | { id: string }): string {
  return typeof end === 'string' ? end : end.id
}

/**
 * 算出每個節點的座標；從根走不到的節點不給座標（不畫）。
 * Positions every node reachable from the root.
 * @param nodes - 節點。The nodes.
 * @param links - 父指向子的連線，順序就是子節點由上到下的順序。Parent-to-child links, in display order.
 * @param rootId - 根節點 id。The root id.
 * @param spacing - 欄距與列距；省略為一般寬度。The spacing; the default when omitted.
 * @returns id → 座標。Positions by node id.
 */
export function layoutTree(
  nodes: TopicTreeNode[],
  links: TopicTreeLink[],
  rootId: string = ROOT_ID,
  spacing: Pick<TreeSpacing, 'levelGap' | 'rowGap'> = WIDE_SPACING,
): Map<string, TreePosition> {
  const { levelGap, rowGap } = spacing
  const known = new Set(nodes.map((node) => node.id))
  const children = new Map<string, string[]>()
  for (const link of links) {
    const source = linkEnd(link.source)
    const target = linkEnd(link.target)
    if (!known.has(source) || !known.has(target)) continue
    children.set(source, [...(children.get(source) ?? []), target])
  }
  const positions = new Map<string, TreePosition>()
  if (!known.has(rootId)) return positions
  let row = 0
  // 深度優先：葉節點依序佔一列，父節點放在子節點的中間；已放過的節點不再走（防止資料有環）
  const place = (id: string, level: number): number => {
    const kids = (children.get(id) ?? []).filter((kid) => !positions.has(kid) && kid !== id)
    positions.set(id, { x: level * levelGap, y: 0 })
    if (kids.length === 0) {
      const y = row * rowGap
      row += 1
      positions.set(id, { x: level * levelGap, y })
      return y
    }
    const ys = kids.map((kid) => place(kid, level + 1))
    const y = (ys[0] + ys[ys.length - 1]) / 2
    positions.set(id, { x: level * levelGap, y })
    return y
  }
  place(rootId, 0)
  return positions
}

/**
 * 這個節點的子節點有沒有畫在圖上（收起的節點）；收起時徽章畫成實心、展開時畫外框。
 * Whether the node has children that are not drawn; folded nodes draw a solid badge.
 * @param node - 節點。The node.
 * @param links - 連線。The links.
 * @returns 有子節點但都沒畫出來時為 true。True when folded.
 */
export function isFolded(node: TopicTreeNode, links: TopicTreeLink[]): boolean {
  if (!node.child_count) return false
  return !links.some((link) => linkEnd(link.source) === node.id)
}

/**
 * 這個節點能不能進入、要進入哪個牌組：有子項目的卡片或分類牌組可以；根節點本身就是目前所在的牌組，不能進入。
 * The deck a node enters, if any; the root is where we already are.
 * @param node - 節點。The node.
 * @returns 要進入的牌組，或 null。The deck, or null.
 */
export function enterDeck(node: TopicTreeNode): string | null {
  return node.kind !== 'root' && node.child_deck && node.child_count ? node.child_deck : null
}

/**
 * 數字徽章的文字：可以進入的節點顯示「子項目數 ›」。The badge text of a node that can be entered.
 * @param node - 節點。The node.
 * @returns 徽章文字；不能進入時為空字串。The badge, or an empty string.
 */
export function badgeText(node: TopicTreeNode): string {
  return enterDeck(node) ? `${node.child_count} ›` : ''
}

/** 點一下要做的事：進入子牌組或打開卡片頁。What a tap does. */
export type TapAction = { enter: string } | { card: number } | null

/**
 * 點一下要做什麼（`docs/wip/graph_mobile_trilingual_FEAT_2026-12-08.md` D4）：點數字徽章＝進入；點卡片＝打開
 * 卡片頁（含根節點是主題卡時）；分類牌組（沒有對應的卡）沒有卡片可開，點哪裡都是進入。
 * What a tap does: the badge enters, a card opens the card page, a category deck enters.
 * @param node - 節點。The node.
 * @param onBadge - 點在數字徽章上。Whether the badge was tapped.
 * @returns 要做的事，或 null。The action, or null.
 */
export function tapAction(node: TopicTreeNode, onBadge: boolean): TapAction {
  const deck = enterDeck(node)
  if (deck && (onBadge || !node.note_id)) return { enter: deck }
  if (node.note_id) return { card: node.note_id }
  return null
}

/** 數字徽章的點擊範圍：框右側這麼寬（圖的座標單位）。The badge's hit width at the box's right edge. */
export const BADGE_HIT_WIDTH = 44

/**
 * 某個位置落在哪個節點框裡。Which node box contains a point.
 * @param nodes - 節點與座標（框的中心）。Nodes with box centres.
 * @param point - 圖座標。The point, in graph coordinates.
 * @param spacing - 框的大小。The box size.
 * @returns 節點，或 null。The node, or null.
 */
export function nodeAt<T extends TreePosition>(
  nodes: T[],
  point: TreePosition,
  spacing: Pick<TreeSpacing, 'nodeWidth' | 'nodeHeight'>,
): T | null {
  return (
    nodes.find(
      (node) => Math.abs(point.x - node.x) <= spacing.nodeWidth / 2 && Math.abs(point.y - node.y) <= spacing.nodeHeight / 2,
    ) ?? null
  )
}

/**
 * 某個位置是否落在節點的數字徽章範圍（框右側 {@link BADGE_HIT_WIDTH}）。只看左界：前提是這個點已經在框內
 * （先用 {@link nodeAt}，或 force-graph 已經找到這個節點）。
 * Whether a point already inside the box hits the badge area.
 * @param node - 節點框的中心。The box centre.
 * @param point - 圖座標。The point.
 * @param spacing - 框的大小。The box size.
 * @returns 在徽章範圍時為 true。True on the badge.
 */
export function isOnBadge(node: TreePosition, point: TreePosition, spacing: Pick<TreeSpacing, 'nodeWidth'>): boolean {
  return point.x >= node.x + spacing.nodeWidth / 2 - BADGE_HIT_WIDTH
}

/**
 * 麵包屑：牌組路徑的每一段與點了要回到的牌組。
 * The breadcrumb of a deck path.
 * @param deck - 牌組完整名稱；null 表示全部牌組。The deck, or null for all decks.
 * @returns 每一段的名稱與對應的牌組（第一段是「全部牌組」，對應 null）。The crumbs.
 */
export function deckCrumbs(deck: string | null): { label: string; deck: string | null }[] {
  const crumbs: { label: string; deck: string | null }[] = [{ label: '全部牌組', deck: null }]
  if (!deck) return crumbs
  const parts = deck.split('::')
  parts.forEach((part, index) => crumbs.push({ label: part, deck: parts.slice(0, index + 1).join('::') }))
  return crumbs
}

/** 鏡頭：縮放倍率與畫面中心對準的圖座標。The zoom and the graph point at the view centre. */
export interface TreeCamera {
  zoom: number
  x: number
  y: number
}

/**
 * 鏡頭的兩種取景：`fit` 整棵樹放得下（最大 1.5 倍）；`readable` 縮放 100%、從左上角開始，放不下的部分拖曳去看
 * （整棵樹在 100% 以上就放得下時和 `fit` 相同）。
 * The two framings: the whole tree, or 100% from the top-left corner.
 */
export type TreeFraming = 'fit' | 'readable'

/** `fit` 時四周留的空白（px）。The margin of the fit framing. */
const FIT_PADDING = 32
/** `fit` 最小的縮放：畫布比留白還小時（例如版面轉場中）也不會算出 0 或負數。The smallest fit zoom. */
const MIN_FIT_ZOOM = 0.05
/** `readable` 時左上角留的空白（px）。The margin of the readable framing. */
const READABLE_PADDING = 12

/**
 * 算出鏡頭（`docs/wip/graph_mobile_trilingual_FEAT_2026-12-08.md` D3）。react-force-graph 的 `zoomToFit` 只看
 * 節點中心點、不知道框有多寬，所以用框的範圍自己算。
 * Computes the camera from the boxes' extent.
 * @param positions - 節點框的中心。The box centres.
 * @param spacing - 框的大小。The box size.
 * @param width - 畫布寬度（px）。The canvas width.
 * @param height - 畫布高度（px）。The canvas height.
 * @param framing - 取景方式。The framing.
 * @returns 鏡頭；沒有節點或畫布沒有大小時為 null。The camera, or null.
 */
export function treeCamera(
  positions: TreePosition[],
  spacing: Pick<TreeSpacing, 'nodeWidth' | 'nodeHeight'>,
  width: number,
  height: number,
  framing: TreeFraming,
): TreeCamera | null {
  if (positions.length === 0 || width <= 0 || height <= 0) return null
  const xs = positions.map((p) => p.x)
  const ys = positions.map((p) => p.y)
  const left = Math.min(...xs) - spacing.nodeWidth / 2
  const right = Math.max(...xs) + spacing.nodeWidth / 2
  const top = Math.min(...ys) - spacing.nodeHeight / 2
  const bottom = Math.max(...ys) + spacing.nodeHeight / 2
  const fitZoom = Math.max(
    MIN_FIT_ZOOM,
    Math.min(1.5, (width - 2 * FIT_PADDING) / (right - left), (height - 2 * FIT_PADDING) / (bottom - top)),
  )
  const centred = { x: (left + right) / 2, y: (top + bottom) / 2 }
  if (framing === 'fit' || fitZoom >= 1) return { zoom: fitZoom, ...centred }
  // 100%：放得下的方向置中，放不下的方向從左（上）邊開始
  const fitsWidth = right - left + 2 * READABLE_PADDING <= width
  const fitsHeight = bottom - top + 2 * READABLE_PADDING <= height
  return {
    zoom: 1,
    x: fitsWidth ? centred.x : left + width / 2 - READABLE_PADDING,
    y: fitsHeight ? centred.y : top + height / 2 - READABLE_PADDING,
  }
}
