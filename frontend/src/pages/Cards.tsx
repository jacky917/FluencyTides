/**
 * 卡片頁面（`docs/wip/cards_page_revamp_FEAT_2026-11-23.md`）。
 * Card page.
 *
 * 左：牌組樹；中：所選牌組的卡片清單，上方的牌組條件列（與知識圖譜共用）選卡片類型、筆記類型與搜尋幾層子
 * 牌組，可加 Anki 搜尋語句；右：Anki 渲染好的卡面與筆記欄位。清單標題的「＋」把右欄換成建卡表單（網頁唯一的建卡畫面，建在左欄選的牌組；建卡畫面開著時換牌組不會關掉），
 * 建好後留在表單（清空）可接著建，成功提示上可打開新卡片（`docs/archive/card_list_create_FEAT_2026-10-30.md`）。
 * 不經過 task handler，任何筆記類型都能看。條件列選的卡片類型開放欄位搜尋時（handler 宣告
 * `capabilities.search`）另有欄位搜尋：點欄位、輸入關鍵字，由後端組成 Anki 查詢（`FieldSearchPanel`）。
 *
 * 分工：這個頁面只提供三個面板，版面交給共用的 `SplitLayout`——依內容區實際寬度排成三欄並排、
 * 牌組與清單並排而卡面在下方、或全部疊成一欄（設定見 `lib/pageLayouts.ts` 的 `CARD_LAYOUT`），並排的面板之間可以拖曳
 * 調整寬度。
 * - 網址中的狀態與卡面跳轉、返回：`hooks/useCardNavigation.ts`
 * - 面板寬度的預設與記憶：`hooks/usePanelWidths.ts`
 * - 牌組樹：`components/shared/DeckTreePanel.tsx`；清單、卡面與建卡面板：`components/cards/`
 * 切換版面模式會重新掛載面板，所以面板的狀態（牌組展開、搜尋草稿、筆記欄位視窗）放在這一層；
 * 建卡表單的草稿本來就存在 sessionStorage，重新掛載也還在。
 *
 * 手機（疊成一欄）上清單下方沒有卡面：從清單、`/graph`、劇情線點卡片（網址帶 `view=card`），卡面在全螢幕的
 * 看卡畫面顯示，像打開 Anki 一樣從右邊滑入、蓋住整個網站（`docs/wip/outline_shared_component_FEAT_2026-12-08.md`
 * D7）：新增一筆歷史，畫面任何地方右滑或按返回鍵都回到清單；清單在底下一直掛著，展開狀態與捲動位置不變。
 * 不另外加返回按鈕，只有讀不到卡片時給「回到清單」。電腦照舊在右欄顯示。建卡畫面在手機上也一樣從右邊滑入、蓋住
 * 整個網站（打開時本來就新增一筆歷史），右滑、返回鍵或右上角的關閉都回到清單。
 *
 * This page only provides the panels; the shared SplitLayout arranges them,
 * and navigation and panel widths live in their own hooks. On a phone a card opens in a full-screen view
 * over the whole site (`view=card`), left by going back.
 */

import { useEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { useSearchParams } from 'react-router-dom'
import { CardCreatePanel } from '../components/cards/CardCreatePanel'
import { CARD_LIST_STYLES, CardListPanel } from '../components/cards/CardListPanel'
import { CardViewPanel } from '../components/cards/CardViewPanel'
import { StackedDeckPicker } from '../components/cards/StackedDeckPicker'
import { DECK_TREE_STYLES, DeckTreePanel } from '../components/shared/DeckTreePanel'
import { PageHeader } from '../components/shared/PageHeader'
import { SplitLayout } from '../components/shared/SplitLayout'
import { useCardNavigation } from '../hooks/useCardNavigation'
import { useOutlineStyle } from '../hooks/useOutlineStyles'
import { outlineDevice } from '../lib/outlineStyles'
import { useLocalStorage } from '../hooks/useStoredState'
import { usePanelWidths } from '../hooks/usePanelWidths'
import { CARD_LAYOUT } from '../lib/pageLayouts'
import type { SplitMode } from '../lib/splitLayout'
import { EMPTY_FIELD_SEARCH, restoreFieldSearch, type FieldSearchState } from '../lib/fieldSearch'
import { DASHBOARD_ENTRY_PARAM, isDashboardEntry, restoreCardDepth, showsFullCardView } from '../lib/cardBrowse'

/**
 * 卡片頁面。Card page.
 * @returns 頁面 JSX。Page JSX.
 */
export default function Cards() {
  const nav = useCardNavigation()
  const panels = usePanelWidths(CARD_LAYOUT)
  // 大綱樣式（outline_shared_component D6）：疊成一欄算手機；牌組樹與卡片清單一起換
  const [layoutMode, setLayoutMode] = useState<SplitMode | null>(null)
  const outlineStyle = useOutlineStyle('cards', layoutMode)
  // 手機的全螢幕看卡畫面（D7）：疊成一欄、網址帶 view=card（從清單或 /graph 點卡片）時才用；建卡畫面開著時不用
  const stacked = layoutMode === 'stacked'
  const fullView = showsFullCardView({
    stacked,
    fullViewRequested: nav.fullViewRequested,
    cardId: nav.cardId,
    creating: nav.creating,
  })
  // 手機的建卡畫面也蓋住整個網站，和看卡畫面一樣從右邊滑入
  const fullCreate = stacked && nav.creating
  const covered = fullView || fullCreate
  // 看卡畫面或建卡畫面開著時底下的頁面不捲動（觸控捲到卡面盡頭時不會帶動清單）。關掉時回到打開前的捲動位置：
  // 瀏覽器在返回時恢復捲動，那時頁面還鎖著捲不動，會停在頂端
  useEffect(() => {
    if (!covered) return
    const root = document.documentElement
    const previous = root.style.overflow
    const scrollTop = window.scrollY
    root.style.overflow = 'hidden'
    return () => {
      root.style.overflow = previous
      window.scrollTo({ top: scrollTop })
    }
  }, [covered])

  // 版面模式改變（例如收合選單、縮放視窗）會重新掛載面板；面板的狀態放在這裡才不會遺失
  // 牌組樹的展開狀態也記在 localStorage，下次回來維持原樣
  const [deckToggled, setDeckToggled] = useLocalStorage<Record<string, boolean>>('cards_deck_toggled', {})
  const [searchDraft, setSearchDraft] = useState(nav.search)
  // 欄位搜尋的類型與條件也記在 localStorage，回到頁面時還在
  const [storedFieldSearch, setFieldSearch] = useLocalStorage<FieldSearchState>('cards_field_search', EMPTY_FIELD_SEARCH)
  // 從儀表板點進來時，這一次不套記住的篩選，清單才會和儀表板的數字一致；第一次渲染就不套，不會先查一次舊條件
  // From a dashboard link the stored filters are skipped from the first render, then cleared below
  const [params, setParams] = useSearchParams()
  const fromDashboard = isDashboardEntry(params)
  const fieldSearch = restoreFieldSearch(fromDashboard ? EMPTY_FIELD_SEARCH : storedFieldSearch)
  // 條件列的筆記類型與層數（卡片類型就是欄位搜尋的 handler）
  const [storedNoteType, setNoteType] = useLocalStorage<string | null>('cards_note_type', null)
  const noteType = !fromDashboard && typeof storedNoteType === 'string' ? storedNoteType : null
  const [storedDepth, setDepth] = useLocalStorage<number>('cards_depth', 0)
  const depth = fromDashboard ? 0 : restoreCardDepth(storedDepth)
  useEffect(() => {
    if (!fromDashboard) return
    setFieldSearch(EMPTY_FIELD_SEARCH)
    setNoteType(null)
    setDepth(0)
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev)
        next.delete(DASHBOARD_ENTRY_PARAM)
        return next
      },
      { replace: true },
    )
  }, [fromDashboard, setFieldSearch, setNoteType, setDepth, setParams])
  const [fieldsOpen, setFieldsOpen] = useState(false)
  // 疊成一欄（手機）時牌組樹收成一列，點開才展開
  const [deckPickerOpen, setDeckPickerOpen] = useState(false)
  const scrolledCardRef = useRef<number | null>(null)
  // 這一輪建卡畫面是否已經捲到面板；退出建卡畫面後重設，下次打開再捲
  const scrolledCreateRef = useRef(false)
  useEffect(() => {
    if (!nav.creating) scrolledCreateRef.current = false
  }, [nav.creating])

  // 疊成一欄時卡面在清單下方：「回到清單」捲回剛才選的那張卡（不在這一頁時捲到清單頂端）
  const backToList = () => {
    const target =
      document.querySelector('[data-card-list] [aria-current="true"]') ?? document.querySelector('[data-card-list-panel]')
    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
    target?.scrollIntoView({ behavior: reduced ? 'auto' : 'smooth', block: 'center' })
  }

  return (
    <SplitLayout
      header={
        <PageHeader
          title="卡片"
          description="選一個牌組查看其中的卡片，可以篩卡片類型、指定搜尋幾層子牌組；卡面由 Anki 渲染，與 Anki 中看到的大致相同。"
        />
      }
      panels={panels}
      onModeChange={setLayoutMode}
      columns={[
        {
          id: 'deck',
          resizable: 'deck',
          render: (sideBySide) => {
            const tree = (
              <DeckTreePanel
                scrollable={sideBySide}
                device={outlineDevice(layoutMode)}
                toggled={deckToggled}
                onToggled={setDeckToggled}
                style={DECK_TREE_STYLES[outlineStyle]}
                selected={nav.deck}
                onSelect={(deck) => {
                  nav.selectDeck(deck)
                  setDeckPickerOpen(false)
                }}
              />
            )
            return sideBySide ? (
              tree
            ) : (
              <StackedDeckPicker deck={nav.deck} open={deckPickerOpen} onOpen={setDeckPickerOpen}>
                {tree}
              </StackedDeckPicker>
            )
          },
        },
        {
          id: 'list',
          render: (sideBySide) => (
            <CardListPanel
              scrollable={sideBySide}
              draft={searchDraft}
              onDraft={setSearchDraft}
              fieldSearch={fieldSearch}
              onFieldSearch={setFieldSearch}
              noteType={noteType}
              onNoteType={setNoteType}
              depth={depth}
              onDepth={setDepth}
              deck={nav.deck}
              onDeck={nav.selectDeck}
              search={nav.search}
              page={nav.page}
              selectedCardId={nav.cardId}
              onSearch={nav.submitSearch}
              onPage={nav.setPage}
              onSelect={(cardId) => nav.selectCard(cardId, stacked)}
              creating={nav.creating}
              onToggleCreate={nav.toggleCreate}
              style={CARD_LIST_STYLES[outlineStyle]}
            />
          ),
        },
        {
          id: 'viewer',
          resizable: 'viewer',
          render: (sideBySide, className) =>
            fullView ? (
              <FullScreenLayer>
                {/* sideBySide 借用它「填滿高度、自己捲動」的排法（不是真的和清單並排） */}
                <CardViewPanel
                  sideBySide
                  // 正面／背面那一列黏在頂端、半透明毛玻璃，卡面從它底下捲過去（像 AnkiMobile）
                  glassToolbar
                  className="rounded-none border-0"
                  fieldsOpen={fieldsOpen}
                  onFieldsOpen={setFieldsOpen}
                  scrolledCardRef={scrolledCardRef}
                  cardId={nav.cardId}
                  deck={nav.deck}
                  side={nav.side}
                  trailLength={nav.trail.length}
                  arrivedBack={nav.arrivedBack}
                  onSide={nav.setSide}
                  onBrowse={nav.openNotes}
                  onBack={nav.goBack}
                  onDeleted={nav.clearCard}
                  // 平常靠返回鍵或右滑離開；讀不到卡片時（例如從連結直接打開、沒有上一頁）給一個出口
                  onLeaveOnError={nav.clearCard}
                />
              </FullScreenLayer>
            ) : nav.creating ? (
              fullCreate ? (
                <FullScreenLayer>
                  {/* sideBySide 借用它「填滿高度、自己捲動」的排法 */}
                  <CardCreatePanel
                    sideBySide
                    className="rounded-none border-0"
                    scrolledRef={scrolledCreateRef}
                    deck={nav.deck}
                    onClose={nav.closeCreate}
                    onViewCreated={(noteIds) => void nav.showCreated(noteIds, true)}
                  />
                </FullScreenLayer>
              ) : (
                <CardCreatePanel
                  sideBySide={sideBySide}
                  className={className}
                  scrolledRef={scrolledCreateRef}
                  deck={nav.deck}
                  onClose={nav.closeCreate}
                  onViewCreated={(noteIds) => void nav.showCreated(noteIds, stacked)}
                />
              )
            ) : stacked ? null : (
              // 手機（疊成一欄）清單下方不放卡面：點卡片進全螢幕看卡畫面
              <CardViewPanel
                sideBySide={sideBySide}
                className={className}
                fieldsOpen={fieldsOpen}
                onFieldsOpen={setFieldsOpen}
                scrolledCardRef={scrolledCardRef}
                cardId={nav.cardId}
                deck={nav.deck}
                side={nav.side}
                trailLength={nav.trail.length}
                arrivedBack={nav.arrivedBack}
                onSide={nav.setSide}
                onBrowse={nav.openNotes}
                onBack={nav.goBack}
                onBackToList={sideBySide ? undefined : backToList}
                onDeleted={nav.clearCard}
              />
            ),
        },
      ]}
    />
  )
}

/**
 * 手機上蓋住整個網站（側欄、頂端列、頁首）的一層，給全螢幕看卡畫面與建卡畫面用：高度為可見視窗，對話框
 * （z-50 以上）與提示仍在它上面；打開時從右邊滑入（減少動態效果時不動畫）。捲動的連鎖只擋上下：左右也擋的話，
 * 瀏覽器的左右滑動返回上一頁只剩卡面（iframe）上有效。
 * A full-screen layer over the whole site that slides in from the right.
 * @param props.children - 內容（自己填滿高度、自己捲動）。The content, which scrolls itself.
 * @returns 掛在 body 上的 portal。A portal on the body.
 */
function FullScreenLayer({ children }: { children: ReactNode }) {
  return createPortal(
    <div
      className="fixed inset-0 z-40 h-[100dvh] overscroll-y-contain bg-background animate-in slide-in-from-right duration-200 ease-out motion-reduce:animate-none"
      data-full-screen-layer
    >
      {children}
    </div>,
    document.body,
  )
}
