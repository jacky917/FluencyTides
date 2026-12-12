import { useRef, useState, type FormEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ChevronRight, Plus, Search, SlidersHorizontal } from 'lucide-react'
import { DEFAULT_MOTION, OutlineTree, defineStyle, type OutlineItem, type OutlineMotion } from '@/features/outline'
import { FluencyTidesAPI } from '../../api/client'
import { useDeckStatus } from '../../hooks/useDeckStatus'
import { useRevealSelected } from '../../hooks/useRevealSelected'
import { retryTransient } from '../../lib/apiError'
import { searchableHandlers, selectHandler, type FieldSearchState } from '../../lib/fieldSearch'
import { BROWSE_PAGE_SIZE, browseNoteTypes, topicTreeHandler } from '../../lib/cardBrowse'
import { DEPTH_OPTIONS } from '../../lib/deckScope'
import { cardPreview } from '../../lib/cardFields'
import { relativeDeckPath } from '../../lib/deckTree'
import { TINT_PRESSED_OUTLINE } from '../../lib/interactionStyles'
import type { OutlineStyleId } from '../../lib/outlineStyles'
import { cn } from '../../lib/utils'
import { Button } from '../ui/button'
import { Card, CardContent, CardHeader } from '../ui/card'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '../ui/collapsible'
import { Input } from '../ui/input'
import { Skeleton } from '../ui/skeleton'
import type { CardSummary } from '../../types/api'
import { DeckCrumbs, DeckScopeSelects } from '../shared/DeckScopeBar'
import { ErrorNote } from '../shared/ErrorNote'
import { STICKY_HEADER, panelScrollClass } from '../shared/panelStyles'
import { StudyStatusDot } from '../shared/StudyStatusDot'
import { CardTopicTree } from './CardTopicTree'
import { StackedPicker } from './StackedDeckPicker'
import { FieldSearchPanel } from './FieldSearchPanel'

/** 卡片清單的樣式值（`outline_shared_component` D2）。The card list's style values. */
export interface CardListStyle {
  /** 展開與收起的動畫。The motion. */
  motion: OutlineMotion
  /** 每一層的縮排（px，主題樹時）。The indent per level, for the topic tree. */
  indentPx: number
  /** 列尾畫學習狀態色點。Whether rows show a study status dot. */
  showStatus: boolean
  /**
   * 主題樹的卡片類型（三語卡）沒有搜尋條件時，照主題層級排（`outline_shared_component` D5）。
   * Whether tree handlers without a search are listed as their topic tree.
   */
  topicTree: boolean
}

/** 預設樣式：原本的樣子（平面清單）。The default style: the original flat list. */
export const DEFAULT_CARD_LIST_STYLE: Readonly<CardListStyle> = Object.freeze({
  motion: DEFAULT_MOTION,
  indentPx: 16,
  showStatus: false,
  topicTree: false,
})

/** 「卡片」樣式：學習狀態色點，三語牌組照主題層級排（`outline_shared_component` D5、D8）。The cards style. */
export const CARDS_CARD_LIST_STYLE: Readonly<CardListStyle> = defineStyle(DEFAULT_CARD_LIST_STYLE, {
  showStatus: true,
  topicTree: true,
})

/** 每個大綱樣式代號對應的卡片清單樣式（新增代號時編譯器會要求補上）。The card list style of each style id. */
export const CARD_LIST_STYLES: Readonly<Record<OutlineStyleId, Readonly<CardListStyle>>> = Object.freeze({
  default: DEFAULT_CARD_LIST_STYLE,
  cards: CARDS_CARD_LIST_STYLE,
})

/** 清單的一項（共用大綱的項目）。A card list item of the shared outline. */
type CardItem = OutlineItem<CardSummary>

/** 卡片的 id（給共用大綱用）。A card's id. */
const cardItemId = (card: CardSummary): string => String(card.card_id)

/** 「全部卡片類型」在選單裡的值。The value of "all card types". */
const ALL_CARD_TYPES = ''

