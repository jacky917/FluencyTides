/**
 * 主題樹圖（`docs/wip/trilingual_topic_tree_FEAT_2026-11-22.md` D3）：由左往右的樹，卡片是實線圓角框、
 * 沒有對應卡的子牌組是虛線框、根節點加粗。
 *
 * 點擊與長按（`docs/wip/graph_mobile_trilingual_FEAT_2026-12-08.md` D4，桌機手機一樣）：點卡片＝打開卡片頁；
 * 長按（觸控按住）或右鍵＝卡片詳情；有子項目的節點右側有數字徽章「3 ›」，點徽章＝進入它的子牌組；
 * 分類牌組沒有卡，點哪裡都是進入。force-graph 沒有長按事件，所以在外層容器掛指標事件、用座標找節點。
 *
 * 顏色、字型與背景圖都取自圖主題（`graph-views/core/theme.ts`，`docs/wip/graph_themes_FEAT_2026-11-22.md` D2），
 * 和劇情流程圖共用同一套主題；主題的 `theme.css` 只認劇情流程圖的元素，canvas 用不到。
 * 座標由 `layoutTree` 固定算好（不跑力導向排版、不能拖曳）。取景（D3、D7）：一般寬度縮放到整張圖都看得到；
 * 畫布窄於 `NARROW_MAX_WIDTH`（手機）時改用窄版版面、縮放 100% 從左上角開始，字才讀得到。只有
 * `cameraKey`（呼叫端決定的範圍，例如牌組、層數、窄版或一般版面）、取景方式改變，或 fit 取景下改變大小時才重新取景，
 * 背景重新抓到資料時視角不動；有記下的視角（`initialCamera`）就從那裡開始，從卡片頁按上一頁回來時停在原本的位置。
 *
 * The topic tree graph: a left-to-right tree with fixed coordinates, coloured by the shared graph theme.
 * A tap opens the card page, a long press or right click the details, the count badge enters the sub-deck.
 * The camera is framed only when the scope or framing changes, or restored from `initialCamera`.
 */

import { useEffect, useMemo, useRef, type PointerEvent as ReactPointerEvent } from 'react'
import ForceGraph2D from 'react-force-graph-2d'
import type { PressPoint } from '../../../core/longPress'
import type { GraphTheme } from '../../../core/theme'
import { useLongPress } from '../../../core/useLongPress'
import {
  BADGE_HIT_WIDTH,
  badgeText,
  NARROW_SPACING,
  WIDE_SPACING,
  enterDeck,
  isFolded,
  isNarrowWidth,
  isOnBadge,
  layoutTree,
  linkEnd,
  nodeAt,
  tapAction,
  treeCamera,
  type TreeCamera,
  type TreeFraming,
} from '../core/layout'
import type { TopicTreeData, TopicTreeNode } from '../core/types'

/** 畫布上的節點：資料的節點加上固定座標。A drawn node, with fixed coordinates. */
type DrawnNode = TopicTreeNode & { x: number; y: number; fx: number; fy: number; folded: boolean }

/**
 * 從主題取出主題樹要用的顏色（graph_themes 計畫書 D2 的對照表）。
 * The theme colours the topic tree uses.
 * @param theme - 圖主題。The graph theme.
 * @returns 各部位的顏色。Colours by part.
 */
export function treeColors(theme: GraphTheme) {
  const c = theme.colors
  return {
    canvas: c.canvas,
    card: { fill: c['node-bg'], stroke: c['node-border'], text: c['node-text'] },
    deck: { fill: c['node-dim-bg'], stroke: c['node-border'], text: c['node-dim-text'] },
    root: c['node-border-strong'],
    badge: { fill: c['badge-bg'], text: c['badge-text'] },
    warn: c['node-highlight'],
    link: c.edge,
  }
}

/** 截斷文字到指定寬度（加上省略號）。Truncates text to a width. */
function fitText(ctx: CanvasRenderingContext2D, text: string, width: number): string {
  if (ctx.measureText(text).width <= width) return text
  let end = text.length
  while (end > 1 && ctx.measureText(`${text.slice(0, end)}…`).width > width) end -= 1
  return `${text.slice(0, end)}…`
}

