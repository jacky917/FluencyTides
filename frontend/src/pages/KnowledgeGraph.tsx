import { useState, useMemo, useRef, useEffect, type CSSProperties, type ReactNode } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import ForceGraph2D from 'react-force-graph-2d'
import { RefreshCw, Settings, Link as LinkIcon, Loader2, X, Maximize2, Minimize2, FolderTree, ChevronDown, ZoomIn, ZoomOut, List, Network } from 'lucide-react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { toast } from 'sonner'
import { FluencyTidesAPI } from '../api/client'
import { useDeckStatus } from '../hooks/useDeckStatus'
import { useElementSize } from '../hooks/useElementSize'
import { useLocalStorage } from '../hooks/useStoredState'
import { usePanelWidths } from '../hooks/usePanelWidths'
import { collectNodePositions, readGraphView, seedNodePositions, writeGraphCamera, writeGraphView } from '../lib/graphView'
import { GRAPH_LAYOUT } from '../lib/pageLayouts'
import { readGraphDeck, readTreeView, treeCameraScope, withGraphDeck, withTreeView, type TreeView } from '../lib/graphParams'
import { readListOpen, readListScroll, writeListOpen, writeListScroll } from '../lib/treeListState'
import type { SplitMode } from '../lib/splitLayout'
import { findNoteCardUrl, noteCardsQuery, prefetchNoteCards } from '../lib/cardJump'
import { withCardFullView } from '../lib/cardBrowse'
import { permissionsFromCapabilities } from '../lib/cardFields'
import { graphHandlers, graphQueryKey, graphViewScope, nodeTooltip, onlyDepthChanged, pickGraphHandler } from '../lib/graphQuery'
import { isStudyStatus } from '../lib/studyStatus'
import { cn } from '../lib/utils'
import { FIELD_FOCUS, TINT_EXPANDED, TINT_PRESSED_OUTLINE } from '../lib/interactionStyles'
import type { GenericNoteDetail, GraphNode } from '../types/api'
import { CardDetailModal } from '../components/CardDetailModal'
import {
  CARDS_TOPIC_LIST_STYLE,
  DEFAULT_TOPIC_LIST_STYLE,
  TopicTreeGraph,
  TopicTreeList,
  isNarrowWidth,
  type TopicListStyle,
  type TreeCamera,
} from '@/features/graph-views/engines/topic-tree'
import type { GraphTheme } from '@/features/graph-views/core'
import { useGraphTheme } from '../hooks/useGraphTheme'
import { useStoryThemeList } from '../hooks/useStoryGame'
import { ConfirmDialog, type ConfirmDialogProps } from '../components/shared/ConfirmDialog'
import { DeckCrumbs, DeckScopeSelects, SCOPE_SELECT_CLASS } from '../components/shared/DeckScopeBar'
import { DEPTH_OPTIONS } from '../lib/deckScope'
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '../components/ui/sheet'
import { DECK_TREE_STYLES, DeckTreePanel } from '../components/shared/DeckTreePanel'
import { useOutlineStyle } from '../hooks/useOutlineStyles'
import { outlineDevice, type OutlineStyleId } from '../lib/outlineStyles'
import { PageHeader } from '../components/shared/PageHeader'
import { SplitLayout } from '../components/shared/SplitLayout'
import { Card } from '../components/ui/card'
import { Skeleton } from '../components/ui/skeleton'
import { Button } from '../components/ui/button'
import { Input } from '../components/ui/input'
import { Toaster } from '../components/ui/sonner'
import { describeApiError, isBackendError, retryTransient } from '../lib/apiError'

/**
 * 圖的區塊底色與背景圖（主題的 `canvas` 與 `assets.background`；graph_themes 計畫書 D2）。
 * The graph area's background from the theme.
 */
function canvasStyle(theme: GraphTheme): CSSProperties {
  const image = theme.assets.background
  return {
    backgroundColor: theme.colors.canvas,
    ...(image ? { backgroundImage: `url("${image}")`, backgroundSize: 'cover', backgroundPosition: 'center' } : {}),
  }
}

/**
 * 節點文字標籤的可選字級倍率。
 * Selectable font size multipliers for node text labels.
 */
const FONT_SIZES = [
  { id: 'small', name: 'Small (80%)', value: 0.8 },
  { id: 'medium', name: 'Medium (100%)', value: 1.0 },
  { id: 'large', name: 'Large (140%)', value: 1.4 },
  { id: 'xlarge', name: 'Extra Large (200%)', value: 2.0 },
];

/**
 * 選取的牌組存成這個值代表全部牌組（沿用既有的 localStorage 值）。`api/client.ts` 的
 * `getHandlerGraph` 也把這個值當成「不篩選」，兩邊要一起改。
 * The stored value for all decks; `getHandlerGraph` treats it as no filter too.
 */
const ALL_DECKS = 'All Decks'

/**
 * 每個大綱樣式代號對應的主題大綱樣式（引擎不認得網站的樣式代號，所以對照表放在這裡；新增代號時編譯器會
 * 要求補上）。The topic outline style of each style id.
 */
const TOPIC_LIST_STYLES: Readonly<Record<OutlineStyleId, Readonly<TopicListStyle>>> = Object.freeze({
  default: DEFAULT_TOPIC_LIST_STYLE,
  cards: CARDS_TOPIC_LIST_STYLE,
})

/**
 * 這個瀏覽器能不能讓元素全螢幕：iPhone 的 Safari 沒有 `Element.requestFullscreen`，內嵌視窗
 * 沒有允許時 `document.fullscreenEnabled` 為 false。
 * Whether the browser can make an element fullscreen.
 */
const CAN_FULLSCREEN =
  typeof document !== 'undefined' &&
  document.fullscreenEnabled === true &&
  typeof HTMLElement.prototype.requestFullscreen === 'function'

/** 等待使用者確認的操作（顯示頁面內的確認視窗）。An action waiting for confirmation. */
type PendingConfirm = Omit<ConfirmDialogProps, 'onCancel' | 'message'> & { message: ReactNode }

