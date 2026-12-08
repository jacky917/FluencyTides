/**
 * 主題樹的大綱清單（`docs/wip/graph_mobile_trilingual_FEAT_2026-12-08.md` D8，方案 C）：吃和圖一樣的資料，一列一張卡，
 * 手機上比圖好讀好點。
 *
 * 每列三個區域（D4，和圖一樣）：左側 ▸ 在列內展開／收起（只是畫面狀態，不換牌組）；列身點一下＝卡片頁、
 * 長按或右鍵＝卡片詳情（分類牌組沒有卡，點列身＝進入）；右側數字徽章「3 ›」＝進入子牌組。根節點是主題卡時
 * 在最上面多一列。
 *
 * 展開狀態與捲動位置由呼叫端記（`initialOpen`／`onOpenChange`、`initialScrollTop`／`onScrollChange`），換牌組時
 * 呼叫端用 `key` 重新掛載這個元件，從那個牌組記下的狀態開始（D7）。顏色取自圖主題，背景圖不套到清單。
 *
 * The outline list of a topic tree: one row per card with an in-row toggle, a body (tap: card page, long press:
 * details) and a count badge (enter). The open state and scroll position are kept by the caller.
 */

import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
} from 'react'
import { ChevronRight, ChevronsDownUp, ChevronsUpDown, Folder } from 'lucide-react'
import type { GraphTheme } from '../../../core/theme'
import { useLongPress } from '../../../core/useLongPress'
import { badgeText, enterDeck, tapAction } from '../core/layout'
import { buildOutline, expandableIds, visibleRows, type OutlineItem } from '../core/outline'
import type { TopicTreeData, TopicTreeNode } from '../core/types'
import { treeColors } from './TopicTreeGraph'

/** {@link TopicTreeList} 的 props。Props of {@link TopicTreeList}. */
export interface TopicTreeListProps {
  /** 樹狀圖譜（和圖同一份）。The tree graph. */
  graph: TopicTreeData
  /** 圖主題。The graph theme. */
  theme: GraphTheme
  /** 文字大小倍率。The font size multiplier. */
  fontScale?: number
  /** 進入子牌組（點數字徽章或分類牌組）。Called with the deck to enter. */
  onEnter: (deck: string) => void
  /** 打開卡片頁（點列身）。Called with the note whose card page to open. */
  onOpenCard: (noteId: number) => void
  /** 開卡片詳情（長按或右鍵）。Called with the note whose details to show. */
  onDetails: (noteId: number) => void
  /** 在卡片列上按下，可以先查資料。Called when a card row is pressed. */
  onPressStart?: (noteId: number) => void
  /** 正在查詢、準備跳到卡片頁的筆記（那一列變淡）。The note being opened. */
  busyNoteId?: number | null
  /** 一開始展開的節點 id。The initially open node ids. */
  initialOpen?: readonly string[]
  /** 展開狀態改變。Called with the open node ids. */
  onOpenChange?: (open: string[]) => void
  /** 一開始的捲動位置（px）。The initial scroll position. */
  initialScrollTop?: number
  /** 捲動位置改變（停下來時，以及卸載時再回報一次）。Called with the scroll position. */
  onScrollChange?: (scrollTop: number) => void
}

/** 捲動停下多久後回報位置（毫秒）。The scroll report delay. */
const SCROLL_REPORT_MS = 150
/** 每一層縮排多寬（px）。The indent per level. */
const INDENT_PX = 16

/**
 * 主題樹的大綱清單。The topic tree outline list.
 * @param props - 見 {@link TopicTreeListProps}。See {@link TopicTreeListProps}.
 * @returns 清單的 JSX。The list JSX.
 */