/** 畫一個圓角矩形的路徑。Traces a rounded rectangle. */
function roundRect(ctx: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number) {
  ctx.beginPath()
  ctx.moveTo(x + r, y)
  ctx.arcTo(x + w, y, x + w, y + h, r)
  ctx.arcTo(x + w, y + h, x, y + h, r)
  ctx.arcTo(x, y + h, x, y, r)
  ctx.arcTo(x, y, x + w, y, r)
  ctx.closePath()
}

/**
 * 節點的提示文字：名稱、情境、同名提示與點了會做什麼。The node tooltip.
 * @param node - 節點。The node.
 * @returns 提示文字。The tooltip.
 */
export function topicTooltip(node: TopicTreeNode): string {
  const lines = [node.label ?? node.id]
  if (node.prompt && node.prompt !== node.label) lines.push(node.prompt)
  if (node.duplicate_title) lines.push('⚠️ 同一層有標題相同的卡，子牌組只算給前一張')
  const deck = enterDeck(node)
  if (node.note_id) {
    lines.push('點一下看卡片，右鍵（觸控長按）看詳情')
    if (deck) lines.push(`點右側數字進入（${node.child_count} 個子項目）`)
  } else if (deck) {
    lines.push(`點一下進入（${node.child_count} 個子項目）`)
  }
  return lines.join('\n')
}

/** {@link TopicTreeGraph} 的 props。Props of {@link TopicTreeGraph}. */
export interface TopicTreeGraphProps {
  /** 樹狀圖譜（後端 `topic_tree.build_graph`）。The tree graph. */
  graph: TopicTreeData
  /** 圖主題。The graph theme. */
  theme: GraphTheme
  width?: number
  height?: number
  /** 進入子牌組（點數字徽章或分類牌組）。Called with the deck to enter. */
  onEnter: (deck: string) => void
  /** 打開卡片頁（點卡片）。Called with the note whose card page to open. */
  onOpenCard: (noteId: number) => void
  /** 開卡片詳情（長按或右鍵）。Called with the note whose details to show. */
  onDetails: (noteId: number) => void
  /** 在卡片上按下（還不知道是點一下還是長按），可以先查資料。Called when a card is pressed. */
  onPressStart?: (noteId: number) => void
  /** 正在查詢、準備跳到卡片頁的筆記（畫成半透明）。The note being opened, drawn faded. */
  busyNoteId?: number | null
  /**
   * 取景的範圍（牌組、層數…）：改變時重新取景（有 `initialCamera` 就用它）；null 表示目前的資料還不是這個範圍的
   * （例如改層數、新資料還沒回來），先不動。省略時第一次有大小時取景一次。
   * The framing scope: the camera is framed (or restored) when it changes; null holds the camera.
   */
  cameraKey?: string | null
  /** 這個範圍記下的視角。The remembered camera of this scope. */
  initialCamera?: TreeCamera | null
  /** 視角改變（縮放、拖曳結束）。Called when the camera settles. */
  onCameraChange?: (camera: TreeCamera) => void
  /** 文字大小倍率（頁面的字級設定）。The font size multiplier. */
  fontScale?: number
  /**
   * 取景方式；省略時窄螢幕為 `readable`、一般寬度為 `fit`（窄螢幕的「看全貌」傳 `fit`）。
   * The framing; by default readable on narrow canvases and fit otherwise.
   */
  framing?: TreeFraming
}

/**
 * 文字在螢幕上小於這個大小（px）時只畫框、不畫字。主題樹的字是框的一部分、會跟著縮放，所以不沿用單字卡
 * 「多大的縮放才顯示文字」的設定（那是螢幕上固定大小的標籤用的；套上去的話，放進整張圖的縮放通常小於
 * 100%，字一開始就不見）。
 * Below this on-screen size (px) only the boxes are drawn.
 */
export const MIN_TEXT_PX = 5

/** 代替 100% 的縮放：避開 force-graph 自動縮放的判斷（見取景的 effect）。100%, nudged off force-graph's default. */
const UNFORCED_ZOOM = 1.0001