/**
 * 知識圖譜頁面：牌組樹決定要看哪一層（含子牌組），另一側以力導向圖畫出所選 handler 的筆記
 * （handlers 計畫書 D12）。
 *
 * - handler 選單只列開放圖譜的；負責多種筆記類型時可再選一種；標準圖譜（單點）可選節點名稱用的欄位。
 * - 關聯圖譜（`capabilities.graph.links`，例如單字卡）才有建立、刪除連線與清理失效關聯。
 * - 樹狀圖譜（`capabilities.graph.layout === 'tree'`，三語對話卡）：卡片＋同名子牌組的主題樹，用圖或清單呈現
 *   （`docs/wip/graph_mobile_trilingual_FEAT_2026-12-08.md` D4–D8）。點卡片跳到卡片頁；長按（觸控）或右鍵開卡片詳情；
 *   點右側數字徽章或分類牌組進入子牌組。牌組放在網址，瀏覽器的上一頁回到上一個牌組；並排時上方另有麵包屑。
 * - 其他圖譜點節點以該 handler 讀取筆記，打開卡片詳情（權限依 handler 的能力）；幽靈節點沒有筆記，不開。
 *
 * 全螢幕時只看得到被放大的區塊，所以這頁的提示用 toast（全螢幕時在區塊內另掛一個 Toaster）、確認用
 * 頁面內的視窗，不用 `alert`／`confirm`：瀏覽器顯示原生對話框前會退出全螢幕。沒有全螢幕 API 的瀏覽器
 * （iPhone 的 Safari）改用 CSS 把區塊鋪滿視窗（假全螢幕）。
 *
 * 疊成一欄（手機）時圖優先（`docs/wip/graph_mobile_trilingual_FEAT_2026-12-08.md` D1）：牌組樹收進底部抽屜、
 * 由工具列的牌組按鈕打開；工具列縮成一列（卡片類型等收進設定選單，細節見 D1）；圖的區塊填滿剩下的螢幕高度。
 *
 * Knowledge graph page: the deck tree picks the deck; the graph shows the
 * selected handler's notes, with relation editing only for relation graphs.
 * @returns 知識圖譜頁面 JSX。Knowledge graph page JSX.
 */