/** {@link CardListPanel} 的 props。Props of {@link CardListPanel}. */
interface CardListPanelProps {
  /** 面板自己捲動（標題列固定）。The panel scrolls itself, with a sticky header. */
  scrollable: boolean
  /** 搜尋框中還沒送出的文字（由呼叫端保存）。The unsubmitted search text. */
  draft: string
  onDraft: (draft: string) => void
  /**
   * 欄位搜尋的狀態（由呼叫端保存）；`handler` 也是條件列選的卡片類型（null＝全部卡片類型）。
   * The field-search state; its handler is also the card type chosen in the scope bar.
   */
  fieldSearch: FieldSearchState
  onFieldSearch: (state: FieldSearchState) => void
  /** 條件列選的筆記類型；null 為全部。The chosen note type, or null for all. */
  noteType: string | null
  onNoteType: (noteType: string | null) => void
  /** 包含幾層牌組（1＝牌組本身，0＝全部子牌組）。Deck levels, 0 meaning all. */
  depth: number
  onDepth: (depth: number) => void
  deck: string | null
  /** 點麵包屑回到上層牌組（null＝全部牌組）。Goes to another deck from the breadcrumb. */
  onDeck: (deck: string | null) => void
  search: string
  page: number
  selectedCardId: number | null
  onSearch: (q: string) => void
  onPage: (page: number) => void
  onSelect: (cardId: number) => void
  /** 右欄是否正在顯示建卡表單（「＋」顯示為按下）。Whether the create form is open. */
  creating: boolean
  /** 按「＋」：打開或關閉建卡表單。Toggles the create form. */
  onToggleCreate: () => void
  /** 樣式值；省略為原本的樣子。The style values. */
  style?: Readonly<CardListStyle>
}

/**
 * 卡片清單面板（`docs/wip/cards_page_revamp_FEAT_2026-11-23.md` D5）。標題區由上到下：麵包屑與「＋」建卡按鈕
 * → 牌組條件列（卡片類型、筆記類型、層數，與知識圖譜共用）→ 欄位搜尋（卡片類型開放時）→ Anki 語法 → 張數。
 * 疊成一欄（手機，`scrollable` 為 false）時拆成兩個區塊：篩選條件收成一列（和牌組選擇一樣，點開才展開，送出
 * 搜尋後收起），清單與「＋」、張數是另一個區塊（牌組已顯示在牌組區塊，不再放麵包屑）。
 * 清單每張顯示完整文字，放不下兩行時才由 CSS 截斷；「＋」在右欄打開建卡表單
 * （`docs/archive/card_list_create_FEAT_2026-10-30.md` D6）。
 * 「卡片」樣式（`style`，`outline_shared_component` D5、D8）列尾畫學習狀態；三語牌組沒有搜尋條件時改用
 * {@link CardTopicTree} 照主題層級排，主題樹讀不到時可改看平面清單。
 * The card list panel with the shared scope bar, field search, Anki search and paging; the cards style adds
 * study status dots and lists tree handlers as their topic tree.
 * @returns 面板 JSX。Panel JSX.
 */