/** 徽章最寬（圖的座標單位），不超出點擊範圍 {@link BADGE_HIT_WIDTH}。The widest badge, inside its hit area. */
const BADGE_MAX_WIDTH = BADGE_HIT_WIDTH - 6

/**
 * 主題樹圖。The topic tree graph.
 * @param props - 見 {@link TopicTreeGraphProps}。See {@link TopicTreeGraphProps}.
 * @returns 圖的 JSX。The graph JSX.
 */
export function TopicTreeGraph({
  graph,
  theme,
  width,
  height,
  onEnter,
  onOpenCard,
  onDetails,
  onPressStart,
  busyNoteId = null,
  cameraKey,
  initialCamera,
  onCameraChange,
  fontScale = 1,
  framing,
}: TopicTreeGraphProps) {
  // react-force-graph 沒有提供 ref 的型別
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const fgRef = useRef<any>()
  const colors = treeColors(theme)
  const font = theme.fonts.node ?? 'sans-serif'

  // 窄螢幕用窄版版面（還沒量到大小時先當一般寬度）
  const narrow = isNarrowWidth(width)
  const spacing = narrow ? NARROW_SPACING : WIDE_SPACING
  const { nodeWidth, nodeHeight } = spacing
  const view: TreeFraming = framing ?? (narrow ? 'readable' : 'fit')

  const data = useMemo(() => {
    const positions = layoutTree(graph.nodes, graph.links, undefined, spacing)
    const nodes: DrawnNode[] = graph.nodes
      .filter((node) => positions.has(node.id))
      .map((node) => {
        const { x, y } = positions.get(node.id)!
        return { ...node, x, y, fx: x, fy: y, folded: isFolded(node, graph.links) }
      })
    const drawn = new Set(nodes.map((node) => node.id))
    const links = graph.links
      .filter((link) => drawn.has(linkEnd(link.source)) && drawn.has(linkEnd(link.target)))
      .map((link) => ({ ...link }))
    return { nodes, links }
  }, [graph, spacing])

  // 取景（D3、D7）：範圍、取景方式或版面改變時才重新取景，背景重新抓到的資料（新物件、內容沒變）不動視角。
  // 取景方式為 fit（一般寬度，或窄螢幕看全貌）時改變大小也重新取景；用記下的視角開始的就不跟著大小變
  // （那是使用者自己停的位置）
  const framed = useRef<{ key: string; scope: string | null | undefined; width: number; height: number; restored: boolean } | null>(null)
  const pendingFrame = useRef<number | undefined>(undefined)
  // 卸載時取消還沒套上的取景，並忘掉取景過的範圍（開發模式的 StrictMode 會卸載再掛上一次，要重新取景）
  useEffect(
    () => () => {
      window.clearTimeout(pendingFrame.current)
      framed.current = null
    },
    [],
  )
  const frameKey = `${cameraKey ?? ''}|${view}|${narrow ? 'narrow' : 'wide'}`
  useEffect(() => {
    if (!width || !height || cameraKey === null) return
    const last = framed.current
    let camera: TreeCamera | null = null
    let restored = false
    if (!last || last.key !== frameKey) {
      // 新的範圍（或第一次）用記下的視角；只換取景方式（看全貌）時照取景方式算
      const newScope = !last || last.scope !== cameraKey
      if (newScope && initialCamera) {
        camera = initialCamera
        restored = true
      } else {
        camera = treeCamera(data.nodes, spacing, width, height, view)
      }
    } else if (view === 'fit' && !last.restored && (last.width !== width || last.height !== height)) {
      camera = treeCamera(data.nodes, spacing, width, height, view)
    } else {
      return
    }
    // 沒有節點（算不出鏡頭）就不記，之後同一個範圍有了資料還會取景
    if (!camera) return
    framed.current = { key: frameKey, scope: cameraKey, width, height, restored }
    const target = camera
    const duration = restored ? 0 : 300
    // force-graph 換上資料後，縮放「還在它上次設的值」（內部的 `lastSetZoom`，一開始是 1）時會自己依節點數重新縮放
    // （`onFinishUpdate`）。
    // 100% 剛好等於那個預設值，會被蓋掉，所以稍微錯開一點（字的大小看不出差別）
    const zoom = target.zoom === 1 ? UNFORCED_ZOOM : target.zoom
    // 計時器不跟著 effect 清掉：大小隨後又變一次（同一個範圍不重新取景）時，這一次還是要套上
    window.clearTimeout(pendingFrame.current)
    pendingFrame.current = window.setTimeout(() => {
      fgRef.current?.zoom(zoom, duration)
      fgRef.current?.centerAt(target.x, target.y, duration)
    }, 50)
    // 只看範圍、取景方式與大小；data 換了（背景重抓）不重新取景，initialCamera 只在範圍改變時讀
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [frameKey, cameraKey, width, height])

  // 長按與右鍵（D4）：在外層容器掛指標事件，用座標找節點（force-graph 沒有長按事件）
  const containerRef = useRef<HTMLDivElement>(null)
  /** 視窗座標換成圖座標；圖還沒掛上時為 null。A client point in graph coordinates. */
  const toGraph = (point: PressPoint): { x: number; y: number } | null => {
    const graphApi = fgRef.current
    const box = containerRef.current?.getBoundingClientRect()
    if (!graphApi || !box) return null
    return graphApi.screen2GraphCoords(point.clientX - box.left, point.clientY - box.top) as { x: number; y: number }
  }
  /** 視窗座標上的節點與是否點在徽章上。The node under a client point. */
  const hit = (point: PressPoint): { node: DrawnNode; onBadge: boolean } | null => {
    const at = toGraph(point)
    const node = at && nodeAt(data.nodes, at, spacing)
    return node && at ? { node, onBadge: isOnBadge(node, at, spacing) } : null
  }
  // 長按在沒有卡的地方（分類牌組、空白）不算，放開時的點擊照常（分類牌組照樣進入）
  const press = useLongPress((point) => {
    const noteId = hit(point)?.node.note_id
    if (!noteId) return false
    navigator.vibrate?.(10)
    onDetails(noteId)
    return true
  })
  const onPointerDown = (event: ReactPointerEvent) => {
    press.pointerDown(event)
    if (event.button !== 0) return
    const target = hit(event)
    // 按在卡片身上（不是徽章）多半是要看卡片頁：先查卡片，放開時就不用等
    if (target?.node.note_id && !(target.onBadge && enterDeck(target.node))) onPressStart?.(target.node.note_id)
  }

  return (
    <div
      ref={containerRef}
      className="select-none [-webkit-touch-callout:none]"
      onPointerDown={onPointerDown}
      onPointerMove={press.pointerMove}
      onPointerUp={press.pointerEnd}
      onPointerCancel={press.pointerEnd}
      onPointerLeave={press.pointerEnd}
      onContextMenu={(event) => {
        // 只在卡片上取代瀏覽器的選單（右鍵、Android 長按）；其他地方照舊
        if (!hit(event)?.node.note_id) return
        event.preventDefault()
        press.contextMenu(event)
      }}
    >
      <ForceGraph2D
        ref={fgRef}
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        onZoomEnd={(transform: any) => {
          // 這個範圍決定取景之前的縮放（force-graph 掛上、改大小時自己發的）不是使用者停下的位置，不回報。
          // 決定之後、50ms 後套上之前 force-graph 自己發的會被回報，但取景套上時會再回報一次蓋過去
          if (framed.current?.key !== frameKey) return
          onCameraChange?.({ zoom: transform.k, x: transform.x, y: transform.y })
        }}
        width={width}
        height={height}
        graphData={data}
        backgroundColor="rgba(0,0,0,0)"
        cooldownTicks={0}
        enableNodeDrag={false}
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        nodeLabel={(node: any) => topicTooltip(node as TopicTreeNode)}
        nodeCanvasObjectMode={() => 'replace'}
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        nodeCanvasObject={(raw: any, ctx: CanvasRenderingContext2D, globalScale: number) => {
          const node = raw as DrawnNode
          const style = node.kind === 'deck' ? colors.deck : colors.card
          ctx.save()
          if (busyNoteId !== null && node.note_id === busyNoteId) ctx.globalAlpha = 0.45
          const left = node.x - nodeWidth / 2
          const top = node.y - nodeHeight / 2
          roundRect(ctx, left, top, nodeWidth, nodeHeight, 7)
          ctx.fillStyle = style.fill
          ctx.fill()
          ctx.setLineDash(node.kind === 'deck' ? [4, 3] : [])
          ctx.lineWidth = node.kind === 'root' ? 2 : 1
          ctx.strokeStyle = node.duplicate_title ? colors.warn : node.kind === 'root' ? colors.root : style.stroke
          ctx.stroke()
          ctx.setLineDash([])
          if (12 * fontScale * globalScale < MIN_TEXT_PX) {
            ctx.restore()
            return
          }

          // 有子項目就顯示徽章（點它進入）；收起的節點（子項目沒畫出來）用實心、展開的用外框
          const badge = badgeText(node)
          ctx.font = `600 ${11 * fontScale}px ${font}`
          const badgeWidth = badge ? Math.min(BADGE_MAX_WIDTH, Math.max(24, ctx.measureText(badge).width + 12)) : 0
          ctx.font = `${node.kind === 'deck' ? '' : '600 '}${12 * fontScale}px ${font}`
          ctx.textAlign = 'left'
          ctx.textBaseline = 'middle'
          ctx.fillStyle = style.text
          const room = nodeWidth - 20 - (badge ? badgeWidth + 6 : 0)
          ctx.fillText(fitText(ctx, node.label ?? node.id, room), left + 10, node.y)

          if (badge) {
            const bx = left + nodeWidth - 6 - badgeWidth
            roundRect(ctx, bx, node.y - 9, badgeWidth, 18, 9)
            ctx.font = `600 ${11 * fontScale}px ${font}`
            ctx.textAlign = 'center'
            if (node.folded) {
              ctx.fillStyle = colors.badge.fill
              ctx.fill()
              ctx.fillStyle = colors.badge.text
            } else {
              ctx.lineWidth = 1
              ctx.strokeStyle = colors.badge.fill
              ctx.stroke()
              ctx.fillStyle = style.text
            }
            ctx.fillText(badge, bx + badgeWidth / 2, node.y + 0.5)
          }
          ctx.restore()
        }}
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        nodePointerAreaPaint={(raw: any, color: string, ctx: CanvasRenderingContext2D) => {
          const node = raw as DrawnNode
          ctx.fillStyle = color
          ctx.fillRect(node.x - nodeWidth / 2, node.y - nodeHeight / 2, nodeWidth, nodeHeight)
        }}
        linkCanvasObjectMode={() => 'replace'}
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        linkCanvasObject={(link: any, ctx: CanvasRenderingContext2D) => {
          const source = link.source as DrawnNode
          const target = link.target as DrawnNode
          if (typeof source !== 'object' || typeof target !== 'object') return
          // 從父節點框的右緣畫到子節點框的左緣，中間是 S 形曲線
          const x1 = source.x + nodeWidth / 2
          const x2 = target.x - nodeWidth / 2
          const mid = (x1 + x2) / 2
          ctx.beginPath()
          ctx.moveTo(x1, source.y)
          ctx.bezierCurveTo(mid, source.y, mid, target.y, x2, target.y)
          ctx.lineWidth = 1
          ctx.strokeStyle = colors.link
          ctx.stroke()
        }}
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        onNodeClick={(raw: any, event: MouseEvent) => {
          // 長按之後放開的那一次不算點一下
          if (press.consumeClick()) return
          // force-graph 已經找到節點（用它自己的點擊範圍），這裡只判斷點在框身還是徽章
        const at = toGraph(event)
        const action = tapAction(raw as TopicTreeNode, at ? isOnBadge(raw as DrawnNode, at, spacing) : false)
          if (!action) return
          if ('enter' in action) onEnter(action.enter)
          else onOpenCard(action.card)
        }}
      />
    </div>
  )
}
