import { useEffect, useId, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import * as CollapsiblePrimitive from '@radix-ui/react-collapsible'
import { useIsMutating, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowLeft,
  Check,
  ChevronRight,
  Folder,
  FolderCheck,
  FolderPlus,
  FolderTree,
  Layers,
  Loader2,
  Plus,
  RefreshCw,
  X,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  DEFAULT_MOTION,
  OutlineChevron,
  OutlineTree,
  defineStyle,
  type OutlineItem,
  type OutlineMotion,
} from '@/features/outline'
import { FluencyTidesAPI } from '../../api/client'
import { useDeckTreeLook } from '../../hooks/useDeckTreeLook'
import { useRevealSelected } from '../../hooks/useRevealSelected'
import { describeApiError, failureTitle, isBackendError } from '../../lib/apiError'
import {
  buildDeckTree,
  deckAncestors,
  deckCreateErrorPlacement,
  joinDeckName,
  validateDeckName,
  type DeckNode,
} from '../../lib/deckTree'
import { FIELD_ERROR, TINT_HOVER, TINT_PRESSED } from '../../lib/interactionStyles'
import { parentDeck, tileLevelFor, type DeckTreeLook } from '../../lib/deckTreeLooks'
import type { OutlineDevice, OutlineStyleId } from '../../lib/outlineStyles'
import { cn } from '../../lib/utils'
import type { CreateDeckResponse } from '../../types/api'
import { Button } from '../ui/button'
import { Input } from '../ui/input'
import { Skeleton } from '../ui/skeleton'
import { ErrorNote } from './ErrorNote'
import { Panel } from './Panel'

/**
 * 與 AnkiWeb 同步可能帶回別處的新卡片與標籤，牌組以外這些來自 Anki 的清單也要重抓（在背景，不等）。
 * Other Anki-backed queries refetched in the background after a sync.
 */
const OTHER_SYNCED_KEYS = [['cards'], ['card-view'], ['tags'], ['graph']]

/** 新增牌組的 mutation key：面板用它知道有沒有牌組正在建立。The key of the create-deck mutation. */
const CREATE_DECK_KEY = ['create-deck']

/** 牌組樹的樣式值（`outline_shared_component` D2）。The deck tree's style values. */
export interface DeckTreeStyle {
  /** 展開與收起的動畫。The motion. */
  motion: OutlineMotion
  /** 每一層的縮排（px）。Indentation per level. */
  indentPx: number
  /** 列尾顯示子牌組數。Whether rows show their number of child decks. */
  showChildCount: boolean
}

/** 預設樣式：原本的樣子。The default style: the original look. */
export const DEFAULT_DECK_TREE_STYLE: Readonly<DeckTreeStyle> = Object.freeze({
  motion: DEFAULT_MOTION,
  indentPx: 12,
  showChildCount: false,
})

/** 「卡片」樣式：縮排大一點，列尾有子牌組數（`outline_shared_component` D8）。The cards style. */
export const CARDS_DECK_TREE_STYLE: Readonly<DeckTreeStyle> = defineStyle(DEFAULT_DECK_TREE_STYLE, {
  indentPx: 16,
  showChildCount: true,
})

/** 每個大綱樣式代號對應的牌組樹樣式（新增代號時編譯器會要求補上）。The deck tree style of each style id. */
export const DECK_TREE_STYLES: Readonly<Record<OutlineStyleId, Readonly<DeckTreeStyle>>> = Object.freeze({
  default: DEFAULT_DECK_TREE_STYLE,
  cards: CARDS_DECK_TREE_STYLE,
})

/**
 * 選取的牌組：淡藍底、淡藍字、加粗，左緣一條淡藍線（實色的 `bg-primary` 在暗色主題是整塊白，太刺眼）。
 * The selected deck: a light blue tint with a bar on the left, instead of solid primary.
 */
const ROW_SELECTED = 'bg-tint font-medium text-tint-foreground shadow-[inset_3px_0_0_var(--color-tint-foreground)]'

/**
 * 「分組清單」「樹狀連接線」「緊湊清單」的列：整列是一個可以上底色的區塊（縮排放在列裡面，選取的底色才橫跨整列），
 * 名稱按鈕本身不上底色。見 `lib/deckTreeLooks.ts`。
 * Rows of the grouped, tree-line and compact looks; the whole row carries the colours.
 */
const LOOK_ROW: Partial<Record<DeckTreeLook, { row: string; selected: string }>> = {
  groups: { row: 'min-h-11 pr-1 hover:bg-accent', selected: 'bg-tint text-tint-foreground hover:bg-tint' },
  lines: { row: 'relative rounded-md pr-1 hover:bg-accent', selected: 'bg-tint text-tint-foreground hover:bg-tint' },
  compact: { row: 'rounded-lg pr-1 hover:bg-accent', selected: 'bg-blue-600 text-white hover:bg-blue-600' },
}

/** 「分組清單」每個最上層牌組的群組框。The group frame of the grouped look. */
const GROUP_BOX = 'overflow-hidden rounded-xl border bg-muted/30'

/** 「樹狀連接線」每一層往右縮的距離（px），連接線畫在這段空間裡。The indent of the tree-line look. */
const LINES_INDENT_PX = 26

/** 有資料夾圖示的外觀。Looks that draw a folder icon. */
const hasFolderIcon = (look: DeckTreeLook) => look === 'lines' || look === 'compact'

/** 牌組樹的一項（共用大綱的項目）。A deck tree item of the shared outline. */
type DeckItem = OutlineItem<DeckNode>

/** 牌組樹轉成共用大綱的項目。Converts the deck tree into outline items. */
const toItems = (nodes: DeckNode[]): DeckItem[] => nodes.map((node) => ({ node, children: toItems(node.children) }))

/** 牌組節點的 id（完整名稱）。A deck node's id, its full name. */
const deckId = (node: DeckNode): string => node.fullName

/*
 * 尺寸看輸入裝置（`pointer-coarse`，手機、平板，與卡片頁的欄位搜尋相同）：觸控時每一列與列上的按鈕都是
 * 40px 高、好點，文字 16px（iOS Safari 在小於 16px 的輸入框聚焦時會放大整頁）；滑鼠時維持緊湊。
 * Sizes follow the pointer: touch gets 40px rows and buttons, and 16px input text.
 */

/**
 * 展開箭頭的寬度；沒有子牌組的節點、新增牌組的輸入列留同樣寬的空位，名稱才對齊。滑鼠時 32px、觸控時
 * 44px 寬，高度是整列（見 {@link DeckRow}），箭頭不會貼在最左邊、比較好點。
 * The width of the expand chevron, also used by the spacers that keep names aligned; 32px, or 44px on touch.
 */
const CHEVRON_SLOT = 'inline-block w-8 shrink-0 pointer-coarse:w-11'

/** 手機上每一層的縮排（px），比電腦小，長名稱多一點空間。Indentation per level on phones. */
const PHONE_INDENT_PX = 10

/** 分類節點（Anki 裡沒有這個牌組）的說明。The explanation of a category node. */
const CATEGORY_HINT = 'Anki 裡沒有這個牌組，只是分類'

/** 小圖示按鈕的共用樣式：電腦 28px、觸控 40px 見方。Small icon buttons: 28px, or 40px on touch. */
const ICON_BUTTON =
  'h-7 w-7 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-accent-foreground ' +
  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50 ' +
  'pointer-coarse:h-10 pointer-coarse:w-10'

/**
 * 節點旁的按鈕（新增子牌組、建立這一層）：電腦上滑過、聚焦到那一列，或那一列是選取的牌組時才出現，
 * 不佔平常的寬度；手機寬度與觸控裝置沒有「滑過」，一直顯示。左邊留一點間隔，和牌組名稱分開，不會
 * 按到旁邊的名稱（在手機上那會選取牌組、收起牌組樹）。滑過與輸入列開著（`aria-pressed`）時是淡藍底
 * （`TINT_PRESSED`）；選取的牌組也是淡藍底，另有左緣的線與加粗字。
 * Row buttons: shown on hover, focus or for the selected deck; always shown on narrow
 * or touch screens. A small gap keeps them apart from the deck name; hover and the
 * pressed state (input row open) use the light blue tint; the selection adds a left bar.
 */
const ROW_BUTTON = cn(ICON_BUTTON, 'ml-1 hidden group-hover:flex group-focus-within:flex max-md:flex pointer-coarse:flex', TINT_PRESSED)

/**
 * 手機上的節點按鈕：只在選取的牌組（或輸入列開著的那列）出現，其他列把寬度留給名稱。要在別的牌組底下
 * 新增時先選它。Row buttons on phones: only on the selected row, leaving the width to names.
 */
const PHONE_ROW_BUTTON = cn(ICON_BUTTON, 'ml-1 hidden', TINT_PRESSED)

/**
 * 新增牌組輸入列的展開與收起（`index.css` 的 `deck-input-in`／`deck-input-out`）：展開時長高到稍微超過
 * 一列再回彈，收起時縮回去；系統設定減少動態效果時不播。
 * The input row grows with a small overshoot when it opens and shrinks back when it closes.
 */
const INPUT_REVEAL =
  'data-[state=open]:animate-deck-input-in data-[state=closed]:animate-deck-input-out motion-reduce:animate-none'

/**
 * 新增牌組的輸入列開在哪裡（deck_create 計畫書 §6）；同一時間只有一列。
 * Where the new-deck input row is open; at most one at a time.
 *
 * - `top`：標題列的「＋」，新增最上層牌組；輸入列在「全部牌組」下方。
 * - `child`：節點的「＋」，在 `parent`（完整名稱）底下新增；輸入列在它的子層最前面。
 * - `self`：分類節點的「建立這一層」，補建 `node`（完整名稱）自己；輸入列在節點正下方，預填它這一層的名稱。
 */
type AddingTarget = { kind: 'top' } | { kind: 'child'; parent: string } | { kind: 'self'; node: string }

/**
 * 牌組樹面板（Anki 牌組名以 `::` 分層，可展開），Cards、Graph 兩頁共用。展開狀態由
 * 呼叫端保存（各頁分開記）：版面模式改變時面板會重新掛載，狀態才不會遺失。
 *
 * 也在這裡新增牌組（deck_create 計畫書）：標題列的「＋」新增最上層牌組，節點的「＋」新增子牌組；
 * Anki 裡不存在的中間節點（分類節點）以淡色斜體顯示，可以按「建立這一層」補建。
 *
 * The deck tree panel shared by the card and graph pages; the expansion state is owned
 * by the caller. Decks are created here too: the header "+" adds a top-level
 * deck, a node's "+" adds a child, and a category node can be created in place.
 * @param props.scrollable - 面板自己捲動（標題列固定）。The panel scrolls itself.
 * @param props.device - 目前算手機還是電腦（選用哪一邊的外觀）。The device, for the look setting.
 * @param props.toggled - 使用者手動展開或收合過的節點。Nodes the user toggled by hand.
 * @param props.selected - 目前選取的牌組；null 為全部。The selected deck.
 * @param props.onSelect - 選取牌組。Selects a deck.
 * @returns 面板 JSX。Panel JSX.
 */
export function DeckTreePanel({
  scrollable,
  device,
  toggled,
  onToggled,
  selected,
  onSelect,
  style = DEFAULT_DECK_TREE_STYLE,
}: {
  scrollable: boolean
  device: OutlineDevice
  toggled: Record<string, boolean>
  onToggled: (update: (prev: Record<string, boolean>) => Record<string, boolean>) => void
  selected: string | null
  onSelect: (deck: string | null) => void
  /** 樣式值；省略為原本的樣子。The style values. */
  style?: Readonly<DeckTreeStyle>
}) {
  const { data, isPending, isError, error, isFetching } = useQuery({
    queryKey: ['decks'],
    queryFn: FluencyTidesAPI.listDecks,
  })
  const queryClient = useQueryClient()
  // 重新整理：先讓 Anki 與 AnkiWeb 同步（例如手機上新增的牌組），不論成敗都再重抓牌組；
  // 同步失敗時清單仍是本機收藏的內容，另以 toast 說明。mutationFn 等同步與牌組重抓都完成才結束，
  // 圖示轉到那時才停。
  const refresh = useMutation({
    mutationFn: async () => {
      let syncError: unknown = null
      try {
        await FluencyTidesAPI.syncAnki()
      } catch (err) {
        syncError = err
      }
      for (const queryKey of OTHER_SYNCED_KEYS) queryClient.invalidateQueries({ queryKey })
      await queryClient.invalidateQueries({ queryKey: ['decks'] })
      if (syncError) throw syncError
    },
    onError: (err) => {
      if (!isBackendError(err)) console.error('[DeckTreePanel] 與 AnkiWeb 同步失敗', err)
      toast.error('與 AnkiWeb 同步失敗', { description: `${describeApiError(err).message}（牌組為本機 Anki 的內容）` })
    },
  })
  const busy = refresh.isPending || isFetching
  const items = useMemo(() => toItems(buildDeckTree((data ?? []).map((item) => item.deck_name))), [data])
  // 使用者手動切換過的節點以手動為準；沒動過的，目前選取牌組的上層預設展開
  const ancestors = useMemo(() => new Set(selected ? deckAncestors(selected).slice(0, -1) : []), [selected])
  const isOpen = (fullName: string) => toggled[fullName] ?? ancestors.has(fullName)
  // 回到頁面時，把選取的牌組捲到看得到的地方
  const panelRef = useRef<HTMLDivElement>(null)
  useRevealSelected(panelRef, data !== undefined, scrollable)

  // 外觀（偏好設定，手機與電腦分開）
  const look = useDeckTreeLook().looks[device]
  // 手機：縮排小一點、節點按鈕只在選取的那列、面板裡的左右留白窄一點，長名稱多一點空間
  const phone = device === 'mobile'
  const rowStyle = phone ? { ...style, indentPx: PHONE_INDENT_PX } : style
  // 「一層一層進入」目前顯示的那一層：從選取的牌組所在的那一層開始，從別處換了選取時跟著換過去
  const [tileLevel, setTileLevel] = useState<string | null>(() => parentDeck(selected))
  useEffect(() => {
    setTileLevel((level) => tileLevelFor(level, selected))
  }, [selected])

  const [adding, setAdding] = useState<AddingTarget | null>(null)
  // 有牌組正在建立時鎖住所有「＋」：換到別的輸入列會把建立中的那一列卸載，它的結果（成功後要選取、
  // 失敗的訊息）就沒有地方顯示了
  const creating = useIsMutating({ mutationKey: CREATE_DECK_KEY }) > 0
  // 建好後：展開上層、選取新牌組、提示
  const handleCreated = (result: CreateDeckResponse, listReloaded: boolean) => {
    setAdding(null)
    const parents = deckAncestors(result.deck_name).slice(0, -1)
    if (parents.length > 0) {
      onToggled((prev) => ({ ...prev, ...Object.fromEntries(parents.map((name) => [name, true])) }))
    }
    onSelect(result.deck_name)
    toast.success(`已建立牌組「${result.deck_name}」`)
    if (result.sync_warning) toast.warning(result.sync_warning)
    // 清單沒重抓成功：樹上還看不到新牌組，建卡畫面也會以為它不存在，要講清楚不是沒建成
    if (!listReloaded) toast.warning('牌組清單重新載入失敗，畫面上還看不到新牌組；請按牌組旁的重新整理。')
  }

  return (
    <Panel
      ref={panelRef}
      scrollable={scrollable}
      // 面板夠寬時「新增」按鈕帶文字（container query 看面板自己的寬度：電腦上牌組欄可以拖得很窄）
      className="@container"
      title={
        <>
          <FolderTree className="h-4 w-4" />
          牌組
        </>
      }
      actions={
        <div className="flex items-center gap-1">
          <Button
            variant="ghost"
            // 輸入列開著時（aria-pressed）和列上的新增按鈕一樣是淡藍底
            className={cn('h-10 min-w-10 gap-1.5 px-2.5', TINT_PRESSED)}
            // 「一層一層進入」時新增在目前這一層
            onClick={() =>
              setAdding(look === 'tiles' && tileLevel !== null ? { kind: 'child', parent: tileLevel } : { kind: 'top' })
            }
            disabled={data === undefined || creating}
            aria-label={look === 'tiles' && tileLevel !== null ? `在「${tileLevel}」底下新增牌組` : '新增最上層牌組'}
            aria-pressed={adding?.kind === 'top' || (look === 'tiles' && adding?.kind === 'child')}
            title={look === 'tiles' && tileLevel !== null ? '在這一層新增牌組' : '新增最上層牌組'}
          >
            <Plus className="h-4 w-4" />
            <span className="hidden @[15rem]:inline">新增</span>
          </Button>
          <Button
            variant="ghost"
            size="icon"
            className={TINT_HOVER}
            onClick={() => refresh.mutate()}
            disabled={busy}
            aria-label={refresh.isPending ? '正在與 AnkiWeb 同步' : '與 AnkiWeb 同步並重新整理牌組'}
            title="與 AnkiWeb 同步並重新整理牌組"
          >
            <RefreshCw className={cn('h-4 w-4', busy && 'animate-spin')} />
          </Button>
        </div>
      }
      // 手機上左右留白對齊上面收起來的「牌組」那一列裡的圖示與文字（`StackedPicker` 的 px-4；面板外面多了
      // 2px 的內距，這裡少 2px），標題列與牌組也對齊
      headerClassName={cn(phone && 'px-3.5')}
      contentClassName={cn('text-sm', phone && 'px-3.5')}
    >
      {isPending ? (
        <div className="space-y-2">
          <Skeleton className="h-5 w-full" />
          <Skeleton className="h-5 w-3/4" />
          <Skeleton className="h-5 w-2/3" />
        </div>
      ) : isError ? (
        <ErrorNote title="無法載入牌組" error={error} />
      ) : look === 'tiles' ? (
        <DeckTiles
          roots={items}
          level={tileLevel}
          onLevel={(level) => {
            setTileLevel(level)
            setAdding(null)
          }}
          selected={selected}
          onSelect={onSelect}
          adding={adding}
          onAdding={setAdding}
          onCreated={handleCreated}
        />
      ) : (
        <OutlineTree
          items={items}
          getId={deckId}
          // 正在某個節點底下新增時，被收合的子牌組也展開，看得到新牌組會排在哪裡
          isOpen={(fullName) => isOpen(fullName) || (adding?.kind === 'child' && adding.parent === fullName)}
          motion={style.motion}
          listProps={{ role: 'tree', 'aria-label': '牌組', className: cn(look === 'groups' && 'space-y-2') }}
          groupRole="group"
          // 連接線：子牌組那一層往右縮，左邊的直線從上層的箭頭正下方往下畫
          groupClassName={cn(look === 'lines' && 'ml-4 border-l border-slate-400/40 pl-2.5')}
          leading={
            <>
              <li
                role="treeitem"
                aria-selected={selected === null}
                className={cn(look === 'groups' && GROUP_BOX)}
              >
                <AllDecksRow look={look} active={selected === null} onSelect={() => onSelect(null)} />
              </li>
              <li role="none">
                <InputReveal open={adding?.kind === 'top'}>
                  <DeckNameInput
                    depth={0}
                    indentPx={rowStyle.indentPx}
                    parent={null}
                    initial=""
                    onCreated={handleCreated}
                    onCancel={() => setAdding(null)}
                  />
                </InputReveal>
              </li>
            </>
          }
          itemProps={(item, state) => ({
            role: 'treeitem',
            'aria-selected': selected === item.node.fullName,
            'aria-expanded': state.hasChildren ? state.open : undefined,
            // 分組清單：每個最上層牌組連同它的子牌組是一個群組框
            className: cn(look === 'groups' && state.depth === 0 && GROUP_BOX),
          })}
          renderItem={(item, state) => (
            <DeckRow
              node={item.node}
              depth={state.depth}
              hasChildren={state.hasChildren}
              open={state.open}
              style={rowStyle}
              look={look}
              phone={phone}
              selected={selected}
              onToggle={(name, open) => onToggled((prev) => ({ ...prev, [name]: open }))}
              onSelect={onSelect}
              adding={adding}
              locked={creating}
              onAdding={setAdding}
              onCreated={handleCreated}
            />
          )}
        />
      )}
    </Panel>
  )
}

/** {@link DeckRow} 的 props。Props of {@link DeckRow}. */
interface DeckRowProps {
  node: DeckNode
  depth: number
  /** 有子牌組。Whether it has child decks. */
  hasChildren: boolean
  /** 子牌組展開著。Whether its children are shown. */
  open: boolean
  style: Readonly<DeckTreeStyle>
  /** 外觀（`lib/deckTreeLooks.ts`；「一層一層進入」不用這個元件）。The look. */
  look: Exclude<DeckTreeLook, 'tiles'>
  /** 手機上：節點按鈕只在選取的那列、子牌組數不畫底色。On phones: buttons only on the selected row. */
  phone: boolean
  selected: string | null
  onToggle: (fullName: string, open: boolean) => void
  onSelect: (deck: string) => void
  /** 目前開著的新增輸入列。The open input row, if any. */
  adding: AddingTarget | null
  /** 有牌組正在建立：不能再開別的輸入列。A deck is being created; no other row may open. */
  locked: boolean
  /** 打開或關掉輸入列。Opens or closes the input row. */
  onAdding: (next: AddingTarget | null) => void
  /** 牌組建好了；`listReloaded` 是牌組清單有沒有重抓成功。A deck was created. */
  onCreated: (result: CreateDeckResponse, listReloaded: boolean) => void
}

/**
 * 牌組樹一個節點的列（子牌組由共用大綱的展開區塊畫，有高度動畫）。節點旁有「＋」新增子牌組；
 * 分類節點（Anki 裡沒有這個牌組）另有「建立這一層」。兩種輸入列放在列的正下方、子牌組之前。
 * One deck tree node's row; children are drawn by the shared outline's expand region.
 * A "+" adds a child deck, and a category node can be created in place.
 * @returns 列 JSX。Row JSX.
 */
function DeckRow({
  node,
  depth,
  hasChildren,
  open,
  style,
  look,
  phone,
  selected,
  onToggle,
  onSelect,
  adding,
  locked,
  onAdding,
  onCreated,
}: DeckRowProps) {
  const addingChild = adding?.kind === 'child' && adding.parent === node.fullName
  const addingSelf = adding?.kind === 'self' && adding.node === node.fullName
  const active = selected === node.fullName
  const rowLook = LOOK_ROW[look]
  // 縮排：分組、緊湊放在列裡面（選取的底色橫跨整列）；連接線由子牌組那一層的清單往右縮；原本的樣子放在箭頭上
  const indentPx = depth * style.indentPx
  const childCount = node.children.length
  // 子牌組數：原本的樣子照大綱樣式的設定，其他外觀都顯示
  const showCount = (look === 'plain' ? style.showChildCount : true) && childCount > 0
  // 子牌組數不畫圓角底：有資料夾圖示的外觀，與手機上（省寬度）
  const plainCount = hasFolderIcon(look) || phone
  const rowButton = phone ? PHONE_ROW_BUTTON : ROW_BUTTON
  // 緊湊清單選取時是藍底白字，列上的淡色字也換成白色
  const onSolid = look === 'compact' && active

  const chevron = hasChildren ? (
    <button
      type="button"
      className={cn(
        CHEVRON_SLOT,
        // 高度是整列（名稱換到第二行時也是），整個左邊都點得到
        'flex min-h-7 self-stretch items-center justify-center rounded-md hover:bg-accent pointer-coarse:min-h-10',
        onSolid && 'hover:bg-white/15',
      )}
      style={look === 'plain' ? { marginLeft: indentPx } : undefined}
      aria-label={open ? `收合 ${node.name}` : `展開 ${node.name}`}
      onClick={() => onToggle(node.fullName, !open)}
    >
      <OutlineChevron open={open} motion={style.motion} className="h-3.5 w-3.5 pointer-coarse:h-4 pointer-coarse:w-4" />
    </button>
  ) : (
    <SelectSpacer style={look === 'plain' ? { marginLeft: indentPx } : undefined} onSelect={() => onSelect(node.fullName)} />
  )
  const content = (
    <>
      <DeckButton
        label={node.name}
        active={active}
        // 列上的按鈕一直顯示時（選取的牌組、輸入列開著）名稱只放一行、放不下就截斷：選取時不會因為多了按鈕
        // 換成兩行、整列忽然變高
        singleLine={active || addingChild || addingSelf}
        category={!node.exists}
        inherit={look !== 'plain'}
        className={cn(look === 'groups' && depth === 0 && 'font-semibold')}
        icon={hasFolderIcon(look) ? <DeckFolderIcon look={look} category={!node.exists} onSolid={onSolid} /> : undefined}
        onClick={() => onSelect(node.fullName)}
      />
      {showCount &&
        (plainCount ? (
          <span
            className={cn('ml-1 shrink-0 text-xs tabular-nums', onSolid ? 'text-white/80' : 'text-muted-foreground')}
            title={`${childCount} 個子牌組`}
          >
            {childCount}
            <span className="sr-only"> 個子牌組</span>
          </span>
        ) : (
          <span
            className="ml-1 shrink-0 rounded-full bg-muted px-2 py-0.5 text-xs text-muted-foreground"
            title={`${childCount} 個子牌組`}
          >
            {childCount}
            <span className="sr-only"> 個子牌組</span>
          </span>
        ))}
      {!node.exists && (
        <button
          type="button"
          className={cn(rowButton, (addingSelf || active) && 'flex', onSolid && 'text-white/80')}
          disabled={locked}
          aria-label={`在 Anki 建立「${node.name}」這一層`}
          aria-pressed={addingSelf}
          title="建立這一層"
          onClick={() => onAdding({ kind: 'self', node: node.fullName })}
        >
          <FolderCheck className="h-4 w-4" />
        </button>
      )}
      <button
        type="button"
        className={cn(rowButton, (addingChild || active) && 'flex', onSolid && 'text-white/80')}
        disabled={locked}
        aria-label={`在「${node.name}」底下新增牌組`}
        aria-pressed={addingChild}
        title="新增子牌組"
        onClick={() => {
          onToggle(node.fullName, true)
          onAdding({ kind: 'child', parent: node.fullName })
        }}
      >
        <FolderPlus className="h-4 w-4" />
      </button>
    </>
  )

  // 新增輸入列的縮排：連接線時輸入列在這個節點的 <li> 裡，上層的縮排已經由清單算過，只要再往右一層
  const inputDepth = (childLevel: boolean) => (look === 'lines' ? (childLevel ? 1 : 0) : depth + (childLevel ? 1 : 0))
  const inputIndent = look === 'lines' ? LINES_INDENT_PX : style.indentPx

  return (
    <>
      {rowLook ? (
        <div
          className={cn(
            'group flex items-center',
            rowLook.row,
            active && rowLook.selected,
            // 分組清單：同一組裡的列用細線分開
            look === 'groups' && depth > 0 && 'border-t',
            // 連接線：子牌組的列從左邊的直線拉一小段橫線過來
            look === 'lines' &&
              depth > 0 &&
              'before:absolute before:-left-2.5 before:top-1/2 before:w-2 before:border-t before:border-slate-400/40',
          )}
          style={look === 'lines' ? undefined : { paddingLeft: indentPx }}
        >
          {chevron}
          {content}
        </div>
      ) : (
        <div className="group flex items-center">
          {chevron}
          {content}
        </div>
      )}
      <InputReveal open={addingSelf}>
        <DeckNameInput
          depth={inputDepth(false)}
          indentPx={inputIndent}
          // 補建這一層：建在它的上層底下，預填它這一層的名稱，按 Enter 就是建立它自己
          parent={deckAncestors(node.fullName).at(-2) ?? null}
          initial={node.name}
          onCreated={onCreated}
          onCancel={() => onAdding(null)}
        />
      </InputReveal>
      {/* 在子層最前面新增：放在子牌組清單外面，沒有子牌組的節點也不必先掛上清單（掛上時不會播展開動畫） */}
      <InputReveal open={addingChild}>
        <DeckNameInput
          depth={inputDepth(true)}
          indentPx={inputIndent}
          parent={node.fullName}
          initial=""
          onCreated={onCreated}
          onCancel={() => onAdding(null)}
        />
      </InputReveal>
    </>
  )
}

/**
 * 輸入列的展開容器：一直掛著、只切換 `open`，展開與收起才都有動畫（Radix 在一開始就是打開的狀態下掛上時
 * 不播動畫；收起時等動畫播完才拿掉內容）。收起後內容會拿掉，下次打開是新的輸入列。
 * Wraps an input row so it animates both ways: the wrapper stays mounted and only `open`
 * changes, since Radix skips the animation for content mounted already open.
 * @param props.open - 輸入列是否開著。Whether the input row is open.
 * @param props.children - 輸入列。The input row.
 * @returns 展開容器 JSX。The reveal JSX.
 */
function InputReveal({ open, children }: { open: boolean; children: ReactNode }) {
  return (
    <CollapsiblePrimitive.Root open={open}>
      <CollapsiblePrimitive.Content className={INPUT_REVEAL}>{children}</CollapsiblePrimitive.Content>
    </CollapsiblePrimitive.Root>
  )
}

/**
 * 新增牌組的輸入列：只輸入新的這一層名稱（也可以打 `a::b` 一次建多層），Enter 建立、Esc 取消，
 * 失焦且空白時取消。名稱先在前端檢查（規則與後端相同）；後端回 400、409 時訊息顯示在輸入列下方，
 * 其他錯誤用 toast（那時牌組可能其實已經建好，標題照 `failureTitle` 的規則寫）。建立中輸入框停用並
 * 顯示轉圈。
 * The new-deck input row: Enter creates, Esc cancels, and blurring while empty cancels.
 * @param props.depth - 縮排的層數。The indentation depth.
 * @param props.indentPx - 每一層的縮排（px）。Indentation per level.
 * @param props.parent - 新牌組的上層完整名稱；null 表示最上層。The parent's full name.
 * @param props.initial - 預填的名稱。The prefilled name.
 * @param props.onCreated - 建好後呼叫；第二個參數是牌組清單有沒有重抓成功。Called once the deck exists.
 * @param props.onCancel - 取消。Cancels.
 * @returns 輸入列 JSX。The input row JSX.
 */
function DeckNameInput({
  depth,
  indentPx,
  parent,
  initial,
  onCreated,
  onCancel,
}: {
  depth: number
  /** 每一層的縮排（px）。Indentation per level. */
  indentPx: number
  parent: string | null
  initial: string
  onCreated: (result: CreateDeckResponse, listReloaded: boolean) => void
  onCancel: () => void
}) {
  const [value, setValue] = useState(initial)
  const [error, setError] = useState<string | null>(null)
  const errorId = useId()
  const inputRef = useRef<HTMLInputElement>(null)
  // 建立中換頁（或版面切換讓面板重新掛載）時這一列會被卸載，mutation 的結果仍會回來：卸載後的錯誤
  // 沒有輸入列可以顯示，改用 toast，不能無聲無息
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])
  const queryClient = useQueryClient()
  const create = useMutation({
    mutationKey: CREATE_DECK_KEY,
    mutationFn: async (fullName: string) => {
      const result = await FluencyTidesAPI.createDeck(fullName)
      // 等牌組清單重抓完才算結束：之後選取新牌組時它已經在清單裡，建卡畫面不會閃一下錯誤提示。
      // 重抓失敗不是建立失敗（牌組已經建好），另外回報，不讓它掉進 onError 變成「無法新增」
      let listReloaded = true
      try {
        await queryClient.invalidateQueries({ queryKey: ['decks'] }, { throwOnError: true })
      } catch (err) {
        listReloaded = false
        console.error('[DeckTreePanel] 牌組已建立，但重新載入牌組清單失敗', err)
      }
      return { result, listReloaded }
    },
    onSuccess: ({ result, listReloaded }) => onCreated(result, listReloaded),
    onError: (err) => {
      const info = describeApiError(err)
      const placement = deckCreateErrorPlacement(info.status, isBackendError(err))
      if (placement === 'inline' && mounted.current) {
        setError(info.message)
        return
      }
      if (!isBackendError(err)) console.error('[DeckTreePanel] 新增牌組失敗', err)
      toast.error(failureTitle(info.status, '新增牌組', info.kind), { description: info.message })
      // 不是 400、409：牌組可能其實已經建好（例如建立後才斷線），重抓清單讓樹反映實際狀態
      if (placement === 'toast') queryClient.invalidateQueries({ queryKey: ['decks'] })
    },
  })
  // 建立中輸入框是停用的，焦點會跑掉；失敗後把焦點放回去，可以直接改名稱再試。放在 effect 裡：要等
  // 輸入框恢復可用的那次 render 完成，對停用中的輸入框呼叫 focus() 沒有作用
  useEffect(() => {
    if (create.isError && !create.isPending) inputRef.current?.focus()
  }, [create.isError, create.isPending])

  const submit = () => {
    if (create.isPending) return
    // 空白要先擋：接上上層再檢查會變成「第 N 層是空的」，使用者只輸入了一格，看不懂
    const invalid = value.trim() ? validateDeckName(joinDeckName(parent, value)) : '牌組名稱不能是空的'
    setError(invalid)
    if (!invalid) create.mutate(joinDeckName(parent, value))
  }

  const label = parent === null ? '新的最上層牌組名稱' : `在「${parent}」底下的新牌組名稱`
  return (
    // 前面留展開箭頭的空位，輸入框與這一層的牌組名稱對齊；上下各留 4px，放得下焦點的 2px 光暈
    <div className="flex py-1" style={{ marginLeft: depth * indentPx }}>
      <span className={CHEVRON_SLOT} />
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-1">
          <Input
            ref={inputRef}
            autoFocus
            value={value}
            disabled={create.isPending}
            placeholder="牌組名稱（可用 :: 一次建多層）"
            aria-label={label}
            aria-invalid={error ? true : undefined}
            aria-describedby={error ? errorId : undefined}
            className={cn(
              'h-7 min-w-0 flex-1 px-2 py-1 text-sm pointer-coarse:h-10 pointer-coarse:text-base',
              // 焦點是 Input 共用的藍框加淡藍光暈（只凸出 2px，輸入列上下各留 4px 放得下）；有錯時改紅色
              error && FIELD_ERROR,
            )}
            onChange={(e) => {
              setValue(e.target.value)
              if (error) setError(null)
            }}
            // 預填名稱時（補建這一層）全選，直接按 Enter 或直接改都方便
            onFocus={(e) => {
              if (initial) e.currentTarget.select()
            }}
            onKeyDown={(e) => {
              // 輸入法選字中的 Enter 不算
              if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
                e.preventDefault()
                submit()
              } else if (e.key === 'Escape') {
                e.preventDefault()
                onCancel()
              }
            }}
            onBlur={() => {
              if (!value.trim() && !create.isPending) onCancel()
            }}
          />
          {create.isPending ? (
            // 佔兩顆按鈕的寬度，建立中輸入框不會變寬又縮回
            <span className="flex h-7 w-[3.75rem] shrink-0 items-center justify-center pointer-coarse:h-10 pointer-coarse:w-[5.25rem]">
              <Loader2 className="h-4 w-4 animate-spin text-muted-foreground" role="status" aria-label="正在建立牌組" />
            </span>
          ) : (
            <>
              <button
                type="button"
                className={cn(ICON_BUTTON, 'flex')}
                aria-label="建立牌組"
                title="建立（Enter）"
                onClick={submit}
              >
                <Check className="h-4 w-4" />
              </button>
              <button
                type="button"
                className={cn(ICON_BUTTON, 'flex')}
                aria-label="取消新增牌組"
                title="取消（Esc）"
                onClick={onCancel}
              >
                <X className="h-4 w-4" />
              </button>
            </>
          )}
        </div>
        {error && (
          <p id={errorId} role="alert" className="mt-0.5 text-xs text-destructive">
            {error}
          </p>
        )}
      </div>
    </div>
  )
}