export function CardListPanel({
  scrollable,
  draft,
  onDraft,
  fieldSearch,
  onFieldSearch,
  noteType,
  onNoteType,
  depth,
  onDepth,
  deck,
  onDeck,
  search,
  page,
  selectedCardId,
  onSearch,
  onPage,
  onSelect,
  creating,
  onToggleCreate,
  style = DEFAULT_CARD_LIST_STYLE,
}: CardListPanelProps) {
  // 卡片類型的選項；讀不到時只有「全部卡片類型」
  const { data: handlers, isError: handlersFailed } = useQuery({
    queryKey: ['handlers'],
    queryFn: FluencyTidesAPI.listHandlers,
    retry: retryTransient,
  })
  const cardTypes = (handlers ?? []).filter((h) => h.note_types.length > 0)
  // 記住的卡片類型已經不存在時，當成「全部卡片類型」
  const cardType = cardTypes.find((h) => h.name === fieldSearch.handler)
  const noteTypes = browseNoteTypes(cardType?.note_types, noteType)
  const searchable = searchableHandlers(handlers).find((h) => h.name === cardType?.name)
  // 卡片樣式下，主題樹的卡片類型沒有搜尋條件時照主題層級排（層數設定不適用：樹一次列出全部、在列內展開）。
  // 主題樹讀不到時使用者可以改看平面清單：記下是哪個範圍，換牌組或卡片類型後再試主題樹
  const treeCandidate = topicTreeHandler(style.topicTree, search, cardType)
  const treeKey = `${treeCandidate}|${deck ?? ''}|${noteTypes?.join(',') ?? ''}`
  const [flatFallback, setFlatFallback] = useState<string | null>(null)
  const treeHandler = flatFallback === treeKey ? null : treeCandidate

  const { data, isPending, isError, error, isFetching } = useQuery({
    queryKey: ['cards', deck, search, page, noteTypes ?? null, depth],
    queryFn: () =>
      FluencyTidesAPI.browseCards({ deck: deck ?? undefined, q: search, page, pageSize: BROWSE_PAGE_SIZE, noteTypes, depth }),
    placeholderData: (previous) => previous,
    // 記住了卡片類型時，等卡片類型讀到（或讀取失敗）才查，免得先閃一次沒篩的清單；照主題樹排時不查平面清單
    enabled: (!fieldSearch.handler || handlers !== undefined || handlersFailed) && treeHandler === null,
    // 搜尋語法錯誤（400）重試也沒用；只在連線中斷或 5xx 時重試一次
    retry: retryTransient,
  })
  const deckMissing = useDeckStatus(deck) === 'missing'
  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1
  // 用欄位搜尋時 Anki 語法收起來（展開可看、可改組好的查詢）；有語句時預設展開，看得到目前套用的條件
  const [syntaxOpen, setSyntaxOpen] = useState(() => search !== '')
  // 回到頁面時，把選取的卡片捲到看得到的地方
  const panelRef = useRef<HTMLDivElement>(null)
  useRevealSelected(panelRef, data !== undefined, scrollable)

  // 疊成一欄（手機）時篩選條件收成一列（和牌組一樣），送出搜尋後收起，清單在第一個畫面就看得到
  const [filtersOpen, setFiltersOpen] = useState(false)
  const runSearch = (query: string) => {
    onSearch(query)
    if (!scrollable) setFiltersOpen(false)
  }
  const submit = (event: FormEvent) => {
    event.preventDefault()
    runSearch(draft.trim())
  }
  // 換條件回到第 1 頁；換卡片類型時欄位條件與筆記類型清空（欄位不同）
  const chooseCardType = (value: string) => {
    onFieldSearch(selectHandler(value === ALL_CARD_TYPES ? null : value))
    onNoteType(null)
    onPage(1)
  }

  // 觸控時輸入框 16px 字（iOS Safari 聚焦小於 16px 的輸入框會放大整頁），按鈕跟著加高
  const ankiSearch = (
    <form onSubmit={submit} className="flex gap-2">
      <Input
        value={draft}
        onChange={(e) => onDraft(e.target.value)}
        placeholder="Anki 搜尋，例如 note:Speaking_Coach_Dark"
        aria-label="Anki 搜尋"
        className="pointer-coarse:text-base"
      />
      <Button type="submit" size="icon" variant="outline" className="shrink-0" aria-label="搜尋">
        <Search className="h-4 w-4" />
      </Button>
    </form>
  )

  const createButton = (
    <Button
      type="button"
      size="icon"
      variant="outline"
      // 建卡畫面開著時（aria-pressed）是淡藍底，和牌組樹的新增按鈕一致
      className={cn('h-8 w-8 shrink-0', TINT_PRESSED_OUTLINE)}
      aria-pressed={creating}
      // 名稱固定，開關狀態由 aria-pressed 表達；提示文字說明再按一次會關閉
      aria-label="在這個牌組建立卡片"
      title={creating ? '在這個牌組建立卡片（再按一次關閉）' : '在這個牌組建立卡片'}
      onClick={onToggleCreate}
    >
      <Plus className="h-4 w-4" />
    </Button>
  )
  const crumbsRow = (
    // 牌組名很長時換行，「＋」固定在右上角不被擠掉
    <div className="flex items-start justify-between gap-2">
      <DeckCrumbs deck={deck} onDeck={onDeck} missing={deckMissing} className="pt-1.5" />
      {createButton}
    </div>
  )
  const filterControls = (
    <>
      {/* 手機上排成兩欄、填滿寬度（單數個時最後一個佔滿一列）；電腦上照內容寬度排成一列 */}
      <div
        className={cn(
          scrollable
            ? 'flex flex-wrap items-center gap-2'
            : 'grid grid-cols-2 gap-2 [&>select]:w-full [&>select:last-child:nth-child(odd)]:col-span-2',
        )}
        role="group"
        aria-label="篩選條件"
      >
        <DeckScopeSelects
          cardTypes={[
            { value: ALL_CARD_TYPES, label: '全部卡片類型' },
            ...cardTypes.map((h) => ({ value: h.name, label: h.title })),
          ]}
          cardType={cardType?.name ?? ALL_CARD_TYPES}
          onCardType={chooseCardType}
          noteTypes={cardType?.note_types ?? []}
          noteType={noteType && cardType?.note_types.includes(noteType) ? noteType : null}
          onNoteType={(value) => {
            onNoteType(value)
            onPage(1)
          }}
          depth={depth}
          onDepth={(value) => {
            onDepth(value)
            onPage(1)
          }}
        />
      </div>

      {searchable && (
        <FieldSearchPanel
          handler={searchable}
          state={fieldSearch}
          onChange={onFieldSearch}
          onQuery={(query) => {
            onDraft(query)
            runSearch(query)
          }}
        />
      )}

      {/* 用欄位搜尋時 Anki 語法收起來、可展開（有動畫）；沒用時直接顯示 */}
      {searchable ? (
        <Collapsible open={syntaxOpen} onOpenChange={setSyntaxOpen}>
          <CollapsibleTrigger className="group flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground pointer-coarse:py-1.5">
            <ChevronRight className="h-3.5 w-3.5 transition-transform group-data-[state=open]:rotate-90 motion-reduce:transition-none" />
            進階：Anki 語法
          </CollapsibleTrigger>
          {/* 內距讓輸入框的焦點框不被收合動畫的 overflow 裁掉 */}
          <CollapsibleContent className="motion-reduce:animate-none">
            <div className="p-0.5 pt-2">{ankiSearch}</div>
          </CollapsibleContent>
        </Collapsible>
      ) : (
        ankiSearch
      )}

    </>
  )
  const countLine = (
    <>
      {data && treeHandler === null && (
        <p className="text-xs text-muted-foreground">
          共 {data.total} 張{isFetching && '，更新中…'}
        </p>
      )}
    </>
  )
  const listBody = (
    <>
      {treeHandler !== null ? (
        <CardTopicTree
          key={treeKey}
          handler={treeHandler}
          deck={deck}
          noteType={noteType && cardType?.note_types.includes(noteType) ? noteType : null}
          selectedCardId={selectedCardId}
          onSelect={onSelect}
          onDeck={onDeck}
          motion={style.motion}
          indentPx={style.indentPx}
          onFallback={() => setFlatFallback(treeKey)}
        />
      ) : isPending ? (
        <div className="space-y-2">
          {[0, 1, 2, 3].map((index) => (
            <Skeleton key={index} className="h-12 w-full" />
          ))}
        </div>
      ) : isError && !data ? (
        <ErrorNote title="無法載入卡片" error={error} />
      ) : data && data.cards.length === 0 && data.total > 0 ? (
        <p className="text-muted-foreground">
          第 {page} 頁超出範圍（共 {pages} 頁）。
          <Button variant="link" className="h-auto p-0 pl-1" onClick={() => onPage(pages)}>
            到最後一頁
          </Button>
        </p>
      ) : data && data.cards.length === 0 ? (
        <p className="text-muted-foreground">這裡沒有卡片。</p>
      ) : (
        <>
          {isError && <ErrorNote title="更新失敗，以下為上次載入的清單" error={error} />}
          <OutlineTree<CardSummary>
            items={(data?.cards ?? []).map((card): CardItem => ({ node: card, children: [] }))}
            getId={cardItemId}
            isOpen={() => false}
            motion={style.motion}
            listProps={{ className: 'space-y-1', 'data-card-list': true }}
            renderItem={({ node: card }) => {
              const subDeck = relativeDeckPath(card.deck_name, deck)
              const preview = cardPreview(card.fields)
              const text = (
                <>
                  {/* 完整文字，放不下兩行時才由 CSS 截斷；滑鼠移上去看全文 */}
                  <span className="line-clamp-2 font-medium [overflow-wrap:anywhere]" title={preview || undefined}>
                    {preview || '（沒有文字欄位）'}
                  </span>
                  <span className="block truncate text-xs text-muted-foreground">
                    {card.model_name}
                    {subDeck && ` · ${subDeck}`}
                  </span>
                </>
              )
              return (
                <button
                  type="button"
                  aria-current={selectedCardId === card.card_id || undefined}
                  onClick={() => onSelect(card.card_id)}
                  className={cn(
                    'w-full rounded-md border px-3 py-2 text-left transition-colors',
                    selectedCardId === card.card_id ? 'border-primary bg-primary/5' : 'hover:bg-accent',
                    style.showStatus && 'flex items-center gap-2 rounded-lg',
                  )}
                >
                  {style.showStatus ? (
                    <>
                      <span className="min-w-0 flex-1">{text}</span>
                      <StudyStatusDot status={card.status} />
                    </>
                  ) : (
                    text
                  )}
                </button>
              )
            }}
          />
          {pages > 1 && (
            <div className="flex items-center justify-between pt-2">
              <Button size="sm" variant="outline" disabled={page <= 1} onClick={() => onPage(page - 1)}>
                上一頁
              </Button>
              <span className="text-xs text-muted-foreground">
                {page} / {pages}
              </span>
              <Button size="sm" variant="outline" disabled={page >= pages} onClick={() => onPage(page + 1)}>
                下一頁
              </Button>
            </div>
          )}
        </>
      )}
    </>
  )
  // 收起時顯示的目前條件
  const filterSummary = [
    cardType?.title ?? '全部卡片類型',
    noteType && cardType?.note_types.includes(noteType) ? noteType : null,
    DEPTH_OPTIONS.find((option) => option.value === depth)?.label ?? null,
    search ? `「${search}」` : null,
  ]
    .filter(Boolean)
    .join(' · ')

  if (!scrollable) {
    // 疊成一欄（手機）：篩選條件是一個收成一列的區塊，清單是另一個區塊
    return (
      <div className="space-y-4">
        <StackedPicker
          icon={<SlidersHorizontal />}
          label="篩選"
          value={filterSummary}
          open={filtersOpen}
          onOpen={setFiltersOpen}
        >
          <Card>
            <CardContent className="space-y-3 p-4">{filterControls}</CardContent>
          </Card>
        </StackedPicker>
        {/* data-card-list-panel／data-card-list：卡片頁的「回到清單」靠它們找到清單與選取的卡片 */}
        <Card ref={panelRef} data-card-list-panel>
          {/* 牌組已經顯示在上面的牌組區塊，這裡不放麵包屑：只有張數與「＋」 */}
          <CardHeader className="flex-row items-center justify-between gap-2 space-y-0 pb-2">
            <div className="min-w-0 space-y-1">
              {deckMissing && <p className="text-sm text-destructive">這個牌組已不存在，請重新選擇</p>}
              {countLine}
            </div>
            {createButton}
          </CardHeader>
          <CardContent className="space-y-2 text-sm">{listBody}</CardContent>
        </Card>
      </div>
    )
  }

  return (
    // data-card-list-panel／data-card-list：卡片頁的「回到清單」靠它們找到清單與選取的卡片
    <Card ref={panelRef} className={panelScrollClass(scrollable)} data-card-list-panel>
      <CardHeader className={cn('space-y-3 pb-2', scrollable && STICKY_HEADER)}>
        {crumbsRow}
        {filterControls}
        {countLine}
      </CardHeader>
      <CardContent className="space-y-2 text-sm">{listBody}</CardContent>
    </Card>
  )
}