export default function KnowledgeGraph() {
  const defaultDeck = import.meta.env.VITE_DEFAULT_DECK || ALL_DECKS
  // 牌組放在網址（D6）：換牌組新增一筆歷史，瀏覽器的上一頁（手機返回手勢、滑鼠側鍵）回到上一個牌組，
  // 從卡片頁回來也停在原本的牌組。網址沒有指定時（從側邊欄進來）用記住的牌組補上；記住的牌組跟著網址更新
  const [searchParams, setSearchParams] = useSearchParams()
  const urlDeck = readGraphDeck(searchParams)
  const [storedDeck, setStoredDeck] = useLocalStorage('kg_selectedDeck', defaultDeck)
  const selectedDeck = urlDeck === undefined ? storedDeck : (urlDeck ?? ALL_DECKS)
  useEffect(() => {
    if (urlDeck === undefined) {
      setSearchParams((params) => withGraphDeck(params, storedDeck === ALL_DECKS ? null : storedDeck), { replace: true })
    } else {
      setStoredDeck(urlDeck ?? ALL_DECKS)
    }
    // 只跟著網址走；storedDeck 只在網址沒有牌組時讀一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [urlDeck])
  const setSelectedDeck = (deck: string) => {
    if (deck === selectedDeck) return
    setSearchParams((params) => withGraphDeck(params, deck === ALL_DECKS ? null : deck))
  }
  const [deckToggled, setDeckToggled] = useLocalStorage<Record<string, boolean>>('graph_deck_toggled', {})
  const panels = usePanelWidths(GRAPH_LAYOUT)
  const [selectedNoteId, setSelectedNoteId] = useState<number | null>(null)
  // 選的 handler、筆記類型與各 handler 的名稱欄位（空字串＝後端預設）
  const [storedHandler, setStoredHandler] = useLocalStorage<string | null>('kg_handler', null)
  const [noteTypeChoice, setNoteTypeChoice] = useState<string | null>(null)
  const [labelFieldChoices, setLabelFieldChoices] = useLocalStorage<Record<string, string>>('kg_label_fields', {})
  const [treeDepth, setTreeDepth] = useLocalStorage('kg_tree_depth', 1)

  // 圖主題（和劇情流程圖共用；單字卡舊的標籤樣式由 useGraphTheme 換算過來）
  const { theme, themeId, choose: chooseTheme } = useGraphTheme()
  const { data: themeList } = useStoryThemeList()
  const [fontSizeMultiplier, setFontSizeMultiplier] = useLocalStorage('kg_fontSizeMultiplier', 1.0);
  const [textVisibilityThreshold, setTextVisibilityThreshold] = useLocalStorage('kg_textVisibilityThreshold', 1.0);
  const [isSettingsOpen, setIsSettingsOpen] = useState(false);
  // 疊成一欄時的牌組抽屜；窄螢幕的主題樹預設可讀大小，按鈕切到全貌
  const [deckSheetOpen, setDeckSheetOpen] = useState(false)
  const [treeOverview, setTreeOverview] = useState(false)

  // Link Mode State
  const [isLinkMode, setIsLinkMode] = useState(false);
  const [linkSourceNode, setLinkSourceNode] = useState<any | null>(null);
  const [showRelationModal, setShowRelationModal] = useState(false);
  const [linkTargetNode, setLinkTargetNode] = useState<any | null>(null);
  const [customRelation, setCustomRelation] = useState('');
  const [selectedRelationType, setSelectedRelationType] = useState('synonym');
  const [pendingConfirm, setPendingConfirm] = useState<PendingConfirm | null>(null)

  const queryClient = useQueryClient()
  const fgRef = useRef<any>();

  // 點主題樹的卡片：查出卡片 id 後跳到卡片頁（D5，新增一筆歷史，上一頁回到這裡）；查詢中不能重複點。
  // 查詢回來時使用者已換了牌組（點徽章、上一頁）或離開這一頁，就不跳也不提示（比照 useCardNavigation）
  const navigate = useNavigate()
  const [jumpingNote, setJumpingNote] = useState<number | null>(null)
  const latestDeck = useRef(selectedDeck)
  useEffect(() => {
    latestDeck.current = selectedDeck
  })
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])
  const openCardPage = async (noteId: number) => {
    if (jumpingNote !== null) return
    const startDeck = selectedDeck
    const stale = () => !mounted.current || latestDeck.current !== startDeck
    setJumpingNote(noteId)
    let url: string | null
    try {
      url = await findNoteCardUrl(queryClient, noteId)
    } catch (err) {
      // 先記錄再看是否過時：查詢途中換了牌組，非後端的錯誤（程式 bug）也要留下紀錄
      if (!isBackendError(err)) console.error('[KnowledgeGraph] 查詢卡片失敗', { noteId, err })
      if (!stale()) toast.error('無法查詢卡片', { description: describeApiError(err).message })
      return
    } finally {
      setJumpingNote(null)
    }
    if (stale()) return
    if (url) {
      // 手機上直接打開卡片頁的全螢幕看卡畫面（outline_shared_component D7），返回回到這裡
      navigate(stacked ? withCardFullView(url) : url)
      return
    }
    // 筆記沒有卡片：多半已在 Anki 刪除，圖譜是舊的。丟掉這次查到的空結果並重新抓圖譜
    queryClient.removeQueries({ queryKey: noteCardsQuery(noteId).queryKey })
    void queryClient.invalidateQueries({ queryKey: ['graph'] })
    toast.error('找不到這張筆記的卡片', { description: '可能已在 Anki 刪除，正在重新載入圖譜。' })
  }
  // 圖的容器（graphArea）會在版面模式切換、或載入／錯誤／空資料狀態切換時重新掛載；
  // 「回到上次的縮放與中心點」與「Adjust Graph Physics」兩個 effect 依它重跑，才會套到新的圖上
  const [graphAreaRef, graphSize, graphArea] = useElementSize()

  // 全螢幕：放大整個圖的區塊（含工具列與彈窗）；按 Esc 或再按一次按鈕退出
  const fullscreenRef = useRef<HTMLDivElement>(null)
  // isFullscreen：被放大的就是這個區塊（決定按鈕、外觀與區塊內的 Toaster）。
  // holdsFullscreen：被放大的是這個區塊或其中的元素（例如卡片詳情裡的影片），這段期間要鎖住版面
  // 模式：切換模式會重新掛載這個區塊，被放大的元素一被移除，瀏覽器就會整個退出全螢幕
  const [fullscreen, setFullscreen] = useState({ isFullscreen: false, holdsFullscreen: false })
  const { isFullscreen, holdsFullscreen } = fullscreen
  useEffect(() => {
    const onChange = () => {
      const element = document.fullscreenElement
      const area = fullscreenRef.current
      setFullscreen({
        isFullscreen: element !== null && element === area,
        holdsFullscreen: element !== null && area !== null && area.contains(element),
      })
    }
    document.addEventListener('fullscreenchange', onChange)
    return () => document.removeEventListener('fullscreenchange', onChange)
  }, [])
  // 假全螢幕：沒有全螢幕 API 時（iPhone 的 Safari）用 CSS 把區塊鋪滿視窗，期間鎖住頁面捲動
  const [pseudoFullscreen, setPseudoFullscreen] = useState(false)
  useEffect(() => {
    if (!pseudoFullscreen) return
    const previous = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.body.style.overflow = previous
    }
  }, [pseudoFullscreen])
  const toggleFullscreen = () => {
    if (!CAN_FULLSCREEN) {
      setPseudoFullscreen((on) => !on)
      return
    }
    if (document.fullscreenElement) {
      // 退出失敗時畫面仍停在全螢幕，使用者可以再按 Esc；只記下來方便除錯
      document.exitFullscreen().catch((err: unknown) => console.warn('[KnowledgeGraph] 退出全螢幕失敗', err))
      return
    }
    const element = fullscreenRef.current
    if (!element) return
    element.requestFullscreen().catch((err: unknown) => {
      console.warn('[KnowledgeGraph] 進入全螢幕失敗', err)
      toast.error('無法進入全螢幕', {
        description: '瀏覽器拒絕了全螢幕（常見於內嵌視窗或權限限制）。請改在一般的瀏覽器分頁開啟這一頁，或改用瀏覽器本身的全螢幕（F11）。',
      })
    })
  }

  // 記住的牌組可能已在 Anki 被刪除或改名
  const deckMissing = useDeckStatus(selectedDeck === ALL_DECKS ? null : selectedDeck) === 'missing'

  const { data: relationTypesData } = useQuery({
    queryKey: ['relationTypes'],
    queryFn: FluencyTidesAPI.getRelationTypes
  })
  const relationTypes = relationTypesData || ['synonym', 'collocation'];

  const {
    data: handlers,
    isPending: handlersPending,
    error: handlersError,
  } = useQuery({ queryKey: ['handlers'], queryFn: FluencyTidesAPI.listHandlers, retry: retryTransient })
  const available = graphHandlers(handlers)
  const currentHandler = pickGraphHandler(available, storedHandler)
  const handlerName = currentHandler?.name ?? null
  const relationGraph = currentHandler?.capabilities.graph.links ?? false
  const treeGraph = currentHandler?.capabilities.graph.layout === 'tree'
  // 換 handler 後之前選的筆記類型不一定還適用
  const noteType = noteTypeChoice !== null && currentHandler?.note_types.includes(noteTypeChoice) ? noteTypeChoice : null
  // 關聯圖譜與樹狀圖譜的節點名稱固定，不能選欄位
  const labelField = handlerName && !relationGraph && !treeGraph ? labelFieldChoices[handlerName] || null : null
  // 樹狀圖譜用清單或圖呈現（D8）：網址的 view 優先，其次是使用者切過的，再來手機預設清單、桌機預設圖。
  // 切換取代目前的歷史（不是導覽）。手機的清單沒有層數設定，一次抓全部、用列內展開控制（不改使用者的層數設定）
  const [layoutMode, setLayoutMode] = useState<SplitMode | null>(null)
  const stacked = layoutMode === 'stacked'
  // 大綱樣式（outline_shared_component D6）：這一頁的牌組樹與主題大綱一起換
  const outlineStyle = useOutlineStyle('graph', layoutMode)
  const deckTreeStyle = DECK_TREE_STYLES[outlineStyle]
  const [storedTreeView, setStoredTreeView] = useLocalStorage<TreeView | null>('kg_tree_view', null)
  const treeView: TreeView = readTreeView(searchParams) ?? storedTreeView ?? (stacked ? 'list' : 'graph')
  const treeList = treeGraph && treeView === 'list'
  const chooseTreeView = (view: TreeView) => {
    setStoredTreeView(view)
    setSearchParams((params) => withTreeView(params, view), { replace: true })
  }
  const depth = treeGraph ? (treeList && stacked ? 0 : treeDepth) : null
  // 版面模式還沒量到、圖譜查詢還沒開始：當作讀取中（不要落到「這個牌組沒有…」的空狀態）
  const awaitingLayout = handlerName !== null && layoutMode === null
  const viewScope = graphViewScope(handlerName ?? '', selectedDeck, noteType)

  const {
    data: graphData,
    isLoading,
    isPlaceholderData,
    error: graphError,
  } = useQuery({
    queryKey: graphQueryKey(handlerName, selectedDeck, noteType, labelField, depth),
    queryFn: () => FluencyTidesAPI.getHandlerGraph(handlerName!, { deck: selectedDeck, noteType, labelField, depth }),
    // 版面模式（決定手機清單抓全部）在第一次繪製前就量好（SplitLayout 量到寬度才回報）；量好之前不抓，免得多抓一次
    enabled: handlerName !== null && layoutMode !== null,
    // 只改層數時先留著目前的樹，新的回來再換（不閃讀取中的灰框、圖不重新掛載）
    placeholderData: (previous, previousQuery) =>
      onlyDepthChanged(previousQuery?.queryKey, graphQueryKey(handlerName, selectedDeck, noteType, labelField, depth))
        ? previous
        : undefined,
  })

  // 卡片詳情（其他圖譜點節點、主題樹長按或右鍵）：以這個 handler 讀取筆記（成組卡片之後會附上整組），權限依它的能力
  const {
    data: noteFromHandler,
    isLoading: isLoadingCard,
    error: noteError,
  } = useQuery({
    queryKey: ['note', 'handler', handlerName, selectedNoteId],
    queryFn: () => FluencyTidesAPI.readNote(handlerName!, selectedNoteId!),
    enabled: selectedNoteId !== null && handlerName !== null && !isLinkMode,
  })
  const selectedNote = useMemo<GenericNoteDetail | null>(
    () =>
      noteFromHandler && currentHandler
        ? { ...noteFromHandler, handler: currentHandler.name, permissions: permissionsFromCapabilities(currentHandler) }
        : null,
    [noteFromHandler, currentHandler],
  )

  const chooseHandler = (name: string) => {
    setStoredHandler(name)
    setNoteTypeChoice(null)
    setIsLinkMode(false)
    setLinkSourceNode(null)
  }

  const createRelationMutation = useMutation({
    mutationFn: FluencyTidesAPI.createRelation,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['graph'] })
      queryClient.invalidateQueries({ queryKey: ['relationTypes'] })
      setIsLinkMode(false)
      setLinkSourceNode(null)
      setLinkTargetNode(null)
      setShowRelationModal(false)
      setCustomRelation('')
      toast.success('關聯建立成功')
    },
    onError: (err) => {
      if (!isBackendError(err)) console.error('[KnowledgeGraph] 建立關聯失敗', err)
      toast.error('建立關聯失敗', { description: describeApiError(err).message })
    }
  })

  const deleteRelationMutation = useMutation({
    mutationFn: FluencyTidesAPI.deleteRelation,
    onSuccess: (data) => {
      queryClient.invalidateQueries({ queryKey: ['graph'] })
      queryClient.invalidateQueries({ queryKey: ['relationTypes'] })
      toast.success(`已移除 ${data.deleted_count} 筆關聯`)
    },
    onError: (err) => {
      if (!isBackendError(err)) console.error('[KnowledgeGraph] 刪除關聯失敗', err)
      toast.error('刪除關聯失敗', { description: describeApiError(err).message })
    }
  })

  const syncMutation = useMutation({
    mutationFn: (force: boolean) => FluencyTidesAPI.syncRelations(force),
    onSuccess: (data) => {
      queryClient.invalidateQueries({ queryKey: ['graph'] })
      // 顯示掃描張數：Anki 回很少張卻刪很多時，使用者看得出不對勁
      const summary = `掃描 ${data.scanned_notes} 張筆記，移除 ${data.deleted_count} 筆失效關聯。`
      if (data.ankiweb_synced) {
        toast.success('同步完成', { description: summary })
      } else {
        toast.warning('同步完成，但與 AnkiWeb 同步失敗', { description: `${summary}這次以本機 Anki 的收藏為準。` })
      }
    },
    // 後端拒絕清理（409）時沒有刪除任何資料：要刪超過一半時讓使用者確認後強制，Anki 回 0 張時只說明原因
    onError: (err) => {
      const { message } = describeApiError(err)
      const code = (err as { error_code?: string }).error_code
      if (code === 'RELATION_SYNC_NEEDS_FORCE') {
        setPendingConfirm({
          title: '仍要清理關聯嗎？',
          message: `${message}\n\n確定 Anki 已完整載入、仍要清理嗎？`,
          confirmLabel: '仍要清理',
          destructive: true,
          onConfirm: () => syncMutation.mutate(true),
        })
        return
      }
      if (!isBackendError(err)) console.error('[KnowledgeGraph] 同步關聯失敗', err)
      toast.error(code?.startsWith('RELATION_SYNC') ? '沒有清理' : '同步失敗', { description: message })
    }
  })

  // 學習狀態的顏色取自主題（status-*；主題沒寫時繼承平台預設）。顏色在畫的時候才取（nodeColor／linkColor），
  // 不寫進圖資料：換主題時節點物件不重建，力導向排版與視角都不受影響
  // 沒有狀態（標準圖譜）或 queue 不明（null）時用新卡色，也就是節點的預設色
  const getStatusColor = (status?: string | null, group?: number) => {
    if (group === 4) return theme.colors['status-ghost'] // 幽靈節點（還沒建卡）
    return theme.colors[`status-${isStudyStatus(status) ? status : 'new'}`]
  }

  // Format data for the graph
  const formattedGraphData = useMemo(() => {
    if (!graphData) return { nodes: [], links: [] }
    return {
      nodes: graphData.nodes.map((n: any) => ({ ...n })),
      links: graphData.links.map((l: any) => {
        // Check for reverse links
        const sId = l.source.id || l.source;
        const tId = l.target.id || l.target;

        const reverseSame = graphData.links.some((rev: any) =>
          (rev.source.id || rev.source) === tId &&
          (rev.target.id || rev.target) === sId &&
          rev.label === l.label
        );

        const reverseDiff = graphData.links.some((rev: any) =>
          (rev.source.id || rev.source) === tId &&
          (rev.target.id || rev.target) === sId &&
          rev.label !== l.label
        );

        return {
          ...l,
          isBidirectional: reverseSame,
          curvature: reverseDiff ? 0.2 : 0
        };
      })
    }
  }, [graphData])

  // 視角記憶（見 lib/graphView.ts）：節點從上次的位置開始；每個節點都有記下的位置時，第一次
  // 顯示不跑排版（畫面和上次一樣），之後拖動節點照常排版、鄰近節點會跟著調整。
  // 節點位置只在排版停下（已穩定）時存；縮放、平移只存視角，半途的位置不會被存下來凍住
  const restoredView = useMemo(() => {
    const view = readGraphView(viewScope)
    return { view, allSeeded: seedNodePositions(formattedGraphData.nodes, view) }
  }, [formattedGraphData, viewScope])
  const [thawedView, setThawedView] = useState<typeof restoredView | null>(null)
  const frozen = restoredView.allSeeded && thawedView !== restoredView

  const saveLayout = () => {
    const graph = fgRef.current
    if (!graph || formattedGraphData.nodes.length === 0) return
    if (frozen) {
      // 第一次顯示時沒跑排版就停下：位置沒變不必存，之後恢復一般排版
      setThawedView(restoredView)
      return
    }
    writeGraphView(viewScope, {
      zoom: graph.zoom(),
      center: graph.centerAt(),
      nodes: collectNodePositions(formattedGraphData.nodes),
    })
  }
  const saveCamera = () => {
    const graph = fgRef.current
    if (!graph || formattedGraphData.nodes.length === 0) return
    writeGraphCamera(viewScope, { zoom: graph.zoom(), center: graph.centerAt() })
  }

  // 回到上次的縮放與中心點（圖掛上之後才能設定）。圖重新掛載時也再套一次，而且讀最新存下的視角
  // （縮放、平移後 saveCamera 會更新），不是載入資料當下的那一份
  useEffect(() => {
    const view = readGraphView(viewScope) ?? restoredView.view
    if (!view || !graphArea) return
    const timer = window.setTimeout(() => {
      fgRef.current?.zoom(view.zoom, 0)
      fgRef.current?.centerAt(view.center.x, view.center.y, 0)
    }, 0)
    return () => window.clearTimeout(timer)
  }, [restoredView, graphArea, viewScope])

  // Adjust Graph Physics to prevent nodes from sticking too close together
  useEffect(() => {
    if (graphArea && fgRef.current) {
      // Increase distance between linked nodes
      fgRef.current.d3Force('link').distance(80);
      // Increase repulsive force between all nodes
      fgRef.current.d3Force('charge').strength(-300);
    }
  }, [formattedGraphData, graphArea]);

  /**
   * 右側：工具列＋圖。全螢幕放大的就是這個區塊，所以兩個彈窗也放在裡面，全螢幕時才看得到。
   * The right column: toolbar and graph; it is what goes fullscreen, so the
   * modals live inside it.
   */
  const deckLabel = selectedDeck === ALL_DECKS ? '全部牌組' : (selectedDeck.split('::').pop() ?? selectedDeck)
  // 卡片類型、筆記類型與名稱欄位（疊成一欄時收進設定選單）
  const scopeSelects = (withDepth: boolean) => (
        <DeckScopeSelects
          cardTypes={available.map((handler) => ({ value: handler.name, label: handler.title }))}
          cardType={handlerName ?? ''}
          onCardType={chooseHandler}
          noteTypes={currentHandler?.note_types ?? []}
          noteType={noteType}
          onNoteType={setNoteTypeChoice}
          depth={withDepth && treeGraph ? treeDepth : undefined}
          onDepth={setTreeDepth}
        >
          {handlerName && !relationGraph && !treeGraph && graphData && (
            <select
              className={SCOPE_SELECT_CLASS}
              aria-label="節點名稱欄位"
              title="節點名稱用的欄位；該欄位為空的筆記顯示 Note ID"
              value={labelField ?? ''}
              onChange={(e) => setLabelFieldChoices((prev) => ({ ...prev, [handlerName]: e.target.value }))}
            >
              <option value="">名稱：預設（{graphData.label_field ?? 'Note ID'}）</option>
              {graphData.label_fields.map((field) => (
                <option key={field} value={field}>
                  名稱：{field}
                </option>
              ))}
            </select>
          )}
        </DeckScopeSelects>
  )
  // 有 Esc 退出假全螢幕（頁內視窗開著時讓視窗先處理 Esc）
  const dialogOpen = selectedNoteId !== null || deckSheetOpen || pendingConfirm !== null || showRelationModal
  useEffect(() => {
    if (!pseudoFullscreen || dialogOpen) return
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setPseudoFullscreen(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [pseudoFullscreen, dialogOpen])
  const expanded = isFullscreen || pseudoFullscreen
  // 窄螢幕的主題樹（可讀大小）才有「全貌」切換
  const narrowTree = treeGraph && isNarrowWidth(graphSize.width)
  // 主題樹的視角（D7）：每個牌組、層數、窄版或一般版面分開記；改層數、新資料還沒回來（暫時顯示舊的樹）時先不取景、
  // 不記，免得把舊樹的視角記到新的層數下
  const treeScope = treeCameraScope(viewScope, treeDepth, narrowTree)
  const treeInitialCamera = useMemo<TreeCamera | null>(() => {
    const view = readGraphView(treeScope)
    return view ? { zoom: view.zoom, x: view.center.x, y: view.center.y } : null
  }, [treeScope])
  const saveTreeCamera = (camera: TreeCamera) => {
    if (isPlaceholderData) return
    writeGraphCamera(treeScope, { zoom: camera.zoom, center: { x: camera.x, y: camera.y } })
  }

  // 手機的主題樹圖：工具列放了層數就太擠（牌組名稱只剩一個字），全螢幕鈕改疊在圖的右下角
  const floatingFullscreen = (sideBySide: boolean) =>
    !sideBySide && treeGraph && !treeList && !handlersPending && !isLoading && !awaitingLayout && !handlersError && !graphError && (graphData?.nodes.length ?? 0) > 1
  const fullscreenButton = (className: string) => (
    <Button
      variant="outline"
      size="icon"
      className={className}
      onClick={toggleFullscreen}
      aria-label={expanded ? '退出全螢幕' : '全螢幕'}
      title={expanded ? '退出全螢幕（Esc）' : '全螢幕'}
    >
      {expanded ? <Minimize2 className="w-4 h-4" /> : <Maximize2 className="w-4 h-4" />}
    </Button>
  )

  const graphPanel = (sideBySide: boolean) => (
    <Card
      ref={fullscreenRef}
      className={cn(
        'flex flex-col overflow-hidden bg-card',
        // 疊成一欄時填滿剩下的螢幕：扣掉頂列 3rem、內容區上下 padding 共 2rem、頁面標題 2.25rem 與下方間距 1.5rem
        sideBySide ? 'h-full' : 'h-[calc(100svh-8.75rem)] min-h-[22rem]',
        expanded && 'rounded-none border-0',
        pseudoFullscreen && 'fixed inset-0 z-40 h-[100dvh] min-h-0',
      )}
    >
      <div className={cn('flex flex-wrap items-center gap-2 border-b', sideBySide ? 'p-3' : 'p-2')}>
        {sideBySide ? (
          <>
            {scopeSelects(true)}
            <DeckCrumbs
              className="mr-auto"
              deck={selectedDeck === ALL_DECKS ? null : selectedDeck}
              onDeck={(deck) => setSelectedDeck(deck ?? ALL_DECKS)}
              missing={deckMissing}
            />
          </>
        ) : (
          <>
            <Button
              variant="outline"
              className="h-10 min-w-0 flex-1 justify-start gap-2 px-3"
              onClick={() => setDeckSheetOpen(true)}
              aria-haspopup="dialog"
              aria-label={`牌組：${selectedDeck === ALL_DECKS ? '全部牌組' : selectedDeck}，點一下換牌組`}
              title={selectedDeck === ALL_DECKS ? '全部牌組' : selectedDeck}
            >
              <FolderTree className="h-4 w-4 shrink-0 text-muted-foreground" />
              <span className={cn('min-w-0 flex-1 truncate text-left', deckMissing && 'text-destructive')}>{deckLabel}</span>
              <ChevronDown className="h-4 w-4 shrink-0 text-muted-foreground" />
            </Button>
            {treeGraph && !treeList && (
              <select
                className={cn(SCOPE_SELECT_CLASS, 'shrink-0')}
                aria-label="展開層數"
                value={treeDepth}
                onChange={(e) => setTreeDepth(Number(e.target.value))}
              >
                {/* 手機的工具列很擠，用短名稱（0＝全部展開） */}
                {DEPTH_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.value === 0 ? '全部' : `${option.value} 層`}
                  </option>
                ))}
              </select>
            )}
          </>
        )}
        {relationGraph && (
          <Button
            onClick={() => {
              if (isLinkMode) {
                // Cancel link mode
                setIsLinkMode(false)
                setLinkSourceNode(null)
              } else {
                setIsLinkMode(true)
              }
            }}
            variant="outline"
            // 連線模式開著時是淡藍底（按下狀態），不再整顆變成實色加閃爍
            aria-pressed={isLinkMode}
            className={TINT_PRESSED_OUTLINE}
          >
            <LinkIcon className="mr-2 h-4 w-4" />
            {isLinkMode ? (linkSourceNode ? 'Select Target...' : 'Select Source...') : '🔗 建立連線'}
          </Button>
        )}

        {relationGraph && (
          <Button
            onClick={() => syncMutation.mutate(false)}
            disabled={syncMutation.isPending || isLinkMode}
            variant="outline"
            title="清理指向已刪除筆記的關聯"
          >
            <RefreshCw className={`mr-2 h-4 w-4 ${syncMutation.isPending ? 'animate-spin' : ''}`} />
            Sync
          </Button>
        )}

        {treeGraph && (
          <Button
            variant="outline"
            size="icon"
            className="shrink-0"
            onClick={() => chooseTreeView(treeList ? 'graph' : 'list')}
            aria-label={treeList ? '改用圖呈現' : '改用清單呈現'}
            title={treeList ? '改用圖呈現' : '改用清單呈現'}
          >
            {treeList ? <Network className="h-4 w-4" /> : <List className="h-4 w-4" />}
          </Button>
        )}

        <Button
          variant="outline"
          size="icon"
          onClick={() => setIsSettingsOpen(!isSettingsOpen)}
          aria-expanded={isSettingsOpen}
          aria-label="主題與字級"
          className={TINT_EXPANDED}
        >
          <Settings className="w-4 h-4" />
        </Button>

        {!floatingFullscreen(sideBySide) && fullscreenButton('')}
      </div>

      {/* 圖的區塊；設定選單疊在它上面、高度不超過它（Card 會裁掉超出的部分，選單過長時自己捲動） */}
      <div className="relative flex min-h-0 flex-1 flex-col">
        {handlersPending || isLoading || awaitingLayout ? (
          <div className="flex-1 p-6 flex flex-col gap-4">
            <Skeleton className="w-full h-full rounded-xl" />
          </div>
        ) : handlersError || graphError ? (
          <div className="flex-1 flex flex-col items-center justify-center gap-3 p-6 text-center">
            <p className="font-semibold text-destructive">{handlersError ? '無法載入卡片類型' : '無法載入圖譜'}</p>
            <p className="[overflow-wrap:anywhere] text-sm text-muted-foreground">{describeApiError(handlersError ?? graphError).message}</p>
            {/* 記住的名稱欄位可能已不存在（筆記類型改過欄位）：給一個回到預設的出口 */}
            {graphError && labelField && handlerName && (
              <Button
                variant="outline"
                size="sm"
                onClick={() => setLabelFieldChoices((prev) => ({ ...prev, [handlerName]: '' }))}
              >
                名稱欄位改回預設
              </Button>
            )}
          </div>
        ) : !currentHandler ? (
          <div className="flex-1 flex items-center justify-center p-6 text-center text-muted-foreground">
            <p>目前沒有開放圖譜的卡片類型（可在「工具設定」的 Handler 能力查看）。</p>
          </div>
        ) : treeGraph && graphData ? (
          graphData.nodes.length <= 1 ? (
            <div className="flex-1 flex items-center justify-center p-6 text-center text-muted-foreground">
              <p>
                {deckMissing
                  ? `牌組「${selectedDeck}」已不存在，請在牌組樹重新選擇。`
                  : `這個牌組沒有「${currentHandler.title}」。`}
              </p>
            </div>
          ) : treeList ? (
            // 清單：換牌組時重新掛載，從那個牌組記下的展開狀態與捲動位置開始（D7）
            <div ref={graphAreaRef} className="flex-1 min-h-0 relative rounded-xl overflow-hidden m-1">
              <TopicTreeList
                key={viewScope}
                graph={graphData}
                theme={theme}
                style={TOPIC_LIST_STYLES[outlineStyle]}
                fontScale={fontSizeMultiplier}
                onEnter={setSelectedDeck}
                onOpenCard={(noteId) => void openCardPage(noteId)}
                onDetails={setSelectedNoteId}
                onPressStart={(noteId) => prefetchNoteCards(queryClient, noteId)}
                busyNoteId={jumpingNote}
                initialOpen={readListOpen(viewScope)}
                onOpenChange={(ids) => writeListOpen(viewScope, ids)}
                initialScrollTop={readListScroll(viewScope)}
                onScrollChange={(top) => writeListScroll(viewScope, top)}
              />
            </div>
          ) : (
            <div ref={graphAreaRef} className="flex-1 min-h-0 relative rounded-xl overflow-hidden m-1" style={canvasStyle(theme)}>
              <TopicTreeGraph
                graph={graphData}
                theme={theme}
                width={graphSize.width || undefined}
                height={graphSize.height || undefined}
                fontScale={fontSizeMultiplier}
                framing={narrowTree && treeOverview ? 'fit' : undefined}
                onEnter={setSelectedDeck}
                onOpenCard={(noteId) => void openCardPage(noteId)}
                onDetails={setSelectedNoteId}
                onPressStart={(noteId) => prefetchNoteCards(queryClient, noteId)}
                busyNoteId={jumpingNote}
                cameraKey={isPlaceholderData ? null : treeScope}
                initialCamera={treeInitialCamera}
                onCameraChange={saveTreeCamera}
              />
              {(narrowTree || floatingFullscreen(sideBySide)) && (
                <div className="absolute right-3 bottom-3 z-10 flex flex-col gap-2">
                  {floatingFullscreen(sideBySide) && fullscreenButton('h-11 w-11 bg-background/90')}
                  {narrowTree && (
                    <Button
                      variant="outline"
                      size="icon"
                      className="h-11 w-11 bg-background/90"
                      onClick={() => setTreeOverview((on) => !on)}
                      aria-pressed={treeOverview}
                      aria-label={treeOverview ? '回到可讀大小' : '看全貌'}
                      title={treeOverview ? '回到可讀大小' : '看全貌（字可能太小）'}
                    >
                      {treeOverview ? <ZoomIn className="h-5 w-5" /> : <ZoomOut className="h-5 w-5" />}
                    </Button>
                  )}
                </div>
              )}
            </div>
          )
        ) : formattedGraphData.nodes.length === 0 ? (
          <div className="flex-1 flex items-center justify-center p-6 text-center text-muted-foreground">
            <p>
              {deckMissing
                ? `牌組「${selectedDeck}」已不存在，請在牌組樹重新選擇。`
                : `這個牌組沒有「${currentHandler.title}」的筆記。`}
            </p>
          </div>
        ) : (
          <div ref={graphAreaRef} className="flex-1 min-h-0 relative rounded-xl overflow-hidden m-1" style={canvasStyle(theme)}>
            <ForceGraph2D
              ref={fgRef}
              width={graphSize.width || undefined}
              height={graphSize.height || undefined}
              graphData={formattedGraphData}
              cooldownTicks={frozen ? 0 : undefined}
              onEngineStop={saveLayout}
              onZoomEnd={saveCamera}
              nodeLabel={(node: any) => nodeTooltip(node as GraphNode, relationGraph)}
              nodeColor={(node: any) => getStatusColor(node.status, node.group)}
              linkColor={() => theme.colors.edge}
              linkDirectionalArrowLength={(link: any) => link.isBidirectional ? 0 : 3.5}
              linkDirectionalArrowRelPos={1}
              linkCurvature={(link: any) => link.curvature}
              linkLabel="label"
              nodeCanvasObjectMode={() => 'after'}
              nodeCanvasObject={(node: any, ctx, globalScale) => {
                const label = node.label ?? node.id;

                // 畫選擇框 (如果處於連線模式且被選中)
                if (isLinkMode && linkSourceNode && node.id === linkSourceNode.id) {
                  const nodeSize = Math.sqrt(node.val || 20) * 1.5;
                  ctx.beginPath();
                  ctx.arc(node.x, node.y, nodeSize + 4, 0, 2 * Math.PI, false);
                  ctx.lineWidth = 2 / globalScale;
                  ctx.strokeStyle = '#3b82f6';
                  ctx.stroke();
                }

                // 當縮放比例超過設定的閾值時顯示文字 (100% = 1.0)
                if (globalScale >= textVisibilityThreshold) {
                  const fontSize = (12 * fontSizeMultiplier) / globalScale;
                  // 使用加粗字體讓邊框效果更好；字型取自主題
                  ctx.font = `bold ${fontSize}px ${theme.fonts.node ?? 'Sans-Serif'}`;
                  ctx.textAlign = 'center';
                  ctx.textBaseline = 'middle';

                  // 將文字繪製在節點正下方
                  const nodeSize = Math.sqrt(node.val || 20) * 1.5;
                  const textY = node.y + nodeSize + (fontSize / 2);

                  // 1. 以畫布底色描邊，文字在任何背景都清晰（主題的 canvas-text 配 canvas）
                  ctx.lineWidth = 3 / globalScale;
                  ctx.strokeStyle = theme.colors.canvas;
                  ctx.lineJoin = "round";
                  ctx.strokeText(label, node.x, textY);

                  // 2. 畫內部顏色 (Fill)
                  ctx.fillStyle = theme.colors['canvas-text'];
                  ctx.fillText(label, node.x, textY);
                }
              }}
              onNodeClick={node => {
                if (isLinkMode) {
                  if (!linkSourceNode) {
                    setLinkSourceNode(node)
                  } else if (linkSourceNode.id !== node.id) {
                    // Always Open Modal to create new relation (allowing bidirectional of different types)
                    setLinkTargetNode(node)
                    setShowRelationModal(true)
                  }
                } else if (node.note_id) {
                  setSelectedNoteId(node.note_id as number)
                }
              }}
              onLinkClick={(link: any) => {
                if (!relationGraph) return
                const sLabel = link.source.label || link.source.id || link.source;
                const tLabel = link.target.label || link.target.id || link.target;
                setPendingConfirm({
                  title: '刪除關聯',
                  message: `確定要刪除「${sLabel}」與「${tLabel}」之間的「${link.label}」關聯嗎？\n（若為雙向同名關係，將一併刪除）`,
                  confirmLabel: '刪除',
                  destructive: true,
                  onConfirm: () =>
                    deleteRelationMutation.mutate({
                      source_label: sLabel,
                      target_label: tLabel,
                      relation_type: (link.label || '').toLowerCase()
                    }),
                })
              }}
            />
          </div>
        )}
        {isSettingsOpen && (
          <div className={cn('absolute right-3 top-2 z-50 max-h-[calc(100%-1rem)] overflow-y-auto bg-background border shadow-xl rounded-xl p-2', sideBySide ? 'w-48' : 'w-64')}>
            {!sideBySide && (
              <>
                <p className="text-xs font-semibold text-muted-foreground px-2 py-1 mb-1">卡片類型</p>
                <div className="flex flex-col gap-2 px-1 pb-2 mb-2 border-b [&>select]:w-full">{scopeSelects(false)}</div>
              </>
            )}
            <p className="text-xs font-semibold text-muted-foreground px-2 py-1 mb-1">主題</p>
            {(themeList ?? [{ id: themeId, label: theme.label ?? themeId }]).map(option => (
              <button
                key={option.id}
                onClick={() => {
                  chooseTheme(option.id)
                  setIsSettingsOpen(false)
                }}
                className={`w-full text-left px-3 py-2 text-sm rounded-md transition-colors ${themeId === option.id ? 'bg-primary/10 text-primary font-medium' : 'hover:bg-slate-100 dark:hover:bg-slate-800'}`}
              >
                {option.label}
              </button>
            ))}
            <p className="text-xs font-semibold text-muted-foreground px-2 py-1 mb-1 border-t mt-2 pt-2">Font Size</p>
            {FONT_SIZES.map(size => (
              <button
                key={size.id}
                onClick={() => {
                  setFontSizeMultiplier(size.value)
                  setIsSettingsOpen(false)
                }}
                className={`w-full text-left px-3 py-2 text-sm rounded-md transition-colors ${fontSizeMultiplier === size.value ? 'bg-primary/10 text-primary font-medium' : 'hover:bg-slate-100 dark:hover:bg-slate-800'}`}
              >
                {size.name}
              </button>
            ))}
            {/* 樹狀圖的字是框的一部分、會跟著縮放（太小才不畫），這個門檻只給力導向圖的標籤用 */}
            {!treeGraph && (
              <>
              <p className="text-xs font-semibold text-muted-foreground px-2 py-1 mb-1 border-t mt-2 pt-2">Label Appears At (Zoom)</p>
              <div className="flex items-center justify-between px-3 py-1 mb-2">
                <button
                  onClick={() => setTextVisibilityThreshold(prev => Math.max(0.2, Number((prev - 0.1).toFixed(1))))}
                  className="w-6 h-6 flex items-center justify-center bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 rounded text-sm font-bold"
                >
                  -
                </button>
                <span className="text-sm font-medium w-12 text-center">
                  {Math.round(textVisibilityThreshold * 100)}%
                </span>
                <button
                  onClick={() => setTextVisibilityThreshold(prev => Math.min(3.0, Number((prev + 0.1).toFixed(1))))}
                  className="w-6 h-6 flex items-center justify-center bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 rounded text-sm font-bold"
                >
                  +
                </button>
              </div>
              </>
            )}
          </div>
        )}
      </div>

      {/* Relation Type Modal */}
      {showRelationModal && linkSourceNode && linkTargetNode && (
        <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/50 backdrop-blur-sm">
          <div className="bg-background border shadow-lg rounded-xl w-full max-w-sm p-6 flex flex-col relative">
            <button
              onClick={() => {
                setShowRelationModal(false)
                setLinkTargetNode(null)
              }}
              className="absolute right-4 top-4 p-1 hover:bg-slate-100 dark:hover:bg-slate-800 rounded-full"
            >
              <X className="w-4 h-4 text-muted-foreground" />
            </button>
            <h3 className="text-lg font-bold mb-4">Select Relation Type</h3>
            <p className="text-sm text-muted-foreground mb-4">
              Linking <b>{linkSourceNode.label}</b> ➜ <b>{linkTargetNode.label}</b>
            </p>
            <div className="flex flex-col gap-4">
              <div>
                <label className="text-sm font-medium mb-1 block">選擇已知關聯</label>
                <select
                  className={cn("flex h-10 w-full rounded-md border border-input bg-background px-3 py-2 text-sm", FIELD_FOCUS)}
                  value={selectedRelationType}
                  onChange={(e) => {
                    setSelectedRelationType(e.target.value)
                    if (e.target.value !== 'custom') {
                      setCustomRelation('')
                    }
                  }}
                >
                  {relationTypes.map(rt => (
                    <option key={rt} value={rt}>{rt.charAt(0).toUpperCase() + rt.slice(1)}</option>
                  ))}
                  <option value="custom">-- 新增自訂關聯 --</option>
                </select>
              </div>

              {selectedRelationType === 'custom' && (
                <div>
                  <label className="text-sm font-medium mb-1 block text-blue-500">自訂關聯名稱</label>
                  <Input
                    placeholder="輸入新關聯 (例如: Travel)"
                    value={customRelation}
                    onChange={(e) => setCustomRelation(e.target.value)}
                    className="flex-1 h-10 border-blue-300 dark:border-blue-700"
                    autoFocus
                  />
                </div>
              )}

              <Button
                variant="default"
                className="w-full h-10 mt-2"
                disabled={
                  createRelationMutation.isPending ||
                  (selectedRelationType === 'custom' && !customRelation.trim())
                }
                onClick={() => {
                  const relationTypeToUse = selectedRelationType === 'custom'
                    ? customRelation.trim().toLowerCase()
                    : selectedRelationType;

                  createRelationMutation.mutate({
                    source_note_id: linkSourceNode.note_id || null,
                    target_note_id: linkTargetNode.note_id || null,
                    relation_type: relationTypeToUse,
                    source_label: linkSourceNode.label,
                    target_label: linkTargetNode.label
                  })
                }}
              >
                確認連線
              </Button>
            </div>
            {createRelationMutation.isPending && (
              <div className="absolute inset-0 bg-background/80 flex items-center justify-center rounded-xl">
                <Loader2 className="w-6 h-6 animate-spin text-primary" />
              </div>
            )}
          </div>
        </div>
      )}

      {/* 疊成一欄時的牌組抽屜；真全螢幕（Fullscreen API）時掛在被放大的區塊裡才看得到（假全螢幕照常掛在 body） */}
      {!sideBySide && (
        <Sheet open={deckSheetOpen} onOpenChange={setDeckSheetOpen}>
          <SheetContent side="bottom" container={isFullscreen ? fullscreenRef.current : undefined} className="h-[80svh] gap-0 rounded-t-2xl p-0">
            <SheetHeader className="pr-12">
              <SheetTitle>選擇牌組</SheetTitle>
              <SheetDescription className="truncate">{selectedDeck === ALL_DECKS ? '全部牌組' : selectedDeck}</SheetDescription>
            </SheetHeader>
            {/* 牌組樹在手機上自己拿掉左右外框，這裡不留左右邊，貼齊抽屜兩邊 */}
            <div className="min-h-0 flex-1 pb-3">
              <DeckTreePanel
                scrollable
                device={outlineDevice(layoutMode)}
                toggled={deckToggled}
                onToggled={setDeckToggled}
                style={deckTreeStyle}
                selected={selectedDeck === ALL_DECKS ? null : selectedDeck}
                onSelect={(deck) => {
                  setSelectedDeck(deck ?? ALL_DECKS)
                  setDeckSheetOpen(false)
                }}
              />
            </div>
          </SheetContent>
        </Sheet>
      )}

      <CardDetailModal
        isOpen={selectedNoteId !== null}
        onClose={() => setSelectedNoteId(null)}
        note={selectedNote}
        isLoading={isLoadingCard}
        error={noteError}
      />

      {pendingConfirm && (
        <ConfirmDialog
          {...pendingConfirm}
          onCancel={() => setPendingConfirm(null)}
          onConfirm={() => {
            setPendingConfirm(null)
            pendingConfirm.onConfirm()
          }}
        />
      )}

      {/* App 根部的 Toaster 在全螢幕元素之外，全螢幕時看不到；這段期間在區塊內另掛一個 */}
      {isFullscreen && <Toaster />}
    </Card>
  )

  return (
    <SplitLayout
      header={
        <PageHeader
          title="Knowledge Graph"
          description={
            // 疊成一欄（手機）時不給說明，省下的高度給圖（圖的高度照「沒有說明」計算）
            stacked
              ? undefined
              : '依卡片類型畫出筆記；單字卡另有同義詞、搭配詞等關聯連線。點節點查看卡片；三語卡的樹右鍵看詳情、點右側數字進入子主題。'
          }
        />
      }
      panels={panels}
      lockMode={holdsFullscreen}
      onModeChange={setLayoutMode}
      columns={[
        {
          id: 'deck',
          resizable: 'deck',
          // 疊成一欄時牌組樹在圖工具列的抽屜裡（graphPanel），這一欄不畫
          render: (sideBySide) =>
            sideBySide ? (
              <DeckTreePanel
                scrollable
                device={outlineDevice(layoutMode)}
                toggled={deckToggled}
                onToggled={setDeckToggled}
                style={deckTreeStyle}
                selected={selectedDeck === ALL_DECKS ? null : selectedDeck}
                onSelect={(deck) => setSelectedDeck(deck ?? ALL_DECKS)}
              />
            ) : null,
        },
        { id: 'main', render: graphPanel },
      ]}
    />
  )
}
