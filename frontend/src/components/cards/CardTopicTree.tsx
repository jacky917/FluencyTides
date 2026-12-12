import { useEffect, useMemo, useRef, useState, type MouseEvent as ReactMouseEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ChevronsDownUp, ChevronsUpDown, Folder } from 'lucide-react'
import { toast } from 'sonner'
import { OutlineChevron, OutlineTree, expandableIds, type OutlineMotion } from '@/features/outline'
import {
  badgeText,
  buildOutline,
  enterDeck,
  tapAction,
  topicNodeId,
  type TopicOutlineItem,
  type TopicTreeNode,
} from '@/features/graph-views/engines/topic-tree'
import { FluencyTidesAPI } from '../../api/client'
import { describeApiError, isBackendError, retryTransient } from '../../lib/apiError'
import { pickNoteCard } from '../../lib/cardBrowse'
import { noteCardsQuery } from '../../lib/cardJump'
import { graphQueryKey, graphViewScope } from '../../lib/graphQuery'
import { readListOpen, writeListOpen } from '../../lib/treeListState'
import { cn } from '../../lib/utils'
import type { CardPage } from '../../types/api'
import { Button } from '../ui/button'
import { Skeleton } from '../ui/skeleton'
import { ErrorNote } from '../shared/ErrorNote'
import { StudyStatusDot } from '../shared/StudyStatusDot'

/**
 * 全部牌組在圖譜查詢裡的值（和知識圖譜頁相同，查詢結果與展開狀態因此和 `/graph` 的清單共用）。
 * The value for all decks in graph queries, shared with the graph page.
 */
const ALL_DECKS = 'All Decks'

/** 列首展開鈕的寬度（px）。The toggle width. */
const TOGGLE_WIDTH_PX = 32

/** {@link CardTopicTree} 的 props。Props of {@link CardTopicTree}. */
export interface CardTopicTreeProps {
  /** 主題樹的 handler（`capabilities.graph.layout === 'tree'`）。The tree handler. */
  handler: string
  /** 牌組；null 為全部牌組。換牌組、筆記類型時呼叫端要換 `key`。The deck, or null for all. */
  deck: string | null
  /** 只看其中一種筆記類型；null 為全部。The note type, or null. */
  noteType: string | null
  /** 選取的卡片。The selected card. */
  selectedCardId: number | null
  /** 看這張卡。Shows a card. */
  onSelect: (cardId: number) => void
  /** 進入子牌組（數字徽章、分類牌組）。Enters a deck. */
  onDeck: (deck: string) => void
  /** 展開動畫。The motion. */
  motion: OutlineMotion
  /** 每一層的縮排（px）。The indent per level. */
  indentPx: number
  /** 主題樹讀不到時改看平面清單。Switches to the flat list when the tree cannot be loaded. */
  onFallback: () => void
}

/**
 * 卡片清單的主題樹（`docs/wip/outline_shared_component_FEAT_2026-12-08.md` D5，「卡片」樣式）：三語牌組沒有搜尋
 * 條件時，卡片照主題層級排，卡片底下掛著子主題，和 `/graph` 是同一棵樹（和 `/graph` 手機清單同一個查詢、
 * 同一份展開狀態）。點卡片＝在卡片頁看這張卡（先以 note id 查出 card id，和 `/graph` 跳卡片頁相同）；數字徽章
 * 「n ›」與分類牌組＝進入那個牌組。每張卡列尾有學習狀態色點。不做長按詳情（D4：卡面已有筆記欄位）。
 * 讀不到樹時可改看平面清單；重新整理失敗時保留上次載入的樹。
 *
 * The card list as a topic tree for tree handlers: same data and open state as the graph page's list.
 * @param props - 見 {@link CardTopicTreeProps}。See {@link CardTopicTreeProps}.
 * @returns 清單 JSX。The list JSX.
 */