/**
 * 牌組名稱按鈕。分類節點（Anki 裡沒有這個牌組）以淡色斜體顯示，滑鼠移上去有說明。
 * A deck name button; a category node is drawn muted and italic, with an explanation on hover.
 * @param props.category - 是否為分類節點。Whether this is a category node.
 * @returns 按鈕 JSX。Button JSX.
 */
function DeckButton({
  label,
  active,
  category = false,
  inherit = false,
  singleLine = false,
  icon,
  className,
  onClick,
}: {
  label: string
  active: boolean
  category?: boolean
  /**
   * 底色、滑過與字色由外面那一列負責，這裡只加粗選取的牌組（原本的樣子以外的外觀都是）。
   * The row around it draws the colours; this only bolds the selection.
   */
  inherit?: boolean
  /** 名稱只放一行、放不下就截斷（平常最多兩行）。Keep the name on one line. */
  singleLine?: boolean
  /** 名稱前的圖示（資料夾）。An icon before the name. */
  icon?: ReactNode
  className?: string
  onClick: () => void
}) {
  return (
    <button
      type="button"
      aria-current={active || undefined}
      onClick={onClick}
      className={cn(
        // 觸控時加高到 40px，和列上的按鈕一樣好點。底色不加過渡：選取的牌組旁邊會多出「＋」，取消選取時「＋」
        // 立刻消失、名稱撐回原寬，底色要是慢慢淡出，會有一瞬間蓋到「＋」原本的位置
        'flex min-w-0 flex-1 items-center gap-2 rounded-md px-2 py-1 text-left pointer-coarse:py-2.5',
        inherit
          ? active && 'font-medium'
          : active
            ? ROW_SELECTED
            : 'hover:bg-accent hover:text-accent-foreground',
        category && 'italic',
        // 分類節點淡色；選取時跟著列的字色
        category && !active && 'text-muted-foreground',
        className,
      )}
      title={category ? `${label}（${CATEGORY_HINT}）` : label}
    >
      {icon}
      {/* 放不下時換到第二行，最多兩行（同一層的牌組常常只差在名稱結尾），再長才截斷 */}
      <span className={cn('min-w-0', singleLine ? 'truncate' : 'line-clamp-2 [overflow-wrap:anywhere]')}>
        <DeckLabel label={label} />
      </span>
      {category && <span className="sr-only">（{CATEGORY_HINT}）</span>}
    </button>
  )
}