export function TopicTreeList({
  graph,
  theme,
  fontScale = 1,
  onEnter,
  onOpenCard,
  onDetails,
  onPressStart,
  busyNoteId = null,
  initialOpen,
  onOpenChange,
  initialScrollTop = 0,
  onScrollChange,
}: TopicTreeListProps) {
  const colors = treeColors(theme)
  const font = theme.fonts.node
  const outline = useMemo(() => buildOutline(graph.nodes, graph.links), [graph])
  const [open, setOpen] = useState<ReadonlySet<string>>(() => new Set(initialOpen))
  const rows = useMemo(() => visibleRows(outline.items, open), [outline, open])
  const expandable = useMemo(() => expandableIds(outline.items), [outline])
  const allOpen = expandable.length > 0 && expandable.every((id) => open.has(id))

  const changeOpen = (next: Set<string>) => {
    setOpen(next)
    onOpenChange?.([...next])
  }
  const toggle = (id: string) => {
    const next = new Set(open)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    changeOpen(next)
  }

  // 捲動位置（D7）：資料畫出來後回到記下的位置；捲動停下來時回報，卸載（例如跳到卡片頁）時再回報一次
  const scrollRef = useRef<HTMLDivElement>(null)
  const lastScroll = useRef(initialScrollTop)
  const reportTimer = useRef<number | undefined>(undefined)
  const reportScroll = useRef(onScrollChange)
  useEffect(() => {
    reportScroll.current = onScrollChange
  })
  useLayoutEffect(() => {
    if (scrollRef.current) scrollRef.current.scrollTop = initialScrollTop
    // 只在掛上時恢復一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  useEffect(
    () => () => {
      window.clearTimeout(reportTimer.current)
      reportScroll.current?.(lastScroll.current)
    },
    [],
  )
  const onScroll = () => {
    lastScroll.current = scrollRef.current?.scrollTop ?? 0
    window.clearTimeout(reportTimer.current)
    reportTimer.current = window.setTimeout(() => reportScroll.current?.(lastScroll.current), SCROLL_REPORT_MS)
  }

  // 長按與右鍵：同一時間只會按住一列，記下按的是哪張卡（分類牌組為 null，長按不算、放開照常進入）
  const pressedNote = useRef<number | null>(null)
  const press = useLongPress(() => {
    if (pressedNote.current === null) return false
    navigator.vibrate?.(10)
    onDetails(pressedNote.current)
    return true
  })
  /** 列身的指標事件；每一列都掛，任何一次按下都會清掉上一次長按的狀態。Pointer handlers of a row body. */
  const pressHandlers = (node: TopicTreeNode) => {
    const noteId = node.note_id ?? null
    return {
      onPointerDown: (event: ReactPointerEvent) => {
        pressedNote.current = noteId
        press.pointerDown(event)
        if (noteId !== null && event.button === 0) onPressStart?.(noteId)
      },
      onPointerMove: press.pointerMove,
      onPointerUp: press.pointerEnd,
      onPointerCancel: press.pointerEnd,
      onPointerLeave: press.pointerEnd,
      // 只在卡片列取代瀏覽器的選單（右鍵、Android 長按）
      onContextMenu: (event: ReactMouseEvent) => {
        if (noteId === null) return
        event.preventDefault()
        pressedNote.current = noteId
        press.contextMenu(event)
      },
    }
  }
  const tap = (node: TopicTreeNode, onBadge: boolean, event: ReactMouseEvent) => {
    // 長按之後放開的那一次不算點一下；鍵盤觸發的 click（detail 為 0）前面沒有按下，不問
    if (!onBadge && event.detail !== 0 && press.consumeClick()) return
    const action = tapAction(node, onBadge)
    if (!action) return
    if ('enter' in action) onEnter(action.enter)
    else onOpenCard(action.card)
  }

  /** 一列的框（卡片或分類牌組）。The box of a row. */
  const rowBox = (node: TopicTreeNode, isRoot = false) => {
    const isDeck = node.kind === 'deck'
    const style = isDeck ? colors.deck : colors.card
    const badge = badgeText(node)
    const busy = busyNoteId !== null && node.note_id === busyNoteId
    const boxStyle: CSSProperties = {
      backgroundColor: style.fill,
      borderColor: node.duplicate_title ? colors.warn : isRoot ? colors.root : style.stroke,
      borderStyle: isDeck ? 'dashed' : 'solid',
      borderWidth: isRoot ? 2 : 1,
      color: style.text,
      fontFamily: font,
    }
    const title = node.label ?? node.id
    const action = node.note_id
      ? `${title}：點一下看卡片，長按或右鍵看詳情`
      : enterDeck(node)
        ? `進入 ${title}`
        : title
    return (
      <div
        className={`flex min-w-0 flex-1 items-stretch overflow-hidden rounded-lg transition-opacity ${busy ? 'opacity-50' : ''}`}
        style={boxStyle}
        aria-busy={busy || undefined}
      >
        <button
          type="button"
          className="flex min-h-11 min-w-0 flex-1 select-none items-center gap-2 px-3 py-2 text-left [-webkit-touch-callout:none] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring active:opacity-70"
          aria-label={action}
          title={node.duplicate_title ? '同一層有標題相同的卡，子牌組只算給前一張' : undefined}
          onClick={(event) => tap(node, false, event)}
          {...pressHandlers(node)}
        >
          {isDeck && <Folder className="h-4 w-4 shrink-0 opacity-70" aria-hidden />}
          <span className="min-w-0 flex-1">
            <span className="block truncate font-semibold" style={{ fontSize: 15 * fontScale }}>
              {node.duplicate_title ? '⚠️ ' : ''}
              {title}
            </span>
            {node.prompt && node.prompt !== node.label && (
              <span className="line-clamp-2 opacity-75" style={{ fontSize: 13 * fontScale }}>
                {node.prompt}
              </span>
            )}
          </span>
        </button>
        {badge && (
          <button
            type="button"
            className="flex min-w-11 shrink-0 items-center justify-center pr-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring active:opacity-70"
            aria-label={`進入 ${title}（${node.child_count} 個子項目）`}
            title={`進入（${node.child_count} 個子項目）`}
            onClick={(event) => tap(node, true, event)}
          >
            <span
              className="rounded-full px-2 py-0.5 text-xs font-semibold"
              style={{ backgroundColor: colors.badge.fill, color: colors.badge.text }}
            >
              {badge}
            </span>
          </button>
        )}
      </div>
    )
  }

  /** 列首的展開鈕（沒有子項目時是同寬的空白，讓框對齊）。The in-row toggle. */
  const toggleButton = (item: OutlineItem, isOpen: boolean) =>
    item.children.length > 0 ? (
      <button
        type="button"
        className="flex w-8 shrink-0 items-center justify-center rounded-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        style={{ color: colors.card.text }}
        aria-expanded={isOpen}
        aria-label={`${isOpen ? '收起' : '展開'} ${item.node.label ?? item.node.id}`}
        onClick={() => toggle(item.node.id)}
      >
        <ChevronRight className={`h-4 w-4 transition-transform ${isOpen ? 'rotate-90' : ''}`} aria-hidden />
      </button>
    ) : (
      <span className="w-8 shrink-0" aria-hidden />
    )

  const root = outline.root
  return (
    <div
      ref={scrollRef}
      className="h-full overflow-y-auto overscroll-contain"
      style={{ backgroundColor: colors.canvas }}
      onScroll={onScroll}
    >
      <div className="space-y-1.5 p-2 pb-16">
        {expandable.length > 0 && (
          <div className="flex justify-end">
            <button
              type="button"
              className="flex min-h-9 items-center gap-1 rounded-md px-2 text-xs opacity-80 hover:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              style={{ color: colors.card.text }}
              onClick={() => changeOpen(allOpen ? new Set() : new Set(expandable))}
            >
              {allOpen ? <ChevronsDownUp className="h-4 w-4" aria-hidden /> : <ChevronsUpDown className="h-4 w-4" aria-hidden />}
              {allOpen ? '全部收起' : '全部展開'}
            </button>
          </div>
        )}
        {root?.note_id && <div className="flex">{rowBox(root, true)}</div>}
        <ul className="space-y-1.5" aria-label="主題清單">
          {rows.map(({ item, depth, open: isOpen }) => (
            <li
              key={item.node.id}
              className="flex items-stretch gap-1"
              style={{ paddingLeft: depth * INDENT_PX }}
            >
              {toggleButton(item, isOpen)}
              {rowBox(item.node)}
            </li>
          ))}
        </ul>
      </div>
    </div>
  )
}