export function CardTopicTree({
  handler,
  deck,
  noteType,
  selectedCardId,
  onSelect,
  onDeck,
  motion,
  indentPx,
  onFallback,
}: CardTopicTreeProps) {
  const graphDeck = deck ?? ALL_DECKS
  const { data, isPending, isError, error } = useQuery({
    // 全部層數（0），和 `/graph` 手機清單的查詢相同
    queryKey: graphQueryKey(handler, graphDeck, noteType, null, 0),
    queryFn: () => FluencyTidesAPI.getHandlerGraph(handler, { deck: graphDeck, noteType, depth: 0 }),
    retry: retryTransient,
  })
  // 選取的卡片屬於哪則筆記：和卡面面板同一個查詢，不多打 API
  const { data: selectedView } = useQuery({
    queryKey: ['card-view', selectedCardId],
    queryFn: () => FluencyTidesAPI.getCardView(selectedCardId!),
    enabled: selectedCardId !== null,
    retry: retryTransient,
  })
  const selectedNoteId = selectedView?.card_id === selectedCardId ? selectedView.note_id : null

  const outline = useMemo(() => (data ? buildOutline(data.nodes, data.links) : null), [data])
  const scope = graphViewScope(handler, graphDeck, noteType)
  // 換牌組或筆記類型時呼叫端用 key 重新掛載，從那個範圍記下的展開狀態開始
  const [open, setOpen] = useState<ReadonlySet<string>>(() => new Set(readListOpen(scope)))
  const expandable = useMemo(() => (outline ? expandableIds(outline.items, topicNodeId) : []), [outline])
  const allOpen = expandable.length > 0 && expandable.every((id) => open.has(id))
  const changeOpen = (next: Set<string>) => {
    setOpen(next)
    writeListOpen(scope, [...next])
  }
  const toggle = (id: string) => {
    const next = new Set(open)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    changeOpen(next)
  }

  // 點卡片：先查出這則筆記的卡片（模板序號最小的一張），查詢中那一列變淡
  const queryClient = useQueryClient()
  const [busyNote, setBusyNote] = useState<number | null>(null)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])
  const openCard = async (noteId: number) => {
    if (busyNote !== null) return
    setBusyNote(noteId)
    let page: CardPage
    try {
      page = await queryClient.fetchQuery(noteCardsQuery(noteId))
    } catch (err) {
      // 先記錄再看元件還在不在：查詢途中換了牌組，非後端的錯誤（程式 bug）也要留下紀錄
      if (!isBackendError(err)) console.error('[CardTopicTree] 查詢卡片失敗', { noteId, err })
      if (mounted.current) toast.error('無法查詢卡片', { description: describeApiError(err).message })
      return
    } finally {
      if (mounted.current) setBusyNote(null)
    }
    if (!mounted.current) return
    const cardId = pickNoteCard(page.cards, [noteId])
    if (cardId !== null) {
      onSelect(cardId)
      return
    }
    // 筆記沒有卡片：多半已在 Anki 刪除，樹是舊的。丟掉這次查到的空結果並重新抓
    queryClient.removeQueries({ queryKey: noteCardsQuery(noteId).queryKey })
    void queryClient.invalidateQueries({ queryKey: ['graph'] })
    toast.error('找不到這張筆記的卡片', { description: '可能已在 Anki 刪除，正在重新載入。' })
  }
  const tap = (node: TopicTreeNode, onBadge: boolean, event: ReactMouseEvent) => {
    event.stopPropagation()
    const action = tapAction(node, onBadge)
    if (!action) return
    if ('enter' in action) onDeck(action.enter)
    else void openCard(action.card)
  }

  if (isPending) {
    return (
      <div className="space-y-2">
        {[0, 1, 2, 3].map((index) => (
          <Skeleton key={index} className="h-12 w-full" />
        ))}
      </div>
    )
  }
  // 第一次就讀不到：給「改看平面清單」。之後重新整理失敗時保留上次載入的樹（下面另外提示）
  if (!outline) {
    return (
      <div className="space-y-2">
        <ErrorNote title="無法載入主題樹" error={error} />
        <Button size="sm" variant="outline" onClick={onFallback}>
          改看平面清單
        </Button>
      </div>
    )
  }

  /** 一列的框（卡片或分類牌組）。The box of a row. */
  const rowBox = (node: TopicTreeNode, isRoot = false) => {
    const isDeck = node.kind === 'deck'
    const badge = badgeText(node)
    const selected = node.note_id != null && node.note_id === selectedNoteId
    const busy = node.note_id != null && node.note_id === busyNote
    const title = node.label ?? node.id
    const action = node.note_id ? `看卡片：${title}` : enterDeck(node) ? `進入 ${title}` : title
    return (
      <div
        className={cn(
          'flex min-w-0 flex-1 items-stretch rounded-lg border transition-colors',
          isDeck && 'border-dashed',
          isRoot && 'border-2',
          selected ? 'border-primary bg-primary/5' : 'hover:bg-accent',
          busy && 'opacity-50',
        )}
        aria-busy={busy || undefined}
      >
        <button
          type="button"
          className="flex min-h-11 min-w-0 flex-1 items-center gap-2 px-3 py-2 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
          aria-label={action}
          aria-current={selected || undefined}
          title={node.duplicate_title ? '同一層有標題相同的卡，子牌組只算給前一張' : undefined}
          onClick={(event) => tap(node, false, event)}
        >
          {isDeck && <Folder className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />}
          <span className="min-w-0 flex-1">
            <span className="block truncate font-medium">
              {node.duplicate_title ? '⚠️ ' : ''}
              {title}
            </span>
            {node.prompt && node.prompt !== node.label && (
              <span className="line-clamp-2 text-xs text-muted-foreground [overflow-wrap:anywhere]">{node.prompt}</span>
            )}
          </span>
          <StudyStatusDot status={node.status} />
        </button>
        {badge && (
          <button
            type="button"
            className="flex min-w-11 shrink-0 items-center justify-center pr-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
            aria-label={`進入 ${title}（${node.child_count} 個子項目）`}
            title={`進入（${node.child_count} 個子項目）`}
            onClick={(event) => tap(node, true, event)}
          >
            <span className="rounded-full bg-primary/10 px-2 py-0.5 text-xs font-semibold text-primary">{badge}</span>
          </button>
        )}
      </div>
    )
  }

  /** 列首的展開鈕（沒有子項目時是同寬的空白，讓框對齊）。The in-row toggle. */
  const toggleButton = (item: TopicOutlineItem, isOpen: boolean) =>
    item.children.length > 0 ? (
      <button
        type="button"
        className="flex shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        style={{ width: TOGGLE_WIDTH_PX }}
        aria-expanded={isOpen}
        aria-label={`${isOpen ? '收起' : '展開'} ${item.node.label ?? item.node.id}`}
        onClick={() => toggle(item.node.id)}
      >
        <OutlineChevron open={isOpen} motion={motion} className="h-4 w-4" />
      </button>
    ) : (
      <span className="shrink-0" style={{ width: TOGGLE_WIDTH_PX }} aria-hidden />
    )

  const root = outline.root
  if (outline.items.length === 0 && !root?.note_id) return <p className="text-muted-foreground">這裡沒有卡片。</p>
  return (
    // data-card-list：卡片頁的「回到清單」靠它找到選取的卡片
    <div className="space-y-1.5" data-card-list>
      {isError && <ErrorNote title="更新失敗，以下為上次載入的主題樹" error={error} />}
      {expandable.length > 0 && (
        <div className="flex justify-end">
          <button
            type="button"
            className="flex min-h-9 items-center gap-1 rounded-md px-2 text-xs text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            onClick={() => changeOpen(allOpen ? new Set() : new Set(expandable))}
          >
            {allOpen ? <ChevronsDownUp className="h-4 w-4" aria-hidden /> : <ChevronsUpDown className="h-4 w-4" aria-hidden />}
            {allOpen ? '全部收起' : '全部展開'}
          </button>
        </div>
      )}
      {root?.note_id && <div className="flex">{rowBox(root, true)}</div>}
      <OutlineTree
        items={outline.items}
        getId={topicNodeId}
        isOpen={(id) => open.has(id)}
        motion={motion}
        listProps={{ className: 'space-y-1.5', 'aria-label': '主題清單' }}
        groupClassName="space-y-1.5 pt-1.5"
        renderItem={(item, state) => (
          <div className="flex items-stretch gap-1" style={{ paddingLeft: state.depth * indentPx }}>
            {toggleButton(item, state.open)}
            {rowBox(item.node)}
          </div>
        )}
      />
    </div>
  )
}