/**
 * 「樹狀連接線」「緊湊清單」名稱前的資料夾圖示：緊湊清單是藍色（選取時白色），分類節點淡色。
 * The folder icon of the tree-line and compact looks.
 * @returns 圖示 JSX。The icon.
 */
function DeckFolderIcon({ look, category, onSolid }: { look: DeckTreeLook; category: boolean; onSolid: boolean }) {
  return (
    <Folder
      aria-hidden
      className={cn(
        'h-4 w-4 shrink-0',
        onSolid ? 'text-white' : category ? 'text-muted-foreground' : look === 'compact' ? 'text-blue-400' : 'text-muted-foreground',
      )}
    />
  )
}

/**
 * 沒有子牌組的列在展開箭頭位置的空位：點了也是選取這個牌組（整列左邊都點得到）。名稱按鈕才是給鍵盤與
 * 讀屏用的那個，這裡不能聚焦、不念。
 * The spacer in place of the chevron; clicking it selects the deck, like the name.
 * @returns 空位 JSX。The spacer.
 */
function SelectSpacer({ style, onSelect }: { style?: CSSProperties; onSelect: () => void }) {
  return <span aria-hidden className={cn(CHEVRON_SLOT, 'cursor-pointer self-stretch')} style={style} onClick={onSelect} />
}

/** 名稱結尾的短括號（「(001-100)」「（上）」）：換行時整段一起換到下一行。A short trailing bracket. */
const TRAILING_BRACKET = /^(.*\S)\s+(\([^()]{1,12}\)|（[^（）]{1,12}）)$/

/**
 * 牌組名稱：結尾的短括號不拆開，換行時「(001-100)」整段到第二行，不會斷成「(001-」和「100)」。
 * A deck name whose short trailing bracket wraps as one piece.
 * @returns 名稱 JSX。The name.
 */
function DeckLabel({ label }: { label: string }) {
  const match = TRAILING_BRACKET.exec(label)
  if (!match) return <>{label}</>
  return (
    <>
      {match[1]} <span className="whitespace-nowrap">{match[2]}</span>
    </>
  )
}

/**
 * 「全部牌組」那一列，畫法跟著外觀（「一層一層進入」不用這個）。The "all decks" row.
 * @returns 列 JSX。The row.
 */
function AllDecksRow({ look, active, onSelect }: { look: DeckTreeLook; active: boolean; onSelect: () => void }) {
  const rowLook = LOOK_ROW[look]
  const icon = hasFolderIcon(look) ? (
    <Layers aria-hidden className={cn('h-4 w-4 shrink-0', look === 'compact' && active ? 'text-white' : 'text-muted-foreground')} />
  ) : undefined
  if (rowLook) {
    return (
      <div className={cn('flex items-center', rowLook.row, active && rowLook.selected)}>
        <SelectSpacer onSelect={onSelect} />
        <DeckButton
          label="全部牌組"
          active={active}
          inherit
          className={cn(look === 'groups' && 'font-semibold')}
          icon={icon}
          onClick={onSelect}
        />
      </div>
    )
  }
  return (
    <div className="flex items-center">
      <SelectSpacer onSelect={onSelect} />
      <DeckButton label="全部牌組" active={active} onClick={onSelect} />
    </div>
  )
}

/** 在樹裡找某個牌組。Finds a deck in the tree. */
function findDeckItem(items: readonly DeckItem[], fullName: string): DeckItem | null {
  for (const item of items) {
    if (item.node.fullName === fullName) return item
    if (fullName.startsWith(item.node.fullName + '::')) return findDeckItem(item.children, fullName)
  }
  return null
}

/** {@link DeckTiles} 的 props。Props of {@link DeckTiles}. */
interface DeckTilesProps {
  roots: readonly DeckItem[]
  /** 顯示哪一層的子牌組；null 為最上層。The level whose decks are shown, or null for the top. */
  level: string | null
  onLevel: (level: string | null) => void
  selected: string | null
  onSelect: (deck: string | null) => void
  adding: AddingTarget | null
  onAdding: (next: AddingTarget | null) => void
  onCreated: (result: CreateDeckResponse, listReloaded: boolean) => void
}

/**
 * 「一層一層進入」（`lib/deckTreeLooks.ts`）：一次只看一層，牌組畫成兩欄的磚塊。點磚塊選取那個牌組，
 * 點磚塊下方的「N 個子牌組 ›」進下一層；上方是回上一層的按鈕與路徑，再下面一列可以選這一層本身（整個牌組）。
 * 標題列的「＋」在目前這一層新增牌組，輸入列出現在磚塊上方。分類節點（Anki 裡沒有）是虛線磚塊；要補建它
 * 請換成其他外觀。
 * The drill-down look: one level at a time as tiles.
 * @returns 磚塊 JSX。The tiles.
 */
function DeckTiles({ roots, level, onLevel, selected, onSelect, adding, onAdding, onCreated }: DeckTilesProps) {
  const current = level === null ? null : findDeckItem(roots, level)
  // 這一層不見了（例如牌組被刪掉），退回最上層
  const shown = level !== null && current === null ? null : level
  const decks = shown === null ? roots : (current?.children ?? [])
  const crumbs = shown === null ? [] : deckAncestors(shown)
  const addingHere =
    (shown === null && adding?.kind === 'top') || (shown !== null && adding?.kind === 'child' && adding.parent === shown)

  return (
    <div className="space-y-2">
      {shown !== null && (
        <nav aria-label="牌組路徑" className="flex min-w-0 items-center gap-1 text-sm">
          <button
            type="button"
            className={cn(ICON_BUTTON, 'flex')}
            aria-label="回上一層"
            title="回上一層"
            onClick={() => onLevel(parentDeck(shown))}
          >
            <ArrowLeft className="h-4 w-4" />
          </button>
          <span className="flex min-w-0 flex-wrap items-center gap-1">
            <button type="button" className="text-muted-foreground hover:text-foreground" onClick={() => onLevel(null)}>
              全部牌組
            </button>
            {crumbs.map((name, index) => (
              <span key={name} className="flex min-w-0 items-center gap-1">
                <span className="text-muted-foreground">›</span>
                {index === crumbs.length - 1 ? (
                  <span className="break-all font-medium">{name.split('::').at(-1)}</span>
                ) : (
                  <button
                    type="button"
                    className="break-all text-muted-foreground hover:text-foreground"
                    onClick={() => onLevel(name)}
                  >
                    {name.split('::').at(-1)}
                  </button>
                )}
              </span>
            ))}
          </span>
        </nav>
      )}
      {/* 選這一層本身：最上層時是「全部牌組」 */}
      <button
        type="button"
        aria-current={selected === shown || undefined}
        onClick={() => onSelect(shown)}
        className={cn(
          'flex w-full items-center gap-2 rounded-lg border px-3 py-2.5 text-left transition-colors',
          selected === shown ? 'border-tint-border bg-tint font-medium text-tint-foreground' : 'hover:bg-accent',
        )}
      >
        <Layers aria-hidden className="h-4 w-4 shrink-0" />
        <span className="min-w-0 flex-1 truncate">
          {shown === null ? '全部牌組' : `${shown.split('::').at(-1)}（整個牌組）`}
        </span>
      </button>
      <InputReveal open={addingHere}>
        <DeckNameInput
          depth={0}
          indentPx={0}
          parent={shown}
          initial=""
          onCreated={onCreated}
          onCancel={() => onAdding(null)}
        />
      </InputReveal>
      {decks.length === 0 ? (
        <p className="px-1 py-2 text-muted-foreground">這一層沒有子牌組。</p>
      ) : (
        <ul className="grid grid-cols-[repeat(auto-fill,minmax(8.5rem,1fr))] gap-2" aria-label="牌組">
          {decks.map((item) => {
            const { node } = item
            const active = selected === node.fullName
            const category = !node.exists
            return (
              <li
                key={node.fullName}
                className={cn(
                  'flex flex-col overflow-hidden rounded-xl border transition-colors',
                  category ? 'border-dashed' : 'bg-muted/30',
                  active && 'border-tint-border bg-tint',
                )}
              >
                <button
                  type="button"
                  aria-current={active || undefined}
                  onClick={() => onSelect(node.fullName)}
                  className={cn('flex flex-1 flex-col items-start gap-2 p-3 text-left', !active && 'hover:bg-accent')}
                  title={category ? `${node.name}（${CATEGORY_HINT}）` : node.name}
                >
                  <span
                    className={cn(
                      'flex h-8 w-8 items-center justify-center rounded-lg',
                      active ? 'bg-blue-400/25 text-tint-foreground' : 'bg-muted text-muted-foreground',
                    )}
                  >
                    <Folder aria-hidden className="h-[18px] w-[18px]" />
                  </span>
                  <span
                    className={cn(
                      'line-clamp-2 font-medium [overflow-wrap:anywhere]',
                      active && 'text-tint-foreground',
                      category && 'italic',
                      category && !active && 'text-muted-foreground',
                    )}
                  >
                    {node.name}
                    {category && <span className="sr-only">（{CATEGORY_HINT}）</span>}
                  </span>
                </button>
                {item.children.length > 0 ? (
                  <button
                    type="button"
                    onClick={() => onLevel(node.fullName)}
                    className="flex items-center justify-between gap-1 border-t px-3 py-2 text-xs text-muted-foreground hover:bg-accent hover:text-foreground pointer-coarse:py-2.5"
                    aria-label={`進入 ${node.name}（${item.children.length} 個子牌組）`}
                  >
                    {item.children.length} 個子牌組
                    <ChevronRight aria-hidden className="h-3.5 w-3.5" />
                  </button>
                ) : (
                  <span className="px-3 pb-3 text-xs text-muted-foreground">{category ? '分類' : '沒有子牌組'}</span>
                )}
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}
